/**
 * Authoritative TypeScript API & Domain Contract for Research Atlas.
 * Mirrors ARCHITECTURE.md and backend/research_atlas/schema.py 1-to-1.
 * Owned by `architect` — UI builders should add local UI-only types in `src/types/ui.ts`.
 */

export type WorkspaceKind =
  | "corpus"
  | "agent_antigravity"
  | "agent_codex"
  | "reference_zotero"
  | "external_corpus";

export type DomainKind = "general" | "research" | "infra" | "coursework" | "personal" | "hobby";

export type OptionalModuleKey =
  | "mineru"
  | "zotero"
  | "deepseek"
  | "compute_ops"
  | "fastembed"
  | "libreoffice";

export interface OptionalModulesConfig {
  mineru: boolean;
  zotero: boolean;
  deepseek: boolean;
  compute_ops: boolean;
  fastembed: boolean;
  libreoffice: boolean;
}

export type OptionalSkillKey =
  | "paper_library"
  | "compute_ops"
  | "visual_declutter";

export interface OptionalSkillsConfig {
  paper_library: boolean;
  compute_ops: boolean;
  visual_declutter: boolean;
}

export interface WorkspaceGroupRecord {
  id: string;
  name: string;
  color?: string;
  domain?: string;
  paths: string[];
}

export interface WorkspaceGroupsConfig {
  mode: "unified" | "grouped";
  active_group_id: string;
  groups: WorkspaceGroupRecord[];
}

export type ProjectOwnership =
  | "own_primary"
  | "co_author"
  | "collaborator"
  | "industry"
  | "infra"
  | "coursework"
  | "reference"
  | "personal";

export type ProjectStatus = "active" | "dormant" | "completed" | "archived" | "reference";

export type FileArchetype =
  | "manuscript"
  | "verified_note"
  | "ai_dump"
  | "reference_doc"
  | "presentation"
  | "spreadsheet"
  | "code"
  | "model_cad"
  | "micrograph_raw"
  | "plot_figure"
  | "qa_render"
  | "sim_output"
  | "archive"
  | "binary_lib"
  | "config"
  | "other";

export type FileModality = "doc" | "code" | "slide" | "media" | "data" | "archive";

export type VerificationTier =
  | "human_verified"
  | "canonical"
  | "ai_draft"
  | "reference"
  | "regenerable"
  | "superseded"
  | "excluded";

export type MediaModality =
  | "sem"
  | "tem"
  | "fib"
  | "om"
  | "ebsd"
  | "plot"
  | "figure"
  | "cad"
  | "slide_embed"
  | "other";

export type AgentKind = "antigravity" | "antigravity_cli" | "codex";

export type AnchorKind =
  | "conclusion"
  | "pivot"
  | "refutation"
  | "bug_fix"
  | "question"
  | "artifact_summary"
  | "hypothesis"
  | "parameter_correction";

export type SearchModality =
  | "all"
  | "doc"
  | "code"
  | "slide"
  | "media"
  | "session"
  | "data"
  | "project";

export type EntityKind = "file" | "slide" | "media" | "conversation" | "anchor" | "project" | "guide";

export type HygieneFindingType =
  | "secret_exposure"
  | "pii_excluded"
  | "sync_conflict"
  | "exact_duplicate"
  | "redundant_build"
  | "stale_archive"
  | "version_clutter"
  | "stray_path_bug"
  | "office_lock"
  | "vendored_dump"
  | "reparse_junction"
  | "stray_root_file";

export type HygieneSeverity = "critical" | "warning" | "info";

export type ProjectActionType =
  | "snooze"
  | "resume"
  | "shelve"
  | "archive"
  | "pin"
  | "unpin"
  | "set_deadline";

export type OpenActionKind =
  | "explorer_select"
  | "explorer_dir"
  | "default_app"
  | "open_at_page"
  | "vscode"
  | "codex_thread"
  | "codex_new"
  | "antigravity_cli"
  | "antigravity_prompt"
  | "zotero_item";

export type CoordinateSpace = "real_space" | "reciprocal_space" | "spectrum_map" | "unknown";

export type RegistrationState =
  | "verified_registered"
  | "related_cross_space"
  | "candidate_same_fov"
  | "unregistered";

export type ProvenanceTier =
  | "exact_embed"
  | "dhash_match"
  | "dhash_ambiguous"
  | "sibling_log"
  | "folder_context"
  | "none";

export type PreviewQuality = "rendered" | "reconstructed" | "unavailable";

export type SourceCoordKind = "step_index" | "rollout_ordinal" | "jsonl_line";

export type CoordinateStatus = "exact" | "indexed_anchor_only" | "raw_unavailable";

export type EvidenceTier =
  | "direct_evidence"
  | "inferred_evidence"
  | "related_context"
  | "seed_prior";

export type AttentionEventType =
  | "impression"
  | "open"
  | "resume"
  | "snooze"
  | "dismiss"
  | "blocked"
  | "progress"
  | "completed";

export type ProjectFilesTab = "adopted" | "raw_data" | "ai_draft" | "historical" | "all";

export interface MediaOccurrence {
  id?: number;
  media_id?: string;
  container_file_id: string;
  container_name?: string | null;
  container_rel_path?: string | null;
  slide_id?: string | null;
  slide_number?: number | null;
  match_method: string;
  match_distance?: number | null;
  second_best_distance?: number | null;
  tie_count?: number;
  confidence?: number;
  evidence_state?: string | null;
  snippet?: string | null;
  created_at?: string | null;
}

export interface SourceCoordinate {
  kind: "step_index" | "rollout_ordinal" | "jsonl_line" | string;
  value: number;
  session_id?: string | null;
  anchor_id?: string | null;
}

export interface CausalEdgeRecord {
  id: string;
  source_id: string;
  source_name?: string | null;
  source_project_id?: string | null;
  target_id: string;
  target_name?: string | null;
  target_project_id?: string | null;
  relation:
    | "reads"
    | "generates"
    | "declares_output"
    | "embedded_in"
    | "decided_at"
    | "shares_content"
    | "uses_calibration"
    | "discusses"
    | string;
  evidence_state?: "direct" | "inferred" | "ambiguous" | string;
  source_line?: number | null;
  def_line?: number | null;
  cross_project?: boolean;
  peer_project_id?: string | null;
  peer_project_name?: string | null;
  peer_short_label?: string | null;
  source_coord?: SourceCoordinate | null;
  label_zh?: string | null;
}

export interface ProjectResonanceEvidence {
  peer_project_id: string;
  peer_short_label?: string | null;
  peer_project_name?: string | null;
  shared_file_id?: string | null;
  shared_title?: string | null;
  shared_thumb_url?: string | null;
  evidence_state?: string | null;
  concise_reason_zh: string;
}

export interface EdgeEvidenceItem {
  id?: number;
  edge_id?: number;
  evidence_tier: EvidenceTier | string;
  source_kind: string;
  source_id: string;
  title?: string | null;
  detail?: string | null;
  occurred_at?: string | null;
  file_id?: string | null;
  media_id?: string | null;
  session_id?: string | null;
  step_index?: number | null;
  project_id?: string | null;
  thumb_url?: string | null;
  abs_path?: string | null;
  rel_path?: string | null;
  ext?: string | null;
  human_summary?: string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  source_coord?: SourceCoordinate | null;
}

export interface VectorStatus {
  configured: boolean;
  available: boolean;
  embedded_docs?: number;
  total_docs?: number;
  coverage_pct: number;
}

