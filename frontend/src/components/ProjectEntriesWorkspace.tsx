import React, { memo, useCallback, useEffect, useMemo, useState } from "react";
import {
  Archive,
  ArchiveRestore,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  GitMerge,
  Layers,
  Loader2,
  Pencil,
  Pin,
  Plus,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import {
  AGENT_META,
  cleanPreviewText,
  extractNormalizedExt,
  formatDateTime,
  formatDateWithRelative,
  formatHumanSummary,
  isIsoRecentDays,
  resolveFileThumbUrl,
} from "../lib/format";
import type {
  ActivityTimelineBucket,
  ActivityTimelineItem,
  ProjectEntryFileItem,
  ProjectEntryRecord,
  ProjectEntrySessionItem,
  StructureCardItem,
  StructureRecentActivityItem,
} from "../types/ui";
import { FileTypeGlyph } from "./Glyphs";
import { IconActionBtn } from "./TactileUI";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";

type EntryFilterTab = "all" | "recent" | "pinned" | "archived";

const TIMELINE_BUCKET_ORDER = ["today", "yesterday", "this_week", "this_month", "earlier"] as const;

const TIMELINE_BUCKET_LABELS: Record<string, string> = {
  today: "今天",
  yesterday: "昨天",
  this_week: "本周",
  this_month: "本月",
  earlier: "更早",
};

function pickEntryFileIso(f: {
  mtime_iso?: string | null;
  updated_at?: string | null;
  last_modified_at?: string | null;
  created_at?: string | null;
}): string | null {
  for (const c of [f.mtime_iso, f.updated_at, f.last_modified_at, f.created_at]) {
    if (typeof c === "string" && c.trim().length > 0) return c.trim();
  }
  return null;
}

function resolveQuietSubfolder(explicit?: string | null, relPath?: string | null): string | null {
  const trimmed = (explicit ?? "").trim();
  if (trimmed && trimmed !== "." && trimmed !== "/") return trimmed;
  if (!relPath) return null;
  const segs = relPath.replace(/\\/g, "/").split("/").filter(Boolean);
  if (segs.length <= 1) return null;
  const parent = segs[segs.length - 2]?.trim();
  if (!parent || parent === "." || parent === "..") return null;
  return parent;
}

function entryFileToStructureCard(f: ProjectEntryFileItem): StructureCardItem {
  return {
    file_id: f.file_id || f.id || "",
    name: f.name,
    rel_path: f.rel_path ?? null,
    abs_path: f.abs_path ?? null,
    subfolder_label: f.subfolder_label ?? null,
    ext: f.ext ?? extractNormalizedExt(f.name),
    size_bytes: f.size_bytes ?? null,
    mtime_iso: pickEntryFileIso(f),
    date_ymd: f.date_ymd ?? null,
    days_ago: f.days_ago ?? null,
    is_recent_7d: f.is_recent_7d,
    human_summary: f.human_summary ?? f.summary ?? null,
    thumb_url: f.thumb_url ?? null,
    preview_kind: f.preview_kind ?? null,
    media_id: f.media_id ?? null,
    role_badge: f.role_badge ?? null,
    deliverable_role: f.deliverable_role ?? null,
    verification_tier: f.verification_tier ?? null,
  };
}

function classifyBucketKey(iso?: string | null, daysAgo?: number | null): string {
  if (typeof daysAgo === "number" && Number.isFinite(daysAgo)) {
    if (daysAgo < 1) return "today";
    if (daysAgo < 2) return "yesterday";
    if (daysAgo <= 7) return "this_week";
    if (daysAgo <= 30) return "this_month";
    return "earlier";
  }
  if (!iso) return "earlier";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "earlier";
  const diffDays = (Date.now() - ts) / 86_400_000;
  if (diffDays < 1) return "today";
  if (diffDays < 2) return "yesterday";
  if (diffDays <= 7) return "this_week";
  if (diffDays <= 30) return "this_month";
  return "earlier";
}

function isTimelineBucketObj(
  x: ActivityTimelineBucket | ActivityTimelineItem
): x is ActivityTimelineBucket {
  return Array.isArray((x as ActivityTimelineBucket).items);
}

/* ---------------------------------------------------------------------------
 * 1. Member File Row (shared cleanly across Primary / Versions / Process)
 * --------------------------------------------------------------------------- */
const EntryMemberFileRow = memo(function EntryMemberFileRow({
  file,
  projectId,
  projectName,
  muted,
  onOpenCard,
}: {
  file: ProjectEntryFileItem;
  projectId: string;
  projectName: string;
  muted?: boolean;
  onOpenCard: (card: StructureCardItem, projId: string) => void;
}) {
  const fIso = pickEntryFileIso(file);
  const fDate = formatDateWithRelative(fIso, {
    alwaysIncludeYear: true,
    dateYmd: file.date_ymd,
    daysAgo: file.days_ago,
  });
  const isRecent = isIsoRecentDays(fIso, 7, file.is_recent_7d, file.days_ago);
  const subfolder = resolveQuietSubfolder(file.subfolder_label, file.rel_path);
  const summary = formatHumanSummary({
    humanSummary: file.human_summary ?? file.summary,
    name: file.name,
    ext: file.ext,
    relPath: file.rel_path,
    deliverableRole: file.deliverable_role,
  });
  const fid = file.file_id || file.id || "";
  const fExt = extractNormalizedExt(file.ext || file.name);
  const rawThumb =
    resolveFileThumbUrl({
      thumbUrl: file.thumb_url,
      fileId: fid,
      mediaId: file.media_id,
      ext: file.ext,
      name: file.name,
      width: 360,
    }) ||
    ((fExt === ".html" || fExt === ".htm") && fid
      ? `/api/files/${encodeURIComponent(fid)}/thumb?w=360&v=7`
      : null);
  const thumb =
    (fExt === ".html" || fExt === ".htm") && rawThumb && rawThumb.includes("/thumb")
      ? rawThumb.replace(/([?&])v=\d+/i, "$1v=7")
      : rawThumb;

  return (
    <div
      role="button"
      tabIndex={0}
      onMouseEnter={(e) => {
        if (!fid && !file.rel_path && !file.abs_path) return;
        triggerUniversalPeek(
          {
            fileId: fid || null,
            mediaId: file.media_id ?? null,
            name: file.name,
            relPath: file.rel_path ?? null,
            absPath: file.abs_path ?? null,
            ext: file.ext ?? extractNormalizedExt(file.name),
            sizeBytes: file.size_bytes ?? null,
            mtimeIso: fIso,
            projectId,
            projectName,
            humanSummary: summary,
            thumbUrl: thumb || file.thumb_url || null,
            roleBadge: file.role_badge ?? null,
            deliverableRole: file.deliverable_role ?? null,
          },
          e.currentTarget
        );
      }}
      onMouseLeave={() => scheduleDismissUniversalPeek()}
      onClick={() => {
        dismissUniversalPeekImmediate();
        onOpenCard(entryFileToStructureCard(file), projectId);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          dismissUniversalPeekImmediate();
          onOpenCard(entryFileToStructureCard(file), projectId);
        }
      }}
      className={`group/erow flex items-start gap-2 rounded-[8px] px-2 py-1.5 transition-colors cursor-pointer hover:bg-[var(--atlas-surface-elevated)]/90 ${
        muted ? "opacity-80" : ""
      }`}
    >
      <div className="mt-0.5 shrink-0">
        <FileTypeGlyph
          name={file.name}
          ext={file.ext}
          relPath={file.rel_path}
          size={15}
        />
      </div>

      <div className="min-w-0 flex-1">
        <div className="flex items-center justify-between gap-2 min-w-0">
          <span className="text-[11.5px] font-medium text-[var(--atlas-ink)] group-hover/erow:text-[var(--atlas-accent)] truncate leading-snug">
            {file.name}
          </span>
          <div className="flex items-center gap-1.5 shrink-0">
            {file.relation_tag && (
              <span className="text-[9.5px] text-[var(--atlas-ink-muted)] whitespace-nowrap">
                {file.relation_tag}
              </span>
            )}
            {subfolder && (
              <span
                title={file.rel_path || subfolder}
                className="text-[10px] text-[var(--atlas-ink-muted)] truncate max-w-[100px]"
              >
                {subfolder}
              </span>
            )}
          </div>
        </div>

        <div className="mt-0.5 flex items-center gap-1.5 min-w-0 text-[10px] leading-snug">
          {fDate && (
            <span
              title={fIso ? `修改时间：${formatDateTime(fIso)}` : undefined}
              className={`inline-flex items-center gap-1 font-mono tabular-nums whitespace-nowrap shrink-0 ${
                isRecent
                  ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                  : "text-[var(--atlas-ink-muted)]"
              }`}
            >
              {isRecent && (
                <span
                  className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                  aria-hidden="true"
                />
              )}
              <span>{fDate}</span>
            </span>
          )}
          {summary && (
            <span className="text-[var(--atlas-ink-muted)] truncate">
              {fDate ? `· ${summary}` : summary}
            </span>
          )}
        </div>
      </div>

      <div
        onClick={(e) => e.stopPropagation()}
        className="shrink-0 flex items-center gap-0.5 pt-0.5"
      >
        <CopyPathButton
          absPath={file.abs_path}
          relPath={file.rel_path}
          fileId={fid || null}
          mediaId={file.media_id ?? null}
          fileName={file.name}
          projectId={projectId}
          iconOnly
          className="!w-6 !h-6 !p-0"
        />
      </div>
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 2. Project Entries View (`项目条目` — Human-AI Collaborative Semantic Entries)
 * --------------------------------------------------------------------------- */
export interface ProjectEntriesViewProps {
  projectId: string;
  projectName: string;
  isFull: boolean;
  entries: ProjectEntryRecord[];
  loading: boolean;
  focusedEntryId?: string | null;
  onMutated: () => Promise<void> | void;
  onOpenCard: (card: StructureCardItem, projId: string) => void;
  onJumpSession?: (sessionId: string, coordinate?: number | null, anchorId?: string | null) => void;
}

export const ProjectEntriesView = memo(function ProjectEntriesView({
  projectId,
  projectName,
  isFull,
  entries,
  loading,
  focusedEntryId,
  onMutated,
  onOpenCard,
  onJumpSession,
}: ProjectEntriesViewProps) {
  const [filterTab, setFilterTab] = useState<EntryFilterTab>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [showProcessFiles, setShowProcessFiles] = useState(false);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [expandedVersionsIds, setExpandedVersionsIds] = useState<Set<string>>(() => new Set());
  const [expandedProcessIds, setExpandedProcessIds] = useState<Set<string>>(() => new Set());

  // Human curation states
  const [busyEntryId, setBusyEntryId] = useState<string | null>(null);
  const [editingEntryId, setEditingEntryId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editSummary, setEditSummary] = useState("");
  const [editNote, setEditNote] = useState("");

  // Multi-select Merge state
  const [mergeMode, setMergeMode] = useState(false);
  const [selectedForMerge, setSelectedForMerge] = useState<string[]>([]);
  const [mergeTitle, setMergeTitle] = useState("");
  const [merging, setMerging] = useState(false);

  // New Entry inline state
  const [creatingEntry, setCreatingEntry] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newNote, setNewNote] = useState("");
  const [savingNew, setSavingNew] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setFilterTab("all");
    setSearchQuery("");
    setMergeMode(false);
    setSelectedForMerge([]);
    setMergeTitle("");
    setEditingEntryId(null);
    setCreatingEntry(false);
    setActionError(null);
  }, [projectId]);

  useEffect(() => {
    if (!focusedEntryId) return;
    setFilterTab("all");
    setExpandedIds((prev) => {
      const next = new Set(prev);
      next.add(focusedEntryId);
      return next;
    });
  }, [focusedEntryId]);

  const toggleSet = (setter: React.Dispatch<React.SetStateAction<Set<string>>>, id: string) => {
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const counts = useMemo(() => {
    let active = 0;
    let recent = 0;
    let pinned = 0;
    let archived = 0;
    for (const e of entries) {
      if (e.is_archived) {
        archived += 1;
        continue;
      }
      active += 1;
      if (e.is_pinned) pinned += 1;
      const isRec =
        Boolean(e.is_recent_7d) ||
        (typeof e.days_ago === "number" && e.days_ago <= 14) ||
        isIsoRecentDays(e.latest_mtime_iso, 14) ||
        (e.recent_count_7d ?? 0) > 0;
      if (isRec) recent += 1;
    }
    return { active, recent, pinned, archived };
  }, [entries]);

  const visibleEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return entries.filter((e) => {
      if (filterTab === "archived") {
        if (!e.is_archived) return false;
      } else {
        if (e.is_archived) return false;
        if (filterTab === "pinned" && !e.is_pinned) return false;
        if (filterTab === "recent") {
          const isRec =
            Boolean(e.is_recent_7d) ||
            (typeof e.days_ago === "number" && e.days_ago <= 14) ||
            isIsoRecentDays(e.latest_mtime_iso, 14) ||
            (e.recent_count_7d ?? 0) > 0;
          if (!isRec) return false;
        }
      }
      if (!q) return true;
      const fileNames = [
        ...(e.primary_files ?? []),
        ...(e.versions_and_duplicates ?? []),
        ...(showProcessFiles ? e.process_artifacts ?? [] : []),
      ]
        .map((f) => `${f.name} ${f.subfolder_label ?? ""} ${f.rel_path ?? ""}`)
        .join(" ");
      const hay = `${e.title} ${e.summary ?? ""} ${e.human_note ?? ""} ${
        e.subfolder_label ?? ""
      } ${e.source_project_label ?? ""} ${fileNames}`.toLowerCase();
      return hay.includes(q);
    });
  }, [entries, filterTab, searchQuery, showProcessFiles]);

  const runPatch = useCallback(
    async (
      entryId: string,
      patch: {
        title?: string;
        summary?: string;
        human_note?: string;
        is_pinned?: boolean;
        is_verified?: boolean;
        is_archived?: boolean;
      }
    ) => {
      setBusyEntryId(entryId);
      setActionError(null);
      try {
        await atlasApi.patchProjectEntry(projectId, entryId, {
          ...patch,
          origin: "human",
        });
        await onMutated();
      } catch (err) {
        setActionError(err instanceof Error ? err.message : "保存条目修改失败");
      } finally {
        setBusyEntryId(null);
      }
    },
    [projectId, onMutated]
  );

  const handleResetEntry = useCallback(
    async (entryId: string) => {
      setBusyEntryId(entryId);
      setActionError(null);
      try {
        await atlasApi.resetProjectEntry(projectId, entryId);
        setEditingEntryId(null);
        await onMutated();
      } catch (err) {
        setActionError(err instanceof Error ? err.message : "恢复自动归纳失败");
      } finally {
        setBusyEntryId(null);
      }
    },
    [projectId, onMutated]
  );

  const handleCommitMerge = useCallback(async () => {
    if (selectedForMerge.length < 2) return;
    const [targetId, ...sourceIds] = selectedForMerge;
    setMerging(true);
    setActionError(null);
    try {
      await atlasApi.mergeProjectEntries(projectId, {
        target_entry_id: targetId,
        source_entry_ids: sourceIds,
        title: mergeTitle.trim() || undefined,
        origin: "human",
      });
      setSelectedForMerge([]);
      setMergeTitle("");
      setMergeMode(false);
      await onMutated();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "合并条目失败");
    } finally {
      setMerging(false);
    }
  }, [projectId, selectedForMerge, mergeTitle, onMutated]);

  const handleCreateNewEntry = useCallback(async () => {
    const title = newTitle.trim();
    if (!title) return;
    setSavingNew(true);
    setActionError(null);
    try {
      await atlasApi.upsertProjectEntry(projectId, {
        title,
        human_note: newNote.trim() || undefined,
        summary: newNote.trim() || undefined,
        kind: "workstream",
        origin: "human",
      });
      setNewTitle("");
      setNewNote("");
      setCreatingEntry(false);
      await onMutated();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "新建条目失败");
    } finally {
      setSavingNew(false);
    }
  }, [projectId, newTitle, newNote, onMutated]);

  const startEdit = (entry: ProjectEntryRecord) => {
    setEditingEntryId(entry.id);
    setEditTitle(entry.title);
    setEditSummary(entry.summary || "");
    setEditNote(entry.human_note || "");
    setActionError(null);
  };

  const toggleMergeSelection = (entryId: string) => {
    setSelectedForMerge((prev) =>
      prev.includes(entryId) ? prev.filter((id) => id !== entryId) : [...prev, entryId]
    );
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col bg-[var(--atlas-bg)]/55">
      {/* Compact Search & Filter Toolbar */}
      <div className="shrink-0 px-3.5 py-2 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)]/75 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1 flex-wrap">
          {(
            [
              { id: "all", label: `全部条目 (${counts.active})` },
              { id: "recent", label: `近期更新 (${counts.recent})` },
              { id: "pinned", label: `已置顶 (${counts.pinned})` },
              { id: "archived", label: `已归档 (${counts.archived})` },
            ] as Array<{ id: EntryFilterTab; label: string }>
          ).map((tab) => {
            const active = filterTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setFilterTab(tab.id)}
                className={`px-2 py-1 rounded-[7px] text-[11px] font-medium transition-colors whitespace-nowrap ${
                  active
                    ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                    : "text-[var(--atlas-ink-secondary)] hover:bg-[var(--atlas-surface-elevated)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2 min-w-0">
          <div className="relative flex items-center w-[180px] sm:w-[215px]">
            <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] absolute left-2 pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="筛选条目或文件名…"
              className="w-full pl-7 pr-6 py-1 rounded-[7px] border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="清空筛选"
                className="absolute right-1.5 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </div>

          <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--atlas-ink-secondary)] cursor-pointer select-none whitespace-nowrap">
            <input
              type="checkbox"
              checked={showProcessFiles}
              onChange={(e) => setShowProcessFiles(e.target.checked)}
              className="rounded border-[var(--atlas-border-strong)] accent-[var(--atlas-accent)]"
            />
            <span>显示过程文件</span>
          </label>

          <IconActionBtn
            size="xs"
            tooltipSide="bottom"
            active={mergeMode}
            tone="accent"
            icon={<GitMerge className="w-3.5 h-3.5" />}
            label={mergeMode ? "退出合并模式" : "多选合并条目"}
            onClick={() => {
              setMergeMode((v) => !v);
              setSelectedForMerge([]);
              setMergeTitle("");
            }}
          />

          <IconActionBtn
            size="xs"
            tooltipSide="bottom"
            active={creatingEntry}
            tone="verified"
            icon={<Plus className="w-3.5 h-3.5" />}
            label="新建项目条目"
            onClick={() => setCreatingEntry((v) => !v)}
          />
        </div>
      </div>

      {/* Inline Multi-Select Merge Bar */}
      {mergeMode && (
        <div className="shrink-0 px-3.5 py-2 border-b border-[var(--atlas-accent)]/30 bg-[var(--atlas-accent-soft)]/50 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2 min-w-0">
            <GitMerge className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
            <span className="font-medium text-[var(--atlas-ink)] whitespace-nowrap">
              已选 {selectedForMerge.length} 条（首选项为主条目）
            </span>
            <input
              type="text"
              value={mergeTitle}
              onChange={(e) => setMergeTitle(e.target.value)}
              placeholder="合并后标题（留空沿用主条目）"
              className="w-[210px] px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              disabled={selectedForMerge.length < 2 || merging}
              onClick={() => void handleCommitMerge()}
              className="px-2.5 py-1 rounded-[7px] bg-[var(--atlas-accent)] text-white text-[11px] font-medium disabled:opacity-40 hover:brightness-105 transition"
            >
              {merging ? "合并中…" : "合并为 1 条"}
            </button>
            <button
              type="button"
              onClick={() => {
                setMergeMode(false);
                setSelectedForMerge([]);
                setMergeTitle("");
              }}
              className="px-2 py-1 rounded-[7px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11px] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Inline New Entry Form */}
      {creatingEntry && (
        <div className="shrink-0 px-3.5 py-2 border-b border-emerald-500/25 bg-emerald-500/[0.06] [.dark_&]:bg-emerald-500/[0.08] flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder="输入新条目标题…"
            className="w-[200px] px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-emerald-500"
          />
          <input
            type="text"
            value={newNote}
            onChange={(e) => setNewNote(e.target.value)}
            placeholder="简短说明或备注（可选）"
            className="flex-1 min-w-[180px] px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-emerald-500"
          />
          <button
            type="button"
            disabled={!newTitle.trim() || savingNew}
            onClick={() => void handleCreateNewEntry()}
            className="px-2.5 py-1 rounded-[7px] bg-emerald-600 text-white text-[11px] font-medium disabled:opacity-40 hover:bg-emerald-500 transition"
          >
            {savingNew ? "创建中…" : "保存条目"}
          </button>
          <button
            type="button"
            onClick={() => {
              setCreatingEntry(false);
              setNewTitle("");
              setNewNote("");
            }}
            className="px-2 py-1 rounded-[7px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11px] text-[var(--atlas-ink-secondary)]"
          >
            取消
          </button>
        </div>
      )}

      {actionError && (
        <div className="shrink-0 mx-3.5 mt-2 px-3 py-1.5 rounded-[8px] border border-rose-500/40 bg-rose-500/10 text-[11px] text-rose-700 [.dark_&]:text-rose-300 flex items-center justify-between gap-2">
          <span>{actionError}</span>
          <button type="button" onClick={() => setActionError(null)} aria-label="关闭提示">
            <X className="w-3 h-3" />
          </button>
        </div>
      )}

      {/* Scrollable Entry Cards Grid/List */}
      <div className="flex-1 min-h-0 overflow-y-auto atlas-thin-scroll px-3.5 py-3">
        {loading && entries.length === 0 ? (
          <div className="py-12 flex items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
            <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)]" />
            <span>正在整理项目条目…</span>
          </div>
        ) : visibleEntries.length === 0 ? (
          <div className="py-12 text-center text-xs text-[var(--atlas-ink-muted)]">
            {entries.length === 0 ? "暂无项目条目" : "当前筛选条件下无匹配条目"}
          </div>
        ) : (
          <div
            className={
              isFull
                ? "max-w-6xl mx-auto grid grid-cols-1 lg:grid-cols-2 items-start gap-2.5"
                : "flex flex-col gap-2"
            }
          >
            {visibleEntries.map((entry) => {
              const primaryFiles = entry.primary_files ?? [];
              const versionFiles = entry.versions_and_duplicates ?? [];
              const processFiles = entry.process_artifacts ?? [];
              const sessions = entry.related_sessions ?? [];
              const repFile = primaryFiles[0] ?? null;

              const primaryCount = entry.primary_count ?? primaryFiles.length;
              const versionsCount = entry.versions_count ?? versionFiles.length;
              const processCount = entry.process_count ?? processFiles.length;
              const sessionCount = entry.session_count ?? sessions.length;

              const entryIso =
                entry.latest_mtime_iso ||
                (repFile ? pickEntryFileIso(repFile) : null) ||
                entry.updated_at ||
                null;
              const entryDateLabel = formatDateWithRelative(entryIso, {
                alwaysIncludeYear: true,
                dateYmd: entry.date_ymd,
                daysAgo: entry.days_ago,
              });
              const isRecent7d =
                Boolean(entry.is_recent_7d) ||
                (entry.recent_count_7d ?? 0) > 0 ||
                isIsoRecentDays(entryIso, 7, entry.is_recent_7d, entry.days_ago);

              const isExpanded = expandedIds.has(entry.id);
              const isVersionsOpen = expandedVersionsIds.has(entry.id);
              const isProcessOpen = showProcessFiles || expandedProcessIds.has(entry.id);
              const isEditing = editingEntryId === entry.id;
              const isBusy = busyEntryId === entry.id;
              const mergeIndex = selectedForMerge.indexOf(entry.id);
              const isSelected = mergeIndex >= 0;

              const repExt = extractNormalizedExt(
                entry.representative_ext || repFile?.ext || entry.representative_name || repFile?.name
              );
              const repFid = entry.representative_file_id || repFile?.file_id || "";
              const rawRepThumb =
                resolveFileThumbUrl({
                  thumbUrl: entry.representative_thumb_url || repFile?.thumb_url,
                  fileId: repFid,
                  mediaId: repFile?.media_id,
                  ext: entry.representative_ext || repFile?.ext,
                  name: entry.representative_name || repFile?.name || entry.title,
                  width: 360,
                }) ||
                ((repExt === ".html" || repExt === ".htm") && repFid
                  ? `/api/files/${encodeURIComponent(repFid)}/thumb?w=360&v=7`
                  : null);
              const repThumb =
                (repExt === ".html" || repExt === ".htm") &&
                rawRepThumb &&
                rawRepThumb.includes("/thumb")
                  ? rawRepThumb.replace(/([?&])v=\d+/i, "$1v=7")
                  : rawRepThumb;
              const subfolderHint =
                entry.source_project_label ||
                resolveQuietSubfolder(entry.subfolder_label, repFile?.rel_path);
              const originHint =
                entry.origin === "human"
                  ? "已人工整理"
                  : entry.origin === "agent"
                    ? "AI 整理"
                    : null;

              const summaryLine =
                entry.human_note?.trim()
                  ? `备注：${entry.human_note.trim()}`
                  : entry.summary?.trim() ||
                    (repFile
                      ? formatHumanSummary({
                          humanSummary: repFile.human_summary ?? repFile.summary,
                          name: repFile.name,
                          ext: repFile.ext,
                          relPath: repFile.rel_path,
                          deliverableRole: repFile.deliverable_role,
                        })
                      : "");

              return (
                <div
                  key={entry.id}
                  data-project-entry-id={entry.id}
                  className={`rounded-[11px] border bg-[var(--atlas-surface)] transition-colors ${
                    isSelected
                      ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/40"
                      : entry.is_pinned
                        ? "border-amber-500/45 [.dark_&]:border-amber-400/40"
                        : isRecent7d
                          ? "border-emerald-500/40 [.dark_&]:border-emerald-400/35"
                          : "border-[var(--atlas-border-strong)]/70 hover:border-[var(--atlas-border-strong)]"
                  }`}
                >
                  {/* Entry Card Header */}
                  <div className="p-2.5 flex items-start gap-2.5">
                    {mergeMode && !entry.is_archived && (
                      <button
                        type="button"
                        onClick={() => toggleMergeSelection(entry.id)}
                        aria-label={isSelected ? "取消选择合并" : "选择此条目参与合并"}
                        className={`mt-1 w-4 h-4 rounded-[4px] border flex items-center justify-center shrink-0 transition-colors ${
                          isSelected
                            ? "bg-[var(--atlas-accent)] border-[var(--atlas-accent)] text-white"
                            : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)]"
                        }`}
                      >
                        {isSelected && <Check className="w-3 h-3" />}
                      </button>
                    )}

                    {/* Thumbnail or File Icon */}
                    <div
                      role="button"
                      tabIndex={0}
                      onMouseEnter={(e) => {
                        if (!repFile) return;
                        triggerUniversalPeek(
                          {
                            fileId: repFile.file_id || repFile.id || null,
                            mediaId: repFile.media_id ?? null,
                            name: repFile.name,
                            relPath: repFile.rel_path ?? null,
                            absPath: repFile.abs_path ?? null,
                            ext: repFile.ext ?? extractNormalizedExt(repFile.name),
                            sizeBytes: repFile.size_bytes ?? null,
                            mtimeIso: pickEntryFileIso(repFile),
                            projectId,
                            projectName,
                            humanSummary: summaryLine,
                            thumbUrl: repThumb || repFile.thumb_url || null,
                          },
                          e.currentTarget
                        );
                      }}
                      onMouseLeave={() => scheduleDismissUniversalPeek()}
                      onClick={() => {
                        dismissUniversalPeekImmediate();
                        if (repFile) {
                          onOpenCard(entryFileToStructureCard(repFile), projectId);
                        } else {
                          toggleSet(setExpandedIds, entry.id);
                        }
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          dismissUniversalPeekImmediate();
                          if (repFile) onOpenCard(entryFileToStructureCard(repFile), projectId);
                          else toggleSet(setExpandedIds, entry.id);
                        }
                      }}
                      className="shrink-0 cursor-pointer"
                    >
                      {repThumb && repFile ? (
                        <InlineFileThumb
                          fileId={repFile.file_id || repFile.id || null}
                          thumbUrl={repThumb}
                          name={repFile.name}
                          ext={repFile.ext}
                          relPath={repFile.rel_path}
                          absPath={repFile.abs_path}
                          projectId={projectId}
                          widthPx={44}
                          heightPx={34}
                          showExtBadge={false}
                        />
                      ) : (
                        <div className="w-10 h-9 rounded-[7px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] flex items-center justify-center">
                          {repFile ? (
                            <FileTypeGlyph
                              name={repFile.name}
                              ext={repFile.ext}
                              relPath={repFile.rel_path}
                              size={18}
                            />
                          ) : (
                            <Layers className="w-4 h-4 text-[var(--atlas-ink-muted)]" />
                          )}
                        </div>
                      )}
                    </div>

                    {/* Title, Summary, Date & Member Counts */}
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleSet(setExpandedIds, entry.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") toggleSet(setExpandedIds, entry.id);
                      }}
                      className="min-w-0 flex-1 cursor-pointer select-none"
                    >
                      <div className="flex items-center gap-1.5 min-w-0">
                        {entry.is_pinned && (
                          <Pin
                            className="w-3 h-3 text-amber-600 [.dark_&]:text-amber-300 shrink-0"
                            aria-label="已置顶"
                          />
                        )}
                        {entry.is_verified && (
                          <CheckCircle2
                            className="w-3 h-3 text-emerald-600 [.dark_&]:text-emerald-300 shrink-0"
                            aria-label="已确认"
                          />
                        )}
                        <span className="text-[12.5px] font-semibold text-[var(--atlas-ink)] truncate leading-snug">
                          {entry.title}
                        </span>
                        {mergeIndex === 0 && (
                          <span className="text-[10px] font-medium text-[var(--atlas-accent)] shrink-0">
                            · 主条目
                          </span>
                        )}
                        {subfolderHint && (
                          <span className="text-[10px] text-[var(--atlas-ink-muted)] truncate max-w-[110px] shrink-0">
                            · {subfolderHint}
                          </span>
                        )}
                        {originHint && (
                          <span className="text-[10px] text-[var(--atlas-ink-muted)] whitespace-nowrap shrink-0">
                            · {originHint}
                          </span>
                        )}
                      </div>

                      {summaryLine && (
                        <div className="mt-0.5 text-[11px] text-[var(--atlas-ink-secondary)] truncate leading-snug">
                          {summaryLine}
                        </div>
                      )}

                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] leading-snug">
                        {entryDateLabel && (
                          <span
                            title={entryIso ? `最近更新：${formatDateTime(entryIso)}` : undefined}
                            className={`inline-flex items-center gap-1 font-mono tabular-nums whitespace-nowrap ${
                              isRecent7d
                                ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                : "text-[var(--atlas-ink-muted)]"
                            }`}
                          >
                            {isRecent7d && (
                              <span
                                className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                                aria-hidden="true"
                              />
                            )}
                            <span>{entryDateLabel}</span>
                          </span>
                        )}

                        <span className="text-[var(--atlas-ink-muted)] tabular-nums">
                          {primaryCount > 0 ? `${primaryCount} 份主文件` : "暂无主文件"}
                          {versionsCount > 0 ? ` · ${versionsCount} 个旧版/副本` : ""}
                          {sessionCount > 0 ? ` · ${sessionCount} 段对话` : ""}
                          {processCount > 0 && showProcessFiles
                            ? ` · ${processCount} 份过程文件`
                            : ""}
                        </span>
                      </div>
                    </div>

                    {/* Inline 1-Click Human Curation Icons */}
                    <div className="shrink-0 flex items-center gap-0.5">
                      {!entry.is_archived && (
                        <>
                          <IconActionBtn
                            size="xs"
                            tooltipSide="top"
                            active={entry.is_pinned}
                            tone="orbit"
                            disabled={isBusy}
                            icon={<Pin className="w-3.5 h-3.5" />}
                            label={entry.is_pinned ? "取消置顶" : "置顶条目"}
                            onClick={() =>
                              void runPatch(entry.id, { is_pinned: !entry.is_pinned })
                            }
                          />
                          <IconActionBtn
                            size="xs"
                            tooltipSide="top"
                            active={entry.is_verified}
                            tone="verified"
                            disabled={isBusy}
                            icon={<CheckCircle2 className="w-3.5 h-3.5" />}
                            label={entry.is_verified ? "取消确认" : "确认条目"}
                            onClick={() =>
                              void runPatch(entry.id, { is_verified: !entry.is_verified })
                            }
                          />
                          <IconActionBtn
                            size="xs"
                            tooltipSide="top"
                            active={isEditing}
                            disabled={isBusy}
                            icon={<Pencil className="w-3.5 h-3.5" />}
                            label="编辑标题与备注"
                            onClick={() =>
                              isEditing ? setEditingEntryId(null) : startEdit(entry)
                            }
                          />
                        </>
                      )}
                      <IconActionBtn
                        size="xs"
                        tooltipSide="top"
                        disabled={isBusy}
                        icon={
                          entry.is_archived ? (
                            <ArchiveRestore className="w-3.5 h-3.5" />
                          ) : (
                            <Archive className="w-3.5 h-3.5" />
                          )
                        }
                        label={entry.is_archived ? "恢复条目" : "归档条目"}
                        onClick={() =>
                          void runPatch(entry.id, { is_archived: !entry.is_archived })
                        }
                      />
                      <IconActionBtn
                        size="xs"
                        tooltipSide="top"
                        icon={
                          isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5" />
                          )
                        }
                        label={isExpanded ? "收起文件" : "展开文件"}
                        onClick={() => toggleSet(setExpandedIds, entry.id)}
                      />
                    </div>
                  </div>

                  {/* Inline Rename / Summary / Human Note Editor */}
                  {isEditing && (
                    <div className="px-3 pb-2.5 pt-2 border-t border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/55 flex flex-col gap-1.5">
                      <input
                        type="text"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        placeholder="条目标题"
                        className="w-full px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-xs font-medium text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      />
                      <input
                        type="text"
                        value={editSummary}
                        onChange={(e) => setEditSummary(e.target.value)}
                        placeholder="一句话简介"
                        className="w-full px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      />
                      <input
                        type="text"
                        value={editNote}
                        onChange={(e) => setEditNote(e.target.value)}
                        placeholder="我的备注（优先保留，不会被自动归纳覆盖）"
                        className="w-full px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11.5px] text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      />
                      <div className="flex items-center justify-between gap-2 pt-0.5">
                        <div>
                          {entry.origin !== "auto" && (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void handleResetEntry(entry.id)}
                              className="inline-flex items-center gap-1 text-[11px] text-[var(--atlas-ink-muted)] hover:text-amber-700 [.dark_&]:hover:text-amber-300"
                            >
                              <RotateCcw className="w-3 h-3" />
                              <span>恢复自动归纳</span>
                            </button>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setEditingEntryId(null)}
                            className="px-2 py-1 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[11px] text-[var(--atlas-ink-secondary)]"
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            disabled={!editTitle.trim() || isBusy}
                            onClick={async () => {
                              await runPatch(entry.id, {
                                title: editTitle.trim(),
                                summary: editSummary.trim(),
                                human_note: editNote.trim(),
                              });
                              setEditingEntryId(null);
                            }}
                            className="px-2.5 py-1 rounded-[6px] bg-[var(--atlas-accent)] text-white text-[11px] font-medium disabled:opacity-40"
                          >
                            {isBusy ? "保存中…" : "保存"}
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Expanded Member List */}
                  {isExpanded && (
                    <div className="px-2.5 pb-2.5 pt-1.5 border-t border-[var(--atlas-border)]/75 flex flex-col gap-1">
                      {primaryFiles.map((f) => (
                        <EntryMemberFileRow
                          key={`primary-${entry.id}-${f.file_id || f.name}`}
                          file={f}
                          projectId={projectId}
                          projectName={projectName}
                          onOpenCard={onOpenCard}
                        />
                      ))}

                      {sessions.length > 0 && (
                        <div className="mt-1 pt-1 border-t border-[var(--atlas-border)]/50 flex flex-col gap-0.5">
                          {sessions.map((s: ProjectEntrySessionItem, idx) => {
                            const sid = s.session_id || s.conversation_id || s.id || "";
                            const sIso = pickEntryFileIso(s);
                            const sDate = formatDateWithRelative(sIso, {
                              alwaysIncludeYear: true,
                              dateYmd: s.date_ymd,
                              daysAgo: s.days_ago,
                            });
                            const sRecent = isIsoRecentDays(sIso, 7, s.is_recent_7d, s.days_ago);
                            const aKey = (s.agent || "antigravity") as keyof typeof AGENT_META;
                            const aMeta = AGENT_META[aKey] ?? AGENT_META.antigravity;
                            const coord =
                              s.source_coord?.value ?? s.step_index ?? s.rollout_ordinal ?? null;
                            return (
                              <button
                                key={`sess-${entry.id}-${sid || idx}`}
                                type="button"
                                onClick={() => {
                                  if (sid) onJumpSession?.(sid, coord, s.anchor_id ?? null);
                                }}
                                className="w-full text-left flex items-start gap-2 rounded-[8px] px-2 py-1.5 hover:bg-[var(--atlas-surface-elevated)]/90 transition-colors"
                              >
                                <Bot className="w-3.5 h-3.5 mt-0.5 text-violet-600 [.dark_&]:text-violet-300 shrink-0" />
                                <div className="min-w-0 flex-1">
                                  <div className="text-[11.5px] font-medium text-[var(--atlas-ink)] truncate">
                                    {aMeta.short} · {cleanPreviewText(s.title)}
                                  </div>
                                  <div className="mt-0.5 flex items-center gap-1.5 text-[10px]">
                                    {sDate && (
                                      <span
                                        className={`font-mono tabular-nums whitespace-nowrap shrink-0 ${
                                          sRecent
                                            ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                            : "text-[var(--atlas-ink-muted)]"
                                        }`}
                                      >
                                        {sDate}
                                      </span>
                                    )}
                                    {s.summary && (
                                      <span className="text-[var(--atlas-ink-muted)] truncate">
                                        {sDate ? `· ${cleanPreviewText(s.summary)}` : cleanPreviewText(s.summary)}
                                      </span>
                                    )}
                                  </div>
                                </div>
                              </button>
                            );
                          })}
                        </div>
                      )}

                      {versionFiles.length > 0 && (
                        <div className="mt-1 pt-1 border-t border-[var(--atlas-border)]/50">
                          <button
                            type="button"
                            onClick={() => toggleSet(setExpandedVersionsIds, entry.id)}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10.5px] font-medium text-amber-700 [.dark_&]:text-amber-300 hover:opacity-80"
                          >
                            {isVersionsOpen ? (
                              <ChevronDown className="w-3 h-3" />
                            ) : (
                              <ChevronRight className="w-3 h-3" />
                            )}
                            <span>旧版本与重复副本 ({versionFiles.length})</span>
                          </button>
                          {isVersionsOpen && (
                            <div className="mt-0.5 pl-2 border-l border-amber-500/25 flex flex-col gap-0.5">
                              {versionFiles.map((vf) => (
                                <EntryMemberFileRow
                                  key={`ver-${entry.id}-${vf.file_id || vf.name}`}
                                  file={vf}
                                  projectId={projectId}
                                  projectName={projectName}
                                  muted
                                  onOpenCard={onOpenCard}
                                />
                              ))}
                            </div>
                          )}
                        </div>
                      )}

                      {processFiles.length > 0 && (
                        <div className="mt-1 pt-1 border-t border-[var(--atlas-border)]/50">
                          {isProcessOpen ? (
                            <>
                              <button
                                type="button"
                                onClick={() => toggleSet(setExpandedProcessIds, entry.id)}
                                className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10.5px] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                              >
                                <ChevronDown className="w-3 h-3" />
                                <span>过程文件 ({processFiles.length})</span>
                              </button>
                              <div className="mt-0.5 pl-2 border-l border-[var(--atlas-border)] flex flex-col gap-0.5">
                                {processFiles.map((pf) => (
                                  <EntryMemberFileRow
                                    key={`proc-${entry.id}-${pf.file_id || pf.name}`}
                                    file={pf}
                                    projectId={projectId}
                                    projectName={projectName}
                                    muted
                                    onOpenCard={onOpenCard}
                                  />
                                ))}
                              </div>
                            </>
                          ) : (
                            <button
                              type="button"
                              onClick={() => toggleSet(setExpandedProcessIds, entry.id)}
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10.5px] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                            >
                              <ChevronRight className="w-3 h-3" />
                              <span>已隐藏 {processFiles.length} 份过程文件</span>
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 3. Chronological Timeline View (`时间线` — Grouped Activity River)
 * --------------------------------------------------------------------------- */
export interface ProjectTimelineViewProps {
  projectId: string;
  projectName: string;
  isFull: boolean;
  rawTimeline?: Array<ActivityTimelineBucket | ActivityTimelineItem>;
  entries: ProjectEntryRecord[];
  recentItems: StructureRecentActivityItem[];
  loading: boolean;
  onOpenCard: (card: StructureCardItem, projId: string) => void;
  onJumpSession?: (sessionId: string, coordinate?: number | null, anchorId?: string | null) => void;
  onFocusEntry?: (entryId: string) => void;
}

export const ProjectTimelineView = memo(function ProjectTimelineView({
  projectId,
  projectName,
  isFull,
  rawTimeline,
  entries,
  recentItems,
  loading,
  onOpenCard,
  onJumpSession,
  onFocusEntry,
}: ProjectTimelineViewProps) {
  const buckets = useMemo(() => {
    const grouped = new Map<string, ActivityTimelineItem[]>();
    const addToBucket = (bKey: string, item: ActivityTimelineItem) => {
      const list = grouped.get(bKey) ?? [];
      list.push(item);
      grouped.set(bKey, list);
    };

    if (Array.isArray(rawTimeline) && rawTimeline.length > 0) {
      for (const node of rawTimeline) {
        if (isTimelineBucketObj(node)) {
          const bKey = node.bucket || "earlier";
          for (const it of node.items ?? []) {
            addToBucket(bKey, it);
          }
        } else {
          const bKey = node.bucket || classifyBucketKey(node.mtime_iso, node.days_ago);
          addToBucket(bKey, node);
        }
      }
    } else {
      // Graceful synthesis from entries & recent items when backend timeline is absent
      const seen = new Set<string>();
      for (const r of recentItems) {
        const key = `${r.kind}::${r.file_id || r.session_id || r.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        addToBucket(classifyBucketKey(r.mtime_iso, r.days_ago), {
          id: r.id,
          kind: r.kind,
          title: r.title,
          rel_path: r.rel_path,
          abs_path: r.abs_path,
          subfolder_label: r.subfolder_label,
          branch_label: r.branch_label,
          ext: r.ext,
          summary: r.summary,
          thumb_url: r.thumb_url,
          file_id: r.file_id,
          session_id: r.session_id,
          project_id: r.project_id,
          project_label: r.project_label,
          mtime_iso: r.mtime_iso,
          date_ymd: r.date_ymd,
          days_ago: r.days_ago,
          is_recent_7d: r.is_recent_7d,
        });
      }
      for (const e of entries) {
        if (e.is_archived) continue;
        const rep = e.primary_files?.[0] ?? null;
        const key = rep ? `file::${rep.file_id}` : `entry::${e.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const iso = e.latest_mtime_iso || (rep ? pickEntryFileIso(rep) : null);
        addToBucket(classifyBucketKey(iso, e.days_ago), {
          id: `tl-entry-${e.id}`,
          kind: rep ? "file" : "entry",
          title: rep ? rep.name : e.title,
          entry_id: e.id,
          entry_title: e.title,
          rel_path: rep?.rel_path ?? null,
          abs_path: rep?.abs_path ?? null,
          subfolder_label: e.subfolder_label ?? rep?.subfolder_label ?? null,
          ext: rep?.ext ?? null,
          summary: e.human_note || e.summary || rep?.human_summary || null,
          thumb_url: e.representative_thumb_url || rep?.thumb_url || null,
          file_id: rep?.file_id ?? null,
          project_id: e.source_project_id || projectId,
          project_label: e.source_project_label ?? null,
          mtime_iso: iso,
          date_ymd: e.date_ymd,
          days_ago: e.days_ago,
          is_recent_7d: e.is_recent_7d,
        });
      }
    }

    const ordered: Array<{ key: string; label: string; items: ActivityTimelineItem[] }> = [];
    const emitted = new Set<string>();
    for (const k of TIMELINE_BUCKET_ORDER) {
      const items = grouped.get(k);
      if (items && items.length > 0) {
        ordered.push({ key: k, label: TIMELINE_BUCKET_LABELS[k] || k, items });
        emitted.add(k);
      }
    }
    for (const [k, items] of grouped) {
      if (!emitted.has(k) && items.length > 0) {
        ordered.push({ key: k, label: TIMELINE_BUCKET_LABELS[k] || k, items });
      }
    }
    return ordered;
  }, [rawTimeline, entries, recentItems, projectId]);

  return (
    <div className="flex-1 min-h-0 overflow-y-auto atlas-thin-scroll bg-[var(--atlas-bg)]/55 px-4 py-3">
      {loading && buckets.length === 0 ? (
        <div className="py-12 flex items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
          <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)]" />
          <span>正在加载时间线…</span>
        </div>
      ) : buckets.length === 0 ? (
        <div className="py-12 text-center text-xs text-[var(--atlas-ink-muted)]">
          暂无时间线记录
        </div>
      ) : (
        <div className={isFull ? "max-w-4xl mx-auto flex flex-col gap-4" : "flex flex-col gap-3.5"}>
          {buckets.map((bucket) => {
            const isRecentBucket =
              bucket.key === "today" || bucket.key === "yesterday" || bucket.key === "this_week";
            return (
              <section key={bucket.key} className="flex flex-col gap-1.5">
                <div className="flex items-center gap-2 px-1">
                  {isRecentBucket ? (
                    <span
                      className="w-2 h-2 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                      aria-hidden="true"
                    />
                  ) : (
                    <Clock className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] shrink-0" />
                  )}
                  <h3
                    className={`text-xs font-semibold ${
                      isRecentBucket
                        ? "text-emerald-800 [.dark_&]:text-emerald-300"
                        : "text-[var(--atlas-ink)]"
                    }`}
                  >
                    {bucket.label}
                  </h3>
                  <span className="text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
                    {bucket.items.length} 项
                  </span>
                </div>

                <div className="ml-2 pl-3 border-l border-[var(--atlas-border-strong)]/70 flex flex-col gap-1.5">
                  {bucket.items.map((item, idx) => {
                    const iDate = formatDateWithRelative(item.mtime_iso, {
                      alwaysIncludeYear: true,
                      dateYmd: item.date_ymd,
                      daysAgo: item.days_ago,
                    });
                    const iRecent = isIsoRecentDays(
                      item.mtime_iso,
                      7,
                      item.is_recent_7d,
                      item.days_ago
                    );
                    const fid = item.file_id || (item.kind === "file" ? item.id : null);
                    const contextParts = [
                      item.entry_title && item.entry_title !== item.title ? item.entry_title : null,
                      item.project_label || null,
                      resolveQuietSubfolder(item.subfolder_label, item.rel_path),
                    ].filter(Boolean);

                    return (
                      <div
                        key={`tl-${bucket.key}-${item.id || idx}`}
                        role="button"
                        tabIndex={0}
                        onMouseEnter={(e) => {
                          if (item.kind === "session") return;
                          if (!fid && !item.rel_path && !item.abs_path) return;
                          triggerUniversalPeek(
                            {
                              fileId: fid,
                              name: item.title,
                              relPath: item.rel_path ?? null,
                              absPath: item.abs_path ?? null,
                              ext: item.ext ?? extractNormalizedExt(item.title),
                              mtimeIso: item.mtime_iso ?? null,
                              projectId: item.project_id || projectId,
                              projectName: item.project_label || projectName,
                              humanSummary: item.summary ?? null,
                              thumbUrl: item.thumb_url ?? null,
                            },
                            e.currentTarget
                          );
                        }}
                        onMouseLeave={() => {
                          if (item.kind !== "session") scheduleDismissUniversalPeek();
                        }}
                        onClick={() => {
                          dismissUniversalPeekImmediate();
                          if (item.kind === "session") {
                            const sid = item.session_id || item.id;
                            if (sid) onJumpSession?.(sid, null, null);
                            return;
                          }
                          if (fid || item.abs_path || item.rel_path) {
                            onOpenCard(
                              {
                                file_id: fid || item.id,
                                name: item.title,
                                rel_path: item.rel_path ?? null,
                                abs_path: item.abs_path ?? null,
                                ext: item.ext ?? extractNormalizedExt(item.title),
                                mtime_iso: item.mtime_iso ?? null,
                                human_summary: item.summary ?? null,
                                thumb_url: item.thumb_url ?? null,
                              },
                              item.project_id || projectId
                            );
                            return;
                          }
                          if (item.entry_id) {
                            onFocusEntry?.(item.entry_id);
                          }
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.currentTarget.click();
                          }
                        }}
                        className="group/trow rounded-[9px] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-border-strong)] px-3 py-2 flex items-start gap-3 transition-colors cursor-pointer"
                      >
                        <div className="w-[128px] shrink-0 pt-0.5">
                          <div
                            title={
                              item.mtime_iso
                                ? `时间：${formatDateTime(item.mtime_iso)}`
                                : undefined
                            }
                            className={`text-[10.5px] font-mono tabular-nums leading-snug ${
                              iRecent
                                ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                                : "text-[var(--atlas-ink-muted)]"
                            }`}
                          >
                            {iDate || "—"}
                          </div>
                          {item.delta_label && (
                            <div className="mt-0.5 text-[9.5px] text-emerald-700 [.dark_&]:text-emerald-300 truncate">
                              {item.delta_label}
                            </div>
                          )}
                        </div>

                        <div className="mt-0.5 shrink-0">
                          {item.kind === "session" ? (
                            <Bot className="w-3.5 h-3.5 text-violet-600 [.dark_&]:text-violet-300" />
                          ) : item.kind === "entry" && !fid ? (
                            <Layers className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
                          ) : (
                            <FileTypeGlyph
                              name={item.title}
                              ext={item.ext}
                              relPath={item.rel_path}
                              size={15}
                            />
                          )}
                        </div>

                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className="text-[12px] font-medium text-[var(--atlas-ink)] group-hover/trow:text-[var(--atlas-accent)] truncate leading-snug">
                              {item.title}
                            </span>
                            {contextParts.length > 0 && (
                              <span className="text-[10px] text-[var(--atlas-ink-muted)] truncate shrink-0 max-w-[160px]">
                                · {contextParts.slice(0, 2).join(" / ")}
                              </span>
                            )}
                          </div>
                          {item.summary && (
                            <div className="mt-0.5 text-[10.5px] text-[var(--atlas-ink-secondary)] truncate leading-snug">
                              {cleanPreviewText(item.summary)}
                            </div>
                          )}
                        </div>

                        {item.kind !== "session" && (fid || item.abs_path) && (
                          <div
                            onClick={(e) => e.stopPropagation()}
                            className="shrink-0 flex items-center gap-0.5"
                          >
                            <CopyPathButton
                              absPath={item.abs_path}
                              relPath={item.rel_path}
                              fileId={fid}
                              fileName={item.title}
                              projectId={item.project_id || projectId}
                              iconOnly
                              className="!w-6 !h-6 !p-0"
                            />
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
});
