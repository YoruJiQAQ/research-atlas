import { useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BookMarked,
  CheckCircle2,
  Copy,
  Cpu,
  ExternalLink,
  FileText,
  HardDrive,
  Laptop,
  Layers,
  Loader2,
  Lock,
  MessageSquare,
  Power,
  Server,
  Settings,
  Terminal,
  Thermometer,
  Unlock,
} from "lucide-react";
import { atlasApi } from "../../lib/api";
import { copyToClipboard, formatRelativeTime } from "../../lib/format";
import type {
  ArchiveGuideRecord,
  ComputeConsoleState,
  ComputeHpcClusterPool,
  ComputeJobRecord,
  ComputeRemoteCpuPool,
  ComputeResourcePools,
} from "../../types/atlas";
import type { SettingsTab } from "../../types/ui";
import { IconActionBtn } from "../TactileUI";

interface ComputeConsoleTabProps {
  compute?: ComputeConsoleState;
  computeEnabled?: boolean;
  onEnableComputeOps?: () => Promise<void>;
  onOpenSettings?: (tab?: SettingsTab) => void;
  onJumpSession: (sessionId: string, coordinate?: number | null) => void;
  onOpenComputeDoc: (path: string, title: string) => void;
  onOpenGuide: (guide: ArchiveGuideRecord) => void;
  onRefresh: () => Promise<void>;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

const TARGET_LABEL: Record<string, string> = {
  desktop_cpu: "本地主节点 CPU",
  local_cpu: "本地 CPU",
  desktop_gpu: "本地 GPU",
  local_gpu: "本地 GPU",
  remote_cpu: "远程计算节点",
  hpc_cluster: "计算集群",
};

function isRemoteCpuPool(val: unknown): val is ComputeRemoteCpuPool {
  if (!val || typeof val !== "object") return false;
  const obj = val as Record<string, unknown>;
  return (
    typeof obj.recommended_max_cores === "number" &&
    typeof obj.total_cores === "number" &&
    Array.isArray(obj.holders)
  );
}

function isHpcClusterPool(val: unknown): val is ComputeHpcClusterPool {
  if (!val || typeof val !== "object") return false;
  const obj = val as Record<string, unknown>;
  return Array.isArray(obj.partitions) && typeof obj.quota_soft_mb === "number";
}

function resolveRemoteCpuPool(pools?: ComputeResourcePools): ComputeRemoteCpuPool | undefined {
  if (!pools) return undefined;
  if (pools.remote_cpu) return pools.remote_cpu;
  for (const val of Object.values(pools)) {
    if (isRemoteCpuPool(val)) return val;
  }
  return undefined;
}

function resolveHpcClusterPool(pools?: ComputeResourcePools): ComputeHpcClusterPool | undefined {
  if (!pools) return undefined;
  if (pools.hpc_cluster) return pools.hpc_cluster;
  for (const val of Object.values(pools)) {
    if (isHpcClusterPool(val)) return val;
  }
  return undefined;
}

const JOB_STATUS_META: Record<string, { label: string; cls: string }> = {
  running: {
    label: "运行中",
    cls: "bg-emerald-500/14 text-emerald-700 [.dark_&]:text-emerald-300",
  },
  completed: {
    label: "已完成",
    cls: "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]",
  },
  cancelled: {
    label: "已释放",
    cls: "bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]",
  },
  failed: {
    label: "异常",
    cls: "bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)]",
  },
  expired: {
    label: "已过期",
    cls: "bg-amber-500/14 text-amber-700 [.dark_&]:text-amber-300",
  },
};

function formatSecondsAgo(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return "未知";
  if (sec < 60) return `${Math.max(1, Math.round(sec))} 秒前`;
  if (sec < 3600) return `${Math.round(sec / 60)} 分钟前`;
  if (sec < 86400) return `${Math.round(sec / 3600)} 小时前`;
  return `${Math.round(sec / 86400)} 天前`;
}

function formatWallDuration(wallSec: number | null | undefined): string {
  if (wallSec === null || wallSec === undefined || !Number.isFinite(wallSec)) return "";
  if (wallSec < 60) return `${Math.round(wallSec)} s`;
  if (wallSec < 3600) return `${(wallSec / 60).toFixed(1)} min`;
  return `${(wallSec / 3600).toFixed(2)} h`;
}

function formatQuotaMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined || !Number.isFinite(mb)) return "0 MB";
  if (mb >= 1024) {
    const gb = mb / 1024;
    return `${gb >= 10 ? gb.toFixed(0) : gb.toFixed(2)} GB`;
  }
  return `${Math.round(mb)} MB`;
}

function thermalTone(tempC: number | null | undefined): {
  barCls: string;
  textCls: string;
  levelLabel: string;
  pct: number;
} {
  if (tempC === null || tempC === undefined || !Number.isFinite(tempC)) {
    return {
      barCls: "bg-slate-400/50",
      textCls: "text-[var(--atlas-ink-muted)]",
      levelLabel: "无读数",
      pct: 0,
    };
  }
  const pct = Math.max(8, Math.min(100, ((tempC - 25) / 75) * 100));
  if (tempC >= 85) {
    return {
      barCls: "bg-rose-500",
      textCls: "text-rose-600 [.dark_&]:text-rose-400",
      levelLabel: "偏高",
      pct,
    };
  }
  if (tempC >= 70) {
    return {
      barCls: "bg-amber-500",
      textCls: "text-amber-600 [.dark_&]:text-amber-300",
      levelLabel: "温热",
      pct,
    };
  }
  return {
    barCls: "bg-emerald-500",
    textCls: "text-emerald-600 [.dark_&]:text-emerald-400",
    levelLabel: "正常",
    pct,
  };
}

