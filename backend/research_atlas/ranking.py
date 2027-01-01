"""Dual-Track Activity x Importance (S_main) + Anti-Forgetting FSRS-4/UCB1 (S_resurf) ranking engine."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from .schema import ensure_migrations, utc_now_iso

_RAW_EXP_EXTS: frozenset[str] = frozenset({".tif", ".tiff", ".emd", ".h5oina", ".dm3", ".dm4", ".dm5", ".oipx"})

_RE_TOKENS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-\.]*|[\u4e00-\u9fff]{2,}")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = ts.strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _extract_token_set(text: str) -> set[str]:
    return {t.lower() for t in _RE_TOKENS.findall(text) if len(t) >= 2}


def _row_to_ranking_dict(row: sqlite3.Row) -> dict[str, Any]:
    try:
        expl = json.loads(str(row["explanation_json"] or "{}"))
    except Exception:
        expl = {}
    return {
        "project_id": str(row["project_id"]),
        "s_main": round(float(row["s_main"]), 6),
        "s_resurf": round(float(row["s_resurf"]), 6),
        "activity_score": round(float(row["activity_score"]), 6),
        "importance_prior": round(float(row["importance_prior"]), 6),
        "urgency_factor": round(float(row["urgency_factor"]), 6),
        "bridge_factor": round(float(row["bridge_factor"]), 6),
        "cross_link_degree": int(row["cross_link_degree"]),
        "age_days": round(float(row["age_days"]), 2),
        "memory_stability_days": round(float(row["memory_stability_days"]), 2),
        "retrievability": round(float(row["retrievability"]), 6),
        "forgetting_deficit": round(float(row["forgetting_deficit"]), 6),
        "context_similarity": round(float(row["context_similarity"]), 6),
        "ucb_bonus": round(float(row["ucb_bonus"]), 6),
        "resurf_impressions": int(row["resurf_impressions"]),
        "snooze_count": int(row["snooze_count"]),
        "snoozed_until": row["snoozed_until"],
        "is_archived": bool(row["is_archived"]),
        "is_pinned": bool(row["is_pinned"]),
        "last_research_event_at": row["last_research_event_at"] if "last_research_event_at" in row.keys() else None,
        "last_viewed_at": row["last_viewed_at"] if "last_viewed_at" in row.keys() else None,
        "last_recommended_at": row["last_recommended_at"] if "last_recommended_at" in row.keys() else None,
        "last_progress_at": row["last_progress_at"] if "last_progress_at" in row.keys() else None,
        "resurf_reason_detail": row["resurf_reason_detail"] if "resurf_reason_detail" in row.keys() else None,
        "explanation": expl,
        "computed_at": str(row["computed_at"]),
    }


def recompute_ranking(conn: sqlite3.Connection, active_context: str = "") -> dict[str, Any]:
    """Compute Dual-Track S_main and S_resurf (FSRS-4 + UCB1) for all projects and persist ranking_state.

    Strictly follows ARCHITECTURE.md §4.3 equations plus Astra P0 first-class experimental batch weighting
    and honest attention_events feedback tracking.
    Returns: {projects_ranked, top_active_id, top_resurf_id}.
    """
    ensure_migrations(conn)
    now_dt = datetime.now(timezone.utc)
    now_iso = utc_now_iso()

    projects = conn.execute(
        """
        SELECT id, parent_id, name, short_label, summary, ownership, status, domain,
               verify_tier, is_pinned, deadline_at, open_loop_score, open_loops_json,
               tags_json, file_count, session_count, last_activity_at
        FROM projects;
        """
    ).fetchall()
    if not projects:
        return {"projects_ranked": 0, "top_active_id": None, "top_resurf_id": None}

    # Anchor reference clock to max(now, max last_activity_at within 2 days)
    act_dates = [_parse_iso(p["last_activity_at"]) for p in projects]
    valid_dates = [d for d in act_dates if d is not None]
    ref_dt = now_dt
    if valid_dates:
        max_act = max(valid_dates)
        if 0 < (max_act - now_dt).total_seconds() <= 172800:
            ref_dt = max_act

    t30_ns = int((ref_dt - timedelta(days=30)).timestamp() * 1e9)
    t30_iso = (ref_dt - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Preserve existing persisted FSRS/snooze/impression state
    existing_state: dict[str, sqlite3.Row] = {
        str(r["project_id"]): r
        for r in conn.execute("SELECT * FROM ranking_state;").fetchall()
    }

    # Build parent -> children map for umbrella activity rollups
    children_map: dict[str, list[str]] = defaultdict(list)
    for p in projects:
        if p["parent_id"]:
            children_map[str(p["parent_id"])].append(str(p["id"]))

    # 1. Gather 30-day action-weighted event counts per project:
    #    - Docs/slides = 10, User corrections/claims = 10, Raw experimental batches = 9,
    #      Agent sessions/pivots = 6, Code = 4, Regenerable sim outputs = 0.05
    evts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"doc": 0, "code": 0, "sim": 0, "agent": 0, "exp_batch": 0, "claims": 0}
    )
    exp_batch_keys: dict[str, set[tuple[str, str]]] = defaultdict(set)

    for r in conn.execute(
        """
        SELECT project_id, modality, archetype, ext, is_regenerable, parent_dir, substr(mtime_iso, 1, 10) AS day_str, COUNT(*) AS cnt
        FROM files
        WHERE is_excluded = 0 AND project_id IS NOT NULL AND mtime_ns >= ?
        GROUP BY project_id, modality, archetype, ext, is_regenerable, parent_dir, day_str;
        """,
        (t30_ns,),
    ).fetchall():
        pid = str(r["project_id"])
        cnt = int(r["cnt"])
        mod = str(r["modality"])
        arch = str(r["archetype"] or "")
        ext_low = str(r["ext"] or "").lower()
        regen = int(r["is_regenerable"])

        # Raw microscopy/characterization batches are first-class experimental events (NOT 0.05 sim noise!)
        if (arch == "micrograph_raw" or ext_low in _RAW_EXP_EXTS) and regen == 0:
            exp_batch_keys[pid].add((str(r["parent_dir"] or ""), str(r["day_str"] or "")))
        elif regen == 1 or mod in ("data", "archive"):
            evts[pid]["sim"] += cnt
        elif mod in ("doc", "slide"):
            evts[pid]["doc"] += cnt
        elif mod == "code":
            evts[pid]["code"] += cnt
        else:
            evts[pid]["sim"] += cnt

    for pid, bkeys in exp_batch_keys.items():
        evts[pid]["exp_batch"] = len(bkeys)

    for r in conn.execute(
        """
        SELECT project_id, COUNT(*) AS cnt
        FROM conversations
        WHERE project_id IS NOT NULL AND is_archived = 0 AND last_modified_at >= ?
        GROUP BY project_id;
        """,
        (t30_iso,),
    ).fetchall():
        evts[str(r["project_id"])]["agent"] += int(r["cnt"]) * 2

    for r in conn.execute(
        """
        SELECT project_id, COUNT(*) AS cnt, SUM(COALESCE(is_user_correction, 0)) AS corr_cnt
        FROM conversation_anchors
        WHERE project_id IS NOT NULL AND is_duplicate_branch = 0 AND created_at >= ?
        GROUP BY project_id;
        """,
        (t30_iso,),
    ).fetchall():
        pid = str(r["project_id"])
        evts[pid]["agent"] += min(25, int(r["cnt"]))
        evts[pid]["claims"] += min(10, int(r["corr_cnt"] or 0))

    # Real user attention feedback from attention_events
    attn_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "impressions": 0,
            "last_viewed_at": None,
            "last_recommended_at": None,
            "last_progress_at": None,
            "recent_dismiss_or_blocked": False,
        }
    )
    t14_iso = (ref_dt - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        for ar in conn.execute(
            """
            SELECT project_id, event_type, occurred_at
            FROM attention_events
            ORDER BY occurred_at ASC;
            """
        ).fetchall():
            apid = str(ar["project_id"])
            etype = str(ar["event_type"] or "").lower()
            occ = str(ar["occurred_at"] or "")
            st_a = attn_stats[apid]
            if etype == "impression":
                st_a["impressions"] += 1
                st_a["last_recommended_at"] = occ
            elif etype in ("open", "view"):
                st_a["last_viewed_at"] = occ
            elif etype in ("progress", "resume"):
                st_a["last_progress_at"] = occ
            elif etype in ("dismiss", "blocked") and occ >= t14_iso:
                st_a["recent_dismiss_or_blocked"] = True
    except sqlite3.Error:
        pass

    # Preload curated & autonomous cross-project edge evidence highlights for concrete resurf_reason_detail
    proj_short_labels = {str(p["id"]): str(p["short_label"]) for p in projects}
    inferred_link_notes: dict[str, list[str]] = defaultdict(list)
    try:
        for er in conn.execute(
            """
            SELECT ke.source_id, ke.target_id, ke.label, ke.evidence_count, ke.origin,
                   COUNT(ee.id) AS ev_cnt,
                   MAX(ee.title) AS sample_title
            FROM knowledge_edges ke
            LEFT JOIN edge_evidence ee ON ee.edge_id = ke.id
            WHERE ke.source_kind = 'project'
              AND ke.target_kind = 'project'
              AND ke.origin IN ('human', 'agent', 'inferred_evidence')
              AND ke.invalid_at IS NULL
            GROUP BY ke.id
            ORDER BY CASE ke.origin WHEN 'human' THEN 0 WHEN 'agent' THEN 1 ELSE 2 END ASC,
                     ke.weight DESC, ke.evidence_count DESC;
            """
        ).fetchall():
            s_id, t_id = str(er["source_id"]), str(er["target_id"])
            ev_n = max(int(er["evidence_count"] or 0), int(er["ev_cnt"] or 0))
            sample_t = str(er["sample_title"] or er["label"] or "").strip()
            s_lbl = proj_short_labels.get(s_id, s_id)
            t_lbl = proj_short_labels.get(t_id, t_id)
            note_s = f"跨项目关联「{t_lbl}」({ev_n} 条依据" + (f"：{sample_t[:72]}" if sample_t else "") + ")"
            note_t = f"被活跃项目「{s_lbl}」关联({ev_n} 条依据" + (f"：{sample_t[:72]}" if sample_t else "") + ")"
            inferred_link_notes[s_id].append(note_s)
            inferred_link_notes[t_id].append(note_t)
    except sqlite3.Error:
        pass

    # Roll up child events into parent umbrella projects (weighted slightly so umbrella reflects whole stream)
    rolled_evts: dict[str, dict[str, int]] = {}
    for p in projects:
        pid = str(p["id"])
        d = dict(evts[pid])
        for cid in children_map.get(pid, []):
            ce = evts[cid]
            d["doc"] += ce["doc"]
            d["code"] += ce["code"]
            d["sim"] += ce["sim"]
            d["agent"] += ce["agent"]
            d["exp_batch"] += ce["exp_batch"]
            d["claims"] += ce["claims"]
        rolled_evts[pid] = d

    # 2. Cross-project lateral knowledge graph degree & neighbor map
    lateral_neighbors: dict[str, set[str]] = defaultdict(set)
    for r in conn.execute(
        """
        SELECT source_kind, source_id, target_kind, target_id, edge_type
        FROM knowledge_edges
        WHERE invalid_at IS NULL;
        """
    ).fetchall():
        sk, sid, tk, tid, etype = (
            str(r["source_kind"]),
            str(r["source_id"]),
            str(r["target_kind"]),
            str(r["target_id"]),
            str(r["edge_type"]),
        )
        if sk == "project" and tk == "project" and etype != "parent_child":
            lateral_neighbors[sid].add(tid)
            lateral_neighbors[tid].add(sid)
        elif sk == "project" and tk == "concept":
            lateral_neighbors[sid].add(tid)

    # 3. First pass: compute Track 1 (S_main) + base factors for all projects
    prelim: dict[str, dict[str, Any]] = {}
    proj_tokens: dict[str, set[str]] = {}

    for p in projects:
        pid = str(p["id"])
        st_prev = existing_state.get(pid)
        status = str(p["status"])
        domain = str(p["domain"])
        is_archived = 1 if (status == "archived" or (st_prev is not None and int(st_prev["is_archived"]) == 1)) else 0
        is_pinned = int(p["is_pinned"])

        last_dt = _parse_iso(p["last_activity_at"])
        age_days = max(0.0, (ref_dt - last_dt).total_seconds() / 86400.0) if last_dt else 180.0

        e = rolled_evts[pid]
        w_evt = (
            10.0 * e["doc"]
            + 10.0 * e["claims"]
            + 9.0 * e["exp_batch"]
            + 6.0 * e["agent"]
            + 4.0 * e["code"]
            + 0.05 * e["sim"]
        )
        activity_score = math.log1p(max(0.0, w_evt)) * ((age_days + 1.0) ** -1.2)

        # Deadline urgency factor U_i
        deadline_dt = _parse_iso(p["deadline_at"])
        if deadline_dt is not None:
            days_until = (deadline_dt - ref_dt).total_seconds() / 86400.0
            urgency_factor = 1.0 + math.exp(-max(0.0, days_until) / 14.0)
        else:
            urgency_factor = 1.0

        # Cross-link bridge factor B_i
        deg_cross = len(lateral_neighbors.get(pid, set()))
        bridge_factor = 1.0 + 0.25 * math.log1p(deg_cross)

        verify_w = max(0.05, float(p["verify_tier"]))
        importance_prior = verify_w * urgency_factor * bridge_factor

        # Track 1 main score
        if is_archived:
            s_main = 0.01 * importance_prior
        else:
            pin_mult = 1.25 if is_pinned else 1.0
            # Equal 1.0 primary weight for both research & general engineering projects; light damping for reference/personal buckets
            dom_mult = 1.0 if domain in ("research", "general") else (0.65 if domain == "coursework" else 0.45)
            s_main = (activity_score + 0.05) * importance_prior * pin_mult * dom_mult

        tags = json.loads(p["tags_json"] or "[]")
        loops = json.loads(p["open_loops_json"] or "[]")
        tok_blob = f"{p['name']} {p['short_label']} {p['summary']} {' '.join(tags)} {' '.join(loops)}"
        proj_tokens[pid] = _extract_token_set(tok_blob)

        prelim[pid] = {
            "row": p,
            "prev": st_prev,
            "is_archived": is_archived,
            "is_pinned": is_pinned,
            "age_days": age_days,
            "evts": e,
            "w_evt": w_evt,
            "activity_score": activity_score,
            "urgency_factor": urgency_factor,
            "deg_cross": deg_cross,
            "bridge_factor": bridge_factor,
            "importance_prior": importance_prior,
            "s_main": s_main,
        }

    # Build active context set strictly per isolation scope (workspace group + domain) so high-velocity
    # general workspaces in separate groups never bias research resurfacing scores.
    def _proj_scope_key(row: sqlite3.Row) -> str:
        pkeys = set(row.keys())
        gid = str(row["group_id"] or "").strip() if "group_id" in pkeys else ""
        dom = str(row["domain"] or "research").strip().lower()
        if gid:
            return f"grp:{gid}:{dom}" if dom in ("research", "general") else f"grp:{gid}"
        return f"dom:{dom}"

    pids_by_scope: dict[str, list[str]] = defaultdict(list)
    for pid, info in prelim.items():
        if info["row"]["domain"] in ("research", "general") and info["is_archived"] == 0:
            pids_by_scope[_proj_scope_key(info["row"])].append(pid)

    base_ctx_tokens = _extract_token_set(active_context)
    ctx_tokens_by_scope: dict[str, set[str]] = {}
    top_active_by_scope: dict[str, set[str]] = {}
    for skey, spids in pids_by_scope.items():
        top3 = sorted(spids, key=lambda pid: prelim[pid]["s_main"], reverse=True)[:3]
        top_active_by_scope[skey] = set(top3)
        toks = set(base_ctx_tokens)
        for top_pid in top3:
            toks |= proj_tokens[top_pid]
        ctx_tokens_by_scope[skey] = toks

    # Total resurfacing impressions scoped per isolation group+domain for UCB1 exploration bonus
    n_views_by_scope: dict[str, int] = defaultdict(int)
    for info in prelim.values():
        skey_v = _proj_scope_key(info["row"])
        n_views_by_scope[skey_v] += (int(info["prev"]["resurf_impressions"]) if info["prev"] is not None else 0) + 1
    n_views_total = sum(n_views_by_scope.values())

    # 4. Second pass: compute Track 2 (S_resurf — FSRS-4 + UCB1) and persist
    best_main_id: str | None = None
    best_main_score = -1.0
    best_resurf_id: str | None = None
    best_resurf_score = -1.0

    for pid, info in prelim.items():
        p = info["row"]
        st_prev = info["prev"]
        status = str(p["status"])
        domain = str(p["domain"])
        age_days = float(info["age_days"])
        is_archived = int(info["is_archived"])
        is_pinned = int(info["is_pinned"])

        stability = float(st_prev["memory_stability_days"]) if st_prev is not None else 14.0
        stability = max(1.0, stability)
        stored_impressions = int(st_prev["resurf_impressions"]) if st_prev is not None else 0
        a_info = attn_stats[pid]
        impressions = max(stored_impressions, int(a_info["impressions"]))
        snooze_count = int(st_prev["snooze_count"]) if st_prev is not None else 0
        snoozed_until = st_prev["snoozed_until"] if st_prev is not None else None

        last_research_event_at = p["last_activity_at"]
        last_viewed_at = a_info["last_viewed_at"] or (
            st_prev["last_viewed_at"] if st_prev is not None and "last_viewed_at" in st_prev.keys() else None
        )
        last_recommended_at = a_info["last_recommended_at"] or (
            st_prev["last_recommended_at"] if st_prev is not None and "last_recommended_at" in st_prev.keys() else None
        )
        last_progress_at = a_info["last_progress_at"] or (
            st_prev["last_progress_at"] if st_prev is not None and "last_progress_at" in st_prev.keys() else None
        )

        snoozed_dt = _parse_iso(snoozed_until)
        is_currently_snoozed = snoozed_dt is not None and snoozed_dt > ref_dt

        # FSRS-4 retrievability & forgetting deficit
        retrievability = (1.0 + age_days / (9.0 * stability)) ** -1.0
        forgetting_deficit = max(0.0, 1.0 - retrievability)

        # Context similarity: token overlap with same-scope active work + lateral graph bridge to same-scope top-3 active projects
        skey = _proj_scope_key(p)
        scope_ctx_tokens = ctx_tokens_by_scope.get(skey, base_ctx_tokens)
        scope_top_active = top_active_by_scope.get(skey, set())
        ptoks = proj_tokens[pid]
        if ptoks and scope_ctx_tokens:
            overlap = len(ptoks & scope_ctx_tokens)
            union = len(ptoks | scope_ctx_tokens)
            tok_sim = min(1.0, (overlap / max(1, min(len(ptoks), 18))) * 0.75 + (overlap / max(1, union)) * 1.25)
        else:
            tok_sim = 0.0
        graph_bridge_active = 0.35 if (lateral_neighbors.get(pid, set()) & scope_top_active) else 0.0
        context_similarity = min(1.0, tok_sim + graph_bridge_active)

        # UCB1 exploration bonus (strictly scoped to the project's workspace group + domain)
        scope_views = n_views_by_scope.get(skey, n_views_total)
        ucb_bonus = 0.35 * math.sqrt((2.0 * math.log(scope_views + 1.0)) / (impressions + 1.0))

        # Open-loop weight L_i (dampen static reference / personal / infra buckets so real dormant research shines)
        open_loop_l = float(p["open_loop_score"])
        if status == "reference" or domain in ("personal", "infra"):
            open_loop_l *= 0.25
        elif domain == "coursework":
            open_loop_l *= 0.40
        if a_info["recent_dismiss_or_blocked"]:
            open_loop_l *= 0.35

        if age_days < 7.0 or is_archived == 1 or is_currently_snoozed:
            s_resurf = 0.0
        else:
            s_resurf = (
                forgetting_deficit
                * info["importance_prior"]
                * open_loop_l
                * (1.0 + 0.8 * context_similarity)
                * (1.0 + ucb_bonus)
            )

        # Concise, transparent explanation payload + concrete resurf_reason_detail
        e = info["evts"]
        main_parts: list[str] = []
        if e["doc"] or e["code"] or e["agent"] or e["exp_batch"] or e["claims"]:
            main_parts.append(
                f"30d: {e['doc']} docs/slides, {e['exp_batch']} exp batches, {e['agent']} agent events, {e['code']} code"
            )
        else:
            main_parts.append(f"Idle {age_days:.0f}d")
        if is_pinned:
            main_parts.append("pinned")
        if info["deg_cross"] > 0:
            main_parts.append(f"{info['deg_cross']} cross-project links")
        if p["deadline_at"]:
            main_parts.append(f"deadline {p['deadline_at'][:10]}")

        top_link_note = inferred_link_notes[pid][0] if inferred_link_notes.get(pid) else ""

        if is_archived:
            resurf_reason = "Archived (suppressed from orbit)"
            resurf_reason_detail = "已归档，不再进入拾遗推荐轨道。"
        elif is_currently_snoozed:
            resurf_reason = f"Snoozed until {str(snoozed_until)[:10]} (S={stability:.0f}d)"
            resurf_reason_detail = f"已延后至 {str(snoozed_until)[:10]}（记忆稳定度 S={stability:.0f} 天）。"
        elif age_days < 7.0:
            resurf_reason = f"Active recently ({age_days:.1f}d ago < 7d orbit threshold)"
            resurf_reason_detail = f"最近 {age_days:.1f} 天有研究进展，当前位于活跃主线。"
        else:
            resurf_reason = (
                f"Idle {age_days:.0f}d (forgetting {forgetting_deficit * 100:.0f}%, S={stability:.0f}d), "
                f"open-loop {float(p['open_loop_score']):.2f}, active-context match {context_similarity * 100:.0f}%"
            )
            # Keep evidence & FSRS retention metrics here; omit duplicate "待闭环" text
            # because the resurfacing card renders `未闭环：<open_loop>` directly underneath.
            detail_bits: list[str] = [
                f"距上次科研事件已 {age_days:.0f} 天（遗忘缺口 {forgetting_deficit * 100:.0f}%，记忆保留率 {retrievability * 100:.0f}%，S={stability:.0f} 天）"
            ]
            if top_link_note:
                detail_bits.append(top_link_note)
            elif context_similarity >= 0.05:
                detail_bits.append(f"与活跃主线主题相关度 {context_similarity * 100:.0f}%")
            resurf_reason_detail = "；".join(detail_bits)

        explanation = {
            "n_doc_30d": e["doc"],
            "n_exp_batch_30d": e["exp_batch"],
            "n_claims_30d": e["claims"],
            "n_agent_30d": e["agent"],
            "n_code_30d": e["code"],
            "n_sim_30d": e["sim"],
            "w_evt_30d": round(info["w_evt"], 2),
            "verify_tier": round(float(p["verify_tier"]), 2),
            "open_loop_score": round(float(p["open_loop_score"]), 2),
            "cross_links": info["deg_cross"],
            "real_impressions": int(a_info["impressions"]),
            "eligible_resurf": bool(s_resurf > 0),
            "main_reason": "; ".join(main_parts),
            "resurf_reason": resurf_reason,
            "resurf_reason_detail": resurf_reason_detail,
        }

        conn.execute(
            """
            INSERT INTO ranking_state (
                project_id, s_main, s_resurf, activity_score, importance_prior,
                urgency_factor, bridge_factor, cross_link_degree, age_days,
                memory_stability_days, retrievability, forgetting_deficit,
                context_similarity, ucb_bonus, resurf_impressions, snooze_count,
                snoozed_until, is_archived, is_pinned, explanation_json, computed_at,
                last_research_event_at, last_viewed_at, last_recommended_at,
                last_progress_at, resurf_reason_detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                s_main = excluded.s_main,
                s_resurf = excluded.s_resurf,
                activity_score = excluded.activity_score,
                importance_prior = excluded.importance_prior,
                urgency_factor = excluded.urgency_factor,
                bridge_factor = excluded.bridge_factor,
                cross_link_degree = excluded.cross_link_degree,
                age_days = excluded.age_days,
                memory_stability_days = excluded.memory_stability_days,
                retrievability = excluded.retrievability,
                forgetting_deficit = excluded.forgetting_deficit,
                context_similarity = excluded.context_similarity,
                ucb_bonus = excluded.ucb_bonus,
                resurf_impressions = excluded.resurf_impressions,
                snooze_count = excluded.snooze_count,
                snoozed_until = excluded.snoozed_until,
                is_archived = excluded.is_archived,
                is_pinned = excluded.is_pinned,
                explanation_json = excluded.explanation_json,
                computed_at = excluded.computed_at,
                last_research_event_at = excluded.last_research_event_at,
                last_viewed_at = excluded.last_viewed_at,
                last_recommended_at = excluded.last_recommended_at,
                last_progress_at = excluded.last_progress_at,
                resurf_reason_detail = excluded.resurf_reason_detail;
            """,
            (
                pid,
                round(info["s_main"], 6),
                round(s_resurf, 6),
                round(info["activity_score"], 6),
                round(info["importance_prior"], 6),
                round(info["urgency_factor"], 6),
                round(info["bridge_factor"], 6),
                info["deg_cross"],
                round(age_days, 2),
                round(stability, 2),
                round(retrievability, 6),
                round(forgetting_deficit, 6),
                round(context_similarity, 6),
                round(ucb_bonus, 6),
                impressions,
                snooze_count,
                snoozed_until,
                is_archived,
                is_pinned,
                json.dumps(explanation, ensure_ascii=False),
                now_iso,
                last_research_event_at,
                last_viewed_at,
                last_recommended_at,
                last_progress_at,
                resurf_reason_detail,
            ),
        )

        if domain in ("research", "general") and info["s_main"] > best_main_score:
            best_main_score = info["s_main"]
            best_main_id = pid
        if domain in ("research", "general") and s_resurf > best_resurf_score:
            best_resurf_score = s_resurf
            best_resurf_id = pid

    conn.commit()
    return {
        "projects_ranked": len(prelim),
        "top_active_id": best_main_id,
        "top_resurf_id": best_resurf_id,
    }


def apply_project_action(
    conn: sqlite3.Connection,
    project_id: str,
    action: str,
    snooze_days: int | None = None,
    deadline_at: str | None = None,
) -> dict[str, Any]:
    """Execute closed-loop ranking action (snooze/resume/archive/pin/unpin/set_deadline).

    Returns ProjectActionResponse-shaped dict matching frontend/src/types/atlas.ts.
    """
    proj = conn.execute(
        "SELECT id, status, is_pinned, deadline_at FROM projects WHERE id = ?;",
        (project_id,),
    ).fetchone()
    if proj is None:
        raise KeyError(f"Unknown project_id: {project_id}")

    now_dt = datetime.now(timezone.utc)
    now_iso = utc_now_iso()

    # Ensure ranking_state row exists
    st = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()
    if st is None:
        recompute_ranking(conn)
        st = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()

    act = action.strip().lower()
    if act == "snooze":
        days = int(snooze_days) if snooze_days and snooze_days > 0 else 14
        cur_stab = float(st["memory_stability_days"]) if st is not None else 14.0
        new_stab = min(365.0, max(14.0, cur_stab) * 2.0)
        until_iso = (now_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """
            UPDATE ranking_state
            SET memory_stability_days = ?,
                snooze_count = snooze_count + 1,
                resurf_impressions = resurf_impressions + 1,
                snoozed_until = ?,
                computed_at = ?
            WHERE project_id = ?;
            """,
            (new_stab, until_iso, now_iso, project_id),
        )
    elif act == "archive":
        conn.execute(
            "UPDATE projects SET status = 'archived', open_loop_score = 0.10, updated_at = ? WHERE id = ?;",
            (now_iso, project_id),
        )
        conn.execute(
            """
            UPDATE ranking_state
            SET is_archived = 1, memory_stability_days = 60.0, computed_at = ?
            WHERE project_id = ?;
            """,
            (now_iso, project_id),
        )
    elif act == "resume":
        conn.execute(
            """
            UPDATE projects
            SET status = 'active', last_activity_at = ?, updated_at = ?
            WHERE id = ?;
            """,
            (now_iso, now_iso, project_id),
        )
        conn.execute(
            """
            UPDATE ranking_state
            SET is_archived = 0, snoozed_until = NULL, memory_stability_days = 14.0, computed_at = ?
            WHERE project_id = ?;
            """,
            (now_iso, project_id),
        )
    elif act == "pin":
        conn.execute("UPDATE projects SET is_pinned = 1, updated_at = ? WHERE id = ?;", (now_iso, project_id))
        conn.execute("UPDATE ranking_state SET is_pinned = 1, computed_at = ? WHERE project_id = ?;", (now_iso, project_id))
    elif act == "unpin":
        conn.execute("UPDATE projects SET is_pinned = 0, updated_at = ? WHERE id = ?;", (now_iso, project_id))
        conn.execute("UPDATE ranking_state SET is_pinned = 0, computed_at = ? WHERE project_id = ?;", (now_iso, project_id))
    elif act == "set_deadline":
        conn.execute(
            "UPDATE projects SET deadline_at = ?, updated_at = ? WHERE id = ?;",
            (deadline_at, now_iso, project_id),
        )
    else:
        raise ValueError(f"Unsupported project action: {action}")

    # Log honest attention feedback event
    ev_map = {
        "snooze": "snooze",
        "resume": "resume",
        "archive": "dismiss",
        "pin": "progress",
        "unpin": "open",
        "set_deadline": "progress",
    }
    try:
        ensure_migrations(conn)
        conn.execute(
            """
            INSERT INTO attention_events (project_id, event_type, occurred_at, source, outcome, detail)
            VALUES (?, ?, ?, 'action_api', ?, ?);
            """,
            (
                project_id,
                ev_map.get(act, act),
                now_iso,
                act,
                f"snooze_days={snooze_days}" if act == "snooze" else (f"deadline={deadline_at}" if act == "set_deadline" else act),
            ),
        )
    except sqlite3.Error:
        pass

    conn.commit()
    recompute_ranking(conn)

    proj_after = conn.execute(
        "SELECT id, status, is_pinned, deadline_at FROM projects WHERE id = ?;",
        (project_id,),
    ).fetchone()
    st_after = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()
    assert proj_after is not None and st_after is not None

    return {
        "ok": True,
        "project_id": project_id,
        "action": act,
        "ranking": _row_to_ranking_dict(st_after),
        "status": str(proj_after["status"]),
        "is_pinned": bool(proj_after["is_pinned"]),
        "deadline_at": proj_after["deadline_at"],
    }
