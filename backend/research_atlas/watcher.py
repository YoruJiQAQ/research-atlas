"""Background Rust-backed watchfiles daemon and dirty.ndjson consumer (strictly read-only on source roots)."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import (
    ANTIGRAVITY_CLI_HOME,
    ANTIGRAVITY_HOME,
    ATLAS_HOME,
    CODEX_HOME,
    DEFAULT_DB_PATH,
    DIRTY_QUEUE_PATH,
    GUIDES_DIR,
    IMAGE_EXTS,
    MICROSCOPY_RAW_EXTS,
    SKIP_DIR_NAMES,
    SKIP_DIR_PREFIXES,
    ensure_atlas_dirs,
    is_privacy_excluded,
    is_reparse_point,
    load_settings,
    should_skip_filename,
)
from .schema import get_connection

logger = logging.getLogger(__name__)

_AGENT_WATCH_FILENAMES: frozenset[str] = frozenset(
    {
        "conversation_summaries.db",
        "conversation_summaries.db-wal",
        "state_5.sqlite",
        "state_5.sqlite-wal",
        "thread_history_1.sqlite",
        "thread_history_1.sqlite-wal",
        "session_index.jsonl",
    }
)


_MEDIA_TRIGGER_EXTS: frozenset[str] = MICROSCOPY_RAW_EXTS | IMAGE_EXTS | frozenset({".pptx", ".ppt"})
_WEB_APP_EXTS: frozenset[str] = frozenset({".html", ".htm"})
_AGENT_HTML_SKIP_PARTS: frozenset[str] = frozenset(
    {
        ".system_generated",
        "browser_sandbox",
        "chrome_prof",
        "chrome_profile",
        "pdf_render",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "pages",
        "web-accessible-resources",
        "blocking",
    }
)


def _read_jsonl_entries(path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    entries.append(obj)
            except Exception:
                continue
    except OSError:
        return []
    return entries


def consume_dirty_queue(queue_path: Path | None = None) -> list[dict[str, Any]]:
    """Race-free consumer for dirty.ndjson using atomic rotation (`os.replace`) before reading.

    Rotates `dirty.ndjson` -> `dirty.<ts_ns>.<pid>.processing` so concurrent Antigravity Stop-hook
    appends create a fresh `dirty.ndjson` and are NEVER lost to a read-then-truncate race.
    """
    qp = queue_path or DIRTY_QUEUE_PATH
    entries: list[dict[str, Any]] = []
    parent = qp.parent
    stem = qp.stem

    # First drain any leftover `.processing` files from an interrupted prior run
    if parent.exists():
        for leftover in sorted(parent.glob(f"{stem}.*.processing")):
            entries.extend(_read_jsonl_entries(leftover))
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass

    if not qp.exists():
        return entries

    try:
        if qp.stat().st_size == 0:
            return entries
    except OSError:
        return entries

    proc_path = parent / f"{stem}.{time.time_ns()}.{os.getpid()}.processing"
    try:
        os.replace(qp, proc_path)
    except OSError:
        return entries

    try:
        entries.extend(_read_jsonl_entries(proc_path))
    finally:
        try:
            proc_path.unlink(missing_ok=True)
        except OSError:
            pass
    return entries


class AtlasWatcher:
    """Debounced & cooldown-throttled background watcher over enabled corpus roots, agent DB WALs, and dirty.ndjson."""

    # Minimum seconds between consecutive reconciles per scope to prevent disk/CPU thrashing during active chat or simulation runs
    SCOPE_COOLDOWN_S: dict[str, float] = {
        "agents": 120.0,
        "fs": 60.0,
        "media": 120.0,
        "web_apps": 30.0,
        "guides": 15.0,
    }

    def __init__(
        self,
        db_path: Path | None = None,
        debounce_ms: int = 3000,
        on_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.debounce_ms = max(500, int(debounce_ms))
        self.on_update = on_update
        self._stop_event = threading.Event()
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._corpus_roots: list[tuple[str, Path]] = []
        self._last_run_mono: dict[str, float] = {}
        self._pending_fs: set[str] = set()
        self._pending_media: set[str] = set()
        self._pending_agents = False
        self._pending_guides = False
        self._pending_web_apps = False
        self._flush_timer: threading.Timer | None = None

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def _collect_watch_targets(self) -> list[Path]:
        ensure_atlas_dirs()
        targets: list[Path] = [ATLAS_HOME]
        self._corpus_roots = []

        if self.db_path.exists():
            onboarding_done = bool(load_settings().get("onboarding_completed", False))
            conn = get_connection(self.db_path, read_only=True)
            try:
                rows = conn.execute(
                    "SELECT id, root_path, kind, file_count FROM workspaces WHERE enabled = 1;"
                ).fetchall()
                for r in rows:
                    ws_id = str(r["id"])
                    # Do not silently watch the unconfigured placeholder default-workspace before onboarding
                    if not onboarding_done and ws_id == "default-workspace" and int(r["file_count"] or 0) == 0:
                        continue
                    p = Path(str(r["root_path"]))
                    if not p.exists() or not p.is_dir():
                        continue
                    kind = str(r["kind"])
                    if kind in ("corpus", "external_corpus"):
                        self._corpus_roots.append((ws_id, p))
                        targets.append(p)
            except Exception:
                pass
            finally:
                conn.close()

        # Watch Antigravity, Antigravity-CLI brain & Codex dirs (SQLite WAL/session_index + new HTML web apps)
        for agent_dir in (ANTIGRAVITY_HOME, ANTIGRAVITY_CLI_HOME / "brain", CODEX_HOME):
            if agent_dir.exists() and agent_dir.is_dir():
                targets.append(agent_dir)

        # Deduplicate preserving order
        seen: set[str] = set()
        unique: list[Path] = []
        for t in targets:
            key = str(t).lower()
            if key not in seen:
                seen.add(key)
                unique.append(t)
        return unique

    def _watch_filter(self, _change: Any, path_str: str) -> bool:
        """Filter out Syncthing internals, .git, node_modules, reparse points, locks, and privacy paths."""
        p = Path(path_str)
        name_low = p.name.lower()

        # Allow dirty.ndjson and %LOCALAPPDATA%\ResearchAtlas\guides\*.md inside ATLAS_HOME immediately
        if p.parent == ATLAS_HOME:
            return name_low == DIRTY_QUEUE_PATH.name.lower()
        if p.parent == GUIDES_DIR:
            return name_low.endswith(".md") and not name_low.startswith(".")

        # Inside agent homes, allow central SQLite/WAL/session_index AND newly created/edited HTML web apps in brain/ or visualizations/
        p_low = str(p).replace("/", "\\").lower()
        ag_home_l = str(ANTIGRAVITY_HOME).replace("/", "\\").lower()
        ag_cli_brain_l = str(ANTIGRAVITY_CLI_HOME / "brain").replace("/", "\\").lower()
        cx_home_l = str(CODEX_HOME).replace("/", "\\").lower()

        if p.parent == ANTIGRAVITY_HOME or p.parent == CODEX_HOME:
            return name_low in _AGENT_WATCH_FILENAMES
        if p_low.startswith(ag_home_l + "\\") or p_low.startswith(ag_cli_brain_l + "\\") or p_low.startswith(cx_home_l + "\\"):
            if p.suffix.lower() not in _WEB_APP_EXTS:
                return False
            in_brain_or_viz = (
                p_low.startswith(ag_home_l + "\\brain\\")
                or p_low.startswith(ag_cli_brain_l + "\\")
                or p_low.startswith(cx_home_l + "\\visualizations\\")
            )
            if not in_brain_or_viz:
                return False
            if any(part.lower() in _AGENT_HTML_SKIP_PARTS for part in p.parts):
                return False
            return True

        # Skip OS junk, Office locks, and Syncthing conflicts
        skip_f, _ = should_skip_filename(p.name)
        if skip_f:
            return False

        # Check path components against skipped dir names/prefixes
        for part in p.parts:
            pl = part.lower()
            if pl in SKIP_DIR_NAMES or any(pl.startswith(pref) for pref in SKIP_DIR_PREFIXES):
                return False

        # Never descend into or react to reparse points (only check existing paths so deleted-file events aren't misclassified)
        if (p.exists() and is_reparse_point(p)) or (p.parent.exists() and is_reparse_point(p.parent)):
            return False

        # Privacy exclusion check relative to corpus root
        for _, root in self._corpus_roots:
            try:
                rel = p.relative_to(root).as_posix()
                if is_privacy_excluded(rel)[0]:
                    return False
            except ValueError:
                continue

        return True

    def _handle_batch(self, changes: set[tuple[Any, str]]) -> None:
        from .reconcile import run_reconcile

        dirty_fs_workspaces: set[str] = set()
        dirty_media_workspaces: set[str] = set()
        dirty_agents = False
        dirty_guides = False
        dirty_web_apps = False

        ag_home_l = str(ANTIGRAVITY_HOME).lower()
        ag_cli_l = str(ANTIGRAVITY_CLI_HOME).lower()
        cx_home_l = str(CODEX_HOME).lower()

        for _, path_str in changes:
            p = Path(path_str)
            low = str(p).lower()
            ext_l = p.suffix.lower()
            if p.name.lower() == DIRTY_QUEUE_PATH.name.lower() and p.parent == ATLAS_HOME:
                if consume_dirty_queue():
                    dirty_agents = True
                continue
            if p.parent == GUIDES_DIR and ext_l == ".md":
                dirty_guides = True
                continue
            if low.startswith(ag_home_l) or low.startswith(ag_cli_l) or low.startswith(cx_home_l):
                if ext_l in _WEB_APP_EXTS:
                    dirty_web_apps = True
                else:
                    dirty_agents = True
                continue
            for ws_id, root in self._corpus_roots:
                try:
                    p.relative_to(root)
                    dirty_fs_workspaces.add(ws_id)
                    if ext_l == ".md":
                        dirty_guides = True
                    if ext_l in _WEB_APP_EXTS:
                        dirty_web_apps = True
                    if ext_l in _MEDIA_TRIGGER_EXTS:
                        dirty_media_workspaces.add(ws_id)
                    break
                except ValueError:
                    continue

        if not dirty_fs_workspaces and not dirty_agents and not dirty_guides and not dirty_web_apps:
            return

        with self._state_lock:
            self._pending_fs.update(dirty_fs_workspaces)
            self._pending_media.update(dirty_media_workspaces)
            if dirty_agents:
                self._pending_agents = True
            if dirty_guides:
                self._pending_guides = True
            if dirty_web_apps:
                self._pending_web_apps = True

        self._drain_due_scopes()

    def _schedule_deferred_flush(self, delay_s: float) -> None:
        if self._stop_event.is_set():
            return
        wait_s = max(1.0, float(delay_s))
        with self._state_lock:
            if self._flush_timer is not None and self._flush_timer.is_alive():
                return
            t = threading.Timer(wait_s, self._drain_due_scopes)
            t.daemon = True
            t.name = "ResearchAtlasWatcherFlush"
            self._flush_timer = t
            t.start()

    def _drain_due_scopes(self) -> None:
        if self._stop_event.is_set():
            return
        from .reconcile import run_reconcile

        now_m = time.monotonic()
        run_fs: set[str] = set()
        run_media_ws: set[str] = set()
        run_agents = False
        run_guides = False
        run_web_apps = False
        next_delay: float | None = None

        def _is_due(key: str, cd: float) -> bool:
            nonlocal next_delay
            last = self._last_run_mono.get(key, 0.0)
            rem = (last + cd) - now_m
            if rem <= 0.0:
                return True
            if next_delay is None or rem < next_delay:
                next_delay = rem
            return False

        with self._state_lock:
            self._flush_timer = None
            for ws_id in list(self._pending_fs):
                if _is_due(f"fs:{ws_id}", self.SCOPE_COOLDOWN_S["fs"]):
                    run_fs.add(ws_id)
                    self._pending_fs.discard(ws_id)
                    if ws_id in self._pending_media:
                        if _is_due(f"media:{ws_id}", self.SCOPE_COOLDOWN_S["media"]):
                            run_media_ws.add(ws_id)
                            self._pending_media.discard(ws_id)
            for ws_id in list(self._pending_media):
                if ws_id not in run_fs and _is_due(f"media:{ws_id}", self.SCOPE_COOLDOWN_S["media"]):
                    run_fs.add(ws_id)
                    run_media_ws.add(ws_id)
                    self._pending_media.discard(ws_id)
            if self._pending_guides and _is_due("guides", self.SCOPE_COOLDOWN_S["guides"]):
                run_guides = True
                self._pending_guides = False
            if self._pending_agents and _is_due("agents", self.SCOPE_COOLDOWN_S["agents"]):
                run_agents = True
                self._pending_agents = False
            if self._pending_web_apps and _is_due("web_apps", self.SCOPE_COOLDOWN_S["web_apps"]):
                run_web_apps = True
                self._pending_web_apps = False

        if not run_fs and not run_guides and not run_agents and not run_web_apps:
            if next_delay is not None:
                self._schedule_deferred_flush(next_delay)
            return

        with self._run_lock:
            results: dict[str, Any] = {}
            try:
                for ws_id in sorted(run_fs):
                    do_media = ws_id in run_media_ws
                    results[f"fs:{ws_id}"] = run_reconcile(
                        scope="fs",
                        workspace_id=ws_id,
                        run_media=do_media,
                        db_path=self.db_path,
                    )
                    fin = time.monotonic()
                    self._last_run_mono[f"fs:{ws_id}"] = fin
                    if do_media:
                        self._last_run_mono[f"media:{ws_id}"] = fin
                if run_guides:
                    from .guides_store import scan_and_sync_guides

                    gconn = get_connection(self.db_path)
                    try:
                        results["guides"] = scan_and_sync_guides(gconn)
                    finally:
                        gconn.close()
                    self._last_run_mono["guides"] = time.monotonic()
                if run_agents:
                    results["agents"] = run_reconcile(
                        scope="agents",
                        run_media=False,
                        db_path=self.db_path,
                    )
                    try:
                        from .apps_hub import repair_exchange_placeholder_titles

                        aconn = get_connection(self.db_path)
                        aconn.execute("PRAGMA busy_timeout = 30000;")
                        try:
                            repaired = repair_exchange_placeholder_titles(aconn)
                            if repaired > 0:
                                results["repaired_exchange_titles"] = repaired
                        finally:
                            aconn.close()
                    except Exception:
                        pass
                    self._last_run_mono["agents"] = time.monotonic()
                if run_web_apps:
                    from .apps_hub import sync_web_apps

                    wconn = get_connection(self.db_path)
                    wconn.execute("PRAGMA busy_timeout = 30000;")
                    try:
                        wa_res = sync_web_apps(
                            wconn,
                            db_path=self.db_path,
                            queue_previews=True,
                            force_previews=False,
                        )
                        results["web_apps"] = {
                            "discovered": wa_res.get("discovered", 0),
                            "added": wa_res.get("added", 0),
                            "updated": wa_res.get("updated", 0),
                            "queued_previews": wa_res.get("queued_previews", 0),
                        }
                    finally:
                        wconn.close()
                    self._last_run_mono["web_apps"] = time.monotonic()
                if self.on_update is not None:
                    self.on_update(results)
            except Exception as exc:
                logger.warning("AtlasWatcher incremental reconcile error: %s", exc)

        if next_delay is not None and not self._stop_event.is_set():
            self._schedule_deferred_flush(next_delay)

    def _loop(self) -> None:
        try:
            from watchfiles import watch
        except ImportError:
            logger.warning("watchfiles not installed; AtlasWatcher staying idle.")
            self._running = False
            return

        targets = self._collect_watch_targets()
        if not targets:
            self._running = False
            return

        self._running = True
        try:
            for changes in watch(
                *targets,
                debounce=self.debounce_ms,
                step=500,
                stop_event=self._stop_event,
                watch_filter=self._watch_filter,
                recursive=True,
                raise_interrupt=False,
            ):
                if self._stop_event.is_set():
                    break
                if changes:
                    self._handle_batch(changes)
        except Exception as exc:
            logger.warning("AtlasWatcher loop terminated: %s", exc)
        finally:
            self._running = False

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="ResearchAtlasWatcher", daemon=True)
        self._thread.start()
        # Brief settle so is_running reflects started state cleanly
        deadline = time.perf_counter() + 0.3
        while not self._running and time.perf_counter() < deadline and self._thread.is_alive():
            time.sleep(0.02)

    def stop(self) -> None:
        self._stop_event.set()
        with self._state_lock:
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._running = False
