import type {
  ActivityTimelineBucket,
  ActivityTimelineItem,
  AgentKind,
  CausalEdgeRecord,
  CoordinateSpace,
  DataSuiteRecord,
  EvidenceTier,
  FileArchetype,
  GraphEdge,
  GraphNode,
  GraphResponse,
  HygieneResponse,
  MediaAssetRecord,
  MediaListResponse,
  MediaOccurrence,
  PptSlideRecord,
  PreviewQuality,
  ProjectEntryFileItem,
  ProjectEntryRecord,
  ProjectEntrySessionItem,
  ProvenanceTier,
  RegistrationState,
  SearchMatchLocation,
  SearchModality,
  SlideDeckSummary,
  SourceCoordinate,
  StructureRecentActivity,
  StructureRecentActivityItem,
  TranscriptTurnRecord,
  VerificationTier,
} from "./atlas";

export type {
  ActivityTimelineBucket,
  ActivityTimelineItem,
  ProjectEntryFileItem,
  ProjectEntryRecord,
  ProjectEntrySessionItem,
  StructureRecentActivity,
  StructureRecentActivityItem,
};

export type GraphClueKind = "doc" | "slide" | "media" | "anchor";

export interface GraphClue {
  id: string;
  kind: GraphClueKind;
  label: string;
  subtitle?: string;
  entity_id: string;
  file_id?: string | null;
  media_id?: string | null;
  session_id?: string | null;
  step_index?: number | null;
  project_id?: string | null;
  evidence_tier?: EvidenceTier | string;
  thumb_url?: string | null;
  abs_path?: string | null;
  rel_path?: string | null;
  ext?: string | null;
  human_summary?: string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
}

export type GraphNodeExtended = GraphNode & {
  clues?: GraphClue[];
};

export type GraphEdgeExtended = GraphEdge & {
  clues?: GraphClue[];
};

export type GraphResponseExtended = Omit<GraphResponse, "nodes" | "edges"> & {
  nodes: GraphNodeExtended[];
  edges: GraphEdgeExtended[];
};

export type HygieneExtendedResponse = HygieneResponse & {
  summary?: {
    total_cards?: number;
    total_wasted_bytes?: number;
    syncthing_conflict_count?: number;
    version_cluster_count?: number;
    duplicate_group_count?: number;
    privacy_excluded_count?: number;
    by_type?: Record<
      string,
      { cards?: number; count?: number; items?: number; wasted_bytes: number }
    >;
  };
};

export type PptSlideExtended = PptSlideRecord & {
  embedded_image_urls?: string[];
};

export type SlideDeckExtended = SlideDeckSummary & {
  parent_dir?: string;
  is_superseded?: boolean;
  cover_image_url?: string | null;
};

export type OrganicSignalId =
  | "all"
  | "haadf"
  | "bf_df"
  | "eds"
  | "saed"
  | "sem"
  | "ebsd"
  | "om"
  | "overlay"
  | "plot";

export type OrganicLensMode = "fov" | "signal" | "project_scale";

export interface OrganicSlideProvenance {
  file_id?: string | null;
  slide_no?: number | null;
  deck_name?: string | null;
  label?: string | null;
  match_method?: string | null;
  doc_id?: string | null;
  project_id?: string | null;
}

export interface OrganicChannelAsset extends MediaAssetRecord {
  signal: Exclude<OrganicSignalId, "all">;
  signal_label: string;
  magnification_num?: number | null;
  sample_condition?: string | null;
  is_diffraction?: boolean;
  camera_length_mm?: string | number | null;
  slide_provenance?: OrganicSlideProvenance | null;
  inherited_slide?: OrganicSlideProvenance | null;
  duplicate_count?: number;
  verified_pair_ids?: string[];
}

export interface OrganicFovGroup {
  fov_key: string;
  title: string;
  project_id: string | null;
  project_name?: string | null;
  sample_condition?: string | null;
  modality: string;
  primary_signal: Exclude<OrganicSignalId, "all">;
  primary_signal_label?: string;
  primary_media_id?: string | null;
  primary_thumb_url?: string | null;
  magnification?: string | null;
  magnification_num?: number | null;
  accelerating_kv?: number | null;
  pixel_size_nm?: number | null;
  instrument_label?: string | null;
  is_diffraction?: boolean;
  camera_length_mm?: string | number | null;
  channel_count: number;
  channels: OrganicChannelAsset[];
  inherited_caption?: string | null;
  inherited_from?: OrganicSlideProvenance[];
  slide_provenance?: OrganicSlideProvenance | null;
  acq_date?: string | null;
  mtime_iso?: string | null;
  duplicate_count?: number;
  coordinate_space?: CoordinateSpace | string | null;
  registration_state?: RegistrationState | string | null;
  registration_reason?: string | null;
  provenance_tier?: ProvenanceTier | string | null;
  context_hint?: string | null;
  verified_caption?: string | null;
  selected_stream_path?: string | null;
  occurrences?: MediaOccurrence[];
  verified_pair_ids?: Array<[string, string] | string>;
  channel_registrations?: Array<{
    left_id?: string;
    right_id?: string;
    leftId?: string;
    rightId?: string;
    verified?: boolean;
  }>;
}

