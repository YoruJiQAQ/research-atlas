import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  CheckCircle2,
  Clock,
  Compass,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  FolderOpen,
  Layers,
  Loader2,
  Maximize2,
  MessageSquare,
  MessageSquarePlus,
  Minimize2,
  Pin,
  SlidersHorizontal,
  X,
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
  WebAppCurationPatchRequest,
  WebAppStack,
} from "../../types/atlas";
import type { ThemeMode } from "../../types/ui";
import {
  getProjectGeometry,
  type ProjectShapeKind,
  ProjectShapeIcon,
} from "../Glyphs";
import { summonPageQuoteSketch } from "../PageQuoteSketchOverlay";
import { summonProjectStructure } from "../ProjectStructurePopover";
import { IconActionBtn, TactileButton } from "../TactileUI";
import { WebAppPreview } from "./WebAppPreview";

export function resolveWebAppShape(
  rawShape: string | undefined,
  projectId: string | null,
  projectName: string
): ProjectShapeKind {
  if (
    rawShape === "umbrella" ||
    rawShape === "diamond" ||
    rawShape === "hexagon" ||
    rawShape === "triangle" ||
    rawShape === "pentagon" ||
    rawShape === "square"
  ) {
    return rawShape;
  }
  return getProjectGeometry({ id: projectId, name: projectName }).shape;
}

/* ---------------------------------------------------------------------------
 * 1. Rich Hover Peek Popover (Viewport-Clamped, Non-Occluding, Bridge Corridor)
 * --------------------------------------------------------------------------- */
export interface WebAppPeekState {
  stack: WebAppStack;
  app: ProjectWebAppItem;
  anchorRect: DOMRect;
}

