"""Onboarding auto-discovery, native folder picker, workspace grouping, and Agent init prompt generator.

Strictly READ-ONLY on user directories and agent databases.
NEVER opens credential/secret files (e.g. dsh-ssh.json, .env, *secret*, *token*, *key*, *password*).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .config import (
    API_BASE_URL,
    DEFAULT_OPTIONAL_MODULES,
    DEFAULT_OPTIONAL_SKILLS,
    REPO_ROOT,
    SKIP_DIR_NAMES,
    get_optional_skills,
    get_workspace_groups,
    is_privacy_excluded,
    is_reparse_point,
    load_settings,
    normalize_optional_modules,
    normalize_optional_skills,
    normalize_workspace_groups,
    save_settings,
    strip_win_extended_prefix,
)
from .schema import ensure_migrations, make_stable_id, utc_now_iso

# ---------------------------------------------------------------------------
# Strict secret / credential file guard (NEVER open matching paths)
# ---------------------------------------------------------------------------

_SECRET_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "dsh-ssh.json",
        "secrets.json",
        "credentials.json",
        ".env",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
    }
)

_HARMLESS_ENV_SUFFIXES: tuple[str, ...] = (
    ".example",
    ".template",
    ".sample",
    ".docker",
    ".dist",
    ".schema",
    ".defaults",
)

_SECRET_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[._\-])(?:secret|token|password|passwd|credential|apikey|api_key)(?:$|[._\-])", re.IGNORECASE),
    re.compile(r"(?:^|[._\-])(?:private[-_]?key|ssh[-_]?key|auth[-_]?key)(?:$|[._\-])", re.IGNORECASE),
    re.compile(r"\.(?:pem|key|p12|pfx|jks|kdbx)$", re.IGNORECASE),
)

_OS_BLOCKED_PREFIXES_WIN: tuple[str, ...] = (
    "c:/windows",
    "c:/program files",
    "c:/program files (x86)",
    "c:/programdata",
    "c:/$recycle.bin",
    "c:/system volume information",
)

_OS_BLOCKED_PREFIXES_POSIX: tuple[str, ...] = (
    "/system",
    "/usr",
    "/etc",
    "/var",
    "/tmp",
    "/proc",
    "/sys",
    "/dev",
    "/bin",
    "/sbin",
)

_SKIP_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".system_generated",
        "temp",
        "tmp",
        "smoke-workspace",
        "researchatlas",
    }
)

_RESEARCH_MARKER_EXTS: frozenset[str] = frozenset(
    {".tex", ".bib", ".ipynb", ".opju", ".mph", ".emd", ".h5oina", ".dm3", ".dm4", ".dm5", ".oipx"}
)
_RESEARCH_DIR_HINTS: frozenset[str] = frozenset(
    {"research", "experiments", "experiment", "manuscript", "manuscripts", "papers", "thesis", "dissertation", "lab", "simulations", "科研", "论文", "实验"}
)
_DOC_MARKER_EXTS: frozenset[str] = frozenset({".md", ".docx", ".doc", ".pptx", ".ppt", ".pdf", ".rst"})

_OPTIONAL_MODULE_META: tuple[dict[str, str], ...] = (
    {
        "key": "zotero",
        "label_zh": "Zotero 文献库",
        "label_en": "Zotero Paper Library",
        "desc_zh": "同步本地 Zotero 数据库与参考文献目录",
        "desc_en": "Sync local Zotero bibliography and attached PDFs",
    },
    {
        "key": "mineru",
        "label_zh": "MinerU PDF 解析",
        "label_en": "MinerU PDF Parser",
        "desc_zh": "深度解析学术 PDF 全文、公式与图表（需本地安装 MinerU）",
        "desc_en": "Deep PDF fulltext, formula, and figure extraction (requires local MinerU)",
    },
    {
        "key": "deepseek",
        "label_zh": "DeepSeek 语义搜索",
        "label_en": "DeepSeek Semantic Search",
        "desc_zh": "联网语义扩展与结果重排（需配置 DeepSeek API Key）",
        "desc_en": "Cloud query expansion and reranking (requires DeepSeek API key)",
    },
    {
        "key": "compute_ops",
        "label_zh": "算力监控与调度",
        "label_en": "Compute Monitor & Broker",
        "desc_zh": "监控本地或多机 CPU/GPU 与集群任务",
        "desc_en": "Monitor local or multi-host CPU/GPU pools and batch jobs",
    },
    {
        "key": "libreoffice",
        "label_zh": "LibreOffice 文档预览",
        "label_en": "LibreOffice Document Previews",
        "desc_zh": "将 Word/PPT/Excel 渲染为逐页缩略图",
        "desc_en": "Render Word/PowerPoint/Excel pages to preview thumbnails",
    },
    {
        "key": "fastembed",
        "label_zh": "本地向量检索 (FastEmbed)",
        "label_en": "Local Vector Search (FastEmbed)",
        "desc_zh": "离线稠密向量语义召回（首次使用会下载模型）",
        "desc_en": "Offline dense vector retrieval (downloads local embedding model on first use)",
    },
)

_OPTIONAL_SKILL_META: tuple[dict[str, str], ...] = (
    {
        "key": "paper_library",
        "skill_name": "atlas-paper-library",
        "cli_flag": "--with-papers",
        "label_zh": "论文检索配套 Skill (`atlas-paper-library`)",
        "label_en": "Paper Library Companion Skill (`atlas-paper-library`)",
        "desc_zh": "Zotero 与 MinerU 文献全文、图表标题定位规程",
        "desc_en": "Zotero + MinerU fulltext and figure-caption lookup protocol",
    },
    {
        "key": "compute_ops",
        "skill_name": "atlas-compute-ops",
        "cli_flag": "--with-compute",
        "label_zh": "算力调度配套 Skill (`atlas-compute-ops`)",
        "label_en": "Compute Ops Companion Skill (`atlas-compute-ops`)",
        "desc_zh": "多机 CPU/GPU 租约协调与后台任务看门狗工作流",
        "desc_en": "Multi-host CPU/GPU lease gate and zero-token watchdog workflow",
    },
    {
        "key": "visual_declutter",
        "skill_name": "visual-cognitive-declutter",
        "cli_flag": "--with-declutter",
        "label_zh": "界面与科研绘图减负 Skill (`visual-cognitive-declutter`)",
        "label_en": "Visual & Scientific Declutter Skill (`visual-cognitive-declutter`)",
        "desc_zh": "消除界面与科研图表中的工程黑话、堆叠徽章与图例拥挤",
        "desc_en": "Eliminate jargon, badge clutter, and chart-legend congestion in UIs and figures",
    },
)


def is_secret_or_credential_path(path: str | Path) -> bool:
    """Return True if path looks like a secret/credential file that MUST NEVER be opened."""
    p = Path(str(path))
    name_l = p.name.lower()
    if name_l in _SECRET_EXACT_NAMES:
        return True
    if name_l.startswith(".env"):
        if any(name_l.endswith(suf) for suf in _HARMLESS_ENV_SUFFIXES):
            return False
        return True
    if name_l == "key.json" or name_l == "keys.json":
        return True
    for pat in _SECRET_NAME_PATTERNS:
        if pat.search(name_l):
            return True
    # Also honor generic privacy policy
    if is_privacy_excluded(str(p).replace("\\", "/"))[0]:
        return True
    return False


def _normalize_dir_path(raw: str | Path) -> Path | None:
    s = strip_win_extended_prefix(str(raw or "")).strip().strip('"').strip("'")
    if not s:
        return None
    if s.lower().startswith("file://"):
        parsed = urlparse(s)
        decoded = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            s = f"//{parsed.netloc}{decoded}"
        else:
            s = decoded
        # Convert /C:/foo -> C:/foo on Windows
        if len(s) >= 3 and s[0] == "/" and s[2] == ":":
            s = s[1:]
    try:
        p = Path(s)
        if not p.is_absolute():
            return None
        resolved = p.resolve(strict=False)
        return resolved
    except Exception:
        return None


def _path_key(p: Path) -> str:
    s = str(p).replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


def _is_blocked_system_or_temp_dir(p: Path, home_dir: Path) -> bool:
    norm_p = p.resolve(strict=False)
    norm_home = home_dir.resolve(strict=False)
    norm = str(norm_p).replace("\\", "/").rstrip("/")
    norm_l = norm.lower()
    home_l = str(norm_home).replace("\\", "/").rstrip("/").lower()

    # Reject bare drive roots ("C:", "D:", "/") and user home root itself
    if len(norm) <= 3 or norm_l == home_l:
        return True

    # Determine whether `p` sits inside `home_dir` so test harnesses using a temp home_dir
    # are checked relative to `home_dir` rather than rejecting `home_dir`'s own temp parent.
    rel_to_home: Path | None = None
    try:
        rel_to_home = norm_p.relative_to(norm_home)
    except ValueError:
        rel_to_home = None

    check_norm_l = (
        "/" + rel_to_home.as_posix().lower().strip("/")
        if rel_to_home is not None
        else norm_l
    )
    check_parts_l = [
        part.lower()
        for part in (rel_to_home.parts if rel_to_home is not None else norm_p.parts)
    ]

    # Reject Windows/POSIX system directories (only when outside custom home_dir)
    if rel_to_home is None:
        for pref in _OS_BLOCKED_PREFIXES_WIN:
            if norm_l == pref or norm_l.startswith(pref + "/"):
                return True
        if os.name != "nt":
            for pref in _OS_BLOCKED_PREFIXES_POSIX:
                if norm_l == pref or norm_l.startswith(pref + "/"):
                    return True

    # Reject AppData\Local\Temp, AppData\Roaming, AppData\Local\Programs, internal agent runtime dirs
    if (
        "/appdata/local/temp" in check_norm_l
        or "/appdata/roaming" in check_norm_l
        or "/appdata/local/programs" in check_norm_l
    ):
        return True
    if "/.gemini/antigravity/brain" in check_norm_l or "/.gemini/antigravity-cli" in check_norm_l:
        return True
    if "/.codex/sessions" in check_norm_l or "/.codex/tmp" in check_norm_l:
        return True

    for part in check_parts_l:
        if part in _SKIP_PATH_SEGMENTS:
            return True
        if part.startswith("antigravity-turbo-check") or part.startswith(".tmp"):
            return True

    if is_secret_or_credential_path(norm_p):
        return True
    return False


def _quick_inspect_directory(path: Path, *, max_entries: int = 400) -> tuple[int, list[str], str]:
    """Fast, strictly read-only metadata scan estimating file count, markers, and suggested group."""
    markers: set[str] = set()
    file_count = 0
    visited = 0

    try:
        top_entries = list(os.scandir(path))
    except OSError:
        return 0, [], "general"

    top_names_l = {e.name.lower() for e in top_entries}
    if ".git" in top_names_l:
        markers.add("git")
    if top_names_l & {"pyproject.toml", "setup.py", "requirements.txt", "poetry.lock", "uv.lock"}:
        markers.add("python")
    if top_names_l & {"package.json", "tsconfig.json", "pnpm-lock.yaml", "yarn.lock"}:
        markers.add("node")
    if "cargo.toml" in top_names_l:
        markers.add("rust")
    if "go.mod" in top_names_l:
        markers.add("go")
    if top_names_l & {"index.html", "vite.config.ts", "vite.config.js", "next.config.js", "next.config.mjs"}:
        markers.add("web")
    if top_names_l & {"readme.md", "docs", "documentation"}:
        markers.add("docs")
    if top_names_l & _RESEARCH_DIR_HINTS:
        markers.add("research")

    subdirs_to_peek: list[Path] = []
    for entry in top_entries:
        visited += 1
        if visited > max_entries:
            break
        name_l = entry.name.lower()
        try:
            if entry.is_dir(follow_symlinks=False):
                if name_l in SKIP_DIR_NAMES or name_l.startswith("."):
                    continue
                if not is_reparse_point(entry.path):
                    subdirs_to_peek.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                file_count += 1
                ext_l = Path(name_l).suffix
                if ext_l == ".py":
                    markers.add("python")
                elif ext_l in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
                    markers.add("node")
                elif ext_l == ".rs":
                    markers.add("rust")
                elif ext_l in (".html", ".htm"):
                    markers.add("web")
                elif ext_l in _RESEARCH_MARKER_EXTS:
                    markers.add("research")
                elif ext_l in _DOC_MARKER_EXTS:
                    markers.add("docs")
        except OSError:
            continue

    # Peek 1 level deeper (bounded) so parent workspaces show realistic file counts and markers
    for sd in subdirs_to_peek[:20]:
        if visited > max_entries:
            break
        try:
            with os.scandir(sd) as it:
                for sub_e in it:
                    visited += 1
                    if visited > max_entries:
                        break
                    sname_l = sub_e.name.lower()
                    if sname_l in SKIP_DIR_NAMES:
                        continue
                    try:
                        if sub_e.is_file(follow_symlinks=False):
                            file_count += 1
                            sext = Path(sname_l).suffix
                            if sext == ".py":
                                markers.add("python")
                            elif sext in (".ts", ".tsx", ".js", ".jsx"):
                                markers.add("node")
                            elif sext == ".rs":
                                markers.add("rust")
                            elif sext in _RESEARCH_MARKER_EXTS:
                                markers.add("research")
                            elif sext in _DOC_MARKER_EXTS:
                                markers.add("docs")
                        elif sub_e.is_dir(follow_symlinks=False) and sname_l in _RESEARCH_DIR_HINTS:
                            markers.add("research")
                    except OSError:
                        continue
        except OSError:
            continue

    # Order markers deterministically
    marker_order = ("git", "python", "node", "rust", "go", "web", "docs", "research")
    ordered_markers = [m for m in marker_order if m in markers]

    name_tokens = set(re.split(r"[\s_\-/\\]+", path.name.lower()))
    is_research = "research" in markers or bool(name_tokens & _RESEARCH_DIR_HINTS)
    suggested_group = "research" if is_research else "general"
    return file_count, ordered_markers, suggested_group


def _open_sqlite_readonly(db_path: Path, timeout_s: float = 1.5) -> sqlite3.Connection | None:
    if not db_path.exists() or not db_path.is_file() or is_secret_or_credential_path(db_path):
        return None
    try:
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout_s)
        conn.execute("PRAGMA query_only = ON;")
        conn.execute(f"PRAGMA busy_timeout = {int(timeout_s * 1000)};")
        return conn
    except Exception:
        return None


def _extract_paths_from_json_obj(obj: Any, out: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if isinstance(v, str) and kl in (
                "folderuri",
                "workspaceuri",
                "workspacepath",
                "rootpath",
                "root_path",
                "cwd",
                "path",
                "dir",
                "directory",
            ):
                out.append(v)
            elif isinstance(v, (dict, list)):
                _extract_paths_from_json_obj(v, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_paths_from_json_obj(item, out)


def _looks_like_dsh_root(p: Path) -> bool:
    if not p.exists() or not p.is_dir():
        return False
    name_l = p.name.lower()
    if name_l in ("dsh", ".dsh") or name_l.startswith("dsh-") or name_l.endswith("-dsh"):
        return True
    try:
        children = {e.name.lower() for e in os.scandir(p) if e.is_dir(follow_symlinks=False)}
    except OSError:
        return False
    if {"packages", "desktop", "sources"} <= children:
        return True
    if {"data", "packages"} <= children and (p / "data" / "workspace").is_dir():
        return True
    return False


def discover_local_project_dirs(
    conn: sqlite3.Connection | None = None,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Auto-detect local project directories across Antigravity, Codex, and DSH (strictly READ-ONLY).

    NEVER opens credential/secret files such as `dsh-ssh.json`, `.env`, `*secret*`, `*token*`, `*key*`, `*password*`.
    """
    home = (home_dir or Path.home()).resolve(strict=False)
    env_map = env if env is not None else dict(os.environ)

    # Track candidates keyed by normalized path key
    # value: {"path": Path, "sources": list[str], "primary_source": str}
    discovered: dict[str, dict[str, Any]] = {}
    ag_roots: list[str] = []
    cx_roots: list[str] = []
    dsh_roots: list[str] = []
    all_raw_paths: list[Path] = []

    def _register_candidate(raw_path: str | Path, source: str) -> Path | None:
        norm_p = _normalize_dir_path(raw_path)
        if norm_p is None:
            return None
        all_raw_paths.append(norm_p)
        if not norm_p.exists() or not norm_p.is_dir() or is_reparse_point(norm_p):
            return None
        if _is_blocked_system_or_temp_dir(norm_p, home):
            return None
        key = _path_key(norm_p)
        if key not in discovered:
            discovered[key] = {
                "path": norm_p,
                "sources": [source],
                "primary_source": source,
            }
        else:
            if source not in discovered[key]["sources"]:
                discovered[key]["sources"].append(source)
            # Prefer `dsh` as primary source when path lives inside a DSH root
            if source == "dsh":
                discovered[key]["primary_source"] = "dsh"
        return norm_p

    # ------------------------------------------------------------------
    # 1. Antigravity (`antigravity`)
    # ------------------------------------------------------------------
    ag_home = home / ".gemini" / "antigravity"
    ag_scratch = ag_home / "scratch"
    ag_projects_dir = home / ".gemini" / "config" / "projects"
    ag_db_path = ag_home / "conversation_summaries.db"
    ag_detected = False

    if ag_home.exists() or ag_projects_dir.exists():
        ag_detected = True

    if ag_scratch.exists() and ag_scratch.is_dir():
        ag_roots.append(str(ag_scratch))
        try:
            for entry in sorted(os.scandir(ag_scratch), key=lambda e: e.name.lower()):
                if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                    _register_candidate(entry.path, "antigravity")
        except OSError:
            pass

    if ag_projects_dir.exists() and ag_projects_dir.is_dir():
        ag_roots.append(str(ag_projects_dir))
        try:
            for fp in sorted(ag_projects_dir.glob("*.json")):
                if is_secret_or_credential_path(fp):
                    continue
                try:
                    raw_obj = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    continue
                found_strs: list[str] = []
                _extract_paths_from_json_obj(raw_obj, found_strs)
                for ps in found_strs:
                    _register_candidate(ps, "antigravity")
        except OSError:
            pass

    ag_conn = _open_sqlite_readonly(ag_db_path)
    if ag_conn is not None:
        ag_detected = True
        if str(ag_home) not in ag_roots:
            ag_roots.append(str(ag_home))
        try:
            tbls = {str(r[0]) for r in ag_conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            if "conversation_summaries" in tbls:
                cols = {str(r[1]) for r in ag_conn.execute("PRAGMA table_info(conversation_summaries);").fetchall()}
                if "workspace_uris" in cols:
                    rows = ag_conn.execute(
                        "SELECT DISTINCT workspace_uris FROM conversation_summaries "
                        "WHERE workspace_uris IS NOT NULL AND workspace_uris != '' LIMIT 120;"
                    ).fetchall()
                    for r in rows:
                        raw_val = str(r[0] or "").strip()
                        if not raw_val:
                            continue
                        if raw_val.startswith("["):
                            try:
                                uris = json.loads(raw_val)
                                if isinstance(uris, list):
                                    for u in uris:
                                        if isinstance(u, str):
                                            _register_candidate(u, "antigravity")
                                    continue
                            except Exception:
                                pass
                        _register_candidate(raw_val, "antigravity")
        except Exception:
            pass
        finally:
            ag_conn.close()

    # ------------------------------------------------------------------
    # 2. Codex (`codex`)
    # ------------------------------------------------------------------
    cx_home = home / ".codex"
    cx_db_path = cx_home / "state_5.sqlite"
    cx_worktrees = cx_home / "worktrees"
    cx_detected = cx_home.exists()

    cx_conn = _open_sqlite_readonly(cx_db_path)
    if cx_conn is not None:
        cx_detected = True
        cx_roots.append(str(cx_home))
        try:
            tbls = {str(r[0]) for r in cx_conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            if "project_roots" in tbls:
                for r in cx_conn.execute("SELECT DISTINCT path FROM project_roots WHERE path IS NOT NULL AND path != '' LIMIT 120;").fetchall():
                    _register_candidate(str(r[0]), "codex")
            if "threads" in tbls:
                cols = {str(r[1]) for r in cx_conn.execute("PRAGMA table_info(threads);").fetchall()}
                order_col = "updated_at DESC" if "updated_at" in cols else "rowid DESC"
                if "cwd" in cols:
                    for r in cx_conn.execute(
                        f"SELECT DISTINCT cwd FROM threads WHERE cwd IS NOT NULL AND cwd != '' ORDER BY {order_col} LIMIT 120;"
                    ).fetchall():
                        _register_candidate(str(r[0]), "codex")
        except Exception:
            pass
        finally:
            cx_conn.close()

    if cx_worktrees.exists() and cx_worktrees.is_dir():
        cx_detected = True
        if str(cx_worktrees) not in cx_roots:
            cx_roots.append(str(cx_worktrees))
        try:
            for entry in sorted(os.scandir(cx_worktrees), key=lambda e: e.name.lower()):
                if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                    _register_candidate(entry.path, "codex")
        except OSError:
            pass

    # ------------------------------------------------------------------
    # 3. DSH (`dsh`) — strictly NEVER reads dsh-ssh.json or credentials!
    # ------------------------------------------------------------------
    dsh_detected = False
    dsh_candidate_roots: list[Path] = []
    seen_dsh_roots: set[str] = set()

    def _add_dsh_root(p: Path) -> None:
        nonlocal dsh_detected
        if not p.exists() or not p.is_dir() or is_reparse_point(p):
            return
        k = _path_key(p)
        if k in seen_dsh_roots:
            return
        seen_dsh_roots.add(k)
        dsh_detected = True
        dsh_candidate_roots.append(p)
        dsh_roots.append(str(p))

    for env_key in ("DSH_HOME", "DSH_WORKSPACE"):
        val = str(env_map.get(env_key) or "").strip()
        if val:
            ep = _normalize_dir_path(val)
            if ep is not None and ep.exists() and ep.is_dir():
                _add_dsh_root(ep)

    dot_dsh = home / ".dsh"
    if dot_dsh.exists() and dot_dsh.is_dir():
        dsh_detected = True
        for sub_name in ("profiles", "data"):
            sd = dot_dsh / sub_name
            if sd.exists() and sd.is_dir():
                if str(sd) not in dsh_roots:
                    dsh_roots.append(str(sd))
                try:
                    for entry in sorted(os.scandir(sd), key=lambda e: e.name.lower()):
                        # Explicitly skip dsh-ssh.json and any secret/credential file or dir
                        if is_secret_or_credential_path(entry.path):
                            continue
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                            # Register workspace/project directories under ~/.dsh/data if substantial
                            if sub_name == "data":
                                _register_candidate(entry.path, "dsh")
                except OSError:
                    pass

    # Infer DSH roots referenced inside Antigravity / Codex workspaces (e.g. a DSH monorepo or data/workspace tree)
    for rp in list(all_raw_paths):
        cur = rp
        for _ in range(4):
            if _looks_like_dsh_root(cur):
                _add_dsh_root(cur)
                break
            if cur.parent == cur:
                break
            cur = cur.parent

    for dr in dsh_candidate_roots:
        _register_candidate(dr, "dsh")
        # Scan `<dsh_root>/data/workspace/*` or `<dsh_root>/workspaces/*` cleanly
        for sub_rel in (("data", "workspace"), ("workspaces",)):
            ws_dir = dr.joinpath(*sub_rel)
            if ws_dir.exists() and ws_dir.is_dir() and not is_reparse_point(ws_dir):
                if str(ws_dir) not in dsh_roots:
                    dsh_roots.append(str(ws_dir))
                try:
                    for entry in sorted(os.scandir(ws_dir), key=lambda e: e.name.lower()):
                        if is_secret_or_credential_path(entry.path):
                            continue
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                            _register_candidate(entry.path, "dsh")
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # 4. Existing workspaces in atlas.db
    # ------------------------------------------------------------------
    existing_workspaces: list[dict[str, Any]] = []
    indexed_root_keys: list[str] = []
    if conn is not None:
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(workspaces);").fetchall()}
            has_gid = "group_id" in cols
            rows = conn.execute(
                "SELECT id, label, root_path, kind, domain, file_count, enabled"
                + (", group_id" if has_gid else "")
                + " FROM workspaces WHERE kind IN ('corpus', 'external_corpus') ORDER BY created_at ASC, id ASC;"
            ).fetchall()
            for r in rows:
                rp_str = str(r["root_path"] or "")
                norm_rp = _normalize_dir_path(rp_str)
                if norm_rp is not None and int(r["enabled"] or 0) == 1:
                    indexed_root_keys.append(_path_key(norm_rp))
                existing_workspaces.append(
                    {
                        "id": str(r["id"]),
                        "label": str(r["label"]),
                        "root_path": rp_str,
                        "domain": str(r["domain"] or "general"),
                        "group_id": str(r["group_id"] or "") if has_gid else "",
                        "file_count": int(r["file_count"] or 0),
                    }
                )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 5. Build enriched candidate list & source counts
    # ------------------------------------------------------------------
    self_repo_key = _path_key(REPO_ROOT.resolve(strict=False))
    candidates: list[dict[str, Any]] = []
    source_counts = {"antigravity": 0, "codex": 0, "dsh": 0}

    for key, info in discovered.items():
        p: Path = info["path"]
        primary_src = str(info["primary_source"])
        src_list = list(info["sources"])
        for s_tag in src_list:
            if s_tag in source_counts:
                source_counts[s_tag] += 1

        already_indexed = any(key == ik or key.startswith(ik + "/") for ik in indexed_root_keys)
        file_count_est, markers, suggested_group = _quick_inspect_directory(p)
        is_self = key == self_repo_key

        candidates.append(
            {
                "path": str(p),
                "name": p.name or str(p),
                "source": primary_src,
                "sources": src_list,
                "exists": True,
                "file_count_est": file_count_est,
                "detected_markers": markers,
                "already_indexed": already_indexed,
                "suggested_group": suggested_group,
                "is_self_repo": is_self,
            }
        )

    candidates.sort(
        key=lambda c: (
            1 if c["is_self_repo"] else 0,
            0 if c["already_indexed"] else 1,
            -int(c["file_count_est"]),
            str(c["name"]).lower(),
        )
    )

    return {
        "sources": {
            "antigravity": {
                "detected": ag_detected,
                "root_paths": ag_roots,
                "count": source_counts["antigravity"],
            },
            "codex": {
                "detected": cx_detected,
                "root_paths": cx_roots,
                "count": source_counts["codex"],
            },
            "dsh": {
                "detected": dsh_detected,
                "root_paths": dsh_roots,
                "count": source_counts["dsh"],
            },
        },
        "candidates": candidates,
        "existing_workspaces": existing_workspaces,
    }


# ---------------------------------------------------------------------------
# Native OS folder picker dialog
# ---------------------------------------------------------------------------


def browse_local_folder_dialog(initial_dir: str | None = None) -> str | None:
    """Open a native OS folder selection dialog and return the chosen folder path or None."""
    init_str = ""
    if initial_dir:
        np = _normalize_dir_path(initial_dir)
        if np is not None and np.exists() and np.is_dir():
            init_str = str(np)

    if os.name == "nt":
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$owner = New-Object System.Windows.Forms.Form; "
            "$owner.TopMost = $true; "
            "$owner.StartPosition = 'Manual'; "
            "$owner.Location = New-Object System.Drawing.Point(-32000, -32000); "
            "$owner.ShowInTaskbar = $false; "
            "$owner.Opacity = 0; "
            "$owner.Show(); "
            "$owner.Activate(); "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$dlg.Description = 'Select a project folder to index in Research Atlas (read-only)'; "
            "$dlg.ShowNewFolderButton = $false; "
            "if ($env:ATLAS_BROWSE_INITIAL_DIR -and (Test-Path -LiteralPath $env:ATLAS_BROWSE_INITIAL_DIR)) { "
            "  $dlg.SelectedPath = $env:ATLAS_BROWSE_INITIAL_DIR "
            "}; "
            "$res = $dlg.ShowDialog($owner); "
            "$owner.Close(); "
            "$owner.Dispose(); "
            "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::WriteLine($dlg.SelectedPath) }"
        )
        run_env = dict(os.environ)
        if init_str:
            run_env["ATLAS_BROWSE_INITIAL_DIR"] = init_str
        else:
            run_env.pop("ATLAS_BROWSE_INITIAL_DIR", None)
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                env=run_env,
                check=False,
            )
            chosen = (proc.stdout or "").strip().splitlines()
            if chosen:
                sel = chosen[-1].strip()
                if sel:
                    return sel
            return None
        except Exception:
            pass

    # Cross-platform tkinter fallback
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            chosen_path = filedialog.askdirectory(
                initialdir=init_str or str(Path.home()),
                title="Select a project folder to index in Research Atlas (read-only)",
            )
            return str(chosen_path).strip() or None
        finally:
            root.destroy()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Onboarding status
