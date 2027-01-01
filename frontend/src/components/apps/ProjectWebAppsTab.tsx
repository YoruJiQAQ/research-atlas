import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Compass,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  FolderOpen,
  Layers,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  Pin,
  RefreshCw,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import { atlasApi } from "../../lib/api";
import {
  copyToClipboard,
  formatBytes,
  formatDateTime,
  formatRelativeTime,
} from "../../lib/format";
import type {
  OpenActionKind,
  ProjectSummary,
  ProjectWebAppItem,
  ProjectWebAppsResponse,
  WebAppStack,
} from "../../types/atlas";
import type { ThemeMode } from "../../types/ui";
import { UniversalViewModeToggle, usePersistedViewMode } from "../FileIconGrid";
import {
  ProjectShapeIcon,
  resolveProjectVisualStatus,
} from "../Glyphs";
import { summonPageQuoteSketch } from "../PageQuoteSketchOverlay";
import { summonProjectStructure } from "../ProjectStructurePopover";
import {
  DetentSwitch,
  IconActionBtn,
  TactileButton,
  TiltCard,
  UsageHelpPopover,
} from "../TactileUI";
import {
  resolveWebAppShape,
  WebAppCuratePopover,
  type WebAppCurateState,
  WebAppPeekPopover,
  type WebAppPeekState,
  WebAppViewerModal,
} from "./WebAppOverlays";
import { WebAppPreview } from "./WebAppPreview";

const SPRING_EASE: [number, number, number, number] = [0.22, 1, 0.36, 1];
const LAYOUT_STORAGE_KEY = "atlas_apps_web_layout_mode";

type WebLayoutMode = "grouped" | "timeline";

function readInitialLayoutMode(): WebLayoutMode {
  try {
    const raw = localStorage.getItem(LAYOUT_STORAGE_KEY);
    if (raw === "timeline" || raw === "grouped") return raw;
  } catch {
    // Ignore storage restriction
  }
  return "grouped";
}

interface ProjectWebAppsTabProps {
  theme: ThemeMode;
  allProjects: ProjectSummary[];
  webApps?: ProjectWebAppsResponse;
  loading: boolean;
  includeHidden: boolean;
  previewNonce: number;
  onToggleIncludeHidden: () => void;
  onSyncWebApps: () => Promise<void>;
  syncingWebApps: boolean;
  onRefresh: () => Promise<void>;
  onOpenProject: (projectId: string) => void;
  onJumpSession: (sessionId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

/** Synthesize stacks gracefully if backend returned legacy flat items only */
function normalizeStacks(webApps?: ProjectWebAppsResponse): WebAppStack[] {
  if (!webApps) return [];
  if (webApps.stacks && webApps.stacks.length > 0) return webApps.stacks;
  return (webApps.items ?? []).map((it) => ({
    stack_id: it.stack_key || it.id || it.file_id || it.abs_path,
    stack_title: it.title,
    project_id: it.project_id,
    project_name: it.project_name,
    project_short_name: it.project_short_name,
    project_color: it.project_color,
    project_shape: it.project_shape,
    app_kind: it.app_kind,
    app_kind_label: it.app_kind_label,
    primary_app: it,
    versions: [it],
    version_count: 1,
    duplicate_count: (it.duplicate_paths ?? []).length,
    latest_updated_at: it.updated_at || it.mtime_iso,
    earliest_created_at: it.created_at || it.mtime_iso,
    tags: it.tags ?? [],
    source_session_id: it.source_session_id,
    source_session_title: it.source_session_title,
    source_session_uri: it.source_session_uri,
    is_pinned: it.is_pinned,
    has_hidden_versions: Boolean(it.is_hidden),
  }));
}

/** Extract concise variant label when stacked versions share a common base title (e.g. `·真实计数模式`). */
function extractVariantSuffix(stackTitle: string, versionTitle: string): string | null {
  const base = (stackTitle || "").trim();
  const full = (versionTitle || "").trim();
  if (!base || !full || full === base) return null;
  if (full.startsWith(base)) {
    const rest = full.slice(base.length).replace(/^[\s·\-—_:：()（）【】[\]]+/, "").replace(/[)）】\]]+$/, "").trim();
    if (rest) return rest;
  }
  return null;
}

/* ---------------------------------------------------------------------------
 * Multi-Version Comparison Shelf (Spring Fan-Out Drawer under Card / List Row)
 * --------------------------------------------------------------------------- */
