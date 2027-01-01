"""Authoritative paths, safety exclusions, NTFS reparse guards, optional modules, and settings helpers."""

from __future__ import annotations

import copy
import ctypes
import fnmatch
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Runtime & storage locations (strictly outside user-managed source folders)
# ---------------------------------------------------------------------------

API_HOST = "127.0.0.1"
API_PORT = 8765
API_BASE_URL = f"http://{API_HOST}:{API_PORT}"

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
FRONTEND_DIST_DIR = REPO_ROOT / "frontend" / "dist"


def get_atlas_home() -> Path:
    override = os.environ.get("RESEARCH_ATLAS_HOME")
    if override:
        base = Path(override)
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / "ResearchAtlas"
        else:
            base = Path.home() / ".research-atlas"
    return base


ATLAS_HOME = get_atlas_home()
DEFAULT_DB_PATH = ATLAS_HOME / "atlas.db"
THUMBS_DIR = ATLAS_HOME / "thumbs"
PAPERS_DIR = ATLAS_HOME / "papers"
PAPERS_FULLTEXT_DIR = PAPERS_DIR / "fulltext"
PAPERS_FIGURES_DIR = PAPERS_DIR / "figures"
PAPERS_VECTORS_BIN = PAPERS_DIR / "vectors.bin"
PAPERS_VECTORS_META = PAPERS_DIR / "vectors.meta.json"
GUIDES_DIR = ATLAS_HOME / "guides"
SETTINGS_PATH = ATLAS_HOME / "settings.json"
SECRETS_PATH = ATLAS_HOME / "secrets.json"
DIRTY_QUEUE_PATH = ATLAS_HOME / "dirty.ndjson"
DAEMON_INFO_PATH = ATLAS_HOME / "daemon.json"
ATLAS_MAP_PATH = ATLAS_HOME / "atlas-map.json"
AGENTS_CORE_MD_PATH = ATLAS_HOME / "AGENTS-core.md"
TAXONOMY_PROFILE_PATH = ATLAS_HOME / "taxonomy_profile.json"
COMPUTE_PROFILE_PATH = ATLAS_HOME / "compute_profile.json"

_INITIAL_ATLAS_HOME = ATLAS_HOME
_INITIAL_SETTINGS_PATH = SETTINGS_PATH
_INITIAL_SECRETS_PATH = SECRETS_PATH


def _active_atlas_home() -> Path:
    if ATLAS_HOME != _INITIAL_ATLAS_HOME:
        return ATLAS_HOME
    return get_atlas_home()


def _active_settings_path() -> Path:
    if SETTINGS_PATH != _INITIAL_SETTINGS_PATH:
        return SETTINGS_PATH
    return _active_atlas_home() / "settings.json"


def _active_secrets_path() -> Path:
    if SECRETS_PATH != _INITIAL_SECRETS_PATH:
        return SECRETS_PATH
    return _active_atlas_home() / "secrets.json"


