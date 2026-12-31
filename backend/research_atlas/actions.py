"""Allowlisted local OS/IDE/agent launcher, public settings manager, and DeepSeek live tester."""

from __future__ import annotations

import base64
import io
import json
import ctypes
import os
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from . import config as _cfg
from .config import (
    ANTIGRAVITY_CLI_HOME,
    ANTIGRAVITY_HOME,
    CODEX_HOME,
    DEFAULT_CORPUS_ROOT,
    DEFAULT_DB_PATH,
    GUIDES_DIR,
    REPO_ROOT,
    ZOTERO_HOME,
    get_atlas_home,
    get_deepseek_api_key,
    get_siliconflow_api_key_with_source,
    has_deepseek_api_key,
    is_path_under_roots,
    is_privacy_excluded,
    load_settings,
    mask_api_key,
    save_settings,
    set_deepseek_api_key,
    set_siliconflow_api_key,
    strip_win_extended_prefix,
)

_RE_SAFE_ID = re.compile(r"^[A-Za-z0-9_\-]{4,128}$")
_RE_ZOTERO_KEY = re.compile(r"^[A-Za-z0-9]{4,32}$")


# ---------------------------------------------------------------------------
# Public Settings Management (zero secret exposure)
# ---------------------------------------------------------------------------


def get_public_settings() -> dict[str, Any]:
    """Return `SettingsPublicResponse` (never returns raw API keys)."""
    s = load_settings()
    key = get_deepseek_api_key()
    sf_key, sf_src = get_siliconflow_api_key_with_source()
    if "optional_modules" in s and isinstance(s["optional_modules"], dict):
        opt_modules = dict(s["optional_modules"])
    else:
        opt_modules = dict(getattr(_cfg, "DEFAULT_OPTIONAL_MODULES", {
            "mineru": False,
            "zotero": False,
            "deepseek": False,
            "compute_ops": False,
            "fastembed": False,
            "libreoffice": False,
        }))
    ws_groups = (
        s.get("workspace_groups")
        if isinstance(s.get("workspace_groups"), dict)
        else dict(getattr(_cfg, "DEFAULT_WORKSPACE_GROUPS", {"mode": "unified", "active_group_id": "all", "groups": []}))
    )
    return {
        "deepseek_base_url": str(s["deepseek_base_url"]),
        "deepseek_model": str(s["deepseek_model"]),
        "deepseek_timeout_s": float(s["deepseek_timeout_s"]),
        "deepseek_key_configured": bool(key),
        "deepseek_key_masked": mask_api_key(key),
        "offline_mode": bool(s["offline_mode"]),
        "enable_ocr": bool(s["enable_ocr"]),
        "enable_embeddings": bool(s["enable_embeddings"]),
        "enable_everything_fallback": bool(s["enable_everything_fallback"]),
        "embedding_model": str(s["embedding_model"]),
        "embedding_dim": int(s["embedding_dim"]),
        "theme": "dark" if str(s.get("theme", "light")).lower() == "dark" else "light",
        "optional_modules": opt_modules,
        "workspace_groups": ws_groups,
        "onboarding_completed": bool(s.get("onboarding_completed", False)),
        # Paper Library settings
        "paper_zotero_home": str(s.get("paper_zotero_home") or ZOTERO_HOME),
        "paper_parser": str(s.get("paper_parser") or "auto"),
        "paper_mineru_tier": str(s.get("paper_mineru_tier") or "standard"),
        "siliconflow_base_url": str(s.get("siliconflow_base_url") or "https://api.siliconflow.cn/v1"),
        "siliconflow_key_configured": bool(sf_key),
        "siliconflow_key_masked": mask_api_key(sf_key),
        "siliconflow_key_source": sf_src,
        "paper_embedding_model": str(s.get("paper_embedding_model") or "Qwen/Qwen3-Embedding-8B"),
        "paper_rerank_model": str(s.get("paper_rerank_model") or "Qwen/Qwen3-Reranker-0.6B"),
        "paper_enable_rerank": bool(s.get("paper_enable_rerank", True)),
        "paper_vsearch_max_per_paper": int(s.get("paper_vsearch_max_per_paper", 2)),
        "paper_vsearch_include_refs": bool(s.get("paper_vsearch_include_refs", False)),
        "paper_figures_include_mineru_parse": bool(s.get("paper_figures_include_mineru_parse", False)),
    }


def update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """Persist settings and optional DeepSeek / SiliconFlow keys safely, returning `SettingsPublicResponse`."""
    if updates.get("clear_deepseek_key"):
        set_deepseek_api_key(None)
    elif updates.get("deepseek_api_key") is not None:
        raw_key = str(updates["deepseek_api_key"]).strip()
        if raw_key:
            set_deepseek_api_key(raw_key)

    if updates.get("clear_siliconflow_key"):
        set_siliconflow_api_key(None)
    elif updates.get("siliconflow_api_key") is not None:
        raw_sf = str(updates["siliconflow_api_key"]).strip()
        if raw_sf:
            set_siliconflow_api_key(raw_sf)

    non_secret_keys = (
        "deepseek_base_url",
        "deepseek_model",
        "deepseek_timeout_s",
        "offline_mode",
        "enable_ocr",
        "enable_embeddings",
        "enable_everything_fallback",
        "theme",
        "optional_modules",
        "workspace_groups",
        "onboarding_completed",
        "paper_zotero_home",
        "paper_parser",
        "paper_mineru_tier",
        "siliconflow_base_url",
        "paper_embedding_model",
        "paper_rerank_model",
        "paper_enable_rerank",
        "paper_vsearch_max_per_paper",
        "paper_vsearch_include_refs",
        "paper_figures_include_mineru_parse",
    )
    filtered = {k: updates[k] for k in non_secret_keys if k in updates and updates[k] is not None}
    if "paper_vsearch_max_per_paper" in filtered:
        try:
            filtered["paper_vsearch_max_per_paper"] = max(0, min(10, int(filtered["paper_vsearch_max_per_paper"])))
        except Exception:
            filtered.pop("paper_vsearch_max_per_paper", None)
    if "paper_parser" in filtered and str(filtered["paper_parser"]) not in ("auto", "pymupdf", "mineru"):
        filtered["paper_parser"] = "auto"
    if "paper_mineru_tier" in filtered and str(filtered["paper_mineru_tier"]) not in ("basic", "standard", "advanced"):
        filtered["paper_mineru_tier"] = "standard"
    if filtered:
        save_settings(filtered)
    return get_public_settings()


def test_siliconflow(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    embedding_model: str | None = None,
) -> dict[str, Any]:
    """Send a minimal bounded embedding ping to SiliconFlow (never echoes secrets)."""
    t0 = time.perf_counter()
    s = load_settings()
    resolved_model = (embedding_model or str(s.get("paper_embedding_model") or "Qwen/Qwen3-Embedding-8B")).strip()
    resolved_base = (base_url or str(s.get("siliconflow_base_url") or "https://api.siliconflow.cn/v1")).strip().rstrip("/")
    stored_key, _ = get_siliconflow_api_key_with_source()
    resolved_key = (api_key or "").strip() or stored_key

    if not resolved_key:
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": "未配置 SiliconFlow API 密钥（可在下方填入或设置环境变量 SILICONFLOW_API_KEY）。",
        }

    if bool(s.get("offline_mode", False)) and not api_key:
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": "离线模式已开启，请关闭离线模式后再测试 SiliconFlow 连接。",
        }

    try:
        payload = json.dumps(
            {"model": resolved_model, "input": ["test"], "encoding_format": "float"}
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{resolved_base}/embeddings",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {resolved_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        emb = (data.get("data") or [{}])[0].get("embedding") or []
        return {
            "ok": len(emb) > 0,
            "model": resolved_model,
            "vector_dim": len(emb),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": None if len(emb) > 0 else "接口返回空向量",
        }
    except Exception as exc:
        err_msg = str(exc)
        if resolved_key and resolved_key in err_msg:
            err_msg = err_msg.replace(resolved_key, "***")
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"{type(exc).__name__}: {err_msg[:220]}",
        }