function VersionShelf({
  stack,
  activeIdx,
  previewNonce,
  busyActionId,
  onSelectPreviewIdx,
  onOpenVersion,
  onPromoteCanonical,
  onTogglePin,
  onToggleHidden,
  onOpenCurate,
  onOpenAction,
}: {
  stack: WebAppStack;
  activeIdx: number;
  previewNonce: number;
  busyActionId: string | null;
  onSelectPreviewIdx: (idx: number) => void;
  onOpenVersion: (app: ProjectWebAppItem) => void;
  onPromoteCanonical: (app: ProjectWebAppItem) => Promise<void>;
  onTogglePin: (app: ProjectWebAppItem) => Promise<void>;
  onToggleHidden: (app: ProjectWebAppItem) => Promise<void>;
  onOpenCurate: (app: ProjectWebAppItem, rect: DOMRect) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const versions = stack.versions;
  return (
    <motion.div
      initial={{ opacity: 0, height: 0 }}
      animate={{ opacity: 1, height: "auto" }}
      exit={{ opacity: 0, height: 0 }}
      transition={{ duration: 0.22, ease: SPRING_EASE }}
      className="overflow-hidden"
    >
      <div className="mt-2 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)]/85 p-2 space-y-1.5">
        <div className="flex items-center justify-between px-1 text-[10.5px] text-[var(--atlas-ink-muted)]">
          <span className="font-medium text-[var(--atlas-ink-secondary)]">
            历史版本对比（共 {versions.length} 个版本）
          </span>
          {stack.duplicate_count > 0 && (
            <span>已折叠 {stack.duplicate_count} 处重复文件</span>
          )}
        </div>

        {versions.map((ver, idx) => {
          const isCurrent = idx === activeIdx;
          const vNum = versions.length - idx;
          const isBusy = busyActionId === ver.id;
          const variantTag = extractVariantSuffix(stack.stack_title, ver.title);
          return (
            <motion.div
              key={ver.id}
              initial={{ opacity: 0, x: -10 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ duration: 0.16, delay: Math.min(idx * 0.03, 0.15), ease: SPRING_EASE }}
              onMouseEnter={() => onSelectPreviewIdx(idx)}
              className={`flex items-center justify-between gap-2.5 p-1.5 rounded-[var(--atlas-radius-sm)] border transition-colors ${
                isCurrent
                  ? "border-[var(--atlas-accent)]/70 bg-[var(--atlas-surface)]"
                  : "border-transparent bg-[var(--atlas-surface)]/65 hover:border-[var(--atlas-border-strong)]"
              }`}
            >
              <button
                type="button"
                onClick={() => onOpenVersion(ver)}
                className="flex items-center gap-2.5 min-w-0 flex-1 text-left"
              >
                <div className="w-16 shrink-0 rounded-[5px] overflow-hidden border border-[var(--atlas-border)]">
                  <WebAppPreview app={ver} revisionNonce={previewNonce} compact />
                </div>
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="font-mono text-[10px] font-semibold text-[var(--atlas-accent)] shrink-0">
                      v{vNum}
                    </span>
                    <span className="text-xs font-medium text-[var(--atlas-ink)] truncate">
                      {variantTag ? `· ${variantTag}` : ver.title}
                    </span>
                    {ver.is_canonical && (
                      <span className="text-[10px] font-medium text-emerald-600 [.dark_&]:text-emerald-400 shrink-0">
                        · 定稿
                      </span>
                    )}
                    {ver.is_hidden && (
                      <span className="text-[10px] text-amber-600 [.dark_&]:text-amber-300 shrink-0">
                        · 已移出
                      </span>
                    )}
                  </div>
                  <div className="text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)] truncate">
                    创建 {formatDateTime(ver.created_at || ver.mtime_iso)} · 更新于{" "}
                    {formatRelativeTime(ver.updated_at || ver.mtime_iso)} · {formatBytes(ver.size_bytes)}
                    {(ver.duplicate_paths ?? []).length > 0
                      ? ` · 含 ${(ver.duplicate_paths ?? []).length} 处重复`
                      : ""}
                  </div>
                </div>
              </button>

              <div className="flex items-center gap-1 shrink-0">
                {!ver.is_canonical && (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={(e) => {
                      e.stopPropagation();
                      void onPromoteCanonical(ver);
                    }}
                    className="px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[10.5px] text-[var(--atlas-ink-secondary)] hover:border-emerald-500/60 hover:text-emerald-600 [.dark_&]:hover:text-emerald-300 transition-colors disabled:opacity-50"
                  >
                    {isBusy ? "处理中" : "设为定稿"}
                  </button>
                )}
                <IconActionBtn
                  size="xs"
                  active={Boolean(ver.is_pinned)}
                  tone="accent"
                  disabled={isBusy}
                  icon={<Pin className="w-3 h-3" />}
                  label={ver.is_pinned ? "取消置顶" : "置顶应用"}
                  onClick={(e) => {
                    e.stopPropagation();
                    void onTogglePin(ver);
                  }}
                />
                <IconActionBtn
                  size="xs"
                  disabled={isBusy}
                  icon={ver.is_hidden ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                  label={ver.is_hidden ? "恢复到应用页" : "移出应用页"}
                  onClick={(e) => {
                    e.stopPropagation();
                    void onToggleHidden(ver);
                  }}
                />
                <IconActionBtn
                  size="xs"
                  icon={<SlidersHorizontal className="w-3 h-3" />}
                  label="管理此版本"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenCurate(ver, e.currentTarget.getBoundingClientRect());
                  }}
                />
                <IconActionBtn
                  size="xs"
                  icon={<FolderOpen className="w-3 h-3" />}
                  label="在资源管理器打开"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenAction("explorer_select", { path: ver.abs_path });
                  }}
                />
              </div>
            </motion.div>
          );
        })}
      </div>
    </motion.div>
  );
}

/* ---------------------------------------------------------------------------
 * Stacked Web App Card (Card Grid View with Layered 3D Deck Depth)
 * --------------------------------------------------------------------------- */
