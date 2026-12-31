"""Authoritative Epistemic Deliverable Evidence & Key-Results Engine.

Single backend source of truth determining which artifacts qualify as a project's
`key_results` (for both Spatial Canvas right-hand Key Results stage and Homepage
project hero previews), strictly separating verified human/advisor ground truth
from provenance-backed evidence and unconfirmed heuristic candidates.

Epistemic Tiers (strictly non-conflated):
  1. `confirmed`:
       - Explicit user/advisor decision in `file_decisions` (`source='user'`,
         `review_state='verified'`, `adoption_state IN ('submitted','published','adopted')`), OR
       - Institutional submitted/approved degree receipts & thesis finals.
  2. `provenance_backed`:
       - `root_promoted`: File physically copied by the researcher from a deep
         `outputs/` / `cases/` / `figures/` directory up to a shallow project root
         (verified by exact SHA-256 / content_hash / size match; suppresses the
         redundant deep copy automatically).
       - `report_cited`: Figure or interactive HTML showcase explicitly referenced
         by filename inside a project's latest formal report/manuscript (`.md`,
         `.pdf`, `.docx`, `.tex`).
  3. `auto_candidate`:
       - Strictly vetted standalone deliverables (formal reports, interactive HTML
         showcases, latest-run curated figures, or AST/script-paired plots) ONLY
         surfaced when a project has zero `confirmed` items, and explicitly tagged
         `自动识别·待确认` so the UI never impersonates human/advisor confirmation.

Hard Backend Invariants (enforced across all projects):
  - ZERO unpaired CSV/TSV/DAT/JSON/NPZ tables or synthetic sparklines in `key_results`.
  - ZERO `Copy of `, `- Copy`, `副本`, `sync-conflict`, `1.pptx`, `1.docx`, or scratch/tmp files.
  - ZERO user-rejected (`review_state='rejected'` / `adoption_state='withdrawn'`) items.
  - ZERO older numbered-run outputs when a newer numbered run exists in the same
    campaign (e.g. `01_initial_run` superseded by `02_final_run`), and
    ZERO older versioned deliverables (`v02` superseded by `v05`).
  - ZERO artifacts explicitly flagged as wrong/rejected in advisor/user correction
    conversation anchors (`is_user_correction = 1` + rejection cue co-occurring
    with the file stem / figure tag / run folder).
  - ZERO content-duplicate cards (`full_sha256` / `content_hash` / `(stem, size)`).
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import is_privacy_excluded
from .thumb_engine import (
    infer_file_role_and_summary,
    infer_preview_kind,
    make_file_thumb_url,
    normalize_ext,
)

# Extensions eligible to appear as visual/deliverable key results (NEVER raw CSV/JSON/NPZ/TXT/LOG!)
KEY_RESULT_VISUAL_EXTS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".pptx",
        ".ppt",
        ".docx",
        ".doc",
        ".html",
        ".htm",
        ".png",
        ".tif",
        ".tiff",
        ".svg",
        ".jpg",
        ".jpeg",
        ".webp",
        ".emd",
    }
)

_COPY_OR_SCRATCH_RE = re.compile(
    r"(?:^copy\s+of\s+|(?:^|[\s_-])copy(?:\s*\(\d+\))?\.|副本|sync-conflict|^1\.(?:docx|pptx)$|_smoke|candidate\.pptx|log_only\.pptx|round_only\.pptx)",
    re.IGNORECASE,
)
_BAD_PATH_SEGMENTS: tuple[str, ...] = (
    "/tmp/",
    "/_tmp/",
    "/qa_audit",
    "/docx_render_check/",
    "/.codex-build/",
    "/.tmp_pdfium/",
    "/snapshots/",
    "/node_modules/",
    "/site-packages/",
    "/.git/",
    "/backup/",
    "/old/",
    "/archive/",
    "/__pycache__/",
    "/build/",
)
_NUMBERED_RUN_RE = re.compile(r"^(.*?/(?:outputs|runs|iterations|versions))/(\d{2,3})_([^/]+)/", re.IGNORECASE)
_VERSION_SUFFIX_RE = re.compile(r"^(.+?)[_\-\s]*v(\d+(?:\.\d+)?)$", re.IGNORECASE)
_CITED_ARTIFACT_RE = re.compile(
    r"([A-Za-z0-9_\-\u4e00-\u9fff]+?\.(?:png|tif|tiff|svg|pdf|html|htm|pptx|jpg|jpeg))",
    re.IGNORECASE,
)
_CONV_REJECTION_CUES: tuple[str, ...] = (
    "算出来不对",
    "算错了",
    "太厚",
    "不对",
    "画错了",
    "废弃",
    "弃用",
    "作废",
    "重算",
    "不采用",
    "不要用",
    "有bug",
    "出错了",
)
_FIG_TAG_RE = re.compile(r"\b(?:fig(?:ure)?\s*[_-]?\s*(\d+[a-z]?)|图\s*(\d+[a-z]?))", re.IGNORECASE)
_RUN_DIR_MENTION_RE = re.compile(r"\b(\d{2}_[a-z0-9_]{3,})\b", re.IGNORECASE)


def _rget(row: Any, key: str, default: Any = None) -> Any:
    try:
        v = row[key]
        return default if v is None else v
    except Exception:
        return default


def is_hard_blocked_key_result(name: str, rel_path: str, ext_l: str, row: Any) -> bool:
    """Hard gate: returns True if an artifact must NEVER be auto-promoted to key_results."""
    rev = str(_rget(row, "review_state", "") or "")
    adopt = str(_rget(row, "adoption_state", "") or "")
    ver_st = str(_rget(row, "version_state", "") or "")
    tier = str(_rget(row, "verification_tier", "") or "")
    role = str(_rget(row, "deliverable_role", "") or "")

    if rev == "rejected" or adopt == "withdrawn":
        return True
    if ver_st in ("historical", "duplicate") or tier in ("superseded", "ai_draft"):
        return True
    if role in ("vendored_env", "ai_process_junk", "version_history"):
        return True
    if ext_l not in KEY_RESULT_VISUAL_EXTS:
        return True

    nm_l = (name or "").strip().lower()
    rel_l = "/" + (rel_path or "").replace("\\", "/").strip("/").lower() + "/"
    if _COPY_OR_SCRATCH_RE.search(nm_l):
        return True
    if any(seg in rel_l for seg in _BAD_PATH_SEGMENTS):
        return True
    if is_privacy_excluded(rel_path or "")[0]:
        return True
    # Block URL-encoded ghost duplicate folders (e.g. `Projects/My%20Project/...`)
    if "%20" in rel_l:
        return True
    return False


def _detect_root_promoted_files(rows: list[sqlite3.Row]) -> tuple[set[str], set[str]]:
    """Detect files physically copied from deep output/case dirs up to shallow project roots.

    Returns `(promoted_shallow_fids, shadowed_deep_fids)`.
    """
    by_sig: dict[str, list[tuple[int, str, str]]] = {}
    for r in rows:
        fid = str(r["id"])
        rel = str(r["rel_path"] or "").replace("\\", "/").strip("/")
        if not rel:
            continue
        depth = rel.count("/")
        sz = int(_rget(r, "size_bytes", 0) or 0)
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or ""))
        if sz < 4096 or ext_l not in KEY_RESULT_VISUAL_EXTS:
            continue
        sha = str(_rget(r, "full_sha256", "") or _rget(r, "content_hash", "") or "").strip()
        sig = f"sha:{sha}" if len(sha) >= 16 else f"sz:{ext_l}:{sz}"
        by_sig.setdefault(sig, []).append((depth, fid, rel.lower()))

    promoted: set[str] = set()
    shadowed: set[str] = set()
    for grp in by_sig.values():
        if len(grp) < 2:
            continue
        grp.sort(key=lambda x: x[0])
        min_depth = grp[0][0]
        max_depth = grp[-1][0]
        if max_depth - min_depth >= 2 and min_depth <= 2:
            deep_from_outputs = any(
                ("/outputs/" in rl or "/figures/" in rl or "/cases/" in rl or "/webapp/" in rl)
                for d, _, rl in grp
                if d > min_depth
            )
            if deep_from_outputs:
                for d, fid, _ in grp:
                    if d == min_depth:
                        promoted.add(fid)
                    else:
                        shadowed.add(fid)
    return promoted, shadowed


def _detect_superseded_numbered_runs(rows: list[sqlite3.Row]) -> set[str]:
    """Identify files sitting in older numbered run directories (e.g. `01_pilot_run` when `02_final_run` exists)."""
    max_num_by_parent: dict[str, int] = {}
    parsed_run_by_fid: dict[str, tuple[str, int]] = {}
    for r in rows:
        rel = "/" + str(r["rel_path"] or "").replace("\\", "/").strip("/")
        m = _NUMBERED_RUN_RE.match(rel)
        if not m:
            continue
        parent_key = m.group(1).lower()
        run_num = int(m.group(2))
        fid = str(r["id"])
        parsed_run_by_fid[fid] = (parent_key, run_num)
        if run_num > max_num_by_parent.get(parent_key, -1):
            max_num_by_parent[parent_key] = run_num

    superseded: set[str] = set()
    for fid, (parent_key, run_num) in parsed_run_by_fid.items():
        if run_num < max_num_by_parent.get(parent_key, run_num):
            superseded.add(fid)
    return superseded


def _detect_superseded_version_stems(rows: list[sqlite3.Row]) -> set[str]:
    """Identify older `*_v02.pptx` when `*_v05.pptx` exists in the same project/ext family,
    and older unversioned `foo.pdf` strictly older than `foo_v05.pdf`."""
    max_ver: dict[tuple[str, str], tuple[float, int]] = {}
    ver_by_fid: dict[str, tuple[tuple[str, str], float]] = {}
    unversioned_by_key: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for r in rows:
        nm = str(r["name"] or "")
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), nm)
        stem = Path(nm).stem.lower()
        mtime_i = int(_rget(r, "mtime_ns", 0) or 0)
        fid = str(r["id"])
        m = _VERSION_SUFFIX_RE.match(stem)
        if not m:
            plain_k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", stem)
            if len(plain_k) >= 4:
                unversioned_by_key.setdefault((plain_k, ext_l), []).append((fid, mtime_i))
            continue
        base_k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", m.group(1))
        if len(base_k) < 4:
            continue
        try:
            v_num = float(m.group(2))
        except ValueError:
            continue
        key = (base_k, ext_l)
        ver_by_fid[fid] = (key, v_num)
        cur_best = max_ver.get(key)
        if cur_best is None or v_num > cur_best[0]:
            max_ver[key] = (v_num, mtime_i)

    superseded: set[str] = set()
    for fid, (key, v_num) in ver_by_fid.items():
        if v_num < max_ver[key][0]:
            superseded.add(fid)
    for key, (best_v, best_mtime) in max_ver.items():
        if best_v >= 2.0:
            for ufid, umtime in unversioned_by_key.get(key, ()):
                if umtime > 0 and best_mtime > 0 and umtime < best_mtime:
                    superseded.add(ufid)
    return superseded


def _extract_report_citations(rows: list[sqlite3.Row], superseded_runs: set[str]) -> dict[str, str]:
    """Scan formal reports/manuscripts (`.md`, `.tex`, `.pdf` preview) for cited figures/HTMLs.

    Returns `{cited_filename_lower: citing_report_name}`.
    """
    cited_by: dict[str, str] = {}
    report_rows: list[sqlite3.Row] = []
    for r in rows:
        fid = str(r["id"])
        if fid in superseded_runs:
            continue
        nm = str(r["name"] or "")
        nm_l = nm.lower()
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), nm)
        if ext_l not in (".md", ".pdf", ".tex", ".docx"):
            continue
        if str(_rget(r, "review_state", "") or "") == "rejected":
            continue
        is_formal_report = (
            str(_rget(r, "review_state", "") or "") == "verified"
            or str(_rget(r, "adoption_state", "") or "") in ("submitted", "published")
            or (
                int(_rget(r, "is_canonical", 0) or 0) == 1
                and any(k in nm_l for k in ("report", "thesis", "manuscript", "proposal", "报告", "论文"))
            )
        )
        if is_formal_report:
            report_rows.append(r)

    report_rows.sort(
        key=lambda r: (
            0 if str(_rget(r, "review_state", "") or "") == "verified" else 1,
            -int(_rget(r, "mtime_ns", 0) or 0),
        )
    )

    for rr in report_rows[:6]:
        r_name = str(rr["name"] or "")
        ext_l = normalize_ext(str(_rget(rr, "ext", "") or ""), r_name)
        text_chunks: list[str] = []
        prev = str(_rget(rr, "extracted_text_preview", "") or "")
        if prev:
            text_chunks.append(prev)
        # For Markdown/LaTeX formal reports, bounded fast read (<= 160 KiB) catches figure refs near end of doc!
        if ext_l in (".md", ".tex"):
            abs_p = Path(str(_rget(rr, "abs_path", "") or ""))
            try:
                if abs_p.exists() and abs_p.is_file() and abs_p.stat().st_size <= 262_144:
                    text_chunks.append(abs_p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
        blob = "\n".join(text_chunks)
        for m in _CITED_ARTIFACT_RE.finditer(blob):
            ref_nm = m.group(1).strip().lower()
            if ref_nm and ref_nm != r_name.lower() and ref_nm not in cited_by:
                cited_by[ref_nm] = r_name
    return cited_by


def _detect_conversation_rejected_patterns(
    conn: sqlite3.Connection,
    scope_pids: list[str],
) -> tuple[set[str], set[str], set[str]]:
    """Extract figure tags (e.g. 'fig7'), run dirs (e.g. '01_pilot_run'), and filenames
    explicitly critiqued/rejected in user/reviewer correction conversation anchors.
    """
    rejected_fig_nums: set[str] = set()
    rejected_runs: set[str] = set()
    rejected_filenames: set[str] = set()
    if not scope_pids:
        return rejected_fig_nums, rejected_runs, rejected_filenames

    ph = ",".join("?" for _ in scope_pids)
    try:
        anchors = conn.execute(
            f"""
            SELECT title, summary, is_user_correction
            FROM conversation_anchors
            WHERE project_id IN ({ph}) AND COALESCE(is_duplicate_branch, 0) = 0
            ORDER BY created_at DESC
            LIMIT 80;
            """,
            scope_pids,
        ).fetchall()
    except sqlite3.OperationalError:
        return rejected_fig_nums, rejected_runs, rejected_filenames

    for ar in anchors:
        txt = f"{ar['title'] or ''} {ar['summary'] or ''}"
        if not any(cue in txt for cue in _CONV_REJECTION_CUES):
            continue
        for fm in _FIG_TAG_RE.finditer(txt):
            num_raw = (fm.group(1) or fm.group(2) or "").lower()
            digits = re.match(r"^(\d+)", num_raw)
            if digits:
                rejected_fig_nums.add(f"fig{digits.group(1)}")
        for rm in _RUN_DIR_MENTION_RE.finditer(txt.lower()):
            rejected_runs.add(rm.group(1))
        for cm in _CITED_ARTIFACT_RE.finditer(txt):
            rejected_filenames.add(cm.group(1).lower())

    return rejected_fig_nums, rejected_runs, rejected_filenames


def _is_flagged_by_conversation_rejection(
    name: str,
    rel_path: str,
    rejected_fig_nums: set[str],
    rejected_runs: set[str],
    rejected_filenames: set[str],
) -> bool:
    nm_l = (name or "").lower()
    rel_l = (rel_path or "").replace("\\", "/").lower()
    if nm_l in rejected_filenames:
        return True
    if any(f"/{rd}/" in f"/{rel_l}/" for rd in rejected_runs):
        return True
    for ftag in rejected_fig_nums:
        if re.match(rf"^{re.escape(ftag)}(?:[a-z]?[_\-\.]|$)", nm_l):
            return True
    return False


def compute_authoritative_key_results(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    scope_pids: list[str],
    scope_sql: str,
    scope_params: list[Any],
    branches_out: list[dict[str, Any]],
    user_decision_map: dict[str, dict[str, Any]],
    media_id_by_fid: dict[str, str],
    slide_cnt_by_fid: dict[str, int],
    max_results: int = 5,
) -> tuple[list[dict[str, Any]], str]:
    """Compute authoritative backend `key_results` + `key_results_mode` (`confirmed_only` | `evidence_candidates`)."""
    # Query bounded pool of visual/deliverable/report files across scope (index-backed on `project_id`)
    pool_rows = conn.execute(
        f"""
        SELECT id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
               size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
               modality, verification_tier, verify_weight, is_canonical, is_regenerable,
               one_line_abstract, SUBSTR(extracted_text_preview, 1, 2000) AS extracted_text_preview,
               page_count, metadata_json, origin, review_state, version_state, adoption_state,
               deliverable_role
        FROM files
        WHERE ({scope_sql}) AND is_excluded = 0
          AND (
              COALESCE(review_state, '') = 'verified'
              OR COALESCE(adoption_state, '') IN ('submitted', 'published', 'adopted')
              OR is_canonical = 1
              OR LOWER(ext) IN ('.pdf', '.pptx', '.html', '.htm', '.docx')
          )
        ORDER BY
            CASE
                WHEN COALESCE(review_state, '') = 'verified' AND COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 0
                WHEN COALESCE(review_state, '') = 'verified' THEN 1
                WHEN COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 2
                ELSE 3
            END ASC,
            is_canonical DESC, verify_weight DESC, mtime_ns DESC
        LIMIT 320;
        """,
        scope_params,
    ).fetchall()

    # Map file_id / subproject_id -> branch_id so every KeyResultItem binds accurately to its source branch
    branch_by_fid: dict[str, str] = {}
    branch_by_subpid: dict[str, str] = {}
    for b in branches_out:
        bid = str(b["branch_id"])
        spid = str(b.get("subproject_id") or "")
        if spid and spid not in branch_by_subpid:
            branch_by_subpid[spid] = bid
        for fc in b.get("face_up_cards") or []:
            branch_by_fid[str(fc["file_id"])] = bid
        for st in b.get("data_suites") or []:
            for pp in st.get("paired_plot_files") or []:
                branch_by_fid.setdefault(str(pp["file_id"]), bid)

    default_branch_id = str(branches_out[0]["branch_id"]) if branches_out else f"br-{project_id}-trunk"

    promoted_fids, shadowed_deep_fids = _detect_root_promoted_files(pool_rows)
    superseded_run_fids = _detect_superseded_numbered_runs(pool_rows)
    superseded_ver_fids = _detect_superseded_version_stems(pool_rows)
    cited_map = _extract_report_citations(pool_rows, superseded_run_fids)
    rej_figs, rej_runs, rej_names = _detect_conversation_rejected_patterns(conn, scope_pids)

    # Also ensure any cited figure that had `is_canonical = 0` in the same scope is pulled in!
    if cited_map:
        existing_names = {str(r["name"] or "").lower() for r in pool_rows}
        missing_cited = [nm for nm in cited_map.keys() if nm not in existing_names][:12]
        if missing_cited:
            ph_mc = ",".join("?" for _ in missing_cited)
            extra_rows = conn.execute(
                f"""
                SELECT id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                       size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                       modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                       one_line_abstract, '' AS extracted_text_preview,
                       page_count, metadata_json, origin, review_state, version_state, adoption_state,
                       deliverable_role
                FROM files
                WHERE ({scope_sql}) AND is_excluded = 0 AND LOWER(name) IN ({ph_mc})
                ORDER BY mtime_ns DESC
                LIMIT 24;
                """,
                [*scope_params, *missing_cited],
            ).fetchall()
            if extra_rows:
                pool_rows = [*pool_rows, *extra_rows]
                superseded_run_fids |= _detect_superseded_numbered_runs(extra_rows)

    is_umbrella_scope = len(scope_pids) > 1

    def _resolve_branch_id(r: sqlite3.Row) -> str:
        fid = str(r["id"])
        if fid in branch_by_fid:
            return branch_by_fid[fid]
        pid_r = str(_rget(r, "project_id", "") or "")
        ext_l = normalize_ext(str(_rget(r, "ext", "") or ""), str(_rget(r, "name", "") or ""))
        if is_umbrella_scope and pid_r in branch_by_subpid:
            return branch_by_subpid[pid_r]
        if ext_l in (".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".webp", ".emd"):
            vis_b = next(
                (b["branch_id"] for b in branches_out if "图" in b.get("label", "") or "显微" in b.get("label", "")),
                None,
            )
            if vis_b:
                return str(vis_b)
        if ext_l in (".pdf", ".pptx", ".ppt", ".docx", ".doc", ".html", ".htm"):
            doc_b = next(
                (b["branch_id"] for b in branches_out if "定稿" in b.get("label", "") or "汇报" in b.get("label", "")),
                None,
            )
            if doc_b:
                return str(doc_b)
        return default_branch_id

    scored_candidates: list[tuple[int, float, dict[str, Any]]] = []
    seen_fids: set[str] = set()

    for r in pool_rows:
        fid = str(r["id"])
        if fid in seen_fids:
            continue
        seen_fids.add(fid)

        name = str(r["name"] or "")
        rel_path = str(r["rel_path"] or "")
        ext_s = str(r["ext"] or "")
        ext_l = normalize_ext(ext_s, name)

        udec = user_decision_map.get(fid)
        rev_state = str(_rget(r, "review_state", "") or "unreviewed")
        adopt_state = str(_rget(r, "adoption_state", "") or "proposed")
        deliv_role, base_badge, human_sum = infer_file_role_and_summary(r)

        # Strict Tier 1 check: ONLY explicit user/advisor confirmation OR verified official submission!
        is_explicit_user_confirmed = bool(
            udec
            and udec.get("review_state") == "verified"
            and udec.get("adoption_state") in ("submitted", "published", "adopted")
        )
        is_official_submission = bool(
            (adopt_state in ("submitted", "published") or deliv_role == "submitted_final")
            and rev_state != "rejected"
        )
        is_confirmed = is_explicit_user_confirmed or is_official_submission

        if not is_confirmed:
            if is_hard_blocked_key_result(name, rel_path, ext_l, r):
                continue
            if fid in shadowed_deep_fids or fid in superseded_run_fids or fid in superseded_ver_fids:
                continue
            if _is_flagged_by_conversation_rejection(name, rel_path, rej_figs, rej_runs, rej_names):
                continue
        else:
            # Even confirmed items must still have a renderable visual/doc preview
            if ext_l not in KEY_RESULT_VISUAL_EXTS or rev_state == "rejected" or adopt_state == "withdrawn":
                continue

        thumb_u = make_file_thumb_url(fid, ext_l, fallback_name=name, width=960)
        if not thumb_u:
            continue

        nm_l = name.lower()
        is_root_promoted = fid in promoted_fids
        citing_report = cited_map.get(nm_l)
        is_report_cited = bool(citing_report)
        decision_note = str(udec.get("note") or "").strip() if udec else ""

        # Strict external-reference gate: literature PDFs (e.g. Nature/Acta papers cited inside
        # a researcher's own notes) must NEVER be promoted into a project's own deliverables!
        is_external_paper_pdf = bool(
            ext_l == ".pdf"
            and re.search(
                r"(?:^|[_\-\s])(?:nature|natcommun|science|acta|scripta|prb|prl|japplphys|applphys|metallmater|calphad|materials?)[_\-\s]*(?:19|20)\d{2}",
                nm_l,
            )
        )
        is_ref_only = (
            str(_rget(r, "verification_tier", "") or "") == "reference"
            or str(_rget(r, "origin", "") or "") == "external"
            or deliv_role in ("reference_literature", "raw_experimental", "raw_simulation")
            or is_external_paper_pdf
        )

        if is_confirmed:
            ev_tier = "confirmed"
            if decision_note and ("导师" in decision_note or "老师" in decision_note):
                ev_badge = "已与导师确认"
            elif is_explicit_user_confirmed:
                ev_badge = "已确认成果"
            else:
                ev_badge = "正式提交定稿"
            ev_reason = decision_note or ("正式提交/核准定稿" if is_official_submission else "已人工核定为关键成果")
            tier_rank = 0
        else:
            if is_ref_only and project_id not in ("reference-literature-library", "static-textbooks-library"):
                continue
            if is_root_promoted or is_report_cited:
                ev_tier = "provenance_backed"
                if is_root_promoted:
                    ev_badge = "根目录精选"
                    ev_reason = "已从深层计算输出目录复制到课题根目录"
                else:
                    ev_badge = "报告引用"
                    ev_reason = f"正式报告《{citing_report}》直接引用"
                tier_rank = 1
            else:
                ev_tier = "auto_candidate"
                ev_badge = "自动识别·待确认"
                ev_reason = "依据课题主线文档/排版图自动识别，悬停可一键确认或移出"
                tier_rank = 2

        # Fine-grained intra-tier ranking (real reports, interactive showcases, curated figures > slides)
        ext_bonus = 0.0
        if ext_l in (".png", ".tif", ".tiff", ".svg", ".emd"):
            ext_bonus = 18.0 if deliv_role == "curated_figure" or is_report_cited else 10.0
        elif ext_l == ".pdf":
            ext_bonus = 20.0 if any(k in nm_l for k in ("thesis", "report", "proposal", "报告", "论文")) else 14.0
        elif ext_l in (".html", ".htm"):
            ext_bonus = 19.0
        elif ext_l == ".pptx":
            ext_bonus = 11.0
        elif ext_l in (".docx", ".doc"):
            ext_bonus = 12.0

        vw = float(_rget(r, "verify_weight", 0.5) or 0.5)
        mtime_s = float(_rget(r, "mtime_ns", 0) or 0) / 1e18
        score = ext_bonus + vw * 10.0 + mtime_s + (6.0 if is_root_promoted else 0.0) + (5.0 if is_report_cited else 0.0)

        sha_dedup = str(_rget(r, "full_sha256", "") or _rget(r, "content_hash", "") or "").strip()
        dedup_key = f"sha:{sha_dedup}" if len(sha_dedup) >= 16 else f"nm:{nm_l}:{int(_rget(r, 'size_bytes', 0) or 0)}"
        scnt = slide_cnt_by_fid.get(fid) or (int(r["page_count"]) if ext_l in (".pptx", ".ppt") and r["page_count"] else None)
        pcnt = int(r["page_count"]) if r["page_count"] is not None else scnt

        item = {
            "result_id": f"kr-{fid}",
            "file_id": fid,
            "media_id": media_id_by_fid.get(fid),
            "source_branch_id": _resolve_branch_id(r),
            "name": name,
            "rel_path": rel_path,
            "abs_path": str(_rget(r, "abs_path", "") or ""),
            "ext": ext_s,
            "size_bytes": int(_rget(r, "size_bytes", 0) or 0),
            "mtime_iso": str(_rget(r, "mtime_iso", "") or ""),
            "human_summary": human_sum,
            "thumb_url": thumb_u,
            "preview_kind": infer_preview_kind(ext_l, name),
            "page_count": pcnt,
            "slide_count": scnt,
            "deliverable_role": deliv_role,
            "role_badge": ev_badge if is_confirmed else base_badge,
            "evidence_tier": ev_tier,
            "evidence_badge": ev_badge,
            "evidence_reason_zh": ev_reason,
            "is_user_confirmed": is_explicit_user_confirmed,
            "is_confirmed": is_confirmed,
            "decision_note": decision_note or None,
            "_dedup_key": dedup_key,
        }
        scored_candidates.append((tier_rank, -score, item))

    # Strict epistemic mode separation:
    # If ANY explicit user/advisor-confirmed items exist, show ONLY confirmed items (zero unconfirmed pollution!).
    explicit_confirmed = [x for x in scored_candidates if x[2]["is_user_confirmed"]]
    official_confirmed = [x for x in scored_candidates if x[2]["is_confirmed"]]

    if explicit_confirmed:
        chosen_pool = explicit_confirmed
        mode = "confirmed_only"
    elif official_confirmed:
        chosen_pool = official_confirmed
        mode = "confirmed_only"
    else:
        chosen_pool = scored_candidates
        mode = "evidence_candidates"

    chosen_pool.sort(key=lambda x: (x[0], x[1]))

    results_out: list[dict[str, Any]] = []
    seen_dedup: set[str] = set()
    seen_names: set[str] = set()
    seen_fig_stems: set[str] = set()
    for _, _, item in chosen_pool:
        dk = str(item.pop("_dedup_key", "") or item["file_id"])
        nm_key = str(item.get("name") or "").strip().lower()
        ext_item = normalize_ext(str(item.get("ext") or ""), nm_key)
        stem_key = Path(nm_key).stem.lower()
        # Deduplicate exact SHA/size, identical basenames across sibling output dirs, and dual-format
        # vector/raster figure pairs (e.g. `fig4_...pdf` + `fig4_...png` of the exact same figure!).
        is_fig_stem_pair = bool(
            not item.get("is_confirmed")
            and ext_item in (".pdf", ".svg", ".png", ".tif", ".tiff")
            and (stem_key.startswith("fig") or "_fig" in stem_key or "chart" in stem_key or "map" in stem_key)
        )
        if dk in seen_dedup or (nm_key and nm_key in seen_names):
            continue
        if is_fig_stem_pair and stem_key in seen_fig_stems:
            continue
        seen_dedup.add(dk)
        if nm_key:
            seen_names.add(nm_key)
        if is_fig_stem_pair:
            seen_fig_stems.add(stem_key)
        results_out.append(item)
        if len(results_out) >= max_results:
            break

    # Fallback: ONLY if zero standalone document/figure candidates exist, allow up to 3 REAL paired-plot suites
    # (NEVER unpaired CSV/JSON tables!)
    if not results_out and mode != "confirmed_only":
        for b in branches_out:
            bid = str(b["branch_id"])
            for st in b.get("data_suites") or []:
                if not st.get("has_paired_plot"):
                    continue
                pplots = st.get("paired_plot_files") or []
                if not pplots:
                    continue
                pp = pplots[0]
                pfid = str(pp.get("file_id") or "")
                pnm_l = str(pp.get("name") or "").strip().lower()
                if not pfid or pfid in seen_dedup or (pnm_l and pnm_l in seen_names):
                    continue
                seen_dedup.add(pfid)
                if pnm_l:
                    seen_names.add(pnm_l)
                pext = normalize_ext(str(pp.get("ext") or ""), str(pp.get("name") or ""))
                pthumb = make_file_thumb_url(pfid, pext, fallback_name=str(pp.get("name") or ""), width=960)
                if not pthumb:
                    continue
                results_out.append(
                    {
                        "result_id": f"kr-suite-{st.get('suite_id')}",
                        "file_id": pfid,
                        "media_id": media_id_by_fid.get(pfid),
                        "source_branch_id": bid,
                        "name": str(pp.get("name") or f"{st.get('specimen_label')} · 结果曲线"),
                        "rel_path": str(pp.get("rel_path") or st.get("folder_rel_path") or ""),
                        "abs_path": str(pp.get("abs_path") or st.get("primary_path") or ""),
                        "ext": pext or ".png",
                        "size_bytes": int(pp.get("size_bytes") or 0),
                        "mtime_iso": "",
                        "human_summary": str(st.get("params_label") or st.get("specimen_label") or ""),
                        "thumb_url": pthumb,
                        "preview_kind": infer_preview_kind(pext, str(pp.get("name") or "")),
                        "page_count": None,
                        "slide_count": None,
                        "deliverable_role": "curated_figure",
                        "role_badge": "配对出图·待确认",
                        "evidence_tier": "auto_candidate",
                        "evidence_badge": "配对出图·待确认",
                        "evidence_reason_zh": f"来自数据套装「{st.get('specimen_label') or ''}」的已配对出图",
                        "is_user_confirmed": False,
                        "is_confirmed": False,
                        "decision_note": None,
                    }
                )
                if len(results_out) >= 3:
                    break
            if len(results_out) >= 3:
                break

    # Backfill media_id and slide_count for any key result outside the left-side face_up_cards pool
    # so clicking a key result image or presentation ALWAYS opens Lightbox / SlideDeckModal accurately.
    missing_lookup_fids = [
        str(it["file_id"])
        for it in results_out
        if it.get("file_id")
        and (
            (not it.get("media_id") and str(it["file_id"]) not in media_id_by_fid)
            or (it.get("slide_count") is None and str(it.get("ext") or "").lower() in (".pptx", ".ppt"))
        )
    ]
    if missing_lookup_fids:
        ph_ml = ",".join("?" for _ in missing_lookup_fids)
        extra_media: dict[str, str] = {}
        extra_slides: dict[str, int] = {}
        try:
            for mr in conn.execute(
                f"SELECT id, file_id FROM media_assets WHERE file_id IN ({ph_ml});",
                missing_lookup_fids,
            ).fetchall():
                extra_media[str(mr["file_id"])] = str(mr["id"])
        except sqlite3.OperationalError:
            pass
        try:
            for sr in conn.execute(
                f"SELECT file_id, COUNT(*) AS c FROM ppt_slides WHERE file_id IN ({ph_ml}) GROUP BY file_id;",
                missing_lookup_fids,
            ).fetchall():
                extra_slides[str(sr["file_id"])] = int(sr["c"] or 0)
        except sqlite3.OperationalError:
            pass
        for it in results_out:
            fid_k = str(it.get("file_id") or "")
            if not it.get("media_id") and fid_k in extra_media:
                it["media_id"] = extra_media[fid_k]
            if it.get("slide_count") is None and fid_k in extra_slides and extra_slides[fid_k] > 0:
                it["slide_count"] = extra_slides[fid_k]
                if it.get("page_count") is None:
                    it["page_count"] = extra_slides[fid_k]

    return results_out, mode