function buildEtaOptimizationContext(
  compute: ComputeConsoleState,
  opts: {
    taskKey: string;
    host?: string;
    pctEst: number;
    etaHours: number;
    message?: string;
  }
): string {
  const matchedTask = compute.live_tasks.find(
    (tk) => tk.key === opts.taskKey || tk.label === opts.taskKey
  );
  const recentLogs = (compute.active_job?.logs ?? []).slice(-6);
  const lines = [
    `[计算耗时超预期 · 优化上下文]`,
    `作业：${compute.active_job?.title || compute.active_job?.job_id || "当前计算作业"}`,
    `任务：${matchedTask?.label || opts.taskKey}`,
    `节点：${matchedTask?.worker || matchedTask?.host || opts.host || "未知"}`,
    `当前进度：${opts.pctEst.toFixed(2)}%`,
    `预计剩余耗时：${opts.etaHours.toFixed(1)} h`,
  ];
  if (matchedTask) {
    lines.push(
      `已用 CPU：${matchedTask.cpu_min.toFixed(0)} min${
        matchedTask.core_rate != null ? ` · 推进速率 ${matchedTask.core_rate.toFixed(2)}×` : ""
      }${matchedTask.steps_per_sec != null ? ` · ${matchedTask.steps_per_sec.toFixed(1)} steps/s` : ""}`
    );
    if (matchedTask.last_ckpt_at) {
      lines.push(`最近断点：${matchedTask.last_ckpt_at}`);
    }
  }
  if (opts.message) {
    lines.push(`预警摘要：${opts.message}`);
  }
  if (recentLogs.length > 0) {
    lines.push(`最近调度日志：`);
    for (const lg of recentLogs) {
      lines.push(`  ${lg}`);
    }
  }
  lines.push(
    `请定位当前热点瓶颈（数值步长、并行核分配、I/O 落盘或算法复杂度），评估能否在不损失物理精度的前提下加速。`
  );
  return lines.join("\n");
}

function resolveLinkedSessionForAlert(compute: ComputeConsoleState): string | null {
  const activeJobId = compute.active_job?.job_id;
  const jobs = compute.jobs ?? [];
  const exactJob = jobs.find(
    (j) =>
      j.session_id &&
      (j.job_id === activeJobId || (j.origin === "lan_compute" && j.status === "running"))
  );
  if (exactJob?.session_id) return exactJob.session_id;
  const handoffSession = compute.handoffs.find((hf) => hf.ops_session_id)?.ops_session_id;
  if (handoffSession) return handoffSession;
  const anyRunning = jobs.find((j) => j.status === "running" && j.session_id);
  return anyRunning?.session_id ?? null;
}

