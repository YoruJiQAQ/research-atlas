"""Generic multi-domain project taxonomy, local profile loader, auto-discovery, and deterministic file classifier.

Design invariants:
- Zero hardcoded personal projects, names, institutions, or machine-specific paths in repository code.
- Optional user-specific seed projects, knowledge edges, and landmark classification rules are loaded
  from `%LOCALAPPDATA%\\ResearchAtlas\\taxonomy_profile.json` (or `$RESEARCH_ATLAS_HOME/taxonomy_profile.json`).
- When no local taxonomy profile exists, fresh installations start cleanly with 0 hardcoded seed projects
  and discover general software/engineering/writing/research projects dynamically from user-chosen workspaces.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config as _cfg
from .config import (
    ARCHIVE_EXTS,
    BINARY_LIB_EXTS,
    DEFAULT_CORPUS_WORKSPACE_ID,
    DOCUMENT_EXTS,
    IMAGE_EXTS,
    MICROSCOPY_RAW_EXTS,
    REGENERABLE_DATA_EXTS,
    SYNC_CONFLICT_MARKER,
    is_privacy_excluded,
    is_reparse_point,
    should_skip_dir,
)
from .schema import utc_now_iso

# ---------------------------------------------------------------------------
# Generic Defaults (empty in repo; local projects live in taxonomy_profile.json)
# ---------------------------------------------------------------------------

SEED_PROJECTS: tuple[dict[str, Any], ...] = ()
SEED_KNOWLEDGE_EDGES: tuple[tuple[str, str, str, str, str, str, float, str], ...] = ()

# Base sets are empty in repository code; local profile can extend them cleanly.
SUBMITTED_FINAL_BASENAMES: frozenset[str] = frozenset()
SUBMITTED_FINAL_RELPATH_SUBSTRS: tuple[str, ...] = ()
HUMAN_VERIFIED_BASENAMES: frozenset[str] = frozenset()
HUMAN_VERIFIED_RELPATH_SUBSTRS: tuple[str, ...] = ()
THIRD_PARTY_REPO_MARKERS: tuple[str, ...] = ()

AI_DUMP_PATH_MARKERS: tuple[str, ...] = (
    "/histories/",
    "/.codex",
    "/plans/",
    "/style_survey/",
    "/tmp/",
    "/_tmp/",
    "/_tmp_",
    "/docx_render_check/",
    "/qa_audit",
    "/qa_render/",
    "/final_lo_render",
    "/agent_reviews/",
    "/figcheck/",
    "/codex_session/",
    "/codex_preview_export/",
)

VENDORED_ENV_PATH_SUBSTRS: tuple[str, ...] = (
    ".dist-info/",
    ".egg-info/",
    "/.deps/",
    "/private/deps/",
    "/site-packages/",
    "/node_modules/",
    "/vendor/",
    "/target/debug/",
    "/target/release/",
    "/icons/tabler-",
    "/icons/lucide",
    "/.agents/skills/",
)

VENDORED_METADATA_BASENAMES: frozenset[str] = frozenset(
    {
        "installer",
        "record",
        "requested",
        "wheel",
        "metadata",
        "pkg-info",
        "license",
        "license.txt",
        "license.md",
        "copying",
        "copying.txt",
        "third_party_notices.md",
        "third_party_notices.txt",
        "notice",
        "notice.txt",
        "contributing.md",
        "code_of_conduct.md",
        "security.md",
        "changelog.md",
        "changelog.txt",
        "history.md",
        "authors",
        "authors.md",
        "authors.txt",
        "member.txt",
        "maintainers.md",
        "top_level.txt",
        "entry_points.txt",
        "dependency_links.txt",
        "sources.txt",
        "requires.txt",
        ".gitignore",
        ".gitattributes",
        ".gitmodules",
        ".editorconfig",
        ".flake8",
        "manifest.in",
        "linter.sh",
    }
)

MODEL_WEIGHT_AND_PKG_EXTS: frozenset[str] = frozenset(
    {".pth", ".onnx", ".safetensors", ".pt", ".pb", ".ckpt", ".whl", ".egg"}
)

SCRATCH_BASENAMES: frozenset[str] = frozenset(
    {
        "1.docx",
        "2.docx",
        "3.docx",
        "1.pptx",
        "2.pptx",
        "123.xlsx",
        "hhh.xlsx",
        "hhhh.xlsx",
        "fit.xlsx",
        "新建 ppt 演示文稿.pptx",
        "新建 microsoft word 文档.docx",
        "新建 microsoft excel 工作表.xlsx",
        "candidate.pptx",
        "source.pptx",
    }
)

_RE_SITE_REPORT = re.compile(r"^project\s*\d+_site\s*\d+_\d{4}-\d{2}-\d{2}", re.IGNORECASE)
_RE_BARE_NUM_DOC = re.compile(r"^\d{1,3}\.(?:docx?|pptx?|xlsx?|md|txt|py)$", re.IGNORECASE)
_RE_PUBLICATION_PLOT_NAME = re.compile(
    r"(?:^|[_\-\s])(?:"
    r"figure\s*\d+[a-z]?|fig(?:ure)?[_\-\s]*\d+[a-z]?|figs[_\-\s]|"
    r"triptych|triptychs|arrhenius|digitiz\w*|replot|redraw|"
    r"diffusivity|method_split|layout_compare|phase_match|thermal_fit|"
    r"preprocess_profile|area_balance|residuals|misorientation"
    r")(?:[_\-\.\s]|$)",
    re.IGNORECASE,
)

PUBLICATION_PLOT_PATH_SUBSTRS: tuple[str, ...] = (
    "/figures/",
    "/final_figures/",
    "/final_tiffs/",
    "/paper_revision",
    "/vector/",
)

CODE_EXTS: frozenset[str] = frozenset(
    {
        ".py", ".pyi", ".cs", ".cc", ".cpp", ".c", ".h", ".hpp", ".java",
        ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".ps1", ".bat", ".sh",
        ".ipynb", ".lmp", ".meam", ".m", ".r", ".sql", ".html", ".css",
        ".rs", ".go", ".rb", ".php", ".swift", ".kt", ".vue", ".svelte", ".astro",
    }
)
CONFIG_EXTS: frozenset[str] = frozenset({".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".lock", ".cfg"})
PROJECT_MANIFEST_BASENAMES: frozenset[str] = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "cargo.toml",
        "go.mod",
        "cmakelists.txt",
        "makefile",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        "tsconfig.json",
        "vite.config.ts",
        "vite.config.js",
        "pom.xml",
        "build.gradle",
    }
)
MODEL_CAD_EXTS: frozenset[str] = frozenset(
    {".mph", ".sldprt", ".sldasm", ".slddrw", ".step", ".stp", ".iges", ".svpj", ".opju", ".oggu", ".pt", ".pb", ".onnx", ".model", ".cif"}
)
SPREADSHEET_EXTS: frozenset[str] = frozenset({".xlsx", ".xls", ".ods"})
SLIDE_EXTS: frozenset[str] = frozenset({".pptx", ".ppt"})
PROSE_DOC_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".md", ".tex", ".bib", ".rtf"})


# ---------------------------------------------------------------------------
# Externalized Local Taxonomy Profile Loader (mtime-cached, read-only)
# ---------------------------------------------------------------------------

_PROFILE_CACHE_LOCK = threading.Lock()
_PROFILE_CACHE: dict[str, tuple[float | None, dict[str, Any]]] = {}


def get_taxonomy_profile_path(profile_path: Path | None = None) -> Path:
    """Resolve active local `taxonomy_profile.json` path (honoring dynamic `RESEARCH_ATLAS_HOME`)."""
    if profile_path is not None:
        return Path(profile_path)
    env_override = os.environ.get("RESEARCH_ATLAS_HOME", "").strip()
    if env_override:
        return Path(env_override) / "taxonomy_profile.json"
    cfg_path = getattr(_cfg, "TAXONOMY_PROFILE_PATH", None)
    if cfg_path is not None:
        return Path(cfg_path)
    return _cfg.get_atlas_home() / "taxonomy_profile.json"


def _empty_taxonomy_profile() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "workspace_id": "",
        "projects": [],
        "knowledge_edges": [],
        "classification_rules": {},
    }


def _normalize_project_paths(raw_paths: Any) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    if not isinstance(raw_paths, list):
        return out
    for item in raw_paths:
        if isinstance(item, str) and item.strip():
            out.append((item.strip(), "primary", 100))
        elif isinstance(item, (list, tuple)) and len(item) >= 1 and str(item[0]).strip():
            rel = str(item[0]).strip()
            role = str(item[1]).strip() if len(item) >= 2 and str(item[1]).strip() else "primary"
            try:
                prio = int(item[2]) if len(item) >= 3 else 100
            except (TypeError, ValueError):
                prio = 100
            out.append((rel, role, prio))
        elif isinstance(item, dict) and str(item.get("rel_path") or item.get("path") or "").strip():
            rel = str(item.get("rel_path") or item.get("path")).strip()
            role = str(item.get("role") or item.get("path_role") or "primary").strip()
            try:
                prio = int(item.get("priority") or item.get("match_priority") or 100)
            except (TypeError, ValueError):
                prio = 100
            out.append((rel, role, prio))
    return out


def _normalize_project_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or pid).strip()
    if not pid or not name:
        return None
    parent_raw = raw.get("parent_id")
    parent_id = str(parent_raw).strip() if parent_raw else None
    short_label = str(raw.get("short_label") or name[:22]).strip()
    domain = str(raw.get("domain") or "general").strip().lower()
    if domain not in ("general", "research", "coursework", "infra", "personal"):
        domain = "general"
    tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    open_loops = raw.get("open_loops") if isinstance(raw.get("open_loops"), list) else []
    try:
        verify_tier = float(raw.get("verify_tier", 0.80))
    except (TypeError, ValueError):
        verify_tier = 0.80
    try:
        open_loop_score = float(raw.get("open_loop_score", 0.40))
    except (TypeError, ValueError):
        open_loop_score = 0.40
    return {
        "id": pid,
        "parent_id": parent_id,
        "workspace_id": str(raw.get("workspace_id") or "").strip() or None,
        "name": name,
        "short_label": short_label,
        "summary": str(raw.get("summary") or "").strip(),
        "ownership": str(raw.get("ownership") or "own_primary").strip(),
        "status": str(raw.get("status") or "active").strip(),
        "domain": domain,
        "group_id": str(raw.get("group_id") or "").strip(),
        "verify_tier": verify_tier,
        "is_pinned": 1 if raw.get("is_pinned") else 0,
        "open_loop_score": open_loop_score,
        "open_loops": [str(x) for x in open_loops if str(x).strip()],
        "tags": [str(x) for x in tags if str(x).strip()],
        "paths": _normalize_project_paths(raw.get("paths")),
        "visual": raw.get("visual") if isinstance(raw.get("visual"), dict) else None,
    }


def _normalize_knowledge_edge(raw: Any) -> tuple[str, str, str, str, str, str, float, str] | None:
    if isinstance(raw, (list, tuple)) and len(raw) >= 6:
        try:
            weight = float(raw[6]) if len(raw) >= 7 else 0.75
        except (TypeError, ValueError):
            weight = 0.75
        evidence = str(raw[7]) if len(raw) >= 8 else ""
        return (
            str(raw[0]).strip(),
            str(raw[1]).strip(),
            str(raw[2]).strip(),
            str(raw[3]).strip(),
            str(raw[4]).strip(),
            str(raw[5]).strip(),
            weight,
            evidence,
        )
    if isinstance(raw, dict):
        src_id = str(raw.get("source_id") or raw.get("source") or "").strip()
        dst_id = str(raw.get("target_id") or raw.get("target") or "").strip()
        if not src_id or not dst_id:
            return None
        try:
            weight = float(raw.get("weight", 0.75))
        except (TypeError, ValueError):
            weight = 0.75
        return (
            str(raw.get("source_kind") or "project").strip(),
            src_id,
            str(raw.get("target_kind") or "project").strip(),
            dst_id,
            str(raw.get("edge_type") or "relates_to").strip(),
            str(raw.get("label") or "").strip(),
            weight,
            str(raw.get("evidence_anchor") or "").strip(),
        )
    return None


def load_taxonomy_profile(profile_path: Path | None = None) -> dict[str, Any]:
    """Load local `taxonomy_profile.json` if present; otherwise return clean empty profile."""
    path = get_taxonomy_profile_path(profile_path)
    cache_key = str(path.resolve(strict=False)).lower()
    try:
        mtime = path.stat().st_mtime if path.exists() and path.is_file() else None
    except OSError:
        mtime = None

    with _PROFILE_CACHE_LOCK:
        cached = _PROFILE_CACHE.get(cache_key)
        if cached is not None and cached[0] == mtime:
            return cached[1]

    if mtime is None:
        empty = _empty_taxonomy_profile()
        with _PROFILE_CACHE_LOCK:
            _PROFILE_CACHE[cache_key] = (None, empty)
        return empty

    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}

    projects: list[dict[str, Any]] = []
    for item in raw.get("projects") if isinstance(raw.get("projects"), list) else []:
        norm = _normalize_project_entry(item)
        if norm is not None:
            projects.append(norm)

    edges: list[tuple[str, str, str, str, str, str, float, str]] = []
    raw_edges = raw.get("knowledge_edges") if isinstance(raw.get("knowledge_edges"), list) else raw.get("edges")
    if isinstance(raw_edges, list):
        for e in raw_edges:
            ne = _normalize_knowledge_edge(e)
            if ne is not None:
                edges.append(ne)

    rules_raw = raw.get("classification_rules")
    rules: dict[str, Any] = dict(rules_raw) if isinstance(rules_raw, dict) else {}

    # Pre-normalize frequently accessed rule collections for O(1) classify_file lookups
    rules["_submitted_basenames"] = frozenset(
        str(x).lower() for x in (rules.get("submitted_final_basenames") or []) if str(x).strip()
    ) | SUBMITTED_FINAL_BASENAMES
    rules["_submitted_rel_substrs"] = tuple(
        dict.fromkeys(
            [
                *SUBMITTED_FINAL_RELPATH_SUBSTRS,
                *(str(x).lower() for x in (rules.get("submitted_final_relpath_substrs") or []) if str(x).strip()),
            ]
        )
    )
    rules["_human_verified_basenames"] = frozenset(
        str(x).lower() for x in (rules.get("human_verified_basenames") or []) if str(x).strip()
    ) | HUMAN_VERIFIED_BASENAMES
    rules["_human_verified_rel_substrs"] = tuple(
        dict.fromkeys(
            [
                *HUMAN_VERIFIED_RELPATH_SUBSTRS,
                *(str(x).lower() for x in (rules.get("human_verified_relpath_substrs") or []) if str(x).strip()),
            ]
        )
    )
    rules["_third_party_markers"] = tuple(
        dict.fromkeys(
            [
                *THIRD_PARTY_REPO_MARKERS,
                *(str(x).lower() for x in (rules.get("third_party_repo_markers") or []) if str(x).strip()),
            ]
        )
    )
    rules["_vendored_substrs"] = tuple(
        dict.fromkeys(
            [
                *VENDORED_ENV_PATH_SUBSTRS,
                *(str(x).lower() for x in (rules.get("vendored_env_path_substrs") or []) if str(x).strip()),
            ]
        )
    )
    rules["_pub_plot_substrs"] = tuple(
        dict.fromkeys(
            [
                *PUBLICATION_PLOT_PATH_SUBSTRS,
                *(str(x).lower() for x in (rules.get("publication_plot_path_substrs") or []) if str(x).strip()),
            ]
        )
    )
    rules["_ai_dump_markers"] = tuple(
        dict.fromkeys(
            [
                *AI_DUMP_PATH_MARKERS,
                *(str(x).lower() for x in (rules.get("ai_dump_path_markers") or []) if str(x).strip()),
            ]
        )
    )
    rules["_scratch_basenames"] = frozenset(
        str(x).lower() for x in (rules.get("scratch_basenames") or []) if str(x).strip()
    ) | SCRATCH_BASENAMES

    profile = {
        "schema_version": int(raw.get("schema_version") or 1),
        "workspace_id": str(raw.get("workspace_id") or "").strip(),
        "projects": projects,
        "knowledge_edges": edges,
        "classification_rules": rules,
    }
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE[cache_key] = (mtime, profile)
    return profile


def get_taxonomy_rules(profile_path: Path | None = None) -> dict[str, Any]:
    """Return active normalized `classification_rules` dictionary from local profile (or generic defaults)."""
    profile = load_taxonomy_profile(profile_path)
    rules = profile.get("classification_rules")
    if isinstance(rules, dict) and "_vendored_substrs" in rules:
        return rules
    return {
        "_submitted_basenames": SUBMITTED_FINAL_BASENAMES,
        "_submitted_rel_substrs": SUBMITTED_FINAL_RELPATH_SUBSTRS,
        "_human_verified_basenames": HUMAN_VERIFIED_BASENAMES,
        "_human_verified_rel_substrs": HUMAN_VERIFIED_RELPATH_SUBSTRS,
        "_third_party_markers": THIRD_PARTY_REPO_MARKERS,
        "_vendored_substrs": VENDORED_ENV_PATH_SUBSTRS,
        "_pub_plot_substrs": PUBLICATION_PLOT_PATH_SUBSTRS,
        "_ai_dump_markers": AI_DUMP_PATH_MARKERS,
        "_scratch_basenames": SCRATCH_BASENAMES,
    }


@dataclass(frozen=True)
class FileClassification:
    archetype: str
    modality: str
    verification_tier: str
    verify_weight: float
    is_canonical: int
    is_regenerable: int
    origin: str = "unknown"
    review_state: str = "unreviewed"
    version_state: str = "current"
    adoption_state: str = "proposed"
    deliverable_role: str = "raw_experimental"


def seed_projects(
    conn: sqlite3.Connection,
    workspace_id: str | None = None,
    *,
    profile_path: Path | None = None,
) -> int:
    """Seed logical projects, paths, and baseline edges from local `taxonomy_profile.json` if present.

    Fresh installations without `taxonomy_profile.json` seed 0 projects cleanly so auto-discovery
    and user onboarding define all workspaces dynamically.
    """
    profile = load_taxonomy_profile(profile_path)
    projects: list[dict[str, Any]] = list(profile.get("projects") or [])
    edges: list[tuple[str, str, str, str, str, str, float, str]] = list(profile.get("knowledge_edges") or [])
    if not projects and not edges:
        return 0

    default_ws = (
        workspace_id
        or str(profile.get("workspace_id") or "").strip()
        or getattr(_cfg, "DEFAULT_CORPUS_WORKSPACE_ID", DEFAULT_CORPUS_WORKSPACE_ID)
    )
    profile_default_ws = str(profile.get("workspace_id") or "").strip() or default_ws
    existing_ws_rows = conn.execute("SELECT id, group_id FROM workspaces;").fetchall()
    existing_ws_map: dict[str, str] = {
        str(r["id"]): str(r["group_id"] or "") if "group_id" in r.keys() else ""
        for r in existing_ws_rows
    }
    now = utc_now_iso()
    count = 0

    # Optional profile-specific legacy path cleanups
    rules = profile.get("classification_rules") or {}
    for item in rules.get("legacy_cleanup_paths") or []:
        if not isinstance(item, dict):
            continue
        cpid = str(item.get("project_id") or "").strip()
        cws = str(item.get("workspace_id") or profile_default_ws).strip()
        if workspace_id is not None and cws != workspace_id:
            continue
        crels = [str(x).strip() for x in (item.get("rel_paths") or []) if str(x).strip()]
        if cpid and crels:
            ph = ",".join("?" for _ in crels)
            conn.execute(
                f"DELETE FROM project_paths WHERE workspace_id = ? AND project_id = ? AND rel_path IN ({ph});",
                (cws, cpid, *crels),
            )

    # First pass: seed root projects (parent_id is None), then children so FK constraints hold.
    ordered = [p for p in projects if not p.get("parent_id")] + [
        p for p in projects if p.get("parent_id")
    ]

    proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects);").fetchall()}
    has_group_id = "group_id" in proj_cols

    for proj in ordered:
        explicit_ws = str(proj.get("workspace_id") or "").strip()
        eff_ws = explicit_ws or profile_default_ws
        # When seeding for a specific workspace_id, only seed projects targeting that workspace
        # (prevents cross-workspace binding and avoids FK errors on workspaces not yet in this DB).
        if workspace_id is not None and eff_ws != workspace_id:
            continue
        if existing_ws_map and eff_ws not in existing_ws_map:
            continue
        eff_gid = str(proj.get("group_id") or "").strip() or existing_ws_map.get(eff_ws, "")
        if has_group_id:
            conn.execute(
                """
                INSERT OR IGNORE INTO projects (
                    id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                    group_id, verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    proj["id"],
                    eff_ws,
                    proj["parent_id"],
                    proj["name"],
                    proj["short_label"],
                    proj["summary"],
                    proj["ownership"],
                    proj["status"],
                    proj["domain"],
                    eff_gid,
                    float(proj["verify_tier"]),
                    int(proj["is_pinned"]),
                    float(proj["open_loop_score"]),
                    json.dumps(proj["open_loops"], ensure_ascii=False),
                    json.dumps(proj["tags"], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if eff_gid:
                conn.execute(
                    "UPDATE projects SET group_id = ? WHERE id = ? AND workspace_id = ? AND COALESCE(group_id, '') = '';",
                    (eff_gid, proj["id"], eff_ws),
                )
        else:
            conn.execute(
                """
                INSERT OR IGNORE INTO projects (
                    id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                    verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    proj["id"],
                    eff_ws,
                    proj["parent_id"],
                    proj["name"],
                    proj["short_label"],
                    proj["summary"],
                    proj["ownership"],
                    proj["status"],
                    proj["domain"],
                    float(proj["verify_tier"]),
                    int(proj["is_pinned"]),
                    float(proj["open_loop_score"]),
                    json.dumps(proj["open_loops"], ensure_ascii=False),
                    json.dumps(proj["tags"], ensure_ascii=False),
                    now,
                    now,
                ),
            )
        count += 1

        for rel_path, role, priority in proj["paths"]:
            norm_rel = rel_path.replace("\\", "/").strip("/")
            conn.execute(
                """
                INSERT OR IGNORE INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority)
                VALUES (?, ?, ?, ?, ?);
                """,
                (proj["id"], eff_ws, norm_rel, role, int(priority)),
            )

    ke_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(knowledge_edges);").fetchall()}
    has_origin = "origin" in ke_cols
    existing_pids = {str(r[0]) for r in conn.execute("SELECT id FROM projects;").fetchall()}

    for src_kind, src_id, dst_kind, dst_id, edge_type, label, weight, evidence in edges:
        if src_kind == "project" and src_id not in existing_pids:
            continue
        if dst_kind == "project" and dst_id not in existing_pids:
            continue
        if has_origin:
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at,
                    origin, evidence_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'seed', 1, ?);
                """,
                (src_kind, src_id, dst_kind, dst_id, edge_type, label, float(weight), evidence, now, now, now),
            )
        else:
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (src_kind, src_id, dst_kind, dst_id, edge_type, label, float(weight), evidence, now, now),
            )

    conn.commit()
    return count


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", text.strip().lower()).strip("-")
    if not slug:
        slug = "workspace-folder"
    return slug[:48]