export interface IndexCoverage {
  pdf?: { total: number; extracted: number; coverage_pct?: number };
  pptx?: {
    total_decks: number;
    decks_indexed?: number;
    slides_indexed: number;
    canonical_total?: number;
    canonical_indexed?: number;
  };
  csv_dat?: { total: number; extracted: number; coverage_pct?: number };
  vector?: VectorStatus;
  media?: {
    total: number;
    fovs?: number;
    with_occurrences?: number;
    verified_captions?: number;
  };
  autonomous_edges?: {
    seed: number;
    inferred_evidence: number;
    evidence_rows: number;
  };
  pdf_total?: number;
  pdf_extracted?: number;
  pptx_total?: number;
  pptx_indexed?: number;
  slides_indexed?: number;
  csv_total?: number;
  csv_extracted?: number;
  media_occurrences?: number;
  media_fovs?: number;
}

// ---------------------------------------------------------------------------
// Core Records
// ---------------------------------------------------------------------------

export interface WorkspaceRecord {
  id: string;
  label: string;
  root_path: string;
  kind: WorkspaceKind;
  domain: DomainKind;
  group_id?: string | null;
  read_only: boolean;
  enabled: boolean;
  syncthing_detected: boolean;
  last_indexed_at: string | null;
  file_count: number;
  total_bytes: number;
  created_at: string;
}

export interface RankingStateRecord {
  project_id: string;
  s_main: number;
  s_resurf: number;
  activity_score: number;
  importance_prior: number;
  urgency_factor: number;
  bridge_factor: number;
  cross_link_degree: number;
  age_days: number;
  memory_stability_days: number;
  retrievability: number;
  forgetting_deficit: number;
  context_similarity: number;
  ucb_bonus: number;
  resurf_impressions: number;
  snooze_count: number;
  snoozed_until: string | null;
  is_archived: boolean;
  is_pinned: boolean;
  explanation: Record<string, number | string | boolean>;
  computed_at: string;
  last_research_event_at?: string | null;
  last_viewed_at?: string | null;
  last_recommended_at?: string | null;
  last_progress_at?: string | null;
  resurf_reason_detail?: string | null;
}

export interface ProjectSummary {
  id: string;
  workspace_id: string;
  parent_id: string | null;
  name: string;
  short_label: string;
  summary: string;
  ownership: ProjectOwnership;
  status: ProjectStatus;
  domain: DomainKind;
  group_id?: string | null;
  verify_tier: number;
  is_pinned: boolean;
  deadline_at: string | null;
  open_loop_score: number;
  open_loops: string[];
  tags: string[];
  canonical_file_ids: string[];
  file_count: number;
  active_size_bytes: number;
  doc_count: number;
  media_count: number;
  slide_count: number;
  session_count: number;
  velocity_7d: number;
  velocity_30d: number;
  velocity_90d: number;
  sparkline_30d: number[];
  last_activity_at: string | null;
  ranking: RankingStateRecord | null;
  hero_visual_url?: string | null;
  hero_visual_label?: string | null;
  hero_file_id?: string | null;
  resonance_evidence?: ProjectResonanceEvidence | null;
}

export interface ProjectPathRecord {
  id: number;
  project_id: string;
  workspace_id: string;
  rel_path: string;
  path_role: "primary" | "data" | "figures" | "manuscript" | "code" | "reference" | "stray";
  match_priority: number;
}

export interface FileRecord {
  id: string;
  workspace_id: string;
  project_id: string | null;
  rel_path: string;
  abs_path: string;
  parent_dir: string;
  name: string;
  ext: string;
  size_bytes: number;
  mtime_iso: string;
  content_hash: string | null;
  archetype: FileArchetype;
  modality: FileModality;
  verification_tier: VerificationTier;
  verify_weight: number;
  is_canonical: boolean;
  is_regenerable: boolean;
  is_excluded: boolean;
  exclude_reason: string | null;
  one_line_abstract: string;
  extracted_text_preview: string;
  page_count: number | null;
  metadata: Record<string, unknown>;
  source_revision?: string | null;
  fast_fingerprint?: string | null;
  fingerprint_algorithm?: string | null;
  full_sha256?: string | null;
  origin?: string | null;
  review_state?: string | null;
  version_state?: string | null;
  adoption_state?: string | null;
  decision_note?: string | null;
  thumb_url?: string | null;
  human_summary?: string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  source_coord?: SourceCoordinate | null;
}

export interface VersionCluster {
  cluster_key: string;
  canonical_file: FileRecord;
  superseded_files: Array<{
    file: FileRecord;
    relation: "supersedes" | "duplicate_of" | "derived_from" | "conflict_copy";
    confidence: number;
    reason: string;
  }>;
  superseded_bytes: number;
}

export interface InheritedCaptionSource {
  source_kind: "ppt_slide" | "docx" | "sibling_log" | "folder_context";
  source_id: string;
  match_method: "sha256" | "dhash" | "filename" | "sibling";
  label: string;
}

export interface MediaAssetRecord {
  id: string;
  file_id: string;
  workspace_id: string;
  project_id: string | null;
  rel_path: string;
  abs_path: string;
  name: string;
  modality: MediaModality;
  format: string;
  width_px: number | null;
  height_px: number | null;
  size_bytes: number;
  content_hash: string | null;
  dhash: string | null;
  instrument_vendor: string | null;
  instrument_model: string | null;
  pixel_size_nm: number | null;
  magnification: string | null;
  accelerating_kv: number | null;
  working_distance_mm: number | null;
  detector: string | null;
  acquisition_time: string | null;
  instrument_meta: Record<string, unknown>;
  ocr_text: string;
  inherited_caption: string;
  inherited_from: InheritedCaptionSource[];
  vlm_caption: string;
  thumb_url: string;
  indexed_at: string;
  full_sha256?: string | null;
  selected_stream_path?: string | null;
  coordinate_space?: CoordinateSpace | string | null;
  registration_state?: RegistrationState | string | null;
  registration_reason?: string | null;
  provenance_tier?: ProvenanceTier | string | null;
  context_hint?: string | null;
  verified_caption?: string | null;
  occurrences?: MediaOccurrence[];
}

export interface SlideDeckSummary {
  file_id: string;
  name: string;
  rel_path: string;
  abs_path: string;
  project_id: string | null;
  slide_count: number;
  size_bytes: number;
  mtime_iso: string;
  is_canonical: boolean;
  first_slide_title: string;
}

export interface PptSlideRecord {
  id: string;
  file_id: string;
  project_id: string | null;
  slide_no: number;
  title: string;
  body_text: string;
  speaker_notes: string;
  tables_text: string;
  embedded_media_count: number;
  thumb_url: string | null;
  source_revision?: string | null;
  preview_quality?: PreviewQuality | string | null;
}

export interface ConversationArtifact {
  name: string;
  path: string;
  summary: string;
}

export interface ConversationSummary {
  id: string;
  native_id: string;
  agent: AgentKind;
  workspace_id: string | null;
  project_id: string | null;
  project_name: string | null;
  domain: DomainKind;
  title: string;
  preview: string;
  cwd: string;
  source_path: string;
  parent_conversation_id: string | null;
  fork_of_id: string | null;
  start_step_index: number;
  step_count: number;
  tokens_used: number;
  model: string;
  is_archived: boolean;
  is_pinned: boolean;
  artifacts: ConversationArtifact[];
  deep_link_uri: string;
  anchor_count: number;
  created_at: string | null;
  last_modified_at: string;
}

