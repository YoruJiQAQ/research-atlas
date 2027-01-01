import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Copy,
  Cpu,
  FolderOpen,
  Globe,
  RefreshCw,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { copyToClipboard } from "../lib/format";
import type {
  AppsHubOverviewResponse,
  ArchiveGuideRecord,
  OpenActionKind,
  OptionalModulesConfig,
  ProjectSummary,
} from "../types/atlas";
import type { SettingsTab, ThemeMode } from "../types/ui";
import { AtlasMarkdown } from "./AtlasMarkdown";
import { IconActionBtn } from "./TactileUI";
import { ComputeConsoleTab } from "./apps/ComputeConsoleTab";
import { LiveSessionsTab } from "./apps/LiveSessionsTab";
import { ProjectWebAppsTab } from "./apps/ProjectWebAppsTab";

interface AppsHubProps {
  isActive: boolean;
  theme: ThemeMode;
  allProjects: ProjectSummary[];
  activeGroupId?: string | null;
  optionalModules?: OptionalModulesConfig;
  onEnableComputeOps?: () => Promise<void>;
  onOpenSettings?: (tab?: SettingsTab) => void;
  onOpenProject: (projectId: string) => void;
  onJumpSession: (sessionId: string, coordinate?: number | null) => void;
  onOpenAction: (
    kind: OpenActionKind,
    payload: { path?: string; session_id?: string; prompt?: string }
  ) => void;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

type AppsSubTab = "web" | "compute" | "sessions";

export function AppsHub({
  isActive,
  theme,
  allProjects,
  activeGroupId,
  optionalModules,
  onEnableComputeOps,
  onOpenSettings,
  onOpenProject,
  onJumpSession,
  onOpenAction,
  onNotify,
}: AppsHubProps) {
  const [subTab, setSubTab] = useState<AppsSubTab>("web");
  const [data, setData] = useState<AppsHubOverviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [includeHidden, setIncludeHidden] = useState(false);
  const [syncingWebApps, setSyncingWebApps] = useState(false);
  const [previewNonce, setPreviewNonce] = useState(0);
  const prevQueueSigRef = useRef<string>("");
  const overviewSeqRef = useRef<number>(0);

  // Shared Runbook / Guide Markdown Reader Modal
  const [docModal, setDocModal] = useState<{
    title: string;
    path: string;
    content: string;
  } | null>(null);

  const loadOverview = useCallback(
    async (silent = false) => {
      const seq = ++overviewSeqRef.current;
      if (!silent) setLoading(true);
      try {
        const ov = await atlasApi.getAppsOverview({
          include_hidden: includeHidden,
          group_id: activeGroupId && activeGroupId !== "all" ? activeGroupId : undefined,
        });
        if (seq !== overviewSeqRef.current) return;
        setData(ov);

        const nextReady = ov.web_apps?.preview_queue?.ready ?? 0;
        const nextFailed = ov.web_apps?.preview_queue?.failed ?? 0;
        const nextSig = `${nextReady}:${nextFailed}`;
        if (prevQueueSigRef.current && nextSig !== prevQueueSigRef.current) {
          setPreviewNonce((n) => n + 1);
        }
        prevQueueSigRef.current = nextSig;
      } catch {
        // Retain last good snapshot across transient polling blips
      } finally {
        if (!silent && seq === overviewSeqRef.current) setLoading(false);
      }
    },
    [includeHidden, activeGroupId]
  );

  // Adaptive low-overhead polling: pause completely when tab is hidden; 3s while rendering previews, 15s on compute/sessions, 60s on idle web tab
  const isRenderingPreviews = Boolean(
    data?.web_apps?.preview_queue?.running ||
      (data?.web_apps?.preview_queue?.pending ?? 0) > 0 ||
      (data?.web_apps?.preview_queue?.rendering ?? 0) > 0
  );

  useEffect(() => {
    if (!isActive) return;
    if (!document.hidden) {
      void loadOverview(Boolean(data));
    }
    const intervalMs = isRenderingPreviews ? 3000 : subTab === "web" ? 60000 : 15000;
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void loadOverview(true);
      }
    }, intervalMs);
    const onVisibility = () => {
      if (!document.hidden) {
        void loadOverview(true);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [isActive, loadOverview, isRenderingPreviews, subTab]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!docModal) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDocModal(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [docModal]);

  const handleSyncWebApps = useCallback(async () => {
    setSyncingWebApps(true);
    try {
      const res = await atlasApi.syncAppsWeb({ force_previews: false });
      setPreviewNonce((n) => n + 1);
      onNotify(
        "success",
        "已完成网页增量扫描",
        `发现 ${res.discovered} 项 · 新增 ${res.added} · 队列预览 ${res.queued_previews} 项`
      );
      await loadOverview(true);
    } catch (err) {
      onNotify("error", "扫描失败", err instanceof Error ? err.message : undefined);
    } finally {
      setSyncingWebApps(false);
    }
  }, [loadOverview, onNotify]);

  const handleOpenComputeDoc = useCallback(
    async (path: string, title: string) => {
      try {
        const res = await atlasApi.getComputeDoc(path);
        setDocModal({
          title,
          path: res.path,
          content: res.ext === ".json" ? "```json\n" + res.content + "\n```" : res.content,
        });
      } catch (err) {
        onNotify("error", "无法读取文档", err instanceof Error ? err.message : undefined);
      }
    },
    [onNotify]
  );

  const handleOpenGuide = useCallback(async (guide: ArchiveGuideRecord) => {
    try {
      const res = await atlasApi.getGuides({ include_content: true, limit: 60 });
      const found = res.items.find((g) => g.id === guide.id) ?? guide;
      setDocModal({
        title: found.title,
        path: found.file_path,
        content: found.content_md || found.content_preview || found.summary,
      });
    } catch {
      setDocModal({
        title: guide.title,
        path: guide.file_path,
        content: guide.content_preview || guide.summary,
      });
    }
  }, []);

  const counts = data?.counts;
  const compute = data?.compute;
  const computeEnabled = optionalModules
    ? Boolean(optionalModules.compute_ops)
    : compute?.enabled !== false;
  const isDark = theme === "dark";
  const modalBg = isDark ? "#0F1622" : "#FFFFFF";
  const modalHeaderBg = isDark ? "#131C2B" : "#F8FAFC";
  const activeComputeCount = computeEnabled
    ? Math.max(counts?.active_compute_tasks ?? 0, counts?.active_compute_jobs ?? 0)
    : 0;

  return (
    <div className="space-y-4 pb-16">
      {/* Unified Sub-Navigation Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex items-center gap-1 p-1 rounded-full bg-[var(--atlas-surface)] border border-[var(--atlas-border)]">
          {(
            [
              {
                id: "web" as const,
                label: "项目网页",
                count: counts?.web_app_stacks ?? counts?.web_apps ?? 0,
                icon: Globe,
              },
              {
                id: "compute" as const,
                label: "计算中控",
                count: activeComputeCount,
                alert: (counts?.eta_alerts ?? 0) > 0,
                icon: Cpu,
              },
              {
                id: "sessions" as const,
                label: "实时会话",
                count: counts?.running_sessions ?? data?.live_sessions?.running_count ?? 0,
                icon: Activity,
              },
            ] as const
          ).map((item) => {
            const Icon = item.icon;
            const active = subTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setSubTab(item.id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs transition-colors ${
                  active
                    ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                    : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{item.label}</span>
                {item.count > 0 && (
                  <span
                    className={`font-mono text-[10.5px] tabular-nums ${
                      "alert" in item && item.alert
                        ? "text-amber-600 [.dark_&]:text-amber-300 font-semibold"
                        : "opacity-75"
                    }`}
                  >
                    {item.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
          {computeEnabled && compute?.is_live && (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-emerald-500/12 text-emerald-700 [.dark_&]:text-emerald-300 text-[11px]">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
              计算运行中 ({compute.live_tasks.length})
            </span>
          )}
          <IconActionBtn
            icon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />}
            label="立即刷新状态"
            onClick={() => void loadOverview(false)}
          />
        </div>
      </div>

      {/* Sub-tab 1: Project Web Apps Showcase */}
      {subTab === "web" && (
        <ProjectWebAppsTab
          theme={theme}
          allProjects={allProjects}
          webApps={data?.web_apps}
          loading={loading}
          includeHidden={includeHidden}
          previewNonce={previewNonce}
          onToggleIncludeHidden={() => setIncludeHidden((v) => !v)}
          onSyncWebApps={handleSyncWebApps}
          syncingWebApps={syncingWebApps}
          onRefresh={() => loadOverview(true)}
          onOpenProject={onOpenProject}
          onJumpSession={onJumpSession}
          onOpenAction={onOpenAction}
          onNotify={onNotify}
        />
      )}

      {/* Sub-tab 2: Compute Ops Console */}
      {subTab === "compute" && (
        <ComputeConsoleTab
          compute={compute}
          computeEnabled={computeEnabled}
          onEnableComputeOps={onEnableComputeOps}
          onOpenSettings={onOpenSettings}
          onJumpSession={onJumpSession}
          onOpenComputeDoc={(path, title) => void handleOpenComputeDoc(path, title)}
          onOpenGuide={(g) => void handleOpenGuide(g)}
          onRefresh={() => loadOverview(true)}
          onNotify={onNotify}
        />
      )}

      {/* Sub-tab 3: Live Sessions Monitor */}
      {subTab === "sessions" && (
        <LiveSessionsTab
          allProjects={allProjects}
          liveSessions={data?.live_sessions}
          compute={compute}
          onJumpSession={onJumpSession}
          onOpenAction={onOpenAction}
        />
      )}

      {/* Shared Markdown / Runbook Reader Modal */}
      {docModal && (
        <div
          className="fixed inset-0 z-[92] flex items-center justify-center p-4"
          onClick={() => setDocModal(null)}
        >
          <div className="fixed inset-0 bg-slate-950/60 backdrop-blur-sm" />
          <div
            role="dialog"
            aria-modal="true"
            onClick={(e) => e.stopPropagation()}
            style={{ backgroundColor: modalBg }}
            className="relative z-10 w-full max-w-3xl max-h-[84vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-2xl flex flex-col overflow-hidden"
          >
            <div
              style={{ backgroundColor: modalHeaderBg }}
              className="shrink-0 px-5 py-3 border-b border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <div className="min-w-0">
                <h3 className="text-sm font-semibold text-[var(--atlas-ink)] truncate">
                  {docModal.title}
                </h3>
                <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                  {docModal.path}
                </div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <IconActionBtn
                  icon={<Copy className="w-3.5 h-3.5" />}
                  label="复制路径"
                  onClick={() => {
                    void copyToClipboard(docModal.path).then(() =>
                      onNotify("success", "已复制路径")
                    );
                  }}
                />
                <IconActionBtn
                  icon={<FolderOpen className="w-3.5 h-3.5" />}
                  label="在资源管理器打开"
                  onClick={() => onOpenAction("explorer_select", { path: docModal.path })}
                />
                <IconActionBtn
                  icon={<X className="w-4 h-4" />}
                  label="关闭 (Esc)"
                  onClick={() => setDocModal(null)}
                />
              </div>
            </div>
            <div className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto px-6 py-4">
              <AtlasMarkdown content={docModal.content} variant="paper" />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
