import React, {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { motion } from "motion/react";
import { hierarchy, treemap, type HierarchyRectangularNode } from "d3-hierarchy";
import {
  AlertTriangle,
  BarChart3,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Code2,
  ExternalLink,
  Folder,
  FolderOpen,
  GitBranch,
  HardDrive,
  Hexagon,
  Layers,
  Loader2,
  Plus,
} from "lucide-react";
import {
  IconActionBtn,
  LanternSlideIcon,
  OrigamiNoteIcon,
  TactileButton,
  UsageHelpPopover,
} from "./TactileUI";
import { atlasApi } from "../lib/api";
import { resolveFileFormat } from "../lib/fileFormats";
import {
  ARCHETYPE_LABELS,
  cleanPreviewText,
  copyToClipboard,
  dispatchCopyPathToast,
  extractNormalizedExt,
  formatBytes,
  formatDateTime,
  formatDateWithRelative,
  formatHumanSummary,
  formatNumber,
  formatRelativeTime,
  groupMultiVersionFileRecords,
  isConflictFileRecord,
  isIsoRecentDays,
  resolveDeliverableRoleBadge,
  type FileVersionEntry,
  type FileVersionGroup,
} from "../lib/format";
import {
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
} from "../lib/navHistory";
import type {
  DataSuiteRecord,
  FileRecord,
  FolderFootprintResponse,
  FolderTreeNode,
  FootprintNode,
  OpenActionKind,
  ProjectSummary,
  WorkspaceGroupsConfig,
  WorkspaceRecord,
} from "../types/atlas";
import type {
  FolderJumpTarget,
  FolderSignalFilter,
  ListGridViewMode,
} from "../types/ui";
import { EmptyGeometry, FileTypeGlyph, GeometricSkeleton } from "./Glyphs";
import {
  dispatchOpenPaginatedPreview,
  triggerExternalOpenAtPage,
} from "./PaginatedDocumentModal";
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
  summonProjectStructure,
} from "./ProjectStructurePopover";
import {
  DatasetSuiteCard,
  partitionFilesIntoSuitesAndSingles,
} from "./DatasetSuiteCard";
import {
  FolderGridTile,
  UniversalViewModeToggle,
  usePersistedViewMode,
} from "./FileIconGrid";

interface FolderExplorerProps {
  workspaces: WorkspaceRecord[];
  allProjects: ProjectSummary[];
  workspaceGroups?: WorkspaceGroupsConfig;
  activeGroupId?: string;
  reclaimableBytes?: number;
  jumpTarget?: FolderJumpTarget | null;
  onOpenOnboarding?: () => void;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
}

type EnrichedFolderFile = FileRecord & {
  version_group_id?: string | null;
  artifact_family_id?: string | null;
  family_key?: string | null;
  sibling_count?: number | null;
  version_count?: number | null;
  cross_format_count?: number | null;
  entry_id?: string | null;
  entry_title?: string | null;
  date_ymd?: string | null;
  days_ago?: number | null;
  is_recent_7d?: boolean | null;
};

type CollapsedFileGroup = FileVersionGroup<FileRecord> & {
  crossFormatCount: number;
  duplicateCount: number;
  versionGroupId: string | null;
  remoteSiblingTotal: number;
  effectiveStackTotal: number;
};

const PROJECT_WORKSPACE_MODE_KEY = "atlas_project_workspace_mode_v1";

function openParentProjectEntriesWorkspace(
  e: React.MouseEvent,
  projectId: string,
  fallbackTitle?: string | null
): void {
  e.stopPropagation();
  e.preventDefault();
  dismissUniversalPeekImmediate();
  try {
    window.localStorage.setItem(PROJECT_WORKSPACE_MODE_KEY, "entries");
  } catch {
    // Ignore storage access errors
  }
  summonProjectStructure({
    projectId,
    fallbackTitle: fallbackTitle ?? projectId,
    clientX: e.clientX,
    clientY: e.clientY,
    mode: "cursor",
    fullscreen: false,
  });
}

function readFileVersionGroupId(file: FileRecord): string | null {
  const ef = file as EnrichedFolderFile;
  const meta = (file.metadata ?? {}) as Record<string, unknown>;
  for (const cand of [
    ef.version_group_id,
    ef.artifact_family_id,
    ef.family_key,
    meta.version_group_id,
    meta.artifact_family_id,
    meta.family_key,
  ]) {
    if (typeof cand === "string" && cand.trim().length > 0) {
      return cand.trim();
    }
  }
  return null;
}

function readRemoteSiblingTotal(file: FileRecord): number {
  const ef = file as EnrichedFolderFile;
  const meta = (file.metadata ?? {}) as Record<string, unknown>;
  const nums = [
    ef.sibling_count,
    ef.version_count,
    typeof meta.sibling_count === "number" ? meta.sibling_count : null,
    typeof meta.version_group_size === "number" ? meta.version_group_size : null,
    typeof meta.version_count === "number" ? meta.version_count : null,
  ].filter((v): v is number => typeof v === "number" && Number.isFinite(v) && v > 1);
  return nums.length > 0 ? Math.max(...nums) : 0;
}

const STRUCTURAL_INDEX_PROTECT_RE =
  /(?:^|[\s_-])(?:fig(?:ure)?|chap(?:ter)?|sec(?:tion)?|part|slide|site|sample|spec(?:imen)?|point|area|run|exp|test|case|step|table|tab|panel|img|image|scan|map|pos|loc|region|layer|slot|no|num)\s*\d*$|第\s*\d*\s*[章节部分节图表格点位次]?$|[图表点位次卷期组批号]\s*$/i;

function normalizeFolderFamilyStem(name: string): {
  stem: string;
  revisionStem: string;
} {
  const dot = name.lastIndexOf(".");
  let working = (dot > 0 ? name.slice(0, dot) : name).trim();
  for (let pass = 0; pass < 3; pass += 1) {
    const next = working
      .replace(/\.sync-conflict-[^\s]+/gi, "")
      .replace(/\s*(?:\(\d+\)|（\d+）)$/g, "")
      .replace(
        /(?:^|[\s_-])(?:copy|副本|backup|bak|old|draft|final|revised|rev|修改版|最终版|定稿)[\s_-]*\d*$/gi,
        ""
      )
      .replace(/(?:^|[\s_-])v\d+(?:\.\d+)*$/gi, "")
      .replace(/[\s_-]+$/g, "");
    if (next !== working) working = next;
    else break;
  }
  const baseStem = working.replace(/[\s_-]+/g, " ").trim().toLowerCase();

  const stripped = working
    .replace(
      /(?:[\s_-]+(?!19\d{2}$|20\d{2}$)\d{1,2}|(?<=[\u4e00-\u9fa5A-Za-z])\d{1,2})$/,
      ""
    )
    .replace(/[\s_-]+/g, " ")
    .trim();

  const cjkCount = (stripped.match(/[\u4e00-\u9fa5]/g) ?? []).length;
  const isSafeRevision =
    stripped.length > 0 &&
    stripped.toLowerCase() !== baseStem &&
    !STRUCTURAL_INDEX_PROTECT_RE.test(stripped) &&
    (cjkCount >= 2 || stripped.length >= 4);

  return {
    stem: baseStem,
    revisionStem: isSafeRevision ? stripped.toLowerCase() : baseStem,
  };
}

function areCrossFormatCompatible(extA: string, extB: string): boolean {
  if (!extA || !extB || extA === extB) return false;
  const pair = [extA, extB].sort().join("|");
  const compatiblePairs = new Set<string>([
    ".ai|.pdf",
    ".doc|.docx",
    ".doc|.pdf",
    ".docx|.pdf",
    ".docx|.rtf",
    ".odt|.pdf",
    ".pdf|.ppt",
    ".pdf|.pptx",
    ".ppt|.pptx",
    ".htm|.md",
    ".html|.md",
    ".md|.pdf",
    ".csv|.xls",
    ".csv|.xlsx",
    ".xls|.xlsx",
  ]);
  return compatiblePairs.has(pair);
}

const CJK_REV_DOC_EXTS = new Set<string>([
  ".docx",
  ".doc",
  ".pdf",
  ".pptx",
  ".ppt",
  ".xlsx",
  ".xls",
  ".md",
  ".rtf",
  ".odt",
]);

function groupFolderFilesWithFamilies(files: FileRecord[]): CollapsedFileGroup[] {
  if (files.length === 0) return [];

  // Start from the existing baseline version grouping, then union with:
  // 1) explicit backend version_group_id / artifact_family_id,
  // 2) exact full_sha256 / content_hash copies within this folder,
  // 3) compatible cross-format exports (.docx+.pdf, .pptx+.pdf, .md+.html, .xlsx+.csv),
  // 4) CJK >=2-char numbered revisions (e.g., 报表.xlsx + 报表1.xlsx).
  const baseGroups = groupMultiVersionFileRecords(files);
  const idxById = new Map<string, number>();
  files.forEach((f, i) => idxById.set(f.id, i));

  const parent = files.map((_, i) => i);
  const find = (i: number): number => {
    let cur = i;
    while (parent[cur] !== cur) {
      parent[cur] = parent[parent[cur]];
      cur = parent[cur];
    }
    return cur;
  };
  const union = (a: number, b: number) => {
    const ra = find(a);
    const rb = find(b);
    if (ra !== rb) parent[rb] = ra;
  };

  for (const bg of baseGroups) {
    const cIdx = idxById.get(bg.canonical.id);
    if (cIdx === undefined) continue;
    for (const h of bg.history) {
      const hIdx = idxById.get(h.file.id);
      if (hIdx !== undefined) union(cIdx, hIdx);
    }
  }

  const byVerGroup = new Map<string, number>();
  const byHash = new Map<string, number>();
  const byStemIndices = new Map<string, number[]>();
  const byCjkRevKey = new Map<string, number[]>();

  files.forEach((f, idx) => {
    const vg = readFileVersionGroupId(f);
    if (vg) {
      const prev = byVerGroup.get(vg);
      if (prev !== undefined) union(prev, idx);
      else byVerGroup.set(vg, idx);
    }

    const hash = (f.full_sha256 || f.content_hash || "").trim();
    if (hash) {
      const prev = byHash.get(hash);
      if (prev !== undefined) union(prev, idx);
      else byHash.set(hash, idx);
    }

    const ext = extractNormalizedExt(f.ext || f.name);
    const { stem, revisionStem } = normalizeFolderFamilyStem(f.name);
    const dirPrefix = (f.parent_dir || "").toLowerCase();

    if (stem.length >= 2) {
      const sk = `${dirPrefix}::${stem}`;
      const list = byStemIndices.get(sk) ?? [];
      list.push(idx);
      byStemIndices.set(sk, list);
    }

    if (CJK_REV_DOC_EXTS.has(ext) && revisionStem.length >= 2) {
      const rk = `${dirPrefix}::${revisionStem}|${ext}`;
      const list = byCjkRevKey.get(rk) ?? [];
      list.push(idx);
      byCjkRevKey.set(rk, list);
    }
  });

  // Union compatible cross-format exports sharing the exact same normalized stem in the folder
  for (const indices of byStemIndices.values()) {
    if (indices.length < 2) continue;
    for (let i = 0; i < indices.length; i += 1) {
      const extI = extractNormalizedExt(files[indices[i]].ext || files[indices[i]].name);
      for (let j = i + 1; j < indices.length; j += 1) {
        const extJ = extractNormalizedExt(files[indices[j]].ext || files[indices[j]].name);
        if (areCrossFormatCompatible(extI, extJ)) {
          union(indices[i], indices[j]);
        }
      }
    }
  }

  // Union CJK/ASCII numbered revision siblings of the same document extension
  for (const indices of byCjkRevKey.values()) {
    if (indices.length < 2) continue;
    const first = indices[0];
    for (let i = 1; i < indices.length; i += 1) {
      union(first, indices[i]);
    }
  }

  const clusters = new Map<number, FileRecord[]>();
  files.forEach((f, idx) => {
    const r = find(idx);
    const list = clusters.get(r) ?? [];
    list.push(f);
    clusters.set(r, list);
  });

  const out: CollapsedFileGroup[] = [];
  for (const bucket of clusters.values()) {
    const sorted = [...bucket].sort((a, b) => {
      const aSub =
        a.adoption_state === "submitted" || a.deliverable_role === "submitted_final"
          ? 1
          : 0;
      const bSub =
        b.adoption_state === "submitted" || b.deliverable_role === "submitted_final"
          ? 1
          : 0;
      if (aSub !== bSub) return bSub - aSub;
      if (Boolean(a.is_canonical) !== Boolean(b.is_canonical)) {
        return a.is_canonical ? -1 : 1;
      }
      const aConf = isConflictFileRecord(a) ? 1 : 0;
      const bConf = isConflictFileRecord(b) ? 1 : 0;
      if (aConf !== bConf) return aConf - bConf;
      const aRegen = a.is_regenerable ? 1 : 0;
      const bRegen = b.is_regenerable ? 1 : 0;
      if (aRegen !== bRegen) return aRegen - bRegen;
      if ((a.verify_weight ?? 0) !== (b.verify_weight ?? 0)) {
        return (b.verify_weight ?? 0) - (a.verify_weight ?? 0);
      }
      return (b.mtime_iso || "").localeCompare(a.mtime_iso || "");
    });

    const canonical = sorted[0];
    const canonExt = extractNormalizedExt(canonical.ext || canonical.name);
    const canonHash = (canonical.full_sha256 || canonical.content_hash || "").trim();

    const history: Array<FileVersionEntry<FileRecord>> = sorted.slice(1).map((f) => {
      const fExt = extractNormalizedExt(f.ext || f.name);
      const fHash = (f.full_sha256 || f.content_hash || "").trim();
      const tag = isConflictFileRecord(f)
        ? "冲突副本"
        : canonHash && fHash && canonHash === fHash
          ? "完全重复"
          : fExt && canonExt && fExt !== canonExt
            ? `跨格式 (${fExt.replace(/^\./, "").toUpperCase()})`
            : "历史版本";
      return { file: f, tag };
    });

    const crossFormatCount = history.filter((h) => {
      const hExt = extractNormalizedExt(h.file.ext || h.file.name);
      return Boolean(hExt && canonExt && hExt !== canonExt);
    }).length;
    const duplicateCount = history.filter((h) => h.tag === "完全重复").length;
    const versionGroupId =
      bucket.map((f) => readFileVersionGroupId(f)).find((v) => v !== null) ?? null;
    const remoteSiblingTotal = bucket.reduce(
      (maxN, f) => Math.max(maxN, readRemoteSiblingTotal(f)),
      0
    );

    out.push({
      key: versionGroupId ? `vg:${versionGroupId}::${canonical.id}` : `grp:${canonical.id}`,
      canonical,
      history,
      isConflictGroup: bucket.some((f) => isConflictFileRecord(f)),
      isDuplicateGroup: duplicateCount > 0,
      crossFormatCount,
      duplicateCount,
      versionGroupId,
      remoteSiblingTotal,
      effectiveStackTotal: Math.max(1 + history.length, remoteSiblingTotal),
    });
  }

  out.sort((a, b) => {
    if (Boolean(a.canonical.is_canonical) !== Boolean(b.canonical.is_canonical)) {
      return a.canonical.is_canonical ? -1 : 1;
    }
    if ((a.canonical.verify_weight ?? 0) !== (b.canonical.verify_weight ?? 0)) {
      return (b.canonical.verify_weight ?? 0) - (a.canonical.verify_weight ?? 0);
    }
    return (b.canonical.mtime_iso || "").localeCompare(a.canonical.mtime_iso || "");
  });

  return out;
}