export interface AnchorHit {
  id: string;
  conversation_id: string;
  native_conversation_id: string;
  conversation_title: string;
  project_id: string | null;
  project_name: string | null;
  agent: AgentKind;
  domain: DomainKind;
  anchor_kind: AnchorKind;
  step_index: number | null;
  line_number: number | null;
  turn_id: string | null;
  rollout_ordinal: number | null;
  role: "user" | "assistant" | "pair";
  title: string;
  summary: string;
  excerpt: string;
  topic_tags: string[];
  linked_paths: string[];
  hydrated_from_full: boolean;
  signal_score: number;
  deep_link_uri: string;
  created_at: string;
  score?: number;
  source_coord_kind?: SourceCoordKind | string | null;
  source_coord?: SourceCoordinate | null;
  display_index?: number | null;
  is_user_correction?: boolean | number | null;
}

export interface TranscriptTurnRecord {
  coordinate: number;
  turn_id: string | null;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  created_at: string | null;
  is_anchor: boolean;
  anchor_id: string | null;
  hydrated_from_full: boolean;
  source_coord_kind?: SourceCoordKind | string | null;
  display_index?: number | null;
  coordinate_status?: CoordinateStatus | string | null;
  is_user_correction?: boolean | number | null;
}

export interface KnowledgeEdgeRecord {
  id: number;
  source_kind: EntityKind | "concept";
  source_id: string;
  target_kind: EntityKind | "concept";
  target_id: string;
  edge_type: string;
  label: string;
  weight: number;
  evidence_anchor: string;
  valid_at: string | null;
  invalid_at: string | null;
  origin?: "seed" | "inferred_evidence" | string;
  evidence_count?: number;
  evidence_tier?: EvidenceTier | string;
  evidence?: EdgeEvidenceItem[];
}

export interface HygieneSampleItem {
  file_id?: string | null;
  rel_path?: string | null;
  abs_path?: string | null;
  name?: string | null;
  ext?: string | null;
  size_bytes?: number | null;
  mtime_iso?: string | null;
  human_summary?: string | null;
  thumb_url?: string | null;
}

export interface HygieneFinding {
  id: string;
  workspace_id: string;
  project_id: string | null;
  finding_type: HygieneFindingType;
  severity: HygieneSeverity;
  title: string;
  detail: string;
  wasted_bytes: number;
  item_count: number;
  sample_paths: string[];
  sample_items?: HygieneSampleItem[];
  recommendation: string;
  is_dismissed: boolean;
  detected_at: string;
}

// ---------------------------------------------------------------------------
// API Response & Request Contracts
// ---------------------------------------------------------------------------

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  schema_version: string;
  db_path: string;
  db_exists: boolean;
  watcher_running: boolean;
  capabilities: {
    dual_fts5: boolean;
    sqlite_vec: boolean;
    fastembed: boolean;
    rapidocr: boolean;
    soffice_available: boolean;
    deepseek_configured: boolean;
    offline_mode: boolean;
  };
  counts: {
    workspaces: number;
    projects: number;
    files: number;
    media_assets: number;
    ppt_slides: number;
    conversations: number;
    conversation_anchors: number;
    knowledge_edges: number;
    hygiene_findings: number;
    search_docs: number;
  };
  last_indexed_at: string | null;
  optional_modules?: Partial<OptionalModulesConfig>;
  optional_skills?: Partial<OptionalSkillsConfig>;
  onboarding_completed?: boolean;
  workspace_groups?: WorkspaceGroupsConfig;
}

export type ArchiveGuideCategory =
  | "remote_compute"
  | "workflow"
  | "instrument_sop"
  | "troubleshooting"
  | "research_summary";

export interface ArchiveGuideRecord {
  id: string;
  ref: string;
  slug: string;
  title: string;
  category: ArchiveGuideCategory | string;
  category_label_zh: string;
  summary: string;
  triggers: string[];
  file_path: string;
  file_uri: string;
  file_exists: boolean;
  origin: "atlas_store" | "corpus_frontmatter" | "external_registered" | string;
  project_id: string | null;
  source_session_id: string | null;
  source_session_uri: string | null;
  source_step: number | null;
  is_pinned: boolean;
  chars: number;
  content_preview: string;
  content_md?: string;
  created_at: string;
  updated_at: string;
}

export interface ArchiveGuideListResponse {
  ok: boolean;
  total: number;
  categories?: Record<string, string>;
  items: ArchiveGuideRecord[];
}

export interface GuideSaveRequest {
  title?: string | null;
  summary?: string | null;
  category?: ArchiveGuideCategory | string | null;
  triggers?: string[] | string | null;
  file_path?: string | null;
  content_md?: string | null;
  source_session?: string | null;
  source_step?: number | null;
  project_id?: string | null;
  pinned?: boolean;
}

export interface OverviewResponse {
  generated_at: string;
  totals: {
    workspaces: number;
    projects: number;
    active_files: number;
    active_size_bytes: number;
    media_assets: number;
    ppt_slides: number;
    conversations: number;
    anchors: number;
    hygiene_warnings: number;
    reclaimable_bytes: number;
    archive_guides?: number;
  };
  active_radar: ProjectSummary[];
  resurface_orbit: ProjectSummary[];
  recent_anchors: AnchorHit[];
  recent_canonical_files: FileRecord[];
  critical_hygiene: HygieneFinding[];
  archive_guides?: ArchiveGuideRecord[];
}

export interface ProjectListResponse {
  total: number;
  items: ProjectSummary[];
}

export interface ProjectDetailResponse {
  project: ProjectSummary;
  children: ProjectSummary[];
  paths: ProjectPathRecord[];
  canonical_files: FileRecord[];
  version_clusters: VersionCluster[];
  recent_files: FileRecord[];
  media_highlights: MediaAssetRecord[];
  slide_decks: SlideDeckSummary[];
  conversations: ConversationSummary[];
  anchors: AnchorHit[];
  edges: KnowledgeEdgeRecord[];
}

export interface ProjectActionRequest {
  action: ProjectActionType;
  snooze_days?: number;
  deadline_at?: string | null;
}

export interface ProjectActionResponse {
  ok: boolean;
  project_id: string;
  action: ProjectActionType;
  ranking: RankingStateRecord;
  status: ProjectStatus;
  is_pinned: boolean;
  deadline_at: string | null;
}

export interface FolderTreeNode {
  rel_path: string;
  name: string;
  file_count: number;
  size_bytes: number;
  last_modified_at: string | null;
  project_id: string | null;
  dominant_ext: string;
  has_children: boolean;
  clutter_flags: string[];
  children?: FolderTreeNode[];
}

export interface DataSuiteFileItem {
  file_id: string;
  name: string;
  rel_path?: string | null;
  abs_path?: string | null;
  ext?: string | null;
  size_bytes?: number | null;
  mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
  human_summary?: string | null;
  thumb_url?: string | null;
  script_preview_lines?: string[];
  source_line?: number | null;
  cross_project?: boolean;
  peer_project_id?: string | null;
  peer_short_label?: string | null;
  origin_project_id?: string | null;
  origin_project_name?: string | null;
}

export interface DataSuiteRecord {
  suite_id: string;
  suite_kind:
    | "ir_thermography"
    | "sem_linescan_eds"
    | "ebsd_series"
    | "xrd_gixrd"
    | "diffusion_profile"
    | "sim_sweep"
    | "tabular_suite"
    | string;
  specimen_label: string;
  params_label: string;
  curve_thumb_url?: string | null;
  has_paired_plot?: boolean;
  paired_plot_files?: DataSuiteFileItem[];
  data_files: DataSuiteFileItem[];
  script_files?: DataSuiteFileItem[];
  total_count: number;
  primary_path?: string | null;
  folder_abs_path?: string | null;
  folder_rel_path?: string | null;
  total_bytes?: number | null;
  contains_target?: boolean;
  project_id?: string | null;
  mtime_iso?: string | null;
  latest_mtime_iso?: string | null;
  oldest_mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
  causal_edges?: CausalEdgeRecord[];
}