function WebAppStackCard({
  stack,
  showProjectHeader,
  previewNonce,
  busyActionId,
  onHoverEnter,
  onHoverLeave,
  onDismissPeek,
  onOpenViewer,
  onPromoteCanonical,
  onTogglePin,
  onToggleHidden,
  onOpenCurate,
  onOpenProject,
  onJumpSession,
  onOpenAction,
  onNotify,
}: {
  stack: WebAppStack;
  showProjectHeader: boolean;
  previewNonce: number;
  busyActionId: string | null;
  onHoverEnter: (stack: WebAppStack, app: ProjectWebAppItem, el: HTMLElement) => void;
  onHoverLeave: () => void;
  onDismissPeek: () => void;
  onOpenViewer: (stack: WebAppStack, app: ProjectWebAppItem) => void;
  onPromoteCanonical: (app: ProjectWebAppItem) => Promise<void>;
  onTogglePin: (app: ProjectWebAppItem) => Promise<void>;
  onToggleHidden: (app: ProjectWebAppItem) => Promise<void>;
  onOpenCurate: (app: ProjectWebAppItem, rect: DOMRect) => void;
  onOpenProject: (projectId: string) => void;
  onJumpSession: (sessionId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}) {
  const [verIdx, setVerIdx] = useState(0);
  const [shelfOpen, setShelfOpen] = useState(false);
  const [riffled, setRiffled] = useState(false);

  useEffect(() => {
    setVerIdx(0);
  }, [stack.primary_app.id]);

  const versions = stack.versions.length > 0 ? stack.versions : [stack.primary_app];
  const safeIdx = Math.max(0, Math.min(versions.length - 1, verIdx));
  const activeApp = versions[safeIdx] ?? stack.primary_app;
  const isStacked = stack.version_count > 1 || versions.length > 1;
  const isBusy = busyActionId === activeApp.id;
  const accentColor = activeApp.project_color || stack.project_color || "var(--atlas-accent)";
  const shape = resolveWebAppShape(
    activeApp.project_shape || stack.project_shape,
    stack.project_id,
    stack.project_name
  );
  const dupCount = stack.duplicate_count ?? 0;
  const sessionId = activeApp.source_session_id || stack.source_session_id;
  const createdDisplay = formatDateTime(activeApp.created_at || stack.earliest_created_at || activeApp.mtime_iso);
  const updatedRel = formatRelativeTime(activeApp.updated_at || stack.latest_updated_at || activeApp.mtime_iso);

  // Single persistent status indicator (<= 1 per card per visual-cognitive-declutter budget!)
  const singleStatus = activeApp.is_pinned
    ? { label: "置顶", cls: "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]" }
    : activeApp.is_hidden
      ? { label: "已移出", cls: "bg-amber-500/15 text-amber-700 [.dark_&]:text-amber-300" }
      : activeApp.is_canonical || activeApp.is_verified
        ? { label: "定稿", cls: "bg-emerald-500/15 text-emerald-700 [.dark_&]:text-emerald-300" }
        : null;

  const siblingVariantHints = useMemo(() => {
    if (!isStacked) return [] as string[];
    const list: string[] = [];
    for (const v of versions) {
      const suf = extractVariantSuffix(stack.stack_title, v.title);
      if (suf && !list.includes(suf)) list.push(suf);
    }
    return list;
  }, [isStacked, versions, stack.stack_title]);

  return (
    <div className="flex flex-col">
      <div
        className={`atlas-z-deck-stage relative ${isStacked ? "pt-2 pr-1.5" : ""}`}
        onMouseEnter={(e) => {
          setRiffled(true);
          if (!shelfOpen) {
            onHoverEnter(stack, activeApp, e.currentTarget);
          }
        }}
        onMouseLeave={() => {
          setRiffled(false);
          onHoverLeave();
        }}
      >
        {/* Layered 3D Back Cards for Multi-Version Stacks (DatasetSuiteCard / OrganicPptDeck visual DNA) */}
        {isStacked && versions.length >= 3 && (
          <div
            aria-hidden="true"
            style={{
              transform: riffled
                ? "translate3d(10px, -8px, -34px) rotateZ(1.1deg)"
                : "translate3d(7px, -6px, -28px) rotateZ(0.7deg)",
            }}
            className="pointer-events-none absolute inset-x-3 top-2 bottom-2 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)]/60 bg-[var(--atlas-surface-elevated)] opacity-75 transition-transform duration-200 ease-out"
          />
        )}
        {isStacked && (
          <div
            aria-hidden="true"
            style={{
              transform: riffled
                ? "translate3d(5px, -4px, -16px) rotateZ(-0.6deg)"
                : "translate3d(3.5px, -3px, -14px) rotateZ(-0.35deg)",
            }}
            className="pointer-events-none absolute inset-x-1.5 top-2 bottom-1.5 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface-elevated)] opacity-90 transition-transform duration-200 ease-out"
          />
        )}

        <TiltCard
          maxTilt={2}
          onClick={() => {
            onDismissPeek();
            onOpenViewer(stack, activeApp);
          }}
          className="relative z-10 group cursor-pointer flex flex-col"
          style={{
            borderTop: `2.5px solid ${accentColor}`,
          }}
        >
          {/* Real 16:10 Headless Screenshot Cover (Zero Black Borders!) */}
          <div className="relative overflow-hidden border-b border-[var(--atlas-border)]/70">
            <WebAppPreview app={activeApp} revisionNonce={previewNonce} />

            {/* Pure-Vector Hover Curation Buttons (`置顶应用` / `移出应用页`, tooltips only, zero badge clutter!) */}
            <div
              onClick={(e) => e.stopPropagation()}
              className="absolute top-2 right-2 flex items-center gap-1 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity"
            >
              <IconActionBtn
                size="xs"
                tooltipSide="bottom"
                disabled={isBusy}
                icon={<Pin className="w-3.5 h-3.5" />}
                label={activeApp.is_pinned ? "取消置顶" : "置顶应用"}
                onClick={() => {
                  onDismissPeek();
                  void onTogglePin(activeApp);
                }}
                className={`!w-6 !h-6 !p-0 !bg-slate-950/84 !border-white/20 shadow-sm ${
                  activeApp.is_pinned
                    ? "!text-teal-300 hover:!border-teal-300"
                    : "!text-slate-100 hover:!border-teal-300 hover:!text-teal-300"
                }`}
              />
              <IconActionBtn
                size="xs"
                tooltipSide="bottom"
                disabled={isBusy}
                icon={
                  activeApp.is_hidden ? (
                    <Eye className="w-3.5 h-3.5" />
                  ) : (
                    <EyeOff className="w-3.5 h-3.5" />
                  )
                }
                label={activeApp.is_hidden ? "恢复到应用页" : "移出应用页"}
                onClick={() => {
                  onDismissPeek();
                  void onToggleHidden(activeApp);
                }}
                className="!w-6 !h-6 !p-0 !bg-slate-950/84 !text-slate-100 !border-white/20 hover:!border-amber-400 hover:!text-amber-300 shadow-sm"
              />
            </div>

            {/* Subtle Bottom-Right Version Stepper for Multi-Version Stacks */}
            {isStacked && (
              <div
                onClick={(e) => e.stopPropagation()}
                className="absolute bottom-2 right-2 inline-flex items-center gap-0.5 rounded-[7px] bg-slate-950/82 backdrop-blur-sm text-slate-100 border border-white/15 px-1.5 py-0.5 text-[10.5px] font-mono tabular-nums shadow-md"
              >
                <button
                  type="button"
                  aria-label="上一版本"
                  disabled={safeIdx <= 0}
                  onClick={() => setVerIdx((i) => Math.max(0, i - 1))}
                  className="p-0.5 hover:text-teal-300 disabled:opacity-35"
                >
                  <ChevronLeft className="w-3 h-3" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onDismissPeek();
                    setShelfOpen((v) => !v);
                  }}
                  title="展开多版本对比"
                  className="px-1 hover:text-teal-300"
                >
                  {safeIdx + 1}/{versions.length}
                </button>
                <button
                  type="button"
                  aria-label="下一版本"
                  disabled={safeIdx >= versions.length - 1}
                  onClick={() => setVerIdx((i) => Math.min(versions.length - 1, i + 1))}
                  className="p-0.5 hover:text-teal-300 disabled:opacity-35"
                >
                  <ChevronRight className="w-3 h-3" />
                </button>
              </div>
            )}
          </div>

          {/* Card Content */}
          <div className="p-3.5 flex-1 flex flex-col justify-between gap-2.5">
            <div className="space-y-1.5">
              {/* Project Identity Row (Always visible in timeline, compact kind row in grouped mode) */}
              <div className="flex items-center justify-between gap-2 text-[11px]">
                {showProjectHeader ? (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (stack.project_id) onOpenProject(stack.project_id);
                    }}
                    className="inline-flex items-center gap-1.5 min-w-0 font-medium hover:underline"
                    style={{ color: accentColor }}
                  >
                    <ProjectShapeIcon
                      shape={shape}
                      color={accentColor}
                      fill={`${accentColor}24`}
                      size={13}
                    />
                    <span className="truncate">
                      {stack.project_short_name || stack.project_name}
                    </span>
                  </button>
                ) : (
                  <span className="text-[11px] font-medium text-[var(--atlas-ink-muted)] truncate">
                    {activeApp.app_kind_label}
                  </span>
                )}

                {singleStatus && (
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 ${singleStatus.cls}`}
                  >
                    {singleStatus.label}
                  </span>
                )}
              </div>

              <h3 className="text-[13.5px] font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-accent)] transition-colors line-clamp-2 leading-snug">
                {activeApp.title}
              </h3>

              {activeApp.summary && (
                <p className="text-[11.5px] text-[var(--atlas-ink-secondary)] line-clamp-2 leading-relaxed">
                  {activeApp.summary}
                </p>
              )}

              {/* Explicit Creation & Modification Timestamps */}
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
                <span className="inline-flex items-center gap-1">
                  <Clock className="w-3 h-3 shrink-0" />
                  创建 {createdDisplay}
                </span>
                <span>· 更新于 {updatedRel}</span>
              </div>

              {/* Quiet Version / Duplicate Hint Line */}
              {(isStacked || dupCount > 0) && (
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10.5px] text-[var(--atlas-ink-muted)]">
                  {isStacked && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDismissPeek();
                        setShelfOpen((v) => !v);
                      }}
                      className="inline-flex items-center gap-1 text-[var(--atlas-accent)] hover:underline font-medium shrink-0"
                    >
                      <Layers className="w-3 h-3" />
                      <span>{versions.length} 个版本</span>
                      {shelfOpen ? (
                        <ChevronUp className="w-3 h-3" />
                      ) : (
                        <ChevronDown className="w-3 h-3" />
                      )}
                    </button>
                  )}
                  {siblingVariantHints.length > 0 && (
                    <span className="truncate max-w-[170px]" title={siblingVariantHints.join(" · ")}>
                      含 ·{siblingVariantHints[0]}
                      {siblingVariantHints.length > 1 ? ` 等 ${siblingVariantHints.length} 变体` : ""}
                    </span>
                  )}
                  {dupCount > 0 && <span>含 {dupCount} 处重复</span>}
                </div>
              )}
            </div>

            {/* Footer: File Size + Pure Vector Secondary Controls */}
            <div className="pt-2 border-t border-[var(--atlas-border)]/70 flex items-center justify-between gap-2">
              <span className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                {formatBytes(activeApp.size_bytes)}
                {activeApp.source_origin_label ? ` · ${activeApp.source_origin_label}` : ""}
              </span>

              <div
                className="flex items-center gap-1 shrink-0"
                onClick={(e) => e.stopPropagation()}
              >
                <IconActionBtn
                  size="xs"
                  tone="orbit"
                  icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
                  label="引用问 AI / 画草稿修改"
                  onClick={() => {
                    onDismissPeek();
                    summonPageQuoteSketch({
                      surface: "apps_web_card",
                      surface_label_zh: `项目网页：${activeApp.title}`,
                      project_id: activeApp.project_id,
                      project_name: activeApp.project_name,
                      file_id: activeApp.file_id,
                      file_name: activeApp.name,
                      file_abs_path: activeApp.abs_path,
                      file_rel_path: activeApp.rel_path,
                      ui_component_path: "frontend/src/components/apps/ProjectWebAppsTab.tsx",
                      extra_summary: activeApp.summary || undefined,
                    });
                  }}
                />
                {sessionId && (
                  <IconActionBtn
                    size="xs"
                    tone="accent"
                    icon={<MessageSquare className="w-3.5 h-3.5" />}
                    label="查看生成会话"
                    onClick={() => {
                      onDismissPeek();
                      onJumpSession(sessionId);
                    }}
                  />
                )}
                {(activeApp.project_id || activeApp.file_id) && (
                  <IconActionBtn
                    size="xs"
                    icon={<Compass className="w-3.5 h-3.5" />}
                    label="在项目中的位置"
                    onClick={(e) => {
                      onDismissPeek();
                      summonProjectStructure({
                        projectId: activeApp.project_id,
                        targetFileId: activeApp.file_id,
                        clientX: e.clientX,
                        clientY: e.clientY,
                        fallbackTitle: activeApp.project_name || activeApp.title,
                        mode: "cursor",
                      });
                    }}
                  />
                )}
                <IconActionBtn
                  size="xs"
                  icon={<SlidersHorizontal className="w-3.5 h-3.5" />}
                  label="管理"
                  onClick={(e) => {
                    onDismissPeek();
                    onOpenCurate(activeApp, e.currentTarget.getBoundingClientRect());
                  }}
                />
                <IconActionBtn
                  size="xs"
                  icon={<ExternalLink className="w-3.5 h-3.5" />}
                  label="在新标签页打开"
                  onClick={() =>
                    window.open(activeApp.serve_url, "_blank", "noopener,noreferrer")
                  }
                />
                <IconActionBtn
                  size="xs"
                  icon={<Copy className="w-3.5 h-3.5" />}
                  label="复制路径"
                  onClick={() => {
                    void copyToClipboard(activeApp.abs_path).then(() =>
                      onNotify("success", "已复制文件路径", activeApp.name)
                    );
                  }}
                />
                <IconActionBtn
                  size="xs"
                  icon={<FolderOpen className="w-3.5 h-3.5" />}
                  label="在资源管理器打开"
                  onClick={() => onOpenAction("explorer_select", { path: activeApp.abs_path })}
                />
              </div>
            </div>
          </div>
        </TiltCard>
      </div>

      {/* Click-to-Fan-Out Multi-Version Shelf */}
      <AnimatePresence>
        {shelfOpen && isStacked && (
          <VersionShelf
            stack={stack}
            activeIdx={safeIdx}
            previewNonce={previewNonce}
            busyActionId={busyActionId}
            onSelectPreviewIdx={setVerIdx}
            onOpenVersion={(ver) => onOpenViewer(stack, ver)}
            onPromoteCanonical={onPromoteCanonical}
            onTogglePin={onTogglePin}
            onToggleHidden={onToggleHidden}
            onOpenCurate={onOpenCurate}
            onOpenAction={onOpenAction}
          />
        )}
      </AnimatePresence>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Compact Horizontal List Row (List View Mode)
 * --------------------------------------------------------------------------- */
function WebAppStackListRow({
  stack,
  showProjectHeader,
  previewNonce,
  busyActionId,
  onHoverEnter,
  onHoverLeave,
  onDismissPeek,
  onOpenViewer,
  onPromoteCanonical,
  onTogglePin,
  onToggleHidden,
  onOpenCurate,
  onOpenProject,
  onJumpSession,
  onOpenAction,
  onNotify,
}: {
  stack: WebAppStack;
  showProjectHeader: boolean;
  previewNonce: number;
  busyActionId: string | null;
  onHoverEnter: (stack: WebAppStack, app: ProjectWebAppItem, el: HTMLElement) => void;
  onHoverLeave: () => void;
  onDismissPeek: () => void;
  onOpenViewer: (stack: WebAppStack, app: ProjectWebAppItem) => void;
  onPromoteCanonical: (app: ProjectWebAppItem) => Promise<void>;
  onTogglePin: (app: ProjectWebAppItem) => Promise<void>;
  onToggleHidden: (app: ProjectWebAppItem) => Promise<void>;
  onOpenCurate: (app: ProjectWebAppItem, rect: DOMRect) => void;
  onOpenProject: (projectId: string) => void;
  onJumpSession: (sessionId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}) {
  const [verIdx, setVerIdx] = useState(0);
  const [shelfOpen, setShelfOpen] = useState(false);

  useEffect(() => {
    setVerIdx(0);
  }, [stack.primary_app.id]);

  const versions = stack.versions.length > 0 ? stack.versions : [stack.primary_app];
  const safeIdx = Math.max(0, Math.min(versions.length - 1, verIdx));
  const activeApp = versions[safeIdx] ?? stack.primary_app;
  const isStacked = stack.version_count > 1 || versions.length > 1;
  const isBusy = busyActionId === activeApp.id;
  const accentColor = activeApp.project_color || stack.project_color || "var(--atlas-accent)";
  const shape = resolveWebAppShape(
    activeApp.project_shape || stack.project_shape,
    stack.project_id,
    stack.project_name
  );
  const dupCount = stack.duplicate_count ?? 0;
  const sessionId = activeApp.source_session_id || stack.source_session_id;

  return (
    <div className="flex flex-col">
      <div
        onClick={() => {
          onDismissPeek();
          onOpenViewer(stack, activeApp);
        }}
        onMouseEnter={(e) => {
          if (!shelfOpen) onHoverEnter(stack, activeApp, e.currentTarget);
        }}
        onMouseLeave={onHoverLeave}
        style={{ borderLeft: `3px solid ${accentColor}` }}
        className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-2.5 flex flex-wrap sm:flex-nowrap items-center gap-3 cursor-pointer hover:border-[var(--atlas-accent)]/70 transition-colors"
      >
        {/* 16:10 Thumbnail */}
        <div className="relative w-32 shrink-0 rounded-[7px] overflow-hidden border border-[var(--atlas-border)]">
          <WebAppPreview app={activeApp} revisionNonce={previewNonce} compact />
        </div>

        {/* Main Info */}
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            {showProjectHeader && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  if (stack.project_id) onOpenProject(stack.project_id);
                }}
                className="inline-flex items-center gap-1 text-[11px] font-medium hover:underline shrink-0"
                style={{ color: accentColor }}
              >
                <ProjectShapeIcon
                  shape={shape}
                  color={accentColor}
                  fill={`${accentColor}24`}
                  size={12}
                />
                <span>{stack.project_short_name || stack.project_name}</span>
              </button>
            )}
            <h4 className="text-[13px] font-semibold text-[var(--atlas-ink)] truncate">
              {activeApp.title}
            </h4>
            {activeApp.is_pinned ? (
              <Pin className="w-3 h-3 text-[var(--atlas-accent)] shrink-0" />
            ) : activeApp.is_canonical ? (
              <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
            ) : null}
          </div>

          {activeApp.summary && (
            <p className="text-[11.5px] text-[var(--atlas-ink-secondary)] line-clamp-1">
              {activeApp.summary}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2 text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
            <span>创建 {formatDateTime(activeApp.created_at || activeApp.mtime_iso)}</span>
            <span>· 更新于 {formatRelativeTime(activeApp.updated_at || activeApp.mtime_iso)}</span>
            <span>· {formatBytes(activeApp.size_bytes)}</span>
            {dupCount > 0 && <span>· 含 {dupCount} 处重复</span>}
          </div>
        </div>

        {/* Version Stepper + Vector Actions */}
        <div
          className="flex items-center gap-1.5 shrink-0"
          onClick={(e) => e.stopPropagation()}
        >
          {isStacked && (
            <div className="inline-flex items-center gap-0.5 rounded-[7px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] px-1 py-0.5 text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-secondary)]">
              <button
                type="button"
                aria-label="上一版本"
                disabled={safeIdx <= 0}
                onClick={() => setVerIdx((i) => Math.max(0, i - 1))}
                className="p-0.5 hover:text-[var(--atlas-accent)] disabled:opacity-35"
              >
                <ChevronLeft className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={() => {
                  onDismissPeek();
                  setShelfOpen((v) => !v);
                }}
                className="px-1 hover:text-[var(--atlas-accent)]"
              >
                {safeIdx + 1}/{versions.length}
              </button>
              <button
                type="button"
                aria-label="下一版本"
                disabled={safeIdx >= versions.length - 1}
                onClick={() => setVerIdx((i) => Math.min(versions.length - 1, i + 1))}
                className="p-0.5 hover:text-[var(--atlas-accent)] disabled:opacity-35"
              >
                <ChevronRight className="w-3 h-3" />
              </button>
            </div>
          )}

          <IconActionBtn
            size="xs"
            tone="orbit"
            icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
            label="引用问 AI / 画草稿修改"
            onClick={() => {
              onDismissPeek();
              summonPageQuoteSketch({
                surface: "apps_web_card",
                surface_label_zh: `项目网页：${activeApp.title}`,
                project_id: activeApp.project_id,
                project_name: activeApp.project_name,
                file_id: activeApp.file_id,
                file_name: activeApp.name,
                file_abs_path: activeApp.abs_path,
                file_rel_path: activeApp.rel_path,
                ui_component_path: "frontend/src/components/apps/ProjectWebAppsTab.tsx",
                extra_summary: activeApp.summary || undefined,
              });
            }}
          />
          {sessionId && (
            <IconActionBtn
              size="xs"
              tone="accent"
              icon={<MessageSquare className="w-3.5 h-3.5" />}
              label="查看生成会话"
              onClick={() => onJumpSession(sessionId)}
            />
          )}
          <IconActionBtn
            size="xs"
            active={Boolean(activeApp.is_pinned)}
            tone="accent"
            disabled={isBusy}
            icon={<Pin className="w-3.5 h-3.5" />}
            label={activeApp.is_pinned ? "取消置顶" : "置顶应用"}
            onClick={() => {
              onDismissPeek();
              void onTogglePin(activeApp);
            }}
          />
          <IconActionBtn
            size="xs"
            disabled={isBusy}
            icon={activeApp.is_hidden ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            label={activeApp.is_hidden ? "恢复到应用页" : "移出应用页"}
            onClick={() => {
              onDismissPeek();
              void onToggleHidden(activeApp);
            }}
          />
          <IconActionBtn
            size="xs"
            icon={<SlidersHorizontal className="w-3.5 h-3.5" />}
            label="管理"
            onClick={(e) => {
              onDismissPeek();
              onOpenCurate(activeApp, e.currentTarget.getBoundingClientRect());
            }}
          />
          <IconActionBtn
            size="xs"
            icon={<ExternalLink className="w-3.5 h-3.5" />}
            label="在新标签页打开"
            onClick={() =>
              window.open(activeApp.serve_url, "_blank", "noopener,noreferrer")
            }
          />
          <IconActionBtn
            size="xs"
            icon={<Copy className="w-3.5 h-3.5" />}
            label="复制路径"
            onClick={() => {
              void copyToClipboard(activeApp.abs_path).then(() =>
                onNotify("success", "已复制文件路径", activeApp.name)
              );
            }}
          />
          <IconActionBtn
            size="xs"
            icon={<FolderOpen className="w-3.5 h-3.5" />}
            label="在资源管理器打开"
            onClick={() => onOpenAction("explorer_select", { path: activeApp.abs_path })}
          />
        </div>
      </div>

      <AnimatePresence>
        {shelfOpen && isStacked && (
          <VersionShelf
            stack={stack}
            activeIdx={safeIdx}
            previewNonce={previewNonce}
            busyActionId={busyActionId}
            onSelectPreviewIdx={setVerIdx}
            onOpenVersion={(ver) => onOpenViewer(stack, ver)}
            onPromoteCanonical={onPromoteCanonical}
            onTogglePin={onTogglePin}
            onToggleHidden={onToggleHidden}
            onOpenCurate={onOpenCurate}
            onOpenAction={onOpenAction}
          />
        )}
      </AnimatePresence>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Main Project Web Apps Tab
 * --------------------------------------------------------------------------- */
export function ProjectWebAppsTab({
  theme,
  allProjects,
  webApps,
  loading,
  includeHidden,
  previewNonce,
  onToggleIncludeHidden,
  onSyncWebApps,
  syncingWebApps,
  onRefresh,
  onOpenProject,
  onJumpSession,
  onOpenAction,
  onNotify,
}: ProjectWebAppsTabProps) {
  const [layoutMode, setLayoutMode] = useState<WebLayoutMode>(readInitialLayoutMode);
  const [viewMode, setViewMode] = usePersistedViewMode("atlas_view_mode_apps_web", "grid");
  const [projectFilter, setProjectFilter] = useState<string>("all");
  const [labelFilter, setLabelFilter] = useState<string>("all");
  const [searchText, setSearchText] = useState("");

  const [viewerState, setViewerState] = useState<{
    stack: WebAppStack;
    app: ProjectWebAppItem;
  } | null>(null);
  const [curateTarget, setCurateTarget] = useState<WebAppCurateState | null>(null);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  // Hover Peek state with gentle dwell & hover bridge
  const [peekState, setPeekState] = useState<WebAppPeekState | null>(null);
  const peekOpenTimerRef = useRef<number | null>(null);
  const peekCloseTimerRef = useRef<number | null>(null);

  const handleLayoutChange = useCallback((next: WebLayoutMode) => {
    setLayoutMode(next);
    try {
      localStorage.setItem(LAYOUT_STORAGE_KEY, next);
    } catch {
      // Ignore
    }
  }, []);

  const dismissPeekImmediate = useCallback(() => {
    if (peekOpenTimerRef.current !== null) {
      window.clearTimeout(peekOpenTimerRef.current);
      peekOpenTimerRef.current = null;
    }
    if (peekCloseTimerRef.current !== null) {
      window.clearTimeout(peekCloseTimerRef.current);
      peekCloseTimerRef.current = null;
    }
    setPeekState(null);
  }, []);

  const schedulePeekOpen = useCallback(
    (stack: WebAppStack, app: ProjectWebAppItem, el: HTMLElement) => {
      if (peekCloseTimerRef.current !== null) {
        window.clearTimeout(peekCloseTimerRef.current);
        peekCloseTimerRef.current = null;
      }
      if (peekOpenTimerRef.current !== null) {
        window.clearTimeout(peekOpenTimerRef.current);
      }
      const rect = el.getBoundingClientRect();
      peekOpenTimerRef.current = window.setTimeout(() => {
        peekOpenTimerRef.current = null;
        setPeekState({ stack, app, anchorRect: rect });
      }, 240);
    },
    []
  );

  const schedulePeekClose = useCallback(() => {
    if (peekOpenTimerRef.current !== null) {
      window.clearTimeout(peekOpenTimerRef.current);
      peekOpenTimerRef.current = null;
    }
    if (peekCloseTimerRef.current !== null) {
      window.clearTimeout(peekCloseTimerRef.current);
    }
    peekCloseTimerRef.current = window.setTimeout(() => {
      peekCloseTimerRef.current = null;
      setPeekState(null);
    }, 150);
  }, []);

  const keepPeekOpen = useCallback(() => {
    if (peekCloseTimerRef.current !== null) {
      window.clearTimeout(peekCloseTimerRef.current);
      peekCloseTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => {
      if (peekOpenTimerRef.current !== null) window.clearTimeout(peekOpenTimerRef.current);
      if (peekCloseTimerRef.current !== null) window.clearTimeout(peekCloseTimerRef.current);
    };
  }, []);

  const allStacks = useMemo(() => normalizeStacks(webApps), [webApps]);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  // Keep viewer synced if stacks refresh after curation
  useEffect(() => {
    if (!viewerState) return;
    const foundStack = allStacks.find((s) => s.stack_id === viewerState.stack.stack_id);
    if (!foundStack) return;
    const foundApp =
      foundStack.versions.find((v) => v.id === viewerState.app.id) ?? foundStack.primary_app;
    if (foundApp !== viewerState.app || foundStack !== viewerState.stack) {
      setViewerState({ stack: foundStack, app: foundApp });
    }
  }, [allStacks]); // eslint-disable-line react-hooks/exhaustive-deps

  const filteredStacks = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return allStacks.filter((st) => {
      if (projectFilter !== "all" && (st.project_id || "__unassigned__") !== projectFilter) {
        return false;
      }
      if (labelFilter !== "all") {
        const hasLabel =
          (st.tags ?? []).includes(labelFilter) ||
          st.versions.some((v) => (v.tags ?? []).includes(labelFilter));
        if (!hasLabel) return false;
      }
      if (!q) return true;
      const hay = [
        st.stack_title,
        st.project_name,
        st.project_short_name || "",
        st.source_session_title || "",
        ...(st.tags ?? []),
        ...st.versions.flatMap((v) => [
          v.title,
          v.name,
          v.summary,
          v.user_note || "",
          v.rel_path,
        ]),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [allStacks, projectFilter, labelFilter, searchText]);

  const timelineStacks = useMemo(() => {
    return [...filteredStacks].sort((a, b) => {
      const pinDiff = Number(Boolean(b.is_pinned)) - Number(Boolean(a.is_pinned));
      if (pinDiff !== 0) return pinDiff;
      return (b.latest_updated_at || "").localeCompare(a.latest_updated_at || "");
    });
  }, [filteredStacks]);

  const groupedByProject = useMemo(() => {
    const buckets = new Map<
      string,
      {
        key: string;
        projectId: string | null;
        projectName: string;
        projectColor: string;
        projectShape: string | undefined;
        stacks: WebAppStack[];
        totalVersions: number;
        latestUpdated: string;
        hasPinned: boolean;
      }
    >();

    for (const st of timelineStacks) {
      const key = st.project_id || "__unassigned__";
      const existing = buckets.get(key);
      if (existing) {
        existing.stacks.push(st);
        existing.totalVersions += st.version_count;
        if (st.is_pinned) existing.hasPinned = true;
        if ((st.latest_updated_at || "") > existing.latestUpdated) {
          existing.latestUpdated = st.latest_updated_at || "";
        }
      } else {
        const proj = st.project_id ? projectMap.get(st.project_id) : null;
        const visual = proj
          ? resolveProjectVisualStatus({ status: proj.status, verify_tier: proj.verify_tier })
          : null;
        buckets.set(key, {
          key,
          projectId: st.project_id,
          projectName: st.project_name || proj?.name || "独立会话网页",
          projectColor: st.project_color || visual?.colorVar || "var(--atlas-accent)",
          projectShape: st.project_shape,
          stacks: [st],
          totalVersions: st.version_count,
          latestUpdated: st.latest_updated_at || "",
          hasPinned: Boolean(st.is_pinned),
        });
      }
    }

    return Array.from(buckets.values()).sort((a, b) => {
      if (a.key === "__unassigned__" && b.key !== "__unassigned__") return 1;
      if (b.key === "__unassigned__" && a.key !== "__unassigned__") return -1;
      const pinDiff = Number(b.hasPinned) - Number(a.hasPinned);
      if (pinDiff !== 0) return pinDiff;
      return b.latestUpdated.localeCompare(a.latestUpdated);
    });
  }, [timelineStacks, projectMap]);

  const handlePromoteCanonical = useCallback(
    async (app: ProjectWebAppItem) => {
      setBusyActionId(app.id);
      try {
        await atlasApi.patchAppWeb(app.id, { is_canonical: true, origin: "human" });
        onNotify("success", "已设为定稿版本", app.title);
        await onRefresh();
      } catch (err) {
        onNotify("error", "设置定稿失败", err instanceof Error ? err.message : undefined);
      } finally {
        setBusyActionId(null);
      }
    },
    [onNotify, onRefresh]
  );

  const handleTogglePin = useCallback(
    async (app: ProjectWebAppItem) => {
      setBusyActionId(app.id);
      try {
        const nextPinned = !app.is_pinned;
        await atlasApi.patchAppWeb(app.id, { is_pinned: nextPinned, origin: "human" });
        onNotify("success", nextPinned ? "已置顶应用" : "已取消置顶", app.title);
        await onRefresh();
      } catch (err) {
        onNotify("error", "置顶操作失败", err instanceof Error ? err.message : undefined);
      } finally {
        setBusyActionId(null);
      }
    },
    [onNotify, onRefresh]
  );

  const handleToggleHidden = useCallback(
    async (app: ProjectWebAppItem) => {
      setBusyActionId(app.id);
      try {
        const nextHidden = !app.is_hidden;
        await atlasApi.patchAppWeb(app.id, { is_hidden: nextHidden, origin: "human" });
        onNotify(
          "success",
          nextHidden ? "已移出应用页" : "已恢复到应用页",
          app.title
        );
        await onRefresh();
      } catch (err) {
        onNotify("error", "更新显示状态失败", err instanceof Error ? err.message : undefined);
      } finally {
        setBusyActionId(null);
      }
    },
    [onNotify, onRefresh]
  );

  const queue = webApps?.preview_queue;
  const pendingRenderCount = (queue?.pending ?? 0) + (queue?.rendering ?? 0);
  const hiddenCount = webApps?.hidden_count ?? webApps?.stats?.hidden_count ?? 0;
  const availableLabels = webApps?.tags ?? [];

  const renderStackCollection = (stacks: WebAppStack[], showProjectHeader: boolean) => {
    if (viewMode === "list") {
      return (
        <div className="space-y-2.5">
          {stacks.map((st) => (
            <WebAppStackListRow
              key={st.stack_id}
              stack={st}
              showProjectHeader={showProjectHeader}
              previewNonce={previewNonce}
              busyActionId={busyActionId}
              onHoverEnter={schedulePeekOpen}
              onHoverLeave={schedulePeekClose}
              onDismissPeek={dismissPeekImmediate}
              onOpenViewer={(s, a) => setViewerState({ stack: s, app: a })}
              onPromoteCanonical={handlePromoteCanonical}
              onTogglePin={handleTogglePin}
              onToggleHidden={handleToggleHidden}
              onOpenCurate={(a, r) => setCurateTarget({ app: a, anchorRect: r })}
              onOpenProject={onOpenProject}
              onJumpSession={onJumpSession}
              onOpenAction={onOpenAction}
              onNotify={onNotify}
            />
          ))}
        </div>
      );
    }

    return (
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-5">
        {stacks.map((st) => (
          <WebAppStackCard
            key={st.stack_id}
            stack={st}
            showProjectHeader={showProjectHeader}
            previewNonce={previewNonce}
            busyActionId={busyActionId}
            onHoverEnter={schedulePeekOpen}
            onHoverLeave={schedulePeekClose}
            onDismissPeek={dismissPeekImmediate}
            onOpenViewer={(s, a) => setViewerState({ stack: s, app: a })}
            onPromoteCanonical={handlePromoteCanonical}
            onTogglePin={handleTogglePin}
            onToggleHidden={handleToggleHidden}
            onOpenCurate={(a, r) => setCurateTarget({ app: a, anchorRect: r })}
            onOpenProject={onOpenProject}
            onJumpSession={onJumpSession}
            onOpenAction={onOpenAction}
            onNotify={onNotify}
          />
        ))}
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Top Toolbar: Layout Switch + View Mode + Search + Sync & Hidden Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <DetentSwitch<WebLayoutMode>
            layoutId="apps-web-layout-detent"
            ariaLabel="项目网页排列方式"
            size="xs"
            value={layoutMode}
            onChange={handleLayoutChange}
            options={[
              { id: "grouped", label: "按课题分组", accentTone: "accent" },
              { id: "timeline", label: "按时间线", accentTone: "verified" },
            ]}
          />

          <UniversalViewModeToggle
            value={viewMode}
            onChange={setViewMode}
            listLabel="列表视图"
            gridLabel="卡片视图"
          />

          {availableLabels.length > 0 && (
            <select
              aria-label="按标签筛选"
              value={labelFilter}
              onChange={(e) => setLabelFilter(e.target.value)}
              className="px-2.5 py-1 rounded-[8px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-xs text-[var(--atlas-ink-secondary)] focus:outline-none focus:border-[var(--atlas-accent)]"
            >
              <option value="all">全部标签</option>
              {availableLabels.slice(0, 20).map((item) => (
                <option key={item.tag} value={item.tag}>
                  {item.tag} ({item.count})
                </option>
              ))}
            </select>
          )}

          {pendingRenderCount > 0 && (
            <span className="inline-flex items-center gap-1.5 text-[11px] font-mono text-[var(--atlas-accent)]">
              <Loader2 className="w-3 h-3 animate-spin" />
              渲染预览 {queue?.ready ?? 0}/{(queue?.ready ?? 0) + pendingRenderCount}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder="筛选标题、标签或课题..."
              className="w-52 pl-8 pr-3 py-1 rounded-[9px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
          </div>

          <button
            type="button"
            onClick={onToggleIncludeHidden}
            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-[8px] border text-xs transition-colors ${
              includeHidden
                ? "border-amber-500/55 bg-amber-500/12 text-amber-700 [.dark_&]:text-amber-300 font-medium"
                : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
            }`}
          >
            {includeHidden ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            <span>显示已移出应用{hiddenCount > 0 ? ` (${hiddenCount})` : ""}</span>
          </button>

          <TactileButton
            theme={theme}
            size="xs"
            variant="teal-lock"
            disabled={syncingWebApps}
            onClick={() => void onSyncWebApps()}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncingWebApps ? "animate-spin" : ""}`} />
            <span>增量扫描与刷新预览</span>
          </TactileButton>

          <UsageHelpPopover
            items={[
              "悬停卡片即可预览大图、一句话摘要、生成会话与重复副本路径",
              "多版本叠卡可直接点击右下角箭头切换，或点击版本数展开对比并设为定稿",
              "点击卡片打开交互弹窗，顶部支持切换版本与引用问 AI / 手绘草稿修改",
            ]}
          />
        </div>
      </div>

      {/* Project Identity Filter Bar (Exact Atlas Geometry Shape + Color Accent) */}
      {(webApps?.projects ?? []).length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setProjectFilter("all")}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[8px] text-xs border transition-colors ${
              projectFilter === "all"
                ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
            }`}
          >
            <span>全部课题</span>
            <span className="font-mono text-[10.5px] opacity-75">
              {webApps?.total_stacks ?? allStacks.length}
            </span>
          </button>

          {(webApps?.projects ?? []).map((p) => {
            const key = p.project_id || "__unassigned__";
            const active = projectFilter === key;
            const color = p.project_color || "var(--atlas-accent)";
            const shape = resolveWebAppShape(p.project_shape, p.project_id, p.project_name);
            return (
              <button
                key={key}
                type="button"
                onClick={() => setProjectFilter(key)}
                style={
                  active
                    ? { borderColor: color, backgroundColor: `${color}18`, color }
                    : undefined
                }
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[8px] text-xs border transition-colors ${
                  active
                    ? "font-medium"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                <ProjectShapeIcon
                  shape={shape}
                  color={color}
                  fill={`${color}24`}
                  size={13}
                />
                <span className="max-w-[180px] truncate">
                  {p.project_short_name || p.project_name}
                </span>
                <span className="font-mono text-[10.5px] opacity-75">
                  {p.stack_count ?? p.count}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {/* Content Area */}
      {!webApps && loading ? (
        <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-10 flex items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
          <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)]" />
          正在加载项目网页与预览缩略图...
        </div>
      ) : timelineStacks.length === 0 ? (
        <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-10 text-center text-xs text-[var(--atlas-ink-muted)]">
          当前筛选条件下暂无项目网页。可点击「增量扫描与刷新预览」发现最新交互页面。
        </div>
      ) : layoutMode === "grouped" ? (
        <div className="space-y-6">
          {groupedByProject.map((grp) => {
            const shape = resolveWebAppShape(
              grp.projectShape,
              grp.projectId,
              grp.projectName
            );
            return (
              <section key={grp.key} className="space-y-3">
                <div className="flex items-center justify-between gap-2 pb-1.5 border-b border-[var(--atlas-border)]">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      aria-hidden="true"
                      className="w-1 h-4 rounded-full shrink-0"
                      style={{ backgroundColor: grp.projectColor }}
                    />
                    <ProjectShapeIcon
                      shape={shape}
                      color={grp.projectColor}
                      fill={`${grp.projectColor}24`}
                      size={16}
                    />
                    {grp.projectId ? (
                      <button
                        type="button"
                        onClick={() => onOpenProject(grp.projectId!)}
                        className="text-sm font-semibold text-[var(--atlas-ink)] hover:text-[var(--atlas-accent)] transition-colors truncate"
                      >
                        {grp.projectName}
                      </button>
                    ) : (
                      <span className="text-sm font-semibold text-[var(--atlas-ink)] truncate">
                        {grp.projectName}
                      </span>
                    )}
                    <span className="text-[11px] font-mono text-[var(--atlas-ink-muted)] shrink-0">
                      {grp.stacks.length} 组
                      {grp.totalVersions > grp.stacks.length
                        ? ` · 共 ${grp.totalVersions} 个版本`
                        : ""}
                    </span>
                  </div>
                </div>

                {renderStackCollection(grp.stacks, false)}
              </section>
            );
          })}
        </div>
      ) : (
        renderStackCollection(timelineStacks, true)
      )}

      {/* Rich Hover Peek Card Portal */}
      <WebAppPeekPopover
        peek={peekState}
        theme={theme}
        previewNonce={previewNonce}
        onEnterPeek={keepPeekOpen}
        onLeavePeek={schedulePeekClose}
        onOpenViewer={(s, a) => {
          dismissPeekImmediate();
          setViewerState({ stack: s, app: a });
        }}
        onOpenCurate={(a, r) => {
          dismissPeekImmediate();
          setCurateTarget({ app: a, anchorRect: r });
        }}
        onJumpSession={(sid) => {
          dismissPeekImmediate();
          onJumpSession(sid);
        }}
        onOpenAction={onOpenAction}
        onNotify={onNotify}
      />

      {/* Inline Maintenance / Curation Popover (`管理`) */}
      <WebAppCuratePopover
        target={curateTarget}
        theme={theme}
        allProjects={allProjects}
        onClose={() => setCurateTarget(null)}
        onSaved={onRefresh}
        onNotify={onNotify}
      />

      {/* Embedded Interactive Iframe Viewer Modal */}
      <WebAppViewerModal
        stack={viewerState?.stack ?? null}
        activeApp={viewerState?.app ?? null}
        theme={theme}
        onSelectVersion={(nextApp) =>
          setViewerState((prev) => (prev ? { ...prev, app: nextApp } : null))
        }
        onClose={() => setViewerState(null)}
        onOpenCurate={(a, r) => setCurateTarget({ app: a, anchorRect: r })}
        onJumpSession={onJumpSession}
        onOpenAction={onOpenAction}
        onNotify={onNotify}
      />
    </div>
  );
}
