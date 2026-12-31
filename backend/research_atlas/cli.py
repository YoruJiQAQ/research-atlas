"""Deterministic --json CLI exposing all 10 Research Atlas subcommands (ARCHITECTURE.md §6)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from .api import (
    _fallback_apply_project_action,
    create_app,
    query_media_list,
    query_project_detail,
    query_projects,
    query_session_timeline,
    serialize_anchor,
    serialize_conversation,
    serialize_file,
    serialize_media,
    serialize_project,
)
from .config import (
    AGENTS_CORE_MD_PATH,
    API_HOST,
    API_PORT,
    ATLAS_MAP_PATH,
    DEFAULT_DB_PATH,
    DIRTY_QUEUE_PATH,
    ensure_atlas_dirs,
    get_optional_skills,
    get_workspace_groups,
    is_optional_module_enabled,
    is_privacy_excluded,
    load_settings,
    normalize_optional_modules,
    normalize_optional_skills,
)
from .onboarding import (
    discover_local_project_dirs,
    generate_agent_init_prompt,
    get_onboarding_status,
)
from .project_entries import (
    generate_entries_agent_prompt,
    merge_project_entries,
    patch_project_entry,
    query_project_entries,
    reset_project_entry,
    upsert_project_entry,
)
from .extractors import extract_file_content
from .guides_store import (
    delete_archive_guide,
    list_archive_guides,
    scan_and_sync_guides,
    upsert_archive_guide,
)
from .apps_hub import (
    get_compute_console_state,
    list_project_web_apps,
    sync_web_apps,
)
from .compute_broker import (
    claim_compute_job,
    recommend_compute_target,
    release_compute_job,
    update_compute_job,
    watch_compute_job,
)
from .media_indexer import build_embeddings, index_media_for_workspace
from .schema import get_connection, init_db, utc_now_iso
from .search_engine import locate_sessions, unified_search


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _resolve_db(db_arg: str | None) -> Path:
    if db_arg:
        return Path(db_arg)
    env_db = os.environ.get("RESEARCH_ATLAS_DB")
    if env_db:
        return Path(env_db)
    return DEFAULT_DB_PATH


def _open_db(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    if not db_path.exists():
        if read_only:
            raise FileNotFoundError(str(db_path))
        init_db(db_path)
    return get_connection(db_path, read_only=read_only)


# ---------------------------------------------------------------------------
# Subcommand 1: index
# ---------------------------------------------------------------------------


def _cmd_index(args: argparse.Namespace, db_path: Path) -> int:
    t0 = time.perf_counter()
    scope = args.scope
    stats: dict[str, Any] = {}

    if scope == "all":
        try:
            from .reconcile import run_reconcile  # type: ignore[import-not-found]

            s_cur = load_settings()
            stats = run_reconcile(
                scope="all",
                workspace_id=args.workspace,
                run_media=True,
                run_ocr=bool(args.ocr),
                run_embeddings=bool(s_cur.get("enable_embeddings", False))
                and is_optional_module_enabled("fastembed", s_cur),
                db_path=db_path,
            )
        except ImportError:
            conn = _open_db(db_path)
            try:
                stats["media"] = index_media_for_workspace(
                    conn, workspace_id=args.workspace, run_ocr=bool(args.ocr), limit=args.limit
                )
            finally:
                conn.close()
    else:
        conn = _open_db(db_path)
        try:
            if scope == "fs":
                from .fs_indexer import scan_workspace  # type: ignore[import-not-found]

                ws_ids = (
                    [args.workspace]
                    if args.workspace
                    else [
                        str(r["id"])
                        for r in conn.execute(
                            "SELECT id FROM workspaces WHERE enabled = 1 AND kind IN ('corpus','external_corpus');"
                        ).fetchall()
                    ]
                )
                stats["workspaces"] = {wid: scan_workspace(conn, wid, extract_text=True) for wid in ws_ids}
            elif scope == "agents":
                from .agent_indexer import index_all_agents  # type: ignore[import-not-found]

                stats["agents"] = index_all_agents(conn)
            elif scope == "media":
                stats["media"] = index_media_for_workspace(
                    conn, workspace_id=args.workspace, run_ocr=bool(args.ocr), limit=args.limit
                )
            elif scope == "embeddings":
                if is_optional_module_enabled("fastembed"):
                    stats["embeddings"] = build_embeddings(conn, limit=args.limit or 500)
                else:
                    stats["embeddings"] = {
                        "enabled": False,
                        "skipped": True,
                        "reason": "optional_module_disabled:fastembed",
                    }
            elif scope == "ranking":
                from .ranking import recompute_ranking  # type: ignore[import-not-found]

                stats["ranking"] = recompute_ranking(conn)
            elif scope == "guides":
                stats["guides"] = scan_and_sync_guides(conn)
            elif scope == "web_apps":
                wa_res = sync_web_apps(conn, db_path=db_path, queue_previews=False, force_previews=False)
                stats["web_apps"] = {k: v for k, v in wa_res.items() if k != "web_apps"}
        finally:
            conn.close()

    _print_json(
        {
            "ok": True,
            "scope": scope,
            "stats": stats,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }
    )
    return 0


# ---------------------------------------------------------------------------
# Subcommand 2: search
# ---------------------------------------------------------------------------


def _cmd_search(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        res = unified_search(
            conn,
            args.query,
            mode=args.mode,
            modality=args.modality,
            project_id=args.project,
            workspace_id=args.workspace,
            domain=args.domain,
            limit=args.limit,
            everything=bool(args.everything),
        )
    finally:
        conn.close()
    _print_json(res)
    return 0


# ---------------------------------------------------------------------------
# Subcommand 3: locate
# ---------------------------------------------------------------------------


def _cmd_locate(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        res = locate_sessions(
            conn,
            args.query,
            agent=args.agent,
            project_id=args.project,
            domain=args.domain,
            limit=args.limit,
        )
    finally:
        conn.close()
    _print_json(res)
    return 0


# ---------------------------------------------------------------------------
# Subcommand 4: project
# ---------------------------------------------------------------------------


def _cmd_project(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        if not args.project_id:
            res = query_projects(conn, domain=args.domain, sort=args.sort)
            _print_json(res)
            return 0

        if args.action:
            try:
                from .ranking import apply_project_action  # type: ignore[import-not-found]

                res = apply_project_action(
                    conn,
                    args.project_id,
                    args.action,
                    snooze_days=args.snooze_days,
                    deadline_at=args.deadline,
                )
            except ImportError:
                res = _fallback_apply_project_action(
                    conn,
                    args.project_id,
                    args.action,
                    snooze_days=args.snooze_days,
                    deadline_at=args.deadline,
                )
            _print_json(res)
            return 0

        detail = query_project_detail(conn, args.project_id)
        if detail is None:
            _print_json({"ok": False, "error": f"Project not found: {args.project_id}"})
            return 1
        _print_json(detail)
        return 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Subcommand 5: media
# ---------------------------------------------------------------------------


def _cmd_media(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        res = query_media_list(
            conn,
            q=args.query,
            modality=args.modality,
            project_id=args.project,
            limit=args.limit,
            offset=args.offset,
        )
    finally:
        conn.close()
    _print_json(res)
    return 0


# ---------------------------------------------------------------------------
# Subcommand 6: timeline
# ---------------------------------------------------------------------------


def _cmd_timeline(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        res = query_session_timeline(
            conn,
            args.session_id,
            around=args.around,
            window=args.window,
            include_full_turns=not bool(args.no_full_turns),
        )
    finally:
        conn.close()
    if res is None:
        _print_json({"ok": False, "error": f"Session not found: {args.session_id}"})
        return 1
    _print_json(res)
    return 0


# ---------------------------------------------------------------------------
# Subcommand 7: detail
# ---------------------------------------------------------------------------


def _fetch_entity_detail(conn: sqlite3.Connection, ref: str) -> dict[str, Any]:
    if ":" in ref:
        kind, eid = ref.split(":", 1)
        kind = kind.strip().lower()
        eid = eid.strip()
    else:
        kind, eid = "file", ref.strip()

    if kind == "file":
        row = conn.execute("SELECT * FROM files WHERE id = ?;", (eid,)).fetchone()
        if row is None:
            return {"entity_kind": "file", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        rec = serialize_file(row)
        if rec["is_excluded"]:
            return {
                "entity_kind": "file",
                "entity_id": eid,
                "title": rec["name"],
                "project_id": rec["project_id"],
                "metadata": {"excluded": True, "exclude_reason": rec["exclude_reason"]},
                "content": "",
                "links": [],
            }
        # Fetch full indexed body from search_docs or extract bounded text on demand
        sd = conn.execute(
            "SELECT body FROM search_docs WHERE entity_kind = 'file' AND entity_id = ?;", (eid,)
        ).fetchone()
        content = str(sd["body"]) if sd and sd["body"] else rec["extracted_text_preview"]
        if not content and Path(rec["abs_path"]).exists():
            ext_res = extract_file_content(Path(rec["abs_path"]), rec["ext"], rel_path=rec["rel_path"])
            content = ext_res.get("body") or ext_res.get("preview") or ""
        return {
            "entity_kind": "file",
            "entity_id": eid,
            "title": rec["name"],
            "project_id": rec["project_id"],
            "metadata": {
                "rel_path": rec["rel_path"],
                "abs_path": rec["abs_path"],
                "archetype": rec["archetype"],
                "modality": rec["modality"],
                "verification_tier": rec["verification_tier"],
                "verify_weight": rec["verify_weight"],
                "is_canonical": rec["is_canonical"],
                "size_bytes": rec["size_bytes"],
                "mtime_iso": rec["mtime_iso"],
                "one_line_abstract": rec["one_line_abstract"],
                **rec["metadata"],
            },
            "content": content[:8000],
            "links": [Path(rec["abs_path"]).as_uri()] if rec["abs_path"] else [],
        }

    if kind == "slide":
        row = conn.execute(
            """
            SELECT s.*, f.name AS file_name, f.rel_path, f.abs_path, f.is_excluded
            FROM ppt_slides s
            JOIN files f ON f.id = s.file_id
            WHERE s.id = ?;
            """,
            (eid,),
        ).fetchone()
        if row is None or int(row["is_excluded"] or 0) == 1:
            return {"entity_kind": "slide", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        content = "\n\n".join(
            p
            for p in (row["body_text"], f"Notes:\n{row['speaker_notes']}" if row["speaker_notes"] else "", row["tables_text"])
            if p
        )
        return {
            "entity_kind": "slide",
            "entity_id": eid,
            "title": str(row["title"] or f"{row['file_name']} Slide {row['slide_no']}"),
            "project_id": str(row["project_id"]) if row["project_id"] else None,
            "metadata": {
                "file_id": str(row["file_id"]),
                "file_name": str(row["file_name"]),
                "slide_no": int(row["slide_no"]),
                "rel_path": str(row["rel_path"]),
                "abs_path": str(row["abs_path"]),
            },
            "content": content[:8000],
            "links": [Path(str(row["abs_path"])).as_uri()] if row["abs_path"] else [],
        }

    if kind == "media":
        row = conn.execute(
            """
            SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes, f.is_excluded
            FROM media_assets m
            JOIN files f ON f.id = m.file_id
            WHERE m.id = ?;
            """,
            (eid,),
        ).fetchone()
        if row is None or int(row["is_excluded"] or 0) == 1:
            return {"entity_kind": "media", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        rec = serialize_media(row)
        content = "\n".join(
            p for p in (rec["inherited_caption"], rec["ocr_text"], rec["vlm_caption"]) if p
        )
        return {
            "entity_kind": "media",
            "entity_id": eid,
            "title": rec["name"],
            "project_id": rec["project_id"],
            "metadata": rec,
            "content": content[:4000],
            "links": [Path(rec["abs_path"]).as_uri(), rec["thumb_url"]] if rec["abs_path"] else [rec["thumb_url"]],
        }

    if kind == "anchor":
        row = conn.execute(
            """
            SELECT a.*, c.native_id AS native_conversation_id, c.title AS conversation_title,
                   c.deep_link_uri, p.name AS project_name
            FROM conversation_anchors a
            JOIN conversations c ON c.id = a.conversation_id
            LEFT JOIN projects p ON p.id = a.project_id
            WHERE a.id = ?;
            """,
            (eid,),
        ).fetchone()
        if row is None:
            return {"entity_kind": "anchor", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        rec = serialize_anchor(row)
        links = [rec["deep_link_uri"]] if rec["deep_link_uri"] else []
        links.extend(rec["linked_paths"][:8])
        return {
            "entity_kind": "anchor",
            "entity_id": eid,
            "title": rec["title"] or rec["conversation_title"],
            "project_id": rec["project_id"],
            "metadata": rec,
            "content": f"{rec['summary']}\n\n{rec['excerpt']}".strip()[:6000],
            "links": links,
        }

    if kind == "conversation":
        row = conn.execute(
            """
            SELECT c.*, p.name AS project_name,
                   (SELECT COUNT(*) FROM conversation_anchors a WHERE a.conversation_id = c.id) AS anchor_count
            FROM conversations c
            LEFT JOIN projects p ON p.id = c.project_id
            WHERE c.id = ? OR c.native_id = ?
            LIMIT 1;
            """,
            (eid, eid),
        ).fetchone()
        if row is None:
            return {"entity_kind": "conversation", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        rec = serialize_conversation(row)
        return {
            "entity_kind": "conversation",
            "entity_id": rec["id"],
            "title": rec["title"],
            "project_id": rec["project_id"],
            "metadata": rec,
            "content": rec["preview"][:4000],
            "links": [rec["deep_link_uri"]] if rec["deep_link_uri"] else [],
        }

    if kind == "project":
        detail = query_project_detail(conn, eid)
        if detail is None:
            return {"entity_kind": "project", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        p = detail["project"]
        links = [cf["abs_path"] for cf in detail["canonical_files"][:8]]
        return {
            "entity_kind": "project",
            "entity_id": p["id"],
            "title": p["name"],
            "project_id": p["id"],
            "metadata": p,
            "content": p["summary"],
            "links": links,
        }

    if kind == "guide":
        row = conn.execute("SELECT * FROM archive_guides WHERE id = ? OR slug = ? LIMIT 1;", (eid, eid)).fetchone()
        if row is None:
            return {"entity_kind": "guide", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        items = list_archive_guides(conn, include_content=True, limit=120)
        rec = next((g for g in items if g["id"] == str(row["id"])), None)
        if rec is None:
            return {"entity_kind": "guide", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        links = [x for x in (rec.get("file_uri"), rec.get("source_session_uri")) if x]
        return {
            "entity_kind": "guide",
            "entity_id": rec["id"],
            "title": rec["title"],
            "project_id": rec["project_id"],
            "metadata": {k: v for k, v in rec.items() if k != "content_md"},
            "content": str(rec.get("content_md") or "")[:16000],
            "links": links,
        }

    if kind == "web_app":
        full = list_project_web_apps(conn, include_hidden=True, limit=300, auto_sync_if_empty=False)
        rec = next((x for x in full["items"] if x["id"] == eid or x.get("file_id") == eid), None)
        if rec is None:
            return {"entity_kind": "web_app", "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": "not_found"}, "content": "", "links": []}
        links = [x for x in (Path(rec["abs_path"]).as_uri() if rec.get("abs_path") else None, rec.get("source_session_uri"), rec.get("serve_url")) if x]
        return {
            "entity_kind": "web_app",
            "entity_id": rec["id"],
            "title": rec["title"],
            "project_id": rec["project_id"],
            "metadata": rec,
            "content": rec["summary"],
            "links": links,
        }

    return {"entity_kind": kind, "entity_id": eid, "title": "", "project_id": None, "metadata": {"error": f"unsupported_kind:{kind}"}, "content": "", "links": []}


def _cmd_detail(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        items = [_fetch_entity_detail(conn, ref) for ref in args.refs]
    finally:
        conn.close()
    _print_json({"items": items})
    return 0


# ---------------------------------------------------------------------------
# Subcommand 8: context-hook (Antigravity SessionStart / PreInvocation / Stop)
# ---------------------------------------------------------------------------


def _inject_steps_payload(msg: str) -> dict[str, Any]:
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def _cmd_context_hook(args: argparse.Namespace, db_path: Path) -> int:
    """Emit exact Antigravity hook JSON (`{}` or `injectSteps`), always fail-open exit 0."""
    try:
        raw_in = sys.stdin.read().strip() if not sys.stdin.isatty() else "{}"
        payload = json.loads(raw_in) if raw_in else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    event = args.event

    try:
        if event == "Stop":
            term = str(payload.get("terminationReason") or "")
            cont = bool(payload.get("continuationActive", False))
            if term == "NO_TOOL_CALL" and not cont:
                ensure_atlas_dirs()
                entry = {
                    "conversationId": payload.get("conversationId") or payload.get("sessionId") or "",
                    "transcriptPath": payload.get("transcriptPath") or "",
                    "ts": utc_now_iso(),
                }
                with DIRTY_QUEUE_PATH.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            _print_json({})
            return 0

        if not db_path.exists():
            _print_json({})
            return 0

        conn = _open_db(db_path, read_only=True)
        try:
            if event == "SessionStart":
                cand_paths: list[str] = []
                if payload.get("cwd"):
                    cand_paths.append(str(payload["cwd"]))
                for wp in payload.get("workspacePaths") or []:
                    cand_paths.append(str(wp))

                norm_cands = [p.replace("\\", "/").lower().rstrip("/") for p in cand_paths if p]
                if not norm_cands:
                    _print_json({})
                    return 0

                # Match workspace + project_paths
                ws_rows = conn.execute(
                    "SELECT id, root_path, domain FROM workspaces WHERE enabled = 1 AND domain IN ('research', 'general');"
                ).fetchall()
                matched_ws = None
                rel_tail = ""
                for wr in ws_rows:
                    wr_norm = str(wr["root_path"]).replace("\\", "/").lower().rstrip("/")
                    for cp in norm_cands:
                        if cp == wr_norm or cp.startswith(wr_norm + "/"):
                            matched_ws = wr
                            rel_tail = cp[len(wr_norm) :].lstrip("/")
                            break
                    if matched_ws:
                        break

                if matched_ws is None:
                    _print_json({})
                    return 0

                # Pick best matching project
                proj_row = None
                if rel_tail:
                    pp_rows = conn.execute(
                        "SELECT project_id, rel_path, match_priority FROM project_paths WHERE workspace_id = ? ORDER BY match_priority ASC;",
                        (str(matched_ws["id"]),),
                    ).fetchall()
                    for pp in pp_rows:
                        prp = str(pp["rel_path"]).replace("\\", "/").lower().strip("/")
                        if prp and (rel_tail == prp or rel_tail.startswith(prp + "/") or prp.startswith(rel_tail + "/")):
                            proj_row = conn.execute(
                                "SELECT id, name, status, summary, open_loops_json FROM projects WHERE id = ?;",
                                (str(pp["project_id"]),),
                            ).fetchone()
                            if proj_row:
                                break

                lines = ["[Research Atlas] Read-only workspace context (never move/modify indexed user files):"]
                if proj_row:
                    lines.append(f"- Project: {proj_row['name']} (`{proj_row['id']}`, status={proj_row['status']})")
                    if proj_row["summary"]:
                        lines.append(f"- Summary: {str(proj_row['summary'])[:200]}")
                    canon = conn.execute(
                        "SELECT name, abs_path FROM files WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 1 ORDER BY verify_weight DESC, mtime_ns DESC LIMIT 4;",
                        (str(proj_row["id"]),),
                    ).fetchall()
                    if canon:
                        lines.append("- Canonical files: " + "; ".join(f"{r['name']} ({Path(str(r['abs_path'])).as_uri()})" for r in canon))
                    sess = conn.execute(
                        "SELECT title, deep_link_uri FROM conversations WHERE project_id = ? ORDER BY last_modified_at DESC LIMIT 3;",
                        (str(proj_row["id"]),),
                    ).fetchall()
                    if sess:
                        lines.append("- Recent sessions: " + "; ".join(f"{r['title'][:60]} ({r['deep_link_uri']})" for r in sess))
                else:
                    top_p = conn.execute(
                        "SELECT p.id, p.name, p.status FROM projects p LEFT JOIN ranking_state r ON r.project_id = p.id WHERE p.domain IN ('research', 'general') AND p.status != 'archived' ORDER BY COALESCE(r.s_main, 0) DESC LIMIT 4;"
                    ).fetchall()
                    if not top_p:
                        _print_json({})
                        return 0
                    lines.append("- Active projects: " + "; ".join(f"{r['name']} (`{r['id']}`)" for r in top_p))

                msg = "\n".join(lines)[:1100]
                _print_json(_inject_steps_payload(msg))
                return 0

            if event == "PreInvocation":
                inv_num = payload.get("invocationNum", 0)
                if inv_num != 0:
                    _print_json({})
                    return 0
                user_in = str(payload.get("lastUserInput") or payload.get("prompt") or "").strip()
                if len(user_in) < 12:
                    _print_json({})
                    return 0

                res = unified_search(conn, user_in, mode="local", domain="research", limit=5)
                hits = res.get("hits") or []
                if not hits:
                    _print_json({})
                    return 0

                lines = ["[Research Atlas] Relevant local memory & canonical pointers:"]
                for h in hits[:4]:
                    ref = h.get("deep_link_uri") or (Path(h["abs_path"]).as_uri() if h.get("abs_path") else h["entity_id"])
                    lines.append(
                        f"- [{h['entity_kind']}|{h.get('project_id') or 'research'}] {h['title'][:80]} -> {ref} :: {h['snippet'][:140]}"
                    )
                msg = "\n".join(lines)[:1300]
                _print_json(_inject_steps_payload(msg))
                return 0
        finally:
            conn.close()
    except Exception:
        pass

    _print_json({})
    return 0


# ---------------------------------------------------------------------------
# Subcommand 9: serve
# ---------------------------------------------------------------------------


def _cmd_serve(args: argparse.Namespace, db_path: Path) -> int:
    import uvicorn

    app = create_app(db_path=db_path, enable_watcher=not bool(args.no_watcher))
    uvicorn.run(app, host=args.host, port=int(args.port), log_level="info")
    return 0


# ---------------------------------------------------------------------------
# Subcommand 10: reconcile
# ---------------------------------------------------------------------------


def _export_fallback_maps(conn: sqlite3.Connection) -> tuple[Path, Path]:
    ensure_atlas_dirs()
    projs = query_projects(conn, domain="research", sort="s_main")["items"]
    map_obj = {
        "generated_at": utc_now_iso(),
        "projects": [
            {
                "id": p["id"],
                "name": p["name"],
                "status": p["status"],
                "file_count": p["file_count"],
                "last_activity_at": p["last_activity_at"],
            }
            for p in projs
        ],
    }
    ATLAS_MAP_PATH.write_text(json.dumps(map_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        "# Research Atlas Core Map",
        "",
        "- Strictly READ-ONLY on indexed user workspaces.",
        f"- Full map: `{ATLAS_MAP_PATH}`",
        "",
        "## Top Active Projects",
    ]
    for p in projs[:10]:
        md_lines.append(f"- `{p['id']}` — {p['name']} ({p['status']}, {p['file_count']} files)")
    AGENTS_CORE_MD_PATH.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return ATLAS_MAP_PATH, AGENTS_CORE_MD_PATH


def _cmd_reconcile(args: argparse.Namespace, db_path: Path) -> int:
    t0 = time.perf_counter()
    try:
        from .reconcile import run_reconcile  # type: ignore[import-not-found]

        rec_res = run_reconcile(
            scope="fs" if args.workspace else "all",
            workspace_id=args.workspace,
            run_media=not bool(args.no_media),
            run_ocr=bool(args.ocr),
            run_embeddings=bool(args.embeddings) and is_optional_module_enabled("fastembed"),
            db_path=db_path,
        )
        stats = rec_res.get("stats", rec_res)
        atlas_map_p = str(rec_res.get("atlas_map_path") or ATLAS_MAP_PATH)
        agents_core_p = str(rec_res.get("agents_core_path") or AGENTS_CORE_MD_PATH)
    except ImportError:
        conn = _open_db(db_path)
        try:
            stats = {}
            if not args.no_media:
                stats["media"] = index_media_for_workspace(conn, workspace_id=args.workspace, run_ocr=bool(args.ocr))
            if args.embeddings:
                stats["embeddings"] = build_embeddings(conn, limit=500)
            mp, ap = _export_fallback_maps(conn)
            atlas_map_p, agents_core_p = str(mp), str(ap)
        finally:
            conn.close()

    _print_json(
        {
            "ok": True,
            "stats": stats,
            "atlas_map_path": atlas_map_p,
            "agents_core_path": agents_core_p,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }
    )
    return 0


def _cmd_papers(args: argparse.Namespace, db_path: Path) -> int:
    from .paper_library import maintain_paper_library

    conn = _open_db(db_path)
    try:
        res = maintain_paper_library(
            conn,
            action=str(args.action),
            parser=str(args.parser),
            embed=not bool(args.no_embed),
            limit=args.limit,
        )
        _print_json(res)
        return 0 if res.get("ok", True) else 1
    finally:
        conn.close()


def _cmd_guides(args: argparse.Namespace, db_path: Path) -> int:
    conn = _open_db(db_path)
    try:
        act = str(args.action or "list").lower()
        if act == "sync":
            res = scan_and_sync_guides(conn)
            _print_json(res)
            return 0
        if act == "delete":
            if not args.guide_id:
                _print_json({"ok": False, "error": "--guide-id is required for delete"})
                return 1
            ok = delete_archive_guide(conn, str(args.guide_id))
            _print_json({"ok": ok, "guide_id": str(args.guide_id)})
            return 0 if ok else 1
        if act == "save":
            body_text = args.content
            if args.content_file:
                body_text = Path(args.content_file).read_text(encoding="utf-8", errors="replace")
            try:
                saved = upsert_archive_guide(
                    conn,
                    title=args.title,
                    summary=args.summary,
                    category=args.category,
                    triggers=args.triggers,
                    file_path=args.file,
                    content_md=body_text,
                    source_session=args.session,
                    source_step=args.step,
                    project_id=args.project,
                    pinned=bool(args.pinned),
                )
            except Exception as exc:
                _print_json({"ok": False, "error": str(exc)})
                return 1
            _print_json({"ok": True, "guide": saved})
            return 0
        # default: list
        items = list_archive_guides(
            conn,
            query=args.query,
            category=args.category,
            project_id=args.project,
            session_id=args.session,
            include_content=bool(args.with_content),
            limit=int(args.limit or 30),
        )
        _print_json({"ok": True, "total": len(items), "items": items})
        return 0
    finally:
        conn.close()


def _cmd_compute(args: argparse.Namespace, db_path: Path) -> int:
    act = str(args.action or "status").strip().lower()
    eff_job_id = str(args.job_id_pos or args.job_id or "").strip() or None

    if act == "watch":
        if not eff_job_id:
            _print_json({"ok": False, "error": "Provide <job_id> (or --job-id) for compute watch"})
            return 1
        res = watch_compute_job(
            db_path,
            eff_job_id,
            budget_hours=args.budget_hours,
            max_eta_multiplier=args.max_eta_multiplier,
            progress_file=args.progress_file,
            poll_s=float(args.poll),
            timeout_s=float(args.timeout),
        )
        _print_json(res)
        return 0 if res.get("ok") else 1

    conn = _open_db(db_path)
    try:
        if act == "status":
            _print_json(get_compute_console_state(conn))
            return 0
        if act == "recommend":
            res = recommend_compute_target(
                conn,
                workload_type=str(args.type or "long_single_thread"),
                estimated_hours=args.hours,
                parallel_tasks=args.tasks,
                needs_gpu=bool(args.gpu),
            )
            _print_json(res)
            return 0
        if act == "claim":
            if not args.title or not args.target:
                _print_json({"ok": False, "conflict": False, "error": "--title and --target are required for compute claim"})
                return 1
            res = claim_compute_job(
                conn,
                job_id=eff_job_id,
                title=str(args.title),
                project_id=args.project,
                session_id=args.session,
                subagent_id=args.subagent_id,
                target=str(args.target),
                cores=args.cores,
                p_cores=args.p_cores,
                hpc_partition=args.hpc_partition,
                hpc_quota_mb=args.hpc_quota_mb,
                budget_hours=args.budget_hours,
                max_eta_multiplier=float(args.max_eta_multiplier if args.max_eta_multiplier is not None else 2.0),
                progress_file=str(args.progress_file or ""),
                workdir=str(args.workdir or ""),
                pid=args.pid,
                ttl_hours=float(args.ttl_hours if args.ttl_hours is not None else 12.0),
                note=str(args.note or ""),
            )
            _print_json(res)
            if res.get("ok"):
                return 0
            return 2 if res.get("conflict") else 1
        if act == "update":
            if not eff_job_id:
                _print_json({"ok": False, "error": "Provide <job_id> (or --job-id) for compute update"})
                return 1
            res = update_compute_job(
                conn,
                eff_job_id,
                status=args.status,
                pct=args.pct,
                eta_hours=args.eta_hours,
                message=args.message,
                progress_file=args.progress_file,
                pid=args.pid,
                heartbeat=bool(args.heartbeat),
                ttl_hours=args.ttl_hours,
                note=args.note,
            )
            _print_json(res)
            return 0 if res.get("ok") else 1
        if act == "release":
            if not eff_job_id:
                _print_json({"ok": False, "error": "Provide <job_id> (or --job-id) for compute release"})
                return 1
            res = release_compute_job(
                conn,
                eff_job_id,
                status=str(args.status or "completed"),
                message=args.message,
            )
            _print_json(res)
            return 0 if res.get("ok") else 1
        _print_json({"ok": False, "error": f"Unknown compute action: {act}"})
        return 1
    finally:
        conn.close()


def _cmd_onboarding(args: argparse.Namespace, db_path: Path) -> int:
    act = str(args.action or "discover").strip().lower()
    if act == "status":
        conn = _open_db(db_path)
        try:
            _print_json(get_onboarding_status(conn))
            return 0
        finally:
            conn.close()

    if act == "discover":
        conn = _open_db(db_path) if db_path.exists() else None
        try:
            res = discover_local_project_dirs(conn)
            _print_json(res)
            return 0
        finally:
            if conn is not None:
                conn.close()

    if act == "prompt":
        settings = load_settings()
        selected_dirs: list[dict[str, Any]] = []
        if args.dirs:
            for d in args.dirs:
                p = Path(str(d))
                selected_dirs.append(
                    {
                        "path": str(p),
                        "name": p.name or str(p),
                        "source": "custom",
                        "domain": "general",
                    }
                )
        elif db_path.exists():
            conn = _open_db(db_path, read_only=True)
            try:
                rows = conn.execute(
                    "SELECT label, root_path, domain FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus') ORDER BY created_at ASC;"
                ).fetchall()
                for r in rows:
                    selected_dirs.append(
                        {
                            "path": str(r["root_path"]),
                            "name": str(r["label"]),
                            "source": "custom",
                            "domain": str(r["domain"] or "general"),
                        }
                    )
            finally:
                conn.close()

        groups: list[dict[str, Any]] = []
        if args.groups_json:
            try:
                parsed_g = json.loads(args.groups_json)
                if isinstance(parsed_g, list):
                    groups = parsed_g
            except Exception:
                pass
        else:
            groups = get_workspace_groups(settings).get("groups") or []

        modules = normalize_optional_modules(settings.get("optional_modules"))
        if args.modules_json:
            try:
                parsed_m = json.loads(args.modules_json)
                if isinstance(parsed_m, dict):
                    modules = normalize_optional_modules({**modules, **parsed_m})
            except Exception:
                pass

        skills = get_optional_skills(settings)
        if args.skills_json:
            try:
                parsed_sk = json.loads(args.skills_json)
                if isinstance(parsed_sk, dict):
                    skills = normalize_optional_skills({**skills, **parsed_sk})
            except Exception:
                pass

        res = generate_agent_init_prompt(
            {
                "selected_dirs": selected_dirs,
                "mode": args.mode or get_workspace_groups(settings).get("mode", "unified"),
                "groups": groups,
                "optional_modules": modules,
                "optional_skills": skills,
                "language": args.lang,
            }
        )
        _print_json(res)
        return 0

    _print_json({"ok": False, "error": f"Unknown onboarding action: {act}"})
    return 1


def _parse_csv_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    parts = [p.strip() for p in str(raw).split(",") if p.strip()]
    return parts


def _cmd_entries(args: argparse.Namespace, db_path: Path) -> int:
    act = str(args.action or "list").strip().lower()
    project_id = str(args.project_id or "").strip()
    if not project_id:
        _print_json({"ok": False, "error": "project_id is required"})
        return 1

    if act == "list":
        conn = _open_db(db_path, read_only=db_path.exists())
        try:
            res = query_project_entries(
                conn,
                project_id,
                include_archived=not bool(args.no_archived),
                include_process=bool(args.include_process),
            )
            if res is None:
                _print_json({"ok": False, "error": f"Project not found: {project_id}"})
                return 1
            _print_json(res)
            return 0
        finally:
            conn.close()

    if act == "prompt":
        conn = _open_db(db_path, read_only=db_path.exists())
        try:
            res = generate_entries_agent_prompt(conn, project_id)
            if res is None:
                _print_json({"ok": False, "error": f"Project not found: {project_id}"})
                return 1
            _print_json(res)
            return 0
        finally:
            conn.close()

    conn = _open_db(db_path, read_only=False)
    try:
        if act == "upsert":
            if not args.title:
                _print_json({"ok": False, "error": "--title is required for entries upsert"})
                return 1
            res = upsert_project_entry(
                conn,
                project_id,
                title=str(args.title),
                entry_key=args.entry_key,
                summary=args.summary,
                kind=args.kind,
                file_ids=_parse_csv_arg(args.file_ids),
                session_ids=_parse_csv_arg(args.session_ids),
                human_note=args.note,
                is_pinned=True if args.pin else None,
                is_verified=True if args.verify else None,
                is_archived=True if args.archive else None,
                origin=str(args.origin or "agent"),
                force=bool(args.force),
            )
            _print_json(res)
            return 0
        if act == "patch":
            if not args.entry_id:
                _print_json({"ok": False, "error": "--entry-id is required for entries patch"})
                return 1
            res = patch_project_entry(
                conn,
                project_id,
                str(args.entry_id),
                title=args.title,
                summary=args.summary,
                human_note=args.note,
                kind=args.kind,
                is_pinned=True if args.pin else None,
                is_verified=True if args.verify else None,
                is_archived=True if args.archive else None,
                add_file_ids=_parse_csv_arg(args.file_ids),
                add_session_ids=_parse_csv_arg(args.session_ids),
                origin=str(args.origin or "agent"),
                force=bool(args.force),
            )
            _print_json(res)
            return 0
        if act == "merge":
            src_ids = _parse_csv_arg(args.sources) or []
            if not args.target or not src_ids:
                _print_json({"ok": False, "error": "--target and --sources are required for entries merge"})
                return 1
            res = merge_project_entries(
                conn,
                project_id,
                source_entry_ids=src_ids,
                target_entry_id=str(args.target),
                title=args.title,
                summary=args.summary,
                origin=str(args.origin or "agent"),
            )
            _print_json(res)
            return 0
        if act == "reset":
            if not args.entry_id:
                _print_json({"ok": False, "error": "--entry-id is required for entries reset"})
                return 1
            res = reset_project_entry(conn, project_id, str(args.entry_id))
            _print_json(res)
            return 0
        _print_json({"ok": False, "error": f"Unknown entries action: {act}"})
        return 1
    except (KeyError, ValueError) as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Argument Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", dest="db_sub", default=None, help="Override path to atlas.db")
    common.add_argument("--json", action="store_true", default=True, help="Output deterministic UTF-8 JSON")

    parser = argparse.ArgumentParser(
        prog="research-atlas",
        description="Research Atlas deterministic CLI (all 10 subcommands emit UTF-8 JSON).",
    )
    parser.add_argument("--db", dest="db_top", default=None, help="Override path to atlas.db")

    sub = parser.add_subparsers(dest="command", required=True)

    # 1. index
    p_idx = sub.add_parser("index", parents=[common], help="Run indexing for a scope")
    p_idx.add_argument("--scope", choices=("all", "fs", "agents", "media", "embeddings", "ranking", "guides", "web_apps"), default="all")
    p_idx.add_argument("--workspace", default=None)
    p_idx.add_argument("--ocr", action="store_true", default=False)
    p_idx.add_argument("--limit", type=int, default=None)

    # 2. search
    p_srch = sub.add_parser("search", parents=[common], help="Unified local / DeepSeek search")
    p_srch.add_argument("query")
    p_srch.add_argument("--mode", choices=("local", "deepseek"), default="local")
    p_srch.add_argument("--modality", choices=("all", "doc", "code", "slide", "media", "session", "data", "project"), default="all")
    p_srch.add_argument("--project", default=None)
    p_srch.add_argument("--workspace", default=None)
    p_srch.add_argument("--domain", choices=("research", "general", "all"), default="research")
    p_srch.add_argument("--limit", type=int, default=15)
    p_srch.add_argument("--everything", action="store_true", default=False)

    # 3. locate
    p_loc = sub.add_parser("locate", parents=[common], help="Locate past Antigravity/Codex reasoning pivots")
    p_loc.add_argument("query")
    p_loc.add_argument("--agent", choices=("all", "antigravity", "codex"), default="all")
    p_loc.add_argument("--project", default=None)
    p_loc.add_argument("--domain", choices=("research", "general", "all"), default="research")
    p_loc.add_argument("--limit", type=int, default=10)

    # 4. project
    p_proj = sub.add_parser("project", parents=[common], help="List, inspect, or act on projects")
    p_proj.add_argument("project_id", nargs="?", default=None)
    p_proj.add_argument("--action", choices=("snooze", "resume", "archive", "pin", "unpin", "set_deadline"), default=None)
    p_proj.add_argument("--snooze-days", type=int, default=14)
    p_proj.add_argument("--deadline", default=None)
    p_proj.add_argument("--domain", choices=("research", "general", "all"), default="research")
    p_proj.add_argument("--sort", choices=("s_main", "s_resurf", "last_activity", "size"), default="s_main")

    # 5. media
    p_med = sub.add_parser("media", parents=[common], help="Query microscopy, plots, and figures")
    p_med.add_argument("query", nargs="?", default=None)
    p_med.add_argument("--modality", choices=("all", "sem", "tem", "fib", "om", "ebsd", "plot", "figure", "cad"), default="all")
    p_med.add_argument("--project", default=None)
    p_med.add_argument("--limit", type=int, default=20)
    p_med.add_argument("--offset", type=int, default=0)

    # 6. timeline
    p_tl = sub.add_parser("timeline", parents=[common], help="Read chronological session turns around a coordinate")
    p_tl.add_argument("session_id")
    p_tl.add_argument("--around", type=int, default=None)
    p_tl.add_argument("--window", type=int, default=5)
    p_tl.add_argument("--no-full-turns", action="store_true", default=False)

    # 7. detail
    p_det = sub.add_parser("detail", parents=[common], help="Fetch Layer-3 details for entity refs")
    p_det.add_argument("refs", nargs="+", help="Entity refs like file:<id> slide:<id> media:<id> anchor:<id> project:<id>")

    # 8. context-hook
    p_hk = sub.add_parser("context-hook", parents=[common], help="Antigravity lifecycle hook entrypoint")
    p_hk.add_argument("--event", choices=("SessionStart", "PreInvocation", "Stop"), required=True)

    # 9. serve
    p_srv = sub.add_parser("serve", parents=[common], help="Start local FastAPI + static dashboard server")
    p_srv.add_argument("--host", default=API_HOST)
    p_srv.add_argument("--port", type=int, default=API_PORT)
    p_srv.add_argument("--no-watcher", action="store_true", default=False)

    # 10. reconcile
    p_rec = sub.add_parser("reconcile", parents=[common], help="Run full/incremental reconciliation & export maps")
    p_rec.add_argument("--full", action="store_true", default=False)
    p_rec.add_argument("--workspace", default=None)
    p_rec.add_argument("--no-media", action="store_true", default=False)
    p_rec.add_argument("--ocr", action="store_true", default=False)
    p_rec.add_argument("--embeddings", action="store_true", default=False)
    p_rec.add_argument("--export-map", action="store_true", default=True)

    # 11. papers (Zotero IEEE catalog, cached fulltext/figures & vector maintenance)
    p_pap = sub.add_parser("papers", parents=[common], help="Maintain Zotero paper library (status, bootstrap_dsh, sync, refresh)")
    p_pap.add_argument("--action", choices=("status", "bootstrap_dsh", "sync", "refresh"), default="sync")
    p_pap.add_argument("--parser", choices=("auto", "pymupdf", "mineru"), default="auto")
    p_pap.add_argument("--no-embed", action="store_true", default=False)
    p_pap.add_argument("--limit", type=int, default=None)

    # 12. guides (Reusable session summary & remote/workflow usage guide archives)
    p_gd = sub.add_parser("guides", parents=[common], help="List, save, sync, or delete reusable usage/archive guides")
    p_gd.add_argument("--action", choices=("list", "save", "sync", "delete"), default="list")
    p_gd.add_argument("--query", default=None)
    p_gd.add_argument("--category", default=None)
    p_gd.add_argument("--title", default=None)
    p_gd.add_argument("--summary", default=None)
    p_gd.add_argument("--triggers", default=None, help="Comma-separated trigger keywords")
    p_gd.add_argument("--file", default=None, help="Existing Markdown file path to register (read-only on indexed workspaces)")
    p_gd.add_argument("--content", default=None, help="Inline Markdown content to save in Atlas guides store")
    p_gd.add_argument("--content-file", default=None, help="Read Markdown body from a local file path")
    p_gd.add_argument("--session", default=None, help="Source Antigravity/Codex session ID or URI")
    p_gd.add_argument("--step", type=int, default=None)
    p_gd.add_argument("--project", default=None)
    p_gd.add_argument("--pinned", action="store_true", default=False)
    p_gd.add_argument("--with-content", action="store_true", default=False)
    p_gd.add_argument("--guide-id", default=None)
    p_gd.add_argument("--limit", type=int, default=30)

    # 13. compute (Multi-session Compute Ops Broker, lease arbitration & zero-token watchdog)
    p_cmp = sub.add_parser(
        "compute",
        parents=[common],
        help="Multi-session compute broker: status | recommend | claim | update | release | watch",
    )
    p_cmp.add_argument(
        "action",
        choices=("status", "recommend", "claim", "update", "release", "watch"),
    )
    p_cmp.add_argument("job_id_pos", nargs="?", default=None)
    p_cmp.add_argument("--job-id", default=None)
    p_cmp.add_argument("--title", default=None)
    p_cmp.add_argument("--target", choices=("desktop_cpu", "desktop_gpu", "remote_cpu", "hpc_cluster"), default=None)
    p_cmp.add_argument("--cores", type=int, default=None)
    p_cmp.add_argument("--p-cores", dest="p_cores", default=None, help="Comma-separated P-cores (e.g. P0,P2)")
    p_cmp.add_argument(
        "--hpc-partition",
        dest="hpc_partition",
        choices=("debug", "teaching", "parallel_pub_4core_3h", "serial_pub_3h"),
        default=None,
    )
    p_cmp.add_argument("--hpc-quota-mb", dest="hpc_quota_mb", type=int, default=None)
    p_cmp.add_argument("--budget-hours", dest="budget_hours", type=float, default=None)
    p_cmp.add_argument("--max-eta-multiplier", dest="max_eta_multiplier", type=float, default=None)
    p_cmp.add_argument("--progress-file", dest="progress_file", default=None)
    p_cmp.add_argument("--workdir", default=None)
    p_cmp.add_argument("--pid", type=int, default=None)
    p_cmp.add_argument("--ttl-hours", dest="ttl_hours", type=float, default=None)
    p_cmp.add_argument("--session", default=None)
    p_cmp.add_argument("--subagent-id", dest="subagent_id", default=None)
    p_cmp.add_argument("--project", default=None)
    p_cmp.add_argument("--note", default=None)
    p_cmp.add_argument(
        "--type",
        choices=(
            "batch_short_sweep",
            "multithreaded_short",
            "medium_1_3h",
            "medium_3_6h",
            "long_single_thread",
            "gpu_mlip",
        ),
        default="long_single_thread",
    )
    p_cmp.add_argument("--hours", type=float, default=None)
    p_cmp.add_argument("--tasks", type=int, default=None)
    p_cmp.add_argument("--gpu", action="store_true", default=False)
    p_cmp.add_argument("--status", choices=("running", "completed", "cancelled", "failed"), default=None)
    p_cmp.add_argument("--pct", type=float, default=None)
    p_cmp.add_argument("--eta-hours", dest="eta_hours", type=float, default=None)
    p_cmp.add_argument("--message", default=None)
    p_cmp.add_argument("--heartbeat", action="store_true", default=False)
    p_cmp.add_argument("--poll", type=float, default=3.0)
    p_cmp.add_argument("--timeout", type=float, default=3600.0)

    # 14. onboarding (Auto-discover local project dirs & generate Agent initialization prompt)
    p_onb = sub.add_parser(
        "onboarding",
        parents=[common],
        help="Onboarding auto-discovery and Agent initialization prompt generator: discover | prompt | status",
    )
    p_onb.add_argument("action", choices=("discover", "prompt", "status"))
    p_onb.add_argument("--dirs", nargs="*", default=None, help="Directory paths for prompt generation")
    p_onb.add_argument("--mode", choices=("unified", "grouped"), default=None)
    p_onb.add_argument("--groups-json", dest="groups_json", default=None, help="JSON array of workspace group definitions")
    p_onb.add_argument("--modules-json", dest="modules_json", default=None, help="JSON object of optional module toggles")
    p_onb.add_argument("--skills-json", dest="skills_json", default=None, help="JSON object of optional companion skill toggles")
    p_onb.add_argument("--lang", choices=("zh", "en"), default=None)

    # 15. entries (Human-AI collaborative semantic project entries & timeline)
    p_ent = sub.add_parser(
        "entries",
        parents=[common],
        help="Manage Human-AI collaborative project entries: list | upsert | patch | merge | reset | prompt",
    )
    p_ent.add_argument("action", choices=("list", "upsert", "patch", "merge", "reset", "prompt"))
    p_ent.add_argument("project_id")
    p_ent.add_argument("--entry-id", dest="entry_id", default=None)
    p_ent.add_argument("--entry-key", dest="entry_key", default=None)
    p_ent.add_argument("--title", default=None)
    p_ent.add_argument("--summary", default=None)
    p_ent.add_argument("--kind", choices=("workstream", "deliverable", "manual", "dataset", "session_group"), default=None)
    p_ent.add_argument("--file-ids", dest="file_ids", default=None, help="Comma-separated file IDs")
    p_ent.add_argument("--session-ids", dest="session_ids", default=None, help="Comma-separated session IDs")
    p_ent.add_argument("--note", default=None)
    p_ent.add_argument("--pin", action="store_true", default=False)
    p_ent.add_argument("--verify", action="store_true", default=False)
    p_ent.add_argument("--archive", action="store_true", default=False)
    p_ent.add_argument("--target", default=None, help="Target entry ID for merge")
    p_ent.add_argument("--sources", default=None, help="Comma-separated source entry IDs for merge")
    p_ent.add_argument("--origin", choices=("auto", "agent", "human"), default="agent")
    p_ent.add_argument("--force", action="store_true", default=False)
    p_ent.add_argument("--no-archived", dest="no_archived", action="store_true", default=False)
    p_ent.add_argument("--include-process", dest="include_process", action="store_true", default=False)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    db_path = _resolve_db(getattr(args, "db_sub", None) or getattr(args, "db_top", None))

    dispatch = {
        "index": _cmd_index,
        "search": _cmd_search,
        "locate": _cmd_locate,
        "project": _cmd_project,
        "media": _cmd_media,
        "timeline": _cmd_timeline,
        "detail": _cmd_detail,
        "context-hook": _cmd_context_hook,
        "serve": _cmd_serve,
        "reconcile": _cmd_reconcile,
        "papers": _cmd_papers,
        "guides": _cmd_guides,
        "compute": _cmd_compute,
        "onboarding": _cmd_onboarding,
        "entries": _cmd_entries,
    }
    handler = dispatch[args.command]
    return int(handler(args, db_path))


if __name__ == "__main__":
    raise SystemExit(main())