def _read_raw_settings_file(path: Path | None = None) -> dict[str, Any]:
    sp = path or _active_settings_path()
    if not sp.exists():
        return {}
    try:
        raw = json.loads(sp.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _resolve_dsh_rag_store_dir(raw_settings: dict[str, Any] | None = None) -> Path:
    env_dir = os.environ.get("RESEARCH_ATLAS_DSH_RAG_STORE", "").strip()
    if env_dir:
        return Path(env_dir)
    s = raw_settings if raw_settings is not None else _read_raw_settings_file()
    cfg_dir = str(s.get("dsh_rag_store_dir") or "").strip()
    if cfg_dir:
        return Path(cfg_dir)
    dsh_home = os.environ.get("DSH_HOME", "").strip()
    if dsh_home:
        return Path(dsh_home) / "data" / "dsh-home" / "rag-store"
    return Path.home() / ".dsh" / "data" / "rag-store"


def _resolve_mineru_desktop_exe(raw_settings: dict[str, Any] | None = None) -> Path:
    env_exe = os.environ.get("RESEARCH_ATLAS_MINERU_EXE", "").strip()
    if env_exe:
        return Path(env_exe)
    s = raw_settings if raw_settings is not None else _read_raw_settings_file()
    cfg_exe = str(s.get("mineru_desktop_exe") or "").strip()
    if cfg_exe:
        return Path(cfg_exe)
    dsh_home = os.environ.get("DSH_HOME", "").strip()
    if dsh_home:
        return Path(dsh_home) / "data" / "mineru-venv" / "Scripts" / "mineru.exe"
    return _active_atlas_home() / "mineru-venv" / "Scripts" / "mineru.exe"


_BOOT_RAW_SETTINGS = _read_raw_settings_file()

DSH_RAG_STORE_DIR = _resolve_dsh_rag_store_dir(_BOOT_RAW_SETTINGS)
MINERU_LOCAL_API_BASE = os.environ.get("RESEARCH_ATLAS_MINERU_API_BASE", "").strip() or "http://127.0.0.1:8001"
MINERU_DESKTOP_EXE = _resolve_mineru_desktop_exe(_BOOT_RAW_SETTINGS)
MINERU45_KIT_EXE = ATLAS_HOME / "mineru45-venv" / "Scripts" / "mineru-kit.exe"

# ---------------------------------------------------------------------------
# Optional heavy modules (all OFF by default for clean open-source installs)
# ---------------------------------------------------------------------------

DEFAULT_OPTIONAL_MODULES: dict[str, bool] = {
    "mineru": False,
    "zotero": False,
    "deepseek": False,
    "compute_ops": False,
    "fastembed": False,
    "libreoffice": False,
}

DEFAULT_OPTIONAL_SKILLS: dict[str, bool] = {
    "paper_library": False,
    "compute_ops": False,
    "visual_declutter": False,
}

DEFAULT_WORKSPACE_GROUPS: dict[str, Any] = {
    "mode": "unified",
    "active_group_id": "all",
    "groups": [],
}


def normalize_optional_modules(raw: Any) -> dict[str, bool]:
    merged = dict(DEFAULT_OPTIONAL_MODULES)
    if isinstance(raw, dict):
        for k in DEFAULT_OPTIONAL_MODULES:
            if k in raw and raw[k] is not None:
                merged[k] = bool(raw[k])
    return merged


def normalize_optional_skills(raw: Any) -> dict[str, bool]:
    merged = dict(DEFAULT_OPTIONAL_SKILLS)
    if isinstance(raw, dict):
        for k in DEFAULT_OPTIONAL_SKILLS:
            if k in raw and raw[k] is not None:
                merged[k] = bool(raw[k])
    return merged


def normalize_workspace_groups(raw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "mode": "unified",
        "active_group_id": "all",
        "groups": [],
    }
    if not isinstance(raw, dict):
        return out
    mode = str(raw.get("mode") or "unified").strip().lower()
    out["mode"] = "grouped" if mode == "grouped" else "unified"
    active_gid = str(raw.get("active_group_id") or "all").strip()
    out["active_group_id"] = active_gid or "all"
    groups_in = raw.get("groups")
    norm_groups: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(groups_in, list):
        for idx, item in enumerate(groups_in):
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or f"group-{idx + 1}").strip()
            if not gid or gid in seen_ids:
                continue
            seen_ids.add(gid)
            gname = str(item.get("name") or gid).strip()
            gcolor = str(item.get("color") or "#4f46e5").strip()
            gdomain = str(item.get("domain") or "general").strip().lower()
            if gdomain not in ("general", "research", "coursework", "infra", "all"):
                gdomain = "general"
            raw_paths = item.get("paths")
            paths_list: list[str] = []
            if isinstance(raw_paths, list):
                for p in raw_paths:
                    ps = str(p or "").strip()
                    if ps and ps not in paths_list:
                        paths_list.append(ps)
            norm_groups.append(
                {
                    "id": gid,
                    "name": gname,
                    "color": gcolor,
                    "domain": gdomain,
                    "paths": paths_list,
                }
            )
    out["groups"] = norm_groups
    return out


# ---------------------------------------------------------------------------
# Default local read-only corpus & agent roots (env -> settings.json -> generic)
# ---------------------------------------------------------------------------