_AUTO_DISCOVER_BLOCKED_EXACT_NAMES: frozenset[str] = frozenset(
    {
        # Literature, reference & static reading dumps
        "articles",
        "article",
        "literature",
        "literatures",
        "references",
        "reference",
        "refs",
        "ref",
        "papers",
        "paper",
        "reading",
        "readings",
        "reading_list",
        "bibliography",
        "bib",
        "textbooks",
        "textbook",
        "books",
        "book",
        "pdfs",
        "pdf",
        "reprints",
        "preprints",
        "citations",
        "参考",
        "参考文献",
        "参考资料",
        "参考论文",
        "文献",
        "文献库",
        "文献资料",
        "文献整理",
        "教材",
        "书籍",
        # MinerU & PDF parse outputs
        "mineru",
        "mineru_out",
        "mineru_output",
        "mineru_outputs",
        "mineru_parse",
        "mineru_parsed",
        "mineru_results",
        "magic-pdf",
        "magic_pdf",
        "auto",
        "hybrid_auto",
        "vlm",
        "parsed_pdfs",
        "pdf_parse",
        "ocr_output",
        # Zotero storage & exports
        "zotero",
        "zotero_storage",
        "zotero_readonly",
        "zotero_export",
        "zotero_backup",
        "storage",
        # Temp, scratch, OS defaults, staging & build clutter
        "tmp",
        "temp",
        "_tmp",
        "_temp",
        "scratch",
        "sandbox",
        "staging",
        "cache",
        "caches",
        "backup",
        "backups",
        "bak",
        "old",
        "archive",
        "archives",
        "trash",
        "recycle",
        "new folder",
        "新建文件夹",
        "临时",
        "临时文件",
        "临时文件夹",
        "草稿",
        "缓存",
        "备份",
        "测试",
        "test",
        "tests",
        "debug",
        "log",
        "logs",
        "output",
        "outputs",
        "dist",
        "build",
        "export",
        "exports",
        "download",
        "downloads",
        "dl",
        "inbox",
        "captures",
        "apk",
        "imggen",
        "android-sdk",
        "gradle-home",
        "misc",
        "other",
        "others",
        "untitled",
    }
)

