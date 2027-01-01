"""Autonomous & Human-AI Collaborative cross-project knowledge graph builder.

Authority Hierarchy (strictly enforced across reconcile & API/CLI curation):
    human > agent > inferred_evidence > seed

Key Guarantees:
1. ZERO keyword-only edge manufacturing: inferred cross-project links require real independent
   evidence (cross-project conversation -> file citations, SHA-256 shared verified files, or
   cross-project Entry-linked evidence) across BOTH `research` and `general` domains.
2. Strict Human-AI Curation Preservation: edges with `origin IN ('human', 'agent')` are NEVER
   overwritten or pruned during `build_autonomous_relations()`.
3. Permanent Dismissal Tombstones: edges dismissed via `delete_curated_relation(..., dismiss=True)`
   (or dismissing an inferred/seed edge) persist `invalid_at` + `origin='human_dismissed'|'agent_dismissed'`
   (and `status='dismissed'` when present) so reconcile NEVER resurrects rejected false positives.
4. Entry-Enriched Evidence: when `project_entries` exists, inferred cross-project anchors and
   `edge_evidence` rows display clean semantic Entry titles + `YYYY-MM-DD` dates instead of raw
   noisy filenames.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from .config import get_workspace_groups, strip_win_extended_prefix
from .schema import ensure_migrations, utc_now_iso

CURATED_ORIGINS: frozenset[str] = frozenset({"human", "agent"})
DISMISSED_ORIGINS: frozenset[str] = frozenset({"human_dismissed", "agent_dismissed", "dismissed"})
ELIGIBLE_AUTO_DOMAINS: frozenset[str] = frozenset({"research", "general"})
ORIGIN_AUTHORITY: dict[str, int] = {
    "human": 4,
    "agent": 3,
    "inferred_evidence": 2,
    "seed": 1,
}

_RE_NOISE_PATH = re.compile(
    r"(?:^|/)(?:\.[^/]+/|packages/[^/]+/|site-packages/|dist-packages/|node_modules/|vendor/|_internal/|deps/|svg_final/|svg_output/|qa_audit/|docx_render_check/|rendered_manuscript/|win-unpacked/|staging/|dist/|logs?/|tmp/|_tmp/|backups?/|__pycache__/)",
    re.IGNORECASE,
)


def _infer_relation_label(archetypes: set[str], modalities: set[str]) -> str:
    """Choose a concise Chinese relation label grounded in the cited files' real modalities."""
    if "code" in modalities or "code" in archetypes:
        return "跨项目引用 · 方法与代码复用"
    if "micrograph_raw" in archetypes or "plot_figure" in archetypes or "media" in modalities:
        return "跨项目引用 · 图件与表征数据复用"
    if "spreadsheet" in archetypes or "sim_output" in archetypes or "model_cad" in archetypes:
        return "跨项目引用 · 实验数据与标定"
    if "manuscript" in archetypes or "verified_note" in archetypes or "presentation" in archetypes:
        return "跨项目引用 · 文稿与机理笔记引用"
    return "跨项目引用 · 方法与资料复用"


def _is_parent_child(
    src_pid: str,
    dst_pid: str,
    parent_map: dict[str, str | None],
) -> bool:
    return parent_map.get(src_pid) == dst_pid or parent_map.get(dst_pid) == src_pid


def _extract_date_ymd(raw_ts: str | None) -> str:
    s = str(raw_ts or "").strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10]
    return ""


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name});").fetchall()}
    except sqlite3.OperationalError:
        return set()


def _is_noise_file_row(rel_path: str, deliverable_role: str = "") -> bool:
    if str(deliverable_role or "").lower() in ("ai_process_junk", "vendored_env"):
        return True
    norm = "/" + str(rel_path or "").replace("\\", "/").strip("/")
    return bool(_RE_NOISE_PATH.search(norm))


