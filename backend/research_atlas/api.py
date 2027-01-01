"""FastAPI REST API server (all 24 endpoints matching ARCHITECTURE.md §5 & atlas.ts 1-to-1)."""

from __future__ import annotations

import importlib.util
import inspect
import io
import json
import math
import mimetypes
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote as _url_quote, unquote as _url_unquote

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .actions import (
    execute_open_action,
    execute_quote_to_agent,
    get_public_settings,
    resolve_latest_project_sessions,
    test_deepseek,
    test_siliconflow,
    update_settings,
)
from .paper_library import (
    get_paper_library_status,
    maintain_paper_library,
)
from .guides_store import (
    GUIDE_CATEGORY_LABELS,
    delete_archive_guide,
    list_archive_guides,
    scan_and_sync_guides,
    upsert_archive_guide,
)
from .apps_hub import (
    get_apps_hub_overview,
    get_compute_console_state,
    get_live_sessions_status,
    list_project_web_apps,
    patch_web_app,
    read_compute_doc_safe,
    repair_exchange_placeholder_titles,
    resolve_web_app_file,
    resolve_web_app_preview,
    sync_web_apps,
)
from .compute_broker import (
    claim_compute_job,
    recommend_compute_target,
    release_compute_job,
    update_compute_job,
)
from .webapp_previews import get_preview_worker
from .config import (
    CODEX_HOME,
    DEFAULT_CORPUS_WORKSPACE_ID,
    DEFAULT_DB_PATH,
    FRONTEND_DIST_DIR,
    TAXONOMY_PROFILE_PATH,
    detect_everything_available,
    detect_soffice_path,
    get_deepseek_api_key,
    get_default_corpus_workspace_id,
    get_optional_skills,
    get_workspace_groups,
    has_deepseek_api_key,
    is_optional_module_enabled,
    is_privacy_excluded,
    load_settings,
    normalize_optional_modules,
    normalize_optional_skills,
    normalize_workspace_groups,
    save_settings,
    strip_win_extended_prefix,
)
from .onboarding import (
    browse_local_folder_dialog,
    configure_onboarding,
    discover_local_project_dirs,
    generate_agent_init_prompt,
    get_onboarding_status,
)
from .extractors import (
    clean_anchor_text,
    clean_inline_text,
    clean_slide_caption,
    clean_text,
    clean_transcript_turn_text,
    extract_json_provenance,
    extract_pptx_slides,
    extract_python_io_provenance,
    is_bare_numeric_pptx_abstract,
    list_pptx_slide_image_entries,
)
from .media_indexer import (
    _infer_coordinate_space,
    _make_file_revision,
    build_embeddings,
    build_organic_media_view,
    clean_vendor_model,
    ensure_slide_embedded_image,
    ensure_slide_page_thumb,
    ensure_thumbnail,
    get_slide_preview_quality,
    index_media_for_workspace,
)
from .schema import (
    SCHEMA_VERSION,
    check_dual_fts_health,
    ensure_migrations,
    get_connection,
    init_db,
    make_stable_id,
    try_load_sqlite_vec,
    utc_now_iso,
)
from . import deliverable_evidence as _deliverable_evidence_mod
from .deliverable_evidence import (
    KEY_RESULT_VISUAL_EXTS,
    compute_authoritative_key_results,
)
from .project_entries import (
    _RAW_TRIPLET_EXTS,
    _make_fast_privacy_filter,
    _normalize_doc_pair_stem,
    generate_entries_agent_prompt,
    invalidate_entries_cache,
    is_variant_stem_collapse,
    merge_project_entries,
    patch_project_entry,
    query_project_entries,
    reset_project_entry,
    upsert_project_entry,
)
from .file_formats import resolve_file_format
from .search_engine import (
    LOCKED_DEEPSEEK_MODEL,
    _call_deepseek_completion,
    everything_bridge_status,
    extract_match_locations,
    extract_query_signals,
    get_vector_status,
    invalidate_search_accelerator,
    locate_sessions,
    preload_search_accelerator,
    unified_search,
)
from . import thumb_engine as _thumb_engine_mod
from .thumb_engine import (
    OFFICE_PAGED_DOC_EXTS,
    ROLE_BADGE_MAP,
    THUMB_CACHE_GEN,
    ensure_universal_file_thumb,
    extract_crystal_unit_cell,
    extract_ipynb_figures_and_outline,
    extract_mph_summary_and_image,
    extract_npy_npz_summary,
    extract_oipx_summary_and_image,
    extract_origin_previews_and_meta,
    extract_spreadsheet_sheets_preview,
    get_office_doc_page_count,
    get_pdf_page_count,
    infer_dataset_specimen_and_params,
    infer_file_role_and_summary,
    infer_preview_kind,
    is_thumbable_ext,
    is_thumbable_file,
    make_file_thumb_url,
    normalize_ext,
)


# ---------------------------------------------------------------------------
# Request Pydantic Models (exact match to frontend/src/types/atlas.ts)
# ---------------------------------------------------------------------------


class ProjectActionRequest(BaseModel):
    action: Literal["snooze", "resume", "shelve", "archive", "pin", "unpin", "set_deadline"]
    snooze_days: int | None = None
    deadline_at: str | None = None


class ProjectEntryUpsertRequest(BaseModel):
    entry_key: str | None = None
    title: str = Field(min_length=1, max_length=240)
    summary: str | None = None
    kind: Literal["workstream", "deliverable", "manual", "dataset", "session_group"] | None = None
    file_ids: list[str] | None = None
    session_ids: list[str] | None = None
    excluded_file_ids: list[str] | None = None
    human_note: str | None = None
    is_pinned: bool | None = None
    is_verified: bool | None = None
    is_archived: bool | None = None
    representative_file_id: str | None = None
    sort_order: int | None = None
    origin: Literal["auto", "agent", "human"] = "human"
    force: bool = False


class ProjectEntryPatchRequest(BaseModel):
    title: str | None = None
    summary: str | None = None
    human_note: str | None = None
    kind: Literal["workstream", "deliverable", "manual", "dataset", "session_group"] | None = None
    is_pinned: bool | None = None
    is_verified: bool | None = None
    is_archived: bool | None = None
    representative_file_id: str | None = None
    add_file_ids: list[str] | None = None
    remove_file_ids: list[str] | None = None
    add_session_ids: list[str] | None = None
    remove_session_ids: list[str] | None = None
    sort_order: int | None = None
    origin: Literal["auto", "agent", "human"] = "human"
    force: bool = False


class ProjectEntryMergeRequest(BaseModel):
    source_entry_ids: list[str] = Field(min_length=1)
    target_entry_id: str = Field(min_length=1)
    title: str | None = None
    summary: str | None = None
    origin: Literal["auto", "agent", "human"] = "human"


class WorkspaceCreateRequest(BaseModel):
    id: str | None = None
    label: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1, max_length=1000)
    kind: Literal[
        "corpus", "agent_antigravity", "agent_codex", "reference_zotero", "external_corpus"
    ] = "external_corpus"
    domain: Literal["general", "research", "infra", "coursework", "personal", "hobby"] = "general"
    group_id: str = ""
    enabled: bool = True


class SettingsUpdateRequest(BaseModel):
    deepseek_base_url: str | None = None
    deepseek_model: str | None = None
    deepseek_timeout_s: float | None = None
    deepseek_api_key: str | None = None
    clear_deepseek_key: bool | None = None
    offline_mode: bool | None = None
    enable_ocr: bool | None = None
    enable_embeddings: bool | None = None
    enable_everything_fallback: bool | None = None
    theme: Literal["light", "dark"] | None = None
    # Onboarding, workspace groups, optional modules & companion skills
    onboarding_completed: bool | None = None
    optional_modules: dict[str, bool] | None = None
    optional_skills: dict[str, bool] | None = None
    workspace_groups: dict[str, Any] | None = None
    privacy_exclude_patterns: list[str] | None = None
    default_corpus_root: str | None = None
    default_corpus_workspace_id: str | None = None
    # Paper Library settings
    paper_zotero_home: str | None = None
    paper_parser: Literal["auto", "pymupdf", "mineru"] | None = None
    paper_mineru_tier: Literal["basic", "standard", "advanced"] | None = None
    siliconflow_base_url: str | None = None
    siliconflow_api_key: str | None = None
    clear_siliconflow_key: bool | None = None
    paper_embedding_model: str | None = None
    paper_rerank_model: str | None = None
    paper_enable_rerank: bool | None = None
    paper_vsearch_max_per_paper: int | None = None
    paper_vsearch_include_refs: bool | None = None
    paper_figures_include_mineru_parse: bool | None = None


class OnboardingBrowseFolderRequest(BaseModel):
    initial_dir: str | None = None


class OnboardingDirItem(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    name: str | None = None
    source: str = "custom"
    group_id: str | None = None
    domain: str | None = None
    workspace_id: str | None = None


class OnboardingGroupItem(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    color: str | None = None
    domain: str | None = None
    paths: list[str] = Field(default_factory=list)


class OnboardingConfigureRequest(BaseModel):
    selected_dirs: list[OnboardingDirItem] = Field(default_factory=list)
    mode: Literal["unified", "grouped"] = "unified"
    groups: list[OnboardingGroupItem] = Field(default_factory=list)
    active_group_id: str | None = None
    replace_groups: bool = False
    optional_modules: dict[str, bool] = Field(default_factory=dict)
    optional_skills: dict[str, bool] = Field(default_factory=dict)
    language: Literal["zh", "en"] | None = None


class DeepSeekTestRequest(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None


class SiliconFlowTestRequest(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    embedding_model: str | None = None


class PaperMaintainRequest(BaseModel):
    action: Literal["sync", "refresh", "bootstrap_dsh"] = "sync"
    parser: Literal["auto", "pymupdf", "mineru"] = "auto"
    embed: bool = True
    limit: int | None = None


class GuideSaveRequest(BaseModel):
    title: str | None = None
    summary: str | None = None
    category: str | None = None
    triggers: list[str] | str | None = None
    file_path: str | None = None
    content_md: str | None = None
    content: str | None = None
    source_session: str | None = None
    source_step: int | None = None
    project_id: str | None = None
    pinned: bool = False


class WebAppSyncRequest(BaseModel):
    force_previews: bool = False


class WebAppPatchRequest(BaseModel):
    custom_title: str | None = None
    custom_project_id: str | None = None
    custom_stack_key: str | None = None
    user_tags: list[str] | None = None
    user_note: str | None = None
    is_pinned: bool | None = None
    is_canonical: bool | None = None
    is_hidden: bool | None = None
    origin: Literal["human", "agent", "auto"] = "human"


class ComputeRecommendRequest(BaseModel):
    workload_type: Literal[
        "batch_short_sweep",
        "multithreaded_short",
        "medium_1_3h",
        "medium_3_6h",
        "long_single_thread",
        "gpu_mlip",
    ] = "long_single_thread"
    estimated_hours: float | None = None
    parallel_tasks: int | None = None
    needs_gpu: bool = False


class ComputeJobClaimRequest(BaseModel):
    job_id: str | None = None
    title: str = Field(min_length=1, max_length=240)
    project_id: str | None = None
    session_id: str | None = None
    subagent_id: str | None = None
    target: Literal["desktop_cpu", "desktop_gpu", "remote_cpu", "hpc_cluster"]
    cores: int | None = None
    p_cores: list[str] | str | None = None
    hpc_partition: str | None = None
    hpc_quota_mb: int | None = None
    budget_hours: float | None = None
    max_eta_multiplier: float = 2.0
    progress_file: str = ""
    workdir: str = ""
    pid: int | None = None
    ttl_hours: float = 12.0
    note: str = ""


class ComputeJobUpdateRequest(BaseModel):
    status: Literal["running", "completed", "failed", "cancelled"] | None = None
    pct: float | None = None
    eta_hours: float | None = None
    message: str | None = None
    progress_file: str | None = None
    pid: int | None = None
    heartbeat: bool = False
    ttl_hours: float | None = None
    note: str | None = None


class ComputeJobReleaseRequest(BaseModel):
    status: Literal["completed", "cancelled", "failed"] = "completed"
    message: str | None = None


class IndexTriggerRequest(BaseModel):
    scope: Literal["all", "fs", "agents", "media", "embeddings", "ranking"] = "all"
    workspace_id: str | None = None
    run_ocr: bool = False
    async_run: bool = False


class OpenActionRequest(BaseModel):
    target_kind: Literal[
        "explorer_select",
        "explorer_dir",
        "default_app",
        "open_at_page",
        "vscode",
        "codex_thread",
        "codex_new",
        "antigravity_cli",
        "antigravity_prompt",
        "zotero_item",
    ]
    path: str | None = None
    page: int | None = None
    line: int | None = None
    sheet: str | None = None
    session_id: str | None = None
    prompt: str | None = None
    item_key: str | None = None
    dry_run: bool = False


class QuoteToAgentRequest(BaseModel):
    target_agent: Literal[
        "antigravity_new",
        "antigravity_session",
        "codex_new",
        "codex_session",
        "copy_only",
    ] = "copy_only"
    session_id: str | None = None
    intent_mode: Literal["ask", "modify_ui_or_data", "explain_sketch"] = "ask"
    user_instruction: str | None = None
    image_data_url: str | None = None
    annotation_items: list[dict[str, Any]] = Field(default_factory=list)
    page_context: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False


class FileDecisionRequest(BaseModel):
    review_state: Literal[
        "verified", "approved", "unreviewed", "rejected", "hidden_from_kr", "rejected_noise", "unknown", "reset"
    ] | None = None
    adoption_state: Literal[
        "adopted", "submitted", "published", "proposed", "candidate", "withdrawn", "hidden_from_kr", "rejected_noise", "rejected", "reset"
    ] | None = None
    decision_scope: Literal["global", "key_results"] | None = None
    note: str | None = None
    reset: bool = False


class AttentionEventRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=120)
    event_type: Literal[
        "impression", "open", "resume", "snooze", "dismiss", "blocked", "progress", "completed"
    ]
    recommendation_id: str | None = None
    source: str = "ui"
    outcome: str | None = None
    detail: str | None = None
    snooze_days: int | None = None


# ---------------------------------------------------------------------------
# Row serializers & domain query helpers (reused by both api.py and cli.py)
# ---------------------------------------------------------------------------


def _jloads(val: Any, default: Any) -> Any:
    if not val:
        return default
    try:
        return json.loads(val)
    except Exception:
        return default


def _rget(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        return row[key] if key in row.keys() else default
    except Exception:
        return default


def serialize_workspace(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "label": str(row["label"]),
        "root_path": str(row["root_path"]),
        "kind": str(row["kind"]),
        "domain": str(row["domain"]),
        "group_id": str(_rget(row, "group_id") or ""),
        "read_only": bool(int(row["read_only"] or 0)),
        "enabled": bool(int(row["enabled"] or 0)),
        "syncthing_detected": bool(int(row["syncthing_detected"] or 0)),
        "last_indexed_at": str(row["last_indexed_at"]) if row["last_indexed_at"] else None,
        "file_count": int(row["file_count"] or 0),
        "total_bytes": int(row["total_bytes"] or 0),
        "created_at": str(row["created_at"]),
    }


def serialize_ranking(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None or row["r_project_id"] is None:
        return None
    return {
        "project_id": str(row["r_project_id"]),
        "s_main": round(float(row["s_main"] or 0.0), 4),
        "s_resurf": round(float(row["s_resurf"] or 0.0), 4),
        "activity_score": round(float(row["activity_score"] or 0.0), 6),
        "importance_prior": round(float(row["importance_prior"] or 0.5), 6),
        "urgency_factor": round(float(row["urgency_factor"] or 1.0), 6),
        "bridge_factor": round(float(row["bridge_factor"] or 1.0), 6),
        "cross_link_degree": int(row["cross_link_degree"] or 0),
        "age_days": round(float(row["age_days"] or 0.0), 3),
        "memory_stability_days": round(float(row["memory_stability_days"] or 14.0), 3),
        "retrievability": round(float(row["retrievability"] or 1.0), 6),
        "forgetting_deficit": round(float(row["forgetting_deficit"] or 0.0), 6),
        "context_similarity": round(float(row["context_similarity"] or 0.0), 6),
        "ucb_bonus": round(float(row["ucb_bonus"] or 0.0), 6),
        "resurf_impressions": int(row["resurf_impressions"] or 0),
        "snooze_count": int(row["snooze_count"] or 0),
        "snoozed_until": str(row["snoozed_until"]) if row["snoozed_until"] else None,
        "is_archived": bool(int(row["r_is_archived"] or 0)),
        "is_pinned": bool(int(row["r_is_pinned"] or 0)),
        "explanation": _jloads(row["explanation_json"], {}),
        "computed_at": str(row["computed_at"] or ""),
        "last_research_event_at": str(_rget(row, "last_research_event_at")) if _rget(row, "last_research_event_at") else None,
        "last_viewed_at": str(_rget(row, "last_viewed_at")) if _rget(row, "last_viewed_at") else None,
        "last_recommended_at": str(_rget(row, "last_recommended_at")) if _rget(row, "last_recommended_at") else None,
        "last_progress_at": str(_rget(row, "last_progress_at")) if _rget(row, "last_progress_at") else None,
        "resurf_reason_detail": str(_rget(row, "resurf_reason_detail")) if _rget(row, "resurf_reason_detail") else None,
    }


_PROJECT_SELECT_SQL = """
    SELECT p.*,
           r.project_id AS r_project_id,
           r.s_main, r.s_resurf, r.activity_score, r.importance_prior,
           r.urgency_factor, r.bridge_factor, r.cross_link_degree,
           r.age_days, r.memory_stability_days, r.retrievability,
           r.forgetting_deficit, r.context_similarity, r.ucb_bonus,
           r.resurf_impressions, r.snooze_count, r.snoozed_until,
           r.is_archived AS r_is_archived, r.is_pinned AS r_is_pinned,
           r.explanation_json, r.computed_at,
           r.last_research_event_at, r.last_viewed_at, r.last_recommended_at,
           r.last_progress_at, r.resurf_reason_detail
    FROM projects p
    LEFT JOIN ranking_state r ON r.project_id = p.id
"""


_PROFILE_SUMMARY_CACHE: tuple[float, dict[str, str]] = (-1.0, {})


def _load_profile_summary_overrides() -> dict[str, str]:
    """Load optional localized project summary overrides from local taxonomy_profile.json."""
    global _PROFILE_SUMMARY_CACHE
    try:
        mtime = TAXONOMY_PROFILE_PATH.stat().st_mtime if TAXONOMY_PROFILE_PATH.exists() else -1.0
    except OSError:
        mtime = -1.0
    if _PROFILE_SUMMARY_CACHE[0] == mtime:
        return _PROFILE_SUMMARY_CACHE[1]
    overrides: dict[str, str] = {}
    if mtime >= 0:
        try:
            data = json.loads(TAXONOMY_PROFILE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_map = data.get("summary_overrides")
                if isinstance(raw_map, dict):
                    for k, v in raw_map.items():
                        if k and v:
                            overrides[str(k)] = str(v)
                for p in data.get("projects") or []:
                    if isinstance(p, dict) and p.get("id") and p.get("summary_zh"):
                        overrides[str(p["id"])] = str(p["summary_zh"])
        except Exception:
            pass
    _PROFILE_SUMMARY_CACHE = (mtime, overrides)
    return overrides


def serialize_project(row: sqlite3.Row) -> dict[str, Any]:
    pid = str(row["id"])
    raw_sum = str(row["summary"] or "").strip()
    summary_text = _load_profile_summary_overrides().get(pid) or raw_sum
    return {
        "id": pid,
        "workspace_id": str(row["workspace_id"]),
        "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
        "name": str(row["name"]),
        "short_label": str(row["short_label"]),
        "summary": summary_text,
        "ownership": str(row["ownership"] or "own_primary"),
        "status": str(row["status"] or "active"),
        "domain": str(row["domain"] or "research"),
        "group_id": str(_rget(row, "group_id") or ""),
        "verify_tier": round(float(row["verify_tier"] or 0.7), 3),
        "is_pinned": bool(int(row["is_pinned"] or 0)),
        "deadline_at": str(row["deadline_at"]) if row["deadline_at"] else None,
        "open_loop_score": round(float(row["open_loop_score"] or 0.6), 3),
        "open_loops": _jloads(row["open_loops_json"], []),
        "tags": _jloads(row["tags_json"], []),
        "canonical_file_ids": _jloads(row["canonical_file_ids_json"], []),
        "file_count": int(row["file_count"] or 0),
        "active_size_bytes": int(row["active_size_bytes"] or 0),
        "doc_count": int(row["doc_count"] or 0),
        "media_count": int(row["media_count"] or 0),
        "slide_count": int(row["slide_count"] or 0),
        "session_count": int(row["session_count"] or 0),
        "velocity_7d": int(row["velocity_7d"] or 0),
        "velocity_30d": int(row["velocity_30d"] or 0),
        "velocity_90d": int(row["velocity_90d"] or 0),
        "sparkline_30d": _jloads(row["sparkline_30d_json"], []),
        "last_activity_at": str(row["last_activity_at"]) if row["last_activity_at"] else None,
        "ranking": serialize_ranking(row),
    }


_SERIALIZED_FILE_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def serialize_file(row: sqlite3.Row, *, decision_note: str | None = None) -> dict[str, Any]:
    fid = str(row["id"])
    srev = str(_rget(row, "source_revision") or row["mtime_iso"] or "")
    ck_sf = (fid, srev)
    if decision_note is None:
        cached_sf = _SERIALIZED_FILE_CACHE.get(ck_sf)
        if cached_sf is not None:
            return dict(cached_sf)

    is_excl = bool(int(row["is_excluded"] or 0))
    name = str(row["name"])
    ext_s = str(row["ext"] or "")
    if is_excl:
        deliv_role, role_badge, human_sum, thumb_u = "excluded", "隐私隔离", "", None
    else:
        deliv_role, role_badge, human_sum = infer_file_role_and_summary(row)
        thumb_u = make_file_thumb_url(fid, ext_s, fallback_name=name, width=360, is_excluded=False)
    raw_ola = "" if is_excl else str(row["one_line_abstract"] or "")
    clean_ola = "" if is_excl else (human_sum if (not raw_ola or "(已索引" in raw_ola or raw_ola.lower() == name.lower()) else raw_ola)
    res_sf = {
        "id": fid,
        "workspace_id": str(row["workspace_id"]),
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "rel_path": str(row["rel_path"]),
        "abs_path": str(row["abs_path"]),
        "parent_dir": str(row["parent_dir"] or ""),
        "name": name,
        "ext": ext_s,
        "size_bytes": int(row["size_bytes"] or 0),
        "mtime_iso": str(row["mtime_iso"] or ""),
        "content_hash": str(row["content_hash"]) if row["content_hash"] else None,
        "archetype": str(row["archetype"] or "other"),
        "modality": str(row["modality"] or "doc"),
        "verification_tier": str(row["verification_tier"] or "unreviewed"),
        "verify_weight": round(float(row["verify_weight"] or 0.5), 3),
        "is_canonical": bool(int(row["is_canonical"] or 0)),
        "is_regenerable": bool(int(row["is_regenerable"] or 0)),
        "is_excluded": is_excl,
        "exclude_reason": str(row["exclude_reason"]) if row["exclude_reason"] else None,
        # Strictly strip abstract/preview if privacy-excluded
        "one_line_abstract": clean_ola,
        "human_summary": human_sum,
        "deliverable_role": deliv_role,
        "role_badge": role_badge,
        "thumb_url": thumb_u,
        "preview_kind": "binary" if is_excl else infer_preview_kind(ext_s, name),
        "extracted_text_preview": "" if is_excl else str(row["extracted_text_preview"] or ""),
        "page_count": int(row["page_count"]) if row["page_count"] is not None else None,
        "metadata": {} if is_excl else _jloads(row["metadata_json"], {}),
        "source_revision": str(_rget(row, "source_revision")) if _rget(row, "source_revision") else None,
        "fast_fingerprint": str(_rget(row, "fast_fingerprint")) if _rget(row, "fast_fingerprint") else None,
        "fingerprint_algorithm": str(_rget(row, "fingerprint_algorithm")) if _rget(row, "fingerprint_algorithm") else None,
        "full_sha256": str(_rget(row, "full_sha256")) if _rget(row, "full_sha256") else None,
        "origin": str(_rget(row, "origin")) if _rget(row, "origin") else None,
        "review_state": str(_rget(row, "review_state")) if _rget(row, "review_state") else None,
        "version_state": str(_rget(row, "version_state")) if _rget(row, "version_state") else None,
        "adoption_state": str(_rget(row, "adoption_state")) if _rget(row, "adoption_state") else None,
        "decision_note": decision_note,
    }
    if decision_note is None:
        if len(_SERIALIZED_FILE_CACHE) > 8192:
            _SERIALIZED_FILE_CACHE.clear()
        _SERIALIZED_FILE_CACHE[ck_sf] = res_sf
    return dict(res_sf)


def serialize_media(
    row: sqlite3.Row,
    *,
    occurrences: list[dict[str, Any]] | None = None,
    registration_state: str | None = None,
    registration_reason: str | None = None,
) -> dict[str, Any]:
    mid = str(row["id"])
    inst_vendor, inst_model = clean_vendor_model(
        str(row["instrument_vendor"]) if row["instrument_vendor"] else None,
        str(row["instrument_model"]) if row["instrument_model"] else None,
    )
    inst_meta = _jloads(row["instrument_meta_json"], {})
    px_val = float(row["pixel_size_nm"]) if row["pixel_size_nm"] is not None else None
    is_diff = bool(isinstance(inst_meta, dict) and inst_meta.get("is_diffraction"))
    if px_val is not None and (px_val < 0.001 or px_val > 5_000_000.0):
        px_val = None
        is_diff = True
        if isinstance(inst_meta, dict):
            inst_meta["is_diffraction"] = True
    raw_cap = str(row["inherited_caption"] or "")
    clean_cap = clean_slide_caption(raw_cap, "", max_len=400) if raw_cap else ""
    raw_vcap = str(_rget(row, "verified_caption") or "")
    clean_vcap = clean_slide_caption(raw_vcap, "", max_len=400) if raw_vcap else ""
    ctx_hint = str(_rget(row, "context_hint") or "").strip()
    ptier = str(_rget(row, "provenance_tier") or "").strip() or None
    coord_space = str(_rget(row, "coordinate_space") or "").strip() or _infer_coordinate_space(
        str(row["modality"] or "plot"),
        str(row["name"] or ""),
        str(row["rel_path"] or ""),
        is_diffraction=is_diff,
    )
    out: dict[str, Any] = {
        "id": mid,
        "file_id": str(row["file_id"]),
        "workspace_id": str(row["workspace_id"]),
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "rel_path": str(row["rel_path"] or ""),
        "abs_path": str(row["abs_path"] or ""),
        "name": str(row["name"] or ""),
        "modality": str(row["modality"] or "plot"),
        "format": str(row["format"] or ""),
        "width_px": int(row["width_px"]) if row["width_px"] is not None else None,
        "height_px": int(row["height_px"]) if row["height_px"] is not None else None,
        "size_bytes": int(row["size_bytes"] or 0),
        "content_hash": str(row["content_hash"]) if row["content_hash"] else None,
        "full_sha256": str(_rget(row, "full_sha256")) if _rget(row, "full_sha256") else None,
        "selected_stream_path": str(_rget(row, "selected_stream_path")) if _rget(row, "selected_stream_path") else None,
        "coordinate_space": coord_space,
        "provenance_tier": ptier,
        "verified_caption": clean_vcap,
        "context_hint": ctx_hint,
        "dhash": str(row["dhash"]) if row["dhash"] else None,
        "instrument_vendor": inst_vendor,
        "instrument_model": inst_model,
        "pixel_size_nm": px_val,
        "magnification": str(row["magnification"]) if row["magnification"] else None,
        "accelerating_kv": float(row["accelerating_kv"]) if row["accelerating_kv"] is not None else None,
        "working_distance_mm": float(row["working_distance_mm"]) if row["working_distance_mm"] is not None else None,
        "detector": str(row["detector"]) if row["detector"] else None,
        "acquisition_time": str(row["acquisition_time"]) if row["acquisition_time"] else None,
        "instrument_meta": inst_meta,
        "ocr_text": clean_text(str(row["ocr_text"] or ""), 2000),
        "inherited_caption": clean_cap,
        "inherited_from": _jloads(row["inherited_from_json"], []),
        "vlm_caption": str(row["vlm_caption"] or ""),
        "thumb_url": f"/api/media/{mid}/thumb",
        "indexed_at": str(row["indexed_at"] or ""),
    }
    if occurrences is not None:
        out["occurrences"] = occurrences
    if registration_state is not None:
        out["registration_state"] = registration_state
    if registration_reason is not None:
        out["registration_reason"] = registration_reason
    return out


def serialize_conversation(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "native_id": str(row["native_id"]),
        "agent": str(row["agent"]),
        "workspace_id": str(row["workspace_id"]) if row["workspace_id"] else None,
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "project_name": str(row["project_name"]) if "project_name" in row.keys() and row["project_name"] else None,
        "domain": str(row["domain"] or "research"),
        "title": clean_anchor_text(str(row["title"] or ""), 220),
        "preview": clean_anchor_text(str(row["preview"] or ""), 360),
        "cwd": str(row["cwd"] or ""),
        "source_path": str(row["source_path"] or ""),
        "parent_conversation_id": str(row["parent_conversation_id"]) if row["parent_conversation_id"] else None,
        "fork_of_id": str(row["fork_of_id"]) if row["fork_of_id"] else None,
        "start_step_index": int(row["start_step_index"] or 0),
        "step_count": int(row["step_count"] or 0),
        "tokens_used": int(row["tokens_used"] or 0),
        "model": str(row["model"] or ""),
        "is_archived": bool(int(row["is_archived"] or 0)),
        "is_pinned": bool(int(row["is_pinned"] or 0)),
        "artifacts": _jloads(row["artifacts_json"], []),
        "deep_link_uri": str(row["deep_link_uri"] or ""),
        "anchor_count": int(row["anchor_count"] or 0) if "anchor_count" in row.keys() else 0,
        "created_at": str(row["created_at"]) if row["created_at"] else None,
        "last_modified_at": str(row["last_modified_at"] or ""),
    }


def serialize_anchor(row: sqlite3.Row) -> dict[str, Any]:
    s_idx = int(row["step_index"]) if row["step_index"] is not None else None
    l_num = int(row["line_number"]) if row["line_number"] is not None else None
    r_ord = int(row["rollout_ordinal"]) if row["rollout_ordinal"] is not None else None
    coord_kind = str(_rget(row, "source_coord_kind") or "") or (
        "step_index" if s_idx is not None else (
            "rollout_ordinal" if r_ord is not None else ("jsonl_line" if l_num is not None else None)
        )
    )
    disp_i = _rget(row, "display_index")
    return {
        "id": str(row["id"]),
        "conversation_id": str(row["conversation_id"]),
        "native_conversation_id": str(row["native_conversation_id"] or ""),
        "conversation_title": clean_anchor_text(str(row["conversation_title"] or ""), 200),
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "project_name": str(row["project_name"]) if row["project_name"] else None,
        "agent": str(row["agent"]),
        "domain": str(row["domain"] or "research"),
        "anchor_kind": str(row["anchor_kind"] or "conclusion"),
        "step_index": s_idx,
        "line_number": l_num,
        "turn_id": str(row["turn_id"]) if row["turn_id"] else None,
        "rollout_ordinal": r_ord,
        "source_coord_kind": coord_kind,
        "display_index": int(disp_i) if disp_i is not None else None,
        "is_user_correction": bool(int(_rget(row, "is_user_correction") or 0)),
        "role": str(row["role"] or "assistant"),
        "title": clean_anchor_text(str(row["title"] or ""), 220),
        "summary": clean_anchor_text(str(row["summary"] or ""), 380),
        "excerpt": clean_anchor_text(str(row["excerpt"] or ""), 1200, preserve_newlines=True),
        "topic_tags": _jloads(row["topic_tags_json"], []),
        "linked_paths": _jloads(row["linked_paths_json"], []),
        "hydrated_from_full": bool(int(row["hydrated_from_full"] or 0)),
        "signal_score": round(float(row["signal_score"] or 0.5), 3),
        "deep_link_uri": str(row["deep_link_uri"] or ""),
        "created_at": str(row["created_at"] or ""),
    }


def serialize_hygiene(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "workspace_id": str(row["workspace_id"]),
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "finding_type": str(row["finding_type"]),
        "severity": str(row["severity"] or "info"),
        "title": str(row["title"] or ""),
        "detail": str(row["detail"] or ""),
        "wasted_bytes": int(row["wasted_bytes"] or 0),
        "item_count": int(row["item_count"] or 1),
        "sample_paths": _jloads(row["sample_paths_json"], []),
        "recommendation": str(row["recommendation"] or ""),
        "is_dismissed": bool(int(row["is_dismissed"] or 0)),
        "detected_at": str(row["detected_at"] or ""),
    }


def serialize_edge(row: sqlite3.Row, *, evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    origin = str(_rget(row, "origin") or "seed")
    ev_cnt = int(_rget(row, "evidence_count") or 0)
    ev_list = evidence if evidence is not None else []
    if ev_list:
        ev_cnt = max(ev_cnt, len(ev_list))
    if any(str(x.get("evidence_tier") or "") == "direct_evidence" for x in ev_list):
        ev_tier = "direct_evidence"
    elif origin == "inferred_evidence" or any(str(x.get("evidence_tier") or "") == "inferred_evidence" for x in ev_list):
        ev_tier = "inferred_evidence"
    else:
        ev_tier = "seed_prior"
    return {
        "id": int(row["id"]),
        "source_kind": str(row["source_kind"]),
        "source_id": str(row["source_id"]),
        "target_kind": str(row["target_kind"]),
        "target_id": str(row["target_id"]),
        "edge_type": str(row["edge_type"]),
        "label": str(row["label"] or ""),
        "weight": round(float(row["weight"] or 1.0), 3),
        "evidence_anchor": str(row["evidence_anchor"] or ""),
        "valid_at": str(row["valid_at"]) if row["valid_at"] else None,
        "invalid_at": str(row["invalid_at"]) if row["invalid_at"] else None,
        "origin": origin,
        "evidence_count": ev_cnt,
        "evidence_tier": ev_tier,
        "evidence": ev_list,
    }


# ---------------------------------------------------------------------------
# Query builders shared between API and CLI
# ---------------------------------------------------------------------------


def _resolve_group_scope(
    conn: sqlite3.Connection,
    group_id: str | None,
) -> tuple[set[str], set[str]] | None:
    """Resolve optional `group_id` into matching (workspace_ids, project_ids)."""
    gid = str(group_id or "").strip()
    if not gid or gid.lower() == "all":
        return None
    ws_ids: set[str] = set()
    proj_ids: set[str] = set()
    try:
        ws_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(workspaces);").fetchall()}
        if "group_id" in ws_cols:
            for r in conn.execute("SELECT id FROM workspaces WHERE group_id = ?;", (gid,)).fetchall():
                ws_ids.add(str(r[0]))
    except Exception:
        pass
    try:
        p_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects);").fetchall()}
        if "group_id" in p_cols:
            for r in conn.execute("SELECT id FROM projects WHERE group_id = ?;", (gid,)).fetchall():
                proj_ids.add(str(r[0]))
    except Exception:
        pass

    wgroups = get_workspace_groups()
    target_group = next((g for g in wgroups.get("groups", []) if str(g.get("id")) == gid), None)
    if target_group and target_group.get("paths"):
        g_paths = [
            str(Path(strip_win_extended_prefix(str(p))).resolve(strict=False)).replace("\\", "/").rstrip("/").lower()
            for p in target_group["paths"]
            if str(p or "").strip()
        ]
        if g_paths:
            for wr in conn.execute("SELECT id, root_path FROM workspaces;").fetchall():
                wroot = (
                    str(Path(strip_win_extended_prefix(str(wr["root_path"] or ""))).resolve(strict=False))
                    .replace("\\", "/")
                    .rstrip("/")
                    .lower()
                )
                if any(wroot == gp or wroot.startswith(gp + "/") or gp.startswith(wroot + "/") for gp in g_paths):
                    ws_ids.add(str(wr["id"]))
    if ws_ids:
        ph = ",".join("?" for _ in ws_ids)
        for pr in conn.execute(f"SELECT id FROM projects WHERE workspace_id IN ({ph});", list(ws_ids)).fetchall():
            proj_ids.add(str(pr[0]))
    return ws_ids, proj_ids


def _resolve_group_domain(
    conn: sqlite3.Connection,
    group_id: str | None,
    ws_ids: set[str],
) -> str:
    """Resolve the configured primary domain (`research` | `general` | ...) of a workspace group."""
    gid = str(group_id or "").strip()
    if gid:
        wgroups = get_workspace_groups()
        target_group = next((g for g in wgroups.get("groups", []) if str(g.get("id")) == gid), None)
        if target_group and str(target_group.get("domain") or "").strip():
            return str(target_group["domain"]).strip().lower()
    if ws_ids:
        ph = ",".join("?" for _ in ws_ids)
        doms = {
            str(r[0] or "general").strip().lower()
            for r in conn.execute(f"SELECT domain FROM workspaces WHERE id IN ({ph});", sorted(ws_ids)).fetchall()
        }
        if "research" in doms and len(doms) == 1:
            return "research"
        if doms:
            return next(iter(sorted(doms)))
    return "general"


def _resolve_effective_domain(
    conn: sqlite3.Connection,
    requested_domain: str | None,
    group_id: str | None,
    group_scope: tuple[set[str], set[str]] | None,
    *,
    default_domain: str = "research",
) -> str:
    """Honor explicit `domain="research"` inside a research group while avoiding empty views on general groups.

    Contract:
    - No `group_id`: honor `requested_domain` directly (falling back to `default_domain`).
    - `group_id` targets a `research` group: omitted -> `default_domain`; `"research"` -> `"research"` (exact research nodes);
      `"all"` -> `"all"` (all projects in that group, including coursework/personal).
    - `group_id` targets a non-research (`general`/etc.) group: omitted, `"all"`, or stale default `"research"` -> `"all"`
      so the group's independent projects render immediately with zero cross-group leakage.
    """
    def_dom = (default_domain or "research").strip().lower() or "research"
    if group_scope is None:
        return (requested_domain or def_dom).strip().lower() or def_dom
    gdom = _resolve_group_domain(conn, group_id, group_scope[0])
    if requested_domain is None or not str(requested_domain).strip():
        if def_dom == "all":
            return "all"
        return "research" if gdom == "research" else "all"
    req_l = str(requested_domain).strip().lower()
    if req_l == "all":
        return "all"
    if req_l == "research" and gdom != "research":
        return "all"
    return req_l


def _resolve_active_corpus_workspace_id(conn: sqlite3.Connection, requested: str | None) -> str:
    req = str(requested or "").strip()
    if req:
        return req
    pref = get_default_corpus_workspace_id()
    if conn.execute("SELECT 1 FROM workspaces WHERE id = ?;", (pref,)).fetchone() is not None:
        return pref
    row = conn.execute(
        "SELECT id FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus') ORDER BY file_count DESC, created_at ASC LIMIT 1;"
    ).fetchone()
    if row is not None:
        return str(row["id"])
    return pref


def query_projects(
    conn: sqlite3.Connection,
    *,
    workspace_id: str | None = None,
    status: str | None = None,
    domain: str | None = "research",
    group_id: str | None = None,
    parent_id: str | None = None,
    sort: str = "s_main",
) -> dict[str, Any]:
    where: list[str] = ["1=1"]
    params: list[Any] = []
    if workspace_id:
        where.append("p.workspace_id = ?")
        params.append(workspace_id)
    if status:
        where.append("p.status = ?")
        params.append(status)

    group_scope = _resolve_group_scope(conn, group_id)
    eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope)
    if eff_domain != "all":
        where.append("p.domain = ?")
        params.append(eff_domain)
    if group_scope is not None:
        ws_ids, proj_ids = group_scope
        if not ws_ids and not proj_ids:
            return {"total": 0, "items": []}
        clauses: list[str] = []
        if proj_ids:
            ph_p = ",".join("?" for _ in proj_ids)
            clauses.append(f"p.id IN ({ph_p})")
            params.extend(sorted(proj_ids))
        if ws_ids:
            ph_w = ",".join("?" for _ in ws_ids)
            clauses.append(f"p.workspace_id IN ({ph_w})")
            params.extend(sorted(ws_ids))
        where.append(f"({' OR '.join(clauses)})")

    if parent_id is not None:
        if parent_id in ("", "root", "null"):
            where.append("p.parent_id IS NULL")
        else:
            where.append("p.parent_id = ?")
            params.append(parent_id)

    order_map = {
        "s_main": "COALESCE(r.s_main, 0.0) DESC, p.is_pinned DESC, p.last_activity_at DESC",
        "s_resurf": "COALESCE(r.s_resurf, 0.0) DESC, p.open_loop_score DESC",
        "last_activity": "COALESCE(p.last_activity_at, '') DESC, COALESCE(r.s_main, 0.0) DESC",
        "size": "p.active_size_bytes DESC, p.file_count DESC",
    }
    order_sql = order_map.get(sort, order_map["s_main"])
    rows = conn.execute(
        f"{_PROJECT_SELECT_SQL} WHERE {' AND '.join(where)} ORDER BY {order_sql};",
        params,
    ).fetchall()
    items = [serialize_project(r) for r in rows]
    return {"total": len(items), "items": items}


_SCRATCH_PPTX_RE = re.compile(
    r"^(?:candidate|log_only|round_only|smoke)\.pptx$|smoke\.pptx$", re.IGNORECASE
)
_COPY_DECK_NAME_RE = re.compile(
    r"(?:sync-conflict|-\s*copy(?:\.pptx)?$|_slides(?:\s*v\d+)?\.pptx$|副本\.pptx$|backup\.pptx$)",
    re.IGNORECASE,
)
_NON_FINAL_DECK_RE = re.compile(
    r"(?:sync-conflict|-\s*copy(?:\b|_|\s|\.pptx$)|_slides(?:\s*v\d+)?\.pptx$|副本\.pptx$|backup\.pptx$|\bmarked\.pptx$|^Montage_|样品\s*v\d+\.pptx$|\bdraft\b|\btemp\b)",
    re.IGNORECASE,
)
_DECK_STEM_STRIP_RE = re.compile(
    r"[\s_-]*(?:-\s*)?(?:copy|副本|backup|old|draft|final|marked|slides?(?:\s*v\d+)?|v\d+(?:\.\d+)*|\(\d+\)|20\d{6}(?:_\d{6})?|论文符号修订.*|原生公式版|公式调整)[\s_-]*$",
    re.IGNORECASE,
)


def _is_scratch_pptx(name: str, rel_path: str, slide_count: int) -> bool:
    if _SCRATCH_PPTX_RE.search(name or ""):
        return True
    norm = "/" + (rel_path or "").replace("\\", "/").lower() + "/"
    if slide_count == 0 and any(
        m in norm for m in ("/.codex-build/", "/.chart-data-", "/tmp/", "/exports/", "/figures/v2/", "_smoke", "/smoke")
    ):
        return True
    return False


def _is_copy_deck_name(name: str) -> bool:
    return bool(_COPY_DECK_NAME_RE.search(name or ""))


def _is_non_final_deck_name(name: str) -> bool:
    return bool(_NON_FINAL_DECK_RE.search(name or ""))


_DOC_REVISION_EXTS: frozenset[str] = frozenset(
    {".docx", ".doc", ".rtf", ".odt", ".pptx", ".ppt", ".pdf", ".xlsx", ".xls", ".ods", ".xlsm", ".md", ".tex"}
)
_RE_AUTHOR_YEAR_PAPER = re.compile(
    r"(?:^[a-z\u4e00-\u9fff][a-z\u4e00-\u9fff\s,.'&]{1,36}\s*[-–—(]\s*(?:19|20)\d{2}\b(?:\s*[-–—)])|\bet\s+al\.?\s*[-–—_\s(]*(?:19|20)\d{2}\b)",
    re.IGNORECASE,
)
_RE_DOC_EXPLICIT_VER_TAIL = re.compile(
    r"(?:[\s._-]*(?:\(\d{1,2}\)|（\d{1,2}）|-\s*copy\b|\bcopy\b|副本|备份|\bbackup\b|\bold\b|\bdraft\b|\bfinal\b|\bclean\b|\bedited\b|\brevised\b|\bmarked\b|修改版?|修订版?|最终版?|定稿|\bv\d+(?:\.\d+)*|\bver\s*\d+|\brev\s*\d+))+\s*$",
    re.IGNORECASE,
)
_RE_DOC_TRAILING_NUM = re.compile(
    r"^(.*?)(?:[\s_-]+(\d{1,2})|(?<=[a-zA-Z\u4e00-\u9fff])(\d{1}))$"
)
_RE_CJK_CHAR_GLOBAL = re.compile(r"[\u4e00-\u9fff]")
_RE_CJK_STRUCTURAL_END_GLOBAL = re.compile(
    r"(?:第|图|表|章|节|页|组|号|期|次|年|月|日|样品|试样|批次|系列|通道|阶段|方案|模型|数据|曲线|位置|区域)$"
)
_RE_STRUCTURAL_OR_UNIT_END = re.compile(
    r"(?:\b(?:chap|chapter|part|sec|section|fig|figure|scheme|table|tab|page|slide|step|stage|case|run|sample|specimen|"
    r"site|fov|line|linescan|map|point|spot|scan|ep|fast|furnace|hw|homework|lec|lecture|week|lab|quiz|exam|set|group|batch|route|model)|"
    r"\d+\s*(?:c|k|v|a|hz|ms|s|min|h|nm|um|mm|kev|wt|at))$",
    re.IGNORECASE,
)


def compute_doc_revision_family_key(name: str, ext_l: str) -> str:
    """Domain-general document revision stem normalizer (handles `-1`, ` 1`, `2`, `(1)`, `v2`, `final`, `副本` for ASCII & CJK >= 2 chars while protecting `Chap 1/Fig 1/Sample 1/图1`)."""
    raw_stem = Path(name or "").stem
    raw_stem = re.sub(r"\.sync-conflict-[^\s.]*", "", raw_stem, flags=re.IGNORECASE).strip()
    if not raw_stem:
        return ""
    if _RE_AUTHOR_YEAR_PAPER.search(raw_stem):
        return re.sub(r"[\s_-]+", " ", raw_stem).strip().lower()

    cur = raw_stem
    for _ in range(4):
        nxt = _RE_DOC_EXPLICIT_VER_TAIL.sub("", cur).strip(" _-.")
        if not nxt or nxt == cur:
            break
        cur = nxt

    m_num = _RE_DOC_TRAILING_NUM.match(cur)
    if m_num:
        base_cand = m_num.group(1).strip(" _-.")
        norm_base = re.sub(r"[\s_-]+", " ", base_cand).strip().lower()
        cjk_cnt = len(_RE_CJK_CHAR_GLOBAL.findall(norm_base))
        is_long_enough = (cjk_cnt >= 2) or (len(norm_base) >= 5)
        if (
            is_long_enough
            and not _RE_STRUCTURAL_OR_UNIT_END.search(norm_base)
            and not _RE_CJK_STRUCTURAL_END_GLOBAL.search(norm_base)
        ):
            cur = base_cand
            for _ in range(2):
                nxt2 = _RE_DOC_EXPLICIT_VER_TAIL.sub("", cur).strip(" _-.")
                if not nxt2 or nxt2 == cur:
                    break
                cur = nxt2

    return re.sub(r"[\s_-]+", " ", cur).strip().lower()


def _normalize_deck_base_stem(name: str) -> str:
    return compute_doc_revision_family_key(name, ".pptx")


def _annotate_superseded_decks(decks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag `- Copy.pptx`, `_slides v2.pptx`, `_slides.pptx` & older copies as non-canonical/superseded when a newer canonical deck exists in the same folder."""
    if not decks:
        return decks

    by_folder: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for d in decks:
        key = (str(d.get("project_id") or ""), str(d.get("parent_dir") or "").replace("\\", "/").lower())
        by_folder.setdefault(key, []).append(d)

    for folder_decks in by_folder.values():
        canonical_non_copies = [
            x for x in folder_decks if x.get("is_canonical") and not _is_copy_deck_name(str(x.get("name") or ""))
        ]
        by_stem: dict[str, list[dict[str, Any]]] = {}
        for x in folder_decks:
            by_stem.setdefault(_normalize_deck_base_stem(str(x.get("name") or "")), []).append(x)

        for d in folder_decks:
            d_name = str(d.get("name") or "")
            d_mtime = str(d.get("mtime_iso") or "")
            d_stem = _normalize_deck_base_stem(d_name)
            is_copy = _is_copy_deck_name(d_name)
            has_newer_canon = any(
                o["file_id"] != d["file_id"]
                and (str(o.get("mtime_iso") or "") >= d_mtime or _normalize_deck_base_stem(str(o.get("name") or "")) == d_stem)
                for o in canonical_non_copies
            )
            siblings = by_stem.get(d_stem) or []
            has_better_sibling = any(
                o["file_id"] != d["file_id"]
                and (
                    (o.get("is_canonical") and not _is_copy_deck_name(str(o.get("name") or "")))
                    or (not _is_copy_deck_name(str(o.get("name") or "")) and str(o.get("mtime_iso") or "") > d_mtime)
                )
                for o in siblings
            )

            if (is_copy and (has_newer_canon or has_better_sibling)) or (not d.get("is_canonical") and has_better_sibling):
                d["is_canonical"] = False
                d["is_superseded"] = True
            else:
                d["is_superseded"] = False

    decks.sort(
        key=lambda x: (
            1 if x.get("is_superseded") else 0,
            0 if x.get("is_canonical") else 1,
            -int(x.get("slide_count") or 0),
            str(x.get("mtime_iso") or ""),
        )
    )
    # Re-sort cleanly with descending mtime within same tier
    decks.sort(key=lambda x: str(x.get("mtime_iso") or ""), reverse=True)
    decks.sort(key=lambda x: int(x.get("slide_count") or 0), reverse=True)
    decks.sort(key=lambda x: (1 if x.get("is_superseded") else 0, 0 if x.get("is_canonical") else 1))
    return decks


def _hydrate_pptx_file_abstracts(conn: sqlite3.Connection, file_list: list[dict[str, Any]]) -> None:
    """Replace bare-numeric PPTX abstracts (e.g. '26; 27; 28; 29') with real slide titles from ppt_slides."""
    target_fids = [
        str(f["id"])
        for f in file_list
        if str(f.get("ext") or "").lower() in (".pptx", ".ppt")
        and is_bare_numeric_pptx_abstract(str(f.get("one_line_abstract") or ""))
    ]
    if not target_fids:
        return
    ph = ",".join("?" for _ in target_fids)
    titles_by_fid: dict[str, list[str]] = {}
    counts_by_fid: dict[str, int] = {}
    for r in conn.execute(
        f"SELECT file_id, slide_no, title FROM ppt_slides WHERE file_id IN ({ph}) ORDER BY file_id, slide_no ASC;",
        target_fids,
    ).fetchall():
        fid = str(r["file_id"])
        counts_by_fid[fid] = counts_by_fid.get(fid, 0) + 1
        t = clean_inline_text(str(r["title"] or ""), 120)
        if t and not re.match(r"^\d{1,3}$", t) and not re.match(r"^Slide\s+\d+$", t):
            titles_by_fid.setdefault(fid, []).append(t)
    for f in file_list:
        fid = str(f["id"])
        real_titles = titles_by_fid.get(fid)
        if real_titles:
            sc = counts_by_fid.get(fid, f.get("page_count") or len(real_titles))
            f["one_line_abstract"] = f"Presentation ({sc} slides): {'; '.join(real_titles[:4])}"[:240]


def _pick_first_slide_title(conn: sqlite3.Connection, file_id: str, raw_first: str) -> str:
    t = clean_inline_text(raw_first, 160)
    if t and not re.match(r"^\d{1,3}$", t) and not re.match(r"^Slide\s+\d+$", t):
        return t
    for r in conn.execute(
        "SELECT title FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC LIMIT 8;",
        (file_id,),
    ).fetchall():
        cand = clean_inline_text(str(r["title"] or ""), 160)
        if cand and not re.match(r"^\d{1,3}$", cand) and not re.match(r"^Slide\s+\d+$", cand):
            return cand
    return t


# ---------------------------------------------------------------------------
# Deliverable-Tier & Umbrella SQL Predicates (works before & after re-curation)
# ---------------------------------------------------------------------------

_SQL_IS_VENDORED = """(
    metadata_json LIKE '%"vendored_env"%'
    OR (verification_tier = 'regenerable' AND COALESCE(origin, '') = 'external' AND COALESCE(adoption_state, '') = 'withdrawn')
    OR LOWER(rel_path) LIKE '%.dist-info/%'
    OR LOWER(rel_path) LIKE '%.egg-info/%'
    OR LOWER(rel_path) LIKE '%/mobilesam/%'
    OR LOWER(rel_path) LIKE '%/segment-anything/%'
    OR LOWER(rel_path) LIKE '%/site-packages/%'
    OR LOWER(rel_path) LIKE '%/node_modules/%'
    OR LOWER(rel_path) LIKE '%/vendor/%'
    OR LOWER(rel_path) LIKE '%/third_party/%'
    OR LOWER(rel_path) LIKE '%/.venv/%'
    OR LOWER(rel_path) LIKE '%/venv/%'
    OR LOWER(rel_path) LIKE '%/win-unpacked/%'
    OR LOWER(rel_path) LIKE 'win-unpacked/%'
    OR LOWER(rel_path) LIKE '%/staging/%'
    OR LOWER(rel_path) LIKE 'staging/%'
    OR LOWER(rel_path) LIKE '%/backups/%'
    OR LOWER(rel_path) LIKE 'backups/%'
    OR LOWER(rel_path) LIKE '%/backup/%'
    OR LOWER(rel_path) LIKE 'backup/%'
    OR LOWER(rel_path) LIKE '%/logs/%'
    OR LOWER(rel_path) LIKE 'logs/%'
    OR LOWER(rel_path) LIKE '%/deps/%'
    OR LOWER(rel_path) LIKE '%/measuredata/%'
    OR LOWER(rel_path) LIKE '%/embedded_projects/%'
    OR LOWER(rel_path) LIKE '%/manuscript_review/%'
    OR LOWER(rel_path) LIKE '%/rendered_manuscript/%'
    OR LOWER(rel_path) LIKE '%/docx_media/%'
    OR LOWER(rel_path) LIKE '%/scene_assets/%'
    OR LOWER(name) LIKE 'oleobject%'
    OR LOWER(rel_path) LIKE '%/lib/python%'
    OR (
        INSTR(LOWER(rel_path), '/packages/') > 0
        AND (
            LOWER(rel_path) LIKE '%/packages/numpy/%'
            OR LOWER(rel_path) LIKE '%/packages/scipy/%'
            OR LOWER(rel_path) LIKE '%/packages/matplotlib/%'
            OR LOWER(rel_path) LIKE '%/packages/pandas/%'
            OR LOWER(rel_path) LIKE '%/packages/pil/%'
            OR LOWER(rel_path) LIKE '%/packages/pip/%'
            OR LOWER(rel_path) LIKE '%/packages/setuptools/%'
            OR LOWER(rel_path) LIKE '%/packages/fonttools/%'
            OR LOWER(rel_path) LIKE '%/packages/contourpy/%'
            OR LOWER(rel_path) LIKE '%/packages/kiwisolver/%'
            OR LOWER(rel_path) LIKE '%/packages/cycler/%'
            OR LOWER(rel_path) LIKE '%/packages/pyparsing/%'
            OR LOWER(rel_path) LIKE '%/packages/dateutil/%'
            OR LOWER(rel_path) LIKE '%/packages/packaging/%'
            OR LOWER(rel_path) LIKE '%/packages/torch/%'
            OR LOWER(rel_path) LIKE '%/packages/sklearn/%'
            OR LOWER(rel_path) LIKE '%/packages/cv2/%'
        )
    )
    OR LOWER(name) IN (
        'installer','record','requested','wheel','metadata','top_level.txt','entry_points.txt',
        'contributing.md','code_of_conduct.md','security.md','authors','license','license.txt',
        'license.electron.txt','licenses.chromium.html','member.txt',
        'package-lock.json','pnpm-lock.yaml','yarn.lock','bun.lockb','poetry.lock','cargo.lock','third_party.lock',
        '.gitignore','.gitattributes','.npmrc'
    )
    OR LOWER(ext) IN ('.log', '.lock', '.lnk', '.pth', '.onnx', '.safetensors', '.pt', '.ckpt', '.whl', '.dll', '.pdb', '.so', '.dylib', '.pyd', '.exe', '.msi', '.lib', '.obj', '.o', '.class')
    OR (LOWER(ext) IN ('.txt', '.md') AND NULLIF(mtime_iso, '') IS NOT NULL AND mtime_iso < '2005-01-01')
)"""

_SQL_IS_CURATED_FIGURE = """(
    metadata_json LIKE '%"curated_figure"%'
    OR (
        LOWER(ext) IN ('.tif', '.tiff', '.png', '.svg', '.pdf', '.jpg', '.jpeg')
        AND (
            LOWER(rel_path) LIKE '%/publication_figures/%'
            OR LOWER(rel_path) LIKE '%/figures/final/%'
            OR LOWER(rel_path) LIKE '%/figures/pub/%'
            OR LOWER(rel_path) LIKE '%/manuscript/figures/%'
            OR LOWER(rel_path) LIKE '%/output/pdf/%'
            OR LOWER(name) LIKE 'fig%_master.%'
        )
        AND LOWER(rel_path) NOT LIKE '%/figures/v2/%'
        AND LOWER(rel_path) NOT LIKE '%/.codex-build/%'
    )
)"""

_SQL_IS_RAW_DATA_NO_VENDOR_CHECK = f"""(
    NOT {_SQL_IS_CURATED_FIGURE}
    AND COALESCE(archetype, '') != 'interactive_showcase'
    AND COALESCE(review_state, '') != 'verified'
    AND COALESCE(adoption_state, '') NOT IN ('submitted', 'published')
    AND (
        metadata_json LIKE '%"raw_experimental"%'
        OR metadata_json LIKE '%"raw_simulation"%'
        OR COALESCE(origin, '') IN ('instrument', 'simulation')
        OR archetype IN ('micrograph_raw', 'sim_output')
        OR LOWER(ext) IN ('.emd', '.h5oina', '.dm3', '.dm4', '.dm5', '.oipx', '.raw', '.lammpstrj', '.vtk', '.vtu', '.npz', '.npy', '.rst')
        OR (
            LOWER(ext) IN ('.tif', '.tiff', '.bmp', '.jpg', '.jpeg', '.png', '.dat', '.csv')
            AND (
                LOWER(rel_path) LIKE '%/sem/%'
                OR LOWER(rel_path) LIKE '%/fib, tem/%'
                OR LOWER(rel_path) LIKE '%/tem %'
                OR LOWER(rel_path) LIKE '%/tem/%'
                OR LOWER(rel_path) LIKE '%/microscopy/%'
                OR LOWER(rel_path) LIKE '%/metallography/%'
                OR LOWER(rel_path) LIKE '%/furnace %'
                OR LOWER(rel_path) LIKE '%/comsol/%'
                OR LOWER(rel_path) LIKE '%/xrd/%'
                OR LOWER(rel_path) LIKE '%/diffusion/%'
                OR LOWER(rel_path) LIKE '%/sources/%'
                OR LOWER(rel_path) LIKE '%/reports/%'
                OR LOWER(rel_path) LIKE '%/cases/%/runs/%'
                OR LOWER(rel_path) LIKE '%/outputs/%'
            )
            AND LOWER(name) NOT LIKE '%master%'
            AND LOWER(name) NOT LIKE '%report%'
            AND LOWER(name) NOT LIKE '%readme%'
        )
    )
)"""

_SQL_IS_RAW_DATA = f"""(
    NOT {_SQL_IS_VENDORED}
    AND {_SQL_IS_RAW_DATA_NO_VENDOR_CHECK}
)"""

_SQL_IS_SCRATCH_OR_COPY = """(
    LOWER(name) = '1.docx'
    OR LOWER(name) = '1.pptx'
    OR LOWER(name) LIKE '%sync-conflict%'
    OR LOWER(name) LIKE '%- copy%'
    OR LOWER(name) LIKE 'copy of %'
    OR LOWER(name) LIKE 'copy - %'
    OR LOWER(name) LIKE '%副本%'
    OR LOWER(name) LIKE '%_smoke%'
    OR LOWER(name) IN ('candidate.pptx', 'log_only.pptx', 'round_only.pptx')
    OR INSTR(rel_path, '%20') > 0
    OR LOWER(rel_path) LIKE '%/.manual_re%'
    OR LOWER(rel_path) LIKE '%/docx_render_check/%'
    OR LOWER(rel_path) LIKE '%pptx_render%'
    OR LOWER(rel_path) LIKE '%/qa_audit%'
    OR LOWER(rel_path) LIKE '%/embedded_projects/%'
    OR LOWER(rel_path) LIKE '%/manuscript_review/%'
    OR LOWER(rel_path) LIKE '%/rendered_manuscript/%'
    OR LOWER(rel_path) LIKE '%/docx_media/%'
    OR LOWER(rel_path) LIKE '%/scene_assets/%'
    OR LOWER(name) LIKE 'oleobject%'
    OR LOWER(rel_path) LIKE '%/logs/%'
    OR LOWER(rel_path) LIKE 'logs/%'
    OR LOWER(rel_path) LIKE '%/tmp/%'
    OR LOWER(rel_path) LIKE 'tmp/%'
    OR LOWER(rel_path) LIKE '%/temp/%'
    OR LOWER(rel_path) LIKE 'temp/%'
    OR LOWER(rel_path) LIKE '%/staging/%'
    OR LOWER(rel_path) LIKE 'staging/%'
    OR LOWER(rel_path) LIKE '%/backups/%'
    OR LOWER(rel_path) LIKE 'backups/%'
    OR LOWER(rel_path) LIKE '%/win-unpacked/%'
    OR LOWER(rel_path) LIKE 'win-unpacked/%'
    OR LOWER(rel_path) LIKE '%/.codex-build/%'
    OR LOWER(rel_path) LIKE '%/.tmp_pdfium/%'
    OR LOWER(rel_path) LIKE '%/.%'
    OR LOWER(rel_path) LIKE '.%/%'
)"""

_SQL_ADOPTED_PRIORITY_ORDER = """
    CASE
        WHEN COALESCE(review_state, '') = 'verified' AND COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 0
        WHEN COALESCE(adoption_state, '') IN ('submitted', 'published') OR metadata_json LIKE '%"submitted_final"%' THEN 1
        WHEN LOWER(name) LIKE '%approval%.pdf' THEN 2
        WHEN COALESCE(review_state, '') = 'verified' AND COALESCE(adoption_state, '') = 'adopted' THEN 3
        WHEN verification_tier = 'human_verified' AND LOWER(ext) IN ('.pdf', '.docx', '.pptx', '.md', '.html', '.htm', '.png', '.tif', '.tiff', '.svg') THEN 4
        WHEN (archetype = 'interactive_showcase' OR LOWER(ext) IN ('.html', '.htm')) AND is_canonical = 1 THEN 5
        WHEN archetype = 'manuscript' AND LOWER(ext) IN ('.pdf', '.docx', '.tex', '.md') AND COALESCE(origin, '') != 'external' THEN 6
        WHEN archetype = 'presentation' AND LOWER(ext) = '.pptx' AND is_canonical = 1 THEN 7
        WHEN LOWER(name) IN ('readme.md', 'runbook.md') OR metadata_json LIKE '%"workspace_guide"%' THEN 8
        WHEN LOWER(ext) IN ('.xlsx', '.xls', '.opju') AND is_canonical = 1 THEN 9
        WHEN LOWER(ext) IN ('.py', '.m', '.cpp', '.ts', '.tsx') AND is_canonical = 1 THEN 10
        WHEN metadata_json LIKE '%"curated_figure"%' OR LOWER(rel_path) LIKE '%publication_figures%' THEN 11
        WHEN verification_tier = 'reference' OR COALESCE(origin, '') = 'external' THEN 14
        ELSE 12
    END ASC,
    verify_weight DESC,
    mtime_ns DESC
"""


def _build_project_scope_sql(
    project_id: str,
    target_pids: list[str],
    *,
    alias: str = "",
) -> tuple[str, list[Any]]:
    """Build index-friendly (`idx_files_project`) SQL scope clause for a project or umbrella."""
    pfx = f"{alias}." if alias else ""
    ph = ",".join("?" for _ in target_pids)
    params: list[Any] = list(target_pids)
    return f"{pfx}project_id IN ({ph})", params


_PROJECT_DETAIL_CACHE: dict[tuple[str, bool], tuple[float, dict[str, Any]]] = {}
_LINEAGE_ALL_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_LINEAGE_SIMPLE_CACHE: tuple[float, set[str], dict[str, str]] | None = None


def _get_cached_simple_lineage_maps(conn: sqlite3.Connection) -> tuple[set[str], dict[str, str]]:
    """Fast (<2 ms cold / <0.01 ms warm) lineage lookup WITHOUT 1,800 random PK seeks into `files`!"""
    global _LINEAGE_SIMPLE_CACHE
    now_m = time.monotonic()
    if _LINEAGE_SIMPLE_CACHE is not None and (now_m - _LINEAGE_SIMPLE_CACHE[0]) < 120.0:
        return _LINEAGE_SIMPLE_CACHE[1], _LINEAGE_SIMPLE_CACHE[2]
    older_set: set[str] = set()
    f_to_vg: dict[str, str] = {}
    try:
        for lr in conn.execute(
            """
            SELECT cluster_key, older_file_id, newer_file_id
            FROM artifact_lineage
            WHERE invalid_at IS NULL
              AND relation IN ('supersedes', 'version_of', 'duplicate_of');
            """
        ).fetchall():
            ofid = str(lr[1])
            nfid = str(lr[2])
            ck_l = str(lr[0] or "").strip()
            older_set.add(ofid)
            if ck_l:
                f_to_vg[ofid] = ck_l
                f_to_vg[nfid] = ck_l
    except sqlite3.OperationalError:
        pass
    _LINEAGE_SIMPLE_CACHE = (now_m, older_set, f_to_vg)
    return older_set, f_to_vg


def _get_cached_lineage_edges(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Preload the 789-row `artifact_lineage` + `(newer_pid, older_pid)` map once (<15 ms) so project detail resolves lineage in <0.1 ms!"""
    global _LINEAGE_ALL_CACHE
    now_m = time.monotonic()
    if _LINEAGE_ALL_CACHE is not None and (now_m - _LINEAGE_ALL_CACHE[0]) < 120.0:
        return _LINEAGE_ALL_CACHE[1]

    raw_al = conn.execute(
        "SELECT cluster_key, older_file_id, newer_file_id, relation, confidence, reason FROM artifact_lineage ORDER BY cluster_key, confidence DESC;"
    ).fetchall()
    all_fids = list({str(r[1]) for r in raw_al} | {str(r[2]) for r in raw_al})
    pid_map: dict[str, tuple[str, int]] = {}
    for i in range(0, len(all_fids), 300):
        sub = all_fids[i : i + 300]
        ph = ",".join("?" for _ in sub)
        for fr in conn.execute(f"SELECT id, project_id, is_excluded FROM files WHERE id IN ({ph});", sub).fetchall():
            pid_map[str(fr[0])] = (str(fr[1] or ""), int(fr[2] or 0))

    items: list[dict[str, Any]] = []
    for r in raw_al:
        ofid = str(r[1])
        nfid = str(r[2])
        o_info = pid_map.get(ofid)
        n_info = pid_map.get(nfid)
        if not o_info or not n_info or o_info[1] == 1 or n_info[1] == 1:
            continue
        items.append(
            {
                "cluster_key": str(r[0]),
                "older_file_id": ofid,
                "newer_file_id": nfid,
                "relation": str(r[3] or ""),
                "confidence": float(r[4] or 0.85),
                "reason": str(r[5] or ""),
                "older_pid": o_info[0],
                "newer_pid": n_info[0],
            }
        )
    _LINEAGE_ALL_CACHE = (now_m, items)
    return items


_FILE_DETAIL_FAST_COLS = (
    "id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, "
    "mtime_ns, mtime_iso, content_hash, archetype, modality, verification_tier, verify_weight, "
    "is_canonical, is_regenerable, is_excluded, exclude_reason, one_line_abstract, "
    "SUBSTR(extracted_text_preview, 1, 420) AS extracted_text_preview, page_count, metadata_json, "
    "source_revision, fast_fingerprint, fingerprint_algorithm, full_sha256, origin, "
    "review_state, version_state, adoption_state"
)


def query_project_detail(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    include_scratch: bool = False,
) -> dict[str, Any] | None:
    cache_k = (project_id, bool(include_scratch))
    now_m = time.monotonic()
    cached_pd = _PROJECT_DETAIL_CACHE.get(cache_k)
    if cached_pd is not None and (now_m - cached_pd[0]) < 90.0:
        return cached_pd[1]

    row = conn.execute(f"{_PROJECT_SELECT_SQL} WHERE p.id = ?;", (project_id,)).fetchone()
    if row is None:
        return None
    proj = serialize_project(row)

    child_rows = conn.execute(
        f"{_PROJECT_SELECT_SQL} WHERE p.parent_id = ? ORDER BY COALESCE(r.s_main, 0.0) DESC, p.name ASC;",
        (project_id,),
    ).fetchall()
    children = [serialize_project(r) for r in child_rows]
    child_ids = [str(c["id"]) for c in children]
    scope_pids = [project_id, *child_ids]
    ph_scope = ",".join("?" for _ in scope_pids)
    file_scope_sql, file_scope_params = _build_project_scope_sql(project_id, scope_pids)

    path_rows = conn.execute(
        f"SELECT id, project_id, workspace_id, rel_path, path_role, match_priority FROM project_paths WHERE project_id IN ({ph_scope}) ORDER BY match_priority ASC;",
        scope_pids,
    ).fetchall()
    paths = [
        {
            "id": int(r["id"]),
            "project_id": str(r["project_id"]),
            "workspace_id": str(r["workspace_id"]),
            "rel_path": str(r["rel_path"]),
            "path_role": str(r["path_role"]),
            "match_priority": int(r["match_priority"]),
        }
        for r in path_rows
    ]

    # Instant O(1) precomputed scope file count (0 SQL overhead even on 55,000-file projects!)
    scope_file_cnt = int(proj.get("file_count") or 0) + sum(int(c.get("file_count") or 0) for c in children)
    if scope_file_cnt == 0:
        scope_file_cnt = int(
            conn.execute(
                f"SELECT COUNT(*) FROM files WHERE project_id IN ({ph_scope}) AND is_excluded = 0;",
                scope_pids,
            ).fetchone()[0]
        )

    adopted_where = _PROJ_TAB_SQL["adopted"]
    cutoff_14d_ns_pd = int((datetime.now(timezone.utc) - timedelta(days=14)).timestamp() * 1e9)
    if scope_file_cnt <= 5000:
        canon_rows = conn.execute(
            f"""
            SELECT * FROM files
            WHERE {file_scope_sql} AND is_excluded = 0 AND ({adopted_where})
            ORDER BY {_SQL_ADOPTED_PRIORITY_ORDER}
            LIMIT 40;
            """,
            file_scope_params,
        ).fetchall()
        recent_rows = conn.execute(
            f"""
            SELECT * FROM files
            WHERE {file_scope_sql} AND is_excluded = 0
              AND (
                  is_regenerable = 0
                  OR (LOWER(ext) IN ('.html', '.htm') AND COALESCE(origin, '') = 'simulation')
                  OR (LOWER(ext) IN ('.png', '.pdf', '.svg') AND COALESCE(origin, '') = 'simulation' AND COALESCE(archetype, '') IN ('plot_figure', 'figure', 'curated_figure') AND mtime_ns >= ?)
              )
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(origin, '') != 'agent'
              AND NOT {_SQL_IS_VENDORED}
              AND NOT {_SQL_IS_SCRATCH_OR_COPY}
            ORDER BY mtime_ns DESC
            LIMIT 30;
            """,
            [*file_scope_params, cutoff_14d_ns_pd],
        ).fetchall()
    else:
        # Mega-project `<8 ms` indexed fast path: fetch adopted + recent IDs first, then 1 single batch SELECT!
        adp_ids = _fast_query_adopted_ids_for_large_scope(conn, file_scope_sql, file_scope_params, scope_pids)[:32]
        rec_cands: list[tuple[int, str]] = []
        seen_rec: set[str] = set()
        for rr in conn.execute(
            f"""
            SELECT id, mtime_ns FROM files INDEXED BY idx_files_ext_mtime
            WHERE ext IN ('.pdf', '.pptx', '.docx', '.xlsx', '.opju', '.mph', '.html', '.htm', '.png', '.svg', '.py', '.md')
              AND +project_id IN ({ph_scope}) AND +is_excluded = 0
              AND (
                  +is_regenerable = 0
                  OR (ext IN ('.html', '.htm') AND COALESCE(origin, '') = 'simulation')
                  OR (ext IN ('.png', '.pdf', '.svg') AND COALESCE(origin, '') = 'simulation' AND COALESCE(archetype, '') IN ('plot_figure', 'figure', 'curated_figure') AND mtime_ns >= ?)
              )
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(origin, '') != 'agent'
              AND NOT {_SQL_IS_VENDORED} AND NOT {_SQL_IS_SCRATCH_OR_COPY}
            ORDER BY mtime_ns DESC
            LIMIT 25;
            """,
            [*scope_pids, cutoff_14d_ns_pd],
        ).fetchall():
            rid_s = str(rr[0])
            if rid_s not in seen_rec:
                seen_rec.add(rid_s)
                rec_cands.append((int(rr[1] or 0), rid_s))

        batch_ids = list(dict.fromkeys([*adp_ids, *(rid for _, rid in rec_cands)]))
        by_batch: dict[str, sqlite3.Row] = {}
        if batch_ids:
            ph_b = ",".join("?" for _ in batch_ids)
            for r in conn.execute(f"SELECT {_FILE_DETAIL_FAST_COLS} FROM files WHERE id IN ({ph_b});", batch_ids).fetchall():
                by_batch[str(r["id"])] = r
        canon_rows = [by_batch[fid] for fid in adp_ids if fid in by_batch]
        for cr_row in canon_rows:
            cid_s = str(cr_row["id"])
            if cid_s not in seen_rec:
                seen_rec.add(cid_s)
                rec_cands.append((int(cr_row["mtime_ns"] or 0), cid_s))
        rec_cands.sort(reverse=True)
        recent_rows = [by_batch[rid] for _, rid in rec_cands[:24] if rid in by_batch]

    canonical_files = [serialize_file(r) for r in canon_rows]
    recent_files = [serialize_file(r) for r in recent_rows]
    _hydrate_pptx_file_abstracts(conn, canonical_files)
    _hydrate_pptx_file_abstracts(conn, recent_files)

    # Version lineage clusters via preloaded 789-row lineage map (<0.1 ms even on 55,000-file projects!)
    scope_pid_set = set(scope_pids)
    lin_rows = [
        lr
        for lr in _get_cached_lineage_edges(conn)
        if lr["newer_pid"] in scope_pid_set or lr["older_pid"] in scope_pid_set
    ][:250]

    # Group by cluster_key & select top 18 clusters BEFORE querying SQLite (~25 seeks instead of 290!)
    edges_by_ck: dict[str, list[dict[str, Any]]] = {}
    for lr in lin_rows:
        edges_by_ck.setdefault(str(lr["cluster_key"]), []).append(lr)
    top_cks = sorted(edges_by_ck.keys(), key=lambda k: len(edges_by_ck[k]), reverse=True)[:18]

    file_cache: dict[str, dict[str, Any]] = {str(cf["id"]): cf for cf in canonical_files}
    for rf in recent_files:
        file_cache.setdefault(str(rf["id"]), rf)

    needed_fids: list[str] = []
    seen_need: set[str] = set(file_cache.keys())
    for ck in top_cks:
        for lr in edges_by_ck[ck][:6]:
            for fid_c in (str(lr["older_file_id"]), str(lr["newer_file_id"])):
                if fid_c not in seen_need:
                    seen_need.add(fid_c)
                    needed_fids.append(fid_c)
    if needed_fids:
        ph = ",".join("?" for _ in needed_fids)
        for fr in conn.execute(f"SELECT {_FILE_DETAIL_FAST_COLS} FROM files WHERE id IN ({ph});", needed_fids).fetchall():
            file_cache[str(fr["id"])] = serialize_file(fr)

    clusters_map: dict[str, dict[str, Any]] = {}
    for ck in top_cks:
        for lr in edges_by_ck[ck][:6]:
            nf = file_cache.get(str(lr["newer_file_id"]))
            of = file_cache.get(str(lr["older_file_id"]))
            if not nf or not of:
                continue
            ent = clusters_map.setdefault(
                ck,
                {
                    "cluster_key": ck,
                    "canonical_file": nf,
                    "superseded_files": [],
                    "superseded_bytes": 0,
                },
            )
            if (nf["is_canonical"] and not ent["canonical_file"]["is_canonical"]) or (
                nf["mtime_iso"] > ent["canonical_file"]["mtime_iso"]
            ):
                ent["canonical_file"] = nf
            if not any(sf["file"]["id"] == of["id"] for sf in ent["superseded_files"]):
                ent["superseded_files"].append(
                    {
                        "file": of,
                        "relation": str(lr["relation"]),
                        "confidence": round(float(lr["confidence"] or 0.85), 3),
                        "reason": str(lr["reason"] or ""),
                    }
                )
                ent["superseded_bytes"] += int(of["size_bytes"] or 0)

    # Augment `clusters_map` with domain-general multi-version document families (`report -1 / 1`, `schedule 1 / 2`, `manuscript / manuscript2`)
    already_clustered_fids: set[str] = set()
    for c_ent in clusters_map.values():
        already_clustered_fids.add(str(c_ent["canonical_file"]["id"]))
        for sf_e in c_ent["superseded_files"]:
            already_clustered_fids.add(str(sf_e["file"]["id"]))

    doc_cand_files: list[dict[str, Any]] = []
    seen_dcf: set[str] = set()
    if scope_file_cnt <= 5000:
        for dr_v in conn.execute(
            f"""
            SELECT {_FILE_DETAIL_FAST_COLS} FROM files
            WHERE {file_scope_sql} AND is_excluded = 0
              AND LOWER(ext) IN ('.docx','.doc','.rtf','.odt','.pptx','.ppt','.pdf','.xlsx','.xls','.ods','.md','.tex')
              AND NOT {_SQL_IS_VENDORED}
            LIMIT 300;
            """,
            file_scope_params,
        ).fetchall():
            fid_v = str(dr_v["id"])
            if fid_v not in seen_dcf:
                seen_dcf.add(fid_v)
                doc_cand_files.append(serialize_file(dr_v))
    else:
        for f_ser in [*canonical_files, *recent_files]:
            fid_v = str(f_ser["id"])
            if fid_v not in seen_dcf and normalize_ext(str(f_ser.get("ext") or ""), str(f_ser.get("name") or "")) in _DOC_REVISION_EXTS:
                seen_dcf.add(fid_v)
                doc_cand_files.append(f_ser)

    fam_buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for f_ser in doc_cand_files:
        ex_v = normalize_ext(str(f_ser.get("ext") or ""), str(f_ser.get("name") or ""))
        if ex_v not in _DOC_REVISION_EXTS:
            continue
        f_key = compute_doc_revision_family_key(str(f_ser.get("name") or ""), ex_v)
        if len(f_key) < 4:
            continue
        pdir_v = str(f_ser.get("parent_dir") or "").replace("\\", "/").strip("/").lower()
        fam_buckets.setdefault((pdir_v, ex_v, f_key), []).append(f_ser)

    for (pdir_v, ex_v, f_key), members_v in fam_buckets.items():
        if len(members_v) < 2:
            continue
        if all(str(m["id"]) in already_clustered_fids for m in members_v):
            continue
        members_sorted = sorted(
            members_v,
            key=lambda m: (1 if m.get("is_canonical") else 0, str(m.get("mtime_iso") or ""), int(m.get("size_bytes") or 0)),
            reverse=True,
        )
        head_v = members_sorted[0]
        older_v = members_sorted[1:]
        syn_ck = f"docfam:{pdir_v}:{ex_v}:{f_key}"
        if syn_ck not in clusters_map:
            clusters_map[syn_ck] = {
                "cluster_key": syn_ck,
                "canonical_file": head_v,
                "superseded_files": [
                    {
                        "file": ov,
                        "relation": "revision_sibling",
                        "confidence": 0.9,
                        "reason": "同目录多版本文档归并",
                    }
                    for ov in older_v
                ],
                "superseded_bytes": sum(int(ov.get("size_bytes") or 0) for ov in older_v),
            }

    version_clusters = sorted(
        clusters_map.values(),
        key=lambda c: (len(c["superseded_files"]), c["superseded_bytes"]),
        reverse=True,
    )[:30]

    # Media highlights (with umbrella rollup from child subprojects when direct media is sparse/empty)
    child_ids = [str(c["id"]) for c in children]
    rolled_up_from_children = False
    media_rolled_up = False
    slides_rolled_up = False

    # Index-bounded `idx_media_project_mod` microscopy fast path (<1.5 ms even on 1,400-media projects!)
    media_rows = conn.execute(
        """
        SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes
        FROM (
            SELECT * FROM media_assets
            WHERE project_id = ? AND modality IN ('sem','tem','fib','ebsd','om')
            LIMIT 36
        ) m
        JOIN files f ON f.id = m.file_id
        WHERE f.is_excluded = 0
        ORDER BY
            CASE WHEN m.inherited_caption != '' THEN 0 ELSE 1 END ASC,
            CASE WHEN m.instrument_vendor IS NOT NULL THEN 0 ELSE 1 END ASC,
            f.mtime_ns DESC
        LIMIT 24;
        """,
        (project_id,),
    ).fetchall()
    if len(media_rows) < 24:
        seen_mr = {str(r["id"]) for r in media_rows}
        extra_m = conn.execute(
            """
            SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes
            FROM (
                SELECT * FROM media_assets
                WHERE project_id = ? AND modality NOT IN ('sem','tem','fib','ebsd','om')
                LIMIT 36
            ) m
            JOIN files f ON f.id = m.file_id
            WHERE f.is_excluded = 0
            ORDER BY CASE WHEN m.inherited_caption != '' THEN 0 ELSE 1 END ASC, f.mtime_ns DESC
            LIMIT 24;
            """,
            (project_id,),
        ).fetchall()
        for em in extra_m:
            if str(em["id"]) not in seen_mr:
                media_rows.append(em)
                if len(media_rows) >= 24:
                    break
    media_highlights = [serialize_media(r) for r in media_rows]

    if child_ids and len(media_highlights) < 24:
        ph_kids = ",".join("?" for _ in child_ids)
        need_m = 24 - len(media_highlights)
        child_media_rows = conn.execute(
            f"""
            SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes
            FROM (
                SELECT * FROM media_assets
                WHERE project_id IN ({ph_kids})
                ORDER BY
                    CASE WHEN modality IN ('sem','tem','fib','ebsd','om') AND inherited_caption != '' THEN 0
                         WHEN modality IN ('sem','tem','fib','ebsd','om') THEN 1
                         WHEN inherited_caption != '' THEN 2
                         ELSE 3 END ASC,
                    CASE WHEN instrument_vendor IS NOT NULL THEN 0 ELSE 1 END ASC,
                    rowid DESC
                LIMIT 64
            ) m
            JOIN files f ON f.id = m.file_id
            WHERE f.is_excluded = 0
            ORDER BY
                CASE WHEN m.modality IN ('sem','tem','fib','ebsd','om') AND m.inherited_caption != '' THEN 0
                     WHEN m.modality IN ('sem','tem','fib','ebsd','om') THEN 1
                     WHEN m.inherited_caption != '' THEN 2
                     ELSE 3 END ASC,
                CASE WHEN m.instrument_vendor IS NOT NULL THEN 0 ELSE 1 END ASC,
                f.mtime_ns DESC
            LIMIT ?;
            """,
            [*child_ids, need_m],
        ).fetchall()
        if child_media_rows:
            seen_mids = {m["id"] for m in media_highlights}
            for cmr in child_media_rows:
                sm = serialize_media(cmr)
                if sm["id"] not in seen_mids:
                    seen_mids.add(sm["id"])
                    media_highlights.append(sm)
            rolled_up_from_children = True
            media_rolled_up = True

    # Slide decks summary (with parent_dir, superseded copy flagging, non-numeric titles & umbrella rollup)
    def _load_slide_decks(target_pids: list[str], limit_n: int = 25) -> list[dict[str, Any]]:
        if not target_pids:
            return []
        ph_t = ",".join("?" for _ in target_pids)
        rows_d = conn.execute(
            f"""
            SELECT f.id AS file_id, f.name, f.rel_path, f.abs_path, f.parent_dir, f.project_id,
                   f.size_bytes, f.mtime_iso, f.is_canonical, f.page_count,
                   COUNT(s.id) AS indexed_slides,
                   COALESCE(
                       (SELECT title FROM ppt_slides s1
                        WHERE s1.file_id = f.id AND LENGTH(TRIM(s1.title)) >= 2 AND TRIM(s1.title) NOT GLOB '[0-9]*'
                        ORDER BY s1.slide_no ASC LIMIT 1),
                       ''
                   ) AS first_slide_title,
                   COALESCE(
                       (SELECT CASE WHEN embedded_media_hashes_json IS NOT NULL AND embedded_media_hashes_json != '[]' THEN 1 ELSE 0 END
                        FROM ppt_slides s2 WHERE s2.file_id = f.id AND s2.slide_no = 1 LIMIT 1),
                       0
                   ) AS slide1_has_embed
            FROM files f INDEXED BY idx_files_ext_mtime
            LEFT JOIN ppt_slides s ON s.file_id = f.id
            WHERE f.ext IN ('.pptx', '.ppt') AND +f.project_id IN ({ph_t}) AND +f.is_excluded = 0
            GROUP BY f.id
            ORDER BY f.is_canonical DESC, indexed_slides DESC, f.mtime_ns DESC
            LIMIT 80;
            """,
            target_pids,
        ).fetchall()
        decks_out: list[dict[str, Any]] = []
        for r in rows_d:
            d_name = str(r["name"])
            d_rel = str(r["rel_path"])
            d_cnt = int(r["indexed_slides"] or r["page_count"] or 0)
            scratch = _is_scratch_pptx(d_name, d_rel, d_cnt)
            if not include_scratch and scratch:
                continue
            fid_s = str(r["file_id"])
            first_t = clean_inline_text(str(r["first_slide_title"] or ""), 140) or Path(d_name).stem
            has_s1_img = bool(int(r["slide1_has_embed"] or 0))
            is_genuine_canon = bool(int(r["is_canonical"] or 0) and not scratch and not _is_non_final_deck_name(d_name))
            decks_out.append(
                {
                    "file_id": fid_s,
                    "name": d_name,
                    "rel_path": d_rel,
                    "abs_path": str(r["abs_path"]),
                    "parent_dir": str(r["parent_dir"] or ""),
                    "project_id": str(r["project_id"]) if r["project_id"] else None,
                    "slide_count": d_cnt,
                    "size_bytes": int(r["size_bytes"] or 0),
                    "mtime_iso": str(r["mtime_iso"] or ""),
                    "is_canonical": is_genuine_canon,
                    "is_superseded": False,
                    "first_slide_title": first_t,
                    "cover_thumb_url": f"/api/slides/{fid_s}/1/thumb",
                    "cover_image_url": f"/api/slides/{fid_s}/1/image/0" if has_s1_img else f"/api/slides/{fid_s}/1/thumb",
                }
            )
        return _annotate_superseded_decks(decks_out)[:limit_n]

    slide_decks = _load_slide_decks(scope_pids, limit_n=25)
    if child_ids and slide_decks:
        rolled_up_from_children = True
        slides_rolled_up = True

    # Conversations & anchors (aggregated across umbrella + child subprojects)
    conv_rows = conn.execute(
        f"""
        SELECT c.*, p.name AS project_name,
               (SELECT COUNT(*) FROM conversation_anchors a WHERE a.conversation_id = c.id) AS anchor_count
        FROM conversations c
        LEFT JOIN projects p ON p.id = c.project_id
        WHERE c.project_id IN ({ph_scope})
        ORDER BY c.last_modified_at DESC
        LIMIT 30;
        """,
        scope_pids,
    ).fetchall()
    conversations = [serialize_conversation(r) for r in conv_rows]

    anc_rows = conn.execute(
        f"""
        SELECT a.*, c.native_id AS native_conversation_id, c.title AS conversation_title,
               c.deep_link_uri, p.name AS project_name
        FROM conversation_anchors a
        JOIN conversations c ON c.id = a.conversation_id
        LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.project_id IN ({ph_scope}) AND a.is_duplicate_branch = 0
        ORDER BY a.is_user_correction DESC, a.signal_score DESC, a.created_at DESC
        LIMIT 30;
        """,
        scope_pids,
    ).fetchall()
    anchors = [serialize_anchor(r) for r in anc_rows]

    edge_rows = conn.execute(
        f"""
        SELECT * FROM knowledge_edges
        WHERE invalid_at IS NULL
          AND ((source_kind = 'project' AND source_id IN ({ph_scope}))
            OR (target_kind = 'project' AND target_id IN ({ph_scope})))
        ORDER BY weight DESC
        LIMIT 60;
        """,
        [*scope_pids, *scope_pids],
    ).fetchall()
    ev_by_eid = _load_edge_evidence_map(conn, [int(r["id"]) for r in edge_rows])
    edges = [serialize_edge(r, evidence=ev_by_eid.get(int(r["id"]), [])) for r in edge_rows]
    if child_ids:
        rolled_up_from_children = True

    res_pd = {
        "project": proj,
        "children": children,
        "paths": paths,
        "canonical_files": canonical_files,
        "version_clusters": version_clusters,
        "recent_files": recent_files,
        "media_highlights": media_highlights,
        "slide_decks": slide_decks,
        "conversations": conversations,
        "anchors": anchors,
        "edges": edges,
        "rolled_up_from_children": rolled_up_from_children,
        "media_rolled_up": media_rolled_up,
        "slides_rolled_up": slides_rolled_up,
    }
    _PROJECT_DETAIL_CACHE[cache_k] = (time.monotonic(), res_pd)
    return res_pd


def _fallback_apply_project_action(
    conn: sqlite3.Connection,
    project_id: str,
    action: str,
    snooze_days: int | None = None,
    deadline_at: str | None = None,
) -> dict[str, Any]:
    """Fast O(1) single-project action handler implementing ARCHITECTURE.md §4.3 (<15 ms)."""
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    prow = conn.execute("SELECT * FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        raise KeyError(f"Unknown project_id: {project_id}")

    rrow = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()
    if rrow is None:
        conn.execute(
            """
            INSERT INTO ranking_state (project_id, s_main, s_resurf, computed_at)
            VALUES (?, 0.1, 0.0, ?);
            """,
            (project_id, now_iso),
        )
        rrow = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()

    prev_pinned = int(prow["is_pinned"] or 0)
    is_pinned = prev_pinned
    stab = float(rrow["memory_stability_days"] or 14.0)
    snooze_cnt = int(rrow["snooze_count"] or 0)
    impressions = int(rrow["resurf_impressions"] or 0)
    snoozed_until = rrow["snoozed_until"]
    is_archived = int(rrow["is_archived"] or 0)
    s_resurf = float(rrow["s_resurf"] or 0.0)
    s_main = float(rrow["s_main"] or 0.1)
    age_days = float(rrow["age_days"] or 0.0)
    act_score = float(rrow["activity_score"] or 0.0)
    imp_prior = float(rrow["importance_prior"] or 0.5)
    urg_factor = float(rrow["urgency_factor"] or 1.0)
    bridge_factor = float(rrow["bridge_factor"] or 1.0)

    if action == "snooze":
        days = max(1, int(snooze_days or 14))
        stab = min(365.0, max(14.0, stab) * 2.0)
        snooze_cnt += 1
        impressions += 1
        snoozed_until = (now_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        s_resurf = 0.0
    elif action == "archive":
        is_archived = 1
        stab = 60.0
        s_resurf = 0.0
        conn.execute(
            "UPDATE projects SET status = 'archived', open_loop_score = 0.10, updated_at = ? WHERE id = ?;",
            (now_iso, project_id),
        )
    elif action == "shelve":
        is_pinned = 0
        is_archived = 0
        snoozed_until = None
        stab = max(21.0, stab)
        s_main = 0.01
        s_resurf = max(s_resurf, 1.85)
        conn.execute(
            "UPDATE projects SET status = 'dormant', is_pinned = 0, updated_at = ? WHERE id = ?;",
            (now_iso, project_id),
        )
    elif action == "resume":
        is_archived = 0
        snoozed_until = None
        stab = 14.0
        s_resurf = 0.0
        pin_mult = 1.25 if is_pinned else 1.0
        s_main = max(s_main, round((max(act_score, 1.0) + 0.05) * max(imp_prior, 0.7) * pin_mult, 6))
        # CRITICAL: Do NOT overwrite projects.last_activity_at (real research event timestamp) on UI resume!
        conn.execute(
            "UPDATE projects SET status = 'active', updated_at = ? WHERE id = ?;",
            (now_iso, project_id),
        )
    elif action == "pin":
        is_pinned = 1
        if prev_pinned == 0:
            s_main = round(s_main * 1.25, 6)
        conn.execute("UPDATE projects SET is_pinned = 1, updated_at = ? WHERE id = ?;", (now_iso, project_id))
    elif action == "unpin":
        is_pinned = 0
        if prev_pinned == 1:
            s_main = round(s_main / 1.25, 6)
        conn.execute("UPDATE projects SET is_pinned = 0, updated_at = ? WHERE id = ?;", (now_iso, project_id))
    elif action == "set_deadline":
        conn.execute(
            "UPDATE projects SET deadline_at = ?, updated_at = ? WHERE id = ?;",
            (deadline_at, now_iso, project_id),
        )
        new_urg = 1.0
        if deadline_at:
            try:
                ds = deadline_at.strip()
                if ds.endswith("Z"):
                    ds = ds[:-1] + "+00:00"
                dl_dt = datetime.fromisoformat(ds)
                if dl_dt.tzinfo is None:
                    dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                rem_days = max(0.0, (dl_dt - now_dt).total_seconds() / 86400.0)
                new_urg = 1.0 + math.exp(-rem_days / 14.0)
            except Exception:
                new_urg = 1.0
        if urg_factor > 0:
            imp_prior = round(imp_prior * (new_urg / urg_factor), 6)
        else:
            imp_prior = round(float(prow["verify_tier"] or 0.7) * new_urg * bridge_factor, 6)
        urg_factor = round(new_urg, 6)
        pin_mult = 1.25 if is_pinned else 1.0
        s_main = round((act_score + 0.05) * imp_prior * pin_mult, 6)

    conn.execute(
        """
        UPDATE ranking_state SET
            s_main = ?, s_resurf = ?, importance_prior = ?, urgency_factor = ?,
            age_days = ?, memory_stability_days = ?,
            resurf_impressions = ?, snooze_count = ?, snoozed_until = ?,
            is_archived = ?, is_pinned = ?, computed_at = ?,
            last_progress_at = CASE WHEN ? IN ('resume', 'pin', 'set_deadline') THEN ? ELSE last_progress_at END
        WHERE project_id = ?;
        """,
        (
            s_main, s_resurf, imp_prior, urg_factor,
            age_days, stab, impressions, snooze_cnt, snoozed_until,
            is_archived, is_pinned, now_iso, action, now_iso, project_id,
        ),
    )
    ev_map = {
        "snooze": "snooze",
        "shelve": "snooze",
        "resume": "resume",
        "archive": "dismiss",
        "pin": "progress",
        "unpin": "open",
        "set_deadline": "progress",
    }
    try:
        conn.execute(
            """
            INSERT INTO attention_events (project_id, event_type, occurred_at, source, outcome, detail)
            VALUES (?, ?, ?, 'action_api', ?, ?);
            """,
            (
                project_id,
                ev_map.get(action, action),
                now_iso,
                action,
                f"snooze_days={snooze_days}" if action == "snooze" else (f"deadline={deadline_at}" if action == "set_deadline" else action),
            ),
        )
    except sqlite3.Error:
        pass
    conn.commit()

    refreshed = conn.execute(f"{_PROJECT_SELECT_SQL} WHERE p.id = ?;", (project_id,)).fetchone()
    return {
        "ok": True,
        "project_id": project_id,
        "action": action,
        "ranking": serialize_ranking(refreshed),
        "status": str(refreshed["status"]),
        "is_pinned": bool(int(refreshed["is_pinned"] or 0)),
        "deadline_at": str(refreshed["deadline_at"]) if refreshed["deadline_at"] else None,
    }


_WS_SIZE_CACHE: dict[str, tuple[float, int, str]] = {}


def _estimate_workspace_runtime_bytes(kind: str, root_path: str) -> tuple[int, str]:
    """Fast, strictly read-only byte footprint estimator for agent/Zotero workspaces (60s TTL cache)."""
    cache_key = f"{kind}::{root_path}"
    now_mono = time.monotonic()
    cached = _WS_SIZE_CACHE.get(cache_key)
    if cached and (now_mono - cached[0]) < 60.0:
        return cached[1], cached[2]

    root = Path(root_path)
    total = 0
    note = ""

    try:
        if not root.exists():
            note = "路径不存在"
        elif kind == "agent_antigravity":
            for fname in ("conversation_summaries.db", "conversation_summaries.db-wal"):
                p = root / fname
                if p.exists():
                    total += p.stat().st_size
            brain = root / "brain"
            if brain.exists():
                for d in brain.iterdir():
                    logs = d / ".system_generated" / "logs"
                    if logs.is_dir():
                        for lf in logs.iterdir():
                            if lf.is_file():
                                total += lf.stat().st_size
            note = "实时会话库"
        elif kind == "agent_codex":
            for fname in (
                "state_5.sqlite",
                "state_5.sqlite-wal",
                "thread_history_1.sqlite",
                "thread_history_1.sqlite-wal",
                "session_index.jsonl",
            ):
                p = root / fname
                if p.exists():
                    total += p.stat().st_size
            sess = root / "sessions"
            if sess.exists():
                for jf in sess.rglob("*.jsonl"):
                    try:
                        total += jf.stat().st_size
                    except OSError:
                        pass
            note = "实时会话库"
        elif kind == "reference_zotero":
            zdb = root / "zotero.sqlite"
            if zdb.exists():
                total += zdb.stat().st_size
                note = "Zotero 本地库"
            else:
                note = "未检测到文献库"
    except Exception:
        pass

    _WS_SIZE_CACHE[cache_key] = (now_mono, total, note)
    return total, note


def query_organic_slides(
    conn: sqlite3.Connection,
    *,
    project_id: str | None = None,
    include_children: bool = True,
    workspace_id: str | None = None,
    workspace_ids: set[str] | None = None,
    project_ids: set[str] | None = None,
    domain: str | None = None,
    q: str | None = None,
    include_scratch: bool = False,
    limit: int = 60,
) -> dict[str, Any]:
    """Deduplicated Organic PPTX Deck Engine (`GET /api/slides/organic`) with Version Families & 16:9 slide thumbs."""
    t0 = time.perf_counter()

    proj_labels: dict[str, str] = {}
    children_of: dict[str, list[str]] = {}
    for pr in conn.execute("SELECT id, parent_id, name, short_label FROM projects;").fetchall():
        pid_k = str(pr["id"])
        proj_labels[pid_k] = str(pr["short_label"] or pr["name"] or pid_k)
        if pr["parent_id"]:
            children_of.setdefault(str(pr["parent_id"]), []).append(pid_k)

    included_project_ids: list[str] = []
    rolled_up_from_children = False
    where_parts: list[str] = ["f.ext IN ('.pptx', '.ppt')", "f.is_excluded = 0"]
    params: list[Any] = []
    if project_id:
        included_project_ids = [project_id]
        if include_children and project_id in children_of:
            included_project_ids.extend(children_of[project_id])
            rolled_up_from_children = True
        ph_p = ",".join("?" for _ in included_project_ids)
        where_parts.append(f"f.project_id IN ({ph_p})")
        params.extend(included_project_ids)
    if workspace_id:
        where_parts.append("f.workspace_id = ?")
        params.append(workspace_id)
    if workspace_ids is not None or project_ids is not None:
        g_parts: list[str] = []
        if workspace_ids:
            ph_w = ",".join("?" for _ in workspace_ids)
            g_parts.append(f"f.workspace_id IN ({ph_w})")
            params.extend(sorted(workspace_ids))
        if project_ids:
            ph_gp = ",".join("?" for _ in project_ids)
            g_parts.append(f"f.project_id IN ({ph_gp})")
            params.extend(sorted(project_ids))
        where_parts.append(f"({' OR '.join(g_parts)})" if g_parts else "1=0")
    dom_l = (domain or "all").strip().lower()
    if dom_l != "all":
        if dom_l == "research":
            where_parts.append("COALESCE(p.domain, w.domain, 'research') IN ('research', 'coursework', 'personal')")
        else:
            where_parts.append("COALESCE(p.domain, w.domain, 'research') = ?")
            params.append(dom_l)

    raw_rows = conn.execute(
        f"""
        SELECT f.id AS file_id, f.project_id, f.name, f.rel_path, f.abs_path, f.parent_dir,
               f.size_bytes, f.mtime_ns, f.mtime_iso, f.content_hash, f.is_canonical,
               f.verification_tier, f.page_count, f.source_revision,
               COALESCE(agg.indexed_slides, 0) AS indexed_slides
        FROM files f
        LEFT JOIN projects p ON p.id = f.project_id
        LEFT JOIN workspaces w ON w.id = f.workspace_id
        LEFT JOIN (
            SELECT file_id, COUNT(*) AS indexed_slides
            FROM ppt_slides
            GROUP BY file_id
        ) agg ON agg.file_id = f.id
        WHERE {' AND '.join(where_parts)}
        ORDER BY f.mtime_ns DESC;
        """,
        params,
    ).fetchall()

    # Compute transparent PPTX indexing coverage metrics across the current scope
    cov_total_pptx = len(raw_rows)
    cov_decks_indexed = sum(1 for r in raw_rows if int(r["indexed_slides"] or 0) > 0)
    cov_slides_indexed = sum(int(r["indexed_slides"] or 0) for r in raw_rows)
    cov_canon_total = sum(1 for r in raw_rows if int(r["is_canonical"] or 0) == 1)
    cov_canon_indexed = sum(1 for r in raw_rows if int(r["is_canonical"] or 0) == 1 and int(r["indexed_slides"] or 0) > 0)
    coverage_obj = {
        "total_pptx": cov_total_pptx,
        "decks_indexed": cov_decks_indexed,
        "slides_indexed": cov_slides_indexed,
        "canonical_total": cov_canon_total,
        "canonical_indexed": cov_canon_indexed,
    }

    # Filter scratch / smoke / 0-slide build exports unless include_scratch=True
    filtered_rows: list[sqlite3.Row] = []
    q_low = (q or "").strip().lower()
    for r in raw_rows:
        d_name = str(r["name"] or "")
        d_rel = str(r["rel_path"] or "")
        excluded, _ = is_privacy_excluded(d_rel)
        if excluded:
            continue
        scnt = int(r["indexed_slides"] or r["page_count"] or 0)
        if not include_scratch and _is_scratch_pptx(d_name, d_rel, scnt):
            continue
        if q_low:
            plbl = proj_labels.get(str(r["project_id"] or ""), "")
            if q_low not in f"{d_name} {d_rel} {plbl}".lower():
                continue
        filtered_rows.append(r)

    total_raw_decks = len(filtered_rows)
    if not filtered_rows:
        return {
            "total_decks": 0,
            "total_raw_decks": 0,
            "deduped_count": 0,
            "included_project_ids": included_project_ids,
            "rolled_up_from_children": rolled_up_from_children,
            "coverage": coverage_obj,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "decks": [],
        }

    # Step 1: Byte-exact deduplication by content_hash (or size+name fallback in mirrored folders)
    def _file_rep_rank(r: sqlite3.Row) -> tuple[int, int, int, int]:
        nm = str(r["name"] or "")
        is_nf = 1 if _is_non_final_deck_name(nm) else 0
        is_can = 0 if int(r["is_canonical"] or 0) == 1 else 1
        has_sl = 0 if int(r["indexed_slides"] or 0) > 0 else 1
        return (is_nf, is_can, has_sl, len(str(r["rel_path"] or "")))

    hash_groups: dict[str, list[sqlite3.Row]] = {}
    for r in filtered_rows:
        ch = str(r["content_hash"] or "").strip()
        dk = f"sha:{ch}" if ch else f"fid:{r['file_id']}"
        hash_groups.setdefault(dk, []).append(r)

    unique_decks: list[dict[str, Any]] = []
    fid_to_unique_idx: dict[str, int] = {}
    for grp in hash_groups.values():
        grp_s = sorted(grp, key=_file_rep_rank)
        head = grp_s[0]
        fid = str(head["file_id"])
        nm = str(head["name"] or "")
        scnt = int(head["indexed_slides"] or head["page_count"] or 0)
        idx = len(unique_decks)
        for member in grp_s:
            fid_to_unique_idx[str(member["file_id"])] = idx
        unique_decks.append(
            {
                "file_id": fid,
                "project_id": str(head["project_id"]) if head["project_id"] else None,
                "project_label": proj_labels.get(str(head["project_id"] or ""), str(head["project_id"] or "未归类")),
                "name": nm,
                "rel_path": str(head["rel_path"] or ""),
                "abs_path": str(head["abs_path"] or ""),
                "parent_dir": str(head["parent_dir"] or ""),
                "slide_count": scnt,
                "indexed_slides": int(head["indexed_slides"] or 0),
                "size_bytes": int(head["size_bytes"] or 0),
                "mtime_ns": int(head["mtime_ns"] or 0),
                "mtime_iso": str(head["mtime_iso"] or ""),
                "source_revision": _make_file_revision(head["size_bytes"], head["mtime_ns"], _rget(head, "source_revision")),
                "is_canonical": bool(int(head["is_canonical"] or 0) == 1 and not _is_non_final_deck_name(nm)),
                "verification_tier": str(head["verification_tier"] or ""),
                "is_non_final": _is_non_final_deck_name(nm),
                "duplicate_count": len(grp_s) - 1,
            }
        )

    # Step 2: Union-Find Version Families using artifact_lineage + normalized stem within same project
    parent_uf = list(range(len(unique_decks)))

    def _find(x: int) -> int:
        while parent_uf[x] != x:
            parent_uf[x] = parent_uf[parent_uf[x]]
            x = parent_uf[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent_uf[rb] = ra

    # 2a. Link via artifact_lineage table
    all_fids = list(fid_to_unique_idx.keys())
    if all_fids:
        ph_f = ",".join("?" for _ in all_fids)
        for lr in conn.execute(
            f"""
            SELECT older_file_id, newer_file_id
            FROM artifact_lineage
            WHERE older_file_id IN ({ph_f}) AND newer_file_id IN ({ph_f});
            """,
            [*all_fids, *all_fids],
        ).fetchall():
            i1 = fid_to_unique_idx.get(str(lr["older_file_id"]))
            i2 = fid_to_unique_idx.get(str(lr["newer_file_id"]))
            if i1 is not None and i2 is not None:
                _union(i1, i2)

    # 2b. Link via normalized base stem within the same project (merging (1)..(5), - Copy, _slides v2, etc.)
    def _family_stem(name: str) -> str:
        return _normalize_deck_base_stem(name)

    stem_owner: dict[tuple[str, str], int] = {}
    for idx, d in enumerate(unique_decks):
        fstem = _family_stem(d["name"])
        if len(fstem) >= 3:
            key = (str(d["project_id"] or ""), fstem)
            if key in stem_owner:
                _union(stem_owner[key], idx)
            else:
                stem_owner[key] = idx

    families: dict[int, list[dict[str, Any]]] = {}
    for idx, d in enumerate(unique_decks):
        families.setdefault(_find(idx), []).append(d)

    # Step 3: Pick canonical head per family, build versions[], and batch-fetch slide_thumbs[] for heads!
    def _ver_head_rank(d: dict[str, Any]) -> tuple[int, int, int, int, int]:
        return (
            0 if d["is_canonical"] else 1,
            0 if not d["is_non_final"] else 1,
            -int(d["indexed_slides"] > 0),
            -int(d["slide_count"] or 0),
            -int(d["mtime_ns"]),
        )

    def _is_curated_final_head(head: dict[str, Any], ver_cnt: int) -> bool:
        nm_l = str(head["name"] or "").lower()
        if head["is_non_final"] or _is_non_final_deck_name(nm_l):
            return False
        if not head["is_canonical"]:
            return False
        if head.get("verification_tier") == "human_verified":
            return True
        # Multi-version genuine presentation deck (not single-slide figure/workflow exports or generic working decks)
        if (
            ver_cnt >= 2
            and int(head["slide_count"] or 0) >= 6
            and not any(k in nm_l for k in ("figure", "workflow", "export", "test", "tmp", "montage", "marked", "copy"))
        ):
            return True
        return False

    family_records: list[dict[str, Any]] = []
    head_fids: list[str] = []
    for members in families.values():
        # Sort strictly: canonical latest first -> non-copy -> highest slide_count -> newest mtime
        members_s = sorted(members, key=_ver_head_rank)
        head = members_s[0]
        head_fids.append(head["file_id"])
        total_dups = sum(int(m["duplicate_count"]) for m in members_s)
        ver_cnt = len(members_s)
        head_curated_canon = _is_curated_final_head(head, ver_cnt)

        # Assign strictly descending version tags: canonical head ALWAYS gets v{N} · 最新定稿, older/copies descend v{N-1}..v1!
        versions_out: list[dict[str, Any]] = []
        for idx_m, m in enumerate(members_s):
            vnum = ver_cnt - idx_m
            if idx_m == 0:
                vtag = f"v{vnum} · 最新定稿" if head_curated_canon else f"v{vnum} · 最新"
            elif _is_copy_deck_name(m["name"]):
                vtag = f"v{vnum} · 历史副本"
            else:
                vtag = f"v{vnum}"
            versions_out.append(
                {
                    "file_id": m["file_id"],
                    "name": m["name"],
                    "rel_path": m["rel_path"],
                    "abs_path": m["abs_path"],
                    "version_tag": vtag,
                    "slide_count": m["slide_count"],
                    "size_bytes": m["size_bytes"],
                    "mtime_iso": m["mtime_iso"],
                    "is_canonical": idx_m == 0 and head_curated_canon,
                    "cover_thumb_url": f"/api/slides/{m['file_id']}/1/thumb",
                }
            )

        family_records.append(
            {
                "family_id": f"pptfam:{head['file_id'][:14]}",
                "file_id": head["file_id"],
                "name": head["name"],
                "rel_path": head["rel_path"],
                "abs_path": head["abs_path"],
                "parent_dir": head["parent_dir"],
                "project_id": head["project_id"],
                "project_label": head["project_label"],
                "slide_count": head["slide_count"],
                "size_bytes": head["size_bytes"],
                "mtime_iso": head["mtime_iso"],
                "is_canonical": head_curated_canon,
                "first_slide_title": "",
                "cover_thumb_url": f"/api/slides/{head['file_id']}/1/thumb",
                "cover_image_url": f"/api/slides/{head['file_id']}/1/thumb",
                "slide_thumbs": [],
                "duplicate_count": total_dups,
                "version_count": ver_cnt,
                "versions": versions_out,
                "_mtime_ns": head["mtime_ns"],
                "_indexed_slides": head["indexed_slides"],
                "_source_revision": head["source_revision"],
            }
        )

    # Sort families: indexed canonical decks with slides first, then version-rich & newest!
    family_records.sort(key=lambda d: int(d["_mtime_ns"]), reverse=True)
    family_records.sort(
        key=lambda d: (
            0 if d["_indexed_slides"] > 0 else 1,
            0 if d["is_canonical"] else 1,
            -int(d["version_count"] > 1),
        )
    )

    total_decks = len(family_records)
    deduped_count = max(0, total_raw_decks - total_decks)
    page_decks = family_records[: int(limit)]

    # Batch-fetch slide_thumbs[] with honest preview_quality for visible family heads (<2 ms!)
    vis_fids = [d["file_id"] for d in page_decks]
    deck_meta_by_fid = {d["file_id"]: (d["_source_revision"], Path(str(d["abs_path"] or ""))) for d in page_decks}
    if vis_fids:
        ph_v = ",".join("?" for _ in vis_fids)
        slides_by_fid: dict[str, list[dict[str, Any]]] = {}
        first_embed_fids: set[str] = set()
        for sr in conn.execute(
            f"""
            SELECT file_id, slide_no, title, embedded_media_hashes_json, preview_quality
            FROM ppt_slides
            WHERE file_id IN ({ph_v})
            ORDER BY file_id, slide_no ASC;
            """,
            vis_fids,
        ).fetchall():
            fid_s = str(sr["file_id"])
            sno = int(sr["slide_no"])
            st = clean_inline_text(str(sr["title"] or ""), 120)
            if not st or re.match(r"^\d{1,3}$", st):
                st = f"第 {sno} 页"
            if sno == 1 and sr["embedded_media_hashes_json"] and sr["embedded_media_hashes_json"] != "[]":
                first_embed_fids.add(fid_s)
            drev, dabs = deck_meta_by_fid.get(fid_s, ("0:0", None))
            pqual = get_slide_preview_quality(
                fid_s, sno, drev, db_quality=str(_rget(sr, "preview_quality") or "") or None, abs_path=dabs
            )
            slides_by_fid.setdefault(fid_s, []).append(
                {
                    "slide_no": sno,
                    "title": st,
                    "thumb_url": f"/api/slides/{fid_s}/{sno}/thumb",
                    "preview_quality": pqual,
                }
            )
        for d in page_decks:
            fid_s = d["file_id"]
            drev, dabs = deck_meta_by_fid.get(fid_s, ("0:0", None))
            sthumbs = slides_by_fid.get(fid_s) or []
            # Guarantee P01 is always present at index 0 with an explicit /1/thumb URL
            if sthumbs and int(sthumbs[0]["slide_no"]) != 1:
                sthumbs.insert(
                    0,
                    {
                        "slide_no": 1,
                        "title": clean_inline_text(Path(str(d["name"] or "")).stem, 120) or "第 1 页",
                        "thumb_url": f"/api/slides/{fid_s}/1/thumb",
                        "preview_quality": get_slide_preview_quality(fid_s, 1, drev, abs_path=dabs),
                    },
                )
            d["slide_thumbs"] = sthumbs
            if sthumbs:
                d["first_slide_title"] = next(
                    (s["title"] for s in sthumbs if not s["title"].startswith("第 ")),
                    sthumbs[0]["title"],
                )
            elif d["slide_count"] > 0:
                d["slide_thumbs"] = [
                    {
                        "slide_no": i,
                        "title": f"第 {i} 页",
                        "thumb_url": f"/api/slides/{fid_s}/{i}/thumb",
                        "preview_quality": get_slide_preview_quality(fid_s, i, drev, abs_path=dabs),
                    }
                    for i in range(1, min(d["slide_count"], 12) + 1)
                ]
            d["preview_quality"] = d["slide_thumbs"][0]["preview_quality"] if d["slide_thumbs"] else "unavailable"
            if fid_s in first_embed_fids:
                d["cover_image_url"] = f"/api/slides/{fid_s}/1/image/0"

    clean_decks = [{k: v for k, v in d.items() if not k.startswith("_")} for d in page_decks]
    return {
        "total_decks": total_decks,
        "total_raw_decks": total_raw_decks,
        "deduped_count": deduped_count,
        "included_project_ids": included_project_ids,
        "rolled_up_from_children": rolled_up_from_children,
        "coverage": coverage_obj,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "decks": clean_decks,
    }


def query_media_list(
    conn: sqlite3.Connection,
    *,
    q: str | None = None,
    modality: str = "all",
    project_id: str | None = None,
    workspace_id: str | None = None,
    workspace_ids: set[str] | None = None,
    project_ids: set[str] | None = None,
    domain: str | None = None,
    has_caption: bool | None = None,
    limit: int = 40,
    offset: int = 0,
) -> dict[str, Any]:
    where: list[str] = ["f.is_excluded = 0"]
    params: list[Any] = []
    if project_id:
        where.append("m.project_id = ?")
        params.append(project_id)
    if workspace_id:
        where.append("m.workspace_id = ?")
        params.append(workspace_id)
    if workspace_ids is not None or project_ids is not None:
        g_parts: list[str] = []
        if workspace_ids:
            ph_w = ",".join("?" for _ in workspace_ids)
            g_parts.append(f"m.workspace_id IN ({ph_w})")
            params.extend(sorted(workspace_ids))
        if project_ids:
            ph_p = ",".join("?" for _ in project_ids)
            g_parts.append(f"m.project_id IN ({ph_p})")
            params.extend(sorted(project_ids))
        where.append(f"({' OR '.join(g_parts)})" if g_parts else "1=0")
    dom_l = (domain or "all").strip().lower()
    if dom_l != "all":
        if dom_l == "research":
            where.append("COALESCE(p.domain, w.domain, 'research') IN ('research', 'coursework', 'personal')")
        else:
            where.append("COALESCE(p.domain, w.domain, 'research') = ?")
            params.append(dom_l)
    if has_caption is True:
        where.append("(m.inherited_caption != '' OR m.vlm_caption != '' OR m.ocr_text != '')")
    elif has_caption is False:
        where.append("(m.inherited_caption = '' AND m.vlm_caption = '' AND m.ocr_text = '')")

    if q and q.strip():
        like_p = f"%{q.strip()}%"
        where.append(
            "(f.name LIKE ? OR f.rel_path LIKE ? OR m.inherited_caption LIKE ? OR m.ocr_text LIKE ? "
            "OR m.vlm_caption LIKE ? OR COALESCE(m.instrument_model,'') LIKE ? OR COALESCE(m.instrument_vendor,'') LIKE ? "
            "OR COALESCE(m.detector,'') LIKE ? OR m.instrument_meta_json LIKE ?)"
        )
        params.extend([like_p] * 9)

    base_where = " AND ".join(where)
    join_sql = "FROM media_assets m JOIN files f ON f.id = m.file_id LEFT JOIN projects p ON p.id = m.project_id LEFT JOIN workspaces w ON w.id = m.workspace_id"

    # Modality counts across the current filter (excluding modality filter itself so UI tabs show totals)
    count_rows = conn.execute(
        f"""
        SELECT m.modality, COUNT(*) AS c
        {join_sql}
        WHERE {base_where}
        GROUP BY m.modality;
        """,
        params,
    ).fetchall()
    modality_counts = {str(r["modality"]): int(r["c"]) for r in count_rows}

    mod_where = base_where
    mod_params = list(params)
    if modality and modality.lower() != "all":
        mod_where += " AND m.modality = ?"
        mod_params.append(modality.lower())

    total = int(
        conn.execute(
            f"SELECT COUNT(*) AS c {join_sql} WHERE {mod_where};",
            mod_params,
        ).fetchone()["c"]
    )

    rows = conn.execute(
        f"""
        SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes
        {join_sql}
        WHERE {mod_where}
        ORDER BY
            CASE WHEN m.inherited_caption != '' THEN 0 ELSE 1 END ASC,
            CASE WHEN m.instrument_vendor IS NOT NULL THEN 0 ELSE 1 END ASC,
            f.mtime_ns DESC
        LIMIT ? OFFSET ?;
        """,
        [*mod_params, int(limit), int(offset)],
    ).fetchall()

    return {
        "total": total,
        "total_all": int(sum(modality_counts.values())),
        "items": [serialize_media(r) for r in rows],
        "modality_counts": modality_counts,
    }


def _anchor_coord_pair(a: dict[str, Any]) -> tuple[str, int | None]:
    """Return `(source_coord_kind, coordinate_value)` strictly preserving coordinate semantics."""
    kind = str(a.get("source_coord_kind") or "").strip()
    if kind == "jsonl_line" and a.get("line_number") is not None:
        return "jsonl_line", int(a["line_number"])
    if kind == "rollout_ordinal" and a.get("rollout_ordinal") is not None:
        return "rollout_ordinal", int(a["rollout_ordinal"])
    if kind == "step_index" and a.get("step_index") is not None:
        return "step_index", int(a["step_index"])
    if a.get("step_index") is not None:
        return "step_index", int(a["step_index"])
    if a.get("rollout_ordinal") is not None:
        return "rollout_ordinal", int(a["rollout_ordinal"])
    if a.get("line_number") is not None:
        return "jsonl_line", int(a["line_number"])
    return ("step_index" if "antigravity" in str(a.get("agent") or "") else "rollout_ordinal"), None


def _read_codex_history_sqlite_turns(
    native_id: str,
    anchor_by_ord: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Read exact `rollout_ordinal` turns from Codex `thread_history_1.sqlite` strictly read-only."""
    hdb = CODEX_HOME / "thread_history_1.sqlite"
    if not hdb.exists():
        return []
    conn_h: sqlite3.Connection | None = None
    try:
        uri = f"file:{hdb.as_posix()}?mode=ro"
        conn_h = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn_h.row_factory = sqlite3.Row
        rows = conn_h.execute(
            """
            SELECT turn_id, rollout_ordinal, created_at_ms, item_type, item_json
            FROM thread_items
            WHERE thread_id = ? AND item_type IN ('userMessage', 'agentMessage')
            ORDER BY rollout_ordinal ASC;
            """,
            (native_id,),
        ).fetchall()
    except Exception:
        return []
    finally:
        if conn_h is not None:
            try:
                conn_h.close()
            except Exception:
                pass

    out: list[dict[str, Any]] = []
    disp_i = 0
    for r in rows:
        itype = str(r["item_type"] or "")
        try:
            payload = json.loads(str(r["item_json"] or "{}"))
        except Exception:
            continue
        if itype == "userMessage":
            parts = [
                str(ch.get("text"))
                for ch in (payload.get("content") or [])
                if isinstance(ch, dict) and ch.get("type") == "text" and ch.get("text")
            ]
            txt = clean_transcript_turn_text("\n".join(parts).strip(), 12000)
            role = "user"
        elif itype == "agentMessage":
            txt = clean_transcript_turn_text(str(payload.get("text") or "").strip(), 12000)
            role = "assistant"
        else:
            continue
        if not txt:
            continue
        disp_i += 1
        ord_v = int(r["rollout_ordinal"])
        anc = anchor_by_ord.get(ord_v)
        ts_iso: str | None = None
        if r["created_at_ms"] is not None:
            try:
                ms = float(r["created_at_ms"])
                ts_iso = datetime.fromtimestamp(ms / 1000.0 if ms > 1e11 else ms, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                ts_iso = None
        out.append(
            {
                "coordinate": ord_v,
                "source_coord_kind": "rollout_ordinal",
                "display_index": disp_i,
                "turn_id": str(r["turn_id"]) if r["turn_id"] else None,
                "role": role,
                "content": txt,
                "created_at": ts_iso,
                "is_anchor": anc is not None,
                "anchor_id": str(anc["id"]) if anc else None,
                "is_user_correction": bool(anc.get("is_user_correction")) if anc else False,
                "hydrated_from_full": False,
                "collapsed_steps_before": 0,
            }
        )
    return out


def _read_live_transcript_turns(
    conv_row: sqlite3.Row,
    anchors: list[dict[str, Any]],
    *,
    around: int | None = None,
    window: int = 5,
    include_full_turns: bool = True,
    coord_kind: str | None = None,
) -> tuple[list[dict[str, Any]], str, str]:
    """Read bounded chronological transcript turns around `around ± window` strictly read-only.

    Returns `(turns, source_coord_kind, coordinate_status)` where:
      - `source_coord_kind` is `'step_index' | 'rollout_ordinal' | 'jsonl_line'`
      - `coordinate_status` is `'exact' | 'indexed_anchor_only' | 'raw_unavailable'`
    NEVER silently substitutes an arbitrary adjacent turn when `around` wasn't found!
    """
    agent = str(conv_row["agent"])
    native_id = str(conv_row["native_id"] or "")
    src = Path(str(conv_row["source_path"] or ""))

    anchor_by_kind_coord: dict[tuple[str, int], dict[str, Any]] = {}
    anchor_by_step: dict[int, dict[str, Any]] = {}
    anchor_by_ord: dict[int, dict[str, Any]] = {}
    anchor_by_line: dict[int, dict[str, Any]] = {}
    for a in anchors:
        ak, av = _anchor_coord_pair(a)
        if av is not None:
            anchor_by_kind_coord[(ak, av)] = a
        if a.get("step_index") is not None:
            anchor_by_step[int(a["step_index"])] = a
        if a.get("rollout_ordinal") is not None:
            anchor_by_ord[int(a["rollout_ordinal"])] = a
        if a.get("line_number") is not None:
            anchor_by_line[int(a["line_number"])] = a

    # Infer effective source_coord_kind
    eff_kind = (coord_kind or "").strip()
    if not eff_kind:
        if around is not None:
            if agent in ("antigravity", "antigravity_cli"):
                eff_kind = "step_index"
            elif int(around) in anchor_by_line and int(around) not in anchor_by_ord:
                eff_kind = "jsonl_line"
            elif int(around) in anchor_by_ord:
                eff_kind = "rollout_ordinal"
        if not eff_kind:
            if agent in ("antigravity", "antigravity_cli"):
                eff_kind = "step_index"
            elif anchor_by_line and not anchor_by_ord:
                eff_kind = "jsonl_line"
            elif anchor_by_ord:
                eff_kind = "rollout_ordinal"
            elif src.suffix.lower() == ".jsonl":
                eff_kind = "jsonl_line"
            else:
                eff_kind = "rollout_ordinal"

    def _anchors_to_turns(status_label: str) -> tuple[list[dict[str, Any]], str, str]:
        ordered = sorted(
            anchors,
            key=lambda a: (
                _anchor_coord_pair(a)[1] if _anchor_coord_pair(a)[1] is not None else 0,
                str(a.get("created_at") or ""),
            ),
        )
        if around is not None and ordered:
            exact_idxs = [i for i, a in enumerate(ordered) if _anchor_coord_pair(a)[1] == int(around)]
            if exact_idxs:
                ci = exact_idxs[0]
                ordered = ordered[max(0, ci - window) : min(len(ordered), ci + window + 1)]
            else:
                # Target coordinate not present even in indexed anchors
                ordered = ordered[-(window * 2 + 1) :]
                status_label = "raw_unavailable"
        res_turns: list[dict[str, Any]] = []
        for idx_a, a in enumerate(ordered, start=1):
            ak, av = _anchor_coord_pair(a)
            coord_v = int(av) if av is not None else idx_a
            res_turns.append(
                {
                    "coordinate": coord_v,
                    "source_coord_kind": ak,
                    "display_index": int(a["display_index"]) if a.get("display_index") is not None else idx_a,
                    "coordinate_status": status_label,
                    "turn_id": a["turn_id"],
                    "role": "assistant" if a["role"] == "pair" else a["role"],
                    "content": a["excerpt"] or a["summary"] or a["title"],
                    "created_at": a["created_at"],
                    "is_anchor": True,
                    "anchor_id": a["id"],
                    "is_user_correction": bool(a.get("is_user_correction")),
                    "hydrated_from_full": a["hydrated_from_full"],
                    "collapsed_steps_before": 0,
                }
            )
        return res_turns, eff_kind, status_label

    if not include_full_turns:
        return _anchors_to_turns("indexed_anchor_only" if anchors else "raw_unavailable")

    turns: list[dict[str, Any]] = []
    coord_status = "raw_unavailable"

    if agent in ("antigravity", "antigravity_cli") and src.exists() and src.is_file():
        eff_kind = "step_index"
        full_path = src.with_name("transcript_full.jsonl")
        full_by_step: dict[int, str] = {}
        try:
            visible_turns: list[dict[str, Any]] = []
            collapsed_run = 0
            disp_i = 0
            with src.open("r", encoding="utf-8", errors="replace") as f:
                for line_idx, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    etype = str(obj.get("type") or obj.get("step_type") or "").upper()
                    step_idx = obj.get("step_index")
                    coord = int(step_idx) if isinstance(step_idx, int) else line_idx

                    if etype not in ("USER_INPUT", "PLANNER_RESPONSE", "USER", "ASSISTANT"):
                        collapsed_run += 1
                        continue

                    role = "user" if "USER" in etype else "assistant"
                    content = str(obj.get("content") or obj.get("text") or obj.get("message") or "").strip()
                    trunc = obj.get("truncated_fields") or []
                    needs_full = isinstance(trunc, list) and "content" in trunc
                    has_tool_calls = bool(obj.get("tool_calls"))

                    if not content and not needs_full and coord not in anchor_by_step:
                        collapsed_run += 1
                        continue
                    if not content and has_tool_calls and not needs_full:
                        collapsed_run += 1
                        continue

                    disp_i += 1
                    anc = anchor_by_step.get(coord)
                    visible_turns.append(
                        {
                            "coordinate": coord,
                            "source_coord_kind": "step_index",
                            "display_index": disp_i,
                            "turn_id": str(obj.get("turn_id")) if obj.get("turn_id") else None,
                            "role": role,
                            "content": content,
                            "created_at": str(obj.get("timestamp") or obj.get("created_at") or "") or None,
                            "is_anchor": anc is not None,
                            "anchor_id": str(anc["id"]) if anc else None,
                            "is_user_correction": bool(anc.get("is_user_correction")) if anc else False,
                            "hydrated_from_full": False,
                            "collapsed_steps_before": collapsed_run,
                            "_needs_full": needs_full or not content,
                        }
                    )
                    collapsed_run = 0

            if visible_turns:
                if around is not None:
                    exact_idx = next((i for i, vt in enumerate(visible_turns) if vt["coordinate"] == int(around)), None)
                    if exact_idx is not None:
                        coord_status = "exact"
                        selected = visible_turns[max(0, exact_idx - window) : min(len(visible_turns), exact_idx + window + 1)]
                    else:
                        # Exact step_index not present in raw visible turns — do NOT lie and claim exact!
                        if int(around) in anchor_by_step:
                            return _anchors_to_turns("indexed_anchor_only")
                        coord_status = "raw_unavailable"
                        selected = []
                else:
                    coord_status = "exact"
                    selected = visible_turns[-(window * 2 + 1) :]

                need_coords = {t["coordinate"] for t in selected if t.get("_needs_full")}
                if need_coords and full_path.exists():
                    with full_path.open("r", encoding="utf-8", errors="replace") as ff:
                        for fline in ff:
                            if not fline.strip():
                                continue
                            try:
                                fobj = json.loads(fline)
                            except Exception:
                                continue
                            fs = fobj.get("step_index")
                            if isinstance(fs, int) and fs in need_coords:
                                fc = str(fobj.get("content") or "").strip()
                                if fc:
                                    full_by_step[fs] = fc
                                if len(full_by_step) >= len(need_coords):
                                    break

                carry_collapsed = 0
                for t in selected:
                    t.pop("_needs_full", None)
                    if t["coordinate"] in full_by_step and full_by_step[t["coordinate"]]:
                        t["content"] = full_by_step[t["coordinate"]]
                        t["hydrated_from_full"] = True
                    elif not t["content"] and t["coordinate"] in anchor_by_step:
                        a_ref = anchor_by_step[t["coordinate"]]
                        t["content"] = a_ref["excerpt"] or a_ref["summary"] or a_ref["title"]

                    t["content"] = clean_transcript_turn_text(t["content"], 12000)
                    if not t["content"].strip():
                        carry_collapsed += 1 + int(t.get("collapsed_steps_before") or 0)
                        continue
                    t["collapsed_steps_before"] = int(t.get("collapsed_steps_before") or 0) + carry_collapsed
                    t["coordinate_status"] = coord_status
                    carry_collapsed = 0
                    turns.append(t)
        except Exception:
            turns = []

    elif agent == "codex":
        # Path 1: Codex rollout_ordinal from thread_history_1.sqlite (strictly read-only)
        if eff_kind == "rollout_ordinal":
            hist_turns = _read_codex_history_sqlite_turns(native_id, anchor_by_ord)
            if hist_turns:
                if around is not None:
                    exact_idx = next((i for i, rt in enumerate(hist_turns) if rt["coordinate"] == int(around)), None)
                    if exact_idx is not None:
                        coord_status = "exact"
                        turns = hist_turns[max(0, exact_idx - window) : min(len(hist_turns), exact_idx + window + 1)]
                    elif int(around) in anchor_by_ord:
                        return _anchors_to_turns("indexed_anchor_only")
                    else:
                        coord_status = "raw_unavailable"
                        turns = []
                else:
                    coord_status = "exact"
                    turns = hist_turns[-(window * 2 + 1) :]
                for t in turns:
                    t["coordinate_status"] = coord_status

        # Path 2: Codex exact 1-based JSONL line numbers (`source_coord_kind='jsonl_line'`)
        if not turns and src.exists() and src.is_file() and src.suffix.lower() == ".jsonl":
            eff_kind = "jsonl_line"
            try:
                raw_turns: list[dict[str, Any]] = []
                disp_i = 0
                collapsed_run = 0
                last_text_key = ""
                with src.open("r", encoding="utf-8", errors="replace") as f:
                    for line_no, line in enumerate(f, start=1):
                        if not line.strip():
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        top_type = str(obj.get("type") or "")
                        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                        ptype = str(payload.get("type") or "")

                        role = ""
                        content_s = ""
                        if top_type == "event_msg" and ptype in ("user_message", "agent_message"):
                            role = "user" if ptype == "user_message" else "assistant"
                            content_s = str(payload.get("message") or "").strip()
                        elif ptype == "message" or str(payload.get("role") or obj.get("role") or "").lower() in ("user", "assistant"):
                            role = str(payload.get("role") or obj.get("role") or "").lower()
                            content = payload.get("content") or payload.get("text") or ""
                            if isinstance(content, list):
                                content_s = "\n".join(
                                    str(part.get("text") or "")
                                    for part in content
                                    if isinstance(part, dict) and str(part.get("text") or "").strip()
                                ).strip()
                            else:
                                content_s = str(content).strip()

                        content_s = clean_transcript_turn_text(content_s, 12000)
                        if role not in ("user", "assistant") or not content_s:
                            collapsed_run += 1
                            continue
                        # Preserve exact anchor line_no even if mirror duplicate immediately precedes it
                        dedup_key = f"{role}:{content_s[:120]}"
                        if dedup_key == last_text_key and line_no not in anchor_by_line and (around is None or line_no != int(around)):
                            continue
                        last_text_key = dedup_key

                        disp_i += 1
                        anc = anchor_by_line.get(line_no)
                        raw_turns.append(
                            {
                                "coordinate": line_no,
                                "source_coord_kind": "jsonl_line",
                                "display_index": disp_i,
                                "turn_id": str(payload.get("id") or obj.get("turn_id") or "") or None,
                                "role": role,
                                "content": content_s,
                                "created_at": str(obj.get("timestamp") or "") or None,
                                "is_anchor": anc is not None,
                                "anchor_id": str(anc["id"]) if anc else None,
                                "is_user_correction": bool(anc.get("is_user_correction")) if anc else False,
                                "hydrated_from_full": False,
                                "collapsed_steps_before": collapsed_run,
                            }
                        )
                        collapsed_run = 0

                if raw_turns:
                    if around is not None:
                        exact_idx = next((i for i, rt in enumerate(raw_turns) if rt["coordinate"] == int(around)), None)
                        if exact_idx is not None:
                            coord_status = "exact"
                            turns = raw_turns[max(0, exact_idx - window) : min(len(raw_turns), exact_idx + window + 1)]
                        elif int(around) in anchor_by_line:
                            return _anchors_to_turns("indexed_anchor_only")
                        else:
                            # Explicitly signal raw_unavailable instead of silently picking an unrelated line!
                            coord_status = "raw_unavailable"
                            turns = []
                    else:
                        coord_status = "exact"
                        turns = raw_turns[-(window * 2 + 1) :]
                    for t in turns:
                        t["coordinate_status"] = coord_status
            except Exception:
                turns = []

    # Honest fallback: only return indexed anchors if target wasn't explicitly absent from an existing raw file
    if not turns and anchors:
        if around is not None and src.exists():
            # Raw transcript existed, coordinate wasn't found in raw file -> return anchor ONLY if exact anchor exists
            has_exact_anc = any(_anchor_coord_pair(a)[1] == int(around) for a in anchors)
            if has_exact_anc:
                return _anchors_to_turns("indexed_anchor_only")
            return [], eff_kind, "raw_unavailable"
        return _anchors_to_turns("indexed_anchor_only")

    return turns, eff_kind, coord_status


def query_session_timeline(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    around: int | None = None,
    window: int = 5,
    include_full_turns: bool = True,
    coord_kind: str | None = None,
) -> dict[str, Any] | None:
    crow = conn.execute(
        """
        SELECT c.*, p.name AS project_name,
               (SELECT COUNT(*) FROM conversation_anchors a WHERE a.conversation_id = c.id) AS anchor_count
        FROM conversations c
        LEFT JOIN projects p ON p.id = c.project_id
        WHERE c.id = ? OR c.native_id = ?
        LIMIT 1;
        """,
        (session_id, session_id),
    ).fetchone()
    if crow is None:
        return None
    conv = serialize_conversation(crow)
    cid = conv["id"]

    anc_rows = conn.execute(
        """
        SELECT a.*, c.native_id AS native_conversation_id, c.title AS conversation_title,
               c.deep_link_uri, p.name AS project_name
        FROM conversation_anchors a
        JOIN conversations c ON c.id = a.conversation_id
        LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.conversation_id = ?
        ORDER BY COALESCE(a.step_index, a.rollout_ordinal, a.line_number, 0) ASC, a.created_at ASC;
        """,
        (cid,),
    ).fetchall()
    anchors = [serialize_anchor(r) for r in anc_rows]

    turns, eff_coord_kind, coord_status = _read_live_transcript_turns(
        crow,
        anchors,
        around=around,
        window=window,
        include_full_turns=include_full_turns,
        coord_kind=coord_kind,
    )

    # Linked sessions via knowledge_edges or fork/parent relationship
    linked_conv_ids: set[str] = set()
    if conv["parent_conversation_id"]:
        linked_conv_ids.add(conv["parent_conversation_id"])
    if conv["fork_of_id"]:
        linked_conv_ids.add(conv["fork_of_id"])
    for er in conn.execute(
        """
        SELECT source_kind, source_id, target_kind, target_id
        FROM knowledge_edges
        WHERE invalid_at IS NULL
          AND ((source_kind = 'conversation' AND source_id = ?) OR (target_kind = 'conversation' AND target_id = ?))
        LIMIT 40;
        """,
        (cid, cid),
    ).fetchall():
        if er["source_kind"] == "conversation" and er["source_id"] != cid:
            linked_conv_ids.add(str(er["source_id"]))
        if er["target_kind"] == "conversation" and er["target_id"] != cid:
            linked_conv_ids.add(str(er["target_id"]))

    linked_sessions: list[dict[str, Any]] = []
    if linked_conv_ids:
        ph = ",".join("?" for _ in linked_conv_ids)
        for lr in conn.execute(
            f"""
            SELECT c.*, p.name AS project_name,
                   (SELECT COUNT(*) FROM conversation_anchors a WHERE a.conversation_id = c.id) AS anchor_count
            FROM conversations c
            LEFT JOIN projects p ON p.id = c.project_id
            WHERE c.id IN ({ph}) OR c.native_id IN ({ph})
            LIMIT 20;
            """,
            [*linked_conv_ids, *linked_conv_ids],
        ).fetchall():
            linked_sessions.append(serialize_conversation(lr))

    # Linked files from anchors' linked_paths + edges
    linked_file_paths: set[str] = set()
    for a in anchors:
        for lp in a["linked_paths"]:
            if lp:
                linked_file_paths.add(str(lp))
    linked_files: list[dict[str, Any]] = []
    if linked_file_paths:
        norm_paths = [p.replace("\\", "/") for p in list(linked_file_paths)[:30]]
        ph_p = ",".join("?" for _ in norm_paths)
        for fr in conn.execute(
            f"""
            SELECT * FROM files
            WHERE is_excluded = 0 AND (rel_path IN ({ph_p}) OR abs_path IN ({ph_p}))
            LIMIT 20;
            """,
            [*norm_paths, *list(linked_file_paths)[:30]],
        ).fetchall():
            linked_files.append(serialize_file(fr))

    return {
        "conversation": conv,
        "anchors": anchors,
        "turns": turns,
        "linked_sessions": linked_sessions,
        "linked_files": linked_files,
        "source_coord_kind": eff_coord_kind,
        "coordinate_status": coord_status,
    }


_FOLDER_TREE_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_WORKSPACE_DIR_ROLLUP_CACHE: dict[tuple[str, bool], tuple[float, list[tuple[str, str | None, str, int, int, str, int, int]]]] = {}
def _discover_immediate_child_dirs_fast(
    conn: sqlite3.Connection,
    workspace_id: str,
    prefix: str,
    max_children: int = 80,
) -> list[str]:
    """B-tree skip-scan on `idx_files_parent_dir`: discovers all immediate child folders of a 45k-file tree in ~1.5 ms!"""
    lo = f"{prefix}/" if prefix else ""
    hi = f"{prefix}0" if prefix else "\uffff"
    pfx_len = len(lo)
    children: list[str] = []
    cur_lo = lo
    cur_inclusive = bool(prefix)

    for _ in range(max_children):
        if cur_inclusive:
            row = conn.execute(
                "SELECT MIN(parent_dir) FROM files WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ?;",
                (workspace_id, cur_lo, hi),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT MIN(parent_dir) FROM files WHERE workspace_id = ? AND parent_dir > ? AND parent_dir < ?;",
                (workspace_id, cur_lo, hi),
            ).fetchone()
        if row is None or row[0] is None or row[0] == "":
            break
        found_pd = str(row[0])
        rem = found_pd[pfx_len:]
        if not rem:
            cur_lo = found_pd
            cur_inclusive = False
            continue
        seg = rem.split("/", 1)[0]
        child_rel = f"{lo}{seg}"
        children.append(child_rel)
        # Skip past both `child_rel` itself AND `child_rel/*` (`'/'` ASCII 47 -> `'0'` ASCII 48)
        cur_lo = f"{child_rel}0"
        cur_inclusive = True
    return children


_WORKSPACE_ROLLUP_INFLIGHT: set[tuple[str, bool]] = set()


def _populate_workspace_dir_rollup_sync(
    db_path_str: str,
    workspace_id: str,
    include_excluded: bool,
) -> list[tuple[str, str | None, str, int, int, str, int, int]]:
    excl_sql = "" if include_excluded else "AND is_excluded = 0"
    c = sqlite3.connect(f"file:{Path(db_path_str).as_posix()}?mode=ro", uri=True)
    try:
        rows = c.execute(
            f"""
            SELECT parent_dir, project_id, ext,
                   COUNT(*), COALESCE(SUM(size_bytes), 0), COALESCE(MAX(mtime_iso), ''),
                   SUM(CASE WHEN is_canonical = 0 THEN 1 ELSE 0 END),
                   SUM(CASE WHEN is_excluded = 1 THEN 1 ELSE 0 END)
            FROM files
            WHERE workspace_id = ? AND parent_dir != '' {excl_sql}
            GROUP BY parent_dir, project_id, ext;
            """,
            (workspace_id,),
        ).fetchall()
        tups = [
            (
                str(r[0] or "").strip("/"),
                str(r[1]) if r[1] else None,
                str(r[2] or ""),
                int(r[3] or 0),
                int(r[4] or 0),
                str(r[5] or ""),
                int(r[6] or 0),
                int(r[7] or 0),
            )
            for r in rows
        ]
        _WORKSPACE_DIR_ROLLUP_CACHE[(workspace_id, include_excluded)] = (time.monotonic(), tups)
        return tups
    finally:
        c.close()


def _trigger_workspace_rollup_bg(conn: sqlite3.Connection, workspace_id: str, include_excluded: bool) -> None:
    key = (workspace_id, include_excluded)
    if key in _WORKSPACE_ROLLUP_INFLIGHT:
        return
    db_file = ""
    try:
        dbr = conn.execute("PRAGMA database_list;").fetchone()
        if dbr and len(dbr) >= 3 and dbr[2]:
            db_file = str(dbr[2])
    except Exception:
        pass
    if not db_file or db_file == ":memory:":
        return
    _WORKSPACE_ROLLUP_INFLIGHT.add(key)

    def _bg() -> None:
        try:
            time.sleep(0.08)
            _populate_workspace_dir_rollup_sync(db_file, workspace_id, include_excluded)
        except Exception:
            pass
        finally:
            _WORKSPACE_ROLLUP_INFLIGHT.discard(key)

    threading.Thread(target=_bg, name="atlas-dir-rollup", daemon=True).start()


def query_folder_tree(
    conn: sqlite3.Connection,
    *,
    workspace_id: str = DEFAULT_CORPUS_WORKSPACE_ID,
    path: str = "",
    depth: int = 2,
    include_excluded: bool = False,
    files_offset: int = 0,
    files_limit: int = 300,
) -> dict[str, Any]:
    norm_prefix = path.replace("\\", "/").strip("/")
    ft_cache_key = (workspace_id, norm_prefix, int(depth), bool(include_excluded), int(files_offset), int(files_limit))
    now_m = time.monotonic()
    cached_ft = _FOLDER_TREE_CACHE.get(ft_cache_key)
    if cached_ft is not None and (now_m - cached_ft[0]) < 25.0:
        return cached_ft[1]

    wrow = conn.execute("SELECT id, root_path FROM workspaces WHERE id = ?;", (workspace_id,)).fetchone()
    if wrow is None:
        raise KeyError(f"Unknown workspace_id: {workspace_id}")

    excl_sql = "" if include_excluded else "AND is_excluded = 0"

    # Count + paginate direct files at this exact folder via `idx_files_parent_dir` (<2 ms!)
    total_files = int(
        conn.execute(
            f"SELECT COUNT(*) AS c FROM files WHERE workspace_id = ? AND parent_dir = ? {excl_sql};",
            (workspace_id, norm_prefix),
        ).fetchone()["c"]
    )
    direct_files_rows = conn.execute(
        f"""
        SELECT {_LIGHT_FILE_COLS} FROM files
        WHERE workspace_id = ? AND parent_dir = ? {excl_sql}
        ORDER BY is_canonical DESC, verify_weight DESC, name ASC
        LIMIT ? OFFSET ?;
        """,
        (workspace_id, norm_prefix, int(files_limit), int(files_offset)),
    ).fetchall()
    direct_files = [serialize_file(r) for r in direct_files_rows]

    # Collect hygiene flags per path prefix for X-Ray clutter badges (<0.5 ms)
    hygiene_paths: list[tuple[str, str]] = []
    for hr in conn.execute(
        "SELECT finding_type, sample_paths_json FROM hygiene_findings WHERE workspace_id = ? AND is_dismissed = 0;",
        (workspace_id,),
    ).fetchall():
        ftype = str(hr["finding_type"])
        for sp in _jloads(hr["sample_paths_json"], []):
            hygiene_paths.append((str(sp).replace("\\", "/").strip("/").lower(), ftype))

    # Fast directory tree aggregation:
    #   1. Warm `_WORKSPACE_DIR_ROLLUP_CACHE` (<0.8 ms in-memory prefix filter!)
    #   2. Small subtree (`<= 4500` descendant rows via covering `idx_files_parent_dir` count): exact B-tree range scan (`<10 ms`)!
    #   3. Huge cold super-folder (e.g. `Research/Diffusion` 45k files or workspace root): covering `idx_files_parent_dir` scan (`<4 ms`, zero main-table reads!) + lightweight per-child sample (`<5 ms`) + background rollup warm!
    rollup_cached = _WORKSPACE_DIR_ROLLUP_CACHE.get((workspace_id, bool(include_excluded)))
    dir_tuples: list[tuple[str, str | None, str, int, int, str, int, int]] = []

    if rollup_cached is not None and (now_m - rollup_cached[0]) < 120.0:
        pfx_slash = f"{norm_prefix}/" if norm_prefix else ""
        dir_tuples = [
            t for t in rollup_cached[1]
            if (not pfx_slash or t[0].startswith(pfx_slash))
        ]
    else:
        if norm_prefix:
            range_lo = f"{norm_prefix}/"
            range_hi = f"{norm_prefix}0"  # ASCII ord('/')=47, ord('0')=48 -> exact BINARY B-tree range scan!
            desc_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ?;",
                    (workspace_id, range_lo, range_hi),
                ).fetchone()[0]
            )
        else:
            range_lo, range_hi = "", ""
            desc_cnt = int(
                conn.execute("SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir != '';", (workspace_id,)).fetchone()[0]
            )

        if desc_cnt <= 4500 and norm_prefix:
            for r in conn.execute(
                f"""
                SELECT parent_dir, project_id, ext,
                       COUNT(*), COALESCE(SUM(size_bytes), 0), COALESCE(MAX(mtime_iso), ''),
                       SUM(CASE WHEN is_canonical = 0 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN is_excluded = 1 THEN 1 ELSE 0 END)
                FROM files
                WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ? {excl_sql}
                GROUP BY parent_dir, project_id, ext;
                """,
                (workspace_id, range_lo, range_hi),
            ).fetchall():
                dir_tuples.append(
                    (
                        str(r[0] or "").strip("/"),
                        str(r[1]) if r[1] else None,
                        str(r[2] or ""),
                        int(r[3] or 0),
                        int(r[4] or 0),
                        str(r[5] or ""),
                        int(r[6] or 0),
                        int(r[7] or 0),
                    )
                )
        else:
            # B-tree skip-scan on `idx_files_parent_dir` (<6 ms cold even on 45,000-file `Research/Diffusion`!) + background full rollup warm
            _trigger_workspace_rollup_bg(conn, workspace_id, bool(include_excluded))
            lvl1_dirs = _discover_immediate_child_dirs_fast(conn, workspace_id, norm_prefix, max_children=64)
            for l1 in lvl1_dirs:
                # Direct + subtree count via covering index
                c_direct = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir = ?;",
                        (workspace_id, l1),
                    ).fetchone()[0]
                )
                l2_dirs = (
                    _discover_immediate_child_dirs_fast(conn, workspace_id, l1, max_children=20)
                    if int(depth) >= 2
                    else []
                )
                sr_one = conn.execute(
                    """
                    SELECT project_id, ext, mtime_iso, size_bytes FROM (
                        SELECT project_id, ext, mtime_iso, size_bytes FROM files WHERE workspace_id = ? AND parent_dir = ? LIMIT 1
                    )
                    UNION ALL
                    SELECT project_id, ext, mtime_iso, size_bytes FROM (
                        SELECT project_id, ext, mtime_iso, size_bytes FROM files WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ? LIMIT 1
                    )
                    LIMIT 1;
                    """,
                    (workspace_id, l1, workspace_id, l1 + "/", l1 + "0"),
                ).fetchone()
                sm_pid = str(sr_one[0]) if (sr_one and sr_one[0]) else None
                sm_ext = str(sr_one[1] or "") if sr_one else ""
                sm_lm = str(sr_one[2] or "") if sr_one else ""
                sm_avg = max(4096, int(sr_one[3] or 24576)) if sr_one else 24576

                if l2_dirs:
                    l2_sum = 0
                    for l2 in l2_dirs:
                        c_l2 = int(
                            conn.execute(
                                """
                                SELECT (
                                    SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir = ?
                                ) + (
                                    SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ?
                                );
                                """,
                                (workspace_id, l2, workspace_id, l2 + "/", l2 + "0"),
                            ).fetchone()[0]
                        )
                        l2_sum += c_l2
                        dir_tuples.append((l2, sm_pid, sm_ext, max(1, c_l2), max(1, c_l2) * sm_avg, sm_lm, 0, 0))
                    if c_direct > 0:
                        dir_tuples.append((l1, sm_pid, sm_ext, c_direct, c_direct * sm_avg, sm_lm, 0, 0))
                else:
                    c_sub = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM files WHERE workspace_id = ? AND parent_dir >= ? AND parent_dir < ?;",
                            (workspace_id, l1 + "/", l1 + "0"),
                        ).fetchone()[0]
                    )
                    tot_l1 = max(1, c_direct + c_sub)
                    dir_tuples.append((l1, sm_pid, sm_ext, tot_l1, tot_l1 * sm_avg, sm_lm, 0, 0))

    # Roll up into nested tree structure relative to `norm_prefix`
    max_rel_depth = max(1, min(int(depth), 4))
    prefix_parts = norm_prefix.split("/") if norm_prefix else []
    prefix_len = len(prefix_parts)

    node_stats: dict[str, dict[str, Any]] = {}
    children_map: dict[str, set[str]] = {}

    for pdir, pid, ext, fc, sb, lm, sup_c, exc_c in dir_tuples:
        if not pdir or pdir == norm_prefix:
            continue
        parts = pdir.split("/")
        if prefix_len and parts[:prefix_len] != prefix_parts:
            continue
        rel_parts = parts[prefix_len:]
        if not rel_parts:
            continue

        upto = min(len(rel_parts), max_rel_depth)
        for d_idx in range(1, upto + 1):
            sub_rel = "/".join(prefix_parts + rel_parts[:d_idx])
            parent_rel = "/".join(prefix_parts + rel_parts[: d_idx - 1])
            children_map.setdefault(parent_rel, set()).add(sub_rel)

            st = node_stats.setdefault(
                sub_rel,
                {
                    "rel_path": sub_rel,
                    "name": rel_parts[d_idx - 1],
                    "file_count": 0,
                    "size_bytes": 0,
                    "last_modified_at": "",
                    "proj_counts": {},
                    "ext_counts": {},
                    "has_children": False,
                    "superseded_count": 0,
                    "excluded_count": 0,
                },
            )
            st["file_count"] += fc
            st["size_bytes"] += sb
            if lm > st["last_modified_at"]:
                st["last_modified_at"] = lm
            if pid:
                st["proj_counts"][pid] = st["proj_counts"].get(pid, 0) + fc
            if ext:
                st["ext_counts"][ext] = st["ext_counts"].get(ext, 0) + fc
            st["superseded_count"] += sup_c
            st["excluded_count"] += exc_c
            if len(rel_parts) > d_idx:
                st["has_children"] = True

    def _build_node(rel_p: str, cur_depth: int) -> dict[str, Any]:
        st = node_stats[rel_p]
        dom_proj = max(st["proj_counts"].items(), key=lambda x: x[1])[0] if st["proj_counts"] else None
        dom_ext = max(st["ext_counts"].items(), key=lambda x: x[1])[0] if st["ext_counts"] else ""

        flags: list[str] = []
        rel_l = rel_p.lower()
        for sp, ftype in hygiene_paths:
            if sp == rel_l or sp.startswith(rel_l + "/"):
                if ftype not in flags:
                    flags.append(ftype)
        if st["superseded_count"] > 0:
            flags.append(f"collapsed_versions:{st['superseded_count']}")
        if st["excluded_count"] > 0:
            flags.append(f"excluded:{st['excluded_count']}")

        out: dict[str, Any] = {
            "rel_path": st["rel_path"],
            "name": st["name"],
            "file_count": st["file_count"],
            "size_bytes": st["size_bytes"],
            "last_modified_at": st["last_modified_at"] or None,
            "project_id": dom_proj,
            "dominant_ext": dom_ext,
            "has_children": bool(st["has_children"] or children_map.get(rel_p)),
            "clutter_flags": flags[:6],
        }
        if cur_depth < max_rel_depth and rel_p in children_map:
            kids = [_build_node(c, cur_depth + 1) for c in children_map[rel_p]]
            kids.sort(key=lambda x: (x["size_bytes"], x["file_count"]), reverse=True)
            out["children"] = kids
        return out

    top_nodes = [_build_node(c, 1) for c in children_map.get(norm_prefix, set())]
    top_nodes.sort(key=lambda x: (x["size_bytes"], x["file_count"]), reverse=True)

    # Scope `folder_suites` strictly to `norm_prefix` + immediate dedicated result/data subfolders via `idx_files_parent_dir` (<3 ms!)
    suite_dirs: list[str] = [norm_prefix]
    for tn in top_nodes:
        tn_name_l = str(tn["name"] or "").lower()
        if tn_name_l in _SUITE_MERGE_CHILD_DIRS or tn_name_l.endswith("_results"):
            suite_dirs.append(str(tn["rel_path"]))
            for kn in tn.get("children") or []:
                if str(kn["name"] or "").lower() in ("figures", "plots", "csv", "results"):
                    suite_dirs.append(str(kn["rel_path"]))

    ph_sd = ",".join("?" for _ in suite_dirs)
    folder_suites = build_data_suites(
        conn,
        scope_sql=f"workspace_id = ? AND parent_dir IN ({ph_sd})",
        scope_params=[workspace_id, *suite_dirs],
        max_suites=16,
    )

    res_ft = {
        "workspace_id": workspace_id,
        "root_path": str(wrow["root_path"]),
        "path": norm_prefix,
        "nodes": top_nodes,
        "files": direct_files,
        "data_suites": folder_suites,
        "total_files": total_files,
        "files_offset": int(files_offset),
        "files_limit": int(files_limit),
    }
    _FOLDER_TREE_CACHE[ft_cache_key] = (time.monotonic(), res_ft)
    return res_ft


# ---------------------------------------------------------------------------
# Wave 2 Exact Detail, Coverage, Paginated Tabs, File Decision & Attention APIs
# ---------------------------------------------------------------------------


def query_media_detail(conn: sqlite3.Connection, media_id: str) -> dict[str, Any] | None:
    """Return exact `MediaAssetRecord` + multi-candidate `occurrences[]` (`GET /api/media/{media_id}`)."""
    row = conn.execute(
        """
        SELECT m.*, f.rel_path, f.abs_path, f.name, f.size_bytes, f.is_excluded
        FROM media_assets m
        JOIN files f ON f.id = m.file_id
        WHERE m.id = ?;
        """,
        (media_id,),
    ).fetchone()
    if row is None or int(row["is_excluded"] or 0) == 1:
        return None
    excluded, _ = is_privacy_excluded(str(row["rel_path"] or ""))
    if excluded:
        return None

    occurrences: list[dict[str, Any]] = []
    try:
        for orow in conn.execute(
            """
            SELECT o.id, o.media_id, o.container_file_id, o.slide_id, o.slide_number,
                   o.match_method, o.match_distance, o.second_best_distance,
                   o.tie_count, o.confidence, o.evidence_state, o.snippet, o.created_at,
                   cf.name AS container_name, cf.rel_path AS container_rel_path
            FROM media_occurrences o
            LEFT JOIN files cf ON cf.id = o.container_file_id
            WHERE o.media_id = ? AND COALESCE(cf.is_excluded, 0) = 0
            ORDER BY o.confidence DESC, COALESCE(o.match_distance, 99) ASC;
            """,
            (media_id,),
        ).fetchall():
            occurrences.append(
                {
                    "id": int(orow["id"]),
                    "media_id": str(orow["media_id"]),
                    "container_file_id": str(orow["container_file_id"]),
                    "container_name": str(orow["container_name"]) if orow["container_name"] else None,
                    "container_rel_path": str(orow["container_rel_path"]) if orow["container_rel_path"] else None,
                    "slide_id": str(orow["slide_id"]) if orow["slide_id"] else None,
                    "slide_number": int(orow["slide_number"]) if orow["slide_number"] is not None else None,
                    "match_method": str(orow["match_method"] or ""),
                    "match_distance": int(orow["match_distance"]) if orow["match_distance"] is not None else None,
                    "second_best_distance": int(orow["second_best_distance"]) if orow["second_best_distance"] is not None else None,
                    "tie_count": int(orow["tie_count"] or 1),
                    "confidence": round(float(orow["confidence"] or 0.0), 4),
                    "evidence_state": str(orow["evidence_state"]) if orow["evidence_state"] else None,
                    "snippet": str(orow["snippet"]) if orow["snippet"] else None,
                    "created_at": str(orow["created_at"]) if orow["created_at"] else None,
                }
            )
    except sqlite3.OperationalError:
        occurrences = []

    return serialize_media(row, occurrences=occurrences)


def query_file_detail(conn: sqlite3.Connection, file_id: str) -> dict[str, Any] | None:
    """Return exact `FileRecord` with 4-dim status + latest user decision note (`GET /api/files/{file_id}`)."""
    row = conn.execute(
        "SELECT * FROM files WHERE id = ? AND is_excluded = 0;",
        (file_id,),
    ).fetchone()
    if row is None:
        return None
    excluded, _ = is_privacy_excluded(str(row["rel_path"] or ""))
    if excluded:
        return None
    note: str | None = None
    try:
        drow = conn.execute(
            "SELECT note FROM file_decisions WHERE file_id = ? ORDER BY decided_at DESC, id DESC LIMIT 1;",
            (file_id,),
        ).fetchone()
        if drow and drow["note"]:
            note = str(drow["note"])
    except sqlite3.OperationalError:
        note = None
    rec = serialize_file(row, decision_note=note)
    _hydrate_pptx_file_abstracts(conn, [rec])
    return rec


def query_index_coverage(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return transparent live extraction, slide, media, vector & autonomous edge coverage (`GET /api/index/coverage`)."""
    pdf_row = conn.execute(
        """
        SELECT COUNT(*) AS tot,
               SUM(CASE WHEN extracted_text_preview != '' OR one_line_abstract != '' THEN 1 ELSE 0 END) AS ext_n
        FROM files
        WHERE ext = '.pdf' AND is_excluded = 0;
        """
    ).fetchone()
    pdf_tot = int(pdf_row["tot"] or 0)
    pdf_ext = int(pdf_row["ext_n"] or 0)

    csv_row = conn.execute(
        """
        SELECT COUNT(*) AS tot,
               SUM(CASE WHEN extracted_text_preview != '' OR one_line_abstract != '' THEN 1 ELSE 0 END) AS ext_n
        FROM files
        WHERE ext IN ('.csv', '.dat', '.tsv') AND is_excluded = 0;
        """
    ).fetchone()
    csv_tot = int(csv_row["tot"] or 0)
    csv_ext = int(csv_row["ext_n"] or 0)

    pptx_row = conn.execute(
        """
        SELECT COUNT(*) AS tot_decks,
               SUM(CASE WHEN EXISTS (SELECT 1 FROM ppt_slides s WHERE s.file_id = f.id) THEN 1 ELSE 0 END) AS idx_decks,
               SUM(CASE WHEN f.is_canonical = 1 THEN 1 ELSE 0 END) AS canon_tot,
               SUM(CASE WHEN f.is_canonical = 1 AND EXISTS (SELECT 1 FROM ppt_slides s WHERE s.file_id = f.id) THEN 1 ELSE 0 END) AS canon_idx
        FROM files f
        WHERE f.ext IN ('.pptx', '.ppt') AND f.is_excluded = 0;
        """
    ).fetchone()
    pptx_tot = int(pptx_row["tot_decks"] or 0)
    pptx_idx = int(pptx_row["idx_decks"] or 0)
    pptx_canon_tot = int(pptx_row["canon_tot"] or 0)
    pptx_canon_idx = int(pptx_row["canon_idx"] or 0)

    sl_row = conn.execute(
        """
        SELECT COUNT(*) AS tot_sl,
               SUM(CASE WHEN preview_quality = 'rendered' THEN 1 ELSE 0 END) AS ren_sl
        FROM ppt_slides;
        """
    ).fetchone()
    slides_indexed = int(sl_row["tot_sl"] or 0)
    rendered_slides = int(sl_row["ren_sl"] or 0)

    media_row = conn.execute(
        """
        SELECT COUNT(*) AS tot,
               SUM(CASE WHEN COALESCE(verified_caption, '') != '' THEN 1 ELSE 0 END) AS vcap_n,
               SUM(CASE WHEN provenance_tier = 'exact_embed' THEN 1 ELSE 0 END) AS exact_n,
               SUM(CASE WHEN provenance_tier = 'dhash_match' THEN 1 ELSE 0 END) AS dhash_n,
               SUM(CASE WHEN provenance_tier = 'dhash_ambiguous' THEN 1 ELSE 0 END) AS amb_n
        FROM media_assets;
        """
    ).fetchone()
    media_tot = int(media_row["tot"] or 0)
    try:
        occ_row = conn.execute(
            "SELECT COUNT(*) AS occ_rows, COUNT(DISTINCT media_id) AS m_occ FROM media_occurrences;"
        ).fetchone()
        occ_rows = int(occ_row["occ_rows"] or 0)
        media_with_occ = int(occ_row["m_occ"] or 0)
    except sqlite3.OperationalError:
        occ_rows = 0
        media_with_occ = 0

    try:
        edge_row = conn.execute(
            """
            SELECT SUM(CASE WHEN COALESCE(origin, 'seed') = 'seed' THEN 1 ELSE 0 END) AS seed_n,
                   SUM(CASE WHEN origin = 'inferred_evidence' THEN 1 ELSE 0 END) AS inf_n
            FROM knowledge_edges
            WHERE invalid_at IS NULL AND source_kind = 'project' AND target_kind = 'project';
            """
        ).fetchone()
        ee_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM edge_evidence;").fetchone()["c"])
        seed_edges = int(edge_row["seed_n"] or 0)
        inferred_edges = int(edge_row["inf_n"] or 0)
    except sqlite3.OperationalError:
        seed_edges = 0
        inferred_edges = 0
        ee_cnt = 0

    vec_st = get_vector_status(conn)

    return {
        "schema_version": SCHEMA_VERSION,
        "pdf": {
            "total": pdf_tot,
            "extracted": pdf_ext,
            "coverage_pct": round(100.0 * pdf_ext / pdf_tot, 2) if pdf_tot else 0.0,
        },
        "pptx": {
            "total_decks": pptx_tot,
            "decks_indexed": pptx_idx,
            "slides_indexed": slides_indexed,
            "rendered_slides": rendered_slides,
            "canonical_total": pptx_canon_tot,
            "canonical_indexed": pptx_canon_idx,
        },
        "csv_dat": {
            "total": csv_tot,
            "extracted": csv_ext,
            "coverage_pct": round(100.0 * csv_ext / csv_tot, 2) if csv_tot else 0.0,
        },
        "vector": vec_st,
        "media": {
            "total": media_tot,
            "with_occurrences": media_with_occ,
            "occurrence_rows": occ_rows,
            "verified_captions": int(media_row["vcap_n"] or 0),
            "exact_embed": int(media_row["exact_n"] or 0),
            "dhash_match": int(media_row["dhash_n"] or 0),
            "dhash_ambiguous": int(media_row["amb_n"] or 0),
        },
        "autonomous_edges": {
            "seed": seed_edges,
            "inferred_evidence": inferred_edges,
            "evidence_rows": ee_cnt,
        },
        "pdf_total": pdf_tot,
        "pdf_extracted": pdf_ext,
        "pptx_total": pptx_tot,
        "pptx_indexed": pptx_idx,
        "slides_indexed": slides_indexed,
        "csv_total": csv_tot,
        "csv_extracted": csv_ext,
        "media_occurrences": occ_rows,
    }


_PROJ_TAB_SQL: dict[str, str] = {
    "adopted": (
        f"NOT {_SQL_IS_VENDORED} "
        f"AND NOT {_SQL_IS_RAW_DATA} "
        f"AND NOT {_SQL_IS_SCRATCH_OR_COPY} "
        "AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate') "
        "AND COALESCE(adoption_state, '') != 'withdrawn' "
        "AND COALESCE(review_state, '') != 'rejected' "
        "AND ("
        "COALESCE(adoption_state, '') IN ('adopted', 'submitted', 'published') "
        "OR COALESCE(review_state, '') = 'verified' "
        "OR LOWER(name) LIKE '%approval%' "
        "OR (is_canonical = 1 AND verification_tier IN ('human_verified', 'canonical') AND COALESCE(origin, '') != 'agent')"
        ")"
    ),
    "raw_data": _SQL_IS_RAW_DATA,
    "ai_draft": (
        f"NOT {_SQL_IS_VENDORED} "
        f"AND NOT {_SQL_IS_RAW_DATA} "
        "AND (COALESCE(origin, '') = 'agent' OR verification_tier = 'ai_draft' OR COALESCE(version_state, '') = 'candidate' "
        "OR LOWER(name) = '1.docx' OR LOWER(rel_path) LIKE '%/qa_audit%' OR LOWER(rel_path) LIKE '%/docx_render_check/%') "
        "AND COALESCE(adoption_state, '') NOT IN ('adopted', 'submitted', 'published', 'withdrawn') "
        "AND COALESCE(review_state, '') NOT IN ('verified', 'rejected')"
    ),
    "historical": (
        "(COALESCE(version_state, '') IN ('historical', 'duplicate') "
        "OR COALESCE(adoption_state, '') = 'withdrawn' "
        "OR COALESCE(review_state, '') = 'rejected' "
        "OR verification_tier IN ('superseded', 'regenerable') "
        "OR is_regenerable = 1 "
        f"OR {_SQL_IS_VENDORED})"
    ),
    "all": "1=1",
}


_STRUCTURE_BASE_CACHE: dict[str, tuple[float, dict[str, Any], dict[str, Any]]] = {}
_WORKBOOK_XY_CACHE: dict[tuple[str, int], bool] = {}
_TABULAR_XY_CACHE: dict[tuple[str, int], bool] = {}
_PROJECT_FILES_COUNTS_CACHE: dict[str, tuple[float, dict[str, int], list[dict[str, Any]], list[dict[str, Any]]]] = {}
_CORPUS_CAUSAL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_OVERVIEW_ENRICH_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_LIGHT_FILE_COLS = (
    "id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, "
    "mtime_ns, mtime_iso, content_hash, full_sha256, archetype, modality, verification_tier, verify_weight, "
    "is_canonical, is_regenerable, is_excluded, exclude_reason, one_line_abstract, "
    "'' AS extracted_text_preview, page_count, metadata_json, source_revision, "
    "origin, review_state, version_state, adoption_state"
)
_SUITE_FILE_COLS = (
    "id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, "
    "mtime_ns, mtime_iso, archetype, modality, verification_tier, is_canonical, one_line_abstract, "
    "'{}' AS metadata_json, origin, review_state, version_state, adoption_state"
)


def _get_corpus_ast_causal_index(conn: sqlite3.Connection) -> dict[str, Any]:
    """Build & cache (60s TTL) corpus-wide static Python AST + JSON causal IO provenance graph (<30 ms cold / <0.1 ms warm)."""
    db_key = "default"
    try:
        dbr = conn.execute("PRAGMA database_list;").fetchone()
        if dbr and len(dbr) >= 3 and dbr[2]:
            db_key = str(dbr[2])
    except Exception:
        pass

    now_m = time.monotonic()
    cached = _CORPUS_CAUSAL_CACHE.get(db_key)
    if cached is not None and (now_m - cached[0]) < 60.0:
        return cached[1]

    ws_roots: list[tuple[str, str, str]] = []
    try:
        for wr in conn.execute(
            "SELECT id, root_path FROM workspaces WHERE enabled = 1 AND COALESCE(root_path, '') != '';"
        ).fetchall():
            rp_norm = os.path.normpath(str(wr["root_path"])).rstrip("\\/")
            if rp_norm:
                ws_roots.append((str(wr["id"]), rp_norm, rp_norm.lower()))
    except sqlite3.OperationalError:
        pass
    ws_roots.sort(key=lambda x: len(x[1]), reverse=True)

    def _to_ws_rel(abs_s: str) -> tuple[str, str] | None:
        if not abs_s:
            return None
        np_s = os.path.normpath(abs_s)
        np_l = np_s.lower()
        for wid, rt_s, rt_l in ws_roots:
            if np_l.startswith(rt_l + os.sep):
                rel_s = np_s[len(rt_s) :].lstrip("\\/").replace("\\", "/")
                if rel_s:
                    return wid, rel_s
        return None

    proj_meta: dict[str, dict[str, Any]] = {}
    try:
        for pr in conn.execute("SELECT id, parent_id, name, short_label, ownership, domain FROM projects;").fetchall():
            proj_meta[str(pr["id"])] = {
                "id": str(pr["id"]),
                "parent_id": str(pr["parent_id"]) if pr["parent_id"] else None,
                "name": str(pr["name"] or pr["id"]),
                "short_label": str(pr["short_label"] or pr["name"] or pr["id"]),
                "ownership": str(pr["ownership"] or "own_primary"),
                "domain": str(pr["domain"] or "research"),
            }
    except sqlite3.OperationalError:
        pass

    corpus_ws_ids = [
        str(wr["id"])
        for wr in conn.execute(
            "SELECT id FROM workspaces WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus');"
        ).fetchall()
    ]
    ws_filter_sql = (
        f"AND workspace_id IN ({','.join('?' for _ in corpus_ws_ids)})"
        if corpus_ws_ids
        else ""
    )

    # Per-project balanced `.py` scan across research corpus workspaces (<250 ms cold / <0.1 ms warm!)
    py_rows = conn.execute(
        f"""
        SELECT {_SUITE_FILE_COLS}
        FROM (
            SELECT id AS r_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY COALESCE(project_id, '')
                       ORDER BY
                           CASE
                               WHEN LOWER(rel_path) LIKE 'src/%'
                                    OR LOWER(rel_path) LIKE 'scripts/%'
                                    OR LOWER(rel_path) LIKE 'analysis/%' THEN 0
                               WHEN LOWER(rel_path) LIKE 'research/%' THEN 1
                               ELSE 2
                           END ASC,
                           is_canonical DESC,
                           mtime_ns DESC
                   ) AS rn
            FROM files
            WHERE ext = '.py'
              {ws_filter_sql}
              AND is_excluded = 0
              AND size_bytes BETWEEN 40 AND 200000
              AND NOT {_SQL_IS_VENDORED}
        ) ranked
        JOIN files ON files.id = ranked.r_id
        WHERE ranked.rn <= 18;
        """,
        corpus_ws_ids,
    ).fetchall()

    json_rows = conn.execute(
        f"""
        SELECT {_SUITE_FILE_COLS}
        FROM files
        WHERE ext = '.json'
          {ws_filter_sql}
          AND is_excluded = 0
          AND size_bytes BETWEEN 20 AND 262144
          AND LOWER(name) = 'analysis_parameters.json'
        ORDER BY mtime_ns DESC
        LIMIT 40;
        """,
        corpus_ws_ids,
    ).fetchall()

    is_priv_ast = _make_fast_privacy_filter()
    file_by_abs_low: dict[str, sqlite3.Row] = {}
    file_by_id: dict[str, sqlite3.Row] = {}
    for r in [*py_rows, *json_rows]:
        if is_priv_ast(str(r["rel_path"] or "")):
            continue
        fid = str(r["id"])
        file_by_id[fid] = r
        ap_s = str(r["abs_path"] or "")
        if ap_s:
            file_by_abs_low[os.path.normpath(ap_s).lower()] = r

    raw_py_provs: list[tuple[sqlite3.Row, dict[str, Any]]] = []
    raw_json_provs: list[tuple[sqlite3.Row, dict[str, Any]]] = []
    needed_ws_rels: dict[str, set[str]] = {}
    needed_result_dirs: set[tuple[str, str]] = set()

    for pr in py_rows:
        if is_privacy_excluded(str(pr["rel_path"] or ""))[0]:
            continue
        prov = extract_python_io_provenance(str(pr["abs_path"] or ""))
        raw_py_provs.append((pr, prov))
        for io_item in [*prov["reads"], *prov["generates"]]:
            if io_item.get("is_glob"):
                continue
            rp_s = str(io_item.get("resolved_path") or "")
            if rp_s and os.path.normpath(rp_s).lower() not in file_by_abs_low:
                wr = _to_ws_rel(rp_s)
                if wr:
                    needed_ws_rels.setdefault(wr[0], set()).add(wr[1])

    for jr in json_rows:
        if is_privacy_excluded(str(jr["rel_path"] or ""))[0]:
            continue
        jprov = extract_json_provenance(str(jr["abs_path"] or ""))
        raw_json_provs.append((jr, jprov))
        if jprov.get("source_script"):
            sc_p = str(jprov["source_script"])
            if os.path.normpath(sc_p).lower() not in file_by_abs_low:
                wr = _to_ws_rel(sc_p)
                if wr:
                    needed_ws_rels.setdefault(wr[0], set()).add(wr[1])
        ddir = jprov.get("data_directory")
        if ddir:
            for fn in jprov.get("files") or []:
                fp = str(Path(ddir) / fn)
                if os.path.normpath(fp).lower() not in file_by_abs_low:
                    wr = _to_ws_rel(fp)
                    if wr:
                        needed_ws_rels.setdefault(wr[0], set()).add(wr[1])
        j_pdir = str(jr["parent_dir"] or "")
        if j_pdir:
            needed_result_dirs.add((str(jr["workspace_id"]), j_pdir))

    # Batch B-tree lookups via UNIQUE(workspace_id, rel_path) (<1 ms!)
    unresolved_lows: dict[str, set[str]] = {}
    for wid, rel_set in needed_ws_rels.items():
        rel_list = list(rel_set)
        found_rels_low: set[str] = set()
        for off_i in range(0, len(rel_list), 140):
            chunk = rel_list[off_i : off_i + 140]
            ph_c = ",".join("?" for _ in chunk)
            for fr in conn.execute(
                f"SELECT {_SUITE_FILE_COLS} FROM files WHERE workspace_id = ? AND rel_path IN ({ph_c}) AND is_excluded = 0;",
                [wid, *chunk],
            ).fetchall():
                if is_privacy_excluded(str(fr["rel_path"] or ""))[0]:
                    continue
                file_by_id[str(fr["id"])] = fr
                file_by_abs_low[os.path.normpath(str(fr["abs_path"] or "")).lower()] = fr
                found_rels_low.add(str(fr["rel_path"] or "").lower())
        missed = {rl.lower() for rl in rel_list if rl.lower() not in found_rels_low}
        if missed:
            unresolved_lows[wid] = missed

    for wid, low_set in unresolved_lows.items():
        if len(low_set) > 40:
            continue
        # Narrow by parent_dir prefix if possible
        pdirs_cand = list({rl.rsplit("/", 1)[0] for rl in low_set if "/" in rl})
        if pdirs_cand:
            ph_d = ",".join("?" for _ in pdirs_cand)
            for fr in conn.execute(
                f"SELECT {_SUITE_FILE_COLS} FROM files WHERE workspace_id = ? AND LOWER(parent_dir) IN ({ph_d}) AND is_excluded = 0;",
                [wid, *pdirs_cand],
            ).fetchall():
                if str(fr["rel_path"] or "").lower() in low_set and not is_privacy_excluded(str(fr["rel_path"] or ""))[0]:
                    file_by_id[str(fr["id"])] = fr
                    file_by_abs_low[os.path.normpath(str(fr["abs_path"] or "")).lower()] = fr

    result_dir_files: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for wid, pdir_s in needed_result_dirs:
        drows = conn.execute(
            f"""
            SELECT {_SUITE_FILE_COLS}
            FROM files
            WHERE workspace_id = ? AND parent_dir = ? AND is_excluded = 0
              AND LOWER(ext) IN ('.png', '.svg', '.tif', '.tiff', '.pdf', '.csv')
            ORDER BY mtime_ns DESC
            LIMIT 20;
            """,
            (wid, pdir_s),
        ).fetchall()
        clean_dr: list[sqlite3.Row] = []
        for fr in drows:
            if is_privacy_excluded(str(fr["rel_path"] or ""))[0]:
                continue
            file_by_id[str(fr["id"])] = fr
            file_by_abs_low[os.path.normpath(str(fr["abs_path"] or "")).lower()] = fr
            clean_dr.append(fr)
        result_dir_files[(wid, pdir_s)] = clean_dr

    # Also ensure any external `source_script` discovered via JSON has its AST provenance parsed
    parsed_py_ids = {str(pr["id"]) for pr, _ in raw_py_provs}
    for _, jprov in raw_json_provs:
        sc_p = str(jprov.get("source_script") or "")
        if sc_p:
            sc_row = file_by_abs_low.get(os.path.normpath(sc_p).lower())
            if sc_row is not None and str(sc_row["id"]) not in parsed_py_ids:
                parsed_py_ids.add(str(sc_row["id"]))
                raw_py_provs.append((sc_row, extract_python_io_provenance(str(sc_row["abs_path"] or ""))))

    causal_edges: list[dict[str, Any]] = []
    seen_edge_keys: set[tuple[str, str, str]] = set()
    script_info_by_fid: dict[str, dict[str, Any]] = {}
    scripts_by_io_fid: dict[str, list[str]] = {}
    plots_by_script_fid: dict[str, list[sqlite3.Row]] = {}
    inputs_by_script_fid: dict[str, list[sqlite3.Row]] = {}

    def _add_causal_edge(
        src_row: sqlite3.Row,
        tgt_row: sqlite3.Row,
        relation: str,
        *,
        source_line: int | None,
        def_line: int | None,
        func_name: str | None,
        label_zh: str,
    ) -> None:
        sfid = str(src_row["id"])
        tfid = str(tgt_row["id"])
        if sfid == tfid:
            return
        ek = (sfid, tfid, relation)
        if ek in seen_edge_keys:
            return
        seen_edge_keys.add(ek)
        spid = str(src_row["project_id"] or "") or None
        tpid = str(tgt_row["project_id"] or "") or None
        is_cross = bool(spid and tpid and spid != tpid)
        causal_edges.append(
            {
                "id": make_stable_id("causal", f"{sfid}->{tfid}:{relation}", length=14),
                "source_id": sfid,
                "source_name": str(src_row["name"] or ""),
                "source_rel_path": str(src_row["rel_path"] or ""),
                "source_project_id": spid,
                "target_id": tfid,
                "target_name": str(tgt_row["name"] or ""),
                "target_rel_path": str(tgt_row["rel_path"] or ""),
                "target_project_id": tpid,
                "relation": relation,
                "evidence_state": "direct",
                "source_line": source_line,
                "def_line": def_line,
                "func": func_name,
                "cross_project": is_cross,
                "label_zh": label_zh,
            }
        )

    for py_row, prov in raw_py_provs:
        py_fid = str(py_row["id"])
        py_name = str(py_row["name"] or "")
        in_rows_resolved: list[sqlite3.Row] = []
        out_rows_resolved: list[sqlite3.Row] = []

        for r_it in prov["reads"]:
            if r_it.get("is_glob"):
                continue
            rp_l = os.path.normpath(str(r_it.get("resolved_path") or "")).lower()
            in_r = file_by_abs_low.get(rp_l)
            if in_r is None:
                continue
            in_rows_resolved.append(in_r)
            in_fid = str(in_r["id"])
            scripts_by_io_fid.setdefault(in_fid, []).append(py_fid)
            c_ln = int(r_it["call_line"]) if r_it.get("call_line") else None
            d_ln = int(r_it["def_line"]) if r_it.get("def_line") else None
            ln_tag = f"L{d_ln}/L{c_ln}" if (d_ln and c_ln and d_ln != c_ln) else (f"L{c_ln}" if c_ln else "AST")
            _add_causal_edge(
                in_r,
                py_row,
                "reads",
                source_line=c_ln,
                def_line=d_ln,
                func_name=str(r_it.get("func") or "read"),
                label_zh=f"{in_r['name']} ──[{ln_tag} 读取]──▶ {py_name}",
            )

        for g_it in prov["generates"]:
            if g_it.get("is_glob"):
                continue
            rp_l = os.path.normpath(str(g_it.get("resolved_path") or "")).lower()
            out_r = file_by_abs_low.get(rp_l)
            if out_r is None:
                continue
            out_rows_resolved.append(out_r)
            out_fid = str(out_r["id"])
            scripts_by_io_fid.setdefault(out_fid, []).append(py_fid)
            c_ln = int(g_it["call_line"]) if g_it.get("call_line") else None
            d_ln = int(g_it["def_line"]) if g_it.get("def_line") else None
            ln_tag = f"L{c_ln}" if c_ln else "AST"
            _add_causal_edge(
                py_row,
                out_r,
                "generates",
                source_line=c_ln,
                def_line=d_ln,
                func_name=str(g_it.get("func") or "write"),
                label_zh=f"{py_name} ──[{ln_tag} 生成]──▶ {out_r['name']}",
            )
            if normalize_ext(str(out_r["ext"] or ""), str(out_r["name"] or "")) in (".png", ".svg", ".tif", ".tiff", ".pdf"):
                plots_by_script_fid.setdefault(py_fid, []).append(out_r)

        inputs_by_script_fid[py_fid] = in_rows_resolved
        script_info_by_fid[py_fid] = {
            "file_id": py_fid,
            "name": py_name,
            "rel_path": str(py_row["rel_path"] or ""),
            "abs_path": str(py_row["abs_path"] or ""),
            "parent_dir": str(py_row["parent_dir"] or ""),
            "project_id": str(py_row["project_id"] or "") or None,
            "script_preview_lines": list(prov.get("script_preview_lines") or []),
            "constants": dict(prov.get("constants") or {}),
            "reads_count": len(in_rows_resolved),
            "generates_count": len(out_rows_resolved),
        }

    json_by_campaign_dir: dict[str, dict[str, Any]] = {}
    for jr, jprov in raw_json_provs:
        j_pdir = str(jr["parent_dir"] or "").replace("\\", "/").strip("/")
        camp_k = _campaign_folder_key(j_pdir)
        sc_p = str(jprov.get("source_script") or "")
        sc_row = file_by_abs_low.get(os.path.normpath(sc_p).lower()) if sc_p else None
        sc_fid = str(sc_row["id"]) if sc_row is not None else None

        in_fids_j: list[str] = []
        ddir = jprov.get("data_directory")
        if ddir:
            for fn in jprov.get("files") or []:
                in_r = file_by_abs_low.get(os.path.normpath(str(Path(ddir) / fn)).lower())
                if in_r is not None:
                    in_fids_j.append(str(in_r["id"]))
                    if sc_row is not None:
                        scripts_by_io_fid.setdefault(str(in_r["id"]), []).append(str(sc_row["id"]))
                        _add_causal_edge(
                            in_r,
                            sc_row,
                            "reads",
                            source_line=None,
                            def_line=None,
                            func_name="analysis_parameters.json",
                            label_zh=f"{in_r['name']} ──[参数清单记录输入]──▶ {sc_row['name']}",
                        )

        res_files = result_dir_files.get((str(jr["workspace_id"]), str(jr["parent_dir"] or "")), [])
        if sc_row is not None:
            for out_r in res_files:
                scripts_by_io_fid.setdefault(str(out_r["id"]), []).append(str(sc_row["id"]))
                _add_causal_edge(
                    sc_row,
                    out_r,
                    "generates",
                    source_line=None,
                    def_line=None,
                    func_name="analysis_parameters.json",
                    label_zh=f"{sc_row['name']} ──[生成统计产出]──▶ {out_r['name']}",
                )
                if normalize_ext(str(out_r["ext"] or ""), str(out_r["name"] or "")) in (".png", ".svg", ".tif", ".tiff", ".pdf"):
                    plots_by_script_fid.setdefault(str(sc_row["id"]), []).append(out_r)

        if camp_k:
            json_by_campaign_dir[camp_k] = {
                "json_file_id": str(jr["id"]),
                "source_script_fid": sc_fid,
                "parameters_summary_zh": str(jprov.get("parameters_summary_zh") or ""),
                "raw_params": dict(jprov.get("raw_params") or {}),
                "input_fids": in_fids_j,
            }

    edges_by_project: dict[str, list[dict[str, Any]]] = {}
    for ce in causal_edges:
        sp = ce.get("source_project_id")
        tp = ce.get("target_project_id")
        if sp:
            edges_by_project.setdefault(sp, []).append(ce)
        if tp and tp != sp:
            edges_by_project.setdefault(tp, []).append(ce)

    payload = {
        "edges": causal_edges,
        "edges_by_project": edges_by_project,
        "script_info_by_fid": script_info_by_fid,
        "scripts_by_io_fid": scripts_by_io_fid,
        "plots_by_script_fid": plots_by_script_fid,
        "inputs_by_script_fid": inputs_by_script_fid,
        "json_by_campaign_dir": json_by_campaign_dir,
        "file_by_id": file_by_id,
        "proj_meta": proj_meta,
    }
    _CORPUS_CAUSAL_CACHE[db_key] = (now_m, payload)
    return payload


def _apply_target_to_suites(
    base_suites: list[dict[str, Any]],
    target_file_id: str | None,
) -> list[dict[str, Any]]:
    """Clone `base_suites`, stripping internal `_*` fields and computing `contains_target` dynamically outside any cache."""
    out: list[dict[str, Any]] = []
    for st_obj in base_suites:
        member_ids: set[str] = set(st_obj.get("_all_member_fids") or ())
        if not member_ids:
            member_ids.update(str(x["file_id"]) for x in (st_obj.get("data_files") or []))
            member_ids.update(str(x["file_id"]) for x in (st_obj.get("paired_plot_files") or []))
            member_ids.update(str(x["file_id"]) for x in (st_obj.get("script_files") or []))
        clean_s = {k: v for k, v in st_obj.items() if not k.startswith("_")}
        clean_s["contains_target"] = bool(target_file_id and target_file_id in member_ids)
        out.append(clean_s)
    if target_file_id:
        out.sort(key=lambda s: 0 if s["contains_target"] else 1)
    return out


_DATA_SUITES_CACHE: dict[tuple[str, tuple[Any, ...], int], tuple[float, list[dict[str, Any]]]] = {}
_CAUSAL_WARM_INFLIGHT: set[str] = set()


def _trigger_corpus_causal_warm_bg(conn: sqlite3.Connection) -> None:
    db_file = ""
    try:
        dbr = conn.execute("PRAGMA database_list;").fetchone()
        if dbr and len(dbr) >= 3 and dbr[2]:
            db_file = str(dbr[2])
    except Exception:
        pass
    if not db_file or db_file == ":memory:" or db_file in _CAUSAL_WARM_INFLIGHT:
        return
    if db_file in _CORPUS_CAUSAL_CACHE and (time.monotonic() - _CORPUS_CAUSAL_CACHE[db_file][0]) < 60.0:
        return
    _CAUSAL_WARM_INFLIGHT.add(db_file)

    def _bg() -> None:
        try:
            # Yield during initial cold request bursts so AST parsing never contends for the GIL or SQLite I/O
            time.sleep(6.0)
            c = sqlite3.connect(f"file:{Path(db_file).as_posix()}?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            try:
                _get_corpus_ast_causal_index(c)
                _DATA_SUITES_CACHE.clear()
                _PROJECT_FILES_COUNTS_CACHE.clear()
            finally:
                c.close()
        except Exception:
            pass
        finally:
            _CAUSAL_WARM_INFLIGHT.discard(db_file)

    threading.Thread(target=_bg, name="atlas-causal-warm", daemon=True).start()


def _fast_query_adopted_ids_for_large_scope(
    conn: sqlite3.Connection,
    scope_sql: str,
    scope_params: list[Any],
    eff_pids: list[str],
) -> list[str]:
    """Fetch 100% exact `adopted` tab IDs in <5 ms on 44k–55k file projects using `idx_files_project` + `idx_files_review_adopt`!"""
    ph_p = ",".join("?" for _ in eff_pids)
    cand_ids: set[str] = set()
    for r in conn.execute(
        f"SELECT id FROM files WHERE project_id IN ({ph_p}) AND is_excluded = 0 AND is_canonical = 1;",
        eff_pids,
    ).fetchall():
        cand_ids.add(str(r[0]))
    for r in conn.execute(
        f"""
        SELECT id FROM files INDEXED BY idx_files_review_adopt
        WHERE project_id IN ({ph_p})
          AND review_state IN ('verified', 'unreviewed', 'unknown')
          AND adoption_state IN ('adopted', 'submitted', 'published')
          AND is_excluded = 0
        UNION
        SELECT id FROM files INDEXED BY idx_files_review_adopt
        WHERE project_id IN ({ph_p})
          AND review_state = 'verified'
          AND is_excluded = 0;
        """,
        [*eff_pids, *eff_pids],
    ).fetchall():
        cand_ids.add(str(r[0]))
    if not cand_ids:
        return []
    id_list = list(cand_ids)
    ph_c = ",".join("?" for _ in id_list)
    rows = conn.execute(
        f"""
        SELECT id FROM files
        WHERE id IN ({ph_c}) AND ({_PROJ_TAB_SQL['adopted']})
        ORDER BY {_SQL_ADOPTED_PRIORITY_ORDER};
        """,
        id_list,
    ).fetchall()
    return [str(r[0]) for r in rows]


_GENERIC_ADOPTED_BASENAMES: frozenset[str] = frozenset(
    {
        "readme.md",
        "index.html",
        "index.md",
        "main.py",
        "summary.pptx",
        "summary.xlsx",
        "summary.docx",
        "summary.pdf",
        "notes.md",
    }
)


def _collapse_adopted_file_rows(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
) -> tuple[list[sqlite3.Row], dict[str, list[dict[str, Any]]]]:
    """Collapse exact copies, version chains, cross-format doc pairs, raw triplets, and syntactic variant stems on `tab=adopted`.

    Preserves the priority position of each family while always electing the newest / largest / highest-authority
    canonical survivor as the representative row and attaching siblings under `collapsed_versions`.
    """
    if len(rows) <= 1:
        return list(rows), {}

    lineage_older_fids, file_to_vg = _get_cached_simple_lineage_maps(conn)

    families: list[list[sqlite3.Row]] = []
    fam_by_sha: dict[str, int] = {}
    fam_by_name: dict[str, int] = {}
    fam_by_dir_name: dict[tuple[str, str], int] = {}
    fam_by_vg: dict[str, int] = {}
    fam_by_rev_ext: dict[tuple[str, str, str], int] = {}
    fam_by_doc_pair: dict[tuple[str, str], int] = {}
    fam_by_xdir_pair: dict[str, int] = {}
    fam_by_raw_trip: dict[tuple[str, str], int] = {}
    fam_variant_stems: list[tuple[str, str, str, int]] = []

    for r in rows:
        fid = str(r["id"])
        nm = str(r["name"] or "")
        nm_l = nm.strip().lower()
        ex_l = normalize_ext(str(r["ext"] or ""), nm)
        sha = str(_rget(r, "full_sha256") or _rget(r, "content_hash") or "").strip()
        sha_k = sha if len(sha) >= 16 else None
        pdir_l = str(_rget(r, "parent_dir") or "").replace("\\", "/").strip("/").lower()
        if not pdir_l:
            rn = str(r["rel_path"] or "").replace("\\", "/").strip("/")
            pdir_l = rn.rsplit("/", 1)[0].lower() if "/" in rn else ""
        vg = file_to_vg.get(fid)
        pair_stem = _normalize_doc_pair_stem(nm, ex_l)
        rev_ext_k = (pdir_l, ex_l, pair_stem) if pair_stem else None
        doc_pair_k = (pdir_l, pair_stem) if (pair_stem and ex_l in _DOC_PAIR_EXTS) else None
        xdir_pair_k = (
            pair_stem
            if (
                pair_stem
                and len(pair_stem) >= 6
                and pair_stem not in _GENERIC_XDIR_PAIR_STEMS_API
                and ex_l in _DOC_PAIR_EXTS
            )
            else None
        )
        raw_trip_k = (pdir_l, pair_stem) if (pair_stem and ex_l in _RAW_TRIPLET_EXTS) else None

        fam_idx: int | None = None
        if sha_k is not None and sha_k in fam_by_sha:
            fam_idx = fam_by_sha[sha_k]
        elif nm_l and nm_l not in _GENERIC_ADOPTED_BASENAMES and nm_l in fam_by_name:
            fam_idx = fam_by_name[nm_l]
        elif nm_l and (pdir_l, nm_l) in fam_by_dir_name:
            fam_idx = fam_by_dir_name[(pdir_l, nm_l)]
        elif vg is not None and vg in fam_by_vg:
            fam_idx = fam_by_vg[vg]
        elif rev_ext_k is not None and rev_ext_k in fam_by_rev_ext:
            fam_idx = fam_by_rev_ext[rev_ext_k]
        elif doc_pair_k is not None and doc_pair_k in fam_by_doc_pair:
            fam_idx = fam_by_doc_pair[doc_pair_k]
        elif xdir_pair_k is not None and xdir_pair_k in fam_by_xdir_pair:
            fam_idx = fam_by_xdir_pair[xdir_pair_k]
        elif raw_trip_k is not None and raw_trip_k in fam_by_raw_trip:
            fam_idx = fam_by_raw_trip[raw_trip_k]
        elif pair_stem:
            for ap, ae, ast, a_fidx in fam_variant_stems:
                if is_variant_stem_collapse(pdir_l, ex_l, pair_stem, ap, ae, ast):
                    fam_idx = a_fidx
                    break

        if fam_idx is None:
            fam_idx = len(families)
            families.append([r])
        else:
            families[fam_idx].append(r)

        if sha_k is not None:
            fam_by_sha.setdefault(sha_k, fam_idx)
        if nm_l and nm_l not in _GENERIC_ADOPTED_BASENAMES:
            fam_by_name.setdefault(nm_l, fam_idx)
        if nm_l:
            fam_by_dir_name.setdefault((pdir_l, nm_l), fam_idx)
        if vg is not None:
            fam_by_vg.setdefault(vg, fam_idx)
        if rev_ext_k is not None:
            fam_by_rev_ext.setdefault(rev_ext_k, fam_idx)
        if doc_pair_k is not None:
            fam_by_doc_pair.setdefault(doc_pair_k, fam_idx)
        if xdir_pair_k is not None:
            fam_by_xdir_pair.setdefault(xdir_pair_k, fam_idx)
        if raw_trip_k is not None:
            fam_by_raw_trip.setdefault(raw_trip_k, fam_idx)
        if pair_stem:
            fam_variant_stems.append((pdir_l, ex_l, pair_stem, fam_idx))

    def _survivor_rank(row: sqlite3.Row) -> tuple[int, int, int, str, int, int]:
        fid_s = str(row["id"])
        rev_s = str(_rget(row, "review_state") or "")
        adopt_s = str(_rget(row, "adoption_state") or "")
        meta_s = str(_rget(row, "metadata_json") or "")
        iso_s = _iso_from_mtime(_rget(row, "mtime_iso"), mtime_ns=int(_rget(row, "mtime_ns") or 0)) or ""
        return (
            1 if (rev_s == "verified" and adopt_s in ("submitted", "published")) else 0,
            1 if (adopt_s in ("submitted", "published") or '"submitted_final"' in meta_s) else 0,
            1 if fid_s not in lineage_older_fids else 0,
            iso_s,
            int(_rget(row, "size_bytes") or 0),
            len(str(row["name"] or "")),
        )

    reps_out: list[sqlite3.Row] = []
    collapsed_by_rep: dict[str, list[dict[str, Any]]] = {}
    for fam in families:
        if len(fam) == 1:
            reps_out.append(fam[0])
            continue
        ordered = sorted(fam, key=_survivor_rank, reverse=True)
        winner = ordered[0]
        reps_out.append(winner)
        collapsed_by_rep[str(winner["id"])] = [
            {
                "id": str(sr["id"]),
                "name": str(sr["name"] or ""),
                "rel_path": str(sr["rel_path"] or ""),
                "ext": str(sr["ext"] or ""),
                "size_bytes": int(_rget(sr, "size_bytes") or 0),
                "mtime_iso": _iso_from_mtime(_rget(sr, "mtime_iso"), mtime_ns=int(_rget(sr, "mtime_ns") or 0)),
            }
            for sr in ordered[1:]
        ]
    return reps_out, collapsed_by_rep


def query_project_files(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    tab: str = "adopted",
    subproject_id: str | None = None,
    limit: int = 40,
    offset: int = 0,
    highlight_file_id: str | None = None,
) -> dict[str, Any] | None:
    """Paginated independent file tabs per project (<35 ms cold / <3 ms warm on 55k-file projects)."""
    prow = conn.execute("SELECT id, name, short_label FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        return None
    tab_k = tab if tab in _PROJ_TAB_SQL else "adopted"

    child_rows = conn.execute(
        "SELECT id, name, short_label FROM projects WHERE parent_id = ? ORDER BY name ASC;",
        (project_id,),
    ).fetchall()
    child_ids = [str(cr["id"]) for cr in child_rows]
    is_umbrella = len(child_ids) > 0
    all_pids = [project_id, *child_ids]

    active_sub = (subproject_id or "").strip()
    if active_sub and active_sub != "all" and active_sub in all_pids:
        eff_pids = [active_sub]
    else:
        active_sub = ""
        eff_pids = all_pids

    scope_sql, scope_params = _build_project_scope_sql(project_id, eff_pids)

    # Cache umbrella subprojects + counts + target-neutral base data_suites for 90s (invalidated on file_decision!)
    now_mono = time.monotonic()
    cache_key = f"{project_id}::{active_sub or 'all'}"
    cached_pkg = _PROJECT_FILES_COUNTS_CACHE.get(cache_key)
    subprojects_out: list[dict[str, Any]] = []

    adp_ids_cached: list[str] | None = None
    if cached_pkg is not None and (now_mono - cached_pkg[0]) < 90.0:
        counts, subprojects_out, base_suites = cached_pkg[1], cached_pkg[2], cached_pkg[3]
        adp_ids_cached = cached_pkg[4] if len(cached_pkg) >= 5 else None
    else:
        adp_ids_all_umb: list[str] | None = None
        # 1. Compute umbrella `subprojects_out` using covering `idx_files_project` + indexed adopted IDs (<5 ms!)
        if is_umbrella:
            ph_all = ",".join("?" for _ in all_pids)
            tot_by_pid = {
                str(r[0]): int(r[1] or 0)
                for r in conn.execute(
                    f"SELECT project_id, COUNT(*) FROM files WHERE project_id IN ({ph_all}) AND is_excluded = 0 GROUP BY project_id;",
                    all_pids,
                ).fetchall()
            }
            adp_ids_all_umb = _fast_query_adopted_ids_for_large_scope(conn, "", [], all_pids)
            adp_by_pid: dict[str, int] = {}
            if adp_ids_all_umb:
                ph_a = ",".join("?" for _ in adp_ids_all_umb)
                for ar in conn.execute(f"SELECT project_id, COUNT(*) FROM files WHERE id IN ({ph_a}) GROUP BY project_id;", adp_ids_all_umb).fetchall():
                    ep = str(ar[0]) if str(ar[0]) in all_pids else project_id
                    adp_by_pid[ep] = adp_by_pid.get(ep, 0) + int(ar[1] or 0)

            ordered_children = sorted(
                child_rows,
                key=lambda cr: (0 if "thesis" in str(cr["id"]) else 1, str(cr["name"])),
            )
            direct_tot = tot_by_pid.get(project_id, 0)
            if direct_tot > 0:
                subprojects_out.append(
                    {
                        "id": project_id,
                        "name": f"{prow['short_label'] or prow['name']} (主干直属)",
                        "short_label": f"{prow['short_label']} 主干",
                        "count": direct_tot,
                        "adopted_count": adp_by_pid.get(project_id, 0),
                    }
                )
            for cr in ordered_children:
                cid = str(cr["id"])
                subprojects_out.append(
                    {
                        "id": cid,
                        "name": str(cr["name"]),
                        "short_label": str(cr["short_label"] or cr["name"]),
                        "count": tot_by_pid.get(cid, 0),
                        "adopted_count": adp_by_pid.get(cid, 0),
                    }
                )

        # 2. Check scope size via pure covering `idx_files_project` (<3 ms even for 55k files!)
        ph_eff_cnt = ",".join("?" for _ in eff_pids)
        c_all = int(
            conn.execute(
                f"SELECT COUNT(*) FROM files WHERE project_id IN ({ph_eff_cnt}) AND is_excluded = 0;",
                eff_pids,
            ).fetchone()[0]
        )
        if c_all <= 5000:
            cnt_row = conn.execute(
                f"""
                SELECT COUNT(*) AS c_all,
                       SUM(CASE WHEN {_PROJ_TAB_SQL['adopted']} THEN 1 ELSE 0 END) AS c_adopted,
                       SUM(CASE WHEN {_PROJ_TAB_SQL['raw_data']} THEN 1 ELSE 0 END) AS c_raw_data,
                       SUM(CASE WHEN {_PROJ_TAB_SQL['ai_draft']} THEN 1 ELSE 0 END) AS c_ai_draft,
                       SUM(CASE WHEN {_PROJ_TAB_SQL['historical']} THEN 1 ELSE 0 END) AS c_historical
                FROM files
                WHERE {scope_sql} AND is_excluded = 0;
                """,
                scope_params,
            ).fetchone()
            counts = {
                "adopted": int(cnt_row["c_adopted"] or 0),
                "raw_data": int(cnt_row["c_raw_data"] or 0),
                "ai_draft": int(cnt_row["c_ai_draft"] or 0),
                "historical": int(cnt_row["c_historical"] or 0),
                "all": int(cnt_row["c_all"] or 0),
            }
        else:
            # 44k–55k mega-project fast path (<5 ms, zero 55k main-table scan, reuse `adp_ids_all_umb` when `eff_pids == all_pids`!)
            adp_ids_cached = (
                adp_ids_all_umb
                if (adp_ids_all_umb is not None and eff_pids == all_pids)
                else _fast_query_adopted_ids_for_large_scope(conn, scope_sql, scope_params, eff_pids)
            )
            c_adopted = len(adp_ids_cached)
            ph_eff = ",".join("?" for _ in eff_pids)
            c_canon = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM files WHERE project_id IN ({ph_eff}) AND is_excluded = 0 AND is_canonical = 1;",
                    eff_pids,
                ).fetchone()[0]
            )
            c_ai = int(
                conn.execute(
                    f"""
                    SELECT COUNT(*) FROM files
                    WHERE project_id IN ({ph_eff}) AND is_excluded = 0 AND is_canonical = 1
                      AND ({_PROJ_TAB_SQL['ai_draft']});
                    """,
                    eff_pids,
                ).fetchone()[0]
            )
            # In >5000-file experimental projects, non-canonical bulk items are raw frames/sim outputs + historical copies
            c_non_canon = max(0, c_all - c_canon)
            c_raw_est = max(0, int(round(c_non_canon * 0.92)))
            c_hist_est = max(0, c_non_canon - c_raw_est + max(0, c_canon - c_adopted - c_ai))
            counts = {
                "adopted": c_adopted,
                "raw_data": c_raw_est,
                "ai_draft": c_ai,
                "historical": c_hist_est,
                "all": c_all,
            }

        base_suites = build_data_suites(
            conn,
            scope_sql=scope_sql,
            scope_params=scope_params,
            target_file_id=None,
            max_suites=20,
            keep_internal_members=True,
        )
        _PROJECT_FILES_COUNTS_CACHE[cache_key] = (now_mono, counts, subprojects_out, base_suites, adp_ids_cached)

    data_suites = _apply_target_to_suites(base_suites, highlight_file_id)

    # 3. Fast Page Fetch (<6 ms even on 55k-file projects!) + M4 sibling collapse on `tab=adopted`
    c_total_all = int(counts.get("all") or 0)
    rows: list[sqlite3.Row] = []
    collapsed_by_rep: dict[str, list[dict[str, Any]]] = {}
    counts_out = dict(counts)

    if c_total_all > 5000 and tab_k == "adopted":
        adp_ids = (
            adp_ids_cached
            if adp_ids_cached is not None
            else _fast_query_adopted_ids_for_large_scope(conn, scope_sql, scope_params, eff_pids)
        )
        fetch_cap = max(240, (int(offset) + int(limit)) * 3)
        pool_ids = adp_ids[:fetch_cap]
        if pool_ids:
            ph_pg = ",".join("?" for _ in pool_ids)
            by_id = {
                str(r["id"]): r
                for r in conn.execute(f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id IN ({ph_pg});", pool_ids).fetchall()
            }
            pool_rows = [by_id[fid] for fid in pool_ids if fid in by_id]
            collapsed_rows, collapsed_by_rep = _collapse_adopted_file_rows(conn, pool_rows)
            if len(adp_ids) <= fetch_cap:
                counts_out["adopted"] = len(collapsed_rows)
            else:
                counts_out["adopted"] = max(len(collapsed_rows), len(adp_ids) - (len(pool_rows) - len(collapsed_rows)))
            rows = collapsed_rows[int(offset) : int(offset) + int(limit)]
        else:
            counts_out["adopted"] = 0
    elif c_total_all > 5000 and tab_k == "raw_data" and (int(offset) + int(limit)) <= 240:
        # Walk `idx_files_ext_mtime (ext, mtime_ns)` per raw visual extension so we stop after ~50 rows instead of scanning 44,398 rows!
        ph_eff = ",".join("?" for _ in eff_pids)
        target_need = int(offset) + int(limit)
        cand_raw_rows: list[tuple[int, int, str]] = []
        seen_raw_ids: set[str] = set()
        for tier_idx, ext_group in enumerate(((".tif", ".tiff", ".emd"), (".png", ".jpg", ".jpeg", ".svg"), (".h5oina",), (".csv", ".dat"))):
            for ex_one in ext_group:
                for rr in conn.execute(
                    f"""
                    SELECT id, mtime_ns FROM files INDEXED BY idx_files_ext_mtime
                    WHERE ext = ? AND +project_id IN ({ph_eff}) AND +is_excluded = 0
                      AND ({_PROJ_TAB_SQL['raw_data']})
                    ORDER BY mtime_ns DESC
                    LIMIT ?;
                    """,
                    [ex_one, *eff_pids, target_need + 8],
                ).fetchall():
                    rid_s = str(rr[0])
                    if rid_s not in seen_raw_ids:
                        seen_raw_ids.add(rid_s)
                        cand_raw_rows.append((tier_idx, -int(rr[1] or 0), rid_s))
                if tier_idx == 0 and len(cand_raw_rows) >= target_need + 8:
                    break
            if len(cand_raw_rows) >= target_need + 8:
                break
        cand_raw_rows.sort()
        page_ids = [x[2] for x in cand_raw_rows[int(offset) : int(offset) + int(limit)]]
        if page_ids:
            ph_pg = ",".join("?" for _ in page_ids)
            by_id = {
                str(r["id"]): r
                for r in conn.execute(f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id IN ({ph_pg});", page_ids).fetchall()
            }
            rows = [by_id[fid] for fid in page_ids if fid in by_id]
    elif c_total_all > 5000 and tab_k == "all" and (int(offset) + int(limit)) <= 240:
        # Canonical items first (`idx_files_project` `is_canonical=1` -> <2 ms), then `is_canonical=0` slice
        ph_eff = ",".join("?" for _ in eff_pids)
        canon_ids = [
            str(r[0])
            for r in conn.execute(
                f"SELECT id FROM files WHERE project_id IN ({ph_eff}) AND is_excluded = 0 AND is_canonical = 1 ORDER BY verify_weight DESC, mtime_ns DESC LIMIT ?;",
                [*eff_pids, int(offset) + int(limit)],
            ).fetchall()
        ]
        if len(canon_ids) < int(offset) + int(limit):
            rem_n = int(offset) + int(limit) - len(canon_ids)
            more_ids = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT id FROM files WHERE project_id IN ({ph_eff}) AND is_excluded = 0 AND is_canonical = 0 LIMIT ?;",
                    [*eff_pids, rem_n],
                ).fetchall()
            ]
            canon_ids.extend(more_ids)
        page_ids = canon_ids[int(offset) : int(offset) + int(limit)]
        if page_ids:
            ph_pg = ",".join("?" for _ in page_ids)
            by_id = {
                str(r["id"]): r
                for r in conn.execute(f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id IN ({ph_pg});", page_ids).fetchall()
            }
            rows = [by_id[fid] for fid in page_ids if fid in by_id]
    else:
        tab_where = _PROJ_TAB_SQL[tab_k]
        if tab_k == "adopted":
            order_sql = _SQL_ADOPTED_PRIORITY_ORDER
        elif tab_k == "raw_data":
            order_sql = (
                "CASE WHEN ext IN ('.tif','.tiff','.emd','.png','.jpg','.jpeg','.svg') THEN 0 "
                "WHEN ext = '.h5oina' THEN 1 ELSE 2 END ASC, mtime_ns DESC"
            )
        else:
            order_sql = "is_canonical DESC, verify_weight DESC, mtime_ns DESC"

        # Two-stage PK fetch so SQLite's ORDER BY sorter only carries 24-byte `id`, never heavy JSON/abstract blobs!
        if tab_k == "adopted":
            fetch_cap = max(240, (int(offset) + int(limit)) * 3)
            id_rows = conn.execute(
                f"""
                SELECT id FROM files
                WHERE {scope_sql} AND is_excluded = 0 AND ({tab_where})
                ORDER BY {order_sql}
                LIMIT ?;
                """,
                [*scope_params, fetch_cap],
            ).fetchall()
            pool_ids = [str(r[0]) for r in id_rows]
            if pool_ids:
                ph_pg = ",".join("?" for _ in pool_ids)
                by_id = {
                    str(r["id"]): r
                    for r in conn.execute(f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id IN ({ph_pg});", pool_ids).fetchall()
                }
                pool_rows = [by_id[fid] for fid in pool_ids if fid in by_id]
                collapsed_rows, collapsed_by_rep = _collapse_adopted_file_rows(conn, pool_rows)
                if len(pool_ids) < fetch_cap:
                    counts_out["adopted"] = len(collapsed_rows)
                else:
                    counts_out["adopted"] = max(len(collapsed_rows), int(counts_out.get("adopted") or 0) - (len(pool_rows) - len(collapsed_rows)))
                rows = collapsed_rows[int(offset) : int(offset) + int(limit)]
        else:
            id_rows = conn.execute(
                f"""
                SELECT id FROM files
                WHERE {scope_sql} AND is_excluded = 0 AND ({tab_where})
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?;
                """,
                [*scope_params, int(limit), int(offset)],
            ).fetchall()
            page_ids = [str(r[0]) for r in id_rows]
            if page_ids:
                ph_pg = ",".join("?" for _ in page_ids)
                by_id = {
                    str(r["id"]): r
                    for r in conn.execute(f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id IN ({ph_pg});", page_ids).fetchall()
                }
                rows = [by_id[fid] for fid in page_ids if fid in by_id]

    items = [serialize_file(r) for r in rows]
    if tab_k == "adopted":
        for it in items:
            sibs = collapsed_by_rep.get(str(it["id"])) or []
            it["collapsed_count"] = len(sibs)
            it["version_count"] = 1 + len(sibs)
            it["collapsed_versions"] = sibs
    _hydrate_pptx_file_abstracts(conn, items)

    highlighted: dict[str, Any] | None = None
    if highlight_file_id:
        highlighted = query_file_detail(conn, highlight_file_id)

    return {
        "project_id": project_id,
        "is_umbrella": is_umbrella,
        "included_project_ids": eff_pids,
        "subproject_id": active_sub or None,
        "subprojects": subprojects_out,
        "tab": tab_k,
        "items": items,
        "data_suites": data_suites,
        "total": counts_out[tab_k],
        "offset": int(offset),
        "limit": int(limit),
        "counts": counts_out,
        "highlighted_file": highlighted,
    }


_SUITE_DATA_EXTS = (".csv", ".tsv", ".dat", ".xlsx", ".xls", ".raw", ".h5oina", ".jip")
_SUITE_MERGE_CHILD_DIRS: frozenset[str] = frozenset(
    {
        "peak_average_results",
        "output",
        "outputs",
        "figures",
        "figs",
        "plots",
        "data",
        "csv",
        "tables",
        "sources",
        "results",
    }
)


def _campaign_folder_key(parent_dir: str) -> str:
    norm = (parent_dir or "").replace("\\", "/").strip("/")
    if not norm or "/" not in norm:
        return norm
    # Walk up nested dedicated result subfolders (e.g. `experiment_a/results/plots`)
    cur = norm
    for _ in range(2):
        if "/" not in cur:
            break
        up, leaf = cur.rsplit("/", 1)
        leaf_l = leaf.lower()
        up_leaf = up.rsplit("/", 1)[-1].lower()
        if (
            leaf_l in _SUITE_MERGE_CHILD_DIRS
        ) and up_leaf not in ("research", "thermal", "diffusion", "sem", "xrd", "outputs"):
            cur = up
        else:
            break
    return cur


_RE_NON_NUMERIC_MAP_CSV = re.compile(
    r"(?:figure_map|evidence_figure_map|evidence_map|manifest|checklist|inventory|file_list|citation_map)",
    re.IGNORECASE,
)
_NON_SUITE_WORKBOOK_PROJECTS: frozenset[str] = frozenset(
    {"coursework", "admin", "literature"}
)
_NON_SUITE_WORKBOOK_TOP_DIRS: frozenset[str] = frozenset(
    {"", "articles", "software", "downloads"}
)
_RE_SEMESTER_PATH_SEGMENT = re.compile(
    r"(?:^|/)\d{2}\s*(?:spring|winter|fall|summer|autumn)(?:/|$)",
    re.IGNORECASE,
)
_RE_NON_EXPERIMENTAL_ADMIN_OR_SCHEDULE = re.compile(
    r"(?:timetable|course|schedule|syllabus|课表|课程|选课|排课|名单|成绩|grade|grading|attendance|考勤|"
    r"采购|报销|预算|清单|inventory|文献|整理|汇总|申请|application|request|form|registration|"
    r"delay|postponement|absence|travel|certificate|transcript|template|模板)",
    re.IGNORECASE,
)


def _is_non_experimental_suite_candidate(r: sqlite3.Row, ext_l: str) -> bool:
    """Return True if a spreadsheet/tabular file is coursework, schedule, administrative, or literature inventory (#189)."""
    nm = str(r["name"] or "")
    ola = str(r["one_line_abstract"] or "")
    if ext_l in (".xlsx", ".xls", ".ods", ".xlsm"):
        pid_l = str(r["project_id"] or "").strip().lower()
        if pid_l in _NON_SUITE_WORKBOOK_PROJECTS:
            return True
        pdir_l = str(r["parent_dir"] or "").replace("\\", "/").strip("/").lower()
        rel_l = str(r["rel_path"] or "").replace("\\", "/").strip("/").lower()
        top_seg = pdir_l.split("/", 1)[0] if pdir_l else ""
        if pdir_l in _NON_SUITE_WORKBOOK_TOP_DIRS or top_seg in _NON_SUITE_WORKBOOK_TOP_DIRS:
            return True
        if _RE_SEMESTER_PATH_SEGMENT.search(pdir_l) or _RE_SEMESTER_PATH_SEGMENT.search(rel_l):
            return True
    if ext_l in (".xlsx", ".xls", ".ods", ".xlsm", ".csv", ".tsv"):
        if _RE_NON_EXPERIMENTAL_ADMIN_OR_SCHEDULE.search(nm) or _RE_NON_EXPERIMENTAL_ADMIN_OR_SCHEDULE.search(ola):
            return True
    return False


def _workbook_has_verified_numeric_xy(abs_path: Path, ext_l: str) -> bool:
    """Quantitative cell-schema gate (`R32`): require >=1 worksheet with >=5 valid numeric data rows, >=2 numeric columns, >=55% numeric cell density, and non-code measurements."""
    try:
        st_wb = abs_path.stat()
        wb_ck = (str(abs_path), int(st_wb.st_mtime_ns))
    except OSError:
        return False
    hit_wb = _WORKBOOK_XY_CACHE.get(wb_ck)
    if hit_wb is not None:
        return hit_wb
    sheets = extract_spreadsheet_sheets_preview(abs_path, ext_l)
    res_wb = False
    for sh in sheets:
        hdr_blob = " ".join(str(h) for h in (sh.get("headers") or [])).lower()
        if _RE_NON_EXPERIMENTAL_ADMIN_OR_SCHEDULE.search(hdr_blob):
            continue
        rows = sh.get("rows") or []
        if len(rows) < 5:
            continue
        xy_rows = 0
        total_cells = 0
        numeric_cells = 0
        has_decimal = False
        distinct_vals: set[float] = set()
        for r_cells in rows[:9]:
            nums: list[float] = []
            for c in r_cells:
                cs = str(c or "").strip()
                if not cs:
                    continue
                total_cells += 1
                if ":" in cs:
                    continue
                try:
                    vf = float(cs)
                    if math.isfinite(vf):
                        nums.append(vf)
                        numeric_cells += 1
                        distinct_vals.add(round(vf, 6))
                        if "." in cs or "e" in cs.lower():
                            has_decimal = True
                except ValueError:
                    continue
            if len(nums) >= 2:
                xy_rows += 1
        num_ratio = (numeric_cells / float(total_cells)) if total_cells > 0 else 0.0
        if xy_rows >= 5 and num_ratio >= 0.55 and (has_decimal or len(distinct_vals) >= 6):
            res_wb = True
            break
    if len(_WORKBOOK_XY_CACHE) > 2048:
        _WORKBOOK_XY_CACHE.clear()
    _WORKBOOK_XY_CACHE[wb_ck] = res_wb
    return res_wb


def _tabular_text_has_verified_numeric_xy(abs_path: Path) -> bool:
    """Fast (<0.4 ms, stat-cached) quantitative schema gate for unpaired `.csv`/`.tsv`/`.dat` files."""
    try:
        st_tb = abs_path.stat()
        if not abs_path.is_file():
            return False
        tb_ck = (str(abs_path), int(st_tb.st_mtime_ns))
    except OSError:
        return False
    hit_tb = _TABULAR_XY_CACHE.get(tb_ck)
    if hit_tb is not None:
        return hit_tb
    try:
        with abs_path.open("rb") as f:
            raw = f.read(8192)
    except OSError:
        _TABULAR_XY_CACHE[tb_ck] = False
        return False
    if not raw or raw.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"%PDF", b"\x89HDF", b"MZ", b"\x7fELF")) or b"\x00" in raw[:512]:
        _TABULAR_XY_CACHE[tb_ck] = False
        return False
    try:
        txt = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        txt = raw.decode("gb18030", errors="replace")

    lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "%", "//"))]
    if len(lines) < 2:
        _TABULAR_XY_CACHE[tb_ck] = False
        return False
    sample_ln = lines[min(2, len(lines) - 1)]
    delim = "," if "," in sample_ln else ("\t" if "\t" in sample_ln else (";" if ";" in sample_ln else None))

    def _split_c(s: str) -> list[str]:
        pts = s.split(delim) if delim else s.split()
        return [p.strip().strip('"').strip("'") for p in pts if p.strip().strip('"').strip("'")]

    c0 = _split_c(lines[0])
    n0 = 0
    for tok in c0:
        try:
            if math.isfinite(float(tok)):
                n0 += 1
        except ValueError:
            pass
    data_lines = lines[1:] if (c0 and n0 < max(1, len(c0) // 2)) else lines
    if not data_lines:
        _TABULAR_XY_CACHE[tb_ck] = False
        return False

    xy_rows = 0
    total_cells = 0
    numeric_cells = 0
    decimal_cells = 0
    for ln in data_lines[:12]:
        cells = _split_c(ln)
        if not cells:
            continue
        row_nums = 0
        for cs in cells[:16]:
            total_cells += 1
            if ":" in cs:
                continue
            try:
                vf = float(cs)
                if math.isfinite(vf):
                    row_nums += 1
                    numeric_cells += 1
                    if "." in cs or "e" in cs.lower():
                        decimal_cells += 1
            except ValueError:
                pass
        if row_nums >= 2:
            xy_rows += 1

    num_ratio = (numeric_cells / float(total_cells)) if total_cells > 0 else 0.0
    ok_tb = bool(
        (xy_rows >= 5 and num_ratio >= 0.55)
        or (2 <= xy_rows <= 4 and len(data_lines) <= 5 and num_ratio >= 0.70 and decimal_cells >= 2)
    )
    if len(_TABULAR_XY_CACHE) > 4096:
        _TABULAR_XY_CACHE.clear()
    _TABULAR_XY_CACHE[tb_ck] = ok_tb
    return ok_tb


def build_data_suites(
    conn: sqlite3.Connection,
    *,
    scope_sql: str,
    scope_params: list[Any],
    target_file_id: str | None = None,
    max_suites: int = 20,
    keep_internal_members: bool = False,
) -> list[dict[str, Any]]:
    """Bundle tabular / CSV / line-scan / EBSD / XRD series into Dataset Suites (<20 ms cold / <0.3 ms cached)."""
    suite_cache_key = (scope_sql, tuple(str(x) for x in scope_params), int(max_suites))
    now_ms_ck = time.monotonic()
    cached_ds = _DATA_SUITES_CACHE.get(suite_cache_key)
    if cached_ds is not None and (now_ms_ck - cached_ds[0]) < 120.0:
        if keep_internal_members and not target_file_id:
            return cached_ds[1]
        return _apply_target_to_suites(cached_ds[1], target_file_id)

    # Check scope row count via covering index (<5 ms!) to pick exact scan vs mega-project indexed folder discovery
    scope_cnt = int(
        conn.execute(f"SELECT COUNT(*) FROM files WHERE ({scope_sql}) AND is_excluded = 0;", scope_params).fetchone()[0]
    )
    if scope_cnt == 0:
        return []

    # Fetch candidate rows FIRST so empty folders (`Research/Diffusion` direct level) return in <1 ms without triggering AST scan!
    exact_camp_totals: dict[str, tuple[int, int]] = {}
    if scope_cnt <= 5000:
        cand_rows = conn.execute(
            f"""
            SELECT {_SUITE_FILE_COLS}
            FROM files
            WHERE ({scope_sql})
              AND is_excluded = 0
              AND ext IN (
                  '.csv', '.tsv', '.dat', '.xlsx', '.xls', '.raw', '.h5oina', '.jip',
                  '.png', '.svg', '.tif', '.tiff', '.pdf', '.py', '.m'
              )
              AND NOT {_SQL_IS_VENDORED}
            ORDER BY mtime_ns DESC;
            """,
            scope_params,
        ).fetchall()
    else:
        # Mega-project fast path (<8 ms!): discover campaign folders via indexed `is_canonical=1` + `.h5oina`/`.xlsx`/`.csv` (skip rare `.dat`!)
        seed_dirs: list[tuple[str, str]] = []
        seen_sd: set[tuple[str, str]] = set()
        for r_sd in conn.execute(
            f"""
            SELECT DISTINCT workspace_id, parent_dir FROM files
            WHERE ({scope_sql}) AND is_excluded = 0 AND is_canonical = 1
              AND +ext IN ('.csv', '.tsv', '.dat', '.xlsx', '.xls', '.h5oina', '.png', '.svg', '.py')
            LIMIT 32;
            """,
            scope_params,
        ).fetchall():
            pair_d = (str(r_sd[0]), _campaign_folder_key(str(r_sd[1] or "")))
            if pair_d[1] and pair_d not in seen_sd:
                seen_sd.add(pair_d)
                seed_dirs.append(pair_d)

        for ex_seed, ex_lim in ((".h5oina", 16), (".xlsx", 16), (".csv", 28)):
            if len(seed_dirs) >= max_suites:
                break
            for r_sd in conn.execute(
                f"""
                SELECT workspace_id, parent_dir FROM files INDEXED BY idx_files_ext_mtime
                WHERE ext = ? AND ({scope_sql}) AND +is_excluded = 0
                ORDER BY mtime_ns DESC
                LIMIT ?;
                """,
                [ex_seed, *scope_params, ex_lim],
            ).fetchall():
                pair_d = (str(r_sd[0]), _campaign_folder_key(str(r_sd[1] or "")))
                if pair_d[1] and pair_d not in seen_sd:
                    seen_sd.add(pair_d)
                    seed_dirs.append(pair_d)
                    if len(seed_dirs) >= max_suites:
                        break

        # Exact `idx_files_parent_dir` equality lookups (`parent_dir IN (...)` with `+ext` preventing SQLite flipping to 65k-row `idx_files_ext_mtime`!)
        dirs_by_ws: dict[str, set[str]] = {}
        for wid_s, ck_s in seed_dirs[:max_suites]:
            s_set = dirs_by_ws.setdefault(wid_s, set())
            s_set.add(ck_s)
            for sub_n in ("results", "figures", "plots", "data", "csv", "sources", "reports", "peak_average_results"):
                s_set.add(f"{ck_s}/{sub_n}")

        cand_rows = []
        for wid_s, pdir_set in dirs_by_ws.items():
            pd_list = list(pdir_set)
            ph_pd = ",".join("?" for _ in pd_list)
            for ar in conn.execute(
                f"""
                SELECT parent_dir, COUNT(*), COALESCE(SUM(size_bytes), 0)
                FROM files
                WHERE workspace_id = ? AND parent_dir IN ({ph_pd}) AND is_excluded = 0
                  AND +ext IN ('.csv', '.tsv', '.dat', '.xlsx', '.xls', '.raw', '.h5oina', '.jip')
                GROUP BY parent_dir;
                """,
                [wid_s, *pd_list],
            ).fetchall():
                ck_a = _campaign_folder_key(str(ar[0] or ""))
                prev_c, prev_b = exact_camp_totals.get(ck_a, (0, 0))
                exact_camp_totals[ck_a] = (prev_c + int(ar[1] or 0), prev_b + int(ar[2] or 0))

            cand_rows.extend(
                conn.execute(
                    f"""
                    SELECT {_SUITE_FILE_COLS}
                    FROM (
                        SELECT id AS r_id,
                               ROW_NUMBER() OVER (PARTITION BY parent_dir ORDER BY mtime_ns DESC) AS rn
                        FROM files
                        WHERE workspace_id = ? AND parent_dir IN ({ph_pd}) AND is_excluded = 0
                          AND COALESCE(review_state, '') != 'rejected'
                          AND COALESCE(adoption_state, '') != 'withdrawn'
                          AND +ext IN (
                              '.csv', '.tsv', '.dat', '.xlsx', '.xls', '.raw', '.h5oina', '.jip',
                              '.png', '.svg', '.tif', '.tiff', '.pdf', '.py', '.m'
                          )
                    ) sub
                    JOIN files ON files.id = sub.r_id
                    WHERE sub.rn <= 24;
                    """,
                    [wid_s, *pd_list],
                ).fetchall()
            )

    if not cand_rows or not any(normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) in _SUITE_DATA_EXTS for r in cand_rows):
        _DATA_SUITES_CACHE[suite_cache_key] = (time.monotonic(), [])
        return []

    db_key_c = "default"
    try:
        dbr_c = conn.execute("PRAGMA database_list;").fetchone()
        if dbr_c and len(dbr_c) >= 3 and dbr_c[2]:
            db_key_c = str(dbr_c[2])
    except Exception:
        pass

    # If corpus-wide AST index is already warm, use it (<0.05 ms); otherwise warm in background so cold `/files` & `/folders/tree` stay <30 ms!
    if db_key_c in _CORPUS_CAUSAL_CACHE and (time.monotonic() - _CORPUS_CAUSAL_CACHE[db_key_c][0]) < 60.0:
        causal_idx = _CORPUS_CAUSAL_CACHE[db_key_c][1]
    else:
        _trigger_corpus_causal_warm_bg(conn)
        causal_idx = {
            "script_info_by_fid": {},
            "scripts_by_io_fid": {},
            "inputs_by_script_fid": {},
            "plots_by_script_fid": {},
            "json_by_campaign_dir": {},
            "proj_meta": {},
        }

    script_info_by_fid: dict[str, dict[str, Any]] = causal_idx["script_info_by_fid"]
    scripts_by_io_fid: dict[str, list[str]] = causal_idx["scripts_by_io_fid"]
    inputs_by_script_fid: dict[str, list[sqlite3.Row]] = causal_idx["inputs_by_script_fid"]
    plots_by_script_fid: dict[str, list[sqlite3.Row]] = causal_idx["plots_by_script_fid"]
    json_by_campaign_dir: dict[str, dict[str, Any]] = causal_idx["json_by_campaign_dir"]

    groups: dict[str, dict[str, Any]] = {}
    is_priv_suite = _make_fast_privacy_filter()
    for r in cand_rows:
        rel = str(r["rel_path"] or "")
        nm_raw = str(r["name"] or "")
        if is_priv_suite(rel):
            continue
        ext_l = normalize_ext(str(r["ext"] or ""), nm_raw)
        # Exclude pure text-mapping CSVs & non-experimental coursework/timetable/admin/literature workbooks (#146, #189)
        if ext_l in _SUITE_DATA_EXTS and (
            _RE_NON_NUMERIC_MAP_CSV.search(nm_raw) or _is_non_experimental_suite_candidate(r, ext_l)
        ):
            continue
        pdir = str(r["parent_dir"] or "")
        ck = _campaign_folder_key(pdir)
        g = groups.setdefault(
            ck,
            {
                "ck": ck,
                "data_rows": [],
                "plot_rows": [],
                "script_rows": [],
            },
        )
        if ext_l in _SUITE_DATA_EXTS:
            g["data_rows"].append(r)
        elif ext_l in (".png", ".svg", ".tif", ".tiff", ".pdf"):
            nm_l = nm_raw.lower()
            if not any(raw_m in nm_l for raw_m in ("electron image", "band contrast", "_source.png")):
                g["plot_rows"].append(r)
        elif ext_l in (".py", ".m"):
            g["script_rows"].append(r)

    suites_out: list[dict[str, Any]] = []
    wb_global_probes = 0
    csv_global_probes = 0
    for ck, g in groups.items():
        d_rows: list[sqlite3.Row] = list(g["data_rows"])
        if not d_rows:
            continue

        # Gate 1 (`R32` Universal Version-vs-Series Disambiguation):
        # If 2+ workbooks (`.xlsx/.xls/.ods/.xlsm`) in this folder share the same document-revision stem
        # (e.g. `Timetable... 1.xlsx` & `... 2.xlsx`, `Budget_v1.xlsx` & `Budget_v2.xlsx`, `report (1).xlsx` & `report.xlsx`),
        # they are revisions of ONE document (for Multi-Version Document Deck), NOT a parameter-sweep curve suite!
        wb_fam_counts: dict[tuple[str, str], int] = {}
        for dr_w in d_rows:
            ex_w = normalize_ext(str(dr_w["ext"] or ""), str(dr_w["name"] or ""))
            if ex_w in (".xlsx", ".xls", ".ods", ".xlsm"):
                fk_w = compute_doc_revision_family_key(str(dr_w["name"] or ""), ex_w)
                if fk_w:
                    wb_fam_counts[(ex_w, fk_w)] = wb_fam_counts.get((ex_w, fk_w), 0) + 1
        if any(cnt >= 2 for cnt in wb_fam_counts.values()):
            d_rows = [
                dr_w
                for dr_w in d_rows
                if not (
                    normalize_ext(str(dr_w["ext"] or ""), str(dr_w["name"] or "")) in (".xlsx", ".xls", ".ods", ".xlsm")
                    and wb_fam_counts.get(
                        (
                            normalize_ext(str(dr_w["ext"] or ""), str(dr_w["name"] or "")),
                            compute_doc_revision_family_key(
                                str(dr_w["name"] or ""),
                                normalize_ext(str(dr_w["ext"] or ""), str(dr_w["name"] or "")),
                            ),
                        ),
                        0,
                    )
                    >= 2
                )
            ]
            if not d_rows:
                continue

        # Discover AST/JSON causal scripts linked to ANY data/plot member in this suite or `analysis_parameters.json`!
        linked_script_fids: list[str] = []
        seen_sfids: set[str] = set()
        j_meta = json_by_campaign_dir.get(ck)
        if j_meta and j_meta.get("source_script_fid"):
            sf0 = str(j_meta["source_script_fid"])
            seen_sfids.add(sf0)
            linked_script_fids.append(sf0)

        for r_io in [*d_rows, *g["plot_rows"]]:
            for sfid in scripts_by_io_fid.get(str(r_io["id"]), ()):
                if sfid not in seen_sfids:
                    seen_sfids.add(sfid)
                    linked_script_fids.append(sfid)

        for sr in g["script_rows"]:
            sfid = str(sr["id"])
            if sfid not in seen_sfids:
                seen_sfids.add(sfid)
                linked_script_fids.append(sfid)

        # Pull in direct AST cross-project input CSVs for single-sample causal fit folders (e.g. `sample01_fit_results` <- `sample01.csv`)
        existing_d_ids = {str(x["id"]) for x in d_rows}
        prepended_inputs: list[sqlite3.Row] = []
        for sfid in linked_script_fids[:2]:
            s_ins = inputs_by_script_fid.get(sfid) or []
            if 1 <= len(s_ins) <= 4:
                for in_r in s_ins:
                    if str(in_r["id"]) not in existing_d_ids and normalize_ext(str(in_r["ext"] or ""), str(in_r["name"] or "")) in _SUITE_DATA_EXTS:
                        existing_d_ids.add(str(in_r["id"]))
                        prepended_inputs.append(in_r)
        if prepended_inputs:
            d_rows = prepended_inputs + d_rows

        if ck in exact_camp_totals:
            tot_cnt, tot_bytes = exact_camp_totals[ck]
            tot_cnt = max(tot_cnt, len(d_rows))
        else:
            tot_cnt = len(d_rows)
            tot_bytes = sum(int(x["size_bytes"] or 0) for x in d_rows)

        # Filter paired plots strictly (Astra P0-2): require AST output provenance, dedicated result subfolder, or stem prefix match!
        ast_plot_ids: set[str] = set()
        ast_extra_plots: list[sqlite3.Row] = []
        for sfid in linked_script_fids:
            for pr_ast in plots_by_script_fid.get(sfid, ()):
                ast_plot_ids.add(str(pr_ast["id"]))
                ast_extra_plots.append(pr_ast)

        data_stems = {Path(str(dr["name"] or "")).stem.lower() for dr in d_rows}
        data_prefixes = {st[:6] for st in data_stems if len(st) >= 4}
        ck_leaf = (ck.rsplit("/", 1)[-1].lower() if ck else "")

        verified_plot_rows: list[sqlite3.Row] = []
        seen_plot_ids: set[str] = set()
        for pr in [*g["plot_rows"], *ast_extra_plots]:
            pfid = str(pr["id"])
            if pfid in seen_plot_ids:
                continue
            if str(_rget(pr, "review_state") or "") == "rejected" or str(_rget(pr, "adoption_state") or "") == "withdrawn":
                continue
            p_pdir = str(pr["parent_dir"] or "").replace("\\", "/").strip("/")
            p_leaf = p_pdir.rsplit("/", 1)[-1].lower() if p_pdir else ""
            p_stem = Path(str(pr["name"] or "")).stem.lower()
            is_ast_out = pfid in ast_plot_ids
            in_res_sub = bool(
                (p_pdir.startswith(ck + "/") and (p_leaf in _SUITE_MERGE_CHILD_DIRS or p_leaf.endswith("_results")))
                or ck_leaf.endswith("_results")
            )
            # Notice: only include `ast_extra_plots` from another campaign dir if `p_pdir` is inside `ck` or matches data prefix!
            if not p_pdir.startswith(ck) and not any(p_stem.startswith(dp) for dp in data_prefixes):
                continue
            has_stem_rel = any(
                p_stem == ds or p_stem.startswith(ds + "_") or ds.startswith(p_stem + "_")
                for ds in data_stems
                if len(ds) >= 3
            ) or any(p_stem.startswith(dp) for dp in data_prefixes)
            if is_ast_out or in_res_sub or has_stem_rel:
                seen_plot_ids.add(pfid)
                verified_plot_rows.append(pr)

        # Gate 2 (`R32` Universal Quantitative Cell-Schema Gate across workbooks AND unpaired CSV/TSV/DAT):
        filtered_d: list[sqlite3.Row] = []
        dropped_schema = False
        csv_checked = 0
        csv_valid_cache: bool | None = None
        wb_checked = 0
        wb_valid_cache: bool | None = None
        for dr_chk in d_rows:
            fid_chk = str(dr_chk["id"])
            ex_chk = normalize_ext(str(dr_chk["ext"] or ""), str(dr_chk["name"] or ""))
            is_ast_io = fid_chk in scripts_by_io_fid
            if ex_chk in (".xlsx", ".xls", ".ods", ".xlsm") and not is_ast_io:
                if wb_checked < 1 and wb_global_probes < 6:
                    ok_wb = _workbook_has_verified_numeric_xy(Path(str(dr_chk["abs_path"] or "")), ex_chk)
                    wb_checked += 1
                    wb_global_probes += 1
                    wb_valid_cache = True if (wb_valid_cache or ok_wb) else False
                if wb_valid_cache is False:
                    dropped_schema = True
                    continue
            elif ex_chk in (".csv", ".tsv", ".dat") and not verified_plot_rows and not linked_script_fids:
                pdir_chk_l = str(dr_chk["parent_dir"] or "").lower()
                is_inst_dat = ex_chk == ".dat" and any(k in pdir_chk_l for k in ("sem", "ebsd", "eds", "xrd", "tem"))
                if not is_inst_dat:
                    if csv_checked < 1 and csv_global_probes < 12:
                        ok_xy = _tabular_text_has_verified_numeric_xy(Path(str(dr_chk["abs_path"] or "")))
                        csv_checked += 1
                        csv_global_probes += 1
                        csv_valid_cache = True if (csv_valid_cache or ok_xy) else False
                    if csv_valid_cache is False:
                        dropped_schema = True
                        continue
            filtered_d.append(dr_chk)
        if dropped_schema:
            d_rows = filtered_d
            if not d_rows:
                continue
            tot_cnt = len(d_rows)
            tot_bytes = sum(int(x["size_bytes"] or 0) for x in d_rows)

        if tot_cnt < 2 and not verified_plot_rows and not linked_script_fids:
            continue

        lead = d_rows[0]
        lead_rel = str(lead["rel_path"] or "")
        lead_ext = normalize_ext(str(lead["ext"] or ""), str(lead["name"] or ""))
        lead_pid = str(lead["project_id"] or "") or None
        suite_kind, specimen_lbl, base_params = infer_dataset_specimen_and_params(
            ck or lead_rel, str(lead["name"] or ""), lead_ext, project_id=lead_pid
        )

        # Enrich specimen & verified physical units from AST constants / `analysis_parameters.json` (Astra P0-1: zero fabricated "A"!)
        primary_sinfo = script_info_by_fid.get(linked_script_fids[0]) if linked_script_fids else None
        s_consts = (primary_sinfo.get("constants") or {}) if primary_sinfo else {}
        if s_consts.get("ALLOY_NAME") and str(s_consts["ALLOY_NAME"]).strip() not in specimen_lbl:
            specimen_lbl = str(s_consts["ALLOY_NAME"]).strip()

        seq_nums: list[int] = []
        explicit_amps: list[int] = []
        site_nums: list[int] = []
        line_nums: list[int] = []
        for dr in d_rows:
            nm_d = str(dr["name"] or "")
            st = Path(nm_d).stem
            m_ea = re.match(r"^(\d{2,4})\s*[aA](?:[_-]|$)", nm_d)
            if m_ea:
                explicit_amps.append(int(m_ea.group(1)))
            else:
                m_sq = re.match(r"^(\d{1,4})(?:-\d+)?$", st)
                if m_sq:
                    seq_nums.append(int(m_sq.group(1)))
            m_s = re.search(r"site\s*(\d+)", st, re.IGNORECASE)
            if m_s:
                site_nums.append(int(m_s.group(1)))
            m_l = re.search(r"line\s*data\s*(\d+)", st, re.IGNORECASE)
            if m_l:
                line_nums.append(int(m_l.group(1)))

        if suite_kind == "ir_thermography" and s_consts.get("CURRENT_DENSITY_A_MM2") is not None and ck_leaf.endswith("_results"):
            j_val = s_consts["CURRENT_DENSITY_A_MM2"]
            p_ms = round(float(s_consts["PULSE_DURATION_S"]) * 1000.0, 2) if s_consts.get("PULSE_DURATION_S") else None
            p_tag = f" · 脉宽 {p_ms:g} ms" if p_ms else ""
            params_lbl = f"{j_val:g} A/mm²{p_tag} 多脉冲焦耳热与 LCM 冷却换热拟合套装"
        elif suite_kind == "ir_thermography" and len(explicit_amps) >= 2:
            lo_a, hi_a = min(explicit_amps), max(explicit_amps)
            rng_s = f"{lo_a}–{hi_a} A" if lo_a != hi_a else f"{lo_a} A"
            params_lbl = f"{rng_s} 多脉冲红外热像测温曲线组"
        elif suite_kind == "ir_thermography" and len(seq_nums) >= 2:
            lo_n, hi_n = min(seq_nums), max(seq_nums)
            rng_s = f"序列 #{lo_n}–{hi_n}" if lo_n != hi_n else f"序列 #{lo_n}"
            params_lbl = f"{rng_s} 多脉冲红外热像测温曲线组"
        elif site_nums and len(set(site_nums)) >= 2:
            params_lbl = f"Site {min(site_nums)}–{max(site_nums)} 多站点 SEM-EDS 面扫/线扫成分谱"
        elif line_nums and len(set(line_nums)) >= 2:
            params_lbl = f"Line Data {min(line_nums)}–{max(line_nums)} 跨界面元素线扫描曲线组"
        else:
            folder_leaf = ck.rsplit("/", 1)[-1] if ck else Path(lead_rel).stem
            cleaned_bp = re.sub(r"\s*\([^)]+\)\s*$", "", base_params).strip()
            params_lbl = f"{cleaned_bp} · {folder_leaf}" if folder_leaf and folder_leaf not in cleaned_bp else cleaned_bp

        if j_meta and j_meta.get("parameters_summary_zh"):
            params_lbl = f"{params_lbl} · {j_meta['parameters_summary_zh']}"

        def _plot_rank(pr: sqlite3.Row) -> tuple[int, int, int]:
            nm = str(pr["name"] or "").lower()
            ex = str(pr["ext"] or "").lower()
            is_ast_p = 0 if str(pr["id"]) in ast_plot_ids else 1
            kw = 0 if any(k in nm for k in ("overview", "errorbar", "fig", "profile", "curve", "fit", "plot", "match", "summary")) else 1
            ex_r = 0 if ex == ".png" else (1 if ex == ".svg" else (2 if ex in (".tif", ".tiff") else 3))
            return (is_ast_p, kw, ex_r)

        sorted_plots = sorted(verified_plot_rows, key=_plot_rank)[:6]
        paired_plots = [
            {
                "file_id": str(pr["id"]),
                "name": str(pr["name"]),
                "rel_path": str(pr["rel_path"]),
                "abs_path": str(pr["abs_path"]),
                "thumb_url": make_file_thumb_url(
                    str(pr["id"]), str(pr["ext"]), fallback_name=str(pr["name"]), width=480
                ),
            }
            for pr in sorted_plots
        ]
        if paired_plots and "拟合套装" not in params_lbl:
            params_lbl = f"{params_lbl} · 已配对 Python 曲线图"

        # Ensure `target_file_id` (if deep inside a >24-file suite) appears in `data_files` preview!
        preview_d_rows = list(d_rows[:24])
        if target_file_id and all(str(x["id"]) != target_file_id for x in preview_d_rows):
            tgt_dr = next((x for x in d_rows[24:] if str(x["id"]) == target_file_id), None)
            if tgt_dr is not None:
                preview_d_rows = [tgt_dr, *preview_d_rows[:23]]

        local_lead = next((dr for dr in g["data_rows"]), lead)
        suite_pid = str(local_lead["project_id"] or "") or None
        proj_meta_map: dict[str, dict[str, Any]] = causal_idx.get("proj_meta") or {}

        data_files_out = []
        for dr in preview_d_rows:
            dfid = str(dr["id"])
            dr_pid = str(dr["project_id"] or "") or None
            is_xp = bool(dr_pid and suite_pid and dr_pid != suite_pid)
            _, _, d_hsum = _fast_role_and_summary_api(dr)
            data_files_out.append(
                {
                    "file_id": dfid,
                    "name": str(dr["name"]),
                    "rel_path": str(dr["rel_path"]),
                    "abs_path": str(dr["abs_path"]),
                    "ext": str(dr["ext"] or ""),
                    "size_bytes": int(dr["size_bytes"] or 0),
                    "mtime_iso": str(dr["mtime_iso"] or ""),
                    "project_id": dr_pid,
                    "cross_project": is_xp,
                    "peer_project_id": dr_pid if is_xp else None,
                    "peer_short_label": proj_meta_map.get(dr_pid or "", {}).get("short_label") if is_xp else None,
                    "human_summary": d_hsum,
                    "thumb_url": f"/api/files/{dfid}/thumb?w=360&v={THUMB_CACHE_GEN}",
                }
            )

        # Build `script_files` with authentic AST `script_preview_lines` (Local Z = -1 Code Lens!)
        scripts_out: list[dict[str, Any]] = []
        seen_out_sfids: set[str] = set()
        for sfid in linked_script_fids[:6]:
            sinfo = script_info_by_fid.get(sfid)
            if sinfo is not None:
                seen_out_sfids.add(sfid)
                s_pid = sinfo.get("project_id")
                s_xp = bool(s_pid and suite_pid and s_pid != suite_pid)
                scripts_out.append(
                    {
                        "file_id": sfid,
                        "name": sinfo["name"],
                        "rel_path": sinfo["rel_path"],
                        "abs_path": sinfo["abs_path"],
                        "project_id": s_pid,
                        "cross_project": s_xp,
                        "peer_project_id": s_pid if s_xp else None,
                        "peer_short_label": proj_meta_map.get(s_pid or "", {}).get("short_label") if s_xp else None,
                        "script_preview_lines": sinfo["script_preview_lines"],
                        "constants": sinfo["constants"],
                        "reads_count": sinfo["reads_count"],
                        "generates_count": sinfo["generates_count"],
                    }
                )
        for sr in g["script_rows"]:
            sfid = str(sr["id"])
            if sfid in seen_out_sfids or len(scripts_out) >= 6:
                continue
            seen_out_sfids.add(sfid)
            sr_pid = str(sr["project_id"] or "") or None
            sr_xp = bool(sr_pid and suite_pid and sr_pid != suite_pid)
            prov_fb = (
                extract_python_io_provenance(str(sr["abs_path"] or ""))
                if (script_info_by_fid and str(sr["ext"] or "").lower() == ".py" and int(sr["size_bytes"] or 0) <= 65536)
                else {}
            )
            scripts_out.append(
                {
                    "file_id": sfid,
                    "name": str(sr["name"]),
                    "rel_path": str(sr["rel_path"]),
                    "abs_path": str(sr["abs_path"]),
                    "project_id": sr_pid,
                    "cross_project": sr_xp,
                    "peer_project_id": sr_pid if sr_xp else None,
                    "peer_short_label": proj_meta_map.get(sr_pid or "", {}).get("short_label") if sr_xp else None,
                    "script_preview_lines": list(prov_fb.get("script_preview_lines") or []),
                }
            )

        all_member_fids = (
            [str(dr["id"]) for dr in d_rows]
            + [str(pr["id"]) for pr in verified_plot_rows]
            + [str(s["file_id"]) for s in scripts_out]
        )
        contains_tgt = bool(target_file_id and target_file_id in set(all_member_fids))

        csv_lead = next(
            (dr for dr in d_rows if normalize_ext(str(dr["ext"]), str(dr["name"])) in (".csv", ".tsv", ".dat")),
            d_rows[0],
        )
        curve_thumb = (
            paired_plots[0]["thumb_url"]
            if paired_plots and paired_plots[0].get("thumb_url")
            else f"/api/files/{csv_lead['id']}/thumb?w=480&v={THUMB_CACHE_GEN}"
        )

        # Prefer local scope row for folder_abs_path & suite project_id
        lead_abs_p = Path(str(local_lead["abs_path"] or ""))
        folder_abs = str(lead_abs_p.parent)
        local_rel_norm = str(local_lead["rel_path"] or "").replace("\\", "/")
        if ck and local_rel_norm.startswith(ck + "/"):
            extra_segs = local_rel_norm[len(ck) + 1 :].count("/")
            anc_p = lead_abs_p.parent
            for _ in range(extra_segs):
                anc_p = anc_p.parent
            folder_abs = str(anc_p)

        suite_hash = make_stable_id("suite", ck or local_rel_norm, length=12)
        suite_max_mtime_ns = max(
            [int(_rget(r, "mtime_ns") or 0) for r in [*d_rows, *verified_plot_rows]] or [0]
        )
        suite_rec: dict[str, Any] = {
            "suite_id": suite_hash,
            "project_id": suite_pid,
            "suite_kind": suite_kind,
            "specimen_label": specimen_lbl,
            "params_label": params_lbl,
            "folder_rel_path": ck or local_rel_norm,
            "folder_abs_path": folder_abs,
            "primary_path": paired_plots[0]["abs_path"] if paired_plots else folder_abs,
            "curve_thumb_url": curve_thumb,
            "has_paired_plot": bool(paired_plots),
            "paired_plot_files": paired_plots,
            "data_files": data_files_out,
            "script_files": scripts_out,
            "total_count": tot_cnt,
            "total_bytes": tot_bytes,
            "contains_target": False,
            "_all_member_fids": all_member_fids,
            "_max_mtime_ns": suite_max_mtime_ns,
        }
        suites_out.append(suite_rec)

    suites_out.sort(
        key=lambda s: (
            0 if (s["paired_plot_files"] and s["script_files"]) else (1 if s["paired_plot_files"] else 2),
            0 if s["suite_kind"] == "ir_thermography" else 1,
            -int(s.get("_max_mtime_ns") or 0),
            -int(s["total_count"]),
        )
    )
    trimmed_base = suites_out[:max_suites]
    _DATA_SUITES_CACHE[suite_cache_key] = (time.monotonic(), trimmed_base)
    if keep_internal_members and not target_file_id:
        return trimmed_base
    return _apply_target_to_suites(trimmed_base, target_file_id)


_SEVEN_ZIP_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
)


def _count_text_lines_fast(abs_path: Path, size_bytes: int, head_bytes: bytes) -> int:
    if size_bytes <= 0 or not head_bytes:
        return 0
    nl_head = head_bytes.count(b"\n")
    if size_bytes <= len(head_bytes):
        return nl_head + (0 if head_bytes.endswith(b"\n") else 1)
    # Extrapolate cleanly for multi-MB logs/CSVs without scanning 100 MB on hover
    avg_line = max(8.0, len(head_bytes) / float(max(1, nl_head)))
    return max(nl_head + 1, int(round(size_bytes / avg_line)))


def _build_on_demand_structured_preview(
    abs_path: Path,
    *,
    name: str,
    rel_path: str,
    ext_l: str,
    fmt_info: dict[str, Any],
    size_bytes: int,
    db_preview: str,
    meta_obj: dict[str, Any],
) -> tuple[dict[str, Any], list[str], int | None, int | None, list[str] | None, str]:
    """Read-only `<3-12 ms` universal disk fallback guaranteeing 0% blank hover peek across all 347 extensions."""
    import gzip
    import lzma
    import struct as _struct
    import subprocess
    import tarfile
    import xml.etree.ElementTree as ET
    import zipfile

    family = fmt_info["family"]
    outline_extra: list[str] = []
    page_count_ov: int | None = None
    line_count_out: int | None = None
    sheet_names_out: list[str] | None = None
    extracted_txt_out = db_preview or ""

    exists_ok = abs_path.exists() and abs_path.is_file()
    if not exists_ok or size_bytes == 0:
        status_s = "0 B 空标记文件" if (exists_ok and size_bytes == 0) else "磁盘源文件离线或未挂载"
        sp_empty = {
            "kind": "binary_header",
            "title": name,
            "subtitle": fmt_info["description_cn"],
            "rows": [
                ["文件状态", status_s],
                ["格式类别", f"{fmt_info['badge']} · {fmt_info['description_cn']}"],
                ["相对路径", rel_path[:72] or name],
            ],
            "badges": [fmt_info["badge"], "0 B" if size_bytes == 0 else "元数据记录"],
        }
        return sp_empty, [f"{fmt_info['description_cn']} ({status_s})"], None, 0 if size_bytes == 0 else None, None, extracted_txt_out

    # 1. Multi-Sheet Spreadsheets (.xlsx, .xls, .ods)
    if ext_l in (".xlsx", ".xlsm", ".xls", ".ods"):
        sheets = extract_spreadsheet_sheets_preview(abs_path, ext_l)
        if sheets:
            sheet_names_out = [str(s["name"]) for s in sheets]
            page_count_ov = len(sheets)
            sh0 = sheets[0]
            rows_kv: list[list[str]] = [["工作表清单", " · ".join(sheet_names_out[:6])[:64]]]
            if sh0["headers"]:
                rows_kv.append([f"[{sh0['name']}] 表头", ", ".join(sh0["headers"])[:60]])
            for r_idx, r_vals in enumerate(sh0["rows"][:4], start=1):
                rows_kv.append([f"第 {r_idx} 行", " | ".join(r_vals)[:60]])
            for sh_i in sheets[:4]:
                h_join = ", ".join(sh_i["headers"][:4]) or "工作表数据"
                outline_extra.append(f"表 [{sh_i['name']}]: {h_join}"[:96])
            sp = {
                "kind": "table",
                "title": f"{name}（共 {len(sheets)} 张工作表）",
                "subtitle": " · ".join(sheet_names_out[:5]),
                "rows": rows_kv,
                "badges": [fmt_info["badge"], f"{len(sheets)} Sheets"],
            }
            return sp, outline_extra, page_count_ov, None, sheet_names_out, extracted_txt_out or "\n".join(outline_extra)

    # 2. Compressed Archives & Bundles (.zip, .whl, .jar, .jmod, .xpi, .bau, .7z, .rar, .gz, .xz, .tar)
    if ext_l in (".zip", ".whl", ".jar", ".jmod", ".xpi", ".bau", ".7z", ".rar", ".gz", ".xz", ".tar", ".tgz", ".bz2"):
        tree_items: list[str] = []
        entry_cnt = 0
        uncomp_bytes = 0
        try:
            if ext_l in (".zip", ".whl", ".jar", ".xpi", ".bau") or (ext_l == ".jmod"):
                if ext_l == ".jmod":
                    raw_jm = abs_path.read_bytes()
                    zf_src: Any = io.BytesIO(raw_jm[4:]) if raw_jm.startswith(b"JM") else str(abs_path)
                else:
                    zf_src = str(abs_path)
                with zipfile.ZipFile(zf_src, "r") as zf:
                    infos = zf.infolist()
                    entry_cnt = len(infos)
                    uncomp_bytes = sum(int(zi.file_size or 0) for zi in infos)
                    for zi in infos[:10]:
                        sz_tag = "DIR" if zi.is_dir() else f"{zi.file_size:,} B"
                        tree_items.append(f"{zi.filename[:52]}  ({sz_tag})")
            elif ext_l in (".tar", ".tgz", ".bz2"):
                with tarfile.open(str(abs_path), "r:*") as tf:
                    for ti in tf:
                        entry_cnt += 1
                        uncomp_bytes += int(ti.size or 0)
                        if len(tree_items) < 10:
                            tree_items.append(f"{ti.name[:52]}  ({ti.size:,} B)")
                        if entry_cnt >= 64:
                            break
            elif ext_l in (".gz", ".xz"):
                opener = gzip.open if ext_l == ".gz" else lzma.open
                with opener(str(abs_path), "rb") as gf:
                    sample_dec = gf.read(4096)
                entry_cnt = 1
                inner_nm = abs_path.stem
                preview_1 = sample_dec[:160].decode("utf-8", errors="ignore").splitlines()
                first_ln = preview_1[0].strip()[:48] if preview_1 else "压缩数据流"
                tree_items.append(f"{inner_nm}  ({first_ln})")
            elif ext_l in (".7z", ".rar"):
                sz_bin = next((p for p in _SEVEN_ZIP_CANDIDATES if Path(p).is_file()), None)
                if sz_bin:
                    proc = subprocess.run(
                        [sz_bin, "l", "-ba", str(abs_path)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="ignore",
                        timeout=0.45,
                        shell=False,
                        check=False,
                    )
                    for ln in proc.stdout.splitlines():
                        ls = ln.strip()
                        if not ls:
                            continue
                        entry_cnt += 1
                        if len(tree_items) < 10:
                            pts = ls.split(None, 5)
                            tree_items.append(pts[-1][:60] if len(pts) >= 5 else ls[:60])
        except Exception:
            pass
        if not tree_items:
            tree_items = [f"{name} ({size_bytes / (1024*1024):.2f} MiB 归档容器)"]
        outline_extra.extend(tree_items[:5])
        sp_arch = {
            "kind": "archive_tree",
            "title": f"{name}（{entry_cnt or len(tree_items)} 个归档条目）",
            "subtitle": f"压缩体积 {size_bytes / 1024:,.1f} KiB" + (f" · 原始体积 {uncomp_bytes / (1024*1024):,.2f} MiB" if uncomp_bytes else ""),
            "tree": tree_items[:10],
            "entry_count": entry_cnt or len(tree_items),
            "rows": [
                ["条目总数", f"{entry_cnt or len(tree_items)} 项"],
                ["压缩后体积", f"{size_bytes:,} B"],
            ],
            "badges": [fmt_info["badge"], f"{entry_cnt or len(tree_items)} 项"],
        }
        return sp_arch, outline_extra, None, None, None, extracted_txt_out or "\n".join(tree_items[:6])

    # 3. Scientific Tensors & HDF5 / MATLAB (.npz, .npy, .mat, .h5, .hdf5, .nc)
    if ext_l in (".npz", ".npy", ".mat", ".h5", ".hdf5", ".nc"):
        t_rows: list[list[str]] = []
        if ext_l in (".npy", ".npz"):
            schema = extract_npy_npz_summary(abs_path, ext_l)
            for a in (schema.get("arrays") or [])[:8]:
                shp_s = "×".join(str(x) for x in a["shape"]) or "scalar"
                t_rows.append([str(a["name"])[:28], f"({shp_s}) · {a['dtype']}"])
        elif ext_l in (".h5", ".hdf5") or (ext_l == ".mat"):
            try:
                with abs_path.open("rb") as f:
                    hd128 = f.read(128)
                if hd128.startswith(b"\x89HDF") or ext_l in (".h5", ".hdf5"):
                    import h5py

                    with h5py.File(str(abs_path), "r") as hf:
                        def _visit_h5(k_path: str, obj: Any) -> None:
                            if len(t_rows) >= 8:
                                return
                            if hasattr(obj, "shape") and hasattr(obj, "dtype"):
                                shp_s = "×".join(str(x) for x in obj.shape) or "scalar"
                                t_rows.append([k_path[-32:], f"({shp_s}) · {obj.dtype}"])

                        hf.visititems(_visit_h5)
                elif hd128.startswith(b"MATLAB"):
                    hdr_m = hd128[:116].decode("ascii", errors="ignore").strip()
                    t_rows.append(["MATLAB Header", hdr_m[:54]])
            except Exception:
                pass
        if not t_rows:
            t_rows = [["容器格式", fmt_info["description_cn"]], ["文件体积", f"{size_bytes:,} B"]]
        outline_extra.extend(f"{k}: {v}" for k, v in t_rows[:5])
        sp_ten = {
            "kind": "tensor_schema",
            "title": f"{name}（{len(t_rows)} 项张量/数据集）",
            "subtitle": fmt_info["description_cn"],
            "rows": t_rows,
            "badges": [fmt_info["badge"], f"{len(t_rows)} Arrays"],
        }
        return sp_ten, outline_extra, None, None, None, extracted_txt_out or "\n".join(outline_extra)

    # 4. SQLite & Oxford AZtec EDS Databases (.oipx, .sqlite, .sqlite3, .db)
    if ext_l in (".oipx", ".sqlite", ".sqlite3", ".db"):
        db_rows: list[list[str]] = []
        if ext_l == ".oipx":
            _, o_info = extract_oipx_summary_and_image(abs_path)
            db_rows = [
                ["实验样品", ", ".join(o_info.get("samples") or [])[:42] or Path(name).stem],
                ["电镜视场图像", f"{o_info.get('electron_images', 0)} 幅"],
                ["EDS 能谱条数", f"{o_info.get('edx_spectra', 0)} 条"],
                ["检出元素", ", ".join(o_info.get("elements") or [])[:46] or "—"],
                ["内部数据表", f"{len(o_info.get('tables') or [])} 张 SQLite 表"],
            ]
        else:
            try:
                c_ro = sqlite3.connect(f"file:{abs_path.as_posix()}?mode=ro", uri=True, timeout=1.5)
                try:
                    tbls = [str(r[0]) for r in c_ro.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 10;").fetchall()]
                    for tn in tbls[:6]:
                        cnt_t = int(c_ro.execute(f'SELECT COUNT(*) FROM "{tn}";').fetchone()[0])
                        db_rows.append([tn[:28], f"{cnt_t:,} 行记录"])
                finally:
                    c_ro.close()
            except Exception:
                pass
        if not db_rows:
            db_rows = [["数据库文件", name], ["文件大小", f"{size_bytes:,} B"]]
        outline_extra.extend(f"{k}: {v}" for k, v in db_rows[:5])
        sp_db = {
            "kind": "sqlite_spec",
            "title": name,
            "subtitle": fmt_info["description_cn"],
            "rows": db_rows,
            "badges": [fmt_info["badge"], "SQLite Read-Only"],
        }
        return sp_db, outline_extra, None, None, None, extracted_txt_out or "\n".join(outline_extra)

    # 5. COMSOL (.mph), Origin (.opju/.oggu/.opj), Word (.docx/.doc/.rtf), Jupyter (.ipynb), Legacy (.ppt)
    if ext_l == ".mph":
        _, m_meta = extract_mph_summary_and_image(abs_path)
        m_rows = [
            ["COMSOL 版本", m_meta.get("comsolVersion") or m_meta.get("version") or "COMSOL"],
            ["模型状态", m_meta.get("nodeType") or "多物理场模型"],
            ["最近求解耗时", m_meta.get("lastComputationTime") or "—"],
            ["网格/解数据流", f"{m_meta.get('mesh_bins', 0)} 个 .mphbin"],
        ]
        outline_extra.extend(f"{k}: {v}" for k, v in m_rows)
        return (
            {"kind": "cad_spec", "title": m_meta.get("title") or name, "subtitle": m_meta.get("description") or fmt_info["description_cn"], "rows": m_rows, "badges": ["COMSOL", f"{m_meta.get('mesh_bins', 0)} bins"]},
            outline_extra, None, None, None, extracted_txt_out or "\n".join(outline_extra),
        )

    if ext_l in (".opju", ".oggu", ".opj"):
        op_pngs, op_books = extract_origin_previews_and_meta(abs_path)
        pc_op = len(op_pngs) if len(op_pngs) >= 1 else None
        op_rows = [["内嵌曲线预览图", f"{len(op_pngs)} 幅"], ["工作簿/图窗对象", ", ".join(op_books[:6]) or Path(name).stem]]
        outline_extra.extend(f"{k}: {v}" for k, v in op_rows)
        return (
            {"kind": "cad_spec", "title": name, "subtitle": fmt_info["description_cn"], "rows": op_rows, "badges": [fmt_info["badge"], f"{len(op_pngs)} Figs"]},
            outline_extra, pc_op, None, None, extracted_txt_out or "\n".join(outline_extra),
        )

    if ext_l == ".ipynb":
        nb_figs, nb_meta = extract_ipynb_figures_and_outline(abs_path)
        pc_nb = len(nb_figs) if len(nb_figs) >= 1 else None
        nb_lines = [f"# {h}" for h in (nb_meta.get("headings") or [])[:5]] + list((nb_meta.get("code_samples") or [])[:4])
        nb_rows = [
            ["代码 / 文档单元", f"{nb_meta.get('code_cells', 0)} code · {nb_meta.get('md_cells', 0)} markdown"],
            ["内嵌输出图表", f"{len(nb_figs)} 幅"],
        ]
        outline_extra.extend(nb_lines[:5] or [f"{k}: {v}" for k, v in nb_rows])
        return (
            {"kind": "doc_outline", "title": name, "subtitle": fmt_info["description_cn"], "rows": nb_rows, "lines": nb_lines[:8], "badges": ["IPYNB", f"{len(nb_figs)} Plots"]},
            outline_extra, pc_nb, None, None, extracted_txt_out or "\n".join(outline_extra),
        )

    if ext_l in (".docx", ".doc", ".rtf"):
        doc_paras: list[str] = []
        media_cnt = 0
        tbl_cnt = 0
        try:
            if ext_l == ".docx":
                with zipfile.ZipFile(str(abs_path), "r") as zf:
                    nl_d = zf.namelist()
                    media_cnt = sum(1 for n in nl_d if n.startswith("word/media/"))
                    if "word/document.xml" in nl_d:
                        root_w = ET.fromstring(zf.read("word/document.xml"))
                        for el in root_w.iter():
                            tg = el.tag.split("}")[-1]
                            if tg == "tbl":
                                tbl_cnt += 1
                            elif tg == "p" and len(doc_paras) < 10:
                                p_txt = "".join(t.text or "" for t in el.iter() if (t.tag.endswith("}t") or t.tag == "t")).strip()
                                p_txt = re.sub(r"\s+", " ", p_txt)
                                if len(p_txt) >= 3 and p_txt not in doc_paras:
                                    doc_paras.append(p_txt[:96])
            elif ext_l == ".doc":
                raw_doc = abs_path.read_bytes()[:262_144]
                for m_u16 in re.finditer(rb"(?:[\x20-\x7e]\x00){6,60}", raw_doc):
                    s16 = m_u16.group(0).decode("utf-16-le", errors="ignore").strip()
                    if s16 and not any(k in s16.lower() for k in ("microsoft", "normal.dot", "times new roman", "arial", "calibri")):
                        if s16 not in doc_paras:
                            doc_paras.append(s16[:90])
                            if len(doc_paras) >= 8:
                                break
            elif ext_l == ".rtf":
                raw_rtf = abs_path.read_bytes()[:32_768].decode("latin-1", errors="ignore")
                stripped = re.sub(r"\\[a-zA-Z]+\d*\s?|[{}]", " ", raw_rtf)
                for ln in stripped.splitlines():
                    ls = re.sub(r"\s+", " ", ln).strip()
                    if len(ls) >= 4:
                        doc_paras.append(ls[:90])
                        if len(doc_paras) >= 8:
                            break
        except Exception:
            pass
        if not doc_paras and extracted_txt_out:
            doc_paras = [ln.strip()[:90] for ln in extracted_txt_out.splitlines() if len(ln.strip()) >= 3][:8]
        d_rows = [["正文摘录数", f"{len(doc_paras)} 段"]]
        if media_cnt:
            d_rows.append(["内嵌插图", f"{media_cnt} 幅"])
        if tbl_cnt:
            d_rows.append(["文档表格", f"{tbl_cnt} 张"])
        outline_extra.extend(doc_paras[:5] or [f"{name} ({size_bytes // 1024:,} KiB Word 文档)"])
        return (
            {"kind": "doc_outline", "title": name, "subtitle": fmt_info["description_cn"], "rows": d_rows, "lines": doc_paras[:8], "badges": [fmt_info["badge"], f"{media_cnt} 图" if media_cnt else f"{size_bytes // 1024} KiB"]},
            outline_extra, None, None, None, extracted_txt_out or "\n".join(doc_paras[:6]),
        )

    # 6. Read head 24 KiB once for Crystal/DFT/MD, CAD/STEP, CSV/Curves, Source Code, Configs, and Binary Header inspection!
    try:
        with abs_path.open("rb") as f:
            head_raw = f.read(24_576)
    except Exception:
        head_raw = b""

    is_binary_head = bool(
        head_raw.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"%PDF", b"8BPS", b"\x89HDF", b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"JM\x01\x00"))
        or (b"\x00" in head_raw[:1024] and not head_raw.startswith((b"\xff\xfe", b"\xfe\xff")))
    )

    if family == "crystal_structure" and not is_binary_head:
        c_info = extract_crystal_unit_cell(abs_path, name, ext_l)
        c_rows: list[list[str]] = []
        if c_info.get("formula"):
            c_rows.append(["化学组成", str(c_info["formula"])])
        if c_info.get("cell_summary"):
            c_rows.append(["晶胞常数", str(c_info["cell_summary"])])
        if c_info.get("space_group"):
            c_rows.append(["空间群", str(c_info["space_group"])])
        if c_info.get("natoms"):
            c_rows.append(["原子总数", f"{c_info['natoms']} atoms"])
        txt_c = head_raw.decode("utf-8", errors="ignore")
        c_lines = [ln.strip()[:84] for ln in txt_c.splitlines() if ln.strip()][:8]
        line_count_out = _count_text_lines_fast(abs_path, size_bytes, head_raw)
        outline_extra.extend([f"{k}: {v}" for k, v in c_rows] or c_lines[:5])
        return (
            {"kind": "crystal_spec", "title": name, "subtitle": c_info.get("formula") or fmt_info["description_cn"], "rows": c_rows or [["文件行数", f"{line_count_out} 行"]], "lines": c_lines, "badges": [fmt_info["badge"]]},
            outline_extra, None, line_count_out, None, extracted_txt_out or "\n".join(c_lines[:6]),
        )

    if family == "cad_3d":
        cad_rows: list[list[str]] = []
        cad_lines: list[str] = []
        if not is_binary_head:
            txt_cad = head_raw.decode("utf-8", errors="ignore")
            line_count_out = _count_text_lines_fast(abs_path, size_bytes, head_raw)
            m_fn = re.search(r"FILE_NAME\s*\(\s*'([^']*)'", txt_cad)
            m_sc = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']*)'", txt_cad)
            n_ent = len(re.findall(r"#\d+\s*=", txt_cad))
            if m_fn:
                cad_rows.append(["ISO 模型名", m_fn.group(1)[:36]])
            if m_sc:
                cad_rows.append(["CAD 交换标准", m_sc.group(1)[:36]])
            if n_ent:
                cad_rows.append(["头部几何实体", f"{n_ent}+ 个拓扑节点"])
            cad_lines = [ln.strip()[:80] for ln in txt_cad.splitlines() if ln.strip()][:6]
        else:
            sib_step = next((p.name for sx in (".STEP", ".step", ".stp", ".DXF", ".dxf") for p in [abs_path.with_suffix(sx)] if p.exists() and p != abs_path), None)
            cad_rows.append(["三维 CAD 容器", "SolidWorks 复合特征流 (OLE2/GNF)" if head_raw.startswith(b"\xd0\xcf\x11\xe0") else fmt_info["description_cn"]])
            cad_rows.append(["文件体积", f"{size_bytes / 1024:,.1f} KiB"])
            if sib_step:
                cad_rows.append(["同目录交换几何", sib_step])
        outline_extra.extend(f"{k}: {v}" for k, v in cad_rows)
        return (
            {"kind": "cad_spec", "title": name, "subtitle": fmt_info["description_cn"], "rows": cad_rows, "lines": cad_lines, "badges": [fmt_info["badge"]]},
            outline_extra, None, line_count_out, None, extracted_txt_out or "\n".join(outline_extra),
        )

    # 7. Universal Readable Text / Source Code / DFT-MD Inputs / JSON / YAML / BibTeX / HTML / Dotfiles
    if not is_binary_head and head_raw:
        if head_raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            txt_u = head_raw.decode("utf-16", errors="replace")
        else:
            try:
                txt_u = head_raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                txt_u = head_raw.decode("gb18030", errors="replace")

        line_count_out = _count_text_lines_fast(abs_path, size_bytes, head_raw)
        non_empty = [ln.rstrip() for ln in txt_u.splitlines() if ln.strip()]
        code_lines = [ln[:96] for ln in non_empty[:12]]
        kv_rows: list[list[str]] = []

        if ext_l == ".json" and size_bytes <= 2 * 1024 * 1024:
            try:
                j_obj = json.loads(abs_path.read_bytes().decode("utf-8-sig", errors="replace"))
                if isinstance(j_obj, dict):
                    for jk in list(j_obj.keys())[:5]:
                        jv = j_obj[jk]
                        jv_s = f"[{len(jv)} items]" if isinstance(jv, list) else (f"{{{len(jv)} keys}}" if isinstance(jv, dict) else str(jv)[:42])
                        kv_rows.append([str(jk)[:26], jv_s])
                elif isinstance(j_obj, list):
                    kv_rows.append(["JSON 数组长度", f"{len(j_obj)} 条记录"])
            except Exception:
                pass
        elif ext_l in (".html", ".htm"):
            m_t = re.search(r"<title[^>]*>([^<]+)</title>", txt_u, re.IGNORECASE)
            if m_t:
                kv_rows.append(["网页标题", re.sub(r"\s+", " ", m_t.group(1)).strip()[:54]])
        elif ext_l == ".bib":
            entries_b = re.findall(r"@\w+\s*\{\s*([^,\s]+)", txt_u)
            if entries_b:
                kv_rows.append(["BibTeX 文献条目", ", ".join(entries_b[:5])[:54]])

        kind_t = "table" if family == "curve_table" else ("crystal_spec" if family in ("dft_quantum", "md_trajectory") else "code")
        outline_extra.extend([f"{k}: {v}" for k, v in kv_rows[:3]] + [ln.strip()[:92] for ln in non_empty[:5]])
        sp_code = {
            "kind": kind_t,
            "title": name,
            "subtitle": f"{fmt_info['description_cn']} · 共 {line_count_out:,} 行",
            "language": ext_l.lstrip(".") or fmt_info["badge"].lower(),
            "rows": kv_rows or None,
            "lines": code_lines,
            "badges": [fmt_info["badge"], f"{line_count_out:,} 行"],
        }
        return sp_code, outline_extra[:6], None, line_count_out, None, extracted_txt_out or "\n".join(code_lines[:8])

    # 8. Binary Executables, Shared Libraries, JVM Classes, Fonts, & Arbitrary Binary Containers (`kind="binary_header"`)
    sig_desc = "二进制数据容器"
    arch_desc = f"{size_bytes:,} B"
    if head_raw.startswith(b"MZ"):
        sig_desc = "Windows PE 可执行组件 / 动态链接库"
        try:
            pe_off = _struct.unpack_from("<I", head_raw, 0x3C)[0]
            if pe_off + 6 <= len(head_raw) and head_raw[pe_off : pe_off + 4] == b"PE\x00\x00":
                mach = _struct.unpack_from("<H", head_raw, pe_off + 4)[0]
                arch_desc = {0x8664: "x86-64 (64-bit)", 0x014C: "x86 (32-bit)", 0xAA64: "ARM64"}.get(mach, f"COFF 0x{mach:04x}")
        except Exception:
            pass
    elif head_raw.startswith(b"\xca\xfe\xba\xbe") and len(head_raw) >= 8:
        maj_v = _struct.unpack_from(">H", head_raw, 6)[0]
        sig_desc = "Java JVM 编译字节码 (.class)"
        arch_desc = f"Java SE {max(1, maj_v - 44)} (class v{maj_v})"
    elif head_raw.startswith(b"JM\x01\x00"):
        sig_desc = "Java JDK 模块归档包 (JMOD)"
    elif head_raw.startswith((b"\x00\x01\x00\x00", b"OTTO", b"ttcf")):
        sig_desc = "TrueType / OpenType 矢量字库"
    elif head_raw.startswith(b"\xd0\xcf\x11\xe0"):
        sig_desc = "Microsoft OLE2 复合文档容器"
    elif head_raw.startswith(b"PK\x03\x04"):
        sig_desc = "ZIP 压缩封装容器"
    elif head_raw.startswith(b"\x89HDF"):
        sig_desc = "HDF5 科学分层数据容器"
    elif head_raw.startswith(b"%PDF"):
        sig_desc = "PDF 便携式文档"
    elif head_raw:
        sig_desc = f"二进制头部 0x{head_raw[:8].hex().upper()}"

    b_rows = [
        ["格式分类", fmt_info["description_cn"]],
        ["二进制签名", sig_desc],
        ["架构 / 规格", arch_desc],
        ["文件大小", f"{size_bytes:,} B ({size_bytes / 1024:,.1f} KiB)"],
    ]
    outline_extra.extend(f"{k}: {v}" for k, v in b_rows[:4])
    sp_bin = {
        "kind": "binary_header",
        "title": name,
        "subtitle": fmt_info["description_cn"],
        "rows": b_rows,
        "badges": [fmt_info["badge"], arch_desc[:16]],
    }
    return sp_bin, outline_extra, None, None, None, extracted_txt_out or "\n".join(outline_extra)


_RE_NUMERIC_TXT_LINE = re.compile(r"^[\s,;|\t+\-0-9.eE()/\[\]]+$")


def _extract_prose_doc_payload(
    abs_path: Path,
    *,
    name: str,
    ext_l: str,
    fmt_family: str,
    size_bytes: int,
    db_preview: str,
) -> tuple[str, list[dict[str, Any]], int] | None:
    """Read up to 28 KiB (<1.5 ms) and convert Markdown/RST/LaTeX/HTML/prose-TXT into up to 12,000 chars of clean Markdown + TOC headings."""
    import html as _html

    is_explicit_prose = ext_l in (".md", ".markdown", ".rst", ".cff", ".tex", ".html", ".htm") or (
        fmt_family == "markdown_note" and ext_l not in OFFICE_PAGED_DOC_EXTS and ext_l != ".pdf"
    )
    if not is_explicit_prose and ext_l != ".txt":
        return None

    raw_bytes = b""
    if abs_path.exists() and abs_path.is_file() and size_bytes > 0:
        try:
            with abs_path.open("rb") as f:
                raw_bytes = f.read(28_672)
        except Exception:
            raw_bytes = b""

    if raw_bytes:
        if raw_bytes.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"%PDF", b"\x89HDF", b"MZ", b"\x7fELF")):
            return None
        if b"\x00" in raw_bytes[:1024] and not raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            return None
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            raw_txt = raw_bytes.decode("utf-16", errors="replace")
        else:
            try:
                raw_txt = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                raw_txt = raw_bytes.decode("gb18030", errors="replace")
        line_cnt = _count_text_lines_fast(abs_path, size_bytes, raw_bytes)
    elif db_preview.strip():
        raw_txt = db_preview
        line_cnt = max(1, len(raw_txt.splitlines()))
    else:
        if is_explicit_prose:
            stub = f"# {name}\n\n（空文档或尚未写入正文 · {size_bytes:,} B）"
            return stub, [{"level": 1, "text": name, "line": 1}], 0
        return None

    raw_txt = raw_txt.replace("\r\n", "\n").replace("\r", "\n")

    # Distinguish prose `.txt` from numeric spectrum/tabular `.txt`!
    if ext_l == ".txt" and not is_explicit_prose:
        sample_nonempty = [
            ln.strip()
            for ln in raw_txt.splitlines()
            if ln.strip() and not ln.lstrip().startswith(("#", "%", "//"))
        ][:18]
        if not sample_nonempty:
            return None
        num_rows = sum(1 for ln in sample_nonempty if _RE_NUMERIC_TXT_LINE.match(ln) and any(ch.isdigit() for ch in ln))
        if len(sample_nonempty) >= 3 and (num_rows / float(len(sample_nonempty))) >= 0.55:
            return None

    body_md = raw_txt

    if ext_l == ".rst":
        rst_lines = body_md.splitlines()
        conv_rst: list[str] = []
        i_r = 0
        while i_r < len(rst_lines):
            cur_l = rst_lines[i_r]
            nxt_l = rst_lines[i_r + 1].strip() if (i_r + 1) < len(rst_lines) else ""
            if (
                cur_l.strip()
                and len(nxt_l) >= max(3, len(cur_l.strip()) - 2)
                and len(set(nxt_l)) == 1
                and nxt_l[0] in "=-~^\"`#*+"
            ):
                ch_u = nxt_l[0]
                lvl_s = "#" if ch_u in ("=", "*") else ("##" if ch_u in ("-", "#") else "###")
                conv_rst.append(f"{lvl_s} {cur_l.strip()}")
                i_r += 2
                continue
            cur_c = re.sub(r"``([^`]+)``", r"`\1`", cur_l)
            cur_c = re.sub(r":(?:ref|func|class|mod|meth|attr|doc):`([^`<]+)(?:\s*<[^>]+>)?`", r"`\1`", cur_c)
            m_adm = re.match(r"^\s*\.\.\s+(note|warning|important|tip)::\s*(.*)$", cur_c, re.IGNORECASE)
            if m_adm:
                conv_rst.append(f"> **{m_adm.group(1).capitalize()}:** {m_adm.group(2)}")
            else:
                conv_rst.append(cur_c)
            i_r += 1
        body_md = "\n".join(conv_rst)

    elif ext_l == ".tex":
        # Keep title/author before \begin{document}, strip heavy macro preamble noise
        m_title = re.search(r"\\title(?:\[[^\]]*\])?\{([^}]+)\}", body_md)
        m_author = re.search(r"\\author(?:\[[^\]]*\])?\{([^}]+)\}", body_md)
        if "\\begin{document}" in body_md:
            body_md = body_md.split("\\begin{document}", 1)[1]
        if "\\end{document}" in body_md:
            body_md = body_md.split("\\end{document}", 1)[0]
        header_pre: list[str] = []
        if m_title:
            t_clean = re.sub(r"\\[a-zA-Z]+\s*|[{}]", " ", m_title.group(1)).strip()
            if t_clean:
                header_pre.append("# " + " ".join(t_clean.split()))
        if m_author:
            a_clean = re.sub(r"\\[a-zA-Z]+\s*|[{}]", " ", m_author.group(1)).strip()
            if a_clean:
                header_pre.append("*" + " ".join(a_clean.split())[:180] + "*")

        tex_lines: list[str] = []
        for ln in body_md.splitlines():
            ls = ln.strip()
            if ls.startswith("%"):
                continue
            # Strip inline unescaped % comments
            ln_nc = re.sub(r"(?<!\\)%.*$", "", ln)
            ln_nc = re.sub(r"\\section\*?\{([^}]+)\}", r"\n# \1\n", ln_nc)
            ln_nc = re.sub(r"\\subsection\*?\{([^}]+)\}", r"\n## \1\n", ln_nc)
            ln_nc = re.sub(r"\\subsubsection\*?\{([^}]+)\}", r"\n### \1\n", ln_nc)
            ln_nc = re.sub(r"\\paragraph\*?\{([^}]+)\}", r"**\1** ", ln_nc)
            ln_nc = re.sub(r"\\textbf\{([^}]+)\}", r"**\1**", ln_nc)
            ln_nc = re.sub(r"\\(?:textit|emph)\{([^}]+)\}", r"*\1*", ln_nc)
            ln_nc = re.sub(r"\\texttt\{([^}]+)\}", r"`\1`", ln_nc)
            ln_nc = re.sub(r"^\s*\\item\b\s*", "- ", ln_nc)
            ln_nc = re.sub(r"\\(?:begin|end)\{(?:itemize|enumerate|abstract|figure|table|center)\}(?:\[[^\]]*\])?", "", ln_nc)
            ln_nc = re.sub(r"\\(?:label|maketitle|centering)\b(?:\{[^}]*\})?", "", ln_nc)
            tex_lines.append(ln_nc)
        joined_tex = "\n".join(tex_lines).strip()
        body_md = ("\n\n".join(header_pre) + "\n\n" + joined_tex).strip() if header_pre else joined_tex

    elif ext_l in (".html", ".htm"):
        m_ht = re.search(r"<title[^>]*>([^<]+)</title>", body_md, re.IGNORECASE)
        page_title = re.sub(r"\s+", " ", _html.unescape(m_ht.group(1))).strip() if m_ht else ""
        script_cnt = len(re.findall(r"<script\b", body_md, re.IGNORECASE))
        canvas_cnt = len(re.findall(r"<canvas\b", body_md, re.IGNORECASE))
        cleaned_h = re.sub(r"<(script|style|svg|head)\b[^>]*>.*?</\1>", " ", body_md, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<script\b[^>]*>.*$", " ", cleaned_h, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<h1[^>]*>(.*?)</h1>", r"\n# \1\n", cleaned_h, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<h2[^>]*>(.*?)</h2>", r"\n## \1\n", cleaned_h, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<h3[^>]*>(.*?)</h3>", r"\n### \1\n", cleaned_h, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<li[^>]*>(.*?)</li>", r"\n- \1", cleaned_h, flags=re.IGNORECASE | re.DOTALL)
        cleaned_h = re.sub(r"<(?:p|div|section|article|tr|br)\b[^>]*>", "\n", cleaned_h, flags=re.IGNORECASE)
        cleaned_h = re.sub(r"<[^>]+>", " ", cleaned_h)
        cleaned_h = _html.unescape(cleaned_h)
        h_lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned_h.splitlines()]
        h_lines = [ln for ln in h_lines if ln]
        prose_h = "\n\n".join(h_lines)
        if page_title and not prose_h.startswith("# "):
            prose_h = f"# {page_title}\n\n" + prose_h
        if len(prose_h.strip()) < 60:
            prose_h = (
                f"# {page_title or name}\n\n"
                f"- **交互网页应用**：包含 {canvas_cnt} 个 WebGL/Canvas 画布组件与 {script_cnt} 个前端脚本模块\n"
                f"- **文件体积**：{size_bytes / 1024:,.1f} KiB"
                + (f"\n\n{prose_h.strip()}" if prose_h.strip() else "")
            )
        body_md = prose_h

    # Collapse excessive blank lines & cap cleanly at 12,000 characters on a line boundary
    body_md = re.sub(r"\n{4,}", "\n\n\n", body_md).strip()
    if len(body_md) > 12_000:
        cut = body_md[:12_000]
        nl_last = cut.rfind("\n")
        if nl_last > 8_000:
            cut = cut[:nl_last]
        body_md = cut.rstrip()

    if not body_md:
        body_md = f"# {name}\n\n（空文档 · {size_bytes:,} B）"

    # Extract Markdown TOC headings (`# / ## / ###`), skipping fenced ``` code blocks
    headings: list[dict[str, Any]] = []
    in_fence = False
    md_lines = body_md.splitlines()
    for idx_l, ln in enumerate(md_lines, start=1):
        ls = ln.strip()
        if ls.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m_h = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", ls)
        if m_h:
            h_txt = re.sub(r"[*_`]+", "", m_h.group(2)).strip()
            if h_txt:
                headings.append({"level": min(3, len(m_h.group(1))), "text": h_txt[:96], "line": idx_l})
                if len(headings) >= 24:
                    break

    return body_md, headings, line_cnt


def query_file_peek_by_path(
    conn: sqlite3.Connection,
    *,
    rel_path: str | None = None,
    abs_path: str | None = None,
    q: str | None = None,
) -> dict[str, Any] | None:
    """Resolve `rel_path` or `abs_path` in `<1 ms` via `sqlite_autoindex_files_2` and return `query_file_peek`."""
    rp = (rel_path or "").strip().replace("\\", "/").lstrip("/")
    ap = (abs_path or "").strip()
    frow = None
    if rp:
        frow = conn.execute(
            "SELECT id FROM files WHERE workspace_id = ? AND rel_path = ? AND is_excluded = 0 LIMIT 1;",
            (DEFAULT_CORPUS_WORKSPACE_ID, rp),
        ).fetchone()
        if frow is None:
            frow = conn.execute(
                "SELECT id FROM files WHERE rel_path = ? AND is_excluded = 0 LIMIT 1;",
                (rp,),
            ).fetchone()
    if frow is None and ap:
        ap_norm = ap.replace("/", "\\")
        frow = conn.execute(
            "SELECT id FROM files WHERE abs_path = ? AND is_excluded = 0 LIMIT 1;",
            (ap_norm,),
        ).fetchone()
        if frow is None:
            # Try stripping workspace root prefix to hit indexed `rel_path`!
            for wr in conn.execute("SELECT id, root_path FROM workspaces WHERE enabled = 1;").fetchall():
                rt = str(wr["root_path"] or "").replace("\\", "/").rstrip("/")
                ap_sl = ap.replace("\\", "/")
                if rt and ap_sl.lower().startswith(rt.lower() + "/"):
                    sub_rel = ap_sl[len(rt) + 1 :]
                    frow = conn.execute(
                        "SELECT id FROM files WHERE workspace_id = ? AND rel_path = ? AND is_excluded = 0 LIMIT 1;",
                        (str(wr["id"]), sub_rel),
                    ).fetchone()
                    if frow is not None:
                        break
    if frow is None:
        return None
    return query_file_peek(conn, str(frow["id"]), q=q)


def query_file_peek(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    q: str | None = None,
) -> dict[str, Any] | None:
    """Instant (<15 ms) zero-blank hover peek payload across all 347 extensions & 78,251 files."""
    frow = conn.execute(
        """
        SELECT f.*, p.name AS project_name
        FROM files f
        LEFT JOIN projects p ON p.id = f.project_id
        WHERE f.id = ? AND f.is_excluded = 0;
        """,
        (file_id,),
    ).fetchone()
    if frow is None:
        # Cross-ID fallback if caller passed `media_assets.id` or `ppt_slides.id`
        m_alt = conn.execute("SELECT file_id FROM media_assets WHERE id = ? LIMIT 1;", (file_id,)).fetchone()
        if m_alt is not None:
            return query_file_peek(conn, str(m_alt["file_id"]), q=q)
        s_alt = conn.execute("SELECT file_id FROM ppt_slides WHERE id = ? LIMIT 1;", (file_id,)).fetchone()
        if s_alt is not None:
            return query_file_peek(conn, str(s_alt["file_id"]), q=q)
        return None

    rel_path = str(frow["rel_path"] or "")
    excluded, _ = is_privacy_excluded(rel_path)
    if excluded:
        return None

    name = str(frow["name"] or "")
    ext_s = str(frow["ext"] or "")
    ext_l = normalize_ext(ext_s, name)
    abs_p_str = str(frow["abs_path"] or "")
    abs_p = Path(abs_p_str) if abs_p_str else Path("")
    size_b = int(frow["size_bytes"] or 0)
    fmt_info = resolve_file_format(name, ext_s, rel_path)
    deliv_role, role_badge, human_sum = infer_file_role_and_summary(frow)
    p_kind = infer_preview_kind(ext_l, name)

    media_id: str | None = None
    if ext_l in (".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".svg", ".emd", ".h5oina", ".psd"):
        mrow = conn.execute("SELECT id FROM media_assets WHERE file_id = ? LIMIT 1;", (file_id,)).fetchone()
        if mrow is not None:
            media_id = str(mrow["id"])

    slide_thumbs: list[dict[str, Any]] = []
    if ext_l == ".pptx":
        srows = conn.execute(
            "SELECT slide_no, title FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;",
            (file_id,),
        ).fetchall()
        by_sno: dict[int, str] = {}
        for sr in srows:
            sno = int(sr["slide_no"])
            st = clean_inline_text(str(sr["title"] or ""), 90)
            if not st or re.match(r"^\d{1,3}$", st):
                st = f"Slide #{sno}"
            by_sno[sno] = st

        pptx_cnt_fn = getattr(_thumb_engine_mod, "get_pptx_slide_count", None)
        disk_pptx_cnt = 0
        if callable(pptx_cnt_fn) and abs_p.is_file():
            try:
                disk_pptx_cnt = int(pptx_cnt_fn(abs_p) or 0)
            except Exception:
                disk_pptx_cnt = 0
        elif abs_p.is_file():
            try:
                import zipfile

                with zipfile.ZipFile(str(abs_p), "r") as zf:
                    disk_pptx_cnt = sum(
                        1 for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")
                    )
            except Exception:
                disk_pptx_cnt = 0

        total_slides = max(
            len(by_sno),
            max(by_sno.keys(), default=0),
            disk_pptx_cnt,
            int(frow["page_count"] or 0),
            1,
        )
        for sno in range(1, total_slides + 1):
            st = by_sno.get(sno) or (clean_inline_text(Path(name).stem, 90) if sno == 1 and not by_sno else f"Slide #{sno}")
            slide_thumbs.append(
                {
                    "slide_no": sno,
                    "title": st,
                    "thumb_url": f"/api/slides/{file_id}/{sno}/thumb",
                }
            )
        if "(已索引" in human_sum or human_sum.startswith("Presentation ("):
            titles_clean = [s["title"] for s in slide_thumbs if not s["title"].startswith("Slide #")]
            if titles_clean:
                human_sum = f"学术汇报 PPT（共 {total_slides} 页）：涵盖 {'；'.join(titles_clean[:3])}"[:240]
    elif ext_l == ".ppt":
        # Route `.ppt` slide_thumbs through universal `/api/files/{id}/thumb?page=N` so both OOXML & OLE2 `.ppt` render 200 WebP!
        ppt_cnt = int(frow["page_count"] or 0) or 1
        try:
            import zipfile

            if abs_p.is_file() and abs_p.open("rb").read(4) == b"PK\x03\x04":
                with zipfile.ZipFile(str(abs_p), "r") as zf:
                    ppt_cnt = max(
                        ppt_cnt,
                        sum(1 for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                    )
        except Exception:
            pass
        for sno in range(1, max(1, ppt_cnt) + 1):
            slide_thumbs.append(
                {
                    "slide_no": sno,
                    "title": f"Slide #{sno}",
                    "thumb_url": f"/api/files/{file_id}/thumb?w=420&page={sno}&v={THUMB_CACHE_GEN}",
                }
            )

    match_locations: list[dict[str, Any]] = []
    query_clean = (q or "").strip()
    sdoc_body = ""
    sdoc_abs = human_sum
    if query_clean:
        srow = conn.execute(
            "SELECT title, abstract, body FROM search_docs WHERE entity_kind = 'file' AND entity_id = ? LIMIT 1;",
            (file_id,),
        ).fetchone()
        if srow is not None:
            sdoc_body = str(srow["body"] or "")
            sdoc_abs = str(srow["abstract"] or human_sum)
        else:
            sdoc_body = str(frow["extracted_text_preview"] or "")
        sig = extract_query_signals(query_clean)
        toks = list(dict.fromkeys(sig["alloy_tokens"] + sig["uni_tokens"] + sig["tri_terms"]))
        match_locations = extract_match_locations(
            entity_kind="file",
            ext=ext_l,
            title=name,
            abstract=sdoc_abs,
            body=sdoc_body,
            query=query_clean,
            tokens=toks,
            max_locations=4,
        )

    matched_page = next((int(loc["page"]) for loc in match_locations if loc.get("page")), None)
    thumb_url = make_file_thumb_url(
        file_id, ext_l, fallback_name=name, width=480, page=matched_page
    )

    text_outline: list[str] = []
    meta_obj = _jloads(frow["metadata_json"], {})
    if not isinstance(meta_obj, dict):
        meta_obj = {}
    if isinstance(meta_obj.get("headings"), list):
        text_outline.extend(f"§ {clean_inline_text(str(h), 90)}" for h in meta_obj["headings"][:5] if str(h).strip())
    elif isinstance(meta_obj.get("symbols"), list) and meta_obj["symbols"]:
        text_outline.append("定义符号: " + ", ".join(str(s) for s in meta_obj["symbols"][:8]))
    elif isinstance(meta_obj.get("sheets"), list):
        for sh in meta_obj["sheets"][:4]:
            if isinstance(sh, dict) and sh.get("name"):
                hdrs = ", ".join(str(x) for x in (sh.get("headers") or [])[:5])
                text_outline.append(f"表 [{sh['name']}]: {hdrs}"[:100])
    elif meta_obj.get("header"):
        text_outline.append("表头字段: " + clean_inline_text(str(meta_obj["header"]), 100))

    db_preview_str = str(frow["extracted_text_preview"] or sdoc_body[:900] or "")
    if len(text_outline) < 4 and db_preview_str:
        cleaned_p = re.sub(r"\[p\.\d+\]\s*", "", db_preview_str)
        for ln in cleaned_p.splitlines():
            cl = clean_anchor_text(ln, max_len=96, preserve_newlines=False)
            if len(cl) >= 4 and cl not in text_outline:
                text_outline.append(cl)
                if len(text_outline) >= 5:
                    break

    # Prose Document Reader fast path (#183: `.md`, `.rst`, `.tex`, `.html`, `README*`, `LICENSE*`, prose `.txt`)
    prose_payload = _extract_prose_doc_payload(
        abs_p,
        name=name,
        ext_l=ext_l,
        fmt_family=fmt_info["family"],
        size_bytes=size_b,
        db_preview=db_preview_str,
    )
    doc_markdown_body: str | None = None
    doc_headings: list[dict[str, Any]] = []
    if prose_payload is not None:
        doc_markdown_body, doc_headings, prose_line_cnt = prose_payload
        p_kind = "prose_doc"
        if ext_l == ".txt":
            # Prose `.txt` renders in FormattedPaperDocStage (not a tiny 5-line synthetic image!)
            thumb_url = None
        if doc_headings:
            for dh in doc_headings[:5]:
                h_line = f"§ {dh['text']}"
                if h_line not in text_outline:
                    text_outline.append(h_line)

    # On-demand `<3-12 ms` structured disk fallback whenever DB preview is empty, spreadsheet/container/archive/tensor/code, or non-visual!
    structured_preview: dict[str, Any] | None = None
    ov_page_cnt: int | None = None
    resolved_line_count: int | None = prose_payload[2] if prose_payload is not None else None
    sheet_names: list[str] | None = None
    need_live_probe = bool(
        prose_payload is None
        and ext_l not in OFFICE_PAGED_DOC_EXTS
        and (
            not text_outline
            or not thumb_url
            or ext_l in (
                ".xlsx", ".xlsm", ".xls", ".ods", ".mph", ".opju", ".oggu", ".opj", ".oipx",
                ".ipynb", ".npz", ".npy", ".mat", ".h5", ".hdf5", ".zip", ".7z", ".rar",
                ".jar", ".jmod", ".gz", ".xz", ".whl", ".cif",
                ".vasp", ".xyz", ".extxyz", ".step", ".stp", ".sldprt", ".sldasm", ".dxf", ".stl",
            )
            or fmt_info["family"] in ("crystal_structure", "dft_quantum", "md_trajectory", "cad_3d", "sqlite_spec", "archive_bundle")
        )
    )
    if need_live_probe:
        (
            structured_preview,
            extra_outline,
            ov_page_cnt,
            resolved_line_count,
            sheet_names,
            db_preview_str,
        ) = _build_on_demand_structured_preview(
            abs_p,
            name=name,
            rel_path=rel_path,
            ext_l=ext_l,
            fmt_info=fmt_info,
            size_bytes=size_b,
            db_preview=db_preview_str,
            meta_obj=meta_obj,
        )
        for eo in extra_outline:
            if eo and eo not in text_outline:
                text_outline.append(eo)
                if len(text_outline) >= 6:
                    break
    elif text_outline:
        # Lightweight structured_preview from already-indexed DB text_outline so every file has structured_preview too!
        structured_preview = {
            "kind": "code" if p_kind == "code" else "doc_outline",
            "title": name,
            "subtitle": fmt_info["description_cn"],
            "lines": text_outline[:6],
            "badges": [fmt_info["badge"]],
        }

    # Strict `page_count` vs `line_count` invariant (#172): NEVER report CSV row count as `page_count`!
    db_pc = int(frow["page_count"]) if (frow["page_count"] is not None and int(frow["page_count"]) > 0) else None
    doc_pc_fn = getattr(_thumb_engine_mod, "get_document_page_count", None)
    resolved_page_count: int | None = None
    if ext_l == ".pdf":
        resolved_page_count = (
            doc_pc_fn(conn, file_id, abs_p, ext_l, db_page_count=db_pc)
            if callable(doc_pc_fn)
            else (db_pc or get_pdf_page_count(abs_p_str))
        )
    elif ext_l in OFFICE_PAGED_DOC_EXTS:
        p_kind = "word_paged"
        resolved_page_count = (
            doc_pc_fn(conn, file_id, abs_p, ext_l, db_page_count=db_pc)
            if callable(doc_pc_fn)
            else (get_office_doc_page_count(abs_p, file_id=file_id) or db_pc or 1)
        )
        thumb_url = f"/api/files/{file_id}/thumb?w=420&page={matched_page or 1}&v={THUMB_CACHE_GEN}"
    elif ext_l == ".pptx":
        resolved_page_count = len(slide_thumbs) if slide_thumbs else db_pc
    elif ext_l == ".ppt":
        resolved_page_count = len(slide_thumbs) if slide_thumbs else db_pc
    elif ext_l in (".xlsx", ".xlsm", ".xls", ".ods", ".opju", ".oggu", ".opj", ".ipynb"):
        resolved_page_count = ov_page_cnt
    elif ext_l in (".tif", ".tiff"):
        if db_pc and db_pc > 1:
            resolved_page_count = db_pc
    else:
        # Non-paginated tabular/code/text file: treat `db_pc` (if present) as fallback `line_count`, NEVER `page_count`!
        if resolved_line_count is None and db_pc and ext_l in (".csv", ".tsv", ".dat", ".txt", ".py", ".md", ".log"):
            resolved_line_count = db_pc

    page_thumbs_out: list[dict[str, Any]] = []
    if (ext_l == ".pdf" or ext_l in OFFICE_PAGED_DOC_EXTS) and resolved_page_count and resolved_page_count > 0:
        page_thumbs_out = [
            {
                "page_no": p_i,
                "label": f"P{p_i:02d}",
                "thumb_url": f"/api/files/{file_id}/thumb?w=420&page={p_i}&v={THUMB_CACHE_GEN}",
            }
            for p_i in range(1, int(resolved_page_count) + 1)
        ]
    elif ext_l in (".pptx", ".ppt") and slide_thumbs:
        page_thumbs_out = [
            {
                "page_no": int(st_item["slide_no"]),
                "label": f"P{int(st_item['slide_no']):02d}",
                "thumb_url": str(st_item["thumb_url"]),
            }
            for st_item in slide_thumbs
        ]
    elif ext_l in (".xlsx", ".xlsm", ".xls", ".ods") and sheet_names:
        page_thumbs_out = [
            {
                "page_no": s_i,
                "label": sh_nm[:18],
                "thumb_url": f"/api/files/{file_id}/thumb?w=480&page={s_i}&v={THUMB_CACHE_GEN}",
            }
            for s_i, sh_nm in enumerate(sheet_names[:48], start=1)
        ]
    elif ext_l in (".opju", ".oggu", ".opj", ".ipynb", ".tif", ".tiff") and resolved_page_count and resolved_page_count > 1:
        page_thumbs_out = [
            {
                "page_no": p_i,
                "label": f"#{p_i}",
                "thumb_url": f"/api/files/{file_id}/thumb?w=480&page={p_i}&v={THUMB_CACHE_GEN}",
            }
            for p_i in range(1, min(int(resolved_page_count), 64) + 1)
        ]

    # Attach live HTML serving metadata for `.html`/`.htm` files so UniversalFilePeek can render real screenshots + sandboxed preview
    web_app_id: str | None = None
    web_app_preview_url: str | None = None
    serve_url: str | None = None
    if ext_l in (".html", ".htm"):
        try:
            wa_row = conn.execute(
                "SELECT id, preview_status FROM web_apps WHERE COALESCE(is_missing, 0) = 0 AND (file_id = ? OR LOWER(abs_path) = LOWER(?)) LIMIT 1;",
                (file_id, abs_p_str),
            ).fetchone()
            if wa_row is not None and wa_row["id"]:
                web_app_id = str(wa_row["id"])
                serve_url = f"/api/apps/serve/{web_app_id}"
                p_st = str(wa_row["preview_status"] or "").lower()
                if p_st == "ready":
                    web_app_preview_url = f"/api/apps/web/preview/{web_app_id}"
            else:
                serve_url = f"/api/files/{file_id}/html"
        except sqlite3.OperationalError:
            serve_url = f"/api/files/{file_id}/html"

    if not text_outline:
        text_outline = [f"{fmt_info['description_cn']} · {size_b:,} B"]

    # Domain-general sibling revision peers (`version_peers`) in the same folder (<0.5 ms via `idx_files_parent_dir`)
    version_peers: list[dict[str, Any]] = []
    if ext_l in _DOC_REVISION_EXTS:
        my_fam_k = compute_doc_revision_family_key(name, ext_l)
        if len(my_fam_k) >= 4:
            pdir_self = str(frow["parent_dir"] or "")
            wid_self = str(frow["workspace_id"] or DEFAULT_CORPUS_WORKSPACE_ID)
            sib_rows = conn.execute(
                """
                SELECT id, name, ext, size_bytes, mtime_iso, is_canonical
                FROM files
                WHERE workspace_id = ? AND parent_dir = ? AND LOWER(ext) = ? AND is_excluded = 0
                ORDER BY is_canonical DESC, mtime_ns DESC
                LIMIT 24;
                """,
                (wid_self, pdir_self, ext_l),
            ).fetchall()
            matched_sibs = [
                sr
                for sr in sib_rows
                if compute_doc_revision_family_key(str(sr["name"] or ""), ext_l) == my_fam_k
            ]
            if len(matched_sibs) >= 2:
                version_peers = [
                    {
                        "file_id": str(sr["id"]),
                        "name": str(sr["name"]),
                        "ext": str(sr["ext"] or ""),
                        "size_bytes": int(sr["size_bytes"] or 0),
                        "mtime_iso": str(sr["mtime_iso"] or ""),
                        "is_canonical": bool(int(sr["is_canonical"] or 0)),
                        "is_current": str(sr["id"]) == file_id,
                    }
                    for sr in matched_sibs
                ]

    return {
        "file_id": file_id,
        "media_id": media_id,
        "name": name,
        "rel_path": rel_path,
        "abs_path": abs_p_str,
        "ext": ext_s,
        "size_bytes": size_b,
        "mtime_iso": str(frow["mtime_iso"] or ""),
        "project_id": str(frow["project_id"]) if frow["project_id"] else None,
        "project_name": str(frow["project_name"]) if frow["project_name"] else None,
        "verification_tier": str(frow["verification_tier"] or "unreviewed"),
        "archetype": str(frow["archetype"] or "other"),
        "review_state": str(_rget(frow, "review_state") or "unreviewed"),
        "adoption_state": str(_rget(frow, "adoption_state") or "proposed"),
        "is_canonical": bool(int(frow["is_canonical"] or 0)),
        "deliverable_role": deliv_role,
        "role_badge": role_badge,
        "human_summary": human_sum,
        "one_line_abstract": human_sum,
        "thumb_url": thumb_url,
        "preview_kind": p_kind,
        "format_family": fmt_info["family"],
        "page_count": resolved_page_count,
        "line_count": resolved_line_count,
        "sheet_names": sheet_names,
        "extracted_text_preview": db_preview_str[:2400] if db_preview_str else None,
        "doc_markdown_body": doc_markdown_body,
        "doc_headings": doc_headings,
        "structured_preview": structured_preview,
        "pdf_pages": page_thumbs_out if (ext_l == ".pdf" or ext_l in OFFICE_PAGED_DOC_EXTS) else [],
        "page_thumbs": page_thumbs_out,
        "slide_thumbs": slide_thumbs,
        "text_outline": text_outline[:6],
        "version_peers": version_peers,
        "match_locations": match_locations,
        "web_app_id": web_app_id,
        "web_app_preview_url": web_app_preview_url,
        "web_app_serve_url": serve_url,
        "serve_url": serve_url,
    }


_STACK_KIND_LABELS: dict[str, str] = {
    "more_deliverables": "其余正式文档与资产",
    "ai_process": "AI过程草稿/废稿",
    "version_history": "历史迭代旧版",
    "raw_bulk": "批量原始采集/计算输出",
    "env_deps": "开源库与环境依赖",
}

_RE_SESSION_DUP_SUFFIX = re.compile(r"\s*(?:\(\d+\)|#\d+)\s*$")
_RE_VERSION_STEM_MARKER = re.compile(
    r"(?:[_\-\s]+v\d+(?:\.\d+)*|\(\d+\)|[_\-\s]+(?:old|bak|backup|prev|draft|copy|rev\d*)|副本|sync-conflict|^copy\s+of\s+|^copy\s*-\s*)",
    re.IGNORECASE,
)
_RE_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
_RE_STRUCTURAL_PREFIX = re.compile(
    r"^(?:fig(?:ure)?|tab(?:le)?|chap(?:ter)?|sec(?:tion)?|sample|site|line|case|run|step|exp|ep|slide|panel|part|图|表|第|样品|试样|序列)\s*[\d_.-]+",
    re.IGNORECASE,
)
_RE_CJK_STRUCTURAL_OR_UNIT_TAIL = re.compile(
    r"(?:第|图|表|章|节|页|组|号|期|次|年|月|日|样品|试样|批次|系列|通道|阶段|方案|模型|数据|曲线|位置|区域|[a-zA-Z])$"
)
_RE_TRAILING_REV_DIGITS = re.compile(r"^(.+?)[\s_-]*(\d{1,2})$")
_RE_PAREN_COPY_TAIL = re.compile(r"(?:\s*[\(（]\s*\d+\s*[\)）])+\s*$")
_DOC_PAIR_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".doc", ".pptx", ".ppt"})
_GENERIC_SUBFOLDER_NAMES: frozenset[str] = frozenset(
    {
        "output",
        "outputs",
        "result",
        "results",
        "figure",
        "figures",
        "fig",
        "figs",
        "export",
        "exports",
        "source",
        "sources",
        "src",
        "data",
        "files",
        "docs",
        "doc",
        "pdf",
        "images",
        "img",
        "plots",
        "plot",
        "cache",
        "tmp",
        "build",
        "final",
        "pub",
        "draft",
        "drafts",
        "backup",
        "svg_final",
        "svg_output",
        "validation",
    }
)
_SQL_EXPLICIT_SUPERSEDED = """(
    verification_tier = 'superseded'
    OR COALESCE(version_state, '') = 'duplicate'
    OR LOWER(name) LIKE '%sync-conflict%'
    OR LOWER(name) LIKE '%- copy%'
    OR LOWER(name) LIKE 'copy of %'
    OR LOWER(name) LIKE 'copy - %'
    OR LOWER(name) LIKE '%副本%'
    OR INSTR(rel_path, '%20') > 0
)"""
_RECENT_RICH_EXTS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".pptx",
        ".ppt",
        ".docx",
        ".doc",
        ".html",
        ".htm",
        ".md",
        ".tex",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".jpg",
        ".jpeg",
        ".webp",
        ".py",
        ".m",
        ".ipynb",
        ".xlsx",
        ".xls",
        ".opju",
        ".mph",
    }
)
_RECENT_JUNK_EXTS: frozenset[str] = frozenset(
    {".log", ".lock", ".lnk", ".tmp", ".pyc", ".pyo", ".bak", ".cache", ".swp", ".ds_store"}
)
_RE_OLD_COPY_STEM_API = re.compile(r"(?:^|[_\-\s])(?:old\d*|bak\d*|backup\d*|deprecated\d*)$", re.IGNORECASE)
_RE_RENDER_DIR_API = re.compile(
    r"(?:^|[_-])(?:pptx|docx|pdf|slide|report)[_-]render(?:[_-]|$)"
    r"|(?:^|[_-])render[_-](?:check|verify|preview)"
    r"|(?:^|[_-])qa[_-](?:render|audit|check)",
    re.IGNORECASE,
)
_GENERIC_XDIR_PAIR_STEMS_API: frozenset[str] = frozenset(
    {"readme", "index", "notes", "note", "summary", "report", "draft", "main", "overview", "slides", "presentation", "manuscript"}
)


def _compute_subfolder_label(rel_path: str, project_roots: tuple[str, ...] = ()) -> str:
    """Return the immediate meaningful parent folder name relative to project root."""
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm or "/" not in norm:
        return ""
    parent = norm.rsplit("/", 1)[0]
    parts = [p for p in parent.split("/") if p]
    if not parts:
        return ""
    p_low = parent.lower()
    rel_parts = parts
    for rt in project_roots:
        rt_norm = rt.replace("\\", "/").strip("/")
        if not rt_norm:
            continue
        rt_l = rt_norm.lower()
        if p_low == rt_l:
            return rt_norm.rsplit("/", 1)[-1]
        if p_low.startswith(rt_l + "/"):
            sub = parent[len(rt_norm) + 1 :].strip("/")
            sub_parts = [p for p in sub.split("/") if p]
            if sub_parts:
                rel_parts = sub_parts
            break
    leaf = rel_parts[-1]
    if leaf.lower() in _GENERIC_SUBFOLDER_NAMES and len(rel_parts) >= 2:
        anc = next(
            (p for p in reversed(rel_parts[:-1]) if p.lower() not in _GENERIC_SUBFOLDER_NAMES),
            rel_parts[-2],
        )
        return f"{anc}/{leaf}"
    return leaf


def _compute_cjk_aware_revision_stem(name: str, ext_l: str) -> str:
    """Normalize document revision stem for BOTH ASCII and CJK (>= 2 Chinese chars, e.g. 采购.xlsx + 采购1.xlsx)."""
    base_key = compute_doc_revision_family_key(name, ext_l)
    raw_stem = Path(name or "").stem.strip()
    if not raw_stem:
        return base_key
    if re.match(r"^\d{1,3}[_\-\s]", raw_stem) or _RE_STRUCTURAL_PREFIX.match(raw_stem):
        return re.sub(r"[\s_-]+", " ", raw_stem).strip().lower()
    cur = _RE_PAREN_COPY_TAIL.sub("", base_key).strip(" _-.")
    cur = _RE_OLD_COPY_STEM_API.sub("", cur).strip(" _-.")
    cur = re.sub(r"[_\-\s]+(?:cur|current)$", "", cur, flags=re.IGNORECASE).strip(" _-.")
    if not cur:
        return base_key
    m_num = _RE_TRAILING_REV_DIGITS.match(cur)
    if m_num:
        stem_prefix = m_num.group(1).strip(" _-.")
        cjk_cnt = len(_RE_CJK_CHAR.findall(stem_prefix))
        if cjk_cnt >= 2 and not _RE_CJK_STRUCTURAL_OR_UNIT_TAIL.search(stem_prefix):
            return re.sub(r"[\s_-]+", " ", stem_prefix).strip().lower()
    return cur


def _file_deliverable_tier(row: sqlite3.Row, *, is_general_domain: bool = False) -> int:
    """0=confirmed/submitted, 1=real canonical/human/reference deliverable, 2=other non-junk, 3=ai_draft/regenerable, 4=ai_process_junk/qa_render/vendored/superseded."""
    rev = str(_rget(row, "review_state") or "")
    adopt = str(_rget(row, "adoption_state") or "")
    vtier = str(_rget(row, "verification_tier") or "")
    orig = str(_rget(row, "origin") or "")
    arch = str(_rget(row, "archetype") or "")
    vstate = str(_rget(row, "version_state") or "")
    is_reg = int(_rget(row, "is_regenerable") or 0)
    meta_s = str(_rget(row, "metadata_json") or "")
    name_s = str(_rget(row, "name") or "")
    ext_l = normalize_ext(str(_rget(row, "ext") or ""), name_s)
    rel_l = str(_rget(row, "rel_path") or "").replace("\\", "/").strip("/").lower()
    mtime_s = str(_rget(row, "mtime_iso") or "")

    if rev == "rejected" or adopt == "withdrawn":
        return 4
    if '"ai_process_junk"' in meta_s or '"vendored_env"' in meta_s or arch == "qa_render":
        return 4
    if vtier == "superseded" or vstate == "duplicate":
        return 4
    if ext_l in _RECENT_JUNK_EXTS:
        return 4
    if ext_l in (".txt", ".md") and mtime_s and mtime_s < "2005-01-01":
        return 4
    if name_s.strip().lower().startswith("oleobject"):
        return 4
    if "/" in rel_l:
        dir_segs = rel_l.rsplit("/", 1)[0].split("/")
        if any(
            seg.startswith(".")
            or seg in (
                "logs",
                "backups",
                "backup",
                "staging",
                "win-unpacked",
                "deps",
                "measuredata",
                "docx_render_check",
                "qa_audit",
                "embedded_projects",
                "manuscript_review",
                "rendered_manuscript",
                "docx_media",
                "scene_assets",
                "figcheck",
                "node_modules",
                "site-packages",
            )
            or bool(_RE_RENDER_DIR_API.search(seg))
            for seg in dir_segs
        ):
            return 4
        if is_general_domain and dir_segs[0] in ("runtime", "state"):
            return 4
    if _RE_OLD_COPY_STEM_API.search(Path(name_s).stem.strip()):
        return 4
    if (
        (rev == "verified" and adopt in ("submitted", "published", "adopted"))
        or adopt in ("submitted", "published")
        or '"submitted_final"' in meta_s
    ):
        return 0
    if is_general_domain and is_reg == 0 and orig != "agent" and vtier == "ai_draft" and ext_l in (".md", ".markdown", ".mdx", ".rst", ".txt", ".pdf", ".docx"):
        return 1
    if is_reg == 1 or vtier in ("regenerable", "ai_draft") or orig == "agent" or '"ai_useful_draft"' in meta_s:
        return 3
    if vtier in ("human_verified", "canonical", "reference") or int(_rget(row, "is_canonical") or 0) == 1 or orig == "human":
        return 1
    return 2


def _parse_utc_iso_dt(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
        if m:
            try:
                return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                return None
        return None


def _iso_from_mtime(mtime_iso: str | None, mtime_ns: int | None = None) -> str | None:
    raw = str(mtime_iso or "").strip()
    if raw:
        dt = _parse_utc_iso_dt(raw)
        if dt is not None:
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return raw
    if mtime_ns and int(mtime_ns) > 0:
        try:
            return datetime.fromtimestamp(int(mtime_ns) / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _compute_temporal_fields(
    mtime_iso: str | None,
    *,
    now_utc: datetime,
    mtime_ns: int | None = None,
) -> dict[str, Any]:
    norm_iso = _iso_from_mtime(mtime_iso, mtime_ns=mtime_ns)
    dt = _parse_utc_iso_dt(norm_iso)
    if dt is None:
        return {
            "mtime_iso": norm_iso,
            "date_ymd": None,
            "days_ago": None,
            "is_recent_7d": False,
            "is_recent_30d": False,
        }
    delta_days = max(0.0, (now_utc - dt).total_seconds() / 86400.0)
    return {
        "mtime_iso": norm_iso,
        "date_ymd": dt.strftime("%Y-%m-%d"),
        "days_ago": round(delta_days, 2),
        "is_recent_7d": delta_days <= 7.0,
        "is_recent_30d": delta_days <= 30.0,
    }


def _attach_temporal_fields(
    item: dict[str, Any],
    mtime_iso: str | None,
    *,
    now_utc: datetime,
    mtime_ns: int | None = None,
) -> dict[str, Any]:
    t_fields = _compute_temporal_fields(mtime_iso, now_utc=now_utc, mtime_ns=mtime_ns)
    item.update(t_fields)
    return item


def _normalize_session_dedup_key(title: str) -> str:
    cleaned = clean_anchor_text(title or "", 180).lower()
    cleaned = _RE_SESSION_DUP_SUFFIX.sub("", cleaned)
    cleaned = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", cleaned).strip()
    return cleaned


def _is_duplicate_session_entry(
    norm_title: str,
    dt: datetime | None,
    accepted: list[tuple[str, datetime | None]],
) -> bool:
    if not norm_title:
        return False
    prefix_long = norm_title[:48].strip()
    prefix_short = norm_title[:28].strip()
    for prev_norm, prev_dt in accepted:
        if not prev_norm:
            continue
        if norm_title == prev_norm or (len(prefix_long) >= 16 and prev_norm.startswith(prefix_long)):
            return True
        if (
            len(prefix_short) >= 14
            and prev_norm.startswith(prefix_short)
            and dt is not None
            and prev_dt is not None
            and abs((dt - prev_dt).total_seconds()) <= 180.0
        ):
            return True
    return False


def _file_dedup_keys(row_or_dict: Any) -> tuple[str | None, str, str]:
    sha = str(_rget(row_or_dict, "full_sha256") or _rget(row_or_dict, "content_hash") or "").strip()
    sha_key = f"sha:{sha}" if len(sha) >= 16 else None
    nm_l = str(_rget(row_or_dict, "name") or "").strip().lower()
    sz = int(_rget(row_or_dict, "size_bytes") or 0)
    return sha_key, f"nmsz:{nm_l}:{sz}", f"nm:{nm_l}"


def _enrich_data_suite_temporal(suite_item: dict[str, Any], *, now_utc: datetime) -> dict[str, Any]:
    cand_isos: list[str] = []
    for df in suite_item.get("data_files") or []:
        if isinstance(df, dict):
            df_iso = _iso_from_mtime(df.get("mtime_iso"))
            if df_iso:
                cand_isos.append(df_iso)
            _attach_temporal_fields(df, df_iso, now_utc=now_utc)
    for pf in suite_item.get("paired_plot_files") or []:
        if isinstance(pf, dict) and pf.get("mtime_iso"):
            pf_iso = _iso_from_mtime(pf.get("mtime_iso"))
            if pf_iso:
                cand_isos.append(pf_iso)
            _attach_temporal_fields(pf, pf_iso, now_utc=now_utc)
    max_ns = int(suite_item.get("_max_mtime_ns") or 0)
    ns_iso = _iso_from_mtime(None, mtime_ns=max_ns) if max_ns > 0 else None
    if ns_iso:
        cand_isos.append(ns_iso)
    latest_iso = max(cand_isos) if cand_isos else _iso_from_mtime(suite_item.get("mtime_iso"))
    oldest_iso = min(cand_isos) if cand_isos else latest_iso
    _attach_temporal_fields(suite_item, latest_iso, now_utc=now_utc)
    suite_item["last_modified_at"] = suite_item.get("mtime_iso")
    suite_item["oldest_mtime_iso"] = oldest_iso
    return suite_item


def _fast_role_and_summary_api(row: sqlite3.Row) -> tuple[str, str, str]:
    """O(1) role/badge/summary for folded/stack preview cards (zero taxonomy stat/resolve I/O)."""
    name = str(_rget(row, "name") or "").strip()
    ext_l = normalize_ext(str(_rget(row, "ext") or ""), name)
    meta_s = str(_rget(row, "metadata_json") or "")
    role = ""
    if '"deliverable_role"' in meta_s:
        m = re.search(r'"deliverable_role"\s*:\s*"([^"]+)"', meta_s)
        if m:
            role = m.group(1).strip()
    if not role:
        vtier = str(_rget(row, "verification_tier") or "")
        arch = str(_rget(row, "archetype") or "")
        if arch == "qa_render" or '"ai_process_junk"' in meta_s:
            role = "ai_process_junk"
        elif '"vendored_env"' in meta_s:
            role = "vendored_env"
        elif vtier == "superseded":
            role = "version_history"
        elif ext_l in (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".md", ".html", ".htm"):
            role = "authoritative_doc"
        elif ext_l in (".py", ".ts", ".tsx", ".js", ".mjs", ".m", ".cpp", ".c", ".h"):
            role = "master_code"
        elif ext_l in (".tif", ".tiff", ".png", ".svg", ".jpg", ".jpeg", ".bmp"):
            role = "curated_figure"
        elif ext_l in (".xlsx", ".xls", ".csv", ".tsv", ".opju", ".dat"):
            role = "curated_data"
        else:
            role = "other_asset"
    badge = _FAST_ROLE_BADGES.get(role, "项目文件")
    abst = clean_inline_text(str(_rget(row, "one_line_abstract") or ""), 120)
    if abst:
        h_sum = abst
    else:
        h_sum = f"{badge} · {Path(name).stem or name}"
    return role, badge, h_sum


_FAST_ROLE_BADGES: dict[str, str] = {
    "submitted_final": "定稿成果",
    "authoritative_doc": "核心文档",
    "workspace_guide": "说明文档",
    "interactive_showcase": "交互页面",
    "master_code": "核心代码",
    "curated_figure": "图表与视觉",
    "curated_data": "数据表格",
    "raw_experimental": "实验原始数据",
    "raw_simulation": "仿真输出",
    "version_history": "历史版本",
    "ai_useful_draft": "过程草稿",
    "ai_process_junk": "过程文件",
    "vendored_env": "依赖/运行产物",
    "other_asset": "项目文件",
}


def _serialize_structure_card(
    row: sqlite3.Row,
    *,
    media_id_by_fid: dict[str, str],
    slide_cnt_by_fid: dict[str, int],
    target_file_id: str | None = None,
    popped_from_stack: str | None = None,
    thumb_w: int = 420,
    user_decision_map: dict[str, dict[str, Any]] | None = None,
    now_utc: datetime | None = None,
    project_roots: tuple[str, ...] = (),
    fast_summary: bool = False,
) -> dict[str, Any]:
    fid = str(row["id"])
    name = str(row["name"] or "")
    rel_s = str(row["rel_path"] or "")
    ext_s = str(row["ext"] or "")
    ext_l = normalize_ext(ext_s, name)
    if fast_summary:
        deliv_role, role_badge, human_sum = _fast_role_and_summary_api(row)
    else:
        deliv_role, role_badge, human_sum = infer_file_role_and_summary(row)
    p_kind = infer_preview_kind(ext_l, name)
    thumb_u = make_file_thumb_url(fid, ext_l, fallback_name=name, width=thumb_w)
    scnt = slide_cnt_by_fid.get(fid) or (int(row["page_count"]) if ext_l in (".pptx", ".ppt") and row["page_count"] else None)
    pcnt = int(row["page_count"]) if row["page_count"] is not None else scnt
    rev_state = str(_rget(row, "review_state") or "unreviewed")
    adopt_state = str(_rget(row, "adoption_state") or "proposed")
    v_tier = str(_rget(row, "verification_tier") or "unreviewed")
    udec = (user_decision_map or {}).get(fid)
    is_user_confirmed = bool(
        (udec and udec.get("review_state") == "verified" and udec.get("adoption_state") in ("submitted", "published", "adopted"))
        or (rev_state == "verified" and adopt_state in ("submitted", "published"))
    )
    decision_note = str(udec.get("note") or "") if udec else None
    if is_user_confirmed and decision_note and ("导师" in decision_note or "老师" in decision_note):
        role_badge = "已与导师确认"
    elif is_user_confirmed and adopt_state in ("submitted", "published"):
        role_badge = "已确认定稿"
    ref_now = now_utc or datetime.now(timezone.utc)
    t_fields = _compute_temporal_fields(
        _rget(row, "mtime_iso"),
        now_utc=ref_now,
        mtime_ns=int(_rget(row, "mtime_ns") or 0),
    )
    return {
        "file_id": fid,
        "media_id": media_id_by_fid.get(fid),
        "name": name,
        "rel_path": rel_s,
        "abs_path": str(row["abs_path"] or ""),
        "subfolder_label": _compute_subfolder_label(rel_s, project_roots),
        "ext": ext_s,
        "size_bytes": int(row["size_bytes"] or 0),
        "mtime_iso": t_fields["mtime_iso"],
        "date_ymd": t_fields["date_ymd"],
        "days_ago": t_fields["days_ago"],
        "is_recent_7d": t_fields["is_recent_7d"],
        "is_recent_30d": t_fields["is_recent_30d"],
        "human_summary": human_sum,
        "thumb_url": thumb_u,
        "preview_kind": p_kind,
        "page_count": pcnt,
        "slide_count": scnt,
        "role_badge": role_badge,
        "deliverable_role": deliv_role,
        "verification_tier": v_tier,
        "review_state": rev_state,
        "adoption_state": adopt_state,
        "is_user_confirmed": is_user_confirmed,
        "decision_note": decision_note,
        "is_target": bool(target_file_id and fid == target_file_id),
        "popped_from_stack": popped_from_stack,
    }


def _finalize_structure_payload(
    conn: sqlite3.Connection,
    raw_base: dict[str, Any],
    project_id: str,
    target_file_id: str | None,
) -> dict[str, Any]:
    """Clone cached target-neutral structure, strip internal suite `_*` keys, and compute target state dynamically."""
    base_copy: dict[str, Any] = json.loads(json.dumps(raw_base))

    # Clean internal `_all_member_fids` on branch suites & unassigned suites while detecting suite target membership
    matched_suite_branch_id: str | None = None
    for b in base_copy.get("branches") or []:
        cleaned_bs: list[dict[str, Any]] = []
        for s_item in _apply_target_to_suites(b.get("data_suites") or [], target_file_id):
            if s_item.get("contains_target"):
                b["contains_target"] = True
                if matched_suite_branch_id is None:
                    matched_suite_branch_id = str(b["branch_id"])
            cleaned_bs.append(s_item)
        b["data_suites"] = cleaned_bs

    cleaned_unassigned = _apply_target_to_suites(base_copy.get("unassigned_data_suites") or [], target_file_id)
    base_copy["unassigned_data_suites"] = cleaned_unassigned
    base_copy["data_suites"] = cleaned_unassigned

    if not target_file_id:
        base_copy["target_file_id"] = None
        base_copy["target_locator"] = None
        return base_copy

    t_row = conn.execute(
        f"SELECT {_LIGHT_FILE_COLS} FROM files WHERE id = ? AND is_excluded = 0;",
        (target_file_id,),
    ).fetchone()
    if t_row is None or is_privacy_excluded(str(t_row["rel_path"] or ""))[0]:
        return base_copy

    tfid = str(t_row["id"])
    t_pid = str(t_row["project_id"] or "")
    t_rel_l = str(t_row["rel_path"] or "").lower()
    t_ext_l = normalize_ext(str(t_row["ext"] or ""), str(t_row["name"] or ""))
    mrow = conn.execute("SELECT id FROM media_assets WHERE file_id = ? LIMIT 1;", (tfid,)).fetchone()
    mid_map = {tfid: str(mrow["id"])} if mrow else {}
    srow = conn.execute("SELECT COUNT(*) AS c FROM ppt_slides WHERE file_id = ?;", (tfid,)).fetchone()
    sc_map = {tfid: int(srow["c"] or 0)} if srow and int(srow["c"] or 0) > 0 else {}
    deliv_r, _, _ = infer_file_role_and_summary(t_row)
    sk_map = {
        "vendored_env": "env_deps",
        "version_history": "version_history",
        "raw_experimental": "raw_bulk",
        "raw_simulation": "raw_bulk",
        "ai_process_junk": "ai_process",
        "ai_useful_draft": "ai_process",
    }
    t_sk = sk_map.get(deliv_r)
    popped_lbl = _STACK_KIND_LABELS.get(t_sk) if t_sk else None
    t_card = _serialize_structure_card(
        t_row,
        media_id_by_fid=mid_map,
        slide_cnt_by_fid=sc_map,
        target_file_id=tfid,
        popped_from_stack=popped_lbl,
        thumb_w=420,
        now_utc=datetime.now(timezone.utc),
    )

    chosen_b = None
    if matched_suite_branch_id:
        chosen_b = next((b for b in base_copy["branches"] if b["branch_id"] == matched_suite_branch_id), None)

    if chosen_b is None:
        chosen_b = base_copy["branches"][0] if base_copy["branches"] else None
        for b in base_copy["branches"]:
            if base_copy["is_umbrella"] and b.get("subproject_id") == t_pid:
                chosen_b = b
                break
            elif not base_copy["is_umbrella"]:
                bid_s = str(b.get("branch_id") or "")
                if (bid_s.endswith("-docs") or "汇报" in b["label"] or "文档" in b["label"]) and t_ext_l in (
                    ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".md", ".txt", ".tex", ".html", ".htm"
                ):
                    chosen_b = b
                    break
                if (bid_s.endswith("-code") or "代码" in b["label"] or "源码" in b["label"]) and t_ext_l in (
                    ".py", ".pyi", ".m", ".cpp", ".c", ".h", ".ts", ".tsx", ".js", ".mjs", ".mph", ".lmp", ".yaml", ".yml", ".toml", ".ini", ".sh", ".ps1"
                ):
                    chosen_b = b
                    break
                if (bid_s.endswith("-visuals") or "图表" in b["label"] or "图示" in b["label"]) and t_ext_l in (
                    ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".svg", ".gif", ".emd", ".h5oina"
                ):
                    chosen_b = b
                    break
                if bid_s.endswith("-data") or "数据" in b["label"]:
                    chosen_b = b

    if chosen_b is not None:
        chosen_b["contains_target"] = True
        t_nm_l = str(t_card.get("name") or "").strip().lower()
        chosen_b["face_up_cards"] = [t_card] + [
            c
            for c in chosen_b["face_up_cards"]
            if c["file_id"] != tfid and str(c.get("name") or "").strip().lower() != t_nm_l
        ][:4]
        chosen_b["primary_items"] = chosen_b["face_up_cards"]
        sk_cnt = 1
        for st_obj in chosen_b["card_stacks"]:
            if t_sk and st_obj["stack_kind"] == t_sk:
                st_obj["contains_target"] = True
                sk_cnt = int(st_obj["count"] or 1)
        p_seg = Path(str(t_row["rel_path"] or "")).parent.name or chosen_b["label"]
        pos_zh = (
            f"位于「{chosen_b['label']}」分支 · 从 {sk_cnt} 张{popped_lbl}叠层中抽出定位"
            if popped_lbl
            else f"位于「{chosen_b['label']}」分支的核心定稿层（{t_card['role_badge']}）"
        )
        base_copy["target_file_id"] = tfid
        base_copy["target_locator"] = {
            "file_id": tfid,
            "media_id": t_card["media_id"],
            "name": t_card["name"],
            "rel_path": t_card["rel_path"],
            "abs_path": t_card["abs_path"],
            "human_summary": t_card["human_summary"],
            "thumb_url": t_card["thumb_url"],
            "preview_kind": t_card["preview_kind"],
            "role_badge": t_card["role_badge"],
            "branch_id": chosen_b["branch_id"],
            "branch_label": chosen_b["label"],
            "stack_kind": t_sk,
            "breadcrumb": [base_copy["short_label"], chosen_b["label"], p_seg, t_card["name"]],
            "position_summary_zh": pos_zh,
        }
        # Sync authoritative `key_results` with explicit `target_file_id` spotlighting
        kr_list = list(base_copy.get("key_results") or [])
        matched_kr = False
        for kr_item in kr_list:
            if str(kr_item.get("file_id") or "") == tfid:
                kr_item["is_target"] = True
                matched_kr = True
        if not matched_kr and t_ext_l in KEY_RESULT_VISUAL_EXTS:
            t_thumb_960 = make_file_thumb_url(tfid, t_ext_l, fallback_name=str(t_row["name"] or ""), width=960)
            if t_thumb_960:
                kr_list.insert(
                    0,
                    {
                        "result_id": f"kr-target-{tfid}",
                        "file_id": tfid,
                        "media_id": t_card["media_id"],
                        "source_branch_id": chosen_b["branch_id"],
                        "name": t_card["name"],
                        "rel_path": t_card["rel_path"],
                        "abs_path": t_card["abs_path"],
                        "ext": t_card["ext"],
                        "size_bytes": t_card["size_bytes"],
                        "mtime_iso": t_card["mtime_iso"],
                        "date_ymd": t_card.get("date_ymd"),
                        "days_ago": t_card.get("days_ago"),
                        "is_recent_7d": bool(t_card.get("is_recent_7d")),
                        "is_recent_30d": bool(t_card.get("is_recent_30d")),
                        "human_summary": t_card["human_summary"],
                        "thumb_url": t_thumb_960,
                        "preview_kind": t_card["preview_kind"],
                        "page_count": t_card.get("page_count"),
                        "slide_count": t_card.get("slide_count"),
                        "deliverable_role": t_card["deliverable_role"],
                        "role_badge": "当前定位文件",
                        "evidence_tier": "confirmed" if t_card.get("is_user_confirmed") else "auto_candidate",
                        "evidence_badge": "当前定位文件",
                        "evidence_reason_zh": pos_zh,
                        "is_user_confirmed": bool(t_card.get("is_user_confirmed")),
                        "is_confirmed": bool(t_card.get("is_user_confirmed")),
                        "decision_note": t_card.get("decision_note"),
                        "is_target": True,
                    },
                )
        base_copy["key_results"] = kr_list[:5]
    return base_copy


def query_project_structure(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    target_file_id: str | None = None,
) -> dict[str, Any] | None:
    """Fast Intra-Project Spatial Structure + AST Causal Production Chains + Deduplicated Suites (#111, #114, #130)."""
    db_file_st = ""
    try:
        dbr_st = conn.execute("PRAGMA database_list;").fetchone()
        if dbr_st and len(dbr_st) >= 3 and dbr_st[2]:
            db_file_st = str(dbr_st[2])
    except Exception:
        pass
    cache_key_st = f"{db_file_st}::{project_id}" if (db_file_st and db_file_st != ":memory:") else None

    now_mono = time.monotonic()
    cached_st = _STRUCTURE_BASE_CACHE.get(cache_key_st) if cache_key_st else None
    if cached_st is not None and (now_mono - cached_st[0]) < 30.0:
        if not target_file_id and len(cached_st) >= 3:
            return cached_st[2]
        return _finalize_structure_payload(conn, cached_st[1], project_id, target_file_id)

    prow = conn.execute("SELECT * FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        return None

    now_utc = datetime.now(timezone.utc)
    is_priv_st = _make_fast_privacy_filter()
    cutoff_7d_iso = (now_utc - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_14d_iso = (now_utc - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_14d_ns = int((now_utc - timedelta(days=14)).timestamp() * 1e9)
    cutoff_30d_iso = (now_utc - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    proj_domain = str(_rget(prow, "domain") or "research").strip().lower()
    is_general_domain = proj_domain != "research"

    child_rows = conn.execute(
        "SELECT id, name, short_label, summary, file_count FROM projects WHERE parent_id = ? ORDER BY id ASC;",
        (project_id,),
    ).fetchall()
    child_ids = [str(cr["id"]) for cr in child_rows]
    is_umbrella = len(child_ids) > 0
    scope_pids = [project_id, *child_ids]
    scope_sql, scope_params = _build_project_scope_sql(project_id, scope_pids)

    branch_specs: list[dict[str, Any]] = []
    if is_umbrella:
        pid_esc = project_id.replace("'", "''")
        branch_specs.append(
            {
                "branch_id": f"br-{project_id}-trunk",
                "label": "主干总览",
                "subtitle": "项目总体方案、核心文档与主线汇报",
                "subproject_id": project_id,
                "where_sql": f"project_id = '{pid_esc}'",
            }
        )
        for cr in child_rows:
            cid = str(cr["id"])
            cid_esc = cid.replace("'", "''")
            branch_specs.append(
                {
                    "branch_id": f"br-{cid}",
                    "label": str(cr["short_label"] or cr["name"]),
                    "subtitle": clean_inline_text(str(cr["summary"] or cr["name"]), 58),
                    "subproject_id": cid,
                    "where_sql": f"project_id = '{cid_esc}'",
                }
            )
    elif is_general_domain:
        branch_specs = [
            {
                "branch_id": f"br-{project_id}-docs",
                "label": "核心文档与说明",
                "subtitle": "README、架构设计文档、使用说明与交互页面",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.pdf', '.docx', '.doc', '.pptx', '.ppt', '.md', '.txt', '.tex', '.html', '.htm')",
            },
            {
                "branch_id": f"br-{project_id}-code",
                "label": "源码与模块",
                "subtitle": "核心源代码、构建脚本与工程配置",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.py', '.pyi', '.m', '.cpp', '.c', '.h', '.ts', '.tsx', '.js', '.mjs', '.mph', '.lmp', '.yaml', '.yml', '.toml', '.ini', '.sh', '.ps1')",
            },
            {
                "branch_id": f"br-{project_id}-visuals",
                "label": "图示与界面",
                "subtitle": "架构图、界面截图与可视化资源",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.tif', '.tiff', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.svg', '.gif', '.emd', '.h5oina', '.dm3', '.dm4', '.dm5', '.oipx')",
            },
            {
                "branch_id": f"br-{project_id}-data",
                "label": "数据与配置",
                "subtitle": "配置表、结构化数据与归档文件",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) NOT IN ('.pdf','.docx','.doc','.pptx','.ppt','.md','.txt','.tex','.html','.htm','.py','.pyi','.m','.cpp','.c','.h','.ts','.tsx','.js','.mjs','.mph','.lmp','.yaml','.yml','.toml','.ini','.sh','.ps1','.tif','.tiff','.png','.jpg','.jpeg','.bmp','.webp','.svg','.gif','.emd','.h5oina','.dm3','.dm4','.dm5','.oipx')",
            },
        ]
    else:
        branch_specs = [
            {
                "branch_id": f"br-{project_id}-docs",
                "label": "核心定稿与汇报",
                "subtitle": "正式文档、报告、交互网页、汇报 PPT 与工作目录说明",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.pdf', '.docx', '.doc', '.pptx', '.ppt', '.md', '.txt', '.tex', '.html', '.htm')",
            },
            {
                "branch_id": f"br-{project_id}-code",
                "label": "主线代码与计算模型",
                "subtitle": "数据处理脚本、数值仿真模型与配置参数",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.py', '.pyi', '.m', '.cpp', '.c', '.h', '.ts', '.tsx', '.js', '.mjs', '.mph', '.lmp', '.yaml', '.yml', '.toml', '.ini', '.sh', '.ps1')",
            },
            {
                "branch_id": f"br-{project_id}-visuals",
                "label": "关键图表与显微表征",
                "subtitle": "高清排版插图、电镜/金相显微图与视觉证据",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) IN ('.tif', '.tiff', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.svg', '.gif', '.emd', '.h5oina', '.dm3', '.dm4', '.dm5', '.oipx')",
            },
            {
                "branch_id": f"br-{project_id}-data",
                "label": "实验与计算数据资产",
                "subtitle": "Origin/Excel 汇总表、CSV 测量曲线与归档数据包",
                "subproject_id": project_id,
                "where_sql": "LOWER(ext) NOT IN ('.pdf','.docx','.doc','.pptx','.ppt','.md','.txt','.tex','.html','.htm','.py','.pyi','.m','.cpp','.c','.h','.ts','.tsx','.js','.mjs','.mph','.lmp','.yaml','.yml','.toml','.ini','.sh','.ps1','.tif','.tiff','.png','.jpg','.jpeg','.bmp','.webp','.svg','.gif','.emd','.h5oina','.dm3','.dm4','.dm5','.oipx')",
            },
        ]

    general_runtime_sql = (
        "OR LOWER(rel_path) LIKE 'runtime/%' OR LOWER(rel_path) LIKE 'state/%'"
        if is_general_domain
        else ""
    )
    ai_draft_sql = (
        "(verification_tier = 'ai_draft' AND COALESCE(is_regenerable, 0) = 1)"
        if is_general_domain
        else "verification_tier = 'ai_draft'"
    )
    sql_stack_expr = f"""
        CASE
            WHEN {_SQL_IS_VENDORED} {general_runtime_sql} THEN 'env_deps'
            WHEN COALESCE(version_state, '') IN ('historical', 'duplicate')
                 OR verification_tier = 'superseded'
                 OR COALESCE(adoption_state, '') = 'withdrawn'
                 OR COALESCE(review_state, '') = 'rejected'
                 OR LOWER(name) LIKE '%sync-conflict%'
                 OR LOWER(name) LIKE '%- copy%'
                 OR LOWER(name) LIKE 'copy of %'
                 OR LOWER(name) LIKE 'copy - %'
                 OR INSTR(rel_path, '%20') > 0
                 OR LOWER(name) LIKE '%副本%' THEN 'version_history'
            WHEN {_SQL_IS_RAW_DATA_NO_VENDOR_CHECK} THEN 'raw_bulk'
            WHEN LOWER(name) LIKE '%_one_page_report.pdf' THEN 'face_up'
            WHEN COALESCE(origin, '') = 'agent'
                 OR {ai_draft_sql}
                 OR LOWER(name) = '1.docx'
                 OR LOWER(rel_path) LIKE '%/qa_audit%'
                 OR LOWER(rel_path) LIKE '%pptx_render%'
                 OR LOWER(rel_path) LIKE '%/docx_render_check/%' THEN 'ai_process'
            WHEN ({_PROJ_TAB_SQL['adopted']}) THEN 'face_up'
            ELSE 'version_history'
        END
    """
    branch_case_parts = [
        f"WHEN ({bs['where_sql']}) THEN '{bs['branch_id']}'" for bs in branch_specs
    ]
    sql_branch_expr = f"CASE {' '.join(branch_case_parts)} ELSE '{branch_specs[0]['branch_id']}' END"
    branch_info_by_id: dict[str, dict[str, Any]] = {bs["branch_id"]: bs for bs in branch_specs}

    # Fast covering-index pre-count (<2 ms even on 55k-file mega-projects) to avoid 40-LIKE full-table scans
    scope_total_est = int(
        conn.execute(f"SELECT COUNT(*) FROM files WHERE ({scope_sql}) AND is_excluded = 0;", scope_params).fetchone()[0]
    )
    is_mega_struct = scope_total_est > 1500
    sql_stack_fast_expr = """
        CASE
            WHEN COALESCE(version_state, '') IN ('historical', 'duplicate')
                 OR verification_tier = 'superseded'
                 OR COALESCE(adoption_state, '') = 'withdrawn'
                 OR COALESCE(review_state, '') = 'rejected' THEN 'version_history'
            WHEN COALESCE(origin, '') IN ('instrument', 'simulation')
                 OR archetype IN ('micrograph_raw', 'sim_output') THEN 'raw_bulk'
            WHEN COALESCE(origin, '') = 'agent'
                 OR verification_tier = 'ai_draft'
                 OR archetype = 'qa_render' THEN 'ai_process'
            WHEN COALESCE(is_canonical, 0) = 1
                 OR COALESCE(review_state, '') = 'verified'
                 OR COALESCE(adoption_state, '') IN ('adopted', 'submitted', 'published') THEN 'face_up'
            ELSE 'raw_bulk'
        END
    """
    if is_mega_struct:
        sql_stack_agg_expr = sql_stack_fast_expr
        sql_true_ver_agg = (
            "COALESCE(version_state, '') IN ('historical', 'duplicate') OR verification_tier = 'superseded'"
        )
    else:
        sql_stack_agg_expr = sql_stack_expr
        sql_true_ver_agg = _SQL_EXPLICIT_SUPERSEDED

    agg_rows = conn.execute(
        f"""
        SELECT ({sql_branch_expr}) AS bid,
               ({sql_stack_agg_expr}) AS skind,
               COUNT(*) AS cnt,
               COALESCE(SUM(size_bytes), 0) AS bytes,
               MAX(NULLIF(mtime_iso, '')) AS max_mtime_iso,
               MIN(NULLIF(mtime_iso, '')) AS min_mtime_iso,
               SUM(CASE WHEN NULLIF(mtime_iso, '') >= ? THEN 1 ELSE 0 END) AS cnt_7d,
               SUM(CASE WHEN NULLIF(mtime_iso, '') >= ? THEN 1 ELSE 0 END) AS cnt_14d,
               SUM(CASE WHEN NULLIF(mtime_iso, '') >= ? THEN 1 ELSE 0 END) AS cnt_30d,
               SUM(CASE WHEN {sql_true_ver_agg} THEN 1 ELSE 0 END) AS true_ver_cnt
        FROM files
        WHERE ({scope_sql}) AND is_excluded = 0
        GROUP BY bid, skind;
        """,
        [cutoff_7d_iso, cutoff_14d_iso, cutoff_30d_iso, *scope_params],
    ).fetchall()

    stats_by_branch: dict[str, dict[str, tuple[int, int]]] = {bs["branch_id"]: {} for bs in branch_specs}
    stack_temporal_by_branch: dict[str, dict[str, dict[str, Any]]] = {bs["branch_id"]: {} for bs in branch_specs}
    branch_temporal: dict[str, dict[str, Any]] = {
        bs["branch_id"]: {
            "latest_mtime_iso": None,
            "oldest_mtime_iso": None,
            "recent_count_7d": 0,
            "recent_count_14d": 0,
            "recent_count_30d": 0,
            "true_ver_folded_cnt": 0,
        }
        for bs in branch_specs
    }
    total_project_files = 0
    project_max_file_iso: str | None = None
    project_raw_max_file_iso: str | None = None
    project_recent_file_count_7d = 0

    for ar in agg_rows:
        bid = str(ar["bid"])
        sk = str(ar["skind"])
        c_v = int(ar["cnt"] or 0)
        b_v = int(ar["bytes"] or 0)
        max_iso = _iso_from_mtime(ar["max_mtime_iso"])
        min_iso = _iso_from_mtime(ar["min_mtime_iso"])
        c7 = int(ar["cnt_7d"] or 0)
        c14 = int(ar["cnt_14d"] or 0)
        c30 = int(ar["cnt_30d"] or 0)
        tv_c = int(ar["true_ver_cnt"] or 0)

        total_project_files += c_v
        if max_iso and (project_raw_max_file_iso is None or max_iso > project_raw_max_file_iso):
            project_raw_max_file_iso = max_iso
        if sk != "env_deps":
            if max_iso and (project_max_file_iso is None or max_iso > project_max_file_iso):
                project_max_file_iso = max_iso
            project_recent_file_count_7d += c7

        if bid in stats_by_branch:
            stats_by_branch[bid][sk] = (c_v, b_v)
            stack_temporal_by_branch[bid][sk] = {
                "latest_mtime_iso": max_iso,
                "oldest_mtime_iso": min_iso,
                "recent_count_7d": c7,
                "recent_count_30d": c30,
                "true_ver_cnt": tv_c,
            }
            bt = branch_temporal[bid]
            if sk != "env_deps":
                if max_iso and (bt["latest_mtime_iso"] is None or max_iso > bt["latest_mtime_iso"]):
                    bt["latest_mtime_iso"] = max_iso
                if min_iso and (bt["oldest_mtime_iso"] is None or min_iso < bt["oldest_mtime_iso"]):
                    bt["oldest_mtime_iso"] = min_iso
                bt["recent_count_7d"] += c7
                bt["recent_count_14d"] += c14
                bt["recent_count_30d"] += c30
            if sk != "face_up":
                bt["true_ver_folded_cnt"] += tv_c
    if project_max_file_iso is None:
        project_max_file_iso = project_raw_max_file_iso
    for bid_fb, bt_fb in branch_temporal.items():
        if bt_fb["latest_mtime_iso"] is None:
            ev_st = stack_temporal_by_branch.get(bid_fb, {}).get("env_deps") or {}
            bt_fb["latest_mtime_iso"] = ev_st.get("latest_mtime_iso")
            bt_fb["oldest_mtime_iso"] = ev_st.get("oldest_mtime_iso")

    # Always construct target-neutral base structure first; `_finalize_structure_payload` injects any `target_file_id`
    target_row: sqlite3.Row | None = None
    target_bid: str | None = None
    target_skind: str | None = None

    ph_sc = ",".join("?" for _ in scope_pids)

    project_roots_list: list[str] = []
    try:
        for ppr in conn.execute(
            f"SELECT rel_path FROM project_paths WHERE project_id IN ({ph_sc}) ORDER BY LENGTH(rel_path) DESC;",
            scope_pids,
        ).fetchall():
            rp_s = str(ppr["rel_path"] or "").replace("\\", "/").strip("/")
            if rp_s:
                project_roots_list.append(rp_s)
    except sqlite3.OperationalError:
        pass
    project_roots_tuple = tuple(project_roots_list)

    lineage_older_fids, file_to_version_group = _get_cached_simple_lineage_maps(conn)

    user_decision_map: dict[str, dict[str, Any]] = {}
    try:
        # Direct scan of tiny `file_decisions` table (<0.2 ms) + PK-scoped project filter (<0.2 ms; zero 55k-row JOIN!)
        raw_ud_rows = conn.execute(
            """
            SELECT file_id, review_state, adoption_state, note, decided_at
            FROM file_decisions
            WHERE COALESCE(source, 'user') = 'user'
            ORDER BY id ASC;
            """
        ).fetchall()
        if raw_ud_rows:
            ud_fids = list(dict.fromkeys(str(r["file_id"]) for r in raw_ud_rows if r["file_id"]))
            scoped_ud_fids: set[str] = set()
            for i_ud in range(0, len(ud_fids), 300):
                sub_ud = ud_fids[i_ud : i_ud + 300]
                ph_ud = ",".join("?" for _ in sub_ud)
                for fr_ud in conn.execute(
                    f"SELECT id FROM files WHERE id IN ({ph_ud}) AND project_id IN ({ph_sc}) AND is_excluded = 0;",
                    [*sub_ud, *scope_pids],
                ).fetchall():
                    scoped_ud_fids.add(str(fr_ud[0]))
            for udr in raw_ud_rows:
                fid_ud = str(udr["file_id"])
                if fid_ud in scoped_ud_fids:
                    user_decision_map[fid_ud] = {
                        "review_state": str(udr["review_state"] or ""),
                        "adoption_state": str(udr["adoption_state"] or ""),
                        "note": str(udr["note"] or ""),
                    }
    except sqlite3.OperationalError:
        pass

    face_rows_by_bid: dict[str, list[sqlite3.Row]] = {}
    recent_promo_by_bid: dict[str, list[sqlite3.Row]] = {}
    stack_rows_by_bid_sk: dict[tuple[str, str], list[sqlite3.Row]] = {}
    vh_sample_by_bid: dict[str, list[sqlite3.Row]] = {}
    all_card_fids: list[str] = []

    for bs in branch_specs:
        bid = bs["branch_id"]
        b_stats = stats_by_branch.get(bid) or {}
        b_total = sum(v[0] for v in b_stats.values())
        if b_total == 0 and bid != target_bid:
            continue
        b_where = f"({scope_sql}) AND ({bs['where_sql']}) AND is_excluded = 0"
        b_sub_pid = str(bs.get("subproject_id") or "")
        is_mega_branch = b_total > 1500

        if is_mega_branch and is_umbrella and b_sub_pid:
            # Mega-branch (<6 ms): resolve canonical + verified/adopted IDs via covering indexes instead of 44k-row scan!
            mb_ids = _fast_query_adopted_ids_for_large_scope(conn, "", [], [b_sub_pid])[:120]
            if mb_ids:
                ph_mb = ",".join("?" for _ in mb_ids)
                f_rows = conn.execute(
                    f"""
                    SELECT {_LIGHT_FILE_COLS}, 'face_up' AS _sk_tag FROM files
                    WHERE id IN ({ph_mb})
                      AND COALESCE(review_state, '') != 'rejected'
                      AND COALESCE(adoption_state, '') != 'withdrawn'
                      AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                    ORDER BY
                        CASE
                            WHEN COALESCE(review_state, '') = 'verified' AND COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 0
                            WHEN COALESCE(review_state, '') = 'verified' THEN 1
                            ELSE 2
                        END ASC,
                        COALESCE(is_regenerable, 0) ASC,
                        CASE WHEN verification_tier IN ('ai_draft', 'regenerable', 'superseded') OR archetype = 'qa_render' OR COALESCE(origin, '') = 'agent' THEN 1 ELSE 0 END ASC,
                        {_SQL_ADOPTED_PRIORITY_ORDER}
                    LIMIT 120;
                    """,
                    mb_ids,
                ).fetchall()
            else:
                f_rows = []
            if not f_rows and b_total > 0:
                f_rows = conn.execute(
                    f"""
                    SELECT {_LIGHT_FILE_COLS}, 'raw_bulk' AS _sk_tag FROM files INDEXED BY idx_files_ext_mtime
                    WHERE ext IN ('.pdf', '.pptx', '.docx', '.html', '.htm', '.png', '.svg', '.tif', '.tiff', '.xlsx', '.md', '.py')
                      AND +project_id = ? AND +is_excluded = 0
                      AND COALESCE(review_state, '') != 'rejected'
                      AND COALESCE(adoption_state, '') != 'withdrawn'
                      AND NOT {_SQL_IS_VENDORED} AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                      AND COALESCE(archetype, '') != 'qa_render'
                    ORDER BY mtime_ns DESC
                    LIMIT 24;
                    """,
                    [b_sub_pid],
                ).fetchall()
        else:
            f_prefilter = (
                "AND (is_canonical = 1 OR COALESCE(review_state, '') = 'verified' OR COALESCE(adoption_state, '') IN ('adopted','submitted','published') OR metadata_json LIKE '%\"curated_figure\"%' OR LOWER(name) LIKE '%approval%')"
                if b_total > 200
                else ""
            )
            f_sk_expr = sql_stack_fast_expr if b_total > 200 else sql_stack_expr
            f_rows = conn.execute(
                f"""
                SELECT {_LIGHT_FILE_COLS}, ({f_sk_expr}) AS _sk_tag FROM files
                WHERE {b_where}
                  {f_prefilter}
                  AND COALESCE(review_state, '') != 'rejected'
                  AND COALESCE(adoption_state, '') != 'withdrawn'
                  AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                  AND (
                      COALESCE(review_state, '') = 'verified'
                      OR {_PROJ_TAB_SQL['adopted']}
                      OR ({_SQL_IS_CURATED_FIGURE})
                  )
                ORDER BY
                    CASE
                        WHEN COALESCE(review_state, '') = 'verified' AND COALESCE(adoption_state, '') IN ('submitted', 'published') THEN 0
                        WHEN COALESCE(review_state, '') = 'verified' THEN 1
                        ELSE 2
                    END ASC,
                    COALESCE(is_regenerable, 0) ASC,
                    CASE WHEN verification_tier IN ('ai_draft', 'regenerable', 'superseded') OR archetype = 'qa_render' OR COALESCE(origin, '') = 'agent' THEN 1 ELSE 0 END ASC,
                    {_SQL_ADOPTED_PRIORITY_ORDER}
                LIMIT 120;
                """,
                scope_params,
            ).fetchall()
            if not f_rows and b_total > 0:
                f_rows = conn.execute(
                    f"""
                    SELECT {_LIGHT_FILE_COLS}, ({sql_stack_expr}) AS _sk_tag FROM files
                    WHERE {b_where}
                      AND COALESCE(review_state, '') != 'rejected'
                      AND COALESCE(adoption_state, '') != 'withdrawn'
                      AND NOT {_SQL_IS_VENDORED} AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                      AND COALESCE(archetype, '') != 'qa_render'
                    ORDER BY
                        COALESCE(is_regenerable, 0) ASC,
                        CASE WHEN verification_tier IN ('ai_draft', 'regenerable', 'superseded') OR COALESCE(origin, '') = 'agent' THEN 1 ELSE 0 END ASC,
                        CASE WHEN LOWER(ext) IN ('.tif','.tiff','.png','.jpg','.pdf','.html','.pptx','.emd','.py','.md','.xlsx') THEN 0 ELSE 1 END ASC,
                        is_canonical DESC, verify_weight DESC, mtime_iso DESC, mtime_ns DESC
                    LIMIT 24;
                    """,
                    scope_params,
                ).fetchall()
        face_rows_by_bid[bid] = list(f_rows)
        all_card_fids.extend(str(r["id"]) for r in f_rows)

        # Recency promotion query: guarantee 1-2 genuinely recent (<= 14d) real files surface in visible cards
        bt = branch_temporal[bid]
        if bt["recent_count_14d"] > 0:
            if is_mega_branch and is_umbrella and b_sub_pid:
                promo_rows = list(
                    conn.execute(
                        f"""
                        SELECT {_LIGHT_FILE_COLS}, ({sql_stack_expr}) AS _sk_tag
                        FROM files INDEXED BY idx_files_ext_mtime
                        WHERE ext IN ('.pdf', '.pptx', '.docx', '.xlsx', '.html', '.htm', '.png', '.svg', '.md', '.py', '.ipynb', '.opju', '.mph', '.tif', '.tiff')
                          AND mtime_ns >= ?
                          AND +project_id = ? AND +is_excluded = 0
                          AND COALESCE(review_state, '') != 'rejected'
                          AND COALESCE(adoption_state, '') != 'withdrawn'
                          AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
                          AND COALESCE(archetype, '') != 'qa_render'
                          AND COALESCE(origin, '') != 'agent'
                          AND NOT {_SQL_IS_VENDORED}
                          AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                        ORDER BY
                            COALESCE(is_regenerable, 0) ASC,
                            CASE WHEN ext IN ('.html','.htm','.pdf','.pptx','.docx','.png','.svg','.md','.py') THEN 0 ELSE 1 END ASC,
                            mtime_ns DESC
                        LIMIT 8;
                        """,
                        [cutoff_14d_ns, b_sub_pid],
                    ).fetchall()
                )
            else:
                promo_rows = list(
                    conn.execute(
                        f"""
                        SELECT {_LIGHT_FILE_COLS}, ({sql_stack_expr}) AS _sk_tag FROM files
                        WHERE {b_where}
                          AND NULLIF(mtime_iso, '') >= ?
                          AND COALESCE(review_state, '') != 'rejected'
                          AND COALESCE(adoption_state, '') != 'withdrawn'
                          AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
                          AND COALESCE(archetype, '') != 'qa_render'
                          AND COALESCE(verification_tier, '') NOT IN ('ai_draft', 'regenerable', 'superseded')
                          AND COALESCE(origin, '') != 'agent'
                          AND NOT {_SQL_IS_VENDORED}
                          AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                          AND COALESCE(is_regenerable, 0) = 0
                          AND LOWER(ext) NOT IN ('.log', '.lock', '.tmp', '.pyc', '.pyo', '.bak', '.cache')
                        ORDER BY mtime_iso DESC, mtime_ns DESC
                        LIMIT 8;
                        """,
                        [*scope_params, cutoff_14d_iso],
                    ).fetchall()
                )
                if len(promo_rows) < 2:
                    seen_p = {str(r["id"]) for r in promo_rows}
                    fb_rows = conn.execute(
                        f"""
                        SELECT {_LIGHT_FILE_COLS}, ({sql_stack_expr}) AS _sk_tag FROM files
                        WHERE {b_where}
                          AND NULLIF(mtime_iso, '') >= ?
                          AND COALESCE(review_state, '') != 'rejected'
                          AND COALESCE(adoption_state, '') != 'withdrawn'
                          AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
                          AND COALESCE(archetype, '') != 'qa_render'
                          AND NOT {_SQL_IS_VENDORED}
                          AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                          AND LOWER(ext) NOT IN ('.log', '.lock', '.tmp', '.pyc', '.pyo', '.bak', '.cache')
                        ORDER BY
                            COALESCE(is_regenerable, 0) ASC,
                            CASE WHEN LOWER(ext) IN ('.pdf','.pptx','.ppt','.docx','.doc','.html','.htm','.md','.png','.svg','.tif','.tiff','.jpg','.jpeg','.py','.ipynb','.xlsx','.opju') THEN 0 ELSE 1 END ASC,
                            mtime_iso DESC, mtime_ns DESC
                        LIMIT 8;
                        """,
                        [*scope_params, cutoff_14d_iso],
                    ).fetchall()
                    for fr_fb in fb_rows:
                        if str(fr_fb["id"]) not in seen_p:
                            seen_p.add(str(fr_fb["id"]))
                            promo_rows.append(fr_fb)
            recent_promo_by_bid[bid] = promo_rows
            all_card_fids.extend(str(r["id"]) for r in promo_rows)

        # Sample pool for non-face-up stacks (column-only fast classifier on >100-row branches; avoids 40-LIKE backfill scans!)
        active_sks = [sk for sk in ("version_history", "raw_bulk", "ai_process", "env_deps") if b_stats.get(sk, (0, 0))[0] > 0]
        if active_sks:
            sql_sample_sk = sql_stack_fast_expr if b_total > 100 else sql_stack_expr
            if is_mega_branch and is_umbrella and b_sub_pid:
                sample_pool = list(
                    conn.execute(
                        f"""
                        SELECT {_LIGHT_FILE_COLS}, ({sql_sample_sk}) AS _sk_tag
                        FROM files
                        WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 1
                        LIMIT 60;
                        """,
                        [b_sub_pid],
                    ).fetchall()
                ) + list(
                    conn.execute(
                        f"""
                        SELECT {_LIGHT_FILE_COLS}, ({sql_sample_sk}) AS _sk_tag
                        FROM files
                        WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 0
                        LIMIT 60;
                        """,
                        [b_sub_pid],
                    ).fetchall()
                )
            else:
                order_clause = (
                    "ORDER BY COALESCE(is_regenerable, 0) ASC, mtime_iso DESC, mtime_ns DESC"
                    if b_total <= 600
                    else ""
                )
                sample_pool = conn.execute(
                    f"""
                    SELECT {_LIGHT_FILE_COLS}, ({sql_sample_sk}) AS _sk_tag
                    FROM files
                    WHERE {b_where}
                    {order_clause}
                    LIMIT 140;
                    """,
                    scope_params,
                ).fetchall()
            vh_samples: list[sqlite3.Row] = []
            for sr in sample_pool:
                sk_t = str(sr["_sk_tag"])
                if sk_t == "version_history" and len(vh_samples) < 36:
                    vh_samples.append(sr)
                if sk_t in active_sks:
                    lst = stack_rows_by_bid_sk.setdefault((bid, sk_t), [])
                    if len(lst) < 32:
                        lst.append(sr)
                        all_card_fids.append(str(sr["id"]))
            # Backfill any active stack that didn't appear in initial sample ONLY on tiny branches (<=120 rows)
            if b_total <= 120:
                for sk in active_sks:
                    if not stack_rows_by_bid_sk.get((bid, sk)):
                        sk_lim = 24 if sk == "version_history" else 12
                        sk_rows = conn.execute(
                            f"""
                            SELECT {_LIGHT_FILE_COLS}, ({sql_stack_expr}) AS _sk_tag FROM files
                            WHERE {b_where} AND ({sql_stack_expr}) = ?
                            LIMIT {sk_lim};
                            """,
                            [*scope_params, sk],
                        ).fetchall()
                        stack_rows_by_bid_sk[(bid, sk)] = list(sk_rows)[:24]
                        if sk == "version_history":
                            vh_samples.extend(sk_rows)
                        all_card_fids.extend(str(r["id"]) for r in sk_rows[:24])
            vh_sample_by_bid[bid] = vh_samples

    if target_row is not None:
        all_card_fids.append(str(target_row["id"]))

    uniq_fids = list(dict.fromkeys(all_card_fids))
    media_id_by_fid: dict[str, str] = {}
    slide_cnt_by_fid: dict[str, int] = {}
    if uniq_fids:
        for i_chunk in range(0, len(uniq_fids), 400):
            sub_u = uniq_fids[i_chunk : i_chunk + 400]
            ph_u = ",".join("?" for _ in sub_u)
            for mr in conn.execute(
                f"SELECT id, file_id FROM media_assets WHERE file_id IN ({ph_u});", sub_u
            ).fetchall():
                media_id_by_fid[str(mr["file_id"])] = str(mr["id"])
            for sr in conn.execute(
                f"SELECT file_id, COUNT(*) AS c FROM ppt_slides WHERE file_id IN ({ph_u}) GROUP BY file_id;",
                sub_u,
            ).fetchall():
                slide_cnt_by_fid[str(sr["file_id"])] = int(sr["c"] or 0)

    branches_out: list[dict[str, Any]] = []
    target_locator: dict[str, Any] | None = None
    card_to_branch_id: dict[str, str] = {}
    subproj_to_branch_id: dict[str, str] = {}
    fast_card_memo: dict[tuple[str, int], dict[str, Any]] = {}

    for bs in branch_specs:
        bid = bs["branch_id"]
        if bs.get("subproject_id") and bs["subproject_id"] not in subproj_to_branch_id:
            subproj_to_branch_id[str(bs["subproject_id"])] = bid
        b_stats = stats_by_branch.get(bid) or {}
        b_total = sum(v[0] for v in b_stats.values())
        contains_tgt = bool(target_row is not None and target_bid == bid)
        if b_total == 0 and not contains_tgt:
            continue

        face_cards: list[dict[str, Any]] = []
        vis_sk_counts: dict[str, int] = {}
        seen_face_ids: set[str] = set()
        seen_face_sha: set[str] = set()
        seen_face_nmsz: set[str] = set()
        seen_face_name: set[str] = set()
        seen_face_vgroup: set[str] = set()
        seen_face_rev_fam: set[tuple[str, str, str]] = set()
        seen_face_doc_pair: set[tuple[str, str]] = set()
        seen_face_xdir_pair: set[str] = set()
        overflow_real_rows: list[sqlite3.Row] = []
        collapsed_sibling_rows: list[sqlite3.Row] = []
        popped_stack_lbl: str | None = None

        _row_keys_memo: dict[str, tuple[str | None, str, str, str | None, tuple[str, str, str] | None, tuple[str, str] | None, str | None]] = {}
        _tier_memo: dict[str, int] = {}

        def _cached_tier(fr: sqlite3.Row) -> int:
            fid_t = str(fr["id"])
            hit_t = _tier_memo.get(fid_t)
            if hit_t is not None:
                return hit_t
            t_val = _file_deliverable_tier(fr, is_general_domain=is_general_domain)
            _tier_memo[fid_t] = t_val
            return t_val

        def _row_keys_for_branch(fr: sqlite3.Row) -> tuple[str | None, str, str, str | None, tuple[str, str, str] | None, tuple[str, str] | None, str | None]:
            fid_c = str(fr["id"])
            hit_k = _row_keys_memo.get(fid_c)
            if hit_k is not None:
                return hit_k
            nm_c = str(fr["name"] or "")
            ex_l = normalize_ext(str(fr["ext"] or ""), nm_c)
            pdir_l = str(_rget(fr, "parent_dir") or "").replace("\\", "/").strip("/").lower()
            if not pdir_l:
                rel_norm = str(fr["rel_path"] or "").replace("\\", "/").strip("/")
                pdir_l = rel_norm.rsplit("/", 1)[0].lower() if "/" in rel_norm else ""
            sha_k, nmsz_k, nm_k = _file_dedup_keys(fr)
            vg_k = file_to_version_group.get(fid_c)
            rev_stem = _compute_cjk_aware_revision_stem(nm_c, ex_l)
            rev_fam_k = (pdir_l, ex_l, rev_stem) if rev_stem else None
            doc_pair_k = (pdir_l, rev_stem) if (rev_stem and ex_l in _DOC_PAIR_EXTS) else None
            xdir_pair_k = (
                rev_stem
                if (
                    rev_stem
                    and len(rev_stem) >= 6
                    and rev_stem not in _GENERIC_XDIR_PAIR_STEMS_API
                    and ex_l in _DOC_PAIR_EXTS
                )
                else None
            )
            res_k = (sha_k, nmsz_k, nm_k, vg_k, rev_fam_k, doc_pair_k, xdir_pair_k)
            _row_keys_memo[fid_c] = res_k
            return res_k

        def _register_face_keys(fr: sqlite3.Row) -> None:
            sha_k, nmsz_k, nm_k, vg_k, rev_fam_k, doc_pair_k, xdir_pair_k = _row_keys_for_branch(fr)
            if sha_k is not None:
                seen_face_sha.add(sha_k)
            seen_face_nmsz.add(nmsz_k)
            seen_face_name.add(nm_k)
            if vg_k is not None:
                seen_face_vgroup.add(vg_k)
            if rev_fam_k is not None:
                seen_face_rev_fam.add(rev_fam_k)
            if doc_pair_k is not None:
                seen_face_doc_pair.add(doc_pair_k)
            if xdir_pair_k is not None:
                seen_face_xdir_pair.add(xdir_pair_k)

        def _try_add_face_row(fr: sqlite3.Row, *, allow_tier3: bool = False) -> bool:
            fid_c = str(fr["id"])
            rel_c = str(fr["rel_path"] or "")
            if fid_c in seen_face_ids or "%20" in rel_c or is_priv_st(rel_c):
                return False
            tier_c = _cached_tier(fr)
            if tier_c >= 4 or (tier_c == 3 and not allow_tier3):
                return False
            sha_k, nmsz_k, nm_k, vg_k, rev_fam_k, doc_pair_k, xdir_pair_k = _row_keys_for_branch(fr)
            is_exact_dup = (
                (sha_k is not None and sha_k in seen_face_sha)
                or nmsz_k in seen_face_nmsz
                or nm_k in seen_face_name
            )
            if is_exact_dup:
                return False
            is_family_dup = (
                (vg_k is not None and vg_k in seen_face_vgroup)
                or (rev_fam_k is not None and rev_fam_k in seen_face_rev_fam)
                or (doc_pair_k is not None and doc_pair_k in seen_face_doc_pair)
                or (xdir_pair_k is not None and xdir_pair_k in seen_face_xdir_pair)
            )
            if is_family_dup:
                collapsed_sibling_rows.append(fr)
                return False
            if len(face_cards) >= 5:
                overflow_real_rows.append(fr)
                return False
            _register_face_keys(fr)
            seen_face_ids.add(fid_c)
            sk_tag = str(fr["_sk_tag"]) if "_sk_tag" in fr.keys() and fr["_sk_tag"] else "face_up"
            vis_sk_counts[sk_tag] = vis_sk_counts.get(sk_tag, 0) + 1
            card_to_branch_id[fid_c] = bid
            face_cards.append(
                _serialize_structure_card(
                    fr,
                    media_id_by_fid=media_id_by_fid,
                    slide_cnt_by_fid=slide_cnt_by_fid,
                    target_file_id=None,
                    thumb_w=420,
                    user_decision_map=user_decision_map,
                    now_utc=now_utc,
                    project_roots=project_roots_tuple,
                    fast_summary=True,
                )
            )
            return True

        if contains_tgt and target_row is not None:
            tfid = str(target_row["id"])
            if target_skind and target_skind != "face_up" and target_skind in _STACK_KIND_LABELS:
                popped_stack_lbl = _STACK_KIND_LABELS[target_skind]
            t_card = _serialize_structure_card(
                target_row,
                media_id_by_fid=media_id_by_fid,
                slide_cnt_by_fid=slide_cnt_by_fid,
                target_file_id=tfid,
                popped_from_stack=popped_stack_lbl,
                thumb_w=420,
                now_utc=now_utc,
                project_roots=project_roots_tuple,
            )
            face_cards.append(t_card)
            seen_face_ids.add(tfid)
            _register_face_keys(target_row)
            vis_sk_counts[target_skind or "face_up"] = vis_sk_counts.get(target_skind or "face_up", 0) + 1
            card_to_branch_id[tfid] = bid

            sk_cnt_for_msg = b_stats.get(target_skind or "", (1, 0))[0]
            parent_dir_seg = Path(str(target_row["rel_path"] or "")).parent.name or bs["label"]
            if popped_stack_lbl:
                pos_zh = f"位于「{bs['label']}」分支 · 从 {sk_cnt_for_msg} 张{popped_stack_lbl}叠层中抽出定位"
            else:
                pos_zh = f"位于「{bs['label']}」分支的核心定稿层（{t_card['role_badge']}）"
            target_locator = {
                "file_id": tfid,
                "media_id": t_card["media_id"],
                "name": t_card["name"],
                "rel_path": t_card["rel_path"],
                "abs_path": t_card["abs_path"],
                "human_summary": t_card["human_summary"],
                "thumb_url": t_card["thumb_url"],
                "preview_kind": t_card["preview_kind"],
                "role_badge": t_card["role_badge"],
                "branch_id": bid,
                "branch_label": bs["label"],
                "stack_kind": None if target_skind == "face_up" else target_skind,
                "breadcrumb": [
                    str(prow["short_label"] or prow["name"]),
                    bs["label"],
                    parent_dir_seg,
                    t_card["name"],
                ],
                "position_summary_zh": pos_zh,
            }

        # Step 1: Promote 1-2 genuinely recent (<= 14d) deliverables to top of visible primary_items / face_up_cards
        promo_pool = recent_promo_by_bid.get(bid, [])
        has_real_promo = any(_cached_tier(r) <= 2 for r in promo_pool)
        promo_added = 0
        for pr_rec in promo_pool:
            if promo_added >= 2 or len(face_cards) >= 5:
                break
            # Allow Tier 3 recent simulation deliverables ONLY when branch has < 2 real recent files (and never Tier 4 junk!)
            if _try_add_face_row(pr_rec, allow_tier3=(not has_real_promo)):
                promo_added += 1

        # Step 2: Fill remaining visible slots up to 5 with deduplicated real deliverables (Tier 0-2 strictly first!)
        # When choosing among same-dir same-stem doc pairs (e.g. .pdf vs .docx) or CJK revisions (采购1.xlsx vs 采购.xlsx),
        # sort ties so newest mtime_iso & .pdf preferred over older sibling!
        raw_face_pool = list(face_rows_by_bid.get(bid, []))
        real_face_pool = [r for r in raw_face_pool if _cached_tier(r) <= 2]
        real_face_pool.sort(
            key=lambda r: (
                _cached_tier(r),
                -(int(_rget(r, "mtime_ns") or 0)),
                0 if normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) == ".pdf" else 1,
            )
        )
        # Keep priority order for high-tier docs/showcases while ensuring newest copy wins within any duplicate/revision family
        best_by_fam: dict[tuple[str, str, str], sqlite3.Row] = {}
        best_by_pair: dict[tuple[str, str], sqlite3.Row] = {}
        best_by_name: dict[str, sqlite3.Row] = {}
        for r_rf in real_face_pool:
            _, _, nm_k, _, rf_k, dp_k, _ = _row_keys_for_branch(r_rf)
            if nm_k not in best_by_name:
                best_by_name[nm_k] = r_rf
            if rf_k is not None and rf_k not in best_by_fam:
                best_by_fam[rf_k] = r_rf
            if dp_k is not None and dp_k not in best_by_pair:
                best_by_pair[dp_k] = r_rf

        ordered_real_candidates: list[sqlite3.Row] = []
        seen_ord_ids: set[str] = set()
        for r_orig in raw_face_pool:
            if _cached_tier(r_orig) > 2:
                continue
            _, _, nm_k, _, rf_k, dp_k, _ = _row_keys_for_branch(r_orig)
            # Substitute the newest/canonical winner of its name/revision/doc-pair family first
            for rep in (
                best_by_name.get(nm_k),
                best_by_fam.get(rf_k) if rf_k else None,
                best_by_pair.get(dp_k) if dp_k else None,
                r_orig,
            ):
                if rep is not None:
                    rid = str(rep["id"])
                    if rid not in seen_ord_ids:
                        seen_ord_ids.add(rid)
                        ordered_real_candidates.append(rep)

        for fr in ordered_real_candidates:
            _try_add_face_row(fr, allow_tier3=False)

        # Fallback ONLY if branch has ZERO Tier 0-2 real deliverables: allow non-junk Tier 3 (never Tier 4 ai_process_junk/qa_render!)
        if not face_cards:
            for fr in raw_face_pool:
                if len(face_cards) >= 5:
                    break
                _try_add_face_row(fr, allow_tier3=True)

        # Step 3: Build unified `folded_items` (up to 48 deduplicated remaining items, REAL deliverables first, newest-first, AI/regenerable at tail!)
        seen_folded_ids: set[str] = set(seen_face_ids)
        seen_folded_sha: set[str] = set(seen_face_sha)
        seen_folded_nmsz: set[str] = set(seen_face_nmsz)
        seen_folded_name: set[str] = set(seen_face_name)

        # Combine remaining real deliverables + non-face-up stack candidates + collapsed older versions/siblings
        folded_candidate_rows: list[tuple[int, int, str, sqlite3.Row]] = []
        # bucket 0 = distinct remaining real deliverables (not same-dir docpair/version shadow of primary)
        # bucket 1 = collapsed older versions / sibling format copies (still real files, behind distinct deliverables)
        # bucket 2 = Tier 3 (ai_draft / regenerable)
        # bucket 3 = Tier 4 (ai_process_junk / qa_render / env_deps / superseded)
        for r_ov in overflow_real_rows:
            t_r = _cached_tier(r_ov)
            iso_r = _iso_from_mtime(_rget(r_ov, "mtime_iso"), mtime_ns=int(_rget(r_ov, "mtime_ns") or 0)) or ""
            folded_candidate_rows.append((0 if t_r <= 2 else (2 if t_r == 3 else 3), t_r, iso_r, r_ov))
        for r_cs in collapsed_sibling_rows:
            t_r = _cached_tier(r_cs)
            iso_r = _iso_from_mtime(_rget(r_cs, "mtime_iso"), mtime_ns=int(_rget(r_cs, "mtime_ns") or 0)) or ""
            folded_candidate_rows.append((1 if t_r <= 2 else (2 if t_r == 3 else 3), t_r, iso_r, r_cs))
        for sk_c in ("version_history", "raw_bulk", "ai_process", "env_deps"):
            for r_st in stack_rows_by_bid_sk.get((bid, sk_c), []):
                t_r = _cached_tier(r_st)
                iso_r = _iso_from_mtime(_rget(r_st, "mtime_iso"), mtime_ns=int(_rget(r_st, "mtime_ns") or 0)) or ""
                bkt = 0 if (t_r <= 2 and sk_c != "env_deps") else (2 if (t_r == 3 and sk_c != "env_deps") else 3)
                folded_candidate_rows.append((bkt, t_r, iso_r, r_st))

        # Sort strictly: real deliverables first (bucket 0 -> 1 -> 2 -> 3), then tier, then newest-first (iso DESC)
        folded_candidate_rows.sort(
            key=lambda x: (x[0], x[1], x[2]),
            reverse=False,
        )
        # Re-sort with bucket ASC, tier ASC, iso DESC cleanly
        folded_candidate_rows.sort(key=lambda x: (x[0], x[1]))
        # Partition by (bucket, tier) and sort each partition newest-first
        grouped_fc: dict[tuple[int, int], list[tuple[str, sqlite3.Row]]] = {}
        for bkt, tr, iso_s, r_obj in folded_candidate_rows:
            grouped_fc.setdefault((bkt, tr), []).append((iso_s, r_obj))

        folded_items_out: list[dict[str, Any]] = []
        folded_real_cards: list[dict[str, Any]] = []
        seen_folded_docpair_real: set[tuple[str, str]] = set(seen_face_doc_pair)
        seen_folded_revfam_real: set[tuple[str, str, str]] = set(seen_face_rev_fam)

        for grp_k in sorted(grouped_fc.keys()):
            bkt, tr = grp_k
            part_rows = sorted(grouped_fc[grp_k], key=lambda pair: pair[0], reverse=True)
            for _, r_obj in part_rows:
                if len(folded_items_out) >= 48:
                    break
                fid_f = str(r_obj["id"])
                rel_f = str(r_obj["rel_path"] or "")
                if fid_f in seen_folded_ids or "%20" in rel_f or is_priv_st(rel_f):
                    continue
                sha_k, nmsz_k, nm_k, _, rf_k, dp_k, _ = _row_keys_for_branch(r_obj)
                if (
                    (sha_k is not None and sha_k in seen_folded_sha)
                    or nmsz_k in seen_folded_nmsz
                    or nm_k in seen_folded_name
                ):
                    continue
                # For bucket 0 real deliverables, avoid duplicating same-dir .docx/.pdf pair at front of folded_items
                if bkt == 0 and dp_k is not None and dp_k in seen_folded_docpair_real:
                    continue
                seen_folded_ids.add(fid_f)
                if sha_k is not None:
                    seen_folded_sha.add(sha_k)
                seen_folded_nmsz.add(nmsz_k)
                seen_folded_name.add(nm_k)
                if bkt == 0 and dp_k is not None:
                    seen_folded_docpair_real.add(dp_k)
                if bkt == 0 and rf_k is not None:
                    seen_folded_revfam_real.add(rf_k)
                card_to_branch_id.setdefault(fid_f, bid)
                memo_k = (fid_f, 360)
                s_card = fast_card_memo.get(memo_k)
                if s_card is None:
                    s_card = _serialize_structure_card(
                        r_obj,
                        media_id_by_fid=media_id_by_fid,
                        slide_cnt_by_fid=slide_cnt_by_fid,
                        target_file_id=None,
                        thumb_w=360,
                        user_decision_map=user_decision_map,
                        now_utc=now_utc,
                        project_roots=project_roots_tuple,
                        fast_summary=True,
                    )
                    fast_card_memo[memo_k] = s_card
                folded_items_out.append(s_card)
                if bkt <= 1 and tr <= 2:
                    folded_real_cards.append(s_card)

        # Compute accurate `folded_count` & `folded_is_versions` (True ONLY when folded items are primarily superseded older versions)
        folded_total_raw = max(0, b_total - len(face_cards))
        face_up_sql_cnt = b_stats.get("face_up", (0, 0))[0]
        overflow_face_up_cnt = max(0, face_up_sql_cnt - vis_sk_counts.get("face_up", 0))
        vh_cnt_rem = max(0, b_stats.get("version_history", (0, 0))[0] - vis_sk_counts.get("version_history", 0))
        bt_cur = branch_temporal[bid]

        folded_is_versions = False
        if folded_total_raw > 0 and vh_cnt_rem > 0 and (vh_cnt_rem / folded_total_raw) > 0.5:
            vh_samples = [
                sr
                for sr in vh_sample_by_bid.get(bid, [])
                if str(sr["id"]) not in seen_face_ids and not is_priv_st(str(sr["rel_path"] or ""))
            ]
            fam_counts: dict[tuple[str, str], int] = {}
            for fc_item in face_cards:
                ex_f = normalize_ext(str(fc_item.get("ext") or ""), str(fc_item.get("name") or ""))
                fk_f = _compute_cjk_aware_revision_stem(str(fc_item.get("name") or ""), ex_f)
                if fk_f:
                    fam_counts[(fk_f, ex_f)] = fam_counts.get((fk_f, ex_f), 0) + 1
            for sr in vh_samples:
                ex_s = normalize_ext(str(sr["ext"] or ""), str(sr["name"] or ""))
                fk_s = _compute_cjk_aware_revision_stem(str(sr["name"] or ""), ex_s)
                if fk_s:
                    fam_counts[(fk_s, ex_s)] = fam_counts.get((fk_s, ex_s), 0) + 1

            sample_ver_hits = 0
            for sr in vh_samples:
                # Ignore AI/regenerable QA render frames (e.g. svg_final/svg_output copies) — those are process intermediates, not human version chains!
                if str(_rget(sr, "archetype") or "") == "qa_render" or int(_rget(sr, "is_regenerable") or 0) == 1:
                    continue
                sr_fid = str(sr["id"])
                sr_nm = str(sr["name"] or "")
                sr_ex = normalize_ext(str(sr["ext"] or ""), sr_nm)
                sr_fk = _compute_cjk_aware_revision_stem(sr_nm, sr_ex)
                sr_vt = str(_rget(sr, "verification_tier") or "")
                sr_vs = str(_rget(sr, "version_state") or "")
                is_true_ver = (
                    sr_fid in lineage_older_fids
                    or sr_vt == "superseded"
                    or sr_vs == "duplicate"
                    or (bool(sr_fk) and fam_counts.get((sr_fk, sr_ex), 0) >= 2)
                    or (bool(_RE_VERSION_STEM_MARKER.search(sr_nm)) and sr_vs in ("historical", "duplicate"))
                )
                if is_true_ver:
                    sample_ver_hits += 1

            sql_ver_ratio = float(bt_cur["true_ver_folded_cnt"]) / float(folded_total_raw)
            sample_ver_ratio = (
                (float(sample_ver_hits) / float(len(vh_samples))) * (float(vh_cnt_rem) / float(folded_total_raw))
                if vh_samples
                else 0.0
            )
            folded_is_versions = max(sql_ver_ratio, sample_ver_ratio) >= 0.5
        elif folded_total_raw > 0 and vh_cnt_rem == 0 and overflow_face_up_cnt > 0 and collapsed_sibling_rows and len(collapsed_sibling_rows) >= folded_total_raw:
            folded_is_versions = True

        stacks_out: list[dict[str, Any]] = []
        # Prepend overflow real deliverables stack FIRST so real manuals/reports are NEVER hidden behind AI draft stacks!
        if overflow_face_up_cnt > 0 and folded_real_cards:
            ov_isos = [c["mtime_iso"] for c in folded_real_cards if c.get("mtime_iso")]
            stacks_out.append(
                {
                    "stack_id": f"{bid}::more_deliverables",
                    "stack_kind": "more_deliverables",
                    "label": _STACK_KIND_LABELS["more_deliverables"],
                    "count": overflow_face_up_cnt,
                    "total_bytes": sum(int(c.get("size_bytes") or 0) for c in folded_real_cards),
                    "contains_target": False,
                    "latest_mtime_iso": max(ov_isos) if ov_isos else bt_cur["latest_mtime_iso"],
                    "oldest_mtime_iso": min(ov_isos) if ov_isos else bt_cur["oldest_mtime_iso"],
                    "recent_count_7d": sum(1 for c in folded_real_cards if c.get("is_recent_7d")),
                    "recent_count_30d": sum(1 for c in folded_real_cards if c.get("is_recent_30d")),
                    "is_versions": False,
                    "top_cards": folded_real_cards[:48],
                }
            )

        # Order remaining stacks strictly: version_history / raw_bulk BEFORE ai_process / env_deps
        for sk in ("version_history", "raw_bulk", "ai_process", "env_deps"):
            sk_cnt_orig, sk_bytes = b_stats.get(sk, (0, 0))
            sk_cnt = max(0, sk_cnt_orig - vis_sk_counts.get(sk, 0))
            if sk_cnt <= 0:
                continue
            sk_seen_names: set[str] = set(seen_face_name)
            sk_seen_shas: set[str] = set(seen_face_sha)
            top_previews: list[dict[str, Any]] = []
            for sr in stack_rows_by_bid_sk.get((bid, sk), []):
                sfid = str(sr["id"])
                srel = str(sr["rel_path"] or "")
                if sfid in seen_face_ids or "%20" in srel or is_priv_st(srel):
                    continue
                s_sha, _, s_nm = _file_dedup_keys(sr)
                if (s_sha is not None and s_sha in sk_seen_shas) or s_nm in sk_seen_names:
                    continue
                if s_sha is not None:
                    sk_seen_shas.add(s_sha)
                sk_seen_names.add(s_nm)
                card_to_branch_id.setdefault(sfid, bid)
                memo_sk = (sfid, 360)
                sk_card = fast_card_memo.get(memo_sk)
                if sk_card is None:
                    sk_card = _serialize_structure_card(
                        sr,
                        media_id_by_fid=media_id_by_fid,
                        slide_cnt_by_fid=slide_cnt_by_fid,
                        target_file_id=None,
                        thumb_w=360,
                        now_utc=now_utc,
                        project_roots=project_roots_tuple,
                        fast_summary=True,
                    )
                    fast_card_memo[memo_sk] = sk_card
                top_previews.append(sk_card)
                if len(top_previews) >= 48:
                    break
            st_meta = stack_temporal_by_branch.get(bid, {}).get(sk) or {}
            stacks_out.append(
                {
                    "stack_id": f"{bid}::{sk}",
                    "stack_kind": sk,
                    "label": _STACK_KIND_LABELS[sk],
                    "count": sk_cnt,
                    "total_bytes": sk_bytes,
                    "contains_target": bool(contains_tgt and target_skind == sk),
                    "latest_mtime_iso": st_meta.get("latest_mtime_iso"),
                    "oldest_mtime_iso": st_meta.get("oldest_mtime_iso"),
                    "recent_count_7d": int(st_meta.get("recent_count_7d") or 0),
                    "recent_count_30d": int(st_meta.get("recent_count_30d") or 0),
                    "is_versions": bool(sk == "version_history" and folded_is_versions),
                    "top_cards": top_previews[:48],
                }
            )

        branches_out.append(
            {
                "branch_id": bid,
                "label": bs["label"],
                "subtitle": bs["subtitle"],
                "subproject_id": bs["subproject_id"],
                "total_count": b_total,
                "folded_count": folded_total_raw,
                "contains_target": contains_tgt,
                "latest_mtime_iso": bt_cur["latest_mtime_iso"],
                "oldest_mtime_iso": bt_cur["oldest_mtime_iso"],
                "recent_count_7d": int(bt_cur["recent_count_7d"]),
                "recent_count_30d": int(bt_cur["recent_count_30d"]),
                "folded_is_versions": folded_is_versions,
                "face_up_cards": face_cards,
                "primary_items": face_cards,
                "folded_items": folded_items_out,
                "card_stacks": stacks_out,
            }
        )

    # For large umbrella projects (>4 branches), ensure recently active child branches surface within top 4
    if is_umbrella and len(branches_out) > 4:
        trunk_brs = [b for b in branches_out if b.get("subproject_id") == project_id]
        child_brs = [b for b in branches_out if b.get("subproject_id") != project_id]
        recent_children = [b for b in child_brs if int(b.get("recent_count_7d") or 0) > 0]
        recent_children.sort(key=lambda b: str(b.get("latest_mtime_iso") or ""), reverse=True)
        other_children = [b for b in child_brs if int(b.get("recent_count_7d") or 0) <= 0]
        branches_out = [*trunk_brs, *recent_children, *other_children]

    key_sessions: list[dict[str, Any]] = []
    accepted_session_keys: list[tuple[str, datetime | None]] = []
    seen_ks_conv_ids: set[str] = set()
    seen_ks_agent_title: set[tuple[str, str]] = set()
    seen_ks_agent_title_snip: set[tuple[str, str, str]] = set()
    for ar in conn.execute(
        f"""
        SELECT a.id, a.conversation_id, a.agent, a.step_index, a.rollout_ordinal,
               a.line_number, a.source_coord_kind, a.is_user_correction, a.title, a.summary,
               a.created_at,
               c.native_id, c.deep_link_uri, c.last_modified_at
        FROM conversation_anchors a
        JOIN conversations c ON c.id = a.conversation_id
        WHERE a.project_id IN ({ph_sc}) AND a.is_duplicate_branch = 0
        ORDER BY a.is_user_correction DESC, a.signal_score DESC, a.created_at DESC
        LIMIT 36;
        """,
        scope_pids,
    ).fetchall():
        conv_id_s = str(ar["conversation_id"])
        agent_s = str(ar["agent"] or "").strip().lower()
        title_clean = clean_anchor_text(str(ar["title"] or ""), 120)
        summary_clean = clean_anchor_text(str(ar["summary"] or ""), 200)
        eff_iso = _iso_from_mtime(ar["created_at"]) or _iso_from_mtime(ar["last_modified_at"])
        eff_dt = _parse_utc_iso_dt(eff_iso)
        norm_t = _normalize_session_dedup_key(title_clean)
        at_key = (agent_s, title_clean[:48].strip().lower())
        ats_key = (agent_s, title_clean[:48].strip().lower(), summary_clean[:64].strip().lower())
        if (
            conv_id_s in seen_ks_conv_ids
            or (at_key[1] and at_key in seen_ks_agent_title)
            or (ats_key[1] and ats_key in seen_ks_agent_title_snip)
            or _is_duplicate_session_entry(norm_t, eff_dt, accepted_session_keys)
        ):
            continue
        seen_ks_conv_ids.add(conv_id_s)
        if at_key[1]:
            seen_ks_agent_title.add(at_key)
        if ats_key[1]:
            seen_ks_agent_title_snip.add(ats_key)
        accepted_session_keys.append((norm_t, eff_dt))

        s_step = int(ar["step_index"]) if ar["step_index"] is not None else None
        s_ord = int(ar["rollout_ordinal"]) if ar["rollout_ordinal"] is not None else None
        s_line = int(ar["line_number"]) if _rget(ar, "line_number") is not None else None
        raw_ck = str(ar["source_coord_kind"] or "").strip()
        if raw_ck == "rollout_ordinal" or (s_step is None and s_ord is not None):
            ck_eff, cv_eff = "rollout_ordinal", s_ord
        elif raw_ck == "jsonl_line" or (s_step is None and s_ord is None and s_line is not None):
            ck_eff, cv_eff = "jsonl_line", s_line
        else:
            ck_eff, cv_eff = "step_index", s_step
        src_coord = (
            {
                "kind": ck_eff,
                "value": cv_eff,
                "session_id": conv_id_s,
                "anchor_id": str(ar["id"]),
            }
            if cv_eff is not None
            else None
        )
        ks_item = {
            "anchor_id": str(ar["id"]),
            "conversation_id": conv_id_s,
            "native_conversation_id": str(ar["native_id"] or ""),
            "title": title_clean,
            "summary": summary_clean,
            "agent": str(ar["agent"] or ""),
            "step_index": s_step,
            "rollout_ordinal": s_ord,
            "source_coord_kind": ck_eff if cv_eff is not None else raw_ck,
            "source_coord": src_coord,
            "is_user_correction": bool(int(ar["is_user_correction"] or 0)),
            "deep_link_uri": str(ar["deep_link_uri"] or ""),
            "created_at": _iso_from_mtime(ar["created_at"]),
            "last_modified_at": _iso_from_mtime(ar["last_modified_at"]) or eff_iso,
        }
        _attach_temporal_fields(ks_item, eff_iso, now_utc=now_utc)
        key_sessions.append(ks_item)
        if len(key_sessions) >= 3:
            break

    proj_lookup = {
        str(pr["id"]): {
            "name": str(pr["name"] or pr["id"]),
            "short_label": str(pr["short_label"] or pr["name"] or pr["id"]),
            "ownership": str(pr["ownership"] or "own_primary"),
            "domain": str(pr["domain"] or "research"),
        }
        for pr in conn.execute("SELECT id, name, short_label, ownership, domain FROM projects;").fetchall()
    }

    # Recent Activity & Exact `last_activity_at` across files & non-archived sessions (incl. child projects)
    conv_stat_row = conn.execute(
        f"""
        SELECT MAX(NULLIF(last_modified_at, '')) AS max_conv_iso,
               SUM(CASE WHEN NULLIF(last_modified_at, '') >= ? THEN 1 ELSE 0 END) AS recent_conv_7d
        FROM conversations
        WHERE project_id IN ({ph_sc}) AND is_archived = 0;
        """,
        [cutoff_7d_iso, *scope_pids],
    ).fetchone()
    project_max_conv_iso = _iso_from_mtime(conv_stat_row["max_conv_iso"]) if conv_stat_row else None
    recent_session_count_7d = int(conv_stat_row["recent_conv_7d"] or 0) if conv_stat_row else 0

    activity_cands = [t for t in (project_max_file_iso, project_max_conv_iso) if t]
    if activity_cands:
        last_activity_at: str | None = max(activity_cands)
    else:
        last_activity_at = _iso_from_mtime(prow["last_activity_at"])

    recent_candidates: list[dict[str, Any]] = []
    seen_rec_fids: set[str] = set()
    seen_rec_sha: set[str] = set()
    seen_rec_nmsz: set[str] = set()
    seen_rec_pid_nm: set[tuple[str, str]] = set()

    def _add_recent_file_candidate(fr: sqlite3.Row, *, tier_rank: int) -> bool:
        fid_r = str(fr["id"])
        rel_r = str(fr["rel_path"] or "")
        if fid_r in seen_rec_fids or "%20" in rel_r or is_priv_st(rel_r):
            return False
        nm_r = str(fr["name"] or "")
        ext_r = str(fr["ext"] or "")
        ext_rl = normalize_ext(ext_r, nm_r)
        if ext_rl in _RECENT_JUNK_EXTS:
            return False
        pid_r = str(_rget(fr, "project_id") or project_id)
        sha_k, nmsz_k, _ = _file_dedup_keys(fr)
        pid_nm_k = (pid_r, nm_r.strip().lower())
        if (sha_k is not None and sha_k in seen_rec_sha) or nmsz_k in seen_rec_nmsz or pid_nm_k in seen_rec_pid_nm:
            return False
        seen_rec_fids.add(fid_r)
        if sha_k is not None:
            seen_rec_sha.add(sha_k)
        seen_rec_nmsz.add(nmsz_k)
        seen_rec_pid_nm.add(pid_nm_k)

        t_f = _compute_temporal_fields(
            _rget(fr, "mtime_iso"),
            now_utc=now_utc,
            mtime_ns=int(_rget(fr, "mtime_ns") or 0),
        )
        dt_r = _parse_utc_iso_dt(t_f["mtime_iso"])
        b_key = str(fr["_bid"]) if "_bid" in fr.keys() and fr["_bid"] else card_to_branch_id.get(fid_r)
        b_lbl = branch_info_by_id.get(b_key or "", {}).get("label") if b_key else None
        _, _, h_sum = _fast_role_and_summary_api(fr)
        p_lbl = proj_lookup.get(pid_r, {}).get("short_label") or str(prow["short_label"] or prow["name"])
        recent_candidates.append(
            {
                "id": f"file:{fid_r}",
                "kind": "file",
                "title": nm_r,
                "rel_path": rel_r,
                "abs_path": str(fr["abs_path"] or ""),
                "subfolder_label": _compute_subfolder_label(rel_r, project_roots_tuple),
                "branch_key": b_key,
                "branch_label": b_lbl,
                "mtime_iso": t_f["mtime_iso"],
                "date_ymd": t_f["date_ymd"],
                "days_ago": t_f["days_ago"],
                "is_recent_7d": t_f["is_recent_7d"],
                "is_recent_30d": t_f["is_recent_30d"],
                "ext": ext_r,
                "modality": str(_rget(fr, "modality") or "doc"),
                "summary": h_sum,
                "thumb_url": make_file_thumb_url(fid_r, ext_rl, fallback_name=nm_r, width=360),
                "size_bytes": int(_rget(fr, "size_bytes") or 0),
                "file_id": fid_r,
                "session_id": None,
                "project_id": pid_r,
                "project_label": p_lbl,
                "_sort_ts": dt_r.timestamp() if dt_r is not None else 0.0,
                "_sort_tier": tier_rank,
                "_sort_rich": 1 if ext_rl in _RECENT_RICH_EXTS else 0,
            }
        )
        return True

    # Tier A: Non-regenerable meaningful files (prioritized; indexed fast-path on >4.5k mega-projects!)
    if is_mega_struct:
        tier_a_rows = conn.execute(
            f"""
            SELECT {_LIGHT_FILE_COLS}, ({sql_branch_expr}) AS _bid
            FROM files INDEXED BY idx_files_ext_mtime
            WHERE ext IN ('.pdf', '.pptx', '.docx', '.xlsx', '.html', '.htm', '.png', '.svg', '.md', '.py', '.ipynb', '.opju', '.mph', '.tif', '.tiff')
              AND +project_id IN ({ph_sc}) AND +is_excluded = 0
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
              AND COALESCE(archetype, '') != 'qa_render'
              AND COALESCE(verification_tier, '') NOT IN ('ai_draft', 'regenerable', 'superseded')
              AND COALESCE(origin, '') != 'agent'
              AND COALESCE(is_regenerable, 0) = 0
              AND NOT {_SQL_IS_VENDORED}
              AND NOT {_SQL_IS_SCRATCH_OR_COPY}
            ORDER BY mtime_ns DESC
            LIMIT 24;
            """,
            scope_pids,
        ).fetchall()
    else:
        tier_a_rows = conn.execute(
            f"""
            SELECT {_LIGHT_FILE_COLS}, ({sql_branch_expr}) AS _bid
            FROM files
            WHERE ({scope_sql}) AND is_excluded = 0
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
              AND COALESCE(archetype, '') != 'qa_render'
              AND COALESCE(verification_tier, '') NOT IN ('ai_draft', 'regenerable', 'superseded')
              AND COALESCE(origin, '') != 'agent'
              AND COALESCE(is_regenerable, 0) = 0
              AND NOT {_SQL_IS_VENDORED}
              AND NOT {_SQL_IS_SCRATCH_OR_COPY}
              AND LOWER(ext) NOT IN ('.log', '.lock', '.tmp', '.pyc', '.pyo', '.bak', '.cache')
            ORDER BY mtime_iso DESC, mtime_ns DESC
            LIMIT 24;
            """,
            scope_params,
        ).fetchall()
    tier_a_count = 0
    tier_a_has_recent_14d = False
    for fr_a in tier_a_rows:
        if _add_recent_file_candidate(fr_a, tier_rank=2):
            tier_a_count += 1
            t_d = recent_candidates[-1].get("days_ago")
            if t_d is not None and float(t_d) <= 14.0:
                tier_a_has_recent_14d = True
        if tier_a_count >= 10:
            break

    # Tier B: Fallback regenerable/simulation recent outputs (e.g. recent visualizer/figure/script or sparse projects)
    tier_b_cap = 3 if tier_a_has_recent_14d else (5 if tier_a_count < 6 else 4)
    if is_mega_struct:
        tier_b_rows = conn.execute(
            f"""
            SELECT {_LIGHT_FILE_COLS}, ({sql_branch_expr}) AS _bid
            FROM files INDEXED BY idx_files_ext_mtime
            WHERE ext IN ('.html', '.htm', '.pdf', '.pptx', '.docx', '.png', '.svg', '.md', '.py', '.ipynb', '.xlsx', '.opju', '.tif', '.tiff')
              AND mtime_ns >= ?
              AND +project_id IN ({ph_sc}) AND +is_excluded = 0
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
              AND COALESCE(archetype, '') != 'qa_render'
              AND COALESCE(origin, '') != 'agent'
              AND NOT {_SQL_IS_VENDORED}
              AND NOT {_SQL_IS_SCRATCH_OR_COPY}
            ORDER BY
                CASE WHEN ext IN ('.html','.htm','.pdf','.pptx','.docx','.png','.svg','.md','.py') THEN 0 ELSE 1 END ASC,
                mtime_ns DESC
            LIMIT 24;
            """,
            [cutoff_14d_ns, *scope_pids],
        ).fetchall()
    else:
        tier_b_rows = conn.execute(
            f"""
            SELECT {_LIGHT_FILE_COLS}, ({sql_branch_expr}) AS _bid
            FROM files
            WHERE ({scope_sql}) AND is_excluded = 0
              AND COALESCE(review_state, '') != 'rejected'
              AND COALESCE(adoption_state, '') != 'withdrawn'
              AND COALESCE(version_state, 'current') NOT IN ('historical', 'duplicate')
              AND NOT {_SQL_IS_VENDORED}
              AND NOT {_SQL_IS_SCRATCH_OR_COPY}
              AND LOWER(ext) NOT IN ('.log', '.lock', '.tmp', '.pyc', '.pyo', '.bak', '.cache')
              AND (NULLIF(mtime_iso, '') >= ? OR ? < 6)
            ORDER BY
                CASE WHEN LOWER(ext) IN ('.pdf','.pptx','.ppt','.docx','.doc','.html','.htm','.md','.png','.svg','.tif','.tiff','.jpg','.jpeg','.py','.ipynb','.xlsx','.opju') THEN 0 ELSE 1 END ASC,
                mtime_iso DESC, mtime_ns DESC
            LIMIT 24;
            """,
            [*scope_params, cutoff_14d_iso, tier_a_count],
        ).fetchall()
    tier_b_added = 0
    for fr_b in tier_b_rows:
        if tier_b_added >= tier_b_cap:
            break
        if _add_recent_file_candidate(fr_b, tier_rank=1):
            tier_b_added += 1

    # Recent Sessions (deduplicated)
    recent_conv_rows = conn.execute(
        f"""
        SELECT id, native_id, agent, project_id, title, preview, last_modified_at, created_at, deep_link_uri
        FROM conversations
        WHERE project_id IN ({ph_sc}) AND is_archived = 0
          AND NULLIF(last_modified_at, '') IS NOT NULL
        ORDER BY last_modified_at DESC
        LIMIT 12;
        """,
        scope_pids,
    ).fetchall()
    accepted_recent_sess: list[tuple[str, datetime | None]] = []
    recent_sess_added = 0
    for cr_s in recent_conv_rows:
        cid_s = str(cr_s["id"])
        s_title = clean_anchor_text(str(cr_s["title"] or cr_s["native_id"] or cid_s), 120)
        s_iso = _iso_from_mtime(cr_s["last_modified_at"]) or _iso_from_mtime(cr_s["created_at"])
        s_dt = _parse_utc_iso_dt(s_iso)
        s_norm = _normalize_session_dedup_key(s_title)
        if _is_duplicate_session_entry(s_norm, s_dt, accepted_recent_sess):
            continue
        accepted_recent_sess.append((s_norm, s_dt))
        t_s = _compute_temporal_fields(s_iso, now_utc=now_utc)
        pid_s = str(cr_s["project_id"] or project_id)
        p_lbl_s = proj_lookup.get(pid_s, {}).get("short_label") or str(prow["short_label"] or prow["name"])
        if is_umbrella and pid_s in subproj_to_branch_id:
            s_bkey = subproj_to_branch_id[pid_s]
            s_blbl = branch_info_by_id.get(s_bkey, {}).get("label") or p_lbl_s
        else:
            s_bkey = "sessions-decisions-branch"
            s_blbl = "关键对话"
        agent_s = str(cr_s["agent"] or "")
        s_summary = clean_anchor_text(str(cr_s["preview"] or ""), 180) or (f"{agent_s.upper()} 对话" if agent_s else "对话记录")
        recent_candidates.append(
            {
                "id": f"session:{cid_s}",
                "kind": "session",
                "title": s_title,
                "rel_path": "",
                "abs_path": None,
                "branch_key": s_bkey,
                "branch_label": s_blbl,
                "mtime_iso": t_s["mtime_iso"],
                "date_ymd": t_s["date_ymd"],
                "days_ago": t_s["days_ago"],
                "is_recent_7d": t_s["is_recent_7d"],
                "is_recent_30d": t_s["is_recent_30d"],
                "ext": "",
                "modality": "session",
                "summary": s_summary,
                "thumb_url": None,
                "file_id": None,
                "session_id": cid_s,
                "agent": agent_s,
                "deep_link_uri": str(cr_s["deep_link_uri"] or ""),
                "project_id": pid_s,
                "project_label": p_lbl_s,
                "_sort_ts": s_dt.timestamp() if s_dt is not None else 0.0,
                "_sort_tier": 2,
                "_sort_rich": 1,
            }
        )
        recent_sess_added += 1
        if recent_sess_added >= 4:
            break

    recent_candidates.sort(
        key=lambda x: (float(x["_sort_ts"]), int(x["_sort_tier"]), int(x["_sort_rich"])),
        reverse=True,
    )
    latest_items_out: list[dict[str, Any]] = [
        {k: v for k, v in item.items() if not k.startswith("_")}
        for item in recent_candidates[:8]
    ]
    recent_activity_out: dict[str, Any] = {
        "window_days": 7,
        "recent_file_count": int(project_recent_file_count_7d),
        "recent_session_count": int(recent_session_count_7d),
        "latest_items": latest_items_out,
    }

    edge_rows = conn.execute(
        f"""
        SELECT * FROM knowledge_edges
        WHERE invalid_at IS NULL
          AND source_kind = 'project' AND target_kind = 'project'
          AND (source_id IN ({ph_sc}) OR target_id IN ({ph_sc}))
        ORDER BY CASE WHEN origin = 'inferred_evidence' THEN 0 ELSE 1 END ASC, weight DESC;
        """,
        [*scope_pids, *scope_pids],
    ).fetchall()
    ev_map = _load_edge_evidence_map(conn, [int(er["id"]) for er in edge_rows])

    scope_set = set(scope_pids)
    peer_links_map: dict[str, dict[str, Any]] = {}
    for er in edge_rows:
        sid = str(er["source_id"])
        tid = str(er["target_id"])
        if sid in scope_set and tid in scope_set:
            continue
        is_out = sid in scope_set
        peer_id = tid if is_out else sid
        local_pid = sid if is_out else tid
        if peer_id not in proj_lookup:
            continue
        pinfo = proj_lookup[peer_id]
        evs = ev_map.get(int(er["id"]), [])
        orig = str(_rget(er, "origin") or "seed")
        w_val = round(float(er["weight"] or 0.8), 3)
        lbl = str(er["label"] or er["edge_type"] or "跨课题关联")

        entry = peer_links_map.get(peer_id)
        if entry is None:
            entry = {
                "peer_project_id": peer_id,
                "peer_project_name": pinfo["name"],
                "peer_short_label": pinfo["short_label"],
                "peer_category": pinfo["ownership"],
                "direction": "outgoing" if is_out else "incoming",
                "origin": orig,
                "relation_label": lbl,
                "confidence": w_val,
                "evidence_count": max(int(_rget(er, "evidence_count") or 0), len(evs)),
                "linked_branch_id": subproj_to_branch_id.get(local_pid) or (branches_out[0]["branch_id"] if branches_out else None),
                "linked_file_id": None,
                "evidence_items": [],
            }
            peer_links_map[peer_id] = entry
        else:
            if (entry["direction"] == "outgoing" and not is_out) or (entry["direction"] == "incoming" and is_out):
                entry["direction"] = "mutual"
            if orig == "inferred_evidence":
                entry["origin"] = "inferred_evidence"
                entry["relation_label"] = lbl
            entry["confidence"] = max(entry["confidence"], w_val)
            entry["evidence_count"] += len(evs)

        for ev_it in evs[:4]:
            efid = ev_it.get("file_id")
            if efid and not entry["linked_file_id"] and efid in card_to_branch_id:
                entry["linked_file_id"] = efid
                entry["linked_branch_id"] = card_to_branch_id[efid]
            entry["evidence_items"].append(
                {
                    "title": ev_it.get("title") or lbl,
                    "human_summary": ev_it.get("human_summary") or ev_it.get("detail") or lbl,
                    "thumb_url": ev_it.get("thumb_url"),
                    "entity_kind": "file" if efid else ("media" if ev_it.get("media_id") else "session"),
                    "entity_id": str(efid or ev_it.get("media_id") or ev_it.get("session_id") or ev_it.get("source_id") or ""),
                    "file_id": efid,
                    "media_id": ev_it.get("media_id"),
                    "session_id": ev_it.get("session_id"),
                    "step_index": ev_it.get("step_index"),
                    "rollout_ordinal": ev_it.get("rollout_ordinal"),
                    "source_coord": ev_it.get("source_coord"),
                }
            )
        if not evs and er["evidence_anchor"]:
            entry["evidence_items"].append(
                {
                    "title": lbl,
                    "human_summary": clean_anchor_text(str(er["evidence_anchor"]), 160),
                    "thumb_url": None,
                    "entity_kind": "concept",
                    "entity_id": f"ke:{er['id']}",
                    "file_id": None,
                    "media_id": None,
                    "session_id": None,
                    "step_index": None,
                    "rollout_ordinal": None,
                    "source_coord": None,
                }
            )

    # Assemble project `causal_edges` (AST/JSON `reads` & `generates` + `embedded_in` + `shares_content` + `decided_at`)
    # Non-blocking on cold multi-project corpus (warm cache used in <0.1 ms; general/software repos skip scientific AST scan!)
    if is_general_domain:
        causal_idx: dict[str, Any] = {"file_by_id": {}, "edges_by_project": {}}
    else:
        db_key_st = db_file_st or "default"
        cached_causal = _CORPUS_CAUSAL_CACHE.get(db_key_st)
        if cached_causal is not None and (time.monotonic() - cached_causal[0]) < 60.0:
            causal_idx = cached_causal[1]
        else:
            has_gt20_py = conn.execute(
                "SELECT 1 FROM files WHERE ext = '.py' AND is_excluded = 0 LIMIT 1 OFFSET 20;"
            ).fetchone()
            if has_gt20_py is None:
                causal_idx = _get_corpus_ast_causal_index(conn)
            else:
                _trigger_corpus_causal_warm_bg(conn)
                causal_idx = {"file_by_id": {}, "edges_by_project": {}}
    causal_file_by_id: dict[str, sqlite3.Row] = causal_idx["file_by_id"]
    causal_edges_out: list[dict[str, Any]] = []
    seen_struct_ce: set[str] = set()

    for pid_s in scope_pids:
        for ce in causal_idx["edges_by_project"].get(pid_s, ()):
            if ce["id"] in seen_struct_ce:
                continue
            seen_struct_ce.add(ce["id"])
            sp = ce.get("source_project_id")
            tp = ce.get("target_project_id")
            is_ext_cross = bool(
                (sp in scope_set and tp and tp not in scope_set)
                or (tp in scope_set and sp and sp not in scope_set)
            )
            peer_pid = (tp if sp in scope_set else sp) if is_ext_cross else None
            peer_pinfo = proj_lookup.get(peer_pid or "", {})
            ce_pub = {
                "id": ce["id"],
                "source_id": ce["source_id"],
                "source_name": ce["source_name"],
                "source_project_id": sp,
                "target_id": ce["target_id"],
                "target_name": ce["target_name"],
                "target_project_id": tp,
                "relation": ce["relation"],
                "evidence_state": "direct",
                "source_line": ce.get("source_line"),
                "def_line": ce.get("def_line"),
                "cross_project": is_ext_cross or bool(ce.get("cross_project")),
                "peer_project_id": peer_pid,
                "peer_project_name": peer_pinfo.get("name"),
                "peer_short_label": peer_pinfo.get("short_label"),
                "label_zh": ce["label_zh"],
            }
            causal_edges_out.append(ce_pub)

            # Promote direct AST cross-project IO dependencies straight into `peer_links_map` (`cross_project_links`)!
            if is_ext_cross and peer_pid and peer_pid in proj_lookup:
                is_out_ast = sp in scope_set
                local_fid = ce["source_id"] if is_out_ast else ce["target_id"]
                shared_fid = ce["source_id"]  # raw data input being read/shared
                shared_r = causal_file_by_id.get(shared_fid)
                shared_ext = normalize_ext(str(shared_r["ext"] or ""), str(shared_r["name"] or "")) if shared_r else ""
                shared_thumb = (
                    make_file_thumb_url(shared_fid, shared_ext, fallback_name=str(shared_r["name"] or ""), width=360)
                    if shared_r
                    else None
                )
                ast_rel_lbl = (
                    f"AST 脚本直接跨课题读取 {ce['source_name']}"
                    if ce["relation"] == "reads"
                    else f"AST 脚本跨课题产出 {ce['target_name']}"
                )
                p_ent = peer_links_map.get(peer_pid)
                if p_ent is None:
                    p_ent = {
                        "peer_project_id": peer_pid,
                        "peer_project_name": peer_pinfo["name"],
                        "peer_short_label": peer_pinfo["short_label"],
                        "peer_category": peer_pinfo["ownership"],
                        "direction": "outgoing" if is_out_ast else "incoming",
                        "origin": "inferred_evidence",
                        "relation_label": ast_rel_lbl,
                        "confidence": 0.98,
                        "evidence_count": 1,
                        "linked_branch_id": card_to_branch_id.get(local_fid)
                        or (branches_out[0]["branch_id"] if branches_out else None),
                        "linked_file_id": local_fid,
                        "evidence_items": [],
                    }
                    peer_links_map[peer_pid] = p_ent
                else:
                    p_ent["origin"] = "inferred_evidence"
                    p_ent["confidence"] = max(float(p_ent["confidence"]), 0.98)
                    p_ent["evidence_count"] = int(p_ent["evidence_count"]) + 1
                    if not p_ent.get("linked_file_id"):
                        p_ent["linked_file_id"] = local_fid
                p_ent["evidence_items"].insert(
                    0,
                    {
                        "title": f"{ce['source_name']} → {ce['target_name']}",
                        "human_summary": ce["label_zh"],
                        "thumb_url": shared_thumb,
                        "entity_kind": "file",
                        "entity_id": shared_fid,
                        "file_id": shared_fid,
                        "media_id": None,
                        "session_id": None,
                        "step_index": None,
                        "rollout_ordinal": None,
                        "source_coord": None,
                    },
                )

    # Add `embedded_in` edges from `media_occurrences` (micrograph/figure -> PPTX/DOCX slide!)
    try:
        occ_ce_rows = conn.execute(
            f"""
            SELECT o.id, m.file_id AS media_file_id, mf.name AS media_name, mf.project_id AS media_pid,
                   o.container_file_id, cf.name AS container_name, cf.project_id AS container_pid,
                   o.slide_number, o.match_method, o.evidence_state, o.confidence
            FROM media_occurrences o
            JOIN media_assets m ON m.id = o.media_id
            JOIN files mf ON mf.id = m.file_id
            JOIN files cf ON cf.id = o.container_file_id
            WHERE mf.is_excluded = 0 AND cf.is_excluded = 0
              AND (mf.project_id IN ({ph_sc}) OR cf.project_id IN ({ph_sc}))
              AND COALESCE(o.evidence_state, '') != 'dhash_ambiguous'
            ORDER BY CASE WHEN o.match_method = 'sha256' THEN 0 ELSE 1 END ASC, o.confidence DESC
            LIMIT 24;
            """,
            [*scope_pids, *scope_pids],
        ).fetchall()
        seen_emb_pairs: set[tuple[str, str]] = set()
        for ocr in occ_ce_rows:
            mfid = str(ocr["media_file_id"])
            cfid = str(ocr["container_file_id"])
            if mfid == cfid or (mfid, cfid) in seen_emb_pairs:
                continue
            seen_emb_pairs.add((mfid, cfid))
            mpid = str(ocr["media_pid"] or "") or None
            cpid = str(ocr["container_pid"] or "") or None
            is_ext_c = bool((mpid in scope_set and cpid and cpid not in scope_set) or (cpid in scope_set and mpid and mpid not in scope_set))
            peer_p = (cpid if mpid in scope_set else mpid) if is_ext_c else None
            ev_st = "direct" if (str(ocr["match_method"] or "") == "sha256" or str(ocr["evidence_state"] or "") == "exact_embed") else "inferred"
            sno = int(ocr["slide_number"]) if ocr["slide_number"] is not None else None
            s_tag = f" P{sno}" if sno else ""
            causal_edges_out.append(
                {
                    "id": make_stable_id("causal", f"{mfid}->{cfid}:embedded_in", length=14),
                    "source_id": mfid,
                    "source_name": str(ocr["media_name"] or ""),
                    "source_project_id": mpid,
                    "target_id": cfid,
                    "target_name": str(ocr["container_name"] or ""),
                    "target_project_id": cpid,
                    "relation": "embedded_in",
                    "evidence_state": ev_st,
                    "source_line": sno,
                    "cross_project": is_ext_c,
                    "peer_project_id": peer_p,
                    "peer_project_name": proj_lookup.get(peer_p or "", {}).get("name"),
                    "label_zh": f"{ocr['media_name']} ──[{'SHA-256 精确嵌入' if ev_st == 'direct' else 'dHash 视觉匹配'}汇报{s_tag}]──▶ {ocr['container_name']}",
                }
            )
    except sqlite3.OperationalError:
        pass

    # Add `shares_content` & `decided_at` edges from structured `ev_map`
    seen_ev_ce: set[tuple[str, str, str]] = set()
    for ev_list in ev_map.values():
        for ev_it in ev_list:
            sk_e = str(ev_it.get("source_kind") or "")
            sid_e = str(ev_it.get("source_id") or "")
            if sk_e == "shared_sha256" and ":" in sid_e:
                pts = [x.strip() for x in sid_e.split(":") if x.strip()]
                if len(pts) >= 3:
                    f1, f2 = pts[1], pts[2]
                    if (f1, f2, "shares_content") not in seen_ev_ce:
                        seen_ev_ce.add((f1, f2, "shares_content"))
                        causal_edges_out.append(
                            {
                                "id": make_stable_id("causal", f"{f1}->{f2}:shares_content", length=14),
                                "source_id": f1,
                                "source_name": str(ev_it.get("title") or ""),
                                "target_id": f2,
                                "target_name": str(ev_it.get("title") or ""),
                                "relation": "shares_content",
                                "evidence_state": "direct",
                                "source_line": None,
                                "cross_project": True,
                                "label_zh": f"SHA-256 字节级同源共享：{ev_it.get('title') or f1}",
                            }
                        )
            elif sk_e == "conversation_file" and ev_it.get("session_id") and ev_it.get("file_id"):
                s_id_c = str(ev_it["session_id"])
                f_id_c = str(ev_it["file_id"])
                if (s_id_c, f_id_c, "decided_at") not in seen_ev_ce and len(causal_edges_out) < 72:
                    seen_ev_ce.add((s_id_c, f_id_c, "decided_at"))
                    sc_obj = ev_it.get("source_coord")
                    c_lbl = f" ({sc_obj['kind']} #{sc_obj['value']})" if isinstance(sc_obj, dict) and sc_obj.get("value") is not None else ""
                    causal_edges_out.append(
                        {
                            "id": make_stable_id("causal", f"{s_id_c}->{f_id_c}:decided_at", length=14),
                            "source_id": s_id_c,
                            "source_name": s_id_c,
                            "target_id": f_id_c,
                            "target_name": str(ev_it.get("title") or ""),
                            "relation": "decided_at",
                            "evidence_state": "direct" if ev_it.get("evidence_tier") == "direct_evidence" else "inferred",
                            "source_line": sc_obj.get("value") if isinstance(sc_obj, dict) else None,
                            "source_coord": sc_obj,
                            "cross_project": False,
                            "label_zh": f"历史对话决策引用{c_lbl} ──▶ {ev_it.get('title') or f_id_c}",
                        }
                    )

    cross_links = sorted(
        peer_links_map.values(),
        key=lambda x: (0 if x["origin"] == "inferred_evidence" else 1, -float(x["confidence"]), -int(x["evidence_count"])),
    )[:8]
    for cl in cross_links:
        cl["evidence_items"] = cl["evidence_items"][:4]

    # Dataset Suites (`build_data_suites` — target-neutral base with internal `_all_member_fids` kept for `_finalize_structure_payload`)
    project_suites_raw = build_data_suites(
        conn,
        scope_sql=scope_sql,
        scope_params=scope_params,
        target_file_id=None,
        max_suites=18,
        keep_internal_members=True,
    )
    project_suites = [
        _enrich_data_suite_temporal(json.loads(json.dumps(st_raw)), now_utc=now_utc)
        for st_raw in project_suites_raw
    ]

    # Astra P0-3: Strict single-owner suite placement — ZERO duplicate suites between `branches[*].data_suites` and top-level `unassigned_data_suites` / `data_suites`!
    for b in branches_out:
        b["data_suites"] = []
    assigned_suite_ids: set[str] = set()
    if project_suites and branches_out:
        data_br = next(
            (
                b
                for b in reversed(branches_out)
                if str(b.get("branch_id") or "").endswith("-data")
                or any(k in b["label"] for k in ("数据", "实验", "表征"))
            ),
            None,
        )
        for st_item in project_suites:
            placed_branch: dict[str, Any] | None = None
            st_pid = str(st_item.get("project_id") or "")
            f_rel_low = str(st_item.get("folder_rel_path") or "").lower()
            if is_umbrella and st_pid:
                placed_branch = next(
                    (b for b in branches_out if b.get("subproject_id") == st_pid),
                    None,
                )
            if placed_branch is None and data_br is not None:
                placed_branch = data_br
            if placed_branch is not None:
                placed_branch["data_suites"].append(st_item)
                assigned_suite_ids.add(str(st_item["suite_id"]))

    unassigned_suites = [s for s in project_suites if str(s["suite_id"]) not in assigned_suite_ids]

    causal_edges_out.sort(
        key=lambda e: (
            0 if e.get("cross_project") else 1,
            0 if e.get("relation") in ("reads", "generates") else 1,
            0 if e.get("evidence_state") == "direct" else 1,
        )
    )

    key_results_out, key_results_mode = compute_authoritative_key_results(
        conn,
        project_id=project_id,
        scope_pids=scope_pids,
        scope_sql=scope_sql,
        scope_params=scope_params,
        branches_out=branches_out,
        user_decision_map=user_decision_map,
        media_id_by_fid=media_id_by_fid,
        slide_cnt_by_fid=slide_cnt_by_fid,
        max_results=5,
    )
    for kr_item in key_results_out:
        _attach_temporal_fields(kr_item, kr_item.get("mtime_iso"), now_utc=now_utc)

    entries_bundle = query_project_entries(conn, project_id, include_archived=True, now_utc=now_utc) or {}

    base_payload = {
        "project_id": project_id,
        "project_name": str(prow["name"]),
        "short_label": str(prow["short_label"] or prow["name"]),
        "summary": str(prow["summary"] or ""),
        "is_umbrella": is_umbrella,
        "total_files": total_project_files,
        "last_activity_at": last_activity_at,
        "recent_activity": recent_activity_out,
        "entries": entries_bundle.get("entries") or [],
        "activity_timeline": entries_bundle.get("activity_timeline") or [],
        "target_file_id": None,
        "target_locator": None,
        "branches": branches_out,
        "key_results": key_results_out,
        "key_results_mode": key_results_mode,
        "data_suites": unassigned_suites,
        "unassigned_data_suites": unassigned_suites,
        "causal_edges": causal_edges_out[:96],
        "key_sessions": key_sessions,
        "cross_project_links": cross_links,
    }
    clean_default_payload = _finalize_structure_payload(conn, base_payload, project_id, None)
    if cache_key_st:
        _STRUCTURE_BASE_CACHE[cache_key_st] = (time.monotonic(), base_payload, clean_default_payload)
    if not target_file_id:
        return clean_default_payload
    return _finalize_structure_payload(conn, base_payload, project_id, target_file_id)


def query_file_structure(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    use_umbrella: bool = True,
) -> dict[str, Any] | None:
    """Auto-resolve `file_id`'s project / umbrella and delegate to `query_project_structure(target_file_id=file_id)`."""
    frow = conn.execute(
        "SELECT id, project_id, name, rel_path, is_excluded FROM files WHERE id = ?;",
        (file_id,),
    ).fetchone()
    if frow is None or int(frow["is_excluded"] or 0) == 1:
        return None
    rel_l = str(frow["rel_path"] or "").replace("\\", "/").lower()
    name_l = str(frow["name"] or "").lower()
    if is_privacy_excluded(rel_l)[0]:
        return None

    pid = str(frow["project_id"] or "")
    if pid and use_umbrella:
        prow = conn.execute("SELECT parent_id FROM projects WHERE id = ?;", (pid,)).fetchone()
        if prow and prow["parent_id"]:
            pid = str(prow["parent_id"])

    if not pid:
        return None
    return query_project_structure(conn, pid, target_file_id=file_id)


def invalidate_all_caches() -> None:
    """Single authoritative cache invalidation helper invoked across all mutating endpoints."""
    global _LINEAGE_ALL_CACHE, _LINEAGE_SIMPLE_CACHE
    _LINEAGE_ALL_CACHE = None
    _LINEAGE_SIMPLE_CACHE = None
    _STRUCTURE_BASE_CACHE.clear()
    _PROJECT_FILES_COUNTS_CACHE.clear()
    _PROJECT_DETAIL_CACHE.clear()
    _DATA_SUITES_CACHE.clear()
    _FOLDER_TREE_CACHE.clear()
    _WORKSPACE_DIR_ROLLUP_CACHE.clear()
    _OVERVIEW_ENRICH_CACHE.clear()
    _CORPUS_CAUSAL_CACHE.clear()
    _SERIALIZED_FILE_CACHE.clear()
    _WS_SIZE_CACHE.clear()
    invalidate_entries_cache()
    invalidate_search_accelerator()


def record_file_decision(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    review_state: str | None = None,
    adoption_state: str | None = None,
    decision_scope: str | None = None,
    note: str | None = None,
    reset: bool = False,
) -> dict[str, Any] | None:
    """Persist or reset user verification/adoption decision into `file_decisions`, update `files` & sync `search_docs`.

    Supports non-destructive `hidden_from_kr` (hides from Key Results while keeping file canonical & searchable)
    distinct from destructive `rejected_noise` (demotes file as noise/superseded).
    """
    ensure_migrations(conn)
    frow = conn.execute("SELECT * FROM files WHERE id = ? AND is_excluded = 0;", (file_id,)).fetchone()
    if frow is None:
        return None
    excluded, _ = is_privacy_excluded(str(frow["rel_path"] or ""))
    if excluded:
        return None

    now_iso = utc_now_iso()
    cur_review = str(_rget(frow, "review_state") or "unreviewed")
    cur_adopt = str(_rget(frow, "adoption_state") or "proposed")

    # Detect explicit reset / revoke (`reset=True`, `'reset'`, or reverting to `unreviewed` + `candidate`/`proposed`/None)
    is_reset = bool(
        reset
        or review_state == "reset"
        or adoption_state == "reset"
        or (review_state == "unreviewed" and adoption_state in ("candidate", "proposed", None))
    )
    is_hidden_from_kr = bool(
        not is_reset
        and (
            review_state == "hidden_from_kr"
            or adoption_state == "hidden_from_kr"
            or (decision_scope == "key_results" and (review_state in ("rejected", "hidden_from_kr") or adoption_state in ("withdrawn", "hidden_from_kr")))
        )
    )
    is_rejected_noise = bool(
        not is_reset
        and not is_hidden_from_kr
        and (review_state == "rejected_noise" or adoption_state == "rejected_noise")
    )

    try:
        meta_obj = json.loads(str(frow["metadata_json"] or "{}"))
        if not isinstance(meta_obj, dict):
            meta_obj = {}
    except Exception:
        meta_obj = {}
    ext_dec = normalize_ext(str(frow["ext"] or ""), str(frow["name"] or ""))
    new_is_regen = int(frow["is_regenerable"] or 0)
    new_deliv_role = str(_rget(frow, "deliverable_role") or meta_obj.get("deliverable_role") or "")

    if is_hidden_from_kr:
        # Non-destructive hide from Key Results: keep file canonical, searchable, and NOT labeled as AI trash!
        new_review = cur_review
        new_adopt = cur_adopt
        is_canon = int(frow["is_canonical"] or 0)
        tier = str(frow["verification_tier"] or "unreviewed")
        weight = float(frow["verify_weight"] or 0.5)
        meta_obj["hidden_from_kr"] = True
        meta_obj.pop("user_confirmed", None)
        meta_obj.pop("advisor_confirmed", None)
        conn.execute(
            """
            INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
            VALUES (?, 'hidden_from_kr', 'hidden_from_kr', ?, ?, 'user');
            """,
            (file_id, (note or "").strip(), now_iso),
        )
        conn.execute(
            "UPDATE files SET metadata_json = ? WHERE id = ?;",
            (json.dumps(meta_obj, ensure_ascii=False), file_id),
        )
        conn.commit()
        invalidate_all_caches()
        updated_file = query_file_detail(conn, file_id)
        return {
            "ok": True,
            "file_id": file_id,
            "review_state": "hidden_from_kr",
            "adoption_state": "hidden_from_kr",
            "is_canonical": bool(is_canon),
            "file": updated_file,
        }

    if is_reset:
        # Restore clean heuristic baseline via taxonomy.classify_file(decision=None) so AI drafts return to ai_draft!
        new_review = "unreviewed"
        new_adopt = "proposed"
        is_canon = 0
        tier = "ai_draft" if str(_rget(frow, "origin") or "") == "agent" or str(frow["archetype"] or "") == "ai_dump" else "canonical"
        weight = 0.45 if tier == "ai_draft" else 0.70
        try:
            from .taxonomy import classify_file  # type: ignore[import-not-found]

            base_cls = classify_file(
                str(frow["rel_path"] or ""),
                str(frow["name"] or ""),
                str(frow["ext"] or ""),
                size_bytes=int(frow["size_bytes"] or 0),
                project_id=str(frow["project_id"]) if frow["project_id"] else None,
                decision=None,
            )
            new_review = str(base_cls.review_state or "unreviewed")
            new_adopt = str(base_cls.adoption_state or "proposed")
            tier = str(base_cls.verification_tier or tier)
            weight = float(base_cls.verify_weight)
            is_canon = int(base_cls.is_canonical or 0)
            # If caller explicitly asked to revoke a heuristic human_verified file, honor unreviewed/proposed
            if review_state == "unreviewed":
                new_review = "unreviewed"
                if tier == "human_verified":
                    tier = "canonical"
                    weight = min(weight, 0.80)
        except Exception:
            pass

        # Remove prior user overrides so future fs_indexer scans don't re-apply revoked decisions
        conn.execute("DELETE FROM file_decisions WHERE file_id = ?;", (file_id,))
    else:
        if is_rejected_noise:
            norm_review = "rejected"
            norm_adopt = "withdrawn"
        else:
            norm_review = "verified" if review_state == "approved" else review_state
            norm_adopt = "proposed" if adoption_state == "candidate" else ("withdrawn" if adoption_state == "rejected" else adoption_state)
        new_review = norm_review or cur_review
        new_adopt = norm_adopt or cur_adopt

        # Align state transitions 1-to-1 with taxonomy.apply_user_file_decision()
        is_canon = int(frow["is_canonical"] or 0)
        tier = str(frow["verification_tier"] or "unreviewed")
        weight = float(frow["verify_weight"] or 0.5)

        if new_review == "verified":
            tier = "human_verified"
            weight = max(weight, 0.98)
            is_canon = 1
            if adoption_state is None and new_adopt == "proposed":
                new_adopt = "adopted"
        elif new_review == "rejected" or new_adopt == "withdrawn":
            is_canon = 0
            tier = "superseded"
            weight = min(weight, 0.20)
        elif new_adopt in ("adopted", "submitted", "published"):
            is_canon = 1
            if tier in ("ai_draft", "unreviewed", "superseded"):
                tier = "canonical"
            weight = max(weight, 0.90)
        elif new_review == "unreviewed" and new_adopt == "proposed":
            is_canon = 0
            weight = min(weight, 0.65)

        conn.execute(
            """
            INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
            VALUES (?, ?, ?, ?, ?, 'user');
            """,
            (
                file_id,
                "rejected_noise" if is_rejected_noise else new_review,
                "rejected_noise" if is_rejected_noise else new_adopt,
                (note or "").strip(),
                now_iso,
            ),
        )

    if is_reset:
        meta_obj.pop("user_confirmed", None)
        meta_obj.pop("advisor_confirmed", None)
        meta_obj.pop("user_rejected", None)
        meta_obj.pop("hidden_from_kr", None)
        meta_obj.pop("rejected_noise", None)
    elif new_review == "verified":
        new_is_regen = 0
        meta_obj["user_confirmed"] = True
        meta_obj.pop("user_rejected", None)
        meta_obj.pop("hidden_from_kr", None)
        meta_obj.pop("rejected_noise", None)
        is_adv = bool(new_adopt in ("submitted", "published") or "导师" in (note or "") or "老师" in (note or ""))
        if is_adv:
            meta_obj["advisor_confirmed"] = True
        if ext_dec in (".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".webp", ".emd"):
            new_deliv_role = "curated_figure"
        elif new_adopt in ("submitted", "published"):
            new_deliv_role = "submitted_final"
        else:
            new_deliv_role = "core_deliverable"
        meta_obj["deliverable_role"] = new_deliv_role
    elif new_review == "rejected" or new_adopt == "withdrawn":
        meta_obj["user_confirmed"] = False
        meta_obj["advisor_confirmed"] = False
        meta_obj["user_rejected"] = True
        if is_rejected_noise:
            meta_obj["rejected_noise"] = True

    try:
        conn.execute(
            """
            UPDATE files
            SET review_state = ?, adoption_state = ?, verification_tier = ?,
                verify_weight = ?, is_canonical = ?, is_regenerable = ?,
                deliverable_role = ?, metadata_json = ?
            WHERE id = ?;
            """,
            (
                new_review,
                new_adopt,
                tier,
                round(weight, 4),
                is_canon,
                new_is_regen,
                new_deliv_role or None,
                json.dumps(meta_obj, ensure_ascii=False),
                file_id,
            ),
        )
    except sqlite3.OperationalError:
        conn.execute(
            """
            UPDATE files
            SET review_state = ?, adoption_state = ?, verification_tier = ?,
                verify_weight = ?, is_canonical = ?, is_regenerable = ?,
                metadata_json = ?
            WHERE id = ?;
            """,
            (
                new_review,
                new_adopt,
                tier,
                round(weight, 4),
                is_canon,
                new_is_regen,
                json.dumps(meta_obj, ensure_ascii=False),
                file_id,
            ),
        )
    # Strictly reconcile search_docs (file + any child slides/media)
    conn.execute(
        "UPDATE search_docs SET is_canonical = ?, verify_weight = ? WHERE entity_kind = 'file' AND entity_id = ?;",
        (is_canon, round(weight, 4), file_id),
    )
    conn.execute(
        """
        UPDATE search_docs SET is_canonical = ?, verify_weight = ?
        WHERE entity_kind = 'slide' AND entity_id IN (SELECT id FROM ppt_slides WHERE file_id = ?);
        """,
        (is_canon, round(weight, 4), file_id),
    )
    conn.execute(
        """
        UPDATE search_docs SET is_canonical = ?, verify_weight = ?
        WHERE entity_kind = 'media' AND entity_id IN (SELECT id FROM media_assets WHERE file_id = ?);
        """,
        (is_canon, round(weight, 4), file_id),
    )
    conn.commit()
    invalidate_all_caches()

    updated_file = query_file_detail(conn, file_id)
    return {
        "ok": True,
        "file_id": file_id,
        "review_state": new_review,
        "adoption_state": new_adopt,
        "is_canonical": bool(is_canon),
        "reset": is_reset,
        "file": updated_file,
    }


def record_attention_event(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    event_type: str,
    recommendation_id: str | None = None,
    source: str = "ui",
    outcome: str | None = None,
    detail: str | None = None,
    snooze_days: int | None = None,
) -> dict[str, Any] | None:
    """Log user attention feedback into `attention_events` & update `ranking_state` WITHOUT mutating `last_activity_at`."""
    ensure_migrations(conn)
    prow = conn.execute("SELECT id FROM projects WHERE id = ?;", (project_id,)).fetchone()
    if prow is None:
        return None

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    cur = conn.execute(
        """
        INSERT INTO attention_events (
            project_id, event_type, occurred_at, recommendation_id, source, outcome, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?);
        """,
        (
            project_id,
            event_type,
            now_iso,
            recommendation_id,
            (source or "ui")[:60],
            outcome,
            detail,
        ),
    )
    event_id = int(cur.lastrowid or 0)

    rrow = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()
    if rrow is None:
        conn.execute(
            "INSERT INTO ranking_state (project_id, s_main, s_resurf, computed_at) VALUES (?, 0.1, 0.0, ?);",
            (project_id, now_iso),
        )
        rrow = conn.execute("SELECT * FROM ranking_state WHERE project_id = ?;", (project_id,)).fetchone()

    stab = float(rrow["memory_stability_days"] or 14.0)
    s_resurf = float(rrow["s_resurf"] or 0.0)
    if event_type == "impression":
        conn.execute(
            """
            UPDATE ranking_state
            SET resurf_impressions = resurf_impressions + 1,
                last_recommended_at = ?, computed_at = ?
            WHERE project_id = ?;
            """,
            (now_iso, now_iso, project_id),
        )
    elif event_type == "open":
        conn.execute(
            "UPDATE ranking_state SET last_viewed_at = ?, computed_at = ? WHERE project_id = ?;",
            (now_iso, now_iso, project_id),
        )
    elif event_type == "resume":
        conn.execute("UPDATE projects SET status = 'active', updated_at = ? WHERE id = ?;", (now_iso, project_id))
        conn.execute(
            """
            UPDATE ranking_state
            SET is_archived = 0, snoozed_until = NULL, s_resurf = 0.0,
                last_progress_at = ?, computed_at = ?
            WHERE project_id = ?;
            """,
            (now_iso, now_iso, project_id),
        )
    elif event_type == "progress":
        conn.execute(
            "UPDATE ranking_state SET last_progress_at = ?, computed_at = ? WHERE project_id = ?;",
            (now_iso, now_iso, project_id),
        )
    elif event_type == "completed":
        conn.execute(
            "UPDATE projects SET status = 'completed', open_loop_score = 0.10, updated_at = ? WHERE id = ?;",
            (now_iso, project_id),
        )
        conn.execute(
            "UPDATE ranking_state SET s_resurf = 0.0, last_progress_at = ?, computed_at = ? WHERE project_id = ?;",
            (now_iso, now_iso, project_id),
        )
    elif event_type == "snooze":
        days = max(1, int(snooze_days or 14))
        new_stab = min(365.0, max(14.0, stab) * 2.0)
        until_iso = (now_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """
            UPDATE ranking_state
            SET memory_stability_days = ?, snooze_count = snooze_count + 1,
                snoozed_until = ?, s_resurf = 0.0, computed_at = ?
            WHERE project_id = ?;
            """,
            (new_stab, until_iso, now_iso, project_id),
        )
    elif event_type in ("dismiss", "blocked"):
        new_stab = min(365.0, max(14.0, stab) * 2.0)
        conn.execute(
            """
            UPDATE ranking_state
            SET memory_stability_days = ?, s_resurf = ?, computed_at = ?
            WHERE project_id = ?;
            """,
            (new_stab, round(s_resurf * 0.35, 6), now_iso, project_id),
        )

    conn.commit()
    return {
        "ok": True,
        "event_id": event_id,
        "project_id": project_id,
        "event_type": event_type,
    }


def query_folder_footprint(
    conn: sqlite3.Connection,
    *,
    workspace_id: str = DEFAULT_CORPUS_WORKSPACE_ID,
    max_depth: int = 3,
) -> dict[str, Any]:
    wrow = conn.execute("SELECT id, label FROM workspaces WHERE id = ?;", (workspace_id,)).fetchone()
    if wrow is None:
        raise KeyError(f"Unknown workspace_id: {workspace_id}")

    depth_cap = max(1, min(int(max_depth), 5))
    rows = conn.execute(
        """
        SELECT parent_dir, project_id, COUNT(*) AS fc, SUM(size_bytes) AS sb
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0
        GROUP BY parent_dir, project_id;
        """,
        (workspace_id,),
    ).fetchall()

    root_node: dict[str, Any] = {
        "name": str(wrow["label"]),
        "rel_path": "",
        "size_bytes": 0,
        "file_count": 0,
        "project_id": None,
        "_children": {},
        "_projs": {},
    }

    for r in rows:
        fc = int(r["fc"] or 0)
        sb = int(r["sb"] or 0)
        pid = str(r["project_id"]) if r["project_id"] else None
        pdir = str(r["parent_dir"] or "").strip("/")

        root_node["size_bytes"] += sb
        root_node["file_count"] += fc

        parts = [seg for seg in pdir.split("/") if seg][:depth_cap]
        curr = root_node
        acc_path = ""
        for seg in parts:
            acc_path = f"{acc_path}/{seg}" if acc_path else seg
            child = curr["_children"].get(seg)
            if child is None:
                child = {
                    "name": seg,
                    "rel_path": acc_path,
                    "size_bytes": 0,
                    "file_count": 0,
                    "project_id": None,
                    "_children": {},
                    "_projs": {},
                }
                curr["_children"][seg] = child
            child["size_bytes"] += sb
            child["file_count"] += fc
            if pid:
                child["_projs"][pid] = child["_projs"].get(pid, 0) + sb + fc
            curr = child

    def _finalize(node: dict[str, Any]) -> dict[str, Any]:
        projs = node.pop("_projs", {})
        dom_pid = max(projs.items(), key=lambda x: x[1])[0] if projs else None
        raw_children = node.pop("_children", {})
        res: dict[str, Any] = {
            "name": node["name"],
            "rel_path": node["rel_path"],
            "size_bytes": node["size_bytes"],
            "file_count": node["file_count"],
            "project_id": dom_pid,
        }
        if raw_children:
            kids = [_finalize(ch) for ch in raw_children.values()]
            kids.sort(key=lambda x: x["size_bytes"], reverse=True)
            res["children"] = kids[:40]
        return res

    arch_rows = conn.execute(
        """
        SELECT archetype, COUNT(*) AS fc, SUM(size_bytes) AS sb
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0
        GROUP BY archetype
        ORDER BY sb DESC;
        """,
        (workspace_id,),
    ).fetchall()
    by_archetype = [
        {
            "archetype": str(r["archetype"] or "other"),
            "file_count": int(r["fc"] or 0),
            "size_bytes": int(r["sb"] or 0),
        }
        for r in arch_rows
    ]

    return {
        "workspace_id": workspace_id,
        "total_bytes": root_node["size_bytes"],
        "total_files": root_node["file_count"],
        "tree": _finalize(root_node),
        "by_archetype": by_archetype,
    }


_RE_CLUE_MD = re.compile(r"\[([^\]]+)\]\((?:file:///|https?://|conversation://|codex://)[^)]+\)")
_RE_CLUE_TRUNC_LINK = re.compile(r"\[([^\]]+)\]\([^\)]*$")
_RE_CLUE_NOISE = re.compile(r"(?:<!--.*?-->|[*_`~]+|^\s{0,3}#{1,6}\s+)", re.MULTILINE | re.DOTALL)
_RE_EDGE_FILENAME = re.compile(r"([A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_\-\.\u4e00-\u9fff/]{2,90}\.(?:md|pdf|docx|pptx|xlsx|xls|py|yaml|yml|opju))", re.IGNORECASE)
_RE_EDGE_UUID8 = re.compile(r"\b([0-9a-f]{8})\b", re.IGNORECASE)
_RE_EDGE_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{2,24}|[0-9]{3,4}|[\u4e00-\u9fff]{2,8}")
_MEDIA_MOD_CN = {
    "tem": "TEM 透射电镜",
    "sem": "SEM 扫描电镜",
    "fib": "FIB 聚焦离子束",
    "om": "OM 光学金相",
    "ebsd": "EBSD 取向图",
    "figure": "科研插图",
    "plot": "曲线图表",
    "cad": "CAD 模型图",
}


def _clean_clue_text(raw: str, max_len: int = 26) -> str:
    if not raw:
        return ""
    return clean_anchor_text(raw, max_len=max_len, preserve_newlines=False)


def _make_doc_clue(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any] | None:
    rel = str(row["rel_path"] or "")
    excluded, _ = is_privacy_excluded(rel)
    if excluded:
        return None
    fid = str(row["id"])
    pid = str(row["project_id"]) if row["project_id"] else None
    name = str(row["name"] or "")
    ext_s = str(row["ext"] or "")
    ext_tag = ext_s.lstrip(".").upper()
    deliv_role, role_badge, human_sum = infer_file_role_and_summary(row)
    vtier = str(row["verification_tier"] or "")
    if vtier == "human_verified":
        badge = "人工核定"
    elif vtier == "canonical":
        badge = "定稿文档"
    else:
        badge = ext_tag or "文档"
    stem = Path(name).stem if name.endswith((".md", ".pdf", ".docx")) else name
    if stem.lower() == "readme" and "/" in rel:
        parent_seg = rel.rsplit("/", 2)[-2]
        stem = f"{parent_seg}/README"
    abs_clean = _clean_clue_text(human_sum or str(row["one_line_abstract"] or ""), max_len=28)
    subtitle = f"{badge} · {abs_clean}" if abs_clean and abs_clean.lower() != name.lower() else badge
    return {
        "id": f"clue-doc-{fid[:14]}",
        "kind": "doc",
        "label": _clean_clue_text(stem, 26),
        "subtitle": _clean_clue_text(subtitle, 42),
        "entity_id": fid,
        "file_id": fid,
        "media_id": None,
        "session_id": None,
        "step_index": None,
        "project_id": pid,
        "rel_path": rel,
        "abs_path": str(_rget(row, "abs_path") or ""),
        "ext": normalize_ext(ext_s, name),
        "human_summary": human_sum,
        "role_badge": role_badge,
        "deliverable_role": deliv_role,
        "thumb_url": make_file_thumb_url(fid, ext_s, fallback_name=name, width=360),
        "_rel_low": rel.replace("\\", "/").lower(),
        "_match_hay": f"{name} {rel} {human_sum}".lower(),
    }


def _make_slide_clue(row: sqlite3.Row) -> dict[str, Any] | None:
    rel = str(row["rel_path"] or "")
    name = str(row["name"] or "")
    scnt = int(row["slide_count"] or 0)
    excluded, _ = is_privacy_excluded(rel)
    if excluded or scnt <= 0 or _is_scratch_pptx(name, rel, scnt):
        return None
    fid = str(row["file_id"])
    pid = str(row["project_id"]) if row["project_id"] else None
    first_t = _clean_clue_text(str(row["first_slide_title"] or ""), 24)
    subtitle = f"{scnt}页 PPT · {first_t}" if first_t else f"{scnt}页 PPT"
    human_sum = f"学术汇报 PPT（共 {scnt} 页）：{first_t or Path(name).stem}"
    return {
        "id": f"clue-slide-{fid[:14]}",
        "kind": "slide",
        "label": _clean_clue_text(Path(name).stem, 26),
        "subtitle": _clean_clue_text(subtitle, 42),
        "entity_id": fid,
        "file_id": fid,
        "media_id": None,
        "session_id": None,
        "step_index": None,
        "project_id": pid,
        "rel_path": rel,
        "abs_path": str(_rget(row, "abs_path") or ""),
        "ext": ".pptx",
        "human_summary": human_sum,
        "role_badge": "核心成果文档",
        "deliverable_role": "core_deliverable",
        "thumb_url": f"/api/slides/{fid}/1/thumb",
        "_rel_low": rel.replace("\\", "/").lower(),
        "_match_hay": f"{name} {rel} {first_t}".lower(),
    }


def _make_media_clue(row: sqlite3.Row) -> dict[str, Any] | None:
    rel = str(row["rel_path"] or "")
    excluded, _ = is_privacy_excluded(rel)
    if excluded:
        return None
    mid = str(row["id"])
    fid = str(row["file_id"])
    pid = str(row["project_id"]) if row["project_id"] else None
    name = str(row["name"] or "")
    vendor, model = clean_vendor_model(
        str(row["instrument_vendor"]) if row["instrument_vendor"] else None,
        str(row["instrument_model"]) if row["instrument_model"] else None,
    )
    inst_meta = _jloads(row["instrument_meta_json"], {})
    mod_l = str(row["modality"] or "other").lower()
    mod_cn = _MEDIA_MOD_CN.get(mod_l, mod_l.upper())
    inst_label = model or vendor or ""
    scale_part = ""
    px = row["pixel_size_nm"]
    if isinstance(inst_meta, dict) and inst_meta.get("is_diffraction"):
        cl = inst_meta.get("camera_length_mm")
        scale_part = f"SAED {cl:g} mm" if cl else "SAED 衍射"
    elif px is not None and 0.001 <= float(px) <= 5_000_000.0:
        px_f = float(px)
        scale_part = f"{px_f:.2f} nm/px" if px_f < 100 else (f"{px_f:g} nm/px" if px_f < 1000 else f"{px_f / 1000.0:.2f} µm/px")
    elif row["magnification"]:
        scale_part = str(row["magnification"])
    elif row["accelerating_kv"]:
        scale_part = f"{float(row['accelerating_kv']):g} kV"

    cap = _clean_clue_text(str(row["inherited_caption"] or ""), 26)
    label = cap if (cap and len(cap) >= 4 and not cap.startswith("Slide ")) else _clean_clue_text(Path(name).stem, 26)
    if inst_label and scale_part:
        subtitle = f"{inst_label} · {scale_part}"
    elif inst_label:
        subtitle = f"{mod_cn} · {inst_label}"
    elif scale_part:
        subtitle = f"{mod_cn} · {scale_part}"
    else:
        subtitle = mod_cn
    full_cap = clean_inline_text(str(row["inherited_caption"] or ""), 200)
    human_sum = f"{mod_cn}（{subtitle}）：{full_cap or name}"[:220]
    return {
        "id": f"clue-media-{mid[:14]}",
        "kind": "media",
        "label": label,
        "subtitle": _clean_clue_text(subtitle, 42),
        "entity_id": mid,
        "file_id": fid,
        "media_id": mid,
        "session_id": None,
        "step_index": None,
        "project_id": pid,
        "rel_path": rel,
        "abs_path": str(_rget(row, "abs_path") or ""),
        "ext": normalize_ext("", name),
        "human_summary": human_sum,
        "role_badge": "核心成果图表" if mod_l in ("figure", "plot") else "实验与表征原件",
        "deliverable_role": "curated_figure" if mod_l in ("figure", "plot") else "raw_experimental",
        "thumb_url": f"/api/files/{fid}/thumb?w=360&v={THUMB_CACHE_GEN}",
        "_rel_low": rel.replace("\\", "/").lower(),
        "_match_hay": f"{name} {rel} {row['inherited_caption'] or ''} {inst_label}".lower(),
    }


def _make_anchor_clue(row: sqlite3.Row) -> dict[str, Any]:
    aid = str(row["id"])
    cid = str(row["conversation_id"])
    pid = str(row["project_id"]) if row["project_id"] else None
    agent = str(row["agent"] or "")
    ag_tag = "AGY" if "antigravity" in agent else "Codex"
    step = int(row["step_index"]) if row["step_index"] is not None else None
    ord_n = int(row["rollout_ordinal"]) if row["rollout_ordinal"] is not None else None
    coord = step if step is not None else ord_n
    coord_lbl = f"Step #{step}" if step is not None else (f"Ord #{ord_n}" if ord_n is not None else "Pivot")
    raw_title = str(row["title"] or row["conversation_title"] or row["summary"] or cid)
    return {
        "id": f"clue-anc-{aid[:14]}",
        "kind": "anchor",
        "label": _clean_clue_text(raw_title, 26),
        "subtitle": f"{ag_tag} {coord_lbl}",
        "entity_id": aid,
        "file_id": None,
        "media_id": None,
        "session_id": cid,
        "step_index": coord,
        "project_id": pid,
        "_rel_low": "",
        "_match_hay": f"{raw_title} {row['summary'] or ''} {row['native_id'] or ''} {row['topic_tags_json'] or ''}".lower(),
    }


_RE_EV_COORD = re.compile(r"\b(step|ord|line)\s+#?(\d+)\b", re.IGNORECASE)


_EDGE_EVIDENCE_CACHE: dict[int, list[dict[str, Any]]] = {}


def _load_edge_evidence_map(conn: sqlite3.Connection, edge_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """Batch-load structured `edge_evidence` rows with clickable file/session links & exact `source_coord` (<1 ms cached!)."""
    if not edge_ids:
        return {}
    uniq_ids = list(dict.fromkeys(int(x) for x in edge_ids if x and int(x) > 0))
    if not uniq_ids:
        return {}
    cached_out: dict[int, list[dict[str, Any]]] = {}
    missing_ids: list[int] = []
    for eid_c in uniq_ids:
        if eid_c in _EDGE_EVIDENCE_CACHE:
            cached_out[eid_c] = _EDGE_EVIDENCE_CACHE[eid_c]
        else:
            missing_ids.append(eid_c)
    if not missing_ids:
        return cached_out
    uniq_ids = missing_ids
    ph = ",".join("?" for _ in uniq_ids)
    try:
        rows = conn.execute(
            f"""
            SELECT id, edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
            FROM edge_evidence
            WHERE edge_id IN ({ph})
            ORDER BY edge_id,
                     CASE evidence_tier
                         WHEN 'direct_evidence' THEN 0
                         WHEN 'inferred_evidence' THEN 1
                         WHEN 'seed_prior' THEN 2
                         ELSE 3 END ASC,
                     occurred_at DESC;
            """,
            uniq_ids,
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    out: dict[int, list[dict[str, Any]]] = {}
    ev_fids: set[str] = set()
    ev_mids: set[str] = set()
    parsed_items: list[tuple[int, dict[str, Any]]] = []
    for r in rows:
        eid = int(r["edge_id"])
        skind = str(r["source_kind"] or "")
        sid = str(r["source_id"] or "")
        detail = str(r["detail"] or "")
        file_id: str | None = None
        media_id: str | None = None
        session_id: str | None = None
        anchor_id: str | None = None
        step_index: int | None = None
        rollout_ordinal: int | None = None
        source_coord: dict[str, Any] | None = None

        if skind == "conversation_file" and "->" in sid:
            c_part, f_part = sid.split("->", 1)
            session_id = c_part.strip() or None
            file_id = f_part.strip() or None
            m_c = _RE_EV_COORD.search(detail)
            if m_c and session_id:
                try:
                    c_prefix = m_c.group(1).lower()
                    c_val = int(m_c.group(2))
                    if c_prefix == "step":
                        c_kind = "step_index"
                        step_index = c_val
                    elif c_prefix == "ord":
                        c_kind = "rollout_ordinal"
                        rollout_ordinal = c_val
                    else:
                        c_kind = "jsonl_line"
                    source_coord = {
                        "kind": c_kind,
                        "value": c_val,
                        "session_id": session_id,
                        "anchor_id": None,
                    }
                except Exception:
                    source_coord = None
        elif skind == "shared_sha256" and ":" in sid:
            parts = sid.split(":")
            if len(parts) >= 2 and parts[1]:
                file_id = parts[1].strip()
        elif skind == "file":
            file_id = sid or None
        elif skind == "media":
            media_id = sid or None
        elif skind == "anchor":
            anchor_id = sid or None
        elif skind == "conversation":
            session_id = sid or None

        if file_id:
            ev_fids.add(file_id)
        if media_id:
            ev_mids.add(media_id)

        parsed_items.append(
            (
                eid,
                {
                    "id": int(r["id"]),
                    "edge_id": eid,
                    "evidence_tier": str(r["evidence_tier"] or "seed_prior"),
                    "source_kind": skind,
                    "source_id": sid,
                    "title": str(r["title"] or "") or None,
                    "detail": detail or None,
                    "occurred_at": str(r["occurred_at"] or "") or None,
                    "file_id": file_id,
                    "media_id": media_id,
                    "session_id": session_id,
                    "anchor_id": anchor_id,
                    "step_index": step_index,
                    "rollout_ordinal": rollout_ordinal,
                    "source_coord": source_coord,
                    "project_id": None,
                    "thumb_url": None,
                    "abs_path": None,
                    "rel_path": None,
                    "ext": None,
                    "human_summary": detail or None,
                },
            )
        )

    mid_to_fid: dict[str, str] = {}
    if ev_mids:
        ph_m = ",".join("?" for _ in ev_mids)
        try:
            for mr in conn.execute(f"SELECT id, file_id FROM media_assets WHERE id IN ({ph_m});", list(ev_mids)):
                mf = str(mr["file_id"])
                mid_to_fid[str(mr["id"])] = mf
                ev_fids.add(mf)
        except sqlite3.OperationalError:
            pass

    finfo_by_id: dict[str, sqlite3.Row] = {}
    if ev_fids:
        ph_f = ",".join("?" for _ in ev_fids)
        try:
            for fr in conn.execute(
                f"""
                SELECT id, project_id, name, rel_path, abs_path, ext, size_bytes, archetype,
                       verification_tier, is_canonical, one_line_abstract, metadata_json,
                       origin, review_state, version_state, adoption_state, is_excluded
                FROM files
                WHERE id IN ({ph_f}) AND is_excluded = 0;
                """,
                list(ev_fids),
            ):
                if not is_privacy_excluded(str(fr["rel_path"] or ""))[0]:
                    finfo_by_id[str(fr["id"])] = fr
        except sqlite3.OperationalError:
            pass

    for eid, item in parsed_items:
        fid_eff = item["file_id"] or (mid_to_fid.get(item["media_id"]) if item["media_id"] else None)
        if fid_eff and fid_eff in finfo_by_id:
            fr = finfo_by_id[fid_eff]
            item["file_id"] = fid_eff
            item["project_id"] = str(fr["project_id"]) if fr["project_id"] else None
            item["abs_path"] = str(fr["abs_path"] or "")
            item["rel_path"] = str(fr["rel_path"] or "")
            ext_n = normalize_ext(str(fr["ext"] or ""), str(fr["name"] or ""))
            item["ext"] = ext_n
            _, badge_f, hsum_f = infer_file_role_and_summary(fr)
            item["human_summary"] = hsum_f
            item["role_badge"] = badge_f
            item["thumb_url"] = (
                f"/api/slides/{fid_eff}/1/thumb"
                if ext_n == ".pptx"
                else make_file_thumb_url(fid_eff, ext_n, fallback_name=str(fr["name"] or ""), width=360)
            )
            if not item["title"]:
                item["title"] = str(fr["name"] or "")
        elif item["title"]:
            ext_guess = normalize_ext("", str(item["title"]))
            if ext_guess and is_thumbable_ext(ext_guess) and item["media_id"]:
                item["thumb_url"] = f"/api/media/{item['media_id']}/thumb"
        out.setdefault(eid, []).append(item)
    if len(_EDGE_EVIDENCE_CACHE) > 2048:
        _EDGE_EVIDENCE_CACHE.clear()
    for eid_m in uniq_ids:
        _EDGE_EVIDENCE_CACHE[eid_m] = out.get(eid_m, [])
    if cached_out:
        cached_out.update(out)
        return cached_out
    return out


def _strip_clue_internal(clue: dict[str, Any], *, evidence_tier: str | None = None) -> dict[str, Any]:
    d = {k: v for k, v in clue.items() if not k.startswith("_")}
    if evidence_tier is not None:
        d["evidence_tier"] = evidence_tier
    return d


def _hydrate_graph_clues(
    conn: sqlite3.Connection,
    nodes_map: dict[str, dict[str, Any]],
    edges_out: list[dict[str, Any]],
    projects_by_id: dict[str, dict[str, Any]],
) -> None:
    """Attach batched organic Tier-3 `clues` to every project node (<=4) and edge (<=3) in <25 ms."""
    vis_proj_ids = [nid for nid, nd in nodes_map.items() if nd.get("kind") == "project"]
    if not vis_proj_ids:
        return

    ph_p = ",".join("?" for _ in vis_proj_ids)

    # Batch 1: Top canonical docs per project via PK lookup on canonical_file_ids_json (<1 ms!)
    docs_by_proj: dict[str, list[dict[str, Any]]] = {pid: [] for pid in vis_proj_ids}
    seen_doc_fids: set[str] = set()
    canon_ids: list[str] = []
    for pid in vis_proj_ids:
        p = projects_by_id.get(pid)
        if p:
            for fid in (p.get("canonical_file_ids") or [])[:5]:
                if fid and fid not in seen_doc_fids:
                    canon_ids.append(str(fid))
                    seen_doc_fids.add(str(fid))
    if canon_ids:
        ph_c = ",".join("?" for _ in canon_ids)
        for r in conn.execute(
            f"""
            SELECT id, project_id, name, rel_path, abs_path, ext, size_bytes, archetype,
                   verification_tier, verify_weight, is_canonical, one_line_abstract, metadata_json,
                   origin, review_state, version_state, adoption_state
            FROM files
            WHERE id IN ({ph_c}) AND is_excluded = 0 AND ext NOT IN ('.pptx', '.ppt')
              AND lower(name) != 'skill.md'
            ORDER BY
                CASE WHEN verification_tier = 'human_verified' THEN 0 WHEN is_canonical = 1 THEN 1 ELSE 2 END ASC,
                verify_weight DESC, mtime_ns DESC;
            """,
            canon_ids,
        ).fetchall():
            pid = str(r["project_id"] or "")
            if pid in docs_by_proj:
                c = _make_doc_clue(r)
                if c:
                    docs_by_proj[pid].append(c)

    # Only run fallback query for projects with <2 canonical docs (uses idx_files_project!)
    sparse_pids = [pid for pid in vis_proj_ids if len(docs_by_proj[pid]) < 2]
    if sparse_pids:
        for pid in sparse_pids:
            rows_p = conn.execute(
                """
                SELECT id, project_id, name, rel_path, abs_path, ext, size_bytes, archetype,
                       verification_tier, verify_weight, is_canonical, one_line_abstract, metadata_json,
                       origin, review_state, version_state, adoption_state
                FROM files
                WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 1
                  AND is_regenerable = 0
                  AND ext IN ('.md', '.pdf', '.docx', '.xlsx', '.xls', '.py', '.yaml')
                  AND lower(name) != 'skill.md'
                ORDER BY verify_weight DESC, mtime_ns DESC
                LIMIT 4;
                """,
                (pid,),
            ).fetchall()
            for r in rows_p:
                fid = str(r["id"])
                if not any(x["entity_id"] == fid for x in docs_by_proj[pid]):
                    c = _make_doc_clue(r)
                    if c:
                        docs_by_proj[pid].append(c)

    # Batch 2: Top canonical non-scratch PPTX decks — drive from indexed ppt_slides FIRST (<2 ms!)
    slides_by_proj: dict[str, list[dict[str, Any]]] = {pid: [] for pid in vis_proj_ids}
    slide_rows = conn.execute(
        f"""
        SELECT agg.file_id, f.project_id, f.name, f.rel_path, f.abs_path, f.is_canonical, f.mtime_ns,
               agg.slide_count, agg.first_slide_title
        FROM (
            SELECT file_id,
                   COUNT(*) AS slide_count,
                   MIN(CASE WHEN slide_no = 1 THEN title END) AS first_slide_title
            FROM ppt_slides
            WHERE project_id IN ({ph_p})
            GROUP BY file_id
        ) agg
        JOIN files f ON f.id = agg.file_id
        WHERE f.is_excluded = 0
        ORDER BY f.project_id, f.is_canonical DESC, agg.slide_count DESC, f.mtime_ns DESC;
        """,
        vis_proj_ids,
    ).fetchall()
    slide_rows_by_proj: dict[str, list[sqlite3.Row]] = {}
    for r in slide_rows:
        pid = str(r["project_id"] or "")
        if pid in slides_by_proj:
            slide_rows_by_proj.setdefault(pid, []).append(r)
    for pid, prows in slide_rows_by_proj.items():
        # Prefer canonical non-copy decks over '- Copy.pptx' / '_slides v2.pptx'
        has_non_copy = any(not _is_copy_deck_name(str(r["name"] or "")) for r in prows)
        prows_sorted = sorted(
            prows,
            key=lambda r: (
                1 if (has_non_copy and _is_copy_deck_name(str(r["name"] or ""))) else 0,
                0 if int(r["is_canonical"] or 0) else 1,
                -int(r["slide_count"] or 0),
                -int(r["mtime_ns"] or 0),
            ),
        )
        for r in prows_sorted:
            if len(slides_by_proj[pid]) >= 4:
                break
            c = _make_slide_clue(r)
            if c:
                slides_by_proj[pid].append(c)

    # Batch 3: Top captioned/tagged micrographs — window ONLY over PK `id` (never copy large JSON blobs into temp B-tree!)
    media_by_proj: dict[str, list[dict[str, Any]]] = {pid: [] for pid in vis_proj_ids}
    media_rows = conn.execute(
        f"""
        SELECT m.id, m.file_id, m.project_id, m.modality,
               m.instrument_vendor, m.instrument_model,
               m.pixel_size_nm, m.magnification, m.accelerating_kv,
               m.instrument_meta_json, m.inherited_caption,
               f.name, f.rel_path, f.abs_path
        FROM (
            SELECT m.id,
                   ROW_NUMBER() OVER (
                       PARTITION BY m.project_id
                       ORDER BY
                           CASE WHEN m.modality IN ('tem', 'sem', 'fib', 'ebsd', 'om') AND m.inherited_caption != '' THEN 0
                                WHEN m.modality IN ('tem', 'sem', 'fib', 'ebsd', 'om') THEN 1
                                WHEN m.inherited_caption != '' THEN 2
                                ELSE 3 END ASC,
                           CASE WHEN m.instrument_vendor IS NOT NULL THEN 0 ELSE 1 END ASC,
                           m.indexed_at DESC
                   ) AS rn
            FROM media_assets m
            WHERE m.project_id IN ({ph_p})
        ) top_m
        JOIN media_assets m ON m.id = top_m.id
        JOIN files f ON f.id = m.file_id
        WHERE top_m.rn <= 4 AND f.is_excluded = 0
        ORDER BY m.project_id, top_m.rn ASC;
        """,
        vis_proj_ids,
    ).fetchall()
    for r in media_rows:
        pid = str(r["project_id"] or "")
        if pid in media_by_proj and len(media_by_proj[pid]) < 3:
            c = _make_media_clue(r)
            if c:
                media_by_proj[pid].append(c)

    # Batch 4: Top Antigravity/Codex anchors — window ONLY over PK `id`, then PK-join anchors & conversations (<1 ms!)
    anchors_by_proj: dict[str, list[dict[str, Any]]] = {pid: [] for pid in vis_proj_ids}
    anc_rows = conn.execute(
        f"""
        SELECT a.id, a.conversation_id, a.project_id, a.agent,
               a.step_index, a.rollout_ordinal, a.title, a.summary,
               a.topic_tags_json, c.native_id, c.title AS conversation_title
        FROM (
            SELECT a.id,
                   ROW_NUMBER() OVER (
                       PARTITION BY a.project_id
                       ORDER BY a.hydrated_from_full DESC, a.signal_score DESC, a.created_at DESC
                   ) AS rn
            FROM conversation_anchors a
            WHERE a.project_id IN ({ph_p}) AND a.is_duplicate_branch = 0
        ) top_a
        JOIN conversation_anchors a ON a.id = top_a.id
        JOIN conversations c ON c.id = a.conversation_id
        WHERE top_a.rn <= 4
        ORDER BY a.project_id, top_a.rn ASC;
        """,
        vis_proj_ids,
    ).fetchall()
    anchors_by_conv: dict[str, list[dict[str, Any]]] = {}
    for r in anc_rows:
        pid = str(r["project_id"] or "")
        ac = _make_anchor_clue(r)
        if pid in anchors_by_proj:
            anchors_by_proj[pid].append(ac)
        anchors_by_conv.setdefault(str(r["conversation_id"]), []).append(ac)

    # Build umbrella children map so umbrella nodes can fill missing modalities from direct children
    children_of: dict[str, list[str]] = {}
    for pid in vis_proj_ids:
        par = (projects_by_id.get(pid) or {}).get("parent_id")
        if par and par in nodes_map:
            children_of.setdefault(str(par), []).append(pid)

    # Attach up to 4 diverse organic L3 clues (1 doc, 1 slide, 1 media, 1 anchor; backfill up to 4 if a modality is absent)
    for pid in vis_proj_ids:
        node_clues: list[dict[str, Any]] = []
        used_eids: set[str] = set()
        for bucket in (docs_by_proj, slides_by_proj, media_by_proj, anchors_by_proj):
            picked: dict[str, Any] | None = None
            for cand in bucket.get(pid, []):
                if cand["entity_id"] not in used_eids:
                    picked = cand
                    break
            if picked is None and pid in children_of:
                for child_pid in children_of[pid]:
                    for cand in bucket.get(child_pid, []):
                        if cand["entity_id"] not in used_eids:
                            picked = cand
                            break
                    if picked is not None:
                        break
            if picked is not None:
                used_eids.add(picked["entity_id"])
                node_clues.append(_strip_clue_internal(picked, evidence_tier="direct_evidence"))
        # Backfill up to 4 clues from remaining top docs/anchors/media/slides so every flagship node is rich
        if len(node_clues) < 4:
            for bucket in (docs_by_proj, anchors_by_proj, media_by_proj, slides_by_proj):
                for cand in bucket.get(pid, []):
                    if len(node_clues) >= 4:
                        break
                    if cand["entity_id"] not in used_eids:
                        used_eids.add(cand["entity_id"])
                        node_clues.append(_strip_clue_internal(cand, evidence_tier="direct_evidence"))
        nodes_map[pid]["clues"] = node_clues[:4]

    # Batch 5: Fast FTS5-backed lookup for explicit filenames & 8-char UUIDs named in edge evidence_anchors (<2 ms!)
    explicit_refs: set[str] = set()
    explicit_uuids: set[str] = set()
    for e in edges_out:
        ev = str(e.get("evidence_anchor") or "")
        if not ev:
            continue
        for m in _RE_EDGE_FILENAME.finditer(ev):
            explicit_refs.add(m.group(1).strip())
        for m in _RE_EDGE_UUID8.finditer(ev):
            explicit_uuids.add(m.group(1).lower())

    explicit_files_by_ref: dict[str, list[dict[str, Any]]] = {}
    if explicit_refs:
        all_cached_docs = [c for lst in docs_by_proj.values() for c in lst]
        unmatched_refs: list[tuple[str, str, str]] = []
        for ref in list(explicit_refs)[:20]:
            ref_low = ref.replace("\\", "/").lower()
            ref_base = Path(ref_low).name
            # 1. Check already-cached canonical docs first (zero SQL!)
            hits_c = [
                c for c in all_cached_docs
                if c["_rel_low"].endswith(ref_low) or c["_rel_low"].endswith("/" + ref_base) or c["_rel_low"] == ref_base
            ]
            if hits_c:
                hits_c.sort(key=lambda c: (0 if c["_rel_low"].endswith(ref_low) else 1))
                explicit_files_by_ref[ref_low] = hits_c[:3]
            else:
                stem_q = re.sub(r'["\'*^{}()\[\]:;!?~<>|\\]+', " ", Path(ref_base).stem).strip()
                if stem_q:
                    # Scope generic stems like README with parent folder token to avoid broad FTS scans
                    if stem_q.lower() in ("readme", "index", "notes", "summary") and "/" in ref_low:
                        parent_tok = re.sub(r'["\'*^{}()\[\]:;!?~<>|\\]+', " ", ref_low.rsplit("/", 2)[-2]).strip()
                        safe_q = f'("{parent_tok}" AND "{stem_q}")' if parent_tok else ""
                    else:
                        safe_q = f'"{stem_q}"'
                    if safe_q:
                        unmatched_refs.append((ref_low, ref_base, safe_q))

        # 2. Direct exact basename lookup on `files` (avoids FTS5 multi-token phrase blowups on dotted names like V1.9.4.docx!)
        if unmatched_refs:
            target_bases = list(dict.fromkeys(rb for _, rb, _ in unmatched_refs))[:24]
            ph_b = ",".join("?" for _ in target_bases)
            fetched_docs: list[dict[str, Any]] = []
            try:
                for r in conn.execute(
                    f"""
                    SELECT id, project_id, name, rel_path, abs_path, ext, size_bytes, archetype,
                           verification_tier, verify_weight, is_canonical, one_line_abstract, metadata_json,
                           origin, review_state, version_state, adoption_state
                    FROM files
                    WHERE is_excluded = 0 AND lower(name) IN ({ph_b})
                    LIMIT 64;
                    """,
                    target_bases,
                ).fetchall():
                    c = _make_doc_clue(r)
                    if c:
                        fetched_docs.append(c)
            except Exception:
                fetched_docs = []
            for ref_low, ref_base, _ in unmatched_refs:
                found = [
                    c for c in fetched_docs
                    if c["_rel_low"].endswith(ref_low) or Path(c["_rel_low"]).name == ref_base
                ]
                if found:
                    found.sort(key=lambda c: (0 if c["_rel_low"].endswith(ref_low) else 1))
                    explicit_files_by_ref[ref_low] = found[:3]

    explicit_anchors_by_uuid8: dict[str, list[dict[str, Any]]] = {}
    if explicit_uuids:
        u_list = list(explicit_uuids)[:20]
        ph_u = ",".join("?" for _ in u_list)
        conv_rows_u = conn.execute(
            f"""
            SELECT id, native_id, title
            FROM conversations
            WHERE substr(lower(native_id), 1, 8) IN ({ph_u});
            """,
            u_list,
        ).fetchall()
        if conv_rows_u:
            conv_meta = {str(r["id"]): (str(r["native_id"] or ""), str(r["title"] or "")) for r in conv_rows_u}
            cids_u = list(conv_meta.keys())
            ph_cu = ",".join("?" for _ in cids_u)
            for r in conn.execute(
                f"""
                SELECT a.id, a.conversation_id, a.project_id, a.agent, a.step_index, a.rollout_ordinal,
                       a.title, a.summary, a.topic_tags_json,
                       c.native_id, c.title AS conversation_title
                FROM conversation_anchors a
                JOIN conversations c ON c.id = a.conversation_id
                WHERE a.conversation_id IN ({ph_cu}) AND a.is_duplicate_branch = 0
                ORDER BY a.hydrated_from_full DESC, a.signal_score DESC
                LIMIT 40;
                """,
                cids_u,
            ).fetchall():
                u8 = str(r["native_id"] or "")[:8].lower()
                explicit_anchors_by_uuid8.setdefault(u8, []).append(_make_anchor_clue(r))

    # Attach up to 3 concrete evidence clues to each edge
    for e in edges_out:
        src = str(e.get("source") or "")
        dst = str(e.get("target") or "")
        etype = str(e.get("edge_type") or "")

        # Fast path for conversation-to-project satellite edges (`discusses`/`belongs_to`/`fork_of`)
        if etype in ("discusses", "belongs_to", "fork_of"):
            conv_clues: list[dict[str, Any]] = []
            for ep in (src, dst):
                for ac in (anchors_by_conv.get(ep) or [])[:2]:
                    conv_clues.append(_strip_clue_internal(ac, evidence_tier="direct_evidence"))
                    if len(conv_clues) >= 2:
                        break
                if len(conv_clues) >= 2:
                    break
            if not conv_clues:
                proj_ep = dst if dst in docs_by_proj else (src if src in docs_by_proj else "")
                if proj_ep:
                    for b in (anchors_by_proj, docs_by_proj):
                        if b.get(proj_ep):
                            conv_clues.append(_strip_clue_internal(b[proj_ep][0], evidence_tier="related_context"))
                            break
            e["clues"] = conv_clues[:2]
            continue

        src_pid = src if src in docs_by_proj else str((nodes_map.get(src) or {}).get("project_id") or "")
        dst_pid = dst if dst in docs_by_proj else str((nodes_map.get(dst) or {}).get("project_id") or "")
        endpoint_pids = {p for p in (src_pid, dst_pid) if p}

        ev_text = str(e.get("evidence_anchor") or "")
        lbl_text = str(e.get("label") or "")

        picked_clues: list[dict[str, Any]] = []
        used_eids: set[str] = set()

        # Priority 0: Verified rows from `edge_evidence` table (direct_evidence / inferred_evidence)
        for ev_item in (e.get("evidence") or []):
            etier = str(ev_item.get("evidence_tier") or "seed_prior")
            if etier == "seed_prior":
                continue
            eid_key = str(ev_item.get("file_id") or ev_item.get("session_id") or ev_item.get("source_id") or "")
            if not eid_key or eid_key in used_eids:
                continue
            used_eids.add(eid_key)
            ev_ext = str(ev_item.get("ext") or "")
            if ev_item.get("session_id") and not ev_item.get("file_id"):
                ckind = "anchor"
            elif ev_ext in (".pptx", ".ppt"):
                ckind = "slide"
            elif ev_item.get("media_id") or ev_ext in (".tif", ".tiff", ".png", ".jpg", ".jpeg", ".svg", ".emd"):
                ckind = "media"
            else:
                ckind = "doc"
            picked_clues.append(
                {
                    "id": f"clue-ev-{ev_item.get('id', len(picked_clues))}",
                    "kind": ckind,
                    "label": _clean_clue_text(str(ev_item.get("title") or eid_key), 28),
                    "subtitle": _clean_clue_text(str(ev_item.get("detail") or etier), 44),
                    "entity_id": eid_key,
                    "file_id": ev_item.get("file_id"),
                    "media_id": ev_item.get("media_id"),
                    "session_id": ev_item.get("session_id"),
                    "step_index": ev_item.get("step_index"),
                    "project_id": ev_item.get("project_id") or src_pid or dst_pid or None,
                    "evidence_tier": etier,
                    "thumb_url": ev_item.get("thumb_url"),
                    "abs_path": ev_item.get("abs_path"),
                    "rel_path": ev_item.get("rel_path"),
                    "ext": ev_item.get("ext"),
                    "human_summary": ev_item.get("human_summary") or ev_item.get("detail"),
                    "role_badge": ev_item.get("role_badge"),
                }
            )
            if len(picked_clues) >= 3:
                break

        # Priority A: Exact files named in evidence_anchor (direct_evidence)
        if len(picked_clues) < 3:
            for m in _RE_EDGE_FILENAME.finditer(ev_text):
                ref_low = m.group(1).strip().replace("\\", "/").lower()
                cands = explicit_files_by_ref.get(ref_low) or []
                if not cands:
                    continue
                chosen = next((c for c in cands if c.get("project_id") in endpoint_pids), cands[0])
                if chosen["entity_id"] not in used_eids:
                    used_eids.add(chosen["entity_id"])
                    picked_clues.append(_strip_clue_internal(chosen, evidence_tier="direct_evidence"))
                    if len(picked_clues) >= 3:
                        break

        # Priority B: Exact Antigravity/Codex sessions named in evidence_anchor (direct_evidence)
        if len(picked_clues) < 3:
            step_nums = [int(n) for n in re.findall(r"\b(\d{3,4})\b", ev_text)]
            for m in _RE_EDGE_UUID8.finditer(ev_text):
                u8 = m.group(1).lower()
                cands = explicit_anchors_by_uuid8.get(u8) or []
                if not cands:
                    continue
                best_a = cands[0]
                if step_nums:
                    for ca in cands:
                        if ca.get("step_index") in step_nums:
                            best_a = ca
                            break
                if best_a["entity_id"] not in used_eids:
                    used_eids.add(best_a["entity_id"])
                    picked_clues.append(_strip_clue_internal(best_a, evidence_tier="direct_evidence"))
                    if len(picked_clues) >= 3:
                        break

        # Priority C: Token-matched & endpoint-diverse context clues — ALWAYS tagged `related_context` (NEVER `direct_evidence`!)
        if len(picked_clues) < 3:
            edge_tokens = [
                t.lower()
                for t in _RE_EDGE_TOKEN.findall(f"{lbl_text} {ev_text}")
                if len(t) >= 2 and t.lower() not in ("umbrella", "shared", "from", "with", "into", "project")
            ]

            pool: list[tuple[float, dict[str, Any]]] = []
            for ep_pid in dict.fromkeys([p for p in (src_pid, dst_pid) if p]):
                for kind_rank, bucket in enumerate((docs_by_proj, anchors_by_proj, media_by_proj, slides_by_proj)):
                    for idx_in_b, cand in enumerate(bucket.get(ep_pid, [])):
                        if cand["entity_id"] in used_eids:
                            continue
                        hay = str(cand.get("_match_hay") or "")
                        tok_hits = sum(1 for t in edge_tokens if t in hay)
                        sc = tok_hits * 2.0 + (1.0 / (1.0 + idx_in_b)) + (0.25 if kind_rank < 2 else 0.1)
                        pool.append((sc, cand))

            pool.sort(key=lambda x: x[0], reverse=True)
            seen_kinds: set[str] = {c["kind"] for c in picked_clues}
            for _, cand in pool:
                if len(picked_clues) >= 3:
                    break
                if cand["entity_id"] in used_eids:
                    continue
                if cand["kind"] not in seen_kinds or len(pool) <= 3:
                    used_eids.add(cand["entity_id"])
                    seen_kinds.add(cand["kind"])
                    picked_clues.append(_strip_clue_internal(cand, evidence_tier="related_context"))
            for _, cand in pool:
                if len(picked_clues) >= 3:
                    break
                if cand["entity_id"] in used_eids:
                    continue
                used_eids.add(cand["entity_id"])
                picked_clues.append(_strip_clue_internal(cand, evidence_tier="related_context"))

        e["clues"] = picked_clues[:3]


def query_constellation_graph(
    conn: sqlite3.Connection,
    *,
    project_id: str | None = None,
    hops: int = 1,
    include_files: bool = False,
    include_sessions: bool = True,
    include_concepts: bool = False,
    domain: str = "research",
    group_id: str | None = None,
    limit_nodes: int = 120,
) -> dict[str, Any]:
    """Build Constellation Graph (Canvas 2D + d3-force ready) matching `GraphResponse`."""
    def _is_concept_or_zotero_edge(er: sqlite3.Row) -> bool:
        sk = str(er["source_kind"] or "").lower()
        tk = str(er["target_kind"] or "").lower()
        sid = str(er["source_id"] or "").lower()
        tid = str(er["target_id"] or "").lower()
        etype = str(er["edge_type"] or "").lower()
        return (
            sk == "concept"
            or tk == "concept"
            or etype == "cites_zotero"
            or sid.startswith("zotero:")
            or tid.startswith("zotero:")
        )

    group_scope = _resolve_group_scope(conn, group_id)
    eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope)
    where_parts: list[str] = ["1=1"]
    domain_params: list[Any] = []
    if eff_domain != "all":
        where_parts.append("p.domain = ?")
        domain_params.append(eff_domain)
    if group_scope is not None:
        ws_ids, proj_ids = group_scope
        if not ws_ids and not proj_ids:
            return {
                "scope": "ego" if project_id else "global",
                "center_id": project_id,
                "nodes": [],
                "edges": [],
            }
        g_clauses: list[str] = []
        if proj_ids:
            g_clauses.append(f"p.id IN ({','.join('?' for _ in proj_ids)})")
            domain_params.extend(sorted(proj_ids))
        if ws_ids:
            g_clauses.append(f"p.workspace_id IN ({','.join('?' for _ in ws_ids)})")
            domain_params.extend(sorted(ws_ids))
        where_parts.append(f"({' OR '.join(g_clauses)})")

    proj_rows = conn.execute(
        f"{_PROJECT_SELECT_SQL} WHERE {' AND '.join(where_parts)};",
        domain_params,
    ).fetchall()
    projects_by_id = {str(r["id"]): serialize_project(r) for r in proj_rows}

    all_edges = conn.execute(
        "SELECT * FROM knowledge_edges WHERE invalid_at IS NULL ORDER BY weight DESC;"
    ).fetchall()
    ev_by_edge_id = _load_edge_evidence_map(conn, [int(r["id"]) for r in all_edges])

    # Build node registry keyed by node_id
    nodes_map: dict[str, dict[str, Any]] = {}
    edges_out: list[dict[str, Any]] = []
    seen_edge_keys: set[tuple[str, str, str, str]] = set()

    def _add_project_node(p: dict[str, Any]) -> None:
        rk = p["ranking"] or {}
        s_main = float(rk.get("s_main") or 0.0)
        s_resurf = float(rk.get("s_resurf") or 0.0)
        nodes_map[p["id"]] = {
            "id": p["id"],
            "kind": "project",
            "label": p["name"],
            "short_label": p["short_label"],
            "project_id": p["id"],
            "parent_id": p["parent_id"],
            "domain": p["domain"],
            "group_id": p.get("group_id", ""),
            "status": p["status"],
            "verify_tier": p["verify_tier"],
            "s_main": round(s_main, 4),
            "s_resurf": round(s_resurf, 4),
            "size_metric": max(1, int(p["file_count"]) + int(p["session_count"]) * 10),
            "is_resurface_candidate": bool(s_resurf > 0.05 and p["status"] != "archived"),
            "tags": p["tags"][:8],
            "sparkline_30d": p["sparkline_30d"],
        }

    def _add_edge(
        src: str,
        dst: str,
        etype: str,
        label: str,
        weight: float,
        ev: str,
        eid: str,
        *,
        origin: str = "seed",
        evidence_count: int = 0,
        evidence_list: list[dict[str, Any]] | None = None,
    ) -> None:
        # Preserve directional (src -> dst) edges AND distinguish seed vs inferred_evidence!
        key = (src, dst, etype, origin)
        if key in seen_edge_keys or src == dst:
            return
        seen_edge_keys.add(key)
        ev_items = evidence_list or []
        ev_cnt = max(int(evidence_count or 0), len(ev_items))
        if any(str(x.get("evidence_tier") or "") == "direct_evidence" for x in ev_items):
            ev_tier = "direct_evidence"
        elif origin == "inferred_evidence" or any(str(x.get("evidence_tier") or "") == "inferred_evidence" for x in ev_items):
            ev_tier = "inferred_evidence"
        elif etype in ("discusses", "contains", "parent_child", "fork_of"):
            ev_tier = "direct_evidence"
        else:
            ev_tier = "seed_prior"
        edges_out.append(
            {
                "id": eid,
                "source": src,
                "target": dst,
                "edge_type": etype,
                "label": label,
                "weight": round(float(weight), 3),
                "evidence_anchor": ev,
                "origin": origin,
                "evidence_count": ev_cnt,
                "evidence_tier": ev_tier,
                "evidence": ev_items,
            }
        )

    # Determine selected project set (global vs ego k-hop)
    if project_id:
        scope = "ego"
        center_id: str | None = project_id
        frontier = {project_id}
        visited = {project_id}
        for _ in range(max(1, min(int(hops), 3))):
            nxt: set[str] = set()
            # Parent/child links
            for pid, p in projects_by_id.items():
                if pid in frontier and p["parent_id"]:
                    nxt.add(p["parent_id"])
                if p["parent_id"] in frontier:
                    nxt.add(pid)
            # Knowledge edges (stay strictly inside scoped projects when group/domain scoped)
            for er in all_edges:
                if not include_concepts and _is_concept_or_zotero_edge(er):
                    continue
                sid = str(er["source_id"])
                tid = str(er["target_id"])
                if sid in frontier and tid in projects_by_id:
                    nxt.add(tid)
                if tid in frontier and sid in projects_by_id:
                    nxt.add(sid)
            nxt -= visited
            visited |= nxt
            frontier = nxt
        selected_ids = visited
    else:
        scope = "global"
        center_id = None
        selected_ids = set(projects_by_id.keys())

    # 1. Add project nodes
    for pid, p in projects_by_id.items():
        if scope == "global" or pid in selected_ids:
            _add_project_node(p)

    # 2. Add parent_child edges among projects
    for pid, p in projects_by_id.items():
        par = p["parent_id"]
        if par and pid in nodes_map and par in nodes_map:
            _add_edge(par, pid, "parent_child", "umbrella", 1.2, "", f"pc:{par}->{pid}")

    # 3. Add project knowledge_edges (and concept nodes ONLY when include_concepts=True)
    for er in all_edges:
        if not include_concepts and _is_concept_or_zotero_edge(er):
            continue
        sk = str(er["source_kind"])
        sid = str(er["source_id"])
        tk = str(er["target_kind"])
        tid = str(er["target_id"])

        # Include concepts connected to any visible project ONLY when explicitly requested
        if include_concepts and len(nodes_map) < int(limit_nodes):
            if sk == "concept" and tid in nodes_map and sid not in nodes_map:
                nodes_map[sid] = {
                    "id": sid,
                    "kind": "concept",
                    "label": str(er["label"] or sid),
                    "short_label": str(er["label"] or sid)[:24],
                    "project_id": tid if tid in projects_by_id else None,
                    "parent_id": None,
                    "status": "active",
                    "verify_tier": 0.8,
                    "s_main": 0.5,
                    "s_resurf": 0.0,
                    "size_metric": 10,
                    "is_resurface_candidate": False,
                    "tags": ["concept"],
                    "sparkline_30d": [],
                }
            if tk == "concept" and sid in nodes_map and tid not in nodes_map:
                nodes_map[tid] = {
                    "id": tid,
                    "kind": "concept",
                    "label": str(er["label"] or tid),
                    "short_label": str(er["label"] or tid)[:24],
                    "project_id": sid if sid in projects_by_id else None,
                    "parent_id": None,
                    "status": "active",
                    "verify_tier": 0.8,
                    "s_main": 0.5,
                    "s_resurf": 0.0,
                    "size_metric": 10,
                    "is_resurface_candidate": False,
                    "tags": ["concept"],
                    "sparkline_30d": [],
                }

        if sid in nodes_map and tid in nodes_map:
            ke_id = int(er["id"])
            _add_edge(
                sid,
                tid,
                str(er["edge_type"]),
                str(er["label"] or ""),
                float(er["weight"] or 1.0),
                str(er["evidence_anchor"] or ""),
                f"ke:{ke_id}",
                origin=str(_rget(er, "origin") or "seed"),
                evidence_count=int(_rget(er, "evidence_count") or 0),
                evidence_list=ev_by_edge_id.get(ke_id, []),
            )

    # 4. Optional session nodes (conversations connected to visible projects or cross-agent edges)
    if include_sessions and len(nodes_map) < int(limit_nodes):
        rem = min(30, int(limit_nodes) - len(nodes_map))
        vis_projs = [pid for pid in nodes_map if pid in projects_by_id]
        if vis_projs:
            ph = ",".join("?" for _ in vis_projs)
            sess_rows = conn.execute(
                f"""
                SELECT id, project_id, agent, title, step_count, is_archived
                FROM conversations
                WHERE project_id IN ({ph})
                  AND (? = 'all' OR domain = ?)
                ORDER BY last_modified_at DESC
                LIMIT ?;
                """,
                [*vis_projs, eff_domain, eff_domain, rem],
            ).fetchall()
            for sr in sess_rows:
                cid = str(sr["id"])
                pid = str(sr["project_id"])
                if cid not in nodes_map:
                    nodes_map[cid] = {
                        "id": cid,
                        "kind": "conversation",
                        "label": str(sr["title"] or cid)[:80],
                        "short_label": str(sr["title"] or cid)[:24],
                        "project_id": pid,
                        "parent_id": pid,
                        "status": "archived" if int(sr["is_archived"] or 0) else "active",
                        "verify_tier": 0.65,
                        "s_main": 0.4,
                        "s_resurf": 0.0,
                        "size_metric": max(2, int(sr["step_count"] or 5)),
                        "is_resurface_candidate": False,
                        "tags": [str(sr["agent"])],
                        "sparkline_30d": [],
                    }
                _add_edge(cid, pid, "discusses", str(sr["agent"]), 0.7, "", f"disc:{cid}->{pid}")

            # Add cross_agent_ref edges between included conversations
            for er in all_edges:
                if not include_concepts and _is_concept_or_zotero_edge(er):
                    continue
                sid = str(er["source_id"])
                tid = str(er["target_id"])
                if sid in nodes_map and tid in nodes_map:
                    ke_id = int(er["id"])
                    _add_edge(
                        sid,
                        tid,
                        str(er["edge_type"]),
                        str(er["label"] or ""),
                        float(er["weight"] or 1.0),
                        str(er["evidence_anchor"] or ""),
                        f"ke:{ke_id}",
                        origin=str(_rget(er, "origin") or "seed"),
                        evidence_count=int(_rget(er, "evidence_count") or 0),
                        evidence_list=ev_by_edge_id.get(ke_id, []),
                    )

    # 5. Optional canonical file nodes
    if include_files and len(nodes_map) < int(limit_nodes):
        rem = min(35, int(limit_nodes) - len(nodes_map))
        vis_projs = [pid for pid in nodes_map if pid in projects_by_id]
        if vis_projs:
            ph = ",".join("?" for _ in vis_projs)
            frows = conn.execute(
                f"""
                SELECT id, project_id, name, archetype, verify_weight, size_bytes
                FROM files
                WHERE project_id IN ({ph}) AND is_excluded = 0 AND is_canonical = 1
                ORDER BY verify_weight DESC, mtime_ns DESC
                LIMIT ?;
                """,
                [*vis_projs, rem],
            ).fetchall()
            for fr in frows:
                fid = str(fr["id"])
                pid = str(fr["project_id"])
                if fid not in nodes_map:
                    nodes_map[fid] = {
                        "id": fid,
                        "kind": "file",
                        "label": str(fr["name"]),
                        "short_label": str(fr["name"])[:24],
                        "project_id": pid,
                        "parent_id": pid,
                        "status": "active",
                        "verify_tier": round(float(fr["verify_weight"] or 0.7), 3),
                        "s_main": 0.3,
                        "s_resurf": 0.0,
                        "size_metric": max(1, int((fr["size_bytes"] or 1024) // 1024)),
                        "is_resurface_candidate": False,
                        "tags": [str(fr["archetype"] or "doc")],
                        "sparkline_30d": [],
                    }
                _add_edge(pid, fid, "contains", str(fr["archetype"] or "file"), 0.5, "", f"cf:{pid}->{fid}")

    # 6. Attach organic Tier-3 clues (<=4 per project node, <=3 per edge) for Ctrl Interstellar Wayfinding
    _hydrate_graph_clues(conn, nodes_map, edges_out, projects_by_id)

    final_nodes = list(nodes_map.values())[: int(limit_nodes)]
    if not include_concepts:
        final_nodes = [
            n
            for n in final_nodes
            if str(n.get("kind") or "") != "concept" and not str(n.get("id") or "").lower().startswith("zotero:")
        ]
    final_node_ids = {str(n["id"]) for n in final_nodes}
    final_edges = [
        e for e in edges_out if str(e["source"]) in final_node_ids and str(e["target"]) in final_node_ids
    ]

    return {
        "scope": scope,
        "center_id": center_id,
        "nodes": final_nodes,
        "edges": final_edges,
    }


def _enrich_overview_projects_visuals_and_resonance(
    conn: sqlite3.Connection,
    active_radar: list[dict[str, Any]],
    resurface_orbit: list[dict[str, Any]],
    *,
    allowed_peer_pids: set[str] | None = None,
) -> None:
    """Attach `hero_visual_url`, `hero_visual_label`, and concrete entity-level `resonance_evidence` (<12 ms cold / <0.2 ms warm)."""
    all_projs = [*active_radar, *resurface_orbit]
    if not all_projs:
        return

    pids_ordered = list(dict.fromkeys(str(p["id"]) for p in all_projs if p.get("id")))
    active_set = {str(p["id"]) for p in active_radar if p.get("id")}
    scope_sig = "|".join(sorted(allowed_peer_pids)) if allowed_peer_pids is not None else "*"
    cache_k = "|".join(pids_ordered) + "::" + scope_sig
    now_m = time.monotonic()
    cached = _OVERVIEW_ENRICH_CACHE.get(cache_k)
    if cached is not None and (now_m - cached[0]) < 20.0:
        by_pid = cached[1]
        for p in all_projs:
            enr = by_pid.get(str(p["id"]))
            if enr:
                p.update(enr)
        return

    proj_lookup: dict[str, dict[str, Any]] = {}
    children_of: dict[str, list[str]] = {}
    for pr in conn.execute("SELECT id, parent_id, name, short_label FROM projects;").fetchall():
        pid_i = str(pr["id"])
        par_i = str(pr["parent_id"]) if pr["parent_id"] else None
        proj_lookup[pid_i] = {
            "id": pid_i,
            "parent_id": par_i,
            "name": str(pr["name"] or pid_i),
            "short_label": str(pr["short_label"] or pr["name"] or pid_i),
        }
        if par_i:
            children_of.setdefault(par_i, []).append(pid_i)

    def _family_root(pid_v: str) -> str:
        par = proj_lookup.get(pid_v, {}).get("parent_id")
        return str(par) if par else pid_v

    causal_idx = _get_corpus_ast_causal_index(conn)
    causal_files: dict[str, sqlite3.Row] = causal_idx["file_by_id"]

    # Pre-load project-to-project knowledge edges + structured evidence for all visible project families
    all_scope_pids: set[str] = set()
    scope_by_pid: dict[str, list[str]] = {}
    for pid in pids_ordered:
        sc = [pid, *children_of.get(pid, [])]
        scope_by_pid[pid] = sc
        all_scope_pids.update(sc)

    ph_all = ",".join("?" for _ in all_scope_pids)
    scope_list = list(all_scope_pids)
    ke_rows = conn.execute(
        f"""
        SELECT * FROM knowledge_edges
        WHERE invalid_at IS NULL
          AND source_kind = 'project' AND target_kind = 'project'
          AND (source_id IN ({ph_all}) OR target_id IN ({ph_all}))
        ORDER BY CASE WHEN origin = 'inferred_evidence' THEN 0 ELSE 1 END ASC, weight DESC;
        """,
        [*scope_list, *scope_list],
    ).fetchall()
    ev_by_ke = _load_edge_evidence_map(conn, [int(r["id"]) for r in ke_rows])

    # Batch-preload fast hero visual candidates via PK `canonical_file_ids`, AST output plots, `media_assets`, and `ppt_slides` (<6 ms total!)
    canon_fids_needed: list[str] = []
    seen_cf: set[str] = set()
    for p in all_projs:
        for cfid in (p.get("canonical_file_ids") or [])[:8]:
            if cfid and str(cfid) not in seen_cf:
                seen_cf.add(str(cfid))
                canon_fids_needed.append(str(cfid))
    # Also include child canonical_file_ids for umbrellas
    for pr_c in conn.execute(
        f"SELECT id, canonical_file_ids_json FROM projects WHERE id IN ({ph_all});",
        scope_list,
    ).fetchall():
        for cfid in _jloads(pr_c["canonical_file_ids_json"], [])[:6]:
            if cfid and str(cfid) not in seen_cf:
                seen_cf.add(str(cfid))
                canon_fids_needed.append(str(cfid))

    hero_cands_by_pid: dict[str, list[sqlite3.Row]] = {}
    user_confirmed_hero_fids: set[str] = set()
    try:
        for uhr in conn.execute(
            f"""
            SELECT f.id, f.project_id, f.name, f.rel_path, f.ext, f.one_line_abstract, f.archetype, f.verification_tier,
                   f.is_canonical, f.size_bytes, '{{}}' AS metadata_json, f.origin, f.review_state, f.version_state, f.adoption_state
            FROM files f
            JOIN file_decisions d ON d.file_id = f.id
            WHERE f.project_id IN ({ph_all}) AND f.is_excluded = 0
              AND COALESCE(d.source, 'user') = 'user'
              AND f.review_state = 'verified'
              AND COALESCE(f.adoption_state, '') IN ('submitted', 'published', 'adopted');
            """,
            scope_list,
        ).fetchall():
            user_confirmed_hero_fids.add(str(uhr["id"]))
            hero_cands_by_pid.setdefault(str(uhr["project_id"] or ""), []).append(uhr)
    except sqlite3.OperationalError:
        pass

    if canon_fids_needed:
        ph_cf = ",".join("?" for _ in canon_fids_needed)
        for fr in conn.execute(
            f"""
            SELECT id, project_id, name, rel_path, ext, one_line_abstract, archetype, verification_tier,
                   is_canonical, size_bytes, '{{}}' AS metadata_json, origin, review_state, version_state, adoption_state
            FROM files
            WHERE id IN ({ph_cf}) AND is_excluded = 0;
            """,
            canon_fids_needed,
        ).fetchall():
            if normalize_ext(str(fr["ext"] or ""), str(fr["name"] or "")) in (
                ".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".pdf", ".pptx", ".emd"
            ):
                hero_cands_by_pid.setdefault(str(fr["project_id"] or ""), []).append(fr)

    # Add AST-generated plots (`sample01_fit.png`, `summary_errorbar.png`, `fig1_profile_vs_exp.png`, etc.)
    for plot_list in causal_idx["plots_by_script_fid"].values():
        for pr_row in plot_list[:3]:
            hero_cands_by_pid.setdefault(str(pr_row["project_id"] or ""), []).append(pr_row)

    # Add top `media_assets` per project (~2,000 rows table -> <2 ms!)
    for mr in conn.execute(
        f"""
        SELECT f.id, f.project_id, f.name, f.rel_path, f.ext, f.one_line_abstract, f.archetype, f.verification_tier,
               f.is_canonical, f.size_bytes, '{{}}' AS metadata_json, f.origin, f.review_state, f.version_state, f.adoption_state
        FROM (
            SELECT file_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY project_id
                       ORDER BY CASE WHEN modality IN ('figure', 'plot') THEN 0 ELSE 1 END ASC,
                                CASE WHEN COALESCE(verified_caption, inherited_caption, '') != '' THEN 0 ELSE 1 END ASC,
                                indexed_at DESC
                   ) AS rn
            FROM media_assets
            WHERE project_id IN ({ph_all})
        ) tm
        JOIN files f ON f.id = tm.file_id
        WHERE tm.rn <= 4 AND f.is_excluded = 0;
        """,
        scope_list,
    ).fetchall():
        hero_cands_by_pid.setdefault(str(mr["project_id"] or ""), []).append(mr)

    enriched_by_pid: dict[str, dict[str, Any]] = {}
    for p in all_projs:
        pid = str(p["id"])
        if pid in enriched_by_pid:
            continue
        sc_pids = scope_by_pid[pid]
        sc_set = set(sc_pids)

        # 1. Select single best visual representative (`hero_visual_url` + `hero_visual_label`) in O(1) from preloaded candidates!
        hero_url: str | None = None
        hero_lbl: str | None = None
        hero_fid: str | None = None

        pool_rows: list[sqlite3.Row] = []
        seen_pool_ids: set[str] = set()
        for sp_id in sc_pids:
            for cr in hero_cands_by_pid.get(sp_id, ()):
                cid_s = str(cr["id"])
                if cid_s not in seen_pool_ids:
                    seen_pool_ids.add(cid_s)
                    pool_rows.append(cr)

        _STRICT_HERO_EXTS = (
            ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".svg", ".emd",
            ".pdf", ".pptx", ".psd", ".mph", ".opju", ".oggu", ".jip", ".xlsx",
        )

        is_textbook_lib = "textbook" in pid or "literature-library" in pid
        need_pool_query = (
            not any(normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) == ".pdf" for r in pool_rows)
            if is_textbook_lib
            else not any(normalize_ext(str(r["ext"] or ""), str(r["name"] or "")) in _STRICT_HERO_EXTS for r in pool_rows)
        )
        if need_pool_query:
            sc_sql, sc_params = _build_project_scope_sql(pid, sc_pids)
            ext_filter_sql = (
                "AND ext = '.pdf'"
                if is_textbook_lib
                else "AND ext IN ('.png', '.jpg', '.jpeg', '.webp', '.tif', '.tiff', '.svg', '.emd', '.pdf', '.pptx', '.psd', '.mph', '.opju', '.oggu', '.jip', '.xlsx')"
            )
            pool_rows.extend(
                conn.execute(
                    f"""
                    SELECT id, project_id, name, rel_path, ext, one_line_abstract, archetype, verification_tier, is_canonical,
                           size_bytes, '{{}}' AS metadata_json, origin, review_state, version_state, adoption_state
                    FROM files
                    WHERE ({sc_sql}) AND is_excluded = 0
                      {ext_filter_sql}
                    ORDER BY is_canonical DESC, verify_weight DESC, mtime_ns DESC
                    LIMIT 20;
                    """,
                    sc_params,
                ).fetchall()
            )

        def _hero_rank(vr: sqlite3.Row) -> tuple[int, int]:
            nm_l = str(vr["name"] or "").lower()
            rl_l = str(vr["rel_path"] or "").lower()
            ex_l = normalize_ext(str(vr["ext"] or ""), nm_l)
            if str(_rget(vr, "review_state") or "") == "rejected" or str(_rget(vr, "adoption_state") or "") == "withdrawn":
                return (99, 99)
            if ex_l not in _STRICT_HERO_EXTS:
                return (99, 99)
            if str(vr["id"]) in user_confirmed_hero_fids:
                if ex_l in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".svg"):
                    return (-1, 0)
                return (-1, 1)
            if is_textbook_lib:
                if ex_l != ".pdf":
                    return (98, 98)
                if any(k in nm_l for k in ("asm handbook", "bhadeshia", "porter", "shewmon", "callister", "diffusion")):
                    return (0, 0)
                return (0, 1)
            if (
                nm_l.startswith("copy of ")
                or nm_l.startswith("copy - ")
                or "%20" in rl_l
                or any(bad in nm_l or bad in rl_l for bad in ("- copy", "副本", "sync-conflict", "1.docx", "1.pptx", "/qa_audit", "electron image 1 "))
            ):
                return (9, 9)
            if any(k in nm_l or k in rl_l for k in ("publication_figures", "/figures/fig", "summary_plot", "overview", "architecture")):
                return (0, 0)
            if "one_page_report.pdf" in nm_l:
                return (0, 1)
            if ex_l in (".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".webp", ".opju", ".oggu") and int(vr["is_canonical"] or 0) == 1:
                return (1, 0)
            if ex_l in (".pdf", ".pptx") and int(vr["is_canonical"] or 0) == 1:
                return (2, 0)
            if ex_l in (".png", ".tif", ".tiff", ".svg", ".jpg", ".jpeg", ".webp", ".emd", ".psd", ".mph", ".opju", ".oggu", ".jip"):
                return (3, 0)
            if ex_l in (".pdf", ".pptx"):
                return (4, 0)
            return (5, 0)

        # Authoritative unified hero lookup via `deliverable_evidence.resolve_project_hero` (safe fallback to pool)
        hero_fid: str | None = None
        hero_url: str | None = None
        hero_lbl: str | None = None
        resolve_hero_fn = getattr(_deliverable_evidence_mod, "resolve_project_hero", None)
        if callable(resolve_hero_fn):
            try:
                auth_hero = resolve_hero_fn(conn, pid)
                if isinstance(auth_hero, dict) and auth_hero.get("thumb_url"):
                    hero_fid = str(auth_hero.get("file_id") or "") or None
                    hero_url = str(auth_hero["thumb_url"])
                    hero_lbl = clean_inline_text(
                        str(auth_hero.get("label") or auth_hero.get("human_summary") or auth_hero.get("name") or ""),
                        72,
                    )
            except Exception:
                pass

        if not hero_url:
            pool_rows.sort(key=_hero_rank)
            for vr in pool_rows:
                v_rel = str(vr["rel_path"] or "")
                if is_privacy_excluded(v_rel)[0]:
                    continue
                vfid = str(vr["id"])
                vname = str(vr["name"] or "")
                vext = normalize_ext(str(vr["ext"] or ""), vname)
                if vext not in _STRICT_HERO_EXTS:
                    continue
                hero_fid = vfid
                hero_url = (
                    f"/api/slides/{vfid}/1/thumb"
                    if vext == ".pptx"
                    else make_file_thumb_url(vfid, vext, fallback_name=vname, width=420, page=1)
                )
                _, _, h_sum = infer_file_role_and_summary(vr)
                hero_lbl = clean_inline_text(h_sum or Path(vname).stem, 72)
                if hero_url:
                    break

        # 2. Compute concrete entity-backed `resonance_evidence`
        resonance: dict[str, Any] | None = None

        # Priority A: Direct AST / JSON cross-project causal IO dependency (`reads` / `generates`)
        best_ast_ce: dict[str, Any] | None = None
        for s_pid in sc_pids:
            for ce in causal_idx["edges_by_project"].get(s_pid, ()):
                sp = ce.get("source_project_id")
                tp = ce.get("target_project_id")
                if not sp or not tp:
                    continue
                if (sp in sc_set and tp not in sc_set) or (tp in sc_set and sp not in sc_set):
                    peer_raw = tp if sp in sc_set else sp
                    if allowed_peer_pids is not None and peer_raw not in allowed_peer_pids:
                        continue
                    # Prefer peers currently in `active_radar`
                    if best_ast_ce is None or (_family_root(peer_raw) in active_set or peer_raw in active_set):
                        best_ast_ce = ce
                        if _family_root(peer_raw) in active_set or peer_raw in active_set:
                            break
            if best_ast_ce is not None:
                break

        if best_ast_ce is not None:
            sp = str(best_ast_ce["source_project_id"])
            tp = str(best_ast_ce["target_project_id"])
            peer_pid = tp if sp in sc_set else sp
            peer_info = proj_lookup.get(peer_pid, {"short_label": peer_pid})
            sh_fid = str(best_ast_ce["source_id"])
            sh_row = causal_files.get(sh_fid)
            sh_ext = normalize_ext(str(sh_row["ext"] or ""), str(sh_row["name"] or "")) if sh_row else ""
            sh_thumb = (
                make_file_thumb_url(sh_fid, sh_ext, fallback_name=str(sh_row["name"] or ""), width=360)
                if sh_row
                else None
            )
            ln_s = f" (L{best_ast_ce['source_line']})" if best_ast_ce.get("source_line") else ""
            reason_zh = (
                f"脚本 {best_ast_ce['target_name']}{ln_s} 直接读取「{peer_info['short_label']}」的 {best_ast_ce['source_name']}"
                if tp in sc_set
                else f"原始数据 {best_ast_ce['source_name']} 被「{peer_info['short_label']}」脚本 {best_ast_ce['target_name']}{ln_s} 直接调用拟合"
            )
            resonance = {
                "peer_project_id": peer_pid,
                "peer_short_label": peer_info["short_label"],
                "shared_file_id": sh_fid,
                "shared_title": f"{best_ast_ce['source_name']} → {best_ast_ce['target_name']}",
                "shared_thumb_url": sh_thumb,
                "evidence_state": "direct",
                "concise_reason_zh": reason_zh[:96],
            }

        # Priority B: Concrete `edge_evidence` (`shared_sha256` / `conversation_file` / verified file) on `knowledge_edges`
        if resonance is None:
            best_ke_cand: tuple[int, sqlite3.Row, dict[str, Any] | None, str] | None = None
            for er in ke_rows:
                sid = str(er["source_id"])
                tid = str(er["target_id"])
                if (sid in sc_set and tid in sc_set) or (sid not in sc_set and tid not in sc_set):
                    continue
                peer_pid = tid if sid in sc_set else sid
                if allowed_peer_pids is not None and peer_pid not in allowed_peer_pids:
                    continue
                if peer_pid not in proj_lookup or _family_root(peer_pid) == _family_root(pid):
                    continue
                evs = ev_by_ke.get(int(er["id"]), [])
                top_ev = next((e for e in evs if e.get("file_id") or e.get("media_id") or e.get("session_id")), evs[0] if evs else None)
                prio = 0
                if top_ev and top_ev.get("evidence_tier") == "direct_evidence" and (top_ev.get("file_id") or top_ev.get("media_id")):
                    prio = 4
                elif top_ev and (top_ev.get("file_id") or top_ev.get("media_id") or top_ev.get("session_id")):
                    prio = 3
                elif str(_rget(er, "origin") or "") == "inferred_evidence":
                    prio = 2
                else:
                    prio = 1
                if peer_pid in active_set or _family_root(peer_pid) in active_set:
                    prio += 1
                if best_ke_cand is None or prio > best_ke_cand[0]:
                    best_ke_cand = (prio, er, top_ev, peer_pid)

            if best_ke_cand is not None:
                _, er_b, ev_b, peer_pid = best_ke_cand
                peer_info = proj_lookup[peer_pid]
                rel_lbl = clean_inline_text(str(er_b["label"] or er_b["edge_type"] or "跨课题关联"), 44)
                if ev_b is not None:
                    ev_title = clean_inline_text(str(ev_b.get("title") or rel_lbl), 52)
                    sk_b = str(ev_b.get("source_kind") or "")
                    if sk_b == "shared_sha256":
                        rsn = f"与「{peer_info['short_label']}」共享同源数据/图表 {ev_title}"
                    elif sk_b == "conversation_file":
                        sc_o = ev_b.get("source_coord")
                        ctag = f" ({sc_o['kind']} #{sc_o['value']})" if isinstance(sc_o, dict) and sc_o.get("value") is not None else ""
                        rsn = f"同一研究会话{ctag}联合推进「{peer_info['short_label']}」与 {ev_title}"
                    else:
                        rsn = f"与「{peer_info['short_label']}」关联（{rel_lbl}：{ev_title}）"
                    resonance = {
                        "peer_project_id": peer_pid,
                        "peer_short_label": peer_info["short_label"],
                        "shared_file_id": ev_b.get("file_id"),
                        "shared_title": ev_title,
                        "shared_thumb_url": ev_b.get("thumb_url"),
                        "source_coord": ev_b.get("source_coord"),
                        "evidence_state": "direct" if ev_b.get("evidence_tier") == "direct_evidence" else "inferred",
                        "concise_reason_zh": rsn[:96],
                    }
                else:
                    anc_s = clean_anchor_text(str(er_b["evidence_anchor"] or rel_lbl), 56)
                    resonance = {
                        "peer_project_id": peer_pid,
                        "peer_short_label": peer_info["short_label"],
                        "shared_file_id": None,
                        "shared_title": rel_lbl,
                        "shared_thumb_url": None,
                        "evidence_state": "prior",
                        "concise_reason_zh": f"与「{peer_info['short_label']}」机理/方法共振：{anc_s}"[:96],
                    }

        enriched_by_pid[pid] = {
            "hero_file_id": hero_fid,
            "hero_visual_url": hero_url,
            "hero_visual_label": hero_lbl,
            "resonance_evidence": resonance,
        }

    _OVERVIEW_ENRICH_CACHE[cache_k] = (now_m, enriched_by_pid)
    for p in all_projs:
        enr = enriched_by_pid.get(str(p["id"]))
        if enr:
            p.update(enr)


def _attach_causal_edges_to_project_network(
    conn: sqlite3.Connection,
    project_network: dict[str, Any] | None,
    hits: list[dict[str, Any]],
) -> None:
    """Attach sparse file-to-file `causal_edges` onto `SearchResponse.project_network` (Ghoniem 2005 Path-Finding Law)."""
    if not isinstance(project_network, dict) or not project_network.get("projects"):
        return
    target_fids: set[str] = set()
    for pnode in project_network.get("projects") or []:
        for th in pnode.get("top_targets") or []:
            fid = th.get("file_id") or (th.get("entity_id") if th.get("entity_kind") == "file" else None)
            if fid:
                target_fids.add(str(fid))
    for h in hits[:30]:
        fid = h.get("file_id") or (h.get("entity_id") if h.get("entity_kind") == "file" else None)
        if fid:
            target_fids.add(str(fid))

    if not target_fids:
        project_network["causal_edges"] = []
        return

    db_key_ce = "default"
    try:
        dbr_ce = conn.execute("PRAGMA database_list;").fetchone()
        if dbr_ce and len(dbr_ce) >= 3 and dbr_ce[2]:
            db_key_ce = str(dbr_ce[2])
    except Exception:
        pass

    if db_key_ce in _CORPUS_CAUSAL_CACHE and (time.monotonic() - _CORPUS_CAUSAL_CACHE[db_key_ce][0]) < 120.0:
        causal_idx = _CORPUS_CAUSAL_CACHE[db_key_ce][1]
    else:
        _trigger_corpus_causal_warm_bg(conn)
        project_network["causal_edges"] = []
        return
    net_edges: list[dict[str, Any]] = []
    seen_ne: set[str] = set()
    for ce in causal_idx["edges"]:
        sid = ce["source_id"]
        tid = ce["target_id"]
        if sid in target_fids or tid in target_fids:
            # Prefer edges where BOTH endpoints are in hits/targets, or cross-project causal bridges!
            both_in = sid in target_fids and tid in target_fids
            if both_in or ce.get("cross_project"):
                if ce["id"] not in seen_ne:
                    seen_ne.add(ce["id"])
                    net_edges.append(
                        {
                            "id": ce["id"],
                            "source_id": sid,
                            "source_name": ce["source_name"],
                            "source_project_id": ce.get("source_project_id"),
                            "target_id": tid,
                            "target_name": ce["target_name"],
                            "target_project_id": ce.get("target_project_id"),
                            "relation": ce["relation"],
                            "evidence_state": "direct",
                            "source_line": ce.get("source_line"),
                            "def_line": ce.get("def_line"),
                            "both_in_network": both_in,
                            "cross_project": bool(ce.get("cross_project")),
                            "label_zh": ce["label_zh"],
                        }
                    )
    net_edges.sort(key=lambda e: (0 if e["both_in_network"] else 1, 0 if e["cross_project"] else 1))
    project_network["causal_edges"] = net_edges[:16]


class _IndexJobManager:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self.running = False
        self.current_job_id: str | None = None
        self.last_job: dict[str, Any] | None = None

    def _execute_scope(
        self, scope: str, workspace_id: str | None, run_ocr: bool
    ) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        if scope == "all":
            try:
                from .reconcile import run_reconcile  # type: ignore[import-not-found]

                s_cur = load_settings()
                return run_reconcile(
                    scope="all",
                    workspace_id=workspace_id,
                    run_media=True,
                    run_ocr=run_ocr,
                    run_embeddings=bool(s_cur.get("enable_embeddings", False))
                    and is_optional_module_enabled("fastembed", s_cur),
                    db_path=self.db_path,
                )
            except ImportError:
                # Fallback if reconcile.py not yet present: run available scopes cleanly
                conn = get_connection(self.db_path)
                try:
                    stats["media"] = index_media_for_workspace(conn, workspace_id=workspace_id, run_ocr=run_ocr)
                    return stats
                finally:
                    conn.close()

        conn = get_connection(self.db_path)
        try:
            if scope == "fs":
                from .fs_indexer import scan_workspace  # type: ignore[import-not-found]

                ws_ids = (
                    [workspace_id]
                    if workspace_id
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
                stats["media"] = index_media_for_workspace(conn, workspace_id=workspace_id, run_ocr=run_ocr)
            elif scope == "embeddings":
                if is_optional_module_enabled("fastembed"):
                    stats["embeddings"] = build_embeddings(conn, limit=500)
                else:
                    stats["embeddings"] = {
                        "enabled": False,
                        "skipped": True,
                        "reason": "optional_module_disabled:fastembed",
                    }
            elif scope == "ranking":
                from .ranking import recompute_ranking  # type: ignore[import-not-found]

                stats["ranking"] = recompute_ranking(conn)
        finally:
            conn.close()
        return stats

    def trigger(self, req: IndexTriggerRequest) -> dict[str, Any]:
        with self._lock:
            if self.running and self.current_job_id:
                return {
                    "started": False,
                    "job_id": self.current_job_id,
                    "scope": req.scope,
                    "status": "running",
                    "stats": None,
                    "error": "Another indexing job is already running.",
                }
            job_id = f"job-{uuid.uuid4().hex[:10]}"
            self.running = True
            self.current_job_id = job_id
            job_rec: dict[str, Any] = {
                "started": True,
                "job_id": job_id,
                "scope": req.scope,
                "status": "queued" if req.async_run else "running",
                "stats": None,
                "error": None,
            }
            self.last_job = dict(job_rec)

        def _worker() -> None:
            try:
                res = self._execute_scope(req.scope, req.workspace_id, req.run_ocr)
                with self._lock:
                    self.last_job = {
                        "started": True,
                        "job_id": job_id,
                        "scope": req.scope,
                        "status": "completed",
                        "stats": res,
                        "error": None,
                    }
                    self.running = False
                    self.current_job_id = None
            except Exception as exc:
                with self._lock:
                    self.last_job = {
                        "started": True,
                        "job_id": job_id,
                        "scope": req.scope,
                        "status": "failed",
                        "stats": None,
                        "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                    }
                    self.running = False
                    self.current_job_id = None

        if req.async_run:
            t = threading.Thread(target=_worker, name=f"atlas-{job_id}", daemon=True)
            t.start()
            return job_rec

        _worker()
        with self._lock:
            return dict(self.last_job or job_rec)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "current_job_id": self.current_job_id,
                "last_job": dict(self.last_job) if self.last_job else None,
            }


# ---------------------------------------------------------------------------
# FastAPI Application Factory
# ---------------------------------------------------------------------------


def create_app(
    db_path: Path | str | None = None,
    *,
    enable_watcher: bool = True,
) -> FastAPI:
    resolved_db = Path(db_path) if db_path is not None else Path(os.environ.get("RESEARCH_ATLAS_DB") or DEFAULT_DB_PATH)
    job_mgr = _IndexJobManager(resolved_db)
    watcher_box: dict[str, Any] = {"instance": None}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not resolved_db.exists():
            init_db(resolved_db)
        if enable_watcher:
            try:
                from .watcher import AtlasWatcher  # type: ignore[import-not-found]

                w = AtlasWatcher(db_path=resolved_db)
                w.start()
                watcher_box["instance"] = w
            except Exception:
                watcher_box["instance"] = None

        # Non-blocking background sync of Project Web Apps & headless preview queue on server startup
        def _boot_sync_web_apps() -> None:
            try:
                time.sleep(0.35)
                c_wa = get_connection(resolved_db, read_only=False)
                c_wa.execute("PRAGMA busy_timeout = 30000;")
                try:
                    repair_exchange_placeholder_titles(c_wa)
                    sync_web_apps(c_wa, db_path=resolved_db, queue_previews=True, force_previews=False)
                finally:
                    c_wa.close()
            except Exception:
                pass

        threading.Thread(target=_boot_sync_web_apps, name="atlas-webapps-boot-sync", daemon=True).start()
        try:
            yield
        finally:
            try:
                get_preview_worker(resolved_db).stop()
            except Exception:
                pass
            w = watcher_box.get("instance")
            if w is not None:
                try:
                    w.stop()
                except Exception:
                    pass

    app = FastAPI(
        title="Research Atlas API",
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _open_conn(read_only: bool = False) -> sqlite3.Connection:
        if not resolved_db.exists():
            init_db(resolved_db)
        conn = get_connection(resolved_db, read_only=read_only)
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    # Warm in-memory 78k-file search accelerator + AST causal index in background on app boot
    if resolved_db.exists():
        def _warm_search_on_boot() -> None:
            try:
                time.sleep(0.05)
                c_w = _open_conn(read_only=True)
                try:
                    preload_search_accelerator(c_w)
                    _get_corpus_ast_causal_index(c_w)
                finally:
                    c_w.close()
            except Exception:
                pass

        threading.Thread(target=_warm_search_on_boot, name="atlas-search-preload", daemon=True).start()

    # 1. GET /api/health
    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        db_exists = resolved_db.exists()
        settings = load_settings()
        w = watcher_box.get("instance")
        watcher_running = bool(w is not None and getattr(w, "is_running", False))

        counts = {
            "workspaces": 0,
            "projects": 0,
            "files": 0,
            "media_assets": 0,
            "ppt_slides": 0,
            "conversations": 0,
            "conversation_anchors": 0,
            "knowledge_edges": 0,
            "hygiene_findings": 0,
            "search_docs": 0,
            "web_apps": 0,
        }
        dual_fts5 = False
        sqlite_vec_ok = False
        last_indexed_at: str | None = None
        status = "ok"

        try:
            conn = _open_conn(read_only=db_exists)
            try:
                diag = check_dual_fts_health(conn)
                dual_fts5 = bool(diag["has_docs_fts_uni"] and diag["has_docs_fts_tri"])
                counts.update(diag["counts"])
                sqlite_vec_ok = try_load_sqlite_vec(conn)
                row_ts = conn.execute(
                    "SELECT MAX(last_indexed_at) AS ts FROM workspaces;"
                ).fetchone()
                if row_ts and row_ts["ts"]:
                    last_indexed_at = str(row_ts["ts"])
                else:
                    wm = conn.execute(
                        "SELECT MAX(updated_at) AS ts FROM index_watermarks WHERE source_key != 'schema_version';"
                    ).fetchone()
                    if wm and wm["ts"]:
                        last_indexed_at = str(wm["ts"])
            finally:
                conn.close()
        except Exception:
            status = "degraded"

        optional_modules = normalize_optional_modules(settings.get("optional_modules"))
        optional_skills = get_optional_skills(settings)
        workspace_groups = get_workspace_groups(settings)
        onboarding_completed = bool(settings.get("onboarding_completed", False))

        return {
            "status": status,
            "version": __version__,
            "schema_version": SCHEMA_VERSION,
            "db_path": str(resolved_db),
            "db_exists": db_exists,
            "watcher_running": watcher_running,
            "onboarding_completed": onboarding_completed,
            "optional_modules": optional_modules,
            "optional_skills": optional_skills,
            "workspace_groups": workspace_groups,
            "capabilities": {
                "dual_fts5": dual_fts5,
                "sqlite_vec": sqlite_vec_ok,
                "fastembed": optional_modules.get("fastembed", False) and (importlib.util.find_spec("fastembed") is not None),
                "rapidocr": importlib.util.find_spec("rapidocr_onnxruntime") is not None,
                "everything_installed": False,
                "everything_bridge_ready": False,
                "soffice_available": optional_modules.get("libreoffice", False) and (detect_soffice_path() is not None),
                "deepseek_configured": optional_modules.get("deepseek", False) and has_deepseek_api_key(),
                "offline_mode": bool(settings.get("offline_mode", False)),
            },
            "counts": counts,
            "last_indexed_at": last_indexed_at,
        }

    # 2. GET /api/overview
    @app.get("/api/overview")
    def api_overview(
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        limit_active: int = Query(8, ge=1, le=50),
        limit_resurf: int = Query(3, ge=1, le=20),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope)

            dom_clauses: list[str] = []
            dom_params: list[Any] = []
            if eff_domain != "all":
                dom_clauses.append("p.domain = ?")
                dom_params.append(eff_domain)
            empty_group = False
            scoped_ws_ids: set[str] | None = None
            scoped_proj_ids: set[str] | None = None
            if group_scope is not None:
                ws_ids, proj_ids = group_scope
                scoped_ws_ids = set(ws_ids)
                scoped_proj_ids = set(proj_ids)
                if not ws_ids and not proj_ids:
                    empty_group = True
                else:
                    gc: list[str] = []
                    if proj_ids:
                        gc.append(f"p.id IN ({','.join('?' for _ in proj_ids)})")
                        dom_params.extend(sorted(proj_ids))
                    if ws_ids:
                        gc.append(f"p.workspace_id IN ({','.join('?' for _ in ws_ids)})")
                        dom_params.extend(sorted(ws_ids))
                    dom_clauses.append(f"({' OR '.join(gc)})")

            dom_where = ("AND " + " AND ".join(dom_clauses)) if dom_clauses else ""

            if empty_group:
                active_radar = []
                resurface_orbit = []
                recent_anchors = []
                recent_canonical_files = []
                pr_cnt = 0
                c_cnt = 0
                a_cnt = 0
            else:
                active_rows = conn.execute(
                    f"""
                    {_PROJECT_SELECT_SQL}
                    WHERE p.status NOT IN ('archived', 'dormant') AND COALESCE(r.is_archived, 0) = 0 {dom_where}
                    ORDER BY p.is_pinned DESC, COALESCE(r.s_main, 0.0) DESC, COALESCE(p.last_activity_at, '') DESC
                    LIMIT ?;
                    """,
                    [*dom_params, int(limit_active)],
                ).fetchall()
                active_radar = [serialize_project(r) for r in active_rows]

                resurf_rows = conn.execute(
                    f"""
                    {_PROJECT_SELECT_SQL}
                    WHERE p.status != 'archived'
                      AND COALESCE(r.is_archived, 0) = 0
                      AND (r.snoozed_until IS NULL OR r.snoozed_until <= ?)
                      AND (COALESCE(r.s_resurf, 0.0) > 0.0 OR p.status = 'dormant')
                      {dom_where}
                    ORDER BY CASE WHEN p.status = 'dormant' THEN 0 ELSE 1 END ASC,
                             COALESCE(r.s_resurf, 0.0) DESC, p.open_loop_score DESC
                    LIMIT ?;
                    """,
                    [utc_now_iso(), *dom_params, int(limit_resurf)],
                ).fetchall()
                resurface_orbit = [serialize_project(r) for r in resurf_rows]
                allowed_peers: set[str] | None = None
                if group_scope is not None or eff_domain != "all":
                    allowed_peers = {
                        str(r[0])
                        for r in conn.execute(
                            f"SELECT p.id FROM projects p WHERE 1=1 {dom_where};",
                            dom_params,
                        ).fetchall()
                    }
                _enrich_overview_projects_visuals_and_resonance(
                    conn,
                    active_radar,
                    resurface_orbit,
                    allowed_peer_pids=allowed_peers,
                )

                anc_clauses: list[str] = []
                anc_params: list[Any] = []
                if eff_domain != "all":
                    anc_clauses.append("a.domain = ?")
                    anc_params.append(eff_domain)
                if group_scope is not None:
                    ws_ids, proj_ids = group_scope
                    if proj_ids:
                        anc_clauses.append(f"a.project_id IN ({','.join('?' for _ in proj_ids)})")
                        anc_params.extend(sorted(proj_ids))
                    else:
                        anc_clauses.append("1=0")
                anc_where = ("AND " + " AND ".join(anc_clauses)) if anc_clauses else ""

                anc_rows = conn.execute(
                    f"""
                    SELECT a.*, c.native_id AS native_conversation_id, c.title AS conversation_title,
                           c.deep_link_uri, p.name AS project_name
                    FROM conversation_anchors a
                    JOIN conversations c ON c.id = a.conversation_id
                    LEFT JOIN projects p ON p.id = a.project_id
                    WHERE a.is_duplicate_branch = 0 {anc_where}
                    ORDER BY a.created_at DESC, a.signal_score DESC
                    LIMIT 10;
                    """,
                    anc_params,
                ).fetchall()
                recent_anchors = [serialize_anchor(r) for r in anc_rows]

                file_grp_sql = ""
                file_grp_params: list[Any] = []
                if group_scope is not None:
                    ws_ids, proj_ids = group_scope
                    fg_parts: list[str] = []
                    if ws_ids:
                        fg_parts.append(f"f.workspace_id IN ({','.join('?' for _ in ws_ids)})")
                        file_grp_params.extend(sorted(ws_ids))
                    if proj_ids:
                        fg_parts.append(f"f.project_id IN ({','.join('?' for _ in proj_ids)})")
                        file_grp_params.extend(sorted(proj_ids))
                    file_grp_sql = f"AND ({' OR '.join(fg_parts)})" if fg_parts else "AND 1=0"

                # Use idx_files_ext_mtime on primary document/code/visualizer extensions for sub-20ms overview load
                cutoff_14d_ns_ov = int((datetime.now(timezone.utc) - timedelta(days=14)).timestamp() * 1e9)
                file_grp_sql_unq = file_grp_sql.replace("f.workspace_id", "workspace_id").replace("f.project_id", "project_id")
                file_rows = conn.execute(
                    f"""
                    SELECT * FROM files INDEXED BY idx_files_ext_mtime
                    WHERE ext IN ('.md','.pdf','.docx','.pptx','.py','.ts','.tsx','.xlsx','.html','.htm','.png')
                      AND +is_excluded = 0
                      AND (
                          (+is_canonical = 1 AND +is_regenerable = 0)
                          OR (ext IN ('.html', '.htm') AND COALESCE(origin, '') = 'simulation' AND COALESCE(adoption_state, '') != 'withdrawn' AND COALESCE(review_state, '') != 'rejected')
                          OR (ext IN ('.png', '.pdf', '.svg') AND COALESCE(origin, '') = 'simulation' AND COALESCE(archetype, '') IN ('plot_figure', 'figure', 'curated_figure') AND mtime_ns >= ? AND COALESCE(adoption_state, '') != 'withdrawn' AND COALESCE(review_state, '') != 'rejected')
                      )
                      AND NOT {_SQL_IS_VENDORED}
                      AND NOT {_SQL_IS_SCRATCH_OR_COPY}
                      AND (? = 'all' OR project_id IN (SELECT id FROM projects WHERE COALESCE(domain, 'research') = ?))
                      {file_grp_sql_unq}
                    ORDER BY mtime_ns DESC
                    LIMIT 12;
                    """,
                    (cutoff_14d_ns_ov, eff_domain, eff_domain, *file_grp_params),
                ).fetchall()
                if not file_rows:
                    file_rows = conn.execute(
                        f"""
                        SELECT f.* FROM files f
                        LEFT JOIN projects p ON p.id = f.project_id
                        WHERE f.is_excluded = 0 AND f.is_canonical = 1 AND f.is_regenerable = 0
                          AND (? = 'all' OR COALESCE(p.domain, 'research') = ?)
                          {file_grp_sql}
                        ORDER BY f.mtime_ns DESC
                        LIMIT 12;
                        """,
                        (eff_domain, eff_domain, *file_grp_params),
                    ).fetchall()
                recent_canonical_files = [serialize_file(r) for r in file_rows]

                pr_cnt = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM projects p WHERE 1=1 {dom_where};",
                        dom_params,
                    ).fetchone()["c"]
                )
                conv_clauses: list[str] = ["1=1"]
                conv_params: list[Any] = []
                if eff_domain != "all":
                    conv_clauses.append("domain = ?")
                    conv_params.append(eff_domain)
                if group_scope is not None:
                    ws_ids, proj_ids = group_scope
                    cc_parts: list[str] = []
                    if proj_ids:
                        cc_parts.append(f"project_id IN ({','.join('?' for _ in proj_ids)})")
                        conv_params.extend(sorted(proj_ids))
                    if ws_ids:
                        cc_parts.append(f"workspace_id IN ({','.join('?' for _ in ws_ids)})")
                        conv_params.extend(sorted(ws_ids))
                    conv_clauses.append(f"({' OR '.join(cc_parts)})" if cc_parts else "1=0")
                c_cnt = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM conversations WHERE {' AND '.join(conv_clauses)};",
                        conv_params,
                    ).fetchone()["c"]
                )
                a_cnt = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM conversation_anchors a WHERE a.is_duplicate_branch = 0 {anc_where};",
                        anc_params,
                    ).fetchone()["c"]
                )

            # Scope hygiene & totals strictly by group_scope when a group is selected
            if group_scope is not None:
                ws_list = sorted(scoped_ws_ids or set())
                proj_list = sorted(scoped_proj_ids or set())
                if ws_list:
                    ph_ws = ",".join("?" for _ in ws_list)
                    hyg_rows = conn.execute(
                        f"""
                        SELECT * FROM hygiene_findings
                        WHERE is_dismissed = 0 AND severity IN ('critical', 'warning')
                          AND workspace_id IN ({ph_ws})
                        ORDER BY CASE severity WHEN 'critical' THEN 0 ELSE 1 END ASC, wasted_bytes DESC
                        LIMIT 8;
                        """,
                        ws_list,
                    ).fetchall()
                    ws_cnt = int(
                        conn.execute(
                            f"SELECT COUNT(*) AS c FROM workspaces WHERE enabled = 1 AND id IN ({ph_ws});",
                            ws_list,
                        ).fetchone()["c"]
                    )
                    ws_agg = conn.execute(
                        f"""
                        SELECT COALESCE(SUM(file_count), 0) AS c, COALESCE(SUM(total_bytes), 0) AS b
                        FROM workspaces
                        WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus') AND id IN ({ph_ws});
                        """,
                        ws_list,
                    ).fetchone()
                    active_files_total = int(ws_agg["c"] or 0)
                    active_bytes_total = int(ws_agg["b"] or 0)
                    if active_files_total == 0:
                        f_agg = conn.execute(
                            f"SELECT COUNT(*) AS c, COALESCE(SUM(size_bytes), 0) AS b FROM files WHERE is_excluded = 0 AND workspace_id IN ({ph_ws});",
                            ws_list,
                        ).fetchone()
                        active_files_total = int(f_agg["c"] or 0)
                        active_bytes_total = int(f_agg["b"] or 0)
                    m_cnt = int(
                        conn.execute(
                            f"SELECT COUNT(*) AS c FROM media_assets WHERE workspace_id IN ({ph_ws});",
                            ws_list,
                        ).fetchone()["c"]
                    )
                    s_cnt = int(
                        conn.execute(
                            f"""
                            SELECT COUNT(*) AS c
                            FROM ppt_slides s
                            JOIN files f ON f.id = s.file_id
                            WHERE f.workspace_id IN ({ph_ws});
                            """,
                            ws_list,
                        ).fetchone()["c"]
                    )
                    h_agg = conn.execute(
                        f"SELECT COUNT(*) AS c, COALESCE(SUM(wasted_bytes), 0) AS b FROM hygiene_findings WHERE is_dismissed = 0 AND workspace_id IN ({ph_ws});",
                        ws_list,
                    ).fetchone()
                else:
                    hyg_rows = []
                    ws_cnt = 0
                    active_files_total = 0
                    active_bytes_total = 0
                    m_cnt = 0
                    s_cnt = 0
                    h_agg = {"c": 0, "b": 0}
                try:
                    raw_guides = list_archive_guides(conn, include_content=False, limit=30)
                    proj_set_g = set(proj_list)
                    archive_guides_items = [
                        g for g in raw_guides if not g.get("project_id") or str(g.get("project_id")) in proj_set_g
                    ][:12]
                except Exception:
                    archive_guides_items = []
            else:
                hyg_rows = conn.execute(
                    """
                    SELECT * FROM hygiene_findings
                    WHERE is_dismissed = 0 AND severity IN ('critical', 'warning')
                    ORDER BY CASE severity WHEN 'critical' THEN 0 ELSE 1 END ASC, wasted_bytes DESC
                    LIMIT 8;
                    """
                ).fetchall()
                ws_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM workspaces WHERE enabled = 1;").fetchone()["c"])
                ws_agg = conn.execute(
                    """
                    SELECT COALESCE(SUM(file_count), 0) AS c, COALESCE(SUM(total_bytes), 0) AS b
                    FROM workspaces
                    WHERE enabled = 1 AND kind IN ('corpus', 'external_corpus');
                    """
                ).fetchone()
                active_files_total = int(ws_agg["c"] or 0)
                active_bytes_total = int(ws_agg["b"] or 0)
                if active_files_total == 0:
                    f_agg = conn.execute(
                        "SELECT COUNT(*) AS c, COALESCE(SUM(size_bytes), 0) AS b FROM files WHERE is_excluded = 0;"
                    ).fetchone()
                    active_files_total = int(f_agg["c"] or 0)
                    active_bytes_total = int(f_agg["b"] or 0)
                m_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM media_assets;").fetchone()["c"])
                s_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM ppt_slides;").fetchone()["c"])
                h_agg = conn.execute(
                    "SELECT COUNT(*) AS c, COALESCE(SUM(wasted_bytes), 0) AS b FROM hygiene_findings WHERE is_dismissed = 0;"
                ).fetchone()
                try:
                    archive_guides_items = list_archive_guides(conn, include_content=False, limit=12)
                except Exception:
                    archive_guides_items = []
            critical_hygiene = [serialize_hygiene(r) for r in hyg_rows]

            return {
                "generated_at": utc_now_iso(),
                "totals": {
                    "workspaces": ws_cnt,
                    "projects": pr_cnt,
                    "active_files": active_files_total,
                    "active_size_bytes": active_bytes_total,
                    "media_assets": m_cnt,
                    "ppt_slides": s_cnt,
                    "conversations": c_cnt,
                    "anchors": a_cnt,
                    "hygiene_warnings": int(h_agg["c"] or 0),
                    "reclaimable_bytes": int(h_agg["b"] or 0),
                    "archive_guides": len(archive_guides_items),
                },
                "active_radar": active_radar,
                "resurface_orbit": resurface_orbit,
                "recent_anchors": recent_anchors,
                "recent_canonical_files": recent_canonical_files,
                "critical_hygiene": critical_hygiene,
                "archive_guides": archive_guides_items,
            }
        finally:
            conn.close()

    # 3. GET /api/projects
    @app.get("/api/projects")
    def api_projects(
        workspace_id: str | None = Query(None),
        status: str | None = Query(None),
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        parent_id: str | None = Query(None),
        sort: str = Query("s_main"),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            return query_projects(
                conn,
                workspace_id=workspace_id,
                status=status,
                domain=domain,
                group_id=group_id,
                parent_id=parent_id,
                sort=sort,
            )
        finally:
            conn.close()

    # 4. GET /api/projects/{project_id}
    @app.get("/api/projects/{project_id}")
    def api_project_detail(
        project_id: str,
        include_scratch: bool = Query(False),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_project_detail(conn, project_id, include_scratch=include_scratch)
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            return res
        finally:
            conn.close()

    # 5. POST /api/projects/{project_id}/action (O(1) <15ms single-project update)
    @app.post("/api/projects/{project_id}/action")
    def api_project_action(project_id: str, req: ProjectActionRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            exists = conn.execute("SELECT 1 FROM projects WHERE id = ?;", (project_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            invalidate_all_caches()
            return _fallback_apply_project_action(
                conn,
                project_id,
                req.action,
                snooze_days=req.snooze_days,
                deadline_at=req.deadline_at,
            )
        finally:
            conn.close()

    # 4b. GET /api/projects/{project_id}/files (independent paginated tabs: adopted | raw_data | ai_draft | historical | all)
    @app.get("/api/projects/{project_id}/files")
    def api_project_files(
        project_id: str,
        tab: Literal["adopted", "raw_data", "ai_draft", "historical", "all"] = Query("adopted"),
        subproject_id: str | None = Query(None),
        limit: int = Query(40, ge=1, le=200),
        offset: int = Query(0, ge=0),
        highlight_file_id: str | None = Query(None),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_project_files(
                conn,
                project_id,
                tab=tab,
                subproject_id=subproject_id,
                limit=limit,
                offset=offset,
                highlight_file_id=highlight_file_id,
            )
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            return res
        finally:
            conn.close()

    # 4b-2. GET /api/projects/{project_id}/structure & /spatial-chain
    @app.get("/api/projects/{project_id}/structure")
    @app.get("/api/projects/{project_id}/spatial-chain")
    def api_project_structure(
        project_id: str,
        target_file_id: str | None = Query(None),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_project_structure(conn, project_id, target_file_id=target_file_id)
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            return res
        finally:
            conn.close()

    # 4b-2a. Human-AI Collaborative Project Semantic Entries (`project_entries`)
    @app.get("/api/projects/{project_id}/entries/agent-prompt")
    def api_project_entries_agent_prompt(project_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = generate_entries_agent_prompt(conn, project_id)
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            return res
        finally:
            conn.close()

    @app.post("/api/projects/{project_id}/entries/merge")
    def api_project_entries_merge(
        project_id: str,
        req: ProjectEntryMergeRequest,
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = merge_project_entries(
                conn,
                project_id,
                source_entry_ids=req.source_entry_ids,
                target_entry_id=req.target_entry_id,
                title=req.title,
                summary=req.summary,
                origin=req.origin,
            )
            invalidate_all_caches()
            return res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.get("/api/projects/{project_id}/entries")
    def api_project_entries_list(
        project_id: str,
        include_archived: bool = Query(True),
        include_process: bool = Query(False),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_project_entries(
                conn,
                project_id,
                include_archived=include_archived,
                include_process=include_process,
            )
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
            return res
        finally:
            conn.close()

    @app.post("/api/projects/{project_id}/entries")
    def api_project_entries_upsert(
        project_id: str,
        req: ProjectEntryUpsertRequest,
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = upsert_project_entry(
                conn,
                project_id,
                title=req.title,
                entry_key=req.entry_key,
                summary=req.summary,
                kind=req.kind,
                file_ids=req.file_ids,
                session_ids=req.session_ids,
                excluded_file_ids=req.excluded_file_ids,
                human_note=req.human_note,
                is_pinned=req.is_pinned,
                is_verified=req.is_verified,
                is_archived=req.is_archived,
                representative_file_id=req.representative_file_id,
                sort_order=req.sort_order,
                origin=req.origin,
                force=req.force,
            )
            invalidate_all_caches()
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.patch("/api/projects/{project_id}/entries/{entry_id}")
    def api_project_entries_patch(
        project_id: str,
        entry_id: str,
        req: ProjectEntryPatchRequest,
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = patch_project_entry(
                conn,
                project_id,
                entry_id,
                title=req.title,
                summary=req.summary,
                human_note=req.human_note,
                kind=req.kind,
                is_pinned=req.is_pinned,
                is_verified=req.is_verified,
                is_archived=req.is_archived,
                representative_file_id=req.representative_file_id,
                add_file_ids=req.add_file_ids,
                remove_file_ids=req.remove_file_ids,
                add_session_ids=req.add_session_ids,
                remove_session_ids=req.remove_session_ids,
                sort_order=req.sort_order,
                origin=req.origin,
                force=req.force,
            )
            invalidate_all_caches()
            return res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/projects/{project_id}/entries/{entry_id}/reset")
    def api_project_entries_reset(
        project_id: str,
        entry_id: str,
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = reset_project_entry(conn, project_id, entry_id)
            invalidate_all_caches()
            return res
        finally:
            conn.close()

    # 4b-2b. GET /api/projects/{project_id}/latest-sessions (R35: latest Antigravity & Codex sessions for 1-click Quote Jump)
    @app.get("/api/projects/{project_id}/latest-sessions")
    def api_project_latest_sessions(project_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            return resolve_latest_project_sessions(conn, project_id)
        finally:
            conn.close()

    # 4b-3. GET /api/files/peek-by-path (Must be registered BEFORE /api/files/{file_id}!)
    @app.get("/api/files/peek-by-path")
    def api_file_peek_by_path(
        rel_path: str | None = Query(None),
        abs_path: str | None = Query(None),
        q: str | None = Query(None),
    ) -> dict[str, Any]:
        if not (rel_path and rel_path.strip()) and not (abs_path and abs_path.strip()):
            raise HTTPException(status_code=400, detail="Provide `rel_path` or `abs_path`.")
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_file_peek_by_path(conn, rel_path=rel_path, abs_path=abs_path, q=q)
            if res is None:
                raise HTTPException(status_code=404, detail=f"File not found for path: {rel_path or abs_path}")
            return res
        finally:
            conn.close()

    # 4c-0. GET /api/files/{file_id}/thumb (+ alias /api/thumb/file/{file_id})
    @app.get("/api/files/{file_id}/thumb")
    @app.get("/api/thumb/file/{file_id}")
    def api_file_thumb(
        file_id: str,
        w: int = Query(480, ge=64, le=2400),
        page: int = Query(1, ge=1, le=2000),
        max_px: int | None = Query(None, ge=64, le=2400),
    ) -> FileResponse:
        eff_w = int(max_px) if max_px is not None else int(w)
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            thumb_path = ensure_universal_file_thumb(conn, file_id, width=eff_w, page=page)
            if thumb_path is None or not thumb_path.exists():
                raise HTTPException(status_code=404, detail=f"Thumbnail unavailable for file: {file_id}")
            media_type = "image/webp" if thumb_path.suffix.lower() == ".webp" else "image/jpeg"
            return FileResponse(
                str(thumb_path),
                media_type=media_type,
                headers={"Cache-Control": "public, max-age=120, must-revalidate"},
            )
        finally:
            conn.close()

    # 4c-0b. GET /api/files/{file_id}/raw (Lossless native web image serving for high-res Lightbox preview!)
    _RAW_IMAGE_MIME: dict[str, str] = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".svg": "image/svg+xml",
    }

    @app.get("/api/files/{file_id}/raw")
    def api_file_raw_image(file_id: str) -> FileResponse:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            row = conn.execute(
                "SELECT id, abs_path, rel_path, ext, size_bytes, is_excluded FROM files WHERE id = ?;",
                (file_id,),
            ).fetchone()
            if row is None:
                m_alt = conn.execute(
                    "SELECT file_id FROM media_assets WHERE id = ? LIMIT 1;",
                    (file_id,),
                ).fetchone()
                if m_alt is not None:
                    row = conn.execute(
                        "SELECT id, abs_path, rel_path, ext, size_bytes, is_excluded FROM files WHERE id = ?;",
                        (str(m_alt["file_id"]),),
                    ).fetchone()
            if row is None or int(row["is_excluded"] or 0) == 1:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            rel_p = str(row["rel_path"] or "")
            if is_privacy_excluded(rel_p)[0]:
                raise HTTPException(status_code=403, detail="File excluded by privacy policy.")
            abs_p = Path(str(row["abs_path"] or ""))
            ext_l = (str(row["ext"] or "") or abs_p.suffix).lower()
            if ext_l and not ext_l.startswith("."):
                ext_l = f".{ext_l}"
            mime = _RAW_IMAGE_MIME.get(ext_l)
            if mime is None:
                raise HTTPException(status_code=415, detail=f"Unsupported raw image extension: {ext_l}")
            if not abs_p.exists() or not abs_p.is_file():
                raise HTTPException(status_code=404, detail="Image file missing on disk.")
            if abs_p.stat().st_size > 25 * 1024 * 1024:
                thumb_path = ensure_universal_file_thumb(conn, str(row["id"]), width=2400, page=1)
                if thumb_path is None or not thumb_path.exists():
                    raise HTTPException(status_code=413, detail="Image exceeds direct raw limit.")
                return FileResponse(
                    str(thumb_path),
                    media_type="image/webp",
                    headers={"Cache-Control": "public, max-age=300, must-revalidate"},
                )
            return FileResponse(
                str(abs_p),
                media_type=mime,
                headers={"Cache-Control": "public, max-age=300, must-revalidate"},
            )
        finally:
            conn.close()

    # 4c-0c. GET /api/files/{file_id}/html + /ws-asset/{rel_path:path}
    # (Strictly read-only workspace-confined HTML & relative-asset serving for UniversalFilePeek live iframe!)
    _HTML_WS_ASSET_EXTS: dict[str, str] = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".cjs": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".tsv": "text/tab-separated-values; charset=utf-8",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
        ".eot": "application/vnd.ms-fontobject",
        ".map": "application/json",
        ".pdf": "application/pdf",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
    }

    @app.get("/api/files/{file_id}/html")
    def api_file_html_readonly(file_id: str) -> Response:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            row = conn.execute(
                "SELECT id, workspace_id, abs_path, rel_path, ext, size_bytes, is_excluded FROM files WHERE id = ?;",
                (file_id,),
            ).fetchone()
            if row is None or int(row["is_excluded"] or 0) == 1:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            rel_p = str(row["rel_path"] or "")
            if is_privacy_excluded(rel_p)[0]:
                raise HTTPException(status_code=403, detail="File excluded by privacy policy.")
            abs_p = Path(strip_win_extended_prefix(str(row["abs_path"] or "")))
            ext_l = (str(row["ext"] or "") or abs_p.suffix).lower()
            if ext_l not in (".html", ".htm"):
                raise HTTPException(status_code=415, detail=f"Not an HTML document: {ext_l}")
            if not abs_p.exists() or not abs_p.is_file():
                raise HTTPException(status_code=404, detail="HTML file missing on disk.")
            if abs_p.stat().st_size > 30 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="HTML file exceeds preview size limit.")
            html_text = abs_p.read_text(encoding="utf-8", errors="replace")

            # Inject `<base href="/api/files/{file_id}/ws-asset/{parent_dir}/">` if absent so relative assets
            # (`./assets/*`, `../comparison_plots/*.png`, `../../figures/*.png`) resolve cleanly inside workspace_root!
            if not re.search(r"<base\b", html_text, re.IGNORECASE):
                norm_rel = rel_p.replace("\\", "/").strip("/")
                parent_rel = norm_rel.rsplit("/", 1)[0] if "/" in norm_rel else ""
                enc_fid = _url_quote(file_id, safe="")
                if parent_rel:
                    enc_parent = "/".join(_url_quote(seg, safe="") for seg in parent_rel.split("/") if seg)
                    base_href = f"/api/files/{enc_fid}/ws-asset/{enc_parent}/"
                else:
                    base_href = f"/api/files/{enc_fid}/ws-asset/"
                base_tag = f'<base href="{base_href}">'
                if re.search(r"<head\b[^>]*>", html_text, re.IGNORECASE):
                    html_text = re.sub(
                        r"(<head\b[^>]*>)",
                        lambda m: f"{m.group(1)}\n{base_tag}",
                        html_text,
                        count=1,
                        flags=re.IGNORECASE,
                    )
                elif re.search(r"<html\b[^>]*>", html_text, re.IGNORECASE):
                    html_text = re.sub(
                        r"(<html\b[^>]*>)",
                        lambda m: f"{m.group(1)}\n<head>{base_tag}</head>",
                        html_text,
                        count=1,
                        flags=re.IGNORECASE,
                    )
                else:
                    html_text = f"{base_tag}\n{html_text}"

            return HTMLResponse(
                content=html_text,
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "frame-ancestors 'self'",
                    "Cache-Control": "public, max-age=120",
                },
            )
        finally:
            conn.close()

    @app.get("/api/files/{file_id}/ws-asset/{rel_path:path}")
    def api_file_html_ws_asset(file_id: str, rel_path: str) -> Response:
        if not rel_path or "\x00" in rel_path:
            raise HTTPException(status_code=400, detail="Invalid asset path.")
        decoded_rel = _url_unquote(rel_path).replace("\\", "/")
        if "\x00" in decoded_rel or ":" in decoded_rel:
            raise HTTPException(status_code=403, detail="Invalid asset path.")
        raw_parts = [p for p in decoded_rel.split("/") if p not in ("", ".")]
        if not raw_parts or any(p == ".." for p in raw_parts):
            raise HTTPException(status_code=403, detail="Path traversal is not permitted.")

        conn = _open_conn(read_only=resolved_db.exists())
        try:
            row = conn.execute(
                """
                SELECT f.id, f.workspace_id, f.abs_path, f.rel_path, f.ext, f.is_excluded,
                       w.root_path AS ws_root_path
                FROM files f
                LEFT JOIN workspaces w ON w.id = f.workspace_id
                WHERE f.id = ?;
                """,
                (file_id,),
            ).fetchone()
            if row is None or int(row["is_excluded"] or 0) == 1:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            owner_rel = str(row["rel_path"] or "")
            if is_privacy_excluded(owner_rel)[0]:
                raise HTTPException(status_code=403, detail="File excluded by privacy policy.")
            owner_abs = Path(strip_win_extended_prefix(str(row["abs_path"] or "")))
            owner_ext = (str(row["ext"] or "") or owner_abs.suffix).lower()
            if owner_ext not in (".html", ".htm"):
                raise HTTPException(status_code=415, detail="Parent file is not an HTML document.")

            ws_root_raw = str(row["ws_root_path"] or "").strip()
            if ws_root_raw:
                ws_root = Path(strip_win_extended_prefix(ws_root_raw)).resolve(strict=False)
            else:
                ws_root = owner_abs.parent.resolve(strict=False)
        finally:
            conn.close()

        candidate = (ws_root.joinpath(*raw_parts)).resolve(strict=False)
        try:
            confined_rel = candidate.relative_to(ws_root).as_posix()
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="Asset path escapes workspace boundary.") from exc

        if is_privacy_excluded(confined_rel)[0]:
            raise HTTPException(status_code=403, detail="Asset excluded by privacy policy.")

        ext_l = candidate.suffix.lower()
        mime = _HTML_WS_ASSET_EXTS.get(ext_l)
        if mime is None:
            raise HTTPException(status_code=403, detail=f"Unsupported static asset type: {ext_l}")
        if not candidate.exists() or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Workspace asset not found.")
        if candidate.stat().st_size > 50 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Workspace asset exceeds preview limit.")

        return FileResponse(
            str(candidate),
            media_type=mime or (mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"),
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "public, max-age=300",
            },
        )

    # 4c-1. GET /api/files/{file_id}/peek (Zero-lag <15ms hover peek with preview, vernacular summary & match_locations)
    @app.get("/api/files/{file_id}/peek")
    def api_file_peek(
        file_id: str,
        q: str | None = Query(None),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_file_peek(conn, file_id, q=q)
            if res is None:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            return res
        finally:
            conn.close()

    # 4c-2. GET /api/files/{file_id}/structure (Auto-resolve file's project/umbrella structure with target_locator)
    @app.get("/api/files/{file_id}/structure")
    def api_file_structure(
        file_id: str,
        umbrella: bool = Query(True),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_file_structure(conn, file_id, use_umbrella=umbrella)
            if res is None:
                raise HTTPException(status_code=404, detail=f"Structure unavailable for file: {file_id}")
            return res
        finally:
            conn.close()

    # 4c. GET /api/files/{file_id} (exact single-file record with 4-dim status + decision note)
    @app.get("/api/files/{file_id}")
    def api_file_detail(file_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_file_detail(conn, file_id)
            if res is None:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            return res
        finally:
            conn.close()

    # 4d. POST /api/files/{file_id}/decision (persist or reset user review/adoption decision + sync search_docs)
    @app.post("/api/files/{file_id}/decision")
    def api_file_decision(file_id: str, req: FileDecisionRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = record_file_decision(
                conn,
                file_id,
                review_state=req.review_state,
                adoption_state=req.adoption_state,
                decision_scope=req.decision_scope,
                note=req.note,
                reset=req.reset,
            )
            invalidate_all_caches()
            if res is None:
                raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
            return res
        finally:
            conn.close()

    # 5b. POST /api/attention (log attention feedback into attention_events without mutating last_activity_at!)
    @app.post("/api/attention")
    def api_attention(req: AttentionEventRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = record_attention_event(
                conn,
                project_id=req.project_id,
                event_type=req.event_type,
                recommendation_id=req.recommendation_id,
                source=req.source,
                outcome=req.outcome,
                detail=req.detail,
                snooze_days=req.snooze_days,
            )
            if res is None:
                raise HTTPException(status_code=404, detail=f"Project not found: {req.project_id}")
            return res
        finally:
            conn.close()

    # 6. GET /api/folders/tree (+ alias /api/folder-tree)
    @app.get("/api/folders/tree")
    @app.get("/api/folder-tree")
    def api_folders_tree(
        workspace_id: str | None = Query(None),
        path: str = Query(""),
        depth: int = Query(2, ge=1, le=4),
        include_excluded: bool = Query(False),
        files_offset: int = Query(0, ge=0),
        files_limit: int = Query(300, ge=1, le=1000),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            eff_ws = _resolve_active_corpus_workspace_id(conn, workspace_id)
            return query_folder_tree(
                conn,
                workspace_id=eff_ws,
                path=path,
                depth=depth,
                include_excluded=include_excluded,
                files_offset=files_offset,
                files_limit=files_limit,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    # 7. GET /api/folders/footprint
    @app.get("/api/folders/footprint")
    def api_folders_footprint(
        workspace_id: str | None = Query(None),
        max_depth: int = Query(3, ge=1, le=5),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            eff_ws = _resolve_active_corpus_workspace_id(conn, workspace_id)
            return query_folder_footprint(conn, workspace_id=eff_ws, max_depth=max_depth)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    # 8. GET /api/graph
    @app.get("/api/graph")
    def api_graph(
        project_id: str | None = Query(None),
        hops: int = Query(1, ge=1, le=3),
        include_files: bool = Query(False),
        include_sessions: bool = Query(True),
        include_concepts: bool = Query(False),
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        limit_nodes: int = Query(120, ge=5, le=400),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            return query_constellation_graph(
                conn,
                project_id=project_id,
                hops=hops,
                include_files=include_files,
                include_sessions=include_sessions,
                include_concepts=include_concepts,
                domain=domain,
                group_id=group_id,
                limit_nodes=limit_nodes,
            )
        finally:
            conn.close()

    # 9. GET /api/search
    @app.get("/api/search")
    def api_search(
        q: str = Query(..., min_length=1),
        mode: Literal["local", "deepseek"] = Query("local"),
        modality: str = Query("all"),
        project_id: str | None = Query(None),
        workspace_id: str | None = Query(None),
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        limit: int = Query(20, ge=1, le=100),
        everything: bool = Query(False),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            eff_ws = workspace_id
            scoped_ws_ids: set[str] | None = None
            scoped_proj_ids: set[str] | None = None
            if group_scope is not None:
                ws_ids, proj_ids = group_scope
                scoped_ws_ids = set(ws_ids)
                scoped_proj_ids = set(proj_ids)
                if not ws_ids and not proj_ids:
                    return {
                        "query": q,
                        "mode": mode,
                        "modality": modality,
                        "stage1_ms": 0.0,
                        "stage2_ms": None,
                        "total_hits": 0,
                        "channels_used": [],
                        "vector_status": get_vector_status(conn),
                        "hits": [],
                        "project_network": {"projects": [], "edges": [], "causal_edges": []},
                        "deepseek": None,
                        "everything_hits": [],
                    }

            res = unified_search(
                conn,
                q,
                mode=mode,
                modality=modality,
                project_id=project_id,
                workspace_id=eff_ws,
                workspace_ids=scoped_ws_ids,
                project_ids=scoped_proj_ids,
                domain=eff_domain,
                limit=limit,
                everything=False,
            )
            if group_scope is not None:
                ws_ids, proj_ids = group_scope
                filtered_hits = [
                    h
                    for h in (res.get("hits") or [])
                    if (h.get("workspace_id") in ws_ids) or (h.get("project_id") in proj_ids)
                ]
                res["hits"] = filtered_hits[: int(limit)]
                res["total_hits"] = len(filtered_hits)
                pnet = res.get("project_network")
                if isinstance(pnet, dict):
                    kept_projs = [
                        p for p in (pnet.get("projects") or []) if str(p.get("project_id") or p.get("id") or "") in proj_ids
                    ]
                    kept_pids = {str(p.get("project_id") or p.get("id") or "") for p in kept_projs}
                    pnet["projects"] = kept_projs
                    pnet["edges"] = [
                        e
                        for e in (pnet.get("edges") or [])
                        if str(e.get("source") or e.get("source_id") or "") in kept_pids
                        and str(e.get("target") or e.get("target_id") or "") in kept_pids
                    ]
            _attach_causal_edges_to_project_network(conn, res.get("project_network"), res.get("hits") or [])
            if group_scope is not None and isinstance(res.get("project_network"), dict):
                _, proj_ids = group_scope
                c_edges = res["project_network"].get("causal_edges") or []
                res["project_network"]["causal_edges"] = [
                    ce
                    for ce in c_edges
                    if (not ce.get("source_project_id") or str(ce.get("source_project_id")) in proj_ids)
                    and (not ce.get("target_project_id") or str(ce.get("target_project_id")) in proj_ids)
                ]
            return res
        finally:
            conn.close()

    # 10. GET /api/media
    @app.get("/api/media")
    def api_media(
        q: str | None = Query(None),
        modality: str = Query("all"),
        project_id: str | None = Query(None),
        workspace_id: str | None = Query(None),
        group_id: str | None = Query(None),
        domain: str | None = Query(None),
        has_caption: bool | None = Query(None),
        limit: int = Query(40, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            ws_ids, proj_ids = group_scope if group_scope is not None else (None, None)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            return query_media_list(
                conn,
                q=q,
                modality=modality,
                project_id=project_id,
                workspace_id=workspace_id,
                workspace_ids=ws_ids,
                project_ids=proj_ids,
                domain=eff_domain,
                has_caption=has_caption,
                limit=limit,
                offset=offset,
            )
        finally:
            conn.close()

    # 10a. GET /api/media/organic (4-Axis Organic Scientific Microscopy FOV Engine — registered BEFORE /{media_id}/thumb!)
    @app.get("/api/media/organic")
    def api_media_organic(
        project_id: str | None = Query(None),
        include_children: bool = Query(True),
        workspace_id: str | None = Query(None),
        group_id: str | None = Query(None),
        domain: str | None = Query(None),
        q: str | None = Query(None),
        signal: str = Query("all"),
        modality: str = Query("all"),
        has_caption: bool = Query(False),
        limit_fovs: int = Query(90, ge=1, le=300),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            ws_ids, proj_ids = group_scope if group_scope is not None else (None, None)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            return build_organic_media_view(
                conn,
                project_id=project_id,
                include_children=include_children,
                workspace_id=workspace_id,
                workspace_ids=ws_ids,
                project_ids=proj_ids,
                domain=eff_domain,
                q=q,
                signal=signal,
                modality=modality,
                has_caption=has_caption,
                limit_fovs=limit_fovs,
                offset=offset,
            )
        finally:
            conn.close()

    # 10b. GET /api/media/{media_id} (exact single-media record + multi-candidate occurrences[]; AFTER /media/organic!)
    @app.get("/api/media/{media_id}")
    def api_media_detail(media_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_media_detail(conn, media_id)
            if res is None:
                raise HTTPException(status_code=404, detail=f"Media asset not found: {media_id}")
            return res
        finally:
            conn.close()

    # 11. GET /api/media/{media_id}/thumb
    @app.get("/api/media/{media_id}/thumb")
    def api_media_thumb(media_id: str, max_px: int = Query(384, ge=64, le=1024)) -> FileResponse:
        conn = _open_conn(read_only=False)
        try:
            thumb_path = ensure_thumbnail(conn, media_id, max_px=max_px)
            if thumb_path is None or not thumb_path.exists():
                raise HTTPException(status_code=404, detail=f"Thumbnail unavailable for media: {media_id}")
            media_type = "image/webp" if thumb_path.suffix.lower() == ".webp" else "image/jpeg"
            return FileResponse(
                str(thumb_path),
                media_type=media_type,
                headers={"Cache-Control": "public, max-age=86400"},
            )
        finally:
            conn.close()

    # 12a. GET /api/slides/organic (Deduplicated Organic PPTX Decks + Version Families — registered BEFORE /{file_id}!)
    @app.get("/api/slides/organic")
    def api_slides_organic(
        project_id: str | None = Query(None),
        include_children: bool = Query(True),
        workspace_id: str | None = Query(None),
        group_id: str | None = Query(None),
        domain: str | None = Query(None),
        q: str | None = Query(None),
        include_scratch: bool = Query(False),
        limit: int = Query(60, ge=1, le=200),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            ws_ids, proj_ids = group_scope if group_scope is not None else (None, None)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            return query_organic_slides(
                conn,
                project_id=project_id,
                include_children=include_children,
                workspace_id=workspace_id,
                workspace_ids=ws_ids,
                project_ids=proj_ids,
                domain=eff_domain,
                q=q,
                include_scratch=include_scratch,
                limit=limit,
            )
        finally:
            conn.close()

    # 12b. GET /api/slides/{file_id}/{slide_no}/thumb (Pre-rendered / Fast-Tier 16:9 WebP slide page thumb + cross-ID fallback)
    @app.get("/api/slides/{file_id}/{slide_no}/thumb")
    def api_slide_page_thumb(file_id: str, slide_no: int) -> FileResponse:
        if slide_no < 1:
            raise HTTPException(status_code=404, detail="Invalid slide number.")
        eff_fid = file_id.split(":", 1)[0].strip()
        eff_sno = slide_no
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            thumb_path = ensure_slide_page_thumb(conn, eff_fid, eff_sno)
            if thumb_path is None or not thumb_path.exists():
                # Cross-resolve if caller passed a `ppt_slides.id` or `.ppt` file_id!
                s_alt = conn.execute("SELECT file_id, slide_no FROM ppt_slides WHERE id = ? LIMIT 1;", (eff_fid,)).fetchone()
                if s_alt is not None:
                    eff_fid = str(s_alt["file_id"])
                    if eff_sno == 1 and s_alt["slide_no"] is not None:
                        eff_sno = int(s_alt["slide_no"])
                    thumb_path = ensure_slide_page_thumb(conn, eff_fid, eff_sno)
            if thumb_path is None or not thumb_path.exists():
                thumb_path = ensure_universal_file_thumb(conn, eff_fid, width=360, page=eff_sno)
            if thumb_path is None or not thumb_path.exists():
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide thumbnail unavailable for {file_id} slide {slide_no}",
                )
            return FileResponse(
                str(thumb_path),
                media_type="image/webp",
                headers={"Cache-Control": "public, max-age=120, must-revalidate"},
            )
        finally:
            conn.close()

    # 12. GET /api/slides/{file_id}
    @app.get("/api/slides/{file_id}")
    def api_slides(file_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            frow = conn.execute("SELECT * FROM files WHERE id = ? AND is_excluded = 0;", (file_id,)).fetchone()
            if frow is None:
                raise HTTPException(status_code=404, detail=f"Presentation file not found: {file_id}")
            excluded, _ = is_privacy_excluded(str(frow["rel_path"] or ""))
            if excluded:
                raise HTTPException(status_code=403, detail="Presentation file is privacy-excluded.")
            file_rec = serialize_file(frow)
            abs_p = Path(str(frow["abs_path"]))

            srows = conn.execute(
                "SELECT * FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;",
                (file_id,),
            ).fetchall()

            extracted_fallback: list[dict[str, Any]] = []
            # Lazy on-the-fly extraction if PPTX exists on disk and has 0 indexed slides
            if not srows and str(frow["ext"]).lower() == ".pptx" and abs_p.exists():
                extracted_fallback = extract_pptx_slides(
                    abs_p,
                    file_id=file_id,
                    project_id=frow["project_id"],
                    compute_media_hashes=False,
                    rel_path=str(frow["rel_path"]),
                )
                if extracted_fallback:
                    now = utc_now_iso()
                    try:
                        for sl in extracted_fallback:
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO ppt_slides (
                                    id, file_id, project_id, slide_no, title, body_text,
                                    speaker_notes, tables_text, embedded_media_hashes_json,
                                    thumb_rel_path, indexed_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?);
                                """,
                                (
                                    sl["id"],
                                    file_id,
                                    frow["project_id"],
                                    int(sl["slide_no"]),
                                    sl["title"],
                                    sl["body_text"],
                                    sl["speaker_notes"],
                                    sl["tables_text"],
                                    json.dumps(sl["embedded_media_hashes"], ensure_ascii=False),
                                    now,
                                ),
                            )
                        conn.commit()
                        srows = conn.execute(
                            "SELECT * FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;",
                            (file_id,),
                        ).fetchall()
                    except Exception:
                        srows = []

            # Fast ZIP-only embedded image map for every slide (zero python-pptx overhead!)
            img_entries_map = (
                list_pptx_slide_image_entries(abs_p, rel_path=str(frow["rel_path"]))
                if str(frow["ext"]).lower() == ".pptx" and abs_p.exists()
                else {}
            )

            file_rev = _make_file_revision(frow["size_bytes"], frow["mtime_ns"], _rget(frow, "source_revision"))
            slides: list[dict[str, Any]] = []
            source_iter = [dict(r) for r in srows] if srows else extracted_fallback
            for r in source_iter:
                sno = int(r["slide_no"])
                body_c = clean_text(str(r.get("body_text") or ""), 8000)
                notes_c = clean_text(str(r.get("speaker_notes") or ""), 4000)
                tables_c = clean_text(str(r.get("tables_text") or ""), 4000)
                title_c = clean_inline_text(str(r.get("title") or ""), 260)
                if (not title_c or re.match(r"^\d{1,3}$", title_c)) and body_c:
                    for ln in body_c.splitlines():
                        cand = clean_inline_text(ln, 140)
                        if 2 <= len(cand) <= 140 and not re.match(r"^\d{1,3}$", cand):
                            title_c = cand
                            break
                if re.match(r"^\d{1,3}$", title_c):
                    title_c = f"Slide {sno}"

                slide_imgs = img_entries_map.get(sno) or []
                embed_urls = [f"/api/slides/{file_id}/{sno}/image/{i}" for i in range(len(slide_imgs))]
                stored_cnt = (
                    len(_jloads(r.get("embedded_media_hashes_json"), []))
                    if "embedded_media_hashes_json" in r
                    else len(r.get("embedded_media_hashes") or [])
                )
                pqual = get_slide_preview_quality(
                    file_id,
                    sno,
                    file_rev,
                    db_quality=str(r.get("preview_quality") or "") or None,
                    abs_path=abs_p,
                )
                slides.append(
                    {
                        "id": str(r["id"]),
                        "file_id": file_id,
                        "project_id": str(r["project_id"]) if r.get("project_id") else None,
                        "slide_no": sno,
                        "title": title_c,
                        "body_text": body_c,
                        "speaker_notes": notes_c,
                        "tables_text": tables_c,
                        "embedded_media_count": max(stored_cnt, len(embed_urls)),
                        "embedded_image_urls": embed_urls,
                        "thumb_url": f"/api/slides/{file_id}/{sno}/thumb",
                        "source_revision": str(r.get("source_revision") or file_rev),
                        "preview_quality": pqual,
                    }
                )
            return {
                "file": file_rec,
                "total_slides": len(slides),
                "slides": slides,
            }
        finally:
            conn.close()

    # 12b. GET /api/slides/{file_id}/{slide_no}/image/{idx}
    @app.get("/api/slides/{file_id}/{slide_no}/image/{idx}")
    def api_slide_embedded_image(
        file_id: str,
        slide_no: int,
        idx: int,
    ) -> FileResponse:
        if slide_no < 1 or idx < 0:
            raise HTTPException(status_code=404, detail="Invalid slide image coordinates.")
        conn = _open_conn(read_only=True)
        try:
            frow = conn.execute(
                "SELECT abs_path, rel_path, ext, is_excluded FROM files WHERE id = ?;",
                (file_id,),
            ).fetchone()
        finally:
            conn.close()

        if frow is None or int(frow["is_excluded"] or 0) == 1:
            raise HTTPException(status_code=404, detail=f"Presentation file not found: {file_id}")
        rel_p = str(frow["rel_path"] or "")
        excluded, _ = is_privacy_excluded(rel_p)
        if excluded:
            raise HTTPException(status_code=403, detail="Presentation file is privacy-excluded.")

        abs_p = Path(str(frow["abs_path"]))
        if str(frow["ext"]).lower() != ".pptx" or not abs_p.exists():
            raise HTTPException(status_code=404, detail="PPTX file unavailable on disk.")

        img_path = ensure_slide_embedded_image(abs_p, file_id, slide_no, idx, rel_path=rel_p)
        if img_path is None or not img_path.exists():
            # Graceful fallback to full 16:9 slide WebP preview when embedded image is EMF/TIFF or out-of-range!
            conn_fb = _open_conn(read_only=True)
            try:
                img_path = ensure_slide_page_thumb(conn_fb, file_id, slide_no)
            finally:
                conn_fb.close()
        if img_path is None or not img_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Embedded image {idx} not found on slide {slide_no} of {file_id}",
            )
        media_type = "image/webp" if img_path.suffix.lower() == ".webp" else "image/png"
        return FileResponse(
            str(img_path),
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # 13. GET /api/sessions
    @app.get("/api/sessions")
    def api_sessions(
        agent: str = Query("all"),
        project_id: str | None = Query(None),
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        q: str | None = Query(None),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            where: list[str] = ["1=1"]
            params: list[Any] = []
            if agent and agent.lower() != "all":
                where.append("c.agent = ?")
                params.append(agent.lower())
            if project_id:
                where.append("c.project_id = ?")
                params.append(project_id)
            if eff_domain != "all":
                where.append("c.domain = ?")
                params.append(eff_domain)
            if group_scope is not None:
                ws_ids, proj_ids = group_scope
                g_parts: list[str] = []
                if proj_ids:
                    g_parts.append(f"c.project_id IN ({','.join('?' for _ in proj_ids)})")
                    params.extend(sorted(proj_ids))
                if ws_ids:
                    g_parts.append(f"c.workspace_id IN ({','.join('?' for _ in ws_ids)})")
                    params.extend(sorted(ws_ids))
                where.append(f"({' OR '.join(g_parts)})" if g_parts else "1=0")
            if q and q.strip():
                lp = f"%{q.strip()}%"
                where.append("(c.title LIKE ? OR c.preview LIKE ? OR c.cwd LIKE ?)")
                params.extend([lp, lp, lp])
            wsql = " AND ".join(where)

            total = int(
                conn.execute(f"SELECT COUNT(*) AS c FROM conversations c WHERE {wsql};", params).fetchone()["c"]
            )
            rows = conn.execute(
                f"""
                SELECT c.*, p.name AS project_name,
                       (SELECT COUNT(*) FROM conversation_anchors a WHERE a.conversation_id = c.id) AS anchor_count
                FROM conversations c
                LEFT JOIN projects p ON p.id = c.project_id
                WHERE {wsql}
                ORDER BY c.is_pinned DESC, c.last_modified_at DESC
                LIMIT ? OFFSET ?;
                """,
                [*params, int(limit), int(offset)],
            ).fetchall()
            return {
                "total": total,
                "items": [serialize_conversation(r) for r in rows],
            }
        finally:
            conn.close()

    # 14. GET /api/sessions/locate (registered BEFORE /api/sessions/{session_id}/timeline!)
    @app.get("/api/sessions/locate")
    def api_sessions_locate(
        q: str = Query(..., min_length=1),
        agent: str = Query("all"),
        project_id: str | None = Query(None),
        domain: str | None = Query(None),
        group_id: str | None = Query(None),
        limit: int = Query(15, ge=1, le=50),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            eff_domain = _resolve_effective_domain(conn, domain, group_id, group_scope, default_domain="all")
            proj_ids = group_scope[1] if group_scope is not None else None
            return locate_sessions(
                conn,
                q,
                agent=agent,
                project_id=project_id,
                project_ids=proj_ids,
                domain=eff_domain,
                limit=limit,
            )
        finally:
            conn.close()

    # 15. GET /api/sessions/{session_id}/timeline & alias /turns (exact coordinate restoration!)
    @app.get("/api/sessions/{session_id}/timeline")
    @app.get("/api/sessions/{session_id}/turns")
    def api_session_timeline(
        session_id: str,
        around: int | None = Query(None),
        window: int = Query(5, ge=1, le=50),
        include_full_turns: bool = Query(True),
        coord_kind: Literal["step_index", "rollout_ordinal", "jsonl_line"] | None = Query(None),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = query_session_timeline(
                conn,
                session_id,
                around=around,
                window=window,
                include_full_turns=include_full_turns,
                coord_kind=coord_kind,
            )
            if res is None:
                raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
            return res
        finally:
            conn.close()

    # 16. GET /api/hygiene (invariant unfiltered summary + real item_count totals + strict group_id scoping)
    @app.get("/api/hygiene")
    def api_hygiene(
        workspace_id: str | None = Query(None),
        group_id: str | None = Query(None),
        severity: str = Query("all"),
        finding_type: str | None = Query(None),
        include_dismissed: bool = Query(False),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            base_where: list[str] = ["1=1"]
            base_params: list[Any] = []
            if workspace_id:
                base_where.append("workspace_id = ?")
                base_params.append(workspace_id)
            if group_scope is not None:
                ws_ids, _ = group_scope
                if ws_ids:
                    ph_ws = ",".join("?" for _ in ws_ids)
                    base_where.append(f"workspace_id IN ({ph_ws})")
                    base_params.extend(sorted(ws_ids))
                else:
                    base_where.append("1=0")
            if not include_dismissed:
                base_where.append("is_dismissed = 0")

            # Compute invariant unfiltered KPIs & category pills BEFORE applying severity/type filters
            all_rows = conn.execute(
                f"""
                SELECT * FROM hygiene_findings
                WHERE {' AND '.join(base_where)}
                ORDER BY
                    CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END ASC,
                    wasted_bytes DESC, item_count DESC;
                """,
                base_params,
            ).fetchall()
            all_items = [serialize_hygiene(r) for r in all_rows]

            # Batch-enrich `sample_items` via indexed `(workspace_id, rel_path)` in `<2 ms` so HygienePanel supports 100% UniversalPeek & FileTypeGlyph!
            paths_by_ws: dict[str, set[str]] = {}
            for it_h in all_items:
                wid_h = str(it_h.get("workspace_id") or DEFAULT_CORPUS_WORKSPACE_ID)
                for sp_h in it_h.get("sample_paths") or []:
                    sp_clean = str(sp_h or "").replace("\\", "/").strip("/")
                    if sp_clean:
                        paths_by_ws.setdefault(wid_h, set()).add(sp_clean)

            hygiene_file_map: dict[tuple[str, str], dict[str, Any]] = {}
            for wid_h, sp_set in paths_by_ws.items():
                sp_list = list(sp_set)
                for chunk_i in range(0, len(sp_list), 200):
                    sub_sp = sp_list[chunk_i : chunk_i + 200]
                    ph_sp = ",".join("?" for _ in sub_sp)
                    for fr_h in conn.execute(
                        f"""
                        SELECT id, workspace_id, rel_path, abs_path, name, ext, size_bytes, mtime_iso,
                               is_excluded, one_line_abstract, archetype, modality, verification_tier,
                               is_canonical, metadata_json, origin, review_state, version_state, adoption_state
                        FROM files
                        WHERE workspace_id = ? AND rel_path IN ({ph_sp});
                        """,
                        [wid_h, *sub_sp],
                    ).fetchall():
                        excl_h = bool(int(fr_h["is_excluded"] or 0))
                        _, _, h_sum_h = ("excluded", "隐私隔离", "隐私隔离文件") if excl_h else infer_file_role_and_summary(fr_h)
                        t_url_h = None if excl_h else make_file_thumb_url(
                            str(fr_h["id"]), str(fr_h["ext"] or ""), fallback_name=str(fr_h["name"] or ""), width=360
                        )
                        hygiene_file_map[(wid_h, str(fr_h["rel_path"]))] = {
                            "file_id": None if excl_h else str(fr_h["id"]),
                            "rel_path": str(fr_h["rel_path"] or ""),
                            "abs_path": "" if excl_h else str(fr_h["abs_path"] or ""),
                            "name": str(fr_h["name"] or ""),
                            "ext": str(fr_h["ext"] or ""),
                            "size_bytes": int(fr_h["size_bytes"] or 0),
                            "mtime_iso": str(fr_h["mtime_iso"] or ""),
                            "human_summary": h_sum_h,
                            "thumb_url": t_url_h,
                        }

            for it_h in all_items:
                wid_h = str(it_h.get("workspace_id") or DEFAULT_CORPUS_WORKSPACE_ID)
                s_items: list[dict[str, Any]] = []
                for sp_h in it_h.get("sample_paths") or []:
                    sp_clean = str(sp_h or "").replace("\\", "/").strip("/")
                    if not sp_clean:
                        continue
                    found_hi = hygiene_file_map.get((wid_h, sp_clean))
                    if found_hi is not None:
                        s_items.append(found_hi)
                    else:
                        p_nm = Path(sp_clean).name
                        s_items.append(
                            {
                                "file_id": None,
                                "rel_path": sp_clean,
                                "abs_path": None,
                                "name": p_nm,
                                "ext": Path(p_nm).suffix.lower(),
                                "size_bytes": None,
                                "mtime_iso": None,
                                "human_summary": None,
                                "thumb_url": None,
                            }
                        )
                it_h["sample_items"] = s_items

            summary_by_type: dict[str, dict[str, int]] = {}
            by_type: dict[str, dict[str, int]] = {}
            by_severity: dict[str, int] = {"critical": 0, "warning": 0, "info": 0}
            total_wasted_all = 0
            total_items_all = 0
            version_cluster_count = 0
            duplicate_group_count = 0

            for it in all_items:
                ft = it["finding_type"]
                wb = int(it["wasted_bytes"] or 0)
                ic = max(1, int(it["item_count"] or 1))
                sev = str(it["severity"] or "info")
                total_wasted_all += wb
                total_items_all += ic
                by_severity[sev] = by_severity.get(sev, 0) + 1

                sbt = summary_by_type.setdefault(ft, {"count": 0, "cards": 0, "items": 0, "wasted_bytes": 0})
                sbt["count"] += ic
                sbt["cards"] += 1
                sbt["items"] += ic
                sbt["wasted_bytes"] += wb

                bt = by_type.setdefault(ft, {"cards": 0, "items": 0, "wasted_bytes": 0})
                bt["cards"] += 1
                bt["items"] += ic
                bt["wasted_bytes"] += wb

                # Extract cluster/group headline numbers cleanly when present (must start with a digit)
                m_num = re.search(r"(\d[\d,]*)", str(it["title"] or ""))
                parsed_head = int(m_num.group(1).replace(",", "")) if m_num else 0
                if ft == "version_clutter":
                    version_cluster_count += parsed_head or ic
                elif ft == "exact_duplicate":
                    duplicate_group_count += parsed_head or ic

            if version_cluster_count == 0 and "version_clutter" in by_type:
                version_cluster_count = int(
                    conn.execute("SELECT COUNT(DISTINCT cluster_key) AS c FROM artifact_lineage;").fetchone()["c"]
                )

            # Filter displayed finding cards cleanly
            sev_l = (severity or "all").lower()
            ft_f = (finding_type or "").strip()
            filtered_items = [
                it
                for it in all_items
                if (sev_l == "all" or it["severity"] == sev_l)
                and (not ft_f or it["finding_type"] == ft_f)
            ]

            summary = {
                "total_cards": len(all_items),
                "total_items": total_items_all,
                "total_wasted_bytes": total_wasted_all,
                "syncthing_conflict_count": by_type.get("sync_conflict", {}).get("items", 0),
                "version_cluster_count": version_cluster_count,
                "version_item_count": by_type.get("version_clutter", {}).get("items", 0),
                "duplicate_group_count": duplicate_group_count,
                "duplicate_item_count": by_type.get("exact_duplicate", {}).get("items", 0),
                "privacy_excluded_count": (
                    by_type.get("secret_exposure", {}).get("items", 0)
                    + by_type.get("pii_excluded", {}).get("items", 0)
                ),
                "by_severity": by_severity,
                "by_type": by_type,
            }

            return {
                "total": len(filtered_items),
                "total_all": len(all_items),
                "total_wasted_bytes": total_wasted_all,
                "summary_by_type": summary_by_type,
                "summary": summary,
                "items": filtered_items,
            }
        finally:
            conn.close()

    # 17. GET /api/workspaces
    @app.get("/api/workspaces")
    def api_workspaces_list() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            rows = conn.execute("SELECT * FROM workspaces ORDER BY created_at ASC, id ASC;").fetchall()
            items: list[dict[str, Any]] = []
            for r in rows:
                ws = serialize_workspace(r)
                if ws["kind"] in ("agent_antigravity", "agent_codex", "reference_zotero") and ws["total_bytes"] == 0:
                    est_bytes, status_note = _estimate_workspace_runtime_bytes(ws["kind"], ws["root_path"])
                    ws["total_bytes"] = est_bytes
                    if status_note:
                        ws["status_note"] = status_note
                items.append(ws)
            return {"items": items}
        finally:
            conn.close()

    # 18. POST /api/workspaces
    @app.post("/api/workspaces")
    def api_workspaces_create(req: WorkspaceCreateRequest) -> dict[str, Any]:
        root_p = Path(req.root_path).resolve(strict=False)
        excluded, reason = is_privacy_excluded(str(root_p))
        if excluded:
            raise HTTPException(status_code=400, detail=f"Workspace path blocked by privacy policy ({reason}).")
        ws_id = (
            req.id.strip()
            if req.id and req.id.strip()
            else re.sub(r"[^a-z0-9\-]+", "-", req.label.lower()).strip("-") or make_stable_id("ws", str(root_p), length=12)
        )
        now = utc_now_iso()
        syncthing = 1 if (root_p / ".stfolder").exists() else 0

        conn = _open_conn(read_only=False)
        try:
            ensure_migrations(conn)
            conn.execute(
                """
                INSERT INTO workspaces (
                    id, label, root_path, kind, domain, group_id, read_only, enabled, syncthing_detected, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    label = excluded.label,
                    root_path = excluded.root_path,
                    kind = excluded.kind,
                    domain = excluded.domain,
                    group_id = excluded.group_id,
                    enabled = excluded.enabled,
                    syncthing_detected = excluded.syncthing_detected;
                """,
                (
                    ws_id,
                    req.label.strip(),
                    str(root_p),
                    req.kind,
                    req.domain,
                    req.group_id.strip(),
                    int(req.enabled),
                    syncthing,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM workspaces WHERE id = ?;", (ws_id,)).fetchone()
            return serialize_workspace(row)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail=f"Workspace conflict: {exc}") from exc
        finally:
            conn.close()

    # 18b. Onboarding Auto-Discovery, Folder Picker, Configuration & Agent Prompt Generator
    @app.get("/api/onboarding/status")
    def api_onboarding_status() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            ensure_migrations(conn)
            return get_onboarding_status(conn)
        finally:
            conn.close()

    @app.get("/api/onboarding/discover")
    def api_onboarding_discover() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            ensure_migrations(conn)
            return discover_local_project_dirs(conn)
        finally:
            conn.close()

    @app.post("/api/onboarding/browse-folder")
    def api_onboarding_browse_folder(
        req: OnboardingBrowseFolderRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        selected = browse_local_folder_dialog(initial_dir=req.initial_dir if req is not None else None)
        return {"path": selected}

    @app.post("/api/onboarding/configure")
    @app.post("/api/onboarding/apply")
    def api_onboarding_configure(req: OnboardingConfigureRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = configure_onboarding(conn, req.model_dump())
            invalidate_all_caches()
            return res
        finally:
            conn.close()

    @app.post("/api/onboarding/generate-prompt")
    @app.post("/api/onboarding/prompt")
    def api_onboarding_generate_prompt(req: OnboardingConfigureRequest) -> dict[str, Any]:
        return generate_agent_init_prompt(req.model_dump())

    # 19. GET /api/settings (exposes optional_modules, workspace_groups & onboarding_completed)
    def _enrich_settings_response(res: dict[str, Any]) -> dict[str, Any]:
        s_now = load_settings()
        res["deepseek_model"] = LOCKED_DEEPSEEK_MODEL
        res["available_models"] = [LOCKED_DEEPSEEK_MODEL]
        res["enable_everything_fallback"] = False
        res["everything_bridge"] = everything_bridge_status()
        res["onboarding_completed"] = bool(s_now.get("onboarding_completed", False))
        res["optional_modules"] = normalize_optional_modules(s_now.get("optional_modules"))
        res["optional_skills"] = get_optional_skills(s_now)
        res["workspace_groups"] = get_workspace_groups(s_now)
        res["privacy_exclude_patterns"] = list(s_now.get("privacy_exclude_patterns") or [])
        return res

    @app.get("/api/settings")
    def api_settings_get() -> dict[str, Any]:
        return _enrich_settings_response(get_public_settings())

    # 20. POST & PATCH /api/settings
    @app.post("/api/settings")
    @app.patch("/api/settings")
    def api_settings_post(req: SettingsUpdateRequest) -> dict[str, Any]:
        patch = req.model_dump(exclude_unset=True)
        patch["deepseek_model"] = LOCKED_DEEPSEEK_MODEL
        patch["enable_everything_fallback"] = False
        # Persist onboarding / optional_modules / optional_skills / workspace_groups / privacy_exclude_patterns directly via config.save_settings
        extended_keys = (
            "onboarding_completed",
            "optional_modules",
            "optional_skills",
            "workspace_groups",
            "privacy_exclude_patterns",
            "default_corpus_root",
            "default_corpus_workspace_id",
        )
        ext_patch = {k: patch[k] for k in extended_keys if k in patch and patch[k] is not None}
        if "optional_modules" in ext_patch and isinstance(ext_patch["optional_modules"], dict):
            if ext_patch["optional_modules"].get("fastembed") is False:
                patch["enable_embeddings"] = False
        if ext_patch:
            save_settings(ext_patch)
        res = update_settings(patch)
        return _enrich_settings_response(res)

    # 21. POST /api/settings/test-deepseek (hard-locked to `deepseek-flash` + `thinking: disabled` per #142)
    @app.post("/api/settings/test-deepseek")
    def api_settings_test_deepseek(req: DeepSeekTestRequest) -> dict[str, Any]:
        t0 = time.perf_counter()
        s = load_settings()
        resolved_model = LOCKED_DEEPSEEK_MODEL
        resolved_base = (req.base_url or str(s.get("deepseek_base_url") or "https://api.deepseek.com")).strip()
        resolved_key = (req.api_key or "").strip() or get_deepseek_api_key()
        avail = [LOCKED_DEEPSEEK_MODEL]

        if not resolved_key:
            return {
                "ok": False,
                "model": resolved_model,
                "available_models": avail,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "error": "No DeepSeek API key configured (set DEEPSEEK_API_KEY or save key in Settings).",
            }
        if bool(s.get("offline_mode", False)) and not req.api_key:
            return {
                "ok": False,
                "model": resolved_model,
                "available_models": avail,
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
            resp = _call_deepseek_completion(
                client,
                base_url=resolved_base,
                model=resolved_model,
                messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                max_tokens=32,
                temperature=0.0,
                json_mode=False,
            )
            msg = resp.choices[0].message
            reply = (msg.content or getattr(msg, "reasoning_content", "") or "").strip()[:120]
            return {
                "ok": True,
                "model": resolved_model,
                "available_models": avail,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "reply_preview": reply or "OK",
            }
        except Exception as exc:
            err_msg = str(exc)
            if resolved_key and resolved_key in err_msg:
                err_msg = err_msg.replace(resolved_key, "***")
            return {
                "ok": False,
                "model": resolved_model,
                "available_models": avail,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "error": f"{type(exc).__name__}: {err_msg[:220]}",
            }

    # 21b. Paper Library Settings & Maintenance Endpoints (Zotero + Cached Fulltext + SiliconFlow)
    paper_job_lock = threading.Lock()
    paper_job_state: dict[str, Any] = {
        "running": False,
        "action": None,
        "started_at": None,
        "finished_at": None,
        "last_result": None,
        "error": None,
    }

    @app.get("/api/papers/status")
    def api_papers_status() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            st = get_paper_library_status(conn)
        finally:
            conn.close()
        with paper_job_lock:
            st["maintenance_job"] = dict(paper_job_state)
        return st

    @app.post("/api/papers/test-siliconflow")
    def api_papers_test_siliconflow(req: SiliconFlowTestRequest) -> dict[str, Any]:
        return test_siliconflow(
            api_key=req.api_key,
            base_url=req.base_url,
            embedding_model=req.embedding_model,
        )

    @app.post("/api/papers/maintain")
    def api_papers_maintain(req: PaperMaintainRequest) -> dict[str, Any]:
        with paper_job_lock:
            if paper_job_state["running"]:
                return {
                    "started": False,
                    "running": True,
                    "action": paper_job_state["action"],
                    "message": f"论文库维护任务 ({paper_job_state['action']}) 正在运行中。",
                }
            paper_job_state["running"] = True
            paper_job_state["action"] = req.action
            paper_job_state["started_at"] = datetime.now(timezone.utc).isoformat()
            paper_job_state["finished_at"] = None
            paper_job_state["error"] = None

        def _worker() -> None:
            conn = _open_conn(read_only=False)
            try:
                res = maintain_paper_library(
                    conn,
                    action=req.action,
                    parser=req.parser,
                    embed=req.embed,
                    limit=req.limit,
                )
                with paper_job_lock:
                    paper_job_state["last_result"] = {
                        k: v for k, v in res.items() if k != "status"
                    }
                    paper_job_state["error"] = None if res.get("ok", True) else str(res.get("parse_errors") or "维护未完全成功")
            except Exception as exc:
                with paper_job_lock:
                    paper_job_state["error"] = f"{type(exc).__name__}: {str(exc)[:220]}"
            finally:
                conn.close()
                with paper_job_lock:
                    paper_job_state["running"] = False
                    paper_job_state["finished_at"] = datetime.now(timezone.utc).isoformat()

        threading.Thread(target=_worker, name=f"atlas-paper-{req.action}", daemon=True).start()
        return {
            "started": True,
            "running": True,
            "action": req.action,
            "message": f"已启动论文库任务：{req.action}",
        }

    # 21c. Reusable Session Summary & Usage Guide Archives (`/api/guides`)
    @app.get("/api/guides")
    def api_guides_list(
        q: str | None = Query(None),
        category: str | None = Query(None),
        project_id: str | None = Query(None),
        session_id: str | None = Query(None),
        include_content: bool = Query(False),
        limit: int = Query(30, ge=1, le=120),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            items = list_archive_guides(
                conn,
                query=q,
                category=category,
                project_id=project_id,
                session_id=session_id,
                include_content=include_content,
                limit=limit,
            )
            return {"ok": True, "total": len(items), "categories": GUIDE_CATEGORY_LABELS, "items": items}
        finally:
            conn.close()

    @app.post("/api/guides")
    def api_guides_save(req: GuideSaveRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            saved = upsert_archive_guide(
                conn,
                title=req.title,
                summary=req.summary,
                category=req.category,
                triggers=req.triggers,
                file_path=req.file_path,
                content_md=req.content_md if req.content_md is not None else req.content,
                source_session=req.source_session,
                source_step=req.source_step,
                project_id=req.project_id,
                pinned=req.pinned,
            )
            invalidate_search_accelerator()
            return {"ok": True, "guide": saved}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/guides/sync")
    def api_guides_sync() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            res = scan_and_sync_guides(conn)
            invalidate_search_accelerator()
            return res
        finally:
            conn.close()

    @app.delete("/api/guides/{guide_id}")
    def api_guides_delete(guide_id: str) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            deleted = delete_archive_guide(conn, guide_id)
            if not deleted:
                raise HTTPException(status_code=404, detail=f"Guide not found: {guide_id}")
            invalidate_search_accelerator()
            return {"ok": True, "guide_id": guide_id}
        finally:
            conn.close()

    # 21d. Atlas Apps Directory (`/api/apps/*` + `/api/compute/*`: Web Apps + Compute Ops Broker + Live Sessions)
    @app.get("/api/apps/overview")
    def api_apps_overview(
        include_hidden: bool = Query(False),
        group_id: str | None = Query(None),
        workspace_id: str | None = Query(None),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            sig_params = inspect.signature(get_apps_hub_overview).parameters
            ov_kwargs: dict[str, Any] = {"include_hidden": include_hidden, "db_path": resolved_db}
            if "group_id" in sig_params:
                ov_kwargs["group_id"] = group_id
            if "workspace_id" in sig_params:
                ov_kwargs["workspace_id"] = workspace_id
            res = get_apps_hub_overview(conn, **ov_kwargs)
            if (group_id or workspace_id) and ("group_id" not in sig_params or "workspace_id" not in sig_params):
                # Enforce strict group/workspace isolation on web_apps inside overview when caller filters by group_id/workspace_id
                wa_sig = inspect.signature(list_project_web_apps).parameters
                wa_kw: dict[str, Any] = {"include_hidden": include_hidden, "limit": 200, "db_path": resolved_db}
                if "group_id" in wa_sig:
                    wa_kw["group_id"] = group_id
                if "workspace_id" in wa_sig:
                    wa_kw["workspace_id"] = workspace_id
                scoped_web = list_project_web_apps(conn, **wa_kw)
                res["web_apps"] = scoped_web
                if isinstance(res.get("counts"), dict) and isinstance(scoped_web, dict):
                    res["counts"]["web_apps"] = int(scoped_web.get("total") or 0)
                    res["counts"]["web_app_stacks"] = int(scoped_web.get("total_stacks") or 0)
                    st_w = scoped_web.get("stats") or {}
                    res["counts"]["collapsed_duplicates"] = int(st_w.get("collapsed_duplicates") or 0)
                    res["counts"]["previews_ready"] = int(st_w.get("previews_ready") or 0)
            return res
        finally:
            conn.close()

    @app.get("/api/apps/web")
    @app.get("/api/webapps")
    def api_apps_web(
        project_id: str | None = Query(None),
        workspace_id: str | None = Query(None),
        group_id: str | None = Query(None),
        q: str | None = Query(None),
        tag: str | None = Query(None),
        source_origin: str | None = Query(None),
        include_hidden: bool = Query(False),
        limit: int = Query(200, ge=1, le=400),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            group_scope = _resolve_group_scope(conn, group_id)
            sig_params = inspect.signature(list_project_web_apps).parameters
            call_kwargs: dict[str, Any] = {
                "project_id": project_id,
                "query": q,
                "tag": tag,
                "source_origin": source_origin,
                "include_hidden": include_hidden,
                "limit": limit,
                "db_path": resolved_db,
            }
            if "workspace_id" in sig_params:
                call_kwargs["workspace_id"] = workspace_id
            if "group_id" in sig_params:
                call_kwargs["group_id"] = group_id
            res = list_project_web_apps(conn, **call_kwargs)
            if group_scope is not None or workspace_id:
                ws_ids, proj_ids = group_scope if group_scope is not None else ({workspace_id} if workspace_id else set(), set())
                if workspace_id and group_scope is None:
                    proj_ids = {
                        str(r[0])
                        for r in conn.execute("SELECT id FROM projects WHERE workspace_id = ?;", (workspace_id,)).fetchall()
                    }
                # Defensive filtering if list_project_web_apps didn't natively filter by group_id/workspace_id
                file_ws_by_fid: dict[str, str] = {}
                if ws_ids:
                    for fr_w in conn.execute("SELECT id, workspace_id FROM files WHERE LOWER(ext) IN ('.html', '.htm');").fetchall():
                        file_ws_by_fid[str(fr_w[0])] = str(fr_w[1])

                def _wa_in_scope(wa: dict[str, Any]) -> bool:
                    pid_w = str(wa.get("project_id") or "")
                    fid_w = str(wa.get("file_id") or "")
                    wid_w = str(wa.get("workspace_id") or file_ws_by_fid.get(fid_w) or "")
                    if pid_w and pid_w in proj_ids:
                        return True
                    if wid_w and wid_w in ws_ids:
                        return True
                    return False

                if isinstance(res, dict):
                    if isinstance(res.get("items"), list):
                        res["items"] = [it for it in res["items"] if _wa_in_scope(it)]
                        res["total"] = len(res["items"])
                    if isinstance(res.get("groups"), list):
                        kept_groups: list[dict[str, Any]] = []
                        for grp in res["groups"]:
                            vers = [v for v in (grp.get("versions") or []) if _wa_in_scope(v)]
                            if vers:
                                grp_copy = dict(grp)
                                grp_copy["versions"] = vers
                                grp_copy["version_count"] = len(vers)
                                kept_groups.append(grp_copy)
                            elif _wa_in_scope(grp):
                                kept_groups.append(grp)
                        res["groups"] = kept_groups
                        if "total_groups" in res:
                            res["total_groups"] = len(kept_groups)
            return res
        finally:
            conn.close()

    @app.post("/api/apps/web/sync")
    def api_apps_web_sync(
        req: WebAppSyncRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        force_prev = bool(req.force_previews) if req is not None else False
        conn = _open_conn(read_only=False)
        try:
            res = sync_web_apps(
                conn,
                db_path=resolved_db,
                queue_previews=True,
                force_previews=force_prev,
            )
            invalidate_search_accelerator()
            return res
        finally:
            conn.close()

    @app.get("/api/apps/web/preview/{app_id}")
    def api_apps_web_preview(app_id: str, request: Request) -> Response:
        conn = _open_conn(read_only=False)
        try:
            info = resolve_web_app_preview(conn, app_id, db_path=resolved_db)
        finally:
            conn.close()

        if not info.get("found"):
            raise HTTPException(status_code=404, detail=f"Web app not found: {app_id}")

        if info.get("status") == "ready" and info.get("path") is not None:
            etag = str(info.get("etag") or "")
            if etag and request.headers.get("if-none-match") == etag:
                return Response(
                    status_code=304,
                    headers={"ETag": etag, "Cache-Control": "public, max-age=86400"},
                )
            return FileResponse(
                str(info["path"]),
                media_type="image/png",
                headers={
                    "ETag": etag,
                    "Cache-Control": "public, max-age=86400",
                },
            )

        return JSONResponse(
            status_code=202,
            content={
                "ok": True,
                "app_id": app_id,
                "status": info.get("status") or "pending",
                "retry_after_ms": 1500,
                "browser_available": info.get("browser_available", True),
            },
            headers={"Retry-After": "2", "Cache-Control": "no-store"},
        )

    @app.patch("/api/apps/web/{app_id}")
    def api_apps_web_patch(app_id: str, req: WebAppPatchRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            sig_params = inspect.signature(patch_web_app).parameters
            patch_kwargs: dict[str, Any] = {
                "custom_title": req.custom_title,
                "custom_project_id": req.custom_project_id,
                "user_tags": req.user_tags,
                "user_note": req.user_note,
                "is_pinned": req.is_pinned,
                "is_canonical": req.is_canonical,
                "is_hidden": req.is_hidden,
                "fields_set": set(req.model_fields_set),
                "db_path": resolved_db,
            }
            if "custom_stack_key" in sig_params:
                patch_kwargs["custom_stack_key"] = req.custom_stack_key
            if "origin" in sig_params:
                patch_kwargs["origin"] = req.origin
            res = patch_web_app(conn, app_id, **patch_kwargs)
            invalidate_all_caches()
            return res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.get("/api/apps/serve/{app_id}")
    @app.get("/api/apps/serve/{app_id}/{sub_path:path}")
    def api_apps_serve(app_id: str, sub_path: str = "") -> Response:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            resolved = resolve_web_app_file(conn, app_id, sub_path or None)
        finally:
            conn.close()
        if resolved is None:
            raise HTTPException(status_code=404, detail="Project web app or asset not found.")
        target_p, mime, wrapped_html = resolved
        if wrapped_html is not None:
            return HTMLResponse(content=wrapped_html, headers={"Cache-Control": "no-cache"})
        return FileResponse(str(target_p), media_type=mime, headers={"Cache-Control": "no-cache"})

    @app.get("/api/apps/compute")
    @app.get("/api/compute/overview")
    def api_apps_compute() -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            return get_compute_console_state(conn)
        finally:
            conn.close()

    @app.get("/api/apps/compute/doc")
    def api_apps_compute_doc(path: str = Query(..., min_length=1)) -> dict[str, Any]:
        res = read_compute_doc_safe(path)
        if res is None:
            raise HTTPException(status_code=404, detail="Compute document not found or outside allowed roots.")
        return res

    @app.get("/api/apps/sessions/live")
    def api_apps_sessions_live(
        domain: str = Query("all"),
        limit: int = Query(24, ge=1, le=80),
    ) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            return get_live_sessions_status(conn, domain=domain, limit=limit)
        finally:
            conn.close()

    @app.post("/api/compute/recommend")
    def api_compute_recommend(req: ComputeRecommendRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=False)
        try:
            return recommend_compute_target(
                conn,
                workload_type=req.workload_type,
                estimated_hours=req.estimated_hours,
                parallel_tasks=req.parallel_tasks,
                needs_gpu=req.needs_gpu,
            )
        finally:
            conn.close()

    @app.post("/api/compute/jobs")
    def api_compute_jobs_claim(req: ComputeJobClaimRequest) -> Response:
        conn = _open_conn(read_only=False)
        try:
            res = claim_compute_job(
                conn,
                job_id=req.job_id,
                title=req.title,
                project_id=req.project_id,
                session_id=req.session_id,
                subagent_id=req.subagent_id,
                target=req.target,
                cores=req.cores,
                p_cores=req.p_cores,
                hpc_partition=req.hpc_partition,
                hpc_quota_mb=req.hpc_quota_mb,
                budget_hours=req.budget_hours,
                max_eta_multiplier=req.max_eta_multiplier,
                progress_file=req.progress_file,
                workdir=req.workdir,
                pid=req.pid,
                ttl_hours=req.ttl_hours,
                note=req.note,
            )
            if res.get("conflict"):
                return JSONResponse(status_code=409, content=res)
            if not res.get("ok"):
                return JSONResponse(status_code=400, content=res)
            return JSONResponse(status_code=200, content=res)
        finally:
            conn.close()

    @app.patch("/api/compute/jobs/{job_id}")
    def api_compute_jobs_update(job_id: str, req: ComputeJobUpdateRequest) -> Response:
        conn = _open_conn(read_only=False)
        try:
            res = update_compute_job(
                conn,
                job_id,
                status=req.status,
                pct=req.pct,
                eta_hours=req.eta_hours,
                message=req.message,
                progress_file=req.progress_file,
                pid=req.pid,
                heartbeat=req.heartbeat,
                ttl_hours=req.ttl_hours,
                note=req.note,
            )
            if res.get("not_found"):
                return JSONResponse(status_code=404, content=res)
            if res.get("managed_externally"):
                return JSONResponse(status_code=409, content=res)
            return JSONResponse(status_code=200, content=res)
        finally:
            conn.close()

    @app.post("/api/compute/jobs/{job_id}/release")
    def api_compute_jobs_release(
        job_id: str,
        req: ComputeJobReleaseRequest | None = Body(default=None),
    ) -> Response:
        conn = _open_conn(read_only=False)
        try:
            res = release_compute_job(
                conn,
                job_id,
                status=req.status if req is not None else "completed",
                message=req.message if req is not None else None,
            )
            if res.get("not_found"):
                return JSONResponse(status_code=404, content=res)
            if res.get("managed_externally"):
                return JSONResponse(status_code=409, content=res)
            return JSONResponse(status_code=200, content=res)
        finally:
            conn.close()

    # 22. POST /api/index/trigger
    @app.post("/api/index/trigger")
    def api_index_trigger(req: IndexTriggerRequest) -> dict[str, Any]:
        return job_mgr.trigger(req)

    # 23. GET /api/index/status
    @app.get("/api/index/status")
    def api_index_status() -> dict[str, Any]:
        return job_mgr.status()

    # 23b. GET /api/index/coverage (transparent live PDF/PPTX/CSV/Vector/Media/Autonomous-Edge coverage)
    @app.get("/api/index/coverage")
    def api_index_coverage() -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            return query_index_coverage(conn)
        finally:
            conn.close()

    # 24. POST /api/actions/open
    @app.post("/api/actions/open")
    def api_actions_open(req: OpenActionRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = execute_open_action(
                conn,
                target_kind=req.target_kind,
                path=req.path,
                line=req.line,
                page=req.page,
                sheet=req.sheet,
                session_id=req.session_id,
                prompt=req.prompt,
                item_key=req.item_key,
                dry_run=req.dry_run,
            )
            if not res["ok"] and ("outside" in res["message"].lower() or "privacy" in res["message"].lower()):
                raise HTTPException(status_code=403, detail=res["message"])
            return res
        finally:
            conn.close()

    # 24b. POST /api/actions/quote-to-agent (R35: 1-Click Page Quote + Annotated Sketch PNG Save + Antigravity/Codex Jump)
    @app.post("/api/actions/quote-to-agent")
    def api_actions_quote_to_agent(req: QuoteToAgentRequest) -> dict[str, Any]:
        conn = _open_conn(read_only=resolved_db.exists())
        try:
            res = execute_quote_to_agent(
                conn,
                target_agent=req.target_agent,
                session_id=req.session_id,
                intent_mode=req.intent_mode,
                user_instruction=req.user_instruction,
                image_data_url=req.image_data_url,
                annotation_items=req.annotation_items,
                page_context=req.page_context,
                dry_run=req.dry_run,
            )
            if not res["ok"]:
                msg_l = str(res.get("message") or "").lower()
                if "privacy" in msg_l or "outside" in msg_l:
                    raise HTTPException(status_code=403, detail=res["message"])
                if any(k in msg_l for k in ("magic header", "exceeds", "base64", "malformed", "unsupported", "invalid")):
                    raise HTTPException(status_code=400, detail=res["message"])
            return res
        finally:
            conn.close()

    # Strict JSON 404 for unknown /api/* paths so SPA fallback never masks API mistakes
    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_unknown_route(rest: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"Unknown API endpoint: /api/{rest}"})

    # Serve built Vite SPA at `/` when frontend/dist/index.html exists
    if FRONTEND_DIST_DIR.exists() and (FRONTEND_DIST_DIR / "index.html").exists():
        assets_dir = FRONTEND_DIST_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str, _request: Request):
            candidate = (FRONTEND_DIST_DIR / full_path).resolve(strict=False)
            try:
                candidate.relative_to(FRONTEND_DIST_DIR.resolve(strict=False))
                if full_path and candidate.is_file():
                    return FileResponse(str(candidate))
            except ValueError:
                pass
            return FileResponse(
                str(FRONTEND_DIST_DIR / "index.html"),
                headers={"Cache-Control": "no-store"},
            )

    return app


app = create_app()