export interface OrganicSampleStack {
  stack_key?: string;
  project_id: string | null;
  project_name: string;
  sample_condition: string;
  fov_count: number;
  asset_count?: number;
  scale_ladder?: Array<string | { label?: string; fov_key?: string; magnification_num?: number }>;
  fov_keys?: string[];
  fovs?: OrganicFovGroup[];
}

export interface OrganicProjectBucket {
  project_id: string | null;
  project_name: string;
  fov_count: number;
  asset_count: number;
}

export interface OrganicMediaResponse {
  total_assets: number;
  total_assets_all?: number;
  total_fovs: number;
  total_fovs_all?: number;
  deduped_count?: number;
  signal_counts: Record<string, number>;
  project_buckets: OrganicProjectBucket[];
  fov_groups: OrganicFovGroup[];
  sample_stacks: OrganicSampleStack[];
  elapsed_ms?: number;
}

export interface OrganicSlideThumb {
  slide_no: number;
  title?: string | null;
  thumb_url: string;
  preview_quality?: PreviewQuality | string | null;
}

export interface OrganicPptVersionItem {
  file_id: string;
  name: string;
  version_tag?: string | null;
  slide_count: number;
  size_bytes: number;
  mtime_iso?: string | null;
  is_canonical?: boolean;
  cover_thumb_url?: string | null;
  abs_path?: string;
  rel_path?: string;
}

export interface OrganicPptDeckFamily {
  family_id: string;
  file_id: string;
  name: string;
  parent_dir?: string | null;
  abs_path?: string;
  rel_path?: string;
  project_id?: string | null;
  project_label?: string | null;
  first_slide_title?: string | null;
  slide_count: number;
  size_bytes: number;
  mtime_iso?: string | null;
  is_canonical?: boolean;
  cover_thumb_url?: string | null;
  slide_thumbs: OrganicSlideThumb[];
  duplicate_count?: number;
  version_count?: number;
  versions?: OrganicPptVersionItem[];
}

export interface OrganicSlidesResponse {
  total_decks: number;
  total_raw_decks?: number;
  deduped_count?: number;
  coverage?: {
    total_pptx: number;
    decks_indexed?: number;
    slides_indexed: number;
    canonical_total?: number;
    canonical_indexed?: number;
  };
  decks: OrganicPptDeckFamily[];
  elapsed_ms?: number;
}

export type MediaListExtended = MediaListResponse & {
  total_all?: number;
};

export type TranscriptTurnExtended = TranscriptTurnRecord & {
  collapsed_steps_before?: number;
};

export type ViewTab = "projects" | "folders" | "media" | "sessions" | "apps" | "hygiene";

export type ThemeMode = "light" | "dark";

export type FolderSignalFilter = "core" | "all" | "clutter";

export type GraphFilterMode = "all" | "hierarchy" | "cross" | "sessions";

export type SettingsTab = "deepseek" | "modules" | "papers" | "workspaces" | "sync";

export interface ToastItem {
  id: string;
  tone: "info" | "success" | "warning" | "error";
  title: string;
  detail?: string;
}

export interface SlideInspectorTarget {
  fileId: string;
  initialSlideNo?: number;
  title?: string;
}

export interface SessionJumpTarget {
  sessionId: string;
  aroundCoordinate?: number | null;
  highlightAnchorId?: string | null;
  query?: string;
  nonce: number;
}

export interface MediaLightboxTarget {
  media?: MediaAssetRecord;
  mediaId?: string;
}

export interface ProjectDrawerTarget {
  projectId: string;
  initialTab?: "canonical" | "raw_data" | "drafts" | "media" | "versions" | "links";
  highlightFileId?: string | null;
}

export interface FolderJumpTarget {
  workspaceId?: string;
  relPath: string;
  highlightFileId?: string | null;
  highlightFileName?: string | null;
  projectId?: string | null;
  nonce: number;
}

export interface SearchNavigatePayload {
  entityKind: "project" | "file" | "slide" | "media" | "conversation" | "anchor" | "guide";
  entityId: string;
  projectId?: string | null;
  fileId?: string | null;
  slideNo?: number | null;
  conversationId?: string | null;
  coordinate?: number | null;
  absPath?: string;
  title?: string;
  agent?: AgentKind | null;
  modality?: SearchModality;
}

export type SearchResultsViewMode = "canvas" | "grid" | "list" | "split";

