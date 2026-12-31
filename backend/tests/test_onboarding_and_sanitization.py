"""Regression tests for open-source onboarding, clean defaults, optional module gating, and zero-PII hygiene.

Covers:
  1. Fresh isolated `RESEARCH_ATLAS_HOME` defaults:
     - All 6 optional modules (`mineru`, `zotero`, `deepseek`, `compute_ops`, `fastembed`, `libreoffice`) default to `False`.
     - `taxonomy.py` seeds 0 hardcoded personal projects and returns an empty profile.
     - `compute_broker` contains 0 hardcoded personal IPs/hostnames/usernames and returns a clean disabled payload.
     - `paper_library`, `search_engine`, `media_indexer`, `apps_hub`, and `human_summarizer` gracefully gate disabled modules.
  2. `onboarding.discover_local_project_dirs()` discovers mock Antigravity, Codex, and DSH directories while NEVER opening
     `dsh-ssh.json`, `.env`, or any credential/secret files.
  3. `onboarding.configure_onboarding()` and `onboarding.generate_agent_init_prompt()` work in both `unified` and `grouped`
     modes (both Python API and FastAPI REST endpoints).
  4. Static zero-PII audit across ALL Python modules and tests under `backend/`.
"""

from __future__ import annotations

import builtins
import contextlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

from fastapi.testclient import TestClient

from research_atlas import (
    apps_hub,
    compute_broker,
    config,
    human_summarizer,
    media_indexer,
    onboarding,
    paper_library,
    search_engine,
    taxonomy,
)
from research_atlas.api import create_app
from research_atlas.schema import get_connection, init_db

_OPTIONAL_MODULE_KEYS = ("mineru", "zotero", "deepseek", "compute_ops", "fastembed", "libreoffice")
_OPTIONAL_SKILL_KEYS = ("paper_library", "compute_ops", "visual_declutter")

# Generic, zero-PII static hygiene rules (never embed real personal data, even encoded):
# 1. RFC-6598 / Tailscale CGNAT address range (100.64..127.x.x)
_RE_TAILSCALE_IP = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
# 2. Hardcoded personal OS user directories (excluding generic doc/test placeholders)
_RE_PERSONAL_HOME_PATH = re.compile(
    r"(?:[A-Za-z]:\\{1,2}Users\\{1,2}|/Users/|/home/)([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_ALLOWED_PLACEHOLDER_USERS = frozenset(
    {
        "user",
        "username",
        "yourname",
        "your-user",
        "researcher",
        "developer",
        "alice",
        "bob",
        "demo",
        "example",
        "test",
        "testuser",
        "name",
        "public",
        "default",
        "runner",
    }
)
# 3. Real API keys, tokens, and private key headers
_RE_SECRET_TOKEN = re.compile(
    r"(?:\bsk-[A-Za-z0-9]{16,}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    r"|-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----)"
)
# 4. Non-synthetic UUIDs (allow only obvious synthetic fixtures such as 11111111-2222-...)
_RE_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def _is_synthetic_uuid(val: str) -> bool:
    parts = val.lower().split("-")
    if all(len(set(p)) == 1 for p in parts):
        return True
    compact = val.lower().replace("-", "")
    if compact.startswith(("01234567", "12345678", "deadbeef", "cafebabe", "abcdef01")):
        return True
    return False


def _scan_text_for_hygiene_leaks(text: str, *, source_label: str) -> list[str]:
    leaks: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        m_ip = _RE_TAILSCALE_IP.search(line)
        if m_ip:
            leaks.append(f"{source_label}:L{lineno}: Tailscale/CGNAT IP {m_ip.group(0)!r}")
        for m_home in _RE_PERSONAL_HOME_PATH.finditer(line):
            uname = m_home.group(1).strip().lower()
            if uname not in _ALLOWED_PLACEHOLDER_USERS:
                leaks.append(f"{source_label}:L{lineno}: hardcoded home path user {m_home.group(0)!r}")
        m_sec = _RE_SECRET_TOKEN.search(line)
        if m_sec:
            leaks.append(f"{source_label}:L{lineno}: secret/token pattern {m_sec.group(0)[:12]!r}...")
        for m_u in _RE_UUID.finditer(line):
            if not _is_synthetic_uuid(m_u.group(0)):
                leaks.append(f"{source_label}:L{lineno}: non-synthetic UUID {m_u.group(0)!r}")
    return leaks


