"""Authoritative SQLite WAL schema, Dual-FTS5 triggers, sqlite-vec helper, and upsert utilities."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    ANTIGRAVITY_HOME,
    ANTIGRAVITY_WORKSPACE_ID,
    CODEX_HOME,
    CODEX_WORKSPACE_ID,
    DEFAULT_DB_PATH,
    DEFAULT_EMBEDDING_DIM,
    ZOTERO_HOME,
    ZOTERO_WORKSPACE_ID,
    ensure_atlas_dirs,
    get_default_corpus_root,
    get_default_corpus_workspace_id,
    is_optional_module_enabled,
)

SCHEMA_VERSION = "1.2.0"

DDL_STATEMENTS: tuple[str, ...] = (
    # 1. Workspaces (multi-workspace organic extensibility)
    """
    CREATE TABLE IF NOT EXISTS workspaces (
        id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        root_path TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK(kind IN ('corpus','agent_antigravity','agent_codex','reference_zotero','external_corpus')),
        domain TEXT NOT NULL DEFAULT 'research',
        group_id TEXT NOT NULL DEFAULT '',
        read_only INTEGER NOT NULL DEFAULT 1,
        enabled INTEGER NOT NULL DEFAULT 1,
        syncthing_detected INTEGER NOT NULL DEFAULT 0,
        last_indexed_at TEXT,
        file_count INTEGER NOT NULL DEFAULT 0,
        total_bytes INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    """,
    # 2. Logical research projects & parent-child umbrella hierarchy
    """
    CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        parent_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        name TEXT NOT NULL,
        short_label TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        ownership TEXT NOT NULL DEFAULT 'own_primary',
        status TEXT NOT NULL DEFAULT 'active',
        domain TEXT NOT NULL DEFAULT 'research',
        group_id TEXT NOT NULL DEFAULT '',
        verify_tier REAL NOT NULL DEFAULT 0.70,
        is_pinned INTEGER NOT NULL DEFAULT 0,
        deadline_at TEXT,
        open_loop_score REAL NOT NULL DEFAULT 0.60,
        open_loops_json TEXT NOT NULL DEFAULT '[]',
        tags_json TEXT NOT NULL DEFAULT '[]',
        canonical_file_ids_json TEXT NOT NULL DEFAULT '[]',
        file_count INTEGER NOT NULL DEFAULT 0,
        active_size_bytes INTEGER NOT NULL DEFAULT 0,
        doc_count INTEGER NOT NULL DEFAULT 0,
        media_count INTEGER NOT NULL DEFAULT 0,
        slide_count INTEGER NOT NULL DEFAULT 0,
        session_count INTEGER NOT NULL DEFAULT 0,
        velocity_7d INTEGER NOT NULL DEFAULT 0,
        velocity_30d INTEGER NOT NULL DEFAULT 0,
        velocity_90d INTEGER NOT NULL DEFAULT 0,
        sparkline_30d_json TEXT NOT NULL DEFAULT '[]',
        last_activity_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    # 3. Many-to-many physical folder/file mapping to logical projects
    """
    CREATE TABLE IF NOT EXISTS project_paths (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        rel_path TEXT NOT NULL,
        path_role TEXT NOT NULL DEFAULT 'primary',
        match_priority INTEGER NOT NULL DEFAULT 100,
        UNIQUE(project_id, workspace_id, rel_path)
    );
    """,
    # 4. Files (strictly read-only metadata + selective extraction)
    """
    CREATE TABLE IF NOT EXISTS files (
        id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        rel_path TEXT NOT NULL,
        abs_path TEXT NOT NULL,
        parent_dir TEXT NOT NULL,
        name TEXT NOT NULL,
        ext TEXT NOT NULL,
        size_bytes INTEGER NOT NULL DEFAULT 0,
        mtime_ns INTEGER NOT NULL DEFAULT 0,
        mtime_iso TEXT NOT NULL,
        content_hash TEXT,
        archetype TEXT NOT NULL DEFAULT 'other',
        modality TEXT NOT NULL DEFAULT 'doc',
        verification_tier TEXT NOT NULL DEFAULT 'unreviewed',
        verify_weight REAL NOT NULL DEFAULT 0.50,
        is_canonical INTEGER NOT NULL DEFAULT 1,
        is_regenerable INTEGER NOT NULL DEFAULT 0,
        is_excluded INTEGER NOT NULL DEFAULT 0,
        exclude_reason TEXT,
        one_line_abstract TEXT NOT NULL DEFAULT '',
        extracted_text_preview TEXT NOT NULL DEFAULT '',
        page_count INTEGER,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        indexed_at TEXT NOT NULL,
        fast_fingerprint TEXT,
        fingerprint_algorithm TEXT,
        full_sha256 TEXT,
        hash_verified_at TEXT,
        source_revision TEXT,
        origin TEXT,
        review_state TEXT,
        version_state TEXT,
        adoption_state TEXT,
        UNIQUE(workspace_id, rel_path)
    );
    """,
    # 5. Bi-temporal multi-round version lineage & duplicate links
    """
    CREATE TABLE IF NOT EXISTS artifact_lineage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cluster_key TEXT NOT NULL,
        older_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        newer_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        relation TEXT NOT NULL DEFAULT 'supersedes',
        confidence REAL NOT NULL DEFAULT 0.85,
        reason TEXT NOT NULL DEFAULT '',
        valid_from TEXT,
        invalid_at TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(older_file_id, newer_file_id, relation)
    );
    """,
    # 6. Multimodal assets (SEM/TEM/FIB/OM/EBSD micrographs, plots, embedded figures)
    """
    CREATE TABLE IF NOT EXISTS media_assets (
        id TEXT PRIMARY KEY,
        file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        modality TEXT NOT NULL DEFAULT 'plot',
        format TEXT NOT NULL,
        width_px INTEGER,
        height_px INTEGER,
        content_hash TEXT,
        dhash TEXT,
        instrument_vendor TEXT,
        instrument_model TEXT,
        pixel_size_nm REAL,
        magnification TEXT,
        accelerating_kv REAL,
        working_distance_mm REAL,
        detector TEXT,
        acquisition_time TEXT,
        instrument_meta_json TEXT NOT NULL DEFAULT '{}',
        ocr_text TEXT NOT NULL DEFAULT '',
        inherited_caption TEXT NOT NULL DEFAULT '',
        inherited_from_json TEXT NOT NULL DEFAULT '[]',
        vlm_caption TEXT NOT NULL DEFAULT '',
        thumb_rel_path TEXT,
        indexed_at TEXT NOT NULL,
        full_sha256 TEXT,
        selected_stream_path TEXT,
        coordinate_space TEXT,
        provenance_tier TEXT,
        context_hint TEXT,
        verified_caption TEXT
    );
    """,
    # 7. Slide-level PPTX index
    """
    CREATE TABLE IF NOT EXISTS ppt_slides (
        id TEXT PRIMARY KEY,
        file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        slide_no INTEGER NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        body_text TEXT NOT NULL DEFAULT '',
        speaker_notes TEXT NOT NULL DEFAULT '',
        tables_text TEXT NOT NULL DEFAULT '',
        embedded_media_hashes_json TEXT NOT NULL DEFAULT '[]',
        thumb_rel_path TEXT,
        indexed_at TEXT NOT NULL,
        source_revision TEXT,
        preview_quality TEXT DEFAULT 'reconstructed',
        UNIQUE(file_id, slide_no)
    );
    """,
    # 8. Cross-agent conversations (Antigravity Desktop/CLI + Codex)
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        native_id TEXT NOT NULL,
        agent TEXT NOT NULL CHECK(agent IN ('antigravity','antigravity_cli','codex')),
        workspace_id TEXT REFERENCES workspaces(id) ON DELETE SET NULL,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        domain TEXT NOT NULL DEFAULT 'research',
        title TEXT NOT NULL DEFAULT '',
        preview TEXT NOT NULL DEFAULT '',
        cwd TEXT NOT NULL DEFAULT '',
        source_path TEXT NOT NULL DEFAULT '',
        parent_conversation_id TEXT,
        fork_of_id TEXT,
        start_step_index INTEGER NOT NULL DEFAULT 0,
        step_count INTEGER NOT NULL DEFAULT 0,
        tokens_used INTEGER NOT NULL DEFAULT 0,
        model TEXT NOT NULL DEFAULT '',
        is_archived INTEGER NOT NULL DEFAULT 0,
        is_pinned INTEGER NOT NULL DEFAULT 0,
        artifacts_json TEXT NOT NULL DEFAULT '[]',
        deep_link_uri TEXT NOT NULL DEFAULT '',
        created_at TEXT,
        last_modified_at TEXT NOT NULL,
        indexed_at TEXT NOT NULL
    );
    """,
    # 9. Scientific reasoning-pivot & conclusion anchors inside conversations
    """
    CREATE TABLE IF NOT EXISTS conversation_anchors (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        agent TEXT NOT NULL,
        domain TEXT NOT NULL DEFAULT 'research',
        anchor_kind TEXT NOT NULL DEFAULT 'conclusion',
        step_index INTEGER,
        line_number INTEGER,
        turn_id TEXT,
        rollout_ordinal INTEGER,
        role TEXT NOT NULL DEFAULT 'assistant',
        title TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '',
        excerpt TEXT NOT NULL DEFAULT '',
        topic_tags_json TEXT NOT NULL DEFAULT '[]',
        linked_paths_json TEXT NOT NULL DEFAULT '[]',
        content_hash TEXT NOT NULL,
        is_duplicate_branch INTEGER NOT NULL DEFAULT 0,
        hydrated_from_full INTEGER NOT NULL DEFAULT 0,
        signal_score REAL NOT NULL DEFAULT 0.50,
        created_at TEXT NOT NULL,
        source_coord_kind TEXT,
        display_index INTEGER,
        is_user_correction INTEGER DEFAULT 0
    );
    """,
    # 10. Bi-temporal knowledge graph edges (Zep/Graphiti pattern)
    """
    CREATE TABLE IF NOT EXISTS knowledge_edges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        target_kind TEXT NOT NULL,
        target_id TEXT NOT NULL,
        edge_type TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        weight REAL NOT NULL DEFAULT 1.0,
        evidence_anchor TEXT NOT NULL DEFAULT '',
        valid_at TEXT,
        invalid_at TEXT,
        created_at TEXT NOT NULL,
        origin TEXT DEFAULT 'seed',
        evidence_count INTEGER DEFAULT 0,
        updated_at TEXT,
        UNIQUE(source_kind, source_id, target_kind, target_id, edge_type, label)
    );
    """,
    # 11. Dual-Track S_main + S_resurf (FSRS-4 + UCB1) ranking state
    """
    CREATE TABLE IF NOT EXISTS ranking_state (
        project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        s_main REAL NOT NULL DEFAULT 0.0,
        s_resurf REAL NOT NULL DEFAULT 0.0,
        activity_score REAL NOT NULL DEFAULT 0.0,
        importance_prior REAL NOT NULL DEFAULT 0.50,
        urgency_factor REAL NOT NULL DEFAULT 1.0,
        bridge_factor REAL NOT NULL DEFAULT 1.0,
        cross_link_degree INTEGER NOT NULL DEFAULT 0,
        age_days REAL NOT NULL DEFAULT 0.0,
        memory_stability_days REAL NOT NULL DEFAULT 14.0,
        retrievability REAL NOT NULL DEFAULT 1.0,
        forgetting_deficit REAL NOT NULL DEFAULT 0.0,
        context_similarity REAL NOT NULL DEFAULT 0.0,
        ucb_bonus REAL NOT NULL DEFAULT 0.0,
        resurf_impressions INTEGER NOT NULL DEFAULT 0,
        snooze_count INTEGER NOT NULL DEFAULT 0,
        snoozed_until TEXT,
        is_archived INTEGER NOT NULL DEFAULT 0,
        is_pinned INTEGER NOT NULL DEFAULT 0,
        explanation_json TEXT NOT NULL DEFAULT '{}',
        computed_at TEXT NOT NULL,
        last_research_event_at TEXT,
        last_viewed_at TEXT,
        last_recommended_at TEXT,
        last_progress_at TEXT,
        resurf_reason_detail TEXT
    );
    """,
    # 12. Non-destructive hygiene, duplicate, conflict & security findings
    """
    CREATE TABLE IF NOT EXISTS hygiene_findings (
        id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        finding_type TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info',
        title TEXT NOT NULL,
        detail TEXT NOT NULL,
        wasted_bytes INTEGER NOT NULL DEFAULT 0,
        item_count INTEGER NOT NULL DEFAULT 1,
        sample_paths_json TEXT NOT NULL DEFAULT '[]',
        recommendation TEXT NOT NULL DEFAULT '',
        is_dismissed INTEGER NOT NULL DEFAULT 0,
        detected_at TEXT NOT NULL
    );
    """,
    # 13. Incremental indexing cursors & global metadata counters
    """
    CREATE TABLE IF NOT EXISTS index_watermarks (
        source_key TEXT PRIMARY KEY,
        cursor_value TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    );
    """,
    # 14. Unified external-content search backing table
    """
    CREATE TABLE IF NOT EXISTS search_docs (
        doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_kind TEXT NOT NULL CHECK(entity_kind IN ('file','slide','media','conversation','anchor','project','guide','web_app')),
        entity_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL DEFAULT '',
        project_id TEXT NOT NULL DEFAULT '',
        domain TEXT NOT NULL DEFAULT 'research',
        modality TEXT NOT NULL DEFAULT 'doc',
        title TEXT NOT NULL DEFAULT '',
        subtitle TEXT NOT NULL DEFAULT '',
        abstract TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '',
        jieba_tokens TEXT NOT NULL DEFAULT '',
        rel_path TEXT NOT NULL DEFAULT '',
        abs_path TEXT NOT NULL DEFAULT '',
        verify_weight REAL NOT NULL DEFAULT 0.50,
        is_canonical INTEGER NOT NULL DEFAULT 1,
        is_excluded INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        content_hash TEXT NOT NULL DEFAULT '',
        UNIQUE(entity_kind, entity_id)
    );
    """,
    # 15. Dual-FTS5 Virtual Table A: unicode61 (short English acronyms + jieba tokens)
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts_uni USING fts5(
        title,
        abstract,
        body,
        jieba_tokens,
        rel_path,
        content='search_docs',
        content_rowid='doc_id',
        tokenize='unicode61 remove_diacritics 2'
    );
    """,
    # 16. Dual-FTS5 Virtual Table B: trigram (unspaced CJK substrings & partial paths)
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts_tri USING fts5(
        title,
        abstract,
        body,
        rel_path,
        content='search_docs',
        content_rowid='doc_id',
        tokenize='trigram'
    );
    """,
    # Automatic FTS5 synchronization triggers on search_docs
    """
    CREATE TRIGGER IF NOT EXISTS search_docs_ai AFTER INSERT ON search_docs BEGIN
        INSERT INTO docs_fts_uni(rowid, title, abstract, body, jieba_tokens, rel_path)
        VALUES (new.doc_id, new.title, new.abstract, new.body, new.jieba_tokens, new.rel_path);
        INSERT INTO docs_fts_tri(rowid, title, abstract, body, rel_path)
        VALUES (new.doc_id, new.title, new.abstract, new.body, new.rel_path);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS search_docs_ad AFTER DELETE ON search_docs BEGIN
        INSERT INTO docs_fts_uni(docs_fts_uni, rowid, title, abstract, body, jieba_tokens, rel_path)
        VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.jieba_tokens, old.rel_path);
        INSERT INTO docs_fts_tri(docs_fts_tri, rowid, title, abstract, body, rel_path)
        VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.rel_path);
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS search_docs_au AFTER UPDATE ON search_docs BEGIN
        INSERT INTO docs_fts_uni(docs_fts_uni, rowid, title, abstract, body, jieba_tokens, rel_path)
        VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.jieba_tokens, old.rel_path);
        INSERT INTO docs_fts_uni(rowid, title, abstract, body, jieba_tokens, rel_path)
        VALUES (new.doc_id, new.title, new.abstract, new.body, new.jieba_tokens, new.rel_path);
        INSERT INTO docs_fts_tri(docs_fts_tri, rowid, title, abstract, body, rel_path)
        VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.rel_path);
        INSERT INTO docs_fts_tri(rowid, title, abstract, body, rel_path)
        VALUES (new.doc_id, new.title, new.abstract, new.body, new.rel_path);
    END;
    """,
    # Secondary B-tree indices for sub-20ms filtering and graph lookups
    "CREATE INDEX IF NOT EXISTS idx_projects_parent ON projects(parent_id);",
    "CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status, domain);",
    "CREATE INDEX IF NOT EXISTS idx_project_paths_ws ON project_paths(workspace_id, rel_path);",
    "CREATE INDEX IF NOT EXISTS idx_files_project ON files(project_id, is_excluded, is_canonical);",
    "CREATE INDEX IF NOT EXISTS idx_files_parent_dir ON files(workspace_id, parent_dir);",
    "CREATE INDEX IF NOT EXISTS idx_files_hash ON files(content_hash) WHERE content_hash IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_files_ext_mtime ON files(ext, mtime_ns DESC);",
    "CREATE INDEX IF NOT EXISTS idx_lineage_newer ON artifact_lineage(newer_file_id);",
    "CREATE INDEX IF NOT EXISTS idx_lineage_cluster ON artifact_lineage(cluster_key);",
    "CREATE INDEX IF NOT EXISTS idx_media_project_mod ON media_assets(project_id, modality);",
    "CREATE INDEX IF NOT EXISTS idx_media_dhash ON media_assets(dhash) WHERE dhash IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_media_hash ON media_assets(content_hash) WHERE content_hash IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_slides_file ON ppt_slides(file_id, slide_no);",
    "CREATE INDEX IF NOT EXISTS idx_slides_project ON ppt_slides(project_id);",
    "CREATE INDEX IF NOT EXISTS idx_convs_project ON conversations(project_id, last_modified_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_convs_agent ON conversations(agent, domain, last_modified_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_anchors_conv ON conversation_anchors(conversation_id, step_index, rollout_ordinal);",
    "CREATE INDEX IF NOT EXISTS idx_anchors_project ON conversation_anchors(project_id, domain, signal_score DESC);",
    "CREATE INDEX IF NOT EXISTS idx_anchors_hash ON conversation_anchors(content_hash);",
    "CREATE INDEX IF NOT EXISTS idx_edges_src ON knowledge_edges(source_kind, source_id) WHERE invalid_at IS NULL;",
    "CREATE INDEX IF NOT EXISTS idx_edges_dst ON knowledge_edges(target_kind, target_id) WHERE invalid_at IS NULL;",
    "CREATE INDEX IF NOT EXISTS idx_hygiene_type ON hygiene_findings(finding_type, severity, is_dismissed);",
    "CREATE INDEX IF NOT EXISTS idx_search_docs_filter ON search_docs(is_excluded, domain, modality, project_id);",
)

# ---------------------------------------------------------------------------
# Idempotent Additive Schema Migrations (Astra P0 Unified Provenance Contract)
# ---------------------------------------------------------------------------

MIGRATION_TABLE_DDLS: tuple[str, ...] = (
    # Authoritative user/system review & adoption decisions for files
    """
    CREATE TABLE IF NOT EXISTS file_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id TEXT NOT NULL,
        review_state TEXT,
        adoption_state TEXT,
        note TEXT,
        decided_at TEXT NOT NULL,
        source TEXT DEFAULT 'user'
    );
    """,
    # Clickable evidence provenance backing every seed or autonomous knowledge edge
    """
    CREATE TABLE IF NOT EXISTS edge_evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        edge_id INTEGER NOT NULL,
        evidence_tier TEXT NOT NULL,
        source_kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        title TEXT,
        detail TEXT,
        occurred_at TEXT,
        UNIQUE(edge_id, source_kind, source_id)
    );
    """,
    # Verified & ambiguous slide/document media occurrence evidence (replaces naive caption overwrite)
    """
    CREATE TABLE IF NOT EXISTS media_occurrences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_id TEXT NOT NULL,
        container_file_id TEXT NOT NULL,
        slide_id TEXT,
        slide_number INTEGER,
        match_method TEXT NOT NULL,
        match_distance INTEGER,
        second_best_distance INTEGER,
        tie_count INTEGER DEFAULT 1,
        confidence REAL DEFAULT 0.0,
        evidence_state TEXT NOT NULL,
        snippet TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(media_id, container_file_id, slide_number, match_method)
    );
    """,
    # Real user attention & resurfacing feedback events
    """
    CREATE TABLE IF NOT EXISTS attention_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        recommendation_id TEXT,
        source TEXT DEFAULT 'ui',
        outcome TEXT,
        detail TEXT
    );
    """,
    # Structured research claims, decisions & user corrections extracted from sessions/decisions
    """
    CREATE TABLE IF NOT EXISTS research_claims (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        claim_text TEXT NOT NULL,
        claim_kind TEXT NOT NULL,
        status TEXT DEFAULT 'active',
        source_kind TEXT,
        source_id TEXT,
        source_coord TEXT,
        occurred_at TEXT,
        updated_at TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS papers (
        paper_key TEXT PRIMARY KEY,
        attachment_key TEXT DEFAULT '',
        item_type TEXT DEFAULT 'journalArticle',
        title TEXT NOT NULL,
        authors_json TEXT DEFAULT '[]',
        venue TEXT DEFAULT '',
        year TEXT DEFAULT '',
        volume TEXT DEFAULT '',
        issue TEXT DEFAULT '',
        pages TEXT DEFAULT '',
        doi TEXT DEFAULT '',
        url TEXT DEFAULT '',
        ieee_citation TEXT NOT NULL,
        collections_json TEXT DEFAULT '[]',
        tags_json TEXT DEFAULT '[]',
        abstract TEXT DEFAULT '',
        pdf_path TEXT DEFAULT '',
        pdf_md5 TEXT DEFAULT '',
        fulltext_path TEXT DEFAULT '',
        fulltext_chars INTEGER DEFAULT 0,
        fulltext_parser TEXT DEFAULT 'none',
        toc_json TEXT DEFAULT '[]',
        artifacts_dir TEXT DEFAULT '',
        figure_count INTEGER DEFAULT 0,
        table_count INTEGER DEFAULT 0,
        chunk_count INTEGER DEFAULT 0,
        vector_ready INTEGER DEFAULT 0,
        zotero_uri TEXT DEFAULT '',
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS paper_figures (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        paper_key TEXT NOT NULL,
        fig_index INTEGER NOT NULL,
        kind TEXT NOT NULL,
        sub_type TEXT DEFAULT '',
        page_idx INTEGER,
        caption TEXT DEFAULT '',
        extracted_table_md TEXT DEFAULT '',
        image_path TEXT DEFAULT '',
        bbox_json TEXT DEFAULT '[]',
        UNIQUE(paper_key, fig_index)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS paper_chunks (
        chunk_id TEXT PRIMARY KEY,
        paper_key TEXT NOT NULL,
        chunk_idx INTEGER NOT NULL,
        section_heading TEXT DEFAULT '',
        text TEXT NOT NULL,
        vector_row INTEGER
    );
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS paper_chunks_fts USING fts5(
        chunk_id UNINDEXED,
        paper_key UNINDEXED,
        section_heading,
        text,
        tokenize = 'unicode61 remove_diacritics 2'
    );
    """,
    # Reusable agent-generated summaries, remote-connection runbooks & operational usage guides
    """
    CREATE TABLE IF NOT EXISTS archive_guides (
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL,
        title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'workflow',
        summary TEXT DEFAULT '',
        triggers_json TEXT DEFAULT '[]',
        file_path TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'atlas_store',
        project_id TEXT,
        source_session_id TEXT,
        source_session_uri TEXT,
        source_step INTEGER,
        content_md TEXT DEFAULT '',
        content_hash TEXT DEFAULT '',
        is_pinned INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_archive_guides_cat ON archive_guides(category);",
    "CREATE INDEX IF NOT EXISTS idx_archive_guides_proj ON archive_guides(project_id);",
    "CREATE INDEX IF NOT EXISTS idx_archive_guides_sess ON archive_guides(source_session_id);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_archive_guides_path ON archive_guides(file_path);",
    # Cross-session handoff & runtime exchange ledger (Research Session <-> Compute-Ops / Peer Session)
    """
    CREATE TABLE IF NOT EXISTS session_exchanges (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        project_id TEXT,
        source_session_id TEXT,
        source_session_uri TEXT,
        target_session_id TEXT,
        target_session_uri TEXT,
        target_backend TEXT NOT NULL DEFAULT 'lan_compute',
        kind TEXT NOT NULL DEFAULT 'compute_handoff',
        status TEXT NOT NULL DEFAULT 'active',
        revision INTEGER NOT NULL DEFAULT 1,
        max_revisions INTEGER NOT NULL DEFAULT 3,
        budget_hours REAL,
        max_eta_multiplier REAL NOT NULL DEFAULT 2.0,
        projected_hours REAL,
        progress_file TEXT DEFAULT '',
        cwd TEXT DEFAULT '',
        model TEXT DEFAULT '',
        handoff_dir TEXT DEFAULT '',
        runbook_path TEXT DEFAULT '',
        spec_path TEXT DEFAULT '',
        summary_path TEXT DEFAULT '',
        latest_message TEXT DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS session_exchange_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        exchange_id TEXT NOT NULL,
        sender_session_id TEXT DEFAULT '',
        sender_role TEXT NOT NULL DEFAULT 'system',
        event_type TEXT NOT NULL DEFAULT 'note',
        message TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_exchanges_status ON session_exchanges(status, updated_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_exchanges_proj ON session_exchanges(project_id);",
    "CREATE INDEX IF NOT EXISTS idx_exchange_events_ex ON session_exchange_events(exchange_id, id DESC);",
    # Persistent Project Web Apps registry + Human-AI Curation overrides
    """
    CREATE TABLE IF NOT EXISTS web_apps (
        id TEXT PRIMARY KEY,
        file_id TEXT,
        abs_path TEXT NOT NULL UNIQUE,
        rel_path TEXT NOT NULL DEFAULT '',
        source_origin TEXT NOT NULL DEFAULT 'workspace',
        name TEXT NOT NULL,
        title TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        app_kind TEXT NOT NULL DEFAULT 'web_app',
        app_kind_label TEXT NOT NULL DEFAULT '项目网页',
        project_id TEXT,
        source_session_id TEXT,
        source_session_title TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL DEFAULT '',
        size_bytes INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        auto_tags_json TEXT NOT NULL DEFAULT '[]',
        stack_key TEXT NOT NULL DEFAULT '',
        preview_path TEXT NOT NULL DEFAULT '',
        preview_status TEXT NOT NULL DEFAULT 'pending',
        preview_updated_at TEXT NOT NULL DEFAULT '',
        is_verified INTEGER NOT NULL DEFAULT 0,
        is_canonical INTEGER NOT NULL DEFAULT 0,
        is_missing INTEGER NOT NULL DEFAULT 0,
        indexed_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS web_app_overrides (
        app_id TEXT PRIMARY KEY,
        custom_title TEXT,
        custom_project_id TEXT,
        user_tags_json TEXT,
        user_note TEXT,
        is_pinned INTEGER,
        is_canonical INTEGER,
        is_hidden INTEGER,
        updated_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_web_apps_proj ON web_apps(project_id, is_missing, updated_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_web_apps_stack ON web_apps(stack_key, updated_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_web_apps_sha ON web_apps(sha256);",
    "CREATE INDEX IF NOT EXISTS idx_web_apps_session ON web_apps(source_session_id);",
    "CREATE INDEX IF NOT EXISTS idx_web_apps_file ON web_apps(file_id) WHERE file_id IS NOT NULL;",
    # Multi-Session Compute Ops Broker (atomic hardware leases & cross-session job registry)
    """
    CREATE TABLE IF NOT EXISTS compute_jobs (
        job_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        project_id TEXT,
        session_id TEXT,
        session_uri TEXT,
        subagent_id TEXT,
        target TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'agent',
        managed_externally INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'running',
        cores_allocated INTEGER NOT NULL DEFAULT 0,
        p_cores_json TEXT NOT NULL DEFAULT '[]',
        affinity_mask_hex TEXT NOT NULL DEFAULT '',
        hpc_partition TEXT NOT NULL DEFAULT '',
        hpc_quota_mb INTEGER NOT NULL DEFAULT 0,
        isolated_workdir TEXT NOT NULL DEFAULT '',
        workdir TEXT NOT NULL DEFAULT '',
        progress_file TEXT NOT NULL DEFAULT '',
        pid INTEGER,
        budget_hours REAL,
        max_eta_multiplier REAL NOT NULL DEFAULT 2.0,
        pct REAL,
        eta_hours REAL,
        message TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        started_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        expires_at TEXT,
        finished_at TEXT,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS compute_leases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL REFERENCES compute_jobs(job_id) ON DELETE CASCADE,
        pool TEXT NOT NULL,
        resource_key TEXT NOT NULL,
        units INTEGER NOT NULL DEFAULT 1,
        affinity_mask_hex TEXT NOT NULL DEFAULT '',
        hpc_partition TEXT NOT NULL DEFAULT '',
        hpc_quota_mb INTEGER NOT NULL DEFAULT 0,
        task_label TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        managed_externally INTEGER NOT NULL DEFAULT 0,
        pid INTEGER,
        acquired_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        expires_at TEXT,
        released_at TEXT
    );
    """,
    # First-class Human-AI Collaborative Project Semantic Entries (human > agent > auto)
    """
    CREATE TABLE IF NOT EXISTS project_entries (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        entry_key TEXT NOT NULL,
        title TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'deliverable' CHECK(kind IN ('workstream','deliverable','manual','dataset','session_group')),
        origin TEXT NOT NULL DEFAULT 'auto' CHECK(origin IN ('auto','agent','human')),
        is_pinned INTEGER NOT NULL DEFAULT 0,
        is_verified INTEGER NOT NULL DEFAULT 0,
        is_archived INTEGER NOT NULL DEFAULT 0,
        representative_file_id TEXT,
        member_file_ids_json TEXT NOT NULL DEFAULT '[]',
        member_session_ids_json TEXT NOT NULL DEFAULT '[]',
        excluded_file_ids_json TEXT NOT NULL DEFAULT '[]',
        absorbed_keys_json TEXT NOT NULL DEFAULT '[]',
        match_rules_json TEXT NOT NULL DEFAULT '{}',
        human_note TEXT NOT NULL DEFAULT '',
        latest_mtime_iso TEXT,
        oldest_mtime_iso TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(project_id, entry_key)
    );
    """,
)

MIGRATION_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "workspaces": (
        ("group_id", "TEXT DEFAULT ''"),
    ),
    "projects": (
        ("group_id", "TEXT DEFAULT ''"),
    ),
    "files": (
        ("fast_fingerprint", "TEXT"),
        ("fingerprint_algorithm", "TEXT"),
        ("full_sha256", "TEXT"),
        ("hash_verified_at", "TEXT"),
        ("source_revision", "TEXT"),
        ("origin", "TEXT"),
        ("review_state", "TEXT"),
        ("version_state", "TEXT"),
        ("adoption_state", "TEXT"),
        ("deliverable_role", "TEXT"),
    ),
    "ppt_slides": (
        ("source_revision", "TEXT"),
        ("preview_quality", "TEXT DEFAULT 'reconstructed'"),
    ),
    "media_assets": (
        ("full_sha256", "TEXT"),
        ("selected_stream_path", "TEXT"),
        ("coordinate_space", "TEXT"),
        ("provenance_tier", "TEXT"),
        ("context_hint", "TEXT"),
        ("verified_caption", "TEXT"),
    ),
    "conversation_anchors": (
        ("source_coord_kind", "TEXT"),
        ("display_index", "INTEGER"),
        ("is_user_correction", "INTEGER DEFAULT 0"),
    ),
    "knowledge_edges": (
        ("origin", "TEXT DEFAULT 'seed'"),
        ("evidence_count", "INTEGER DEFAULT 0"),
        ("updated_at", "TEXT"),
    ),
    "ranking_state": (
        ("last_research_event_at", "TEXT"),
        ("last_viewed_at", "TEXT"),
        ("last_recommended_at", "TEXT"),
        ("last_progress_at", "TEXT"),
        ("resurf_reason_detail", "TEXT"),
    ),
    "papers": (
        ("duplicate_of", "TEXT DEFAULT ''"),
        ("doc_type", "TEXT DEFAULT 'paper'"),
    ),
    "paper_figures": (
        ("figure_label", "TEXT DEFAULT ''"),
        ("caption_source", "TEXT DEFAULT 'mineru_caption'"),
    ),
    "session_exchanges": (
        ("max_revisions", "INTEGER DEFAULT 3"),
        ("max_eta_multiplier", "REAL DEFAULT 2.0"),
        ("progress_file", "TEXT DEFAULT ''"),
        ("cwd", "TEXT DEFAULT ''"),
        ("model", "TEXT DEFAULT ''"),
    ),
    "project_entries": (
        ("absorbed_keys_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("match_rules_json", "TEXT NOT NULL DEFAULT '{}'"),
    ),
}

MIGRATION_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_files_full_sha256 ON files(full_sha256) WHERE full_sha256 IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_files_fast_fp ON files(size_bytes, fast_fingerprint) WHERE fast_fingerprint IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_files_review_adopt ON files(project_id, review_state, adoption_state);",
    "CREATE INDEX IF NOT EXISTS idx_file_decisions_file ON file_decisions(file_id, decided_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_edge_evidence_edge ON edge_evidence(edge_id, evidence_tier);",
    "CREATE INDEX IF NOT EXISTS idx_media_occ_media ON media_occurrences(media_id, evidence_state);",
    "CREATE INDEX IF NOT EXISTS idx_media_occ_container ON media_occurrences(container_file_id, slide_number);",
    "CREATE INDEX IF NOT EXISTS idx_attention_proj ON attention_events(project_id, event_type, occurred_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_claims_proj ON research_claims(project_id, status, occurred_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_anchors_user_corr ON conversation_anchors(conversation_id, is_user_correction);",
    "CREATE INDEX IF NOT EXISTS idx_edges_origin ON knowledge_edges(origin, source_kind, target_kind);",
    "CREATE INDEX IF NOT EXISTS idx_papers_att_key ON papers(attachment_key);",
    "CREATE INDEX IF NOT EXISTS idx_papers_year ON papers(year DESC);",
    "CREATE INDEX IF NOT EXISTS idx_paper_figures_key ON paper_figures(paper_key, kind, fig_index);",
    "CREATE INDEX IF NOT EXISTS idx_paper_chunks_key ON paper_chunks(paper_key, chunk_idx);",
    "CREATE INDEX IF NOT EXISTS idx_paper_chunks_vec ON paper_chunks(vector_row) WHERE vector_row IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_compute_jobs_status ON compute_jobs(status, updated_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_compute_jobs_session ON compute_jobs(session_id, status);",
    "CREATE INDEX IF NOT EXISTS idx_compute_jobs_origin ON compute_jobs(origin, status);",
    "CREATE INDEX IF NOT EXISTS idx_workspaces_group ON workspaces(group_id);",
    "CREATE INDEX IF NOT EXISTS idx_projects_group ON projects(group_id);",
    "CREATE INDEX IF NOT EXISTS idx_compute_leases_active ON compute_leases(pool, status, resource_key);",
    "CREATE INDEX IF NOT EXISTS idx_compute_leases_job ON compute_leases(job_id, status);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_compute_leases_exclusive ON compute_leases(pool, resource_key) WHERE status = 'active' AND pool IN ('desktop_cpu', 'desktop_gpu', 'hpc_cluster');",
    "CREATE INDEX IF NOT EXISTS idx_project_entries_proj ON project_entries(project_id, is_archived, is_pinned DESC, latest_mtime_iso DESC);",
)


def ensure_migrations(conn: sqlite3.Connection) -> dict[str, Any]:
    """Idempotently add new tables, columns, and indexes on any existing or fresh atlas.db."""
    conn.execute("PRAGMA busy_timeout = 30000;")
    added_columns: list[str] = []
    tables_ensured = 0

    for ddl in MIGRATION_TABLE_DDLS:
        conn.execute(ddl)
        tables_ensured += 1

    existing_tables = {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
    }
    for table, col_specs in MIGRATION_COLUMNS.items():
        if table not in existing_tables:
            continue
        existing_cols = {
            str(r[1]) for r in conn.execute(f"PRAGMA table_info({table});").fetchall()
        }
        for col_name, col_type in col_specs:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type};")
                added_columns.append(f"{table}.{col_name}")

    # Migrate legacy compute_leases unique index to standardized exclusive pool names if needed
    excl_idx_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_compute_leases_exclusive';"
    ).fetchone()
    if excl_idx_row is not None and "'hpc_cluster'" not in str(excl_idx_row[0] or ""):
        conn.execute("DROP INDEX IF EXISTS idx_compute_leases_exclusive;")
        added_columns.append("idx_compute_leases_exclusive:hpc_cluster")

    for idx_sql in MIGRATION_INDEXES:
        conn.execute(idx_sql)

    # Upgrade legacy search_docs CHECK constraint to allow entity_kind in ('guide','web_app') while preserving exact doc_id & FTS5 sync
    if "search_docs" in existing_tables:
        sd_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='search_docs';"
        ).fetchone()
        sd_sql = str(sd_row[0] or "") if sd_row else ""
        if sd_sql and ("'guide'" not in sd_sql or "'web_app'" not in sd_sql):
            conn.execute("DROP TRIGGER IF EXISTS search_docs_ai;")
            conn.execute("DROP TRIGGER IF EXISTS search_docs_ad;")
            conn.execute("DROP TRIGGER IF EXISTS search_docs_au;")
            conn.execute(
                """
                CREATE TABLE search_docs_v2 (
                    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_kind TEXT NOT NULL CHECK(entity_kind IN ('file','slide','media','conversation','anchor','project','guide','web_app')),
                    entity_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL DEFAULT '',
                    project_id TEXT NOT NULL DEFAULT '',
                    domain TEXT NOT NULL DEFAULT 'research',
                    modality TEXT NOT NULL DEFAULT 'doc',
                    title TEXT NOT NULL DEFAULT '',
                    subtitle TEXT NOT NULL DEFAULT '',
                    abstract TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    jieba_tokens TEXT NOT NULL DEFAULT '',
                    rel_path TEXT NOT NULL DEFAULT '',
                    abs_path TEXT NOT NULL DEFAULT '',
                    verify_weight REAL NOT NULL DEFAULT 0.50,
                    is_canonical INTEGER NOT NULL DEFAULT 1,
                    is_excluded INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    content_hash TEXT NOT NULL DEFAULT '',
                    UNIQUE(entity_kind, entity_id)
                );
                """
            )
            conn.execute(
                """
                INSERT INTO search_docs_v2 (
                    doc_id, entity_kind, entity_id, workspace_id, project_id, domain, modality,
                    title, subtitle, abstract, body, jieba_tokens, rel_path, abs_path,
                    verify_weight, is_canonical, is_excluded, updated_at, content_hash
                )
                SELECT
                    doc_id, entity_kind, entity_id, workspace_id, project_id, domain, modality,
                    title, subtitle, abstract, body, jieba_tokens, rel_path, abs_path,
                    verify_weight, is_canonical, is_excluded, updated_at, content_hash
                FROM search_docs;
                """
            )
            conn.execute("DROP TABLE search_docs;")
            conn.execute("ALTER TABLE search_docs_v2 RENAME TO search_docs;")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_search_docs_filter ON search_docs(is_excluded, domain, modality, project_id);"
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS search_docs_ai AFTER INSERT ON search_docs BEGIN
                    INSERT INTO docs_fts_uni(rowid, title, abstract, body, jieba_tokens, rel_path)
                    VALUES (new.doc_id, new.title, new.abstract, new.body, new.jieba_tokens, new.rel_path);
                    INSERT INTO docs_fts_tri(rowid, title, abstract, body, rel_path)
                    VALUES (new.doc_id, new.title, new.abstract, new.body, new.rel_path);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS search_docs_ad AFTER DELETE ON search_docs BEGIN
                    INSERT INTO docs_fts_uni(docs_fts_uni, rowid, title, abstract, body, jieba_tokens, rel_path)
                    VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.jieba_tokens, old.rel_path);
                    INSERT INTO docs_fts_tri(docs_fts_tri, rowid, title, abstract, body, rel_path)
                    VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.rel_path);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS search_docs_au AFTER UPDATE ON search_docs BEGIN
                    INSERT INTO docs_fts_uni(docs_fts_uni, rowid, title, abstract, body, jieba_tokens, rel_path)
                    VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.jieba_tokens, old.rel_path);
                    INSERT INTO docs_fts_uni(rowid, title, abstract, body, jieba_tokens, rel_path)
                    VALUES (new.doc_id, new.title, new.abstract, new.body, new.jieba_tokens, new.rel_path);
                    INSERT INTO docs_fts_tri(docs_fts_tri, rowid, title, abstract, body, rel_path)
                    VALUES ('delete', old.doc_id, old.title, old.abstract, old.body, old.rel_path);
                    INSERT INTO docs_fts_tri(rowid, title, abstract, body, rel_path)
                    VALUES (new.doc_id, new.title, new.abstract, new.body, new.rel_path);
                END;
                """
            )
            added_columns.append("search_docs.entity_kind:guide+web_app")

    # Backfill safe defaults ONLY when NULL rows actually exist (avoids unnecessary write locks!)
    if "knowledge_edges" in existing_tables:
        if conn.execute("SELECT 1 FROM knowledge_edges WHERE origin IS NULL LIMIT 1;").fetchone():
            conn.execute("UPDATE knowledge_edges SET origin = 'seed' WHERE origin IS NULL;")
    if "files" in existing_tables:
        if conn.execute("SELECT 1 FROM files WHERE source_revision IS NULL LIMIT 1;").fetchone():
            conn.execute(
                """
                UPDATE files
                SET source_revision = CAST(size_bytes AS TEXT) || ':' || CAST(mtime_ns AS TEXT)
                WHERE source_revision IS NULL;
                """
            )

    conn.commit()
    return {
        "schema_version": SCHEMA_VERSION,
        "tables_ensured": tables_ensured,
        "added_columns": added_columns,
    }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_stable_id(*parts: str, length: int = 24) -> str:
    h = hashlib.sha1("::".join(parts).encode("utf-8", errors="replace")).hexdigest()
    return h[:length]


def try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """Attempt to load the optional sqlite-vec extension on an open connection."""
    try:
        import sqlite_vec  # type: ignore[import-not-found]

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return True
    except Exception:
        try:
            conn.enable_load_extension(False)
        except Exception:
            pass
        return False


def ensure_vec_table(conn: sqlite3.Connection, dim: int = DEFAULT_EMBEDDING_DIM) -> bool:
    """Create the optional `docs_vec` vec0 virtual table if sqlite-vec is loaded."""
    if not try_load_sqlite_vec(conn):
        return False
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_vec USING vec0(
            doc_id INTEGER PRIMARY KEY,
            embedding float[{int(dim)}] distance_metric=cosine
        );
        """
    )
    conn.commit()
    return True


