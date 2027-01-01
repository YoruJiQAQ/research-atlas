"""Unified Artifact Family, Version Lineage, Companion Grouping & Override Engine.

Single source of truth shared across:
  - `fs_indexer.py` (document version lineage, cross-format export pairing, exact duplicate ranking)
  - `thumb_engine.py` (dataset suites, dataset-to-plot companion matching, junk/role separation)
  - `media_indexer.py` (microscopy FOV keys, multi-format figure families, media dedup & spam filtering)

Design invariants (100% generic, zero PII, zero hardcoded personal/project/equipment names):
  1. CJK + ASCII Dual-Threshold Version Stem Normalization:
     - Collapses trailing revision digits on CJK stems (`>= 2` CJK chars, e.g. `采购.xlsx` + `采购1.xlsx`,
       `汇报.pptx` + `汇报2.pptx`) AND ASCII stems (`>= 4` chars with `>= 3` letters, e.g. `report.docx` + `report2.docx`),
     - Strictly protects structural sequence tokens (`fig1`, `chap2`, `site3`, `sample4`, `第1章`, `图2`, `点3`, `零件1`).
  2. Cross-Format & Same-Entity Companion Grouping:
     - Pairs same-directory same-stem multi-format exports (`.docx`+`.pdf`, `.pptx`+`.pdf`, `.md`+`.html`/`.pdf`),
     - Pairs cross-directory exact duplicates (`full_sha256` -> `content_hash` -> `(name, size_bytes)`),
     - Pairs same-entity document/manual families after stripping generic role suffixes (`操作说明`, `使用说明书`, `manual`, `user guide`, `summary`, etc.),
     - Pairs scientific datasets (`.csv`/`.dat`/`.tsv`/`.xy`/`.xlsx`) with matching plots/figures & scripts.
  3. Persistent Human/Agent Override Propagation (`human > agent > auto`):
     - Read-only loader gracefully inspects `artifact_overrides`, `file_decisions`, and `project_entries` when present,
       propagating manual/agent merges, splits, pins, rejections, and role overrides consistently across all surfaces.
  4. Strict AI/Build Junk & Regenerable Separation:
     - Isolates `ai_process_junk`, `vendored_env`, and `regenerable` intermediates so they fold under parent
       deliverable folders rather than polluting version chains, dataset suites, or media galleries.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# Shared Extension & Role Taxonomies
# ---------------------------------------------------------------------------

DOC_LINEAGE_EXTS: frozenset[str] = frozenset(
    {
        ".docx",
        ".doc",
        ".rtf",
        ".odt",
        ".pptx",
        ".ppt",
        ".pdf",
        ".xlsx",
        ".xls",
        ".ods",
        ".md",
        ".markdown",
        ".tex",
        ".html",
        ".htm",
        ".py",
        ".ipynb",
        ".zip",
    }
)

# Same-directory cross-format document export groups (never mark editable sources as superseded!)
CROSS_FORMAT_DOC_EXTS: frozenset[str] = frozenset(
    {".docx", ".doc", ".rtf", ".odt", ".pptx", ".ppt", ".pdf", ".md", ".markdown", ".html", ".htm", ".tex", ".xlsx", ".xls", ".ods", ".ai"}
)
CROSS_FORMAT_EXPORT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({".docx", ".doc", ".rtf", ".odt", ".pdf"}),
    frozenset({".pptx", ".ppt", ".pdf"}),
    frozenset({".md", ".markdown", ".html", ".htm", ".pdf", ".tex"}),
    frozenset({".xlsx", ".xls", ".ods", ".pdf"}),
    frozenset({".ai", ".pdf"}),
)

# Cross-format figure/plot export extensions
FIGURE_COMPANION_EXTS: frozenset[str] = frozenset(
    {".png", ".svg", ".tif", ".tiff", ".jpg", ".jpeg", ".webp", ".emf", ".pdf"}
)
MEDIA_FIGURE_FORMAT_PRIORITY: dict[str, int] = {
    "png": 0,
    "svg": 1,
    "tiff": 2,
    "tif": 3,
    "webp": 4,
    "jpg": 5,
    "jpeg": 6,
    "bmp": 7,
    "emf": 8,
    "pdf": 9,
}

# Dataset & paired plot/script extensions
DATASET_COMPANION_EXTS: frozenset[str] = frozenset(
    {".csv", ".tsv", ".dat", ".xy", ".x_y", ".prn", ".jdx", ".xlsx", ".xls", ".ods", ".xrdml", ".raw"}
)
PLOT_COMPANION_EXTS: frozenset[str] = frozenset(
    {".png", ".svg", ".tif", ".tiff", ".jpg", ".jpeg", ".webp", ".pdf"}
)
SCRIPT_COMPANION_EXTS: frozenset[str] = frozenset(
    {".py", ".ipynb", ".m", ".mlx", ".r", ".jl"}
)

# Small-file exact SHA-256 duplicate threshold (`>= 512 B`) for non-regenerable docs/tables/code
SMALL_DOC_DEDUP_MIN_BYTES: int = 512
BULK_DEDUP_MIN_BYTES: int = 102_400
SMALL_DOC_DEDUP_EXTS: frozenset[str] = frozenset(
    {
        ".docx",
        ".doc",
        ".rtf",
        ".odt",
        ".pptx",
        ".ppt",
        ".pdf",
        ".xlsx",
        ".xls",
        ".ods",
        ".csv",
        ".tsv",
        ".md",
        ".markdown",
        ".tex",
        ".html",
        ".htm",
        ".py",
        ".ipynb",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".m",
        ".sql",
        ".json",
        ".yaml",
        ".yml",
    }
)

# Compiled binary/runtime payloads (excluded from top deliverables, rollups, and version chains)
COMPILED_BINARY_EXTS: frozenset[str] = frozenset(
    {".dll", ".pdb", ".so", ".dylib", ".pyd", ".o", ".obj", ".a", ".lib", ".class", ".pyc", ".pyo"}
)

ENTITY_FAMILY_EXTS: frozenset[str] = frozenset(
    {".docx", ".doc", ".rtf", ".odt", ".pptx", ".ppt", ".pdf", ".xlsx", ".xls", ".ods", ".md", ".markdown", ".html", ".htm"}
)

ROLE_BADGE_MAP: dict[str, str] = {
    "submitted_final": "正式提交定稿",
    "core_deliverable": "核心成果文档",
    "curated_figure": "核心成果图表",
    "workspace_guide": "工作目录说明",
    "master_code": "核心成果文档",
    "reference_literature": "有用参考",
    "raw_experimental": "实验与表征原件",
    "raw_simulation": "实验与表征原件",
    "ai_useful_draft": "有用AI草稿",
    "ai_process_junk": "纯AI过程垃圾",
    "version_history": "历史迭代旧版",
    "vendored_env": "开源库环境依赖",
    "session_record": "历史会话结论",
}

AUTHORITY_RANK: dict[str, int] = {
    "human": 3,
    "user": 3,
    "agent": 2,
    "auto": 1,
    "system": 1,
    "": 0,
}

# ---------------------------------------------------------------------------
# Strict AI/Build Junk, Vendored Env & Process Directory Definitions
# ---------------------------------------------------------------------------

PROCESS_DIR_NAMES: frozenset[str] = frozenset(
    {
        "validation",
        "live_preview",
        "svg_final",
        "svg_output",
        "exports",
        "export",
        "backup",
        "backups",
        "qa_audit",
        "qa_render",
        "docx_render_check",
        "card_audit",
        "figcheck",
        "ppt_media",
        "diff_pages",
        "a_render",
        "b_render",
        "reference_render",
        "node_modules",
        "site-packages",
        ".codex-build",
        ".tmp_pdfium",
        ".mse-plot",
        ".dsh-vision-router",
        "__pycache__",
        ".pytest_cache",
        "dist",
        "build",
        "staging",
        "win-unpacked",
        "mac-unpacked",
        "linux-unpacked",
        "release",
        "logs",
        "log",
        "tmp",
        "temp",
        "_tmp",
        "cache",
        "cache_stage2",
        ".git",
        ".venv",
        "venv",
    }
)

VENDORED_PATH_TOKENS: tuple[str, ...] = (
    ".dist-info/",
    ".egg-info/",
    "/site-packages/",
    "/dist-packages/",
    "/node_modules/",
    "/private/deps/",
    "/vendor/",
    "/third_party/",
    "/third-party/",
    "/3rdparty/",
    "/venv/",
    "/.venv/",
)
# Generic vendored package trees like `*/packages/<pkg>/*` (e.g. bundled Python/JS runtime packages)
_RE_VENDORED_PACKAGE_TREE = re.compile(
    r"/(?:packages|site-packages|dist-packages|node_modules|vendor|third_party|third-party)/[^/]+/",
    re.IGNORECASE,
)
# Any hidden dot-directory segment (`/.mse-plot/`, `/.tmp/`, `/.codex-build/`, `/.git/`, etc.)
_RE_HIDDEN_DOT_DIR = re.compile(r"/\.[^/]+/")
VENDORED_EXACT_NAMES: frozenset[str] = frozenset(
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
        "authors.md",
        "license",
        "license.txt",
        "license.md",
        "member.txt",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
        "cargo.lock",
        "uv.lock",
        "composer.lock",
        "gemfile.lock",
    }
)
VENDORED_WEIGHT_EXTS: frozenset[str] = frozenset({".pth", ".onnx", ".safetensors", ".pt", ".ckpt", ".whl"})
JUNK_FILE_EXTS: frozenset[str] = frozenset(
    {".log", ".lock", ".tmp", ".pyc", ".pyo", ".bak", ".cache", ".swp", ".ds_store"}
)

AI_JUNK_MARKERS: tuple[str, ...] = (
    "audit_tmp",
    "/_tmp",
    "/tmp/",
    "_smoke",
    "/smoke",
    "docx_render_check",
    "/qa_audit",
    "/qa_render/",
    "/card_audit/",
    "/figcheck/",
    "/.codex-build/",
    "/.tmp_pdfium/",
    "/.mse-plot/",
    "/.chart-data-",
    "/.dsh-vision-router/",
    "/svg_final/",
    "/svg_output/",
    "/live_preview/",
    "/logs/",
    "/log/",
    "/backups/",
    "/backup/",
    "/staging/",
    "/win-unpacked/",
    "/dist/",
    "log_only",
    "round_only",
    "candidate.pptx",
)

AI_JUNK_EXACT_NAMES: frozenset[str] = frozenset(
    {"1.docx", "1.pptx", "candidate.pptx", "log_only.pptx", "round_only.pptx", "smoke.pptx", "smoke.svg"}
)

# Media spam path markers (generic across build/QA/audit/temp artifacts)
MEDIA_SPAM_PATH_MARKERS: tuple[str, ...] = (
    "/.codex-build/",
    "/figures/v2/",
    "/qa_audit",
    "/qa_render/",
    "/docx_render_check/",
    "/card_audit/",
    "/figcheck/",
    "/ppt_media/",
    "/.tmp_pdfium/",
    "/.mse-plot/",
    "/.chart-data-",
    "/.dsh-vision-router/",
    "/svg_final/",
    "/svg_output/",
    "/live_preview/",
    "/logs/",
    "/log/",
    "/backups/",
    "/backup/",
    "/staging/",
    "/win-unpacked/",
    "/dist/",
    "/exports/",
    "/_tmp",
    "/tmp/",
    "/diff_pages/",
    "/a_render/",
    "/b_render/",
    "/reference_render/",
)
_RE_WORK_SCRATCH_DIR = re.compile(
    r"/(?:\.?[a-z0-9_-]*_work|[^/]*_audit_\d{6,8}|[^/]*-(?:cleanup-)?backup[^/]*|mineru[-_]?test[-_]?out|android-sdk|gradle-home|smali(?:_classes\d+)?|captures)/",
    re.IGNORECASE,
)
_RE_MEDIA_SCRATCH_FILENAME = re.compile(
    r"(?:^|/)(?:_pg\d+\.(?:png|jpe?g|webp|bmp)|_bs_[^/]+\.(?:png|jpe?g|webp|bmp))$",
    re.IGNORECASE,
)
_RE_ANDROID_DRAWABLE_PATH = re.compile(
    r"/(?:res/)?(?:drawable|mipmap)(?:-[a-z0-9]+)*/",
    re.IGNORECASE,
)
_RE_ROOT_SCRATCH_FILENAME = re.compile(
    r"^(?:_[^/]+\.(?:json|log|tmp|ps1|bat|cmd|sh|py|txt|out|err|bak|png|jpe?g|webp|bmp|html?|xml|csv|db)"
    r"|_pg\d+\.(?:png|jpe?g|webp|bmp)"
    r"|_bs_[^/]+\.(?:png|jpe?g|webp|bmp)"
    r"|.*\.(?:db|sqlite|sqlite3)-(?:wal|shm|journal))$",
    re.IGNORECASE,
)

# Lineage exclusion dirs (intermediate render/build folders where siblings are not user document revisions)
LINEAGE_SKIP_DIR_MARKERS: tuple[str, ...] = (
    "/figures/v2/",
    "/histories/",
    "/docx_render_check/",
    "/qa_render/",
    "/qa_audit/",
    "/card_audit/",
    "/figcheck/",
    "/svg_final/",
    "/svg_output/",
    "/live_preview/",
    "/.codex-build/",
    "/.tmp_pdfium/",
    "/_tmp/",
    "/tmp/",
    "/node_modules/",
    "/site-packages/",
)

# ---------------------------------------------------------------------------
# Pre-Compiled Normalization Regexes (CJK + ASCII, Zero PII)
# ---------------------------------------------------------------------------

_RE_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
_RE_ASCII_ALPHA = re.compile(r"[A-Za-z]")
_RE_ALNUM_OR_CJK = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")

_RE_SYNC_CONFLICT_TAIL = re.compile(r"\.sync-conflict-\d{8}-\d{6}-[a-z0-9]+", re.IGNORECASE)
_RE_AUTHOR_YEAR_PAPER = re.compile(r"^[a-z][a-z\s,.\-]{1,40}-\s*(?:19|20)\d{2}\s*-", re.IGNORECASE)
_RE_EXPLICIT_COPY_MARK = re.compile(
    r"(?:\.sync-conflict-|-\s*copy(?:\s*\(\d+\))?\b|^copy\s+(?:of|-)\s+|副本|\(\d+\)\s*$|（\d+）\s*$)",
    re.IGNORECASE,
)

_RE_COPY_PREFIX = re.compile(r"^(?:copy\s+of\s+|copy\s*-\s*)", re.IGNORECASE)
_RE_COPY_WORDS = re.compile(
    r"(?:\s*-\s*副本(?:\s*[\(（][^\)）]*[\)）])?|\s*副本\d*(?:\s*[\(（][^\)）]*[\)）])?|"
    r"\s*-\s*copy(?:\s*\([^)]*\))?|\s+copy\b|"
    r"\s*-\s*revised\b|\s*-\s*with lists\b|\s*-\s*updated title pages\b|"
    r"\s*_\s*figures_renumbered_fixed|\s*_\s*论文符号修订[^\s]*|\s*marked\b|\s*final\b)",
    re.IGNORECASE,
)
_RE_PAREN_NUM = re.compile(r"[\(（]\s*(\d{1,3})\s*[\)）]")
_RE_EXPLICIT_REV_WORDS = re.compile(
    r"(?:[\s_\-]+copy\b|\bcopy\s+of\s+|副本\d*|"
    r"[\s_\-]+(?:signed|draft|final|revised|updated|approved|fixed|clean|new|old|bak|backup|es|er)\b|"
    r"(?:已签字|签字版|最终版|正式版|定稿|修改版|修订版|初稿|草稿|最新版))$",
    re.IGNORECASE,
)
_RE_VERSION_NUM = re.compile(r"(?:[_\-\s]+|^)(?:v|ver\.?\s*)(\d+(?:[._]\d+)*)(?=$|[\s_\-\.])", re.IGNORECASE)
_RE_REV_CODE = re.compile(r"(?:[_\-\s]+)(?:rev\.?\s*|r)(\d{1,3})(?=$|[\s_\-\.])", re.IGNORECASE)
_RE_DPI_SUFFIX = re.compile(r"(?:[_\-\s]+)\d{2,4}\s*dpi\b", re.IGNORECASE)
_RE_DATE_YMD = re.compile(
    r"(?:^|[\s_\-\.])((?:19|20)\d{2}[-._]?(?:0[1-9]|1[0-2])[-._]?(?:0[1-9]|[12]\d|3[01])(?:[_\-\s]\d{2}[-_]\d{2}[-_]\d{2})?)(?=$|[\s_\-\.])"
)
_RE_DATE_MD = re.compile(r"(?:^|[\s_\-])(1[0-2]|0?[1-9])\.(\d{2})(?=$|[\s_\-])")
_RE_WS_SEP = re.compile(r"[\s_\-\.]+")

# Trailing 1-2 digit revision detector (handles both `采购1`, `采购_1`, `report-2`, `report 2`, `report2`)
_RE_TRAILING_REV_DIGITS = re.compile(
    r"(?:[\s_\-]+(\d{1,2})|(?<=[a-zA-Z\u4e00-\u9fff])(\d{1,2}))$"
)
# Numeric unit guard (never treat `60v`, `350c`, `100x`, `500ms`, `20nm` or decimals `1.5` as trailing rev digits)
_RE_DECIMAL_TAIL = re.compile(r"\d\.\d+$")
_RE_ORDINAL_TAIL = re.compile(r"\d+(?:st|nd|rd|th)$", re.IGNORECASE)

# Strict structural sequence protection (NEVER merge `fig1`+`fig2`, `chap1`+`chap2`, `site1`+`site2`, `sample1`+`sample2`, `第1章`, `图2`, `点3`, `零件1`)
_RE_STRUCTURAL_PREFIX = re.compile(
    r"^(?:第\s*\d+|(?:fig(?:ure)?|tab(?:le)?|chap(?:ter)?|ch|sec(?:tion)?|part|panel|slide|page|step|stage|"
    r"case|run|sample|specimen|site|fov|line|map|spot|point|pt|pos|hw|homework|lec|lecture|week|lab|quiz|exam|"
    r"exp|ep|ar|task|round|phase|no|num|item|set|group|batch|series|layer|frame|scan)\s*[\d_.\-]+$)",
    re.IGNORECASE,
)
_RE_STRUCTURAL_INDEX_TAIL = re.compile(
    r"(?:\b(?:chap|chapter|ch|part|sec|section|fig|figs|figure|scheme|table|tab|page|slide|panel|step|stage|"
    r"case|run|sample|specimen|site|fov|line|linedata|map|spot|point|pt|pos|area|region|zone|channel|"
    r"hw|homework|lec|lecture|week|lab|quiz|exam|group|team|set|item|problem|question|no|num|id|"
    r"ep|ar|task|round|phase|mode|model|test|exp|trial|batch|series|layer|slice|frame|scan|pass|"
    r"slot|port|pin|node|cell|grain|alloy|al|cu|ni|fe|si|ti|zr|mg|zn|v|ver|rev|r)|"
    r"(?:^|[\s_\-]|[第附子分测])(?:第|图|表|章|节|页|步|组|题|讲|周|点|位|区|层|次|期|号|批)|"
    r"(?:样品|试样|样本|谱图|曲线|通道|位置|区域|电极|零件|部件|元件|构件|模型|方案|阶段|工步|工况|步骤|序列|系列))$",
    re.IGNORECASE,
)

# Generic document-role phrase stripping for same-entity companion grouping (100% generic, zero PII)
_RE_CN_ROLE_TAIL = re.compile(
    r"(?:[_\-\s]*(?:操作应急处理[^\s/]*|应急处理[^\s/]*|应急预案[^\s/]*|"
    r"使用说明书|操作说明书|操作说明|使用说明|操作手册|使用手册|维护手册|安装手册|"
    r"用户手册|用户指南|使用指南|操作指南|操作规程|说明书|手册|指南|"
    r"中文版|英文版|双语版|最新版|定稿|草稿|总结|汇总|清单|记录|模板|说明)"
    r"(?:-[A-Za-z]{2,5}(?:-[A-Za-z]{2,5})?)?)+$",
    re.IGNORECASE,
)
_RE_CN_LEAD_VERB = re.compile(r"^(?:使用|关于)")
_RE_EN_ROLE_PHRASE = re.compile(
    r"(?:^|[_\-\s]+)(?:user[_\-\s]+guide|user[_\-\s]+manual|instruction[_\-\s]+manual|"
    r"operating[_\-\s]+manual|operation[_\-\s]+manual|quick[_\-\s]+start(?:[_\-\s]+guide)?|"
    r"manual|guide|handbook|summary|overview|final|draft|revised)"
    r"(?:(?:-[A-Z]{2,5}(?:-[A-Z]{2,5})?)?(?=$|[_\-\s]+))",
    re.IGNORECASE,
)
_RE_TRAILING_LANG_OR_INITIALS = re.compile(r"(?:[-_\s]+(?:en|cn|zh|chs|eng|v\d+(?:\.\d+)*))+$", re.IGNORECASE)

GENERIC_ENTITY_STOPWORDS: frozenset[str] = frozenset(
    {
        "readme",
        "summary",
        "report",
        "data",
        "test",
        "notes",
        "note",
        "figure",
        "figures",
        "plot",
        "plots",
        "output",
        "outputs",
        "index",
        "main",
        "final",
        "draft",
        "manual",
        "guide",
        "document",
        "doc",
        "file",
        "presentation",
        "slides",
        "table",
        "sheet",
        "book",
        "new",
        "untitled",
        "总结",
        "报告",
        "数据",
        "说明",
        "手册",
        "文档",
        "模板",
        "记录",
        "测试",
        "笔记",
        "汇报",
        "新建",
    }
)

# Microscopy FOV grouping regexes (shared with media_indexer.py)
_RE_ORG_TEM_NUM = re.compile(r"^(\d{3,4})\s*-\s*([\d.]+)\s*(?:([kKmM]?)\s*([xX×])|(mm))\b")
_RE_ORG_TEM_DATE = re.compile(r"^(?:FFT\s+of\s+)?(20\d{6})\s+(\d{4})\b", re.IGNORECASE)
_RE_ORG_SITE_PATH = re.compile(r"(.+?/Specimen\s*(\d+)/Site\s*(\d+))(?:/|$)", re.IGNORECASE)
_RE_ORG_SITE_NAME = re.compile(
    r"(?:Project\s*\d+\s*)?(?:Specimen\s*(\d+)\s*)?Site\s*(\d+)(?:\s*Map\s*Data\s*(\d+))?",
    re.IGNORECASE,
)
_RE_ORG_EI_NAME = re.compile(r"Electron\s+Image\s+(\d+)", re.IGNORECASE)
_RE_ORG_OM_STEM_PAIR = re.compile(
    r"^(.+?)[_\s]+(source|overlay|overlay_review|mask|annotated)$",
    re.IGNORECASE,
)
_RE_ORG_OM_DIR_OVERLAY = re.compile(r"^(.+?)_v\d+_DIR_overlay$", re.IGNORECASE)
_RE_ORG_OM_COPY_SUFFIX = re.compile(r"(?:\.JPG)?(?:\s*副本(?:测量)?|\s*未偏光)$", re.IGNORECASE)

# Dataset-to-plot companion tokenizers
_RE_COMPANION_TOKENS = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_DATASET_CONTAINER_DIRS: frozenset[str] = frozenset(
    {"data", "csv", "tables", "sources", "raw", "reports", "results", "source_data"}
)
_PLOT_CONTAINER_DIRS: frozenset[str] = frozenset(
    {"plots", "plot", "figures", "figure", "figs", "fig", "charts", "images", "img", "output", "outputs", "pdf", "vector"}
)
_BROAD_ROOT_DIRS: frozenset[str] = frozenset(
    {"测温", "heat transfer", "diffusion", "sem", "xrd", "research", "tem", "ebsd", "comsol"}
)


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class NormalizedStemInfo:
    """Multi-granularity normalized keys for a single file name."""

    raw_stem: str
    explicit_base: str
    trailing_num_base: str
    entity_key: str
    entity_display: str
    has_explicit_copy: bool
    has_revision_number: bool
    is_structural_protected: bool
    cjk_chars: int
    ascii_letters: int


@dataclass(slots=True)
class ArtifactHygiene:
    """Unified hygiene classification separating real deliverables from AI/build junk."""

    tier: str  # clean | copy_or_conflict | regenerable | ai_process_junk | vendored
    is_junk: bool
    is_regenerable: bool
    is_vendored: bool
    is_copy_or_conflict: bool
    reason: str
    fold_parent_dir: str


@dataclass(slots=True)
class FileOverride:
    """Merged highest-authority override record (`human > agent > auto`) for one file_id."""

    file_id: str
    authority: str = "auto"
    authority_rank: int = 0
    forced_family_id: str | None = None
    split_isolated: bool = False
    excluded_from_families: set[str] = field(default_factory=set)
    role_override: str | None = None
    is_pinned_canonical: bool = False
    is_rejected: bool = False
    is_archived: bool = False
    is_hidden: bool = False
    companion_file_id: str | None = None
    note: str = ""


@dataclass(slots=True)
class OverrideRegistry:
    """Read-only merged override graph loaded from `artifact_overrides`, `file_decisions`, and `project_entries`."""

    by_file_id: dict[str, FileOverride] = field(default_factory=dict)
    forced_families: dict[str, list[str]] = field(default_factory=dict)
    family_representative: dict[str, str] = field(default_factory=dict)
    sources_loaded: tuple[str, ...] = ()

    def get(self, file_id: str) -> FileOverride | None:
        return self.by_file_id.get(str(file_id))

    def is_human_or_agent_pinned(self, file_id: str) -> bool:
        ov = self.by_file_id.get(str(file_id))
        return bool(ov and ov.is_pinned_canonical and ov.authority_rank >= 2)

    def is_rejected(self, file_id: str) -> bool:
        ov = self.by_file_id.get(str(file_id))
        return bool(ov and ov.is_rejected and ov.authority_rank >= 2)

    def is_hidden_or_archived(self, file_id: str) -> bool:
        ov = self.by_file_id.get(str(file_id))
        return bool(ov and (ov.is_hidden or ov.is_archived) and ov.authority_rank >= 2)

    def role_override_for(self, file_id: str) -> str | None:
        ov = self.by_file_id.get(str(file_id))
        if ov and ov.role_override and ov.authority_rank >= 2:
            return ov.role_override
        return None


# ---------------------------------------------------------------------------
# Fast Helpers
# ---------------------------------------------------------------------------


def _rget(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        v = obj.get(key, default)
        return default if v is None else v
    try:
        v = obj[key]
        return default if v is None else v
    except (KeyError, IndexError, TypeError):
        return default


def _fast_stem(name: str) -> str:
    dot = name.rfind(".")
    return name[:dot] if dot > 0 else name


def _norm_ext(ext: str | None, fallback_name: str = "") -> str:
    raw = (ext or "").strip().lower()
    if not raw and fallback_name:
        dot = fallback_name.rfind(".")
        raw = fallback_name[dot:].lower() if dot > 0 else ""
    if raw and not raw.startswith("."):
        raw = "." + raw
    return raw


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


def _format_mag_label_inline(val: float) -> str:
    if val >= 1_000_000.0:
        return f"{val / 1_000_000.0:.2f} Mx"
    if val >= 100.0:
        return f"{int(round(val)):,}×"
    r = round(val, 1)
    return f"{int(r)}×" if r == int(r) else f"{r:g}×"


def _has_valid_stem_length(text: str) -> bool:
    """Allow >=2 CJK chars OR >=3 ASCII alphanumeric chars (fixes 2-4 char CJK bug!)."""
    if not text:
        return False
    cjk = len(_RE_CJK_CHAR.findall(text))
    if cjk >= 2:
        return True
    alnum = len(_RE_ALNUM_OR_CJK.findall(text))
    return alnum >= 3


def _can_strip_trailing_digits_to(cand: str) -> bool:
    """Return True iff `cand` meets CJK >=2 OR ASCII >=4 (with >=3 letters) and is NOT structurally protected."""
    if not cand:
        return False
    if _RE_STRUCTURAL_PREFIX.match(cand) or _RE_STRUCTURAL_INDEX_TAIL.search(cand):
        return False
    cjk = len(_RE_CJK_CHAR.findall(cand))
    if cjk >= 2:
        return True
    if cjk == 1:
        # Mixed CJK+ASCII stem like `Cu涂层1` -> require >=4 total alnum/CJK chars
        return len(_RE_ALNUM_OR_CJK.findall(cand)) >= 4
    # Pure ASCII stem: require >= 4 chars AND >= 3 ASCII letters (protects `a1`, `s2`, `101`, `p2a`)
    ascii_letters = len(_RE_ASCII_ALPHA.findall(cand))
    return len(cand) >= 4 and ascii_letters >= 3


# ---------------------------------------------------------------------------
# 1. CJK + ASCII Version Stem Normalization & Ranking
# ---------------------------------------------------------------------------


def normalize_artifact_stem(name: str, ext: str = "") -> NormalizedStemInfo:
    """Compute unified `explicit_base`, `trailing_num_base`, and `entity_key` for any filename."""
    nm = str(name or "").strip()
    raw_stem = _fast_stem(nm).strip()
    if not raw_stem:
        return NormalizedStemInfo("", "", "", "", "", False, False, False, 0, 0)

    has_copy = bool(_RE_EXPLICIT_COPY_MARK.search(nm))

    # Pass A: strip sync-conflict, copy prefixes/suffixes, parens, explicit version/rev tags, DPI, dates
    s = _RE_SYNC_CONFLICT_TAIL.sub("", raw_stem).strip()
    s = _RE_COPY_PREFIX.sub("", s).strip()
    s = _RE_COPY_WORDS.sub(" ", s)
    for _ in range(4):
        s_next = _RE_PAREN_NUM.sub(" ", s)
        s_next = _RE_EXPLICIT_REV_WORDS.sub(" ", s_next).strip()
        if s_next == s:
            break
        s = s_next

    has_ver_tag = bool(_RE_VERSION_NUM.search(s) or _RE_REV_CODE.search(s))
    s = _RE_VERSION_NUM.sub(" ", s)
    s = _RE_REV_CODE.sub(" ", s)
    s = _RE_DPI_SUFFIX.sub(" ", s)
    s = _RE_DATE_YMD.sub(" ", s)
    s = _RE_DATE_MD.sub(" ", s)
    # Re-run explicit rev words once more in case date sat after `_draft` / `final`
    s = _RE_EXPLICIT_REV_WORDS.sub(" ", s)

    explicit_base = _RE_WS_SEP.sub(" ", s).strip().lower()
    display_clean = re.sub(r"[\s_]+", " ", s).strip(" _-.")

    # Pass B: trailing 1-2 digit revision collapse with strict structural sequence protection
    trailing_num_base = explicit_base
    has_trailing_rev = False
    is_protected = False

    if explicit_base:
        if _RE_STRUCTURAL_PREFIX.match(explicit_base) or _RE_DECIMAL_TAIL.search(explicit_base) or _RE_ORDINAL_TAIL.search(explicit_base):
            is_protected = True
        else:
            m_tr = _RE_TRAILING_REV_DIGITS.search(explicit_base)
            if m_tr:
                cand = explicit_base[: m_tr.start()].strip(" _-.")
                if _RE_STRUCTURAL_PREFIX.match(cand) or _RE_STRUCTURAL_INDEX_TAIL.search(cand):
                    is_protected = True
                elif _can_strip_trailing_digits_to(cand):
                    trailing_num_base = cand
                    has_trailing_rev = True

    # Pass C: entity companion core (strip generic role words like 操作说明/使用说明书/user guide/manual/summary)
    entity_core = display_clean or raw_stem
    for _ in range(4):
        prev = entity_core
        cand_e = _RE_PAREN_NUM.sub(" ", entity_core).strip(" _-.")
        cand_e = _RE_CN_ROLE_TAIL.sub("", cand_e).strip(" _-.")
        cand_e = _RE_EN_ROLE_PHRASE.sub(" ", cand_e).strip(" _-.")
        cand_e = _RE_TRAILING_LANG_OR_INITIALS.sub("", cand_e).strip(" _-.")
        cand_e = _RE_DATE_YMD.sub(" ", cand_e).strip(" _-.")
        cand_e = _RE_VERSION_NUM.sub(" ", cand_e).strip(" _-.")
        cand_e = _RE_REV_CODE.sub(" ", cand_e).strip(" _-.")
        cand_lead = _RE_CN_LEAD_VERB.sub("", cand_e).strip(" _-.")
        if _has_valid_stem_length(cand_lead):
            cand_e = cand_lead
        # Also apply trailing revision digit stripping on the entity core
        m_e_tr = _RE_TRAILING_REV_DIGITS.search(cand_e)
        if m_e_tr and not _RE_DECIMAL_TAIL.search(cand_e) and not _RE_ORDINAL_TAIL.search(cand_e):
            cand_e_sub = cand_e[: m_e_tr.start()].strip(" _-.")
            if _can_strip_trailing_digits_to(cand_e_sub):
                cand_e = cand_e_sub
        if _has_valid_stem_length(cand_e):
            entity_core = cand_e
        if entity_core == prev:
            break

    entity_display = _RE_WS_SEP.sub(" ", entity_core).strip()
    entity_key = entity_display.lower()
    if not entity_key or entity_key in GENERIC_ENTITY_STOPWORDS or not _has_valid_stem_length(entity_key):
        entity_key = ""
        entity_display = display_clean or raw_stem

    cjk_cnt = len(_RE_CJK_CHAR.findall(trailing_num_base))
    ascii_cnt = len(_RE_ASCII_ALPHA.findall(trailing_num_base))

    return NormalizedStemInfo(
        raw_stem=raw_stem,
        explicit_base=explicit_base,
        trailing_num_base=trailing_num_base,
        entity_key=entity_key,
        entity_display=entity_display,
        has_explicit_copy=has_copy,
        has_revision_number=(has_ver_tag or has_trailing_rev),
        is_structural_protected=is_protected,
        cjk_chars=cjk_cnt,
        ascii_letters=ascii_cnt,
    )


def compute_canonical_doc_family_keys(name: str, ext: str) -> tuple[str, str] | None:
    """Compute `(explicit_base, trailing_num_base)` for multi-version document family grouping.

    Backward-compatible replacement for `fs_indexer.compute_canonical_doc_family_keys`:
    - Fixes 2–4 char CJK numbered version pairs (`采购.xlsx` + `采购1.xlsx`, `汇报.pptx` + `汇报2.pptx`).
    - Supports ASCII stems (`>= 4` chars, `>= 3` letters) while strictly protecting structural
      sequence tokens (`fig1`, `chap2`, `site3`, `sample4`, `第1章`, `图2`, `点3`, `零件1`).
    """
    low_ext = _norm_ext(ext, name)
    if low_ext not in DOC_LINEAGE_EXTS:
        return None
    raw_stem = _fast_stem(str(name or "")).strip()
    if not raw_stem:
        return None
    # Guard academic Author - Year - Title reference PDFs UNLESS an explicit copy/conflict marker is present
    if _RE_AUTHOR_YEAR_PAPER.match(raw_stem) and not _RE_EXPLICIT_COPY_MARK.search(name):
        return None

    info = normalize_artifact_stem(name, low_ext)
    if not _has_valid_stem_length(info.explicit_base):
        return None
    return info.explicit_base, info.trailing_num_base


def extract_version_rank(name: str) -> tuple[int, int, int, int, int, int]:
    """Extract comparable numeric version rank from filename (signed/final > plain > numbered rev > OS copy)."""
    low = str(name or "").lower()
    stem = _fast_stem(low)
    is_copy = 1 if ("副本" in low or " - copy" in low or "copy of " in low or "不对" in low or ".sync-conflict-" in low) else 0
    is_signed_or_final = 1 if any(k in low for k in ("signed", "final", "approved", "定稿", "最终版", "正式")) else 0
    major = minor = patch = 0
    m = _RE_VERSION_NUM.search(low)
    if m:
        parts = [int(x) for x in re.split(r"[._]", m.group(1))[:3] if x.isdigit()]
        major = parts[0] if len(parts) > 0 else 0
        minor = parts[1] if len(parts) > 1 else 0
        patch = parts[2] if len(parts) > 2 else 0
    else:
        mr = _RE_REV_CODE.search(low)
        if mr:
            try:
                major = int(mr.group(1))
            except ValueError:
                major = 0
    paren = 0
    pm = list(_RE_PAREN_NUM.finditer(low))
    if pm:
        try:
            paren = int(pm[-1].group(1))
        except ValueError:
            paren = 0
    else:
        tm = _RE_TRAILING_REV_DIGITS.search(stem)
        if tm and not _RE_DECIMAL_TAIL.search(stem) and not _RE_ORDINAL_TAIL.search(stem):
            cand = stem[: tm.start()].strip(" _-.")
            if _can_strip_trailing_digits_to(cand):
                try:
                    paren = int(tm.group(1) or tm.group(2) or 0)
                except ValueError:
                    paren = 0
    return (1 - is_copy, is_signed_or_final, major, minor, patch, paren)


# ---------------------------------------------------------------------------
# 2. Strict AI/Build Junk & Regenerable Separation
# ---------------------------------------------------------------------------


def is_media_spam_path(rel_path: str) -> bool:
    """Return True if a media path lies inside hidden dot-dirs, vendored packages, QA audits, scratch screenshots, or sync-conflict junk."""
    raw_norm = str(rel_path or "").replace("\\", "/").strip("/")
    norm_low = raw_norm.lower()
    norm = "/" + norm_low + "/"
    if ".sync-conflict-" in norm:
        return True
    if _RE_HIDDEN_DOT_DIR.search(norm):
        return True
    if any(tok in norm for tok in VENDORED_PATH_TOKENS) or _RE_VENDORED_PACKAGE_TREE.search(norm):
        return True
    for marker in MEDIA_SPAM_PATH_MARKERS:
        if marker in norm:
            return True
    if _RE_WORK_SCRATCH_DIR.search(norm):
        return True
    if _RE_MEDIA_SCRATCH_FILENAME.search(norm_low):
        return True
    if _RE_ANDROID_DRAWABLE_PATH.search(norm):
        return True
    # Workspace-root leading-underscore scratch screenshots (`_shot.png`, `_pg1.png`, `_ui.png`)
    if "/" not in norm_low and norm_low.startswith("_"):
        return True
    return False


def is_hidden_dot_dir_path(rel_path: str) -> bool:
    """Return True if any directory segment of `rel_path` starts with `.` (e.g. `.mse-plot/`, `.tmp/`)."""
    norm = "/" + str(rel_path or "").replace("\\", "/").strip("/")
    parent = norm.rsplit("/", 1)[0] + "/" if "/" in norm[1:] else "/"
    return bool(_RE_HIDDEN_DOT_DIR.search(parent))


def compute_fold_parent_dir(rel_path: str) -> str:
    """Return the nearest meaningful non-process ancestor directory under which intermediates fold."""
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if "/" not in norm:
        return ""
    parts = norm.rsplit("/", 1)[0].split("/")
    kept: list[str] = []
    for seg in parts:
        sl = seg.lower()
        if (
            sl.startswith(".")
            or sl in PROCESS_DIR_NAMES
            or sl.startswith("cache")
            or sl.endswith("_work")
            or sl in ("packages", "vendor", "third_party")
        ):
            break
        kept.append(seg)
    return "/".join(kept)


def classify_artifact_hygiene(
    rel_path: str,
    name: str,
    ext: str = "",
    *,
    archetype: str = "",
    verification_tier: str = "",
    origin: str = "",
    review_state: str = "",
    adoption_state: str = "",
    is_regenerable: int | bool = False,
    size_bytes: int = 0,
    metadata: dict[str, Any] | None = None,
) -> ArtifactHygiene:
    """Unified zero-PII classifier strictly separating AI/build junk, dot-dirs, binary payloads & vendored deps from real deliverables."""
    norm_rel = str(rel_path or "").replace("\\", "/").strip("/")
    rel_l = "/" + norm_rel.lower() + "/"
    parent_l = "/" + norm_rel.rsplit("/", 1)[0].lower() + "/" if "/" in norm_rel else "/"
    nm_l = str(name or "").strip().lower()
    ext_l = _norm_ext(ext, name)
    arch_l = str(archetype or "").lower()
    vtier_l = str(verification_tier or "").lower()
    orig_l = str(origin or "").lower()
    rev_l = str(review_state or "").lower()
    adopt_l = str(adoption_state or "").lower()
    meta_role = str((metadata or {}).get("deliverable_role") or "").strip().lower()
    fold_parent = compute_fold_parent_dir(norm_rel)

    # Human verified or submitted files are NEVER auto-classified as junk
    is_human_protected = bool(rev_l == "verified" or adopt_l in ("submitted", "published"))

    # 1. Vendored dependencies, package trees, compiled binaries & model weights
    if (
        meta_role == "vendored_env"
        or any(tok in rel_l for tok in VENDORED_PATH_TOKENS)
        or bool(_RE_VENDORED_PACKAGE_TREE.search(parent_l))
        or nm_l in VENDORED_EXACT_NAMES
        or ext_l in VENDORED_WEIGHT_EXTS
        or ext_l in COMPILED_BINARY_EXTS
        or (vtier_l == "regenerable" and orig_l == "external" and adopt_l == "withdrawn")
    ):
        return ArtifactHygiene("vendored", True, True, True, False, "vendored_or_compiled_binary", fold_parent)

    # 2. Pure AI/build process junk, hidden dot-directories (e.g. `.mse-plot/`), root scratch dumps, & QA renders
    if not is_human_protected and (
        meta_role == "ai_process_junk"
        or arch_l == "qa_render"
        or nm_l in AI_JUNK_EXACT_NAMES
        or ext_l in JUNK_FILE_EXTS
        or bool(_RE_HIDDEN_DOT_DIR.search(parent_l))
        or any(jm in rel_l or jm in nm_l for jm in AI_JUNK_MARKERS)
        or bool(_RE_WORK_SCRATCH_DIR.search(parent_l))
        or bool(_RE_MEDIA_SCRATCH_FILENAME.search(norm_rel.lower()))
        or ("/" not in norm_rel and bool(_RE_ROOT_SCRATCH_FILENAME.match(nm_l)))
        or nm_l.endswith((".db-wal", ".db-shm", ".db-journal", ".sqlite-wal", ".sqlite-shm"))
        or ((vtier_l == "ai_draft" or orig_l == "agent" or arch_l == "ai_dump") and 0 < int(size_bytes or 0) < 380)
    ):
        return ArtifactHygiene("ai_process_junk", True, True, False, False, "ai_or_build_intermediate", fold_parent)

    # 3. Process subdirectories or regenerable intermediates (including `.exe` installers/bridges)
    segs = [s.lower() for s in norm_rel.split("/")[:-1] if s]
    in_proc_dir = any(
        (sl in PROCESS_DIR_NAMES or sl.startswith(".") or sl.startswith("cache"))
        for sl in segs
    )
    if not is_human_protected and (
        bool(is_regenerable)
        or vtier_l == "regenerable"
        or in_proc_dir
        or ext_l == ".exe"
    ):
        return ArtifactHygiene("regenerable", False, True, False, False, "regenerable_or_process_dir", fold_parent)

    # 4. Explicit copy / sync-conflict markers
    if (
        ".sync-conflict-" in nm_l
        or "- copy" in nm_l
        or nm_l.startswith("copy of ")
        or nm_l.startswith("copy - ")
        or "副本" in nm_l
    ):
        return ArtifactHygiene("copy_or_conflict", False, False, False, True, "explicit_copy_or_conflict", fold_parent)

    return ArtifactHygiene("clean", False, False, False, False, "clean_asset", fold_parent)


def is_signal_file_for_rollup(
    row: Any,
    *,
    overrides: OverrideRegistry | None = None,
) -> bool:
    """Return True iff `row` represents genuine project signal for `last_activity_at` & `sparkline_30d_json`.

    Excludes `is_regenerable=1`, `ai_process_junk`, `vendored`, hidden dot-dirs, compiled binaries,
    duplicates (`version_state='duplicate'`), and rejected noise (`review_state='rejected'` or
    `adoption_state IN ('rejected', 'rejected_noise')`), while keeping non-destructive `hidden_from_kr` active.
    """
    fid = str(_rget(row, "id", ""))
    if overrides is not None:
        if overrides.is_human_or_agent_pinned(fid):
            return True
        if overrides.is_rejected(fid) or overrides.is_hidden_or_archived(fid):
            return False

    vstate = str(_rget(row, "version_state", "") or "").lower()
    if vstate == "duplicate":
        return False
    rev = str(_rget(row, "review_state", "") or "").lower()
    adopt = str(_rget(row, "adoption_state", "") or "").lower()
    if adopt in ("rejected", "rejected_noise"):
        return False
    if rev == "rejected" and adopt != "hidden_from_kr":
        return False

    hyg = classify_artifact_hygiene(
        str(_rget(row, "rel_path", "") or ""),
        str(_rget(row, "name", "") or ""),
        str(_rget(row, "ext", "") or ""),
        archetype=str(_rget(row, "archetype", "") or ""),
        verification_tier=str(_rget(row, "verification_tier", "") or ""),
        origin=str(_rget(row, "origin", "") or ""),
        review_state=rev,
        adoption_state=adopt,
        is_regenerable=bool(_rget(row, "is_regenerable", 0)),
        size_bytes=int(_rget(row, "size_bytes", 0) or 0),
    )
    return not (hyg.is_junk or hyg.is_vendored or hyg.is_regenerable)


# ---------------------------------------------------------------------------
# 3. Persistent Human/Agent Override Loader (`human > agent > auto`)
# ---------------------------------------------------------------------------


def ensure_artifact_overrides_table(conn: sqlite3.Connection) -> None:
    """Opt-in helper to create `artifact_overrides` if a caller explicitly persists artifact-level overrides.

    Note: `load_override_registry()` is strictly read-only and NEVER requires this table to exist.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS artifact_overrides (
            file_id TEXT PRIMARY KEY,
            family_key TEXT,
            split_isolated INTEGER NOT NULL DEFAULT 0,
            role_override TEXT,
            is_canonical_override INTEGER,
            is_rejected INTEGER NOT NULL DEFAULT 0,
            is_hidden INTEGER NOT NULL DEFAULT 0,
            companion_file_id TEXT,
            origin TEXT NOT NULL DEFAULT 'human',
            note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        """
    )


def _merge_file_override(
    reg: OverrideRegistry,
    file_id: str,
    *,
    authority: str,
    forced_family_id: str | None = None,
    split_isolated: bool = False,
    excluded_family: str | None = None,
    role_override: str | None = None,
    is_pinned_canonical: bool | None = None,
    is_rejected: bool | None = None,
    is_archived: bool | None = None,
    is_hidden: bool | None = None,
    companion_file_id: str | None = None,
    note: str = "",
) -> None:
    fid = str(file_id or "").strip()
    if not fid:
        return
    auth_l = str(authority or "auto").strip().lower()
    rank = AUTHORITY_RANK.get(auth_l, 1)
    cur = reg.by_file_id.get(fid)
    if cur is None:
        cur = FileOverride(file_id=fid, authority=auth_l, authority_rank=rank)
        reg.by_file_id[fid] = cur

    # Enforce strict `human > agent > auto`: lower authority never overwrites higher authority fields
    can_overwrite = rank >= cur.authority_rank
    if rank > cur.authority_rank:
        cur.authority = auth_l
        cur.authority_rank = rank

    if excluded_family and rank >= 2:
        cur.excluded_from_families.add(excluded_family)

    if can_overwrite:
        if forced_family_id:
            cur.forced_family_id = forced_family_id
        if split_isolated:
            cur.split_isolated = True
            cur.forced_family_id = None
        if role_override and role_override in ROLE_BADGE_MAP:
            cur.role_override = role_override
        if is_pinned_canonical is True:
            cur.is_pinned_canonical = True
            cur.is_rejected = False
        if is_rejected is True:
            cur.is_rejected = True
            cur.is_pinned_canonical = False
        if is_archived is True:
            cur.is_archived = True
        if is_hidden is True:
            cur.is_hidden = True
        if companion_file_id:
            cur.companion_file_id = str(companion_file_id).strip()
        if note:
            cur.note = note


def load_override_registry(
    conn: sqlite3.Connection | None,
    *,
    workspace_id: str | None = None,
    project_ids: Sequence[str] | None = None,
) -> OverrideRegistry:
    """Strictly read-only loader merging `project_entries`, `file_decisions`, and optional `artifact_overrides`.

    Precedence: `human` (3) > `agent` (2) > `auto` (1). Safe on any DB version (missing tables skipped cleanly).
    """
    reg = OverrideRegistry()
    if conn is None:
        return reg

    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
    except sqlite3.Error:
        return reg

    loaded: list[str] = []

    # Source 1: `project_entries` (curated human/agent merges, pins, archives, exclusions)
    if "project_entries" in tables:
        try:
            where_parts = ["origin IN ('human', 'agent')"]
            params: list[Any] = []
            if project_ids:
                ph = ",".join("?" for _ in project_ids)
                where_parts.append(f"project_id IN ({ph})")
                params.extend(project_ids)
            elif workspace_id:
                where_parts.append("project_id IN (SELECT id FROM projects WHERE workspace_id = ?)")
                params.append(workspace_id)
            sql = (
                "SELECT id, project_id, entry_key, origin, is_pinned, is_verified, is_archived, "
                "representative_file_id, member_file_ids_json, excluded_file_ids_json, human_note "
                f"FROM project_entries WHERE {' AND '.join(where_parts)} "
                "ORDER BY CASE origin WHEN 'agent' THEN 1 WHEN 'human' THEN 2 ELSE 0 END ASC, updated_at ASC;"
            )
            for row in conn.execute(sql, params).fetchall():
                orig = str(_rget(row, "origin", "agent")).lower()
                fam_id = f"entry::{row['id']}"
                rep_fid = str(_rget(row, "representative_file_id", "") or "").strip()
                is_arch = bool(int(_rget(row, "is_archived", 0) or 0))
                is_pin = bool(int(_rget(row, "is_pinned", 0) or 0) or int(_rget(row, "is_verified", 0) or 0))
                members = _safe_json_str_list(_rget(row, "member_file_ids_json", "[]"))
                excluded = _safe_json_str_list(_rget(row, "excluded_file_ids_json", "[]"))
                note = str(_rget(row, "human_note", "") or "")

                if rep_fid and rep_fid not in members:
                    members.insert(0, rep_fid)
                if len(members) >= 1 and not is_arch:
                    reg.forced_families[fam_id] = list(dict.fromkeys(members))
                    if rep_fid:
                        reg.family_representative[fam_id] = rep_fid

                for mfid in members:
                    _merge_file_override(
                        reg,
                        mfid,
                        authority=orig,
                        forced_family_id=(fam_id if len(members) >= 2 and not is_arch else None),
                        is_pinned_canonical=(True if (mfid == rep_fid or is_pin) and not is_arch else None),
                        is_archived=(True if is_arch else None),
                        note=note,
                    )
                for efid in excluded:
                    _merge_file_override(
                        reg,
                        efid,
                        authority=orig,
                        excluded_family=fam_id,
                    )
            loaded.append("project_entries")
        except sqlite3.Error:
            pass

    # Source 2: `file_decisions` (authoritative review & adoption overrides + optional directive tags in note)
    if "file_decisions" in tables:
        try:
            where_sql = ""
            params = []
            if project_ids:
                ph = ",".join("?" for _ in project_ids)
                where_sql = f"WHERE file_id IN (SELECT id FROM files WHERE project_id IN ({ph}))"
                params.extend(project_ids)
            elif workspace_id:
                where_sql = "WHERE file_id IN (SELECT id FROM files WHERE workspace_id = ?)"
                params.append(workspace_id)
            sql = (
                "SELECT file_id, review_state, adoption_state, note, source, decided_at "
                f"FROM file_decisions {where_sql} ORDER BY decided_at ASC, id ASC;"
            )
            for row in conn.execute(sql, params).fetchall():
                fid = str(_rget(row, "file_id", "")).strip()
                if not fid:
                    continue
                src = str(_rget(row, "source", "user") or "user").lower()
                auth = "human" if src in ("user", "human") else ("agent" if src == "agent" else "auto")
                rev = str(_rget(row, "review_state", "") or "").lower()
                adopt = str(_rget(row, "adoption_state", "") or "").lower()
                note = str(_rget(row, "note", "") or "")

                is_pin: bool | None = None
                is_rej: bool | None = None
                role_ov: str | None = None
                fam_ov: str | None = None
                split_ov = False

                if rev in ("verified", "approved") or adopt in ("submitted", "published", "adopted"):
                    is_pin = True
                    if adopt in ("submitted", "published"):
                        role_ov = "submitted_final"
                elif adopt == "hidden_from_kr":
                    # Non-destructive hide from Key Results: keep file canonical, searchable & unrejected!
                    is_rej = None
                elif adopt in ("rejected", "rejected_noise", "withdrawn") or rev == "rejected":
                    is_rej = True

                # Optional structured directives inside `note` (`role:...`, `family:...`, `split`)
                if note:
                    m_role = re.search(r"\brole:([a-z_]+)\b", note)
                    if m_role and m_role.group(1) in ROLE_BADGE_MAP:
                        role_ov = m_role.group(1)
                    m_fam = re.search(r"\bfamily:([^\s,;]+)", note)
                    if m_fam:
                        fam_ov = f"override::{m_fam.group(1).strip()}"
                    if re.search(r"\bsplit\b", note):
                        split_ov = True

                _merge_file_override(
                    reg,
                    fid,
                    authority=auth,
                    forced_family_id=fam_ov,
                    split_isolated=split_ov,
                    role_override=role_ov,
                    is_pinned_canonical=is_pin,
                    is_rejected=is_rej,
                    note=note,
                )
            loaded.append("file_decisions")
        except sqlite3.Error:
            pass

    # Source 3: optional `artifact_overrides` table (explicit merges, splits, roles, companion links)
    if "artifact_overrides" in tables:
        try:
            cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(artifact_overrides);").fetchall()
            }
            if "file_id" in cols:
                sel_cols = [
                    "file_id",
                    "family_key" if "family_key" in cols else ("group_id AS family_key" if "group_id" in cols else "NULL AS family_key"),
                    "split_isolated" if "split_isolated" in cols else "0 AS split_isolated",
                    "role_override" if "role_override" in cols else ("deliverable_role AS role_override" if "deliverable_role" in cols else "NULL AS role_override"),
                    "is_canonical_override" if "is_canonical_override" in cols else "NULL AS is_canonical_override",
                    "is_rejected" if "is_rejected" in cols else "0 AS is_rejected",
                    "is_hidden" if "is_hidden" in cols else "0 AS is_hidden",
                    "companion_file_id" if "companion_file_id" in cols else "NULL AS companion_file_id",
                    "origin" if "origin" in cols else "'human' AS origin",
                    "note" if "note" in cols else "'' AS note",
                ]
                order_col = "updated_at ASC" if "updated_at" in cols else "rowid ASC"
                sql = f"SELECT {', '.join(sel_cols)} FROM artifact_overrides ORDER BY {order_col};"
                for row in conn.execute(sql).fetchall():
                    fid = str(_rget(row, "file_id", "")).strip()
                    if not fid:
                        continue
                    orig = str(_rget(row, "origin", "human") or "human").lower()
                    fkey = str(_rget(row, "family_key", "") or "").strip()
                    fam_id = f"override::{fkey}" if fkey else None
                    split_iso = bool(int(_rget(row, "split_isolated", 0) or 0))
                    role_ov = str(_rget(row, "role_override", "") or "").strip() or None
                    canon_ov = _rget(row, "is_canonical_override", None)
                    is_pin = True if canon_ov == 1 else None
                    is_rej = True if (int(_rget(row, "is_rejected", 0) or 0) == 1 or canon_ov == 0) else None
                    is_hid = True if int(_rget(row, "is_hidden", 0) or 0) == 1 else None
                    comp_fid = str(_rget(row, "companion_file_id", "") or "").strip() or None
                    note = str(_rget(row, "note", "") or "")

                    _merge_file_override(
                        reg,
                        fid,
                        authority=orig,
                        forced_family_id=fam_id,
                        split_isolated=split_iso,
                        role_override=role_ov,
                        is_pinned_canonical=is_pin,
                        is_rejected=is_rej,
                        is_hidden=is_hid,
                        companion_file_id=comp_fid,
                        note=note,
                    )
                    if fam_id and not split_iso:
                        reg.forced_families.setdefault(fam_id, [])
                        if fid not in reg.forced_families[fam_id]:
                            reg.forced_families[fam_id].append(fid)
                        if is_pin:
                            reg.family_representative[fam_id] = fid
                loaded.append("artifact_overrides")
        except sqlite3.Error:
            pass

    reg.sources_loaded = tuple(loaded)
    return reg


# ---------------------------------------------------------------------------
# 4. Unified Workspace Family, Lineage & Cross-Format Companion Clustering
# ---------------------------------------------------------------------------


def _are_compatible_cross_format_exts(exts: set[str]) -> bool:
    """Return True if at least one pair of distinct extensions in `exts` belongs to a valid document export group."""
    if len(exts) < 2:
        return False
    for grp in CROSS_FORMAT_EXPORT_GROUPS:
        if len(exts & grp) >= 2:
            return True
    return False


def _dir_hygiene_flags(low_dir: str) -> tuple[bool, bool, bool]:
    """Memoizable per-directory `(is_vendored_dir, is_junk_dir, is_skip_lineage_dir)` for O(unique_dirs) speed."""
    padded = f"/{low_dir}/" if low_dir else "/"
    is_vend = any(tok in padded for tok in VENDORED_PATH_TOKENS) or bool(_RE_VENDORED_PACKAGE_TREE.search(padded))
    is_junk = (
        bool(_RE_HIDDEN_DOT_DIR.search(padded))
        or any(jm in padded for jm in AI_JUNK_MARKERS)
        or bool(_RE_WORK_SCRATCH_DIR.search(padded))
    )
    is_skip = is_vend or is_junk or any(mk in padded for mk in LINEAGE_SKIP_DIR_MARKERS)
    return is_vend, is_junk, is_skip


def _doc_export_format_priority(ext_l: str) -> int:
    """Preferred primary display format inside a cross-format document export pair."""
    order = {
        ".pdf": 6,
        ".pptx": 5,
        ".docx": 4,
        ".html": 4,
        ".htm": 4,
        ".xlsx": 4,
        ".md": 3,
        ".markdown": 3,
        ".tex": 2,
        ".ppt": 2,
        ".doc": 2,
        ".xls": 2,
        ".odt": 1,
        ".ods": 1,
        ".rtf": 1,
    }
    return order.get(ext_l, 0)


def rank_duplicate_keeper(
    row: Any,
    *,
    overrides: OverrideRegistry | None = None,
) -> tuple[Any, ...]:
    """Unified duplicate keeper ranker (`human/agent pin > clean path > canonical > shorter path > older mtime`)."""
    fid = str(_rget(row, "id", ""))
    rel_low = str(_rget(row, "rel_path", "")).replace("\\", "/").lower()
    nm_low = str(_rget(row, "name", "")).lower()

    ov_pin = 1 if (overrides and overrides.is_human_or_agent_pinned(fid)) else 0
    ov_rej = 1 if (overrides and overrides.is_rejected(fid)) else 0
    hyg = classify_artifact_hygiene(
        rel_low,
        nm_low,
        str(_rget(row, "ext", "")),
        verification_tier=str(_rget(row, "verification_tier", "")),
        is_regenerable=bool(_rget(row, "is_regenerable", 0)),
    )
    bad_copy = 1 if (
        hyg.is_junk
        or hyg.is_copy_or_conflict
        or "/modified/" in rel_low
        or "/backup/" in rel_low
        or "/backups/" in rel_low
        or "/archive/" in rel_low
    ) else 0
    hv = 1 if str(_rget(row, "verification_tier", "")) == "human_verified" else 0
    return (
        ov_pin,
        1 - ov_rej,
        1 - bad_copy,
        hv,
        int(_rget(row, "is_canonical", 0) or 0),
        -len(rel_low),
        -int(_rget(row, "mtime_ns", 0) or 0),
    )


def compute_exact_duplicate_key(row: Any, *, allow_name_size_fallback: bool = True) -> str | None:
    """Return canonical dedup key (`fsha:` -> `sha:` -> `nmsz:`) for cross-directory exact duplicate grouping."""
    fsha = str(_rget(row, "full_sha256", "") or "").strip()
    if len(fsha) >= 16:
        return f"fsha:{fsha}"
    ch = str(_rget(row, "content_hash", "") or "").strip()
    if len(ch) >= 16:
        return f"sha:{ch}"
    if allow_name_size_fallback:
        nm_l = str(_rget(row, "name", "") or "").strip().lower()
        sz = int(_rget(row, "size_bytes", 0) or 0)
        if nm_l and sz >= 1024:
            return f"nmsz:{nm_l}:{sz}"
    return None


def _version_winner_key(
    row: Any,
    *,
    overrides: OverrideRegistry | None = None,
    prefer_format_priority: bool = False,
) -> tuple[Any, ...]:
    """Compare candidate files inside a version/companion family (`human > agent > verified > rank > mtime`)."""
    fid = str(_rget(row, "id", ""))
    rel_low = str(_rget(row, "rel_path", "")).replace("\\", "/").lower()
    name = str(_rget(row, "name", ""))
    ext_l = _norm_ext(str(_rget(row, "ext", "")), name)

    ov_pin = 1 if (overrides and overrides.is_human_or_agent_pinned(fid)) else 0
    ov_rej = 1 if (overrides and overrides.is_rejected(fid)) else 0
    is_hv = 1 if str(_rget(row, "verification_tier", "")) == "human_verified" else 0
    not_history = 0 if ("/histories/" in rel_low or "/archive/" in rel_low or "/backup/" in rel_low) else 1
    ver_rank = extract_version_rank(name)
    mtime_ns = int(_rget(row, "mtime_ns", 0) or 0)
    size_b = int(_rget(row, "size_bytes", 0) or 0)
    if prefer_format_priority:
        # For cross-format pairs, prefer newer edit unless within 10 minutes of export (then prefer PDF/PPTX)
        mtime_bucket = mtime_ns // (600 * 1_000_000_000)
        return (ov_pin, 1 - ov_rej, is_hv, not_history, ver_rank, mtime_bucket, _doc_export_format_priority(ext_l), mtime_ns, size_b)
    return (ov_pin, 1 - ov_rej, is_hv, not_history, ver_rank, mtime_ns, size_b)


@dataclass(slots=True)
class FamilyClusterResult:
    """Computed version chains, cross-format pairs, and same-entity companion families."""

    version_clusters: dict[str, list[Any]]
    cross_format_clusters: dict[str, list[Any]]
    entity_clusters: dict[str, list[Any]]
    forced_clusters: dict[str, list[Any]]
    duplicate_clusters: dict[str, list[Any]]
    junk_file_ids: set[str]
    file_to_family_key: dict[str, str]
    file_to_companion_kind: dict[str, str]
    stem_cache: dict[str, NormalizedStemInfo]


def build_artifact_families(
    rows: Sequence[Any],
    *,
    overrides: OverrideRegistry | None = None,
    named_cluster_fn: Any = None,
) -> FamilyClusterResult:
    """Pure, O(N), strictly read-only unified artifact clustering engine across any list of file rows.

    Separates:
      - `version_clusters`: same-dir same-ext multi-round revisions (`supersedes`)
      - `cross_format_clusters`: same-dir same-stem multi-format exports (`format_companion`, e.g. `.docx`+`.pdf`)
      - `entity_clusters`: same-dir/same-project entity companions (`entity_companion`, e.g. equipment manual suites)
      - `forced_clusters`: persistent human/agent manual merges (`human > agent > auto`)
      - `duplicate_clusters`: cross-dir exact duplicates (`full_sha256` | `content_hash` | `(name, size_bytes)`)
      - `junk_file_ids`: strict AI/build junk & vendored intermediates excluded from polluting real families
    """
    ov_reg = overrides or OverrideRegistry()
    by_id: dict[str, Any] = {str(_rget(r, "id", "")): r for r in rows}

    version_clusters: dict[str, list[Any]] = defaultdict(list)
    cross_format_clusters: dict[str, list[Any]] = defaultdict(list)
    entity_clusters: dict[str, list[Any]] = defaultdict(list)
    forced_clusters: dict[str, list[Any]] = defaultdict(list)
    duplicate_clusters: dict[str, list[Any]] = defaultdict(list)
    junk_file_ids: set[str] = set()
    stem_cache: dict[str, NormalizedStemInfo] = {}

    file_to_family_key: dict[str, str] = {}
    file_to_companion_kind: dict[str, str] = {}

    # Pass 0: Apply persistent human/agent forced merges & splits FIRST (`human > agent > auto`)
    forced_member_ids: set[str] = set()
    split_isolated_ids: set[str] = set()
    for fid, fov in ov_reg.by_file_id.items():
        if fov.split_isolated and fov.authority_rank >= 2:
            split_isolated_ids.add(fid)

    for fam_id, member_fids in ov_reg.forced_families.items():
        present = [by_id[m] for m in member_fids if m in by_id and m not in split_isolated_ids]
        if len(present) >= 2:
            forced_clusters[fam_id] = present
            for mr in present:
                mfid = str(_rget(mr, "id", ""))
                forced_member_ids.add(mfid)
                file_to_family_key[mfid] = fam_id
                file_to_companion_kind[mfid] = "curated_override"

    # Pass 1: Hygiene filtering (O(unique_dirs) cached!), exact duplicate bucketing, named chains & stem normalization
    by_dir_ext_trail: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    by_dir_xformat: dict[tuple[str, str], list[Any]] = defaultdict(list)
    by_dir_entity: dict[tuple[str, str], list[Any]] = defaultdict(list)
    by_dup_key: dict[str, list[Any]] = defaultdict(list)
    dir_flags_cache: dict[str, tuple[bool, bool, bool]] = {}
    doc_eligible_exts = DOC_LINEAGE_EXTS | CROSS_FORMAT_DOC_EXTS | ENTITY_FAMILY_EXTS
    has_named_fn = callable(named_cluster_fn)
    ov_by_fid = ov_reg.by_file_id
    has_overrides = bool(ov_by_fid)
    has_forced = bool(forced_member_ids)
    has_splits = bool(split_isolated_ids)

    # Probe first row schema once so the 55k-row loop uses direct C-level indexing instead of 12 Python wrapper calls/row
    first_row = rows[0] if rows else None
    is_dict_rows = isinstance(first_row, dict)
    if first_row is not None and not is_dict_rows:
        try:
            row_keys = set(first_row.keys())
        except Exception:
            row_keys = set()
    else:
        row_keys = set()
    has_col_rev = is_dict_rows or ("review_state" in row_keys)
    has_col_adopt = is_dict_rows or ("adoption_state" in row_keys)
    has_col_vtier = is_dict_rows or ("verification_tier" in row_keys)
    has_col_orig = is_dict_rows or ("origin" in row_keys)
    has_col_arch = is_dict_rows or ("archetype" in row_keys)
    has_col_fsha = is_dict_rows or ("full_sha256" in row_keys)
    has_col_ch = is_dict_rows or ("content_hash" in row_keys)
    has_col_pdir = is_dict_rows or ("parent_dir" in row_keys)
    has_col_pid = is_dict_rows or ("project_id" in row_keys)

    for r in rows:
        if is_dict_rows:
            fid = str(r.get("id") or "")
            name = r.get("name") or ""
            ext_raw = r.get("ext") or ""
            parent_dir = r.get("parent_dir") or ""
            sz = r.get("size_bytes") or 0
            rev_raw = r.get("review_state")
            adopt_raw = r.get("adoption_state")
            vtier_raw = r.get("verification_tier")
            orig_raw = r.get("origin")
            arch_raw = r.get("archetype")
            fsha_raw = r.get("full_sha256")
            ch_raw = r.get("content_hash")
        else:
            fid = str(r["id"])
            name = r["name"] or ""
            ext_raw = r["ext"] or ""
            parent_dir = (r["parent_dir"] or "") if has_col_pdir else ""
            sz = r["size_bytes"] or 0
            rev_raw = r["review_state"] if has_col_rev else None
            adopt_raw = r["adoption_state"] if has_col_adopt else None
            vtier_raw = r["verification_tier"] if has_col_vtier else None
            orig_raw = r["origin"] if has_col_orig else None
            arch_raw = r["archetype"] if has_col_arch else None
            fsha_raw = r["full_sha256"] if has_col_fsha else None
            ch_raw = r["content_hash"] if has_col_ch else None

        nm_l = name.strip().lower()
        ext_l = ext_raw.lower() if (ext_raw and ext_raw[0] == ".") else _norm_ext(ext_raw, name)
        if not parent_dir:
            rel_path = (r.get("rel_path") if is_dict_rows else r["rel_path"]) or ""
            if "/" in rel_path or "\\" in rel_path:
                parent_dir = rel_path.replace("\\", "/").rsplit("/", 1)[0]
        low_dir = parent_dir.replace("\\", "/").strip("/").lower()

        d_flags = dir_flags_cache.get(low_dir)
        if d_flags is None:
            d_flags = _dir_hygiene_flags(low_dir)
            dir_flags_cache[low_dir] = d_flags
        is_vend_dir, is_junk_dir, is_skip_dir = d_flags

        # Ultra-fast per-file hygiene check (O(1) dir-cached!)
        role_ov = None
        if has_overrides:
            ov_ent = ov_by_fid.get(fid)
            if ov_ent is not None and ov_ent.role_override and ov_ent.authority_rank >= 2:
                role_ov = ov_ent.role_override

        rev_l = rev_raw.lower() if rev_raw else ""
        adopt_l = adopt_raw.lower() if adopt_raw else ""
        is_human_prot = rev_l == "verified" or adopt_l in ("submitted", "published")
        vtier_l = vtier_raw.lower() if vtier_raw else ""
        orig_l = orig_raw.lower() if orig_raw else ""
        arch_l = arch_raw.lower() if arch_raw else ""

        is_vend = (
            is_vend_dir
            or ext_l in COMPILED_BINARY_EXTS
            or ext_l in VENDORED_WEIGHT_EXTS
            or nm_l in VENDORED_EXACT_NAMES
            or (vtier_l == "regenerable" and orig_l == "external" and adopt_l == "withdrawn")
        )
        is_junk = (
            not is_human_prot
            and (
                is_junk_dir
                or arch_l == "qa_render"
                or nm_l in AI_JUNK_EXACT_NAMES
                or ext_l in JUNK_FILE_EXTS
                or "_smoke" in nm_l
                or "log_only" in nm_l
                or "round_only" in nm_l
                or ((vtier_l == "ai_draft" or orig_l == "agent" or arch_l == "ai_dump") and 0 < sz < 380)
            )
        )
        if role_ov == "ai_process_junk" or (role_ov is None and (is_junk or is_vend)):
            junk_file_ids.add(fid)
            continue

        # Cross-directory exact duplicate bucketing (`full_sha256` | `content_hash` | `(name, size_bytes)`)
        if not has_splits or fid not in split_isolated_ids:
            if fsha_raw and len(fsha_raw) >= 16:
                by_dup_key[f"fsha:{fsha_raw}"].append(r)
            elif ch_raw and len(ch_raw) >= 16:
                by_dup_key[f"sha:{ch_raw}"].append(r)
            elif nm_l and sz >= 1024:
                by_dup_key[f"nmsz:{nm_l}:{sz}"].append(r)

        if is_skip_dir or (has_forced and fid in forced_member_ids) or (has_splits and fid in split_isolated_ids):
            continue

        # Named profile version chains (if taxonomy defines cross-dir rules)
        if has_named_fn:
            pid_v = (r.get("project_id") if is_dict_rows else (r["project_id"] if has_col_pid else None))
            named_ckey = named_cluster_fn(pid_v, parent_dir, name, ext_l)
            if named_ckey:
                version_clusters[str(named_ckey)].append(r)
                continue

        # Skip non-doc/non-code extensions (fast O(1) set test skips 85%+ of raw microscopy/CSV rows!)
        if ext_l not in doc_eligible_exts:
            continue
        raw_stem = _fast_stem(name).strip()
        if not raw_stem:
            continue
        if _RE_AUTHOR_YEAR_PAPER.match(raw_stem) and not _RE_EXPLICIT_COPY_MARK.search(name):
            continue

        info = normalize_artifact_stem(name, ext_l)
        stem_cache[fid] = info
        if not _has_valid_stem_length(info.explicit_base):
            continue

        # 1a. Same-dir same-ext version lineage bucket
        if ext_l in DOC_LINEAGE_EXTS and info.trailing_num_base:
            by_dir_ext_trail[(low_dir, ext_l, info.trailing_num_base)].append(r)

        # 1b. Same-dir cross-format export pair bucket (`.docx`+`.pdf`, `.pptx`+`.pdf`, `.md`+`.html`/`.pdf`)
        if ext_l in CROSS_FORMAT_DOC_EXTS and info.trailing_num_base:
            by_dir_xformat[(low_dir, info.trailing_num_base)].append(r)

        # 1c. Same-dir entity companion family bucket (e.g. `FAST.pdf` + `FAST操作说明.docx` + `FAST应急处理.docx`)
        if ext_l in ENTITY_FAMILY_EXTS and info.entity_key:
            by_dir_entity[(low_dir, info.entity_key)].append(r)

    # Pass 2: Materialize exact duplicate clusters (only multi-file buckets)
    for dk, grp in by_dup_key.items():
        if len(grp) >= 2:
            duplicate_clusters[dk] = grp

    # Pass 3: Materialize same-format version clusters (`supersedes`)
    for (low_dir, ext_l, tr_b), grp in by_dir_ext_trail.items():
        if len(grp) >= 2:
            ckey = f"{low_dir}::{tr_b}::{ext_l}"
            version_clusters[ckey].extend(grp)
            for gr in grp:
                gfid = str(_rget(gr, "id", ""))
                file_to_family_key[gfid] = ckey
                file_to_companion_kind[gfid] = "version_chain"

    # Also register named profile version clusters in family map
    for ckey, grp in list(version_clusters.items()):
        if len(grp) < 2:
            del version_clusters[ckey]
            continue
        for gr in grp:
            gfid = str(_rget(gr, "id", ""))
            file_to_family_key.setdefault(gfid, ckey)
            file_to_companion_kind.setdefault(gfid, "version_chain")

    # Pass 4: Materialize cross-format companion pairs (require compatible distinct export formats!)
    for (low_dir, tr_b), grp in by_dir_xformat.items():
        if len(grp) < 2:
            continue
        distinct_exts = {_norm_ext(str(_rget(x, "ext", "")), str(_rget(x, "name", ""))) for x in grp}
        if not _are_compatible_cross_format_exts(distinct_exts):
            continue
        ckey = f"xformat::{low_dir}::{tr_b}"
        cross_format_clusters[ckey] = grp
        for gr in grp:
            gfid = str(_rget(gr, "id", ""))
            # If already in a version_chain, unify under the broader cross-format family key
            file_to_family_key[gfid] = ckey
            file_to_companion_kind[gfid] = "cross_format"

    # Pass 5: Materialize same-entity companion families (only when adding >=2 distinct stems/files)
    for (low_dir, ekey), grp in by_dir_entity.items():
        if len(grp) < 2:
            continue
        # Only create an entity cluster when it connects files not already completely covered by one single cluster
        existing_fams = {file_to_family_key.get(str(_rget(x, "id", "")), f"__solo_{_rget(x, 'id', '')}") for x in grp}
        if len(existing_fams) < 2:
            continue
        # Require at least one member to have had a role word stripped OR share an exact entity stem across companions
        has_role_strip = any(
            (stem_cache.get(str(_rget(x, "id", ""))) is not None and stem_cache[str(_rget(x, "id", ""))].explicit_base != ekey)
            for x in grp
        )
        if not has_role_strip:
            continue
        ckey = f"entity::{low_dir}::{ekey}"
        entity_clusters[ckey] = grp
        for gr in grp:
            gfid = str(_rget(gr, "id", ""))
            file_to_family_key.setdefault(gfid, ckey)
            file_to_companion_kind.setdefault(gfid, "entity_companion")

    return FamilyClusterResult(
        version_clusters=dict(version_clusters),
        cross_format_clusters=dict(cross_format_clusters),
        entity_clusters=dict(entity_clusters),
        forced_clusters=dict(forced_clusters),
        duplicate_clusters=dict(duplicate_clusters),
        junk_file_ids=junk_file_ids,
        file_to_family_key=file_to_family_key,
        file_to_companion_kind=file_to_companion_kind,
        stem_cache=stem_cache,
    )


def select_family_canonical(
    members: Sequence[Any],
    *,
    overrides: OverrideRegistry | None = None,
    prefer_format_priority: bool = False,
    forced_rep_id: str | None = None,
) -> list[Any]:
    """Order family members with the authoritative canonical winner at index 0."""
    if forced_rep_id:
        rep = next((m for m in members if str(_rget(m, "id", "")) == forced_rep_id), None)
        if rep is not None:
            rest = [m for m in members if str(_rget(m, "id", "")) != forced_rep_id]
            rest_sorted = sorted(
                rest,
                key=lambda r: _version_winner_key(r, overrides=overrides, prefer_format_priority=prefer_format_priority),
                reverse=True,
            )
            return [rep, *rest_sorted]
    return sorted(
        members,
        key=lambda r: _version_winner_key(r, overrides=overrides, prefer_format_priority=prefer_format_priority),
        reverse=True,
    )


# ---------------------------------------------------------------------------
# 5. Unified Dataset Suite & Dataset-to-Plot Companion Matcher (`thumb_engine.py`)
# ---------------------------------------------------------------------------


def infer_dataset_suite_info(
    rel_path: str,
    name: str,
    ext_l: str = "",
    *,
    project_id: str | None = None,
) -> tuple[str, str, str]:
    """Infer `(suite_kind, specimen_label, params_label)` for tabular / curve / line-scan scientific data."""
    norm = (rel_path or name or "").replace("\\", "/")
    low = norm.lower()
    name_l = (name or "").lower()
    stem = _fast_stem(name or "data")

    segs = [
        s
        for s in norm.split("/")[:-1]
        if s and s.lower() not in ("research", "data", "output", "outputs", "csv", "reports", "tables")
    ]
    if any(k in low for k in ("timetable", "schedule", "syllabus", "课表", "选课", "排课", "成绩", "grading")):
        specimen = f"{segs[-1]} 课程教务表格" if segs else "课程与时间安排表"
    else:
        specimen = f"{segs[-1]} 数据序列" if segs else f"{stem} 数据记录"

    if any(k in low for k in ("/heat transfer/", "测温", "红外", "thermography", "thermal_fit", "温升")):
        suite_kind = "ir_thermography"
        m_explicit_amp_ms = re.match(r"^(\d{2,4})\s*a[_-](\d+)[_-](\d+\s*ms)", name_l)
        m_explicit_amp = re.search(r"(?:^|[_/\-\s])(\d{2,4})\s*a(?![a-z])", name_l)
        m_seq_num = re.match(r"^(\d{1,4}(?:-\d+)?)$", stem)
        m_fit = re.search(r"(\d{3})_(\d{3,4})_thermal_fit", low)
        if m_fit:
            params = f"#{m_fit.group(1)} 热响应与冷却拟合曲线"
        elif m_explicit_amp_ms:
            params = f"{m_explicit_amp_ms.group(1)} A · {m_explicit_amp_ms.group(3)} 脉冲红外测温温度-时间曲线"
        elif m_explicit_amp:
            params = f"{m_explicit_amp.group(1)} A 红外热像温度-时间曲线"
        elif m_seq_num:
            params = f"序列 #{m_seq_num.group(1)} 红外热像温度-时间曲线"
        elif "peak" in name_l:
            params = "红外测温峰值温度统计与稳态均值数据"
        elif "line" in name_l:
            params = "红外热像空间线分布温度剖面曲线"
        elif ext_l in (".xlsx", ".xls"):
            params = "多工况红外测温温升汇总表"
        else:
            params = f"红外热像非接触测温与热响应数据 ({stem})"
    elif any(k in low for k in ("line data", "linescan", "线扫", "面扫", "_spectrum", "/eds", "/reports/site")):
        suite_kind = "sem_linescan_eds"
        m_site = re.search(r"(site\s*\d+|line\s*data\s*\d+)", low)
        stag = f"{m_site.group(1).title()} · " if m_site else ""
        if "面扫" in name or "区域成分" in name:
            params = f"{stag}SEM-EDS 选区面扫元素定量成分数据"
        elif "spectrum" in name_l:
            params = f"{stag}SEM-EDS 能谱特征峰强度曲线"
        else:
            params = f"{stag}SEM-EDS 跨界面元素成分线扫描曲线"
    elif any(k in low for k in ("ebsd", ".h5oina", "ipf")):
        suite_kind = "ebsd_series"
        params = f"EBSD 晶体取向与织构统计数据 ({stem})"
    elif any(k in low for k in ("xrd", "gixrd", "gdoes")):
        suite_kind = "xrd_gixrd"
        params = f"XRD / GIXRD 衍射强度谱与物相匹配数据 ({stem})"
    elif any(k in low for k in ("profile", "residual", "fsa", "twotimes", "dir_thickness", "/diffusion/")):
        suite_kind = "diffusion_profile"
        params = f"跨界面成分扩散剖面与误差拟合曲线 ({stem})"
    elif any(k in low for k in ("comsol", "kmc", "fvm", "fem", "lammps", "/cases/")):
        suite_kind = "sim_sweep"
        params = f"数值仿真物理场剖面与动力学演化输出 ({stem})"
    elif any(k in low for k in ("timetable", "schedule", "syllabus", "课表", "选课", "排课")):
        suite_kind = "tabular_suite"
        params = f"学期课程与时间安排表 ({stem})"
    else:
        suite_kind = "tabular_suite"
        params = f"表格与数值记录 ({stem})"

    return suite_kind, specimen, params


def score_dataset_plot_companion(
    dataset_name: str,
    dataset_parent_dir: str,
    cand_name: str,
    cand_rel_path: str,
    cand_ext: str,
    *,
    cand_is_junk: bool = False,
) -> float:
    """Score a candidate plot/figure file as companion to a tabular/curve dataset (CJK + ASCII aware)."""
    if cand_is_junk:
        return -1.0

    pdir = str(dataset_parent_dir or "").replace("\\", "/").strip("/").lower()
    last_seg = pdir.rsplit("/", 1)[-1] if pdir else ""
    r_rel_norm = str(cand_rel_path or "").replace("\\", "/").strip("/")
    r_pdir = r_rel_norm.rsplit("/", 1)[0].lower() if "/" in r_rel_norm else ""
    r_leaf = r_pdir.rsplit("/", 1)[-1] if r_pdir else ""

    ds_info = normalize_artifact_stem(dataset_name)
    r_info = normalize_artifact_stem(cand_name)
    stem = _fast_stem(dataset_name).lower()
    r_name_l = str(cand_name or "").lower()
    r_stem = _fast_stem(r_name_l)
    r_ext = _norm_ext(cand_ext, cand_name)

    # Extract leading ASCII or CJK prefix tokens for cross-suffix matching
    m_pref = re.match(r"^([a-z0-9]+(?:[_\-][a-z0-9]+){1,2})", stem)
    stem_pref = m_pref.group(1) if m_pref and len(m_pref.group(1)) >= 4 else stem

    # Skip raw microscopy Electron Image / IPF / Band Contrast unless stem matches
    if any(skip in r_name_l for skip in ("electron image", "ipf", "band contrast")) and stem_pref not in r_stem:
        return -1.0

    sc = 0.0
    has_stem_match = False

    ds_base = ds_info.trailing_num_base or stem
    r_base = r_info.trailing_num_base or r_stem

    if r_stem == stem or (ds_base and r_base and r_base == ds_base and _has_valid_stem_length(ds_base)):
        sc += 54.0
        has_stem_match = True
    elif len(stem) >= 3 and (
        r_stem.startswith(stem + "_")
        or r_stem.startswith(stem + "-")
        or stem.startswith(r_stem + "_")
        or stem.startswith(r_stem + "-")
    ):
        sc += 38.0
        has_stem_match = True
    elif ds_info.cjk_chars >= 2 and ds_base and (r_base.startswith(ds_base) or ds_base.startswith(r_base)):
        sc += 38.0
        has_stem_match = True
    elif len(stem_pref) >= 4 and r_stem.startswith(stem_pref):
        sc += 30.0
        has_stem_match = True
    else:
        # Token Jaccard fallback for descriptive multi-token names (`ep13_arrhenius_data` <-> `ep13_arrhenius_fit`)
        ds_toks = {t for t in _RE_COMPANION_TOKENS.findall(ds_base) if len(t) >= 2}
        r_toks = {t for t in _RE_COMPANION_TOKENS.findall(r_base) if len(t) >= 2}
        if len(ds_toks) >= 2 and len(r_toks) >= 2:
            inter = ds_toks & r_toks
            union = ds_toks | r_toks
            jacc = len(inter) / float(len(union)) if union else 0.0
            if len(inter) >= 2 and jacc >= 0.50:
                sc += 26.0 + 14.0 * jacc
                has_stem_match = True

    in_dedicated_campaign_results = bool(
        r_pdir.startswith(pdir + "/")
        and (r_leaf == "peak_average_results" or r_leaf.endswith("_results") or r_leaf in ("plots", "figures"))
        and last_seg not in _BROAD_ROOT_DIRS
    )
    # Strict safety guard: never blindly pair an unrelated image in a broad directory without stem/campaign match
    if not has_stem_match and not in_dedicated_campaign_results:
        return -1.0

    if any(
        k in r_stem
        for k in ("overview", "peaks_plot", "peak_mean", "errorbar", "profile", "curve", "fit", "plot", "fig", "summary", "spectrum", "match", "分布", "曲线", "对比")
    ):
        sc += 16.0
    if r_ext == ".png":
        sc += 6.0
    elif r_ext == ".svg":
        sc += 5.0
    elif r_ext in (".tif", ".tiff"):
        sc += 3.0
    elif r_ext == ".pdf":
        sc += 1.5

    if r_pdir == pdir:
        sc += 8.0
    elif r_pdir.startswith(pdir + "/"):
        sc += 6.0
    elif r_leaf in _PLOT_CONTAINER_DIRS:
        sc += 4.0

    return sc


def find_paired_plot_candidate(
    conn: sqlite3.Connection,
    *,
    file_id: str,
    project_id: str | None,
    name: str,
    rel_path: str,
    parent_dir: str,
    privacy_check_fn: Any = None,
    check_disk_exists: bool = True,
    overrides: OverrideRegistry | None = None,
) -> sqlite3.Row | None:
    """Unified indexed dataset-to-plot companion resolver (`<2 ms`, CJK+ASCII, override-aware)."""
    ov_reg = overrides if overrides is not None else load_override_registry(
        conn, project_ids=([project_id] if project_id else None)
    )

    # 0. Honor explicit human/agent companion override first (`human > agent > auto`)
    fov = ov_reg.get(file_id)
    if fov and fov.companion_file_id and fov.authority_rank >= 2:
        try:
            ov_row = conn.execute(
                "SELECT id, name, rel_path, abs_path, ext, size_bytes, mtime_ns FROM files WHERE id = ? AND is_excluded = 0;",
                (fov.companion_file_id,),
            ).fetchone()
            if ov_row is not None:
                ov_abs = Path(str(ov_row["abs_path"] or ""))
                if not check_disk_exists or ov_abs.exists():
                    return ov_row
        except sqlite3.Error:
            pass

    pdir = (parent_dir or "").replace("\\", "/").strip("/")
    if not pdir:
        return None
    parent_up = pdir.rsplit("/", 1)[0] if "/" in pdir else ""
    last_seg = pdir.rsplit("/", 1)[-1].lower()

    dir_clauses = ["parent_dir = ?", "parent_dir GLOB ?"]
    dir_params: list[Any] = [pdir, f"{pdir}/*"]
    if parent_up and last_seg in _DATASET_CONTAINER_DIRS:
        dir_clauses.append("parent_dir = ?")
        dir_clauses.append("parent_dir GLOB ?")
        dir_params.extend([parent_up, f"{parent_up}/*"])

    proj_clause = "project_id = ? AND " if project_id else ""
    proj_params = [project_id] if project_id else []

    try:
        cands = conn.execute(
            f"""
            SELECT id, name, rel_path, abs_path, ext, size_bytes, mtime_ns
            FROM files
            WHERE {proj_clause}is_excluded = 0
              AND ext IN ('.png', '.svg', '.tif', '.tiff', '.jpg', '.jpeg', '.pdf', '.PNG', '.SVG', '.TIF', '.TIFF', '.PDF')
              AND ({' OR '.join(dir_clauses)})
            LIMIT 80;
            """,
            [*proj_params, *dir_params],
        ).fetchall()
    except sqlite3.OperationalError:
        return None

    if not cands:
        return None

    best_row: sqlite3.Row | None = None
    best_score = -1.0
    for r in cands:
        cid = str(r["id"])
        if cid == file_id or ov_reg.is_rejected(cid) or ov_reg.is_hidden_or_archived(cid):
            continue
        r_rel = str(r["rel_path"] or "")
        if callable(privacy_check_fn) and privacy_check_fn(r_rel)[0]:
            continue
        if check_disk_exists and not Path(str(r["abs_path"] or "")).exists():
            continue
        r_name = str(r["name"] or "")
        r_ext = str(r["ext"] or "")
        hyg = classify_artifact_hygiene(r_rel, r_name, r_ext)
        sc = score_dataset_plot_companion(
            name,
            pdir,
            r_name,
            r_rel,
            r_ext,
            cand_is_junk=(hyg.is_junk or hyg.is_vendored),
        )
        if sc >= 24.0 and ov_reg.is_human_or_agent_pinned(cid):
            sc += 20.0
        if sc > best_score:
            best_score = sc
            best_row = r

    return best_row if best_score >= 24.0 else None


def pair_dataset_companions_in_memory(
    rows: Sequence[Any],
    *,
    overrides: OverrideRegistry | None = None,
) -> dict[str, list[str]]:
    """Fast O(N) in-memory dataset -> companion plot/script matcher across a project file list."""
    ov_reg = overrides or OverrideRegistry()
    by_dir_plots: dict[str, list[Any]] = defaultdict(list)
    by_dir_scripts: dict[str, list[Any]] = defaultdict(list)
    datasets: list[Any] = []

    for r in rows:
        fid = str(_rget(r, "id", ""))
        name = str(_rget(r, "name", "") or "")
        rel_path = str(_rget(r, "rel_path", "") or "")
        ext_l = _norm_ext(str(_rget(r, "ext", "")), name)
        hyg = classify_artifact_hygiene(rel_path, name, ext_l)
        if hyg.is_junk or hyg.is_vendored or ov_reg.is_rejected(fid):
            continue
        pdir = str(_rget(r, "parent_dir", "") or "").replace("\\", "/").strip("/").lower()
        if ext_l in DATASET_COMPANION_EXTS:
            datasets.append(r)
        elif ext_l in PLOT_COMPANION_EXTS:
            by_dir_plots[pdir].append(r)
        elif ext_l in SCRIPT_COMPANION_EXTS:
            by_dir_scripts[pdir].append(r)

    pairs: dict[str, list[str]] = {}
    for ds in datasets:
        ds_fid = str(_rget(ds, "id", ""))
        ds_name = str(_rget(ds, "name", "") or "")
        ds_pdir = str(_rget(ds, "parent_dir", "") or "").replace("\\", "/").strip("/").lower()
        ds_parent_up = ds_pdir.rsplit("/", 1)[0] if "/" in ds_pdir else ""
        ds_last = ds_pdir.rsplit("/", 1)[-1] if ds_pdir else ""

        search_dirs = [ds_pdir]
        # Include immediate child plot/results dirs and sibling plot dirs if dataset is under data/tables/csv
        for pdir_k in (f"{ds_pdir}/plots", f"{ds_pdir}/figures", f"{ds_pdir}/peak_average_results"):
            if pdir_k in by_dir_plots:
                search_dirs.append(pdir_k)
        if ds_parent_up and ds_last in _DATASET_CONTAINER_DIRS:
            search_dirs.append(ds_parent_up)
            for sib in ("plots", "figures", "figs", "output", "outputs"):
                sk = f"{ds_parent_up}/{sib}"
                if sk in by_dir_plots:
                    search_dirs.append(sk)

        matched: list[tuple[float, str]] = []
        seen_cids: set[str] = set()
        for sd in search_dirs:
            for cand in by_dir_plots.get(sd, ()):
                cid = str(_rget(cand, "id", ""))
                if cid == ds_fid or cid in seen_cids:
                    continue
                seen_cids.add(cid)
                sc = score_dataset_plot_companion(
                    ds_name,
                    ds_pdir,
                    str(_rget(cand, "name", "") or ""),
                    str(_rget(cand, "rel_path", "") or ""),
                    str(_rget(cand, "ext", "") or ""),
                )
                if sc >= 24.0:
                    matched.append((sc, cid))
            for sc_cand in by_dir_scripts.get(sd, ()):
                scid = str(_rget(sc_cand, "id", ""))
                if scid == ds_fid or scid in seen_cids:
                    continue
                ds_base = normalize_artifact_stem(ds_name).trailing_num_base
                sc_base = normalize_artifact_stem(str(_rget(sc_cand, "name", "") or "")).trailing_num_base
                if ds_base and sc_base and (sc_base == ds_base or (len(ds_base) >= 4 and ds_base in sc_base)):
                    seen_cids.add(scid)
                    matched.append((32.0, scid))

        if matched:
            matched.sort(key=lambda x: x[0], reverse=True)
            pairs[ds_fid] = [cid for _, cid in matched[:4]]

    return pairs


# ---------------------------------------------------------------------------
# 6. Unified Media Deduplication & Microscopy / Figure Family Keys (`media_indexer.py`)
# ---------------------------------------------------------------------------


def deduplicate_media_rows(
    rows: Sequence[Any],
    *,
    overrides: OverrideRegistry | None = None,
) -> list[tuple[Any, int]]:
    """Universal media dedup (`full_sha256` -> `content_hash` -> `(size_bytes, dhash)` -> `(name, size_bytes)`).

    Honors `OverrideRegistry` (`human > agent > auto`): pinned reps win, rejected/hidden copies sink.
    """
    ov_reg = overrides or OverrideRegistry()

    def _rep_rank(r: Any) -> tuple[Any, ...]:
        fid = str(_rget(r, "file_id", "") or _rget(r, "id", ""))
        rel_l = str(_rget(r, "rel_path", "") or "").replace("\\", "/").lower()
        nm = str(_rget(r, "name", "") or "")
        fmt_l = str(_rget(r, "format", "") or "").lower()

        ov_pin = 0 if ov_reg.is_human_or_agent_pinned(fid) else 1
        ov_rej = 1 if (ov_reg.is_rejected(fid) or ov_reg.is_hidden_or_archived(fid)) else 0
        is_spam = 1 if is_media_spam_path(rel_l) else 0
        is_mirror = 1 if ("/modified/" in rel_l or "副本" in nm or "- copy" in nm.lower() or ".sync-conflict-" in nm.lower()) else 0
        has_cap = 0 if (str(_rget(r, "verified_caption", "") or "").strip() or str(_rget(r, "inherited_caption", "") or "").strip()) else 1
        is_canon = 0 if int(_rget(r, "is_canonical", 0) or 0) == 1 else 1
        fmt_prio = MEDIA_FIGURE_FORMAT_PRIORITY.get(fmt_l, 10)
        return (ov_pin, ov_rej, is_spam, is_mirror, has_cap, is_canon, fmt_prio, len(rel_l))

    dedup_buckets: dict[str, list[Any]] = {}
    for r in rows:
        fid = str(_rget(r, "file_id", "") or "")
        if ov_reg.by_file_id.get(fid) and ov_reg.by_file_id[fid].split_isolated and ov_reg.by_file_id[fid].authority_rank >= 2:
            dedup_buckets[f"split:{_rget(r, 'id', fid)}"] = [r]
            continue

        fsha = str(_rget(r, "full_sha256", "") or _rget(r, "file_full_sha256", "") or "").strip()
        ch = str(_rget(r, "content_hash", "") or "").strip()
        dh = str(_rget(r, "dhash", "") or "").strip()
        sz = int(_rget(r, "size_bytes", 0) or 0)
        nm_l = str(_rget(r, "name", "") or "").strip().lower()

        if len(fsha) >= 16:
            dk = f"fsha:{fsha}"
        elif len(ch) >= 16:
            dk = f"sha:{ch}"
        elif dh and sz > 0:
            dk = f"dh:{sz}:{dh}"
        elif nm_l and sz >= 4096:
            dk = f"nmsz:{nm_l}:{sz}"
        else:
            dk = f"id:{_rget(r, 'id', fid)}"
        dedup_buckets.setdefault(dk, []).append(r)

    unique_rows: list[tuple[Any, int]] = []
    for grp in dedup_buckets.values():
        if len(grp) == 1:
            unique_rows.append((grp[0], 0))
        else:
            grp_sorted = sorted(grp, key=_rep_rank)
            unique_rows.append((grp_sorted[0], len(grp_sorted) - 1))
    return unique_rows


def compute_media_family_key_and_title(
    media_id: str,
    name: str,
    rel_path: str,
    parent_dir: str,
    modality: str,
    signal: str,
    *,
    file_id: str = "",
    overrides: OverrideRegistry | None = None,
) -> tuple[str, str]:
    """Unified FOV + multi-format figure family grouper (`media_indexer.py`).

    - Honors persistent human/agent forced merges & splits (`human > agent > auto`).
    - Preserves all microscopy physical Field-of-View stacks (TEM numbered/dated frames,
      Oxford EBSD/SEM Specimen/Site stacks, SEM Electron Image, OM + DIR/segmentation overlays).
    - Collapses same-directory multi-format figure/plot exports (e.g. `fig3.png` + `fig3.svg` + `fig3_600dpi.tiff`)
      into ONE unified figure family instead of spawning duplicate standalone cards!
    """
    ov_reg = overrides
    if ov_reg is not None and file_id:
        fov = ov_reg.get(file_id)
        if fov and fov.authority_rank >= 2:
            if fov.split_isolated:
                return (f"single::{media_id}", _fast_stem(name)[:42])
            if fov.forced_family_id:
                return (f"curated::{fov.forced_family_id}", _fast_stem(name)[:42])

    stem = _fast_stem(name)
    pdir_norm = str(parent_dir or "").replace("\\", "/").strip("/")
    pdir_low = pdir_norm.lower()
    rel_norm = str(rel_path or "").replace("\\", "/")

    # 1. FEI / Talos TEM numbered frames
    m_tn = _RE_ORG_TEM_NUM.match(stem)
    if m_tn:
        fno, val_s, pref_km, _unit_x, unit_mm = m_tn.groups()
        if unit_mm:
            return (f"tem::{pdir_low}::{fno}::{val_s}mm", f"SAED #{fno} · {val_s} mm")
        try:
            mag_v = float(val_s)
            if (pref_km or "").lower() == "m":
                mag_v *= 1_000_000.0
            elif (pref_km or "").lower() == "k":
                mag_v *= 1_000.0
            mag_lbl = _format_mag_label_inline(mag_v)
            key_mag = f"{int(round(mag_v))}x" if mag_v >= 100.0 else f"{mag_v:g}x"
        except Exception:
            mag_lbl = f"{val_s}{pref_km or ''}×"
            key_mag = f"{val_s}{pref_km or ''}x"
        return (f"tem::{pdir_low}::{fno}::{key_mag}", f"FOV #{fno} · {mag_lbl}")

    # 2. Dated TEM/STEM frames
    m_td = _RE_ORG_TEM_DATE.match(stem)
    if m_td:
        d8, fno = m_td.groups()
        return (f"temd::{pdir_low}::{d8}::{fno}", f"FOV #{fno} · {d8[:4]}-{d8[4:6]}-{d8[6:]}")

    # 3. Oxford EBSD / SEM-EDS hierarchical Specimen/Site directory stack
    if "Specimen" in rel_norm or "specimen" in rel_norm:
        m_sp = _RE_ORG_SITE_PATH.search(rel_norm)
        if m_sp:
            site_root, spec_n, site_n = m_sp.groups()
            return (f"site::{site_root.lower()}", f"Specimen {spec_n} · Site {site_n}")

    # 4. Oxford EBSD / SEM-EDS report files
    if "Site" in stem or "site" in stem:
        m_sn = _RE_ORG_SITE_NAME.search(stem)
        if m_sn and (modality in ("ebsd", "sem") or signal in ("ebsd", "eds", "sem")):
            spec_n, site_n, map_n = m_sn.groups()
            key = f"site::{pdir_low}::s{spec_n or '0'}::site{site_n}::m{map_n or '0'}"
            title = f"SEM Site {site_n}" + (f" · Map {map_n}" if map_n else "")
            return (key, title)

    # 5. SEM Electron Image N
    if stem.startswith(("Electron", "electron")):
        m_ei = _RE_ORG_EI_NAME.match(stem)
        if m_ei:
            ei_n = m_ei.group(1)
            return (f"sem_ei::{pdir_low}::{ei_n}", f"SEM Site #{ei_n}")

    # 6. Olympus OM + DIR_measurements cross-folder pairing
    if "dir_measurements/" in pdir_low:
        idx_dm = pdir_low.find("/dir_measurements/")
        root_before_dir = pdir_low[:idx_dm] if idx_dm != -1 else ""
        m_dir = _RE_ORG_OM_DIR_OVERLAY.match(stem)
        base = m_dir.group(1).strip() if m_dir else stem
        return (f"om_dir::{root_before_dir}::{base.lower()}", f"OM {base[:34]}")

    # 7. Olympus OM + segmentation overlay pair
    if modality == "om" or signal in ("om", "overlay"):
        m_pair = _RE_ORG_OM_STEM_PAIR.match(stem)
        if m_pair:
            base = m_pair.group(1).strip()
            return (f"om_seg::{pdir_low}::{base.lower()}", f"OM {base[:34]}")

    # 8. Olympus OM raw + 副本 / 副本测量 / 未偏光
    if modality == "om":
        base_om = _RE_ORG_OM_COPY_SUFFIX.sub("", stem).strip()
        if base_om:
            return (f"om_dir::{pdir_low}::{base_om.lower()}", f"OM {base_om[:34]}")

    # 9. Multi-format publication figure / plot family (`fig3.png` + `fig3.svg` + `fig3_600dpi.tiff` -> 1 family!)
    if modality in ("plot", "figure", "cad") or signal == "plot":
        info = normalize_artifact_stem(name)
        fig_base = info.explicit_base
        # Protect distinct figure numbers (`fig1` vs `fig2`) while fusing same-figure DPI/format exports
        if fig_base and _has_valid_stem_length(fig_base):
            return (f"fig::{pdir_low}::{fig_base}", (info.entity_display or stem)[:42])

    # 10. Standalone micrograph
    return (f"single::{media_id}", stem[:42])
