import React, {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  Archive,
  ArrowRightFromLine,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Code2,
  ExternalLink,
  FileText,
  FolderTree,
  GitBranch,
  Layers,
  Loader2,
  MessageSquarePlus,
  RotateCcw,
  X,
  XCircle,
} from "lucide-react";
import {
  IconActionBtn,
  LanternSlideIcon,
  OrigamiNoteIcon,
  RelicBeaconIcon,
  RelicHourglassIcon,
  RelicPinIcon,
  RelicPingIcon,
  SignalCassetteIcon,
  UsageHelpPopover,
} from "./TactileUI";
import { atlasApi } from "../lib/api";
import {
  AGENT_META,
  ANCHOR_KIND_META,
  cleanPreviewText,
  compactDirLabel,
  copyToClipboard,
  dispatchCopyPathToast,
  EDGE_TYPE_LABELS,
  formatBytes,
  formatHumanSummary,
  formatNumber,
  formatRelativeTime,
  groupMultiVersionFileRecords,
  OWNERSHIP_META,
  resolveDeliverableRoleBadge,
  STATUS_META,
  type FileVersionEntry,
} from "../lib/format";
import { resolveFileFormat } from "../lib/fileFormats";
import { registerUiStateProvider } from "../lib/navHistory";
import type {
  FileRecord,
  MediaAssetRecord,
  OpenActionKind,
  ProjectActionType,
  ProjectDetailResponse,
  ProjectFilesResponse,
  ProjectFilesTab,
  ProjectSubprojectCount,
  ProjectSummary,
} from "../types/atlas";
import type {
  ListGridViewMode,
  ProjectDrawerTarget,
  SlideDeckExtended,
  ThemeMode,
} from "../types/ui";
import {
  EmptyGeometry,
  GeometricSkeleton,
  ProjectGlyph,
  Sparkline30d,
} from "./Glyphs";
import { OrganicMicroscopyDeck } from "./OrganicMicroscopyDeck";
import { KineticVersionFanList, OrganicPptDeck } from "./OrganicPptDeck";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  handleAltClickStructure,
  StructureTriggerButton,
} from "./ProjectStructurePopover";
import {
  DatasetSuiteCard,
  partitionFilesIntoSuitesAndSingles,
} from "./DatasetSuiteCard";
import {
  FileGridTile,
  UniversalViewModeToggle,
  usePersistedViewMode,
} from "./FileIconGrid";
import { summonPageQuoteSketch } from "./PageQuoteSketchOverlay";

type DrawerTab = "canonical" | "raw_data" | "drafts" | "versions" | "media" | "links";

interface ProjectDrawerProps {
  target: ProjectDrawerTarget | null;
  initialProjectSummary?: ProjectSummary | null;
  theme: ThemeMode;
  allProjects: ProjectSummary[];
  onClose: () => void;
  onSelectProject: (projectId: string) => void;
  onProjectAction: (
    projectId: string,
    action: ProjectActionType,
    snoozeDays?: number
  ) => Promise<void>;
  onOpenAction: (
    kind: OpenActionKind,
    payload: { path?: string; session_id?: string; prompt?: string }
  ) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onJumpToFolder?: (
    relPath: string,
    opts?: {
      workspaceId?: string;
      fileId?: string | null;
      fileName?: string | null;
      projectId?: string | null;
    }
  ) => void;
  onOpenMediaLightbox?: (media: MediaAssetRecord) => void;
  onOpenMediaFullscreen?: (projectId: string) => void;
  onJumpSession: (
    sessionId: string,
    coordinate?: number | null,
    anchorId?: string | null
  ) => void;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

const DRAWER_TABS: Array<{ id: DrawerTab; label: string }> = [
  { id: "canonical", label: "定稿与主要成果" },
  { id: "raw_data", label: "原始实验数据" },
  { id: "drafts", label: "AI 草稿" },
  { id: "versions", label: "旧版本与全部" },
  { id: "media", label: "电镜与PPT" },
  { id: "links", label: "关联项目与对话" },
];

const FILES_PAGE_SIZE = 30;

/* ---------------------------------------------------------------------------
 * Memoized 60/120 FPS Project File Row (<MemoProjectFileRow />)
 * --------------------------------------------------------------------------- */
interface MemoProjectFileRowProps {
  file: FileRecord;
  historyVersions?: Array<FileVersionEntry<FileRecord>>;
  rowIndex: number;
  projectName: string;
  projectId: string;
  showDirBadge: boolean;
  isSelected: boolean;
  isHighlighted: boolean;
  isBusy: boolean;
  expandedPreview: boolean;
  onSelectIndex: (idx: number) => void;
  onTogglePreview: (fileId: string) => void;
  onDecision: (
    file: FileRecord,
    decision: {
      review_state: string;
      adoption_state: string;
      reset?: boolean;
      label: string;
    }
  ) => void;
  onJumpToFolder?: (
    relPath: string,
    opts?: {
      workspaceId?: string;
      fileId?: string | null;
      fileName?: string | null;
      projectId?: string | null;
    }
  ) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenAction: (
    kind: OpenActionKind,
    payload: { path?: string; session_id?: string; prompt?: string }
  ) => void;
  registerRowEl: (fileId: string, el: HTMLDivElement | null) => void;
}

const MemoProjectFileRow = memo(function MemoProjectFileRow({
  file: canonicalFile,
  historyVersions = [],
  rowIndex,
  projectName,
  projectId,
  showDirBadge,
  isSelected,
  isHighlighted,
  isBusy,
  expandedPreview,
  onSelectIndex,
  onTogglePreview,
  onDecision,
  onJumpToFolder,
  onOpenSlides,
  onOpenAction,
  registerRowEl,
}: MemoProjectFileRowProps) {
  const [verIdx, setVerIdx] = useState(0);
  const [fanOpen, setFanOpen] = useState(false);

  const allVersions = useMemo(
    () => [
      { file: canonicalFile, tag: "最新采纳" },
      ...historyVersions,
    ],
    [canonicalFile, historyVersions]
  );
  const safeVerIdx = Math.max(0, Math.min(allVersions.length - 1, verIdx));
  const activeEntry = allVersions[safeVerIdx] ?? allVersions[0];
  const file = activeEntry.file;
  const hasMultiVersions = allVersions.length >= 2;
  const humanSummary = useMemo(
    () =>
      formatHumanSummary({
        humanSummary: file.human_summary,
        oneLineAbstract: file.one_line_abstract,
        name: file.name,
        ext: file.ext,
        relPath: file.rel_path,
        verificationTier: file.verification_tier,
        archetype: file.archetype,
        deliverableRole: file.deliverable_role,
      }),
    [
      file.human_summary,
      file.one_line_abstract,
      file.name,
      file.ext,
      file.rel_path,
      file.verification_tier,
      file.archetype,
      file.deliverable_role,
    ]
  );

  const roleBadge = useMemo(
    () =>
      resolveDeliverableRoleBadge({
        deliverableRole: file.deliverable_role,
        roleBadge: file.role_badge,
        verificationTier: file.verification_tier,
        archetype: file.archetype,
        reviewState: file.review_state,
        adoptionState: file.adoption_state,
        isCanonical: file.is_canonical,
        name: file.name,
        relPath: file.rel_path,
        humanSummary,
      }),
    [
      file.deliverable_role,
      file.role_badge,
      file.verification_tier,
      file.archetype,
      file.review_state,
      file.adoption_state,
      file.is_canonical,
      file.name,
      file.rel_path,
      humanSummary,
    ]
  );

  const resolvedFormat = useMemo(
    () => resolveFileFormat(file.name, file.ext, file.rel_path),
    [file.name, file.ext, file.rel_path]
  );
  const isAiDraft =
    file.verification_tier === "ai_draft" || file.archetype === "ai_dump";
  const isDecided =
    file.review_state === "verified" || file.review_state === "rejected";

  const handleMouseEnter = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      triggerUniversalPeek(
        {
          fileId: file.id,
          name: file.name,
          relPath: file.rel_path,
          absPath: file.abs_path,
          ext: file.ext,
          sizeBytes: file.size_bytes,
          mtimeIso: file.mtime_iso,
          projectId: file.project_id || projectId,
          projectName,
          verificationTier: file.verification_tier,
          archetype: file.archetype,
          deliverableRole: file.deliverable_role,
          roleBadge: file.role_badge,
          reviewState: file.review_state,
          adoptionState: file.adoption_state,
          isCanonical: file.is_canonical,
          humanSummary: file.human_summary,
          oneLineAbstract: file.one_line_abstract,
          extractedTextPreview: file.extracted_text_preview,
          thumbUrl: file.thumb_url,
          pageCount: file.page_count,
          // Dock Peek to the LEFT of the right-anchored drawer so it never overlaps or clips!
          preferSide: "left",
        },
        e.currentTarget
      );
    },
    [file, projectId, projectName]
  );

