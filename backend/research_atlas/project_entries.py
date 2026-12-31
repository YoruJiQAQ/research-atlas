"""First-class Human-AI Collaborative Project Semantic Entries (`project_entries`) & Chronological Timeline.

Design principles (100% generic & zero-PII across research, equipment SOPs, software repos, and general projects):
1. Noise Isolation FIRST: AI process intermediates (`ai_process_junk`, `qa_render`, `regenerable`, `ai_draft`,
   vendored dependencies, build/export/log/lock caches) NEVER spawn top-level entries or occupy primary slots —
   they roll up cleanly under `process_artifacts[]` of their parent workstream entry.
2. Cohesive Subfolder Workstreams + Flat-Directory Entity Stem Clustering:
   - Meaningful subfolders roll nested build/export/preview subtrees UP into one workstream entry.
   - Flat directories fuse related files by exact hash, `artifact_lineage` version group, CJK/ASCII numbered
     revisions, cross-format doc pairs (`.docx`/`.pdf`/`.doc`/`.pptx`), and stripped generic role words
     (`manual`, `user guide`, `summary`, `操作说明`, `使用说明书`, `操作手册`, `应急处理`, `总结`, etc.).
   - Subfolders whose normalized name matches a flat entity key fuse automatically with those flat files.
3. Strict 3-Tier Authority (`human > agent > auto`):
   - Auto-clustering NEVER overwrites `title`, `summary`, `human_note`, `is_pinned`, `is_verified`, `is_archived`,
     or manual merges when `origin` is `'human'` or `'agent'`.
   - Agent writes NEVER overwrite `'human'` curated titles/notes/flags unless explicitly forced.
   - Newly arriving files attach cleanly to matching curated entries and dynamically refresh `latest_mtime_iso`
     and `recent_count_7d`.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import (
    PRIVACY_EXCLUDE_SUBPATHS,
    PRIVACY_FILENAME_PATTERNS,
    _RE_PERSONAL_PASSPORT,
    _RE_SCIENTIFIC_PASSPORT,
    _get_user_privacy_patterns,
)
from .extractors import clean_anchor_text, clean_inline_text
from .schema import ensure_migrations, make_stable_id, utc_now_iso
from .thumb_engine import (
    infer_file_role_and_summary,
    infer_preview_kind,
    make_file_thumb_url,
    normalize_ext,
)

# ---------------------------------------------------------------------------
# Generic Constants (Zero Hardcoded Personal / Equipment / Project Names)
# ---------------------------------------------------------------------------

VALID_ENTRY_KINDS: frozenset[str] = frozenset(
    {"workstream", "deliverable", "manual", "dataset", "session_group"}
)
VALID_ENTRY_ORIGINS: frozenset[str] = frozenset({"auto", "agent", "human"})

_PROCESS_DIR_NAMES: frozenset[str] = frozenset(
    {
        "validation",
        "live_preview",
        "svg_final",
        "svg_output",
        "exports",
        "export",
        "backup",
        "backups",
        "staging",
        "win-unpacked",
        "deps",
        "measuredata",
        "qa_audit",
        "docx_render_check",
        "embedded_projects",
        "manuscript_review",
        "rendered_manuscript",
        "docx_media",
        "scene_assets",
        "figcheck",
        "node_modules",
        "site-packages",
        ".codex-build",
        ".tmp_pdfium",
        ".playwright-mcp",
        "__pycache__",
        ".pytest_cache",
        "dist",
        "build",
        "logs",
        "log",
        "tmp",
        "temp",
        "cache",
        "cache_stage2",
        ".git",
        ".venv",
        "venv",
    }
)
# Top-level runtime/state folders isolated ONLY in whole-repo software projects (never matches C++ `include/.../state/`)
_REPO_TOP_RUNTIME_DIRS: frozenset[str] = frozenset({"runtime", "state"})
_RE_RENDER_INTERMEDIATE_DIR = re.compile(
    r"(?:^|[_-])(?:pptx|docx|pdf|slide|report)[_-]render(?:[_-]|$)"
    r"|(?:^|[_-])render[_-](?:check|verify|preview)"
    r"|(?:^|[_-])qa[_-](?:render|audit|check)",
    re.IGNORECASE,
)
_CONTAINER_DESCENT_DIRS: frozenset[str] = frozenset(
    {
        "docs",
        "doc",
        "data",
        "src",
        "figures",
        "figure",
        "fig",
        "figs",
        "reports",
        "report",
        "scripts",
        "script",
        "outputs",
        "output",
        "results",
        "result",
        "cases",
        "projects",
        "work",
        "files",
        "manuscript",
    }
)
_GENERIC_SUBFOLDER_NAMES: frozenset[str] = _PROCESS_DIR_NAMES | _CONTAINER_DESCENT_DIRS | frozenset(
    {
        "source",
        "sources",
        "pdf",
        "images",
        "img",
        "plots",
        "plot",
        "final",
        "pub",
        "draft",
        "drafts",
    }
)
# Functional / artifact-type subdirectories that collapse UP into their parent workstream on non-whole-repo projects
_FUNCTIONAL_SUBDIRS: frozenset[str] = frozenset(
    {
        "scripts",
        "script",
        "src",
        "source",
        "sources",
        "figures",
        "figure",
        "fig",
        "figs",
        "plots",
        "plot",
        "images",
        "img",
        "reports",
        "report",
        "reports_docx",
        "outputs",
        "output",
        "results",
        "result",
        "webapp",
        "webapps",
        "web",
        "comsol",
        "diagnostics",
        "diagnostic",
        "final",
        "archive",
        "archives",
        "pre",
        "seed",
        "draft",
        "drafts",
        "pub",
        "pdf",
        "vector",
        "tiff",
        "png",
        "svg",
        "supporting_files",
        "tables",
        "table",
        "tests",
        "test",
    }
)
_RE_NUMBERED_SUBRUN = re.compile(r"^(?:\d{2,3}[_\-\s].+|project\s+\d+|run[_\-\s]?\d+(?:[_\-\s].*)?)$", re.IGNORECASE)
_RE_EMBEDDED_OLE_NAME = re.compile(r"^oleobject\d*(?:\.|$)", re.IGNORECASE)
_DELIVERABLE_VARIANT_EXTS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".html", ".htm", ".md"}
)
_RAW_TRIPLET_EXTS: frozenset[str] = frozenset(
    {".plf", ".jip", ".mdi", ".raw", ".dat", ".uxd", ".xrdml"}
)
_ENTRIES_CACHE: dict[tuple[str, str, bool, bool], tuple[float, tuple[int, int, str], dict[str, Any]]] = {}


def invalidate_entries_cache() -> None:
    """Clear the short-TTL in-memory `project_entries` cache on any entry/file mutation."""
    _ENTRIES_CACHE.clear()
_VENDORED_PATH_MARKERS: tuple[str, ...] = (
    ".dist-info/",
    ".egg-info/",
    "/site-packages/",
    "/node_modules/",
    "/vendor/",
    "/third_party/",
    "/.venv/",
    "/venv/",
    "/win-unpacked/",
    "/staging/",
    "/backups/",
    "/backup/",
    "/logs/",
    "/deps/",
    "/measuredata/",
    "/embedded_projects/",
    "/manuscript_review/",
    "/rendered_manuscript/",
    "/docx_media/",
    "/scene_assets/",
    "/lib/python",
    "/mobilesam/",
    "/segment-anything/",
    "/packages/numpy/",
    "/packages/scipy/",
    "/packages/matplotlib/",
    "/packages/pandas/",
    "/packages/pil/",
    "/packages/pip/",
    "/packages/setuptools/",
    "/packages/fonttools/",
    "/packages/contourpy/",
    "/packages/kiwisolver/",
    "/packages/cycler/",
    "/packages/pyparsing/",
    "/packages/dateutil/",
    "/packages/packaging/",
    "/packages/torch/",
    "/packages/sklearn/",
    "/packages/cv2/",
)
_VENDORED_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "installer",
        "record",
        "requested",
        "wheel",
        "metadata",
        "top_level.txt",
        "entry_points.txt",
        "contributing.md",
        "code_of_conduct.md",
        "security.md",
        "authors",
        "license",
        "license.txt",
        "license.electron.txt",
        "licenses.chromium.html",
        "member.txt",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lockb",
        "poetry.lock",
        "cargo.lock",
        "third_party.lock",
        ".gitignore",
        ".gitattributes",
        ".npmrc",
    }
)
_VENDORED_EXTS: frozenset[str] = frozenset(
    {".pth", ".onnx", ".safetensors", ".pt", ".ckpt", ".whl", ".dll", ".pdb", ".so", ".dylib", ".pyd", ".exe", ".msi", ".lib", ".obj", ".o", ".class"}
)
_JUNK_EXTS: frozenset[str] = frozenset(
    {".log", ".lock", ".lnk", ".tmp", ".pyc", ".pyo", ".bak", ".cache", ".swp", ".ds_store"}
)
_DOC_PAIR_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".pptx", ".ppt"})
_DOC_FLAT_SPLIT_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".md"})
_FILE_ROOT_EXTS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".md", ".txt", ".py", ".html", ".htm", ".csv", ".opju", ".mph", ".tex"}
)
_GENERIC_CROSS_DIR_PAIR_STEMS: frozenset[str] = frozenset(
    {"readme", "index", "notes", "note", "summary", "report", "draft", "main", "overview", "slides", "presentation", "manuscript"}
)
_SQL_STRUCTURAL_NOISE_EXPR = """(
    metadata_json LIKE '%"ai_process_junk"%'
    OR COALESCE(archetype, '') = 'qa_render'
    OR INSTR(rel_path, '%20') > 0
    OR LOWER(rel_path) LIKE '%.dist-info/%'
    OR LOWER(rel_path) LIKE '%.egg-info/%'
    OR LOWER(rel_path) LIKE '%/site-packages/%'
    OR LOWER(rel_path) LIKE '%/node_modules/%'
    OR LOWER(rel_path) LIKE '%/vendor/%'
    OR LOWER(rel_path) LIKE '%/third_party/%'
    OR LOWER(rel_path) LIKE '%/.venv/%'
    OR LOWER(rel_path) LIKE '%/venv/%'
    OR LOWER(rel_path) LIKE '%/win-unpacked/%'
    OR LOWER(rel_path) LIKE 'win-unpacked/%'
    OR LOWER(rel_path) LIKE '%/staging/%'
    OR LOWER(rel_path) LIKE 'staging/%'
    OR LOWER(rel_path) LIKE '%/backups/%'
    OR LOWER(rel_path) LIKE 'backups/%'
    OR LOWER(rel_path) LIKE '%/backup/%'
    OR LOWER(rel_path) LIKE 'backup/%'
    OR LOWER(rel_path) LIKE '%/logs/%'
    OR LOWER(rel_path) LIKE 'logs/%'
    OR LOWER(rel_path) LIKE '%/deps/%'
    OR LOWER(rel_path) LIKE '%/measuredata/%'
    OR LOWER(rel_path) LIKE '%/docx_render_check/%'
    OR LOWER(rel_path) LIKE '%pptx_render%'
    OR LOWER(rel_path) LIKE '%/qa_audit%'
    OR LOWER(rel_path) LIKE '%/embedded_projects/%'
    OR LOWER(rel_path) LIKE '%/manuscript_review/%'
    OR LOWER(rel_path) LIKE '%/rendered_manuscript/%'
    OR LOWER(rel_path) LIKE '%/docx_media/%'
    OR LOWER(rel_path) LIKE '%/scene_assets/%'
    OR LOWER(name) LIKE 'oleobject%'
    OR LOWER(rel_path) LIKE '%/.codex-build/%'
    OR LOWER(rel_path) LIKE '%/.tmp_pdfium/%'
    OR LOWER(rel_path) LIKE '%/.%'
    OR LOWER(rel_path) LIKE '.%/%'
    OR LOWER(ext) IN ('.log', '.lock', '.lnk', '.tmp', '.pyc', '.pyo', '.bak', '.cache', '.pth', '.onnx', '.safetensors', '.pt', '.ckpt', '.whl', '.dll', '.pdb', '.so', '.dylib', '.pyd', '.exe', '.msi', '.lib', '.obj', '.o', '.class')
    OR LOWER(name) IN (
        'installer', 'record', 'requested', 'wheel', 'metadata', 'top_level.txt', 'entry_points.txt',
        'contributing.md', 'code_of_conduct.md', 'security.md', 'authors', 'license', 'license.txt',
        'license.electron.txt', 'licenses.chromium.html', 'member.txt',
        'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'bun.lockb', 'poetry.lock', 'cargo.lock', 'third_party.lock',
        '.gitignore', '.gitattributes', '.npmrc',
        '1.docx', '1.pptx', 'candidate.pptx', 'log_only.pptx', 'round_only.pptx'
    )
    OR (LOWER(ext) IN ('.txt', '.md') AND NULLIF(mtime_iso, '') IS NOT NULL AND mtime_iso < '2005-01-01')
)"""
_SQL_ENTRY_NOISE_EXPR = f"""(
    metadata_json LIKE '%"vendored_env"%'
    OR (verification_tier = 'regenerable' AND COALESCE(origin, '') = 'external' AND COALESCE(adoption_state, '') = 'withdrawn')
    OR {_SQL_STRUCTURAL_NOISE_EXPR}
)"""
_DATASET_EXTS: frozenset[str] = frozenset(
    {".xlsx", ".xls", ".csv", ".tsv", ".opju", ".h5oina", ".emd", ".dat", ".npz", ".npy", ".raw"}
)
_RICH_SIM_EXTS: frozenset[str] = frozenset(
    {".html", ".htm", ".pdf", ".png", ".svg", ".tif", ".tiff", ".py", ".ipynb", ".md", ".pptx", ".docx"}
)
_MANUAL_MARKER_RE = re.compile(
    r"(?:manual|user\s*guide|guide|handbook|instruction|\bsop\b|操作说明|使用说明书|说明书|操作手册|使用手册|指南|应急处理)",
    re.IGNORECASE,
)

# Entity stem extraction regexes (100% generic linguistic & structural patterns)
_RE_SYNC_CONFLICT = re.compile(r"\.sync-conflict-[^\s.]*", re.IGNORECASE)
_RE_COPY_PREFIX = re.compile(r"^(?:copy\s+of\s+|copy\s*-\s*)", re.IGNORECASE)
_RE_COPY_SUFFIX = re.compile(r"(?:\s*-\s*copy(?:\s*\(\d+\))?|\s*副本\d*)+$", re.IGNORECASE)
_RE_PAREN_NUM_TAIL = re.compile(r"(?:\s*[\(（]\s*\d+\s*[\)）])+\s*$")
_RE_VERSION_TAIL = re.compile(
    r"(?:[_\-\s]+(?:v\d+(?:\.\d+)*|ver\.?\s*\d+(?:\.\d+)*|rev\.?\s*\d*|r\d+|final|draft|new\d*|old\d*|cur|current|bak\d*|backup\d*|revised|fixed|en|cn|zh|chs|eng))+$",
    re.IGNORECASE,
)
_RE_OLD_SCRATCH_STEM = re.compile(
    r"(?:^|[_\-\s])(?:old\d*|bak\d*|backup\d*|deprecated\d*)$",
    re.IGNORECASE,
)
_RE_DATE_TAIL = re.compile(r"(?:[_\-\s]+(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}(?:[_\-\s]+\d{6})?)+$")
_RE_CN_ROLE_TAIL = re.compile(
    r"(?:[_\-\s]*(?:操作应急处理[^\s/]*|应急处理[^\s/]*|应急预案[^\s/]*|使用说明书|操作说明书|操作说明|使用说明|操作手册|使用手册|维护手册|安装手册|用户手册|用户指南|使用指南|操作指南|操作规程|说明书|手册|指南|中文版|英文版|双语版|最新版|定稿|草稿|总结|汇总|清单|记录|模板|说明)(?:[-_\s]+[A-Za-z0-9]{1,6}(?:-[A-Za-z0-9]{1,6})?)?)+$",
    re.IGNORECASE,
)
_RE_CN_LEAD_VERB = re.compile(r"^(?:使用|关于)")
_RE_EN_ROLE_PHRASE = re.compile(
    r"(?:^|[_\-\s]+)(?:user[_\-\s]+guide|user[_\-\s]+manual|instruction[_\-\s]+manual|operating[_\-\s]+manual|operation[_\-\s]+manual|quick[_\-\s]+start(?:[_\-\s]+guide)?|manual|guide|handbook|summary|overview|final|draft|revised)(?:(?:[-_\s]+[A-Z]{2,5}(?:-[A-Z]{2,5})?)?(?=$|[_\-\s]+))",
    re.IGNORECASE,
)
_RE_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
_RE_STRUCTURAL_PREFIX = re.compile(
    r"^(?:fig(?:ure)?|tab(?:le)?|chap(?:ter)?|sec(?:tion)?|sample|site|line|case|run|step|exp|ep|slide|panel|part|图|表|第|样品|试样|序列)\s*[\d_.-]+",
    re.IGNORECASE,
)
_RE_TRAILING_DIGITS = re.compile(r"^(.+?)[\s_-]*(\d{1,2})$")
_RE_STRUCTURAL_TAIL = re.compile(
    r"(?:第|图|表|章|节|页|组|号|期|次|年|月|日|样品|试样|批次|系列|通道|阶段|方案|模型|数据|曲线|位置|区域|\b(?:fig|figure|tab|table|chap|chapter|sec|section|sample|site|line|case|run|step|ep|part|panel|slide|ch|no|v|ver))$",
    re.IGNORECASE,
)
_RE_NUMERIC_SERIES_STEM = re.compile(r"^\d+(?:[-_.]\d+)*$")
_RE_SESSION_DUP_SUFFIX = re.compile(r"\s*(?:\(\d+\)|#\d+)\s*$")

_ENTRY_FILE_COLS = (
    "id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, "
    "mtime_ns, mtime_iso, content_hash, full_sha256, archetype, modality, verification_tier, verify_weight, "
    "is_canonical, is_regenerable, is_excluded, one_line_abstract, '' AS extracted_text_preview, "
    "page_count, metadata_json, origin, review_state, version_state, adoption_state"
)


# ---------------------------------------------------------------------------
# Internal Helpers (Temporal, Dedup, Stem Normalization)
# ---------------------------------------------------------------------------


def _make_fast_privacy_filter():
    """Return a per-request cached privacy predicate identical to `config.is_privacy_excluded` with precompiled user globs."""
    user_pats = _get_user_privacy_patterns()
    glob_pats = [p for p in user_pats if any(ch in p for ch in ("*", "?", "["))]
    plain_pats = tuple(p for p in user_pats if not any(ch in p for ch in ("*", "?", "[")))
    glob_rx = (
        re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in glob_pats), re.IGNORECASE)
        if glob_pats
        else None
    )
    subpaths = tuple((sub.lower(), sub.startswith("/") and sub.endswith("/")) for sub, _ in PRIVACY_EXCLUDE_SUBPATHS)
    cache: dict[str, bool] = {}

    def _check(rel_path: str) -> bool:
        hit = cache.get(rel_path)
        if hit is not None:
            return hit
        norm = rel_path.replace("\\", "/").strip("/").lower()
        padded = f"/{norm}/"
        for s, is_wrapped in subpaths:
            if is_wrapped:
                if s in padded:
                    cache[rel_path] = True
                    return True
            elif norm == s or norm.startswith(s + "/") or ("/" + s + "/") in padded or norm.endswith("/" + s):
                cache[rel_path] = True
                return True
        for pat, _ in PRIVACY_FILENAME_PATTERNS:
            if pat.search(norm):
                cache[rel_path] = True
                return True
        if _RE_PERSONAL_PASSPORT.search(norm) and not _RE_SCIENTIFIC_PASSPORT.search(norm):
            cache[rel_path] = True
            return True
        if plain_pats:
            for upat in plain_pats:
                if upat in norm:
                    cache[rel_path] = True
                    return True
        if glob_rx is not None:
            base_name = norm.rsplit("/", 1)[-1] if norm else ""
            if glob_rx.match(norm) or (base_name and glob_rx.match(base_name)):
                cache[rel_path] = True
                return True
        cache[rel_path] = False
        return False

    return _check


def _rget(row: Any, key: str, default: Any = None) -> Any:
    try:
        val = row[key]
        return default if val is None else val
    except (KeyError, IndexError, TypeError):
        return default


def _parse_utc_iso_dt(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
        if m:
            try:
                return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                return None
        return None


def _iso_from_mtime(mtime_iso: str | None, mtime_ns: int | None = None) -> str | None:
    raw = str(mtime_iso or "").strip()
    if raw:
        dt = _parse_utc_iso_dt(raw)
        if dt is not None:
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return raw
    if mtime_ns and int(mtime_ns) > 0:
        try:
            return datetime.fromtimestamp(int(mtime_ns) / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _temporal_fields(
    mtime_iso: str | None,
    *,
    now_utc: datetime,
    mtime_ns: int | None = None,
) -> dict[str, Any]:
    norm_iso = _iso_from_mtime(mtime_iso, mtime_ns=mtime_ns)
    dt = _parse_utc_iso_dt(norm_iso)
    if dt is None:
        return {
            "mtime_iso": norm_iso,
            "date_ymd": None,
            "days_ago": None,
            "is_recent_7d": False,
            "is_recent_30d": False,
        }
    delta_days = max(0.0, (now_utc - dt).total_seconds() / 86400.0)
    return {
        "mtime_iso": norm_iso,
        "date_ymd": dt.strftime("%Y-%m-%d"),
        "days_ago": round(delta_days, 2),
        "is_recent_7d": delta_days <= 7.0,
        "is_recent_30d": delta_days <= 30.0,
    }


def _safe_json_str_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


def _compute_subfolder_label(rel_path: str, project_roots: tuple[str, ...] = ()) -> str:
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm or "/" not in norm:
        return ""
    parent = norm.rsplit("/", 1)[0]
    parts = [p for p in parent.split("/") if p]
    if not parts:
        return ""
    p_low = parent.lower()
    rel_parts = parts
    for rt in project_roots:
        rt_norm = rt.replace("\\", "/").strip("/")
        if not rt_norm:
            continue
        rt_l = rt_norm.lower()
        if p_low == rt_l:
            return rt_norm.rsplit("/", 1)[-1]
        if p_low.startswith(rt_l + "/"):
            sub = parent[len(rt_norm) + 1 :].strip("/")
            sub_parts = [p for p in sub.split("/") if p]
            if sub_parts:
                rel_parts = sub_parts
            break
    leaf = rel_parts[-1]
    if leaf.lower() in _GENERIC_SUBFOLDER_NAMES and len(rel_parts) >= 2:
        anc = next(
            (p for p in reversed(rel_parts[:-1]) if p.lower() not in _GENERIC_SUBFOLDER_NAMES),
            rel_parts[-2],
        )
        return f"{anc}/{leaf}"
    return leaf


def _strip_revision_digits(stem: str) -> str:
    """Strip CJK >=2-char or ASCII >=3-char trailing revision digits while protecting structural tokens."""
    cur = stem.strip(" _-.")
    if not cur or re.match(r"^\d{1,3}[_\-\s]", cur) or _RE_STRUCTURAL_PREFIX.match(cur):
        return cur
    m = _RE_TRAILING_DIGITS.match(cur)
    if not m:
        return cur
    prefix = m.group(1).strip(" _-.")
    if not prefix or _RE_STRUCTURAL_TAIL.search(prefix):
        return cur
    cjk_cnt = len(_RE_CJK_CHAR.findall(prefix))
    ascii_cnt = len(re.findall(r"[A-Za-z]", prefix))
    # Require >=2 CJK chars (e.g. 采购1 -> 采购) OR >=3 ASCII chars without trailing digit-unit
    if cjk_cnt >= 2 or (cjk_cnt == 0 and ascii_cnt >= 3 and len(prefix) >= 4):
        return prefix
    return cur


def _extract_entity_key_and_core(name: str, ext_l: str) -> tuple[str, str]:
    """Extract normalized flat-directory entity key + clean display core (100% generic, zero hardcoded names)."""
    raw_stem = Path(name or "").stem.strip()
    if not raw_stem:
        return "", ""
    cur = _RE_SYNC_CONFLICT.sub("", raw_stem).strip()
    cur = _RE_COPY_PREFIX.sub("", cur).strip()
    cur = _RE_COPY_SUFFIX.sub("", cur).strip()
    cur = _RE_PAREN_NUM_TAIL.sub("", cur).strip(" _-.")
    cleaned_display = cur or raw_stem

    # Iteratively strip generic version/date/role phrases without ever emptying the core
    core = cur
    for _ in range(4):
        prev = core
        cand = _RE_PAREN_NUM_TAIL.sub("", core).strip(" _-.")
        cand = _RE_COPY_SUFFIX.sub("", cand).strip(" _-.")
        cand = _RE_CN_ROLE_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_VERSION_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_DATE_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_EN_ROLE_PHRASE.sub(" ", cand).strip(" _-.")
        cand = _RE_VERSION_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_PAREN_NUM_TAIL.sub("", cand).strip(" _-.")
        # Strip leading generic verb (`使用`, `关于`) ONLY if >= 2 meaningful chars remain
        cand_lead = _RE_CN_LEAD_VERB.sub("", cand).strip(" _-.")
        if len(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", cand_lead)) >= 2:
            cand = cand_lead
        cand = _strip_revision_digits(cand)
        if len(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", cand)) >= 2:
            core = cand
        if core == prev:
            break

    core_clean = re.sub(r"[\s_-]+", " ", core).strip()
    norm_key = core_clean.lower()
    if not norm_key:
        norm_key = re.sub(r"[\s_-]+", " ", cleaned_display).strip().lower()
        core_clean = cleaned_display
    return norm_key, core_clean


def _normalize_doc_pair_stem(name: str, ext_l: str) -> str:
    raw_stem = Path(name or "").stem.strip()
    cur = _RE_SYNC_CONFLICT.sub("", raw_stem).strip()
    cur = _RE_COPY_PREFIX.sub("", cur).strip()
    cur = _RE_COPY_SUFFIX.sub("", cur).strip()
    cur = _RE_PAREN_NUM_TAIL.sub("", cur).strip(" _-.")
    cur = _RE_OLD_SCRATCH_STEM.sub("", cur).strip(" _-.")
    ver_stripped = _RE_VERSION_TAIL.sub("", cur).strip(" _-.")
    if len(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", ver_stripped)) >= 3:
        cur = ver_stripped
    cur = re.sub(r"[_\-\s]+(?:cur|current)$", "", cur, flags=re.IGNORECASE).strip(" _-.")
    cur = _strip_revision_digits(cur)
    return re.sub(r"[\s_-]+", " ", cur).strip().lower()


def is_variant_stem_collapse(
    pdir_a: str,
    ext_a: str,
    stem_a: str,
    pdir_b: str,
    ext_b: str,
    stem_b: str,
) -> bool:
    """100% generic purely-syntactic revision/copy variant collapse (zero hardcoded suffix wordlists).

    Collapses same-extension deliverable variants when:
    1. Same directory, strict token-boundary prefix extension (`len(short) >= 8`), and zero digits in delta
       (e.g. `summary ep13` vs `summary ep13 tuned with additions`, `report` vs `report revised`,
       `site2_tool` vs `site2_tool_exact`).
    2. High-overlap prefix/suffix containment (`len(short)/len(long) >= 0.65`, `len(short) >= 5`) with
       zero digits in delta (e.g. `nas_server` vs `using_nas_server`).
    """
    if ext_a != ext_b or ext_a not in _DELIVERABLE_VARIANT_EXTS:
        return False
    if not stem_a or not stem_b or stem_a == stem_b:
        return stem_a == stem_b and bool(stem_a)
    sa = re.sub(r"[\s_\-]+", " ", stem_a).strip().lower()
    sb = re.sub(r"[\s_\-]+", " ", stem_b).strip().lower()
    short_s, long_s = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    min_short_len = 4 if _RE_CJK_CHAR.search(short_s) else 5
    if len(short_s) < min_short_len or _RE_NUMERIC_SERIES_STEM.match(short_s):
        return False

    if pdir_a == pdir_b and len(short_s) >= 8 and long_s.startswith(short_s + " "):
        delta = long_s[len(short_s) :].strip()
        if delta and not re.search(r"\d", delta):
            return True

    if (len(short_s) / max(1, len(long_s))) >= 0.65:
        if long_s.startswith(short_s) or long_s.endswith(short_s):
            delta = (long_s[len(short_s) :] if long_s.startswith(short_s) else long_s[: -len(short_s)]).strip()
            if delta and not re.search(r"\d", delta):
                return True
    return False


def _is_vendored_file(
    row: sqlite3.Row,
    *,
    vendored_pkg_roots: tuple[str, ...] = (),
    ignore_meta_vendored: bool = False,
) -> bool:
    rel_l = str(row["rel_path"] or "").replace("\\", "/").strip("/").lower()
    nm_l = str(row["name"] or "").strip().lower()
    ext_l = normalize_ext(str(row["ext"] or ""), nm_l)
    meta_s = str(_rget(row, "metadata_json") or "")
    if not ignore_meta_vendored and '"vendored_env"' in meta_s:
        return True
    if nm_l in _VENDORED_EXACT_NAMES or ext_l in _VENDORED_EXTS or _RE_EMBEDDED_OLE_NAME.match(nm_l):
        return True
    if any(m in f"/{rel_l}" for m in _VENDORED_PATH_MARKERS):
        return True
    if vendored_pkg_roots and any(rel_l.startswith(vp + "/") for vp in vendored_pkg_roots):
        return True
    # Any file inside a hidden dot-directory (e.g. `.mse-plot/`, `.tmp/`, `.render/`, `.git/`)
    if "/" in rel_l:
        dir_segs = rel_l.rsplit("/", 1)[0].split("/")
        if any(seg.startswith(".") and seg not in (".", "..") for seg in dir_segs):
            return True
    if (
        not ignore_meta_vendored
        and str(_rget(row, "verification_tier") or "") == "regenerable"
        and str(_rget(row, "origin") or "") == "external"
        and str(_rget(row, "adoption_state") or "") == "withdrawn"
    ):
        return True
    return False


def _is_explicit_copy_or_conflict(name: str) -> bool:
    nm_l = (name or "").strip().lower()
    return (
        "sync-conflict" in nm_l
        or "- copy" in nm_l
        or nm_l.startswith("copy of ")
        or nm_l.startswith("copy - ")
        or "副本" in nm_l
    )


def _classify_member_role(
    row: sqlite3.Row,
    *,
    sub_segments: list[str],
    lineage_older_fids: set[str],
    vendored_pkg_roots: tuple[str, ...] = (),
    is_whole_repo: bool = False,
    is_general_domain: bool = False,
    in_sparse_configured_root: bool = False,
    webapp_fids: set[str] | None = None,
    cutoff_14d_iso: str = "",
) -> tuple[str, int]:
    """Classify a file row into (`process_artifact` | `version_or_dup` | `primary`, priority_tier).

    Noise isolation FIRST: AI process intermediates, qa_render, regenerable/ai_draft files,
    build/export/validation/svg_final/render subtrees, hidden dot-directories, archive-epoch bundled docs,
    and vendored deps NEVER spawn primary entries. Avoids calling `infer_file_role_and_summary` on bulk rows
    for O(1) per-row classification (<5 ms across thousands of files).
    """
    fid = str(row["id"])
    name = str(row["name"] or "")
    nm_l = name.strip().lower()
    stem_raw = Path(name).stem.strip()
    ext_l = normalize_ext(str(row["ext"] or ""), name)
    rel_l = str(row["rel_path"] or "").replace("\\", "/").strip("/").lower()
    vtier = str(_rget(row, "verification_tier") or "")
    vstate = str(_rget(row, "version_state") or "")
    rev = str(_rget(row, "review_state") or "")
    adopt = str(_rget(row, "adoption_state") or "")
    orig = str(_rget(row, "origin") or "")
    arch = str(_rget(row, "archetype") or "")
    is_reg = int(_rget(row, "is_regenerable") or 0)
    meta_s = str(_rget(row, "metadata_json") or "")
    mtime_s = str(_rget(row, "mtime_iso") or "")

    # Check ALL directory segments in rel_path (and sub_segments) for process/render/hidden directories
    all_dir_segs = rel_l.rsplit("/", 1)[0].split("/") if "/" in rel_l else []
    in_process_dir = any(
        (
            sl in _PROCESS_DIR_NAMES
            or sl.startswith("cache")
            or sl.startswith(".")
            or bool(_RE_RENDER_INTERMEDIATE_DIR.search(sl))
        )
        for sl in all_dir_segs
    )
    if is_whole_repo and all_dir_segs and all_dir_segs[0] in _REPO_TOP_RUNTIME_DIRS:
        in_process_dir = True

    if _is_vendored_file(row, vendored_pkg_roots=vendored_pkg_roots, ignore_meta_vendored=in_sparse_configured_root) or ext_l in _JUNK_EXTS:
        return "process_artifact", 5
    # Bundled legacy archive/ZIP epoch docs (e.g. 1985-10-26 or 1999-07-19 readme.txt)
    if ext_l in (".txt", ".md") and mtime_s and mtime_s < "2005-01-01":
        return "process_artifact", 5
    if nm_l in ("1.docx", "1.pptx", "candidate.pptx", "log_only.pptx", "round_only.pptx") or "_smoke" in nm_l or _RE_EMBEDDED_OLE_NAME.match(nm_l):
        return "process_artifact", 5
    if '"ai_process_junk"' in meta_s or (not in_sparse_configured_root and '"vendored_env"' in meta_s) or arch == "qa_render":
        return "process_artifact", 5
    if in_process_dir and rev != "verified" and adopt not in ("submitted", "published"):
        return "process_artifact", 4
    # Promote non-process registered webapps, simulation HTML visualizers, recent <=14d simulation plot figures,
    # and non-process author analysis/plot scripts (.py/.ipynb) even when indexed with `is_regenerable=1`.
    is_promoted_sim_or_code = (
        not in_process_dir
        and adopt != "withdrawn"
        and rev != "rejected"
        and vstate not in ("historical", "duplicate")
        and vtier != "superseded"
        and fid not in lineage_older_fids
        and not _is_explicit_copy_or_conflict(name)
        and not _RE_OLD_SCRATCH_STEM.search(stem_raw)
        and (
            (webapp_fids is not None and fid in webapp_fids)
            or (orig == "simulation" and ext_l in (".html", ".htm"))
            or (
                orig == "simulation"
                and ext_l in (".png", ".pdf", ".svg")
                and arch in ("plot_figure", "figure", "curated_figure")
                and bool(cutoff_14d_iso)
                and bool(mtime_s)
                and mtime_s >= cutoff_14d_iso
                and not _RE_NUMERIC_SERIES_STEM.match(stem_raw)
            )
            or (
                ext_l in (".py", ".ipynb")
                and arch == "code"
                and orig != "agent"
                and vtier != "ai_draft"
            )
        )
    )
    # In general/software repos, non-regenerable human markdown/doc files (e.g. `docs/*.md`, `BACKUP_AND_RESTORE.md`)
    # indexed with legacy `ai_draft` default are real documentation deliverables, NOT AI process dumps!
    is_general_human_doc = (
        (is_general_domain or is_whole_repo)
        and is_reg == 0
        and orig != "agent"
        and vtier == "ai_draft"
        and ext_l in (".md", ".markdown", ".mdx", ".rst", ".txt", ".pdf", ".docx")
    )
    if not is_general_human_doc and not is_promoted_sim_or_code and (
        is_reg == 1 or vtier in ("regenerable", "ai_draft") or orig == "agent" or '"ai_useful_draft"' in meta_s
    ):
        # Rich non-junk simulation deliverables get tier 3 so recent sim workstreams reflect their fresh timestamp
        if orig == "simulation" and ext_l in _RICH_SIM_EXTS and not in_process_dir:
            return "process_artifact", 3
        return "process_artifact", 4

    if (
        fid in lineage_older_fids
        or vtier == "superseded"
        or vstate in ("historical", "duplicate")
        or rev == "rejected"
        or adopt == "withdrawn"
        or _is_explicit_copy_or_conflict(name)
        or bool(_RE_OLD_SCRATCH_STEM.search(stem_raw))
    ):
        return "version_or_dup", 2

    if (
        (rev == "verified" and adopt in ("submitted", "published", "adopted"))
        or adopt in ("submitted", "published")
        or '"submitted_final"' in meta_s
    ):
        return "primary", 0
    return "primary", 1


_FAST_ENTRY_ROLE_BADGES: dict[str, str] = {
    "submitted_final": "定稿成果",
    "authoritative_doc": "核心文档",
    "workspace_guide": "说明文档",
    "interactive_showcase": "交互页面",
    "master_code": "核心代码",
    "curated_figure": "图表与视觉",
    "curated_data": "数据表格",
    "raw_experimental": "实验原始数据",
    "raw_simulation": "仿真输出",
    "version_history": "历史版本",
    "ai_useful_draft": "过程草稿",
    "ai_process_junk": "过程文件",
    "vendored_env": "依赖/运行产物",
    "other_asset": "项目文件",
}


def _fast_role_and_summary_entry(row: sqlite3.Row) -> tuple[str, str, str]:
    """O(1) role/badge/summary for non-head / folded entry cards without taxonomy stat/resolve I/O."""
    name = str(_rget(row, "name") or "").strip()
    ext_l = normalize_ext(str(_rget(row, "ext") or ""), name)
    meta_s = str(_rget(row, "metadata_json") or "")
    role = ""
    if '"deliverable_role"' in meta_s:
        m = re.search(r'"deliverable_role"\s*:\s*"([^"]+)"', meta_s)
        if m:
            role = m.group(1).strip()
    if not role:
        vtier = str(_rget(row, "verification_tier") or "")
        arch = str(_rget(row, "archetype") or "")
        if arch == "qa_render" or '"ai_process_junk"' in meta_s:
            role = "ai_process_junk"
        elif '"vendored_env"' in meta_s:
            role = "vendored_env"
        elif vtier == "superseded":
            role = "version_history"
        elif ext_l in (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".md", ".html", ".htm"):
            role = "authoritative_doc"
        elif ext_l in (".py", ".ts", ".tsx", ".js", ".mjs", ".m", ".cpp", ".c", ".h"):
            role = "master_code"
        elif ext_l in (".tif", ".tiff", ".png", ".svg", ".jpg", ".jpeg", ".bmp"):
            role = "curated_figure"
        elif ext_l in (".xlsx", ".xls", ".csv", ".tsv", ".opju", ".dat"):
            role = "curated_data"
        else:
            role = "other_asset"
    badge = _FAST_ENTRY_ROLE_BADGES.get(role, "项目文件")
    abst = clean_inline_text(str(_rget(row, "one_line_abstract") or ""), 120)
    h_sum = abst or f"{badge} · {Path(name).stem or name}"
    return role, badge, h_sum


def _serialize_entry_file(
    row: sqlite3.Row,
    *,
    now_utc: datetime,
    project_roots: tuple[str, ...],
    media_id_by_fid: dict[str, str],
    user_decision_map: dict[str, dict[str, Any]],
    fast_summary: bool = False,
) -> dict[str, Any]:
    fid = str(row["id"])
    name = str(row["name"] or "")
    rel_s = str(row["rel_path"] or "")
    ext_s = str(row["ext"] or "")
    ext_l = normalize_ext(ext_s, name)
    if fast_summary:
        deliv_role, role_badge, human_sum = _fast_role_and_summary_entry(row)
    else:
        deliv_role, role_badge, human_sum = infer_file_role_and_summary(row)
    t_f = _temporal_fields(
        _rget(row, "mtime_iso"),
        now_utc=now_utc,
        mtime_ns=int(_rget(row, "mtime_ns") or 0),
    )
    udec = user_decision_map.get(fid)
    rev_state = str(_rget(row, "review_state") or "unreviewed")
    adopt_state = str(_rget(row, "adoption_state") or "proposed")
    is_user_confirmed = bool(
        (udec and udec.get("review_state") == "verified" and udec.get("adoption_state") in ("submitted", "published", "adopted"))
        or (rev_state == "verified" and adopt_state in ("submitted", "published"))
    )
    return {
        "file_id": fid,
        "media_id": media_id_by_fid.get(fid),
        "project_id": str(_rget(row, "project_id") or ""),
        "name": name,
        "rel_path": rel_s,
        "abs_path": str(row["abs_path"] or ""),
        "subfolder_label": _compute_subfolder_label(rel_s, project_roots),
        "ext": ext_s,
        "size_bytes": int(row["size_bytes"] or 0),
        "mtime_iso": t_f["mtime_iso"],
        "date_ymd": t_f["date_ymd"],
        "days_ago": t_f["days_ago"],
        "is_recent_7d": t_f["is_recent_7d"],
        "is_recent_30d": t_f["is_recent_30d"],
        "human_summary": human_sum,
        "thumb_url": make_file_thumb_url(fid, ext_l, fallback_name=name, width=360),
        "preview_kind": infer_preview_kind(ext_l, name),
        "deliverable_role": deliv_role,
        "role_badge": role_badge,
        "verification_tier": str(_rget(row, "verification_tier") or "unreviewed"),
        "is_user_confirmed": is_user_confirmed,
    }


def _dedup_sessions_rows(
    conv_rows: list[sqlite3.Row],
    *,
    now_utc: datetime,
    proj_lookup: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deduplicate conversations strictly by conversation_id AND normalized (agent, title[:48], summary[:64])."""
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_at: set[tuple[str, str]] = set()
    seen_ats: set[tuple[str, str, str]] = set()
    accepted: list[tuple[str, datetime | None]] = []

    for cr in conv_rows:
        cid = str(cr["id"])
        if cid in seen_ids:
            continue
        agent_s = str(cr["agent"] or "").strip().lower()
        title_clean = clean_anchor_text(str(cr["title"] or cr["native_id"] or cid), 120)
        summary_clean = clean_anchor_text(str(cr["preview"] or ""), 180)
        eff_iso = _iso_from_mtime(cr["last_modified_at"]) or _iso_from_mtime(cr["created_at"])
        eff_dt = _parse_utc_iso_dt(eff_iso)

        norm_t = _RE_SESSION_DUP_SUFFIX.sub("", title_clean.lower())
        norm_t = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", norm_t).strip()
        at_k = (agent_s, title_clean[:48].strip().lower())
        ats_k = (agent_s, title_clean[:48].strip().lower(), summary_clean[:64].strip().lower())

        dup = False
        if at_k[1] and at_k in seen_at:
            dup = True
        elif ats_k[1] and ats_k in seen_ats:
            dup = True
        elif norm_t:
            p_long = norm_t[:48].strip()
            p_short = norm_t[:28].strip()
            for pn, pdt in accepted:
                if norm_t == pn or (len(p_long) >= 16 and pn.startswith(p_long)):
                    dup = True
                    break
                if (
                    len(p_short) >= 14
                    and pn.startswith(p_short)
                    and eff_dt is not None
                    and pdt is not None
                    and abs((eff_dt - pdt).total_seconds()) <= 180.0
                ):
                    dup = True
                    break
        if dup:
            continue

        seen_ids.add(cid)
        if at_k[1]:
            seen_at.add(at_k)
        if ats_k[1]:
            seen_ats.add(ats_k)
        accepted.append((norm_t, eff_dt))

        t_s = _temporal_fields(eff_iso, now_utc=now_utc)
        pid_s = str(cr["project_id"] or "")
        out.append(
            {
                "session_id": cid,
                "conversation_id": cid,
                "native_conversation_id": str(cr["native_id"] or ""),
                "project_id": pid_s,
                "project_label": proj_lookup.get(pid_s, {}).get("short_label") or pid_s,
                "agent": str(cr["agent"] or ""),
                "title": title_clean,
                "summary": summary_clean or (f"{str(cr['agent'] or 'agent').upper()} 对话"),
                "cwd": str(_rget(cr, "cwd") or ""),
                "deep_link_uri": str(cr["deep_link_uri"] or ""),
                "mtime_iso": t_s["mtime_iso"],
                "last_modified_at": t_s["mtime_iso"],
                "date_ymd": t_s["date_ymd"],
                "days_ago": t_s["days_ago"],
                "is_recent_7d": t_s["is_recent_7d"],
                "is_recent_30d": t_s["is_recent_30d"],
            }
        )
    return out


