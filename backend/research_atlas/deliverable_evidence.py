"""Authoritative Human-AI Collaborative Deliverable Graph & Key-Results Engine.

Single backend source of truth determining which artifacts qualify as a project's
`key_results` (for Spatial Canvas Key Results, Entry Workspace highlights, and
OverviewDeck hero representatives via `resolve_project_hero`).

Layered Evidence Authority Model (`human > agent > verified_entry > provenance > auto`):
  - Layer 0 (`human`, `evidence_tier='confirmed'`):
      * Explicit human `file_decisions` pin (`source IN ('user', 'human')`,
        `review_state IN ('verified', 'approved')` or `adoption_state IN ('published', 'submitted')`
        or `(review_state == 'verified' and adoption_state == 'adopted')`).
      * Active human-curated `project_entries` (`origin='human'`, `is_archived=0`,
        `is_pinned=1` or `is_verified=1`) representative visual deliverable.
      * Official submitted/published finals (`adoption_state IN ('submitted', 'published')`
        or `deliverable_role == 'submitted_final'`) when not rejected/hidden/archived.
  - Layer 1 (`agent`, `evidence_tier='provenance_backed'`):
      * Explicit agent `file_decisions` nomination (`source='agent'`, approved/published/adopted).
      * Active agent-curated `project_entries` (`origin='agent'`, `is_archived=0`,
        `is_pinned=1` or `is_verified=1`) representative visual deliverable.
  - Layer 2 (`verified_entry`, `evidence_tier='provenance_backed'`):
      * Active verified/pinned `project_entries` (`is_archived=0`, `is_pinned=1` or `is_verified=1`).
  - Layer 3 (`provenance`, `evidence_tier='provenance_backed'`):
      * `root_promoted`: File physically copied from deep output/figure/case dirs up to a shallow root.
      * `report_cited`: Deliverable explicitly cited inside a clean, non-archive formal report.
      * `graph_discussed`: Canonical deliverable actively linked in `knowledge_edges` (`discusses`).
  - Layer 4 (`auto`, `evidence_tier='auto_candidate'`):
      * Vetted standalone canonical deliverables ranked by modality fidelity, verification weight,
        and smooth exponential recency boost — explicitly marked `自动识别·待确认`.

Hard Backend Invariants (enforced across all projects, 100% generic & zero-PII):
  - ZERO `ai_process_junk`, `vendored_env`, `qa_render`, or unverified `regenerable` files.
  - ZERO files belonging to archived `project_entries` (`is_archived = 1`).
  - ZERO files banished by human/agent `file_decisions` (`rejected`, `withdrawn`,
    `rejected_noise`, or non-destructive `hidden_from_kr`) — survives full reconcile forever.
  - ZERO unpaired CSV/TSV/DAT/JSON/NPZ tables or non-visual files in `key_results`.
  - ZERO content/cross-format/version-family duplicate cards (`full_sha256` | `content_hash` |
    `artifact_lineage` | `normalized_stem_family` | same-dir prefix variants).
  - EVERY returned Key Result carries exact temporal metadata (`mtime_iso`, `date_ymd`,
    `days_ago`, `is_recent_7d`, `is_recent_30d`) and semantic Entry linkage (`entry_id`, `entry_title`).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import is_privacy_excluded
from .schema import make_stable_id
from .thumb_engine import (
    infer_file_role_and_summary,
    infer_preview_kind,
    make_file_thumb_url,
    normalize_ext,
)

# Extensions eligible to appear as visual/deliverable key results (NEVER raw CSV/JSON/NPZ/TXT/LOG!)
_DESIGN_DELIVERABLE_EXTS: frozenset[str] = frozenset({".ai", ".psd", ".eps"})
KEY_RESULT_VISUAL_EXTS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".pptx",
        ".ppt",
        ".docx",
        ".doc",
        ".html",
        ".htm",
        ".png",
        ".tif",
        ".tiff",
        ".svg",
        ".jpg",
        ".jpeg",
        ".webp",
        ".emd",
        ".ai",
        ".psd",
    }
)

_DOC_CROSS_FORMAT_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".pptx", ".ppt", ".ai"})
_FIG_CROSS_FORMAT_EXTS: frozenset[str] = frozenset({".pdf", ".svg", ".png", ".tif", ".tiff", ".jpg", ".jpeg", ".webp", ".ai", ".psd"})
_UNTITLED_OFFICE_EXTS: frozenset[str] = frozenset({".docx", ".doc", ".pptx", ".ppt"})
_GENERAL_DOC_EXTS: frozenset[str] = frozenset({".md", ".markdown"})
_BOILERPLATE_REPO_DOCS: frozenset[str] = frozenset(
    {
        "license.md",
        "code_of_conduct.md",
        "security.md",
        "pull_request_template.md",
        "issue_template.md",
    }
)
_CORE_REPO_DOC_RE = re.compile(
    r"^(?:readme|architecture|design|overview|spec|roadmap|changelog|getting[_\-\s]?started)(?:[_\-\s].*)?\.(?:md|markdown)$",
    re.IGNORECASE,
)

_REJECT_REVIEW_STATES: frozenset[str] = frozenset({"rejected", "rejected_noise", "hidden_from_kr"})
_REJECT_ADOPTION_STATES: frozenset[str] = frozenset({"rejected", "withdrawn", "rejected_noise", "hidden_from_kr"})
_PIN_REVIEW_STATES: frozenset[str] = frozenset({"verified", "approved"})
_PIN_ADOPTION_STATES: frozenset[str] = frozenset({"published", "submitted", "adopted"})

# Universal OS copy/conflict & scratch markers (zero personal/experiment literals)
_OS_COPY_OR_CONFLICT_RE = re.compile(
    r"(?:^copy\s+of\s+|^copy\s*-\s*|(?:^|[\s_-])copy(?:\s*\(\d+\))?(?:\.[^.]+)?$|副本|sync-conflict|_smoke)",
    re.IGNORECASE,
)
_UNTITLED_DIGIT_STEM_RE = re.compile(r"^\d{1,2}$")

_PROCESS_AND_ARCHIVE_DIR_SEGMENTS: tuple[str, ...] = (
    "/tmp/",
    "/_tmp/",
    "/temp/",
    "/logs/",
    "/log/",
    "/staging/",
    "/win-unpacked/",
    "/mac-arm64/",
    "/linux-unpacked/",
    "/qa_audit",
    "/docx_render_check/",
    "/snapshots/",
    "/node_modules/",
    "/site-packages/",
    "/packages/",
    "/vendor/",
    "/third_party/",
    "/venv/",
    "/backup/",
    "/backups/",
    "/old/",
    "/archive/",
    "/__pycache__/",
    "/build/",
    "/dist/",
    "/coverage/",
    "/validation/",
    "/live_preview/",
    "/svg_final/",
    "/svg_output/",
    "/cache/",
)
_HIDDEN_DOT_DIR_RE = re.compile(r"/\.[^/]+/")
_HARD_BLOCK_PATH_RE = re.compile(
    r"(?:/embedded_projects/|/word/embeddings/|pptx_render|docx_render_check|/qa_audit)",
    re.IGNORECASE,
)
_EMBEDDED_OBJECT_NAME_RE = re.compile(r"^oleobject\d*", re.IGNORECASE)
_CURATED_SIM_FIGURE_RE = re.compile(
    r"(?:^fig(?:ure)?[\d_a-z]|_(?:summary|comparison|master|scan|map|overview|errorbar|clean|annotated|profiles|kinetics|mobility)(?:_|\.|$))",
    re.IGNORECASE,
)
_SIM_PREVIEW_NOISE_RE = re.compile(
    r"(?:^preview_|^temp_|^tmp_|^debug_|^test_|^check_|_anim\d|_frame\d|frame_\d)",
    re.IGNORECASE,
)
_RE_LOCALE_DOT_TAIL = re.compile(r"(?:\.(?:zh(?:[-_](?:cn|tw|hans|hant))?|en(?:[-_](?:us|gb))?|cn))$", re.IGNORECASE)
_ADMIN_RECEIPT_OR_FORM_RE = re.compile(
    r"(?:inform[\s_\-]+student|checks?[\s_\-]+pass|advisor'?s?[\s_\-]+approval|seminar[\s_\-]+approval|"
    r"approval[\s_\-]+of[\s_\-]+advisor|exam[\s_\-]+committee|publication[\s_\-]+screen|"
    r"\breceipt\b|\bcertificate\b|回执|审批表|签字表|审核表|证明书|הודעה|טופס|^\d{2}\.\d{2}\.\d{2}\s*-)",
    re.IGNORECASE,
)
_TEMPLATE_NAME_RE = re.compile(r"(?:\btemplate\b|模板)", re.IGNORECASE)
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
        "mac-arm64",
        "linux-unpacked",
        "qa_audit",
        "docx_render_check",
        "node_modules",
        "site-packages",
        ".codex-build",
        ".tmp_pdfium",
        ".mse-plot",
        "__pycache__",
        ".pytest_cache",
        "dist",
        "build",
        "coverage",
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

_NUMBERED_RUN_RE = re.compile(r"^(.*?/(?:outputs|runs|iterations|versions))/(\d{2,3})_([^/]+)/", re.IGNORECASE)
_VERSION_SUFFIX_RE = re.compile(r"^(.+?)[_\-\s]*(?:v|ver\.?\s*)(\d+(?:\.\d+)?)$", re.IGNORECASE)
_TRAILING_REVISION_NUM_RE = re.compile(r"^(.+?)[\s_-]*(\d{1,2})$")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_STRUCTURAL_PREFIX_RE = re.compile(
    r"^(?:fig(?:ure)?|tab(?:le)?|chap(?:ter)?|sec(?:tion)?|sample|site|line|case|run|step|exp|slide|panel|part|图|表|第|样品|试样|序列)\s*[\d_.-]+",
    re.IGNORECASE,
)
_STRUCTURAL_TAIL_RE = re.compile(
    r"(?:第|图|表|章|节|页|组|号|期|次|年|月|日|样品|试样|批次|系列|通道|阶段|方案|模型|数据|曲线|位置|区域|\b(?:fig|figure|tab|table|chap|chapter|sec|section|sample|site|line|case|run|step|part|panel|slide|ch|no|v|ver))$",
    re.IGNORECASE,
)
_DISTINCT_INDEX_SUFFIX_RE = re.compile(
    r"^(?:fig(?:ure)?|tab(?:le)?|part|panel|sample|site|case|run|ch|sec|chap|图|表|样品|试样|部分|阶段)?\s*\d+[a-z]?$",
    re.IGNORECASE,
)

# Stem cleanup regexes for normalized stem-family deduplication (100% generic)
_RE_SYNC_CONFLICT = re.compile(r"\.sync-conflict-[^\s.]*", re.IGNORECASE)
_RE_COPY_PREFIX = re.compile(r"^(?:copy\s+of\s+|copy\s*-\s*)", re.IGNORECASE)
_RE_COPY_SUFFIX = re.compile(r"(?:\s*-\s*copy(?:\s*\(\d+\))?|\s*副本\d*)+$", re.IGNORECASE)
_RE_PAREN_NUM_TAIL = re.compile(r"(?:\s*[\(（]\s*\d+\s*[\)）])+\s*$")
_RE_VERSION_TAIL = re.compile(
    r"(?:[_\-\s]+(?:v\d+(?:\.\d+)*|ver\.?\s*\d+(?:\.\d+)*|rev\.?\s*\d*|r\d+|final|draft|new|old|bak|backup|revised|fixed|en|cn|zh|chs|eng))+$",
    re.IGNORECASE,
)
_RE_DATE_TAIL = re.compile(r"(?:[_\-\s]+(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}(?:[_\-\s]+\d{6})?)+$")

# Citation scanner (require leading alphanumeric/CJK char so fragments like `_600dpi.tif` never match)
_CITED_ARTIFACT_RE = re.compile(
    r"(?<![A-Za-z0-9_\-\u4e00-\u9fff])([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff]{1,120}\.(?:png|tif|tiff|svg|pdf|html|htm|pptx|jpg|jpeg))",
    re.IGNORECASE,
)
_ARCHIVE_OR_LOG_REPORT_RE = re.compile(
    r"(?:会话存档|session[_\-\s]?archive|handoff|检索报告|search[_\-\s]?report|audit[_\-\s]?log|scratch|notes?\.md|review[_\-\s]?notes)",
    re.IGNORECASE,
)
_FORMAL_DELIVERABLE_NAME_RE = re.compile(
    r"(?:thesis|report|proposal|manuscript|dissertation|paper|summary|报告|论文|开题|手稿|定稿|总结)",
    re.IGNORECASE,
)

# Domain-agnostic external bibliographic PDF detector (publisher IDs + year-title papers)
_BIBLIOGRAPHIC_PDF_RE = re.compile(
    r"^(?:"
    r"1-s2\.0-[a-z0-9\-]+|"
    r"s\d{5}-\d{3}-\d{4,5}-[a-z0-9]|"
    r"10\.\d{4,9}[_\-]|"
    r"arxiv[_\-\s]?\d{4}\.\d{4,5}|"
    r"(?:19\d{2}|20[0-2]\d)[\s_\-]+[a-z][a-z\u2010-\u2015\s\-]{16,}|"
    r"[a-z]{3,20}[_\-\s]+(?:nature|natcommun|science|acta|scripta|prb|prl|apl|japplphys|applphys|metallmater|calphad)[_\-\s]*(?:19|20)\d{2}"
    r")\.pdf$",
    re.IGNORECASE,
)
_OWN_DELIVERABLE_NOUN_RE = re.compile(
    r"(?:report|thesis|proposal|manual|guide|handbook|manuscript|draft|summary|slide|presentation|exam|seminar|approval|报告|论文|手册|说明|指南|开题|答辩|汇报)",
    re.IGNORECASE,
)

# Domain-agnostic conversation critique / rejection cues
_CONV_REJECTION_CUES: tuple[str, ...] = (
    "算出来不对",
    "算错了",
    "画错了",
    "不对",
    "有错",
    "废弃",
    "弃用",
    "作废",
    "重算",
    "不采用",
    "不要用",
    "有bug",
    "出错了",
    "deprecated",
    "discard",
    "wrong figure",
    "incorrect plot",
)
_FIG_TAG_RE = re.compile(r"\b(?:fig(?:ure)?\s*[_-]?\s*(\d+[a-z]?)|图\s*(\d+[a-z]?))", re.IGNORECASE)
_RUN_DIR_MENTION_RE = re.compile(r"\b(\d{2}_[a-z0-9_]{3,})\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Internal Row, Temporal & Stem Helpers
# ---------------------------------------------------------------------------


def _rget(row: Any, key: str, default: Any = None) -> Any:
    try:
        v = row[key]
        return default if v is None else v
    except Exception:
        return default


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


def _iso_from_mtime(mtime_iso: str | None, mtime_ns: int | None = None) -> str:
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
            return ""
    return ""


def _compute_temporal_fields(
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


def _has_meaningful_stem_length(text: str) -> bool:
    """True if cleaned stem has >= 2 CJK chars OR >= 4 alphanumeric chars."""
    compact = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", text or "")
    if not compact:
        return False
    cjk_cnt = len(_CJK_CHAR_RE.findall(compact))
    return cjk_cnt >= 2 or len(compact) >= 4


def _strip_safe_trailing_revision_digits(stem: str) -> str:
    """Strip CJK >= 2-char or ASCII >= 4-char trailing revision digits while protecting structural IDs."""
    cur = (stem or "").strip(" _-.")
    if not cur or re.match(r"^\d{1,3}[_\-\s]", cur) or _STRUCTURAL_PREFIX_RE.match(cur):
        return cur
    m = _TRAILING_REVISION_NUM_RE.match(cur)
    if not m:
        return cur
    prefix = m.group(1).strip(" _-.")
    if not prefix or _STRUCTURAL_TAIL_RE.search(prefix):
        return cur
    cjk_cnt = len(_CJK_CHAR_RE.findall(prefix))
    ascii_cnt = len(re.findall(r"[A-Za-z]", prefix))
    if cjk_cnt >= 2 or (cjk_cnt == 0 and ascii_cnt >= 3 and len(prefix) >= 4):
        return prefix
    return cur


def _clean_stem_with_separators(name: str) -> str:
    """Normalize filename stem keeping separator tokens for prefix/token-subset family comparison."""
    raw_stem = Path(name or "").stem.strip()
    if not raw_stem:
        return ""
    cur = _RE_SYNC_CONFLICT.sub("", raw_stem).strip()
    cur = _RE_LOCALE_DOT_TAIL.sub("", cur).strip()
    cur = _RE_COPY_PREFIX.sub("", cur).strip()
    cur = _RE_COPY_SUFFIX.sub("", cur).strip()
    cur = _RE_PAREN_NUM_TAIL.sub("", cur).strip(" _-.")
    for _ in range(3):
        prev = cur
        cand = _RE_PAREN_NUM_TAIL.sub("", cur).strip(" _-.")
        cand = _RE_LOCALE_DOT_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_COPY_SUFFIX.sub("", cand).strip(" _-.")
        cand = _RE_VERSION_TAIL.sub("", cand).strip(" _-.")
        cand = _RE_DATE_TAIL.sub("", cand).strip(" _-.")
        cand = _strip_safe_trailing_revision_digits(cand)
        if _has_meaningful_stem_length(cand):
            cur = cand
        if cur == prev:
            break
    return re.sub(r"[\s_\-]+", "_", cur.lower()).strip("_")


def normalize_deliverable_stem_family(name: str, ext_l: str = "") -> str:
    """Compute canonical normalized stem family key for deduplicating versions & cross-format pairs.

    Examples:
      - `report_v02.pdf` & `report_v05.pptx` -> `report`
      - `汇报1.pptx` & `汇报2.pptx` -> `汇报`
      - `User_Guide_20260201(1).pdf` & `User_Guide_20260201.pdf` -> `userguide`
      - `fig2_kinetics.pdf` & `fig2_kinetics.png` -> `fig2kinetics`
    """
    _ = ext_l
    sep_clean = _clean_stem_with_separators(name)
    if not sep_clean:
        return ""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", sep_clean)


def _ext_dedup_family(ext_l: str) -> str:
    if ext_l in _DOC_CROSS_FORMAT_EXTS or ext_l in _FIG_CROSS_FORMAT_EXTS:
        return "visual_doc_or_fig"
    return ext_l or "other"


def _is_same_dir_prefix_variant(
    clean_a: str,
    clean_b: str,
    *,
    parent_a: str,
    parent_b: str,
    ext_a: str,
    ext_b: str,
) -> bool:
    """True if two deliverables in the same folder/format family are prefix-refined variants (e.g. `tool.html` vs `tool_v2_real.html`)."""
    if not clean_a or not clean_b or clean_a == clean_b:
        return False
    if parent_a != parent_b:
        return False
    if _ext_dedup_family(ext_a) != _ext_dedup_family(ext_b):
        return False
    shorter, longer = (clean_a, clean_b) if len(clean_a) <= len(clean_b) else (clean_b, clean_a)
    if len(shorter) < 6:
        return False
    if not longer.startswith(shorter + "_"):
        return False
    rem = longer[len(shorter) + 1 :]
    if not rem or _DISTINCT_INDEX_SUFFIX_RE.match(rem):
        return False
    return True


def _is_report_token_subset_variant(
    clean_a: str,
    clean_b: str,
    *,
    ext_a: str,
    ext_b: str,
) -> bool:
    """True when one formal report stem is an unversioned/shortened subset of a richer versioned report stem
    (e.g. `sample_grain_report.pdf` vs `sample_grain_report_client_edition_v05.pdf`), without conflicting IDs.
    """
    if ext_a not in _DOC_CROSS_FORMAT_EXTS or ext_b not in _DOC_CROSS_FORMAT_EXTS:
        return False
    toks_a = [t for t in clean_a.split("_") if t]
    toks_b = [t for t in clean_b.split("_") if t]
    if len(toks_a) < 2 or len(toks_b) < 2:
        return False
    short_t, long_t = (toks_a, toks_b) if len(toks_a) <= len(toks_b) else (toks_b, toks_a)
    if len(short_t) < 3 and sum(len(t) for t in short_t) < 8:
        return False
    if short_t[0] != long_t[0]:
        return False
    # Never collapse if the two stems carry different numeric identifiers (e.g., sample 8 vs sample 9)
    nums_a = set(re.findall(r"\d+", clean_a))
    nums_b = set(re.findall(r"\d+", clean_b))
    if nums_a != nums_b and (nums_a and nums_b):
        return False
    long_blob = "_".join(long_t)
    matched = sum(1 for t in short_t if t in long_t or (len(t) >= 4 and t in long_blob))
    return matched == len(short_t) and len(long_blob) > len("_".join(short_t))


# ---------------------------------------------------------------------------
# Hard Gate & Structural Graph Detectors
# ---------------------------------------------------------------------------


def is_hard_blocked_key_result(
    name: str,
    rel_path: str,
    ext_l: str,
    row: Any,
    *,
    check_privacy: bool = True,
    allow_markdown_docs: bool = False,
) -> bool:
    """Hard gate: returns True if an artifact must NEVER be auto-promoted to key_results."""
    rev = str(_rget(row, "review_state", "") or "").lower()
    adopt = str(_rget(row, "adoption_state", "") or "").lower()
    ver_st = str(_rget(row, "version_state", "") or "").lower()
    tier = str(_rget(row, "verification_tier", "") or "").lower()
    role = str(_rget(row, "deliverable_role", "") or "").lower()
    arch = str(_rget(row, "archetype", "") or "").lower()
    is_reg = int(_rget(row, "is_regenerable", 0) or 0)

    meta_s = str(_rget(row, "metadata_json", "") or "").lower()
    if '"hidden_from_kr": true' in meta_s or '"rejected_noise": true' in meta_s:
        return True
    if rev in _REJECT_REVIEW_STATES or adopt in _REJECT_ADOPTION_STATES:
        return True
    is_general_human_md = bool(
        allow_markdown_docs
        and ext_l in _GENERAL_DOC_EXTS
        and is_reg == 0
        and str(_rget(row, "origin", "") or "").lower() != "agent"
        and role not in ("vendored_env", "ai_process_junk", "version_history")
    )
    if is_reg == 1 or tier in ("superseded", "regenerable") or (tier == "ai_draft" and not is_general_human_md):
        return True
    if ver_st in ("historical", "duplicate"):
        return True
    if role in ("vendored_env", "ai_process_junk", "version_history") or (
        arch in ("qa_render", "ai_dump") and not (is_general_human_md and arch == "ai_dump")
    ):
        return True
    allowed_exts = (KEY_RESULT_VISUAL_EXTS | _GENERAL_DOC_EXTS) if allow_markdown_docs else KEY_RESULT_VISUAL_EXTS
    if ext_l not in allowed_exts:
        return True

    nm_l = (name or "").strip().lower()
    if ext_l in _GENERAL_DOC_EXTS and nm_l in _BOILERPLATE_REPO_DOCS:
        return True
    stem_l = Path(nm_l).stem.strip()
    rel_l = "/" + (rel_path or "").replace("\\", "/").strip("/").lower() + "/"
    if _OS_COPY_OR_CONFLICT_RE.search(nm_l) or _EMBEDDED_OBJECT_NAME_RE.match(stem_l):
        return True
    if ext_l in _UNTITLED_OFFICE_EXTS and _UNTITLED_DIGIT_STEM_RE.match(stem_l):
        return True
    if _HIDDEN_DOT_DIR_RE.search(rel_l) or _HARD_BLOCK_PATH_RE.search(rel_l):
        return True
    if any(seg in rel_l for seg in _PROCESS_AND_ARCHIVE_DIR_SEGMENTS):
        return True
    if check_privacy and is_privacy_excluded(rel_path or "")[0]:
        return True
    # Block URL-encoded ghost duplicate folders (e.g. `Projects/My%20Project/...`)
    if "%20" in rel_l:
        return True
    return False


def _detect_root_promoted_files(rows: list[sqlite3.Row]) -> tuple[set[str], set[str]]:
    """Detect files physically copied from deep output/case dirs up to shallow project roots.

    Returns `(promoted_shallow_fids, shadowed_deep_fids)`.
    """
    by_sig: dict[str, list[tuple[int, str, str]]] = {}
    for r in rows:
        fid = str(r["id"])
        rel = str(r["rel_path"] or "").replace("\\", "/").strip("/")
        if not rel:
            continue
        depth = rel.count("/")
        sz = int(_rget(r, "size_bytes", 0) or 0)
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or ""))
        if sz < 4096 or ext_l not in KEY_RESULT_VISUAL_EXTS:
            continue
        sha = str(_rget(r, "full_sha256", "") or _rget(r, "content_hash", "") or "").strip()
        sig = f"sha:{sha}" if len(sha) >= 16 else f"sz:{ext_l}:{sz}"
        by_sig.setdefault(sig, []).append((depth, fid, rel.lower()))

    promoted: set[str] = set()
    shadowed: set[str] = set()
    for grp in by_sig.values():
        if len(grp) < 2:
            continue
        grp.sort(key=lambda x: x[0])
        min_depth = grp[0][0]
        max_depth = grp[-1][0]
        if max_depth - min_depth >= 2 and min_depth <= 2:
            deep_from_outputs = any(
                ("/outputs/" in rl or "/figures/" in rl or "/cases/" in rl or "/webapp/" in rl)
                for d, _, rl in grp
                if d > min_depth
            )
            if deep_from_outputs:
                for d, fid, _ in grp:
                    if d == min_depth:
                        promoted.add(fid)
                    else:
                        shadowed.add(fid)
    return promoted, shadowed


def _detect_superseded_numbered_runs(rows: list[sqlite3.Row]) -> set[str]:
    """Identify files sitting in older numbered run directories (e.g. `01_pilot_run` when `02_final_run` exists)."""
    max_num_by_parent: dict[str, int] = {}
    parsed_run_by_fid: dict[str, tuple[str, int]] = {}
    for r in rows:
        rel = "/" + str(r["rel_path"] or "").replace("\\", "/").strip("/")
        m = _NUMBERED_RUN_RE.match(rel)
        if not m:
            continue
        parent_key = m.group(1).lower()
        run_num = int(m.group(2))
        fid = str(r["id"])
        parsed_run_by_fid[fid] = (parent_key, run_num)
        if run_num > max_num_by_parent.get(parent_key, -1):
            max_num_by_parent[parent_key] = run_num

    superseded: set[str] = set()
    for fid, (parent_key, run_num) in parsed_run_by_fid.items():
        if run_num < max_num_by_parent.get(parent_key, run_num):
            superseded.add(fid)
    return superseded


def _detect_superseded_version_stems(rows: list[sqlite3.Row]) -> set[str]:
    """Identify older versioned deliverables (`*_v02`, `汇报_v1`, `汇报1`, or older unversioned base).

    Supports both CJK stems (`>= 2` Chinese chars, e.g. `汇报.pptx` / `汇报2.pptx`, `方案_v1.pdf` / `方案_v2.pdf`)
    and ASCII stems (`>= 4` chars, e.g. `report_v02.pdf` / `report_v05.pdf`), across same-format AND
    cross-format document families (`.pdf` / `.docx` / `.doc` / `.pptx` / `.ppt`).
    """
    max_ver: dict[tuple[str, str], tuple[float, int]] = {}
    ver_by_fid: dict[str, tuple[tuple[str, str], float]] = {}
    unversioned_by_key: dict[tuple[str, str], list[tuple[str, int]]] = {}

    for r in rows:
        nm = str(r["name"] or "")
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), nm)
        ext_fam = "doc_pair" if ext_l in _DOC_CROSS_FORMAT_EXTS else ext_l
        stem = _RE_PAREN_NUM_TAIL.sub("", Path(nm).stem.lower()).strip(" _-.")
        mtime_i = int(_rget(r, "mtime_ns", 0) or 0)
        fid = str(r["id"])

        m_v = _VERSION_SUFFIX_RE.match(stem)
        if m_v:
            base_raw = m_v.group(1)
            base_k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", base_raw)
            if not _has_meaningful_stem_length(base_k):
                continue
            try:
                v_num = float(m_v.group(2))
            except ValueError:
                continue
            key = (base_k, ext_fam)
            ver_by_fid[fid] = (key, v_num)
            cur_best = max_ver.get(key)
            if cur_best is None or v_num > cur_best[0]:
                max_ver[key] = (v_num, mtime_i)
            continue

        # Also detect CJK/ASCII numbered revision tails (e.g. `汇报1.pptx` vs `汇报2.pptx`, `manuscript2.docx`)
        stripped_num_base = _strip_safe_trailing_revision_digits(stem)
        if stripped_num_base != stem:
            m_n = _TRAILING_REVISION_NUM_RE.match(stem)
            base_k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", stripped_num_base)
            if m_n and _has_meaningful_stem_length(base_k):
                v_num = float(int(m_n.group(2)))
                key = (base_k, ext_fam)
                ver_by_fid[fid] = (key, v_num)
                cur_best = max_ver.get(key)
                if cur_best is None or v_num > cur_best[0]:
                    max_ver[key] = (v_num, mtime_i)
                continue

        plain_k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", stem)
        if _has_meaningful_stem_length(plain_k):
            unversioned_by_key.setdefault((plain_k, ext_fam), []).append((fid, mtime_i))

    superseded: set[str] = set()
    for fid, (key, v_num) in ver_by_fid.items():
        if v_num < max_ver[key][0]:
            superseded.add(fid)
    for key, (best_v, best_mtime) in max_ver.items():
        if best_v >= 2.0:
            for ufid, umtime in unversioned_by_key.get(key, ()):
                if umtime > 0 and best_mtime > 0 and umtime < best_mtime:
                    superseded.add(ufid)
    return superseded


def _extract_report_citations(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    superseded_runs: set[str],
    *,
    max_reports: int = 8,
) -> dict[str, str]:
    """Scan clean, non-archive formal reports/manuscripts (`.md`, `.tex`, `.pdf`, `.docx`) for cited deliverables.

    Explicitly skips session archives, search logs, agent drafts, and rejected reports so stale
    reference dumps can never hijack Key Results.
    Returns `{cited_filename_lower: citing_report_name}`.
    """
    cited_by: dict[str, str] = {}
    report_rows: list[sqlite3.Row] = []
    for r in rows:
        fid = str(r["id"])
        if fid in superseded_runs:
            continue
        nm = str(r["name"] or "")
        nm_l = nm.lower()
        rel_l = "/" + str(_rget(r, "rel_path", "") or "").replace("\\", "/").strip("/").lower() + "/"
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), nm)
        if ext_l not in (".md", ".pdf", ".tex", ".docx"):
            continue
        rev_l = str(_rget(r, "review_state", "") or "").lower()
        adopt_l = str(_rget(r, "adoption_state", "") or "").lower()
        role_l = str(_rget(r, "deliverable_role", "") or "").lower()
        orig_l = str(_rget(r, "origin", "") or "").lower()
        if rev_l in _REJECT_REVIEW_STATES or adopt_l in _REJECT_ADOPTION_STATES:
            continue
        if role_l in ("ai_process_junk", "ai_useful_draft", "vendored_env") or orig_l == "agent":
            continue
        if int(_rget(r, "is_regenerable", 0) or 0) == 1:
            continue
        if (
            _HIDDEN_DOT_DIR_RE.search(rel_l)
            or _ARCHIVE_OR_LOG_REPORT_RE.search(rel_l)
            or any(seg in rel_l for seg in _PROCESS_AND_ARCHIVE_DIR_SEGMENTS)
        ):
            continue

        is_formal_report = (
            rev_l in _PIN_REVIEW_STATES
            or adopt_l in ("submitted", "published")
            or (
                int(_rget(r, "is_canonical", 0) or 0) == 1
                and bool(_FORMAL_DELIVERABLE_NAME_RE.search(nm_l))
            )
        )
        if is_formal_report:
            report_rows.append(r)

    # Prioritize distinct parent directories across formal reports so multi-workstream projects cite broadly
    report_rows.sort(
        key=lambda r: (
            0 if str(_rget(r, "review_state", "") or "").lower() in _PIN_REVIEW_STATES else 1,
            -int(_rget(r, "mtime_ns", 0) or 0),
        )
    )
    top_reports: list[sqlite3.Row] = []
    seen_rep_dirs: set[str] = set()
    deferred_reps: list[sqlite3.Row] = []
    for rr in report_rows:
        r_dir = str(_rget(rr, "parent_dir", "") or "").replace("\\", "/").strip("/").lower()
        if r_dir not in seen_rep_dirs:
            seen_rep_dirs.add(r_dir)
            top_reports.append(rr)
            if len(top_reports) >= max_reports:
                break
        else:
            deferred_reps.append(rr)
    if len(top_reports) < max_reports:
        top_reports.extend(deferred_reps[: max_reports - len(top_reports)])
    previews_by_fid: dict[str, str] = {}
    need_preview_fids = [str(rr["id"]) for rr in top_reports if not _rget(rr, "extracted_text_preview")]
    if need_preview_fids:
        ph_pr = ",".join("?" for _ in need_preview_fids)
        try:
            for pr in conn.execute(
                f"SELECT id, SUBSTR(extracted_text_preview, 1, 2000) AS prev FROM files WHERE id IN ({ph_pr});",
                need_preview_fids,
            ).fetchall():
                previews_by_fid[str(pr["id"])] = str(pr["prev"] or "")
        except sqlite3.OperationalError:
            pass

    for rr in top_reports:
        r_fid = str(rr["id"])
        r_name = str(rr["name"] or "")
        ext_l = normalize_ext(str(_rget(rr, "ext", "") or ""), r_name)
        text_chunks: list[str] = []
        prev = str(_rget(rr, "extracted_text_preview", "") or previews_by_fid.get(r_fid, "") or "")
        if prev:
            text_chunks.append(prev)
        if ext_l in (".md", ".tex"):
            abs_p = Path(str(_rget(rr, "abs_path", "") or ""))
            try:
                if abs_p.exists() and abs_p.is_file() and abs_p.stat().st_size <= 262_144:
                    text_chunks.append(abs_p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
        blob = "\n".join(text_chunks)
        for m in _CITED_ARTIFACT_RE.finditer(blob):
            ref_nm = m.group(1).strip().lower()
            if ref_nm and ref_nm != r_name.lower() and ref_nm not in cited_by:
                cited_by[ref_nm] = r_name
    return cited_by


def _detect_conversation_rejected_patterns(
    conn: sqlite3.Connection,
    scope_pids: list[str],
) -> tuple[set[str], set[str], set[str]]:
    """Extract figure tags, run dirs, and filenames explicitly critiqued/rejected in correction anchors."""
    rejected_fig_nums: set[str] = set()
    rejected_runs: set[str] = set()
    rejected_filenames: set[str] = set()
    if not scope_pids:
        return rejected_fig_nums, rejected_runs, rejected_filenames

    ph = ",".join("?" for _ in scope_pids)
    try:
        anchors = conn.execute(
            f"""
            SELECT title, summary, is_user_correction
            FROM conversation_anchors
            WHERE project_id IN ({ph}) AND COALESCE(is_duplicate_branch, 0) = 0
            ORDER BY created_at DESC
            LIMIT 80;
            """,
            scope_pids,
        ).fetchall()
    except sqlite3.OperationalError:
        return rejected_fig_nums, rejected_runs, rejected_filenames

    for ar in anchors:
        txt = f"{ar['title'] or ''} {ar['summary'] or ''}"
        txt_l = txt.lower()
        if not any(cue in txt_l for cue in _CONV_REJECTION_CUES):
            continue
        for fm in _FIG_TAG_RE.finditer(txt):
            num_raw = (fm.group(1) or fm.group(2) or "").lower()
            digits = re.match(r"^(\d+)", num_raw)
            if digits:
                rejected_fig_nums.add(f"fig{digits.group(1)}")
        for rm in _RUN_DIR_MENTION_RE.finditer(txt_l):
            rejected_runs.add(rm.group(1))
        for cm in _CITED_ARTIFACT_RE.finditer(txt):
            rejected_filenames.add(cm.group(1).lower())

    return rejected_fig_nums, rejected_runs, rejected_filenames


def _is_flagged_by_conversation_rejection(
    name: str,
    rel_path: str,
    rejected_fig_nums: set[str],
    rejected_runs: set[str],
    rejected_filenames: set[str],
) -> bool:
    nm_l = (name or "").lower()
    rel_l = (rel_path or "").replace("\\", "/").lower()
    if nm_l in rejected_filenames:
        return True
    if any(f"/{rd}/" in f"/{rel_l}/" for rd in rejected_runs):
        return True
    for ftag in rejected_fig_nums:
        if re.match(rf"^{re.escape(ftag)}(?:[a-z]?[_\-\.]|$)", nm_l):
            return True
    return False


# ---------------------------------------------------------------------------
# Human-AI Collaborative Deliverable Graph Loaders (`file_decisions`, `project_entries`, `knowledge_edges`)
# ---------------------------------------------------------------------------


def _classify_decision_action(dec: dict[str, Any] | None) -> str | None:
    """Classify a `file_decisions` payload into `hidden_from_kr` | `rejected` | `pinned` | None."""
    if not dec:
        return None
    rev = str(dec.get("review_state") or "").strip().lower()
    adopt = str(dec.get("adoption_state") or "").strip().lower()
    if rev == "hidden_from_kr" or adopt == "hidden_from_kr":
        return "hidden_from_kr"
    if rev in _REJECT_REVIEW_STATES or adopt in _REJECT_ADOPTION_STATES:
        return "rejected"
    if rev in _PIN_REVIEW_STATES or adopt in _PIN_ADOPTION_STATES:
        return "pinned"
    return None


def _load_file_decisions_graph(
    conn: sqlite3.Connection,
    scope_pids: list[str],
    user_decision_map: dict[str, dict[str, Any]] | None,
) -> tuple[dict[str, tuple[str, dict[str, Any]]], set[str]]:
    """Resolve effective per-file decisions under strict `human > agent` authority.

    Returns `(resolved_decisions, pinned_fids)` where `resolved_decisions[fid] = (status, record)`
    and `status` is one of:
      `human_pinned`, `human_hidden`, `human_rejected`, `agent_pinned`, `agent_hidden`, `agent_rejected`.
    """
    human_by_fid: dict[str, dict[str, Any]] = {}
    agent_by_fid: dict[str, dict[str, Any]] = {}

    if scope_pids:
        scope_set = set(scope_pids)
        try:
            # `file_decisions` is small (curated human/agent overrides); scan it directly and PK-check `files.project_id`
            d_rows = conn.execute(
                """
                SELECT file_id, review_state, adoption_state, note, decided_at,
                       COALESCE(NULLIF(source, ''), 'user') AS source
                FROM file_decisions
                ORDER BY id ASC;
                """
            ).fetchall()
            if d_rows:
                dec_fids = list(dict.fromkeys(str(r["file_id"]) for r in d_rows))
                fid_to_pid: dict[str, str] = {}
                for idx in range(0, len(dec_fids), 300):
                    chunk = dec_fids[idx : idx + 300]
                    ph_d = ",".join("?" for _ in chunk)
                    for fr in conn.execute(
                        f"SELECT id, project_id FROM files WHERE id IN ({ph_d});",
                        chunk,
                    ).fetchall():
                        fid_to_pid[str(fr["id"])] = str(fr["project_id"] or "")
                for r in d_rows:
                    fid = str(r["file_id"])
                    if fid_to_pid.get(fid) not in scope_set:
                        continue
                    src = str(r["source"] or "user").strip().lower()
                    rec = {
                        "review_state": str(r["review_state"] or ""),
                        "adoption_state": str(r["adoption_state"] or ""),
                        "note": str(r["note"] or ""),
                        "source": src,
                    }
                    if src in ("user", "human"):
                        human_by_fid[fid] = rec
                    elif src == "agent":
                        agent_by_fid[fid] = rec
        except sqlite3.OperationalError:
            pass

    # Overlay any caller-supplied `user_decision_map` entries — strictly scoped to `scope_pids` (defense-in-depth!)
    if user_decision_map:
        scope_set = set(scope_pids) if scope_pids else set()
        caller_fids = [str(fid) for fid, udec in user_decision_map.items() if udec]
        caller_fid_to_pid: dict[str, str] = {}
        if scope_set and caller_fids:
            for idx in range(0, len(caller_fids), 300):
                chunk = caller_fids[idx : idx + 300]
                ph_cd = ",".join("?" for _ in chunk)
                try:
                    for fr in conn.execute(
                        f"SELECT id, project_id FROM files WHERE id IN ({ph_cd});",
                        chunk,
                    ).fetchall():
                        caller_fid_to_pid[str(fr["id"])] = str(fr["project_id"] or "")
                except sqlite3.OperationalError:
                    break
        for fid, udec in user_decision_map.items():
            if not udec:
                continue
            fid_s = str(fid)
            if scope_set and caller_fid_to_pid.get(fid_s) not in scope_set:
                continue
            src = str(udec.get("source") or "user").strip().lower()
            rec = {
                "review_state": str(udec.get("review_state") or ""),
                "adoption_state": str(udec.get("adoption_state") or ""),
                "note": str(udec.get("note") or ""),
                "source": src,
            }
            if src == "agent":
                agent_by_fid[fid_s] = rec
            else:
                human_by_fid[fid_s] = rec

    resolved: dict[str, tuple[str, dict[str, Any]]] = {}
    pinned_fids: set[str] = set()
    all_fids = set(human_by_fid.keys()) | set(agent_by_fid.keys())
    for fid in all_fids:
        h_rec = human_by_fid.get(fid)
        h_act = _classify_decision_action(h_rec)
        if h_act is not None and h_rec is not None:
            if h_act == "hidden_from_kr":
                resolved[fid] = ("human_hidden", h_rec)
            elif h_act == "rejected":
                resolved[fid] = ("human_rejected", h_rec)
            elif h_act == "pinned":
                resolved[fid] = ("human_pinned", h_rec)
                pinned_fids.add(fid)
            continue

        a_rec = agent_by_fid.get(fid)
        a_act = _classify_decision_action(a_rec)
        if a_act is not None and a_rec is not None:
            if a_act == "hidden_from_kr":
                resolved[fid] = ("agent_hidden", a_rec)
            elif a_act == "rejected":
                resolved[fid] = ("agent_rejected", a_rec)
            elif a_act == "pinned":
                resolved[fid] = ("agent_pinned", a_rec)
                pinned_fids.add(fid)

    return resolved, pinned_fids


def _load_project_entries_graph(
    conn: sqlite3.Connection,
    project_id: str,
    scope_pids: list[str],
) -> dict[str, Any]:
    """Load persisted `project_entries` authority graph when table exists (graceful zero-cost no-op if absent)."""
    empty: dict[str, Any] = {
        "has_table": False,
        "archived_fids": set(),
        "excluded_fids": set(),
        "file_to_entry": {},
        "entry_rep_fids": set(),
        "active_entries": [],
    }
    try:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_entries';"
        ).fetchone()
    except sqlite3.OperationalError:
        return empty
    if tbl is None:
        return empty

    query_pids = list(dict.fromkeys([project_id, *scope_pids]))
    ph = ",".join("?" for _ in query_pids)
    try:
        rows = conn.execute(
            f"""
            SELECT id, project_id, entry_key, title, summary, kind, origin,
                   is_pinned, is_verified, is_archived, representative_file_id,
                   member_file_ids_json, excluded_file_ids_json, human_note, sort_order
            FROM project_entries
            WHERE project_id IN ({ph})
            ORDER BY
                CASE origin WHEN 'human' THEN 0 WHEN 'agent' THEN 1 ELSE 2 END ASC,
                is_pinned DESC,
                is_verified DESC,
                sort_order ASC;
            """,
            query_pids,
        ).fetchall()
    except sqlite3.OperationalError:
        return empty

    origin_rank = {"human": 0, "agent": 1, "auto": 2}
    archived_raw_fids: set[str] = set()
    active_curated_fids: set[str] = set()
    excluded_raw_fids: set[str] = set()
    file_to_entry: dict[str, dict[str, Any]] = {}
    entry_rep_fids: set[str] = set()
    active_entries: list[dict[str, Any]] = []

    for er in rows:
        eid = str(er["id"])
        etitle = str(er["title"] or er["entry_key"] or eid).strip()
        eorigin = str(er["origin"] or "auto").strip().lower()
        if eorigin not in origin_rank:
            eorigin = "auto"
        is_pinned = bool(int(er["is_pinned"] or 0))
        is_verified = bool(int(er["is_verified"] or 0))
        is_archived = bool(int(er["is_archived"] or 0))
        rep_fid = str(er["representative_file_id"] or "").strip()
        member_fids = _safe_json_str_list(er["member_file_ids_json"])
        excl_fids = _safe_json_str_list(er["excluded_file_ids_json"])
        human_note = str(er["human_note"] or "").strip()

        all_entry_fids = list(dict.fromkeys(([rep_fid] if rep_fid else []) + member_fids))

        if is_archived:
            archived_raw_fids.update(all_entry_fids)
            continue

        if eorigin in ("human", "agent"):
            active_curated_fids.update(all_entry_fids)
            excluded_raw_fids.update(excl_fids)

        if rep_fid and (is_pinned or is_verified or eorigin in ("human", "agent")):
            entry_rep_fids.add(rep_fid)
        elif (is_pinned or is_verified) and member_fids:
            entry_rep_fids.update(member_fids[:4])

        ent_meta = {
            "entry_id": eid,
            "entry_title": etitle,
            "origin": eorigin,
            "is_pinned": is_pinned,
            "is_verified": is_verified,
            "representative_file_id": rep_fid or None,
            "member_file_ids": member_fids,
            "human_note": human_note,
            "kind": str(er["kind"] or "deliverable"),
            "sort_order": int(er["sort_order"] or 0),
        }
        active_entries.append(ent_meta)

        for fid in all_entry_fids:
            is_rep = bool(rep_fid and fid == rep_fid)
            new_prio = (origin_rank[eorigin], 0 if is_rep else 1, 0 if is_pinned else 1, 0 if is_verified else 1)
            prev = file_to_entry.get(fid)
            if prev is None or new_prio < prev["_prio"]:
                file_to_entry[fid] = {
                    "entry_id": eid,
                    "entry_title": etitle,
                    "origin": eorigin,
                    "is_pinned": is_pinned,
                    "is_verified": is_verified,
                    "is_representative": is_rep,
                    "human_note": human_note,
                    "kind": ent_meta["kind"],
                    "_prio": new_prio,
                }

    # If a file is explicitly claimed by an active curated entry, it is NOT blocked by an older archived entry
    archived_fids = archived_raw_fids - active_curated_fids
    excluded_fids = excluded_raw_fids - active_curated_fids
    return {
        "has_table": True,
        "archived_fids": archived_fids,
        "excluded_fids": excluded_fids,
        "file_to_entry": file_to_entry,
        "entry_rep_fids": entry_rep_fids,
        "active_entries": active_entries,
    }


def _load_lineage_and_graph_signals(
    conn: sqlite3.Connection,
    scope_pids: list[str],
    candidate_fids: list[str],
) -> tuple[set[str], dict[str, str], dict[str, int], set[str]]:
    """Load `artifact_lineage` clusters, `knowledge_edges` discussion counts, and `papers` external PDF names."""
    lineage_older_fids: set[str] = set()
    file_to_lineage: dict[str, str] = {}
    conv_discuss_deg: dict[str, int] = {}
    indexed_paper_basenames: set[str] = set()

    if candidate_fids:
        for idx in range(0, len(candidate_fids), 200):
            chunk = candidate_fids[idx : idx + 200]
            ph_c = ",".join("?" for _ in chunk)
            try:
                for lr in conn.execute(
                    f"""
                    SELECT cluster_key, older_file_id, newer_file_id, relation
                    FROM artifact_lineage
                    WHERE invalid_at IS NULL
                      AND relation IN ('supersedes', 'version_of', 'duplicate_of')
                      AND (older_file_id IN ({ph_c}) OR newer_file_id IN ({ph_c}));
                    """,
                    [*chunk, *chunk],
                ).fetchall():
                    ck = str(lr["cluster_key"] or "").strip()
                    ofid = str(lr["older_file_id"])
                    nfid = str(lr["newer_file_id"])
                    if str(lr["relation"] or "") in ("supersedes", "version_of"):
                        lineage_older_fids.add(ofid)
                    if ck:
                        file_to_lineage[ofid] = ck
                        file_to_lineage[nfid] = ck
            except sqlite3.OperationalError:
                break
            try:
                for kr in conn.execute(
                    f"""
                    SELECT target_id, COUNT(DISTINCT source_id) AS deg
                    FROM knowledge_edges
                    WHERE target_kind = 'file'
                      AND edge_type = 'discusses'
                      AND invalid_at IS NULL
                      AND target_id IN ({ph_c})
                    GROUP BY target_id;
                    """,
                    chunk,
                ).fetchall():
                    conv_discuss_deg[str(kr["target_id"])] = int(kr["deg"] or 0)
            except sqlite3.OperationalError:
                break

    try:
        for pr in conn.execute("SELECT pdf_path FROM papers WHERE COALESCE(pdf_path, '') != '';").fetchall():
            pp = str(pr["pdf_path"] or "").strip()
            if pp:
                indexed_paper_basenames.add(Path(pp).name.lower())
    except sqlite3.OperationalError:
        pass

    return lineage_older_fids, file_to_lineage, conv_discuss_deg, indexed_paper_basenames


def _load_registered_web_apps(
    conn: sqlite3.Connection,
    scope_pids: list[str],
) -> tuple[set[str], set[tuple[str, str]]]:
    """Load non-missing, non-hidden interactive `web_apps` registered for `scope_pids`.

    Returns `(webapp_file_ids, webapp_pid_names)` where `webapp_pid_names` holds `(project_id, name_lower)`.
    """
    fids: set[str] = set()
    pid_names: set[tuple[str, str]] = set()
    if not scope_pids:
        return fids, pid_names
    ph = ",".join("?" for _ in scope_pids)
    try:
        rows = conn.execute(
            f"""
            SELECT w.file_id, w.project_id, w.name, w.rel_path, COALESCE(o.is_hidden, 0) AS is_hidden
            FROM web_apps w
            LEFT JOIN web_app_overrides o ON o.app_id = w.id
            WHERE w.project_id IN ({ph})
              AND COALESCE(w.is_missing, 0) = 0
              AND COALESCE(o.is_hidden, 0) = 0;
            """,
            scope_pids,
        ).fetchall()
    except sqlite3.OperationalError:
        try:
            rows = conn.execute(
                f"""
                SELECT file_id, project_id, name, rel_path, 0 AS is_hidden
                FROM web_apps
                WHERE project_id IN ({ph}) AND COALESCE(is_missing, 0) = 0;
                """,
                scope_pids,
            ).fetchall()
        except sqlite3.OperationalError:
            return fids, pid_names

    for r in rows:
        rel_l = "/" + str(_rget(r, "rel_path", "") or "").replace("\\", "/").strip("/").lower() + "/"
        if _HIDDEN_DOT_DIR_RE.search(rel_l) or _HARD_BLOCK_PATH_RE.search(rel_l) or any(
            seg in rel_l for seg in _PROCESS_AND_ARCHIVE_DIR_SEGMENTS
        ):
            continue
        fid = str(_rget(r, "file_id", "") or "").strip()
        pid = str(_rget(r, "project_id", "") or "").strip()
        nm_l = str(_rget(r, "name", "") or "").strip().lower()
        if fid:
            fids.add(fid)
        if pid and nm_l:
            pid_names.add((pid, nm_l))
    return fids, pid_names


def _load_project_roots(conn: sqlite3.Connection, scope_pids: list[str]) -> dict[str, tuple[str, ...]]:
    by_pid: dict[str, list[str]] = {pid: [] for pid in scope_pids}
    if not scope_pids:
        return {}
    ph = ",".join("?" for _ in scope_pids)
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


def _resolve_deterministic_entry_link(
    *,
    project_id: str,
    is_umbrella: bool,
    row: Any,
    roots_by_pid: dict[str, tuple[str, ...]],
) -> tuple[str, str]:
    """Deterministic auto entry `(entry_id, entry_title)` matching `project_entries` keying when unpersisted."""
    pid_f = str(_rget(row, "project_id", "") or project_id)
    name_s = str(_rget(row, "name", "") or "")
    rel_norm = str(_rget(row, "rel_path", "") or "").replace("\\", "/").strip("/")
    parent_norm = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
    parent_l = parent_norm.lower()
    pid_roots = roots_by_pid.get(pid_f) or roots_by_pid.get(project_id) or ()

    sub_segs: list[str] = []
    matched_root = False
    for rt in pid_roots:
        rt_l = rt.lower()
        if parent_l == rt_l or parent_l.startswith(rt_l + "/"):
            matched_root = True
            rem_dir = parent_norm[len(rt) :].strip("/")
            sub_segs = [s for s in rem_dir.split("/") if s]
            break
    if not matched_root and parent_norm:
        sub_segs = [s for s in parent_norm.split("/") if s]

    if sub_segs and sub_segs[0].lower() not in _PROCESS_DIR_NAMES:
        top_sub = sub_segs[0].strip()
        ck = f"ws:{pid_f}:{top_sub.lower()}" if is_umbrella else f"ws:{top_sub.lower()}"
        title = top_sub
    else:
        raw_stem = _RE_PAREN_NUM_TAIL.sub("", Path(name_s).stem).strip(" _-.") or Path(name_s).stem or name_s
        ek = normalize_deliverable_stem_family(name_s) or raw_stem.lower()
        ck = f"entity:{pid_f}:{ek}" if is_umbrella else f"entity:{ek}"
        title = raw_stem

    ent_id = f"ent-{make_stable_id('entry', project_id, ck, length=14)}"
    return ent_id, title


# ---------------------------------------------------------------------------
# Main Key-Results & Hero Resolution Engine
# ---------------------------------------------------------------------------


def compute_authoritative_key_results(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    scope_pids: list[str],
    scope_sql: str,
    scope_params: list[Any],
    branches_out: list[dict[str, Any]],
    user_decision_map: dict[str, dict[str, Any]],
    media_id_by_fid: dict[str, str],
    slide_cnt_by_fid: dict[str, int],
    max_results: int = 5,
    confirmed_only: bool = False,
    now_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Compute authoritative backend `key_results` + `key_results_mode` (`confirmed_only` | `evidence_candidates`)."""
    ref_now = now_utc or datetime.now(timezone.utc)
    cutoff_14d_iso = (ref_now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_14d_ns = int((ref_now - timedelta(days=14)).timestamp() * 1e9)
    cutoff_30d_iso = (ref_now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    is_umbrella_scope = len(scope_pids) > 1
    is_library_project = (
        project_id in ("reference-literature-library", "static-textbooks-library")
        or "literature-library" in project_id
        or "textbook" in project_id
    )
    project_domain = "research"
    try:
        dom_row = conn.execute("SELECT domain FROM projects WHERE id = ?;", (project_id,)).fetchone()
        if dom_row and dom_row["domain"]:
            project_domain = str(dom_row["domain"]).strip().lower()
    except sqlite3.OperationalError:
        pass
    allow_markdown_docs = project_domain in ("general", "infra")
    eligible_exts = (KEY_RESULT_VISUAL_EXTS | _GENERAL_DOC_EXTS) if allow_markdown_docs else KEY_RESULT_VISUAL_EXTS

    # 1. Load Human-AI Collaborative Graph overlays (`file_decisions` + `project_entries` + `web_apps`)
    decisions_resolved, pinned_decision_fids = _load_file_decisions_graph(conn, scope_pids, user_decision_map)
    entries_graph = _load_project_entries_graph(conn, project_id, scope_pids)
    webapp_fids, webapp_pid_names = _load_registered_web_apps(conn, scope_pids)
    archived_fids: set[str] = entries_graph["archived_fids"]
    entry_excluded_fids: set[str] = entries_graph["excluded_fids"]
    file_to_entry: dict[str, dict[str, Any]] = entries_graph["file_to_entry"]
    entry_rep_fids: set[str] = entries_graph["entry_rep_fids"]

    _FILE_SELECT_COLS = """
        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
        size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
        modality, verification_tier, verify_weight, is_canonical, is_regenerable,
        one_line_abstract, '' AS extracted_text_preview,
        page_count, metadata_json, origin, review_state, version_state, adoption_state,
        deliverable_role
    """

    # 2. Fast index-backed canonical pool (`idx_files_project`) + recency slice + explicit pinned/entry PK pulls
    pool_rows = list(
        conn.execute(
            f"""
            SELECT {_FILE_SELECT_COLS}
            FROM files
            WHERE ({scope_sql}) AND is_excluded = 0 AND is_canonical = 1
            ORDER BY
                CASE
                    WHEN COALESCE(review_state, '') IN ('verified', 'approved') AND COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 0
                    WHEN COALESCE(review_state, '') IN ('verified', 'approved') THEN 1
                    WHEN COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 2
                    ELSE 3
                END ASC,
                COALESCE(is_regenerable, 0) ASC,
                verify_weight DESC,
                mtime_ns DESC
            LIMIT 260;
            """,
            scope_params,
        ).fetchall()
    )
    pool_by_id: dict[str, sqlite3.Row] = {str(r["id"]): r for r in pool_rows}

    # Guarantee newly added (<=30d) canonical visual deliverables AND recent (<=14d) substantive simulation
    # visualizers (.html) / curated result figures (.png/.pdf/.svg) are never dropped on mega/umbrella projects!
    try:
        recent_canon_rows = conn.execute(
            f"""
            SELECT {_FILE_SELECT_COLS}
            FROM files
            WHERE ({scope_sql}) AND is_excluded = 0 AND is_canonical = 1
              AND COALESCE(is_regenerable, 0) = 0
              AND NULLIF(mtime_iso, '') >= ?
            ORDER BY mtime_iso DESC, mtime_ns DESC
            LIMIT 40;
            """,
            [*scope_params, cutoff_30d_iso],
        ).fetchall()
        for rr in recent_canon_rows:
            rfid = str(rr["id"])
            if rfid not in pool_by_id:
                pool_by_id[rfid] = rr
                pool_rows.append(rr)
    except sqlite3.OperationalError:
        pass

    # Fast index-backed `idx_files_ext_mtime` slice for recent <=14d visualizers & curated simulation figures
    if not allow_markdown_docs:
        try:
            recent_sim_rows = conn.execute(
                f"""
                SELECT {_FILE_SELECT_COLS}
                FROM files
                WHERE ext IN ('.html', '.htm', '.png', '.pdf', '.svg')
                  AND mtime_ns >= ?
                  AND ({scope_sql}) AND is_excluded = 0
                  AND COALESCE(origin, '') = 'simulation'
                  AND COALESCE(deliverable_role, '') NOT IN ('ai_process_junk', 'vendored_env')
                  AND COALESCE(archetype, '') NOT IN ('qa_render', 'ai_dump')
                ORDER BY CASE WHEN ext IN ('.html', '.htm') THEN 0 ELSE 1 END ASC, mtime_ns DESC
                LIMIT 24;
                """,
                [cutoff_14d_ns, *scope_params],
            ).fetchall()
            for rsr in recent_sim_rows:
                rfid = str(rsr["id"])
                if rfid not in pool_by_id:
                    pool_by_id[rfid] = rsr
                    pool_rows.append(rsr)
        except sqlite3.OperationalError:
            pass

    # Also pull any registered `web_apps` files (by file_id or (project_id, name)) directly via PK/index — strictly scoped!
    missing_wa_fids = [fid for fid in webapp_fids if fid and fid not in pool_by_id]
    if missing_wa_fids:
        ph_wa = ",".join("?" for _ in missing_wa_fids[:40])
        try:
            for wr in conn.execute(
                f"SELECT {_FILE_SELECT_COLS} FROM files WHERE id IN ({ph_wa}) AND ({scope_sql}) AND is_excluded = 0;",
                [*missing_wa_fids[:40], *scope_params],
            ).fetchall():
                wfid = str(wr["id"])
                if wfid not in pool_by_id:
                    pool_by_id[wfid] = wr
                    pool_rows.append(wr)
        except sqlite3.OperationalError:
            pass
    if webapp_pid_names:
        existing_pn = {(str(_rget(r, "project_id", "") or ""), str(_rget(r, "name", "") or "").lower()) for r in pool_rows}
        missing_wa_names = list({nm for pid_w, nm in webapp_pid_names if (pid_w, nm) not in existing_pn})[:16]
        if missing_wa_names:
            ph_wn = ",".join("?" for _ in missing_wa_names)
            try:
                for wr in conn.execute(
                    f"""
                    SELECT {_FILE_SELECT_COLS}
                    FROM files
                    WHERE ({scope_sql}) AND is_excluded = 0 AND LOWER(name) IN ({ph_wn})
                    ORDER BY mtime_ns DESC
                    LIMIT 24;
                    """,
                    [*scope_params, *missing_wa_names],
                ).fetchall():
                    wfid = str(wr["id"])
                    if wfid not in pool_by_id:
                        pool_by_id[wfid] = wr
                        pool_rows.append(wr)
            except sqlite3.OperationalError:
                pass

    # For general/infra repos, ALWAYS ensure repo-root and top-level `docs/*.md` files enter the pool
    # even when nested `sources/*/` already fills canonical slots or `docs/*.md` has `is_canonical = 0`.
    if allow_markdown_docs:
        try:
            root_doc_rows = conn.execute(
                f"""
                SELECT {_FILE_SELECT_COLS}
                FROM files
                WHERE ({scope_sql}) AND is_excluded = 0
                  AND COALESCE(is_regenerable, 0) = 0
                  AND LOWER(ext) IN ('.md', '.markdown')
                  AND (parent_dir = '' OR LOWER(parent_dir) = 'docs' OR LOWER(rel_path) LIKE 'docs/%')
                ORDER BY CASE WHEN parent_dir = '' THEN 0 ELSE 1 END ASC, mtime_ns DESC
                LIMIT 32;
                """,
                scope_params,
            ).fetchall()
            for rdr in root_doc_rows:
                rfid = str(rdr["id"])
                if rfid not in pool_by_id:
                    pool_by_id[rfid] = rdr
                    pool_rows.append(rdr)
        except sqlite3.OperationalError:
            pass

    # If canonical visual/doc pool is sparse (< 16 eligible deliverables), supplement with non-canonical visual/doc files
    canon_visual_cnt = sum(
        1
        for r in pool_rows
        if normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or "")) in eligible_exts
    )
    if canon_visual_cnt < 16:
        extra_doc_sql = (
            "OR LOWER(ext) IN ('.pdf', '.pptx', '.html', '.htm', '.docx', '.md', '.markdown')"
            if allow_markdown_docs
            else "OR LOWER(ext) IN ('.pdf', '.pptx', '.html', '.htm', '.docx')"
        )
        try:
            supp_rows = conn.execute(
                f"""
                SELECT {_FILE_SELECT_COLS}
                FROM files
                WHERE ({scope_sql}) AND is_excluded = 0 AND is_canonical = 0
                  AND COALESCE(is_regenerable, 0) = 0
                  AND (
                      COALESCE(review_state, '') IN ('verified', 'approved')
                      OR COALESCE(adoption_state, '') IN ('submitted', 'published', 'adopted')
                      {extra_doc_sql}
                  )
                ORDER BY verify_weight DESC, mtime_ns DESC
                LIMIT 64;
                """,
                scope_params,
            ).fetchall()
            for sr in supp_rows:
                sfid = str(sr["id"])
                if sfid not in pool_by_id:
                    pool_by_id[sfid] = sr
                    pool_rows.append(sr)
        except sqlite3.OperationalError:
            pass

    # Pull any explicitly pinned `file_decisions` or active `project_entries` representative files via PK — strictly scoped!
    must_fetch_fids = [fid for fid in (pinned_decision_fids | entry_rep_fids) if fid and fid not in pool_by_id]
    for idx in range(0, len(must_fetch_fids), 200):
        chunk = must_fetch_fids[idx : idx + 200]
        ph_c = ",".join("?" for _ in chunk)
        try:
            for pr in conn.execute(
                f"SELECT {_FILE_SELECT_COLS} FROM files WHERE id IN ({ph_c}) AND ({scope_sql}) AND is_excluded = 0;",
                [*chunk, *scope_params],
            ).fetchall():
                pfid = str(pr["id"])
                if pfid not in pool_by_id:
                    pool_by_id[pfid] = pr
                    pool_rows.append(pr)
        except sqlite3.OperationalError:
            break

    # Resolve visual fallback representative for curated entries whose primary representative_file_id is non-visual
    # (NEVER fallback if the entry's representative_file_id was explicitly visual junk/regenerable!)
    fallback_entry_rep_fids: dict[str, dict[str, Any]] = {}
    for ent_meta in entries_graph["active_entries"]:
        if not (ent_meta["is_pinned"] or ent_meta["is_verified"]):
            continue
        rep_id = ent_meta["representative_file_id"]
        rep_row = pool_by_id.get(rep_id) if rep_id else None
        rep_is_visual = False
        if rep_row is not None:
            rep_ext = normalize_ext(str(_rget(rep_row, "ext", "") or ""), str(_rget(rep_row, "name", "") or ""))
            rep_is_visual = rep_ext in eligible_exts
        if rep_id and rep_is_visual:
            continue
        for mfid in ent_meta["member_file_ids"]:
            mrow = pool_by_id.get(mfid)
            if mrow is None:
                continue
            mext = normalize_ext(str(_rget(mrow, "ext", "") or ""), str(_rget(mrow, "name", "") or ""))
            if mext in eligible_exts and not is_hard_blocked_key_result(
                str(mrow["name"] or ""),
                str(mrow["rel_path"] or ""),
                mext,
                mrow,
                allow_markdown_docs=allow_markdown_docs,
            ):
                fallback_entry_rep_fids[mfid] = {
                    "entry_id": ent_meta["entry_id"],
                    "entry_title": ent_meta["entry_title"],
                    "origin": ent_meta["origin"],
                    "is_pinned": ent_meta["is_pinned"],
                    "is_verified": ent_meta["is_verified"],
                    "is_representative": True,
                    "human_note": ent_meta["human_note"],
                    "kind": ent_meta["kind"],
                }
                break

    # 3. Map file_id / subproject_id -> branch_id so every KeyResultItem binds cleanly to its source branch
    branch_by_fid: dict[str, str] = {}
    branch_by_subpid: dict[str, str] = {}
    for b in branches_out:
        bid = str(b["branch_id"])
        spid = str(b.get("subproject_id") or "")
        if spid and spid not in branch_by_subpid:
            branch_by_subpid[spid] = bid
        for fc in b.get("face_up_cards") or []:
            branch_by_fid[str(fc["file_id"])] = bid
        for st in b.get("data_suites") or []:
            for pp in st.get("paired_plot_files") or []:
                branch_by_fid.setdefault(str(pp["file_id"]), bid)

    default_branch_id = str(branches_out[0]["branch_id"]) if branches_out else f"br-{project_id}-trunk"

    # 4. Structural & Graph provenance detectors
    promoted_fids, shadowed_deep_fids = _detect_root_promoted_files(pool_rows)
    superseded_run_fids = _detect_superseded_numbered_runs(pool_rows)
    superseded_ver_fids = _detect_superseded_version_stems(pool_rows)
    cited_map = _extract_report_citations(
        conn,
        pool_rows,
        superseded_run_fids,
        max_reports=10 if canon_visual_cnt < 6 else 6,
    )
    rej_figs, rej_runs, rej_names = _detect_conversation_rejected_patterns(conn, scope_pids)

    # Pull any report-cited figure missing from pool_rows (broaden cap when canonical visual pool is sparse)
    if cited_map:
        existing_names = {str(r["name"] or "").lower() for r in pool_rows}
        cited_cap = 28 if canon_visual_cnt < 6 else 12
        missing_cited = [nm for nm in cited_map.keys() if nm not in existing_names][:cited_cap]
        if missing_cited:
            ph_mc = ",".join("?" for _ in missing_cited)
            try:
                extra_rows = conn.execute(
                    f"""
                    SELECT {_FILE_SELECT_COLS}
                    FROM files
                    WHERE ({scope_sql}) AND is_excluded = 0 AND LOWER(name) IN ({ph_mc})
                    ORDER BY mtime_ns DESC
                    LIMIT 40;
                    """,
                    [*scope_params, *missing_cited],
                ).fetchall()
                for er in extra_rows:
                    efid = str(er["id"])
                    if efid not in pool_by_id:
                        pool_by_id[efid] = er
                        pool_rows.append(er)
                if extra_rows:
                    superseded_run_fids |= _detect_superseded_numbered_runs(extra_rows)
            except sqlite3.OperationalError:
                pass

    lineage_older_fids, file_to_lineage, conv_discuss_deg, indexed_paper_basenames = _load_lineage_and_graph_signals(
        conn, scope_pids, list(pool_by_id.keys())
    )
    roots_by_pid = _load_project_roots(conn, scope_pids)

    def _resolve_branch_id(r: sqlite3.Row) -> str:
        fid = str(r["id"])
        if fid in branch_by_fid:
            return branch_by_fid[fid]
        pid_r = str(_rget(r, "project_id", "") or "")
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or ""))
        if is_umbrella_scope and pid_r in branch_by_subpid:
            return branch_by_subpid[pid_r]
        if ext_l in (".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".webp", ".emd", ".ai", ".psd"):
            vis_b = next(
                (b["branch_id"] for b in branches_out if "图" in b.get("label", "") or "显微" in b.get("label", "") or "设计" in b.get("label", "")),
                None,
            )
            if vis_b:
                return str(vis_b)
        if ext_l in (".pdf", ".pptx", ".ppt", ".docx", ".doc", ".html", ".htm"):
            doc_b = next(
                (b["branch_id"] for b in branches_out if "定稿" in b.get("label", "") or "汇报" in b.get("label", "")),
                None,
            )
            if doc_b:
                return str(doc_b)
        return default_branch_id

    # Companion thumbnail lookup for vector/design sources (e.g. `.ai` paired with same-dir `.pdf`/`.png`/`.svg`)
    companion_thumb_by_dir_stem: dict[tuple[str, str], str] = {}
    has_design_files = any(
        normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or "")) in _DESIGN_DELIVERABLE_EXTS
        for r in pool_rows
    )
    if has_design_files:
        try:
            for cr in conn.execute(
                f"""
                SELECT id, parent_dir, name, ext
                FROM files
                WHERE ({scope_sql}) AND is_excluded = 0
                  AND LOWER(ext) IN ('.pdf', '.png', '.svg', '.jpg', '.jpeg', '.webp')
                ORDER BY CASE LOWER(ext) WHEN '.pdf' THEN 0 WHEN '.png' THEN 1 WHEN '.svg' THEN 2 ELSE 3 END ASC, mtime_ns DESC
                LIMIT 200;
                """,
                scope_params,
            ).fetchall():
                c_pdir = str(cr["parent_dir"] or "").replace("\\", "/").strip("/").lower()
                c_nm = str(cr["name"] or "")
                c_ext = normalize_ext(str(cr["ext"] or ""), c_nm)
                c_stem = Path(c_nm).stem.strip().lower()
                if c_stem and (c_pdir, c_stem) not in companion_thumb_by_dir_stem:
                    c_tu = make_file_thumb_url(str(cr["id"]), c_ext, fallback_name=c_nm, width=960)
                    if c_tu:
                        companion_thumb_by_dir_stem[(c_pdir, c_stem)] = c_tu
        except sqlite3.OperationalError:
            pass

    # 5. Evaluate & score every candidate under `human > agent > verified_entry > provenance > auto`
    scope_pid_set = set(scope_pids)
    scored_candidates: list[tuple[int, int, float, dict[str, Any]]] = []
    seen_fids: set[str] = set()

    for r in pool_rows:
        fid = str(r["id"])
        if fid in seen_fids:
            continue
        seen_fids.add(fid)
        row_pid = str(_rget(r, "project_id", "") or "")
        if scope_pid_set and row_pid and row_pid not in scope_pid_set:
            continue

        name = str(r["name"] or "")
        rel_path = str(r["rel_path"] or "")
        ext_s = str(r["ext"] or "")
        ext_l = normalize_ext(ext_s, name)
        if ext_l not in eligible_exts:
            continue
        if "%20" in rel_path:
            continue

        dec_entry = decisions_resolved.get(fid)
        dec_status = dec_entry[0] if dec_entry else None
        dec_rec = dec_entry[1] if dec_entry else None

        rev_state = str(_rget(r, "review_state", "") or "unreviewed").lower()
        adopt_state = str(_rget(r, "adoption_state", "") or "proposed").lower()
        vtier = str(_rget(r, "verification_tier", "") or "").lower()
        arch = str(_rget(r, "archetype", "") or "").lower()
        orig_l = str(_rget(r, "origin", "") or "").lower()
        is_reg = int(_rget(r, "is_regenerable", 0) or 0)
        deliv_role = str(_rget(r, "deliverable_role", "") or "").lower()
        nm_l = name.lower()
        stem_l = Path(nm_l).stem.strip()
        rel_l = "/" + rel_path.replace("\\", "/").strip("/").lower() + "/"
        pid_r = str(_rget(r, "project_id", "") or project_id)
        size_b = int(_rget(r, "size_bytes", 0) or 0)
        mtime_iso_norm = _iso_from_mtime(_rget(r, "mtime_iso"), mtime_ns=int(_rget(r, "mtime_ns", 0) or 0))

        # ABSOLUTE HARD BANISH GATES (non-overridable invariants!)
        # 1. Explicit human reject / non-destructive hide permanently banishes from Key Results
        if dec_status in ("human_rejected", "human_hidden"):
            continue
        # 2. Agent reject / hide banishes unless overridden by human pin
        if dec_status in ("agent_rejected", "agent_hidden"):
            continue
        # 3. Persisted `files` reject/hide state (unless explicitly human-pinned in `file_decisions`)
        meta_l = str(_rget(r, "metadata_json", "") or "").lower()
        if dec_status != "human_pinned" and (
            rev_state in _REJECT_REVIEW_STATES
            or adopt_state in _REJECT_ADOPTION_STATES
            or '"hidden_from_kr": true' in meta_l
            or '"rejected_noise": true' in meta_l
        ):
            continue
        # 4. Archived `project_entries` files can NEVER enter Key Results (unless human-pinned outside archive)
        if fid in archived_fids and dec_status != "human_pinned":
            continue
        # 5. `ai_process_junk` / `vendored_env` / `qa_render` / embedded Word objects / render-check dirs NEVER enter!
        is_general_human_md = bool(
            allow_markdown_docs
            and ext_l in _GENERAL_DOC_EXTS
            and is_reg == 0
            and orig_l != "agent"
            and deliv_role not in ("ai_process_junk", "vendored_env", "version_history")
        )
        if deliv_role in ("ai_process_junk", "vendored_env") or arch == "qa_render" or (arch == "ai_dump" and not is_general_human_md):
            continue
        if _EMBEDDED_OBJECT_NAME_RE.match(stem_l) or _HARD_BLOCK_PATH_RE.search(rel_l) or _HIDDEN_DOT_DIR_RE.search(rel_l):
            continue
        if any(seg in rel_l for seg in _PROCESS_AND_ARCHIVE_DIR_SEGMENTS):
            continue

        # Provenance-backed simulation deliverable checks (strictly scoped: NEVER unbacked regenerable/temp files!)
        citing_report = cited_map.get(nm_l)
        is_report_cited = bool(citing_report)
        is_registered_webapp = bool(
            ext_l in (".html", ".htm")
            and (fid in webapp_fids or (pid_r, nm_l) in webapp_pid_names)
            and vtier != "ai_draft"
            and size_b >= 4096
        )
        is_recent_14d_sim_deliverable = bool(
            orig_l == "simulation"
            and vtier != "ai_draft"
            and mtime_iso_norm >= cutoff_14d_iso
            and not _SIM_PREVIEW_NOISE_RE.search(nm_l)
            and (
                (ext_l in (".html", ".htm") and size_b >= 4096)
                or (ext_l in (".png", ".pdf", ".svg") and size_b >= 16384 and bool(_CURATED_SIM_FIGURE_RE.search(nm_l)))
            )
        )
        is_provenance_sim_deliverable = bool(
            orig_l == "simulation"
            and vtier != "ai_draft"
            and not _SIM_PREVIEW_NOISE_RE.search(nm_l)
            and (is_registered_webapp or is_recent_14d_sim_deliverable or is_report_cited)
        )

        # 6. Strict `regenerable` block UNLESS human-pinned OR provenance-verified simulation deliverable above
        if (vtier == "regenerable" or is_reg == 1) and dec_status != "human_pinned" and not is_provenance_sim_deliverable:
            continue

        # Entry membership & curation authority
        ent_info = fallback_entry_rep_fids.get(fid) or file_to_entry.get(fid)
        is_human_entry_promoted = bool(
            ent_info
            and ent_info["origin"] == "human"
            and ent_info["is_representative"]
            and (ent_info["is_pinned"] or ent_info["is_verified"])
        )
        is_agent_entry_promoted = bool(
            ent_info
            and ent_info["origin"] == "agent"
            and ent_info["is_representative"]
            and (ent_info["is_pinned"] or ent_info["is_verified"])
        )
        is_verified_auto_entry_promoted = bool(
            ent_info
            and ent_info["origin"] == "auto"
            and ent_info["is_representative"]
            and (ent_info["is_pinned"] or ent_info["is_verified"])
        )

        is_human_pinned = dec_status == "human_pinned"
        is_agent_pinned = dec_status == "agent_pinned"
        is_admin_receipt = bool(_ADMIN_RECEIPT_OR_FORM_RE.search(name)) and not is_human_pinned
        is_official_submission = bool(
            (adopt_state in ("submitted", "published") or deliv_role == "submitted_final")
            and not is_admin_receipt
            and rev_state not in _REJECT_REVIEW_STATES
            and adopt_state not in _REJECT_ADOPTION_STATES
            and not is_hard_blocked_key_result(
                name,
                rel_path,
                ext_l,
                r,
                check_privacy=False,
                allow_markdown_docs=allow_markdown_docs,
            )
        )
        is_confirmed = is_human_pinned or is_human_entry_promoted or is_official_submission

        # Strict non-confirmed hygiene & lineage gates
        if not is_confirmed:
            if not is_provenance_sim_deliverable and is_hard_blocked_key_result(
                name,
                rel_path,
                ext_l,
                r,
                check_privacy=False,
                allow_markdown_docs=allow_markdown_docs,
            ):
                continue
            if is_provenance_sim_deliverable and (_OS_COPY_OR_CONFLICT_RE.search(nm_l) or vtier in ("superseded", "ai_draft")):
                continue
            if fid in shadowed_deep_fids or fid in superseded_run_fids or fid in superseded_ver_fids:
                continue
            if fid in entry_excluded_fids and not (is_agent_pinned or is_agent_entry_promoted):
                continue
            if fid in lineage_older_fids and not (is_agent_pinned or is_agent_entry_promoted):
                continue
            if _is_flagged_by_conversation_rejection(name, rel_path, rej_figs, rej_runs, rej_names):
                continue

        thumb_u = make_file_thumb_url(fid, ext_l, fallback_name=name, width=960)
        if not thumb_u and ext_l in _DESIGN_DELIVERABLE_EXTS:
            d_pdir = (
                str(_rget(r, "parent_dir", "") or (rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""))
                .replace("\\", "/")
                .strip("/")
                .lower()
            )
            thumb_u = companion_thumb_by_dir_stem.get((d_pdir, stem_l)) or ""
        if not thumb_u and ext_l not in _GENERAL_DOC_EXTS and ext_l not in _DESIGN_DELIVERABLE_EXTS:
            continue
        thumb_u = thumb_u or ""

        is_root_promoted = fid in promoted_fids
        conv_deg = conv_discuss_deg.get(fid, 0)
        is_graph_discussed = conv_deg >= 1 and int(_rget(r, "is_canonical", 0) or 0) == 1
        decision_note = str(dec_rec.get("note") or "").strip() if dec_rec else ""
        entry_note = str(ent_info.get("human_note") or "").strip() if ent_info else ""
        eff_note = decision_note or entry_note

        # Clean external-reference gate (metadata + `papers` table + generic bibliographic PDF detector)
        is_bib_pdf = bool(
            ext_l == ".pdf"
            and (
                nm_l in indexed_paper_basenames
                or (_BIBLIOGRAPHIC_PDF_RE.search(nm_l) and not _OWN_DELIVERABLE_NOUN_RE.search(nm_l))
            )
        )
        is_ref_only = (
            (vtier == "reference" and not is_general_human_md)
            or orig_l == "external"
            or (
                deliv_role in ("reference_literature", "raw_experimental", "raw_simulation")
                and not is_provenance_sim_deliverable
                and not is_general_human_md
            )
            or is_bib_pdf
        )

        # Assign strict Authority Layer (`human > agent > verified_entry > provenance > auto`)
        if is_confirmed:
            authority_layer = "human"
            ev_tier = "confirmed"
            tier_rank = 0
            if is_human_pinned:
                sub_rank = 0
                if eff_note and ("导师" in eff_note or "老师" in eff_note):
                    ev_badge = "已与导师确认"
                else:
                    ev_badge = "已确认成果"
                ev_reason = eff_note or "已人工核定为关键成果"
            elif is_human_entry_promoted:
                sub_rank = 1
                ev_badge = "已置顶成果" if (ent_info and ent_info["is_pinned"]) else "已核定条目"
                ev_reason = eff_note or f"来自人工核定条目「{ent_info['entry_title']}」"
            else:
                sub_rank = 2
                ev_badge = "正式提交定稿"
                ev_reason = eff_note or "正式提交/核准定稿"
        else:
            if is_ref_only and not is_library_project and not (is_agent_pinned or is_agent_entry_promoted):
                continue

            if is_agent_pinned or is_agent_entry_promoted:
                authority_layer = "agent"
                ev_tier = "provenance_backed"
                tier_rank = 1
                sub_rank = 0 if is_agent_pinned else 1
                ev_badge = "AI 整理推荐"
                ev_reason = eff_note or (
                    f"AI 协同整理条目「{ent_info['entry_title']}」代表成果"
                    if ent_info
                    else "AI 协同核定为推荐成果"
                )
            elif is_verified_auto_entry_promoted:
                authority_layer = "verified_entry"
                ev_tier = "provenance_backed"
                tier_rank = 2
                sub_rank = 0
                ev_badge = "条目标定成果"
                ev_reason = eff_note or f"来自已核定条目「{ent_info['entry_title']}」"
            elif (
                is_root_promoted
                or is_report_cited
                or is_graph_discussed
                or is_registered_webapp
                or is_recent_14d_sim_deliverable
            ):
                authority_layer = "provenance"
                ev_tier = "provenance_backed"
                tier_rank = 3
                if is_root_promoted:
                    sub_rank = 0
                    ev_badge = "根目录精选"
                    ev_reason = "已从深层输出目录复制到课题根目录"
                elif is_registered_webapp and is_recent_14d_sim_deliverable:
                    sub_rank = 0
                    ev_badge = "近期交互可视化"
                    ev_reason = "近 14 天新增交互式可视化结果"
                elif is_report_cited:
                    sub_rank = 1
                    ev_badge = "报告引用"
                    ev_reason = f"正式报告《{citing_report}》直接引用"
                elif is_graph_discussed:
                    sub_rank = 2
                    ev_badge = "对话聚焦成果"
                    ev_reason = f"在 {conv_deg} 条项目对话中被直接讨论与引用"
                elif is_registered_webapp:
                    sub_rank = 2
                    ev_badge = "交互式可视化"
                    ev_reason = "已登记的项目交互式可视化页面"
                else:
                    sub_rank = 2
                    ev_badge = "近期模拟成果图"
                    ev_reason = "近 14 天最新计算输出主图"
            else:
                authority_layer = "auto"
                ev_tier = "auto_candidate"
                tier_rank = 4
                sub_rank = 2 if is_admin_receipt else 0
                ev_badge = "正式流程回执" if is_admin_receipt else "自动识别·待确认"
                ev_reason = (
                    "行政审批/提交回执（排在实质性科研成果之后）"
                    if is_admin_receipt
                    else "依据主线文档与出图自动识别，可一键确认或移出"
                )

        # Temporal metadata & smooth exponential recency boost
        t_fields = _compute_temporal_fields(
            _rget(r, "mtime_iso"),
            now_utc=ref_now,
            mtime_ns=int(_rget(r, "mtime_ns", 0) or 0),
        )
        days_ago = t_fields["days_ago"]
        recency_bonus = (
            7.0 * math.exp(-days_ago / 14.0) + 3.0 * math.exp(-days_ago / 90.0)
            if days_ago is not None
            else 0.0
        )

        # Balanced intra-tier scoring (modality fidelity + verify_weight + recency + graph provenance)
        is_formal_doc_name = bool(_FORMAL_DELIVERABLE_NAME_RE.search(nm_l))
        ext_bonus = 10.0
        if ext_l == ".pdf":
            ext_bonus = 20.0 if is_formal_doc_name else 15.0
        elif ext_l in (".docx", ".doc"):
            ext_bonus = 19.0 if is_formal_doc_name else 13.0
        elif ext_l in (".html", ".htm"):
            ext_bonus = 19.0
        elif ext_l in _DESIGN_DELIVERABLE_EXTS:
            ext_bonus = 19.5 if (deliv_role == "core_deliverable" or size_b >= 100_000) else 15.0
        elif ext_l in (".png", ".tif", ".tiff", ".svg", ".emd"):
            ext_bonus = 18.5 if (deliv_role == "curated_figure" or is_report_cited or is_graph_discussed) else 10.5
        elif ext_l in (".pptx", ".ppt"):
            ext_bonus = 14.5
        elif ext_l in _GENERAL_DOC_EXTS:
            rel_clean_l = rel_path.replace("\\", "/").strip("/").lower()
            rel_norm_l = "/" + rel_clean_l + "/"
            md_depth = rel_clean_l.count("/")
            in_nested_sources = "/sources/" in rel_norm_l or "/submodules/" in rel_norm_l or "/examples/" in rel_norm_l
            if in_nested_sources:
                ext_bonus = 9.5
            elif md_depth == 0:
                ext_bonus = 22.0 if _CORE_REPO_DOC_RE.match(nm_l) else 19.5
            elif rel_clean_l.startswith("docs/") or ("/docs/" in rel_norm_l and md_depth <= 2):
                ext_bonus = 18.5
            elif md_depth == 1 and _CORE_REPO_DOC_RE.match(nm_l):
                ext_bonus = 16.5
            else:
                ext_bonus = 11.5

        vw = float(_rget(r, "verify_weight", 0.5) or 0.5)
        if is_provenance_sim_deliverable:
            vw = max(vw, 0.84 if is_registered_webapp or is_recent_14d_sim_deliverable else 0.78)
        path_depth = rel_path.replace("\\", "/").strip("/").count("/")
        shallow_bonus = max(0.0, 1.5 - 0.25 * path_depth)
        graph_bonus = (
            (5.0 if is_root_promoted else 0.0)
            + (4.5 if is_report_cited else 0.0)
            + (5.5 if (is_registered_webapp and is_recent_14d_sim_deliverable) else (3.0 if is_registered_webapp else 0.0))
            + (min(5.0, 2.5 * math.log1p(conv_deg)) if conv_deg > 0 else 0.0)
            + (4.0 if (ent_info and ent_info["is_representative"]) else 0.0)
        )
        template_penalty = -6.5 if (_TEMPLATE_NAME_RE.search(nm_l) and not is_confirmed) else 0.0
        admin_penalty = -12.0 if is_admin_receipt else 0.0
        score = ext_bonus + vw * 10.0 + recency_bonus + graph_bonus + shallow_bonus + template_penalty + admin_penalty

        # Resolve semantic Entry linkage (persisted `project_entries` first, deterministic auto fallback)
        if ent_info:
            linked_entry_id = ent_info["entry_id"]
            linked_entry_title = ent_info["entry_title"]
            linked_entry_origin = ent_info["origin"]
        else:
            linked_entry_id, linked_entry_title = _resolve_deterministic_entry_link(
                project_id=project_id,
                is_umbrella=is_umbrella_scope,
                row=r,
                roots_by_pid=roots_by_pid,
            )
            linked_entry_origin = "auto"

        sha_dedup = str(_rget(r, "full_sha256", "") or _rget(r, "content_hash", "") or "").strip()
        dedup_sha = f"sha:{sha_dedup}" if len(sha_dedup) >= 16 else ""
        stem_family = normalize_deliverable_stem_family(name, ext_l)
        clean_sep_stem = _clean_stem_with_separators(name)
        pdir_norm = (
            str(_rget(r, "parent_dir", "") or rel_path.rsplit("/", 1)[0] if "/" in rel_path else "")
            .replace("\\", "/")
            .strip("/")
            .lower()
        )
        scnt = slide_cnt_by_fid.get(fid) or (
            int(r["page_count"]) if ext_l in (".pptx", ".ppt") and r["page_count"] else None
        )
        pcnt = int(r["page_count"]) if r["page_count"] is not None else scnt

        pdir_parts = [p for p in pdir_norm.split("/") if p and p not in ("plots", "figures", "outputs", "output", "reports", "pdf")]
        ws_bucket = (
            f"{pid_r}:{'/'.join(pdir_parts[-2:])}"
            if len(pdir_parts) >= 2
            else (f"{pid_r}:{pdir_parts[0]}" if pdir_parts else f"{pid_r}:{linked_entry_id}")
        )
        item = {
            "result_id": f"kr-{fid}",
            "file_id": fid,
            "media_id": media_id_by_fid.get(fid),
            "source_branch_id": _resolve_branch_id(r),
            "name": name,
            "rel_path": rel_path,
            "abs_path": str(_rget(r, "abs_path", "") or ""),
            "ext": ext_s,
            "size_bytes": int(_rget(r, "size_bytes", 0) or 0),
            "mtime_iso": t_fields["mtime_iso"],
            "date_ymd": t_fields["date_ymd"],
            "days_ago": t_fields["days_ago"],
            "is_recent_7d": t_fields["is_recent_7d"],
            "is_recent_30d": t_fields["is_recent_30d"],
            "human_summary": "",
            "thumb_url": thumb_u,
            "preview_kind": infer_preview_kind(ext_l, name),
            "page_count": pcnt,
            "slide_count": scnt,
            "deliverable_role": deliv_role,
            "role_badge": ev_badge if is_confirmed else "",
            "evidence_tier": ev_tier,
            "evidence_badge": ev_badge,
            "evidence_reason_zh": ev_reason,
            "authority_layer": authority_layer,
            "entry_id": linked_entry_id,
            "entry_title": linked_entry_title,
            "entry_origin": linked_entry_origin,
            "is_user_confirmed": bool(is_human_pinned or is_human_entry_promoted),
            "is_confirmed": is_confirmed,
            "decision_note": eff_note or None,
            "collapsed_duplicates": 0,
            "_raw_row": r,
            "_dedup_sha": dedup_sha,
            "_dedup_lineage": file_to_lineage.get(fid, ""),
            "_dedup_stem": stem_family,
            "_dedup_clean_sep": clean_sep_stem,
            "_dedup_pdir": pdir_norm,
            "_dedup_ext": ext_l,
            "_is_human_pinned": is_human_pinned,
            "_is_provenance_sim": is_provenance_sim_deliverable,
            "_workstream_bucket": ws_bucket,
        }
        scored_candidates.append((tier_rank, sub_rank, -score, item))

    # 6. Blended Tier Selection (no all-or-nothing cliff, strict epistemic honesty!)
    scored_candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    confirmed_pool = [x for x in scored_candidates if x[3]["evidence_tier"] == "confirmed"]
    tier2_pool = [x for x in scored_candidates if x[3]["evidence_tier"] == "provenance_backed"]

    if confirmed_only:
        chosen_pool = confirmed_pool
    elif confirmed_pool:
        # Tier-1 confirmed items always own the top slots; Tier-2 (agent / verified_entry / provenance)
        # fills remaining slots cleanly without ever mixing unvetted auto_candidates into a confirmed project.
        chosen_pool = [*confirmed_pool, *tier2_pool]
    else:
        chosen_pool = scored_candidates

    # 7. Multi-Key Deduplication + Workstream Diversity Spread (lazy summary hydration ONLY on picked Top-K!)
    unique_candidates: list[tuple[int, int, float, dict[str, Any]]] = []
    seen_sha: dict[str, int] = {}
    seen_lineage: dict[str, int] = {}
    seen_names: dict[str, int] = {}
    seen_stem_fam: dict[tuple[str, str], int] = {}
    accepted_meta: list[tuple[int, str, str, str, bool]] = []
    dedup_cap = max(max_results * 5, 28)

    for t_rank, s_rank, neg_score, item in chosen_pool:
        sha_k = str(item.pop("_dedup_sha", "") or "")
        lin_k = str(item.pop("_dedup_lineage", "") or "")
        stem_k = str(item.pop("_dedup_stem", "") or "")
        clean_sep = str(item.pop("_dedup_clean_sep", "") or "")
        pdir_k = str(item.pop("_dedup_pdir", "") or "")
        ext_item = str(item.get("_dedup_ext", "") or "")
        is_hp = bool(item.pop("_is_human_pinned", False))
        nm_key = str(item.get("name") or "").strip().lower()
        ext_fam = _ext_dedup_family(ext_item)
        stem_fam_key = (stem_k, ext_fam) if _has_meaningful_stem_length(stem_k) else None

        dup_owner_idx: int | None = None
        if sha_k and sha_k in seen_sha:
            dup_owner_idx = seen_sha[sha_k]
        elif nm_key and nm_key in seen_names:
            dup_owner_idx = seen_names[nm_key]
        elif lin_k and lin_k in seen_lineage and not is_hp:
            dup_owner_idx = seen_lineage[lin_k]
        elif stem_fam_key is not None and stem_fam_key in seen_stem_fam and not is_hp:
            dup_owner_idx = seen_stem_fam[stem_fam_key]
        elif not is_hp and clean_sep:
            for a_idx, a_clean, a_pdir, a_ext, _ in accepted_meta:
                if _is_same_dir_prefix_variant(
                    clean_sep,
                    a_clean,
                    parent_a=pdir_k,
                    parent_b=a_pdir,
                    ext_a=ext_item,
                    ext_b=a_ext,
                ) or _is_report_token_subset_variant(clean_sep, a_clean, ext_a=ext_item, ext_b=a_ext):
                    dup_owner_idx = a_idx
                    break

        if dup_owner_idx is not None:
            unique_candidates[dup_owner_idx][3]["collapsed_duplicates"] += 1
            continue

        cur_idx = len(unique_candidates)
        if sha_k:
            seen_sha[sha_k] = cur_idx
        if nm_key:
            seen_names[nm_key] = cur_idx
        if lin_k:
            seen_lineage[lin_k] = cur_idx
        if stem_fam_key is not None:
            seen_stem_fam[stem_fam_key] = cur_idx
        accepted_meta.append((cur_idx, clean_sep, pdir_k, ext_item, is_hp))
        unique_candidates.append((t_rank, s_rank, neg_score, item))
        if len(unique_candidates) >= dedup_cap:
            break

    # Step 7B: Diversity-aware selection + lazy privacy/summary hydration ONLY on picked Top-K (~5 rows!)
    results_out: list[dict[str, Any]] = []
    remaining = list(unique_candidates)
    bucket_counts: dict[str, int] = {}
    dir_counts: dict[str, int] = {}
    while remaining and len(results_out) < max_results:
        best_i = 0
        best_key: tuple[int, float] | None = None
        for idx_r, (t_r, s_r, neg_sc, it_r) in enumerate(remaining):
            base_sc = -neg_sc
            ws_b = str(it_r.get("_workstream_bucket") or "")
            p_dir = str(it_r.get("rel_path") or "").replace("\\", "/").rsplit("/", 1)[0].lower()
            div_pen = 0.0
            if t_r >= 1:
                div_pen = 5.0 * bucket_counts.get(ws_b, 0) + 3.5 * dir_counts.get(p_dir, 0)
            elif t_r == 0 and s_r >= 2:
                div_pen = 3.0 * dir_counts.get(p_dir, 0)
            eff_tier = t_r if t_r <= 2 else 3
            cand_key = (eff_tier, -(base_sc - div_pen - (1.5 if t_r == 4 else 0.0) - 0.5 * s_r))
            if best_key is None or cand_key < best_key:
                best_key = cand_key
                best_i = idx_r
        _, _, _, picked = remaining.pop(best_i)
        raw_row = picked.pop("_raw_row", None)
        ext_item = str(picked.pop("_dedup_ext", "") or "")
        is_prov_sim = bool(picked.pop("_is_provenance_sim", False))
        ws_p = str(picked.pop("_workstream_bucket", "") or "")

        rel_check = str(picked.get("rel_path") or "")
        if is_privacy_excluded(rel_check)[0]:
            continue
        if raw_row is not None:
            inferred_role, base_badge, human_sum = infer_file_role_and_summary(raw_row)
            db_role = str(picked.get("deliverable_role") or "").lower()
            if inferred_role in ("ai_process_junk", "vendored_env") or db_role in ("ai_process_junk", "vendored_env"):
                continue
            if (
                not picked.get("is_confirmed")
                and picked.get("authority_layer") != "agent"
                and not is_library_project
                and not is_prov_sim
                and not (allow_markdown_docs and ext_item in _GENERAL_DOC_EXTS)
                and inferred_role in ("reference_literature", "raw_experimental", "raw_simulation")
            ):
                continue
            picked["deliverable_role"] = (
                "curated_figure"
                if (is_prov_sim and ext_item in (".png", ".pdf", ".svg"))
                else ("core_deliverable" if is_prov_sim else (db_role or inferred_role))
            )
            picked["human_summary"] = human_sum
            if not picked.get("is_confirmed"):
                picked["role_badge"] = picked["evidence_badge"] if is_prov_sim else base_badge

        p_dir_p = str(picked.get("rel_path") or "").replace("\\", "/").rsplit("/", 1)[0].lower()
        bucket_counts[ws_p] = bucket_counts.get(ws_p, 0) + 1
        dir_counts[p_dir_p] = dir_counts.get(p_dir_p, 0) + 1
        results_out.append(picked)
    for _, _, _, left_it in remaining:
        left_it.pop("_raw_row", None)
        left_it.pop("_dedup_ext", None)
        left_it.pop("_is_provenance_sim", None)
        left_it.pop("_workstream_bucket", None)

    # Determine honest `key_results_mode` (`confirmed_only` ONLY when every returned item is `confirmed` or caller forced it)
    if confirmed_only or (results_out and all(it.get("evidence_tier") == "confirmed" for it in results_out)):
        mode = "confirmed_only"
    else:
        mode = "evidence_candidates"

    # 7C. General-project substantive document fallback (`domain IN ('general', 'infra')` with <2 KRs):
    # Ensures real non-empty general projects (e.g. study guides, technical handbooks, PDF collections) never show 0 KRs
    # even when individual files were classified as `ai_useful_draft` or `reference_literature`, while strictly honoring
    # human/agent reject/hide decisions, privacy exclusions, and non-junk invariants.
    if allow_markdown_docs and not confirmed_only and mode != "confirmed_only" and len(results_out) < min(max_results, 2):
        existing_kr_fids = {str(it.get("file_id") or "") for it in results_out}
        existing_kr_stems = {
            normalize_deliverable_stem_family(str(it.get("name") or ""), str(it.get("ext") or ""))
            for it in results_out
        }
        fb_doc_target = min(max_results, 3)
        try:
            fb_rows = conn.execute(
                f"""
                SELECT {_FILE_SELECT_COLS}
                FROM files
                WHERE ({scope_sql}) AND is_excluded = 0
                  AND COALESCE(is_regenerable, 0) = 0
                  AND LOWER(ext) IN ('.md', '.markdown', '.pdf', '.docx', '.doc', '.pptx', '.ppt', '.ai', '.psd', '.html', '.htm')
                  AND COALESCE(deliverable_role, '') NOT IN ('ai_process_junk', 'vendored_env', 'version_history')
                  AND COALESCE(archetype, '') != 'qa_render'
                  AND size_bytes >= 512
                ORDER BY
                    CASE LOWER(ext)
                        WHEN '.ai' THEN 0
                        WHEN '.pptx' THEN 1
                        WHEN '.docx' THEN 1
                        WHEN '.md' THEN 2
                        WHEN '.markdown' THEN 2
                        WHEN '.pdf' THEN 3
                        ELSE 4
                    END ASC,
                    size_bytes DESC,
                    mtime_ns DESC
                LIMIT 60;
                """,
                scope_params,
            ).fetchall()
        except sqlite3.OperationalError:
            fb_rows = []
        for fr in fb_rows:
            if len(results_out) >= fb_doc_target:
                break
            ffid = str(fr["id"])
            if ffid in existing_kr_fids or ffid in archived_fids:
                continue
            fdec = decisions_resolved.get(ffid, (None, None))[0]
            if fdec in ("human_rejected", "human_hidden", "agent_rejected", "agent_hidden"):
                continue
            f_rev = str(_rget(fr, "review_state", "") or "").lower()
            f_adopt = str(_rget(fr, "adoption_state", "") or "").lower()
            f_meta = str(_rget(fr, "metadata_json", "") or "").lower()
            if (
                f_rev in _REJECT_REVIEW_STATES
                or f_adopt in _REJECT_ADOPTION_STATES
                or '"hidden_from_kr": true' in f_meta
                or '"rejected_noise": true' in f_meta
            ):
                continue
            fnm = str(fr["name"] or "")
            frel = str(fr["rel_path"] or "")
            fext = normalize_ext(str(fr["ext"] or ""), fnm)
            fnm_l = fnm.lower()
            frel_l = "/" + frel.replace("\\", "/").strip("/").lower() + "/"
            if "%20" in frel_l or is_privacy_excluded(frel)[0]:
                continue
            if fnm_l in _BOILERPLATE_REPO_DOCS or _OS_COPY_OR_CONFLICT_RE.search(fnm_l):
                continue
            if _HIDDEN_DOT_DIR_RE.search(frel_l) or _HARD_BLOCK_PATH_RE.search(frel_l):
                continue
            if any(seg in frel_l for seg in _PROCESS_AND_ARCHIVE_DIR_SEGMENTS):
                continue
            if fext == ".pdf" and _BIBLIOGRAPHIC_PDF_RE.search(fnm_l) and not _OWN_DELIVERABLE_NOUN_RE.search(fnm_l):
                continue
            fstem = normalize_deliverable_stem_family(fnm, fext)
            if fstem and fstem in existing_kr_stems:
                continue
            fthumb = make_file_thumb_url(ffid, fext, fallback_name=fnm, width=960) or ""
            if not fthumb and fext in _DESIGN_DELIVERABLE_EXTS:
                fpdir = (
                    str(_rget(fr, "parent_dir", "") or (frel.rsplit("/", 1)[0] if "/" in frel else ""))
                    .replace("\\", "/")
                    .strip("/")
                    .lower()
                )
                fthumb = companion_thumb_by_dir_stem.get((fpdir, Path(fnm_l).stem.strip())) or ""
            t_fb = _compute_temporal_fields(_rget(fr, "mtime_iso"), now_utc=ref_now, mtime_ns=int(_rget(fr, "mtime_ns", 0) or 0))
            inferred_r, base_b, h_sum = infer_file_role_and_summary(fr)
            if inferred_r in ("ai_process_junk", "vendored_env"):
                continue
            fb_ent = file_to_entry.get(ffid)
            if fb_ent:
                fb_eid, fb_etitle, fb_eorig = fb_ent["entry_id"], fb_ent["entry_title"], fb_ent["origin"]
            else:
                fb_eid, fb_etitle = _resolve_deterministic_entry_link(
                    project_id=project_id,
                    is_umbrella=is_umbrella_scope,
                    row=fr,
                    roots_by_pid=roots_by_pid,
                )
                fb_eorig = "auto"
            existing_kr_fids.add(ffid)
            if fstem:
                existing_kr_stems.add(fstem)
            results_out.append(
                {
                    "result_id": f"kr-{ffid}",
                    "file_id": ffid,
                    "media_id": media_id_by_fid.get(ffid),
                    "source_branch_id": _resolve_branch_id(fr),
                    "name": fnm,
                    "rel_path": frel,
                    "abs_path": str(_rget(fr, "abs_path", "") or ""),
                    "ext": str(fr["ext"] or fext),
                    "size_bytes": int(_rget(fr, "size_bytes", 0) or 0),
                    "mtime_iso": t_fb["mtime_iso"],
                    "date_ymd": t_fb["date_ymd"],
                    "days_ago": t_fb["days_ago"],
                    "is_recent_7d": t_fb["is_recent_7d"],
                    "is_recent_30d": t_fb["is_recent_30d"],
                    "human_summary": h_sum,
                    "thumb_url": fthumb,
                    "preview_kind": infer_preview_kind(fext, fnm),
                    "page_count": int(fr["page_count"]) if fr["page_count"] is not None else None,
                    "slide_count": slide_cnt_by_fid.get(ffid),
                    "deliverable_role": str(_rget(fr, "deliverable_role", "") or inferred_r or "core_deliverable"),
                    "role_badge": base_b or "项目核心资料",
                    "evidence_tier": "auto_candidate",
                    "evidence_badge": "项目核心资料",
                    "evidence_reason_zh": "项目主要文档资料（自动识别，可一键确认或移出）",
                    "authority_layer": "auto",
                    "entry_id": fb_eid,
                    "entry_title": fb_etitle,
                    "entry_origin": fb_eorig,
                    "is_user_confirmed": False,
                    "is_confirmed": False,
                    "decision_note": None,
                    "collapsed_duplicates": 0,
                }
            )

    # 8. Fallback: ONLY if zero standalone document/figure candidates exist, allow up to 3 REAL paired-plot suites
    if not results_out and not confirmed_only and mode != "confirmed_only":
        seen_fb_fids: set[str] = set()
        seen_fb_names: set[str] = set()
        for b in branches_out:
            bid = str(b["branch_id"])
            for st in b.get("data_suites") or []:
                if not st.get("has_paired_plot"):
                    continue
                pplots = st.get("paired_plot_files") or []
                if not pplots:
                    continue
                pp = pplots[0]
                pfid = str(pp.get("file_id") or "")
                pnm_l = str(pp.get("name") or "").strip().lower()
                if not pfid or pfid in seen_fb_fids or (pnm_l and pnm_l in seen_fb_names):
                    continue
                if pfid in archived_fids or decisions_resolved.get(pfid, (None, None))[0] in (
                    "human_rejected",
                    "human_hidden",
                    "agent_rejected",
                    "agent_hidden",
                ):
                    continue
                seen_fb_fids.add(pfid)
                if pnm_l:
                    seen_fb_names.add(pnm_l)
                pext = normalize_ext(str(pp.get("ext") or ""), str(pp.get("name") or ""))
                if pext not in KEY_RESULT_VISUAL_EXTS:
                    continue
                pthumb = make_file_thumb_url(pfid, pext, fallback_name=str(pp.get("name") or ""), width=960)
                if not pthumb:
                    continue
                t_fb = _compute_temporal_fields(pp.get("mtime_iso") or st.get("latest_mtime_iso"), now_utc=ref_now)
                fb_ent = file_to_entry.get(pfid)
                if fb_ent:
                    fb_eid, fb_etitle, fb_eorig = fb_ent["entry_id"], fb_ent["entry_title"], fb_ent["origin"]
                else:
                    fb_eid, fb_etitle = _resolve_deterministic_entry_link(
                        project_id=project_id,
                        is_umbrella=is_umbrella_scope,
                        row={
                            "project_id": st.get("project_id") or project_id,
                            "name": pp.get("name") or "",
                            "rel_path": pp.get("rel_path") or st.get("folder_rel_path") or "",
                        },
                        roots_by_pid=roots_by_pid,
                    )
                    fb_eorig = "auto"

                results_out.append(
                    {
                        "result_id": f"kr-suite-{st.get('suite_id')}",
                        "file_id": pfid,
                        "media_id": media_id_by_fid.get(pfid),
                        "source_branch_id": bid,
                        "name": str(pp.get("name") or f"{st.get('specimen_label')} · 结果曲线"),
                        "rel_path": str(pp.get("rel_path") or st.get("folder_rel_path") or ""),
                        "abs_path": str(pp.get("abs_path") or st.get("primary_path") or ""),
                        "ext": pext or ".png",
                        "size_bytes": int(pp.get("size_bytes") or 0),
                        "mtime_iso": t_fb["mtime_iso"],
                        "date_ymd": t_fb["date_ymd"],
                        "days_ago": t_fb["days_ago"],
                        "is_recent_7d": t_fb["is_recent_7d"],
                        "is_recent_30d": t_fb["is_recent_30d"],
                        "human_summary": str(st.get("params_label") or st.get("specimen_label") or ""),
                        "thumb_url": pthumb,
                        "preview_kind": infer_preview_kind(pext, str(pp.get("name") or "")),
                        "page_count": None,
                        "slide_count": None,
                        "deliverable_role": "curated_figure",
                        "role_badge": "配对出图·待确认",
                        "evidence_tier": "auto_candidate",
                        "evidence_badge": "配对出图·待确认",
                        "evidence_reason_zh": f"来自数据套装「{st.get('specimen_label') or ''}」的已配对出图",
                        "authority_layer": "auto",
                        "entry_id": fb_eid,
                        "entry_title": fb_etitle,
                        "entry_origin": fb_eorig,
                        "is_user_confirmed": False,
                        "is_confirmed": False,
                        "decision_note": None,
                        "collapsed_duplicates": 0,
                    }
                )
                if len(results_out) >= 3:
                    break
            if len(results_out) >= 3:
                break

    # 9. Backfill `media_id` and `slide_count` so Lightbox / SlideDeckModal ALWAYS open accurately
    missing_lookup_fids = [
        str(it["file_id"])
        for it in results_out
        if it.get("file_id")
        and (
            (not it.get("media_id") and str(it["file_id"]) not in media_id_by_fid)
            or (it.get("slide_count") is None and str(it.get("ext") or "").lower() in (".pptx", ".ppt"))
        )
    ]
    if missing_lookup_fids:
        ph_ml = ",".join("?" for _ in missing_lookup_fids)
        extra_media: dict[str, str] = {}
        extra_slides: dict[str, int] = {}
        try:
            for mr in conn.execute(
                f"SELECT id, file_id FROM media_assets WHERE file_id IN ({ph_ml});",
                missing_lookup_fids,
            ).fetchall():
                extra_media[str(mr["file_id"])] = str(mr["id"])
        except sqlite3.OperationalError:
            pass
        try:
            for sr in conn.execute(
                f"SELECT file_id, COUNT(*) AS c FROM ppt_slides WHERE file_id IN ({ph_ml}) GROUP BY file_id;",
                missing_lookup_fids,
            ).fetchall():
                extra_slides[str(sr["file_id"])] = int(sr["c"] or 0)
        except sqlite3.OperationalError:
            pass
        for it in results_out:
            fid_k = str(it.get("file_id") or "")
            if not it.get("media_id") and fid_k in extra_media:
                it["media_id"] = extra_media[fid_k]
            if it.get("slide_count") is None and fid_k in extra_slides and extra_slides[fid_k] > 0:
                it["slide_count"] = extra_slides[fid_k]
                if it.get("page_count") is None:
                    it["page_count"] = extra_slides[fid_k]

    return results_out, mode