function formatStackSummaryLabel(group: CollapsedFileGroup, totalLocal: number): string {
  if (group.crossFormatCount > 0 && group.history.length > group.crossFormatCount) {
    return `共 ${totalLocal} 份（含跨格式）`;
  }
  if (group.crossFormatCount > 0) {
    return `共 ${totalLocal} 种格式`;
  }
  if (group.duplicateCount > 0 && group.duplicateCount === group.history.length) {
    return `共 ${totalLocal} 份副本`;
  }
  return `共 ${totalLocal} 版`;
}

const SIGNAL_FILTERS: Array<{ id: FolderSignalFilter; label: string }> = [
  { id: "core", label: "主要文件" },
  { id: "all", label: "全部" },
  { id: "clutter", label: "草稿与重复" },
];

const isConflictFile = isConflictFileRecord;

function matchesSignalFilter(
  file: FileRecord,
  filter: FolderSignalFilter,
  isDup: boolean
): boolean {
  if (filter === "all") return true;
  const conflict = isConflictFile(file);
  const isClutter =
    conflict ||
    isDup ||
    file.verification_tier === "ai_draft" ||
    file.verification_tier === "regenerable" ||
    file.verification_tier === "superseded" ||
    file.archetype === "ai_dump" ||
    file.archetype === "sim_output" ||
    file.archetype === "binary_lib" ||
    file.is_regenerable;

  if (filter === "clutter") return isClutter;
  if (
    file.verification_tier === "human_verified" ||
    file.verification_tier === "canonical" ||
    file.is_canonical
  ) {
    return true;
  }
  return !isClutter;
}

type FolderDiagRole = "core" | "simulation" | "mixed_clutter" | "reference";

const ROLE_STYLES: Record<
  FolderDiagRole,
  { label: string; fill: string; swatch: string; stroke: string }
> = {
  core: {
    label: "核心实验与写作",
    fill: "rgba(13, 148, 136, 0.22)",
    swatch: "#0D9488",
    stroke: "rgba(13, 148, 136, 0.48)",
  },
  simulation: {
    label: "计算模拟与建模",
    fill: "rgba(59, 130, 246, 0.21)",
    swatch: "#3B82F6",
    stroke: "rgba(59, 130, 246, 0.46)",
  },
  mixed_clutter: {
    label: "高重复/影像混合",
    fill: "rgba(217, 119, 6, 0.22)",
    swatch: "#D97706",
    stroke: "rgba(217, 119, 6, 0.48)",
  },
  reference: {
    label: "软件/课程/文献",
    fill: "rgba(100, 116, 139, 0.20)",
    swatch: "#64748B",
    stroke: "rgba(100, 116, 139, 0.42)",
  },
};

function classifyFolderRole(name: string, relPath: string): FolderDiagRole {
  const s = `${name} ${relPath}`.toLowerCase();
  if (/writing|thesis|paper|manuscript|docs|report|research|src|app/.test(s)) {
    if (/sim|model|code|script/.test(s)) return "simulation";
    return "core";
  }
  if (/simulation|model|code|script|analysis|compute/.test(s)) {
    return "simulation";
  }
  if (/archive|backup|conflict|dup|旧/.test(s)) {
    return "mixed_clutter";
  }
  return "reference";
}