export function ComputeConsoleTab({
  compute,
  computeEnabled = true,
  onEnableComputeOps,
  onOpenSettings,
  onJumpSession,
  onOpenComputeDoc,
  onOpenGuide,
  onRefresh,
  onNotify,
}: ComputeConsoleTabProps) {
  const [showLogs, setShowLogs] = useState(true);
  const [releasingJobId, setReleasingJobId] = useState<string | null>(null);
  const [enablingModule, setEnablingModule] = useState(false);

  const pools = compute?.resource_pools;
  const jobs = useMemo(() => {
    const raw = compute?.jobs ?? [];
    return [...raw].sort((a, b) => {
      const aRun = a.status === "running" ? 0 : 1;
      const bRun = b.status === "running" ? 0 : 1;
      if (aRun !== bRun) return aRun - bRun;
      return (b.updated_at || "").localeCompare(a.updated_at || "");
    });
  }, [compute?.jobs]);

  const runningJobCount = useMemo(
    () => jobs.filter((j) => j.status === "running").length,
    [jobs]
  );

  const isDisabled = !computeEnabled || compute?.enabled === false;
  if (isDisabled) {
    return (
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-lg)] p-8 max-w-xl mx-auto text-center space-y-4">
        <div className="w-11 h-11 rounded-full bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] mx-auto flex items-center justify-center">
          <Cpu className="w-5 h-5" />
        </div>
        <div className="space-y-1.5">
          <h3 className="text-sm font-semibold text-[var(--atlas-ink)]">
            算力监控与调度未开启
          </h3>
          <p className="text-xs text-[var(--atlas-ink-muted)] leading-relaxed">
            该功能属于可选扩展模块，默认关闭。开启后可监控本地或多机 CPU、GPU 负载与计算任务状态。
          </p>
        </div>
        <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
          {onEnableComputeOps && (
            <button
              type="button"
              disabled={enablingModule}
              onClick={async () => {
                setEnablingModule(true);
                try {
                  await onEnableComputeOps();
                  await onRefresh();
                } finally {
                  setEnablingModule(false);
                }
              }}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
            >
              {enablingModule ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Power className="w-3.5 h-3.5" />
              )}
              立即开启算力监控
            </button>
          )}
          {onOpenSettings && (
            <button
              type="button"
              onClick={() => onOpenSettings("modules")}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] transition-colors"
            >
              <Settings className="w-3.5 h-3.5" />
              前往设置开启
            </button>
          )}
        </div>
      </div>
    );
  }

  const desktopCpu = pools?.desktop_cpu ?? pools?.local_cpu;
  const desktopGpu = pools?.desktop_gpu ?? pools?.local_gpu;
  const remoteCpu = resolveRemoteCpuPool(pools);
  const hpcCluster = resolveHpcClusterPool(pools);
  const hasAnyPool = Boolean(desktopCpu || desktopGpu || remoteCpu || hpcCluster);

  const hasAnyData = Boolean(
    compute && (compute.available || hasAnyPool || jobs.length > 0)
  );

  if (!compute || !hasAnyData) {
    return (
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-10 text-center text-xs text-[var(--atlas-ink-muted)]">
        尚未检测到计算状态数据或本地算力配置。
      </div>
    );
  }

  const schedulerOnline = Boolean(compute.scheduler_online);
  const activeCores = compute.active_cores ?? 0;
  const totalCores = compute.total_cores ?? 0;
  const overallPct =
    typeof compute.overall_pct === "number" && Number.isFinite(compute.overall_pct)
      ? compute.overall_pct
      : null;

  const totalCoreHours =
    compute.summary?.total_core_hours ?? compute.summary?.totalCoreHours ?? null;
  const effectiveCores =
    compute.summary?.effective_cores ?? compute.summary?.effectiveCores ?? null;
  const nextEtaHours =
    compute.summary?.next_eta_hours ?? compute.summary?.nextEtaHours ?? null;

  const recentCompleted =
    (compute.recent_completed && compute.recent_completed.length > 0
      ? compute.recent_completed
      : compute.active_job?.recent_completed) ?? [];

  const dashboardUrl = compute.active_job?.dashboard_url || null;
  const linkedAlertSessionId = resolveLinkedSessionForAlert(compute);
  const brokerWarnings = compute.broker_warnings ?? [];

  const handleCopyEtaContext = async (opts: {
    taskKey: string;
    host?: string;
    pctEst: number;
    etaHours: number;
    message?: string;
  }) => {
    const prompt = buildEtaOptimizationContext(compute, opts);
    const ok = await copyToClipboard(prompt);
    if (ok) {
      onNotify("success", "已复制优化上下文", `${opts.taskKey} · 可直接粘贴至主科研会话`);
    } else {
      onNotify("warning", "复制失败", "请检查浏览器剪贴板权限");
    }
  };

  const handleReleaseJob = async (job: ComputeJobRecord) => {
    setReleasingJobId(job.job_id);
    try {
      const res = await atlasApi.releaseComputeJob(job.job_id, {
        status: "cancelled",
        message: "用户在计算中控手动释放租约",
      });
      onNotify(
        "success",
        "已释放计算租约",
        `${job.title}（释放 ${res.released_leases} 项资源）`
      );
      await onRefresh();
    } catch (err) {
      onNotify("error", "释放租约失败", err instanceof Error ? err.message : undefined);
    } finally {
      setReleasingJobId(null);
    }
  };

  const remoteTherm = thermalTone(remoteCpu?.cpu_temp_c);
  const remoteAllocPct = remoteCpu
    ? Math.min(100, (remoteCpu.used_cores / Math.max(1, remoteCpu.total_cores)) * 100)
    : 0;
  const hpcQuotaPct = hpcCluster
    ? Math.min(100, Math.max(0, hpcCluster.quota_pct ?? 0))
    : 0;
  const poolSummaryParts = [
    desktopCpu
      ? `${desktopCpu.label || "本地 CPU"} 空闲 ${desktopCpu.free_p_cores}/${desktopCpu.total_p_cores}`
      : null,
    desktopGpu
      ? `GPU ${desktopGpu.status === "free" ? "空闲" : "已锁定"}`
      : null,
    remoteCpu
      ? `${remoteCpu.node || remoteCpu.label || "远程节点"} 空闲 ${remoteCpu.free_cores}/${remoteCpu.total_cores} 核`
      : null,
    hpcCluster
      ? `${hpcCluster.label || "HPC"} 已用 ${formatQuotaMb(hpcCluster.quota_used_mb)}/${formatQuotaMb(hpcCluster.quota_soft_mb)}`
      : null,
  ].filter(Boolean);

  return (
    <div className="space-y-4">
      {/* Top Sidecar-Aligned Status Bar */}
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium ${
                schedulerOnline
                  ? "bg-emerald-500/14 text-emerald-700 [.dark_&]:text-emerald-300"
                  : "bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]"
              }`}
            >
              <span
                className={`w-2 h-2 rounded-full ${
                  schedulerOnline ? "bg-emerald-500 animate-pulse" : "bg-slate-400"
                }`}
              />
              {schedulerOnline ? "Scheduler 在线" : "Scheduler 离线"}
            </span>

            <span className="text-xs font-mono tabular-nums text-[var(--atlas-ink)] font-medium">
              {activeCores}/{totalCores || "-"} 核运行中
            </span>

            {overallPct !== null && (
              <span className="text-xs font-mono tabular-nums text-[var(--atlas-accent)] font-semibold">
                总进度 {overallPct.toFixed(1)}%
              </span>
            )}

            <span className="text-[11px] font-mono text-[var(--atlas-ink-muted)]">
              更新于 {formatSecondsAgo(compute.telemetry_age_s ?? compute.state_age_s)}
            </span>
          </div>

          {dashboardUrl && (
            <a
              href={dashboardUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 px-3 py-1 rounded-md text-xs border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors shrink-0"
            >
              调度面板
              <ExternalLink className="w-3 h-3" />
            </a>
          )}
        </div>

        {/* Active Job Title & Pipeline Steps */}
        {compute.active_job && (
          <div className="pt-2 border-t border-[var(--atlas-border)]/70 space-y-2.5">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-sm font-semibold text-[var(--atlas-ink)]">
                {compute.active_job.title}
              </h3>
              <span className="text-[11px] font-mono text-[var(--atlas-ink-muted)]">
                {compute.active_job.cache_label || compute.active_job.job_id}
              </span>
            </div>

            {compute.active_job.steps.length > 0 && (
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                {compute.active_job.steps.map((st) => {
                  const pct = typeof st.pct === "number" ? st.pct : 0;
                  return (
                    <div
                      key={st.id}
                      className="rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)]/75 p-2.5 space-y-1.5"
                    >
                      <div className="flex items-center justify-between gap-1 text-[11px]">
                        <span className="font-medium text-[var(--atlas-ink)] truncate">
                          {st.title}
                        </span>
                        <span className="font-mono tabular-nums text-[var(--atlas-ink-muted)] shrink-0">
                          {pct.toFixed(0)}%
                        </span>
                      </div>
                      <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                        <div
                          className={`h-full rounded-full transition-all ${
                            st.status === "done"
                              ? "bg-emerald-500"
                              : st.status === "in_progress"
                                ? "bg-[var(--atlas-accent)]"
                                : "bg-slate-400/40"
                          }`}
                          style={{ width: `${Math.max(2, Math.min(100, pct))}%` }}
                        />
                      </div>
                      <div className="text-[10.5px] text-[var(--atlas-ink-muted)] line-clamp-1">
                        {st.detail}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Hardware Resource Lease Map & Conflict-Free Allocation */}
      {hasAnyPool && (
        <section className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
              硬件资源租约与防冲突分配
            </h3>
            {poolSummaryParts.length > 0 && (
              <span className="text-[11px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                {poolSummaryParts.join(" · ")}
              </span>
            )}
          </div>

          {(compute.broker_warnings?.length ?? 0) > 0 && (
            <div className="rounded-[var(--atlas-radius-sm)] border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-800 [.dark_&]:text-amber-200 flex items-start gap-2">
              <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                {compute.broker_warnings!.map((w, i) => (
                  <div key={i}>{w}</div>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-3 items-stretch">
            {/* Card 1: Local Host CPU Core Slots + GPU Exclusive Lock */}
            {(desktopCpu || desktopGpu) && (
              <div
                className={`${
                  remoteCpu || hpcCluster ? "xl:col-span-5" : "xl:col-span-12"
                } atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 flex flex-col justify-between gap-3`}
              >
                {desktopCpu && (
                  <div className="space-y-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                          <Cpu className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                          <span className="truncate">
                            {desktopCpu.label || desktopCpu.node || "本地主机"}
                          </span>
                        </div>
                        <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                          {desktopCpu.cpu_model}
                          {desktopCpu.node ? ` · ${desktopCpu.node}` : ""}
                        </div>
                      </div>
                      <span className="text-[11px] font-mono tabular-nums text-[var(--atlas-ink-secondary)] shrink-0">
                        已占 {desktopCpu.used_p_cores}/{desktopCpu.total_p_cores}
                      </span>
                    </div>

                    {/* Visual Core Slots */}
                    {desktopCpu.cores.length > 0 && (
                      <div className="grid grid-cols-4 gap-1.5">
                        {desktopCpu.cores.map((core) => {
                          const occupied = core.status === "occupied";
                          const ownerShort =
                            core.task_label || core.job_id || core.job_title || "已占用";
                          const tipParts = [
                            `${core.core_id} (${core.affinity_mask_hex})`,
                            occupied
                              ? `占用中：${core.job_title || core.job_id || "计算任务"}`
                              : "空闲可用",
                          ];
                          if (core.task_label) tipParts.push(`任务：${core.task_label}`);
                          if (core.session_id)
                            tipParts.push(`会话：${core.session_id.slice(0, 12)}`);

                          const slotCls = `rounded-[var(--atlas-radius-sm)] border px-2 py-1.5 text-left transition-colors ${
                            occupied
                              ? "border-amber-500/55 bg-amber-500/12 text-[var(--atlas-ink)]"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface-subtle)]/60 text-[var(--atlas-ink-muted)]"
                          }`;

                          const inner = (
                            <>
                              <div className="flex items-center justify-between gap-1">
                                <span className="font-mono text-[11px] font-semibold">
                                  {core.core_id}
                                </span>
                                <span
                                  className={`text-[10px] font-medium ${
                                    occupied
                                      ? "text-amber-700 [.dark_&]:text-amber-300"
                                      : "text-emerald-700 [.dark_&]:text-emerald-400"
                                  }`}
                                >
                                  {occupied ? "占用中" : "空闲"}
                                </span>
                              </div>
                              <div className="text-[10px] font-mono truncate opacity-85 mt-0.5">
                                {occupied ? ownerShort : core.affinity_mask_hex}
                              </div>
                            </>
                          );

                          if (occupied && core.session_id) {
                            return (
                              <button
                                key={core.core_id}
                                type="button"
                                title={tipParts.join(" · ")}
                                onClick={() => onJumpSession(core.session_id!)}
                                className={`${slotCls} hover:border-[var(--atlas-accent)] cursor-pointer`}
                              >
                                {inner}
                              </button>
                            );
                          }
                          return (
                            <div key={core.core_id} title={tipParts.join(" · ")} className={slotCls}>
                              {inner}
                            </div>
                          );
                        })}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center justify-between gap-2 text-[10.5px] text-[var(--atlas-ink-muted)]">
                      {desktopCpu.e_cores_mask_hex && (
                        <span className="font-mono">
                          保留核 ({desktopCpu.e_cores_mask_hex}) 留给桌面与系统
                        </span>
                      )}
                      {desktopCpu.l3_contention_warning && (
                        <span className="text-amber-700 [.dark_&]:text-amber-300 font-medium">
                          重负载 &gt; 4 核，注意缓存竞争
                        </span>
                      )}
                    </div>
                  </div>
                )}

                {/* Local GPU Exclusive Lock Status */}
                {desktopGpu && (
                  <div className="pt-2.5 border-t border-[var(--atlas-border)]/75 flex items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-1.5 min-w-0">
                      {desktopGpu.status === "occupied" ? (
                        <Lock className="w-3.5 h-3.5 text-amber-600 [.dark_&]:text-amber-300 shrink-0" />
                      ) : (
                        <Unlock className="w-3.5 h-3.5 text-emerald-600 [.dark_&]:text-emerald-400 shrink-0" />
                      )}
                      <span className="font-medium text-[var(--atlas-ink)] truncate">
                        {desktopGpu.gpu_model || desktopGpu.label || "本地 GPU"}
                        {desktopGpu.vram_gb ? ` (${desktopGpu.vram_gb} GB)` : ""}
                      </span>
                    </div>
                    {desktopGpu.status === "occupied" ? (
                      desktopGpu.session_id ? (
                        <button
                          type="button"
                          onClick={() => onJumpSession(desktopGpu.session_id!)}
                          className="text-[11px] font-medium text-amber-700 [.dark_&]:text-amber-300 hover:underline truncate max-w-[55%]"
                          title={desktopGpu.locked_by_title || desktopGpu.locked_by_job_id || undefined}
                        >
                          已锁定：{desktopGpu.locked_by_title || desktopGpu.locked_by_job_id}
                        </button>
                      ) : (
                        <span className="text-[11px] font-medium text-amber-700 [.dark_&]:text-amber-300 truncate max-w-[55%]">
                          已锁定：{desktopGpu.locked_by_title || desktopGpu.locked_by_job_id}
                        </span>
                      )
                    ) : (
                      <span className="text-[11px] font-medium text-emerald-700 [.dark_&]:text-emerald-300 shrink-0">
                        空闲
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Card 2: Secondary Remote Worker Node Core Quota Bar + Thermal/Power */}
            {remoteCpu && (
              <div
                className={`${
                  hpcCluster ? "xl:col-span-3" : "xl:col-span-7"
                } atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 flex flex-col justify-between gap-3`}
              >
                <div className="space-y-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                        <Laptop className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                        <span className="truncate">
                          {remoteCpu.node || remoteCpu.label || "远程计算节点"}
                        </span>
                      </div>
                      <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                        {[remoteCpu.cpu_model, remoteCpu.ip].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <span className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] shrink-0">
                      建议 ≤{remoteCpu.recommended_max_cores} 核
                    </span>
                  </div>

                  {/* Core Allocation Quota Bar */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs tabular-nums">
                      <span className="text-[var(--atlas-ink-secondary)]">已分配核数</span>
                      <span className="font-mono font-semibold text-[var(--atlas-ink)]">
                        {remoteCpu.used_cores} / {remoteCpu.total_cores} 核
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                      <div
                        className={`h-full rounded-full transition-all ${
                          remoteCpu.thermal_warning
                            ? "bg-rose-500"
                            : remoteCpu.used_cores > remoteCpu.recommended_max_cores
                              ? "bg-amber-500"
                              : "bg-[var(--atlas-accent)]"
                        }`}
                        style={{
                          width: `${Math.max(remoteCpu.used_cores > 0 ? 6 : 0, remoteAllocPct)}%`,
                        }}
                      />
                    </div>
                  </div>

                  {/* Thermal & Power Readout */}
                  <div className="rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)]/75 px-2.5 py-2 space-y-1 text-[11px] font-mono tabular-nums">
                    <div className="flex items-center justify-between">
                      <span className="inline-flex items-center gap-1 text-[var(--atlas-ink-muted)] font-sans">
                        <Thermometer className="w-3 h-3" />
                        温度 / 功耗
                      </span>
                      <span className={remoteTherm.textCls}>
                        {remoteCpu.cpu_temp_c != null ? `${remoteCpu.cpu_temp_c.toFixed(0)}°C` : "—"}
                        {remoteCpu.cpu_power_w != null ? ` · ${remoteCpu.cpu_power_w.toFixed(0)} W` : ""}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-[10.5px] text-[var(--atlas-ink-muted)]">
                      <span>
                        {remoteCpu.aux_temp_c != null
                          ? `副温 ${remoteCpu.aux_temp_c.toFixed(0)}°C`
                          : `状态 ${remoteTherm.levelLabel}`}
                      </span>
                      <span>
                        {remoteCpu.cpu_pct != null ? `CPU ${remoteCpu.cpu_pct.toFixed(0)}%` : "—"}
                      </span>
                    </div>
                  </div>
                </div>

                {/* Active Remote Node Holders */}
                <div className="pt-2 border-t border-[var(--atlas-border)]/75 text-[11px] text-[var(--atlas-ink-muted)]">
                  {remoteCpu.holders.length === 0 ? (
                    <span>当前空闲，可承接长时单核或轻量任务</span>
                  ) : (
                    <div className="space-y-1">
                      {remoteCpu.holders.slice(0, 3).map((h) => (
                        <div key={h.job_id} className="flex items-center justify-between gap-2">
                          <span className="truncate text-[var(--atlas-ink-secondary)]">
                            {h.job_title}
                          </span>
                          <span className="font-mono shrink-0 tabular-nums">{h.cores} 核</span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* Card 3: HPC Cluster Partition Slots + Storage Quota Bar */}
            {hpcCluster && (
              <div
                className={`${
                  remoteCpu ? "xl:col-span-4" : "xl:col-span-7"
                } atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 flex flex-col justify-between gap-3`}
              >
                <div className="space-y-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                        <Server className="w-3.5 h-3.5 text-[var(--atlas-verified)] shrink-0" />
                        <span>{hpcCluster.label || "计算集群"}</span>
                      </div>
                      <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                        {[hpcCluster.account, hpcCluster.qos_group].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <span className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] shrink-0">
                      {hpcCluster.partitions.length} 分区并发槽
                    </span>
                  </div>

                  {/* Partition Concurrency Slots */}
                  <div className="grid grid-cols-2 gap-1.5">
                    {hpcCluster.partitions.map((part) => {
                      const isFull = part.free_jobs <= 0;
                      const tip = [
                        `${part.name} (${part.short_label})`,
                        `并发 ${part.used_jobs}/${part.max_jobs}`,
                        `单作业上限 ${part.max_cores_per_job} 核 · ${part.max_hours} h`,
                        part.note || "",
                      ]
                        .filter(Boolean)
                        .join(" · ");

                      return (
                        <div
                          key={part.name}
                          title={tip}
                          className={`rounded-[var(--atlas-radius-sm)] border px-2.5 py-1.5 ${
                            isFull
                              ? "border-amber-500/55 bg-amber-500/12"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface-subtle)]/65"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1 text-[11px] font-mono">
                            <span className="font-semibold text-[var(--atlas-ink)]">
                              {part.short_label}
                            </span>
                            <span
                              className={`tabular-nums font-semibold ${
                                isFull
                                  ? "text-amber-700 [.dark_&]:text-amber-300"
                                  : "text-emerald-700 [.dark_&]:text-emerald-400"
                              }`}
                            >
                              {part.used_jobs}/{part.max_jobs}
                            </span>
                          </div>
                          <div className="text-[10px] font-mono text-[var(--atlas-ink-muted)] tabular-nums mt-0.5">
                            ≤{part.max_cores_per_job} 核 · {part.max_hours} h
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Cluster Storage Space Budget Bar */}
                <div className="pt-2.5 border-t border-[var(--atlas-border)]/75 space-y-1.5">
                  <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums">
                    <span className="inline-flex items-center gap-1 text-[var(--atlas-ink-secondary)]">
                      <HardDrive className="w-3 h-3 text-[var(--atlas-ink-muted)]" />
                      存储空间配额
                    </span>
                    <span className="font-mono text-[var(--atlas-ink)]">
                      {formatQuotaMb(hpcCluster.quota_used_mb)} /{" "}
                      {formatQuotaMb(hpcCluster.quota_soft_mb)}
                    </span>
                  </div>
                  <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all ${
                        hpcQuotaPct >= 90
                          ? "bg-rose-500"
                          : hpcQuotaPct >= 75
                            ? "bg-amber-500"
                            : "bg-emerald-500"
                      }`}
                      style={{ width: `${Math.max(hpcQuotaPct > 0 ? 4 : 0, hpcQuotaPct)}%` }}
                    />
                  </div>
                  {hpcCluster.base_dir && (
                    <div
                      className="text-[10px] font-mono text-[var(--atlas-ink-muted)] truncate"
                      title={hpcCluster.base_dir}
                    >
                      {hpcCluster.base_dir}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
          {brokerWarnings.length > 0 && (
            <div className="rounded-[var(--atlas-radius-md)] border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 space-y-1">
              {brokerWarnings.map((w, idx) => (
                <div
                  key={`bw-${idx}`}
                  className="flex items-start gap-2 text-xs text-amber-800 [.dark_&]:text-amber-200"
                >
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5 text-amber-600 [.dark_&]:text-amber-300" />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* ETA Watchdog Alerts Banner */}
      {compute.eta_alerts.length > 0 && (
        <div className="rounded-[var(--atlas-radius-md)] border border-amber-500/40 bg-amber-500/10 p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-amber-700 [.dark_&]:text-amber-300">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            耗时超出预期预警 ({compute.eta_alerts.length} 个在算任务)
          </div>
          <div className="space-y-1.5">
            {compute.eta_alerts.map((al) => (
              <div
                key={al.task_key}
                className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--atlas-ink-secondary)]"
              >
                <span>{al.message}</span>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() =>
                      void handleCopyEtaContext({
                        taskKey: al.task_key,
                        host: al.host,
                        pctEst: al.pct_est,
                        etaHours: al.eta_hours,
                        message: al.message,
                      })
                    }
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-medium bg-amber-500/20 text-amber-800 [.dark_&]:text-amber-200 hover:bg-amber-500/30"
                  >
                    <Copy className="w-3 h-3" />
                    <span>复制优化上下文</span>
                  </button>
                  {linkedAlertSessionId && (
                    <button
                      type="button"
                      onClick={() => onJumpSession(linkedAlertSessionId)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-medium border border-amber-500/40 text-amber-800 [.dark_&]:text-amber-200 hover:bg-amber-500/15"
                    >
                      <MessageSquare className="w-3 h-3" />
                      <span>查看关联会话</span>
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Main Split: Left 5 Node Cards | Right 7 Summary Banner + Multi-Job Registry + Active Tasks + Recent Completed + Logs */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* Left 5: Dual-Metric Hardware Node Cards */}
        <div className="lg:col-span-5 space-y-3">
          <h3 className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
            <Cpu className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
            计算节点实时性能
          </h3>

          <div className="space-y-2.5">
            {compute.hosts.map((h) => {
              const therm = thermalTone(h.cpu_temp_c);
              const execCores = h.executing ?? 0;
              const procCores = h.processes ?? 0;
              return (
                <div
                  key={h.host}
                  className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                        {h.node} ({h.host})
                      </div>
                      <div className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                        {h.cpu_model} · {h.ip}
                      </div>
                    </div>
                    {h.worker_core_hours != null && (
                      <span className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] tabular-nums shrink-0">
                        累计 {h.worker_core_hours.toFixed(1)} 核时
                      </span>
                    )}
                  </div>

                  {/* Dual Metric Cells: Left CPU Load/Freq/Power | Right Thermal Bar + Aux Temp + Core Ratio */}
                  <div className="grid grid-cols-2 gap-2.5">
                    {/* Left Cell: CPU Load + Frequency / Power */}
                    <div className="rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)]/70 p-2.5 space-y-1.5">
                      <div className="flex items-center justify-between text-[11px] tabular-nums">
                        <span className="text-[var(--atlas-ink-muted)]">CPU 占用</span>
                        <span className="font-mono font-semibold text-[var(--atlas-ink)]">
                          {h.cpu_pct != null ? `${h.cpu_pct.toFixed(1)}%` : "-"}
                        </span>
                      </div>
                      <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                        <div
                          className="h-full rounded-full bg-[var(--atlas-accent)] transition-all"
                          style={{ width: `${Math.min(100, h.cpu_pct ?? 0)}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-[10.5px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                        <span>
                          {h.cpu_freq_ghz != null ? `${h.cpu_freq_ghz.toFixed(2)} GHz` : "—"}
                        </span>
                        <span>
                          {h.cpu_power_w != null ? `${h.cpu_power_w.toFixed(0)} W` : "—"}
                        </span>
                      </div>
                    </div>

                    {/* Right Cell: Color-Coded CPU Thermal Bar + Aux Temp + Cores X/Y */}
                    <div className="rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)]/70 p-2.5 space-y-1.5">
                      <div className="flex items-center justify-between text-[11px] tabular-nums">
                        <span className="inline-flex items-center gap-1 text-[var(--atlas-ink-muted)]">
                          <Thermometer className="w-3 h-3" />
                          CPU 温度
                        </span>
                        <span className={`font-mono font-semibold ${therm.textCls}`}>
                          {h.cpu_temp_c != null ? `${h.cpu_temp_c.toFixed(0)}°C` : "-"}
                        </span>
                      </div>
                      <div
                        className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden"
                        title={`温度状态：${therm.levelLabel}${h.temp_source ? ` (${h.temp_source})` : ""}`}
                      >
                        <div
                          className={`h-full rounded-full transition-all ${therm.barCls}`}
                          style={{ width: `${therm.pct}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-[10.5px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                        <span>
                          {h.aux_temp_c != null
                            ? `副温 ${h.aux_temp_c.toFixed(0)}°C`
                            : therm.levelLabel}
                        </span>
                        <span>
                          核数 {execCores}/{procCores || "-"}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* System RAM Line */}
                  <div className="space-y-1 text-[11px] tabular-nums">
                    <div className="flex items-center justify-between text-[var(--atlas-ink-muted)]">
                      <span>系统内存</span>
                      <span className="font-mono text-[var(--atlas-ink)]">
                        {h.ram_used_gb != null && h.ram_total_gb != null
                          ? `${h.ram_used_gb.toFixed(1)} / ${h.ram_total_gb.toFixed(1)} GB`
                          : "-"}
                        {h.ram_pct != null ? ` (${h.ram_pct.toFixed(0)}%)` : ""}
                      </span>
                    </div>
                    <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                      <div
                        className="h-full rounded-full bg-emerald-500 transition-all"
                        style={{ width: `${Math.min(100, h.ram_pct ?? 0)}%` }}
                      />
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Right 7: 3-Cell Summary Banner + Multi-Session Job Registry + Live Tasks + Recent Completed + Logs + Handoffs/Guides */}
        <div className="lg:col-span-7 space-y-4">
          {/* 3-Cell Summary Banner */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3 space-y-0.5">
              <div className="text-[11px] text-[var(--atlas-ink-muted)]">已投入算力 (核时)</div>
              <div className="text-base font-mono font-bold tabular-nums text-[var(--atlas-ink)]">
                {totalCoreHours != null ? `${totalCoreHours.toFixed(1)} h` : "—"}
              </div>
            </div>
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3 space-y-0.5">
              <div className="text-[11px] text-[var(--atlas-ink-muted)]">实时推进率 (等效核)</div>
              <div className="text-base font-mono font-bold tabular-nums text-[var(--atlas-accent)]">
                {effectiveCores != null ? `${effectiveCores.toFixed(2)}×` : "—"}
              </div>
            </div>
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3 space-y-0.5">
              <div className="text-[11px] text-[var(--atlas-ink-muted)]">首批预计落盘</div>
              <div className="text-base font-mono font-bold tabular-nums text-[var(--atlas-verified)]">
                {nextEtaHours != null
                  ? nextEtaHours < 1
                    ? `${Math.max(1, Math.round(nextEtaHours * 60))} min`
                    : `${nextEtaHours.toFixed(1)} h`
                  : "—"}
              </div>
            </div>
          </div>

          {/* Multi-Session Registered Job Pool */}
          {compute.jobs && (
            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                  <Server className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                  多会话作业注册池 ({runningJobCount} 运行中 / {jobs.length} 项)
                </h3>
              </div>

              {jobs.length === 0 ? (
                <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-4 text-xs text-[var(--atlas-ink-muted)]">
                  当前没有已登记的多会话计算作业。
                </div>
              ) : (
                <div className="space-y-2">
                  {jobs.slice(0, 12).map((job) => {
                    const stMeta = JOB_STATUS_META[job.status] ?? JOB_STATUS_META.cancelled;
                    const busy = releasingJobId === job.job_id;
                    const canRelease = job.status === "running" && !job.managed_externally;
                    const isAutoDetected = job.origin === "auto_detected";
                    const dynamicTargetLabel =
                      pools &&
                      typeof pools[job.target] === "object" &&
                      pools[job.target] !== null &&
                      typeof (pools[job.target] as { label?: unknown }).label === "string"
                        ? ((pools[job.target] as { label: string }).label)
                        : null;
                    const resourceParts = [
                      dynamicTargetLabel || TARGET_LABEL[job.target] || job.target,
                      ...(job.lease_labels ?? []),
                      isAutoDetected ? `${job.cores_allocated} 进程` : null,
                      job.affinity_mask_hex && !job.lease_labels.some((l) => l.includes("0x"))
                        ? job.affinity_mask_hex
                        : null,
                      job.hpc_quota_mb ? formatQuotaMb(job.hpc_quota_mb) : null,
                      job.project_name || null,
                      isAutoDetected
                        ? "未登记租约"
                        : job.managed_externally
                          ? "外部调度托管"
                          : null,
                    ].filter(Boolean);

                    return (
                      <div
                        key={job.job_id}
                        className={`atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3 space-y-2 ${
                          isAutoDetected && job.status === "running"
                            ? "border border-amber-500/45"
                            : ""
                        }`}
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="min-w-0 flex items-center gap-2 flex-wrap">
                            <span
                              className={`px-2 py-0.5 rounded-md text-[10.5px] font-medium shrink-0 ${stMeta.cls}`}
                            >
                              {stMeta.label}
                            </span>
                            {isAutoDetected && (
                              <span className="px-2 py-0.5 rounded-md text-[10.5px] font-medium shrink-0 bg-amber-500/15 text-amber-800 [.dark_&]:text-amber-200">
                                自动发现 · 未登记
                              </span>
                            )}
                            <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                              {job.title}
                            </span>
                          </div>

                          <div className="flex items-center gap-1.5 shrink-0">
                            {job.session_id && (
                              <IconActionBtn
                                size="xs"
                                icon={<MessageSquare className="w-3 h-3" />}
                                label="查看关联会话"
                                onClick={() => onJumpSession(job.session_id!)}
                              />
                            )}
                            {canRelease && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleReleaseJob(job)}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-danger)]/60 hover:text-[var(--atlas-danger)] disabled:opacity-50"
                              >
                                {busy ? (
                                  <Loader2 className="w-3 h-3 animate-spin" />
                                ) : (
                                  <Unlock className="w-3 h-3" />
                                )}
                                <span>释放租约</span>
                              </button>
                            )}
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                          <span className="truncate">{resourceParts.join(" · ")}</span>
                          <span className="shrink-0">
                            {job.pct != null ? `${job.pct.toFixed(1)}%` : ""}
                            {job.eta_hours != null
                              ? `${job.pct != null ? " · " : ""}预计 ${job.eta_hours.toFixed(1)} h`
                              : job.budget_hours != null
                                ? `${job.pct != null ? " · " : ""}预算 ${job.budget_hours} h`
                                : ""}
                            {job.updated_at ? ` · ${formatRelativeTime(job.updated_at)}` : ""}
                          </span>
                        </div>

                        {job.message && (
                          <div className="text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-2 break-words">
                            {job.message}
                          </div>
                        )}

                        {job.pct != null && job.status === "running" && (
                          <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                            <div
                              className="h-full rounded-full bg-[var(--atlas-accent)] transition-all"
                              style={{ width: `${Math.max(2, Math.min(100, job.pct))}%` }}
                            />
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* Active Live Tasks */}
          <div className="space-y-2.5">
            <h3 className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
              <Activity className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />
              在算任务 ({compute.live_tasks.length})
            </h3>
            {compute.live_tasks.length === 0 ? (
              <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-4 text-xs text-[var(--atlas-ink-muted)]">
                当前无运行中的算例。
              </div>
            ) : (
              <div className="space-y-2">
                {compute.live_tasks.map((tk) => (
                  <div
                    key={tk.key}
                    className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3 space-y-1.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="font-mono font-medium text-[var(--atlas-ink)]">
                        {tk.label}
                      </span>
                      <span className="font-mono text-[11px] text-[var(--atlas-ink-muted)] tabular-nums">
                        {tk.worker || tk.host} · {tk.pct_est.toFixed(2)}%
                        {tk.eta_hours != null ? ` · 预计 ${tk.eta_hours.toFixed(1)} h` : ""}
                      </span>
                    </div>
                    <div className="h-1.5 rounded-full bg-[var(--atlas-border)] overflow-hidden">
                      <div
                        className={`h-full rounded-full transition-all ${
                          tk.eta_overrun ? "bg-amber-500" : "bg-[var(--atlas-accent)]"
                        }`}
                        style={{ width: `${Math.max(2, Math.min(100, tk.pct_est))}%` }}
                      />
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[10.5px] text-[var(--atlas-ink-muted)] font-mono tabular-nums">
                      <span>
                        已用 CPU {tk.cpu_min.toFixed(0)} min
                        {tk.core_rate != null ? ` · 速率 ${tk.core_rate.toFixed(2)}×` : ""}
                      </span>
                      <div className="flex items-center gap-2">
                        {tk.last_ckpt_at && <span>断点 {tk.last_ckpt_at.slice(11, 19)}</span>}
                        {tk.eta_overrun && tk.eta_hours != null && (
                          <button
                            type="button"
                            onClick={() =>
                              void handleCopyEtaContext({
                                taskKey: tk.key,
                                host: tk.worker || tk.host,
                                pctEst: tk.pct_est,
                                etaHours: tk.eta_hours!,
                              })
                            }
                            className="text-amber-600 [.dark_&]:text-amber-300 hover:underline font-sans"
                          >
                            复制优化上下文
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Recently Completed Tasks */}
          {recentCompleted.length > 0 && (
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2">
              <div className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />
                最近完成 ({recentCompleted.length})
              </div>
              <div className="divide-y divide-[var(--atlas-border)]/70">
                {recentCompleted.slice(0, 8).map((rc, idx) => {
                  const wall = formatWallDuration(rc.wall_s ?? rc.wallS);
                  return (
                    <div
                      key={`${rc.label}-${idx}`}
                      className="py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]"
                    >
                      <div className="min-w-0 flex items-center gap-2">
                        <span className="font-mono font-medium text-[var(--atlas-ink)] truncate">
                          {rc.label}
                        </span>
                        <span className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] shrink-0">
                          {rc.host}
                        </span>
                      </div>
                      <div className="flex items-center gap-2 font-mono text-[10.5px] text-[var(--atlas-ink-muted)] tabular-nums shrink-0">
                        {rc.metric && (
                          <span className="text-[var(--atlas-ink-secondary)]">{rc.metric}</span>
                        )}
                        {wall && <span>{wall}</span>}
                        {rc.time && <span>{rc.time}</span>}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Default-Expanded Scrollable Dispatch Logs */}
          {compute.active_job && compute.active_job.logs.length > 0 && (
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3">
              <button
                type="button"
                onClick={() => setShowLogs((v) => !v)}
                className="flex items-center justify-between w-full text-xs font-medium text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
              >
                <span className="inline-flex items-center gap-1.5">
                  <Terminal className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                  调度器实时日志 ({compute.active_job.logs.length})
                </span>
                <span className="text-[11px]">{showLogs ? "收起" : "展开"}</span>
              </button>
              {showLogs && (
                <pre className="mt-2 p-2.5 rounded-[var(--atlas-radius-sm)] bg-slate-950/92 text-slate-200 font-mono text-[10.5px] overflow-x-auto overflow-y-auto max-h-60 leading-relaxed atlas-thin-scroll">
                  {compute.active_job.logs.join("\n")}
                </pre>
              )}
            </div>
          )}

          {/* Handoffs & Remote Compute Archive Guides */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2">
              <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                算力移交记录 ({compute.handoffs.length})
              </div>
              <div className="space-y-2">
                {compute.handoffs.map((hf) => (
                  <div
                    key={hf.job_id}
                    className="rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)]/75 p-2.5 space-y-1.5"
                  >
                    <div className="text-xs font-medium text-[var(--atlas-ink)] line-clamp-2">
                      {hf.title}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[11px]">
                      {hf.runbook_path && (
                        <button
                          type="button"
                          onClick={() => onOpenComputeDoc(hf.runbook_path, "运行手册")}
                          className="inline-flex items-center gap-1 text-[var(--atlas-accent)] hover:underline"
                        >
                          <FileText className="w-3 h-3" /> 运行手册
                        </button>
                      )}
                      {hf.summary_path && (
                        <button
                          type="button"
                          onClick={() => onOpenComputeDoc(hf.summary_path, "结果汇总")}
                          className="inline-flex items-center gap-1 text-[var(--atlas-verified)] hover:underline"
                        >
                          <CheckCircle2 className="w-3 h-3" /> 结果汇总
                        </button>
                      )}
                      {hf.ops_session_id && (
                        <button
                          type="button"
                          onClick={() => onJumpSession(hf.ops_session_id!)}
                          className="inline-flex items-center gap-1 text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)]"
                        >
                          <MessageSquare className="w-3 h-3" /> 运维会话
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2">
              <div className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                <BookMarked className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />
                远程计算与性能归档
              </div>
              {compute.remote_guides.length === 0 ? (
                <div className="text-[11.5px] text-[var(--atlas-ink-muted)]">
                  暂无远程计算归档文档。
                </div>
              ) : (
                <div className="space-y-1.5">
                  {compute.remote_guides.map((g) => (
                    <button
                      key={g.id}
                      type="button"
                      onClick={() => onOpenGuide(g)}
                      className="atlas-soft-row w-full text-left p-2 rounded-[var(--atlas-radius-sm)] hover:border-[var(--atlas-accent)]/60 transition-colors"
                    >
                      <div className="text-xs font-medium text-[var(--atlas-ink)] line-clamp-1">
                        {g.title}
                      </div>
                      {g.summary && (
                        <div className="text-[11px] text-[var(--atlas-ink-muted)] line-clamp-1">
                          {g.summary}
                        </div>
                      )}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