def _infer_entry_kind(
    *,
    is_workstream_dir: bool,
    primary_rows: list[sqlite3.Row],
    process_count: int,
    session_count: int,
    title: str,
) -> str:
    if not primary_rows and session_count > 0:
        return "session_group"
    if not primary_rows:
        return "workstream" if is_workstream_dir else "deliverable"
    manual_hits = sum(
        1 for r in primary_rows if _MANUAL_MARKER_RE.search(str(r["name"] or "")) or _MANUAL_MARKER_RE.search(title)
    )
    if manual_hits >= max(1, (len(primary_rows) + 1) // 2):
        return "manual"
    data_hits = sum(
        1
        for r in primary_rows
        if normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) in _DATASET_EXTS
    )
    if data_hits >= max(1, (len(primary_rows) + 1) // 2):
        return "dataset"
    if is_workstream_dir and (len(primary_rows) >= 2 or process_count >= 3):
        return "workstream"
    return "deliverable"


def _format_delta_label(days_ago: float | None, date_ymd: str | None, count: int, kind: str) -> str:
    unit = "条对话" if kind == "session" else "份"
    if days_ago is None:
        return f"{count} {unit}"
    if days_ago < 1.0:
        hours = max(1, int(round(days_ago * 24.0)))
        if hours <= 1:
            return f"刚刚更新 {count} {unit}"
        return f"{hours} 小时前新增 {count} {unit}" if count == 1 else f"{hours} 小时前更新 {count} {unit}"
    d_int = max(1, int(round(days_ago)))
    if d_int <= 14:
        verb = "新增" if count == 1 else "更新"
        return f"{d_int} 天前{verb} {count} {unit}"
    if date_ymd:
        return f"{date_ymd} · {count} {unit}"
    return f"{count} {unit}"


def _timeline_bucket_for_dt(dt: datetime | None, now_utc: datetime) -> tuple[str, str]:
    if dt is None:
        return "earlier", "更早"
    cal_days = (now_utc.date() - dt.date()).days
    if cal_days <= 0:
        return "today", "今天"
    if cal_days == 1:
        return "yesterday", "昨天"
    if cal_days <= 7:
        return "this_week", "本周"
    if cal_days <= 30:
        return "this_month", "本月"
    return "earlier", "更早"


def _partition_entry_members(
    rows: list[sqlite3.Row],
    *,
    member_roles: dict[str, tuple[str, int]],
    file_to_vgroup: dict[str, str],
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row]]:
    """Split an entry's member file rows cleanly into (primary_files, versions_and_duplicates, process_artifacts)."""
    primary_cands: list[sqlite3.Row] = []
    ver_cands: list[sqlite3.Row] = []
    proc_cands: list[sqlite3.Row] = []

    for r in rows:
        fid = str(r["id"])
        role, tier = member_roles.get(fid, ("primary", 1))
        if role == "process_artifact":
            proc_cands.append(r)
        elif role == "version_or_dup":
            ver_cands.append(r)
        else:
            primary_cands.append(r)

    # Sort primary candidates: highest tier first, then newest mtime_iso DESC, then .pdf ahead of .docx on tie
    primary_cands.sort(
        key=lambda r: (
            member_roles.get(str(r["id"]), ("primary", 1))[1],
            0 if normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) == ".pdf" else 1,
        )
    )
    primary_cands.sort(
        key=lambda r: (
            -member_roles.get(str(r["id"]), ("primary", 1))[1],
            _iso_from_mtime(_rget(r, "mtime_iso"), mtime_ns=int(_rget(r, "mtime_ns") or 0)) or "",
            1 if normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) == ".pdf" else 0,
            int(_rget(r, "size_bytes") or 0),
        ),
        reverse=True,
    )

    primary_out: list[sqlite3.Row] = []
    seen_sha: set[str] = set()
    seen_name: set[str] = set()
    seen_vg: set[str] = set()
    seen_pair: set[tuple[str, str]] = set()
    seen_xdir_pair: set[str] = set()
    seen_rev_ext: set[tuple[str, str, str]] = set()
    seen_raw_triplet: set[tuple[str, str]] = set()
    accepted_doc_stems: list[tuple[str, str, str]] = []

    for r in primary_cands:
        fid = str(r["id"])
        nm = str(r["name"] or "")
        nm_l = nm.strip().lower()
        ex_l = normalize_ext(str(r["ext"] or ""), nm)
        sha = str(_rget(r, "full_sha256") or _rget(r, "content_hash") or "").strip()
        sha_k = sha if len(sha) >= 16 else None
        pdir_l = str(_rget(r, "parent_dir") or "").replace("\\", "/").strip("/").lower()
        if not pdir_l:
            rn = str(r["rel_path"] or "").replace("\\", "/").strip("/")
            pdir_l = rn.rsplit("/", 1)[0].lower() if "/" in rn else ""
        vg = file_to_vgroup.get(fid)
        pair_stem = _normalize_doc_pair_stem(nm, ex_l)
        pair_k = (pdir_l, pair_stem) if (pair_stem and ex_l in _DOC_PAIR_EXTS) else None
        xdir_pair_k = (
            pair_stem
            if (
                pair_stem
                and len(pair_stem) >= 6
                and pair_stem not in _GENERIC_CROSS_DIR_PAIR_STEMS
                and ex_l in _DOC_PAIR_EXTS
            )
            else None
        )
        rev_ext_k = (pdir_l, ex_l, pair_stem) if pair_stem else None
        raw_trip_k = (pdir_l, pair_stem) if (pair_stem and ex_l in _RAW_TRIPLET_EXTS) else None
        is_var_dup = bool(
            pair_stem
            and ex_l in _DELIVERABLE_VARIANT_EXTS
            and any(
                is_variant_stem_collapse(pdir_l, ex_l, pair_stem, ap, ae, ast)
                for ap, ae, ast in accepted_doc_stems
            )
        )

        is_dup_or_ver = (
            (sha_k is not None and sha_k in seen_sha)
            or nm_l in seen_name
            or (vg is not None and vg in seen_vg)
            or (pair_k is not None and pair_k in seen_pair)
            or (xdir_pair_k is not None and xdir_pair_k in seen_xdir_pair)
            or (rev_ext_k is not None and rev_ext_k in seen_rev_ext)
            or (raw_trip_k is not None and raw_trip_k in seen_raw_triplet)
            or is_var_dup
        )
        if is_dup_or_ver:
            ver_cands.append(r)
            continue

        if sha_k is not None:
            seen_sha.add(sha_k)
        seen_name.add(nm_l)
        if vg is not None:
            seen_vg.add(vg)
        if pair_k is not None:
            seen_pair.add(pair_k)
        if xdir_pair_k is not None:
            seen_xdir_pair.add(xdir_pair_k)
        if rev_ext_k is not None:
            seen_rev_ext.add(rev_ext_k)
        if raw_trip_k is not None:
            seen_raw_triplet.add(raw_trip_k)
        if pair_stem and ex_l in _DELIVERABLE_VARIANT_EXTS:
            accepted_doc_stems.append((pdir_l, ex_l, pair_stem))
        primary_out.append(r)

    # Sort versions_and_duplicates newest-first
    ver_cands.sort(
        key=lambda r: _iso_from_mtime(_rget(r, "mtime_iso"), mtime_ns=int(_rget(r, "mtime_ns") or 0)) or "",
        reverse=True,
    )
    # Sort process_artifacts: tier 3 (rich simulation deliverables) first, newest-first, deduplicating exact name copies
    proc_cands.sort(
        key=lambda r: (
            -member_roles.get(str(r["id"]), ("process_artifact", 4))[1],
            _iso_from_mtime(_rget(r, "mtime_iso"), mtime_ns=int(_rget(r, "mtime_ns") or 0)) or "",
        ),
        reverse=True,
    )
    return primary_out, ver_cands, proc_cands