def test_deepseek(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Send a minimal bounded ping to DeepSeek and return `DeepSeekTestResponse`."""
    t0 = time.perf_counter()
    s = load_settings()
    resolved_model = (model or str(s.get("deepseek_model") or "deepseek-flash")).strip()
    resolved_base = (base_url or str(s.get("deepseek_base_url") or "https://api.deepseek.com")).strip()
    resolved_key = (api_key or "").strip() or get_deepseek_api_key()

    if not resolved_key:
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": "No DeepSeek API key configured (set DEEPSEEK_API_KEY or save key in Settings).",
        }

    if bool(s.get("offline_mode", False)) and not api_key:
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": "Offline mode is enabled; disable offline_mode to test live DeepSeek API.",
        }

    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=resolved_key,
            base_url=resolved_base,
            timeout=min(float(s.get("deepseek_timeout_s") or 20.0), 15.0),
        )
        resp = client.chat.completions.create(
            model=resolved_model,
            messages=[{"role": "user", "content": "Reply with exactly: OK"}],
            max_tokens=16,
            temperature=0.0,
        )
        reply = (resp.choices[0].message.content or "").strip()[:120]
        return {
            "ok": True,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "reply_preview": reply or "OK",
        }
    except Exception as exc:
        # Never leak resolved_key in exception message
        err_msg = str(exc)
        if resolved_key and resolved_key in err_msg:
            err_msg = err_msg.replace(resolved_key, "***")
        return {
            "ok": False,
            "model": resolved_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"{type(exc).__name__}: {err_msg[:220]}",
        }


# ---------------------------------------------------------------------------
# Allowlisted OS / IDE / Agent Launcher (`POST /api/actions/open`)
# ---------------------------------------------------------------------------


def _collect_allowed_roots(conn: sqlite3.Connection | None) -> list[Path]:
    roots: list[Path] = [
        DEFAULT_CORPUS_ROOT,
        ANTIGRAVITY_HOME,
        ANTIGRAVITY_CLI_HOME,
        CODEX_HOME,
        ZOTERO_HOME,
        GUIDES_DIR,
    ]
    if conn is not None:
        try:
            for r in conn.execute("SELECT root_path FROM workspaces WHERE enabled = 1;").fetchall():
                rp = str(r["root_path"] or "").strip()
                if rp:
                    roots.append(Path(rp))
        except Exception:
            pass
    return roots


def _validate_target_path(conn: sqlite3.Connection | None, raw_path: str | None) -> tuple[Path | None, str | None]:
    if not raw_path or not str(raw_path).strip():
        return None, "Missing required `path` parameter."
    clean_p = strip_win_extended_prefix(str(raw_path).strip())
    excluded, reason = is_privacy_excluded(clean_p)
    if excluded:
        return None, f"Path blocked by privacy policy ({reason})."
    allowed = _collect_allowed_roots(conn)
    cand_path = Path(clean_p)
    if not cand_path.is_absolute():
        rel_norm = clean_p.lstrip("/\\")
        matched_rel: Path | None = None
        for root in allowed:
            probe = root / rel_norm
            if probe.exists():
                matched_rel = probe
                break
        if matched_rel is None:
            matched_rel = DEFAULT_CORPUS_ROOT / rel_norm
        clean_p = str(matched_rel)
        excluded2, reason2 = is_privacy_excluded(clean_p)
        if excluded2:
            return None, f"Path blocked by privacy policy ({reason2})."
    if not is_path_under_roots(clean_p, allowed):
        return None, "Path is outside all enabled Research Atlas workspace roots."
    resolved = Path(clean_p).resolve(strict=False)
    return resolved, None


def _open_in_windows_explorer(target_path: Path, *, select_file: bool) -> None:
    """Open Windows Explorer at exact folder/file via native SHOpenFolderAndSelectItems (zero quoting/comma bugs!)."""
    win_path = os.path.normpath(str(target_path.resolve(strict=False)))
    if not select_file:
        try:
            os.startfile(win_path)  # type: ignore[attr-defined]
            return
        except Exception:
            subprocess.Popen(f'explorer.exe "{win_path}"', shell=False)
            return

    # Native Win32 Shell API avoids explorer.exe's broken `"/select,C:\path with spaces"` parser (which opens Documents!)
    # and also handles commas in directory names (e.g. `Projects\Lab, Data`).
    try:
        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        co_hr = int(ole32.CoInitialize(None))
        try:
            shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
            shell32.ILCreateFromPathW.restype = ctypes.c_void_p
            shell32.SHOpenFolderAndSelectItems.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_ulong,
            ]
            shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
            shell32.ILFree.argtypes = [ctypes.c_void_p]
            shell32.ILFree.restype = None

            pidl = shell32.ILCreateFromPathW(win_path)
            if pidl:
                try:
                    hr = int(shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0))
                    if hr >= 0:
                        return
                finally:
                    shell32.ILFree(pidl)
        finally:
            if co_hr in (0, 1):
                ole32.CoUninitialize()
    except Exception:
        pass

    # Verbatim string command line keeps `/select,` unquoted so CreateProcessW passes `/select,"C:\..."` intact
    subprocess.Popen(f'explorer.exe /select,"{win_path}"', shell=False)


def _extract_native_session_id(session_id: str | None) -> tuple[str | None, str | None]:
    if not session_id or not str(session_id).strip():
        return None, "Missing required `session_id` parameter."
    raw = str(session_id).strip()
    if ":" in raw:
        _, raw = raw.split(":", 1)
    if not _RE_SAFE_ID.match(raw):
        return None, "Invalid session_id format."
    return raw, None


def _start_uri_or_path(target: str) -> None:
    if os.name == "nt":
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target], shell=False)


def _find_edge_or_acrobat() -> tuple[str | None, str]:
    """Locate Microsoft Edge (for reliable `file:///...#page=N`) or Adobe Acrobat on Windows."""
    edge_candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge.exe") or "",
    ]
    for ec in edge_candidates:
        if ec and Path(ec).is_file():
            return str(ec), "edge"
    acro_candidates = [
        r"C:\Program Files\Adobe\Acrobat DC\Acrobat\Acrobat.exe",
        r"C:\Program Files (x86)\Adobe\Acrobat Reader DC\Reader\AcroRd32.exe",
        shutil.which("Acrobat.exe") or "",
        shutil.which("AcroRd32.exe") or "",
    ]
    for ac in acro_candidates:
        if ac and Path(ac).is_file():
            return str(ac), "acrobat"
    return None, "default"


def _find_vscode_bin() -> str | None:
    cand = shutil.which("code.cmd") or shutil.which("code")
    if cand:
        return cand
    local_app = os.environ.get("LOCALAPPDATA") or ""
    for p_str in (
        os.path.join(local_app, "Programs", "Microsoft VS Code", "bin", "code.cmd"),
        r"C:\Program Files\Microsoft VS Code\bin\code.cmd",
    ):
        if p_str and Path(p_str).is_file():
            return p_str
    return None


def _launch_office_com_at_page(
    target_path: Path,
    *,
    app_kind: str,
    page_no: int,
    sheet_name: str | None = None,
) -> None:
    """Detached, injection-free PowerShell COM launcher using environment variables (`shell=False`)."""
    ps_bin = shutil.which("powershell.exe") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    if not Path(ps_bin).is_file():
        _start_uri_or_path(str(target_path))
        return

    if app_kind == "ppt":
        ps_script = (
            "try { "
            "$app = New-Object -ComObject PowerPoint.Application; "
            "$app.Visible = -1; "
            "$pres = $app.Presentations.Open($env:ATLAS_OPEN_PATH, $false, $false, $true); "
            "$n = [Math]::Max(1, [Math]::Min([int]$env:ATLAS_OPEN_PAGE, $pres.Slides.Count)); "
            "$pres.Windows.Item(1).View.GotoSlide($n) "
            "} catch { Start-Process -FilePath $env:ATLAS_OPEN_PATH }"
        )
    elif app_kind == "excel":
        ps_script = (
            "try { "
            "$app = New-Object -ComObject Excel.Application; "
            "$app.Visible = $true; "
            "$wb = $app.Workbooks.Open($env:ATLAS_OPEN_PATH); "
            "if ($env:ATLAS_OPEN_SHEET) { $wb.Worksheets.Item($env:ATLAS_OPEN_SHEET).Activate() } "
            "else { "
            "$n = [Math]::Max(1, [Math]::Min([int]$env:ATLAS_OPEN_PAGE, $wb.Worksheets.Count)); "
            "$wb.Worksheets.Item($n).Activate() "
            "} "
            "} catch { Start-Process -FilePath $env:ATLAS_OPEN_PATH }"
        )
    else:  # word
        ps_script = (
            "try { "
            "$app = New-Object -ComObject Word.Application; "
            "$app.Visible = $true; "
            "$null = $app.Documents.Open($env:ATLAS_OPEN_PATH); "
            "$app.Selection.GoTo(1, 1, [int]$env:ATLAS_OPEN_PAGE) "
            "} catch { Start-Process -FilePath $env:ATLAS_OPEN_PATH }"
        )

    env = dict(os.environ)
    env["ATLAS_OPEN_PATH"] = str(target_path)
    env["ATLAS_OPEN_PAGE"] = str(max(1, int(page_no)))
    env["ATLAS_OPEN_SHEET"] = str(sheet_name or "").strip()

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [ps_bin, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
        shell=False,
        env=env,
        creationflags=creationflags,
    )


def execute_open_action(
    conn: sqlite3.Connection | None,
    *,
    target_kind: str,
    path: str | None = None,
    line: int | None = None,
    page: int | None = None,
    sheet: str | None = None,
    session_id: str | None = None,
    prompt: str | None = None,
    item_key: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute a strictly allowlisted OS/IDE/agent launch action (`shell=False`)."""
    kind = (target_kind or "").strip()
    has_page_or_line = bool(
        (page is not None and int(page) >= 1)
        or (line is not None and int(line) >= 1)
        or (sheet and str(sheet).strip())
    )
    if kind == "default_app" and has_page_or_line:
        kind = "open_at_page"

    if kind == "explorer_select":
        p, err = _validate_target_path(conn, path)
        if err or p is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
        if not p.exists():
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": f"Target does not exist: {p.name}", "fallback_command": None}
        win_path = os.path.normpath(str(p))
        if not dry_run and os.name == "nt":
            _open_in_windows_explorer(p, select_file=True)
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": p.as_uri(),
            "message": f"Revealed {p.name} in Explorer.",
            "fallback_command": f'explorer.exe /select,"{win_path}"',
        }

    if kind == "explorer_dir":
        p, err = _validate_target_path(conn, path)
        if err or p is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
        target_dir = p if p.is_dir() else p.parent
        if not target_dir.exists():
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": f"Directory does not exist: {target_dir}", "fallback_command": None}
        win_dir = os.path.normpath(str(target_dir))
        if not dry_run and os.name == "nt":
            _open_in_windows_explorer(target_dir, select_file=False)
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": target_dir.as_uri(),
            "message": f"Opened directory {target_dir.name} in Explorer.",
            "fallback_command": f'explorer.exe "{win_dir}"',
        }

    if kind == "default_app":
        p, err = _validate_target_path(conn, path)
        if err or p is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
        if not p.exists():
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": f"Target does not exist: {p.name}", "fallback_command": None}
        if not dry_run:
            _start_uri_or_path(str(p))
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": p.as_uri(),
            "message": f"Opened {p.name} with system default app.",
            "fallback_command": None,
        }

    if kind == "open_at_page":
        p, err = _validate_target_path(conn, path)
        if err or p is None:
            return {"ok": False, "target_kind": target_kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
        if not p.exists():
            return {"ok": False, "target_kind": target_kind, "launched_uri": None, "message": f"Target does not exist: {p.name}", "fallback_command": None}

        ext_l = p.suffix.lower()
        eff_page = max(1, int(page)) if (page is not None and int(page) >= 1) else 1
        eff_line = max(1, int(line)) if (line is not None and int(line) >= 1) else eff_page
        clean_sheet = (str(sheet).strip() if sheet else "") or None

        # 1. PDF -> Microsoft Edge `file:///...#page=N` (or Adobe Acrobat `/A page=N`)
        if ext_l == ".pdf":
            uri_page = f"{p.as_uri()}#page={eff_page}"
            viewer_bin, viewer_mode = _find_edge_or_acrobat()
            if not dry_run:
                if viewer_bin and viewer_mode == "edge" and os.name == "nt":
                    subprocess.Popen([viewer_bin, uri_page], shell=False)
                elif viewer_bin and viewer_mode == "acrobat" and os.name == "nt":
                    subprocess.Popen([viewer_bin, "/A", f"page={eff_page}", str(p)], shell=False)
                else:
                    _start_uri_or_path(str(p))
            fb_cmd = (
                f'"{viewer_bin}" "{uri_page}"'
                if viewer_bin and viewer_mode == "edge"
                else (f'"{viewer_bin}" /A "page={eff_page}" "{p}"' if viewer_bin else f'start "" "{p}"')
            )
            return {
                "ok": True,
                "target_kind": target_kind,
                "launched_uri": uri_page,
                "message": f"Opened {p.name} at page {eff_page}.",
                "fallback_command": fb_cmd,
            }

        # 2. PowerPoint (.pptx / .ppt) -> PowerPoint COM `GotoSlide(N)`
        if ext_l in (".pptx", ".ppt"):
            uri_slide = f"{p.as_uri()}#slide={eff_page}"
            if not dry_run and os.name == "nt":
                _launch_office_com_at_page(p, app_kind="ppt", page_no=eff_page)
            elif not dry_run:
                _start_uri_or_path(str(p))
            return {
                "ok": True,
                "target_kind": target_kind,
                "launched_uri": uri_slide,
                "message": f"Opened {p.name} at slide {eff_page}.",
                "fallback_command": f'powerpnt.exe "{p}"',
            }

        # 3. Excel (.xlsx / .xls / .xlsm / .xlsb / .ods) -> Excel COM `Worksheets.Item(N).Activate()`
        if ext_l in (".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"):
            target_tag = clean_sheet or f"sheet={eff_page}"
            uri_sheet = f"{p.as_uri()}#{quote(target_tag)}"
            if not dry_run and os.name == "nt" and ext_l != ".ods":
                _launch_office_com_at_page(p, app_kind="excel", page_no=eff_page, sheet_name=clean_sheet)
            elif not dry_run:
                _start_uri_or_path(str(p))
            return {
                "ok": True,
                "target_kind": target_kind,
                "launched_uri": uri_sheet,
                "message": f"Opened {p.name} at worksheet {clean_sheet or eff_page}.",
                "fallback_command": f'excel.exe "{p}"',
            }

        # 4. Word (.docx / .doc / .rtf) -> Word COM `Selection.GoTo(wdGoToPage=1, wdGoToAbsolute=1, N)`
        if ext_l in (".docx", ".doc", ".rtf"):
            uri_doc = f"{p.as_uri()}#page={eff_page}"
            if not dry_run and os.name == "nt":
                _launch_office_com_at_page(p, app_kind="word", page_no=eff_page)
            elif not dry_run:
                _start_uri_or_path(str(p))
            return {
                "ok": True,
                "target_kind": target_kind,
                "launched_uri": uri_doc,
                "message": f"Opened {p.name} at page {eff_page}.",
                "fallback_command": f'winword.exe "{p}"',
            }

        # 5. Code / Text / Config / Scripts -> VS Code `code.cmd --goto path:line:1`
        text_code_exts = {
            ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".c", ".cc", ".cpp",
            ".h", ".hh", ".hpp", ".cu", ".cuh", ".m", ".ijm", ".sh", ".ps1", ".bat", ".cmd",
            ".md", ".rst", ".txt", ".log", ".out", ".tex", ".bib", ".json", ".jsonl", ".ndjson",
            ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".html", ".css", ".csv", ".tsv",
            ".dat", ".lmp", ".lammpstrj", ".cif", ".vasp", ".xyz", ".extxyz", ".in", ".inp",
            ".java", ".go", ".cs", ".rb", ".cmake", ".sbatch", "",
        }
        if ext_l in text_code_exts or (line is not None and int(line) >= 1):
            posix_enc = quote(p.as_posix(), safe="/:")
            uri_code = f"vscode://file/{posix_enc}:{eff_line}:1"
            goto_arg = f"{p}:{eff_line}:1"
            code_bin = _find_vscode_bin()
            if not dry_run:
                if code_bin:
                    subprocess.Popen([code_bin, "--goto", goto_arg], shell=False)
                else:
                    _start_uri_or_path(str(p))
            return {
                "ok": True,
                "target_kind": target_kind,
                "launched_uri": uri_code,
                "message": f"Opened {p.name} at line {eff_line} in VS Code.",
                "fallback_command": f'code --goto "{goto_arg}"',
            }

        # 6. Other visual/binary formats -> system default viewer
        if not dry_run:
            _start_uri_or_path(str(p))
        return {
            "ok": True,
            "target_kind": target_kind,
            "launched_uri": p.as_uri(),
            "message": f"Opened {p.name} with system default app.",
            "fallback_command": None,
        }

    if kind == "vscode":
        p, err = _validate_target_path(conn, path)
        if err or p is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
        posix_enc = quote(p.as_posix(), safe="/:")
        eff_ln = line if (line is not None and int(line) > 0) else (page if (page is not None and int(page) > 0) else None)
        line_suffix = f":{int(eff_ln)}" if eff_ln is not None else ""
        uri = f"vscode://file/{posix_enc}{line_suffix}"
        goto_arg = f"{p}{line_suffix}"
        code_bin = _find_vscode_bin()
        if not dry_run:
            if code_bin:
                subprocess.Popen([code_bin, "--goto", goto_arg], shell=False)
            else:
                _start_uri_or_path(uri)
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": f"Opened {p.name} in VS Code.",
            "fallback_command": f'code --goto "{goto_arg}"',
        }

    if kind == "codex_thread":
        native_id, err = _extract_native_session_id(session_id)
        if err or native_id is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid session_id", "fallback_command": None}
        uri = f"codex://threads/{native_id}"
        fallback = f"codex resume {native_id}"
        if not dry_run:
            try:
                _start_uri_or_path(uri)
            except Exception as exc:
                return {
                    "ok": False,
                    "target_kind": kind,
                    "launched_uri": uri,
                    "message": f"Failed to launch Codex URI ({type(exc).__name__}); use fallback command.",
                    "fallback_command": fallback,
                }
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": f"Launched Codex thread {native_id}.",
            "fallback_command": fallback,
        }

    if kind == "codex_new":
        params: dict[str, str] = {}
        if path:
            p, err = _validate_target_path(conn, path)
            if err or p is None:
                return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid path", "fallback_command": None}
            params["path"] = str(p)
        if prompt:
            params["prompt"] = str(prompt)[:1000]
        qs = urlencode(params)
        uri = f"codex://threads/new?{qs}" if qs else "codex://threads/new"
        if not dry_run:
            try:
                _start_uri_or_path(uri)
            except Exception as exc:
                return {
                    "ok": False,
                    "target_kind": kind,
                    "launched_uri": uri,
                    "message": f"Failed to launch Codex URI ({type(exc).__name__}).",
                    "fallback_command": "codex",
                }
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": "Launched new Codex thread.",
            "fallback_command": "codex",
        }

    if kind == "antigravity_cli":
        native_id, err = _extract_native_session_id(session_id)
        if err or native_id is None:
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err or "Invalid session_id", "fallback_command": None}
        fallback = f"agy --conversation {native_id}"
        uri = f"conversation://{native_id}"
        agy_bin = shutil.which("agy.cmd") or shutil.which("agy")
        wt_bin = shutil.which("wt.exe")
        if not dry_run:
            if wt_bin and agy_bin:
                subprocess.Popen([wt_bin, agy_bin, "--conversation", native_id], shell=False)
            elif agy_bin:
                subprocess.Popen([agy_bin, "--conversation", native_id], shell=False)
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": (
                f"Launched Antigravity CLI for conversation {native_id}."
                if agy_bin
                else f"Antigravity CLI not on PATH; run fallback command."
            ),
            "fallback_command": fallback,
        }

    if kind == "antigravity_prompt":
        seed_parts: list[str] = []
        if session_id:
            native_id, err = _extract_native_session_id(session_id)
            if err:
                return {"ok": False, "target_kind": kind, "launched_uri": None, "message": err, "fallback_command": None}
            seed_parts.append(f"Continue context from conversation://{native_id}")
        if prompt:
            seed_parts.append(str(prompt)[:1000])
        full_prompt = " — ".join(seed_parts) if seed_parts else "Open Research Atlas workspace"
        uri = f"antigravity://open?{urlencode({'prompt': full_prompt})}"
        if not dry_run:
            try:
                _start_uri_or_path(uri)
            except Exception as exc:
                return {
                    "ok": False,
                    "target_kind": kind,
                    "launched_uri": uri,
                    "message": f"Failed to launch Antigravity URI ({type(exc).__name__}).",
                    "fallback_command": None,
                }
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": "Launched Antigravity prompt URI.",
            "fallback_command": None,
        }

    if kind == "zotero_item":
        if not item_key or not _RE_ZOTERO_KEY.match(str(item_key).strip()):
            return {"ok": False, "target_kind": kind, "launched_uri": None, "message": "Invalid Zotero item_key.", "fallback_command": None}
        clean_key = str(item_key).strip()
        uri = f"zotero://select/library/items/{clean_key}"
        if not dry_run:
            try:
                _start_uri_or_path(uri)
            except Exception as exc:
                return {
                    "ok": False,
                    "target_kind": kind,
                    "launched_uri": uri,
                    "message": f"Failed to launch Zotero URI ({type(exc).__name__}).",
                    "fallback_command": None,
                }
        return {
            "ok": True,
            "target_kind": kind,
            "launched_uri": uri,
            "message": f"Selected Zotero item {clean_key}.",
            "fallback_command": None,
        }

    return {
        "ok": False,
        "target_kind": kind,
        "launched_uri": None,
        "message": f"Unsupported target_kind: {kind}",
        "fallback_command": None,
    }


