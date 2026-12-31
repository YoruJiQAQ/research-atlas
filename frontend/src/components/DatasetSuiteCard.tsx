import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  GitBranch,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { FileTypeGlyph } from "./Glyphs";
import { IconActionBtn } from "./TactileUI";
import {
  extractNormalizedExt,
  formatBytes,
  formatNumber,
  groupMultiVersionFileRecords,
  inferSpecimenAndParamsFromPath,
  resolveFileThumbUrl,
} from "../lib/format";
import type {
  DataSuiteFileItem,
  DataSuiteRecord,
  FileRecord,
  OpenActionKind,
} from "../types/atlas";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  getCachedFilePeek,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  seedFilePeekCache,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  StructureTriggerButton,
  summonProjectStructure,
} from "./ProjectStructurePopover";

const SERIES_RAW_DATA_EXTS = new Set([
  ".csv",
  ".dat",
  ".tsv",
  ".raw",
  ".jip",
  ".h5oina",
]);

const WORKBOOK_DATA_EXTS = new Set([".xlsx", ".xls", ".ods"]);

const NON_EXPERIMENTAL_WORKBOOK_RE =
  /timetable|course|schedule|syllabus|课表|课程|选课|排课|成绩|grade|grading|attendance|考勤|名单|通讯录|文献|整理|汇总|采购|报销|预算|清单|inventory|template|模板|简历|申请|审批|registration|request|postponement|delay|absence|travel|form|certificate|transcript/i;

const NON_EXPERIMENTAL_SUITE_DIR_RE =
  /(?:^|\/)(?:\d{2}\s*(?:spring|winter|fall|summer|autumn)|articles|software)(?:\/|$)/i;

const NON_EXPERIMENTAL_SUITE_PROJECTS = new Set<string>([
  "coursework-and-ta",
  "admin-personal-and-stray",
  "reference-literature-library",
]);

function isNonExperimentalWorkbookRecord(
  name: string,
  relPath?: string | null,
  parentDir?: string | null,
  projectId?: string | null,
  summary?: string | null
): boolean {
  if (projectId && NON_EXPERIMENTAL_SUITE_PROJECTS.has(projectId)) return true;
  const dir = (
    parentDir ||
    (relPath ?? "").replace(/\\/g, "/").split("/").slice(0, -1).join("/")
  )
    .replace(/^\/+|\/+$/g, "")
    .trim();
  if (!dir || dir === "." || NON_EXPERIMENTAL_SUITE_DIR_RE.test(dir)) return true;
  if (NON_EXPERIMENTAL_WORKBOOK_RE.test(name)) return true;
  if (summary && NON_EXPERIMENTAL_WORKBOOK_RE.test(summary)) return true;
  return false;
}

const INITIAL_SUITE_FILES_CAP = 24;

function normalizeSeriesPrefix(name: string): string {
  return name
    .replace(/\.[^.]+$/, "")
    .replace(/^(?:copy\s+of\s+|副本[_\s-]*)/i, "")
    .replace(/[\s_-]*(?:\(\d+\)|v\d+(?:\.\d+)*|\d+)$/i, "")
    .trim()
    .toLowerCase();
}

function shareCommonSeriesPrefix(records: FileRecord[], minLen = 4): boolean {
  if (records.length < 2) return false;
  const stems = records.map((r) => normalizeSeriesPrefix(r.name));
  let prefix = stems[0] || "";
  for (let i = 1; i < stems.length; i += 1) {
    const s = stems[i] || "";
    let k = 0;
    const maxK = Math.min(prefix.length, s.length);
    while (k < maxK && prefix[k] === s[k]) k += 1;
    prefix = prefix.slice(0, k);
    if (prefix.length < minLen) return false;
  }
  return prefix.length >= minLen;
}

const PLOT_IMAGE_EXTS = new Set([
  ".png",
  ".svg",
  ".tif",
  ".tiff",
  ".jpg",
  ".jpeg",
  ".webp",
]);
const SCRIPT_EXTS = new Set([".py", ".m", ".mlx"]);
const WHEEL_HYSTERESIS_PX = 56;