def get_default_corpus_root(settings: dict[str, Any] | None = None) -> Path:
    env_root = os.environ.get("RESEARCH_ATLAS_CORPUS_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    s = settings if settings is not None else _read_raw_settings_file()
    cfg_root = str(s.get("default_corpus_root") or "").strip()
    if cfg_root:
        return Path(cfg_root)
    return Path.home() / "Documents"


def get_default_corpus_workspace_id(settings: dict[str, Any] | None = None) -> str:
    env_ws = os.environ.get("RESEARCH_ATLAS_WORKSPACE_ID", "").strip()
    if env_ws:
        return env_ws
    s = settings if settings is not None else _read_raw_settings_file()
    cfg_ws = str(s.get("default_corpus_workspace_id") or "").strip()
    if cfg_ws:
        return cfg_ws
    return "default-workspace"


DEFAULT_CORPUS_WORKSPACE_ID = get_default_corpus_workspace_id(_BOOT_RAW_SETTINGS)
DEFAULT_CORPUS_ROOT = get_default_corpus_root(_BOOT_RAW_SETTINGS)

ANTIGRAVITY_WORKSPACE_ID = "antigravity-local"
ANTIGRAVITY_HOME = Path.home() / ".gemini" / "antigravity"
ANTIGRAVITY_CLI_HOME = Path.home() / ".gemini" / "antigravity-cli"
ANTIGRAVITY_PROJECTS_DIR = Path.home() / ".gemini" / "config" / "projects"

CODEX_WORKSPACE_ID = "codex-local"
CODEX_HOME = Path.home() / ".codex"

ZOTERO_WORKSPACE_ID = "zotero-local"
ZOTERO_HOME = Path.home() / "Zotero"

EVERYTHING_DIR = Path(os.environ.get("EVERYTHING_DIR") or r"C:\Program Files\Everything")
EVERYTHING_DLL_CANDIDATES = (
    EVERYTHING_DIR / "Everything64.dll",
    ATLAS_HOME / "bin" / "Everything64.dll",
)
EVERYTHING_ES_CANDIDATES = (
    EVERYTHING_DIR / "es.exe",
    ATLAS_HOME / "bin" / "es.exe",
)
SOFFICE_CANDIDATES = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    Path.home() / ".codex" / "bin" / "soffice.CMD",
    Path("/usr/bin/soffice"),
    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
)

# ---------------------------------------------------------------------------
# Strictly read-only traversal exclusions & clutter patterns
# ---------------------------------------------------------------------------

SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".stversions",
        ".stfolder",
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tmp_pdfium",
        ".codex-build",
        ".dsh-vision-router",
        ".mse-plot-build",
        ".playwright-mcp",
        ".gradle",
        ".pnpm-store",
        ".next",
        ".nuxt",
        ".turbo",
        ".parcel-cache",
        ".cache",
        ".pio",
        "src_dump",
        "tmp",
        "_tmp",
        "mineru-test-out",
        "mineru_test_out",
        "android-sdk",
        "gradle-home",
        "ndk-bundle",
        "smali",
    }
)

SKIP_DIR_PREFIXES: tuple[str, ...] = (".chart-data-", "smali_classes", "tm-payload-", "tm-restore-")

_RE_SKIP_DIR_GENERIC = re.compile(
    r"(?:-(?:cleanup-)?backup(?:$|[-_\d])"
    r"|_(?:cleanup_)?backup(?:$|[_\-\d])"
    r"|^_.*(?:_prof|_tmp|_cache|_dump|_bak|_backup)$"
    r"|(?:^|[_\-])(?:chrome|edge|browser)[_\-]?prof(?:ile)?$"
    r"|^node\d{2}$"
    r"|-test-out(?:$|[-_\d]))",
    re.IGNORECASE,
)

# Generic vendored / package build subpaths skipped during file crawl
VENDORED_SKIP_SUBPATHS: tuple[str, ...] = (
    "site-packages",
    "third_party/vendored",
)

SKIP_FILENAME_PREFIXES: tuple[str, ...] = ("~$", "~syncthing~", "~wrl")
SKIP_FILENAME_SUFFIXES: tuple[str, ...] = (
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".sqlite3-wal",
    ".sqlite3-shm",
    ".smali",
    ".dex",
)
SKIP_FILENAME_EXACT: frozenset[str] = frozenset(
    {"desktop.ini", "thumbs.db", ".ds_store", ".stignore"}
)
SYNC_CONFLICT_MARKER = ".sync-conflict-"

# Generic privacy & security exclusions: NEVER extract text, thumbnails, or embeddings.
# Users can add custom patterns under `privacy_exclude_patterns` in settings.json.
PRIVACY_EXCLUDE_SUBPATHS: tuple[tuple[str, str], ...] = (
    ("/.ssh/", "secret_exposure"),
    ("/.aws/", "secret_exposure"),
    ("/.gnupg/", "secret_exposure"),
    ("/crack/", "crack_excluded"),
)