def get_connection(
    db_path: Path | str | None = None,
    *,
    read_only: bool = False,
    load_vec: bool = False,
) -> sqlite3.Connection:
    """Open a configured SQLite WAL connection (strictly read-only when read_only=True)."""
    target = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    if read_only:
        uri = f"file:{target.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        conn.execute("PRAGMA query_only = ON;")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        conn.execute("PRAGMA cache_size = -32000;")
        conn.execute("PRAGMA temp_store = MEMORY;")

    if load_vec:
        try_load_sqlite_vec(conn)
    return conn


def seed_default_workspaces(conn: sqlite3.Connection) -> None:
    """Register default local read-only workspaces if absent (never writes to source dirs)."""
    now = utc_now_iso()
    corpus_root = get_default_corpus_root()
    corpus_ws_id = get_default_corpus_workspace_id()
    corpus_label = corpus_root.name or "Primary Workspace"
    corpus_domain = "research" if corpus_ws_id != "default-workspace" else "general"
    defaults = [
        (
            corpus_ws_id,
            corpus_label,
            str(corpus_root),
            "corpus",
            corpus_domain,
            1,
            1,
            1 if (corpus_root / ".stfolder").exists() else 0,
            now,
        ),
        (
            ANTIGRAVITY_WORKSPACE_ID,
            "Antigravity Conversations",
            str(ANTIGRAVITY_HOME),
            "agent_antigravity",
            "general",
            1,
            1,
            0,
            now,
        ),
        (
            CODEX_WORKSPACE_ID,
            "OpenAI Codex Sessions",
            str(CODEX_HOME),
            "agent_codex",
            "general",
            1,
            1,
            0,
            now,
        ),
    ]
    if is_optional_module_enabled("zotero") and ZOTERO_HOME.exists():
        defaults.append(
            (
                ZOTERO_WORKSPACE_ID,
                "Zotero Literature Library",
                str(ZOTERO_HOME),
                "reference_zotero",
                "research",
                1,
                1,
                0,
                now,
            )
        )

    conn.executemany(
        """
        INSERT OR IGNORE INTO workspaces (
            id, label, root_path, kind, domain, read_only, enabled, syncthing_detected, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        defaults,
    )


def init_db(
    db_path: Path | str | None = None,
    *,
    init_vec: bool = False,
    embedding_dim: int = DEFAULT_EMBEDDING_DIM,
) -> Path:
    """Initialize atlas.db with all tables, Dual-FTS5 triggers, indexes, and default workspaces."""
    ensure_atlas_dirs()
    target = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    conn = get_connection(target, read_only=False, load_vec=init_vec)
    try:
        for stmt in DDL_STATEMENTS:
            conn.execute(stmt)
        ensure_migrations(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO index_watermarks (source_key, cursor_value, meta_json, updated_at)
            VALUES ('schema_version', ?, '{}', ?);
            """,
            (SCHEMA_VERSION, utc_now_iso()),
        )
        seed_default_workspaces(conn)
        conn.commit()
        if init_vec:
            ensure_vec_table(conn, dim=embedding_dim)
    finally:
        conn.close()
    return target


