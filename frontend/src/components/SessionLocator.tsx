import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "motion/react";
import {
  ArrowRight,
  Bot,
  ExternalLink,
  GitFork,
  Loader2,
  MessageSquare,
  Search,
  Sparkles,
  Terminal,
  User,
} from "lucide-react";
import {
  IconActionBtn,
  RelicPingIcon,
  SignalCassetteIcon,
  TactileButton,
  UsageHelpPopover,
} from "./TactileUI";
import {
  CopyPathButton,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
} from "../lib/navHistory";
import { atlasApi } from "../lib/api";
import {
  AGENT_META,
  ANCHOR_KIND_META,
  cleanPreviewText,
  copyToClipboard,
  formatDateTime,
  formatLatency,
  formatRelativeTime,
  formatTokens,
  sanitizeSessionMarkdown,
  truncateMarkdownPreservingBlocks,
} from "../lib/format";
import { AtlasMarkdown } from "./AtlasMarkdown";
import type {
  AnchorHit,
  ConversationSummary,
  OpenActionKind,
  ProjectSummary,
  SessionLocateResponse,
  SessionTimelineResponse,
} from "../types/atlas";
import type { SessionJumpTarget, TranscriptTurnExtended } from "../types/ui";
import {
  EmptyGeometry,
  FileTypeGlyph,
  GeometricSkeleton,
} from "./Glyphs";

const LOCATOR_EXAMPLES = [
  "项目总结",
  "架构设计",
  "报错排查",
  "实验数据",
  "参数配置",
];

function formatCoordinatePill(
  coord: number | null | undefined,
  coordKind?: string | null,
  agent?: string | null,
  displayIndex?: number | null
): string {
  const prefix =
    coordKind === "jsonl_line"
      ? "line"
      : coordKind === "rollout_ordinal"
        ? "ord"
        : coordKind === "step_index"
          ? "step"
          : agent === "codex"
            ? "ord"
            : "step";
  const main = coord !== null && coord !== undefined ? `${prefix} ${coord}` : "anchor";
  if (displayIndex !== null && displayIndex !== undefined && displayIndex !== coord) {
    return `第 ${displayIndex} 条 · ${main}`;
  }
  return main;
}

function getCoordinateStatusMeta(status?: string | null): {
  label: string;
  cls: string;
} | null {
  if (status === "exact") {
    return {
      label: "对话原文",
      cls: "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]",
    };
  }
  if (status === "indexed_anchor_only") {
    return {
      label: "仅摘要记录",
      cls: "bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]",
    };
  }
  if (status === "raw_unavailable") {
    return {
      label: "原始记录不可用",
      cls: "bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]",
    };
  }
  return null;
}

interface SessionLocatorProps {
  allProjects: ProjectSummary[];
  activeGroupId?: string;
  domain?: "research" | "general" | "all";
  jumpTarget: SessionJumpTarget | null;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (
    kind: OpenActionKind,
    payload: { path?: string; session_id?: string; prompt?: string }
  ) => void;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}