PRIVACY_FILENAME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"recovery[-_ ]?codes", re.IGNORECASE), "secret_exposure"),
    # Real .env / .env.local / .env.production files — NEVER match harmless templates
    (
        re.compile(
            r"(^|[\\/])\.env($|\.(?!template$|example$|sample$|docker$|dist$|schema$|defaults$))",
            re.IGNORECASE,
        ),
        "secret_exposure",
    ),
    (re.compile(r"\.(pem|key|p12|pfx|keystore|jks)$", re.IGNORECASE), "secret_exposure"),
    (re.compile(r"(^|[\\/])id_(rsa|ed25519|ecdsa|dsa)$", re.IGNORECASE), "secret_exposure"),
    (re.compile(r"(^|[\\/])(secrets|credentials|dsh-ssh)\.json$", re.IGNORECASE), "secret_exposure"),
    (re.compile(r"(^|[\\/])\.?credentials(\.[^\\/]+)?$", re.IGNORECASE), "secret_exposure"),
    # Generic cookie, credential, secret header/config & numbered account dump files (keeps *.example/*.template/*.sample benign)
    (re.compile(r"(^|[\\/])[^\\/]*cookies?[^\\/]*\.(?:txt|json|csv|ini|dat)$", re.IGNORECASE), "secret_exposure"),
    (
        re.compile(
            r"(^|[\\/])(?:[^\\/]*[_\-\.])?(?:cred|creds|credential|credentials)(?:[_\-\.][^\\/]*)?\.(?:md|txt|json|yaml|yml|ini|toml|env|cfg|conf)$",
            re.IGNORECASE,
        ),
        "secret_exposure",
    ),
    (
        re.compile(
            r"(^|[\\/])secrets?\.(?:h|hpp|hh|py|ts|js|mjs|cjs|json|yaml|yml|toml|ini|cfg|conf|txt|md)$",
            re.IGNORECASE,
        ),
        "secret_exposure",
    ),
    (re.compile(r"(^|[\\/])acct\d+\.txt$", re.IGNORECASE), "secret_exposure"),
    # Browser cookies, browsing history, and local credential SQLite dumps
    (
        re.compile(
            r"(^|[\\/])(?:_?app_?cookies|cookies|login[\s_]*data|web[\s_]*data|"
            r"_?(?:edge|chrome|browser|firefox)[_\-]?h(?:ist(?:ory)?)?|"
            r"_?h[_\-](?:edge|chrome|browser)|_?tmp[_\-]?hist(?:ory)?)\.db(?:-(?:wal|shm|journal))?$",
            re.IGNORECASE,
        ),
        "secret_exposure",
    ),
    (
        re.compile(
            r"(?:^|[\\/])(?:default|profile\s*\d+)[\\/](?:history|cookies|login[\s_]*data|web[\s_]*data)(?:-(?:wal|shm|journal))?$",
            re.IGNORECASE,
        ),
        "secret_exposure",
    ),
)

_RE_SCIENTIFIC_PASSPORT = re.compile(
    r"(?:material|alloy|sample|data|dataset|model|phase|crystal|microstructure|software)[-_ ]?passport"
    r"|passport[-_ ]?(?:schema|template|spec|config|sample|data)",
    re.IGNORECASE,
)
_RE_PERSONAL_PASSPORT = re.compile(r"(^|[\\/\s_\-\.])passport($|[\\/\s_\-\.])", re.IGNORECASE)

# Extensions treated as regenerable or bulk binary outputs (metadata-only, no full-text)
REGENERABLE_DATA_EXTS: frozenset[str] = frozenset(
    {".csv", ".dat", ".npz", ".npy", ".lammpstrj", ".extxyz", ".vtk", ".vtu", ".raw", ".rst", ".restart", ".log"}
)
ARCHIVE_EXTS: frozenset[str] = frozenset({".7z", ".zip", ".rar", ".tar", ".gz", ".exe", ".msi", ".xpi"})
BINARY_LIB_EXTS: frozenset[str] = frozenset(
    {".dll", ".pyd", ".jar", ".jmod", ".pdb", ".qm", ".ttf", ".otf", ".orb", ".upf", ".bin", ".db", ".so", ".dylib"}
)
MICROSCOPY_RAW_EXTS: frozenset[str] = frozenset({".tif", ".tiff", ".emd", ".dm5", ".dm4", ".dm3", ".oipx", ".h5oina"})
IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".svg", ".emf", ".psd"})
TEXT_EXTRACTABLE_EXTS: frozenset[str] = frozenset(
    {".md", ".txt", ".py", ".pyi", ".ts", ".tsx", ".js", ".mjs", ".json", ".yaml", ".yml", ".toml", ".tex", ".bib", ".lmp", ".ini"}
)
DOCUMENT_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".opju"})

# Guard against huge panoramic images during thumbnail generation
MAX_THUMBNAIL_PIXELS = 250_000_000
DEFAULT_THUMB_MAX_PX = 384
MAX_TEXT_EXTRACT_BYTES = 15 * 1024 * 1024  # 15 MiB cap for raw text files
MAX_FTS_BODY_CHARS = 32_000