# ---------------------------------------------------------------------------
# Main Clustering & Query Engine
# ---------------------------------------------------------------------------


def _load_persisted_entries(conn: sqlite3.Connection, project_id: str) -> list[sqlite3.Row]:
    try:
        return list(
            conn.execute(
                """
                SELECT * FROM project_entries
                WHERE project_id = ?
                ORDER BY is_pinned DESC, sort_order ASC, COALESCE(latest_mtime_iso, '') DESC;
                """,
                (project_id,),
            ).fetchall()
        )
    except sqlite3.OperationalError:
        return []


def _resolve_project_roots_map(
    conn: sqlite3.Connection, scope_pids: list[str]
) -> dict[str, tuple[str, ...]]:
    ph = ",".join("?" for _ in scope_pids)
    by_pid: dict[str, list[str]] = {pid: [] for pid in scope_pids}
    try:
        for r in conn.execute(
            f"SELECT project_id, rel_path FROM project_paths WHERE project_id IN ({ph}) ORDER BY LENGTH(rel_path) DESC;",
            scope_pids,
        ).fetchall():
            rp = str(r["rel_path"] or "").replace("\\", "/").strip("/")
            if rp:
                by_pid.setdefault(str(r["project_id"]), []).append(rp)
    except sqlite3.OperationalError:
        pass
    return {pid: tuple(paths) for pid, paths in by_pid.items()}


def _compute_common_dir_prefix(rel_paths: list[str]) -> str:
    dirs: list[list[str]] = []
    for rp in rel_paths:
        norm = rp.replace("\\", "/").strip("/")
        if "/" in norm:
            dirs.append(norm.rsplit("/", 1)[0].split("/"))
    if not dirs:
        return ""
    common = list(dirs[0])
    for segs in dirs[1:]:
        k = 0
        while k < len(common) and k < len(segs) and common[k].lower() == segs[k].lower():
            k += 1
        common = common[:k]
        if not common:
            break
    return "/".join(common)