def resolve_project_hero(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    scope_pids: list[str] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve the single authoritative Hero Representative Outcome for OverviewDeck / Constellation Graph.

    Shares the exact same Human-AI Collaborative Deliverable Graph (`project_entries` + `file_decisions` +
    dedup + recency) as `compute_authoritative_key_results` so Human/Agent pins, archives, and non-destructive
    `hidden_from_kr` / `rejected_noise` decisions propagate immediately from Canvas/Entries to OverviewDeck.
    """
    if scope_pids is None:
        child_ids = [
            str(r[0])
            for r in conn.execute(
                "SELECT id FROM projects WHERE parent_id = ? ORDER BY id ASC;",
                (project_id,),
            ).fetchall()
        ]
        eff_scope_pids = [project_id, *child_ids]
    else:
        eff_scope_pids = list(dict.fromkeys(scope_pids)) or [project_id]

    ph = ",".join("?" for _ in eff_scope_pids)
    scope_sql = f"project_id IN ({ph})"
    scope_params: list[Any] = list(eff_scope_pids)

    krs, mode = compute_authoritative_key_results(
        conn,
        project_id=project_id,
        scope_pids=eff_scope_pids,
        scope_sql=scope_sql,
        scope_params=scope_params,
        branches_out=[],
        user_decision_map={},
        media_id_by_fid={},
        slide_cnt_by_fid={},
        max_results=1,
        confirmed_only=False,
        now_utc=now_utc,
    )
    if not krs:
        return None

    top = krs[0]
    fid = str(top["file_id"])
    name = str(top["name"] or "")
    ext_l = normalize_ext(str(top.get("ext") or ""), name)
    hero_url = (
        f"/api/slides/{fid}/1/thumb"
        if ext_l == ".pptx"
        else make_file_thumb_url(fid, ext_l, fallback_name=name, width=420, page=1)
    )
    hero_label = str(top.get("human_summary") or Path(name).stem or name).strip()[:72]

    return {
        "file_id": fid,
        "hero_file_id": fid,
        "name": name,
        "rel_path": top.get("rel_path") or "",
        "ext": top.get("ext") or ext_l,
        "label": hero_label,
        "human_summary": str(top.get("human_summary") or ""),
        "hero_visual_url": hero_url or top.get("thumb_url"),
        "hero_visual_label": hero_label,
        "thumb_url": hero_url or top.get("thumb_url"),
        "evidence_tier": top.get("evidence_tier"),
        "evidence_badge": top.get("evidence_badge"),
        "authority_layer": top.get("authority_layer"),
        "key_results_mode": mode,
        "entry_id": top.get("entry_id"),
        "entry_title": top.get("entry_title"),
        "entry_origin": top.get("entry_origin"),
        "mtime_iso": top.get("mtime_iso"),
        "date_ymd": top.get("date_ymd"),
        "days_ago": top.get("days_ago"),
        "is_recent_7d": bool(top.get("is_recent_7d")),
        "is_recent_30d": bool(top.get("is_recent_30d")),
        "is_confirmed": bool(top.get("is_confirmed")),
        "is_user_confirmed": bool(top.get("is_user_confirmed")),
    }