export type ListGridViewMode = "list" | "grid";

export interface FilePeekSlideItem {
  slide_no: number;
  title?: string | null;
  thumb_url: string;
}

export interface FilePeekPdfPageItem {
  page_no: number;
  label?: string | null;
  thumb_url: string;
}

export interface DocHeadingItem {
  level: number;
  text: string;
  line: number;
}

export interface StructuredFilePreviewRowObj {
  key?: string;
  label?: string;
  value?: string | number | boolean | null;
}

export interface StructuredFilePreview {
  kind?:
    | "code"
    | "table"
    | "archive_tree"
    | "tensor_schema"
    | "crystal_spec"
    | "cad_spec"
    | "sqlite_spec"
    | "doc_outline"
    | "binary_header"
    | string;
  title?: string | null;
  subtitle?: string | null;
  language?: string | null;
  rows?: Array<[string, string] | StructuredFilePreviewRowObj>;
  lines?: string[];
  tree?: string[];
  entry_count?: number | null;
  badges?: string[];
}

export interface FilePeekResponse {
  file_id: string;
  name: string;
  rel_path?: string | null;
  abs_path?: string | null;
  subfolder_label?: string | null;
  ext?: string | null;
  size_bytes?: number | null;
  mtime_iso?: string | null;
  project_id?: string | null;
  project_name?: string | null;
  verification_tier?: VerificationTier | string | null;
  archetype?: FileArchetype | string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  review_state?: string | null;
  adoption_state?: string | null;
  is_canonical?: boolean;
  human_summary?: string | null;
  one_line_abstract?: string | null;
  web_app_id?: string | null;
  web_app_serve_url?: string | null;
  web_app_preview_url?: string | null;
  serve_url?: string | null;
  html_preview_url?: string | null;
  html_serve_url?: string | null;
  thumb_url?: string | null;
  preview_kind?:
    | "image"
    | "pdf"
    | "word_paged"
    | "pptx"
    | "prose_doc"
    | "text"
    | "code"
    | "data"
    | "binary"
    | string
    | null;
  format_family?: string | null;
  slide_thumbs?: Array<string | FilePeekSlideItem>;
  pdf_pages?: FilePeekPdfPageItem[];
  page_thumbs?: Array<string | FilePeekPdfPageItem>;
  text_outline?: string[];
  extracted_text_preview?: string | null;
  doc_markdown_body?: string | null;
  doc_headings?: DocHeadingItem[] | null;
  page_count?: number | null;
  line_count?: number | null;
  sheet_names?: string[] | null;
  structured_preview?: StructuredFilePreview | null;
  match_locations?: SearchMatchLocation[];
}

export interface UniversalPeekSeed {
  fileId?: string | null;
  mediaId?: string | null;
  name: string;
  relPath?: string | null;
  absPath?: string | null;
  ext?: string | null;
  sizeBytes?: number | null;
  mtimeIso?: string | null;
  projectId?: string | null;
  projectName?: string | null;
  verificationTier?: VerificationTier | string | null;
  archetype?: FileArchetype | string | null;
  deliverableRole?: string | null;
  roleBadge?: string | null;
  reviewState?: string | null;
  adoptionState?: string | null;
  isCanonical?: boolean;
  humanSummary?: string | null;
  oneLineAbstract?: string | null;
  snippet?: string | null;
  extractedTextPreview?: string | null;
  docMarkdownBody?: string | null;
  docHeadings?: DocHeadingItem[] | null;
  thumbUrl?: string | null;
  pageCount?: number | null;
  lineCount?: number | null;
  sheetNames?: string[] | null;
  formatFamily?: string | null;
  structuredPreview?: StructuredFilePreview | null;
  slideNo?: number | null;
  matchLocations?: SearchMatchLocation[];
  activeQuery?: string | null;
  preferSide?: "left" | "right" | "auto";
}

export interface StructureCardItem {
  file_id: string;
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
  one_line_abstract?: string | null;
  thumb_url?: string | null;
  role_badge?: string | null;
  deliverable_role?: string | null;
  verification_tier?: VerificationTier | string | null;
  review_state?: string | null;
  adoption_state?: string | null;
  is_user_confirmed?: boolean;
  decision_note?: string | null;
  preview_kind?:
    | "image"
    | "pdf"
    | "pptx"
    | "interactive_html"
    | "prose_doc"
    | "word_paged"
    | "text"
    | "code"
    | "data"
    | "binary"
    | string
    | null;
  page_count?: number | null;
  slide_count?: number | null;
  media_id?: string | null;
  is_target?: boolean;
  popped_from_stack?: string | null;
}

