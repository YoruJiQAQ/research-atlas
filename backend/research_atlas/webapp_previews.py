"""Headless Edge/Chromium screenshot renderer & incremental cache worker for Project Web Apps.

- Strictly read-only on source HTML files (user workspaces / brain / codex / scratch).
- Writes ALL preview PNGs and temporary wrapper files strictly under `%LOCALAPPDATA%\\ResearchAtlas\\app_previews\\`.
- Captures crisp 1280x800 (16:10) browser screenshots with SwiftShader WebGL enabled so Three.js,
  Plotly 3D, Canvas animations, SVG charts, and KaTeX/MathJax pages render cleanly, then downscales
  with Lanczos resampling to 640x400 PNG (zero black bars).
"""

from __future__ import annotations

import hashlib
import html as _html_lib
import logging
import math
import os
import queue
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image

from .config import (
    ANTIGRAVITY_CLI_HOME,
    ANTIGRAVITY_HOME,
    ATLAS_HOME,
    CODEX_HOME,
    DEFAULT_DB_PATH,
    strip_win_extended_prefix,
)
from .schema import get_connection, utc_now_iso

logger = logging.getLogger(__name__)

APP_PREVIEWS_DIR = ATLAS_HOME / "app_previews"
PREVIEW_VIEWPORT_W = 1280
PREVIEW_VIEWPORT_H = 800
PREVIEW_OUT_W = 640
PREVIEW_OUT_H = 400

_BROWSER_CANDIDATES: tuple[Path, ...] = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
)

_FALLBACK_THEME_STYLE = """
<style data-atlas-theme-fallback>
:root {
  --foreground: #0f172a;
  --background: #ffffff;
  --card: #f8fafc;
  --card-foreground: #0f172a;
  --muted: #f1f5f9;
  --muted-foreground: #475569;
  --border: #e2e8f0;
  --accent: #2563eb;
  --primary: #2563eb;
  color-scheme: light;
}
html, body {
  background-color: #ffffff;
  color: #0f172a;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}
</style>
"""