# ---------------------------------------------------------------------------


def get_onboarding_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return onboarding initialization state, workspace/project counts, optional modules, optional skills, and groups."""
    settings = load_settings()
    optional_modules = normalize_optional_modules(settings.get("optional_modules"))
    optional_skills = get_optional_skills(settings)
    workspace_groups = get_workspace_groups(settings)
    onboarding_completed = bool(settings.get("onboarding_completed", False))

    ws_rows = conn.execute(
        "SELECT id, file_count FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus');"
    ).fetchall()
    # A placeholder 'default-workspace' with 0 files on a fresh install should not hide the onboarding wizard
    effective_workspaces = [
        r
        for r in ws_rows
        if onboarding_completed or str(r["id"]) != "default-workspace" or int(r["file_count"] or 0) > 0
    ]
    workspace_count = len(effective_workspaces)
    project_count = int(conn.execute("SELECT COUNT(*) AS c FROM projects;").fetchone()["c"])

    return {
        "initialized": bool(onboarding_completed or workspace_count > 0 or project_count > 0),
        "onboarding_completed": onboarding_completed,
        "workspace_count": workspace_count,
        "project_count": project_count,
        "optional_modules": optional_modules,
        "optional_skills": optional_skills,
        "workspace_groups": workspace_groups,
    }


# ---------------------------------------------------------------------------
# Agent Initialization Prompt Generator (Bilingual ZH + EN)
# ---------------------------------------------------------------------------


def _normalize_selected_dirs(raw_dirs: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    if not isinstance(raw_dirs, list):
        return out
    for item in raw_dirs:
        if isinstance(item, str):
            raw_path = item.strip()
            name = Path(raw_path).name or raw_path
            source = "custom"
            group_id = ""
            domain = "general"
        elif isinstance(item, dict):
            raw_path = str(item.get("path") or "").strip()
            name = str(item.get("name") or "").strip() or Path(raw_path).name or raw_path
            source = str(item.get("source") or "custom").strip().lower()
            group_id = str(item.get("group_id") or "").strip()
            domain = str(item.get("domain") or "general").strip().lower()
        else:
            continue
        if not raw_path:
            continue
        if source not in ("antigravity", "codex", "dsh", "custom"):
            source = "custom"
        if domain not in ("general", "research", "coursework", "infra"):
            domain = "general"
        norm_key = raw_path.replace("\\", "/").rstrip("/").lower() if os.name == "nt" else raw_path.rstrip("/")
        if norm_key in seen:
            continue
        seen.add(norm_key)
        out.append(
            {
                "path": raw_path,
                "name": name,
                "source": source,
                "group_id": group_id,
                "domain": domain,
            }
        )
    return out


def generate_agent_init_prompt(payload: dict[str, Any]) -> dict[str, Any]:
    """Generate structured Chinese & English Agent Initialization Prompts for any coding/research agent."""
    selected_dirs = _normalize_selected_dirs(payload.get("selected_dirs"))
    mode = "grouped" if str(payload.get("mode") or "unified").strip().lower() == "grouped" else "unified"
    optional_modules = normalize_optional_modules(payload.get("optional_modules"))
    optional_skills = normalize_optional_skills(payload.get("optional_skills"))
    raw_groups = payload.get("groups")
    norm_groups = normalize_workspace_groups({"mode": mode, "groups": raw_groups or []})["groups"]

    # Attach selected paths to their assigned groups for grouped display
    group_by_id = {g["id"]: g for g in norm_groups}
    for d in selected_dirs:
        gid = d["group_id"]
        if gid and gid in group_by_id and d["path"] not in group_by_id[gid]["paths"]:
            group_by_id[gid]["paths"].append(d["path"])

    enabled_meta = [m for m in _OPTIONAL_MODULE_META if optional_modules.get(m["key"], False)]
    disabled_meta = [m for m in _OPTIONAL_MODULE_META if not optional_modules.get(m["key"], False)]
    enabled_skill_meta = [s for s in _OPTIONAL_SKILL_META if optional_skills.get(s["key"], False)]
    disabled_skill_meta = [s for s in _OPTIONAL_SKILL_META if not optional_skills.get(s["key"], False)]

    install_flags = [s["cli_flag"] for s in enabled_skill_meta]
    install_cmd = "node plugin/install.mjs" + (" " + " ".join(install_flags) if install_flags else "")

    source_labels_zh = {
        "antigravity": "Antigravity",
        "codex": "Codex",
        "dsh": "DSH",
        "custom": "本地自选目录",
    }
    source_labels_en = {
        "antigravity": "Antigravity",
        "codex": "Codex",
        "dsh": "DSH",
        "custom": "Custom Folder",
    }

    # Format directory bullet lists
    dir_lines_zh: list[str] = []
    dir_lines_en: list[str] = []
    for idx, d in enumerate(selected_dirs, 1):
        g_obj = group_by_id.get(d["group_id"])
        g_tag_zh = f" · 分组：{g_obj['name']} (`{g_obj['id']}`)" if (mode == "grouped" and g_obj) else ""
        g_tag_en = f" | group: {g_obj['name']} (`{g_obj['id']}`)" if (mode == "grouped" and g_obj) else ""
        dir_lines_zh.append(
            f"{idx}. `{d['path']}`（名称：`{d['name']}` · 来源：{source_labels_zh.get(d['source'], d['source'])} · 领域：`{d['domain']}`{g_tag_zh}）"
        )
        dir_lines_en.append(
            f"{idx}. `{d['path']}` (name: `{d['name']}` | source: {source_labels_en.get(d['source'], d['source'])} | domain: `{d['domain']}`{g_tag_en})"
        )
    if not dir_lines_zh:
        dir_lines_zh.append("- （尚未选择目录，请先确认需要纳入索引的本地项目文件夹）")
        dir_lines_en.append("- (No directories selected yet; confirm the local project folders to index first.)")

    # Grouping section
    if mode == "grouped" and norm_groups:
        grp_lines_zh = ["**分组管理模式 (`grouped`)**：请严格按以下分组将识别出的逻辑项目写入对应的 `group_id` 与 `domain`："]
        grp_lines_en = ["**Grouped Mode (`grouped`)**: Map discovered logical projects to the exact `group_id` and `domain` below:"]
        for g in norm_groups:
            plist = ", ".join(f"`{p}`" for p in g["paths"]) if g["paths"] else "（待分配目录）"
            plist_en = ", ".join(f"`{p}`" for p in g["paths"]) if g["paths"] else "(no folders assigned yet)"
            grp_lines_zh.append(f"- 分组 **{g['name']}** (`id={g['id']}`, `domain={g['domain']}`): {plist}")
            grp_lines_en.append(f"- Group **{g['name']}** (`id={g['id']}`, `domain={g['domain']}`): {plist_en}")
        group_block_zh = "\n".join(grp_lines_zh)
        group_block_en = "\n".join(grp_lines_en)
    else:
        group_block_zh = "**全部统一管理模式 (`unified`)**：所有选定目录合并在同一个图谱与搜索空间内，按清晰的项目/子项目层级组织即可（`group_id` 可留空 `\"\"`）。"
        group_block_en = "**Unified Mode (`unified`)**: All selected directories share one unified knowledge graph and search space (leave `group_id` as `\"\"`)."

    # Optional modules section
    enabled_zh = (
        "\n".join(f"- ✅ `{m['key']}` — {m['label_zh']}（{m['desc_zh']}）" for m in enabled_meta)
        if enabled_meta
        else "- （无已开启的可选重型扩展，仅使用轻量核心本地索引）"
    )
    disabled_zh = (
        "\n".join(f"- ⛔ `{m['key']}` — {m['label_zh']}（已关闭：严禁调用、扫描或安装该模块）" for m in disabled_meta)
        if disabled_meta
        else "- （所有可选扩展均已开启）"
    )
    enabled_en = (
        "\n".join(f"- [ENABLED] `{m['key']}` — {m['label_en']} ({m['desc_en']})" for m in enabled_meta)
        if enabled_meta
        else "- (None enabled — use lightweight core local indexing only.)"
    )
    disabled_en = (
        "\n".join(f"- [DISABLED] `{m['key']}` — {m['label_en']} (DO NOT invoke, probe, or install)" for m in disabled_meta)
        if disabled_meta
        else "- (All optional modules are enabled.)"
    )

    enabled_skills_zh = (
        "\n".join(f"- ✅ `{s['skill_name']}`（`{s['cli_flag']}`）— {s['desc_zh']}" for s in enabled_skill_meta)
        if enabled_skill_meta
        else "- （仅保留轻量核心 `research-atlas` Skill，不额外安装可选配套 Skill）"
    )
    disabled_skills_zh = (
        "\n".join(f"- ⛔ `{s['skill_name']}`（未勾选：**严禁安装或写入全局规则**）" for s in disabled_skill_meta)
        if disabled_skill_meta
        else "- （所有可选配套 Skill 均已勾选）"
    )
    enabled_skills_en = (
        "\n".join(f"- [ENABLED] `{s['skill_name']}` (`{s['cli_flag']}`) — {s['desc_en']}" for s in enabled_skill_meta)
        if enabled_skill_meta
        else "- (Core `research-atlas` skill only; no optional companion skills selected.)"
    )
    disabled_skills_en = (
        "\n".join(f"- [DISABLED] `{s['skill_name']}` (UNCHECKED: DO NOT install or inject into rules)" for s in disabled_skill_meta)
        if disabled_skill_meta
        else "- (All optional companion skills are enabled.)"
    )

    sample_schema = json.dumps(
        {
            "version": "1.0",
            "projects": [
                {
                    "id": "my-web-app",
                    "parent_id": None,
                    "name": "Web Dashboard Application",
                    "short_label": "Web App",
                    "summary": "Frontend and backend source code for the main web application.",
                    "status": "active",
                    "domain": "general",
                    "group_id": norm_groups[0]["id"] if (mode == "grouped" and norm_groups) else "",
                    "ownership": "own_primary",
                    "is_pinned": 1,
                    "tags": ["typescript", "fastapi", "web"],
                    "open_loops": ["Complete v1 release checklist"],
                    "paths": [["my-web-app", "primary", 100]],
                },
                {
                    "id": "data-analysis-study",
                    "parent_id": None,
                    "name": "Experimental Data Analysis Study",
                    "short_label": "Data Study",
                    "summary": "Analysis notebooks, datasets, figures, and manuscript drafts.",
                    "status": "active",
                    "domain": "research",
                    "group_id": norm_groups[-1]["id"] if (mode == "grouped" and norm_groups) else "",
                    "ownership": "own_primary",
                    "is_pinned": 0,
                    "tags": ["python", "analysis", "report"],
                    "open_loops": ["Verify summary figure calibration"],
                    "paths": [["data-analysis-study", "primary", 100]],
                },
            ],
            "edges": [
                {
                    "source_id": "my-web-app",
                    "target_id": "data-analysis-study",
                    "edge_type": "supports",
                    "label": "Shared visualization pipeline",
                    "weight": 0.8,
                }
            ],
        },
        ensure_ascii=False,
        indent=2,
    )

    prompt_zh = f"""# Research Atlas 项目目录初始化指令