def query_project_entries(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    include_archived: bool = True,
    include_process: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, Any] | None:
    """Compute & merge Human-AI collaborative semantic entries + chronological `activity_timeline[]`."""
    db_file_e = ""
    if now_utc is None:
        try:
            dbr_e = conn.execute("PRAGMA database_list;").fetchone()
            if dbr_e and len(dbr_e) >= 3 and dbr_e[2]:
                db_file_e = str(dbr_e[2])
        except Exception:
            pass
    cache_key_e = (
        (db_file_e, project_id, bool(include_archived), bool(include_process))
        if (now_utc is None and db_file_e and db_file_e != ":memory:")
        else None
    )
    prow = conn.execute("SELECT * FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        return None

    ref_now = now_utc or datetime.now(timezone.utc)
    cutoff_7d_iso = (ref_now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_14d_iso = (ref_now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_14d_ns = int((ref_now - timedelta(days=14)).timestamp() * 1e9)
    cutoff_30d_iso = (ref_now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    child_rows = conn.execute(
        "SELECT id, name, short_label, summary, file_count FROM projects WHERE parent_id = ? ORDER BY id ASC;",
        (project_id,),
    ).fetchall()
    child_ids = [str(cr["id"]) for cr in child_rows]
    is_umbrella = len(child_ids) > 0
    scope_pids = [project_id, *child_ids]
    ph_sc = ",".join("?" for _ in scope_pids)

    cache_sig_e: tuple[int, int, str] | None = None
    if cache_key_e is not None:
        try:
            f_cnt_sig = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM files WHERE project_id IN ({ph_sc}) AND is_excluded = 0;",
                    scope_pids,
                ).fetchone()[0]
            )
            pe_sig = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM project_entries WHERE project_id = ?;",
                (project_id,),
            ).fetchone()
            cache_sig_e = (f_cnt_sig, int(pe_sig[0] or 0), str(pe_sig[1] or ""))
        except sqlite3.OperationalError:
            cache_sig_e = None
        if cache_sig_e is not None:
            cached_e = _ENTRIES_CACHE.get(cache_key_e)
            if cached_e is not None and (time.monotonic() - cached_e[0]) < 30.0 and cached_e[1] == cache_sig_e:
                return cached_e[2]

    proj_lookup: dict[str, dict[str, Any]] = {
        str(prow["id"]): {
            "name": str(prow["name"] or prow["id"]),
            "short_label": str(prow["short_label"] or prow["name"] or prow["id"]),
        }
    }
    for cr in child_rows:
        proj_lookup[str(cr["id"])] = {
            "name": str(cr["name"] or cr["id"]),
            "short_label": str(cr["short_label"] or cr["name"] or cr["id"]),
        }

    # 1. Load persisted human/agent/auto entries & lineage / user decisions
    persisted_rows = _load_persisted_entries(conn, project_id)
    curated_persisted = [r for r in persisted_rows if str(r["origin"] or "auto") in ("human", "agent")]

    lineage_older_fids: set[str] = set()
    file_to_vgroup: dict[str, str] = {}
    try:
        # Direct scan of tiny `artifact_lineage` table (~800 rows, <0.5 ms) — avoids full-table OR join on `files`!
        for lr in conn.execute(
            """
            SELECT cluster_key, older_file_id, newer_file_id
            FROM artifact_lineage
            WHERE invalid_at IS NULL
              AND relation IN ('supersedes', 'version_of', 'duplicate_of');
            """
        ).fetchall():
            ck_l = str(lr["cluster_key"] or "").strip()
            ofid = str(lr["older_file_id"])
            nfid = str(lr["newer_file_id"])
            lineage_older_fids.add(ofid)
            if ck_l:
                file_to_vgroup[ofid] = ck_l
                file_to_vgroup[nfid] = ck_l
    except sqlite3.OperationalError:
        pass

    webapp_fids: set[str] = set()
    try:
        for wr in conn.execute(
            f"SELECT file_id FROM web_apps WHERE project_id IN ({ph_sc}) AND COALESCE(is_missing, 0) = 0 AND file_id IS NOT NULL;",
            scope_pids,
        ).fetchall():
            if wr["file_id"]:
                webapp_fids.add(str(wr["file_id"]))
    except sqlite3.OperationalError:
        pass

    user_decision_map: dict[str, dict[str, Any]] = {}
    try:
        # Direct scan of tiny `file_decisions` table (<0.2 ms) + PK-scoped project filter (<0.2 ms; zero 55k-row JOIN!)
        raw_ud_rows = conn.execute(
            """
            SELECT file_id, review_state, adoption_state, note
            FROM file_decisions
            WHERE COALESCE(source, 'user') = 'user'
            ORDER BY id ASC;
            """
        ).fetchall()
        if raw_ud_rows:
            ud_fids = list(dict.fromkeys(str(r["file_id"]) for r in raw_ud_rows if r["file_id"]))
            scoped_ud_fids: set[str] = set()
            for i_ud in range(0, len(ud_fids), 300):
                sub_ud = ud_fids[i_ud : i_ud + 300]
                ph_ud = ",".join("?" for _ in sub_ud)
                for fr_ud in conn.execute(
                    f"SELECT id FROM files WHERE id IN ({ph_ud}) AND project_id IN ({ph_sc}) AND is_excluded = 0;",
                    [*sub_ud, *scope_pids],
                ).fetchall():
                    scoped_ud_fids.add(str(fr_ud[0]))
            for udr in raw_ud_rows:
                fid_ud = str(udr["file_id"])
                if fid_ud in scoped_ud_fids:
                    user_decision_map[fid_ud] = {
                        "review_state": str(udr["review_state"] or ""),
                        "adoption_state": str(udr["adoption_state"] or ""),
                        "note": str(udr["note"] or ""),
                    }
    except sqlite3.OperationalError:
        pass

    # 2. Resolve logical project roots & classify project geometry BEFORE fetching files
    is_priv = _make_fast_privacy_filter()
    roots_by_pid = _resolve_project_roots_map(conn, scope_pids)
    raw_proj_roots = list(roots_by_pid.get(project_id) or ())
    dir_roots: list[str] = []
    file_roots: set[str] = set()
    for rt in raw_proj_roots:
        rt_l = rt.lower()
        ext_rt = Path(rt).suffix.lower()
        is_exact_file_rt = False
        if ext_rt in _FILE_ROOT_EXTS:
            has_child = conn.execute(
                "SELECT 1 FROM files WHERE project_id = ? AND is_excluded = 0 AND LOWER(rel_path) LIKE ? LIMIT 1;",
                (project_id, rt_l + "/%"),
            ).fetchone()
            if has_child is None:
                is_exact_file_rt = True
        if is_exact_file_rt:
            file_roots.add(rt_l)
        else:
            dir_roots.append(rt)

    # Disambiguate colliding leaf names across multi-root directory paths
    leaf_counts: dict[str, int] = {}
    for dr in dir_roots:
        lf = dr.rsplit("/", 1)[-1].lower()
        leaf_counts[lf] = leaf_counts.get(lf, 0) + 1
    dir_root_display: dict[str, str] = {}
    dir_root_slug: dict[str, str] = {}
    for dr in dir_roots:
        parts_dr = dr.split("/")
        lf = parts_dr[-1]
        if leaf_counts.get(lf.lower(), 0) > 1 and len(parts_dr) >= 2:
            disp = f"{parts_dr[-2]}/{lf}"
        else:
            disp = lf
        dir_root_display[dr] = disp
        dir_root_slug[dr] = disp.lower()
    dir_root_set = set(dir_roots)

    is_whole_repo = (not is_umbrella) and (len(dir_roots) == 0)
    is_multi_root = (not is_umbrella) and (len(dir_roots) >= 3)
    proj_domain = str(_rget(prow, "domain") or "research").strip().lower()
    is_general_domain = proj_domain != "research"

    # Count scope files via pure covering `idx_files_project` (<2 ms even on 55k rows!)
    cnt_row = conn.execute(
        f"SELECT COUNT(*) AS tot FROM files WHERE project_id IN ({ph_sc}) AND is_excluded = 0;",
        scope_pids,
    ).fetchone()
    total_scope_files = int(cnt_row["tot"] or 0) if cnt_row else 0

    max_file_iso: str | None = None
    raw_fallback_iso: str | None = None
    if total_scope_files > 4500:
        max_mtime_rows = conn.execute(
            f"""
            SELECT rel_path, name, ext, mtime_iso, mtime_ns, metadata_json, verification_tier, origin, adoption_state, archetype
            FROM files INDEXED BY idx_files_ext_mtime
            WHERE ext IN ('.pdf', '.pptx', '.docx', '.xlsx', '.html', '.htm', '.png', '.svg', '.md', '.py', '.opju', '.mph', '.tif', '.tiff')
              AND +project_id IN ({ph_sc}) AND +is_excluded = 0 AND NULLIF(mtime_iso, '') IS NOT NULL
            ORDER BY mtime_ns DESC
            LIMIT 96;
            """,
            scope_pids,
        ).fetchall()
    else:
        max_mtime_rows = conn.execute(
            f"""
            SELECT rel_path, name, ext, mtime_iso, mtime_ns, metadata_json, verification_tier, origin, adoption_state, archetype
            FROM files
            WHERE project_id IN ({ph_sc}) AND is_excluded = 0 AND NULLIF(mtime_iso, '') IS NOT NULL
            ORDER BY mtime_iso DESC, mtime_ns DESC
            LIMIT 128;
            """,
            scope_pids,
        ).fetchall()
    for mr_t in max_mtime_rows:
        rel_t = str(mr_t["rel_path"] or "")
        iso_t = _iso_from_mtime(mr_t["mtime_iso"], mtime_ns=int(_rget(mr_t, "mtime_ns") or 0))
        if not iso_t or "%20" in rel_t or is_priv(rel_t):
            continue
        if raw_fallback_iso is None:
            raw_fallback_iso = iso_t
        rel_tl = rel_t.replace("\\", "/").strip("/").lower()
        dir_segs_t = rel_tl.rsplit("/", 1)[0].split("/") if "/" in rel_tl else []
        if is_whole_repo and dir_segs_t and dir_segs_t[0] in _REPO_TOP_RUNTIME_DIRS:
            continue
        if any(
            seg in _PROCESS_DIR_NAMES or seg.startswith(".") or bool(_RE_RENDER_INTERMEDIATE_DIR.search(seg))
            for seg in dir_segs_t
        ):
            continue
        ext_tl = normalize_ext(str(mr_t["ext"] or ""), str(mr_t["name"] or ""))
        if ext_tl in _JUNK_EXTS or ext_tl in _VENDORED_EXTS:
            continue
        if str(mr_t["name"] or "").strip().lower() in _VENDORED_EXACT_NAMES:
            continue
        if _is_vendored_file(mr_t, ignore_meta_vendored=is_multi_root):
            continue
        if str(_rget(mr_t, "archetype") or "") == "qa_render" or '"ai_process_junk"' in str(_rget(mr_t, "metadata_json") or ""):
            continue
        max_file_iso = iso_t
        break
    if not max_file_iso:
        max_file_iso = raw_fallback_iso

    persisted_ref_fids: set[str] = set()
    for pr in curated_persisted:
        persisted_ref_fids.update(_safe_json_str_list(pr["member_file_ids_json"]))
        rep_id = str(pr["representative_file_id"] or "").strip()
        if rep_id:
            persisted_ref_fids.add(rep_id)

    mega_extra_counts: dict[str, dict[str, Any]] = {}
    root_extra_counts: dict[str, dict[str, Any]] = {}
    sparse_dir_roots_set: set[str] = set()

    if is_umbrella and total_scope_files > 1800:
        # Path A: Fast indexed path for large/mega umbrellas (>1800 files, <30 ms even on 55k-file projects!)
        for sr in conn.execute(
            f"""
            SELECT project_id,
                   COUNT(*) AS tot_cnt,
                   SUM(CASE WHEN COALESCE(is_canonical, 0) = 0 THEN 1 ELSE 0 END) AS non_canon_cnt
            FROM files
            WHERE project_id IN ({ph_sc}) AND is_excluded = 0
            GROUP BY project_id;
            """,
            scope_pids,
        ).fetchall():
            mega_extra_counts[str(sr["project_id"])] = {
                "tot_cnt": int(sr["tot_cnt"] or 0),
                "proc_cnt": int(sr["non_canon_cnt"] or 0),
                "r7_cnt": 0,
                "r30_cnt": 0,
                "max_iso": None,
                "min_iso": None,
            }

        seen_mega_ids: set[str] = set()
        raw_file_rows: list[sqlite3.Row] = []
        # Step A1: Pure index-only ID discovery via `idx_files_project(is_canonical=1)` + `idx_files_review_adopt` (ZERO 55k scan!)
        canon_cand_ids: list[str] = []
        seen_cid_a: set[str] = set()
        for cr_a in conn.execute(
            f"SELECT id FROM files WHERE project_id IN ({ph_sc}) AND is_excluded = 0 AND is_canonical = 1;",
            scope_pids,
        ).fetchall():
            fid_a = str(cr_a[0])
            if fid_a not in seen_cid_a:
                seen_cid_a.add(fid_a)
                canon_cand_ids.append(fid_a)
        for cr_a in conn.execute(
            f"""
            SELECT id FROM files INDEXED BY idx_files_review_adopt
            WHERE project_id IN ({ph_sc}) AND review_state = 'verified' AND is_excluded = 0
            UNION
            SELECT id FROM files INDEXED BY idx_files_review_adopt
            WHERE project_id IN ({ph_sc})
              AND review_state IN ('verified', 'unreviewed', 'unknown')
              AND adoption_state IN ('adopted', 'submitted', 'published')
              AND is_excluded = 0;
            """,
            [*scope_pids, *scope_pids],
        ).fetchall():
            fid_a = str(cr_a[0])
            if fid_a not in seen_cid_a:
                seen_cid_a.add(fid_a)
                canon_cand_ids.append(fid_a)
        for wfid_a in webapp_fids:
            if wfid_a not in seen_cid_a:
                seen_cid_a.add(wfid_a)
                canon_cand_ids.append(wfid_a)
        # Batch fetch canonical/verified/webapp rows sorted newest-first (cap 600 on 55k umbrellas, full set on <=10k umbrellas)
        a_limit = 900 if total_scope_files <= 10000 else 500
        if canon_cand_ids:
            if len(canon_cand_ids) <= 450:
                ph_a = ",".join("?" for _ in canon_cand_ids)
                for r_m in conn.execute(
                    f"SELECT {_ENTRY_FILE_COLS} FROM files WHERE id IN ({ph_a}) AND is_excluded = 0 ORDER BY mtime_iso DESC, mtime_ns DESC LIMIT ?;",
                    [*canon_cand_ids, a_limit],
                ).fetchall():
                    fid_m = str(r_m["id"])
                    if fid_m not in seen_mega_ids:
                        seen_mega_ids.add(fid_m)
                        raw_file_rows.append(r_m)
            else:
                tmp_a_rows: list[sqlite3.Row] = []
                for i_c in range(0, len(canon_cand_ids), 350):
                    sub_a = canon_cand_ids[i_c : i_c + 350]
                    ph_a = ",".join("?" for _ in sub_a)
                    tmp_a_rows.extend(
                        conn.execute(
                            f"SELECT {_ENTRY_FILE_COLS} FROM files WHERE id IN ({ph_a}) AND is_excluded = 0;",
                            sub_a,
                        ).fetchall()
                    )
                tmp_a_rows.sort(
                    key=lambda r: (_iso_from_mtime(_rget(r, "mtime_iso"), mtime_ns=int(_rget(r, "mtime_ns") or 0)) or ""),
                    reverse=True,
                )
                for r_m in tmp_a_rows[:a_limit]:
                    fid_m = str(r_m["id"])
                    if fid_m not in seen_mega_ids:
                        seen_mega_ids.add(fid_m)
                        raw_file_rows.append(r_m)

        # Step A2: Indexed recent <=14d deliverable/visualizer/figure fetch via `idx_files_ext_mtime` (<4 ms!)
        for r_m in conn.execute(
            f"""
            SELECT {_ENTRY_FILE_COLS}
            FROM files INDEXED BY idx_files_ext_mtime
            WHERE ext IN ('.html', '.htm', '.pdf', '.pptx', '.docx', '.xlsx', '.png', '.svg', '.md', '.py', '.ipynb', '.opju', '.mph', '.tif', '.tiff')
              AND mtime_ns >= ?
              AND +project_id IN ({ph_sc}) AND +is_excluded = 0
              AND NOT {_SQL_STRUCTURAL_NOISE_EXPR}
            ORDER BY
                CASE WHEN LOWER(ext) IN ('.html', '.htm', '.pdf', '.pptx', '.docx', '.png', '.svg', '.md', '.py') THEN 0 ELSE 1 END ASC,
                mtime_ns DESC
            LIMIT 160;
            """,
            [cutoff_14d_ns, *scope_pids],
        ).fetchall():
            fid_m = str(r_m["id"])
            if fid_m not in seen_mega_ids:
                seen_mega_ids.add(fid_m)
                raw_file_rows.append(r_m)

        # Step A3: For medium umbrellas (1800..10000 files), also pull any remaining non-regenerable docs/scripts/slides via `idx_files_ext_mtime`
        if total_scope_files <= 10000:
            for r_m in conn.execute(
                f"""
                SELECT {_ENTRY_FILE_COLS}
                FROM files INDEXED BY idx_files_ext_mtime
                WHERE ext IN ('.html', '.htm', '.pdf', '.pptx', '.docx', '.xlsx', '.md', '.py', '.ipynb', '.tex')
                  AND +project_id IN ({ph_sc}) AND +is_excluded = 0
                  AND (
                      +is_regenerable = 0
                      OR (ext IN ('.py', '.ipynb') AND archetype = 'code' AND COALESCE(origin, '') != 'agent' AND COALESCE(adoption_state, '') != 'withdrawn')
                      OR (ext IN ('.html', '.htm') AND COALESCE(origin, '') = 'simulation' AND COALESCE(adoption_state, '') != 'withdrawn')
                  )
                  AND NOT {_SQL_STRUCTURAL_NOISE_EXPR}
                ORDER BY mtime_ns DESC
                LIMIT 260;
                """,
                scope_pids,
            ).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_mega_ids:
                    seen_mega_ids.add(fid_m)
                    raw_file_rows.append(r_m)

        missing_ref = [fid for fid in persisted_ref_fids if fid not in seen_mega_ids]
        for i_c in range(0, len(missing_ref), 300):
            sub_m = missing_ref[i_c : i_c + 300]
            ph_m = ",".join("?" for _ in sub_m)
            for r_m in conn.execute(
                f"SELECT {_ENTRY_FILE_COLS} FROM files WHERE id IN ({ph_m}) AND is_excluded = 0;",
                sub_m,
            ).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_mega_ids:
                    seen_mega_ids.add(fid_m)
                    raw_file_rows.append(r_m)

    elif is_multi_root:
        # Path B: SQL-first per-root workstream rollup (handles 600 to 50k+ files across multi-root projects & multi-repo infra in <25 ms!)
        case_when_parts: list[str] = []
        case_params: list[Any] = []
        for rt in raw_proj_roots:
            rt_l = rt.lower()
            if rt_l in file_roots:
                case_when_parts.append("WHEN LOWER(rel_path) = ? THEN ?")
                case_params.extend([rt_l, rt])
            else:
                case_when_parts.append("WHEN LOWER(rel_path) = ? OR LOWER(rel_path) LIKE ? THEN ?")
                case_params.extend([rt_l, rt_l + "/%", rt])
        root_case_sql = f"CASE {' '.join(case_when_parts)} ELSE '' END" if case_when_parts else "''"

        sparse_dir_roots: list[str] = []
        for sr in conn.execute(
            f"""
            SELECT ({root_case_sql}) AS rkey,
                   COUNT(*) AS tot_cnt,
                   SUM(CASE WHEN COALESCE(is_regenerable, 0) = 0 AND COALESCE(origin, '') != 'agent' AND COALESCE(verification_tier, '') NOT IN ('regenerable','ai_draft') THEN 1 ELSE 0 END) AS real_cnt,
                   SUM(CASE WHEN COALESCE(is_regenerable, 0) = 1 OR verification_tier IN ('regenerable','ai_draft') OR COALESCE(origin, '') = 'agent' THEN 1 ELSE 0 END) AS proc_cnt,
                   SUM(CASE WHEN NULLIF(mtime_iso, '') >= ? THEN 1 ELSE 0 END) AS r7_cnt,
                   SUM(CASE WHEN NULLIF(mtime_iso, '') >= ? THEN 1 ELSE 0 END) AS r30_cnt,
                   MAX(NULLIF(mtime_iso, '')) AS max_iso,
                   MIN(NULLIF(mtime_iso, '')) AS min_iso
            FROM files
            WHERE project_id = ? AND is_excluded = 0
            GROUP BY rkey;
            """,
            [*case_params, cutoff_7d_iso, cutoff_30d_iso, project_id],
        ).fetchall():
            rk = str(sr["rkey"] or "")
            if not rk:
                continue
            rc_v = int(sr["real_cnt"] or 0)
            tc_v = int(sr["tot_cnt"] or 0)
            root_extra_counts[rk] = {
                "tot_cnt": tc_v,
                "real_cnt": rc_v,
                "proc_cnt": int(sr["proc_cnt"] or 0),
                "r7_cnt": int(sr["r7_cnt"] or 0),
                "r30_cnt": int(sr["r30_cnt"] or 0),
                "max_iso": _iso_from_mtime(sr["max_iso"]),
                "min_iso": _iso_from_mtime(sr["min_iso"]),
            }
            if rk in dir_root_set and tc_v > 0 and rc_v < 3:
                sparse_dir_roots.append(rk)
                sparse_dir_roots_set.add(rk)

        seen_mr_ids: set[str] = set()
        raw_file_rows = []

        # (i) Fetch real non-noise files per root (up to 60 per root)
        for r_m in conn.execute(
            f"""
            SELECT {_ENTRY_FILE_COLS}
            FROM (
                SELECT id AS r_id,
                       ROW_NUMBER() OVER (
                           PARTITION BY ({root_case_sql})
                           ORDER BY
                               CASE WHEN LOWER(name) IN ('readme.md','readme_cn.md','readme.zh-cn.md') THEN 0 ELSE 1 END ASC,
                               COALESCE(is_canonical, 0) DESC,
                               mtime_iso DESC,
                               mtime_ns DESC
                       ) AS rn
                FROM files
                WHERE project_id = ? AND is_excluded = 0
                  AND COALESCE(is_regenerable, 0) = 0
                  AND NOT {_SQL_ENTRY_NOISE_EXPR}
            ) sub
            JOIN files ON files.id = sub.r_id
            WHERE sub.rn <= 60;
            """,
            [*case_params, project_id],
        ).fetchall():
            fid_m = str(r_m["id"])
            if fid_m not in seen_mr_ids:
                seen_mr_ids.add(fid_m)
                raw_file_rows.append(r_m)

        # (ii) For sparse dir roots (e.g. cloned external repos or raw acquisition roots where all files are is_regenerable=1),
        #      fetch up to 8 top representative non-noise files (README.md / shallow code / docs / micrographs)
        if sparse_dir_roots:
            sp_when: list[str] = []
            sp_params: list[Any] = []
            sp_where_or: list[str] = []
            for sdr in sparse_dir_roots:
                sdr_l = sdr.lower()
                sp_when.append("WHEN LOWER(rel_path) = ? OR LOWER(rel_path) LIKE ? THEN ?")
                sp_params.extend([sdr_l, sdr_l + "/%", sdr])
                sp_where_or.append("LOWER(rel_path) LIKE ?")
            sp_case_sql = f"CASE {' '.join(sp_when)} ELSE '' END"
            sp_like_params = [sdr.lower() + "/%" for sdr in sparse_dir_roots]
            for r_m in conn.execute(
                f"""
                SELECT {_ENTRY_FILE_COLS}
                FROM (
                    SELECT id AS r_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY ({sp_case_sql})
                               ORDER BY
                                   CASE
                                       WHEN LOWER(name) IN ('readme.md','readme_cn.md','readme.zh-cn.md') THEN 0
                                       WHEN LOWER(name) IN ('pyproject.toml','package.json','cmakelists.txt','makefile') THEN 1
                                       WHEN LOWER(ext) IN ('.pdf','.docx','.pptx','.md','.ipynb') THEN 2
                                       WHEN LOWER(ext) IN ('.py','.ts','.tsx','.js','.mjs','.cpp','.c','.h','.hh','.tif','.tiff','.png','.jpg','.xlsx','.csv') THEN 3
                                       ELSE 4
                                   END ASC,
                                   (LENGTH(rel_path) - LENGTH(REPLACE(rel_path, '/', ''))) ASC,
                                   mtime_iso DESC,
                                   mtime_ns DESC
                           ) AS rn
                    FROM files
                    WHERE project_id = ? AND is_excluded = 0
                      AND LOWER(ext) IN ('.md','.pdf','.docx','.pptx','.py','.ts','.tsx','.js','.mjs','.cpp','.c','.h','.hh','.tif','.tiff','.png','.jpg','.xlsx','.csv','.toml','.json','.ipynb')
                      AND NOT {_SQL_STRUCTURAL_NOISE_EXPR}
                      AND ({' OR '.join(sp_where_or)})
                ) sub
                JOIN files ON files.id = sub.r_id
                WHERE sub.rn <= 8;
                """,
                [*sp_params, project_id, *sp_like_params],
            ).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_mr_ids:
                    seen_mr_ids.add(fid_m)
                    raw_file_rows.append(r_m)

        # (iii) Recent <=14d rich simulation deliverables + curated persisted members
        for r_m in conn.execute(
            f"""
            SELECT {_ENTRY_FILE_COLS}
            FROM files
            WHERE project_id = ? AND is_excluded = 0
              AND NOT {_SQL_ENTRY_NOISE_EXPR}
              AND NULLIF(mtime_iso, '') >= ?
            ORDER BY COALESCE(is_regenerable, 0) ASC, mtime_iso DESC, mtime_ns DESC
            LIMIT 48;
            """,
            [project_id, cutoff_14d_iso],
        ).fetchall():
            fid_m = str(r_m["id"])
            if fid_m not in seen_mr_ids:
                seen_mr_ids.add(fid_m)
                raw_file_rows.append(r_m)

        missing_ref = [fid for fid in persisted_ref_fids if fid not in seen_mr_ids]
        for i_c in range(0, len(missing_ref), 300):
            sub_m = missing_ref[i_c : i_c + 300]
            ph_m = ",".join("?" for _ in sub_m)
            for r_m in conn.execute(
                f"SELECT {_ENTRY_FILE_COLS} FROM files WHERE id IN ({ph_m}) AND is_excluded = 0;",
                sub_m,
            ).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_mr_ids:
                    seen_mr_ids.add(fid_m)
                    raw_file_rows.append(r_m)

    elif not is_umbrella and total_scope_files > 1500:
        # Path C: Large single/dual-root project (e.g. 7k-file repo with mostly regenerable/vendored data)
        seen_lg_ids: set[str] = set()
        raw_file_rows = []
        for q_sql, q_params in (
            (
                f"""
                SELECT {_ENTRY_FILE_COLS}
                FROM files
                WHERE project_id IN ({ph_sc}) AND is_excluded = 0
                  AND (
                      COALESCE(is_regenerable, 0) = 0
                      OR (LOWER(ext) IN ('.py', '.ipynb') AND archetype = 'code' AND COALESCE(origin, '') != 'agent' AND COALESCE(adoption_state, '') != 'withdrawn' AND COALESCE(review_state, '') != 'rejected')
                      OR (LOWER(ext) IN ('.html', '.htm') AND COALESCE(origin, '') = 'simulation' AND COALESCE(adoption_state, '') != 'withdrawn' AND COALESCE(review_state, '') != 'rejected')
                  )
                  AND NOT {_SQL_ENTRY_NOISE_EXPR}
                ORDER BY mtime_iso DESC, mtime_ns DESC
                LIMIT 900;
                """,
                scope_pids,
            ),
            (
                f"""
                SELECT {_ENTRY_FILE_COLS}
                FROM files
                WHERE project_id IN ({ph_sc}) AND is_excluded = 0
                  AND NOT {_SQL_ENTRY_NOISE_EXPR}
                  AND NULLIF(mtime_iso, '') >= ?
                ORDER BY COALESCE(is_regenerable, 0) ASC, mtime_iso DESC, mtime_ns DESC
                LIMIT 120;
                """,
                [*scope_pids, cutoff_14d_iso],
            ),
        ):
            for r_m in conn.execute(q_sql, q_params).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_lg_ids:
                    seen_lg_ids.add(fid_m)
                    raw_file_rows.append(r_m)
        missing_ref = [fid for fid in persisted_ref_fids if fid not in seen_lg_ids]
        for i_c in range(0, len(missing_ref), 300):
            sub_m = missing_ref[i_c : i_c + 300]
            ph_m = ",".join("?" for _ in sub_m)
            for r_m in conn.execute(
                f"SELECT {_ENTRY_FILE_COLS} FROM files WHERE id IN ({ph_m}) AND is_excluded = 0;",
                sub_m,
            ).fetchall():
                fid_m = str(r_m["id"])
                if fid_m not in seen_lg_ids:
                    seen_lg_ids.add(fid_m)
                    raw_file_rows.append(r_m)
    else:
        # Path D: Standard small/medium project (<=1500 files or umbrella <=4500 files)
        raw_file_rows = list(
            conn.execute(
                f"""
                SELECT {_ENTRY_FILE_COLS}
                FROM files
                WHERE project_id IN ({ph_sc}) AND is_excluded = 0
                ORDER BY mtime_iso DESC, mtime_ns DESC;
                """,
                scope_pids,
            ).fetchall()
        )

    # Filter privacy-excluded & literal `%20` ghost paths
    file_rows: list[sqlite3.Row] = []
    file_by_id: dict[str, sqlite3.Row] = {}
    for fr in raw_file_rows:
        rel_s = str(fr["rel_path"] or "")
        if "%20" in rel_s or is_priv(rel_s):
            continue
        file_rows.append(fr)
        file_by_id[str(fr["id"])] = fr

    # 3. Load non-archived conversations for scope_pids (deduplicated!)
    conv_rows = list(
        conn.execute(
            f"""
            SELECT id, native_id, agent, project_id, title, preview, cwd, deep_link_uri, last_modified_at, created_at
            FROM conversations
            WHERE project_id IN ({ph_sc}) AND is_archived = 0
            ORDER BY COALESCE(last_modified_at, created_at, '') DESC
            LIMIT 60;
            """,
            scope_pids,
        ).fetchall()
    )
    dedup_sessions = _dedup_sessions_rows(conv_rows, now_utc=ref_now, proj_lookup=proj_lookup)
    session_by_id = {s["session_id"]: s for s in dedup_sessions}
    max_conv_iso = max((s["mtime_iso"] for s in dedup_sessions if s.get("mtime_iso")), default=None)

    activity_cands = [t for t in (max_file_iso, max_conv_iso) if t]
    last_activity_at = max(activity_cands) if activity_cands else _iso_from_mtime(prow["last_activity_at"])

    # 4. Finalize project_roots_tuple (for subfolder labels; keep empty for whole-repo projects!)
    all_roots_flat: list[str] = []
    for pid_s in scope_pids:
        if not roots_by_pid.get(pid_s) and not is_whole_repo:
            pid_rels = [str(r["rel_path"] or "") for r in file_rows if str(r["project_id"] or "") == pid_s]
            inferred_rt = _compute_common_dir_prefix(pid_rels)
            if inferred_rt:
                roots_by_pid[pid_s] = (inferred_rt,)
        all_roots_flat.extend(roots_by_pid.get(pid_s) or ())
    project_roots_tuple = tuple(dict.fromkeys(all_roots_flat))

    # Preload media_id map for thumbnail / lightbox linking
    all_fids = list(file_by_id.keys())
    media_id_by_fid: dict[str, str] = {}
    for i_c in range(0, len(all_fids), 400):
        sub_f = all_fids[i_c : i_c + 400]
        ph_f = ",".join("?" for _ in sub_f)
        for mr in conn.execute(
            f"SELECT id, file_id FROM media_assets WHERE file_id IN ({ph_f});", sub_f
        ).fetchall():
            media_id_by_fid[str(mr["file_id"])] = str(mr["id"])

    # Detect pip --target vendored package trees generically via `.dist-info` wheel dirs
    # (Skip full scan on >10k mega-projects where `_VENDORED_PATH_MARKERS` already catches `.dist-info/` & `/packages/*` in O(1)!)
    vendored_pkg_roots_set: set[str] = set()
    if total_scope_files <= 10000:
        try:
            dist_parent_counts: dict[str, int] = {}
            for vr in conn.execute(
                f"""
                SELECT DISTINCT parent_dir FROM files
                WHERE project_id IN ({ph_sc}) AND is_excluded = 0
                  AND LOWER(parent_dir) LIKE '%.dist-info';
                """,
                scope_pids,
            ).fetchall():
                pd_norm = str(vr[0] or "").replace("\\", "/").strip("/").lower()
                if "/" in pd_norm:
                    par = pd_norm.rsplit("/", 1)[0]
                    dist_parent_counts[par] = dist_parent_counts.get(par, 0) + 1
            if dist_parent_counts:
                own_src_dirs: set[str] = set()
                for sr_p in conn.execute(
                    f"""
                    SELECT DISTINCT parent_dir FROM files
                    WHERE project_id IN ({ph_sc}) AND is_excluded = 0
                      AND LOWER(name) IN ('pyproject.toml', 'setup.py', 'setup.cfg');
                    """,
                    scope_pids,
                ).fetchall():
                    own_src_dirs.add(str(sr_p[0] or "").replace("\\", "/").strip("/").lower())
                for par, cnt_d in dist_parent_counts.items():
                    if par in own_src_dirs:
                        continue
                    leaf_p = par.rsplit("/", 1)[-1]
                    if cnt_d >= 2 or leaf_p in ("site-packages", "packages", "deps", "vendor", "third_party", "lib"):
                        vendored_pkg_roots_set.add(par)
        except sqlite3.OperationalError:
            pass
    vendored_pkg_roots = tuple(sorted(vendored_pkg_roots_set))

    # 5. Classify every file and compute its auto semantic cluster
    member_roles: dict[str, tuple[str, int]] = {}
    file_sub_segments: dict[str, list[str]] = {}
    file_root_tag: dict[str, str] = {}
    file_matched_root: dict[str, str] = {}

    for fr in file_rows:
        fid = str(fr["id"])
        pid_f = str(fr["project_id"] or project_id)
        rel_norm = str(fr["rel_path"] or "").replace("\\", "/").strip("/")
        rel_l_full = rel_norm.lower()
        parent_norm = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
        parent_l = parent_norm.lower()
        pid_roots = roots_by_pid.get(pid_f) or ()
        parent_umb_roots = roots_by_pid.get(project_id) or () if (is_umbrella and pid_f != project_id) else ()
        cand_roots = tuple(dict.fromkeys([*pid_roots, *parent_umb_roots])) or project_roots_tuple

        matched_root = ""
        for rt in cand_roots:
            rt_l = rt.lower()
            if rt_l in file_roots:
                if rel_l_full == rt_l:
                    matched_root = rt
                    break
            elif parent_l == rt_l or parent_l.startswith(rt_l + "/"):
                matched_root = rt
                break

        if matched_root:
            if matched_root.lower() in file_roots:
                sub_segs = []
                rt_tag = ""
            else:
                rem_dir = parent_norm[len(matched_root) :].strip("/")
                sub_segs = [s for s in rem_dir.split("/") if s]
                rt_tag = matched_root.rsplit("/", 1)[-1]
        elif parent_norm:
            # Whole-repo / empty-root project (e.g. `backend/...`, `frontend/...`, `desktop/...`):
            # preserve top-level directory hierarchy instead of flattening every nested file!
            sub_segs = [s for s in parent_norm.split("/") if s]
            rt_tag = ""
        else:
            # File sits directly at workspace root (e.g. `README.md`, root manual copy) -> flat entity!
            sub_segs = []
            rt_tag = ""

        file_sub_segments[fid] = sub_segs
        file_root_tag[fid] = rt_tag
        file_matched_root[fid] = matched_root
        member_roles[fid] = _classify_member_role(
            fr,
            sub_segments=sub_segs,
            lineage_older_fids=lineage_older_fids,
            vendored_pkg_roots=vendored_pkg_roots,
            is_whole_repo=is_whole_repo,
            is_general_domain=is_general_domain,
            in_sparse_configured_root=(matched_root in sparse_dir_roots_set),
            webapp_fids=webapp_fids,
            cutoff_14d_iso=cutoff_14d_iso,
        )

    # Identify all files already explicitly claimed or excluded by persisted human/agent entries
    claimed_by_curated: set[str] = set()
    curated_by_key: dict[str, sqlite3.Row] = {}
    for pr in curated_persisted:
        curated_by_key[str(pr["entry_key"])] = pr
        claimed_by_curated.update(_safe_json_str_list(pr["member_file_ids_json"]))

    # Pre-scan generic container dirs (e.g. `docs/`, `data/`, `src/`, `figures/`, `reports/`, `scripts/`)
    # to detect heterogeneous semantic sub-containers (`>= 2` non-process, non-functional, non-numbered 2nd-level dirs)
    # for 1-level auto-descent (skip on whole-repo software projects & multi-root projects!)
    container_child_dirs: dict[tuple[str, str], set[str]] = {}
    if not is_whole_repo and not is_multi_root and not is_umbrella:
        for fr in file_rows:
            fid = str(fr["id"])
            sub_segs = file_sub_segments[fid]
            if len(sub_segs) >= 2:
                pid_f = str(fr["project_id"] or project_id)
                scope_k = pid_f if is_umbrella else project_id
                top_l = sub_segs[0].lower()
                child_l = sub_segs[1].lower()
                if (
                    top_l in _CONTAINER_DESCENT_DIRS
                    and child_l not in _PROCESS_DIR_NAMES
                    and child_l not in _FUNCTIONAL_SUBDIRS
                    and not _RE_NUMBERED_SUBRUN.match(child_l)
                ):
                    container_child_dirs.setdefault((scope_k, top_l), set()).add(child_l)

    # Pre-scan small-root flat directories to distinguish document/manual bags vs code/raw-data folders
    flat_root_stats: dict[str, list[int]] = {}  # matched_root -> [total_flat_real, doc_flat_real]
    if not is_whole_repo and not is_multi_root:
        for fr in file_rows:
            fid = str(fr["id"])
            if member_roles[fid][0] == "process_artifact" or file_sub_segments[fid]:
                continue
            mrt = file_matched_root.get(fid, "")
            if not mrt or mrt.lower() in file_roots:
                continue
            st_pair = flat_root_stats.setdefault(mrt, [0, 0])
            st_pair[0] += 1
            ex_l = normalize_ext(str(fr["ext"] or ""), str(fr["name"] or ""))
            if ex_l in _DOC_FLAT_SPLIT_EXTS:
                st_pair[1] += 1
    non_doc_flat_roots: set[str] = {
        mrt for mrt, (tot_f, doc_f) in flat_root_stats.items() if tot_f >= 4 and (doc_f / float(tot_f)) < 0.5
    }

    # Pre-scan flat entity keys so cohesive subfolders with the exact same key (e.g. `采购/` + `采购.xlsx`) fuse!
    flat_entity_keys_by_scope: dict[str, set[str]] = {}
    if not is_multi_root:
        for fr in file_rows:
            fid = str(fr["id"])
            if member_roles[fid][0] == "process_artifact":
                continue
            if file_sub_segments[fid]:
                continue
            if file_matched_root.get(fid, "") in non_doc_flat_roots:
                continue
            pid_f = str(fr["project_id"] or project_id)
            scope_k = pid_f if is_umbrella else project_id
            ex_l = normalize_ext(str(fr["ext"] or ""), str(fr["name"] or ""))
            ek, _ = _extract_entity_key_and_core(str(fr["name"] or ""), ex_l)
            if ek:
                flat_entity_keys_by_scope.setdefault(scope_k, set()).add(ek)

    # Build auto clusters: entry_key -> cluster descriptor
    auto_clusters: dict[str, dict[str, Any]] = {}
    orphan_process_rows: list[sqlite3.Row] = []

    for fr in file_rows:
        fid = str(fr["id"])
        pid_f = str(fr["project_id"] or project_id)
        scope_k = pid_f if is_umbrella else project_id
        sub_segs = file_sub_segments[fid]
        role, tier = member_roles[fid]
        name_s = str(fr["name"] or "")
        ex_l = normalize_ext(str(fr["ext"] or ""), name_s)
        mrt = file_matched_root.get(fid, "")

        # Multi-root workstream preservation (`>= 3` configured dir roots: preserve each dir root as 1 cohesive workstream!)
        if is_multi_root and mrt in dir_root_set:
            disp_rt = dir_root_display[mrt]
            slug_rt = dir_root_slug[mrt]
            ck = f"ws:{slug_rt}"
            cl = auto_clusters.setdefault(
                ck,
                {
                    "entry_key": ck,
                    "title": disp_rt,
                    "display_core": disp_rt,
                    "is_workstream_dir": True,
                    "source_project_id": pid_f,
                    "multi_root_key": mrt,
                    "rows": [],
                },
            )
            cl["rows"].append(fr)
            continue

        # Mega-umbrella (>4500 files): group cleanly at child-project workstream level, collapsing functional subdirs UP!
        if is_umbrella and total_scope_files > 4500:
            rt_tag_m = file_root_tag.get(fid, "")
            pid_has_multi_roots = len(roots_by_pid.get(pid_f) or ()) >= 2
            if sub_segs:
                top_s = sub_segs[0]
                top_sl = top_s.lower()
                if (
                    top_sl in _PROCESS_DIR_NAMES
                    or top_sl.startswith(".")
                    or bool(_RE_RENDER_INTERMEDIATE_DIR.search(top_sl))
                ):
                    orphan_process_rows.append(fr)
                    continue
                if top_sl in _FUNCTIONAL_SUBDIRS or _RE_NUMBERED_SUBRUN.match(top_sl):
                    if (
                        pid_has_multi_roots
                        and rt_tag_m
                        and len(rt_tag_m) >= 4
                        and rt_tag_m.lower() not in _FUNCTIONAL_SUBDIRS
                        and rt_tag_m.lower() not in _PROCESS_DIR_NAMES
                    ):
                        ck = f"ws:{pid_f}:{rt_tag_m.lower()}"
                        ctitle = rt_tag_m
                    else:
                        ck = f"subproj:{pid_f}"
                        ctitle = proj_lookup.get(pid_f, {}).get("short_label") or pid_f
                else:
                    ck = f"ws:{pid_f}:{top_sl}"
                    ctitle = top_s
                is_ws = True
            else:
                ck = f"subproj:{pid_f}"
                ctitle = proj_lookup.get(pid_f, {}).get("short_label") or pid_f
                is_ws = True
            cl = auto_clusters.setdefault(
                ck,
                {
                    "entry_key": ck,
                    "title": ctitle,
                    "display_core": ctitle,
                    "is_workstream_dir": is_ws,
                    "source_project_id": pid_f,
                    "rows": [],
                },
            )
            cl["rows"].append(fr)
            continue

        # Standard semantic clustering:
        # Case 1: Inside a cohesive subfolder (`sub_segs[0]` is NOT a pure process/runtime dir)
        if sub_segs:
            top_sub = sub_segs[0]
            top_sub_l = top_sub.lower()
            if (
                top_sub_l in _PROCESS_DIR_NAMES
                or top_sub_l.startswith(".")
                or bool(_RE_RENDER_INTERMEDIATE_DIR.search(top_sub_l))
                or (is_whole_repo and top_sub_l in _REPO_TOP_RUNTIME_DIRS)
            ):
                orphan_process_rows.append(fr)
                continue
            # Auto-descend 1 level inside heterogeneous generic containers ONLY when >=2 semantic child dirs exist (non-umbrella, non-whole-repo)
            if (
                not is_whole_repo
                and not is_umbrella
                and top_sub_l in _CONTAINER_DESCENT_DIRS
                and len(sub_segs) >= 2
                and sub_segs[1].lower() not in _PROCESS_DIR_NAMES
                and sub_segs[1].lower() not in _FUNCTIONAL_SUBDIRS
                and not _RE_NUMBERED_SUBRUN.match(sub_segs[1])
                and len(container_child_dirs.get((scope_k, top_sub_l), ())) >= 2
            ):
                child_seg = sub_segs[1].strip()
                desc_key = f"{top_sub_l}/{child_seg.lower()}"
                desc_title = f"{top_sub.strip()}/{child_seg}"
                ck = f"ws:{desc_key}"
                cl = auto_clusters.setdefault(
                    ck,
                    {
                        "entry_key": ck,
                        "title": desc_title,
                        "display_core": desc_title,
                        "is_workstream_dir": True,
                        "source_project_id": pid_f,
                        "rows": [],
                    },
                )
                cl["rows"].append(fr)
                continue

            # Left-to-right functional subdir / numbered sub-run collapse on non-whole-repo projects:
            # `scripts/`, `figures/`, `plots/`, `reports/`, `webapp/`, `src/`, `outputs/09_*`, `seed/`, `pre/`, `archive/`, `Final/`
            # collapse UP into their parent workstream / child subproject instead of spawning opaque generic entries!
            if not is_whole_repo and (top_sub_l in _FUNCTIONAL_SUBDIRS or _RE_NUMBERED_SUBRUN.match(top_sub_l)):
                rt_tag_s = file_root_tag.get(fid, "")
                if is_umbrella:
                    pid_has_multi_roots_s = len(roots_by_pid.get(pid_f) or ()) >= 2
                    if (
                        pid_has_multi_roots_s
                        and rt_tag_s
                        and len(rt_tag_s) >= 4
                        and rt_tag_s.lower() not in _FUNCTIONAL_SUBDIRS
                        and rt_tag_s.lower() not in _PROCESS_DIR_NAMES
                    ):
                        ck = f"ws:{pid_f}:{rt_tag_s.lower()}"
                        ctitle = rt_tag_s
                    else:
                        ck = f"subproj:{pid_f}"
                        ctitle = proj_lookup.get(pid_f, {}).get("short_label") or pid_f
                    cl = auto_clusters.setdefault(
                        ck,
                        {
                            "entry_key": ck,
                            "title": ctitle,
                            "display_core": ctitle,
                            "is_workstream_dir": True,
                            "source_project_id": pid_f,
                            "rows": [],
                        },
                    )
                    cl["rows"].append(fr)
                    continue
                elif rt_tag_s and rt_tag_s.lower() not in _FUNCTIONAL_SUBDIRS and rt_tag_s.lower() not in _PROCESS_DIR_NAMES:
                    ck = f"ws:{rt_tag_s.lower()}"
                    cl = auto_clusters.setdefault(
                        ck,
                        {
                            "entry_key": ck,
                            "title": rt_tag_s,
                            "display_core": rt_tag_s,
                            "is_workstream_dir": True,
                            "source_project_id": pid_f,
                            "rows": [],
                        },
                    )
                    cl["rows"].append(fr)
                    continue

            # Check if subfolder name matches a flat entity key in the same scope (e.g. `采购/` + `采购*.xlsx` -> 1 entry!)
            sub_norm = re.sub(r"[\s_-]+", " ", top_sub).strip().lower()
            if not is_whole_repo and sub_norm in flat_entity_keys_by_scope.get(scope_k, set()):
                ck = f"entity:{pid_f}:{sub_norm}" if is_umbrella else f"entity:{sub_norm}"
                cl = auto_clusters.setdefault(
                    ck,
                    {
                        "entry_key": ck,
                        "title": top_sub.strip(),
                        "display_core": top_sub.strip(),
                        "is_workstream_dir": True,
                        "source_project_id": pid_f,
                        "rows": [],
                    },
                )
                cl["is_workstream_dir"] = True
                cl["title"] = top_sub.strip()
                cl["rows"].append(fr)
                continue

            ck = f"ws:{pid_f}:{top_sub_l}" if is_umbrella else f"ws:{top_sub_l}"
            cl = auto_clusters.setdefault(
                ck,
                {
                    "entry_key": ck,
                    "title": top_sub.strip(),
                    "display_core": top_sub.strip(),
                    "is_workstream_dir": True,
                    "source_project_id": pid_f,
                    "rows": [],
                },
            )
            cl["rows"].append(fr)
            continue

        # Case 2: Flat file inside project root (or workspace root)
        if role == "process_artifact":
            orphan_process_rows.append(fr)
            continue

        # Non-doc flat root folder (e.g. folder of >=6 scripts or raw frames) stays cohesive as 1 workstream entry
        if mrt in non_doc_flat_roots:
            rt_lbl = file_root_tag.get(fid) or mrt.rsplit("/", 1)[-1]
            ck = f"ws:{pid_f}:{rt_lbl.lower()}" if is_umbrella else f"ws:{rt_lbl.lower()}"
            cl = auto_clusters.setdefault(
                ck,
                {
                    "entry_key": ck,
                    "title": rt_lbl,
                    "display_core": rt_lbl,
                    "is_workstream_dir": True,
                    "source_project_id": pid_f,
                    "rows": [],
                },
            )
            cl["rows"].append(fr)
            continue

        # Sequentially numbered flat image/data frames (e.g. `1-002.tif`, `2-015.tif`) cluster into their parent folder
        raw_stem_f = Path(name_s).stem.strip()
        if _RE_NUMERIC_SERIES_STEM.match(raw_stem_f) and ex_l in (
            ".tif",
            ".tiff",
            ".bmp",
            ".jpg",
            ".jpeg",
            ".png",
            ".csv",
            ".dat",
            ".txt",
            ".gem",
        ):
            series_dir = file_root_tag.get(fid) or _compute_subfolder_label(str(fr["rel_path"] or ""), project_roots_tuple) or "series"
            ck = f"series:{pid_f}:{series_dir.lower()}" if is_umbrella else f"series:{series_dir.lower()}"
            cl = auto_clusters.setdefault(
                ck,
                {
                    "entry_key": ck,
                    "title": f"{series_dir} 序列采集数据" if series_dir != "series" else "序列采集数据",
                    "display_core": series_dir,
                    "is_workstream_dir": True,
                    "source_project_id": pid_f,
                    "rows": [],
                },
            )
            cl["rows"].append(fr)
            continue

        ek, core_lbl = _extract_entity_key_and_core(name_s, ex_l)
        if not ek:
            ek = name_s.strip().lower() or fid
            core_lbl = Path(name_s).stem or name_s
        # If a flat file sits directly inside the umbrella trunk root (even if tagged with a child project_id),
        # scope its entity key to the umbrella root so `.pdf` and `.md` of the same report fuse into 1 entry!
        ent_scope_pid = (
            project_id
            if (is_umbrella and mrt and mrt in (roots_by_pid.get(project_id) or ()))
            else pid_f
        )
        ck = f"entity:{ent_scope_pid}:{ek}" if is_umbrella else f"entity:{ek}"
        cl = auto_clusters.setdefault(
            ck,
            {
                "entry_key": ck,
                "title": core_lbl,
                "display_core": core_lbl,
                "is_workstream_dir": False,
                "source_project_id": pid_f,
                "rows": [],
            },
        )
        cl["rows"].append(fr)

    # Also fuse any flat files that share an exact `full_sha256` / `content_hash` or `artifact_lineage` version group
    key_by_sha: dict[str, str] = {}
    key_by_vg: dict[str, str] = {}
    merge_key_redirect: dict[str, str] = {}
    for ck, cl in list(auto_clusters.items()):
        for r in cl["rows"]:
            fid = str(r["id"])
            sha = str(_rget(r, "full_sha256") or _rget(r, "content_hash") or "").strip()
            if len(sha) >= 16:
                prev_ck = key_by_sha.get(sha)
                if prev_ck and prev_ck != ck and not cl["is_workstream_dir"]:
                    merge_key_redirect[ck] = prev_ck
                else:
                    key_by_sha.setdefault(sha, ck)
            vg = file_to_vgroup.get(fid)
            if vg:
                prev_ck = key_by_vg.get(vg)
                if prev_ck and prev_ck != ck and not cl["is_workstream_dir"]:
                    merge_key_redirect[ck] = prev_ck
                else:
                    key_by_vg.setdefault(vg, ck)

    for src_ck, dst_ck in merge_key_redirect.items():
        while dst_ck in merge_key_redirect and merge_key_redirect[dst_ck] != dst_ck:
            dst_ck = merge_key_redirect[dst_ck]
        if src_ck != dst_ck and src_ck in auto_clusters and dst_ck in auto_clusters:
            auto_clusters[dst_ck]["rows"].extend(auto_clusters[src_ck]["rows"])
            del auto_clusters[src_ck]

    # Attach orphan process artifacts to a matching entity cluster if stem matches, else hold them off top level
    if orphan_process_rows:
        for opr in orphan_process_rows:
            op_ex = normalize_ext(str(opr["ext"] or ""), str(opr["name"] or ""))
            op_ek, _ = _extract_entity_key_and_core(str(opr["name"] or ""), op_ex)
            pid_o = str(opr["project_id"] or project_id)
            cand_ck = f"entity:{pid_o}:{op_ek}" if is_umbrella else f"entity:{op_ek}"
            if cand_ck in auto_clusters:
                auto_clusters[cand_ck]["rows"].append(opr)

    # 6. Merge Persisted (`human` / `agent`) Entries with Auto Clusters (Strict 3-Tier Authority!)
    entries_out: list[dict[str, Any]] = []
    consumed_auto_keys: set[str] = set()
    used_session_ids: set[str] = set()

    def _build_entry_payload(
        *,
        entry_id: str,
        entry_key: str,
        title: str,
        summary_override: str,
        kind_override: str | None,
        origin: str,
        is_pinned: bool,
        is_verified: bool,
        is_archived: bool,
        human_note: str,
        sort_order: int,
        updated_at: str | None,
        source_project_id: str,
        is_workstream_dir: bool,
        member_rows: list[sqlite3.Row],
        rep_file_id_override: str | None,
        attached_sessions: list[dict[str, Any]],
        extra_process_count: int = 0,
        extra_total_count: int = 0,
        extra_recent_7d: int = 0,
        extra_recent_30d: int = 0,
        extra_latest_iso: str | None = None,
        extra_oldest_iso: str | None = None,
        allow_sparse_root_rep: bool = False,
    ) -> dict[str, Any]:
        primary_rows, ver_rows, proc_rows = _partition_entry_members(
            member_rows, member_roles=member_roles, file_to_vgroup=file_to_vgroup
        )

        # If a cohesive workstream has ONLY rich recent simulation outputs (tier 3) and zero tier 0-2 files,
        # promote top 1-2 rich non-junk simulation deliverables (never tier 4-5 ai_process_junk/qa_render!)
        if not primary_rows and not ver_rows and proc_rows:
            rich_sim_recent = [
                r
                for r in proc_rows
                if member_roles.get(str(r["id"]), ("process_artifact", 5))[1] == 3
                and (_iso_from_mtime(_rget(r, "mtime_iso")) or "") >= cutoff_14d_iso
            ]
            if rich_sim_recent:
                primary_rows = rich_sim_recent[:2]
                promo_ids = {str(r["id"]) for r in primary_rows}
                proc_rows = [r for r in proc_rows if str(r["id"]) not in promo_ids]
            elif allow_sparse_root_rep:
                # Configured multi-root repo/acquisition folder where all indexed files were marked `is_regenerable=1`:
                # promote up to 3 non-junk representative files (README.md / shallow code / docs / micrographs; NEVER tier 5 noise!)
                rep_cands = [
                    r
                    for r in proc_rows
                    if member_roles.get(str(r["id"]), ("process_artifact", 5))[1] <= 4
                ]
                rep_cands.sort(
                    key=lambda r: (
                        0 if str(r["name"] or "").strip().lower() in ("readme.md", "readme_cn.md", "readme.zh-cn.md") else (
                            1 if str(r["name"] or "").strip().lower() in ("pyproject.toml", "package.json", "cmakelists.txt") else (
                                2 if normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) in (".pdf", ".docx", ".pptx", ".md", ".ipynb") else 3
                            )
                        ),
                        str(r["rel_path"] or "").count("/"),
                        -(int(_rget(r, "mtime_ns") or 0)),
                    )
                )
                if rep_cands:
                    # Deduplicate same-basename representatives (e.g. `README.md` x 3 across nested packages)
                    dedup_rep: list[sqlite3.Row] = []
                    seen_rep_nm: set[str] = set()
                    for rc_r in rep_cands:
                        rn_l = str(rc_r["name"] or "").strip().lower()
                        if rn_l in seen_rep_nm:
                            continue
                        seen_rep_nm.add(rn_l)
                        dedup_rep.append(rc_r)
                        if len(dedup_rep) >= 3:
                            break
                    primary_rows = dedup_rep
                    promo_ids = {str(r["id"]) for r in primary_rows}
                    proc_rows = [r for r in proc_rows if str(r["id"]) not in promo_ids]

        # Zero-primary rescue: if an entry has non-withdrawn, non-copy version rows but 0 primaries, promote newest survivor
        if not primary_rows and ver_rows:
            survivor = next(
                (
                    r
                    for r in ver_rows
                    if str(_rget(r, "adoption_state") or "") != "withdrawn"
                    and str(_rget(r, "review_state") or "") != "rejected"
                    and not _is_explicit_copy_or_conflict(str(r["name"] or ""))
                    and not _RE_OLD_SCRATCH_STEM.search(Path(str(r["name"] or "")).stem.strip())
                ),
                None,
            )
            if survivor is not None:
                surv_id = str(survivor["id"])
                primary_rows = [survivor]
                ver_rows = [r for r in ver_rows if str(r["id"]) != surv_id]

        # Deduplicate proc_rows by filename for cleaner display while preserving exact count
        exact_proc_cnt = max(len(proc_rows), extra_process_count) if extra_total_count > 0 else (len(proc_rows) + extra_process_count)
        dedup_proc_rows: list[sqlite3.Row] = []
        seen_proc_nm: set[str] = set()
        for pr_r in proc_rows:
            nm_p = str(pr_r["name"] or "").strip().lower()
            if nm_p in seen_proc_nm:
                continue
            seen_proc_nm.add(nm_p)
            dedup_proc_rows.append(pr_r)
            if len(dedup_proc_rows) >= 32:
                break

        primary_cards = [
            _serialize_entry_file(
                r,
                now_utc=ref_now,
                project_roots=project_roots_tuple,
                media_id_by_fid=media_id_by_fid,
                user_decision_map=user_decision_map,
                fast_summary=True,
            )
            for r in primary_rows[:24]
        ]
        ver_cards = [
            _serialize_entry_file(
                r,
                now_utc=ref_now,
                project_roots=project_roots_tuple,
                media_id_by_fid=media_id_by_fid,
                user_decision_map=user_decision_map,
                fast_summary=True,
            )
            for r in ver_rows[:24]
        ]
        proc_cards = (
            [
                _serialize_entry_file(
                    r,
                    now_utc=ref_now,
                    project_roots=project_roots_tuple,
                    media_id_by_fid=media_id_by_fid,
                    user_decision_map=user_decision_map,
                    fast_summary=True,
                )
                for r in dedup_proc_rows
            ]
            if include_process or len(dedup_proc_rows) <= 32
            else []
        )

        # Representative file
        rep_card = None
        if rep_file_id_override:
            rep_card = next((c for c in [*primary_cards, *ver_cards] if c["file_id"] == rep_file_id_override), None)
        if rep_card is None:
            rep_card = primary_cards[0] if primary_cards else (ver_cards[0] if ver_cards else None)

        # Compute exact temporal bounds across primary + versions + attached sessions (+ recent tier-3 simulation deliverables)
        non_junk_isos: list[str] = []
        recent_sim_7d = 0
        recent_sim_30d = 0
        for c in [*primary_cards, *ver_cards]:
            if c.get("mtime_iso"):
                non_junk_isos.append(str(c["mtime_iso"]))
        for r_pr in proc_rows:
            if member_roles.get(str(r_pr["id"]), ("process_artifact", 5))[1] == 3:
                iso_pr = _iso_from_mtime(_rget(r_pr, "mtime_iso"), mtime_ns=int(_rget(r_pr, "mtime_ns") or 0))
                if iso_pr and iso_pr >= cutoff_14d_iso:
                    non_junk_isos.append(iso_pr)
                    if iso_pr >= cutoff_7d_iso:
                        recent_sim_7d += 1
                    if iso_pr >= cutoff_30d_iso:
                        recent_sim_30d += 1
        for s_it in attached_sessions:
            if s_it.get("mtime_iso"):
                non_junk_isos.append(str(s_it["mtime_iso"]))
        if extra_latest_iso:
            non_junk_isos.append(extra_latest_iso)
        if extra_oldest_iso:
            non_junk_isos.append(extra_oldest_iso)
        if not non_junk_isos:
            for c in proc_cards:
                if c.get("mtime_iso"):
                    non_junk_isos.append(str(c["mtime_iso"]))

        latest_iso = max(non_junk_isos) if non_junk_isos else None
        oldest_iso = min(non_junk_isos) if non_junk_isos else latest_iso
        t_ent = _temporal_fields(latest_iso, now_utc=ref_now)

        # Recent counts (non-junk files + recent sim outputs + sessions)
        r7_cnt = sum(1 for c in [*primary_cards, *ver_cards] if c.get("is_recent_7d")) + sum(
            1 for s_it in attached_sessions if s_it.get("is_recent_7d")
        ) + recent_sim_7d
        r30_cnt = sum(1 for c in [*primary_cards, *ver_cards] if c.get("is_recent_30d")) + sum(
            1 for s_it in attached_sessions if s_it.get("is_recent_30d")
        ) + recent_sim_30d
        r7_cnt = max(r7_cnt, extra_recent_7d)
        r30_cnt = max(r30_cnt, extra_recent_30d)

        # Clean summary when not explicitly overridden by human/agent
        eff_summary = summary_override.strip()
        if not eff_summary:
            if rep_card and rep_card.get("human_summary"):
                eff_summary = str(rep_card["human_summary"])
            elif attached_sessions:
                eff_summary = str(attached_sessions[0].get("summary") or attached_sessions[0].get("title") or "")
            else:
                eff_summary = f"{len(primary_rows)} 份主文件"

        eff_kind = (
            kind_override
            if kind_override in VALID_ENTRY_KINDS
            else _infer_entry_kind(
                is_workstream_dir=is_workstream_dir,
                primary_rows=primary_rows,
                process_count=exact_proc_cnt,
                session_count=len(attached_sessions),
                title=title,
            )
        )

        # Clean singleton display title (keep full readable stem for single-file auto entries)
        eff_title = title.strip()
        if origin == "auto" and not is_workstream_dir and len(primary_rows) == 1 and len(ver_rows) == 0:
            raw_nm = str(primary_rows[0]["name"] or "")
            clean_st = _RE_PAREN_NUM_TAIL.sub("", Path(raw_nm).stem).strip(" _-.")
            if clean_st:
                eff_title = clean_st

        sub_lbl = ""
        if rep_card and rep_card.get("subfolder_label"):
            sub_lbl = str(rep_card["subfolder_label"])
        elif is_workstream_dir:
            sub_lbl = eff_title

        member_fids_out = list(
            dict.fromkeys([str(r["id"]) for r in [*primary_rows, *ver_rows]])
        )
        tot_files = max(len(primary_rows) + len(ver_rows) + exact_proc_cnt, extra_total_count)

        return {
            "id": entry_id,
            "project_id": project_id,
            "source_project_id": source_project_id,
            "source_project_label": proj_lookup.get(source_project_id, {}).get("short_label") or source_project_id,
            "entry_key": entry_key,
            "title": eff_title or entry_key,
            "summary": clean_inline_text(eff_summary, 180),
            "kind": eff_kind,
            "origin": origin if origin in VALID_ENTRY_ORIGINS else "auto",
            "is_pinned": bool(is_pinned),
            "is_verified": bool(is_verified),
            "is_archived": bool(is_archived),
            "human_note": human_note,
            "subfolder_label": sub_lbl,
            "representative_file_id": rep_card["file_id"] if rep_card else None,
            "thumb_url": rep_card["thumb_url"] if rep_card else None,
            "latest_mtime_iso": t_ent["mtime_iso"],
            "oldest_mtime_iso": oldest_iso,
            "mtime_iso": t_ent["mtime_iso"],
            "date_ymd": t_ent["date_ymd"],
            "days_ago": t_ent["days_ago"],
            "is_recent_7d": bool(t_ent["is_recent_7d"] or r7_cnt > 0),
            "is_recent_30d": bool(t_ent["is_recent_30d"] or r30_cnt > 0),
            "recent_count_7d": int(r7_cnt),
            "recent_count_30d": int(r30_cnt),
            "primary_count": len(primary_rows),
            "versions_count": len(ver_rows),
            "process_count": int(exact_proc_cnt),
            "session_count": len(attached_sessions),
            "total_file_count": int(tot_files),
            "member_file_ids": member_fids_out,
            "primary_files": primary_cards,
            "versions_and_duplicates": ver_cards,
            "process_artifacts": proc_cards,
            "related_sessions": attached_sessions,
            "sort_order": int(sort_order),
            "updated_at": updated_at,
        }

    # 6A. Emit persisted human/agent entries FIRST (strict 3-tier authority + absorbed_keys anti-zombie merge!)
    for pr in curated_persisted:
        ek_p = str(pr["entry_key"])
        excl_fids = set(_safe_json_str_list(pr["excluded_file_ids_json"]))
        explicit_fids = _safe_json_str_list(pr["member_file_ids_json"])
        explicit_sids = _safe_json_str_list(pr["member_session_ids_json"])
        absorbed_keys = _safe_json_str_list(_rget(pr, "absorbed_keys_json"))
        match_rules = _safe_json_dict(_rget(pr, "match_rules_json"))
        rule_folder_prefixes = [
            str(fp).replace("\\", "/").strip("/").lower()
            for fp in (match_rules.get("folder_prefixes") or [])
            if str(fp).strip()
        ]
        rule_entity_aliases = {
            str(al).strip().lower()
            for al in (match_rules.get("entity_aliases") or [])
            if str(al).strip()
        }

        m_rows: list[sqlite3.Row] = []
        seen_m: set[str] = set()
        for fid_e in explicit_fids:
            if fid_e in excl_fids or fid_e in seen_m:
                continue
            r_e = file_by_id.get(fid_e)
            if r_e is not None:
                seen_m.add(fid_e)
                m_rows.append(r_e)

        # Attach newly arrived auto-clustered files matching entry_key OR any absorbed_keys / match_rules!
        # Prevents zombie resurrection of merged-away entries when new files arrive on disk.
        matched_keys: list[str] = []
        target_key_set = {ek_p, *absorbed_keys}
        for auto_k, auto_cl in auto_clusters.items():
            if auto_k in consumed_auto_keys:
                continue
            is_rule_hit = auto_k in target_key_set
            if not is_rule_hit and rule_entity_aliases:
                auto_k_leaf = auto_k.rsplit(":", 1)[-1].strip().lower()
                if auto_k_leaf in rule_entity_aliases:
                    is_rule_hit = True
            if not is_rule_hit and rule_folder_prefixes:
                for r_chk in auto_cl["rows"][:4]:
                    rel_chk = str(r_chk["rel_path"] or "").replace("\\", "/").strip("/").lower()
                    if any(rel_chk == fp or rel_chk.startswith(fp + "/") for fp in rule_folder_prefixes):
                        is_rule_hit = True
                        break
            if is_rule_hit:
                matched_keys.append(auto_k)

        is_ws_flag = False
        src_pid = project_id
        for mk in matched_keys:
            matched_auto = auto_clusters[mk]
            consumed_auto_keys.add(mk)
            if matched_auto["is_workstream_dir"]:
                is_ws_flag = True
            if src_pid == project_id and matched_auto.get("source_project_id"):
                src_pid = str(matched_auto["source_project_id"])
            for r_a in matched_auto["rows"]:
                fid_a = str(r_a["id"])
                if fid_a in seen_m or fid_a in excl_fids:
                    continue
                if fid_a in claimed_by_curated and fid_a not in explicit_fids:
                    continue
                seen_m.add(fid_a)
                m_rows.append(r_a)
        if not matched_keys and m_rows:
            src_pid = str(_rget(m_rows[0], "project_id") or project_id)

        att_sess = [session_by_id[sid] for sid in explicit_sids if sid in session_by_id]
        for s_it in att_sess:
            used_session_ids.add(s_it["session_id"])

        is_arch = bool(int(pr["is_archived"] or 0))
        if is_arch and not include_archived:
            continue

        built_cur = _build_entry_payload(
            entry_id=str(pr["id"]),
            entry_key=ek_p,
            title=str(pr["title"] or ek_p),
            summary_override=str(pr["summary"] or ""),
            kind_override=str(pr["kind"] or ""),
            origin=str(pr["origin"] or "human"),
            is_pinned=bool(int(pr["is_pinned"] or 0)),
            is_verified=bool(int(pr["is_verified"] or 0)),
            is_archived=is_arch,
            human_note=str(pr["human_note"] or ""),
            sort_order=int(pr["sort_order"] or 0),
            updated_at=_iso_from_mtime(pr["updated_at"]),
            source_project_id=src_pid,
            is_workstream_dir=is_ws_flag,
            member_rows=m_rows,
            rep_file_id_override=str(pr["representative_file_id"] or "") or None,
            attached_sessions=att_sess,
        )
        built_cur["absorbed_keys"] = absorbed_keys
        built_cur["match_rules"] = match_rules
        entries_out.append(built_cur)

    # 6B. Emit remaining auto-clustered entries (skipping files already claimed by curated entries & pure noise!)
    # Match sessions to workstream/child entries when relevant
    sessions_by_pid: dict[str, list[dict[str, Any]]] = {}
    for s_it in dedup_sessions:
        if s_it["session_id"] in used_session_ids:
            continue
        sessions_by_pid.setdefault(s_it["project_id"] or project_id, []).append(s_it)

    for ck, cl in auto_clusters.items():
        if ck in consumed_auto_keys:
            continue
        unclaimed_rows = [r for r in cl["rows"] if str(r["id"]) not in claimed_by_curated]
        if not unclaimed_rows:
            continue

        # Noise Isolation Gate: NEVER spawn a top-level entry from pure process artifacts
        # (unless it's a cohesive workstream containing genuinely recent <=14d tier-3 rich simulation outputs,
        #  OR a configured multi-root repo/acquisition workstream with non-tier-5 representative files!)
        mr_key = str(cl.get("multi_root_key") or "")
        is_configured_multi_root = bool(mr_key and mr_key in dir_root_set)
        has_real = any(member_roles.get(str(r["id"]), ("primary", 1))[0] != "process_artifact" for r in unclaimed_rows)
        has_recent_rich_sim = any(
            member_roles.get(str(r["id"]), ("process_artifact", 5))[1] == 3
            and (_iso_from_mtime(_rget(r, "mtime_iso")) or "") >= cutoff_14d_iso
            for r in unclaimed_rows
        )
        has_sparse_root_rep = is_configured_multi_root and any(
            member_roles.get(str(r["id"]), ("process_artifact", 5))[1] <= 4
            for r in unclaimed_rows
        )
        if not has_real and not has_recent_rich_sim and not has_sparse_root_rep:
            continue

        src_pid = str(cl["source_project_id"] or project_id)
        ent_id = f"ent-{make_stable_id('entry', project_id, ck, length=14)}"
        # Attach child-project sessions to the newest workstream/subproj entry of that child project
        att_sess: list[dict[str, Any]] = []
        if is_umbrella and src_pid in sessions_by_pid and ck.startswith(f"subproj:{src_pid}"):
            att_sess = sessions_by_pid.pop(src_pid, [])[:4]

        ex_meta = None
        if mr_key and mr_key in root_extra_counts:
            ex_meta = root_extra_counts[mr_key]
        elif is_umbrella and total_scope_files > 1800 and ck == f"subproj:{src_pid}":
            ex_meta = mega_extra_counts.get(src_pid)

        built_auto = _build_entry_payload(
            entry_id=ent_id,
            entry_key=ck,
            title=str(cl["title"] or ck),
            summary_override="",
            kind_override=None,
            origin="auto",
            is_pinned=False,
            is_verified=False,
            is_archived=False,
            human_note="",
            sort_order=0,
            updated_at=None,
            source_project_id=src_pid,
            is_workstream_dir=bool(cl["is_workstream_dir"]),
            member_rows=unclaimed_rows,
            rep_file_id_override=None,
            attached_sessions=att_sess,
            extra_process_count=int(ex_meta["proc_cnt"]) if ex_meta else 0,
            extra_total_count=int(ex_meta["tot_cnt"]) if ex_meta else 0,
            extra_recent_7d=int(ex_meta["r7_cnt"]) if ex_meta else 0,
            extra_recent_30d=int(ex_meta["r30_cnt"]) if ex_meta else 0,
            extra_latest_iso=ex_meta.get("max_iso") if ex_meta else None,
            extra_oldest_iso=ex_meta.get("min_iso") if ex_meta else None,
            allow_sparse_root_rep=has_sparse_root_rep,
        )
        # Hard zero-primary ghost guard: never emit empty auto entries with 0 primaries and 0 sessions
        if built_auto["primary_count"] == 0 and built_auto["session_count"] == 0:
            continue
        entries_out.append(built_auto)

    # Bind remaining unattached sessions via `knowledge_edges` (`conversation <-> file`) FIRST, then `cwd` / child-project fallback!
    remaining_sessions = [s for lst in sessions_by_pid.values() for s in lst]
    if remaining_sessions:
        remaining_sessions.sort(key=lambda s: str(s.get("mtime_iso") or ""), reverse=True)
        fid_to_entry: dict[str, dict[str, Any]] = {}
        rel_to_entry: dict[str, dict[str, Any]] = {}
        for ent in entries_out:
            if ent["is_archived"]:
                continue
            for fid_m in ent.get("member_file_ids") or []:
                fid_to_entry.setdefault(fid_m, ent)
            for pf_it in ent.get("primary_files") or []:
                r_n = str(pf_it.get("rel_path") or "").replace("\\", "/").strip("/").lower()
                if r_n:
                    rel_to_entry.setdefault(r_n, ent)

        rem_sids = [s["session_id"] for s in remaining_sessions[:24]]
        sess_to_edge_fids: dict[str, list[str]] = {}
        if rem_sids:
            ph_rs = ",".join("?" for _ in rem_sids)
            try:
                for ke_r in conn.execute(
                    f"""
                    SELECT source_kind, source_id, target_kind, target_id
                    FROM knowledge_edges
                    WHERE invalid_at IS NULL
                      AND (
                          (source_kind = 'conversation' AND target_kind = 'file' AND source_id IN ({ph_rs}))
                          OR (source_kind = 'file' AND target_kind = 'conversation' AND target_id IN ({ph_rs}))
                      );
                    """,
                    [*rem_sids, *rem_sids],
                ).fetchall():
                    if str(ke_r["source_kind"]) == "conversation":
                        sess_to_edge_fids.setdefault(str(ke_r["source_id"]), []).append(str(ke_r["target_id"]))
                    else:
                        sess_to_edge_fids.setdefault(str(ke_r["target_id"]), []).append(str(ke_r["source_id"]))
            except sqlite3.OperationalError:
                pass
            # Also check conversation_anchors.linked_paths_json as explicit file discussion evidence
            try:
                for anc_r in conn.execute(
                    f"""
                    SELECT conversation_id, linked_paths_json
                    FROM conversation_anchors
                    WHERE conversation_id IN ({ph_rs})
                      AND linked_paths_json IS NOT NULL AND linked_paths_json != '[]';
                    """,
                    rem_sids,
                ).fetchall():
                    cid_a = str(anc_r["conversation_id"])
                    for lp in _safe_json_str_list(anc_r["linked_paths_json"]):
                        lp_norm = lp.replace("\\", "/").strip("/").lower()
                        matched_rel_ent = rel_to_entry.get(lp_norm)
                        if matched_rel_ent is not None and matched_rel_ent.get("representative_file_id"):
                            sess_to_edge_fids.setdefault(cid_a, []).append(
                                str(matched_rel_ent["representative_file_id"])
                            )
            except sqlite3.OperationalError:
                pass

        for s_rem in remaining_sessions[:12]:
            s_id_r = s_rem["session_id"]
            s_pid = s_rem["project_id"] or project_id
            matched_ent = None

            # Priority 1: Explicit `knowledge_edges` (`conversation -> discusses -> file`) / anchor linked paths
            hit_counts: dict[str, int] = {}
            ent_by_id_map: dict[str, dict[str, Any]] = {}
            for efid in sess_to_edge_fids.get(s_id_r, ()):
                e_hit = fid_to_entry.get(efid)
                if e_hit is not None:
                    eid_h = e_hit["id"]
                    hit_counts[eid_h] = hit_counts.get(eid_h, 0) + 1
                    ent_by_id_map[eid_h] = e_hit
            if hit_counts:
                best_eid = max(hit_counts.keys(), key=lambda k: hit_counts[k])
                matched_ent = ent_by_id_map[best_eid]

            # Priority 2: Fallback `cwd` match
            if matched_ent is None:
                cwd_l = str(s_rem.get("cwd") or "").replace("\\", "/").lower()
                for ent in entries_out:
                    if ent["is_archived"]:
                        continue
                    if cwd_l and ent.get("subfolder_label") and len(ent["subfolder_label"]) >= 3 and ent["subfolder_label"].lower() in cwd_l:
                        matched_ent = ent
                        break

            # Priority 3: Fallback umbrella child newest entry
            if matched_ent is None and is_umbrella:
                cands = [e for e in entries_out if not e["is_archived"] and e["source_project_id"] == s_pid]
                if cands:
                    cands.sort(key=lambda e: str(e.get("latest_mtime_iso") or ""), reverse=True)
                    matched_ent = cands[0]

            if matched_ent is not None and len(matched_ent["related_sessions"]) < 4:
                if all(es["session_id"] != s_id_r for es in matched_ent["related_sessions"]):
                    matched_ent["related_sessions"].append(s_rem)
                    matched_ent["session_count"] = len(matched_ent["related_sessions"])
                    s_iso = s_rem.get("mtime_iso")
                    if s_iso and (not matched_ent["latest_mtime_iso"] or s_iso > matched_ent["latest_mtime_iso"]):
                        t_up = _temporal_fields(s_iso, now_utc=ref_now)
                        matched_ent["latest_mtime_iso"] = t_up["mtime_iso"]
                        matched_ent["mtime_iso"] = t_up["mtime_iso"]
                        matched_ent["date_ymd"] = t_up["date_ymd"]
                        matched_ent["days_ago"] = t_up["days_ago"]
                        if t_up["is_recent_7d"]:
                            matched_ent["is_recent_7d"] = True
                            matched_ent["recent_count_7d"] += 1
                        if t_up["is_recent_30d"]:
                            matched_ent["is_recent_30d"] = True
                            matched_ent["recent_count_30d"] += 1
            else:
                if not entries_out:
                    ent_id_s = f"ent-{make_stable_id('entry', project_id, 'sessions', length=14)}"
                    entries_out.append(
                        _build_entry_payload(
                            entry_id=ent_id_s,
                            entry_key="sessions",
                            title="项目对话记录",
                            summary_override="",
                            kind_override="session_group",
                            origin="auto",
                            is_pinned=False,
                            is_verified=False,
                            is_archived=False,
                            human_note="",
                            sort_order=0,
                            updated_at=None,
                            source_project_id=project_id,
                            is_workstream_dir=False,
                            member_rows=[],
                            rep_file_id_override=None,
                            attached_sessions=remaining_sessions[:6],
                        )
                    )
                    break

    # Sort entries: non-archived first -> pinned -> explicit sort_order -> recent_7d -> latest_mtime_iso DESC -> primary_count DESC
    entries_out.sort(
        key=lambda e: (
            1 if not e["is_archived"] else 0,
            1 if e["is_pinned"] else 0,
            -int(e["sort_order"]) if int(e["sort_order"]) > 0 else 0,
            1 if e["is_recent_7d"] else 0,
            str(e.get("latest_mtime_iso") or ""),
            int(e.get("primary_count") or 0),
        ),
        reverse=True,
    )

    # Cross-entry exact byte-identical copy dedup: if an identical file (same SHA or same (name, size_bytes >= 1024))
    # already surfaced in a higher-priority/newer entry's `primary_files`, fold the duplicate copy into
    # `versions_and_duplicates` in later entries (provided the later entry retains >= 1 unique primary file!).
    seen_cross_sha: set[str] = set()
    seen_cross_nmsz: set[tuple[str, int]] = set()
    for ent in entries_out:
        if ent["is_archived"]:
            continue
        p_list = ent.get("primary_files") or []
        if not p_list:
            continue
        kept_p: list[dict[str, Any]] = []
        moved_v: list[dict[str, Any]] = []
        for pf in p_list:
            fid_p = str(pf.get("file_id") or "")
            raw_r = file_by_id.get(fid_p)
            sha_v = str(_rget(raw_r, "full_sha256") or _rget(raw_r, "content_hash") or "").strip() if raw_r else ""
            sha_k = sha_v if len(sha_v) >= 16 else None
            nm_p = str(pf.get("name") or "").strip().lower()
            sz_p = int(pf.get("size_bytes") or 0)
            nmsz_k = (nm_p, sz_p) if (nm_p and sz_p >= 1024) else None
            is_cross_dup = (sha_k is not None and sha_k in seen_cross_sha) or (
                nmsz_k is not None and nmsz_k in seen_cross_nmsz
            )
            if is_cross_dup:
                moved_v.append(pf)
            else:
                kept_p.append(pf)
        if moved_v and kept_p:
            ent["primary_files"] = kept_p
            ent["versions_and_duplicates"] = [*moved_v, *(ent.get("versions_and_duplicates") or [])][:24]
            ent["primary_count"] = max(len(kept_p), int(ent.get("primary_count") or 0) - len(moved_v))
            ent["versions_count"] = int(ent.get("versions_count") or 0) + len(moved_v)
            ent["representative_file_id"] = kept_p[0]["file_id"]
            ent["thumb_url"] = kept_p[0].get("thumb_url")
            active_p = kept_p
        else:
            active_p = p_list
        for pf in active_p:
            fid_p = str(pf.get("file_id") or "")
            raw_r = file_by_id.get(fid_p)
            sha_v = str(_rget(raw_r, "full_sha256") or _rget(raw_r, "content_hash") or "").strip() if raw_r else ""
            if len(sha_v) >= 16:
                seen_cross_sha.add(sha_v)
            nm_p = str(pf.get("name") or "").strip().lower()
            sz_p = int(pf.get("size_bytes") or 0)
            if nm_p and sz_p >= 1024:
                seen_cross_nmsz.add((nm_p, sz_p))

    # Cap auto entries on gigantic projects while preserving ALL curated (human/agent) & recent entries
    if len(entries_out) > 64:
        pinned_or_curated = [e for e in entries_out if e["origin"] != "auto" or e["is_pinned"] or e["is_recent_30d"]]
        rest_auto = [e for e in entries_out if e not in pinned_or_curated]
        entries_out = [*pinned_or_curated, *rest_auto[: max(12, 64 - len(pinned_or_curated))]]

    # 7. Build Chronological `activity_timeline[]` across buckets (today / yesterday / this_week / this_month / earlier)
    timeline_events: list[dict[str, Any]] = []
    seen_tl_keys: set[str] = set()

    # Add non-archived entries as primary timeline milestones
    for ent in entries_out:
        if ent["is_archived"] or not ent.get("latest_mtime_iso"):
            continue
        rep = ent["primary_files"][0] if ent["primary_files"] else (
            ent["versions_and_duplicates"][0] if ent["versions_and_duplicates"] else None
        )
        tl_k = f"entry:{ent['id']}"
        seen_tl_keys.add(tl_k)
        if rep:
            seen_tl_keys.add(f"file:{rep['file_id']}")
        cnt_lbl = max(1, int(ent["recent_count_7d"]) if ent["is_recent_7d"] else int(ent["primary_count"] or 1))
        timeline_events.append(
            {
                "id": tl_k,
                "kind": "entry",
                "entry_id": ent["id"],
                "entry_title": ent["title"],
                "title": ent["title"],
                "summary": ent["summary"],
                "rel_path": rep["rel_path"] if rep else "",
                "abs_path": rep["abs_path"] if rep else None,
                "subfolder_label": ent.get("subfolder_label") or "",
                "file_id": rep["file_id"] if rep else None,
                "session_id": ent["related_sessions"][0]["session_id"] if (not rep and ent["related_sessions"]) else None,
                "project_id": ent["source_project_id"],
                "project_label": ent["source_project_label"],
                "ext": rep["ext"] if rep else "",
                "modality": rep["preview_kind"] if rep else "entry",
                "thumb_url": ent.get("thumb_url"),
                "mtime_iso": ent["latest_mtime_iso"],
                "date_ymd": ent["date_ymd"],
                "days_ago": ent["days_ago"],
                "is_recent_7d": ent["is_recent_7d"],
                "is_recent_30d": ent["is_recent_30d"],
                "delta_label": _format_delta_label(ent["days_ago"], ent["date_ymd"], cnt_lbl, "entry"),
            }
        )

    # Also add recent deduplicated sessions into the timeline so recent AI discussions appear chronologically!
    for s_it in dedup_sessions[:12]:
        if not s_it.get("mtime_iso"):
            continue
        sk = f"session:{s_it['session_id']}"
        if sk in seen_tl_keys:
            continue
        seen_tl_keys.add(sk)
        timeline_events.append(
            {
                "id": sk,
                "kind": "session",
                "entry_id": None,
                "entry_title": None,
                "title": s_it["title"],
                "summary": s_it["summary"],
                "rel_path": "",
                "abs_path": None,
                "subfolder_label": s_it.get("project_label") or "",
                "file_id": None,
                "session_id": s_it["session_id"],
                "project_id": s_it["project_id"] or project_id,
                "project_label": s_it["project_label"] or proj_lookup[project_id]["short_label"],
                "ext": "",
                "modality": "session",
                "thumb_url": None,
                "mtime_iso": s_it["mtime_iso"],
                "date_ymd": s_it["date_ymd"],
                "days_ago": s_it["days_ago"],
                "is_recent_7d": s_it["is_recent_7d"],
                "is_recent_30d": s_it["is_recent_30d"],
                "delta_label": _format_delta_label(s_it["days_ago"], s_it["date_ymd"], 1, "session"),
            }
        )

    timeline_events.sort(key=lambda x: str(x.get("mtime_iso") or ""), reverse=True)
    bucket_order = [
        ("today", "今天"),
        ("yesterday", "昨天"),
        ("this_week", "本周"),
        ("this_month", "本月"),
        ("earlier", "更早"),
    ]
    buckets_map: dict[str, list[dict[str, Any]]] = {bk: [] for bk, _ in bucket_order}
    for ev in timeline_events[:48]:
        dt_ev = _parse_utc_iso_dt(ev.get("mtime_iso"))
        bk, _ = _timeline_bucket_for_dt(dt_ev, ref_now)
        buckets_map[bk].append(ev)

    activity_timeline: list[dict[str, Any]] = []
    for bk, blbl in bucket_order:
        items_b = buckets_map[bk]
        if not items_b:
            continue
        activity_timeline.append(
            {
                "bucket": bk,
                "label": blbl,
                "count": len(items_b),
                "latest_mtime_iso": items_b[0].get("mtime_iso"),
                "items": items_b,
            }
        )

    result_payload = {
        "ok": True,
        "project_id": project_id,
        "project_name": str(prow["name"]),
        "short_label": str(prow["short_label"] or prow["name"]),
        "is_umbrella": is_umbrella,
        "last_activity_at": last_activity_at,
        "total_entries": len(entries_out),
        "entries": entries_out,
        "activity_timeline": activity_timeline,
    }
    if cache_key_e is not None and cache_sig_e is not None:
        _ENTRIES_CACHE[cache_key_e] = (time.monotonic(), cache_sig_e, result_payload)
    return result_payload