export function SessionLocator({
  allProjects,
  activeGroupId = "all",
  domain = "research",
  jumpTarget,
  onOpenProject,
  onOpenAction,
  onNotify,
}: SessionLocatorProps) {
  // Natural-language anchor locator state
  const [locateQuery, setLocateQuery] = useState("");
  const [locateLoading, setLocateLoading] = useState(false);
  const [locateResult, setLocateResult] = useState<SessionLocateResponse | null>(null);
  const locateAbortRef = useRef<AbortController | null>(null);

  // Unified sessions list state
  const [agentFilter, setAgentFilter] = useState<"all" | "antigravity" | "codex">("all");
  const [domainFilter, setDomainFilter] = useState<"research" | "all">("research");
  const [projectFilter, setProjectFilter] = useState("");
  const [listQuery, setListQuery] = useState("");
  const [sessions, setSessions] = useState<ConversationSummary[]>([]);
  const [totalSessions, setTotalSessions] = useState(0);
  const [loadingList, setLoadingList] = useState(false);

  // Selected session & Visual Reasoning Pivot Timeline
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [targetCoordinate, setTargetCoordinate] = useState<number | null>(null);
  const [highlightAnchorId, setHighlightAnchorId] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<SessionTimelineResponse | null>(null);
  const [loadingTimeline, setLoadingTimeline] = useState(false);
  const [timelineError, setTimelineError] = useState<string | null>(null);
  const [copiedUri, setCopiedUri] = useState(false);
  const [expandedTurns, setExpandedTurns] = useState<Record<string, boolean>>({});
  const [expandedFolds, setExpandedFolds] = useState<Record<string, boolean>>({});
  const [scrollNonce, setScrollNonce] = useState(0);

  const turnRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const anchorNodeRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const activeTargetNodeRef = useRef<HTMLDivElement | null>(null);
  const timelineScrollRef = useRef<HTMLDivElement>(null);

  const activeConvTitle = timeline?.conversation?.title ?? null;
  const sessionHistoryRef = useRef({
    locateQuery,
    agentFilter,
    domainFilter,
    projectFilter,
    listQuery,
    selectedSessionId,
    targetCoordinate,
    highlightAnchorId,
    expandedTurns,
    expandedFolds,
    activeConvTitle,
  });
  sessionHistoryRef.current = {
    locateQuery,
    agentFilter,
    domainFilter,
    projectFilter,
    listQuery,
    selectedSessionId,
    targetCoordinate,
    highlightAnchorId,
    expandedTurns,
    expandedFolds,
    activeConvTitle,
  };

  useEffect(() => {
    return registerUiStateProvider("sessionLocator", {
      capture: () => ({ ...sessionHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof sessionHistoryRef.current>;
        if (typeof snap.locateQuery === "string") setLocateQuery(snap.locateQuery);
        if (
          snap.agentFilter === "all" ||
          snap.agentFilter === "antigravity" ||
          snap.agentFilter === "codex"
        ) {
          setAgentFilter(snap.agentFilter);
        }
        if (snap.domainFilter === "research" || snap.domainFilter === "all") {
          setDomainFilter(snap.domainFilter);
        }
        if (typeof snap.projectFilter === "string") {
          setProjectFilter(snap.projectFilter);
        }
        if (typeof snap.listQuery === "string") setListQuery(snap.listQuery);
        if (snap.selectedSessionId !== undefined) {
          setSelectedSessionId(snap.selectedSessionId ?? null);
        }
        if (snap.targetCoordinate !== undefined) {
          setTargetCoordinate(snap.targetCoordinate ?? null);
        }
        if (snap.highlightAnchorId !== undefined) {
          setHighlightAnchorId(snap.highlightAnchorId ?? null);
        }
        if (snap.expandedTurns && typeof snap.expandedTurns === "object") {
          setExpandedTurns(snap.expandedTurns);
        }
        if (snap.expandedFolds && typeof snap.expandedFolds === "object") {
          setExpandedFolds(snap.expandedFolds);
        }
      },
      describeLocation: () =>
        sessionHistoryRef.current.activeConvTitle
          ? `对话：${sessionHistoryRef.current.activeConvTitle.slice(0, 18)}`
          : "对话记录",
    });
  }, []);

  useEffect(() => {
    if (projectFilter && !allProjects.some((p) => p.id === projectFilter)) {
      setProjectFilter("");
    }
  }, [activeGroupId, allProjects, projectFilter]);

  const effectiveGroupId = activeGroupId && activeGroupId !== "all" ? activeGroupId : undefined;
  const effectiveSessionDomain: "research" | "general" | "all" =
    effectiveGroupId && domain !== "research" ? "all" : domainFilter;

  // Run natural-language anchor locator
  const runLocate = useCallback(
    async (qText: string) => {
      const trimmed = qText.trim();
      if (!trimmed) {
        locateAbortRef.current?.abort();
        setLocateResult(null);
        setLocateLoading(false);
        return;
      }
      locateAbortRef.current?.abort();
      const ctrl = new AbortController();
      locateAbortRef.current = ctrl;
      setLocateLoading(true);
      try {
        const res = await atlasApi.locateSessions(
          {
            q: trimmed,
            agent: agentFilter,
            project_id: projectFilter || undefined,
            domain: effectiveSessionDomain,
            group_id: effectiveGroupId,
            limit: 15,
          },
          ctrl.signal
        );
        if (!ctrl.signal.aborted) setLocateResult(res);
      } catch {
        // Ignore aborted or handled smoothly
      } finally {
        if (!ctrl.signal.aborted) setLocateLoading(false);
      }
    },
    [agentFilter, projectFilter, effectiveSessionDomain, effectiveGroupId]
  );

  useEffect(() => {
    if (!locateQuery.trim()) {
      setLocateResult(null);
      return;
    }
    const timer = window.setTimeout(() => void runLocate(locateQuery), 180);
    return () => window.clearTimeout(timer);
  }, [locateQuery, runLocate]);

  // Fetch unified session directory
  const fetchSessions = useCallback(async () => {
    setLoadingList(true);
    try {
      const res = await atlasApi.getSessions({
        agent: agentFilter,
        project_id: projectFilter || undefined,
        domain: effectiveSessionDomain,
        group_id: effectiveGroupId,
        q: listQuery.trim() || undefined,
        limit: 60,
        offset: 0,
      });
      setSessions(res.items);
      setTotalSessions(res.total);
      setSelectedSessionId((prev) =>
        prev && res.items.some((s) => s.id === prev) ? prev : res.items[0]?.id ?? null
      );
    } finally {
      setLoadingList(false);
    }
  }, [agentFilter, projectFilter, effectiveSessionDomain, effectiveGroupId, listQuery]);

  useEffect(() => {
    const timer = window.setTimeout(() => void fetchSessions(), 140);
    return () => window.clearTimeout(timer);
  }, [fetchSessions]);

  // Load timeline for selected session & target coordinate
  const loadTimeline = useCallback(
    async (sessionId: string, around?: number | null) => {
      setLoadingTimeline(true);
      setTimelineError(null);
      try {
        const res = await atlasApi.getSessionTimeline(sessionId, {
          around: around ?? undefined,
          window: 8,
          include_full_turns: true,
        });
        setTimeline(res);
      } catch (err) {
        setTimelineError(err instanceof Error ? err.message : "加载会话时间线失败");
      } finally {
        setLoadingTimeline(false);
      }
    },
    []
  );

  useEffect(() => {
    if (!selectedSessionId) return;
    void loadTimeline(selectedSessionId, targetCoordinate);
  }, [selectedSessionId, targetCoordinate, loadTimeline]);

  // React to external navigation jump targets (from Search, Overview, ProjectDrawer)
  useEffect(() => {
    if (!jumpTarget) return;
    setSelectedSessionId(jumpTarget.sessionId);
    setTargetCoordinate(jumpTarget.aroundCoordinate ?? null);
    setHighlightAnchorId(jumpTarget.highlightAnchorId ?? null);
    if (jumpTarget.query) setLocateQuery(jumpTarget.query);
    setScrollNonce((n) => n + 1);
  }, [jumpTarget]);

  // R17: Scroll transcript container smoothly to target turn or anchor card (with auto-unfold!)
  useEffect(() => {
    if (!timeline || timeline.conversation.id !== selectedSessionId) return;
    if (targetCoordinate === null && highlightAnchorId === null) return;

    const scrollTargetIntoTimeline = () => {
      const node =
        activeTargetNodeRef.current ||
        (highlightAnchorId ? anchorNodeRefs.current[highlightAnchorId] : null) ||
        (targetCoordinate !== null ? turnRefs.current[targetCoordinate] : null);
      if (!node) return;
      node.scrollIntoView({ behavior: "smooth", block: "center" });
    };

    let timer1 = 0;
    const raf1 = window.requestAnimationFrame(() => {
      timer1 = window.setTimeout(scrollTargetIntoTimeline, 40);
    });
    const timer2 = window.setTimeout(scrollTargetIntoTimeline, 160);
    return () => {
      window.cancelAnimationFrame(raf1);
      if (timer1) window.clearTimeout(timer1);
      window.clearTimeout(timer2);
    };
  }, [
    timeline,
    selectedSessionId,
    targetCoordinate,
    highlightAnchorId,
    scrollNonce,
  ]);

  const selectAnchorHit = (hit: AnchorHit) => {
    if (selectedSessionId && selectedSessionId !== hit.conversation_id) {
      pushAtlasHistorySnapshot(
        activeConvTitle ? `对话：${activeConvTitle.slice(0, 18)}` : "对话记录"
      );
    }
    const coord = hit.step_index ?? hit.rollout_ordinal ?? null;
    setSelectedSessionId(hit.conversation_id);
    setTargetCoordinate(coord);
    setHighlightAnchorId(hit.id);
    setScrollNonce((n) => n + 1);
  };

  const activeConv = timeline?.conversation ?? null;

  // Collapse empty / tool-only intermediate steps into interactive inline divider rows (never hiding target!)
  const displayTimelineEntries = useMemo(() => {
    const rawTurns = (timeline?.turns ?? []) as TranscriptTurnExtended[];
    type Entry =
      | {
          kind: "collapsed";
          count: number;
          key: string;
          turns: TranscriptTurnExtended[];
        }
      | { kind: "turn"; turn: TranscriptTurnExtended; isTarget: boolean };

    const entries: Entry[] = [];
    let pendingBlankCount = 0;
    let pendingTurns: TranscriptTurnExtended[] = [];
    let blankKeySeed = 0;

    const flushBlank = () => {
      if (pendingBlankCount > 0) {
        const foldKey = `collapsed-${blankKeySeed}`;
        if (expandedFolds[foldKey] && pendingTurns.length > 0) {
          for (const pt of pendingTurns) {
            entries.push({ kind: "turn", turn: pt, isTarget: false });
          }
        } else {
          entries.push({
            kind: "collapsed",
            count: pendingBlankCount,
            key: foldKey,
            turns: pendingTurns,
          });
        }
        pendingBlankCount = 0;
        pendingTurns = [];
      }
    };

    for (const turn of rawTurns) {
      const isTarget =
        (targetCoordinate !== null &&
          (turn.coordinate === targetCoordinate ||
            turn.display_index === targetCoordinate)) ||
        (highlightAnchorId !== null && turn.anchor_id === highlightAnchorId);

      const preCollapsed = turn.collapsed_steps_before ?? 0;
      if (preCollapsed > 0 && !isTarget) {
        pendingBlankCount += preCollapsed;
        blankKeySeed = turn.coordinate;
      }

      const trimmedContent = (turn.content || "").trim();
      const isEmptyIntermediate =
        !isTarget &&
        !turn.is_anchor &&
        (turn.role === "tool" || trimmedContent.length === 0);

      if (isEmptyIntermediate) {
        pendingBlankCount += 1;
        pendingTurns.push(turn);
        blankKeySeed = turn.coordinate;
      } else {
        flushBlank();
        entries.push({ kind: "turn", turn, isTarget });
      }
    }
    flushBlank();
    return entries;
  }, [timeline, targetCoordinate, highlightAnchorId, expandedFolds]);

  return (
    <div className="space-y-4">
      {/* Hero Natural-Language Anchor Locator Bar */}
      <section className="rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-accent)]/45 bg-[var(--atlas-surface)] p-4 shadow-[0_10px_30px_-18px_rgba(14,165,164,0.3)] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <SignalCassetteIcon size={17} />
            <h2 className="text-sm font-semibold text-[var(--atlas-ink)]">
              会话检索
            </h2>
          </div>
          <div className="flex items-center gap-2">
            {locateResult && (
              <span className="text-[11px] font-mono tabular-nums px-2 py-0.5 rounded-full bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                {formatLatency(locateResult.elapsed_ms)} · {locateResult.total} 条命中
              </span>
            )}
            <UsageHelpPopover
              items={[
                "搜索机理讨论、实验参数决策或报错问题，定位具体对话轮次",
                "点击关键转折胶囊立即滚动并高亮对应对话步骤",
              ]}
            />
          </div>
        </div>

        <div className="flex items-center gap-2 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)]/65 px-3 py-2 focus-within:border-[var(--atlas-accent)]">
          {locateLoading ? (
            <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)] shrink-0" />
          ) : (
            <Sparkles className="w-4 h-4 text-[var(--atlas-orbit)] shrink-0" />
          )}
          <input
            type="text"
            value={locateQuery}
            onChange={(e) => setLocateQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void runLocate(locateQuery);
            }}
            placeholder="问助手：帮我找到之前讨论出某机理/结论/Bug修正的会话位置..."
            className="flex-1 bg-transparent text-sm text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none"
          />
          {locateQuery && (
            <button
              type="button"
              onClick={() => {
                setLocateQuery("");
                setLocateResult(null);
              }}
              className="text-xs text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] px-2"
            >
              清空
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[11px] text-[var(--atlas-ink-muted)]">常用机制定位:</span>
          {LOCATOR_EXAMPLES.map((ex) => (
            <button
              key={ex}
              type="button"
              onClick={() => setLocateQuery(ex)}
              className="px-2.5 py-0.5 rounded-full text-[11px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
            >
              {ex}
            </button>
          ))}
        </div>

        {/* Highlighted Anchor Hit Cards */}
        {locateResult && (
          <div className="pt-2 border-t border-[var(--atlas-border)] space-y-2">
            {locateResult.hits.length === 0 ? (
              <p className="text-xs text-[var(--atlas-ink-muted)] py-2">
                未找到匹配的对话结论。可切换下方“全部领域”或缩短关键词。
              </p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5 max-h-[290px] overflow-y-auto pr-1">
                {locateResult.hits.map((hit) => {
                  const agentMeta = AGENT_META[hit.agent] ?? AGENT_META.antigravity;
                  const kindMeta = ANCHOR_KIND_META[hit.anchor_kind] ?? {
                    label: hit.anchor_kind,
                    colorVar: "var(--atlas-accent)",
                    softVar: "var(--atlas-accent-soft)",
                  };
                  const coord = hit.step_index ?? hit.rollout_ordinal;
                  const selected = highlightAnchorId === hit.id;

                  return (
                    <button
                      key={hit.id}
                      type="button"
                      onClick={() => selectAnchorHit(hit)}
                      className={`text-left p-3 rounded-[var(--atlas-radius-md)] border transition-all space-y-1.5 ${
                        selected
                          ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/40"
                          : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/45 hover:border-[var(--atlas-accent)]/60"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1">
                        <div className="flex items-center gap-1">
                          <span
                            className="px-1.5 py-0.5 rounded text-[10px] font-mono font-medium"
                            style={{
                              backgroundColor: agentMeta.softVar,
                              color: agentMeta.colorVar,
                            }}
                          >
                            {agentMeta.short}
                          </span>
                          <span
                            className="px-1.5 py-0.5 rounded text-[10px] font-medium"
                            style={{
                              backgroundColor: kindMeta.softVar,
                              color: kindMeta.colorVar,
                            }}
                          >
                            {kindMeta.label}
                          </span>
                          {Boolean(hit.is_user_correction) && (
                            <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                              我的纠正
                            </span>
                          )}
                        </div>
                        <span className="font-mono text-[10px] tabular-nums text-[var(--atlas-ink-muted)]">
                          {coord !== null && coord !== undefined
                            ? formatCoordinatePill(
                                coord,
                                hit.source_coord_kind,
                                hit.agent,
                                hit.display_index
                              )
                            : hit.turn_id
                              ? hit.turn_id.slice(0, 8)
                              : "anchor"}
                        </span>
                      </div>

                      <div className="text-xs font-semibold text-[var(--atlas-ink)] line-clamp-1">
                        {cleanPreviewText(hit.title || hit.conversation_title)}
                      </div>

                      <p className="text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-2 leading-relaxed">
                        {cleanPreviewText(hit.excerpt || hit.summary, hit.title)}
                      </p>

                      <div className="flex items-center justify-between text-[10px] text-[var(--atlas-ink-muted)]">
                        <span className="truncate max-w-[220px]">
                          {hit.project_name || hit.conversation_title}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </section>

      {/* Split Pane: Unified Session Directory (Left 5) + Visual Reasoning Pivot Timeline (Right 7) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* Left: Sticky Unified Antigravity + Codex Session List */}
        <aside className="lg:col-span-5 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] flex flex-col rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] overflow-hidden">
          <div className="p-3 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex rounded-full p-0.5 bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[11px]">
                {(
                  [
                    { id: "all", label: "全部" },
                    { id: "antigravity", label: "Antigravity" },
                    { id: "codex", label: "Codex" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setAgentFilter(item.id)}
                    className={`px-2.5 py-0.5 rounded-full transition-colors ${
                      agentFilter === item.id
                        ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              <div className="inline-flex rounded-full p-0.5 bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[11px]">
                <button
                  type="button"
                  onClick={() => setDomainFilter("research")}
                  className={`px-2 py-0.5 rounded-full ${
                    domainFilter === "research"
                      ? "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)] font-medium"
                      : "text-[var(--atlas-ink-muted)]"
                  }`}
                >
                  仅科研
                </button>
                <button
                  type="button"
                  onClick={() => setDomainFilter("all")}
                  className={`px-2 py-0.5 rounded-full ${
                    domainFilter === "all"
                      ? "bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink)] font-medium"
                      : "text-[var(--atlas-ink-muted)]"
                  }`}
                >
                  全部 ({totalSessions})
                </button>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={listQuery}
                  onChange={(e) => setListQuery(e.target.value)}
                  placeholder="过滤会话标题..."
                  className="w-full pl-8 pr-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                />
              </div>
              <select
                value={projectFilter}
                onChange={(e) => setProjectFilter(e.target.value)}
                aria-label="按项目筛选对话"
                className="text-xs rounded-[var(--atlas-radius-sm)] px-2 py-1 border border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] max-w-[140px]"
              >
                <option value="">全部项目</option>
                {allProjects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.short_label || p.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div
            data-atlas-scroll-id="session-locator-list"
            className="divide-y divide-[var(--atlas-border)] flex-1 min-h-0 max-h-[640px] lg:max-h-none overflow-y-auto"
          >
            {loadingList && sessions.length === 0 ? (
              <div className="p-3">
                <GeometricSkeleton rows={5} />
              </div>
            ) : sessions.length === 0 ? (
              <div className="p-5">
                <EmptyGeometry title="暂无匹配的历史会话" subtitle="尝试切换为“全部”领域或清空标题筛选。" />
              </div>
            ) : (
              sessions.map((conv) => {
                const agentInfo = AGENT_META[conv.agent] ?? AGENT_META.antigravity;
                const active = selectedSessionId === conv.id;
                return (
                  <button
                    key={conv.id}
                    type="button"
                    onClick={() => {
                      if (selectedSessionId && selectedSessionId !== conv.id) {
                        pushAtlasHistorySnapshot(
                          activeConvTitle
                            ? `对话：${activeConvTitle.slice(0, 18)}`
                            : "对话记录"
                        );
                      }
                      setSelectedSessionId(conv.id);
                      setTargetCoordinate(null);
                      setHighlightAnchorId(null);
                    }}
                    className={`w-full text-left px-3.5 py-3 transition-colors ${
                      active
                        ? "bg-[var(--atlas-accent-soft)]/45 border-l-2 border-l-[var(--atlas-accent)]"
                        : "hover:bg-[var(--atlas-surface-elevated)]/60"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span
                          className="px-1.5 py-0.5 rounded text-[10px] font-mono font-medium shrink-0"
                          style={{
                            backgroundColor: agentInfo.softVar,
                            color: agentInfo.colorVar,
                          }}
                        >
                          {agentInfo.short}
                        </span>
                        {conv.fork_of_id && (
                          <span
                            className="inline-flex items-center gap-0.5 text-[10px] text-[var(--atlas-orbit)] shrink-0"
                            title={`分支自 ${conv.fork_of_id} (起始 step #${conv.start_step_index})`}
                          >
                            <GitFork className="w-3 h-3" />
                          </span>
                        )}
                        <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                          {conv.title || conv.native_id}
                        </span>
                      </div>
                      <span className="text-[10px] tabular-nums text-[var(--atlas-ink-muted)] shrink-0">
                        {formatRelativeTime(conv.last_modified_at)}
                      </span>
                    </div>

                    {conv.preview && (
                      <p className="mt-1 text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-1">
                        {cleanPreviewText(conv.preview, conv.title)}
                      </p>
                    )}

                    <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10px] tabular-nums text-[var(--atlas-ink-muted)]">
                      {conv.project_name && (
                        <span className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]">
                          {conv.project_name}
                        </span>
                      )}
                      <span>{conv.step_count} steps</span>
                      {conv.anchor_count > 0 && (
                        <span className="text-[var(--atlas-accent)]">
                          {conv.anchor_count} 条结论
                        </span>
                      )}
                      {conv.tokens_used > 0 && <span>{formatTokens(conv.tokens_used)} tok</span>}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        {/* Right: Visual Reasoning Pivot Timeline & Direct-Jump Launcher (Calm Precision Reading Zone!) */}
        <section
          data-calm-zone="true"
          className="lg:col-span-7 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] overflow-hidden min-h-[540px] flex flex-col"
        >
          {!selectedSessionId ? (
            <div className="p-8">
              <EmptyGeometry
                title="选择左侧对话或上方结论查看完整对话记录"
                subtitle="支持一键打开 Codex 原对话、在 Antigravity 继续或复制 conversation:// 链接。"
              />
            </div>
          ) : loadingTimeline && !timeline ? (
            <div className="p-5">
              <GeometricSkeleton rows={5} />
            </div>
          ) : timelineError ? (
            <div className="p-5 text-xs text-[var(--atlas-danger)]">{timelineError}</div>
          ) : activeConv && timeline ? (
            <>
              {/* Session Header + Real Direct-Jump Action Buttons */}
              <div className="p-4 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/65 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold"
                        style={{
                          backgroundColor: AGENT_META[activeConv.agent]?.softVar,
                          color: AGENT_META[activeConv.agent]?.colorVar,
                        }}
                      >
                        {AGENT_META[activeConv.agent]?.label ?? activeConv.agent}
                      </span>
                      {activeConv.model && (
                        <span className="px-1.5 py-0.5 rounded font-mono text-[10px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-muted)]">
                          {activeConv.model}
                        </span>
                      )}
                      {activeConv.project_id && (
                        <button
                          type="button"
                          onClick={() => onOpenProject(activeConv.project_id!)}
                          className="px-2 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:underline"
                        >
                          {activeConv.project_name || activeConv.project_id}
                        </button>
                      )}
                    </div>
                    <h3 className="mt-1.5 text-sm font-semibold text-[var(--atlas-ink)]">
                      {activeConv.title || activeConv.native_id}
                    </h3>
                    <div className="mt-1 flex flex-wrap items-center gap-3 text-[10.5px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                      <span>{activeConv.step_count} steps</span>
                      {activeConv.start_step_index > 0 && (
                        <span>起始 #{activeConv.start_step_index}</span>
                      )}
                      {activeConv.tokens_used > 0 && (
                        <span>{formatTokens(activeConv.tokens_used)} tokens</span>
                      )}
                      <span>{formatDateTime(activeConv.last_modified_at)}</span>
                      {(() => {
                        const statusMeta = getCoordinateStatusMeta(timeline.coordinate_status);
                        return statusMeta ? (
                          <span className={`px-1.5 py-0.5 rounded font-sans text-[10px] font-medium ${statusMeta.cls}`}>
                            {statusMeta.label}
                          </span>
                        ) : null;
                      })()}
                    </div>
                  </div>
                </div>

                {/* Primary Direct-Jump + Vector-Icon Secondary Actions */}
                <div className="flex flex-wrap items-center gap-1.5">
                  {activeConv.agent === "codex" ? (
                    <TactileButton
                      variant="teal-lock"
                      active
                      burst="spark"
                      onClick={() =>
                        onOpenAction("codex_thread", { session_id: activeConv.id })
                      }
                    >
                      <ExternalLink className="w-3.5 h-3.5" />
                      在 Codex 打开
                    </TactileButton>
                  ) : (
                    <>
                      <TactileButton
                        variant="teal-lock"
                        active
                        burst="spark"
                        onClick={() =>
                          onOpenAction("antigravity_prompt", {
                            session_id: activeConv.id,
                            prompt: `继续此前关于「${activeConv.title}」的研究进展（参考 ${activeConv.deep_link_uri}）`,
                          })
                        }
                      >
                        <Bot className="w-3.5 h-3.5" />
                        在 Antigravity 继续
                      </TactileButton>
                      <IconActionBtn
                        icon={<Terminal className="w-3.5 h-3.5" />}
                        label="在 CLI 终端打开"
                        onClick={() =>
                          onOpenAction("antigravity_cli", { session_id: activeConv.id })
                        }
                      />
                    </>
                  )}

                  <IconActionBtn
                    icon={<RelicPingIcon kind="copy" pinged={copiedUri} size={14} />}
                    label={
                      copiedUri
                        ? "✓ 已复制会话深链"
                        : `复制 ${activeConv.agent === "codex" ? "codex://" : "conversation://"} 链接`
                    }
                    onClick={async () => {
                      const uri =
                        activeConv.deep_link_uri ||
                        (activeConv.agent === "codex"
                          ? `codex://threads/${activeConv.native_id}`
                          : `conversation://${activeConv.native_id}`);
                      const ok = await copyToClipboard(uri);
                      if (ok) {
                        setCopiedUri(true);
                        window.setTimeout(() => setCopiedUri(false), 1100);
                      }
                      onNotify(
                        ok ? "success" : "error",
                        ok ? "已复制会话深链" : "复制失败",
                        uri
                      );
                    }}
                  />

                  {activeConv.cwd && (
                    <CopyPathButton
                      absPath={activeConv.cwd}
                      label="复制工作目录路径"
                      explorerKind="explorer_dir"
                    />
                  )}
                </div>
              </div>

              {/* Chronological Reasoning Pivot Milestones Strip */}
              {timeline.anchors.length > 0 && (
                <div className="px-4 py-3 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)] space-y-2">
                  <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                    关键转折 ({timeline.anchors.length})
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {timeline.anchors.map((a) => {
                      const coord = a.step_index ?? a.rollout_ordinal;
                      const kindMeta = ANCHOR_KIND_META[a.anchor_kind];
                      const active =
                        highlightAnchorId === a.id ||
                        (targetCoordinate !== null && coord === targetCoordinate);
                      return (
                        <button
                          key={a.id}
                          type="button"
                          onClick={() => {
                            setTargetCoordinate(coord ?? null);
                            setHighlightAnchorId(a.id);
                            setScrollNonce((n) => n + 1);
                          }}
                          className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] border transition-colors ${
                            active
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-ink)] font-medium"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]/60"
                          }`}
                        >
                          <span
                            className="w-1.5 h-1.5 rounded-full"
                            style={{ backgroundColor: kindMeta?.colorVar ?? "var(--atlas-accent)" }}
                          />
                          <span className="font-mono text-[10px] tabular-nums opacity-75">
                            {formatCoordinatePill(
                              coord,
                              a.source_coord_kind,
                              activeConv.agent,
                              a.display_index
                            )}
                          </span>
                          {Boolean(a.is_user_correction) && (
                            <span className="px-1 py-0.2 rounded text-[9px] font-medium bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                              纠正
                            </span>
                          )}
                          <span className="truncate max-w-[180px]">
                            {cleanPreviewText(a.title || kindMeta?.label || a.anchor_kind)}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Visual Reasoning Pivot Timeline Body */}
              <div
                ref={timelineScrollRef}
                data-atlas-scroll-id="session-locator-timeline"
                className="flex-1 overflow-y-auto p-4 space-y-4"
              >
                {loadingTimeline && (
                  <div className="flex items-center gap-2 text-xs text-[var(--atlas-accent)]">
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    <span>正在加载对话记录…</span>
                  </div>
                )}

                {displayTimelineEntries.length === 0 ? (
                  <div className="space-y-2.5">
                    {timeline.anchors.length > 0 ? (
                      timeline.anchors.map((a) => {
                        const cleanTitle = cleanPreviewText(a.title);
                        const aCoord = a.step_index ?? a.rollout_ordinal ?? null;
                        const isAnchorTarget =
                          highlightAnchorId === a.id ||
                          (targetCoordinate !== null && aCoord === targetCoordinate);
                        return (
                          <div
                            key={a.id}
                            ref={(el) => {
                              anchorNodeRefs.current[a.id] = el;
                              if (isAnchorTarget && el) {
                                activeTargetNodeRef.current = el;
                              }
                            }}
                            className={`p-3.5 rounded-[var(--atlas-radius-md)] border space-y-1.5 transition-all ${
                              isAnchorTarget
                                ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/30 shadow-[0_0_0_1px_var(--atlas-accent)]"
                                : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/40"
                            }`}
                          >
                            <div className="flex items-center justify-between text-[11px]">
                              <span className="font-semibold text-[var(--atlas-ink)]">
                                {cleanTitle}
                              </span>
                              <span className="font-mono text-[10px] text-[var(--atlas-ink-muted)]">
                                #{a.step_index ?? a.rollout_ordinal ?? 0}
                              </span>
                            </div>
                            <div className="text-xs leading-relaxed text-[var(--atlas-ink-secondary)]">
                              <AtlasMarkdown
                                content={sanitizeSessionMarkdown(a.excerpt || a.summary)}
                                onNavigateSession={(sid) => {
                                  setSelectedSessionId(sid);
                                  setTargetCoordinate(null);
                                }}
                              />
                            </div>
                          </div>
                        );
                      })
                    ) : (
                      <EmptyGeometry
                        title="暂无可展开的原始对话轮次"
                        subtitle="可直接点击上方按钮在原智能体客户端中打开完整会话。"
                      />
                    )}
                  </div>
                ) : (
                  <div className="relative pl-5 space-y-3 before:content-[''] before:absolute before:left-[7px] before:top-2 before:bottom-2 before:w-px before:bg-[var(--atlas-border-strong)]">
                    {displayTimelineEntries.map((entry) => {
                      if (entry.kind === "collapsed") {
                        const canExpand = entry.turns.length > 0;
                        return (
                          <div
                            key={entry.key}
                            className="relative flex items-center gap-2 py-1 text-[11px] text-[var(--atlas-ink-muted)]"
                          >
                            <span className="absolute -left-[17px] w-1.5 h-1.5 rounded-full bg-[var(--atlas-border-strong)]" />
                            <span className="flex-1 h-px bg-[var(--atlas-border)]" />
                            {canExpand ? (
                              <button
                                type="button"
                                onClick={() =>
                                  setExpandedFolds((prev) => ({
                                    ...prev,
                                    [entry.key]: true,
                                  }))
                                }
                                className="px-2.5 py-0.5 rounded-full bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] text-[10.5px] tabular-nums transition-colors"
                              >
                                · 已折叠 {entry.count} 个中间工具步骤（点击展开）·
                              </button>
                            ) : (
                              <span className="px-2 py-0.5 rounded-full bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[10.5px] tabular-nums">
                                · 已折叠 {entry.count} 个中间工具步骤 ·
                              </span>
                            )}
                            <span className="flex-1 h-px bg-[var(--atlas-border)]" />
                          </div>
                        );
                      }

                      const turn = entry.turn;
                      const turnKey = `${turn.coordinate}-${turn.turn_id ?? turn.role}`;
                      const isTarget = entry.isTarget;
                      const isUser = turn.role === "user";
                      const cleanedTurn = sanitizeSessionMarkdown(turn.content);
                      const truncatedInfo = truncateMarkdownPreservingBlocks(
                        cleanedTurn,
                        560
                      );
                      const isLongTurn = truncatedInfo.isTruncated;
                      // R17: Target turns auto-expand so matched conclusion formulas/tables/code are never truncated!
                      const isExpanded = isTarget || Boolean(expandedTurns[turnKey]);
                      const displayTurnText =
                        isLongTurn && !isExpanded
                          ? `${truncatedInfo.preview}\n\n…`
                          : cleanedTurn;
                      return (
                        <motion.div
                          key={turnKey}
                          ref={(el) => {
                            turnRefs.current[turn.coordinate] = el;
                            if (turn.display_index !== undefined && turn.display_index !== null) {
                              turnRefs.current[turn.display_index] = el;
                            }
                            if (turn.anchor_id) {
                              anchorNodeRefs.current[turn.anchor_id] = el;
                            }
                            if (isTarget && el) {
                              activeTargetNodeRef.current = el;
                            }
                          }}
                          initial={{ opacity: 0, y: 4 }}
                          animate={{ opacity: 1, y: 0 }}
                          className={`relative rounded-[var(--atlas-radius-md)] border p-3.5 transition-all ${
                            isTarget
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/30 shadow-[0_0_0_1px_var(--atlas-accent)]"
                              : turn.is_anchor
                                ? "border-[var(--atlas-orbit)]/55 bg-[var(--atlas-surface)]"
                                : "border-[var(--atlas-border)] bg-[var(--atlas-surface)]"
                          }`}
                        >
                          {/* Spine Node Dot */}
                          <span
                            className={`absolute -left-[19px] top-4 w-2.5 h-2.5 rounded-full border-2 border-[var(--atlas-surface)] ${
                              isTarget
                                ? "bg-[var(--atlas-accent)] scale-125"
                                : turn.is_anchor
                                  ? "bg-[var(--atlas-orbit)]"
                                  : "bg-[var(--atlas-border-strong)]"
                            }`}
                          />

                          <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                            <div className="flex items-center gap-1.5 text-[11px]">
                              {isUser ? (
                                <User className="w-3.5 h-3.5 text-[var(--atlas-ink-secondary)]" />
                              ) : (
                                <MessageSquare className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                              )}
                              <span className="font-semibold text-[var(--atlas-ink)]">
                                {isUser ? "研究者提问" : turn.role === "assistant" ? "AI 助手推理" : turn.role}
                              </span>
                              <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)] tabular-nums">
                                {formatCoordinatePill(
                                  turn.coordinate,
                                  turn.source_coord_kind ?? timeline.source_coord_kind,
                                  activeConv.agent,
                                  turn.display_index
                                )}
                              </span>
                              {(() => {
                                const turnStatus = getCoordinateStatusMeta(
                                  turn.coordinate_status ?? timeline.coordinate_status
                                );
                                return turnStatus ? (
                                  <span
                                    className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${turnStatus.cls}`}
                                  >
                                    {turnStatus.label}
                                  </span>
                                ) : null;
                              })()}
                              {Boolean(turn.is_user_correction) && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] font-semibold">
                                  我的纠正
                                </span>
                              )}
                              {turn.is_anchor && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] font-medium">
                                  对话结论
                                </span>
                              )}
                            </div>
                            {turn.created_at && (
                              <span className="text-[10px] tabular-nums text-[var(--atlas-ink-muted)]">
                                {formatDateTime(turn.created_at)}
                              </span>
                            )}
                          </div>

                          <div className="text-xs leading-relaxed text-[var(--atlas-ink-secondary)]">
                            <AtlasMarkdown
                              content={displayTurnText}
                              onNavigateSession={(sid) => {
                                setSelectedSessionId(sid);
                                setTargetCoordinate(null);
                              }}
                            />
                          </div>
                          {isLongTurn && !isTarget && (
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedTurns((prev) => ({
                                  ...prev,
                                  [turnKey]: !prev[turnKey],
                                }))
                              }
                              className="mt-2 inline-flex items-center gap-1 text-[11px] font-medium text-[var(--atlas-accent)] hover:underline"
                            >
                              {isExpanded ? "收起长文" : `展开全文（共 ${cleanedTurn.length} 字）`}
                            </button>
                          )}
                        </motion.div>
                      );
                    })}
                  </div>
                )}

                {/* Linked Files, Artifacts & Cross-Agent Linked Sessions */}
                {(timeline.linked_files.length > 0 ||
                  activeConv.artifacts.length > 0 ||
                  timeline.linked_sessions.length > 0) && (
                  <div className="pt-3 border-t border-[var(--atlas-border)] space-y-3">
                    {timeline.linked_sessions.length > 0 && (
                      <div className="space-y-1.5">
                        <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                          跨智能体关联会话 (Antigravity ⇄ Codex)
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {timeline.linked_sessions.map((ls) => (
                            <button
                              key={ls.id}
                              type="button"
                              onClick={() => {
                                if (selectedSessionId && selectedSessionId !== ls.id) {
                                  pushAtlasHistorySnapshot(
                                    activeConvTitle
                                      ? `对话：${activeConvTitle.slice(0, 18)}`
                                      : "对话记录"
                                  );
                                }
                                setSelectedSessionId(ls.id);
                                setTargetCoordinate(null);
                              }}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-xs hover:border-[var(--atlas-accent)]"
                            >
                              <span className="font-mono text-[10px] text-[var(--atlas-accent)]">
                                {AGENT_META[ls.agent]?.short}
                              </span>
                              <span className="truncate max-w-[200px] text-[var(--atlas-ink)]">
                                {ls.title}
                              </span>
                              <ArrowRight className="w-3 h-3 text-[var(--atlas-ink-muted)]" />
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {(timeline.linked_files.length > 0 || activeConv.artifacts.length > 0) && (
                      <div className="space-y-1.5">
                        <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                          关联文件与产物
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {timeline.linked_files.slice(0, 8).map((f) => (
                            <button
                              key={f.id}
                              type="button"
                              onMouseEnter={(e) =>
                                triggerUniversalPeek(
                                  {
                                    fileId: f.id,
                                    name: f.name,
                                    relPath: f.rel_path,
                                    absPath: f.abs_path,
                                    ext: f.ext,
                                    sizeBytes: f.size_bytes,
                                    mtimeIso: f.mtime_iso,
                                    projectId:
                                      f.project_id || activeConv.project_id,
                                    projectName: activeConv.project_name,
                                    verificationTier: f.verification_tier,
                                    archetype: f.archetype,
                                    deliverableRole: f.deliverable_role,
                                    humanSummary: f.human_summary,
                                    oneLineAbstract: f.one_line_abstract,
                                    extractedTextPreview:
                                      f.extracted_text_preview,
                                    thumbUrl: f.thumb_url,
                                    pageCount: f.page_count,
                                  },
                                  e.currentTarget
                                )
                              }
                              onMouseLeave={() =>
                                scheduleDismissUniversalPeek()
                              }
                              onClick={() =>
                                onOpenAction("default_app", { path: f.abs_path })
                              }
                              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-xs text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
                            >
                              <FileTypeGlyph
                                name={f.name}
                                ext={f.ext}
                                relPath={f.rel_path}
                                size={15}
                              />
                              <span className="truncate max-w-[200px]">
                                {f.name}
                              </span>
                            </button>
                          ))}
                          {activeConv.artifacts.slice(0, 6).map((art, i) => {
                            const isAbsArt = /^[A-Za-z]:[\\/]/.test(art.path);
                            return (
                              <button
                                key={`${art.path}-${i}`}
                                type="button"
                                onMouseEnter={(e) =>
                                  triggerUniversalPeek(
                                    {
                                      name: art.name,
                                      absPath: isAbsArt ? art.path : undefined,
                                      relPath: !isAbsArt ? art.path : undefined,
                                      projectId: activeConv.project_id,
                                      projectName: activeConv.project_name,
                                      humanSummary:
                                        art.summary ||
                                        `${activeConv.title} 会话产物`,
                                    },
                                    e.currentTarget
                                  )
                                }
                                onMouseLeave={() =>
                                  scheduleDismissUniversalPeek()
                                }
                                onClick={() =>
                                  onOpenAction("default_app", { path: art.path })
                                }
                                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-dashed border-[var(--atlas-accent)]/50 bg-[var(--atlas-accent-soft)]/30 text-xs text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] transition-colors"
                              >
                                <FileTypeGlyph
                                  name={art.name}
                                  relPath={art.path}
                                  size={15}
                                />
                                <span className="truncate max-w-[180px]">
                                  {art.name}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