  return (
    <div
      ref={(el) => registerRowEl(canonicalFile.id, el)}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={() => scheduleDismissUniversalPeek()}
      onClick={(e) => {
        if (
          handleAltClickStructure(e, {
            projectId: file.project_id || projectId,
            targetFileId: file.id,
            fallbackTitle: projectName,
          })
        ) {
          return;
        }
        onSelectIndex(rowIndex);
      }}
      onDoubleClick={() => {
        if (file.ext.toLowerCase() === ".pptx") {
          onOpenSlides(file.id, 1, file.name);
        } else {
          onOpenAction("default_app", { path: file.abs_path });
        }
      }}
      className={`relative isolate rounded-[var(--atlas-radius-md)] border p-3 transition-colors cursor-pointer ${
        isSelected || isHighlighted
          ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/30"
          : roleBadge.tone === "submitted_final"
            ? "border-emerald-500/45 border-l-[3px] border-l-emerald-500 bg-[var(--atlas-surface)] hover:border-emerald-500 shadow-2xs"
            : roleBadge.tone === "ai_trash" || roleBadge.tone === "env_dep"
              ? "border-[var(--atlas-border)] bg-[var(--atlas-surface)]/70 opacity-75 hover:opacity-100"
              : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-border-strong)]"
      }`}
    >
      {allVersions.length >= 3 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[5px] translate-y-[5px] rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)]/55 bg-[var(--atlas-surface-subtle)] -z-20"
        />
      )}
      {allVersions.length >= 2 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[2.5px] translate-y-[2.5px] rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)] -z-10"
        />
      )}
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <div className="relative isolate shrink-0">
            {hasMultiVersions && (
              <div
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 translate-x-[3px] translate-y-[3px] rounded-[6px] border border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)] -z-10"
              />
            )}
            <InlineFileThumb
              fileId={file.id}
              thumbUrl={file.thumb_url}
              name={file.name}
              ext={file.ext}
              relPath={file.rel_path}
              absPath={file.abs_path}
              workspaceId={file.workspace_id}
              projectId={file.project_id || projectId}
              widthPx={56}
              heightPx={40}
            />
          </div>

          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              {roleBadge.tone === "submitted_final" && (
                <span
                  className="w-2 h-2 rounded-full bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.75)] shrink-0"
                  title="正式提交定稿"
                />
              )}
              <span className="text-xs font-semibold text-[var(--atlas-ink)] break-all">
                {file.name}
              </span>
              {roleBadge.tone === "submitted_final" && (
                <span className={`px-1.5 py-0.2 rounded-full text-[10px] ${roleBadge.className}`}>
                  {roleBadge.label}
                </span>
              )}
              {showDirBadge && (
                <span className="px-1.5 py-0.2 rounded font-mono text-[10px] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]">
                  {compactDirLabel(file.rel_path)}
                </span>
              )}
            </div>

            {/* Vernacular Chinese Human Summary ("人话一句话总结") right under filename */}
            <button
              type="button"
              onClick={(e) => {
                if (!file.extracted_text_preview) return;
                e.stopPropagation();
                onTogglePreview(file.id);
              }}
              className="mt-1 text-left text-xs text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] leading-relaxed flex items-start gap-1.5"
            >
              {isAiDraft && (
                <span className="mt-0.5 shrink-0">
                  <OrigamiNoteIcon size={13} />
                </span>
              )}
              <span>{humanSummary}</span>
            </button>

            <div className="mt-1 flex flex-wrap items-center gap-2.5 text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  const dirPath =
                    file.parent_dir ||
                    file.rel_path.split(/[\\/]/).slice(0, -1).join("/");
                  onJumpToFolder?.(dirPath, {
                    workspaceId: file.workspace_id,
                    fileId: file.id,
                    fileName: file.name,
                    projectId,
                  });
                }}
                className="font-mono truncate max-w-[300px] hover:text-[var(--atlas-accent)] hover:underline text-left"
                title="在文件夹视角定位此文件"
              >
                {file.rel_path}
              </button>
              <span>{formatBytes(file.size_bytes)}</span>
              <span>{formatRelativeTime(file.mtime_iso)}</span>
              {resolvedFormat.isPaginated && file.page_count ? (
                <span>{file.page_count} 页</span>
              ) : null}
              {hasMultiVersions && (
                <div
                  onClick={(e) => e.stopPropagation()}
                  className="inline-flex items-center gap-1"
                >
                  <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-md bg-[var(--atlas-accent-soft)]/70 border border-[var(--atlas-accent)]/35 font-mono text-[10px] text-[var(--atlas-accent)] select-none">
                    <button
                      type="button"
                      disabled={safeVerIdx <= 0}
                      onClick={() => setVerIdx((p) => Math.max(0, p - 1))}
                      className="disabled:opacity-30"
                      title="上一版本"
                    >
                      <ChevronLeft className="w-2.5 h-2.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setFanOpen((v) => !v)}
                      className="px-0.5 hover:underline"
                      title="点击展开或收拢全部版本"
                    >
                      {safeVerIdx + 1}/{allVersions.length} ·{" "}
                      {safeVerIdx === 0
                        ? `共 ${allVersions.length} 版`
                        : activeEntry.tag}
                    </button>
                    <button
                      type="button"
                      disabled={safeVerIdx >= allVersions.length - 1}
                      onClick={() =>
                        setVerIdx((p) => Math.min(allVersions.length - 1, p + 1))
                      }
                      className="disabled:opacity-30"
                      title="下一版本"
                    >
                      <ChevronRight className="w-2.5 h-2.5" />
                    </button>
                  </span>
                  <IconActionBtn
                    size="xs"
                    active={fanOpen}
                    icon={<GitBranch className="w-3 h-3" />}
                    label={fanOpen ? "收拢历史版本" : "展开历史版本"}
                    onClick={() => setFanOpen((v) => !v)}
                  />
                </div>
              )}
            </div>

            {/* Vector-Icon Persistent File Decision Controls (Hover Label Only) */}
            <div className="mt-1.5 flex flex-wrap items-center gap-1">
              {file.review_state !== "verified" && (
                <IconActionBtn
                  size="xs"
                  tone="verified"
                  disabled={isBusy}
                  icon={<Check className="w-3 h-3" />}
                  label="核定采纳"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDecision(file, {
                      review_state: "verified",
                      adoption_state: "adopted",
                      label: "核定采纳",
                    });
                  }}
                />
              )}
              {file.review_state !== "rejected" && (
                <IconActionBtn
                  size="xs"
                  tone="danger"
                  disabled={isBusy}
                  icon={<XCircle className="w-3 h-3" />}
                  label="驳回"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDecision(file, {
                      review_state: "rejected",
                      adoption_state: "rejected",
                      label: "已驳回",
                    });
                  }}
                />
              )}
              {isDecided && (
                <IconActionBtn
                  size="xs"
                  disabled={isBusy}
                  icon={<RotateCcw className="w-3 h-3" />}
                  label="撤销核定状态"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDecision(file, {
                      review_state: "unreviewed",
                      adoption_state: "proposed",
                      reset: true,
                      label: "待复核",
                    });
                  }}
                />
              )}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <StructureTriggerButton
            projectId={file.project_id || projectId}
            targetFileId={file.id}
            fallbackTitle={projectName}
          />
          <CopyPathButton
            absPath={file.abs_path}
            relPath={file.rel_path}
            fileId={file.id}
            fileName={file.name}
            workspaceId={file.workspace_id}
            projectId={file.project_id || projectId}
            label="复制路径"
          />
          {file.ext.toLowerCase() === ".pptx" && (
            <IconActionBtn
              tone="orbit"
              icon={<LanternSlideIcon size={14} />}
              label="逐页浏览 PPT"
              onClick={(e) => {
                e.stopPropagation();
                onOpenSlides(file.id, 1, file.name);
              }}
            />
          )}
          <IconActionBtn
            icon={<ExternalLink className="w-3.5 h-3.5" />}
            label="打开原文件"
            onClick={(e) => {
              e.stopPropagation();
              onOpenAction("default_app", { path: file.abs_path });
            }}
          />
          <IconActionBtn
            icon={<Code2 className="w-3.5 h-3.5" />}
            label="VS Code 打开"
            onClick={(e) => {
              e.stopPropagation();
              onOpenAction("vscode", { path: file.abs_path });
            }}
          />
        </div>
      </div>

      {fanOpen && hasMultiVersions && (
        <div
          onClick={(e) => e.stopPropagation()}
          className="mt-2.5 pt-2 border-t border-dashed border-[var(--atlas-border)] space-y-1.5"
        >
          {allVersions.map((ver, idx) => {
            const vf = ver.file;
            const active = idx === safeVerIdx;
            return (
              <div
                key={vf.id}
                onMouseEnter={(e) =>
                  triggerUniversalPeek(
                    {
                      fileId: vf.id,
                      name: vf.name,
                      relPath: vf.rel_path,
                      absPath: vf.abs_path,
                      ext: vf.ext,
                      sizeBytes: vf.size_bytes,
                      mtimeIso: vf.mtime_iso,
                      projectId: vf.project_id || projectId,
                      projectName,
                      verificationTier: vf.verification_tier,
                      humanSummary: vf.human_summary,
                      oneLineAbstract: vf.one_line_abstract,
                      thumbUrl: vf.thumb_url,
                      pageCount: vf.page_count,
                      preferSide: "left",
                    },
                    e.currentTarget
                  )
                }
                onMouseLeave={() => scheduleDismissUniversalPeek()}
                onClick={() => setVerIdx(idx)}
                className={`px-2.5 py-1.5 rounded-[7px] border flex items-center justify-between gap-2 text-xs transition-colors ${
                  active
                    ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/35 text-[var(--atlas-ink)]"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/45 hover:border-[var(--atlas-border-strong)]"
                }`}
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span className="px-1.5 py-0.2 rounded font-mono text-[9.5px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)] shrink-0">
                    {idx === 0 ? "最新" : ver.tag}
                  </span>
                  <span className="font-medium truncate">{vf.name}</span>
                  <span className="font-mono text-[10px] text-[var(--atlas-ink-muted)] shrink-0 tabular-nums">
                    {formatBytes(vf.size_bytes)} · {formatRelativeTime(vf.mtime_iso)}
                  </span>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <CopyPathButton
                    absPath={vf.abs_path}
                    relPath={vf.rel_path}
                    fileId={vf.id}
                    fileName={vf.name}
                    projectId={vf.project_id || projectId}
                    iconOnly
                    className="!w-6 !h-6 !p-0"
                  />
                  <IconActionBtn
                    size="xs"
                    icon={<ExternalLink className="w-3 h-3" />}
                    label="打开此版本"
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenAction("default_app", { path: vf.abs_path });
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {expandedPreview && file.extracted_text_preview && (
        <pre className="atlas-thin-scroll atlas-soft-row mt-2.5 p-2.5 rounded text-[11px] font-mono whitespace-pre-wrap text-[var(--atlas-ink-secondary)] max-h-48 overflow-y-auto">
          {file.extracted_text_preview}
        </pre>
      )}
    </div>
  );
});

export function ProjectDrawer({
  target,
  initialProjectSummary = null,
  theme,
  allProjects,
  onClose,
  onSelectProject,
  onProjectAction,
  onOpenAction,
  onOpenSlides,
  onJumpToFolder,
  onOpenMediaFullscreen,
  onJumpSession,
  onNotify,
}: ProjectDrawerProps) {
  const [detail, setDetail] = useState<ProjectDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<DrawerTab>("canonical");
  const [versionsScope, setVersionsScope] = useState<"all" | "historical">("all");
  const [showOpenLoops, setShowOpenLoops] = useState(false);
  const [selectedSubprojectId, setSelectedSubprojectId] = useState<string>("");
  const [subprojectItems, setSubprojectItems] = useState<ProjectSubprojectCount[]>([]);
  const [fileCounts, setFileCounts] = useState<{
    adopted: number;
    raw_data?: number;
    ai_draft: number;
    historical: number;
    all: number;
  } | null>(null);
  const [pagedFiles, setPagedFiles] = useState<ProjectFilesResponse | null>(null);
  const [pagedLoading, setPagedLoading] = useState(false);
  const [pageOffset, setPageOffset] = useState(0);
  const [selectedRowIdx, setSelectedRowIdx] = useState<number>(-1);
  const [decidingFileId, setDecidingFileId] = useState<string | null>(null);
  const [expandedClusters, setExpandedClusters] = useState<Record<string, boolean>>({});
  const [expandedDrafts, setExpandedDrafts] = useState<Record<string, boolean>>({});
  const [drawerViewMode, setDrawerViewMode] = usePersistedViewMode(
    "atlas_view_mode_drawer",
    "list"
  );
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [hourglassFlip, setHourglassFlip] = useState(0);
  const [beaconPulse, setBeaconPulse] = useState(0);
  const [copiedConvId, setCopiedConvId] = useState<string | null>(null);
  const rowElsRef = useRef<Map<string, HTMLDivElement>>(new Map());
  const pendingRestoredDrawerRef = useRef<{
    projectId: string | null;
    activeTab: DrawerTab;
    versionsScope: "all" | "historical";
    selectedSubprojectId: string;
    pageOffset: number;
    selectedRowIdx: number;
    showOpenLoops: boolean;
    expandedClusters: Record<string, boolean>;
    drawerViewMode?: ListGridViewMode;
  } | null>(null);

  const projectId = target?.projectId ?? null;
  const headerProject = detail?.project ?? initialProjectSummary ?? null;

  const drawerHistoryRef = useRef({
    projectId,
    projectName: headerProject?.name ?? null,
    activeTab,
    versionsScope,
    selectedSubprojectId,
    pageOffset,
    selectedRowIdx,
    showOpenLoops,
    expandedClusters,
    drawerViewMode,
  });
  drawerHistoryRef.current = {
    projectId,
    projectName: headerProject?.name ?? null,
    activeTab,
    versionsScope,
    selectedSubprojectId,
    pageOffset,
    selectedRowIdx,
    showOpenLoops,
    expandedClusters,
    drawerViewMode,
  };

  useEffect(() => {
    return registerUiStateProvider("projectDrawer", {
      capture: () => ({ ...drawerHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof drawerHistoryRef.current>;
        const restored = {
          projectId: snap.projectId ?? null,
          activeTab: (snap.activeTab as DrawerTab) ?? "canonical",
          versionsScope: snap.versionsScope ?? "all",
          selectedSubprojectId: snap.selectedSubprojectId ?? "",
          pageOffset: typeof snap.pageOffset === "number" ? snap.pageOffset : 0,
          selectedRowIdx:
            typeof snap.selectedRowIdx === "number" ? snap.selectedRowIdx : -1,
          showOpenLoops: Boolean(snap.showOpenLoops),
          expandedClusters: snap.expandedClusters ?? {},
          drawerViewMode:
            snap.drawerViewMode === "grid" || snap.drawerViewMode === "list"
              ? snap.drawerViewMode
              : undefined,
        };
        pendingRestoredDrawerRef.current = restored;
        setActiveTab(restored.activeTab);
        setVersionsScope(restored.versionsScope);
        setSelectedSubprojectId(restored.selectedSubprojectId);
        setPageOffset(restored.pageOffset);
        setSelectedRowIdx(restored.selectedRowIdx);
        setShowOpenLoops(restored.showOpenLoops);
        setExpandedClusters(restored.expandedClusters);
        if (restored.drawerViewMode) {
          setDrawerViewMode(restored.drawerViewMode);
        }
      },
      describeLocation: () =>
        drawerHistoryRef.current.projectId
          ? `项目：${
              drawerHistoryRef.current.projectName ||
              drawerHistoryRef.current.projectId
            }`
          : null,
    });
  }, [setDrawerViewMode]);

  const registerRowEl = useCallback((fileId: string, el: HTMLDivElement | null) => {
    if (el) rowElsRef.current.set(fileId, el);
    else rowElsRef.current.delete(fileId);
  }, []);

  const handleTogglePreview = useCallback((fileId: string) => {
    setExpandedDrafts((prev) => ({ ...prev, [fileId]: !prev[fileId] }));
  }, []);

  useEffect(() => {
    if (!target) {
      dismissUniversalPeekImmediate();
      return;
    }
    const restored = pendingRestoredDrawerRef.current;
    if (restored && restored.projectId === target.projectId) {
      pendingRestoredDrawerRef.current = null;
      setActiveTab(restored.activeTab);
      setVersionsScope(restored.versionsScope);
      setSelectedSubprojectId(restored.selectedSubprojectId);
      setShowOpenLoops(restored.showOpenLoops);
      setPageOffset(restored.pageOffset);
      setSelectedRowIdx(restored.selectedRowIdx);
      setExpandedClusters(restored.expandedClusters);
      return;
    }
    pendingRestoredDrawerRef.current = null;
    setActiveTab(target.initialTab ?? "canonical");
    setVersionsScope("all");
    setSelectedSubprojectId("");
    setSubprojectItems([]);
    setShowOpenLoops(false);
    setPageOffset(0);
    setSelectedRowIdx(-1);
    setPagedFiles(null);
    setFileCounts(null);
    setExpandedClusters({});
    setExpandedDrafts({});
  }, [target]);

  const activeApiFileTab: ProjectFilesTab | null =
    activeTab === "canonical"
      ? "adopted"
      : activeTab === "raw_data"
        ? "raw_data"
        : activeTab === "drafts"
          ? "ai_draft"
          : activeTab === "versions"
            ? versionsScope
            : null;

  const fetchPagedProjectFiles = useCallback(
    async (
      pid: string,
      tab: ProjectFilesTab,
      subId: string,
      offset: number,
      highlightId?: string | null
    ) => {
      setPagedLoading(true);
      try {
        const res = await atlasApi.getProjectFiles(pid, {
          tab,
          subproject_id: subId || undefined,
          limit: FILES_PAGE_SIZE,
          offset,
          highlight_file_id: highlightId ?? undefined,
        });
        setPagedFiles(res);
        if (res.counts) setFileCounts(res.counts);
        if (res.subprojects && res.subprojects.length > 0) {
          setSubprojectItems(res.subprojects);
        }
      } catch {
        setPagedFiles(null);
      } finally {
        setPagedLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    if (!projectId || !activeApiFileTab) return;
    setSelectedRowIdx(-1);
    void fetchPagedProjectFiles(
      projectId,
      activeApiFileTab,
      selectedSubprojectId,
      pageOffset,
      target?.highlightFileId ?? null
    );
  }, [
    projectId,
    activeApiFileTab,
    selectedSubprojectId,
    pageOffset,
    target?.highlightFileId,
    fetchPagedProjectFiles,
  ]);

  useEffect(() => {
    if (!projectId || activeApiFileTab !== null || fileCounts !== null) return;
    atlasApi
      .getProjectFiles(projectId, {
        tab: "adopted",
        subproject_id: selectedSubprojectId || undefined,
        limit: 1,
        offset: 0,
      })
      .then((res) => {
        if (res.counts) setFileCounts(res.counts);
        if (res.subprojects && res.subprojects.length > 0) {
          setSubprojectItems(res.subprojects);
        }
      })
      .catch(() => {
        // Optional progressive enhancement
      });
  }, [projectId, activeApiFileTab, selectedSubprojectId, fileCounts]);

  const handleFileDecision = useCallback(
    async (
      file: FileRecord,
      decision: {
        review_state: string;
        adoption_state: string;
        reset?: boolean;
        label: string;
      }
    ) => {
      setDecidingFileId(file.id);
      try {
        const res = await atlasApi.postFileDecision(file.id, {
          review_state: decision.review_state,
          adoption_state: decision.adoption_state,
          reset: decision.reset,
        });
        if (res && res.ok === false) {
          throw new Error("服务端拒绝了该文件核定状态更新");
        }
        onNotify("success", `已更新「${file.name}」为${decision.label}`);
        setPagedFiles((prev) =>
          prev
            ? {
                ...prev,
                items: prev.items.map((item) =>
                  item.id === file.id
                    ? {
                        ...item,
                        review_state: res.review_state ?? decision.review_state,
                        adoption_state: res.adoption_state ?? decision.adoption_state,
                        is_canonical:
                          res.is_canonical ??
                          (decision.reset ? false : decision.adoption_state === "adopted"),
                      }
                    : item
                ),
              }
            : prev
        );
        if (projectId && activeApiFileTab) {
          void fetchPagedProjectFiles(
            projectId,
            activeApiFileTab,
            selectedSubprojectId,
            pageOffset,
            target?.highlightFileId ?? null
          );
        }
      } catch (err) {
        onNotify(
          "error",
          "更新文件核定状态失败",
          err instanceof Error ? err.message : "请检查网络或服务端状态"
        );
      } finally {
        setDecidingFileId(null);
      }
    },
    [
      onNotify,
      projectId,
      activeApiFileTab,
      selectedSubprojectId,
      pageOffset,
      target?.highlightFileId,
      fetchPagedProjectFiles,
    ]
  );

  useEffect(() => {
    if (!projectId) {
      setDetail(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    atlasApi
      .getProjectDetail(projectId)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "加载课题详情失败");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  const parentId =
    detail?.project.parent_id ?? initialProjectSummary?.parent_id ?? null;
  const parentProject = parentId ? projectMap.get(parentId) ?? null : null;

  // Merge Umbrella subprojects from `/files` (`subprojectItems`) + `detail.children`
  const umbrellaSubprojects: ProjectSubprojectCount[] = useMemo(() => {
    if (subprojectItems.length > 0) {
      return subprojectItems.map((sp) => {
        const matchedProj = projectMap.get(sp.id);
        return {
          ...sp,
          short_label: sp.short_label || matchedProj?.short_label || sp.name,
          count: sp.count ?? sp.file_count ?? matchedProj?.file_count,
        };
      });
    }
    if (detail && detail.children.length > 0) {
      return detail.children.map((ch) => ({
        id: ch.id,
        name: ch.name,
        short_label: ch.short_label,
        count: ch.file_count,
      }));
    }
    return [];
  }, [subprojectItems, detail, projectMap]);

  const {
    adoptedFiles,
    aiDraftFiles,
    duplicateNameSet,
    projectConceptEdges,
  } = useMemo(() => {
    if (!detail) {
      return {
        adoptedFiles: [] as FileRecord[],
        aiDraftFiles: [] as FileRecord[],
        duplicateNameSet: new Set<string>(),
        projectConceptEdges: [] as NonNullable<ProjectDetailResponse>["edges"],
      };
    }

    const isSubmittedPriority = (f: FileRecord): number => {
      const nl = f.name.toLowerCase();
      if (/final\s*thesis|学位论文.*定稿/.test(nl)) return 100;
      if (/inform\s*student\s*thesis\s*sub|advisor'?s?\s*approval/.test(nl)) return 95;
      if (f.adoption_state === "submitted" || f.deliverable_role === "submitted_final") {
        return 90;
      }
      if (f.review_state === "verified") return 75;
      return 0;
    };

    const isMirroredConfigDoc = (f: FileRecord): boolean => {
      const rp = (f.rel_path || "").replace(/\\/g, "/").toLowerCase();
      const nm = f.name.toLowerCase();
      return (
        nm === "skill.md" ||
        rp.includes("/.agents/") ||
        rp.startsWith(".agents/") ||
        rp.includes("/.claude/") ||
        rp.includes("/.codex/") ||
        rp.includes("/skills/") ||
        rp.includes(".dist-info")
      );
    };

    const merged = new Map<string, FileRecord>();
    for (const f of detail.canonical_files) merged.set(f.id, f);
    for (const f of detail.recent_files) {
      if (!merged.has(f.id)) merged.set(f.id, f);
    }
    const all = Array.from(merged.values());

    const nameCounts = new Map<string, number>();
    for (const f of all) {
      const key = f.name.toLowerCase();
      nameCounts.set(key, (nameCounts.get(key) ?? 0) + 1);
    }
    const dupSet = new Set<string>();
    for (const [k, cnt] of nameCounts) {
      if (cnt > 1) dupSet.add(k);
    }

    const sortRealScientificFirst = (a: FileRecord, b: FileRecord) => {
      const aSub = isSubmittedPriority(a);
      const bSub = isSubmittedPriority(b);
      if (aSub !== bSub) return bSub - aSub;
      const aMirror = isMirroredConfigDoc(a) ? 1 : 0;
      const bMirror = isMirroredConfigDoc(b) ? 1 : 0;
      if (aMirror !== bMirror) return aMirror - bMirror;
      if (a.is_canonical !== b.is_canonical) return a.is_canonical ? -1 : 1;
      if (a.verify_weight !== b.verify_weight) return b.verify_weight - a.verify_weight;
      return (b.mtime_iso || "").localeCompare(a.mtime_iso || "");
    };

    const drafts = all
      .filter((f) => f.verification_tier === "ai_draft" || f.archetype === "ai_dump")
      .sort(sortRealScientificFirst);

    const adopted = [
      ...detail.canonical_files,
      ...detail.recent_files.filter(
        (f) =>
          !detail.canonical_files.some((c) => c.id === f.id) &&
          f.verification_tier !== "ai_draft" &&
          f.archetype !== "ai_dump" &&
          f.verification_tier !== "superseded"
      ),
    ].sort(sortRealScientificFirst);

    const filteredEdges = detail.edges.filter((edge) => {
      const otherId =
        edge.source_id === detail.project.id ? edge.target_id : edge.source_id;
      const otherKind =
        edge.source_id === detail.project.id ? edge.target_kind : edge.source_kind;
      return otherKind === "project" || otherKind === "concept" || projectMap.has(otherId);
    });

    return {
      adoptedFiles: adopted,
      aiDraftFiles: drafts,
      duplicateNameSet: dupSet,
      projectConceptEdges: filteredEdges,
    };
  }, [detail, projectMap]);

  // Active visible file list for keyboard navigation (↑ / ↓ + live Peek + Ctrl+C + Enter)
  const currentVisibleFiles: FileRecord[] = useMemo(() => {
    if (!activeApiFileTab) return [];
    if (pagedFiles && pagedFiles.tab === activeApiFileTab) {
      return pagedFiles.highlighted_file &&
        !pagedFiles.items.some((f) => f.id === pagedFiles.highlighted_file?.id)
        ? [pagedFiles.highlighted_file, ...pagedFiles.items]
        : pagedFiles.items;
    }
    if (activeTab === "canonical") return adoptedFiles;
    if (activeTab === "drafts") return aiDraftFiles;
    return [];
  }, [activeApiFileTab, pagedFiles, activeTab, adoptedFiles, aiDraftFiles]);

  useEffect(() => {
    if (!projectId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        // Only close drawer if ProjectStructurePopover is not open on top
        if (!document.querySelector("[data-project-structure-popover='true']")) {
          onClose();
        }
        return;
      }

      const targetEl = e.target as HTMLElement | null;
      if (
        targetEl instanceof HTMLInputElement ||
        targetEl instanceof HTMLTextAreaElement ||
        targetEl?.isContentEditable
      ) {
        return;
      }
      if (currentVisibleFiles.length === 0) return;

      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const nextIdx =
          e.key === "ArrowDown"
            ? Math.min(currentVisibleFiles.length - 1, selectedRowIdx + 1)
            : Math.max(0, selectedRowIdx <= 0 ? 0 : selectedRowIdx - 1);
        setSelectedRowIdx(nextIdx);
        const f = currentVisibleFiles[nextIdx];
        if (f) {
          const rowEl = rowElsRef.current.get(f.id) ?? null;
          rowEl?.scrollIntoView({ block: "nearest" });
          if (rowEl) {
            triggerUniversalPeek(
              {
                fileId: f.id,
                name: f.name,
                relPath: f.rel_path,
                absPath: f.abs_path,
                ext: f.ext,
                sizeBytes: f.size_bytes,
                mtimeIso: f.mtime_iso,
                projectId: f.project_id || projectId,
                projectName: detail?.project.name ?? projectId,
                verificationTier: f.verification_tier,
                archetype: f.archetype,
                deliverableRole: f.deliverable_role,
                roleBadge: f.role_badge,
                reviewState: f.review_state,
                adoptionState: f.adoption_state,
                isCanonical: f.is_canonical,
                humanSummary: f.human_summary,
                oneLineAbstract: f.one_line_abstract,
                extractedTextPreview: f.extracted_text_preview,
                thumbUrl: f.thumb_url,
                pageCount: f.page_count,
                preferSide: "left",
              },
              rowEl,
              { immediate: true }
            );
          }
        }
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c") {
        const textSelection = window.getSelection()?.toString() ?? "";
        if (textSelection.trim().length > 0) return;
        const selFile =
          selectedRowIdx >= 0 ? currentVisibleFiles[selectedRowIdx] : null;
        if (selFile?.abs_path) {
          e.preventDefault();
          void copyToClipboard(selFile.abs_path).then((ok) => {
            if (ok) dispatchCopyPathToast(selFile.abs_path);
          });
        }
      } else if (e.key === "Enter" && selectedRowIdx >= 0) {
        const selFile = currentVisibleFiles[selectedRowIdx];
        if (selFile) {
          e.preventDefault();
          if (selFile.ext.toLowerCase() === ".pptx") {
            onOpenSlides(selFile.id, 1, selFile.name);
          } else {
            onOpenAction("default_app", { path: selFile.abs_path });
          }
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    projectId,
    onClose,
    currentVisibleFiles,
    selectedRowIdx,
    detail?.project.name,
    onOpenSlides,
    onOpenAction,
  ]);

  const handleAction = async (action: ProjectActionType, snoozeDays?: number) => {
    if (!projectId) return;
    setBusyAction(action);
    setDetail((prev) => {
      if (!prev) return prev;
      const nextProj = { ...prev.project };
      if (action === "pin") nextProj.is_pinned = true;
      else if (action === "unpin") nextProj.is_pinned = false;
      else if (action === "resume") nextProj.status = "active";
      else if (action === "shelve") {
        nextProj.status = "dormant";
        nextProj.is_pinned = false;
      } else if (action === "archive") nextProj.status = "archived";
      return { ...prev, project: nextProj };
    });
    try {
      await onProjectAction(projectId, action, snoozeDays);
      const refreshed = await atlasApi.getProjectDetail(projectId);
      setDetail(refreshed);
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <AnimatePresence>
      {target && (
        <div className="fixed inset-0 z-[70] flex justify-end">
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/35 backdrop-blur-[2px]"
          />

          {/* Slide-Over Panel */}
          <motion.aside
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 360, damping: 34 }}
            style={{ backgroundColor: theme === "dark" ? "#0F1622" : "#FFFFFF" }}
            className="relative z-10 w-full max-w-3xl h-full border-l border-[var(--atlas-border-strong)] shadow-2xl flex flex-col overflow-hidden"
            aria-label="课题深度抽屉"
          >
            <div
              data-atlas-scroll-id="project-drawer-body"
              className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto"
            >
              {/* Compact Header */}
              <div className="px-5 py-3.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/65">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-start gap-3 min-w-0">
                    {headerProject ? (
                      <ProjectGlyph
                        projectId={headerProject.id}
                        projectName={headerProject.name}
                        status={headerProject.status}
                        ownership={headerProject.ownership}
                        verifyTier={headerProject.verify_tier}
                        isUmbrella={
                          umbrellaSubprojects.length > 0 ||
                          allProjects.some((p) => p.parent_id === headerProject.id)
                        }
                        isResurface={headerProject.status === "dormant"}
                        isPinned={headerProject.is_pinned}
                        size={40}
                      />
                    ) : (
                      <div className="w-10 h-10 rounded-full bg-[var(--atlas-surface-subtle)] animate-pulse shrink-0" />
                    )}

                    <div className="min-w-0">
                      {parentProject && (
                        <button
                          type="button"
                          onClick={() => onSelectProject(parentProject.id)}
                          className="inline-flex items-center gap-1 text-[11px] text-[var(--atlas-accent)] hover:underline mb-0.5"
                        >
                          <Layers className="w-3 h-3" />
                          {parentProject.name}
                          <ChevronRight className="w-3 h-3" />
                        </button>
                      )}

                      <h2 className="text-base font-semibold text-[var(--atlas-ink)] leading-snug">
                        {headerProject?.name ?? projectId}
                      </h2>

                      {headerProject && (
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          <span
                            className="px-2 py-0.5 rounded-full text-[10px] font-medium"
                            style={{
                              backgroundColor:
                                STATUS_META[headerProject.status]?.softVar ??
                                "var(--atlas-surface-subtle)",
                              color:
                                STATUS_META[headerProject.status]?.colorVar ??
                                "var(--atlas-ink-secondary)",
                            }}
                          >
                            {STATUS_META[headerProject.status]?.label ??
                              headerProject.status}
                          </span>
                          <span className="px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]">
                            {OWNERSHIP_META[headerProject.ownership]?.label ??
                              headerProject.ownership}
                          </span>
                          <span className="text-[11px] tabular-nums text-[var(--atlas-ink-muted)]">
                            更新于 {formatRelativeTime(headerProject.last_activity_at)}
                          </span>
                          <Sparkline30d
                            values={headerProject.sparkline_30d}
                            width={54}
                            height={14}
                          />
                        </div>
                      )}
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={onClose}
                    className="p-1.5 rounded-md text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)]"
                    title="关闭抽屉 Esc"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                {/* Controls Toolbar (Vector-Icon Secondary Actions + ? Help) */}
                {detail && (
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <StructureTriggerButton
                        projectId={detail.project.id}
                        fallbackTitle={detail.project.name}
                        label="课题空间结构"
                      />

                      <IconActionBtn
                        tone="orbit"
                        icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
                        label="引用此课题页问 AI / 手绘批注"
                        onClick={() =>
                          summonPageQuoteSketch({
                            surface: "project_drawer",
                            surface_label_zh: "项目文件清单抽屉",
                            project_id: detail.project.id,
                            project_name: detail.project.name,
                            ui_component_path:
                              "frontend/src/components/ProjectDrawer.tsx",
                            extra_summary: `当前标签页：${activeTab}，共 ${detail.project.file_count} 项文件`,
                          })
                        }
                      />

                      <IconActionBtn
                        tone="accent"
                        active={detail.project.is_pinned}
                        disabled={busyAction !== null}
                        icon={
                          busyAction === "pin" || busyAction === "unpin" ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <RelicPinIcon pinned={detail.project.is_pinned} size={14} />
                          )
                        }
                        label={detail.project.is_pinned ? "取消置顶" : "置顶课题"}
                        onClick={() =>
                          void handleAction(detail.project.is_pinned ? "unpin" : "pin")
                        }
                      />

                      {detail.project.status !== "active" && (
                        <IconActionBtn
                          tone="orbit"
                          disabled={busyAction !== null}
                          icon={
                            busyAction === "resume" ? (
                              <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            ) : (
                              <RelicBeaconIcon pulseKey={beaconPulse} size={14} />
                            )
                          }
                          label="移回正在做的项目"
                          onClick={() => {
                            setBeaconPulse((p) => p + 1);
                            void handleAction("resume");
                          }}
                        />
                      )}

                      {detail.project.status !== "dormant" && (
                        <IconActionBtn
                          disabled={busyAction !== null}
                          icon={
                            busyAction === "shelve" ? (
                              <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            ) : (
                              <ArrowRightFromLine className="w-3.5 h-3.5" />
                            )
                          }
                          label="移至右侧旧项目"
                          onClick={() => void handleAction("shelve")}
                        />
                      )}

                      <IconActionBtn
                        disabled={busyAction !== null}
                        icon={
                          busyAction === "snooze" ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <RelicHourglassIcon flipCount={hourglassFlip} size={14} />
                          )
                        }
                        label="延后 14 天"
                        onClick={() => {
                          setHourglassFlip((f) => f + 1);
                          void handleAction("snooze", 14);
                        }}
                      />

                      <IconActionBtn
                        disabled={busyAction !== null}
                        icon={
                          busyAction === "archive" ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <Archive className="w-3.5 h-3.5" />
                          )
                        }
                        label="归档课题"
                        onClick={() => void handleAction("archive")}
                      />
                    </div>

                    <UsageHelpPopover
                      items={[
                        "↑ / ↓ 键快速浏览文件并联动大图预览",
                        "Ctrl + C 复制当前选中文件的完整路径",
                        "Enter 或双击文件行直接用默认程序打开",
                        "Alt + 点击任意文件行查看在项目中的位置",
                        "Alt + 滚轮在数据序列卡上切换成图 / 脚本 / 原表",
                      ]}
                    />
                  </div>
                )}
              </div>

              {/* Compact Summary, Mapped Paths & Collapsible Open Loops (Keeps #1 Deliverable Above the Fold!) */}
              {detail &&
                (detail.project.summary ||
                  detail.project.open_loops.length > 0 ||
                  detail.paths.length > 0) && (
                  <div className="px-5 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)] space-y-1.5">
                    {detail.project.summary && (
                      <p className="text-xs leading-relaxed text-[var(--atlas-ink-secondary)] line-clamp-2">
                        {detail.project.summary}
                      </p>
                    )}

                    <div className="flex flex-wrap items-center justify-between gap-2">
                      {detail.paths.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-[10px] text-[var(--atlas-ink-muted)]">
                            映射目录:
                          </span>
                          {detail.paths.slice(0, 3).map((p) => (
                            <button
                              key={p.id}
                              type="button"
                              onClick={() =>
                                onJumpToFolder?.(p.rel_path || "", {
                                  workspaceId:
                                    p.workspace_id || detail.project.workspace_id,
                                  projectId: detail.project.id,
                                })
                              }
                              title="在文件夹视角展开并定位此目录"
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
                            >
                              <FolderTree className="w-2.5 h-2.5 shrink-0" />
                              <span>{p.rel_path || "/"}</span>
                            </button>
                          ))}
                        </div>
                      )}

                      {detail.project.open_loops.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setShowOpenLoops((v) => !v)}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] hover:opacity-90"
                        >
                          <span>待闭环问题 ({detail.project.open_loops.length})</span>
                          {showOpenLoops ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                        </button>
                      )}
                    </div>

                    {showOpenLoops && detail.project.open_loops.length > 0 && (
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1">
                        {detail.project.open_loops.slice(0, 4).map((loop, idx) => (
                          <div
                            key={idx}
                            className="px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-orbit)]/30 bg-[var(--atlas-orbit-soft)]/50 text-[11px] leading-snug text-[var(--atlas-ink)]"
                          >
                            {cleanPreviewText(loop)}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

              {/* Umbrella Subproject Filter Strip (`全部子项目` / Subproject A / Subproject B / ...) */}
              {umbrellaSubprojects.length > 0 && (
                <div className="px-5 py-2 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/45 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] font-medium text-[var(--atlas-ink-muted)] mr-0.5">
                    子课题范围:
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedSubprojectId("");
                      setPageOffset(0);
                    }}
                    className={`px-2.5 py-1 rounded-full text-[11px] transition-colors ${
                      selectedSubprojectId === ""
                        ? "bg-[var(--atlas-accent)] text-white font-semibold shadow-2xs"
                        : "bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]"
                    }`}
                  >
                    全部子课题
                  </button>
                  {umbrellaSubprojects.map((sp) => {
                    const active = selectedSubprojectId === sp.id;
                    const countVal = sp.adopted_count ?? sp.count ?? sp.file_count;
                    return (
                      <div key={sp.id} className="inline-flex items-center">
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedSubprojectId(sp.id);
                            setPageOffset(0);
                          }}
                          className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-l-full text-[11px] border transition-colors ${
                            active
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]"
                          }`}
                        >
                          <span>{sp.short_label || sp.name}</span>
                          {countVal !== undefined && (
                            <span className="font-mono text-[10px] opacity-75 tabular-nums">
                              {formatNumber(countVal)}
                            </span>
                          )}
                        </button>
                        <button
                          type="button"
                          onClick={() => onSelectProject(sp.id)}
                          title={`单独打开子课题：${sp.name}`}
                          className="px-1.5 py-1 rounded-r-full text-[11px] border border-l-0 border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)]"
                        >
                          <ArrowUpRight className="w-3 h-3" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Sticky Deliverable-Tier & Modality Tabs */}
              <div
                style={{ backgroundColor: theme === "dark" ? "#0F1622" : "#FFFFFF" }}
                className="sticky top-0 z-20 flex items-center gap-0.5 px-5 border-b border-[var(--atlas-border)] overflow-x-auto"
              >
                {DRAWER_TABS.map((tab) => {
                  const active = activeTab === tab.id;
                  const badgeCount =
                    tab.id === "canonical"
                      ? fileCounts?.adopted ?? adoptedFiles.length
                      : tab.id === "raw_data"
                        ? fileCounts?.raw_data ?? 0
                        : tab.id === "drafts"
                          ? fileCounts?.ai_draft ?? aiDraftFiles.length
                          : tab.id === "versions"
                            ? fileCounts?.all ?? detail?.project.file_count ?? 0
                            : tab.id === "media"
                              ? (detail?.media_highlights.length ?? 0) +
                                (detail?.slide_decks.length ?? 0)
                              : (detail?.conversations.length ?? 0) +
                                projectConceptEdges.length;

                  return (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => {
                        setActiveTab(tab.id);
                        setPageOffset(0);
                      }}
                      className={`relative px-2.5 py-2.5 text-xs whitespace-nowrap transition-colors ${
                        active
                          ? "text-[var(--atlas-ink)] font-semibold"
                          : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                      }`}
                    >
                      <span>{tab.label}</span>
                      {detail && badgeCount > 0 && (
                        <span className="ml-1 text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
                          {formatNumber(badgeCount)}
                        </span>
                      )}
                      {active && (
                        <motion.span
                          layoutId="drawer-tab-underline"
                          transition={{ type: "spring", stiffness: 380, damping: 30 }}
                          className="absolute left-2 right-2 bottom-0 h-0.5 rounded-full bg-[var(--atlas-accent)]"
                        />
                      )}
                    </button>
                  );
                })}
              </div>

              {/* Tab Content */}
              <div className="p-5 space-y-3">
                {loading && <GeometricSkeleton rows={4} />}

                {error && !loading && (
                  <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] p-4 text-xs text-[var(--atlas-danger)]">
                    {error}
                  </div>
                )}

                {/* Unified Paginated File List Renderer for: 核心与定稿 / 实验与表征原件 / AI草稿与过程记录 / 历史迭代与全部 */}
                {!loading &&
                  detail &&
                  activeApiFileTab !== null &&
                  (() => {
                    const usePaged =
                      pagedFiles !== null && pagedFiles.tab === activeApiFileTab;
                    // R07: Never render DatasetSuiteCard inside AI 草稿 tab
                    const { suites: activeSuites, singleFiles: partitionedSingles } =
                      activeTab === "drafts"
                        ? { suites: [], singleFiles: currentVisibleFiles }
                        : partitionFilesIntoSuitesAndSingles(
                            currentVisibleFiles,
                            usePaged ? pagedFiles.data_suites : null,
                            detail.project.id
                          );

                    // R08: Pin submitted_final deliverables ABOVE DatasetSuiteCard!
                    const isPinnedFinalDeliverable = (f: FileRecord): boolean => {
                      const nl = f.name.toLowerCase();
                      if (
                        /final\s*thesis|inform\s*student\s*thesis\s*sub|advisor'?s?\s*approval/.test(
                          nl
                        )
                      ) {
                        return true;
                      }
                      if (
                        f.adoption_state === "submitted" ||
                        f.deliverable_role === "submitted_final"
                      ) {
                        return true;
                      }
                      const badge = resolveDeliverableRoleBadge({
                        deliverableRole: f.deliverable_role,
                        roleBadge: f.role_badge,
                        verificationTier: f.verification_tier,
                        archetype: f.archetype,
                        reviewState: f.review_state,
                        adoptionState: f.adoption_state,
                        isCanonical: f.is_canonical,
                        name: f.name,
                        relPath: f.rel_path,
                      });
                      return badge.tone === "submitted_final";
                    };

                    const pinnedSubmittedRaw =
                      activeTab === "drafts"
                        ? []
                        : partitionedSingles.filter(isPinnedFinalDeliverable);
                    const regularVisibleRaw =
                      activeTab === "drafts"
                        ? partitionedSingles
                        : partitionedSingles.filter((f) => !isPinnedFinalDeliverable(f));

                    const shouldGroupVersions = !(
                      activeTab === "versions" && versionsScope === "historical"
                    );
                    const pinnedGroups = shouldGroupVersions
                      ? groupMultiVersionFileRecords(pinnedSubmittedRaw, {
                          preserveFirstAppearOrder: true,
                        })
                      : pinnedSubmittedRaw.map((f) => ({
                          key: f.id,
                          canonical: f,
                          history: [] as Array<FileVersionEntry<FileRecord>>,
                          isConflictGroup: false,
                          isDuplicateGroup: false,
                        }));
                    const regularGroups = shouldGroupVersions
                      ? groupMultiVersionFileRecords(regularVisibleRaw, {
                          preserveFirstAppearOrder: true,
                        })
                      : regularVisibleRaw.map((f) => ({
                          key: f.id,
                          canonical: f,
                          history: [] as Array<FileVersionEntry<FileRecord>>,
                          isConflictGroup: false,
                          isDuplicateGroup: false,
                        }));

                    const pinnedSubmittedFinals = pinnedGroups.map((g) => g.canonical);
                    const regularVisibleFiles = regularGroups.map((g) => g.canonical);
                    const visibleGroups = [...pinnedGroups, ...regularGroups];
                    const visibleFiles = [
                      ...pinnedSubmittedFinals,
                      ...regularVisibleFiles,
                    ];

                    const pageNameCounts = new Map<string, number>();
                    for (const vf of visibleFiles) {
                      const key = vf.name.toLowerCase();
                      pageNameCounts.set(key, (pageNameCounts.get(key) ?? 0) + 1);
                    }

                    const totalItems = usePaged
                      ? pagedFiles.total
                      : visibleFiles.length;
                    const currentPage = Math.floor(pageOffset / FILES_PAGE_SIZE) + 1;
                    const totalPages = Math.max(
                      1,
                      Math.ceil(totalItems / FILES_PAGE_SIZE)
                    );

                    const emptyHints: Record<ProjectFilesTab, { title: string; sub: string }> = {
                      adopted: {
                        title: "当前范围暂无定稿与主要成果",
                        sub: "可切换至「原始实验数据」或「旧版本与全部」浏览实验数据与全部文件。",
                      },
                      raw_data: {
                        title: "当前范围暂无原始实验数据",
                        sub: "原始电镜图（TIFF/EMD/H5OINA）与测温/计算 CSV 会自动归类于此，不遮挡论文定稿。",
                      },
                      ai_draft: {
                        title: "当前范围暂无 AI 草稿",
                        sub: "第三方开源库与环境依赖已自动从 AI 草稿中排除。",
                      },
                      historical: {
                        title: "当前范围暂无旧版本文件",
                        sub: "可切换至「全部文件」浏览该项目所有已收录文件。",
                      },
                      all: {
                        title: "当前分类下暂无文件",
                        sub: "可切换至「全部子项目」或「文件夹」浏览完整目录。",
                      },
                    };

                    return (
                      <div className="space-y-2.5" data-calm-zone="true">
                        {/* Sub-header controls bar */}
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--atlas-ink-muted)]">
                          {activeTab === "versions" ? (
                            <div className="inline-flex items-center gap-1 rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                              {(
                                [
                                  {
                                    id: "all" as const,
                                    label: `全部文件 (${formatNumber(
                                      fileCounts?.all ?? detail.project.file_count
                                    )})`,
                                  },
                                  {
                                    id: "historical" as const,
                                    label: `仅看旧版本 (${formatNumber(
                                      fileCounts?.historical ?? 0
                                    )})`,
                                  },
                                ] as const
                              ).map((opt) => (
                                <button
                                  key={opt.id}
                                  type="button"
                                  onClick={() => {
                                    setVersionsScope(opt.id);
                                    setPageOffset(0);
                                  }}
                                  className={`px-2.5 py-0.5 rounded-full tabular-nums transition-colors ${
                                    versionsScope === opt.id
                                      ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium border border-[var(--atlas-border-strong)]"
                                      : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                                  }`}
                                >
                                  {opt.label}
                                </button>
                              ))}
                            </div>
                          ) : (
                            <span className="tabular-nums">
                              共{" "}
                              <strong className="font-mono text-[var(--atlas-ink)]">
                                {formatNumber(totalItems)}
                              </strong>{" "}
                              项
                            </span>
                          )}

                          <div className="flex items-center gap-2">
                            {pagedLoading && (
                              <span className="inline-flex items-center gap-1 text-[10px]">
                                <Loader2 className="w-3 h-3 animate-spin" /> 载入中…
                              </span>
                            )}
                            <UniversalViewModeToggle
                              value={drawerViewMode}
                              onChange={setDrawerViewMode}
                            />
                          </div>
                        </div>

                        {activeSuites.length === 0 &&
                        visibleFiles.length === 0 &&
                        !pagedLoading ? (
                          <EmptyGeometry
                            title={emptyHints[activeApiFileTab].title}
                            subtitle={emptyHints[activeApiFileTab].sub}
                          />
                        ) : drawerViewMode === "grid" ? (
                          <div className="space-y-3">
                            {activeSuites.length === 0 ? (
                              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                                {visibleGroups.map((grp, idx) => {
                                  const file = grp.canonical;
                                  return (
                                    <FileGridTile
                                      key={grp.key}
                                      fileId={file.id}
                                      name={file.name}
                                      ext={file.ext}
                                      relPath={file.rel_path}
                                      absPath={file.abs_path}
                                      workspaceId={file.workspace_id}
                                      projectId={file.project_id || detail.project.id}
                                      projectName={detail.project.name}
                                      sizeBytes={file.size_bytes}
                                      mtimeIso={file.mtime_iso}
                                      pageCount={file.page_count}
                                      thumbUrl={file.thumb_url}
                                      verificationTier={file.verification_tier}
                                      archetype={file.archetype}
                                      deliverableRole={file.deliverable_role}
                                      roleBadge={file.role_badge}
                                      reviewState={file.review_state}
                                      adoptionState={file.adoption_state}
                                      isCanonical={file.is_canonical}
                                      humanSummary={file.human_summary}
                                      oneLineAbstract={file.one_line_abstract}
                                      extractedTextPreview={file.extracted_text_preview}
                                      historyCount={grp.history.length}
                                      versions={
                                        grp.history.length > 0
                                          ? [
                                              { ...grp.canonical, tag: "最新采纳" },
                                              ...grp.history.map((h) => ({
                                                ...h.file,
                                                tag: h.tag,
                                              })),
                                            ]
                                          : undefined
                                      }
                                      hasConflict={grp.isConflictGroup}
                                      isSelected={idx === selectedRowIdx}
                                      isHighlighted={
                                        target.highlightFileId === file.id ||
                                        grp.history.some(
                                          (h) => h.file.id === target.highlightFileId
                                        )
                                      }
                                      preferPeekSide="left"
                                      onSelect={() => setSelectedRowIdx(idx)}
                                      onOpenSlides={onOpenSlides}
                                      onOpenAction={onOpenAction}
                                      registerEl={registerRowEl}
                                    />
                                  );
                                })}
                              </div>
                            ) : (
                              <>
                                {pinnedGroups.length > 0 && (
                                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                                    {pinnedGroups.map((grp, idx) => {
                                      const file = grp.canonical;
                                      return (
                                        <FileGridTile
                                          key={grp.key}
                                          fileId={file.id}
                                          name={file.name}
                                          ext={file.ext}
                                          relPath={file.rel_path}
                                          absPath={file.abs_path}
                                          workspaceId={file.workspace_id}
                                          projectId={file.project_id || detail.project.id}
                                          projectName={detail.project.name}
                                          sizeBytes={file.size_bytes}
                                          mtimeIso={file.mtime_iso}
                                          pageCount={file.page_count}
                                          thumbUrl={file.thumb_url}
                                          verificationTier={file.verification_tier}
                                          archetype={file.archetype}
                                          deliverableRole={file.deliverable_role}
                                          roleBadge={file.role_badge}
                                          reviewState={file.review_state}
                                          adoptionState={file.adoption_state}
                                          isCanonical={file.is_canonical}
                                          humanSummary={file.human_summary}
                                          oneLineAbstract={file.one_line_abstract}
                                          extractedTextPreview={file.extracted_text_preview}
                                          historyCount={grp.history.length}
                                          versions={
                                            grp.history.length > 0
                                              ? [
                                                  { ...grp.canonical, tag: "最新采纳" },
                                                  ...grp.history.map((h) => ({
                                                    ...h.file,
                                                    tag: h.tag,
                                                  })),
                                                ]
                                              : undefined
                                          }
                                          hasConflict={grp.isConflictGroup}
                                          isSelected={idx === selectedRowIdx}
                                          isHighlighted={
                                            target.highlightFileId === file.id ||
                                            grp.history.some(
                                              (h) => h.file.id === target.highlightFileId
                                            )
                                          }
                                          preferPeekSide="left"
                                          onSelect={() => setSelectedRowIdx(idx)}
                                          onOpenSlides={onOpenSlides}
                                          onOpenAction={onOpenAction}
                                          registerEl={registerRowEl}
                                        />
                                      );
                                    })}
                                  </div>
                                )}

                                <div className="space-y-2">
                                  {activeSuites.map((suite) => (
                                    <DatasetSuiteCard
                                      key={suite.suite_id}
                                      suite={suite}
                                      projectName={detail.project.name}
                                      preferPeekSide="left"
                                      onOpenAction={(kind, payload) =>
                                        onOpenAction(kind, payload)
                                      }
                                    />
                                  ))}
                                </div>

                                {regularGroups.length > 0 && (
                                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                                    {regularGroups.map((grp, rIdx) => {
                                      const idx = pinnedGroups.length + rIdx;
                                      const file = grp.canonical;
                                      return (
                                        <FileGridTile
                                          key={grp.key}
                                          fileId={file.id}
                                          name={file.name}
                                          ext={file.ext}
                                          relPath={file.rel_path}
                                          absPath={file.abs_path}
                                          workspaceId={file.workspace_id}
                                          projectId={file.project_id || detail.project.id}
                                          projectName={detail.project.name}
                                          sizeBytes={file.size_bytes}
                                          mtimeIso={file.mtime_iso}
                                          pageCount={file.page_count}
                                          thumbUrl={file.thumb_url}
                                          verificationTier={file.verification_tier}
                                          archetype={file.archetype}
                                          deliverableRole={file.deliverable_role}
                                          roleBadge={file.role_badge}
                                          reviewState={file.review_state}
                                          adoptionState={file.adoption_state}
                                          isCanonical={file.is_canonical}
                                          humanSummary={file.human_summary}
                                          oneLineAbstract={file.one_line_abstract}
                                          extractedTextPreview={file.extracted_text_preview}
                                          historyCount={grp.history.length}
                                          versions={
                                            grp.history.length > 0
                                              ? [
                                                  { ...grp.canonical, tag: "最新采纳" },
                                                  ...grp.history.map((h) => ({
                                                    ...h.file,
                                                    tag: h.tag,
                                                  })),
                                                ]
                                              : undefined
                                          }
                                          hasConflict={grp.isConflictGroup}
                                          isSelected={idx === selectedRowIdx}
                                          isHighlighted={
                                            target.highlightFileId === file.id ||
                                            grp.history.some(
                                              (h) => h.file.id === target.highlightFileId
                                            )
                                          }
                                          preferPeekSide="left"
                                          onSelect={() => setSelectedRowIdx(idx)}
                                          onOpenSlides={onOpenSlides}
                                          onOpenAction={onOpenAction}
                                          registerEl={registerRowEl}
                                        />
                                      );
                                    })}
                                  </div>
                                )}
                              </>
                            )}

                            {totalPages > 1 && (
                              <div className="pt-2 flex items-center justify-between gap-2 text-xs text-[var(--atlas-ink-secondary)] tabular-nums">
                                <span>
                                  第{" "}
                                  <strong className="font-mono text-[var(--atlas-ink)]">
                                    {currentPage}
                                  </strong>{" "}
                                  / {totalPages} 页 · 共 {formatNumber(totalItems)} 项
                                </span>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    disabled={pageOffset <= 0 || pagedLoading}
                                    onClick={() =>
                                      setPageOffset((o) =>
                                        Math.max(0, o - FILES_PAGE_SIZE)
                                      )
                                    }
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] disabled:opacity-40"
                                  >
                                    <ChevronLeft className="w-3.5 h-3.5" /> 上一页
                                  </button>
                                  <button
                                    type="button"
                                    disabled={
                                      pageOffset + FILES_PAGE_SIZE >= totalItems ||
                                      pagedLoading
                                    }
                                    onClick={() =>
                                      setPageOffset((o) => o + FILES_PAGE_SIZE)
                                    }
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] disabled:opacity-40"
                                  >
                                    下一页 <ChevronRight className="w-3.5 h-3.5" />
                                  </button>
                                </div>
                              </div>
                            )}
                          </div>
                        ) : (
                          <div className="space-y-2.5">
                            {pinnedGroups.map((grp, idx) => {
                              const file = grp.canonical;
                              const showDirBadge =
                                duplicateNameSet.has(file.name.toLowerCase()) ||
                                (pageNameCounts.get(file.name.toLowerCase()) ?? 0) > 1 ||
                                umbrellaSubprojects.length > 0;
                              return (
                                <MemoProjectFileRow
                                  key={grp.key}
                                  file={file}
                                  historyVersions={grp.history}
                                  rowIndex={idx}
                                  projectName={detail.project.name}
                                  projectId={detail.project.id}
                                  showDirBadge={showDirBadge}
                                  isSelected={idx === selectedRowIdx}
                                  isHighlighted={
                                    target.highlightFileId === file.id ||
                                    grp.history.some(
                                      (h) => h.file.id === target.highlightFileId
                                    )
                                  }
                                  isBusy={decidingFileId === file.id}
                                  expandedPreview={Boolean(expandedDrafts[file.id])}
                                  onSelectIndex={setSelectedRowIdx}
                                  onTogglePreview={handleTogglePreview}
                                  onDecision={(f, dec) => void handleFileDecision(f, dec)}
                                  onJumpToFolder={onJumpToFolder}
                                  onOpenSlides={onOpenSlides}
                                  onOpenAction={onOpenAction}
                                  registerRowEl={registerRowEl}
                                />
                              );
                            })}

                            {activeSuites.length > 0 && (
                              <div className="space-y-2">
                                {activeSuites.map((suite) => (
                                  <DatasetSuiteCard
                                    key={suite.suite_id}
                                    suite={suite}
                                    projectName={detail.project.name}
                                    preferPeekSide="left"
                                    onOpenAction={(kind, payload) =>
                                      onOpenAction(kind, payload)
                                    }
                                  />
                                ))}
                              </div>
                            )}

                            {regularGroups.map((grp, rIdx) => {
                              const idx = pinnedGroups.length + rIdx;
                              const file = grp.canonical;
                              const showDirBadge =
                                duplicateNameSet.has(file.name.toLowerCase()) ||
                                (pageNameCounts.get(file.name.toLowerCase()) ?? 0) > 1 ||
                                umbrellaSubprojects.length > 0;
                              return (
                                <MemoProjectFileRow
                                  key={grp.key}
                                  file={file}
                                  historyVersions={grp.history}
                                  rowIndex={idx}
                                  projectName={detail.project.name}
                                  projectId={detail.project.id}
                                  showDirBadge={showDirBadge}
                                  isSelected={idx === selectedRowIdx}
                                  isHighlighted={
                                    target.highlightFileId === file.id ||
                                    grp.history.some(
                                      (h) => h.file.id === target.highlightFileId
                                    )
                                  }
                                  isBusy={decidingFileId === file.id}
                                  expandedPreview={Boolean(expandedDrafts[file.id])}
                                  onSelectIndex={setSelectedRowIdx}
                                  onTogglePreview={handleTogglePreview}
                                  onDecision={(f, dec) => void handleFileDecision(f, dec)}
                                  onJumpToFolder={onJumpToFolder}
                                  onOpenSlides={onOpenSlides}
                                  onOpenAction={onOpenAction}
                                  registerRowEl={registerRowEl}
                                />
                              );
                            })}

                            {totalPages > 1 && (
                              <div className="pt-2 flex items-center justify-between gap-2 text-xs text-[var(--atlas-ink-secondary)] tabular-nums">
                                <span>
                                  第{" "}
                                  <strong className="font-mono text-[var(--atlas-ink)]">
                                    {currentPage}
                                  </strong>{" "}
                                  / {totalPages} 页 · 共 {formatNumber(totalItems)} 项
                                </span>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    disabled={pageOffset <= 0 || pagedLoading}
                                    onClick={() =>
                                      setPageOffset((o) =>
                                        Math.max(0, o - FILES_PAGE_SIZE)
                                      )
                                    }
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] disabled:opacity-40"
                                  >
                                    <ChevronLeft className="w-3.5 h-3.5" /> 上一页
                                  </button>
                                  <button
                                    type="button"
                                    disabled={
                                      pageOffset + FILES_PAGE_SIZE >= totalItems ||
                                      pagedLoading
                                    }
                                    onClick={() =>
                                      setPageOffset((o) => o + FILES_PAGE_SIZE)
                                    }
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] disabled:opacity-40"
                                  >
                                    下一页 <ChevronRight className="w-3.5 h-3.5" />
                                  </button>
                                </div>
                              </div>
                            )}
                          </div>
                        )}

                        {/* Version Lineage Clusters inside 历史迭代与全部 Tab */}
                        {activeTab === "versions" &&
                          detail.version_clusters.length > 0 && (
                            <div className="pt-4 border-t border-[var(--atlas-border)] space-y-2.5">
                              <h3 className="text-xs font-semibold text-[var(--atlas-ink)]">
                                同文件新旧版本组 ({detail.version_clusters.length})
                              </h3>
                              {detail.version_clusters.map((cluster) => {
                                const open = Boolean(
                                  expandedClusters[cluster.cluster_key]
                                );
                                const cf = cluster.canonical_file;
                                return (
                                  <div
                                    key={cluster.cluster_key}
                                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] overflow-hidden"
                                  >
                                    <div
                                      onMouseEnter={(e) =>
                                        triggerUniversalPeek(
                                          {
                                            fileId: cf.id,
                                            name: cf.name,
                                            relPath: cf.rel_path,
                                            absPath: cf.abs_path,
                                            ext: cf.ext,
                                            sizeBytes: cf.size_bytes,
                                            mtimeIso: cf.mtime_iso,
                                            projectId: cf.project_id || detail.project.id,
                                            projectName: detail.project.name,
                                            verificationTier: cf.verification_tier,
                                            archetype: cf.archetype,
                                            deliverableRole: cf.deliverable_role,
                                            humanSummary: cf.human_summary,
                                            oneLineAbstract: cf.one_line_abstract,
                                            extractedTextPreview: cf.extracted_text_preview,
                                            thumbUrl: cf.thumb_url,
                                            pageCount: cf.page_count,
                                            preferSide: "left",
                                          },
                                          e.currentTarget
                                        )
                                      }
                                      onMouseLeave={() => scheduleDismissUniversalPeek()}
                                      className="p-3 flex items-start justify-between gap-3"
                                    >
                                      <div className="flex items-start gap-2.5 min-w-0">
                                        <InlineFileThumb
                                          fileId={cf.id}
                                          thumbUrl={cf.thumb_url}
                                          name={cf.name}
                                          ext={cf.ext}
                                          relPath={cf.rel_path}
                                          absPath={cf.abs_path}
                                          workspaceId={cf.workspace_id}
                                          projectId={cf.project_id || detail.project.id}
                                        />
                                        <div className="min-w-0">
                                          <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="text-xs font-semibold text-[var(--atlas-ink)] break-all">
                                              {cf.name}
                                            </span>
                                            <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]">
                                              最新采纳
                                            </span>
                                          </div>
                                          <div className="mt-0.5 text-[10px] font-mono text-[var(--atlas-ink-muted)] truncate">
                                            {cf.rel_path}
                                          </div>
                                          <div className="mt-1.5 flex flex-wrap items-center gap-2">
                                            <button
                                              type="button"
                                              onClick={() =>
                                                setExpandedClusters((prev) => ({
                                                  ...prev,
                                                  [cluster.cluster_key]:
                                                    !prev[cluster.cluster_key],
                                                }))
                                              }
                                              className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)]"
                                            >
                                              {open ? (
                                                <ChevronDown className="w-3 h-3" />
                                              ) : (
                                                <ChevronRight className="w-3 h-3" />
                                              )}
                                              <GitBranch className="w-3 h-3" />
                                              {open
                                                ? "收起历史版本"
                                                : `展开 ${cluster.superseded_files.length} 个历史版本`}
                                            </button>
                                            <span className="text-[10px] tabular-nums text-[var(--atlas-orbit)]">
                                              折叠占用 {formatBytes(cluster.superseded_bytes)}
                                            </span>
                                          </div>
                                        </div>
                                      </div>
                                      <div className="flex items-center gap-1 shrink-0">
                                        <CopyPathButton
                                          absPath={cf.abs_path}
                                          relPath={cf.rel_path}
                                          fileId={cf.id}
                                          fileName={cf.name}
                                          workspaceId={cf.workspace_id}
                                          projectId={cf.project_id || detail.project.id}
                                        />
                                      </div>
                                    </div>

                                    <AnimatePresence initial={false}>
                                      {open && (
                                        <motion.div
                                          initial={{ opacity: 0, height: 0 }}
                                          animate={{ opacity: 1, height: "auto" }}
                                          exit={{ opacity: 0, height: 0 }}
                                          transition={{ duration: 0.2 }}
                                          className="border-t border-dashed border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/30 px-3 py-2.5 overflow-hidden"
                                        >
                                          <KineticVersionFanList
                                            layoutScopeId={`cluster-${cluster.cluster_key}`}
                                            theme={theme}
                                            items={cluster.superseded_files.map((item) => ({
                                              id: item.file.id,
                                              fileId: item.file.id,
                                              title: item.file.name,
                                              ext: item.file.ext,
                                              relPath: item.file.rel_path,
                                              absPath: item.file.abs_path,
                                              sizeBytes: item.file.size_bytes,
                                              mtimeIso: item.file.mtime_iso,
                                              projectId:
                                                item.file.project_id || detail.project.id,
                                              projectName: detail.project.name,
                                              humanSummary:
                                                item.file.human_summary ||
                                                item.file.one_line_abstract,
                                              extractedTextPreview:
                                                item.file.extracted_text_preview,
                                              pageCount: item.file.page_count,
                                              preferPeekSide: "left" as const,
                                              versionTag:
                                                item.relation === "conflict_copy"
                                                  ? "冲突副本"
                                                  : item.relation === "duplicate_of"
                                                    ? "完全重复"
                                                    : "旧版本",
                                              meta: `${item.reason} · ${formatBytes(
                                                item.file.size_bytes
                                              )} · ${formatRelativeTime(item.file.mtime_iso)}`,
                                              onOpen: () =>
                                                item.file.ext.toLowerCase() === ".pptx"
                                                  ? onOpenSlides(
                                                      item.file.id,
                                                      1,
                                                      item.file.name
                                                    )
                                                  : onOpenAction("default_app", {
                                                      path: item.file.abs_path,
                                                    }),
                                              onReveal: () =>
                                                onOpenAction("explorer_select", {
                                                  path: item.file.abs_path,
                                                }),
                                            }))}
                                          />
                                        </motion.div>
                                      )}
                                    </AnimatePresence>
                                  </div>
                                );
                              })}
                            </div>
                          )}
                      </div>
                    );
                  })()}

                {/* Tab 5: Organic Microscopy Engine + Deduplicated Organic PPTX Deck */}
                {!loading && detail && activeTab === "media" && (
                  <div className="space-y-6">
                    <OrganicMicroscopyDeck
                      scope="project"
                      projectId={selectedSubprojectId || detail.project.id}
                      includeChildren={true}
                      compact
                      theme={theme}
                      allProjects={allProjects}
                      onOpenProject={onSelectProject}
                      onOpenAction={onOpenAction}
                      onOpenSlides={onOpenSlides}
                      onExpandFullscreen={onOpenMediaFullscreen}
                    />

                    <div className="pt-4 border-t border-[var(--atlas-border)]">
                      <OrganicPptDeck
                        scope="project"
                        projectId={selectedSubprojectId || detail.project.id}
                        includeChildren={true}
                        compact
                        theme={theme}
                        allProjects={allProjects}
                        fallbackDecks={detail.slide_decks as SlideDeckExtended[]}
                        onOpenSlides={onOpenSlides}
                        onOpenProject={onSelectProject}
                        onOpenAction={onOpenAction}
                      />
                    </div>
                  </div>
                )}

                {/* Tab 6: Cross-Project Graph Links & Linked Sessions */}
                {!loading && detail && activeTab === "links" && (
                  <div className="space-y-5">
                    <div>
                      <h3 className="text-xs font-semibold text-[var(--atlas-ink)] mb-2">
                        关联项目 ({projectConceptEdges.length})
                      </h3>
                      {projectConceptEdges.length === 0 ? (
                        <p className="text-xs text-[var(--atlas-ink-muted)]">
                          暂无关联项目。
                        </p>
                      ) : (
                        <div className="flex flex-wrap gap-2">
                          {projectConceptEdges.map((edge) => {
                            const otherId =
                              edge.source_id === detail.project.id
                                ? edge.target_id
                                : edge.source_id;
                            const otherProj = projectMap.get(otherId);
                            return (
                              <button
                                key={edge.id}
                                type="button"
                                onClick={() => {
                                  if (otherProj) onSelectProject(otherProj.id);
                                }}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-xs hover:border-[var(--atlas-accent)] transition-colors"
                              >
                                <span className="text-[10px] font-mono text-[var(--atlas-accent)]">
                                  {edge.label ||
                                    EDGE_TYPE_LABELS[edge.edge_type] ||
                                    edge.edge_type}
                                </span>
                                <span className="font-medium text-[var(--atlas-ink)]">
                                  {otherProj?.short_label ||
                                    otherProj?.name ||
                                    otherId}
                                </span>
                                <ArrowUpRight className="w-3 h-3 text-[var(--atlas-ink-muted)]" />
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>

                    {detail.anchors.length > 0 && (
                      <div>
                        <h3 className="text-xs font-semibold text-[var(--atlas-ink)] mb-2">
                          关键对话结论 ({detail.anchors.length})
                        </h3>
                        <div className="space-y-2">
                          {detail.anchors.slice(0, 8).map((anchor) => {
                            const kindMeta = ANCHOR_KIND_META[anchor.anchor_kind];
                            const coord =
                              anchor.step_index ?? anchor.rollout_ordinal;
                            const cleanedTitle = cleanPreviewText(
                              anchor.title || anchor.conversation_title
                            );
                            const cleanedBody = cleanPreviewText(
                              anchor.summary || anchor.excerpt,
                              cleanedTitle
                            );
                            return (
                              <button
                                key={anchor.id}
                                type="button"
                                onClick={() => {
                                  onClose();
                                  onJumpSession(
                                    anchor.conversation_id,
                                    coord,
                                    anchor.id
                                  );
                                }}
                                className="w-full text-left p-3 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] transition-colors"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span
                                    className="px-1.5 py-0.5 rounded text-[10px] font-medium"
                                    style={{
                                      backgroundColor: kindMeta?.softVar,
                                      color: kindMeta?.colorVar,
                                    }}
                                  >
                                    {kindMeta?.label ?? anchor.anchor_kind}
                                  </span>
                                  <span className="font-mono text-[10px] text-[var(--atlas-ink-muted)]">
                                    {AGENT_META[anchor.agent]?.short}
                                    {coord !== null && coord !== undefined
                                      ? ` · #${coord}`
                                      : ""}
                                  </span>
                                </div>
                                <div className="mt-1 text-xs font-medium text-[var(--atlas-ink)]">
                                  {cleanedTitle}
                                </div>
                                {cleanedBody && (
                                  <p className="mt-0.5 text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-2">
                                    {cleanedBody}
                                  </p>
                                )}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    <div>
                      <h3 className="text-xs font-semibold text-[var(--atlas-ink)] mb-2 flex items-center gap-1.5">
                        <SignalCassetteIcon size={15} />
                        关联 Antigravity & Codex 会话 ({detail.conversations.length})
                      </h3>
                      {detail.conversations.length === 0 ? (
                        <p className="text-xs text-[var(--atlas-ink-muted)]">
                          暂无关联 AI 会话。
                        </p>
                      ) : (
                        <div className="space-y-2">
                          {detail.conversations.map((conv) => {
                            const agentInfo =
                              AGENT_META[conv.agent] ?? AGENT_META.antigravity;
                            return (
                              <div
                                key={conv.id}
                                className="p-3 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] flex items-start justify-between gap-3"
                              >
                                <button
                                  type="button"
                                  onClick={() => {
                                    onClose();
                                    onJumpSession(conv.id);
                                  }}
                                  className="text-left min-w-0 flex-1"
                                >
                                  <div className="flex items-center gap-1.5">
                                    <span
                                      className="px-1.5 py-0.5 rounded text-[10px] font-mono font-medium"
                                      style={{
                                        backgroundColor: agentInfo.softVar,
                                        color: agentInfo.colorVar,
                                      }}
                                    >
                                      {agentInfo.label}
                                    </span>
                                    <span className="text-xs font-medium text-[var(--atlas-ink)] truncate">
                                      {conv.title}
                                    </span>
                                  </div>
                                  <div className="mt-1 text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
                                    {conv.step_count} 步 · {conv.anchor_count} 条结论 ·{" "}
                                    {formatRelativeTime(conv.last_modified_at)}
                                  </div>
                                </button>
                                <div className="flex items-center gap-1 shrink-0">
                                  <IconActionBtn
                                    icon={
                                      <RelicPingIcon
                                        kind="copy"
                                        pinged={copiedConvId === conv.id}
                                        size={14}
                                      />
                                    }
                                    label={
                                      copiedConvId === conv.id ? "✓ 已复制深链" : "复制会话链接"
                                    }
                                    onClick={async () => {
                                      const ok = await copyToClipboard(
                                        conv.deep_link_uri
                                      );
                                      if (ok) {
                                        setCopiedConvId(conv.id);
                                        window.setTimeout(
                                          () =>
                                            setCopiedConvId((prev) =>
                                              prev === conv.id ? null : prev
                                            ),
                                          1000
                                        );
                                      }
                                      onNotify(
                                        ok ? "success" : "error",
                                        ok ? "已复制会话深链" : "复制失败",
                                        conv.deep_link_uri
                                      );
                                    }}
                                  />
                                  <IconActionBtn
                                    tone="accent"
                                    icon={<ExternalLink className="w-3.5 h-3.5" />}
                                    label="在客户端打开会话"
                                    onClick={() =>
                                      onOpenAction(
                                        conv.agent === "codex"
                                          ? "codex_thread"
                                          : "antigravity_prompt",
                                        { session_id: conv.id }
                                      )
                                    }
                                  />
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {detail && (
              <div className="px-5 py-2 border-t border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 flex items-center justify-between text-[11px] text-[var(--atlas-ink-muted)] tabular-nums">
                <span className="inline-flex items-center gap-1.5">
                  <FileText className="w-3.5 h-3.5" />
                  {formatNumber(fileCounts?.all ?? detail.project.file_count)} 文件 ·{" "}
                  {formatBytes(detail.project.active_size_bytes)}
                </span>
                <span className="font-mono text-[10px]">
                  {selectedSubprojectId || detail.project.id}
                </span>
              </div>
            )}
          </motion.aside>
        </div>
      )}
    </AnimatePresence>
  );
}