请作为本地知识与项目整理 Agent，帮我完成 Research Atlas 的首次项目结构初始化。

## 1. 安全边界（必须严格遵守）
- **只读原则**：以下用户目录**严格只读**，严禁移动、重命名、修改或删除其中的任何文件。
- **隐私与凭据隔离**：严禁打开或读取 `.env`、`dsh-ssh.json`、`secrets.json`、`*credentials*`、`*recovery-codes*`、`*.pem`、`*.key`、`id_rsa` 等敏感文件。
- **索引数据位置**：仅允许写入本地应用目录 `%LOCALAPPDATA%\\ResearchAtlas\\`（macOS/Linux 为 `~/.research-atlas/`）。

## 2. 本次纳入索引的目录
{chr(10).join(dir_lines_zh)}

## 3. 目录组织方式
{group_block_zh}

## 4. 可选扩展模块与配套 Skill 状态
已开启模块：
{enabled_zh}

已关闭模块（**严禁调用**）：
{disabled_zh}

已勾选配套 Skill（核心 `research-atlas` 默认精简安装）：
{enabled_skills_zh}

未勾选配套 Skill（**严禁安装**）：
{disabled_skills_zh}

如需同步安装本地 Agent 插件与 Skill，请**严格仅执行**以下精简命令（严禁私自附加未勾选的 `--with-*` 参数或 `--all-optional`）：
```bash
{install_cmd}
```