export function WebAppPeekPopover({
  peek,
  theme,
  previewNonce,
  onEnterPeek,
  onLeavePeek,
  onOpenViewer,
  onOpenCurate,
  onJumpSession,
  onOpenAction,
  onNotify,
}: {
  peek: WebAppPeekState | null;
  theme: ThemeMode;
  previewNonce: number;
  onEnterPeek: () => void;
  onLeavePeek: () => void;
  onOpenViewer: (stack: WebAppStack, app: ProjectWebAppItem) => void;
  onOpenCurate: (app: ProjectWebAppItem, rect: DOMRect) => void;
  onJumpSession: (sessionId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [coords, setCoords] = useState<{
    left: number;
    top: number;
    side: "left" | "right";
  }>({ left: -9999, top: -9999, side: "right" });

  useLayoutEffect(() => {
    if (!peek || typeof window === "undefined") return;
    const panelW = 376;
    const panelH = panelRef.current?.offsetHeight || 430;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const gap = 12;
    const r = peek.anchorRect;

    const spaceRight = vw - r.right - gap;
    const spaceLeft = r.left - gap;
    let side: "left" | "right" = "right";
    let left = r.right + gap;
    if (spaceRight < panelW && spaceLeft >= spaceRight) {
      side = "left";
      left = r.left - panelW - gap;
    }
    left = Math.max(12, Math.min(vw - panelW - 12, left));
    let top = r.top - 8;
    top = Math.max(12, Math.min(vh - panelH - 12, top));
    setCoords({ left: Math.round(left), top: Math.round(top), side });
  }, [peek]);

  if (!peek || typeof document === "undefined") return null;

  const { stack, app } = peek;
  const isDark = theme === "dark";
  const accentColor = app.project_color || stack.project_color || "var(--atlas-accent)";
  const shape = resolveWebAppShape(
    app.project_shape || stack.project_shape,
    app.project_id,
    app.project_name
  );
  const allLabels = Array.from(
    new Set([...(app.auto_tags ?? []), ...(app.user_tags ?? []), ...(app.tags ?? [])])
  ).filter(Boolean);
  const duplicatePaths = (app.duplicate_paths ?? []).filter(Boolean);
  const dupCount = duplicatePaths.length;
  const sessionId = app.source_session_id || stack.source_session_id;
  const sessionTitle = app.source_session_title || stack.source_session_title;

  return createPortal(
    <div
      ref={panelRef}
      onMouseEnter={onEnterPeek}
      onMouseLeave={onLeavePeek}
      style={{
        left: `${coords.left}px`,
        top: `${coords.top}px`,
        width: "376px",
        backgroundColor: isDark ? "rgba(15, 22, 34, 0.96)" : "rgba(255, 255, 255, 0.97)",
        boxShadow: isDark
          ? "0 22px 48px -12px rgba(2, 6, 23, 0.82), 0 0 0 1px rgba(148, 163, 184, 0.18)"
          : "0 20px 44px -12px rgba(15, 23, 42, 0.24), 0 0 0 1px rgba(15, 23, 42, 0.08)",
      }}
      className="fixed z-[82] rounded-[14px] backdrop-blur-md p-3 space-y-2.5 pointer-events-auto"
    >
      {/* Invisible Hover Bridge Corridor so moving pointer from card -> Peek never dismisses */}
      <div
        aria-hidden="true"
        className="absolute inset-y-0"
        style={{
          width: "16px",
          ...(coords.side === "right" ? { left: "-16px" } : { right: "-16px" }),
        }}
      />

      {/* Enlarged 16:10 Preview Screenshot */}
      <div
        onClick={() => onOpenViewer(stack, app)}
        className="rounded-[9px] overflow-hidden cursor-pointer ring-1 ring-black/8 [.dark_&]:ring-white/10"
      >
        <WebAppPreview app={app} revisionNonce={previewNonce} eager />
      </div>

      {/* Header: Project Shape + Title */}
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-2 text-[11px]">
          <span className="inline-flex items-center gap-1.5 min-w-0 font-medium" style={{ color: accentColor }}>
            <ProjectShapeIcon shape={shape} color={accentColor} fill={`${accentColor}22`} size={13} />
            <span className="truncate">{app.project_short_name || app.project_name}</span>
          </span>
          <span className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] shrink-0">
            {app.app_kind_label} · {formatBytes(app.size_bytes)}
          </span>
        </div>
        <h4 className="text-[13.5px] font-semibold text-[var(--atlas-ink)] leading-snug">
          {app.title}
        </h4>
      </div>

      {/* Plain-Chinese 1-Sentence Summary */}
      {app.summary && (
        <div className="rounded-[9px] bg-[var(--atlas-surface-elevated)]/90 px-2.5 py-2 text-[12px] leading-relaxed text-[var(--atlas-ink-secondary)]">
          {app.summary}
        </div>
      )}

      {/* User Note if present */}
      {app.user_note && (
        <div className="text-[11.5px] text-[var(--atlas-ink)] bg-amber-500/10 border border-amber-500/25 rounded-[8px] px-2.5 py-1.5">
          备注：{app.user_note}
        </div>
      )}

      {/* Auto & User Labels as Clean Quiet Text List */}
      {allLabels.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[10.5px] text-[var(--atlas-ink-secondary)]">
          {allLabels.slice(0, 6).map((kw) => (
            <span
              key={kw}
              className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface-subtle)] border border-[var(--atlas-border)]"
            >
              {kw}
            </span>
          ))}
        </div>
      )}

      {/* Exact Creation & Modification Timestamps */}
      <div className="grid grid-cols-2 gap-2 text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
        <div className="flex items-center gap-1 truncate">
          <Clock className="w-3 h-3 shrink-0" />
          <span>创建 {formatDateTime(app.created_at || app.mtime_iso)}</span>
        </div>
        <div className="truncate text-right">
          更新 {formatDateTime(app.updated_at || app.mtime_iso)}
        </div>
      </div>

      {/* Source Conversation Jump */}
      {sessionId && (
        <button
          type="button"
          onClick={() => onJumpSession(sessionId)}
          className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-[8px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/70 hover:border-[var(--atlas-accent)] text-left transition-colors"
        >
          <span className="inline-flex items-center gap-1.5 text-[11px] text-[var(--atlas-ink)] min-w-0">
            <MessageSquare className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
            <span className="truncate">
              源自会话：{sessionTitle || sessionId.slice(0, 12)}
            </span>
          </span>
          <ExternalLink className="w-3 h-3 text-[var(--atlas-ink-muted)] shrink-0" />
        </button>
      )}

      {/* Folded Exact SHA-256 Duplicates Path Inspection */}
      {dupCount > 0 && (
        <div className="rounded-[8px] bg-[var(--atlas-surface-subtle)]/75 px-2.5 py-1.5 space-y-1 text-[10.5px] text-[var(--atlas-ink-muted)]">
          <div className="font-medium text-[var(--atlas-ink-secondary)]">
            已折叠 {dupCount} 处内容完全相同的副本：
          </div>
          {duplicatePaths.slice(0, 3).map((dp) => (
            <div key={dp} className="font-mono truncate" title={dp}>
              {dp}
            </div>
          ))}
        </div>
      )}

      {/* Path & Quick Vector Actions */}
      <div className="pt-2 border-t border-[var(--atlas-border)] flex items-center justify-between gap-2">
        <span
          className="font-mono text-[10px] text-[var(--atlas-ink-muted)] truncate"
          title={app.abs_path}
        >
          {app.rel_path}
        </span>

        <div className="flex items-center gap-1 shrink-0">
          <IconActionBtn
            size="xs"
            tone="orbit"
            icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
            label="引用此网页问 AI 或画草稿"
            onClick={() => {
              summonPageQuoteSketch({
                surface: "apps_web_card",
                surface_label_zh: `项目网页：${app.title}`,
                project_id: app.project_id,
                project_name: app.project_name,
                file_id: app.file_id,
                file_name: app.name,
                file_abs_path: app.abs_path,
                file_rel_path: app.rel_path,
                ui_component_path: "frontend/src/components/apps/ProjectWebAppsTab.tsx",
                extra_summary: app.summary || undefined,
              });
            }}
          />
          {(app.project_id || app.file_id) && (
            <IconActionBtn
              size="xs"
              icon={<Compass className="w-3.5 h-3.5" />}
              label="在项目中的位置"
              onClick={(e) => {
                summonProjectStructure({
                  projectId: app.project_id,
                  targetFileId: app.file_id,
                  clientX: e.clientX,
                  clientY: e.clientY,
                  fallbackTitle: app.project_name || app.title,
                  mode: "cursor",
                });
              }}
            />
          )}
          <IconActionBtn
            size="xs"
            icon={<SlidersHorizontal className="w-3.5 h-3.5" />}
            label="管理归属与标签"
            onClick={(e) => {
              onOpenCurate(app, e.currentTarget.getBoundingClientRect());
            }}
          />
          <IconActionBtn
            size="xs"
            icon={<Copy className="w-3.5 h-3.5" />}
            label="复制文件路径"
            onClick={() => {
              void copyToClipboard(app.abs_path).then(() =>
                onNotify("success", "已复制文件路径", app.name)
              );
            }}
          />
          <IconActionBtn
            size="xs"
            icon={<FolderOpen className="w-3.5 h-3.5" />}
            label="在资源管理器打开"
            onClick={() => onOpenAction("explorer_select", { path: app.abs_path })}
          />
        </div>
      </div>
    </div>,
    document.body
  );
}

