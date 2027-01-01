"""Zero-PII automated regression tests for Multi-Workspace Onboarding, Group Isolation, Hygiene & Unlimited Peeks.

Covers:
  1. Non-destructive additive multi-workspace onboarding (`POST /api/onboarding/apply`, `POST /api/onboarding/prompt`,
     `onboarding.discover_local_project_dirs`, `onboarding.configure_onboarding`, `onboarding.generate_agent_init_prompt`):
     - Preserves existing workspaces, projects, `taxonomy_profile.json`, `optional_modules`, `optional_skills`, and `enable_embeddings`.
     - Persists every workspace in `selected_dirs` AND `groups[*].paths` into BOTH `settings.json` and SQLite `workspaces`.
     - Backfills `projects.group_id` and discovers `<dsh_root>/data/workspace` directly while filtering noise child dirs.
  2. Strict independent workspace group isolation across ALL REST endpoints:
     - `/api/graph`, `/api/overview`, `/api/projects`, `/api/search`, `/api/media`, `/api/media/organic`,
       `/api/slides/organic`, `/api/sessions`, `/api/sessions/locate`, `/api/hygiene`, `/api/apps/web`,
       `/api/webapps`, `/api/apps/overview`, and `/api/folder-tree`.
     - Enforces exact `#350` group+domain contract: `domain="research"` never leaks `general` workspaces,
       research group defaults to exact research subset, general group renders all its projects even on stale `domain="research"`.
  3. Cross-group auto-relation barrier (`relations.build_autonomous_relations`):
     - Infers intra-group links, NEVER creates cross-group `inferred_evidence` links, and preserves explicit `human` curated links.
  4. Agent root umbrella guard (`agent_indexer`) & group-scoped resurfacing (`ranking`).
  5. General-workspace noise/scratch hygiene, privacy blocking (`.keystore`/`.jks`/cookie DBs), bulk raster media guard,
     multi-workspace `seed_projects`, and `.ai|.pdf` cross-format pairing (`config`, `artifact_families`, `taxonomy`, `fs_indexer`, `media_indexer`).
  6. Unlimited multi-page Peek (`>=12` slides PPTX, `>=15` pages PDF) and strictly read-only privacy-guarded HTML Peek (`api.py`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi.testclient import TestClient

from research_atlas import (
    agent_indexer,
    artifact_families,
    config,
    deliverable_evidence,
    fs_indexer,
    media_indexer,
    onboarding,
    ranking,
    relations,
    search_engine,
    taxonomy,
)
from research_atlas.api import create_app
from research_atlas.schema import get_connection, init_db, upsert_search_doc, utc_now_iso


@contextlib.contextmanager
def _isolated_atlas_home(tmp_dir: Path) -> Iterator[Path]:
    home = tmp_dir / "atlas_home"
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


def _iso_days_ago(days: float) -> tuple[str, int]:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp() * 1e9)


def _join_preload_threads() -> None:
    for t in threading.enumerate():
        if t.name == "atlas-search-preload" and t.is_alive():
            t.join(timeout=10.0)


def _make_synthetic_pptx(path: Path, slide_count: int = 12) -> Path:
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>',
        )
        for idx in range(1, slide_count + 1):
            zf.writestr(
                f"ppt/slides/slide{idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Deck Slide {idx}</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
            )
    return path


def _make_synthetic_pdf(path: Path, page_count: int = 15) -> Path:
    import pymupdf

    doc = pymupdf.open()
    for idx in range(1, page_count + 1):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 96), f"Synthetic Multi-Page PDF - Page {idx}/{page_count}", fontsize=14)
    doc.save(str(path))
    doc.close()
    return path


def _make_tiny_png_bytes() -> bytes:
    from PIL import Image
    import io

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (30, 80, 140)).save(buf, format="PNG")
    return buf.getvalue()


def _make_interactive_canvas_html(title: str) -> str:
    js_body = (
        "const canvas = document.getElementById('viewport');"
        "const ctx = canvas.getContext('2d');"
        "let step = 0;"
        "function draw(){ ctx.clearRect(0,0,640,400); ctx.fillStyle='#0ea5a4'; ctx.fillRect(10+step,10,180,120); }"
        "function animate(){ step = (step + 1) % 100; draw(); requestAnimationFrame(animate); }"
        "document.getElementById('btn-play').addEventListener('click', animate);"
        "document.getElementById('slider').addEventListener('input', (e)=>{ step = Number(e.target.value); draw(); });"
        + ("/* interactive canvas simulation frame update loop */\n" * 60)
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body>"
        f"<h1>{title}</h1><canvas id='viewport' width='640' height='400'></canvas>"
        "<button id='btn-play'>Play</button><input id='slider' type='range' min='0' max='100' value='25'/>"
        f"<script>{js_body}</script></body></html>"
    )


class TestWorkspaceGroupIsolation(unittest.TestCase):
    def setUp(self) -> None:
        search_engine.invalidate_search_accelerator()

    def tearDown(self) -> None:
        search_engine.invalidate_search_accelerator()

    # -----------------------------------------------------------------------
    # 1. Non-Destructive Additive Multi-Workspace Onboarding + Prompt
    # -----------------------------------------------------------------------

    def test_additive_non_destructive_multi_workspace_onboarding_and_prompt(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            ws_res_dir = tmp_path / "academic-corpus"
            ws_res_dir.mkdir(parents=True, exist_ok=True)
            (ws_res_dir / "README.md").write_text("# Academic Corpus\n", encoding="utf-8")

            mock_home = tmp_path / "mock_user_home"
            dsh_root = mock_home / "mock-dsh"
            dsh_ws = dsh_root / "data" / "workspace"
            (dsh_ws / "engine-sim").mkdir(parents=True, exist_ok=True)
            (dsh_ws / "engine-sim" / "index.html").write_text("<html><title>Engine</title></html>", encoding="utf-8")
            (dsh_ws / "engine-sim" / "README.md").write_text("# Engine Sim\n", encoding="utf-8")
            (dsh_ws / "_scratch_dump").mkdir(parents=True, exist_ok=True)
            (dsh_ws / "old-backup-2026").mkdir(parents=True, exist_ok=True)
            (dsh_ws / "mineru-test-out").mkdir(parents=True, exist_ok=True)

            extra_group_only_dir = tmp_path / "side-lab-tools"
            extra_group_only_dir.mkdir(parents=True, exist_ok=True)
            (extra_group_only_dir / "pyproject.toml").write_text("[project]\nname='tools'\n", encoding="utf-8")

            # Verify discovery registers `<dsh_root>/data/workspace` itself and ignores noise child folders
            disc = onboarding.discover_local_project_dirs(
                conn=None,
                home_dir=mock_home,
                env={"DSH_HOME": str(dsh_root)},
            )
            disc_paths = {Path(c["path"]).resolve() for c in disc["candidates"]}
            disc_names = {c["name"] for c in disc["candidates"]}
            self.assertIn(dsh_ws.resolve(), disc_paths)
            self.assertIn("engine-sim", disc_names)
            self.assertNotIn("_scratch_dump", disc_names)
            self.assertNotIn("old-backup-2026", disc_names)
            self.assertNotIn("mineru-test-out", disc_names)

            with _isolated_atlas_home(tmp_path) as atlas_home:
                # Seed pre-existing settings, taxonomy_profile.json, DB workspace & project
                config.save_settings(
                    {
                        "onboarding_completed": True,
                        "default_corpus_workspace_id": "ws-research",
                        "default_corpus_root": str(ws_res_dir),
                        "enable_embeddings": True,
                        "optional_modules": {
                            "zotero": True,
                            "mineru": False,
                            "deepseek": True,
                            "compute_ops": False,
                            "fastembed": True,
                            "libreoffice": False,
                        },
                        "optional_skills": {
                            "paper_library": True,
                            "compute_ops": False,
                            "visual_declutter": True,
                        },
                        "workspaces": [
                            {
                                "id": "ws-research",
                                "label": "Academic Corpus",
                                "root_path": str(ws_res_dir),
                                "kind": "corpus",
                                "domain": "research",
                                "group_id": "grp-research",
                                "enabled": True,
                                "read_only": True,
                            }
                        ],
                        "workspace_groups": {
                            "mode": "grouped",
                            "active_group_id": "grp-research",
                            "groups": [
                                {
                                    "id": "grp-research",
                                    "name": "Research Studies",
                                    "color": "#059669",
                                    "domain": "research",
                                    "paths": [str(ws_res_dir)],
                                }
                            ],
                        },
                    }
                )
                profile_path = atlas_home / "taxonomy_profile.json"
                original_profile = {
                    "schema_version": 1,
                    "projects": [
                        {
                            "id": "proj-alpha-existing",
                            "workspace_id": "ws-research",
                            "group_id": "grp-research",
                            "name": "Alpha Existing Research",
                            "short_label": "Alpha",
                            "domain": "research",
                            "paths": [["Alpha", "primary", 95]],
                        }
                    ],
                    "knowledge_edges": [],
                }
                profile_path.write_text(json.dumps(original_profile, indent=2), encoding="utf-8")

                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    now = utc_now_iso()
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO workspaces (
                            id, label, root_path, kind, domain, group_id, read_only, enabled, syncthing_detected, created_at
                        ) VALUES ('ws-research', 'Academic Corpus', ?, 'corpus', 'research', '', 1, 1, 0, ?);
                        """,
                        (str(ws_res_dir), now),
                    )
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO projects (
                            id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                            group_id, verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json, created_at, updated_at
                        ) VALUES (
                            'proj-alpha-existing', 'ws-research', NULL, 'Alpha Existing Research', 'Alpha',
                            'Pre-existing project', 'own_primary', 'active', 'research', '', 0.9, 1, 0.4, '[]', '[]', ?, ?
                        );
                        """,
                        (now, now),
                    )
                    conn.commit()
                finally:
                    conn.close()

                app = create_app(db_path=db_path, enable_watcher=False)
                with TestClient(app) as client:
                    # Additive apply via `/api/onboarding/apply` alias:
                    # - Only submits the NEW DSH workspace in `selected_dirs` + an extra path ONLY in `groups[*].paths`
                    # - Omits `optional_modules`, `optional_skills`, `enable_embeddings` -> MUST preserve existing values!
                    apply_payload = {
                        "mode": "grouped",
                        "selected_dirs": [
                            {
                                "path": str(dsh_ws),
                                "name": "DSH Default Workspace",
                                "source": "dsh",
                                "domain": "general",
                                "group_id": "grp-dsh",
                            }
                        ],
                        "groups": [
                            {
                                "id": "grp-dsh",
                                "name": "DSH Workspace",
                                "color": "#2563eb",
                                "domain": "general",
                                "paths": [str(dsh_ws), str(extra_group_only_dir)],
                            }
                        ],
                    }
                    r_apply = client.post("/api/onboarding/apply", json=apply_payload)
                    self.assertEqual(r_apply.status_code, 200)
                    body = r_apply.json()
                    self.assertTrue(body["ok"])
                    self.assertEqual(body["workspace_groups"]["mode"], "grouped")

                    # Both pre-existing `grp-research` AND newly added `grp-dsh` must exist!
                    grp_ids = {g["id"] for g in body["workspace_groups"]["groups"]}
                    self.assertEqual(grp_ids, {"grp-research", "grp-dsh"})

                    # Existing optional_modules / optional_skills / enable_embeddings preserved!
                    self.assertTrue(body["optional_modules"]["zotero"])
                    self.assertTrue(body["optional_modules"]["deepseek"])
                    self.assertTrue(body["optional_modules"]["fastembed"])
                    self.assertTrue(body["optional_skills"]["paper_library"])
                    self.assertTrue(body["optional_skills"]["visual_declutter"])
                    self.assertTrue(config.load_settings().get("enable_embeddings"))

                    # `taxonomy_profile.json` and existing DB project completely untouched + `group_id` backfilled!
                    self.assertEqual(json.loads(profile_path.read_text(encoding="utf-8")), original_profile)

                    r_ws = client.get("/api/workspaces")
                    self.assertEqual(r_ws.status_code, 200)
                    ws_items = [w for w in r_ws.json()["items"] if w["kind"] in ("corpus", "external_corpus")]
                    ws_paths_db = {Path(w["root_path"]).resolve() for w in ws_items}
                    self.assertIn(ws_res_dir.resolve(), ws_paths_db)
                    self.assertIn(dsh_ws.resolve(), ws_paths_db)
                    self.assertIn(extra_group_only_dir.resolve(), ws_paths_db)

                    ws_settings = config.load_settings().get("workspaces", [])
                    ws_paths_cfg = {Path(w["root_path"]).resolve() for w in ws_settings if w.get("root_path")}
                    self.assertIn(ws_res_dir.resolve(), ws_paths_cfg)
                    self.assertIn(dsh_ws.resolve(), ws_paths_cfg)
                    self.assertIn(extra_group_only_dir.resolve(), ws_paths_cfg)

                    # Verify project group_id backfill
                    c_chk = get_connection(db_path, read_only=True)
                    try:
                        prow = c_chk.execute(
                            "SELECT id, group_id FROM projects WHERE id = 'proj-alpha-existing';"
                        ).fetchone()
                        self.assertIsNotNone(prow)
                        self.assertEqual(str(prow["group_id"]), "grp-research")
                    finally:
                        c_chk.close()

                    # Verify `/api/onboarding/prompt` alias returns additive guidance + noise filtering + verification
                    r_pr = client.post("/api/onboarding/prompt", json=apply_payload)
                    self.assertEqual(r_pr.status_code, 200)
                    pr_body = r_pr.json()
                    for lang_key in ("prompt_zh", "prompt_en"):
                        txt = pr_body[lang_key]
                        self.assertIn("taxonomy_profile.json", txt)
                        self.assertIn("workspace_id", txt)
                        self.assertIn("group_id", txt)
                        self.assertIn("grp-dsh", txt)
                        self.assertIn("/api/health", txt)
                    self.assertIn("增量合并", pr_body["prompt_zh"])
                    self.assertIn("Additive", pr_body["prompt_en"])

                _join_preload_threads()

    # -----------------------------------------------------------------------
    # 2. Strict Independent Workspace Group Isolation Across ALL Endpoints
    # -----------------------------------------------------------------------

    def test_strict_independent_workspace_group_isolation_across_all_apis(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            ws_res_dir = tmp_path / "ws_research"
            ws_gen_dir = tmp_path / "ws_general"
            ws_res_dir.mkdir(parents=True, exist_ok=True)
            ws_gen_dir.mkdir(parents=True, exist_ok=True)

            # Create real tiny files on disk for folder-tree / html / media checks
            (ws_res_dir / "res_a_notes.md").write_text("# Research Alpha sharedterm\n", encoding="utf-8")
            (ws_res_dir / "res_app.html").write_text(_make_interactive_canvas_html("Research Viewer"), encoding="utf-8")
            (ws_res_dir / "res_img.png").write_bytes(_make_tiny_png_bytes())
            (ws_gen_dir / "gen_x_notes.md").write_text("# General Engine sharedterm\n", encoding="utf-8")
            (ws_gen_dir / "gen_app.html").write_text(_make_interactive_canvas_html("General Simulator"), encoding="utf-8")
            (ws_gen_dir / "gen_img.png").write_bytes(_make_tiny_png_bytes())

            with _isolated_atlas_home(tmp_path) as atlas_home:
                config.save_settings(
                    {
                        "onboarding_completed": True,
                        "default_corpus_workspace_id": "ws-research",
                        "default_corpus_root": str(ws_res_dir),
                        "workspaces": [
                            {
                                "id": "ws-research",
                                "label": "Research Workspace",
                                "root_path": str(ws_res_dir),
                                "kind": "corpus",
                                "domain": "research",
                                "group_id": "grp-research",
                                "enabled": True,
                                "read_only": True,
                            },
                            {
                                "id": "ws-general",
                                "label": "General Workspace",
                                "root_path": str(ws_gen_dir),
                                "kind": "external_corpus",
                                "domain": "general",
                                "group_id": "grp-general",
                                "enabled": True,
                                "read_only": True,
                            },
                        ],
                        "workspace_groups": {
                            "mode": "grouped",
                            "active_group_id": "grp-research",
                            "groups": [
                                {
                                    "id": "grp-research",
                                    "name": "Research Group",
                                    "color": "#059669",
                                    "domain": "research",
                                    "paths": [str(ws_res_dir)],
                                },
                                {
                                    "id": "grp-general",
                                    "name": "General Group",
                                    "color": "#2563eb",
                                    "domain": "general",
                                    "paths": [str(ws_gen_dir)],
                                },
                            ],
                        },
                    }
                )

                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    now = utc_now_iso()
                    mtime_iso, mtime_ns = _iso_days_ago(1.0)
                    for wid, lbl, rpath, kind, dom, gid in (
                        ("ws-research", "Research Workspace", str(ws_res_dir), "corpus", "research", "grp-research"),
                        ("ws-general", "General Workspace", str(ws_gen_dir), "external_corpus", "general", "grp-general"),
                    ):
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO workspaces (
                                id, label, root_path, kind, domain, group_id, read_only, enabled,
                                file_count, total_bytes, syncthing_detected, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, 3, 2048, 0, ?);
                            """,
                            (wid, lbl, rpath, kind, dom, gid, now),
                        )

                    for pid, wid, name, short_lbl, dom, gid in (
                        ("proj-res-a", "ws-research", "Research Study A", "ResA", "research", "grp-research"),
                        ("proj-res-b", "ws-research", "Research Study B", "ResB", "research", "grp-research"),
                        ("proj-course-c", "ws-research", "Graduate Coursework C", "CourseC", "coursework", "grp-research"),
                        ("proj-gen-x", "ws-general", "General App X", "GenX", "general", "grp-general"),
                        ("proj-gen-y", "ws-general", "General Tool Y", "GenY", "general", "grp-general"),
                    ):
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO projects (
                                id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                                group_id, verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                                file_count, active_size_bytes, last_activity_at, created_at, updated_at
                            ) VALUES (?, ?, NULL, ?, ?, 'Synthetic project', 'own_primary', 'active', ?, ?,
                                      0.90, 0, 0.50, '[]', '[]', 2, 1024, ?, ?, ?);
                            """,
                            (pid, wid, name, short_lbl, dom, gid, now, now, now),
                        )

                    # Intra-group edges + one intentionally leaked cross-group edge in DB to prove API strips it
                    for src, tgt, lbl in (
                        ("proj-res-a", "proj-res-b", "ResA -> ResB"),
                        ("proj-gen-x", "proj-gen-y", "GenX -> GenY"),
                        ("proj-res-a", "proj-gen-x", "Leaked Cross Group"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO knowledge_edges (
                                source_kind, source_id, target_kind, target_id,
                                edge_type, label, weight, evidence_anchor, valid_at, created_at
                            ) VALUES ('project', ?, 'project', ?, 'supports', ?, 0.85, 'test', ?, ?);
                            """,
                            (src, tgt, lbl, now, now),
                        )

                    # Files + Search Docs in both groups containing `sharedterm`
                    file_specs = [
                        ("f-res-doc", "ws-research", "proj-res-a", "res_a_notes.md", str(ws_res_dir / "res_a_notes.md"), ".md", "research", "doc"),
                        ("f-res-pptx", "ws-research", "proj-res-a", "res_deck.pptx", str(ws_res_dir / "res_deck.pptx"), ".pptx", "research", "slide"),
                        ("f-res-img", "ws-research", "proj-res-b", "res_img.png", str(ws_res_dir / "res_img.png"), ".png", "research", "image"),
                        ("f-res-html", "ws-research", "proj-res-a", "res_app.html", str(ws_res_dir / "res_app.html"), ".html", "research", "doc"),
                        ("f-gen-doc", "ws-general", "proj-gen-x", "gen_x_notes.md", str(ws_gen_dir / "gen_x_notes.md"), ".md", "general", "doc"),
                        ("f-gen-pptx", "ws-general", "proj-gen-x", "gen_deck.pptx", str(ws_gen_dir / "gen_deck.pptx"), ".pptx", "general", "slide"),
                        ("f-gen-img", "ws-general", "proj-gen-y", "gen_img.png", str(ws_gen_dir / "gen_img.png"), ".png", "general", "image"),
                        ("f-gen-html", "ws-general", "proj-gen-x", "gen_app.html", str(ws_gen_dir / "gen_app.html"), ".html", "general", "doc"),
                    ]
                    for fid, wid, pid, nm, absp, ext, dom, mod in file_specs:
                        conn.execute(
                            """
                            INSERT INTO files (
                                id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                                size_bytes, mtime_ns, mtime_iso, archetype, modality, verification_tier,
                                verify_weight, is_canonical, is_regenerable, is_excluded, one_line_abstract, indexed_at
                            ) VALUES (?, ?, ?, ?, ?, '', ?, ?, 512, ?, ?, 'manuscript', ?, 'canonical', 0.9, 1, 0, 0, ?, ?);
                            """,
                            (fid, wid, pid, nm, absp, nm, ext, mtime_ns, mtime_iso, mod, f"{nm} sharedterm", now),
                        )
                        upsert_search_doc(
                            conn,
                            entity_kind="file",
                            entity_id=fid,
                            workspace_id=wid,
                            project_id=pid,
                            domain=dom,
                            modality=mod,
                            title=nm,
                            subtitle="",
                            abstract=f"{nm} sharedterm",
                            body=f"{nm} sharedterm content",
                            jieba_tokens=f"{nm} sharedterm",
                            rel_path=nm,
                            abs_path=absp,
                            verify_weight=0.9,
                            is_canonical=1,
                            updated_at=mtime_iso,
                        )

                    # Media assets in both groups
                    for mid, fid, wid, pid in (
                        ("m-res-1", "f-res-img", "ws-research", "proj-res-b"),
                        ("m-gen-1", "f-gen-img", "ws-general", "proj-gen-y"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO media_assets (
                                id, file_id, workspace_id, project_id, modality, format, width_px, height_px,
                                magnification, inherited_caption, indexed_at
                            ) VALUES (?, ?, ?, ?, 'tem', 'png', 512, 512, '50 kx', 'Synthetic microscopy frame', ?);
                            """,
                            (mid, fid, wid, pid, now),
                        )

                    # PPT slides in both groups
                    for sid, fid, pid, title in (
                        ("sl-res-1", "f-res-pptx", "proj-res-a", "Research Deck Slide 1"),
                        ("sl-gen-1", "f-gen-pptx", "proj-gen-x", "General Deck Slide 1"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO ppt_slides (
                                id, file_id, project_id, slide_no, title, body_text, indexed_at
                            ) VALUES (?, ?, ?, 1, ?, 'Slide body content', ?);
                            """,
                            (sid, fid, pid, title, now),
                        )

                    # Conversations + anchors in both groups
                    for cid, wid, pid, dom, title in (
                        ("conv-res-1", "ws-research", "proj-res-a", "research", "Research Pivot Session"),
                        ("conv-gen-1", "ws-general", "proj-gen-x", "general", "General Pivot Session"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO conversations (
                                id, workspace_id, agent, native_id, project_id, domain, title, preview,
                                step_count, last_modified_at, deep_link_uri, indexed_at
                            ) VALUES (?, ?, 'codex', ?, ?, ?, ?, 'pivot summary', 5, ?, 'codex://t', ?);
                            """,
                            (cid, wid, cid, pid, dom, title, now, now),
                        )
                        aid = f"anc-{cid}"
                        conn.execute(
                            """
                            INSERT INTO conversation_anchors (
                                id, conversation_id, project_id, agent, domain, anchor_kind,
                                step_index, role, title, summary, excerpt, signal_score, content_hash, created_at
                            ) VALUES (?, ?, ?, 'codex', ?, 'conclusion', 2, 'assistant', ?, 'pivotkey decision', 'pivotkey excerpt', 0.9, ?, ?);
                            """,
                            (aid, cid, pid, dom, f"{title} pivotkey", f"hash-{aid}", now),
                        )
                        upsert_search_doc(
                            conn,
                            entity_kind="anchor",
                            entity_id=aid,
                            workspace_id=wid,
                            project_id=pid,
                            domain=dom,
                            modality="anchor",
                            title=f"{title} pivotkey",
                            subtitle="",
                            abstract="pivotkey decision",
                            body="pivotkey excerpt",
                            jieba_tokens="pivotkey decision",
                            rel_path="",
                            abs_path="",
                            verify_weight=0.9,
                            is_canonical=1,
                            updated_at=now,
                        )

                    # Hygiene findings in both groups
                    for hid, wid, pid, title in (
                        ("hyg-res-1", "ws-research", "proj-res-a", "Research Duplicate Cluster"),
                        ("hyg-gen-1", "ws-general", "proj-gen-x", "General Scratch Cluster"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO hygiene_findings (
                                id, workspace_id, project_id, finding_type, severity, title, detail,
                                wasted_bytes, item_count, sample_paths_json, recommendation, is_dismissed, detected_at
                            ) VALUES (?, ?, ?, 'exact_duplicate', 'warning', ?, 'Synthetic finding', 4096, 2, '[]', 'Review', 0, ?);
                            """,
                            (hid, wid, pid, title, now),
                        )

                    # Web apps in both groups
                    for waid, fid, pid, absp, relp, title in (
                        ("wa-res-1", "f-res-html", "proj-res-a", str(ws_res_dir / "res_app.html"), "res_app.html", "Research Viewer"),
                        ("wa-gen-1", "f-gen-html", "proj-gen-x", str(ws_gen_dir / "gen_app.html"), "gen_app.html", "General Simulator"),
                    ):
                        conn.execute(
                            """
                            INSERT INTO web_apps (
                                id, file_id, abs_path, rel_path, source_origin, name, title, summary,
                                app_kind, app_kind_label, project_id, sha256, size_bytes, created_at, updated_at,
                                auto_tags_json, stack_key, preview_status, is_verified, is_canonical, is_missing, indexed_at
                            ) VALUES (?, ?, ?, ?, 'workspace', ?, ?, 'Interactive app', 'webgl_3d', '3D', ?, ?, 512, ?, ?,
                                      '[]', ?, 'ready', 1, 1, 0, ?);
                            """,
                            (waid, fid, absp, relp, Path(relp).name, title, pid, waid * 4, now, now, f"stack-{waid}", now),
                        )
                    conn.commit()
                finally:
                    conn.close()

                app = create_app(db_path=db_path, enable_watcher=False)
                with TestClient(app) as client:
                    # A. /api/graph isolation
                    g_res_default = client.get("/api/graph?domain=research").json()
                    res_pids_default = {n["id"] for n in g_res_default["nodes"] if n["kind"] == "project"}
                    self.assertEqual(res_pids_default, {"proj-res-a", "proj-res-b"})

                    g_res_grp = client.get("/api/graph?group_id=grp-research&domain=research").json()
                    self.assertEqual({n["id"] for n in g_res_grp["nodes"] if n["kind"] == "project"}, {"proj-res-a", "proj-res-b"})
                    for e in g_res_grp["edges"]:
                        self.assertNotIn("proj-gen-x", (e["source"], e["target"]))

                    g_res_all = client.get("/api/graph?group_id=grp-research&domain=all").json()
                    self.assertEqual(
                        {n["id"] for n in g_res_all["nodes"] if n["kind"] == "project"},
                        {"proj-res-a", "proj-res-b", "proj-course-c"},
                    )

                    # General group MUST render all its projects even when caller passes stale `domain=research`!
                    for qs in (
                        "group_id=grp-general",
                        "group_id=grp-general&domain=research",
                        "group_id=grp-general&domain=all",
                    ):
                        g_gen = client.get(f"/api/graph?{qs}").json()
                        self.assertEqual(
                            {n["id"] for n in g_gen["nodes"] if n["kind"] == "project"},
                            {"proj-gen-x", "proj-gen-y"},
                            f"Failed graph general isolation for {qs}",
                        )
                        for e in g_gen["edges"]:
                            self.assertNotIn("proj-res-a", (e["source"], e["target"]))

                    # B. /api/projects isolation
                    p_res = client.get("/api/projects?group_id=grp-research&domain=research").json()
                    self.assertEqual({p["id"] for p in p_res["items"]}, {"proj-res-a", "proj-res-b"})
                    p_gen = client.get("/api/projects?group_id=grp-general&domain=research").json()
                    self.assertEqual({p["id"] for p in p_gen["items"]}, {"proj-gen-x", "proj-gen-y"})

                    # C. /api/overview isolation (active_radar, resurface_orbit, critical_hygiene, recent_anchors, resonance peers)
                    ov_res = client.get("/api/overview?group_id=grp-research&domain=research").json()
                    ov_res_cards = (ov_res.get("active_radar") or []) + (ov_res.get("resurface_orbit") or [])
                    ov_res_pids = {p["id"] for p in ov_res_cards}
                    self.assertEqual(ov_res_pids, {"proj-res-a", "proj-res-b"})
                    self.assertEqual({h["id"] for h in ov_res["critical_hygiene"]}, {"hyg-res-1"})
                    self.assertEqual(ov_res["totals"]["projects"], 2)
                    for p in ov_res_cards:
                        for peer in p.get("resonance_peers") or []:
                            self.assertNotIn(peer.get("project_id"), ("proj-gen-x", "proj-gen-y"))

                    ov_gen = client.get("/api/overview?group_id=grp-general&domain=research").json()
                    ov_gen_cards = (ov_gen.get("active_radar") or []) + (ov_gen.get("resurface_orbit") or [])
                    self.assertEqual({p["id"] for p in ov_gen_cards}, {"proj-gen-x", "proj-gen-y"})
                    self.assertEqual({h["id"] for h in ov_gen["critical_hygiene"]}, {"hyg-gen-1"})
                    self.assertEqual(ov_gen["totals"]["projects"], 2)

                    # D. /api/search isolation (domain=research never leaks general; group_id strictly isolates hits & project_network)
                    s_res_dom = client.get("/api/search?q=sharedterm&domain=research").json()
                    self.assertTrue(s_res_dom["hits"])
                    for h in s_res_dom["hits"]:
                        self.assertEqual(h["workspace_id"], "ws-research")

                    s_gen_grp = client.get("/api/search?q=sharedterm&group_id=grp-general").json()
                    self.assertTrue(s_gen_grp["hits"])
                    for h in s_gen_grp["hits"]:
                        self.assertEqual(h["workspace_id"], "ws-general")
                    for pn_p in (s_gen_grp.get("project_network") or {}).get("projects") or []:
                        self.assertIn(pn_p.get("project_id") or pn_p.get("id"), {"proj-gen-x", "proj-gen-y"})

                    # E. /api/media + /api/media/organic + /api/slides/organic isolation
                    med_res = client.get("/api/media?group_id=grp-research").json()
                    self.assertEqual({m["id"] for m in med_res["items"]}, {"m-res-1"})
                    med_gen = client.get("/api/media?group_id=grp-general").json()
                    self.assertEqual({m["id"] for m in med_gen["items"]}, {"m-gen-1"})

                    org_res = client.get("/api/media/organic?group_id=grp-research").json()
                    self.assertEqual(org_res["total_assets"], 1)
                    self.assertEqual(org_res["fov_groups"][0]["project_id"], "proj-res-b")
                    org_gen = client.get("/api/media/organic?group_id=grp-general").json()
                    self.assertEqual(org_gen["total_assets"], 1)
                    self.assertEqual(org_gen["fov_groups"][0]["project_id"], "proj-gen-y")

                    sl_res = client.get("/api/slides/organic?group_id=grp-research").json()
                    self.assertEqual({d["file_id"] for d in sl_res["decks"]}, {"f-res-pptx"})
                    sl_gen = client.get("/api/slides/organic?group_id=grp-general").json()
                    self.assertEqual({d["file_id"] for d in sl_gen["decks"]}, {"f-gen-pptx"})

                    # F. /api/sessions + /api/sessions/locate isolation
                    sess_res = client.get("/api/sessions?group_id=grp-research").json()
                    self.assertEqual({s["id"] for s in sess_res["items"]}, {"conv-res-1"})
                    sess_gen = client.get("/api/sessions?group_id=grp-general").json()
                    self.assertEqual({s["id"] for s in sess_gen["items"]}, {"conv-gen-1"})

                    loc_res = client.get("/api/sessions/locate?q=pivotkey&group_id=grp-research").json()
                    self.assertTrue(loc_res["hits"])
                    self.assertTrue(all(h["project_id"] == "proj-res-a" for h in loc_res["hits"]))
                    loc_gen = client.get("/api/sessions/locate?q=pivotkey&group_id=grp-general").json()
                    self.assertTrue(loc_gen["hits"])
                    self.assertTrue(all(h["project_id"] == "proj-gen-x" for h in loc_gen["hits"]))

                    # G. /api/hygiene isolation
                    hyg_res = client.get("/api/hygiene?group_id=grp-research").json()
                    self.assertEqual({h["id"] for h in hyg_res["items"]}, {"hyg-res-1"})
                    hyg_gen = client.get("/api/hygiene?group_id=grp-general").json()
                    self.assertEqual({h["id"] for h in hyg_gen["items"]}, {"hyg-gen-1"})

                    # H. /api/apps/web + /api/webapps + /api/apps/overview + /api/folder-tree aliases
                    wa_res = client.get("/api/apps/web?group_id=grp-research").json()
                    self.assertEqual({w["id"] for w in wa_res["items"]}, {"wa-res-1"})
                    wa_gen = client.get("/api/webapps?group_id=grp-general").json()
                    self.assertEqual({w["id"] for w in wa_gen["items"]}, {"wa-gen-1"})
                    wa_ov = client.get("/api/apps/overview?group_id=grp-general")
                    self.assertEqual(wa_ov.status_code, 200)
                    wa_ov_j = wa_ov.json()
                    self.assertEqual({w["id"] for w in wa_ov_j["web_apps"]["items"]}, {"wa-gen-1"})
                    self.assertEqual(wa_ov_j["counts"]["web_apps"], 1)

                    ft_gen = client.get("/api/folder-tree?workspace_id=ws-general")
                    self.assertEqual(ft_gen.status_code, 200)
                    ft_names = {f["name"] for f in ft_gen.json()["files"]}
                    self.assertIn("gen_x_notes.md", ft_names)
                    self.assertNotIn("res_a_notes.md", ft_names)

                _join_preload_threads()

    # -----------------------------------------------------------------------
    # 3. Autonomous Relations Cross-Group Barrier & Curated Edge Preservation
    # -----------------------------------------------------------------------

    def test_autonomous_relations_blocks_cross_group_and_preserves_human_edges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            db_path = init_db(tmp_path / "relations_iso.db")
            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                mtime_iso, mtime_ns = _iso_days_ago(2.0)
                conn.execute(
                    "INSERT INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-r', 'R', '/r', 'corpus', 'research', 'grp-r', 1, ?);",
                    (now,),
                )
                conn.execute(
                    "INSERT INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-g', 'G', '/g', 'external_corpus', 'general', 'grp-g', 1, ?);",
                    (now,),
                )
                for pid, wid, dom, gid in (
                    ("p-r1", "ws-r", "research", "grp-r"),
                    ("p-r2", "ws-r", "research", "grp-r"),
                    ("p-g1", "ws-g", "general", "grp-g"),
                    ("p-g2", "ws-g", "general", "grp-g"),
                ):
                    conn.execute(
                        """
                        INSERT INTO projects (
                            id, workspace_id, name, short_label, summary, ownership, status, domain, group_id,
                            verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'test', 'own_primary', 'active', ?, ?, 0.9, 0, 0.2, '[]', '[]', ?, ?);
                        """,
                        (pid, wid, pid.upper(), pid.upper(), dom, gid, now, now),
                    )

                # Identical SHA-256 artifact copied across ALL 4 projects (intra-group + cross-group)
                shared_sha = "a" * 64
                for idx, (fid, wid, pid) in enumerate(
                    (("fr1", "ws-r", "p-r1"), ("fr2", "ws-r", "p-r2"), ("fg1", "ws-g", "p-g1"), ("fg2", "ws-g", "p-g2")),
                    start=1,
                ):
                    conn.execute(
                        """
                        INSERT INTO files (
                            id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                            size_bytes, mtime_ns, mtime_iso, full_sha256, archetype, modality,
                            verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded, indexed_at
                        ) VALUES (?, ?, ?, ?, ?, '', ?, '.pdf', 65536, ?, ?, ?, 'manuscript', 'doc',
                                  'canonical', 0.9, 1, 0, 0, ?);
                        """,
                        (fid, wid, pid, f"shared_{idx}.pdf", f"/mock/shared_{idx}.pdf", f"shared_{idx}.pdf", mtime_ns, mtime_iso, shared_sha, now),
                    )

                # Conversation in p-r1 referencing files in BOTH p-r2 (same group) and p-g1 (foreign group)
                conn.execute(
                    """
                    INSERT INTO conversations (
                        id, workspace_id, agent, native_id, project_id, domain, title, preview,
                        step_count, last_modified_at, deep_link_uri, indexed_at
                    ) VALUES ('c-r1', 'ws-r', 'codex', 'c-r1', 'p-r1', 'research', 'Cross Citation Session', 'test', 3, ?, 'codex://c1', ?);
                    """,
                    (now, now),
                )
                for tgt_fid in ("fr2", "fg1"):
                    conn.execute(
                        """
                        INSERT INTO knowledge_edges (
                            source_kind, source_id, target_kind, target_id,
                            edge_type, label, weight, evidence_anchor, valid_at, created_at
                        ) VALUES ('conversation', 'c-r1', 'file', ?, 'mentions_file', 'ref', 0.8, 'c-r1', ?, ?);
                        """,
                        (tgt_fid, now, now),
                    )

                # Explicit human-curated cross-group edge MUST survive reconcile!
                relations.upsert_curated_relation(
                    conn,
                    source_project_id="p-r1",
                    target_project_id="p-g1",
                    edge_type="supports",
                    label="Human Verified Cross-Group Bridge",
                    origin="human",
                    weight=0.95,
                )
                conn.commit()

                stats = relations.build_autonomous_relations(conn)
                self.assertGreaterEqual(stats["inferred_edges_upserted"], 2)

                proj_edges = conn.execute(
                    """
                    SELECT source_id, target_id, origin, label
                    FROM knowledge_edges
                    WHERE source_kind = 'project' AND target_kind = 'project';
                    """
                ).fetchall()
                pairs_inferred = {
                    tuple(sorted((str(r["source_id"]), str(r["target_id"]))))
                    for r in proj_edges
                    if str(r["origin"] or "") == "inferred_evidence"
                }
                # Intra-group links inferred in both groups
                self.assertIn(("p-r1", "p-r2"), pairs_inferred)
                self.assertIn(("p-g1", "p-g2"), pairs_inferred)
                # ZERO cross-group auto-inferred links!
                for a, b in pairs_inferred:
                    self.assertEqual(a.split("-")[1][0], b.split("-")[1][0], f"Cross-group auto-edge leaked: {(a, b)}")

                # Human-curated cross-group link survived!
                human_edges = [
                    r for r in proj_edges
                    if str(r["origin"] or "") == "human" and str(r["source_id"]) == "p-r1" and str(r["target_id"]) == "p-g1"
                ]
                self.assertEqual(len(human_edges), 1)
                self.assertEqual(str(human_edges[0]["label"]), "Human Verified Cross-Group Bridge")
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 4. Agent Umbrella Guard & Group-Scoped Ranking Resurfacing
    # -----------------------------------------------------------------------

    def test_agent_umbrella_guard_and_ranking_group_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            res_root = tmp_path / "res_root"
            gen_root = tmp_path / "gen_root"
            res_root.mkdir(parents=True, exist_ok=True)
            gen_root.mkdir(parents=True, exist_ok=True)

            # A. Agent root umbrella guard: general workspace root MUST NOT get hijacked into research umbrella
            with _isolated_atlas_home(tmp_path) as atlas_home:
                config.save_settings(
                    {
                        "default_corpus_workspace_id": "ws-research",
                        "default_corpus_root": str(res_root),
                    }
                )
                (atlas_home / "taxonomy_profile.json").write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "classification_rules": {"default_corpus_umbrella_id": "proj-res-umbrella"},
                            "projects": [
                                {
                                    "id": "proj-res-umbrella",
                                    "workspace_id": "ws-research",
                                    "name": "Research Umbrella",
                                    "domain": "research",
                                    "paths": [["research", "primary", 90]],
                                },
                                {
                                    "id": "proj-gen-app",
                                    "workspace_id": "ws-general",
                                    "name": "General App",
                                    "domain": "general",
                                    "paths": [["gen-app", "primary", 90]],
                                },
                            ],
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                db_m = init_db(atlas_home / "agent_guard.db")
                cm = get_connection(db_m, read_only=False)
                try:
                    now_m = utc_now_iso()
                    cm.execute(
                        "INSERT OR REPLACE INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-research', 'R', ?, 'corpus', 'research', 'grp-r', 1, ?);",
                        (str(res_root), now_m),
                    )
                    cm.execute(
                        "INSERT OR REPLACE INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-general', 'G', ?, 'external_corpus', 'general', 'grp-g', 1, ?);",
                        (str(gen_root), now_m),
                    )
                    taxonomy.seed_projects(cm, "ws-research")
                    taxonomy.seed_projects(cm, "ws-general")
                    matcher = taxonomy.ProjectPathMatcher.from_db(cm, "ws-research")
                    proj_domains = {"proj-res-umbrella": "research", "proj-gen-app": "general"}
                    ws_roots = [
                        ("ws-research", res_root.as_posix().rstrip("/"), "research"),
                        ("ws-general", gen_root.as_posix().rstrip("/"), "general"),
                    ]
                    pid_gen_root, dom_gen_root = agent_indexer._classify_path_project_and_domain(
                        [str(gen_root)],
                        matcher,
                        proj_domains,
                        ws_roots=ws_roots,
                    )
                    self.assertIsNone(pid_gen_root)
                    self.assertEqual(dom_gen_root, "general")

                    # Contrast: default research workspace root still cleanly resolves to research umbrella
                    pid_res_root, dom_res_root = agent_indexer._classify_path_project_and_domain(
                        [str(res_root)],
                        matcher,
                        proj_domains,
                        ws_roots=ws_roots,
                    )
                    self.assertEqual(pid_res_root, "proj-res-umbrella")
                    self.assertEqual(dom_res_root, "research")
                finally:
                    cm.close()

            # B. Ranking group isolation: high-velocity general group must NOT skew research group context similarity
            db_path = init_db(tmp_path / "rank_iso.db")
            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                old_iso, old_ns = _iso_days_ago(25.0)
                recent_iso, recent_ns = _iso_days_ago(0.5)
                conn.execute(
                    "INSERT INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-r', 'R', '/r', 'corpus', 'research', 'grp-r', 1, ?);",
                    (now,),
                )
                conn.execute(
                    "INSERT INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-g', 'G', '/g', 'external_corpus', 'general', 'grp-g', 1, ?);",
                    (now,),
                )
                for pid, wid, dom, gid, summary in (
                    ("p-r1", "ws-r", "research", "grp-r", "thermal diffusion kinetics lattice"),
                    ("p-r2", "ws-r", "research", "grp-r", "turbine engine compressor workflow"),
                ):
                    conn.execute(
                        """
                        INSERT INTO projects (
                            id, workspace_id, name, short_label, summary, ownership, status, domain, group_id,
                            verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                            last_activity_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'own_primary', 'active', ?, ?, 0.9, 0, 0.5, '[]', '[]', ?, ?, ?);
                        """,
                        (pid, wid, pid, pid, summary, dom, gid, old_iso, now, now),
                    )
                conn.commit()
                ranking.recompute_ranking(conn)
                before_scores = {
                    str(r["project_id"]): (float(r["context_similarity"]), float(r["s_resurf"]))
                    for r in conn.execute("SELECT project_id, context_similarity, s_resurf FROM ranking_state;").fetchall()
                }

                # Inject a very active general project in `grp-g` sharing tokens with `p-r2`
                conn.execute(
                    """
                    INSERT INTO projects (
                        id, workspace_id, name, short_label, summary, ownership, status, domain, group_id,
                        verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                        last_activity_at, created_at, updated_at
                    ) VALUES ('p-g-hot', 'ws-g', 'Hot General', 'HotG', 'turbine engine compressor workflow',
                              'own_primary', 'active', 'general', 'grp-g', 0.9, 0, 0.8, '[]', '["turbine","compressor"]', ?, ?, ?);
                    """,
                    (recent_iso, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO files (
                        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                        size_bytes, mtime_ns, mtime_iso, archetype, modality, verification_tier,
                        verify_weight, is_canonical, is_regenerable, is_excluded, indexed_at
                    ) VALUES ('f-hot-1', 'ws-g', 'p-g-hot', 'turbine_compressor_workflow.py', '/g/turbine_compressor_workflow.py',
                              '', 'turbine_compressor_workflow.py', '.py', 1024, ?, ?, 'code', 'code', 'canonical', 0.9, 1, 0, 0, ?);
                    """,
                    (recent_ns, recent_iso, now),
                )
                conn.commit()
                ranking.recompute_ranking(conn)
                after_scores = {
                    str(r["project_id"]): (float(r["context_similarity"]), float(r["s_resurf"]))
                    for r in conn.execute("SELECT project_id, context_similarity, s_resurf FROM ranking_state;").fetchall()
                }
                self.assertAlmostEqual(before_scores["p-r2"][0], after_scores["p-r2"][0], places=6)
                self.assertAlmostEqual(before_scores["p-r2"][1], after_scores["p-r2"][1], places=6)
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 5. General-Workspace Noise/Scratch Hygiene, Privacy & `.ai|.pdf` Pairing
    # -----------------------------------------------------------------------

    def test_general_workspace_noise_scratch_hygiene_and_ai_pdf_pairing(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            ws_gen = tmp_path / "general_ws"
            ws_gen.mkdir(parents=True, exist_ok=True)

            # 1) Genuine project folders (one seeded via multi-workspace taxonomy_profile, one auto-discovered)
            proj_alpha = ws_gen / "vector-poster-kit"
            proj_alpha.mkdir(parents=True, exist_ok=True)
            (proj_alpha / "README.md").write_text("# Vector Poster Kit\n", encoding="utf-8")
            (proj_alpha / "diagram_v1.ai").write_bytes(b"%!PS-Adobe-3.0\n%%Title: Poster\n")
            (proj_alpha / "diagram_v1.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            (proj_alpha / "render.py").write_text("print('render')\n", encoding="utf-8")
            (proj_alpha / "assets").mkdir(exist_ok=True)
            (proj_alpha / "assets" / "ui_button_icon.png").write_bytes(_make_tiny_png_bytes())

            proj_beta = ws_gen / "kinetics-webapp"
            proj_beta.mkdir(parents=True, exist_ok=True)
            (proj_beta / "README.md").write_text("# Kinetics WebApp\n", encoding="utf-8")
            (proj_beta / "index.html").write_text("<html><title>Kinetics</title></html>", encoding="utf-8")
            (proj_beta / "solver.js").write_text("export function step() { return 1; }\n", encoding="utf-8")
            (proj_beta / "styles.css").write_text("body { margin: 0; }\n", encoding="utf-8")

            # 2) Noise / backup / temp / hidden / SDK / decompile folders (MUST NOT spawn projects or indexed files)
            for noise_dir in (
                "app-backup-2026",
                "app-cleanup-backup",
                "tmp",
                "mineru-test-out",
                ".hidden-cache",
                "_scratch_dump",
                "android-sdk",
                "gradle-home",
                "smali_classes2",
                "chrome_prof",
            ):
                nd = ws_gen / noise_dir
                nd.mkdir(parents=True, exist_ok=True)
                (nd / "dummy.py").write_text("x = 1\n", encoding="utf-8")
                (nd / "README.md").write_text("# Noise\n", encoding="utf-8")
                (nd / "report.pdf").write_bytes(b"%PDF-1.4\n")

            # 3) Workspace-root scratch dumps & privacy files (with very fresh mtimes)
            for scratch_fn, content in (
                ("_dump.json", b'{"tmp": 1}'),
                ("_run.log", b"log line\n"),
                ("_cache.tmp", b"temp"),
                ("_pg1.png", _make_tiny_png_bytes()),
                ("_bs_cap.png", _make_tiny_png_bytes()),
                ("state.db-wal", b"wal"),
                ("state.db-shm", b"shm"),
                ("_helper.ps1", b"Write-Host 'tmp'\n"),
            ):
                (ws_gen / scratch_fn).write_bytes(content)

            # Privacy-excluded secret / browser DB files
            (ws_gen / "release.keystore").write_bytes(b"KEYSTORE_FAKE")
            (ws_gen / "signing.jks").write_bytes(b"JKS_FAKE")
            (ws_gen / "_edge_h.db").write_bytes(b"SQLITE_HISTORY_FAKE")

            # Verify `.ai|.pdf` pairing directly
            self.assertIn(frozenset({".ai", ".pdf"}), artifact_families.CROSS_FORMAT_EXPORT_GROUPS)
            self.assertIn(".ai", artifact_families.CROSS_FORMAT_DOC_EXTS)
            self.assertTrue(config.is_privacy_excluded("release.keystore")[0])
            self.assertTrue(config.is_privacy_excluded("signing.jks")[0])
            self.assertTrue(config.is_privacy_excluded("_edge_h.db")[0])

            with _isolated_atlas_home(tmp_path) as atlas_home:
                # Multi-workspace taxonomy_profile.json with entry targeted specifically to `ws-general`
                (atlas_home / "taxonomy_profile.json").write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "projects": [
                                {
                                    "id": "proj-vector-kit",
                                    "workspace_id": "ws-general",
                                    "group_id": "grp-general",
                                    "name": "Vector Poster Kit",
                                    "short_label": "VectorKit",
                                    "domain": "general",
                                    "paths": [["vector-poster-kit", "primary", 95]],
                                }
                            ],
                            "knowledge_edges": [],
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    now = utc_now_iso()
                    conn.execute(
                        """
                        INSERT INTO workspaces (
                            id, label, root_path, kind, domain, group_id, read_only, enabled, syncthing_detected, created_at
                        ) VALUES ('ws-general', 'General WS', ?, 'external_corpus', 'general', 'grp-general', 1, 1, 0, ?);
                        """,
                        (str(ws_gen), now),
                    )
                    conn.commit()

                    scan_res = fs_indexer.scan_workspace(conn, "ws-general", ws_gen)
                    indexed_cnt = int(
                        conn.execute("SELECT COUNT(*) FROM files WHERE workspace_id = 'ws-general' AND is_excluded = 0;").fetchone()[0]
                    )
                    self.assertGreaterEqual(indexed_cnt, 6, f"Expected >=6 indexed files, got {indexed_cnt} ({scan_res})")

                    # Verify multi-workspace `seed_projects` seeded `proj-vector-kit` AND auto-discover found `kinetics-webapp`
                    projs = {
                        str(r["id"]): (str(r["group_id"]), str(r["domain"]))
                        for r in conn.execute("SELECT id, group_id, domain FROM projects WHERE workspace_id = 'ws-general';").fetchall()
                    }
                    self.assertIn("proj-vector-kit", projs)
                    self.assertEqual(projs["proj-vector-kit"], ("grp-general", "general"))
                    auto_ids = [pid for pid in projs if pid != "proj-vector-kit"]
                    self.assertEqual(len(auto_ids), 1, f"Expected only 1 auto-discovered project (kinetics-webapp), got {projs}")
                    self.assertIn("kinetics-webapp", auto_ids[0])
                    self.assertEqual(projs[auto_ids[0]], ("grp-general", "general"))

                    # Noise / backup / temp / hidden / SDK / decompile dirs produced ZERO indexed files
                    all_rels = [
                        str(r["rel_path"]).replace("\\", "/").lower()
                        for r in conn.execute("SELECT rel_path FROM files WHERE workspace_id = 'ws-general';").fetchall()
                    ]
                    for bad_seg in (
                        "app-backup-2026/",
                        "app-cleanup-backup/",
                        "tmp/",
                        "mineru-test-out/",
                        ".hidden-cache/",
                        "_scratch_dump/",
                        "android-sdk/",
                        "gradle-home/",
                        "smali_classes2/",
                        "chrome_prof/",
                        ".db-wal",
                        ".db-shm",
                        "_cache.tmp",
                    ):
                        self.assertFalse(
                            any(bad_seg in rp for rp in all_rels),
                            f"Noise path leaked into indexed files: {bad_seg} in {all_rels}",
                        )

                    # Root scratch files & general-workspace *.log files MUST be hard-excluded (`is_excluded=1`, `exclude_reason='scratch_dump'`, 0 search_docs)
                    for scratch_nm in ("_dump.json", "_run.log", "_pg1.png", "_bs_cap.png", "_helper.ps1"):
                        srow = conn.execute(
                            "SELECT id, archetype, is_regenerable, is_canonical, is_excluded, exclude_reason, extracted_text_preview FROM files WHERE workspace_id = 'ws-general' AND name = ?;",
                            (scratch_nm,),
                        ).fetchone()
                        if srow is not None:
                            self.assertEqual(int(srow["is_excluded"]), 1, f"{scratch_nm} must be excluded")
                            self.assertEqual(str(srow["exclude_reason"]), "scratch_dump", f"{scratch_nm} exclude_reason")
                            self.assertEqual(str(srow["archetype"]), "ai_dump", f"{scratch_nm} should be ai_dump")
                            self.assertEqual(int(srow["is_regenerable"]), 1, f"{scratch_nm} should be is_regenerable=1")
                            self.assertEqual(int(srow["is_canonical"]), 0, f"{scratch_nm} should not be canonical")
                            self.assertEqual(str(srow["extracted_text_preview"] or ""), "")
                            sd_cnt = int(
                                conn.execute(
                                    "SELECT COUNT(*) FROM search_docs WHERE entity_kind = 'file' AND entity_id = ?;",
                                    (str(srow["id"]),),
                                ).fetchone()[0]
                            )
                            self.assertEqual(sd_cnt, 0, f"{scratch_nm} must not appear in search_docs")

                    # `.ai` file classified as `core_deliverable`
                    ai_row = conn.execute(
                        "SELECT deliverable_role FROM files WHERE workspace_id = 'ws-general' AND name = 'diagram_v1.ai';"
                    ).fetchone()
                    self.assertIsNotNone(ai_row)
                    self.assertEqual(str(ai_row["deliverable_role"]), "core_deliverable")

                    # Privacy-excluded secret files must be excluded (`is_excluded = 1`)
                    for sec_nm in ("release.keystore", "signing.jks", "_edge_h.db"):
                        sec_row = conn.execute(
                            "SELECT is_excluded FROM files WHERE workspace_id = 'ws-general' AND name = ?;",
                            (sec_nm,),
                        ).fetchone()
                        if sec_row is not None:
                            self.assertEqual(int(sec_row["is_excluded"]), 1, f"{sec_nm} must be excluded")

                    # Bulk UI/scratch PNGs in general workspace must NOT pollute `media_assets`
                    med_res = media_indexer.index_media_for_workspace(conn, "ws-general")
                    self.assertEqual(med_res["media_indexed"], 0)
                    med_cnt = int(
                        conn.execute("SELECT COUNT(*) FROM media_assets WHERE workspace_id = 'ws-general';").fetchone()[0]
                    )
                    self.assertEqual(med_cnt, 0)

                    # No hardcoded foreign project_ids in hygiene_findings
                    hyg_pids = {
                        str(r["project_id"])
                        for r in conn.execute(
                            "SELECT project_id FROM hygiene_findings WHERE workspace_id = 'ws-general' AND project_id IS NOT NULL;"
                        ).fetchall()
                    }
                    self.assertTrue(hyg_pids.issubset(set(projs.keys())))
                finally:
                    conn.close()

    # -----------------------------------------------------------------------
    # 6. Unlimited Multi-Page Peek & Read-Only Privacy-Checked HTML Peek
    # -----------------------------------------------------------------------

    def test_unlimited_multipage_peek_and_readonly_html_peek(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            ws_dir = tmp_path / "peek_ws"
            ws_dir.mkdir(parents=True, exist_ok=True)

            pptx_p = _make_synthetic_pptx(ws_dir / "long_deck.pptx", slide_count=12)
            pdf_p = _make_synthetic_pdf(ws_dir / "long_report.pdf", page_count=15)
            html_p = ws_dir / "interactive_demo.html"
            html_p.write_text("<!doctype html><html><head><title>Demo</title></head><body><h1>Hello</h1></body></html>", encoding="utf-8")
            html_app_p = ws_dir / "registered_app.html"
            html_app_p.write_text("<!doctype html><html><head><title>Registered</title></head><body><canvas></canvas></body></html>", encoding="utf-8")
            html_pruned_p = ws_dir / "reports" / "sub" / "static_report_pruned.html"
            html_pruned_p.parent.mkdir(parents=True, exist_ok=True)
            html_pruned_p.write_text(
                "<!doctype html><html><head><title>Static Report</title></head>"
                "<body><article>Pruned Report Body</article><img src='../comparison_plots/fig1.png'/></body></html>",
                encoding="utf-8",
            )
            comp_plot_p = ws_dir / "reports" / "comparison_plots" / "fig1.png"
            comp_plot_p.parent.mkdir(parents=True, exist_ok=True)
            comp_plot_p.write_bytes(_make_tiny_png_bytes())
            outside_secret_p = tmp_path / "outside_workspace.png"
            outside_secret_p.write_bytes(_make_tiny_png_bytes())
            (ws_dir / "reports" / "site_cookie.txt").write_text("secret=1", encoding="utf-8")
            (ws_dir / "reports" / "helper.py").write_text("print('no')\n", encoding="utf-8")
            html_blank_p = ws_dir / "blank_preview_app.html"
            html_blank_p.write_text("<!doctype html><html><head><title>Blank</title></head><body><canvas></canvas></body></html>", encoding="utf-8")
            html_secret_p = ws_dir / "credentials.html"
            html_secret_p.write_text("<html><body>SECRET</body></html>", encoding="utf-8")

            with _isolated_atlas_home(tmp_path) as atlas_home:
                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    now = utc_now_iso()
                    mtime_iso, mtime_ns = _iso_days_ago(0.5)
                    conn.execute(
                        "INSERT INTO workspaces (id, label, root_path, kind, domain, group_id, enabled, created_at) VALUES ('ws-peek', 'Peek WS', ?, 'corpus', 'general', 'grp-peek', 1, ?);",
                        (str(ws_dir), now),
                    )
                    for fid, fp, ext, pc in (
                        ("f-pptx-12", pptx_p, ".pptx", 12),
                        ("f-pdf-15", pdf_p, ".pdf", 15),
                        ("f-html-plain", html_p, ".html", None),
                        ("f-html-app", html_app_p, ".html", None),
                        ("f-html-pruned", html_pruned_p, ".html", None),
                        ("f-html-blank", html_blank_p, ".html", None),
                        ("f-html-secret", html_secret_p, ".html", None),
                    ):
                        rel_posix_p = fp.relative_to(ws_dir).as_posix()
                        parent_p = rel_posix_p.rsplit("/", 1)[0] if "/" in rel_posix_p else ""
                        conn.execute(
                            """
                            INSERT INTO files (
                                id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                                size_bytes, mtime_ns, mtime_iso, page_count, archetype, modality,
                                verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded, indexed_at
                            ) VALUES (?, 'ws-peek', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manuscript', 'doc',
                                      'canonical', 0.9, 1, 0, 0, ?);
                            """,
                            (fid, rel_posix_p, str(fp), parent_p, fp.name, ext, fp.stat().st_size, mtime_ns, mtime_iso, pc, now),
                        )
                    # Register active `f-html-app` (`ready`), pruned `f-html-pruned` (`is_missing=1`), and `f-html-blank` (`blank`)
                    for wa_id, wf_id, wfp, w_status, w_miss in (
                        ("wa-peek-1", "f-html-app", html_app_p, "ready", 0),
                        ("wa-peek-pruned", "f-html-pruned", html_pruned_p, "ready", 1),
                        ("wa-peek-blank", "f-html-blank", html_blank_p, "blank", 0),
                    ):
                        conn.execute(
                            """
                            INSERT INTO web_apps (
                                id, file_id, abs_path, rel_path, source_origin, name, title, summary,
                                app_kind, app_kind_label, sha256, size_bytes, created_at, updated_at,
                                auto_tags_json, stack_key, preview_status, is_verified, is_canonical, is_missing, indexed_at
                            ) VALUES (?, ?, ?, ?, 'workspace', ?, 'Demo', 'Demo', 'webgl_3d', '3D', ?,
                                      128, ?, ?, '[]', ?, ?, 1, 1, ?, ?);
                            """,
                            (wa_id, wf_id, str(wfp), wfp.name, wfp.name, f"sha-{wa_id}", now, now, f"stack-{wa_id}", w_status, w_miss, now),
                        )
                    conn.commit()
                finally:
                    conn.close()

                app = create_app(db_path=db_path, enable_watcher=False)
                with TestClient(app) as client:
                    # 12-slide PPTX -> ALL 12 slides returned (no 4 or 8 cap!)
                    pk_pptx = client.get("/api/files/f-pptx-12/peek")
                    self.assertEqual(pk_pptx.status_code, 200)
                    pk_pptx_j = pk_pptx.json()
                    self.assertEqual(len(pk_pptx_j["slide_thumbs"]), 12)
                    self.assertEqual(len(pk_pptx_j["page_thumbs"]), 12)
                    self.assertEqual(pk_pptx_j["page_count"], 12)

                    # 15-page PDF -> ALL 15 pages returned
                    pk_pdf = client.get("/api/files/f-pdf-15/peek")
                    self.assertEqual(pk_pdf.status_code, 200)
                    pk_pdf_j = pk_pdf.json()
                    self.assertEqual(len(pk_pdf_j["page_thumbs"]), 15)
                    self.assertEqual(len(pk_pdf_j["pdf_pages"]), 15)
                    self.assertEqual(pk_pdf_j["page_count"], 15)

                    # `/api/thumb/file/{file_id}` alias returns 200 WebP for PDF
                    th_alias = client.get("/api/thumb/file/f-pdf-15?w=360&page=1")
                    self.assertEqual(th_alias.status_code, 200)
                    self.assertIn("image/", th_alias.headers.get("content-type", ""))

                    # Plain HTML -> returns `/api/files/{id}/html` serve_url and serves HTML read-only
                    pk_html = client.get("/api/files/f-html-plain/peek")
                    self.assertEqual(pk_html.status_code, 200)
                    pk_html_j = pk_html.json()
                    self.assertEqual(pk_html_j["serve_url"], "/api/files/f-html-plain/html")
                    self.assertEqual(pk_html_j["web_app_serve_url"], "/api/files/f-html-plain/html")
                    self.assertIsNone(pk_html_j["web_app_id"])

                    raw_html = client.get("/api/files/f-html-plain/html")
                    self.assertEqual(raw_html.status_code, 200)
                    self.assertIn("<h1>Hello</h1>", raw_html.text)

                    # Registered WebApp HTML -> returns web_app_id, web_app_preview_url, and /api/apps/serve/...
                    pk_wa = client.get("/api/files/f-html-app/peek")
                    self.assertEqual(pk_wa.status_code, 200)
                    pk_wa_j = pk_wa.json()
                    self.assertEqual(pk_wa_j["web_app_id"], "wa-peek-1")
                    self.assertEqual(pk_wa_j["serve_url"], "/api/apps/serve/wa-peek-1")
                    self.assertEqual(pk_wa_j["web_app_preview_url"], "/api/apps/web/preview/wa-peek-1")

                    # Pruned static HTML report (`is_missing=1`) MUST fall back to `/api/files/{id}/html` (200), NEVER 404 `/api/apps/serve/...`!
                    pk_pruned = client.get("/api/files/f-html-pruned/peek")
                    self.assertEqual(pk_pruned.status_code, 200)
                    pk_pruned_j = pk_pruned.json()
                    self.assertIsNone(pk_pruned_j["web_app_id"])
                    self.assertIsNone(pk_pruned_j["web_app_preview_url"])
                    self.assertEqual(pk_pruned_j["serve_url"], "/api/files/f-html-pruned/html")
                    pruned_html_resp = client.get(pk_pruned_j["serve_url"])
                    self.assertEqual(pruned_html_resp.status_code, 200)
                    self.assertIn("Pruned Report Body", pruned_html_resp.text)
                    self.assertIn('<base href="/api/files/f-html-pruned/ws-asset/reports/sub/">', pruned_html_resp.text)

                    # Relative asset `../comparison_plots/fig1.png` resolves against injected `<base href>` -> HTTP 200 PNG!
                    from urllib.parse import urljoin

                    resolved_img_url = urljoin("/api/files/f-html-pruned/ws-asset/reports/sub/", "../comparison_plots/fig1.png")
                    self.assertEqual(resolved_img_url, "/api/files/f-html-pruned/ws-asset/reports/comparison_plots/fig1.png")
                    img_resp = client.get(resolved_img_url)
                    self.assertEqual(img_resp.status_code, 200)
                    self.assertEqual(img_resp.headers.get("content-type"), "image/png")

                    # Path traversal, privacy files, and non-web extensions MUST be strictly blocked (403/404)!
                    for bad_asset in (
                        "/api/files/f-html-pruned/ws-asset/%2e%2e/outside_workspace.png",
                        "/api/files/f-html-pruned/ws-asset/reports/../../outside_workspace.png",
                        "/api/files/f-html-pruned/ws-asset/reports/site_cookie.txt",
                        "/api/files/f-html-pruned/ws-asset/reports/helper.py",
                    ):
                        bad_resp = client.get(bad_asset)
                        self.assertIn(bad_resp.status_code, (403, 404), f"Expected 403/404 for {bad_asset}, got {bad_resp.status_code}")

                    # Active WebApp with `preview_status='blank'` MUST NOT emit `web_app_preview_url`
                    pk_blank = client.get("/api/files/f-html-blank/peek")
                    self.assertEqual(pk_blank.status_code, 200)
                    self.assertIsNone(pk_blank.json()["web_app_preview_url"])

                    # Privacy-excluded HTML -> strictly blocked (403)
                    sec_resp = client.get("/api/files/f-html-secret/html")
                    self.assertIn(sec_resp.status_code, (403, 404))

                _join_preload_threads()

    # -----------------------------------------------------------------------
    # 7. VETO Regression Suite: Privacy/Scratch Incremental Sweep, General KR Fallback & Prompt Groups
    # -----------------------------------------------------------------------

    def test_veto_incremental_privacy_scratch_sweep_kr_fallback_and_prompt_groups(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            ws_dir = tmp_path / "general_veto_ws"
            (ws_dir / "fw" / "include").mkdir(parents=True, exist_ok=True)
            (ws_dir / "net").mkdir(parents=True, exist_ok=True)
            (ws_dir / "logs").mkdir(parents=True, exist_ok=True)
            (ws_dir / "design-kit").mkdir(parents=True, exist_ok=True)
            (ws_dir / "study-prep").mkdir(parents=True, exist_ok=True)

            # A. Generic privacy guard precision check (exclude secrets/cookies/creds; keep examples & normal docs benign)
            for must_block in (
                "site_cookie.txt",
                "sub/cookies_dump.json",
                "net/ppp_cred.md",
                "fw/include/secrets.h",
                "logs/acct1.txt",
                "logs/acct02.txt",
            ):
                self.assertTrue(config.is_privacy_excluded(must_block)[0], f"Expected privacy exclude: {must_block}")
            for must_allow in (
                "fw/include/secrets.h.example",
                "fw/include/secrets.h.template",
                "docs/incredible_results.md",
                "docs/credit_risk_model.md",
                "design-kit/poster_v1.ai",
            ):
                self.assertFalse(config.is_privacy_excluded(must_allow)[0], f"False positive privacy exclude: {must_allow}")

            # Write disk files for incremental quarantine sweep test
            cookie_p = ws_dir / "site_cookie.txt"
            cookie_p.write_text("session=synthetic_cookie_value", encoding="utf-8")
            cred_p = ws_dir / "net" / "ppp_cred.md"
            cred_p.write_text("user=synthetic_cred", encoding="utf-8")
            sec_h_p = ws_dir / "fw" / "include" / "secrets.h"
            sec_h_p.write_text("#define WIFI_PASS \"synthetic\"\n", encoding="utf-8")
            sec_ex_p = ws_dir / "fw" / "include" / "secrets.h.example"
            sec_ex_p.write_text("#define WIFI_PASS \"REPLACE_ME\"\n", encoding="utf-8")
            acct_p = ws_dir / "logs" / "acct1.txt"
            acct_p.write_text("acct=synthetic", encoding="utf-8")
            root_js_p = ws_dir / "_tm.js"
            root_js_p.write_text("console.log('scratch');\n", encoding="utf-8")
            sub_log_p = ws_dir / "design-kit" / "runtime.log"
            sub_log_p.write_text("INFO started\n", encoding="utf-8")
            (ws_dir / "design-kit" / "README.md").write_text("# Design Kit\n", encoding="utf-8")
            (ws_dir / "design-kit" / "poster_v1.ai").write_bytes(b"%!PS-Adobe-3.0\n" + b"0" * 4096)
            _make_synthetic_pdf(ws_dir / "design-kit" / "poster_v1.pdf", page_count=1)
            (ws_dir / "study-prep" / "prep_guide.md").write_text("# Prep Guide\n" + ("detailed topic notes\n" * 60), encoding="utf-8")
            _make_synthetic_pdf(ws_dir / "study-prep" / "handbook_part1.pdf", page_count=2)
            _make_synthetic_pdf(ws_dir / "study-prep" / "handbook_part2.pdf", page_count=2)
            _make_synthetic_pdf(ws_dir / "study-prep" / "hidden_notes.pdf", page_count=1)

            with _isolated_atlas_home(tmp_path) as atlas_home:
                db_path = init_db(atlas_home / "atlas.db")
                conn = get_connection(db_path, read_only=False)
                try:
                    now = utc_now_iso()
                    conn.execute(
                        """
                        INSERT INTO workspaces (
                            id, label, root_path, kind, domain, group_id, read_only, enabled, syncthing_detected, created_at
                        ) VALUES ('ws-gen-veto', 'General Veto WS', ?, 'external_corpus', 'general', 'grp-gen', 1, 1, 0, ?);
                        """,
                        (str(ws_dir), now),
                    )

                    # Pre-populate ALREADY-INDEXED active (`is_excluded=0`) rows with identical (size_bytes, mtime_ns)
                    # and non-empty previews + search_docs to prove incremental scan_workspace quarantines them!
                    pre_leaked_fids: list[str] = []
                    for fp_rel, fp_abs in (
                        ("site_cookie.txt", cookie_p),
                        ("net/ppp_cred.md", cred_p),
                        ("fw/include/secrets.h", sec_h_p),
                        ("logs/acct1.txt", acct_p),
                        ("_tm.js", root_js_p),
                        ("design-kit/runtime.log", sub_log_p),
                    ):
                        st = fp_abs.stat()
                        fid = fs_indexer.make_stable_id("ws-gen-veto", fp_rel)
                        pre_leaked_fids.append(fid)
                        conn.execute(
                            """
                            INSERT INTO files (
                                id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                                size_bytes, mtime_ns, mtime_iso, source_revision, archetype, modality,
                                verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded,
                                one_line_abstract, extracted_text_preview, indexed_at
                            ) VALUES (?, 'ws-gen-veto', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'other', 'doc',
                                      'canonical', 0.8, 1, 0, 0, 'Leaked abstract', 'LEAKED_SENSITIVE_PREVIEW', ?);
                            """,
                            (
                                fid,
                                fp_rel,
                                str(fp_abs),
                                fp_rel.rsplit("/", 1)[0] if "/" in fp_rel else "",
                                fp_abs.name,
                                fp_abs.suffix.lower(),
                                st.st_size,
                                st.st_mtime_ns,
                                now,
                                f"{st.st_size}:{st.st_mtime_ns}",
                                now,
                            ),
                        )
                        upsert_search_doc(
                            conn,
                            entity_kind="file",
                            entity_id=fid,
                            workspace_id="ws-gen-veto",
                            project_id="",
                            domain="general",
                            modality="doc",
                            title=fp_abs.name,
                            subtitle="",
                            abstract="Leaked abstract",
                            body="LEAKED_SENSITIVE_PREVIEW",
                            jieba_tokens="leaked sensitive",
                            rel_path=fp_rel,
                            abs_path=str(fp_abs),
                            verify_weight=0.8,
                            is_canonical=1,
                            updated_at=now,
                        )
                    conn.commit()

                    # Run incremental scan_workspace -> MUST quarantine ALL 6 pre-leaked rows & clear previews/search_docs!
                    fs_indexer.scan_workspace(conn, "ws-gen-veto", ws_dir)
                    for fid in pre_leaked_fids:
                        row = conn.execute(
                            "SELECT rel_path, is_excluded, one_line_abstract, extracted_text_preview FROM files WHERE id = ?;",
                            (fid,),
                        ).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual(int(row["is_excluded"]), 1, f"{row['rel_path']} must be quarantined")
                        self.assertEqual(str(row["extracted_text_preview"] or ""), "", f"{row['rel_path']} preview must be cleared")
                        self.assertEqual(str(row["one_line_abstract"] or ""), "", f"{row['rel_path']} abstract must be cleared")
                        sd_cnt = int(
                            conn.execute("SELECT COUNT(*) FROM search_docs WHERE entity_kind = 'file' AND entity_id = ?;", (fid,)).fetchone()[0]
                        )
                        self.assertEqual(sd_cnt, 0, f"{row['rel_path']} search_doc must be deleted")

                    # Benign `secrets.h.example` remains active (`is_excluded = 0`)
                    ex_row = conn.execute(
                        "SELECT is_excluded FROM files WHERE workspace_id = 'ws-gen-veto' AND rel_path = 'fw/include/secrets.h.example';"
                    ).fetchone()
                    self.assertIsNotNone(ex_row)
                    self.assertEqual(int(ex_row["is_excluded"]), 0)

                    # B. VETO-4: General-Project Key Results (canonical `.ai` with companion `.pdf` thumb + substantive fallback)
                    for pid, p_name, p_rel in (
                        ("proj-design-cad", "Design & CAD Kit", "design-kit"),
                        ("proj-study-prep", "Study Prep Notes", "study-prep"),
                    ):
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO projects (
                                id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                                group_id, verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json, created_at, updated_at
                            ) VALUES (?, 'ws-gen-veto', NULL, ?, ?, 'Synthetic general project', 'own_primary', 'active', 'general',
                                      'grp-gen', 0.85, 0, 0.4, '[]', '[]', ?, ?);
                            """,
                            (pid, p_name, p_name[:12], now, now),
                        )
                        conn.execute(
                            "UPDATE files SET project_id = ? WHERE workspace_id = ? AND (rel_path = ? OR rel_path LIKE ?);",
                            (pid, "ws-gen-veto", p_rel, p_rel + "/%"),
                        )

                    # Make `poster_v1.ai` canonical `core_deliverable` and `poster_v1.pdf` `format_companion` (`is_canonical=0`)
                    conn.execute(
                        "UPDATE files SET is_canonical = 1, deliverable_role = 'core_deliverable', verification_tier = 'canonical' WHERE rel_path = 'design-kit/poster_v1.ai';"
                    )
                    conn.execute(
                        "UPDATE files SET is_canonical = 0, deliverable_role = 'format_companion' WHERE rel_path = 'design-kit/poster_v1.pdf';"
                    )

                    # Make `study-prep` mirror real general prep project: `.md` is `ai_dump`/`ai_useful_draft` (`is_canonical=0`),
                    # PDFs are `reference_literature` (`is_canonical=0`), plus 1 human-hidden PDF (`hidden_from_kr`)
                    conn.execute(
                        "UPDATE files SET is_canonical = 0, archetype = 'ai_dump', verification_tier = 'ai_draft', deliverable_role = 'ai_useful_draft', origin = 'agent' WHERE rel_path = 'study-prep/prep_guide.md';"
                    )
                    conn.execute(
                        "UPDATE files SET is_canonical = 0, verification_tier = 'reference', deliverable_role = 'reference_literature' WHERE rel_path IN ('study-prep/handbook_part1.pdf', 'study-prep/handbook_part2.pdf', 'study-prep/hidden_notes.pdf');"
                    )
                    conn.execute(
                        "UPDATE files SET review_state = 'hidden_from_kr', adoption_state = 'hidden_from_kr' WHERE rel_path = 'study-prep/hidden_notes.pdf';"
                    )
                    conn.commit()

                    krs_design, _ = deliverable_evidence.compute_authoritative_key_results(
                        conn,
                        project_id="proj-design-cad",
                        scope_pids=["proj-design-cad"],
                        scope_sql="project_id = ?",
                        scope_params=["proj-design-cad"],
                        branches_out=[],
                        user_decision_map={},
                        media_id_by_fid={},
                        slide_cnt_by_fid={},
                    )
                    design_names = [k["name"] for k in krs_design]
                    self.assertIn("poster_v1.ai", design_names, f"Expected poster_v1.ai in KRs, got {design_names}")
                    ai_kr = next(k for k in krs_design if k["name"] == "poster_v1.ai")
                    self.assertTrue(
                        str(ai_kr.get("thumb_url") or "").startswith("/api/files/"),
                        f"Expected companion PDF thumb_url on .ai KR, got {ai_kr.get('thumb_url')!r}",
                    )

                    krs_prep, _ = deliverable_evidence.compute_authoritative_key_results(
                        conn,
                        project_id="proj-study-prep",
                        scope_pids=["proj-study-prep"],
                        scope_sql="project_id = ?",
                        scope_params=["proj-study-prep"],
                        branches_out=[],
                        user_decision_map={},
                        media_id_by_fid={},
                        slide_cnt_by_fid={},
                    )
                    prep_names = [k["name"] for k in krs_prep]
                    self.assertGreaterEqual(len(krs_prep), 2, f"Expected >=2 fallback KRs on general prep project, got {prep_names}")
                    self.assertIn("prep_guide.md", prep_names)
                    self.assertNotIn("hidden_notes.pdf", prep_names)
                finally:
                    conn.close()

            # C. Prompt Nit: verify `sample_schema` pairs matching domain/group_id AND checklist iterates ALL groups
            pr = onboarding.generate_agent_init_prompt(
                {
                    "mode": "grouped",
                    "selected_dirs": [
                        {"path": str(tmp_path / "res"), "name": "Research", "source": "custom", "domain": "research", "group_id": "research"},
                        {"path": str(ws_dir), "name": "DSH Workspace", "source": "dsh", "domain": "general", "group_id": "dsh-workspace"},
                    ],
                    "groups": [
                        {"id": "research", "name": "Research", "color": "#059669", "domain": "research", "paths": [str(tmp_path / "res")]},
                        {"id": "dsh-workspace", "name": "DSH Workspace", "color": "#2563eb", "domain": "general", "paths": [str(ws_dir)]},
                    ],
                }
            )
            for key in ("prompt_zh", "prompt_en"):
                txt = pr[key]
                self.assertIn("group_id=research", txt)
                self.assertIn("group_id=dsh-workspace", txt)
                # Verify sample JSON pairs general -> dsh-workspace and research -> research (NOT swapped!)
                self.assertIn('"domain": "general",\n      "group_id": "dsh-workspace"', txt)
                self.assertIn('"domain": "research",\n      "group_id": "research"', txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