def _load_project_entry_lookup(
    conn: sqlite3.Connection,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Load non-archived `project_entries` (when table exists) into `file_id -> entry` and `session_id -> entry` maps."""
    file_to_entry: dict[str, dict[str, Any]] = {}
    session_to_entry: dict[str, dict[str, Any]] = {}
    entries_list: list[dict[str, Any]] = []

    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_entries';"
        ).fetchone()
    except sqlite3.OperationalError:
        has_tbl = None
    if not has_tbl:
        return file_to_entry, session_to_entry, entries_list

    try:
        rows = conn.execute(
            """
            SELECT id, project_id, entry_key, title, summary, kind, origin,
                   is_pinned, is_verified, is_archived, representative_file_id,
                   member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
                   latest_mtime_iso, updated_at
            FROM project_entries
            WHERE COALESCE(is_archived, 0) = 0
            ORDER BY CASE origin WHEN 'human' THEN 0 WHEN 'agent' THEN 1 ELSE 2 END ASC,
                     is_pinned DESC, is_verified DESC, COALESCE(latest_mtime_iso, updated_at, '') DESC;
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return file_to_entry, session_to_entry, entries_list

    for r in rows:
        eid = str(r["id"])
        pid = str(r["project_id"] or "")
        title = str(r["title"] or r["entry_key"] or eid).strip()
        latest_iso = str(r["latest_mtime_iso"] or r["updated_at"] or "").strip()
        date_ymd = _extract_date_ymd(latest_iso)
        try:
            fids = [str(x).strip() for x in json.loads(r["member_file_ids_json"] or "[]") if str(x).strip()]
        except Exception:
            fids = []
        try:
            sids = [str(x).strip() for x in json.loads(r["member_session_ids_json"] or "[]") if str(x).strip()]
        except Exception:
            sids = []
        try:
            excl = {str(x).strip() for x in json.loads(r["excluded_file_ids_json"] or "[]") if str(x).strip()}
        except Exception:
            excl = set()
        rep_fid = str(r["representative_file_id"] or "").strip()
        if rep_fid and rep_fid not in excl and rep_fid not in fids:
            fids = [rep_fid, *fids]
        fids = [f for f in fids if f not in excl]

        info = {
            "id": eid,
            "project_id": pid,
            "title": title,
            "kind": str(r["kind"] or "deliverable"),
            "origin": str(r["origin"] or "auto"),
            "latest_mtime_iso": latest_iso,
            "date_ymd": date_ymd,
            "file_ids": fids,
            "session_ids": sids,
        }
        entries_list.append(info)
        for fid in fids:
            file_to_entry.setdefault(fid, info)
        for sid in sids:
            session_to_entry.setdefault(sid, info)

    return file_to_entry, session_to_entry, entries_list


def _format_entry_or_file_display(
    file_name: str,
    file_id: str,
    occ_iso: str,
    file_to_entry: dict[str, dict[str, Any]],
) -> tuple[str, bool]:
    """Return `(clean_display_label, was_entry_enriched)` preferring clean Entry title + date over noisy filenames."""
    ent = file_to_entry.get(file_id)
    d_ymd = _extract_date_ymd(occ_iso)
    if ent is not None and ent.get("title"):
        e_date = ent.get("date_ymd") or d_ymd
        date_part = f" ({e_date})" if e_date else ""
        return f"《{ent['title']}》{date_part}", True
    date_part = f" ({d_ymd})" if d_ymd else ""
    return f"{file_name}{date_part}", False


def _sync_seed_evidence(conn: sqlite3.Connection, now_iso: str) -> int:
    """Ensure every active seed project-to-project edge has a `seed_prior` row in edge_evidence."""
    seed_edges = conn.execute(
        """
        SELECT id, label, evidence_anchor, valid_at, created_at
        FROM knowledge_edges
        WHERE source_kind = 'project'
          AND target_kind = 'project'
          AND (origin IS NULL OR origin = 'seed')
          AND invalid_at IS NULL;
        """
    ).fetchall()

    synced = 0
    for r in seed_edges:
        eid = int(r["id"])
        conn.execute(
            """
            INSERT OR IGNORE INTO edge_evidence (
                edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
            ) VALUES (?, 'seed_prior', 'seed', ?, ?, ?, ?);
            """,
            (
                eid,
                f"seed:{eid}",
                str(r["label"] or "Seeded structural link"),
                str(r["evidence_anchor"] or "Baseline taxonomy seed prior"),
                str(r["valid_at"] or r["created_at"] or now_iso),
            ),
        )
        conn.execute(
            """
            UPDATE knowledge_edges
            SET origin = 'seed',
                evidence_count = MAX(1, COALESCE(evidence_count, 0)),
                updated_at = COALESCE(updated_at, ?)
            WHERE id = ? AND (origin IS NULL OR origin = 'seed') AND invalid_at IS NULL;
            """,
            (now_iso, eid),
        )
        synced += 1
    return synced


def _parse_edge_id(edge_id: int | str | None) -> int | None:
    if edge_id is None:
        return None
    if isinstance(edge_id, int):
        return edge_id
    s = str(edge_id).strip()
    if s.startswith("ke:"):
        s = s[3:]
    try:
        return int(s)
    except ValueError:
        return None


def upsert_curated_relation(
    conn: sqlite3.Connection,
    source_project_id: str,
    target_project_id: str,
    *,
    edge_type: str = "related_to",
    label: str = "",
    weight: float | None = None,
    note: str = "",
    evidence_anchor: str = "",
    origin: str = "human",
    evidence_items: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create or update a Human/Agent curated cross-project relation (`human > agent > inferred_evidence > seed`).

    Authority Rules:
    - `origin='agent'` NEVER overwrites an active `origin='human'` edge unless `force=True`.
    - `origin='agent'` NEVER resurrects a `human_dismissed` tombstone unless `force=True`.
    - `origin='human'` can create, upgrade, rename, or revive any relation cleanly.
    """
    ensure_migrations(conn)
    src = str(source_project_id or "").strip()
    dst = str(target_project_id or "").strip()
    if not src or not dst:
        raise ValueError("source_project_id and target_project_id must be non-empty")
    if src == dst:
        raise ValueError("source_project_id and target_project_id must differ")

    eff_origin = str(origin or "human").strip().lower()
    if eff_origin not in CURATED_ORIGINS:
        raise ValueError(f"Curated relation origin must be 'human' or 'agent', got: {origin!r}")

    etype = str(edge_type or "related_to").strip() or "related_to"
    eff_label = str(label or "").strip() or (
        "人工标注关联" if eff_origin == "human" else "AI 推荐关联"
    )
    eff_weight = round(
        max(0.1, min(1.0, float(weight if weight is not None else (0.95 if eff_origin == "human" else 0.85)))),
        4,
    )
    eff_anchor = str(note or evidence_anchor or "").strip() or (
        f"Curated by {eff_origin}: {eff_label}"
    )
    now_iso = utc_now_iso()
    ke_cols = _table_columns(conn, "knowledge_edges")
    has_status_col = "status" in ke_cols

    # Check existing rows for this directional pair + edge_type (or wildcard dismissal)
    existing_rows = conn.execute(
        """
        SELECT * FROM knowledge_edges
        WHERE source_kind = 'project' AND source_id = ?
          AND target_kind = 'project' AND target_id = ?
          AND (edge_type = ? OR edge_type = '*')
        ORDER BY CASE origin
            WHEN 'human' THEN 0
            WHEN 'human_dismissed' THEN 1
            WHEN 'agent' THEN 2
            WHEN 'agent_dismissed' THEN 3
            WHEN 'inferred_evidence' THEN 4
            ELSE 5
        END ASC, id ASC;
        """,
        (src, dst, etype),
    ).fetchall()

    # Guard 1: Agent cannot resurrect a relation explicitly dismissed by human unless force=True
    if eff_origin == "agent" and not force:
        for r in existing_rows:
            r_orig = str(r["origin"] or "").lower()
            r_stat = str(r["status"] or "").lower() if has_status_col else ""
            if r_orig == "human_dismissed" or (r_orig == "human" and (r["invalid_at"] is not None or r_stat == "dismissed")):
                return {
                    "ok": False,
                    "edge_id": int(r["id"]),
                    "source_project_id": src,
                    "target_project_id": dst,
                    "edge_type": etype,
                    "origin": r_orig,
                    "authority_preserved": True,
                    "dismissed_by_human": True,
                }

    # Guard 2: Agent cannot overwrite an active human-curated edge unless force=True
    active_human = next(
        (
            r
            for r in existing_rows
            if str(r["origin"] or "").lower() == "human"
            and r["invalid_at"] is None
            and str(r["edge_type"]) == etype
        ),
        None,
    )
    if active_human is not None and eff_origin == "agent" and not force:
        eid_h = int(active_human["id"])
        if evidence_items:
            _insert_curated_evidence_items(conn, eid_h, eff_origin, evidence_items, now_iso)
            conn.commit()
        return {
            "ok": True,
            "edge_id": eid_h,
            "source_project_id": src,
            "target_project_id": dst,
            "edge_type": etype,
            "label": str(active_human["label"] or ""),
            "weight": float(active_human["weight"] or 0.95),
            "origin": "human",
            "evidence_anchor": str(active_human["evidence_anchor"] or ""),
            "evidence_count": int(active_human["evidence_count"] or 1),
            "authority_preserved": True,
        }

    # Find best existing row of the same edge_type to update/promote (or insert a fresh row)
    target_row = next((r for r in existing_rows if str(r["edge_type"]) == etype), None)
    # Remove any conflicting exact-label duplicate row before renaming
    if target_row is not None:
        edge_id = int(target_row["id"])
        conn.execute(
            """
            DELETE FROM knowledge_edges
            WHERE source_kind = 'project' AND source_id = ?
              AND target_kind = 'project' AND target_id = ?
              AND edge_type = ? AND label = ? AND id != ?;
            """,
            (src, dst, etype, eff_label, edge_id),
        )
        set_status_sql = ", status = 'active'" if has_status_col else ""
        conn.execute(
            f"""
            UPDATE knowledge_edges
            SET label = ?, weight = ?, evidence_anchor = ?, origin = ?,
                valid_at = COALESCE(valid_at, ?), invalid_at = NULL,
                evidence_count = MAX(1, COALESCE(evidence_count, 0)),
                updated_at = ?{set_status_sql}
            WHERE id = ?;
            """,
            (eff_label, eff_weight, eff_anchor, eff_origin, now_iso, now_iso, edge_id),
        )
    else:
        if has_status_col:
            cur = conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, invalid_at,
                    created_at, origin, evidence_count, updated_at, status
                ) VALUES ('project', ?, 'project', ?, ?, ?, ?, ?, ?, NULL, ?, ?, 1, ?, 'active');
                """,
                (src, dst, etype, eff_label, eff_weight, eff_anchor, now_iso, now_iso, eff_origin, now_iso),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, invalid_at,
                    created_at, origin, evidence_count, updated_at
                ) VALUES ('project', ?, 'project', ?, ?, ?, ?, ?, ?, NULL, ?, ?, 1, ?);
                """,
                (src, dst, etype, eff_label, eff_weight, eff_anchor, now_iso, now_iso, eff_origin, now_iso),
            )
        edge_id = int(cur.lastrowid or -1)

    # If human explicitly re-links a previously wildcard-dismissed pair, clear the wildcard tombstone
    if eff_origin == "human" or force:
        conn.execute(
            """
            DELETE FROM knowledge_edges
            WHERE source_kind = 'project' AND source_id = ?
              AND target_kind = 'project' AND target_id = ?
              AND edge_type = '*' AND origin IN ('human_dismissed', 'agent_dismissed', 'dismissed');
            """,
            (src, dst),
        )

    src_kind_ev = "human_curation" if eff_origin == "human" else "agent_curation"
    conn.execute(
        """
        INSERT OR REPLACE INTO edge_evidence (
            edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
        ) VALUES (?, 'direct_evidence', ?, ?, ?, ?, ?);
        """,
        (edge_id, src_kind_ev, f"{eff_origin}:{edge_id}", eff_label, eff_anchor, now_iso),
    )
    if evidence_items:
        _insert_curated_evidence_items(conn, edge_id, eff_origin, evidence_items, now_iso)

    ev_cnt = int(
        conn.execute("SELECT COUNT(*) FROM edge_evidence WHERE edge_id = ?;", (edge_id,)).fetchone()[0] or 1
    )
    conn.execute(
        "UPDATE knowledge_edges SET evidence_count = ? WHERE id = ?;",
        (max(1, ev_cnt), edge_id),
    )
    conn.commit()

    return {
        "ok": True,
        "edge_id": edge_id,
        "source_project_id": src,
        "target_project_id": dst,
        "edge_type": etype,
        "label": eff_label,
        "weight": eff_weight,
        "origin": eff_origin,
        "evidence_anchor": eff_anchor,
        "evidence_count": max(1, ev_cnt),
        "authority_preserved": False,
    }


def _insert_curated_evidence_items(
    conn: sqlite3.Connection,
    edge_id: int,
    origin: str,
    evidence_items: list[dict[str, Any]],
    now_iso: str,
) -> None:
    for idx, item in enumerate(evidence_items[:20]):
        sk = str(item.get("source_kind") or "entry").strip() or "entry"
        sid = str(item.get("source_id") or f"{origin}:ev:{idx}").strip()
        title = str(item.get("title") or sid).strip()
        detail = str(item.get("detail") or "").strip()
        occ = str(item.get("occurred_at") or now_iso).strip()
        tier = str(item.get("evidence_tier") or "direct_evidence").strip()
        conn.execute(
            """
            INSERT OR REPLACE INTO edge_evidence (
                edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (edge_id, tier, sk, sid, title, detail, occ),
        )


def delete_curated_relation(
    conn: sqlite3.Connection,
    edge_id: int | str | None = None,
    *,
    source_project_id: str | None = None,
    target_project_id: str | None = None,
    edge_type: str | None = None,
    origin: str = "human",
    dismiss: bool | None = None,
    reason: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Delete a curated relation OR permanently dismiss an inferred/seed relation with a tombstone.

    - Curated edges (`origin IN ('human','agent')`): hard-deleted unless `dismiss=True` is requested.
    - Auto/Seed edges (`origin IN ('inferred_evidence','seed')`): converted into a permanent tombstone
      (`invalid_at = now_iso`, `origin = 'human_dismissed'|'agent_dismissed'`) so `build_autonomous_relations()`
      NEVER resurrects the dismissed link.
    - Authority guard: `origin='agent'` CANNOT delete or dismiss a `human` edge unless `force=True`.
    """
    ensure_migrations(conn)
    eff_origin = str(origin or "human").strip().lower()
    if eff_origin not in CURATED_ORIGINS:
        raise ValueError(f"Actor origin must be 'human' or 'agent', got: {origin!r}")

    now_iso = utc_now_iso()
    ke_cols = _table_columns(conn, "knowledge_edges")
    has_status_col = "status" in ke_cols
    parsed_eid = _parse_edge_id(edge_id)

    matches: list[sqlite3.Row] = []
    if parsed_eid is not None:
        matches = list(
            conn.execute("SELECT * FROM knowledge_edges WHERE id = ?;", (parsed_eid,)).fetchall()
        )
    elif source_project_id and target_project_id:
        src = str(source_project_id).strip()
        dst = str(target_project_id).strip()
        if edge_type:
            matches = list(
                conn.execute(
                    """
                    SELECT * FROM knowledge_edges
                    WHERE source_kind = 'project' AND source_id = ?
                      AND target_kind = 'project' AND target_id = ?
                      AND edge_type = ?;
                    """,
                    (src, dst, str(edge_type).strip()),
                ).fetchall()
            )
        else:
            matches = list(
                conn.execute(
                    """
                    SELECT * FROM knowledge_edges
                    WHERE source_kind = 'project' AND source_id = ?
                      AND target_kind = 'project' AND target_id = ?;
                    """,
                    (src, dst),
                ).fetchall()
            )
    else:
        raise ValueError("Provide either edge_id or (source_project_id, target_project_id)")

    deleted_count = 0
    dismissed_count = 0
    affected_ids: list[int] = []
    authority_preserved = False
    dismiss_origin = "human_dismissed" if eff_origin == "human" else "agent_dismissed"

    if not matches:
        # Allow proactive pair dismissal tombstone even before an edge is inferred
        if dismiss is True and source_project_id and target_project_id:
            src = str(source_project_id).strip()
            dst = str(target_project_id).strip()
            et = str(edge_type or "*").strip() or "*"
            tomb_anchor = str(reason or f"Dismissed by {eff_origin}").strip()
            if has_status_col:
                cur = conn.execute(
                    """
                    INSERT OR REPLACE INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, invalid_at,
                        created_at, origin, evidence_count, updated_at, status
                    ) VALUES ('project', ?, 'project', ?, ?, '已忽略关联', 0.0, ?, ?, ?, ?, ?, 0, ?, 'dismissed');
                    """,
                    (src, dst, et, tomb_anchor, now_iso, now_iso, now_iso, dismiss_origin, now_iso),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT OR REPLACE INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, invalid_at,
                        created_at, origin, evidence_count, updated_at
                    ) VALUES ('project', ?, 'project', ?, ?, '已忽略关联', 0.0, ?, ?, ?, ?, ?, 0, ?);
                    """,
                    (src, dst, et, tomb_anchor, now_iso, now_iso, now_iso, dismiss_origin, now_iso),
                )
            conn.commit()
            new_tid = int(cur.lastrowid or 0)
            return {
                "ok": True,
                "deleted_count": 0,
                "dismissed_count": 1,
                "affected_edge_ids": [new_tid] if new_tid else [],
                "authority_preserved": False,
            }
        return {
            "ok": False,
            "deleted_count": 0,
            "dismissed_count": 0,
            "affected_edge_ids": [],
            "authority_preserved": False,
        }

    for row in matches:
        rid = int(row["id"])
        row_orig = str(row["origin"] or "seed").lower()
        if row_orig in ("human", "human_dismissed") and eff_origin == "agent" and not force:
            authority_preserved = True
            continue

        should_tombstone = bool(dismiss is True) or (
            dismiss is None and row_orig not in CURATED_ORIGINS
        )
        if should_tombstone:
            tomb_anchor = str(reason or row["evidence_anchor"] or f"Dismissed by {eff_origin}").strip()
            set_status_sql = ", status = 'dismissed'" if has_status_col else ""
            conn.execute(
                f"""
                UPDATE knowledge_edges
                SET origin = ?, invalid_at = ?, evidence_anchor = ?, updated_at = ?{set_status_sql}
                WHERE id = ?;
                """,
                (dismiss_origin, now_iso, tomb_anchor, now_iso, rid),
            )
            dismissed_count += 1
            affected_ids.append(rid)
        else:
            conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (rid,))
            conn.execute("DELETE FROM knowledge_edges WHERE id = ?;", (rid,))
            deleted_count += 1
            affected_ids.append(rid)

    conn.commit()
    return {
        "ok": (deleted_count + dismissed_count) > 0,
        "deleted_count": deleted_count,
        "dismissed_count": dismissed_count,
        "affected_edge_ids": affected_ids,
        "authority_preserved": authority_preserved,
    }