# ---------------------------------------------------------------------------
# Wave R35: 1-Click Page Quote + Annotated Sketch PNG Save + Agent Jump
# (`POST /api/actions/quote-to-agent` & `GET /api/projects/{id}/latest-sessions`)
# ---------------------------------------------------------------------------

_MAX_QUOTE_IMAGE_BYTES = 18 * 1024 * 1024  # 18 MiB decoded cap
_MAX_QUOTE_B64_CHARS = 26 * 1024 * 1024    # pre-decode base64 safety cap
_MAX_LAUNCH_URI_CHARS = 1750               # strictly < 1800 (< Windows ~2048 os.startfile limit)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_SURFACE_LABEL_FALLBACKS: dict[str, str] = {
    "project_structure_canvas": "项目成果与资料空间画布",
    "document_modal": "多页文档预览器",
    "project_drawer": "项目详情面板",
    "folder_explorer": "文件夹浏览器",
    "overview_deck": "科研总览面板",
    "constellation_graph": "全局课题关系图",
    "command_search": "全局检索视图",
    "media_gallery": "显微与表征图库",
    "session_locator": "AI 对话记录定位器",
    "hygiene_panel": "重复与待清理文件面板",
}


def get_quotes_dir() -> Path:
    """Return `%LOCALAPPDATA%\\ResearchAtlas\\quotes` (never inside read-only user workspace roots)."""
    qdir = (get_atlas_home() / "quotes").resolve(strict=False)
    if is_path_under_roots(str(qdir), [DEFAULT_CORPUS_ROOT]):
        raise RuntimeError("Quotes directory must never reside inside a read-only user workspace corpus.")
    qdir.mkdir(parents=True, exist_ok=True)
    return qdir