# ---------------------------------------------------------------------------
# Default settings & optional module configuration (zero personal values)
# ---------------------------------------------------------------------------

DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_EMBEDDING_DIM = 512

DEFAULT_SETTINGS: dict[str, Any] = {
    "deepseek_base_url": "https://api.deepseek.com",
    "deepseek_model": "deepseek-flash",
    "deepseek_timeout_s": 20.0,
    "offline_mode": False,
    "enable_ocr": False,
    "enable_embeddings": False,
    "enable_everything_fallback": False,
    "embedding_model": DEFAULT_EMBEDDING_MODEL,
    "embedding_dim": DEFAULT_EMBEDDING_DIM,
    "theme": "light",
    # General / Onboarding / Workspace Groups / Optional Modules
    "default_corpus_root": "",
    "default_corpus_workspace_id": "",
    "onboarding_completed": False,
    "optional_modules": dict(DEFAULT_OPTIONAL_MODULES),
    "optional_skills": dict(DEFAULT_OPTIONAL_SKILLS),
    "workspace_groups": dict(DEFAULT_WORKSPACE_GROUPS),
    "workspaces": [],
    "privacy_exclude_patterns": [],
    "dsh_rag_store_dir": "",
    "mineru_desktop_exe": "",
    # Paper Library (optional; Zotero + Cached Fulltext + Figures + Vectors)
    "paper_zotero_home": "",
    "paper_parser": "auto",
    "paper_mineru_tier": "standard",
    "siliconflow_base_url": "https://api.siliconflow.cn/v1",
    "paper_embedding_model": "Qwen/Qwen3-Embedding-8B",
    "paper_rerank_model": "Qwen/Qwen3-Reranker-0.6B",
    "paper_enable_rerank": True,
    "paper_vsearch_max_per_paper": 2,
    "paper_vsearch_include_refs": False,
    "paper_figures_include_mineru_parse": False,
}

# ---------------------------------------------------------------------------
# Safety & filesystem helpers
# ---------------------------------------------------------------------------

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_PRIVACY_PATTERNS_CACHE: tuple[str, float, tuple[str, ...]] = ("", -1.0, ())


def ensure_atlas_dirs() -> Path:
    """Create Research Atlas local app-data directories (outside synced folders)."""
    home = _active_atlas_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "thumbs").mkdir(parents=True, exist_ok=True)
    (home / "papers" / "fulltext").mkdir(parents=True, exist_ok=True)
    (home / "papers" / "figures").mkdir(parents=True, exist_ok=True)
    (home / "guides").mkdir(parents=True, exist_ok=True)
    return home


def is_reparse_point(path: str | Path) -> bool:
    """Return True if path is a symlink or Windows NTFS directory junction/reparse point.

    Crawlers MUST check this before descending into any directory to avoid infinite loops
    or duplicating symlinked dependency trees (e.g. NTFS node_modules junctions).
    """
    p = str(path)
    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(p)
            if attrs == _INVALID_FILE_ATTRIBUTES:
                return False
            return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
        except Exception:
            return os.path.islink(p)
    return os.path.islink(p)


def strip_win_extended_prefix(path_str: str) -> str:
    """Strip leading Windows extended-length path prefix (`\\\\?\\`)."""
    if path_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_str[8:]
    if path_str.startswith("\\\\?\\"):
        return path_str[4:]
    return path_str


def normalize_posix_rel(abs_path: Path, root_path: Path) -> str:
    """Return POSIX-style relative path using forward slashes."""
    try:
        rel = abs_path.relative_to(root_path)
        return rel.as_posix()
    except ValueError:
        return abs_path.as_posix()


def _get_user_privacy_patterns() -> tuple[str, ...]:
    global _PRIVACY_PATTERNS_CACHE
    sp = _active_settings_path()
    sp_key = str(sp)
    try:
        mtime = sp.stat().st_mtime if sp.exists() else -1.0
    except OSError:
        mtime = -1.0
    if _PRIVACY_PATTERNS_CACHE[0] == sp_key and _PRIVACY_PATTERNS_CACHE[1] == mtime:
        return _PRIVACY_PATTERNS_CACHE[2]
    raw = _read_raw_settings_file(sp)
    pats_raw = raw.get("privacy_exclude_patterns")
    pats: list[str] = []
    if isinstance(pats_raw, list):
        for item in pats_raw:
            s = str(item or "").strip().replace("\\", "/").lower()
            if s:
                pats.append(s)
    result = tuple(pats)
    _PRIVACY_PATTERNS_CACHE = (sp_key, mtime, result)
    return result