def list_project_relations(
    conn: sqlite3.Connection,
    project_id: str | None = None,
    *,
    include_dismissed: bool = False,
) -> list[dict[str, Any]]:
    """List project-to-project relations ordered strictly by authority (`human > agent > inferred_evidence > seed`)."""
    where_parts = ["source_kind = 'project'", "target_kind = 'project'"]
    params: list[Any] = []
    if not include_dismissed:
        where_parts.append("invalid_at IS NULL")
    if project_id:
        where_parts.append("(source_id = ? OR target_id = ?)")
        params.extend([project_id, project_id])

    rows = conn.execute(
        f"""
        SELECT id, source_id, target_id, edge_type, label, weight, evidence_anchor,
               origin, evidence_count, valid_at, invalid_at, updated_at
        FROM knowledge_edges
        WHERE {' AND '.join(where_parts)}
        ORDER BY CASE origin
            WHEN 'human' THEN 0
            WHEN 'agent' THEN 1
            WHEN 'inferred_evidence' THEN 2
            WHEN 'seed' THEN 3
            ELSE 4
        END ASC, weight DESC, id ASC;
        """,
        params,
    ).fetchall()
    return [
        {
            "edge_id": int(r["id"]),
            "source_project_id": str(r["source_id"]),
            "target_project_id": str(r["target_id"]),
            "edge_type": str(r["edge_type"]),
            "label": str(r["label"] or ""),
            "weight": round(float(r["weight"] or 0.0), 4),
            "evidence_anchor": str(r["evidence_anchor"] or ""),
            "origin": str(r["origin"] or "seed"),
            "evidence_count": int(r["evidence_count"] or 0),
            "is_dismissed": r["invalid_at"] is not None or str(r["origin"] or "") in DISMISSED_ORIGINS,
            "valid_at": r["valid_at"],
            "invalid_at": r["invalid_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def _load_project_isolation_context(
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], dict[str, str], dict[str, str], bool]:
    """Return `(proj_group_map, proj_ws_map, proj_domain_map, is_grouped_mode)` for strict cross-group isolation."""
    wgroups = get_workspace_groups()
    is_grouped_mode = str(wgroups.get("mode") or "unified").strip().lower() == "grouped"

    # Build normalized path -> group_id mapping from settings.json `workspace_groups`
    path_to_gid: list[tuple[str, str]] = []
    for g in wgroups.get("groups") or []:
        gid = str(g.get("id") or "").strip()
        if not gid:
            continue
        for gp in g.get("paths") or []:
            raw_gp = str(gp or "").strip()
            if not raw_gp:
                continue
            norm_gp = (
                str(Path(strip_win_extended_prefix(raw_gp)).resolve(strict=False))
                .replace("\\", "/")
                .rstrip("/")
            )
            if os.name == "nt":
                norm_gp = norm_gp.lower()
            path_to_gid.append((norm_gp, gid))

    ws_group_map: dict[str, str] = {}
    ws_cols = _table_columns(conn, "workspaces")
    has_ws_gid = "group_id" in ws_cols
    ws_sql = "SELECT id, root_path" + (", group_id" if has_ws_gid else "") + " FROM workspaces;"
    for wr in conn.execute(ws_sql).fetchall():
        wid = str(wr["id"])
        wgid = str(wr["group_id"] or "").strip() if has_ws_gid else ""
        if not wgid and path_to_gid:
            raw_r = str(wr["root_path"] or "").strip()
            if raw_r:
                wroot = (
                    str(Path(strip_win_extended_prefix(raw_r)).resolve(strict=False))
                    .replace("\\", "/")
                    .rstrip("/")
                )
                if os.name == "nt":
                    wroot = wroot.lower()
                for gp, gid in path_to_gid:
                    if wroot == gp or wroot.startswith(gp + "/") or gp.startswith(wroot + "/"):
                        wgid = gid
                        break
        ws_group_map[wid] = wgid

    proj_cols = _table_columns(conn, "projects")
    has_p_gid = "group_id" in proj_cols
    p_sql = "SELECT id, workspace_id, domain" + (", group_id" if has_p_gid else "") + " FROM projects;"
    proj_group_map: dict[str, str] = {}
    proj_ws_map: dict[str, str] = {}
    proj_domain_map: dict[str, str] = {}
    for pr in conn.execute(p_sql).fetchall():
        pid = str(pr["id"])
        wid = str(pr["workspace_id"] or "")
        dom = str(pr["domain"] or "research").strip().lower()
        pgid = str(pr["group_id"] or "").strip() if has_p_gid else ""
        eff_gid = pgid or ws_group_map.get(wid, "")
        proj_group_map[pid] = eff_gid
        proj_ws_map[pid] = wid
        proj_domain_map[pid] = dom

    return proj_group_map, proj_ws_map, proj_domain_map, is_grouped_mode


def build_autonomous_relations(conn: sqlite3.Connection) -> dict[str, Any]:
    """Discover directional cross-project knowledge edges strictly from verified independent evidence.

    Sources (ZERO keyword-only manufacturing, multi-domain across `research` AND `general`):
    1. Cross-project `conversation -> file` (`discusses`) citations where `c.project_id != f.project_id`
       (both in `domain IN ('research', 'general')`, excluding fork/branch copies, noise/vendored files,
       trivial parent-child pairs, AND strictly NEVER crossing distinct workspace groups!).
    2. Cross-project shared verified `full_sha256` files (`>= 4 KiB`, non-regenerable, non-noise, same group).
    3. Cross-project `project_entries` shared-session linkages (same group, when `project_entries` exists).

    Preserves ALL `origin IN ('human', 'agent')` curated edges AND respects ALL dismissed tombstones
    (`human_dismissed` / `agent_dismissed` / `dismissed`) permanently!
    Enriches inferred evidence with clean `project_entries` titles & dates when available.
    """
    ensure_migrations(conn)
    now_iso = utc_now_iso()

    # Load project metadata (domain + parent_id + strict workspace-group isolation context)
    proj_rows = conn.execute(
        "SELECT id, parent_id, domain, short_label FROM projects;"
    ).fetchall()
    eligible_pids = {
        str(r["id"])
        for r in proj_rows
        if str(r["domain"] or "research").lower() in ELIGIBLE_AUTO_DOMAINS
    }
    parent_map: dict[str, str | None] = {str(r["id"]): r["parent_id"] for r in proj_rows}
    proj_group_map, proj_ws_map, proj_domain_map, is_grouped_mode = _load_project_isolation_context(conn)

    def _can_auto_relate(pid_a: str, pid_b: str) -> bool:
        """Strictly forbid auto-inferred links across distinct workspace groups or research<->general workspaces."""
        if pid_a not in eligible_pids or pid_b not in eligible_pids:
            return False
        if _is_parent_child(pid_a, pid_b, parent_map):
            return False
        ga = proj_group_map.get(pid_a, "")
        gb = proj_group_map.get(pid_b, "")
        wa = proj_ws_map.get(pid_a, "")
        wb = proj_ws_map.get(pid_b, "")
        da = proj_domain_map.get(pid_a, "research")
        db = proj_domain_map.get(pid_b, "research")
        # Any mismatch in assigned workspace group strictly blocks auto-inference
        if ga != gb:
            return False
        # In grouped mode, ungrouped projects in different physical workspaces do not cross-link automatically
        if is_grouped_mode and not ga and wa != wb:
            return False
        # Even in unified mode, never auto-link a research workspace project with a general workspace project
        if wa != wb and da != db:
            return False
        return True

    ke_cols = _table_columns(conn, "knowledge_edges")
    has_status_col = "status" in ke_cols
    file_cols = _table_columns(conn, "files")
    has_deliv_role = "deliverable_role" in file_cols

    # Load Human/Agent curated edges & permanent dismissal tombstones BEFORE touching anything!
    curated_by_key: dict[tuple[str, str, str], int] = {}
    curated_edge_ids: set[int] = set()
    dismissed_by_key: set[tuple[str, str, str]] = set()
    dismissed_any_type: set[tuple[str, str]] = set()

    sel_status = ", status" if has_status_col else ""
    for er in conn.execute(
        f"""
        SELECT id, source_id, target_id, edge_type, origin, invalid_at{sel_status}
        FROM knowledge_edges
        WHERE source_kind = 'project' AND target_kind = 'project';
        """
    ).fetchall():
        orig_s = str(er["origin"] or "seed").lower()
        stat_s = str(er["status"] or "").lower() if has_status_col else ""
        src_s = str(er["source_id"])
        dst_s = str(er["target_id"])
        et_s = str(er["edge_type"])
        is_dism = (
            orig_s in DISMISSED_ORIGINS
            or stat_s == "dismissed"
            or (er["invalid_at"] is not None and orig_s in CURATED_ORIGINS)
        )
        if is_dism:
            if et_s == "*":
                dismissed_any_type.add((src_s, dst_s))
                dismissed_any_type.add((dst_s, src_s))
            else:
                dismissed_by_key.add((src_s, dst_s, et_s))
        elif orig_s in CURATED_ORIGINS and er["invalid_at"] is None:
            curated_by_key[(src_s, dst_s, et_s)] = int(er["id"])
            curated_edge_ids.add(int(er["id"]))

    # Load `project_entries` lookup (optional — gracefully empty when table absent or empty)
    file_to_entry, session_to_entry, entries_list = _load_project_entry_lookup(conn)

    seed_synced = _sync_seed_evidence(conn, now_iso)

    active_inferred_edge_ids: set[int] = set()
    inferred_upserted = 0
    evidence_upserted = 0
    dismissed_skipped = 0
    entry_enriched_count = 0

    def _is_dismissed(src_p: str, dst_p: str, etype: str) -> bool:
        return (src_p, dst_p) in dismissed_any_type or (src_p, dst_p, etype) in dismissed_by_key

    # -----------------------------------------------------------------------
    # Channel 1: Independent cross-project conversation -> file citations
    # -----------------------------------------------------------------------
    sel_f_role = "f.deliverable_role AS deliverable_role" if has_deliv_role else "'' AS deliverable_role"
    conv_file_rows = conn.execute(
        f"""
        SELECT ke.source_id AS conv_id,
               ke.target_id AS file_id,
               ke.evidence_anchor,
               ke.valid_at,
               c.project_id AS src_pid,
               c.title AS conv_title,
               c.agent AS agent,
               c.last_modified_at AS conv_ts,
               c.fork_of_id AS fork_of_id,
               f.project_id AS dst_pid,
               f.name AS file_name,
               f.rel_path AS rel_path,
               f.archetype AS archetype,
               f.modality AS modality,
               f.is_regenerable AS is_regenerable,
               f.mtime_iso AS file_mtime_iso,
               {sel_f_role}
        FROM knowledge_edges ke
        JOIN conversations c ON c.id = ke.source_id
        JOIN files f ON f.id = ke.target_id
        WHERE ke.source_kind = 'conversation'
          AND ke.target_kind = 'file'
          AND ke.edge_type = 'discusses'
          AND ke.invalid_at IS NULL
          AND c.fork_of_id IS NULL
          AND c.project_id IS NOT NULL
          AND f.project_id IS NOT NULL
          AND c.project_id != f.project_id
          AND f.is_excluded = 0;
        """
    ).fetchall()

    pair_items: dict[tuple[str, str], dict[tuple[str, str], sqlite3.Row]] = defaultdict(dict)
    for r in conv_file_rows:
        src_pid = str(r["src_pid"])
        dst_pid = str(r["dst_pid"])
        if not _can_auto_relate(src_pid, dst_pid):
            continue
        if _is_noise_file_row(str(r["rel_path"] or ""), str(r["deliverable_role"] or "")):
            continue
        pair_items[(src_pid, dst_pid)][(str(r["conv_id"]), str(r["file_id"]))] = r

    for (src_pid, dst_pid), ev_dict in pair_items.items():
        ev_list = list(ev_dict.values())
        if not ev_list:
            continue
        if _is_dismissed(src_pid, dst_pid, "cites_cross_project"):
            dismissed_skipped += 1
            continue

        distinct_convs = {str(x["conv_id"]) for x in ev_list}
        core_files = {str(x["file_id"]) for x in ev_list if int(x["is_regenerable"] or 0) == 0}
        distinct_dates = {
            str(x["valid_at"] or x["conv_ts"] or "")[:10] for x in ev_list if (x["valid_at"] or x["conv_ts"])
        }
        archetypes = {str(x["archetype"] or "") for x in ev_list}
        modalities = {str(x["modality"] or "") for x in ev_list}

        if len(core_files) == 0 and len(distinct_convs) < 2:
            continue

        # Sort evidence items so Entry-backed & non-regenerable items lead the summary anchor
        ev_list.sort(
            key=lambda x: (
                1 if str(x["file_id"]) in file_to_entry else 0,
                1 if int(x["is_regenerable"] or 0) == 0 else 0,
                str(x["valid_at"] or x["conv_ts"] or ""),
            ),
            reverse=True,
        )

        label = _infer_relation_label(archetypes, modalities)
        weight = round(
            min(
                0.98,
                0.56
                + 0.12 * min(3, len(distinct_convs))
                + 0.06 * min(4, len(core_files))
                + 0.04 * min(3, len(distinct_dates)),
            ),
            4,
        )
        top_ev = ev_list[0]
        top_disp, top_enriched = _format_entry_or_file_display(
            str(top_ev["file_name"]),
            str(top_ev["file_id"]),
            str(top_ev["file_mtime_iso"] or top_ev["valid_at"] or top_ev["conv_ts"] or ""),
            file_to_entry,
        )
        if top_enriched:
            entry_enriched_count += 1
        summary_anchor = f"{len(ev_list)} cross-project citations across {len(distinct_convs)} session(s) ({top_disp})"
        latest_occ = max(str(x["valid_at"] or x["conv_ts"] or now_iso) for x in ev_list)

        # If a human/agent curated edge ALREADY exists for this directional pair + type, preserve it strictly!
        curated_eid = curated_by_key.get((src_pid, dst_pid, "cites_cross_project"))
        if curated_eid is not None:
            for item in ev_list[:15]:
                coord_str = str(item["evidence_anchor"] or "").strip()
                has_exact_coord = any(tok in coord_str.lower() for tok in ("step ", "ord ", "line "))
                tier = "direct_evidence" if (has_exact_coord and int(item["is_regenerable"] or 0) == 0) else "inferred_evidence"
                src_id_key = f"{item['conv_id']}->{item['file_id']}"
                occ = str(item["valid_at"] or item["conv_ts"] or now_iso)
                disp_nm, _ = _format_entry_or_file_display(
                    str(item["file_name"]), str(item["file_id"]), str(item["file_mtime_iso"] or occ), file_to_entry
                )
                ev_title = f"{str(item['conv_title'])[:48]} → {disp_nm}"
                ev_detail = f"[{item['agent']} · {coord_str or 'ref'}] {item['rel_path']}"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO edge_evidence (
                        edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                    ) VALUES (?, ?, 'conversation_file', ?, ?, ?, ?);
                    """,
                    (curated_eid, tier, src_id_key, ev_title, ev_detail, occ),
                )
                evidence_upserted += 1
            continue

        existing = conn.execute(
            """
            SELECT id FROM knowledge_edges
            WHERE source_kind = 'project' AND source_id = ?
              AND target_kind = 'project' AND target_id = ?
              AND edge_type = 'cites_cross_project'
              AND origin = 'inferred_evidence'
            LIMIT 1;
            """,
            (src_pid, dst_pid),
        ).fetchone()

        if existing is not None:
            edge_id = int(existing["id"])
            conn.execute(
                """
                UPDATE knowledge_edges
                SET label = ?, weight = ?, evidence_anchor = ?, evidence_count = ?,
                    valid_at = ?, invalid_at = NULL, updated_at = ?
                WHERE id = ? AND origin = 'inferred_evidence';
                """,
                (label, weight, summary_anchor, len(ev_list), latest_occ, now_iso, edge_id),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at,
                    origin, evidence_count, updated_at
                ) VALUES ('project', ?, 'project', ?, 'cites_cross_project', ?, ?, ?, ?, ?, 'inferred_evidence', ?, ?)
                ON CONFLICT(source_kind, source_id, target_kind, target_id, edge_type, label) DO UPDATE SET
                    weight = excluded.weight,
                    evidence_anchor = excluded.evidence_anchor,
                    evidence_count = excluded.evidence_count,
                    valid_at = excluded.valid_at,
                    invalid_at = NULL,
                    updated_at = excluded.updated_at
                WHERE knowledge_edges.origin = 'inferred_evidence';
                """,
                (src_pid, dst_pid, label, weight, summary_anchor, latest_occ, now_iso, len(ev_list), now_iso),
            )
            row_id = conn.execute(
                """
                SELECT id, origin FROM knowledge_edges
                WHERE source_kind = 'project' AND source_id = ?
                  AND target_kind = 'project' AND target_id = ?
                  AND edge_type = 'cites_cross_project' AND label = ?;
                """,
                (src_pid, dst_pid, label),
            ).fetchone()
            if not row_id or str(row_id["origin"] or "") != "inferred_evidence":
                continue
            edge_id = int(row_id["id"])

        if edge_id <= 0:
            continue
        active_inferred_edge_ids.add(edge_id)
        inferred_upserted += 1

        conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (edge_id,))
        for item in ev_list[:25]:
            coord_str = str(item["evidence_anchor"] or "").strip()
            has_exact_coord = any(tok in coord_str.lower() for tok in ("step ", "ord ", "line "))
            tier = "direct_evidence" if (has_exact_coord and int(item["is_regenerable"] or 0) == 0) else "inferred_evidence"
            src_id_key = f"{item['conv_id']}->{item['file_id']}"
            occ = str(item["valid_at"] or item["conv_ts"] or now_iso)
            disp_nm, was_ent = _format_entry_or_file_display(
                str(item["file_name"]), str(item["file_id"]), str(item["file_mtime_iso"] or occ), file_to_entry
            )
            if was_ent:
                entry_enriched_count += 1
            src_ent = session_to_entry.get(str(item["conv_id"]))
            src_lbl = f"《{src_ent['title']}》" if src_ent else str(item["conv_title"])[:48]
            ev_title = f"{src_lbl} → {disp_nm}"
            ev_detail = f"[{item['agent']} · {coord_str or 'ref'}] {item['rel_path']}"
            conn.execute(
                """
                INSERT OR REPLACE INTO edge_evidence (
                    edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                ) VALUES (?, ?, 'conversation_file', ?, ?, ?, ?);
                """,
                (edge_id, tier, src_id_key, ev_title, ev_detail, occ),
            )
            evidence_upserted += 1

    # -----------------------------------------------------------------------
    # Channel 2: Cross-project shared full_sha256 verified files (>= 4 KiB)
    # -----------------------------------------------------------------------
    sel_s_role = "deliverable_role" if has_deliv_role else "'' AS deliverable_role"
    shared_rows = conn.execute(
        f"""
        SELECT full_sha256, project_id, id AS file_id, name, rel_path, size_bytes, mtime_iso, {sel_s_role}
        FROM files
        WHERE full_sha256 IS NOT NULL
          AND is_excluded = 0
          AND is_regenerable = 0
          AND size_bytes >= 4096
          AND project_id IS NOT NULL;
        """
    ).fetchall()

    by_sha: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in shared_rows:
        if str(r["project_id"]) not in eligible_pids:
            continue
        if _is_noise_file_row(str(r["rel_path"] or ""), str(r["deliverable_role"] or "")):
            continue
        by_sha[str(r["full_sha256"])].append(r)

    sha_pairs: dict[tuple[str, str], list[tuple[str, sqlite3.Row, sqlite3.Row]]] = defaultdict(list)
    for sha, grp in by_sha.items():
        by_proj: dict[str, sqlite3.Row] = {}
        for r in grp:
            pid = str(r["project_id"])
            if pid not in by_proj:
                by_proj[pid] = r
        pids = sorted(by_proj.keys())
        if len(pids) < 2 or len(pids) > 5:
            continue
        for i in range(len(pids)):
            for j in range(i + 1, len(pids)):
                p1, p2 = pids[i], pids[j]
                if not _can_auto_relate(p1, p2):
                    continue
                sha_pairs[(p1, p2)].append((sha, by_proj[p1], by_proj[p2]))

    for (p1, p2), items_sha in sha_pairs.items():
        if not items_sha:
            continue
        if _is_dismissed(p1, p2, "shares_verified_asset"):
            dismissed_skipped += 1
            continue

        label = "跨项目共享 · 同源核验文件"
        weight = round(min(0.95, 0.65 + 0.08 * min(4, len(items_sha))), 4)
        # Prioritize Entry-backed shared assets at the front
        items_sha.sort(
            key=lambda t: (
                1 if (str(t[1]["file_id"]) in file_to_entry or str(t[2]["file_id"]) in file_to_entry) else 0,
                max(str(t[1]["mtime_iso"] or ""), str(t[2]["mtime_iso"] or "")),
            ),
            reverse=True,
        )
        _, fa0, fb0 = items_sha[0]
        disp0, enr0 = _format_entry_or_file_display(
            str(fa0["name"]), str(fa0["file_id"]), str(fa0["mtime_iso"] or ""), file_to_entry
        )
        if not enr0:
            disp_b0, enr_b0 = _format_entry_or_file_display(
                str(fb0["name"]), str(fb0["file_id"]), str(fb0["mtime_iso"] or ""), file_to_entry
            )
            if enr_b0:
                disp0, enr0 = disp_b0, True
        if enr0:
            entry_enriched_count += 1
        summary_anchor = f"{len(items_sha)} SHA-256 verified shared asset(s) ({disp0})"
        latest_occ = max(max(str(a["mtime_iso"]), str(b["mtime_iso"])) for _, a, b in items_sha)

        curated_eid = curated_by_key.get((p1, p2, "shares_verified_asset"))
        if curated_eid is not None:
            for sha, fa, fb in items_sha[:15]:
                occ_s = max(str(fa["mtime_iso"]), str(fb["mtime_iso"]))
                d_lbl, _ = _format_entry_or_file_display(
                    str(fa["name"]), str(fa["file_id"]), occ_s, file_to_entry
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO edge_evidence (
                        edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                    ) VALUES (?, 'direct_evidence', 'shared_sha256', ?, ?, ?, ?);
                    """,
                    (
                        curated_eid,
                        f"{sha[:16]}:{fa['file_id']}:{fb['file_id']}",
                        f"同源核验：{d_lbl}",
                        f"{fa['rel_path']}  ↔  {fb['rel_path']} ({int(fa['size_bytes']):,} B)",
                        occ_s,
                    ),
                )
                evidence_upserted += 1
            continue

        existing_sha = conn.execute(
            """
            SELECT id FROM knowledge_edges
            WHERE source_kind = 'project' AND source_id = ?
              AND target_kind = 'project' AND target_id = ?
              AND edge_type = 'shares_verified_asset'
              AND origin = 'inferred_evidence'
            LIMIT 1;
            """,
            (p1, p2),
        ).fetchone()
        if existing_sha is not None:
            edge_id = int(existing_sha["id"])
            conn.execute(
                """
                UPDATE knowledge_edges
                SET label = ?, weight = ?, evidence_anchor = ?, evidence_count = ?,
                    valid_at = ?, invalid_at = NULL, updated_at = ?
                WHERE id = ? AND origin = 'inferred_evidence';
                """,
                (label, weight, summary_anchor, len(items_sha), latest_occ, now_iso, edge_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id,
                    edge_type, label, weight, evidence_anchor, valid_at, created_at,
                    origin, evidence_count, updated_at
                ) VALUES ('project', ?, 'project', ?, 'shares_verified_asset', ?, ?, ?, ?, ?, 'inferred_evidence', ?, ?)
                ON CONFLICT(source_kind, source_id, target_kind, target_id, edge_type, label) DO UPDATE SET
                    weight = excluded.weight,
                    evidence_anchor = excluded.evidence_anchor,
                    evidence_count = excluded.evidence_count,
                    valid_at = excluded.valid_at,
                    invalid_at = NULL,
                    updated_at = excluded.updated_at
                WHERE knowledge_edges.origin = 'inferred_evidence';
                """,
                (p1, p2, label, weight, summary_anchor, latest_occ, now_iso, len(items_sha), now_iso),
            )
            row_id = conn.execute(
                """
                SELECT id, origin FROM knowledge_edges
                WHERE source_kind = 'project' AND source_id = ?
                  AND target_kind = 'project' AND target_id = ?
                  AND edge_type = 'shares_verified_asset' AND label = ?;
                """,
                (p1, p2, label),
            ).fetchone()
            if not row_id or str(row_id["origin"] or "") != "inferred_evidence":
                continue
            edge_id = int(row_id["id"])

        active_inferred_edge_ids.add(edge_id)
        inferred_upserted += 1

        conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (edge_id,))
        for sha, fa, fb in items_sha[:15]:
            occ_s = max(str(fa["mtime_iso"]), str(fb["mtime_iso"]))
            disp_a, enr_a = _format_entry_or_file_display(
                str(fa["name"]), str(fa["file_id"]), str(fa["mtime_iso"] or occ_s), file_to_entry
            )
            disp_b, enr_b = _format_entry_or_file_display(
                str(fb["name"]), str(fb["file_id"]), str(fb["mtime_iso"] or occ_s), file_to_entry
            )
            if enr_a or enr_b:
                entry_enriched_count += 1
            ev_title = (
                f"同源条目：{disp_a} ↔ {disp_b}"
                if (enr_a and enr_b and disp_a != disp_b)
                else f"同源核验：{disp_a if enr_a else disp_b}"
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO edge_evidence (
                    edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                ) VALUES (?, 'direct_evidence', 'shared_sha256', ?, ?, ?, ?);
                """,
                (
                    edge_id,
                    f"{sha[:16]}:{fa['file_id']}:{fb['file_id']}",
                    ev_title,
                    f"{fa['rel_path']}  ↔  {fb['rel_path']} ({int(fa['size_bytes']):,} B)",
                    occ_s,
                ),
            )
            evidence_upserted += 1

    # -----------------------------------------------------------------------
    # Channel 3: Cross-project Entry-backed shared sessions (`project_entries`)
    # -----------------------------------------------------------------------
    if entries_list:
        entries_by_sid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ent in entries_list:
            if ent["project_id"] not in eligible_pids:
                continue
            for sid in ent["session_ids"]:
                entries_by_sid[sid].append(ent)

        ent_sess_pairs: dict[tuple[str, str], list[tuple[str, dict[str, Any], dict[str, Any]]]] = defaultdict(list)
        for sid, elist in entries_by_sid.items():
            by_p: dict[str, dict[str, Any]] = {}
            for e in elist:
                by_p.setdefault(e["project_id"], e)
            pids = sorted(by_p.keys())
            if len(pids) < 2 or len(pids) > 4:
                continue
            for i in range(len(pids)):
                for j in range(i + 1, len(pids)):
                    p1, p2 = pids[i], pids[j]
                    if _can_auto_relate(p1, p2):
                        ent_sess_pairs[(p1, p2)].append((sid, by_p[p1], by_p[p2]))

        for (p1, p2), sp_items in ent_sess_pairs.items():
            if _is_dismissed(p1, p2, "shared_entry_session"):
                dismissed_skipped += 1
                continue
            if (p1, p2, "shared_entry_session") in curated_by_key:
                continue
            label = "跨项目协作 · 共用对话条目"
            weight = round(min(0.92, 0.68 + 0.08 * min(3, len(sp_items))), 4)
            _, ea0, eb0 = sp_items[0]
            d0 = ea0["date_ymd"] or eb0["date_ymd"]
            d_part = f" ({d0})" if d0 else ""
            summary_anchor = f"{len(sp_items)} shared entry session(s): 《{ea0['title']}》 ↔ 《{eb0['title']}》{d_part}"
            latest_occ = max(
                max(str(ea["latest_mtime_iso"] or now_iso), str(eb["latest_mtime_iso"] or now_iso))
                for _, ea, eb in sp_items
            )
            existing_es = conn.execute(
                """
                SELECT id FROM knowledge_edges
                WHERE source_kind = 'project' AND source_id = ?
                  AND target_kind = 'project' AND target_id = ?
                  AND edge_type = 'shared_entry_session'
                  AND origin = 'inferred_evidence'
                LIMIT 1;
                """,
                (p1, p2),
            ).fetchone()
            if existing_es is not None:
                edge_id = int(existing_es["id"])
                conn.execute(
                    """
                    UPDATE knowledge_edges
                    SET label = ?, weight = ?, evidence_anchor = ?, evidence_count = ?,
                        valid_at = ?, invalid_at = NULL, updated_at = ?
                    WHERE id = ? AND origin = 'inferred_evidence';
                    """,
                    (label, weight, summary_anchor, len(sp_items), latest_occ, now_iso, edge_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, created_at,
                        origin, evidence_count, updated_at
                    ) VALUES ('project', ?, 'project', ?, 'shared_entry_session', ?, ?, ?, ?, ?, 'inferred_evidence', ?, ?)
                    ON CONFLICT(source_kind, source_id, target_kind, target_id, edge_type, label) DO UPDATE SET
                        weight = excluded.weight,
                        evidence_anchor = excluded.evidence_anchor,
                        evidence_count = excluded.evidence_count,
                        valid_at = excluded.valid_at,
                        invalid_at = NULL,
                        updated_at = excluded.updated_at
                    WHERE knowledge_edges.origin = 'inferred_evidence';
                    """,
                    (p1, p2, label, weight, summary_anchor, latest_occ, now_iso, len(sp_items), now_iso),
                )
                row_id = conn.execute(
                    """
                    SELECT id, origin FROM knowledge_edges
                    WHERE source_kind = 'project' AND source_id = ?
                      AND target_kind = 'project' AND target_id = ?
                      AND edge_type = 'shared_entry_session' AND label = ?;
                    """,
                    (p1, p2, label),
                ).fetchone()
                if not row_id or str(row_id["origin"] or "") != "inferred_evidence":
                    continue
                edge_id = int(row_id["id"])

            active_inferred_edge_ids.add(edge_id)
            inferred_upserted += 1
            entry_enriched_count += len(sp_items)
            conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (edge_id,))
            for sid, ea, eb in sp_items[:15]:
                occ_e = max(str(ea["latest_mtime_iso"] or now_iso), str(eb["latest_mtime_iso"] or now_iso))
                d_e = _extract_date_ymd(occ_e)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO edge_evidence (
                        edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                    ) VALUES (?, 'direct_evidence', 'entry_session', ?, ?, ?, ?);
                    """,
                    (
                        edge_id,
                        f"{sid}:{ea['id']}:{eb['id']}",
                        f"条目联动：《{ea['title']}》 ↔ 《{eb['title']}》" + (f" ({d_e})" if d_e else ""),
                        f"session={sid} · entries={ea['id']}, {eb['id']}",
                        occ_e,
                    ),
                )
                evidence_upserted += 1

    # -----------------------------------------------------------------------
    # Prune ONLY stale inferred edges (`origin = 'inferred_evidence' AND invalid_at IS NULL`)
    # Strictly preserve ALL `human`, `agent`, `seed`, and `*_dismissed` rows!
    # -----------------------------------------------------------------------
    existing_inferred = conn.execute(
        "SELECT id FROM knowledge_edges WHERE origin = 'inferred_evidence' AND invalid_at IS NULL;"
    ).fetchall()
    stale_pruned = 0
    for r in existing_inferred:
        eid = int(r["id"])
        if eid not in active_inferred_edge_ids and eid not in curated_edge_ids:
            conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (eid,))
            conn.execute("DELETE FROM knowledge_edges WHERE id = ?;", (eid,))
            stale_pruned += 1

    conn.commit()
    return {
        "seed_evidence_synced": seed_synced,
        "inferred_edges_upserted": inferred_upserted,
        "evidence_rows_upserted": evidence_upserted,
        "stale_edges_pruned": stale_pruned,
        "curated_edges_preserved": len(curated_edge_ids),
        "dismissed_edges_skipped": dismissed_skipped,
        "entry_enriched_evidence": entry_enriched_count,
    }