/* ---------------------------------------------------------------------------
 * 2. Inline Maintenance / Curation Popover (`管理`)
 * --------------------------------------------------------------------------- */
export interface WebAppCurateState {
  app: ProjectWebAppItem;
  anchorRect: DOMRect;
}

export function WebAppCuratePopover({
  target,
  theme,
  allProjects,
  onClose,
  onSaved,
  onNotify,
}: {
  target: WebAppCurateState | null;
  theme: ThemeMode;
  allProjects: ProjectSummary[];
  onClose: () => void;
  onSaved: () => Promise<void>;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [coords, setCoords] = useState<{ left: number; top: number }>({ left: 40, top: 40 });
  const [customTitle, setCustomTitle] = useState("");
  const [customProjectId, setCustomProjectId] = useState("");
  const [userLabelsText, setUserLabelsText] = useState("");
  const [userNote, setUserNote] = useState("");
  const [isCanonical, setIsCanonical] = useState(false);
  const [isPinned, setIsPinned] = useState(false);
  const [isHidden, setIsHidden] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!target) return;
    const a = target.app;
    setCustomTitle(a.custom_title || "");
    setCustomProjectId(a.custom_project_id ?? a.project_id ?? "");
    setUserLabelsText((a.user_tags ?? []).join("，"));
    setUserNote(a.user_note || "");
    setIsCanonical(Boolean(a.is_canonical));
    setIsPinned(Boolean(a.is_pinned));
    setIsHidden(Boolean(a.is_hidden));
  }, [target]);

  useLayoutEffect(() => {
    if (!target || typeof window === "undefined") return;
    const panelW = 336;
    const panelH = panelRef.current?.offsetHeight || 390;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const r = target.anchorRect;
    let left = r.right - panelW;
    if (left < 12) left = r.left;
    left = Math.max(12, Math.min(vw - panelW - 12, left));
    let top = r.bottom + 8;
    if (top + panelH > vh - 12 && r.top > panelH + 12) {
      top = r.top - panelH - 8;
    }
    top = Math.max(12, Math.min(vh - panelH - 12, top));
    setCoords({ left: Math.round(left), top: Math.round(top) });
  }, [target]);

  useEffect(() => {
    if (!target) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [target, onClose]);

  if (!target || typeof document === "undefined") return null;

  const isDark = theme === "dark";
  const app = target.app;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      const parsedLabels = userLabelsText
        .split(/[,，;；\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const body: WebAppCurationPatchRequest = {
        custom_title: customTitle.trim() || null,
        custom_project_id: customProjectId || null,
        user_tags: parsedLabels,
        user_note: userNote.trim() || null,
        is_canonical: isCanonical,
        is_pinned: isPinned,
        is_hidden: isHidden,
        origin: "human",
      };
      await atlasApi.patchAppWeb(app.id, body);
      onNotify("success", "已保存网页整理设置", customTitle.trim() || app.title);
      await onSaved();
      onClose();
    } catch (err) {
      onNotify("error", "保存失败", err instanceof Error ? err.message : undefined);
    } finally {
      setSaving(false);
    }
  };

  return createPortal(
    <div className="fixed inset-0 z-[96]" onClick={onClose}>
      <div
        ref={panelRef}
        onClick={(e) => e.stopPropagation()}
        style={{
          left: `${coords.left}px`,
          top: `${coords.top}px`,
          width: "336px",
          backgroundColor: isDark ? "#0F1622" : "#FFFFFF",
        }}
        className="fixed rounded-[14px] border border-[var(--atlas-border-strong)] shadow-2xl p-4 space-y-3 text-xs"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="font-semibold text-[var(--atlas-ink)] truncate">
            管理网页：{app.title}
          </div>
          <IconActionBtn size="xs" icon={<X className="w-3.5 h-3.5" />} label="关闭" onClick={onClose} />
        </div>

        <form onSubmit={(e) => void handleSave(e)} className="space-y-2.5">
          {/* Quick Status Toggles */}
          <div className="grid grid-cols-3 gap-1.5">
            <button
              type="button"
              onClick={() => setIsCanonical((v) => !v)}
              className={`inline-flex items-center justify-center gap-1 py-1.5 px-2 rounded-[8px] border text-[11px] font-medium transition-colors ${
                isCanonical
                  ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-700 [.dark_&]:text-emerald-300"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)]"
              }`}
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              <span>设为定稿</span>
            </button>

            <button
              type="button"
              onClick={() => setIsPinned((v) => !v)}
              className={`inline-flex items-center justify-center gap-1 py-1.5 px-2 rounded-[8px] border text-[11px] font-medium transition-colors ${
                isPinned
                  ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)]"
              }`}
            >
              <Pin className="w-3.5 h-3.5" />
              <span>置顶应用</span>
            </button>

            <button
              type="button"
              onClick={() => setIsHidden((v) => !v)}
              className={`inline-flex items-center justify-center gap-1 py-1.5 px-2 rounded-[8px] border text-[11px] font-medium transition-colors ${
                isHidden
                  ? "border-amber-500/60 bg-amber-500/15 text-amber-700 [.dark_&]:text-amber-300"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)]"
              }`}
            >
              {isHidden ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
              <span>{isHidden ? "已移出" : "移出应用页"}</span>
            </button>
          </div>

          <div className="space-y-1">
            <label className="block text-[11px] text-[var(--atlas-ink-muted)]">归属课题</label>
            <select
              value={customProjectId}
              onChange={(e) => setCustomProjectId(e.target.value)}
              className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)]"
            >
              <option value="">自动归属 / 未指定</option>
              {allProjects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.short_label || p.name}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label className="block text-[11px] text-[var(--atlas-ink-muted)]">
              自定义标题（留空恢复原名）
            </label>
            <input
              type="text"
              value={customTitle}
              onChange={(e) => setCustomTitle(e.target.value)}
              placeholder={app.raw_title || app.title}
              className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
          </div>

          <div className="space-y-1">
            <label className="block text-[11px] text-[var(--atlas-ink-muted)]">
              自定义标签（空格或逗号分隔）
            </label>
            <input
              type="text"
              value={userLabelsText}
              onChange={(e) => setUserLabelsText(e.target.value)}
              placeholder="例如：组会展示 论文配图"
              className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
          </div>

          <div className="space-y-1">
            <label className="block text-[11px] text-[var(--atlas-ink-muted)]">备注说明</label>
            <textarea
              rows={2}
              value={userNote}
              onChange={(e) => setUserNote(e.target.value)}
              placeholder="记录此版本用途、适用参数或待修改处..."
              className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
            >
              取消
            </button>
            <TactileButton
              type="submit"
              theme={theme}
              size="xs"
              variant="teal-lock"
              active
              disabled={saving}
            >
              {saving && <Loader2 className="w-3 h-3 animate-spin" />}
              保存更改
            </TactileButton>
          </div>
        </form>
      </div>
    </div>,
    document.body
  );
}