def is_privacy_excluded(rel_path: str) -> tuple[bool, str | None]:
    """Check whether a normalized POSIX relative path hits a hard privacy/security exclusion."""
    norm = rel_path.replace("\\", "/").strip("/").lower()
    padded = f"/{norm}/"
    for substr, reason in PRIVACY_EXCLUDE_SUBPATHS:
        s = substr.lower()
        if s.startswith("/") and s.endswith("/"):
            if s in padded:
                return True, reason
        elif norm == s or norm.startswith(s + "/") or ("/" + s + "/") in padded or norm.endswith("/" + s):
            return True, reason
    for pat, reason in PRIVACY_FILENAME_PATTERNS:
        if pat.search(norm):
            return True, reason
    if _RE_PERSONAL_PASSPORT.search(norm) and not _RE_SCIENTIFIC_PASSPORT.search(norm):
        return True, "pii_excluded"
    base_name = norm.rsplit("/", 1)[-1] if norm else ""
    for upat in _get_user_privacy_patterns():
        if any(ch in upat for ch in ("*", "?", "[")):
            if fnmatch.fnmatch(norm, upat) or (base_name and fnmatch.fnmatch(base_name, upat)):
                return True, "user_privacy_excluded"
        elif upat in norm:
            return True, "user_privacy_excluded"
    return False, None


def is_vendored_skip_dir(rel_path: str) -> bool:
    """Check whether a directory matches known vendored dependency or build bloat."""
    norm = rel_path.replace("\\", "/").strip("/").lower()
    for sub in VENDORED_SKIP_SUBPATHS:
        if norm == sub or norm.endswith("/" + sub) or ("/" + sub + "/") in f"/{norm}/":
            return True
    return False


def should_skip_dir(name: str, rel_path: str) -> tuple[bool, str | None]:
    """Return (should_skip, reason) for a directory entry."""
    lower_name = name.lower()
    if lower_name in SKIP_DIR_NAMES:
        return True, f"skip_dir:{lower_name}"
    for prefix in SKIP_DIR_PREFIXES:
        if lower_name.startswith(prefix):
            return True, f"skip_prefix:{prefix}"
    if lower_name.startswith(".") and len(lower_name) > 1:
        return True, f"hidden_dot_dir:{lower_name}"
    if _RE_SKIP_DIR_GENERIC.search(lower_name):
        return True, f"skip_pattern:{lower_name}"
    if is_vendored_skip_dir(rel_path):
        return True, "vendored_dump"
    return False, None


def should_skip_filename(name: str) -> tuple[bool, str | None]:
    """Return (should_skip, reason) for lock, temp, OS junk, or Syncthing conflict files."""
    lower_name = name.lower()
    if lower_name in SKIP_FILENAME_EXACT:
        return True, "os_junk"
    for prefix in SKIP_FILENAME_PREFIXES:
        if lower_name.startswith(prefix):
            return True, "office_lock" if prefix == "~$" else "temp_file"
    if lower_name.endswith(SKIP_FILENAME_SUFFIXES) or (lower_name.startswith("_") and lower_name.endswith(".tmp")):
        return True, "temp_file"
    if SYNC_CONFLICT_MARKER in lower_name:
        return True, "sync_conflict"
    return False, None


_ROOT_SCRATCH_DUMP_EXTS: frozenset[str] = frozenset(
    {
        ".json", ".log", ".tmp", ".png", ".jpg", ".jpeg", ".webp",
        ".ps1", ".js", ".mjs", ".cjs", ".py", ".txt", ".html", ".htm",
        ".csv", ".tsv", ".xml", ".sql", ".bak", ".out", ".err",
    }
)


def is_workspace_scratch_dump(
    rel_posix: str,
    name: str,
    ext: str,
    ws_domain: str = "general",
) -> bool:
    """Return True if a file is a workspace-root scratch dump or general-workspace runtime log.

    Generic, zero-PII rule:
    - Workspace-root leading-underscore scratch dumps (`_*.json`, `_*.log`, `_*.tmp`, `_pg*.png`, `_bs_*.png`, `_*.ps1`, `_*.js`, etc.).
    - Workspace-root bare `*.log` / `*.tmp` files.
    - General-workspace (`ws_domain != 'research'`) `*.log` runtime log files at any depth.
    """
    norm_rel = (rel_posix or "").replace("\\", "/").strip("/")
    low_name = (name or "").strip().lower()
    low_ext = (ext or "").strip().lower()
    if low_ext and not low_ext.startswith("."):
        low_ext = f".{low_ext}"
    if not low_ext and "." in low_name:
        low_ext = "." + low_name.rsplit(".", 1)[-1]
    is_root = "/" not in norm_rel
    if is_root and low_name.startswith("_") and low_ext in _ROOT_SCRATCH_DUMP_EXTS:
        return True
    if is_root and low_ext in (".log", ".tmp"):
        return True
    if (ws_domain or "general").strip().lower() != "research" and low_ext == ".log":
        return True
    return False


