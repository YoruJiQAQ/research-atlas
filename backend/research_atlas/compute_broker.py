"""Multi-Session Compute Ops Broker, Atomic Hardware Lease Arbitration & Zero-Token Watchdog.

Coordinates hardware resources across concurrent agent sessions without double-booking
local CPU cores, local GPU VRAM, remote LAN worker cores, or HPC Slurm concurrency slots
and scratch quota.

Design invariants:
- Zero hardcoded personal hostnames, IPs, usernames, or institution names in repository code.
- Local hardware specs are detected dynamically (`socket.gethostname()`, `os.cpu_count()`) and
  optionally overlaid by `%LOCALAPPDATA%\\ResearchAtlas\\compute_profile.json`.
- Respects optional module flag `optional_modules.compute_ops` (disabled by default for new users).
- Strictly READ-ONLY on `~/.gemini/cache/lan-compute/` and user workspaces.
- Zero plaintext passwords or credentials stored anywhere in code or SQLite.
- Atomic conflict detection via SQLite `BEGIN IMMEDIATE` transactions.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config as _cfg
from .config import DEFAULT_DB_PATH
from .schema import ensure_migrations, get_connection, utc_now_iso

LAN_COMPUTE_CACHE_DIR = Path.home() / ".gemini" / "cache" / "lan-compute"
AGY_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity" / "brain"

_LOCAL_SCAN_LOCK = threading.Lock()
_LOCAL_SCAN_TS = 0.0
_LOCAL_SCAN_CACHE: list[dict[str, Any]] = []
_LOCAL_SCAN_TTL_S = 20.0

_INFRA_CMD_RE = re.compile(
    r"(?:research_atlas|uvicorn|telemetry_daemon|\bdask\b|mineru|"
    r"codex-supervisor|atlas-ctl|test-plugin|install\.mjs|declutter_audit|"
    r"unittest|pytest|ipykernel|pylance|jedi|language_server|playwright|"
    r"mcp_server|server\\index\.mjs|node_modules)",
    re.IGNORECASE,
)
_SCI_SCRIPT_RE = re.compile(
    r'(?:"([^"]+\.py)"|\'([^\']+\.py)\'|([^\s"\']+\.py))',
    re.IGNORECASE,
)
_SCI_PATH_HINT_RE = re.compile(
    r"(?:comsol|lammps|vasp|fipy|kmc|neb|sim|solver|train|benchmark|brain[\\/][^\\/]+[\\/]scratch)",
    re.IGNORECASE,
)
_DONE_LINE_RE = re.compile(r"^\s*(?:\[DONE\]|DONE\b|✓|\[OK\])", re.IGNORECASE)
_NOISE_LOG_RE = re.compile(
    r"(?:RuntimeWarning:|UserWarning:|DeprecationWarning:|^\s*h_vecs|^\s*new_factor|^\s*factor\[|^\s*h_new|^\s*h\s*=|scipy[\\/]integrate|^\s*$)",
    re.IGNORECASE,
)
ATLAS_CTL_SCRIPT = (
    Path.home()
    / ".gemini"
    / "config"
    / "plugins"
    / "research-atlas"
    / "skills"
    / "research-atlas"
    / "scripts"
    / "atlas-ctl.mjs"
)

# ---------------------------------------------------------------------------
# Generic Core Mask Table & Dynamic Profile Loader (`compute_profile.json`)
# ---------------------------------------------------------------------------

_DEFAULT_8P_CORE_SPECS: tuple[tuple[str, int, str], ...] = tuple(
    (f"P{i}", 0x3 << (2 * i), f"0x{0x3 << (2 * i):X}") for i in range(8)
)
DESKTOP_P_CORE_HEX: dict[str, str] = {cid: hx for cid, _, hx in _DEFAULT_8P_CORE_SPECS}

VALID_TARGETS: frozenset[str] = frozenset({"desktop_cpu", "desktop_gpu", "remote_cpu", "hpc_cluster"})
VALID_WORKLOAD_TYPES: frozenset[str] = frozenset(
    {
        "batch_short_sweep",
        "multithreaded_short",
        "medium_1_3h",
        "medium_3_6h",
        "long_single_thread",
        "gpu_mlip",
    }
)

_HEX_MASK_RE = re.compile(r"0x([0-9a-fA-F]+)")
_SAFE_DIR_RE = re.compile(r"[^A-Za-z0-9._-]+")

_COMPUTE_PROFILE_LOCK = threading.Lock()
_COMPUTE_PROFILE_CACHE: dict[str, tuple[float | None, dict[str, Any]]] = {}


def is_compute_ops_enabled(settings: dict[str, Any] | None = None) -> bool:
    """Return True if optional module `compute_ops` is enabled in local settings."""
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        return bool(fn("compute_ops", settings))
    s = settings if isinstance(settings, dict) else _cfg.load_settings()
    opt = s.get("optional_modules") if isinstance(s.get("optional_modules"), dict) else {}
    return bool(opt.get("compute_ops", False))


def get_compute_profile_path(profile_path: Path | None = None) -> Path:
    """Resolve local `compute_profile.json` path (honoring dynamic `RESEARCH_ATLAS_HOME`)."""
    if profile_path is not None:
        return Path(profile_path)
    env_override = os.environ.get("RESEARCH_ATLAS_HOME", "").strip()
    if env_override:
        return Path(env_override) / "compute_profile.json"
    cfg_path = getattr(_cfg, "COMPUTE_PROFILE_PATH", None)
    if cfg_path is not None:
        return Path(cfg_path)
    return _cfg.get_atlas_home() / "compute_profile.json"


def _default_compute_profile() -> dict[str, Any]:
    """Generate clean, generic, dynamically detected local machine hardware defaults."""
    hostname = socket.gethostname() or "local-workstation"
    cpu_threads = max(2, int(os.cpu_count() or 8))
    p_count = min(8, max(2, cpu_threads // 2))
    p_specs = [[f"P{i}", 0x3 << (2 * i), f"0x{0x3 << (2 * i):X}"] for i in range(p_count)]
    proc_name = (platform.processor() or "").strip() or f"Local CPU ({cpu_threads} threads)"

    return {
        "schema_version": 1,
        "has_custom_profile": False,
        "scheduler": {
            "default_host": "127.0.0.1",
            "default_port": 8786,
            "dashboard_port": 8787,
        },
        "desktop_cpu": {
            "label": "本机 CPU",
            "node": hostname,
            "ip": "127.0.0.1",
            "cpu_model": proc_name,
            "e_cores_mask_hex": "",
            "e_cores_reserved_note": "保留系统与交互响应核心",
            "l3_warn_threshold": max(2, p_count // 2),
            "p_core_specs": p_specs,
        },
        "desktop_gpu": {
            "enabled": True,
            "label": "本机 GPU",
            "node": hostname,
            "gpu_model": "Local GPU",
            "vram_gb": 0,
            "resource_key": "LOCAL_GPU",
        },
        "remote_cpu": {
            "enabled": False,
            "host_key": "remote_worker",
            "label": "远程工作节点 CPU",
            "short_label": "remote",
            "node": "remote-worker",
            "ip": "127.0.0.1",
            "cpu_model": "Remote Worker CPU",
            "total_cores": 8,
            "recommended_max_cores": 6,
            "thermal_warn_c": 95.0,
        },
        "hpc_cluster": {
            "enabled": False,
            "label": "HPC 集群",
            "short_label": "HPC",
            "account": "user",
            "qos_group": "default",
            "base_dir": "/scratch/user",
            "quota_soft_mb": 10240,
            "quota_hard_mb": 51200,
            "default_quota_mb": 512,
            "partition_order": ["debug", "standard", "parallel", "serial"],
            "partitions": {
                "debug": {
                    "name": "debug",
                    "short_label": "debug",
                    "nodes": "debug nodes",
                    "max_jobs": 2,
                    "max_cores_per_job": 64,
                    "max_hours": 1.0,
                    "priority": "high",
                    "note": "短批扫参或多线程调试分区（1 小时墙钟上限）",
                },
                "standard": {
                    "name": "standard",
                    "short_label": "std",
                    "nodes": "compute nodes",
                    "max_jobs": 2,
                    "max_cores_per_job": 8,
                    "max_hours": 6.0,
                    "priority": "high",
                    "note": "常规中等时长计算分区（最长 6 小时）",
                },
                "parallel": {
                    "name": "parallel",
                    "short_label": "par",
                    "nodes": "parallel nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 4,
                    "max_hours": 3.0,
                    "priority": "normal",
                    "note": "并行常规分区（4 核 × 3 小时）",
                },
                "serial": {
                    "name": "serial",
                    "short_label": "serial",
                    "nodes": "serial nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 1,
                    "max_hours": 3.0,
                    "priority": "low",
                    "note": "单核常规短任务（1 核 × 3 小时）",
                },
            },
        },
        "legacy_pool_aliases": {},
        "project_inference_rules": [],
    }


def _deep_merge_section(base: dict[str, Any], override: Any) -> dict[str, Any]:
    out = dict(base)
    if isinstance(override, dict):
        for k, v in override.items():
            if v is not None:
                out[k] = v
    return out


def _normalize_p_core_specs(raw_specs: Any, fallback: list[list[Any]]) -> tuple[tuple[str, int, str], ...]:
    parsed: list[tuple[str, int, str]] = []
    if isinstance(raw_specs, list):
        for item in raw_specs:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                try:
                    cid = str(item[0]).strip().upper()
                    mask = int(item[1])
                    hx = str(item[2]).strip() or f"0x{mask:X}"
                    if cid and mask > 0:
                        parsed.append((cid, mask, hx))
                except (TypeError, ValueError):
                    continue
    if parsed:
        return tuple(parsed)
    return tuple((str(x[0]), int(x[1]), str(x[2])) for x in fallback)


def load_compute_profile(profile_path: Path | None = None) -> dict[str, Any]:
    """Load local `compute_profile.json` overlaid onto dynamically detected local machine defaults."""
    path = get_compute_profile_path(profile_path)
    cache_key = str(path.resolve(strict=False)).lower()
    try:
        mtime = path.stat().st_mtime if path.exists() and path.is_file() else None
    except OSError:
        mtime = None

    with _COMPUTE_PROFILE_LOCK:
        cached = _COMPUTE_PROFILE_CACHE.get(cache_key)
        if cached is not None and cached[0] == mtime:
            return cached[1]

    base = _default_compute_profile()
    raw: dict[str, Any] = {}
    has_custom = False
    if mtime is not None:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
            if isinstance(loaded, dict):
                raw = loaded
                has_custom = True
        except Exception:
            raw = {}

    raw_dcpu = raw.get("desktop_cpu") if isinstance(raw.get("desktop_cpu"), dict) else {}
    dcpu = _deep_merge_section(base["desktop_cpu"], raw_dcpu)
    if "node" not in raw_dcpu and raw_dcpu.get("node_name"):
        dcpu["node"] = str(raw_dcpu["node_name"])
    raw_p_specs = raw_dcpu.get("p_core_specs")
    if not raw_p_specs and isinstance(raw_dcpu.get("p_core_hex"), dict):
        conv_specs: list[list[Any]] = []
        for k, hx in raw_dcpu["p_core_hex"].items():
            try:
                mask = int(str(hx), 16)
                if mask > 0:
                    conv_specs.append([str(k).strip().upper(), mask, str(hx).strip()])
            except (TypeError, ValueError):
                continue
        if conv_specs:
            raw_p_specs = conv_specs
    p_specs = _normalize_p_core_specs(raw_p_specs if raw_p_specs is not None else dcpu.get("p_core_specs"), base["desktop_cpu"]["p_core_specs"])
    dcpu["p_core_specs"] = p_specs
    dcpu["p_core_masks"] = {cid: mask for cid, mask, _ in p_specs}
    dcpu["p_core_hex"] = {cid: hx for cid, _, hx in p_specs}
    dcpu["p_core_order"] = tuple(cid for cid, _, _ in p_specs)
    dcpu["total_p_cores"] = len(p_specs)
    if "l3_warn_threshold" not in raw_dcpu and raw_dcpu.get("recommended_max_p_cores"):
        dcpu["l3_warn_threshold"] = int(raw_dcpu["recommended_max_p_cores"])
    else:
        dcpu["l3_warn_threshold"] = int(dcpu.get("l3_warn_threshold") or max(2, len(p_specs) // 2))

    raw_dgpu = raw.get("desktop_gpu") if isinstance(raw.get("desktop_gpu"), dict) else {}
    dgpu = _deep_merge_section(base["desktop_gpu"], raw_dgpu)
    if "node" not in raw_dgpu and raw_dgpu.get("node_name"):
        dgpu["node"] = str(raw_dgpu["node_name"])
    dgpu["vram_gb"] = int(dgpu.get("vram_gb") or 0)
    dgpu["resource_key"] = str(dgpu.get("resource_key") or "LOCAL_GPU").strip()

    raw_rem = raw.get("remote_cpu") or raw.get("remote_worker")
    raw_rem_dict = raw_rem if isinstance(raw_rem, dict) else {}
    rem = _deep_merge_section(base["remote_cpu"], raw_rem_dict)
    if raw_rem_dict and "enabled" not in raw_rem_dict:
        rem["enabled"] = True
    if "node" not in raw_rem_dict and raw_rem_dict.get("node_name"):
        rem["node"] = str(raw_rem_dict["node_name"])
    rem["total_cores"] = max(1, int(rem.get("total_cores") or 8))
    rem["recommended_max_cores"] = max(1, int(rem.get("recommended_max_cores") or min(rem["total_cores"], 6)))
    rem["thermal_warn_c"] = float(rem.get("thermal_warn_c") or 95.0)
    rem["host_key"] = str(rem.get("host_key") or "remote_worker").strip().lower()
    rem["short_label"] = str(rem.get("short_label") or rem.get("node") or "remote").strip()

    raw_hpc = raw.get("hpc_cluster") or raw.get("hpc")
    raw_hpc_dict = raw_hpc if isinstance(raw_hpc, dict) else {}
    hpc = _deep_merge_section(base["hpc_cluster"], raw_hpc_dict)
    if raw_hpc_dict and "enabled" not in raw_hpc_dict:
        hpc["enabled"] = True
    if "label" not in raw_hpc_dict and raw_hpc_dict.get("name"):
        hpc["label"] = str(raw_hpc_dict["name"])
    if "base_dir" not in raw_hpc_dict and raw_hpc_dict.get("personal_base_dir"):
        hpc["base_dir"] = str(raw_hpc_dict["personal_base_dir"])
    if "quota_soft_mb" not in raw_hpc_dict and raw_hpc_dict.get("quota_mb"):
        hpc["quota_soft_mb"] = raw_hpc_dict["quota_mb"]
    hpc["quota_soft_mb"] = max(256, int(hpc.get("quota_soft_mb") or 10240))
    hpc["quota_hard_mb"] = max(hpc["quota_soft_mb"], int(hpc.get("quota_hard_mb") or 51200))
    hpc["default_quota_mb"] = max(0, int(hpc.get("default_quota_mb") or 512))
    raw_parts = hpc.get("partitions") if isinstance(hpc.get("partitions"), dict) and hpc.get("partitions") else base["hpc_cluster"]["partitions"]
    norm_parts: dict[str, dict[str, Any]] = {}
    for pname, pspec in raw_parts.items():
        if not isinstance(pspec, dict):
            continue
        pkey = str(pname).strip()
        if not pkey:
            continue
        norm_parts[pkey] = {
            **pspec,
            "name": str(pspec.get("name") or pkey),
            "short_label": str(pspec.get("short_label") or pkey),
            "nodes": str(pspec.get("nodes") or f"{pkey} nodes"),
            "max_jobs": max(1, int(pspec.get("max_jobs") or 1)),
            "max_cores_per_job": max(1, int(pspec.get("max_cores_per_job") or pspec.get("max_cores") or 1)),
            "max_hours": float(pspec.get("max_hours") or 1.0),
            "priority": str(pspec.get("priority") or "normal"),
            "note": str(pspec.get("note") or ""),
        }
    hpc["partitions"] = norm_parts or dict(base["hpc_cluster"]["partitions"])
    raw_order = hpc.get("partition_order") if isinstance(hpc.get("partition_order"), list) else list(hpc["partitions"].keys())
    hpc["partition_order"] = tuple(p for p in raw_order if p in hpc["partitions"]) or tuple(hpc["partitions"].keys())
    hpc["short_label"] = str(hpc.get("short_label") or hpc.get("label") or "HPC").strip()

    raw_sched = raw.get("scheduler") if isinstance(raw.get("scheduler"), dict) else {}
    sched = _deep_merge_section(base["scheduler"], raw_sched)
    if "default_host" not in raw_sched and raw_sched.get("host"):
        sched["default_host"] = str(raw_sched["host"])
    if "default_port" not in raw_sched and raw_sched.get("port"):
        sched["default_port"] = int(raw_sched["port"])
    aliases_raw = raw.get("legacy_pool_aliases")
    aliases = {str(k).strip().lower(): str(v).strip().lower() for k, v in aliases_raw.items()} if isinstance(aliases_raw, dict) else {}
    proj_rules = raw.get("project_inference_rules") if isinstance(raw.get("project_inference_rules"), list) else []

    profile = {
        "schema_version": int(raw.get("schema_version") or 1),
        "has_custom_profile": has_custom,
        "scheduler": sched,
        "desktop_cpu": dcpu,
        "desktop_gpu": dgpu,
        "remote_cpu": rem,
        "hpc_cluster": hpc,
        "legacy_pool_aliases": aliases,
        "project_inference_rules": proj_rules,
    }
    with _COMPUTE_PROFILE_LOCK:
        _COMPUTE_PROFILE_CACHE[cache_key] = (mtime, profile)
    return profile


def _normalize_pool_id(raw: str | None, profile: dict[str, Any]) -> str:
    s = str(raw or "").strip().lower()
    aliases = profile.get("legacy_pool_aliases") or {}
    return str(aliases.get(s, s))


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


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
        return (f"antigravity:{nid}", f"conversation://{nid}") if nid else (None, None)
    if s.startswith("codex://threads/"):
        nid = s[len("codex://threads/") :].strip()
        return (f"codex:{nid}", f"codex://threads/{nid}") if nid else (None, None)
    if s.startswith("antigravity:") or s.startswith("antigravity_cli:"):
        nid = s.split(":", 1)[1].strip()
        return (s, f"conversation://{nid}") if nid else (None, None)
    if s.startswith("codex:"):
        nid = s.split(":", 1)[1].strip()
        return (s, f"codex://threads/{nid}") if nid else (None, None)
    return f"antigravity:{s}", f"conversation://{s}"


def _parse_iso_dt(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        s = str(iso_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _future_iso(hours: float) -> str:
    dt = datetime.now(timezone.utc) + timedelta(hours=max(0.05, float(hours)))
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_connection_read_only(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("PRAGMA query_only;").fetchone()
        return bool(row and int(row[0]) == 1)
    except Exception:
        return False


def _is_local_pid_alive(pid: int | None) -> bool:
    """Fast (< 0.1 ms) native OS liveness check for local PIDs (zero subprocesses)."""
    if pid is None:
        return True
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_i)
        if not handle:
            err = int(kernel32.GetLastError())
            return err == 5
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return int(exit_code.value) == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid_i, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _get_local_process_affinity_mask(pid: int | None) -> int | None:
    """Read live Windows CPU affinity mask for a local PID (< 0.1 ms)."""
    if not pid or sys.platform != "win32":
        return None
    try:
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            proc_mask = ctypes.c_size_t()
            sys_mask = ctypes.c_size_t()
            if kernel32.GetProcessAffinityMask(
                handle, ctypes.byref(proc_mask), ctypes.byref(sys_mask)
            ):
                return int(proc_mask.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None
    return None


def _parse_wmi_datetime(raw: Any) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    m_ms = re.match(r"^/Date\((\d+)\)/$", s)
    if m_ms:
        try:
            return datetime.fromtimestamp(int(m_ms.group(1)) / 1000.0, tz=timezone.utc)
        except Exception:
            return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _extract_script_path(cmdline: str) -> str:
    if not cmdline:
        return ""
    for m in _SCI_SCRIPT_RE.finditer(cmdline):
        cand = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if cand and not cand.lower().endswith("spawn_main.py"):
            return cand
    return ""


def _match_agy_session_for_script(script_path: str) -> dict[str, Any]:
    """Match an unregistered local compute script to its active Antigravity session & live task log."""
    res: dict[str, Any] = {
        "session_id": None,
        "session_uri": None,
        "task_log_path": None,
        "done_count": 0,
        "total_hint": None,
        "latest_line": "",
    }
    if not script_path:
        return res
    script_name = Path(script_path).name
    script_norm = script_path.replace("/", "\\").lower()

    m_brain = re.search(
        r"[\\/]brain[\\/]([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})[\\/]",
        script_norm,
    )
    candidate_conv_ids: list[str] = []
    if m_brain:
        candidate_conv_ids.append(m_brain.group(1))

    now_ts = time.time()
    recent_convs: list[tuple[float, Path]] = []
    try:
        if AGY_BRAIN_ROOT.exists():
            for d in AGY_BRAIN_ROOT.iterdir():
                if not d.is_dir():
                    continue
                tlog_dir = d / ".system_generated" / "tasks"
                tr_file = d / ".system_generated" / "logs" / "transcript.jsonl"
                mt = 0.0
                if tr_file.exists():
                    mt = max(mt, tr_file.stat().st_mtime)
                if tlog_dir.exists():
                    try:
                        mt = max(mt, tlog_dir.stat().st_mtime)
                    except OSError:
                        pass
                if mt > 0 and (now_ts - mt) <= 1800:
                    recent_convs.append((mt, d))
    except OSError:
        pass

    recent_convs.sort(key=lambda x: x[0], reverse=True)
    matched_dir: Path | None = None
    matched_task_id: str | None = None

    for cid in candidate_conv_ids:
        d = AGY_BRAIN_ROOT / cid
        if d.is_dir():
            matched_dir = d
            break

    if matched_dir is None:
        for _, d in recent_convs[:12]:
            tr_file = d / ".system_generated" / "logs" / "transcript.jsonl"
            if not tr_file.exists():
                continue
            try:
                size = tr_file.stat().st_size
                with tr_file.open("rb") as fh:
                    if size > 32768:
                        fh.seek(size - 32768)
                    tail = fh.read().decode("utf-8", errors="replace")
                if script_name.lower() in tail.lower():
                    matched_dir = d
                    m_tid = re.findall(r"task-(\d+)", tail)
                    if m_tid:
                        matched_task_id = f"task-{m_tid[-1]}"
                    break
            except OSError:
                continue

    if matched_dir is None:
        return res

    cid = matched_dir.name
    res["session_id"] = f"antigravity:{cid}"
    res["session_uri"] = f"conversation://{cid}"

    tasks_dir = matched_dir / ".system_generated" / "tasks"
    log_path: Path | None = None
    if matched_task_id and (tasks_dir / f"{matched_task_id}.log").exists():
        log_path = tasks_dir / f"{matched_task_id}.log"
    elif tasks_dir.exists():
        logs = sorted(
            [p for p in tasks_dir.glob("task-*.log") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if logs and (now_ts - logs[0].stat().st_mtime) <= 900:
            log_path = logs[0]

    if log_path is not None:
        res["task_log_path"] = str(log_path)
        try:
            raw_text = log_path.read_text(encoding="utf-8", errors="replace")
            lines = raw_text.splitlines()
            done_cnt = sum(1 for ln in lines if _DONE_LINE_RE.search(ln))
            res["done_count"] = done_cnt
            for ln in reversed(lines[-40:]):
                s = ln.strip()
                if not s or _NOISE_LOG_RE.search(s):
                    continue
                res["latest_line"] = s[:180]
                m_frac = re.search(r"(\d+)\s*/\s*(\d+)", s)
                if m_frac and int(m_frac.group(2)) >= int(m_frac.group(1)) > 0:
                    res["total_hint"] = int(m_frac.group(2))
                break
        except OSError:
            pass
    return res


_SCI_EXE_PREFIXES: tuple[str, ...] = ("python", "comsol", "lmp", "matlab", "julia")


def _enumerate_win32_sci_processes() -> list[dict[str, Any]]:
    """Zero-subprocess native Win32 process enumerator (<3 ms, 0 PowerShell/WMI spawns)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    _WIN_EPOCH_DELTA_S = 11644473600.0
    is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_size_t),
            ("Reserved3", ctypes.c_void_p),
        ]

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.ReadProcessMemory.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    ntdll.NtQueryInformationProcess.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long

    def _ft_to_100ns(ft: wintypes.FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []

    raw_candidates: list[tuple[int, int, str]] = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                exe = str(pe.szExeFile or "")
                exe_low = exe.lower()
                if exe_low.startswith(_SCI_EXE_PREFIXES):
                    raw_candidates.append((int(pe.th32ProcessID), int(pe.th32ParentProcessID), exe))
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(snap)

    rows: list[dict[str, Any]] = []
    for pid, ppid, exe_name in raw_candidates:
        if pid <= 0:
            continue
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
        can_read_vm = bool(handle)
        if not handle:
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            continue

        cmdline = ""
        ws_bytes = 0
        user_100ns = 0
        kernel_100ns = 0
        created_iso = ""
        try:
            ct = wintypes.FILETIME()
            et = wintypes.FILETIME()
            kt = wintypes.FILETIME()
            ut = wintypes.FILETIME()
            if kernel32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                user_100ns = _ft_to_100ns(ut)
                kernel_100ns = _ft_to_100ns(kt)
                ct_val = _ft_to_100ns(ct)
                if ct_val > 0:
                    unix_s = (ct_val / 1e7) - _WIN_EPOCH_DELTA_S
                    if unix_s > 0:
                        created_iso = datetime.fromtimestamp(unix_s, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                ws_bytes = int(pmc.WorkingSetSize)

            if can_read_vm and is_64bit:
                pbi = PROCESS_BASIC_INFORMATION()
                ret_len = wintypes.ULONG(0)
                status = ntdll.NtQueryInformationProcess(
                    handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len)
                )
                if status == 0 and pbi.PebBaseAddress:
                    peb_addr = int(pbi.PebBaseAddress)
                    proc_params_ptr = ctypes.c_void_p()
                    nread = ctypes.c_size_t(0)
                    if kernel32.ReadProcessMemory(
                        handle,
                        ctypes.c_void_p(peb_addr + 0x20),
                        ctypes.byref(proc_params_ptr),
                        ctypes.sizeof(proc_params_ptr),
                        ctypes.byref(nread),
                    ) and proc_params_ptr.value:
                        us = UNICODE_STRING()
                        if kernel32.ReadProcessMemory(
                            handle,
                            ctypes.c_void_p(int(proc_params_ptr.value) + 0x70),
                            ctypes.byref(us),
                            ctypes.sizeof(us),
                            ctypes.byref(nread),
                        ) and us.Length > 0 and us.Buffer:
                            byte_len = min(int(us.Length), 32768)
                            buf = ctypes.create_string_buffer(byte_len)
                            if kernel32.ReadProcessMemory(
                                handle,
                                ctypes.c_void_p(int(us.Buffer)),
                                buf,
                                byte_len,
                                ctypes.byref(nread),
                            ) and nread.value > 0:
                                cmdline = buf.raw[: int(nread.value)].decode("utf-16-le", errors="replace").rstrip("\x00")
        except Exception:
            pass
        finally:
            kernel32.CloseHandle(handle)

        rows.append(
            {
                "ProcessId": pid,
                "ParentProcessId": ppid,
                "Name": exe_name,
                "CommandLine": cmdline,
                "WorkingSetSize": ws_bytes,
                "UserModeTime": user_100ns,
                "KernelModeTime": kernel_100ns,
                "CreatedIso": created_iso,
            }
        )
    return rows


def _scan_unregistered_local_compute(force: bool = False) -> list[dict[str, Any]]:
    """Cached (20s TTL) native Win32 scan for running compute scripts not tracked by lan-compute."""
    global _LOCAL_SCAN_TS, _LOCAL_SCAN_CACHE
    if sys.platform != "win32":
        return []
    now_mono = time.monotonic()
    with _LOCAL_SCAN_LOCK:
        if not force and (now_mono - _LOCAL_SCAN_TS) < _LOCAL_SCAN_TTL_S:
            return list(_LOCAL_SCAN_CACHE)

    try:
        rows = _enumerate_win32_sci_processes()
    except Exception:
        with _LOCAL_SCAN_LOCK:
            return list(_LOCAL_SCAN_CACHE)

    by_pid: dict[int, dict[str, Any]] = {}
    children_by_ppid: dict[int, list[int]] = {}
    for r in rows:
        try:
            pid = int(r.get("ProcessId") or 0)
            ppid = int(r.get("ParentProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        by_pid[pid] = r
        children_by_ppid.setdefault(ppid, []).append(pid)

    now_dt = datetime.now(timezone.utc)
    candidate_roots: list[tuple[int, str, dict[str, Any]]] = []
    for pid, r in by_pid.items():
        cmd = str(r.get("CommandLine") or "")
        if not cmd or _INFRA_CMD_RE.search(cmd):
            continue
        if "--multiprocessing-fork" in cmd or "multiprocessing.spawn" in cmd or "multiprocessing.resource_tracker" in cmd:
            continue
        script_path = _extract_script_path(cmd)
        if not script_path:
            continue
        direct_children = children_by_ppid.get(pid, [])
        stub_skip = False
        for cpid in direct_children:
            ccmd = str(by_pid.get(cpid, {}).get("CommandLine") or "")
            if _extract_script_path(ccmd).lower() == script_path.lower():
                stub_skip = True
                break
        if stub_skip:
            continue
        if not _SCI_PATH_HINT_RE.search(script_path) and not _SCI_PATH_HINT_RE.search(cmd):
            cpu_s_self = (int(r.get("UserModeTime") or 0) + int(r.get("KernelModeTime") or 0)) / 1e7
            if cpu_s_self < 15.0 and not direct_children:
                continue
        candidate_roots.append((pid, script_path, r))

    detected: list[dict[str, Any]] = []
    for root_pid, script_path, r in candidate_roots:
        queue = list(children_by_ppid.get(root_pid, []))
        descendants: list[int] = []
        seen = {root_pid}
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            descendants.append(cur)
            queue.extend(children_by_ppid.get(cur, []))

        worker_pids = [
            dpid
            for dpid in descendants
            if "resource_tracker" not in str(by_pid.get(dpid, {}).get("CommandLine") or "")
        ]
        all_pids = [root_pid] + descendants
        total_cpu_s = sum(
            (int(by_pid[p].get("UserModeTime") or 0) + int(by_pid[p].get("KernelModeTime") or 0)) / 1e7
            for p in all_pids
            if p in by_pid
        )
        total_ram_mb = sum(
            int(by_pid[p].get("WorkingSetSize") or 0) for p in all_pids if p in by_pid
        ) / (1024.0 * 1024.0)
        created_dt = _parse_wmi_datetime(r.get("CreatedIso"))
        wall_s = (now_dt - created_dt).total_seconds() if created_dt else 0.0
        worker_count = max(1, len(worker_pids)) if worker_pids else 1

        if worker_count < 2 and wall_s < 10.0 and total_cpu_s < 5.0:
            continue

        sample_pid = worker_pids[0] if worker_pids else root_pid
        aff_mask = _get_local_process_affinity_mask(sample_pid)
        aff_hex = f"0x{aff_mask:X}" if aff_mask is not None else ""
        sess_info = _match_agy_session_for_script(script_path)
        sp = Path(script_path)
        parent_name = sp.parent.name if sp.parent else ""
        title = f"{sp.name}（{parent_name}）" if parent_name else sp.name
        digest = hashlib.sha1(f"{script_path.lower()}|{root_pid}".encode("utf-8", errors="replace")).hexdigest()[:10]
        job_id = f"auto_local_{digest}"

        msg_parts = [f"自动发现本地运行（未登记租约）· {worker_count} 进程"]
        msg_parts.append(f"CPU {total_cpu_s / 60.0:.1f} min · 内存 {total_ram_mb:.0f} MB")
        if sess_info["done_count"] > 0:
            if sess_info["total_hint"]:
                msg_parts.append(f"已完成 {sess_info['done_count']}/{sess_info['total_hint']}")
            else:
                msg_parts.append(f"已完成 {sess_info['done_count']} 项")
        if sess_info["latest_line"]:
            msg_parts.append(sess_info["latest_line"])

        pct_val: float | None = None
        if sess_info["done_count"] > 0 and sess_info["total_hint"]:
            pct_val = round(min(99.5, (sess_info["done_count"] / float(sess_info["total_hint"])) * 100.0), 1)

        detected.append(
            {
                "job_id": job_id,
                "root_pid": root_pid,
                "all_pids": all_pids,
                "title": title,
                "script_path": str(sp),
                "workdir": str(sp.parent),
                "worker_count": worker_count,
                "cpu_min": round(total_cpu_s / 60.0, 1),
                "ram_mb": round(total_ram_mb, 1),
                "wall_s": round(wall_s, 1),
                "affinity_mask": aff_mask,
                "affinity_mask_hex": aff_hex,
                "started_at": created_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if created_dt else utc_now_iso(),
                "session_id": sess_info["session_id"],
                "session_uri": sess_info["session_uri"],
                "task_log_path": sess_info["task_log_path"],
                "pct": pct_val,
                "message": " · ".join(msg_parts),
            }
        )

    with _LOCAL_SCAN_LOCK:
        _LOCAL_SCAN_TS = time.monotonic()
        _LOCAL_SCAN_CACHE = list(detected)
    return detected


def _sync_auto_detected_in_tx(
    conn: sqlite3.Connection,
    detected: list[dict[str, Any]],
    now_iso: str,
) -> None:
    """Upsert running unregistered local processes into `compute_jobs` and retire finished ones."""
    agent_pids: set[int] = set()
    for r in conn.execute(
        "SELECT pid FROM compute_jobs WHERE origin = 'agent' AND status = 'running' AND pid IS NOT NULL;"
    ).fetchall():
        try:
            agent_pids.add(int(r["pid"]))
        except (TypeError, ValueError):
            pass

    active_auto_ids: set[str] = set()
    for item in detected:
        if any(p in agent_pids for p in item.get("all_pids") or []):
            continue
        jid = item["job_id"]
        active_auto_ids.add(jid)

        proj_id: str | None = None
        if item.get("session_id"):
            crow = conn.execute(
                "SELECT project_id FROM conversations WHERE id = ?;",
                (item["session_id"],),
            ).fetchone()
            if crow and crow["project_id"]:
                proj_id = str(crow["project_id"])
        if not proj_id and item.get("script_path"):
            frow = conn.execute(
                "SELECT project_id FROM files WHERE lower(abs_path) = lower(?) LIMIT 1;",
                (item["script_path"],),
            ).fetchone()
            if frow and frow["project_id"]:
                proj_id = str(frow["project_id"])

        existing = conn.execute(
            "SELECT job_id FROM compute_jobs WHERE job_id = ?;",
            (jid,),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE compute_jobs
                SET title = ?, project_id = COALESCE(?, project_id),
                    session_id = COALESCE(?, session_id),
                    session_uri = COALESCE(?, session_uri),
                    status = 'running', cores_allocated = ?, affinity_mask_hex = ?,
                    pid = ?, pct = ?, message = ?, heartbeat_at = ?, updated_at = ?, finished_at = NULL
                WHERE job_id = ?;
                """,
                (
                    item["title"],
                    proj_id,
                    item["session_id"],
                    item["session_uri"],
                    int(item["worker_count"]),
                    item["affinity_mask_hex"],
                    int(item["root_pid"]),
                    item["pct"],
                    item["message"],
                    now_iso,
                    now_iso,
                    jid,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO compute_jobs (
                    job_id, title, project_id, session_id, session_uri, subagent_id,
                    target, origin, managed_externally, status, cores_allocated,
                    p_cores_json, affinity_mask_hex, hpc_partition, hpc_quota_mb,
                    isolated_workdir, workdir, progress_file, pid, budget_hours,
                    max_eta_multiplier, pct, eta_hours, message, note,
                    started_at, heartbeat_at, expires_at, finished_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, 'desktop_cpu', 'auto_detected', 1, 'running', ?, '[]', ?, '', 0, '', ?, '', ?, NULL, 2.0, ?, NULL, ?, '未调用 compute-claim，由系统进程扫描自动发现', ?, ?, NULL, NULL, ?);
                """,
                (
                    jid,
                    item["title"],
                    proj_id,
                    item["session_id"],
                    item["session_uri"],
                    int(item["worker_count"]),
                    item["affinity_mask_hex"],
                    item["workdir"],
                    int(item["root_pid"]),
                    item["pct"],
                    item["message"],
                    item["started_at"],
                    now_iso,
                    now_iso,
                ),
            )

    for r in conn.execute(
        "SELECT job_id, pid FROM compute_jobs WHERE origin = 'auto_detected' AND status = 'running';"
    ).fetchall():
        jid = str(r["job_id"])
        if jid in active_auto_ids:
            continue
        pid_v = int(r["pid"]) if r["pid"] is not None else None
        if pid_v is not None and _is_local_pid_alive(pid_v):
            continue
        conn.execute(
            """
            UPDATE compute_jobs
            SET status = 'completed', finished_at = ?, updated_at = ?,
                message = CASE WHEN message LIKE '%已结束%' THEN message ELSE message || ' · 进程已结束' END
            WHERE job_id = ?;
            """,
            (now_iso, now_iso, jid),
        )


def parse_worker_p_cores(
    worker_str: str | None,
    *,
    profile: dict[str, Any] | None = None,
) -> list[str]:
    """Parse Windows affinity hex mask from a worker string (e.g. `worker-8P (0xc00)` -> `['P5']`)."""
    raw = str(worker_str or "")
    m = _HEX_MASK_RE.search(raw)
    if not m:
        return []
    try:
        mask = int(m.group(1), 16)
    except ValueError:
        return []
    specs = (
        profile["desktop_cpu"]["p_core_specs"]
        if profile is not None
        else _DEFAULT_8P_CORE_SPECS
    )
    return [cid for cid, pmask, _ in specs if (mask & pmask) != 0]


def combine_p_core_mask_hex(
    p_cores: list[str],
    *,
    profile: dict[str, Any] | None = None,
) -> str:
    masks = (
        profile["desktop_cpu"]["p_core_masks"]
        if profile is not None
        else {cid: mask for cid, mask, _ in _DEFAULT_8P_CORE_SPECS}
    )
    mask = 0
    for cid in p_cores:
        mask |= masks.get(cid, 0)
    return f"0x{mask:X}" if mask > 0 else ""


def normalize_p_cores_input(
    raw: list[str] | str | None,
    *,
    profile: dict[str, Any] | None = None,
) -> tuple[list[str], str | None]:
    if raw is None:
        return [], None
    prof = profile or load_compute_profile()
    dcpu = prof["desktop_cpu"]
    masks = dcpu["p_core_masks"]
    order = dcpu["p_core_order"]
    if isinstance(raw, str):
        tokens = [t.strip().upper() for t in re.split(r"[,\s;]+", raw) if t.strip()]
    elif isinstance(raw, (list, tuple)):
        tokens = [str(t).strip().upper() for t in raw if str(t).strip()]
    else:
        return [], "p_cores 必须为字符串或核心列表（如 P0,P2）。"
    invalid = [t for t in tokens if t not in masks]
    if invalid:
        return [], f"无效的本机核心标识: {', '.join(invalid)}（合法值: {', '.join(order)}）。"
    ordered = [cid for cid in order if cid in set(tokens)]
    return ordered, None


def _sanitize_job_id(raw: str | None, title: str) -> str:
    if raw and str(raw).strip():
        cleaned = _SAFE_DIR_RE.sub("_", str(raw).strip()).strip("._-")
        if cleaned:
            return cleaned[:96]
    slug = _SAFE_DIR_RE.sub("_", title.strip().lower()).strip("._-")[:28] or "job"
    digest = hashlib.sha1(f"{title}|{time.time_ns()}".encode("utf-8", errors="replace")).hexdigest()[:8]
    return f"cj_{slug}_{digest}"


def _build_hpc_isolated_workdir(job_id: str, profile: dict[str, Any]) -> str:
    safe_id = _SAFE_DIR_RE.sub("_", str(job_id).strip()).strip("._-") or "job"
    base_dir = str(profile["hpc_cluster"].get("base_dir") or "/scratch/user").rstrip("/")
    return f"{base_dir}/{safe_id}/"


def _build_watch_command(
    job_id: str,
    *,
    budget_hours: float | None = None,
    max_eta_multiplier: float | None = None,
    progress_file: str = "",
) -> str:
    parts = [f'node.exe --no-warnings "{ATLAS_CTL_SCRIPT}" compute-watch {job_id}']
    if budget_hours is not None and budget_hours > 0:
        parts.append(f"--budget-hours {budget_hours:g}")
    if max_eta_multiplier is not None and abs(float(max_eta_multiplier) - 2.0) > 1e-6:
        parts.append(f"--max-eta-multiplier {max_eta_multiplier:g}")
    if progress_file:
        parts.append(f'--progress-file "{progress_file}"')
    return " ".join(parts)


def _infer_project_id_from_text(text: str, profile: dict[str, Any] | None = None) -> str | None:
    prof = profile or load_compute_profile()
    low = str(text or "").replace("\\", "/").lower()
    for rule in prof.get("project_inference_rules") or []:
        if not isinstance(rule, dict):
            continue
        pid = str(rule.get("project_id") or "").strip()
        if not pid:
            continue
        req_all = [str(k).lower() for k in (rule.get("all") or []) if str(k).strip()]
        req_any = [str(k).lower() for k in (rule.get("any") or []) if str(k).strip()]
        if req_all and not all(k in low for k in req_all):
            continue
        if req_any and not any(k in low for k in req_any):
            continue
        if req_all or req_any:
            return pid
    return None


def _load_lan_compute_snapshot(lan_compute_dir: Path | None = None) -> dict[str, Any]:
    """Strictly read-only read of `~/.gemini/cache/lan-compute/{state.json,telemetry.json,handoffs/*.json}`."""
    base = Path(lan_compute_dir) if lan_compute_dir is not None else LAN_COMPUTE_CACHE_DIR
    state = _read_json_safe(base / "state.json") or {}
    telemetry = _read_json_safe(base / "telemetry.json") or {}
    if not isinstance(state, dict):
        state = {}
    if not isinstance(telemetry, dict):
        telemetry = {}

    handoff_by_job: dict[str, dict[str, Any]] = {}
    hdir = base / "handoffs"
    if hdir.exists() and hdir.is_dir():
        try:
            for fp in hdir.glob("*.json"):
                if fp.name.lower() == "latest.json":
                    continue
                obj = _read_json_safe(fp)
                if isinstance(obj, dict) and obj.get("jobId"):
                    handoff_by_job[str(obj["jobId"])] = obj
        except OSError:
            pass

    return {
        "state": state,
        "telemetry": telemetry,
        "handoff_by_job": handoff_by_job,
        "base_dir": base,
    }


def _extract_lan_compute_desired_state(
    snapshot: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any] | None:
    """Parse live `lan-compute` state + telemetry into a normalized external job & lease plan."""
    state = snapshot.get("state") or {}
    telemetry = snapshot.get("telemetry") or {}
    handoff_by_job = snapshot.get("handoff_by_job") or {}

    job_id = str(state.get("jobId") or "").strip()
    if not job_id:
        return None

    dcpu = profile["desktop_cpu"]
    rem = profile["remote_cpu"]
    remote_host_key = rem["host_key"]
    remote_short = rem["short_label"]

    live_tasks = telemetry.get("liveTasks") if isinstance(telemetry.get("liveTasks"), list) else []
    raw_status = str(state.get("status") or "").strip().lower()
    is_active = raw_status in ("running", "active", "in_progress") or len(live_tasks) > 0

    desktop_core_tasks: dict[str, list[str]] = {}
    remote_task_labels: list[str] = []
    max_eta_h: float | None = None
    for t in live_tasks:
        if not isinstance(t, dict):
            continue
        host = str(t.get("host") or "").strip().lower()
        label = str(t.get("label") or t.get("key") or "").strip()
        eta_val = t.get("etaHours")
        if isinstance(eta_val, (int, float)):
            ef = float(eta_val)
            if max_eta_h is None or ef > max_eta_h:
                max_eta_h = ef
        if host in ("desktop", "local", dcpu["node"].lower()):
            cores = parse_worker_p_cores(t.get("worker"), profile=profile)
            for cid in cores:
                desktop_core_tasks.setdefault(cid, [])
                if label and label not in desktop_core_tasks[cid]:
                    desktop_core_tasks[cid].append(label)
        elif host in (remote_host_key, "remote", "remote_worker", rem["node"].lower()):
            if label:
                remote_task_labels.append(label)

    remote_worker_exec = 0
    for w in state.get("workers") if isinstance(state.get("workers"), list) else []:
        if isinstance(w, dict) and str(w.get("host") or "").strip().lower() in (remote_host_key, "remote", "remote_worker", rem["node"].lower()):
            remote_worker_exec = max(remote_worker_exec, int(w.get("executing") or 0))
    remote_cores = max(len(remote_task_labels), remote_worker_exec) if is_active else 0

    steps = state.get("steps") if isinstance(state.get("steps"), list) else []
    total_sum = sum(float(s.get("totalCount") or 0) for s in steps if isinstance(s, dict))
    done_sum = sum(
        float(s.get("totalCount") or 0) * (float(s.get("pct") or 0) / 100.0)
        for s in steps
        if isinstance(s, dict)
    )
    overall_pct = round((done_sum / total_sum) * 100.0, 1) if total_sum > 0 else None

    handoff = handoff_by_job.get(job_id) or {}
    sess_id, sess_uri = _norm_session_ref(handoff.get("opsConversationId"))
    project_id = _infer_project_id_from_text(
        f"{job_id} {state.get('title') or ''} {handoff.get('handoffDir') or ''}",
        profile=profile,
    )

    p_cores_sorted = [cid for cid in dcpu["p_core_order"] if cid in desktop_core_tasks]
    aff_hex = combine_p_core_mask_hex(p_cores_sorted, profile=profile)

    if p_cores_sorted and remote_cores > 0:
        target = "desktop_cpu+remote_cpu"
    elif p_cores_sorted:
        target = "desktop_cpu"
    elif remote_cores > 0:
        target = "remote_cpu"
    else:
        target = "lan_compute"

    cache_label = str((state.get("diskCache") or {}).get("label") or "").strip()
    job_status = "running" if is_active else (
        "completed" if raw_status in ("completed", "done", "succeeded") else (
            "failed" if raw_status in ("failed", "error") else "cancelled"
        )
    )

    desired_leases: list[dict[str, Any]] = []
    if is_active:
        for cid in p_cores_sorted:
            desired_leases.append(
                {
                    "pool": "desktop_cpu",
                    "resource_key": cid,
                    "units": 1,
                    "affinity_mask_hex": dcpu["p_core_hex"][cid],
                    "hpc_partition": "",
                    "hpc_quota_mb": 0,
                    "task_label": ", ".join(desktop_core_tasks[cid]),
                }
            )
        if remote_cores > 0:
            desired_leases.append(
                {
                    "pool": "remote_cpu",
                    "resource_key": f"cores:{job_id}",
                    "units": min(rem["total_cores"], remote_cores),
                    "affinity_mask_hex": "",
                    "hpc_partition": "",
                    "hpc_quota_mb": 0,
                    "task_label": ", ".join(remote_task_labels[:4]) or f"{remote_short} {remote_cores}核",
                }
            )

    return {
        "job_id": job_id,
        "title": str(state.get("title") or handoff.get("title") or job_id),
        "project_id": project_id,
        "session_id": sess_id,
        "session_uri": sess_uri,
        "target": target,
        "status": job_status,
        "cores_allocated": len(p_cores_sorted) + remote_cores,
        "p_cores": p_cores_sorted,
        "affinity_mask_hex": aff_hex,
        "workdir": str(handoff.get("handoffDir") or ""),
        "pct": overall_pct,
        "eta_hours": round(max_eta_h, 2) if max_eta_h is not None else None,
        "budget_hours": 48.0,
        "message": cache_label or f"lan-compute ({job_status})",
        "started_at": str(state.get("startedAt") or utc_now_iso()),
        "updated_at": str(state.get("updatedAt") or telemetry.get("updatedAt") or utc_now_iso()),
        "leases": desired_leases,
    }


# ---------------------------------------------------------------------------
# Core Synchronization (Stale Lease Reaping + Live lan-compute Ingestion)
# ---------------------------------------------------------------------------


def _reap_stale_agent_leases_in_tx(conn: sqlite3.Connection, now_dt: datetime, now_iso: str) -> int:
    """Expire agent leases whose TTL elapsed or whose registered local PID is dead."""
    rows = conn.execute(
        """
        SELECT l.id, l.job_id, l.pool, l.pid, l.expires_at, j.target, j.pid AS job_pid
        FROM compute_leases l
        JOIN compute_jobs j ON j.job_id = l.job_id
        WHERE l.status = 'active' AND l.managed_externally = 0;
        """
    ).fetchall()

    expired_lease_ids: list[int] = []
    affected_job_ids: set[str] = set()
    for r in rows:
        reason_expired = False
        exp_dt = _parse_iso_dt(r["expires_at"])
        if exp_dt is not None and exp_dt <= now_dt:
            reason_expired = True
        if not reason_expired and str(r["pool"] or "") in ("desktop_cpu", "desktop_gpu"):
            eff_pid = r["pid"] if r["pid"] is not None else r["job_pid"]
            if eff_pid is not None and not _is_local_pid_alive(int(eff_pid)):
                reason_expired = True
        if reason_expired:
            expired_lease_ids.append(int(r["id"]))
            affected_job_ids.add(str(r["job_id"]))

    for lid in expired_lease_ids:
        conn.execute(
            "UPDATE compute_leases SET status = 'expired', released_at = ? WHERE id = ?;",
            (now_iso, lid),
        )

    jrows = conn.execute(
        """
        SELECT job_id, target, pid, expires_at
        FROM compute_jobs
        WHERE status = 'running' AND managed_externally = 0;
        """
    ).fetchall()
    for jr in jrows:
        jid = str(jr["job_id"])
        exp_dt = _parse_iso_dt(jr["expires_at"])
        dead_pid = (
            str(jr["target"] or "") in ("desktop_cpu", "desktop_gpu")
            and jr["pid"] is not None
            and not _is_local_pid_alive(int(jr["pid"]))
        )
        ttl_gone = exp_dt is not None and exp_dt <= now_dt
        if jid in affected_job_ids or dead_pid or ttl_gone:
            rem = conn.execute(
                "SELECT COUNT(*) AS c FROM compute_leases WHERE job_id = ? AND status = 'active';",
                (jid,),
            ).fetchone()
            if int(rem["c"] or 0) == 0 or dead_pid or ttl_gone:
                conn.execute(
                    "UPDATE compute_leases SET status = 'expired', released_at = ? WHERE job_id = ? AND status = 'active';",
                    (now_iso, jid),
                )
                reason_msg = (
                    f"本地进程 PID {jr['pid']} 已退出，租约已自动回收"
                    if dead_pid
                    else "租约已超时到期，系统自动回收"
                )
                conn.execute(
                    """
                    UPDATE compute_jobs
                    SET status = 'expired', finished_at = COALESCE(finished_at, ?),
                        message = CASE WHEN message = '' THEN ? ELSE message END,
                        updated_at = ?
                    WHERE job_id = ? AND status = 'running';
                    """,
                    (now_iso, reason_msg, now_iso, jid),
                )

    return len(expired_lease_ids)


def _sync_lan_compute_in_tx(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any],
    now_iso: str,
    profile: dict[str, Any],
) -> None:
    """Upsert live `lan-compute` job + active leases atomically inside an open transaction."""
    desired = _extract_lan_compute_desired_state(snapshot, profile)

    cur_id = desired["job_id"] if desired else ""
    stale_ext_jobs = conn.execute(
        "SELECT job_id FROM compute_jobs WHERE origin = 'lan_compute' AND status = 'running' AND job_id != ?;",
        (cur_id,),
    ).fetchall()
    for sr in stale_ext_jobs:
        sjid = str(sr["job_id"])
        conn.execute(
            "UPDATE compute_leases SET status = 'released', released_at = ? WHERE job_id = ? AND status = 'active';",
            (now_iso, sjid),
        )
        conn.execute(
            "UPDATE compute_jobs SET status = 'completed', finished_at = COALESCE(finished_at, ?), updated_at = ? WHERE job_id = ?;",
            (now_iso, now_iso, sjid),
        )

    if desired is None:
        return

    jid = desired["job_id"]
    p_cores_json = json.dumps(desired["p_cores"], ensure_ascii=False)
    finished_at = None if desired["status"] == "running" else now_iso

    conn.execute(
        """
        INSERT INTO compute_jobs (
            job_id, title, project_id, session_id, session_uri, subagent_id,
            target, origin, managed_externally, status, cores_allocated,
            p_cores_json, affinity_mask_hex, hpc_partition, hpc_quota_mb,
            isolated_workdir, workdir, progress_file, pid, budget_hours,
            max_eta_multiplier, pct, eta_hours, message, note, metadata_json,
            started_at, heartbeat_at, expires_at, finished_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?, 'lan_compute', 1, ?, ?, ?, ?, '', 0, '', ?, '', NULL, ?, 2.0, ?, ?, ?, '', '{}', ?, ?, NULL, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
            title = excluded.title,
            project_id = COALESCE(excluded.project_id, compute_jobs.project_id),
            session_id = COALESCE(excluded.session_id, compute_jobs.session_id),
            session_uri = COALESCE(excluded.session_uri, compute_jobs.session_uri),
            target = excluded.target,
            origin = 'lan_compute',
            managed_externally = 1,
            status = excluded.status,
            cores_allocated = excluded.cores_allocated,
            p_cores_json = excluded.p_cores_json,
            affinity_mask_hex = excluded.affinity_mask_hex,
            workdir = excluded.workdir,
            pct = excluded.pct,
            eta_hours = excluded.eta_hours,
            message = excluded.message,
            heartbeat_at = excluded.heartbeat_at,
            finished_at = excluded.finished_at,
            updated_at = excluded.updated_at;
        """,
        (
            jid,
            desired["title"],
            desired["project_id"],
            desired["session_id"],
            desired["session_uri"],
            desired["target"],
            desired["status"],
            int(desired["cores_allocated"]),
            p_cores_json,
            desired["affinity_mask_hex"],
            desired["workdir"],
            desired["budget_hours"],
            desired["pct"],
            desired["eta_hours"],
            desired["message"],
            desired["started_at"],
            now_iso,
            finished_at,
            desired["updated_at"],
        ),
    )

    existing_leases = conn.execute(
        "SELECT id, pool, resource_key, units, task_label FROM compute_leases WHERE job_id = ? AND status = 'active';",
        (jid,),
    ).fetchall()
    existing_by_key = {(_normalize_pool_id(str(r["pool"]), profile), str(r["resource_key"])): r for r in existing_leases}
    desired_by_key = {(l["pool"], l["resource_key"]): l for l in desired["leases"]}

    for k, erow in existing_by_key.items():
        if k not in desired_by_key:
            conn.execute(
                "UPDATE compute_leases SET status = 'released', released_at = ? WHERE id = ?;",
                (now_iso, int(erow["id"])),
            )

    for k, dl in desired_by_key.items():
        if k in existing_by_key:
            erow = existing_by_key[k]
            conn.execute(
                """
                UPDATE compute_leases
                SET pool = ?, units = ?, affinity_mask_hex = ?, task_label = ?, heartbeat_at = ?
                WHERE id = ?;
                """,
                (
                    dl["pool"],
                    int(dl["units"]),
                    dl["affinity_mask_hex"],
                    dl["task_label"],
                    now_iso,
                    int(erow["id"]),
                ),
            )
        else:
            if dl["pool"] in ("desktop_cpu", "desktop_gpu", "hpc_cluster"):
                conflict_row = conn.execute(
                    "SELECT id FROM compute_leases WHERE pool = ? AND resource_key = ? AND status = 'active' AND job_id != ?;",
                    (dl["pool"], dl["resource_key"], jid),
                ).fetchone()
                if conflict_row:
                    continue
            conn.execute(
                """
                INSERT INTO compute_leases (
                    job_id, pool, resource_key, units, affinity_mask_hex,
                    hpc_partition, hpc_quota_mb, task_label, status,
                    managed_externally, pid, acquired_at, heartbeat_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 1, NULL, ?, ?, NULL);
                """,
                (
                    jid,
                    dl["pool"],
                    dl["resource_key"],
                    int(dl["units"]),
                    dl["affinity_mask_hex"],
                    dl["hpc_partition"],
                    int(dl["hpc_quota_mb"]),
                    dl["task_label"],
                    desired["started_at"],
                    now_iso,
                ),
            )


def sync_broker_state(
    conn: sqlite3.Connection,
    *,
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Reap stale agent leases, auto-ingest live `lan-compute`, and detect unregistered local compute scripts."""
    profile = load_compute_profile(profile_path)
    snapshot = _load_lan_compute_snapshot(lan_compute_dir)
    if _is_connection_read_only(conn):
        return snapshot

    detected_local = _scan_unregistered_local_compute() if lan_compute_dir is None else []

    ensure_migrations(conn)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    orig_iso = conn.isolation_level
    if conn.in_transaction:
        conn.commit()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")
        _reap_stale_agent_leases_in_tx(conn, now_dt, now_iso)
        _sync_lan_compute_in_tx(conn, snapshot, now_iso, profile)
        if lan_compute_dir is None:
            _sync_auto_detected_in_tx(conn, detected_local, now_iso)
        conn.execute("COMMIT;")
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise
    finally:
        conn.isolation_level = orig_iso
    return snapshot


# ---------------------------------------------------------------------------
# Serialization & Resource Pool Assembly
# ---------------------------------------------------------------------------


def _format_lease_label(lease: dict[str, Any], profile: dict[str, Any]) -> str:
    pool = _normalize_pool_id(lease.get("pool"), profile)
    rkey = str(lease.get("resource_key") or "")
    if pool == "desktop_cpu":
        return f"Local {rkey}"
    if pool == "desktop_gpu":
        return str(profile["desktop_gpu"].get("gpu_model") or "Local GPU")
    if pool == "remote_cpu":
        rshort = profile["remote_cpu"]["short_label"]
        return f"{rshort} {int(lease.get('units') or 1)}核"
    if pool == "hpc_cluster":
        part = str(lease.get("hpc_partition") or rkey.split(":", 1)[0])
        parts = profile["hpc_cluster"]["partitions"]
        short = parts.get(part, {}).get("short_label", part)
        return f"HPC {short}"
    return rkey or pool


def _serialize_lease_row(r: sqlite3.Row, profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "job_id": str(r["job_id"]),
        "job_title": str(r["job_title"] or "") if "job_title" in r.keys() else "",
        "session_id": str(r["session_id"]) if ("session_id" in r.keys() and r["session_id"]) else None,
        "session_uri": str(r["session_uri"]) if ("session_uri" in r.keys() and r["session_uri"]) else None,
        "pool": _normalize_pool_id(str(r["pool"]), profile),
        "resource_key": str(r["resource_key"]),
        "units": int(r["units"] or 1),
        "affinity_mask_hex": str(r["affinity_mask_hex"] or ""),
        "hpc_partition": str(r["hpc_partition"] or ""),
        "hpc_quota_mb": int(r["hpc_quota_mb"] or 0),
        "task_label": str(r["task_label"] or ""),
        "status": str(r["status"] or "active"),
        "managed_externally": bool(int(r["managed_externally"] or 0)),
        "pid": int(r["pid"]) if r["pid"] is not None else None,
        "acquired_at": str(r["acquired_at"] or ""),
        "heartbeat_at": str(r["heartbeat_at"] or ""),
        "expires_at": str(r["expires_at"]) if r["expires_at"] else None,
    }


def _serialize_job_row(
    r: sqlite3.Row,
    leases: list[dict[str, Any]],
    profile: dict[str, Any],
) -> dict[str, Any]:
    try:
        p_cores = json.loads(str(r["p_cores_json"] or "[]"))
        if not isinstance(p_cores, list):
            p_cores = []
    except Exception:
        p_cores = []

    active_l = [l for l in leases if l["status"] == "active"]
    lease_labels = [_format_lease_label(l, profile) for l in active_l]
    if not lease_labels and p_cores and str(r["status"]) == "running":
        lease_labels = [f"Local {c}" for c in p_cores]

    raw_tgt = str(r["target"] or "")
    norm_tgt = _normalize_pool_id(raw_tgt, profile)

    return {
        "job_id": str(r["job_id"]),
        "title": str(r["title"] or r["job_id"]),
        "project_id": str(r["project_id"]) if r["project_id"] else None,
        "project_name": (
            str(r["project_short_label"] or r["project_name"])
            if ("project_name" in r.keys() and (r["project_short_label"] or r["project_name"]))
            else None
        ),
        "session_id": str(r["session_id"]) if r["session_id"] else None,
        "session_uri": str(r["session_uri"]) if r["session_uri"] else None,
        "subagent_id": str(r["subagent_id"]) if r["subagent_id"] else None,
        "target": norm_tgt,
        "origin": str(r["origin"] or "agent"),
        "managed_externally": bool(int(r["managed_externally"] or 0)),
        "status": str(r["status"] or "running"),
        "cores_allocated": int(r["cores_allocated"] or 0),
        "p_cores": [str(c) for c in p_cores],
        "affinity_mask_hex": str(r["affinity_mask_hex"] or ""),
        "hpc_partition": str(r["hpc_partition"] or ""),
        "hpc_quota_mb": int(r["hpc_quota_mb"] or 0),
        "isolated_workdir": str(r["isolated_workdir"] or ""),
        "workdir": str(r["workdir"] or ""),
        "progress_file": str(r["progress_file"] or ""),
        "pid": int(r["pid"]) if r["pid"] is not None else None,
        "budget_hours": float(r["budget_hours"]) if r["budget_hours"] is not None else None,
        "max_eta_multiplier": float(r["max_eta_multiplier"] or 2.0),
        "pct": round(float(r["pct"]), 2) if r["pct"] is not None else None,
        "eta_hours": round(float(r["eta_hours"]), 2) if r["eta_hours"] is not None else None,
        "message": str(r["message"] or ""),
        "note": str(r["note"] or ""),
        "lease_labels": lease_labels,
        "leases": leases,
        "started_at": str(r["started_at"] or ""),
        "heartbeat_at": str(r["heartbeat_at"] or ""),
        "expires_at": str(r["expires_at"]) if r["expires_at"] else None,
        "finished_at": str(r["finished_at"]) if r["finished_at"] else None,
        "updated_at": str(r["updated_at"] or ""),
    }


def _build_resource_pools_from_db(
    conn: sqlite3.Connection,
    telemetry: dict[str, Any],
    profile: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Build `resource_pools`, `jobs`, `active_leases`, and `broker_warnings` from synced DB state."""
    dcpu = profile["desktop_cpu"]
    dgpu = profile["desktop_gpu"]
    rem = profile["remote_cpu"]
    hpc = profile["hpc_cluster"]

    active_lease_rows = conn.execute(
        """
        SELECT l.*, j.title AS job_title, j.session_id, j.session_uri, j.origin AS job_origin
        FROM compute_leases l
        JOIN compute_jobs j ON j.job_id = l.job_id
        WHERE l.status = 'active'
        ORDER BY l.pool ASC, l.resource_key ASC, l.id ASC;
        """
    ).fetchall()
    active_leases = [_serialize_lease_row(r, profile) for r in active_lease_rows]
    origin_by_job = {str(r["job_id"]): str(r["job_origin"] or "agent") for r in active_lease_rows}

    job_rows = conn.execute(
        """
        SELECT j.*, p.name AS project_name, p.short_label AS project_short_label
        FROM compute_jobs j
        LEFT JOIN projects p ON p.id = j.project_id
        ORDER BY
            CASE j.status WHEN 'running' THEN 0 WHEN 'failed' THEN 1 ELSE 2 END ASC,
            j.updated_at DESC
        LIMIT 50;
        """
    ).fetchall()

    leases_by_job: dict[str, list[dict[str, Any]]] = {}
    for l in active_leases:
        leases_by_job.setdefault(l["job_id"], []).append(l)

    jobs = [_serialize_job_row(r, leases_by_job.get(str(r["job_id"]), []), profile) for r in job_rows]

    all_warnings: list[str] = []

    # --- Pool 1: Local Desktop / Workstation CPU ---
    desktop_lease_by_core = {
        l["resource_key"]: l for l in active_leases if l["pool"] == "desktop_cpu"
    }
    cores_list: list[dict[str, Any]] = []
    free_core_ids: list[str] = []
    occupied_core_ids: list[str] = []
    for cid, _, hx in dcpu["p_core_specs"]:
        l = desktop_lease_by_core.get(cid)
        if l:
            occupied_core_ids.append(cid)
            cores_list.append(
                {
                    "core_id": cid,
                    "affinity_mask_hex": hx,
                    "status": "occupied",
                    "job_id": l["job_id"],
                    "job_title": l["job_title"],
                    "session_id": l["session_id"],
                    "session_uri": l["session_uri"],
                    "task_label": l["task_label"] or None,
                    "origin": origin_by_job.get(l["job_id"], "agent"),
                    "managed_externally": l["managed_externally"],
                    "expires_at": l["expires_at"],
                }
            )
        else:
            free_core_ids.append(cid)
            cores_list.append(
                {
                    "core_id": cid,
                    "affinity_mask_hex": hx,
                    "status": "free",
                    "job_id": None,
                    "job_title": None,
                    "session_id": None,
                    "session_uri": None,
                    "task_label": None,
                    "origin": None,
                    "managed_externally": False,
                    "expires_at": None,
                }
            )

    total_p = dcpu["total_p_cores"]
    used_p = len(occupied_core_ids)
    l3_thresh = dcpu["l3_warn_threshold"]
    l3_warn = used_p > l3_thresh
    desktop_cpu_warnings: list[str] = []
    if l3_warn:
        msg = (
            f"本机当前已占用 {used_p}/{total_p} 个计算核（超过 {l3_thresh} 核阈值），重负载计算可能出现 L3 缓存与内存带宽争用。"
        )
        desktop_cpu_warnings.append(msg)
        all_warnings.append(msg)

    occupied_mask = sum(dcpu["p_core_masks"].get(c, 0) for c in occupied_core_ids)
    for j in jobs:
        if j["origin"] == "auto_detected" and j["status"] == "running":
            wcnt = int(j.get("cores_allocated") or 1)
            aff_s = str(j.get("affinity_mask_hex") or "")
            overlaps = False
            if aff_s and occupied_mask > 0:
                try:
                    overlaps = (int(aff_s, 16) & occupied_mask) != 0
                except ValueError:
                    overlaps = True
            if overlaps or wcnt >= 2:
                occ_label = "/".join(occupied_core_ids) if occupied_core_ids else "计算核"
                msg = (
                    f"检测到未登记租约的本地运行任务：{j['title']}（{wcnt} 进程，亲和掩码 {aff_s or '默认全核'}），"
                    f"可能与已占用的 {occ_label} 争抢核心与 L3 缓存。"
                )
                desktop_cpu_warnings.append(msg)
                all_warnings.append(msg)

    desktop_cpu_pool = {
        "pool": "desktop_cpu",
        "label": dcpu["label"],
        "node": dcpu["node"],
        "ip": dcpu["ip"],
        "cpu_model": dcpu["cpu_model"],
        "total_p_cores": total_p,
        "used_p_cores": used_p,
        "free_p_cores": total_p - used_p,
        "free_core_ids": free_core_ids,
        "occupied_core_ids": occupied_core_ids,
        "e_cores_mask_hex": dcpu["e_cores_mask_hex"],
        "e_cores_reserved_note": dcpu["e_cores_reserved_note"],
        "l3_contention_warning": l3_warn,
        "warnings": desktop_cpu_warnings,
        "cores": cores_list,
    }

    # --- Pool 2: Local GPU ---
    gpu_lease = next((l for l in active_leases if l["pool"] == "desktop_gpu"), None)
    desktop_gpu_pool = {
        "pool": "desktop_gpu",
        "label": dgpu["label"],
        "node": dgpu["node"],
        "gpu_model": dgpu["gpu_model"],
        "vram_gb": dgpu["vram_gb"],
        "status": "occupied" if gpu_lease else "free",
        "locked_by_job_id": gpu_lease["job_id"] if gpu_lease else None,
        "locked_by_title": gpu_lease["job_title"] if gpu_lease else None,
        "session_id": gpu_lease["session_id"] if gpu_lease else None,
        "session_uri": gpu_lease["session_uri"] if gpu_lease else None,
        "origin": origin_by_job.get(gpu_lease["job_id"], "agent") if gpu_lease else None,
        "managed_externally": bool(gpu_lease["managed_externally"]) if gpu_lease else False,
        "expires_at": gpu_lease["expires_at"] if gpu_lease else None,
        "warnings": [],
    }

    # --- Pool 3: Remote LAN Worker CPU ---
    hosts_map = telemetry.get("hosts") if isinstance(telemetry.get("hosts"), dict) else {}
    rem_host_k = rem["host_key"]
    rem_tele = (
        hosts_map.get(rem_host_k)
        or next((v for k, v in hosts_map.items() if str(k).lower() in (rem_host_k, "remote_worker", rem["node"].lower())), {})
        or {}
    )
    rem_leases = [l for l in active_leases if l["pool"] == "remote_cpu"]
    rem_used = sum(int(l["units"] or 0) for l in rem_leases)
    rem_temp = rem_tele.get("cpuTempC")
    rem_temp_f = float(rem_temp) if isinstance(rem_temp, (int, float)) else None
    rem_warnings: list[str] = []
    thermal_warn = bool(rem_temp_f is not None and rem_temp_f >= rem["thermal_warn_c"])
    rshort = rem["short_label"]
    if rem_used > rem["recommended_max_cores"]:
        msg = f"{rshort} 已分配 {rem_used}/{rem['total_cores']} 核（超过 {rem['recommended_max_cores']} 核稳态建议值），请注意散热与降频。"
        rem_warnings.append(msg)
        all_warnings.append(msg)
    if thermal_warn and rem_temp_f is not None:
        msg = f"{rshort} CPU 实时温度达到 {rem_temp_f:.0f} °C（>= {rem['thermal_warn_c']:.0f} °C），建议暂缓新增核心负载。"
        rem_warnings.append(msg)
        all_warnings.append(msg)

    remote_cpu_pool = {
        "pool": "remote_cpu",
        "configured": bool(rem.get("enabled", False)),
        "label": rem["label"],
        "node": rem["node"],
        "ip": rem["ip"],
        "cpu_model": rem["cpu_model"],
        "total_cores": rem["total_cores"],
        "used_cores": rem_used,
        "free_cores": max(0, rem["total_cores"] - rem_used),
        "recommended_max_cores": rem["recommended_max_cores"],
        "cpu_temp_c": rem_temp_f,
        "aux_temp_c": rem_tele.get("auxTempC"),
        "cpu_power_w": rem_tele.get("cpuPowerW"),
        "cpu_pct": rem_tele.get("cpuPct"),
        "ram_pct": rem_tele.get("ramPct"),
        "thermal_warning": thermal_warn,
        "warnings": rem_warnings,
        "holders": [
            {
                "job_id": l["job_id"],
                "job_title": l["job_title"],
                "cores": int(l["units"] or 1),
                "session_id": l["session_id"],
                "session_uri": l["session_uri"],
                "origin": origin_by_job.get(l["job_id"], "agent"),
                "managed_externally": l["managed_externally"],
                "expires_at": l["expires_at"],
            }
            for l in rem_leases
        ],
    }

    # --- Pool 4: HPC Cluster ---
    hpc_leases = [l for l in active_leases if l["pool"] == "hpc_cluster"]
    hpc_quota_used = sum(int(l["hpc_quota_mb"] or 0) for l in hpc_leases)
    hpc_quota_soft = hpc["quota_soft_mb"]
    hpc_quota_pct = round(min(100.0, (hpc_quota_used / hpc_quota_soft) * 100.0), 1)
    hpc_warnings: list[str] = []
    if hpc_quota_used >= int(hpc_quota_soft * 0.8):
        msg = f"{hpc['short_label']} 个人目录预算占用已达 {hpc_quota_used} / {hpc_quota_soft} MB（>= 80% 软配额），请及时回传结果并清理。"
        hpc_warnings.append(msg)
        all_warnings.append(msg)

    partitions_list: list[dict[str, Any]] = []
    for pname in hpc["partition_order"]:
        spec = hpc["partitions"][pname]
        p_leases = [l for l in hpc_leases if l["hpc_partition"] == pname]
        used_j = len(p_leases)
        partitions_list.append(
            {
                **spec,
                "used_jobs": used_j,
                "free_jobs": max(0, int(spec["max_jobs"]) - used_j),
                "holders": [
                    {
                        "job_id": l["job_id"],
                        "job_title": l["job_title"],
                        "cores": int(l["units"] or 1),
                        "quota_mb": int(l["hpc_quota_mb"] or 0),
                        "session_id": l["session_id"],
                        "session_uri": l["session_uri"],
                        "expires_at": l["expires_at"],
                    }
                    for l in p_leases
                ],
            }
        )

    hpc_cluster_pool = {
        "pool": "hpc_cluster",
        "configured": bool(hpc.get("enabled", False)),
        "label": hpc["label"],
        "account": hpc["account"],
        "qos_group": hpc["qos_group"],
        "base_dir": hpc["base_dir"],
        "quota_used_mb": hpc_quota_used,
        "quota_soft_mb": hpc_quota_soft,
        "quota_hard_mb": hpc["quota_hard_mb"],
        "quota_pct": hpc_quota_pct,
        "warnings": hpc_warnings,
        "partitions": partitions_list,
    }

    resource_pools = {
        "desktop_cpu": desktop_cpu_pool,
        "desktop_gpu": desktop_gpu_pool,
        "remote_cpu": remote_cpu_pool,
        "hpc_cluster": hpc_cluster_pool,
    }
    return resource_pools, jobs, active_leases, all_warnings


def get_broker_state(
    conn: sqlite3.Connection,
    *,
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
    force_enabled: bool = False,
) -> dict[str, Any]:
    """Sync live `lan-compute` + expire stale leases, then return full broker state.

    When optional module `compute_ops` is disabled (and no explicit test fixture dir/profile is passed),
    returns a lightweight disabled payload without touching `lan-compute` or scanning OS processes.
    """
    if not force_enabled and not is_compute_ops_enabled():
        return {
            "enabled": False,
            "message": "Compute Ops optional module is disabled. Enable 'compute_ops' in Settings to use hardware pool monitoring and lease arbitration.",
            "resource_pools": {},
            "jobs": [],
            "active_leases": [],
            "broker_warnings": [],
        }

    profile = load_compute_profile(profile_path)
    snapshot = sync_broker_state(conn, lan_compute_dir=lan_compute_dir, profile_path=profile_path)
    resource_pools, jobs, active_leases, warnings = _build_resource_pools_from_db(
        conn, snapshot.get("telemetry") or {}, profile
    )
    return {
        "enabled": True,
        "resource_pools": resource_pools,
        "jobs": jobs,
        "active_leases": active_leases,
        "broker_warnings": warnings,
    }


def get_active_jobs_by_session(
    conn: sqlite3.Connection,
    *,
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Return `{session_id: {active_jobs: [...], held_leases: [...]}}` for Live Sessions enrichment."""
    if not is_compute_ops_enabled():
        return {}
    state = get_broker_state(conn, lan_compute_dir=lan_compute_dir, profile_path=profile_path)
    if not state.get("enabled", True):
        return {}
    by_sess: dict[str, dict[str, Any]] = {}
    for job in state["jobs"]:
        if job["status"] != "running":
            continue
        sid = job.get("session_id")
        if not sid:
            continue
        bucket = by_sess.setdefault(sid, {"active_jobs": [], "held_leases": []})
        labels = list(job["lease_labels"])
        if not labels and job.get("origin") == "auto_detected":
            labels = [f"自动发现 · {int(job.get('cores_allocated') or 1)} 进程（未登记租约）"]
        bucket["active_jobs"].append(
            {
                "job_id": job["job_id"],
                "title": job["title"],
                "target": job["target"],
                "status": job["status"],
                "lease_labels": labels,
                "pct": job["pct"],
                "eta_hours": job["eta_hours"],
                "managed_externally": job["managed_externally"],
            }
        )
        for lbl in labels:
            if lbl not in bucket["held_leases"]:
                bucket["held_leases"].append(lbl)
    return by_sess


# ---------------------------------------------------------------------------
# Conflict Alternatives Helper
# ---------------------------------------------------------------------------


def _build_live_alternatives(resource_pools: dict[str, Any], profile: dict[str, Any]) -> list[dict[str, Any]]:
    alts: list[dict[str, Any]] = []
    dcpu = resource_pools["desktop_cpu"]
    if dcpu["free_p_cores"] > 0:
        alts.append(
            {
                "target": "desktop_cpu",
                "label": f"本机空闲核心 ({dcpu['free_p_cores']}/{dcpu['total_p_cores']})",
                "available": True,
                "suggested_p_cores": dcpu["free_core_ids"],
                "affinity_mask_hex": combine_p_core_mask_hex(dcpu["free_core_ids"], profile=profile),
                "detail": f"空闲核心: {', '.join(dcpu['free_core_ids'])}",
            }
        )
    rem = resource_pools["remote_cpu"]
    if rem["free_cores"] > 0:
        rec_max = int(rem["recommended_max_cores"])
        safe_rec = max(1, min(rem["free_cores"], max(0, rec_max - rem["used_cores"]) or rem["free_cores"]))
        alts.append(
            {
                "target": "remote_cpu",
                "label": f"{rem['label']} ({rem['free_cores']}/{rem['total_cores']})",
                "available": True,
                "suggested_cores": safe_rec,
                "detail": f"可用 {rem['free_cores']} 核（建议单次 <= {safe_rec} 核以控制温度）",
            }
        )
    hpc = resource_pools["hpc_cluster"]
    free_quota = max(0, hpc["quota_soft_mb"] - hpc["quota_used_mb"])
    for p in hpc["partitions"]:
        if p["free_jobs"] > 0 and free_quota > 0:
            alts.append(
                {
                    "target": "hpc_cluster",
                    "hpc_partition": p["name"],
                    "label": f"{hpc['label']} {p['short_label']} ({p['free_jobs']}/{p['max_jobs']} 槽空闲)",
                    "available": True,
                    "suggested_cores": min(16, int(p["max_cores_per_job"])) if p["name"] == "debug" else int(p["max_cores_per_job"]),
                    "detail": f"{p['nodes']} · 最长 {p['max_hours']:g}h · 剩余软配额 {free_quota} MB",
                }
            )
    dgpu = resource_pools["desktop_gpu"]
    if dgpu["status"] == "free":
        vram_suffix = f" ({dgpu['vram_gb']} GB)" if dgpu["vram_gb"] > 0 else ""
        alts.append(
            {
                "target": "desktop_gpu",
                "label": f"本机 {dgpu['gpu_model']}{vram_suffix} (空闲)",
                "available": True,
                "detail": "独占 GPU 锁当前空闲",
            }
        )
    return alts


# ---------------------------------------------------------------------------
# Atomic Conflict-Checked Lease Claim (`BEGIN IMMEDIATE`)
# ---------------------------------------------------------------------------


def claim_compute_job(
    conn: sqlite3.Connection,
    *,
    title: str,
    target: str,
    job_id: str | None = None,
    project_id: str | None = None,
    session_id: str | None = None,
    subagent_id: str | None = None,
    cores: int | None = None,
    p_cores: list[str] | str | None = None,
    hpc_partition: str | None = None,
    hpc_quota_mb: int | None = None,
    budget_hours: float | None = None,
    max_eta_multiplier: float = 2.0,
    progress_file: str = "",
    workdir: str = "",
    pid: int | None = None,
    ttl_hours: float = 12.0,
    note: str = "",
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically validate conflicts and acquire hardware leases inside `BEGIN IMMEDIATE`."""
    profile = load_compute_profile(profile_path)
    dcpu = profile["desktop_cpu"]
    dgpu = profile["desktop_gpu"]
    rem = profile["remote_cpu"]
    hpc = profile["hpc_cluster"]

    clean_title = str(title or "").strip()
    if not clean_title:
        return {"ok": False, "conflict": False, "error": "title 不能为空。"}

    tgt = _normalize_pool_id(target, profile)
    if tgt not in VALID_TARGETS:
        return {
            "ok": False,
            "conflict": False,
            "error": f"无效目标平台: {target}（合法值: desktop_cpu, desktop_gpu, remote_cpu, hpc_cluster）。",
        }

    req_p_cores, p_err = normalize_p_cores_input(p_cores, profile=profile)
    if p_err:
        return {"ok": False, "conflict": False, "error": p_err}

    eff_job_id = _sanitize_job_id(job_id, clean_title)
    norm_sess_id, norm_sess_uri = _norm_session_ref(session_id)
    eff_ttl = max(0.1, min(float(ttl_hours or 12.0), 24.0 * 30.0))
    eff_mult = max(1.0, float(max_eta_multiplier or 2.0))
    eff_project = project_id or _infer_project_id_from_text(f"{clean_title} {workdir} {progress_file}", profile=profile)

    ensure_migrations(conn)
    snapshot = _load_lan_compute_snapshot(lan_compute_dir)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_iso = (now_dt + timedelta(hours=eff_ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")

    orig_iso = conn.isolation_level
    if conn.in_transaction:
        conn.commit()

    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")

        _reap_stale_agent_leases_in_tx(conn, now_dt, now_iso)
        _sync_lan_compute_in_tx(conn, snapshot, now_iso, profile)

        existing_job = conn.execute(
            "SELECT job_id, title, status, session_id, session_uri, managed_externally FROM compute_jobs WHERE job_id = ?;",
            (eff_job_id,),
        ).fetchone()
        if existing_job and str(existing_job["status"]) == "running":
            pools, _, _, _ = _build_resource_pools_from_db(conn, snapshot.get("telemetry") or {}, profile)
            conn.execute("COMMIT;")
            return {
                "ok": False,
                "conflict": True,
                "error": f"作业 ID '{eff_job_id}' 已处于运行状态，请使用新 job_id 或先释放旧作业。",
                "conflicts": [
                    {
                        "pool": tgt,
                        "resource_key": eff_job_id,
                        "owner_job_id": eff_job_id,
                        "owner_title": str(existing_job["title"] or eff_job_id),
                        "owner_session_id": existing_job["session_id"],
                        "owner_session_uri": existing_job["session_uri"],
                        "managed_externally": bool(int(existing_job["managed_externally"] or 0)),
                        "task_label": "",
                        "reason": "job_id_already_running",
                    }
                ],
                "alternatives": _build_live_alternatives(pools, profile),
            }

        active_rows = conn.execute(
            """
            SELECT l.*, j.title AS job_title, j.session_id, j.session_uri
            FROM compute_leases l
            JOIN compute_jobs j ON j.job_id = l.job_id
            WHERE l.status = 'active';
            """
        ).fetchall()

        conflicts: list[dict[str, Any]] = []
        leases_to_insert: list[dict[str, Any]] = []
        assigned_p_cores: list[str] = []
        affinity_mask_hex = ""
        assigned_cores = 0
        assigned_hpc_partition = ""
        assigned_hpc_quota = 0
        isolated_workdir = ""
        warnings: list[str] = []

        if tgt == "desktop_cpu":
            occ_map = {
                str(r["resource_key"]): r
                for r in active_rows
                if _normalize_pool_id(str(r["pool"]), profile) == "desktop_cpu"
            }
            free_list = [cid for cid in dcpu["p_core_order"] if cid not in occ_map]

            if req_p_cores:
                for cid in req_p_cores:
                    if cid in occ_map:
                        orow = occ_map[cid]
                        conflicts.append(
                            {
                                "pool": "desktop_cpu",
                                "resource_key": cid,
                                "owner_job_id": str(orow["job_id"]),
                                "owner_title": str(orow["job_title"] or orow["job_id"]),
                                "owner_session_id": orow["session_id"],
                                "owner_session_uri": orow["session_uri"],
                                "managed_externally": bool(int(orow["managed_externally"] or 0)),
                                "task_label": str(orow["task_label"] or ""),
                                "reason": f"Local {cid} ({dcpu['p_core_hex'][cid]}) 已被作业 {orow['job_id']} 占用。",
                            }
                        )
                assigned_p_cores = req_p_cores
            else:
                req_n = int(cores) if cores is not None else 1
                max_p = dcpu["total_p_cores"]
                if req_n < 1 or req_n > max_p:
                    conn.execute("ROLLBACK;")
                    return {
                        "ok": False,
                        "conflict": False,
                        "error": f"desktop_cpu 核数必须在 1–{max_p} 之间（当前请求 {req_n}）。",
                    }
                if len(free_list) < req_n:
                    for cid in dcpu["p_core_order"]:
                        if cid in occ_map:
                            orow = occ_map[cid]
                            conflicts.append(
                                {
                                    "pool": "desktop_cpu",
                                    "resource_key": cid,
                                    "owner_job_id": str(orow["job_id"]),
                                    "owner_title": str(orow["job_title"] or orow["job_id"]),
                                    "owner_session_id": orow["session_id"],
                                    "owner_session_uri": orow["session_uri"],
                                    "managed_externally": bool(int(orow["managed_externally"] or 0)),
                                    "task_label": str(orow["task_label"] or ""),
                                    "reason": f"仅剩 {len(free_list)} 个空闲核心，不足请求的 {req_n} 核。",
                                }
                            )
                else:
                    assigned_p_cores = free_list[:req_n]

            if not conflicts:
                assigned_cores = len(assigned_p_cores)
                affinity_mask_hex = combine_p_core_mask_hex(assigned_p_cores, profile=profile)
                total_after = len(occ_map) + assigned_cores
                if total_after > dcpu["l3_warn_threshold"]:
                    warnings.append(
                        f"分配后本机已占用 {total_after}/{dcpu['total_p_cores']} 个计算核（> {dcpu['l3_warn_threshold']} 核阈值），"
                        "重负载任务可能出现 L3 缓存与内存带宽争用。"
                    )
                for cid in assigned_p_cores:
                    leases_to_insert.append(
                        {
                            "pool": "desktop_cpu",
                            "resource_key": cid,
                            "units": 1,
                            "affinity_mask_hex": dcpu["p_core_hex"][cid],
                            "hpc_partition": "",
                            "hpc_quota_mb": 0,
                            "task_label": clean_title[:80],
                        }
                    )

        elif tgt == "desktop_gpu":
            gpu_row = next(
                (r for r in active_rows if _normalize_pool_id(str(r["pool"]), profile) == "desktop_gpu"),
                None,
            )
            if gpu_row is not None:
                conflicts.append(
                    {
                        "pool": "desktop_gpu",
                        "resource_key": dgpu["resource_key"],
                        "owner_job_id": str(gpu_row["job_id"]),
                        "owner_title": str(gpu_row["job_title"] or gpu_row["job_id"]),
                        "owner_session_id": gpu_row["session_id"],
                        "owner_session_uri": gpu_row["session_uri"],
                        "managed_externally": bool(int(gpu_row["managed_externally"] or 0)),
                        "task_label": str(gpu_row["task_label"] or ""),
                        "reason": f"{dgpu['gpu_model']} 独占锁已被作业 {gpu_row['job_id']} 持有，禁止并发显存碰撞。",
                    }
                )
            else:
                assigned_cores = 1
                leases_to_insert.append(
                    {
                        "pool": "desktop_gpu",
                        "resource_key": dgpu["resource_key"],
                        "units": 1,
                        "affinity_mask_hex": "",
                        "hpc_partition": "",
                        "hpc_quota_mb": 0,
                        "task_label": clean_title[:80],
                    }
                )

        elif tgt == "remote_cpu":
            req_n = int(cores) if cores is not None else min(4, rem["total_cores"])
            if req_n < 1 or req_n > rem["total_cores"]:
                conn.execute("ROLLBACK;")
                return {
                    "ok": False,
                    "conflict": False,
                    "error": f"remote_cpu 核数必须在 1–{rem['total_cores']} 之间（当前请求 {req_n}）。",
                }
            rem_rows = [r for r in active_rows if _normalize_pool_id(str(r["pool"]), profile) == "remote_cpu"]
            used_rem = sum(int(r["units"] or 0) for r in rem_rows)
            free_rem = max(0, rem["total_cores"] - used_rem)
            rshort = rem["short_label"]
            if req_n > free_rem:
                for dr in rem_rows:
                    conflicts.append(
                        {
                            "pool": "remote_cpu",
                            "resource_key": str(dr["resource_key"]),
                            "owner_job_id": str(dr["job_id"]),
                            "owner_title": str(dr["job_title"] or dr["job_id"]),
                            "owner_session_id": dr["session_id"],
                            "owner_session_uri": dr["session_uri"],
                            "managed_externally": bool(int(dr["managed_externally"] or 0)),
                            "task_label": str(dr["task_label"] or ""),
                            "reason": f"{rshort} 仅剩 {free_rem}/{rem['total_cores']} 核，不足请求的 {req_n} 核。",
                        }
                    )
            else:
                assigned_cores = req_n
                total_after = used_rem + req_n
                if total_after > rem["recommended_max_cores"]:
                    warnings.append(
                        f"分配后 {rshort} 总占用将达 {total_after}/{rem['total_cores']} 核（超过 {rem['recommended_max_cores']} 核稳态建议值），请监控温度。"
                    )
                hosts_map = (snapshot.get("telemetry") or {}).get("hosts") or {}
                d_tele = (
                    hosts_map.get(rem["host_key"])
                    or next((v for k, v in hosts_map.items() if str(k).lower() in (rem["host_key"], "remote_worker", rem["node"].lower())), {})
                    or {}
                )
                if isinstance(d_tele.get("cpuTempC"), (int, float)) and float(d_tele["cpuTempC"]) >= rem["thermal_warn_c"]:
                    warnings.append(
                        f"{rshort} 当前实时 CPU 温度 {float(d_tele['cpuTempC']):.0f} °C >= {rem['thermal_warn_c']:.0f} °C，注意过热降频。"
                    )
                leases_to_insert.append(
                    {
                        "pool": "remote_cpu",
                        "resource_key": f"cores:{eff_job_id}",
                        "units": req_n,
                        "affinity_mask_hex": "",
                        "hpc_partition": "",
                        "hpc_quota_mb": 0,
                        "task_label": clean_title[:80],
                    }
                )

        elif tgt == "hpc_cluster":
            default_part = hpc["partition_order"][0]
            part = str(hpc_partition or default_part).strip()
            if part not in hpc["partitions"]:
                conn.execute("ROLLBACK;")
                return {
                    "ok": False,
                    "conflict": False,
                    "error": f"无效的 HPC 分区: {part}（合法值: {', '.join(hpc['partition_order'])}）。",
                }
            pspec = hpc["partitions"][part]
            req_cores = int(cores) if cores is not None else min(4, int(pspec["max_cores_per_job"]))
            if req_cores < 1 or req_cores > int(pspec["max_cores_per_job"]):
                conn.execute("ROLLBACK;")
                return {
                    "ok": False,
                    "conflict": False,
                    "error": f"分区 {part} 单作业核心数上限为 {pspec['max_cores_per_job']}（当前请求 {req_cores}）。",
                }
            req_quota = hpc["default_quota_mb"] if hpc_quota_mb is None else max(0, int(hpc_quota_mb))

            hpc_rows = [r for r in active_rows if _normalize_pool_id(str(r["pool"]), profile) == "hpc_cluster"]
            part_rows = [r for r in hpc_rows if str(r["hpc_partition"]) == part]
            used_quota = sum(int(r["hpc_quota_mb"] or 0) for r in hpc_rows)
            soft_mb = hpc["quota_soft_mb"]

            if len(part_rows) >= int(pspec["max_jobs"]):
                for hr in part_rows:
                    conflicts.append(
                        {
                            "pool": "hpc_cluster",
                            "resource_key": str(hr["resource_key"]),
                            "owner_job_id": str(hr["job_id"]),
                            "owner_title": str(hr["job_title"] or hr["job_id"]),
                            "owner_session_id": hr["session_id"],
                            "owner_session_uri": hr["session_uri"],
                            "managed_externally": bool(int(hr["managed_externally"] or 0)),
                            "task_label": str(hr["task_label"] or ""),
                            "reason": f"{hpc['short_label']} 分区 {part} 并发槽位已满（{len(part_rows)}/{pspec['max_jobs']}）。",
                        }
                    )

            if used_quota + req_quota > soft_mb:
                conflicts.append(
                    {
                        "pool": "hpc_cluster",
                        "resource_key": "hpc_quota_mb",
                        "owner_job_id": str(hpc_rows[0]["job_id"]) if hpc_rows else "quota",
                        "owner_title": f"{hpc['short_label']} 软配额",
                        "owner_session_id": hpc_rows[0]["session_id"] if hpc_rows else None,
                        "owner_session_uri": hpc_rows[0]["session_uri"] if hpc_rows else None,
                        "managed_externally": False,
                        "task_label": f"已用 {used_quota} MB + 申请 {req_quota} MB > {soft_mb} MB",
                        "reason": (
                            f"{hpc['short_label']} {soft_mb:,} MB 软配额不足：已预约 {used_quota} MB，本次请求 {req_quota} MB，"
                            f"剩余可用 {max(0, soft_mb - used_quota)} MB。请先回传旧结果并清理远端目录。"
                        ),
                    }
                )

            if not conflicts:
                used_slot_keys = {str(r["resource_key"]) for r in part_rows}
                chosen_slot = next(
                    (
                        f"{part}:slot{idx}"
                        for idx in range(int(pspec["max_jobs"]))
                        if f"{part}:slot{idx}" not in used_slot_keys
                    ),
                    f"{part}:slot0",
                )
                assigned_cores = req_cores
                assigned_hpc_partition = part
                assigned_hpc_quota = req_quota
                isolated_workdir = _build_hpc_isolated_workdir(eff_job_id, profile)
                if part == "debug" and req_cores > 40:
                    warnings.append(
                        "高核心数作业请注意多路 NUMA 亲和性；单任务多线程建议限制在单插槽核心数以内。"
                    )
                if budget_hours is not None and float(budget_hours) > float(pspec["max_hours"]):
                    warnings.append(
                        f"预算时长 {budget_hours:g} h 超过分区 {part} 墙钟上限 {pspec['max_hours']:g} h，作业到达上限将被调度器终止。"
                    )
                leases_to_insert.append(
                    {
                        "pool": "hpc_cluster",
                        "resource_key": chosen_slot,
                        "units": req_cores,
                        "affinity_mask_hex": "",
                        "hpc_partition": part,
                        "hpc_quota_mb": req_quota,
                        "task_label": clean_title[:80],
                    }
                )

        if conflicts:
            pools, _, _, _ = _build_resource_pools_from_db(conn, snapshot.get("telemetry") or {}, profile)
            conn.execute("COMMIT;")
            return {
                "ok": False,
                "conflict": True,
                "error": conflicts[0]["reason"],
                "conflicts": conflicts,
                "alternatives": _build_live_alternatives(pools, profile),
            }

        eff_workdir = isolated_workdir if tgt == "hpc_cluster" else str(workdir or "").strip()
        conn.execute(
            """
            INSERT INTO compute_jobs (
                job_id, title, project_id, session_id, session_uri, subagent_id,
                target, origin, managed_externally, status, cores_allocated,
                p_cores_json, affinity_mask_hex, hpc_partition, hpc_quota_mb,
                isolated_workdir, workdir, progress_file, pid, budget_hours,
                max_eta_multiplier, pct, eta_hours, message, note, metadata_json,
                started_at, heartbeat_at, expires_at, finished_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'agent', 0, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, '', ?, '{}', ?, ?, ?, NULL, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                title = excluded.title,
                project_id = excluded.project_id,
                session_id = excluded.session_id,
                session_uri = excluded.session_uri,
                subagent_id = excluded.subagent_id,
                target = excluded.target,
                origin = 'agent',
                managed_externally = 0,
                status = 'running',
                cores_allocated = excluded.cores_allocated,
                p_cores_json = excluded.p_cores_json,
                affinity_mask_hex = excluded.affinity_mask_hex,
                hpc_partition = excluded.hpc_partition,
                hpc_quota_mb = excluded.hpc_quota_mb,
                isolated_workdir = excluded.isolated_workdir,
                workdir = excluded.workdir,
                progress_file = excluded.progress_file,
                pid = excluded.pid,
                budget_hours = excluded.budget_hours,
                max_eta_multiplier = excluded.max_eta_multiplier,
                pct = NULL,
                eta_hours = NULL,
                message = '',
                note = excluded.note,
                started_at = excluded.started_at,
                heartbeat_at = excluded.heartbeat_at,
                expires_at = excluded.expires_at,
                finished_at = NULL,
                updated_at = excluded.updated_at;
            """,
            (
                eff_job_id,
                clean_title,
                eff_project,
                norm_sess_id,
                norm_sess_uri,
                str(subagent_id).strip() if subagent_id else None,
                tgt,
                assigned_cores,
                json.dumps(assigned_p_cores, ensure_ascii=False),
                affinity_mask_hex,
                assigned_hpc_partition,
                assigned_hpc_quota,
                isolated_workdir,
                eff_workdir,
                str(progress_file or "").strip(),
                int(pid) if pid is not None else None,
                float(budget_hours) if budget_hours is not None else None,
                eff_mult,
                str(note or "").strip(),
                now_iso,
                now_iso,
                exp_iso,
                now_iso,
            ),
        )

        for l in leases_to_insert:
            conn.execute(
                """
                INSERT INTO compute_leases (
                    job_id, pool, resource_key, units, affinity_mask_hex,
                    hpc_partition, hpc_quota_mb, task_label, status,
                    managed_externally, pid, acquired_at, heartbeat_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?, ?);
                """,
                (
                    eff_job_id,
                    l["pool"],
                    l["resource_key"],
                    int(l["units"]),
                    l["affinity_mask_hex"],
                    l["hpc_partition"],
                    int(l["hpc_quota_mb"]),
                    l["task_label"],
                    int(pid) if pid is not None else None,
                    now_iso,
                    now_iso,
                    exp_iso,
                ),
            )

        conn.execute("COMMIT;")

        jrow = conn.execute(
            """
            SELECT j.*, p.name AS project_name, p.short_label AS project_short_label
            FROM compute_jobs j
            LEFT JOIN projects p ON p.id = j.project_id
            WHERE j.job_id = ?;
            """,
            (eff_job_id,),
        ).fetchone()
        lrows = conn.execute(
            """
            SELECT l.*, j.title AS job_title, j.session_id, j.session_uri
            FROM compute_leases l
            JOIN compute_jobs j ON j.job_id = l.job_id
            WHERE l.job_id = ? AND l.status = 'active'
            ORDER BY l.id ASC;
            """,
            (eff_job_id,),
        ).fetchall()
        ser_leases = [_serialize_lease_row(lr, profile) for lr in lrows]
        ser_job = _serialize_job_row(jrow, ser_leases, profile)
        return {
            "ok": True,
            "conflict": False,
            "job": ser_job,
            "leases": ser_leases,
            "assigned_p_cores": assigned_p_cores,
            "affinity_mask_hex": affinity_mask_hex,
            "isolated_workdir": isolated_workdir,
            "warnings": warnings,
            "watch_command": _build_watch_command(
                eff_job_id,
                budget_hours=budget_hours,
                max_eta_multiplier=eff_mult,
                progress_file=str(progress_file or "").strip(),
            ),
        }
    except sqlite3.IntegrityError as exc:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        pools, _, _, _ = _build_resource_pools_from_db(conn, snapshot.get("telemetry") or {}, profile)
        return {
            "ok": False,
            "conflict": True,
            "error": f"并发租约冲突，目标硬件已被其他会话锁定 ({exc})。",
            "conflicts": [
                {
                    "pool": tgt,
                    "resource_key": ",".join(req_p_cores) or tgt,
                    "owner_job_id": "concurrent",
                    "owner_title": "并发作业",
                    "owner_session_id": None,
                    "owner_session_uri": None,
                    "managed_externally": False,
                    "task_label": "",
                    "reason": str(exc),
                }
            ],
            "alternatives": _build_live_alternatives(pools, profile),
        }
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise
    finally:
        conn.isolation_level = orig_iso


# ---------------------------------------------------------------------------
# Job Progress Update / Heartbeat & Explicit Lease Release
# ---------------------------------------------------------------------------


def update_compute_job(
    conn: sqlite3.Connection,
    job_id: str,
    *,
    status: str | None = None,
    pct: float | None = None,
    eta_hours: float | None = None,
    message: str | None = None,
    progress_file: str | None = None,
    pid: int | None = None,
    heartbeat: bool = False,
    ttl_hours: float | None = None,
    note: str | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    profile = load_compute_profile(profile_path)
    ensure_migrations(conn)
    now_iso = utc_now_iso()
    row = conn.execute("SELECT * FROM compute_jobs WHERE job_id = ?;", (job_id,)).fetchone()
    if row is None:
        return {"ok": False, "not_found": True, "error": f"Compute job not found: {job_id}"}

    if status and status in ("completed", "failed", "cancelled"):
        return release_compute_job(conn, job_id, status=status, message=message, profile_path=profile_path)

    updates: list[str] = ["heartbeat_at = ?", "updated_at = ?"]
    params: list[Any] = [now_iso, now_iso]

    if status in ("running",):
        updates.append("status = ?")
        params.append(status)
    if pct is not None:
        updates.append("pct = ?")
        params.append(round(float(pct), 2))
    if eta_hours is not None:
        updates.append("eta_hours = ?")
        params.append(round(float(eta_hours), 2))
    if message is not None:
        updates.append("message = ?")
        params.append(str(message).strip()[:600])
    if progress_file is not None:
        updates.append("progress_file = ?")
        params.append(str(progress_file).strip())
    if pid is not None:
        updates.append("pid = ?")
        params.append(int(pid))
    if note is not None:
        updates.append("note = ?")
        params.append(str(note).strip()[:600])

    new_exp: str | None = None
    if heartbeat or ttl_hours is not None:
        eff_ttl = max(0.1, min(float(ttl_hours or 12.0), 24.0 * 30.0))
        new_exp = _future_iso(eff_ttl)
        updates.append("expires_at = ?")
        params.append(new_exp)

    params.append(job_id)
    conn.execute(f"UPDATE compute_jobs SET {', '.join(updates)} WHERE job_id = ?;", params)

    lease_updates = ["heartbeat_at = ?"]
    lease_params: list[Any] = [now_iso]
    if new_exp is not None:
        lease_updates.append("expires_at = ?")
        lease_params.append(new_exp)
    if pid is not None:
        lease_updates.append("pid = ?")
        lease_params.append(int(pid))
    lease_params.append(job_id)
    conn.execute(
        f"UPDATE compute_leases SET {', '.join(lease_updates)} WHERE job_id = ? AND status = 'active';",
        lease_params,
    )
    conn.commit()

    jrow = conn.execute(
        """
        SELECT j.*, p.name AS project_name, p.short_label AS project_short_label
        FROM compute_jobs j
        LEFT JOIN projects p ON p.id = j.project_id
        WHERE j.job_id = ?;
        """,
        (job_id,),
    ).fetchone()
    lrows = conn.execute(
        """
        SELECT l.*, j.title AS job_title, j.session_id, j.session_uri
        FROM compute_leases l
        JOIN compute_jobs j ON j.job_id = l.job_id
        WHERE l.job_id = ? AND l.status = 'active';
        """,
        (job_id,),
    ).fetchall()
    return {
        "ok": True,
        "job": _serialize_job_row(jrow, [_serialize_lease_row(lr, profile) for lr in lrows], profile),
    }


def release_compute_job(
    conn: sqlite3.Connection,
    job_id: str,
    *,
    status: str = "completed",
    message: str | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Release all active hardware leases for `job_id` and mark job completed/cancelled/failed."""
    profile = load_compute_profile(profile_path)
    ensure_migrations(conn)
    row = conn.execute("SELECT * FROM compute_jobs WHERE job_id = ?;", (job_id,)).fetchone()
    if row is None:
        return {"ok": False, "not_found": True, "error": f"Compute job not found: {job_id}"}

    if int(row["managed_externally"] or 0) == 1:
        return {
            "ok": False,
            "managed_externally": True,
            "error": "外部编排器管理的作业请通过原编排器停止，无法在面板强制释放。",
        }

    eff_status = str(status or "completed").strip().lower()
    if eff_status not in ("completed", "cancelled", "failed"):
        eff_status = "completed"

    now_iso = utc_now_iso()
    orig_iso = conn.isolation_level
    if conn.in_transaction:
        conn.commit()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE;")
        cur = conn.execute(
            "UPDATE compute_leases SET status = 'released', released_at = ? WHERE job_id = ? AND status = 'active';",
            (now_iso, job_id),
        )
        released_count = int(cur.rowcount or 0)
        eff_msg = str(message).strip()[:600] if message is not None else str(row["message"] or "")
        pct_val = 100.0 if (eff_status == "completed" and row["pct"] is None) else row["pct"]
        conn.execute(
            """
            UPDATE compute_jobs
            SET status = ?, pct = ?, eta_hours = CASE WHEN ? = 'completed' THEN 0.0 ELSE eta_hours END,
                message = ?, finished_at = ?, updated_at = ?
            WHERE job_id = ?;
            """,
            (eff_status, pct_val, eff_status, eff_msg, now_iso, now_iso, job_id),
        )
        conn.execute("COMMIT;")
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise
    finally:
        conn.isolation_level = orig_iso

    jrow = conn.execute(
        """
        SELECT j.*, p.name AS project_name, p.short_label AS project_short_label
        FROM compute_jobs j
        LEFT JOIN projects p ON p.id = j.project_id
        WHERE j.job_id = ?;
        """,
        (job_id,),
    ).fetchone()
    return {
        "ok": True,
        "job_id": job_id,
        "status": eff_status,
        "released_leases": released_count,
        "job": _serialize_job_row(jrow, [], profile),
    }


# ---------------------------------------------------------------------------
# Smart Workload Placement Recommender (profile-driven + live leases)
# ---------------------------------------------------------------------------


def _pick_hpc_partition(hpc_parts: dict[str, dict[str, Any]], role: str) -> str:
    """Dynamically pick best matching partition name from configured HPC partitions."""
    names = list(hpc_parts.keys())
    if not names:
        return ""
    if role == "wide":
        if "debug" in hpc_parts:
            return "debug"
        return max(names, key=lambda n: int(hpc_parts[n].get("max_cores_per_job") or 1))
    if role == "medium_short":
        for n in names:
            p = hpc_parts[n]
            if float(p.get("max_hours") or 0) >= 2.0 and int(p.get("max_cores_per_job") or 0) >= 4 and ("parallel" in n.lower() or "cpu4" in str(p.get("short_label") or "").lower()):
                return n
        cands = [n for n in names if float(hpc_parts[n].get("max_hours") or 0) >= 2.0 and int(hpc_parts[n].get("max_cores_per_job") or 0) >= 4]
        return cands[0] if cands else names[0]
    if role == "medium_long":
        return max(names, key=lambda n: (float(hpc_parts[n].get("max_hours") or 0), int(hpc_parts[n].get("max_cores_per_job") or 0)))
    return names[0]


def recommend_compute_target(
    conn: sqlite3.Connection,
    *,
    workload_type: str,
    estimated_hours: float | None = None,
    parallel_tasks: int | None = None,
    needs_gpu: bool = False,
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Recommend optimal compute target grounded in active hardware profile and filtered by live leases."""
    profile = load_compute_profile(profile_path)
    broker = get_broker_state(conn, lan_compute_dir=lan_compute_dir, profile_path=profile_path, force_enabled=True)
    pools = broker["resource_pools"]
    dcpu = pools["desktop_cpu"]
    dgpu = pools["desktop_gpu"]
    rem = pools["remote_cpu"]
    hpc = pools["hpc_cluster"]
    hpc_parts = {p["name"]: p for p in hpc["partitions"]}
    hpc_free_quota = max(0, int(hpc["quota_soft_mb"]) - int(hpc["quota_used_mb"]))
    l3_thresh = profile["desktop_cpu"]["l3_warn_threshold"]
    rem_rec_max = int(rem["recommended_max_cores"])

    wtype = str(workload_type or "long_single_thread").strip().lower()
    if needs_gpu:
        wtype = "gpu_mlip"
    if wtype not in VALID_WORKLOAD_TYPES:
        wtype = "long_single_thread"

    est_h = float(estimated_hours) if estimated_hours is not None else None
    tasks_n = max(1, int(parallel_tasks)) if parallel_tasks is not None else None

    def _make_hpc_option(part_name: str, suggested_cores: int, reason: str, caveats: list[str]) -> dict[str, Any]:
        p = hpc_parts[part_name]
        avail = p["free_jobs"] > 0 and hpc_free_quota >= 256
        eff_caveats = list(caveats)
        if p["free_jobs"] <= 0:
            eff_caveats.insert(0, f"当前 {part_name} 分区并发槽已满（{p['used_jobs']}/{p['max_jobs']}），需等待释放或切换备选。")
        if hpc_free_quota < 256:
            eff_caveats.insert(0, f"HPC 软配额剩余仅 {hpc_free_quota} MB，请先清理并回传旧结果。")
        return {
            "target": "hpc_cluster",
            "label": f"{hpc['label']} · {part_name} ({p['nodes']})",
            "hpc_partition": part_name,
            "suggested_cores": min(int(p["max_cores_per_job"]), max(1, suggested_cores)),
            "suggested_p_cores": [],
            "affinity_mask_hex": "",
            "max_hours": p["max_hours"],
            "available_now": avail,
            "reason": reason,
            "caveats": eff_caveats,
        }

    def _make_desktop_cpu_option(req_cores: int, reason: str, caveats: list[str]) -> dict[str, Any]:
        free_ids = list(dcpu["free_core_ids"])
        pick = free_ids[: min(len(free_ids), max(1, req_cores))]
        avail = len(pick) > 0
        eff_caveats = list(caveats)
        if not avail:
            eff_caveats.insert(0, f"本机 {dcpu['total_p_cores']} 个计算核已全部占用，当前无空闲核心。")
        elif dcpu["used_p_cores"] + len(pick) > l3_thresh:
            eff_caveats.append(
                f"本机已占用 {dcpu['used_p_cores']}/{dcpu['total_p_cores']} 核，再分配 {len(pick)} 核将超过 {l3_thresh} 核缓存隔离阈值。"
            )
        return {
            "target": "desktop_cpu",
            "label": f"{dcpu['label']} 空闲核 ({', '.join(pick) if pick else '无空闲'})",
            "hpc_partition": None,
            "suggested_cores": len(pick),
            "suggested_p_cores": pick,
            "affinity_mask_hex": combine_p_core_mask_hex(pick, profile=profile),
            "max_hours": None,
            "available_now": avail,
            "reason": reason,
            "caveats": eff_caveats,
        }

    def _make_remote_option(req_cores: int, reason: str, caveats: list[str]) -> dict[str, Any]:
        safe_free = max(0, min(rem["free_cores"], max(0, rem_rec_max - rem["used_cores"]) or rem["free_cores"]))
        pick_n = min(max(1, req_cores), safe_free) if safe_free > 0 else 0
        avail = pick_n > 0 and not rem["thermal_warning"]
        eff_caveats = list(caveats)
        if rem["free_cores"] <= 0:
            eff_caveats.insert(0, f"{rem['label']} {rem['total_cores']} 核已全部分配。")
        elif rem["thermal_warning"]:
            eff_caveats.insert(0, f"{rem['label']} 实时温度 {rem['cpu_temp_c']} °C 偏高，建议先降温。")
        return {
            "target": "remote_cpu",
            "label": f"{rem['label']} ({pick_n} 核，当前空闲 {rem['free_cores']}/{rem['total_cores']})",
            "hpc_partition": None,
            "suggested_cores": pick_n,
            "suggested_p_cores": [],
            "affinity_mask_hex": "",
            "max_hours": None,
            "available_now": avail,
            "reason": reason,
            "caveats": eff_caveats,
        }

    def _make_gpu_option(reason: str, caveats: list[str]) -> dict[str, Any]:
        avail = dgpu["status"] == "free"
        eff_caveats = list(caveats)
        if not avail:
            eff_caveats.insert(
                0,
                f"{dgpu['gpu_model']} 当前已被作业 {dgpu['locked_by_job_id']} ({dgpu['locked_by_title']}) 锁定，请等待释放以防显存 OOM。",
            )
        vram_tag = f" ({dgpu['vram_gb']} GB VRAM)" if dgpu["vram_gb"] > 0 else ""
        return {
            "target": "desktop_gpu",
            "label": f"{dgpu['label']} · {dgpu['gpu_model']}{vram_tag}",
            "hpc_partition": None,
            "suggested_cores": 1,
            "suggested_p_cores": [],
            "affinity_mask_hex": "",
            "max_hours": None,
            "available_now": avail,
            "reason": reason,
            "caveats": eff_caveats,
        }

    wide_part = _pick_hpc_partition(hpc_parts, "wide")
    med_short_part = _pick_hpc_partition(hpc_parts, "medium_short")
    med_long_part = _pick_hpc_partition(hpc_parts, "medium_long")

    alternatives: list[dict[str, Any]] = []

    if wtype == "batch_short_sweep":
        max_w = int(hpc_parts[wide_part]["max_cores_per_job"])
        n_way = min(max_w, tasks_n or min(64, max_w))
        caveats = [
            f"请确保批脚本墙钟时间在分区 {wide_part} 上限 ({hpc_parts[wide_part]['max_hours']:g} h) 内并启用断点续算。",
            "大批量中间缓存建议写入计算节点本地 /tmp，完成后再回传汇总结果。",
        ]
        if est_h is not None and est_h > float(hpc_parts[wide_part]["max_hours"]):
            caveats.append(f"预估单批耗时 {est_h:g} h 超过分区上限，建议切片提交。")
        primary = _make_hpc_option(
            wide_part,
            n_way,
            f"HPC {wide_part} 分区具备高并发吞吐能力，适合大批量短任务参数扫描。",
            caveats,
        )
        alternatives.append(
            _make_remote_option(
                min(rem_rec_max, tasks_n or 8),
                "若无需集群高并发或网络受限，远程工作节点可无短墙钟限制稳定批跑。",
                [f"建议总占用不超过 {rem_rec_max} 核以保持温度稳定。"],
            )
        )
        alternatives.append(
            _make_desktop_cpu_option(
                min(3, tasks_n or 2),
                "少量短任务可直接使用本机空闲核心，免去数据中转。",
                ["绑定空闲核心亲和性掩码，避免与已有作业碰撞。"],
            )
        )

    elif wtype == "multithreaded_short":
        rec_threads = min(40, max(16, tasks_n or 16))
        primary = _make_hpc_option(
            wide_part,
            rec_threads,
            f"HPC {wide_part} 分区适合单任务中等规模多线程加速计算（16–40 核区间通常扩展最佳）。",
            [
                "双路 NUMA 节点建议将单任务线程数限制在单插槽核心数以内，避免跨插槽通信衰减。",
                f"单作业墙钟上限 {hpc_parts[wide_part]['max_hours']:g} h。",
            ],
        )
        alternatives.append(
            _make_hpc_option(
                med_short_part,
                min(4, int(hpc_parts[med_short_part]["max_cores_per_job"])),
                f"若需要更长墙钟时间且 4 核足够，可切换至 {med_short_part} 分区。",
                [f"上限 {hpc_parts[med_short_part]['max_cores_per_job']} 核 × {hpc_parts[med_short_part]['max_hours']:g} h。"],
            )
        )
        alternatives.append(
            _make_desktop_cpu_option(
                min(l3_thresh, dcpu["free_p_cores"] or 2),
                "轻量多线程核可在本机空闲核运行，无需中转文件。",
                [f"建议本机总活跃核 <= {l3_thresh} 以避免带宽争用。"],
            )
        )

    elif wtype == "medium_1_3h":
        req_c = min(int(hpc_parts[med_short_part]["max_cores_per_job"]), tasks_n or 4)
        primary = _make_hpc_option(
            med_short_part,
            req_c,
            f"HPC {med_short_part} 分区覆盖 1–3 h 常规多核计算任务。",
            [f"上限 {hpc_parts[med_short_part]['max_cores_per_job']} 核 × {hpc_parts[med_short_part]['max_hours']:g} h，结束后及时清理远端目录。"],
        )
        if med_long_part != med_short_part:
            alternatives.append(
                _make_hpc_option(
                    med_long_part,
                    req_c,
                    f"若 {med_short_part} 槽位已满或需留时间余量，可使用 {med_long_part}（最长 {hpc_parts[med_long_part]['max_hours']:g} h）。",
                    [],
                )
            )
        alternatives.append(
            _make_remote_option(
                min(8, tasks_n or 4),
                "远程工作节点无 3 h 墙钟上限与配额约束。",
                [],
            )
        )

    elif wtype == "medium_3_6h":
        req_c = min(int(hpc_parts[med_long_part]["max_cores_per_job"]), tasks_n or 4)
        primary = _make_hpc_option(
            med_long_part,
            req_c,
            f"{med_long_part} 分区提供集群最长的 {hpc_parts[med_long_part]['max_hours']:g} h 墙钟时间。",
            ["若预估接近墙钟上限，请内置定期检查点或改派本机 / 远程工作节点。"],
        )
        alternatives.append(
            _make_remote_option(
                min(8, tasks_n or 4),
                "若耗时可能超过集群墙钟上限，远程工作节点无强制超时终止风险。",
                [f"建议总分配 <= {rem_rec_max} 核。"],
            )
        )
        alternatives.append(
            _make_desktop_cpu_option(
                min(2, tasks_n or 2),
                "本机空闲核心适合对单核频率敏感的中长任务。",
                [f"注意避开已占用核心，重负载总核数尽量 <= {l3_thresh}。"],
            )
        )

    elif wtype == "gpu_mlip":
        primary = _make_gpu_option(
            f"本机 {dgpu['gpu_model']} 提供独占 GPU 加速环境，适合深度势能/机器学习推理与训练任务。",
            [
                "通过 compute-claim --target desktop_gpu 申请独占锁，防止多会话并发显存 OOM。",
            ],
        )
        alternatives.append(
            _make_hpc_option(
                wide_part,
                16,
                "纯 CPU 后处理、几何预筛或非 GPU 批扫参可分流至 HPC CPU 分区。",
                ["仅适用于 CPU 可替代阶段。"],
            )
        )

    else:  # long_single_thread
        req_c = min(max(1, tasks_n or 1), l3_thresh)
        desktop_opt = _make_desktop_cpu_option(
            min(req_c, max(1, dcpu["free_p_cores"])),
            "长单线程轨迹（> 6 h）需要高单核频率且不受集群墙钟上限中断，优先使用本机空闲核心。",
            ["通过 compute-claim 获取精确核心亲和性掩码，避免与已有作业碰撞。"],
        )
        remote_opt = _make_remote_option(
            min(req_c, rem_rec_max),
            "远程工作节点可分担长单线程轨迹，降低本机缓存与内存带宽争用。",
            [f"建议总核心占用控制在 {rem_rec_max} 核以内。"],
        )
        if desktop_opt["available_now"] and dcpu["used_p_cores"] < l3_thresh:
            primary = desktop_opt
            alternatives.append(remote_opt)
        elif remote_opt["available_now"]:
            primary = remote_opt
            alternatives.append(desktop_opt)
        else:
            primary = desktop_opt
            alternatives.append(remote_opt)
        alternatives.append(
            _make_hpc_option(
                med_long_part,
                min(4, req_c),
                f"若任务支持按检查点切片续算，也可使用 HPC {med_long_part} 分区。",
                [f"每次切片须小于 {hpc_parts[med_long_part]['max_hours']:g} h。"],
            )
        )

    return {
        "ok": True,
        "workload_type": wtype,
        "estimated_hours": est_h,
        "parallel_tasks": tasks_n,
        "needs_gpu": bool(needs_gpu),
        "primary": primary,
        "alternatives": alternatives,
        "live_availability": {
            "desktop_free_p_cores": dcpu["free_core_ids"],
            "desktop_used_p_cores": dcpu["used_p_cores"],
            "desktop_gpu_free": dgpu["status"] == "free",
            "remote_free_cores": rem["free_cores"],
            "remote_temp_c": rem["cpu_temp_c"],
            "hpc_free_partitions": [p["name"] for p in hpc["partitions"] if p["free_jobs"] > 0],
            "hpc_free_quota_mb": hpc_free_quota,
        },
    }


# ---------------------------------------------------------------------------
# Deterministic Zero-Token Blocking Watchdog (`watch_compute_job`)
# ---------------------------------------------------------------------------


def _inspect_progress_file(path_str: str) -> dict[str, Any] | None:
    if not path_str or not str(path_str).strip():
        return None
    pf = Path(str(path_str).strip())
    if not pf.exists() or not pf.is_file():
        return None
    data = _read_json_safe(pf)
    if not isinstance(data, dict):
        return None

    status = str(data.get("status") or "").strip().lower()
    err_str = str(data.get("error") or "").strip()

    pct_raw = data.get("pctEst")
    if pct_raw is None:
        pct_raw = data.get("pct")
    if pct_raw is None:
        pct_raw = data.get("progress_pct")
    pct_val = float(pct_raw) if isinstance(pct_raw, (int, float)) else None

    done = data.get("done")
    total = data.get("total")
    elapsed_s = data.get("elapsed_s") if data.get("elapsed_s") is not None else data.get("elapsedS")
    if pct_val is None and isinstance(done, (int, float)) and isinstance(total, (int, float)) and float(total) > 0:
        pct_val = (float(done) / float(total)) * 100.0

    eta_raw = data.get("etaHours")
    if eta_raw is None:
        eta_raw = data.get("eta_hours")
    eta_val = float(eta_raw) if isinstance(eta_raw, (int, float)) else None
    if (
        eta_val is None
        and isinstance(elapsed_s, (int, float))
        and isinstance(done, (int, float))
        and isinstance(total, (int, float))
        and float(done) > 0
        and float(total) > float(done)
    ):
        eta_val = (float(elapsed_s) * (float(total) - float(done)) / float(done)) / 3600.0

    slow_task = str(data.get("task") or data.get("slow_task") or data.get("label") or data.get("key") or "").strip()
    return {
        "source": str(pf),
        "status": status,
        "error": err_str,
        "pct": round(pct_val, 2) if pct_val is not None else None,
        "eta_hours": round(eta_val, 2) if eta_val is not None else None,
        "done": done,
        "total": total,
        "elapsed_s": elapsed_s,
        "slow_task": slow_task or None,
        "raw": data,
    }


def watch_compute_job(
    db_path: Path | str | None,
    job_id: str,
    *,
    budget_hours: float | None = None,
    max_eta_multiplier: float | None = None,
    progress_file: str | None = None,
    poll_s: float = 3.0,
    timeout_s: float = 3600.0,
    lan_compute_dir: Path | None = None,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Zero-token blocking watchdog polling DB + progress JSON + lan-compute telemetry + local PID."""
    profile = load_compute_profile(profile_path)
    resolved_db = Path(db_path) if db_path else DEFAULT_DB_PATH
    eff_poll = max(0.1, min(float(poll_s or 3.0), 60.0))
    eff_timeout = max(0.2, float(timeout_s or 3600.0))
    t0 = time.monotonic()

    while True:
        elapsed = round(time.monotonic() - t0, 2)
        conn = get_connection(resolved_db, read_only=False)
        try:
            snapshot = sync_broker_state(conn, lan_compute_dir=lan_compute_dir, profile_path=profile_path)
            jrow = conn.execute(
                """
                SELECT j.*, p.name AS project_name, p.short_label AS project_short_label
                FROM compute_jobs j
                LEFT JOIN projects p ON p.id = j.project_id
                WHERE j.job_id = ?;
                """,
                (job_id,),
            ).fetchone()
            lrows = conn.execute(
                """
                SELECT l.*, j.title AS job_title, j.session_id, j.session_uri
                FROM compute_leases l
                JOIN compute_jobs j ON j.job_id = l.job_id
                WHERE l.job_id = ? AND l.status = 'active';
                """,
                (job_id,),
            ).fetchall()
            ser_job = (
                _serialize_job_row(jrow, [_serialize_lease_row(lr, profile) for lr in lrows], profile)
                if jrow is not None
                else None
            )

            eff_budget = (
                float(budget_hours)
                if budget_hours is not None
                else (ser_job["budget_hours"] if ser_job else None)
            )
            eff_mult = max(
                1.0,
                float(
                    max_eta_multiplier
                    if max_eta_multiplier is not None
                    else (ser_job["max_eta_multiplier"] if ser_job else 2.0)
                ),
            )
            threshold_h = round(eff_budget * eff_mult, 2) if (eff_budget and eff_budget > 0) else None
            eff_pf = str(progress_file or (ser_job["progress_file"] if ser_job else "") or "").strip()

            pf_info = _inspect_progress_file(eff_pf) if eff_pf else None
            if pf_info is not None:
                if ser_job is not None and ser_job["status"] == "running" and not ser_job["managed_externally"]:
                    if pf_info["pct"] is not None or pf_info["eta_hours"] is not None:
                        conn.execute(
                            "UPDATE compute_jobs SET pct = COALESCE(?, pct), eta_hours = COALESCE(?, eta_hours), heartbeat_at = ?, updated_at = ? WHERE job_id = ?;",
                            (pf_info["pct"], pf_info["eta_hours"], utc_now_iso(), utc_now_iso(), job_id),
                        )
                        conn.commit()
                if pf_info["status"] in ("completed", "done", "succeeded", "success"):
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "completed",
                        "elapsed_s": elapsed,
                        "pct": pf_info["pct"] if pf_info["pct"] is not None else 100.0,
                        "eta_hours": 0.0,
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": pf_info["slow_task"],
                        "source": pf_info["source"],
                        "message": f"作业 {job_id} 已完成（progress file 状态: {pf_info['status']}）。",
                        "action_hint": f"请调用 compute-release {job_id} --status completed 释放硬件租约，并向主会话汇总结果。",
                        "job": ser_job,
                    }
                if pf_info["status"] in ("failed", "error", "crashed") or pf_info["error"]:
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "error",
                        "elapsed_s": elapsed,
                        "pct": pf_info["pct"],
                        "eta_hours": pf_info["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": pf_info["slow_task"],
                        "source": pf_info["source"],
                        "error": pf_info["error"] or f"progress file reported status={pf_info['status']}",
                        "message": f"作业 {job_id} 执行异常：{pf_info['error'] or pf_info['status']}。",
                        "action_hint": f"请先检查日志并调用 compute-release {job_id} --status failed 释放租约，随后反馈主会话修复代码。",
                        "job": ser_job,
                    }
                if pf_info["status"] in ("cancelled", "canceled", "aborted"):
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "cancelled",
                        "elapsed_s": elapsed,
                        "pct": pf_info["pct"],
                        "eta_hours": pf_info["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": pf_info["slow_task"],
                        "source": pf_info["source"],
                        "message": f"作业 {job_id} 已取消（{pf_info['status']}）。",
                        "action_hint": f"请确认 compute-release {job_id} --status cancelled 已释放所有租约。",
                        "job": ser_job,
                    }
                if threshold_h is not None and pf_info["eta_hours"] is not None and pf_info["eta_hours"] > threshold_h:
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "eta_overrun",
                        "elapsed_s": elapsed,
                        "pct": pf_info["pct"],
                        "eta_hours": pf_info["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": pf_info["slow_task"] or job_id,
                        "source": pf_info["source"],
                        "message": (
                            f"预计剩余耗时 {pf_info['eta_hours']:.2f} h 已超过预算阈值 {threshold_h:.2f} h"
                            f"（预算 {eff_budget:.2f} h × {eff_mult:.1f}，当前进度 {pf_info['pct'] if pf_info['pct'] is not None else '未知'}%）。"
                        ),
                        "action_hint": "请立即向主会话回报实测进度、瓶颈任务与 ETA，协商算法优化、参数拆分或平台迁移方案。",
                        "job": ser_job,
                    }

            if ser_job is None:
                if not eff_pf:
                    return {
                        "ok": False,
                        "job_id": job_id,
                        "wakeup": "error",
                        "elapsed_s": elapsed,
                        "pct": None,
                        "eta_hours": None,
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": None,
                        "message": f"未在 compute_jobs 中找到作业 {job_id}，且未指定 progress_file。",
                        "action_hint": "请核对 job_id 或先通过 compute-claim 注册作业。",
                        "job": None,
                    }
            else:
                jst = ser_job["status"]
                if jst == "completed":
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "completed",
                        "elapsed_s": elapsed,
                        "pct": ser_job["pct"] if ser_job["pct"] is not None else 100.0,
                        "eta_hours": 0.0,
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": None,
                        "message": ser_job["message"] or f"作业 {job_id} 已完成。",
                        "action_hint": "租约已释放，可向主会话汇报最终结果与产物路径。",
                        "job": ser_job,
                    }
                if jst in ("failed", "expired"):
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "error",
                        "elapsed_s": elapsed,
                        "pct": ser_job["pct"],
                        "eta_hours": ser_job["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": None,
                        "message": ser_job["message"] or f"作业 {job_id} 状态变为 {jst}。",
                        "action_hint": "请检查错误日志并向主会话回报故障原因。",
                        "job": ser_job,
                    }
                if jst == "cancelled":
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "cancelled",
                        "elapsed_s": elapsed,
                        "pct": ser_job["pct"],
                        "eta_hours": ser_job["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": None,
                        "message": ser_job["message"] or f"作业 {job_id} 已取消。",
                        "action_hint": "租约已释放。",
                        "job": ser_job,
                    }

                if ser_job["origin"] == "lan_compute" and threshold_h is not None:
                    tele = snapshot.get("telemetry") or {}
                    live_tasks = tele.get("liveTasks") if isinstance(tele.get("liveTasks"), list) else []
                    worst: dict[str, Any] | None = None
                    for t in live_tasks:
                        if isinstance(t, dict) and isinstance(t.get("etaHours"), (int, float)):
                            if float(t["etaHours"]) > threshold_h:
                                if worst is None or float(t["etaHours"]) > float(worst["etaHours"]):
                                    worst = t
                    if worst is not None:
                        w_eta = round(float(worst["etaHours"]), 2)
                        w_pct = round(float(worst.get("pctEst") or 0.0), 2)
                        w_key = str(worst.get("label") or worst.get("key") or "")
                        return {
                            "ok": True,
                            "job_id": job_id,
                            "wakeup": "eta_overrun",
                            "elapsed_s": elapsed,
                            "pct": w_pct,
                            "eta_hours": w_eta,
                            "budget_hours": eff_budget,
                            "threshold_hours": threshold_h,
                            "slow_task": {
                                "key": w_key,
                                "host": str(worst.get("host") or ""),
                                "worker": str(worst.get("worker") or ""),
                                "pct_est": w_pct,
                                "eta_hours": w_eta,
                            },
                            "message": (
                                f"任务 {w_key} 在 {worst.get('host')} 上预计仍需 {w_eta:.2f} h"
                                f"（已完成 {w_pct:.2f}%），超过预算阈值 {threshold_h:.2f} h。"
                            ),
                            "action_hint": "请携带最慢任务进度、速率与检查点日志返回主会话评估算法加速方案。",
                            "job": ser_job,
                        }

                if (
                    threshold_h is not None
                    and ser_job["eta_hours"] is not None
                    and float(ser_job["eta_hours"]) > threshold_h
                ):
                    return {
                        "ok": True,
                        "job_id": job_id,
                        "wakeup": "eta_overrun",
                        "elapsed_s": elapsed,
                        "pct": ser_job["pct"],
                        "eta_hours": ser_job["eta_hours"],
                        "budget_hours": eff_budget,
                        "threshold_hours": threshold_h,
                        "slow_task": job_id,
                        "message": (
                            f"作业 {job_id} 上报预计耗时 {ser_job['eta_hours']:.2f} h "
                            f"超过预算阈值 {threshold_h:.2f} h。"
                        ),
                        "action_hint": "请返回主会话评估算法优化或拆分方案。",
                        "job": ser_job,
                    }
        finally:
            conn.close()

        rem_s = eff_timeout - (time.monotonic() - t0)
        if rem_s <= 0:
            return {
                "ok": True,
                "job_id": job_id,
                "wakeup": "timeout",
                "elapsed_s": round(time.monotonic() - t0, 2),
                "pct": ser_job["pct"] if ser_job else None,
                "eta_hours": ser_job["eta_hours"] if ser_job else None,
                "budget_hours": eff_budget,
                "threshold_hours": threshold_h,
                "slow_task": None,
                "message": f"监控等待已达超时上限 ({eff_timeout:g} s)，作业仍在运行中。",
                "action_hint": "如需继续监控，可重新执行 compute-watch 续等。",
                "job": ser_job,
            }

        time.sleep(min(eff_poll, rem_s))