def upsert_search_doc(
    conn: sqlite3.Connection,
    *,
    entity_kind: str,
    entity_id: str,
    workspace_id: str = "",
    project_id: str = "",
    domain: str = "research",
    modality: str = "doc",
    title: str = "",
    subtitle: str = "",
    abstract: str = "",
    body: str = "",
    jieba_tokens: str = "",
    rel_path: str = "",
    abs_path: str = "",
    verify_weight: float = 0.50,
    is_canonical: int = 1,
    is_excluded: int = 0,
    updated_at: str | None = None,
    content_hash: str = "",
) -> int:
    """Insert or update a unified search_docs row (triggers automatically update Dual-FTS5)."""
    ts = updated_at or utc_now_iso()
    conn.execute(
        """
        INSERT INTO search_docs (
            entity_kind, entity_id, workspace_id, project_id, domain, modality,
            title, subtitle, abstract, body, jieba_tokens, rel_path, abs_path,
            verify_weight, is_canonical, is_excluded, updated_at, content_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(entity_kind, entity_id) DO UPDATE SET
            workspace_id = excluded.workspace_id,
            project_id = excluded.project_id,
            domain = excluded.domain,
            modality = excluded.modality,
            title = excluded.title,
            subtitle = excluded.subtitle,
            abstract = excluded.abstract,
            body = excluded.body,
            jieba_tokens = excluded.jieba_tokens,
            rel_path = excluded.rel_path,
            abs_path = excluded.abs_path,
            verify_weight = excluded.verify_weight,
            is_canonical = excluded.is_canonical,
            is_excluded = excluded.is_excluded,
            updated_at = excluded.updated_at,
            content_hash = excluded.content_hash;
        """,
        (
            entity_kind,
            entity_id,
            workspace_id,
            project_id,
            domain,
            modality,
            title,
            subtitle,
            abstract,
            body,
            jieba_tokens,
            rel_path,
            abs_path,
            float(verify_weight),
            int(is_canonical),
            int(is_excluded),
            ts,
            content_hash,
        ),
    )
    row = conn.execute(
        "SELECT doc_id FROM search_docs WHERE entity_kind = ? AND entity_id = ?;",
        (entity_kind, entity_id),
    ).fetchone()
    return int(row["doc_id"]) if row else -1