## 5. 执行步骤
1. **只读巡检顶层结构**：查看上述每个目录的 1–2 层子目录、README、Git 仓库或主要文档类型，识别出清晰的逻辑项目与父子课题关系（跳过 `node_modules`、`.venv`、`.git`、临时目录和单篇论文/纯缓存目录）。
2. **写入项目分类配置**：将整理好的项目清单与关联关系写入 `%LOCALAPPDATA%\\ResearchAtlas\\taxonomy_profile.json`，格式如下：
```json
{sample_schema}
```
3. **触发索引构建**：运行以下任一方式完成扫描与建库：
   - CLI：`python -m research_atlas reconcile`
   - 或调用本地 API：`POST {API_BASE_URL}/api/index/trigger`（JSON Body：`{{"scope": "all"}}`）
4. **验证初始化结果**：
   - 检查 `GET {API_BASE_URL}/api/health` 确认服务状态为 `ok` 且文件/项目计数正常；
   - 检查 `GET {API_BASE_URL}/api/projects?domain=all` 确认识别出的项目与分组均已生效，并向我简要汇报各目录识别结果。
"""

    prompt_en = f"""# Research Atlas Workspace Initialization Instructions

Act as a local workspace organization agent to initialize Research Atlas for my selected directories.

## 1. Strict Safety Rules
- **Read-Only Source Directories**: Treat all selected user directories as STRICTLY READ-ONLY. Never move, rename, edit, or delete user files.
- **Secret & Credential Guard**: NEVER open or read `.env`, `dsh-ssh.json`, `secrets.json`, `*credentials*`, `*recovery-codes*`, `*.pem`, `*.key`, `id_rsa`, or any password/token file.
- **State Location**: Write generated configuration only inside `%LOCALAPPDATA%\\ResearchAtlas\\` (or `~/.research-atlas/` on macOS/Linux).