/* ---------------------------------------------------------------------------
 * 3. Embedded Interactive Iframe Viewer Modal (with Version Switcher + Quote/AI)
 * --------------------------------------------------------------------------- */
export function WebAppViewerModal({
  stack,
  activeApp,
  theme,
  onSelectVersion,
  onClose,
  onOpenCurate,
  onJumpSession,
  onOpenAction,
  onNotify,
}: {
  stack: WebAppStack | null;
  activeApp: ProjectWebAppItem | null;
  theme: ThemeMode;
  onSelectVersion: (app: ProjectWebAppItem) => void;
  onClose: () => void;
  onOpenCurate: (app: ProjectWebAppItem, rect: DOMRect) => void;
  onJumpSession: (sessionId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}) {
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if (!activeApp) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeApp, onClose]);

  if (!activeApp || typeof document === "undefined") return null;

  const isDark = theme === "dark";
  const modalBg = isDark ? "#0F1622" : "#FFFFFF";
  const modalHeaderBg = isDark ? "#131C2B" : "#F8FAFC";
  const versions = stack?.versions && stack.versions.length > 0 ? stack.versions : [activeApp];
  const accentColor = activeApp.project_color || stack?.project_color || "var(--atlas-accent)";
  const shape = resolveWebAppShape(
    activeApp.project_shape || stack?.project_shape,
    activeApp.project_id,
    activeApp.project_name
  );
  const sessionId = activeApp.source_session_id || stack?.source_session_id;

  return createPortal(
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center p-3 sm:p-5"
      onClick={onClose}
    >
      <div className="fixed inset-0 bg-slate-950/65 backdrop-blur-sm" />
      <div
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        style={{ backgroundColor: modalBg }}
        className={`relative z-10 rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-2xl flex flex-col overflow-hidden transition-all ${
          fullscreen ? "w-[98vw] h-[95vh]" : "w-full max-w-6xl h-[88vh]"
        }`}
      >
        <div
          style={{ backgroundColor: modalHeaderBg }}
          className="shrink-0 px-4 py-2.5 border-b border-[var(--atlas-border)] flex flex-wrap items-center justify-between gap-2.5"
        >
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            <ProjectShapeIcon
              shape={shape}
              color={accentColor}
              fill={`${accentColor}24`}
              size={18}
            />
            <div className="min-w-0">
              <div className="text-sm font-semibold text-[var(--atlas-ink)] truncate">
                {activeApp.title}
              </div>
              <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                {activeApp.project_name} · 创建 {formatDateTime(activeApp.created_at || activeApp.mtime_iso)} · 更新于{" "}
                {formatRelativeTime(activeApp.updated_at || activeApp.mtime_iso)}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {/* Multi-Version Dropdown Switcher */}
            {versions.length > 1 && (
              <div className="inline-flex items-center gap-1 px-2 py-1 rounded-[8px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-xs">
                <Layers className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                <select
                  aria-label="切换网页版本"
                  value={activeApp.id}
                  onChange={(e) => {
                    const found = versions.find((v) => v.id === e.target.value);
                    if (found) onSelectVersion(found);
                  }}
                  className="bg-transparent text-xs text-[var(--atlas-ink)] focus:outline-none max-w-[200px]"
                >
                  {versions.map((v, idx) => (
                    <option key={v.id} value={v.id}>
                      {v.is_canonical ? "★ " : ""}v{versions.length - idx} · {v.name} (
                      {formatDateTime(v.updated_at || v.mtime_iso).slice(5)})
                    </option>
                  ))}
                </select>
              </div>
            )}

            {/* Quote-to-AI / Draw Sketch Annotation */}
            <TactileButton
              theme={theme}
              size="xs"
              variant="amber-ignition"
              onClick={() => {
                summonPageQuoteSketch({
                  surface: "web_app_viewer",
                  surface_label_zh: `项目网页预览：${activeApp.title}`,
                  project_id: activeApp.project_id,
                  project_name: activeApp.project_name,
                  file_id: activeApp.file_id,
                  file_name: activeApp.name,
                  file_abs_path: activeApp.abs_path,
                  file_rel_path: activeApp.rel_path,
                  ui_component_path: "frontend/src/components/apps/WebAppOverlays.tsx",
                  extra_summary: activeApp.summary || undefined,
                });
              }}
              title="引用此网页向 AI 提问或手绘草稿修改"
            >
              <MessageSquarePlus className="w-3.5 h-3.5" />
              <span>引用问 AI</span>
            </TactileButton>

            {sessionId && (
              <IconActionBtn
                tone="accent"
                icon={<MessageSquare className="w-3.5 h-3.5" />}
                label="查看生成会话"
                onClick={() => {
                  onClose();
                  onJumpSession(sessionId);
                }}
              />
            )}

            {(activeApp.project_id || activeApp.file_id) && (
              <IconActionBtn
                icon={<Compass className="w-3.5 h-3.5" />}
                label="在项目中的位置"
                onClick={(e) => {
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
              icon={<SlidersHorizontal className="w-3.5 h-3.5" />}
              label="管理归属与定稿"
              onClick={(e) => onOpenCurate(activeApp, e.currentTarget.getBoundingClientRect())}
            />

            <IconActionBtn
              icon={fullscreen ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
              label={fullscreen ? "退出全屏" : "全屏显示"}
              onClick={() => setFullscreen((v) => !v)}
            />

            <IconActionBtn
              icon={<ExternalLink className="w-3.5 h-3.5" />}
              label="在新标签页打开"
              onClick={() => window.open(activeApp.serve_url, "_blank", "noopener,noreferrer")}
            />

            <IconActionBtn
              icon={<Copy className="w-3.5 h-3.5" />}
              label="复制文件路径"
              onClick={() => {
                void copyToClipboard(activeApp.abs_path).then(() =>
                  onNotify("success", "已复制文件路径", activeApp.name)
                );
              }}
            />

            <IconActionBtn
              icon={<FolderOpen className="w-3.5 h-3.5" />}
              label="在资源管理器打开"
              onClick={() => onOpenAction("explorer_select", { path: activeApp.abs_path })}
            />

            <IconActionBtn
              icon={<X className="w-4 h-4" />}
              label="关闭 (Esc)"
              onClick={onClose}
            />
          </div>
        </div>

        <iframe
          key={activeApp.id}
          title={activeApp.title}
          src={activeApp.serve_url}
          className="w-full flex-1 bg-white border-0"
          sandbox="allow-scripts allow-same-origin allow-downloads allow-popups"
        />
      </div>
    </div>,
    document.body
  );
}