def delete_search_doc(conn: sqlite3.Connection, entity_kind: str, entity_id: str) -> None:
    """Remove a search_docs entry (triggers automatically prune Dual-FTS5)."""
    conn.execute(
        "DELETE FROM search_docs WHERE entity_kind = ? AND entity_id = ?;",
        (entity_kind, entity_id),
    )


def get_table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name;"
    ).fetchall()
    return [str(r["name"]) for r in rows]


def check_dual_fts_health(conn: sqlite3.Connection) -> dict[str, Any]:
    """Quick smoke diagnostic confirming schema & FTS5 tables are queryable."""
    tables = set(get_table_names(conn))
    counts: dict[str, int] = {}
    for tbl in (
        "workspaces",
        "projects",
        "files",
        "media_assets",
        "ppt_slides",
        "conversations",
        "conversation_anchors",
        "knowledge_edges",
        "hygiene_findings",
        "search_docs",
        "file_decisions",
        "edge_evidence",
        "media_occurrences",
        "attention_events",
        "research_claims",
        "web_apps",
        "project_entries",
    ):
        if tbl in tables:
            counts[tbl] = int(conn.execute(f"SELECT COUNT(*) AS c FROM {tbl};").fetchone()["c"])
    return {
        "schema_version": SCHEMA_VERSION,
        "has_docs_fts_uni": "docs_fts_uni" in tables,
        "has_docs_fts_tri": "docs_fts_tri" in tables,
        "has_docs_vec": "docs_vec" in tables,
        "counts": counts,
    }