function FootprintTreemap({
  footprint,
  onSelectPath,
}: {
  footprint: FolderFootprintResponse;
  onSelectPath: (relPath: string) => void;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(860);
  const [hovered, setHovered] = useState<{
    name: string;
    rel_path: string;
    size_bytes: number;
    file_count: number;
    role: FolderDiagRole;
    anchorX: number;
    anchorY: number;
  } | null>(null);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        setWidth(Math.max(320, Math.floor(entry.contentRect.width)));
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const height = 216;

  const rects = useMemo(() => {
    const rootNode = footprint.tree;
    const children = rootNode.children ?? [];
    if (children.length === 0) {
      return [] as Array<HierarchyRectangularNode<FootprintNode> & { role: FolderDiagRole }>;
    }

    const normalizedRoot: FootprintNode = {
      ...rootNode,
      children: children.map((c) => {
        if (!c.children || c.children.length === 0) {
          return { ...c, children: undefined };
        }
        const childSum = c.children.reduce((acc, gc) => acc + Math.max(0, gc.size_bytes), 0);
        const remainder = Math.max(0, c.size_bytes - childSum);
        const leaves: FootprintNode[] = c.children.map((gc) => ({ ...gc, children: undefined }));
        if (remainder > 1024 * 64) {
          leaves.push({
            name: `${c.name} (本层文件)`,
            rel_path: c.rel_path,
            size_bytes: remainder,
            file_count: Math.max(
              1,
              c.file_count - c.children.reduce((a, b) => a + b.file_count, 0)
            ),
            project_id: c.project_id,
          });
        }
        return { ...c, children: leaves };
      }),
    };

    const h = hierarchy<FootprintNode>(normalizedRoot)
      .sum((d) => (!d.children || d.children.length === 0 ? Math.max(1, d.size_bytes) : 0))
      .sort((a, b) => (b.value ?? 0) - (a.value ?? 0));

    const layout = treemap<FootprintNode>()
      .size([width, height])
      .paddingOuter(4)
      .paddingTop(16)
      .paddingInner(3)
      .round(true);

    const laid = layout(h);
    return laid.leaves().map((leaf) => {
      const ancestor = leaf.ancestors().find((a) => a.depth === 1) ?? leaf;
      const role = classifyFolderRole(
        ancestor.data.name || leaf.data.name,
        leaf.data.rel_path || ancestor.data.rel_path
      );
      return Object.assign(leaf, { role });
    });
  }, [footprint, width]);

  const totalBytes = Math.max(1, footprint.total_bytes);

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[var(--atlas-ink-secondary)]">
        {(
          Object.entries(ROLE_STYLES) as Array<[FolderDiagRole, (typeof ROLE_STYLES)[FolderDiagRole]]>
        ).map(([key, style]) => (
          <span key={key} className="inline-flex items-center gap-1.5">
            <span
              className="w-2.5 h-2.5 rounded-[3px] shrink-0"
              style={{ backgroundColor: style.swatch }}
            />
            <span>{style.label}</span>
          </span>
        ))}
      </div>

      <div ref={wrapRef} className="relative w-full">
        <svg
          width={width}
          height={height}
          className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 block"
        >
          {rects.map((node) => {
            const w = Math.max(0, node.x1 - node.x0);
            const h = Math.max(0, node.y1 - node.y0);
            if (w < 3 || h < 3) return null;
            const roleStyle = ROLE_STYLES[node.role];
            const showLabel = w > 64 && h > 28;
            const showSize = w > 72 && h > 44;
            const cx = (node.x0 + node.x1) / 2;
            const cy = (node.y0 + node.y1) / 2;
            return (
              <g
                key={`${node.data.rel_path}-${node.x0}-${node.y0}`}
                onClick={() => onSelectPath(node.data.rel_path)}
                onMouseEnter={() =>
                  setHovered({
                    name: node.data.name,
                    rel_path: node.data.rel_path,
                    size_bytes: node.data.size_bytes,
                    file_count: node.data.file_count,
                    role: node.role,
                    anchorX: cx,
                    anchorY: cy,
                  })
                }
                onMouseLeave={() => setHovered(null)}
                className="cursor-pointer"
              >
                <rect
                  x={node.x0}
                  y={node.y0}
                  width={w}
                  height={h}
                  rx={4}
                  fill={roleStyle.fill}
                  stroke={roleStyle.stroke}
                  strokeWidth={1}
                  className="transition-opacity hover:opacity-80"
                />
                {showLabel && (
                  <text
                    x={node.x0 + 6}
                    y={node.y0 + 15}
                    className="text-[10.5px] font-medium fill-[var(--atlas-ink)] pointer-events-none"
                  >
                    {node.data.name.length > Math.floor(w / 7.5)
                      ? `${node.data.name.slice(0, Math.max(4, Math.floor(w / 7.5) - 1))}…`
                      : node.data.name}
                  </text>
                )}
                {showSize && (
                  <text
                    x={node.x0 + 6}
                    y={node.y0 + 29}
                    className="text-[9.5px] font-mono fill-[var(--atlas-ink-secondary)] pointer-events-none"
                  >
                    {formatBytes(node.data.size_bytes)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>

        {hovered && (
          <div
            style={{
              left: `${Math.max(10, Math.min(width - 230, hovered.anchorX - 105))}px`,
              top: `${
                hovered.anchorY > height * 0.55
                  ? Math.max(8, hovered.anchorY - 72)
                  : Math.min(height - 70, hovered.anchorY + 12)
              }px`,
            }}
            className="pointer-events-none absolute w-[220px] px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/96 backdrop-blur-md text-[11px] shadow-lg tabular-nums z-10"
          >
            <div className="flex items-center gap-1.5">
              <span
                className="w-2 h-2 rounded-xs shrink-0"
                style={{ backgroundColor: ROLE_STYLES[hovered.role].swatch }}
              />
              <span className="font-semibold text-[var(--atlas-ink)] truncate">
                {hovered.name}
              </span>
            </div>
            <div className="font-mono text-[10px] text-[var(--atlas-ink-muted)] truncate">
              {hovered.rel_path || "/"}
            </div>
            <div className="mt-0.5 text-[var(--atlas-ink-secondary)]">
              {formatBytes(hovered.size_bytes)} (
              {((hovered.size_bytes / totalBytes) * 100).toFixed(1)}%) ·{" "}
              {formatNumber(hovered.file_count)} 文件
            </div>
          </div>
        )}
      </div>

      {footprint.by_archetype.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
          <span className="text-[var(--atlas-ink-muted)] mr-1">类型空间分布:</span>
          {footprint.by_archetype.slice(0, 8).map((stat) => (
            <span
              key={stat.archetype}
              className="px-2 py-0.5 rounded-full bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]"
            >
              {ARCHETYPE_LABELS[stat.archetype] ?? stat.archetype}{" "}
              <strong className="font-mono text-[var(--atlas-ink)]">
                {formatBytes(stat.size_bytes)}
              </strong>{" "}
              <span className="text-[var(--atlas-ink-muted)]">
                ({formatNumber(stat.file_count)})
              </span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Memoized 60/120 FPS Zero-Tree-Rerender File Row (<MemoFolderFileRow />)
 * --------------------------------------------------------------------------- */
interface MemoFolderFileRowProps {
  group: CollapsedFileGroup;
  rowIndex: number;
  isSelected: boolean;
  isHighlighted: boolean;
  jumpPulseActive: boolean;
  clusterOpen: boolean;
  draftExpanded: boolean;
  linkedProj: ProjectSummary | null;
  onSelectIndex: (idx: number) => void;
  onToggleCluster: (groupKey: string) => void;
  onToggleDraft: (fileId: string) => void;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  registerRowEl: (fileId: string, el: HTMLDivElement | null) => void;
}

const MemoFolderFileRow = memo(function MemoFolderFileRow({
  group,
  rowIndex,
  isSelected,
  isHighlighted,
  jumpPulseActive,
  clusterOpen,
  draftExpanded,
  linkedProj,
  onSelectIndex,
  onToggleCluster,
  onToggleDraft,
  onOpenProject,
  onOpenAction,
  onOpenSlides,
  registerRowEl,
}: MemoFolderFileRowProps) {
  const [zVerIdx, setZVerIdx] = useState(0);
  const zVerIdxRef = useRef(0);
  const rowWrapRef = useRef<HTMLDivElement | null>(null);

  const allVersions = useMemo(
    () => [
      { file: group.canonical, tag: "最新采纳" },
      ...group.history,
    ],
    [group.canonical, group.history]
  );
  const safeZIdx = Math.max(0, Math.min(allVersions.length - 1, zVerIdx));
  zVerIdxRef.current = safeZIdx;
  const activeEntry = allVersions[safeZIdx] ?? allVersions[0];
  const file = activeEntry.file;

  const conflict = isConflictFile(file);

  // Alt + Wheel Z-Axis Version Time-Travel on multi-version file clusters!
  useEffect(() => {
    const el = rowWrapRef.current;
    if (!el || allVersions.length <= 1) return;
    const onWheel = (e: WheelEvent) => {
      const overZ = Boolean(
        (e.target as HTMLElement | null)?.closest("[data-ver-z-scrubber='true']")
      );
      if (!e.altKey && !overZ) return;
      e.preventDefault();
      e.stopPropagation();
      const next = Math.max(
        0,
        Math.min(allVersions.length - 1, zVerIdxRef.current + (e.deltaY > 0 ? 1 : -1))
      );
      zVerIdxRef.current = next;
      setZVerIdx(next);
      const nf = allVersions[next]?.file;
      if (nf && rowWrapRef.current) {
        triggerUniversalPeek(
          {
            fileId: nf.id,
            name: nf.name,
            relPath: nf.rel_path,
            absPath: nf.abs_path,
            ext: nf.ext,
            sizeBytes: nf.size_bytes,
            mtimeIso: nf.mtime_iso,
            projectId: nf.project_id,
            projectName: linkedProj?.name ?? null,
            verificationTier: nf.verification_tier,
            humanSummary: nf.human_summary,
            oneLineAbstract: nf.one_line_abstract,
            thumbUrl: nf.thumb_url,
          },
          rowWrapRef.current,
          { immediate: true }
        );
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [allVersions, linkedProj?.name]);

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

  const isAiDraft =
    file.verification_tier === "ai_draft" || file.archetype === "ai_dump";
  const resolvedFmt = useMemo(
    () => resolveFileFormat(file.name, file.ext, file.rel_path),
    [file.name, file.ext, file.rel_path]
  );

  const extFile = file as EnrichedFolderFile;
  const fileDateLabel =
    formatDateWithRelative(file.mtime_iso, {
      alwaysIncludeYear: true,
      dateYmd: extFile.date_ymd,
      daysAgo: extFile.days_ago,
    }) || formatRelativeTime(file.mtime_iso);
  const isFileRecent7d = isIsoRecentDays(
    file.mtime_iso,
    7,
    extFile.is_recent_7d ?? undefined,
    extFile.days_ago ?? undefined
  );
  const stackSummaryLabel = formatStackSummaryLabel(group, allVersions.length);
  const remoteOnlyCount =
    group.history.length === 0 && (group.remoteSiblingTotal > 1 || Boolean(group.versionGroupId))
      ? group.remoteSiblingTotal
      : 0;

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
          projectId: file.project_id,
          projectName: linkedProj?.name ?? null,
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
        },
        e.currentTarget
      );
    },
    [file, linkedProj?.name]
  );

  return (
    <div
      ref={(el) => {
        rowWrapRef.current = el;
        registerRowEl(group.canonical.id, el);
      }}
      onClick={(e) => {
        if (
          handleAltClickStructure(e, {
            projectId: file.project_id,
            targetFileId: file.id,
            fallbackTitle: linkedProj?.name || file.name,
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
      className={
        isHighlighted && jumpPulseActive
          ? "bg-amber-500/16 ring-2 ring-inset ring-amber-400 transition-all duration-300"
          : isSelected || isHighlighted
            ? "bg-[var(--atlas-accent-soft)]/35 ring-1 ring-inset ring-[var(--atlas-accent)]/60"
            : "bg-[var(--atlas-surface)]"
      }
    >
      <div
        onMouseEnter={handleMouseEnter}
        onMouseLeave={() => scheduleDismissUniversalPeek()}
        className={`px-4 py-2.5 flex items-start justify-between gap-3 hover:bg-[var(--atlas-surface-elevated)]/55 transition-colors cursor-pointer ${
          group.history.length > 0 ? "my-1.5 mx-2.5 rounded-[10px] border border-[var(--atlas-border-strong)]/70 shadow-2xs relative isolate bg-[var(--atlas-surface)]" : ""
        }`}
      >
        {group.history.length >= 2 && (
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 translate-x-[5px] translate-y-[5px] rounded-[10px] border border-[var(--atlas-border-strong)]/55 bg-[var(--atlas-surface-subtle)] -z-20"
          />
        )}
        {group.history.length >= 1 && (
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 translate-x-[2.5px] translate-y-[2.5px] rounded-[10px] border border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)] -z-10"
          />
        )}
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <div className="relative isolate shrink-0">
            {group.history.length >= 1 && (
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
              inFolderExplorer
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
              <span
                className={`text-xs font-semibold break-all ${
                  roleBadge.tone === "ai_trash" || roleBadge.tone === "env_dep"
                    ? "text-[var(--atlas-ink-muted)]"
                    : "text-[var(--atlas-ink)]"
                }`}
              >
                {file.name}
              </span>
              {roleBadge.tone === "submitted_final" && (
                <span
                  className={`px-1.5 py-0.2 rounded-full text-[10px] ${roleBadge.className}`}
                >
                  {roleBadge.label}
                </span>
              )}
              {conflict && (
                <span className="px-1.5 py-0.2 rounded text-[10px] font-medium bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)]">
                  冲突副本
                </span>
              )}
              {linkedProj && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenProject(linkedProj.id);
                  }}
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--atlas-accent)] hover:underline"
                >
                  <Hexagon className="w-2.5 h-2.5" />
                  {linkedProj.short_label || linkedProj.name}
                </button>
              )}
            </div>

            {/* Prominent Vernacular Chinese Human Summary ("人话一句话总结") right under filename */}
            <button
              type="button"
              onClick={(e) => {
                if (!file.extracted_text_preview) return;
                e.stopPropagation();
                onToggleDraft(file.id);
              }}
              className="mt-1 text-left text-xs text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] flex items-start gap-1.5 leading-snug"
            >
              {isAiDraft && (
                <span className="mt-0.5 shrink-0">
                  <OrigamiNoteIcon size={13} />
                </span>
              )}
              <span className="line-clamp-2">{humanSummary}</span>
            </button>

            {draftExpanded && file.extracted_text_preview && (
              <pre className="mt-2 p-2.5 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[10.5px] font-mono whitespace-pre-wrap text-[var(--atlas-ink-secondary)] max-h-40 overflow-y-auto">
                {file.extracted_text_preview}
              </pre>
            )}

            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] tabular-nums text-[var(--atlas-ink-muted)]">
              <span>{formatBytes(file.size_bytes)}</span>
              {fileDateLabel && (
                <span
                  title={
                    file.mtime_iso
                      ? `修改时间：${formatDateTime(file.mtime_iso)}`
                      : undefined
                  }
                  className={`inline-flex items-center gap-1 font-mono whitespace-nowrap ${
                    isFileRecent7d
                      ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                      : "text-[var(--atlas-ink-muted)]"
                  }`}
                >
                  {isFileRecent7d && (
                    <span
                      className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                      aria-hidden="true"
                    />
                  )}
                  <span>{fileDateLabel}</span>
                </span>
              )}
              {file.page_count && resolvedFmt.isPaginated && (
                <span>{file.page_count} 页</span>
              )}
              {group.history.length > 0 && (
                <div className="inline-flex items-center gap-1.5">
                  <span
                    data-ver-z-scrubber="true"
                    onClick={(e) => e.stopPropagation()}
                    title="滚轮或 Alt+滚轮切换同组跨格式/历史版本"
                    className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-md bg-[var(--atlas-accent-soft)]/70 border border-[var(--atlas-accent)]/35 font-mono text-[10px] text-[var(--atlas-accent)] select-none"
                  >
                    <button
                      type="button"
                      disabled={safeZIdx <= 0}
                      onClick={() => setZVerIdx((p) => Math.max(0, p - 1))}
                      className="disabled:opacity-30"
                    >
                      <ChevronLeft className="w-2.5 h-2.5" />
                    </button>
                    <span>
                      {safeZIdx + 1}/{allVersions.length} ·{" "}
                      {safeZIdx === 0 ? stackSummaryLabel : activeEntry.tag}
                    </span>
                    <button
                      type="button"
                      disabled={safeZIdx >= allVersions.length - 1}
                      onClick={() =>
                        setZVerIdx((p) => Math.min(allVersions.length - 1, p + 1))
                      }
                      className="disabled:opacity-30"
                    >
                      <ChevronRight className="w-2.5 h-2.5" />
                    </button>
                  </span>

                  {group.effectiveStackTotal > allVersions.length && (
                    <span
                      title="当前目录之外还存在同组副本"
                      className="text-[10px] text-[var(--atlas-ink-muted)] whitespace-nowrap"
                    >
                      跨目录共 {group.effectiveStackTotal} 份
                    </span>
                  )}

                  <IconActionBtn
                    size="xs"
                    active={clusterOpen}
                    icon={<GitBranch className="w-3 h-3" />}
                    label={clusterOpen ? "收拢同组版本与副本" : "展开同组版本与副本"}
                    onClick={(e) => {
                      e.stopPropagation();
                      onToggleCluster(group.key);
                    }}
                  />
                </div>
              )}
              {group.history.length === 0 && (remoteOnlyCount > 1 || group.versionGroupId) && (
                <span
                  title="存在同版本组或跨格式关联副本"
                  className="inline-flex items-center gap-1 text-[10px] text-[var(--atlas-ink-muted)] whitespace-nowrap"
                >
                  <GitBranch className="w-2.5 h-2.5 shrink-0" />
                  <span>
                    {remoteOnlyCount > 1
                      ? `同组共 ${remoteOnlyCount} 份副本`
                      : "含跨目录同源副本"}
                  </span>
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Vector-Icon Row Actions (Label on Hover Only) */}
        <div className="flex items-center gap-1 shrink-0">
          {file.project_id && (
            <IconActionBtn
              icon={<Layers className="w-3.5 h-3.5" />}
              label={
                linkedProj
                  ? `打开项目条目：${linkedProj.short_label || linkedProj.name}`
                  : "打开项目条目工作区"
              }
              onClick={(e) =>
                openParentProjectEntriesWorkspace(
                  e,
                  file.project_id!,
                  linkedProj?.name || file.name
                )
              }
            />
          )}
          <StructureTriggerButton
            projectId={file.project_id}
            targetFileId={file.id}
            fallbackTitle={linkedProj?.name || file.name}
          />
          <CopyPathButton
            absPath={file.abs_path}
            fileId={file.id}
            showAtlasFolder={false}
            label="复制路径"
          />

          {file.ext.toLowerCase() === ".pptx" && (
            <IconActionBtn
              tone="orbit"
              icon={<LanternSlideIcon size={15} />}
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

      {/* Expanded Collapsed Version History Lineage */}
      {clusterOpen && group.history.length > 0 && (
        <div className="pl-10 pr-4 py-2 bg-[var(--atlas-surface-elevated)]/55 border-t border-dashed border-[var(--atlas-border)] space-y-1.5">
          {group.history.map(({ file: oldFile, tag }) => {
            return (
              <div
                key={oldFile.id}
                onMouseEnter={(e) =>
                  triggerUniversalPeek(
                    {
                      fileId: oldFile.id,
                      name: oldFile.name,
                      relPath: oldFile.rel_path,
                      absPath: oldFile.abs_path,
                      ext: oldFile.ext,
                      sizeBytes: oldFile.size_bytes,
                      mtimeIso: oldFile.mtime_iso,
                      projectId: oldFile.project_id,
                      projectName: linkedProj?.name ?? null,
                      verificationTier: oldFile.verification_tier,
                      humanSummary: oldFile.human_summary,
                      oneLineAbstract: oldFile.one_line_abstract,
                      extractedTextPreview: oldFile.extracted_text_preview,
                      pageCount: oldFile.page_count,
                      thumbUrl: oldFile.thumb_url,
                    },
                    e.currentTarget
                  )
                }
                onMouseLeave={() => scheduleDismissUniversalPeek()}
                className="flex items-center justify-between gap-2 text-xs py-1"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <InlineFileThumb
                    fileId={oldFile.id}
                    thumbUrl={oldFile.thumb_url}
                    name={oldFile.name}
                    ext={oldFile.ext}
                    relPath={oldFile.rel_path}
                    absPath={oldFile.abs_path}
                    inFolderExplorer
                    widthPx={44}
                    heightPx={30}
                  />
                  <span className="text-[var(--atlas-ink-secondary)] truncate">
                    {oldFile.name}
                  </span>
                  <span className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-muted)] shrink-0">
                    {tag === "冲突副本" && (
                      <AlertTriangle className="inline w-2.5 h-2.5 text-[var(--atlas-danger)] mr-0.5" />
                    )}
                    {tag}
                  </span>
                  <span className="text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)] shrink-0 whitespace-nowrap">
                    {formatBytes(oldFile.size_bytes)} ·{" "}
                    <span
                      className={
                        isIsoRecentDays(oldFile.mtime_iso, 7)
                          ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                          : ""
                      }
                    >
                      {formatDateWithRelative(oldFile.mtime_iso, {
                        alwaysIncludeYear: true,
                      }) || formatRelativeTime(oldFile.mtime_iso)}
                    </span>
                  </span>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <CopyPathButton
                    absPath={oldFile.abs_path}
                    fileId={oldFile.id}
                    showAtlasFolder={false}
                    iconOnly
                    className="!w-6 !h-6"
                  />
                  <IconActionBtn
                    size="xs"
                    icon={<ExternalLink className="w-3 h-3" />}
                    label="打开此历史版本"
                    onClick={() => onOpenAction("default_app", { path: oldFile.abs_path })}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * Memoized Grid File Card (<MemoFolderFileGridCard />) with exact YYYY-MM-DD
 * date clarity, cross-format/version stack count, and Project Entry jump
 * --------------------------------------------------------------------------- */
interface MemoFolderFileGridCardProps {
  group: CollapsedFileGroup;
  isSelected: boolean;
  isHighlighted: boolean;
  jumpPulseActive: boolean;
  linkedProj: ProjectSummary | null;
  onSelect: () => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  registerRowEl: (fileId: string, el: HTMLDivElement | null) => void;
}

const MemoFolderFileGridCard = memo(function MemoFolderFileGridCard({
  group,
  isSelected,
  isHighlighted,
  jumpPulseActive,
  linkedProj,
  onSelect,
  onOpenSlides,
  onOpenAction,
  registerRowEl,
}: MemoFolderFileGridCardProps) {
  const [verIdx, setVerIdx] = useState(0);
  const [fanOpen, setFanOpen] = useState(false);

  const allVersions = useMemo(
    () => [{ file: group.canonical, tag: "最新采纳" }, ...group.history],
    [group.canonical, group.history]
  );
  const hasMultiVersions = allVersions.length >= 2;
  const safeVerIdx = Math.max(0, Math.min(allVersions.length - 1, verIdx));
  const activeEntry = allVersions[safeVerIdx] ?? allVersions[0];
  const file = activeEntry.file;
  const extFile = file as EnrichedFolderFile;

  const resolvedFmt = useMemo(
    () => resolveFileFormat(file.name, file.ext, file.rel_path),
    [file.name, file.ext, file.rel_path]
  );
  const summary = useMemo(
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
        humanSummary: summary,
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
      summary,
    ]
  );

  const fileDateLabel =
    formatDateWithRelative(file.mtime_iso, {
      alwaysIncludeYear: true,
      dateYmd: extFile.date_ymd,
      daysAgo: extFile.days_ago,
    }) || formatRelativeTime(file.mtime_iso);
  const isFileRecent7d = isIsoRecentDays(
    file.mtime_iso,
    7,
    extFile.is_recent_7d ?? undefined,
    extFile.days_ago ?? undefined
  );
  const stackSummaryLabel = formatStackSummaryLabel(group, allVersions.length);
  const isSubmittedFinal = roleBadge.tone === "submitted_final";
  const isMutedTier =
    roleBadge.tone === "ai_trash" ||
    roleBadge.tone === "env_dep" ||
    file.archetype === "binary_lib";
  const projectLabel = linkedProj ? linkedProj.short_label || linkedProj.name : null;

  const activatePreviewOrOpen = useCallback(
    (e?: React.MouseEvent) => {
      if (e && (e.ctrlKey || e.metaKey)) {
        void triggerExternalOpenAtPage({
          absPath: file.abs_path,
          relPath: file.rel_path,
          fileId: file.id,
        });
        return;
      }
      const normExt = (file.ext || "").toLowerCase();
      if (normExt === ".pptx") {
        dismissUniversalPeekImmediate();
        onOpenSlides(file.id, 1, file.name);
        return;
      }
      if (file.id || file.rel_path || file.abs_path) {
        dispatchOpenPaginatedPreview({
          fileId: file.id,
          name: file.name,
          relPath: file.rel_path,
          absPath: file.abs_path,
          ext: file.ext,
          projectId: file.project_id,
          projectName: projectLabel,
          initialPage: 1,
          totalPages: file.page_count,
          formatFamily: resolvedFmt.family,
        });
      } else if (file.abs_path) {
        onOpenAction("default_app", { path: file.abs_path });
      }
    },
    [file, projectLabel, resolvedFmt.family, onOpenSlides, onOpenAction]
  );

  return (
    <div
      ref={(el) => registerRowEl(group.canonical.id, el)}
      className="relative isolate h-full"
    >
      {allVersions.length >= 3 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[5px] translate-y-[5px] rounded-[11px] border border-[var(--atlas-border-strong)]/65 bg-[var(--atlas-surface-subtle)] -z-20"
        />
      )}
      {allVersions.length >= 2 && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 translate-x-[2.5px] translate-y-[2.5px] rounded-[11px] border border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface-elevated)] -z-10"
        />
      )}

      <div
        role="button"
        tabIndex={0}
        onMouseEnter={(e) => {
          triggerUniversalPeek(
            {
              fileId: file.id,
              name: file.name,
              relPath: file.rel_path,
              absPath: file.abs_path,
              ext: file.ext,
              sizeBytes: file.size_bytes,
              mtimeIso: file.mtime_iso,
              projectId: file.project_id,
              projectName: linkedProj?.name ?? null,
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
            },
            e.currentTarget
          );
        }}
        onMouseLeave={() => scheduleDismissUniversalPeek()}
        onClick={(e) => {
          if (
            handleAltClickStructure(e, {
              projectId: file.project_id,
              targetFileId: file.id,
              fallbackTitle: linkedProj?.name || file.name,
            })
          ) {
            return;
          }
          onSelect();
        }}
        onDoubleClick={() => {
          const lowExt = (file.ext || "").toLowerCase();
          if (lowExt === ".pptx") {
            onOpenSlides(file.id, 1, file.name);
          } else if (
            resolvedFmt.isVisualThumb ||
            resolvedFmt.isPaginated ||
            [
              ".png",
              ".jpg",
              ".jpeg",
              ".webp",
              ".gif",
              ".bmp",
              ".svg",
              ".tif",
              ".tiff",
              ".psd",
              ".emd",
              ".pdf",
              ".docx",
              ".doc",
            ].includes(lowExt)
          ) {
            activatePreviewOrOpen();
          } else {
            onOpenAction("default_app", { path: file.abs_path });
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            activatePreviewOrOpen();
          }
        }}
        className={`group/ftile relative h-full rounded-[11px] border p-2.5 flex flex-col justify-between gap-2 cursor-pointer select-none transition-all ${
          isHighlighted && jumpPulseActive
            ? "border-amber-400 ring-2 ring-amber-400/75 bg-amber-500/[0.08]"
            : isSelected || isHighlighted
              ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/25"
              : isSubmittedFinal
                ? "border-emerald-500/55 bg-[var(--atlas-surface)] hover:border-emerald-500 hover:shadow-md"
                : isMutedTier
                  ? "border-[var(--atlas-border)] bg-[var(--atlas-surface)]/75 opacity-80 hover:opacity-100"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] hover:shadow-md"
        }`}
      >
        <div
          onClick={(e) => {
            if (e.altKey) return;
            e.stopPropagation();
            onSelect();
            activatePreviewOrOpen(e);
          }}
          className="relative h-[124px] w-full rounded-[8px] bg-[var(--atlas-surface-subtle)]/70 [.dark_&]:bg-[var(--atlas-surface-elevated)]/65 border border-[var(--atlas-border)]/75 flex items-center justify-center p-1.5 overflow-hidden"
        >
          <InlineFileThumb
            fileId={file.id}
            thumbUrl={file.thumb_url}
            name={file.name}
            ext={file.ext}
            relPath={file.rel_path}
            absPath={file.abs_path}
            workspaceId={file.workspace_id}
            projectId={file.project_id}
            inFolderExplorer
            clickableJump={false}
            widthPx={216}
            heightPx={112}
            fitNaturalHeight
            showExtBadge={false}
            fallbackIcon={
              <div className="flex flex-col items-center justify-center gap-1.5">
                <FileTypeGlyph
                  name={file.name}
                  ext={file.ext}
                  relPath={file.rel_path}
                  size={40}
                />
                <span
                  style={{ color: resolvedFmt.accentColor }}
                  className="font-mono text-[9.5px] font-bold tracking-wider"
                >
                  {resolvedFmt.shortTag}
                </span>
              </div>
            }
            className="!rounded-[6px] shadow-xs"
          />

          <div className="absolute left-1.5 bottom-1.5 flex items-center gap-1">
            {resolvedFmt.isPaginated && file.page_count && file.page_count > 0 ? (
              <span className="pointer-events-none px-1.5 py-0.2 rounded font-mono text-[9.5px] font-medium bg-[var(--atlas-surface)]/92 text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border)] shadow-2xs tabular-nums">
                {file.page_count} 页
              </span>
            ) : null}

            {hasMultiVersions && (
              <div
                onClick={(e) => e.stopPropagation()}
                className="inline-flex items-center gap-0.5 px-1 py-0.2 rounded font-mono text-[9.5px] font-semibold bg-[var(--atlas-surface)]/95 text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/45 shadow-xs tabular-nums"
              >
                <button
                  type="button"
                  disabled={safeVerIdx <= 0}
                  onClick={() => setVerIdx((v) => Math.max(0, v - 1))}
                  className="p-0.5 hover:text-[var(--atlas-ink)] disabled:opacity-30"
                  title="上一版本"
                >
                  <ChevronLeft className="w-2.5 h-2.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setFanOpen((v) => !v)}
                  title="点击展开或收拢同组跨格式/历史版本"
                  className="px-0.5 hover:underline"
                >
                  {safeVerIdx + 1}/{allVersions.length} ·{" "}
                  {safeVerIdx === 0 ? stackSummaryLabel : activeEntry.tag}
                </button>
                <button
                  type="button"
                  disabled={safeVerIdx >= allVersions.length - 1}
                  onClick={() =>
                    setVerIdx((v) => Math.min(allVersions.length - 1, v + 1))
                  }
                  className="p-0.5 hover:text-[var(--atlas-ink)] disabled:opacity-30"
                  title="下一版本"
                >
                  <ChevronRight className="w-2.5 h-2.5" />
                </button>
              </div>
            )}
          </div>

          <span
            style={{
              color: resolvedFmt.accentColor,
              backgroundColor: "var(--atlas-surface)",
            }}
            className="pointer-events-none absolute left-1.5 top-1.5 px-1.5 py-0.2 rounded font-mono text-[8.5px] font-bold border border-[var(--atlas-border)]/80 opacity-92 shadow-2xs"
          >
            {resolvedFmt.shortTag}
          </span>

          {/* Hover-Only Top-Right Quick Actions: Project Entries + Structure + Copy + Open */}
          <div
            onClick={(e) => e.stopPropagation()}
            className="absolute top-1.5 right-1.5 flex items-center gap-1 opacity-0 group-hover/ftile:opacity-100 transition-opacity"
          >
            {file.project_id && (
              <IconActionBtn
                size="xs"
                icon={<Layers className="w-3 h-3" />}
                label={
                  linkedProj
                    ? `打开项目条目：${linkedProj.short_label || linkedProj.name}`
                    : "打开项目条目工作区"
                }
                onClick={(e) =>
                  openParentProjectEntriesWorkspace(
                    e,
                    file.project_id!,
                    linkedProj?.name || file.name
                  )
                }
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            )}
            {(file.project_id || file.id) && (
              <StructureTriggerButton
                projectId={file.project_id}
                targetFileId={file.id}
                fallbackTitle={projectLabel || file.name}
                iconOnly
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            )}
            <CopyPathButton
              absPath={file.abs_path}
              relPath={file.rel_path}
              fileId={file.id}
              fileName={file.name}
              workspaceId={file.workspace_id}
              projectId={file.project_id}
              showAtlasFolder={false}
              iconOnly
              className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
            />
            {file.ext.toLowerCase() === ".pptx" ? (
              <IconActionBtn
                size="xs"
                tone="orbit"
                icon={<LanternSlideIcon size={12} />}
                label="逐页浏览 PPT"
                onClick={() => onOpenSlides(file.id, 1, file.name)}
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            ) : (
              <IconActionBtn
                size="xs"
                icon={<ExternalLink className="w-3 h-3" />}
                label="打开原文件"
                onClick={() => onOpenAction("default_app", { path: file.abs_path })}
                className="!w-6 !h-6 !p-0 !bg-[var(--atlas-surface)]/95 shadow-xs"
              />
            )}
          </div>
        </div>

        <div className="space-y-1 min-w-0">
          <div className="flex items-start gap-1.5 min-w-0">
            {isSubmittedFinal ? (
              <span
                className="mt-1 w-2 h-2 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shadow-[0_0_6px_rgba(16,185,129,0.7)] shrink-0"
                title="正式提交定稿"
              />
            ) : group.isConflictGroup ? (
              <AlertTriangle className="mt-0.5 w-3 h-3 text-[var(--atlas-danger)] shrink-0" />
            ) : file.is_canonical || file.review_state === "verified" ? (
              <span
                className="mt-1 w-1.5 h-1.5 rounded-full bg-[var(--atlas-verified)] shrink-0"
                title="当前代表版本"
              />
            ) : null}
            <span className="text-xs font-semibold text-[var(--atlas-ink)] group-hover/ftile:text-[var(--atlas-accent)] line-clamp-2 break-all leading-snug">
              {cleanPreviewText(file.name) || file.name}
            </span>
          </div>

          {fanOpen && hasMultiVersions && (
            <div
              onClick={(e) => e.stopPropagation()}
              className="mt-1 pt-1 border-t border-dashed border-[var(--atlas-border)] space-y-1 max-h-28 overflow-y-auto atlas-thin-scroll"
            >
              {allVersions.map((ver, idx) => {
                const active = idx === safeVerIdx;
                return (
                  <button
                    key={ver.file.id}
                    type="button"
                    onClick={() => setVerIdx(idx)}
                    onDoubleClick={() =>
                      onOpenAction("default_app", { path: ver.file.abs_path })
                    }
                    className={`w-full text-left px-1.5 py-1 rounded text-[10px] flex items-center justify-between gap-1 transition-colors ${
                      active
                        ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                        : "hover:bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)]"
                    }`}
                  >
                    <span className="truncate">{ver.file.name}</span>
                    <span className="font-mono text-[9px] opacity-75 shrink-0">
                      {idx === 0 ? "最新" : ver.tag}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
            {fileDateLabel ? (
              <span
                title={
                  file.mtime_iso
                    ? `修改时间：${formatDateTime(file.mtime_iso)}`
                    : undefined
                }
                className={`inline-flex items-center gap-1 font-mono whitespace-nowrap ${
                  isFileRecent7d
                    ? "text-emerald-700 [.dark_&]:text-emerald-300 font-medium"
                    : "text-[var(--atlas-ink-muted)]"
                }`}
              >
                {isFileRecent7d && (
                  <span
                    className="w-1.5 h-1.5 rounded-full bg-emerald-500 [.dark_&]:bg-emerald-400 shrink-0"
                    aria-hidden="true"
                  />
                )}
                <span>{fileDateLabel}</span>
              </span>
            ) : (
              <span>{formatBytes(file.size_bytes)}</span>
            )}
            <span className="truncate max-w-[90px]">
              {projectLabel ? (
                <span className="text-[var(--atlas-accent)]/90 font-medium">
                  {projectLabel}
                </span>
              ) : (
                formatBytes(file.size_bytes)
              )}
            </span>
          </div>

          {!hasMultiVersions && (group.remoteSiblingTotal > 1 || group.versionGroupId) && (
            <div className="inline-flex items-center gap-1 text-[9.5px] text-[var(--atlas-ink-muted)] tabular-nums">
              <GitBranch className="w-2.5 h-2.5 shrink-0" />
              <span>
                {group.remoteSiblingTotal > 1
                  ? `同组共 ${group.remoteSiblingTotal} 份副本`
                  : "含跨目录同源副本"}
              </span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

export function FolderExplorer({
  workspaces,
  allProjects,
  workspaceGroups,
  activeGroupId = "all",
  reclaimableBytes,
  jumpTarget,
  onOpenOnboarding,
  onOpenProject,
  onOpenAction,
  onOpenSlides,
}: FolderExplorerProps) {
  const isGroupedMode = Boolean(
    workspaceGroups?.mode === "grouped" && workspaceGroups.groups.length > 0
  );

  const allCorpusWorkspaces = useMemo(() => {
    const corp = workspaces.filter(
      (w) => w.kind === "corpus" || w.kind === "external_corpus"
    );
    return corp.length > 0 ? corp : workspaces;
  }, [workspaces]);

  const resolveWorkspaceGroupId = useCallback(
    (ws: WorkspaceRecord | undefined | null): string => {
      if (!ws || !isGroupedMode || !workspaceGroups) return "all";
      if (ws.group_id && workspaceGroups.groups.some((g) => g.id === ws.group_id)) {
        return ws.group_id;
      }
      const normRoot = (ws.root_path || "")
        .trim()
        .replace(/\\/g, "/")
        .replace(/\/+$/, "")
        .toLowerCase();
      for (const grp of workspaceGroups.groups) {
        const hit = (grp.paths ?? []).some(
          (p) =>
            p.trim().replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase() === normRoot
        );
        if (hit) return grp.id;
      }
      return workspaceGroups.groups[0]?.id ?? "all";
    },
    [isGroupedMode, workspaceGroups]
  );

  const getWorkspacesForGroup = useCallback(
    (gid: string): WorkspaceRecord[] => {
      if (!gid || gid === "all" || !isGroupedMode || !workspaceGroups) {
        return allCorpusWorkspaces;
      }
      const grp = workspaceGroups.groups.find((g) => g.id === gid);
      const normPaths = new Set(
        (grp?.paths ?? []).map((p) =>
          p.trim().replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase()
        )
      );
      return allCorpusWorkspaces.filter((w) => {
        if (w.group_id && w.group_id === gid) return true;
        const normRoot = (w.root_path || "")
          .trim()
          .replace(/\\/g, "/")
          .replace(/\/+$/, "")
          .toLowerCase();
        return normPaths.has(normRoot);
      });
    },
    [allCorpusWorkspaces, isGroupedMode, workspaceGroups]
  );

  const [groupFilterId, setGroupFilterId] = useState<string>(() => {
    if (!isGroupedMode || !workspaceGroups) return "all";
    if (
      activeGroupId &&
      activeGroupId !== "all" &&
      workspaceGroups.groups.some((g) => g.id === activeGroupId)
    ) {
      return activeGroupId;
    }
    return workspaceGroups.groups[0]?.id ?? "all";
  });

  const [wsDropdownOpen, setWsDropdownOpen] = useState(false);
  const wsDropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!wsDropdownOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (wsDropdownRef.current && !wsDropdownRef.current.contains(e.target as Node)) {
        setWsDropdownOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setWsDropdownOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [wsDropdownOpen]);

  useEffect(() => {
    if (!isGroupedMode || !workspaceGroups) {
      if (groupFilterId !== "all") setGroupFilterId("all");
      return;
    }
    if (
      groupFilterId === "all" ||
      !workspaceGroups.groups.some((g) => g.id === groupFilterId)
    ) {
      const preferred =
        activeGroupId &&
        activeGroupId !== "all" &&
        workspaceGroups.groups.some((g) => g.id === activeGroupId)
          ? activeGroupId
          : workspaceGroups.groups[0].id;
      setGroupFilterId(preferred);
    }
  }, [groupFilterId, isGroupedMode, workspaceGroups, activeGroupId]);

  const corpusWorkspaces = useMemo(
    () => getWorkspacesForGroup(groupFilterId),
    [getWorkspacesForGroup, groupFilterId]
  );

  const [workspaceId, setWorkspaceId] = useState<string>(
    () => corpusWorkspaces[0]?.id ?? allCorpusWorkspaces[0]?.id ?? ""
  );
  const [workspaceProjects, setWorkspaceProjects] = useState<ProjectSummary[]>([]);
  const [currentPath, setCurrentPath] = useState<string>("");
  const [rootPath, setRootPath] = useState<string>(
    () => corpusWorkspaces[0]?.root_path ?? ""
  );
  const [signalFilter, setSignalFilter] = useState<FolderSignalFilter>("all");
  const [folderViewMode, setFolderViewMode] = usePersistedViewMode(
    "atlas_view_mode_folder",
    "list"
  );
  const [showTreemap, setShowTreemap] = useState(false);
  const [treeNodes, setTreeNodes] = useState<FolderTreeNode[]>([]);
  const [childrenCache, setChildrenCache] = useState<Record<string, FolderTreeNode[]>>({});
  const [expandedDirs, setExpandedDirs] = useState<Record<string, boolean>>({});
  const [files, setFiles] = useState<FileRecord[]>([]);
  const [folderBackendSuites, setFolderBackendSuites] = useState<DataSuiteRecord[]>([]);
  const [totalFiles, setTotalFiles] = useState<number>(0);
  const [loadingMoreFiles, setLoadingMoreFiles] = useState(false);
  const [highlightedFileId, setHighlightedFileId] = useState<string | null>(null);
  const [jumpPulseActive, setJumpPulseActive] = useState(false);
  const jumpPulseTimerRef = useRef<number | null>(null);
  const [selectedRowIdx, setSelectedRowIdx] = useState<number>(-1);
  const [footprint, setFootprint] = useState<FolderFootprintResponse | null>(null);
  const [loadingTree, setLoadingTree] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedClusters, setExpandedClusters] = useState<Record<string, boolean>>({});
  const [expandedDraftIds, setExpandedDraftIds] = useState<Record<string, boolean>>({});
  const pendingJumpNonceRef = useRef<number | null>(null);
  const folderReqSeqRef = useRef<number>(0);
  const activeWorkspaceIdRef = useRef<string>(workspaceId);
  activeWorkspaceIdRef.current = workspaceId;
  const currentPathRef = useRef<string>(currentPath);
  currentPathRef.current = currentPath;
  const jumpTargetRef = useRef(jumpTarget);
  jumpTargetRef.current = jumpTarget;
  const rowElsRef = useRef<Map<string, HTMLDivElement>>(new Map());

  const resetWorkspaceSurface = useCallback((nextRootPath = "") => {
    dismissUniversalPeekImmediate();
    folderReqSeqRef.current += 1;
    currentPathRef.current = "";
    setCurrentPath("");
    setRootPath(nextRootPath);
    setTreeNodes([]);
    setChildrenCache({});
    setExpandedDirs({});
    setFiles([]);
    setFolderBackendSuites([]);
    setTotalFiles(0);
    setHighlightedFileId(null);
    setSelectedRowIdx(-1);
    setExpandedClusters({});
    setExpandedDraftIds({});
    setFootprint(null);
    setError(null);
  }, []);

  const registerRowEl = useCallback((fileId: string, el: HTMLDivElement | null) => {
    if (el) rowElsRef.current.set(fileId, el);
    else rowElsRef.current.delete(fileId);
  }, []);

  const handleToggleCluster = useCallback((groupKey: string) => {
    setExpandedClusters((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }));
  }, []);

  const handleToggleDraft = useCallback((fileId: string) => {
    setExpandedDraftIds((prev) => ({ ...prev, [fileId]: !prev[fileId] }));
  }, []);

  useEffect(() => {
    if (corpusWorkspaces.length === 0) {
      if (workspaceId !== "") {
        activeWorkspaceIdRef.current = "";
        setWorkspaceId("");
        resetWorkspaceSurface("");
      }
      return;
    }
    if (!corpusWorkspaces.some((w) => w.id === workspaceId)) {
      const nextWs = corpusWorkspaces[0];
      activeWorkspaceIdRef.current = nextWs.id;
      resetWorkspaceSurface(nextWs.root_path);
      setWorkspaceId(nextWs.id);
    }
  }, [corpusWorkspaces, workspaceId, resetWorkspaceSurface]);

  // Fetch all projects belonging to the currently selected physical workspace so `打开项目条目` & badges
  // resolve accurately even when OverviewDeck is strictly isolated to another workspace group.
  useEffect(() => {
    if (!workspaceId) {
      setWorkspaceProjects([]);
      return;
    }
    let cancelled = false;
    atlasApi
      .getProjects({ workspace_id: workspaceId, domain: "all", sort: "s_main" })
      .then((res) => {
        if (!cancelled) setWorkspaceProjects(res.items);
      })
      .catch(() => {
        if (!cancelled) setWorkspaceProjects([]);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  const projectMap = useMemo(() => {
    const map = new Map<string, ProjectSummary>();
    for (const p of allProjects) map.set(p.id, p);
    for (const p of workspaceProjects) map.set(p.id, p);
    return map;
  }, [allProjects, workspaceProjects]);

  const activeWorkspace = useMemo(
    () => workspaces.find((w) => w.id === workspaceId) ?? null,
    [workspaces, workspaceId]
  );

  const loadRootAndFootprint = useCallback(
    async (wsId: string, skipRootFileList = false) => {
      const reqSeq = !skipRootFileList ? ++folderReqSeqRef.current : folderReqSeqRef.current;
      if (!skipRootFileList) {
        setLoadingTree(true);
        setError(null);
      }
      try {
        const [treeRes, fpRes] = await Promise.all([
          atlasApi.getFolderTree({ workspace_id: wsId, path: "", depth: 2 }),
          atlasApi.getFolderFootprint({ workspace_id: wsId, max_depth: 3 }).catch(() => null),
        ]);
        if (activeWorkspaceIdRef.current !== wsId) return;
        const effectiveRootNodes: FolderTreeNode[] =
          treeRes.nodes.length > 0
            ? treeRes.nodes
            : (fpRes?.tree?.children ?? []).map((ch) => ({
                rel_path: ch.rel_path,
                name: ch.name,
                file_count: ch.file_count ?? 0,
                size_bytes: ch.size_bytes ?? 0,
                last_modified_at: null,
                project_id: ch.project_id ?? null,
                dominant_ext: "",
                has_children: Boolean(ch.children && ch.children.length > 0),
                clutter_flags: [],
              }));
        setRootPath(treeRes.root_path);
        setTreeNodes(effectiveRootNodes);
        const cache: Record<string, FolderTreeNode[]> = { "": effectiveRootNodes };
        const collect = (list: FolderTreeNode[]) => {
          for (const n of list) {
            if (n.children) {
              cache[n.rel_path] = n.children;
              collect(n.children);
            }
          }
        };
        collect(effectiveRootNodes);
        // Merge without clobbering deeper folder nodes fetched within THIS same workspace!
        setChildrenCache((prev) => ({ ...cache, ...prev, "": effectiveRootNodes }));
        setFootprint(fpRes);

        if (
          !skipRootFileList &&
          folderReqSeqRef.current === reqSeq &&
          currentPathRef.current === ""
        ) {
          setFiles(treeRes.files);
          setFolderBackendSuites(treeRes.data_suites ?? []);
          setTotalFiles(treeRes.total_files ?? treeRes.files.length);
          setSelectedRowIdx(-1);
        }
      } catch (err) {
        if (
          !skipRootFileList &&
          activeWorkspaceIdRef.current === wsId &&
          folderReqSeqRef.current === reqSeq
        ) {
          setError(err instanceof Error ? err.message : "加载物理目录树失败");
        }
      } finally {
        if (
          !skipRootFileList &&
          activeWorkspaceIdRef.current === wsId &&
          folderReqSeqRef.current === reqSeq
        ) {
          setLoadingTree(false);
        }
      }
    },
    []
  );

  useEffect(() => {
    if (!workspaceId) {
      resetWorkspaceSurface("");
      return;
    }
    const activeJump = jumpTargetRef.current;
    const isUnconsumedJump = Boolean(
      activeJump && activeJump.nonce !== pendingJumpNonceRef.current
    );
    const normJumpPath = (activeJump?.relPath || "")
      .replace(/\\/g, "/")
      .replace(/^\/+|\/+$/g, "");
    const hasActiveSubfolderJump = Boolean(
      isUnconsumedJump &&
        activeJump &&
        (!activeJump.workspaceId || activeJump.workspaceId === workspaceId) &&
        normJumpPath !== ""
    );
    if (!hasActiveSubfolderJump) {
      const wsMeta = workspaces.find((w) => w.id === workspaceId);
      resetWorkspaceSurface(wsMeta?.root_path ?? "");
    } else {
      setTreeNodes([]);
      setChildrenCache({});
      setExpandedDirs({});
      setFootprint(null);
    }
    void loadRootAndFootprint(workspaceId, hasActiveSubfolderJump);
  }, [workspaceId, loadRootAndFootprint, resetWorkspaceSurface, workspaces]);

  const selectFolder = useCallback(
    async (
      relPath: string,
      overrideWorkspaceId?: string,
      opts?: { recordHistory?: boolean }
    ) => {
      dismissUniversalPeekImmediate();
      const ws = overrideWorkspaceId || workspaceId;
      if (!ws) return;
      const normalized = relPath.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
      if (opts?.recordHistory && (normalized !== currentPathRef.current || ws !== workspaceId)) {
        pushAtlasHistorySnapshot(undefined, { crossView: false });
      }
      const reqSeq = ++folderReqSeqRef.current;
      currentPathRef.current = normalized;
      setCurrentPath(normalized);
      setSelectedRowIdx(-1);
      setLoadingTree(true);
      setError(null);
      try {
        const res = await atlasApi.getFolderTree({
          workspace_id: ws,
          path: normalized,
          depth: 2,
          files_offset: 0,
          files_limit: 300,
        });
        if (activeWorkspaceIdRef.current !== ws || folderReqSeqRef.current !== reqSeq) return;
        setRootPath(res.root_path);
        if (normalized === "") {
          setTreeNodes(res.nodes);
        }
        setFiles(res.files);
        setFolderBackendSuites(res.data_suites ?? []);
        setTotalFiles(res.total_files ?? res.files.length);
        setChildrenCache((prev) => {
          const next = { ...prev, [normalized]: res.nodes };
          for (const n of res.nodes) {
            if (n.children) next[n.rel_path] = n.children;
          }
          return next;
        });
        if (normalized) {
          const parts = normalized.split(/[\\/]/).filter(Boolean);
          const toExpand: Record<string, boolean> = {};
          let acc = "";
          for (const part of parts) {
            acc = acc ? `${acc}/${part}` : part;
            toExpand[acc] = true;
          }
          setExpandedDirs((prev) => ({ ...prev, ...toExpand }));
        }
      } catch (err) {
        if (activeWorkspaceIdRef.current === ws && folderReqSeqRef.current === reqSeq) {
          setError(err instanceof Error ? err.message : "读取目录失败");
        }
      } finally {
        if (activeWorkspaceIdRef.current === ws && folderReqSeqRef.current === reqSeq) {
          setLoadingTree(false);
        }
      }
    },
    [workspaceId]
  );

  const loadMoreFolderFiles = useCallback(async () => {
    if (loadingMoreFiles || files.length >= totalFiles) return;
    setLoadingMoreFiles(true);
    try {
      const res = await atlasApi.getFolderTree({
        workspace_id: workspaceId,
        path: currentPath,
        depth: 1,
        files_offset: files.length,
        files_limit: 300,
      });
      setTotalFiles(
        res.total_files ?? Math.max(totalFiles, files.length + res.files.length)
      );
      setFiles((prev) => {
        const seen = new Set(prev.map((f) => f.id));
        const extra = res.files.filter((f) => !seen.has(f.id));
        return [...prev, ...extra];
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载更多文件失败");
    } finally {
      setLoadingMoreFiles(false);
    }
  }, [loadingMoreFiles, files.length, totalFiles, workspaceId, currentPath]);

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === pendingJumpNonceRef.current) return;
    pendingJumpNonceRef.current = jumpTarget.nonce;
    const targetWs = jumpTarget.workspaceId || workspaceId;
    if (targetWs && targetWs !== workspaceId) {
      const targetWsObj = allCorpusWorkspaces.find((w) => w.id === targetWs);
      if (isGroupedMode && targetWsObj) {
        const targetGrp = resolveWorkspaceGroupId(targetWsObj);
        if (targetGrp && targetGrp !== groupFilterId) {
          setGroupFilterId(targetGrp);
        }
      }
      activeWorkspaceIdRef.current = targetWs;
      setWorkspaceId(targetWs);
    }
    if (jumpTarget.highlightFileId || jumpTarget.highlightFileName) {
      setSignalFilter("all");
      setJumpPulseActive(true);
      if (jumpPulseTimerRef.current !== null) {
        window.clearTimeout(jumpPulseTimerRef.current);
      }
      jumpPulseTimerRef.current = window.setTimeout(() => {
        jumpPulseTimerRef.current = null;
        setJumpPulseActive(false);
      }, 2500);
    }
    setHighlightedFileId(jumpTarget.highlightFileId ?? null);
    void selectFolder(jumpTarget.relPath || "", targetWs);
  }, [
    jumpTarget,
    workspaceId,
    selectFolder,
    groupFilterId,
    allCorpusWorkspaces,
    isGroupedMode,
    resolveWorkspaceGroupId,
  ]);

  // Register FolderExplorer slice with Full-Fidelity UI State History
  const folderSliceRef = useRef({
    workspaceId,
    currentPath,
    signalFilter,
    folderViewMode,
    showTreemap,
    expandedDirs,
    highlightedFileId,
  });
  folderSliceRef.current = {
    workspaceId,
    currentPath,
    signalFilter,
    folderViewMode,
    showTreemap,
    expandedDirs,
    highlightedFileId,
  };

  useEffect(() => {
    return registerUiStateProvider("folderExplorer", {
      capture: () => ({ ...folderSliceRef.current }),
      restore: (saved: Partial<typeof folderSliceRef.current>) => {
        if (!saved) return;
        setSignalFilter(saved.signalFilter ?? "all");
        if (saved.folderViewMode === "list" || saved.folderViewMode === "grid") {
          setFolderViewMode(saved.folderViewMode as ListGridViewMode);
        }
        setShowTreemap(Boolean(saved.showTreemap));
        setExpandedDirs(saved.expandedDirs ?? {});
        setHighlightedFileId(saved.highlightedFileId ?? null);
        if (saved.workspaceId && saved.workspaceId !== folderSliceRef.current.workspaceId) {
          const savedWsObj = allCorpusWorkspaces.find((w) => w.id === saved.workspaceId);
          if (isGroupedMode && savedWsObj) {
            setGroupFilterId(resolveWorkspaceGroupId(savedWsObj));
          }
          setWorkspaceId(saved.workspaceId);
        }
        if (
          saved.currentPath !== folderSliceRef.current.currentPath ||
          saved.workspaceId !== folderSliceRef.current.workspaceId
        ) {
          void selectFolder(saved.currentPath || "", saved.workspaceId);
        }
      },
      describeLocation: () => {
        const p = folderSliceRef.current.currentPath;
        if (!p) return "文件夹：根目录";
        const parts = p.split("/").filter(Boolean);
        return `文件夹：${parts.slice(-2).join("/")}`;
      },
    });
  }, [
    selectFolder,
    setFolderViewMode,
    allCorpusWorkspaces,
    isGroupedMode,
    resolveWorkspaceGroupId,
  ]);

  useEffect(() => {
    return () => {
      if (jumpPulseTimerRef.current !== null) {
        window.clearTimeout(jumpPulseTimerRef.current);
      }
    };
  }, []);

  const toggleExpandDir = async (node: FolderTreeNode) => {
    const nextOpen = !expandedDirs[node.rel_path];
    setExpandedDirs((prev) => ({ ...prev, [node.rel_path]: nextOpen }));
    if (nextOpen && !childrenCache[node.rel_path] && node.has_children) {
      try {
        const res = await atlasApi.getFolderTree({
          workspace_id: workspaceId,
          path: node.rel_path,
          depth: 2,
        });
        setChildrenCache((prev) => ({ ...prev, [node.rel_path]: res.nodes }));
      } catch {
        // Silent
      }
    }
  };

  const {
    folderSuites,
    groupedFiles,
    rawFilteredCount,
    collapsedHistoryCount,
    collapsedCrossFormatCount,
  } = useMemo(() => {
    const hashCounts = new Map<string, number>();
    for (const f of files) {
      const h = (f.full_sha256 || f.content_hash || "").trim();
      if (h) {
        hashCounts.set(h, (hashCounts.get(h) ?? 0) + 1);
      }
    }

    const filtered = files.filter((f) => {
      const h = (f.full_sha256 || f.content_hash || "").trim();
      const isDup = Boolean(h && (hashCounts.get(h) ?? 0) > 1);
      return matchesSignalFilter(f, signalFilter, isDup);
    });

    const { suites: resolvedSuites, singleFiles } = partitionFilesIntoSuitesAndSingles(
      filtered,
      signalFilter === "clutter" ? null : folderBackendSuites
    );

    const groups = groupFolderFilesWithFamilies(singleFiles);
    const collapsedCount = groups.reduce((acc, g) => acc + g.history.length, 0);
    const crossFmtCount = groups.reduce((acc, g) => acc + g.crossFormatCount, 0);

    return {
      folderSuites: resolvedSuites,
      groupedFiles: groups,
      rawFilteredCount: filtered.length,
      collapsedHistoryCount: collapsedCount,
      collapsedCrossFormatCount: crossFmtCount,
    };
  }, [files, signalFilter, folderBackendSuites]);

  const activeFolderProject = useMemo(() => {
    const countByPid = new Map<string, number>();
    for (const f of files) {
      if (f.project_id) {
        countByPid.set(f.project_id, (countByPid.get(f.project_id) ?? 0) + 1);
      }
    }
    let bestPid: string | null = null;
    let bestCount = 0;
    for (const [pid, cnt] of countByPid) {
      if (cnt > bestCount) {
        bestPid = pid;
        bestCount = cnt;
      }
    }
    if (!bestPid && currentPath) {
      const allCachedNodes = Object.values(childrenCache).flat();
      const matchedNode = allCachedNodes.find((n) => n.rel_path === currentPath);
      if (matchedNode?.project_id) bestPid = matchedNode.project_id;
    }
    return bestPid ? projectMap.get(bestPid) ?? null : null;
  }, [files, currentPath, childrenCache, projectMap]);

  // R10: Smoothly scroll jumped/highlighted file row to center viewport once directory rows render
  useEffect(() => {
    if (loadingTree) return;
    let targetEl: HTMLDivElement | null = null;
    if (highlightedFileId) {
      targetEl = rowElsRef.current.get(highlightedFileId) ?? null;
      if (!targetEl) {
        const parentGroup = groupedFiles.find((g) =>
          g.history.some((h) => h.file.id === highlightedFileId)
        );
        if (parentGroup) {
          targetEl = rowElsRef.current.get(parentGroup.canonical.id) ?? null;
        }
      }
    }
    if (!targetEl && jumpTarget?.highlightFileName) {
      const lowerName = jumpTarget.highlightFileName.toLowerCase();
      const matchedGroup = groupedFiles.find(
        (g) =>
          g.canonical.name.toLowerCase() === lowerName ||
          g.history.some((h) => h.file.name.toLowerCase() === lowerName)
      );
      if (matchedGroup) {
        targetEl = rowElsRef.current.get(matchedGroup.canonical.id) ?? null;
      }
    }
    if (targetEl) {
      const el = targetEl;
      window.requestAnimationFrame(() => {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    }
  }, [loadingTree, highlightedFileId, jumpTarget?.highlightFileName, groupedFiles]);

  // Keyboard ↑ / ↓ skimming with instant live Peek + Ctrl+C to copy selected file's path + Enter to open!
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        target?.isContentEditable
      ) {
        return;
      }
      // Do not hijack when a modal/drawer/structure dialog is open
      if (document.querySelector("[aria-label='课题深度抽屉'], [role='dialog']")) {
        return;
      }
      if (groupedFiles.length === 0) return;

      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const nextIdx =
          e.key === "ArrowDown"
            ? Math.min(groupedFiles.length - 1, selectedRowIdx + 1)
            : Math.max(0, selectedRowIdx <= 0 ? 0 : selectedRowIdx - 1);
        setSelectedRowIdx(nextIdx);
        const f = groupedFiles[nextIdx]?.canonical;
        if (f) {
          const rowEl = rowElsRef.current.get(f.id) ?? null;
          rowEl?.scrollIntoView({ block: "nearest" });
          const proj = f.project_id ? projectMap.get(f.project_id) : null;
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
                projectId: f.project_id,
                projectName: proj?.name ?? null,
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
          selectedRowIdx >= 0 ? groupedFiles[selectedRowIdx]?.canonical : null;
        if (selFile?.abs_path) {
          e.preventDefault();
          void copyToClipboard(selFile.abs_path).then((ok) => {
            if (ok) dispatchCopyPathToast(selFile.abs_path);
          });
        }
      } else if (e.key === "Enter" && selectedRowIdx >= 0) {
        const selFile = groupedFiles[selectedRowIdx]?.canonical;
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
  }, [groupedFiles, selectedRowIdx, projectMap, onOpenSlides, onOpenAction]);

  const breadcrumbs = useMemo(() => {
    if (!currentPath) return [];
    const segs = currentPath.split(/[\\/]/).filter(Boolean);
    const out: Array<{ label: string; relPath: string }> = [];
    let acc = "";
    for (const seg of segs) {
      acc = acc ? `${acc}/${seg}` : seg;
      out.push({ label: seg, relPath: acc });
    }
    return out;
  }, [currentPath]);

  const currentAbsDir = useMemo(() => {
    if (!currentPath) return rootPath;
    const cleanRoot = rootPath.replace(/[\\/]+$/, "");
    return `${cleanRoot}\\${currentPath.replace(/\//g, "\\")}`;
  }, [rootPath, currentPath]);

  const currentSubfolders = useMemo(
    () => childrenCache[currentPath] ?? (currentPath === "" ? treeNodes : []),
    [childrenCache, currentPath, treeNodes]
  );

  const renderTreeNodes = (nodes: FolderTreeNode[], depth = 0): React.ReactNode => {
    return nodes.map((node) => {
      const isSelected = currentPath === node.rel_path;
      const isExpanded = Boolean(expandedDirs[node.rel_path]);
      const subNodes = childrenCache[node.rel_path] ?? node.children ?? [];
      const linkedProject = node.project_id ? projectMap.get(node.project_id) : null;
      const hasClutter = node.clutter_flags && node.clutter_flags.length > 0;

      return (
        <div key={node.rel_path}>
          <div
            style={{ paddingLeft: `${depth * 14 + 8}px` }}
            className={`group flex items-center gap-1.5 pr-2 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs cursor-pointer transition-colors min-w-0 overflow-hidden ${
              isSelected
                ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-ink)] font-medium"
                : "text-[var(--atlas-ink-secondary)] hover:bg-[var(--atlas-surface-elevated)] hover:text-[var(--atlas-ink)]"
            }`}
          >
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                void toggleExpandDir(node);
              }}
              className="p-0.5 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] shrink-0"
              aria-label="展开或收起子目录"
            >
              {node.has_children ? (
                isExpanded ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )
              ) : (
                <span className="inline-block w-3.5" />
              )}
            </button>

            <button
              type="button"
              onClick={(e) => {
                if (
                  linkedProject &&
                  handleAltClickStructure(e, {
                    projectId: linkedProject.id,
                    fallbackTitle: linkedProject.name,
                  })
                ) {
                  return;
                }
                void selectFolder(node.rel_path, undefined, { recordHistory: true });
              }}
              title={node.rel_path || node.name}
              className="flex items-center gap-1.5 min-w-0 flex-1 text-left overflow-hidden"
            >
              {isSelected ? (
                <FolderOpen className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
              ) : (
                <Folder className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] shrink-0" />
              )}
              <span className="truncate flex-1 min-w-0">{node.name}</span>
              {hasClutter && (
                <span
                  className="w-1.5 h-1.5 rounded-full bg-[var(--atlas-orbit)] shrink-0"
                  title={`包含重复或同步冲突文件: ${node.clutter_flags.join(", ")}`}
                />
              )}
            </button>

            {linkedProject && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  if (
                    handleAltClickStructure(e, {
                      projectId: linkedProject.id,
                      fallbackTitle: linkedProject.name,
                    })
                  ) {
                    return;
                  }
                  onOpenProject(linkedProject.id);
                }}
                className="hidden xl:inline-flex items-center px-1.5 py-0.5 rounded text-[9.5px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)] shrink-0 max-w-[104px] truncate"
                title={`打开项目：${linkedProject.name}`}
              >
                <span className="truncate">
                  {linkedProject.short_label || linkedProject.name}
                </span>
              </button>
            )}

            <span className="text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)] shrink-0 whitespace-nowrap">
              {formatBytes(node.size_bytes)}
            </span>
          </div>

          {isExpanded && subNodes.length > 0 && (
            <div>{renderTreeNodes(subNodes, depth + 1)}</div>
          )}
        </div>
      );
    });
  };

  return (
    <div className="space-y-4">
      {/* Top Toolbar */}
      <div className="atlas-elevated-panel flex flex-wrap items-center justify-between gap-3 rounded-[var(--atlas-radius-md)] px-4 py-3">
        <div className="flex flex-wrap items-center gap-2.5 min-w-0">
          <div className="flex items-center gap-1.5 text-xs text-[var(--atlas-ink-muted)] shrink-0">
            <HardDrive className="w-4 h-4 text-[var(--atlas-accent)]" />
            <span className="font-medium text-[var(--atlas-ink)]">物理工作区</span>
          </div>

          {isGroupedMode && workspaceGroups && (
            <div
              role="tablist"
              aria-label="切换工作区分组"
              className="inline-flex flex-wrap items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-xs"
            >
              {workspaceGroups.groups.map((grp) => {
                const isActiveGrp = groupFilterId === grp.id;
                return (
                  <button
                    key={grp.id}
                    type="button"
                    role="tab"
                    aria-selected={isActiveGrp}
                    onClick={() => {
                      if (isActiveGrp) return;
                      pushAtlasHistorySnapshot(undefined, { crossView: false });
                      setWsDropdownOpen(false);
                      setGroupFilterId(grp.id);
                      const grpWorkspaces = getWorkspacesForGroup(grp.id);
                      const nextWs = grpWorkspaces[0];
                      if (nextWs) {
                        activeWorkspaceIdRef.current = nextWs.id;
                        resetWorkspaceSurface(nextWs.root_path);
                        setWorkspaceId(nextWs.id);
                      } else {
                        activeWorkspaceIdRef.current = "";
                        resetWorkspaceSurface("");
                        setWorkspaceId("");
                      }
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full transition-colors whitespace-nowrap ${
                      isActiveGrp
                        ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-semibold border border-[var(--atlas-border-strong)] shadow-2xs"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] border border-transparent"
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
            </div>
          )}

          <div className="flex items-center gap-1.5 min-w-0">
            {corpusWorkspaces.length === 0 ? (
              <span className="inline-flex items-center text-xs rounded-[var(--atlas-radius-sm)] px-2.5 py-1.5 border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]">
                {isGroupedMode ? "该分组暂无物理工作区" : "暂无已添加的工作区"}
              </span>
            ) : corpusWorkspaces.length === 1 ? (
              <div
                className="inline-flex items-center gap-1.5 text-xs rounded-[var(--atlas-radius-sm)] px-2.5 py-1.5 border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink)] min-w-0"
                title={corpusWorkspaces[0].root_path || corpusWorkspaces[0].label}
              >
                <span className="font-medium truncate max-w-[260px]">
                  {corpusWorkspaces[0].label}
                </span>
                <span className="text-[11px] font-mono tabular-nums text-[var(--atlas-ink-muted)] whitespace-nowrap">
                  {formatNumber(corpusWorkspaces[0].file_count)} 文件 · {formatBytes(corpusWorkspaces[0].total_bytes)}
                </span>
              </div>
            ) : (
              <div ref={wsDropdownRef} className="relative">
                <button
                  type="button"
                  onClick={() => setWsDropdownOpen((v) => !v)}
                  aria-label="选择物理工作区"
                  aria-expanded={wsDropdownOpen}
                  aria-haspopup="listbox"
                  className="inline-flex items-center gap-2 text-xs rounded-[var(--atlas-radius-sm)] px-2.5 py-1.5 border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] focus:outline-none focus:border-[var(--atlas-accent)] transition-colors"
                >
                  <span className="font-medium truncate max-w-[240px]">
                    {activeWorkspace?.label ?? corpusWorkspaces[0].label}
                  </span>
                  <span className="text-[11px] font-mono tabular-nums text-[var(--atlas-ink-muted)] whitespace-nowrap">
                    {formatNumber((activeWorkspace ?? corpusWorkspaces[0]).file_count)} 文件 ·{" "}
                    {formatBytes((activeWorkspace ?? corpusWorkspaces[0]).total_bytes)}
                  </span>
                  <ChevronDown
                    className={`w-3.5 h-3.5 text-[var(--atlas-ink-muted)] shrink-0 transition-transform ${
                      wsDropdownOpen ? "rotate-180" : ""
                    }`}
                  />
                </button>

                {wsDropdownOpen && (
                  <div
                    role="listbox"
                    aria-label="物理工作区列表"
                    className="absolute left-0 top-full mt-1.5 z-40 min-w-[280px] max-w-[400px] rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] [.dark_&]:bg-slate-900 shadow-lg p-1"
                  >
                    {corpusWorkspaces.map((ws) => {
                      const selected = ws.id === workspaceId;
                      return (
                        <button
                          key={ws.id}
                          type="button"
                          role="option"
                          aria-selected={selected}
                          onClick={() => {
                            setWsDropdownOpen(false);
                            if (ws.id === workspaceId) return;
                            pushAtlasHistorySnapshot(undefined, { crossView: false });
                            activeWorkspaceIdRef.current = ws.id;
                            resetWorkspaceSurface(ws.root_path ?? "");
                            setWorkspaceId(ws.id);
                          }}
                          className={`w-full flex items-center justify-between gap-3 px-2.5 py-2 rounded-[var(--atlas-radius-sm)] text-left text-xs transition-colors ${
                            selected
                              ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-ink)] font-medium"
                              : "text-[var(--atlas-ink-secondary)] hover:bg-[var(--atlas-surface-elevated)] hover:text-[var(--atlas-ink)]"
                          }`}
                        >
                          <div className="min-w-0 flex-1">
                            <div className="truncate">{ws.label}</div>
                            <div className="text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)] truncate">
                              {formatNumber(ws.file_count)} 文件 · {formatBytes(ws.total_bytes)}
                            </div>
                          </div>
                          {selected && (
                            <Check className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {onOpenOnboarding && (
              <IconActionBtn
                icon={<Plus className="w-3.5 h-3.5" />}
                label="添加或管理物理工作区"
                tooltipSide="bottom"
                onClick={onOpenOnboarding}
                className="!w-7 !h-7 !rounded-[var(--atlas-radius-sm)] shrink-0"
              />
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-1.5 rounded-full p-1 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
            {SIGNAL_FILTERS.map((f) => {
              const active = signalFilter === f.id;
              return (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setSignalFilter(f.id)}
                  className={`relative px-2.5 py-1 rounded-full text-xs whitespace-nowrap transition-colors ${
                    active
                      ? "text-[var(--atlas-ink)] font-medium"
                      : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                  }`}
                >
                  {active && (
                    <motion.span
                      layoutId="folder-signal-pill"
                      transition={{ type: "spring", stiffness: 380, damping: 30 }}
                      className="absolute inset-0 rounded-full bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)]"
                    />
                  )}
                  <span className="relative z-10">{f.label}</span>
                </button>
              );
            })}
          </div>

          <UsageHelpPopover
            items={[
              "↑ / ↓ 键快速浏览文件并联动大图预览",
              "Ctrl + C 复制选中文件的完整路径",
              "Enter 或双击文件行直接用默认程序打开",
              "Alt + 点击任意文件查看在项目中的位置",
              "左侧目录树圆点标记含冲突或重复副本的路径",
            ]}
          />
        </div>
      </div>

      {/* Collapsible Disk Footprint Bar */}
      {footprint && (
        <section className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] overflow-hidden">
          <div className="px-4 py-2 flex flex-wrap items-center justify-between gap-2 bg-[var(--atlas-surface-elevated)]/45">
            <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums">
              <BarChart3 className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
              <span className="font-semibold text-[var(--atlas-ink)]">磁盘空间透视</span>
              <span className="text-[var(--atlas-ink-muted)]">·</span>
              <span className="text-[var(--atlas-ink-secondary)]">
                <strong className="font-mono text-[var(--atlas-ink)]">
                  {formatBytes(footprint.total_bytes)}
                </strong>{" "}
                活跃 ({formatNumber(footprint.total_files)} 文件)
              </span>
              {reclaimableBytes !== undefined && reclaimableBytes > 0 && (
                <>
                  <span className="text-[var(--atlas-ink-muted)]">/</span>
                  <span className="font-mono text-[var(--atlas-orbit)] font-medium">
                    {formatBytes(reclaimableBytes)} 可清理空间
                  </span>
                </>
              )}
            </div>

            <IconActionBtn
              active={showTreemap}
              aria-expanded={showTreemap}
              icon={
                showTreemap ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <BarChart3 className="w-3.5 h-3.5" />
                )
              }
              label={showTreemap ? "收起空间树图" : "展开空间树图"}
              onClick={() => setShowTreemap((v) => !v)}
            />
          </div>

          {showTreemap && (
            <div className="p-4 border-t border-[var(--atlas-border)] space-y-2">
              <FootprintTreemap
                footprint={footprint}
                onSelectPath={(p) =>
                  void selectFolder(p, undefined, { recordHistory: true })
                }
              />
            </div>
          )}
        </section>
      )}

      {error && (
        <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] px-4 py-3 text-xs text-[var(--atlas-danger)]">
          {error}
        </div>
      )}

      {/* Split Pane: Directory Tree (Left) + Next-Gen Visual File Inspector (Right) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        <aside className="atlas-elevated-panel lg:col-span-4 rounded-[var(--atlas-radius-md)] overflow-hidden">
          <div className="px-3.5 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() =>
                void selectFolder("", undefined, { recordHistory: true })
              }
              className="text-xs font-semibold text-[var(--atlas-ink)] hover:text-[var(--atlas-accent)] truncate"
              title={rootPath}
            >
              {activeWorkspace?.label || "当前工作区"}
            </button>
          </div>

          <div
            data-atlas-scroll-id="folder-tree-sidebar"
            className="atlas-thin-scroll p-2 max-h-[640px] overflow-y-auto space-y-0.5"
          >
            {loadingTree && treeNodes.length === 0 ? (
              <GeometricSkeleton rows={4} />
            ) : treeNodes.length === 0 ? (
              <div className="py-8 text-center space-y-2.5 text-xs text-[var(--atlas-ink-muted)]">
                <div>{corpusWorkspaces.length === 0 ? "尚未添加本地工作区目录" : "暂无子目录数据"}</div>
                {corpusWorkspaces.length === 0 && onOpenOnboarding && (
                  <button
                    type="button"
                    onClick={onOpenOnboarding}
                    className="inline-flex items-center gap-1 px-3 py-1 rounded-[var(--atlas-radius-sm)] text-xs font-medium bg-[var(--atlas-accent)] text-white hover:opacity-90"
                  >
                    打开目录初始化向导
                  </button>
                )}
              </div>
            ) : (
              renderTreeNodes(treeNodes)
            )}
          </div>
        </aside>

        <section className="atlas-elevated-panel lg:col-span-8 rounded-[var(--atlas-radius-md)] overflow-hidden">
          {/* Breadcrumb + One-Click Copy Current Directory Path + Explorer/VSCode */}
          <div className="px-4 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1 text-xs min-w-0">
              <button
                type="button"
                onClick={() =>
                  void selectFolder("", undefined, { recordHistory: true })
                }
                className={`px-1.5 py-0.5 rounded hover:bg-[var(--atlas-surface)] ${
                  currentPath === ""
                    ? "font-semibold text-[var(--atlas-ink)]"
                    : "text-[var(--atlas-ink-secondary)]"
                }`}
              >
                根目录
              </button>
              {breadcrumbs.map((bc) => (
                <span key={bc.relPath} className="inline-flex items-center gap-1">
                  <ChevronRight className="w-3 h-3 text-[var(--atlas-ink-muted)]" />
                  <button
                    type="button"
                    onClick={() =>
                      void selectFolder(bc.relPath, undefined, { recordHistory: true })
                    }
                    className={`px-1.5 py-0.5 rounded hover:bg-[var(--atlas-surface)] truncate max-w-[180px] ${
                      currentPath === bc.relPath
                        ? "font-semibold text-[var(--atlas-accent)]"
                        : "text-[var(--atlas-ink-secondary)]"
                    }`}
                  >
                    {bc.label}
                  </button>
                </span>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-1 shrink-0">
              {activeFolderProject && (
                <IconActionBtn
                  icon={<Layers className="w-3.5 h-3.5" />}
                  label={`打开项目条目：${activeFolderProject.short_label || activeFolderProject.name}`}
                  onClick={(e) =>
                    openParentProjectEntriesWorkspace(
                      e,
                      activeFolderProject.id,
                      activeFolderProject.name
                    )
                  }
                />
              )}
              <CopyPathButton
                absPath={currentAbsDir}
                showAtlasFolder={false}
                label="复制当前目录路径"
                explorerKind="explorer_dir"
              />
              <IconActionBtn
                icon={<Code2 className="w-3.5 h-3.5" />}
                label="在 VS Code 打开当前目录"
                onClick={() => onOpenAction("vscode", { path: currentAbsDir })}
              />
            </div>
          </div>

          {/* Count Summary + List / Icon Grid Toggle */}
          <div className="px-4 py-2 border-b border-[var(--atlas-border)] flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--atlas-ink-muted)]">
            <div className="flex flex-wrap items-center gap-2.5">
              <span>
                当前目录 {formatNumber(rawFilteredCount)} 项文件
                {currentSubfolders.length > 0 && (
                  <span> · {formatNumber(currentSubfolders.length)} 个子文件夹</span>
                )}
                {totalFiles > files.length && (
                  <span className="ml-1 font-mono text-[var(--atlas-orbit)]">
                    （已加载 {formatNumber(files.length)} / {formatNumber(totalFiles)}）
                  </span>
                )}
              </span>
              {loadingTree && files.length > 0 && (
                <span className="inline-flex items-center gap-1 text-[10.5px] text-[var(--atlas-accent)]">
                  <Loader2 className="w-3 h-3 animate-spin" />
                  <span>正在加载目录…</span>
                </span>
              )}
              {collapsedHistoryCount > 0 && !loadingTree && (
                <span className="px-2 py-0.5 rounded-full bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium">
                  {collapsedCrossFormatCount > 0
                    ? `已折叠 ${collapsedHistoryCount} 份跨格式/旧版/副本`
                    : `已折叠 ${collapsedHistoryCount} 个旧版本/重复副本`}
                </span>
              )}
            </div>

            <UniversalViewModeToggle
              value={folderViewMode}
              onChange={setFolderViewMode}
            />
          </div>

          {/* Memoized File Rows or Folder + File Icon Grid */}
          <div
            aria-busy={loadingTree}
            className={`${
              folderViewMode === "list" ? "divide-y divide-[var(--atlas-border)]" : ""
            } min-h-[560px] transition-opacity duration-150 ${
              loadingTree && files.length > 0 ? "opacity-45 pointer-events-none" : "opacity-100"
            }`}
          >
            {loadingTree && files.length === 0 && currentSubfolders.length === 0 ? (
              <div className="p-4">
                <GeometricSkeleton rows={5} />
              </div>
            ) : folderSuites.length === 0 &&
              groupedFiles.length === 0 &&
              currentSubfolders.length === 0 ? (
              <div className="p-6">
                <EmptyGeometry
                  title="该目录在当前过滤条件下无文件"
                  subtitle={
                    signalFilter === "core"
                      ? "可切换至“全部”查看子目录中的原始数据、草稿或依赖文件。"
                      : "可从左侧目录树进入下级子目录。"
                  }
                />
              </div>
            ) : folderViewMode === "grid" ||
              (folderSuites.length === 0 &&
                groupedFiles.length === 0 &&
                currentSubfolders.length > 0) ? (
              <div className="p-3.5 space-y-3">
                {folderSuites.length > 0 && (
                  <div className="space-y-2">
                    {folderSuites.map((suite) => (
                      <DatasetSuiteCard
                        key={suite.suite_id}
                        suite={suite}
                        inFolderExplorer
                        projectName={
                          suite.project_id
                            ? projectMap.get(suite.project_id)?.name ?? null
                            : null
                        }
                        onOpenAction={onOpenAction}
                      />
                    ))}
                  </div>
                )}

                <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5 gap-3">
                  {currentSubfolders.map((sub) => (
                    <FolderGridTile
                      key={`dir-${sub.rel_path}`}
                      node={sub}
                      rootPath={rootPath}
                      onOpenFolder={(p) =>
                        void selectFolder(p, undefined, { recordHistory: true })
                      }
                      onOpenAction={onOpenAction}
                    />
                  ))}

                  {groupedFiles.map((group, idx) => {
                    const file = group.canonical;
                    const linkedProj = file.project_id
                      ? projectMap.get(file.project_id) ?? null
                      : null;
                    const isHighlighted =
                      (highlightedFileId !== null && file.id === highlightedFileId) ||
                      Boolean(
                        jumpTarget?.highlightFileName &&
                          file.name.toLowerCase() ===
                            jumpTarget.highlightFileName.toLowerCase()
                      );

                    return (
                      <MemoFolderFileGridCard
                        key={group.key}
                        group={group}
                        isSelected={idx === selectedRowIdx}
                        isHighlighted={isHighlighted}
                        jumpPulseActive={jumpPulseActive}
                        linkedProj={linkedProj}
                        onSelect={() => setSelectedRowIdx(idx)}
                        onOpenSlides={onOpenSlides}
                        onOpenAction={onOpenAction}
                        registerRowEl={registerRowEl}
                      />
                    );
                  })}
                </div>
              </div>
            ) : (
              <>
                {folderSuites.length > 0 && (
                  <div className="p-3 space-y-2 bg-[var(--atlas-surface-elevated)]/25">
                    {folderSuites.map((suite) => (
                      <DatasetSuiteCard
                        key={suite.suite_id}
                        suite={suite}
                        inFolderExplorer
                        projectName={
                          suite.project_id
                            ? projectMap.get(suite.project_id)?.name ?? null
                            : null
                        }
                        onOpenAction={onOpenAction}
                      />
                    ))}
                  </div>
                )}
                {groupedFiles.map((group, idx) => {
                const file = group.canonical;
                const linkedProj = file.project_id ? projectMap.get(file.project_id) ?? null : null;
                const isHighlighted =
                  (highlightedFileId !== null && file.id === highlightedFileId) ||
                  Boolean(
                    jumpTarget?.highlightFileName &&
                      file.name.toLowerCase() ===
                        jumpTarget.highlightFileName.toLowerCase()
                  );

                return (
                  <MemoFolderFileRow
                    key={group.key}
                    group={group}
                    rowIndex={idx}
                    isSelected={idx === selectedRowIdx}
                    isHighlighted={isHighlighted}
                    jumpPulseActive={jumpPulseActive}
                    clusterOpen={Boolean(expandedClusters[group.key])}
                    draftExpanded={Boolean(expandedDraftIds[file.id])}
                    linkedProj={linkedProj}
                    onSelectIndex={setSelectedRowIdx}
                    onToggleCluster={handleToggleCluster}
                    onToggleDraft={handleToggleDraft}
                    onOpenProject={onOpenProject}
                    onOpenAction={onOpenAction}
                    onOpenSlides={onOpenSlides}
                    registerRowEl={registerRowEl}
                  />
                );
              })}
              </>
            )}

            {totalFiles > files.length && (
              <div className="px-4 py-3 bg-[var(--atlas-surface-elevated)]/55 flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="text-[var(--atlas-ink-secondary)] tabular-nums">
                  已显示{" "}
                  <strong className="font-mono text-[var(--atlas-ink)]">
                    {formatNumber(files.length)}
                  </strong>{" "}
                  /{" "}
                  <strong className="font-mono text-[var(--atlas-ink)]">
                    {formatNumber(totalFiles)}
                  </strong>{" "}
                  个文件
                </span>
                <TactileButton
                  variant="teal-lock"
                  size="xs"
                  disabled={loadingMoreFiles}
                  onClick={() => void loadMoreFolderFiles()}
                >
                  {loadingMoreFiles
                    ? "正在加载…"
                    : `加载更多（剩余 ${formatNumber(totalFiles - files.length)} 项）`}
                </TactileButton>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