_AUTO_DISCOVER_BLOCKED_SUBSTRS: tuple[str, ...] = (
    "mineru",
    "magic-pdf",
    "magic_pdf",
    "zotero",
    "zotkit",
    "literature",
    "reference_papers",
    "downloaded_papers",
    "paper_library",
    "paper_cache",
    "reading_list",
    "pdf_parse",
    "parsed_pdf",
    "ocr_output",
    "cleanup-backup",
    "-test-out",
    "_test_out",
    "-src-check",
    "_src_check",
    "tm-payload-",
    "tm-restore-",
    "参考文献",
    "参考资料",
    "参考论文",
    "文献库",
    "文献资料",
    "文献整理",
    "文献收集",
    "%20",
)

_RE_AUTO_DISCOVER_TEMP_NAME = re.compile(
    r"^(?:_?tmp(?:[_\-\s].*)?|_?temp(?:[_\-\s].*)?|scratch(?:[_\-\s].*)?|"
    r"sandbox(?:[_\-\s].*)?|new folder(?:\s*\(\d+\))?|新建文件夹(?:\s*\(\d+\))?|"
    r"临时.*|草稿.*|copy of .*|backup(?:[_\-\s].*)?|"
    r".*-(?:cleanup-)?backups?(?:$|[_\-\s\d].*)|"
    r".*_(?:cleanup_)?backups?(?:$|[_\-\s\d].*)|"
    r".*-(?:ref|dl|check|dump|bak)|"
    r".*_(?:extract|prof|cache|tmp|bak|dump))$",
    re.IGNORECASE,
)
_RE_AUTO_DISCOVER_ET_AL = re.compile(r"\bet\s+al\.?\b", re.IGNORECASE)
_RE_AUTO_DISCOVER_AUTHOR_YEAR_TITLE = re.compile(
    r"^[A-Z][a-z\u00c0-\u024f'\-]{2,}(?:\s+(?:and|&)\s+[A-Z][a-z\u00c0-\u024f'\-]{2,})?"
    r"\s*[-–—_,]\s*(?:19|20)\d{2}\s*[-–—_]\s*.{6,}"
)
_RE_AUTO_DISCOVER_DOI_OR_ARXIV = re.compile(
    r"^(?:1-s2\.0-|10\.\d{4,9}[_\-]|arxiv[_\-\s]?\d{4}\.\d{4,5}|s\d{5}-\d{3}|pii[_\-]|978-\d)",
    re.IGNORECASE,
)
_RE_AUTO_DISCOVER_ZOTERO_KEY = re.compile(r"^(?=.*[A-Z])(?=.*\d)[A-Z0-9]{8}$")
_RE_AUTO_DISCOVER_SENTENCE_PREPS = re.compile(
    r"\b(?:of|in|on|by|for|with|under|using|during|via|from|through|between)\b",
    re.IGNORECASE,
)
_MINERU_ARTIFACT_SUFFIXES: tuple[str, ...] = (
    "_content_list.json",
    "_content_list_v2.json",
    "_middle.json",
    "_model.json",
    "_origin.pdf",
    "_layout.pdf",
    "_span.pdf",
)
_MINERU_SUBDIR_NAMES: frozenset[str] = frozenset({"auto", "hybrid_auto", "vlm"})
_ZOTERO_MARKER_FILENAMES: frozenset[str] = frozenset(
    {"zotero.sqlite", "zotero.sqlite-journal", "zotero.sqlite-wal", ".zotero-ft-cache", ".zotero-ft-info"}
)
_AUTO_DISCOVER_AUTHORED_WORK_EXTS: frozenset[str] = (
    CODE_EXTS
    | MODEL_CAD_EXTS
    | SPREADSHEET_EXTS
    | SLIDE_EXTS
    | MICROSCOPY_RAW_EXTS
    | REGENERABLE_DATA_EXTS
    | frozenset({".docx", ".doc", ".tex", ".rtf"})
) - frozenset({".html", ".htm", ".css"})


def _should_reject_auto_discover_folder(folder_path: Path, rel_posix: str) -> tuple[bool, str | None]:
    """Guardrail preventing single-paper, literature, MinerU, Zotero, or temp folders from becoming projects.

    Supports both scientific research folders and general software/engineering/writing projects
    (Git repos, Python/Node/TS/Rust/Go/docs folders).
    """
    folder_name = folder_path.name.strip()
    low_name = folder_name.lower()
    if not folder_name or folder_name.startswith((".", "_")):
        return True, "hidden_or_scratch_prefix"

    if low_name in _AUTO_DISCOVER_BLOCKED_EXACT_NAMES:
        return True, f"blocked_folder_name:{low_name}"
    if low_name.startswith(("参考", "文献")):
        return True, "blocked_literature_prefix"
    if any(sub in low_name for sub in _AUTO_DISCOVER_BLOCKED_SUBSTRS):
        return True, "blocked_folder_substring"
    if _RE_AUTO_DISCOVER_TEMP_NAME.match(low_name):
        return True, "temp_or_scratch_folder"
    if low_name.endswith(".pdf"):
        return True, "pdf_named_folder"
    if _RE_AUTO_DISCOVER_ET_AL.search(folder_name):
        return True, "paper_citation_et_al"
    if _RE_AUTO_DISCOVER_AUTHOR_YEAR_TITLE.match(folder_name):
        return True, "paper_citation_author_year"
    if _RE_AUTO_DISCOVER_DOI_OR_ARXIV.match(low_name):
        return True, "paper_identifier_folder"
    if (
        len(folder_name) >= 55
        and len(folder_name.split()) >= 7
        and _RE_AUTO_DISCOVER_SENTENCE_PREPS.search(low_name)
    ):
        return True, "paper_title_sentence"

    # Bounded read-only content inspection (max depth 3, max 80 files)
    total_files = 0
    pdf_files = 0
    bib_files = 0
    authored_work_files = 0
    has_project_manifest = False
    has_mineru_artifact = False
    has_mineru_subdir = False
    has_zotero_marker = False
    zotero_key_subdirs = 0
    has_full_md = False
    has_images_dir = False

    stack: list[tuple[Path, str, int]] = [(folder_path, rel_posix, 0)]
    visited_dirs = 0
    max_dirs = 40
    max_files = 80

    while stack and visited_dirs < max_dirs and total_files < max_files:
        cur_dir, cur_rel, depth = stack.pop()
        visited_dirs += 1
        try:
            entries = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for item in entries:
            iname = item.name
            ilow = iname.lower()
            if item.is_dir():
                if depth == 0 and ilow == ".git":
                    has_project_manifest = True
                if is_reparse_point(item):
                    continue
                child_rel = f"{cur_rel}/{iname}"
                skip_d, _ = should_skip_dir(iname, child_rel)
                if skip_d:
                    continue
                # Skip browser/Zotero HTML companion `*_files` asset directories
                if ilow.endswith("_files") and ilow != "supporting_files":
                    continue
                if depth == 0 and ilow in _MINERU_SUBDIR_NAMES:
                    has_mineru_subdir = True
                if depth <= 1 and ilow == "images":
                    has_images_dir = True
                if depth <= 1 and _RE_AUTO_DISCOVER_ZOTERO_KEY.match(iname):
                    zotero_key_subdirs += 1
                if depth < 3 and len(stack) < max_dirs:
                    stack.append((item, child_rel, depth + 1))
                continue

            if not item.is_file():
                continue
            if ilow in _ZOTERO_MARKER_FILENAMES:
                has_zotero_marker = True
            if ilow in ("desktop.ini", "thumbs.db", ".ds_store", ".stignore") or ilow.startswith(("~$", "~syncthing~", "~wrl")):
                continue
            if SYNC_CONFLICT_MARKER in ilow:
                continue

            total_files += 1
            ext = item.suffix.lower()
            if depth <= 1 and ilow in PROJECT_MANIFEST_BASENAMES:
                has_project_manifest = True
                authored_work_files += 1
            if ext == ".pdf":
                pdf_files += 1
            elif ext in (".bib", ".ris", ".enw", ".csl"):
                bib_files += 1
            if any(ilow.endswith(suf) for suf in _MINERU_ARTIFACT_SUFFIXES):
                has_mineru_artifact = True
            if ilow == "full.md" and depth <= 2:
                has_full_md = True
            if ext in _AUTO_DISCOVER_AUTHORED_WORK_EXTS:
                authored_work_files += 1

    if has_zotero_marker:
        return True, "zotero_storage_marker"
    if (zotero_key_subdirs >= 2 or _RE_AUTO_DISCOVER_ZOTERO_KEY.match(folder_name)) and authored_work_files == 0:
        return True, "zotero_storage_layout"
    if (has_mineru_artifact or (has_mineru_subdir and has_full_md) or (has_full_md and has_images_dir)) and authored_work_files == 0:
        return True, "mineru_parse_output"
    if total_files < 2:
        return True, "too_few_files"
    if (pdf_files >= 1 or bib_files >= 1) and authored_work_files == 0 and not has_project_manifest:
        return True, "single_paper_or_pdf_literature_dump"

    return False, None


