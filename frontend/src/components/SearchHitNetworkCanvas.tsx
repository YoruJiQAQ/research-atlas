import React, {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ArrowUpRight,
  MapPin,
  RotateCcw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  cleanPreviewText,
  extractNormalizedExt,
  formatHumanSummary,
  resolveDeliverableRoleBadge,
  resolveFileThumbUrl,
} from "../lib/format";
import type {
  CausalEdgeRecord,
  SearchHit,
  SearchProjectNetwork,
  SearchProjectNetworkNode,
  SearchProjectNetworkRelation,
} from "../types/atlas";
import {
  FileTypeGlyph,
  getProjectGeometry,
  ProjectShapeIcon,
} from "./Glyphs";
import {
  IconActionBtn,
  SignalCassetteIcon,
  UsageHelpPopover,
} from "./TactileUI";
import { registerUiStateProvider } from "../lib/navHistory";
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

export interface SearchHitNetworkCanvasProps {
  query: string;
  hits: SearchHit[];
  network?: SearchProjectNetwork | null;
  expandedHeight?: boolean;
  onSelectHit: (hit: SearchHit) => void;
  onSelectProject: (projectId: string, projectName?: string | null) => void;
}

type ProductionStage = 0 | 1 | 2 | 3; // 0: Input Data, 1: Script/Model, 2: Output Plot/Image, 3: Doc/Slide/Session

interface LaidTargetNode {
  key: string;
  fileId: string | null;
  hit: SearchHit;
  stage: ProductionStage;
  projectId: string | null;
  projectName: string;
  x: number;
  y: number;
  w: number;
  h: number;
  isPrimary: boolean;
  hasVisual: boolean;
}

interface LaidProjectEnclosure {
  key: string;
  projectId: string | null;
  projectName: string;
  shortLabel: string;
  hasPrimaryChild: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  targets: LaidTargetNode[];
  relatedProjects: SearchProjectNetworkRelation[];
}

interface LaidCausalWire {
  id: string;
  from: LaidTargetNode;
  to: LaidTargetNode;
  direct: boolean;
  crossProject: boolean;
  sourceLine?: number | null;
}

function classifyHitProductionStage(hit: SearchHit): ProductionStage {
  const ext = extractNormalizedExt(hit.ext || hit.title);
  if (
    hit.modality === "data" ||
    [".csv", ".dat", ".tsv", ".xlsx", ".xls", ".h5oina", ".raw"].includes(ext)
  ) {
    return 0;
  }
  if (
    hit.modality === "code" ||
    [".py", ".m", ".mlx", ".cpp", ".c", ".mph", ".js", ".ts"].includes(ext)
  ) {
    return 1;
  }
  if (
    hit.modality === "media" ||
    [".png", ".tif", ".tiff", ".emd", ".jpg", ".jpeg", ".webp", ".svg"].includes(ext)
  ) {
    return 2;
  }
  return 3;
}

function resolveHitCleanFileId(hit: SearchHit): string | null {
  const raw =
    hit.file_id ??
    (hit.entity_kind === "file" || hit.entity_kind === "slide"
      ? hit.entity_id.split(":")[0]
      : null);
  return raw ? raw.trim() || null : null;
}

/**
 * Synthesizes project groups on the client whenever backend `project_network` is omitted,
 * strictly bounded to <= 5 enclosures & <= 16 target cards (Ghoniem |V| <= 20 readability law!).
 */