def is_path_under_roots(target: str | Path, allowed_roots: Iterable[str | Path]) -> bool:
    """Strict resolved path containment check for allowlisted OS launcher actions."""
    try:
        resolved = Path(strip_win_extended_prefix(str(target))).resolve(strict=False)
    except Exception:
        return False
    for root in allowed_roots:
        try:
            r = Path(strip_win_extended_prefix(str(root))).resolve(strict=False)
            resolved.relative_to(r)
            return True
        except ValueError:
            continue
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------------
# Settings, optional modules, workspace groups & secrets helpers
# ---------------------------------------------------------------------------


def load_settings() -> dict[str, Any]:
    ensure_atlas_dirs()
    sp = _active_settings_path()
    merged = copy.deepcopy(DEFAULT_SETTINGS)
    if sp.exists():
        try:
            raw = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k == "optional_modules":
                        merged["optional_modules"] = normalize_optional_modules(v)
                    elif k == "optional_skills":
                        merged["optional_skills"] = normalize_optional_skills(v)
                    elif k == "workspace_groups":
                        merged["workspace_groups"] = normalize_workspace_groups(v)
                    elif k == "workspaces":
                        if isinstance(v, list):
                            merged["workspaces"] = [dict(item) for item in v if isinstance(item, dict) and str(item.get("root_path") or "").strip()]
                    elif k == "privacy_exclude_patterns":
                        if isinstance(v, list):
                            merged["privacy_exclude_patterns"] = [
                                str(x).strip() for x in v if str(x or "").strip()
                            ]
                    elif k in DEFAULT_SETTINGS:
                        merged[k] = v
        except Exception:
            pass
    else:
        # Allow explicit env overrides for DeepSeek model/base_url if unset in file
        if os.environ.get("DEEPSEEK_MODEL"):
            merged["deepseek_model"] = os.environ["DEEPSEEK_MODEL"]
        if os.environ.get("DEEPSEEK_BASE_URL"):
            merged["deepseek_base_url"] = os.environ["DEEPSEEK_BASE_URL"]

    merged["optional_modules"] = normalize_optional_modules(merged.get("optional_modules"))
    merged["optional_skills"] = normalize_optional_skills(merged.get("optional_skills"))
    merged["workspace_groups"] = normalize_workspace_groups(merged.get("workspace_groups"))
    return merged


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    ensure_atlas_dirs()
    sp = _active_settings_path()
    current = load_settings()
    for k, v in updates.items():
        if v is None:
            continue
        if k == "optional_modules" and isinstance(v, dict):
            mods = normalize_optional_modules(current.get("optional_modules"))
            for mk, mv in v.items():
                if mk in DEFAULT_OPTIONAL_MODULES and mv is not None:
                    mods[mk] = bool(mv)
            current["optional_modules"] = mods
        elif k == "optional_skills" and isinstance(v, dict):
            skills = normalize_optional_skills(current.get("optional_skills"))
            for sk, sv in v.items():
                if sk in DEFAULT_OPTIONAL_SKILLS and sv is not None:
                    skills[sk] = bool(sv)
            current["optional_skills"] = skills
        elif k == "workspace_groups" and isinstance(v, dict):
            current["workspace_groups"] = normalize_workspace_groups(v)
        elif k == "workspaces" and isinstance(v, list):
            current["workspaces"] = [dict(item) for item in v if isinstance(item, dict) and str(item.get("root_path") or "").strip()]
        elif k == "privacy_exclude_patterns" and isinstance(v, list):
            current["privacy_exclude_patterns"] = [str(x).strip() for x in v if str(x or "").strip()]
        elif k in DEFAULT_SETTINGS:
            current[k] = v
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current


def is_optional_module_enabled(name: str, settings: dict[str, Any] | None = None) -> bool:
    """Return True if an optional heavy module (`mineru`, `zotero`, `deepseek`, `compute_ops`, `fastembed`, `libreoffice`) is enabled."""
    s = settings if settings is not None else load_settings()
    mods = s.get("optional_modules")
    if isinstance(mods, dict) and name in mods:
        return bool(mods[name])
    return bool(DEFAULT_OPTIONAL_MODULES.get(name, False))