def _expand_project_scope_ids(conn: sqlite3.Connection | None, project_id: str | None) -> list[str]:
    pid = (project_id or "").strip()
    if not pid:
        return []
    ids = [pid]
    if conn is not None:
        try:
            for r in conn.execute("SELECT id FROM projects WHERE parent_id = ?;", (pid,)).fetchall():
                cid = str(r["id"] or "").strip()
                if cid and cid not in ids:
                    ids.append(cid)
        except Exception:
            pass
    return ids


def _query_latest_agent_session(
    conn: sqlite3.Connection | None,
    *,
    agent: str,
    project_ids: list[str],
) -> dict[str, Any] | None:
    if conn is None:
        return None
    agent_l = agent.lower().strip()
    row = None
    is_exact = False
    try:
        if project_ids:
            ph = ",".join("?" for _ in project_ids)
            row = conn.execute(
                f"""
                SELECT id, native_id, agent, title, project_id, cwd, last_modified_at, deep_link_uri
                FROM conversations
                WHERE agent = ?
                  AND project_id IN ({ph})
                  AND COALESCE(is_archived, 0) = 0
                ORDER BY COALESCE(is_pinned, 0) DESC, last_modified_at DESC
                LIMIT 1;
                """,
                [agent_l, *project_ids],
            ).fetchone()
            if row is not None:
                is_exact = True
        if row is None:
            row = conn.execute(
                """
                SELECT id, native_id, agent, title, project_id, cwd, last_modified_at, deep_link_uri
                FROM conversations
                WHERE agent = ?
                  AND COALESCE(domain, 'research') != 'hobby'
                  AND COALESCE(is_archived, 0) = 0
                ORDER BY COALESCE(is_pinned, 0) DESC, last_modified_at DESC
                LIMIT 1;
                """,
                (agent_l,),
            ).fetchone()
    except Exception:
        return None

    if row is None:
        return None
    native_raw = str(row["native_id"] or "").strip()
    native_id, err = _extract_native_session_id(native_raw)
    if err or not native_id:
        return None
    return {
        "id": str(row["id"] or ""),
        "native_id": native_id,
        "agent": agent_l,
        "title": str(row["title"] or "")[:200],
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "cwd": str(row["cwd"] or ""),
        "last_modified_at": str(row["last_modified_at"] or ""),
        "deep_link_uri": str(row["deep_link_uri"] or ""),
        "is_project_exact": is_exact,
    }