function ensureProjectNetwork(
  hits: SearchHit[],
  backendNet?: SearchProjectNetwork | null
): SearchProjectNetworkNode[] {
  if (backendNet && backendNet.projects && backendNet.projects.length > 0) {
    return backendNet.projects.slice(0, 5);
  }

  const byProj = new Map<string, SearchProjectNetworkNode>();
  const topGlobalScores = [...hits]
    .sort((a, b) => b.score - a.score)
    .slice(0, 4)
    .map((h) => h.doc_id);
  const primaryDocSet = new Set(topGlobalScores);

  for (const hit of hits) {
    const pid = hit.project_id || "__unassigned__";
    const pname =
      hit.project_name ||
      (hit.entity_kind === "project" ? hit.title : "公共/未归属资料");
    let group = byProj.get(pid);
    if (!group) {
      group = {
        project_id: hit.project_id,
        project_name: pname,
        short_label: pname,
        hit_count: 0,
        max_score: hit.score,
        top_targets: [],
      };
      byProj.set(pid, group);
    }
    group.hit_count += 1;
    if (hit.score > group.max_score) group.max_score = hit.score;
    if (group.top_targets.length < 4 && hit.entity_kind !== "project") {
      group.top_targets.push({
        ...hit,
        is_primary_target:
          hit.is_primary_target ?? primaryDocSet.has(hit.doc_id),
      });
    }
  }

  for (const hit of hits) {
    const pid = hit.project_id || hit.entity_id || "__unassigned__";
    const group = byProj.get(pid);
    if (group && group.top_targets.length === 0) {
      group.top_targets.push({
        ...hit,
        is_primary_target: hit.is_primary_target ?? true,
      });
    }
  }

  return Array.from(byProj.values())
    .filter((g) => g.top_targets.length > 0)
    .sort((a, b) => b.max_score - a.max_score)
    .slice(0, 5);
}

const STAGE_MINI_LABEL: Record<ProductionStage, string> = {
  0: "原始数据",
  1: "计算方法",
  2: "结果图表",
  3: "文档/结论",
};

/* ---------------------------------------------------------------------------
 * Memoized Spatial Target Card Inside Gestalt Common Region Enclosure
 * --------------------------------------------------------------------------- */