export interface StructureRecentActivityItem {
  id: string;
  kind: "file" | "session";
  title: string;
  rel_path?: string | null;
  abs_path?: string | null;
  branch_key?: string | null;
  branch_label?: string | null;
  subfolder_label?: string | null;
  mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
  ext?: string | null;
  modality?: string | null;
  summary?: string | null;
  thumb_url?: string | null;
  file_id?: string | null;
  session_id?: string | null;
  project_id?: string | null;
  project_label?: string | null;
}

export interface StructureRecentActivity {
  window_days: number;
  recent_file_count: number;
  recent_session_count: number;
  latest_items: StructureRecentActivityItem[];
}

export type ProjectEntryKind =
  | "workstream"
  | "deliverable"
  | "manual"
  | "dataset"
  | "session_group"
  | string;

export type ProjectEntryOrigin = "auto" | "agent" | "human" | string;

export interface ProjectEntryFileItem {
  file_id: string;
  id?: string;
  name: string;
  rel_path?: string | null;
  abs_path?: string | null;
  subfolder_label?: string | null;
  ext?: string | null;
  size_bytes?: number | null;
  mtime_iso?: string | null;
  updated_at?: string | null;
  last_modified_at?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
  human_summary?: string | null;
  summary?: string | null;
  thumb_url?: string | null;
  preview_kind?: string | null;
  media_id?: string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  verification_tier?: string | null;
  relation_tag?: string | null;
}

export interface ProjectEntrySessionItem {
  session_id?: string;
  conversation_id?: string;
  id?: string;
  anchor_id?: string | null;
  title: string;
  summary?: string | null;
  agent?: AgentKind | string | null;
  step_index?: number | null;
  rollout_ordinal?: number | null;
  source_coord?: SourceCoordinate | null;
  mtime_iso?: string | null;
  last_modified_at?: string | null;
  updated_at?: string | null;
  created_at?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
}