_FRAGMENT_WRAPPER_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<base href="{base_href}" />
<title>{title}</title>
{theme_style}
<style>
body {{ margin: 0; padding: 20px 26px; box-sizing: border-box; line-height: 1.55; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""

_HEAD_OPEN_RE = re.compile(r"<head[^>]*>", re.IGNORECASE)
_HAS_DOC_RE = re.compile(r"<!doctype\s+html|<html[\s>]", re.IGNORECASE)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_HEADING_RE = re.compile(r"<h([1-3])[^>]*>(.*?)</h\1>", re.IGNORECASE | re.DOTALL)
_TAG_SHORT_RE = re.compile(r"<[^>]{1,240}>")
_SRC_ATTR_RE = re.compile(r"\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_ID_ATTR_RE = re.compile(r"\bid\s*=\s*[\"']([a-zA-Z][a-zA-Z0-9_\-:]{1,48})[\"']", re.IGNORECASE)
_META_GEN_RE = re.compile(
    r"<meta[^>]+name\s*=\s*[\"']generator[\"'][^>]+content\s*=\s*[\"']([^\"']+)[\"']|"
    r"<meta[^>]+content\s*=\s*[\"']([^\"']+)[\"'][^>]+name\s*=\s*[\"']generator[\"']",
    re.IGNORECASE,
)
_PROSE_BLOCK_RE = re.compile(
    r"<(?:p|li|td|th|blockquote|article)\b[^>]*>(.*?)</(?:p|li|td|th|blockquote|article)>",
    re.IGNORECASE | re.DOTALL,
)
_HTTP_ERROR_TITLE_RE = re.compile(
    r"^\s*(?:400|401|403|404|405|408|429|500|502|503|504)\b|"
    r"\b(?:bad request|not found|forbidden|access denied|internal server error|service unavailable)\b|"
    r"访问请求被拒绝",
    re.IGNORECASE,
)
_STATIC_DOC_GEN_RE = re.compile(
    r"sphinx|mkdocs|doxygen|pandoc|jupyter|nbconvert|vitepress|docusaurus|gitbook|jekyll|hugo|hexo|read\s*the\s*docs|pelican|asciidoctor|docfx|typedoc|jsdoc",
    re.IGNORECASE,
)
_STATIC_DOC_DOM_RE = re.compile(
    r"class\s*=\s*[\"'][^\"']*(?:md-sidebar|md-header|sphinxsidebar|jp-notebook|jp-cell|wy-nav-side|rst-content|doxygen)|"
    r"data-md-component\s*=|_static/doctools\.js|navtree\.js|dynsections\.js|docsify",
    re.IGNORECASE,
)
_SCRAPED_WEB_RE = re.compile(
    r"property\s*=\s*[\"']og:site_name[\"']|"
    r"property\s*=\s*[\"']og:url[\"'][^>]+content\s*=\s*[\"']https?://|"
    r"rel\s*=\s*[\"']canonical[\"'][^>]+href\s*=\s*[\"']https?://|"
    r"<!--\s*saved from url=\(|"
    r"powered by discuz!|discuz_uid|"
    r"wp-content/|wordpress|"
    r"mediawiki|mw-parser-output|"
    r"__next_data__|"
    r"name\s*=\s*[\"']twitter:site[\"']|"
    r"googletagmanager\.com|hm\.baidu\.com|doubleclick\.net|busuanzi|canvas-nest|disqus_thread|gitalk",
    re.IGNORECASE,
)
_SERVER_ENDPOINT_DUMP_RE = re.compile(
    r"(?:action|href|src)\s*=\s*[\"'][^\"']*\.(?:gch|cgi|asp|aspx|jsp|php)(?:\?|\b|[\"'])|"
    r"getpage\.gch|web_shell_cmd\.gch|gpononu|/cgi-bin/|/goform/",
    re.IGNORECASE,
)
_TEMPLATE_BLOCK_RE = re.compile(
    r"\{%\s*(?:extends|block|for|if|elif|else|endif|endfor|endblock|include|macro|set)\b|<%[=\-]?[^%]{1,80}%>",
    re.IGNORECASE,
)
_TEMPLATE_MUSTACHE_RE = re.compile(r"\{\{\s*[a-zA-Z0-9_.\[\]'\"]+(?:\s*\|\s*[a-zA-Z0-9_]+)?\s*\}\}")
_PY_FORMAT_JS_BUG_RE = re.compile(
    r"(?:function\s+\w*\s*\([^)]*\)|=>|\b(?:if|else|for|while|try|catch)\s*(?:\([^)]*\))?)\s*\{\{"
)
_CLIENT_MD_LIB_RE = re.compile(r"marked(?:\.min)?\.js|marked\.parse|markdown-it|showdown(?:\.min)?\.js|renderMd\s*\(", re.IGNORECASE)
_COSMETIC_JS_KEYWORDS_RE = re.compile(
    r"navigator\.clipboard|execcommand\s*\(\s*['\"]copy['\"]|scrollintoview|window\.scrollto|window\.print|"
    r"classlist\.toggle\s*\(\s*['\"](?:dark|theme|open|active)['\"]",
    re.IGNORECASE,
)
_INTERACTIVE_COMPUTE_RE = re.compile(
    r"getcontext\s*\(|createelementns\s*\(|requestanimationframe|new\s+(?:three|chart|float32array|float64array|uint8array|audio|audiocontext|worker)|"
    r"plotly\.|echarts\.|d3\.|math\.(?:sin|cos|exp|log|sqrt|pow|atan2)|setattribute\s*\(\s*['\"](?:d|points|cx|cy|x1|y1|transform|width|height)['\"]|"
    r"addeventlistener\s*\(\s*['\"](?:input|change|mousemove|pointermove|pointerdown|mousedown|wheel|keydown)['\"]",
    re.IGNORECASE,
)
_API_FETCH_RE = re.compile(r"fetch\s*\(\s*['\"`](/[^'\"`]+)['\"`]")
_RANGE_TYPE_RE = re.compile(r"type\s*=\s*[\"']range[\"']", re.IGNORECASE)
_META_REFRESH_RE = re.compile(r"<meta[^>]+http-equiv\s*=\s*[\"']refresh[\"']", re.IGNORECASE)

_PUBLIC_CDN_HOSTS: tuple[str, ...] = (
    "cdn.plot.ly",
    "cdn.jsdelivr.net",
    "unpkg.com",
    "cdnjs.cloudflare.com",
    "esm.sh",
    "www.gstatic.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "fonts.bunny.net",
    "d3js.org",
    "code.jquery.com",
    "cdn.tailwindcss.com",
    "cdn.bokeh.org",
    "polyfill.io",
)
_VENDORED_LIB_MARKERS: tuple[str, ...] = (
    "mpl.figure",
    "webagg",
    "mpl | webagg",
    "ipython inline figure",
    "dask diagnostic ui",
    "dask: cluster map",
    "bokeh-root",
)
_HOST_RPC_MARKERS: tuple[str, ...] = (
    "@modelcontextprotocol/ext-apps",
    "ui/initialize",
    "gethostcontext(",
    "gethostcapabilities(",
    "cancalltools",
    "mcphost",
    "__tauri__",
    "__tauri_internals__",
    "window.electronapi",
    "ipcrenderer",
    "pywebview.api",
)
_NON_EXEC_SCRIPT_TYPES: tuple[str, ...] = (
    "application/json",
    "application/ld+json",
    "importmap",
    "text/x-mathjax-config",
    "text/template",
    "x-template",
    "text/html",
    "x-shader/x-vertex",
    "x-shader/x-fragment",
)

_EXCLUDED_WEBAPP_DIR_NAMES: frozenset[str] = frozenset(
    {
        # Package & dependency managers / third-party runtimes
        "node_modules",
        "site-packages",
        "dist-packages",
        "packages",
        "deps",
        "vendor",
        "vendors",
        "third_party",
        "third-party",
        "bower_components",
        "jspm_packages",
        "external",
        "externals",
        ".venv",
        "venv",
        "env",
        "conda",
        "software",
        "licenses",
        "android-sdk",
        "gradle-home",
        "matplotlib",
        "web_backend",
        "_internal",
        "pyinstaller",
        # Build, bundle, cache, temp, staging, browser profiles
        "build",
        "_build",
        "dist",
        "target",
        "intermediates",
        "generated",
        "staging",
        "backups",
        "backup",
        "tmp",
        "temp",
        "cache",
        "logs",
        "captures",
        "pdf_render",
        "codex_preview_export",
        "mineru-test-out",
        "browser_sandbox",
        "chrome_prof",
        "chrome_profile",
        "research-atlas",
        ".git",
        "__pycache__",
        ".system_generated",
        # Static doc builds, coverage, test fixtures, repo scaffolding & server templates
        "htmlcov",
        "coverage",
        "doxygen",
        "sphinx",
        "mkdocs",
        "javadoc",
        "apidocs",
        "storybook-static",
        "site",
        "_site",
        "androidtest",
        "fixtures",
        "stub_data",
        "mockups",
        "__tests__",
        "templates",
        "template",
        "examples",
        "example",
        "demos",
        "samples",
        "scripts",
        "assets",
        "refs",
        "embedded_projects",
        "rendered_manuscript",
        "docx_media",
        "scene_assets",
    }
)
_STRUCTURAL_DIR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"backup", re.IGNORECASE),
    re.compile(r"^(?:release|portable)_(?:stage|verify)", re.IGNORECASE),
    re.compile(r"^portable(?:_final)?$", re.IGNORECASE),
    re.compile(r"(?:-ref|-src-check|-dl|_prof)$", re.IGNORECASE),
    re.compile(r"^raw(?:-[a-z]{2,3}(?:-r[a-z]{2})?(?:\+[a-z0-9]+)?)?$", re.IGNORECASE),
    re.compile(r"(?:^|[_-])render(?:ed|s|ing)?(?:$|[_-])", re.IGNORECASE),
)
_FROZEN_LIB_PAIRS: tuple[tuple[str, str], ...] = (
    ("matplotlib", "backends"),
    ("distributed", "http"),
    ("distributed", "dashboard"),
    ("docs", "gallery"),
)

_BLANK_PNG_MEM_CACHE: dict[tuple[str, int, int], bool] = {}
_BLANK_PNG_MEM_LOCK = threading.Lock()
_CLASSIFY_MEM_CACHE: dict[tuple[str, int, int, str], dict[str, Any]] = {}
_CLASSIFY_MEM_LOCK = threading.Lock()
_TOOL_HOME_PREFIXES: tuple[str, ...] | None = None


def _get_tool_home_prefixes() -> tuple[str, ...]:
    global _TOOL_HOME_PREFIXES
    if _TOOL_HOME_PREFIXES is None:
        prefs: list[str] = []
        for root in (
            ANTIGRAVITY_HOME / "brain",
            ANTIGRAVITY_CLI_HOME / "brain",
            ANTIGRAVITY_HOME / "scratch",
            CODEX_HOME / "visualizations",
        ):
            rp = str(root.resolve(strict=False)).replace("\\", "/").rstrip("/").lower() + "/"
            prefs.append(rp)
        _TOOL_HOME_PREFIXES = tuple(prefs)
    return _TOOL_HOME_PREFIXES


def _strip_known_tool_home_prefix(norm_path: str) -> str:
    """Strip `~/.gemini/...` / `~/.codex/...` prefixes so leading dot-dir checks only inspect content dirs."""
    low = norm_path.lower()
    for rp in _get_tool_home_prefixes():
        if low.startswith(rp):
            return norm_path[len(rp) :]
    return norm_path


def is_excluded_webapp_path(rel_path: str = "", abs_path: str = "") -> tuple[bool, str]:
    """Structurally reject vendored libraries, build/doc/scaffolding outputs, hidden/internal/temp/backup paths.

    When `rel_path` is supplied (relative to workspace/brain/codex/scratch root), directory segment
    rules evaluate strictly against `rel_path` so ancestor OS/mount folders (e.g. `AppData/Local/Temp`
    or `Users/.../.gemini`) never cause false rejections.
    """
    candidates: list[tuple[str, bool]] = []
    if rel_path and rel_path.strip():
        candidates.append((rel_path.replace("\\", "/"), True))
    elif abs_path and abs_path.strip():
        cleaned_abs = _strip_known_tool_home_prefix(
            strip_win_extended_prefix(abs_path).replace("\\", "/")
        )
        candidates.append((cleaned_abs, False))

    for raw, is_rel in candidates:
        parts = [p for p in raw.strip("/").split("/") if p]
        if not parts:
            continue
        if not is_rel and len(parts[0]) == 2 and parts[0].endswith(":"):
            parts = parts[1:]
        if not parts:
            continue

        fname = parts[-1]
        dir_parts = parts[:-1]

        if fname.startswith("_"):
            return True, "path:leading_underscore_file"

        dirs_low = [d.lower() for d in dir_parts]
        for idx, (seg, sl) in enumerate(zip(dir_parts, dirs_low)):
            if seg.startswith("."):
                if is_rel or idx >= 2:
                    return True, f"path:dot_dir:{sl}"
            if seg.startswith("_"):
                return True, f"path:underscore_dir:{sl}"
            if sl in _EXCLUDED_WEBAPP_DIR_NAMES:
                return True, f"path:structural_excluded_dir:{sl}"
            for pat in _STRUCTURAL_DIR_PATTERNS:
                if pat.search(sl):
                    return True, f"path:structural_dir_pattern:{sl}"

        dir_set = set(dirs_low)
        for a, b in _FROZEN_LIB_PAIRS:
            if a in dir_set and b in dir_set:
                return True, f"path:structural_dir_pair:{a}/{b}"

    return False, ""


def _read_bounded_html(abs_path: Path) -> tuple[str, int, bool]:
    """Read full HTML if <= 192 KiB; otherwise bounded 128 KiB head + 48 KiB tail (< 1 ms I/O)."""
    try:
        file_size = int(abs_path.stat().st_size)
    except OSError:
        return "", 0, False
    if file_size <= 0:
        return "", 0, False
    try:
        if file_size <= 196_608:
            return abs_path.read_text(encoding="utf-8", errors="replace"), file_size, False
        with abs_path.open("rb") as fh:
            head_b = fh.read(131_072)
            fh.seek(max(131_072, file_size - 49_152))
            tail_b = fh.read(49_152)
        gap_marker = "\n<!-- __ATLAS_SAMPLE_GAP__ -->\n"
        text = head_b.decode("utf-8", errors="replace") + gap_marker + tail_b.decode("utf-8", errors="replace")
        return text, file_size, True
    except OSError:
        return "", 0, False


def _linear_split_html_blocks(text: str, file_size: int, sampled: bool) -> tuple[str, list[tuple[str, str]], int]:
    """Single-pass linear-time O(N) extraction of `<script>` blocks and visible DOM (zero regex backtracking)."""
    low = text.lower()
    n = len(text)
    pos = 0
    visible_parts: list[str] = []
    scripts: list[tuple[str, str]] = []
    inferred_span_bytes = 0
    gap_bytes = max(0, file_size - n) if sampled else 0

    while pos < n:
        idx_s = low.find("<script", pos)
        idx_st = low.find("<style", pos)
        idx_c = low.find("<!--", pos)

        cands = [(i, kind) for i, kind in ((idx_s, "script"), (idx_st, "style"), (idx_c, "comment")) if i != -1]
        if not cands:
            visible_parts.append(text[pos:])
            break
        nxt, kind = min(cands, key=lambda x: x[0])
        if nxt > pos:
            visible_parts.append(text[pos:nxt])

        if kind == "comment":
            end_c = low.find("-->", nxt + 4)
            if end_c == -1:
                break
            pos = end_c + 3
        elif kind == "style":
            gt = low.find(">", nxt + 6)
            if gt == -1:
                break
            end_st = low.find("</style>", gt + 1)
            pos = n if end_st == -1 else end_st + 8
        else:
            after_tag = nxt + 7
            if after_tag < n and low[after_tag] not in " \t\r\n>/":
                visible_parts.append(text[nxt:after_tag])
                pos = after_tag
                continue
            gt = low.find(">", after_tag)
            if gt == -1:
                break
            attrs = text[after_tag:gt]
            end_sc = low.find("</script>", gt + 1)
            if end_sc == -1:
                body = text[gt + 1 :]
                scripts.append((attrs, body))
                if sampled:
                    inferred_span_bytes += gap_bytes
                pos = n
            else:
                body = text[gt + 1 : end_sc]
                scripts.append((attrs, body))
                if sampled and "__ATLAS_SAMPLE_GAP__" in body:
                    inferred_span_bytes += gap_bytes
                pos = end_sc + 9

    return " ".join(visible_parts), scripts, inferred_span_bytes


def _is_public_cdn(url: str) -> bool:
    ul = url.lower().strip()
    if not (ul.startswith("http://") or ul.startswith("https://") or ul.startswith("//")):
        return False
    return any(h in ul for h in _PUBLIC_CDN_HOSTS)


def _resolve_local_sibling_scripts(abs_path: Path, ext_srcs: list[str]) -> dict[str, Any]:
    """Read-only verification & bounded inspection of local relative sibling `.js` files."""
    parent = abs_path.parent
    parent_low = str(parent.resolve(strict=False)).lower() if ext_srcs else ""
    sibling_js_chunks: list[str] = []
    sibling_js_bytes = 0
    missing_local = 0
    root_slash = 0
    uncompiled_ts = False
    external_non_cdn = 0
    cdn_count = 0

    for raw_src in ext_srcs:
        src = raw_src.strip().split("?", 1)[0].split("#", 1)[0]
        if not src:
            continue
        sl = src.lower()
        if sl.endswith((".tsx", ".ts", ".jsx")):
            uncompiled_ts = True
        if sl.startswith(("http://", "https://", "//")):
            if _is_public_cdn(sl):
                cdn_count += 1
            else:
                external_non_cdn += 1
            continue
        if sl.startswith(("data:", "blob:")):
            continue
        if src.startswith("/"):
            root_slash += 1
            continue

        try:
            cand = (parent / src).resolve(strict=False)
            if str(cand).lower().startswith(parent_low) and cand.exists() and cand.is_file():
                sz = int(cand.stat().st_size)
                sibling_js_bytes += sz
                if len(sibling_js_chunks) < 4:
                    with cand.open("rb") as fh:
                        sibling_js_chunks.append(fh.read(32_768).decode("utf-8", errors="replace"))
            else:
                missing_local += 1
        except OSError:
            missing_local += 1

    return {
        "sibling_js_text": "\n".join(sibling_js_chunks),
        "sibling_js_bytes": sibling_js_bytes,
        "missing_local_scripts": missing_local,
        "root_slash_scripts": root_slash,
        "uncompiled_ts_jsx": uncompiled_ts,
        "external_non_cdn_scripts": external_non_cdn,
        "cdn_scripts": cdn_count,
    }


def _estimate_embedded_markdown_chars(js_text: str, has_client_md_lib: bool) -> int:
    """Linear-time detection of huge embedded Markdown string blobs inside client-side MD doc readers."""
    if not has_client_md_lib or len(js_text) < 800:
        return 0
    md_chars = 0
    idx = 0
    while True:
        s = js_text.find("`", idx)
        if s == -1:
            break
        e = js_text.find("`", s + 1)
        if e == -1:
            break
        span = e - s - 1
        if span >= 800:
            blob = js_text[s + 1 : e]
            if "\n# " in blob or "\n## " in blob or "\\n# " in blob or "\\n## " in blob or blob.startswith("# ") or blob.count("\n\n") >= 4:
                md_chars += span
        idx = e + 1
    if md_chars == 0:
        for m in re.finditer(r"(?:const|let|var)\s+\w*(?:md|doc|markdown|content)\w*\s*=\s*([\"'])", js_text, re.IGNORECASE):
            q = m.group(1)
            q_end = js_text.find(q + ";", m.end())
            if q_end != -1 and (q_end - m.end()) >= 800:
                blob = js_text[m.end() : q_end]
                if "\\n#" in blob or "\\n\\n" in blob or "\n#" in blob:
                    md_chars += q_end - m.end()
    return md_chars


def _bounded_js_scan_slice(js_text: str) -> str:
    if len(js_text) <= 98_304:
        return js_text
    return js_text[:49_152] + "\n" + js_text[-49_152:]


def _clean_inline_html(raw: str) -> str:
    txt = _html_lib.unescape(_TAG_SHORT_RE.sub(" ", raw))
    return " ".join(txt.split())


def extract_html_document_outline(abs_path: Path) -> dict[str, Any]:
    """Linear-time extraction of genuine `<title>`, `<h1>..<h3>` headings, and visible body text excerpt."""
    text, file_size, sampled = _read_bounded_html(abs_path)
    title_txt = ""
    headings: list[str] = []
    excerpt_lines: list[str] = []
    head_t = text[:24_576]

    if head_t:
        m_title = _TITLE_RE.search(head_t)
        if m_title:
            title_txt = _clean_inline_html(m_title.group(1))

        visible_head, _, _ = _linear_split_html_blocks(head_t, len(head_t), False)
        for hm in _HEADING_RE.finditer(visible_head):
            h_clean = _clean_inline_html(hm.group(2))
            if h_clean and len(h_clean) >= 2 and h_clean != title_txt and h_clean not in headings:
                headings.append(h_clean[:80])
            if len(headings) >= 5:
                break

        for pm in _PROSE_BLOCK_RE.finditer(visible_head):
            p_clean = _clean_inline_html(pm.group(1))
            if len(p_clean) >= 12 and p_clean not in headings and p_clean != title_txt:
                excerpt_lines.append(p_clean[:140])
            if len(excerpt_lines) >= 4:
                break

        if not excerpt_lines:
            plain_all = _clean_inline_html(visible_head)
            if title_txt and plain_all.startswith(title_txt):
                plain_all = plain_all[len(title_txt) :].strip()
            if plain_all:
                excerpt_lines.append(plain_all[:220])

    return {
        "title": title_txt[:140],
        "headings": headings,
        "excerpt_lines": excerpt_lines,
        "size_bytes": file_size,
        "head_text": head_t,
        "sample_text": text,
    }


def classify_html_document(
    abs_path: Path,
    *,
    rel_path: str = "",
    source_origin: str = "workspace",
) -> dict[str, Any]:
    """Hybrid A+B linear-time structural classifier separating genuine interactive WebApps from static docs/reports/stubs."""
    raw_abs = strip_win_extended_prefix(str(abs_path))
    p_obj = Path(raw_abs)
    try:
        st = os.stat(raw_abs)
        file_size = int(st.st_size)
        ckey = (raw_abs.lower(), file_size, int(st.st_mtime_ns), source_origin)
    except OSError:
        return {
            "is_interactive_app": False,
            "score": 0.0,
            "rejection_reason": "io:missing_file",
            "doc_kind": "missing",
            "app_kind": "static_report",
            "title": p_obj.stem,
            "headings": [],
            "excerpt_lines": [],
            "size_bytes": 0,
            "is_scraped": False,
            "has_3d": False,
            "has_plotly": False,
            "has_canvas": False,
            "has_svg": False,
            "has_chart": False,
            "has_anim": False,
            "has_math": False,
            "dom_ids": [],
            "features": {},
            "signals": {},
        }

    with _CLASSIFY_MEM_LOCK:
        cached = _CLASSIFY_MEM_CACHE.get(ckey)
        if cached is not None:
            return dict(cached)

    path_excl, path_reason = is_excluded_webapp_path(rel_path=rel_path, abs_path=raw_abs)
    if path_excl:
        title_fast = p_obj.stem.replace("_", " ").replace("-", " ").strip()
        try:
            head_small = p_obj.read_bytes()[:4096].decode("utf-8", errors="replace")
            m_t = _TITLE_RE.search(head_small)
            if m_t:
                title_fast = _clean_inline_html(m_t.group(1)) or title_fast
        except OSError:
            pass
        res_excl = {
            "is_interactive_app": False,
            "score": 0.0,
            "rejection_reason": path_reason,
            "doc_kind": "excluded_path",
            "app_kind": "excluded_path",
            "title": title_fast[:140],
            "headings": [],
            "excerpt_lines": [],
            "size_bytes": file_size,
            "is_scraped": False,
            "has_3d": False,
            "has_plotly": False,
            "has_canvas": False,
            "has_svg": False,
            "has_chart": False,
            "has_anim": False,
            "has_math": False,
            "dom_ids": [],
            "features": {"file_size": file_size},
            "signals": {"file_size": file_size},
        }
        with _CLASSIFY_MEM_LOCK:
            if len(_CLASSIFY_MEM_CACHE) > 4096:
                _CLASSIFY_MEM_CACHE.clear()
            _CLASSIFY_MEM_CACHE[ckey] = dict(res_excl)
        return res_excl

    text, file_size, sampled = _read_bounded_html(p_obj)
    head_20k = text[:20_000]
    head_low = head_20k.lower()
    m_title = _TITLE_RE.search(head_20k)
    m_h1 = _H1_RE.search(head_20k)
    raw_title = _clean_inline_html(m_title.group(1)) if m_title else ""
    h1_text = _clean_inline_html(m_h1.group(1)) if m_h1 else ""
    title = (raw_title or h1_text or p_obj.stem.replace("_", " ").replace("-", " ")).strip()[:140]

    m_gen = _META_GEN_RE.search(head_20k)
    generator = ((m_gen.group(1) or m_gen.group(2)) if m_gen else "").strip()

    # Single-pass O(N) block split (zero regex backtracking)
    visible_html, script_blocks, inferred_span_bytes = _linear_split_html_blocks(text, file_size, sampled)

    ext_srcs: list[str] = []
    inline_js_parts: list[str] = []
    for attrs, body in script_blocks:
        al = attrs.lower()
        msrc = _SRC_ATTR_RE.search(attrs)
        if msrc:
            ext_srcs.append(msrc.group(1))
        if any(t in al for t in _NON_EXEC_SCRIPT_TYPES):
            continue
        bs = body.strip()
        if bs and not msrc:
            inline_js_parts.append(bs)

    inline_js_joined = "\n".join(inline_js_parts)
    sibling_info = _resolve_local_sibling_scripts(p_obj, ext_srcs)

    has_client_md_lib = bool(
        _CLIENT_MD_LIB_RE.search(head_20k) or _CLIENT_MD_LIB_RE.search(inline_js_joined[:16_000])
    )
    embedded_md_chars = _estimate_embedded_markdown_chars(inline_js_joined, has_client_md_lib)
    eff_inline_js_chars = max(0, len(inline_js_joined) - embedded_md_chars)

    all_js_scan = (
        _bounded_js_scan_slice(inline_js_joined) + "\n" + _bounded_js_scan_slice(sibling_info["sibling_js_text"])
    )
    total_exec_js_bytes = eff_inline_js_chars + sibling_info["sibling_js_bytes"] + inferred_span_bytes

    vis_slice = visible_html[:98_304]
    vis_low = vis_slice.lower()
    prose = _clean_inline_html(vis_slice)
    eff_prose_bytes = len(prose) + embedded_md_chars

    headings: list[str] = []
    for hm in _HEADING_RE.finditer(vis_slice[:24_576]):
        hc = _clean_inline_html(hm.group(2))
        if hc and len(hc) >= 2 and hc != title and hc not in headings:
            headings.append(hc[:80])
        if len(headings) >= 5:
            break

    n_canvas = vis_low.count("<canvas")
    n_svg = vis_low.count("<svg")
    n_input = vis_low.count("<input") + vis_low.count("<select") + vis_low.count("<textarea")
    n_range = len(_RANGE_TYPE_RE.findall(vis_low))
    n_button = vis_low.count("<button")
    n_img = vis_low.count("<img")
    n_article = vis_low.count("<article")
    n_p = vis_low.count("<p ") + vis_low.count("<p>")
    n_h = sum(vis_low.count(f"<h{k} ") + vis_low.count(f"<h{k}>") for k in (1, 2, 3, 4))
    n_ext_links = vis_low.count('href="http') + vis_low.count("href='http")
    has_print_page_css = "@page" in head_low[:16_000]

    # C-speed lowercase interactivity scanner (~0.1 ms even on 96 KiB minified bundles)
    js_low = all_js_scan.lower()
    vis_32k_low = vis_low[:32_768]
    exec_hay = js_low + "\n" + vis_32k_low
    n_ev = (
        exec_hay.count("addeventlistener")
        + exec_hay.count("onclick=")
        + exec_hay.count("oninput=")
        + exec_hay.count("onchange=")
        + exec_hay.count("onmousedown=")
        + exec_hay.count("onpointerdown=")
        + exec_hay.count("onmousemove=")
        + exec_hay.count("onwheel=")
        + exec_hay.count("onkeydown=")
    )
    n_raf = exec_hay.count("requestanimationframe") + exec_hay.count("setinterval(")
    n_dom_mut = (
        exec_hay.count("getelementbyid")
        + exec_hay.count("queryselector")
        + exec_hay.count("createelement")
        + exec_hay.count("innerhtml")
        + exec_hay.count("textcontent")
        + exec_hay.count("setattribute")
        + exec_hay.count(".style.")
        + exec_hay.count("classlist.")
    )
    has_dynamic_svg_js = bool(
        ("createelementns" in exec_hay and "http://www.w3.org/2000/svg" in exec_hay and n_ev >= 1)
        or (n_svg > 0 and n_dom_mut >= 8 and n_ev >= 2)
    )

    viz_low = head_low + "\n" + js_low
    viz_engines: list[str] = []
    if (
        "three.webglrenderer" in viz_low
        or "three.scene" in viz_low
        or "three.perspectivecamera" in viz_low
        or "orbitcontrols" in viz_low
        or "three.min.js" in viz_low
        or "three.module.js" in viz_low
        or "three.js" in viz_low
        or "getcontext('webgl" in viz_low
        or 'getcontext("webgl' in viz_low
    ):
        viz_engines.append("three_webgl")
    if (
        "plotly.newplot" in viz_low
        or "plotly.react" in viz_low
        or "plotly-graph-div" in viz_low
        or "plotly.min.js" in viz_low
        or "plotly-" in viz_low
    ):
        viz_engines.append("plotly")
    if "echarts.init" in viz_low or "echarts.min.js" in viz_low or "echarts.js" in viz_low:
        viz_engines.append("echarts")
    if "new chart(" in viz_low or "chart.min.js" in viz_low or "chart.umd" in viz_low or "chart.js" in viz_low:
        viz_engines.append("chartjs")
    if "d3.select" in viz_low or "d3.scale" in viz_low or "d3.min.js" in viz_low or "d3.v" in viz_low:
        viz_engines.append("d3")
    if "getcontext('2d')" in viz_low or 'getcontext("2d")' in viz_low:
        viz_engines.append("canvas2d")
    if "cytoscape(" in viz_low or "vis.network" in viz_low or "forcegraph" in viz_low:
        viz_engines.append("cytoscape_vis")
    if "l.map(" in viz_low or "mapboxgl.map" in viz_low:
        viz_engines.append("leaflet_map")
    if "bokeh.embed" in viz_low or "vegaembed(" in viz_low:
        viz_engines.append("bokeh_vega")
    if (
        "data-visualize-standalone" in viz_low
        or "openai:set_globals" in viz_low
        or "codex-visualization-widget-state" in viz_low
    ):
        viz_engines.append("codex_widget")

    has_three_or_3d = "three_webgl" in viz_engines
    has_plotly = "plotly" in viz_engines
    has_chart = any(e in viz_engines for e in ("plotly", "echarts", "chartjs", "d3", "bokeh_vega"))
    has_canvas = n_canvas > 0
    has_svg = n_svg > 0 or has_dynamic_svg_js
    has_anim = n_raf >= 1
    has_math = ("katex" in head_low) or ("mathjax" in head_low)

    raw_ids = _ID_ATTR_RE.findall(vis_slice[:65_536])
    dom_ids = sorted(
        {
            x.lower()
            for x in raw_ids
            if x.lower() not in {"app", "root", "main", "container", "content", "header", "footer", "nav", "wrapper", "page"}
        }
    )[:80]

    # Cosmetic-only JS check (e.g. static Markdown guide with a 400-byte "Copy code" button)
    is_cosmetic_js_only = (
        total_exec_js_bytes < 1800
        and sibling_info["sibling_js_bytes"] == 0
        and not viz_engines
        and n_canvas == 0
        and n_range == 0
        and not _INTERACTIVE_COMPUTE_RE.search(all_js_scan)
        and (bool(_COSMETIC_JS_KEYWORDS_RE.search(all_js_scan)) or total_exec_js_bytes < 500)
    )
    effective_js_for_scoring = 0 if is_cosmetic_js_only else total_exec_js_bytes

    # -----------------------------------------------------------------------
    # Hard Structural Disqualifiers (Zero Hardcoded Folder/Mode Wordlists)
    # -----------------------------------------------------------------------
    reject_reason: str | None = None
    doc_kind = "interactive_app"
    is_scraped = False

    if file_size + sibling_info["sibling_js_bytes"] < 450:
        reject_reason = "struct:tiny_stub"
        doc_kind = "template_stub"

    if reject_reason is None:
        has_vue_angular = "vue" in head_low or "ng-app" in head_low
        sample_tmpl = text[:49_152]
        n_tmpl_block = len(_TEMPLATE_BLOCK_RE.findall(sample_tmpl)) if ("{%" in sample_tmpl or "<%" in sample_tmpl) else 0
        n_mustache = len(_TEMPLATE_MUSTACHE_RE.findall(sample_tmpl)) if "{{" in sample_tmpl else 0
        has_title_mustache = ("{{" in raw_title) and bool(_TEMPLATE_MUSTACHE_RE.search(raw_title))
        has_py_fmt_js = ("{{" in all_js_scan) and bool(_PY_FORMAT_JS_BUG_RE.search(all_js_scan))
        if n_tmpl_block >= 1 or has_title_mustache or has_py_fmt_js or (n_mustache >= 2 and not has_vue_angular):
            reject_reason = "struct:unrendered_template"
            doc_kind = "template_stub"

    if reject_reason is None:
        has_root_api_script = any(s.strip().startswith("/api/") for s in ext_srcs)
        if sibling_info["uncompiled_ts_jsx"]:
            reject_reason = "struct:unbuilt_ts_jsx_spa"
            doc_kind = "template_stub"
        elif has_root_api_script and n_canvas == 0 and not viz_engines:
            reject_reason = "struct:server_plugin_bridge_shell"
            doc_kind = "host_dependent_widget"
        elif (
            eff_prose_bytes < 140
            and total_exec_js_bytes < 600
            and (sibling_info["missing_local_scripts"] > 0 or sibling_info["root_slash_scripts"] > 0)
        ):
            reject_reason = "struct:broken_empty_spa_shell"
            doc_kind = "template_stub"

    if reject_reason is None and any(mk in head_low or mk in js_low[:16_000] for mk in _VENDORED_LIB_MARKERS):
        reject_reason = "struct:vendored_library_shell"
        doc_kind = "vendored_library"

    if reject_reason is None:
        replacement_ratio = text[:32_768].count("\ufffd") / max(1, min(len(text), 32_768))
        if raw_title and _HTTP_ERROR_TITLE_RE.search(raw_title):
            reject_reason = "struct:http_error_page"
            doc_kind = "scraped_page"
            is_scraped = True
        elif replacement_ratio > 0.005:
            reject_reason = "struct:garbled_encoding_capture"
            doc_kind = "scraped_page"
            is_scraped = True
        elif "<frameset" in vis_low[:16_000] or bool(_META_REFRESH_RE.search(head_20k)):
            reject_reason = "struct:frameset_or_meta_refresh"
            doc_kind = "scraped_page"
            is_scraped = True
        elif _SCRAPED_WEB_RE.search(text[:36_000]):
            reject_reason = "struct:scraped_third_party_webpage"
            doc_kind = "scraped_page"
            is_scraped = True
        elif _SERVER_ENDPOINT_DUMP_RE.search(text[:49_152]) and not viz_engines and n_canvas == 0:
            reject_reason = "struct:captured_server_form_dump"
            doc_kind = "scraped_page"
            is_scraped = True
        elif sibling_info["external_non_cdn_scripts"] >= 2 and not viz_engines and n_canvas == 0:
            reject_reason = "struct:external_site_capture"
            doc_kind = "scraped_page"
            is_scraped = True
        elif not raw_title and eff_prose_bytes < 30 and n_canvas == 0 and n_svg == 0 and n_button == 0 and n_range == 0 and not viz_engines:
            reject_reason = "struct:headless_server_response_dump"
            doc_kind = "scraped_page"
            is_scraped = True

    if reject_reason is None:
        if generator and _STATIC_DOC_GEN_RE.search(generator):
            reject_reason = f"struct:static_doc_generator:{generator.lower()[:24]}"
            doc_kind = "static_docs"
        elif _STATIC_DOC_DOM_RE.search(text[:36_000]):
            reject_reason = "struct:static_doc_dom"
            doc_kind = "static_docs"
        elif has_client_md_lib and embedded_md_chars > 800 and n_canvas == 0 and (n_input + n_range) == 0:
            reject_reason = "struct:client_side_markdown_doc"
            doc_kind = "static_docs"

    if reject_reason is None:
        if any(mk in js_low for mk in _HOST_RPC_MARKERS) and n_canvas == 0 and not viz_engines:
            reject_reason = "struct:host_rpc_or_native_ipc_shell"
            doc_kind = "host_dependent_widget"

    if reject_reason is None:
        api_fetches = _API_FETCH_RE.findall(all_js_scan)
        if api_fetches and n_canvas == 0 and not viz_engines and n_range == 0:
            reject_reason = "struct:backend_api_only_admin_panel"
            doc_kind = "host_dependent_widget"

    if reject_reason is None:
        if effective_js_for_scoring == 0 and not viz_engines:
            if has_print_page_css:
                reject_reason = "struct:static_print_slides"
            elif n_img >= 4:
                reject_reason = "struct:static_figure_report"
            else:
                reject_reason = "struct:static_no_app_js"
            doc_kind = "static_report"

    if reject_reason is None:
        if sibling_info["root_slash_scripts"] > 0 and effective_js_for_scoring < 1000 and not viz_engines:
            reject_reason = "struct:server_coupled_root_script"
            doc_kind = "host_dependent_widget"

    # Inside `docs/`/`doc/`, require genuine graphics/viz runtime (rejects prose guides, preserves Canvas/3D tools)
    if reject_reason is None:
        rel_dirs = [s.lower() for s in rel_path.replace("\\", "/").strip("/").split("/")[:-1] if s]
        if any(s in ("docs", "doc") for s in rel_dirs) and not (viz_engines or n_canvas > 0):
            reject_reason = "struct:docs_without_graphics_runtime"
            doc_kind = "static_docs"

    # -----------------------------------------------------------------------
    # Continuous 5-Channel Interactive-vs-Document Score Model (S_app in [0, 1])
    # -----------------------------------------------------------------------
    f_js = (
        max(0.0, min(1.0, (math.log10(1.0 + effective_js_for_scoring) - 2.7) / 2.0))
        if effective_js_for_scoring > 0
        else 0.0
    )
    f_ratio = (
        effective_js_for_scoring / (effective_js_for_scoring + 3.0 * eff_prose_bytes + 500.0)
        if effective_js_for_scoring > 0
        else 0.0
    )

    if viz_engines:
        f_viz = 1.0
    elif has_dynamic_svg_js:
        f_viz = 0.85
    elif n_canvas > 0 and effective_js_for_scoring >= 1200:
        f_viz = 0.85
    elif n_raf >= 1 and n_dom_mut >= 10 and effective_js_for_scoring >= 1500:
        f_viz = 0.70
    else:
        f_viz = 0.0

    wired = (n_ev >= 2) or (n_dom_mut >= 8 and effective_js_for_scoring >= 1000) or (f_viz >= 0.70)
    if wired:
        raw_ctrl = (
            2.5 * n_range
            + 1.5 * min(n_input, 20)
            + 0.5 * min(n_button, 20)
            + 0.35 * min(n_ev, 30)
            + 0.15 * min(n_dom_mut, 60)
        )
        f_ctrl = max(0.0, min(1.0, raw_ctrl / 12.0))
    else:
        f_ctrl = 0.0

    f_doc_pen = 0.0
    if f_viz == 0.0 and n_canvas == 0:
        if eff_prose_bytes > 2500 and f_ratio < 0.35:
            f_doc_pen += 0.65
        elif eff_prose_bytes > 1500 and n_range == 0 and n_input <= 1 and f_ratio < 0.45:
            f_doc_pen += 0.50
        if n_img >= 5:
            f_doc_pen += 0.45
        if (n_article >= 1 or (n_p >= 8 and n_h >= 3)) and f_ratio < 0.40:
            f_doc_pen += 0.35
        if n_ext_links >= 8 and eff_prose_bytes > 1200:
            f_doc_pen += 0.40
    if eff_prose_bytes > 3500 and n_canvas == 0 and not viz_engines and n_range == 0 and f_ratio < 0.65:
        f_doc_pen = max(f_doc_pen, 0.75)
    f_doc_pen = min(1.0, f_doc_pen)

    score = max(0.0, min(1.0, 0.32 * f_viz + 0.26 * f_ratio + 0.22 * f_ctrl + 0.20 * f_js - 0.45 * f_doc_pen))

    is_interactive = (
        reject_reason is None
        and score >= 0.42
        and (f_viz >= 0.65 or (f_ctrl >= 0.35 and f_ratio >= 0.25))
    )
    if reject_reason is None and not is_interactive:
        reject_reason = f"score:below_threshold({score:.3f})"
        doc_kind = "static_report"

    if not is_interactive:
        app_kind = doc_kind
    elif has_three_or_3d or has_plotly:
        app_kind = "3d_viewer"
    elif n_raf >= 1 and (n_canvas > 0 or "d3" in viz_engines or "codex_widget" in viz_engines) and (n_input + n_button) < 18:
        app_kind = "animation"
    elif f_viz >= 0.70 or f_ctrl >= 0.35:
        app_kind = "interactive_tool"
    else:
        app_kind = "web_app"

    features = {
        "file_size": file_size,
        "eff_js_bytes": effective_js_for_scoring,
        "sibling_js_bytes": sibling_info["sibling_js_bytes"],
        "eff_prose_bytes": eff_prose_bytes,
        "embedded_md_chars": embedded_md_chars,
        "n_canvas": n_canvas,
        "n_svg": n_svg,
        "n_input": n_input,
        "n_range": n_range,
        "n_button": n_button,
        "n_img": n_img,
        "n_ev": n_ev,
        "n_raf": n_raf,
        "n_dom_mut": n_dom_mut,
        "viz_engines": viz_engines,
        "has_dynamic_svg_js": has_dynamic_svg_js,
        "f_js": round(f_js, 3),
        "f_ratio": round(f_ratio, 3),
        "f_viz": round(f_viz, 3),
        "f_ctrl": round(f_ctrl, 3),
        "f_doc_pen": round(f_doc_pen, 3),
    }

    result = {
        "is_interactive_app": is_interactive,
        "score": round(score, 4),
        "rejection_reason": reject_reason or "",
        "doc_kind": doc_kind,
        "app_kind": app_kind,
        "title": title[:140],
        "headings": headings,
        "excerpt_lines": [prose[:180]] if prose else [],
        "size_bytes": file_size,
        "is_scraped": is_scraped,
        "has_3d": has_three_or_3d,
        "has_plotly": has_plotly,
        "has_canvas": has_canvas,
        "has_svg": has_svg,
        "has_chart": has_chart,
        "has_anim": has_anim,
        "has_math": has_math,
        "dom_ids": dom_ids,
        "features": features,
        "signals": features,
    }

    with _CLASSIFY_MEM_LOCK:
        if len(_CLASSIFY_MEM_CACHE) > 4096:
            _CLASSIFY_MEM_CACHE.clear()
        _CLASSIFY_MEM_CACHE[ckey] = dict(result)
    return result


def ensure_previews_dir() -> Path:
    APP_PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    return APP_PREVIEWS_DIR


def detect_headless_browser() -> Path | None:
    env_p = os.environ.get("RESEARCH_ATLAS_BROWSER", "").strip()
    if env_p:
        cand = Path(env_p)
        if cand.exists() and cand.is_file():
            return cand
    for cand in _BROWSER_CANDIDATES:
        if cand.exists() and cand.is_file():
            return cand
    return None


def preview_cache_path(sha256_hex: str, app_id: str = "") -> Path:
    ensure_previews_dir()
    key = (sha256_hex or "").strip().lower()[:16]
    if not key:
        key = hashlib.sha1((app_id or "app").encode("utf-8")).hexdigest()[:16]
    return APP_PREVIEWS_DIR / f"{key}.png"


def prepare_renderable_html(abs_path: Path, title_hint: str = "") -> tuple[str | None, bool]:
    """Return `(wrapped_html_text, needs_wrap)` if HTML is a fragment or uses undefined CSS vars.

    Never writes to `abs_path`. Used by both `/api/apps/serve` (read-only HTTP response) and
    headless preview screenshots so Codex HTML fragments and transparent-bg brain widgets render cleanly.
    """
    try:
        size = abs_path.stat().st_size
    except OSError:
        return None, False
    # Huge standalone 3D apps (> 1.5 MiB) are always complete HTML documents — serve/render verbatim
    if size > 1_500_000:
        return None, False

    try:
        text = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, False

    head_slice = text[:8000]
    is_fragment = not bool(_HAS_DOC_RE.search(head_slice))
    uses_host_vars = ("var(--foreground)" in text or "bg-transparent" in head_slice) and (
        "--foreground:" not in text
    )

    if is_fragment:
        safe_title = (title_hint or abs_path.stem).replace("<", "&lt;").replace(">", "&gt;")
        base_href = abs_path.parent.resolve(strict=False).as_uri().rstrip("/") + "/"
        wrapped = _FRAGMENT_WRAPPER_TMPL.format(
            base_href=base_href,
            title=safe_title,
            theme_style=_FALLBACK_THEME_STYLE,
            body=text,
        )
        return wrapped, True

    if uses_host_vars:
        m = _HEAD_OPEN_RE.search(text)
        if m:
            idx = m.end()
            patched = text[:idx] + "\n" + _FALLBACK_THEME_STYLE + text[idx:]
            return patched, True
        return _FALLBACK_THEME_STYLE + "\n" + text, True

    return None, False


def analyze_preview_blankness(img: Image.Image) -> dict[str, Any]:
    """Quantify luminance/RGB std-dev, non-bg coverage, 64-bin Shannon entropy & edge density."""
    try:
        gw, gh = 96, 60
        rgb = img.convert("RGB")
        if rgb.width < 16 or rgb.height < 16:
            return {
                "is_blank": True,
                "reason": "degenerate_dimensions",
                "std_dev": 0.0,
                "lum_std": 0.0,
                "uniform_ratio": 1.0,
                "non_bg_frac": 0.0,
                "entropy_bits": 0.0,
                "edge_density": 0.0,
                "mean_luma": 255.0,
            }
        small = rgb.resize((gw, gh), Image.Resampling.BILINEAR)
        raw_bytes = small.tobytes()
        n = len(raw_bytes) // 3
        if n <= 0:
            return {
                "is_blank": True,
                "reason": "empty_pixels",
                "std_dev": 0.0,
                "lum_std": 0.0,
                "uniform_ratio": 1.0,
                "non_bg_frac": 0.0,
                "entropy_bits": 0.0,
                "edge_density": 0.0,
                "mean_luma": 255.0,
            }

        rs = raw_bytes[0::3]
        gs = raw_bytes[1::3]
        bs = raw_bytes[2::3]
        lums = [0.2126 * rs[i] + 0.7152 * gs[i] + 0.0722 * bs[i] for i in range(n)]
        mean_luma = sum(lums) / n
        lum_std = math.sqrt(max(0.0, sum((x - mean_luma) ** 2 for x in lums) / n))

        mr = sum(rs) / n
        mg = sum(gs) / n
        mb = sum(bs) / n
        var = (
            sum((r - mr) ** 2 for r in rs)
            + sum((g - mg) ** 2 for g in gs)
            + sum((b - mb) ** 2 for b in bs)
        ) / (3.0 * n)
        std_dev = math.sqrt(max(0.0, var))

        # 8-level RGB histogram for dominant background fraction & L_inf non-bg coverage
        bins = Counter((rs[i] >> 3, gs[i] >> 3, bs[i] >> 3) for i in range(n))
        dom_bin, dom_cnt = bins.most_common(1)[0]
        bg_r, bg_g, bg_b = dom_bin[0] * 8 + 4, dom_bin[1] * 8 + 4, dom_bin[2] * 8 + 4
        uniform_ratio = dom_cnt / float(n)
        non_bg_cnt = sum(
            1
            for i in range(n)
            if abs(rs[i] - bg_r) > 14 or abs(gs[i] - bg_g) > 14 or abs(bs[i] - bg_b) > 14
        )
        non_bg_frac = non_bg_cnt / float(n)

        # 64-bin Shannon luminance entropy (bits)
        lum_bins = Counter(int(x) >> 2 for x in lums)
        entropy_bits = -sum((c / n) * math.log2(c / n) for c in lum_bins.values() if c > 0)

        # Spatial luminance gradient edge density
        edge_hits = 0
        edge_total = (gw - 1) * (gh - 1)
        for y in range(gh - 1):
            ro = y * gw
            no = (y + 1) * gw
            for x in range(gw - 1):
                c0 = lums[ro + x]
                if abs(lums[ro + x + 1] - c0) + abs(lums[no + x] - c0) > 18.0:
                    edge_hits += 1
        edge_density = edge_hits / float(edge_total) if edge_total else 0.0

        reason = "valid"
        if lum_std < 1.0 or non_bg_frac < 0.002:
            reason = "blank_uniform"
        elif (lum_std < 4.5 and std_dev < 4.5) or non_bg_frac < 0.012:
            reason = "blank_error_stub"
        elif uniform_ratio >= 0.985 and lum_std < 6.0:
            reason = "blank_dominant_bg"
        elif entropy_bits < 0.35 and edge_density < 0.015:
            reason = "blank_low_entropy"

        return {
            "is_blank": reason != "valid",
            "reason": reason,
            "std_dev": round(std_dev, 3),
            "lum_std": round(lum_std, 3),
            "uniform_ratio": round(uniform_ratio, 5),
            "non_bg_frac": round(non_bg_frac, 4),
            "entropy_bits": round(entropy_bits, 3),
            "edge_density": round(edge_density, 4),
            "mean_luma": round(mean_luma, 2),
        }
    except Exception:
        return {
            "is_blank": False,
            "reason": "error_fallback",
            "std_dev": 0.0,
            "lum_std": 0.0,
            "uniform_ratio": 0.0,
            "non_bg_frac": 0.0,
            "entropy_bits": 0.0,
            "edge_density": 0.0,
            "mean_luma": 0.0,
        }


def _is_image_mostly_blank(img: Image.Image) -> bool:
    """Check pixel variance & uniform-color ratio across a downscaled RGB thumbnail."""
    return bool(analyze_preview_blankness(img).get("is_blank"))


def is_cached_preview_blank(png_path: Path | str | None) -> bool:
    """Fast stat-memoized blankness check for an existing preview PNG on disk."""
    if not png_path:
        return True
    p = Path(png_path)
    try:
        st = p.stat()
        if st.st_size <= 512:
            return True
        mkey = (str(p).lower(), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return True

    with _BLANK_PNG_MEM_LOCK:
        hit = _BLANK_PNG_MEM_CACHE.get(mkey)
        if hit is not None:
            return hit

    try:
        with Image.open(p) as im:
            blank = _is_image_mostly_blank(im)
    except Exception:
        blank = True

    with _BLANK_PNG_MEM_LOCK:
        if len(_BLANK_PNG_MEM_CACHE) > 2048:
            _BLANK_PNG_MEM_CACHE.clear()
        _BLANK_PNG_MEM_CACHE[mkey] = blank
    return blank


def _downscale_and_save_16_10(raw_png: Path, out_png: Path) -> tuple[bool, bool]:
    """Crop/fit cleanly to exact 640x400 (16:10) with zero black bars; return `(ok, is_blank)`."""
    with Image.open(raw_png) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        if w <= 0 or h <= 0:
            return False, True

        target_ratio = PREVIEW_OUT_W / PREVIEW_OUT_H
        cur_ratio = w / h
        if abs(cur_ratio - target_ratio) > 0.01:
            if cur_ratio > target_ratio:
                new_w = max(1, int(round(h * target_ratio)))
                left = (w - new_w) // 2
                rgb = rgb.crop((left, 0, left + new_w, h))
            else:
                new_h = max(1, int(round(w / target_ratio)))
                rgb = rgb.crop((0, 0, w, new_h))

        is_blank = _is_image_mostly_blank(rgb)
        resized = rgb.resize((PREVIEW_OUT_W, PREVIEW_OUT_H), Image.Resampling.LANCZOS)
        tmp_out = out_png.with_suffix(".tmp.png")
        resized.save(tmp_out, format="PNG", optimize=True)
        os.replace(tmp_out, out_png)
        return True, is_blank


def render_web_app_preview(
    abs_path: Path,
    sha256_hex: str,
    *,
    app_id: str = "",
    title_hint: str = "",
    force: bool = False,
    timeout_s: float = 28.0,
) -> dict[str, Any]:
    """Synchronously render a crisp 640x400 16:10 PNG thumbnail for one HTML web app."""
    out_png = preview_cache_path(sha256_hex, app_id=app_id)
    if out_png.exists() and not force and out_png.stat().st_size > 1024:
        if not is_cached_preview_blank(out_png):
            return {
                "ok": True,
                "cached": True,
                "preview_path": str(out_png),
                "status": "ready",
                "is_blank": False,
            }
        # Cached file on disk is blank/monochrome — remove and fall through to genuine re-capture
        try:
            out_png.unlink(missing_ok=True)
        except OSError:
            pass

    browser = detect_headless_browser()
    if browser is None:
        return {
            "ok": False,
            "cached": False,
            "preview_path": "",
            "status": "failed",
            "error": "No Edge/Chrome browser executable found.",
        }

    src = Path(strip_win_extended_prefix(str(abs_path))).resolve(strict=False)
    if not src.exists() or not src.is_file():
        return {
            "ok": False,
            "cached": False,
            "preview_path": "",
            "status": "failed",
            "error": "Source HTML file does not exist.",
        }

    ensure_previews_dir()
    size_bytes = src.stat().st_size
    # Larger WebGL / Three.js / Plotly files (> 2 MiB) benefit from a slightly higher virtual time budget
    vtime_ms = 4200 if size_bytes > 2_000_000 else 2800

    tmp_dir = Path(tempfile.mkdtemp(prefix="atlas_prev_", dir=str(APP_PREVIEWS_DIR)))
    target_uri = src.as_uri()
    try:
        wrapped_html, needs_wrap = prepare_renderable_html(src, title_hint=title_hint)
        if needs_wrap and wrapped_html:
            wrapped_file = tmp_dir / "wrapped.html"
            wrapped_file.write_text(wrapped_html, encoding="utf-8")
            target_uri = wrapped_file.as_uri()
        elif len(str(src)) >= 210 and size_bytes <= 2_000_000:
            # Stage long-path HTML (>210 chars, avoiding Windows MAX_PATH in Chromium file:// loader)
            raw_html = src.read_text(encoding="utf-8", errors="replace")
            base_tag = f'<base href="{src.parent.as_uri().rstrip("/")}/" />'
            m_head = _HEAD_OPEN_RE.search(raw_html)
            staged_html = (
                raw_html[: m_head.end()] + "\n" + base_tag + raw_html[m_head.end() :]
                if m_head
                else base_tag + "\n" + raw_html
            )
            staged_file = tmp_dir / "staged.html"
            staged_file.write_text(staged_html, encoding="utf-8")
            target_uri = staged_file.as_uri()

        raw_png = tmp_dir / "capture.png"
        user_data_dir = tmp_dir / "profile"
        cmd = [
            str(browser),
            "--headless=new",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--metrics-recording-only",
            "--mute-audio",
            "--use-gl=angle",
            "--use-angle=swiftshader",
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--allow-file-access-from-files",
            f"--user-data-dir={user_data_dir}",
            f"--window-size={PREVIEW_VIEWPORT_W},{PREVIEW_VIEWPORT_H}",
            "--force-device-scale-factor=1",
            f"--virtual-time-budget={vtime_ms}",
            f"--screenshot={raw_png}",
            target_uri,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=creationflags,
            check=False,
        )

        if not raw_png.exists() or raw_png.stat().st_size < 512:
            # Retry once with longer budget & GPU disabled fallback for edge cases
            cmd_retry = [
                str(browser),
                "--headless=new",
                "--hide-scrollbars",
                "--no-first-run",
                "--disable-gpu",
                f"--user-data-dir={user_data_dir}",
                f"--window-size={PREVIEW_VIEWPORT_W},{PREVIEW_VIEWPORT_H}",
                "--force-device-scale-factor=1",
                "--virtual-time-budget=4000",
                f"--screenshot={raw_png}",
                target_uri,
            ]
            proc = subprocess.run(
                cmd_retry,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                creationflags=creationflags,
                check=False,
            )

        if not raw_png.exists() or raw_png.stat().st_size < 512:
            return {
                "ok": False,
                "cached": False,
                "preview_path": "",
                "status": "failed",
                "error": f"Browser exited {proc.returncode}: {(proc.stderr or '')[:220]}",
            }

        ok, is_blank = _downscale_and_save_16_10(raw_png, out_png)
        if not ok:
            return {
                "ok": False,
                "cached": False,
                "preview_path": "",
                "status": "failed",
                "error": "Failed to process captured PNG.",
            }

        # If first capture was blank (e.g. async JS/WebGL/Plotly/Tailwind paint), retry once with longer budget
        if is_blank:
            raw_png.unlink(missing_ok=True)
            cmd_slow = [
                str(browser),
                "--headless=new",
                "--hide-scrollbars",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--run-all-compositor-stages-before-draw",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                "--allow-file-access-from-files",
                f"--user-data-dir={user_data_dir}",
                f"--window-size={PREVIEW_VIEWPORT_W},{PREVIEW_VIEWPORT_H}",
                "--force-device-scale-factor=1",
                "--virtual-time-budget=8000",
                f"--screenshot={raw_png}",
                target_uri,
            ]
            subprocess.run(
                cmd_slow,
                capture_output=True,
                text=True,
                timeout=max(timeout_s, 35.0),
                creationflags=creationflags,
                check=False,
            )
            if raw_png.exists() and raw_png.stat().st_size >= 512:
                ok_retry, is_blank = _downscale_and_save_16_10(raw_png, out_png)
                if not ok_retry:
                    is_blank = True

        if is_blank:
            try:
                out_png.unlink(missing_ok=True)
            except OSError:
                pass
            return {
                "ok": False,
                "cached": False,
                "preview_path": "",
                "status": "blank",
                "is_blank": True,
                "is_blank_hint": True,
                "error": "Captured preview is blank/monochrome after retry.",
            }

        return {
            "ok": True,
            "cached": False,
            "preview_path": str(out_png),
            "status": "ready",
            "is_blank": False,
            "is_blank_hint": False,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "cached": False,
            "preview_path": "",
            "status": "failed",
            "error": f"Preview render timed out after {timeout_s:.0f}s.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "cached": False,
            "preview_path": "",
            "status": "failed",
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }
    finally:
        # Clean temporary directory safely
        try:
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def render_html_file_thumbnail_png(
    abs_path: Path,
    cache_key: str,
    *,
    title_hint: str = "",
    timeout_s: float = 10.0,
) -> Path | None:
    """Fast, bounded headless browser capture for any local `.html` file thumbnail (reports or webapps).

    Returns a verified non-blank cached PNG under `APP_PREVIEWS_DIR`, or `None` if headless Chromium/Edge
    is unavailable, timed out, or captured a blank page (allowing caller to render an honest HTML doc card).
    """
    ensure_previews_dir()
    safe_key = hashlib.sha1((cache_key or str(abs_path)).encode("utf-8", errors="ignore")).hexdigest()[:16]
    out_png = APP_PREVIEWS_DIR / f"fhtml_{safe_key}.png"
    if out_png.exists() and out_png.stat().st_size > 1024 and not is_cached_preview_blank(out_png):
        return out_png

    browser = detect_headless_browser()
    if browser is None:
        return None

    src = Path(strip_win_extended_prefix(str(abs_path))).resolve(strict=False)
    if not src.exists() or not src.is_file():
        return None

    try:
        size_bytes = int(src.stat().st_size)
    except OSError:
        return None
    if size_bytes <= 0:
        return None

    vtime_ms = 2400 if size_bytes > 1_000_000 else 1600
    tmp_dir = Path(tempfile.mkdtemp(prefix="atlas_fhtml_", dir=str(APP_PREVIEWS_DIR)))
    target_uri = src.as_uri()
    try:
        wrapped_html, needs_wrap = prepare_renderable_html(src, title_hint=title_hint)
        if needs_wrap and wrapped_html:
            wf = tmp_dir / "wrapped.html"
            wf.write_text(wrapped_html, encoding="utf-8")
            target_uri = wf.as_uri()
        elif len(str(src)) >= 210 and size_bytes <= 2_000_000:
            raw_html = src.read_text(encoding="utf-8", errors="replace")
            base_tag = f'<base href="{src.parent.as_uri().rstrip("/")}/" />'
            m_head = _HEAD_OPEN_RE.search(raw_html)
            staged_html = (
                raw_html[: m_head.end()] + "\n" + base_tag + raw_html[m_head.end() :]
                if m_head
                else base_tag + "\n" + raw_html
            )
            sf = tmp_dir / "staged.html"
            sf.write_text(staged_html, encoding="utf-8")
            target_uri = sf.as_uri()

        raw_png = tmp_dir / "capture.png"
        user_data_dir = tmp_dir / "profile"
        cmd = [
            str(browser),
            "--headless=new",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--metrics-recording-only",
            "--mute-audio",
            "--use-gl=angle",
            "--use-angle=swiftshader",
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--allow-file-access-from-files",
            f"--user-data-dir={user_data_dir}",
            f"--window-size={PREVIEW_VIEWPORT_W},{PREVIEW_VIEWPORT_H}",
            "--force-device-scale-factor=1",
            f"--virtual-time-budget={vtime_ms}",
            f"--screenshot={raw_png}",
            target_uri,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max(4.0, float(timeout_s)),
            creationflags=creationflags,
            check=False,
        )
        if not raw_png.exists() or raw_png.stat().st_size < 512:
            return None

        ok, is_blank = _downscale_and_save_16_10(raw_png, out_png)
        if not ok or is_blank:
            try:
                out_png.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return out_png
    except Exception:
        return None
    finally:
        try:
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


class WebAppPreviewWorker:
    """Single-worker incremental background queue for headless Web App preview screenshots."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self._queue: queue.Queue[tuple[str, bool]] = queue.Queue()
        self._lock = threading.Lock()
        self._queued_ids: set[str] = set()
        self._active_id: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="AtlasWebAppPreviewWorker",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(("__STOP__", False))
        except Exception:
            pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def enqueue(self, app_ids: list[str], *, force: bool = False) -> int:
        if not app_ids:
            return 0
        self.start()
        added = 0
        with self._lock:
            for aid in app_ids:
                if not aid:
                    continue
                if not force and (aid in self._queued_ids or aid == self._active_id):
                    continue
                self._queued_ids.add(aid)
                self._queue.put((aid, force))
                added += 1
        return added

    def enqueue_pending_from_db(self, *, force: bool = False) -> int:
        if not self.db_path.exists():
            return 0
        conn = get_connection(self.db_path, read_only=True)
        try:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_apps';"
            ).fetchone()
            if not has_tbl:
                return 0
            if force:
                rows = conn.execute(
                    "SELECT id FROM web_apps WHERE is_missing = 0 ORDER BY is_canonical DESC, updated_at DESC;"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, sha256, preview_path, preview_status
                    FROM web_apps
                    WHERE is_missing = 0
                    ORDER BY is_canonical DESC, updated_at DESC;
                    """
                ).fetchall()
                need: list[str] = []
                for r in rows:
                    p_str = str(r["preview_path"] or "")
                    st = str(r["preview_status"] or "pending")
                    if st == "blank":
                        continue
                    cached_p = preview_cache_path(str(r["sha256"] or ""), app_id=str(r["id"]))
                    has_valid_stored = bool(p_str and Path(p_str).exists() and not is_cached_preview_blank(p_str))
                    has_valid_cached = bool(cached_p.exists() and not is_cached_preview_blank(cached_p))
                    if st != "ready" or not (has_valid_stored or has_valid_cached):
                        need.append(str(r["id"]))
                return self.enqueue(need, force=False)
            return self.enqueue([str(r["id"]) for r in rows], force=True)
        except Exception as exc:
            logger.debug("enqueue_pending_from_db failed: %s", exc)
            return 0
        finally:
            conn.close()

    def status(self, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
        with self._lock:
            is_running = bool(
                self._thread is not None
                and self._thread.is_alive()
                and (self._active_id is not None or not self._queue.empty())
            )
            rendering = 1 if self._active_id is not None else 0

        pending = 0
        ready = 0
        failed = 0
        blank = 0
        if conn is not None:
            try:
                rows = conn.execute(
                    "SELECT preview_status, COUNT(*) AS c FROM web_apps WHERE is_missing = 0 GROUP BY preview_status;"
                ).fetchall()
                for r in rows:
                    st = str(r["preview_status"] or "pending")
                    c = int(r["c"] or 0)
                    if st == "ready":
                        ready += c
                    elif st == "failed":
                        failed += c
                    elif st == "blank":
                        blank += c
                    elif st == "rendering":
                        rendering = max(rendering, c)
                    else:
                        pending += c
            except Exception:
                pass
        return {
            "running": is_running,
            "pending": pending,
            "rendering": rendering,
            "ready": ready,
            "failed": failed,
            "blank": blank,
            "browser_available": detect_headless_browser() is not None,
        }

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                aid, force = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if aid == "__STOP__":
                break
            with self._lock:
                self._queued_ids.discard(aid)
                self._active_id = aid
            try:
                self._render_one(aid, force=force)
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    break
                logger.warning("Preview worker error for %s: %s", aid, exc)
            except Exception as exc:
                logger.warning("Preview worker error for %s: %s", aid, exc)
            finally:
                with self._lock:
                    if self._active_id == aid:
                        self._active_id = None
                self._queue.task_done()

    def _render_one(self, app_id: str, *, force: bool = False) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size == 0:
            return
        conn = get_connection(self.db_path, read_only=False)
        conn.execute("PRAGMA busy_timeout = 30000;")
        try:
            row = conn.execute(
                "SELECT id, abs_path, title, sha256, preview_path, preview_status FROM web_apps WHERE id = ? AND is_missing = 0;",
                (app_id,),
            ).fetchone()
            if row is None:
                return
            sha = str(row["sha256"] or "")
            abs_p = Path(strip_win_extended_prefix(str(row["abs_path"] or "")))
            title_hint = str(row["title"] or abs_p.stem)
            out_png = preview_cache_path(sha, app_id=app_id)
            now_iso = utc_now_iso()

            if not force and out_png.exists() and out_png.stat().st_size > 1024 and not is_cached_preview_blank(out_png):
                conn.execute(
                    """
                    UPDATE web_apps
                    SET preview_path = ?, preview_status = 'ready', preview_updated_at = ?
                    WHERE id = ? OR (sha256 != '' AND sha256 = ?);
                    """,
                    (str(out_png), now_iso, app_id, sha),
                )
                conn.commit()
                return

            conn.execute(
                "UPDATE web_apps SET preview_status = 'rendering' WHERE id = ?;",
                (app_id,),
            )
            conn.commit()
        finally:
            conn.close()

        res = render_web_app_preview(abs_p, sha, app_id=app_id, title_hint=title_hint, force=force)
        if not self.db_path.exists() or self.db_path.stat().st_size == 0:
            return
        now_iso = utc_now_iso()
        conn2 = get_connection(self.db_path, read_only=False)
        conn2.execute("PRAGMA busy_timeout = 30000;")
        try:
            if res.get("ok") and res.get("preview_path"):
                conn2.execute(
                    """
                    UPDATE web_apps
                    SET preview_path = ?, preview_status = 'ready', preview_updated_at = ?
                    WHERE id = ? OR (sha256 != '' AND sha256 = ?);
                    """,
                    (str(res["preview_path"]), now_iso, app_id, sha),
                )
            elif res.get("status") == "blank":
                conn2.execute(
                    """
                    UPDATE web_apps
                    SET preview_path = '', preview_status = 'blank', preview_updated_at = ?
                    WHERE id = ? OR (sha256 != '' AND sha256 = ?);
                    """,
                    (now_iso, app_id, sha),
                )
            else:
                conn2.execute(
                    """
                    UPDATE web_apps
                    SET preview_status = 'failed', preview_updated_at = ?
                    WHERE id = ?;
                    """,
                    (now_iso, app_id),
                )
            conn2.commit()
        finally:
            conn2.close()


_GLOBAL_WORKERS: dict[str, WebAppPreviewWorker] = {}
_GLOBAL_WORKERS_LOCK = threading.Lock()


def get_preview_worker(db_path: Path | None = None) -> WebAppPreviewWorker:
    resolved = str((Path(db_path) if db_path is not None else DEFAULT_DB_PATH).resolve(strict=False)).lower()
    with _GLOBAL_WORKERS_LOCK:
        w = _GLOBAL_WORKERS.get(resolved)
        if w is None:
            w = WebAppPreviewWorker(db_path=db_path or DEFAULT_DB_PATH)
            _GLOBAL_WORKERS[resolved] = w
        return w