## 2. Selected Directories to Index
{chr(10).join(dir_lines_en)}

## 3. Organization Mode
{group_block_en}

## 4. Optional Heavy Modules & Companion Skills
Enabled modules:
{enabled_en}

Disabled modules (**DO NOT invoke or probe**):
{disabled_en}

Enabled companion skills (lean core `research-atlas` skill is always included):
{enabled_skills_en}

Disabled companion skills (**DO NOT install**):
{disabled_skills_en}

When installing or syncing the local Agent plugin/skills, run ONLY this exact command (never pass unchecked `--with-*` flags or `--all-optional`):
```bash
{install_cmd}
```

## 5. Step-by-Step Procedure
1. **Read-Only Structure Inspection**: Inspect the top 1–2 levels of each selected directory (READMEs, repo manifests, docs) to identify logical projects and parent/child groupings. Skip `node_modules`, `.venv`, `.git`, temporary folders, and raw paper/cache dumps.
2. **Write Taxonomy Profile**: Save the structured project taxonomy to `%LOCALAPPDATA%\\ResearchAtlas\\taxonomy_profile.json` using this schema:
```json
{sample_schema}
```
3. **Trigger Indexing & Reconciliation**: Run either:
   - CLI: `python -m research_atlas reconcile`
   - Or REST API: `POST {API_BASE_URL}/api/index/trigger` with body `{{"scope": "all"}}`
