import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "motion/react";
import { atlasApi } from "../lib/api";
import {
  Archive,
  ArrowRightFromLine,
  ArrowUpRight,
  BookMarked,
  CheckCircle2,
  Clock,
  Copy,
  ExternalLink,
  Flame,
  FolderGit2,
  FolderOpen,
  GitBranch,
  Info,
  Layers,
  Loader2,
  MessageSquare,
  Pin,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  ApertureReticleIcon,
  CornerTicks,
  IconActionBtn,
  RelicBeaconIcon,
  RelicHourglassIcon,
  RelicPinIcon,
  SignalCassetteIcon,
  TiltCard,
  UsageHelpPopover,
} from "./TactileUI";
import type {
  AnchorHit,
  ArchiveGuideCategory,
  ArchiveGuideRecord,
  FileRecord,
  GraphResponse,
  OverviewResponse,
  ProjectActionType,
  ProjectSummary,
  WorkspaceGroupsConfig,
} from "../types/atlas";
import type {
  GraphClue,
  GraphFilterMode,
  ListGridViewMode,
  ThemeMode,
  ViewTab,
} from "../types/ui";
import {
  AGENT_META,
  ANCHOR_KIND_META,
  cleanPreviewText,
  copyToClipboard,
  describeResurfaceReason,
  formatBytes,
  formatDateTime,
  formatDateWithRelative,
  formatNumber,
  formatRelativeTime,
  isIsoRecentDays,
  resolveFileThumbUrl,
} from "../lib/format";
import { AtlasMarkdown } from "./AtlasMarkdown";
import {
  EmptyGeometry,
  GeometricSkeleton,
  ProjectGlyph,
  resolveProjectVisualStatus,
  Sparkline30d,
} from "./Glyphs";
import { ConstellationGraph } from "./ConstellationGraph";
import { registerUiStateProvider } from "../lib/navHistory";
import {
  handleAltClickStructure,
  prefetchProjectStructure,
  summonProjectSpotlightLateral,
  useActiveSpotlightProjectId,
} from "./ProjectStructurePopover";
import {
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  UniversalViewModeToggle,
  usePersistedViewMode,
} from "./FileIconGrid";

interface OverviewDeckProps {
  isActive?: boolean;
  overview: OverviewResponse | null;
  allProjects: ProjectSummary[];
  graph: GraphResponse | null;
  loading: boolean;
  graphLoading: boolean;
  theme: ThemeMode;
  domain: "research" | "general" | "all";
  onDomainChange: (d: "research" | "general" | "all") => void;
  workspaceGroups?: WorkspaceGroupsConfig;
  activeGroupId?: string;
  onGroupChange?: (groupId: string) => void;
  hasGeneralProjects?: boolean;
  onOpenOnboarding?: () => void;
  graphFilterMode: GraphFilterMode;
  onGraphFilterModeChange: (m: GraphFilterMode) => void;
  selectedProjectId: string | null;
  onSelectProject?: never;
  onOpenProject: (projectId: string) => void;
  onOpenClue?: (clue: GraphClue) => void;
  onProjectAction: (projectId: string, action: ProjectActionType, snoozeDays?: number) => Promise<void>;
  onJumpSession: (sessionId: string, coordinate?: number | null, anchorId?: string | null) => void;
  onSwitchView: (tab: ViewTab) => void;
}

type ProjectSummaryEnriched = ProjectSummary & {
  recent_count_7d?: number | null;
  hero_mtime_iso?: string | null;
  hero_updated_at?: string | null;
  hero_date_ymd?: string | null;
  hero_days_ago?: number | null;
  hero_is_verified?: boolean | null;
  hero_is_pinned?: boolean | null;
  hero_entry_title?: string | null;
  representative_title?: string | null;
  representative_mtime_iso?: string | null;
};