def _detect_folder_markers(folder_path: Path) -> list[str]:
    """Quickly detect top-level general/research project markers for tags."""
    markers: list[str] = []
    try:
        names = {p.name.lower() for p in folder_path.iterdir()}
    except OSError:
        return markers
    if ".git" in names:
        markers.append("git")
    if "pyproject.toml" in names or "requirements.txt" in names or "setup.py" in names or any(n.endswith(".py") for n in names):
        markers.append("python")
    if "package.json" in names or "tsconfig.json" in names:
        markers.append("node")
    if "cargo.toml" in names:
        markers.append("rust")
    if "go.mod" in names:
        markers.append("go")
    if any(n.endswith((".docx", ".pptx", ".tex")) for n in names):
        markers.append("docs")
    return markers[:5]


def _is_direct_project_root(folder_path: Path) -> bool:
    """Return True if folder_path itself is a single software/research project root (not just a container)."""
    try:
        names = {p.name.lower() for p in folder_path.iterdir()}
    except OSError:
        return False
    if ".git" in names:
        return True
    if names & PROJECT_MANIFEST_BASENAMES:
        return True
    return False


def auto_discover_unrecognized_projects(
    conn: sqlite3.Connection,
    workspace_id: str,
    root_path: Path,
    domain: str = "research",
) -> int:
    """Automatically register genuine multi-file research or general software projects not covered by project_paths.

    Hardened against promoting single-paper folders, citation-title/literature folders,
    MinerU parse outputs, Zotero storage, or temp/scratch directories into top-level projects.
    Strictly read-only and reparse-point guarded.
    """
    if not root_path.exists() or not root_path.is_dir():
        return 0

    existing_rows = conn.execute(
        "SELECT rel_path FROM project_paths WHERE workspace_id = ?;",
        (workspace_id,),
    ).fetchall()
    existing_norm = [str(r["rel_path"]).replace("\\", "/").strip("/").lower() for r in existing_rows]

    ws_group_id = ""
    try:
        ws_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(workspaces);").fetchall()}
        if "group_id" in ws_cols:
            wgr = conn.execute("SELECT group_id FROM workspaces WHERE id = ?;", (workspace_id,)).fetchone()
            if wgr is not None:
                ws_group_id = str(wgr["group_id"] or "").strip()
    except Exception:
        ws_group_id = ""
    proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects);").fetchall()}
    has_proj_gid = "group_id" in proj_cols

    def _is_covered(rel_posix: str) -> bool:
        low = rel_posix.lower()
        for ep in existing_norm:
            if not ep:
                return True
            if low == ep or low.startswith(ep + "/") or ep.startswith(low + "/"):
                return True
        return False

    candidates: list[tuple[str, str, list[str]]] = []
    try:
        top_entries = sorted(root_path.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return 0

    # If the workspace root itself is a direct standalone project (e.g. a single git/Python/Node repo
    # added during onboarding) and has no existing project_paths, register the workspace root cleanly.
    if not existing_norm and domain == "general" and _is_direct_project_root(root_path):
        rejected_root, _ = _should_reject_auto_discover_folder(root_path, root_path.name)
        if not rejected_root:
            now = utc_now_iso()
            pid = f"auto-{_slugify(workspace_id)}"
            markers = _detect_folder_markers(root_path)
            if has_proj_gid:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO projects (
                        id, workspace_id, parent_id, name, short_label, summary,
                        ownership, status, domain, group_id, verify_tier, is_pinned,
                        open_loop_score, open_loops_json, tags_json, created_at, updated_at
                    ) VALUES (?, ?, NULL, ?, ?, ?, 'own_primary', 'active', ?, ?, 0.75, 0, 0.45, '[]', ?, ?, ?);
                    """,
                    (
                        pid,
                        workspace_id,
                        root_path.name,
                        root_path.name[:22],
                        f"Workspace project at {root_path.name}.",
                        domain,
                        ws_group_id,
                        json.dumps(list(dict.fromkeys([root_path.name, *markers, "auto_discovered"])), ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO projects (
                        id, workspace_id, parent_id, name, short_label, summary,
                        ownership, status, domain, verify_tier, is_pinned,
                        open_loop_score, open_loops_json, tags_json, created_at, updated_at
                    ) VALUES (?, ?, NULL, ?, ?, ?, 'own_primary', 'active', ?, 0.75, 0, 0.45, '[]', ?, ?, ?);
                    """,
                    (
                        pid,
                        workspace_id,
                        root_path.name,
                        root_path.name[:22],
                        f"Workspace project at {root_path.name}.",
                        domain,
                        json.dumps(list(dict.fromkeys([root_path.name, *markers, "auto_discovered"])), ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            conn.execute(
                """
                INSERT OR IGNORE INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority)
                VALUES (?, ?, '', 'primary', 100);
                """,
                (pid, workspace_id),
            )
            conn.commit()
            return 1

    container_names = {"research"} if domain == "research" else {"research", "projects", "repos", "workspaces"}

    for entry in top_entries:
        if not entry.is_dir() or is_reparse_point(entry):
            continue
        rel = entry.name
        skip, _ = should_skip_dir(entry.name, rel)
        if skip:
            continue
        priv, _ = is_privacy_excluded(rel)
        if priv:
            continue
        if entry.name.lower() in container_names and not _is_direct_project_root(entry):
            try:
                sub_entries = sorted(entry.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for sub in sub_entries:
                if not sub.is_dir() or is_reparse_point(sub):
                    continue
                sub_rel = f"{entry.name}/{sub.name}"
                s_skip, _ = should_skip_dir(sub.name, sub_rel)
                if s_skip:
                    continue
                s_priv, _ = is_privacy_excluded(sub_rel)
                if s_priv:
                    continue
                if not _is_covered(sub_rel):
                    rejected, _ = _should_reject_auto_discover_folder(sub, sub_rel)
                    if not rejected:
                        candidates.append((sub_rel, sub.name, _detect_folder_markers(sub)))
        elif not _is_covered(rel):
            rejected, _ = _should_reject_auto_discover_folder(entry, rel)
            if not rejected:
                candidates.append((rel, entry.name, _detect_folder_markers(entry)))

    now = utc_now_iso()
    created = 0
    for rel_posix, folder_name, markers in candidates:
        pid = f"auto-{_slugify(workspace_id)}-{_slugify(folder_name)}"
        short = folder_name[:22]
        tags = list(dict.fromkeys([folder_name, *markers, "auto_discovered"]))
        if has_proj_gid:
            conn.execute(
                """
                INSERT OR IGNORE INTO projects (
                    id, workspace_id, parent_id, name, short_label, summary,
                    ownership, status, domain, group_id, verify_tier, is_pinned,
                    open_loop_score, open_loops_json, tags_json, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, 'own_primary', 'active', ?, ?, 0.65, 0, 0.50, '[]', ?, ?, ?);
                """,
                (
                    pid,
                    workspace_id,
                    folder_name,
                    short,
                    f"Auto-discovered workspace project at {rel_posix}.",
                    domain,
                    ws_group_id,
                    json.dumps(tags, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                INSERT OR IGNORE INTO projects (
                    id, workspace_id, parent_id, name, short_label, summary,
                    ownership, status, domain, verify_tier, is_pinned,
                    open_loop_score, open_loops_json, tags_json, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, 'own_primary', 'active', ?, 0.65, 0, 0.50, '[]', ?, ?, ?);
                """,
                (
                    pid,
                    workspace_id,
                    folder_name,
                    short,
                    f"Auto-discovered workspace project at {rel_posix}.",
                    domain,
                    json.dumps(tags, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority)
            VALUES (?, ?, ?, 'primary', 110);
            """,
            (pid, workspace_id, rel_posix),
        )
        created += 1

    if created:
        conn.commit()
    return created


class ProjectPathMatcher:
    """Fast longest/highest-priority prefix matcher from POSIX rel_path -> project_id."""

    def __init__(self, rules: list[tuple[str, str, int]]) -> None:
        self._rules: list[tuple[str, str, int]] = sorted(
            [(p.replace("\\", "/").strip("/").lower(), pid, prio) for p, pid, prio in rules],
            key=lambda item: (item[2], len(item[0])),
            reverse=True,
        )

    @classmethod
    def from_db(cls, conn: sqlite3.Connection, workspace_id: str) -> "ProjectPathMatcher":
        rows = conn.execute(
            "SELECT rel_path, project_id, match_priority FROM project_paths WHERE workspace_id = ?;",
            (workspace_id,),
        ).fetchall()
        return cls([(str(r["rel_path"]), str(r["project_id"]), int(r["match_priority"])) for r in rows])

    def match(self, rel_path: str) -> str | None:
        norm = rel_path.replace("\\", "/").strip("/").lower()
        if not norm:
            return None
        fallback_pid: str | None = None
        for prefix, pid, _ in self._rules:
            if not prefix:
                if fallback_pid is None:
                    fallback_pid = pid
                continue
            if norm == prefix or norm.startswith(prefix + "/"):
                return pid
        return fallback_pid


def is_vendored_or_env_artifact(
    norm: str,
    padded: str,
    low_name: str,
    low_ext: str,
    project_id: str | None = None,
) -> bool:
    """Return True if file is a vendored 3rd-party dependency, cloned repo asset, ML weight, or software installer."""
    rules = get_taxonomy_rules()
    if low_name in VENDORED_METADATA_BASENAMES:
        return True
    if low_ext in MODEL_WEIGHT_AND_PKG_EXTS or low_ext in BINARY_LIB_EXTS:
        return True
    if low_ext in (".exe", ".msi", ".xpi") or low_name.startswith("poppler-"):
        return True
    if any(sub in padded for sub in rules["_vendored_substrs"]):
        return True
    if any(norm.startswith(m) for m in rules["_third_party_markers"]):
        if low_name in ("readme.md", "readme_cn.md", "readme.zh-cn.md") and norm.count("/") <= 3:
            return False
        return True
    return False


_RE_SCREENSHOT_OR_PHOTO_NAME = re.compile(
    r"(?:qq截图|qq图片|微信图片|微信截图|屏幕截图|截屏|截图|weixin[\s_]*image|wechat|screenshot|snipaste|screen[\s_]*shot|"
    r"chatgpt[\s_]*image|^img_\d|^dsc_?\d|^mvimg_|^pxl_|^picture\d+\.|安装步骤)",
    re.IGNORECASE,
)

_RE_ADMIN_OR_SCHEDULE_DOC = re.compile(
    r"(?:application[\s_\-]*form|postponement|delay[\s_\-]+in[\s_\-]+submission|research[\s_\-]+topic|"
    r"travel[\s_\-]+abroad|absence|courseregistration|course[\s_\-]+registration|study[\s_\-]+program|"
    r"change[\s_\-]+of[\s_\-]+dates|study[\s_\-]+certificate|transcript|certificate[\s_\-]+and[\s_\-]+transcript|"
    r"waiver[\s_\-]+request|exclusion[\s_\-]+of[\s_\-]+courses|tutor[\s_\-]+readiness|labor[\s_\-]+service|agreement|"
    r"code[\s_\-]+of[\s_\-]+conduct|graduate[\s_\-]+school[\s_\-]+regulations|academic[\s_\-]+calendar|thesis-process-students|"
    r"timetable|time[\s_\-]+table|\bschedule\b|gs[\s_\-]+courses|choose[\s_\-]+courses|acceptable[\s_\-]+use[\s_\-]+policy|reimbursement|"
    r"stay[\s_\-]+arrangement|advisor'?s[\s_\-]+approval|approval[\s_\-]+of[\s_\-]+advisor|publication[\s_\-]+screen|"
    r"校历|审批|申请表|申请书|请假|延期|选课|课表|排课|成绩单|在读证明|报销|劳务协议|行为准则)",
    re.IGNORECASE,
)

_ADMIN_OR_SCHEDULE_ALLOWED_EXTS: frozenset[str] = (
    PROSE_DOC_EXTS
    | SPREADSHEET_EXTS
    | frozenset({".txt", ".eml", ".msg", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
)

_RE_SEMESTER_ROOT_DIR = re.compile(r"^(?:2[3-9]\s*(?:winter|spring|summer|fall|autumn))$", re.IGNORECASE)


def is_academic_admin_or_schedule_artifact(
    norm: str,
    padded: str,
    low_name: str,
    low_ext: str,
    content_hint: str = "",
) -> bool:
    """Return True if filename or extracted document/OCR content indicates an administrative form, calendar/timetable/schedule, approval record, or email."""
    if low_ext not in _ADMIN_OR_SCHEDULE_ALLOWED_EXTS:
        return False
    if low_ext in (".eml", ".msg"):
        return True
    if _RE_ADMIN_OR_SCHEDULE_DOC.search(low_name):
        return True
    if content_hint:
        low_c = content_hint[:1200].lower()
        if any(
            marker in low_c
            for marker in (
                "academic calendar",
                "study week no",
                "summer semester first day",
                "study program form",
                "i wish to register to the following courses",
                "application form for graduate students",
                "postponement request",
                "delay in submission of the research topic",
                "request for change of dates of stay",
                "request for waiver of studies",
                "exclusion of courses",
                "study course changes",
                "tutor teaching form",
                "labor service agreement",
                "劳 务 协 议 书",
                "劳务协议书",
                "this is an official certificate only if",
                "this is to confirm that",
                "certificate and transcript request",
                "graduate students code of conduct",
                "graduate school regulations",
                "computing acceptable use policy",
                "groupschedule",
                "graduate course list",
            )
        ):
            return True
    return False


def is_screenshot_or_camera_photo(
    norm: str,
    padded: str,
    low_name: str,
    low_ext: str,
    project_id: str | None = None,
    visual_kind: str = "",
) -> bool:
    """Return True if intrinsic visual/OCR classification or capture naming identifies a screenshot/photo/diagram (NOT a plot)."""
    if low_ext not in IMAGE_EXTS or low_ext in (".svg", ".ico", ".emf"):
        return False
    if visual_kind in (
        "timetable_schedule",
        "admin_form_or_cert",
        "ui_or_software_screenshot",
        "classroom_or_camera_photo",
        "schematic_or_flowchart",
    ):
        return True
    if visual_kind == "scientific_plot":
        return False
    if _RE_SCREENSHOT_OR_PHOTO_NAME.search(low_name):
        return True
    parent_seg = norm.rsplit("/", 1)[0] if "/" in norm else ""
    if _RE_SEMESTER_ROOT_DIR.match(parent_seg):
        return True
    if any(
        seg in padded
        for seg in (
            "/tentative list of graduate courses",
            "/xuanke/",
            "/literature_sources/",
            "/seminar/pic/",
        )
    ):
        return True
    if project_id == "admin-personal-and-stray":
        return True
    return False


def _is_html_companion_files_dir(padded: str) -> bool:
    """Match HTML/Markdown companion `*_files/` asset folders WITHOUT matching `/supporting_files/`."""
    return "_files/" in padded and "/supporting_files/" not in padded


def is_scientific_plot_or_figure_asset(norm: str, padded: str, low_name: str, low_ext: str) -> bool:
    """Return True if a .tif/.tiff/.svg/.png/.pdf is a scientific plot/composite figure (NOT a raw microscope frame or UI icon)."""
    if low_ext not in (".tif", ".tiff", ".svg", ".png", ".pdf"):
        return False
    rules = get_taxonomy_rules()
    if any(
        bad in padded
        for bad in (
            "/dir_measurements/",
            "/02_sem_position_images/",
            "/03_om_etching_images/",
            "/docx_media/",
            "/ppt_media/",
            "/word/media/",
            "/embedded_media/",
            "/docx_render_check/",
            "/final_lo_render",
            "/qa_render/",
            "/figcheck/",
            "/icons/",
        )
    ) or _is_html_companion_files_dir(padded):
        return False
    if "dir_overlay" in low_name or "signature" in low_name:
        return False
    if any(sub in padded for sub in rules["_pub_plot_substrs"]):
        return True
    if _RE_PUBLICATION_PLOT_NAME.search(low_name):
        if any(k in padded for k in ("/sem/", "/fib, tem/", "/microscopy/")) and not any(
            p in low_name for p in ("triptych", "arrhenius", "digitiz", "thermal_fit", "misorientation", "thickness", "astm")
        ):
            return False
        return True
    if low_ext == ".svg" and any(
        k in padded for k in ("/figures/", "/plots/", "/charts/", "/diffusion/", "/heat transfer/", "/xrd/", "/writing/")
    ):
        return True
    return False


def _is_superseded_plot_figure_version(norm: str, padded: str, low_name: str) -> bool:
    """Detect older iteration directories of multi-version publication figures."""
    if any(
        old in padded
        for old in (
            "/analysis_history/",
            "/backups",
            "/backup/",
            "/archive/",
            "/old/",
            "/staging/",
        )
    ):
        return True
    return False


def _is_curated_publication_figure(norm: str, padded: str, low_name: str, low_ext: str) -> bool:
    """Distinguish genuine final curated publication figures (.tiff/.tif/.svg/.pdf/.png) from intermediate sweep plots."""
    if _is_superseded_plot_figure_version(norm, padded, low_name):
        return False
    if any(
        bad in padded
        for bad in (
            "/work/",
            "/staging/",
            "/tmp/",
            "/_tmp/",
            "/histories/",
            "/previews/",
            "/diagnostics/",
            "/processed_images/",
            "/plots_individual/",
            "/plots_zoom/",
            "/docx_imgs/",
            "/word/media/",
            "/native_images/",
            "/render/",
        )
    ) or _is_html_companion_files_dir(padded):
        return False

    if low_ext not in (".tiff", ".tif", ".svg", ".pdf", ".png"):
        return False

    if any(k in padded for k in ("/final_figures/", "/final_tiffs/", "/paper_revision/")):
        return True
    if any(k in padded for k in ("/figures/", "/vector/")) and (
        re.match(r"^fig(?:ure)?[_\-\s]*[0-9a-z]", low_name) or "triptych" in low_name or "overview" in low_name
    ):
        return True
    return False


def _is_master_code_or_model(norm: str, padded: str, low_name: str, low_ext: str, project_id: str | None) -> bool:
    """Identify primary authored source code, engineering entrypoints & master CAD/simulation models."""
    if any(
        bad in padded
        for bad in (
            "/tmp/", "/_tmp/", "/histories/", "/backups/", "/backup/", "/work/", "/staging/",
            "/archive/", "/tests/", "/test_", "/docx_imgs/", "/__pycache__/", "/dist/", "/build/",
        )
    ):
        return False
    if any(k in low_name for k in ("副本", " - copy", "copy of", "tmp_", "_tmp")):
        return False
    if low_name.startswith(("test_", "debug_", "check_", "inspect_", "dump_", "scratch_")) or low_name.endswith(
        ("_test.py", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")
    ):
        return False

    if low_ext in (".lmp", ".meam"):
        return norm.count("/") <= 3

    if low_ext == ".mph":
        return "modified_" not in low_name and "backup" not in low_name

    if low_ext in (".sldasm", ".step", ".stp"):
        return norm.count("/") <= 3 and "backup" not in low_name

    if low_ext not in CODE_EXTS:
        return False
    if low_name in ("__init__.py", "setup.py"):
        return False

    # General software & scientific primary code locations
    if any(seg in padded for seg in ("/src/", "/lib/", "/app/", "/pkg/", "/cmd/", "/scripts/", "/backend/", "/frontend/src/")):
        return True
    if norm.count("/") <= 2:
        return True
    return False


def _with_four_dims(
    base: FileClassification,
    *,
    norm: str,
    padded: str,
    low_name: str,
    low_ext: str,
    is_vendored: bool,
    is_submitted_final: bool,
    is_human_verified: bool,
) -> FileClassification:
    """Attach orthogonal 4-dim status + deliverable_role and enforce strict canonical/AI-draft invariants."""
    arch = base.archetype
    tier = base.verification_tier
    is_canon = base.is_canonical
    role = base.deliverable_role
    rules = get_taxonomy_rules()

    if tier == "excluded":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="excluded",
            verify_weight=0.0,
            is_canonical=0,
            is_regenerable=0,
            origin="human",
            review_state="unknown",
            version_state="current",
            adoption_state="withdrawn",
            deliverable_role="excluded",
        )

    if is_vendored or role == "vendored_env":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="regenerable",
            verify_weight=min(base.verify_weight, 0.08),
            is_canonical=0,
            is_regenerable=1,
            origin="external",
            review_state="unreviewed",
            version_state="current",
            adoption_state="withdrawn",
            deliverable_role="vendored_env",
        )

    if is_submitted_final or role == "submitted_final":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="human_verified",
            verify_weight=0.998,
            is_canonical=1,
            is_regenerable=0,
            origin="human",
            review_state="verified",
            version_state="current",
            adoption_state="submitted",
            deliverable_role="submitted_final",
        )

    # Heuristic flagship deliverables NEVER forge review_state='verified' or verification_tier='human_verified'.
    if is_human_verified or tier == "human_verified":
        eff_role = role if role in ("workspace_guide", "master_code", "curated_figure") else "core_deliverable"
        hv_w = min(max(base.verify_weight, 0.88), 0.94)
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="canonical",
            verify_weight=hv_w,
            is_canonical=1,
            is_regenerable=0,
            origin="human",
            review_state="unreviewed",
            version_state="current",
            adoption_state="adopted",
            deliverable_role=eff_role,
        )

    if SYNC_CONFLICT_MARKER in low_name or tier == "superseded" or role == "version_history":
        v_state = "duplicate" if SYNC_CONFLICT_MARKER in low_name else "historical"
        orig = (
            "agent"
            if any(m in padded for m in rules["_ai_dump_markers"])
            else ("human" if arch in ("manuscript", "presentation", "spreadsheet", "code") else "unknown")
        )
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="superseded",
            verify_weight=min(base.verify_weight, 0.22),
            is_canonical=0,
            is_regenerable=base.is_regenerable,
            origin=orig,
            review_state="unreviewed",
            version_state=v_state,
            adoption_state="withdrawn",
            deliverable_role="version_history",
        )

    if arch == "qa_render":
        return FileClassification(
            archetype="qa_render",
            modality=base.modality,
            verification_tier="regenerable",
            verify_weight=0.12,
            is_canonical=0,
            is_regenerable=1,
            origin="agent",
            review_state="unreviewed",
            version_state="historical",
            adoption_state="withdrawn",
            deliverable_role="ai_process_junk",
        )

    if tier == "ai_draft" or role in ("ai_useful_draft", "ai_process_junk"):
        eff_role = role if role in ("ai_useful_draft", "ai_process_junk") else "ai_useful_draft"
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="ai_draft",
            verify_weight=base.verify_weight,
            is_canonical=0,
            is_regenerable=base.is_regenerable,
            origin="agent",
            review_state="unreviewed",
            version_state="candidate",
            adoption_state="proposed",
            deliverable_role=eff_role,
        )

    if role == "raw_experimental":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="reference",
            verify_weight=min(base.verify_weight, 0.70),
            is_canonical=0,
            is_regenerable=0,
            origin="instrument",
            review_state="unreviewed",
            version_state="current",
            adoption_state="proposed",
            deliverable_role="raw_experimental",
        )

    if role == "raw_simulation" or tier == "regenerable":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="regenerable",
            verify_weight=min(base.verify_weight, 0.35),
            is_canonical=0,
            is_regenerable=1,
            origin="simulation",
            review_state="unreviewed",
            version_state="current",
            adoption_state="proposed",
            deliverable_role="raw_simulation",
        )

    if role == "reference_literature" or tier == "reference":
        return FileClassification(
            archetype=arch,
            modality=base.modality,
            verification_tier="reference",
            verify_weight=base.verify_weight,
            is_canonical=is_canon,
            is_regenerable=0,
            origin="external",
            review_state="unreviewed",
            version_state="current",
            adoption_state="adopted" if is_canon == 1 else "proposed",
            deliverable_role="reference_literature",
        )

    orig = "simulation" if role == "curated_figure" and "/comsol/" in padded else "human"
    return FileClassification(
        archetype=arch,
        modality=base.modality,
        verification_tier="canonical",
        verify_weight=base.verify_weight,
        is_canonical=1 if is_canon else 0,
        is_regenerable=0,
        origin=orig,
        review_state="unreviewed",
        version_state="current",
        adoption_state="adopted" if is_canon else "proposed",
        deliverable_role=role if is_canon else "reference_literature",
    )


def apply_user_file_decision(
    cls: FileClassification,
    decision: dict[str, Any] | None,
) -> FileClassification:
    """Overlay an authoritative `file_decisions` record onto heuristic classification."""
    if not decision:
        return cls
    review_state = str(decision.get("review_state") or cls.review_state)
    adoption_state = str(decision.get("adoption_state") or cls.adoption_state)
    is_canon = cls.is_canonical
    tier = cls.verification_tier
    weight = cls.verify_weight
    role = cls.deliverable_role

    if review_state == "verified":
        tier = "human_verified"
        weight = max(weight, 0.98)
        is_canon = 1
        if adoption_state == "submitted":
            role = "submitted_final"
        elif role not in ("submitted_final", "workspace_guide", "master_code", "curated_figure"):
            role = "core_deliverable"
    elif review_state == "rejected" or adoption_state == "withdrawn":
        is_canon = 0
        weight = min(weight, 0.20)
    elif adoption_state in ("adopted", "submitted", "published"):
        is_canon = 1
        weight = max(weight, 0.90)
        if adoption_state in ("submitted", "published"):
            role = "submitted_final"
        elif role not in ("workspace_guide", "master_code", "curated_figure"):
            role = "core_deliverable"

    return FileClassification(
        archetype=cls.archetype,
        modality=cls.modality,
        verification_tier=tier,
        verify_weight=weight,
        is_canonical=is_canon,
        is_regenerable=cls.is_regenerable,
        origin=cls.origin,
        review_state=review_state,
        version_state=cls.version_state,
        adoption_state=adoption_state,
        deliverable_role=role,
    )


def classify_file(
    rel_path: str,
    name: str,
    ext: str,
    size_bytes: int = 0,
    project_id: str | None = None,
    decision: dict[str, Any] | None = None,
    already_not_excluded: bool = False,
    content_hint: str = "",
    visual_kind: str = "",
) -> FileClassification:
    """Deep deterministic classification separating real deliverables & source code from raw/vendored/AI clutter."""
    norm = rel_path.replace("\\", "/").strip("/").lower()
    padded = f"/{norm}/"
    low_name = name.lower()
    low_ext = ext.lower()
    rules = get_taxonomy_rules()

    excluded = False if already_not_excluded else is_privacy_excluded(norm)[0]
    if excluded:
        base_excl = FileClassification("other", "doc", "excluded", 0.0, 0, 0, deliverable_role="excluded")
        return apply_user_file_decision(
            _with_four_dims(
                base_excl,
                norm=norm,
                padded=padded,
                low_name=low_name,
                low_ext=low_ext,
                is_vendored=False,
                is_submitted_final=False,
                is_human_verified=False,
            ),
            decision,
        )

    is_vendored = is_vendored_or_env_artifact(norm, padded, low_name, low_ext, project_id=project_id)
    is_in_history_or_backup = any(
        k in padded
        for k in (
            "/histories/",
            "/backups/",
            "/backup/",
            "/copy - ",
            "/archive/",
            "/old/",
            "/mineru-test-out/",
        )
    ) or bool(re.search(r"/[^/]*-(?:cleanup-)?backups?[^/]*/", padded))
    has_explicit_revision_marker = (
        any(sub in norm for sub in rules["_human_verified_rel_substrs"])
        or bool(re.search(r"(?:_revised|_final|_修订|定稿)", low_name))
    )
    is_copy_name = (
        "副本" in low_name
        or " - copy" in low_name
        or low_name.startswith("copy - ")
        or low_name.startswith("copy of ")
    ) and not has_explicit_revision_marker
    is_ai_dump_path = any(m in padded for m in rules["_ai_dump_markers"])

    is_submitted_final = (
        not is_vendored
        and not is_in_history_or_backup
        and not is_ai_dump_path
        and (
            low_name in rules["_submitted_basenames"]
            or any(sub in norm for sub in rules["_submitted_rel_substrs"])
        )
    )
    is_human_verified = (
        not is_vendored
        and not is_in_history_or_backup
        and not is_ai_dump_path
        and not is_copy_name
        and (
            is_submitted_final
            or low_name in rules["_human_verified_basenames"]
            or any(sub in norm for sub in rules["_human_verified_rel_substrs"])
        )
    )

    def _finish(base: FileClassification) -> FileClassification:
        enriched = _with_four_dims(
            base,
            norm=norm,
            padded=padded,
            low_name=low_name,
            low_ext=low_ext,
            is_vendored=is_vendored,
            is_submitted_final=is_submitted_final,
            is_human_verified=is_human_verified,
        )
        return apply_user_file_decision(enriched, decision)

    # 1. Sync conflict copies
    if SYNC_CONFLICT_MARKER in low_name:
        mod = "slide" if low_ext in SLIDE_EXTS else ("media" if low_ext in IMAGE_EXTS | MICROSCOPY_RAW_EXTS else "doc")
        return _finish(FileClassification("other", mod, "superseded", 0.05, 0, 0, deliverable_role="version_history"))

    # 2. Vendored / 3rd-party / environment / ML weight / binary lib / installer
    if is_vendored:
        if low_ext in BINARY_LIB_EXTS | MODEL_WEIGHT_AND_PKG_EXTS:
            return _finish(FileClassification("binary_lib", "archive", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        if low_ext in ARCHIVE_EXTS:
            return _finish(FileClassification("archive", "archive", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        if low_ext in CODE_EXTS:
            return _finish(FileClassification("code", "code", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        if low_ext in CONFIG_EXTS:
            return _finish(FileClassification("config", "code", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        if low_ext in IMAGE_EXTS | MICROSCOPY_RAW_EXTS:
            return _finish(FileClassification("plot_figure", "media", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        return _finish(FileClassification("reference_doc", "doc", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))

    # 3. Explicit scratch / bare-number / workspace-root scratch dumps (`_*.json`, `_*.log`, `_*.tmp`, `_pg*.png`, `*.db-wal`, `_*.ps1`)
    is_root_scratch = (
        ("/" not in norm and bool(re.match(
            r"^(?:_[^/]+\.(?:json|log|tmp|ps1|bat|cmd|sh|py|txt|out|err|bak|png|jpe?g|webp|bmp|html?|xml|csv|db)|"
            r"_pg\d+\.(?:png|jpe?g|webp|bmp)|_bs_[^/]+\.(?:png|jpe?g|webp|bmp))$",
            low_name,
        )))
        or bool(re.match(r"^(?:_pg\d+|_bs_[^/]+)\.(?:png|jpe?g|webp|bmp)$", low_name))
        or low_name.endswith((".db-wal", ".db-shm", ".db-journal", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal"))
    )
    if low_name in rules["_scratch_basenames"] or _RE_BARE_NUM_DOC.match(low_name) or is_root_scratch:
        mod = "slide" if low_ext in SLIDE_EXTS else ("data" if low_ext in SPREADSHEET_EXTS else ("media" if low_ext in IMAGE_EXTS else "doc"))
        return _finish(FileClassification("ai_dump", mod, "regenerable" if is_root_scratch else "ai_draft", 0.08 if is_root_scratch else 0.15, 0, 1 if is_root_scratch else 0, deliverable_role="ai_process_junk"))

    # 3b. Vector design source files (`.ai` — pairs with `.pdf` in cross-format artifact families)
    if low_ext == ".ai":
        if is_in_history_or_backup or is_copy_name:
            return _finish(FileClassification("plot_figure", "media", "superseded", 0.22, 0, 0, deliverable_role="version_history"))
        return _finish(FileClassification("plot_figure", "media", "canonical", 0.88, 1, 0, deliverable_role="core_deliverable"))

    # 4. Microscopy raw acquisitions vs publication-plot / scientific-figure TIFFs
    if low_ext in MICROSCOPY_RAW_EXTS:
        if (
            any(
                k in padded
                for k in (
                    "/docx_media/",
                    "/ppt_media/",
                    "/embedded_media/",
                    "/word/media/",
                    "/histories/",
                )
            )
            or _is_html_companion_files_dir(padded)
            or is_ai_dump_path
        ):
            return _finish(FileClassification("qa_render", "media", "regenerable", 0.18, 0, 1, deliverable_role="ai_process_junk"))
        if low_ext in (".tif", ".tiff"):
            if _is_curated_publication_figure(norm, padded, low_name, low_ext):
                return _finish(FileClassification("plot_figure", "media", "canonical", 0.91, 1, 0, deliverable_role="curated_figure"))
            if is_scientific_plot_or_figure_asset(norm, padded, low_name, low_ext):
                if _is_superseded_plot_figure_version(norm, padded, low_name):
                    return _finish(FileClassification("plot_figure", "media", "superseded", 0.25, 0, 0, deliverable_role="version_history"))
                return _finish(FileClassification("plot_figure", "media", "regenerable", 0.45, 0, 1, deliverable_role="raw_simulation"))
        return _finish(FileClassification("micrograph_raw", "media", "reference", 0.68, 0, 0, deliverable_role="raw_experimental"))

    # 5. Presentations (.pptx / .ppt)
    if low_ext in SLIDE_EXTS:
        if is_human_verified:
            return _finish(FileClassification("presentation", "slide", "human_verified", 1.00, 1, 0, deliverable_role="core_deliverable"))
        if is_in_history_or_backup or is_copy_name:
            return _finish(FileClassification("presentation", "slide", "superseded", 0.22, 0, 0, deliverable_role="version_history"))
        if is_ai_dump_path or any(k in padded for k in ("/exports/", "/skill_templates/")):
            return _finish(FileClassification("presentation", "slide", "ai_draft", 0.30, 0, 1, deliverable_role="ai_process_junk"))
        if "/参考/" in padded or "/references/" in padded:
            return _finish(FileClassification("presentation", "slide", "reference", 0.65, 0, 0, deliverable_role="reference_literature"))
        if "template" in low_name:
            return _finish(FileClassification("presentation", "slide", "reference", 0.68, 0, 0, deliverable_role="reference_literature"))
        if "compressed" in low_name:
            return _finish(FileClassification("presentation", "slide", "superseded", 0.25, 0, 0, deliverable_role="version_history"))
        return _finish(FileClassification("presentation", "slide", "canonical", 0.86, 1, 0, deliverable_role="core_deliverable"))

    # 6. Spreadsheets (.xlsx / .xls / .ods)
    if low_ext in SPREADSHEET_EXTS:
        if is_human_verified:
            return _finish(FileClassification("spreadsheet", "data", "human_verified", 0.96, 1, 0, deliverable_role="core_deliverable"))
        if is_in_history_or_backup or is_copy_name or is_ai_dump_path:
            return _finish(FileClassification("spreadsheet", "data", "superseded", 0.22, 0, 0, deliverable_role="version_history"))
        if (
            low_name.startswith(("measurement_data_", "real-time_measurement_data"))
            or ("/outputs/" in padded and "summary" not in low_name and "汇总" not in low_name)
        ):
            return _finish(FileClassification("spreadsheet", "data", "reference", 0.58, 0, 0, deliverable_role="raw_experimental"))
        return _finish(FileClassification("spreadsheet", "data", "canonical", 0.84, 1, 0, deliverable_role="core_deliverable"))

    # 7. Archives (.zip / .7z / .rar / .tar.gz)
    if low_ext in ARCHIVE_EXTS:
        return _finish(FileClassification("archive", "archive", "regenerable", 0.18, 0, 1, deliverable_role="version_history"))

    # 8. CAD, FEA & OriginLab models (.mph / .sldasm / .step / .opju / .cif)
    if low_ext in MODEL_CAD_EXTS:
        if is_human_verified:
            return _finish(FileClassification("model_cad", "data", "human_verified", 0.96, 1, 0, deliverable_role="core_deliverable"))
        if low_ext in (".opju", ".oggu") and not is_in_history_or_backup and not is_copy_name:
            return _finish(FileClassification("model_cad", "data", "canonical", 0.88, 1, 0, deliverable_role="core_deliverable"))
        if _is_master_code_or_model(norm, padded, low_name, low_ext, project_id):
            return _finish(FileClassification("model_cad", "data", "canonical", 0.86, 1, 0, deliverable_role="master_code"))
        return _finish(FileClassification("model_cad", "data", "regenerable", 0.30, 0, 1, deliverable_role="raw_simulation"))

    # 9. Bulk data & simulation outputs (.csv / .dat / .npz / .npy / .vtk / .log)
    if low_ext in REGENERABLE_DATA_EXTS:
        if low_ext in (".csv", ".dat", ".raw") and any(k in padded for k in ("/raw/", "/measurements/", "/sem/", "/xrd/", "/gixrd/", "/experiments/")):
            return _finish(FileClassification("sim_output", "data", "reference", 0.65, 0, 0, deliverable_role="raw_experimental"))
        return _finish(FileClassification("sim_output", "data", "regenerable", 0.22, 0, 1, deliverable_role="raw_simulation"))

    # 10. Images (.png / .jpg / .bmp / .svg / .emf / .webp)
    if low_ext in IMAGE_EXTS:
        if (
            any(
                k in padded
                for k in (
                    "/docx_render_check/",
                    "/qa_audit",
                    "/qa_render/",
                    "/qa_report",
                    "/codex_preview_export/",
                    "/diff_pages/",
                    "/a_render/",
                    "/b_render/",
                    "/reference_render/",
                    "/histories/",
                    "/final_lo_render",
                    "/figcheck/",
                    "/embedded_media/",
                    "/word/media/",
                    "/docx_media/",
                    "/docx_imgs/",
                    "/ppt_media/",
                )
            )
            or (("/tmp/" in padded or "/render" in padded) and re.match(r"^(?:diff-)?page[-_]\d+\.", low_name) is not None)
            or _is_html_companion_files_dir(padded)
        ):
            return _finish(FileClassification("qa_render", "media", "regenerable", 0.15, 0, 1, deliverable_role="ai_process_junk"))
        if low_ext == ".svg":
            if _is_curated_publication_figure(norm, padded, low_name, low_ext):
                return _finish(FileClassification("plot_figure", "media", "canonical", 0.88, 1, 0, deliverable_role="curated_figure"))
            if is_scientific_plot_or_figure_asset(norm, padded, low_name, low_ext) and _is_superseded_plot_figure_version(norm, padded, low_name):
                return _finish(FileClassification("plot_figure", "media", "superseded", 0.25, 0, 0, deliverable_role="version_history"))
            return _finish(FileClassification("plot_figure", "media", "regenerable", 0.30, 0, 1, deliverable_role="raw_simulation"))
        if low_ext in (".ico", ".emf"):
            return _finish(FileClassification("plot_figure", "media", "regenerable", 0.20, 0, 1, deliverable_role="raw_simulation"))
        if _is_curated_publication_figure(norm, padded, low_name, low_ext):
            return _finish(FileClassification("plot_figure", "media", "canonical", 0.88, 1, 0, deliverable_role="curated_figure"))
        if visual_kind == "ui_icon":
            return _finish(FileClassification("plot_figure", "media", "regenerable", 0.08, 0, 1, deliverable_role="vendored_env"))
        if is_scientific_plot_or_figure_asset(norm, padded, low_name, low_ext) and _is_superseded_plot_figure_version(norm, padded, low_name):
            return _finish(FileClassification("plot_figure", "media", "superseded", 0.25, 0, 0, deliverable_role="version_history"))
        if is_academic_admin_or_schedule_artifact(norm, padded, low_name, low_ext, content_hint=content_hint):
            return _finish(FileClassification("reference_doc", "media", "reference", 0.72, 0, 0, deliverable_role="reference_literature"))
        if is_screenshot_or_camera_photo(norm, padded, low_name, low_ext, project_id, visual_kind=visual_kind):
            return _finish(FileClassification("reference_doc", "media", "reference", 0.70, 0, 0, deliverable_role="reference_literature"))
        if any(k in padded for k in ("/sem/", "/fib, tem/", "/microscopy/")):
            return _finish(FileClassification("micrograph_raw", "media", "reference", 0.64, 0, 0, deliverable_role="raw_experimental"))
        return _finish(FileClassification("plot_figure", "media", "regenerable", 0.30, 0, 1, deliverable_role="raw_simulation"))

    # 10b. Standalone Interactive HTML Showcases / Viewers / Portable Reports (.html / .htm)
    if low_ext in (".html", ".htm"):
        if is_submitted_final:
            return _finish(FileClassification("interactive_showcase", "media", "human_verified", 0.99, 1, 0, deliverable_role="submitted_final"))
        if is_human_verified:
            return _finish(FileClassification("interactive_showcase", "media", "human_verified", 0.96, 1, 0, deliverable_role="core_deliverable"))
        if is_ai_dump_path or is_in_history_or_backup or "/tmp/" in padded or "/build/" in padded or "_files/" in padded or "preview" in low_name:
            return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.22, 0, 1, deliverable_role="ai_process_junk"))
        is_showcase = any(
            k in low_name
            for k in (
                "showcase",
                "3d",
                "viewer",
                "daylight",
                "interactive",
                "gallery",
                "report",
                "dashboard",
                "visualization",
                "animation",
            )
        )
        if is_showcase and size_bytes >= 10_000:
            is_top_promoted = norm.count("/") <= 2
            return _finish(
                FileClassification(
                    "interactive_showcase",
                    "media",
                    "canonical",
                    0.94 if is_top_promoted else 0.86,
                    1,
                    0,
                    deliverable_role="core_deliverable",
                )
            )
        return _finish(FileClassification("code", "code", "regenerable", 0.35, 0, 1, deliverable_role="raw_simulation"))

    # 11. Source code & scripts
    if low_ext in CODE_EXTS:
        if is_human_verified:
            return _finish(FileClassification("code", "code", "human_verified", 0.94, 1, 0, deliverable_role="master_code"))
        if is_in_history_or_backup or is_copy_name:
            return _finish(FileClassification("code", "code", "superseded", 0.15, 0, 0, deliverable_role="version_history"))
        if is_ai_dump_path:
            return _finish(FileClassification("code", "code", "ai_draft", 0.28, 0, 1, deliverable_role="ai_process_junk"))
        if _is_master_code_or_model(norm, padded, low_name, low_ext, project_id):
            return _finish(FileClassification("code", "code", "canonical", 0.84, 1, 0, deliverable_role="master_code"))
        return _finish(FileClassification("code", "code", "regenerable", 0.35, 0, 1, deliverable_role="raw_simulation"))

    # 12. Configs & project manifests (.json / .yaml / .toml / .ini / .xml / .cfg)
    if low_ext in CONFIG_EXTS or low_name in PROJECT_MANIFEST_BASENAMES:
        if low_name in PROJECT_MANIFEST_BASENAMES and norm.count("/") <= 1:
            return _finish(FileClassification("config", "code", "canonical", 0.78, 1, 0, deliverable_role="master_code"))
        if any(k in padded for k in ("/sem/", "/microscopy/")):
            return _finish(FileClassification("config", "code", "reference", 0.35, 0, 0, deliverable_role="raw_experimental"))
        return _finish(FileClassification("config", "code", "regenerable", 0.25, 0, 1, deliverable_role="raw_simulation"))

    # 13. Prose documents (.pdf / .docx / .doc / .md / .tex / .bib / .rtf / .txt)
    if low_ext in PROSE_DOC_EXTS or low_ext == ".txt":
        if low_ext in (".docx", ".doc", ".pdf") and _RE_SITE_REPORT.match(low_name):
            return _finish(FileClassification("sim_output", "doc", "reference", 0.60, 0, 0, deliverable_role="raw_experimental"))

        if is_submitted_final:
            return _finish(FileClassification("manuscript", "doc", "human_verified", 1.00, 1, 0, deliverable_role="submitted_final"))
        if is_human_verified:
            is_guide = low_name.startswith("readme") or low_name in ("agents.md", "architecture.md")
            arch = "verified_note" if (low_ext == ".md" and (is_guide or "report" not in low_name)) else "manuscript"
            role = "workspace_guide" if is_guide else "core_deliverable"
            return _finish(FileClassification(arch, "doc", "human_verified", 0.98, 1, 0, deliverable_role=role))

        if low_ext == ".pdf" and any(
            k in padded
            for k in (
                "/figures/",
                "/final_figures/",
                "/vector/",
                "/plots",
            )
        ):
            if _is_curated_publication_figure(norm, padded, low_name, low_ext):
                return _finish(FileClassification("plot_figure", "media", "canonical", 0.88, 1, 0, deliverable_role="curated_figure"))
            if is_scientific_plot_or_figure_asset(norm, padded, low_name, low_ext) and _is_superseded_plot_figure_version(norm, padded, low_name):
                return _finish(FileClassification("plot_figure", "media", "superseded", 0.25, 0, 0, deliverable_role="version_history"))
            return _finish(FileClassification("plot_figure", "media", "regenerable", 0.30, 0, 1, deliverable_role="raw_simulation"))

        if is_in_history_or_backup or is_copy_name:
            return _finish(FileClassification("manuscript", "doc", "superseded", 0.20, 0, 0, deliverable_role="version_history"))

        if is_ai_dump_path:
            is_useful_ai = low_ext == ".md" and any(
                k in low_name for k in ("synthesis", "review", "matrix", "blueprint", "plan", "outline", "summary", "核查", "审查")
            ) and not any(bad in padded for bad in ("/docx_render_check/", "/qa_audit", "/final_lo_render", "/.codex"))
            role = "ai_useful_draft" if is_useful_ai else "ai_process_junk"
            return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.45 if is_useful_ai else 0.18, 0, 0, deliverable_role=role))

        if is_academic_admin_or_schedule_artifact(norm, padded, low_name, low_ext, content_hint=content_hint):
            return _finish(FileClassification("reference_doc", "doc", "reference", 0.68, 0, 0, deliverable_role="reference_literature"))

        is_ext_literature = (
            project_id == "reference-literature-library"
            or any(
                k in padded
                for k in (
                    "/articles/",
                    "/参考/",
                    "/文献/",
                    "/references/",
                    "/literature/",
                    "/zotero_readonly/",
                )
            )
            or (
                low_ext == ".pdf"
                and re.match(r"^(?:[a-z]+\d{4}|s\d{5}-\d{3}|1-s2\.0-|978-\d|pii)", low_name) is not None
            )
        )
        if is_ext_literature:
            in_lib = 1 if project_id == "reference-literature-library" else 0
            return _finish(
                FileClassification(
                    "reference_doc",
                    "doc",
                    "reference",
                    0.82 if in_lib else 0.65,
                    in_lib,
                    0,
                    deliverable_role="reference_literature",
                )
            )

        if low_ext in (".docx", ".doc", ".pdf"):
            if any(k in low_name for k in ("thesis", "manuscript", "chapter", "chap ", "report", "proposal", "paper", "design", "spec", "rfc", "报告", "讲稿", "文档")):
                return _finish(FileClassification("manuscript", "doc", "canonical", 0.88, 1, 0, deliverable_role="core_deliverable"))
            return _finish(FileClassification("reference_doc", "doc", "reference", 0.65, 0, 0, deliverable_role="reference_literature"))

        if low_ext == ".md":
            if low_name == "skill.md":
                return _finish(FileClassification("reference_doc", "doc", "regenerable", 0.15, 0, 1, deliverable_role="vendored_env"))
            if "markdown" in low_name or low_name.startswith(("plan_", "audit_", "tmp_", "draft_")) or "study_card" in low_name:
                is_useful = "study_card" in low_name or low_name.startswith("plan_")
                return _finish(
                    FileClassification(
                        "ai_dump", "doc", "ai_draft", 0.45 if is_useful else 0.20, 0, 0,
                        deliverable_role="ai_useful_draft" if is_useful else "ai_process_junk",
                    )
                )
            if low_name.startswith("readme") or low_name in ("agents.md", "architecture.md", "design.md"):
                if size_bytes >= 64:
                    return _finish(FileClassification("verified_note", "doc", "canonical", 0.86, 1, 0, deliverable_role="workspace_guide"))
                return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.20, 0, 0, deliverable_role="ai_process_junk"))
            if any(k in low_name for k in ("定稿", "总结", "指引", "审阅", "路线", "handover_report", "compute_result_summary", "compute_runbook", "spec", "rfc")):
                return _finish(FileClassification("verified_note", "doc", "canonical", 0.86, 1, 0, deliverable_role="core_deliverable"))
            if "/outputs/" in padded and ("report" in low_name or "summary" in low_name):
                return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.48, 0, 0, deliverable_role="ai_useful_draft"))
            if any(k in low_name for k in ("report", "报告", "guide", "手册")) and size_bytes >= 1000:
                return _finish(FileClassification("verified_note", "doc", "canonical", 0.85, 1, 0, deliverable_role="core_deliverable"))
            return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.42, 0, 0, deliverable_role="ai_useful_draft"))

        if low_ext == ".txt":
            if low_name.startswith("readme") and size_bytes >= 64:
                return _finish(FileClassification("verified_note", "doc", "canonical", 0.78, 1, 0, deliverable_role="workspace_guide"))
            if any(k in padded for k in ("/gixrd/", "/xrd/", "/数据/", "/sem/", "/tem/")):
                return _finish(FileClassification("sim_output", "data", "reference", 0.60, 0, 0, deliverable_role="raw_experimental"))
            return _finish(FileClassification("ai_dump", "doc", "ai_draft", 0.30, 0, 0, deliverable_role="ai_process_junk"))

        return _finish(FileClassification("reference_doc", "doc", "reference", 0.65, 0, 0, deliverable_role="reference_literature"))

    # 14. Emails, Bibliography, & Instrument Project Files
    if low_ext in (".eml", ".msg", ".bib", ".ris", ".enw"):
        return _finish(FileClassification("reference_doc", "doc", "reference", 0.68, 0, 0, deliverable_role="reference_literature"))
    if low_ext in (
        ".mdi", ".plf", ".pid", ".pks", ".dif", ".cpr", ".crc", ".arff", ".gem",
        ".x_y", ".cry", ".aps", ".pic", ".dic", ".ind", ".ord", ".ucp", ".sum",
    ) or any(k in padded for k in ("/xrd/", "/gixrd/", "/sem/", "/fib, tem/", "/microscopy/")):
        return _finish(FileClassification("sim_output", "data", "reference", 0.55, 0, 0, deliverable_role="raw_experimental"))
    return _finish(FileClassification("other", "data", "regenerable", 0.20, 0, 1, deliverable_role="raw_simulation"))