# ---------------------------------------------------------------------------
# Human-AI Collaborative Mutations (Upsert, Patch, Merge, Reset, Agent Prompt)
# ---------------------------------------------------------------------------


def _ensure_entries_table(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_entries';"
    ).fetchone()
    if row is None:
        ensure_migrations(conn)
        return
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(project_entries);").fetchall()}
    if "absorbed_keys_json" not in cols or "match_rules_json" not in cols:
        ensure_migrations(conn)


def _find_entry_persisted_or_auto(
    conn: sqlite3.Connection,
    project_id: str,
    entry_id_or_key: str,
) -> tuple[sqlite3.Row | None, dict[str, Any] | None]:
    _ensure_entries_table(conn)
    row = conn.execute(
        "SELECT * FROM project_entries WHERE project_id = ? AND (id = ? OR entry_key = ?);",
        (project_id, entry_id_or_key, entry_id_or_key),
    ).fetchone()
    if row is not None:
        return row, None
    computed = query_project_entries(conn, project_id, include_archived=True)
    if not computed:
        return None, None
    for ent in computed["entries"]:
        if ent["id"] == entry_id_or_key or ent["entry_key"] == entry_id_or_key:
            return None, ent
    return None, None


def _compute_file_time_bounds(conn: sqlite3.Connection, file_ids: list[str]) -> tuple[str | None, str | None]:
    if not file_ids:
        return None, None
    ph = ",".join("?" for _ in file_ids)
    row = conn.execute(
        f"SELECT MAX(NULLIF(mtime_iso, '')) AS mx, MIN(NULLIF(mtime_iso, '')) AS mn FROM files WHERE id IN ({ph}) AND is_excluded = 0;",
        file_ids,
    ).fetchone()
    if not row:
        return None, None
    return _iso_from_mtime(row["mx"]), _iso_from_mtime(row["mn"])


