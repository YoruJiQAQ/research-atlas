"""Strictly read-only Antigravity, Codex, and optional Zotero session & reasoning-pivot indexer."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import config as _cfg
from .config import (
    ANTIGRAVITY_CLI_HOME,
    ANTIGRAVITY_HOME,
    ANTIGRAVITY_PROJECTS_DIR,
    ANTIGRAVITY_WORKSPACE_ID,
    CODEX_HOME,
    CODEX_WORKSPACE_ID,
    DEFAULT_CORPUS_ROOT,
    DEFAULT_CORPUS_WORKSPACE_ID,
    MAX_FTS_BODY_CHARS,
    ZOTERO_HOME,
    is_privacy_excluded,
    strip_win_extended_prefix,
)
from .fs_indexer import tokenize_for_fts
from .schema import delete_search_doc, ensure_migrations, make_stable_id, upsert_search_doc, utc_now_iso
from .taxonomy import ProjectPathMatcher, get_taxonomy_rules

# ---------------------------------------------------------------------------
# Regex patterns for cross-agent links, local file refs, and scientific pivots
# ---------------------------------------------------------------------------

_RE_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_RE_CODEX_URI = re.compile(r"codex://threads/([0-9a-f\-]{36})", re.IGNORECASE)
_RE_CONV_URI = re.compile(r"conversation://([0-9a-f\-]{36})", re.IGNORECASE)
_RE_AGY_ZH = re.compile(r"agy会话\s*([0-9a-f\-]{36})", re.IGNORECASE)
_RE_FILE_URI = re.compile(r"file:///([^\s\)\]>\"'`]+)", re.IGNORECASE)
_RE_WIN_ABS_PATH = re.compile(
    r"[A-Za-z]:[\\/][^\s\"'`<>|*?\]\)]+",
    re.IGNORECASE,
)
_RE_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_RE_CODEX_TOOL_XML_PAIRED = re.compile(
    r"<send_user_message_[^>]*>.*?</send_user_message_[^>]*>",
    re.DOTALL | re.IGNORECASE,
)
_RE_CODEX_TOOL_XML_UNCLOSED_JSON = re.compile(
    r"<send_user_message_[a-zA-Z0-9_]*[^>]*>\s*\[\s*\{\s*\"questionItemId\".*$",
    re.DOTALL | re.IGNORECASE,
)
_RE_CODEX_TOOL_XML_TAG = re.compile(
    r"</?send_user_message_[a-zA-Z0-9_]*[^>]*>",
    re.IGNORECASE,
)
_RE_CODEX_TOOL_XML_UNCLOSED = re.compile(
    r"<send_user_message_[a-z_]+[^\n]*",
    re.IGNORECASE,
)
_RE_EMPTY_Q_PREFIX = re.compile(r"^Q:\s*->\s*")
_RE_PBTXT_TITLE = re.compile(r'^\s*title\s*:\s*"((?:[^"\\]|\\.)*)"', re.MULTILINE)
_RE_WS = re.compile(r"\s+")

# Domain-gating signals (keep hobby/internal-tooling sessions distinct from user projects)
_HOBBY_PATH_MARKERS = ("minecraft", "steam", "game")
_INFRA_PATH_MARKERS = (
    "research-atlas",
    "codex-supervisor",
    "lan-compute",
    "appdata/local/temp",
    "appdata\\local\\temp",
    "/.gemini/",
    "\\.gemini\\",
    "/.codex/",
    "\\.codex\\",
)


def _hobby_path_markers() -> tuple[str, ...]:
    extra = get_taxonomy_rules().get("extra_hobby_path_markers") or ()
    return tuple(dict.fromkeys([*_HOBBY_PATH_MARKERS, *(str(x).lower() for x in extra if x)]))


def _infra_path_markers() -> tuple[str, ...]:
    extra = get_taxonomy_rules().get("extra_infra_path_markers") or ()
    return tuple(dict.fromkeys([*_INFRA_PATH_MARKERS, *(str(x).lower() for x in extra if x)]))


def _zotero_module_enabled() -> bool:
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        try:
            return bool(fn("zotero"))
        except Exception:
            return False
    return False


# Multi-domain technical & research topic tags (software engineering + scientific computing)
_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("architecture", re.compile(r"\b(?:architecture|refactor|schema|migration|API|endpoint|protocol)\b|架构|重构|接口设计", re.IGNORECASE)),
    ("testing", re.compile(r"\b(?:unittest|pytest|vitest|regression|benchmark|verification)\b|单元测试|回归测试|验证测试", re.IGNORECASE)),
    ("performance", re.compile(r"\b(?:latency|throughput|profiling|caching|memory|concurrency)\b|性能优化|并发|缓存", re.IGNORECASE)),
    ("simulation", re.compile(r"\b(?:simulation|solver|FEM|FVM|MD|DFT|kMC|Monte\s+Carlo|finite\s+element)\b|数值模拟|仿真|有限元|有限体积", re.IGNORECASE)),
    ("experiment", re.compile(r"\b(?:experiment|microscopy|diffraction|spectroscopy|calibration|dataset)\b|实验|表征|标定|数据集", re.IGNORECASE)),
    ("manuscript", re.compile(r"\b(?:manuscript|thesis|proposal|paper|figure|caption|documentation)\b|论文|开题报告|图表|技术文档", re.IGNORECASE)),
    ("ml_data", re.compile(r"\b(?:embedding|vector|model|training|inference|pipeline|SQLite|FTS5)\b|向量检索|检索管线|机器学习", re.IGNORECASE)),
    ("deployment", re.compile(r"\b(?:docker|kubernetes|slurm|scheduler|release|packaging|build)\b|部署|打包|发布", re.IGNORECASE)),
)

# Reasoning pivot detectors
_RE_REFUTATION = re.compile(
    r"(?:^|\n)\s*(?:不是[。！，]|不对[。！]|并不能|不会形成|错误在于|反例|counterexample|refut|does\s+not\s+hold|invalid\s+assumption|没有通过.*判据)",
    re.IGNORECASE,
)
_RE_PARAM_CORR = re.compile(
    r"(?:数量级|原文写成|参数污染|参数修正|单位换算|符号歧义|临界值.*区分|order\s+of\s+magnitude|unit\s+conversion|parameter\s+mismatch|carry-?over|sign\s+error)",
    re.IGNORECASE,
)
_RE_BUG_FIX = re.compile(
    r"(?:\bbug\b|修复|fixed\b|双计数|double\s+count|race\s+condition|off-by-one|regression|自相矛盾|维度错误|漏掉.*项|root\s+cause)",
    re.IGNORECASE,
)
_RE_USER_CHALLENGE = re.compile(
    r"(?:哪里出问题|也是.*吗|也都是.*吗|不是.*吗|不合格|严重错误|修正|解释一下|具体是怎么样的|为什么|有什么区别|哪个会话|why\s+did|what\s+went\s+wrong)",
    re.IGNORECASE,
)
_RE_USER_DECISION_CORRECTION = re.compile(
    r"(?:错了|不对|不要|改用|采纳|定稿|确认|删掉|换成|换用|别放|不用|不能用|作废|以这个为准|采用这个|取消|\bwrong\b|\breject\b|\badopt\b|use\s+instead|\bfinal\b|\bcorrection\b|\bignore\b|drop\s+this|do\s+not\s+use)",
    re.IGNORECASE,
)
_RE_USER_DECISION_POSITIVE = re.compile(
    r"(?:采纳|定稿|确认|以这个为准|采用这个|\badopt\b|\bfinal\b)",
    re.IGNORECASE,
)
_RE_CONCLUSION_HDR = re.compile(
    r"(?:###\s*(?:核心结论|结论|直接结论|一、|总结|验证通过|Key\s+Findings|Summary)|^\*\*直接结论\*\*|^\*\*核心结论\*\*|直接回答)",
    re.MULTILINE | re.IGNORECASE,
)


def _detect_user_decision_correction(text: str) -> tuple[bool, str, str]:
    """Detect short or substantive user correction/decision turns independent of assistant Top-K.

    Returns: (matched, anchor_kind, claim_kind).
    """
    clean = _RE_WS.sub(" ", (text or "")).strip()
    if len(clean) < 4 or len(clean) > 4000:
        return False, "question", "correction"
    # Ignore pure boilerplate or single-word confirmations without content
    if clean.lower() in ("final", "ok", "yes", "no", "confirm", "确认", "好的"):
        return False, "question", "decision"
    if not _RE_USER_DECISION_CORRECTION.search(clean):
        return False, "question", "correction"
    if _RE_USER_DECISION_POSITIVE.search(clean) and not any(
        neg in clean.lower() for neg in ("错了", "不对", "不要", "改用", "删掉", "别放", "不用", "不能用", "wrong", "reject", "ignore")
    ):
        return True, "pivot", "decision"
    return True, "parameter_correction", "correction"


def _upsert_research_claim(
    conn: sqlite3.Connection,
    *,
    project_id: str | None,
    claim_text: str,
    claim_kind: str,
    source_id: str,
    source_coord: str,
    occurred_at: str,
    now_iso: str,
) -> None:
    if not project_id or not claim_text.strip():
        return
    conn.execute(
        """
        INSERT INTO research_claims (
            project_id, claim_text, claim_kind, status,
            source_kind, source_id, source_coord, occurred_at, updated_at
        ) VALUES (?, ?, ?, 'active', 'anchor', ?, ?, ?, ?);
        """,
        (
            project_id,
            _RE_WS.sub(" ", claim_text).strip()[:420],
            claim_kind,
            source_id,
            source_coord,
            occurred_at,
            now_iso,
        ),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _open_ro_sqlite(db_path: Path, busy_timeout_ms: int = 5000) -> sqlite3.Connection | None:
    if not db_path.exists():
        return None
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=max(0.2, busy_timeout_ms / 1000.0))
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
        conn.execute("PRAGMA query_only = ON;")
        return conn
    except sqlite3.Error:
        return None


def _normalize_iso(val: Any) -> str:
    """Convert Antigravity datetime strings or Unix timestamps (s or ms) to UTC ISO-8601."""
    if val is None or val == "":
        return utc_now_iso()
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            return utc_now_iso()
    s = str(val).strip()
    if not s:
        return utc_now_iso()
    if s.isdigit():
        return _normalize_iso(int(s))
    # Antigravity format: '2026-12-22 15:40:15.1234567+00:00'
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", s)
    if m:
        return f"{m.group(1)}T{m.group(2)}Z"
    return s


def _decode_file_uri(uri: str) -> str:
    s = unquote(uri.strip())
    if s.lower().startswith("file:///"):
        s = s[8:]
    elif s.lower().startswith("file://"):
        s = s[7:]
    s = strip_win_extended_prefix(s)
    # Normalize Windows drive letter
    if len(s) >= 2 and s[1] == ":":
        s = s[0].upper() + s[1:]
    return s.replace("/", "\\")


def _sanitize_codex_text(raw: str) -> str:
    """Strip internal Codex tool XML wrapper tags (`<send_user_message_*>`) cleanly."""
    if not raw:
        return ""
    if "send_user_message_" not in raw.lower():
        return raw.strip()
    s = _RE_CODEX_TOOL_XML_PAIRED.sub("", raw)
    s = _RE_CODEX_TOOL_XML_UNCLOSED_JSON.sub("", s)
    s = _RE_CODEX_TOOL_XML_TAG.sub("", s)
    s = _RE_CODEX_TOOL_XML_UNCLOSED.sub("", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _extract_user_text(raw: str) -> str:
    """Strip Antigravity <USER_REQUEST> / <ADDITIONAL_METADATA> wrappers cleanly."""
    if not raw:
        return ""
    m = _RE_USER_REQ.search(raw)
    if m:
        return m.group(1).strip()
    # Strip trailing ADDITIONAL_METADATA if present without USER_REQUEST tag
    idx = raw.find("<ADDITIONAL_METADATA>")
    if idx != -1:
        return raw[:idx].strip()
    return raw.strip()


def _clean_title_from_text(text: str, max_len: int = 110) -> str:
    for line in text.splitlines():
        s = re.sub(r"^[#>*`\-\s]+", "", line).strip()
        s = s.replace("**", "").replace("`", "")
        if len(s) >= 6 and not s.startswith(("http://", "https://", "file://", "---", "|")):
            s = _RE_WS.sub(" ", s)
            return s[:max_len]
    s = _RE_WS.sub(" ", text).strip()
    return s[:max_len]


def _extract_topic_tags(text: str) -> list[str]:
    tags: list[str] = []
    for tag, pat in _TOPIC_PATTERNS:
        if pat.search(text):
            tags.append(tag)
    return tags


def _default_ws_roots() -> list[tuple[str, str, str]]:
    get_root = getattr(_cfg, "get_default_corpus_root", None)
    root = get_root() if callable(get_root) else DEFAULT_CORPUS_ROOT
    get_ws_id = getattr(_cfg, "get_default_corpus_workspace_id", None)
    ws_id = get_ws_id() if callable(get_ws_id) else DEFAULT_CORPUS_WORKSPACE_ID
    return [(ws_id, root.as_posix().rstrip("/"), "general")]


def _rel_under_workspaces(
    path_str: str,
    ws_roots: list[tuple[str, str, str]] | None = None,
) -> tuple[str, str, str] | None:
    norm = strip_win_extended_prefix(path_str).replace("\\", "/")
    norm_low = norm.lower()
    roots = ws_roots if ws_roots is not None else _default_ws_roots()
    for ws_id, root_norm, ws_domain in roots:
        rn = root_norm.rstrip("/")
        if not rn:
            continue
        rn_low = rn.lower()
        if norm_low == rn_low:
            return ws_id, "", ws_domain
        if norm_low.startswith(rn_low + "/"):
            return ws_id, norm[len(rn) + 1 :].strip("/"), ws_domain
    return None


def _rel_under_corpus(path_str: str) -> str | None:
    hit = _rel_under_workspaces(path_str, _default_ws_roots())
    return hit[1] if hit is not None else None


def _extract_linked_paths(
    text: str,
    ws_roots: list[tuple[str, str, str]] | None = None,
) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    roots = ws_roots if ws_roots is not None else _default_ws_roots()
    zotero_on = _zotero_module_enabled()
    for m in _RE_FILE_URI.finditer(text):
        p = _decode_file_uri("file:///" + m.group(1))
        low = p.lower()
        ws_hit = _rel_under_workspaces(p, roots)
        if ws_hit is not None or (zotero_on and "zotero" in low):
            if ws_hit is not None and ws_hit[1] and is_privacy_excluded(ws_hit[1])[0]:
                continue
            if low not in seen:
                seen.add(low)
                found.append(p)
    # Match workspace paths explicitly (including roots containing spaces)
    for _ws_id, root_norm, _ws_dom in roots:
        rn = root_norm.rstrip("/")
        if not rn:
            continue
        pat_prefix = re.escape(rn).replace("/", r"[\\/]")
        for m in re.finditer(pat_prefix + r"[\\/][^\s\"'`<>|*?\]\)]+", text, flags=re.IGNORECASE):
            p = m.group(0).rstrip(".,;:)")
            ws_hit = _rel_under_workspaces(p, roots)
            if ws_hit is not None and ws_hit[1] and is_privacy_excluded(ws_hit[1])[0]:
                continue
            low = p.lower()
            if low not in seen:
                seen.add(low)
                found.append(p)
    for m in _RE_WIN_ABS_PATH.finditer(text):
        p = m.group(0).rstrip(".,;:)")
        ws_hit = _rel_under_workspaces(p, roots)
        if ws_hit is None:
            continue
        if ws_hit[1] and is_privacy_excluded(ws_hit[1])[0]:
            continue
        low = p.lower()
        if low not in seen:
            seen.add(low)
            found.append(p)
    return found[:12]


def _classify_path_project_and_domain(
    paths: list[str],
    matcher: ProjectPathMatcher,
    proj_domains: dict[str, str],
    project_name_hint: str = "",
    ws_roots: list[tuple[str, str, str]] | None = None,
    matchers_by_ws: dict[str, ProjectPathMatcher] | None = None,
) -> tuple[str | None, str]:
    """Resolve local path list to (project_id, domain) across research and general workspaces."""
    hobby_markers = _hobby_path_markers()
    infra_markers = _infra_path_markers()
    hint_low = project_name_hint.lower()
    if any(m in hint_low for m in hobby_markers):
        return None, "hobby"

    umbrella_id = str(get_taxonomy_rules().get("default_corpus_umbrella_id") or "").strip()
    saw_external_project_path = False

    for raw_p in paths:
        if not raw_p:
            continue
        p = _decode_file_uri(raw_p) if raw_p.lower().startswith("file:") else strip_win_extended_prefix(raw_p)
        low = p.lower().replace("\\", "/")

        if any(m in low for m in hobby_markers):
            return None, "hobby"

        ws_hit = _rel_under_workspaces(p, ws_roots)
        if ws_hit is not None:
            ws_id, rel, ws_domain = ws_hit
            if not rel:
                get_ws_id = getattr(_cfg, "get_default_corpus_workspace_id", None)
                default_ws_id = get_ws_id() if callable(get_ws_id) else DEFAULT_CORPUS_WORKSPACE_ID
                if (
                    umbrella_id
                    and umbrella_id in proj_domains
                    and ws_id == default_ws_id
                    and proj_domains.get(umbrella_id) == ws_domain
                ):
                    return umbrella_id, proj_domains[umbrella_id]
                return None, ws_domain
            ws_matcher = (matchers_by_ws or {}).get(ws_id) or matcher
            pid = ws_matcher.match(rel)
            if pid:
                return pid, proj_domains.get(pid, ws_domain)
            return None, ws_domain

        if any(m.replace("\\", "/") in low for m in infra_markers):
            return None, "infra"

        saw_external_project_path = True

    if saw_external_project_path:
        return None, "general"
    return None, "infra"


def _score_and_classify_turn(
    role: str,
    text: str,
    *,
    phase: str = "",
    has_tool_calls: bool = False,
    hydrated_from_full: bool = False,
) -> tuple[float, str, list[str]]:
    """Score a turn for anchor extraction; returns (signal_score, anchor_kind, topic_tags)."""
    if not text or len(text) < 12:
        return 0.0, "conclusion", []

    tags = _extract_topic_tags(text)
    score = 0.0
    kind = "conclusion"

    if role == "user":
        if len(text) > 12000:
            # Usually a pasted log dump rather than a focused pivot question
            score -= 0.15
        is_challenge = bool(_RE_USER_CHALLENGE.search(text))
        if is_challenge:
            score += 0.55
            kind = "pivot" if any(k in text for k in ("修正", "哪里出问题", "不合格", "严重错误", "不对")) else "question"
        if _RE_PARAM_CORR.search(text):
            score += 0.35
            kind = "parameter_correction"
        if len(tags) >= 1:
            score += min(0.35, 0.12 * len(tags))
        if len(tags) == 0 and not is_challenge:
            return 0.0, "question", []
        return min(1.0, score), kind, tags

    # Assistant turn
    if has_tool_calls and not hydrated_from_full and phase != "final_answer":
        # Intermediate tool-call narration; keep threshold very high
        if len(text) < 500:
            return 0.0, "conclusion", tags

    if phase == "final_answer":
        score += 0.45
    elif not has_tool_calls:
        score += 0.25

    if hydrated_from_full:
        score += 0.35  # Long elided scientific synthesis replies are prime anchors!

    if len(text) >= 1500:
        score += 0.20
    elif len(text) >= 500:
        score += 0.12
    elif len(text) >= 220:
        score += 0.06

    if _RE_CONCLUSION_HDR.search(text):
        score += 0.18
    if _RE_REFUTATION.search(text):
        score += 0.30
        kind = "refutation"
    elif _RE_PARAM_CORR.search(text):
        score += 0.28
        kind = "parameter_correction"
    elif _RE_BUG_FIX.search(text):
        score += 0.24
        kind = "bug_fix"
    elif len(tags) >= 3 and any(t in tags for t in ("architecture", "simulation", "experiment", "ml_data")):
        score += 0.20
        kind = "hypothesis"

    if tags:
        score += min(0.32, 0.09 * len(tags))
    elif phase != "final_answer" and not hydrated_from_full:
        return 0.0, "conclusion", []

    return min(1.0, score), kind, tags


def _refine_project_id_for_session(
    base_pid: str | None,
    title: str,
    preview: str,
    cwd: str,
    tags: list[str],
) -> str | None:
    """Apply optional profile-defined project refinement rules for umbrella folders."""
    rules = get_taxonomy_rules().get("session_project_refinement_rules")
    if not isinstance(rules, list) or not rules:
        return base_pid
    low = f"{title} {preview} {cwd}".lower()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        bpid = rule.get("base_project_id")
        if bpid and bpid != base_pid:
            continue
        kws = rule.get("keywords") or []
        target = str(rule.get("target_project_id") or "").strip()
        if target and any(str(k).lower() in low for k in kws if k):
            return target
    return base_pid


def _load_antigravity_projects_map() -> dict[str, tuple[str, list[str]]]:
    """Read ~/.gemini/config/projects/*.json -> {proj_uuid: (name, [decoded_paths])}."""
    result: dict[str, tuple[str, list[str]]] = {}
    if not ANTIGRAVITY_PROJECTS_DIR.exists():
        return result
    for pfile in ANTIGRAVITY_PROJECTS_DIR.glob("*.json"):
        try:
            data = json.loads(pfile.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        pid = pfile.stem
        name = str(data.get("name") or "")
        paths: list[str] = []
        res = (data.get("projectResources") or {}).get("resources") or []
        for item in res:
            if isinstance(item, dict) and item.get("folderUri"):
                paths.append(_decode_file_uri(str(item["folderUri"])))
        result[pid] = (name, paths)
    return result


def _read_annotation_title(conv_id: str) -> str:
    pbtxt = ANTIGRAVITY_HOME / "annotations" / f"{conv_id}.pbtxt"
    if not pbtxt.exists():
        return ""
    try:
        txt = pbtxt.read_text(encoding="utf-8", errors="replace")[:4096]
        m = _RE_PBTXT_TITLE.search(txt)
        if m:
            raw = m.group(1)
            try:
                return json.loads(f'"{raw}"')
            except Exception:
                return raw
    except OSError:
        pass
    return ""


def _load_codex_session_titles() -> dict[str, str]:
    """Read ~/.codex/session_index.jsonl (custom title precedence, last write wins)."""
    titles: dict[str, str] = {}
    idx_path = CODEX_HOME / "session_index.jsonl"
    if not idx_path.exists():
        return titles
    try:
        with idx_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                tid = str(obj.get("id") or "").strip()
                tname = str(obj.get("thread_name") or "").strip()
                if tid and tname:
                    titles[tid] = tname
    except OSError:
        pass
    return titles


# ---------------------------------------------------------------------------
# Antigravity Transcript Indexing
# ---------------------------------------------------------------------------

def _index_antigravity(
    conn: sqlite3.Connection,
    matcher: ProjectPathMatcher,
    proj_domains: dict[str, str],
    file_rel_to_id: dict[tuple[str, str], str],
    all_conv_registry: dict[str, str],
    cross_ref_queue: list[tuple[str, str, str, str]],
    *,
    ws_roots: list[tuple[str, str, str]] | None = None,
    matchers_by_ws: dict[str, ProjectPathMatcher] | None = None,
) -> tuple[int, int, set[str]]:
    """Index Antigravity Desktop & CLI conversations, hydrated anchors, artifacts, and forks."""
    summaries_db = ANTIGRAVITY_HOME / "conversation_summaries.db"
    src = _open_ro_sqlite(summaries_db)
    if src is None:
        return 0, 0, set()

    try:
        agy_projects = _load_antigravity_projects_map()
        parent_map: dict[str, str] = {}
        try:
            for r in src.execute("SELECT conversation_id, parent_id FROM conversation_parents;").fetchall():
                parent_map[str(r["conversation_id"])] = str(r["parent_id"])
        except sqlite3.Error:
            pass

        rows = src.execute(
            """
            SELECT conversation_id, title, preview, step_count, last_modified_time,
                   workspace_uris, project_id, parent_conversation_id, nesting_depth,
                   app_data_dir, last_user_input_time
            FROM conversation_summaries
            ORDER BY step_count DESC, last_modified_time DESC;
            """
        ).fetchall()
    finally:
        src.close()

    # Pre-register all Antigravity UUIDs so bare UUID cross-references resolve cleanly
    for r in rows:
        cid = str(r["conversation_id"])
        app_dir = str(r["app_data_dir"] or "antigravity")
        agent = "antigravity_cli" if app_dir == "antigravity-cli" else "antigravity"
        all_conv_registry[cid.lower()] = f"{agent}:{cid}"

    now_iso = utc_now_iso()
    convs_indexed = 0
    anchors_upserted = 0
    updated_conv_ids: set[str] = set()

    # Preload existing Antigravity conversations so unchanged transcripts (incl. 100MB+ transcript_full.jsonl) are skipped cleanly!
    existing_agy: dict[str, tuple[str, int, str, str | None, str, str]] = {}
    for er in conn.execute(
        """
        SELECT id, last_modified_at, step_count, title, project_id, domain, indexed_at
        FROM conversations
        WHERE agent IN ('antigravity', 'antigravity_cli');
        """
    ).fetchall():
        existing_agy[str(er["id"])] = (
            str(er["last_modified_at"] or ""),
            int(er["step_count"] or 0),
            str(er["title"] or ""),
            er["project_id"],
            str(er["domain"] or ""),
            str(er["indexed_at"] or ""),
        )

    # Global dedup map for shared branched prefixes across conversations
    seen_step_hashes: dict[str, str] = {}
    # Track max step_index per conversation in same project for fork continuation detection
    conv_end_steps: list[tuple[str, str | None, int]] = []
    pending_forks: list[tuple[str, str | None, int]] = []

    for r in rows:
        native_id = str(r["conversation_id"])
        app_dir = str(r["app_data_dir"] or "antigravity")
        agent = "antigravity_cli" if app_dir == "antigravity-cli" else "antigravity"
        conv_id = f"{agent}:{native_id}"
        brain_base = ANTIGRAVITY_CLI_HOME if agent == "antigravity_cli" else ANTIGRAVITY_HOME
        brain_dir = brain_base / "brain" / native_id
        transcript_path = brain_dir / ".system_generated" / "logs" / "transcript.jsonl"
        transcript_full_path = brain_dir / ".system_generated" / "logs" / "transcript_full.jsonl"

        title = str(r["title"] or "").strip()
        if not title:
            title = _read_annotation_title(native_id)
        preview = str(r["preview"] or "").strip()
        if not title and preview:
            title = _clean_title_from_text(preview, 90)
        if not title:
            title = f"{agent} {native_id[:8]}"

        # Collect workspace paths from config/projects/*.json + workspace_uris JSON array
        ws_paths: list[str] = []
        agy_pid = str(r["project_id"] or "")
        agy_pname = ""
        if agy_pid in agy_projects:
            agy_pname, p_paths = agy_projects[agy_pid]
            ws_paths.extend(p_paths)
        raw_uris = str(r["workspace_uris"] or "").strip()
        if raw_uris:
            try:
                parsed = json.loads(raw_uris)
                if isinstance(parsed, list):
                    for u in parsed:
                        if isinstance(u, str) and u.strip():
                            ws_paths.append(_decode_file_uri(u))
            except Exception:
                pass

        cwd = ws_paths[0] if ws_paths else ""
        project_id, domain = _classify_path_project_and_domain(
            ws_paths,
            matcher,
            proj_domains,
            agy_pname,
            ws_roots=ws_roots,
            matchers_by_ws=matchers_by_ws,
        )

        # Inherit parent's project & domain for subagent child conversations if unassigned
        raw_parent = str(r["parent_conversation_id"] or "") or parent_map.get(native_id, "")
        parent_conv_id = all_conv_registry.get(raw_parent.lower()) if raw_parent else None
        if project_id is None and parent_conv_id:
            prow = conn.execute(
                "SELECT project_id, domain FROM conversations WHERE id = ?;", (parent_conv_id,)
            ).fetchone()
            if prow:
                project_id = prow["project_id"]
                domain = str(prow["domain"])

        # Incremental fast-skip: avoid re-reading huge transcript.jsonl / transcript_full.jsonl and rewriting FTS5 on unchanged sessions!
        last_modified_at = _normalize_iso(r["last_modified_time"])
        step_count = int(r["step_count"] or 0)
        prev_agy = existing_agy.get(conv_id)
        if prev_agy is not None:
            p_mod, p_steps, p_title, p_pid, p_dom, p_idx_at = prev_agy
            tr_fresh = True
            if transcript_path.exists():
                try:
                    tr_iso = datetime.fromtimestamp(
                        transcript_path.stat().st_mtime, tz=timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
                    if p_idx_at and tr_iso > p_idx_at:
                        tr_fresh = False
                except OSError:
                    pass
            if (
                tr_fresh
                and p_mod == last_modified_at
                and p_steps == step_count
                and p_title == title
            ):
                convs_indexed += 1
                continue

        # Collect <artifact>.metadata.json summaries
        artifacts: list[dict[str, str]] = []
        if brain_dir.exists():
            for mfile in sorted(brain_dir.glob("*.metadata.json")):
                try:
                    mdata = json.loads(mfile.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    continue
                art_name = mfile.name[: -len(".metadata.json")]
                art_path = str(brain_dir / art_name)
                art_summary = str(mdata.get("summary") or "").strip()
                if art_summary:
                    artifacts.append({"name": art_name, "path": art_path, "summary": art_summary})

        # Parse transcript.jsonl if present
        start_step_index = 0
        max_step_index = 0
        total_tokens = 0
        last_model = ""
        created_at: str | None = None
        fork_of_id: str | None = None

        parsed_steps: list[dict[str, Any]] = []
        needed_full_steps: set[int] = set()
        shared_prefix_hits: dict[str, int] = defaultdict(int)
        mentioned_grad_paths: list[str] = []

        if transcript_path.exists():
            try:
                with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
                    for line_no, raw_line in enumerate(fh, 1):
                        raw_line = raw_line.strip()
                        if not raw_line:
                            continue
                        try:
                            obj = json.loads(raw_line)
                        except Exception:
                            continue

                        sidx = int(obj.get("step_index", line_no - 1))
                        if line_no == 1:
                            start_step_index = sidx
                            created_at = _normalize_iso(obj.get("created_at"))
                        if sidx > max_step_index:
                            max_step_index = sidx

                        stype = str(obj.get("type") or "")
                        if obj.get("model"):
                            last_model = str(obj["model"])
                        if isinstance(obj.get("input_tokens"), int):
                            total_tokens += obj["input_tokens"]
                        if isinstance(obj.get("output_tokens"), int):
                            total_tokens += obj["output_tokens"]

                        if stype not in ("USER_INPUT", "PLANNER_RESPONSE"):
                            continue

                        content = str(obj.get("content") or "")
                        trunc = obj.get("truncated_fields") or []
                        needs_full = isinstance(trunc, list) and "content" in trunc
                        if needs_full:
                            needed_full_steps.add(sidx)

                        parsed_steps.append(
                            {
                                "step_index": sidx,
                                "line_number": line_no,
                                "type": stype,
                                "role": "user" if stype == "USER_INPUT" else "assistant",
                                "content": content,
                                "created_at": _normalize_iso(obj.get("created_at")),
                                "has_tool_calls": bool(obj.get("tool_calls")),
                                "needs_full": needs_full,
                                "hydrated": False,
                            }
                        )
            except OSError:
                pass

        # Single-pass hydration from transcript_full.jsonl for truncated USER_INPUT / PLANNER_RESPONSE!
        if needed_full_steps and transcript_full_path.exists():
            full_map: dict[int, str] = {}
            try:
                with transcript_full_path.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw_line in fh:
                        if '"step_index"' not in raw_line:
                            continue
                        try:
                            obj = json.loads(raw_line)
                        except Exception:
                            continue
                        sidx = obj.get("step_index")
                        if isinstance(sidx, int) and sidx in needed_full_steps:
                            full_map[sidx] = str(obj.get("content") or "")
                            if len(full_map) >= len(needed_full_steps):
                                break
            except OSError:
                pass

            for st in parsed_steps:
                if st["needs_full"] and st["step_index"] in full_map:
                    st["content"] = full_map[st["step_index"]]
                    st["hydrated"] = True

        # Check if an unassigned conversation actually references configured workspace paths (without hobby markers)
        if project_id is None and domain == "infra" and parsed_steps:
            sample_blob = " ".join(st["content"][:1500] for st in parsed_steps[:8])
            if not any(m in sample_blob.lower() for m in _hobby_path_markers()):
                mentioned_ws_paths = _extract_linked_paths(sample_blob, ws_roots=ws_roots)
                ws_only = [p for p in mentioned_ws_paths if _rel_under_workspaces(p, ws_roots) is not None]
                if ws_only:
                    project_id, domain = _classify_path_project_and_domain(
                        ws_only,
                        matcher,
                        proj_domains,
                        ws_roots=ws_roots,
                        matchers_by_ws=matchers_by_ws,
                    )

        # Refine project_id for specific sub-projects
        project_id = _refine_project_id_for_session(project_id, title, preview, cwd, _extract_topic_tags(title + " " + preview))

        # Deduplicate branched prefixes shared between forked conversations.
        # CRITICAL: Only hash substantive steps (len >= 40) so empty tool-call PLANNER_RESPONSE
        # steps never collide across unrelated conversations!
        for st in parsed_steps:
            clean_txt = _extract_user_text(st["content"]) if st["role"] == "user" else st["content"]
            st["clean_text"] = clean_txt
            norm_for_hash = _RE_WS.sub(" ", clean_txt).strip()
            sig = hashlib.sha256(
                f"{st['step_index']}|{st['role']}|{norm_for_hash[:2000]}".encode("utf-8", errors="replace")
            ).hexdigest()
            st["content_hash"] = sig
            if len(norm_for_hash) >= 40:
                prev_cid = seen_step_hashes.get(sig)
                if prev_cid is not None and prev_cid != conv_id:
                    st["is_dup_branch"] = True
                    shared_prefix_hits[prev_cid] += 1
                else:
                    st["is_dup_branch"] = False
                    seen_step_hashes[sig] = conv_id
            else:
                st["is_dup_branch"] = False

        if shared_prefix_hits:
            best_src, hit_cnt = max(shared_prefix_hits.items(), key=lambda x: x[1])
            if hit_cnt >= 8:
                fork_of_id = best_src

        if start_step_index > 0 and fork_of_id is None:
            pending_forks.append((conv_id, project_id, start_step_index))
        conv_end_steps.append((conv_id, project_id, max_step_index))

        deep_link_uri = f"conversation://{native_id}"
        conn.execute(
            """
            INSERT INTO conversations (
                id, native_id, agent, workspace_id, project_id, domain, title, preview,
                cwd, source_path, parent_conversation_id, fork_of_id, start_step_index,
                step_count, tokens_used, model, is_archived, is_pinned, artifacts_json,
                deep_link_uri, created_at, last_modified_at, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                project_id = excluded.project_id,
                domain = excluded.domain,
                title = excluded.title,
                preview = excluded.preview,
                cwd = excluded.cwd,
                source_path = excluded.source_path,
                parent_conversation_id = excluded.parent_conversation_id,
                fork_of_id = excluded.fork_of_id,
                start_step_index = excluded.start_step_index,
                step_count = excluded.step_count,
                tokens_used = excluded.tokens_used,
                model = excluded.model,
                artifacts_json = excluded.artifacts_json,
                deep_link_uri = excluded.deep_link_uri,
                created_at = COALESCE(excluded.created_at, conversations.created_at),
                last_modified_at = excluded.last_modified_at,
                indexed_at = excluded.indexed_at;
            """,
            (
                conv_id,
                native_id,
                agent,
                ANTIGRAVITY_WORKSPACE_ID,
                project_id,
                domain,
                title,
                preview[:600],
                cwd,
                str(transcript_path if transcript_path.exists() else brain_dir),
                parent_conv_id,
                fork_of_id,
                start_step_index,
                step_count,
                total_tokens,
                last_model,
                json.dumps(artifacts, ensure_ascii=False),
                deep_link_uri,
                created_at,
                last_modified_at,
                now_iso,
            ),
        )
        convs_indexed += 1
        updated_conv_ids.add(conv_id)

        if fork_of_id:
            cross_ref_queue.append((conv_id, fork_of_id, "fork_of", f"Branched from shared prefix ({max(shared_prefix_hits.values(), default=0)} matching steps)"))

        # Clear previous anchors & anchor-derived research_claims for this conversation before clean rebuild
        old_aids = [
            str(x["id"])
            for x in conn.execute("SELECT id FROM conversation_anchors WHERE conversation_id = ?;", (conv_id,)).fetchall()
        ]
        for aid in old_aids:
            delete_search_doc(conn, "anchor", aid)
            conn.execute("DELETE FROM research_claims WHERE source_kind = 'anchor' AND source_id = ?;", (aid,))
        conn.execute("DELETE FROM conversation_anchors WHERE conversation_id = ?;", (conv_id,))

        # Index conversation-level search doc (skip trivial 1-2 step ping conversations)
        if step_count >= 3 or len(title) >= 10:
            art_text = " ".join(f"{a['name']}: {a['summary']}" for a in artifacts)
            conv_body = f"{title}\n{preview}\n{art_text}"
            upsert_search_doc(
                conn,
                entity_kind="conversation",
                entity_id=conv_id,
                workspace_id=ANTIGRAVITY_WORKSPACE_ID,
                project_id=project_id or "",
                domain=domain,
                modality="session",
                title=title,
                subtitle=f"{agent} · {step_count} steps",
                abstract=preview[:240] or title,
                body=conv_body[:MAX_FTS_BODY_CHARS],
                jieba_tokens=tokenize_for_fts(conv_body),
                rel_path=cwd,
                abs_path=str(transcript_path),
                verify_weight=0.88 if domain in ("research", "general") else 0.35,
                is_canonical=0 if fork_of_id and shared_prefix_hits else 1,
                is_excluded=0,
                updated_at=last_modified_at,
                content_hash=make_stable_id(conv_id, str(step_count), last_modified_at),
            )

        # Extract cross-agent refs & file refs from ALL steps (even in non-anchor turns!)
        linked_file_ids_seen: set[str] = set()
        for st in parsed_steps:
            raw_txt = st["content"]
            if not raw_txt:
                continue
            for m in _RE_CODEX_URI.finditer(raw_txt):
                cross_ref_queue.append((conv_id, f"codex:{m.group(1).lower()}", "cross_agent_ref", f"step {st['step_index']} literal codex:// URI"))
            for m in _RE_CONV_URI.finditer(raw_txt):
                cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", f"step {st['step_index']} literal conversation:// URI"))
            for m in _RE_AGY_ZH.finditer(raw_txt):
                cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", f"step {st['step_index']} agy会话 ref"))
            # Bare UUIDs in first 10 steps or user inputs
            if st["role"] == "user" or st["line_number"] <= 15:
                for m in _RE_UUID.finditer(raw_txt[:4000]):
                    uid = m.group(0).lower()
                    if uid != native_id.lower() and uid in all_conv_registry:
                        cross_ref_queue.append((conv_id, all_conv_registry[uid], "cross_agent_ref", f"step {st['step_index']} UUID reference"))
            # Local workspace file edges
            if domain in ("research", "general", "coursework"):
                for lp in _extract_linked_paths(raw_txt[:6000], ws_roots=ws_roots):
                    ws_hit = _rel_under_workspaces(lp, ws_roots)
                    if ws_hit and ws_hit[1]:
                        ws_id_hit, rel_hit, _ = ws_hit
                        fid = file_rel_to_id.get((ws_id_hit, rel_hit.lower()))
                        if fid and fid not in linked_file_ids_seen:
                            linked_file_ids_seen.add(fid)
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO knowledge_edges (
                                    source_kind, source_id, target_kind, target_id,
                                    edge_type, label, weight, evidence_anchor, valid_at, created_at
                                ) VALUES ('conversation', ?, 'file', ?, 'discusses', ?, 0.85, ?, ?, ?);
                                """,
                                (conv_id, fid, Path(rel_hit).name, f"step {st['step_index']}", st["created_at"], now_iso),
                            )

        # Ingest artifact metadata summaries as high-signal anchors for research/general/coursework conversations
        if domain in ("research", "general", "coursework"):
            for idx_a, art in enumerate(artifacts):
                aid = make_stable_id(conv_id, "artifact", art["name"])
                tags = _extract_topic_tags(f"{art['name']} {art['summary']}")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO conversation_anchors (
                        id, conversation_id, project_id, agent, domain, anchor_kind,
                        step_index, line_number, turn_id, rollout_ordinal, role, title,
                        summary, excerpt, topic_tags_json, linked_paths_json, content_hash,
                        is_duplicate_branch, hydrated_from_full, signal_score, created_at,
                        source_coord_kind, display_index, is_user_correction
                    ) VALUES (?, ?, ?, ?, ?, 'artifact_summary', NULL, NULL, NULL, ?, 'assistant', ?, ?, ?, ?, ?, ?, 0, 0, 0.90, ?, 'artifact', ?, 0);
                    """,
                    (
                        aid, conv_id, project_id, agent, domain, idx_a,
                        f"Artifact: {art['name']}",
                        art["summary"][:360],
                        art["summary"][:2000],
                        json.dumps(tags, ensure_ascii=False),
                        json.dumps([art["path"]], ensure_ascii=False),
                        make_stable_id(conv_id, art["name"], art["summary"][:200]),
                        last_modified_at,
                        idx_a + 1,
                    ),
                )
                anchors_upserted += 1
                upsert_search_doc(
                    conn,
                    entity_kind="anchor",
                    entity_id=aid,
                    workspace_id=ANTIGRAVITY_WORKSPACE_ID,
                    project_id=project_id or "",
                    domain=domain,
                    modality="session",
                    title=f"{title} — Artifact: {art['name']}",
                    subtitle=f"{agent} artifact",
                    abstract=art["summary"][:280],
                    body=f"{art['name']}\n{art['summary']}"[:MAX_FTS_BODY_CHARS],
                    jieba_tokens=tokenize_for_fts(f"{title} {art['name']} {art['summary']} {' '.join(tags)}"),
                    rel_path=art["path"],
                    abs_path=art["path"],
                    verify_weight=0.92,
                    is_canonical=1,
                    is_excluded=0,
                    updated_at=last_modified_at,
                    content_hash=make_stable_id(aid, art["summary"][:200]),
                )

        # Extract high-signal reasoning pivots & conclusions PLUS dedicated User Decision/Correction channel
        candidates: list[dict[str, Any]] = []
        user_correction_candidates: list[dict[str, Any]] = []
        last_user_snippet = ""
        last_user_step = -999
        visible_idx = 0

        for st in parsed_steps:
            txt = st["clean_text"]
            if txt:
                visible_idx += 1
            cur_display_idx = visible_idx

            if st["role"] == "user":
                last_user_snippet = _clean_title_from_text(txt, 140)
                last_user_step = st["step_index"]

                # Dedicated User Decision & Correction Anchor Channel (independent of assistant Top-K!)
                is_u_corr, u_kind, claim_kind = _detect_user_decision_correction(txt)
                if is_u_corr and domain in ("research", "general", "coursework"):
                    u_tags = _extract_topic_tags(txt)
                    u_score = min(1.0, 0.78 + 0.06 * len(u_tags))
                    user_correction_candidates.append(
                        {
                            "step_index": st["step_index"],
                            "line_number": st["line_number"],
                            "display_index": cur_display_idx,
                            "source_coord_kind": "step_index",
                            "role": "user",
                            "anchor_kind": u_kind,
                            "is_user_correction": 1,
                            "claim_kind": claim_kind,
                            "title": _clean_title_from_text(txt, 110),
                            "summary": _RE_WS.sub(" ", txt[:360]).strip(),
                            "excerpt": txt[:2400],
                            "full_for_fts": txt[:6000],
                            "tags": u_tags,
                            "linked_paths": _extract_linked_paths(st["content"], ws_roots=ws_roots),
                            "content_hash": st["content_hash"],
                            "is_dup_branch": 1 if st["is_dup_branch"] else 0,
                            "hydrated": 1 if st["hydrated"] else 0,
                            "signal_score": round(u_score, 4),
                            "created_at": st["created_at"],
                        }
                    )

            score, kind, tags = _score_and_classify_turn(
                st["role"],
                txt,
                has_tool_calls=st["has_tool_calls"],
                hydrated_from_full=st["hydrated"],
            )
            min_thresh = 0.45 if domain in ("research", "general", "coursework") else 0.80
            if score < min_thresh:
                continue

            # Enrich assistant answer with preceding user question context when close
            ctx_prefix = ""
            if st["role"] == "assistant" and (st["step_index"] - last_user_step) <= 120 and last_user_snippet:
                ctx_prefix = f"Q: {last_user_snippet} -> "

            anchor_title = _clean_title_from_text(txt, 110)
            summary = _RE_WS.sub(" ", (ctx_prefix + txt[:340])).strip()[:360]
            # Keep generous excerpt (up to 3200 chars, including head + middle for long hydrated synthesis!)
            if len(txt) > 3200:
                mid_start = max(1400, len(txt) // 2 - 600)
                excerpt = txt[:1600] + "\n...\n" + txt[mid_start : mid_start + 1500]
            else:
                excerpt = txt

            candidates.append(
                {
                    "step_index": st["step_index"],
                    "line_number": st["line_number"],
                    "display_index": cur_display_idx,
                    "source_coord_kind": "step_index",
                    "role": st["role"],
                    "anchor_kind": kind,
                    "is_user_correction": 0,
                    "claim_kind": "",
                    "title": anchor_title,
                    "summary": summary,
                    "excerpt": excerpt,
                    "full_for_fts": (ctx_prefix + "\n" + txt[:8000]),
                    "tags": tags,
                    "linked_paths": _extract_linked_paths(st["content"], ws_roots=ws_roots),
                    "content_hash": st["content_hash"],
                    "is_dup_branch": 1 if st["is_dup_branch"] else 0,
                    "hydrated": 1 if st["hydrated"] else 0,
                    "signal_score": round(score, 4),
                    "created_at": st["created_at"],
                }
            )

        # Keep top high-signal assistant/pivot anchors (up to 35) PLUS dedicated quota of up to 10 user corrections!
        candidates.sort(key=lambda c: (c["hydrated"], c["signal_score"], len(c["tags"])), reverse=True)
        selected = [c for c in candidates if c["hydrated"] == 1 or c["signal_score"] >= 0.72][:35]
        if len(selected) < 20:
            sel_keys = {(c["step_index"], c["role"]) for c in selected}
            for c in candidates:
                if (c["step_index"], c["role"]) not in sel_keys:
                    selected.append(c)
                    sel_keys.add((c["step_index"], c["role"]))
                    if len(selected) >= 20:
                        break

        # Merge up to 10 independent user correction/decision turns (preferring non-dup, latest / highest signal)
        user_correction_candidates.sort(
            key=lambda c: (1 - c["is_dup_branch"], c["signal_score"], c["step_index"]), reverse=True
        )
        sel_by_key = {(c["step_index"], c["role"]): idx for idx, c in enumerate(selected)}
        for uc in user_correction_candidates[:10]:
            k = (uc["step_index"], uc["role"])
            if k in sel_by_key:
                selected[sel_by_key[k]]["is_user_correction"] = 1
                selected[sel_by_key[k]]["claim_kind"] = uc["claim_kind"]
            else:
                selected.append(uc)
                sel_by_key[k] = len(selected) - 1

        selected.sort(key=lambda c: c["step_index"])

        for c in selected:
            aid = make_stable_id(conv_id, "step", str(c["step_index"]), c["role"])
            conn.execute(
                """
                INSERT OR REPLACE INTO conversation_anchors (
                    id, conversation_id, project_id, agent, domain, anchor_kind,
                    step_index, line_number, turn_id, rollout_ordinal, role, title,
                    summary, excerpt, topic_tags_json, linked_paths_json, content_hash,
                    is_duplicate_branch, hydrated_from_full, signal_score, created_at,
                    source_coord_kind, display_index, is_user_correction
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    aid, conv_id, project_id, agent, domain, c["anchor_kind"],
                    c["step_index"], c["line_number"], c["role"], c["title"],
                    c["summary"], c["excerpt"],
                    json.dumps(c["tags"], ensure_ascii=False),
                    json.dumps(c["linked_paths"], ensure_ascii=False),
                    c["content_hash"], c["is_dup_branch"], c["hydrated"],
                    c["signal_score"], c["created_at"],
                    c["source_coord_kind"], c["display_index"], c["is_user_correction"],
                ),
            )
            anchors_upserted += 1

            # Record structured research_claims for user correction/decision turns (non-duplicate branch)
            if c["is_user_correction"] == 1 and c["is_dup_branch"] == 0 and domain in ("research", "general"):
                _upsert_research_claim(
                    conn,
                    project_id=project_id,
                    claim_text=c["summary"],
                    claim_kind=c["claim_kind"] or "correction",
                    source_id=aid,
                    source_coord=f"step_index:{c['step_index']}",
                    occurred_at=c["created_at"],
                    now_iso=now_iso,
                )

            # Index non-duplicate-branch anchors into unified Dual-FTS5
            if c["is_dup_branch"] == 0:
                fts_body = c["full_for_fts"][:MAX_FTS_BODY_CHARS]
                upsert_search_doc(
                    conn,
                    entity_kind="anchor",
                    entity_id=aid,
                    workspace_id=ANTIGRAVITY_WORKSPACE_ID,
                    project_id=project_id or "",
                    domain=domain,
                    modality="session",
                    title=f"{title} [step {c['step_index']}] — {c['title']}",
                    subtitle=f"{agent} · {c['anchor_kind']} · step {c['step_index']} (line {c['line_number']})",
                    abstract=c["summary"],
                    body=fts_body,
                    jieba_tokens=tokenize_for_fts(f"{title} {c['title']} {c['summary']} {' '.join(c['tags'])} {fts_body[:5000]}"),
                    rel_path=cwd,
                    abs_path=str(transcript_full_path if c["hydrated"] and transcript_full_path.exists() else transcript_path),
                    verify_weight=min(1.0, 0.72 + 0.25 * c["signal_score"]),
                    is_canonical=1,
                    is_excluded=0,
                    updated_at=c["created_at"],
                    content_hash=c["content_hash"],
                )
        conn.commit()

    # Resolve fork_of links where start_step_index > 0 by matching parent end step_index + 1
    for child_cid, child_pid, start_idx in pending_forks:
        best_parent: str | None = None
        best_delta = 10
        for cand_cid, cand_pid, cand_end in conv_end_steps:
            if cand_cid == child_cid or cand_pid != child_pid:
                continue
            delta = abs((cand_end + 1) - start_idx)
            if delta < best_delta:
                best_delta = delta
                best_parent = cand_cid
        if best_parent:
            conn.execute("UPDATE conversations SET fork_of_id = ? WHERE id = ?;", (best_parent, child_cid))
            cross_ref_queue.append((child_cid, best_parent, "fork_of", f"Fork continuation at step_index={start_idx}"))

    return convs_indexed, anchors_upserted, updated_conv_ids


# ---------------------------------------------------------------------------
# Codex Transcript Indexing (state_5 + thread_history_1 + session_index + JSONL fallback)
# ---------------------------------------------------------------------------

def _parse_codex_rollout_jsonl(rollout_path: Path) -> list[dict[str, Any]]:
    """Fallback parser for Codex sessions/**/*.jsonl when absent from thread_history_1.sqlite.

    CRITICAL COORDINATE CONTRACT:
    - Uses `source_coord_kind='jsonl_line'` with exact 1-based file `line_number`.
    - Sets `ordinal=None` (NEVER stores a fake 0-based visible message index as `rollout_ordinal` or `step_index`!).
    - Stores 1-based `display_index` separately for UI ordering.
    """
    items: list[dict[str, Any]] = []
    if not rollout_path.exists():
        return items
    try:
        display_idx = 0
        current_turn: str | None = None
        with rollout_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line_no, raw_line in enumerate(fh, 1):
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    obj = json.loads(raw_line)
                except Exception:
                    continue
                rec_type = obj.get("type")
                payload = obj.get("payload") or {}
                ts = _normalize_iso(obj.get("timestamp"))
                if rec_type == "turn_context" and isinstance(payload, dict):
                    current_turn = str(payload.get("turn_id") or current_turn or "")
                elif rec_type == "event_msg" and isinstance(payload, dict):
                    ev_type = payload.get("type")
                    if ev_type == "user_message":
                        txt = _sanitize_codex_text(str(payload.get("message") or ""))
                        if txt:
                            display_idx += 1
                            items.append(
                                {
                                    "role": "user",
                                    "text": txt,
                                    "phase": "",
                                    "turn_id": current_turn,
                                    "ordinal": None,
                                    "line_number": line_no,
                                    "source_coord_kind": "jsonl_line",
                                    "display_index": display_idx,
                                    "created_at": ts,
                                }
                            )
                    elif ev_type == "agent_message":
                        txt = _sanitize_codex_text(str(payload.get("message") or ""))
                        if txt:
                            display_idx += 1
                            items.append(
                                {
                                    "role": "assistant",
                                    "text": txt,
                                    "phase": str(payload.get("phase") or "final_answer"),
                                    "turn_id": current_turn,
                                    "ordinal": None,
                                    "line_number": line_no,
                                    "source_coord_kind": "jsonl_line",
                                    "display_index": display_idx,
                                    "created_at": ts,
                                }
                            )
    except OSError:
        pass
    return items


def _index_codex(
    conn: sqlite3.Connection,
    matcher: ProjectPathMatcher,
    proj_domains: dict[str, str],
    file_rel_to_id: dict[tuple[str, str], str],
    all_conv_registry: dict[str, str],
    cross_ref_queue: list[tuple[str, str, str, str]],
    *,
    ws_roots: list[tuple[str, str, str]] | None = None,
    matchers_by_ws: dict[str, ProjectPathMatcher] | None = None,
) -> tuple[int, int, set[str]]:
    """Index Codex threads from state_5.sqlite + thread_history_1.sqlite + session_index.jsonl."""
    state_db = _open_ro_sqlite(CODEX_HOME / "state_5.sqlite")
    if state_db is None:
        return 0, 0, set()

    history_db = _open_ro_sqlite(CODEX_HOME / "thread_history_1.sqlite")
    custom_titles = _load_codex_session_titles()

    try:
        # Map codex project_id -> (name, [root_paths])
        codex_proj_names: dict[str, str] = {}
        codex_proj_roots: dict[str, list[str]] = defaultdict(list)
        try:
            for r in state_db.execute("SELECT id, name FROM projects;").fetchall():
                codex_proj_names[str(r["id"])] = str(r["name"] or "")
            for r in state_db.execute("SELECT project_id, path FROM project_roots ORDER BY position ASC;").fetchall():
                codex_proj_roots[str(r["project_id"])].append(strip_win_extended_prefix(str(r["path"] or "")))
        except sqlite3.Error:
            pass

        spawn_parents: dict[str, str] = {}
        try:
            for r in state_db.execute("SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges;").fetchall():
                spawn_parents[str(r["child_thread_id"])] = str(r["parent_thread_id"])
        except sqlite3.Error:
            pass

        thread_rows = state_db.execute(
            """
            SELECT id, rollout_path, created_at, updated_at, cwd, title, tokens_used,
                   archived, first_user_message, model, preview, name, is_pinned,
                   project_id, attached_thread_parent_id
            FROM threads
            ORDER BY updated_at DESC;
            """
        ).fetchall()
    finally:
        state_db.close()

    for r in thread_rows:
        tid = str(r["id"])
        all_conv_registry[tid.lower()] = f"codex:{tid}"

    now_iso = utc_now_iso()
    convs_indexed = 0
    anchors_upserted = 0
    updated_conv_ids: set[str] = set()

    existing_codex: dict[str, tuple[str, int, int, int, str, str | None, str]] = {}
    for er in conn.execute(
        """
        SELECT id, last_modified_at, tokens_used, is_archived, is_pinned, title, project_id, domain
        FROM conversations
        WHERE agent = 'codex';
        """
    ).fetchall():
        existing_codex[str(er["id"])] = (
            str(er["last_modified_at"] or ""),
            int(er["tokens_used"] or 0),
            int(er["is_archived"] or 0),
            int(er["is_pinned"] or 0),
            str(er["title"] or ""),
            er["project_id"],
            str(er["domain"] or ""),
        )

    try:
        for r in thread_rows:
            native_id = str(r["id"])
            conv_id = f"codex:{native_id}"
            cwd = strip_win_extended_prefix(str(r["cwd"] or ""))
            rollout_path = strip_win_extended_prefix(str(r["rollout_path"] or ""))
            codex_pid = str(r["project_id"] or "")
            codex_pname = codex_proj_names.get(codex_pid, "")

            candidate_paths = [cwd] if cwd else []
            candidate_paths.extend(codex_proj_roots.get(codex_pid, []))

            project_id, domain = _classify_path_project_and_domain(
                candidate_paths,
                matcher,
                proj_domains,
                codex_pname,
                ws_roots=ws_roots,
                matchers_by_ws=matchers_by_ws,
            )

            # Custom title precedence from session_index.jsonl -> threads.name -> threads.title -> first_user_message
            first_msg = _sanitize_codex_text(str(r["first_user_message"] or ""))
            preview = _sanitize_codex_text(str(r["preview"] or "")) or first_msg[:300]
            title = (
                _sanitize_codex_text(str(custom_titles.get(native_id) or ""))
                or _sanitize_codex_text(str(r["name"] or ""))
                or _sanitize_codex_text(str(r["title"] or ""))
                or _clean_title_from_text(first_msg, 95)
                or f"Codex {native_id[:8]}"
            )

            project_id = _refine_project_id_for_session(
                project_id, title, preview, cwd, _extract_topic_tags(title + " " + first_msg[:400])
            )

            created_at = _normalize_iso(r["created_at"])
            last_modified_at = _normalize_iso(r["updated_at"])
            tokens_used = int(r["tokens_used"] or 0)
            is_archived = int(r["archived"] or 0)
            is_pinned = int(r["is_pinned"] or 0)
            model = str(r["model"] or "")
            raw_parent = str(r["attached_thread_parent_id"] or "") or spawn_parents.get(native_id, "")
            parent_conv_id = f"codex:{raw_parent}" if raw_parent else None
            deep_link_uri = f"codex://threads/{native_id}"

            prev_cx = existing_codex.get(conv_id)
            if prev_cx is not None and prev_cx == (
                last_modified_at,
                tokens_used,
                is_archived,
                is_pinned,
                title,
                project_id,
                domain,
            ):
                convs_indexed += 1
                continue

            # Load structured turns/items from thread_history_1.sqlite for research/coursework threads
            # (plus item count for all threads)
            items: list[dict[str, Any]] = []
            step_count = 0

            if history_db is not None:
                try:
                    cnt_row = history_db.execute(
                        "SELECT COUNT(*) AS c FROM thread_items WHERE thread_id = ?;",
                        (native_id,),
                    ).fetchone()
                    step_count = int(cnt_row["c"]) if cnt_row else 0
                except sqlite3.Error:
                    step_count = 0

                if step_count > 0 and domain in ("research", "general", "coursework"):
                    try:
                        item_rows = history_db.execute(
                            """
                            SELECT turn_id, rollout_ordinal, created_at_ms, item_type, item_json
                            FROM thread_items
                            WHERE thread_id = ? AND item_type IN ('userMessage', 'agentMessage')
                            ORDER BY rollout_ordinal ASC;
                            """,
                            (native_id,),
                        ).fetchall()
                        disp_i = 0
                        for ir in item_rows:
                            itype = str(ir["item_type"])
                            try:
                                payload = json.loads(str(ir["item_json"] or "{}"))
                            except Exception:
                                continue
                            if itype == "userMessage":
                                parts: list[str] = []
                                for chunk in payload.get("content") or []:
                                    if isinstance(chunk, dict) and chunk.get("type") == "text" and chunk.get("text"):
                                        parts.append(str(chunk["text"]))
                                txt = _sanitize_codex_text("\n".join(parts))
                                if txt:
                                    disp_i += 1
                                    items.append(
                                        {
                                            "role": "user",
                                            "text": txt,
                                            "phase": "",
                                            "turn_id": str(ir["turn_id"] or ""),
                                            "ordinal": int(ir["rollout_ordinal"]),
                                            "line_number": None,
                                            "source_coord_kind": "rollout_ordinal",
                                            "display_index": disp_i,
                                            "created_at": _normalize_iso(ir["created_at_ms"]),
                                        }
                                    )
                            elif itype == "agentMessage":
                                txt = _sanitize_codex_text(str(payload.get("text") or ""))
                                phase = str(payload.get("phase") or "")
                                if txt:
                                    disp_i += 1
                                    items.append(
                                        {
                                            "role": "assistant",
                                            "text": txt,
                                            "phase": phase,
                                            "turn_id": str(ir["turn_id"] or ""),
                                            "ordinal": int(ir["rollout_ordinal"]),
                                            "line_number": None,
                                            "source_coord_kind": "rollout_ordinal",
                                            "display_index": disp_i,
                                            "created_at": _normalize_iso(ir["created_at_ms"]),
                                        }
                                    )
                    except sqlite3.Error:
                        pass

            # Fallback to sessions/**/*.jsonl when absent from thread_history_1.sqlite
            if not items and domain in ("research", "general", "coursework") and rollout_path:
                rp = Path(rollout_path)
                if rp.exists() and rp.is_file():
                    items = _parse_codex_rollout_jsonl(rp)
                    if items and step_count == 0:
                        step_count = len(items)

            conn.execute(
                """
                INSERT INTO conversations (
                    id, native_id, agent, workspace_id, project_id, domain, title, preview,
                    cwd, source_path, parent_conversation_id, fork_of_id, start_step_index,
                    step_count, tokens_used, model, is_archived, is_pinned, artifacts_json,
                    deep_link_uri, created_at, last_modified_at, indexed_at
                ) VALUES (?, ?, 'codex', ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    project_id = excluded.project_id,
                    domain = excluded.domain,
                    title = excluded.title,
                    preview = excluded.preview,
                    cwd = excluded.cwd,
                    source_path = excluded.source_path,
                    parent_conversation_id = excluded.parent_conversation_id,
                    step_count = excluded.step_count,
                    tokens_used = excluded.tokens_used,
                    model = excluded.model,
                    is_archived = excluded.is_archived,
                    is_pinned = excluded.is_pinned,
                    deep_link_uri = excluded.deep_link_uri,
                    created_at = excluded.created_at,
                    last_modified_at = excluded.last_modified_at,
                    indexed_at = excluded.indexed_at;
                """,
                (
                    conv_id,
                    native_id,
                    CODEX_WORKSPACE_ID,
                    project_id,
                    domain,
                    title,
                    preview[:600],
                    cwd,
                    rollout_path or str(CODEX_HOME / "thread_history_1.sqlite"),
                    parent_conv_id,
                    step_count,
                    tokens_used,
                    model,
                    is_archived,
                    is_pinned,
                    deep_link_uri,
                    created_at,
                    last_modified_at,
                    now_iso,
                ),
            )
            convs_indexed += 1
            updated_conv_ids.add(conv_id)

            # Clear old anchors & anchor-derived research_claims for clean refresh
            old_aids = [
                str(x["id"])
                for x in conn.execute("SELECT id FROM conversation_anchors WHERE conversation_id = ?;", (conv_id,)).fetchall()
            ]
            for aid in old_aids:
                delete_search_doc(conn, "anchor", aid)
                conn.execute("DELETE FROM research_claims WHERE source_kind = 'anchor' AND source_id = ?;", (aid,))
            conn.execute("DELETE FROM conversation_anchors WHERE conversation_id = ?;", (conv_id,))

            # Cross-agent references from first_user_message (even if archived/no items)
            if first_msg:
                for m in _RE_AGY_ZH.finditer(first_msg):
                    cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", "first_user_message agy会话 ref"))
                for m in _RE_CONV_URI.finditer(first_msg):
                    cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", "first_user_message conversation:// URI"))
                for m in _RE_CODEX_URI.finditer(first_msg):
                    cross_ref_queue.append((conv_id, f"codex:{m.group(1).lower()}", "cross_agent_ref", "first_user_message codex:// URI"))

            # Conversation-level search doc
            if domain in ("research", "general", "coursework") or (tokens_used > 0 and len(title) >= 8):
                conv_body = f"{title}\n{preview}\n{first_msg[:1200]}"
                upsert_search_doc(
                    conn,
                    entity_kind="conversation",
                    entity_id=conv_id,
                    workspace_id=CODEX_WORKSPACE_ID,
                    project_id=project_id or "",
                    domain=domain,
                    modality="session",
                    title=title,
                    subtitle=f"codex · {tokens_used:,} tok · {step_count} items",
                    abstract=preview[:240] or title,
                    body=conv_body[:MAX_FTS_BODY_CHARS],
                    jieba_tokens=tokenize_for_fts(conv_body),
                    rel_path=cwd,
                    abs_path=rollout_path,
                    verify_weight=0.88 if domain in ("research", "general") else 0.30,
                    is_canonical=0 if is_archived else 1,
                    is_excluded=0,
                    updated_at=last_modified_at,
                    content_hash=make_stable_id(conv_id, str(step_count), last_modified_at),
                )

            if not items:
                continue

            # Extract cross-agent refs, file refs, high-signal Codex anchors & dedicated User Correction channel
            linked_file_ids_seen: set[str] = set()
            candidates: list[dict[str, Any]] = []
            user_correction_candidates: list[dict[str, Any]] = []
            turn_user_question: dict[str, str] = {}

            for it in items:
                txt = it["text"]
                turn_id = it["turn_id"] or ""
                coord_kind = str(it.get("source_coord_kind") or ("jsonl_line" if it["ordinal"] is None else "rollout_ordinal"))
                coord_val = it["line_number"] if coord_kind == "jsonl_line" else it["ordinal"]
                coord_label = f"line {coord_val}" if coord_kind == "jsonl_line" else f"ord {coord_val}"

                if it["role"] == "user":
                    if turn_id:
                        turn_user_question[turn_id] = _clean_title_from_text(txt, 140)
                    is_u_corr, u_kind, claim_kind = _detect_user_decision_correction(txt)
                    if is_u_corr and domain in ("research", "general", "coursework"):
                        u_tags = _extract_topic_tags(txt)
                        u_score = min(1.0, 0.78 + 0.06 * len(u_tags))
                        sig = hashlib.sha256(f"{conv_id}|{coord_kind}:{coord_val}|{txt[:1000]}".encode("utf-8", errors="replace")).hexdigest()
                        user_correction_candidates.append(
                            {
                                "ordinal": it["ordinal"],
                                "turn_id": turn_id or None,
                                "line_number": it["line_number"],
                                "source_coord_kind": coord_kind,
                                "display_index": it.get("display_index"),
                                "role": "user",
                                "phase": "",
                                "anchor_kind": u_kind,
                                "is_user_correction": 1,
                                "claim_kind": claim_kind,
                                "title": _clean_title_from_text(txt, 110),
                                "summary": _RE_WS.sub(" ", txt[:360]).strip(),
                                "excerpt": txt[:2400],
                                "full_for_fts": txt[:6000],
                                "tags": u_tags,
                                "linked_paths": _extract_linked_paths(txt, ws_roots=ws_roots),
                                "content_hash": sig,
                                "signal_score": round(u_score, 4),
                                "created_at": it["created_at"],
                            }
                        )

                for m in _RE_AGY_ZH.finditer(txt):
                    cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", f"{coord_label} agy会话 ref"))
                for m in _RE_CONV_URI.finditer(txt):
                    cross_ref_queue.append((conv_id, f"antigravity:{m.group(1).lower()}", "cross_agent_ref", f"{coord_label} conversation:// URI"))
                for m in _RE_CODEX_URI.finditer(txt):
                    cross_ref_queue.append((conv_id, f"codex:{m.group(1).lower()}", "cross_agent_ref", f"{coord_label} codex:// URI"))

                for lp in _extract_linked_paths(txt[:5000], ws_roots=ws_roots):
                    ws_hit = _rel_under_workspaces(lp, ws_roots)
                    if ws_hit and ws_hit[1]:
                        ws_id_hit, rel_hit, _ = ws_hit
                        fid = file_rel_to_id.get((ws_id_hit, rel_hit.lower()))
                        if fid and fid not in linked_file_ids_seen:
                            linked_file_ids_seen.add(fid)
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO knowledge_edges (
                                    source_kind, source_id, target_kind, target_id,
                                    edge_type, label, weight, evidence_anchor, valid_at, created_at
                                ) VALUES ('conversation', ?, 'file', ?, 'discusses', ?, 0.85, ?, ?, ?);
                                """,
                                (conv_id, fid, Path(rel_hit).name, coord_label, it["created_at"], now_iso),
                            )

                score, kind, tags = _score_and_classify_turn(
                    it["role"],
                    txt,
                    phase=it["phase"],
                    has_tool_calls=(it["role"] == "assistant" and it["phase"] == "commentary"),
                    hydrated_from_full=False,
                )
                if score < 0.48:
                    continue

                q_ctx = ""
                if it["role"] == "assistant" and turn_id in turn_user_question:
                    q_ctx = f"Q: {turn_user_question[turn_id]} -> "

                anchor_title = _clean_title_from_text(txt, 110)
                summary = _RE_WS.sub(" ", (q_ctx + txt[:340])).strip()[:360]
                if len(txt) > 3200:
                    mid = max(1400, len(txt) // 2 - 600)
                    excerpt = txt[:1600] + "\n...\n" + txt[mid : mid + 1500]
                else:
                    excerpt = txt

                sig = hashlib.sha256(f"{conv_id}|{coord_kind}:{coord_val}|{txt[:1000]}".encode("utf-8", errors="replace")).hexdigest()
                candidates.append(
                    {
                        "ordinal": it["ordinal"],
                        "turn_id": turn_id or None,
                        "line_number": it["line_number"],
                        "source_coord_kind": coord_kind,
                        "display_index": it.get("display_index"),
                        "role": it["role"],
                        "phase": it["phase"],
                        "anchor_kind": kind,
                        "is_user_correction": 0,
                        "claim_kind": "",
                        "title": anchor_title,
                        "summary": summary,
                        "excerpt": excerpt,
                        "full_for_fts": (q_ctx + "\n" + txt[:8000]),
                        "tags": tags,
                        "linked_paths": _extract_linked_paths(txt, ws_roots=ws_roots),
                        "content_hash": sig,
                        "signal_score": round(score, 4),
                        "created_at": it["created_at"],
                    }
                )

            # Prioritize final_answer & high-signal turns (cap 30) PLUS independent quota of up to 10 user corrections!
            candidates.sort(
                key=lambda c: (1 if c["phase"] == "final_answer" else 0, c["signal_score"], len(c["tags"])),
                reverse=True,
            )
            selected = candidates[:30]

            def _cand_key(c: dict[str, Any]) -> tuple[str, Any, str]:
                cv = c["line_number"] if c["source_coord_kind"] == "jsonl_line" else c["ordinal"]
                return (c["source_coord_kind"], cv, c["role"])

            user_correction_candidates.sort(
                key=lambda c: (c["signal_score"], c.get("display_index") or 0), reverse=True
            )
            sel_by_key = {_cand_key(c): idx for idx, c in enumerate(selected)}
            for uc in user_correction_candidates[:10]:
                k = _cand_key(uc)
                if k in sel_by_key:
                    selected[sel_by_key[k]]["is_user_correction"] = 1
                    selected[sel_by_key[k]]["claim_kind"] = uc["claim_kind"]
                else:
                    selected.append(uc)
                    sel_by_key[k] = len(selected) - 1

            selected.sort(
                key=lambda c: (
                    c["line_number"]
                    if c["source_coord_kind"] == "jsonl_line" and c["line_number"] is not None
                    else (c["ordinal"] if c["ordinal"] is not None else (c.get("display_index") or 0))
                )
            )

            for c in selected:
                coord_kind = c["source_coord_kind"]
                coord_val = c["line_number"] if coord_kind == "jsonl_line" else c["ordinal"]
                coord_tag = f"line {coord_val}" if coord_kind == "jsonl_line" else f"ord {coord_val}"
                aid = make_stable_id(conv_id, coord_kind, str(coord_val), c["role"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO conversation_anchors (
                        id, conversation_id, project_id, agent, domain, anchor_kind,
                        step_index, line_number, turn_id, rollout_ordinal, role, title,
                        summary, excerpt, topic_tags_json, linked_paths_json, content_hash,
                        is_duplicate_branch, hydrated_from_full, signal_score, created_at,
                        source_coord_kind, display_index, is_user_correction
                    ) VALUES (?, ?, ?, 'codex', ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?);
                    """,
                    (
                        aid, conv_id, project_id, domain, c["anchor_kind"],
                        c["line_number"], c["turn_id"], c["ordinal"], c["role"], c["title"],
                        c["summary"], c["excerpt"],
                        json.dumps(c["tags"], ensure_ascii=False),
                        json.dumps(c["linked_paths"], ensure_ascii=False),
                        c["content_hash"], c["signal_score"], c["created_at"],
                        coord_kind, c.get("display_index"), c["is_user_correction"],
                    ),
                )
                anchors_upserted += 1

                if c["is_user_correction"] == 1 and domain in ("research", "general"):
                    _upsert_research_claim(
                        conn,
                        project_id=project_id,
                        claim_text=c["summary"],
                        claim_kind=c["claim_kind"] or "correction",
                        source_id=aid,
                        source_coord=f"{coord_kind}:{coord_val}",
                        occurred_at=c["created_at"],
                        now_iso=now_iso,
                    )

                fts_body = c["full_for_fts"][:MAX_FTS_BODY_CHARS]
                upsert_search_doc(
                    conn,
                    entity_kind="anchor",
                    entity_id=aid,
                    workspace_id=CODEX_WORKSPACE_ID,
                    project_id=project_id or "",
                    domain=domain,
                    modality="session",
                    title=f"{title} [{coord_tag}] — {c['title']}",
                    subtitle=f"codex · {c['anchor_kind']} · {coord_tag}",
                    abstract=c["summary"],
                    body=fts_body,
                    jieba_tokens=tokenize_for_fts(f"{title} {c['title']} {c['summary']} {' '.join(c['tags'])} {fts_body[:5000]}"),
                    rel_path=cwd,
                    abs_path=rollout_path,
                    verify_weight=min(1.0, 0.72 + 0.25 * c["signal_score"]),
                    is_canonical=0 if is_archived else 1,
                    is_excluded=0,
                    updated_at=c["created_at"],
                    content_hash=c["content_hash"],
                )
            conn.commit()
    finally:
        if history_db is not None:
            history_db.close()

    return convs_indexed, anchors_upserted, updated_conv_ids


# ---------------------------------------------------------------------------
# Retired Legacy Zotero -> knowledge_edges Connector
# (Literature is managed by Zotero + the dedicated `papers` library table.)
# ---------------------------------------------------------------------------

def _index_zotero_optional(conn: sqlite3.Connection) -> tuple[int, str]:
    """Legacy Zotero -> knowledge_edges connector disabled in favor of `papers` library.

    Single Zotero items must NEVER appear as `concept` nodes in the Constellation Graph.
    Proactively purges any stray legacy `cites_zotero` / `zotero:*` concept edges.
    """
    try:
        try:
            conn.execute(
                """
                DELETE FROM edge_evidence
                WHERE edge_id IN (
                    SELECT id FROM knowledge_edges
                    WHERE edge_type = 'cites_zotero'
                       OR (target_kind = 'concept' AND LOWER(target_id) LIKE 'zotero:%')
                       OR (source_kind = 'concept' AND LOWER(source_id) LIKE 'zotero:%')
                );
                """
            )
        except sqlite3.Error:
            pass
        cur = conn.execute(
            """
            DELETE FROM knowledge_edges
            WHERE edge_type = 'cites_zotero'
               OR (target_kind = 'concept' AND LOWER(target_id) LIKE 'zotero:%')
               OR (source_kind = 'concept' AND LOWER(source_id) LIKE 'zotero:%');
            """
        )
        if cur.rowcount and cur.rowcount > 0:
            conn.commit()
    except sqlite3.Error:
        pass
    return 0, "disabled_by_paper_library"


# ---------------------------------------------------------------------------
# Main Public Entry Point: index_all_agents
# ---------------------------------------------------------------------------

def index_all_agents(conn: sqlite3.Connection) -> dict[str, Any]:
    """Index Antigravity, Codex, cross-agent edges, and optional Zotero links strictly read-only.

    Returns: {antigravity_convs, codex_convs, anchors_upserted, edges_upserted, elapsed_s}.
    """
    t0 = time.perf_counter()
    ensure_migrations(conn)
    now_iso = utc_now_iso()

    proj_domains = {
        str(r["id"]): str(r["domain"])
        for r in conn.execute("SELECT id, domain FROM projects;").fetchall()
    }

    # Build multi-workspace roots & per-workspace path matchers so general and research workspaces both index cleanly
    ws_roots: list[tuple[str, str, str]] = []
    matchers_by_ws: dict[str, ProjectPathMatcher] = {}
    has_research_projects = any(d == "research" for d in proj_domains.values())
    try:
        ws_rows = conn.execute(
            "SELECT id, root_path, kind FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus');"
        ).fetchall()
        for wr in ws_rows:
            wid = str(wr["id"])
            rp = strip_win_extended_prefix(str(wr["root_path"] or "")).replace("\\", "/").rstrip("/")
            if not rp:
                continue
            ws_dom = "research" if (wid == DEFAULT_CORPUS_WORKSPACE_ID and has_research_projects) else "general"
            ws_roots.append((wid, rp, ws_dom))
            matchers_by_ws[wid] = ProjectPathMatcher.from_db(conn, wid)
    except sqlite3.Error:
        pass
    if not ws_roots:
        ws_roots = _default_ws_roots()
    ws_roots.sort(key=lambda item: len(item[1]), reverse=True)
    matcher = matchers_by_ws.get(DEFAULT_CORPUS_WORKSPACE_ID) or ProjectPathMatcher.from_db(conn, DEFAULT_CORPUS_WORKSPACE_ID)

    file_rel_to_id: dict[tuple[str, str], str] = {
        (str(r["workspace_id"]), str(r["rel_path"]).lower()): str(r["id"])
        for r in conn.execute(
            "SELECT id, workspace_id, rel_path FROM files WHERE is_excluded = 0;"
        ).fetchall()
    }

    all_conv_registry: dict[str, str] = {}
    cross_ref_queue: list[tuple[str, str, str, str]] = []

    agy_convs, agy_anchors, agy_updated = _index_antigravity(
        conn,
        matcher,
        proj_domains,
        file_rel_to_id,
        all_conv_registry,
        cross_ref_queue,
        ws_roots=ws_roots,
        matchers_by_ws=matchers_by_ws,
    )
    codex_convs, codex_anchors, codex_updated = _index_codex(
        conn,
        matcher,
        proj_domains,
        file_rel_to_id,
        all_conv_registry,
        cross_ref_queue,
        ws_roots=ws_roots,
        matchers_by_ws=matchers_by_ws,
    )
    all_updated_convs = agy_updated | codex_updated

    # Persist resolved cross-agent knowledge edges ONLY for modified conversations (preserves unchanged edges!)
    edges_upserted = 0
    if all_updated_convs:
        for src_u in all_updated_convs:
            conn.execute(
                "DELETE FROM knowledge_edges WHERE source_kind = 'conversation' AND target_kind = 'conversation' AND source_id = ?;",
                (src_u,),
            )
        existing_conv_ids = {
            str(r["id"]) for r in conn.execute("SELECT id FROM conversations;").fetchall()
        }
        for src_cid, dst_cid, edge_type, evidence in cross_ref_queue:
            if src_cid == dst_cid:
                continue
            if dst_cid not in existing_conv_ids:
                raw_uid = dst_cid.split(":", 1)[-1].lower()
                resolved = all_conv_registry.get(raw_uid)
                if resolved and resolved in existing_conv_ids:
                    dst_cid = resolved
                else:
                    continue
            if src_cid not in existing_conv_ids:
                continue
            conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at
                ) VALUES ('conversation', ?, 'conversation', ?, ?, ?, 0.95, ?, ?, ?)
                ON CONFLICT(source_kind, source_id, target_kind, target_id, edge_type, label) DO UPDATE SET
                    evidence_anchor = excluded.evidence_anchor;
                """,
                (src_cid, dst_cid, edge_type, edge_type.replace("_", " "), evidence, now_iso, now_iso),
            )
            edges_upserted += 1

        ph_u = ",".join("?" for _ in all_updated_convs)
        for r in conn.execute(
            f"SELECT id, project_id, title, last_modified_at FROM conversations WHERE id IN ({ph_u}) AND project_id IS NOT NULL AND domain IN ('research','general','coursework');",
            tuple(all_updated_convs),
        ).fetchall():
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at
                ) VALUES ('conversation', ?, 'project', ?, 'belongs_to', ?, 0.80, 'workspace_cwd', ?, ?);
                """,
                (str(r["id"]), str(r["project_id"]), str(r["title"])[:80], str(r["last_modified_at"]), now_iso),
            )
            edges_upserted += 1

    # Legacy Zotero -> knowledge_edges connector is retired (`papers` library owns literature).
    # Always invoke to proactively purge any stray `cites_zotero` rows without touching zotero.sqlite.
    zotero_edges, zotero_status = _index_zotero_optional(conn)
    edges_upserted += zotero_edges

    # Roll up session_count & latest activity onto projects ONLY when conversations changed
    if all_updated_convs:
        direct_counts: dict[str, int] = defaultdict(int)
        direct_latest: dict[str, str] = {}
        for r in conn.execute(
            """
            SELECT project_id, COUNT(*) AS cnt, MAX(last_modified_at) AS latest
            FROM conversations
            WHERE project_id IS NOT NULL AND is_archived = 0
            GROUP BY project_id;
            """
        ).fetchall():
            pid = str(r["project_id"])
            direct_counts[pid] = int(r["cnt"])
            if r["latest"]:
                direct_latest[pid] = str(r["latest"])

        proj_rows = conn.execute("SELECT id, parent_id, last_activity_at FROM projects;").fetchall()
        children_map: dict[str, list[str]] = defaultdict(list)
        for pr in proj_rows:
            if pr["parent_id"]:
                children_map[str(pr["parent_id"])].append(str(pr["id"]))

        for pr in proj_rows:
            pid = str(pr["id"])
            total_sess = direct_counts.get(pid, 0) + sum(direct_counts.get(c, 0) for c in children_map.get(pid, []))
            cand_times = [t for t in [pr["last_activity_at"], direct_latest.get(pid)] if t]
            for c in children_map.get(pid, []):
                if c in direct_latest:
                    cand_times.append(direct_latest[c])
            latest_act = max(cand_times) if cand_times else pr["last_activity_at"]
            conn.execute(
                "UPDATE projects SET session_count = ?, last_activity_at = ?, updated_at = ? WHERE id = ?;",
                (total_sess, latest_act, now_iso, pid),
            )

    # Compute real read-only byte footprints for agent/reference stores (fast stat on DBs + transcripts)
    def _safe_size(p: Path) -> int:
        try:
            return int(p.stat().st_size) if p.exists() else 0
        except OSError:
            return 0

    agy_bytes = _safe_size(ANTIGRAVITY_HOME / "conversation_summaries.db") + _safe_size(
        ANTIGRAVITY_HOME / "conversation_summaries.db-wal"
    )
    for base_h in (ANTIGRAVITY_HOME, ANTIGRAVITY_CLI_HOME):
        b_root = base_h / "brain"
        if b_root.exists():
            for log_name in ("transcript.jsonl", "transcript_full.jsonl"):
                for p in b_root.glob(f"*/.system_generated/logs/{log_name}"):
                    agy_bytes += _safe_size(p)

    codex_bytes = sum(
        _safe_size(CODEX_HOME / fn)
        for fn in (
            "state_5.sqlite",
            "state_5.sqlite-wal",
            "thread_history_1.sqlite",
            "thread_history_1.sqlite-wal",
            "session_index.jsonl",
        )
    )
    zotero_bytes = (
        sum(
            _safe_size(ZOTERO_HOME / fn)
            for fn in ("zotero.sqlite", "zotero.sqlite-wal", "fulltext.sqlite")
        )
        if _zotero_module_enabled()
        else 0
    )

    # Update agent & reference workspace watermarks
    conn.execute(
        "UPDATE workspaces SET file_count = ?, total_bytes = ?, last_indexed_at = ? WHERE id = ?;",
        (agy_convs, agy_bytes, now_iso, ANTIGRAVITY_WORKSPACE_ID),
    )
    conn.execute(
        "UPDATE workspaces SET file_count = ?, total_bytes = ?, last_indexed_at = ? WHERE id = ?;",
        (codex_convs, codex_bytes, now_iso, CODEX_WORKSPACE_ID),
    )
    if zotero_bytes > 0:
        conn.execute(
            "UPDATE workspaces SET total_bytes = ? WHERE id = 'zotero-local';",
            (zotero_bytes,),
        )
    conn.execute(
        """
        INSERT OR REPLACE INTO index_watermarks (source_key, cursor_value, meta_json, updated_at)
        VALUES ('agents:all', ?, ?, ?);
        """,
        (
            now_iso,
            json.dumps(
                {
                    "antigravity_convs": agy_convs,
                    "codex_convs": codex_convs,
                    "anchors_upserted": agy_anchors + codex_anchors,
                    "edges_upserted": edges_upserted,
                    "zotero_status": zotero_status,
                }
            ),
            now_iso,
        ),
    )
    conn.commit()

    return {
        "antigravity_convs": agy_convs,
        "codex_convs": codex_convs,
        "anchors_upserted": agy_anchors + codex_anchors,
        "edges_upserted": edges_upserted,
        "zotero_status": zotero_status,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


def clean_codex_xml_tags(conn: sqlite3.Connection) -> dict[str, Any]:
    """Strip stray `<send_user_message_*>` internal tool XML tags from existing DB rows in <1s."""
    t0 = time.perf_counter()
    anchors_cleaned = 0
    anchors_deleted = 0
    claims_cleaned = 0
    convs_cleaned = 0
    search_docs_cleaned = 0

    def _scrub_field(val: str) -> str:
        s = _sanitize_codex_text(val)
        s = _RE_EMPTY_Q_PREFIX.sub("", s).strip()
        s = re.sub(r"\s*—\s*$", "", s).strip()
        return s

    # 1. Clean or remove affected conversation_anchors
    anchor_rows = conn.execute(
        """
        SELECT id, title, summary, excerpt
        FROM conversation_anchors
        WHERE title LIKE '%send_user_message%'
           OR summary LIKE '%send_user_message%'
           OR excerpt LIKE '%send_user_message%';
        """
    ).fetchall()
    for r in anchor_rows:
        aid = str(r["id"])
        new_title = _scrub_field(str(r["title"] or ""))
        new_summary = _scrub_field(str(r["summary"] or ""))
        new_excerpt = _scrub_field(str(r["excerpt"] or ""))
        if not new_title and not new_excerpt:
            delete_search_doc(conn, "anchor", aid)
            conn.execute("DELETE FROM research_claims WHERE source_kind = 'anchor' AND source_id = ?;", (aid,))
            conn.execute("DELETE FROM conversation_anchors WHERE id = ?;", (aid,))
            anchors_deleted += 1
        else:
            if not new_title:
                new_title = _clean_title_from_text(new_excerpt or new_summary, 110)
            conn.execute(
                """
                UPDATE conversation_anchors
                SET title = ?, summary = ?, excerpt = ?
                WHERE id = ?;
                """,
                (new_title, new_summary, new_excerpt, aid),
            )
            anchors_cleaned += 1

    # 2. Clean or remove affected research_claims
    claim_rows = conn.execute(
        "SELECT id, claim_text FROM research_claims WHERE claim_text LIKE '%send_user_message%';"
    ).fetchall()
    for r in claim_rows:
        cid = int(r["id"])
        cleaned = _scrub_field(str(r["claim_text"] or ""))
        if not cleaned:
            conn.execute("DELETE FROM research_claims WHERE id = ?;", (cid,))
        else:
            conn.execute("UPDATE research_claims SET claim_text = ? WHERE id = ?;", (cleaned, cid))
        claims_cleaned += 1

    # 3. Clean affected conversations
    conv_rows = conn.execute(
        """
        SELECT id, title, preview
        FROM conversations
        WHERE title LIKE '%send_user_message%' OR preview LIKE '%send_user_message%';
        """
    ).fetchall()
    for r in conv_rows:
        cid = str(r["id"])
        new_t = _scrub_field(str(r["title"] or "")) or f"Codex {cid[-8:]}"
        new_p = _scrub_field(str(r["preview"] or ""))
        conn.execute("UPDATE conversations SET title = ?, preview = ? WHERE id = ?;", (new_t, new_p, cid))
        convs_cleaned += 1

    # 4. Clean remaining affected search_docs (triggers auto-sync docs_fts_uni & docs_fts_tri)
    sd_rows = conn.execute(
        """
        SELECT doc_id, title, abstract, body, jieba_tokens
        FROM search_docs
        WHERE title LIKE '%send_user_message%'
           OR abstract LIKE '%send_user_message%'
           OR body LIKE '%send_user_message%'
           OR jieba_tokens LIKE '%send_user_message%';
        """
    ).fetchall()
    for r in sd_rows:
        new_t = _scrub_field(str(r["title"] or ""))
        new_a = _scrub_field(str(r["abstract"] or ""))
        new_b = _scrub_field(str(r["body"] or ""))
        new_tok = tokenize_for_fts(f"{new_t} {new_a} {new_b[:4000]}")
        conn.execute(
            """
            UPDATE search_docs
            SET title = ?, abstract = ?, body = ?, jieba_tokens = ?
            WHERE doc_id = ?;
            """,
            (new_t, new_a, new_b, new_tok, int(r["doc_id"])),
        )
        search_docs_cleaned += 1

    conn.commit()
    return {
        "anchors_cleaned": anchors_cleaned,
        "anchors_deleted": anchors_deleted,
        "claims_cleaned": claims_cleaned,
        "convs_cleaned": convs_cleaned,
        "search_docs_cleaned": search_docs_cleaned,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }
