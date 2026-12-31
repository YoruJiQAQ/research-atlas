import { useMemo, useState } from "react";
import {
  Activity,
  Bot,
  Cpu,
  ExternalLink,
  MessageSquare,
  Monitor,
  Terminal,
} from "lucide-react";
import { AGENT_META } from "../../lib/format";
import type {
  ComputeConsoleState,
  LiveSessionJobSummary,
  LiveSessionRecord,
  LiveSessionsResponse,
  OpenActionKind,
  ProjectSummary,
} from "../../types/atlas";
import {
  getProjectGeometry,
  ProjectShapeIcon,
  resolveProjectVisualStatus,
} from "../Glyphs";
import { IconActionBtn } from "../TactileUI";

interface LiveSessionsTabProps {
  allProjects: ProjectSummary[];
  liveSessions?: LiveSessionsResponse;
  compute?: ComputeConsoleState;
  onJumpSession: (sessionId: string, coordinate?: number | null) => void;
  onOpenAction: (
    kind: OpenActionKind,
    payload: { path?: string; session_id?: string; prompt?: string }
  ) => void;
}

type SessionFilterMode = "all" | "running" | "with_jobs";

const LIVE_STATE_META: Record<
  LiveSessionRecord["live_state"],
  { label: string; dotCls: string; textCls: string }
> = {
  running: {
    label: "运行中",
    dotCls: "bg-emerald-500 animate-pulse",
    textCls: "bg-emerald-500/14 text-emerald-700 [.dark_&]:text-emerald-300",
  },
  recent: {
    label: "近 1 小时",
    dotCls: "bg-amber-400",
    textCls: "bg-amber-500/14 text-amber-700 [.dark_&]:text-amber-300",
  },
  idle: {
    label: "空闲",
    dotCls: "bg-slate-400/60",
    textCls: "bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]",
  },
};

function formatSecondsAgo(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return "";
  if (sec < 60) return `${Math.max(1, Math.round(sec))} 秒前`;
  if (sec < 3600) return `${Math.round(sec / 60)} 分钟前`;
  if (sec < 86400) return `${Math.round(sec / 3600)} 小时前`;
  return `${Math.round(sec / 86400)} 天前`;
}

function cleanSessionTitle(raw: string | null | undefined, fallbackId?: string): string {
  const txt = String(raw || "")
    .replace(/^\[Research Atlas Cross-Session Exchange\]\s*/i, "")
    .replace(/^#\s+/, "")
    .trim();
  if (txt) return txt;
  return fallbackId ? `会话 ${fallbackId.slice(0, 8)}` : "未命名会话";
}

function openExternalDeepLink(uri: string | null | undefined): boolean {
  if (!uri) return false;
  try {
    const a = document.createElement("a");
    a.href = uri;
    a.rel = "noopener noreferrer";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    return true;
  } catch {
    try {
      window.open(uri, "_blank", "noopener,noreferrer");
      return true;
    } catch {
      return false;
    }
  }
}

function resolveSessionJobs(
  session: LiveSessionRecord,
  compute?: ComputeConsoleState
): { jobs: LiveSessionJobSummary[]; leases: string[] } {
  const directJobs = session.active_jobs ?? [];
  const directLeases = session.held_leases ?? [];
  if (directJobs.length > 0 || directLeases.length > 0) {
    return { jobs: directJobs, leases: directLeases };
  }
  const matched = (compute?.jobs ?? []).filter(
    (j) =>
      j.status === "running" &&
      j.session_id &&
      (j.session_id === session.id ||
        j.session_id === session.native_id ||
        session.id.endsWith(j.session_id))
  );
  if (matched.length === 0) return { jobs: [], leases: [] };
  const jobs: LiveSessionJobSummary[] = matched.map((j) => ({
    job_id: j.job_id,
    title: j.title,
    target: j.target,
    status: j.status,
    lease_labels: j.lease_labels ?? [],
    pct: j.pct,
    eta_hours: j.eta_hours,
    managed_externally: j.managed_externally,
  }));
  const leases = Array.from(new Set(matched.flatMap((j) => j.lease_labels ?? [])));
  return { jobs, leases };
}

export function LiveSessionsTab({
  allProjects,
  liveSessions,
  compute,
  onJumpSession,
  onOpenAction,
}: LiveSessionsTabProps) {
  const [filterMode, setFilterMode] = useState<SessionFilterMode>("all");

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  const enrichedItems = useMemo(() => {
    const items = liveSessions?.items ?? [];
    return items.map((s) => {
      const held = resolveSessionJobs(s, compute);
      return {
        session: s,
        heldJobs: held.jobs,
        heldLeases: held.leases,
        hasCompute: held.jobs.length > 0 || held.leases.length > 0,
      };
    });
  }, [liveSessions?.items, compute]);

  const computeHolderCount = useMemo(
    () => enrichedItems.filter((it) => it.hasCompute).length,
    [enrichedItems]
  );

  const filteredItems = useMemo(() => {
    if (filterMode === "running") {
      return enrichedItems.filter((it) => it.session.live_state === "running");
    }
    if (filterMode === "with_jobs") {
      return enrichedItems.filter((it) => it.hasCompute);
    }
    return enrichedItems;
  }, [enrichedItems, filterMode]);

  const groups = useMemo(() => {
    const guiMain: typeof filteredItems = [];
    const subagents: typeof filteredItems = [];
    const codex: typeof filteredItems = [];

    for (const item of filteredItems) {
      const { session } = item;
      if (session.agent === "codex") {
        codex.push(item);
      } else if (session.is_subagent || session.agent === "antigravity_cli") {
        subagents.push(item);
      } else {
        guiMain.push(item);
      }
    }

    return [
      {
        id: "gui",
        title: "Antigravity 桌面会话",
        icon: Monitor,
        items: guiMain,
      },
      {
        id: "subagents",
        title: "子代理与后台会话",
        icon: Bot,
        items: subagents,
      },
      {
        id: "codex",
        title: "Codex 会话",
        icon: Terminal,
        items: codex,
      },
    ].filter((g) => g.items.length > 0);
  }, [filteredItems]);

  return (
    <div className="space-y-4">
      {/* Top Status & Filter Bar */}
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <span className="font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
            <Activity className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
            实时会话监控
          </span>
          <span className="text-[11px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
            运行中 {liveSessions?.running_count ?? 0} · 近 1 小时 {liveSessions?.recent_count ?? 0} · 持有算力 {computeHolderCount}
          </span>
        </div>

        <div className="inline-flex items-center gap-1 p-0.5 rounded-[var(--atlas-radius-sm)] bg-[var(--atlas-surface-subtle)] border border-[var(--atlas-border)]">
          {(
            [
              { id: "all" as const, label: "全部", count: enrichedItems.length },
              {
                id: "running" as const,
                label: "运行中",
                count: liveSessions?.running_count ?? 0,
              },
              { id: "with_jobs" as const, label: "持有算力", count: computeHolderCount },
            ] as const
          ).map((opt) => {
            const active = filterMode === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => setFilterMode(opt.id)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] text-[11px] transition-colors ${
                  active
                    ? "bg-[var(--atlas-surface)] text-[var(--atlas-accent)] font-semibold shadow-xs"
                    : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                <span>{opt.label}</span>
                <span className="font-mono text-[10px] opacity-75 tabular-nums">
                  {opt.count}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Grouped Spacious 2-Column Session Grid */}
      {groups.length === 0 ? (
        <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-10 text-center text-xs text-[var(--atlas-ink-muted)]">
          {filterMode === "with_jobs"
            ? "当前没有会话持有活跃算力租约。"
            : filterMode === "running"
              ? "当前没有正在运行的会话。"
              : "暂未检测到本地会话记录。"}
        </div>
      ) : (
        <div className="space-y-5">
          {groups.map((grp) => {
            const GroupIcon = grp.icon;
            return (
              <section key={grp.id} className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                    <GroupIcon className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                    <span>{grp.title}</span>
                    <span className="font-mono text-[11px] font-normal text-[var(--atlas-ink-muted)] tabular-nums">
                      ({grp.items.length})
                    </span>
                  </h3>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                  {grp.items.map(({ session: s, heldJobs, heldLeases, hasCompute }) => {
                    const stateMeta = LIVE_STATE_META[s.live_state] ?? LIVE_STATE_META.idle;
                    const agentMeta =
                      AGENT_META[s.agent as keyof typeof AGENT_META] ?? AGENT_META.antigravity;
                    const proj = s.project_id ? projectMap.get(s.project_id) : null;
                    const geom = proj
                      ? getProjectGeometry({
                          id: proj.id,
                          name: proj.name,
                          ownership: proj.ownership,
                        })
                      : null;
                    const visual = proj
                      ? resolveProjectVisualStatus({
                          status: proj.status,
                          verify_tier: proj.verify_tier,
                        })
                      : null;
                    const displayTitle = cleanSessionTitle(s.title, s.native_id);
                    const isCodex = s.agent === "codex";

                    return (
                      <div
                        key={s.id}
                        onClick={() => onJumpSession(s.id)}
                        role="button"
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            onJumpSession(s.id);
                          }
                        }}
                        className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 hover:border-[var(--atlas-accent)]/60 transition-colors space-y-2.5 cursor-pointer text-left"
                      >
                        {/* Header Row: Single Status Indicator + Real Title + Time */}
                        <div className="flex items-start justify-between gap-2.5">
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-[10.5px] font-medium shrink-0 ${stateMeta.textCls}`}
                            >
                              <span className={`w-1.5 h-1.5 rounded-full ${stateMeta.dotCls}`} />
                              {stateMeta.label}
                            </span>
                            <span className="text-[13px] font-semibold text-[var(--atlas-ink)] truncate">
                              {displayTitle}
                            </span>
                          </div>
                          <span className="text-[10.5px] font-mono text-[var(--atlas-ink-muted)] shrink-0 tabular-nums pt-0.5">
                            {formatSecondsAgo(s.seconds_ago)}
                          </span>
                        </div>

                        {/* Metadata & 1-Click Actions Row */}
                        <div className="flex items-center justify-between gap-2 text-[11px] text-[var(--atlas-ink-muted)]">
                          <div className="flex items-center gap-1.5 min-w-0 font-mono">
                            {geom && visual && (
                              <ProjectShapeIcon
                                shape={geom.shape}
                                color={visual.colorVar}
                                fill={visual.softVar}
                                size={12}
                              />
                            )}
                            <span className="truncate">
                              {s.project_name || (s.domain === "infra" ? "运维与系统" : "未归类")}
                              {` · ${agentMeta.short}`}
                              {s.model ? ` · ${s.model}` : ""}
                              {s.step_count > 0 ? ` · ${s.step_count} 步` : ""}
                            </span>
                          </div>

                          <div
                            className="flex items-center gap-1 shrink-0"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <IconActionBtn
                              size="xs"
                              icon={<MessageSquare className="w-3 h-3" />}
                              label="查看 AI 对话详情"
                              onClick={() => onJumpSession(s.id)}
                            />
                            {(s.deep_link_uri || s.native_id) && (
                              <IconActionBtn
                                size="xs"
                                tone="accent"
                                icon={<ExternalLink className="w-3 h-3" />}
                                label={
                                  isCodex
                                    ? "在 Codex 中打开会话"
                                    : "在 Antigravity 中打开会话"
                                }
                                onClick={() => {
                                  if (!openExternalDeepLink(s.deep_link_uri)) {
                                    onOpenAction(
                                      isCodex ? "codex_thread" : "antigravity_prompt",
                                      { session_id: s.native_id }
                                    );
                                  }
                                }}
                              />
                            )}
                          </div>
                        </div>

                        {/* Held Compute Jobs / Hardware Leases Strip */}
                        {hasCompute && (
                          <div className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-accent)]/35 bg-[var(--atlas-accent-soft)]/35 px-2.5 py-2 space-y-1">
                            {heldJobs.length > 0 ? (
                              heldJobs.map((job) => (
                                <div
                                  key={job.job_id}
                                  className="flex flex-wrap items-center justify-between gap-2 text-[11px]"
                                >
                                  <div className="flex items-center gap-1.5 min-w-0">
                                    <Cpu className="w-3 h-3 text-[var(--atlas-accent)] shrink-0" />
                                    <span className="font-medium text-[var(--atlas-ink)] truncate">
                                      {job.title}
                                    </span>
                                  </div>
                                  <span className="font-mono text-[10.5px] text-[var(--atlas-accent)] tabular-nums shrink-0">
                                    {job.lease_labels.length > 0
                                      ? job.lease_labels.join(" · ")
                                      : job.target}
                                    {job.pct != null ? ` · ${job.pct.toFixed(1)}%` : ""}
                                    {job.eta_hours != null
                                      ? ` · ${job.eta_hours.toFixed(1)} h`
                                      : ""}
                                  </span>
                                </div>
                              ))
                            ) : (
                              <div className="flex items-center gap-1.5 text-[11px] font-mono text-[var(--atlas-accent)]">
                                <Cpu className="w-3 h-3 shrink-0" />
                                <span className="truncate">
                                  持有资源：{heldLeases.join(" · ")}
                                </span>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