export interface ProjectEntryRecord {
  id: string;
  project_id: string;
  entry_key: string;
  title: string;
  summary?: string | null;
  kind: ProjectEntryKind;
  origin: ProjectEntryOrigin;
  is_pinned: boolean;
  is_verified: boolean;
  is_archived: boolean;
  representative_file_id?: string | null;
  representative_thumb_url?: string | null;
  representative_ext?: string | null;
  representative_name?: string | null;
  subfolder_label?: string | null;
  human_note?: string | null;
  latest_mtime_iso?: string | null;
  oldest_mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
  recent_count_7d?: number;
  sort_order?: number;
  primary_count?: number;
  versions_count?: number;
  process_count?: number;
  session_count?: number;
  primary_files: ProjectEntryFileItem[];
  versions_and_duplicates?: ProjectEntryFileItem[];
  process_artifacts?: ProjectEntryFileItem[];
  related_sessions?: ProjectEntrySessionItem[];
  source_project_id?: string | null;
  source_project_label?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export type ActivityTimelineBucketKey =
  | "today"
  | "yesterday"
  | "this_week"
  | "this_month"
  | "earlier"
  | string;

export interface ActivityTimelineItem {
  id: string;
  kind: "file" | "session" | "entry" | string;
  bucket?: ActivityTimelineBucketKey;
  title: string;
  entry_id?: string | null;
  entry_title?: string | null;
  rel_path?: string | null;
  abs_path?: string | null;
  subfolder_label?: string | null;
  branch_label?: string | null;
  ext?: string | null;
  summary?: string | null;
  delta_label?: string | null;
  thumb_url?: string | null;
  file_id?: string | null;
  session_id?: string | null;
  project_id?: string | null;
  project_label?: string | null;
  mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
}

export interface ActivityTimelineBucket {
  bucket: ActivityTimelineBucketKey;
  label?: string;
  label_zh?: string;
  count?: number;
  items: ActivityTimelineItem[];
}

export interface ProjectEntriesResponse {
  ok?: boolean;
  project_id: string;
  project_name?: string | null;
  last_activity_at?: string | null;
  total_entries?: number;
  entries: ProjectEntryRecord[];
  activity_timeline?: Array<ActivityTimelineBucket | ActivityTimelineItem>;
  recent_activity?: StructureRecentActivity | null;
}

export interface ProjectEntryUpsertRequest {
  entry_key?: string | null;
  title: string;
  summary?: string | null;
  human_note?: string | null;
  kind?: ProjectEntryKind;
  file_ids?: string[];
  session_ids?: string[];
  is_pinned?: boolean;
  is_verified?: boolean;
  origin?: "human" | "agent" | "auto";
}

export interface ProjectEntryPatchRequest {
  title?: string | null;
  summary?: string | null;
  human_note?: string | null;
  kind?: ProjectEntryKind;
  is_pinned?: boolean;
  is_verified?: boolean;
  is_archived?: boolean;
  add_file_ids?: string[];
  remove_file_ids?: string[];
  origin?: "human" | "agent";
}

export interface ProjectEntryMergeRequest {
  source_entry_ids: string[];
  target_entry_id: string;
  title?: string | null;
  summary?: string | null;
  origin?: "human" | "agent";
}

export interface ProjectEntryAgentPromptResponse {
  ok?: boolean;
  project_id: string;
  prompt?: string;
  prompt_zh?: string;
  prompt_en?: string;
  entry_count?: number;
  recent_count?: number;
}

export interface FolderTreeResponse {
  workspace_id: string;
  root_path: string;
  path: string;
  nodes: FolderTreeNode[];
  files: FileRecord[];
  data_suites?: DataSuiteRecord[];
  total_files?: number;
  files_offset?: number;
  files_limit?: number;
}

export interface FootprintNode {
  name: string;
  rel_path: string;
  size_bytes: number;
  file_count: number;
  project_id: string | null;
  children?: FootprintNode[];
}

export interface ArchetypeStat {
  archetype: FileArchetype;
  file_count: number;
  size_bytes: number;
}

export interface FolderFootprintResponse {
  workspace_id: string;
  total_bytes: number;
  total_files: number;
  tree: FootprintNode;
  by_archetype: ArchetypeStat[];
}

export interface GraphNode {
  id: string;
  kind: "project" | "concept" | "file" | "conversation" | "media";
  label: string;
  short_label: string;
  project_id: string | null;
  parent_id: string | null;
  domain?: DomainKind | string;
  group_id?: string | null;
  status: ProjectStatus | "active";
  verify_tier: number;
  s_main: number;
  s_resurf: number;
  size_metric: number;
  is_resurface_candidate: boolean;
  tags: string[];
  sparkline_30d: number[];
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  edge_type: string;
  label: string;
  weight: number;
  evidence_anchor: string;
  origin?: "seed" | "inferred_evidence" | string;
  evidence_count?: number;
  evidence_tier?: EvidenceTier | string;
  evidence?: EdgeEvidenceItem[];
}

export interface GraphResponse {
  scope: "global" | "ego";
  center_id: string | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface SearchMatchLocation {
  label: string;
  page?: number | null;
  line?: number | null;
  slide_no?: number | null;
  step_index?: number | null;
  excerpt?: string | null;
  snippet?: string | null;
  matched_terms?: string[];
}

export interface SearchHit {
  doc_id: number;
  entity_kind: EntityKind;
  entity_id: string;
  modality: Exclude<SearchModality, "all">;
  workspace_id: string;
  project_id: string | null;
  project_name: string | null;
  title: string;
  subtitle: string;
  snippet: string;
  rel_path: string;
  abs_path: string;
  verify_weight: number;
  is_canonical: boolean;
  score: number;
  channels: string[];
  updated_at: string;
  thumb_url?: string | null;
  slide_no?: number | null;
  file_id?: string | null;
  conversation_id?: string | null;
  step_index?: number | null;
  rollout_ordinal?: number | null;
  agent?: AgentKind | null;
  deep_link_uri?: string | null;
  human_summary?: string | null;
  ext?: string | null;
  size_bytes?: number | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  verification_tier?: VerificationTier | string | null;
  review_state?: string | null;
  adoption_state?: string | null;
  is_primary_target?: boolean;
  match_locations?: SearchMatchLocation[];
  source_coord?: SourceCoordinate | null;
}

export interface SearchProjectNetworkRelation {
  target_project_id: string;
  relation?: string | null;
  label?: string | null;
  edge_id?: string | number | null;
  edge_type?: string | null;
  direction?: string | null;
  shared_file_id?: string | null;
}

export interface SearchProjectNetworkNode {
  project_id: string | null;
  project_name: string;
  short_label?: string | null;
  hit_count: number;
  max_score: number;
  top_targets: SearchHit[];
  related_projects?: SearchProjectNetworkRelation[];
}

export interface SearchProjectNetwork {
  query: string;
  total_projects?: number;
  total_targets?: number;
  projects: SearchProjectNetworkNode[];
  causal_edges?: CausalEdgeRecord[];
}

export interface DeepSeekCitation {
  citation_key: string;
  doc_id: number;
  entity_kind: EntityKind;
  entity_id: string;
  title: string;
}

export interface DeepSeekAugmentation {
  used: boolean;
  model: string;
  expanded_terms: string[];
  answer_markdown: string;
  citations: DeepSeekCitation[];
  reranked_doc_ids: number[];
  fallback_reason: string | null;
}

export interface SearchResponse {
  query: string;
  mode: "local" | "deepseek";
  modality: SearchModality;
  stage1_ms: number;
  stage2_ms: number | null;
  total_hits: number;
  channels_used: string[];
  vector_status?: VectorStatus | null;
  hits: SearchHit[];
  deepseek: DeepSeekAugmentation | null;
  project_network?: SearchProjectNetwork | null;
}

export interface MediaListResponse {
  total: number;
  items: MediaAssetRecord[];
  modality_counts: Record<string, number>;
}

export interface SlidesResponse {
  file: FileRecord;
  total_slides: number;
  slides: PptSlideRecord[];
}

export interface SessionListResponse {
  total: number;
  items: ConversationSummary[];
}

export interface SessionTimelineResponse {
  conversation: ConversationSummary;
  anchors: AnchorHit[];
  turns: TranscriptTurnRecord[];
  linked_sessions: ConversationSummary[];
  linked_files: FileRecord[];
  source_coord_kind?: SourceCoordKind | string | null;
  coordinate_status?: CoordinateStatus | string | null;
}

export interface ProjectSubprojectCount {
  id: string;
  name: string;
  short_label?: string | null;
  count?: number;
  adopted_count?: number;
  file_count?: number;
}

export interface ProjectFilesResponse {
  project_id?: string;
  subproject_id?: string | null;
  is_umbrella?: boolean;
  tab: ProjectFilesTab;
  items: FileRecord[];
  total: number;
  offset: number;
  limit: number;
  counts?: {
    adopted: number;
    raw_data?: number;
    ai_draft: number;
    historical: number;
    all: number;
  };
  subprojects?: ProjectSubprojectCount[];
  data_suites?: DataSuiteRecord[];
  highlighted_file?: FileRecord | null;
}

export interface FileDecisionRequest {
  review_state?: string | null;
  adoption_state?:
    | "adopted"
    | "submitted"
    | "published"
    | "proposed"
    | "candidate"
    | "withdrawn"
    | "hidden_from_kr"
    | "rejected_noise"
    | "reset"
    | string
    | null;
  note?: string | null;
  reset?: boolean;
}

export interface FileDecisionResponse {
  ok: boolean;
  file_id: string;
  review_state?: string | null;
  adoption_state?: string | null;
  is_canonical?: boolean;
  file?: FileRecord;
}

export interface AttentionEventRequest {
  project_id: string;
  event_type: AttentionEventType;
  recommendation_id?: string | null;
  source?: string;
  outcome?: string | null;
  detail?: string | null;
  snooze_days?: number;
}

export interface AttentionEventResponse {
  ok: boolean;
  event_id?: number;
  project_id: string;
  event_type: AttentionEventType;
}

export interface SessionLocateResponse {
  query: string;
  elapsed_ms: number;
  total: number;
  hits: AnchorHit[];
}

export interface HygieneResponse {
  total: number;
  total_wasted_bytes: number;
  summary_by_type: Record<string, { count: number; wasted_bytes: number }>;
  items: HygieneFinding[];
}

export interface WorkspaceListResponse {
  items: WorkspaceRecord[];
}

export interface WorkspaceCreateRequest {
  id?: string;
  label: string;
  root_path: string;
  kind?: WorkspaceKind;
  domain?: DomainKind;
  enabled?: boolean;
}

export type PaperParserMode = "auto" | "pymupdf" | "mineru";
export type PaperMineruTier = "basic" | "standard" | "advanced";

export interface SettingsPublicResponse {
  deepseek_base_url: string;
  deepseek_model: string;
  deepseek_timeout_s: number;
  deepseek_key_configured: boolean;
  deepseek_key_masked: string | null;
  offline_mode: boolean;
  enable_ocr: boolean;
  enable_embeddings: boolean;
  embedding_model: string;
  embedding_dim: number;
  theme: "light" | "dark";
  available_models?: string[];
  // Paper Library settings
  paper_zotero_home?: string;
  paper_parser?: PaperParserMode;
  paper_mineru_tier?: PaperMineruTier;
  siliconflow_base_url?: string;
  siliconflow_key_configured?: boolean;
  siliconflow_key_masked?: string | null;
  siliconflow_key_source?: "env" | "atlas_secrets" | "dsh_fallback" | "none";
  paper_embedding_model?: string;
  paper_rerank_model?: string;
  paper_enable_rerank?: boolean;
  paper_vsearch_max_per_paper?: number;
  paper_vsearch_include_refs?: boolean;
  paper_figures_include_mineru_parse?: boolean;
  // Onboarding, optional heavy modules, companion skills & workspace groups
  optional_modules?: Partial<OptionalModulesConfig>;
  optional_skills?: Partial<OptionalSkillsConfig>;
  workspace_groups?: WorkspaceGroupsConfig;
  onboarding_completed?: boolean;
}

export interface SettingsUpdateRequest {
  deepseek_base_url?: string;
  deepseek_model?: string;
  deepseek_timeout_s?: number;
  deepseek_api_key?: string | null;
  clear_deepseek_key?: boolean;
  offline_mode?: boolean;
  enable_ocr?: boolean;
  enable_embeddings?: boolean;
  theme?: "light" | "dark";
  // Paper Library settings
  paper_zotero_home?: string;
  paper_parser?: PaperParserMode;
  paper_mineru_tier?: PaperMineruTier;
  siliconflow_base_url?: string;
  siliconflow_api_key?: string | null;
  clear_siliconflow_key?: boolean;
  paper_embedding_model?: string;
  paper_rerank_model?: string;
  paper_enable_rerank?: boolean;
  paper_vsearch_max_per_paper?: number;
  paper_vsearch_include_refs?: boolean;
  paper_figures_include_mineru_parse?: boolean;
  // Onboarding, optional heavy modules, companion skills & workspace groups
  optional_modules?: Partial<OptionalModulesConfig>;
  optional_skills?: Partial<OptionalSkillsConfig>;
  workspace_groups?: WorkspaceGroupsConfig;
  onboarding_completed?: boolean;
}

export interface DeepSeekTestRequest {
  api_key?: string;
  base_url?: string;
  model?: string;
}

export interface DeepSeekTestResponse {
  ok: boolean;
  model: string;
  latency_ms: number;
  reply_preview?: string;
  error?: string;
}

export interface SiliconFlowTestRequest {
  api_key?: string;
  base_url?: string;
  embedding_model?: string;
}

export interface SiliconFlowTestResponse {
  ok: boolean;
  model: string;
  vector_dim?: number;
  latency_ms: number;
  error?: string | null;
}

export interface PaperLibraryStatusResponse {
  ok: boolean;
  enabled?: boolean;
  message?: string;
  papers_total_raw: number;
  papers_canonical: number;
  duplicate_entries: number;
  papers_with_pdf: number;
  fulltext_ready: number;
  fulltext_mineru: number;
  fulltext_pymupdf: number;
  pending_pdf_parse: number;
  pending_items?: Array<{ paper_key: string; title: string; pdf_path: string }>;
  figures_total: number;
  tables_total: number;
  chunks_total: number;
  chunks_vectorized: number;
  chunks_pending_embed: number;
  vector_dim: number;
  vector_model: string;
  vectors_bin_exists: boolean;
  siliconflow_configured: boolean;
  mineru_api_online?: boolean;
  mineru45_ready?: boolean;
  mineru45_path?: string | null;
  maintenance_job?: {
    running: boolean;
    action: string | null;
    started_at: string | null;
    finished_at: string | null;
    last_result?: Record<string, unknown> | null;
    error: string | null;
  };
}

export interface PaperMaintainRequest {
  action: "sync" | "refresh" | "bootstrap_dsh";
  parser?: PaperParserMode;
  embed?: boolean;
  limit?: number;
}

export interface PaperMaintainTriggerResponse {
  started: boolean;
  running: boolean;
  action: string;
  message: string;
}

export interface IndexTriggerRequest {
  scope?: "all" | "fs" | "agents" | "media" | "embeddings" | "ranking";
  workspace_id?: string | null;
  run_ocr?: boolean;
  async_run?: boolean;
}

export interface IndexTriggerResponse {
  started: boolean;
  job_id: string;
  scope: string;
  status: "queued" | "running" | "completed" | "failed";
  stats?: Record<string, unknown>;
  error?: string | null;
}

export interface IndexStatusResponse {
  running: boolean;
  current_job_id: string | null;
  last_job: IndexTriggerResponse | null;
}

export interface OpenActionRequest {
  target_kind: OpenActionKind;
  path?: string;
  page?: number;
  line?: number;
  session_id?: string;
  prompt?: string;
  item_key?: string;
}

export interface OpenActionResponse {
  ok: boolean;
  target_kind: OpenActionKind;
  launched_uri?: string | null;
  message: string;
  fallback_command?: string | null;
}

export type QuoteTargetAgent =
  | "antigravity_new"
  | "antigravity_session"
  | "codex_new"
  | "codex_session"
  | "copy_only";

export type QuoteIntentMode =
  | "ask"
  | "modify_ui_or_data"
  | "explain_sketch";

export interface QuoteAnnotationItem {
  kind: "arrow" | "text" | "box" | "pen";
  label?: string | null;
  color?: string | null;
  coords_norm?: string | null;
}

export interface QuotePageContext {
  surface: string;
  surface_label_zh: string;
  project_id?: string | null;
  project_name?: string | null;
  folder_rel_path?: string | null;
  file_id?: string | null;
  file_name?: string | null;
  file_abs_path?: string | null;
  file_rel_path?: string | null;
  page_no?: number | null;
  ui_component_path?: string | null;
  extra_summary?: string | null;
}

export interface QuoteToAgentRequest {
  target_agent: QuoteTargetAgent;
  session_id?: string | null;
  intent_mode?: QuoteIntentMode;
  user_instruction?: string | null;
  image_data_url?: string | null;
  annotation_items?: QuoteAnnotationItem[];
  page_context: QuotePageContext;
  dry_run?: boolean;
}

export interface QuoteToAgentResponse {
  ok: boolean;
  quote_id: string;
  target_agent: QuoteTargetAgent | string;
  saved_image_path?: string | null;
  saved_json_path?: string | null;
  quoted_prompt: string;
  launched_uri?: string | null;
  fallback_command?: string | null;
  message?: string | null;
}

// ---------------------------------------------------------------------------
// Atlas Apps Directory (`应用`: Web Apps + Compute Ops + Live Sessions)
// ---------------------------------------------------------------------------

export type WebAppSourceOrigin =
  | "workspace"
  | "antigravity_brain"
  | "antigravity_cli_brain"
  | "codex_visualizations"
  | "scratch"
  | string;

export type WebAppKind =
  | "3d_viewer"
  | "interactive_tool"
  | "animation"
  | "visual_report"
  | "web_app"
  | string;

export type WebAppPreviewStatus = "pending" | "rendering" | "ready" | "failed" | string;

export interface ProjectWebAppItem {
  id: string;
  file_id: string | null;
  name: string;
  title: string;
  raw_title?: string;
  custom_title?: string | null;
  summary: string;
  app_kind: WebAppKind;
  app_kind_label: string;
  source_origin?: WebAppSourceOrigin;
  source_origin_label?: string;
  project_id: string | null;
  custom_project_id?: string | null;
  project_name: string;
  project_short_name?: string;
  project_color?: string;
  project_shape?: "umbrella" | "diamond" | "hexagon" | "triangle" | "pentagon" | "square" | string;
  source_session_id?: string | null;
  source_session_title?: string | null;
  source_session_uri?: string | null;
  rel_path: string;
  abs_path: string;
  sha256?: string;
  size_bytes: number;
  created_at?: string;
  updated_at?: string;
  mtime_iso: string;
  auto_tags?: string[];
  user_tags?: string[];
  tags?: string[];
  user_note?: string;
  stack_key?: string;
  duplicate_count?: number;
  duplicate_paths?: string[];
  is_pinned?: boolean;
  is_canonical: boolean;
  is_verified: boolean;
  is_hidden?: boolean;
  serve_url: string;
  preview_url?: string;
  thumb_url: string;
  preview_status?: WebAppPreviewStatus;
  preview_updated_at?: string | null;
}

export interface WebAppStack {
  stack_id: string;
  stack_title: string;
  project_id: string | null;
  project_name: string;
  project_short_name?: string;
  project_color?: string;
  project_shape?: "umbrella" | "diamond" | "hexagon" | "triangle" | "pentagon" | "square" | string;
  app_kind: WebAppKind;
  app_kind_label: string;
  primary_app: ProjectWebAppItem;
  versions: ProjectWebAppItem[];
  version_count: number;
  duplicate_count: number;
  latest_updated_at: string;
  earliest_created_at: string;
  tags: string[];
  source_session_id?: string | null;
  source_session_title?: string | null;
  source_session_uri?: string | null;
  is_pinned?: boolean;
  has_hidden_versions?: boolean;
}

export interface WebAppProjectFacet {
  project_id: string | null;
  project_name: string;
  project_short_name?: string;
  project_color?: string;
  project_shape?: "umbrella" | "diamond" | "hexagon" | "triangle" | "pentagon" | "square" | string;
  count: number;
  stack_count?: number;
}

export interface WebAppPreviewQueueStatus {
  running: boolean;
  pending: number;
  rendering: number;
  ready: number;
  failed: number;
  browser_available: boolean;
}

export interface ProjectWebAppsStats {
  total_apps: number;
  total_stacks: number;
  multi_version_stacks: number;
  collapsed_duplicates: number;
  hidden_count: number;
  by_origin?: Record<string, number>;
  previews_ready: number;
  previews_pending: number;
  previews_failed: number;
}

export interface ProjectWebAppsResponse {
  ok: boolean;
  total: number;
  total_stacks?: number;
  hidden_count?: number;
  projects: WebAppProjectFacet[];
  tags?: Array<{ tag: string; count: number }>;
  stats?: ProjectWebAppsStats;
  preview_queue?: WebAppPreviewQueueStatus;
  stacks?: WebAppStack[];
  items: ProjectWebAppItem[];
}

export interface WebAppSyncResponse {
  ok: boolean;
  discovered: number;
  added: number;
  updated: number;
  missing: number;
  collapsed_duplicates: number;
  queued_previews: number;
  elapsed_ms: number;
  web_apps?: ProjectWebAppsResponse;
}

export interface WebAppCurationPatchRequest {
  custom_title?: string | null;
  custom_project_id?: string | null;
  custom_stack_key?: string | null;
  origin?: "human" | "agent" | string;
  user_tags?: string[];
  user_note?: string | null;
  is_pinned?: boolean;
  is_canonical?: boolean;
  is_hidden?: boolean;
}

export interface WebAppCurationPatchResponse {
  ok: boolean;
  app: ProjectWebAppItem;
  stack?: WebAppStack | null;
}

export interface ComputeNodeTelemetry {
  host: string;
  node: string;
  ip: string;
  cpu_model: string;
  cpu_pct?: number | null;
  cpu_freq_ghz?: number | null;
  cpu_temp_c?: number | null;
  aux_temp_c?: number | null;
  temp_source?: string | null;
  cpu_power_w?: number | null;
  ram_used_gb?: number | null;
  ram_total_gb?: number | null;
  ram_pct?: number | null;
  worker_core_hours?: number | null;
  processes?: number | null;
  executing?: number | null;
  memory_used_mb?: number | null;
  memory_limit_gb?: number | null;
  updated_at: string;
}

export interface ComputeLiveTask {
  key: string;
  label: string;
  host: string;
  worker: string;
  stage: string;
  pct_est: number;
  cpu_min: number;
  eta_hours: number | null;
  exact: boolean;
  last_ckpt_at: string;
  eta_overrun: boolean;
  steps_per_sec?: number | null;
  core_rate?: number | null;
  queued_count?: number | null;
  resumed_from_n?: number | null;
}

export interface ComputeRecentCompletedItem {
  label: string;
  host: string;
  metric: string;
  wall_s?: number | null;
  wallS?: number | null;
  time?: string | null;
}

export interface ComputeEtaAlert {
  task_key: string;
  host: string;
  pct_est: number;
  eta_hours: number;
  message: string;
}

export interface ComputeHandoffItem {
  job_id: string;
  title: string;
  created_at: string;
  handoff_dir: string;
  runbook_path: string;
  spec_path: string;
  summary_path: string;
  has_summary: boolean;
  recommended_mode: string;
  case_count: number;
  ops_session_id: string | null;
  ops_session_uri: string | null;
}

export type ComputeTargetPool =
  | "desktop_cpu"
  | "desktop_gpu"
  | "remote_cpu"
  | "hpc_cluster"
  | "local_cpu"
  | "local_gpu";

export interface ComputeDesktopCoreSlot {
  core_id: string;
  affinity_mask_hex: string;
  status: "free" | "occupied";
  job_id: string | null;
  job_title: string | null;
  session_id: string | null;
  session_uri: string | null;
  task_label: string | null;
  origin: string | null;
  managed_externally: boolean;
  expires_at: string | null;
}

export interface ComputeDesktopCpuPool {
  pool: string;
  label: string;
  node: string;
  ip: string;
  cpu_model: string;
  total_p_cores: number;
  used_p_cores: number;
  free_p_cores: number;
  free_core_ids: string[];
  occupied_core_ids: string[];
  e_cores_mask_hex: string;
  e_cores_reserved_note?: string | null;
  l3_contention_warning: boolean;
  warnings: string[];
  cores: ComputeDesktopCoreSlot[];
}

export interface ComputeDesktopGpuPool {
  pool: string;
  label: string;
  node: string;
  gpu_model: string;
  vram_gb: number;
  status: "free" | "occupied";
  locked_by_job_id: string | null;
  locked_by_title: string | null;
  session_id: string | null;
  session_uri: string | null;
  origin: string | null;
  managed_externally: boolean;
  expires_at: string | null;
  warnings: string[];
}

export interface ComputeRemoteHolder {
  job_id: string;
  job_title: string;
  cores: number;
  session_id: string | null;
  session_uri: string | null;
  origin: string | null;
  managed_externally: boolean;
  expires_at: string | null;
}

export interface ComputeRemoteCpuPool {
  pool: string;
  label: string;
  node: string;
  ip: string;
  cpu_model: string;
  total_cores: number;
  used_cores: number;
  free_cores: number;
  recommended_max_cores: number;
  cpu_temp_c: number | null;
  aux_temp_c: number | null;
  cpu_power_w: number | null;
  cpu_pct: number | null;
  ram_pct: number | null;
  thermal_warning: boolean;
  warnings: string[];
  holders: ComputeRemoteHolder[];
}

export interface ComputeHpcHolder {
  job_id: string;
  job_title: string;
  cores: number;
  quota_mb: number;
  session_id: string | null;
  session_uri: string | null;
  expires_at: string | null;
}

export interface ComputeHpcPartition {
  name: string;
  short_label: string;
  nodes: number;
  max_jobs: number;
  used_jobs: number;
  free_jobs: number;
  max_cores_per_job: number;
  max_hours: number;
  priority?: string | number | null;
  note?: string | null;
  holders: ComputeHpcHolder[];
}

export interface ComputeHpcClusterPool {
  pool: string;
  label: string;
  account: string;
  qos_group: string;
  base_dir: string;
  quota_used_mb: number;
  quota_soft_mb: number;
  quota_hard_mb: number;
  quota_pct: number;
  warnings: string[];
  partitions: ComputeHpcPartition[];
}

export interface ComputeResourcePools {
  desktop_cpu?: ComputeDesktopCpuPool;
  desktop_gpu?: ComputeDesktopGpuPool;
  local_cpu?: ComputeDesktopCpuPool;
  local_gpu?: ComputeDesktopGpuPool;
  remote_cpu?: ComputeRemoteCpuPool;
  hpc_cluster?: ComputeHpcClusterPool;
  [poolKey: string]: unknown;
}

export interface ComputeLeaseRecord {
  id: number | string;
  job_id: string;
  job_title?: string | null;
  session_id?: string | null;
  session_uri?: string | null;
  pool: ComputeTargetPool | string;
  resource_key: string;
  units: number;
  affinity_mask_hex?: string | null;
  hpc_partition?: string | null;
  hpc_quota_mb?: number | null;
  task_label?: string | null;
  status: string;
  managed_externally: boolean;
  pid?: number | null;
  acquired_at?: string | null;
  heartbeat_at?: string | null;
  expires_at?: string | null;
}

export interface ComputeJobRecord {
  job_id: string;
  title: string;
  project_id: string | null;
  project_name: string | null;
  session_id: string | null;
  session_uri: string | null;
  subagent_id: string | null;
  target: ComputeTargetPool | string;
  origin: "lan_compute" | "agent" | "auto_detected" | string;
  managed_externally: boolean;
  status: "running" | "completed" | "failed" | "cancelled" | "expired" | string;
  cores_allocated: number;
  p_cores: string[];
  affinity_mask_hex: string | null;
  hpc_partition: string | null;
  hpc_quota_mb: number | null;
  isolated_workdir: string | null;
  workdir: string | null;
  progress_file: string | null;
  pid: number | null;
  budget_hours: number | null;
  max_eta_multiplier: number | null;
  pct: number | null;
  eta_hours: number | null;
  message: string | null;
  note: string | null;
  lease_labels: string[];
  leases: ComputeLeaseRecord[];
  started_at: string | null;
  heartbeat_at: string | null;
  expires_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
}

export interface ComputeJobReleaseRequest {
  status?: "completed" | "cancelled" | "failed";
  message?: string;
}

export interface ComputeJobReleaseResponse {
  ok: boolean;
  job_id: string;
  status: string;
  released_leases: number;
  job?: ComputeJobRecord;
}

export interface ComputeConsoleState {
  ok: boolean;
  enabled?: boolean;
  message?: string;
  available: boolean;
  is_live: boolean;
  scheduler_online?: boolean;
  overall_pct?: number;
  active_cores?: number;
  total_cores?: number;
  state_age_s: number | null;
  telemetry_age_s: number | null;
  active_job: {
    job_id: string;
    title: string;
    status: string;
    scheduler: string;
    dashboard_url: string;
    started_at: string;
    updated_at: string;
    cache_label: string;
    steps: Array<{
      id: string;
      title: string;
      status: string;
      detail: string;
      doneCount?: number;
      totalCount?: number;
      pct?: number;
    }>;
    workers: Array<Record<string, unknown>>;
    recent_completed: ComputeRecentCompletedItem[];
    logs: string[];
  } | null;
  recent_completed?: ComputeRecentCompletedItem[];
  summary: {
    total_core_hours?: number;
    effective_cores?: number;
    active_task_count?: number;
    next_eta_hours?: number | null;
    totalCoreHours?: number;
    effectiveCores?: number;
    activeTaskCount?: number;
    nextEtaHours?: number | null;
  };
  hosts: ComputeNodeTelemetry[];
  live_tasks: ComputeLiveTask[];
  eta_alerts: ComputeEtaAlert[];
  handoffs: ComputeHandoffItem[];
  remote_guides: ArchiveGuideRecord[];
  resource_pools?: ComputeResourcePools;
  jobs?: ComputeJobRecord[];
  active_leases?: ComputeLeaseRecord[];
  broker_warnings?: string[];
}

export interface LiveSessionJobSummary {
  job_id: string;
  title: string;
  target: ComputeTargetPool | string;
  status: string;
  lease_labels: string[];
  pct: number | null;
  eta_hours: number | null;
  managed_externally: boolean;
}

export interface LiveSessionRecord {
  id: string;
  native_id: string;
  agent: AgentKind | string;
  domain: string;
  project_id: string | null;
  project_name: string | null;
  title: string;
  preview: string;
  step_count: number;
  tokens_used: number;
  model: string;
  deep_link_uri: string;
  live_state: "running" | "recent" | "idle";
  seconds_ago: number | null;
  last_activity_at: string;
  parent_conversation_id?: string | null;
  is_subagent?: boolean;
  active_jobs?: LiveSessionJobSummary[];
  held_leases?: string[];
}

export interface LiveSessionsResponse {
  ok: boolean;
  running_count: number;
  recent_count: number;
  codex_bridge_active: boolean;
  items: LiveSessionRecord[];
}

export interface AppsHubOverviewResponse {
  ok: boolean;
  generated_at: string;
  counts: {
    web_apps: number;
    web_app_stacks?: number;
    collapsed_duplicates?: number;
    previews_ready?: number;
    active_compute_tasks: number;
    active_compute_jobs?: number;
    active_compute_leases?: number;
    eta_alerts: number;
    scheduler_online?: boolean;
    active_cores?: number;
    total_cores?: number;
    running_sessions: number;
    recent_sessions: number;
  };
  web_apps: ProjectWebAppsResponse;
  compute: ComputeConsoleState;
  live_sessions: LiveSessionsResponse;
}

// ---------------------------------------------------------------------------
// Onboarding Wizard & Workspace Auto-Discovery Contracts
// ---------------------------------------------------------------------------

export interface OnboardingStatusResponse {
  initialized: boolean;
  onboarding_completed: boolean;
  workspace_count: number;
  project_count: number;
  optional_modules: OptionalModulesConfig;
  optional_skills?: OptionalSkillsConfig;
  workspace_groups: WorkspaceGroupsConfig;
}

export interface OnboardingSourceInfo {
  detected: boolean;
  root_paths: string[];
  count: number;
}

export interface OnboardingCandidateDir {
  path: string;
  name: string;
  source: "antigravity" | "codex" | "dsh" | "custom" | string;
  sources?: string[];
  exists: boolean;
  file_count_est: number;
  detected_markers: string[];
  already_indexed: boolean;
  suggested_group: string;
  is_self_repo?: boolean;
}

export interface OnboardingExistingWorkspace {
  id: string;
  label: string;
  root_path: string;
  domain: string;
  group_id?: string;
  file_count: number;
}

export interface OnboardingDiscoverResponse {
  sources: {
    antigravity?: OnboardingSourceInfo;
    codex?: OnboardingSourceInfo;
    dsh?: OnboardingSourceInfo;
    [key: string]: OnboardingSourceInfo | undefined;
  };
  candidates: OnboardingCandidateDir[];
  existing_workspaces: OnboardingExistingWorkspace[];
}

export interface OnboardingBrowseFolderResponse {
  path: string | null;
}

export interface OnboardingConfigureDirInput {
  path: string;
  name: string;
  source: string;
  group_id?: string;
  domain?: string;
}

export interface OnboardingConfigureRequest {
  selected_dirs: OnboardingConfigureDirInput[];
  mode: "unified" | "grouped";
  groups: Array<{ id: string; name: string; color?: string; domain?: string }>;
  optional_modules: Record<string, boolean>;
  optional_skills?: Record<string, boolean>;
  language?: "zh" | "en";
}

export interface OnboardingPromptResult {
  prompt_zh: string;
  prompt_en: string;
  mode?: string;
  selected_count?: number;
  install_command?: string;
}

export interface OnboardingConfigureResponse {
  ok: boolean;
  workspaces_added: number;
  workspaces_updated?: number;
  workspaces?: Array<{
    id: string;
    label: string;
    root_path: string;
    domain: string;
    group_id?: string;
  }>;
  workspace_groups: WorkspaceGroupsConfig;
  optional_modules: OptionalModulesConfig;
  optional_skills?: OptionalSkillsConfig;
  onboarding_completed?: boolean;
  init_prompt: OnboardingPromptResult;
}