def get_optional_skills(settings: dict[str, Any] | None = None) -> dict[str, bool]:
    """Return normalized optional companion skills map (`paper_library`, `compute_ops`, `visual_declutter`)."""
    s = settings if settings is not None else load_settings()
    return normalize_optional_skills(s.get("optional_skills"))


def is_optional_skill_enabled(name: str, settings: dict[str, Any] | None = None) -> bool:
    """Return True if an optional companion skill (`paper_library`, `compute_ops`, `visual_declutter`) is enabled."""
    skills = get_optional_skills(settings)
    return bool(skills.get(name, DEFAULT_OPTIONAL_SKILLS.get(name, False)))


def get_workspace_groups(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return normalized workspace groups configuration (`mode`, `active_group_id`, `groups`)."""
    s = settings if settings is not None else load_settings()
    return normalize_workspace_groups(s.get("workspace_groups"))


def _load_secrets_dict() -> dict[str, Any]:
    sp = _active_secrets_path()
    if not sp.exists():
        return {}
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _restrict_windows_acl(path: Path) -> None:
    """Best-effort NTFS owner-only ACL restriction on secrets.json."""
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME")
    if not user:
        return
    try:
        subprocess.run(
            ["icacls.exe", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def get_deepseek_api_key() -> str | None:
    """Resolve DeepSeek API key from env var first, then local secrets.json."""
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_key:
        return env_key
    stored = str(_load_secrets_dict().get("deepseek_api_key", "")).strip()
    return stored or None


def has_deepseek_api_key() -> bool:
    return get_deepseek_api_key() is not None


def mask_api_key(key: str | None) -> str | None:
    if not key:
        return None
    if len(key) <= 8:
        return "••••"
    return f"{key[:3]}••••{key[-4:]}"


def set_deepseek_api_key(api_key: str | None) -> None:
    ensure_atlas_dirs()
    sp = _active_secrets_path()
    secrets = _load_secrets_dict()
    if api_key is None or not api_key.strip():
        secrets.pop("deepseek_api_key", None)
    else:
        secrets["deepseek_api_key"] = api_key.strip()
    sp.write_text(json.dumps(secrets, ensure_ascii=False, indent=2), encoding="utf-8")
    _restrict_windows_acl(sp)


def get_siliconflow_api_key_with_source() -> tuple[str | None, str]:
    """Resolve SiliconFlow API key (env -> local secrets.json -> configured DSH store fallback) without echoing secrets."""
    env_key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if env_key:
        return env_key, "env"
    stored = str(_load_secrets_dict().get("siliconflow_api_key", "")).strip()
    if stored:
        return stored, "atlas_secrets"
    dsh_store = _resolve_dsh_rag_store_dir() / "store.json"
    if dsh_store.exists():
        try:
            st = json.loads(dsh_store.read_text(encoding="utf-8"))
            sf = (st.get("providers") or {}).get("siliconflow") or {}
            if isinstance(sf, dict):
                dk = str(sf.get("apiKey") or "").strip()
                if dk:
                    return dk, "dsh_fallback"
        except Exception:
            pass
    return None, "none"


def get_siliconflow_api_key() -> str | None:
    key, _ = get_siliconflow_api_key_with_source()
    return key


def set_siliconflow_api_key(api_key: str | None) -> None:
    ensure_atlas_dirs()
    sp = _active_secrets_path()
    secrets = _load_secrets_dict()
    if api_key is None or not api_key.strip():
        secrets.pop("siliconflow_api_key", None)
    else:
        secrets["siliconflow_api_key"] = api_key.strip()
    sp.write_text(json.dumps(secrets, ensure_ascii=False, indent=2), encoding="utf-8")
    _restrict_windows_acl(sp)


def detect_everything_available() -> dict[str, Any]:
    dll = next((str(p) for p in EVERYTHING_DLL_CANDIDATES if p.exists()), None)
    es = next((str(p) for p in EVERYTHING_ES_CANDIDATES if p.exists()), None)
    exe_exists = (EVERYTHING_DIR / "Everything.exe").exists()
    return {
        "installed": exe_exists,
        "dll_path": dll,
        "es_path": es,
        "bridge_ready": bool(dll or es),
    }


def detect_soffice_path() -> str | None:
    for p in SOFFICE_CANDIDATES:
        if p.exists():
            return str(p)
    return None