function cleanRepresentativeOutcomeLabel(
  rawLabel: string | null | undefined,
  fallbackName: string | null | undefined,
  projectName: string
): string {
  const pick = (rawLabel ?? "").trim() || (fallbackName ?? "").trim();
  if (!pick) return "";

  let text = pick
    .replace(/^file:\/\/\/?/i, "")
    .replace(/[\r\n]+/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim();

  // Strip Windows drive paths, UNC paths, or noisy multi-segment raw file paths
  const looksLikeRawPath =
    /^[A-Za-z]:[\\/]/.test(text) ||
    text.startsWith("\\\\") ||
    /^[^\s/\\]+(?:[\\/][^\s/\\]+){2,}$/.test(text) ||
    /^[^\s/\\]+[\\/][^\s/\\]+\.[A-Za-z0-9]{1,6}$/.test(text);

  if (looksLikeRawPath) {
    const segs = text.replace(/\\/g, "/").split("/").filter(Boolean);
    text = segs[segs.length - 1] ?? text;
  } else {
    // Also strip embedded raw Windows drive or deep relative path tokens inside prose
    text = text
      .replace(/[A-Za-z]:[\\/][^\s,，;；)）]+/g, (m) => {
        const segs = m.replace(/\\/g, "/").split("/").filter(Boolean);
        return segs[segs.length - 1] ?? "";
      })
      .replace(/(?:^|\s)[^\s/\\]+(?:[\\/][^\s/\\]+){2,}/g, (m) => {
        const leadSpace = /^\s/.test(m) ? " " : "";
        const segs = m.trim().replace(/\\/g, "/").split("/").filter(Boolean);
        return `${leadSpace}${segs[segs.length - 1] ?? ""}`;
      })
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  return cleanPreviewText(text, projectName) || text;
}

function formatAnchorCoordLabel(anchor: AnchorHit): { label: string; value: number | null } {
  if (anchor.source_coord && Number.isFinite(anchor.source_coord.value)) {
    const kind = anchor.source_coord.kind;
    const prefix =
      kind === "rollout_ordinal" ? "ord " : kind === "jsonl_line" ? "L" : "#";
    return {
      label: `${prefix}${anchor.source_coord.value}`,
      value: anchor.source_coord.value,
    };
  }
  if (anchor.step_index !== null && anchor.step_index !== undefined) {
    return { label: `#${anchor.step_index}`, value: anchor.step_index };
  }
  if (anchor.rollout_ordinal !== null && anchor.rollout_ordinal !== undefined) {
    return { label: `ord ${anchor.rollout_ordinal}`, value: anchor.rollout_ordinal };
  }
  return { label: "", value: null };
}

export function OverviewDeck({
  isActive = true,
  overview,
  allProjects,
  graph,
  loading,
  graphLoading,
  theme,
  domain,
  onDomainChange,
  workspaceGroups,
  activeGroupId = "all",
  onGroupChange,
  hasGeneralProjects = false,
  onOpenOnboarding,
  graphFilterMode,
  onGraphFilterModeChange,
  selectedProjectId,
  onOpenProject,
  onOpenClue,
  onProjectAction,
  onJumpSession,
  onSwitchView,
}: OverviewDeckProps) {
  const [showAllProjects, setShowAllProjects] = useState(false);
  const [showDiagnostics, setShowDiagnostics] = useState(false);

  const activeGroup = useMemo(
    () =>
      workspaceGroups?.mode === "grouped" && activeGroupId !== "all"
        ? workspaceGroups.groups.find((g) => g.id === activeGroupId) ?? null
        : null,
    [workspaceGroups, activeGroupId]
  );
  const isResearchScope = activeGroup
    ? activeGroup.domain === "research"
    : domain === "research";
  const unitNoun = isResearchScope ? "课题" : "项目";
  const [projectViewMode, setProjectViewMode] = usePersistedViewMode(
    "atlas_view_mode_overview",
    "list"
  );
  const activeSpotlightId = useActiveSpotlightProjectId();
  const [busyActionKey, setBusyActionKey] = useState<string | null>(null);
  const [optimisticPins, setOptimisticPins] = useState<Record<string, boolean>>({});
  const [optimisticShelved, setOptimisticShelved] = useState<Record<string, boolean>>({});
  const [optimisticHiddenResurf, setOptimisticHiddenResurf] = useState<Record<string, boolean>>({});
  const [hourglassFlips, setHourglassFlips] = useState<Record<string, number>>({});
  const [beaconPulses, setBeaconPulses] = useState<Record<string, number>>({});
  const hoverPrefetchTimerRef = useRef<number | null>(null);

  // Reusable usage guides & session archive docs state
  const [guides, setGuides] = useState<ArchiveGuideRecord[]>([]);
  const [activeGuide, setActiveGuide] = useState<ArchiveGuideRecord | null>(null);
  const [loadingGuideId, setLoadingGuideId] = useState<string | null>(null);
  const [syncingGuides, setSyncingGuides] = useState(false);
  const [showRegisterGuide, setShowRegisterGuide] = useState(false);
  const [regPath, setRegPath] = useState("");
  const [regTitle, setRegTitle] = useState("");
  const [regCategory, setRegCategory] = useState<ArchiveGuideCategory>("remote_compute");
  const [regSaving, setRegSaving] = useState(false);
  const [regError, setRegError] = useState<string | null>(null);
  const [copiedGuidePath, setCopiedGuidePath] = useState(false);

  useEffect(() => {
    if (Array.isArray(overview?.archive_guides)) {
      setGuides(overview.archive_guides);
    }
  }, [overview?.archive_guides]);

  const openGuideById = useCallback(async (guideId: string) => {
    setLoadingGuideId(guideId);
    try {
      const res = await atlasApi.getGuides({ include_content: true, limit: 60 });
      setGuides(res.items);
      const found = res.items.find((g) => g.id === guideId || g.slug === guideId) ?? null;
      if (found) setActiveGuide(found);
    } finally {
      setLoadingGuideId(null);
    }
  }, []);

  useEffect(() => {
    const onOpenGuide = (ev: Event) => {
      const detail = (ev as CustomEvent<{ guideId?: string }>).detail;
      if (detail?.guideId) {
        void openGuideById(detail.guideId);
      }
    };
    window.addEventListener("atlas:open-guide", onOpenGuide);
    return () => window.removeEventListener("atlas:open-guide", onOpenGuide);
  }, [openGuideById]);

  useEffect(() => {
    if (!activeGuide) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setActiveGuide(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeGuide]);

  const handleSyncGuides = useCallback(async () => {
    setSyncingGuides(true);
    try {
      await atlasApi.syncGuides();
      const res = await atlasApi.getGuides({ limit: 30 });
      setGuides(res.items);
    } finally {
      setSyncingGuides(false);
    }
  }, []);

  const handleRegisterGuide = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (!regPath.trim()) return;
      setRegSaving(true);
      setRegError(null);
      try {
        await atlasApi.saveGuide({
          file_path: regPath.trim(),
          title: regTitle.trim() || undefined,
          category: regCategory,
        });
        const res = await atlasApi.getGuides({ limit: 30 });
        setGuides(res.items);
        setRegPath("");
        setRegTitle("");
        setShowRegisterGuide(false);
      } catch (err) {
        setRegError(err instanceof Error ? err.message : "登记失败");
      } finally {
        setRegSaving(false);
      }
    },
    [regPath, regTitle, regCategory]
  );

  const handleDeleteGuide = useCallback(async (guideId: string) => {
    await atlasApi.deleteGuide(guideId);
    setGuides((prev) => prev.filter((g) => g.id !== guideId));
    setActiveGuide((cur) => (cur?.id === guideId ? null : cur));
  }, []);

  const overviewSliceRef = useRef({
    showAllProjects,
    showDiagnostics,
    projectViewMode,
  });
  overviewSliceRef.current = {
    showAllProjects,
    showDiagnostics,
    projectViewMode,
  };

  useEffect(() => {
    return registerUiStateProvider("overviewDeck", {
      capture: () => ({ ...overviewSliceRef.current }),
      restore: (saved: {
        showAllProjects?: boolean;
        showDiagnostics?: boolean;
        projectViewMode?: ListGridViewMode;
      }) => {
        if (!saved) return;
        setShowAllProjects(Boolean(saved.showAllProjects));
        setShowDiagnostics(Boolean(saved.showDiagnostics));
        if (saved.projectViewMode === "list" || saved.projectViewMode === "grid") {
          setProjectViewMode(saved.projectViewMode);
        }
      },
    });
  }, [setProjectViewMode]);

  useEffect(() => {
    return () => {
      if (hoverPrefetchTimerRef.current !== null) {
        window.clearTimeout(hoverPrefetchTimerRef.current);
      }
    };
  }, []);

  // Real Attention Telemetry: track >= 1.5s visible resurface card impressions (deduped per session!)
  const sentImpressionsRef = useRef<Set<string>>(new Set());
  const impressionTimersRef = useRef<Map<string, number>>(new Map());
  const resurfCardElsRef = useRef<Map<string, HTMLDivElement>>(new Map());

  const reportAttention = useCallback(
    (
      projectId: string,
      eventType: "impression" | "open" | "resume" | "snooze" | "dismiss",
      extra?: { snooze_days?: number; detail?: string }
    ) => {
      void atlasApi
        .postAttentionEvent({
          project_id: projectId,
          event_type: eventType,
          source: "overview_resurface_rail",
          snooze_days: extra?.snooze_days,
          detail: extra?.detail,
        })
        .catch(() => {
          // Non-blocking telemetry
        });
    },
    []
  );

  const childrenByParent = useMemo(() => {
    const map = new Map<string, ProjectSummary[]>();
    for (const p of allProjects) {
      if (p.parent_id) {
        const list = map.get(p.parent_id) ?? [];
        list.push(p);
        map.set(p.parent_id, list);
      }
    }
    for (const [, list] of map) {
      list.sort((a, b) => (b.ranking?.s_main ?? 0) - (a.ranking?.s_main ?? 0));
    }
    return map;
  }, [allProjects]);

  const canonicalFileById = useMemo(() => {
    const map = new Map<string, FileRecord>();
    for (const f of overview?.recent_canonical_files ?? []) {
      if (f.id) map.set(f.id, f);
    }
    return map;
  }, [overview?.recent_canonical_files]);

  const overviewHeroMap = useMemo(() => {
    const map = new Map<string, ProjectSummaryEnriched>();
    for (const p of overview?.active_radar ?? []) map.set(p.id, p as ProjectSummaryEnriched);
    for (const p of overview?.resurface_orbit ?? []) {
      if (!map.has(p.id)) map.set(p.id, p as ProjectSummaryEnriched);
    }
    return map;
  }, [overview]);

  const radarItems = useMemo(() => {
    const source = showAllProjects
      ? allProjects
          .filter((p) => !p.parent_id && !optimisticShelved[p.id])
          .map((p) => {
            const ep = p as ProjectSummaryEnriched;
            const ov = overviewHeroMap.get(p.id);
            if (!ov) return ep;
            return {
              ...ep,
              hero_visual_url: ep.hero_visual_url || ov.hero_visual_url,
              hero_visual_label: ep.hero_visual_label || ov.hero_visual_label,
              hero_file_id: ep.hero_file_id || ov.hero_file_id,
              hero_mtime_iso: ep.hero_mtime_iso || ov.hero_mtime_iso,
              hero_updated_at: ep.hero_updated_at || ov.hero_updated_at,
              hero_date_ymd: ep.hero_date_ymd || ov.hero_date_ymd,
              hero_days_ago: ep.hero_days_ago ?? ov.hero_days_ago,
              hero_is_verified: ep.hero_is_verified ?? ov.hero_is_verified,
              hero_is_pinned: ep.hero_is_pinned ?? ov.hero_is_pinned,
              hero_entry_title: ep.hero_entry_title || ov.hero_entry_title,
              representative_title: ep.representative_title || ov.representative_title,
              representative_mtime_iso:
                ep.representative_mtime_iso || ov.representative_mtime_iso,
              recent_count_7d: ep.recent_count_7d ?? ov.recent_count_7d,
            };
          })
      : (() => {
          const active = (overview?.active_radar ?? []).filter(
            (p) =>
              !optimisticShelved[p.id] &&
              p.status !== "dormant" &&
              p.status !== "archived"
          );
          const visibleParents = new Set(
            active.filter((p) => !p.parent_id).map((p) => p.id)
          );
          const rootFirst = active.filter(
            (p) => !p.parent_id || !visibleParents.has(p.parent_id)
          );
          const seen = new Set(rootFirst.map((p) => p.id));
          const merged = [...rootFirst];
          if (merged.length < 9) {
            const extraRoots = allProjects
              .filter(
                (p) =>
                  !p.parent_id &&
                  !seen.has(p.id) &&
                  !optimisticShelved[p.id] &&
                  p.status !== "archived" &&
                  p.status !== "dormant"
              )
              .sort((a, b) => (b.ranking?.s_main ?? 0) - (a.ranking?.s_main ?? 0));
            for (const item of extraRoots) {
              if (merged.length >= 9) break;
              merged.push(item);
            }
          }
          return merged.slice(0, 9);
        })();

    const copy = [...source];
    copy.sort((a, b) => {
      if (a.is_pinned !== b.is_pinned) return a.is_pinned ? -1 : 1;
      return (b.ranking?.s_main ?? 0) - (a.ranking?.s_main ?? 0);
    });
    return copy;
  }, [overview, overviewHeroMap, allProjects, showAllProjects, optimisticShelved]);

  const resurfaceItems = useMemo(
    () => (overview?.resurface_orbit ?? []).filter((p) => !optimisticHiddenResurf[p.id]),
    [overview, optimisticHiddenResurf]
  );

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined" || resurfaceItems.length === 0) return;
    const timers = impressionTimersRef.current;
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const pid = (entry.target as HTMLElement).dataset.resurfProjectId;
          if (!pid || sentImpressionsRef.current.has(pid)) continue;
          if (entry.isIntersecting && entry.intersectionRatio >= 0.5) {
            if (!timers.has(pid)) {
              const tid = window.setTimeout(() => {
                timers.delete(pid);
                if (!sentImpressionsRef.current.has(pid)) {
                  sentImpressionsRef.current.add(pid);
                  reportAttention(pid, "impression");
                }
              }, 1500);
              timers.set(pid, tid);
            }
          } else {
            const tid = timers.get(pid);
            if (tid !== undefined) {
              window.clearTimeout(tid);
              timers.delete(pid);
            }
          }
        }
      },
      { threshold: [0.5] }
    );

    for (const p of resurfaceItems) {
      const el = resurfCardElsRef.current.get(p.id);
      if (el) io.observe(el);
    }

    return () => {
      io.disconnect();
      for (const tid of timers.values()) window.clearTimeout(tid);
      timers.clear();
    };
  }, [resurfaceItems, reportAttention]);

  const recentAnchors = overview?.recent_anchors ?? [];
  const totals = overview?.totals;

  const triggerAction = async (
    projectId: string,
    action: ProjectActionType,
    snoozeDays?: number
  ) => {
    const key = `${projectId}:${action}`;
    setBusyActionKey(key);
    if (action === "pin" || action === "unpin") {
      setOptimisticPins((prev) => ({ ...prev, [projectId]: action === "pin" }));
    } else if (action === "shelve") {
      setOptimisticShelved((prev) => ({ ...prev, [projectId]: true }));
    } else if (action === "snooze" || action === "archive" || action === "resume") {
      setOptimisticHiddenResurf((prev) => ({ ...prev, [projectId]: true }));
      if (action === "resume" || action === "snooze") {
        reportAttention(projectId, action, { snooze_days: snoozeDays });
      } else if (action === "archive") {
        reportAttention(projectId, "dismiss", { detail: "archived_from_resurface_rail" });
      }
    }
    try {
      await onProjectAction(projectId, action, snoozeDays);
    } finally {
      setBusyActionKey(null);
      setOptimisticPins((prev) => {
        const next = { ...prev };
        delete next[projectId];
        return next;
      });
      setOptimisticShelved((prev) => {
        const next = { ...prev };
        delete next[projectId];
        return next;
      });
      setOptimisticHiddenResurf((prev) => {
        const next = { ...prev };
        delete next[projectId];
        return next;
      });
    }
  };

  return (
    <div className="atlas-3d-camera-stage space-y-4">
      {/* Voyager Geometric Constellation (Workspace objects lead immediately above the fold!) */}
      <div
        className={`atlas-z-plane ${
          activeSpotlightId ? "atlas-z-receded pointer-events-none" : ""
        }`}
      >
        <ConstellationGraph
          isActive={isActive}
          graph={graph}
          loading={graphLoading}
          theme={theme}
          domain={domain}
          workspaceGroups={workspaceGroups}
          activeGroupId={activeGroupId}
          onGroupChange={onGroupChange}
          filterMode={graphFilterMode}
          onFilterModeChange={onGraphFilterModeChange}
          selectedNodeId={selectedProjectId}
          onSelectProject={onOpenProject}
          onSelectSession={(sid, coord) => onJumpSession(sid, coord)}
          onOpenClue={onOpenClue}
        />
      </div>

      {/* Dual-Track Spatial Workspace: Active Research Workbench (Left 8) + Cross-Project Resonance Rail (Right 4) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* Track 1: Active Research Workbench (Single-Channel Pop-Out + Real Hero Visual Card Faces) */}
        <div className="lg:col-span-8 space-y-3">
          <div className="relative flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Flame className="w-4 h-4 text-[var(--atlas-accent)]" />
              <h2 className="text-sm font-semibold tracking-tight text-[var(--atlas-ink)]">
                正在做的项目
              </h2>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {/* Group Switcher (when grouped mode configured) OR Domain Filter */}
              {workspaceGroups?.mode === "grouped" &&
              workspaceGroups.groups.length > 0 &&
              onGroupChange ? (
                <div
                  role="tablist"
                  aria-label="项目分组切换"
                  className="inline-flex flex-wrap items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[11px]"
                >
                  {workspaceGroups.groups.map((grp) => {
                    const active = activeGroupId === grp.id;
                    return (
                      <button
                        key={grp.id}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => onGroupChange(grp.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full transition-colors ${
                          active
                            ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-semibold shadow-2xs"
                            : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        {grp.color && (
                          <span
                            className="w-1.5 h-1.5 rounded-full shrink-0"
                            style={{ backgroundColor: grp.color }}
                          />
                        )}
                        <span>{grp.name}</span>
                      </button>
                    );
                  })}
                  <span
                    className="h-3 w-px bg-[var(--atlas-border-strong)] mx-0.5"
                    aria-hidden="true"
                  />
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeGroupId === "all"}
                    onClick={() => onGroupChange("all")}
                    className={`px-2.5 py-0.5 rounded-full transition-colors ${
                      activeGroupId === "all"
                        ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-semibold shadow-2xs"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    全部
                  </button>
                </div>
              ) : (
                <div className="inline-flex rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[11px]">
                  <button
                    type="button"
                    onClick={() => onDomainChange("research")}
                    className={`px-2.5 py-0.5 rounded-full transition-colors ${
                      domain === "research"
                        ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    科研主线
                  </button>
                  {hasGeneralProjects && (
                    <button
                      type="button"
                      onClick={() => onDomainChange("general")}
                      className={`px-2.5 py-0.5 rounded-full transition-colors ${
                        domain === "general"
                          ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs"
                          : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                      }`}
                    >
                      通用项目
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onDomainChange("all")}
                    className={`px-2.5 py-0.5 rounded-full transition-colors ${
                      domain === "all"
                        ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    全部领域
                  </button>
                </div>
              )}

              <button
                type="button"
                onClick={() => setShowAllProjects((v) => !v)}
                className="px-2.5 py-1 rounded-full text-xs border border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
              >
                {showAllProjects
                  ? "只看正在做的项目"
                  : `全部项目 (${allProjects.filter((p) => !p.parent_id).length})`}
              </button>

              <UniversalViewModeToggle
                value={projectViewMode}
                onChange={setProjectViewMode}
                listLabel="列表卡片"
                gridLabel="海报图标"
              />

              <IconActionBtn
                icon={<Info className="w-3.5 h-3.5" />}
                label="文件统计"
                active={showDiagnostics}
                onClick={() => setShowDiagnostics((v) => !v)}
                className="!rounded-full"
              />

              <UsageHelpPopover
                items={[
                  "点击项目卡片展开内部文件与结构画布",
                  "点击子项目标签直接查看对应子项目",
                  "Alt + 点击任意项目或文件查看在项目中的位置",
                  "悬停代表成果缩略图即时预览大图与一句话总结",
                ]}
              />
            </div>

            {showDiagnostics && totals && (
              <div className="w-full mt-1 atlas-elevated-panel rounded-[var(--atlas-radius-md)] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs tabular-nums">
                <div className="inline-flex items-center gap-1.5 text-[var(--atlas-ink-secondary)]">
                  <Layers className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                  <span>{formatNumber(totals.projects)} {unitNoun}</span>
                  <span className="text-[var(--atlas-ink-muted)]">
                    ({totals.workspaces} 工作区)
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => onSwitchView("folders")}
                  className="inline-flex items-center gap-1.5 text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)]"
                >
                  <FolderGit2 className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />
                  <span>
                    {formatNumber(totals.active_files)} 文件 · {formatBytes(totals.active_size_bytes)}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onSwitchView("media")}
                  className="inline-flex items-center gap-1.5 text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)]"
                >
                  <ApertureReticleIcon size={14} />
                  <span>
                    {formatNumber(totals.media_assets)} 图 · {formatNumber(totals.ppt_slides)} 页 PPT
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onSwitchView("sessions")}
                  className="inline-flex items-center gap-1.5 text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)]"
                >
                  <SignalCassetteIcon size={14} />
                  <span>
                    {formatNumber(totals.anchors)} 条对话结论 ({formatNumber(totals.conversations)} 场对话)
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onSwitchView("hygiene")}
                  className="inline-flex items-center gap-1.5 text-[var(--atlas-orbit)] hover:underline"
                >
                  <ShieldAlert className="w-3.5 h-3.5" />
                  <span>
                    可清理 {formatBytes(totals.reclaimable_bytes)} ({totals.hygiene_warnings})
                  </span>
                </button>
              </div>
            )}
          </div>

          {loading && radarItems.length === 0 ? (
            <GeometricSkeleton rows={4} />
          ) : radarItems.length === 0 ? (
            <div className="space-y-3">
              <EmptyGeometry
                title="当前没有正在做的项目"
                subtitle={
                  workspaceGroups?.mode === "grouped" && workspaceGroups.groups.length > 0
                    ? "当前分组暂无正在做的项目，可切换其他分组、打开目录初始化向导添加本地项目，或触发增量索引同步。"
                    : "可切换为“全部领域”、打开目录初始化向导添加本地项目，或触发增量索引同步。"
                }
              />
              {onOpenOnboarding && (
                <div className="flex justify-center">
                  <button
                    type="button"
                    onClick={onOpenOnboarding}
                    className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    打开目录初始化向导
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div
              className={
                projectViewMode === "grid"
                  ? "grid grid-cols-1 md:grid-cols-2 gap-3.5"
                  : "space-y-2.5"
              }
            >
              {radarItems.map((proj, index) => {
                const children = childrenByParent.get(proj.id) ?? [];
                const isPinnedEffective = optimisticPins[proj.id] ?? proj.is_pinned;
                const pinBusy =
                  busyActionKey === `${proj.id}:pin` || busyActionKey === `${proj.id}:unpin`;
                const shelveBusy = busyActionKey === `${proj.id}:shelve`;
                const isSpotlighted = activeSpotlightId === proj.id;

                const visual = resolveProjectVisualStatus({
                  status: proj.status,
                  verify_tier: proj.verify_tier,
                });
                const cornerTone =
                  visual.tone === "dormant"
                    ? "orbit"
                    : visual.tone === "verified"
                      ? "verified"
                      : visual.tone === "reference"
                        ? "muted"
                        : "accent";

                const extProj = proj as ProjectSummaryEnriched;
                const heroFileId = proj.hero_file_id || proj.canonical_file_ids?.[0] || null;
                const matchedHeroFile = heroFileId
                  ? canonicalFileById.get(heroFileId) ?? null
                  : null;
                const heroThumbUrl =
                  resolveFileThumbUrl({
                    thumbUrl: proj.hero_visual_url,
                    fileId: heroFileId,
                    name: proj.hero_visual_label,
                    width: 420,
                  }) ||
                  (heroFileId &&
                  !heroFileId.startsWith("syn-") &&
                  (proj.media_count > 0 || proj.slide_count > 0 || proj.doc_count > 0)
                    ? `/api/files/${encodeURIComponent(heroFileId)}/thumb?w=420&v=7`
                    : null);
                // Cap persistent colored pills strictly at <= 1 (Treisman/Wolfe Single-Channel Law!)
                const isFormallyCompleted = proj.status === "completed";

                const activityDateLabel =
                  formatDateWithRelative(proj.last_activity_at, {
                    alwaysIncludeYear: true,
                  }) || formatRelativeTime(proj.last_activity_at);
                const recentCount7d = Math.max(
                  0,
                  Number(extProj.recent_count_7d ?? proj.velocity_7d ?? 0) || 0
                );
                const isRecent7d =
                  recentCount7d > 0 || isIsoRecentDays(proj.last_activity_at, 7);

                const representativeLabel = cleanRepresentativeOutcomeLabel(
                  extProj.hero_entry_title ||
                    extProj.representative_title ||
                    proj.hero_visual_label,
                  matchedHeroFile?.human_summary || matchedHeroFile?.name,
                  proj.name
                );
                const heroMtimeIso =
                  extProj.hero_mtime_iso ||
                  extProj.representative_mtime_iso ||
                  extProj.hero_updated_at ||
                  matchedHeroFile?.mtime_iso ||
                  null;
                const heroDateLabel = formatDateWithRelative(heroMtimeIso, {
                  alwaysIncludeYear: true,
                  dateYmd: extProj.hero_date_ymd,
                  daysAgo: extProj.hero_days_ago,
                });
                const isHeroRecent7d = isIsoRecentDays(
                  heroMtimeIso,
                  7,
                  undefined,
                  extProj.hero_days_ago ?? undefined
                );
                const isHeroPinned = Boolean(extProj.hero_is_pinned);
                const isHeroVerified = Boolean(
                  extProj.hero_is_verified ||
                    matchedHeroFile?.verification_tier === "human_verified" ||
                    matchedHeroFile?.review_state === "verified" ||
                    matchedHeroFile?.review_state === "approved" ||
                    matchedHeroFile?.adoption_state === "submitted" ||
                    matchedHeroFile?.adoption_state === "adopted"
                );

                return (
                  <motion.div
                    key={proj.id}
                    data-project-spotlight-card={proj.id}
                    initial={{ opacity: 0, y: 6 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{
                      delay: Math.min(index * 0.025, 0.16),
                      type: "spring",
                      stiffness: 400,
                      damping: 34,
                    }}
                    className={`atlas-z-plane ${
                      isSpotlighted
                        ? "relative z-[65] atlas-z-foreground"
                        : activeSpotlightId
                          ? "relative atlas-z-receded pointer-events-none"
                          : "relative"
                    }`}
                  >
                    <TiltCard
                      maxTilt={0}
                      selected={selectedProjectId === proj.id || isSpotlighted}
                      onMouseEnter={() => {
                        if (hoverPrefetchTimerRef.current !== null) {
                          window.clearTimeout(hoverPrefetchTimerRef.current);
                        }
                        hoverPrefetchTimerRef.current = window.setTimeout(() => {
                          hoverPrefetchTimerRef.current = null;
                          prefetchProjectStructure(proj.id);
                        }, 125);
                      }}
                      onMouseLeave={() => {
                        if (hoverPrefetchTimerRef.current !== null) {
                          window.clearTimeout(hoverPrefetchTimerRef.current);
                          hoverPrefetchTimerRef.current = null;
                        }
                      }}
                      onClick={(e) => {
                        if (
                          handleAltClickStructure(e, {
                            projectId: proj.id,
                            fallbackTitle: proj.name,
                          })
                        ) {
                          return;
                        }
                        summonProjectSpotlightLateral({
                          projectId: proj.id,
                          anchorElOrRect: e.currentTarget,
                          fallbackTitle: proj.name,
                          clientX: e.clientX,
                          clientY: e.clientY,
                        });
                      }}
                      className={`group p-3.5 cursor-pointer h-full flex flex-col justify-between ${
                        isSpotlighted
                          ? "ring-2 ring-[var(--atlas-accent)] shadow-[0_24px_64px_-12px_rgba(14,165,164,0.48)]"
                          : visual.tone === "verified"
                            ? "border-l-[3px] border-l-emerald-500/80"
                            : visual.tone === "active"
                              ? "border-l-[3px] border-l-[var(--atlas-accent)]/75"
                              : ""
                      }`}
                    >
                      <CornerTicks tone={cornerTone} />
                      {projectViewMode === "grid" ? (
                        <div className="relative z-10 flex flex-col justify-between gap-2.5 h-full">
                          <div className="space-y-2.5">
                            {/* Top Poster Hero Stage (Zero Black Bars!) */}
                            <div
                              onMouseEnter={(e) => {
                                if (!heroFileId && !heroThumbUrl) return;
                                triggerUniversalPeek(
                                  {
                                    fileId: heroFileId,
                                    name: representativeLabel || proj.name,
                                    mtimeIso: heroMtimeIso,
                                    projectId: proj.id,
                                    projectName: proj.short_label || proj.name,
                                    humanSummary:
                                      proj.summary ||
                                      `${proj.name} 代表性主要成果`,
                                    thumbUrl: heroThumbUrl,
                                  },
                                  e.currentTarget
                                );
                              }}
                              onMouseLeave={() => scheduleDismissUniversalPeek()}
                              className="h-[144px] w-full rounded-[9px] bg-[var(--atlas-surface-subtle)]/75 [.dark_&]:bg-[var(--atlas-surface-elevated)]/65 border border-[var(--atlas-border)] flex items-center justify-center p-1.5 overflow-hidden"
                            >
                              {heroThumbUrl ? (
                                <InlineFileThumb
                                  fileId={heroFileId}
                                  thumbUrl={heroThumbUrl}
                                  name={proj.hero_visual_label || proj.name}
                                  projectId={proj.id}
                                  widthPx={320}
                                  heightPx={130}
                                  fitNaturalHeight
                                  showExtBadge={false}
                                  clickableJump={false}
                                  fallbackIcon={
                                    <ProjectGlyph
                                      projectId={proj.id}
                                      projectName={proj.name}
                                      status={proj.status}
                                      ownership={proj.ownership}
                                      verifyTier={proj.verify_tier}
                                      isUmbrella={children.length > 0}
                                      isResurface={visual.tone === "dormant"}
                                      isPinned={isPinnedEffective}
                                      size={46}
                                    />
                                  }
                                  className="!rounded-[7px] shadow-2xs"
                                />
                              ) : (
                                <ProjectGlyph
                                  projectId={proj.id}
                                  projectName={proj.name}
                                  status={proj.status}
                                  ownership={proj.ownership}
                                  verifyTier={proj.verify_tier}
                                  isUmbrella={children.length > 0}
                                  isResurface={visual.tone === "dormant"}
                                  isPinned={isPinnedEffective}
                                  size={46}
                                />
                              )}
                            </div>

                            <div className="min-w-0">
                              <div className="flex items-center gap-2 min-w-0">
                                <h3 className="text-[14px] font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-accent)] transition-colors leading-snug truncate">
                                  {proj.name}
                                </h3>
                                {isFormallyCompleted && (
                                  <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-500/14 text-emerald-700 [.dark_&]:text-emerald-300 border border-emerald-500/30 shrink-0">
                                    阶段定稿
                                  </span>
                                )}
                              </div>

                              {proj.summary && (
                                <p className="mt-1 text-xs text-[var(--atlas-ink-secondary)] line-clamp-2 leading-relaxed">
                                  {cleanPreviewText(proj.summary, proj.name)}
                                </p>
                              )}

                              {representativeLabel && (
                                <div className="mt-1 flex items-center gap-1 min-w-0 text-[10.5px] text-[var(--atlas-ink-muted)]">
                                  <span className="inline-flex items-center gap-1 shrink-0 text-[var(--atlas-ink-secondary)]">
                                    {isHeroPinned ? (
                                      <Pin className="w-2.5 h-2.5 text-[var(--atlas-accent)] shrink-0" />
                                    ) : isHeroVerified ? (
                                      <CheckCircle2 className="w-2.5 h-2.5 text-emerald-600 [.dark_&]:text-emerald-400 shrink-0" />
                                    ) : null}
                                    <span>
                                      {isHeroPinned
                                        ? "置顶成果"
                                        : isHeroVerified
                                          ? "核定成果"
                                          : "代表成果"}
                                      ：
                                    </span>
                                  </span>
                                  <span
                                    className="truncate text-[var(--atlas-ink-secondary)]"
                                    title={representativeLabel}
                                  >
                                    {representativeLabel}
                                  </span>
                                  {heroDateLabel && (
                                    <span
                                      title={
                                        heroMtimeIso
                                          ? `成果更新时间：${formatDateTime(heroMtimeIso)}`
                                          : undefined
                                      }
                                      className={`shrink-0 font-mono text-[10px] tabular-nums whitespace-nowrap ${
                                        isHeroRecent7d
                                          ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                          : "text-[var(--atlas-ink-muted)]"
                                      }`}
                                    >
                                      · {heroDateLabel}
                                    </span>
                                  )}
                                </div>
                              )}

                              {children.length > 0 ? (
                                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                                  {children.slice(0, 4).map((child) => {
                                    const childVisual = resolveProjectVisualStatus({
                                      status: child.status,
                                      verify_tier: child.verify_tier,
                                    });
                                    return (
                                      <button
                                        key={child.id}
                                        type="button"
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          const parentCard = e.currentTarget.closest(
                                            "[data-project-spotlight-card]"
                                          ) as HTMLElement | null;
                                          summonProjectSpotlightLateral({
                                            projectId: child.id,
                                            anchorElOrRect: parentCard ?? e.currentTarget,
                                            fallbackTitle: child.name,
                                            clientX: e.clientX,
                                            clientY: e.clientY,
                                          });
                                        }}
                                        className="atlas-soft-chip inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10.5px] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] transition-colors"
                                      >
                                        <span
                                          className="w-1.5 h-1.5 rounded-full shrink-0"
                                          style={{ backgroundColor: childVisual.colorVar }}
                                        />
                                        <span className="truncate max-w-[140px]">
                                          {child.short_label || child.name}
                                        </span>
                                      </button>
                                    );
                                  })}
                                </div>
                              ) : (
                                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10.5px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                                  <span>{formatNumber(proj.doc_count || 0)} 文档</span>
                                  <span>·</span>
                                  <span>{formatNumber(proj.file_count || 0)} 文件</span>
                                  {(proj.media_count > 0 || proj.slide_count > 0) && (
                                    <>
                                      <span>·</span>
                                      <span>
                                        {proj.media_count > 0
                                          ? `${formatNumber(proj.media_count)} 图`
                                          : `${formatNumber(proj.slide_count)} 页 PPT`}
                                      </span>
                                    </>
                                  )}
                                </div>
                              )}
                            </div>
                          </div>

                          <div className="pt-2 border-t border-[var(--atlas-border)]/65 flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <Sparkline30d
                                values={proj.sparkline_30d}
                                width={44}
                                height={14}
                                color={
                                  proj.verify_tier >= 0.85
                                    ? "var(--atlas-verified)"
                                    : "var(--atlas-accent)"
                                }
                              />
                              <span
                                title={
                                  proj.last_activity_at
                                    ? `最近更新：${formatDateTime(proj.last_activity_at)}${
                                        recentCount7d > 0
                                          ? ` · 近 7 天更新 ${formatNumber(recentCount7d)} 项`
                                          : ""
                                      }`
                                    : undefined
                                }
                                className={`inline-flex items-center gap-1 font-mono text-[10px] truncate tabular-nums ${
                                  isRecent7d
                                    ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                    : "text-[var(--atlas-ink-muted)]"
                                }`}
                              >
                                {isRecent7d ? (
                                  <span
                                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                    aria-hidden="true"
                                  />
                                ) : (
                                  <Clock className="w-2.5 h-2.5 shrink-0" />
                                )}
                                <span className="whitespace-nowrap">{activityDateLabel}</span>
                                {recentCount7d > 0 && (
                                  <span className="whitespace-nowrap opacity-90">
                                    · +{formatNumber(recentCount7d)}
                                  </span>
                                )}
                              </span>
                            </div>

                            <div className="flex items-center gap-1 shrink-0">
                              <IconActionBtn
                                icon={<FolderOpen className="w-3.5 h-3.5" />}
                                label="完整文件清单"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenProject(proj.id);
                                }}
                              />
                              <IconActionBtn
                                icon={
                                  shelveBusy ? (
                                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                  ) : (
                                    <ArrowRightFromLine className="w-3.5 h-3.5" />
                                  )
                                }
                                label="移至右侧旧项目"
                                disabled={shelveBusy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void triggerAction(proj.id, "shelve");
                                }}
                              />
                              <IconActionBtn
                                icon={
                                  pinBusy ? (
                                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                  ) : (
                                    <RelicPinIcon pinned={isPinnedEffective} size={14} />
                                  )
                                }
                                label={isPinnedEffective ? "取消置顶" : `置顶${unitNoun}`}
                                active={isPinnedEffective}
                                disabled={pinBusy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void triggerAction(
                                    proj.id,
                                    isPinnedEffective ? "unpin" : "pin"
                                  );
                                }}
                              />
                            </div>
                          </div>
                        </div>
                      ) : (
                        <div className="relative z-10 flex items-start gap-3.5">
                          {/* Primary Visual Card Face: Real Thesis / Curve / Micrograph Thumbnail (?w=420) */}
                          {heroThumbUrl ? (
                            <div
                              onMouseEnter={(e) => {
                                if (!heroFileId && !heroThumbUrl) return;
                                triggerUniversalPeek(
                                  {
                                    fileId: heroFileId,
                                    name: representativeLabel || proj.name,
                                    mtimeIso: heroMtimeIso,
                                    projectId: proj.id,
                                    projectName: proj.short_label || proj.name,
                                    humanSummary:
                                      proj.summary ||
                                      `${proj.name} 代表性主要成果`,
                                    thumbUrl: heroThumbUrl,
                                  },
                                  e.currentTarget
                                );
                              }}
                              onMouseLeave={() => scheduleDismissUniversalPeek()}
                              className="shrink-0"
                            >
                              <InlineFileThumb
                                fileId={heroFileId}
                                thumbUrl={heroThumbUrl}
                                name={proj.hero_visual_label || proj.name}
                                projectId={proj.id}
                                widthPx={136}
                                heightPx={92}
                                fitNaturalHeight
                                showExtBadge={false}
                                fallbackIcon={
                                  <ProjectGlyph
                                    projectId={proj.id}
                                    projectName={proj.name}
                                    status={proj.status}
                                    ownership={proj.ownership}
                                    verifyTier={proj.verify_tier}
                                    isUmbrella={children.length > 0}
                                    isResurface={visual.tone === "dormant"}
                                    isPinned={isPinnedEffective}
                                    size={40}
                                  />
                                }
                                className="!rounded-[9px] shadow-2xs"
                              />
                            </div>
                          ) : (
                            <ProjectGlyph
                              projectId={proj.id}
                              projectName={proj.name}
                              status={proj.status}
                              ownership={proj.ownership}
                              verifyTier={proj.verify_tier}
                              isUmbrella={children.length > 0}
                              isResurface={visual.tone === "dormant"}
                              isPinned={isPinnedEffective}
                              size={38}
                            />
                          )}

                          <div className="flex-1 min-w-0">
                            <div className="flex items-center gap-2 min-w-0">
                              <h3 className="text-[14.5px] font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-accent)] transition-colors leading-snug truncate">
                                {proj.name}
                              </h3>
                              {isFormallyCompleted && (
                                <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-500/14 text-emerald-700 [.dark_&]:text-emerald-300 border border-emerald-500/30 shrink-0">
                                  阶段定稿
                                </span>
                              )}
                            </div>

                            {proj.summary && (
                              <p className="mt-1 text-xs text-[var(--atlas-ink-secondary)] line-clamp-1">
                                {cleanPreviewText(proj.summary, proj.name)}
                              </p>
                            )}

                            {representativeLabel && (
                              <div className="mt-1 flex items-center gap-1.5 min-w-0 text-[11px] text-[var(--atlas-ink-muted)]">
                                <span className="inline-flex items-center gap-1 shrink-0 text-[var(--atlas-ink-secondary)]">
                                  {isHeroPinned ? (
                                    <Pin className="w-2.5 h-2.5 text-[var(--atlas-accent)] shrink-0" />
                                  ) : isHeroVerified ? (
                                    <CheckCircle2 className="w-2.5 h-2.5 text-emerald-600 [.dark_&]:text-emerald-400 shrink-0" />
                                  ) : null}
                                  <span>
                                    {isHeroPinned
                                      ? "置顶成果"
                                      : isHeroVerified
                                        ? "核定成果"
                                        : "代表成果"}
                                    ：
                                  </span>
                                </span>
                                <span
                                  className="truncate text-[var(--atlas-ink-secondary)]"
                                  title={representativeLabel}
                                >
                                  {representativeLabel}
                                </span>
                                {heroDateLabel && (
                                  <span
                                    title={
                                      heroMtimeIso
                                        ? `成果更新时间：${formatDateTime(heroMtimeIso)}`
                                        : undefined
                                    }
                                    className={`shrink-0 font-mono text-[10px] tabular-nums whitespace-nowrap ${
                                      isHeroRecent7d
                                        ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                        : "text-[var(--atlas-ink-muted)]"
                                    }`}
                                  >
                                    · {heroDateLabel}
                                  </span>
                                )}
                              </div>
                            )}

                            {/* Nested Child Subproject Spatial Entry Chips OR Balanced Quiet Telemetry */}
                            {children.length > 0 ? (
                              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                                {children.map((child) => {
                                  const childVisual = resolveProjectVisualStatus({
                                    status: child.status,
                                    verify_tier: child.verify_tier,
                                  });
                                  return (
                                    <button
                                      key={child.id}
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        const parentCard = e.currentTarget.closest(
                                          "[data-project-spotlight-card]"
                                        ) as HTMLElement | null;
                                        summonProjectSpotlightLateral({
                                          projectId: child.id,
                                          anchorElOrRect: parentCard ?? e.currentTarget,
                                          fallbackTitle: child.name,
                                          clientX: e.clientX,
                                          clientY: e.clientY,
                                        });
                                      }}
                                      className="atlas-soft-chip inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] transition-colors"
                                    >
                                      <span
                                        className="w-1.5 h-1.5 rounded-full shrink-0"
                                        style={{ backgroundColor: childVisual.colorVar }}
                                      />
                                      <span className="truncate max-w-[180px]">
                                        {child.short_label || child.name}
                                      </span>
                                    </button>
                                  );
                                })}
                              </div>
                            ) : (
                              <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                                <span>{formatNumber(proj.doc_count || 0)} 文档</span>
                                <span>·</span>
                                <span>{formatNumber(proj.file_count || 0)} 文件</span>
                                {(proj.media_count > 0 || proj.slide_count > 0) && (
                                  <>
                                    <span>·</span>
                                    <span>
                                      {proj.media_count > 0
                                        ? `${formatNumber(proj.media_count)} 图`
                                        : ""}
                                      {proj.media_count > 0 && proj.slide_count > 0
                                        ? " · "
                                        : ""}
                                      {proj.slide_count > 0
                                        ? `${formatNumber(proj.slide_count)} 页 PPT`
                                        : ""}
                                    </span>
                                  </>
                                )}
                              </div>
                            )}
                          </div>

                          {/* Right Minimal Controls: Drawer Quick-Open + Shelve + Pin + Tufte 30d Sparkline */}
                          <div className="flex flex-col items-end justify-between gap-2 shrink-0 self-stretch">
                            <div className="flex items-center gap-1">
                              <IconActionBtn
                                icon={<FolderOpen className="w-3.5 h-3.5" />}
                                label="完整文件清单"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenProject(proj.id);
                                }}
                              />

                              <IconActionBtn
                                icon={
                                  shelveBusy ? (
                                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                  ) : (
                                    <ArrowRightFromLine className="w-3.5 h-3.5" />
                                  )
                                }
                                label="移至右侧旧项目"
                                disabled={shelveBusy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void triggerAction(proj.id, "shelve");
                                }}
                              />

                              <IconActionBtn
                                icon={
                                  pinBusy ? (
                                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                  ) : (
                                    <RelicPinIcon pinned={isPinnedEffective} size={14} />
                                  )
                                }
                                label={isPinnedEffective ? "取消置顶" : `置顶${unitNoun}`}
                                active={isPinnedEffective}
                                disabled={pinBusy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void triggerAction(
                                    proj.id,
                                    isPinnedEffective ? "unpin" : "pin"
                                  );
                                }}
                              />
                            </div>

                            <div
                              className="flex flex-col items-end gap-0.5"
                              title={
                                proj.last_activity_at
                                  ? `近 30 天推进轨迹 · 最近更新 ${formatDateTime(proj.last_activity_at)}`
                                  : "近 30 天推进轨迹"
                              }
                            >
                              <Sparkline30d
                                values={proj.sparkline_30d}
                                width={64}
                                height={16}
                                color={
                                  proj.verify_tier >= 0.85
                                    ? "var(--atlas-verified)"
                                    : "var(--atlas-accent)"
                                }
                              />
                              <span
                                className={`inline-flex items-center gap-1 font-mono text-[10px] tabular-nums whitespace-nowrap ${
                                  isRecent7d
                                    ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                    : "text-[var(--atlas-ink-muted)]"
                                }`}
                              >
                                {isRecent7d ? (
                                  <span
                                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                    aria-hidden="true"
                                  />
                                ) : (
                                  <Clock className="w-2.5 h-2.5 shrink-0" />
                                )}
                                <span>{activityDateLabel}</span>
                              </span>
                              {recentCount7d > 0 && (
                                <span className="font-mono text-[9.5px] tabular-nums text-emerald-700/90 [.dark_&]:text-emerald-300/90 whitespace-nowrap">
                                  近 7 天 +{formatNumber(recentCount7d)} 项
                                </span>
                              )}
                            </div>
                          </div>
                        </div>
                      )}
                    </TiltCard>
                  </motion.div>
                );
              })}
            </div>
          )}
        </div>

        {/* Track 2: Concrete Cross-Project Resonance Rail (Replaces FSRS % Circles & 4-Line Essays!) */}
        <div className="lg:col-span-4 space-y-5">
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-[var(--atlas-orbit)]" />
              <h2 className="text-sm font-semibold tracking-tight text-[var(--atlas-ink)]">
                可复用的旧项目
              </h2>
            </div>

            {loading && resurfaceItems.length === 0 ? (
              <GeometricSkeleton rows={2} />
            ) : resurfaceItems.length === 0 ? (
              <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-5 text-center text-xs text-[var(--atlas-ink-muted)]">
                当前暂无待复用的旧项目。
              </div>
            ) : (
              <div className="space-y-3">
                {resurfaceItems.map((proj) => {
                  const resEv = proj.resonance_evidence ?? null;
                  const fallbackLine =
                    proj.open_loops[0] ||
                    describeResurfaceReason(proj.ranking, proj.open_loops);
                  const sharedThumb =
                    resolveFileThumbUrl({
                      thumbUrl: resEv?.shared_thumb_url,
                      fileId: resEv?.shared_file_id,
                      name: resEv?.shared_title,
                      width: 360,
                    }) ||
                    resolveFileThumbUrl({
                      thumbUrl: proj.hero_visual_url,
                      fileId: proj.hero_file_id,
                      name: proj.hero_visual_label,
                      width: 360,
                    });

                  const resumeBusy = busyActionKey === `${proj.id}:resume`;
                  const snoozeBusy = busyActionKey === `${proj.id}:snooze`;
                  const archiveBusy = busyActionKey === `${proj.id}:archive`;
                  const isResurfSpotlighted = activeSpotlightId === proj.id;

                  return (
                    <motion.div
                      key={proj.id}
                      data-project-spotlight-card={proj.id}
                      ref={(el) => {
                        if (el) resurfCardElsRef.current.set(proj.id, el);
                        else resurfCardElsRef.current.delete(proj.id);
                      }}
                      data-resurf-project-id={proj.id}
                      initial={{ opacity: 0, x: 8 }}
                      animate={{ opacity: 1, x: 0 }}
                      transition={{ type: "spring", stiffness: 380, damping: 32 }}
                      className={`atlas-z-plane ${
                        isResurfSpotlighted
                          ? "relative z-[65] atlas-z-foreground"
                          : activeSpotlightId
                            ? "relative atlas-z-receded pointer-events-none"
                            : "relative"
                      }`}
                    >
                      <TiltCard
                        tone="amber"
                        maxTilt={0}
                        selected={isResurfSpotlighted}
                        className={`group p-3.5 ${
                          isResurfSpotlighted
                            ? "ring-2 ring-amber-400 shadow-[0_24px_64px_-12px_rgba(245,158,11,0.48)]"
                            : ""
                        }`}
                      >
                        <CornerTicks tone="orbit" />
                        <div
                          onClick={(e) => {
                            reportAttention(proj.id, "open");
                            const cardRoot = e.currentTarget.closest(
                              "[data-project-spotlight-card]"
                            ) as HTMLElement | null;
                            summonProjectSpotlightLateral({
                              projectId: proj.id,
                              anchorElOrRect: cardRoot ?? e.currentTarget,
                              fallbackTitle: proj.name,
                              clientX: e.clientX,
                              clientY: e.clientY,
                            });
                          }}
                          className="relative z-10 cursor-pointer space-y-2.5"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <ProjectGlyph
                                projectId={proj.id}
                                projectName={proj.name}
                                status={proj.status}
                                ownership={proj.ownership}
                                verifyTier={proj.verify_tier}
                                isResurface
                                size={28}
                              />
                              <h3 className="text-sm font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-orbit)] transition-colors truncate">
                                {proj.name}
                              </h3>
                            </div>
                            {resEv?.peer_short_label && (
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/12 text-amber-700 [.dark_&]:text-amber-300 border border-dashed border-amber-500/40 shrink-0">
                                <GitBranch className="w-2.5 h-2.5" />
                                <span>⇢ {resEv.peer_short_label}</span>
                              </span>
                            )}
                          </div>

                          {/* 1-Line Concrete Entity-Level Resonance Card + Shared File Thumbnail (<200ms verification!) */}
                          <div
                            onMouseEnter={(e) => {
                              if (!resEv?.shared_file_id && !sharedThumb) return;
                              triggerUniversalPeek(
                                {
                                  fileId: resEv?.shared_file_id,
                                  name: resEv?.shared_title || proj.name,
                                  projectId: proj.id,
                                  projectName: proj.short_label || proj.name,
                                  humanSummary: resEv?.concise_reason_zh || fallbackLine,
                                  thumbUrl: sharedThumb,
                                },
                                e.currentTarget
                              );
                            }}
                            onMouseLeave={() => scheduleDismissUniversalPeek()}
                            className="rounded-[9px] bg-[var(--atlas-surface-elevated)]/75 border border-[var(--atlas-border)] p-2 flex items-center gap-2.5"
                          >
                            {(sharedThumb || resEv?.shared_file_id) && (
                              <InlineFileThumb
                                fileId={resEv?.shared_file_id || proj.hero_file_id}
                                thumbUrl={sharedThumb}
                                name={resEv?.shared_title || proj.name}
                                projectId={proj.id}
                                widthPx={76}
                                heightPx={52}
                                fitNaturalHeight
                                showExtBadge={false}
                                className="!rounded-[6px] shadow-2xs"
                              />
                            )}
                            <p className="text-[11.5px] leading-snug text-[var(--atlas-ink-secondary)] line-clamp-2 flex-1">
                              {resEv?.concise_reason_zh || fallbackLine}
                            </p>
                          </div>
                        </div>

                        {/* Balanced Bottom Bar: Left Activity/File Telemetry + Right Vector-Icon Secondary Actions */}
                        <div className="relative z-10 mt-2 pt-1.5 border-t border-[var(--atlas-border)]/60 flex items-center justify-between gap-2">
                          {(() => {
                            const resurfDateLabel =
                              formatDateWithRelative(proj.last_activity_at, {
                                alwaysIncludeYear: true,
                              }) || formatRelativeTime(proj.last_activity_at);
                            const resurfRecent = isIsoRecentDays(proj.last_activity_at, 7);
                            return (
                              <span
                                title={
                                  proj.last_activity_at
                                    ? `最近更新：${formatDateTime(proj.last_activity_at)}`
                                    : undefined
                                }
                                className="inline-flex items-center gap-1.5 text-[10px] font-mono text-[var(--atlas-ink-muted)] tabular-nums truncate min-w-0"
                              >
                                <span
                                  className={`inline-flex items-center gap-1 whitespace-nowrap shrink-0 ${
                                    resurfRecent
                                      ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                      : ""
                                  }`}
                                >
                                  {resurfRecent ? (
                                    <span
                                      className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                      aria-hidden="true"
                                    />
                                  ) : (
                                    <Clock className="w-2.5 h-2.5 shrink-0" />
                                  )}
                                  <span>{resurfDateLabel}</span>
                                </span>
                                <span>·</span>
                                <span className="truncate">
                                  {formatNumber(proj.file_count || 0)} 文件
                                </span>
                              </span>
                            );
                          })()}

                          <div className="flex items-center gap-1.5 shrink-0">
                            <IconActionBtn
                              tone="orbit"
                              icon={
                                resumeBusy ? (
                                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                ) : (
                                  <RelicBeaconIcon pulseKey={beaconPulses[proj.id] ?? 0} size={15} />
                                )
                              }
                              label={resumeBusy ? "移入中…" : "移回正在做的项目"}
                              disabled={resumeBusy}
                              onClick={() => {
                                setBeaconPulses((prev) => ({
                                  ...prev,
                                  [proj.id]: (prev[proj.id] ?? 0) + 1,
                                }));
                                void triggerAction(proj.id, "resume");
                              }}
                            />

                            <IconActionBtn
                              icon={
                                snoozeBusy ? (
                                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                ) : (
                                  <RelicHourglassIcon flipCount={hourglassFlips[proj.id] ?? 0} size={14} />
                                )
                              }
                              label="延后 14 天"
                              disabled={snoozeBusy}
                              onClick={() => {
                                setHourglassFlips((prev) => ({
                                  ...prev,
                                  [proj.id]: (prev[proj.id] ?? 0) + 1,
                                }));
                                void triggerAction(proj.id, "snooze", 14);
                              }}
                            />

                            <IconActionBtn
                              icon={
                                archiveBusy ? (
                                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                ) : (
                                  <Archive className="w-3.5 h-3.5" />
                                )
                              }
                              label={`归档${unitNoun}`}
                              disabled={archiveBusy}
                              onClick={() => void triggerAction(proj.id, "archive")}
                            />
                          </div>
                        </div>
                      </TiltCard>
                    </motion.div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Reusable Usage Guides & Session Archives */}
          <div
            className={`atlas-z-plane ${
              activeSpotlightId ? "atlas-z-receded pointer-events-none" : ""
            } atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2.5`}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-ink)]">
                <BookMarked className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />
                用法归档
                {guides.length > 0 && (
                  <span className="font-mono text-[10.5px] font-normal text-[var(--atlas-ink-muted)] tabular-nums">
                    ({guides.length})
                  </span>
                )}
              </span>
              <div className="flex items-center gap-1">
                <IconActionBtn
                  icon={
                    <RefreshCw
                      className={`w-3.5 h-3.5 ${syncingGuides ? "animate-spin" : ""}`}
                    />
                  }
                  label="扫描归档文档"
                  disabled={syncingGuides}
                  onClick={() => void handleSyncGuides()}
                />
                <IconActionBtn
                  icon={<Plus className="w-3.5 h-3.5" />}
                  label="登记已有文档"
                  active={showRegisterGuide}
                  onClick={() => {
                    setRegError(null);
                    setShowRegisterGuide((v) => !v);
                  }}
                />
              </div>
            </div>

            {showRegisterGuide && (
              <form
                onSubmit={(e) => void handleRegisterGuide(e)}
                className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] p-2.5 space-y-2 text-xs"
              >
                <input
                  type="text"
                  value={regPath}
                  onChange={(e) => setRegPath(e.target.value)}
                  placeholder="粘贴已有 .md 文件绝对路径..."
                  className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] font-mono text-[11px] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                />
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={regTitle}
                    onChange={(e) => setRegTitle(e.target.value)}
                    placeholder="标题（留空自动识别）"
                    className="flex-1 min-w-0 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[11px] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                  />
                  <select
                    value={regCategory}
                    onChange={(e) => setRegCategory(e.target.value as ArchiveGuideCategory)}
                    className="px-2 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[11px] text-[var(--atlas-ink)]"
                  >
                    <option value="remote_compute">远程计算</option>
                    <option value="workflow">操作流程</option>
                    <option value="instrument_sop">仪器规程</option>
                    <option value="troubleshooting">排错记录</option>
                    <option value="research_summary">研究总结</option>
                  </select>
                </div>
                {regError && (
                  <div className="text-[11px] text-[var(--atlas-danger)]">{regError}</div>
                )}
                <div className="flex justify-end gap-1.5">
                  <button
                    type="button"
                    onClick={() => setShowRegisterGuide(false)}
                    className="px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-[11px] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={regSaving || !regPath.trim()}
                    className="px-3 py-1 rounded-[var(--atlas-radius-sm)] text-[11px] font-medium bg-[var(--atlas-accent)] text-white disabled:opacity-50"
                  >
                    {regSaving ? "登记中..." : "登记"}
                  </button>
                </div>
              </form>
            )}

            {guides.length === 0 ? (
              <div className="py-2 text-[11.5px] text-[var(--atlas-ink-muted)] leading-relaxed">
                暂无归档文档，在对话中总结远程连接或操作步骤时会自动收录到这里。
              </div>
            ) : (
              <div className="space-y-1.5">
                {guides.slice(0, 6).map((g) => (
                  <button
                    key={g.id}
                    type="button"
                    onClick={() => void openGuideById(g.id)}
                    className="atlas-soft-row w-full text-left p-2.5 rounded-[var(--atlas-radius-sm)] transition-colors"
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="text-[10.5px] font-semibold text-[var(--atlas-verified)]">
                        {g.category_label_zh}
                      </span>
                      <span className="font-mono text-[10px] text-[var(--atlas-ink-muted)] tabular-nums whitespace-nowrap">
                        {loadingGuideId === g.id
                          ? "读取中..."
                          : formatDateWithRelative(g.updated_at, {
                              alwaysIncludeYear: true,
                            }) || formatRelativeTime(g.updated_at)}
                      </span>
                    </div>
                    <div className="mt-0.5 text-xs font-medium text-[var(--atlas-ink)] line-clamp-1">
                      {g.title}
                    </div>
                    {g.summary && (
                      <div className="mt-0.5 text-[11px] text-[var(--atlas-ink-muted)] line-clamp-1">
                        {g.summary}
                      </div>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Pivotal Research Decisions Rail (Preserving exact step_index vs rollout_ordinal!) */}
          {recentAnchors.length > 0 && (
            <div
              className={`atlas-z-plane ${
                activeSpotlightId ? "atlas-z-receded pointer-events-none" : ""
              } atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2`}
            >
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-ink)]">
                  <SignalCassetteIcon size={14} /> 关键对话结论
                </span>
                <button
                  type="button"
                  onClick={() => onSwitchView("sessions")}
                  className="text-[11px] text-[var(--atlas-accent)] hover:underline inline-flex items-center gap-0.5"
                >
                  全部对话 <ArrowUpRight className="w-3 h-3" />
                </button>
              </div>
              <div className="space-y-1.5">
                {recentAnchors.slice(0, 4).map((anchor: AnchorHit) => {
                  const kindMeta = ANCHOR_KIND_META[anchor.anchor_kind] ?? {
                    label: anchor.anchor_kind,
                    colorVar: "var(--atlas-accent)",
                    softVar: "var(--atlas-accent-soft)",
                  };
                  const agentMeta = AGENT_META[anchor.agent] ?? AGENT_META.antigravity;
                  const coordInfo = formatAnchorCoordLabel(anchor);

                  return (
                    <button
                      key={anchor.id}
                      type="button"
                      onClick={() =>
                        onJumpSession(anchor.conversation_id, coordInfo.value, anchor.id)
                      }
                      className="atlas-soft-row w-full text-left p-2.5 rounded-[var(--atlas-radius-sm)] transition-colors"
                    >
                      <div className="flex items-center justify-between gap-1.5">
                        <span
                          className="text-[10.5px] font-semibold"
                          style={{ color: kindMeta.colorVar }}
                        >
                          {kindMeta.label}
                        </span>
                        <span className="font-mono text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
                          {agentMeta.short}
                          {coordInfo.label ? ` · ${coordInfo.label}` : ""}
                        </span>
                      </div>
                      <div className="mt-0.5 text-xs font-medium text-[var(--atlas-ink)] line-clamp-1">
                        {cleanPreviewText(anchor.title || anchor.conversation_title)}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Archived Usage Guide Markdown Reader Modal */}
      {activeGuide && (
        <div
          className="fixed inset-0 z-[80] flex items-center justify-center p-4"
          onClick={() => setActiveGuide(null)}
        >
          <div className="fixed inset-0 bg-slate-950/60 backdrop-blur-sm" />
          <div
            role="dialog"
            aria-modal="true"
            onClick={(e) => e.stopPropagation()}
            style={{ backgroundColor: theme === "dark" ? "#0F1622" : "#FFFFFF" }}
            className="relative z-10 w-full max-w-3xl max-h-[84vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-[0_24px_72px_-12px_rgba(2,6,23,0.48)] flex flex-col overflow-hidden"
          >
            <div
              style={{ backgroundColor: theme === "dark" ? "#131C2B" : "#F8FAFC" }}
              className="shrink-0 px-5 py-3 border-b border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-[11px] font-semibold text-[var(--atlas-verified)] shrink-0">
                    {activeGuide.category_label_zh}
                  </span>
                  <h3 className="text-sm font-semibold text-[var(--atlas-ink)] truncate">
                    {activeGuide.title}
                  </h3>
                </div>
                {activeGuide.file_path && (
                  <div className="mt-0.5 text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                    {activeGuide.file_path}
                  </div>
                )}
              </div>
              <div className="flex items-center gap-1 shrink-0">
                {activeGuide.file_path && (
                  <>
                    <IconActionBtn
                      icon={<Copy className="w-3.5 h-3.5" />}
                      label={copiedGuidePath ? "已复制路径" : "复制路径"}
                      onClick={() => {
                        void copyToClipboard(activeGuide.file_path).then(() => {
                          setCopiedGuidePath(true);
                          window.setTimeout(() => setCopiedGuidePath(false), 1400);
                        });
                      }}
                    />
                    <IconActionBtn
                      icon={<FolderOpen className="w-3.5 h-3.5" />}
                      label="在资源管理器打开"
                      onClick={() => {
                        void atlasApi.openAction({
                          target_kind: "explorer_select",
                          path: activeGuide.file_path,
                        });
                      }}
                    />
                    <IconActionBtn
                      icon={<ExternalLink className="w-3.5 h-3.5" />}
                      label="默认应用打开"
                      onClick={() => {
                        void atlasApi.openAction({
                          target_kind: "default_app",
                          path: activeGuide.file_path,
                        });
                      }}
                    />
                  </>
                )}
                {activeGuide.source_session_id && (
                  <IconActionBtn
                    icon={<MessageSquare className="w-3.5 h-3.5" />}
                    label="查看来源对话"
                    onClick={() => {
                      const sid = activeGuide.source_session_id;
                      const stp = activeGuide.source_step;
                      setActiveGuide(null);
                      if (sid) onJumpSession(sid, stp ?? null, null);
                    }}
                  />
                )}
                <IconActionBtn
                  icon={<Trash2 className="w-3.5 h-3.5" />}
                  label="移除归档标记"
                  onClick={() => void handleDeleteGuide(activeGuide.id)}
                />
                <IconActionBtn
                  icon={<X className="w-4 h-4" />}
                  label="关闭 (Esc)"
                  onClick={() => setActiveGuide(null)}
                />
              </div>
            </div>

            <div className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto px-6 py-4 space-y-3">
              {activeGuide.triggers.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 pb-2 border-b border-[var(--atlas-border)]">
                  {activeGuide.triggers.map((t) => (
                    <span
                      key={t}
                      className="px-2 py-0.5 rounded-full text-[10.5px] font-mono bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-secondary)]"
                    >
                      {t}
                    </span>
                  ))}
                </div>
              )}
              <AtlasMarkdown
                content={activeGuide.content_md || activeGuide.content_preview || activeGuide.summary}
                variant="paper"
                onNavigateSession={(sid) => {
                  setActiveGuide(null);
                  onJumpSession(sid);
                }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