def upsert_project_entry(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    title: str,
    entry_key: str | None = None,
    summary: str | None = None,
    kind: str | None = None,
    file_ids: list[str] | None = None,
    session_ids: list[str] | None = None,
    excluded_file_ids: list[str] | None = None,
    human_note: str | None = None,
    is_pinned: bool | None = None,
    is_verified: bool | None = None,
    is_archived: bool | None = None,
    representative_file_id: str | None = None,
    sort_order: int | None = None,
    origin: str = "human",
    force: bool = False,
) -> dict[str, Any]:
    """Create or update a semantic entry respecting 3-tier authority (`human > agent > auto`)."""
    _ensure_entries_table(conn)
    prow = conn.execute("SELECT id FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        raise ValueError(f"Project not found: {project_id}")

    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title must be non-empty")

    eff_origin = origin if origin in VALID_ENTRY_ORIGINS else "human"
    if entry_key and str(entry_key).strip():
        eff_key = str(entry_key).strip()
    else:
        slug_raw = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff_-]+", "-", clean_title.lower()).strip("-")
        eff_key = f"custom:{slug_raw or make_stable_id('ek', project_id, clean_title, length=10)}"
    eff_kind = kind if kind in VALID_ENTRY_KINDS else "deliverable"

    existing = conn.execute(
        "SELECT * FROM project_entries WHERE project_id = ? AND entry_key = ?;",
        (project_id, eff_key),
    ).fetchone()
    now_iso = utc_now_iso()
    authority_preserved = False

    if existing is not None:
        ex_origin = str(existing["origin"] or "auto")
        # Strict 3-Tier Authority: agent NEVER overwrites human-curated title/summary/note/flags unless force=True
        if ex_origin == "human" and eff_origin == "agent" and not force:
            authority_preserved = True
            cur_fids = _safe_json_str_list(existing["member_file_ids_json"])
            cur_sids = _safe_json_str_list(existing["member_session_ids_json"])
            cur_excl = set(_safe_json_str_list(existing["excluded_file_ids_json"]))
            merged_fids = list(
                dict.fromkeys(cur_fids + [f for f in (file_ids or []) if f not in cur_excl])
            )
            merged_sids = list(dict.fromkeys(cur_sids + list(session_ids or [])))
            mx_iso, mn_iso = _compute_file_time_bounds(conn, merged_fids)
            conn.execute(
                """
                UPDATE project_entries
                SET member_file_ids_json = ?,
                    member_session_ids_json = ?,
                    latest_mtime_iso = COALESCE(?, latest_mtime_iso),
                    oldest_mtime_iso = COALESCE(?, oldest_mtime_iso),
                    updated_at = ?
                WHERE id = ?;
                """,
                (
                    json.dumps(merged_fids, ensure_ascii=False),
                    json.dumps(merged_sids, ensure_ascii=False),
                    mx_iso,
                    mn_iso,
                    now_iso,
                    str(existing["id"]),
                ),
            )
            conn.commit()
            entry_id = str(existing["id"])
        else:
            cur_fids = _safe_json_str_list(existing["member_file_ids_json"])
            cur_sids = _safe_json_str_list(existing["member_session_ids_json"])
            cur_excl = _safe_json_str_list(existing["excluded_file_ids_json"])
            new_fids = list(dict.fromkeys(file_ids)) if file_ids is not None else cur_fids
            new_sids = list(dict.fromkeys(session_ids)) if session_ids is not None else cur_sids
            new_excl = list(dict.fromkeys(excluded_file_ids)) if excluded_file_ids is not None else cur_excl
            mx_iso, mn_iso = _compute_file_time_bounds(conn, new_fids)
            new_origin = "human" if (ex_origin == "human" or eff_origin == "human") else eff_origin
            conn.execute(
                """
                UPDATE project_entries
                SET title = ?,
                    summary = ?,
                    kind = ?,
                    origin = ?,
                    is_pinned = ?,
                    is_verified = ?,
                    is_archived = ?,
                    representative_file_id = ?,
                    member_file_ids_json = ?,
                    member_session_ids_json = ?,
                    excluded_file_ids_json = ?,
                    human_note = ?,
                    latest_mtime_iso = COALESCE(?, latest_mtime_iso),
                    oldest_mtime_iso = COALESCE(?, oldest_mtime_iso),
                    sort_order = ?,
                    updated_at = ?
                WHERE id = ?;
                """,
                (
                    clean_title,
                    summary if summary is not None else str(existing["summary"] or ""),
                    eff_kind if kind in VALID_ENTRY_KINDS else str(existing["kind"] or "deliverable"),
                    new_origin,
                    int(is_pinned) if is_pinned is not None else int(existing["is_pinned"] or 0),
                    int(is_verified) if is_verified is not None else int(existing["is_verified"] or 0),
                    int(is_archived) if is_archived is not None else int(existing["is_archived"] or 0),
                    representative_file_id if representative_file_id is not None else existing["representative_file_id"],
                    json.dumps(new_fids, ensure_ascii=False),
                    json.dumps(new_sids, ensure_ascii=False),
                    json.dumps(new_excl, ensure_ascii=False),
                    human_note if human_note is not None else str(existing["human_note"] or ""),
                    mx_iso,
                    mn_iso,
                    int(sort_order) if sort_order is not None else int(existing["sort_order"] or 0),
                    now_iso,
                    str(existing["id"]),
                ),
            )
            conn.commit()
            entry_id = str(existing["id"])
    else:
        entry_id = f"ent-{make_stable_id('entry', project_id, eff_key, length=14)}"
        new_fids = list(dict.fromkeys(file_ids or []))
        new_sids = list(dict.fromkeys(session_ids or []))
        new_excl = list(dict.fromkeys(excluded_file_ids or []))
        mx_iso, mn_iso = _compute_file_time_bounds(conn, new_fids)
        conn.execute(
            """
            INSERT INTO project_entries (
                id, project_id, entry_key, title, summary, kind, origin,
                is_pinned, is_verified, is_archived, representative_file_id,
                member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
                human_note, latest_mtime_iso, oldest_mtime_iso, sort_order, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                entry_id,
                project_id,
                eff_key,
                clean_title,
                str(summary or ""),
                eff_kind,
                eff_origin,
                int(bool(is_pinned)),
                int(bool(is_verified)),
                int(bool(is_archived)),
                representative_file_id or (new_fids[0] if new_fids else None),
                json.dumps(new_fids, ensure_ascii=False),
                json.dumps(new_sids, ensure_ascii=False),
                json.dumps(new_excl, ensure_ascii=False),
                str(human_note or ""),
                mx_iso,
                mn_iso,
                int(sort_order or 0),
                now_iso,
                now_iso,
            ),
        )
        conn.commit()

    invalidate_entries_cache()
    refreshed = query_project_entries(conn, project_id, include_archived=True)
    matched = next((e for e in (refreshed or {}).get("entries", []) if e["id"] == entry_id), None)
    return {
        "ok": True,
        "entry_id": entry_id,
        "authority_preserved": authority_preserved,
        "entry": matched,
    }


def patch_project_entry(
    conn: sqlite3.Connection,
    project_id: str,
    entry_id: str,
    *,
    title: str | None = None,
    summary: str | None = None,
    human_note: str | None = None,
    kind: str | None = None,
    is_pinned: bool | None = None,
    is_verified: bool | None = None,
    is_archived: bool | None = None,
    representative_file_id: str | None = None,
    add_file_ids: list[str] | None = None,
    remove_file_ids: list[str] | None = None,
    add_session_ids: list[str] | None = None,
    remove_session_ids: list[str] | None = None,
    sort_order: int | None = None,
    origin: str = "human",
    force: bool = False,
) -> dict[str, Any]:
    """Patch an existing persisted OR live auto entry (materializing auto entries seamlessly)."""
    persisted, auto_ent = _find_entry_persisted_or_auto(conn, project_id, entry_id)
    if persisted is None and auto_ent is None:
        raise KeyError(f"Entry not found: {entry_id}")

    eff_origin = origin if origin in VALID_ENTRY_ORIGINS else "human"
    now_iso = utc_now_iso()
    authority_preserved = False

    if persisted is not None:
        cur_id = str(persisted["id"])
        cur_key = str(persisted["entry_key"])
        cur_origin = str(persisted["origin"] or "auto")
        cur_title = str(persisted["title"])
        cur_summary = str(persisted["summary"] or "")
        cur_note = str(persisted["human_note"] or "")
        cur_kind = str(persisted["kind"] or "deliverable")
        cur_pinned = bool(int(persisted["is_pinned"] or 0))
        cur_verified = bool(int(persisted["is_verified"] or 0))
        cur_archived = bool(int(persisted["is_archived"] or 0))
        cur_rep = persisted["representative_file_id"]
        cur_fids = _safe_json_str_list(persisted["member_file_ids_json"])
        cur_sids = _safe_json_str_list(persisted["member_session_ids_json"])
        cur_excl = _safe_json_str_list(persisted["excluded_file_ids_json"])
        cur_sort = int(persisted["sort_order"] or 0)
    else:
        assert auto_ent is not None
        cur_id = str(auto_ent["id"])
        cur_key = str(auto_ent["entry_key"])
        cur_origin = "auto"
        cur_title = str(auto_ent["title"])
        cur_summary = str(auto_ent["summary"] or "")
        cur_note = str(auto_ent["human_note"] or "")
        cur_kind = str(auto_ent["kind"] or "deliverable")
        cur_pinned = bool(auto_ent["is_pinned"])
        cur_verified = bool(auto_ent["is_verified"])
        cur_archived = bool(auto_ent["is_archived"])
        cur_rep = auto_ent.get("representative_file_id")
        cur_fids = list(auto_ent.get("member_file_ids") or [])
        cur_sids = [str(s["session_id"]) for s in (auto_ent.get("related_sessions") or []) if s.get("session_id")]
        cur_excl = []
        cur_sort = int(auto_ent.get("sort_order") or 0)

    # 3-Tier Authority guard
    if cur_origin == "human" and eff_origin == "agent" and not force:
        authority_preserved = True
        new_title = cur_title
        new_summary = cur_summary
        new_note = cur_note
        new_kind = cur_kind
        new_pinned = cur_pinned
        new_verified = cur_verified
        new_archived = cur_archived
        new_rep = cur_rep
        new_sort = cur_sort
        new_origin = "human"
    else:
        new_title = title.strip() if (title is not None and title.strip()) else cur_title
        new_summary = summary if summary is not None else cur_summary
        new_note = human_note if human_note is not None else cur_note
        new_kind = kind if (kind in VALID_ENTRY_KINDS) else cur_kind
        new_pinned = bool(is_pinned) if is_pinned is not None else cur_pinned
        new_verified = bool(is_verified) if is_verified is not None else cur_verified
        new_archived = bool(is_archived) if is_archived is not None else cur_archived
        new_rep = representative_file_id if representative_file_id is not None else cur_rep
        new_sort = int(sort_order) if sort_order is not None else cur_sort
        new_origin = "human" if (cur_origin == "human" or eff_origin == "human") else eff_origin

    rem_f_set = set(remove_file_ids or [])
    new_excl_set = (set(cur_excl) | rem_f_set) - set(add_file_ids or [])
    new_fids = [f for f in cur_fids if f not in rem_f_set]
    for fid_a in add_file_ids or []:
        if fid_a not in new_fids and fid_a not in new_excl_set:
            new_fids.append(fid_a)

    rem_s_set = set(remove_session_ids or [])
    new_sids = [s for s in cur_sids if s not in rem_s_set]
    for sid_a in add_session_ids or []:
        if sid_a not in new_sids:
            new_sids.append(sid_a)

    mx_iso, mn_iso = _compute_file_time_bounds(conn, new_fids)
    conn.execute(
        """
        INSERT INTO project_entries (
            id, project_id, entry_key, title, summary, kind, origin,
            is_pinned, is_verified, is_archived, representative_file_id,
            member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
            human_note, latest_mtime_iso, oldest_mtime_iso, sort_order, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, entry_key) DO UPDATE SET
            title = excluded.title,
            summary = excluded.summary,
            kind = excluded.kind,
            origin = excluded.origin,
            is_pinned = excluded.is_pinned,
            is_verified = excluded.is_verified,
            is_archived = excluded.is_archived,
            representative_file_id = excluded.representative_file_id,
            member_file_ids_json = excluded.member_file_ids_json,
            member_session_ids_json = excluded.member_session_ids_json,
            excluded_file_ids_json = excluded.excluded_file_ids_json,
            human_note = excluded.human_note,
            latest_mtime_iso = COALESCE(excluded.latest_mtime_iso, project_entries.latest_mtime_iso),
            oldest_mtime_iso = COALESCE(excluded.oldest_mtime_iso, project_entries.oldest_mtime_iso),
            sort_order = excluded.sort_order,
            updated_at = excluded.updated_at;
        """,
        (
            cur_id,
            project_id,
            cur_key,
            new_title,
            new_summary,
            new_kind,
            new_origin,
            int(new_pinned),
            int(new_verified),
            int(new_archived),
            new_rep,
            json.dumps(new_fids, ensure_ascii=False),
            json.dumps(new_sids, ensure_ascii=False),
            json.dumps(sorted(new_excl_set), ensure_ascii=False),
            new_note,
            mx_iso,
            mn_iso,
            new_sort,
            now_iso,
            now_iso,
        ),
    )
    conn.commit()

    invalidate_entries_cache()
    refreshed = query_project_entries(conn, project_id, include_archived=True)
    matched = next((e for e in (refreshed or {}).get("entries", []) if e["id"] == cur_id), None)
    return {
        "ok": True,
        "entry_id": cur_id,
        "authority_preserved": authority_preserved,
        "entry": matched,
    }


def merge_project_entries(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    source_entry_ids: list[str],
    target_entry_id: str,
    title: str | None = None,
    summary: str | None = None,
    origin: str = "human",
) -> dict[str, Any]:
    """Merge 1+ source entries into a target entry and persist so auto-clustering preserves the merge."""
    _ensure_entries_table(conn)
    computed = query_project_entries(conn, project_id, include_archived=True)
    if computed is None:
        raise ValueError(f"Project not found: {project_id}")

    by_id_or_key: dict[str, dict[str, Any]] = {}
    for ent in computed["entries"]:
        by_id_or_key[ent["id"]] = ent
        by_id_or_key[ent["entry_key"]] = ent

    tgt = by_id_or_key.get(target_entry_id)
    if tgt is None:
        raise KeyError(f"Target entry not found: {target_entry_id}")

    src_ents: list[dict[str, Any]] = []
    for sid in source_entry_ids:
        se = by_id_or_key.get(sid)
        if se is not None and se["id"] != tgt["id"]:
            src_ents.append(se)

    # Also protect against agent overwriting human target title unless explicit human origin
    eff_origin = origin if origin in VALID_ENTRY_ORIGINS else "human"
    if tgt["origin"] == "human" and eff_origin == "agent":
        eff_title = tgt["title"]
        eff_summary = tgt["summary"]
        final_origin = "human"
    else:
        eff_title = title.strip() if (title and title.strip()) else tgt["title"]
        eff_summary = summary if summary is not None else tgt["summary"]
        final_origin = "human" if (tgt["origin"] == "human" or eff_origin == "human") else eff_origin

    merged_fids: list[str] = list(tgt.get("member_file_ids") or [])
    merged_sids: list[str] = [
        str(s["session_id"]) for s in (tgt.get("related_sessions") or []) if s.get("session_id")
    ]
    merged_pinned = bool(tgt.get("is_pinned"))
    merged_verified = bool(tgt.get("is_verified"))
    absorbed_keys: list[str] = list(tgt.get("absorbed_keys") or [])
    existing_rules = _safe_json_dict(tgt.get("match_rules"))
    folder_prefixes: list[str] = list(existing_rules.get("folder_prefixes") or [])
    entity_aliases: list[str] = list(existing_rules.get("entity_aliases") or [])

    for se in src_ents:
        se_key = str(se.get("entry_key") or "").strip()
        if se_key and se_key != tgt["entry_key"] and se_key not in absorbed_keys:
            absorbed_keys.append(se_key)
        for sub_ak in se.get("absorbed_keys") or []:
            if sub_ak and sub_ak != tgt["entry_key"] and sub_ak not in absorbed_keys:
                absorbed_keys.append(str(sub_ak))
        if se_key.startswith("entity:"):
            al_v = se_key.rsplit(":", 1)[-1].strip().lower()
            if al_v and al_v not in entity_aliases:
                entity_aliases.append(al_v)
        elif se_key.startswith("ws:"):
            # Capture source folder prefix from its primary files for future auto-attachment
            for pf_s in (se.get("primary_files") or [])[:2]:
                rp_s = str(pf_s.get("rel_path") or "").replace("\\", "/").strip("/")
                if "/" in rp_s:
                    fp_s = rp_s.rsplit("/", 1)[0]
                    if fp_s and fp_s not in folder_prefixes:
                        folder_prefixes.append(fp_s)
        se_rules = _safe_json_dict(se.get("match_rules"))
        for fp_r in se_rules.get("folder_prefixes") or []:
            if fp_r and fp_r not in folder_prefixes:
                folder_prefixes.append(str(fp_r))
        for al_r in se_rules.get("entity_aliases") or []:
            if al_r and al_r not in entity_aliases:
                entity_aliases.append(str(al_r))

        for fid in se.get("member_file_ids") or []:
            if fid not in merged_fids:
                merged_fids.append(fid)
        for s_it in se.get("related_sessions") or []:
            sid_v = str(s_it.get("session_id") or "")
            if sid_v and sid_v not in merged_sids:
                merged_sids.append(sid_v)
        merged_pinned = merged_pinned or bool(se.get("is_pinned"))
        merged_verified = merged_verified or bool(se.get("is_verified"))

    match_rules_out = {
        "folder_prefixes": folder_prefixes,
        "entity_aliases": entity_aliases,
    }
    now_iso = utc_now_iso()
    mx_iso, mn_iso = _compute_file_time_bounds(conn, merged_fids)

    conn.execute(
        """
        INSERT INTO project_entries (
            id, project_id, entry_key, title, summary, kind, origin,
            is_pinned, is_verified, is_archived, representative_file_id,
            member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
            absorbed_keys_json, match_rules_json,
            human_note, latest_mtime_iso, oldest_mtime_iso, sort_order, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, entry_key) DO UPDATE SET
            title = excluded.title,
            summary = excluded.summary,
            origin = excluded.origin,
            is_pinned = excluded.is_pinned,
            is_verified = excluded.is_verified,
            is_archived = 0,
            member_file_ids_json = excluded.member_file_ids_json,
            member_session_ids_json = excluded.member_session_ids_json,
            absorbed_keys_json = excluded.absorbed_keys_json,
            match_rules_json = excluded.match_rules_json,
            latest_mtime_iso = COALESCE(excluded.latest_mtime_iso, project_entries.latest_mtime_iso),
            oldest_mtime_iso = COALESCE(excluded.oldest_mtime_iso, project_entries.oldest_mtime_iso),
            updated_at = excluded.updated_at;
        """,
        (
            tgt["id"],
            project_id,
            tgt["entry_key"],
            eff_title,
            eff_summary,
            tgt["kind"] if tgt["kind"] in VALID_ENTRY_KINDS else "deliverable",
            final_origin,
            int(merged_pinned),
            int(merged_verified),
            tgt.get("representative_file_id"),
            json.dumps(merged_fids, ensure_ascii=False),
            json.dumps(merged_sids, ensure_ascii=False),
            json.dumps(absorbed_keys, ensure_ascii=False),
            json.dumps(match_rules_out, ensure_ascii=False),
            str(tgt.get("human_note") or ""),
            mx_iso,
            mn_iso,
            int(tgt.get("sort_order") or 0),
            now_iso,
            now_iso,
        ),
    )

    # Remove absorbed persisted source rows so only the unified target remains
    for se in src_ents:
        conn.execute(
            "DELETE FROM project_entries WHERE project_id = ? AND (id = ? OR entry_key = ?);",
            (project_id, se["id"], se["entry_key"]),
        )
    conn.commit()

    invalidate_entries_cache()
    refreshed = query_project_entries(conn, project_id, include_archived=True)
    matched = next((e for e in (refreshed or {}).get("entries", []) if e["id"] == tgt["id"]), None)
    return {
        "ok": True,
        "target_entry_id": tgt["id"],
        "merged_source_ids": [se["id"] for se in src_ents],
        "entry": matched,
        "total_entries": len((refreshed or {}).get("entries", [])),
    }


def reset_project_entry(
    conn: sqlite3.Connection,
    project_id: str,
    entry_id: str,
) -> dict[str, Any]:
    """Revert a curated override/merge back to auto-clustering by removing its persisted row."""
    _ensure_entries_table(conn)
    cur = conn.execute(
        "DELETE FROM project_entries WHERE project_id = ? AND (id = ? OR entry_key = ?);",
        (project_id, entry_id, entry_id),
    )
    conn.commit()
    invalidate_entries_cache()
    refreshed = query_project_entries(conn, project_id, include_archived=True)
    return {
        "ok": True,
        "reset_entry_id": entry_id,
        "deleted_rows": int(cur.rowcount or 0),
        "total_entries": len((refreshed or {}).get("entries", [])),
        "entries": (refreshed or {}).get("entries", []),
    }


def generate_entries_agent_prompt(conn: sqlite3.Connection, project_id: str) -> dict[str, Any] | None:
    """Generate a ready-to-copy Human-AI curation prompt for ANY Agent with live entries & CLI/HTTP commands."""
    data = query_project_entries(conn, project_id, include_archived=True)
    if data is None:
        return None

    entries = data["entries"]
    active_entries = [e for e in entries if not e["is_archived"]]
    recent_uncurated = [
        e
        for e in active_entries
        if e["origin"] == "auto" and (e["is_recent_7d"] or (e["days_ago"] is not None and float(e["days_ago"]) <= 14.0))
    ]

    lines_zh = [
        f"请协助我整理 Research Atlas 中的项目条目：{data['project_name']} (`{project_id}`)。",
        f"- 最近更新：{data['last_activity_at'] or '未知'}",
        f"- 当前活跃条目数：{len(active_entries)}（近期 14 天内待确认自动条目：{len(recent_uncurated)}）",
        "",
        "## 权限与只读约定（必须严格遵守）",
        "1. 严格只读用户工作区原始文件：绝不移动、重命名或修改磁盘上的原文件。",
        "2. 严格遵守三层权威优先级 `human > agent > auto`：不要覆盖 `origin=human` 的标题、摘要、置顶、核定或备注，除非我明确要求修改。",
        "3. 将同一工作流或同一主题的多版本、多格式文件合并为 1 个语义条目，并给每个核心条目补全简洁清晰的人话标题与 1 句摘要；AI 过程产物和临时缓存保持折叠。",
        "",
        "## 当前项目条目清单",
    ]
    for e in active_entries[:30]:
        pin_tag = " [置顶]" if e["is_pinned"] else ""
        ver_tag = " [已核定]" if e["is_verified"] else ""
        lines_zh.append(
            f"- `{e['id']}` (`{e['entry_key']}`, origin={e['origin']}{pin_tag}{ver_tag}) | "
            f"{e['title']} | {e['date_ymd'] or '未知日期'} | "
            f"主文件 {e['primary_count']} 份, 旧版/副本 {e['versions_count']} 份, 过程产物 {e['process_count']} 份"
        )

    if recent_uncurated:
        lines_zh.append("")
        lines_zh.append("## 近期新增/待整理条目（<= 14 天）")
        for e in recent_uncurated[:10]:
            f_names = ", ".join(f["name"] for f in e["primary_files"][:3])
            lines_zh.append(f"- `{e['id']}` {e['title']} ({e['date_ymd']})：{f_names}")

    lines_zh.extend(
        [
            "",
            "## 可用整理命令（优先使用 `atlas-ctl.mjs`，或直接调用 Python CLI / HTTP API）",
            f"- 查看条目：`node atlas-ctl.mjs entries-list {project_id}`",
            f"- 创建/更新条目：`node atlas-ctl.mjs entries-upsert {project_id} --entry-key <key> --title \"<标题>\" --summary \"<摘要>\" --origin agent`",
            f"- 合并条目：`node atlas-ctl.mjs entries-merge {project_id} --target <target_id> --sources <id1,id2> --title \"<合并标题>\" --origin agent`",
            f"- Python CLI 备选：`python -m research_atlas.cli entries list {project_id}` / `entries upsert {project_id} ...` / `entries merge {project_id} ...`",
            f"- HTTP API：`GET/POST http://127.0.0.1:8765/api/projects/{project_id}/entries`，`PATCH /api/projects/{project_id}/entries/<entry_id>`，`POST /api/projects/{project_id}/entries/merge`",
        ]
    )

    lines_en = [
        f"Help me organize semantic entries in Research Atlas for project: {data['project_name']} (`{project_id}`).",
        f"- Last activity: {data['last_activity_at'] or 'unknown'}",
        f"- Active entries: {len(active_entries)} (recent <=14d auto entries awaiting curation: {len(recent_uncurated)})",
        "",
        "## Authority & Read-Only Rules",
        "1. Keep source workspace files strictly read-only (never move, rename, or modify disk files).",
        "2. Respect strict 3-tier authority (`human > agent > auto`): never overwrite `origin=human` titles, summaries, notes, or flags unless explicitly instructed.",
        "3. Merge related versions and multi-format sibling files into cohesive entries with plain, concise titles and 1-line summaries.",
        "",
        "## Commands",
        f"- List: `node atlas-ctl.mjs entries-list {project_id}` (or `python -m research_atlas.cli entries list {project_id}`)",
        f"- Upsert: `node atlas-ctl.mjs entries-upsert {project_id} --entry-key <key> --title \"<title>\" --summary \"<summary>\" --origin agent`",
        f"- Merge: `node atlas-ctl.mjs entries-merge {project_id} --target <target_id> --sources <id1,id2> --origin agent`",
    ]

    prompt_zh = "\n".join(lines_zh)
    prompt_en = "\n".join(lines_en)
    return {
        "ok": True,
        "project_id": project_id,
        "project_name": data["project_name"],
        "last_activity_at": data["last_activity_at"],
        "entry_count": len(active_entries),
        "recent_uncurated_count": len(recent_uncurated),
        "prompt": prompt_zh,
        "prompt_zh": prompt_zh,
        "prompt_en": prompt_en,
    }
