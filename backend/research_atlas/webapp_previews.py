"""Headless Edge/Chromium screenshot renderer & incremental cache worker for Project Web Apps.

- Strictly read-only on source HTML files (user workspaces / brain / codex / scratch).
- Writes ALL preview PNGs and temporary wrapper files strictly under `%LOCALAPPDATA%\\ResearchAtlas\\app_previews\\`.
- Captures crisp 1280x800 (16:10) browser screenshots with SwiftShader WebGL enabled so Three.js,
  Plotly 3D, Canvas animations, SVG charts, and KaTeX/MathJax pages render cleanly, then downscales
  with Lanczos resampling to 640x400 PNG (zero black bars).
"""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image

from .config import ATLAS_HOME, DEFAULT_DB_PATH, strip_win_extended_prefix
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


def _is_image_mostly_blank(img: Image.Image) -> bool:
    """Check pixel variance across a small RGB thumbnail to catch blank white/black captures."""
    try:
        small = img.convert("RGB").resize((80, 50), Image.Resampling.BILINEAR)
        pixels = list(small.getdata())
        if not pixels:
            return True
        n = len(pixels)
        # Compute simple channel variance without requiring numpy
        mr = sum(p[0] for p in pixels) / n
        mg = sum(p[1] for p in pixels) / n
        mb = sum(p[2] for p in pixels) / n
        var = sum(((p[0] - mr) ** 2 + (p[1] - mg) ** 2 + (p[2] - mb) ** 2) for p in pixels) / (3.0 * n)
        return var < 18.0
    except Exception:
        return False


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
        return {
            "ok": True,
            "cached": True,
            "preview_path": str(out_png),
            "status": "ready",
        }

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

        # If first capture was blank (e.g. heavy async JS/Plotly/Tailwind CDN), retry once with longer budget
        if is_blank:
            raw_png.unlink(missing_ok=True)
            cmd_slow = [
                str(browser),
                "--headless=new",
                "--hide-scrollbars",
                "--no-first-run",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                "--allow-file-access-from-files",
                f"--user-data-dir={user_data_dir}",
                f"--window-size={PREVIEW_VIEWPORT_W},{PREVIEW_VIEWPORT_H}",
                "--force-device-scale-factor=1",
                "--virtual-time-budget=6500",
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
                _downscale_and_save_16_10(raw_png, out_png)

        return {
            "ok": True,
            "cached": False,
            "preview_path": str(out_png),
            "status": "ready",
            "is_blank_hint": is_blank,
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
                    cached_p = preview_cache_path(str(r["sha256"] or ""), app_id=str(r["id"]))
                    if st != "ready" or not p_str or not Path(p_str).exists():
                        if not cached_p.exists():
                            need.append(str(r["id"]))
                        else:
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

            if not force and out_png.exists() and out_png.stat().st_size > 1024:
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
