"""Research Atlas Apps Hub (`应用` directory backend):

1. Project Web Apps Engine — persistent multi-source discovery (configured workspaces,
   Antigravity Desktop/CLI brain artifacts, Codex visualizations, and filtered scratch apps),
   strictly read-only on source files, with exact SHA-256 deduplication, multi-version card
   stacking, project palette/shape identity, source-conversation provenance, plain-Chinese
   auto-tagging & summaries, human-AI curation overrides, and headless preview thumbnails.
2. Compute Ops Console & Multi-Job Hardware Broker — reads optional `lan-compute` state,
   local/remote hardware telemetry, live Dask Scheduler TCP health, core utilization,
   running tasks, ETA watchdog alerts, recent completed runs, dispatch logs, handoff
   runbooks/summaries, and live atomic hardware lease arbitration (`compute_broker.py`).
3. Live Multi-Agent Sessions Monitor — monitors real-time activity across Antigravity GUI,
   Subagents, Antigravity CLI (`agy`), and Codex, enriched with active held compute jobs and
   hardware leases.
"""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
import socket
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from . import config as _cfg
from .config import (
    ANTIGRAVITY_CLI_HOME,
    ANTIGRAVITY_HOME,
    CODEX_HOME,
    DEFAULT_CORPUS_ROOT,
    DEFAULT_CORPUS_WORKSPACE_ID,
    SKIP_DIR_NAMES,
    SKIP_DIR_PREFIXES,
    is_path_under_roots,
    is_privacy_excluded,
    is_reparse_point,
    is_vendored_skip_dir,
    normalize_posix_rel,
    should_skip_filename,
    strip_win_extended_prefix,
)
from .extractors import tokenize_bilingual
from .compute_broker import (
    get_active_jobs_by_session,
    get_broker_state,
    is_compute_ops_enabled,
    load_compute_profile,
)
from .guides_store import list_archive_guides
from .schema import ensure_migrations, upsert_search_doc, utc_now_iso
from .taxonomy import get_taxonomy_rules
from .webapp_previews import (
    APP_PREVIEWS_DIR,
    classify_html_document,
    detect_headless_browser,
    get_preview_worker,
    is_cached_preview_blank,
    is_excluded_webapp_path,
    prepare_renderable_html,
    preview_cache_path,
)

LAN_COMPUTE_CACHE_DIR = Path.home() / ".gemini" / "cache" / "lan-compute"
CODEX_SUPERVISOR_CACHE_DIR = Path.home() / ".gemini" / "cache" / "codex-supervisor"
DEFAULT_SCHEDULER_HOST = "127.0.0.1"
DEFAULT_SCHEDULER_PORT = 8786

_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HTML_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_HTML_H2_RE = re.compile(r"<h2[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

_NOISE_HTML_PATH_MARKERS: tuple[str, ...] = (
    "node_modules/",
    "/node_modules/",
    "site-packages/",
    "/.venv/",
    "\\venv\\",
    "/venv/",
    "software/",
    "/licenses/",
    "/doxygen/",
    "/_build/",
    "/htmlcov/",
    "/coverage/",
    "/.git/",
    "/__pycache__/",
    "/browser_sandbox/",
    "/.system_generated/",
    "/chrome_profile/",
    "/chrome_prof/",
    "/pdf_render/",
    "/codex_preview_export/",
    "/android-sdk/",
    "/research-atlas/",
    "/build/",
    "/dist/",
)

_SCRATCH_EXCLUDED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "research-atlas",
    }
)

_SCRAPED_ARTICLE_MARKERS: tuple[str, ...] = (
    'property="og:site_name"',
    "property='og:site_name'",
    'rel="canonical" href="http',
    "wp-content/",
    "wordpress",
    "__next_data__",
)

_ALLOWED_WEB_ASSET_EXTS = frozenset(
    {
        ".html",
        ".htm",
        ".js",
        ".mjs",
        ".css",
        ".json",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".svg",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".csv",
        ".tsv",
        ".txt",
        ".md",
        ".wasm",
        ".glb",
        ".gltf",
        ".obj",
        ".ply",
        ".stl",
    }
)

WEB_APP_KIND_LABELS: dict[str, str] = {
    "3d_viewer": "三维交互视图",
    "interactive_tool": "交互分析工具",
    "animation": "物理动画演示",
    "visual_report": "图文对比报告",
    "web_app": "交互网页应用",
}

_GENERIC_ENTRY_STEMS: frozenset[str] = frozenset(
    {
        "index",
        "app",
        "main",
        "home",
        "default",
        "dashboard",
        "viewer",
        "demo",
        "page",
        "preview",
        "ui",
    }
)
_GENERIC_PARENT_DIRS: frozenset[str] = frozenset(
    {
        "ui",
        "web",
        "webapp",
        "app",
        "apps",
        "src",
        "static",
        "public",
        "docs",
        "doc",
        "reports",
        "outputs",
        "output",
        "figures",
        "renderer",
        "calibrator",
    }
)
_RE_STACK_SUFFIX = re.compile(
    r"(?:[_\-\s]+(?:"
    r"v\d+(?:[._]\d+)*|r\d+|rev\d+|"
    r"final|fixed|draft|copy|new|old|preview|light|dark|daylight|night|"
    r"offline|portable|standalone|rendered|"
    r"20\d{6}(?:_\d{6})?"
    r"))+$",
    re.IGNORECASE,
)
_RE_TITLE_VARIANT_TAIL = re.compile(
    r"(?:\s*[·\-–—|]\s*(?:v\d+(?:\.\d+)*|r\d+|rev\d+|final|fixed|draft|light|dark|daylight|offline|portable|standalone|rendered))+$",
    re.IGNORECASE,
)

SOURCE_ORIGIN_LABELS: dict[str, str] = {
    "workspace": "项目目录",
    "antigravity_brain": "Antigravity 会话",
    "antigravity_cli_brain": "Antigravity CLI",
    "codex_visualizations": "Codex 可视化",
    "scratch": "本地工作区",
}

# Optional profile-supplied project visual overrides (loaded from local taxonomy_profile.json)
PROJECT_VISUAL_IDENTITY: dict[str, dict[str, str]] = {}

_DEFAULT_PROJECT_VISUAL = {"color": "#64748b", "shape": "square"}
_FALLBACK_PALETTE: tuple[dict[str, str], ...] = (
    {"color": "#2563eb", "shape": "hexagon"},
    {"color": "#059669", "shape": "diamond"},
    {"color": "#0891b2", "shape": "triangle"},
    {"color": "#4f46e5", "shape": "hexagon"},
    {"color": "#d97706", "shape": "pentagon"},
    {"color": "#dc2626", "shape": "triangle"},
    {"color": "#7c3aed", "shape": "diamond"},
    {"color": "#0d9488", "shape": "hexagon"},
)


def _read_json_safe(path: Path) -> Any:
    try:
        if path.exists() and path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        pass
    return None


def _norm_session_ref(raw: str | None) -> tuple[str | None, str | None]:
    s = str(raw or "").strip()
    if not s:
        return None, None
    if s.startswith("conversation://"):
        nid = s[len("conversation://") :].strip()
        return f"antigravity:{nid}", f"conversation://{nid}"
    if s.startswith("codex://threads/"):
        nid = s[len("codex://threads/") :].strip()
        return f"codex:{nid}", f"codex://threads/{nid}"
    if s.startswith("antigravity:") or s.startswith("antigravity_cli:"):
        nid = s.split(":", 1)[1].strip()
        return s, f"conversation://{nid}"
    if s.startswith("codex:"):
        nid = s.split(":", 1)[1].strip()
        return s, f"codex://threads/{nid}"
    return f"antigravity:{s}", f"conversation://{s}"


def _session_uri_from_id(session_id: str | None) -> str | None:
    if not session_id:
        return None
    _, uri = _norm_session_ref(session_id)
    return uri


def _make_web_app_id(abs_path: Path) -> str:
    norm = str(abs_path.resolve(strict=False)).replace("\\", "/").lower()
    return "wa-" + hashlib.sha1(norm.encode("utf-8", errors="replace")).hexdigest()[:14]