4. **Verify Health & Projects**:
   - Call `GET {API_BASE_URL}/api/health` and confirm `status == "ok"` with updated workspace/project/file counts.
   - Call `GET {API_BASE_URL}/api/projects?domain=all` to verify all projects and groups appear cleanly, then report a concise summary.
"""

    return {
        "prompt_zh": prompt_zh.strip(),
        "prompt_en": prompt_en.strip(),
        "mode": mode,
        "selected_count": len(selected_dirs),
        "enabled_modules": [m["key"] for m in enabled_meta],
        "disabled_modules": [m["key"] for m in disabled_meta],
        "enabled_skills": [s["skill_name"] for s in enabled_skill_meta],
        "disabled_skills": [s["skill_name"] for s in disabled_skill_meta],
        "install_command": install_cmd,
    }


# ---------------------------------------------------------------------------
# Persist onboarding configuration into workspaces + settings.json
# ---------------------------------------------------------------------------


def configure_onboarding(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist selected directories, grouping mode/groups, optional module toggles, and optional companion skills."""
    ensure_migrations(conn)

    selected_dirs = _normalize_selected_dirs(payload.get("selected_dirs"))
    mode = "grouped" if str(payload.get("mode") or "unified").strip().lower() == "grouped" else "unified"
    optional_modules = normalize_optional_modules(payload.get("optional_modules"))
    optional_skills = normalize_optional_skills(payload.get("optional_skills"))
    raw_groups = payload.get("groups")
    ws_groups = normalize_workspace_groups(
        {
            "mode": mode,
            "active_group_id": "all",
            "groups": raw_groups if isinstance(raw_groups, list) else [],
        }
    )

    group_by_id = {g["id"]: g for g in ws_groups["groups"]}
    for d in selected_dirs:
        gid = d["group_id"]
        if mode == "grouped" and gid and gid in group_by_id:
            if d["path"] not in group_by_id[gid]["paths"]:
                group_by_id[gid]["paths"].append(d["path"])
            if not d["domain"] or d["domain"] == "general":
                gdom = str(group_by_id[gid].get("domain") or "general")
                if gdom in ("general", "research", "coursework", "infra"):
                    d["domain"] = gdom

    # Map existing workspaces by normalized root_path
    existing_rows = conn.execute("SELECT id, root_path, kind FROM workspaces;").fetchall()
    existing_by_path: dict[str, str] = {}
    has_primary_corpus = False
    for r in existing_rows:
        if str(r["kind"]) == "corpus":
            has_primary_corpus = True
        np = _normalize_dir_path(str(r["root_path"] or ""))
        if np is not None:
            existing_by_path[_path_key(np)] = str(r["id"])

    now = utc_now_iso()
    workspaces_added = 0
    workspaces_updated = 0
    persisted_workspaces: list[dict[str, Any]] = []

    for d in selected_dirs:
        norm_p = _normalize_dir_path(d["path"])
        if norm_p is None:
            continue
        if is_secret_or_credential_path(norm_p):
            continue
        pkey = _path_key(norm_p)
        gid = d["group_id"] if mode == "grouped" else ""
        dom = d["domain"] if d["domain"] in ("general", "research", "coursework", "infra") else "general"
        label = d["name"].strip() or norm_p.name or str(norm_p)
        syncthing = 1 if (norm_p / ".stfolder").exists() else 0

        if pkey in existing_by_path:
            ws_id = existing_by_path[pkey]
            conn.execute(
                """
                UPDATE workspaces
                SET label = ?, domain = ?, group_id = ?, enabled = 1, syncthing_detected = ?
                WHERE id = ?;
                """,
                (label, dom, gid, syncthing, ws_id),
            )
            workspaces_updated += 1
        else:
            slug = re.sub(r"[^a-z0-9\-]+", "-", label.lower()).strip("-")[:32]
            ws_id = slug or make_stable_id("ws", str(norm_p), length=12)
            # Ensure unique workspace ID
            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?;", (ws_id,)).fetchone() is not None:
                ws_id = f"{ws_id}-{make_stable_id('ws', str(norm_p), length=6)}"
            ws_kind = "corpus" if not has_primary_corpus else "external_corpus"
            has_primary_corpus = True
            conn.execute(
                """
                INSERT INTO workspaces (
                    id, label, root_path, kind, domain, group_id, read_only, enabled, syncthing_detected, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?, ?);
                """,
                (ws_id, label, str(norm_p), ws_kind, dom, gid, syncthing, now),
            )
            existing_by_path[pkey] = ws_id
            workspaces_added += 1

        persisted_workspaces.append(
            {
                "id": ws_id,
                "label": label,
                "root_path": str(norm_p),
                "domain": dom,
                "group_id": gid,
            }
        )

    conn.commit()

    # Persist settings cleanly
    settings_patch: dict[str, Any] = {
        "onboarding_completed": True,
        "optional_modules": optional_modules,
        "optional_skills": optional_skills,
        "workspace_groups": ws_groups,
    }
    if not optional_modules.get("fastembed", False):
        settings_patch["enable_embeddings"] = False
    if persisted_workspaces:
        cur_s = load_settings()
        if not str(cur_s.get("default_corpus_root") or "").strip():
            settings_patch["default_corpus_root"] = persisted_workspaces[0]["root_path"]
            settings_patch["default_corpus_workspace_id"] = persisted_workspaces[0]["id"]
    save_settings(settings_patch)

    init_prompt = generate_agent_init_prompt(
        {
            "selected_dirs": selected_dirs,
            "mode": mode,
            "groups": ws_groups["groups"],
            "optional_modules": optional_modules,
            "optional_skills": optional_skills,
            "language": payload.get("language"),
        }
    )

    return {
        "ok": True,
        "workspaces_added": workspaces_added,
        "workspaces_updated": workspaces_updated,
        "workspaces": persisted_workspaces,
        "workspace_groups": ws_groups,
        "optional_modules": optional_modules,
        "optional_skills": optional_skills,
        "onboarding_completed": True,
        "init_prompt": init_prompt,
    }
