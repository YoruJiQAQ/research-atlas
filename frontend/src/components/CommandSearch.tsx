import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUpRight,
  ExternalLink,
  GitBranch,
  Info,
  Layers,
  LayoutGrid,
  LayoutList,
  Loader2,
  MapPin,
  Network,
  Search,
  Settings2,
  X,
  Zap,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { resolveFileFormat } from "../lib/fileFormats";
import {
  AGENT_META,
  cleanPreviewText,
  compactDirLabel,
  formatDateTime,
  formatDateWithRelative,
  formatFallbackReason,
  formatHumanSummary,
  formatLatency,
  formatNumber,
  formatRelativeTime,
  groupMultiVersionFileRecords,
  isIsoRecentDays,
  resolveDeliverableRoleBadge,
  resolveFileThumbUrl,
  SEARCH_MODALITY_LABELS,
} from "../lib/format";
import {
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
} from "../lib/navHistory";
import {
  FileTypeGlyph,
  getProjectGeometry,
  ProjectShapeIcon,
} from "./Glyphs";
import {
  ChubbyWhaleIcon,
  IconActionBtn,
  SignalCassetteIcon,
  UsageHelpPopover,
} from "./TactileUI";
import type {
  DeepSeekCitation,
  HealthResponse,
  IndexCoverage,
  SearchHit,
  SearchModality,
  SearchResponse,
} from "../types/atlas";
import type {
  SearchNavigatePayload,
  SearchResultsViewMode,
  SettingsTab,
} from "../types/ui";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  highlightTextWithQuery,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  handleAltClickStructure,
  StructureTriggerButton,
} from "./ProjectStructurePopover";
import { SearchHitNetworkCanvas } from "./SearchHitNetworkCanvas";

const EXAMPLE_QUERIES = [
  "项目总结",
  "架构设计",
  "实验数据",
  "最近修改",
  "会议记录",
];

const LOCKED_DEEPSEEK_MODEL = "deepseek-flash";

type EnrichedSearchHit = SearchHit & {
  entry_id?: string | null;
  entry_title?: string | null;
  collapsed_count?: number | null;
  collapsed_siblings?: Array<{
    file_id?: string | null;
    title?: string | null;
    name?: string | null;
    rel_path?: string | null;
    mtime_iso?: string | null;
  }> | null;
  mtime_iso?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean | null;
};

function resolveHitTemporalAndEntry(hit: SearchHit, clientVersionHits: SearchHit[]) {
  const eh = hit as EnrichedSearchHit;
  const iso =
    (typeof eh.mtime_iso === "string" && eh.mtime_iso.trim()) ||
    (typeof hit.updated_at === "string" && hit.updated_at.trim()) ||
    null;
  const dateLabel =
    formatDateWithRelative(iso, {
      alwaysIncludeYear: true,
      dateYmd: eh.date_ymd,
      daysAgo: eh.days_ago,
    }) || (iso ? formatRelativeTime(iso) : "");
  const isRecent7d = isIsoRecentDays(
    iso,
    7,
    eh.is_recent_7d ?? undefined,
    eh.days_ago ?? undefined
  );
  const entryTitle =
    typeof eh.entry_title === "string" && eh.entry_title.trim().length > 0
      ? cleanPreviewText(eh.entry_title.trim()) || eh.entry_title.trim()
      : null;
  const backendCollapsed = Math.max(0, Number(eh.collapsed_count ?? 0) || 0);
  const collapsedTotal = backendCollapsed + clientVersionHits.length;

  const siblingNames: string[] = [];
  if (Array.isArray(eh.collapsed_siblings)) {
    for (const sib of eh.collapsed_siblings) {
      const nm = (sib?.title || sib?.name || "").trim();
      if (nm) siblingNames.push(nm);
    }
  }
  for (const vh of clientVersionHits) {
    const nm = (vh.title || "").trim();
    if (nm && !siblingNames.includes(nm)) siblingNames.push(nm);
  }
  const collapsedTooltip =
    siblingNames.length > 0
      ? `已折叠同条目或重复副本：${siblingNames.slice(0, 6).join("、")}${
          siblingNames.length > 6 ? ` 等 ${collapsedTotal} 份` : ""
        }`
      : collapsedTotal > 0
        ? `已折叠 ${collapsedTotal} 份同条目或重复副本`
        : undefined;

  return {
    iso,
    dateLabel,
    isRecent7d,
    entryTitle,
    collapsedTotal,
    collapsedTooltip,
  };
}

interface CommandSearchProps {
  health: HealthResponse | null;
  domain: "research" | "general" | "all";
  groupId?: string;
  onNavigate: (payload: SearchNavigatePayload) => void;
  onOpenSettings: (tab?: SettingsTab) => void;
  onOpenFile: (absPath: string, kind: "default_app" | "explorer_select") => void;
}

function getSemanticHitBadge(hit: SearchHit): {
  label: string;
  colorVar: string;
  softVar: string;
} {
  if (hit.entity_kind === "guide") {
    return {
      label: "归档指南",
      colorVar: "var(--atlas-verified)",
      softVar: "var(--atlas-verified-soft)",
    };
  }
  if (hit.entity_kind === "project" || hit.modality === "project") {
    return {
      label: "课题",
      colorVar: "var(--atlas-accent)",
      softVar: "var(--atlas-accent-soft)",
    };
  }
  if (
    hit.entity_kind === "anchor" ||
    hit.entity_kind === "conversation" ||
    hit.modality === "session"
  ) {
    return {
      label: "对话结论",
      colorVar: "var(--atlas-accent)",
      softVar: "var(--atlas-accent-soft)",
    };
  }
  if (hit.entity_kind === "slide" || hit.modality === "slide") {
    return {
      label: "PPT 幻灯片",
      colorVar: "var(--atlas-orbit)",
      softVar: "var(--atlas-orbit-soft)",
    };
  }
  if (hit.entity_kind === "media" || hit.modality === "media") {
    return {
      label: "显微图",
      colorVar: "var(--atlas-verified)",
      softVar: "var(--atlas-verified-soft)",
    };
  }
  if (hit.modality === "data") {
    return {
      label: "实验数据",
      colorVar: "var(--atlas-orbit)",
      softVar: "var(--atlas-orbit-soft)",
    };
  }
  if (hit.modality === "code") {
    return {
      label: "代码",
      colorVar: "var(--atlas-ink-secondary)",
      softVar: "var(--atlas-surface-subtle)",
    };
  }
  return {
    label: "文档",
    colorVar: "var(--atlas-ink-secondary)",
    softVar: "var(--atlas-surface-subtle)",
  };
}

function ModalityIcon({ hit }: { hit: SearchHit }) {
  if (hit.entity_kind === "project" || hit.modality === "project") {
    const geo = getProjectGeometry({ id: hit.entity_id, name: hit.title });
    return <ProjectShapeIcon shape={geo.shape} size={18} />;
  }
  if (
    hit.entity_kind === "conversation" ||
    hit.entity_kind === "anchor" ||
    hit.modality === "session"
  ) {
    return <SignalCassetteIcon size={17} />;
  }
  return (
    <FileTypeGlyph
      name={hit.title}
      ext={hit.ext || (hit.entity_kind === "slide" ? ".pptx" : hit.entity_kind === "guide" ? ".md" : undefined)}
      relPath={hit.rel_path}
      size={20}
    />
  );
}

