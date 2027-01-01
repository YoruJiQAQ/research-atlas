import React, {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  Compass,
  ExternalLink,
  EyeOff,
  FolderOpen,
  Loader2,
  Maximize2,
  MessageSquarePlus,
  Minimize2,
  Pin,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Target,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import {
  AGENT_META,
  cleanPreviewText,
  copyToClipboard,
  EDGE_TYPE_LABELS,
  extractNormalizedExt,
  formatDateTime,
  formatDateWithRelative,
  formatHumanSummary,
  formatNumber,
  formatRelativeTime,
  formatShortDateRange,
  isIsoRecentDays,
  isVisualPreviewableExt,
  resolveDeliverableRoleBadge,
  resolveFileThumbUrl,
} from "../lib/format";
import type {
  CausalEdgeRecord,
  DataSuiteRecord,
  MediaAssetRecord,
  OpenActionKind,
} from "../types/atlas";
import type {
  ActivityTimelineBucket,
  ActivityTimelineItem,
  ProjectEntryRecord,
  ProjectStructureAnchorRect,
  ProjectStructureResponse,
  ProjectStructureSummonPayload,
  StructureBranch,
  StructureCardItem,
  StructureCardStack,
  StructureCrossProjectLink,
  StructureKeySessionItem,
  StructureRecentActivityItem,
  ThemeMode,
} from "../types/ui";
import {
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
} from "../lib/navHistory";
import { FileTypeGlyph, getProjectGeometry, ProjectShapeIcon } from "./Glyphs";
import { summonPageQuoteSketch } from "./PageQuoteSketchOverlay";
import {
  hideFloatingIconTooltip,
  IconActionBtn,
  showFloatingIconTooltip,
  UsageHelpPopover,
} from "./TactileUI";
import {
  CopyPathButton,
  dispatchAtlasFolderJump,
  dismissUniversalPeekImmediate,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import { dispatchOpenPaginatedPreview } from "./PaginatedDocumentModal";
import { ProjectEntriesView, ProjectTimelineView } from "./ProjectEntriesWorkspace";

/* ---------------------------------------------------------------------------
 * 0. Singleton Project Structure Store (Supports:
 *    - Mode A: Homepage In-Place Spotlight + Position-Aware Lateral Spatial Tree
 *    - Mode B: Cursor-Anchored Floating Intra-Project Spatial HUD Anywhere
 *    - Fullscreen Zoom: 1-Click macOS Fullscreen 2.5D/3D Spatial Canvas [F])
 * --------------------------------------------------------------------------- */
const structureCache = new Map<string, ProjectStructureResponse>();
const structurePrefetchInFlight = new Set<string>();
const WHEEL_HYSTERESIS_PX = 56;

export function prefetchProjectStructure(projectId: string): void {
  const pid = (projectId ?? "").trim();
  if (!pid) return;
  const cacheKey = `${pid}::`;
  if (structureCache.has(cacheKey) || structurePrefetchInFlight.has(cacheKey)) return;
  structurePrefetchInFlight.add(cacheKey);
  atlasApi
    .getProjectStructure(pid, null)
    .then((res) => {
      structureCache.set(cacheKey, res);
    })
    .catch(() => {
      // Optional prefetch; ignore transient failure
    })
    .finally(() => {
      structurePrefetchInFlight.delete(cacheKey);
    });
}

interface StructureStoreState {
  open: boolean;
  mode: "cursor" | "spotlight-lateral";
  fullscreen: boolean;
  pinned: boolean;
  clientX: number;
  clientY: number;
  anchorRect: ProjectStructureAnchorRect | null;
  projectId: string | null;
  spotlightCardProjectId: string | null;
  targetFileId: string | null;
  fallbackTitle: string | null;
  loading: boolean;
  error: string | null;
  data: ProjectStructureResponse | null;
}

const CLOSED_STRUCTURE_STATE: StructureStoreState = {
  open: false,
  mode: "cursor",
  fullscreen: false,
  pinned: false,
  clientX: 0,
  clientY: 0,
  anchorRect: null,
  projectId: null,
  spotlightCardProjectId: null,
  targetFileId: null,
  fallbackTitle: null,
  loading: false,
  error: null,
  data: null,
};

let structureState: StructureStoreState = CLOSED_STRUCTURE_STATE;
const structureListeners = new Set<() => void>();
let structureAbort: AbortController | null = null;

function emitStructureStore() {
  for (const fn of structureListeners) fn();
}

function subscribeStructureStore(listener: () => void): () => void {
  structureListeners.add(listener);
  return () => {
    structureListeners.delete(listener);
  };
}

function getStructureStoreSnapshot(): StructureStoreState {
  return structureState;
}

export function useActiveSpotlightProjectId(): string | null {
  const snap = useSyncExternalStore(
    subscribeStructureStore,
    getStructureStoreSnapshot,
    () => CLOSED_STRUCTURE_STATE
  );
  if (!snap.open || snap.mode !== "spotlight-lateral") return null;
  return snap.spotlightCardProjectId ?? snap.projectId;
}

function cleanTargetFileId(fid?: string | null): string | null {
  const raw = (fid ?? "").trim();
  if (!raw) return null;
  const base = raw.includes(":") ? raw.split(":")[0] : raw;
  if (!base || base.startsWith("syn-") || base.startsWith("ev-")) return null;
  return base;
}

function toRectSnapshot(
  elOrRect?: HTMLElement | DOMRect | ProjectStructureAnchorRect | null
): ProjectStructureAnchorRect | null {
  if (!elOrRect) return null;
  const r = elOrRect instanceof HTMLElement ? elOrRect.getBoundingClientRect() : elOrRect;
  return {
    top: r.top,
    left: r.left,
    right: r.right,
    bottom: r.bottom,
    width: r.width,
    height: r.height,
  };
}

async function fetchFallbackStructure(
  projectId: string,
  targetFileId: string | null,
  signal: AbortSignal
): Promise<ProjectStructureResponse> {
  const [detail, adoptedRes, draftsRes] = await Promise.all([
    atlasApi.getProjectDetail(projectId),
    atlasApi.getProjectFiles(projectId, {
      tab: "adopted",
      limit: 24,
      offset: 0,
      highlight_file_id: targetFileId,
    }),
    atlasApi
      .getProjectFiles(projectId, { tab: "ai_draft", limit: 12, offset: 0 })
      .catch(() => null),
  ]);
  if (signal.aborted) throw new Error("aborted");

  const toCard = (f: (typeof adoptedRes.items)[number]): StructureCardItem => ({
    file_id: f.id,
    name: f.name,
    rel_path: f.rel_path,
    abs_path: f.abs_path,
    ext: f.ext,
    size_bytes: f.size_bytes,
    mtime_iso: f.mtime_iso,
    human_summary: f.human_summary || f.one_line_abstract,
    thumb_url: f.thumb_url,
    role_badge: f.role_badge,
    deliverable_role: f.deliverable_role,
    verification_tier: f.verification_tier,
    is_target: Boolean(targetFileId && f.id === targetFileId),
  });

  const docCards: StructureCardItem[] = [];
  const visualCards: StructureCardItem[] = [];
  const codeCards: StructureCardItem[] = [];

  for (const f of adoptedRes.items) {
    const ext = extractNormalizedExt(f.ext || f.name);
    if ([".tif", ".tiff", ".png", ".jpg", ".jpeg", ".webp", ".emd", ".pptx"].includes(ext)) {
      if (visualCards.length < 4) visualCards.push(toCard(f));
    } else if ([".py", ".m", ".cpp", ".mph", ".js", ".ts"].includes(ext)) {
      if (codeCards.length < 4) codeCards.push(toCard(f));
    } else if (docCards.length < 4) {
      docCards.push(toCard(f));
    }
  }

  const stacks: StructureCardStack[] = [];
  if (draftsRes && draftsRes.total > 0) {
    stacks.push({
      stack_id: `${projectId}-ai-process`,
      stack_kind: "ai_process",
      label: "AI过程草稿",
      count: draftsRes.total,
      total_bytes: draftsRes.items.reduce((s, i) => s + (i.size_bytes || 0), 0),
      contains_target: false,
      top_cards: draftsRes.items.slice(0, 6).map(toCard),
    });
  }
  const histCount = adoptedRes.counts?.historical ?? 0;
  if (histCount > 0) {
    stacks.push({
      stack_id: `${projectId}-version-history`,
      stack_kind: "version_history",
      label: "历史版本",
      count: histCount,
      contains_target: false,
      top_cards: detail.version_clusters.slice(0, 6).map((vc) => toCard(vc.canonical_file)),
    });
  }

  // Order upstream -> downstream: Code/Models -> Figures -> Final Deliverables
  const branches: StructureBranch[] = [];
  if (codeCards.length > 0) {
    branches.push({
      branch_id: "models-scripts",
      label: "主线模型与代码",
      contains_target: codeCards.some((c) => c.is_target),
      face_up_cards: codeCards,
      card_stacks: [],
    });
  }
  if (docCards.length > 0 || stacks.length > 0) {
    branches.push({
      branch_id: "docs-deliverables",
      label: "论文定稿",
      contains_target: docCards.some((c) => c.is_target),
      face_up_cards: docCards,
      card_stacks: stacks,
    });
  }
  if (visualCards.length > 0) {
    branches.push({
      branch_id: "figures-media",
      label: "关键图表与显微",
      contains_target: visualCards.some((c) => c.is_target),
      face_up_cards: visualCards,
      card_stacks: [],
    });
  }

  const crossLinks: StructureCrossProjectLink[] = detail.edges
    .filter((e) => e.source_kind === "project" && e.target_kind === "project")
    .slice(0, 4)
    .map((edge) => {
      const peerId = edge.source_id === detail.project.id ? edge.target_id : edge.source_id;
      return {
        peer_project_id: peerId,
        peer_project_name: peerId,
        origin: edge.origin || "seed",
        relation_label: edge.label || EDGE_TYPE_LABELS[edge.edge_type] || "跨课题关联",
        evidence_count: edge.evidence_count ?? edge.evidence?.length ?? 0,
        evidence_items: (edge.evidence ?? []).slice(0, 3).map((ev) => ({
          title: ev.title || ev.detail || ev.source_id,
          human_summary: ev.human_summary || ev.detail || "",
          thumb_url: ev.thumb_url,
          file_id: ev.file_id,
          session_id: ev.session_id,
          step_index: ev.step_index,
          source_coord: ev.source_coord,
          abs_path: ev.abs_path,
        })),
      };
    });

  const keySessions: StructureKeySessionItem[] = detail.anchors.slice(0, 2).map((a) => ({
    id: a.id,
    conversation_id: a.conversation_id,
    title: cleanPreviewText(a.title || a.conversation_title),
    summary: cleanPreviewText(a.summary || a.excerpt),
    agent: a.agent,
    step_index: a.step_index,
    rollout_ordinal: a.rollout_ordinal,
    source_coord: a.source_coord,
    is_user_correction: a.is_user_correction,
    mtime_iso: a.created_at,
  }));

  const allFaceUp = [...codeCards, ...docCards, ...visualCards];
  const matchedCard = allFaceUp.find((c) => c.is_target);

  return {
    project_id: detail.project.id,
    project_name: detail.project.name,
    short_label: detail.project.short_label,
    is_umbrella: detail.children.length > 0,
    total_files: adoptedRes.counts?.all ?? detail.project.file_count,
    last_activity_at: detail.project.last_activity_at,
    branches,
    cross_project_links: crossLinks,
    key_sessions: keySessions,
    target_locator: matchedCard
      ? {
          file_id: matchedCard.file_id,
          name: matchedCard.name,
          rel_path: matchedCard.rel_path,
          abs_path: matchedCard.abs_path,
          human_summary: matchedCard.human_summary,
          thumb_url: matchedCard.thumb_url,
          breadcrumb: [detail.project.short_label || detail.project.name, matchedCard.name],
          position_summary_zh: `位于「${detail.project.short_label || detail.project.name}」核心成果层`,
        }
      : null,
  };
}

export function summonProjectStructure(payload: ProjectStructureSummonPayload): void {
  if (typeof window === "undefined") return;
  const cleanFid = cleanTargetFileId(payload.targetFileId);
  const pid = (payload.projectId ?? "").trim() || null;
  if (!pid && !cleanFid) return;

  dismissUniversalPeekImmediate();
  structureAbort?.abort();
  const ctrl = new AbortController();
  structureAbort = ctrl;

  const cacheKey = `${pid ?? "auto"}::${cleanFid ?? ""}`;
  const cached = structureCache.get(cacheKey);

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const cx = Number.isFinite(payload.clientX) && payload.clientX > 0 ? payload.clientX : vw * 0.5;
  const cy = Number.isFinite(payload.clientY) && payload.clientY > 0 ? payload.clientY : vh * 0.4;
  const nextMode = payload.mode ?? "cursor";

  structureState = {
    open: true,
    mode: nextMode,
    fullscreen: payload.fullscreen ?? false,
    pinned: nextMode === "cursor" && structureState.open ? structureState.pinned : false,
    clientX: cx,
    clientY: cy,
    anchorRect: payload.anchorRect ?? null,
    projectId: pid,
    spotlightCardProjectId: nextMode === "spotlight-lateral" ? pid : null,
    targetFileId: cleanFid,
    fallbackTitle: payload.fallbackTitle ?? null,
    loading: !cached,
    error: null,
    data: cached ?? null,
  };
  emitStructureStore();

  const reqPromise =
    !pid && cleanFid
      ? atlasApi.getFileStructure(cleanFid, ctrl.signal)
      : pid
        ? atlasApi
            .getProjectStructure(pid, cleanFid, ctrl.signal)
            .catch(() => fetchFallbackStructure(pid, cleanFid, ctrl.signal))
        : Promise.reject(new Error("未指定项目或文件 ID"));

  reqPromise
    .then((res) => {
      if (ctrl.signal.aborted) return;
      structureCache.set(cacheKey, res);
      if (res.project_id) {
        structureCache.set(`${res.project_id}::${cleanFid ?? ""}`, res);
      }
      structureState = {
        ...structureState,
        projectId: res.project_id || pid,
        loading: false,
        error: null,
        data: res,
      };
      emitStructureStore();
    })
    .catch((err) => {
      if (ctrl.signal.aborted) return;
      structureState = {
        ...structureState,
        loading: false,
        error: err instanceof Error ? err.message : "加载项目内结构失败",
      };
      emitStructureStore();
    });
}

export function summonProjectSpotlightLateral(opts: {
  projectId: string;
  anchorElOrRect: HTMLElement | DOMRect | ProjectStructureAnchorRect | null;
  fallbackTitle?: string | null;
  clientX?: number;
  clientY?: number;
}): void {
  if (
    structureState.open &&
    structureState.mode === "spotlight-lateral" &&
    structureState.spotlightCardProjectId === opts.projectId
  ) {
    closeProjectStructure();
    return;
  }

  const rect = toRectSnapshot(opts.anchorElOrRect);
  const cx =
    opts.clientX ?? (rect ? rect.left + rect.width * 0.5 : window.innerWidth * 0.35);
  const cy =
    opts.clientY ?? (rect ? rect.top + rect.height * 0.5 : window.innerHeight * 0.4);

  pushAtlasHistorySnapshot(undefined, { crossView: false });

  summonProjectStructure({
    projectId: opts.projectId,
    fallbackTitle: opts.fallbackTitle,
    clientX: cx,
    clientY: cy,
    mode: "spotlight-lateral",
    anchorRect: rect,
    fullscreen: false,
  });
}

function safeCssEscape(value: string): string {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(value);
  }
  return value.replace(/["\\]/g, "\\$&");
}

export function pivotProjectStructureInPlace(
  nextProjectId: string,
  nextTitle?: string | null
): void {
  if (!structureState.open) return;
  pushAtlasHistorySnapshot(undefined, { crossView: false });
  const preserveFullscreen = structureState.fullscreen;
  const cardEl =
    typeof document !== "undefined"
      ? (document.querySelector(
          `[data-project-spotlight-card="${safeCssEscape(nextProjectId)}"]`
        ) as HTMLElement | null)
      : null;

  if (structureState.mode === "spotlight-lateral" && cardEl) {
    const rect = toRectSnapshot(cardEl);
    summonProjectStructure({
      projectId: nextProjectId,
      fallbackTitle: nextTitle,
      clientX: rect ? rect.left + rect.width / 2 : structureState.clientX,
      clientY: rect ? rect.top + rect.height / 2 : structureState.clientY,
      mode: "spotlight-lateral",
      anchorRect: rect,
      fullscreen: preserveFullscreen,
    });
    return;
  }

  summonProjectStructure({
    projectId: nextProjectId,
    fallbackTitle: nextTitle,
    clientX: structureState.clientX,
    clientY: structureState.clientY,
    mode: structureState.mode,
    anchorRect: structureState.anchorRect,
    fullscreen: preserveFullscreen,
  });
}

export function closeProjectStructure(): void {
  structureAbort?.abort();
  structureAbort = null;
  dismissUniversalPeekImmediate();
  if (structureState.open) {
    structureState = CLOSED_STRUCTURE_STATE;
    emitStructureStore();
  }
}

export function togglePinProjectStructure(): void {
  if (!structureState.open) return;
  structureState = {
    ...structureState,
    pinned: !structureState.pinned,
  };
  emitStructureStore();
}

export function toggleFullscreenProjectStructure(): void {
  if (!structureState.open) return;
  dismissUniversalPeekImmediate();
  structureState = {
    ...structureState,
    fullscreen: !structureState.fullscreen,
  };
  emitStructureStore();
}

export function refreshActiveProjectStructure(): void {
  if (!structureState.open) return;
  const pid = structureState.projectId;
  const tfid = structureState.targetFileId;
  if (!pid && !tfid) return;
  structureCache.clear();
  summonProjectStructure({
    projectId: pid,
    targetFileId: tfid,
    clientX: structureState.clientX,
    clientY: structureState.clientY,
    fallbackTitle: structureState.fallbackTitle,
    mode: structureState.mode,
    anchorRect: structureState.anchorRect,
    fullscreen: structureState.fullscreen,
  });
}

export function handleAltClickStructure(
  e: React.MouseEvent,
  payload: Omit<ProjectStructureSummonPayload, "clientX" | "clientY">
): boolean {
  if (!e.altKey) return false;
  if (!payload.projectId && !cleanTargetFileId(payload.targetFileId)) return false;
  e.preventDefault();
  e.stopPropagation();
  summonProjectStructure({
    ...payload,
    clientX: e.clientX,
    clientY: e.clientY,
    mode: "cursor",
  });
  return true;
}

/* ---------------------------------------------------------------------------
 * 1. Reusable 1-Click Micro-Action Button (<StructureTriggerButton />)
 * --------------------------------------------------------------------------- */
export interface StructureTriggerButtonProps {
  projectId?: string | null;
  targetFileId?: string | null;
  fallbackTitle?: string | null;
  label?: string;
  iconOnly?: boolean;
  className?: string;
}

export const StructureTriggerButton = memo(function StructureTriggerButton({
  projectId,
  targetFileId,
  fallbackTitle,
  label = "在项目中的位置",
  iconOnly = true,
  className = "",
}: StructureTriggerButtonProps) {
  const cleanFid = cleanTargetFileId(targetFileId);
  const btnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const el = btnRef.current;
    return () => {
      hideFloatingIconTooltip(el);
    };
  }, []);

  if (!projectId && !cleanFid) return null;

  return (
    <button
      ref={btnRef}
      type="button"
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation();
        e.preventDefault();
        hideFloatingIconTooltip(e.currentTarget);
        summonProjectStructure({
          projectId,
          targetFileId: cleanFid,
          clientX: e.clientX,
          clientY: e.clientY,
          fallbackTitle,
          mode: "cursor",
        });
      }}
      onMouseEnter={(e) => {
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, label, "top");
      }}
      onMouseLeave={(e) => {
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      onFocus={(e) => {
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, label, "top");
      }}
      onBlur={(e) => {
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      className={`inline-flex items-center justify-center gap-1 rounded-[7px] border border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface-elevated)] text-[11px] font-medium text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)] whitespace-nowrap transition-colors select-none ${
        iconOnly ? "w-7 h-7 p-0" : "px-2 py-1"
      } ${className}`}
    >
      <Compass className="w-3.5 h-3.5 shrink-0" />
      {!iconOnly && <span>{label}</span>}
    </button>
  );
});

/* ---------------------------------------------------------------------------
 * 2. Unified Spatial Topology Solver (Ghoniem |V_vis| <= 28 Sparsity Cap,
 *    Petre Invariant Left->Right Causal Flow, AST Causal Edges, Semantic LOD!)
 * --------------------------------------------------------------------------- */
type SemanticLod = "far" | "mid" | "near";

interface SpatialCoords {
  x: number;
  y: number;
  z: number;
  scale: number;
}

interface SpatialBranchNode {
  id: string;
  hashLabel: string;
  color: string;
  hasTarget: boolean;
  latestMtimeIso: string | null;
  dateLabel: string;
  recentCount7d: number;
  w: number;
  h: number;
  compact: SpatialCoords;
  full: SpatialCoords;
  pillIds: string[];
}

type SpatialPillPayload =
  | { kind: "file"; card: StructureCardItem }
  | { kind: "suite"; suite: DataSuiteRecord }
  | { kind: "session"; session: StructureKeySessionItem };

interface SpatialPillNode {
  id: string;
  branchId: string;
  branchColor: string;
  title: string;
  summary: string;
  mtimeIso: string | null;
  dateLabel: string;
  isRecent7d: boolean;
  subfolderLabel?: string | null;
  isTarget: boolean;
  isSubmittedFinal: boolean;
  fileId: string | null;
  memberFileIds: string[];
  absPath: string | null;
  relPath: string | null;
  ext: string | null;
  thumbUrl: string | null;
  astLineBadge?: string | null;
  payload: SpatialPillPayload;
  w: number;
  h: number;
  compact: SpatialCoords;
  full: SpatialCoords;
}

interface SpatialStackBadgeNode {
  id: string;
  branchId: string;
  label: string;
  versionLabel: string;
  dateSpanLabel: string;
  hasRecentInFolded: boolean;
  count: number;
  stackKind: string;
  topCards: StructureCardItem[];
  braceSpanCompact: number;
  braceSpanFull: number;
  w: number;
  h: number;
  compact: SpatialCoords;
  full: SpatialCoords;
}

interface SpatialFreestandingVisualNode {
  id: string;
  sourcePillId: string | null;
  sourceBranchId?: string | null;
  evidenceState: "direct" | "inferred";
  evidenceTier: "confirmed" | "provenance_backed" | "auto_candidate";
  evidenceBadge?: string | null;
  evidenceReasonZh?: string | null;
  sourceLine?: number | null;
  title: string;
  summary: string;
  mtimeIso: string | null;
  dateLabel: string;
  isRecent7d: boolean;
  ext: string;
  fileId: string | null;
  mediaId?: string | null;
  absPath: string | null;
  relPath: string | null;
  thumbUrl480: string;
  isTarget: boolean;
  isSubmittedFinal: boolean;
  isUserConfirmed: boolean;
  decisionNote?: string | null;
  card?: StructureCardItem;
  pageCount?: number | null;
  w: number;
  h: number;
  compact: SpatialCoords;
  full: SpatialCoords;
}

interface SpatialIntraCausalThread {
  id: string;
  fromPillId: string;
  toPillId: string;
  evidenceState: "direct" | "inferred";
  sourceLine?: number | null;
  relation: string;
}

interface SpatialCrossHintNode {
  id: string;
  anchorKind: "pill" | "branch";
  anchorId: string;
  evidenceState: "direct" | "inferred";
  sourceLine?: number | null;
  link: StructureCrossProjectLink;
  color: string;
  isAuto: boolean;
  w: number;
  h: number;
  compact: SpatialCoords;
  full: SpatialCoords;
}

interface SpatialTopologyGraph {
  hub: {
    w: number;
    h: number;
    compact: SpatialCoords;
    full: SpatialCoords;
  };
  branches: SpatialBranchNode[];
  pills: SpatialPillNode[];
  stacks: SpatialStackBadgeNode[];
  visuals: SpatialFreestandingVisualNode[];
  intraCausalThreads: SpatialIntraCausalThread[];
  crossHints: SpatialCrossHintNode[];
  compactBounds: { width: number; height: number };
  fullBounds: { minX: number; minY: number; maxX: number; maxY: number; width: number; height: number };
}

function pickBranchSplineColor(label: string, idx: number): string {
  const lower = label.toLowerCase();
  if (/数据|套装|曲线|实验|suite|data/.test(lower)) return "#2dd4bf"; // teal (input)
  if (/代码|模型|计算|script|code|comsol|fvm|kmc/.test(lower)) return "#38bdf8"; // sky (method)
  if (/图|显微|汇报|表征|ppt|media|figure/.test(lower)) return "#f59e0b"; // amber (output)
  if (/论文|定稿|文档|thesis|doc/.test(lower)) return "#10b981"; // emerald (deliverable)
  if (/会话|结论|决策|修正|session/.test(lower)) return "#a78bfa"; // violet (decision)
  const palette = ["#2dd4bf", "#38bdf8", "#10b981", "#f59e0b"];
  return palette[idx % palette.length];
}

function branchUpstreamRank(label: string): number {
  const lower = label.toLowerCase();
  if (/数据|套装|实验/.test(lower)) return 0;
  if (/代码|模型|计算|脚本/.test(lower)) return 1;
  if (/图|显微|汇报/.test(lower)) return 2;
  if (/论文|定稿|文档/.test(lower)) return 3;
  return 4;
}

function shortenBranchTitle(raw: string): string {
  const cleaned = raw.replace(/^#\s*/, "").trim();
  if (/论文定稿与核心文档/.test(cleaned)) return "# 论文定稿";
  if (/关键图表、显微与汇报|关键图表与显微/.test(cleaned)) return "# 图表与显微";
  if (/主线模型与计算代码/.test(cleaned)) return "# 主线模型与代码";
  if (/实验与计算曲线数据套装/.test(cleaned)) return "# 实验数据套装";
  if (/关键会话结论/.test(cleaned)) return "# 会话决策";
  const short = cleaned.length > 10 ? cleaned.slice(0, 10) : cleaned;
  return `# ${short}`;
}

interface AabbBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

function relaxPeripheralBoxes(
  moving: Array<{ x: number; y: number; w: number; h: number }>,
  obstacles: AabbBox[],
  minX: number,
  maxX: number,
  minY: number,
  maxY: number,
  pad = 36
): void {
  for (let iter = 0; iter < 18; iter += 1) {
    for (let i = 0; i < moving.length; i += 1) {
      const m = moving[i];
      const mcx = m.x + m.w * 0.5;
      const mcy = m.y + m.h * 0.5;

      for (const obs of obstacles) {
        const ocx = obs.x + obs.w * 0.5;
        const ocy = obs.y + obs.h * 0.5;
        const ox = (m.w + obs.w) * 0.5 + pad - Math.abs(mcx - ocx);
        const oy = (m.h + obs.h) * 0.5 + pad - Math.abs(mcy - ocy);
        if (ox > 0 && oy > 0) {
          if (oy <= ox * 1.15) {
            m.y += (mcy >= ocy ? 1 : -1) * oy * 0.9;
          } else {
            m.x += (mcx >= ocx ? 1 : -1) * ox * 0.9;
          }
        }
      }

      for (let j = i + 1; j < moving.length; j += 1) {
        const b = moving[j];
        const acx = m.x + m.w * 0.5;
        const acy = m.y + m.h * 0.5;
        const bcx = b.x + b.w * 0.5;
        const bcy = b.y + b.h * 0.5;
        const ox = (m.w + b.w) * 0.5 + pad + 8 - Math.abs(acx - bcx);
        const oy = (m.h + b.h) * 0.5 + pad + 4 - Math.abs(acy - bcy);
        if (ox > 0 && oy > 0) {
          if (oy <= ox) {
            const s = acy <= bcy ? -1 : 1;
            m.y += s * oy * 0.55;
            b.y -= s * oy * 0.55;
          } else {
            const s = acx <= bcx ? -1 : 1;
            m.x += s * ox * 0.55;
            b.x -= s * ox * 0.55;
          }
        }
      }

      m.x = Math.max(minX, Math.min(maxX - m.w, m.x));
      m.y = Math.max(minY, Math.min(maxY - m.h, m.y));
    }
  }
}

function pickIsoFromRecord(rec: {
  mtime_iso?: string | null;
  updated_at?: string | null;
  last_modified_at?: string | null;
  created_at?: string | null;
}): string | null {
  const candidates = [rec.mtime_iso, rec.updated_at, rec.last_modified_at, rec.created_at];
  for (const c of candidates) {
    if (typeof c === "string" && c.trim().length > 0) return c.trim();
  }
  return null;
}

function collectMinMaxIso(
  isos: Array<string | null | undefined>
): { oldest: string | null; latest: string | null } {
  let oldestIso: string | null = null;
  let oldestTs = Infinity;
  let latestIso: string | null = null;
  let latestTs = -Infinity;
  for (const raw of isos) {
    if (!raw) continue;
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const ts = Date.parse(trimmed);
    if (!Number.isFinite(ts)) continue;
    if (ts < oldestTs) {
      oldestTs = ts;
      oldestIso = trimmed;
    }
    if (ts > latestTs) {
      latestTs = ts;
      latestIso = trimmed;
    }
  }
  return { oldest: oldestIso, latest: latestIso };
}

function isJunkOrDraftCard(card: StructureCardItem): boolean {
  const role = (card.deliverable_role || "").toLowerCase();
  const tier = (card.verification_tier || "").toLowerCase();
  return (
    role === "ai_process_junk" ||
    role === "ai_useful_draft" ||
    role === "vendored_env" ||
    tier === "regenerable" ||
    tier === "ai_draft"
  );
}

function resolveSubfolderLabel(
  explicit?: string | null,
  relPath?: string | null
): string | null {
  const trimmed = (explicit ?? "").trim();
  if (trimmed && trimmed !== "." && trimmed !== "/") return trimmed;
  if (!relPath) return null;
  const norm = relPath.replace(/\\/g, "/");
  const segs = norm.split("/").filter(Boolean);
  if (segs.length <= 1) return null;
  const parent = segs[segs.length - 2]?.trim();
  if (!parent || parent === "." || parent === "..") return null;
  return parent;
}

function selectVisibleBranchCards(
  cards: StructureCardItem[],
  limit: number,
  targetFileId: string | null
): StructureCardItem[] {
  if (cards.length === 0 || limit <= 0) return [];
  const deduped: StructureCardItem[] = [];
  const seenKeys = new Set<string>();
  for (const c of cards) {
    const dedupeKey = c.name.trim().toLowerCase();
    const isTgt = Boolean(c.is_target || (targetFileId && c.file_id === targetFileId));
    if (!isTgt && seenKeys.has(dedupeKey)) continue;
    seenKeys.add(dedupeKey);
    deduped.push(c);
  }
  if (deduped.length <= limit) return deduped;

  const chosen = deduped.slice(0, limit);
  const chosenIds = new Set(chosen.map((c) => c.file_id));

  // Guarantee target & newest recent-7d cards never get sliced off by slot caps
  const mustInclude: StructureCardItem[] = [];
  for (const c of deduped.slice(limit)) {
    const isTgt = Boolean(c.is_target || (targetFileId && c.file_id === targetFileId));
    const isRec = isIsoRecentDays(pickIsoFromRecord(c), 7, c.is_recent_7d, c.days_ago);
    if (isTgt || (isRec && mustInclude.length < 2)) {
      mustInclude.push(c);
    }
  }
  for (const extra of mustInclude) {
    if (chosenIds.has(extra.file_id)) continue;
    for (let i = chosen.length - 1; i >= 0; i -= 1) {
      const cand = chosen[i];
      const candProtected =
        Boolean(cand.is_target || (targetFileId && cand.file_id === targetFileId)) ||
        isIsoRecentDays(pickIsoFromRecord(cand), 7, cand.is_recent_7d, cand.days_ago);
      if (!candProtected) {
        chosenIds.delete(cand.file_id);
        chosen[i] = extra;
        chosenIds.add(extra.file_id);
        break;
      }
    }
  }
  return chosen;
}

function buildSpatialTopology(
  data: ProjectStructureResponse,
  targetFileId: string | null
): SpatialTopologyGraph {
  const HUB_W = 196;
  const HUB_H = 66;
  const BRANCH_W = 186;
  const BRANCH_H = 52;
  const PILL_W = 264;
  const PILL_H = 64;
  const STACK_W = 196;
  const STACK_H = 66;
  const VIS_W = 260;
  const VIS_H = 234;
  const HINT_W = 202;
  const HINT_H = 64;

  const FULL_HUB_X = 46;
  const FULL_BRANCH_X = 296;
  const FULL_PILLS_X = 534;
  const FULL_STACK_X = FULL_PILLS_X + PILL_W + 34; // 832 (leaves crisp lane for SVG curly brace)

  const COMPACT_BRANCH_X = 16;
  const COMPACT_PILLS_X = 224;
  const COMPACT_STACK_X = COMPACT_PILLS_X + PILL_W + 30; // 518

  // Ghoniem |V_vis| <= 28 strict sparsity budget:
  // 1 Hub + <= 4 Branches + <= 12 Pills + <= 3 Stack Badges + <= 5 Freestanding Visuals + <= 4 Cross-Hints
  interface RawGroup {
    id: string;
    hashLabel: string;
    color: string;
    rank: number;
    hasTarget: boolean;
    latestMtimeIso: string | null;
    oldestMtimeIso: string | null;
    recentCount7d: number | null;
    foldedIsVersions: boolean | null;
    cards: StructureCardItem[];
    foldedItems: StructureCardItem[];
    suites: DataSuiteRecord[];
    sessions: StructureKeySessionItem[];
    stacks: StructureCardStack[];
  }

  const groups: RawGroup[] = [];
  const seenSuiteIds = new Set<string>();

  (data.branches || []).slice(0, 4).forEach((b, idx) => {
    const bid = b.branch_id || b.id || `branch-${idx}`;
    const rawLbl = b.branch_label || b.label || "核心模块";
    const uniqueSuites = (b.data_suites ?? []).filter((s) => {
      if (seenSuiteIds.has(s.suite_id)) return false;
      seenSuiteIds.add(s.suite_id);
      return true;
    });
    const branchPrimaryCards =
      b.primary_items && b.primary_items.length > 0 ? b.primary_items : b.face_up_cards ?? [];
    groups.push({
      id: bid,
      hashLabel: shortenBranchTitle(rawLbl),
      color: pickBranchSplineColor(rawLbl, idx),
      rank: branchUpstreamRank(rawLbl),
      hasTarget:
        Boolean(b.contains_target) ||
        Boolean(branchPrimaryCards.some((c) => c.is_target || (targetFileId && c.file_id === targetFileId))),
      latestMtimeIso: b.latest_mtime_iso ?? null,
      oldestMtimeIso: b.oldest_mtime_iso ?? null,
      recentCount7d: typeof b.recent_count_7d === "number" ? b.recent_count_7d : null,
      foldedIsVersions: typeof b.folded_is_versions === "boolean" ? b.folded_is_versions : null,
      cards: branchPrimaryCards,
      foldedItems: b.folded_items ?? [],
      suites: uniqueSuites,
      sessions: [],
      stacks: b.card_stacks ?? [],
    });
  });

  // Support deduplicated top-level unassigned_data_suites / data_suites (#130)
  const topSuites = [...(data.unassigned_data_suites ?? []), ...(data.data_suites ?? [])].filter(
    (s) => {
      if (seenSuiteIds.has(s.suite_id)) return false;
      seenSuiteIds.add(s.suite_id);
      return true;
    }
  );
  if (topSuites.length > 0 && groups.length < 4) {
    const suiteIsoBounds = collectMinMaxIso(
      topSuites.flatMap((s) => [
        s.mtime_iso,
        s.latest_mtime_iso,
        s.oldest_mtime_iso,
        ...(s.data_files ?? []).map((f) => f.mtime_iso),
      ])
    );
    groups.push({
      id: "data-suites-branch",
      hashLabel: "# 实验数据套装",
      color: "#2dd4bf",
      rank: 0,
      hasTarget: false,
      latestMtimeIso: suiteIsoBounds.latest,
      oldestMtimeIso: suiteIsoBounds.oldest,
      recentCount7d: null,
      foldedIsVersions: false,
      cards: [],
      foldedItems: [],
      suites: topSuites,
      sessions: [],
      stacks: [],
    });
  } else if (topSuites.length > 0 && groups.length > 0) {
    groups[0].suites = [...groups[0].suites, ...topSuites];
  }

  if (data.key_sessions && data.key_sessions.length > 0 && groups.length < 4) {
    const dedupSessions: StructureKeySessionItem[] = [];
    const seenConvIds = new Set<string>();
    const seenTitleKeys = new Set<string>();
    const seenTitleSnippetKeys = new Set<string>();
    for (const s of data.key_sessions) {
      const convId = (s.conversation_id || "").trim();
      const agentNorm = (s.agent || "").trim().toLowerCase();
      const titleNorm = cleanPreviewText(s.title || "").slice(0, 48).toLowerCase();
      const snippetNorm = cleanPreviewText(s.summary || "").slice(0, 64).toLowerCase();
      const titleKey = `${agentNorm}::${titleNorm}`;
      const titleSnippetKey = `${agentNorm}::${titleNorm}::${snippetNorm}`;
      if (convId && seenConvIds.has(convId)) continue;
      if (titleNorm && seenTitleKeys.has(titleKey)) continue;
      if (titleNorm && seenTitleSnippetKeys.has(titleSnippetKey)) continue;
      if (convId) seenConvIds.add(convId);
      if (titleNorm) {
        seenTitleKeys.add(titleKey);
        seenTitleSnippetKeys.add(titleSnippetKey);
      }
      dedupSessions.push(s);
      if (dedupSessions.length >= 2) break;
    }
    const sessIsoBounds = collectMinMaxIso(dedupSessions.map((s) => pickIsoFromRecord(s)));
    groups.push({
      id: "sessions-decisions-branch",
      hashLabel: "# 关键对话",
      color: "#a78bfa",
      rank: 4,
      hasTarget: false,
      latestMtimeIso: sessIsoBounds.latest,
      oldestMtimeIso: sessIsoBounds.oldest,
      recentCount7d: null,
      foldedIsVersions: false,
      cards: [],
      foldedItems: [],
      suites: [],
      sessions: dedupSessions,
      stacks: [],
    });
  }

  // Order upstream -> downstream consistently (Petre 1995 invariant readership convention!)
  groups.sort((a, b) => a.rank - b.rank);

  const causalEdges: CausalEdgeRecord[] = data.causal_edges ?? [];
  const astLineByFileId = new Map<string, number>();
  for (const ce of causalEdges) {
    if (ce.source_line && ce.source_line > 0) {
      if (!astLineByFileId.has(ce.source_id)) astLineByFileId.set(ce.source_id, ce.source_line);
      if (!astLineByFileId.has(ce.target_id)) astLineByFileId.set(ce.target_id, ce.source_line);
    }
  }

  const maxPerGroup = 5;
  const maxTotalPills = 22;
  const branches: SpatialBranchNode[] = [];
  const pills: SpatialPillNode[] = [];
  const stacks: SpatialStackBadgeNode[] = [];
  const visualCandidates: Array<{
    id: string;
    sourcePillId: string | null;
    sourceBranchId?: string | null;
    evidenceState: "direct" | "inferred";
    evidenceTier: "confirmed" | "provenance_backed" | "auto_candidate";
    evidenceBadge?: string | null;
    evidenceReasonZh?: string | null;
    sourceLine?: number | null;
    sourceYFull: number;
    sourceYCompact: number;
    priority: number;
    title: string;
    summary: string;
    mtimeIso: string | null;
    dateLabel: string;
    isRecent7d: boolean;
    ext: string;
    fileId: string | null;
    mediaId?: string | null;
    absPath: string | null;
    relPath: string | null;
    thumbUrl480: string;
    isTarget: boolean;
    isSubmittedFinal: boolean;
    isUserConfirmed: boolean;
    decisionNote?: string | null;
    card?: StructureCardItem;
  }> = [];

  let curFullY = 76;
  let curCompactY = 96;

  groups.forEach((grp, gIdx) => {
    const groupPillNodes: SpatialPillNode[] = [];

    // Prioritize explicitly confirmed / target deliverables FIRST so unpaired CSV suites never crowd out key results!
    const confirmedCards = grp.cards.filter(
      (c) =>
        Boolean(c.is_user_confirmed || c.is_target || (targetFileId && c.file_id === targetFileId)) ||
        (c.review_state === "verified" &&
          (c.adoption_state === "submitted" || c.adoption_state === "published"))
    );
    const pairedSuites = grp.suites.filter(
      (s) => (s.paired_plot_files?.length ?? 0) > 0 && s.has_paired_plot !== false
    );
    const maxSuitesForBranch =
      confirmedCards.length >= maxPerGroup
        ? 0
        : groups.length >= 4
          ? 1
          : Math.min(2, Math.max(0, maxPerGroup - confirmedCards.length));
    const chosenSuites = (pairedSuites.length > 0 ? pairedSuites : grp.suites).slice(
      0,
      maxSuitesForBranch
    );
    const faceCardSlots = Math.max(confirmedCards.length, maxPerGroup - chosenSuites.length);
    const visibleCards = selectVisibleBranchCards(grp.cards, faceCardSlots, targetFileId);

    // A) Face-up file cards (confirmed, target & recent deliverables lead!)
    for (const card of visibleCards) {
      if (pills.length + groupPillNodes.length >= maxTotalPills) break;
      const ext = extractNormalizedExt(card.ext || card.name);
      const summary = formatHumanSummary({
        humanSummary: card.human_summary,
        oneLineAbstract: card.one_line_abstract,
        name: card.name,
        ext: card.ext,
        relPath: card.rel_path,
        deliverableRole: card.deliverable_role,
      });
      const roleSpec = resolveDeliverableRoleBadge({
        deliverableRole: card.deliverable_role,
        roleBadge: card.role_badge,
        verificationTier: card.verification_tier,
        name: card.name,
        relPath: card.rel_path,
        humanSummary: summary,
      });
      const isTarget = Boolean(card.is_target || (targetFileId && card.file_id === targetFileId));
      const isSubmitted = roleSpec.tone === "submitted_final";
      const cardIso = pickIsoFromRecord(card);
      const cardDateLabel = formatDateWithRelative(cardIso, {
        dateYmd: card.date_ymd,
        daysAgo: card.days_ago,
      });
      const cardIsRecent7d = isIsoRecentDays(cardIso, 7, card.is_recent_7d, card.days_ago);
      const thumb360 = resolveFileThumbUrl({
        thumbUrl: card.thumb_url,
        fileId: card.file_id,
        mediaId: card.media_id,
        ext: card.ext,
        name: card.name,
        width: 360,
      });
      const thumb960 = resolveFileThumbUrl({
        thumbUrl: card.thumb_url,
        fileId: card.file_id,
        mediaId: card.media_id,
        ext: card.ext,
        name: card.name,
        width: 960,
      });
      const astLine = astLineByFileId.get(card.file_id) ?? null;

      const pillId = `pill-file-${card.file_id}`;
      groupPillNodes.push({
        id: pillId,
        branchId: grp.id,
        branchColor: grp.color,
        title: card.name,
        summary,
        mtimeIso: cardIso,
        dateLabel: cardDateLabel,
        isRecent7d: cardIsRecent7d,
        subfolderLabel: card.subfolder_label?.trim() || null,
        isTarget,
        isSubmittedFinal: isSubmitted,
        fileId: card.file_id,
        memberFileIds: [card.file_id],
        absPath: card.abs_path ?? null,
        relPath: card.rel_path ?? null,
        ext,
        thumbUrl: thumb360,
        astLineBadge: astLine ? `AST L${astLine}` : null,
        payload: { kind: "file", card },
        w: PILL_W,
        h: PILL_H,
        compact: { x: 0, y: 0, z: 0, scale: 1 },
        full: { x: 0, y: 0, z: 0, scale: 1 },
      });

      const isUserConfirmed = Boolean(
        card.is_user_confirmed ||
          (card.review_state === "verified" &&
            (card.adoption_state === "submitted" ||
              card.adoption_state === "published" ||
              card.adoption_state === "adopted"))
      );
      const isInteractiveHtml =
        ext === ".html" || ext === ".htm" || card.preview_kind === "interactive_html";
      const isVisualDeliverable =
        Boolean(thumb960) &&
        (isVisualPreviewableExt(ext) ||
          isInteractiveHtml ||
          card.preview_kind === "image" ||
          card.preview_kind === "pdf" ||
          card.preview_kind === "pptx");

      if (isVisualDeliverable && thumb960) {
        const isCuratedFig =
          card.deliverable_role === "curated_figure" ||
          card.role_badge === "核心成果图表";
        const prio =
          (isTarget ? 300 : 0) +
          (isUserConfirmed ? 240 : 0) +
          (isSubmitted ? 140 : 0) +
          ([".tif", ".tiff", ".png", ".svg", ".emd"].includes(ext)
            ? isCuratedFig
              ? 95
              : 70
            : 0) +
          (ext === ".pdf" ? 92 : 0) +
          (isInteractiveHtml ? 90 : 0) +
          (ext === ".pptx" ? 65 : 0);
        visualCandidates.push({
          id: `vis-file-${card.file_id}`,
          sourcePillId: pillId,
          sourceBranchId: grp.id,
          evidenceState: "direct",
          evidenceTier: isUserConfirmed || isSubmitted ? "confirmed" : "auto_candidate",
          evidenceBadge: isUserConfirmed ? "已确认成果" : isSubmitted ? "正式提交定稿" : "待确认",
          evidenceReasonZh: card.decision_note ?? null,
          sourceLine: astLine,
          sourceYFull: 0,
          sourceYCompact: 0,
          priority: prio,
          title: card.name,
          summary,
          mtimeIso: cardIso,
          dateLabel: cardDateLabel,
          isRecent7d: cardIsRecent7d,
          ext,
          fileId: card.file_id,
          mediaId: card.media_id,
          absPath: card.abs_path ?? null,
          relPath: card.rel_path ?? null,
          thumbUrl480: thumb960,
          isTarget,
          isSubmittedFinal: isSubmitted || isUserConfirmed,
          isUserConfirmed,
          decisionNote: card.decision_note ?? null,
          card,
        });
      }
    }

    // B) Dataset suites (fill remaining branch slots; only REAL paired-plot suites enter right-side visual stage!)
    for (const st of chosenSuites) {
      if (groupPillNodes.length >= maxPerGroup || pills.length + groupPillNodes.length >= maxTotalPills) break;
      const primaryPlot = st.paired_plot_files?.[0] ?? null;
      const primaryData = st.data_files?.[0] ?? null;
      const fid = primaryPlot?.file_id ?? primaryData?.file_id ?? null;
      const memberIds = [
        ...(st.data_files ?? []).map((d) => d.file_id),
        ...(st.script_files ?? []).map((s) => s.file_id),
        ...(st.paired_plot_files ?? []).map((p) => p.file_id),
      ];
      const astLine =
        st.script_files?.find((s) => s.source_line)?.source_line ??
        (fid ? astLineByFileId.get(fid) ?? null : null);
      const suiteIsoRange = collectMinMaxIso([
        st.mtime_iso,
        st.latest_mtime_iso,
        primaryPlot?.mtime_iso,
        primaryData?.mtime_iso,
        ...(st.data_files ?? []).map((f) => f.mtime_iso),
        ...(st.paired_plot_files ?? []).map((f) => f.mtime_iso),
      ]);
      const suiteIso = st.mtime_iso || st.latest_mtime_iso || suiteIsoRange.latest;
      const suiteDateLabel = formatDateWithRelative(suiteIso, {
        dateYmd: st.date_ymd,
        daysAgo: st.days_ago,
      });
      const suiteIsRecent7d = isIsoRecentDays(suiteIso, 7, st.is_recent_7d, st.days_ago);

      const thumb360 = resolveFileThumbUrl({
        thumbUrl: st.curve_thumb_url || primaryPlot?.thumb_url,
        fileId: fid,
        ext: primaryPlot?.ext || ".png",
        name: primaryPlot?.name || st.specimen_label,
        width: 360,
      });
      const thumb960 = resolveFileThumbUrl({
        thumbUrl: st.curve_thumb_url || primaryPlot?.thumb_url,
        fileId: fid,
        ext: primaryPlot?.ext || ".png",
        name: primaryPlot?.name || st.specimen_label,
        width: 960,
      });
      const pillId = `pill-suite-${st.suite_id}`;
      const pillNode: SpatialPillNode = {
        id: pillId,
        branchId: grp.id,
        branchColor: grp.color,
        title: st.specimen_label,
        summary: st.params_label,
        mtimeIso: suiteIso,
        dateLabel: suiteDateLabel,
        isRecent7d: suiteIsRecent7d,
        isTarget: Boolean(targetFileId && memberIds.includes(targetFileId)),
        isSubmittedFinal: false,
        fileId: fid,
        memberFileIds: memberIds,
        absPath: st.primary_path || st.folder_abs_path || primaryPlot?.abs_path || primaryData?.abs_path || null,
        relPath: st.folder_rel_path || primaryPlot?.rel_path || null,
        ext: primaryPlot?.ext || ".png",
        thumbUrl: thumb360,
        astLineBadge: astLine ? `AST L${astLine}` : null,
        payload: { kind: "suite", suite: st },
        w: PILL_W,
        h: PILL_H,
        compact: { x: 0, y: 0, z: 0, scale: 1 },
        full: { x: 0, y: 0, z: 0, scale: 1 },
      };
      groupPillNodes.push(pillNode);

      const hasRealPairedPlot =
        (st.paired_plot_files?.length ?? 0) > 0 && st.has_paired_plot !== false;
      if (hasRealPairedPlot && thumb960) {
        const hasAstScript = Boolean((st.script_files?.length ?? 0) > 0 || astLine);
        const plotIso = primaryPlot?.mtime_iso || suiteIso;
        const plotDateLabel = formatDateWithRelative(plotIso, {
          dateYmd: primaryPlot?.date_ymd ?? st.date_ymd,
          daysAgo: primaryPlot?.days_ago ?? st.days_ago,
        });
        const plotIsRecent7d = isIsoRecentDays(
          plotIso,
          7,
          primaryPlot?.is_recent_7d ?? st.is_recent_7d,
          primaryPlot?.days_ago ?? st.days_ago
        );
        visualCandidates.push({
          id: `vis-suite-${st.suite_id}`,
          sourcePillId: pillId,
          sourceBranchId: grp.id,
          evidenceState: hasAstScript ? "direct" : "inferred",
          evidenceTier: "auto_candidate",
          evidenceBadge: "配对出图·待确认",
          evidenceReasonZh: `来自数据套装「${st.specimen_label}」的已配对出图`,
          sourceLine: astLine,
          sourceYFull: 0,
          sourceYCompact: 0,
          priority: 62,
          title: `${st.specimen_label} · 结果曲线`,
          summary: st.params_label,
          mtimeIso: plotIso,
          dateLabel: plotDateLabel,
          isRecent7d: plotIsRecent7d,
          ext: primaryPlot?.ext || ".png",
          fileId: fid,
          absPath: primaryPlot?.abs_path || pillNode.absPath,
          relPath: primaryPlot?.rel_path || pillNode.relPath,
          thumbUrl480: thumb960,
          isTarget: pillNode.isTarget,
          isSubmittedFinal: false,
          isUserConfirmed: false,
        });
      }
    }

    // C) Pivotal session anchors (preserving exact source_coord!)
    for (const sess of grp.sessions) {
      if (pills.length + groupPillNodes.length >= maxTotalPills) break;
      const coordVal =
        sess.source_coord?.value ?? sess.step_index ?? sess.rollout_ordinal ?? null;
      const coordPrefix =
        sess.source_coord?.kind === "rollout_ordinal" ||
        (sess.step_index == null && sess.rollout_ordinal != null)
          ? "ord "
          : "#";
      const agentKey = (sess.agent || "antigravity") as keyof typeof AGENT_META;
      const agentInfo = AGENT_META[agentKey] ?? AGENT_META.antigravity;
      const sessIso = pickIsoFromRecord(sess);
      const sessDateLabel = formatDateWithRelative(sessIso, {
        dateYmd: sess.date_ymd,
        daysAgo: sess.days_ago,
      });
      const sessIsRecent7d = isIsoRecentDays(sessIso, 7, sess.is_recent_7d, sess.days_ago);
      const pillId = `pill-sess-${sess.conversation_id}-${coordVal ?? 0}`;
      groupPillNodes.push({
        id: pillId,
        branchId: grp.id,
        branchColor: grp.color,
        title: `${agentInfo.short}${coordVal !== null ? ` ${coordPrefix}${coordVal}` : ""} · ${cleanPreviewText(
          sess.title
        )}`,
        summary: cleanPreviewText(sess.summary || "点击直达对话决策回合"),
        mtimeIso: sessIso,
        dateLabel: sessDateLabel,
        isRecent7d: sessIsRecent7d,
        isTarget: false,
        isSubmittedFinal: Boolean(sess.is_user_correction),
        fileId: null,
        memberFileIds: [],
        absPath: null,
        relPath: null,
        ext: null,
        thumbUrl: null,
        payload: { kind: "session", session: sess },
        w: PILL_W,
        h: PILL_H,
        compact: { x: 0, y: 0, z: 0, scale: 1 },
        full: { x: 0, y: 0, z: 0, scale: 1 },
      });
    }

    if (groupPillNodes.length === 0 && grp.stacks.length > 0 && grp.stacks[0].top_cards?.[0]) {
      const topC = grp.stacks[0].top_cards[0];
      const topCIso = pickIsoFromRecord(topC);
      groupPillNodes.push({
        id: `pill-stacktop-${topC.file_id}`,
        branchId: grp.id,
        branchColor: grp.color,
        title: topC.name,
        summary: formatHumanSummary({
          humanSummary: topC.human_summary,
          name: topC.name,
          ext: topC.ext,
          relPath: topC.rel_path,
        }),
        mtimeIso: topCIso,
        dateLabel: formatDateWithRelative(topCIso, {
          dateYmd: topC.date_ymd,
          daysAgo: topC.days_ago,
        }),
        isRecent7d: isIsoRecentDays(topCIso, 7, topC.is_recent_7d, topC.days_ago),
        isTarget: false,
        isSubmittedFinal: false,
        fileId: topC.file_id,
        memberFileIds: [topC.file_id],
        absPath: topC.abs_path ?? null,
        relPath: topC.rel_path ?? null,
        ext: extractNormalizedExt(topC.ext || topC.name),
        thumbUrl: resolveFileThumbUrl({
          thumbUrl: topC.thumb_url,
          fileId: topC.file_id,
          ext: topC.ext,
          name: topC.name,
          width: 360,
        }),
        payload: { kind: "file", card: topC },
        w: PILL_W,
        h: PILL_H,
        compact: { x: 0, y: 0, z: 0, scale: 1 },
        full: { x: 0, y: 0, z: 0, scale: 1 },
      });
    }

    if (groupPillNodes.length === 0) return;

    const fullClusterTop = curFullY;
    const compactClusterTop = curCompactY;

    groupPillNodes.forEach((pn, pIdx) => {
      pn.full = {
        x: FULL_PILLS_X,
        y: fullClusterTop + pIdx * (PILL_H + 12),
        z: 0,
        scale: 1,
      };
      pn.compact = {
        x: COMPACT_PILLS_X,
        y: compactClusterTop + pIdx * (PILL_H + 8),
        z: 0,
        scale: 1,
      };
      pills.push(pn);
    });

    const fullClusterH = groupPillNodes.length * PILL_H + (groupPillNodes.length - 1) * 12;
    const compactClusterH = groupPillNodes.length * PILL_H + (groupPillNodes.length - 1) * 8;

    const branchFullY = fullClusterTop + fullClusterH * 0.5 - BRANCH_H * 0.5;
    const branchCompactY = compactClusterTop + Math.min(8, Math.max(0, (compactClusterH - BRANCH_H) * 0.5));

    const fallbackBranchRange = collectMinMaxIso([
      grp.latestMtimeIso,
      grp.oldestMtimeIso,
      ...groupPillNodes.map((p) => p.mtimeIso),
      ...grp.stacks.flatMap((s) => [
        s.latest_mtime_iso,
        s.oldest_mtime_iso,
        ...(s.top_cards ?? []).map((c) => pickIsoFromRecord(c)),
      ]),
    ]);
    const branchLatestIso = grp.latestMtimeIso || fallbackBranchRange.latest;
    const branchRecent7d =
      grp.recentCount7d !== null
        ? grp.recentCount7d
        : groupPillNodes.filter((p) => p.isRecent7d).length;

    branches.push({
      id: grp.id,
      hashLabel: grp.hashLabel,
      color: grp.color,
      hasTarget: grp.hasTarget,
      latestMtimeIso: branchLatestIso,
      dateLabel: formatDateWithRelative(branchLatestIso),
      recentCount7d: branchRecent7d,
      w: BRANCH_W,
      h: BRANCH_H,
      full: { x: FULL_BRANCH_X, y: branchFullY, z: 0, scale: 1 },
      compact: { x: COMPACT_BRANCH_X, y: branchCompactY, z: 0, scale: 1 },
      pillIds: groupPillNodes.map((p) => p.id),
    });

    // Attach folded deck stack badge (max 4 stacks, returning ALL deduplicated folded_items with real deliverables first!)
    const hasFoldedSource =
      grp.stacks.length > 0 || grp.foldedItems.length > 0 || grp.suites.some((s) => s.total_count > 1);
    if (stacks.length < 4 && hasFoldedSource) {
      if (grp.stacks.length > 0 || grp.foldedItems.length > 0) {
        const primaryStack = grp.stacks[0] ?? null;
        const visibleFileIds = new Set(
          groupPillNodes.map((p) => p.fileId).filter((v): v is string => Boolean(v))
        );
        const visibleNameKeys = new Set(
          groupPillNodes.map((p) => p.title.trim().toLowerCase())
        );

        const rawFoldedPool: StructureCardItem[] = [
          ...grp.foldedItems,
          ...grp.stacks.flatMap((s) => s.folded_items ?? []),
          ...grp.stacks.flatMap((s) => s.top_cards ?? []),
        ];

        const seenFoldedIds = new Set<string>();
        const seenFoldedNames = new Set<string>();
        const filteredFolded: StructureCardItem[] = [];
        for (const sc of rawFoldedPool) {
          const fid = (sc.file_id || "").trim();
          const nk = (sc.name || "").trim().toLowerCase();
          if (visibleFileIds.has(fid) || (nk && visibleNameKeys.has(nk))) continue;
          if ((fid && seenFoldedIds.has(fid)) || (nk && seenFoldedNames.has(nk))) continue;
          if (fid) seenFoldedIds.add(fid);
          if (nk) seenFoldedNames.add(nk);
          filteredFolded.push(sc);
          if (filteredFolded.length >= 64) break;
        }
        if (filteredFolded.length === 0) {
          for (const sc of rawFoldedPool) {
            const fid = (sc.file_id || "").trim();
            const nk = (sc.name || "").trim().toLowerCase();
            if ((fid && seenFoldedIds.has(fid)) || (nk && seenFoldedNames.has(nk))) continue;
            if (fid) seenFoldedIds.add(fid);
            if (nk) seenFoldedNames.add(nk);
            filteredFolded.push(sc);
            if (filteredFolded.length >= 64) break;
          }
        }

        // Stable-partition real deliverables strictly ahead of AI draft / regenerable junk so cover shows a real deliverable
        const realFolded = filteredFolded.filter((c) => !isJunkOrDraftCard(c));
        const junkFolded = filteredFolded.filter((c) => isJunkOrDraftCard(c));
        const mergedTopCards = [...realFolded, ...junkFolded];

        const stackSum = grp.stacks.reduce((acc, s) => acc + (s.count || 0), 0);
        const totalFolded = Math.max(stackSum, mergedTopCards.length);
        const foldedIsVersions =
          grp.foldedIsVersions !== null
            ? grp.foldedIsVersions
            : typeof primaryStack?.folded_is_versions === "boolean"
              ? primaryStack.folded_is_versions
              : grp.stacks.length > 0 && grp.stacks.every((s) => s.stack_kind === "version_history");
        const stackIsoRange = collectMinMaxIso([
          ...grp.stacks.flatMap((s) => [s.oldest_mtime_iso, s.latest_mtime_iso]),
          ...mergedTopCards.map((c) => pickIsoFromRecord(c)),
        ]);
        const stackOldest = stackIsoRange.oldest || grp.oldestMtimeIso;
        const stackLatest = stackIsoRange.latest || grp.latestMtimeIso;
        const dateSpanLabel = formatShortDateRange(stackOldest, stackLatest);
        const hasRecentInFolded =
          grp.stacks.some(
            (s) => (s.recent_count_7d ?? 0) > 0 || isIsoRecentDays(s.latest_mtime_iso, 7)
          ) ||
          mergedTopCards.some((c) =>
            isIsoRecentDays(pickIsoFromRecord(c), 7, c.is_recent_7d, c.days_ago)
          );

        if (totalFolded > 0) {
          stacks.push({
            id: `stack-${grp.id}-${primaryStack?.stack_id ?? "folded"}`,
            branchId: grp.id,
            label: primaryStack?.label || "其余文件",
            versionLabel: foldedIsVersions
              ? `${formatNumber(totalFolded)} 个旧版`
              : `另外 ${formatNumber(totalFolded)} 份`,
            dateSpanLabel,
            hasRecentInFolded,
            count: totalFolded,
            stackKind: primaryStack?.stack_kind || "raw_bulk",
            topCards: mergedTopCards,
            braceSpanFull: Math.max(44, fullClusterH),
            braceSpanCompact: Math.max(44, compactClusterH),
            w: STACK_W,
            h: STACK_H,
            full: {
              x: FULL_STACK_X,
              y: fullClusterTop + fullClusterH * 0.5 - STACK_H * 0.5,
              z: 0,
              scale: 1,
            },
            compact: {
              x: COMPACT_STACK_X,
              y: compactClusterTop + compactClusterH * 0.5 - STACK_H * 0.5,
              z: 0,
              scale: 0.92,
            },
          });
        }
      } else {
        const suite = grp.suites.find((s) => s.total_count > 1);
        if (suite) {
          const suiteTopCards: StructureCardItem[] = (suite.data_files || []).slice(0, 48).map((df) => ({
            file_id: df.file_id,
            name: df.name,
            rel_path: df.rel_path,
            abs_path: df.abs_path,
            ext: df.ext || ".csv",
            size_bytes: df.size_bytes,
            mtime_iso: df.mtime_iso,
            date_ymd: df.date_ymd,
            days_ago: df.days_ago,
            is_recent_7d: df.is_recent_7d,
            human_summary: df.human_summary || `${suite.specimen_label} · ${suite.params_label}`,
            thumb_url: df.thumb_url || suite.curve_thumb_url,
          }));
          const suiteRange = collectMinMaxIso([
            suite.oldest_mtime_iso,
            suite.latest_mtime_iso,
            suite.mtime_iso,
            ...suiteTopCards.map((c) => c.mtime_iso),
          ]);
          const suiteDateSpan = formatShortDateRange(suiteRange.oldest, suiteRange.latest);
          const suiteHasRecent =
            isIsoRecentDays(suite.mtime_iso || suite.latest_mtime_iso, 7, suite.is_recent_7d, suite.days_ago) ||
            suiteTopCards.some((c) => isIsoRecentDays(c.mtime_iso, 7, c.is_recent_7d, c.days_ago));

          stacks.push({
            id: `stack-suite-${suite.suite_id}`,
            branchId: grp.id,
            label: "同组实验数据表",
            versionLabel: `${formatNumber(suite.total_count)} 组数据`,
            dateSpanLabel: suiteDateSpan,
            hasRecentInFolded: suiteHasRecent,
            count: suite.total_count,
            stackKind: "raw_bulk",
            topCards: suiteTopCards,
            braceSpanFull: Math.max(44, fullClusterH),
            braceSpanCompact: Math.max(44, compactClusterH),
            w: STACK_W,
            h: STACK_H,
            full: {
              x: FULL_STACK_X,
              y: fullClusterTop + fullClusterH * 0.5 - STACK_H * 0.5,
              z: 0,
              scale: 1,
            },
            compact: {
              x: COMPACT_STACK_X,
              y: compactClusterTop + compactClusterH * 0.5 - STACK_H * 0.5,
              z: 0,
              scale: 0.92,
            },
          });
        }
      }
    }

    curFullY += fullClusterH + (gIdx < groups.length - 1 ? 34 : 0);
    curCompactY += compactClusterH + (gIdx < groups.length - 1 ? 22 : 0);
  });

  const treeTotalFullH = Math.max(260, curFullY - 76);
  const hubFullY = 76 + treeTotalFullH * 0.5 - HUB_H * 0.5;

  const hub = {
    w: HUB_W,
    h: HUB_H,
    full: { x: 46, y: hubFullY, z: 0, scale: 1 },
    compact: { x: 16, y: 16, z: 0, scale: 0.9 },
  };

  // Map fileId -> pillNode & branchId -> branchNode for AST causal & authoritative key_results binding!
  const pillMap = new Map(pills.map((p) => [p.id, p]));
  const branchById = new Map(branches.map((b) => [b.id, b]));
  const pillByFileId = new Map<string, SpatialPillNode>();
  for (const p of pills) {
    if (p.fileId) pillByFileId.set(p.fileId, p);
    for (const mfid of p.memberFileIds) {
      if (!pillByFileId.has(mfid)) pillByFileId.set(mfid, p);
    }
  }

  // Upgrade legacy visualCandidates with AST edges (only used if backend key_results is absent)
  for (const vc of visualCandidates) {
    if (vc.fileId) {
      const genEdge = causalEdges.find(
        (ce) =>
          ce.target_id === vc.fileId &&
          (ce.relation === "generates" ||
            ce.relation === "declares_output" ||
            ce.relation === "embedded_in")
      );
      if (genEdge) {
        const generatorPill = pillByFileId.get(genEdge.source_id);
        if (generatorPill) {
          vc.sourcePillId = generatorPill.id;
        }
        vc.evidenceState = genEdge.evidence_state === "inferred" ? "inferred" : "direct";
        if (genEdge.source_line) vc.sourceLine = genEdge.source_line;
      }
    }
    const sp = vc.sourcePillId ? pillMap.get(vc.sourcePillId) : null;
    const sb = vc.sourceBranchId ? branchById.get(vc.sourceBranchId) : null;
    vc.sourceYFull = sp ? sp.full.y : sb ? sb.full.y : hub.full.y;
    vc.sourceYCompact = sp ? sp.compact.y : sb ? sb.compact.y : hub.compact.y;
  }

  // Build Intra-Tree Directional Causal Threads (e.g. Data Suite -> Python Script!)
  const intraCausalThreads: SpatialIntraCausalThread[] = [];
  const seenThreadKeys = new Set<string>();
  for (const ce of causalEdges) {
    if (ce.cross_project) continue;
    const srcPill = pillByFileId.get(ce.source_id);
    const dstPill = pillByFileId.get(ce.target_id);
    if (!srcPill || !dstPill || srcPill.id === dstPill.id) continue;
    const tKey = `${srcPill.id}->${dstPill.id}`;
    if (seenThreadKeys.has(tKey)) continue;
    seenThreadKeys.add(tKey);
    intraCausalThreads.push({
      id: `causal-${ce.id || tKey}`,
      fromPillId: srcPill.id,
      toPillId: dstPill.id,
      evidenceState: ce.evidence_state === "inferred" ? "inferred" : "direct",
      sourceLine: ce.source_line,
      relation: ce.relation,
    });
    if (intraCausalThreads.length >= 6) break;
  }

  // Authoritative Backend Key Results (Single Source of Truth from deliverable_evidence.py):
  // When `data.key_results` is provided by backend, render it directly without ad-hoc frontend guessing!
  let chosenVisuals: typeof visualCandidates = [];
  if (Array.isArray(data.key_results)) {
    chosenVisuals = data.key_results
      .slice(0, 5)
      .map((kr) => {
        const ext = extractNormalizedExt(kr.ext || kr.name);
        const genEdge = causalEdges.find(
          (ce) =>
            ce.target_id === kr.file_id &&
            (ce.relation === "generates" ||
              ce.relation === "declares_output" ||
              ce.relation === "embedded_in")
        );
        const generatorPill = genEdge ? pillByFileId.get(genEdge.source_id) : undefined;
        const directPill = pillByFileId.get(kr.file_id);
        const anchorPill = generatorPill ?? directPill ?? null;
        const anchorBranch =
          (kr.source_branch_id ? branchById.get(kr.source_branch_id) : null) ??
          (anchorPill ? branchById.get(anchorPill.branchId) : null) ??
          branches[0] ??
          null;
        const astLine = genEdge?.source_line ?? astLineByFileId.get(kr.file_id) ?? null;
        const summary = formatHumanSummary({
          humanSummary: kr.human_summary,
          name: kr.name,
          ext: kr.ext,
          relPath: kr.rel_path,
          deliverableRole: kr.deliverable_role,
        });
        const rawThumb960 =
          resolveFileThumbUrl({
            thumbUrl: kr.thumb_url,
            fileId: kr.file_id,
            mediaId: kr.media_id,
            ext: kr.ext,
            name: kr.name,
            width: 960,
          }) ||
          ((ext === ".html" || ext === ".htm") && kr.file_id
            ? `/api/files/${encodeURIComponent(kr.file_id)}/thumb?w=960&v=7`
            : "");
        const thumb960 =
          (ext === ".html" || ext === ".htm") && rawThumb960.includes("/thumb")
            ? rawThumb960.replace(/([?&])v=\d+/i, "$1v=7")
            : rawThumb960;
        const krIso = pickIsoFromRecord(kr);
        const krDateLabel = formatDateWithRelative(krIso, {
          dateYmd: kr.date_ymd,
          daysAgo: kr.days_ago,
        });
        const krIsRecent7d = isIsoRecentDays(krIso, 7, kr.is_recent_7d, kr.days_ago);
        const cardFromKr: StructureCardItem = {
          file_id: kr.file_id,
          name: kr.name,
          rel_path: kr.rel_path ?? null,
          abs_path: kr.abs_path ?? null,
          ext: kr.ext ?? ext,
          size_bytes: kr.size_bytes ?? null,
          mtime_iso: krIso,
          date_ymd: kr.date_ymd ?? null,
          days_ago: kr.days_ago ?? null,
          is_recent_7d: krIsRecent7d,
          human_summary: summary,
          thumb_url: thumb960,
          role_badge: kr.role_badge ?? kr.evidence_badge,
          deliverable_role: kr.deliverable_role ?? null,
          review_state: kr.is_confirmed ? "verified" : "unreviewed",
          adoption_state: kr.is_confirmed ? "submitted" : "proposed",
          is_user_confirmed: Boolean(kr.is_user_confirmed),
          decision_note: kr.decision_note ?? null,
          preview_kind: kr.preview_kind ?? null,
          page_count: kr.page_count ?? kr.slide_count ?? null,
          slide_count: kr.slide_count ?? null,
          media_id: kr.media_id ?? null,
          is_target: Boolean(kr.is_target || (targetFileId && kr.file_id === targetFileId)),
        };
        const isTgt = Boolean(kr.is_target || (targetFileId && kr.file_id === targetFileId));
        return {
          id: kr.result_id || `vis-kr-${kr.file_id}`,
          sourcePillId: anchorPill ? anchorPill.id : null,
          sourceBranchId: anchorBranch ? anchorBranch.id : kr.source_branch_id ?? null,
          evidenceState:
            kr.evidence_tier === "confirmed" || kr.evidence_tier === "provenance_backed"
              ? ("direct" as const)
              : ("inferred" as const),
          evidenceTier: kr.evidence_tier,
          evidenceBadge: kr.evidence_badge,
          evidenceReasonZh: kr.evidence_reason_zh ?? kr.decision_note ?? null,
          sourceLine: astLine,
          sourceYFull: anchorPill
            ? anchorPill.full.y
            : anchorBranch
              ? anchorBranch.full.y
              : hub.full.y,
          sourceYCompact: anchorPill
            ? anchorPill.compact.y
            : anchorBranch
              ? anchorBranch.compact.y
              : hub.compact.y,
          priority: kr.is_confirmed ? 300 : kr.evidence_tier === "provenance_backed" ? 200 : 100,
          title: kr.name,
          summary,
          mtimeIso: krIso,
          dateLabel: krDateLabel,
          isRecent7d: krIsRecent7d,
          ext,
          fileId: kr.file_id,
          mediaId: kr.media_id ?? null,
          absPath: kr.abs_path ?? null,
          relPath: kr.rel_path ?? null,
          thumbUrl480: thumb960,
          isTarget: isTgt,
          isSubmittedFinal: Boolean(kr.is_confirmed),
          isUserConfirmed: Boolean(kr.is_user_confirmed),
          decisionNote: kr.decision_note ?? null,
          card: cardFromKr,
          pageCount: kr.page_count ?? kr.slide_count ?? null,
        };
      })
      .filter((v) => Boolean(v.thumbUrl480))
      .sort((a, b) => a.sourceYFull - b.sourceYFull);
  } else {
    const dedupedVisualCandidates: typeof visualCandidates = [];
    const seenVisFileIds = new Set<string>();
    for (const vc of [...visualCandidates].sort((a, b) => b.priority - a.priority)) {
      const fkey = vc.fileId || vc.id;
      if (seenVisFileIds.has(fkey)) continue;
      seenVisFileIds.add(fkey);
      dedupedVisualCandidates.push(vc);
    }
    const hasExplicitConfirmed = dedupedVisualCandidates.some((vc) => vc.isUserConfirmed);
    const filteredVisualPool = hasExplicitConfirmed
      ? dedupedVisualCandidates.filter((vc) => vc.isUserConfirmed || vc.isTarget)
      : dedupedVisualCandidates;
    chosenVisuals = filteredVisualPool
      .slice(0, 5)
      .sort((a, b) => a.sourceYFull - b.sourceYFull);
  }

  const VIS_BOX_H = 244;
  const colNextYFull = [54, 96];
  let compactVisNextY = 20;
  const anyBranchHasStacks = stacks.length > 0;
  // Strict non-overlapping X-columns (>= 84px past STACK_W right edge!)
  const fullVisualBaseCol0X = anyBranchHasStacks
    ? FULL_STACK_X + STACK_W + 84
    : FULL_PILLS_X + PILL_W + 84;
  const fullVisualBaseCol1X = fullVisualBaseCol0X + VIS_W + 44;
  const compactScale = 0.72;
  const compactVisualX = anyBranchHasStacks
    ? Math.round(COMPACT_STACK_X + STACK_W * 0.92 + 64)
    : COMPACT_PILLS_X + PILL_W + 64;

  const coreTreeFullObstacles: AabbBox[] = [
    { x: hub.full.x, y: hub.full.y, w: HUB_W, h: HUB_H },
    ...branches.map((b) => ({ x: b.full.x, y: b.full.y, w: b.w, h: b.h })),
    ...pills.map((p) => ({ x: p.full.x, y: p.full.y, w: p.w, h: p.h })),
    ...stacks.map((s) => ({ x: s.full.x, y: s.full.y, w: s.w, h: s.h })),
  ];

  const tempVisFullBoxes: Array<{ x: number; y: number; w: number; h: number }> = [];
  const tempVisCompactCoords: Array<{ x: number; y: number }> = [];

  chosenVisuals.forEach((vc, idx) => {
    const col = idx % 2;
    const jitterX = col === 0 ? (idx % 3 === 1 ? 10 : 0) : idx % 3 === 0 ? 0 : 12;
    const fullX = (col === 0 ? fullVisualBaseCol0X : fullVisualBaseCol1X) + jitterX;
    const desiredFullY = Math.max(colNextYFull[col], vc.sourceYFull - 48);
    colNextYFull[col] = desiredFullY + VIS_BOX_H + 26;
    tempVisFullBoxes.push({ x: fullX, y: desiredFullY, w: VIS_W, h: VIS_BOX_H });

    const scaledCompactH = VIS_BOX_H * compactScale;
    const desiredCompactY = Math.max(compactVisNextY, vc.sourceYCompact - 24);
    compactVisNextY = desiredCompactY + scaledCompactH + 16;
    tempVisCompactCoords.push({ x: compactVisualX, y: desiredCompactY });
  });

  if (tempVisFullBoxes.length > 0) {
    const maxVisFullY = Math.max(curFullY + 260, colNextYFull[0] + 180, colNextYFull[1] + 180, 760);
    relaxPeripheralBoxes(
      tempVisFullBoxes,
      coreTreeFullObstacles,
      fullVisualBaseCol0X - 16,
      fullVisualBaseCol1X + VIS_W + 72,
      20,
      maxVisFullY,
      26
    );
  }

  const visuals: SpatialFreestandingVisualNode[] = chosenVisuals.map((vc, idx) => ({
    id: vc.id,
    sourcePillId: vc.sourcePillId,
    sourceBranchId: vc.sourceBranchId ?? null,
    evidenceState: vc.evidenceState,
    evidenceTier: vc.evidenceTier,
    evidenceBadge: vc.evidenceBadge ?? null,
    evidenceReasonZh: vc.evidenceReasonZh ?? null,
    sourceLine: vc.sourceLine,
    title: vc.title,
    summary: vc.summary,
    mtimeIso: vc.mtimeIso,
    dateLabel: vc.dateLabel,
    isRecent7d: vc.isRecent7d,
    ext: vc.ext,
    fileId: vc.fileId,
    mediaId: vc.mediaId,
    absPath: vc.absPath,
    relPath: vc.relPath,
    thumbUrl480: vc.thumbUrl480,
    isTarget: vc.isTarget,
    isSubmittedFinal: vc.isSubmittedFinal,
    isUserConfirmed: vc.isUserConfirmed,
    decisionNote: vc.decisionNote ?? null,
    card: vc.card,
    w: VIS_W,
    h: VIS_H,
    full: {
      x: Math.round(tempVisFullBoxes[idx].x),
      y: Math.round(tempVisFullBoxes[idx].y),
      z: 0,
      scale: 1,
    },
    compact: {
      x: Math.round(tempVisCompactCoords[idx].x),
      y: Math.round(tempVisCompactCoords[idx].y),
      z: 0,
      scale: compactScale,
    },
  }));

  // Merge AST cross-project causal_edges into cross_project_links (cap <= 4 peripheral 3D hints!)
  const mergedCrossLinks: Array<{
    link: StructureCrossProjectLink;
    evidenceState: "direct" | "inferred";
    sourceLine?: number | null;
  }> = [];
  const seenPeers = new Set<string>();

  for (const ce of causalEdges) {
    if (!ce.cross_project || !ce.peer_project_id || seenPeers.has(ce.peer_project_id)) continue;
    seenPeers.add(ce.peer_project_id);
    const localAnchorFid = pillByFileId.has(ce.target_id) ? ce.target_id : ce.source_id;
    mergedCrossLinks.push({
      evidenceState: ce.evidence_state === "inferred" ? "inferred" : "direct",
      sourceLine: ce.source_line,
      link: {
        peer_project_id: ce.peer_project_id,
        peer_project_name: ce.peer_project_name || ce.peer_short_label || ce.peer_project_id,
        peer_short_label: ce.peer_short_label || ce.peer_project_name || ce.peer_project_id,
        origin: "inferred_evidence",
        relation_label:
          ce.label_zh ||
          (ce.source_line ? `AST L${ce.source_line} 跨课题读取` : "跨课题数据因果"),
        linked_file_id: localAnchorFid,
        evidence_count: 1,
      },
    });
  }

  for (const rawLink of data.cross_project_links ?? []) {
    if (mergedCrossLinks.length >= 4) break;
    if (seenPeers.has(rawLink.peer_project_id)) continue;
    seenPeers.add(rawLink.peer_project_id);
    mergedCrossLinks.push({
      evidenceState: rawLink.origin === "inferred_evidence" ? "direct" : "inferred",
      sourceLine: null,
      link: rawLink,
    });
  }

  const cappedLinks = mergedCrossLinks.slice(0, 4);
  const branchMap = new Map(branches.map((b) => [b.id, b]));

  const fullObstacles: AabbBox[] = [
    { x: hub.full.x, y: hub.full.y, w: HUB_W, h: HUB_H },
    ...branches.map((b) => ({ x: b.full.x, y: b.full.y, w: b.w, h: b.h })),
    ...pills.map((p) => ({ x: p.full.x, y: p.full.y, w: p.w, h: p.h })),
    ...stacks.map((s) => ({ x: s.full.x, y: s.full.y, w: s.w, h: s.h })),
    ...visuals.map((v) => ({ x: v.full.x, y: v.full.y, w: v.w, h: v.h })),
  ];

  const compactObstacles: AabbBox[] = [
    { x: hub.compact.x, y: hub.compact.y, w: HUB_W * 0.9, h: HUB_H * 0.9 },
    ...branches.map((b) => ({ x: b.compact.x, y: b.compact.y, w: b.w, h: b.h })),
    ...pills.map((p) => ({ x: p.compact.x, y: p.compact.y, w: p.w, h: p.h })),
    ...stacks.map((s) => ({ x: s.compact.x, y: s.compact.y, w: s.w * 0.92, h: s.h * 0.92 })),
    ...visuals.map((v) => ({ x: v.compact.x, y: v.compact.y, w: v.w * compactScale, h: VIS_BOX_H * compactScale })),
  ];

  // Dedicated Far-Left Lane (`x = hub.full.x - HINT_W - 68`) in Full Mode + Clean Bottom Band in Compact Mode
  // so 3D peripheral cross-project hints NEVER overlap the Root Hub card or `# Branch` pills!
  const farLeftHintX = FULL_HUB_X - HINT_W - 68;
  const tempFullBoxes: Array<{ x: number; y: number; w: number; h: number }> = [];
  const tempCompactBoxes: Array<{ x: number; y: number; w: number; h: number }> = [];
  const hintMeta: Array<{
    id: string;
    anchorKind: "pill" | "branch";
    anchorId: string;
    evidenceState: "direct" | "inferred";
    sourceLine?: number | null;
    link: StructureCrossProjectLink;
    color: string;
    isAuto: boolean;
  }> = [];

  const maxCompactObstacleBottom = compactObstacles.reduce(
    (acc, ob) => Math.max(acc, ob.y + ob.h),
    Math.max(curCompactY, compactVisNextY)
  );
  const baseCompactBottom = maxCompactObstacleBottom + 36;

  cappedLinks.forEach((entry, idx) => {
    const { link, evidenceState, sourceLine } = entry;
    const isAuto = link.origin === "inferred_evidence" || evidenceState === "direct";
    const color = isAuto ? "#0ea5a4" : "#8b5cf6";

    let anchorKind: "pill" | "branch" = "branch";
    let anchorId = branches[idx % Math.max(1, branches.length)]?.id ?? "";

    if (link.linked_file_id) {
      const matchedPill = pillByFileId.get(link.linked_file_id);
      if (matchedPill) {
        anchorKind = "pill";
        anchorId = matchedPill.id;
      }
    }
    if (anchorKind === "branch" && link.linked_branch_id && branchMap.has(link.linked_branch_id)) {
      anchorId = link.linked_branch_id;
    } else if (anchorKind === "branch" && branches.length > 0) {
      const rel = `${link.relation_label} ${link.peer_project_name}`.toLowerCase();
      const matchedBranch = branches.find((b) => {
        if (/代码|脚本|模型|fvm|comsol|kmc/.test(rel) && /代码|模型/.test(b.hashLabel)) return true;
        if (/测温|曲线|数据|实验/.test(rel) && /数据/.test(b.hashLabel)) return true;
        if (/图|显微|汇报|表征/.test(rel) && /图/.test(b.hashLabel)) return true;
        return false;
      });
      if (matchedBranch) anchorId = matchedBranch.id;
    }

    const anchorFullCoords =
      anchorKind === "pill"
        ? pillMap.get(anchorId)?.full ?? { x: FULL_BRANCH_X, y: 180 }
        : branchMap.get(anchorId)?.full ?? { x: FULL_BRANCH_X, y: 180 };

    const slotYOffset = (idx - (cappedLinks.length - 1) * 0.5) * (HINT_H + 42);
    tempFullBoxes.push({
      x: farLeftHintX,
      y: Math.max(28, anchorFullCoords.y * 0.45 + hubFullY * 0.55 + slotYOffset),
      w: HINT_W,
      h: HINT_H,
    });

    const compactCol = idx % 3;
    const compactRow = Math.floor(idx / 3);
    tempCompactBoxes.push({
      x: 20 + compactCol * (Math.round(HINT_W * 0.88) + 28),
      y: baseCompactBottom + compactRow * (Math.round(HINT_H * 0.88) + 18),
      w: HINT_W * 0.88,
      h: HINT_H * 0.88,
    });

    hintMeta.push({
      id: `cross-hint-${link.peer_project_id}-${idx}`,
      anchorKind,
      anchorId,
      evidenceState,
      sourceLine,
      link,
      color,
      isAuto,
    });
  });

  const maxStageFullY = Math.max(
    curFullY + 180,
    colNextYFull[0] + 150,
    colNextYFull[1] + 150,
    680
  );
  relaxPeripheralBoxes(
    tempFullBoxes,
    fullObstacles,
    farLeftHintX - 24,
    fullVisualBaseCol1X + VIS_W + 40,
    18,
    maxStageFullY,
    38
  );
  relaxPeripheralBoxes(
    tempCompactBoxes,
    compactObstacles,
    14,
    Math.max(820, compactVisualX + Math.round(VIS_W * compactScale)),
    baseCompactBottom,
    baseCompactBottom + 210,
    34
  );

  const crossHints: SpatialCrossHintNode[] = hintMeta.map((hm, idx) => ({
    ...hm,
    w: HINT_W,
    h: HINT_H,
    full: {
      x: Math.round(tempFullBoxes[idx].x),
      y: Math.round(tempFullBoxes[idx].y),
      z: 0,
      scale: 1,
    },
    compact: {
      x: Math.round(tempCompactBoxes[idx].x),
      y: Math.round(tempCompactBoxes[idx].y),
      z: 0,
      scale: 0.88,
    },
  }));

  let minFX = hub.full.x;
  let minFY = hub.full.y;
  let maxFX = hub.full.x + HUB_W;
  let maxFY = hub.full.y + HUB_H;

  const includeFull = (x: number, y: number, w: number, h: number) => {
    if (x < minFX) minFX = x;
    if (y < minFY) minFY = y;
    if (x + w > maxFX) maxFX = x + w;
    if (y + h > maxFY) maxFY = y + h;
  };
  branches.forEach((b) => includeFull(b.full.x, b.full.y, b.w, b.h));
  pills.forEach((p) => includeFull(p.full.x, p.full.y, p.w, p.h));
  stacks.forEach((s) => includeFull(s.full.x, s.full.y, s.w, s.h));
  visuals.forEach((v) => includeFull(v.full.x, v.full.y, v.w, v.h));
  crossHints.forEach((h) => includeFull(h.full.x, h.full.y, h.w, h.h));

  let maxCX =
    visuals.length > 0
      ? compactVisualX + Math.ceil(VIS_W * compactScale) + 22
      : stacks.length > 0
        ? COMPACT_STACK_X + Math.ceil(STACK_W * 0.92) + 22
        : COMPACT_PILLS_X + PILL_W + 22;
  let maxCY = Math.max(curCompactY + 16, compactVisNextY + 12);
  crossHints.forEach((h) => {
    maxCX = Math.max(maxCX, h.compact.x + h.w * 0.9 + 14);
    maxCY = Math.max(maxCY, h.compact.y + h.h * 0.9 + 18);
  });

  return {
    hub,
    branches,
    pills,
    stacks,
    visuals,
    intraCausalThreads,
    crossHints,
    compactBounds: {
      width: Math.round(maxCX),
      height: Math.round(maxCY),
    },
    fullBounds: {
      minX: minFX,
      minY: minFY,
      maxX: maxFX,
      maxY: maxFY,
      width: Math.max(600, maxFX - minFX),
      height: Math.max(420, maxFY - minFY),
    },
  };
}

function buildSCurvePath(x1: number, y1: number, x2: number, y2: number): string {
  const dx = Math.abs(x2 - x1);
  const sign = x2 >= x1 ? 1 : -1;
  const ctrl = Math.max(36, dx * 0.48);
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + sign * ctrl).toFixed(1)} ${y1.toFixed(
    1
  )}, ${(x2 - sign * ctrl).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

/* ---------------------------------------------------------------------------
 * 3. Spatial Sub-Components (Persistent Memoized Nodes + Discrete Semantic LOD!)
 * --------------------------------------------------------------------------- */
const SpatialPillCard = memo(function SpatialPillCard({
  node,
  coords,
  lod,
  projectId,
  projectName,
  isHighlightedByVisual,
  isHovered,
  isDragging,
  targetRef,
  onHoverPill,
  onSelectCard,
  onJumpSession,
  onOpenAction,
  onNodePointerDown,
  shouldSuppressClick,
}: {
  node: SpatialPillNode;
  coords: SpatialCoords;
  lod: SemanticLod;
  projectId: string;
  projectName: string;
  isHighlightedByVisual: boolean;
  isHovered: boolean;
  isDragging: boolean;
  targetRef?: React.RefObject<HTMLDivElement | null>;
  onHoverPill: (pillId: string | null) => void;
  onSelectCard: (card: StructureCardItem) => void;
  onJumpSession?: (sessionId: string, coordinate?: number | null, anchorId?: string | null) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNodePointerDown: (nodeId: string, e: React.PointerEvent<HTMLElement>) => void;
  shouldSuppressClick: () => boolean;
}) {
  const handleMouseEnter = (e: React.MouseEvent<HTMLDivElement>) => {
    if (isDragging) return;
    onHoverPill(node.id);
    if (node.payload.kind === "file") {
      const c = node.payload.card;
      triggerUniversalPeek(
        {
          fileId: c.file_id,
          name: c.name,
          relPath: c.rel_path,
          absPath: c.abs_path,
          ext: c.ext,
          sizeBytes: c.size_bytes,
          mtimeIso: node.mtimeIso || c.mtime_iso,
          projectId,
          projectName,
          humanSummary: c.human_summary,
          oneLineAbstract: c.one_line_abstract,
          thumbUrl: node.thumbUrl || c.thumb_url,
          pageCount: c.page_count ?? c.slide_count ?? null,
          roleBadge: c.role_badge,
          deliverableRole: c.deliverable_role,
        },
        e.currentTarget
      );
    } else if (node.payload.kind === "suite") {
      const st = node.payload.suite;
      triggerUniversalPeek(
        {
          fileId: node.fileId,
          name: `${st.specimen_label}（共 ${st.total_count} 组同系数据）`,
          relPath: node.relPath,
          absPath: node.absPath,
          ext: node.ext,
          mtimeIso: node.mtimeIso,
          projectId,
          projectName,
          humanSummary: st.params_label,
          thumbUrl: node.thumbUrl,
        },
        e.currentTarget
      );
    }
  };

  const handleClick = () => {
    if (shouldSuppressClick()) return;
    dismissUniversalPeekImmediate();
    if (node.payload.kind === "file") {
      onSelectCard(node.payload.card);
    } else if (node.payload.kind === "suite") {
      if (node.absPath) {
        onOpenAction("default_app", { path: node.absPath });
      }
    } else if (node.payload.kind === "session") {
      const s = node.payload.session;
      const coord =
        s.source_coord?.value ?? s.step_index ?? s.rollout_ordinal ?? null;
      closeProjectStructure();
      onJumpSession?.(s.conversation_id, coord, s.anchor_id ?? s.id ?? null);
    }
  };

  const showAstBadge = Boolean(node.astLineBadge && (isHovered || isHighlightedByVisual || lod === "near"));

  return (
    <div
      ref={node.isTarget ? targetRef : undefined}
      role="button"
      tabIndex={0}
      data-dragging={isDragging ? "true" : undefined}
      onPointerDown={(e) => onNodePointerDown(node.id, e)}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={() => {
        onHoverPill(null);
        scheduleDismissUniversalPeek();
      }}
      onClick={handleClick}
      onKeyDown={(e) => {
        if (e.key === "Enter") handleClick();
      }}
      style={{
        left: `${Math.round(coords.x)}px`,
        top: `${Math.round(coords.y)}px`,
        width: `${node.w}px`,
        height: `${node.h}px`,
        transformOrigin: "0 0",
        transform: coords.scale !== 1 ? `scale(${coords.scale})` : undefined,
      }}
      className={`atlas-spatial-node absolute z-20 rounded-[10px] border px-2 py-1.5 flex items-center gap-2 cursor-grab active:cursor-grabbing select-none ${
        node.isTarget
          ? "atlas-target-beacon border-amber-400 bg-amber-500/15 text-[var(--atlas-ink)]"
          : isHighlightedByVisual
            ? "border-amber-400/85 bg-amber-500/10"
            : node.isSubmittedFinal
              ? "border-emerald-500/55 border-l-[3px] border-l-emerald-500 [.dark_&]:border-l-emerald-400 bg-[var(--atlas-surface)] hover:border-emerald-400"
              : node.isRecent7d
                ? "border-emerald-500/45 [.dark_&]:border-emerald-400/40 bg-[var(--atlas-surface)]/95 hover:border-emerald-500 [.dark_&]:hover:border-emerald-400"
                : "border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface)]/95 hover:border-[var(--atlas-accent)]"
      }`}
    >
      {node.payload.kind === "session" ? (
        <div className="w-8 h-8 rounded-[6px] bg-violet-500/15 border border-violet-400/35 flex items-center justify-center shrink-0 text-violet-600 [.dark_&]:text-violet-300">
          <Bot className="w-3.5 h-3.5" />
        </div>
      ) : node.payload.kind === "suite" ? (
        <div className="w-9 h-8 rounded-[6px] bg-teal-500/15 border border-teal-400/35 flex items-center justify-center shrink-0 text-teal-600 [.dark_&]:text-teal-300">
          <Activity className="w-3.5 h-3.5" />
        </div>
      ) : (
        <InlineFileThumb
          fileId={node.fileId}
          thumbUrl={node.thumbUrl}
          name={node.title}
          ext={node.ext}
          relPath={node.relPath}
          absPath={node.absPath}
          projectId={projectId}
          widthPx={44}
          heightPx={34}
          showExtBadge={false}
        />
      )}

      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1 leading-tight">
          {(node.isSubmittedFinal || (lod === "far" && node.isRecent7d)) && (
            <span
              className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
              title={node.isSubmittedFinal ? "已核定定稿 / 对话结论" : "近期更新"}
            />
          )}
          {node.payload.kind === "file" && Boolean(node.thumbUrl) && (
            <FileTypeGlyph
              name={node.title}
              ext={node.ext}
              relPath={node.relPath}
              size={13}
            />
          )}
          <span className="text-[11px] font-semibold text-[var(--atlas-ink)] truncate">
            {node.title}
          </span>
          {showAstBadge && (
            <span className="px-1 py-0 rounded font-mono text-[8.5px] bg-amber-500/15 text-amber-800 [.dark_&]:text-amber-300 border border-amber-500/35 shrink-0">
              {node.astLineBadge}
            </span>
          )}
        </div>
        {/* Furnas & Bederson Semantic Zoom LOD: hide micro-text sub-captions when zoomed out (lod === 'far')! */}
        {lod !== "far" && (
          <div className="mt-0.5 text-[10px] leading-tight text-[var(--atlas-ink-muted)] truncate">
            {lod === "near" && node.relPath ? node.relPath : node.summary}
          </div>
        )}
        {lod !== "far" && node.dateLabel && (
          <div
            title={node.mtimeIso ? `修改时间：${formatDateTime(node.mtimeIso)}` : undefined}
            className={`mt-0.5 flex items-center gap-1 text-[9.5px] font-mono tabular-nums leading-tight truncate ${
              node.isRecent7d
                ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                : "text-[var(--atlas-ink-muted)]"
            }`}
          >
            {node.isRecent7d && (
              <span
                className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                aria-hidden="true"
              />
            )}
            <span className="truncate">{node.dateLabel}</span>
            {node.subfolderLabel && (
              <span className="text-[var(--atlas-ink-muted)] font-sans font-normal truncate max-w-[74px] shrink-0">
                · {node.subfolderLabel}
              </span>
            )}
          </div>
        )}
      </div>

      {lod !== "far" && (node.absPath || node.fileId) && (
        <CopyPathButton
          absPath={node.absPath}
          relPath={node.relPath}
          fileId={node.fileId}
          fileName={node.title}
          projectId={projectId}
          explorerKind={node.payload.kind === "suite" && !node.fileId ? "explorer_dir" : "explorer_select"}
          iconOnly
          className="!w-6 !h-6 !p-0"
        />
      )}
    </div>
  );
});

/* Stacked Version Deck Badge (Curly Brace `}` is rendered live in Stage SVG so it never skews!) */
const CurlyStackClusterBadge = memo(function CurlyStackClusterBadge({
  stackNode,
  coords,
  lod,
  projectId,
  projectName,
  isDragging,
  isExpanded,
  onToggleExpand,
  onNodePointerDown,
  shouldSuppressClick,
}: {
  stackNode: SpatialStackBadgeNode;
  coords: SpatialCoords;
  lod: SemanticLod;
  projectId: string;
  projectName: string;
  isDragging: boolean;
  isExpanded: boolean;
  onToggleExpand: (stackNode: SpatialStackBadgeNode, anchorRect: ProjectStructureAnchorRect) => void;
  onNodePointerDown: (nodeId: string, e: React.PointerEvent<HTMLElement>) => void;
  shouldSuppressClick: () => boolean;
}) {
  const [zIdx, setZIdx] = useState(0);
  const zIdxRef = useRef(0);
  const [riffled, setRiffled] = useState(false);
  const elRef = useRef<HTMLDivElement>(null);
  const wheelAccumRef = useRef(0);
  const lastWheelTsRef = useRef(0);

  const cards = stackNode.topCards;
  const safeIdx = cards.length > 0 ? Math.max(0, Math.min(cards.length - 1, zIdx)) : 0;
  zIdxRef.current = safeIdx;
  const activeCard = cards[safeIdx] ?? null;

  const stepZ = useCallback(
    (delta: number) => {
      if (cards.length <= 1) return;
      const next = Math.max(0, Math.min(cards.length - 1, zIdxRef.current + delta));
      zIdxRef.current = next;
      setZIdx(next);
      const c = cards[next];
      if (c && elRef.current) {
        triggerUniversalPeek(
          {
            fileId: c.file_id,
            name: c.name,
            relPath: c.rel_path,
            absPath: c.abs_path,
            ext: c.ext,
            sizeBytes: c.size_bytes,
            mtimeIso: pickIsoFromRecord(c),
            projectId,
            projectName,
            humanSummary: c.human_summary,
            thumbUrl: c.thumb_url,
            pageCount: c.page_count ?? c.slide_count ?? null,
          },
          elRef.current,
          { immediate: true }
        );
      }
    },
    [cards, projectId, projectName]
  );

  useEffect(() => {
    const el = elRef.current;
    if (!el || cards.length <= 1) return;
    const onWheel = (e: WheelEvent) => {
      const overScrub = Boolean(
        (e.target as HTMLElement | null)?.closest("[data-deck-z-scrubber='true']")
      );
      if (!e.altKey && !overScrub) return;
      e.preventDefault();
      e.stopPropagation();

      const now = performance.now();
      const normDelta = e.deltaMode === 1 ? e.deltaY * 22 : e.deltaY;
      if (
        now - lastWheelTsRef.current > 260 ||
        (wheelAccumRef.current !== 0 && Math.sign(normDelta) !== Math.sign(wheelAccumRef.current))
      ) {
        wheelAccumRef.current = 0;
      }
      lastWheelTsRef.current = now;
      wheelAccumRef.current += normDelta;

      if (Math.abs(wheelAccumRef.current) >= WHEEL_HYSTERESIS_PX) {
        const dir = wheelAccumRef.current > 0 ? 1 : -1;
        wheelAccumRef.current = 0;
        stepZ(dir);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [cards.length, stepZ]);

  return (
    <div
      ref={elRef}
      data-dragging={isDragging ? "true" : undefined}
      onPointerDown={(e) => onNodePointerDown(stackNode.id, e)}
      style={{
        left: `${Math.round(coords.x)}px`,
        top: `${Math.round(coords.y)}px`,
        width: `${stackNode.w}px`,
        height: `${stackNode.h}px`,
        transformOrigin: "0 0",
        transform: coords.scale !== 1 ? `scale(${coords.scale})` : undefined,
      }}
      onMouseEnter={(e) => {
        if (isDragging) return;
        setRiffled(true);
        if (activeCard) {
          triggerUniversalPeek(
            {
              fileId: activeCard.file_id,
              name: activeCard.name,
              relPath: activeCard.rel_path,
              absPath: activeCard.abs_path,
              ext: activeCard.ext,
              sizeBytes: activeCard.size_bytes,
              mtimeIso: pickIsoFromRecord(activeCard),
              projectId,
              projectName,
              humanSummary: activeCard.human_summary,
              thumbUrl: activeCard.thumb_url,
              pageCount: activeCard.page_count ?? activeCard.slide_count ?? null,
            },
            e.currentTarget
          );
        }
      }}
      onMouseLeave={() => {
        setRiffled(false);
        scheduleDismissUniversalPeek();
      }}
      className="atlas-spatial-node absolute z-20 flex items-center select-none cursor-grab active:cursor-grabbing"
    >
      <div className="relative flex-1 h-full">
        <div
          aria-hidden="true"
          style={{
            transform: riffled
              ? "translate(-4px, 3px) rotate(-3.5deg)"
              : "translate(-2px, 2px) rotate(-1.8deg)",
          }}
          className="pointer-events-none absolute inset-0 rounded-[9px] border border-amber-400/25 bg-[var(--atlas-surface-elevated)] opacity-70 transition-transform duration-200"
        />
        <div
          aria-hidden="true"
          style={{
            transform: riffled
              ? "translate(4px, -2px) rotate(3.2deg)"
              : "translate(2px, -1px) rotate(1.6deg)",
          }}
          className="pointer-events-none absolute inset-0 rounded-[9px] border border-amber-400/35 bg-[var(--atlas-surface-elevated)] opacity-85 transition-transform duration-200"
        />

        <div
          role="button"
          tabIndex={0}
          data-stack-trigger-id={stackNode.id}
          aria-expanded={isExpanded}
          onClick={() => {
            if (shouldSuppressClick()) return;
            const rect = toRectSnapshot(elRef.current);
            if (rect) onToggleExpand(stackNode, rect);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              const rect = toRectSnapshot(elRef.current);
              if (rect) onToggleExpand(stackNode, rect);
            }
          }}
          className={`relative z-10 w-full h-full rounded-[9px] border bg-[var(--atlas-surface)] px-2.5 py-1.5 flex flex-col justify-center transition-colors ${
            isExpanded
              ? "border-[var(--atlas-accent)] ring-2 ring-[var(--atlas-accent)]/35"
              : "border-amber-500/45 [.dark_&]:border-amber-400/50 hover:border-amber-500 [.dark_&]:hover:border-amber-400"
          }`}
        >
          <div className="flex items-center justify-between gap-1 leading-tight">
            <span className="text-[10px] font-mono font-semibold text-amber-700 [.dark_&]:text-amber-300 truncate">
              {stackNode.versionLabel}
            </span>
            {lod !== "far" && cards.length > 1 && (
              <span
                data-deck-z-scrubber="true"
                onClick={(e) => e.stopPropagation()}
                title="滚轮或点击切换预览文件"
                className="inline-flex items-center gap-0.5 font-mono text-[9px] text-[var(--atlas-ink-muted)] shrink-0"
              >
                <button
                  type="button"
                  disabled={safeIdx <= 0}
                  onClick={() => stepZ(-1)}
                  className="hover:text-[var(--atlas-accent)] disabled:opacity-30"
                >
                  <ChevronLeft className="w-2.5 h-2.5" />
                </button>
                <span>
                  {safeIdx + 1}/{cards.length}
                </span>
                <button
                  type="button"
                  disabled={safeIdx >= cards.length - 1}
                  onClick={() => stepZ(1)}
                  className="hover:text-[var(--atlas-accent)] disabled:opacity-30"
                >
                  <ChevronRight className="w-2.5 h-2.5" />
                </button>
              </span>
            )}
          </div>
          {lod !== "far" && (
            <div className="mt-0.5 text-[9.5px] leading-tight font-mono text-[var(--atlas-ink-secondary)] truncate">
              {activeCard ? activeCard.name : stackNode.label}
            </div>
          )}
          {lod !== "far" && (stackNode.dateSpanLabel || stackNode.hasRecentInFolded) && (
            <div className="mt-0.5 flex items-center gap-1 text-[9px] leading-tight font-mono tabular-nums truncate">
              {stackNode.dateSpanLabel && (
                <span className="text-[var(--atlas-ink-muted)] truncate">
                  {stackNode.dateSpanLabel}
                </span>
              )}
              {stackNode.hasRecentInFolded && (
                <span className="inline-flex items-center gap-1 text-emerald-700 [.dark_&]:text-emerald-300 font-medium shrink-0">
                  {stackNode.dateSpanLabel ? "·" : null}
                  <span>含近期新增</span>
                </span>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

/* Scrollable Borderless-Feel Folded Stack File List Popover (Displays ALL returned folded_items) */
const FoldedStackListPopover = memo(function FoldedStackListPopover({
  stackNode,
  anchorRect,
  isDark,
  projectId,
  projectName,
  onSelectCard,
  onOpenVersionTab,
  onClose,
}: {
  stackNode: SpatialStackBadgeNode;
  anchorRect: ProjectStructureAnchorRect;
  isDark: boolean;
  projectId: string;
  projectName: string;
  onSelectCard: (card: StructureCardItem) => void;
  onOpenVersionTab: () => void;
  onClose: () => void;
}) {
  const [filterQuery, setFilterQuery] = useState("");
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setFilterQuery("");
  }, [stackNode.id]);

  useEffect(() => {
    const onDocMouseDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (
        target.closest(
          `[data-stack-trigger-id="${safeCssEscape(stackNode.id)}"], [data-universal-file-peek='true'], [data-paginated-document-modal='true'], [data-slide-deck-modal='true'], [data-media-lightbox-modal='true']`
        )
      ) {
        return;
      }
      onClose();
    };
    document.addEventListener("mousedown", onDocMouseDown);
    return () => document.removeEventListener("mousedown", onDocMouseDown);
  }, [stackNode.id, onClose]);

  const cards = stackNode.topCards;
  const trimmedQ = filterQuery.trim().toLowerCase();
  const filteredCards = useMemo(() => {
    if (!trimmedQ) return cards;
    return cards.filter((c) => {
      const hay = `${c.name} ${c.subfolder_label ?? ""} ${c.rel_path ?? ""} ${c.human_summary ?? ""}`.toLowerCase();
      return hay.includes(trimmedQ);
    });
  }, [cards, trimmedQ]);

  if (typeof document === "undefined") return null;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const margin = 14;
  const panelW = Math.min(420, vw - margin * 2);
  const maxPanelH = Math.min(480, vh - margin * 2);
  const estPanelH = Math.min(
    maxPanelH,
    62 + (cards.length > 8 ? 38 : 0) + Math.max(1, filteredCards.length) * 58
  );

  const spaceRight = vw - anchorRect.right - margin - 10;
  const rawLeft =
    spaceRight >= panelW
      ? anchorRect.right + 10
      : anchorRect.left - panelW - 10 >= margin
        ? anchorRect.left - panelW - 10
        : Math.max(margin, vw - panelW - margin);
  const left = Math.round(Math.max(margin, Math.min(vw - panelW - margin, rawLeft)));
  const top = Math.round(
    Math.max(margin, Math.min(vh - estPanelH - margin, anchorRect.top - 24))
  );

  return createPortal(
    <div
      ref={panelRef}
      data-folded-stack-popover="true"
      role="dialog"
      aria-label={`${stackNode.versionLabel} 文件列表`}
      style={{
        left: `${left}px`,
        top: `${top}px`,
        width: `${panelW}px`,
        maxHeight: `${maxPanelH}px`,
      }}
      className={`${
        isDark ? "dark" : ""
      } fixed z-[85] rounded-[13px] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] ring-1 ring-[var(--atlas-border-strong)]/70 shadow-[0_24px_64px_-16px_rgba(15,23,42,0.34)] [.dark_&]:shadow-[0_26px_68px_-14px_rgba(2,6,23,0.9)] flex flex-col overflow-hidden`}
    >
      <div className="shrink-0 px-3 py-2 border-b border-[var(--atlas-border)] flex items-center justify-between gap-2 bg-[var(--atlas-surface-elevated)]/65">
        <div className="min-w-0 flex items-center gap-2">
          <span className="text-xs font-semibold text-amber-700 [.dark_&]:text-amber-300 whitespace-nowrap shrink-0">
            {stackNode.versionLabel}
          </span>
          {stackNode.dateSpanLabel && (
            <span className="text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)] truncate">
              {stackNode.dateSpanLabel}
            </span>
          )}
          {cards.length > 0 && cards.length < stackNode.count && (
            <span className="text-[10px] text-[var(--atlas-ink-muted)] whitespace-nowrap shrink-0">
              · 已列 {cards.length} 项
            </span>
          )}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <IconActionBtn
            size="xs"
            tooltipSide="top"
            icon={<FolderOpen className="w-3.5 h-3.5" />}
            label="在完整文件清单中查看"
            onClick={() => {
              onClose();
              onOpenVersionTab();
            }}
          />
          <IconActionBtn
            size="xs"
            tooltipSide="top"
            icon={<X className="w-3.5 h-3.5" />}
            label="关闭列表"
            onClick={onClose}
          />
        </div>
      </div>

      {cards.length > 8 && (
        <div className="shrink-0 px-3 py-1.5 border-b border-[var(--atlas-border)]/70 flex items-center gap-1.5 bg-[var(--atlas-surface)]">
          <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] shrink-0" />
          <input
            type="text"
            value={filterQuery}
            onChange={(e) => setFilterQuery(e.target.value)}
            placeholder="筛选文件名或所在目录…"
            className="w-full bg-transparent text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none"
          />
          {filterQuery && (
            <button
              type="button"
              onClick={() => setFilterQuery("")}
              aria-label="清空筛选"
              className="text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
            >
              <X className="w-3 h-3" />
            </button>
          )}
        </div>
      )}

      <div className="flex-1 min-h-0 overflow-y-auto atlas-thin-scroll divide-y divide-[var(--atlas-border)]/50">
        {filteredCards.length === 0 ? (
          <div className="px-4 py-6 text-center text-xs text-[var(--atlas-ink-muted)]">
            {cards.length === 0 ? "暂无可预览的折叠文件" : "无匹配文件"}
          </div>
        ) : (
          filteredCards.map((c) => {
            const cIso = pickIsoFromRecord(c);
            const cDateLabel = formatDateWithRelative(cIso, {
              alwaysIncludeYear: true,
              dateYmd: c.date_ymd,
              daysAgo: c.days_ago,
            });
            const cIsRecent7d = isIsoRecentDays(cIso, 7, c.is_recent_7d, c.days_ago);
            const subfolder = resolveSubfolderLabel(c.subfolder_label, c.rel_path);
            const summary = formatHumanSummary({
              humanSummary: c.human_summary,
              oneLineAbstract: c.one_line_abstract,
              name: c.name,
              ext: c.ext,
              relPath: c.rel_path,
              deliverableRole: c.deliverable_role,
            });
            const thumb = resolveFileThumbUrl({
              thumbUrl: c.thumb_url,
              fileId: c.file_id,
              mediaId: c.media_id,
              ext: c.ext,
              name: c.name,
              width: 360,
            });

            return (
              <div
                key={`folded-row-${c.file_id}`}
                role="button"
                tabIndex={0}
                onMouseEnter={(e) => {
                  triggerUniversalPeek(
                    {
                      fileId: c.file_id,
                      name: c.name,
                      relPath: c.rel_path,
                      absPath: c.abs_path,
                      ext: c.ext,
                      sizeBytes: c.size_bytes,
                      mtimeIso: cIso,
                      projectId,
                      projectName,
                      humanSummary: summary,
                      thumbUrl: thumb || c.thumb_url,
                      pageCount: c.page_count ?? c.slide_count ?? null,
                      roleBadge: c.role_badge,
                      deliverableRole: c.deliverable_role,
                    },
                    e.currentTarget
                  );
                }}
                onMouseLeave={() => scheduleDismissUniversalPeek()}
                onClick={() => {
                  dismissUniversalPeekImmediate();
                  onSelectCard(c);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    dismissUniversalPeekImmediate();
                    onSelectCard(c);
                  }
                }}
                className="group/frow px-3 py-2 flex items-start gap-2 hover:bg-[var(--atlas-surface-elevated)]/80 transition-colors cursor-pointer"
              >
                <div className="mt-0.5 shrink-0">
                  <FileTypeGlyph
                    name={c.name}
                    ext={c.ext}
                    relPath={c.rel_path}
                    size={15}
                  />
                </div>

                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2 min-w-0">
                    <span className="text-[11.5px] font-medium text-[var(--atlas-ink)] group-hover/frow:text-[var(--atlas-accent)] truncate leading-snug">
                      {c.name}
                    </span>
                    {subfolder && (
                      <span
                        title={c.rel_path || subfolder}
                        className="text-[10px] text-[var(--atlas-ink-muted)] truncate max-w-[104px] shrink-0"
                      >
                        {subfolder}
                      </span>
                    )}
                  </div>

                  <div className="mt-0.5 flex items-center gap-1.5 min-w-0 text-[10px] leading-snug">
                    {cDateLabel && (
                      <span
                        title={cIso ? `修改时间：${formatDateTime(cIso)}` : undefined}
                        className={`inline-flex items-center gap-1 font-mono tabular-nums whitespace-nowrap shrink-0 ${
                          cIsRecent7d
                            ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                            : "text-[var(--atlas-ink-muted)]"
                        }`}
                      >
                        {cIsRecent7d && (
                          <span
                            className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                            aria-hidden="true"
                          />
                        )}
                        <span>{cDateLabel}</span>
                      </span>
                    )}
                    {summary && (
                      <span className="text-[var(--atlas-ink-muted)] truncate">
                        {cDateLabel ? `· ${summary}` : summary}
                      </span>
                    )}
                  </div>
                </div>

                <div
                  onClick={(e) => e.stopPropagation()}
                  className="shrink-0 flex items-center gap-0.5 pt-0.5"
                >
                  <CopyPathButton
                    absPath={c.abs_path}
                    relPath={c.rel_path}
                    fileId={c.file_id}
                    fileName={c.name}
                    projectId={projectId}
                    iconOnly
                    className="!w-6 !h-6 !p-0"
                  />
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>,
    document.body
  );
});

/* Freestanding Borderless High-Clarity Visual & Curve Stage Card (260px Stage, w=960 Crisp HiDPI WebP!) */
const FreestandingVisualStageCard = memo(function FreestandingVisualStageCard({
  vis,
  coords,
  lod,
  projectId,
  projectName,
  isHovered,
  isDragging,
  onHoverVisual,
  onOpenVisual,
  onCurateVisual,
  onNodePointerDown,
  shouldSuppressClick,
}: {
  vis: SpatialFreestandingVisualNode;
  coords: SpatialCoords;
  lod: SemanticLod;
  projectId: string;
  projectName: string;
  isHovered: boolean;
  isDragging: boolean;
  onHoverVisual: (visId: string | null) => void;
  onOpenVisual: (vis: SpatialFreestandingVisualNode) => void;
  onCurateVisual: (
    vis: SpatialFreestandingVisualNode,
    action: "confirm" | "hide" | "reject_noise"
  ) => void;
  onNodePointerDown: (nodeId: string, e: React.PointerEvent<HTMLElement>) => void;
  shouldSuppressClick: () => boolean;
}) {
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const imgRef = useRef<HTMLImageElement | null>(null);

  useEffect(() => {
    setFailed(false);
    const el = imgRef.current;
    if (el && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    } else {
      setLoaded(false);
    }
  }, [vis.thumbUrl480]);

  return (
    <div
      role="button"
      tabIndex={0}
      data-dragging={isDragging ? "true" : undefined}
      onPointerDown={(e) => onNodePointerDown(vis.id, e)}
      onMouseEnter={(e) => {
        if (isDragging) return;
        onHoverVisual(vis.id);
        triggerUniversalPeek(
          {
            fileId: vis.fileId,
            name: vis.title,
            relPath: vis.relPath,
            absPath: vis.absPath,
            ext: vis.ext,
            mtimeIso: vis.mtimeIso,
            projectId,
            projectName,
            humanSummary: vis.summary,
            thumbUrl: vis.thumbUrl480,
            pageCount: vis.pageCount ?? vis.card?.page_count ?? vis.card?.slide_count ?? null,
          },
          e.currentTarget
        );
      }}
      onMouseLeave={() => {
        onHoverVisual(null);
        scheduleDismissUniversalPeek();
      }}
      onClick={() => {
        if (shouldSuppressClick()) return;
        onOpenVisual(vis);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") onOpenVisual(vis);
      }}
      style={{
        left: `${Math.round(coords.x)}px`,
        top: `${Math.round(coords.y)}px`,
        width: `${vis.w}px`,
        transformOrigin: "0 0",
        transform: coords.scale !== 1 ? `scale(${coords.scale})` : undefined,
      }}
      className={`atlas-spatial-node group/fvc absolute z-25 rounded-[13px] overflow-hidden cursor-grab active:cursor-grabbing select-none ${
        vis.isTarget
          ? "ring-2 ring-amber-400 shadow-[0_20px_44px_-14px_rgba(245,158,11,0.45)]"
          : isHovered
            ? "ring-2 ring-amber-400/90 shadow-[0_22px_48px_-12px_rgba(15,23,42,0.42)]"
            : "ring-1 ring-[var(--atlas-border-strong)] shadow-[0_16px_36px_-16px_rgba(15,23,42,0.28)]"
      } bg-[var(--atlas-surface)]`}
    >
      <div
        onClick={(e) => {
          if (shouldSuppressClick()) {
            e.stopPropagation();
            return;
          }
          e.stopPropagation();
          if (e.shiftKey) {
            if (vis.absPath) {
              void atlasApi.openAction({ target_kind: "explorer_select", path: vis.absPath });
            }
            return;
          }
          if (e.ctrlKey || e.metaKey) {
            dispatchAtlasFolderJump({
              fileId: vis.fileId,
              mediaId: vis.mediaId,
              relPath: vis.relPath,
              absPath: vis.absPath,
              fileName: vis.title,
              projectId,
            });
            return;
          }
          onOpenVisual(vis);
        }}
        onContextMenu={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (vis.absPath) {
            void atlasApi.openAction({ target_kind: "explorer_select", path: vis.absPath });
          }
        }}
        className={`relative w-[260px] bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] flex items-center justify-center overflow-hidden ${
          !loaded && !failed ? "min-h-[112px]" : "min-h-[64px]"
        }`}
      >
        {!loaded && !failed && (
          <div className="absolute inset-0 animate-pulse bg-[var(--atlas-surface-elevated)]" />
        )}
        {!failed ? (
          <img
            ref={imgRef}
            src={vis.thumbUrl480}
            alt={vis.title}
            loading="lazy"
            decoding="async"
            draggable={false}
            onLoad={() => setLoaded(true)}
            onError={() => setFailed(true)}
            className={`block w-full h-auto max-h-[184px] object-contain bg-white transition-opacity duration-150 ${
              loaded ? "opacity-100" : "opacity-0"
            }`}
          />
        ) : (
          <div className="py-4">
            <InlineFileThumb
              fileId={vis.fileId}
              mediaId={vis.mediaId}
              relPath={vis.relPath}
              absPath={vis.absPath}
              projectId={projectId}
              name={vis.title}
              ext={vis.ext}
              widthPx={72}
              heightPx={52}
            />
          </div>
        )}

        {/* Hover-only AST Line Provenance Cue (Zero permanent edge/card pill clutter!) */}
        {isHovered && vis.sourceLine && (
          <span className="pointer-events-none absolute bottom-2 left-2 px-1.5 py-0.5 rounded text-[9px] font-mono font-semibold bg-slate-950/88 text-amber-300 border border-amber-400/40">
            AST L{vis.sourceLine} 输出
          </span>
        )}

        <div
          onClick={(e) => e.stopPropagation()}
          className="absolute top-1.5 right-1.5 opacity-0 group-hover/fvc:opacity-100 transition-opacity flex items-center gap-1"
        >
          {vis.fileId && (
            <>
              <IconActionBtn
                size="xs"
                icon={<CheckCircle2 className="w-3.5 h-3.5" />}
                label={vis.isUserConfirmed ? "取消已确认标记" : "核定为已确认关键结果"}
                onClick={() => onCurateVisual(vis, "confirm")}
                className={`!w-6 !h-6 !p-0 !bg-slate-950/85 !border-white/20 ${
                  vis.isUserConfirmed
                    ? "!text-emerald-400 hover:!border-emerald-400"
                    : "!text-slate-100 hover:!border-emerald-400 hover:!text-emerald-300"
                }`}
              />
              <IconActionBtn
                size="xs"
                icon={<EyeOff className="w-3.5 h-3.5" />}
                label="移出关键结果（保留文件）"
                onClick={() => onCurateVisual(vis, "hide")}
                className="!w-6 !h-6 !p-0 !bg-slate-950/85 !text-slate-100 !border-white/20 hover:!border-amber-400 hover:!text-amber-300"
              />
              <IconActionBtn
                size="xs"
                icon={<Trash2 className="w-3.5 h-3.5" />}
                label="标记为过程垃圾"
                onClick={() => onCurateVisual(vis, "reject_noise")}
                className="!w-6 !h-6 !p-0 !bg-slate-950/85 !text-slate-100 !border-white/20 hover:!border-rose-400 hover:!text-rose-300"
              />
            </>
          )}
          <IconActionBtn
            size="xs"
            icon={<ZoomIn className="w-3.5 h-3.5" />}
            label={vis.ext === ".html" || vis.ext === ".htm" ? "在浏览器打开交互网页" : "放大检视"}
            onClick={() => onOpenVisual(vis)}
            className="!w-6 !h-6 !p-0 !bg-slate-950/85 !text-slate-100 !border-white/20 hover:!border-amber-400 hover:!text-amber-300"
          />
          <CopyPathButton
            absPath={vis.absPath}
            relPath={vis.relPath}
            fileId={vis.fileId}
            mediaId={vis.mediaId}
            fileName={vis.title}
            projectId={projectId}
            showAtlasFolder={false}
            iconOnly
            className="!w-6 !h-6 !p-0 !bg-slate-950/85 !text-slate-100 !border-white/20"
          />
        </div>
      </div>

      <div className="min-h-[48px] px-2.5 py-1.5 bg-[var(--atlas-surface)] border-t border-[var(--atlas-border)] flex flex-col justify-center gap-1">
        <div className="flex items-center justify-between gap-1.5 min-w-0">
          <div className="flex items-center gap-1.5 min-w-0">
            <span
              className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                vis.isTarget
                  ? "bg-amber-500"
                  : vis.evidenceTier === "confirmed" || vis.isUserConfirmed || vis.isSubmittedFinal
                    ? "bg-emerald-500"
                    : vis.evidenceTier === "provenance_backed"
                      ? "bg-teal-500"
                      : "bg-slate-400"
              }`}
            />
            <span className="text-[11px] font-medium text-[var(--atlas-ink)] truncate leading-tight">
              {vis.title}
            </span>
          </div>
          {lod !== "far" && (
            <ExternalLink className="w-3 h-3 text-[var(--atlas-ink-muted)] group-hover/fvc:text-[var(--atlas-accent)] shrink-0" />
          )}
        </div>
        <div className="flex items-center justify-between gap-1.5 min-w-0">
          <div
            title={vis.mtimeIso ? `修改时间：${formatDateTime(vis.mtimeIso)}` : undefined}
            className={`flex items-center gap-1 min-w-0 text-[9.5px] font-mono tabular-nums leading-tight ${
              vis.isRecent7d
                ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                : "text-[var(--atlas-ink-muted)]"
            }`}
          >
            {vis.isRecent7d && vis.dateLabel && (
              <span
                className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                aria-hidden="true"
              />
            )}
            <span className="truncate">{vis.dateLabel || "—"}</span>
          </div>
          {(() => {
            const isConf =
              vis.evidenceTier === "confirmed" || vis.isUserConfirmed || vis.isSubmittedFinal;
            const isProv = !isConf && vis.evidenceTier === "provenance_backed";
            const shortBadge = vis.isTarget
              ? "当前定位"
              : isConf
                ? vis.evidenceBadge || (vis.isUserConfirmed ? "已确认" : "正式定稿")
                : isProv
                  ? vis.evidenceBadge || "报告引用"
                  : "待确认";
            const badgeCls = vis.isTarget
              ? "bg-amber-500/15 text-amber-800 [.dark_&]:text-amber-300"
              : isConf
                ? "bg-emerald-500/15 text-emerald-700 [.dark_&]:text-emerald-300"
                : isProv
                  ? "bg-teal-500/14 text-teal-700 [.dark_&]:text-teal-300"
                  : "bg-slate-500/12 text-[var(--atlas-ink-muted)]";
            return (
              <span
                title={vis.evidenceReasonZh || vis.decisionNote || vis.summary}
                className={`px-1.5 py-0.5 rounded-full text-[9.5px] font-medium whitespace-nowrap shrink-0 leading-none ${badgeCls}`}
              >
                {shortBadge}
              </span>
            );
          })()}
        </div>
      </div>
    </div>
  );
});

/* Spatial Cross-Project Hint Node (Crisp Zero-Blur 2D Positioning + Freehand Drag!) */
const Organic3DCrossHintNode = memo(function Organic3DCrossHintNode({
  hint,
  coords,
  lod,
  isHovered,
  isDragging,
  onHoverHint,
  onPivotProject,
  onNodePointerDown,
  shouldSuppressClick,
}: {
  hint: SpatialCrossHintNode;
  coords: SpatialCoords;
  lod: SemanticLod;
  isHovered: boolean;
  isDragging: boolean;
  onHoverHint: (id: string | null) => void;
  onPivotProject: (peerId: string, peerName: string) => void;
  onNodePointerDown: (nodeId: string, e: React.PointerEvent<HTMLElement>) => void;
  shouldSuppressClick: () => boolean;
}) {
  const { link, isAuto, color, sourceLine } = hint;
  const peerGeo = getProjectGeometry({
    id: link.peer_project_id,
    name: link.peer_project_name,
  });
  const topEvidence = link.evidence_items?.[0] ?? null;

  return (
    <div
      role="button"
      tabIndex={0}
      data-dragging={isDragging ? "true" : undefined}
      onPointerDown={(e) => onNodePointerDown(hint.id, e)}
      onMouseEnter={(e) => {
        if (isDragging) return;
        onHoverHint(hint.id);
        if (topEvidence && (topEvidence.file_id || topEvidence.thumb_url)) {
          triggerUniversalPeek(
            {
              fileId: topEvidence.file_id,
              name: topEvidence.title,
              absPath: topEvidence.abs_path,
              relPath: topEvidence.rel_path,
              projectId: link.peer_project_id,
              projectName: link.peer_short_label || link.peer_project_name,
              humanSummary:
                topEvidence.human_summary ||
                `跨课题共享证据（${link.relation_label}）→ ${
                  link.peer_short_label || link.peer_project_name
                }`,
              thumbUrl: topEvidence.thumb_url,
            },
            e.currentTarget
          );
        }
      }}
      onMouseLeave={() => {
        onHoverHint(null);
        scheduleDismissUniversalPeek();
      }}
      onClick={() => {
        if (shouldSuppressClick()) return;
        onPivotProject(
          link.peer_project_id,
          link.peer_short_label || link.peer_project_name
        );
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          onPivotProject(
            link.peer_project_id,
            link.peer_short_label || link.peer_project_name
          );
        }
      }}
      style={{
        left: `${Math.round(coords.x)}px`,
        top: `${Math.round(coords.y)}px`,
        width: `${hint.w}px`,
        height: `${hint.h}px`,
        transformOrigin: "0 0",
        transform: coords.scale !== 1 ? `scale(${coords.scale})` : undefined,
        opacity: isHovered ? 1 : 0.92,
      }}
      className={`atlas-spatial-node absolute ${
        isHovered
          ? "z-40 shadow-lg ring-1 ring-[var(--atlas-accent)]/50"
          : "z-10 shadow-md"
      } rounded-[12px] border-[1.5px] border-dashed px-2.5 py-2 cursor-grab active:cursor-grabbing select-none bg-[var(--atlas-surface)]/95 text-[var(--atlas-ink)] ${
        isAuto ? "border-teal-500/65" : "border-violet-500/65"
      }`}
    >
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <ProjectShapeIcon
            shape={peerGeo.shape}
            color={color}
            fill={isAuto ? "rgba(14,165,164,0.16)" : "rgba(139,92,246,0.16)"}
            size={13}
          />
          <span className="text-[11px] font-semibold text-[var(--atlas-ink)] truncate">
            {link.peer_short_label || link.peer_project_name}
          </span>
        </div>
        <ArrowRight
          className={`w-3 h-3 shrink-0 transition-transform ${
            isHovered ? "translate-x-0.5" : ""
          } ${isAuto ? "text-teal-700 [.dark_&]:text-cyan-300" : "text-violet-700 [.dark_&]:text-violet-300"}`}
        />
      </div>

      {lod !== "far" && (
        <div className="mt-1 flex items-center justify-between gap-1 text-[10px]">
          <span
            className={
              isAuto
                ? "text-teal-700 [.dark_&]:text-cyan-200/90 truncate"
                : "text-violet-700 [.dark_&]:text-violet-200/90 truncate"
            }
          >
            ⇢ {link.relation_label}
          </span>
          {sourceLine ? (
            <span className="font-mono text-[9px] text-amber-700 [.dark_&]:text-amber-300 shrink-0">
              L{sourceLine}
            </span>
          ) : null}
        </div>
      )}
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 4. Main Portal Component (<ProjectStructurePopover />)
 * --------------------------------------------------------------------------- */
export interface ProjectStructurePopoverProps {
  theme: ThemeMode;
  onOpenProject: (
    projectId: string,
    opts?: {
      initialTab?: "canonical" | "raw_data" | "drafts" | "media" | "versions" | "links";
      highlightFileId?: string | null;
    }
  ) => void;
  onOpenSlides: (fileId: string, slideNo?: number, title?: string) => void;
  onOpenMediaLightbox?: (media: MediaAssetRecord) => void;
  onJumpSession?: (sessionId: string, coordinate?: number | null, anchorId?: string | null) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}

const SPATIAL_OFFSETS_STORAGE_KEY = "atlas_spatial_node_offsets_v1";
const WORKSPACE_MODE_STORAGE_KEY = "atlas_project_workspace_mode_v1";

type ProjectWorkspaceMode = "entries" | "timeline" | "canvas";

function readSavedWorkspaceMode(): ProjectWorkspaceMode {
  if (typeof window === "undefined") return "entries";
  try {
    const raw = window.localStorage.getItem(WORKSPACE_MODE_STORAGE_KEY);
    if (raw === "entries" || raw === "timeline" || raw === "canvas") return raw;
  } catch {
    // Ignore storage access errors
  }
  return "entries";
}

function writeSavedWorkspaceMode(mode: ProjectWorkspaceMode): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(WORKSPACE_MODE_STORAGE_KEY, mode);
  } catch {
    // Ignore storage quota errors
  }
}

type NodeOffsetMap = Record<string, { dx: number; dy: number }>;

function readScopedNodeOffsets(scopeKey: string): NodeOffsetMap {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(SPATIAL_OFFSETS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, NodeOffsetMap>;
    const entry = parsed?.[scopeKey];
    return entry && typeof entry === "object" ? entry : {};
  } catch {
    return {};
  }
}

function writeScopedNodeOffsets(scopeKey: string, offsets: NodeOffsetMap): void {
  if (typeof window === "undefined") return;
  try {
    const raw = window.localStorage.getItem(SPATIAL_OFFSETS_STORAGE_KEY);
    const parsed: Record<string, NodeOffsetMap> = raw ? JSON.parse(raw) : {};
    if (Object.keys(offsets).length === 0) {
      delete parsed[scopeKey];
    } else {
      parsed[scopeKey] = offsets;
    }
    const keys = Object.keys(parsed);
    if (keys.length > 48) {
      for (const oldKey of keys.slice(0, keys.length - 48)) {
        delete parsed[oldKey];
      }
    }
    window.localStorage.setItem(SPATIAL_OFFSETS_STORAGE_KEY, JSON.stringify(parsed));
  } catch {
    // Ignore storage quota issues
  }
}

export function ProjectStructurePopover({
  theme,
  onOpenProject,
  onOpenSlides,
  onOpenMediaLightbox,
  onJumpSession,
  onOpenAction,
}: ProjectStructurePopoverProps) {
  const snap = useSyncExternalStore(
    subscribeStructureStore,
    getStructureStoreSnapshot,
    () => CLOSED_STRUCTURE_STATE
  );

  const boardRef = useRef<HTMLDivElement>(null);
  const stageViewportRef = useRef<HTMLDivElement>(null);
  const targetCardRef = useRef<HTMLDivElement>(null);
  const [viewportDims, setViewportDims] = useState({ width: 820, height: 540 });
  const [hoveredVisualId, setHoveredVisualId] = useState<string | null>(null);
  const [hoveredPillId, setHoveredPillId] = useState<string | null>(null);
  const [hoveredHintId, setHoveredHintId] = useState<string | null>(null);
  const [recentStripOpen, setRecentStripOpen] = useState(true);
  const [workspaceMode, setWorkspaceMode] = useState<ProjectWorkspaceMode>(() =>
    readSavedWorkspaceMode()
  );
  const [liveEntries, setLiveEntries] = useState<ProjectEntryRecord[] | null>(null);
  const [liveTimeline, setLiveTimeline] = useState<Array<
    ActivityTimelineBucket | ActivityTimelineItem
  > | null>(null);
  const [entriesLoading, setEntriesLoading] = useState(false);
  const [focusedEntryId, setFocusedEntryId] = useState<string | null>(null);
  const [copyingAiPrompt, setCopyingAiPrompt] = useState(false);
  const [copiedAiPrompt, setCopiedAiPrompt] = useState(false);
  const [openStackState, setOpenStackState] = useState<{
    stackId: string;
    anchorRect: ProjectStructureAnchorRect;
  } | null>(null);

  const selectWorkspaceMode = useCallback((nextMode: ProjectWorkspaceMode) => {
    setWorkspaceMode(nextMode);
    writeSavedWorkspaceMode(nextMode);
    setOpenStackState(null);
    dismissUniversalPeekImmediate();
  }, []);

  useEffect(() => {
    setRecentStripOpen(true);
    setOpenStackState(null);
    setFocusedEntryId(null);
    setCopiedAiPrompt(false);
  }, [snap.projectId, snap.open, snap.fullscreen]);

  useEffect(() => {
    if (!snap.open) return;
    if (snap.targetFileId) {
      setWorkspaceMode("canvas");
    } else {
      setWorkspaceMode(readSavedWorkspaceMode());
    }
  }, [snap.open, snap.projectId, snap.targetFileId]);

  useEffect(() => {
    const pid = snap.data?.project_id || snap.projectId;
    if (!snap.open || !pid) {
      setLiveEntries(null);
      setLiveTimeline(null);
      setEntriesLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setEntriesLoading(true);
    atlasApi
      .getProjectEntries(pid, { include_archived: true }, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setLiveEntries(Array.isArray(res.entries) ? res.entries : []);
        if (Array.isArray(res.activity_timeline)) {
          setLiveTimeline(res.activity_timeline);
        }
      })
      .catch(() => {
        // Fallback smoothly to entries embedded in /structure
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setEntriesLoading(false);
      });
    return () => ctrl.abort();
  }, [snap.open, snap.projectId, snap.data?.project_id]);

  const [cam, setCam] = useState({ x: 24, y: 18, k: 0.9 });
  const camRef = useRef(cam);
  camRef.current = cam;
  const compactFitKRef = useRef(1);
  const [isPanning, setIsPanning] = useState(false);
  const panStartRef = useRef<{ startX: number; startY: number; origX: number; origY: number } | null>(
    null
  );

  const layoutScopeKey = `${snap.data?.project_id || snap.projectId || "unknown"}::${
    snap.fullscreen ? "full" : "compact"
  }`;
  const [manualOffsets, setManualOffsets] = useState<NodeOffsetMap>({});
  const manualOffsetsRef = useRef<NodeOffsetMap>(manualOffsets);
  manualOffsetsRef.current = manualOffsets;
  const [draggingNodeId, setDraggingNodeId] = useState<string | null>(null);
  const suppressClickUntilRef = useRef<number>(0);
  const nodeDragRef = useRef<{
    nodeId: string;
    scopeKey: string;
    startClientX: number;
    startClientY: number;
    origDx: number;
    origDy: number;
    scaleFactor: number;
    moved: boolean;
  } | null>(null);

  useEffect(() => {
    if (!snap.open) {
      panStartRef.current = null;
      nodeDragRef.current = null;
      setIsPanning(false);
      setDraggingNodeId(null);
      setHoveredVisualId(null);
      setHoveredPillId(null);
      setHoveredHintId(null);
      return;
    }
    setManualOffsets(readScopedNodeOffsets(layoutScopeKey));
  }, [snap.open, layoutScopeKey]);

  useEffect(() => {
    if (!snap.fullscreen) {
      panStartRef.current = null;
      setIsPanning(false);
    }
  }, [snap.fullscreen]);

  useEffect(() => {
    const onWinPointerMove = (e: PointerEvent) => {
      const drag = nodeDragRef.current;
      if (!drag) return;
      const rawDx = e.clientX - drag.startClientX;
      const rawDy = e.clientY - drag.startClientY;
      if (!drag.moved) {
        if (Math.hypot(rawDx, rawDy) < 5) return;
        drag.moved = true;
        dismissUniversalPeekImmediate();
        setDraggingNodeId(drag.nodeId);
      }
      const nextDx = Math.round(drag.origDx + rawDx / Math.max(0.25, drag.scaleFactor));
      const nextDy = Math.round(drag.origDy + rawDy / Math.max(0.25, drag.scaleFactor));
      setManualOffsets((prev) => ({
        ...prev,
        [drag.nodeId]: { dx: nextDx, dy: nextDy },
      }));
    };

    const finishDrag = () => {
      const drag = nodeDragRef.current;
      if (!drag) return;
      nodeDragRef.current = null;
      if (drag.moved) {
        suppressClickUntilRef.current = performance.now() + 180;
        writeScopedNodeOffsets(drag.scopeKey, manualOffsetsRef.current);
      }
      setDraggingNodeId(null);
    };

    window.addEventListener("pointermove", onWinPointerMove);
    window.addEventListener("pointerup", finishDrag);
    window.addEventListener("pointercancel", finishDrag);
    return () => {
      window.removeEventListener("pointermove", onWinPointerMove);
      window.removeEventListener("pointerup", finishDrag);
      window.removeEventListener("pointercancel", finishDrag);
    };
  }, []);

  const handleNodePointerDown = useCallback(
    (nodeId: string, e: React.PointerEvent<HTMLElement>) => {
      if (e.button !== 0) return;
      const target = e.target as HTMLElement | null;
      const innerInteractive = target?.closest(
        "button, a, input, textarea, [data-deck-z-scrubber='true']"
      );
      if (innerInteractive && innerInteractive !== e.currentTarget) return;
      e.stopPropagation();
      const cur = manualOffsetsRef.current[nodeId] ?? { dx: 0, dy: 0 };
      const scaleFactor = snap.fullscreen ? camRef.current.k : compactFitKRef.current;
      nodeDragRef.current = {
        nodeId,
        scopeKey: layoutScopeKey,
        startClientX: e.clientX,
        startClientY: e.clientY,
        origDx: cur.dx,
        origDy: cur.dy,
        scaleFactor,
        moved: false,
      };
    },
    [snap.fullscreen, layoutScopeKey]
  );

  const shouldSuppressClick = useCallback(
    () => performance.now() < suppressClickUntilRef.current,
    []
  );

  const resetManualOffsets = useCallback(() => {
    setManualOffsets({});
    writeScopedNodeOffsets(layoutScopeKey, {});
  }, [layoutScopeKey]);

  const getLiveCoords = useCallback(
    (nodeId: string, base: SpatialCoords): SpatialCoords => {
      const off = manualOffsets[nodeId];
      if (!off) return base;
      return {
        ...base,
        x: base.x + off.dx,
        y: base.y + off.dy,
      };
    },
    [manualOffsets]
  );

  // Register ProjectStructurePopover slice with Full-Fidelity UI State History
  useEffect(() => {
    interface SavedStructureSlice {
      open: boolean;
      mode: "cursor" | "spotlight-lateral";
      fullscreen: boolean;
      pinned: boolean;
      clientX: number;
      clientY: number;
      anchorRect: ProjectStructureAnchorRect | null;
      projectId: string | null;
      spotlightCardProjectId: string | null;
      targetFileId: string | null;
      fallbackTitle: string | null;
      cam: { x: number; y: number; k: number };
    }
    return registerUiStateProvider<SavedStructureSlice>("projectStructure", {
      capture: () => ({
        open: structureState.open,
        mode: structureState.mode,
        fullscreen: structureState.fullscreen,
        pinned: structureState.pinned,
        clientX: structureState.clientX,
        clientY: structureState.clientY,
        anchorRect: structureState.anchorRect,
        projectId: structureState.projectId,
        spotlightCardProjectId: structureState.spotlightCardProjectId,
        targetFileId: structureState.targetFileId,
        fallbackTitle: structureState.fallbackTitle,
        cam: { ...camRef.current },
      }),
      restore: (saved) => {
        if (!saved || !saved.open || (!saved.projectId && !saved.targetFileId)) {
          closeProjectStructure();
          return;
        }
        summonProjectStructure({
          projectId: saved.projectId,
          targetFileId: saved.targetFileId,
          clientX: saved.clientX,
          clientY: saved.clientY,
          fallbackTitle: saved.fallbackTitle,
          mode: saved.mode,
          anchorRect: saved.anchorRect,
          fullscreen: saved.fullscreen,
        });
        if (saved.pinned !== structureState.pinned) {
          structureState = { ...structureState, pinned: saved.pinned };
          emitStructureStore();
        }
        if (saved.cam) {
          window.requestAnimationFrame(() => setCam(saved.cam));
        }
      },
      describeLocation: () => {
        if (!structureState.open) return null;
        const lbl =
          structureState.data?.short_label ||
          structureState.data?.project_name ||
          structureState.fallbackTitle ||
          structureState.projectId;
        return lbl ? `项目结构：${lbl}` : "项目结构";
      },
    });
  }, []);

  useEffect(() => {
    const handler = (ev: Event) => {
      const custom = ev as CustomEvent<ProjectStructureSummonPayload>;
      if (custom.detail) {
        summonProjectStructure(custom.detail);
      }
    };
    window.addEventListener("atlas:summon-project-structure", handler);
    return () => window.removeEventListener("atlas:summon-project-structure", handler);
  }, []);

  const topology = useMemo(() => {
    if (!snap.data) return null;
    return buildSpatialTopology(snap.data, snap.targetFileId);
  }, [snap.data, snap.targetFileId]);

  useLayoutEffect(() => {
    const el = stageViewportRef.current;
    if (!el || !snap.open) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      if (r.width > 80 && r.height > 80) {
        setViewportDims((prev) =>
          Math.abs(prev.width - r.width) < 2 && Math.abs(prev.height - r.height) < 2
            ? prev
            : { width: r.width, height: r.height }
        );
      }
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [snap.open, snap.fullscreen, snap.mode, workspaceMode]);

  const computeAutoFitCam = useCallback(
    (vpW: number, vpH: number, topo: SpatialTopologyGraph) => {
      const pad = 34;
      const fb = topo.fullBounds;
      const safeFbW = Number.isFinite(fb.width) && fb.width > 1 ? fb.width : 1;
      const safeFbH = Number.isFinite(fb.height) && fb.height > 1 ? fb.height : 1;
      const safeMinX = Number.isFinite(fb.minX) ? fb.minX : 0;
      const safeMinY = Number.isFinite(fb.minY) ? fb.minY : 0;
      const availW = Math.max(320, vpW - pad * 2);
      const availH = Math.max(240, vpH - pad * 2);
      const k = Math.max(
        0.54,
        Math.min(1.06, Math.min(availW / safeFbW, availH / safeFbH))
      );
      const x = Math.round((vpW - safeFbW * k) * 0.5 - safeMinX * k);
      const y = Math.round((vpH - safeFbH * k) * 0.5 - safeMinY * k);
      return {
        x: Number.isFinite(x) ? x : 24,
        y: Number.isFinite(y) ? y : 18,
        k: Number.isFinite(k) && k > 0 ? k : 0.9,
      };
    },
    []
  );

  useEffect(() => {
    if (!snap.open || !snap.fullscreen || !topology || workspaceMode !== "canvas") return;
    const vpW = window.innerWidth - 24;
    const hasRecent = Boolean(
      snap.data?.recent_activity?.latest_items?.some(
        (it) =>
          it.is_recent_7d ||
          (typeof it.days_ago === "number" && it.days_ago <= 14) ||
          isIsoRecentDays(it.mtime_iso, 14)
      )
    );
    const vpH = Math.max(320, window.innerHeight - 24 - 56 - (hasRecent ? 38 : 0));
    setCam(computeAutoFitCam(vpW, vpH, topology));
  }, [
    snap.open,
    snap.fullscreen,
    snap.projectId,
    snap.data?.recent_activity,
    topology,
    workspaceMode,
    computeAutoFitCam,
  ]);

  // R14: Center initial cursor-mode viewport directly on target highlighted node when targetFileId is provided!
  useEffect(() => {
    if (!snap.open || snap.fullscreen || !snap.targetFileId || !topology) return;
    const vp = stageViewportRef.current;
    if (!vp) return;
    const targetNode =
      topology.pills.find((p) => p.isTarget) ??
      topology.visuals.find((v) => v.isTarget) ??
      null;
    if (!targetNode) return;
    const fitK = Math.min(
      1,
      Math.max(0.62, (vp.clientWidth - 20) / Math.max(1, topology.compactBounds.width))
    );
    const targetCenterY = (targetNode.compact.y + targetNode.h * 0.5) * fitK;
    const desiredScrollTop = Math.max(0, targetCenterY - vp.clientHeight * 0.5);
    vp.scrollTo({ top: desiredScrollTop, behavior: "auto" });
  }, [snap.open, snap.fullscreen, snap.targetFileId, topology]);

  useEffect(() => {
    const vp = stageViewportRef.current;
    if (!vp || !snap.open || !snap.fullscreen || workspaceMode !== "canvas") return;
    const onWheel = (e: WheelEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest("[data-deck-z-scrubber='true']") || e.altKey) return;
      e.preventDefault();
      const rect = vp.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const factor = e.deltaY < 0 ? 1.11 : 0.9;
      setCam((prev) => {
        const safePrevK = Number.isFinite(prev.k) && prev.k > 0 ? prev.k : 1;
        const nextK = Math.max(0.45, Math.min(1.95, safePrevK * factor));
        const ratio = nextK / safePrevK;
        return {
          k: nextK,
          x: mx - (mx - prev.x) * ratio,
          y: my - (my - prev.y) * ratio,
        };
      });
    };
    vp.addEventListener("wheel", onWheel, { passive: false });
    return () => vp.removeEventListener("wheel", onWheel);
  }, [snap.open, snap.fullscreen, workspaceMode]);

  useEffect(() => {
    if (!snap.open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      const inInput =
        t instanceof HTMLInputElement ||
        t instanceof HTMLTextAreaElement ||
        Boolean(t?.isContentEditable);

      const hasHigherOverlay = Boolean(
        document.querySelector(
          "[data-paginated-document-modal='true'], [data-page-quote-sketch-overlay='true'], [data-slide-deck-modal='true'], [data-media-lightbox-modal='true']"
        )
      );
      if (hasHigherOverlay) return;

      if ((e.key === "f" || e.key === "F") && !e.ctrlKey && !e.metaKey && !e.altKey && !inInput) {
        e.preventDefault();
        toggleFullscreenProjectStructure();
        return;
      }
      if (e.key === "Escape") {
        if (openStackState !== null) {
          setOpenStackState(null);
          return;
        }
        closeProjectStructure();
      }
    };
    const onMouseDown = (e: MouseEvent) => {
      if (snap.fullscreen) return;
      if (snap.mode === "cursor" && snap.pinned) return;
      if (nodeDragRef.current || panStartRef.current) return;
      const target = e.target as HTMLElement | null;
      if (!target) return;
      if (boardRef.current?.contains(target)) return;
      if (
        target.closest(
          "[data-folded-stack-popover='true'], [data-universal-file-peek='true'], [data-paginated-document-modal='true'], [data-page-quote-sketch-overlay='true'], [data-slide-deck-modal='true'], [data-media-lightbox-modal='true']"
        )
      ) {
        return;
      }
      if (
        snap.mode === "spotlight-lateral" &&
        snap.spotlightCardProjectId &&
        target.closest(
          `[data-project-spotlight-card="${safeCssEscape(snap.spotlightCardProjectId)}"]`
        )
      ) {
        return;
      }
      closeProjectStructure();
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [snap.open, snap.fullscreen, snap.mode, snap.pinned, snap.spotlightCardProjectId, openStackState]);

  const handleOpenCard = useCallback(
    async (card: StructureCardItem, projId: string) => {
      dismissUniversalPeekImmediate();
      const ext = extractNormalizedExt(card.ext || card.name);

      if (ext === ".pptx" || card.preview_kind === "pptx") {
        if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
        onOpenSlides(card.file_id, 1, card.name);
        return;
      }

      if ((ext === ".html" || ext === ".htm" || card.preview_kind === "interactive_html") && card.abs_path) {
        onOpenAction("default_app", { path: card.abs_path });
        return;
      }

      if (
        onOpenMediaLightbox &&
        card.media_id
      ) {
        try {
          const media = await atlasApi.getMediaById(card.media_id);
          if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
          onOpenMediaLightbox(media);
          return;
        } catch {
          // Fall through to universal high-res lightbox modal
        }
      }

      if (
        card.file_id &&
        (isVisualPreviewableExt(ext) ||
          [".pdf", ".docx", ".doc", ".rtf", ".odt", ".xlsx", ".xls", ".md", ".txt", ".py", ".m"].includes(
            ext
          ))
      ) {
        dispatchOpenPaginatedPreview({
          fileId: card.file_id,
          name: card.name,
          relPath: card.rel_path,
          absPath: card.abs_path,
          ext: card.ext,
          projectId: projId,
          projectName: snap.data?.project_name || snap.fallbackTitle || null,
          initialPage: 1,
        });
        return;
      }

      if (card.abs_path) {
        onOpenAction("default_app", { path: card.abs_path });
        return;
      }
      if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
      onOpenProject(projId, {
        initialTab: "canonical",
        highlightFileId: card.file_id,
      });
    },
    [snap.pinned, snap.fullscreen, snap.data?.project_name, snap.fallbackTitle, onOpenSlides, onOpenMediaLightbox, onOpenAction, onOpenProject]
  );

  const handleOpenVisualNode = useCallback(
    (vis: SpatialFreestandingVisualNode, projId: string) => {
      const vExt = extractNormalizedExt(vis.ext || vis.relPath || vis.title);
      if ((vExt === ".html" || vExt === ".htm") && (vis.absPath || vis.card?.abs_path)) {
        dismissUniversalPeekImmediate();
        onOpenAction("default_app", { path: vis.absPath || vis.card?.abs_path || undefined });
        return;
      }
      if (vis.card) {
        void handleOpenCard(vis.card, projId);
        return;
      }
      dismissUniversalPeekImmediate();
      if (vExt === ".pptx" && vis.fileId) {
        onOpenSlides(vis.fileId, 1, vis.title);
        return;
      }
      if (vis.fileId || vis.relPath || vis.absPath) {
        dispatchOpenPaginatedPreview({
          fileId: vis.fileId,
          name: vis.title,
          relPath: vis.relPath,
          absPath: vis.absPath,
          ext: vExt || ".png",
          projectId: projId,
          projectName: snap.data?.project_name || snap.fallbackTitle || null,
          initialPage: 1,
        });
        return;
      }
      if (vis.absPath) {
        onOpenAction("default_app", { path: vis.absPath });
      }
    },
    [handleOpenCard, onOpenSlides, onOpenAction, snap.data?.project_name, snap.fallbackTitle]
  );

  const handleCurateVisualNode = useCallback(
    async (
      vis: SpatialFreestandingVisualNode,
      action: "confirm" | "hide" | "reject_noise"
    ) => {
      if (!vis.fileId) return;
      dismissUniversalPeekImmediate();
      try {
        if (action === "hide") {
          await atlasApi.postFileDecision(vis.fileId, {
            adoption_state: "hidden_from_kr",
            note: "从关键结果移出",
          });
        } else if (action === "reject_noise") {
          await atlasApi.postFileDecision(vis.fileId, {
            review_state: "rejected",
            adoption_state: "rejected_noise",
            note: "标记为过程垃圾",
          });
        } else if (vis.isUserConfirmed) {
          await atlasApi.postFileDecision(vis.fileId, { reset: true });
        } else {
          await atlasApi.postFileDecision(vis.fileId, {
            review_state: "verified",
            adoption_state: "adopted",
            note: "已确认关键成果",
          });
        }
        refreshActiveProjectStructure();
      } catch {
        // Ignore transient network error
      }
    },
    []
  );

  // ALL React hooks MUST execute unconditionally BEFORE any early return (fixes React #310!)
  const pillMap = useMemo(
    () => new Map((topology?.pills ?? []).map((p) => [p.id, p])),
    [topology]
  );
  const pillIdByFileId = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of topology?.pills ?? []) {
      if (p.fileId && !m.has(p.fileId)) m.set(p.fileId, p.id);
      for (const mfid of p.memberFileIds) {
        if (!m.has(mfid)) m.set(mfid, p.id);
      }
    }
    return m;
  }, [topology]);
  const branchMap = useMemo(
    () => new Map((topology?.branches ?? []).map((b) => [b.id, b])),
    [topology]
  );
  const activeVisualSourcePillId = useMemo(() => {
    if (!hoveredVisualId || !topology) return null;
    return topology.visuals.find((v) => v.id === hoveredVisualId)?.sourcePillId ?? null;
  }, [hoveredVisualId, topology]);

  const cardByFileId = useMemo(() => {
    const map = new Map<string, StructureCardItem>();
    const d = snap.data;
    if (!d) return map;
    for (const b of d.branches ?? []) {
      for (const c of [...(b.primary_items ?? []), ...(b.face_up_cards ?? []), ...(b.folded_items ?? [])]) {
        if (c.file_id && !map.has(c.file_id)) map.set(c.file_id, c);
      }
      for (const st of b.card_stacks ?? []) {
        for (const c of [...(st.folded_items ?? []), ...(st.top_cards ?? [])]) {
          if (c.file_id && !map.has(c.file_id)) map.set(c.file_id, c);
        }
      }
    }
    for (const kr of d.key_results ?? []) {
      if (kr.file_id && !map.has(kr.file_id)) {
        map.set(kr.file_id, {
          file_id: kr.file_id,
          name: kr.name,
          rel_path: kr.rel_path,
          abs_path: kr.abs_path,
          ext: kr.ext,
          size_bytes: kr.size_bytes,
          mtime_iso: pickIsoFromRecord(kr),
          human_summary: kr.human_summary,
          thumb_url: kr.thumb_url,
          preview_kind: kr.preview_kind,
          page_count: kr.page_count ?? kr.slide_count ?? null,
          slide_count: kr.slide_count ?? null,
          media_id: kr.media_id,
          role_badge: kr.role_badge,
          deliverable_role: kr.deliverable_role,
        });
      }
    }
    return map;
  }, [snap.data]);

  const projectLastActivityIso = useMemo(() => {
    const d = snap.data;
    if (!d) return null;
    if (d.last_activity_at && d.last_activity_at.trim()) return d.last_activity_at.trim();
    const isos: Array<string | null | undefined> = [];
    for (const item of d.recent_activity?.latest_items ?? []) {
      isos.push(item.mtime_iso);
    }
    for (const b of d.branches ?? []) {
      isos.push(b.latest_mtime_iso);
      for (const c of [...(b.primary_items ?? []), ...(b.face_up_cards ?? [])]) {
        isos.push(pickIsoFromRecord(c));
      }
    }
    for (const kr of d.key_results ?? []) isos.push(pickIsoFromRecord(kr));
    for (const ks of d.key_sessions ?? []) isos.push(pickIsoFromRecord(ks));
    return collectMinMaxIso(isos).latest;
  }, [snap.data]);

  const recentActivitySummary = useMemo(() => {
    const d = snap.data;
    if (!d) {
      return { items: [] as StructureRecentActivityItem[], totalCount: 0 };
    }
    const ra = d.recent_activity;
    const isWithin14d = (item: StructureRecentActivityItem): boolean => {
      if (item.is_recent_7d) return true;
      if (typeof item.days_ago === "number" && Number.isFinite(item.days_ago)) {
        return item.days_ago <= 14 && item.days_ago >= -1;
      }
      return isIsoRecentDays(item.mtime_iso, 14);
    };

    const rawList: StructureRecentActivityItem[] = [];
    if (ra && Array.isArray(ra.latest_items) && ra.latest_items.length > 0) {
      for (const it of ra.latest_items) {
        if (isWithin14d(it)) rawList.push(it);
      }
    } else if (!ra) {
      // Graceful fallback when endpoint omits recent_activity
      for (const b of d.branches ?? []) {
        const bLbl = (b.branch_label || b.label || "").replace(/^#\s*/, "");
        const bCards =
          b.primary_items && b.primary_items.length > 0 ? b.primary_items : b.face_up_cards ?? [];
        for (const c of bCards) {
          const cIso = pickIsoFromRecord(c);
          if (isIsoRecentDays(cIso, 14, c.is_recent_7d, c.days_ago)) {
            rawList.push({
              id: c.file_id,
              kind: "file",
              title: c.name,
              rel_path: c.rel_path,
              abs_path: c.abs_path,
              branch_key: b.branch_id || b.id,
              branch_label: bLbl,
              mtime_iso: cIso,
              date_ymd: c.date_ymd,
              days_ago: c.days_ago,
              is_recent_7d: isIsoRecentDays(cIso, 7, c.is_recent_7d, c.days_ago),
              ext: c.ext,
              summary: c.human_summary,
              thumb_url: c.thumb_url,
              file_id: c.file_id,
            });
          }
        }
      }
      rawList.sort((a, b) => (b.mtime_iso || "").localeCompare(a.mtime_iso || ""));
    }

    const deduped: StructureRecentActivityItem[] = [];
    const seenKeys = new Set<string>();
    for (const it of rawList) {
      const k =
        it.kind === "session"
          ? `sess::${it.session_id || it.id}::${it.title.trim().slice(0, 48).toLowerCase()}`
          : `file::${it.title.trim().toLowerCase()}`;
      if (seenKeys.has(k)) continue;
      seenKeys.add(k);
      deduped.push(it);
      if (deduped.length >= 5) break;
    }

    const backendCount = (ra?.recent_file_count ?? 0) + (ra?.recent_session_count ?? 0);
    const totalCount =
      deduped.length > 0 ? Math.max(deduped.length, backendCount) : 0;
    return { items: deduped, totalCount };
  }, [snap.data]);

  const handleClickRecentItem = useCallback(
    (item: StructureRecentActivityItem, activeProjId: string) => {
      dismissUniversalPeekImmediate();
      if (item.kind === "session") {
        const sid = item.session_id || item.id;
        if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
        onJumpSession?.(sid, null, null);
        return;
      }
      const fid = item.file_id || item.id;
      const existing = fid ? cardByFileId.get(fid) : undefined;
      const card: StructureCardItem = existing ?? {
        file_id: fid,
        name: item.title,
        rel_path: item.rel_path ?? null,
        abs_path: item.abs_path ?? null,
        ext: item.ext ?? extractNormalizedExt(item.title),
        mtime_iso: item.mtime_iso ?? null,
        human_summary: item.summary ?? null,
        thumb_url: item.thumb_url ?? null,
      };
      void handleOpenCard(card, item.project_id || activeProjId);
    },
    [cardByFileId, handleOpenCard, onJumpSession, snap.pinned, snap.fullscreen]
  );

  const effectiveEntries = useMemo<ProjectEntryRecord[]>(() => {
    if (liveEntries !== null) return liveEntries;
    if (Array.isArray(snap.data?.entries)) return snap.data.entries;
    return [];
  }, [liveEntries, snap.data?.entries]);

  const effectiveTimeline = useMemo<
    Array<ActivityTimelineBucket | ActivityTimelineItem> | undefined
  >(() => {
    if (liveTimeline !== null) return liveTimeline;
    return snap.data?.activity_timeline;
  }, [liveTimeline, snap.data?.activity_timeline]);

  const activeEntriesCount = useMemo(
    () => effectiveEntries.filter((e) => !e.is_archived).length,
    [effectiveEntries]
  );

  const handleRefreshEntriesAndStructure = useCallback(async () => {
    const pid = snap.data?.project_id || snap.projectId;
    if (!pid) return;
    try {
      const res = await atlasApi.getProjectEntries(pid, { include_archived: true });
      setLiveEntries(Array.isArray(res.entries) ? res.entries : []);
      if (Array.isArray(res.activity_timeline)) {
        setLiveTimeline(res.activity_timeline);
      }
    } catch {
      // Ignore transient error; still refresh structure below
    }
    structureCache.clear();
    atlasApi
      .getProjectStructure(pid, snap.targetFileId)
      .then((nextStruct) => {
        structureCache.set(`${pid}::${snap.targetFileId ?? ""}`, nextStruct);
        if (structureState.open && (structureState.projectId === pid || structureState.data?.project_id === pid)) {
          structureState = {
            ...structureState,
            data: nextStruct,
          };
          emitStructureStore();
        }
      })
      .catch(() => {
        // Ignore transient background refresh failure
      });
  }, [snap.data?.project_id, snap.projectId, snap.targetFileId]);

  const handleCopyAiCuratePrompt = useCallback(async () => {
    const pid = snap.data?.project_id || snap.projectId;
    const pName = snap.data?.project_name || snap.fallbackTitle || pid || "当前项目";
    if (!pid || copyingAiPrompt) return;
    setCopyingAiPrompt(true);
    try {
      let promptText = "";
      try {
        const res = await atlasApi.getProjectEntriesAgentPrompt(pid);
        promptText = (res.prompt || res.prompt_zh || res.prompt_en || "").trim();
      } catch {
        // Graceful fallback when endpoint is unavailable
      }
      if (!promptText) {
        const lines = effectiveEntries
          .filter((e) => !e.is_archived)
          .slice(0, 24)
          .map(
            (e) =>
              `- ${e.title} (id=${e.id}, files=${e.primary_count ?? e.primary_files?.length ?? 0})`
          );
        promptText = [
          `请帮我整理项目「${pName}」(project_id=${pid}) 的项目条目：`,
          `1. 先运行 atlas-ctl entries-list ${pid} 查看当前所有条目、新增文件与折叠的旧版/过程文件。`,
          `2. 合并重复或同主题的条目（严格保留已人工编辑或置顶的标题与备注），为未整理的条目补充清晰标题与一句话简介。`,
          `3. 使用 atlas-ctl entries-upsert / entries-merge 写入整理结果。`,
          lines.length > 0 ? `\n当前条目列表：\n${lines.join("\n")}` : "",
        ]
          .filter(Boolean)
          .join("\n");
      }
      const ok = await copyToClipboard(promptText);
      if (ok) {
        setCopiedAiPrompt(true);
        window.setTimeout(() => setCopiedAiPrompt(false), 2000);
      }
    } finally {
      setCopyingAiPrompt(false);
    }
  }, [snap.data?.project_id, snap.data?.project_name, snap.projectId, snap.fallbackTitle, copyingAiPrompt, effectiveEntries]);

  if (!snap.open || typeof document === "undefined") return null;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const margin = 14;
  const isSpotlight = snap.mode === "spotlight-lateral";
  const isFull = snap.fullscreen;
  const anchor = snap.anchorRect;

  // Furnas & Bederson (1995) Discrete Semantic Zoom LOD
  const lod: SemanticLod = !isFull ? "mid" : cam.k < 0.72 ? "far" : cam.k > 1.25 ? "near" : "mid";

  let unfoldDir: "ltr" | "rtl" = "ltr";
  let compactW: number;
  let compactH: number;
  let compactLeft: number;
  let compactTop: number;

  const showRecentStrip = recentActivitySummary.items.length > 0;
  const showHeaderRecentStrip = showRecentStrip && workspaceMode !== "timeline";
  const recentStripExtraH = showHeaderRecentStrip ? (recentStripOpen ? 38 : 30) : 0;

  const naturalCompactH =
    workspaceMode !== "canvas"
      ? 640
      : topology
        ? Math.min(680, Math.max(420, topology.compactBounds.height + 92 + recentStripExtraH))
        : 480;

  if (isSpotlight && anchor) {
    const cardCenterX = anchor.left + anchor.width * 0.5;
    const cardCenterY = anchor.top + anchor.height * 0.5;
    unfoldDir = cardCenterX < vw * 0.56 ? "ltr" : "rtl";
    compactH = Math.min(naturalCompactH, vh - margin * 2);

    if (unfoldDir === "ltr") {
      const spaceRight = vw - (anchor.right + 16) - margin;
      if (spaceRight >= 640) {
        compactW = Math.min(900, spaceRight);
        compactLeft = anchor.right + 16;
      } else {
        compactW = Math.min(840, vw - margin * 2);
        compactLeft = Math.max(
          margin,
          Math.min(anchor.right + 16, Math.max(anchor.left + 280, vw - compactW - margin))
        );
      }
    } else {
      const spaceLeft = anchor.left - 16 - margin;
      if (spaceLeft >= 580) {
        compactW = Math.min(900, spaceLeft);
        compactLeft = anchor.left - 16 - compactW;
      } else {
        compactW = Math.min(820, vw - margin * 2);
        compactLeft = Math.max(margin, anchor.left - 16 - compactW);
      }
    }
    compactTop = Math.max(
      margin,
      Math.min(vh - compactH - margin, cardCenterY - compactH * 0.4)
    );
  } else {
    compactW = Math.min(830, vw - margin * 2);
    compactH = Math.min(560, naturalCompactH, vh - margin * 2);
    const preferRight = snap.clientX + 16 + compactW <= vw - margin;
    unfoldDir = preferRight ? "ltr" : "rtl";
    const rawLeft = preferRight
      ? snap.clientX + 14
      : snap.clientX - compactW - 14 >= margin
        ? snap.clientX - compactW - 14
        : Math.max(margin, snap.clientX - compactW * 0.5);
    compactLeft = Math.max(margin, Math.min(vw - compactW - margin, rawLeft));
    compactTop = Math.max(
      margin,
      Math.min(vh - compactH - margin, snap.clientY - Math.min(130, compactH * 0.3))
    );
  }

  const targetLeft = isFull ? 12 : Math.round(compactLeft);
  const targetTop = isFull ? 12 : Math.round(compactTop);
  const targetW = isFull ? vw - 24 : Math.round(compactW);
  const targetH = isFull ? vh - 24 : Math.round(compactH);

  const isDark =
    theme === "dark" || document.documentElement.classList.contains("dark");
  const hollowPortFill = isDark ? "#080d15" : "#ffffff";
  const projName =
    snap.data?.project_name || snap.fallbackTitle || snap.projectId || "项目内部结构";
  const shortProjLabel = snap.data?.short_label || projName;
  const projId = snap.data?.project_id || snap.projectId || "";
  const geo = getProjectGeometry({
    id: projId,
    name: projName,
    isUmbrella: snap.data?.is_umbrella,
  });
  const locator = snap.data?.target_locator ?? null;
  const headerUpdatedLabel = formatDateWithRelative(projectLastActivityIso, {
    alwaysIncludeYear: true,
  });
  const isProjectRecent7d = isIsoRecentDays(projectLastActivityIso, 7);
  const visibleRecentChips = recentActivitySummary.items.slice(0, isFull ? 5 : 4);

  const umbilicalSvg = (() => {
    if (isFull || !isSpotlight || !anchor) return null;
    const startX =
      unfoldDir === "ltr"
        ? Math.min(compactLeft, anchor.right)
        : Math.max(compactLeft + compactW, anchor.left);
    const startY = anchor.top + anchor.height * 0.5;
    const endX = unfoldDir === "ltr" ? compactLeft + 2 : compactLeft + compactW - 2;
    const endY = Math.max(compactTop + 28, Math.min(compactTop + compactH - 28, startY));
    const midX = (startX + endX) * 0.5;
    return (
      <svg
        className="pointer-events-none fixed inset-0 z-[66]"
        width={vw}
        height={vh}
        aria-hidden="true"
      >
        <path
          d={`M ${startX} ${startY} C ${midX} ${startY}, ${midX} ${endY}, ${endX} ${endY}`}
          fill="none"
          stroke="var(--atlas-accent)"
          strokeWidth="2.4"
          strokeLinecap="round"
        />
        <circle cx={startX} cy={startY} r="4" fill="var(--atlas-accent)" />
        <circle cx={endX} cy={endY} r="4" fill="var(--atlas-accent)" />
      </svg>
    );
  })();

  const compactFitK =
    !isFull && topology
      ? Math.min(1, Math.max(0.62, (viewportDims.width - 20) / Math.max(1, topology.compactBounds.width)))
      : 1;
  compactFitKRef.current = compactFitK;
  const hasManualOffsets = Object.keys(manualOffsets).length > 0;

  const handleStagePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!isFull || e.button !== 0) return;
    const target = e.target as HTMLElement | null;
    if (target?.closest("button, [role='button'], a")) return;
    e.preventDefault();
    try {
      (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId);
    } catch {
      // Ignore InvalidStateError on synthetic/cancelled pointers
    }
    setIsPanning(true);
    panStartRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      origX: camRef.current.x,
      origY: camRef.current.y,
    };
  };

  const handleStagePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const start = panStartRef.current;
    if (!isPanning || !start) return;
    const nextX = start.origX + (e.clientX - start.startX);
    const nextY = start.origY + (e.clientY - start.startY);
    if (!Number.isFinite(nextX) || !Number.isFinite(nextY)) return;
    setCam((prev) => ({
      ...prev,
      x: nextX,
      y: nextY,
    }));
  };

  const handleStagePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const hadPan = isPanning || panStartRef.current !== null;
    panStartRef.current = null;
    if (!hadPan) return;
    try {
      (e.currentTarget as HTMLDivElement).releasePointerCapture(e.pointerId);
    } catch {
      // Ignore
    }
    setIsPanning(false);
  };

  return createPortal(
    <>
      {(isSpotlight || isFull) && (
        <div
          onClick={(e) => {
            if (e.target !== e.currentTarget) return;
            closeProjectStructure();
          }}
          className="fixed inset-0 z-[60] bg-slate-950/42 backdrop-blur-[4px] transition-opacity duration-200"
        />
      )}

      {umbilicalSvg}

      <div
        ref={boardRef}
        data-project-structure-popover="true"
        data-lod={lod}
        data-theme={isDark ? "dark" : "light"}
        role="dialog"
        aria-label="项目空间生产链与跨课题关联画布"
        style={{
          left: `${targetLeft}px`,
          top: `${targetTop}px`,
          width: `${targetW}px`,
          height: `${targetH}px`,
          transition:
            "left 440ms cubic-bezier(0.22, 1, 0.36, 1), top 440ms cubic-bezier(0.22, 1, 0.36, 1), width 440ms cubic-bezier(0.22, 1, 0.36, 1), height 440ms cubic-bezier(0.22, 1, 0.36, 1)",
          boxShadow: isDark
            ? "0 32px 84px -14px rgba(2, 6, 23, 0.92), 0 0 0 1px rgba(56, 189, 248, 0.30)"
            : "0 30px 76px -14px rgba(15, 23, 42, 0.30), 0 0 0 1px rgba(14, 165, 164, 0.28)",
        }}
        className={`fixed z-[80] rounded-[16px] flex flex-col overflow-hidden ${
          isDark ? "dark atlas-spatial-dot-matrix text-slate-100" : "atlas-spatial-dot-matrix-light"
        }`}
      >
        {/* Top Window Bar */}
        <div
          onDoubleClick={(e) => {
            if ((e.target as HTMLElement | null)?.closest("button")) return;
            toggleFullscreenProjectStructure();
          }}
          className="shrink-0 px-3.5 py-2 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)]/85 backdrop-blur-md flex flex-wrap items-center justify-between gap-2 select-none"
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex items-center gap-1.5 mr-1 shrink-0">
              <button
                type="button"
                onClick={() => closeProjectStructure()}
                title="关闭 (Esc)"
                aria-label="关闭画布"
                className="group/tl w-3.5 h-3.5 rounded-full bg-[#ff5f57] border border-black/15 flex items-center justify-center text-black/75 hover:brightness-105"
              >
                <X className="w-2.5 h-2.5 opacity-0 group-hover/tl:opacity-100" />
              </button>
              {!isSpotlight && !isFull && (
                <button
                  type="button"
                  onClick={() => togglePinProjectStructure()}
                  title={snap.pinned ? "取消固定" : "固定侧窗"}
                  aria-label="固定侧窗"
                  className={`group/tl w-3.5 h-3.5 rounded-full bg-[#febc2e] border border-black/15 flex items-center justify-center text-black/75 ${
                    snap.pinned ? "ring-2 ring-amber-400/70" : ""
                  }`}
                >
                  <Pin className="w-2 h-2 opacity-0 group-hover/tl:opacity-100" />
                </button>
              )}
              <button
                type="button"
                onClick={() => toggleFullscreenProjectStructure()}
                title={isFull ? "收回紧凑侧窗 [F]" : "macOS 丝滑铺满空间画布 [F]"}
                aria-label="切换满屏空间画布"
                className="group/tl w-3.5 h-3.5 rounded-full bg-[#28c840] border border-black/15 flex items-center justify-center text-black/80 hover:brightness-110"
              >
                {isFull ? (
                  <Minimize2 className="w-2 h-2 opacity-0 group-hover/tl:opacity-100" />
                ) : (
                  <Maximize2 className="w-2 h-2 opacity-0 group-hover/tl:opacity-100" />
                )}
              </button>
            </div>

            <div className="w-6 h-6 rounded-md bg-[var(--atlas-accent-soft)] border border-[var(--atlas-accent)]/35 flex items-center justify-center shrink-0">
              <ProjectShapeIcon shape={geo.shape} size={14} />
            </div>

            <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate max-w-[200px] sm:max-w-[260px]">
              {projName}
            </span>

            {headerUpdatedLabel && (
              <span
                title={
                  projectLastActivityIso
                    ? `最近更新：${formatDateTime(projectLastActivityIso)}`
                    : undefined
                }
                className={`inline-flex items-center gap-1.5 text-[11px] font-mono tabular-nums whitespace-nowrap shrink-0 ${
                  isProjectRecent7d
                    ? "text-emerald-700 [.dark_&]:text-emerald-300"
                    : "text-[var(--atlas-ink-muted)]"
                }`}
              >
                {isProjectRecent7d ? (
                  <span
                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                    aria-hidden="true"
                  />
                ) : (
                  <Clock className="w-3 h-3 opacity-70 shrink-0" aria-hidden="true" />
                )}
                <span>最近更新 {headerUpdatedLabel}</span>
              </span>
            )}
          </div>

          {/* 3-Mode Workspace Segmented Switch */}
          <div
            role="tablist"
            aria-label="项目视图切换"
            className="inline-flex items-center rounded-[8px] p-0.5 border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] shrink-0"
          >
            {(
              [
                {
                  id: "entries",
                  label:
                    activeEntriesCount > 0 ? `项目条目 (${activeEntriesCount})` : "项目条目",
                },
                { id: "timeline", label: "时间线" },
                { id: "canvas", label: "关系画布" },
              ] as Array<{ id: ProjectWorkspaceMode; label: string }>
            ).map((m) => {
              const active = workspaceMode === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => selectWorkspaceMode(m.id)}
                  className={`px-2.5 py-1 rounded-[6px] text-[11px] font-medium whitespace-nowrap transition-colors ${
                    active
                      ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] shadow-2xs"
                      : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                  }`}
                >
                  {m.label}
                </button>
              );
            })}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {projId && (
              <button
                type="button"
                disabled={copyingAiPrompt}
                onClick={() => void handleCopyAiCuratePrompt()}
                title="复制当前项目条目上下文给 AI 协助整理"
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-[7px] border text-[11px] font-medium whitespace-nowrap transition-colors ${
                  copiedAiPrompt
                    ? "border-emerald-500/45 bg-emerald-500/12 text-emerald-700 [.dark_&]:text-emerald-300"
                    : "border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)]"
                }`}
              >
                {copiedAiPrompt ? (
                  <Check className="w-3 h-3 shrink-0" />
                ) : (
                  <Sparkles className="w-3 h-3 shrink-0" />
                )}
                <span>{copiedAiPrompt ? "已复制给 AI" : "复制给 AI 整理"}</span>
              </button>
            )}

            {workspaceMode === "canvas" && hasManualOffsets && (
              <IconActionBtn
                tooltipSide="bottom"
                icon={<RefreshCw className="w-3.5 h-3.5" />}
                label="重置节点排布"
                onClick={resetManualOffsets}
              />
            )}

            <IconActionBtn
              tone="accent"
              tooltipSide="bottom"
              icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
              label="手绘批注并引用此画布问 AI"
              onClick={() =>
                summonPageQuoteSketch({
                  surface: isFull ? "spatial_canvas_fullscreen" : "spatial_canvas_popover",
                  surface_label_zh: isFull
                    ? `满屏空间画布：${projName}`
                    : `项目结构侧窗：${projName}`,
                  project_id: projId || null,
                  project_name: projName || null,
                  file_id: locator?.file_id ?? snap.targetFileId ?? null,
                  file_name: locator?.name ?? null,
                  file_abs_path: locator?.abs_path ?? null,
                  file_rel_path: locator?.rel_path ?? null,
                  ui_component_path: "frontend/src/components/ProjectStructurePopover.tsx",
                })
              }
            />

            <IconActionBtn
              tone="verified"
              tooltipSide="bottom"
              active={isFull}
              icon={
                isFull ? (
                  <Minimize2 className="w-3.5 h-3.5" />
                ) : (
                  <Maximize2 className="w-3.5 h-3.5" />
                )
              }
              label={isFull ? "收回侧窗 (F)" : "铺满空间画布 (F)"}
              onClick={() => toggleFullscreenProjectStructure()}
            />

            {projId && (
              <IconActionBtn
                tone="accent"
                tooltipSide="bottom"
                icon={<FolderOpen className="w-3.5 h-3.5" />}
                label="完整文件清单"
                onClick={() => {
                  const targetFid = snap.targetFileId;
                  closeProjectStructure();
                  onOpenProject(projId, {
                    initialTab: "canonical",
                    highlightFileId: targetFid,
                  });
                }}
              />
            )}

            <UsageHelpPopover
              items={[
                "顶部可切换「项目条目」「时间线」「关系画布」三种视图",
                "在「项目条目」中可置顶、确认、改名、写备注或合并条目",
                "点击「复制给 AI 整理」可将当前条目清单发给 AI 协助归纳",
                "按 F 键或双击顶栏切换满屏视图",
                "在「关系画布」中可拖拽调整卡片位置，满屏下滚轮缩放画布",
              ]}
            />
          </div>
        </div>

        {showHeaderRecentStrip && (
          <div
            data-recent-activity-strip="true"
            className="shrink-0 px-3.5 py-1.5 border-b border-emerald-500/20 bg-emerald-500/[0.06] [.dark_&]:bg-emerald-500/[0.08] flex items-center gap-2 select-none"
          >
            <button
              type="button"
              onClick={() => setRecentStripOpen((v) => !v)}
              aria-expanded={recentStripOpen}
              title={recentStripOpen ? "收起近期更新" : "展开近期更新"}
              className="inline-flex items-center gap-1 text-[11px] font-semibold text-emerald-800 [.dark_&]:text-emerald-300 hover:opacity-80 whitespace-nowrap shrink-0"
            >
              <span
                className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                aria-hidden="true"
              />
              <span>
                {workspaceMode === "entries" ? "近期变动" : "近期更新"} ({recentActivitySummary.totalCount})
              </span>
              {recentStripOpen ? (
                <ChevronDown className="w-3 h-3 shrink-0" />
              ) : (
                <ChevronRight className="w-3 h-3 shrink-0" />
              )}
            </button>

            {recentStripOpen ? (
              <div className="min-w-0 flex-1 flex items-center gap-1.5 overflow-x-auto atlas-thin-scroll py-0.5">
                {visibleRecentChips.map((item) => {
                  const chipDate = formatDateWithRelative(item.mtime_iso, {
                    dateYmd: item.date_ymd,
                    daysAgo: item.days_ago,
                  });
                  const rawBranchHint =
                    snap.data?.is_umbrella && item.project_label
                      ? item.project_label
                      : item.branch_label || "";
                  const branchHint = rawBranchHint.replace(/^#\s*/, "").trim();
                  const fid = item.file_id || (item.kind === "file" ? item.id : null);
                  const matchedCard = fid ? cardByFileId.get(fid) : undefined;
                  const matchedPillId = fid ? pillIdByFileId.get(fid) ?? null : null;

                  return (
                    <button
                      key={`recent-chip-${item.kind}-${item.id}`}
                      type="button"
                      title={`${item.title}${chipDate ? ` · ${chipDate}` : ""}${
                        branchHint ? ` · ${branchHint}` : ""
                      }`}
                      onMouseEnter={(e) => {
                        if (matchedPillId) setHoveredPillId(matchedPillId);
                        if (item.kind === "file" && (fid || item.rel_path || item.abs_path)) {
                          triggerUniversalPeek(
                            {
                              fileId: fid,
                              name: item.title,
                              relPath: item.rel_path ?? matchedCard?.rel_path ?? null,
                              absPath: item.abs_path ?? matchedCard?.abs_path ?? null,
                              ext: item.ext ?? matchedCard?.ext ?? extractNormalizedExt(item.title),
                              sizeBytes: matchedCard?.size_bytes ?? null,
                              mtimeIso: item.mtime_iso ?? matchedCard?.mtime_iso ?? null,
                              projectId: item.project_id || projId,
                              projectName: item.project_label || projName,
                              humanSummary: item.summary ?? matchedCard?.human_summary ?? null,
                              thumbUrl: item.thumb_url ?? matchedCard?.thumb_url ?? null,
                              pageCount: matchedCard?.page_count ?? matchedCard?.slide_count ?? null,
                            },
                            e.currentTarget
                          );
                        }
                      }}
                      onMouseLeave={() => {
                        if (matchedPillId) setHoveredPillId(null);
                        if (item.kind === "file") scheduleDismissUniversalPeek();
                      }}
                      onClick={() => handleClickRecentItem(item, projId)}
                      className="inline-flex items-center gap-1.5 max-w-[310px] px-2 py-0.5 rounded-[7px] border border-emerald-500/25 [.dark_&]:border-emerald-400/25 bg-[var(--atlas-surface)] hover:border-emerald-500/75 [.dark_&]:hover:border-emerald-400/75 text-[10.5px] transition-colors shrink-0"
                    >
                      {item.kind === "session" ? (
                        <Bot className="w-3 h-3 text-violet-600 [.dark_&]:text-violet-300 shrink-0" />
                      ) : (
                        <FileTypeGlyph
                          name={item.title}
                          ext={item.ext}
                          relPath={item.rel_path}
                          size={12}
                        />
                      )}
                      <span className="font-medium text-[var(--atlas-ink)] truncate max-w-[138px]">
                        {item.title}
                      </span>
                      {chipDate && (
                        <span className="font-mono text-[9.5px] tabular-nums text-emerald-700 [.dark_&]:text-emerald-300 whitespace-nowrap shrink-0">
                          · {chipDate}
                        </span>
                      )}
                      {branchHint && (
                        <span className="text-[9.5px] text-[var(--atlas-ink-muted)] truncate max-w-[76px] shrink-0">
                          · {branchHint}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            ) : (
              (() => {
                const newest = visibleRecentChips[0];
                if (!newest) return null;
                const dLbl = formatDateWithRelative(newest.mtime_iso, {
                  dateYmd: newest.date_ymd,
                  daysAgo: newest.days_ago,
                });
                return (
                  <span className="text-[10.5px] text-[var(--atlas-ink-muted)] truncate">
                    最新：{newest.title}
                    {dLbl ? ` · ${dLbl}` : ""}
                  </span>
                );
              })()
            )}
          </div>
        )}

        {locator && (
          <div
            onMouseEnter={(e) =>
              triggerUniversalPeek(
                {
                  fileId: locator.file_id,
                  name: locator.name,
                  relPath: locator.rel_path,
                  absPath: locator.abs_path,
                  projectId: projId,
                  projectName: projName,
                  humanSummary: locator.human_summary || locator.position_summary_zh,
                  thumbUrl: locator.thumb_url,
                  roleBadge: locator.role_badge,
                },
                e.currentTarget
              )
            }
            onMouseLeave={() => scheduleDismissUniversalPeek()}
            className="shrink-0 px-3.5 py-1.5 border-b border-amber-500/30 bg-amber-500/10 flex items-center justify-between gap-2 text-[11px] cursor-pointer"
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <Target className="w-3.5 h-3.5 text-amber-400 shrink-0" />
              <FileTypeGlyph
                name={locator.name}
                relPath={locator.rel_path}
                size={15}
              />
              <span className="font-semibold text-[var(--atlas-ink)] truncate">
                {locator.position_summary_zh}
              </span>
            </div>
            <CopyPathButton
              absPath={locator.abs_path}
              relPath={locator.rel_path}
              fileId={locator.file_id}
              fileName={locator.name}
              projectId={projId}
              label="复制路径"
            />
          </div>
        )}

        {/* Active View Body: Entries | Timeline | Spatial Canvas */}
        {workspaceMode === "entries" ? (
          <ProjectEntriesView
            projectId={projId}
            projectName={projName}
            isFull={isFull}
            entries={effectiveEntries}
            loading={entriesLoading || (snap.loading && !snap.data)}
            focusedEntryId={focusedEntryId}
            onMutated={handleRefreshEntriesAndStructure}
            onOpenCard={(c, pid) => void handleOpenCard(c, pid)}
            onJumpSession={(sid, coord, aid) => {
              if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
              onJumpSession?.(sid, coord, aid);
            }}
          />
        ) : workspaceMode === "timeline" ? (
          <ProjectTimelineView
            projectId={projId}
            projectName={projName}
            isFull={isFull}
            rawTimeline={effectiveTimeline}
            entries={effectiveEntries}
            recentItems={recentActivitySummary.items}
            loading={entriesLoading || (snap.loading && !snap.data)}
            onOpenCard={(c, pid) => void handleOpenCard(c, pid)}
            onJumpSession={(sid, coord, aid) => {
              if (!snap.pinned && !snap.fullscreen) closeProjectStructure();
              onJumpSession?.(sid, coord, aid);
            }}
            onFocusEntry={(eid) => {
              setFocusedEntryId(eid);
              selectWorkspaceMode("entries");
            }}
          />
        ) : (
        <div
          ref={stageViewportRef}
          data-ctrl-wheel-scroll={!isFull ? "true" : undefined}
          onPointerDown={handleStagePointerDown}
          onPointerMove={handleStagePointerMove}
          onPointerUp={handleStagePointerUp}
          onPointerCancel={handleStagePointerUp}
          className={`relative flex-1 min-h-0 ${
            isFull
              ? isPanning
                ? "overflow-hidden cursor-grabbing"
                : "overflow-hidden cursor-grab"
              : "atlas-thin-scroll overflow-y-auto overflow-x-hidden"
          }`}
        >
          {snap.loading && !snap.data && (
            <div className="h-full min-h-[260px] flex flex-col items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
              <Loader2 className="w-5 h-5 animate-spin text-[var(--atlas-accent)]" />
              <span>正在构建科研生产链与 3D 跨课题关联…</span>
            </div>
          )}

          {snap.error && !snap.data && (
            <div className="m-4 rounded-[10px] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--atlas-danger)]">
              {snap.error}
            </div>
          )}

          {snap.data && topology && (
            <div
              style={
                isFull
                  ? {
                      width: `${Math.max(1760, Math.ceil(topology.fullBounds.maxX + 100))}px`,
                      height: `${Math.max(980, Math.ceil(topology.fullBounds.maxY + 80))}px`,
                      transformOrigin: "0 0",
                      transform: `translate(${Math.round(cam.x)}px, ${Math.round(
                        cam.y
                      )}px) scale(${Number(cam.k.toFixed(4))})`,
                      transition:
                        isPanning || draggingNodeId !== null
                          ? "none"
                          : "transform 360ms cubic-bezier(0.22, 1, 0.36, 1)",
                    }
                  : {
                      width: `${Math.round(topology.compactBounds.width * compactFitK)}px`,
                      height: `${Math.round(topology.compactBounds.height * compactFitK + 18)}px`,
                      transformOrigin: "0 0",
                      transform: `translate(8px, 6px) scale(${Number(compactFitK.toFixed(4))})`,
                      transition:
                        draggingNodeId !== null
                          ? "none"
                          : "transform 360ms cubic-bezier(0.22, 1, 0.36, 1)",
                    }
              }
              className="relative"
            >
              <svg
                width={
                  isFull
                    ? Math.max(1820, Math.ceil(topology.fullBounds.maxX + 140))
                    : topology.compactBounds.width + 80
                }
                height={
                  isFull
                    ? Math.max(1060, topology.fullBounds.maxY + 120)
                    : topology.compactBounds.height + 80
                }
                fill="none"
                aria-hidden="true"
                className="pointer-events-none absolute left-0 top-0 z-10 overflow-visible"
              >
                <defs>
                  <marker
                    id="atlas-causal-direct-arrow"
                    viewBox="0 0 8 8"
                    refX="6.5"
                    refY="4"
                    markerWidth="5"
                    markerHeight="5"
                    orient="auto"
                  >
                    <path d="M 0 1 L 7 4 L 0 7 z" fill="#fbbf24" />
                  </marker>
                  <marker
                    id="atlas-causal-sky-arrow"
                    viewBox="0 0 8 8"
                    refX="6.5"
                    refY="4"
                    markerWidth="5"
                    markerHeight="5"
                    orient="auto"
                  >
                    <path d="M 0 1 L 7 4 L 0 7 z" fill="#38bdf8" />
                  </marker>
                </defs>

                {/* 1. Root Hub -> # Branch Colored S-Curve Splines */}
                {topology.branches.map((br) => {
                  const hc = getLiveCoords(
                    "spatial-project-root-hub",
                    isFull ? topology.hub.full : topology.hub.compact
                  );
                  const bc = getLiveCoords(
                    `spatial-branch-${br.id}`,
                    isFull ? br.full : br.compact
                  );
                  const x1 = isFull
                    ? hc.x + topology.hub.w * hc.scale
                    : hc.x + 22;
                  const y1 = isFull
                    ? hc.y + topology.hub.h * 0.5
                    : hc.y + topology.hub.h * hc.scale;
                  const x2 = bc.x;
                  const y2 = bc.y + br.h * 0.5;
                  const d = isFull
                    ? buildSCurvePath(x1, y1, x2, y2)
                    : `M ${x1} ${y1} C ${x1} ${(y1 + y2) * 0.5}, ${x2 - 12} ${y2}, ${x2} ${y2}`;
                  return (
                    <g key={`spline-hub-${br.id}`}>
                      <path
                        d={d}
                        stroke={br.color}
                        strokeWidth={br.hasTarget ? 2.4 : 1.9}
                        strokeOpacity={isFull ? 0.85 : 0.65}
                        strokeLinecap="round"
                      />
                      <circle cx={x2} cy={y2} r="3" fill={br.color} />
                    </g>
                  );
                })}

                {/* 2. # Branch -> Compact Pill S-Curve Splines */}
                {topology.pills.map((pl) => {
                  const br = branchMap.get(pl.branchId);
                  if (!br) return null;
                  const bc = getLiveCoords(
                    `spatial-branch-${br.id}`,
                    isFull ? br.full : br.compact
                  );
                  const pc = getLiveCoords(pl.id, isFull ? pl.full : pl.compact);
                  const x1 = bc.x + br.w * bc.scale;
                  const y1 = bc.y + br.h * 0.5;
                  const x2 = pc.x;
                  const y2 = pc.y + pl.h * 0.5;
                  const active = hoveredPillId === pl.id || pl.isTarget;
                  return (
                    <g key={`spline-pill-${pl.id}`}>
                      <path
                        d={buildSCurvePath(x1, y1, x2, y2)}
                        stroke={pl.isTarget ? "#f59e0b" : br.color}
                        strokeWidth={active ? 2.1 : 1.45}
                        strokeOpacity={active ? 0.95 : 0.52}
                        strokeLinecap="round"
                      />
                      <circle
                        cx={x2}
                        cy={y2}
                        r={active ? 2.8 : 2.1}
                        fill={pl.isTarget ? "#f59e0b" : br.color}
                        fillOpacity={active ? 1 : 0.7}
                      />
                    </g>
                  );
                })}

                {/* 2B. Intra-Tree AST Causal Production Threads (e.g. Data Suite -> Python Script, Invariant Direction!) */}
                {topology.intraCausalThreads.map((th) => {
                  const fromP = pillMap.get(th.fromPillId);
                  const toP = pillMap.get(th.toPillId);
                  if (!fromP || !toP) return null;
                  const fc = getLiveCoords(fromP.id, isFull ? fromP.full : fromP.compact);
                  const tc = getLiveCoords(toP.id, isFull ? toP.full : toP.compact);
                  const x1 = fc.x + fromP.w * fc.scale;
                  const y1 = fc.y + (fromP.h * fc.scale) * 0.5;
                  const x2 = tc.x + toP.w * tc.scale;
                  const y2 = tc.y + (toP.h * tc.scale) * 0.5;
                  const bowX = Math.max(x1, x2) + 34;
                  const isDirect = th.evidenceState === "direct";
                  const active = hoveredPillId === fromP.id || hoveredPillId === toP.id;
                  return (
                    <g key={th.id}>
                      <path
                        d={`M ${x1} ${y1} C ${bowX} ${y1}, ${bowX} ${y2}, ${x2} ${y2}`}
                        stroke="#38bdf8"
                        strokeWidth={active ? 2.2 : 1.5}
                        strokeDasharray={isDirect ? undefined : "4 4"}
                        strokeOpacity={active ? 0.95 : 0.62}
                        markerEnd="url(#atlas-causal-sky-arrow)"
                      />
                      <circle
                        cx={x1}
                        cy={y1}
                        r="3"
                        fill={isDirect ? "#38bdf8" : hollowPortFill}
                        stroke="#38bdf8"
                        strokeWidth="1.5"
                      />
                    </g>
                  );
                })}

                {/* 2C. Zero-Skew Live Curly Braces `}` Wrapping Branch Pills -> Stack Deck Card */}
                {topology.stacks.map((st) => {
                  const branchPills = topology.pills.filter((p) => p.branchId === st.branchId);
                  if (branchPills.length === 0) return null;
                  let topY = Infinity;
                  let botY = -Infinity;
                  let maxRightX = -Infinity;
                  for (const bp of branchPills) {
                    const bpc = getLiveCoords(bp.id, isFull ? bp.full : bp.compact);
                    if (bpc.y < topY) topY = bpc.y;
                    const bottom = bpc.y + bp.h * bpc.scale;
                    if (bottom > botY) botY = bottom;
                    const right = bpc.x + bp.w * bpc.scale;
                    if (right > maxRightX) maxRightX = right;
                  }
                  topY += 5;
                  const safeBotY = Math.max(topY + 18, botY - 5);
                  const midY = (topY + safeBotY) * 0.5;
                  const braceLeftX = maxRightX + 6;
                  const braceSpineX = braceLeftX + 6;
                  const braceTipX = braceLeftX + 13;
                  const r = Math.min(6, (safeBotY - topY) * 0.22);
                  const bracePath = `M ${braceLeftX.toFixed(1)} ${topY.toFixed(
                    1
                  )} Q ${braceSpineX.toFixed(1)} ${topY.toFixed(1)}, ${braceSpineX.toFixed(1)} ${(
                    topY + r
                  ).toFixed(1)} L ${braceSpineX.toFixed(1)} ${(midY - r).toFixed(
                    1
                  )} Q ${braceSpineX.toFixed(1)} ${midY.toFixed(1)}, ${braceTipX.toFixed(
                    1
                  )} ${midY.toFixed(1)} Q ${braceSpineX.toFixed(1)} ${midY.toFixed(
                    1
                  )}, ${braceSpineX.toFixed(1)} ${(midY + r).toFixed(
                    1
                  )} L ${braceSpineX.toFixed(1)} ${(safeBotY - r).toFixed(
                    1
                  )} Q ${braceSpineX.toFixed(1)} ${safeBotY.toFixed(1)}, ${braceLeftX.toFixed(
                    1
                  )} ${safeBotY.toFixed(1)}`;

                  const sc = getLiveCoords(st.id, isFull ? st.full : st.compact);
                  const stackX = sc.x;
                  const stackMidY = sc.y + (st.h * sc.scale) * 0.5;
                  const dist = Math.hypot(stackX - braceTipX, stackMidY - midY);

                  return (
                    <g key={`brace-stack-${st.id}`}>
                      <path
                        d={bracePath}
                        stroke="#f59e0b"
                        strokeOpacity={0.82}
                        strokeWidth={1.65}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                      {dist > 4 && (
                        <path
                          d={buildSCurvePath(braceTipX + 1, midY, stackX, stackMidY)}
                          stroke="#f59e0b"
                          strokeOpacity={0.55}
                          strokeWidth={1.3}
                          strokeDasharray="3 3"
                          strokeLinecap="round"
                        />
                      )}
                      <circle
                        cx={stackX}
                        cy={stackMidY}
                        r={2.4}
                        fill="#f59e0b"
                        fillOpacity={0.8}
                      />
                    </g>
                  );
                })}

                {/* 3. Tree Source Pill / Branch -> Freestanding Visual Stage Card Causal Tethers */}
                {topology.visuals.map((vis) => {
                  const srcPill = vis.sourcePillId ? pillMap.get(vis.sourcePillId) : undefined;
                  const srcBranch =
                    !srcPill && vis.sourceBranchId
                      ? branchMap.get(vis.sourceBranchId)
                      : undefined;
                  let x1: number;
                  let y1: number;
                  if (srcPill) {
                    const sc = getLiveCoords(
                      srcPill.id,
                      isFull ? srcPill.full : srcPill.compact
                    );
                    x1 = sc.x + srcPill.w * sc.scale;
                    y1 = sc.y + (srcPill.h * sc.scale) * 0.5;
                  } else if (srcBranch) {
                    const bc = getLiveCoords(
                      `spatial-branch-${srcBranch.id}`,
                      isFull ? srcBranch.full : srcBranch.compact
                    );
                    x1 = bc.x + srcBranch.w * bc.scale;
                    y1 = bc.y + (srcBranch.h * bc.scale) * 0.5;
                  } else {
                    const hc = getLiveCoords(
                      "spatial-project-root-hub",
                      isFull ? topology.hub.full : topology.hub.compact
                    );
                    x1 = hc.x + topology.hub.w * hc.scale;
                    y1 = hc.y + (topology.hub.h * hc.scale) * 0.5;
                  }
                  const vc = getLiveCoords(vis.id, isFull ? vis.full : vis.compact);
                  const x2 = vc.x;
                  const y2 = vc.y + Math.min(vis.h * 0.44, 60) * vc.scale;
                  const highlighted =
                    hoveredVisualId === vis.id ||
                    (vis.sourcePillId !== null && hoveredPillId === vis.sourcePillId) ||
                    vis.isTarget;
                  const isConfirmedVis =
                    vis.evidenceTier === "confirmed" || vis.isUserConfirmed || vis.isSubmittedFinal;
                  const isDirect = vis.evidenceState === "direct" || isConfirmedVis;
                  const strokeCol = isConfirmedVis ? "#10b981" : "#f59e0b";
                  const fillCol = isConfirmedVis ? "#34d399" : "#fbbf24";
                  return (
                    <g key={`tether-vis-${vis.id}`}>
                      <path
                        d={buildSCurvePath(x1, y1, x2, y2)}
                        stroke={strokeCol}
                        strokeWidth={highlighted ? 2.3 : 1.55}
                        strokeDasharray={isDirect ? undefined : "6 5"}
                        strokeOpacity={highlighted ? 0.96 : 0.65}
                        strokeLinecap="round"
                        markerEnd={isDirect && !isConfirmedVis ? "url(#atlas-causal-direct-arrow)" : undefined}
                      />
                      <circle
                        cx={x1}
                        cy={y1}
                        r={highlighted ? 4.0 : 3.2}
                        fill={isDirect ? fillCol : hollowPortFill}
                        stroke={strokeCol}
                        strokeWidth="1.8"
                      />
                      <circle
                        cx={x2}
                        cy={y2}
                        r={highlighted ? 4.2 : 3.3}
                        fill={isDirect ? fillCol : hollowPortFill}
                        stroke={isDark ? "#d1fae5" : strokeCol}
                        strokeWidth="1.5"
                      />
                    </g>
                  );
                })}

                {/* 4. Curved Violet / Cyan Dashed Cross-Project Filaments */}
                {topology.crossHints.map((hn) => {
                  const hc = getLiveCoords(hn.id, isFull ? hn.full : hn.compact);
                  const anchorNode =
                    hn.anchorKind === "pill"
                      ? pillMap.get(hn.anchorId)
                      : branchMap.get(hn.anchorId);
                  if (!anchorNode) return null;
                  const anchorDomId =
                    hn.anchorKind === "pill"
                      ? anchorNode.id
                      : `spatial-branch-${anchorNode.id}`;
                  const ac = getLiveCoords(
                    anchorDomId,
                    isFull ? anchorNode.full : anchorNode.compact
                  );

                  const anchorCenterX = ac.x + (anchorNode.w * ac.scale) * 0.5;
                  const anchorCenterY = ac.y + (anchorNode.h * ac.scale) * 0.5;
                  const hintCenterX = hc.x + (hn.w * hc.scale) * 0.5;
                  const hintCenterY = hc.y + (hn.h * hc.scale) * 0.5;

                  const goRight = hintCenterX >= anchorCenterX;
                  const x1 = goRight ? ac.x + anchorNode.w * ac.scale : ac.x;
                  const y1 = anchorCenterY;
                  const x2 = goRight ? hc.x : hc.x + hn.w * hc.scale;
                  const y2 = hintCenterY;
                  const mx = (x1 + x2) * 0.5;
                  const curveBow = hintCenterY < anchorCenterY ? -28 : 28;
                  const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${mx.toFixed(1)} ${(
                    (y1 + y2) * 0.5 +
                    curveBow
                  ).toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
                  const isHov = hoveredHintId === hn.id;
                  const isDirect = hn.evidenceState === "direct";

                  return (
                    <g key={`filament-hint-${hn.id}`}>
                      <path
                        d={d}
                        stroke={hn.color}
                        strokeWidth={isHov ? 2.5 : 1.5}
                        strokeDasharray="4 5"
                        strokeOpacity={isHov ? 0.98 : 0.55}
                        strokeLinecap="round"
                      />
                      <circle
                        cx={x1}
                        cy={y1}
                        r={isHov ? 3.6 : 2.6}
                        fill={isDirect ? hn.color : hollowPortFill}
                        stroke={hn.color}
                        strokeWidth="1.5"
                      />
                      <circle
                        cx={x2}
                        cy={y2}
                        r={isHov ? 4.0 : 2.8}
                        fill={isDirect ? hn.color : hollowPortFill}
                        stroke={hn.color}
                        strokeWidth="1.5"
                      />
                    </g>
                  );
                })}
              </svg>

              {/* A. Persistent Project Root Hub Node */}
              {(() => {
                const hubNodeId = "spatial-project-root-hub";
                const hc = getLiveCoords(
                  hubNodeId,
                  isFull ? topology.hub.full : topology.hub.compact
                );
                return (
                  <div
                    key={hubNodeId}
                    data-dragging={draggingNodeId === hubNodeId ? "true" : undefined}
                    onPointerDown={(e) => handleNodePointerDown(hubNodeId, e)}
                    style={{
                      left: `${Math.round(hc.x)}px`,
                      top: `${Math.round(hc.y)}px`,
                      width: `${topology.hub.w}px`,
                      height: `${topology.hub.h}px`,
                      transformOrigin: "0 0",
                      transform: hc.scale !== 1 ? `scale(${hc.scale})` : undefined,
                    }}
                    className="atlas-spatial-node absolute z-25 rounded-[14px] border border-[var(--atlas-accent)]/65 bg-[var(--atlas-surface)] px-3 py-2 flex items-center gap-2.5 shadow-lg cursor-grab active:cursor-grabbing select-none"
                  >
                    <div className="w-8 h-8 rounded-[10px] bg-[var(--atlas-accent-soft)] border border-[var(--atlas-accent)]/40 flex items-center justify-center shrink-0">
                      <ProjectShapeIcon shape={geo.shape} size={18} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-bold text-[var(--atlas-ink)] truncate">
                        {shortProjLabel}
                      </div>
                      {lod !== "far" && snap.data.total_files !== undefined && (
                        <div className="mt-0.5 text-[10px] font-mono text-[var(--atlas-ink-muted)] tabular-nums truncate">
                          {formatNumber(snap.data.total_files)} 文件
                          {projectLastActivityIso ? ` · ${formatRelativeTime(projectLastActivityIso)}` : ""}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })()}

              {/* B. Persistent # Functional Branch Nodes */}
              {topology.branches.map((br) => {
                const branchDomId = `spatial-branch-${br.id}`;
                const bc = getLiveCoords(branchDomId, isFull ? br.full : br.compact);
                return (
                  <div
                    key={branchDomId}
                    data-dragging={draggingNodeId === branchDomId ? "true" : undefined}
                    onPointerDown={(e) => handleNodePointerDown(branchDomId, e)}
                    style={{
                      left: `${Math.round(bc.x)}px`,
                      top: `${Math.round(bc.y)}px`,
                      width: `${br.w}px`,
                      height: `${br.h}px`,
                      transformOrigin: "0 0",
                      transform: bc.scale !== 1 ? `scale(${bc.scale})` : undefined,
                      borderColor: br.hasTarget ? "#f59e0b" : `${br.color}66`,
                    }}
                    className="atlas-spatial-node absolute z-20 rounded-[10px] border bg-[var(--atlas-surface)]/95 px-2.5 py-1.5 flex flex-col justify-center shadow-xs cursor-grab active:cursor-grabbing select-none"
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        style={{ backgroundColor: br.color }}
                        className="w-2 h-2 rounded-full shrink-0"
                      />
                      <span className="text-[11.5px] font-semibold text-[var(--atlas-ink)] truncate leading-tight">
                        {br.hashLabel}
                      </span>
                    </div>
                    {lod !== "far" && br.dateLabel && (
                      <div
                        title={
                          br.latestMtimeIso
                            ? `最近更新：${formatDateTime(br.latestMtimeIso)}`
                            : undefined
                        }
                        className="mt-0.5 flex items-center gap-1 min-w-0 text-[9.5px] font-mono tabular-nums leading-tight"
                      >
                        <span className="text-[var(--atlas-ink-muted)] truncate">
                          更新 {br.dateLabel}
                        </span>
                        {br.recentCount7d > 0 && (
                          <span className="text-emerald-700 [.dark_&]:text-emerald-300 font-semibold shrink-0">
                            +{br.recentCount7d} 近期
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}

              {/* C. Persistent Compact Tree Pill Nodes */}
              {topology.pills.map((pl) => (
                <SpatialPillCard
                  key={pl.id}
                  node={pl}
                  coords={getLiveCoords(pl.id, isFull ? pl.full : pl.compact)}
                  lod={lod}
                  projectId={projId}
                  projectName={projName}
                  isHighlightedByVisual={activeVisualSourcePillId === pl.id}
                  isHovered={hoveredPillId === pl.id}
                  isDragging={draggingNodeId === pl.id}
                  targetRef={targetCardRef}
                  onHoverPill={setHoveredPillId}
                  onSelectCard={(c) => void handleOpenCard(c, projId)}
                  onJumpSession={onJumpSession}
                  onOpenAction={onOpenAction}
                  onNodePointerDown={handleNodePointerDown}
                  shouldSuppressClick={shouldSuppressClick}
                />
              ))}

              {/* D. Persistent Stacked Version Deck Badges */}
              {topology.stacks.map((st) => (
                <CurlyStackClusterBadge
                  key={st.id}
                  stackNode={st}
                  coords={getLiveCoords(st.id, isFull ? st.full : st.compact)}
                  lod={lod}
                  projectId={projId}
                  projectName={projName}
                  isDragging={draggingNodeId === st.id}
                  isExpanded={openStackState?.stackId === st.id}
                  onNodePointerDown={handleNodePointerDown}
                  shouldSuppressClick={shouldSuppressClick}
                  onToggleExpand={(stackNode, anchorRect) => {
                    dismissUniversalPeekImmediate();
                    setOpenStackState((prev) =>
                      prev?.stackId === stackNode.id
                        ? null
                        : { stackId: stackNode.id, anchorRect }
                    );
                  }}
                />
              ))}

              {/* E. Persistent Center-to-Right Freestanding Visual & Curve Stage Cards */}
              {topology.visuals.map((vis) => (
                <FreestandingVisualStageCard
                  key={vis.id}
                  vis={vis}
                  coords={getLiveCoords(vis.id, isFull ? vis.full : vis.compact)}
                  lod={lod}
                  projectId={projId}
                  projectName={projName}
                  isHovered={hoveredVisualId === vis.id || hoveredPillId === vis.sourcePillId}
                  isDragging={draggingNodeId === vis.id}
                  onHoverVisual={setHoveredVisualId}
                  onOpenVisual={(v) => handleOpenVisualNode(v, projId)}
                  onCurateVisual={(v, act) => void handleCurateVisualNode(v, act)}
                  onNodePointerDown={handleNodePointerDown}
                  shouldSuppressClick={shouldSuppressClick}
                />
              ))}

              {/* F. Persistent Spatial Cross-Project Hint Nodes */}
              {topology.crossHints.map((hn) => (
                <Organic3DCrossHintNode
                  key={hn.id}
                  hint={hn}
                  coords={getLiveCoords(hn.id, isFull ? hn.full : hn.compact)}
                  lod={lod}
                  isHovered={hoveredHintId === hn.id}
                  isDragging={draggingNodeId === hn.id}
                  onHoverHint={setHoveredHintId}
                  onPivotProject={(peerId, peerName) =>
                    pivotProjectStructureInPlace(peerId, peerName)
                  }
                  onNodePointerDown={handleNodePointerDown}
                  shouldSuppressClick={shouldSuppressClick}
                />
              ))}
            </div>
          )}

          {/* Fullscreen Spatial Camera HUD Pill (Icon-Only Controls + Zoom %) */}
          {isFull && topology && (
            <div
              className={`pointer-events-auto absolute right-3.5 bottom-3.5 z-40 rounded-full border px-2.5 py-1 flex items-center gap-1.5 text-[11px] shadow-lg select-none ${
                isDark
                  ? "border-white/15 bg-slate-950/85 text-slate-200"
                  : "border-slate-300/85 bg-white/95 text-slate-700"
              }`}
            >
              <IconActionBtn
                size="xs"
                icon={<ZoomOut className="w-3.5 h-3.5" />}
                label="缩小画布"
                onClick={() =>
                  setCam((p) => ({ ...p, k: Math.max(0.45, Number((p.k * 0.88).toFixed(2))) }))
                }
                className="!border-0 !bg-transparent !text-current opacity-80 hover:opacity-100"
              />
              <span className="font-mono text-[10.5px] tabular-nums text-[var(--atlas-accent)] font-semibold min-w-[38px] text-center">
                {Math.round(cam.k * 100)}%
              </span>
              <IconActionBtn
                size="xs"
                icon={<ZoomIn className="w-3.5 h-3.5" />}
                label="放大画布"
                onClick={() =>
                  setCam((p) => ({ ...p, k: Math.min(1.95, Number((p.k * 1.14).toFixed(2))) }))
                }
                className="!border-0 !bg-transparent !text-current opacity-80 hover:opacity-100"
              />
              <span className={`h-3.5 w-px ${isDark ? "bg-white/15" : "bg-slate-300"}`} />
              {hasManualOffsets && (
                <IconActionBtn
                  size="xs"
                  icon={<RefreshCw className="w-3.5 h-3.5" />}
                  label="重置节点排布"
                  onClick={resetManualOffsets}
                  className="!border-0 !bg-transparent !text-amber-400"
                />
              )}
              <IconActionBtn
                size="xs"
                icon={<RotateCcw className="w-3.5 h-3.5" />}
                label="自适应满屏"
                onClick={() => {
                  const vpW = window.innerWidth - 24;
                  const vpH = Math.max(320, window.innerHeight - 24 - 56 - recentStripExtraH);
                  setCam(computeAutoFitCam(vpW, vpH, topology));
                }}
                className="!border-0 !bg-transparent !text-[var(--atlas-verified)]"
              />
            </div>
          )}
        </div>
        )}
      </div>

      {workspaceMode === "canvas" &&
        openStackState &&
        topology &&
        (() => {
          const activeStack = topology.stacks.find((s) => s.id === openStackState.stackId);
          if (!activeStack) return null;
          return (
            <FoldedStackListPopover
              stackNode={activeStack}
              anchorRect={openStackState.anchorRect}
              isDark={isDark}
              projectId={projId}
              projectName={projName}
              onSelectCard={(c) => void handleOpenCard(c, projId)}
              onOpenVersionTab={() => {
                const tab =
                  activeStack.stackKind === "ai_process"
                    ? "drafts"
                    : activeStack.stackKind === "raw_bulk"
                      ? "raw_data"
                      : "versions";
                setOpenStackState(null);
                closeProjectStructure();
                onOpenProject(projId, { initialTab: tab });
              }}
              onClose={() => setOpenStackState(null)}
            />
          );
        })()}
    </>,
    document.body
  );
}