export interface StructureCardStack {
  stack_id: string;
  stack_kind: "ai_process" | "version_history" | "raw_bulk" | "env_deps" | string;
  label: string;
  count: number;
  total_bytes?: number | null;
  contains_target?: boolean;
  folded_is_versions?: boolean;
  latest_mtime_iso?: string | null;
  oldest_mtime_iso?: string | null;
  recent_count_7d?: number;
  recent_count_30d?: number;
  top_cards: StructureCardItem[];
  folded_items?: StructureCardItem[];
}

export interface StructureBranch {
  branch_id?: string;
  id?: string;
  branch_label?: string;
  label?: string;
  subtitle?: string | null;
  subproject_id?: string | null;
  dir_hint?: string | null;
  total_count?: number;
  contains_target?: boolean;
  latest_mtime_iso?: string | null;
  oldest_mtime_iso?: string | null;
  recent_count_7d?: number;
  recent_count_30d?: number;
  folded_is_versions?: boolean;
  primary_items?: StructureCardItem[];
  face_up_cards: StructureCardItem[];
  folded_items?: StructureCardItem[];
  data_suites?: DataSuiteRecord[];
  card_stacks: StructureCardStack[];
}

export interface StructureTargetLocator {
  file_id: string;
  name: string;
  rel_path?: string | null;
  abs_path?: string | null;
  human_summary?: string | null;
  thumb_url?: string | null;
  role_badge?: string | null;
  branch_id?: string | null;
  branch_label?: string | null;
  stack_kind?: string | null;
  breadcrumb?: string[];
  position_summary_zh: string;
}

export interface StructureCrossEvidenceItem {
  title: string;
  human_summary?: string | null;
  thumb_url?: string | null;
  entity_kind?: string | null;
  entity_id?: string | null;
  file_id?: string | null;
  media_id?: string | null;
  session_id?: string | null;
  step_index?: number | null;
  source_coord?: SourceCoordinate | null;
  abs_path?: string | null;
  rel_path?: string | null;
}

export interface StructureCrossProjectLink {
  peer_project_id: string;
  peer_project_name: string;
  peer_short_label?: string | null;
  peer_category?: string | null;
  direction?: "outgoing" | "incoming" | "mutual" | string;
  origin?: "inferred_evidence" | "seed" | string;
  relation_label: string;
  confidence?: number | null;
  evidence_count?: number | null;
  linked_branch_id?: string | null;
  linked_file_id?: string | null;
  evidence_items?: StructureCrossEvidenceItem[];
}

export interface StructureKeySessionItem {
  id?: string;
  anchor_id?: string | null;
  conversation_id: string;
  title: string;
  summary?: string | null;
  agent?: AgentKind | string | null;
  step_index?: number | null;
  rollout_ordinal?: number | null;
  source_coord?: SourceCoordinate | null;
  is_user_correction?: boolean | number | null;
  mtime_iso?: string | null;
  last_modified_at?: string | null;
  updated_at?: string | null;
  created_at?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean;
  is_recent_30d?: boolean;
}

export interface StructureKeyResultItem {
  result_id: string;
  file_id: string;
  media_id?: string | null;
  source_branch_id?: string | null;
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
  thumb_url: string;
  preview_kind?: string | null;
  page_count?: number | null;
  slide_count?: number | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  evidence_tier: "confirmed" | "provenance_backed" | "auto_candidate";
  evidence_badge: string;
  evidence_reason_zh?: string | null;
  is_user_confirmed: boolean;
  is_confirmed: boolean;
  decision_note?: string | null;
  is_target?: boolean;
}

export interface ProjectStructureResponse {
  project_id: string;
  project_name: string;
  short_label?: string | null;
  parent_id?: string | null;
  is_umbrella?: boolean;
  total_files?: number;
  target_file_id?: string | null;
  face_up_total?: number;
  folded_total?: number;
  last_activity_at?: string | null;
  recent_activity?: StructureRecentActivity | null;
  entries?: ProjectEntryRecord[];
  activity_timeline?: Array<ActivityTimelineBucket | ActivityTimelineItem>;
  branches: StructureBranch[];
  key_results?: StructureKeyResultItem[];
  key_results_mode?: "confirmed_only" | "evidence_candidates";
  data_suites?: DataSuiteRecord[];
  unassigned_data_suites?: DataSuiteRecord[];
  causal_edges?: CausalEdgeRecord[];
  target_locator?: StructureTargetLocator | null;
  cross_project_links?: StructureCrossProjectLink[];
  key_sessions?: StructureKeySessionItem[];
}

export interface ProjectStructureAnchorRect {
  top: number;
  left: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface ProjectStructureSummonPayload {
  projectId?: string | null;
  targetFileId?: string | null;
  clientX: number;
  clientY: number;
  fallbackTitle?: string | null;
  mode?: "cursor" | "spotlight-lateral";
  anchorRect?: ProjectStructureAnchorRect | null;
  fullscreen?: boolean;
}