export function CommandSearch({
  health,
  domain,
  groupId,
  onNavigate,
  onOpenSettings,
  onOpenFile,
}: CommandSearchProps) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"local" | "deepseek">("local");
  const [viewMode, setViewModeState] = useState<SearchResultsViewMode>(() => {
    if (typeof window === "undefined") return "canvas";
    try {
      const saved = window.localStorage.getItem("atlas_view_mode_search");
      if (saved === "canvas" || saved === "grid" || saved === "list") {
        return saved;
      }
    } catch {
      // Ignore
    }
    return "canvas";
  });
  const setViewMode = useCallback((next: SearchResultsViewMode) => {
    setViewModeState(next);
    try {
      window.localStorage.setItem("atlas_view_mode_search", next);
    } catch {
      // Ignore
    }
  }, []);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [modality, setModality] = useState<SearchModality>("all");
  const [isOpen, setIsOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [stage2Loading, setStage2Loading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [deepseekRanKey, setDeepseekRanKey] = useState<string>("");
  const [coverage, setCoverage] = useState<IndexCoverage | null>(null);

  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const searchHistoryRef = useRef({
    query,
    mode,
    viewMode,
    modality,
    isOpen,
    activeIndex,
  });
  searchHistoryRef.current = {
    query,
    mode,
    viewMode,
    modality,
    isOpen,
    activeIndex,
  };

  useEffect(() => {
    return registerUiStateProvider("commandSearch", {
      capture: () => ({ ...searchHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof searchHistoryRef.current>;
        if (typeof snap.query === "string") setQuery(snap.query);
        if (snap.mode === "local" || snap.mode === "deepseek") setMode(snap.mode);
        if (
          snap.viewMode === "canvas" ||
          snap.viewMode === "grid" ||
          snap.viewMode === "split" ||
          snap.viewMode === "list"
        ) {
          setViewMode(snap.viewMode);
        }
        if (typeof snap.modality === "string") {
          setModality(snap.modality as SearchModality);
        }
        if (typeof snap.isOpen === "boolean") setIsOpen(snap.isOpen);
        if (typeof snap.activeIndex === "number") setActiveIndex(snap.activeIndex);
      },
      describeLocation: () =>
        searchHistoryRef.current.isOpen && searchHistoryRef.current.query.trim()
          ? `搜索：${searchHistoryRef.current.query.trim().slice(0, 18)}`
          : null,
    });
  }, [setViewMode]);

  const currentSearchKey = `${query.trim()}|${modality}|${LOCKED_DEEPSEEK_MODEL}`;
  const deepseekPendingExplicitRun =
    mode === "deepseek" &&
    query.trim().length > 0 &&
    deepseekRanKey !== currentSearchKey;

  useEffect(() => {
    if (!isOpen) {
      dismissUniversalPeekImmediate();
      return;
    }
    let cancelled = false;
    atlasApi
      .getIndexCoverage()
      .then((cov) => {
        if (!cancelled) setCoverage(cov);
      })
      .catch(() => {
        // Optional progressive enhancement
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen, health?.last_indexed_at]);

  const runSearch = useCallback(
    async (
      qText: string,
      engineMode: "local" | "deepseek",
      mod: SearchModality
    ) => {
      const trimmed = qText.trim();
      if (!trimmed) {
        abortRef.current?.abort();
        setResult(null);
        setError(null);
        setLoading(false);
        setStage2Loading(false);
        return;
      }

      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;

      setLoading(engineMode === "local");
      setStage2Loading(engineMode === "deepseek");
      setError(null);

      try {
        const data = await atlasApi.search(
          {
            q: trimmed,
            mode: engineMode,
            modality: mod,
            domain: groupId && groupId !== "all" ? "all" : domain,
            group_id: groupId && groupId !== "all" ? groupId : undefined,
            limit: engineMode === "deepseek" ? 28 : 24,
            deepseek_model: engineMode === "deepseek" ? LOCKED_DEEPSEEK_MODEL : undefined,
          },
          ctrl.signal
        );
        if (!ctrl.signal.aborted) {
          setResult(data);
          setActiveIndex(0);
          if (engineMode === "deepseek") {
            setDeepseekRanKey(`${trimmed}|${mod}|${LOCKED_DEEPSEEK_MODEL}`);
          }
        }
      } catch (err) {
        if (ctrl.signal.aborted) return;
        const msg = err instanceof Error ? err.message : "检索服务暂不可用";
        setError(msg);
      } finally {
        if (!ctrl.signal.aborted) {
          setLoading(false);
          setStage2Loading(false);
        }
      }
    },
    [domain, groupId]
  );

  // Typing ALWAYS executes instant local search ONLY (65ms debounce)
  useEffect(() => {
    if (!query.trim()) {
      setResult(null);
      setError(null);
      setLoading(false);
      setStage2Loading(false);
      setDeepseekRanKey("");
      return;
    }
    const timer = window.setTimeout(() => {
      void runSearch(query, "local", modality);
    }, 65);
    return () => window.clearTimeout(timer);
  }, [query, modality, runSearch]);

  // Global Ctrl+K / Cmd+K and '/' shortcut
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setIsOpen(true);
        inputRef.current?.focus();
        inputRef.current?.select();
      } else if (
        e.key === "/" &&
        !isOpen &&
        !(e.target instanceof HTMLInputElement) &&
        !(e.target instanceof HTMLTextAreaElement)
      ) {
        e.preventDefault();
        setIsOpen(true);
        inputRef.current?.focus();
      } else if (e.key === "Escape" && isOpen) {
        if (document.querySelector("[data-project-structure-popover='true']")) {
          return;
        }
        setIsOpen(false);
        inputRef.current?.blur();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen]);

  // Click outside closes popover (ignores portaled UniversalFilePeek & ProjectStructurePopover!)
  useEffect(() => {
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target) return;
      if (target.closest("[data-universal-file-peek='true']")) return;
      if (target.closest("[data-project-structure-popover='true']")) return;
      if (containerRef.current && !containerRef.current.contains(target)) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    const onFolderJumpClose = () => setIsOpen(false);
    window.addEventListener("atlas:jump-to-folder", onFolderJumpClose);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("atlas:jump-to-folder", onFolderJumpClose);
    };
  }, []);

  const hits = result?.hits ?? [];

  // R32 Universal Multi-Version Document Deck Grouper in Search Icon Grid & List Views:
  // Preserves search relevance order of the top hit while stacking version siblings (1/N .. N/N).
  const displayHitEntries = useMemo(() => {
    if (hits.length <= 1) {
      return hits.map((hit) => ({ hit, versionHits: [] as SearchHit[] }));
    }
    const fileCandidates = hits
      .map((hit, origIdx) => {
        const fid =
          hit.file_id ??
          (hit.entity_kind === "file" ? hit.entity_id.split(":")[0] : null);
        if (hit.entity_kind !== "file" || !fid) return null;
        return {
          id: `${fid}::${hit.doc_id}`,
          name: hit.title,
          ext: hit.ext,
          rel_path: hit.rel_path,
          is_canonical: hit.is_primary_target || hit.is_canonical,
          verify_weight: Math.round((hit.score ?? 0) * 1000) - origIdx,
          mtime_iso: (hit as EnrichedSearchHit).mtime_iso || hit.updated_at,
          adoption_state: hit.adoption_state,
          deliverable_role: hit.deliverable_role,
          _hit: hit,
          _origIdx: origIdx,
        };
      })
      .filter((x): x is NonNullable<typeof x> => x !== null);

    if (fileCandidates.length <= 1) {
      return hits.map((hit) => ({ hit, versionHits: [] as SearchHit[] }));
    }

    const grouped = groupMultiVersionFileRecords(fileCandidates, {
      preserveFirstAppearOrder: true,
    });
    const canonicalByDocId = new Map<
      number,
      { primary: SearchHit; siblings: SearchHit[]; firstIdx: number }
    >();
    const absorbedDocIds = new Set<number>();

    for (const grp of grouped) {
      if (grp.history.length === 0) continue;
      const allInGrp = [grp.canonical, ...grp.history.map((h) => h.file)];
      // Keep the highest search-ranked hit in the family as the lead face!
      allInGrp.sort((a, b) => a._origIdx - b._origIdx);
      const lead = allInGrp[0];
      const siblings = allInGrp.slice(1).map((x) => x._hit);
      for (const sib of allInGrp.slice(1)) {
        absorbedDocIds.add(sib._hit.doc_id);
      }
      canonicalByDocId.set(lead._hit.doc_id, {
        primary: lead._hit,
        siblings,
        firstIdx: lead._origIdx,
      });
    }

    const out: Array<{ hit: SearchHit; versionHits: SearchHit[] }> = [];
    for (const hit of hits) {
      if (absorbedDocIds.has(hit.doc_id)) continue;
      const fam = canonicalByDocId.get(hit.doc_id);
      out.push({
        hit: fam ? fam.primary : hit,
        versionHits: fam ? fam.siblings : [],
      });
    }
    return out;
  }, [hits]);

  const handleSelectHit = useCallback(
    (hit: SearchHit) => {
      pushAtlasHistorySnapshot(
        query.trim() ? `搜索：${query.trim().slice(0, 18)}` : "全局搜索"
      );
      dismissUniversalPeekImmediate();
      setIsOpen(false);
      inputRef.current?.blur();
      onNavigate({
        entityKind: hit.entity_kind,
        entityId: hit.entity_id,
        projectId: hit.project_id,
        fileId: hit.file_id ?? (hit.entity_kind === "file" ? hit.entity_id : null),
        slideNo: hit.slide_no ?? hit.match_locations?.[0]?.slide_no ?? null,
        conversationId:
          hit.conversation_id ??
          (hit.entity_kind === "conversation" ? hit.entity_id : null),
        coordinate: hit.step_index ?? hit.rollout_ordinal ?? null,
        absPath: hit.abs_path,
        title: hit.title,
        agent: hit.agent ?? null,
        modality: hit.modality,
      });
    },
    [onNavigate, query]
  );

  const handleSelectProjectFromCanvas = useCallback(
    (projectId: string, projectName?: string | null) => {
      pushAtlasHistorySnapshot(
        query.trim() ? `搜索：${query.trim().slice(0, 18)}` : "全局搜索"
      );
      dismissUniversalPeekImmediate();
      setIsOpen(false);
      inputRef.current?.blur();
      onNavigate({
        entityKind: "project",
        entityId: projectId,
        projectId,
        title: projectName ?? projectId,
      });
    },
    [onNavigate, query]
  );

  const triggerCitationPeek = useCallback(
    (citation: DeepSeekCitation, anchorEl: HTMLElement) => {
      const matched = hits.find(
        (h) => h.doc_id === citation.doc_id || h.entity_id === citation.entity_id
      );
      if (matched) {
        if (matched.entity_kind === "project") return;
        const resolvedMediaId =
          matched.entity_kind === "media"
            ? matched.entity_id.split(":")[0]
            : null;
        const resolvedFileId =
          matched.file_id ??
          (matched.entity_kind === "file" || matched.entity_kind === "slide"
            ? matched.entity_id.split(":")[0]
            : null);
        const matchedPage =
          matched.match_locations?.[0]?.page ??
          matched.match_locations?.[0]?.slide_no ??
          matched.slide_no ??
          null;
        const resolvedThumb = resolveFileThumbUrl({
          thumbUrl: matched.thumb_url,
          fileId: resolvedFileId,
          mediaId: resolvedMediaId,
          ext: matched.ext,
          name: matched.title,
          width: 360,
          page: matchedPage,
        });
        triggerUniversalPeek(
          {
            fileId: resolvedFileId,
            mediaId: resolvedMediaId,
            name: matched.title,
            relPath: matched.rel_path,
            absPath: matched.abs_path,
            ext: matched.ext,
            sizeBytes: matched.size_bytes,
            mtimeIso: (matched as EnrichedSearchHit).mtime_iso || matched.updated_at,
            projectId: matched.project_id,
            projectName: matched.project_name,
            verificationTier: matched.verification_tier,
            deliverableRole: matched.deliverable_role,
            roleBadge: matched.role_badge,
            reviewState: matched.review_state,
            adoptionState: matched.adoption_state,
            isCanonical: matched.is_canonical,
            humanSummary: matched.human_summary,
            snippet: matched.snippet,
            thumbUrl: resolvedThumb,
            slideNo: matched.slide_no,
            matchLocations: matched.match_locations,
            activeQuery: query,
          },
          anchorEl
        );
        return;
      }

      if (citation.entity_kind !== "project") {
        const fallbackFileId =
          citation.entity_kind === "file" || citation.entity_kind === "slide"
            ? citation.entity_id.split(":")[0]
            : null;
        const fallbackMediaId =
          citation.entity_kind === "media"
            ? citation.entity_id.split(":")[0]
            : null;
        if (fallbackFileId || fallbackMediaId) {
          triggerUniversalPeek(
            {
              fileId: fallbackFileId,
              mediaId: fallbackMediaId,
              name: citation.title,
              ext: citation.entity_kind === "slide" ? ".pptx" : undefined,
              activeQuery: query,
            },
            anchorEl
          );
        }
      }
    },
    [hits, query]
  );

  const handleCitationClick = useCallback(
    (citation: DeepSeekCitation) => {
      const matched = hits.find(
        (h) => h.doc_id === citation.doc_id || h.entity_id === citation.entity_id
      );
      if (matched) {
        handleSelectHit(matched);
      } else {
        pushAtlasHistorySnapshot(
          query.trim() ? `搜索：${query.trim().slice(0, 18)}` : "全局搜索"
        );
        dismissUniversalPeekImmediate();
        setIsOpen(false);
        inputRef.current?.blur();
        onNavigate({
          entityKind: citation.entity_kind,
          entityId: citation.entity_id,
          title: citation.title,
        });
      }
    },
    [hits, handleSelectHit, onNavigate, query]
  );

  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" && hits.length > 0) {
      e.preventDefault();
      setActiveIndex((prev) => (prev + 1) % hits.length);
    } else if (e.key === "ArrowUp" && hits.length > 0) {
      e.preventDefault();
      setActiveIndex((prev) => (prev - 1 + hits.length) % hits.length);
    } else if (e.key === "Enter") {
      if (mode === "deepseek" && query.trim() && deepseekPendingExplicitRun) {
        e.preventDefault();
        void runSearch(query, "deepseek", modality);
      } else if (hits.length > 0 && hits[activeIndex]) {
        e.preventDefault();
        handleSelectHit(hits[activeIndex]);
      } else if (query.trim()) {
        e.preventDefault();
        void runSearch(query, mode, modality);
      }
    }
  };

  const formattedAnswerLines = useMemo(() => {
    if (!result?.deepseek?.answer_markdown) return [];
    return result.deepseek.answer_markdown
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  }, [result]);

  return (
    <div
      ref={containerRef}
      className="relative z-40 w-full max-w-[1440px] mx-auto px-4 sm:px-6 pt-3"
    >
      {/* Main Organic Search Bar */}
      <div
        className={`relative rounded-[var(--atlas-radius-lg)] border transition-all duration-200 bg-[var(--atlas-surface)] ${
          isOpen
            ? "border-[var(--atlas-accent)] shadow-[0_12px_40px_-14px_rgba(14,165,164,0.25)]"
            : "border-[var(--atlas-border-strong)] shadow-[0_2px_12px_-6px_rgba(15,23,42,0.08)] hover:border-[var(--atlas-accent)]/60"
        }`}
      >
        <div className="flex flex-wrap items-center gap-2 px-3.5 py-2.5">
          <div className="flex items-center gap-2.5 flex-1 min-w-[220px]">
            {loading ? (
              <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)] shrink-0" />
            ) : (
              <Search className="w-4 h-4 text-[var(--atlas-accent)] shrink-0" />
            )}
            <input
              ref={inputRef}
              type="text"
              value={query}
              onFocus={() => setIsOpen(true)}
              onChange={(e) => {
                setQuery(e.target.value);
                if (!isOpen) setIsOpen(true);
              }}
              onKeyDown={handleInputKeyDown}
              placeholder="搜索项目、文档、图表、代码或 AI 对话…"
              className="w-full bg-transparent text-sm text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none"
              aria-label="全局检索"
            />
            {query && (
              <button
                type="button"
                onClick={() => {
                  setQuery("");
                  setResult(null);
                  inputRef.current?.focus();
                }}
                className="p-1 rounded-md text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] transition-colors"
                title="清空搜索"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          {/* Icon-Only Search Engine Switch: Local Lightning vs Chubby Whale (DeepSeek Flash Locked!) */}
          <div
            role="group"
            aria-label="检索引擎模式"
            className="inline-flex items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)]"
          >
            <IconActionBtn
              size="xs"
              tooltipSide="bottom"
              active={mode === "local"}
              icon={<Zap className="w-3.5 h-3.5" />}
              label="本地检索"
              onClick={() => {
                setMode("local");
                setIsOpen(true);
              }}
              className="!rounded-full !border-0 !w-7 !h-7"
            />
            <IconActionBtn
              size="xs"
              tooltipSide="bottom"
              active={mode === "deepseek"}
              badgeDot={deepseekPendingExplicitRun ? "orbit" : null}
              icon={
                <ChubbyWhaleIcon
                  size={17}
                  active={mode === "deepseek"}
                  spouting={stage2Loading}
                />
              }
              label="DeepSeek 快搜"
              onClick={() => {
                setMode("deepseek");
                setIsOpen(true);
                if (query.trim()) {
                  void runSearch(query, "deepseek", modality);
                } else {
                  inputRef.current?.focus();
                }
              }}
              className="!rounded-full !border-0 !w-7 !h-7"
            />
          </div>

          <UsageHelpPopover
            items={[
              "Ctrl + K 聚焦全局搜索 · Esc 收起面板",
              "点击胖鲸鱼图标（或切换后按 Enter）执行 DeepSeek 快搜总结",
              "悬停任意结果即时预览目标页码、行号与大图",
              "Alt + 点击任意结果查看在项目中的位置",
            ]}
          />
        </div>

        {/* Modality Filter Row */}
        <div className="flex items-center justify-between gap-2 px-3.5 py-1.5 border-t border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/55 rounded-b-[var(--atlas-radius-lg)] overflow-x-auto">
          <div className="flex items-center gap-1">
            {SEARCH_MODALITY_LABELS.map((item) => {
              const active = modality === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setModality(item.id);
                    setIsOpen(true);
                  }}
                  className={`relative px-2.5 py-1 rounded-full text-xs whitespace-nowrap transition-colors ${
                    active
                      ? "text-[var(--atlas-ink)] font-medium"
                      : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                  }`}
                >
                  {active && (
                    <motion.span
                      layoutId="search-modality-pill"
                      transition={{ type: "spring", stiffness: 380, damping: 30 }}
                      className="absolute inset-0 rounded-full bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)]"
                    />
                  )}
                  <span className="relative z-10">{item.label}</span>
                </button>
              );
            })}
          </div>

          {!isOpen && (
            <div className="hidden xl:flex items-center gap-1.5 shrink-0">
              <span className="text-[11px] text-[var(--atlas-ink-muted)]">示例:</span>
              {EXAMPLE_QUERIES.slice(0, 3).map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => {
                    setQuery(q);
                    setIsOpen(true);
                    inputRef.current?.focus();
                  }}
                  className="px-2 py-0.5 rounded-full text-[11px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
                >
                  {q}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Expandable Search Result & Cross-Project Spatial Network Overlay */}
      <AnimatePresence>
        {isOpen && (
          <motion.div
            initial={{ opacity: 0, y: -6, scale: 0.992 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -6, scale: 0.992 }}
            transition={{ type: "spring", stiffness: 380, damping: 30 }}
            className="absolute left-4 right-4 sm:left-6 sm:right-6 top-full mt-2 rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] shadow-[0_24px_60px_-20px_rgba(15,23,42,0.34)] overflow-hidden max-h-[84vh] flex flex-col"
          >
            {/* Top Bar: Example Query Chips + 3-Way Spatial Network View Mode Toggle */}
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/70">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-medium text-[var(--atlas-ink-muted)] mr-1">
                  快捷科研查询
                </span>
                {EXAMPLE_QUERIES.map((q) => (
                  <button
                    key={q}
                    type="button"
                    onClick={() => {
                      setQuery(q);
                      inputRef.current?.focus();
                    }}
                    className={`px-2.5 py-1 rounded-full text-xs border transition-colors ${
                      query === q
                        ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                        : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]/60 hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    {q}
                  </button>
                ))}
              </div>

              <div className="relative flex items-center gap-1.5">
                {hits.length > 0 && (
                  <div className="inline-flex items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)]">
                    {(
                      [
                        { id: "canvas", label: "关系网视图", icon: Network },
                        { id: "grid", label: "图标视图", icon: LayoutGrid },
                        { id: "list", label: "列表视图", icon: LayoutList },
                      ] as const
                    ).map((vm) => {
                      const Icon = vm.icon;
                      const active =
                        viewMode === vm.id ||
                        (vm.id === "canvas" && viewMode === "split");
                      return (
                        <IconActionBtn
                          key={vm.id}
                          size="xs"
                          tooltipSide="bottom"
                          active={active}
                          icon={<Icon className="w-3.5 h-3.5" />}
                          label={vm.label}
                          onClick={() => setViewMode(vm.id)}
                          className="!rounded-full !border-0"
                        />
                      );
                    })}
                  </div>
                )}

                {((result && query.trim()) || coverage) && (
                  <IconActionBtn
                    size="xs"
                    tooltipSide="bottom"
                    active={showDiagnostics}
                    icon={<Info className="w-3.5 h-3.5" />}
                    label="检索耗时与覆盖率"
                    onClick={() => setShowDiagnostics((v) => !v)}
                    className="!rounded-full"
                  />
                )}

                <IconActionBtn
                  size="xs"
                  tooltipSide="bottom"
                  icon={<X className="w-3.5 h-3.5" />}
                  label="收起 (Esc)"
                  onClick={() => setIsOpen(false)}
                  className="!rounded-full"
                />

                {/* On-Demand Retrieval Diagnostics Popover (Zero permanent debug strip clutter!) */}
                {showDiagnostics && (
                  <div className="absolute right-0 top-full mt-1.5 z-30 w-72 rounded-[10px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] shadow-xl p-3 space-y-2 text-[11px]">
                    {result && query.trim() && (
                      <div className="space-y-1">
                        <div className="font-semibold text-[var(--atlas-ink)]">
                          检索耗时与召回通道
                        </div>
                        <div className="font-mono text-[10.5px] text-[var(--atlas-ink-secondary)] tabular-nums">
                          本地 {formatLatency(result.stage1_ms)}
                          {result.deepseek?.used && result.stage2_ms !== null
                            ? ` · AI ${formatLatency(result.stage2_ms)}`
                            : ""}
                          {` · ${result.total_hits} 条候选`}
                        </div>
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {(result.channels_used.length > 0
                            ? result.channels_used
                            : ["dual_fts5"]
                          ).map((ch) => (
                            <span
                              key={ch}
                              className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] font-mono text-[10px]"
                            >
                              {ch}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                    {coverage && (
                      <div className="pt-1.5 border-t border-[var(--atlas-border)] font-mono text-[10px] text-[var(--atlas-ink-muted)] space-y-0.5 tabular-nums">
                        <div>
                          PDF 正文提取:{" "}
                          {formatNumber(coverage.pdf?.extracted ?? coverage.pdf_extracted ?? 0)} /{" "}
                          {formatNumber(coverage.pdf?.total ?? coverage.pdf_total ?? 0)}
                        </div>
                        <div>
                          PPT 逐页索引:{" "}
                          {formatNumber(
                            coverage.pptx?.slides_indexed ?? coverage.slides_indexed ?? 0
                          )}{" "}
                          页
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>

            {/* Scrollable Body */}
            <div
              data-atlas-scroll-id="command-search-body"
              className="atlas-thin-scroll overflow-y-auto p-4 space-y-3.5"
            >
              {error && (
                <div className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--atlas-danger)]">
                  检索失败：{error}
                </div>
              )}

              {/* DeepSeek Flash Loading Banner */}
              {stage2Loading && (
                <div className="flex items-center gap-2 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-accent)]/40 bg-[var(--atlas-accent-soft)]/60 px-3.5 py-2 text-xs text-[var(--atlas-ink)]">
                  <ChubbyWhaleIcon size={17} active spouting />
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--atlas-accent)]" />
                  <span>正在综合检索结果…</span>
                </div>
              )}

              {/* DeepSeek Flash Synthesized Answer + Clickable [1]..[n] Citations ABOVE the Network Map! */}
              {result?.deepseek && !stage2Loading && (
                result.deepseek.used ? (
                  <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/30 p-3.5 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <ChubbyWhaleIcon size={17} active />
                        <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                          DeepSeek 快搜综合
                        </span>
                      </div>
                      {result.deepseek.expanded_terms.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1">
                          <span className="text-[10px] text-[var(--atlas-ink-muted)]">
                            扩展词:
                          </span>
                          {result.deepseek.expanded_terms.slice(0, 5).map((term) => (
                            <span
                              key={term}
                              className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]"
                            >
                              {term}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    {formattedAnswerLines.length > 0 && (
                      <div className="space-y-1.5 text-xs leading-relaxed text-[var(--atlas-ink)]">
                        {formattedAnswerLines.map((line, idx) => {
                          const parts = line.split(/(\[\d+\])/g);
                          return (
                            <p key={idx}>
                              {parts.map((seg, sIdx) => {
                                if (/^\[\d+\]$/.test(seg)) {
                                  const numOnly = seg.slice(1, -1);
                                  const matchedCit = result.deepseek?.citations.find(
                                    (c) =>
                                      c.citation_key === seg ||
                                      c.citation_key === numOnly ||
                                      `[${c.citation_key}]` === seg
                                  );
                                  if (matchedCit) {
                                    return (
                                      <button
                                        key={sIdx}
                                        type="button"
                                        onMouseEnter={(e) =>
                                          triggerCitationPeek(
                                            matchedCit,
                                            e.currentTarget
                                          )
                                        }
                                        onMouseLeave={() =>
                                          scheduleDismissUniversalPeek()
                                        }
                                        onClick={() => handleCitationClick(matchedCit)}
                                        className="mx-0.5 inline-flex items-center px-1.5 py-0 rounded font-mono text-[10.5px] font-semibold bg-[var(--atlas-surface)] border border-[var(--atlas-accent)]/50 text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent)] hover:text-white transition-colors"
                                      >
                                        {seg}
                                      </button>
                                    );
                                  }
                                }
                                return <span key={sIdx}>{seg}</span>;
                              })}
                            </p>
                          );
                        })}
                      </div>
                    )}

                    {result.deepseek.citations.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 pt-1.5 border-t border-[var(--atlas-border)]">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">
                          点击引文打开文件:
                        </span>
                        {result.deepseek.citations.map((cit) => {
                          const displayKey = cit.citation_key.startsWith("[")
                            ? cit.citation_key
                            : `[${cit.citation_key}]`;
                          const matchedHit = hits.find(
                            (h) =>
                              h.doc_id === cit.doc_id ||
                              h.entity_id === cit.entity_id
                          );
                          const showFileGlyph =
                            cit.entity_kind !== "project" &&
                            cit.entity_kind !== "conversation" &&
                            cit.entity_kind !== "anchor";
                          return (
                            <button
                              key={`${cit.citation_key}-${cit.doc_id}`}
                              type="button"
                              onMouseEnter={(e) =>
                                triggerCitationPeek(cit, e.currentTarget)
                              }
                              onMouseLeave={() =>
                                scheduleDismissUniversalPeek()
                              }
                              onClick={() => handleCitationClick(cit)}
                              className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] bg-[var(--atlas-surface)] border border-[var(--atlas-accent)]/40 text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent)] hover:text-white transition-colors"
                            >
                              <span className="font-mono font-semibold">
                                {displayKey}
                              </span>
                              {showFileGlyph && (
                                <FileTypeGlyph
                                  name={matchedHit?.title || cit.title}
                                  ext={
                                    matchedHit?.ext ||
                                    (cit.entity_kind === "slide"
                                      ? ".pptx"
                                      : undefined)
                                  }
                                  relPath={matchedHit?.rel_path}
                                  size={13}
                                />
                              )}
                              <span className="max-w-[200px] truncate">
                                {cit.title}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ) : (
                  (() => {
                    const reasonRaw = result.deepseek.fallback_reason || "";
                    const needsApiKeyConfig =
                      (/api_key_not_configured|key_not_configured|no_api_key|missing_key/i.test(
                        reasonRaw
                      ) &&
                        !health?.capabilities?.deepseek_configured) ||
                      /401|auth|invalid_api_key/i.test(reasonRaw);
                    return (
                      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-orbit)]/40 bg-[var(--atlas-orbit-soft)]/50 px-3.5 py-2.5 text-xs">
                        <div className="flex items-center gap-2 text-[var(--atlas-ink)]">
                          <ChubbyWhaleIcon size={16} />
                          <span>{formatFallbackReason(reasonRaw)}</span>
                        </div>
                        {needsApiKeyConfig && (
                          <button
                            type="button"
                            onClick={() => {
                              setIsOpen(false);
                              inputRef.current?.blur();
                              onOpenSettings("deepseek");
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors"
                          >
                            <Settings2 className="w-3.5 h-3.5" />
                            配置 DeepSeek API
                          </button>
                        )}
                      </div>
                    );
                  })()
                )
              )}

              {/* Empty Prompt Guidance */}
              {!query.trim() && (
                <div className="py-5 text-center space-y-1">
                  <p className="text-xs text-[var(--atlas-ink-muted)]">
                    试试输入{" "}
                    <code className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface-subtle)]">
                      项目总结
                    </code>{" "}
                    或{" "}
                    <code className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface-subtle)]">
                      架构设计
                    </code>
                    ，快速定位相关项目文件与对话记录。
                  </p>
                </div>
              )}

              {/* Search-Driven Cross-Project Spatial Causal Canvas */}
              {hits.length > 0 && (viewMode === "split" || viewMode === "canvas") && (
                <SearchHitNetworkCanvas
                  query={query.trim()}
                  hits={hits}
                  network={result?.project_network}
                  expandedHeight={viewMode === "canvas"}
                  onSelectHit={handleSelectHit}
                  onSelectProject={handleSelectProjectFromCanvas}
                />
              )}

              {result && hits.length === 0 && !loading && (
                <div className="py-8 text-center text-xs text-[var(--atlas-ink-muted)]">
                  未找到匹配内容。可切换为“全部”分类或换个关键词试试。
                </div>
              )}

              {/* Search Hit Icon Grid View (`viewMode === "grid"`) */}
              {displayHitEntries.length > 0 && viewMode === "grid" && (
                <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5">
                  {displayHitEntries.map(({ hit, versionHits }, idx) => {
                    const isActive = idx === activeIndex;
                    const resolvedMediaId =
                      hit.entity_kind === "media"
                        ? hit.entity_id.split(":")[0]
                        : null;
                    const resolvedFileId =
                      hit.file_id ??
                      (hit.entity_kind === "file" || hit.entity_kind === "slide"
                        ? hit.entity_id.split(":")[0]
                        : null);
                    const matchedPage =
                      hit.match_locations?.[0]?.page ??
                      hit.match_locations?.[0]?.slide_no ??
                      hit.slide_no ??
                      null;
                    const resolvedThumb = resolveFileThumbUrl({
                      thumbUrl: hit.thumb_url,
                      fileId: resolvedFileId,
                      mediaId: resolvedMediaId,
                      ext: hit.ext,
                      name: hit.title,
                      width: 360,
                      page: matchedPage,
                    });
                    const isFileLikeHit =
                      hit.entity_kind !== "project" &&
                      hit.entity_kind !== "conversation" &&
                      hit.entity_kind !== "anchor" &&
                      hit.modality !== "session";

                    const hitMeta = resolveHitTemporalAndEntry(hit, versionHits);
                    const semanticBadge = getSemanticHitBadge(hit);
                    const agentInfo = hit.agent ? AGENT_META[hit.agent] : null;
                    const humanSummary = formatHumanSummary({
                      humanSummary: hit.human_summary,
                      snippet: hit.snippet,
                      subtitle: hit.subtitle,
                      name: hit.title,
                      ext: hit.ext,
                      relPath: hit.rel_path,
                      verificationTier: hit.verification_tier,
                      deliverableRole: hit.deliverable_role,
                    });
                    const roleBadge = resolveDeliverableRoleBadge({
                      deliverableRole: hit.deliverable_role,
                      roleBadge: hit.role_badge,
                      verificationTier: hit.verification_tier,
                      reviewState: hit.review_state,
                      adoptionState: hit.adoption_state,
                      isCanonical: hit.is_canonical,
                      name: hit.title,
                      relPath: hit.rel_path,
                      humanSummary,
                    });
                    const resolvedFmt = isFileLikeHit
                      ? resolveFileFormat(
                          hit.title,
                          hit.ext || (hit.entity_kind === "slide" ? ".pptx" : undefined),
                          hit.rel_path
                        )
                      : null;
                    const firstLoc = hit.match_locations?.[0] ?? null;

                    return (
                      <div
                        key={`grid-${hit.entity_kind}-${hit.entity_id}-${hit.doc_id}`}
                        role="button"
                        tabIndex={0}
                        onMouseEnter={(e) => {
                          setActiveIndex(idx);
                          if (hit.entity_kind !== "project") {
                            triggerUniversalPeek(
                              {
                                fileId: resolvedFileId,
                                mediaId: resolvedMediaId,
                                name: hit.title,
                                relPath: hit.rel_path,
                                absPath: hit.abs_path,
                                ext: hit.ext,
                                sizeBytes: hit.size_bytes,
                                mtimeIso: hitMeta.iso,
                                projectId: hit.project_id,
                                projectName: hit.project_name,
                                verificationTier: hit.verification_tier,
                                deliverableRole: hit.deliverable_role,
                                roleBadge: hit.role_badge,
                                reviewState: hit.review_state,
                                adoptionState: hit.adoption_state,
                                isCanonical: hit.is_canonical,
                                humanSummary: hit.human_summary,
                                snippet: hit.snippet,
                                thumbUrl: resolvedThumb,
                                slideNo: hit.slide_no,
                                matchLocations: hit.match_locations,
                                activeQuery: query,
                              },
                              e.currentTarget
                            );
                          }
                        }}
                        onMouseLeave={() => scheduleDismissUniversalPeek()}
                        onClick={(e) => {
                          if (
                            handleAltClickStructure(e, {
                              projectId:
                                hit.entity_kind === "project"
                                  ? hit.entity_id
                                  : hit.project_id,
                              targetFileId: resolvedFileId,
                              fallbackTitle: hit.project_name || hit.title,
                            })
                          ) {
                            return;
                          }
                          handleSelectHit(hit);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            handleSelectHit(hit);
                          }
                        }}
                        className={`group/stile relative rounded-[11px] border p-2.5 flex flex-col justify-between gap-2 cursor-pointer select-none transition-all ${
                          hit.is_primary_target || isActive
                            ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/25"
                            : roleBadge.tone === "submitted_final"
                              ? "border-emerald-500/50 bg-[var(--atlas-surface)] hover:border-emerald-500 hover:shadow-md"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] hover:shadow-md"
                        }`}
                      >
                        {isFileLikeHit ? (
                          <div className="relative h-[120px] w-full rounded-[8px] bg-[var(--atlas-surface-subtle)]/70 [.dark_&]:bg-[var(--atlas-surface-elevated)]/65 border border-[var(--atlas-border)]/75 flex items-center justify-center p-1.5 overflow-hidden">
                            <InlineFileThumb
                              fileId={resolvedFileId}
                              mediaId={resolvedMediaId}
                              thumbUrl={resolvedThumb}
                              name={hit.title}
                              ext={
                                hit.ext ||
                                (hit.entity_kind === "slide" ? ".pptx" : undefined)
                              }
                              relPath={hit.rel_path}
                              absPath={hit.abs_path}
                              projectId={hit.project_id}
                              page={matchedPage}
                              clickableJump={false}
                              widthPx={216}
                              heightPx={108}
                              fitNaturalHeight
                              showExtBadge={false}
                              fallbackIcon={
                                <div className="flex flex-col items-center justify-center gap-1.5">
                                  <FileTypeGlyph
                                    name={hit.title}
                                    ext={
                                      hit.ext ||
                                      (hit.entity_kind === "slide" ? ".pptx" : undefined)
                                    }
                                    relPath={hit.rel_path}
                                    size={38}
                                  />
                                  {resolvedFmt && (
                                    <span
                                      style={{ color: resolvedFmt.accentColor }}
                                      className="font-mono text-[9.5px] font-bold tracking-wider"
                                    >
                                      {resolvedFmt.shortTag}
                                    </span>
                                  )}
                                </div>
                              }
                              className="!rounded-[6px] shadow-xs"
                            />

                            {resolvedFmt && (
                              <span
                                style={{
                                  color: resolvedFmt.accentColor,
                                  backgroundColor: "var(--atlas-surface)",
                                }}
                                className="pointer-events-none absolute left-1.5 top-1.5 px-1.5 py-0.2 rounded font-mono text-[8.5px] font-bold border border-[var(--atlas-border)]/80 opacity-92 shadow-2xs"
                              >
                                {resolvedFmt.shortTag}
                              </span>
                            )}

                            {firstLoc && (
                              <span className="pointer-events-none absolute left-1.5 bottom-1.5 inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded font-mono text-[9px] font-semibold bg-amber-500 text-slate-950 shadow-xs">
                                <MapPin className="w-2.5 h-2.5" />
                                {firstLoc.label}
                              </span>
                            )}

                            <div
                              onClick={(e) => e.stopPropagation()}
                              className="absolute top-1.5 right-1.5 flex items-center gap-1 opacity-0 group-hover/stile:opacity-100 transition-opacity"
                            >
                              {(hit.project_id || resolvedFileId) && (
                                <StructureTriggerButton
                                  projectId={hit.project_id}
                                  targetFileId={resolvedFileId}
                                  fallbackTitle={hit.project_name || hit.title}
                                  iconOnly
                                  className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
                                />
                              )}
                              {(hit.abs_path || resolvedFileId || resolvedMediaId) && (
                                <CopyPathButton
                                  absPath={hit.abs_path}
                                  relPath={hit.rel_path}
                                  fileId={resolvedFileId}
                                  mediaId={resolvedMediaId}
                                  fileName={hit.title}
                                  projectId={hit.project_id}
                                  iconOnly
                                  className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
                                />
                              )}
                              {hit.abs_path && (
                                <IconActionBtn
                                  size="xs"
                                  icon={<ExternalLink className="w-3 h-3" />}
                                  label="打开原文件"
                                  onClick={() => onOpenFile(hit.abs_path, "default_app")}
                                  className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
                                />
                              )}
                            </div>
                          </div>
                        ) : (
                          <div className="relative h-[120px] w-full rounded-[8px] bg-[var(--atlas-surface-subtle)]/70 [.dark_&]:bg-[var(--atlas-surface-elevated)]/65 border border-[var(--atlas-border)]/75 flex flex-col items-center justify-center gap-2 p-2">
                            <ModalityIcon hit={hit} />
                            <span
                              className="px-2 py-0.5 rounded-full text-[10px] font-medium"
                              style={{
                                backgroundColor: semanticBadge.softVar,
                                color: semanticBadge.colorVar,
                              }}
                            >
                              {agentInfo
                                ? `${agentInfo.short} · ${semanticBadge.label}`
                                : semanticBadge.label}
                            </span>
                          </div>
                        )}

                        <div className="space-y-1 min-w-0">
                          <div className="flex items-start gap-1.5 min-w-0">
                            {roleBadge.tone === "submitted_final" && (
                              <span
                                className="mt-1 w-2 h-2 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                title="正式提交定稿"
                              />
                            )}
                            <div className="text-xs font-semibold text-[var(--atlas-ink)] group-hover/stile:text-[var(--atlas-accent)] line-clamp-1 break-all">
                              {isFileLikeHit ? hit.title : cleanPreviewText(hit.title)}
                            </div>
                          </div>

                          {hitMeta.entryTitle && (
                            <div
                              title={`所属条目：${hitMeta.entryTitle}`}
                              className="flex items-center gap-1 text-[10px] text-[var(--atlas-ink-secondary)] min-w-0"
                            >
                              <Layers className="w-2.5 h-2.5 text-[var(--atlas-accent)]/80 shrink-0" />
                              <span className="truncate">所属条目：{hitMeta.entryTitle}</span>
                            </div>
                          )}

                          <p className="text-[10.5px] text-[var(--atlas-ink-secondary)] line-clamp-1 leading-snug">
                            {highlightTextWithQuery(humanSummary, query)}
                          </p>

                          <div className="pt-0.5 flex flex-wrap items-center justify-between gap-1 text-[10px] tabular-nums">
                            {hitMeta.dateLabel ? (
                              <span
                                title={
                                  hitMeta.iso
                                    ? `修改时间：${formatDateTime(hitMeta.iso)}`
                                    : undefined
                                }
                                className={`inline-flex items-center gap-1 font-mono whitespace-nowrap ${
                                  hitMeta.isRecent7d
                                    ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                    : "text-[var(--atlas-ink-muted)]"
                                }`}
                              >
                                {hitMeta.isRecent7d && (
                                  <span
                                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                    aria-hidden="true"
                                  />
                                )}
                                <span>{hitMeta.dateLabel}</span>
                              </span>
                            ) : (
                              <span className="text-[var(--atlas-ink-muted)] truncate">
                                {hit.project_name || ""}
                              </span>
                            )}
                            {hit.project_name && hitMeta.dateLabel && (
                              <span className="text-[var(--atlas-accent)]/90 font-medium truncate max-w-[96px]">
                                {hit.project_name}
                              </span>
                            )}
                          </div>

                          {hitMeta.collapsedTotal > 0 && (
                            <div
                              title={hitMeta.collapsedTooltip}
                              className="inline-flex items-center gap-1 text-[10px] text-[var(--atlas-ink-muted)] tabular-nums"
                            >
                              <GitBranch className="w-2.5 h-2.5 shrink-0" />
                              <span className="truncate">
                                已折叠 {hitMeta.collapsedTotal} 份同条目/副本
                              </span>
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Upgraded Visual Hit List (visible in `split` and `list` modes) */}
              {displayHitEntries.length > 0 && (viewMode === "split" || viewMode === "list") && (
                <div className="space-y-1.5">
                  {displayHitEntries.map(({ hit, versionHits }, idx) => {
                    const isActive = idx === activeIndex;
                    const resolvedMediaId =
                      hit.entity_kind === "media"
                        ? hit.entity_id.split(":")[0]
                        : null;
                    const resolvedFileId =
                      hit.file_id ??
                      (hit.entity_kind === "file" || hit.entity_kind === "slide"
                        ? hit.entity_id.split(":")[0]
                        : null);
                    const matchedPage =
                      hit.match_locations?.[0]?.page ??
                      hit.match_locations?.[0]?.slide_no ??
                      hit.slide_no ??
                      null;
                    const resolvedThumb = resolveFileThumbUrl({
                      thumbUrl: hit.thumb_url,
                      fileId: resolvedFileId,
                      mediaId: resolvedMediaId,
                      ext: hit.ext,
                      name: hit.title,
                      width: 360,
                      page: matchedPage,
                    });
                    const isFileLikeHit =
                      hit.entity_kind !== "project" &&
                      hit.entity_kind !== "conversation" &&
                      hit.entity_kind !== "anchor" &&
                      hit.modality !== "session";

                    const agentInfo = hit.agent ? AGENT_META[hit.agent] : null;
                    const semanticBadge = getSemanticHitBadge(hit);
                    const hitMeta = resolveHitTemporalAndEntry(hit, versionHits);

                    const humanSummary = formatHumanSummary({
                      humanSummary: hit.human_summary,
                      snippet: hit.snippet,
                      subtitle: hit.subtitle,
                      name: hit.title,
                      ext: hit.ext,
                      relPath: hit.rel_path,
                      verificationTier: hit.verification_tier,
                      deliverableRole: hit.deliverable_role,
                    });

                    const roleBadge = resolveDeliverableRoleBadge({
                      deliverableRole: hit.deliverable_role,
                      roleBadge: hit.role_badge,
                      verificationTier: hit.verification_tier,
                      reviewState: hit.review_state,
                      adoptionState: hit.adoption_state,
                      isCanonical: hit.is_canonical,
                      name: hit.title,
                      relPath: hit.rel_path,
                      humanSummary,
                    });

                    return (
                      <div
                        key={`${hit.entity_kind}-${hit.entity_id}-${hit.doc_id}`}
                        onMouseEnter={(e) => {
                          setActiveIndex(idx);
                          if (hit.entity_kind !== "project") {
                            triggerUniversalPeek(
                              {
                                fileId: resolvedFileId,
                                mediaId: resolvedMediaId,
                                name: hit.title,
                                relPath: hit.rel_path,
                                absPath: hit.abs_path,
                                ext: hit.ext,
                                sizeBytes: hit.size_bytes,
                                mtimeIso: hitMeta.iso,
                                projectId: hit.project_id,
                                projectName: hit.project_name,
                                verificationTier: hit.verification_tier,
                                deliverableRole: hit.deliverable_role,
                                roleBadge: hit.role_badge,
                                reviewState: hit.review_state,
                                adoptionState: hit.adoption_state,
                                isCanonical: hit.is_canonical,
                                humanSummary: hit.human_summary,
                                snippet: hit.snippet,
                                thumbUrl: resolvedThumb,
                                slideNo: hit.slide_no,
                                matchLocations: hit.match_locations,
                                activeQuery: query,
                              },
                              e.currentTarget
                            );
                          }
                        }}
                        onMouseLeave={() => scheduleDismissUniversalPeek()}
                        onClick={(e) => {
                          if (
                            handleAltClickStructure(e, {
                              projectId:
                                hit.entity_kind === "project"
                                  ? hit.entity_id
                                  : hit.project_id,
                              targetFileId: resolvedFileId,
                              fallbackTitle: hit.project_name || hit.title,
                            })
                          ) {
                            return;
                          }
                          handleSelectHit(hit);
                        }}
                        className={`group flex items-start gap-3 p-2.5 rounded-[var(--atlas-radius-md)] border cursor-pointer transition-all ${
                          hit.is_primary_target
                            ? "border-amber-500/65 bg-amber-500/[0.045] [.dark_&]:bg-amber-400/[0.07]"
                            : isActive
                              ? "border-[var(--atlas-accent)]/60 bg-[var(--atlas-accent-soft)]/30"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-border-strong)]"
                        }`}
                      >
                        {/* Crisp 56×40 Inline Thumbnail or 32-Family FileTypeGlyph */}
                        {isFileLikeHit ? (
                          <InlineFileThumb
                            fileId={resolvedFileId}
                            mediaId={resolvedMediaId}
                            thumbUrl={resolvedThumb}
                            name={hit.title}
                            ext={
                              hit.ext ||
                              (hit.entity_kind === "slide" ? ".pptx" : undefined)
                            }
                            relPath={hit.rel_path}
                            absPath={hit.abs_path}
                            projectId={hit.project_id}
                            page={matchedPage}
                            widthPx={56}
                            heightPx={40}
                          />
                        ) : (
                          <div className="w-[56px] h-[40px] rounded-[7px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] flex items-center justify-center shrink-0">
                            <ModalityIcon hit={hit} />
                          </div>
                        )}

                        <div className="flex-1 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span
                              className={`text-xs font-semibold truncate max-w-[460px] ${
                                roleBadge.tone === "ai_trash" || roleBadge.tone === "env_dep"
                                  ? "text-[var(--atlas-ink-muted)]"
                                  : "text-[var(--atlas-ink)]"
                              }`}
                            >
                              {hit.entity_kind === "file" ||
                              hit.entity_kind === "media" ||
                              hit.entity_kind === "slide"
                                ? hit.title
                                : cleanPreviewText(hit.title)}
                            </span>
                            {roleBadge.tone === "submitted_final" && (
                              <span className="w-2 h-2 rounded-full bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.75)] shrink-0" title="正式提交定稿" />
                            )}
                            {agentInfo && (
                              <span
                                className="px-1.5 py-0.2 rounded text-[10px] font-mono font-medium"
                                style={{
                                  backgroundColor: agentInfo.softVar,
                                  color: agentInfo.colorVar,
                                }}
                              >
                                {agentInfo.short}
                                {hit.source_coord && Number.isFinite(hit.source_coord.value)
                                  ? hit.source_coord.kind === "rollout_ordinal"
                                    ? ` ord ${hit.source_coord.value}`
                                    : ` #${hit.source_coord.value}`
                                  : hit.step_index !== null && hit.step_index !== undefined
                                    ? ` #${hit.step_index}`
                                    : hit.rollout_ordinal !== null &&
                                        hit.rollout_ordinal !== undefined
                                      ? ` ord ${hit.rollout_ordinal}`
                                      : ""}
                              </span>
                            )}
                            {hit.project_name && (
                              <span className="text-[11px] text-[var(--atlas-accent)]/90 font-medium truncate max-w-[200px]">
                                {hit.project_name}
                              </span>
                            )}
                            {hit.entity_kind === "project" && (
                              <span className="text-[10.5px] text-[var(--atlas-ink-muted)]">
                                {semanticBadge.label}
                              </span>
                            )}
                          </div>

                          {/* Vernacular Chinese Human Summary */}
                          <p className="mt-0.5 text-xs text-[var(--atlas-ink-secondary)] line-clamp-1 leading-relaxed">
                            {highlightTextWithQuery(humanSummary, query)}
                          </p>

                          {/* Exact In-Target Match Location Pills + Excerpt */}
                          {hit.match_locations && hit.match_locations.length > 0 && (
                            <div className="mt-1 flex flex-wrap items-center gap-1.5">
                              {hit.match_locations.slice(0, 3).map((loc, lIdx) => (
                                <span
                                  key={`${loc.label}-${lIdx}`}
                                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)]/50 border border-[var(--atlas-accent)]/30 text-[var(--atlas-ink)]"
                                >
                                  <MapPin className="w-2.5 h-2.5 text-[var(--atlas-accent)] shrink-0" />
                                  <strong className="font-mono text-[var(--atlas-accent)]">
                                    {loc.label}
                                  </strong>
                                  {loc.excerpt && (
                                    <span className="truncate max-w-[280px] text-[var(--atlas-ink-secondary)]">
                                      {highlightTextWithQuery(
                                        cleanPreviewText(loc.excerpt),
                                        query,
                                        loc.matched_terms
                                      )}
                                    </span>
                                  )}
                                </span>
                              ))}
                            </div>
                          )}

                          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-[var(--atlas-ink-muted)]">
                            {hitMeta.dateLabel && (
                              <span
                                title={
                                  hitMeta.iso
                                    ? `修改时间：${formatDateTime(hitMeta.iso)}`
                                    : undefined
                                }
                                className={`inline-flex items-center gap-1 font-mono tabular-nums whitespace-nowrap ${
                                  hitMeta.isRecent7d
                                    ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                    : "text-[var(--atlas-ink-muted)]"
                                }`}
                              >
                                {hitMeta.isRecent7d && (
                                  <span
                                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                    aria-hidden="true"
                                  />
                                )}
                                <span>{hitMeta.dateLabel}</span>
                              </span>
                            )}
                            {hitMeta.entryTitle && (
                              <span
                                title={`所属条目：${hitMeta.entryTitle}`}
                                className="inline-flex items-center gap-1 text-[var(--atlas-ink-secondary)] truncate max-w-[260px]"
                              >
                                <Layers className="w-3 h-3 text-[var(--atlas-accent)]/80 shrink-0" />
                                <span className="truncate">所属条目：{hitMeta.entryTitle}</span>
                              </span>
                            )}
                            {hitMeta.collapsedTotal > 0 && (
                              <span
                                title={hitMeta.collapsedTooltip}
                                className="inline-flex items-center gap-1 text-[var(--atlas-ink-muted)] whitespace-nowrap tabular-nums"
                              >
                                <GitBranch className="w-3 h-3 shrink-0" />
                                <span>已折叠 {hitMeta.collapsedTotal} 份同条目/副本</span>
                              </span>
                            )}
                            {hit.rel_path && (
                              <span
                                title={hit.rel_path}
                                className="font-mono truncate max-w-[300px]"
                              >
                                {compactDirLabel(hit.rel_path) || hit.rel_path}
                              </span>
                            )}
                          </div>
                        </div>

                        {/* Quick Inline Actions: Structure + Copy Path + Open/Locate */}
                        <div className="flex items-center gap-1 shrink-0">
                          <StructureTriggerButton
                            projectId={
                              hit.entity_kind === "project"
                                ? hit.entity_id
                                : hit.project_id
                            }
                            targetFileId={resolvedFileId}
                            fallbackTitle={hit.project_name || hit.title}
                          />
                          {(hit.abs_path || resolvedFileId || resolvedMediaId) && (
                            <CopyPathButton
                              absPath={hit.abs_path}
                              relPath={hit.rel_path}
                              fileId={resolvedFileId}
                              mediaId={resolvedMediaId}
                              fileName={hit.title}
                              projectId={hit.project_id}
                              label="复制路径"
                            />
                          )}
                          {hit.abs_path && (
                            <IconActionBtn
                              icon={<ExternalLink className="w-3.5 h-3.5" />}
                              label="打开原文件"
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenFile(hit.abs_path, "default_app");
                              }}
                            />
                          )}
                          <ArrowUpRight className="w-4 h-4 text-[var(--atlas-ink-muted)] group-hover:text-[var(--atlas-accent)]" />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