def _sha256_file(abs_path: Path) -> str:
    h = hashlib.sha256()
    with open(abs_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ts_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_timestamps(abs_path: Path) -> tuple[str, str, int, int]:
    st = abs_path.stat()
    mtime_s = float(st.st_mtime)
    ctime_s = float(getattr(st, "st_birthtime", st.st_ctime) or st.st_ctime)
    earliest = min(ctime_s, mtime_s) if ctime_s > 0 else mtime_s
    return _ts_to_iso(earliest), _ts_to_iso(mtime_s), int(st.st_size), int(st.st_mtime_ns)


def _is_noise_html_path(path_str: str) -> bool:
    if is_excluded_webapp_path(rel_path=path_str, abs_path=path_str)[0]:
        return True
    norm = "/" + path_str.replace("\\", "/").strip("/").lower()
    return any(mk in norm for mk in _NOISE_HTML_PATH_MARKERS)


_OVERRIDE_COLS_READY_DBS: set[str] = set()
_RO_SCHEMA_CHECKED_DBS: set[str] = set()


def _conn_db_key(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("PRAGMA database_list;").fetchone()
        if row is not None:
            p = str(row[2] or "").strip().lower()
            if p:
                return p
    except Exception:
        pass
    return f"mem:{id(conn)}"


def _ensure_web_app_override_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add `override_origin` and `custom_stack_key` to `web_app_overrides` (non-destructive, memoized)."""
    db_key = _conn_db_key(conn)
    if db_key in _OVERRIDE_COLS_READY_DBS and not db_key.startswith("mem:"):
        return
    try:
        cols = {
            str(r[1]).lower()
            for r in conn.execute("PRAGMA table_info(web_app_overrides);").fetchall()
        }
        if not cols:
            return
        added = False
        if "override_origin" not in cols:
            conn.execute(
                "ALTER TABLE web_app_overrides ADD COLUMN override_origin TEXT NOT NULL DEFAULT 'human';"
            )
            added = True
        if "custom_stack_key" not in cols:
            conn.execute("ALTER TABLE web_app_overrides ADD COLUMN custom_stack_key TEXT;")
            added = True
        if added:
            conn.commit()
        if not db_key.startswith("mem:"):
            _OVERRIDE_COLS_READY_DBS.add(db_key)
    except sqlite3.OperationalError as exc:
        # Read-only connections or legacy schemas without write lock fall back cleanly
        if "readonly" in str(exc).lower() and not db_key.startswith("mem:"):
            _RO_SCHEMA_CHECKED_DBS.add(db_key)


def _get_project_identity(
    proj_id: str | None,
    project_rows: dict[str, dict[str, Any]],
    *,
    profile_vis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if proj_id and proj_id in project_rows:
        pr = project_rows[proj_id]
        pvis = profile_vis if profile_vis is not None else (get_taxonomy_rules().get("project_visual_identity") or {})
        vis = (
            pvis.get(proj_id)
            or PROJECT_VISUAL_IDENTITY.get(proj_id)
            or _FALLBACK_PALETTE[int(hashlib.sha1(proj_id.encode("utf-8")).hexdigest()[:8], 16) % len(_FALLBACK_PALETTE)]
        )
        return {
            "project_id": proj_id,
            "project_name": str(pr.get("name") or pr.get("short_label") or proj_id),
            "project_short_name": str(pr.get("short_label") or pr.get("name") or proj_id),
            "project_color": vis.get("color") or _DEFAULT_PROJECT_VISUAL["color"],
            "project_shape": vis.get("shape") or _DEFAULT_PROJECT_VISUAL["shape"],
        }
    return {
        "project_id": proj_id or None,
        "project_name": "未归类项目",
        "project_short_name": "未归类",
        "project_color": _DEFAULT_PROJECT_VISUAL["color"],
        "project_shape": _DEFAULT_PROJECT_VISUAL["shape"],
    }


def _infer_project_from_path_and_text(
    rel_or_abs: str,
    title: str,
    existing_project_id: str | None,
) -> str | None:
    rules = get_taxonomy_rules().get("web_app_project_rules")
    if isinstance(rules, list) and rules:
        low = f"{rel_or_abs} {title}".replace("\\", "/").lower()
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            target = str(rule.get("project_id") or "").strip()
            kws = rule.get("keywords") or []
            if target and any(str(k).lower() in low for k in kws if k):
                return target
    return existing_project_id or None


def _clean_html_text(raw: str) -> str:
    txt = _HTML_TAG_STRIP_RE.sub(" ", raw)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#8211;", "–")
    return re.sub(r"\s+", " ", txt).strip()


def _analyze_html_app(
    abs_path: Path,
    rel_path: str,
    source_origin: str,
    project_id: str | None,
) -> dict[str, Any]:
    """Structurally classify HTML candidate and extract title, kind, plain-Chinese tags & summary."""
    cls = classify_html_document(abs_path, rel_path=rel_path, source_origin=source_origin)
    fname = abs_path.name
    fname_low = fname.lower()
    rel_low = rel_path.replace("\\", "/").lower()

    meta_json_path = abs_path.parent / f"{abs_path.name}.metadata.json"
    sidecar_meta = _read_json_safe(meta_json_path) if meta_json_path.exists() else None
    sidecar_summary = str((sidecar_meta or {}).get("summary") or "").strip() if isinstance(sidecar_meta, dict) else ""

    title = cls["title"] or Path(fname).stem.replace("_", " ").replace("-", " ").strip()
    headings = cls.get("headings") or []
    h1_text = headings[0] if len(headings) >= 1 else ""
    h2_text = headings[1] if len(headings) >= 2 else ""

    meta_low = f"{fname_low} {rel_low} {title.lower()} {h1_text.lower()} {h2_text.lower()} {sidecar_summary.lower()}"

    app_kind = str(cls["app_kind"] or "web_app")
    has_plotly = bool(cls.get("has_plotly"))
    has_chart = bool(cls.get("has_chart"))
    has_math = bool(cls.get("has_math"))
    has_svg = bool(cls.get("has_svg"))
    is_interactive_app = bool(cls.get("is_interactive_app"))

    # Build clean plain-Chinese auto tags from metadata/headings and detected runtimes
    tags: list[str] = []

    def _add_tag(t: str) -> None:
        if t and t not in tags and len(tags) < 5:
            tags.append(t)

    if app_kind == "3d_viewer":
        _add_tag("三维视图")
    if has_plotly or has_chart:
        _add_tag("数据可视化")
    if has_math:
        _add_tag("公式渲染")
    if re.search(r"(?:\bsimulation\b|\bsolver\b|\bfem\b|\bfvm\b|数值模拟|有限元|扩散|仿真|动力学)", meta_low):
        _add_tag("数值模拟")
    if re.search(r"(?:\barchitecture\b|\bdiagram\b|\bmermaid\b|\bdashboard\b|架构|流程图|仪表盘|看板|控制台)", meta_low):
        _add_tag("仪表盘与工具")
    if re.search(r"(?:\bfitting\b|\bregression\b|\bstatistics\b|拟合|统计|误差棒|校准)", meta_low):
        _add_tag("拟合与统计")
    if app_kind == "animation":
        _add_tag("动画演示")
    elif has_svg and app_kind == "interactive_tool":
        _add_tag("交互图表")

    if not tags:
        _add_tag(WEB_APP_KIND_LABELS.get(app_kind, "交互网页应用"))

    summary = _build_plain_zh_summary(
        fname_low=fname_low,
        rel_low=rel_low,
        title=title,
        h1_text=h1_text,
        h2_text=h2_text,
        app_kind=app_kind,
        has_math=has_math,
        project_id=project_id,
        sidecar_summary=sidecar_summary,
    )

    return {
        "title": title[:140],
        "app_kind": app_kind,
        "app_kind_label": WEB_APP_KIND_LABELS.get(app_kind, "交互网页应用"),
        "auto_tags": tags[:6],
        "summary": summary,
        "is_scraped": bool(cls.get("is_scraped")),
        "is_interactive_app": is_interactive_app,
        "rejection_reason": str(cls.get("rejection_reason") or ""),
        "doc_kind": str(cls.get("doc_kind") or ""),
    }


def _build_plain_zh_summary(
    *,
    fname_low: str,
    rel_low: str,
    title: str,
    h1_text: str,
    h2_text: str,
    app_kind: str,
    has_math: bool,
    project_id: str | None,
    sidecar_summary: str = "",
) -> str:
    if sidecar_summary:
        return sidecar_summary[:180]
    # Generic fallback in clean plain Chinese
    if app_kind == "3d_viewer":
        return f"交互式三维可视化页面，支持旋转缩放检视「{title[:42]}」的空间构型与演化数据。"
    if app_kind == "animation":
        return f"动态过程演示页面，通过滑块或播放控制呈现「{title[:42]}」的随时间变化规律。"
    if app_kind == "interactive_tool":
        return f"浏览器交互分析工具，提供参数调节与实时绘图反馈以辅助「{title[:42]}」数据处理。"
    if app_kind == "visual_report":
        suffix = "（含公式渲染）" if has_math else ""
        return f"项目图文分析与结果对比报告{suffix}，汇总「{title[:42]}」的图表与定量说明。"
    return f"本地交互式项目网页，展示「{title[:48]}」的可视化内容与分析结果。"


def _clean_stack_title(title: str) -> str:
    cleaned = _RE_TITLE_VARIANT_TAIL.sub("", (title or "").strip()).strip()
    return cleaned or (title or "").strip()


def _compute_stack_key_and_title(
    abs_path: Path,
    rel_path: str,
    title: str,
    project_id: str | None,
    source_session_id: str | None,
) -> tuple[str, str]:
    """Group multi-version/variant iterations cleanly while preventing generic `index.html` collisions."""
    fn = abs_path.name.lower()
    stem = Path(fn).stem
    norm_raw = _RE_STACK_SUFFIX.sub("", stem).strip("_- .") or stem
    norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", norm_raw).strip("-") or stem

    # Generic entry filenames (`index.html`, `dashboard.html`, `app.html`) MUST include enclosing folder identity!
    if norm in _GENERIC_ENTRY_STEMS:
        rel_dirs = [p for p in rel_path.replace("\\", "/").strip("/").split("/")[:-1] if p]
        if not rel_dirs:
            rel_dirs = [p for p in abs_path.parent.parts[-2:] if p]
        meaningful_dirs: list[str] = []
        for seg in reversed(rel_dirs):
            sl = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", seg.lower()).strip("-")
            if not sl:
                continue
            meaningful_dirs.append(sl)
            if sl not in _GENERIC_PARENT_DIRS and len(meaningful_dirs) >= 2:
                break
        if meaningful_dirs:
            folder_slug = "-".join(reversed(meaningful_dirs))
            norm = f"{folder_slug}-{norm}"

    scope = project_id or (source_session_id or "general").replace(":", "-")
    return f"stack-{scope}-{norm[:48]}", _clean_stack_title(title)


# ---------------------------------------------------------------------------
# 1. Persistent Web Apps Discovery, Deduplication, Stacking & Curation
# ---------------------------------------------------------------------------


def _build_conversation_lookup(conn: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return `(by_conv_id, by_artifact_filename)` from `conversations` table."""
    by_id: dict[str, dict[str, Any]] = {}
    by_fname: dict[str, dict[str, Any]] = {}
    try:
        rows = conn.execute(
            """
            SELECT id, native_id, agent, project_id, title, artifacts_json, last_modified_at
            FROM conversations
            ORDER BY last_modified_at DESC;
            """
        ).fetchall()
        for r in rows:
            rec = {
                "id": str(r["id"]),
                "native_id": str(r["native_id"] or ""),
                "agent": str(r["agent"] or "antigravity"),
                "project_id": str(r["project_id"]) if r["project_id"] else None,
                "title": str(r["title"] or r["native_id"] or ""),
            }
            by_id[rec["id"]] = rec
            if rec["native_id"]:
                by_id.setdefault(f"{rec['agent']}:{rec['native_id']}", rec)
            art_raw = str(r["artifacts_json"] or "")
            if ".htm" in art_raw.lower():
                try:
                    arts = json.loads(art_raw)
                    if isinstance(arts, list):
                        for a in arts:
                            if not isinstance(a, dict):
                                continue
                            nm = str(a.get("name") or Path(str(a.get("path") or "")).name).lower()
                            if nm.endswith((".html", ".htm")) and nm not in by_fname:
                                by_fname[nm] = rec
                except Exception:
                    pass
        # Also index HTML filenames mentioned in conversation_anchors.linked_paths_json
        arows = conn.execute(
            """
            SELECT a.conversation_id, a.linked_paths_json
            FROM conversation_anchors a
            WHERE a.linked_paths_json LIKE '%.htm%'
            ORDER BY a.created_at DESC;
            """
        ).fetchall()
        for ar in arows:
            cid = str(ar["conversation_id"] or "")
            rec = by_id.get(cid)
            if not rec:
                continue
            try:
                lps = json.loads(str(ar["linked_paths_json"] or "[]"))
                if isinstance(lps, list):
                    for lp in lps:
                        nm = Path(str(lp)).name.lower()
                        if nm.endswith((".html", ".htm")) and nm not in by_fname:
                            by_fname[nm] = rec
            except Exception:
                continue
    except Exception:
        pass
    return by_id, by_fname


def _discover_candidate_html_files(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Collect candidate HTML files across workspaces, Antigravity brain/CLI brain, Codex visualizations, and scratch."""
    candidates: dict[str, dict[str, Any]] = {}

    def _register(
        abs_p: Path,
        *,
        source_origin: str,
        rel_path: str,
        file_id: str | None = None,
        workspace_id: str | None = None,
        project_id: str | None = None,
        source_session_id: str | None = None,
        is_verified: bool = False,
        is_canonical: bool = False,
    ) -> None:
        resolved = Path(strip_win_extended_prefix(str(abs_p))).resolve(strict=False)
        key = str(resolved).lower()
        if key in candidates:
            # Merge richer DB metadata if workspace walk encountered a file already seen in `files`
            cur = candidates[key]
            if file_id and not cur.get("file_id"):
                cur["file_id"] = file_id
            if workspace_id and not cur.get("workspace_id"):
                cur["workspace_id"] = workspace_id
            if project_id and not cur.get("project_id"):
                cur["project_id"] = project_id
            if source_session_id and not cur.get("source_session_id"):
                cur["source_session_id"] = source_session_id
            cur["is_verified"] = bool(cur.get("is_verified") or is_verified)
            cur["is_canonical"] = bool(cur.get("is_canonical") or is_canonical)
            return
        if not resolved.exists() or not resolved.is_file():
            return
        if is_reparse_point(resolved):
            return
        if is_privacy_excluded(str(resolved))[0] or is_privacy_excluded(rel_path)[0]:
            return
        if is_excluded_webapp_path(rel_path=rel_path, abs_path=str(resolved))[0]:
            return
        try:
            if resolved.stat().st_size < 180:
                return
        except OSError:
            return
        candidates[key] = {
            "abs_path": resolved,
            "rel_path": rel_path.replace("\\", "/"),
            "source_origin": source_origin,
            "file_id": file_id,
            "workspace_id": workspace_id,
            "project_id": project_id,
            "source_session_id": source_session_id,
            "is_verified": is_verified,
            "is_canonical": is_canonical,
        }

    # 1. Indexed workspace HTML files from `files` table
    ws_roots: list[tuple[str, Path]] = []
    try:
        for wr in conn.execute(
            "SELECT id, root_path FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus');"
        ).fetchall():
            rp = Path(strip_win_extended_prefix(str(wr["root_path"])))
            if rp.exists() and rp.is_dir():
                ws_roots.append((str(wr["id"]), rp))
    except Exception:
        if DEFAULT_CORPUS_ROOT.exists():
            ws_roots.append((DEFAULT_CORPUS_WORKSPACE_ID, DEFAULT_CORPUS_ROOT))

    file_rows = conn.execute(
        """
        SELECT f.id, f.workspace_id, f.name, f.rel_path, f.abs_path, f.project_id,
               f.is_canonical, f.review_state, f.adoption_state
        FROM files f
        WHERE f.is_excluded = 0 AND LOWER(f.ext) IN ('.html', '.htm');
        """
    ).fetchall()
    for r in file_rows:
        if str(r["adoption_state"] or "").lower() == "withdrawn":
            continue
        rel_s = str(r["rel_path"] or "").replace("\\", "/")
        abs_p = Path(strip_win_extended_prefix(str(r["abs_path"] or "")))
        is_ver = str(r["review_state"] or "") == "verified" or str(r["adoption_state"] or "") in (
            "submitted",
            "published",
        )
        _register(
            abs_p,
            source_origin="workspace",
            rel_path=rel_s,
            file_id=str(r["id"]),
            workspace_id=str(r["workspace_id"] or "").strip() or None,
            project_id=str(r["project_id"]) if r["project_id"] else None,
            is_verified=is_ver,
            is_canonical=bool(r["is_canonical"]),
        )

    # 1b. Fast direct read-only disk scan of workspace Research/ dirs for brand-new HTML not yet in `files`
    for ws_id_root, root in ws_roots:
        scan_sub = root / "Research" if (root / "Research").is_dir() else root
        for dp, dns, fns in os.walk(scan_sub):
            p_dp = Path(dp)
            rel_dp = normalize_posix_rel(p_dp, root)
            if is_vendored_skip_dir(rel_dp) or _is_noise_html_path(rel_dp + "/"):
                dns[:] = []
                continue
            kept_dns: list[str] = []
            for d in dns:
                dl = d.lower()
                if dl in SKIP_DIR_NAMES or any(dl.startswith(pref) for pref in SKIP_DIR_PREFIXES):
                    continue
                if d.startswith((".", "_")) or "backup" in dl:
                    continue
                if dl in (
                    "software", "browser_sandbox", "chrome_profile", "chrome_prof", "pdf_render",
                    "build", "dist", "site-packages", "packages", "deps", "site", "_site",
                    "tmp", "temp", "staging", "logs", "mineru-test-out", "android-sdk", "gradle-home",
                    "examples", "example", "demos", "samples", "scripts", "assets", "androidtest",
                    "templates", "template", "fixtures", "stub_data", "mockups", "refs",
                ):
                    continue
                if dl.startswith(("release_stage", "release_verify", "portable")) or dl.endswith(("-src-check", "-dl", "_prof")):
                    continue
                child = p_dp / d
                if is_reparse_point(child):
                    continue
                kept_dns.append(d)
            dns[:] = kept_dns
            for fn in fns:
                if not fn.lower().endswith((".html", ".htm")):
                    continue
                if should_skip_filename(fn)[0]:
                    continue
                fp = p_dp / fn
                _register(
                    fp,
                    source_origin="workspace",
                    rel_path=normalize_posix_rel(fp, root),
                    workspace_id=ws_id_root,
                )

    # 2. Antigravity Desktop & CLI brain artifacts (`~/.gemini/antigravity/brain/<conv-id>/...`)
    for brain_root, origin_key, agent_prefix in (
        (ANTIGRAVITY_HOME / "brain", "antigravity_brain", "antigravity"),
        (ANTIGRAVITY_CLI_HOME / "brain", "antigravity_cli_brain", "antigravity_cli"),
    ):
        if not brain_root.exists() or not brain_root.is_dir():
            continue
        try:
            for conv_entry in os.scandir(brain_root):
                if not conv_entry.is_dir():
                    continue
                conv_id = conv_entry.name
                conv_path = Path(conv_entry.path)
                sess_id = f"{agent_prefix}:{conv_id}"
                for dp, dns, fns in os.walk(conv_path):
                    p_dp = Path(dp)
                    rel_parts = p_dp.relative_to(conv_path).parts
                    dns[:] = [
                        d
                        for d in dns
                        if d.lower()
                        not in (
                            ".system_generated",
                            ".user_uploaded",
                            "browser_sandbox",
                            "chrome_prof",
                            "chrome_profile",
                            "pdf_render",
                            "node_modules",
                            ".venv",
                            "venv",
                            "dist",
                            "build",
                            "__pycache__",
                        )
                    ]
                    if len(rel_parts) >= 2:
                        dns[:] = []
                    for fn in fns:
                        if not fn.lower().endswith((".html", ".htm")):
                            continue
                        fp = p_dp / fn
                        rel_from_brain = f"{conv_id}/{fp.relative_to(conv_path).as_posix()}"
                        _register(
                            fp,
                            source_origin=origin_key,
                            rel_path=rel_from_brain,
                            source_session_id=sess_id,
                            is_canonical=(len(rel_parts) == 0),
                        )
        except OSError:
            pass

    # 3. Codex visualizations (`~/.codex/visualizations/YYYY/MM/DD/<conv-uuid>/*.html`)
    codex_viz_root = CODEX_HOME / "visualizations"
    if codex_viz_root.exists() and codex_viz_root.is_dir():
        for dp, dns, fns in os.walk(codex_viz_root):
            p_dp = Path(dp)
            dns[:] = [
                d
                for d in dns
                if d.lower() not in ("pages", "web-accessible-resources", "blocking", "node_modules", ".git")
            ]
            if not _UUID_RE.match(p_dp.name):
                continue
            conv_uuid = p_dp.name
            sess_id = f"codex:{conv_uuid}"
            for fn in fns:
                if not fn.lower().endswith((".html", ".htm")):
                    continue
                fp = p_dp / fn
                rel_viz = normalize_posix_rel(fp, codex_viz_root)
                _register(
                    fp,
                    source_origin="codex_visualizations",
                    rel_path=rel_viz,
                    source_session_id=sess_id,
                )

    # 4. Antigravity scratch (strictly excluding build/app repos listed in `_SCRATCH_EXCLUDED_TOP_DIRS`)
    scratch_root = ANTIGRAVITY_HOME / "scratch"
    if scratch_root.exists() and scratch_root.is_dir():
        try:
            for top_entry in os.scandir(scratch_root):
                if top_entry.is_file() and top_entry.name.lower().endswith((".html", ".htm")):
                    fp = Path(top_entry.path)
                    _register(fp, source_origin="scratch", rel_path=top_entry.name)
                elif top_entry.is_dir() and top_entry.name.lower() not in _SCRATCH_EXCLUDED_TOP_DIRS:
                    top_p = Path(top_entry.path)
                    for dp, dns, fns in os.walk(top_p):
                        p_dp = Path(dp)
                        rel_parts = p_dp.relative_to(top_p).parts
                        dns[:] = [
                            d
                            for d in dns
                            if not d.startswith((".", "_"))
                            and "backup" not in d.lower()
                            and d.lower() not in SKIP_DIR_NAMES
                            and d.lower() not in (
                                "dist", "build", "chrome_profile", "pdf_render", "browser_sandbox",
                                "android-sdk", "doc", "docs", "public", "packages", "deps", "site",
                                "tmp", "temp", "staging", "logs", "mineru-test-out", "tests", "fixtures",
                                "examples", "example", "demos", "samples", "scripts", "assets",
                                "androidtest", "templates", "template", "stub_data", "mockups", "refs",
                            )
                        ]
                        if len(rel_parts) >= 3:
                            dns[:] = []
                        for fn in fns:
                            if not fn.lower().endswith((".html", ".htm")):
                                continue
                            fp = p_dp / fn
                            _register(
                                fp,
                                source_origin="scratch",
                                rel_path=normalize_posix_rel(fp, scratch_root),
                            )
        except OSError:
            pass

    return list(candidates.values())


def sync_web_apps(
    conn: sqlite3.Connection,
    *,
    db_path: Path | None = None,
    queue_previews: bool = True,
    force_previews: bool = False,
) -> dict[str, Any]:
    """Incrementally discover, analyze, deduplicate, stack, and index all Project Web Apps."""
    t0 = time.perf_counter()
    db_k = _conn_db_key(conn)
    if (db_k not in _OVERRIDE_COLS_READY_DBS and db_k not in _RO_SCHEMA_CHECKED_DBS) or db_k.startswith("mem:"):
        try:
            ensure_migrations(conn)
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() and not db_k.startswith("mem:"):
                _RO_SCHEMA_CHECKED_DBS.add(db_k)
        _ensure_web_app_override_columns(conn)

    existing_rows: dict[str, sqlite3.Row] = {
        str(r["abs_path"]).lower(): r
        for r in conn.execute("SELECT * FROM web_apps;").fetchall()
    }
    human_pinned_ids: set[str] = set()
    try:
        for orow in conn.execute(
            "SELECT app_id, is_pinned, COALESCE(override_origin, 'human') AS override_origin FROM web_app_overrides WHERE is_pinned = 1;"
        ).fetchall():
            if str(orow["override_origin"] or "human").lower() == "human":
                human_pinned_ids.add(str(orow["app_id"]))
    except sqlite3.OperationalError:
        pass
    conv_by_id, conv_by_fname = _build_conversation_lookup(conn)
    candidates = _discover_candidate_html_files(conn)

    # Load workspace/project domain & root-path metadata so `search_docs` ALWAYS stamps the true workspace_id & domain
    ws_to_group, groups_by_id = _load_workspace_group_maps(conn)
    ws_meta_by_id: dict[str, dict[str, str]] = {}
    ws_root_entries: list[tuple[str, str]] = []
    try:
        for wr in conn.execute("SELECT id, root_path, domain, group_id FROM workspaces;").fetchall():
            wid = str(wr["id"] or "").strip()
            r_norm = _norm_fs_dir_key(wr["root_path"])
            wdom = str(wr["domain"] or "").strip().lower()
            wgid = str(wr["group_id"] or "").strip()
            if wid:
                ws_meta_by_id[wid] = {"root_norm": r_norm, "domain": wdom, "group_id": wgid}
                if r_norm:
                    ws_root_entries.append((r_norm, wid))
    except sqlite3.OperationalError:
        try:
            for wr in conn.execute("SELECT id, root_path FROM workspaces;").fetchall():
                wid = str(wr["id"] or "").strip()
                r_norm = _norm_fs_dir_key(wr["root_path"])
                if wid:
                    ws_meta_by_id[wid] = {"root_norm": r_norm, "domain": "", "group_id": ""}
                    if r_norm:
                        ws_root_entries.append((r_norm, wid))
        except sqlite3.OperationalError:
            pass
    ws_root_entries.sort(key=lambda x: len(x[0]), reverse=True)

    proj_meta_by_id: dict[str, dict[str, str]] = {}
    try:
        for pr in conn.execute("SELECT id, workspace_id, domain, group_id FROM projects;").fetchall():
            pid = str(pr["id"] or "").strip()
            if pid:
                proj_meta_by_id[pid] = {
                    "workspace_id": str(pr["workspace_id"] or "").strip(),
                    "domain": str(pr["domain"] or "").strip().lower(),
                    "group_id": str(pr["group_id"] or "").strip(),
                }
    except sqlite3.OperationalError:
        try:
            for pr in conn.execute("SELECT id, workspace_id FROM projects;").fetchall():
                pid = str(pr["id"] or "").strip()
                if pid:
                    proj_meta_by_id[pid] = {
                        "workspace_id": str(pr["workspace_id"] or "").strip(),
                        "domain": "",
                        "group_id": "",
                    }
        except sqlite3.OperationalError:
            pass

    existing_search_docs: dict[str, tuple[str, str, str]] = {}
    try:
        for sr in conn.execute(
            "SELECT entity_id, workspace_id, project_id, domain FROM search_docs WHERE entity_kind = 'web_app';"
        ).fetchall():
            existing_search_docs[str(sr["entity_id"])] = (
                str(sr["workspace_id"] or ""),
                str(sr["project_id"] or ""),
                str(sr["domain"] or ""),
            )
    except sqlite3.OperationalError:
        pass

    def _resolve_app_workspace_and_domain(
        *,
        abs_p_arg: Path,
        source_origin_arg: str,
        cand_ws_id: str | None,
        proj_id_arg: str | None,
    ) -> tuple[str, str]:
        pmeta = proj_meta_by_id.get(proj_id_arg or "", {})
        abs_norm = _norm_fs_dir_key(abs_p_arg)

        # 1. Resolve true workspace_id (candidate -> project -> longest root_path match -> origin fallback)
        eff_ws = (cand_ws_id or "").strip() or pmeta.get("workspace_id", "")
        if not eff_ws and abs_norm:
            for r_norm, wid in ws_root_entries:
                if _path_matches_dir_prefix(abs_norm, r_norm):
                    eff_ws = wid
                    break
        if not eff_ws:
            eff_ws = DEFAULT_CORPUS_WORKSPACE_ID if source_origin_arg == "workspace" else source_origin_arg

        # 2. Resolve true domain (project -> workspace -> workspace_group -> path group -> research fallback)
        eff_dom = pmeta.get("domain", "")
        if not eff_dom or eff_dom == "all":
            eff_dom = ws_meta_by_id.get(eff_ws, {}).get("domain", "")
        if not eff_dom or eff_dom == "all":
            gid = pmeta.get("group_id", "") or ws_meta_by_id.get(eff_ws, {}).get("group_id", "") or ws_to_group.get(eff_ws, "")
            gdom = str(groups_by_id.get(gid, {}).get("domain") or "").strip().lower()
            if gdom and gdom != "all":
                eff_dom = gdom
        if (not eff_dom or eff_dom == "all") and abs_norm and groups_by_id:
            for ginfo in groups_by_id.values():
                if any(_path_matches_dir_prefix(abs_norm, gp) for gp in (ginfo.get("paths") or ())):
                    gdom = str(ginfo.get("domain") or "").strip().lower()
                    if gdom and gdom != "all":
                        eff_dom = gdom
                        break
        if not eff_dom or eff_dom == "all":
            eff_dom = "research"

        return eff_ws, eff_dom

    now_iso = utc_now_iso()
    seen_ids: set[str] = set()
    added = 0
    updated = 0
    to_queue_ids: list[str] = []

    for cand in candidates:
        abs_p: Path = cand["abs_path"]
        rel_p: str = cand["rel_path"]
        source_origin: str = cand["source_origin"]
        app_id = _make_web_app_id(abs_p)

        try:
            created_iso, updated_iso, size_bytes, _mtime_ns = _file_timestamps(abs_p)
        except OSError:
            continue

        prev = existing_rows.get(str(abs_p).lower())
        unchanged_file = (
            prev is not None
            and int(prev["size_bytes"] or 0) == size_bytes
            and str(prev["updated_at"] or "") == updated_iso
            and bool(prev["sha256"])
        )
        sha256_hex = str(prev["sha256"]) if unchanged_file else _sha256_file(abs_p)

        # Resolve source conversation & project
        sess_id: str | None = cand.get("source_session_id")
        sess_title = ""
        proj_id: str | None = cand.get("project_id")

        if sess_id and sess_id in conv_by_id:
            cinfo = conv_by_id[sess_id]
            sess_title = cinfo["title"]
            if not proj_id and cinfo["project_id"]:
                proj_id = cinfo["project_id"]
        else:
            # Best-effort match workspace HTML to creating conversation by artifact filename
            fname_low = abs_p.name.lower()
            matched_conv = conv_by_fname.get(fname_low)
            if matched_conv:
                sess_id = matched_conv["id"]
                sess_title = matched_conv["title"]
                if not proj_id and matched_conv["project_id"]:
                    proj_id = matched_conv["project_id"]

        analysis = _analyze_html_app(abs_p, rel_p, source_origin, proj_id)
        if analysis["is_scraped"]:
            continue
        if not analysis["is_interactive_app"] and app_id not in human_pinned_ids:
            continue

        proj_id = _infer_project_from_path_and_text(rel_p, analysis["title"], proj_id)

        stack_key, _stack_title = _compute_stack_key_and_title(
            abs_p,
            rel_p,
            analysis["title"],
            proj_id,
            sess_id,
        )

        # Check preview cache status on disk — NEVER treat a blank white PNG as ready!
        cached_png = preview_cache_path(sha256_hex, app_id=app_id)
        prev_status_old = str(prev["preview_status"] or "") if prev else ""
        if not force_previews and cached_png.exists() and cached_png.stat().st_size > 1024 and not is_cached_preview_blank(cached_png):
            preview_path_s = str(cached_png)
            preview_status = "ready"
            preview_updated = str(prev["preview_updated_at"] or now_iso) if prev else now_iso
        elif not force_previews and unchanged_file and prev_status_old == "blank":
            preview_path_s = ""
            preview_status = "blank"
            preview_updated = str(prev["preview_updated_at"] or now_iso) if prev else now_iso
        else:
            preview_path_s = ""
            preview_status = "pending"
            preview_updated = ""
            to_queue_ids.append(app_id)

        seen_ids.add(app_id)
        is_verified_i = 1 if cand.get("is_verified") else 0
        is_canonical_i = 1 if cand.get("is_canonical") else 0
        auto_tags_json = json.dumps(analysis["auto_tags"], ensure_ascii=False)

        is_changed = prev is None or (
            not unchanged_file
            or str(prev["title"] or "") != analysis["title"]
            or str(prev["summary"] or "") != analysis["summary"]
            or str(prev["auto_tags_json"] or "") != auto_tags_json
            or str(prev["project_id"] or "") != str(proj_id or "")
            or str(prev["source_session_id"] or "") != str(sess_id or "")
            or str(prev["stack_key"] or "") != stack_key
            or str(prev["preview_status"] or "") != preview_status
            or int(prev["is_missing"] or 0) != 0
        )
        if prev is None:
            added += 1
        elif is_changed:
            updated += 1

        eff_ws_id, eff_domain = _resolve_app_workspace_and_domain(
            abs_p_arg=abs_p,
            source_origin_arg=source_origin,
            cand_ws_id=cand.get("workspace_id"),
            proj_id_arg=proj_id,
        )
        sd_prev = existing_search_docs.get(app_id)
        sd_stale = (
            sd_prev is None
            or sd_prev[0] != eff_ws_id
            or sd_prev[1] != (proj_id or "")
            or sd_prev[2] != eff_domain
        )

        if is_changed:
            conn.execute(
                """
                INSERT INTO web_apps (
                    id, file_id, abs_path, rel_path, source_origin, name, title, summary,
                    app_kind, app_kind_label, project_id, source_session_id, source_session_title,
                    sha256, size_bytes, created_at, updated_at, auto_tags_json, stack_key,
                    preview_path, preview_status, preview_updated_at,
                    is_verified, is_canonical, is_missing, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(id) DO UPDATE SET
                    file_id = COALESCE(excluded.file_id, web_apps.file_id),
                    abs_path = excluded.abs_path,
                    rel_path = excluded.rel_path,
                    source_origin = excluded.source_origin,
                    name = excluded.name,
                    title = excluded.title,
                    summary = excluded.summary,
                    app_kind = excluded.app_kind,
                    app_kind_label = excluded.app_kind_label,
                    project_id = excluded.project_id,
                    source_session_id = excluded.source_session_id,
                    source_session_title = excluded.source_session_title,
                    sha256 = excluded.sha256,
                    size_bytes = excluded.size_bytes,
                    created_at = excluded.created_at,
                    updated_at = excluded.updated_at,
                    auto_tags_json = excluded.auto_tags_json,
                    stack_key = excluded.stack_key,
                    preview_path = CASE WHEN excluded.preview_status = 'ready' THEN excluded.preview_path ELSE web_apps.preview_path END,
                    preview_status = CASE WHEN excluded.preview_status = 'ready' THEN 'ready' ELSE excluded.preview_status END,
                    preview_updated_at = CASE WHEN excluded.preview_status = 'ready' THEN excluded.preview_updated_at ELSE web_apps.preview_updated_at END,
                    is_verified = excluded.is_verified,
                    is_canonical = excluded.is_canonical,
                    is_missing = 0,
                    indexed_at = excluded.indexed_at;
                """,
                (
                    app_id,
                    cand.get("file_id"),
                    str(abs_p),
                    rel_p,
                    source_origin,
                    abs_p.name,
                    analysis["title"],
                    analysis["summary"],
                    analysis["app_kind"],
                    analysis["app_kind_label"],
                    proj_id,
                    sess_id,
                    sess_title,
                    sha256_hex,
                    size_bytes,
                    created_iso,
                    updated_iso,
                    auto_tags_json,
                    stack_key,
                    preview_path_s,
                    preview_status,
                    preview_updated,
                    is_verified_i,
                    is_canonical_i,
                    now_iso,
                ),
            )

        # Upsert into unified `search_docs` with true workspace_id & domain (self-heals stale stamps even when file unchanged)
        if is_changed or sd_stale:
            try:
                body_text = " ".join(
                    x
                    for x in (
                        analysis["title"],
                        abs_p.name,
                        analysis["summary"],
                        " ".join(analysis["auto_tags"]),
                        sess_title,
                        rel_p,
                    )
                    if x
                )
                upsert_search_doc(
                    conn,
                    entity_kind="web_app",
                    entity_id=app_id,
                    workspace_id=eff_ws_id,
                    project_id=proj_id or "",
                    domain=eff_domain,
                    modality="doc",
                    title=analysis["title"],
                    subtitle=analysis["app_kind_label"],
                    abstract=analysis["summary"],
                    body=body_text[:4000],
                    jieba_tokens=tokenize_bilingual(body_text[:2000]),
                    rel_path=rel_p,
                    abs_path=str(abs_p),
                    verify_weight=0.88 if is_verified_i else 0.72,
                    is_canonical=is_canonical_i,
                    is_excluded=0,
                    updated_at=updated_iso,
                    content_hash=sha256_hex[:24],
                )
            except Exception:
                pass

    # Mark disappeared or newly rejected non-app rows as missing & purge ALL stale/orphaned web_app search_docs
    missing_count = 0
    for prev in existing_rows.values():
        pid = str(prev["id"])
        if pid not in seen_ids and int(prev["is_missing"] or 0) == 0:
            conn.execute("UPDATE web_apps SET is_missing = 1, indexed_at = ? WHERE id = ?;", (now_iso, pid))
            missing_count += 1
    for stale_sd_id in existing_search_docs:
        if stale_sd_id not in seen_ids:
            try:
                conn.execute("DELETE FROM search_docs WHERE entity_kind = 'web_app' AND entity_id = ?;", (stale_sd_id,))
            except Exception:
                pass

    conn.commit()

    # Deduplicate preview queue by sha256 so identical copies aren't rendered twice
    queued_count = 0
    if queue_previews and (to_queue_ids or force_previews):
        worker = get_preview_worker(db_path)
        if force_previews:
            queued_count = worker.enqueue_pending_from_db(force=True)
        else:
            seen_shas: set[str] = set()
            dedup_ids: list[str] = []
            for aid in to_queue_ids:
                r = conn.execute("SELECT sha256 FROM web_apps WHERE id = ?;", (aid,)).fetchone()
                sh = str(r["sha256"] or aid) if r else aid
                if sh not in seen_shas:
                    seen_shas.add(sh)
                    dedup_ids.append(aid)
            queued_count = worker.enqueue(dedup_ids, force=False)

    web_res = list_project_web_apps(conn, include_hidden=False, limit=250, auto_sync_if_empty=False, db_path=db_path)
    return {
        "ok": True,
        "discovered": len(seen_ids),
        "added": added,
        "updated": updated,
        "missing": missing_count,
        "collapsed_duplicates": web_res["stats"]["collapsed_duplicates"],
        "queued_previews": queued_count,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "web_apps": web_res,
    }


def _primary_rank_tuple(item: dict[str, Any]) -> tuple[Any, ...]:
    """Deterministic sort key for picking primary among exact duplicates or within a stack."""
    origin_rank = {
        "workspace": 0,
        "antigravity_brain": 1,
        "codex_visualizations": 2,
        "antigravity_cli_brain": 3,
        "scratch": 4,
    }.get(str(item.get("source_origin") or ""), 5)
    rel = str(item.get("rel_path") or "").lower()
    in_tmp_or_sources = 1 if ("/tmp/" in f"/{rel}" or "/sources/" in f"/{rel}") else 0
    return (
        0 if item.get("is_pinned") else 1,
        0 if item.get("is_canonical") else 1,
        0 if item.get("is_verified") else 1,
        in_tmp_or_sources,
        origin_rank,
        len(rel),
    )


def _version_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    """Sort versions inside a stack: pinned first, canonical second, verified third, then newest updated_at."""
    try:
        s = str(item.get("updated_at") or "").replace("Z", "+00:00")
        ts = datetime.fromisoformat(s).timestamp() if s else 0.0
    except Exception:
        ts = 0.0
    origin_tie = {
        "workspace": 0,
        "antigravity_brain": 1,
        "codex_visualizations": 2,
        "antigravity_cli_brain": 3,
        "scratch": 4,
    }.get(str(item.get("source_origin") or ""), 5)
    return (
        0 if item.get("is_pinned") else 1,
        0 if item.get("is_canonical") else 1,
        0 if item.get("is_verified") else 1,
        -ts,
        origin_tie,
        str(item.get("name") or ""),
    )


def _norm_fs_dir_key(raw_path: str | Path | None) -> str:
    s = strip_win_extended_prefix(str(raw_path or "")).strip()
    if not s:
        return ""
    return s.replace("\\", "/").rstrip("/").lower()


def _path_matches_dir_prefix(path_norm: str, dir_norm: str) -> bool:
    if not path_norm or not dir_norm:
        return False
    return path_norm == dir_norm or path_norm.startswith(dir_norm + "/")


def _load_workspace_group_maps(conn: sqlite3.Connection) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Return `(ws_id -> group_id, groups_by_id)` combining `workspace_groups` config (`workspace_ids` + `paths`) and DB."""
    ws_rows: list[tuple[str, str, str]] = []
    try:
        for wr in conn.execute("SELECT id, root_path, group_id FROM workspaces;").fetchall():
            ws_rows.append(
                (
                    str(wr["id"] or "").strip(),
                    _norm_fs_dir_key(wr["root_path"]),
                    str(wr["group_id"] or "").strip(),
                )
            )
    except sqlite3.OperationalError:
        try:
            for wr in conn.execute("SELECT id, root_path FROM workspaces;").fetchall():
                ws_rows.append((str(wr["id"] or "").strip(), _norm_fs_dir_key(wr["root_path"]), ""))
        except sqlite3.OperationalError:
            pass

    ws_to_group: dict[str, str] = {}
    groups_by_id: dict[str, dict[str, Any]] = {}

    for wid, _rpath, wgid in ws_rows:
        if wid and wgid:
            ws_to_group[wid] = wgid

    try:
        cfg_fn = getattr(_cfg, "get_workspace_groups", None) or getattr(_cfg, "get_workspace_groups_config", None)
        if callable(cfg_fn):
            wg = cfg_fn() or {}
            for g in wg.get("groups") or []:
                if not isinstance(g, dict):
                    continue
                g_id = str(g.get("id") or "").strip()
                if not g_id:
                    continue
                g_dom = str(g.get("domain") or "").strip().lower()
                wids = {str(w).strip() for w in (g.get("workspace_ids") or []) if str(w).strip()}
                g_paths = [_norm_fs_dir_key(p) for p in (g.get("paths") or []) if str(p or "").strip()]
                g_paths = [p for p in g_paths if p]
                for wid, rpath, _wgid in ws_rows:
                    if not wid or not rpath:
                        continue
                    if any(_path_matches_dir_prefix(rpath, gp) or _path_matches_dir_prefix(gp, rpath) for gp in g_paths):
                        wids.add(wid)
                for wid in wids:
                    ws_to_group.setdefault(wid, g_id)
                groups_by_id[g_id] = {
                    "id": g_id,
                    "domain": g_dom,
                    "workspace_ids": wids,
                    "paths": g_paths,
                }
    except Exception:
        pass

    return ws_to_group, groups_by_id


def _resolve_group_scope_for_web_apps(
    conn: sqlite3.Connection,
    group_id: str | None,
    *,
    ws_to_group: dict[str, str] | None = None,
    groups_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Resolve workspace_ids, paths & project_ids belonging to `group_id` vs other groups for strict isolation."""
    gid = (group_id or "").strip()
    if not gid or gid.lower() == "all":
        return None

    if ws_to_group is None or groups_by_id is None:
        ws_to_group, groups_by_id = _load_workspace_group_maps(conn)

    grp_ws: set[str] = set()
    other_ws: set[str] = set()
    grp_paths: list[str] = []
    other_paths: list[str] = []
    grp_projs: set[str] = set()
    other_projs: set[str] = set()
    is_research_group = gid.lower() in ("research", "graduate-studies", "default")

    for g_id, ginfo in groups_by_id.items():
        if g_id == gid:
            grp_ws.update(ginfo.get("workspace_ids") or ())
            grp_paths.extend(ginfo.get("paths") or ())
            g_dom = str(ginfo.get("domain") or "").lower()
            if g_dom == "research":
                is_research_group = True
            elif g_dom:
                is_research_group = False
        else:
            other_ws.update(ginfo.get("workspace_ids") or ())
            other_paths.extend(ginfo.get("paths") or ())

    for wid, wgid in ws_to_group.items():
        if wgid == gid:
            grp_ws.add(wid)
        elif wgid:
            other_ws.add(wid)

    try:
        for pr in conn.execute("SELECT id, workspace_id, group_id, domain FROM projects;").fetchall():
            pid = str(pr["id"] or "").strip()
            pwid = str(pr["workspace_id"] or "").strip()
            pgid = str(pr["group_id"] or "").strip()
            if pgid == gid or (pwid and pwid in grp_ws):
                grp_projs.add(pid)
            elif (pgid and pgid != gid) or (pwid and pwid in other_ws):
                other_projs.add(pid)
    except sqlite3.OperationalError:
        pass

    return {
        "group_id": gid,
        "is_research_group": is_research_group,
        "workspace_ids": grp_ws,
        "other_workspace_ids": other_ws - grp_ws,
        "group_paths": list(dict.fromkeys(grp_paths)),
        "other_paths": [p for p in dict.fromkeys(other_paths) if p not in grp_paths],
        "project_ids": grp_projs,
        "other_project_ids": other_projs - grp_projs,
    }


def _norm_title_for_stack(title: str) -> str:
    s = unicodedata.normalize("NFKC", title or "").strip().lower()
    return " ".join(s.split())


def _norm_stem_for_stack(abs_path: Path, rel_path: str) -> tuple[str, bool]:
    """Return `(normalized_stem, is_generic_entry)`."""
    raw_stem = unicodedata.normalize("NFKC", abs_path.stem).strip().lower()
    stripped = _RE_STACK_SUFFIX.sub("", raw_stem).strip("_- ")
    clean = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", stripped).strip("_") or raw_stem
    if clean in _GENERIC_ENTRY_STEMS:
        rel_parts = [p.lower() for p in rel_path.replace("\\", "/").split("/") if p]
        parent_chain = [p for p in rel_parts[:-1] if p not in _GENERIC_PARENT_DIRS and p != "dist"]
        identity = "__".join(parent_chain[-2:]) if parent_chain else abs_path.parent.name.lower()
        identity = re.sub(r"[^a-z0-9\u4e00-\u9fff_]+", "-", identity).strip("-") or clean
        return identity, True
    return clean, False


def _dom_feature_vec(features: dict[str, Any]) -> tuple[float, ...]:
    return (
        math.log1p(float(features.get("n_canvas", 0))),
        math.log1p(float(features.get("n_svg", 0))),
        math.log1p(float(features.get("n_input", 0))),
        math.log1p(float(features.get("n_button", 0))),
        math.log1p(float(features.get("n_ev", 0))),
        math.log1p(float(features.get("eff_js_bytes", 0)) / 1000.0),
    )


def _cosine_sim(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _is_delimited_prefix(short: str, long: str, sep_chars: str) -> bool:
    if not short or len(short) >= len(long):
        return False
    if not long.startswith(short):
        return False
    nxt = long[len(short) :].lstrip()
    if not nxt:
        return False
    return nxt[0] in sep_chars or long[len(short)] in sep_chars


def _can_stack_pair_meta(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Domain-agnostic syntactic + DOM-structural predicate deciding whether A and B are sibling versions."""
    if a["group_id"] != b["group_id"]:
        return False
    if a["project_id"] and b["project_id"] and a["project_id"] != b["project_id"]:
        return False

    if a["stack_key"] and a["stack_key"] == b["stack_key"]:
        return True

    ta, tb = a["norm_title"], b["norm_title"]
    sa, gen_a = a["norm_stem"], a["is_generic"]
    sb, gen_b = b["norm_stem"], b["is_generic"]

    dir_a, dir_b = a["dir_norm"], b["dir_norm"]
    same_dir = bool(dir_a and dir_a == dir_b)
    same_parent_tree = same_dir or (
        bool(dir_a and dir_b)
        and (dir_a.startswith(dir_b + "/") or dir_b.startswith(dir_a + "/"))
    )

    ids_a: set[str] = a["dom_ids"]
    ids_b: set[str] = b["dom_ids"]
    id_jacc = _jaccard(ids_a, ids_b)
    vec_cos = _cosine_sim(a["feat_vec"], b["feat_vec"])

    if ta and tb and ta == tb and len(ta) >= 6:
        if same_parent_tree or id_jacc >= 0.45 or vec_cos >= 0.88:
            return True

    if ta and tb:
        short_t, long_t = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if len(short_t) >= 6 and (len(short_t) / len(long_t)) >= 0.48:
            if _is_delimited_prefix(short_t, long_t, "·—–|:-：( "):
                if same_parent_tree or id_jacc >= 0.40 or vec_cos >= 0.90:
                    return True

    if same_dir and not gen_a and not gen_b:
        if sa == sb and len(sa) >= 4:
            return True
        short_s, long_s = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
        if len(short_s) >= 5 and (len(short_s) / len(long_s)) >= 0.50:
            if _is_delimited_prefix(short_s, long_s, "_-. ") and (id_jacc >= 0.35 or vec_cos >= 0.90):
                return True

    if len(ids_a & ids_b) >= 4 and id_jacc >= 0.72 and vec_cos >= 0.95:
        return True

    return False


def _consolidate_sibling_stack_keys(items: list[dict[str, Any]]) -> None:
    """Domain-agnostic Union-Find consolidation for sibling/versioned WebApps (zero hardcoded mode words)."""
    eligible = [it for it in items if not it.get("custom_stack_key")]
    n = len(eligible)
    if n < 2:
        return

    metas: list[dict[str, Any]] = []
    for it in eligible:
        abs_str = str(it.get("abs_path") or "")
        abs_p = Path(strip_win_extended_prefix(abs_str))
        rel_str = str(it.get("rel_path") or it.get("name") or abs_p.name)

        dom_ids_raw = it.get("_dom_ids")
        if dom_ids_raw is None:
            dom_ids_raw = it.get("dom_ids")
        features_raw = it.get("_features")
        if features_raw is None:
            features_raw = it.get("features")

        if (dom_ids_raw is None or features_raw is None) and abs_str and os.path.isfile(str(abs_p)):
            cls = classify_html_document(
                abs_p,
                rel_path=rel_str,
                source_origin=str(it.get("source_origin") or "workspace"),
            )
            if dom_ids_raw is None:
                dom_ids_raw = cls.get("dom_ids") or ()
            if features_raw is None:
                features_raw = cls.get("features") or {}

        norm_stem, is_gen = _norm_stem_for_stack(abs_p, rel_str)
        metas.append(
            {
                "group_id": str(it.get("workspace_group_id") or ""),
                "project_id": str(it.get("project_id") or ""),
                "stack_key": str(it.get("stack_key") or ""),
                "norm_title": _norm_title_for_stack(str(it.get("title") or "")),
                "norm_stem": norm_stem,
                "is_generic": is_gen,
                "dir_norm": _norm_fs_dir_key(abs_p.parent),
                "dom_ids": set(dom_ids_raw or ()),
                "feat_vec": _dom_feature_vec(features_raw or {}),
            }
        )

    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: int, y: int) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(n):
        mi = metas[i]
        for j in range(i + 1, n):
            if _find(i) == _find(j):
                continue
            if _can_stack_pair_meta(mi, metas[j]):
                _union(i, j)

    comps: dict[int, list[int]] = {}
    for i in range(n):
        comps.setdefault(_find(i), []).append(i)

    for idxs in comps.values():
        if len(idxs) < 2:
            continue
        # Deterministic canonical anchor: prefer non-generic entry with shortest clean title & filename
        anchor_i = min(
            idxs,
            key=lambda idx: (
                1 if metas[idx]["is_generic"] else 0,
                len(metas[idx]["norm_title"]) if metas[idx]["norm_title"] else 9999,
                len(str(eligible[idx].get("name") or "")),
                str(eligible[idx].get("stack_key") or ""),
            ),
        )
        canonical_key = str(eligible[anchor_i].get("stack_key") or eligible[anchor_i].get("id") or "")
        for idx in idxs:
            eligible[idx]["stack_key"] = canonical_key


def list_project_web_apps(
    conn: sqlite3.Connection,
    *,
    project_id: str | None = None,
    group_id: str | None = None,
    workspace_id: str | None = None,
    query: str | None = None,
    tag: str | None = None,
    source_origin: str | None = None,
    include_hidden: bool = False,
    limit: int = 200,
    auto_sync_if_empty: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    db_k = _conn_db_key(conn)
    if (db_k not in _OVERRIDE_COLS_READY_DBS and db_k not in _RO_SCHEMA_CHECKED_DBS) or db_k.startswith("mem:"):
        try:
            ensure_migrations(conn)
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() and not db_k.startswith("mem:"):
                _RO_SCHEMA_CHECKED_DBS.add(db_k)
        _ensure_web_app_override_columns(conn)

    cnt_row = conn.execute("SELECT COUNT(*) AS c FROM web_apps WHERE is_missing = 0;").fetchone()
    if auto_sync_if_empty and (not cnt_row or int(cnt_row["c"] or 0) == 0):
        sync_web_apps(conn, db_path=db_path, queue_previews=True, force_previews=False)

    project_rows: dict[str, dict[str, Any]] = {
        str(r["id"]): {
            "id": str(r["id"]),
            "name": str(r["name"] or r["id"]),
            "short_label": str(r["short_label"] or r["name"] or r["id"]),
            "workspace_id": str(r["workspace_id"] or "") if "workspace_id" in r.keys() else "",
        }
        for r in conn.execute("SELECT id, name, short_label, workspace_id FROM projects;").fetchall()
    }

    try:
        rows = conn.execute(
            """
            SELECT w.*,
                   f.workspace_id AS file_workspace_id,
                   o.custom_title, o.custom_project_id, o.user_tags_json, o.user_note,
                   o.is_pinned AS ov_pinned, o.is_canonical AS ov_canonical, o.is_hidden AS ov_hidden,
                   COALESCE(o.override_origin, 'human') AS ov_origin,
                   o.custom_stack_key AS ov_stack_key
            FROM web_apps w
            LEFT JOIN files f ON f.id = w.file_id
            LEFT JOIN web_app_overrides o ON o.app_id = w.id
            WHERE w.is_missing = 0
            ORDER BY w.updated_at DESC, w.name ASC;
            """
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            """
            SELECT w.*,
                   NULL AS file_workspace_id,
                   o.custom_title, o.custom_project_id, o.user_tags_json, o.user_note,
                   o.is_pinned AS ov_pinned, o.is_canonical AS ov_canonical, o.is_hidden AS ov_hidden,
                   'human' AS ov_origin,
                   NULL AS ov_stack_key
            FROM web_apps w
            LEFT JOIN web_app_overrides o ON o.app_id = w.id
            WHERE w.is_missing = 0
            ORDER BY w.updated_at DESC, w.name ASC;
            """
        ).fetchall()

    ws_to_group, groups_by_id = _load_workspace_group_maps(conn)
    ws_root_list: list[tuple[str, str]] = []
    try:
        for wr in conn.execute("SELECT id, root_path FROM workspaces;").fetchall():
            wid = str(wr["id"] or "").strip()
            r_norm = _norm_fs_dir_key(wr["root_path"])
            if wid and r_norm:
                ws_root_list.append((r_norm, wid))
        ws_root_list.sort(key=lambda x: len(x[0]), reverse=True)
    except sqlite3.OperationalError:
        pass
    group_scope = _resolve_group_scope_for_web_apps(
        conn, group_id, ws_to_group=ws_to_group, groups_by_id=groups_by_id
    )
    ws_filter = (workspace_id or "").strip()

    # Ensure preview cache directory exists once before per-row loop
    APP_PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    profile_vis_map = get_taxonomy_rules().get("project_visual_identity") or {}

    # Step 1: Hydrate raw items, enforce structural purity + blank-preview guard, & verify preview status
    raw_items: list[dict[str, Any]] = []
    previews_blank_filtered = 0
    for r in rows:
        app_id = str(r["id"])
        sha = str(r["sha256"] or "")
        abs_str = str(r["abs_path"] or "")
        rel_str = str(r["rel_path"] or "")
        abs_clean = strip_win_extended_prefix(abs_str)
        abs_p = Path(abs_clean)
        origin = str(r["source_origin"] or "workspace")
        is_pinned = bool(int(r["ov_pinned"] or 0))
        ov_origin = str(r["ov_origin"] or "human").lower()
        is_human_pinned = is_pinned and ov_origin == "human"

        # Structural purity safety net: never leak vendored/static-doc/static-report HTML into AppsHub
        # unless explicitly human-pinned (`human > agent > auto`)!
        cls_live: dict[str, Any] | None = None
        if not is_human_pinned:
            if is_excluded_webapp_path(rel_path=rel_str, abs_path=abs_str)[0]:
                continue
            if os.path.isfile(abs_clean):
                cls_live = classify_html_document(abs_p, rel_path=rel_str, source_origin=origin)
                if not cls_live["is_interactive_app"]:
                    continue
            elif str(r["app_kind"] or "") == "visual_report":
                continue

        raw_title = str(r["title"] or r["name"])
        custom_title = str(r["custom_title"]).strip() if r["custom_title"] else None
        eff_title = custom_title or raw_title

        custom_proj = str(r["custom_project_id"]).strip() if r["custom_project_id"] else None
        eff_proj_id = custom_proj if custom_proj is not None else (str(r["project_id"]) if r["project_id"] else None)
        p_ident = _get_project_identity(eff_proj_id, project_rows, profile_vis=profile_vis_map)

        abs_norm_l = _norm_fs_dir_key(abs_clean)
        eff_ws_id = (
            str(r["file_workspace_id"] or "").strip()
            or (project_rows.get(eff_proj_id, {}).get("workspace_id", "") if eff_proj_id else "")
        )
        if not eff_ws_id and abs_norm_l:
            for r_norm, wid in ws_root_list:
                if _path_matches_dir_prefix(abs_norm_l, r_norm):
                    eff_ws_id = wid
                    break
        if not eff_ws_id and origin == "workspace":
            eff_ws_id = DEFAULT_CORPUS_WORKSPACE_ID
        eff_group_id = ws_to_group.get(eff_ws_id, "")
        if not eff_group_id and groups_by_id:
            for g_id_cand, ginfo in groups_by_id.items():
                if any(_path_matches_dir_prefix(abs_norm_l, gp) for gp in (ginfo.get("paths") or ())):
                    eff_group_id = g_id_cand
                    break

        # Workspace / Group isolation filter
        if ws_filter and eff_ws_id != ws_filter:
            continue
        if group_scope is not None:
            g_ws = group_scope["workspace_ids"]
            o_ws = group_scope["other_workspace_ids"]
            g_pr = group_scope["project_ids"]
            o_pr = group_scope["other_project_ids"]
            g_paths = group_scope["group_paths"]
            o_paths = group_scope["other_paths"]
            in_grp_path = any(_path_matches_dir_prefix(abs_norm_l, gp) for gp in g_paths)
            in_other_path = any(_path_matches_dir_prefix(abs_norm_l, op) for op in o_paths)
            if group_scope["is_research_group"]:
                if (
                    (eff_ws_id and eff_ws_id in o_ws)
                    or (eff_proj_id and eff_proj_id in o_pr)
                    or (in_other_path and not in_grp_path)
                ):
                    continue
            else:
                in_grp = (
                    (eff_ws_id and eff_ws_id in g_ws)
                    or (eff_proj_id and eff_proj_id in g_pr)
                    or in_grp_path
                )
                if not in_grp:
                    continue

        auto_tags: list[str] = []
        try:
            parsed_at = json.loads(str(r["auto_tags_json"] or "[]"))
            if isinstance(parsed_at, list):
                auto_tags = [str(x).strip() for x in parsed_at if str(x).strip()]
        except Exception:
            pass

        user_tags: list[str] = []
        if r["user_tags_json"]:
            try:
                parsed_ut = json.loads(str(r["user_tags_json"]))
                if isinstance(parsed_ut, list):
                    user_tags = [str(x).strip() for x in parsed_ut if str(x).strip()]
            except Exception:
                pass

        merged_tags = list(dict.fromkeys([*user_tags, *auto_tags]))

        is_canonical = bool(int(r["ov_canonical"])) if r["ov_canonical"] is not None else bool(int(r["is_canonical"] or 0))
        is_hidden = bool(int(r["ov_hidden"] or 0))
        is_verified = bool(int(r["is_verified"] or 0))

        # Reconcile preview status with disk cache AND blank-image check (single stat per candidate)
        prev_status = str(r["preview_status"] or "pending")
        prev_path = str(r["preview_path"] or "")
        cache_key = (sha or "").strip().lower()[:16] or hashlib.sha1((app_id or "app").encode("utf-8")).hexdigest()[:16]
        cached_png = APP_PREVIEWS_DIR / f"{cache_key}.png"
        try:
            cached_sz = cached_png.stat().st_size
        except OSError:
            cached_sz = 0
        if cached_sz > 1024:
            if is_cached_preview_blank(cached_png):
                prev_status = "blank"
                prev_path = ""
            else:
                prev_status = "ready"
                prev_path = str(cached_png)
        else:
            prev_sz = 0
            if prev_path:
                try:
                    prev_sz = os.path.getsize(prev_path)
                except OSError:
                    prev_sz = 0
            if prev_sz > 1024:
                if is_cached_preview_blank(prev_path):
                    prev_status = "blank"
                    prev_path = ""
                else:
                    prev_status = "ready"
            elif prev_status == "ready":
                prev_status = "pending"

        # Never surface verified blank white preview apps unless explicitly hidden-included or human-pinned
        if prev_status == "blank" and not is_human_pinned and not include_hidden:
            previews_blank_filtered += 1
            continue

        sess_id = str(r["source_session_id"]) if r["source_session_id"] else None
        sess_title = str(r["source_session_title"] or "").strip() or None
        sess_uri = _session_uri_from_id(sess_id)
        name = str(r["name"] or abs_p.name)
        ver_qs = sha[:8] if sha else "1"
        preview_url = f"/api/apps/web/preview/{app_id}?v={ver_qs}"
        serve_url = f"/api/apps/serve/{app_id}/{quote(name)}"

        # Use live-reclassified kind if DB still had stale `visual_report` on an interactive SVG tool
        eff_app_kind = str(r["app_kind"] or "web_app")
        if cls_live is not None and eff_app_kind == "visual_report" and cls_live.get("is_interactive_app"):
            eff_app_kind = str(cls_live.get("app_kind") or "interactive_tool")
        eff_app_kind_label = WEB_APP_KIND_LABELS.get(eff_app_kind, str(r["app_kind_label"] or "交互网页应用"))

        # Recompute canonical stack_key cleanly (fixing old `stack-general-index` & cross-dir variants)
        custom_stack_key = str(r["ov_stack_key"]).strip() if r["ov_stack_key"] else None
        if custom_stack_key:
            stack_key = custom_stack_key
        else:
            stack_key, _ = _compute_stack_key_and_title(
                abs_p,
                rel_str,
                eff_title,
                eff_proj_id,
                sess_id,
            )

        raw_items.append(
            {
                "id": app_id,
                "file_id": str(r["file_id"]) if r["file_id"] else None,
                "workspace_id": eff_ws_id or None,
                "workspace_group_id": eff_group_id or None,
                "name": name,
                "title": eff_title,
                "raw_title": raw_title,
                "custom_title": custom_title,
                "summary": str(r["summary"] or ""),
                "app_kind": eff_app_kind,
                "app_kind_label": eff_app_kind_label,
                "source_origin": origin,
                "source_origin_label": SOURCE_ORIGIN_LABELS.get(origin, "本地工作区"),
                "project_id": p_ident["project_id"],
                "custom_project_id": custom_proj,
                "project_name": p_ident["project_name"],
                "project_short_name": p_ident["project_short_name"],
                "project_color": p_ident["project_color"],
                "project_shape": p_ident["project_shape"],
                "source_session_id": sess_id,
                "source_session_title": sess_title,
                "source_session_uri": sess_uri,
                "rel_path": rel_str,
                "abs_path": abs_str,
                "sha256": sha,
                "size_bytes": int(r["size_bytes"] or 0),
                "created_at": str(r["created_at"] or ""),
                "updated_at": str(r["updated_at"] or ""),
                "mtime_iso": str(r["updated_at"] or ""),
                "auto_tags": auto_tags,
                "user_tags": user_tags,
                "tags": merged_tags,
                "user_note": str(r["user_note"] or ""),
                "stack_key": stack_key,
                "custom_stack_key": custom_stack_key,
                "override_origin": ov_origin if (r["ov_pinned"] is not None or r["ov_hidden"] is not None or custom_title or custom_proj or custom_stack_key) else None,
                "duplicate_count": 0,
                "duplicate_paths": [],
                "is_pinned": is_pinned,
                "is_canonical": is_canonical,
                "is_verified": is_verified,
                "is_hidden": is_hidden,
                "serve_url": serve_url,
                "preview_url": preview_url,
                "thumb_url": preview_url,
                "preview_status": prev_status,
                "preview_updated_at": str(r["preview_updated_at"] or "") or None,
                "_dom_ids": cls_live.get("dom_ids") if cls_live is not None else None,
                "_features": cls_live.get("features") if cls_live is not None else None,
            }
        )

    # Step 2: Exact SHA-256 deduplication (collapse identical file copies into 1 primary logical app)
    sha_groups: dict[str, list[dict[str, Any]]] = {}
    for it in raw_items:
        skey = it["sha256"] or it["id"]
        sha_groups.setdefault(skey, []).append(it)

    deduped_all: list[dict[str, Any]] = []
    collapsed_duplicates = 0
    for grp in sha_groups.values():
        grp.sort(key=_primary_rank_tuple)
        primary = dict(grp[0])
        if len(grp) > 1:
            extra_dups_n = len(grp) - 1
            collapsed_duplicates += extra_dups_n
            primary["duplicate_count"] = extra_dups_n
            primary["duplicate_paths"] = [g["abs_path"] for g in grp[1:]]
            # Preserve earliest created_at and any linked file_id / session / verification across copies
            primary["created_at"] = min(g["created_at"] for g in grp if g["created_at"]) if any(g["created_at"] for g in grp) else primary["created_at"]
            primary["updated_at"] = max(g["updated_at"] for g in grp if g["updated_at"]) if any(g["updated_at"] for g in grp) else primary["updated_at"]
            primary["mtime_iso"] = primary["updated_at"]
            if not primary["file_id"]:
                primary["file_id"] = next((g["file_id"] for g in grp if g["file_id"]), None)
            if not primary["source_session_id"]:
                src_g = next((g for g in grp if g["source_session_id"]), None)
                if src_g:
                    primary["source_session_id"] = src_g["source_session_id"]
                    primary["source_session_title"] = src_g["source_session_title"]
                    primary["source_session_uri"] = src_g["source_session_uri"]
            primary["is_verified"] = any(g["is_verified"] for g in grp)
            primary["is_pinned"] = any(g["is_pinned"] for g in grp)
            if any(g["preview_status"] == "ready" for g in grp):
                primary["preview_status"] = "ready"
        deduped_all.append(primary)

    # Step 2b: Domain-agnostic Union-Find sibling/variant stack consolidation
    _consolidate_sibling_stack_keys(deduped_all)
    for it in deduped_all:
        it.pop("_dom_ids", None)
        it.pop("_features", None)

    # Global unfiltered hidden count and facet summaries (before query/project/tag filter)
    hidden_count_total = sum(1 for x in deduped_all if x["is_hidden"])
    base_visible = deduped_all if include_hidden else [x for x in deduped_all if not x["is_hidden"]]

    # Build stacks BEFORE search filter so stack metadata stays consistent, then filter cleanly
    q_low = (query or "").strip().lower()
    tag_f = (tag or "").strip().lower()
    origin_f = (source_origin or "").strip().lower()

    def _matches_filters(it: dict[str, Any]) -> bool:
        if project_id:
            if project_id == "__unassigned__":
                if it["project_id"] is not None:
                    return False
            elif it["project_id"] != project_id:
                return False
        if origin_f and origin_f != "all" and it["source_origin"].lower() != origin_f:
            return False
        if tag_f and not any(t.lower() == tag_f for t in it["tags"]):
            return False
        if q_low:
            hay = " ".join(
                [
                    it["title"],
                    it["raw_title"],
                    it["name"],
                    it["summary"],
                    it["project_name"],
                    it["project_short_name"],
                    it["source_session_title"] or "",
                    " ".join(it["tags"]),
                    it["user_note"],
                    it["rel_path"],
                ]
            ).lower()
            if not all(tok in hay for tok in q_low.split()):
                return False
        return True

    # Track whether a stack has hidden versions in the full set
    hidden_by_stack: dict[str, bool] = {}
    for it in deduped_all:
        if it["is_hidden"]:
            hidden_by_stack[it["stack_key"]] = True

    filtered_items = [it for it in base_visible if _matches_filters(it)]
    filtered_items.sort(key=_version_sort_key)
    if limit > 0:
        filtered_items = filtered_items[:limit]

    # Step 3: Group filtered items into multi-version `stacks[]`
    stack_buckets: dict[str, list[dict[str, Any]]] = {}
    for it in filtered_items:
        sk = it["stack_key"] or it["id"]
        stack_buckets.setdefault(sk, []).append(it)

    stacks: list[dict[str, Any]] = []
    for sk, versions in stack_buckets.items():
        versions.sort(key=_version_sort_key)
        prim = versions[0]
        if prim["custom_title"]:
            stack_title = prim["custom_title"]
        elif len(versions) > 1:
            shortest_v_title = min((v["title"] for v in versions if v.get("title")), key=len, default=prim["title"])
            stack_title = _clean_stack_title(shortest_v_title) or shortest_v_title
        else:
            stack_title = prim["title"]
        union_tags: list[str] = []
        for v in versions:
            for t in v["tags"]:
                if t not in union_tags and len(union_tags) < 6:
                    union_tags.append(t)

        earliest_c = min((v["created_at"] for v in versions if v["created_at"]), default=prim["created_at"])
        latest_u = max((v["updated_at"] for v in versions if v["updated_at"]), default=prim["updated_at"])
        extra_dups = sum(max(0, int(v["duplicate_count"] or 0)) for v in versions)
        src_sess_v = next((v for v in versions if v["source_session_id"]), prim)

        stacks.append(
            {
                "stack_id": sk,
                "stack_title": stack_title,
                "project_id": prim["project_id"],
                "project_name": prim["project_name"],
                "project_short_name": prim["project_short_name"],
                "project_color": prim["project_color"],
                "project_shape": prim["project_shape"],
                "app_kind": prim["app_kind"],
                "app_kind_label": prim["app_kind_label"],
                "primary_app": prim,
                "versions": versions,
                "version_count": len(versions),
                "duplicate_count": extra_dups,
                "latest_updated_at": latest_u,
                "earliest_created_at": earliest_c,
                "tags": union_tags,
                "source_session_id": src_sess_v["source_session_id"],
                "source_session_title": src_sess_v["source_session_title"],
                "source_session_uri": src_sess_v["source_session_uri"],
                "is_pinned": any(v["is_pinned"] for v in versions),
                "has_hidden_versions": bool(hidden_by_stack.get(sk, False)),
            }
        )

    def _stack_sort_key(st: dict[str, Any]) -> tuple[Any, ...]:
        try:
            ts = datetime.fromisoformat(str(st["latest_updated_at"]).replace("Z", "+00:00")).timestamp()
        except Exception:
            ts = 0.0
        return (
            0 if st["is_pinned"] else 1,
            0 if st["primary_app"].get("is_verified") else 1,
            -ts,
            st["stack_title"],
        )

    stacks.sort(key=_stack_sort_key)

    # Project & tag facets computed over `base_visible` so filter pills remain complete
    proj_facet: dict[str, dict[str, Any]] = {}
    proj_stacks_seen: dict[str, set[str]] = {}
    tag_counts: dict[str, int] = {}
    by_origin: dict[str, int] = {}
    previews_ready = 0
    previews_pending = 0
    previews_failed = 0

    for it in base_visible:
        pkey = it["project_id"] or "__unassigned__"
        if pkey not in proj_facet:
            proj_facet[pkey] = {
                "project_id": it["project_id"],
                "project_name": it["project_name"],
                "project_short_name": it["project_short_name"],
                "project_color": it["project_color"],
                "project_shape": it["project_shape"],
                "count": 0,
                "stack_count": 0,
            }
            proj_stacks_seen[pkey] = set()
        proj_facet[pkey]["count"] += 1
        proj_stacks_seen[pkey].add(it["stack_key"] or it["id"])

        for t in it["tags"]:
            tag_counts[t] = tag_counts.get(t, 0) + 1
        by_origin[it["source_origin"]] = by_origin.get(it["source_origin"], 0) + 1

        ps = it["preview_status"]
        if ps == "ready":
            previews_ready += 1
        elif ps == "failed":
            previews_failed += 1
        else:
            previews_pending += 1

    for pkey, st_set in proj_stacks_seen.items():
        proj_facet[pkey]["stack_count"] = len(st_set)

    projects_list = sorted(
        proj_facet.values(),
        key=lambda x: (-x["stack_count"], -x["count"], x["project_short_name"]),
    )
    tags_list = [
        {"tag": t, "count": c}
        for t, c in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    worker_status = get_preview_worker(db_path).status(conn)
    worker_status["ready"] = previews_ready
    worker_status["pending"] = previews_pending
    worker_status["failed"] = previews_failed

    return {
        "ok": True,
        "total": len(filtered_items),
        "total_stacks": len(stacks),
        "hidden_count": hidden_count_total,
        "projects": projects_list,
        "tags": tags_list,
        "stats": {
            "total_apps": len(base_visible),
            "total_stacks": len({it["stack_key"] or it["id"] for it in base_visible}),
            "multi_version_stacks": sum(1 for st in stacks if st["version_count"] > 1),
            "collapsed_duplicates": collapsed_duplicates,
            "hidden_count": hidden_count_total,
            "by_origin": by_origin,
            "previews_ready": previews_ready,
            "previews_pending": previews_pending,
            "previews_failed": previews_failed,
            "previews_blank_filtered": previews_blank_filtered,
        },
        "preview_queue": worker_status,
        "stacks": stacks,
        "items": filtered_items,
    }


def patch_web_app(
    conn: sqlite3.Connection,
    app_id: str,
    *,
    custom_title: str | None = None,
    custom_project_id: str | None = None,
    custom_stack_key: str | None = None,
    user_tags: list[str] | None = None,
    user_note: str | None = None,
    is_pinned: bool | None = None,
    is_canonical: bool | None = None,
    is_hidden: bool | None = None,
    origin: str = "human",
    fields_set: set[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Persist human-AI curation overrides for a Project Web App (`human > agent > auto`)."""
    db_k = _conn_db_key(conn)
    if (db_k not in _OVERRIDE_COLS_READY_DBS and db_k not in _RO_SCHEMA_CHECKED_DBS) or db_k.startswith("mem:"):
        try:
            ensure_migrations(conn)
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() and not db_k.startswith("mem:"):
                _RO_SCHEMA_CHECKED_DBS.add(db_k)
        _ensure_web_app_override_columns(conn)
    row = conn.execute("SELECT * FROM web_apps WHERE id = ? OR file_id = ? LIMIT 1;", (app_id, app_id)).fetchone()
    if row is None:
        raise KeyError(f"Web app not found: {app_id}")

    real_id = str(row["id"])
    eff_origin = "agent" if str(origin or "").strip().lower() == "agent" else "human"
    stack_key = str(row["stack_key"] or "")
    prev_ov = conn.execute("SELECT * FROM web_app_overrides WHERE app_id = ?;", (real_id,)).fetchone()
    prev_origin = (
        str(prev_ov["override_origin"] or "human").lower()
        if (prev_ov is not None and "override_origin" in prev_ov.keys())
        else ("human" if prev_ov is not None else "")
    )
    human_protected = bool(prev_ov is not None and prev_origin == "human" and eff_origin == "agent")

    fset = fields_set if fields_set is not None else {
        k
        for k, v in (
            ("custom_title", custom_title),
            ("custom_project_id", custom_project_id),
            ("custom_stack_key", custom_stack_key),
            ("user_tags", user_tags),
            ("user_note", user_note),
            ("is_pinned", is_pinned),
            ("is_canonical", is_canonical),
            ("is_hidden", is_hidden),
        )
        if v is not None
    }

    blocked_fields: list[str] = []

    def _can_write(field_name: str, prev_val: Any) -> bool:
        if human_protected and prev_val is not None:
            blocked_fields.append(field_name)
            return False
        return True

    new_title = prev_ov["custom_title"] if prev_ov else None
    if "custom_title" in fset and _can_write("custom_title", new_title):
        new_title = (custom_title or "").strip() or None

    new_proj = prev_ov["custom_project_id"] if prev_ov else None
    if "custom_project_id" in fset and _can_write("custom_project_id", new_proj):
        new_proj = (custom_project_id or "").strip() or None

    prev_sk = prev_ov["custom_stack_key"] if (prev_ov and "custom_stack_key" in prev_ov.keys()) else None
    new_stack_key = prev_sk
    if "custom_stack_key" in fset and _can_write("custom_stack_key", prev_sk):
        new_stack_key = (custom_stack_key or "").strip() or None

    new_tags_json = prev_ov["user_tags_json"] if prev_ov else None
    if "user_tags" in fset and _can_write("user_tags", new_tags_json):
        if user_tags is None:
            new_tags_json = None
        else:
            cleaned = list(dict.fromkeys(str(t).strip() for t in user_tags if str(t).strip()))[:12]
            new_tags_json = json.dumps(cleaned, ensure_ascii=False)

    new_note = prev_ov["user_note"] if prev_ov else None
    if "user_note" in fset and _can_write("user_note", new_note):
        new_note = (user_note or "").strip()

    new_pinned = prev_ov["is_pinned"] if prev_ov else None
    if "is_pinned" in fset and _can_write("is_pinned", new_pinned):
        new_pinned = None if is_pinned is None else (1 if is_pinned else 0)

    new_canon = prev_ov["is_canonical"] if prev_ov else None
    if "is_canonical" in fset and _can_write("is_canonical", new_canon):
        new_canon = None if is_canonical is None else (1 if is_canonical else 0)

    new_hidden = prev_ov["is_hidden"] if prev_ov else None
    if "is_hidden" in fset and _can_write("is_hidden", new_hidden):
        new_hidden = None if is_hidden is None else (1 if is_hidden else 0)

    stored_origin = "human" if (eff_origin == "human" or prev_origin == "human") else "agent"
    now_iso = utc_now_iso()

    # Promoting a version to canonical demotes sibling versions in the same stack cleanly
    eff_sk_for_demote = new_stack_key or stack_key
    if "is_canonical" in fset and is_canonical is True and eff_sk_for_demote and not human_protected:
        sibs = conn.execute(
            "SELECT id FROM web_apps WHERE stack_key = ? AND id != ?;",
            (eff_sk_for_demote, real_id),
        ).fetchall()
        for s in sibs:
            sid = str(s["id"])
            conn.execute(
                """
                INSERT INTO web_app_overrides (app_id, is_canonical, override_origin, updated_at)
                VALUES (?, 0, ?, ?)
                ON CONFLICT(app_id) DO UPDATE SET
                    is_canonical = CASE WHEN web_app_overrides.override_origin = 'human' AND excluded.override_origin = 'agent' THEN web_app_overrides.is_canonical ELSE 0 END,
                    updated_at = excluded.updated_at;
                """,
                (sid, stored_origin, now_iso),
            )

    conn.execute(
        """
        INSERT INTO web_app_overrides (
            app_id, custom_title, custom_project_id, custom_stack_key, user_tags_json, user_note,
            is_pinned, is_canonical, is_hidden, override_origin, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(app_id) DO UPDATE SET
            custom_title = excluded.custom_title,
            custom_project_id = excluded.custom_project_id,
            custom_stack_key = excluded.custom_stack_key,
            user_tags_json = excluded.user_tags_json,
            user_note = excluded.user_note,
            is_pinned = excluded.is_pinned,
            is_canonical = excluded.is_canonical,
            is_hidden = excluded.is_hidden,
            override_origin = excluded.override_origin,
            updated_at = excluded.updated_at;
        """,
        (
            real_id,
            new_title,
            new_proj,
            new_stack_key,
            new_tags_json,
            new_note,
            new_pinned,
            new_canon,
            new_hidden,
            stored_origin,
            now_iso,
        ),
    )
    # If human explicitly pinned an item previously marked missing, restore visibility cleanly
    if eff_origin == "human" and new_pinned == 1 and int(row["is_missing"] or 0) == 1:
        conn.execute("UPDATE web_apps SET is_missing = 0 WHERE id = ?;", (real_id,))
    conn.commit()

    full = list_project_web_apps(conn, include_hidden=True, limit=300, auto_sync_if_empty=False, db_path=db_path)
    app_rec = next((x for x in full["items"] if x["id"] == real_id), None)
    stack_rec = next((st for st in full["stacks"] if any(v["id"] == real_id for v in st["versions"])), None)
    return {
        "ok": True,
        "app": app_rec,
        "stack": stack_rec,
        "override_origin": stored_origin,
        "blocked_by_human": bool(blocked_fields),
        "blocked_fields": blocked_fields,
    }


def resolve_web_app_file(
    conn: sqlite3.Connection,
    app_or_file_id: str,
    sub_path: str | None = None,
) -> tuple[Path, str, str | None] | None:
    """Safely resolve a registered web app HTML or sibling asset strictly under its parent folder.

    Returns `(target_path, mime, optional_wrapped_html_text)` and supports both `web_apps.id`
    (`wa-...`) and legacy `files.id`. Strictly read-only on source files.
    """
    abs_str: str | None = None
    title_hint = ""

    try:
        wrow = conn.execute(
            "SELECT abs_path, title FROM web_apps WHERE (id = ? OR file_id = ?) AND is_missing = 0 LIMIT 1;",
            (app_or_file_id, app_or_file_id),
        ).fetchone()
        if wrow:
            abs_str = str(wrow["abs_path"] or "")
            title_hint = str(wrow["title"] or "")
    except sqlite3.OperationalError:
        wrow = None

    if not abs_str:
        frow = conn.execute(
            "SELECT abs_path, is_excluded, name FROM files WHERE id = ?;",
            (app_or_file_id,),
        ).fetchone()
        if not frow or int(frow["is_excluded"] or 0) == 1:
            return None
        abs_str = str(frow["abs_path"] or "")
        title_hint = str(frow["name"] or "")

    html_p = Path(strip_win_extended_prefix(abs_str)).resolve(strict=False)
    if not html_p.exists() or not html_p.is_file():
        return None
    if is_privacy_excluded(str(html_p))[0]:
        return None

    base_dir = html_p.parent.resolve(strict=False)
    is_main_html = not sub_path or sub_path.strip("/") in ("", html_p.name)
    if is_main_html:
        target = html_p
    else:
        rel_clean = sub_path.lstrip("/").replace("\\", "/")
        if ".." in Path(rel_clean).parts:
            return None
        target = (base_dir / rel_clean).resolve(strict=False)
        try:
            target.relative_to(base_dir)
        except ValueError:
            return None
        if target.suffix.lower() not in _ALLOWED_WEB_ASSET_EXTS:
            return None
        if not target.exists() or not target.is_file():
            return None
        if is_privacy_excluded(str(target))[0]:
            return None

    mime, _ = mimetypes.guess_type(str(target))
    if not mime:
        mime = "text/html; charset=utf-8" if target.suffix.lower() in (".html", ".htm") else "application/octet-stream"
    elif mime == "text/html":
        mime = "text/html; charset=utf-8"

    wrapped_html: str | None = None
    if is_main_html and target.suffix.lower() in (".html", ".htm"):
        wrapped, needs_wrap = prepare_renderable_html(target, title_hint=title_hint)
        if needs_wrap and wrapped:
            wrapped_html = wrapped

    return target, mime, wrapped_html


def resolve_web_app_preview(
    conn: sqlite3.Connection,
    app_or_file_id: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve cached PNG preview path for a web app or queue rendering if still pending."""
    ensure_migrations(conn)
    row = conn.execute(
        "SELECT id, sha256, preview_path, preview_status FROM web_apps WHERE (id = ? OR file_id = ?) AND is_missing = 0 LIMIT 1;",
        (app_or_file_id, app_or_file_id),
    ).fetchone()
    if row is None:
        return {"found": False, "status": "not_found", "path": None, "etag": None}

    aid = str(row["id"])
    sha = str(row["sha256"] or "")
    cached_p = preview_cache_path(sha, app_id=aid)
    stored_p = Path(str(row["preview_path"])) if row["preview_path"] else None

    hit: Path | None = None
    if stored_p and stored_p.exists() and stored_p.stat().st_size > 1024 and not is_cached_preview_blank(stored_p):
        hit = stored_p
    elif cached_p.exists() and cached_p.stat().st_size > 1024 and not is_cached_preview_blank(cached_p):
        hit = cached_p

    if hit is not None:
        st = hit.stat()
        etag = f'"{sha[:12] or aid}-{st.st_size}-{int(st.st_mtime)}"'
        return {"found": True, "status": "ready", "path": hit, "etag": etag}

    cur_status = str(row["preview_status"] or "pending")
    if cur_status == "blank":
        return {
            "found": True,
            "status": "blank",
            "path": None,
            "etag": None,
            "browser_available": detect_headless_browser() is not None,
        }

    # Not yet rendered — queue asynchronously without blocking HTTP request
    worker = get_preview_worker(db_path)
    worker.enqueue([aid], force=False)
    if cur_status not in ("pending", "rendering", "failed"):
        cur_status = "pending"
    return {
        "found": True,
        "status": cur_status,
        "path": None,
        "etag": None,
        "browser_available": detect_headless_browser() is not None,
    }


# ---------------------------------------------------------------------------
# 2. Live Compute Ops Console (`lan-compute` state + telemetry + TCP check + handoffs)
# ---------------------------------------------------------------------------


def _parse_iso_age_seconds(iso_str: str | None) -> float | None:
    if not iso_str:
        return None
    try:
        s = str(iso_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return None


def _parse_scheduler_host_port(scheduler_uri: str | None) -> tuple[str, int]:
    raw = str(scheduler_uri or "").strip()
    if raw:
        try:
            u = urlparse(raw if "://" in raw else f"tcp://{raw}")
            if u.hostname and u.port:
                return str(u.hostname), int(u.port)
        except Exception:
            pass
    prof_sched = load_compute_profile().get("scheduler") or {}
    prof_host = str(prof_sched.get("host") or DEFAULT_SCHEDULER_HOST).strip() or DEFAULT_SCHEDULER_HOST
    prof_port = int(prof_sched.get("port") or DEFAULT_SCHEDULER_PORT)
    host = os.environ.get("LAN_COMPUTE_SCHEDULER_HOST", prof_host).strip() or prof_host
    try:
        port = int(os.environ.get("LAN_COMPUTE_SCHEDULER_PORT", str(prof_port)))
    except ValueError:
        port = prof_port
    return host, port


def _check_tcp_online(host: str, port: int, timeout_s: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout_s):
            return True
    except OSError:
        return False


def get_compute_console_state(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    if not is_compute_ops_enabled():
        return {
            "ok": True,
            "enabled": False,
            "available": False,
            "message": "Compute operations module is disabled. Enable optional_modules.compute_ops in Settings to monitor local/remote compute pools.",
            "is_live": False,
            "scheduler_online": False,
            "overall_pct": 0.0,
            "active_cores": 0,
            "total_cores": 0,
            "state_age_s": None,
            "telemetry_age_s": None,
            "active_job": None,
            "summary": {
                "total_core_hours": None,
                "effective_cores": None,
                "active_task_count": 0,
                "next_eta_hours": None,
                "totalCoreHours": None,
                "effectiveCores": None,
                "activeTaskCount": 0,
                "nextEtaHours": None,
            },
            "hosts": [],
            "live_tasks": [],
            "recent_completed": [],
            "eta_alerts": [],
            "handoffs": [],
            "remote_guides": [],
            "resource_pools": {},
            "jobs": [],
            "active_leases": [],
            "broker_warnings": [],
        }
    state = _read_json_safe(LAN_COMPUTE_CACHE_DIR / "state.json") or {}
    telemetry = _read_json_safe(LAN_COMPUTE_CACHE_DIR / "telemetry.json") or {}
    handoffs_dir = LAN_COMPUTE_CACHE_DIR / "handoffs"
    handoffs: list[dict[str, Any]] = []

    if handoffs_dir.exists():
        for fp in sorted(handoffs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            if fp.name.lower() == "latest.json":
                continue
            obj = _read_json_safe(fp)
            if not isinstance(obj, dict) or not obj.get("jobId"):
                continue
            hdir = Path(str(obj.get("handoffDir") or "")) if obj.get("handoffDir") else None
            summary_p = (hdir / "COMPUTE_RESULT_SUMMARY.md") if hdir else None
            runbook_p = Path(str(obj.get("runbookPath") or "")) if obj.get("runbookPath") else None
            spec_p = Path(str(obj.get("specPath") or "")) if obj.get("specPath") else None
            ops_id, ops_uri = _norm_session_ref(obj.get("opsConversationId"))
            handoffs.append(
                {
                    "job_id": str(obj.get("jobId") or ""),
                    "title": str(obj.get("title") or obj.get("jobId") or ""),
                    "created_at": str(obj.get("createdAt") or ""),
                    "handoff_dir": str(hdir) if hdir else "",
                    "runbook_path": str(runbook_p) if runbook_p and runbook_p.exists() else "",
                    "spec_path": str(spec_p) if spec_p and spec_p.exists() else "",
                    "summary_path": str(summary_p) if summary_p and summary_p.exists() else "",
                    "has_summary": bool(summary_p and summary_p.exists()),
                    "recommended_mode": str(obj.get("recommendedMode") or ""),
                    "case_count": int(obj.get("caseCount") or 0),
                    "ops_session_id": ops_id,
                    "ops_session_uri": ops_uri,
                }
            )

    sched_host, sched_port = _parse_scheduler_host_port(state.get("scheduler"))
    scheduler_online = _check_tcp_online(sched_host, sched_port, timeout_s=0.5)

    state_age_s = _parse_iso_age_seconds(state.get("updatedAt"))
    tele_age_s = _parse_iso_age_seconds(telemetry.get("updatedAt"))
    is_live = bool(
        (str(state.get("status") or "").lower() == "running" or scheduler_online)
        and (tele_age_s is None or tele_age_s < 300.0)
    )

    steps = state.get("steps") if isinstance(state.get("steps"), list) else []
    total_sum = sum(float(s.get("totalCount") or 0) for s in steps if isinstance(s, dict))
    done_sum = sum(
        float(s.get("totalCount") or 0) * (float(s.get("pct") or 0) / 100.0)
        for s in steps
        if isinstance(s, dict)
    )
    overall_pct = round((done_sum / total_sum) * 100.0, 1) if total_sum > 0 else 0.0

    # Evaluate ETA watchdog alerts across active tasks
    live_tasks_raw = telemetry.get("liveTasks") if isinstance(telemetry.get("liveTasks"), list) else []
    live_tasks: list[dict[str, Any]] = []
    eta_alerts: list[dict[str, Any]] = []
    for t in live_tasks_raw:
        if not isinstance(t, dict):
            continue
        eta_h = t.get("etaHours")
        eta_f = float(eta_h) if isinstance(eta_h, (int, float)) else None
        pct_f = float(t.get("pctEst") or 0.0)
        overrun = bool(eta_f is not None and eta_f >= 48.0)
        item = {
            "key": str(t.get("key") or t.get("label") or ""),
            "label": str(t.get("label") or t.get("key") or ""),
            "host": str(t.get("host") or ""),
            "worker": str(t.get("worker") or ""),
            "stage": str(t.get("which") or ""),
            "pct_est": round(pct_f, 2),
            "cpu_min": round(float(t.get("cpuMin") or 0.0), 1),
            "eta_hours": round(eta_f, 2) if eta_f is not None else None,
            "exact": bool(t.get("exact")),
            "last_ckpt_at": str(t.get("lastCkptAt") or ""),
            "steps_per_sec": float(t["stepsPerSec"]) if isinstance(t.get("stepsPerSec"), (int, float)) else None,
            "core_rate": float(t["coreRate"]) if isinstance(t.get("coreRate"), (int, float)) else None,
            "queued_count": int(t.get("queuedCount") or 0),
            "resumed_from_n": int(t.get("resumedFromN") or 0),
            "eta_overrun": overrun,
        }
        live_tasks.append(item)
        if overrun and eta_f is not None:
            eta_alerts.append(
                {
                    "task_key": item["key"],
                    "host": item["host"],
                    "pct_est": item["pct_est"],
                    "eta_hours": item["eta_hours"],
                    "message": f"{item['label']} 预计仍需 {item['eta_hours']:.1f} h（已完成 {item['pct_est']:.1f}%），建议评估算法加速或拆分步长。",
                }
            )

    # Merge worker slot counts (`processes`, `executing`) with per-host telemetry (`auxTempC`, `tempSource`)
    workers_raw = state.get("workers") if isinstance(state.get("workers"), list) else []
    active_raw = state.get("activeTasks") if isinstance(state.get("activeTasks"), list) else []
    worker_by_host: dict[str, dict[str, Any]] = {}
    for w in workers_raw:
        if isinstance(w, dict) and w.get("host"):
            hk = str(w["host"]).lower()
            host_active = sum(1 for a in active_raw if isinstance(a, dict) and str(a.get("host") or "").lower() == hk)
            procs = int(w.get("processes") or 0)
            exec_n = int(w.get("executing") or 0)
            if exec_n <= 0 and host_active > 0:
                exec_n = min(procs, host_active) if procs > 0 else host_active
            worker_by_host[hk] = {
                **w,
                "processes": procs,
                "executing": exec_n,
            }

    hosts_dict = telemetry.get("hosts") if isinstance(telemetry.get("hosts"), dict) else {}
    all_host_keys = list(dict.fromkeys([*worker_by_host.keys(), *[str(k).lower() for k in hosts_dict.keys()]]))
    hosts_list: list[dict[str, Any]] = []
    for hk in all_host_keys:
        hv = hosts_dict.get(hk) or next((v for k, v in hosts_dict.items() if str(k).lower() == hk), {}) or {}
        wv = worker_by_host.get(hk) or {}
        hosts_list.append(
            {
                "host": str(hv.get("host") or wv.get("host") or hk),
                "node": str(hv.get("node") or hv.get("host") or wv.get("host") or hk),
                "ip": str(hv.get("ip") or wv.get("ip") or ""),
                "cpu_model": str(hv.get("cpuModel") or ""),
                "cpu_pct": hv.get("cpuPct"),
                "cpu_freq_ghz": hv.get("cpuFreqGHz"),
                "cpu_temp_c": hv.get("cpuTempC"),
                "aux_temp_c": hv.get("auxTempC"),
                "temp_source": str(hv.get("tempSource") or ""),
                "cpu_power_w": hv.get("cpuPowerW"),
                "ram_used_gb": hv.get("ramUsedGB"),
                "ram_total_gb": hv.get("ramTotalGB") or wv.get("memoryLimitGB"),
                "ram_pct": hv.get("ramPct"),
                "worker_core_hours": hv.get("workerCoreHours"),
                "processes": int(wv.get("processes") or 0),
                "executing": int(wv.get("executing") or 0),
                "memory_used_mb": wv.get("memoryUsedMB"),
                "memory_limit_gb": wv.get("memoryLimitGB"),
                "updated_at": str(hv.get("updatedAt") or state.get("updatedAt") or ""),
            }
        )

    total_cores = sum(int(h.get("processes") or 0) for h in hosts_list)
    active_cores = sum(int(h.get("executing") or 0) for h in hosts_list)

    recent_raw = state.get("recentCompleted") if isinstance(state.get("recentCompleted"), list) else []
    recent_completed: list[dict[str, Any]] = []
    for rc in recent_raw[:20]:
        if not isinstance(rc, dict):
            continue
        ws_val = rc.get("wallS") if rc.get("wallS") is not None else rc.get("wall_s")
        ws_f = round(float(ws_val), 1) if isinstance(ws_val, (int, float)) else None
        recent_completed.append(
            {
                "label": str(rc.get("label") or ""),
                "host": str(rc.get("host") or ""),
                "metric": str(rc.get("metric") or ""),
                "wall_s": ws_f,
                "wallS": ws_f,
                "time": str(rc.get("time") or ""),
            }
        )

    raw_sum = telemetry.get("summary") if isinstance(telemetry.get("summary"), dict) else {}
    total_core_h = raw_sum.get("totalCoreHours")
    eff_cores = raw_sum.get("effectiveCores")
    act_cnt = raw_sum.get("activeTaskCount") if raw_sum.get("activeTaskCount") is not None else len(live_tasks)
    next_eta = raw_sum.get("nextEtaHours")
    summary_norm: dict[str, Any] = {
        "total_core_hours": total_core_h,
        "effective_cores": eff_cores,
        "active_task_count": act_cnt,
        "next_eta_hours": next_eta,
        "totalCoreHours": total_core_h,
        "effectiveCores": eff_cores,
        "activeTaskCount": act_cnt,
        "nextEtaHours": next_eta,
    }

    remote_guides: list[dict[str, Any]] = []
    broker_state: dict[str, Any] = {
        "resource_pools": {},
        "jobs": [],
        "active_leases": [],
        "broker_warnings": [],
    }
    if conn is not None:
        try:
            remote_guides = list_archive_guides(conn, category="remote_compute", include_content=False, limit=6)
        except Exception:
            remote_guides = []
        try:
            broker_state = get_broker_state(conn)
        except Exception:
            pass

    return {
        "ok": True,
        "enabled": True,
        "available": bool(state or telemetry or handoffs or broker_state.get("resource_pools")),
        "is_live": is_live,
        "scheduler_online": scheduler_online,
        "overall_pct": overall_pct,
        "active_cores": active_cores,
        "total_cores": total_cores,
        "state_age_s": round(state_age_s, 1) if state_age_s is not None else None,
        "telemetry_age_s": round(tele_age_s, 1) if tele_age_s is not None else None,
        "active_job": {
            "job_id": str(state.get("jobId") or ""),
            "title": str(state.get("title") or ""),
            "status": str(state.get("status") or ("waiting_workers" if scheduler_online else "idle")),
            "scheduler": str(state.get("scheduler") or f"tcp://{sched_host}:{sched_port}"),
            "dashboard_url": str(state.get("dashboardUrl") or f"http://{sched_host}:8787"),
            "started_at": str(state.get("startedAt") or ""),
            "updated_at": str(state.get("updatedAt") or ""),
            "cache_label": str((state.get("diskCache") or {}).get("label") or ""),
            "steps": steps,
            "workers": list(worker_by_host.values()),
            "recent_completed": recent_completed,
            "logs": (state.get("logs") if isinstance(state.get("logs"), list) else [])[-40:],
        }
        if state
        else None,
        "summary": summary_norm,
        "hosts": hosts_list,
        "live_tasks": live_tasks,
        "recent_completed": recent_completed,
        "eta_alerts": eta_alerts,
        "handoffs": handoffs,
        "remote_guides": remote_guides,
        "resource_pools": broker_state.get("resource_pools") or {},
        "jobs": broker_state.get("jobs") or [],
        "active_leases": broker_state.get("active_leases") or [],
        "broker_warnings": broker_state.get("broker_warnings") or [],
    }


def read_compute_doc_safe(path_str: str) -> dict[str, Any] | None:
    """Safely read a handoff Markdown/JSON document (`COMPUTE_RUNBOOK.md`, `COMPUTE_RESULT_SUMMARY.md`, `job_spec.json`)."""
    p = Path(strip_win_extended_prefix(str(path_str or "").strip())).resolve(strict=False)
    if not p.exists() or not p.is_file():
        return None
    if is_privacy_excluded(str(p))[0]:
        return None
    get_root = getattr(_cfg, "get_default_corpus_root", None)
    cur_root = get_root() if callable(get_root) else DEFAULT_CORPUS_ROOT
    allowed_roots = [cur_root, DEFAULT_CORPUS_ROOT, LAN_COMPUTE_CACHE_DIR]
    if not is_path_under_roots(p, allowed_roots):
        return None
    if p.suffix.lower() not in (".md", ".json", ".txt", ".log"):
        return None
    text = p.read_text(encoding="utf-8", errors="replace")[:40000]
    return {
        "ok": True,
        "name": p.name,
        "path": str(p),
        "ext": p.suffix.lower(),
        "content": text,
    }


# ---------------------------------------------------------------------------
# 3. Live Multi-Agent Sessions Monitor (Antigravity GUI + CLI + Codex)
# ---------------------------------------------------------------------------


def _detect_live_transcript_mtimes() -> dict[str, float]:
    """Scan active transcript file modification timestamps directly from disk (< 15 ms)."""
    mtimes: dict[str, float] = {}
    now = time.time()

    brain_dir = ANTIGRAVITY_HOME / "brain"
    if brain_dir.exists():
        try:
            for entry in os.scandir(brain_dir):
                if not entry.is_dir():
                    continue
                tpath = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    st = tpath.stat()
                    if (now - st.st_mtime) <= 86400 * 7:
                        mtimes[f"antigravity:{entry.name}"] = st.st_mtime
                except OSError:
                    continue
        except OSError:
            pass

    cli_brain = ANTIGRAVITY_CLI_HOME / "brain"
    if cli_brain.exists():
        try:
            for entry in os.scandir(cli_brain):
                if not entry.is_dir():
                    continue
                tpath = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    st = tpath.stat()
                    if (now - st.st_mtime) <= 86400 * 7:
                        mtimes[f"antigravity_cli:{entry.name}"] = st.st_mtime
                except OSError:
                    continue
        except OSError:
            pass

    cs_logs = CODEX_SUPERVISOR_CACHE_DIR / "logs"
    if cs_logs.exists():
        try:
            for entry in os.scandir(cs_logs):
                if entry.is_file() and entry.name.endswith(".jsonl"):
                    tid = entry.name[:-6]
                    try:
                        st = entry.stat()
                        if (now - st.st_mtime) <= 86400 * 7:
                            mtimes[f"codex:{tid}"] = max(mtimes.get(f"codex:{tid}", 0.0), st.st_mtime)
                    except OSError:
                        continue
        except OSError:
            pass

    cx_sess = CODEX_HOME / "sessions"
    if cx_sess.exists():
        try:
            years = sorted((d for d in os.scandir(cx_sess) if d.is_dir()), key=lambda d: d.name, reverse=True)[:2]
            for y in years:
                months = sorted((d for d in os.scandir(y.path) if d.is_dir()), key=lambda d: d.name, reverse=True)[:2]
                for mo in months:
                    days = sorted((d for d in os.scandir(mo.path) if d.is_dir()), key=lambda d: d.name, reverse=True)[:4]
                    for dy in days:
                        for f in os.scandir(dy.path):
                            if f.is_file() and f.name.endswith(".jsonl"):
                                m_id = re.search(
                                    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
                                    f.name,
                                    re.I,
                                )
                                if m_id:
                                    try:
                                        st = f.stat()
                                        key = f"codex:{m_id.group(1)}"
                                        mtimes[key] = max(mtimes.get(key, 0.0), st.st_mtime)
                                    except OSError:
                                        continue
        except OSError:
            pass

    return mtimes


_EXCHANGE_PLACEHOLDER_PREFIX = "[research atlas cross-session exchange]"


def _is_placeholder_session_title(title: str | None, native_id: str = "") -> bool:
    s = str(title or "").strip()
    if not s:
        return True
    sl = s.lower()
    if sl.startswith(_EXCHANGE_PLACEHOLDER_PREFIX):
        return True
    if native_id and sl == native_id.strip().lower():
        return True
    return False


def _load_exchange_title_map(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Return legacy `{session_id: (real_title, latest_message)}` if historical `session_exchanges` exists."""
    out: dict[str, tuple[str, str]] = {}
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_exchanges';"
        ).fetchone()
        if not has_tbl:
            return out
        rows = conn.execute(
            """
            SELECT target_session_id, title, latest_message
            FROM session_exchanges
            WHERE target_session_id IS NOT NULL AND TRIM(target_session_id) != ''
              AND title IS NOT NULL AND TRIM(title) != ''
            ORDER BY updated_at DESC;
            """
        ).fetchall()
        for r in rows:
            sid = str(r["target_session_id"] or "").strip()
            ttl = str(r["title"] or "").strip()
            msg = str(r["latest_message"] or "").strip()
            if sid and ttl and not _is_placeholder_session_title(ttl) and sid not in out:
                out[sid] = (ttl, msg)
    except Exception:
        pass
    return out


def repair_exchange_placeholder_titles(conn: sqlite3.Connection) -> int:
    """Persistently heal placeholder `[Research Atlas Cross-Session Exchange]` titles in `conversations` & `search_docs`."""
    title_map = _load_exchange_title_map(conn)
    if not title_map:
        return 0
    repaired = 0
    try:
        rows = conn.execute(
            """
            SELECT id, native_id, title, preview
            FROM conversations
            WHERE title IS NULL OR TRIM(title) = ''
               OR LOWER(TRIM(title)) LIKE '[research atlas cross-session exchange]%'
               OR TRIM(title) = native_id;
            """
        ).fetchall()
        for r in rows:
            cid = str(r["id"] or "")
            nid = str(r["native_id"] or "")
            hit = title_map.get(cid)
            if not hit:
                continue
            real_title, latest_msg = hit
            cur_prev = str(r["preview"] or "").strip()
            new_prev = (
                (latest_msg[:180] or real_title)
                if _is_placeholder_session_title(cur_prev, nid)
                else cur_prev
            )
            conn.execute(
                "UPDATE conversations SET title = ?, preview = ? WHERE id = ?;",
                (real_title, new_prev, cid),
            )
            conn.execute(
                "UPDATE search_docs SET title = ? WHERE entity_kind = 'conversation' AND entity_id = ?;",
                (real_title, cid),
            )
            repaired += 1
        if repaired > 0:
            conn.commit()
    except Exception:
        pass
    return repaired


def get_live_sessions_status(
    conn: sqlite3.Connection,
    *,
    domain: str = "all",
    limit: int = 24,
) -> dict[str, Any]:
    now = time.time()
    live_mtimes = _detect_live_transcript_mtimes()
    ex_title_map = _load_exchange_title_map(conn)
    try:
        active_jobs_by_sess = get_active_jobs_by_session(conn)
    except Exception:
        active_jobs_by_sess = {}

    dom_clause = "" if domain == "all" else "WHERE c.domain = ?"
    dom_params = [] if domain == "all" else [domain]
    rows = conn.execute(
        f"""
        SELECT c.id, c.native_id, c.agent, c.project_id, c.domain, c.title, c.preview,
               c.parent_conversation_id, c.step_count, c.tokens_used, c.model,
               c.deep_link_uri, c.last_modified_at,
               p.name AS project_name, p.short_label AS project_short_label
        FROM conversations c
        LEFT JOIN projects p ON p.id = c.project_id
        {dom_clause}
        ORDER BY c.last_modified_at DESC
        LIMIT 80;
        """,
        dom_params,
    ).fetchall()

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for r in rows:
        cid = str(r["id"])
        seen_ids.add(cid)
        disk_mt = live_mtimes.get(cid)
        age_s: float | None = None
        if disk_mt is not None:
            age_s = max(0.0, now - disk_mt)
            eff_iso = datetime.fromtimestamp(disk_mt, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            eff_iso = str(r["last_modified_at"] or "")
            age_s = _parse_iso_age_seconds(eff_iso)

        if age_s is not None and age_s <= 180.0:
            live_state = "running"
        elif age_s is not None and age_s <= 3600.0:
            live_state = "recent"
        else:
            live_state = "idle"

        nid = str(r["native_id"] or "")
        raw_title = str(r["title"] or "").strip()
        raw_prev = str(r["preview"] or "").strip()
        ex_hit = ex_title_map.get(cid)
        eff_title = (
            ex_hit[0]
            if ex_hit and _is_placeholder_session_title(raw_title, nid)
            else (raw_title or nid)
        )
        eff_prev = (
            (ex_hit[1] or ex_hit[0])
            if ex_hit and _is_placeholder_session_title(raw_prev, nid)
            else raw_prev
        )
        parent_cid = str(r["parent_conversation_id"]) if r["parent_conversation_id"] else None
        held_info = active_jobs_by_sess.get(cid) or {}

        items.append(
            {
                "id": cid,
                "native_id": nid,
                "agent": str(r["agent"] or "antigravity"),
                "domain": str(r["domain"] or "research"),
                "project_id": r["project_id"] or None,
                "project_name": str(r["project_short_label"] or r["project_name"] or "") or None,
                "parent_conversation_id": parent_cid,
                "is_subagent": bool(parent_cid),
                "title": eff_title,
                "preview": eff_prev[:180],
                "step_count": int(r["step_count"] or 0),
                "tokens_used": int(r["tokens_used"] or 0),
                "model": str(r["model"] or ""),
                "deep_link_uri": str(r["deep_link_uri"] or ""),
                "live_state": live_state,
                "seconds_ago": round(age_s, 1) if age_s is not None else None,
                "last_activity_at": eff_iso,
                "active_jobs": list(held_info.get("active_jobs") or []),
                "held_leases": list(held_info.get("held_leases") or []),
            }
        )

    for cid, mt in live_mtimes.items():
        if cid in seen_ids:
            continue
        age_s = max(0.0, now - mt)
        if age_s > 3600.0 * 6:
            continue
        agent, nid = cid.split(":", 1)
        held_info = active_jobs_by_sess.get(cid) or {}
        items.append(
            {
                "id": cid,
                "native_id": nid,
                "agent": agent,
                "domain": "research",
                "project_id": None,
                "project_name": None,
                "parent_conversation_id": None,
                "is_subagent": False,
                "title": f"实时会话 {nid[:8]}",
                "preview": "正在写入对话日志（尚未完成下一次全量索引）",
                "step_count": 0,
                "tokens_used": 0,
                "model": "",
                "deep_link_uri": f"codex://threads/{nid}" if agent == "codex" else f"conversation://{nid}",
                "live_state": "running" if age_s <= 180.0 else "recent",
                "seconds_ago": round(age_s, 1),
                "last_activity_at": datetime.fromtimestamp(mt, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "active_jobs": list(held_info.get("active_jobs") or []),
                "held_leases": list(held_info.get("held_leases") or []),
            }
        )

    state_rank = {"running": 0, "recent": 1, "idle": 2}
    items.sort(
        key=lambda x: (
            0 if x.get("active_jobs") else 1,
            state_rank.get(x["live_state"], 9),
            x["seconds_ago"] if x["seconds_ago"] is not None else 1e12,
        )
    )

    cs_daemon_log = CODEX_SUPERVISOR_CACHE_DIR / "daemon.log"
    cs_recent = False
    if cs_daemon_log.exists():
        try:
            cs_recent = (now - cs_daemon_log.stat().st_mtime) <= 3600.0
        except OSError:
            pass

    running_count = sum(1 for x in items if x["live_state"] == "running")
    recent_count = sum(1 for x in items if x["live_state"] == "recent")
    return {
        "ok": True,
        "running_count": running_count,
        "recent_count": recent_count,
        "codex_bridge_active": cs_recent,
        "items": items[:limit],
    }


def get_apps_hub_overview(
    conn: sqlite3.Connection,
    *,
    include_hidden: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    repair_exchange_placeholder_titles(conn)
    web = list_project_web_apps(conn, include_hidden=include_hidden, limit=200, db_path=db_path)
    compute = get_compute_console_state(conn)
    live_sessions = get_live_sessions_status(conn, domain="all", limit=24)
    active_jobs_cnt = sum(1 for j in (compute.get("jobs") or []) if j.get("status") == "running")
    active_leases_cnt = len(compute.get("active_leases") or [])
    return {
        "ok": True,
        "generated_at": utc_now_iso(),
        "counts": {
            "web_apps": web["total"],
            "web_app_stacks": web["total_stacks"],
            "collapsed_duplicates": web["stats"]["collapsed_duplicates"],
            "previews_ready": web["stats"]["previews_ready"],
            "active_compute_tasks": len(compute.get("live_tasks") or []),
            "active_compute_jobs": active_jobs_cnt,
            "active_compute_leases": active_leases_cnt,
            "eta_alerts": len(compute.get("eta_alerts") or []),
            "scheduler_online": bool(compute.get("scheduler_online")),
            "active_cores": int(compute.get("active_cores") or 0),
            "total_cores": int(compute.get("total_cores") or 0),
            "running_sessions": live_sessions["running_count"],
            "recent_sessions": live_sessions["recent_count"],
        },
        "web_apps": web,
        "compute": compute,
        "live_sessions": live_sessions,
    }
