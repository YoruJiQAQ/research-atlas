"""Autonomous evidence-backed cross-project knowledge graph builder (never keyword-manufactured)."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any

from .schema import ensure_migrations, utc_now_iso


def _infer_relation_label(archetypes: set[str], modalities: set[str]) -> str:
    """Choose a concise Chinese relation label grounded in the cited files' real modalities."""
    if "code" in modalities or "code" in archetypes:
        return "跨课题引用 · 方法与脚本复用"
    if "micrograph_raw" in archetypes or "plot_figure" in archetypes or "media" in modalities:
        return "跨课题引用 · 表征图件与数据复用"
    if "spreadsheet" in archetypes or "sim_output" in archetypes or "model_cad" in archetypes:
        return "跨课题引用 · 实验数据与标定"
    if "manuscript" in archetypes or "verified_note" in archetypes or "presentation" in archetypes:
        return "跨课题引用 · 机理笔记与文稿引用"
    return "跨课题引用 · 方法/资料复用"


def _is_parent_child(
    src_pid: str,
    dst_pid: str,
    parent_map: dict[str, str | None],
) -> bool:
    return parent_map.get(src_pid) == dst_pid or parent_map.get(dst_pid) == src_pid


def _sync_seed_evidence(conn: sqlite3.Connection, now_iso: str) -> int:
    """Ensure every existing seed project-to-project edge has a `seed_prior` row in edge_evidence."""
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
            WHERE id = ?;
            """,
            (now_iso, eid),
        )
        synced += 1
    return synced


def build_autonomous_relations(conn: sqlite3.Connection) -> dict[str, Any]:
    """Discover directional cross-project knowledge edges strictly from verified independent evidence.

    Sources (ZERO keyword-only manufacturing):
    1. Cross-project `conversation -> file` (`discusses`) citations where `c.project_id != f.project_id`
       (both in `domain='research'`, excluding fork/branch copies & trivial parent-child pairs).
    2. Cross-project shared verified `full_sha256` research files (`>= 4 KiB`, non-regenerable).

    Populates `knowledge_edges` (`origin='inferred_evidence'`) and clickable `edge_evidence` rows,
    syncs `seed_prior` evidence on baseline seed edges, and prunes stale inferred edges whose
    underlying evidence no longer exists.
    """
    ensure_migrations(conn)
    now_iso = utc_now_iso()

    # Load project metadata (domain + parent_id)
    proj_rows = conn.execute(
        "SELECT id, parent_id, domain, short_label FROM projects;"
    ).fetchall()
    research_pids = {str(r["id"]) for r in proj_rows if str(r["domain"]) == "research"}
    parent_map: dict[str, str | None] = {str(r["id"]): r["parent_id"] for r in proj_rows}

    seed_synced = _sync_seed_evidence(conn, now_iso)

    active_inferred_edge_ids: set[int] = set()
    inferred_upserted = 0
    evidence_upserted = 0

    # -----------------------------------------------------------------------
    # Channel 1: Independent cross-project conversation -> file citations
    # -----------------------------------------------------------------------
    conv_file_rows = conn.execute(
        """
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
               f.is_regenerable AS is_regenerable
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

    # Group deduplicated independent (conv_id, file_id) items by directional (src_pid, dst_pid)
    pair_items: dict[tuple[str, str], dict[tuple[str, str], sqlite3.Row]] = defaultdict(dict)
    for r in conv_file_rows:
        src_pid = str(r["src_pid"])
        dst_pid = str(r["dst_pid"])
        if src_pid not in research_pids or dst_pid not in research_pids:
            continue
        if _is_parent_child(src_pid, dst_pid, parent_map):
            continue
        pair_items[(src_pid, dst_pid)][(str(r["conv_id"]), str(r["file_id"]))] = r

    for (src_pid, dst_pid), ev_dict in pair_items.items():
        ev_list = list(ev_dict.values())
        if not ev_list:
            continue

        distinct_convs = {str(x["conv_id"]) for x in ev_list}
        core_files = {str(x["file_id"]) for x in ev_list if int(x["is_regenerable"] or 0) == 0}
        distinct_dates = {str(x["valid_at"] or x["conv_ts"] or "")[:10] for x in ev_list if (x["valid_at"] or x["conv_ts"])}
        archetypes = {str(x["archetype"] or "") for x in ev_list}
        modalities = {str(x["modality"] or "") for x in ev_list}

        # Require >= 1 strong independent evidence item (at least 1 core non-regenerable file OR >= 2 independent convs)
        if len(core_files) == 0 and len(distinct_convs) < 2:
            continue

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
        summary_anchor = f"{len(ev_list)} cross-project file citations across {len(distinct_convs)} session(s) (e.g. {top_ev['file_name']})"
        latest_occ = max(str(x["valid_at"] or x["conv_ts"] or now_iso) for x in ev_list)

        # Upsert directional edge (merge cleanly if same (src, dst, edge_type) exists with origin='inferred_evidence')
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
                WHERE id = ?;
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
                    origin = 'inferred_evidence',
                    valid_at = excluded.valid_at,
                    invalid_at = NULL,
                    updated_at = excluded.updated_at;
                """,
                (src_pid, dst_pid, label, weight, summary_anchor, latest_occ, now_iso, len(ev_list), now_iso),
            )
            if cur.lastrowid:
                edge_id = int(cur.lastrowid)
            else:
                row_id = conn.execute(
                    """
                    SELECT id FROM knowledge_edges
                    WHERE source_kind = 'project' AND source_id = ?
                      AND target_kind = 'project' AND target_id = ?
                      AND edge_type = 'cites_cross_project' AND label = ?;
                    """,
                    (src_pid, dst_pid, label),
                ).fetchone()
                edge_id = int(row_id["id"]) if row_id else -1

        if edge_id <= 0:
            continue
        active_inferred_edge_ids.add(edge_id)
        inferred_upserted += 1

        # Refresh exact clickable evidence rows for this edge
        conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (edge_id,))
        for item in ev_list[:25]:
            coord_str = str(item["evidence_anchor"] or "").strip()
            has_exact_coord = any(tok in coord_str.lower() for tok in ("step ", "ord ", "line "))
            tier = "direct_evidence" if (has_exact_coord and int(item["is_regenerable"] or 0) == 0) else "inferred_evidence"
            src_id_key = f"{item['conv_id']}->{item['file_id']}"
            ev_title = f"{str(item['conv_title'])[:48]} → {item['file_name']}"
            ev_detail = f"[{item['agent']} · {coord_str or 'ref'}] {item['rel_path']}"
            occ = str(item["valid_at"] or item["conv_ts"] or now_iso)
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
    shared_rows = conn.execute(
        """
        SELECT full_sha256, project_id, id AS file_id, name, rel_path, size_bytes, mtime_iso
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
        if str(r["project_id"]) in research_pids:
            by_sha[str(r["full_sha256"])].append(r)

    sha_pairs: dict[tuple[str, str], list[tuple[str, sqlite3.Row, sqlite3.Row]]] = defaultdict(list)
    for sha, grp in by_sha.items():
        # Keep one representative file per distinct project
        by_proj: dict[str, sqlite3.Row] = {}
        for r in grp:
            pid = str(r["project_id"])
            if pid not in by_proj:
                by_proj[pid] = r
        pids = sorted(by_proj.keys())
        if len(pids) < 2 or len(pids) > 5:
            # Skip ubiquitous boilerplate copied across >5 projects
            continue
        for i in range(len(pids)):
            for j in range(i + 1, len(pids)):
                p1, p2 = pids[i], pids[j]
                if _is_parent_child(p1, p2, parent_map):
                    continue
                sha_pairs[(p1, p2)].append((sha, by_proj[p1], by_proj[p2]))

    for (p1, p2), items_sha in sha_pairs.items():
        if not items_sha:
            continue
        label = "跨课题共享 · 同源核验文件"
        weight = round(min(0.95, 0.65 + 0.08 * min(4, len(items_sha))), 4)
        sample_name = items_sha[0][1]["name"]
        summary_anchor = f"{len(items_sha)} SHA-256 verified shared asset(s) (e.g. {sample_name})"
        latest_occ = max(max(str(a["mtime_iso"]), str(b["mtime_iso"])) for _, a, b in items_sha)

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
                origin = 'inferred_evidence',
                valid_at = excluded.valid_at,
                invalid_at = NULL,
                updated_at = excluded.updated_at;
            """,
            (p1, p2, label, weight, summary_anchor, latest_occ, now_iso, len(items_sha), now_iso),
        )
        row_id = conn.execute(
            """
            SELECT id FROM knowledge_edges
            WHERE source_kind = 'project' AND source_id = ?
              AND target_kind = 'project' AND target_id = ?
              AND edge_type = 'shares_verified_asset' AND label = ?;
            """,
            (p1, p2, label),
        ).fetchone()
        if not row_id:
            continue
        edge_id = int(row_id["id"])
        active_inferred_edge_ids.add(edge_id)
        inferred_upserted += 1

        conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (edge_id,))
        for sha, fa, fb in items_sha[:15]:
            conn.execute(
                """
                INSERT OR REPLACE INTO edge_evidence (
                    edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                ) VALUES (?, 'direct_evidence', 'shared_sha256', ?, ?, ?, ?);
                """,
                (
                    edge_id,
                    f"{sha[:16]}:{fa['file_id']}:{fb['file_id']}",
                    f"同源 SHA-256 文件：{fa['name']}",
                    f"{fa['rel_path']}  ↔  {fb['rel_path']} ({int(fa['size_bytes']):,} B)",
                    max(str(fa["mtime_iso"]), str(fb["mtime_iso"])),
                ),
            )
            evidence_upserted += 1

    # -----------------------------------------------------------------------
    # Prune stale inferred edges whose underlying evidence disappeared
    # -----------------------------------------------------------------------
    existing_inferred = conn.execute(
        "SELECT id FROM knowledge_edges WHERE origin = 'inferred_evidence';"
    ).fetchall()
    stale_pruned = 0
    for r in existing_inferred:
        eid = int(r["id"])
        if eid not in active_inferred_edge_ids:
            conn.execute("DELETE FROM edge_evidence WHERE edge_id = ?;", (eid,))
            conn.execute("DELETE FROM knowledge_edges WHERE id = ?;", (eid,))
            stale_pruned += 1

    conn.commit()
    return {
        "seed_evidence_synced": seed_synced,
        "inferred_edges_upserted": inferred_upserted,
        "evidence_rows_upserted": evidence_upserted,
        "stale_edges_pruned": stale_pruned,
    }