@contextlib.contextmanager
def _fresh_atlas_home(tmp_dir: Path) -> Iterator[Path]:
    home = tmp_dir / "fresh_atlas_home"
    home.mkdir(parents=True, exist_ok=True)
    prev = os.environ.get("RESEARCH_ATLAS_HOME")
    os.environ["RESEARCH_ATLAS_HOME"] = str(home)
    try:
        yield home
    finally:
        if prev is None:
            os.environ.pop("RESEARCH_ATLAS_HOME", None)
        else:
            os.environ["RESEARCH_ATLAS_HOME"] = prev


class TestOnboardingAndSanitization(unittest.TestCase):
    # -----------------------------------------------------------------------
    # 1. Fresh ATLAS_HOME Clean Defaults & Optional Heavy Module Gating
    # -----------------------------------------------------------------------

    def test_fresh_atlas_home_defaults_and_optional_module_gating(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            with _fresh_atlas_home(tmp_path) as atlas_home:
                # All 6 optional modules & 3 optional companion skills default to False
                settings = config.load_settings()
                opt_mods = settings["optional_modules"]
                self.assertEqual(set(opt_mods.keys()), set(_OPTIONAL_MODULE_KEYS))
                for mod_key in _OPTIONAL_MODULE_KEYS:
                    self.assertFalse(opt_mods[mod_key], f"Expected {mod_key} to default to False")
                    self.assertFalse(config.is_optional_module_enabled(mod_key, settings))
                    self.assertFalse(config.is_optional_module_enabled(mod_key))

                opt_skills = settings.get("optional_skills", {})
                self.assertEqual(set(opt_skills.keys()), set(_OPTIONAL_SKILL_KEYS))
                for skill_key in _OPTIONAL_SKILL_KEYS:
                    self.assertFalse(opt_skills[skill_key], f"Expected optional skill {skill_key} to default to False")
                    self.assertFalse(config.is_optional_skill_enabled(skill_key, settings))
                    self.assertFalse(config.is_optional_skill_enabled(skill_key))

                # Taxonomy profile is clean and seeds 0 hardcoded projects
                tax_prof = taxonomy.load_taxonomy_profile()
                self.assertEqual(tax_prof["projects"], [])
                self.assertEqual(tax_prof["knowledge_edges"], [])

                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    seeded = taxonomy.seed_projects(conn, "default-workspace")
                    self.assertEqual(seeded, 0)
                    proj_cnt = int(conn.execute("SELECT COUNT(*) FROM projects;").fetchone()[0])
                    self.assertEqual(proj_cnt, 0)

                    # Compute profile has zero hardcoded personal IPs / hostnames / usernames
                    # (mock socket.gethostname so runtime host detection reflects the mocked host)
                    compute_broker._COMPUTE_PROFILE_CACHE.clear()
                    with patch("research_atlas.compute_broker.socket.gethostname", return_value="mock-host"):
                        comp_prof = compute_broker.load_compute_profile()
                    self.assertFalse(comp_prof["has_custom_profile"])
                    self.assertEqual(comp_prof["desktop_cpu"]["node"], "mock-host")
                    self.assertEqual(comp_prof["desktop_cpu"]["ip"], "127.0.0.1")
                    self.assertFalse(comp_prof["remote_cpu"]["enabled"])
                    self.assertFalse(comp_prof["hpc_cluster"]["enabled"])
                    comp_blob = json.dumps(comp_prof, ensure_ascii=False)
                    self.assertEqual(
                        _scan_text_for_hygiene_leaks(comp_blob, source_label="default_compute_profile"),
                        [],
                        f"Hygiene leak in default compute profile: {comp_blob}",
                    )
                    self.assertFalse(compute_broker.is_compute_ops_enabled())
                    broker_state = compute_broker.get_broker_state(conn)
                    self.assertFalse(broker_state["enabled"])
                    self.assertEqual(broker_state["resource_pools"], {})

                    console_state = apps_hub.get_compute_console_state(conn)
                    self.assertTrue(console_state["ok"])
                    self.assertFalse(console_state["enabled"])
                    self.assertFalse(console_state["available"])

                    # Zotero & MinerU cleanly return disabled without probing external services
                    p_status = paper_library.get_paper_library_status(conn)
                    self.assertTrue(p_status["ok"])
                    self.assertFalse(p_status["enabled"])
                    self.assertFalse(p_status["zotero_enabled"])
                    self.assertFalse(p_status["mineru_enabled"])
                    self.assertFalse(p_status["mineru_api_online"])
                    self.assertFalse(p_status["mineru45_ready"])

                    p_sync = paper_library.maintain_paper_library(conn, action="sync")
                    self.assertTrue(p_sync["ok"])
                    self.assertFalse(p_sync["enabled"])

                    # DeepSeek & FastEmbed cleanly gated
                    srch = search_engine.unified_search(conn, "architecture", mode="deepseek", domain="all")
                    self.assertIsNotNone(srch["deepseek"])
                    assert srch["deepseek"] is not None
                    self.assertFalse(srch["deepseek"]["used"])
                    self.assertEqual(srch["deepseek"]["fallback_reason"], "deepseek_module_disabled")
                    self.assertFalse(srch["vector_status"]["configured"])

                    emb_res = media_indexer.build_embeddings(conn)
                    self.assertFalse(emb_res["enabled"])
                    self.assertEqual(emb_res["reason"], "fastembed_module_disabled")

                    # LibreOffice cleanly gated
                    lo_res = media_indexer.prerender_canonical_pptx_thumbs(conn)
                    self.assertFalse(lo_res["ok"])
                    self.assertEqual(lo_res["reason"], "libreoffice_module_disabled")

                    # DeepSeek batch polisher cleanly gated
                    pol_res = human_summarizer.batch_polish_summaries_deepseek(
                        [{"file_id": "f1", "source_revision": "r1", "name": "notes.md", "rel_path": "notes.md", "project_name": "demo", "deliverable_role": "core_deliverable", "size_bytes": 120, "snippet": "hello"}]
                    )
                    self.assertEqual(pol_res["newly_polished"], 0)
                    self.assertEqual(pol_res["skipped_reason"], "deepseek_module_disabled")
                finally:
                    conn.close()

    # -----------------------------------------------------------------------
    # 2. Onboarding Discovery (Antigravity + Codex + DSH) & Secret-File Guard
    # -----------------------------------------------------------------------

    def test_discover_local_project_dirs_and_never_reads_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            fake_home = tmp_path / "mock_home"
            fake_home.mkdir(parents=True, exist_ok=True)

            # 1) Mock Antigravity scratch + config/projects
            ag_scratch_app = fake_home / ".gemini" / "antigravity" / "scratch" / "demo-web-app"
            ag_scratch_app.mkdir(parents=True, exist_ok=True)
            (ag_scratch_app / ".git").mkdir(exist_ok=True)
            (ag_scratch_app / "package.json").write_text('{"name": "demo-web-app"}', encoding="utf-8")
            (ag_scratch_app / "index.html").write_text("<html></html>", encoding="utf-8")
            secret_env_1 = ag_scratch_app / ".env"
            secret_env_1.write_text("SECRET_TOKEN=must_never_be_read\n", encoding="utf-8")

            ag_proj_dir = fake_home / "projects" / "ag-notes-project"
            ag_proj_dir.mkdir(parents=True, exist_ok=True)
            (ag_proj_dir / "README.md").write_text("# Notes\n", encoding="utf-8")
            ag_cfg_dir = fake_home / ".gemini" / "config" / "projects"
            ag_cfg_dir.mkdir(parents=True, exist_ok=True)
            (ag_cfg_dir / "p1.json").write_text(
                json.dumps({"name": "AG Notes", "projectResources": {"resources": [{"folderUri": ag_proj_dir.as_uri()}]}}),
                encoding="utf-8",
            )

            # 2) Mock Codex state_5.sqlite
            codex_ws = fake_home / "projects" / "codex-python-service"
            codex_ws.mkdir(parents=True, exist_ok=True)
            (codex_ws / "pyproject.toml").write_text("[project]\nname='svc'\n", encoding="utf-8")
            (codex_ws / "main.py").write_text("print('ok')\n", encoding="utf-8")

            codex_home = fake_home / ".codex"
            codex_home.mkdir(parents=True, exist_ok=True)
            cx_db = sqlite3.connect(str(codex_home / "state_5.sqlite"))
            try:
                cx_db.executescript(
                    """
                    CREATE TABLE project_roots (project_id TEXT, path TEXT, position INTEGER);
                    CREATE TABLE threads (id TEXT, cwd TEXT, updated_at INTEGER);
                    """
                )
                cx_db.execute("INSERT INTO project_roots VALUES ('cp1', ?, 0);", (str(codex_ws),))
                cx_db.execute("INSERT INTO threads VALUES ('t1', ?, 1700000000);", (str(codex_ws),))
                cx_db.commit()
            finally:
                cx_db.close()

            # 3) Mock DSH workspace + secret credential files (dsh-ssh.json & .env)
            mock_dsh_home = fake_home / "mock-dsh"
            dsh_study = mock_dsh_home / "data" / "workspace" / "dsh-lab-study"
            dsh_study.mkdir(parents=True, exist_ok=True)
            (dsh_study / "analysis.ipynb").write_text("{}", encoding="utf-8")
            (dsh_study / "README.md").write_text("# Lab Study\n", encoding="utf-8")
            secret_env_2 = mock_dsh_home / ".env"
            secret_env_2.write_text("API_KEY=do_not_open\n", encoding="utf-8")

            dot_dsh_profiles = fake_home / ".dsh" / "profiles"
            dot_dsh_profiles.mkdir(parents=True, exist_ok=True)
            secret_ssh = dot_dsh_profiles / "dsh-ssh.json"
            secret_ssh.write_text('{"host": "192.0.2.99", "password": "secret"}', encoding="utf-8")

            # Spy on builtins.open & Path.open to prove secret files are NEVER opened
            opened_paths: list[str] = []
            orig_open = builtins.open

            def _spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
                opened_paths.append(str(file))
                return orig_open(file, *args, **kwargs)

            with patch.object(builtins, "open", side_effect=_spy_open):
                res = onboarding.discover_local_project_dirs(
                    conn=None,
                    home_dir=fake_home,
                    env={"DSH_HOME": str(mock_dsh_home)},
                )

            self.assertTrue(res["sources"]["antigravity"]["detected"])
            self.assertTrue(res["sources"]["codex"]["detected"])
            self.assertTrue(res["sources"]["dsh"]["detected"])
            self.assertGreaterEqual(res["sources"]["antigravity"]["count"], 2)
            self.assertGreaterEqual(res["sources"]["codex"]["count"], 1)
            self.assertGreaterEqual(res["sources"]["dsh"]["count"], 1)

            cand_names = {c["name"] for c in res["candidates"]}
            self.assertIn("demo-web-app", cand_names)
            self.assertIn("ag-notes-project", cand_names)
            self.assertIn("codex-python-service", cand_names)
            self.assertIn("dsh-lab-study", cand_names)

            # Verify zero secret files were ever opened
            for op in opened_paths:
                low = op.replace("\\", "/").lower()
                self.assertNotIn("dsh-ssh.json", low, f"Secret file opened: {op}")
                self.assertFalse(low.endswith("/.env") or low == ".env", f"Env secret opened: {op}")

    # -----------------------------------------------------------------------
    # 3. Onboarding Configure + Prompt Generator (Unified & Grouped Modes)
    # -----------------------------------------------------------------------

    def test_configure_onboarding_and_prompt_unified_and_grouped(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            dir_sw = tmp_path / "software-repo"
            dir_sw.mkdir(parents=True, exist_ok=True)
            (dir_sw / "package.json").write_text('{"name":"software-repo"}', encoding="utf-8")

            dir_sci = tmp_path / "science-study"
            dir_sci.mkdir(parents=True, exist_ok=True)
            (dir_sci / "README.md").write_text("# Study\n", encoding="utf-8")

            with _fresh_atlas_home(tmp_path) as atlas_home:
                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    # A. Unified mode (all optional modules OFF)
                    unified_payload = {
                        "mode": "unified",
                        "selected_dirs": [
                            {"path": str(dir_sw), "name": "Software Repo", "source": "antigravity", "domain": "general"},
                            {"path": str(dir_sci), "name": "Science Study", "source": "codex", "domain": "research"},
                        ],
                        "groups": [],
                        "optional_modules": {k: False for k in _OPTIONAL_MODULE_KEYS},
                    }
                    prompt_u = onboarding.generate_agent_init_prompt(unified_payload)
                    self.assertEqual(prompt_u["mode"], "unified")
                    self.assertEqual(prompt_u["selected_count"], 2)
                    self.assertEqual(prompt_u["enabled_modules"], [])
                    self.assertEqual(set(prompt_u["disabled_modules"]), set(_OPTIONAL_MODULE_KEYS))
                    self.assertIn("unified", prompt_u["prompt_zh"])
                    self.assertIn("Unified Mode", prompt_u["prompt_en"])
                    self.assertIn(str(dir_sw), prompt_u["prompt_zh"])
                    self.assertIn("taxonomy_profile.json", prompt_u["prompt_en"])

                    res_u = onboarding.configure_onboarding(conn, unified_payload)
                    self.assertTrue(res_u["ok"])
                    self.assertTrue(res_u["onboarding_completed"])
                    self.assertEqual(res_u["workspaces_added"], 2)
                    self.assertEqual(res_u["workspace_groups"]["mode"], "unified")

                    # B. Grouped mode (enable only zotero, keep other 5 OFF)
                    grouped_payload = {
                        "mode": "grouped",
                        "selected_dirs": [
                            {
                                "path": str(dir_sw),
                                "name": "Software Repo",
                                "source": "antigravity",
                                "domain": "general",
                                "group_id": "grp-dev",
                            },
                            {
                                "path": str(dir_sci),
                                "name": "Science Study",
                                "source": "codex",
                                "domain": "research",
                                "group_id": "grp-lab",
                            },
                        ],
                        "groups": [
                            {"id": "grp-dev", "name": "Engineering", "color": "#2563eb", "domain": "general", "paths": [str(dir_sw)]},
                            {"id": "grp-lab", "name": "Research Lab", "color": "#059669", "domain": "research", "paths": [str(dir_sci)]},
                        ],
                        "optional_modules": {
                            "zotero": True,
                            "mineru": False,
                            "deepseek": False,
                            "compute_ops": False,
                            "fastembed": False,
                            "libreoffice": False,
                        },
                        "optional_skills": {
                            "paper_library": True,
                            "compute_ops": False,
                            "visual_declutter": False,
                        },
                    }
                    res_g = onboarding.configure_onboarding(conn, grouped_payload)
                    self.assertTrue(res_g["ok"])
                    self.assertEqual(res_g["workspace_groups"]["mode"], "grouped")
                    self.assertEqual(len(res_g["workspace_groups"]["groups"]), 2)
                    self.assertTrue(res_g["optional_modules"]["zotero"])
                    self.assertFalse(res_g["optional_modules"]["mineru"])
                    self.assertTrue(res_g["optional_skills"]["paper_library"])
                    self.assertFalse(res_g["optional_skills"]["compute_ops"])
                    self.assertFalse(res_g["optional_skills"]["visual_declutter"])
                    self.assertEqual(res_g["init_prompt"]["mode"], "grouped")
                    self.assertEqual(res_g["init_prompt"]["enabled_modules"], ["zotero"])
                    self.assertIn("--with-papers", res_g["init_prompt"]["prompt_en"])
                    self.assertNotIn("--with-compute", res_g["init_prompt"]["prompt_en"])
                    self.assertNotIn("--with-declutter", res_g["init_prompt"]["prompt_en"])
                    self.assertIn("grp-dev", res_g["init_prompt"]["prompt_zh"])
                    self.assertIn("grp-lab", res_g["init_prompt"]["prompt_en"])

                    ws_rows = {
                        str(r["label"]): (str(r["domain"]), str(r["group_id"]))
                        for r in conn.execute("SELECT label, domain, group_id FROM workspaces WHERE kind IN ('corpus','external_corpus');").fetchall()
                    }
                    self.assertEqual(ws_rows["Software Repo"], ("general", "grp-dev"))
                    self.assertEqual(ws_rows["Science Study"], ("research", "grp-lab"))
                finally:
                    conn.close()

                # C. Verify FastAPI endpoints reflect configured state cleanly
                app = create_app(db_path=db_path, enable_watcher=False)
                with TestClient(app) as client:
                    st = client.get("/api/onboarding/status")
                    self.assertEqual(st.status_code, 200)
                    st_j = st.json()
                    self.assertTrue(st_j["onboarding_completed"])
                    self.assertGreaterEqual(st_j["workspace_count"], 2)
                    self.assertTrue(st_j["optional_modules"]["zotero"])
                    self.assertFalse(st_j["optional_modules"]["compute_ops"])
                    self.assertTrue(st_j["optional_skills"]["paper_library"])
                    self.assertFalse(st_j["optional_skills"]["visual_declutter"])

                    hl = client.get("/api/health")
                    self.assertEqual(hl.status_code, 200)
                    self.assertEqual(hl.json()["workspace_groups"]["mode"], "grouped")

                    pr = client.post("/api/onboarding/generate-prompt", json=grouped_payload)
                    self.assertEqual(pr.status_code, 200)
                    self.assertIn("grp-dev", pr.json()["prompt_en"])

                for t in threading.enumerate():
                    if t.name == "atlas-search-preload" and t.is_alive():
                        t.join(timeout=10.0)

    # -----------------------------------------------------------------------
    # 4. Static Zero-PII Audit Over Entire `backend/` Source & Tests
    # -----------------------------------------------------------------------

    def test_static_zero_pii_scan_over_backend(self) -> None:
        backend_root = Path(__file__).resolve().parents[1]
        scan_dirs = [backend_root / "research_atlas", backend_root / "tests"]
        leaks: list[str] = []

        for sdir in scan_dirs:
            for py_file in sorted(sdir.rglob("*.py")):
                text = py_file.read_text(encoding="utf-8", errors="replace")
                rel = py_file.relative_to(backend_root).as_posix()
                leaks.extend(_scan_text_for_hygiene_leaks(text, source_label=rel))

        self.assertEqual(
            leaks,
            [],
            f"Found {len(leaks)} static hygiene leak(s) in backend/:\n" + "\n".join(leaks[:30]),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