def resolve_latest_project_sessions(
    conn: sqlite3.Connection | None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Return latest Antigravity and Codex sessions for `project_id` (aggregating umbrella subprojects)."""
    pids = _expand_project_scope_ids(conn, project_id)
    return {
        "project_id": (project_id or "").strip() or None,
        "latest_antigravity_session": _query_latest_agent_session(conn, agent="antigravity", project_ids=pids),
        "latest_codex_session": _query_latest_agent_session(conn, agent="codex", project_ids=pids),
    }


def _resolve_requested_session_native_id(
    conn: sqlite3.Connection | None,
    *,
    session_id: str | None,
    agent: str,
    project_id: str | None,
) -> tuple[str | None, str | None]:
    """Resolve explicit `session_id` (accepting either `conversations.id` or `native_id`) or auto-pick latest."""
    raw_sid = (session_id or "").strip()
    if raw_sid:
        if conn is not None:
            try:
                r = conn.execute(
                    "SELECT native_id FROM conversations WHERE (id = ? OR native_id = ?) AND agent = ? LIMIT 1;",
                    (raw_sid, raw_sid, agent.lower()),
                ).fetchone()
                if r is not None and r["native_id"]:
                    nid, err = _extract_native_session_id(str(r["native_id"]))
                    if not err and nid:
                        return nid, None
            except Exception:
                pass
        return _extract_native_session_id(raw_sid)

    latest = resolve_latest_project_sessions(conn, project_id)
    key = "latest_antigravity_session" if agent.lower() == "antigravity" else "latest_codex_session"
    rec = latest.get(key)
    if isinstance(rec, dict) and rec.get("native_id"):
        return str(rec["native_id"]), None
    return None, None


def _decode_and_save_quote_image(image_data_url: str, dest_png_path: Path) -> Path:
    """Validate `data:image/png;base64,...` or `data:image/webp;base64,...` (<=18 MB) and write `.png`."""
    s = image_data_url.strip()
    if len(s) > _MAX_QUOTE_B64_CHARS:
        raise ValueError("Encoded quote screenshot exceeds 18 MB maximum size limit.")
    if s.startswith("data:"):
        comma_idx = s.find(",")
        if comma_idx < 0:
            raise ValueError("Malformed image_data_url (missing base64 payload separator).")
        header = s[:comma_idx].lower()
        if not (
            header.startswith("data:image/png")
            or header.startswith("data:image/webp")
        ) or ";base64" not in header:
            raise ValueError("Unsupported image_data_url MIME type (expected data:image/png;base64 or data:image/webp;base64).")
        b64_payload = s[comma_idx + 1 :]
    else:
        b64_payload = s

    try:
        raw_bytes = base64.b64decode(b64_payload, validate=False)
    except Exception as exc:
        raise ValueError(f"Invalid base64 image payload: {type(exc).__name__}") from exc

    if len(raw_bytes) < 12:
        raise ValueError("Decoded quote image payload is empty or truncated.")
    if len(raw_bytes) > _MAX_QUOTE_IMAGE_BYTES:
        raise ValueError(f"Decoded quote image ({len(raw_bytes):,} bytes) exceeds 18 MB limit.")

    is_png = raw_bytes[:8] == _PNG_MAGIC
    is_webp = len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    if not (is_png or is_webp):
        raise ValueError("Invalid image magic header (expected PNG or WebP binary signature).")

    if is_png:
        dest_png_path.write_bytes(raw_bytes)
        return dest_png_path

    # Convert valid WebP payload cleanly to `.png` so saved file matches `.png` extension & PNG magic bytes
    from PIL import Image

    with Image.open(io.BytesIO(raw_bytes)) as im:
        im.save(dest_png_path, format="PNG")
    return dest_png_path


def _fmt_pct_val(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        vs = v.strip()
        return vs if vs else None
    try:
        fv = float(v)
    except Exception:
        return None
    if 0.0 <= fv <= 1.0:
        return f"{round(fv * 100)}%"
    return f"{round(fv)}%" if fv <= 100.0 else f"{round(fv)}px"


def _format_annotation_coords(item: dict[str, Any]) -> str:
    cn = str(item.get("coords_norm") or "").strip()
    if cn:
        return cn
    # Fallback coordinate synthesis if frontend sends numeric coordinates
    x1, y1 = _fmt_pct_val(item.get("x1")), _fmt_pct_val(item.get("y1"))
    x2, y2 = _fmt_pct_val(item.get("x2")), _fmt_pct_val(item.get("y2"))
    if x1 and y1 and x2 and y2:
        return f"({x1}, {y1}) -> ({x2}, {y2})"
    x, y = _fmt_pct_val(item.get("x")), _fmt_pct_val(item.get("y"))
    w, h = _fmt_pct_val(item.get("w") or item.get("width")), _fmt_pct_val(item.get("h") or item.get("height"))
    if x and y and w and h:
        return f"({x}, {y}, {w}×{h})"
    if x and y:
        return f"({x}, {y})"
    pts = item.get("points")
    if isinstance(pts, list) and len(pts) >= 2:
        p0, p1 = pts[0], pts[-1]
        if isinstance(p0, (list, tuple)) and len(p0) >= 2 and isinstance(p1, (list, tuple)) and len(p1) >= 2:
            px0, py0 = _fmt_pct_val(p0[0]), _fmt_pct_val(p0[1])
            px1, py1 = _fmt_pct_val(p1[0]), _fmt_pct_val(p1[1])
            if px0 and py0 and px1 and py1:
                return f"({px0}, {py0}) -> ({px1}, {py1})"
    return ""


def _format_annotation_bullet(item: dict[str, Any]) -> str | None:
    if not isinstance(item, dict):
        return None
    kind_raw = str(item.get("kind") or "arrow").strip().lower()
    coords = _format_annotation_coords(item)
    raw_label = str(
        item.get("label")
        if item.get("label") is not None
        else (item.get("text") if item.get("text") is not None else (item.get("note") or ""))
    ).strip()
    color = str(item.get("color") or "").strip()
    coords_part = f" {coords}" if coords else ""
    color_part = f" [{color}]" if (color and not raw_label) else ""

    if kind_raw == "text":
        txt_disp = raw_label or "（空白文字框）"
        return f'- [文字批注]{coords_part}: "{txt_disp}"'
    if kind_raw == "box":
        desc = f": {raw_label}" if raw_label else f"{color_part}: 框选重点区域"
        return f"- [框选标注]{coords_part}{desc}"
    if kind_raw == "pen":
        desc = f": {raw_label}" if raw_label else f"{color_part}: 手绘草稿轨迹"
        return f"- [手绘草稿]{coords_part}{desc}"
    # Default: arrow
    desc = f": {raw_label}" if raw_label else f"{color_part}: 箭头指向目标位置"
    return f"- [箭头]{coords_part}{desc}"


def _try_antigravity_ls_create_conversation(
    *,
    title: str,
    quoted_prompt: str,
) -> str | None:
    """If running alongside Antigravity Language Server env vars, create a conversation directly over Connect HTTP+JSON."""
    ls_addr = (os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf_tok = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not ls_addr or not csrf_tok:
        return None
    scheme_prefix = "" if ls_addr.startswith(("http://", "https://")) else "http://"
    url = f"{scheme_prefix}{ls_addr}/product.v1.ConversationService/CreateConversation"
    body_obj: dict[str, Any] = {
        "title": title[:80] or "Research Atlas 页面引用",
        "tags": ["research-atlas-quote"],
        "prompt": [{"text": quoted_prompt}],
    }
    agy_proj = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
    if agy_proj:
        body_obj["projectId"] = agy_proj

    req = urllib.request.Request(
        url,
        data=json.dumps(body_obj, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_tok,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        conv = payload.get("conversation") if isinstance(payload, dict) else None
        cid = (
            (conv.get("id") if isinstance(conv, dict) else None)
            or (payload.get("conversationId") if isinstance(payload, dict) else None)
        )
        if cid:
            nid, err = _extract_native_session_id(str(cid))
            if not err and nid:
                return nid
    except Exception:
        return None
    return None


def _build_bounded_launch_uri(
    base_uri: str,
    *,
    fixed_params: dict[str, str],
    full_prompt: str,
    surface_label_zh: str,
    saved_img_posix: str | None,
    saved_json_posix: str,
    user_instruction: str | None,
    max_uri_chars: int = _MAX_LAUNCH_URI_CHARS,
) -> str:
    """Guarantee URL-encoded `antigravity://` or `codex://` URI is strictly `< 1800` characters."""
    direct_uri = f"{base_uri}?{urlencode({**fixed_params, 'prompt': full_prompt})}"
    if len(direct_uri) <= max_uri_chars:
        return direct_uri

    # Build compact bootstrap prompt pointing to the saved JSON & annotated PNG on disk
    ask_clean = (user_instruction or "请读取上述引用元数据与带批注截图并处理。").strip()
    for ask_budget in (220, 120, 60, 24, 0):
        lines = [f"[Research Atlas 页面引用] {surface_label_zh[:36]}"]
        if saved_img_posix:
            lines.append(f"带批注截图: {saved_img_posix}")
        lines.append(f"完整引用上下文 JSON: {saved_json_posix}")
        if ask_budget > 0 and ask_clean:
            lines.append(f"诉求: {ask_clean[:ask_budget]}")
        lines.append("请先用 read_file 读取上述截图与 JSON。")
        short_prompt = "\n".join(lines)
        cand_uri = f"{base_uri}?{urlencode({**fixed_params, 'prompt': short_prompt})}"
        if len(cand_uri) <= max_uri_chars:
            return cand_uri

    # Ultimate minimal fallback referencing only saved_json_posix
    min_prompt = f"Read {saved_json_posix}" + (f" and {saved_img_posix}" if saved_img_posix else "")
    return f"{base_uri}?{urlencode({**fixed_params, 'prompt': min_prompt})}"[:max_uri_chars]


def execute_quote_to_agent(
    conn: sqlite3.Connection | None,
    *,
    target_agent: str,
    session_id: str | None = None,
    intent_mode: str = "ask",
    user_instruction: str | None = None,
    image_data_url: str | None = None,
    annotation_items: list[dict[str, Any]] | None = None,
    page_context: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Save composite annotated PNG + JSON under `%LOCALAPPDATA%\\ResearchAtlas\\quotes\\`, build `quoted_prompt`, and jump to Antigravity/Codex."""
    t_agent = (target_agent or "copy_only").strip().lower()
    if t_agent not in ("antigravity_new", "antigravity_session", "codex_new", "codex_session", "copy_only"):
        return {
            "ok": False,
            "quote_id": None,
            "target_agent": t_agent,
            "saved_image_path": None,
            "saved_json_path": None,
            "quoted_prompt": "",
            "launched_uri": None,
            "fallback_command": None,
            "message": f"Unsupported target_agent: {t_agent}",
        }

    i_mode = (intent_mode or "ask").strip().lower()
    if i_mode not in ("ask", "modify_ui_or_data", "explain_sketch"):
        i_mode = "ask"

    ctx = dict(page_context or {})
    annots_in = list(annotation_items or [])

    surface_key = str(ctx.get("surface") or "").strip()
    surface_label_zh = (
        str(ctx.get("surface_label_zh") or "").strip()
        or _SURFACE_LABEL_FALLBACKS.get(surface_key, "")
        or surface_key
        or "当前科研视图"
    )
    project_id = str(ctx.get("project_id") or "").strip() or None
    project_name = str(ctx.get("project_name") or "").strip() or None
    if project_id and not project_name and conn is not None:
        try:
            prow = conn.execute("SELECT name FROM projects WHERE id = ? LIMIT 1;", (project_id,)).fetchone()
            if prow is not None and prow["name"]:
                project_name = str(prow["name"])
        except Exception:
            pass

    folder_rel_path = str(ctx.get("folder_rel_path") or "").strip().replace("\\", "/").strip("/") or None
    if folder_rel_path:
        excl_f, reason_f = is_privacy_excluded(folder_rel_path)
        if excl_f:
            return {
                "ok": False,
                "quote_id": None,
                "target_agent": t_agent,
                "saved_image_path": None,
                "saved_json_path": None,
                "quoted_prompt": "",
                "launched_uri": None,
                "fallback_command": None,
                "message": f"Folder path blocked by privacy policy ({reason_f}).",
            }

    file_id = str(ctx.get("file_id") or "").strip() or None
    file_name = str(ctx.get("file_name") or "").strip() or None
    raw_file_abs = str(ctx.get("file_abs_path") or ctx.get("abs_path") or "").strip() or None
    file_rel_path = str(ctx.get("file_rel_path") or ctx.get("rel_path") or "").strip().replace("\\", "/").lstrip("/") or None

    # Hydrate file metadata from `files` table if `file_id` is given and `raw_file_abs` is omitted
    if file_id and not raw_file_abs and conn is not None:
        try:
            frow = conn.execute(
                "SELECT name, rel_path, abs_path, project_id, is_excluded FROM files WHERE id = ? LIMIT 1;",
                (file_id,),
            ).fetchone()
            if frow is not None:
                if int(frow["is_excluded"] or 0) == 1:
                    return {
                        "ok": False,
                        "quote_id": None,
                        "target_agent": t_agent,
                        "saved_image_path": None,
                        "saved_json_path": None,
                        "quoted_prompt": "",
                        "launched_uri": None,
                        "fallback_command": None,
                        "message": "Target file is blocked by privacy policy.",
                    }
                raw_file_abs = str(frow["abs_path"] or "").strip() or None
                file_name = file_name or str(frow["name"] or "").strip() or None
                file_rel_path = file_rel_path or str(frow["rel_path"] or "").strip().replace("\\", "/") or None
                project_id = project_id or (str(frow["project_id"]) if frow["project_id"] else None)
        except Exception:
            pass

    validated_file_path: Path | None = None
    if raw_file_abs:
        cand_str = strip_win_extended_prefix(raw_file_abs)
        cand_p = Path(cand_str)
        if not cand_p.is_absolute():
            cand_str = str((DEFAULT_CORPUS_ROOT / cand_str).resolve(strict=False))
        val_p, path_err = _validate_target_path(conn, cand_str)
        if path_err or val_p is None:
            return {
                "ok": False,
                "quote_id": None,
                "target_agent": t_agent,
                "saved_image_path": None,
                "saved_json_path": None,
                "quoted_prompt": "",
                "launched_uri": None,
                "fallback_command": None,
                "message": path_err or "Target file path is outside allowed workspace roots.",
            }
        validated_file_path = val_p
        if not file_name:
            file_name = val_p.name

    if file_rel_path:
        excl_rel, reason_rel = is_privacy_excluded(file_rel_path)
        if excl_rel:
            return {
                "ok": False,
                "quote_id": None,
                "target_agent": t_agent,
                "saved_image_path": None,
                "saved_json_path": None,
                "quoted_prompt": "",
                "launched_uri": None,
                "fallback_command": None,
                "message": f"File path blocked by privacy policy ({reason_rel}).",
            }

    page_no_raw = ctx.get("page_no") if ctx.get("page_no") is not None else ctx.get("slide_no")
    page_no: int | None = None
    if page_no_raw is not None and str(page_no_raw).strip():
        try:
            pv = int(page_no_raw)
            if pv >= 1:
                page_no = pv
        except Exception:
            page_no = None

    ui_component_path = str(ctx.get("ui_component_path") or "").strip().replace("\\", "/") or None
    extra_summary = str(ctx.get("extra_summary") or "").strip() or None

    # Save decoded PNG & companion JSON strictly under `%LOCALAPPDATA%\ResearchAtlas\quotes\`
    quotes_dir = get_quotes_dir()
    ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    quote_id = f"quote_{ts_str}_{uuid.uuid4().hex[:6]}"

    saved_img_posix: str | None = None
    if image_data_url and str(image_data_url).strip():
        dest_png = quotes_dir / f"{quote_id}.png"
        try:
            saved_p = _decode_and_save_quote_image(str(image_data_url), dest_png)
            saved_img_posix = saved_p.as_posix()
        except ValueError as exc:
            return {
                "ok": False,
                "quote_id": quote_id,
                "target_agent": t_agent,
                "saved_image_path": None,
                "saved_json_path": None,
                "quoted_prompt": "",
                "launched_uri": None,
                "fallback_command": None,
                "message": str(exc),
            }

    # Build self-contained Markdown `quoted_prompt`
    prompt_lines: list[str] = [
        "[Research Atlas 页面引用]",
        f"- 页面位置：{surface_label_zh}",
    ]
    if project_name and project_id:
        prompt_lines.append(f"- 所属项目：{project_name} ({project_id})")
    elif project_name or project_id:
        prompt_lines.append(f"- 所属项目：{project_name or project_id}")

    if folder_rel_path:
        prompt_lines.append(f"- 当前目录：{folder_rel_path}")

    if validated_file_path is not None:
        file_abs_posix = validated_file_path.as_posix()
        file_uri_target = quote(file_abs_posix, safe="/:._-~()[]+@,;=!$&'")
        disp_name = file_name or validated_file_path.name
        page_suffix = f" · 第 {page_no} 页" if page_no is not None else ""
        rel_suffix = f"（{file_rel_path}）" if file_rel_path else ""
        prompt_lines.append(f"- 目标文件：[{disp_name}](file:///{file_uri_target}){page_suffix}{rel_suffix}")
    elif file_name:
        page_suffix = f" · 第 {page_no} 页" if page_no is not None else ""
        rel_suffix = f"（{file_rel_path}）" if file_rel_path else ""
        prompt_lines.append(f"- 目标文件：{file_name}{page_suffix}{rel_suffix}")
    elif page_no is not None:
        prompt_lines.append(f"- 当前页码：第 {page_no} 页")

    if extra_summary:
        prompt_lines.append(f"- 当前视图摘要：{extra_summary[:600]}")

    if saved_img_posix:
        prompt_lines.append(f"- 页面截图（含手绘草稿批注）：{saved_img_posix} （请先用 read_file 查看此截图）")

    rendered_bullets = [b for b in (_format_annotation_bullet(it) for it in annots_in[:64]) if b]
    if rendered_bullets:
        prompt_lines.append(f"- 页面手绘草稿批注（共 {len(rendered_bullets)} 处）：")
        for rb in rendered_bullets:
            prompt_lines.append(f"  {rb}")

    repo_posix = REPO_ROOT.as_posix()
    db_posix = (get_atlas_home() / "atlas.db").resolve(strict=False).as_posix()
    comp_seg = f" | 对应前端组件：{ui_component_path}" if ui_component_path else ""
    prompt_lines.append(f"- 面板源码与数据入口：{repo_posix}{comp_seg} | 数据索引库：{db_posix}")
    if i_mode == "modify_ui_or_data":
        prompt_lines.append("- 处理方向：修改此页面前端交互/样式或调整项目/文件数据库归属")
    elif i_mode == "explain_sketch":
        prompt_lines.append("- 处理方向：按截图中手绘箭头、框选与文字批注逐项解析并执行")

    clean_instr = (user_instruction or "").strip()
    if not clean_instr:
        if i_mode == "modify_ui_or_data":
            clean_instr = "请结合上述引用页面、截图批注与对应源码/数据库入口，协助修改此页面或调整数据归属。"
        elif i_mode == "explain_sketch" or rendered_bullets:
            clean_instr = "请先查看上方页面截图及手绘箭头/文字草稿批注，结合当前页面上下文进行分析与处理。"
        else:
            clean_instr = "请结合上述引用页面与标注内容进行分析处理。"

    prompt_lines.append("")
    prompt_lines.append(f"用户诉求：{clean_instr}")
    quoted_prompt = "\n".join(prompt_lines)

    # Save companion JSON metadata
    dest_json = quotes_dir / f"{quote_id}.json"
    saved_json_posix = dest_json.as_posix()
    sanitized_ctx = {
        "surface": surface_key or None,
        "surface_label_zh": surface_label_zh,
        "project_id": project_id,
        "project_name": project_name,
        "folder_rel_path": folder_rel_path,
        "file_id": file_id,
        "file_name": file_name,
        "file_abs_path": validated_file_path.as_posix() if validated_file_path is not None else None,
        "file_rel_path": file_rel_path,
        "page_no": page_no,
        "ui_component_path": ui_component_path,
        "extra_summary": extra_summary,
    }
    meta_record = {
        "quote_id": quote_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "target_agent": t_agent,
        "requested_session_id": (session_id or "").strip() or None,
        "intent_mode": i_mode,
        "user_instruction": clean_instr,
        "saved_image_path": saved_img_posix,
        "saved_json_path": saved_json_posix,
        "page_context": sanitized_ctx,
        "annotation_items": annots_in[:64],
        "quoted_prompt": quoted_prompt,
    }
    dest_json.write_text(json.dumps(meta_record, ensure_ascii=False, indent=2), encoding="utf-8")

    # Dispatch according to `target_agent`
    launched_uri: str | None = None
    fallback_cmd: str | None = None
    resolved_native_id: str | None = None
    msg = "已保存带批注页面截图与引用上下文。"

    if t_agent == "copy_only":
        return {
            "ok": True,
            "quote_id": quote_id,
            "target_agent": t_agent,
            "resolved_session_id": None,
            "saved_image_path": saved_img_posix,
            "saved_json_path": saved_json_posix,
            "quoted_prompt": quoted_prompt,
            "launched_uri": None,
            "fallback_command": None,
            "message": "已保存带批注截图并生成页面引用包，可直接粘贴到对话。",
        }

    if t_agent == "antigravity_session":
        nid, sid_err = _resolve_requested_session_native_id(
            conn,
            session_id=session_id,
            agent="antigravity",
            project_id=project_id,
        )
        if sid_err and session_id:
            return {
                "ok": False,
                "quote_id": quote_id,
                "target_agent": t_agent,
                "saved_image_path": saved_img_posix,
                "saved_json_path": saved_json_posix,
                "quoted_prompt": quoted_prompt,
                "launched_uri": None,
                "fallback_command": None,
                "message": sid_err,
            }
        if nid:
            resolved_native_id = nid
            launched_uri = f"conversation://{nid}"
            fallback_cmd = f"agy --conversation {nid}"
            agy_bin = shutil.which("agy.cmd") or shutil.which("agy")
            wt_bin = shutil.which("wt.exe")
            if not dry_run:
                if wt_bin and agy_bin:
                    subprocess.Popen([wt_bin, agy_bin, "--conversation", nid], shell=False)
                elif agy_bin:
                    subprocess.Popen([agy_bin, "--conversation", nid], shell=False)
                else:
                    # Fallback to antigravity:// URI handler so desktop app still focuses cleanly
                    boot_uri = _build_bounded_launch_uri(
                        "antigravity://open",
                        fixed_params={},
                        full_prompt=f"Continue conversation://{nid}\n\n{quoted_prompt}",
                        surface_label_zh=surface_label_zh,
                        saved_img_posix=saved_img_posix,
                        saved_json_posix=saved_json_posix,
                        user_instruction=clean_instr,
                    )
                    try:
                        _start_uri_or_path(boot_uri)
                    except Exception:
                        pass
            msg = f"已跳转至关联 Antigravity 会话 ({nid[:8]}) 并生成引用包。"
            return {
                "ok": True,
                "quote_id": quote_id,
                "target_agent": t_agent,
                "resolved_session_id": resolved_native_id,
                "saved_image_path": saved_img_posix,
                "saved_json_path": saved_json_posix,
                "quoted_prompt": quoted_prompt,
                "launched_uri": launched_uri,
                "fallback_command": fallback_cmd,
                "message": msg,
            }
        # No existing Antigravity session found -> fall through cleanly to `antigravity_new`
        t_agent = "antigravity_new"

    if t_agent == "antigravity_new":
        fallback_cmd = "agy"
        created_cid = None
        if not dry_run:
            created_cid = _try_antigravity_ls_create_conversation(
                title=f"页面引用 · {project_name or file_name or surface_label_zh}",
                quoted_prompt=quoted_prompt,
            )
        if created_cid:
            resolved_native_id = created_cid
            launched_uri = f"conversation://{created_cid}"
            fallback_cmd = f"agy --conversation {created_cid}"
            agy_bin = shutil.which("agy.cmd") or shutil.which("agy")
            wt_bin = shutil.which("wt.exe")
            if not dry_run:
                if wt_bin and agy_bin:
                    subprocess.Popen([wt_bin, agy_bin, "--conversation", created_cid], shell=False)
                elif agy_bin:
                    subprocess.Popen([agy_bin, "--conversation", created_cid], shell=False)
            msg = f"已创建并发送页面引用至新 Antigravity 会话 ({created_cid[:8]})。"
        else:
            launched_uri = _build_bounded_launch_uri(
                "antigravity://open",
                fixed_params={},
                full_prompt=quoted_prompt,
                surface_label_zh=surface_label_zh,
                saved_img_posix=saved_img_posix,
                saved_json_posix=saved_json_posix,
                user_instruction=clean_instr,
            )
            if not dry_run:
                try:
                    _start_uri_or_path(launched_uri)
                    msg = "已唤起 Antigravity 新会话并就绪页面引用包（可直接 Ctrl+V 粘贴）。"
                except Exception:
                    agy_bin = shutil.which("agy.cmd") or shutil.which("agy")
                    wt_bin = shutil.which("wt.exe")
                    if wt_bin and agy_bin:
                        subprocess.Popen([wt_bin, agy_bin], shell=False)
                    elif agy_bin:
                        subprocess.Popen([agy_bin], shell=False)
                    msg = "已保存带批注截图与引用包（可直接 Ctrl+V 粘贴到 Antigravity 会话）。"
            else:
                msg = "已生成 Antigravity 新会话跳转链接与页面引用包。"

        return {
            "ok": True,
            "quote_id": quote_id,
            "target_agent": t_agent,
            "resolved_session_id": resolved_native_id,
            "saved_image_path": saved_img_posix,
            "saved_json_path": saved_json_posix,
            "quoted_prompt": quoted_prompt,
            "launched_uri": launched_uri,
            "fallback_command": fallback_cmd,
            "message": msg,
        }

    if t_agent == "codex_session":
        nid, sid_err = _resolve_requested_session_native_id(
            conn,
            session_id=session_id,
            agent="codex",
            project_id=project_id,
        )
        if sid_err and session_id:
            return {
                "ok": False,
                "quote_id": quote_id,
                "target_agent": t_agent,
                "saved_image_path": saved_img_posix,
                "saved_json_path": saved_json_posix,
                "quoted_prompt": quoted_prompt,
                "launched_uri": None,
                "fallback_command": None,
                "message": sid_err,
            }
        if nid:
            resolved_native_id = nid
            launched_uri = f"codex://threads/{nid}"
            fallback_cmd = f"codex resume {nid}"
            if not dry_run:
                try:
                    _start_uri_or_path(launched_uri)
                    msg = f"已跳转至关联 Codex 会话 ({nid[:8]}) 并生成引用包。"
                except Exception:
                    msg = f"已生成引用包；若桌面未自动跳转，可运行 `{fallback_cmd}`。"
            else:
                msg = f"已解析关联 Codex 会话 ({nid[:8]}) 并生成引用包。"
            return {
                "ok": True,
                "quote_id": quote_id,
                "target_agent": t_agent,
                "resolved_session_id": resolved_native_id,
                "saved_image_path": saved_img_posix,
                "saved_json_path": saved_json_posix,
                "quoted_prompt": quoted_prompt,
                "launched_uri": launched_uri,
                "fallback_command": fallback_cmd,
                "message": msg,
            }
        # Fall through to `codex_new` if no prior Codex session exists
        t_agent = "codex_new"

    # `codex_new`
    if i_mode == "modify_ui_or_data":
        target_cwd = str(REPO_ROOT)
    elif validated_file_path is not None and validated_file_path.parent.exists():
        target_cwd = str(validated_file_path.parent)
    elif folder_rel_path and (DEFAULT_CORPUS_ROOT / folder_rel_path).is_dir():
        target_cwd = str((DEFAULT_CORPUS_ROOT / folder_rel_path).resolve(strict=False))
    else:
        target_cwd = str(DEFAULT_CORPUS_ROOT if DEFAULT_CORPUS_ROOT.exists() else REPO_ROOT)

    launched_uri = _build_bounded_launch_uri(
        "codex://threads/new",
        fixed_params={"path": target_cwd},
        full_prompt=quoted_prompt,
        surface_label_zh=surface_label_zh,
        saved_img_posix=saved_img_posix,
        saved_json_posix=saved_json_posix,
        user_instruction=clean_instr,
    )
    fallback_cmd = f'codex -C "{target_cwd}"'
    if not dry_run:
        try:
            _start_uri_or_path(launched_uri)
            msg = "已唤起 Codex 新会话并就绪页面引用包（可直接 Ctrl+V 粘贴）。"
        except Exception:
            msg = f"已保存带批注截图与引用包；可直接粘贴到 Codex 或运行 `{fallback_cmd}`。"
    else:
        msg = "已生成 Codex 新会话跳转链接与页面引用包。"

    return {
        "ok": True,
        "quote_id": quote_id,
        "target_agent": t_agent,
        "resolved_session_id": resolved_native_id,
        "saved_image_path": saved_img_posix,
        "saved_json_path": saved_json_posix,
        "quoted_prompt": quoted_prompt,
        "launched_uri": launched_uri,
        "fallback_command": fallback_cmd,
        "message": msg,
    }