function extractSpecimenParamsFromSummary(
  summary: string | null | undefined,
  fallbackName: string,
  fallbackRelPath: string
): { specimen: string; params: string; kind: string } {
  const inferred = inferSpecimenAndParamsFromPath(fallbackName, fallbackRelPath);
  const clean = (summary ?? "").trim();
  if (
    clean &&
    !clean.includes("数据表") &&
    !clean.includes("列:") &&
    !/\b[A-Za-z_]+\s*=\s*\[/.test(clean) &&
    clean.includes("·")
  ) {
    const [left, ...rest] = clean.split("·");
    const sp = left.trim();
    const pm = rest.join("·").trim();
    if (sp.length >= 2 && pm.length >= 3) {
      return { specimen: sp, params: pm, kind: inferred.kind };
    }
  }
  return inferred;
}

/**
 * Deduplicates backend `data_suites` against flat `files` AND provides an
 * automatic client-side fallback grouper so 10–300 flat `.csv` / SEM line-scan
 * rows collapse into fixed 3-stratum Local-Z Dataset Suite Decks!
 */
export function partitionFilesIntoSuitesAndSingles(
  files: FileRecord[],
  backendSuites?: DataSuiteRecord[] | null,
  projectId?: string | null
): {
  suites: DataSuiteRecord[];
  singleFiles: FileRecord[];
} {
  if (backendSuites && backendSuites.length > 0) {
    const validSuites = backendSuites.filter((st) => {
      const dfs = st.data_files || [];
      if (dfs.length === 0) return false;
      const allWorkbooks = dfs.every((df) =>
        WORKBOOK_DATA_EXTS.has(extractNormalizedExt(df.ext || df.name))
      );
      if (!allWorkbooks) return true;
      // R32 Universal Version-vs-Series Disambiguation:
      // If >= 2 workbooks in this candidate suite are document revisions of the same workbook
      // (e.g. foo.xlsx + foo 1.xlsx / foo 2.xlsx / foo (1).xlsx / foo_v2.xlsx),
      // release them to singleFiles so the Multi-Version Document Deck Grouper stacks them!
      const verGroups = groupMultiVersionFileRecords(
        dfs.map((df) => ({
          id: df.file_id,
          name: df.name,
          ext: df.ext,
          rel_path: df.rel_path || st.folder_rel_path,
        }))
      );
      if (verGroups.length < dfs.length) return false;
      const hasUnpairedGenericSpecimen =
        /实验样品$/.test((st.specimen_label || "").trim()) &&
        (st.paired_plot_files?.length ?? 0) === 0 &&
        (st.script_files?.length ?? 0) === 0;
      const anyAdminOrCourse = dfs.some((df) =>
        isNonExperimentalWorkbookRecord(
          df.name,
          df.rel_path || st.folder_rel_path,
          st.folder_rel_path,
          st.project_id || projectId,
          df.human_summary
        )
      );
      return !hasUnpairedGenericSpecimen && !anyAdminOrCourse;
    });

    if (validSuites.length > 0) {
      const bundledIds = new Set<string>();
      for (const st of validSuites) {
        for (const df of st.data_files || []) bundledIds.add(df.file_id);
        for (const pf of st.paired_plot_files || []) bundledIds.add(pf.file_id);
        for (const sf of st.script_files || []) bundledIds.add(sf.file_id);
      }
      return {
        suites: validSuites,
        singleFiles: files.filter((f) => !bundledIds.has(f.id)),
      };
    }
  }

  const rawSeriesByDir = new Map<string, FileRecord[]>();
  const workbooksByDir = new Map<string, FileRecord[]>();
  const plotsByDir = new Map<string, FileRecord[]>();
  const scriptsByDir = new Map<string, FileRecord[]>();

  for (const f of files) {
    const ext = extractNormalizedExt(f.ext || f.name);
    const dir = (
      f.parent_dir ||
      f.rel_path.replace(/\\/g, "/").split("/").slice(0, -1).join("/")
    )
      .replace(/^\/+|\/+$/g, "")
      .trim();

    if (SERIES_RAW_DATA_EXTS.has(ext)) {
      const arr = rawSeriesByDir.get(dir) ?? [];
      arr.push(f);
      rawSeriesByDir.set(dir, arr);
    } else if (
      WORKBOOK_DATA_EXTS.has(ext) &&
      !isNonExperimentalWorkbookRecord(
        f.name,
        f.rel_path,
        f.parent_dir,
        f.project_id || projectId,
        f.human_summary || f.one_line_abstract
      )
    ) {
      const arr = workbooksByDir.get(dir) ?? [];
      arr.push(f);
      workbooksByDir.set(dir, arr);
    } else if (PLOT_IMAGE_EXTS.has(ext)) {
      const arr = plotsByDir.get(dir) ?? [];
      arr.push(f);
      plotsByDir.set(dir, arr);
    } else if (SCRIPT_EXTS.has(ext)) {
      const arr = scriptsByDir.get(dir) ?? [];
      arr.push(f);
      scriptsByDir.set(dir, arr);
    }
  }

  const dataByDir = new Map<string, FileRecord[]>();
  for (const [dir, rawList] of rawSeriesByDir.entries()) {
    const isRoot = !dir || dir === ".";
    if (isRoot) {
      if (rawList.length >= 3 && shareCommonSeriesPrefix(rawList, 4)) {
        dataByDir.set(dir, rawList);
      }
    } else if (rawList.length >= 2) {
      dataByDir.set(dir, rawList);
    }
  }
  for (const [dir, wbList] of workbooksByDir.entries()) {
    const isRoot = !dir || dir === ".";
    if (isRoot || wbList.length < 3) continue;
    // R32: Exclude workbooks that are document version siblings of each other —
    // those belong in the Multi-Version Document Deck stack, NOT a curve suite!
    const verGroups = groupMultiVersionFileRecords(wbList);
    const distinctWorkbooks = verGroups
      .filter((g) => g.history.length === 0)
      .map((g) => g.canonical);
    if (distinctWorkbooks.length >= 3 && shareCommonSeriesPrefix(distinctWorkbooks, 4)) {
      const existing = dataByDir.get(dir) ?? [];
      dataByDir.set(dir, [...existing, ...distinctWorkbooks]);
    }
  }

  const suites: DataSuiteRecord[] = [];
  const bundledFileIds = new Set<string>();

  for (const [dir, dirDataFiles] of dataByDir.entries()) {
    if (dirDataFiles.length < 2) continue;

    for (const df of dirDataFiles) bundledFileIds.add(df.id);
    const siblingPlots = plotsByDir.get(dir) ?? [];
    const siblingScripts = scriptsByDir.get(dir) ?? [];

    const first = dirDataFiles[0];
    const meta = extractSpecimenParamsFromSummary(
      first.human_summary || first.one_line_abstract,
      first.name,
      first.rel_path
    );

    const bestPlot = siblingPlots[0] ?? null;
    const curveThumb = bestPlot
      ? resolveFileThumbUrl({
          thumbUrl: bestPlot.thumb_url,
          fileId: bestPlot.id,
          ext: bestPlot.ext,
          name: bestPlot.name,
          width: 360,
        })
      : `/api/files/${encodeURIComponent(first.id)}/thumb?w=360`;

    const folderAbs = first.abs_path
      ? first.abs_path.replace(/[\\/][^\\/]+$/, "")
      : null;

    suites.push({
      suite_id: `client-suite-${dir || "root"}-${first.id}`,
      suite_kind: meta.kind,
      specimen_label: meta.specimen,
      params_label: meta.params,
      curve_thumb_url: curveThumb,
      paired_plot_files: siblingPlots.slice(0, 6).map((pf) => ({
        file_id: pf.id,
        name: pf.name,
        rel_path: pf.rel_path,
        abs_path: pf.abs_path,
        ext: pf.ext,
        size_bytes: pf.size_bytes,
        thumb_url: pf.thumb_url,
      })),
      data_files: dirDataFiles.map((df) => ({
        file_id: df.id,
        name: df.name,
        rel_path: df.rel_path,
        abs_path: df.abs_path,
        ext: df.ext,
        size_bytes: df.size_bytes,
        mtime_iso: df.mtime_iso,
        human_summary: df.human_summary || df.one_line_abstract,
        thumb_url: df.thumb_url,
      })),
      script_files: siblingScripts.slice(0, 4).map((sf) => ({
        file_id: sf.id,
        name: sf.name,
        rel_path: sf.rel_path,
        abs_path: sf.abs_path,
        ext: sf.ext,
      })),
      total_count: dirDataFiles.length,
      folder_abs_path: folderAbs,
      folder_rel_path: dir,
      project_id: first.project_id || projectId || null,
    });
  }

  return {
    suites,
    singleFiles: files.filter((f) => !bundledFileIds.has(f.id)),
  };
}

type StratumKind = "curve" | "script" | "raw";

interface SemanticStratumMember {
  title: string;
  subtitle: string;
  fileId: string | null;
  absPath: string | null;
  relPath: string;
  ext: string;
  sizeBytes?: number | null;
  thumbUrl: string | null;
  scriptLines?: string[];
  crossProject?: boolean;
  originProjectId?: string | null;
  originProjectName?: string | null;
}

interface SemanticStratum {
  kind: StratumKind;
  shortLabel: string;
  depthTag: string;
  members: SemanticStratumMember[];
}

/* ---------------------------------------------------------------------------
 * Fixed 3-Stratum Local-Z Dataset Suite Deck (<DatasetSuiteCard />, React.memo)
 *   Stratum 0 (Local Z =  0) : Python Actual Output Curve Plot (◀ i/N ▶ if multiple plots)
 *   Stratum 1 (Local Z = -1) : Python Method / Script Code Bubble (AST script_preview_lines — NEVER curve image!)
 *   Stratum 2 (Local Z = -2) : Raw Input CSV Waveforms (◀ i/N ▶ + cross-project origin jump!)
 * Enforces 56px wheel delta hysteresis + stopPropagation() to eliminate scroll crosstalk!
 * --------------------------------------------------------------------------- */
export interface DatasetSuiteCardProps {
  suite: DataSuiteRecord;
  projectName?: string | null;
  spotlightSize?: boolean;
  preferPeekSide?: "left" | "right" | "auto";
  inFolderExplorer?: boolean;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}

export const DatasetSuiteCard = memo(function DatasetSuiteCard({
  suite,
  projectName,
  spotlightSize = false,
  preferPeekSide = "auto",
  inFolderExplorer = false,
  onOpenAction,
}: DatasetSuiteCardProps) {
  const [expanded, setExpanded] = useState(false);
  const [hasOpenedDrawer, setHasOpenedDrawer] = useState(false);
  const [showAllFiles, setShowAllFiles] = useState(false);
  const [riffled, setRiffled] = useState(false);
  const [stratumIdx, setStratumIdx] = useState(0);
  const [memberIdxByKind, setMemberIdxByKind] = useState<Record<StratumKind, number>>({
    curve: 0,
    script: 0,
    raw: 0,
  });
  const [lazyScriptLines, setLazyScriptLines] = useState<Record<string, string[]>>({});
  const deckStageRef = useRef<HTMLDivElement>(null);
  const wheelAccumRef = useRef(0);
  const lastWheelTsRef = useRef(0);

  const primaryPlot: DataSuiteFileItem | null = suite.paired_plot_files?.[0] ?? null;
  const primaryData: DataSuiteFileItem | null = suite.data_files?.[0] ?? null;

  const curveThumbUrl = useMemo(() => {
    const direct = resolveFileThumbUrl({
      thumbUrl: suite.curve_thumb_url,
      fileId: primaryPlot?.file_id ?? primaryData?.file_id ?? null,
      ext: primaryPlot?.ext || ".png",
      name: primaryPlot?.name || primaryData?.name,
      width: 360,
    });
    if (direct) return direct;
    if (primaryPlot) {
      return resolveFileThumbUrl({
        thumbUrl: primaryPlot.thumb_url,
        fileId: primaryPlot.file_id,
        ext: primaryPlot.ext || ".png",
        name: primaryPlot.name,
        width: 360,
      });
    }
    if (primaryData?.file_id) {
      return `/api/files/${encodeURIComponent(primaryData.file_id)}/thumb?w=360`;
    }
    return null;
  }, [suite.curve_thumb_url, primaryPlot, primaryData]);

  const primaryCopyPath = useMemo(() => {
    if (suite.primary_path) return suite.primary_path;
    if (suite.folder_abs_path) return suite.folder_abs_path;
    if (primaryPlot?.abs_path) return primaryPlot.abs_path;
    if (primaryData?.abs_path) {
      return primaryData.abs_path.replace(/[\\/][^\\/]+$/, "");
    }
    return null;
  }, [suite.primary_path, suite.folder_abs_path, primaryPlot, primaryData]);

  // Map cross-project input edges from suite.causal_edges if present
  const crossOriginByFileId = useMemo(() => {
    const map = new Map<string, { peerId: string; peerName: string }>();
    for (const ce of suite.causal_edges ?? []) {
      if (ce.cross_project && ce.peer_project_id) {
        map.set(ce.source_id, {
          peerId: ce.peer_project_id,
          peerName: ce.peer_project_name || ce.peer_project_id,
        });
      }
    }
    return map;
  }, [suite.causal_edges]);

  // Strictly lock to at most 3 fixed semantic strata: Z=0 (成图) -> Z=-1 (脚本) -> Z=-2 (原表)
  const strata: SemanticStratum[] = useMemo(() => {
    const list: SemanticStratum[] = [];

    // Stratum 0: Output Curve Plot(s)
    const plots = suite.paired_plot_files ?? [];
    const curveMembers: SemanticStratumMember[] =
      plots.length > 0
        ? plots.map((pf, idx) => ({
            title: idx === 0 ? suite.specimen_label : pf.name,
            subtitle: idx === 0 ? suite.params_label : `${suite.specimen_label} · 配对结果图 #${idx + 1}`,
            fileId: pf.file_id || primaryData?.file_id || null,
            absPath: pf.abs_path ?? primaryData?.abs_path ?? primaryCopyPath,
            relPath: pf.rel_path || primaryData?.rel_path || suite.folder_rel_path || "",
            ext: pf.ext ?? ".png",
            sizeBytes: pf.size_bytes,
            thumbUrl:
              (idx === 0 ? curveThumbUrl : null) ||
              resolveFileThumbUrl({
                thumbUrl: pf.thumb_url,
                fileId: pf.file_id,
                ext: pf.ext || ".png",
                name: pf.name,
                width: 360,
              }),
          }))
        : [
            {
              title: suite.specimen_label,
              subtitle: suite.params_label,
              fileId: primaryPlot?.file_id ?? primaryData?.file_id ?? null,
              absPath: primaryPlot?.abs_path ?? primaryData?.abs_path ?? primaryCopyPath,
              relPath: primaryPlot?.rel_path || primaryData?.rel_path || suite.folder_rel_path || "",
              ext: primaryPlot?.ext || primaryData?.ext || ".csv",
              thumbUrl: curveThumbUrl,
            },
          ];

    list.push({
      kind: "curve",
      shortLabel: "成图",
      depthTag: "Z0",
      members: curveMembers,
    });

    // Stratum 1: Analysis / Fitting Script Code Bubble (Bragdon et al. 2010 — NEVER repeats curveThumbUrl!)
    const scripts = suite.script_files ?? [];
    if (scripts.length > 0) {
      list.push({
        kind: "script",
        shortLabel: "脚本",
        depthTag: "Z-1",
        members: scripts.map((sc) => ({
          title: sc.name,
          subtitle:
            sc.source_line
              ? `${suite.specimen_label} · AST 定位 L${sc.source_line}`
              : `${suite.specimen_label} · 计算与出图脚本`,
          fileId: sc.file_id,
          absPath: sc.abs_path ?? primaryCopyPath,
          relPath: sc.rel_path ?? suite.folder_rel_path ?? "",
          ext: extractNormalizedExt(sc.ext || sc.name) || ".py",
          thumbUrl: null,
          scriptLines: sc.script_preview_lines,
        })),
      });
    }

    // Stratum 2: Raw Input CSV / Measurement Waveforms
    if (suite.data_files && suite.data_files.length > 0) {
      list.push({
        kind: "raw",
        shortLabel: "原表",
        depthTag: scripts.length > 0 ? "Z-2" : "Z-1",
        members: suite.data_files.slice(0, 32).map((df) => {
          const edgeOrigin = crossOriginByFileId.get(df.file_id);
          const originId = df.peer_project_id ?? df.origin_project_id ?? edgeOrigin?.peerId ?? null;
          const originName =
            df.peer_short_label ?? df.origin_project_name ?? edgeOrigin?.peerName ?? null;
          return {
            title: df.name,
            subtitle: df.human_summary || `${suite.specimen_label} · ${suite.params_label}`,
            fileId: df.file_id,
            absPath: df.abs_path ?? primaryCopyPath,
            relPath: df.rel_path ?? suite.folder_rel_path ?? "",
            ext: df.ext || ".csv",
            sizeBytes: df.size_bytes,
            thumbUrl:
              resolveFileThumbUrl({
                thumbUrl: df.thumb_url,
                fileId: df.file_id,
                ext: df.ext || ".csv",
                name: df.name,
                width: 360,
              }) || `/api/files/${encodeURIComponent(df.file_id)}/thumb?w=360`,
            crossProject: Boolean(df.cross_project || originId),
            originProjectId: originId,
            originProjectName: originName,
          };
        }),
      });
    }

    return list;
  }, [suite, primaryData, primaryCopyPath, curveThumbUrl, crossOriginByFileId]);

  const safeStratumIdx = Math.max(0, Math.min(strata.length - 1, stratumIdx));
  const stratumIdxRef = useRef(safeStratumIdx);
  stratumIdxRef.current = safeStratumIdx;
  const memberIdxByKindRef = useRef(memberIdxByKind);
  memberIdxByKindRef.current = memberIdxByKind;
  const activeStratum = strata[safeStratumIdx] ?? strata[0];
  const rawMemberCursor = memberIdxByKind[activeStratum.kind] ?? 0;
  const safeMemberIdx = Math.max(0, Math.min(activeStratum.members.length - 1, rawMemberCursor));
  const activeMember = activeStratum.members[safeMemberIdx] ?? activeStratum.members[0];

  // Lazily fetch real script lines via /peek if Z=-1 script stratum lacks backend script_preview_lines!
  useEffect(() => {
    if (activeStratum.kind !== "script" || !activeMember.fileId) return;
    if (activeMember.scriptLines && activeMember.scriptLines.length > 0) return;
    const fid = activeMember.fileId;
    if (lazyScriptLines[fid]) return;

    const cached = getCachedFilePeek(fid);
    if (cached?.text_outline && cached.text_outline.length > 0) {
      setLazyScriptLines((prev) => ({ ...prev, [fid]: cached.text_outline!.slice(0, 8) }));
      return;
    }

    let cancelled = false;
    atlasApi
      .getFilePeek(fid)
      .then((res) => {
        if (cancelled) return;
        seedFilePeekCache(fid, res);
        const lines =
          res.text_outline && res.text_outline.length > 0
            ? res.text_outline.slice(0, 8)
            : (res.extracted_text_preview || "")
                .split(/\r?\n/)
                .map((l) => l.trimEnd())
                .filter((l) => l.trim().length > 0)
                .slice(0, 8);
        if (lines.length > 0) {
          setLazyScriptLines((prev) => ({ ...prev, [fid]: lines }));
        }
      })
      .catch(() => {
        // Fallback lines will render cleanly
      });

    return () => {
      cancelled = true;
    };
  }, [activeStratum.kind, activeMember.fileId, activeMember.scriptLines, lazyScriptLines]);

  const resolvedCodeLines = useMemo(() => {
    if (activeStratum.kind !== "script") return [];
    if (activeMember.scriptLines && activeMember.scriptLines.length > 0) {
      return activeMember.scriptLines.slice(0, 7);
    }
    if (activeMember.fileId && lazyScriptLines[activeMember.fileId]) {
      return lazyScriptLines[activeMember.fileId].slice(0, 7);
    }
    const rawExample = suite.data_files?.[0]?.name || "input_series.csv";
    const plotExample = suite.paired_plot_files?.[0]?.name || "fit_output.png";
    return [
      `# ${activeMember.title}`,
      `df = pd.read_csv("${rawExample}")`,
      `# ${suite.params_label}`,
      `plt.savefig("${plotExample}", dpi=300)`,
    ];
  }, [activeStratum.kind, activeMember, lazyScriptLines, suite]);

  const thumbW = spotlightSize ? 172 : 128;
  const thumbH = spotlightSize ? 106 : 80;

  const emitMemberPeek = useCallback(
    (stratum: SemanticStratum, member: SemanticStratumMember, anchorEl?: HTMLElement | null) => {
      const el = anchorEl ?? deckStageRef.current;
      if (!el) return;
      triggerUniversalPeek(
        {
          fileId: member.fileId,
          name:
            stratum.kind === "curve" && safeMemberIdx === 0
              ? `${suite.specimen_label}（共 ${suite.total_count} 组同系数据）`
              : member.title,
          relPath: member.relPath,
          absPath: member.absPath,
          ext: member.ext,
          sizeBytes: member.sizeBytes,
          projectId: suite.project_id,
          projectName: projectName ?? null,
          humanSummary: member.subtitle,
          thumbUrl: stratum.kind === "script" ? null : member.thumbUrl,
          extractedTextPreview:
            stratum.kind === "script" && member.scriptLines
              ? member.scriptLines.join("\n")
              : undefined,
          preferSide: preferPeekSide,
        },
        el,
        { immediate: true }
      );
    },
    [safeMemberIdx, suite, projectName, preferPeekSide]
  );

  const stepStratumZ = useCallback(
    (delta: number, anchorEl?: HTMLElement | null) => {
      const next = Math.max(0, Math.min(strata.length - 1, stratumIdxRef.current + delta));
      stratumIdxRef.current = next;
      setStratumIdx(next);
      const nextStratum = strata[next];
      if (nextStratum) {
        const mIdx = Math.max(
          0,
          Math.min(
            nextStratum.members.length - 1,
            memberIdxByKindRef.current[nextStratum.kind] ?? 0
          )
        );
        const m = nextStratum.members[mIdx];
        if (m) emitMemberPeek(nextStratum, m, anchorEl);
      }
    },
    [strata, emitMemberPeek]
  );

  const stepHorizontalMember = useCallback(
    (delta: number) => {
      if (activeStratum.members.length <= 1) return;
      const cur = memberIdxByKindRef.current[activeStratum.kind] ?? 0;
      const next = Math.max(0, Math.min(activeStratum.members.length - 1, cur + delta));
      const updated = { ...memberIdxByKindRef.current, [activeStratum.kind]: next };
      memberIdxByKindRef.current = updated;
      setMemberIdxByKind(updated);
      const m = activeStratum.members[next];
      if (m) emitMemberPeek(activeStratum, m);
    },
    [activeStratum, emitMemberPeek]
  );

  // 56px Wheel Delta Hysteresis + stopPropagation() on Alt+Wheel or Z-Scrubber wheel!
  useEffect(() => {
    const el = deckStageRef.current;
    if (!el || strata.length <= 1) return;
    const onWheel = (e: WheelEvent) => {
      const overScrubber = Boolean(
        (e.target as HTMLElement | null)?.closest("[data-z-scrubber='true']")
      );
      if (!e.altKey && !overScrubber) return;
      e.preventDefault();
      e.stopPropagation();

      const now = performance.now();
      const normDelta = e.deltaMode === 1 ? e.deltaY * 22 : e.deltaMode === 2 ? e.deltaY * 120 : e.deltaY;
      if (
        now - lastWheelTsRef.current > 260 ||
        (wheelAccumRef.current !== 0 && Math.sign(normDelta) !== Math.sign(wheelAccumRef.current))
      ) {
        wheelAccumRef.current = 0;
      }
      lastWheelTsRef.current = now;
      wheelAccumRef.current += normDelta;

      if (Math.abs(wheelAccumRef.current) >= WHEEL_HYSTERESIS_PX) {
        const dir = wheelAccumRef.current > 0 ? 1 : -1;
        wheelAccumRef.current = 0;
        stepStratumZ(dir, el);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [strata.length, stepStratumZ]);

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const el = deckStageRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return;
    const nx = ((e.clientX - r.left) / r.width - 0.5) * 2;
    const ny = ((e.clientY - r.top) / r.height - 0.5) * 2;
    el.style.setProperty("--z-px", `${(-nx * 4.0).toFixed(2)}px`);
    el.style.setProperty("--z-py", `${(-ny * 3.0).toFixed(2)}px`);
  };

  const handlePointerLeave = () => {
    setRiffled(false);
    scheduleDismissUniversalPeek();
    const el = deckStageRef.current;
    if (el) {
      el.style.setProperty("--z-px", "0px");
      el.style.setProperty("--z-py", "0px");
    }
  };

  const handleCardHoverEnter = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      setRiffled(true);
      emitMemberPeek(activeStratum, activeMember, e.currentTarget);
    },
    [activeStratum, activeMember, emitMemberPeek]
  );

  const handleOpenActiveMember = (e: React.MouseEvent) => {
    e.stopPropagation();
    dismissUniversalPeekImmediate();
    if (activeMember.absPath) {
      onOpenAction("default_app", { path: activeMember.absPath });
    }
  };

  return (
    <div className="space-y-1.5">
      {/* 3D Z-Axis Multi-Plane Deck Stage (Fixed 3 Semantic Strata!) */}
      <div
        ref={deckStageRef}
        onPointerMove={handlePointerMove}
        onMouseEnter={handleCardHoverEnter}
        onMouseLeave={handlePointerLeave}
        className="atlas-z-deck-stage relative pt-2.5 pb-1 px-1.5"
      >
        {/* Deep Plane Z = -2 (Raw CSV Stratum Proxy) */}
        <div
          aria-hidden="true"
          style={{
            transform: riffled
              ? "translate3d(calc(10px + var(--z-px, 0px) * 1.5), calc(-7px + var(--z-py, 0px) * 1.5), -38px) rotateZ(-1.2deg)"
              : "translate3d(calc(6px + var(--z-px, 0px)), calc(-4px + var(--z-py, 0px)), -30px) rotateZ(-0.7deg)",
          }}
          className="pointer-events-none absolute inset-x-2.5 inset-y-1.5 rounded-[12px] border border-[var(--atlas-border-strong)]/60 bg-[var(--atlas-surface-elevated)] opacity-70 transition-transform duration-200 ease-out"
        />

        {/* Middle Plane Z = -1 (Method Script Code Bubble Stratum Proxy) */}
        <div
          aria-hidden="true"
          style={{
            transform: riffled
              ? "translate3d(calc(5px + var(--z-px, 0px)), calc(-3.5px + var(--z-py, 0px)), -19px) rotateZ(1.0deg)"
              : "translate3d(calc(3px + var(--z-px, 0px) * 0.6), calc(-2px + var(--z-py, 0px) * 0.6), -15px) rotateZ(0.5deg)",
          }}
          className="pointer-events-none absolute inset-x-2 inset-y-1.5 rounded-[12px] border border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)] opacity-85 transition-transform duration-200 ease-out"
        />

        {/* Surfaced Foreground Plane (Stable DOM shell — zero key-remount jank!) */}
        <div
          role="button"
          tabIndex={0}
          onClick={() => {
            dismissUniversalPeekImmediate();
            setHasOpenedDrawer(true);
            setExpanded((v) => !v);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              setHasOpenedDrawer(true);
              setExpanded((v) => !v);
            } else if (e.key === "ArrowDown") {
              e.preventDefault();
              stepStratumZ(1);
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              stepStratumZ(-1);
            } else if (e.key === "ArrowRight") {
              e.preventDefault();
              stepHorizontalMember(1);
            } else if (e.key === "ArrowLeft") {
              e.preventDefault();
              stepHorizontalMember(-1);
            }
          }}
          className="relative z-10 rounded-[12px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] p-3 shadow-[0_12px_28px_-14px_rgba(15,23,42,0.28)] flex items-start justify-between gap-3 cursor-pointer transition-colors"
        >
          <div className="flex items-start gap-3.5 min-w-0 flex-1">
            {/* Visual Stage Switches by Semantic Stratum:
                - Z=0 Curve / Z=-2 Raw: Crisp Thumbnail (?w=360)
                - Z=-1 Script: Real AST Code Bubble Micro-Fragment (NEVER repeats curveThumbUrl!) */}
            {activeStratum.kind === "script" ? (
              <div
                onClick={handleOpenActiveMember}
                title={`点击打开脚本源码：${activeMember.title}`}
                style={{
                  width: `${ spotlightSize ? 236 : 196 }px`,
                  minHeight: `${thumbH}px`,
                }}
                className="rounded-[9px] bg-slate-950 text-slate-200 border border-sky-500/35 px-2.5 py-1.5 font-mono text-[9.5px] leading-[1.42] shrink-0 overflow-hidden select-text hover:border-sky-400 transition-colors"
              >
                {resolvedCodeLines.slice(0, 5).map((line, lIdx) => {
                  const lineMatch = line.match(/^(L\d+:\s*)(.*)$/);
                  const prefixLabel = lineMatch ? lineMatch[1].trim() : String(lIdx + 1);
                  const codeBody = lineMatch ? lineMatch[2] : line;
                  return (
                    <div key={lIdx} className="truncate">
                      <span className="text-sky-400/75 mr-1.5 select-none">
                        {prefixLabel}
                      </span>
                      <span
                        className={
                          /read_csv|loadtxt|read_excel|INPUT_CSV/.test(codeBody)
                            ? "text-amber-300 font-medium"
                            : /savefig|to_csv|imwrite/.test(codeBody)
                              ? "text-emerald-300 font-medium"
                              : "text-slate-200"
                        }
                      >
                        {codeBody}
                      </span>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="relative group/curve shrink-0">
                <InlineFileThumb
                  fileId={activeMember.fileId}
                  thumbUrl={activeMember.thumbUrl}
                  name={activeMember.title}
                  ext={activeMember.ext}
                  relPath={activeMember.relPath}
                  absPath={activeMember.absPath || primaryCopyPath}
                  projectId={suite.project_id}
                  inFolderExplorer={inFolderExplorer}
                  widthPx={thumbW}
                  heightPx={thumbH}
                  fitNaturalHeight
                  showExtBadge={false}
                  className="!rounded-[9px] group-hover/curve:ring-1 group-hover/curve:ring-[var(--atlas-accent)] shadow-2xs transition-all"
                />
              </div>
            )}

            {/* Specimen / Method / Raw Data Info + Fixed 3-Stratum Z-Scrubber + Intra-Stratum Horizontal Switch */}
            <div className="min-w-0 flex-1 flex flex-col justify-between py-0.5 space-y-1.5">
              <div>
                <div className="flex items-center gap-1.5">
                  {activeStratum.kind === "script" || activeStratum.kind === "raw" ? (
                    <FileTypeGlyph
                      name={activeMember.title}
                      ext={activeMember.ext}
                      relPath={activeMember.relPath}
                      size={15}
                    />
                  ) : (
                    <Activity className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                  )}
                  <div className="text-[13px] font-bold text-[var(--atlas-ink)] leading-snug truncate">
                    {activeMember.title}
                  </div>
                </div>
                <div className="mt-0.5 text-xs text-[var(--atlas-ink-secondary)] line-clamp-1">
                  {activeMember.subtitle}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                {/* Fixed 3-Stratum Semantic Local-Z Tabs (成图 -> 脚本 -> 原表; wheel with 56px hysteresis!) */}
                {strata.length > 1 && (
                  <div
                    data-z-scrubber="true"
                    onClick={(e) => e.stopPropagation()}
                    className="inline-flex items-center rounded-md p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)]/70 select-none"
                  >
                    {strata.map((st, idx) => {
                      const active = idx === safeStratumIdx;
                      return (
                        <button
                          key={st.kind}
                          type="button"
                          onClick={() => {
                            setStratumIdx(idx);
                            const mIdx = Math.max(
                              0,
                              Math.min(st.members.length - 1, memberIdxByKind[st.kind] ?? 0)
                            );
                            if (st.members[mIdx]) emitMemberPeek(st, st.members[mIdx]);
                          }}
                          className={`px-2 py-0.5 rounded-[5px] text-[10.5px] font-medium transition-colors ${
                            active
                              ? "bg-[var(--atlas-accent)] text-white font-semibold"
                              : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                          }`}
                        >
                          {st.shortLabel}
                        </button>
                      );
                    })}
                  </div>
                )}

                {/* Horizontal Intra-Stratum Switcher (◀ i/N ▶) when current stratum has multiple items */}
                {activeStratum.members.length > 1 && (
                  <div
                    onClick={(e) => e.stopPropagation()}
                    title="同层水平切换（← / →）"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] font-mono text-[10px] text-[var(--atlas-ink-secondary)] select-none"
                  >
                    <button
                      type="button"
                      disabled={safeMemberIdx <= 0}
                      onClick={() => stepHorizontalMember(-1)}
                      className="hover:text-[var(--atlas-accent)] disabled:opacity-30"
                      aria-label="同层上一项"
                    >
                      <ChevronLeft className="w-3 h-3" />
                    </button>
                    <span className="tabular-nums">
                      {safeMemberIdx + 1}/{activeStratum.members.length}
                    </span>
                    <button
                      type="button"
                      disabled={safeMemberIdx >= activeStratum.members.length - 1}
                      onClick={() => stepHorizontalMember(1)}
                      className="hover:text-[var(--atlas-accent)] disabled:opacity-30"
                      aria-label="同层下一项"
                    >
                      <ChevronRight className="w-3 h-3" />
                    </button>
                  </div>
                )}

                {/* Cross-Project Input Origin Jump (e.g. dataset.csv -> Source Project) */}
                {activeMember.crossProject && activeMember.originProjectId && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      summonProjectStructure({
                        projectId: activeMember.originProjectId,
                        targetFileId: activeMember.fileId,
                        clientX: e.clientX,
                        clientY: e.clientY,
                        fallbackTitle: activeMember.originProjectName || activeMember.originProjectId,
                      });
                    }}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border border-dashed border-cyan-500/55 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 hover:bg-cyan-500/20"
                    title="定位该原始测量数据所属的源头课题"
                  >
                    <GitBranch className="w-2.5 h-2.5" />
                    <span>⇢ 源自 {activeMember.originProjectName || activeMember.originProjectId}</span>
                  </button>
                )}

                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    dismissUniversalPeekImmediate();
                    setHasOpenedDrawer(true);
                    setExpanded((v) => !v);
                  }}
                  aria-expanded={expanded}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10.5px] font-medium border transition-colors select-none ${
                    expanded
                      ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                      : "border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-ink)]"
                  }`}
                >
                  <span className="tabular-nums">{formatNumber(suite.total_count)} 组序列</span>
                  <ChevronRight
                    className={`w-3 h-3 transition-transform duration-150 ease-out ${
                      expanded ? "rotate-90 text-[var(--atlas-accent)]" : ""
                    }`}
                  />
                </button>
              </div>
            </div>
          </div>

          {/* Right Quick Actions */}
          <div className="flex items-center gap-1 shrink-0">
            {suite.project_id && (
              <StructureTriggerButton
                projectId={suite.project_id}
                targetFileId={activeMember.fileId}
                fallbackTitle={projectName || suite.specimen_label}
              />
            )}
            <CopyPathButton
              absPath={activeMember.absPath || primaryCopyPath}
              relPath={activeMember.relPath}
              fileId={activeMember.fileId}
              fileName={activeMember.title}
              projectId={suite.project_id}
              showAtlasFolder={!inFolderExplorer}
              explorerKind={activeMember.absPath ? "explorer_select" : "explorer_dir"}
              label="复制路径"
            />
          </div>
        </div>
      </div>

      {/* 60fps Pure CSS-Grid Sequence Drawer + Initial 24-Row Render Cap (Zero Framer height:auto reflow!) */}
      <div
        className={`grid transition-[grid-template-rows,opacity] duration-150 ease-out ${
          expanded
            ? "grid-rows-[1fr] opacity-100 mt-1.5"
            : "grid-rows-[0fr] opacity-0 pointer-events-none mt-0"
        }`}
      >
        <div className="overflow-hidden min-h-0">
          {(hasOpenedDrawer || expanded) && (
            <div className="ml-4 pl-3 pr-1 py-1.5 border-l-2 border-dashed border-[var(--atlas-accent)]/45 space-y-2">
              {suite.script_files && suite.script_files.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {suite.script_files.map((sf) => (
                    <span
                      key={sf.file_id}
                      onMouseEnter={(e) =>
                        triggerUniversalPeek(
                          {
                            fileId: sf.file_id,
                            name: sf.name,
                            relPath: sf.rel_path,
                            absPath: sf.abs_path,
                            ext: sf.ext || ".py",
                            sizeBytes: sf.size_bytes,
                            projectId: suite.project_id,
                            projectName,
                            humanSummary:
                              sf.human_summary ||
                              `${suite.specimen_label} · 数据读取、拟合与出图脚本`,
                            extractedTextPreview: sf.script_preview_lines?.join("\n"),
                            preferSide: preferPeekSide,
                          },
                          e.currentTarget
                        )
                      }
                      onMouseLeave={() => scheduleDismissUniversalPeek()}
                      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-[6px] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] bg-[var(--atlas-surface)] text-[11px] cursor-pointer transition-colors"
                    >
                      <FileTypeGlyph
                        name={sf.name}
                        ext={sf.ext || ".py"}
                        relPath={sf.rel_path}
                        size={14}
                      />
                      <span className="font-mono text-[var(--atlas-ink)]">{sf.name}</span>
                      <CopyPathButton
                        absPath={sf.abs_path}
                        relPath={sf.rel_path}
                        fileId={sf.file_id}
                        fileName={sf.name}
                        projectId={suite.project_id}
                        showAtlasFolder={!inFolderExplorer}
                        iconOnly
                        className="!w-5 !h-5 !p-0 !border-0"
                      />
                    </span>
                  ))}
                </div>
              )}

              <div
                style={{ contain: "content" }}
                className="max-h-48 overflow-y-auto atlas-thin-scroll grid grid-cols-1 sm:grid-cols-2 gap-1.5"
              >
                {(showAllFiles
                  ? suite.data_files
                  : suite.data_files.slice(0, INITIAL_SUITE_FILES_CAP)
                ).map((df) => (
                  <div
                    key={df.file_id}
                    onMouseEnter={(e) =>
                      triggerUniversalPeek(
                        {
                          fileId: df.file_id,
                          name: df.name,
                          relPath: df.rel_path,
                          absPath: df.abs_path,
                          ext: df.ext || ".csv",
                          sizeBytes: df.size_bytes,
                          projectId: suite.project_id,
                          projectName,
                          humanSummary:
                            df.human_summary ||
                            `${suite.specimen_label} · ${suite.params_label}`,
                          thumbUrl:
                            resolveFileThumbUrl({
                              thumbUrl: df.thumb_url,
                              fileId: df.file_id,
                              ext: df.ext || ".csv",
                              name: df.name,
                              width: 360,
                            }) ||
                            `/api/files/${encodeURIComponent(df.file_id)}/thumb?w=360`,
                          preferSide: preferPeekSide,
                        },
                        e.currentTarget
                      )
                    }
                    onMouseLeave={() => scheduleDismissUniversalPeek()}
                    className="px-2.5 py-1.5 rounded-[8px] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] flex items-center justify-between gap-2 text-xs hover:border-[var(--atlas-accent)]"
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <FileTypeGlyph
                        name={df.name}
                        ext={df.ext || ".csv"}
                        relPath={df.rel_path}
                        size={15}
                      />
                      <span className="font-mono text-[11px] font-medium text-[var(--atlas-ink)] truncate">
                        {df.name}
                      </span>
                      {df.size_bytes !== undefined && df.size_bytes !== null && (
                        <span className="text-[10px] tabular-nums text-[var(--atlas-ink-muted)] shrink-0">
                          {formatBytes(df.size_bytes)}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <CopyPathButton
                        absPath={df.abs_path}
                        relPath={df.rel_path}
                        fileId={df.file_id}
                        fileName={df.name}
                        projectId={suite.project_id}
                        showAtlasFolder={!inFolderExplorer}
                        iconOnly
                        className="!w-6 !h-6 !p-0"
                      />
                      {df.abs_path && (
                        <IconActionBtn
                          size="xs"
                          icon={<ExternalLink className="w-3 h-3" />}
                          label="打开文件"
                          onClick={() =>
                            onOpenAction("default_app", { path: df.abs_path! })
                          }
                        />
                      )}
                    </div>
                  </div>
                ))}
              </div>

              {!showAllFiles && suite.data_files.length > INITIAL_SUITE_FILES_CAP && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    setShowAllFiles(true);
                  }}
                  className="w-full py-1 rounded-[7px] text-[11px] font-medium border border-dashed border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] transition-colors tabular-nums"
                >
                  展开其余 {formatNumber(suite.data_files.length - INITIAL_SUITE_FILES_CAP)} 项
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});