const SpatialTargetCard = memo(function SpatialTargetCard({
  node,
  query,
  farLod,
  astLine,
  onSelectHit,
}: {
  node: LaidTargetNode;
  query: string;
  farLod: boolean;
  astLine?: number | null;
  onSelectHit: (hit: SearchHit) => void;
}) {
  const { hit, isPrimary, hasVisual, projectName, fileId } = node;

  const firstLoc = hit.match_locations?.[0] ?? null;
  const matchedPage = firstLoc?.page ?? firstLoc?.slide_no ?? hit.slide_no ?? null;

  const mediaId =
    hit.entity_kind === "media" ? hit.entity_id.split(":")[0] : null;

  const resolvedThumb = useMemo(
    () =>
      resolveFileThumbUrl({
        thumbUrl: hit.thumb_url,
        fileId,
        mediaId,
        ext: hit.ext,
        name: hit.title,
        width: 360,
        page: matchedPage,
      }),
    [hit.thumb_url, fileId, mediaId, hit.ext, hit.title, matchedPage]
  );

  const summary = useMemo(
    () =>
      formatHumanSummary({
        humanSummary: hit.human_summary,
        snippet: hit.snippet,
        subtitle: hit.subtitle,
        name: hit.title,
        ext: hit.ext,
        relPath: hit.rel_path,
        verificationTier: hit.verification_tier,
        deliverableRole: hit.deliverable_role,
      }),
    [
      hit.human_summary,
      hit.snippet,
      hit.subtitle,
      hit.title,
      hit.ext,
      hit.rel_path,
      hit.verification_tier,
      hit.deliverable_role,
    ]
  );

  const roleBadge = useMemo(
    () =>
      resolveDeliverableRoleBadge({
        deliverableRole: hit.deliverable_role,
        roleBadge: hit.role_badge,
        verificationTier: hit.verification_tier,
        reviewState: hit.review_state,
        adoptionState: hit.adoption_state,
        isCanonical: hit.is_canonical,
        name: hit.title,
        relPath: hit.rel_path,
        humanSummary: summary,
      }),
    [
      hit.deliverable_role,
      hit.role_badge,
      hit.verification_tier,
      hit.review_state,
      hit.adoption_state,
      hit.is_canonical,
      hit.title,
      hit.rel_path,
      summary,
    ]
  );

  const handleMouseEnter = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      triggerUniversalPeek(
        {
          fileId,
          name: hit.title,
          relPath: hit.rel_path,
          absPath: hit.abs_path,
          ext: hit.ext,
          sizeBytes: hit.size_bytes,
          mtimeIso: hit.updated_at,
          projectId: hit.project_id,
          projectName,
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
    },
    [hit, fileId, projectName, resolvedThumb, query]
  );

  return (
    <div
      data-canvas-card="true"
      role="button"
      tabIndex={0}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={() => scheduleDismissUniversalPeek()}
      onClick={(e) => {
        e.stopPropagation();
        if (
          handleAltClickStructure(e, {
            projectId: hit.project_id,
            targetFileId: fileId,
            fallbackTitle: projectName || hit.title,
          })
        ) {
          return;
        }
        dismissUniversalPeekImmediate();
        onSelectHit(hit);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          dismissUniversalPeekImmediate();
          onSelectHit(hit);
        }
      }}
      style={{
        left: `${node.x}px`,
        top: `${node.y}px`,
        width: `${node.w}px`,
        height: `${node.h}px`,
      }}
      className={`group/netcard absolute z-20 rounded-[11px] border p-2 flex items-start gap-2.5 cursor-pointer select-none transition-colors ${
        isPrimary
          ? "atlas-target-beacon border-amber-500/85 bg-[var(--atlas-surface)]"
          : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/96 hover:border-[var(--atlas-accent)]"
      }`}
    >
      {hasVisual ? (
        <InlineFileThumb
          fileId={fileId}
          mediaId={mediaId}
          thumbUrl={resolvedThumb}
          name={hit.title}
          ext={hit.ext}
          relPath={hit.rel_path}
          absPath={hit.abs_path}
          projectId={hit.project_id}
          page={matchedPage}
          widthPx={88}
          heightPx={64}
          fitNaturalHeight
          showExtBadge={false}
          className="!rounded-[7px] mt-0.5 shadow-2xs"
        />
      ) : (
        <div className="mt-0.5 w-8 h-8 rounded-[7px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] flex items-center justify-center shrink-0">
          {hit.entity_kind === "project" || hit.modality === "project" ? (
            <ProjectShapeIcon
              shape={
                getProjectGeometry({ id: hit.entity_id, name: hit.title }).shape
              }
              size={17}
            />
          ) : hit.entity_kind === "conversation" ||
            hit.entity_kind === "anchor" ||
            hit.modality === "session" ? (
            <SignalCassetteIcon size={16} />
          ) : (
            <FileTypeGlyph
              name={hit.title}
              ext={
                hit.ext ||
                (hit.entity_kind === "slide" ? ".pptx" : undefined)
              }
              relPath={hit.rel_path}
              size={19}
            />
          )}
        </div>
      )}

      <div className="min-w-0 flex-1 flex flex-col justify-between h-full overflow-hidden">
        <div className="space-y-1 min-w-0">
          <div className="flex items-center justify-between gap-1">
            <div className="text-[11.5px] font-semibold text-[var(--atlas-ink)] group-hover/netcard:text-[var(--atlas-accent)] truncate leading-snug">
              {hit.entity_kind === "file" ||
              hit.entity_kind === "media" ||
              hit.entity_kind === "slide"
                ? hit.title
                : cleanPreviewText(hit.title)}
            </div>
            {firstLoc ? (
              <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded font-mono text-[9px] font-semibold bg-amber-500/16 text-amber-700 dark:text-amber-300 shrink-0">
                <MapPin className="w-2.5 h-2.5" />
                {firstLoc.label}
              </span>
            ) : astLine ? (
              <span className="px-1 py-0.2 rounded font-mono text-[8.5px] bg-sky-500/15 text-sky-600 dark:text-sky-300 shrink-0">
                L{astLine}
              </span>
            ) : null}
          </div>

          {!farLod && (
            <div
              className={`text-[10.5px] line-clamp-2 leading-snug ${
                roleBadge.tone === "ai_trash" || roleBadge.tone === "env_dep"
                  ? "text-[var(--atlas-ink-muted)] opacity-75"
                  : "text-[var(--atlas-ink-secondary)]"
              }`}
            >
              {highlightTextWithQuery(summary, query)}
            </div>
          )}
        </div>

        <div className="flex items-center justify-between gap-1 pt-0.5">
          <span className="text-[9px] font-mono text-[var(--atlas-ink-muted)] truncate">
            {STAGE_MINI_LABEL[node.stage]}
          </span>

          {!farLod && (
            <div className="flex items-center gap-1 shrink-0">
              {(hit.project_id || fileId) && (
                <StructureTriggerButton
                  projectId={hit.project_id}
                  targetFileId={fileId}
                  fallbackTitle={projectName}
                  iconOnly
                  className="!p-1"
                />
              )}
              {(hit.abs_path || fileId || mediaId) && (
                <CopyPathButton
                  absPath={hit.abs_path}
                  relPath={hit.rel_path}
                  fileId={fileId}
                  mediaId={mediaId}
                  fileName={hit.title}
                  projectId={hit.project_id}
                  iconOnly
                  className="!w-6 !h-6 !p-0"
                />
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

export function SearchHitNetworkCanvas({
  query,
  hits,
  network,
  expandedHeight = false,
  onSelectHit,
  onSelectProject,
}: SearchHitNetworkCanvasProps) {
  const stageRef = useRef<HTMLDivElement>(null);
  const [stageSize, setStageSize] = useState({ width: 1120, height: expandedHeight ? 470 : 340 });
  const [transform, setTransform] = useState({ x: 20, y: 16, k: 0.92 });
  const [isPanning, setIsPanning] = useState(false);
  const restoredTransformRef = useRef<{
    query: string;
    transform: { x: number; y: number; k: number };
  } | null>(null);
  const canvasHistoryRef = useRef({ query, transform });
  canvasHistoryRef.current = { query, transform };

  useEffect(() => {
    return registerUiStateProvider("searchNetworkCanvas", {
      capture: () => ({ ...canvasHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as {
          query?: string;
          transform?: { x: number; y: number; k: number };
        };
        if (
          snap.transform &&
          typeof snap.transform.x === "number" &&
          typeof snap.transform.y === "number" &&
          typeof snap.transform.k === "number"
        ) {
          restoredTransformRef.current = {
            query: snap.query ?? "",
            transform: snap.transform,
          };
          setTransform(snap.transform);
        }
      },
    });
  }, []);
  const dragStateRef = useRef<{
    active: boolean;
    startX: number;
    startY: number;
    originX: number;
    originY: number;
  }>({
    active: false,
    startX: 0,
    startY: 0,
    originX: 0,
    originY: 0,
  });

  const projectGroups = useMemo(
    () => ensureProjectNetwork(hits, network),
    [hits, network]
  );

  // Gestalt Common Region Enclosures + Horizontal Production-Chain Target Layout (Ghoniem |V| <= 20!)
  const layout = useMemo(() => {
    const encLeft = 36;
    const padX = 16;
    const headerH = 34;
    const padBottom = 14;
    const cardW = 296;
    const cardH = 92;
    const gapX = 36;

    let cursorY = 18;
    let maxRight = 640;
    let targetBudgetRemaining = 16; // Hard |V| <= 20 cap (<= 16 targets across <= 5 project enclosures)
    let totalTargets = 0;

    const enclosures: LaidProjectEnclosure[] = [];
    const targetByFileId = new Map<string, LaidTargetNode>();
    const allLaidTargets: LaidTargetNode[] = [];

    for (let pIdx = 0; pIdx < projectGroups.length; pIdx += 1) {
      if (targetBudgetRemaining <= 0) break;
      const pg = projectGroups[pIdx];
      const rawSlice = (pg.top_targets || []).slice(0, Math.min(4, targetBudgetRemaining));
      if (rawSlice.length === 0) continue;

      // Sort targets Left -> Right by Scientific Production Stage (Input Data -> Script -> Plot -> Deliverable)
      const stagedTargets = rawSlice
        .map((hit, origIdx) => ({
          hit,
          origIdx,
          stage: classifyHitProductionStage(hit),
        }))
        .sort((a, b) => a.stage - b.stage || a.origIdx - b.origIdx);

      const encTop = cursorY;
      const cardsY = encTop + headerH;
      const laidTargets: LaidTargetNode[] = [];

      stagedTargets.forEach((item, tIdx) => {
        const { hit, stage } = item;
        const fid = resolveHitCleanFileId(hit);
        const mid =
          hit.entity_kind === "media" ? hit.entity_id.split(":")[0] : null;
        const hasVisual =
          Boolean(
            resolveFileThumbUrl({
              thumbUrl: hit.thumb_url,
              fileId: fid,
              mediaId: mid,
              ext: hit.ext,
              name: hit.title,
              width: 360,
            })
          );
        const isPrimary =
          Boolean(hit.is_primary_target) || (pIdx === 0 && tIdx === 0);
        const tx = encLeft + padX + tIdx * (cardW + gapX);

        const node: LaidTargetNode = {
          key: `${pg.project_id ?? "unassigned"}-${hit.entity_kind}-${hit.entity_id}-${hit.doc_id}`,
          fileId: fid,
          hit,
          stage,
          projectId: pg.project_id,
          projectName: pg.project_name,
          x: tx,
          y: cardsY,
          w: cardW,
          h: cardH,
          isPrimary,
          hasVisual,
        };
        laidTargets.push(node);
        allLaidTargets.push(node);
        if (fid && !targetByFileId.has(fid)) {
          targetByFileId.set(fid, node);
        }
        totalTargets += 1;
        targetBudgetRemaining -= 1;
      });

      const encW = padX * 2 + laidTargets.length * cardW + Math.max(0, laidTargets.length - 1) * gapX;
      const encH = headerH + cardH + padBottom;
      if (encLeft + encW > maxRight) maxRight = encLeft + encW;

      enclosures.push({
        key: pg.project_id || `proj-${pIdx}`,
        projectId: pg.project_id,
        projectName: pg.project_name,
        shortLabel: pg.short_label || pg.project_name,
        hasPrimaryChild: laidTargets.some((t) => t.isPrimary),
        x: encLeft,
        y: encTop,
        w: encW,
        h: encH,
        targets: laidTargets,
        relatedProjects: pg.related_projects ?? [],
      });

      cursorY += encH + 22;
    }

    // Build File-to-File Causal Wires (spending edges ONLY on causal chains, zero membership star-spokes!)
    const causalWires: LaidCausalWire[] = [];
    const seenWirePairs = new Set<string>();
    const astLineByFileId = new Map<string, number>();

    for (const ce of (network?.causal_edges ?? []) as CausalEdgeRecord[]) {
      if (ce.source_line && ce.source_line > 0) {
        if (!astLineByFileId.has(ce.source_id)) astLineByFileId.set(ce.source_id, ce.source_line);
        if (!astLineByFileId.has(ce.target_id)) astLineByFileId.set(ce.target_id, ce.source_line);
      }
      const fromNode = targetByFileId.get(ce.source_id);
      const toNode = targetByFileId.get(ce.target_id);
      if (!fromNode || !toNode || fromNode.key === toNode.key) continue;
      const pairKey = `${fromNode.key}->${toNode.key}`;
      if (seenWirePairs.has(pairKey)) continue;
      seenWirePairs.add(pairKey);
      causalWires.push({
        id: `ce-${ce.id || pairKey}`,
        from: fromNode,
        to: toNode,
        direct: ce.evidence_state !== "inferred",
        crossProject: Boolean(ce.cross_project || fromNode.projectId !== toNode.projectId),
        sourceLine: ce.source_line,
      });
    }

    // Connect adjacent upstream -> downstream stages inside each enclosure when distinct stages co-hit
    for (const enc of enclosures) {
      for (let i = 0; i < enc.targets.length - 1; i += 1) {
        const a = enc.targets[i];
        const b = enc.targets[i + 1];
        if (b.stage > a.stage) {
          const pairKey = `${a.key}->${b.key}`;
          const revKey = `${b.key}->${a.key}`;
          if (!seenWirePairs.has(pairKey) && !seenWirePairs.has(revKey)) {
            seenWirePairs.add(pairKey);
            causalWires.push({
              id: `stage-${pairKey}`,
              from: a,
              to: b,
              direct: false,
              crossProject: false,
            });
          }
        }
      }
    }

    return {
      enclosures,
      allLaidTargets,
      causalWires: causalWires.slice(0, 12),
      astLineByFileId,
      totalTargets,
      worldW: maxRight + 32,
      worldH: Math.max(200, cursorY - 10),
    };
  }, [projectGroups, network?.causal_edges]);

  useLayoutEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (w > 100 && h > 100) {
        setStageSize({ width: w, height: h });
      }
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [expandedHeight]);

  const fitToView = useCallback(() => {
    const padX = 20;
    const padY = 16;
    const availW = Math.max(200, stageSize.width - padX * 2);
    const availH = Math.max(160, stageSize.height - padY * 2);
    const scaleX = availW / Math.max(1, layout.worldW);
    const scaleY = availH / Math.max(1, layout.worldH);
    const k = Math.max(0.48, Math.min(1.04, Math.min(scaleX, scaleY)));
    const x = Math.round((stageSize.width - layout.worldW * k) * 0.5);
    const y = Math.max(10, Math.round((stageSize.height - layout.worldH * k) * 0.5));
    setTransform({ x, y, k });
  }, [stageSize.width, stageSize.height, layout.worldW, layout.worldH]);

  useEffect(() => {
    const restored = restoredTransformRef.current;
    if (restored && restored.query === query) {
      restoredTransformRef.current = null;
      setTransform(restored.transform);
      return;
    }
    fitToView();
  }, [fitToView, query]);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const rect = el.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      setTransform((prev) => {
        const safeK = Number.isFinite(prev.k) && prev.k > 0 ? prev.k : 1;
        const nextK = Math.max(0.42, Math.min(1.85, safeK * factor));
        const ratio = nextK / safeK;
        return {
          k: nextK,
          x: mx - (mx - prev.x) * ratio,
          y: my - (my - prev.y) * ratio,
        };
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target?.closest("[data-canvas-card='true'], button")) return;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Ignore InvalidStateError on cancelled pointers
    }
    setIsPanning(true);
    dragStateRef.current = {
      active: true,
      startX: e.clientX,
      startY: e.clientY,
      originX: transform.x,
      originY: transform.y,
    };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragStateRef.current;
    if (!drag.active) return;
    const nextX = drag.originX + (e.clientX - drag.startX);
    const nextY = drag.originY + (e.clientY - drag.startY);
    if (!Number.isFinite(nextX) || !Number.isFinite(nextY)) return;
    setTransform((prev) => ({
      ...prev,
      x: nextX,
      y: nextY,
    }));
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragStateRef.current.active) return;
    dragStateRef.current.active = false;
    setIsPanning(false);
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore
    }
  };

  const encById = useMemo(
    () =>
      new Map(
        layout.enclosures
          .filter((p) => Boolean(p.projectId))
          .map((p) => [p.projectId!, p])
      ),
    [layout.enclosures]
  );

  // Preserve multi-type cross-project relations (capped at <= 8 sparse arcs)
  const crossProjectArcs = useMemo(() => {
    const arcsByKey = new Map<
      string,
      {
        key: string;
        from: LaidProjectEnclosure;
        to: LaidProjectEnclosure;
        mutual: boolean;
      }
    >();

    for (const enc of layout.enclosures) {
      if (!enc.projectId) continue;
      for (const rel of enc.relatedProjects) {
        const peer = encById.get(rel.target_project_id);
        if (!peer || !peer.projectId || peer.projectId === enc.projectId) continue;
        const pairKey = [enc.projectId, peer.projectId].sort().join("|");
        const typeKey = rel.edge_type || rel.relation || "rel";
        const fullKey = `${pairKey}::${typeKey}`;
        const existing = arcsByKey.get(fullKey);
        if (!existing) {
          arcsByKey.set(fullKey, {
            key: fullKey,
            from: enc,
            to: peer,
            mutual: rel.direction === "mutual",
          });
        } else if (existing.from.projectId !== enc.projectId) {
          existing.mutual = true;
        }
      }
    }

    return Array.from(arcsByKey.values()).slice(0, 8);
  }, [layout.enclosures, encById]);

  if (layout.enclosures.length === 0) return null;

  const farLod = transform.k < 0.72;

  return (
    <div className="rounded-[14px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)]/55 overflow-hidden">
      {/* Minimal Canvas Control Header */}
      <div className="px-3.5 py-1.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)]/80 flex items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2 text-[11px] text-[var(--atlas-ink-secondary)]">
          <span className="font-semibold text-[var(--atlas-ink)]">
            跨课题命中关系
          </span>
        </div>

        <div className="flex items-center gap-1">
          <IconActionBtn
            size="xs"
            icon={<ZoomIn className="w-3.5 h-3.5" />}
            label="放大画布"
            onClick={() =>
              setTransform((p) => ({ ...p, k: Math.min(1.85, p.k * 1.16) }))
            }
          />
          <IconActionBtn
            size="xs"
            icon={<ZoomOut className="w-3.5 h-3.5" />}
            label="缩小画布"
            onClick={() =>
              setTransform((p) => ({ ...p, k: Math.max(0.42, p.k * 0.86) }))
            }
          />
          <IconActionBtn
            size="xs"
            icon={<RotateCcw className="w-3.5 h-3.5" />}
            label="自适应居中"
            onClick={fitToView}
          />
          <UsageHelpPopover
            items={[
              "拖拽空白区域平移画布 · 滚轮缩放",
              "悬停卡片预览精确命中页码/行号与大图",
              "点击卡片打开文件 · Alt+点击查看在项目中的位置",
            ]}
          />
        </div>
      </div>

      {/* Interactive Spatial Canvas Stage */}
      <div
        ref={stageRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        className={`relative w-full overflow-hidden atlas-grid-bg cursor-grab active:cursor-grabbing ${
          expandedHeight ? "h-[480px]" : "h-[330px]"
        }`}
      >
        <div
          style={{
            width: `${layout.worldW}px`,
            height: `${layout.worldH}px`,
            transform: `translate3d(${transform.x}px, ${transform.y}px, 0) scale(${transform.k})`,
            transformOrigin: "0 0",
            willChange: isPanning ? "transform" : undefined,
          }}
          className="relative"
        >
          {/* Layer 1: Gestalt Common Region Project Enclosures (Replaces wasted star-spoke membership wires!) */}
          {layout.enclosures.map((enc) => {
            const geo = getProjectGeometry({
              id: enc.projectId,
              name: enc.projectName,
            });
            return (
              <div
                key={enc.key}
                style={{
                  left: `${enc.x}px`,
                  top: `${enc.y}px`,
                  width: `${enc.w}px`,
                  height: `${enc.h}px`,
                }}
                className={`absolute z-10 rounded-[15px] border transition-colors ${
                  enc.hasPrimaryChild
                    ? "border-amber-500/45 bg-amber-500/[0.035]"
                    : "border-[var(--atlas-border-strong)]/65 bg-[var(--atlas-surface)]/45"
                }`}
              >
                <div className="h-[32px] px-3 flex items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!enc.projectId) return;
                      if (
                        handleAltClickStructure(e, {
                          projectId: enc.projectId,
                          fallbackTitle: enc.projectName,
                        })
                      ) {
                        return;
                      }
                      dismissUniversalPeekImmediate();
                      onSelectProject(enc.projectId, enc.projectName);
                    }}
                    className="inline-flex items-center gap-1.5 text-left group/eh hover:text-[var(--atlas-accent)] transition-colors min-w-0"
                  >
                    <ProjectShapeIcon
                      shape={geo.shape}
                      color={enc.hasPrimaryChild ? "#f59e0b" : "var(--atlas-accent)"}
                      size={13}
                    />
                    <span className="text-[11.5px] font-semibold text-[var(--atlas-ink)] group-hover/eh:text-[var(--atlas-accent)] truncate">
                      {enc.shortLabel}
                    </span>
                    <ArrowUpRight className="w-3 h-3 text-[var(--atlas-ink-muted)] opacity-0 group-hover/eh:opacity-100 transition-opacity" />
                  </button>

                  {!farLod && enc.projectId && (
                    <StructureTriggerButton
                      projectId={enc.projectId}
                      fallbackTitle={enc.projectName}
                      iconOnly
                      className="!p-1"
                    />
                  )}
                </div>
              </div>
            );
          })}

          {/* Layer 2: File-to-File Causal Production Wires & Cross-Project Shared-Evidence Arcs */}
          <svg
            width={layout.worldW}
            height={layout.worldH}
            className="pointer-events-none absolute inset-0 z-15 overflow-visible"
            aria-hidden="true"
          >
            <defs>
              <marker
                id="atlas-search-direct-arrow"
                viewBox="0 0 8 8"
                refX="6.5"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#f59e0b" />
              </marker>
              <marker
                id="atlas-search-stage-arrow"
                viewBox="0 0 8 8"
                refX="6.5"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="var(--atlas-accent)" fillOpacity="0.8" />
              </marker>
              <marker
                id="atlas-search-cross-arrow"
                viewBox="0 0 8 8"
                refX="6.5"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#8b5cf6" fillOpacity="0.85" />
              </marker>
            </defs>

            {/* File-to-File Causal & Pipeline Wires */}
            {layout.causalWires.map((wire) => {
              const sameRow = Math.abs(wire.from.y - wire.to.y) < 18;
              const goRight = wire.to.x >= wire.from.x;
              const x0 = sameRow
                ? goRight
                  ? wire.from.x + wire.from.w
                  : wire.from.x
                : wire.from.x + wire.from.w * 0.5;
              const y0 = sameRow
                ? wire.from.y + wire.from.h * 0.5
                : wire.to.y > wire.from.y
                  ? wire.from.y + wire.from.h
                  : wire.from.y;
              const x1 = sameRow
                ? goRight
                  ? wire.to.x
                  : wire.to.x + wire.to.w
                : wire.to.x + wire.to.w * 0.5;
              const y1 = sameRow
                ? wire.to.y + wire.to.h * 0.5
                : wire.to.y > wire.from.y
                  ? wire.to.y
                  : wire.to.y + wire.to.h;

              const midX = (x0 + x1) * 0.5;
              const midY = (y0 + y1) * 0.5;
              const d = sameRow
                ? `M ${x0} ${y0} C ${midX} ${y0}, ${midX} ${y1}, ${x1} ${y1}`
                : `M ${x0} ${y0} C ${x0} ${midY}, ${x1} ${midY}, ${x1} ${y1}`;

              return (
                <g key={wire.id}>
                  <path
                    d={d}
                    fill="none"
                    stroke={
                      wire.crossProject
                        ? "#22d3ee"
                        : wire.direct
                          ? "#f59e0b"
                          : "var(--atlas-accent)"
                    }
                    strokeWidth={wire.direct ? 2.1 : 1.45}
                    strokeDasharray={wire.crossProject || !wire.direct ? "5 4" : undefined}
                    strokeOpacity={wire.direct ? 0.92 : 0.65}
                    markerEnd={
                      wire.direct
                        ? "url(#atlas-search-direct-arrow)"
                        : "url(#atlas-search-stage-arrow)"
                    }
                  />
                  <circle
                    cx={x0}
                    cy={y0}
                    r="2.8"
                    fill={wire.direct ? "#f59e0b" : "var(--atlas-surface)"}
                    stroke={wire.crossProject ? "#22d3ee" : "#f59e0b"}
                    strokeWidth="1.5"
                  />
                </g>
              );
            })}

            {/* Cross-Project Enclosure Resonance Arcs */}
            {crossProjectArcs.map((arc, aIdx) => {
              const fromUpper = arc.from.y <= arc.to.y;
              const py0 = fromUpper ? arc.from.y + arc.from.h * 0.5 : arc.from.y + arc.from.h * 0.5;
              const py1 = arc.to.y + arc.to.h * 0.5;
              const px0 = arc.from.x;
              const px1 = arc.to.x;
              const bowX = Math.min(px0, px1) - (18 + (aIdx % 3) * 8);
              const midY = (py0 + py1) * 0.5;
              return (
                <path
                  key={`cross-${arc.key}`}
                  d={`M ${px0} ${py0} Q ${bowX} ${midY} ${px1} ${py1}`}
                  fill="none"
                  stroke="#8b5cf6"
                  strokeWidth="1.55"
                  strokeDasharray="4 4"
                  strokeOpacity="0.68"
                  markerEnd="url(#atlas-search-cross-arrow)"
                  markerStart={arc.mutual ? "url(#atlas-search-cross-arrow)" : undefined}
                />
              );
            })}
          </svg>

          {/* Layer 3: Target File / Micrograph / PPT / Session Cards */}
          {layout.allLaidTargets.map((tn) => (
            <SpatialTargetCard
              key={tn.key}
              node={tn}
              query={query}
              farLod={farLod}
              astLine={tn.fileId ? layout.astLineByFileId.get(tn.fileId) ?? null : null}
              onSelectHit={onSelectHit}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
