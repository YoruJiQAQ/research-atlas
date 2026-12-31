"""End-to-end indexing orchestrator and compact atlas-map.json / AGENTS-core.md exporter."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .agent_indexer import index_all_agents
from .config import (
    AGENTS_CORE_MD_PATH,
    ATLAS_MAP_PATH,
    DEFAULT_DB_PATH,
    ensure_atlas_dirs,
    get_default_corpus_workspace_id,
    is_optional_module_enabled,
    load_settings,
)
from .fs_indexer import scan_workspace
from .guides_store import list_archive_guides, scan_and_sync_guides
from .ranking import recompute_ranking
from .relations import build_autonomous_relations
from .schema import get_connection, init_db, utc_now_iso
from .taxonomy import seed_projects


def _atomic_write_text(target: Path, content: str) -> None:
    """Write UTF-8 text atomically via sibling temp file + `os.replace()`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _fmt_size(n_bytes: int) -> str:
    b = float(max(0, n_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if b < 1024.0 or unit == "TiB":
            return f"{b:.1f} {unit}" if unit != "B" else f"{int(b)} B"
        b /= 1024.0
    return f"{b:.1f} TiB"


def export_atlas_artifacts(
    conn: sqlite3.Connection,
    *,
    map_path: Path | None = None,
    agents_md_path: Path | None = None,
) -> tuple[Path, Path]:
    """Generate compact `%LOCALAPPDATA%/ResearchAtlas/atlas-map.json` and `<= 45`-line `AGENTS-core.md`."""
    ensure_atlas_dirs()
    out_map = map_path or ATLAS_MAP_PATH
    out_md = agents_md_path or AGENTS_CORE_MD_PATH
    now_iso = utc_now_iso()

    ws_rows = conn.execute(
        "SELECT id, label, root_path, kind, domain, file_count, total_bytes, last_indexed_at FROM workspaces WHERE enabled = 1;"
    ).fetchall()

    proj_rows = conn.execute(
        """
        SELECT p.id, p.parent_id, p.name, p.short_label, p.summary, p.ownership, p.status, p.domain,
               p.verify_tier, p.is_pinned, p.open_loop_score, p.open_loops_json, p.tags_json,
               p.canonical_file_ids_json, p.file_count, p.active_size_bytes, p.session_count,
               p.last_activity_at,
               r.s_main, r.s_resurf, r.age_days, r.explanation_json
        FROM projects p
        LEFT JOIN ranking_state r ON r.project_id = p.id
        ORDER BY COALESCE(r.s_main, 0) DESC;
        """
    ).fetchall()

    # Load paths and canonical file rel_paths
    paths_by_proj: dict[str, list[str]] = {}
    for r in conn.execute("SELECT project_id, rel_path FROM project_paths ORDER BY match_priority DESC;").fetchall():
        paths_by_proj.setdefault(str(r["project_id"]), []).append(str(r["rel_path"]))

    canon_ids: set[str] = set()
    for p in proj_rows:
        for fid in json.loads(p["canonical_file_ids_json"] or "[]")[:4]:
            canon_ids.add(str(fid))

    file_lookup: dict[str, dict[str, str]] = {}
    if canon_ids:
        placeholders = ",".join("?" for _ in canon_ids)
        for r in conn.execute(
            f"SELECT id, name, rel_path, one_line_abstract FROM files WHERE id IN ({placeholders});",
            tuple(canon_ids),
        ).fetchall():
            file_lookup[str(r["id"])] = {
                "name": str(r["name"]),
                "rel_path": str(r["rel_path"]),
                "abstract": str(r["one_line_abstract"])[:140],
            }

    projects_payload: list[dict[str, Any]] = []
    for p in proj_rows:
        pid = str(p["id"])
        cfiles = [
            file_lookup[fid]
            for fid in json.loads(p["canonical_file_ids_json"] or "[]")[:4]
            if fid in file_lookup
        ]
        projects_payload.append(
            {
                "id": pid,
                "parent_id": p["parent_id"],
                "name": str(p["name"]),
                "short_label": str(p["short_label"]),
                "status": str(p["status"]),
                "domain": str(p["domain"]),
                "ownership": str(p["ownership"]),
                "s_main": round(float(p["s_main"] or 0.0), 4),
                "s_resurf": round(float(p["s_resurf"] or 0.0), 4),
                "age_days": round(float(p["age_days"] or 0.0), 1),
                "open_loop_score": round(float(p["open_loop_score"] or 0.0), 2),
                "open_loops": json.loads(p["open_loops_json"] or "[]")[:3],
                "tags": json.loads(p["tags_json"] or "[]")[:8],
                "paths": paths_by_proj.get(pid, [])[:6],
                "canonical_files": cfiles,
                "file_count": int(p["file_count"] or 0),
                "size_human": _fmt_size(int(p["active_size_bytes"] or 0)),
                "session_count": int(p["session_count"] or 0),
                "last_activity_at": p["last_activity_at"],
            }
        )

    active_radar = [p for p in projects_payload if p["domain"] in ("research", "general")][:6]
    resurf_orbit = sorted(
        (p for p in projects_payload if p["domain"] in ("research", "general") and p["s_resurf"] > 0),
        key=lambda x: x["s_resurf"],
        reverse=True,
    )[:3]

    top_anchors = [
        {
            "id": str(r["id"]),
            "conversation_id": str(r["conversation_id"]),
            "project_id": r["project_id"],
            "agent": str(r["agent"]),
            "kind": str(r["anchor_kind"]),
            "step_index": r["step_index"],
            "rollout_ordinal": r["rollout_ordinal"],
            "title": str(r["title"]),
            "summary": str(r["summary"])[:220],
            "deep_link_uri": str(r["deep_link_uri"]),
        }
        for r in conn.execute(
            """
            SELECT a.id, a.conversation_id, a.project_id, a.agent, a.anchor_kind,
                   a.step_index, a.rollout_ordinal, a.title, a.summary, c.deep_link_uri
            FROM conversation_anchors a
            JOIN conversations c ON c.id = a.conversation_id
            WHERE a.domain IN ('research', 'general') AND a.is_duplicate_branch = 0
            ORDER BY a.hydrated_from_full DESC, a.signal_score DESC, a.created_at DESC
            LIMIT 20;
            """
        ).fetchall()
    ]

    try:
        top_guides = [
            {
                "id": g["id"],
                "title": g["title"],
                "category": g["category"],
                "category_label_zh": g["category_label_zh"],
                "summary": g["summary"][:200],
                "triggers": g["triggers"][:8],
                "file_path": g["file_path"],
                "source_session_uri": g["source_session_uri"],
                "project_id": g["project_id"],
                "is_pinned": g["is_pinned"],
                "updated_at": g["updated_at"],
            }
            for g in list_archive_guides(conn, include_content=False, limit=15)
        ]
    except Exception:
        top_guides = []

    atlas_map = {
        "schema_version": "1.0.0",
        "generated_at": now_iso,
        "workspaces": [dict(r) for r in ws_rows],
        "active_radar": [p["id"] for p in active_radar],
        "resurface_orbit": [p["id"] for p in resurf_orbit],
        "projects": projects_payload,
        "key_anchors": top_anchors,
        "archive_guides": top_guides,
    }
    _atomic_write_text(out_map, json.dumps(atlas_map, ensure_ascii=False, indent=2))

    # Generate concise <= 45-line (< 1.5 KB) AGENTS-core.md pointer
    lines: list[str] = [
        "# Research Atlas — Live Index Pointer",
        f"Updated: {now_iso} | DB: `%LOCALAPPDATA%\\ResearchAtlas\\atlas.db` | Map: `atlas-map.json`",
        "",
        "## Rules",
        "- Indexed user workspaces are STRICTLY READ-ONLY; never move, rename, or modify source files.",
        "- Never read privacy-excluded or secret paths (`.env*`, `*recovery-codes*`, `*credentials*`, `dsh-ssh.json`, `*.pem`, `id_rsa`).",
        "- Call `atlas_search` / `atlas_project_map` / `atlas-ctl.mjs` before scanning folders or re-asking history.",
        "",
        "## Active Radar (Top 5)",
    ]
    for p in active_radar[:5]:
        top_p = p["paths"][0] if p["paths"] else ""
        lines.append(
            f"- **{p['short_label']}** (`{p['id']}`) S={p['s_main']:.2f} | {p['file_count']}f, {p['session_count']}s | `{top_p}`"
        )

    lines.append("")
    lines.append("## Anti-Forgetting Orbit (Dormant)")
    if resurf_orbit:
        for p in resurf_orbit[:3]:
            loop0 = (p["open_loops"][0][:52] + "...") if p["open_loops"] and len(p["open_loops"][0]) > 52 else (p["open_loops"][0] if p["open_loops"] else p["status"])
            lines.append(
                f"- **{p['short_label']}** (`{p['id']}`) {p['age_days']:.0f}d idle, S={p['s_resurf']:.2f} | {loop0}"
            )
    else:
        lines.append("- None currently eligible.")

    lines.extend(
        [
            "",
            "## Lookup (3-Layer)",
            "1. `atlas_search(q)` / `atlas_project_map()`",
            "2. `atlas_timeline(session_id, around=step)`",
            "3. `atlas_detail([\"file:<id>\", \"anchor:<id>\"])` | UI: `http://127.0.0.1:8765`",
        ]
    )

    # Strictly enforce <= 45 lines invariant and write atomically
    final_lines = lines[:45]
    _atomic_write_text(out_md, "\n".join(final_lines) + "\n")

    return out_map, out_md


def run_reconcile(
    scope: str = "all",
    workspace_id: str | None = None,
    run_media: bool = True,
    run_ocr: bool = False,
    run_embeddings: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """End-to-end Research Atlas indexing orchestrator.

    Signature contract (ARCHITECTURE.md §2):
    run_reconcile(scope="all", workspace_id=None, run_media=True, run_ocr=False, run_embeddings=False, db_path=None)
    """
    t0 = time.perf_counter()
    target_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    init_db(target_db)

    conn = get_connection(target_db, read_only=False)
    conn.execute("PRAGMA busy_timeout = 30000;")
    stats: dict[str, Any] = {}
    sc = (scope or "all").strip().lower()

    settings = load_settings()
    default_corpus_ws = get_default_corpus_workspace_id(settings)
    fastembed_enabled = is_optional_module_enabled("fastembed", settings)
    zotero_enabled = is_optional_module_enabled("zotero", settings)
    mineru_enabled = is_optional_module_enabled("mineru", settings)

    try:
        # 1. Corpus filesystem scan
        if sc in ("all", "fs"):
            if workspace_id:
                ws_rows = conn.execute(
                    "SELECT id FROM workspaces WHERE id = ? AND kind IN ('corpus','external_corpus') AND enabled = 1;",
                    (workspace_id,),
                ).fetchall()
            else:
                ws_rows = conn.execute(
                    "SELECT id FROM workspaces WHERE kind IN ('corpus','external_corpus') AND enabled = 1;"
                ).fetchall()

            fs_results: dict[str, Any] = {}
            for r in ws_rows:
                ws_id = str(r["id"])
                if ws_id == default_corpus_ws:
                    seed_projects(conn, ws_id)
                fs_results[ws_id] = scan_workspace(conn, ws_id, extract_text=True)
            stats["fs"] = fs_results

        # 2. Agent conversations & anchors (Antigravity + Codex + optional Zotero)
        if sc in ("all", "agents"):
            # Ensure profile projects exist even when running agents-only on fresh DB
            if conn.execute("SELECT COUNT(*) AS c FROM projects;").fetchone()["c"] == 0:
                seed_projects(conn, default_corpus_ws)
            stats["agents"] = index_all_agents(conn)

        # 3. Optional multimodal media & PPTX slide indexer (runs on media, all+run_media, or targeted fs+run_media)
        if (sc == "media") or (sc in ("all", "fs") and run_media):
            try:
                from . import media_indexer  # type: ignore[attr-defined]

                fn = getattr(media_indexer, "index_media_for_workspace", None)
                if callable(fn):
                    stats["media"] = fn(conn, workspace_id=workspace_id, run_ocr=run_ocr)
                else:
                    stats["media"] = {"skipped": True, "reason": "index_media_for_workspace not defined"}
            except ImportError:
                stats["media"] = {"skipped": True, "reason": "media_indexer not installed yet"}
            except Exception as exc:
                stats["media"] = {"skipped": True, "error": str(exc)}

        # 4. Optional Tier-2 dense embeddings (strictly gated by `optional_modules.fastembed`)
        if sc == "embeddings" or run_embeddings:
            if not fastembed_enabled:
                stats["embeddings"] = {
                    "enabled": False,
                    "skipped": True,
                    "reason": "optional_module_disabled:fastembed",
                }
            else:
                try:
                    from . import media_indexer  # type: ignore[attr-defined]

                    fn_emb = getattr(media_indexer, "build_embeddings", None)
                    if callable(fn_emb):
                        stats["embeddings"] = fn_emb(conn)
                    else:
                        stats["embeddings"] = {"enabled": False, "reason": "build_embeddings not defined"}
                except ImportError:
                    stats["embeddings"] = {"enabled": False, "reason": "media_indexer not installed yet"}
                except Exception as exc:
                    stats["embeddings"] = {"enabled": False, "error": str(exc)}

        # 4b. Optional Zotero / MinerU paper library sync (only when explicitly requested AND enabled)
        if sc == "papers":
            if not zotero_enabled and not mineru_enabled:
                stats["papers"] = {
                    "enabled": False,
                    "skipped": True,
                    "reason": "optional_module_disabled:zotero,mineru",
                }
            else:
                try:
                    from .paper_library import maintain_paper_library

                    stats["papers"] = maintain_paper_library(
                        conn,
                        action="sync",
                        parser="auto" if mineru_enabled else "pymupdf",
                        embed=False,
                    )
                except Exception as exc:
                    stats["papers"] = {"enabled": False, "error": str(exc)}

        # 4.4. Reusable usage/archive guides (`%LOCALAPPDATA%/ResearchAtlas/guides` + corpus `atlas_guide: true`)
        if sc in ("all", "fs", "agents", "guides"):
            stats["guides"] = scan_and_sync_guides(conn)

        # 4.5. Autonomous evidence-backed cross-project knowledge graph
        if sc in ("all", "fs", "agents", "relations"):
            stats["relations"] = build_autonomous_relations(conn)

        # 5. Dual-Track Ranking recomputation
        if sc in ("all", "fs", "agents", "ranking", "relations"):
            stats["ranking"] = recompute_ranking(conn)

        # 6. Export compact machine-readable atlas-map.json + <=45-line AGENTS-core.md
        map_path, md_path = export_atlas_artifacts(conn)
    finally:
        conn.close()

    return {
        "ok": True,
        "scope": sc,
        "db_path": str(target_db),
        "stats": stats,
        "atlas_map_path": str(map_path),
        "agents_core_path": str(md_path),
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }
