import React, { memo, useCallback, useMemo, useState } from "react";
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  GitBranch,
  LayoutGrid,
  LayoutList,
  MapPin,
} from "lucide-react";
import { resolveFileFormat } from "../lib/fileFormats";
import {
  cleanPreviewText,
  formatBytes,
  formatHumanSummary,
  formatNumber,
  formatRelativeTime,
  resolveDeliverableRoleBadge,
} from "../lib/format";
import type {
  FolderTreeNode,
  OpenActionKind,
  SearchMatchLocation,
  VerificationTier,
} from "../types/atlas";
import type { ListGridViewMode } from "../types/ui";
import { FileTypeGlyph } from "./Glyphs";
import {
  dispatchOpenPaginatedPreview,
  triggerExternalOpenAtPage,
} from "./PaginatedDocumentModal";
import {
  handleAltClickStructure,
  StructureTriggerButton,
} from "./ProjectStructurePopover";
import { IconActionBtn, LanternSlideIcon } from "./TactileUI";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";

/* ---------------------------------------------------------------------------
 * 1. Persisted List ⇄ Icon Grid View Mode Hook & Pure-Vector Toggle
 * --------------------------------------------------------------------------- */
export function readPersistedViewMode(
  storageKey: string,
  fallback: ListGridViewMode = "list"
): ListGridViewMode {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (raw === "list" || raw === "grid") return raw;
  } catch {
    // Ignore storage errors
  }
  return fallback;
}

export function usePersistedViewMode(
  storageKey: string,
  fallback: ListGridViewMode = "list"
): [ListGridViewMode, (next: ListGridViewMode) => void] {
  const [mode, setModeState] = useState<ListGridViewMode>(() =>
    readPersistedViewMode(storageKey, fallback)
  );

  const setMode = useCallback(
    (next: ListGridViewMode) => {
      setModeState(next);
      try {
        window.localStorage.setItem(storageKey, next);
      } catch {
        // Ignore
      }
    },
    [storageKey]
  );

  return [mode, setMode];
}

export const UniversalViewModeToggle = memo(function UniversalViewModeToggle({
  value,
  onChange,
  listLabel = "列表视图",
  gridLabel = "图标视图",
}: {
  value: ListGridViewMode;
  onChange: (next: ListGridViewMode) => void;
  listLabel?: string;
  gridLabel?: string;
}) {
  return (
    <div
      role="group"
      aria-label="视图布局切换"
      className="inline-flex items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] shrink-0"
    >
      <IconActionBtn
        size="xs"
        tooltipSide="bottom"
        active={value === "list"}
        icon={<LayoutList className="w-3.5 h-3.5" />}
        label={listLabel}
        onClick={() => onChange("list")}
        className="!rounded-full !border-0 !w-6 !h-6"
      />
      <IconActionBtn
        size="xs"
        tooltipSide="bottom"
        active={value === "grid"}
        icon={<LayoutGrid className="w-3.5 h-3.5" />}
        label={gridLabel}
        onClick={() => onChange("grid")}
        className="!rounded-full !border-0 !w-6 !h-6"
      />
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 2. Clickable Subfolder Icon Tile (<FolderGridTile />)
 * --------------------------------------------------------------------------- */
export const FolderGridTile = memo(function FolderGridTile({
  node,
  rootPath,
  onOpenFolder,
  onOpenAction,
}: {
  node: FolderTreeNode;
  rootPath: string;
  onOpenFolder: (relPath: string) => void;
  onOpenAction?: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const absDir = useMemo(() => {
    const cleanRoot = rootPath.replace(/[\\/]+$/, "");
    if (!node.rel_path) return cleanRoot;
    return `${cleanRoot}\\${node.rel_path.replace(/\//g, "\\")}`;
  }, [rootPath, node.rel_path]);

  const hasAlert = Boolean(node.clutter_flags && node.clutter_flags.length > 0);

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onOpenFolder(node.rel_path)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpenFolder(node.rel_path);
        }
      }}
      className="group/fdtile relative rounded-[11px] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] bg-[var(--atlas-surface)] p-2.5 flex flex-col justify-between gap-2 cursor-pointer select-none transition-all hover:shadow-md"
    >
      {/* Top Folder Visual Stage */}
      <div className="relative h-[104px] w-full rounded-[8px] bg-amber-500/[0.055] dark:bg-amber-400/[0.07] border border-amber-500/20 flex flex-col items-center justify-center overflow-hidden">
        <svg
          width="48"
          height="40"
          viewBox="0 0 48 40"
          fill="none"
          aria-hidden="true"
          className="drop-shadow-xs transition-transform duration-150 group-hover/fdtile:scale-105"
        >
          <path
            d="M4 9.5C4 7.567 5.567 6 7.5 6H18.2C19.33 6 20.39 6.545 21.045 7.463L22.8 9.92H40.5C42.433 9.92 44 11.487 44 13.42V30.5C44 32.433 42.433 34 40.5 34H7.5C5.567 34 4 32.433 4 30.5V9.5Z"
            fill="#F59E0B"
            fillOpacity="0.22"
            stroke="#D97706"
            strokeWidth="1.6"
          />
          {node.file_count > 0 && (
            <rect
              x="10"
              y="11.5"
              width="28"
              height="10"
              rx="2"
              fill="#FFFFFF"
              fillOpacity="0.92"
              stroke="#CBD5E1"
              strokeWidth="0.9"
            />
          )}
          <path
            d="M4.6 15.5C4.6 14.12 5.72 13 7.1 13H40.9C42.28 13 43.4 14.12 43.4 15.5L42.2 31.2C42.08 32.78 40.76 34 39.18 34H8.82C7.24 34 5.92 32.78 5.8 31.2L4.6 15.5Z"
            fill="#FBBF24"
            fillOpacity="0.34"
            stroke="#D97706"
            strokeWidth="1.5"
          />
        </svg>

        <span className="absolute left-2 bottom-1.5 px-1.5 py-0.2 rounded font-mono text-[9.5px] font-medium bg-[var(--atlas-surface)]/92 text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border)] tabular-nums">
          {formatNumber(node.file_count)} 项
        </span>

        {hasAlert && (
          <span
            className="absolute left-2 top-1.5 w-2 h-2 rounded-full bg-amber-500"
            title={`包含重复或冲突副本: ${node.clutter_flags.join(", ")}`}
          />
        )}

        {/* Hover-only Quick Actions */}
        <div
          onClick={(e) => e.stopPropagation()}
          className="absolute top-1.5 right-1.5 flex items-center gap-1 opacity-0 group-hover/fdtile:opacity-100 transition-opacity"
        >
          <CopyPathButton
            absPath={absDir}
            showAtlasFolder={false}
            explorerKind="explorer_dir"
            iconOnly
            className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
          />
          {onOpenAction && (
            <IconActionBtn
              size="xs"
              icon={<ExternalLink className="w-3 h-3" />}
              label="在资源管理器打开"
              onClick={() => onOpenAction("explorer_dir", { path: absDir })}
              className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
            />
          )}
        </div>
      </div>

      {/* Bottom Folder Name + Footprint */}
      <div className="space-y-0.5 min-w-0">
        <div className="text-xs font-semibold text-[var(--atlas-ink)] group-hover/fdtile:text-[var(--atlas-accent)] line-clamp-2 break-all leading-snug">
          {node.name}
        </div>
        <div className="text-[10px] font-mono text-[var(--atlas-ink-muted)] tabular-nums truncate">
          {formatBytes(node.size_bytes)}
        </div>
      </div>
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 3. Universal File / Deliverable / Search-Hit Icon Grid Tile (<FileGridTile />)
 * --------------------------------------------------------------------------- */
export interface FileGridVersionItem {
  id: string;
  name: string;
  ext?: string | null;
  rel_path?: string | null;
  abs_path?: string | null;
  size_bytes?: number | null;
  mtime_iso?: string | null;
  page_count?: number | null;
  thumb_url?: string | null;
  human_summary?: string | null;
  one_line_abstract?: string | null;
  extracted_text_preview?: string | null;
  verification_tier?: VerificationTier | string | null;
  deliverable_role?: string | null;
  role_badge?: string | null;
  review_state?: string | null;
  adoption_state?: string | null;
  is_canonical?: boolean;
  tag?: string;
}

export interface FileGridTileProps {
  fileId?: string | null;
  mediaId?: string | null;
  name: string;
  ext?: string | null;
  relPath?: string | null;
  absPath?: string | null;
  workspaceId?: string | null;
  projectId?: string | null;
  projectName?: string | null;
  sizeBytes?: number | null;
  mtimeIso?: string | null;
  pageCount?: number | null;
  thumbUrl?: string | null;
  verificationTier?: VerificationTier | string | null;
  archetype?: string | null;
  deliverableRole?: string | null;
  roleBadge?: string | null;
  reviewState?: string | null;
  adoptionState?: string | null;
  isCanonical?: boolean;
  humanSummary?: string | null;
  oneLineAbstract?: string | null;
  snippet?: string | null;
  extractedTextPreview?: string | null;
  slideNo?: number | null;
  matchLocations?: SearchMatchLocation[];
  activeQuery?: string | null;
  historyCount?: number;
  versions?: FileGridVersionItem[];
  hasConflict?: boolean;
  isSelected?: boolean;
  isHighlighted?: boolean;
  jumpPulseActive?: boolean;
  inFolderExplorer?: boolean;
  preferPeekSide?: "left" | "right" | "auto";
  onSelect?: () => void;
  onPrimaryActivate?: () => void;
  onOpenSlides?: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenAction?: (kind: OpenActionKind, payload: { path?: string }) => void;
  registerEl?: (id: string, el: HTMLDivElement | null) => void;
}

export const FileGridTile = memo(function FileGridTile({
  fileId,
  mediaId,
  name,
  ext,
  relPath,
  absPath,
  workspaceId,
  projectId,
  projectName,
  sizeBytes,
  mtimeIso,
  pageCount,
  thumbUrl,
  verificationTier,
  archetype,
  deliverableRole,
  roleBadge: rawRoleBadge,
  reviewState,
  adoptionState,
  isCanonical,
  humanSummary: rawHumanSummary,
  oneLineAbstract,
  snippet,
  extractedTextPreview,
  slideNo,
  matchLocations,
  activeQuery,
  historyCount = 0,
  versions,
  hasConflict = false,
  isSelected = false,
  isHighlighted = false,
  jumpPulseActive = false,
  inFolderExplorer = false,
  preferPeekSide = "auto",
  onSelect,
  onPrimaryActivate,
  onOpenSlides,
  onOpenAction,
  registerEl,
}: FileGridTileProps) {
  const [verIdx, setVerIdx] = useState(0);
  const [fanOpen, setFanOpen] = useState(false);

  const hasMultiVersions = Boolean(versions && versions.length >= 2);
  const totalVersions = hasMultiVersions ? versions!.length : 1 + historyCount;
  const safeVerIdx = hasMultiVersions
    ? Math.max(0, Math.min(versions!.length - 1, verIdx))
    : 0;
  const activeVer = hasMultiVersions ? versions![safeVerIdx] : null;

  const effFileId = activeVer ? activeVer.id : fileId;
  const effName = activeVer ? activeVer.name : name;
  const effExt = activeVer ? activeVer.ext ?? ext : ext;
  const effRelPath = activeVer ? activeVer.rel_path ?? relPath : relPath;
  const effAbsPath = activeVer ? activeVer.abs_path ?? absPath : absPath;
  const effSizeBytes = activeVer ? activeVer.size_bytes ?? sizeBytes : sizeBytes;
  const effMtimeIso = activeVer ? activeVer.mtime_iso ?? mtimeIso : mtimeIso;
  const effPageCount = activeVer ? activeVer.page_count ?? pageCount : pageCount;
  const effThumbUrl = activeVer ? activeVer.thumb_url ?? thumbUrl : thumbUrl;
  const effHumanSummary = activeVer
    ? activeVer.human_summary ?? rawHumanSummary
    : rawHumanSummary;
  const effOneLineAbstract = activeVer
    ? activeVer.one_line_abstract ?? oneLineAbstract
    : oneLineAbstract;
  const effExtractedPreview = activeVer
    ? activeVer.extracted_text_preview ?? extractedTextPreview
    : extractedTextPreview;
  const effVerificationTier = activeVer
    ? activeVer.verification_tier ?? verificationTier
    : verificationTier;
  const effDeliverableRole = activeVer
    ? activeVer.deliverable_role ?? deliverableRole
    : deliverableRole;
  const effRoleBadge = activeVer ? activeVer.role_badge ?? rawRoleBadge : rawRoleBadge;
  const effReviewState = activeVer ? activeVer.review_state ?? reviewState : reviewState;
  const effAdoptionState = activeVer
    ? activeVer.adoption_state ?? adoptionState
    : adoptionState;
  const effIsCanonical = activeVer
    ? Boolean(activeVer.is_canonical ?? isCanonical)
    : isCanonical;

  const resolvedFmt = useMemo(
    () => resolveFileFormat(effName, effExt, effRelPath),
    [effName, effExt, effRelPath]
  );

  const summary = useMemo(
    () =>
      formatHumanSummary({
        humanSummary: effHumanSummary,
        oneLineAbstract: effOneLineAbstract,
        snippet,
        name: effName,
        ext: effExt,
        relPath: effRelPath,
        verificationTier: effVerificationTier,
        deliverableRole: effDeliverableRole,
      }),
    [
      effHumanSummary,
      effOneLineAbstract,
      snippet,
      effName,
      effExt,
      effRelPath,
      effVerificationTier,
      effDeliverableRole,
    ]
  );

  const roleBadge = useMemo(
    () =>
      resolveDeliverableRoleBadge({
        deliverableRole: effDeliverableRole,
        roleBadge: effRoleBadge,
        verificationTier: effVerificationTier,
        reviewState: effReviewState,
        adoptionState: effAdoptionState,
        isCanonical: effIsCanonical,
        name: effName,
        relPath: effRelPath,
        humanSummary: summary,
      }),
    [
      effDeliverableRole,
      effRoleBadge,
      effVerificationTier,
      effReviewState,
      effAdoptionState,
      effIsCanonical,
      effName,
      effRelPath,
      summary,
    ]
  );

  const firstLoc = matchLocations?.[0] ?? null;
  const matchedPage =
    firstLoc?.page ?? firstLoc?.slide_no ?? slideNo ?? undefined;

  const handleMouseEnter = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      triggerUniversalPeek(
        {
          fileId: effFileId,
          mediaId,
          name: effName,
          relPath: effRelPath,
          absPath: effAbsPath,
          ext: effExt,
          sizeBytes: effSizeBytes,
          mtimeIso: effMtimeIso,
          projectId,
          projectName,
          verificationTier: effVerificationTier,
          deliverableRole: effDeliverableRole,
          roleBadge: effRoleBadge,
          reviewState: effReviewState,
          adoptionState: effAdoptionState,
          isCanonical: effIsCanonical,
          humanSummary: effHumanSummary,
          oneLineAbstract: effOneLineAbstract,
          snippet,
          extractedTextPreview: effExtractedPreview,
          thumbUrl: effThumbUrl,
          pageCount: effPageCount,
          slideNo,
          matchLocations,
          activeQuery,
          preferSide: preferPeekSide,
        },
        e.currentTarget
      );
    },
    [
      effFileId,
      mediaId,
      effName,
      effRelPath,
      effAbsPath,
      effExt,
      effSizeBytes,
      effMtimeIso,
      projectId,
      projectName,
      effVerificationTier,
      effDeliverableRole,
      effRoleBadge,
      effReviewState,
      effAdoptionState,
      effIsCanonical,
      effHumanSummary,
      effOneLineAbstract,
      snippet,
      effExtractedPreview,
      effThumbUrl,
      effPageCount,
      slideNo,
      matchLocations,
      activeQuery,
      preferPeekSide,
    ]
  );

  const activatePreviewOrOpen = useCallback(
    (e?: React.MouseEvent) => {
      if (e && (e.ctrlKey || e.metaKey)) {
        void triggerExternalOpenAtPage({
          absPath: effAbsPath,
          relPath: effRelPath,
          fileId: effFileId,
          page: matchedPage ?? undefined,
          line: firstLoc?.line ?? undefined,
        });
        return;
      }
      if (onPrimaryActivate) {
        dismissUniversalPeekImmediate();
        onPrimaryActivate();
        return;
      }
      const normExt = (effExt || "").toLowerCase();
      if (normExt === ".pptx" && effFileId && onOpenSlides) {
        dismissUniversalPeekImmediate();
        onOpenSlides(effFileId, matchedPage ?? 1, effName);
        return;
      }
      if (effFileId || effRelPath || effAbsPath) {
        dispatchOpenPaginatedPreview({
          fileId: effFileId,
          name: effName,
          relPath: effRelPath,
          absPath: effAbsPath,
          ext: effExt,
          projectId,
          projectName,
          initialPage: matchedPage ?? 1,
          initialLine: firstLoc?.line ?? null,
          totalPages: effPageCount,
          activeQuery,
          formatFamily: resolvedFmt.family,
        });
      } else if (effAbsPath && onOpenAction) {
        onOpenAction("default_app", { path: effAbsPath });
      }
    },
    [
      effAbsPath,
      effRelPath,
      effFileId,
      matchedPage,
      firstLoc?.line,
      onPrimaryActivate,
      effExt,
      onOpenSlides,
      effName,
      projectId,
      projectName,
      effPageCount,
      activeQuery,
      resolvedFmt.family,
      onOpenAction,
    ]
  );

  const isSubmittedFinal = roleBadge.tone === "submitted_final";
  const isMutedTier =
    roleBadge.tone === "ai_trash" ||
    roleBadge.tone === "env_dep" ||
    archetype === "binary_lib";

  return (
    <div
      ref={fileId && registerEl ? (el) => registerEl(fileId, el) : undefined}
      className="relative isolate h-full"
    >
      {/* Physical 3D Stacked Paper Back-Layers when Multi-Version Deck (`totalVersions >= 2`) */}
      {totalVersions >= 3 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[5px] translate-y-[5px] rounded-[11px] border border-[var(--atlas-border-strong)]/65 bg-[var(--atlas-surface-subtle)] -z-20"
        />
      )}
      {totalVersions >= 2 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[2.5px] translate-y-[2.5px] rounded-[11px] border border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface-elevated)] -z-10"
        />
      )}

      <div
        role="button"
        tabIndex={0}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={() => scheduleDismissUniversalPeek()}
        onClick={(e) => {
          if (
            handleAltClickStructure(e, {
              projectId,
              targetFileId: effFileId,
              fallbackTitle: projectName || effName,
            })
          ) {
            return;
          }
          onSelect?.();
          if (onPrimaryActivate) {
            dismissUniversalPeekImmediate();
            onPrimaryActivate();
          }
        }}
        onDoubleClick={() => {
          const lowExt = (effExt || "").toLowerCase();
          if (lowExt === ".pptx" && effFileId && onOpenSlides) {
            onOpenSlides(effFileId, matchedPage ?? 1, effName);
          } else if (
            resolvedFmt.isVisualThumb ||
            resolvedFmt.isPaginated ||
            [".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".tif", ".tiff", ".psd", ".emd", ".pdf", ".docx", ".doc"].includes(lowExt)
          ) {
            activatePreviewOrOpen();
          } else if (effAbsPath && onOpenAction) {
            onOpenAction("default_app", { path: effAbsPath });
          } else {
            activatePreviewOrOpen();
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            activatePreviewOrOpen();
          }
        }}
        className={`group/ftile relative h-full rounded-[11px] border p-2.5 flex flex-col justify-between gap-2 cursor-pointer select-none transition-all ${
          isHighlighted && jumpPulseActive
            ? "border-amber-400 ring-2 ring-amber-400/75 bg-amber-500/[0.08]"
            : isSelected || isHighlighted
              ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/25"
              : isSubmittedFinal
                ? "border-emerald-500/55 bg-[var(--atlas-surface)] hover:border-emerald-500 hover:shadow-md"
                : isMutedTier
                  ? "border-[var(--atlas-border)] bg-[var(--atlas-surface)]/75 opacity-80 hover:opacity-100"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] hover:shadow-md"
        }`}
      >
        {/* Top 128px Zero-Black-Bar Natural-Proportion Visual / Glyph Stage */}
        <div
          onClick={(e) => {
            if (e.altKey) return;
            if (!onPrimaryActivate) {
              e.stopPropagation();
              onSelect?.();
              activatePreviewOrOpen(e);
            }
          }}
          className="relative h-[128px] w-full rounded-[8px] bg-[var(--atlas-surface-subtle)]/70 dark:bg-[var(--atlas-surface-elevated)]/65 border border-[var(--atlas-border)]/75 flex items-center justify-center p-1.5 overflow-hidden"
        >
          <InlineFileThumb
            fileId={effFileId}
            mediaId={mediaId}
            thumbUrl={effThumbUrl}
            name={effName}
            ext={effExt}
            relPath={effRelPath}
            absPath={effAbsPath}
            workspaceId={workspaceId}
            projectId={projectId}
            page={matchedPage}
            inFolderExplorer={inFolderExplorer}
            clickableJump={false}
            widthPx={216}
            heightPx={116}
            fitNaturalHeight
            showExtBadge={false}
            fallbackIcon={
              <div className="flex flex-col items-center justify-center gap-1.5">
                <FileTypeGlyph
                  name={effName}
                  ext={effExt}
                  relPath={effRelPath}
                  size={42}
                />
                <span
                  style={{ color: resolvedFmt.accentColor }}
                  className="font-mono text-[9.5px] font-bold tracking-wider"
                >
                  {resolvedFmt.shortTag}
                </span>
              </div>
            }
            className="!rounded-[6px] shadow-xs"
          />

          {/* Bottom-Left Page / Match / Multi-Version Switcher Pill */}
          <div className="absolute left-1.5 bottom-1.5 flex items-center gap-1">
            {firstLoc ? (
              <span className="pointer-events-none inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded font-mono text-[9px] font-semibold bg-amber-500 text-slate-950 shadow-xs">
                <MapPin className="w-2.5 h-2.5" />
                {firstLoc.label}
              </span>
            ) : resolvedFmt.isPaginated && effPageCount && effPageCount > 0 ? (
              <span className="pointer-events-none px-1.5 py-0.2 rounded font-mono text-[9.5px] font-medium bg-[var(--atlas-surface)]/92 text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border)] shadow-2xs tabular-nums">
                {effPageCount} 页
              </span>
            ) : null}

            {hasMultiVersions ? (
              <div
                onClick={(e) => e.stopPropagation()}
                className="inline-flex items-center gap-0.5 px-1 py-0.2 rounded font-mono text-[9.5px] font-semibold bg-[var(--atlas-surface)]/95 text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/45 shadow-xs tabular-nums"
              >
                <button
                  type="button"
                  disabled={safeVerIdx <= 0}
                  onClick={() => setVerIdx((v) => Math.max(0, v - 1))}
                  className="p-0.5 hover:text-[var(--atlas-ink)] disabled:opacity-30"
                  title="上一版本"
                >
                  <ChevronLeft className="w-2.5 h-2.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setFanOpen((v) => !v)}
                  title="点击展开或收拢全部版本"
                  className="px-0.5 hover:underline"
                >
                  {safeVerIdx + 1}/{totalVersions} · 共{totalVersions}版
                </button>
                <button
                  type="button"
                  disabled={safeVerIdx >= totalVersions - 1}
                  onClick={() =>
                    setVerIdx((v) => Math.min(totalVersions - 1, v + 1))
                  }
                  className="p-0.5 hover:text-[var(--atlas-ink)] disabled:opacity-30"
                  title="下一版本"
                >
                  <ChevronRight className="w-2.5 h-2.5" />
                </button>
              </div>
            ) : totalVersions >= 2 ? (
              <span className="pointer-events-none inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded font-mono text-[9px] font-semibold bg-[var(--atlas-surface)]/92 text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/35 shadow-2xs tabular-nums">
                <GitBranch className="w-2.5 h-2.5" />共 {totalVersions} 版
              </span>
            ) : null}
          </div>

          {/* Format Tag Chip at Top-Left */}
          <span
            style={{
              color: resolvedFmt.accentColor,
              backgroundColor: "var(--atlas-surface)",
            }}
            className="pointer-events-none absolute left-1.5 top-1.5 px-1.5 py-0.2 rounded font-mono text-[8.5px] font-bold border border-[var(--atlas-border)]/80 opacity-92 shadow-2xs"
          >
            {resolvedFmt.shortTag}
          </span>

          {/* Hover-Only Top-Right Quick Actions ([🧭] [📋] [📂↗]) */}
          <div
            onClick={(e) => e.stopPropagation()}
            className="absolute top-1.5 right-1.5 flex items-center gap-1 opacity-0 group-hover/ftile:opacity-100 transition-opacity"
          >
            {(projectId || effFileId) && (
              <StructureTriggerButton
                projectId={projectId}
                targetFileId={effFileId}
                fallbackTitle={projectName || effName}
                iconOnly
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            )}
            {(effAbsPath || effFileId || mediaId) && (
              <CopyPathButton
                absPath={effAbsPath}
                relPath={effRelPath}
                fileId={effFileId}
                mediaId={mediaId}
                fileName={effName}
                workspaceId={workspaceId}
                projectId={projectId}
                showAtlasFolder={!inFolderExplorer}
                iconOnly
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            )}
            {(effExt || "").toLowerCase() === ".pptx" && effFileId && onOpenSlides ? (
              <IconActionBtn
                size="xs"
                tone="orbit"
                icon={<LanternSlideIcon size={12} />}
                label="逐页浏览 PPT"
                onClick={() => onOpenSlides(effFileId, matchedPage ?? 1, effName)}
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            ) : effAbsPath && onOpenAction ? (
              <IconActionBtn
                size="xs"
                icon={<ExternalLink className="w-3 h-3" />}
                label="打开原文件"
                onClick={() => onOpenAction("default_app", { path: effAbsPath })}
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            ) : null}
          </div>
        </div>

        {/* Bottom 2-Line Filename + Optional Multi-Version Fan List + Compact Meta */}
        <div className="space-y-1 min-w-0">
          <div className="flex items-start gap-1.5 min-w-0">
            {isSubmittedFinal ? (
              <span
                className="mt-1 w-2 h-2 rounded-full bg-emerald-500 shadow-[0_0_6px_rgba(16,185,129,0.7)] shrink-0"
                title="正式提交定稿"
              />
            ) : hasConflict ? (
              <AlertTriangle className="mt-0.5 w-3 h-3 text-[var(--atlas-danger)] shrink-0" />
            ) : effIsCanonical || effReviewState === "verified" ? (
              <span
                className="mt-1 w-1.5 h-1.5 rounded-full bg-[var(--atlas-verified)] shrink-0"
                title="当前代表版本"
              />
            ) : null}
            <span className="text-xs font-semibold text-[var(--atlas-ink)] group-hover/ftile:text-[var(--atlas-accent)] line-clamp-2 break-all leading-snug">
              {cleanPreviewText(effName) || effName}
            </span>
          </div>

          {fanOpen && hasMultiVersions && (
            <div
              onClick={(e) => e.stopPropagation()}
              className="mt-1 pt-1 border-t border-dashed border-[var(--atlas-border)] space-y-1 max-h-28 overflow-y-auto atlas-thin-scroll"
            >
              {versions!.map((ver, idx) => {
                const active = idx === safeVerIdx;
                return (
                  <button
                    key={ver.id}
                    type="button"
                    onClick={() => setVerIdx(idx)}
                    onDoubleClick={() => {
                      if (ver.abs_path && onOpenAction) {
                        onOpenAction("default_app", { path: ver.abs_path });
                      }
                    }}
                    className={`w-full text-left px-1.5 py-1 rounded text-[10px] flex items-center justify-between gap-1 transition-colors ${
                      active
                        ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                        : "hover:bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)]"
                    }`}
                  >
                    <span className="truncate">{ver.name}</span>
                    <span className="font-mono text-[9px] opacity-75 shrink-0">
                      {idx === 0 ? "最新" : ver.tag || `v${idx + 1}`}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <div className="flex items-center justify-between gap-1.5 text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
            <span className="truncate">
              {projectName ? (
                <span className="text-[var(--atlas-accent)]/90 font-medium">
                  {projectName}
                </span>
              ) : effSizeBytes !== null && effSizeBytes !== undefined ? (
                formatBytes(effSizeBytes)
              ) : (
                resolvedFmt.labelZh
              )}
            </span>
            {effMtimeIso && (
              <span className="shrink-0">{formatRelativeTime(effMtimeIso)}</span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
});
