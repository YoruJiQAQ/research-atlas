import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "motion/react";
import { Delaunay } from "d3-delaunay";
import Graph from "graphology";
import {
  ArrowRight,
  ArrowUpRight,
  Compass,
  Maximize2,
  Minimize2,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type { GraphResponse, WorkspaceGroupsConfig } from "../types/atlas";
import type {
  GraphClue,
  GraphClueKind,
  GraphEdgeExtended,
  GraphFilterMode,
  GraphNodeExtended,
  GraphResponseExtended,
  ThemeMode,
} from "../types/ui";
import {
  cleanPreviewText,
  EDGE_TYPE_LABELS,
  isVisualPreviewableExt,
  resolveFileThumbUrl,
  STATUS_META,
} from "../lib/format";
import {
  FileTypeGlyph,
  getProjectGeometry,
  ProjectShapeIcon,
  resolveProjectVisualStatus,
  type ProjectShapeKind,
} from "./Glyphs";
import {
  ApertureReticleIcon,
  CornerTicks,
  IconActionBtn,
  LanternSlideIcon,
  SignalCassetteIcon,
  TactileButton,
  UsageHelpPopover,
} from "./TactileUI";
import {
  CopyPathButton,
  InlineFileThumb,
  isUniversalPeekHovered,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import {
  StructureTriggerButton,
  summonProjectSpotlightLateral,
} from "./ProjectStructurePopover";

type PlanetTerritory = "msc" | "phd" | "bridge" | "independent" | "reference";

interface CustomHomeCoord {
  nx: number;
  ny: number;
}

const CUSTOM_HOMES_STORAGE_KEY = "atlas-constellation-custom-homes-v2";

function loadCustomHomes(): Record<string, CustomHomeCoord> {
  try {
    const raw = localStorage.getItem(CUSTOM_HOMES_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, CustomHomeCoord>;
    if (!parsed || typeof parsed !== "object") return {};
    const clean: Record<string, CustomHomeCoord> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (
        v &&
        typeof v.nx === "number" &&
        typeof v.ny === "number" &&
        Number.isFinite(v.nx) &&
        Number.isFinite(v.ny)
      ) {
        clean[k] = {
          nx: Math.max(0.04, Math.min(0.96, v.nx)),
          ny: Math.max(0.06, Math.min(0.94, v.ny)),
        };
      }
    }
    return clean;
  } catch {
    return {};
  }
}

function saveCustomHome(nodeId: string, nx: number, ny: number): void {
  try {
    const cur = loadCustomHomes();
    cur[nodeId] = {
      nx: Math.max(0.04, Math.min(0.96, nx)),
      ny: Math.max(0.06, Math.min(0.94, ny)),
    };
    localStorage.setItem(CUSTOM_HOMES_STORAGE_KEY, JSON.stringify(cur));
  } catch {
    // Ignore storage quota errors
  }
}

function clearCustomHomes(): void {
  try {
    localStorage.removeItem(CUSTOM_HOMES_STORAGE_KEY);
  } catch {
    // Ignore
  }
}

function deterministicUnitHash(seed: string): number {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i += 1) {
    h ^= seed.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 10000) / 10000;
}

interface BodyNode {
  id: string;
  data: GraphNodeExtended;
  shape: ProjectShapeKind;
  tier: 1 | 2 | 3;
  territory: PlanetTerritory;
  mass: number;
  radius: number;
  canonicalHomeX: number;
  canonicalHomeY: number;
  homeX: number;
  homeY: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
  orbitPhase: number;
  orbitSpeed: number;
  orbitAmp: number;
  // Smooth continuous visual interpolation (zero binary 1-frame snaps!)
  animAlpha: number;
  animScale: number;
  animGlow: number;
  gravInfluence: number;
  ringAngle: number;
  // Resolved + smoothly interpolated node-label placement
  labelText: string;
  labelW: number;
  labelH: number;
  labelOffsetX: number;
  labelOffsetY: number;
  animLabelX: number;
  animLabelY: number;
  labelInitialized: boolean;
}

interface BodyEdge {
  id: string;
  sourceId: string;
  targetId: string;
  data: GraphEdgeExtended;
  bundledRelations: GraphEdgeExtended[];
  isAutonomous: boolean;
  keyword: string;
  curveSign: number;
  curveScale: number;
  // Continuous edge interpolation
  animAlpha: number;
  animWidth: number;
  pulsePhase: number;
  // Non-linear edge keyword pill animation + continuous gradient-flow equilibrium + 2nd-order spring
  pillProgress: number;
  pillDelay: number;
  pillEntering: boolean;
  pillInitialized: boolean;
  bestT: number;
  bestOffset: number;
  pillX: number;
  pillY: number;
  pillVx: number;
  pillVy: number;
  pillTargetX: number;
  pillTargetY: number;
  anchorCurveX: number;
  anchorCurveY: number;
  pillW: number;
  pillH: number;
}

interface RectBox {
  cx: number;
  cy: number;
  hw: number;
  hh: number;
}

interface WayfindingTarget {
  kind: "node" | "edge";
  id: string;
  x: number;
  y: number;
}

interface DustMote {
  x: number;
  y: number;
  vx: number;
  vy: number;
  baseVx: number;
  baseVy: number;
  depth: 0 | 1 | 2;
  radius: number;
  shape: "dot" | "diamond";
  phase: number;
  twinkleSpeed: number;
  tint: "accent" | "orbit" | "verified" | "neutral";
  alphaBase: number;
}

interface SparkParticle {
  active: boolean;
  x: number;
  y: number;
  vx: number;
  vy: number;
  age: number;
  life: number;
  size: number;
  shape: "diamond" | "dot";
  color: string;
  rot: number;
  vRot: number;
}

const DUST_COUNT = 76;
const MAX_SPARKS = 90;

function createDustPool(width: number, height: number): DustMote[] {
  const pool: DustMote[] = [];
  const tints: DustMote["tint"][] = ["accent", "neutral", "neutral", "verified", "orbit", "neutral"];
  for (let i = 0; i < DUST_COUNT; i += 1) {
    // Deterministic golden-ratio Halton-like spread for balanced starfield distribution
    const u = ((i * 0.61803398875 + 0.13) % 1 + 1) % 1;
    const v = ((i * 0.38196601125 * 1.73205 + 0.27) % 1 + 1) % 1;
    const depth = (i % 3) as 0 | 1 | 2;
    const speedScale = depth === 0 ? 3.2 : depth === 1 ? 6.2 : 10.5;
    const driftAng = ((i * 2.399963) % (Math.PI * 2));
    const baseVx = Math.cos(driftAng) * speedScale;
    const baseVy = Math.sin(driftAng) * speedScale * 0.65;
    pool.push({
      x: u * Math.max(360, width),
      y: v * Math.max(280, height),
      vx: baseVx,
      vy: baseVy,
      baseVx,
      baseVy,
      depth,
      radius: depth === 0 ? 0.85 : depth === 1 ? 1.35 : 1.95,
      shape: i % 4 === 0 ? "diamond" : "dot",
      phase: (i * 1.31) % (Math.PI * 2),
      twinkleSpeed: 0.9 + (i % 7) * 0.26,
      tint: tints[i % tints.length],
      alphaBase: depth === 0 ? 0.14 : depth === 1 ? 0.24 : 0.36,
    });
  }
  return pool;
}

function createSparkRingBuffer(): SparkParticle[] {
  const arr: SparkParticle[] = [];
  for (let i = 0; i < MAX_SPARKS; i += 1) {
    arr.push({
      active: false,
      x: 0,
      y: 0,
      vx: 0,
      vy: 0,
      age: 0,
      life: 0.4,
      size: 2,
      shape: "dot",
      color: "#0ea5a4",
      rot: 0,
      vRot: 0,
    });
  }
  return arr;
}

interface ConstellationGraphProps {
  isActive?: boolean;
  graph: GraphResponse | null;
  loading: boolean;
  theme: ThemeMode;
  domain?: "research" | "general" | "all";
  workspaceGroups?: WorkspaceGroupsConfig;
  activeGroupId?: string;
  onGroupChange?: (groupId: string) => void;
  filterMode: GraphFilterMode;
  onFilterModeChange: (mode: GraphFilterMode) => void;
  selectedNodeId: string | null;
  onSelectProject: (projectId: string) => void;
  onSelectSession?: (sessionId: string, coordinate?: number | null) => void;
  onOpenClue?: (clue: GraphClue) => void;
}

const FILTER_OPTIONS: Array<{ id: GraphFilterMode; label: string }> = [
  { id: "all", label: "全部关系" },
  { id: "hierarchy", label: "仅子母层级" },
  { id: "cross", label: "跨项目关联" },
  { id: "sessions", label: "含关键对话" },
];

const CURVE_CANDIDATE_TS = [0.32, 0.42, 0.5, 0.58, 0.68];
const CURVE_NORMAL_OFFSETS = [0, 20, -20, 34, -34];

function ClueRelicIcon({
  kind,
  name,
  ext,
  relPath,
  size = 16,
}: {
  kind: GraphClueKind;
  name?: string | null;
  ext?: string | null;
  relPath?: string | null;
  size?: number;
}) {
  if (kind === "anchor") return <SignalCassetteIcon size={size} />;
  if (name || ext || relPath) {
    return <FileTypeGlyph name={name} ext={ext} relPath={relPath} size={size + 2} />;
  }
  if (kind === "slide") return <LanternSlideIcon size={size} />;
  if (kind === "media") return <ApertureReticleIcon size={size} />;
  return <FileTypeGlyph name={name} ext={ext} relPath={relPath} size={size + 2} />;
}

function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

function easeOutCubic(t: number): number {
  const u = 1 - clamp(t, 0, 1);
  return 1 - u * u * u;
}

function smoothstep(t: number): number {
  const x = clamp(t, 0, 1);
  return x * x * (3 - 2 * x);
}

function easeOutBack(t: number): number {
  const x = clamp(t, 0, 1);
  const c1 = 1.42;
  const c3 = c1 + 1;
  return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
}

function estimatePillWidth(text: string, fontSize = 10.5, padX = 14): number {
  let w = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    w += code > 255 ? fontSize * 0.98 : fontSize * 0.58;
  }
  return Math.max(38, Math.ceil(w + padX));
}

function isHierarchyEdgeType(edgeType: string): boolean {
  return (
    edgeType === "parent_of" ||
    edgeType === "parent_child" ||
    edgeType === "umbrella"
  );
}

function isProjectNode(
  node: GraphNodeExtended | null | undefined
): node is GraphNodeExtended & { kind: "project" } {
  return Boolean(node && node.id && node.kind === "project");
}

function isConversationNode(
  node: GraphNodeExtended | null | undefined
): node is GraphNodeExtended & { kind: "conversation" } {
  return Boolean(node && node.id && node.kind === "conversation");
}

function isConstellationVisibleNode(
  node: GraphNodeExtended | null | undefined,
  filterMode: GraphFilterMode
): node is GraphNodeExtended {
  if (!node || !node.id) return false;
  if (node.kind === "project") return true;
  if (filterMode === "sessions" && node.kind === "conversation") return true;
  return false;
}

function resolveTargetProjectId(
  node: GraphNodeExtended | null | undefined,
  projectIdSet: ReadonlySet<string>
): string | null {
  if (!node || !node.id) return null;
  if (node.kind === "project") {
    return node.project_id && projectIdSet.has(node.project_id)
      ? node.project_id
      : node.id;
  }
  if (node.project_id && projectIdSet.has(node.project_id)) {
    return node.project_id;
  }
  return null;
}

function distillEdgeKeyword(
  edge: GraphEdgeExtended,
  srcNode?: GraphNodeExtended | null,
  tgtNode?: GraphNodeExtended | null
): string {
  const raw = (edge.label || "").trim();
  const fallback = EDGE_TYPE_LABELS[edge.edge_type] || edge.edge_type || "关联";
  if (!raw || raw.toLowerCase() === "umbrella" || raw.toLowerCase() === "parent_child") {
    return fallback;
  }

  const lower = raw.toLowerCase();
  const ctxLower = `${lower} ${(edge.evidence_anchor || "").toLowerCase()} ${(srcNode?.label || "").toLowerCase()} ${(tgtNode?.label || "").toLowerCase()}`;

  // Distinguish common scientific/engineering link categories concisely
  if (/rtt|非平衡空位|vacancy.*continuum/.test(lower)) return "非平衡空位 / RTT";
  if (/dissolution|溶解/.test(lower) && /pulse|脉冲|precip/.test(ctxLower)) return "脉冲溶解机制";
  if (/kmc|生长|growth|precip/.test(lower)) return "动力学模拟";
  if (/红外|ir\b|测温|热像|thermal|lcm|标定/.test(lower)) return "热像与标定";
  if (/fsa|反演|inversion/.test(lower)) return "反演分析复用";
  if (/ebsd|h5oina/.test(lower)) return "EBSD 表征解析";
  if (/sop|原位|表征|equipment|sem|tem/.test(lower)) return "实验表征规程";
  if (/comsol|mcp|fvm/.test(lower)) return "多物理场仿真";
  if (/dislocation|位错|pinning|钉扎/.test(lower)) return "位错交互机制";
  if (/同源核验|shared.*sha|exact.*asset/.test(lower)) return "同源核验文件";
  if (/跨课题引用|方法\/资料复用|cross[- ]?project/.test(lower)) return "跨项目引用";
  if (/子母|parent|umbrella|child/.test(lower) || isHierarchyEdgeType(edge.edge_type)) {
    return "子项目";
  }

  const cleaned = raw
    .replace(/\([^)]*\)/g, "")
    .replace(/（[^）]*）/g, "")
    .replace(/^共享(物理)?/, "")
    .split(/[;；。，,]/)[0]
    .trim();

  if (!cleaned) return fallback;
  if (cleaned.length <= 14) return cleaned;
  return `${cleaned.slice(0, 12)}…`;
}

function computeNodeRadius(
  node: GraphNodeExtended,
  shape: ProjectShapeKind,
  tier: 1 | 2 | 3 = 3
): number {
  if (node.kind === "conversation") return 7.2;
  if (node.kind === "file" || node.kind === "media") return 6.5;
  if (node.kind === "concept") return 9;
  if (shape === "umbrella") return 21.0;
  if (tier === 1) return 16.4;
  const safeSMain = Number.isFinite(node.s_main) ? Math.max(0, node.s_main) : 0;
  const base = 11.4 + Math.min(5.2, Math.log1p(safeSMain * 3.2) * 2.1);
  if (tier === 2) return clamp(base * 0.96, 12.6, 15.2);
  return clamp(base * 0.9, 11.4, 14.0);
}

function getTerritoryPalette(territory: PlanetTerritory, isDark: boolean) {
  switch (territory) {
    case "msc":
      return isDark
        ? {
            core: "rgba(16, 185, 129, 0.21)",
            mid: "rgba(45, 212, 191, 0.085)",
            wisp: "rgba(20, 184, 166, 0.11)",
            ring: "rgba(52, 211, 153, 0.30)",
            filament: "#34d399",
          }
        : {
            core: "rgba(16, 185, 129, 0.15)",
            mid: "rgba(13, 148, 136, 0.065)",
            wisp: "rgba(20, 184, 166, 0.08)",
            ring: "rgba(5, 150, 105, 0.25)",
            filament: "#059669",
          };
    case "phd":
      return isDark
        ? {
            core: "rgba(56, 189, 248, 0.22)",
            mid: "rgba(99, 102, 241, 0.09)",
            wisp: "rgba(129, 140, 248, 0.11)",
            ring: "rgba(56, 189, 248, 0.30)",
            filament: "#38bdf8",
          }
        : {
            core: "rgba(14, 165, 233, 0.15)",
            mid: "rgba(79, 70, 229, 0.065)",
            wisp: "rgba(99, 102, 241, 0.08)",
            ring: "rgba(2, 132, 199, 0.25)",
            filament: "#0284c7",
          };
    case "bridge":
      return isDark
        ? {
            core: "rgba(251, 191, 36, 0.20)",
            mid: "rgba(34, 211, 238, 0.085)",
            wisp: "rgba(245, 158, 11, 0.11)",
            ring: "rgba(251, 191, 36, 0.32)",
            filament: "#fbbf24",
          }
        : {
            core: "rgba(245, 158, 11, 0.15)",
            mid: "rgba(14, 165, 164, 0.06)",
            wisp: "rgba(217, 119, 6, 0.08)",
            ring: "rgba(217, 119, 6, 0.25)",
            filament: "#d97706",
          };
    case "reference":
      return isDark
        ? {
            core: "rgba(148, 163, 184, 0.17)",
            mid: "rgba(56, 189, 248, 0.06)",
            wisp: "rgba(100, 116, 139, 0.09)",
            ring: "rgba(148, 163, 184, 0.24)",
            filament: "#94a3b8",
          }
        : {
            core: "rgba(100, 116, 139, 0.12)",
            mid: "rgba(14, 165, 164, 0.045)",
            wisp: "rgba(100, 116, 139, 0.065)",
            ring: "rgba(100, 116, 139, 0.20)",
            filament: "#64748b",
          };
    default:
      return isDark
        ? {
            core: "rgba(245, 158, 11, 0.17)",
            mid: "rgba(45, 212, 191, 0.065)",
            wisp: "rgba(251, 191, 36, 0.085)",
            ring: "rgba(251, 191, 36, 0.26)",
            filament: "#fbbf24",
          }
        : {
            core: "rgba(245, 158, 11, 0.125)",
            mid: "rgba(13, 148, 136, 0.05)",
            wisp: "rgba(217, 119, 6, 0.07)",
            ring: "rgba(217, 119, 6, 0.21)",
            filament: "#d97706",
          };
  }
}

function drawEllipticalNebulaCloud(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  rotation: number,
  stop0: string,
  stopMid: string
) {
  if (rx <= 1 || ry <= 1) return;
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(rotation);
  ctx.scale(rx, ry);
  const g = ctx.createRadialGradient(0, 0, 0.06, 0, 0, 1);
  g.addColorStop(0, stop0);
  g.addColorStop(0.52, stopMid);
  g.addColorStop(1, "rgba(0, 0, 0, 0)");
  ctx.fillStyle = g;
  ctx.beginPath();
  ctx.arc(0, 0, 1, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function renderOffscreenNebulaCanvas(
  offCanvas: HTMLCanvasElement,
  width: number,
  height: number,
  dpr: number,
  isDark: boolean,
  bodies: BodyNode[]
) {
  const pw = Math.max(1, Math.floor(width * dpr));
  const ph = Math.max(1, Math.floor(height * dpr));
  if (offCanvas.width !== pw || offCanvas.height !== ph) {
    offCanvas.width = pw;
    offCanvas.height = ph;
  }
  const ctx = offCanvas.getContext("2d");
  if (!ctx) return;

  ctx.save();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, pw, ph);
  ctx.scale(dpr, dpr);

  if (bodies.length === 0) {
    ctx.restore();
    return;
  }

  // 1. Subtle 3-Tier Hierarchical Sweeping Astrolabe Latitude Arcs (Gestalt Tier Anchors)
  ctx.save();
  ctx.strokeStyle = isDark ? "rgba(148, 163, 184, 0.075)" : "rgba(15, 23, 42, 0.055)";
  ctx.lineWidth = 1;
  ctx.setLineDash([3, 8]);
  for (const [yLeft, yCtrl, yRight] of [
    [height * 0.175, height * 0.235, height * 0.175], // Tier 1 Apex Crown
    [height * 0.455, height * 0.545, height * 0.455], // Tier 2 Subproject Crescent
    [height * 0.725, height * 0.885, height * 0.725], // Tier 3 Outer Crescent Rim
  ] as const) {
    ctx.beginPath();
    ctx.moveTo(width * 0.05, yLeft);
    ctx.quadraticCurveTo(width * 0.5, yCtrl, width * 0.95, yRight);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.restore();

  // 2. Cluster / Umbrella Territory Nebula Sectors (0ms per-frame cost once baked!)
  const projectBodies = bodies.filter((b) => isProjectNode(b.data));
  const drawClusterSector = (
    members: BodyNode[],
    primaryStop: string,
    midStop: string,
    secondaryStop: string,
    haloStroke: string,
    tiltRad: number
  ) => {
    if (members.length === 0) return;
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    let sumX = 0;
    let sumY = 0;
    for (const m of members) {
      if (m.homeX < minX) minX = m.homeX;
      if (m.homeX > maxX) maxX = m.homeX;
      if (m.homeY < minY) minY = m.homeY;
      if (m.homeY > maxY) maxY = m.homeY;
      sumX += m.homeX;
      sumY += m.homeY;
    }
    const cx = (sumX / members.length) * 0.55 + ((minX + maxX) / 2) * 0.45;
    const cy = (sumY / members.length) * 0.55 + ((minY + maxY) / 2) * 0.45;
    const rx = Math.max(96, (maxX - minX) * 0.62 + 68);
    const ry = Math.max(66, (maxY - minY) * 0.68 + 54);

    drawEllipticalNebulaCloud(ctx, cx, cy, rx, ry, tiltRad, primaryStop, midStop);
    drawEllipticalNebulaCloud(
      ctx,
      cx - rx * 0.18,
      cy + ry * 0.14,
      rx * 0.76,
      ry * 0.68,
      -tiltRad * 0.8,
      secondaryStop,
      "rgba(0,0,0,0)"
    );

    // Whisper-faint broken orbital territory envelope (no harsh border!)
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(tiltRad * 0.5);
    ctx.strokeStyle = haloStroke;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 10]);
    ctx.beginPath();
    ctx.ellipse(0, 0, rx * 0.82, ry * 0.78, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
  };

  const mscCluster = projectBodies.filter((b) => b.territory === "msc");
  const phdCluster = projectBodies.filter((b) => b.territory === "phd");
  const bridgeCluster = projectBodies.filter((b) => b.territory === "bridge");
  const outerRimCluster = projectBodies.filter(
    (b) => b.tier === 3 && (b.territory === "independent" || b.territory === "reference")
  );

  drawClusterSector(
    mscCluster,
    isDark ? "rgba(16, 185, 129, 0.135)" : "rgba(16, 185, 129, 0.095)",
    isDark ? "rgba(6, 182, 212, 0.055)" : "rgba(14, 165, 164, 0.04)",
    isDark ? "rgba(45, 212, 191, 0.075)" : "rgba(20, 184, 166, 0.05)",
    isDark ? "rgba(52, 211, 153, 0.11)" : "rgba(13, 148, 136, 0.09)",
    -0.08
  );

  drawClusterSector(
    phdCluster,
    isDark ? "rgba(56, 189, 248, 0.14)" : "rgba(14, 165, 233, 0.095)",
    isDark ? "rgba(99, 102, 241, 0.06)" : "rgba(99, 102, 241, 0.042)",
    isDark ? "rgba(129, 140, 248, 0.078)" : "rgba(79, 70, 229, 0.048)",
    isDark ? "rgba(56, 189, 248, 0.115)" : "rgba(2, 132, 199, 0.09)",
    0.08
  );

  if (bridgeCluster.length > 0) {
    for (const br of bridgeCluster) {
      drawEllipticalNebulaCloud(
        ctx,
        br.homeX,
        br.homeY + 8,
        Math.max(88, width * 0.095),
        Math.max(56, height * 0.14),
        0,
        isDark ? "rgba(251, 191, 36, 0.11)" : "rgba(245, 158, 11, 0.08)",
        isDark ? "rgba(34, 211, 238, 0.045)" : "rgba(14, 165, 164, 0.032)"
      );
    }
  }

  // Sweeping warm amber-gold / copper-teal outer belt mist across Tier-3 independent projects (only when multi-tier umbrellas exist)
  if (outerRimCluster.length > 0 && (mscCluster.length > 0 || phdCluster.length > 0)) {
    drawEllipticalNebulaCloud(
      ctx,
      width * 0.25,
      height * 0.79,
      width * 0.24,
      height * 0.15,
      0.09,
      isDark ? "rgba(245, 158, 11, 0.075)" : "rgba(245, 158, 11, 0.055)",
      isDark ? "rgba(20, 184, 166, 0.03)" : "rgba(13, 148, 136, 0.022)"
    );
    drawEllipticalNebulaCloud(
      ctx,
      width * 0.54,
      height * 0.83,
      width * 0.24,
      height * 0.14,
      0,
      isDark ? "rgba(148, 163, 184, 0.07)" : "rgba(100, 116, 139, 0.05)",
      isDark ? "rgba(56, 189, 248, 0.028)" : "rgba(14, 165, 164, 0.02)"
    );
    drawEllipticalNebulaCloud(
      ctx,
      width * 0.8,
      height * 0.79,
      width * 0.22,
      height * 0.15,
      -0.09,
      isDark ? "rgba(251, 191, 36, 0.072)" : "rgba(217, 119, 6, 0.052)",
      isDark ? "rgba(99, 102, 241, 0.028)" : "rgba(79, 70, 229, 0.02)"
    );
  }

  // 3. Per-Planet Stationary Home Nebula Pockets + Concentric Home Cradles ("原位星云印记")
  for (const b of bodies) {
    const hx = b.homeX;
    const hy = b.homeY;
    const tPal = getTerritoryPalette(b.territory, isDark);

    if (b.data.kind === "conversation") {
      drawEllipticalNebulaCloud(ctx, hx, hy, 18, 14, b.orbitPhase, tPal.mid, "rgba(0,0,0,0)");
      continue;
    }
    if (b.data.kind !== "project") continue;

    const nebR = b.shape === "umbrella" ? b.radius * 3.35 + 22 : b.radius * 2.85 + 15;
    const tilt = (deterministicUnitHash(b.id) - 0.5) * 1.1;

    // Primary glowing home nebula pocket
    drawEllipticalNebulaCloud(ctx, hx, hy, nebR * 1.14, nebR * 0.9, tilt, tPal.core, tPal.mid);

    // Asymmetric organic secondary wisp so every planet's home pocket has memorable character
    const wispAng = deterministicUnitHash(`${b.id}:wisp`) * Math.PI * 2;
    drawEllipticalNebulaCloud(
      ctx,
      hx + Math.cos(wispAng) * (b.radius * 0.65),
      hy + Math.sin(wispAng) * (b.radius * 0.45),
      nebR * 0.78,
      nebR * 0.56,
      tilt + 0.6,
      tPal.wisp,
      "rgba(0,0,0,0)"
    );

    // Faint Concentric Home Cradle Mark permanently etched at (homeX, homeY)
    const cradleR = b.radius + (b.shape === "umbrella" ? 8.5 : 4.2);
    ctx.save();
    ctx.strokeStyle = tPal.ring;
    ctx.lineWidth = b.shape === "umbrella" ? 1.1 : 0.9;
    for (let q = 0; q < 4; q += 1) {
      const start = q * (Math.PI / 2) + 0.24;
      const end = (q + 1) * (Math.PI / 2) - 0.24;
      ctx.beginPath();
      ctx.arc(hx, hy, cradleR, start, end);
      ctx.stroke();
    }

    // Inner dotted cradle ring + exact home center crosshair pip (revealed whenever planet moves away!)
    ctx.setLineDash([1.6, 3.2]);
    ctx.beginPath();
    ctx.arc(hx, hy, Math.max(4, b.radius * 0.68), 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.moveTo(hx - 3.6, hy);
    ctx.lineTo(hx + 3.6, hy);
    ctx.moveTo(hx, hy - 3.6);
    ctx.lineTo(hx, hy + 3.6);
    ctx.stroke();

    ctx.fillStyle = tPal.ring;
    ctx.beginPath();
    ctx.arc(hx, hy, 1.7, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  ctx.restore();
}

function solveNodeLabelOffsets(bodies: BodyNode[], width: number, height: number): void {
  const projectBodies = bodies.filter((b) => isProjectNode(b.data));
  const moonBodies = bodies.filter((b) => !isProjectNode(b.data));

  for (const m of moonBodies) {
    m.labelOffsetX = 0;
    m.labelOffsetY = m.radius + 12;
  }

  for (const b of projectBodies) {
    const belowY = b.homeY + b.radius + 15;
    const aboveY = b.homeY - b.radius - 15;
    // Place Tier-1 Umbrella Sun labels ABOVE the sun so the Tier 1 -> Tier 2 canopy corridor stays 100% clear!
    let preferAbove =
      (b.tier === 1 && b.shape === "umbrella" && aboveY - b.labelH / 2 >= 8) ||
      belowY + b.labelH / 2 > height - 8;

    if (!preferAbove) {
      let belowHits = 0;
      let aboveHits = 0;
      for (const other of projectBodies) {
        if (other.id === b.id) continue;
        if (
          Math.abs(other.homeX - b.homeX) < b.labelW / 2 + other.radius + 6 &&
          Math.abs(other.homeY - belowY) < b.labelH / 2 + other.radius + 4
        ) {
          belowHits += 1;
        }
        if (
          Math.abs(other.homeX - b.homeX) < b.labelW / 2 + other.radius + 6 &&
          Math.abs(other.homeY - aboveY) < b.labelH / 2 + other.radius + 4
        ) {
          aboveHits += 1;
        }
      }
      if (belowHits > aboveHits && aboveY - b.labelH / 2 > 10) preferAbove = true;
    }
    b.labelOffsetX = 0;
    b.labelOffsetY = preferAbove ? -(b.radius + 15) : b.radius + 15;
  }

  for (let pass = 0; pass < 24; pass += 1) {
    for (let i = 0; i < projectBodies.length; i += 1) {
      const a = projectBodies[i];
      let ax = a.homeX + a.labelOffsetX;
      let ay = a.homeY + a.labelOffsetY;
      const ahw = a.labelW / 2;
      const ahh = a.labelH / 2;

      for (let j = 0; j < projectBodies.length; j += 1) {
        if (i === j) continue;
        const o = projectBodies[j];
        const ox = ahw + o.radius + 6 - Math.abs(ax - o.homeX);
        const oy = ahh + o.radius + 5 - Math.abs(ay - o.homeY);
        if (ox > 0 && oy > 0) {
          if (oy <= ox) ay += (ay >= o.homeY ? 1 : -1) * oy * 0.6;
          else ax += (ax >= o.homeX ? 1 : -1) * ox * 0.5;
        }
      }

      for (let j = i + 1; j < projectBodies.length; j += 1) {
        const b = projectBodies[j];
        const bx = b.homeX + b.labelOffsetX;
        const by = b.homeY + b.labelOffsetY;
        const ox = ahw + b.labelW / 2 + 8 - Math.abs(ax - bx);
        const oy = ahh + b.labelH / 2 + 4 - Math.abs(ay - by);
        if (ox > 0 && oy > 0) {
          if (oy <= ox * 0.85) {
            const s = ay <= by ? -1 : 1;
            ay += s * oy * 0.55;
            b.labelOffsetY = clamp(
              by - s * oy * 0.55 - b.homeY,
              -(b.radius + 36),
              b.radius + 38
            );
          } else {
            const s = ax <= bx ? -1 : 1;
            ax += s * ox * 0.52;
            b.labelOffsetX = clamp(bx - s * ox * 0.52 - b.homeX, -56, 56);
          }
        }
      }

      ax = clamp(ax, ahw + 8, width - ahw - 8);
      ay = clamp(ay, ahh + 8, height - ahh - 8);
      a.labelOffsetX = clamp(ax - a.homeX, -56, 56);
      a.labelOffsetY = clamp(ay - a.homeY, -(a.radius + 36), a.radius + 38);
    }
  }
}

function drawRegularPolygon(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  r: number,
  sides: number,
  rotation = -Math.PI / 2
) {
  ctx.beginPath();
  for (let i = 0; i < sides; i += 1) {
    const a = rotation + (i * 2 * Math.PI) / sides;
    const x = cx + r * Math.cos(a);
    const y = cy + r * Math.sin(a);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.closePath();
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  radius: number
) {
  const r = Math.min(radius, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function drawSemanticShape(
  ctx: CanvasRenderingContext2D,
  shape: ProjectShapeKind,
  kind: GraphNodeExtended["kind"],
  cx: number,
  cy: number,
  r: number,
  strokeColor: string,
  fillRgba: string,
  bgColor: string,
  orbitColor: string,
  strokeWidth: number,
  dashed: boolean,
  ringAngle: number,
  glow: number
) {
  if (kind === "conversation") {
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(cx, cy, r * 0.42, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  if (glow > 0.04) {
    const grad = ctx.createRadialGradient(cx, cy, r * 0.45, cx, cy, r + 15 * glow);
    grad.addColorStop(0, fillRgba);
    grad.addColorStop(1, "rgba(0,0,0,0)");
    ctx.beginPath();
    ctx.arc(cx, cy, r + 15 * glow, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();
  }

  if (shape === "umbrella") {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r + 6.5, 0, Math.PI * 2);
    ctx.setLineDash([3, 3.5]);
    ctx.strokeStyle = strokeColor;
    ctx.globalAlpha *= 0.48 + glow * 0.35;
    ctx.lineWidth = 1.05;
    ctx.stroke();
    ctx.setLineDash([]);

    const m1x = cx + Math.cos(ringAngle) * (r + 6.5);
    const m1y = cy + Math.sin(ringAngle) * (r + 6.5);
    ctx.beginPath();
    ctx.arc(m1x, m1y, 2.3, 0, Math.PI * 2);
    ctx.fillStyle = orbitColor;
    ctx.globalAlpha = 0.9;
    ctx.fill();
    ctx.restore();

    drawRegularPolygon(ctx, cx, cy, r, 8, -Math.PI / 8);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = fillRgba;
    ctx.fill();
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth * 1.1;
    ctx.stroke();

    drawRegularPolygon(ctx, cx, cy, r * 0.58, 8, -Math.PI / 8);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 1;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, 2.7, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  if (shape === "diamond") {
    ctx.beginPath();
    ctx.moveTo(cx, cy - r * 1.12);
    ctx.lineTo(cx + r * 0.98, cy);
    ctx.lineTo(cx, cy + r * 1.12);
    ctx.lineTo(cx - r * 0.98, cy);
    ctx.closePath();
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = fillRgba;
    ctx.fill();
    if (dashed) ctx.setLineDash([3, 2]);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth;
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.moveTo(cx - r * 0.52, cy);
    ctx.lineTo(cx + r * 0.52, cy);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 0.85;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, 2.1, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  if (shape === "hexagon") {
    drawRegularPolygon(ctx, cx, cy, r, 6, -Math.PI / 2);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = fillRgba;
    ctx.fill();
    if (dashed) ctx.setLineDash([3, 2]);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth;
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.arc(cx, cy, 2.2, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  if (shape === "triangle") {
    const ty = cy + r * 0.14;
    drawRegularPolygon(ctx, cx, ty, r * 1.14, 3, -Math.PI / 2);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = fillRgba;
    ctx.fill();
    if (dashed) ctx.setLineDash([3, 2]);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth;
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.arc(cx, ty, 2.1, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  if (shape === "pentagon") {
    const py = cy + r * 0.06;
    drawRegularPolygon(ctx, cx, py, r * 1.06, 5, -Math.PI / 2);
    ctx.fillStyle = bgColor;
    ctx.fill();
    ctx.fillStyle = fillRgba;
    ctx.fill();
    if (dashed) ctx.setLineDash([3, 2]);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = strokeWidth;
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.arc(cx, py, 2.1, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
    return;
  }

  const side = r * 1.66;
  drawRoundedRect(ctx, cx - side / 2, cy - side / 2, side, side, 3.6);
  ctx.fillStyle = bgColor;
  ctx.fill();
  ctx.fillStyle = fillRgba;
  ctx.fill();
  if (dashed) ctx.setLineDash([3, 2]);
  ctx.strokeStyle = strokeColor;
  ctx.lineWidth = strokeWidth;
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.beginPath();
  ctx.moveTo(cx, cy - side * 0.3);
  ctx.lineTo(cx, cy + side * 0.3);
  ctx.moveTo(cx - side * 0.3, cy);
  ctx.lineTo(cx + side * 0.3, cy);
  ctx.strokeStyle = strokeColor;
  ctx.lineWidth = 0.8;
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(cx, cy, 2, 0, Math.PI * 2);
  ctx.fillStyle = strokeColor;
  ctx.fill();
}

function quadBezierPoint(
  p0x: number,
  p0y: number,
  cx: number,
  cy: number,
  p1x: number,
  p1y: number,
  t: number
): { x: number; y: number; nx: number; ny: number } {
  const mt = 1 - t;
  const x = mt * mt * p0x + 2 * mt * t * cx + t * t * p1x;
  const y = mt * mt * p0y + 2 * mt * t * cy + t * t * p1y;
  const tx = 2 * mt * (cx - p0x) + 2 * t * (p1x - cx);
  const ty = 2 * mt * (cy - p0y) + 2 * t * (p1y - cy);
  const len = Math.hypot(tx, ty) || 1;
  return { x, y, nx: -ty / len, ny: tx / len };
}

function computeQuadraticControl(
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  sign: number,
  scale: number
): { cx: number; cy: number } {
  const dx = x1 - x0;
  const dy = y1 - y0;
  const dist = Math.hypot(dx, dy) || 1;
  const nx = -dy / dist;
  const ny = dx / dist;
  const offset = sign * Math.min(40, Math.max(14, dist * 0.16)) * scale;
  return {
    cx: (x0 + x1) / 2 + nx * offset,
    cy: (y0 + y1) / 2 + ny * offset,
  };
}

function rectOverlapPenalty(a: RectBox, b: RectBox, pad = 8): number {
  const ox = a.hw + b.hw + pad - Math.abs(a.cx - b.cx);
  const oy = a.hh + b.hh + pad - Math.abs(a.cy - b.cy);
  if (ox <= 0 || oy <= 0) return 0;
  return ox * oy;
}

export function ConstellationGraph({
  isActive = true,
  graph,
  loading,
  theme,
  domain = "research",
  workspaceGroups,
  activeGroupId = "all",
  onGroupChange,
  filterMode,
  onFilterModeChange,
  selectedNodeId,
  onSelectProject,
  onSelectSession,
  onOpenClue,
}: ConstellationGraphProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ width: 960, height: 340 });
  const [expanded, setExpanded] = useState(false);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [inspectorSide, setInspectorSide] = useState<"left" | "right">("left");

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

  // Ctrl Interstellar Wayfinding Mode state (hold Ctrl OR click header latch!)
  const [ctrlHeld, setCtrlHeld] = useState(false);
  const [wayfindingLatched, setWayfindingLatched] = useState(false);
  const wayfindingActive = ctrlHeld || wayfindingLatched;
  const [wayfindingTarget, setWayfindingTarget] = useState<WayfindingTarget | null>(null);
  const [pointerOverCanvasTarget, setPointerOverCanvasTarget] = useState(false);

  const bodiesRef = useRef<BodyNode[]>([]);
  const bodyMapRef = useRef<Map<string, BodyNode>>(new Map());
  const edgesRef = useRef<BodyEdge[]>([]);
  const delaunayRef = useRef<Delaunay<BodyNode> | null>(null);
  const nebulaCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const dustRef = useRef<DustMote[]>([]);
  const sparksRef = useRef<SparkParticle[]>(createSparkRingBuffer());
  const sparkCursorRef = useRef(0);

  const emitSpark = useCallback(
    (
      x: number,
      y: number,
      vx: number,
      vy: number,
      life: number,
      size: number,
      shape: "diamond" | "dot",
      color: string
    ) => {
      const buf = sparksRef.current;
      const slot = buf[sparkCursorRef.current];
      sparkCursorRef.current = (sparkCursorRef.current + 1) % MAX_SPARKS;
      slot.active = true;
      slot.x = x;
      slot.y = y;
      slot.vx = vx;
      slot.vy = vy;
      slot.age = 0;
      slot.life = life;
      slot.size = size;
      slot.shape = shape;
      slot.color = color;
      slot.rot = Math.random() * Math.PI;
      slot.vRot = (Math.random() - 0.5) * 7.5;
    },
    []
  );

  const emitPlanetBurst = useCallback(
    (b: BodyNode, count = 14, releaseVx = 0, releaseVy = 0) => {
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const rt = renderTransformRef.current;
      const sx = b.x * rt.k + rt.x;
      const sy = b.y * rt.k + rt.y;
      const isDark = themeRef.current === "dark";
      const d = b.data;
      const color = d.is_resurface_candidate
        ? isDark
          ? "#fbbf24"
          : "#d97706"
        : d.status === "completed" || (d.verify_tier ?? 0) >= 0.85
          ? isDark
            ? "#34d399"
            : "#059669"
          : d.status === "archived" || d.status === "reference"
            ? isDark
              ? "#94a3b8"
              : "#64748b"
            : isDark
              ? "#38bdf8"
              : "#0d9488";

      for (let i = 0; i < count; i += 1) {
        const ang = (i / count) * Math.PI * 2 + (Math.random() - 0.5) * 0.34;
        const speed = 52 + Math.random() * 88;
        const life = 0.42 + Math.random() * 0.14; // ~420–560ms
        const sz = i % 3 === 0 ? 2.6 + Math.random() * 0.7 : 1.5 + Math.random() * 0.8;
        emitSpark(
          sx + Math.cos(ang) * (b.radius * 0.45),
          sy + Math.sin(ang) * (b.radius * 0.45),
          Math.cos(ang) * speed + releaseVx * 0.22,
          Math.sin(ang) * speed + releaseVy * 0.22,
          life,
          sz,
          i % 2 === 0 ? "diamond" : "dot",
          color
        );
      }
    },
    [emitSpark]
  );

  const targetTransformRef = useRef({ x: 0, y: 0, k: 1 });
  const renderTransformRef = useRef({ x: 0, y: 0, k: 1 });
  const panVelocityRef = useRef({ vx: 0, vy: 0 });

  const sizeRef = useRef(size);
  sizeRef.current = size;
  const hoveredIdRef = useRef(hoveredId);
  hoveredIdRef.current = hoveredId;
  const selectedIdRef = useRef(selectedNodeId);
  selectedIdRef.current = selectedNodeId;
  const themeRef = useRef(theme);
  themeRef.current = theme;
  const filterModeRef = useRef(filterMode);
  filterModeRef.current = filterMode;
  const inspectorSideRef = useRef<"left" | "right">(inspectorSide);
  inspectorSideRef.current = inspectorSide;
  const isActiveRef = useRef(isActive);
  isActiveRef.current = isActive;

  const rebuildNebulaLayer = useCallback(() => {
    if (typeof document === "undefined") return;
    if (!nebulaCanvasRef.current) {
      nebulaCanvasRef.current = document.createElement("canvas");
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderOffscreenNebulaCanvas(
      nebulaCanvasRef.current,
      sizeRef.current.width,
      sizeRef.current.height,
      dpr,
      themeRef.current === "dark",
      bodiesRef.current
    );
  }, []);

  const wayfindingActiveRef = useRef(wayfindingActive);
  wayfindingActiveRef.current = wayfindingActive;
  const wayfindingBlendRef = useRef(0);
  const wayfindingTargetRef = useRef<WayfindingTarget | null>(wayfindingTarget);
  wayfindingTargetRef.current = wayfindingTarget;
  const overlayHoveredRef = useRef(false);
  const wayfindingLeaveTimerRef = useRef<number | null>(null);
  const lastInteractionTsRef = useRef<number>(performance.now());
  const activeUntilMsRef = useRef<number>(performance.now() + 950);
  const wakeLoopRef = useRef<(() => void) | null>(null);

  const markInteraction = useCallback(() => {
    const now = performance.now();
    lastInteractionTsRef.current = now;
    activeUntilMsRef.current = now + 950;
    wakeLoopRef.current?.();
  }, []);

  // 75ms hover-leave grace timer for Normal mode Focus Card
  const hoverLeaveTimerRef = useRef<number | null>(null);
  const rawHoverIdRef = useRef<string | null>(null);

  const setHoverDebounced = useCallback((nextId: string | null) => {
    rawHoverIdRef.current = nextId;
    if (hoverLeaveTimerRef.current !== null) {
      window.clearTimeout(hoverLeaveTimerRef.current);
      hoverLeaveTimerRef.current = null;
    }
    if (nextId !== null) {
      const b = bodyMapRef.current.get(nextId);
      if (b) {
        const rt = renderTransformRef.current;
        const sx = b.x * rt.k + rt.x;
        const side: "left" | "right" = sx < sizeRef.current.width * 0.48 ? "right" : "left";
        inspectorSideRef.current = side;
        setInspectorSide(side);
      }
      setHoveredId((prev) => {
        if (prev !== nextId) markInteraction();
        return nextId;
      });
    } else {
      hoverLeaveTimerRef.current = window.setTimeout(() => {
        hoverLeaveTimerRef.current = null;
        if (rawHoverIdRef.current === null) {
          setHoveredId((prev) => {
            if (prev !== null) markInteraction();
            return null;
          });
        }
      }, 75);
    }
  }, [markInteraction]);

  const scheduleWayfindingClear = useCallback(() => {
    if (wayfindingLeaveTimerRef.current !== null) {
      window.clearTimeout(wayfindingLeaveTimerRef.current);
    }
    wayfindingLeaveTimerRef.current = window.setTimeout(() => {
      wayfindingLeaveTimerRef.current = null;
      if (!overlayHoveredRef.current && !isUniversalPeekHovered()) {
        setWayfindingTarget(null);
      }
    }, 145);
  }, []);

  const setWayfindingFocus = useCallback((next: WayfindingTarget | null) => {
    if (wayfindingLeaveTimerRef.current !== null) {
      window.clearTimeout(wayfindingLeaveTimerRef.current);
      wayfindingLeaveTimerRef.current = null;
    }
    if (next) {
      setWayfindingTarget((prev) =>
        prev && prev.kind === next.kind && prev.id === next.id && Math.hypot(prev.x - next.x, prev.y - next.y) < 3
          ? prev
          : next
      );
    } else {
      scheduleWayfindingClear();
    }
  }, [scheduleWayfindingClear]);

  // Global Ctrl hold / release / blur listener (zero shortcut conflict with Ctrl+K/C/V/F/R!)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inEditable =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target?.isContentEditable;

      if (e.key === "Control" && !e.altKey && !e.metaKey && !inEditable) {
        setCtrlHeld(true);
        markInteraction();
        return;
      }
      // Immediately yield to Ctrl+K (CommandSearch) or any browser chord shortcut!
      if (e.ctrlKey && e.key !== "Control") {
        setCtrlHeld(false);
        return;
      }
      if (e.key === "Escape") {
        setWayfindingLatched(false);
        setCtrlHeld(false);
        setWayfindingTarget(null);
        markInteraction();
      }
    };

    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key === "Control") {
        setCtrlHeld(false);
        markInteraction();
      }
    };

    const onBlur = () => {
      setCtrlHeld(false);
    };

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
      if ( hoverLeaveTimerRef.current !== null) window.clearTimeout(hoverLeaveTimerRef.current);
      if (wayfindingLeaveTimerRef.current !== null) window.clearTimeout(wayfindingLeaveTimerRef.current);
    };
  }, [markInteraction]);

  // Clear wayfinding popover when exiting Wayfinding mode
  useEffect(() => {
    if (!wayfindingActive) {
      setWayfindingTarget(null);
      overlayHoveredRef.current = false;
    }
  }, [wayfindingActive]);

  // Clear stuck Constellation hover/wayfinding cleanly whenever ProjectDrawer opens!
  useEffect(() => {
    if (!selectedNodeId) return;
    setHoveredId(null);
    setWayfindingTarget(null);
    rawHoverIdRef.current = null;
    const b = bodyMapRef.current.get(selectedNodeId);
    if (b) {
      const rt = renderTransformRef.current;
      const sx = b.x * rt.k + rt.x;
      const side: "left" | "right" = sx < sizeRef.current.width * 0.48 ? "right" : "left";
      inspectorSideRef.current = side;
      setInspectorSide(side);
    }
  }, [selectedNodeId]);

  const pointerRef = useRef({
    inside: false,
    rawX: 0,
    rawY: 0,
    prevRawX: 0,
    prevRawY: 0,
    speed: 0,
    wellX: 0,
    wellY: 0,
    wellStrength: 0,
  });

  const dragRef = useRef<{
    mode: "none" | "pan" | "node";
    nodeId: string | null;
    startX: number;
    startY: number;
    lastX: number;
    lastY: number;
    lastTs: number;
    originX: number;
    originY: number;
    moved: boolean;
  }>({
    mode: "none",
    nodeId: null,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    lastTs: 0,
    originX: 0,
    originY: 0,
    moved: false,
  });

  // Filter nodes & edges + build Graphology model (preserving optional L3 `clues`!)
  // Strictly isolate top-level project planets to `kind === "project"` (never concept/file/media).
  const filteredData = useMemo(() => {
    const extGraph = graph as GraphResponseExtended | null;
    const rawNodes: GraphNodeExtended[] = extGraph?.nodes ?? [];
    const rawEdges: GraphEdgeExtended[] = extGraph?.edges ?? [];

    const projectIdSet = new Set<string>();
    const allProjectNodes: GraphNodeExtended[] = [];
    for (const n of rawNodes) {
      if (isProjectNode(n) && !projectIdSet.has(n.id)) {
        projectIdSet.add(n.id);
        allProjectNodes.push(n);
      }
    }

    const allProjectEdges = rawEdges.filter(
      (e) =>
        Boolean(e && e.source && e.target) &&
        e.source !== e.target &&
        projectIdSet.has(e.source) &&
        projectIdSet.has(e.target)
    );

    const nodeSet = new Set<string>();
    const nodes: GraphNodeExtended[] = [];
    let projectCount = 0;
    for (const n of rawNodes) {
      if (isConstellationVisibleNode(n, filterMode) && !nodeSet.has(n.id)) {
        nodeSet.add(n.id);
        nodes.push(n);
        if (n.kind === "project") projectCount += 1;
      }
    }

    const childCountMap = new Map<string, number>();
    for (const n of nodes) {
      if (
        isProjectNode(n) &&
        n.parent_id &&
        n.parent_id !== n.id &&
        projectIdSet.has(n.parent_id) &&
        nodeSet.has(n.parent_id)
      ) {
        childCountMap.set(n.parent_id, (childCountMap.get(n.parent_id) ?? 0) + 1);
      }
    }

    // Bundle ALL directional/multi-relation edges sharing unordered node pair `a|b` onto one graceful visual curve
    // WITHOUT deleting directional or autonomous evidence relations!
    const bundleByPair = new Map<string, GraphEdgeExtended[]>();

    const edgePriority = (e: GraphEdgeExtended): number => {
      const isAuto = e.origin === "inferred_evidence" ? 35 : 0;
      const evScore = Math.min(25, (e.evidence_count ?? e.evidence?.length ?? 0) * 5);
      const hasClues = (e.clues?.length ?? 0) > 0 ? 10 : 0;
      const isSynth = (e.id || "").startsWith("syn-parent-") ? 0 : 100;
      const isMech = !isHierarchyEdgeType(e.edge_type) ? 40 : 15;
      const hasMeaningfulLabel =
        e.label &&
        !["umbrella", "parent_of", "parent_child", "子母课题", "子课题"].includes(
          e.label.trim().toLowerCase()
        )
          ? 20
          : 0;
      return isSynth + isMech + isAuto + evScore + hasMeaningfulLabel + hasClues;
    };

    for (const e of rawEdges) {
      if (!e || !e.id || !e.source || !e.target) continue;
      if (!nodeSet.has(e.source) || !nodeSet.has(e.target) || e.source === e.target) continue;
      if (filterMode === "hierarchy" && !isHierarchyEdgeType(e.edge_type)) continue;
      if (filterMode === "cross" && isHierarchyEdgeType(e.edge_type)) continue;
      const pairKey = e.source < e.target ? `${e.source}|${e.target}` : `${e.target}|${e.source}`;
      const list = bundleByPair.get(pairKey) ?? [];
      list.push(e);
      bundleByPair.set(pairKey, list);
    }

    if (filterMode === "all" || filterMode === "hierarchy" || filterMode === "sessions") {
      for (const n of nodes) {
        if (
          isProjectNode(n) &&
          n.parent_id &&
          n.parent_id !== n.id &&
          projectIdSet.has(n.parent_id) &&
          nodeSet.has(n.parent_id)
        ) {
          const pairKey =
            n.parent_id < n.id ? `${n.parent_id}|${n.id}` : `${n.id}|${n.parent_id}`;
          if (!bundleByPair.has(pairKey)) {
            bundleByPair.set(pairKey, [
              {
                id: `syn-parent-${n.parent_id}-${n.id}`,
                source: n.parent_id,
                target: n.id,
                edge_type: "parent_of",
                label: "子课题",
                weight: 1.0,
                evidence_anchor: "",
                origin: "seed",
              },
            ]);
          }
        }
      }
    }

    const edgeBundlesById = new Map<string, GraphEdgeExtended[]>();
    const edgeList: GraphEdgeExtended[] = [];
    for (const list of bundleByPair.values()) {
      const sorted = [...list].sort((a, b) => edgePriority(b) - edgePriority(a));
      const primary = sorted[0];
      edgeBundlesById.set(primary.id, sorted);
      edgeList.push(primary);
    }
    const childNodesByParent = new Map<string, GraphNodeExtended[]>();
    for (const n of nodes) {
      if (
        isProjectNode(n) &&
        n.parent_id &&
        n.parent_id !== n.id &&
        projectIdSet.has(n.parent_id) &&
        nodeSet.has(n.parent_id)
      ) {
        const arr = childNodesByParent.get(n.parent_id) ?? [];
        arr.push(n);
        childNodesByParent.set(n.parent_id, arr);
      }
    }

    const g = new Graph({ multi: false, allowSelfLoops: false });
    for (const n of nodes) {
      if (!g.hasNode(n.id)) g.addNode(n.id, n);
    }
    for (const e of edgeList) {
      if (g.hasNode(e.source) && g.hasNode(e.target) && !g.hasEdge(e.source, e.target)) {
        g.addEdge(e.source, e.target, e);
      }
    }

    return {
      nodes,
      edges: edgeList,
      allProjectNodes,
      allProjectEdges,
      projectIdSet,
      projectCount,
      edgeBundlesById,
      childCountMap,
      childNodesByParent,
      graphology: g,
    };
  }, [graph, filterMode]);

  const projectIdSetRef = useRef(filteredData.projectIdSet);
  projectIdSetRef.current = filteredData.projectIdSet;

  // Drop stale hover/wayfinding targets whenever filter tab or graph snapshot removes a node/edge
  useEffect(() => {
    const visibleNodeIds = new Set(filteredData.nodes.map((n) => n.id));
    const visibleEdgeIds = new Set(filteredData.edges.map((e) => e.id));
    setHoveredId((prev) => (prev && !visibleNodeIds.has(prev) ? null : prev));
    if (rawHoverIdRef.current && !visibleNodeIds.has(rawHoverIdRef.current)) {
      rawHoverIdRef.current = null;
    }
    setWayfindingTarget((prev) => {
      if (!prev) return null;
      if (prev.kind === "node" && !visibleNodeIds.has(prev.id)) return null;
      if (prev.kind === "edge" && !visibleEdgeIds.has(prev.id)) return null;
      return prev;
    });
  }, [filteredData]);

  const childCountMapRef = useRef(filteredData.childCountMap);
  childCountMapRef.current = filteredData.childCountMap;

  const graphologyRef = useRef(filteredData.graphology);
  graphologyRef.current = filteredData.graphology;

  // Rebuild offscreen nebula canvas cleanly when theme toggles
  useEffect(() => {
    rebuildNebulaLayer();
    markInteraction();
  }, [theme, rebuildNebulaLayer, markInteraction]);

  // Reset camera & hover cleanly when switching workspace groups or domains
  useEffect(() => {
    targetTransformRef.current = { x: 0, y: 0, k: 1 };
    panVelocityRef.current = { vx: 0, vy: 0 };
    setHoveredId(null);
    setWayfindingTarget(null);
    rawHoverIdRef.current = null;
    markInteraction();
  }, [activeGroupId, domain, markInteraction]);

  // Wake idle-throttled canvas immediately when graph data, theme, selection, size, active visibility, or wayfinding changes
  useEffect(() => {
    if (isActive) {
      markInteraction();
    } else {
      setCtrlHeld(false);
    }
  }, [isActive, filteredData, theme, selectedNodeId, wayfindingActive, size, markInteraction]);

  // Measure container dynamically
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const w = Math.max(360, Math.floor(entry.contentRect.width));
        const h = Math.max(280, Math.floor(entry.contentRect.height));
        setSize((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }));
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Build Deterministic 3-Tier Hierarchical Crown/Crescent Layout + Offscreen Home Nebulae + Zero-Collision Labels
  useEffect(() => {
    const { width, height } = size;
    const { nodes, edges, allProjectNodes, allProjectEdges, childCountMap } = filteredData;

    if (nodes.length === 0) {
      bodiesRef.current = [];
      bodyMapRef.current = new Map();
      edgesRef.current = [];
      delaunayRef.current = null;
      rebuildNebulaLayer();
      return;
    }

    // Compute canonical 3-Tier Crown/Crescent landmarks strictly from `kind === "project"` nodes so toggling
    // filter chips ("全部关系" / "仅子母层级" / "跨项目关联" / "含关键对话") NEVER shifts a planet's address!
    const topoNodes =
      allProjectNodes.length > 0 ? allProjectNodes : nodes.filter(isProjectNode);
    const topoMap = new Map(topoNodes.map((n) => [n.id, n]));
    const childrenByParent = new Map<string, GraphNodeExtended[]>();
    for (const n of topoNodes) {
      if (n.parent_id && topoMap.has(n.parent_id)) {
        const list = childrenByParent.get(n.parent_id) ?? [];
        list.push(n);
        childrenByParent.set(n.parent_id, list);
      }
    }

    const umbrellas = topoNodes
      .filter((n) => (childrenByParent.get(n.id)?.length ?? 0) > 0)
      .sort((a, b) => {
        const rank = (id: string) => (id.startsWith("msc") ? 0 : id.startsWith("phd") ? 2 : 1);
        const ra = rank(a.id);
        const rb = rank(b.id);
        return ra !== rb ? ra - rb : a.id.localeCompare(b.id);
      });
    const umbrellaSet = new Set(umbrellas.map((u) => u.id));

    const umbFamily = new Map<string, string>();
    for (const u of umbrellas) {
      umbFamily.set(u.id, u.id);
      for (const c of childrenByParent.get(u.id) ?? []) {
        umbFamily.set(c.id, u.id);
      }
    }

    const adj = new Map<string, Set<string>>();
    for (const n of topoNodes) adj.set(n.id, new Set());
    for (const e of allProjectEdges) {
      if (e.source !== e.target && topoMap.has(e.source) && topoMap.has(e.target)) {
        adj.get(e.source)!.add(e.target);
        adj.get(e.target)!.add(e.source);
      }
    }

    const rootNonUmbrellas = topoNodes.filter((n) => !n.parent_id && !umbrellaSet.has(n.id));
    const bridges: GraphNodeExtended[] = [];
    const tier3Projects: GraphNodeExtended[] = [];
    for (const n of rootNonUmbrellas) {
      const nbs = adj.get(n.id) ?? new Set<string>();
      const touchedFamilies = new Set<string>();
      for (const nb of nbs) {
        const fam = umbFamily.get(nb);
        if (fam) touchedFamilies.add(fam);
      }
      const isRefOrArch = n.status === "reference" || n.status === "archived";
      if (!isRefOrArch && touchedFamilies.size >= 2 && bridges.length < 2) {
        bridges.push(n);
      } else {
        tier3Projects.push(n);
      }
    }

    const canonicalPos = new Map<string, { x: number; y: number }>();
    const tierByNode = new Map<string, 1 | 2 | 3>();
    const territoryByNode = new Map<string, PlanetTerritory>();

    const inferUmbrellaTerritory = (uId: string, uIdx: number): PlanetTerritory => {
      if (uId.startsWith("msc")) return "msc";
      if (uId.startsWith("phd")) return "phd";
      return uIdx % 2 === 0 ? "msc" : "phd";
    };

    // Tier 1 — Apex Crown (y ≈ 19.5%–24.5%)
    if (umbrellas.length === 2 && bridges.length === 1) {
      canonicalPos.set(umbrellas[0].id, { x: width * 0.295, y: height * 0.195 });
      canonicalPos.set(bridges[0].id, { x: width * 0.535, y: height * 0.245 });
      canonicalPos.set(umbrellas[1].id, { x: width * 0.755, y: height * 0.195 });
    } else {
      const crownOrder = [...umbrellas, ...bridges];
      crownOrder.forEach((n, idx) => {
        const fx =
          crownOrder.length > 1 ? 0.24 + (0.52 * idx) / (crownOrder.length - 1) : 0.5;
        const fy = umbrellaSet.has(n.id) ? 0.195 : 0.245;
        canonicalPos.set(n.id, { x: width * fx, y: height * fy });
      });
    }

    umbrellas.forEach((u, idx) => {
      tierByNode.set(u.id, 1);
      territoryByNode.set(u.id, inferUmbrellaTerritory(u.id, idx));
    });
    for (const br of bridges) {
      tierByNode.set(br.id, 1);
      territoryByNode.set(br.id, "bridge");
    }

    // Tier 2 — Mid Subproject Crescents arcing gently beneath each parent Umbrella Sun (y ≈ 46%–54%)
    umbrellas.forEach((u, uIdx) => {
      const uPos = canonicalPos.get(u.id) ?? { x: width * 0.5, y: height * 0.2 };
      const uTerritory = territoryByNode.get(u.id) ?? "msc";
      const kids = [...(childrenByParent.get(u.id) ?? [])];
      if (kids.length === 0) return;

      const isLeftSun = uPos.x < width * 0.5;
      const kidBaryScore = (c: GraphNodeExtended): number => {
        const nbs = adj.get(c.id) ?? new Set<string>();
        const externalXs: number[] = [];
        for (const nb of nbs) {
          if (nb === u.id || umbFamily.get(nb) === u.id) continue;
          const p = canonicalPos.get(nb);
          if (p) {
            externalXs.push(p.x);
          } else {
            const fam = umbFamily.get(nb);
            if (fam && canonicalPos.has(fam)) {
              externalXs.push(canonicalPos.get(fam)!.x);
            } else {
              // 2-hop check through Tier-3 shared nodes across project clusters
              const nb2Set = adj.get(nb);
              if (nb2Set) {
                for (const nb2 of nb2Set) {
                  if (nb2 !== c.id && umbFamily.get(nb2) !== u.id && canonicalPos.has(nb2)) {
                    externalXs.push(canonicalPos.get(nb2)!.x * 0.85 + uPos.x * 0.15);
                  }
                }
              }
            }
          }
        }
        if (externalXs.length > 0) {
          const avgX = externalXs.reduce((acc, v) => acc + v, 0) / externalXs.length;
          // Slightly reward higher cross-cluster bridge degree toward the center gap
          const centerBias = (width * 0.53 - uPos.x) * Math.min(0.28, externalXs.length * 0.08);
          return avgX + centerBias;
        }
        // Pure intra-umbrella leaf children sit gracefully on the outer wing
        return isLeftSun ? 0 : width;
      };

      kids.sort((a, b) => {
        const sa = kidBaryScore(a);
        const sb = kidBaryScore(b);
        return Math.abs(sa - sb) > 1 ? sa - sb : a.id.localeCompare(b.id);
      });

      const [spanLo, spanHi] =
        umbrellas.length === 2
          ? uIdx === 0
            ? [0.095, 0.455]
            : [0.615, 0.885]
          : [
              Math.max(0.08, uPos.x / width - Math.min(0.22, 0.42 / Math.max(1, umbrellas.length))),
              Math.min(0.92, uPos.x / width + Math.min(0.22, 0.42 / Math.max(1, umbrellas.length))),
            ];

      kids.forEach((c, kIdx) => {
        const t = kids.length > 1 ? kIdx / (kids.length - 1) : 0.5;
        const fx = spanLo + t * (spanHi - spanLo);
        const arcU = t * 2 - 1;
        const jitter =
          (kIdx % 2 === 0 ? 1 : -1) *
          0.017 *
          (0.62 + 0.38 * deterministicUnitHash(c.id));
        const fy = 0.512 - 0.046 * (arcU * arcU) + jitter;
        canonicalPos.set(c.id, { x: width * fx, y: height * fy });
        tierByNode.set(c.id, 2);
        territoryByNode.set(c.id, uTerritory);
      });
    });

    // Any orphan project whose parent wasn't an umbrella
    for (const n of topoNodes) {
      if (!canonicalPos.has(n.id) && !tier3Projects.includes(n)) {
        tier3Projects.push(n);
      }
    }

    // Flat umbrella-less project collection (e.g. independent general workspace group):
    // Spread projects evenly across 1–3 staggered celestial rows instead of squashing everything onto the bottom rim!
    if (umbrellas.length === 0 && bridges.length === 0 && tier3Projects.length > 0) {
      const flatSorted = [...tier3Projects].sort((a, b) => {
        const degDiff = (adj.get(b.id)?.size ?? 0) - (adj.get(a.id)?.size ?? 0);
        if (degDiff !== 0) return degDiff;
        const sDiff = (b.s_main ?? 0) - (a.s_main ?? 0);
        if (Math.abs(sDiff) > 0.001) return sDiff;
        return a.id.localeCompare(b.id);
      });
      const nTotal = flatSorted.length;
      const rowCount = nTotal <= 5 ? 1 : nTotal <= 12 ? 2 : 3;
      const rowYs =
        rowCount === 1 ? [0.49] : rowCount === 2 ? [0.31, 0.69] : [0.21, 0.51, 0.80];
      const rowTiers: Array<1 | 2 | 3> =
        rowCount === 1 ? [1] : rowCount === 2 ? [1, 2] : [1, 2, 3];
      const rowTerritories: PlanetTerritory[] =
        rowCount === 1
          ? ["msc"]
          : rowCount === 2
            ? ["phd", "msc"]
            : ["phd", "msc", "independent"];

      // Balanced row capacities (slightly smaller top row for clean visual pyramid)
      const basePerRow = Math.floor(nTotal / rowCount);
      const remainder = nTotal % rowCount;
      const rowCounts: number[] = [];
      for (let r = 0; r < rowCount; r += 1) {
        const extra = r >= rowCount - remainder ? 1 : 0;
        rowCounts.push(basePerRow + extra);
      }

      let cursor = 0;
      for (let r = 0; r < rowCount; r += 1) {
        const countInRow = rowCounts[r];
        const rowItems = flatSorted.slice(cursor, cursor + countInRow);
        cursor += countInRow;
        const padX = countInRow <= 3 ? 0.22 : countInRow <= 5 ? 0.13 : 0.088;
        const staggerShift = rowCount > 1 && r % 2 === 1 && countInRow > 1 ? 0.024 : 0;
        rowItems.forEach((n, cIdx) => {
          const t = countInRow > 1 ? cIdx / (countInRow - 1) : 0.5;
          const fx = clamp(padX + t * (1 - padX * 2) + staggerShift * (cIdx % 2 === 0 ? 1 : -0.6), 0.08, 0.92);
          const arcU = t * 2 - 1;
          const jitterY =
            (cIdx % 2 === 0 ? 1 : -1) *
            0.018 *
            (0.55 + 0.45 * deterministicUnitHash(n.id));
          const fy = clamp(rowYs[r] - 0.028 * (arcU * arcU) + jitterY, 0.14, 0.86);
          canonicalPos.set(n.id, { x: width * fx, y: height * fy });
          tierByNode.set(n.id, rowTiers[r]);
          territoryByNode.set(
            n.id,
            n.status === "reference" ? "reference" : rowTerritories[r]
          );
        });
      }
    } else {
      // Tier 3 — Outer Sweeping Crescent Rim (y ≈ 74%–84%) sorted by 2-pass barycenter to Tier 1/2!
      const t3Pass1 = new Map<string, number>();
      for (const n of tier3Projects) {
        const nbs = adj.get(n.id) ?? new Set<string>();
        const xs: number[] = [];
        for (const nb of nbs) {
          const p = canonicalPos.get(nb);
          if (p) xs.push(p.x);
        }
        t3Pass1.set(
          n.id,
          xs.length > 0
            ? xs.reduce((acc, v) => acc + v, 0) / xs.length
            : width * (0.18 + 0.64 * deterministicUnitHash(n.id))
        );
      }

      const t3Pass2 = new Map<string, number>();
      for (const n of tier3Projects) {
        const nbs = adj.get(n.id) ?? new Set<string>();
        let weightedSum = 0;
        let weightTotal = 0;
        for (const nb of nbs) {
          const p = canonicalPos.get(nb);
          if (p) {
            weightedSum += p.x * 3;
            weightTotal += 3;
          } else if (t3Pass1.has(nb)) {
            weightedSum += t3Pass1.get(nb)!;
            weightTotal += 1;
          }
        }
        t3Pass2.set(
          n.id,
          weightTotal > 0 ? weightedSum / weightTotal : (t3Pass1.get(n.id) ?? width * 0.5)
        );
      }

      tier3Projects.sort((a, b) => {
        const ba = t3Pass2.get(a.id) ?? 0;
        const bb = t3Pass2.get(b.id) ?? 0;
        if (Math.abs(ba - bb) > 2) return ba - bb;
        const da = adj.get(a.id)?.size ?? 0;
        const db = adj.get(b.id)?.size ?? 0;
        return da !== db ? da - db : a.id.localeCompare(b.id);
      });

      tier3Projects.forEach((n, idx) => {
        const t = tier3Projects.length > 1 ? idx / (tier3Projects.length - 1) : 0.5;
        const fx = 0.082 + t * (0.918 - 0.082);
        const arcU = t * 2 - 1;
        const jitterY =
          (idx % 2 === 0 ? 1 : -1) *
          0.017 *
          (0.6 + 0.4 * deterministicUnitHash(n.id));
        const fy = 0.822 - 0.082 * (arcU * arcU) + jitterY;
        canonicalPos.set(n.id, { x: width * fx, y: height * fy });
        tierByNode.set(n.id, 3);
        territoryByNode.set(
          n.id,
          n.status === "reference" ? "reference" : "independent"
        );
      });
    }

    // Conversation Satellite Moons (when filterMode === "sessions"): tight deterministic lunar halos around host planet
    const moonsByHost = new Map<string, GraphNodeExtended[]>();
    for (const n of nodes) {
      if (n.kind !== "conversation") continue;
      const hostId =
        (n.parent_id && canonicalPos.has(n.parent_id) ? n.parent_id : null) ||
        (n.project_id && canonicalPos.has(n.project_id) ? n.project_id : null) ||
        umbrellas[0]?.id ||
        "";
      const arr = moonsByHost.get(hostId) ?? [];
      arr.push(n);
      moonsByHost.set(hostId, arr);
    }

    for (const [hostId, moons] of moonsByHost.entries()) {
      const hostPos = canonicalPos.get(hostId) ?? { x: width * 0.5, y: height * 0.5 };
      const hostTerritory = territoryByNode.get(hostId) ?? "independent";
      const isUmbrellaHost = umbrellaSet.has(hostId);
      const baseOrbitR = isUmbrellaHost ? 35 : 27;
      moons.sort((a, b) => a.id.localeCompare(b.id));
      moons.forEach((m, mIdx) => {
        const ring = Math.floor(mIdx / 10);
        const idxInRing = mIdx % 10;
        const countInRing = Math.min(10, moons.length - ring * 10);
        const ang =
          -Math.PI * 0.88 +
          ((idxInRing + 0.5) / Math.max(1, countInRing)) * Math.PI * 1.76 +
          ring * 0.28;
        const r = baseOrbitR + ring * 13;
        canonicalPos.set(m.id, {
          x: clamp(hostPos.x + Math.cos(ang) * r * 1.15, 22, width - 22),
          y: clamp(hostPos.y + Math.sin(ang) * r * 0.92, 24, height - 24),
        });
        tierByNode.set(m.id, 3);
        territoryByNode.set(m.id, hostTerritory);
      });
    }

    // Apply user custom drag-saved homes from localStorage (if any)
    const customHomes = loadCustomHomes();
    const prevBodies = bodyMapRef.current;

    const bodies: BodyNode[] = nodes.map((node, idx) => {
      const cPos = canonicalPos.get(node.id) ?? { x: width * 0.5, y: height * 0.5 };
      const saved = customHomes[node.id];
      const homeX = saved ? clamp(saved.nx * width, 28, width - 28) : cPos.x;
      const homeY = saved ? clamp(saved.ny * height, 28, height - 28) : cPos.y;
      const tier = tierByNode.get(node.id) ?? 3;
      const territory = territoryByNode.get(node.id) ?? "independent";

      const isProject = isProjectNode(node);
      const geo = getProjectGeometry({
        id: node.id,
        name: node.label,
        isUmbrella:
          isProject && ((childCountMap.get(node.id) ?? 0) > 0 || umbrellaSet.has(node.id)),
        tags: node.tags,
      });
      const radius = computeNodeRadius(node, geo.shape, tier);
      const prev = prevBodies.get(node.id);
      const labelText = (node.short_label || node.label || node.id).trim();
      const labelW = estimatePillWidth(labelText, 10.5, 14);
      const safePrevX = prev && Number.isFinite(prev.x) ? prev.x : homeX;
      const safePrevY = prev && Number.isFinite(prev.y) ? prev.y : homeY;
      const safePrevVx = prev && Number.isFinite(prev.vx) ? prev.vx * 0.3 : 0;
      const safePrevVy = prev && Number.isFinite(prev.vy) ? prev.vy * 0.3 : 0;
      const safePrevLabelX = prev && Number.isFinite(prev.animLabelX) ? prev.animLabelX : homeX;
      const safePrevLabelY =
        prev && Number.isFinite(prev.animLabelY) ? prev.animLabelY : homeY + radius + 15;

      return {
        id: node.id,
        data: node,
        shape: geo.shape,
        tier,
        territory,
        mass: isProject ? geo.mass : 1.0,
        radius,
        canonicalHomeX: cPos.x,
        canonicalHomeY: cPos.y,
        homeX,
        homeY,
        x: safePrevX,
        y: safePrevY,
        vx: safePrevVx,
        vy: safePrevVy,
        orbitPhase: prev ? prev.orbitPhase : (idx * 1.618) % (Math.PI * 2),
        orbitSpeed: geo.shape === "umbrella" ? 0.22 : 0.34 + (idx % 5) * 0.06,
        orbitAmp: geo.shape === "umbrella" ? 0.65 : isProject ? 1.75 : 2.1,
        animAlpha: prev ? prev.animAlpha : 1,
        animScale: prev ? prev.animScale : 1,
        animGlow: prev ? prev.animGlow : 0,
        gravInfluence: prev ? prev.gravInfluence : 0,
        ringAngle: prev ? prev.ringAngle : (idx * 0.9) % (Math.PI * 2),
        labelText,
        labelW,
        labelH: 19,
        labelOffsetX: 0,
        labelOffsetY: radius + 15,
        animLabelX: safePrevLabelX,
        animLabelY: safePrevLabelY,
        labelInitialized: Boolean(prev?.labelInitialized),
      };
    });

    solveNodeLabelOffsets(bodies, width, height);
    for (const b of bodies) {
      if (!b.labelInitialized) {
        b.animLabelX = b.homeX + b.labelOffsetX;
        b.animLabelY = b.homeY + b.labelOffsetY;
      }
    }

    const bodyMap = new Map(bodies.map((b) => [b.id, b]));
    const prevEdgesMap = new Map(edgesRef.current.map((e) => [e.id, e]));

    const validEdges = edges.filter(
      (e) => e.source !== e.target && bodyMap.has(e.source) && bodyMap.has(e.target)
    );
    const bodyEdges: BodyEdge[] = validEdges.map((e, idx) => {
      const prev = prevEdgesMap.get(e.id);
      const srcB = bodyMap.get(e.source);
      const tgtB = bodyMap.get(e.target);
      const srcN = srcB?.data ?? null;
      const tgtN = tgtB?.data ?? null;
      const bundledRelations = filteredData.edgeBundlesById.get(e.id) ?? [e];
      const isAutonomous = bundledRelations.some((rel) => rel.origin === "inferred_evidence");
      const baseKw = distillEdgeKeyword(e, srcN, tgtN);
      const keyword =
        bundledRelations.length > 1 ? `${baseKw} ·${bundledRelations.length}` : baseKw;
      const pillW = estimatePillWidth(keyword, 10, 18);

      // Symmetric canopy curvature for Tier-1 -> Tier-2 parent-child umbilical spokes!
      const isHier = isHierarchyEdgeType(e.edge_type);
      let curveSign = idx % 2 === 0 ? 1 : -1;
      let curveScale = isHier ? 0.58 : 0.88;
      if (isHier && srcB && tgtB) {
        const parentB = srcB.tier <= tgtB.tier ? srcB : tgtB;
        const childB = parentB === srcB ? tgtB : srcB;
        const dx = childB.homeX - parentB.homeX;
        if (Math.abs(dx) < 14) {
          curveScale = 0.16;
          curveSign = 1;
        } else {
          // Account for edge direction (e.source -> e.target) so normal offset bows outward cleanly
          const dirFlip = parentB.id === e.source ? 1 : -1;
          curveSign = (dx < 0 ? 1 : -1) * dirFlip;
          curveScale = 0.56;
        }
      }

      return {
        id: e.id,
        sourceId: e.source,
        targetId: e.target,
        data: e,
        bundledRelations,
        isAutonomous,
        keyword,
        curveSign,
        curveScale,
        animAlpha: prev ? prev.animAlpha : isHier ? 0.38 : 0.1,
        animWidth: prev ? prev.animWidth : isHier ? 1.5 : 0.9,
        pulsePhase: prev ? prev.pulsePhase : (idx * 0.27) % 1,
        pillProgress: prev ? prev.pillProgress : 0,
        pillDelay: 0,
        pillEntering: false,
        pillInitialized: false,
        bestT: 0.5,
        bestOffset: 0,
        pillX: 0,
        pillY: 0,
        pillVx: 0,
        pillVy: 0,
        pillTargetX: 0,
        pillTargetY: 0,
        anchorCurveX: 0,
        anchorCurveY: 0,
        pillW,
        pillH: 21,
      };
    });

    // Post-pass: guarantee NO two non-hierarchy edges incident to the same planet share an identical keyword pill!
    const usedByNode = new Map<string, Set<string>>();
    for (const be of bodyEdges) {
      if (isHierarchyEdgeType(be.data.edge_type)) continue;
      const srcUsed = usedByNode.get(be.sourceId) ?? new Set<string>();
      const tgtUsed = usedByNode.get(be.targetId) ?? new Set<string>();
      if (srcUsed.has(be.keyword) || tgtUsed.has(be.keyword)) {
        const tgtShort = (bodyMap.get(be.targetId)?.data.short_label || "").trim();
        const srcShort = (bodyMap.get(be.sourceId)?.data.short_label || "").trim();
        const rawTrim = (be.data.label || "").trim().replace(/\s+/g, " ");
        let alt =
          rawTrim && rawTrim !== be.keyword && rawTrim.length <= 16
            ? rawTrim
            : tgtShort
              ? `${be.keyword.slice(0, 6)} · ${tgtShort.slice(0, 6)}`
              : srcShort
                ? `${be.keyword.slice(0, 6)} · ${srcShort.slice(0, 6)}`
                : `${be.keyword} Ⅱ`;
        if (alt.length > 16) alt = `${alt.slice(0, 15)}…`;
        be.keyword = alt;
        be.pillW = estimatePillWidth(be.keyword, 10, 18);
      }
      srcUsed.add(be.keyword);
      tgtUsed.add(be.keyword);
      usedByNode.set(be.sourceId, srcUsed);
      usedByNode.set(be.targetId, tgtUsed);
    }

    bodiesRef.current = bodies;
    bodyMapRef.current = bodyMap;
    edgesRef.current = bodyEdges;
    delaunayRef.current =
      bodies.length > 0 ? Delaunay.from(bodies, (d) => d.x, (d) => d.y) : null;
    rebuildNebulaLayer();
  }, [filteredData, size, rebuildNebulaLayer]);

  // Smooth non-passive wheel zoom (prevents browser page zoom even when Ctrl is held!)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      markInteraction();
      panVelocityRef.current = { vx: 0, vy: 0 };
      const factor = e.deltaY < 0 ? 1.14 : 0.875;
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const prev = targetTransformRef.current;
      const nextK = clamp(prev.k * factor, 0.5, 2.5);
      const ratio = nextK / prev.k;
      targetTransformRef.current = {
        k: nextK,
        x: mx - (mx - prev.x) * ratio,
        y: my - (my - prev.y) * ratio,
      };
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [markInteraction]);

  // Main 60 FPS Simulation + Interstellar Wayfinding Physics Inversion + Anti-Occlusion Solver Loop
  useEffect(() => {
    let rafId = 0;
    let lastTime = performance.now();
    let frameCount = 0;
    let radarSweepAngle = 0;
    let prevFocusId: string | null = null;
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const getPalette = () => {
      const styles = getComputedStyle(document.documentElement);
      const v = (name: string, fallback: string) => styles.getPropertyValue(name).trim() || fallback;
      const isDark = themeRef.current === "dark";
      return {
        surface: v("--atlas-surface", isDark ? "#0f151e" : "#ffffff"),
        ink: v("--atlas-ink", isDark ? "#f1f5f9" : "#0f172a"),
        inkSecondary: v("--atlas-ink-secondary", isDark ? "#cbd5e1" : "#334155"),
        muted: v("--atlas-ink-muted", isDark ? "#94a3b8" : "#64748b"),
        accent: v("--atlas-accent", isDark ? "#38bdf8" : "#0ea5a4"),
        verified: v("--atlas-verified", isDark ? "#34d399" : "#10b981"),
        orbit: v("--atlas-orbit", isDark ? "#fbbf24" : "#f59e0b"),
        border: v("--atlas-border", isDark ? "rgba(226,232,240,0.12)" : "rgba(15,23,42,0.12)"),
        isDark,
      };
    };

    const tick = (now: number) => {
      if (document.hidden || !isActiveRef.current) {
        rafId = 0;
        return;
      }

      const dt = Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000));
      lastTime = now;
      frameCount += 1;

      const canvas = canvasRef.current;
      const bodies = bodiesRef.current;
      const bodyMap = bodyMapRef.current;
      const edges = edgesRef.current;
      const { width, height } = sizeRef.current;
      const ptr = pointerRef.current;
      const wfActive = wayfindingActiveRef.current;
      const wfTarget = wayfindingTargetRef.current;
      const g = graphologyRef.current;

      // Smoothly blend Wayfinding Mode (0 = normal gravity-well, 1 = station-keeping wayfinding lock!)
      const wfTargetBlend = wfActive ? 1 : 0;
      const wfLerp = reducedMotion ? 1 : 1 - Math.exp(-dt * 9.5);
      wayfindingBlendRef.current += (wfTargetBlend - wayfindingBlendRef.current) * wfLerp;
      const wfBlend = wayfindingBlendRef.current;
      const normalPhysicsFactor = 1 - wfBlend;

      if (!reducedMotion && wfBlend > 0.02) {
        radarSweepAngle = (radarSweepAngle + dt * 1.15) % (Math.PI * 2);
      }

      // Focus node/edge determination
      const activeWfEdge =
        wfActive && wfTarget?.kind === "edge"
          ? edges.find((e) => e.id === wfTarget.id) ?? null
          : null;
      const rawFocusId =
        wfActive && wfTarget?.kind === "node"
          ? wfTarget.id
          : hoveredIdRef.current ?? selectedIdRef.current;
      const focusId = rawFocusId && bodyMap.has(rawFocusId) ? rawFocusId : null;

      // 0. Smooth Camera Transform Interpolation + Damped Pan Momentum
      if (dragRef.current.mode !== "pan") {
        const pv = panVelocityRef.current;
        if (Math.hypot(pv.vx, pv.vy) > 4) {
          targetTransformRef.current.x += pv.vx * dt;
          targetTransformRef.current.y += pv.vy * dt;
          const panDamp = Math.exp(-dt * 8.5);
          pv.vx *= panDamp;
          pv.vy *= panDamp;
        } else {
          pv.vx = 0;
          pv.vy = 0;
        }
      }
      const camLerp = reducedMotion ? 1 : 1 - Math.exp(-dt * 12.5);
      const rt = renderTransformRef.current;
      const tt = targetTransformRef.current;
      rt.x += (tt.x - rt.x) * camLerp;
      rt.y += (tt.y - rt.y) * camLerp;
      rt.k += (tt.k - rt.k) * camLerp;

      // Smooth cursor gravity well inertia + EMA pointer speed
      const wellLerp = 1 - Math.exp(-dt * 11.5);
      const speedLerp = 1 - Math.exp(-dt * 10.0);
      if (ptr.inside && !reducedMotion) {
        if (ptr.wellStrength < 0.01) {
          ptr.wellX = ptr.rawX;
          ptr.wellY = ptr.rawY;
          ptr.prevRawX = ptr.rawX;
          ptr.prevRawY = ptr.rawY;
          ptr.speed = 0;
        } else {
          const instSpeed = Math.hypot(ptr.rawX - ptr.prevRawX, ptr.rawY - ptr.prevRawY) / dt;
          ptr.speed += (Math.min(2600, instSpeed) - ptr.speed) * speedLerp;
          ptr.prevRawX = ptr.rawX;
          ptr.prevRawY = ptr.rawY;
          ptr.wellX += (ptr.rawX - ptr.wellX) * wellLerp;
          ptr.wellY += (ptr.rawY - ptr.wellY) * wellLerp;
        }
        ptr.wellStrength += (1 - ptr.wellStrength) * wellLerp;
      } else {
        ptr.wellStrength += (0 - ptr.wellStrength) * (1 - Math.exp(-dt * 6));
        ptr.speed += (0 - ptr.speed) * speedLerp;
      }

      const wellWorldX = (ptr.wellX - rt.x) / rt.k;
      const wellWorldY = (ptr.wellY - rt.y) / rt.k;
      const gravRadiusWorld = 260 / rt.k;
      const plummerCore = 76 / rt.k;

      // Build highlighted 1-hop neighborhood (supports BOTH focused node AND focused Wayfinding edge!)
      const focusNeighbors = new Set<string>();
      if (activeWfEdge) {
        focusNeighbors.add(activeWfEdge.sourceId);
        focusNeighbors.add(activeWfEdge.targetId);
      } else if (focusId && g.hasNode(focusId)) {
        focusNeighbors.add(focusId);
        g.forEachNeighbor(focusId, (nb) => focusNeighbors.add(nb));
      }

      // 1. Planetary Physics (Normal Plummer Gravity Well <-> Wayfinding Station-Keeping Lock!)
      const damp = Math.exp(-dt * (6.4 + wfBlend * 5.0)); // extra damping when locking into Wayfinding
      const smoothLerp = 1 - Math.exp(-dt * 8.5);
      const labelLerp = 1 - Math.exp(-dt * 12.0);
      const draggedId =
        dragRef.current.mode === "node" && dragRef.current.moved ? dragRef.current.nodeId : null;
      const draggedBody = draggedId ? bodyMap.get(draggedId) ?? null : null;
      const currentHoverId = hoveredIdRef.current;
      // Freeze orbital phase & non-conservative tangential swirl once pointer/input is idle past activeUntilMs
      // so restX/restY stabilize completely, maxVel decays below 0.45 in <0.4s, and RAF halts at true 0 FPS!
      const orbitActive =
        !reducedMotion && (now <= activeUntilMsRef.current || dragRef.current.mode !== "none");

      for (const b of bodies) {
        const isEdgeEndpoint =
          activeWfEdge !== null &&
          (b.id === activeWfEdge.sourceId || b.id === activeWfEdge.targetId);
        const isFocus = focusId === b.id || isEdgeEndpoint;
        const isNeighbor = focusNeighbors.has(b.id);
        const isHoveredTarget = currentHoverId === b.id;

        const hasFocusScope = Boolean(focusId || activeWfEdge);
        const targetAlpha = hasFocusScope
          ? isFocus
            ? 1
            : isNeighbor
              ? 0.96
              : wfActive
                ? 0.42
                : 0.24
          : 1;
        const targetScale = isFocus ? 1.17 : isNeighbor && hasFocusScope ? 1.06 : 1.0;
        const targetGlow = isFocus ? 1.0 : isNeighbor && hasFocusScope ? 0.45 : 0.0;
        b.animAlpha += (targetAlpha - b.animAlpha) * smoothLerp;
        b.animScale += (targetScale - b.animScale) * smoothLerp;
        b.animGlow += (targetGlow - b.animGlow) * smoothLerp;
        if (orbitActive) {
          b.ringAngle += dt * (b.shape === "umbrella" ? 0.42 : 0.62) * (0.25 + 0.75 * normalPhysicsFactor);
          b.orbitPhase += dt * b.orbitSpeed * normalPhysicsFactor;
        }

        if (draggedId === b.id) {
          b.vx = 0;
          b.vy = 0;
          b.gravInfluence += (0 - b.gravInfluence) * smoothLerp;
        } else {
          const restX =
            reducedMotion || wfActive
              ? b.homeX
              : b.homeX + Math.cos(b.orbitPhase) * b.orbitAmp * normalPhysicsFactor;
          const restY =
            reducedMotion || wfActive
              ? b.homeY
              : b.homeY + Math.sin(b.orbitPhase) * b.orbitAmp * 0.68 * normalPhysicsFactor;

          const kSpring = 11.0 + wfBlend * 14.0;
          let fx = (restX - b.x) * kSpring;
          let fy = (restY - b.y) * kSpring;
          let targetGravInfluence = 0;

          if (
            !reducedMotion &&
            normalPhysicsFactor > 0.03 &&
            ptr.wellStrength > 0.02 &&
            dragRef.current.mode !== "pan"
          ) {
            const dx = wellWorldX - b.x;
            const dy = wellWorldY - b.y;
            const d = Math.hypot(dx, dy);

            if (d > 1 && d < gravRadiusWorld) {
              const s = d / plummerCore;
              const plummer = (s / Math.pow(1 + s * s, 1.5)) / 0.3849;
              const cutoff = Math.pow(1 - d / gravRadiusWorld, 1.65);
              let pullMag =
                (ptr.wellStrength * normalPhysicsFactor * 640 * plummer * cutoff) /
                Math.pow(b.mass, 0.72);

              const innerCapR = 26 / rt.k;
              let swirlFactor = 0.22;
              if (isHoveredTarget || d < innerCapR) {
                swirlFactor = 0;
                pullMag *= isHoveredTarget ? 0.14 : 0.28;
                b.vx *= Math.exp(-dt * 8);
                b.vy *= Math.exp(-dt * 8);
                targetGravInfluence = 0.12 * ptr.wellStrength * normalPhysicsFactor;
              } else {
                const ramp = clamp((d - innerCapR) / (36 / rt.k), 0, 1);
                swirlFactor = orbitActive ? 0.24 * ramp : 0;
                targetGravInfluence = clamp(pullMag / 240, 0, 1);
              }

              const ux = dx / d;
              const uy = dy / d;
              fx += (ux - uy * swirlFactor) * pullMag;
              fy += (uy + ux * swirlFactor) * pullMag;
            }
          }

          if (draggedBody && g.hasNode(b.id) && g.hasEdge(draggedBody.id, b.id)) {
            const dispX = draggedBody.x - draggedBody.homeX;
            const dispY = draggedBody.y - draggedBody.homeY;
            const couple = 13.5 / Math.pow(b.mass, 0.65);
            fx += dispX * couple;
            fy += dispY * couple;
          }

          b.gravInfluence += (targetGravInfluence - b.gravInfluence) * smoothLerp;
          b.vx = (b.vx + fx * dt) * damp;
          b.vy = (b.vy + fy * dt) * damp;
          b.x += b.vx * dt;
          b.y += b.vy * dt;
        }

        const targetLabelX = b.x * rt.k + rt.x + b.labelOffsetX * rt.k;
        const targetLabelY = b.y * rt.k + rt.y + b.labelOffsetY * rt.k;
        if (!b.labelInitialized || reducedMotion) {
          b.animLabelX = targetLabelX;
          b.animLabelY = targetLabelY;
          b.labelInitialized = true;
        } else {
          b.animLabelX += (targetLabelX - b.animLabelX) * labelLerp;
          b.animLabelY += (targetLabelY - b.animLabelY) * labelLerp;
        }
      }

      if (frameCount % 6 === 0 && bodies.length > 0) {
        delaunayRef.current = Delaunay.from(bodies, (d) => d.x, (d) => d.y);
      }

      // 2. Determine Edge Pill Revelation (Normal Focus vs. Wayfinding Local Clue Radar!)
      const scannerX = ptr.inside ? ptr.wellX : width / 2;
      const scannerY = ptr.inside ? ptr.wellY : height / 2;
      const radarRadius = 242;

      if (wfActive) {
        // In Wayfinding mode: bloom edges near cursor scanner OR incident to focused planet/edge!
        let revealedCount = 0;
        const candidates: Array<{ edge: BodyEdge; dist: number; priority: number }> = [];
        for (const e of edges) {
          const s = bodyMap.get(e.sourceId);
          const trg = bodyMap.get(e.targetId);
          if (!s || !trg) continue;
          const p0x = s.x * rt.k + rt.x;
          const p0y = s.y * rt.k + rt.y;
          const p1x = trg.x * rt.k + rt.x;
          const p1y = trg.y * rt.k + rt.y;
          const { cx, cy } = computeQuadraticControl(p0x, p0y, p1x, p1y, e.curveSign, e.curveScale);
          const mid = quadBezierPoint(p0x, p0y, cx, cy, p1x, p1y, e.pillInitialized ? e.bestT : 0.5);

          const isSelectedEdge = activeWfEdge?.id === e.id;
          const isIncidentToFocus =
            focusId !== null && (e.sourceId === focusId || e.targetId === focusId);
          const distToCursor = ptr.inside
            ? Math.min(
                Math.hypot(mid.x - scannerX, mid.y - scannerY),
                e.pillInitialized
                  ? Math.hypot(e.pillX - scannerX, e.pillY - scannerY)
                  : Infinity
              )
            : Math.hypot(mid.x - width / 2, mid.y - height / 2);

          const inRadar = ptr.inside ? distToCursor <= radarRadius : true;
          if (isSelectedEdge || isIncidentToFocus || inRadar) {
            const priority =
              (isSelectedEdge ? 1000 : 0) +
              (isIncidentToFocus ? 500 : 0) +
              ((e.data.clues?.length ?? 0) > 0 ? 120 : 0) +
              (!isHierarchyEdgeType(e.data.edge_type) ? 50 : 0) -
              distToCursor * 0.4;
            candidates.push({ edge: e, dist: distToCursor, priority });
          }
        }
        candidates.sort((a, b) => b.priority - a.priority);
        const maxRadarPills = ptr.inside ? 10 : 8;
        const revealedSet = new Set(candidates.slice(0, maxRadarPills).map((c) => c.edge.id));

        for (const e of edges) {
          if (revealedSet.has(e.id)) {
            if (!e.pillEntering) {
              e.pillEntering = true;
              e.pillDelay = reducedMotion ? 0 : Math.min(0.22, revealedCount * 0.032);
              revealedCount += 1;
            }
          } else {
            e.pillEntering = false;
            e.pillDelay = 0;
          }
        }
        prevFocusId = null;
      } else if (focusId !== prevFocusId) {
        prevFocusId = focusId;
        if (focusId) {
          const focusBody = bodyMap.get(focusId);
          const umbrellaChildren = childCountMapRef.current.get(focusId) ?? 0;
          const incident = edges.filter((e) => {
            if (e.sourceId !== focusId && e.targetId !== focusId) return false;
            // In Normal mode, suppress repetitive generic "子课题" pills on umbrella spokes when >2 children exist!
            if (
              umbrellaChildren > 2 &&
              isHierarchyEdgeType(e.data.edge_type) &&
              (e.keyword === "子课题" || e.keyword === "子母课题")
            ) {
              return false;
            }
            return true;
          });
          incident.sort((a, b) => {
            const oa = bodyMap.get(a.sourceId === focusId ? a.targetId : a.sourceId);
            const ob = bodyMap.get(b.sourceId === focusId ? b.targetId : b.sourceId);
            if (!focusBody || !oa || !ob) return 0;
            const angA = Math.atan2(oa.y - focusBody.y, oa.x - focusBody.x);
            const angB = Math.atan2(ob.y - focusBody.y, ob.x - focusBody.x);
            return angA - angB;
          });
          const shownSet = new Set(incident.map((e) => e.id));
          incident.forEach((e, rank) => {
            e.pillDelay = reducedMotion ? 0 : rank * 0.045;
            e.pillEntering = true;
          });
          for (const e of edges) {
            if (!shownSet.has(e.id)) {
              e.pillEntering = false;
              e.pillDelay = 0;
            }
          }
        } else {
          for (const e of edges) {
            e.pillEntering = false;
            e.pillDelay = 0;
          }
        }
      }

      const activePills: Array<{
        edge: BodyEdge;
        p0x: number;
        p0y: number;
        cx: number;
        cy: number;
        p1x: number;
        p1y: number;
      }> = [];

      for (const e of edges) {
        const s = bodyMap.get(e.sourceId);
        const trg = bodyMap.get(e.targetId);
        if (!s || !trg) continue;

        const isActiveEdge = activeWfEdge?.id === e.id;
        const isFocused =
          isActiveEdge ||
          (focusId !== null && !activeWfEdge && (s.id === focusId || trg.id === focusId));
        const isRadarRevealed = wfActive && e.pillEntering;

        const isHierarchy = isHierarchyEdgeType(e.data.edge_type);
        const targetEdgeAlpha = isActiveEdge
          ? 0.98
          : isFocused
            ? 0.92
            : isRadarRevealed
              ? 0.62
              : focusId || activeWfEdge
                ? isHierarchy
                  ? 0.14
                  : 0.06
                : isHierarchy
                  ? 0.39
                  : filterModeRef.current === "cross"
                    ? 0.22
                    : 0.10;
        const targetWidth = isActiveEdge
          ? 2.5
          : isFocused
            ? 2.05
            : isRadarRevealed
              ? 1.55
              : isHierarchy
                ? 1.5
                : 0.92;

        e.animAlpha += (targetEdgeAlpha - e.animAlpha) * smoothLerp;
        e.animWidth += (targetWidth - e.animWidth) * smoothLerp;

        if (!reducedMotion && e.animAlpha > 0.35) {
          e.pulsePhase = (e.pulsePhase + dt * (isFocused ? 0.42 : 0.18)) % 1;
        }

        if (e.pillEntering) {
          if (e.pillDelay > 0) {
            e.pillDelay = Math.max(0, e.pillDelay - dt);
          } else {
            e.pillProgress = Math.min(1, e.pillProgress + dt * (reducedMotion ? 10 : 3.8));
          }
        } else {
          e.pillProgress = Math.max(0, e.pillProgress - dt * (reducedMotion ? 10 : 3.2));
          if (e.pillProgress <= 0.004) {
            e.pillProgress = 0;
            e.pillInitialized = false;
          }
        }

        if (e.pillProgress > 0.005) {
          const p0x = s.x * rt.k + rt.x;
          const p0y = s.y * rt.k + rt.y;
          const p1x = trg.x * rt.k + rt.x;
          const p1y = trg.y * rt.k + rt.y;
          const { cx: ctrlX, cy: ctrlY } = computeQuadraticControl(
            p0x,
            p0y,
            p1x,
            p1y,
            e.curveSign,
            e.curveScale
          );
          activePills.push({
            edge: e,
            p0x,
            p0y,
            cx: ctrlX,
            cy: ctrlY,
            p1x,
            p1y,
          });
        }
      }

      // 3. Zero-Flip Continuous Gradient-Flow Anti-Occlusion Pill Solver + Mode-Aware Cursor Avoidance
      if (activePills.length > 0) {
        const obstacleRects: RectBox[] = [];
        for (const b of bodies) {
          const sx = b.x * rt.k + rt.x;
          const sy = b.y * rt.k + rt.y;
          const sr = b.radius * rt.k * b.animScale + 9;
          obstacleRects.push({ cx: sx, cy: sy, hw: sr, hh: sr });
          // Generous node-label AABB clearance so upper edge pills NEVER graze planet labels!
          obstacleRects.push({
            cx: b.animLabelX,
            cy: b.animLabelY,
            hw: b.labelW / 2 + 8,
            hh: b.labelH / 2 + 7,
          });
        }

        // Keep bottom Focus Inspector Card clear in Normal mode
        if (!wfActive && focusId) {
          const cardSide = inspectorSideRef.current;
          obstacleRects.push({
            cx: cardSide === "right" ? width - 152 : 152,
            cy: height - 76,
            hw: 148,
            hh: 74,
          });
        }

        const focusBody = focusId ? bodyMap.get(focusId) : null;
        const focusScreenX = focusBody ? focusBody.x * rt.k + rt.x : scannerX;
        const focusScreenY = focusBody ? focusBody.y * rt.k + rt.y : scannerY;

        for (const item of activePills) {
          const { edge, p0x, p0y, cx, cy, p1x, p1y } = item;
          const hw = edge.pillW / 2;
          const hh = edge.pillH / 2;

          if (!edge.pillInitialized) {
            let bestScore = Infinity;
            let chosenT = 0.5;
            let chosenOff = 0;
            let bestX = (p0x + p1x) / 2;
            let bestY = (p0y + p1y) / 2;
            let bestCurveX = bestX;
            let bestCurveY = bestY;

            for (const ct of CURVE_CANDIDATE_TS) {
              const pt = quadBezierPoint(p0x, p0y, cx, cy, p1x, p1y, ct);
              for (const dPerp of CURVE_NORMAL_OFFSETS) {
                const candX = pt.x + pt.nx * dPerp;
                const candY = pt.y + pt.ny * dPerp;
                const candBox: RectBox = { cx: candX, cy: candY, hw, hh };

                let energy = Math.abs(ct - 0.5) * 44 + Math.abs(dPerp) * 0.42;
                if (candX - hw < 12) energy += (12 - (candX - hw)) * 18;
                if (candX + hw > width - 12) energy += (candX + hw - (width - 12)) * 18;
                if (candY - hh < 36) energy += (36 - (candY - hh)) * 18;
                if (candY + hh > height - 12) energy += (candY + hh - (height - 12)) * 18;

                for (const obs of obstacleRects) {
                  const ov = rectOverlapPenalty(candBox, obs, 11);
                  if (ov > 0) energy += ov * 1.4 + 220;
                }

                for (const other of activePills) {
                  if (other.edge.id === edge.id) continue;
                  const om = quadBezierPoint(
                    other.p0x,
                    other.p0y,
                    other.cx,
                    other.cy,
                    other.p1x,
                    other.p1y,
                    0.5
                  );
                  const dOther = Math.hypot(candX - om.x, candY - om.y);
                  if (dOther < 46) energy += (46 - dOther) * 2.5;
                }

                if (energy < bestScore) {
                  bestScore = energy;
                  chosenT = ct;
                  chosenOff = dPerp;
                  bestX = candX;
                  bestY = candY;
                  bestCurveX = pt.x;
                  bestCurveY = pt.y;
                }
              }
            }

            edge.bestT = chosenT;
            edge.bestOffset = chosenOff;
            edge.pillTargetX = clamp(bestX, hw + 10, width - hw - 10);
            edge.pillTargetY = clamp(bestY, hh + 34, height - hh - 10);
            edge.anchorCurveX = bestCurveX;
            edge.anchorCurveY = bestCurveY;

            const dx = edge.pillTargetX - focusScreenX;
            const dy = edge.pillTargetY - focusScreenY;
            edge.pillX = edge.pillTargetX - dx * 0.14;
            edge.pillY = edge.pillTargetY - dy * 0.14;
            edge.pillVx = 0;
            edge.pillVy = 0;
            edge.pillInitialized = true;
          } else {
            const pt = quadBezierPoint(p0x, p0y, cx, cy, p1x, p1y, edge.bestT);
            edge.anchorCurveX = pt.x;
            edge.anchorCurveY = pt.y;
          }
        }

        const relaxed = activePills.map((item) => {
          const e = item.edge;
          const pt = quadBezierPoint(item.p0x, item.p0y, item.cx, item.cy, item.p1x, item.p1y, e.bestT);
          return {
            edge: e,
            anchorX: clamp(pt.x + pt.nx * e.bestOffset, e.pillW / 2 + 10, width - e.pillW / 2 - 10),
            anchorY: clamp(pt.y + pt.ny * e.bestOffset, e.pillH / 2 + 34, height - e.pillH / 2 - 10),
            x: e.pillTargetX,
            y: e.pillTargetY,
            hw: e.pillW / 2,
            hh: e.pillH / 2,
          };
        });

        const pad = 12;
        const padX = 14;
        const padY = 8;
        for (let pass = 0; pass < 14; pass += 1) {
          for (let i = 0; i < relaxed.length; i += 1) {
            const a = relaxed[i];
            // Boost obstacle & sibling AABB repulsion strongly over midpoint pull (Critic A #1 & #4)
            let gx = (a.anchorX - a.x) * 0.1;
            let gy = (a.anchorY - a.y) * 0.1;

            for (const obs of obstacleRects) {
              const ox = a.hw + obs.hw + pad - Math.abs(a.x - obs.cx);
              const oy = a.hh + obs.hh + pad - Math.abs(a.y - obs.cy);
              if (ox > 0 && oy > 0) {
                if (ox < oy) gx += (a.x >= obs.cx ? 1 : -1) * ox * 0.95;
                else gy += (a.y >= obs.cy ? 1 : -1) * oy * 0.95;
              }
            }

            for (let j = i + 1; j < relaxed.length; j += 1) {
              const b = relaxed[j];
              const ox = a.hw + b.hw + padX - Math.abs(a.x - b.x);
              const oy = Math.max(22, a.hh + b.hh + padY) - Math.abs(a.y - b.y);
              if (ox > 0 && oy > 0) {
                if (oy <= ox * 0.78) {
                  const s = a.y <= b.y ? -1 : 1;
                  const push = oy * 0.86;
                  gy += s * push;
                  b.y -= s * push;
                } else {
                  const s = a.x <= b.x ? -1 : 1;
                  const push = ox * 0.86;
                  gx += s * push;
                  b.x -= s * push;
                }
              }
            }

            a.x = clamp(a.x + gx, a.hw + 10, width - a.hw - 10);
            a.y = clamp(a.y + gy, a.hh + 34, height - a.hh - 10);
          }
        }

        // Step B2: Gentle, Speed- & Amplitude-Capped Cursor Avoidance with CLICK FREEZE (<= 44px)!
        if (ptr.inside && !reducedMotion && normalPhysicsFactor > 0.04) {
          const speedAtten = 1 / (1 + Math.pow(ptr.speed / 420, 2));
          const rFreeze = 44; // Click-freeze capture radius so user NEVER chases a fleeing pill!
          const rAvoid = 84;
          const aMax = 24 * normalPhysicsFactor;
          for (const a of relaxed) {
            if (wfTarget?.kind === "edge" && wfTarget.id === a.edge.id) continue;
            const nearestX = clamp(ptr.rawX, a.x - a.hw, a.x + a.hw);
            const nearestY = clamp(ptr.rawY, a.y - a.hh, a.y + a.hh);
            const edgeDist = Math.hypot(ptr.rawX - nearestX, ptr.rawY - nearestY);
            if (edgeDist <= rFreeze) continue;
            if (edgeDist < rAvoid) {
              const normDist = (edgeDist - rFreeze) / (rAvoid - rFreeze);
              const env = Math.sin(normDist * Math.PI) * 0.85;
              let dx = a.x - ptr.rawX;
              let dy = a.y - ptr.rawY;
              let len = Math.hypot(dx, dy);
              if (len < 1) {
                dx = a.x - focusScreenX;
                dy = a.y - focusScreenY;
                len = Math.hypot(dx, dy) || 1;
              }
              const disp = Math.min(aMax, aMax * env * speedAtten);
              a.x = clamp(a.x + (dx / len) * disp, a.hw + 10, width - a.hw - 10);
              a.y = clamp(a.y + (dy / len) * disp, a.hh + 34, height - a.hh - 10);
            }
          }

          for (let pass = 0; pass < 2; pass += 1) {
            for (let i = 0; i < relaxed.length; i += 1) {
              const a = relaxed[i];
              for (let j = i + 1; j < relaxed.length; j += 1) {
                const b = relaxed[j];
                const ox = a.hw + b.hw + pad - Math.abs(a.x - b.x);
                const oy = a.hh + b.hh + pad - Math.abs(a.y - b.y);
                if (ox > 0 && oy > 0) {
                  if (oy <= ox) {
                    const s = a.y <= b.y ? -1 : 1;
                    a.y = clamp(a.y + s * oy * 0.5, a.hh + 34, height - a.hh - 10);
                    b.y = clamp(b.y - s * oy * 0.5, b.hh + 34, height - b.hh - 10);
                  } else {
                    const s = a.x <= b.x ? -1 : 1;
                    a.x = clamp(a.x + s * ox * 0.5, a.hw + 10, width - a.hw - 10);
                    b.x = clamp(b.x - s * ox * 0.5, b.hw + 10, width - b.hw - 10);
                  }
                }
              }
            }
          }
        }

        // Step C: Critically-Damped 2nd-Order Spring Glide (V_max = 165 px/s)
        const omega0 = 11.5;
        const zeta = 0.92;
        const maxPillSpeed = 165;
        for (const r of relaxed) {
          const e = r.edge;
          e.pillTargetX = r.x;
          e.pillTargetY = r.y;

          if (reducedMotion) {
            e.pillX = r.x;
            e.pillY = r.y;
            e.pillVx = 0;
            e.pillVy = 0;
          } else {
            const subDt = dt * 0.5;
            for (let s = 0; s < 2; s += 1) {
              const ax =
                omega0 * omega0 * (e.pillTargetX - e.pillX) - 2 * zeta * omega0 * e.pillVx;
              const ay =
                omega0 * omega0 * (e.pillTargetY - e.pillY) - 2 * zeta * omega0 * e.pillVy;
              e.pillVx += ax * subDt;
              e.pillVy += ay * subDt;
              const vMag = Math.hypot(e.pillVx, e.pillVy);
              if (vMag > maxPillSpeed) {
                const sc = maxPillSpeed / vMag;
                e.pillVx *= sc;
                e.pillVy *= sc;
              }
              e.pillX += e.pillVx * subDt;
              e.pillY += e.pillVy * subDt;
            }
          }
        }

        // R15: Hard AABB Non-Overlap Guarantee on Rendered Pill Coordinates in Wayfinding Mode (minDy >= 22px, minDx >= 12px)
        if (wfActive && relaxed.length > 1) {
          for (let pass = 0; pass < 4; pass += 1) {
            for (let i = 0; i < relaxed.length; i += 1) {
              const ea = relaxed[i].edge;
              for (let j = i + 1; j < relaxed.length; j += 1) {
                const eb = relaxed[j].edge;
                const minDx = ea.pillW * 0.5 + eb.pillW * 0.5 + 12;
                const minDy = Math.max(22, ea.pillH * 0.5 + eb.pillH * 0.5 + 6);
                const ox = minDx - Math.abs(ea.pillX - eb.pillX);
                const oy = minDy - Math.abs(ea.pillY - eb.pillY);
                if (ox > 0 && oy > 0) {
                  if (oy <= ox) {
                    const s = ea.pillY <= eb.pillY ? -1 : 1;
                    ea.pillY = clamp(ea.pillY + s * oy * 0.52, ea.pillH * 0.5 + 34, height - ea.pillH * 0.5 - 10);
                    eb.pillY = clamp(eb.pillY - s * oy * 0.52, eb.pillH * 0.5 + 34, height - eb.pillH * 0.5 - 10);
                  } else {
                    const s = ea.pillX <= eb.pillX ? -1 : 1;
                    ea.pillX = clamp(ea.pillX + s * ox * 0.52, ea.pillW * 0.5 + 10, width - ea.pillW * 0.5 - 10);
                    eb.pillX = clamp(eb.pillX - s * ox * 0.52, eb.pillW * 0.5 + 10, width - eb.pillW * 0.5 - 10);
                  }
                }
              }
            }
          }
        }
      }

      // 4. HiDPI Canvas 2D Render
      if (canvas) {
        const ctx = canvas.getContext("2d");
        if (ctx) {
          const dpr = Math.min(window.devicePixelRatio || 1, 2);
          if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
            canvas.width = width * dpr;
            canvas.height = height * dpr;
          }

          const pal = getPalette();
          ctx.save();
          ctx.scale(dpr, dpr);
          ctx.clearRect(0, 0, width, height);

          // 4A. Spacetime Warped Coordinate Lattice + Cursor Gravity Well (Normal) OR Wayfinding Scanner Aperture (Ctrl!)
          const gridStep = 36;
          const warpR = 250;
          const warpStrength = reducedMotion ? 0 : ptr.wellStrength * normalPhysicsFactor;
          const warpPoint = (gx: number, gy: number) => {
            if (warpStrength < 0.01) return { x: gx, y: gy };
            const dx = ptr.wellX - gx;
            const dy = ptr.wellY - gy;
            const d = Math.hypot(dx, dy);
            if (d < 1 || d >= warpR) return { x: gx, y: gy };
            const f = 1 - d / warpR;
            const pull = warpStrength * 18 * f * f * (d / (d + 22));
            return { x: gx + (dx / d) * pull, y: gy + (dy / d) * pull };
          };

          const offX = ((rt.x % gridStep) + gridStep) % gridStep;
          const offY = ((rt.y % gridStep) + gridStep) % gridStep;
          const cols: number[] = [];
          for (let x = offX - gridStep; x <= width + gridStep; x += gridStep) cols.push(x);
          const rows: number[] = [];
          for (let y = offY - gridStep; y <= height + gridStep; y += gridStep) rows.push(y);

          ctx.strokeStyle = pal.isDark
            ? `rgba(148, 163, 184, ${(0.075 + wfBlend * 0.04).toFixed(3)})`
            : `rgba(15, 23, 42, ${(0.055 + wfBlend * 0.03).toFixed(3)})`;
          ctx.lineWidth = 0.85;
          ctx.beginPath();
          for (const rx of cols) {
            for (let ri = 0; ri < rows.length; ri += 1) {
              const p = warpPoint(rx, rows[ri]);
              if (ri === 0) ctx.moveTo(p.x, p.y);
              else ctx.lineTo(p.x, p.y);
            }
          }
          for (const ry of rows) {
            for (let ci = 0; ci < cols.length; ci += 1) {
              const p = warpPoint(cols[ci], ry);
              if (ci === 0) ctx.moveTo(p.x, p.y);
              else ctx.lineTo(p.x, p.y);
            }
          }
          ctx.stroke();

          // Normal Mode Gravity Well Halo + Lensing Arcs
          if (warpStrength > 0.03) {
            ctx.fillStyle = pal.isDark
              ? `rgba(56, 189, 248, ${(0.24 * warpStrength).toFixed(3)})`
              : `rgba(14, 165, 164, ${(0.24 * warpStrength).toFixed(3)})`;
            for (const rx of cols) {
              if (Math.abs(rx - ptr.wellX) > warpR) continue;
              for (const ry of rows) {
                if (Math.abs(ry - ptr.wellY) > warpR) continue;
                const d = Math.hypot(rx - ptr.wellX, ry - ptr.wellY);
                if (d < warpR) {
                  const p = warpPoint(rx, ry);
                  const dotR = 1 + (1 - d / warpR) * 1.25;
                  ctx.beginPath();
                  ctx.arc(p.x, p.y, dotR, 0, Math.PI * 2);
                  ctx.fill();
                }
              }
            }

            const grad = ctx.createRadialGradient(
              ptr.wellX,
              ptr.wellY,
              4,
              ptr.wellX,
              ptr.wellY,
              168
            );
            grad.addColorStop(
              0,
              pal.isDark
                ? `rgba(56, 189, 248, ${(0.12 * warpStrength).toFixed(3)})`
                : `rgba(14, 165, 164, ${(0.10 * warpStrength).toFixed(3)})`
            );
            grad.addColorStop(1, "rgba(0,0,0,0)");
            ctx.beginPath();
            ctx.arc(ptr.wellX, ptr.wellY, 168, 0, Math.PI * 2);
            ctx.fillStyle = grad;
            ctx.fill();

            ctx.save();
            ctx.strokeStyle = pal.accent;
            ctx.lineWidth = 0.85;
            for (const [rad, mult] of [
              [44, 0.24],
              [102, 0.13],
              [172, 0.06],
            ] as const) {
              ctx.globalAlpha = warpStrength * mult;
              ctx.setLineDash(rad > 80 ? [3, 5] : []);
              ctx.beginPath();
              ctx.arc(ptr.wellX, ptr.wellY, rad, 0, Math.PI * 2);
              ctx.stroke();
            }
            ctx.restore();

            const influenced = bodies
              .filter((b) => b.gravInfluence > 0.08 && b.id !== currentHoverId)
              .sort((a, b) => b.gravInfluence - a.gravInfluence)
              .slice(0, 4);

            for (let idx = 0; idx < influenced.length; idx += 1) {
              const b = influenced[idx];
              const bx = b.x * rt.k + rt.x;
              const by = b.y * rt.k + rt.y;
              const ctrl = computeQuadraticControl(
                ptr.wellX,
                ptr.wellY,
                bx,
                by,
                idx % 2 === 0 ? 1 : -1,
                0.55
              );
              const arcAlpha = clamp(b.gravInfluence * warpStrength * 0.28, 0, 0.28);
              ctx.save();
              ctx.globalAlpha = arcAlpha;
              ctx.strokeStyle = b.data.is_resurface_candidate ? pal.orbit : pal.accent;
              ctx.lineWidth = 1.0;
              ctx.setLineDash([2.5, 4]);
              ctx.beginPath();
              ctx.moveTo(ptr.wellX, ptr.wellY);
              ctx.quadraticCurveTo(ctrl.cx, ctrl.cy, bx, by);
              ctx.stroke();
              ctx.restore();
            }
          }

          // Interstellar Wayfinding Mode: Outer Wilds / Citizen Sleeper Concentric Scanner Aperture!
          if (wfBlend > 0.02) {
            const rScan = 230 * (0.86 + 0.14 * wfBlend);
            ctx.save();

            // Subtle radar fill wash
            const scanGrad = ctx.createRadialGradient(
              scannerX,
              scannerY,
              12,
              scannerX,
              scannerY,
              rScan
            );
            scanGrad.addColorStop(
              0,
              pal.isDark
                ? `rgba(56, 189, 248, ${(0.07 * wfBlend).toFixed(3)})`
                : `rgba(14, 165, 164, ${(0.065 * wfBlend).toFixed(3)})`
            );
            scanGrad.addColorStop(
              0.82,
              pal.isDark
                ? `rgba(56, 189, 248, ${(0.025 * wfBlend).toFixed(3)})`
                : `rgba(14, 165, 164, ${(0.02 * wfBlend).toFixed(3)})`
            );
            scanGrad.addColorStop(1, "rgba(0,0,0,0)");
            ctx.beginPath();
            ctx.arc(scannerX, scannerY, rScan, 0, Math.PI * 2);
            ctx.fillStyle = scanGrad;
            ctx.fill();

            // Outer calibrated bezel ring + inner dashed tracking ring
            ctx.strokeStyle = pal.accent;
            ctx.globalAlpha = wfBlend * 0.34;
            ctx.lineWidth = 1.1;
            ctx.beginPath();
            ctx.arc(scannerX, scannerY, rScan, 0, Math.PI * 2);
            ctx.stroke();

            ctx.globalAlpha = wfBlend * 0.18;
            ctx.setLineDash([3, 5]);
            ctx.beginPath();
            ctx.arc(scannerX, scannerY, rScan * 0.56, 0, Math.PI * 2);
            ctx.stroke();
            ctx.setLineDash([]);

            // 24 precision degree ticks around bezel + cardinal crosshair hairlines
            ctx.globalAlpha = wfBlend * 0.36;
            ctx.lineWidth = 1;
            ctx.beginPath();
            for (let i = 0; i < 24; i += 1) {
              const ang = (i * Math.PI * 2) / 24;
              const isCardinal = i % 6 === 0;
              const inner = isCardinal ? rScan - 14 : rScan - 5.5;
              ctx.moveTo(scannerX + Math.cos(ang) * inner, scannerY + Math.sin(ang) * inner);
              ctx.lineTo(scannerX + Math.cos(ang) * rScan, scannerY + Math.sin(ang) * rScan);
            }
            ctx.stroke();

            // Delicate rotating radar sweep arc
            if (!reducedMotion) {
              ctx.globalAlpha = wfBlend * 0.16;
              ctx.beginPath();
              ctx.moveTo(scannerX, scannerY);
              ctx.arc(scannerX, scannerY, rScan, radarSweepAngle, radarSweepAngle + 0.52);
              ctx.closePath();
              ctx.fillStyle = pal.accent;
              ctx.fill();

              ctx.globalAlpha = wfBlend * 0.42;
              ctx.beginPath();
              ctx.moveTo(scannerX, scannerY);
              ctx.lineTo(
                scannerX + Math.cos(radarSweepAngle + 0.52) * rScan,
                scannerY + Math.sin(radarSweepAngle + 0.52) * rScan
              );
              ctx.strokeStyle = pal.accent;
              ctx.lineWidth = 1.1;
              ctx.stroke();
            }

            ctx.restore();
          }

          // 4A-2. Astrophysical Ambient Parallax Star-Dust Pool (76 motes, 3 depth layers, Live Plummer Swirl + Wayfinding Crystallization)
          if (dustRef.current.length === 0) {
            dustRef.current = createDustPool(width, height);
          }
          const dustPool = dustRef.current;
          const rScanCryst = 230 * (0.86 + 0.14 * wfBlend);
          const dustR = 260;
          const dustPlummerCore = 62;
          const dustDamp = Math.exp(-dt * 2.6);

          ctx.save();
          for (let i = 0; i < dustPool.length; i += 1) {
            const m = dustPool[i];

            if (!reducedMotion) {
              m.phase += dt * m.twinkleSpeed;
              // Base restoring drift back toward gentle parallax velocity
              const depthParallax = m.depth === 0 ? 0.5 : m.depth === 1 ? 0.85 : 1.15;
              let ax = (m.baseVx - m.vx) * 1.45;
              let ay = (m.baseVy - m.vy) * 1.45;

              // Normal Mode: Live Plummer Gravity-Well Swirl around cursor!
              if (normalPhysicsFactor > 0.04 && ptr.wellStrength > 0.03 && dragRef.current.mode !== "pan") {
                const dx = ptr.wellX - m.x;
                const dy = ptr.wellY - m.y;
                const d = Math.hypot(dx, dy);
                if (d > 6 && d < dustR) {
                  const s = d / dustPlummerCore;
                  const plum = (s / Math.pow(1 + s * s, 1.5)) / 0.3849;
                  const cutoff = Math.pow(1 - d / dustR, 1.35);
                  const mag = ptr.wellStrength * normalPhysicsFactor * 430 * plum * cutoff * depthParallax;
                  const ux = dx / d;
                  const uy = dy / d;
                  // Radial attraction + strong tangential orbital swirl (comet curvature!)
                  const swirl = d < 32 ? 1.15 : 0.76;
                  const radial = d < 26 ? -0.35 : 0.62;
                  ax += (ux * radial - uy * swirl) * mag;
                  ay += (uy * radial + ux * swirl) * mag;
                }
              }

              // Wayfinding Mode (Ctrl): gentle orbital crystallization along the R ≈ 230px Scanner Perimeter!
              if (wfBlend > 0.05) {
                const dx = m.x - scannerX;
                const dy = m.y - scannerY;
                const d = Math.hypot(dx, dy);
                if (d > 12 && Math.abs(d - rScanCryst) < 62) {
                  const ux = dx / d;
                  const uy = dy / d;
                  const radialErr = rScanCryst - d;
                  const proximity = 1 - Math.abs(radialErr) / 62;
                  ax += (ux * radialErr * 4.2 - uy * 46 * proximity) * wfBlend;
                  ay += (uy * radialErr * 4.2 + ux * 46 * proximity) * wfBlend;
                }
              }

              m.vx = (m.vx + ax * dt) * dustDamp;
              m.vy = (m.vy + ay * dt) * dustDamp;
              const spd = Math.hypot(m.vx, m.vy);
              if (spd > 240) {
                const inv = 240 / spd;
                m.vx *= inv;
                m.vy *= inv;
              }
              m.x += m.vx * dt;
              m.y += m.vy * dt;

              // Seamless toroidal wrap across viewport
              if (m.x < -12) m.x += width + 24;
              else if (m.x > width + 12) m.x -= width + 24;
              if (m.y < -12) m.y += height + 24;
              else if (m.y > height + 12) m.y -= height + 24;
            } else {
              // Keep static flecks wrapped if canvas resized
              if (m.x > width) m.x = m.x % Math.max(1, width);
              if (m.y > height) m.y = m.y % Math.max(1, height);
            }

            const twinkle = reducedMotion ? 0.55 : 0.58 + 0.42 * Math.sin(m.phase);
            const nearScannerRing =
              wfBlend > 0.08 && Math.abs(Math.hypot(m.x - scannerX, m.y - scannerY) - rScanCryst) < 28;
            const ringBoost = nearScannerRing ? wfBlend * 0.24 : 0;
            const alpha = clamp(
              m.alphaBase * twinkle * (pal.isDark ? 1.08 : 0.88) + ringBoost,
              0.08,
              pal.isDark ? 0.48 : 0.4
            );

            const moteColor = nearScannerRing
              ? pal.accent
              : m.tint === "accent"
                ? pal.accent
                : m.tint === "orbit"
                  ? pal.orbit
                  : m.tint === "verified"
                    ? pal.verified
                    : pal.isDark
                      ? "#cbd5e1"
                      : "#64748b";

            // Whisper-thin velocity comet tail when accelerated inside the gravity well!
            if (!reducedMotion) {
              const spd = Math.hypot(m.vx, m.vy);
              if (spd > 28) {
                const tailLen = clamp((spd - 24) * 0.055, 2, 8.5);
                const tx = m.x - (m.vx / spd) * tailLen;
                const ty = m.y - (m.vy / spd) * tailLen;
                ctx.globalAlpha = alpha * 0.52;
                ctx.strokeStyle = moteColor;
                ctx.lineWidth = Math.max(0.75, m.radius * 0.72);
                ctx.lineCap = "round";
                ctx.beginPath();
                ctx.moveTo(tx, ty);
                ctx.lineTo(m.x, m.y);
                ctx.stroke();
              }
            }

            ctx.globalAlpha = alpha;
            ctx.fillStyle = moteColor;
            if (m.shape === "diamond") {
              const r = m.radius * 1.15;
              ctx.beginPath();
              ctx.moveTo(m.x, m.y - r);
              ctx.lineTo(m.x + r * 0.85, m.y);
              ctx.lineTo(m.x, m.y + r);
              ctx.lineTo(m.x - r * 0.85, m.y);
              ctx.closePath();
              ctx.fill();
            } else {
              ctx.beginPath();
              ctx.arc(m.x, m.y, m.radius, 0, Math.PI * 2);
              ctx.fill();
            }
          }
          ctx.restore();

          // Faint elliptical astrolabe reference rings
          ctx.save();
          ctx.strokeStyle = pal.isDark
            ? "rgba(148, 163, 184, 0.08)"
            : "rgba(15, 23, 42, 0.05)";
          ctx.setLineDash([2, 6]);
          ctx.lineWidth = 1;
          for (const [erx, ery] of [
            [width * 0.2, height * 0.26],
            [width * 0.36, height * 0.42],
          ] as const) {
            ctx.beginPath();
            ctx.ellipse(
              width / 2 + rt.x * 0.15,
              height / 2 + rt.y * 0.15,
              erx * rt.k,
              ery * rt.k,
              0,
              0,
              Math.PI * 2
            );
            ctx.stroke();
          }
          ctx.restore();

          // 4B-0. Offscreen Pre-Rendered Background Cluster Nebulae + Per-Planet Home Nebula Anchors (0ms flat drawImage!)
          const nebCanvas = nebulaCanvasRef.current;
          if (nebCanvas && nebCanvas.width > 0 && nebCanvas.height > 0) {
            ctx.save();
            ctx.translate(rt.x, rt.y);
            ctx.scale(rt.k, rt.k);
            ctx.drawImage(nebCanvas, 0, 0, width, height);
            ctx.restore();
          }

          // 4B. World-space faint Delaunay structural wireframe
          if (delaunayRef.current && bodies.length >= 3) {
            ctx.save();
            ctx.translate(rt.x, rt.y);
            ctx.scale(rt.k, rt.k);
            ctx.beginPath();
            delaunayRef.current.render(ctx);
            ctx.strokeStyle = pal.isDark
              ? "rgba(56, 189, 248, 0.032)"
              : "rgba(14, 165, 164, 0.036)";
            ctx.lineWidth = 0.65 / rt.k;
            ctx.stroke();
            ctx.restore();
          }

          // 4C. Curved Bezier Orbital Edges + Traveling Luminous Energy Particles
          for (const e of edges) {
            const s = bodyMap.get(e.sourceId);
            const trg = bodyMap.get(e.targetId);
            if (!s || !trg) continue;

            const p0x = s.x * rt.k + rt.x;
            const p0y = s.y * rt.k + rt.y;
            const p1x = trg.x * rt.k + rt.x;
            const p1y = trg.y * rt.k + rt.y;
            const { cx, cy } = computeQuadraticControl(
              p0x,
              p0y,
              p1x,
              p1y,
              e.curveSign,
              e.curveScale
            );

            const isHierarchy = isHierarchyEdgeType(e.data.edge_type);
            const parentTerritory = s.tier <= trg.tier ? s.territory : trg.territory;
            ctx.save();
            ctx.globalAlpha = e.animAlpha;
            ctx.beginPath();
            ctx.moveTo(p0x, p0y);
            ctx.quadraticCurveTo(cx, cy, p1x, p1y);
            ctx.lineWidth = e.animWidth;
            if (isHierarchy) {
              ctx.setLineDash([]);
              ctx.strokeStyle =
                parentTerritory === "msc"
                  ? pal.isDark
                    ? "#6ee7b7"
                    : "#0d9488"
                  : parentTerritory === "phd"
                    ? pal.isDark
                      ? "#7dd3fc"
                      : "#0284c7"
                    : pal.isDark
                      ? "#cbd5e1"
                      : "#334155";
            } else if (e.isAutonomous) {
              // Autonomous cross-project evidence arc: only animate flowing dash when focused/revealed!
              ctx.setLineDash([6.5, 3, 2, 3]);
              ctx.lineDashOffset = !reducedMotion && e.animAlpha > 0.35 ? -(now * 0.014) : 0;
              ctx.strokeStyle = pal.isDark ? "#22d3ee" : "#0284c7";
            } else {
              ctx.setLineDash([4.5, 4]);
              ctx.strokeStyle = pal.accent;
            }
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.lineDashOffset = 0;

            if (!reducedMotion && e.animAlpha > 0.45) {
              const pAlpha = clamp((e.animAlpha - 0.4) / 0.52, 0, 1);
              for (const offset of [0, 0.5]) {
                const ph = (e.pulsePhase + offset) % 1;
                const pt = quadBezierPoint(p0x, p0y, cx, cy, p1x, p1y, ph);
                const tailPt = quadBezierPoint(
                  p0x,
                  p0y,
                  cx,
                  cy,
                  p1x,
                  p1y,
                  Math.max(0, ph - 0.06)
                );
                ctx.beginPath();
                ctx.moveTo(tailPt.x, tailPt.y);
                ctx.lineTo(pt.x, pt.y);
                ctx.strokeStyle = isHierarchy ? pal.verified : pal.accent;
                ctx.globalAlpha = pAlpha * 0.55;
                ctx.lineWidth = 2.2;
                ctx.lineCap = "round";
                ctx.stroke();

                ctx.beginPath();
                ctx.arc(pt.x, pt.y, 2.4, 0, Math.PI * 2);
                ctx.fillStyle = isHierarchy ? pal.verified : pal.accent;
                ctx.globalAlpha = pAlpha * 0.95;
                ctx.fill();

                // Focused Orbital Arc Spark Shedding (occasional tiny trailing micro-sparks, 380ms fade!)
                if (e.animAlpha > 0.58 && offset === 0 && Math.random() < 0.14) {
                  const driftAng = Math.atan2(pt.y - tailPt.y, pt.x - tailPt.x) + Math.PI + (Math.random() - 0.5) * 1.1;
                  const driftSpd = 12 + Math.random() * 22;
                  emitSpark(
                    pt.x,
                    pt.y,
                    Math.cos(driftAng) * driftSpd,
                    Math.sin(driftAng) * driftSpd,
                    0.38,
                    1.2 + Math.random() * 0.55,
                    Math.random() < 0.45 ? "diamond" : "dot",
                    isHierarchy ? pal.verified : pal.accent
                  );
                }
              }
            }
            ctx.restore();
          }

          // 4C-2. Per-Planet Home Nebula Elastic Return Filaments (when cursor gravity or drag pulls planet > 3px from home!)
          for (const b of bodies) {
            const hx = b.homeX * rt.k + rt.x;
            const hy = b.homeY * rt.k + rt.y;
            const sx = b.x * rt.k + rt.x;
            const sy = b.y * rt.k + rt.y;
            const disp = Math.hypot(sx - hx, sy - hy);
            if (disp <= 3.1) continue;

            const tPal = getTerritoryPalette(b.territory, pal.isDark);
            const filAlpha = clamp((disp - 3.0) / 18, 0.08, 0.72) * b.animAlpha;

            ctx.save();
            // Highlight stationary Home Cradle beacon at (homeX, homeY)
            ctx.globalAlpha = filAlpha * 0.85;
            ctx.strokeStyle = tPal.filament;
            ctx.lineWidth = 1.1;
            ctx.beginPath();
            ctx.arc(hx, hy, Math.max(3.2, b.radius * 0.34 * rt.k), 0, Math.PI * 2);
            ctx.stroke();

            ctx.fillStyle = tPal.filament;
            ctx.beginPath();
            ctx.arc(hx, hy, 2.0, 0, Math.PI * 2);
            ctx.fill();

            // Soft outer glow sheath + crisp dashed elastic return filament (homeX,homeY -> x,y)
            ctx.globalAlpha = filAlpha * 0.24;
            ctx.lineWidth = 2.6;
            ctx.beginPath();
            ctx.moveTo(hx, hy);
            ctx.lineTo(sx, sy);
            ctx.stroke();

            ctx.globalAlpha = filAlpha;
            ctx.lineWidth = 1.15;
            ctx.setLineDash([2.5, 3]);
            ctx.beginPath();
            ctx.moveTo(hx, hy);
            ctx.lineTo(sx, sy);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.restore();
          }

          // 4D. Semantic Geometric Planet Nodes (100% Unified via resolveProjectVisualStatus!)
          for (const b of bodies) {
            const d = b.data;
            const sx = b.x * rt.k + rt.x;
            const sy = b.y * rt.k + rt.y;
            const sr = b.radius * rt.k * b.animScale;

            const vis = resolveProjectVisualStatus({
              status: d.status,
              verify_tier: d.verify_tier,
              is_resurface_candidate: d.is_resurface_candidate,
              kind: d.kind,
            });
            const strokeColor = pal.isDark ? vis.canvasHexDark : vis.canvasHexLight;
            const fillRgba = pal.isDark ? vis.fillRgbaDark : vis.fillRgbaLight;

            ctx.save();
            ctx.globalAlpha = b.animAlpha;

            if (d.is_resurface_candidate) {
              ctx.save();
              ctx.translate(sx, sy);
              ctx.rotate(b.ringAngle * 0.5);
              ctx.beginPath();
              ctx.arc(0, 0, sr + 5.5, 0, Math.PI * 2);
              ctx.setLineDash([2.5, 3]);
              ctx.strokeStyle = pal.orbit;
              ctx.lineWidth = 1.3;
              ctx.stroke();
              ctx.restore();
            }

            // In Wayfinding mode, show tiny subtle orbital pip ticks on planets that carry L3 clues
            if (wfBlend > 0.1 && (d.clues?.length ?? 0) > 0) {
              const count = Math.min(4, d.clues!.length);
              ctx.save();
              ctx.globalAlpha = wfBlend * b.animAlpha * 0.78;
              for (let ci = 0; ci < count; ci += 1) {
                const ang = -Math.PI / 2 + (ci * Math.PI * 2) / count;
                const px = sx + Math.cos(ang) * (sr + 7.5);
                const py = sy + Math.sin(ang) * (sr + 7.5);
                ctx.beginPath();
                ctx.arc(px, py, 2.0, 0, Math.PI * 2);
                ctx.fillStyle = pal.accent;
                ctx.fill();
              }
              ctx.restore();
            }

            if (b.animGlow > 0.04) {
              ctx.save();
              ctx.globalAlpha = b.animGlow * 0.82;
              ctx.beginPath();
              ctx.arc(sx, sy, sr + 6 + (1 - b.animGlow) * 3, 0, Math.PI * 2);
              ctx.strokeStyle = d.is_resurface_candidate ? pal.orbit : pal.accent;
              ctx.lineWidth = 1.4;
              ctx.stroke();
              ctx.restore();
            }

            drawSemanticShape(
              ctx,
              b.shape,
              d.kind,
              sx,
              sy,
              sr,
              strokeColor,
              fillRgba,
              pal.surface,
              pal.orbit,
              1.45 + b.animGlow * 0.7,
              (d.verify_tier ?? 1) < 0.7 && !d.is_resurface_candidate && b.shape !== "umbrella",
              b.ringAngle,
              b.animGlow
            );
            ctx.restore();
          }

          // 4E. Smoothly Interpolated Pill-Backed Node Labels (Zero 1-Frame Snaps!)
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          for (const b of bodies) {
            if (!isProjectNode(b.data) && b.animGlow < 0.18) continue;
            const lx = b.animLabelX;
            const ly = b.animLabelY;
            const smoothLabelAlpha = clamp(b.animAlpha * 0.96, 0.2, 1);
            const labelScale = 1 + b.animGlow * 0.04;

            ctx.save();
            ctx.globalAlpha = smoothLabelAlpha;
            ctx.translate(lx, ly);
            ctx.scale(labelScale, labelScale);

            ctx.font = `${b.animGlow > 0.5 ? 600 : 500} 10.5px Inter, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif`;
            const measuredW = Math.ceil(ctx.measureText(b.labelText).width + 14);
            if (measuredW > b.labelW) b.labelW = measuredW;
            const w = b.labelW;
            const h = b.labelH;

            drawRoundedRect(ctx, -w / 2, -h / 2, w, h, 9.5);
            ctx.fillStyle = pal.isDark
              ? `rgba(15, 22, 34, ${(0.84 + b.animGlow * 0.12).toFixed(3)})`
              : `rgba(255, 255, 255, ${(0.88 + b.animGlow * 0.1).toFixed(3)})`;
            ctx.fill();

            ctx.strokeStyle =
              b.animGlow > 0.35
                ? pal.accent
                : b.data.is_resurface_candidate
                  ? pal.orbit
                  : pal.border;
            ctx.lineWidth = 0.85 + b.animGlow * 0.45;
            ctx.stroke();

            ctx.fillStyle =
              b.animGlow > 0.45
                ? pal.ink
                : b.data.is_resurface_candidate
                  ? pal.isDark
                    ? "#fbbf24"
                    : "#b45309"
                  : pal.inkSecondary;
            ctx.fillText(b.labelText, 0, 0.5);
            ctx.restore();
          }

          // 4F. Non-Linear Blooming + Smooth Zero-Flip Edge Keyword Pills (Interactive Locked L2 Badges in Wayfinding!)
          for (const item of activePills) {
            const e = item.edge;
            const p = e.pillProgress;
            const opacity = e.pillEntering ? easeOutCubic(p) : smoothstep(p);
            if (opacity < 0.01) continue;

            const isHighlightedWfEdge = activeWfEdge?.id === e.id;
            const clueCount = e.data.clues?.length ?? 0;
            const scale =
              (e.pillEntering
                ? 0.84 + 0.16 * easeOutBack(p)
                : 0.88 + 0.12 * smoothstep(p)) * (isHighlightedWfEdge ? 1.07 : 1);
            const isHierarchy = isHierarchyEdgeType(e.data.edge_type);
            const px = e.pillX;
            const py = e.pillY;

            const tetherDist = Math.hypot(px - e.anchorCurveX, py - e.anchorCurveY);
            if (tetherDist > 14) {
              ctx.save();
              ctx.globalAlpha = opacity * 0.45;
              ctx.beginPath();
              ctx.moveTo(e.anchorCurveX, e.anchorCurveY);
              ctx.lineTo(px, py);
              ctx.strokeStyle = isHierarchy ? pal.inkSecondary : pal.accent;
              ctx.lineWidth = 0.9;
              ctx.setLineDash([2.5, 2.5]);
              ctx.stroke();
              ctx.setLineDash([]);

              ctx.globalAlpha = opacity * 0.88;
              ctx.beginPath();
              ctx.arc(e.anchorCurveX, e.anchorCurveY, 2.3, 0, Math.PI * 2);
              ctx.fillStyle = isHierarchy ? pal.verified : pal.accent;
              ctx.fill();
              ctx.restore();
            }

            ctx.save();
            ctx.globalAlpha = opacity;
            ctx.translate(px, py);
            ctx.scale(scale, scale);

            ctx.font = `600 10px Inter, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif`;
            const displayLabel =
              wfBlend > 0.35 && clueCount > 0 ? `${e.keyword} · ${clueCount}` : e.keyword;
            const measuredPillW = Math.ceil(ctx.measureText(displayLabel).width + 18);
            if (measuredPillW > e.pillW) e.pillW = measuredPillW;
            const w = e.pillW;
            const h = e.pillH;
            drawRoundedRect(ctx, -w / 2, -h / 2, w, h, 10.5);

            ctx.fillStyle = isHighlightedWfEdge
              ? pal.isDark
                ? "#0E2936"
                : "#ECFEFF"
              : pal.isDark
                ? "rgba(15, 23, 34, 0.96)"
                : "rgba(255, 255, 255, 0.97)";
            ctx.fill();
            ctx.strokeStyle = isHighlightedWfEdge
              ? pal.accent
              : isHierarchy
                ? pal.verified
                : pal.accent;
            ctx.lineWidth = isHighlightedWfEdge ? 1.65 : wfBlend > 0.4 ? 1.3 : 1.15;
            ctx.stroke();

            ctx.beginPath();
            ctx.arc(-w / 2 + 7, 0, isHighlightedWfEdge ? 2.4 : 2, 0, Math.PI * 2);
            ctx.fillStyle = isHierarchy ? pal.verified : pal.accent;
            ctx.fill();

            ctx.fillStyle = pal.ink;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(displayLabel, 3.5, 0.5);
            ctx.restore();
          }

          // 4G. Dynamic Event Micro-Sparks (Fixed 90-Slot Ring Buffer — Zero GC Churn!)
          if (!reducedMotion) {
            const sparks = sparksRef.current;
            const sparkDamp = Math.exp(-dt * 4.4);
            ctx.save();
            for (let i = 0; i < MAX_SPARKS; i += 1) {
              const sp = sparks[i];
              if (!sp.active) continue;
              sp.age += dt;
              if (sp.age >= sp.life) {
                sp.active = false;
                continue;
              }
              sp.vx *= sparkDamp;
              sp.vy *= sparkDamp;
              sp.x += sp.vx * dt;
              sp.y += sp.vy * dt;
              sp.rot += sp.vRot * dt;

              const t = sp.age / sp.life;
              const fade = (1 - t) * (1 - t) * (1 - t); // smooth cubic decay
              const sz = sp.size * (0.45 + 0.55 * (1 - t));

              ctx.globalAlpha = clamp(fade * 0.92, 0, 1);
              ctx.fillStyle = sp.color;
              if (sp.shape === "diamond") {
                ctx.save();
                ctx.translate(sp.x, sp.y);
                ctx.rotate(sp.rot);
                ctx.beginPath();
                ctx.moveTo(0, -sz);
                ctx.lineTo(sz * 0.72, 0);
                ctx.lineTo(0, sz);
                ctx.lineTo(-sz * 0.72, 0);
                ctx.closePath();
                ctx.fill();
                ctx.restore();
              } else {
                ctx.beginPath();
                ctx.arc(sp.x, sp.y, sz * 0.62, 0, Math.PI * 2);
                ctx.fill();
              }
            }
            ctx.restore();
          }

          ctx.restore();
        }
      }

      // Idle RAF Throttling: drop to near-0% GPU/CPU when constellation is calm & pointer is idle!
      let maxVel = 0;
      for (let i = 0; i < bodies.length; i += 1) {
        const sp = Math.hypot(bodies[i].vx, bodies[i].vy);
        if (sp > maxVel) maxVel = sp;
      }
      let anySpark = false;
      const sparkBuf = sparksRef.current;
      for (let i = 0; i < MAX_SPARKS; i += 1) {
        if (sparkBuf[i].active) {
          anySpark = true;
          break;
        }
      }
      const cameraMoving =
        Math.abs(tt.x - rt.x) > 0.25 ||
        Math.abs(tt.y - rt.y) > 0.25 ||
        Math.abs(tt.k - rt.k) > 0.0015 ||
        Math.hypot(panVelocityRef.current.vx, panVelocityRef.current.vy) > 2.5;
      const wfBlending = Math.abs(wfTargetBlend - wfBlend) > 0.008;
      let pillsTransitioning = false;
      for (let i = 0; i < edges.length; i += 1) {
        const e = edges[i];
        if (
          (e.pillEntering && e.pillProgress < 0.99) ||
          (!e.pillEntering && e.pillProgress > 0.01) ||
          Math.hypot(e.pillVx, e.pillVy) > 0.65
        ) {
          pillsTransitioning = true;
          break;
        }
      }
      const pointerMoving = ptr.inside && ptr.speed > 1.2;
      const wellDecaying = !ptr.inside && ptr.wellStrength > 0.015;

      // True 0-FPS Idle Park: once activeUntilMs expires (orbitPhase frozen -> restX/restY stationary),
      // maxVel decays below 0.45 in <0.4s and RAF 100% halts (0 FPS, 0% CPU/GPU) until next interaction!
      const isActivelyAnimating =
        dragRef.current.mode !== "none" ||
        pointerMoving ||
        wellDecaying ||
        wfBlending ||
        pillsTransitioning ||
        cameraMoving ||
        anySpark ||
        maxVel > 0.45 ||
        now <= activeUntilMsRef.current;

      if (isActivelyAnimating) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        ptr.speed = 0;
        rafId = 0;
      }
    };

    const startLoop = () => {
      if (!rafId && !document.hidden && isActiveRef.current) {
        lastTime = performance.now();
        rafId = window.requestAnimationFrame(tick);
      }
    };
    wakeLoopRef.current = startLoop;

    const onVisibility = () => {
      if (document.hidden) {
        if (rafId) {
          window.cancelAnimationFrame(rafId);
          rafId = 0;
        }
      } else {
        markInteraction();
      }
    };

    startLoop();
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      wakeLoopRef.current = null;
      if (rafId) window.cancelAnimationFrame(rafId);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [markInteraction]);

  const toWorld = useCallback((clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return { sx: 0, sy: 0, wx: 0, wy: 0 };
    const rect = canvas.getBoundingClientRect();
    const sx = clientX - rect.left;
    const sy = clientY - rect.top;
    const rt = renderTransformRef.current;
    const safeK = Number.isFinite(rt.k) && rt.k > 0 ? rt.k : 1;
    return { sx, sy, wx: (sx - rt.x) / safeK, wy: (sy - rt.y) / safeK };
  }, []);

  const hitTestEdgePill = useCallback((sx: number, sy: number): BodyEdge | null => {
    if (!wayfindingActiveRef.current) return null;
    for (let i = edgesRef.current.length - 1; i >= 0; i -= 1) {
      const e = edgesRef.current[i];
      if (e.pillProgress < 0.25) continue;
      if (
        Math.abs(sx - e.pillX) <= e.pillW / 2 + 7 &&
        Math.abs(sy - e.pillY) <= e.pillH / 2 + 7
      ) {
        return e;
      }
    }
    return null;
  }, []);

  const hitTestNode = useCallback(
    (clientX: number, clientY: number): BodyNode | null => {
      const bodies = bodiesRef.current;
      if (bodies.length === 0) return null;
      const { wx, wy } = toWorld(clientX, clientY);
      const safeK =
        Number.isFinite(renderTransformRef.current.k) && renderTransformRef.current.k > 0
          ? renderTransformRef.current.k
          : 1;
      const hitPad = 15 / safeK;
      const del = delaunayRef.current;
      if (del) {
        const idx = del.find(wx, wy);
        if (idx >= 0 && idx < bodies.length) {
          const cand = bodies[idx];
          if (Math.hypot(cand.x - wx, cand.y - wy) <= cand.radius + hitPad) {
            return cand;
          }
        }
      }
      let best: BodyNode | null = null;
      let bestDist = Infinity;
      for (const b of bodies) {
        const d = Math.hypot(b.x - wx, b.y - wy);
        if (d <= b.radius + hitPad && d < bestDist) {
          best = b;
          bestDist = d;
        }
      }
      return best;
    },
    [toWorld]
  );

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const { sx, sy, wx, wy } = toWorld(e.clientX, e.clientY);
    if (
      !pointerRef.current.inside ||
      Math.abs(sx - pointerRef.current.rawX) > 0.25 ||
      Math.abs(sy - pointerRef.current.rawY) > 0.25
    ) {
      markInteraction();
    }
    pointerRef.current.inside = true;
    pointerRef.current.rawX = sx;
    pointerRef.current.rawY = sy;

    if (dragRef.current.mode === "node" && dragRef.current.nodeId) {
      const dx = e.clientX - dragRef.current.startX;
      const dy = e.clientY - dragRef.current.startY;
      if (Math.hypot(dx, dy) > 6) dragRef.current.moved = true;
      const b = bodyMapRef.current.get(dragRef.current.nodeId);
      if (b && dragRef.current.moved) {
        b.x = wx;
        b.y = wy;
      }
      return;
    }

    if (dragRef.current.mode === "pan") {
      const now = performance.now();
      const dx = e.clientX - dragRef.current.startX;
      const dy = e.clientY - dragRef.current.startY;
      if (Math.hypot(dx, dy) > 5) dragRef.current.moved = true;

      const stepDt = Math.max(0.008, (now - dragRef.current.lastTs) / 1000);
      panVelocityRef.current = {
        vx: clamp((e.clientX - dragRef.current.lastX) / stepDt, -900, 900),
        vy: clamp((e.clientY - dragRef.current.lastY) / stepDt, -900, 900),
      };
      dragRef.current.lastX = e.clientX;
      dragRef.current.lastY = e.clientY;
      dragRef.current.lastTs = now;

      targetTransformRef.current = {
        ...targetTransformRef.current,
        x: dragRef.current.originX + dx,
        y: dragRef.current.originY + dy,
      };
      return;
    }

    // Wayfinding Mode: test locked Edge Keyword Pills FIRST, then Planets!
    if (wayfindingActiveRef.current) {
      const hitEdge = hitTestEdgePill(sx, sy);
      if (hitEdge) {
        setPointerOverCanvasTarget(true);
        setWayfindingFocus({
          kind: "edge",
          id: hitEdge.id,
          x: hitEdge.pillX,
          y: hitEdge.pillY,
        });
        return;
      }

      const hitNode = hitTestNode(e.clientX, e.clientY);
      if (hitNode) {
        const rt = renderTransformRef.current;
        setPointerOverCanvasTarget(true);
        setHoverDebounced(hitNode.id);
        setWayfindingFocus({
          kind: "node",
          id: hitNode.id,
          x: hitNode.x * rt.k + rt.x,
          y: hitNode.y * rt.k + rt.y,
        });
        return;
      }

      setPointerOverCanvasTarget(false);
      // Generous pointer-to-menu bridge corridor: keep Side Inspect Menu alive while gliding toward it
      const curWf = wayfindingTargetRef.current;
      if (curWf) {
        const dockRight = curWf.x < sizeRef.current.width * 0.5;
        const dxToMenu = dockRight ? sx - curWf.x : curWf.x - sx;
        const inBridgeCorridor = dxToMenu >= -24 && dxToMenu <= 48 && Math.abs(sy - curWf.y) <= 52;
        if (inBridgeCorridor || Math.hypot(sx - curWf.x, sy - curWf.y) <= 44) {
          return;
        }
      }
      if (!overlayHoveredRef.current) {
        setWayfindingFocus(null);
      }
      return;
    }

    // Normal Mode
    const hit = hitTestNode(e.clientX, e.clientY);
    setPointerOverCanvasTarget(Boolean(hit));
    setHoverDebounced(hit?.id ?? null);
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    markInteraction();
    panVelocityRef.current = { vx: 0, vy: 0 };
    const { sx, sy } = toWorld(e.clientX, e.clientY);

    if (wayfindingActiveRef.current) {
      const hitEdge = hitTestEdgePill(sx, sy);
      if (hitEdge) {
        setWayfindingFocus({
          kind: "edge",
          id: hitEdge.id,
          x: hitEdge.pillX,
          y: hitEdge.pillY,
        });
        return;
      }
    }

    const hit = hitTestNode(e.clientX, e.clientY);
    const now = performance.now();
    if (hit) {
      dragRef.current = {
        mode: "node",
        nodeId: hit.id,
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        lastTs: now,
        originX: hit.x,
        originY: hit.y,
        moved: false,
      };
      setHoverDebounced(hit.id);
    } else {
      dragRef.current = {
        mode: "pan",
        nodeId: null,
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        lastTs: now,
        originX: targetTransformRef.current.x,
        originY: targetTransformRef.current.y,
        moved: false,
      };
    }
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Ignore InvalidStateError on cancelled/synthetic pointers
    }
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const { mode, nodeId, moved } = dragRef.current;
    dragRef.current.mode = "none";
    dragRef.current.nodeId = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore
    }
    if (mode === "node" && nodeId) {
      const b = bodyMapRef.current.get(nodeId);
      if (b) {
        if (moved) {
          // Persist user drag-repositioned memorable landmark to localStorage & update offscreen Home Nebula!
          const { width, height } = sizeRef.current;
          b.homeX = clamp(b.x, 28, width - 28);
          b.homeY = clamp(b.y, 28, height - 28);
          b.x = b.homeX;
          b.y = b.homeY;
          if (isProjectNode(b.data)) {
            saveCustomHome(b.id, b.homeX / Math.max(1, width), b.homeY / Math.max(1, height));
          }
          solveNodeLabelOffsets(bodiesRef.current, width, height);
          syncHierarchyEdgeCurvature();
          rebuildNebulaLayer();
          emitPlanetBurst(b, 12);
          markInteraction();
        } else {
          // Crisp planet click burst -> unfold lateral project structure directly from planet position!
          emitPlanetBurst(b, 14);
          if (isConversationNode(b.data)) {
            if (onSelectSession) {
              onSelectSession(b.data.id);
            } else {
              const hostPid = resolveTargetProjectId(b.data, projectIdSetRef.current);
              if (hostPid) onSelectProject(hostPid);
            }
          } else {
            const targetPid = resolveTargetProjectId(b.data, projectIdSetRef.current);
            if (targetPid) {
              const canvasEl = canvasRef.current;
              const rt = renderTransformRef.current;
              if (canvasEl && !wayfindingActiveRef.current) {
                const cRect = canvasEl.getBoundingClientRect();
                const sx = cRect.left + (b.x * rt.k + rt.x);
                const sy = cRect.top + (b.y * rt.k + rt.y);
                const sr = Math.max(18, b.radius * rt.k);
                summonProjectSpotlightLateral({
                  projectId: targetPid,
                  anchorElOrRect: {
                    left: sx - sr,
                    right: sx + sr,
                    top: sy - sr,
                    bottom: sy + sr,
                    width: sr * 2,
                    height: sr * 2,
                  },
                  fallbackTitle: b.data.label,
                  clientX: sx,
                  clientY: sy,
                });
              } else {
                onSelectProject(targetPid);
              }
            }
          }
        }
      }
    }
  };

  const zoomBy = (factor: number) => {
    markInteraction();
    panVelocityRef.current = { vx: 0, vy: 0 };
    const mx = size.width / 2;
    const my = size.height / 2;
    const prev = targetTransformRef.current;
    const nextK = clamp(prev.k * factor, 0.5, 2.5);
    const ratio = nextK / prev.k;
    targetTransformRef.current = {
      k: nextK,
      x: mx - (mx - prev.x) * ratio,
      y: my - (my - prev.y) * ratio,
    };
  };

  const syncHierarchyEdgeCurvature = () => {
    const bMap = bodyMapRef.current;
    for (const edge of edgesRef.current) {
      if (!isHierarchyEdgeType(edge.data.edge_type)) continue;
      const srcB = bMap.get(edge.sourceId);
      const tgtB = bMap.get(edge.targetId);
      if (!srcB || !tgtB) continue;
      const parentB = srcB.tier <= tgtB.tier ? srcB : tgtB;
      const childB = parentB === srcB ? tgtB : srcB;
      const dx = childB.homeX - parentB.homeX;
      if (Math.abs(dx) < 14) {
        edge.curveScale = 0.16;
        edge.curveSign = 1;
      } else {
        const dirFlip = parentB.id === edge.sourceId ? 1 : -1;
        edge.curveSign = (dx < 0 ? 1 : -1) * dirFlip;
        edge.curveScale = 0.56;
      }
    }
  };

  const resetView = () => {
    clearCustomHomes();
    const { width, height } = sizeRef.current;
    for (const b of bodiesRef.current) {
      b.homeX = b.canonicalHomeX;
      b.homeY = b.canonicalHomeY;
    }
    solveNodeLabelOffsets(bodiesRef.current, width, height);
    syncHierarchyEdgeCurvature();
    rebuildNebulaLayer();
    panVelocityRef.current = { vx: 0, vy: 0 };
    targetTransformRef.current = { x: 0, y: 0, k: 1 };
    markInteraction();
  };

  const handleClueClick = useCallback(
    (clue: GraphClue) => {
      if (onOpenClue) {
        onOpenClue(clue);
        return;
      }
      if (clue.kind === "anchor" && onSelectSession && (clue.session_id || clue.entity_id)) {
        onSelectSession(clue.session_id || clue.entity_id, clue.step_index ?? null);
        return;
      }
      if (clue.project_id && projectIdSetRef.current.has(clue.project_id)) {
        onSelectProject(clue.project_id);
      }
    },
    [onOpenClue, onSelectProject, onSelectSession]
  );

  // Normal-mode Focus Inspector Card data
  const focusInspector = useMemo(() => {
    if (wayfindingActive) return null;
    const fid = hoveredId ?? selectedNodeId;
    if (!fid) return null;
    const node = filteredData.nodes.find((n) => n.id === fid);
    if (!node) return null;

    const geo = getProjectGeometry({
      id: node.id,
      name: node.label,
      isUmbrella: isProjectNode(node) && (filteredData.childCountMap.get(node.id) ?? 0) > 0,
      tags: node.tags,
    });

    const nodeLookup = new Map(filteredData.nodes.map((n) => [n.id, n]));
            const connections = filteredData.edges
      .filter((e) => e.source === fid || e.target === fid)
      .map((e) => {
        const otherId = e.source === fid ? e.target : e.source;
        const other = nodeLookup.get(otherId);
        const rawLbl = (e.label || "").trim();
        const mechLabel =
          !rawLbl || rawLbl.toLowerCase() === "umbrella" || rawLbl.toLowerCase() === "parent_child"
            ? EDGE_TYPE_LABELS[e.edge_type] || `子${unitNoun}`
            : rawLbl;
        return {
          id: e.id,
          otherLabel: other?.short_label || other?.label || otherId,
          mechanism: mechLabel,
          isHierarchy: isHierarchyEdgeType(e.edge_type),
        };
      });

    return { node, geo, connections };
  }, [wayfindingActive, hoveredId, selectedNodeId, filteredData]);

  // Game-Style Unclamped Portal Side Inspect Menu for Planet OR Edge Pill in Ctrl Wayfinding Mode (#53 & R3 #3)
  const sideInspectMenu = useMemo(() => {
    if (!wayfindingActive || !wayfindingTarget) return null;

    const menuW = 336;
    const gap = 30; // +14px extra horizontal clearance so it never clips planet labels
    const dockRight = wayfindingTarget.x < size.width * 0.5;
    const anchorX = wayfindingTarget.x;
    const anchorY = wayfindingTarget.y;

    const rect = containerRef.current?.getBoundingClientRect();
    const originX = rect?.left ?? 0;
    const originY = rect?.top ?? 0;
    const vw = typeof window !== "undefined" ? window.innerWidth : size.width;
    const vh = typeof window !== "undefined" ? window.innerHeight : size.height;
    const maxPortalH = Math.min(440, Math.max(240, vh - 84));

    const nodeLookup = new Map(filteredData.nodes.map((n) => [n.id, n]));

    if (wayfindingTarget.kind === "node") {
      const node = nodeLookup.get(wayfindingTarget.id);
      if (!node) return null;
      const isProject = isProjectNode(node);
      const isConversation = isConversationNode(node);
      const targetProjectId = resolveTargetProjectId(node, filteredData.projectIdSet);
      const children = isProject
        ? (filteredData.childNodesByParent.get(node.id) ?? []).slice(0, 5)
        : [];
      const clues = (node.clues ?? []).slice(0, 4);
      const geo = getProjectGeometry({
        id: node.id,
        name: node.label,
        isUmbrella: isProject && children.length > 0,
        tags: node.tags,
      });

      const estH = clamp(
        118 +
          (children.length > 0 ? 26 + children.length * 32 : 0) +
          (clues.length > 0 ? 26 + clues.length * 46 : 0),
        140,
        maxPortalH
      );
      const left = dockRight
        ? clamp(anchorX + gap + 12, 12, size.width - menuW - 12)
        : clamp(anchorX - gap - 12 - menuW, 12, size.width - menuW - 12);
      const top = clamp(anchorY - estH * 0.36, 36, Math.max(36, size.height - estH - 12));

      const screenLeft = clamp(originX + left, 12, Math.max(12, vw - menuW - 12));
      // Keep Portal Side Inspect Menu strictly below the Constellation header & Wayfinding Exit HUD pill!
      const safeMinTop = Math.max(12, originY + 56);
      const screenTop = clamp(
        originY + anchorY - estH * 0.38,
        safeMinTop,
        Math.max(safeMinTop, vh - Math.min(estH, vh - safeMinTop - 16) - 16)
      );
      const safeMaxPortalH = Math.max(160, Math.min(maxPortalH, vh - screenTop - 16));

      return {
        kind: "node" as const,
        node,
        isProject,
        isConversation,
        targetProjectId,
        geo,
        children,
        clues,
        anchorX,
        anchorY,
        left,
        top,
        screenLeft,
        screenTop,
        maxPortalH: safeMaxPortalH,
        menuW,
        estH,
        dockRight,
      };
    }

    const edge = filteredData.edges.find((e) => e.id === wayfindingTarget.id);
    if (!edge) return null;
    const bundledRelations = filteredData.edgeBundlesById.get(edge.id) ?? [edge];
    const sourceNode = nodeLookup.get(edge.source) ?? null;
    const targetNode = nodeLookup.get(edge.target) ?? null;
    const sourceProjectId = resolveTargetProjectId(sourceNode, filteredData.projectIdSet);
    const targetProjectId = resolveTargetProjectId(targetNode, filteredData.projectIdSet);
    const fallbackProjectId = sourceProjectId ?? targetProjectId;
    const fallbackProjectName = isProjectNode(sourceNode)
      ? sourceNode.label
      : isProjectNode(targetNode)
        ? targetNode.label
        : null;

    // Collect deduplicated clickable clues + structured edge_evidence across ALL bundled directional relations!
    const mergedClues: GraphClue[] = [];
    const seenClue = new Set<string>();
    for (const rel of bundledRelations) {
      if (rel.evidence && rel.evidence.length > 0) {
        for (const ev of rel.evidence) {
          const cid = `ev-${ev.id ?? `${ev.source_kind}-${ev.source_id}`}`;
          if (seenClue.has(cid)) continue;
          seenClue.add(cid);
          const kind: GraphClueKind =
            ev.source_kind === "slide" || ev.source_kind === "ppt_slide"
              ? "slide"
              : ev.source_kind === "media"
                ? "media"
                : ev.source_kind === "conversation" || ev.source_kind === "anchor"
                  ? "anchor"
                  : "doc";
          mergedClues.push({
            id: cid,
            kind,
            label: ev.title || ev.detail || ev.source_id,
            subtitle:
              ev.human_summary ||
              (ev.detail && ev.title && ev.detail !== ev.title ? ev.detail : undefined),
            entity_id: ev.source_id,
            file_id: ev.file_id ?? (kind === "doc" ? ev.source_id : null),
            media_id: ev.media_id ?? (kind === "media" ? ev.source_id : null),
            session_id: ev.session_id ?? (kind === "anchor" ? ev.source_id : null),
            step_index: ev.step_index ?? null,
            project_id:
              ev.project_id ??
              (filteredData.projectIdSet.has(rel.source)
                ? rel.source
                : filteredData.projectIdSet.has(rel.target)
                  ? rel.target
                  : null),
            evidence_tier: ev.evidence_tier,
            thumb_url: ev.thumb_url ?? null,
            abs_path: ev.abs_path ?? null,
            rel_path: ev.rel_path ?? null,
            ext: ev.ext ?? null,
            human_summary: ev.human_summary ?? null,
            deliverable_role: ev.deliverable_role ?? null,
            role_badge: ev.role_badge ?? null,
          });
        }
      }
      if (rel.clues && rel.clues.length > 0) {
        for (const c of rel.clues) {
          if (seenClue.has(c.id)) continue;
          seenClue.add(c.id);
          mergedClues.push({
            ...c,
            evidence_tier:
              c.evidence_tier ??
              rel.evidence_tier ??
              (rel.origin === "inferred_evidence" ? "inferred_evidence" : "seed_prior"),
          });
        }
      }
    }
    const clues = mergedClues.slice(0, 6);
    const rawLbl = (edge.label || "").trim();
    const edgeTitle =
      !rawLbl || rawLbl.toLowerCase() === "umbrella" || rawLbl.toLowerCase() === "parent_child"
        ? EDGE_TYPE_LABELS[edge.edge_type] || `子${unitNoun}`
        : rawLbl;

    const estH = clamp(
      128 + bundledRelations.length * 26 + (clues.length > 0 ? clues.length * 46 : 36),
      155,
      maxPortalH
    );
    const left = dockRight
      ? clamp(anchorX + gap + 10, 12, size.width - menuW - 12)
      : clamp(anchorX - gap - 10 - menuW, 12, size.width - menuW - 12);
    const top = clamp(anchorY - estH * 0.4, 36, Math.max(36, size.height - estH - 12));

    const screenLeft = clamp(originX + left, 12, Math.max(12, vw - menuW - 12));
    const safeMinTop = Math.max(12, originY + 56);
    const screenTop = clamp(
      originY + anchorY - estH * 0.42,
      safeMinTop,
      Math.max(safeMinTop, vh - Math.min(estH, vh - safeMinTop - 16) - 16)
    );
    const safeMaxPortalH = Math.max(160, Math.min(maxPortalH, vh - screenTop - 16));

    return {
      kind: "edge" as const,
      edge,
      bundledRelations,
      nodeLookup,
      edgeTitle,
      sourceNode,
      targetNode,
      sourceProjectId,
      targetProjectId,
      fallbackProjectId,
      fallbackProjectName,
      clues,
      anchorX,
      anchorY,
      left,
      top,
      screenLeft,
      screenTop,
      maxPortalH: safeMaxPortalH,
      menuW,
      estH,
      dockRight,
    };
  }, [wayfindingActive, wayfindingTarget, filteredData, size]);

  return (
    <section
      data-atlas-constellation="true"
      className={`atlas-elevated-panel rounded-[var(--atlas-radius-lg)] overflow-hidden transition-shadow duration-200 ${
        wayfindingActive
          ? "ring-1 ring-[var(--atlas-accent)]"
          : ""
      }`}
    >
      {/* Constellation Header Strip + Filter Chips + Vector Controls + ? Help */}
      <div className="px-4 py-2 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/55">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold tracking-tight text-[var(--atlas-ink)]">
              {isResearchScope ? "课题关系" : "项目关系"}
            </span>
            <span className="text-[11px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
              {filteredData.projectCount} {unitNoun} · {filteredData.edges.length} 关联
            </span>
            {workspaceGroups?.mode === "grouped" &&
              workspaceGroups.groups.length > 0 &&
              onGroupChange && (
                <div
                  role="tablist"
                  aria-label="工作区分组切换"
                  className="inline-flex flex-wrap items-center gap-0.5 rounded-full p-0.5 bg-[var(--atlas-surface)] border border-[var(--atlas-border)]"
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
                        className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] transition-colors ${
                          active
                            ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold shadow-2xs"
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
                    className={`px-2 py-0.5 rounded-full text-[11px] transition-colors ${
                      activeGroupId === "all"
                        ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold shadow-2xs"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    全部
                  </button>
                </div>
              )}
            <div className="flex items-center gap-1 ml-1">
              {FILTER_OPTIONS.map((opt) => {
                const active = filterMode === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => onFilterModeChange(opt.id)}
                    className={`relative px-2.5 py-0.5 rounded-full text-[11px] transition-colors ${
                      active
                        ? "text-[var(--atlas-ink)] font-medium"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    {active && (
                      <motion.span
                        layoutId="constellation-filter-pill"
                        transition={{ type: "spring", stiffness: 420, damping: 30 }}
                        className="absolute inset-0 rounded-full bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)]"
                      />
                    )}
                    <span className="relative z-10">{opt.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex items-center gap-1">
            <IconActionBtn
              tone="accent"
              active={wayfindingActive}
              icon={<Compass className={`w-3.5 h-3.5 ${wayfindingActive ? "animate-pulse" : ""}`} />}
              label={wayfindingActive ? "退出关联线索" : "查看关联线索"}
              onClick={() => setWayfindingLatched((v) => !v)}
            />

            <span className="h-4 w-px bg-[var(--atlas-border-strong)] mx-0.5" />

            <IconActionBtn
              icon={<ZoomIn className="w-3.5 h-3.5" />}
              label="放大"
              onClick={() => zoomBy(1.24)}
            />
            <IconActionBtn
              icon={<ZoomOut className="w-3.5 h-3.5" />}
              label="缩小"
              onClick={() => zoomBy(0.8)}
            />
            <IconActionBtn
              icon={<RotateCcw className="w-3.5 h-3.5" />}
              label="重置默认布局与视角"
              onClick={resetView}
            />
            <IconActionBtn
              icon={
                expanded ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />
              }
              label={expanded ? "收起画布高度" : "展开画布高度"}
              onClick={() => setExpanded((v) => !v)}
            />

            <UsageHelpPopover
              items={[
                "背景色块提示所属大项目与每个图标原本的位置",
                "拖拽项目图标可自定义常驻位置 · 点击重置恢复默认布局",
                "点击罗盘图标锁定并查看关联线索，也可长按控制键临时呼出",
                "滚轮缩放画布 · 拖拽空白平移 · 点击项目图标展开内部结构",
              ]}
            />
          </div>
        </div>
      </div>

      {/* Astrophysical Canvas Stage + Game-Style Pointer/Planet Side Inspect Menu */}
      <div
        ref={containerRef}
        className={`relative w-full transition-[height] duration-300 select-none ${
          expanded ? "h-[540px]" : "h-[340px]"
        }`}
      >
        <canvas
          ref={canvasRef}
          onPointerMove={handlePointerMove}
          onPointerDown={handlePointerDown}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onPointerLeave={() => {
            pointerRef.current.inside = false;
            pointerRef.current.speed = 0;
            markInteraction();
            setPointerOverCanvasTarget(false);
            if (dragRef.current.mode === "none" && !wayfindingActiveRef.current) {
              setHoverDebounced(null);
            }
          }}
          className={`w-full h-full block ${
            pointerOverCanvasTarget
              ? "cursor-pointer"
              : wayfindingActive
                ? "cursor-crosshair"
                : "cursor-grab active:cursor-grabbing"
          }`}
        />

        {loading && filteredData.nodes.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center bg-[var(--atlas-surface)]/75 text-xs text-[var(--atlas-ink-muted)]">
            正在加载{unitNoun}关系图…
          </div>
        )}

        {/* Quiet Latched Wayfinding Exit Pill (Zero tutorial prose!) */}
        <AnimatePresence>
          {wayfindingLatched && (
            <motion.div
              initial={{ opacity: 0, y: -8, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -6, scale: 0.96 }}
              transition={{ type: "spring", stiffness: 420, damping: 30 }}
              className="pointer-events-auto absolute top-2.5 right-3 z-[70]"
            >
              <IconActionBtn
                size="xs"
                tone="accent"
                active
                icon={<X className="w-3.5 h-3.5" />}
                label="退出线索锁定"
                onClick={() => setWayfindingLatched(false)}
                className="!rounded-full"
              />
            </motion.div>
          )}
        </AnimatePresence>

        {/* Game-Style Neatly-Aligned Pointer/Planet Side Inspect Menu (Citizen Sleeper / Outer Wilds / FTL) */}
        <AnimatePresence>
          {sideInspectMenu && (
            <div
              key={`wf-side-${sideInspectMenu.kind}-${sideInspectMenu.kind === "node" ? sideInspectMenu.node.id : sideInspectMenu.edge.id}`}
              className="pointer-events-none absolute inset-0 z-30"
            >
              {/* Crisp 2px Geometric Leader Bracket connecting anchor dot -> Side Inspect Menu */}
              <svg
                width={size.width}
                height={size.height}
                className="pointer-events-none absolute inset-0"
                aria-hidden="true"
              >
                {(() => {
                  const ax = sideInspectMenu.anchorX;
                  const ay = sideInspectMenu.anchorY;
                  const menuEdgeX = sideInspectMenu.dockRight
                    ? sideInspectMenu.left
                    : sideInspectMenu.left + sideInspectMenu.menuW;
                  const menuTargetY = clamp(
                    ay,
                    sideInspectMenu.top + 18,
                    sideInspectMenu.top + sideInspectMenu.estH - 18
                  );
                  const elbowX = (ax + menuEdgeX) / 2;
                  const pathD = `M ${ax.toFixed(1)} ${ay.toFixed(1)} L ${elbowX.toFixed(1)} ${ay.toFixed(1)} L ${elbowX.toFixed(1)} ${menuTargetY.toFixed(1)} L ${menuEdgeX.toFixed(1)} ${menuTargetY.toFixed(1)}`;
                  return (
                    <g>
                      <motion.path
                        d={pathD}
                        fill="none"
                        stroke="var(--atlas-accent)"
                        strokeWidth="1.8"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        initial={{ pathLength: 0, opacity: 0.25 }}
                        animate={{ pathLength: 1, opacity: 0.92 }}
                        exit={{ opacity: 0 }}
                        transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
                      />
                      <circle
                        cx={ax}
                        cy={ay}
                        r="3.2"
                        fill="var(--atlas-accent)"
                        stroke="var(--atlas-surface)"
                        strokeWidth="1.4"
                      />
                    </g>
                  );
                })()}
              </svg>

              {/* Invisible 16px Horizontal Hover Corridor Bridge between Planet/Pill and Side Menu */}
              <div
                onMouseEnter={() => {
                  overlayHoveredRef.current = true;
                  if (wayfindingLeaveTimerRef.current !== null) {
                    window.clearTimeout(wayfindingLeaveTimerRef.current);
                    wayfindingLeaveTimerRef.current = null;
                  }
                }}
                onMouseLeave={() => {
                  overlayHoveredRef.current = false;
                  scheduleWayfindingClear();
                }}
                style={{
                  left: `${
                    sideInspectMenu.dockRight
                      ? Math.max(0, sideInspectMenu.anchorX - 8)
                      : sideInspectMenu.left + sideInspectMenu.menuW - 4
                  }px`,
                  top: `${Math.max(36, Math.min(sideInspectMenu.top, sideInspectMenu.anchorY - 24))}px`,
                  width: `${
                    Math.max(
                      24,
                      Math.abs(
                        (sideInspectMenu.dockRight
                          ? sideInspectMenu.left
                          : sideInspectMenu.left + sideInspectMenu.menuW) -
                          sideInspectMenu.anchorX
                      ) + 16
                    )
                  }px`,
                  height: `${Math.max(56, sideInspectMenu.estH)}px`,
                }}
                className="pointer-events-auto absolute"
              />

              {/* Unclamped Portal Frameless Side Inspect Menu Card (Never Clipped by 340px Card Bounds!) */}
              {typeof document !== "undefined" &&
                createPortal(
                  <motion.div
                    onMouseEnter={() => {
                      overlayHoveredRef.current = true;
                      if (wayfindingLeaveTimerRef.current !== null) {
                        window.clearTimeout(wayfindingLeaveTimerRef.current);
                        wayfindingLeaveTimerRef.current = null;
                      }
                    }}
                    onMouseLeave={() => {
                      overlayHoveredRef.current = false;
                      scheduleWayfindingClear();
                    }}
                    initial={{
                      opacity: 0,
                      x: sideInspectMenu.dockRight ? -8 : 8,
                      scale: 0.97,
                    }}
                    animate={{ opacity: 1, x: 0, scale: 1 }}
                    exit={{
                      opacity: 0,
                      x: sideInspectMenu.dockRight ? -6 : 6,
                      scale: 0.97,
                    }}
                    transition={{ type: "spring", stiffness: 440, damping: 30 }}
                    style={{
                      left: `${sideInspectMenu.screenLeft}px`,
                      top: `${sideInspectMenu.screenTop}px`,
                      width: `${sideInspectMenu.menuW}px`,
                      maxHeight: `${sideInspectMenu.maxPortalH}px`,
                      background:
                        theme === "dark"
                          ? "linear-gradient(90deg, rgba(14,165,164,0.08) 0%, rgba(12,19,31,0.92) 12%, rgba(12,19,31,0.92) 88%, rgba(14,165,164,0.08) 100%)"
                          : "linear-gradient(90deg, rgba(13,148,136,0.06) 0%, rgba(255,255,255,0.94) 12%, rgba(255,255,255,0.94) 88%, rgba(13,148,136,0.06) 100%)",
                      backdropFilter: "blur(14px)",
                      boxShadow:
                        theme === "dark"
                          ? "0 16px 36px -14px rgba(2, 6, 23, 0.78)"
                          : "0 16px 36px -14px rgba(15, 23, 42, 0.24)",
                    }}
                    className="group pointer-events-auto fixed z-[66] rounded-[var(--atlas-radius-md)] border-0 overflow-visible flex flex-col"
                  >
                    {/* Invisible Hover Bridge on Portal Side Toward Planet/Pill (Never clipped by inner scroller!) */}
                    <span
                      aria-hidden="true"
                      className="absolute inset-y-0"
                      style={{
                        width: "24px",
                        ...(sideInspectMenu.dockRight ? { left: "-24px" } : { right: "-24px" }),
                      }}
                    />
                    {/* Frameless Dual-Edge Luminous Vertical Light-Veils (Stationary while inner list scrolls!) */}
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute inset-y-2 left-0 w-[1.5px] z-10"
                      style={{
                        background:
                          theme === "dark"
                            ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.72) 22%, rgba(45,212,191,0.82) 50%, rgba(56,189,248,0.72) 78%, transparent 100%)"
                            : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.55) 22%, rgba(14,165,164,0.72) 50%, rgba(13,148,136,0.55) 78%, transparent 100%)",
                      }}
                    />
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute inset-y-2 right-0 w-[1.5px] z-10"
                      style={{
                        background:
                          theme === "dark"
                            ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.72) 22%, rgba(45,212,191,0.82) 50%, rgba(56,189,248,0.72) 78%, transparent 100%)"
                            : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.55) 22%, rgba(14,165,164,0.72) 50%, rgba(13,148,136,0.55) 78%, transparent 100%)",
                      }}
                    />
                    <div
                      data-ctrl-wheel-scroll="true"
                      style={{ maxHeight: `${sideInspectMenu.maxPortalH}px` }}
                      className="atlas-thin-scroll overflow-y-auto p-3 space-y-2.5"
                    >

                {sideInspectMenu.kind === "node" ? (
                  <>
                    {/* 1. Planet Header */}
                    <div className="flex items-start justify-between gap-2 pb-2 border-b border-[var(--atlas-border)]">
                      <div className="flex items-center gap-2 min-w-0">
                        <ProjectShapeIcon
                          shape={sideInspectMenu.geo.shape}
                          color={
                            sideInspectMenu.node.is_resurface_candidate
                              ? "var(--atlas-orbit)"
                              : "var(--atlas-accent)"
                          }
                          fill={
                            sideInspectMenu.node.is_resurface_candidate
                              ? "var(--atlas-orbit-soft)"
                              : "var(--atlas-accent-soft)"
                          }
                          size={16}
                        />
                        <div className="min-w-0">
                          <div className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                            {sideInspectMenu.node.label}
                          </div>
                          <div className="text-[10px] font-mono text-[var(--atlas-ink-muted)] tabular-nums">
                            {sideInspectMenu.isConversation ? "关键对话" : sideInspectMenu.geo.zhLabel}
                          </div>
                        </div>
                      </div>
                      <span
                        className="px-1.5 py-0.5 rounded text-[9.5px] font-medium shrink-0 whitespace-nowrap"
                        style={{
                          backgroundColor:
                            STATUS_META[sideInspectMenu.node.status]?.softVar ??
                            "var(--atlas-surface-subtle)",
                          color:
                            STATUS_META[sideInspectMenu.node.status]?.colorVar ??
                            "var(--atlas-ink-secondary)",
                        }}
                      >
                        {sideInspectMenu.isConversation
                          ? "对话"
                          : (STATUS_META[sideInspectMenu.node.status]?.label ??
                            sideInspectMenu.geo.zhLabel)}
                      </span>
                    </div>

                    {/* 2. Subprojects Section (Umbrella Planets) */}
                    {sideInspectMenu.children.length > 0 && (
                      <div className="space-y-1">
                        <div className="text-[10px] font-mono font-semibold text-[var(--atlas-ink-muted)] uppercase tracking-wide">
                          下辖子{unitNoun} ({sideInspectMenu.children.length})
                        </div>
                        <div className="space-y-1">
                          {sideInspectMenu.children.map((child, idx) => {
                            const cGeo = getProjectGeometry({
                              id: child.id,
                              name: child.label,
                              tags: child.tags,
                            });
                            return (
                              <motion.button
                                key={child.id}
                                type="button"
                                initial={{ opacity: 0, x: sideInspectMenu.dockRight ? -4 : 4 }}
                                animate={{ opacity: 1, x: 0 }}
                                transition={{ delay: idx * 0.028, duration: 0.16 }}
                                onClick={() => onSelectProject(child.id)}
                                className="group/row w-full flex items-center gap-2 px-2 py-1.5 rounded-[7px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/65 hover:border-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)]/30 transition-colors text-left"
                              >
                                <ProjectShapeIcon shape={cGeo.shape} size={13} />
                                <span className="text-[11px] font-medium text-[var(--atlas-ink)] truncate flex-1">
                                  {child.short_label || child.label}
                                </span>
                                <ArrowRight className="w-3 h-3 text-[var(--atlas-ink-muted)] group-hover/row:text-[var(--atlas-accent)] group-hover/row:translate-x-0.5 transition-all shrink-0" />
                              </motion.button>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* 3. L3 Organic Clues Section */}
                    {sideInspectMenu.clues.length > 0 && (
                      <div className="space-y-1">
                        <div className="text-[10px] font-mono font-semibold text-[var(--atlas-accent)] uppercase tracking-wide">
                          关联线索 ({sideInspectMenu.clues.length})
                        </div>
                        <div className="space-y-1.5">
                          {sideInspectMenu.clues.map((clue, idx) => {
                            const clueEntityHead = (clue.entity_id || "").split(":")[0] || null;
                            const clueMediaId =
                              clue.media_id || (clue.kind === "media" ? clueEntityHead : null);
                            const clueFileId =
                              clue.file_id ||
                              (clue.kind !== "anchor" && clue.kind !== "media"
                                ? clueEntityHead
                                : null);
                            const clueProjectId =
                              clue.project_id ?? sideInspectMenu.targetProjectId;
                            const clueThumb = resolveFileThumbUrl({
                              thumbUrl: clue.thumb_url,
                              fileId: clueFileId,
                              mediaId: clueMediaId,
                              ext: clue.ext,
                              name: clue.label,
                              width: 360,
                            });
                            const showThumb =
                              Boolean(clueThumb) ||
                              clue.kind === "media" ||
                              clue.kind === "slide" ||
                              isVisualPreviewableExt(clue.ext || clue.label);

                            return (
                              <motion.div
                                key={clue.id}
                                role="button"
                                tabIndex={0}
                                initial={{ opacity: 0, x: sideInspectMenu.dockRight ? -4 : 4 }}
                                animate={{ opacity: 1, x: 0 }}
                                transition={{
                                  delay: (sideInspectMenu.children.length + idx) * 0.028,
                                  duration: 0.16,
                                }}
                                onMouseEnter={(e) => {
                                  if (clue.kind !== "anchor") {
                                    triggerUniversalPeek(
                                      {
                                        fileId: clueFileId,
                                        mediaId: clueMediaId,
                                        name: clue.label,
                                        relPath: clue.rel_path,
                                        absPath: clue.abs_path,
                                        ext: clue.ext,
                                        projectId: clueProjectId,
                                        projectName: sideInspectMenu.isProject
                                          ? sideInspectMenu.node.label
                                          : null,
                                        humanSummary: clue.human_summary ?? clue.subtitle,
                                        thumbUrl: clueThumb,
                                        deliverableRole: clue.deliverable_role,
                                        roleBadge: clue.role_badge,
                                      },
                                      e.currentTarget
                                    );
                                  }
                                }}
                                onMouseLeave={() => scheduleDismissUniversalPeek()}
                                onClick={() => handleClueClick(clue)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") handleClueClick(clue);
                                }}
                                className="group/row w-full flex items-center gap-2.5 px-2 py-1.5 rounded-[8px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/65 hover:border-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)]/30 transition-colors text-left cursor-pointer"
                              >
                                {showThumb ? (
                                  <InlineFileThumb
                                    fileId={clueFileId}
                                    mediaId={clueMediaId}
                                    thumbUrl={clueThumb}
                                    name={clue.label}
                                    ext={clue.ext}
                                    relPath={clue.rel_path}
                                    absPath={clue.abs_path}
                                    projectId={clueProjectId}
                                    widthPx={56}
                                    heightPx={40}
                                    fallbackIcon={
                                      <span className="p-1">
                                        <ClueRelicIcon
                                          kind={clue.kind}
                                          name={clue.label}
                                          ext={clue.ext}
                                          relPath={clue.rel_path}
                                          size={15}
                                        />
                                      </span>
                                    }
                                  />
                                ) : (
                                  <span className="p-1 shrink-0">
                                    <ClueRelicIcon
                                      kind={clue.kind}
                                      name={clue.label}
                                      ext={clue.ext}
                                      relPath={clue.rel_path}
                                      size={15}
                                    />
                                  </span>
                                )}
                                <div className="flex-1 min-w-0">
                                  <div className="text-[11px] font-semibold text-[var(--atlas-ink)] truncate">
                                    {clue.kind === "anchor"
                                      ? cleanPreviewText(clue.label)
                                      : clue.label}
                                  </div>
                                  {(clue.human_summary || clue.subtitle) && (
                                    <div className="text-[10px] text-[var(--atlas-ink-secondary)] line-clamp-1">
                                      {cleanPreviewText(clue.human_summary || clue.subtitle)}
                                    </div>
                                  )}
                                </div>
                                <div className="flex items-center gap-1 shrink-0">
                                  {clue.kind !== "anchor" && (
                                    <>
                                      {clueProjectId && (
                                        <StructureTriggerButton
                                          projectId={clueProjectId}
                                          targetFileId={clueFileId}
                                          fallbackTitle={
                                            sideInspectMenu.isProject
                                              ? sideInspectMenu.node.label
                                              : clue.label
                                          }
                                          iconOnly
                                          className="!p-1"
                                        />
                                      )}
                                      <CopyPathButton
                                        absPath={clue.abs_path}
                                        relPath={clue.rel_path}
                                        fileId={clueFileId}
                                        mediaId={clueMediaId}
                                        fileName={clue.label}
                                        projectId={clueProjectId}
                                        iconOnly
                                        className="!w-6 !h-6 !p-0"
                                      />
                                    </>
                                  )}
                                </div>
                              </motion.div>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* 4. Compact Quick Footer Strip */}
                    <div className="pt-2 border-t border-[var(--atlas-border)] flex items-center gap-1.5">
                      {sideInspectMenu.isConversation ? (
                        <>
                          {onSelectSession && (
                            <TactileButton
                              variant="teal-lock"
                              theme={theme}
                              size="xs"
                              active
                              onClick={() => onSelectSession(sideInspectMenu.node.id)}
                              className="flex-1"
                            >
                              查看会话
                              <ArrowUpRight className="w-3 h-3" />
                            </TactileButton>
                          )}
                          {sideInspectMenu.targetProjectId && (
                            <TactileButton
                              variant="slate-detent"
                              theme={theme}
                              size="xs"
                              onClick={() => onSelectProject(sideInspectMenu.targetProjectId!)}
                              className="flex-1"
                            >
                              打开档案
                            </TactileButton>
                          )}
                        </>
                      ) : sideInspectMenu.targetProjectId ? (
                        <>
                          <TactileButton
                            variant="teal-lock"
                            theme={theme}
                            size="xs"
                            active
                            onClick={() => onSelectProject(sideInspectMenu.targetProjectId!)}
                            className="flex-1"
                          >
                            打开档案
                            <ArrowUpRight className="w-3 h-3" />
                          </TactileButton>
                          {sideInspectMenu.clues.find((c) => c.kind === "anchor") ? (
                            <TactileButton
                              variant="slate-detent"
                              theme={theme}
                              size="xs"
                              onClick={() => {
                                const anchorClue = sideInspectMenu.clues.find(
                                  (c) => c.kind === "anchor"
                                );
                                if (anchorClue) handleClueClick(anchorClue);
                              }}
                              className="flex-1"
                            >
                              查看会话
                            </TactileButton>
                          ) : (
                            <TactileButton
                              variant="slate-detent"
                              theme={theme}
                              size="xs"
                              onClick={() => onSelectProject(sideInspectMenu.targetProjectId!)}
                              className="flex-1"
                            >
                              查看会话
                            </TactileButton>
                          )}
                        </>
                      ) : null}
                    </div>
                  </>
                ) : (
                  /* Edge Keyword Pill Side Clue Menu */
                  <>
                    <div className="space-y-1.5 pb-2 border-b border-[var(--atlas-border)]">
                      <div className="flex items-center justify-between gap-2">
                        <span className="px-1.5 py-0.5 rounded font-mono text-[9.5px] font-semibold bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                          {unitNoun}关联 ({sideInspectMenu.bundledRelations.length})
                        </span>
                        {sideInspectMenu.clues.length > 0 && (
                          <span className="text-[10px] font-mono text-[var(--atlas-ink-muted)]">
                            {sideInspectMenu.clues.length} 项证据
                          </span>
                        )}
                      </div>
                      <div className="space-y-1">
                        {sideInspectMenu.bundledRelations.map((rel) => {
                          const sNode = sideInspectMenu.nodeLookup.get(rel.source);
                          const tNode = sideInspectMenu.nodeLookup.get(rel.target);
                          const relLbl =
                            (rel.label || "").trim() ||
                            EDGE_TYPE_LABELS[rel.edge_type] ||
                            rel.edge_type;
                          return (
                            <div
                              key={rel.id}
                              className="rounded px-2 py-1 bg-[var(--atlas-surface-elevated)]/70 border border-[var(--atlas-border)]/80 space-y-0.5"
                            >
                              <div className="flex items-center justify-between gap-1.5">
                                <span className="text-[11px] font-semibold text-[var(--atlas-ink)] truncate">
                                  {relLbl}
                                </span>
                              </div>
                              <div className="flex items-center gap-1 text-[10px] text-[var(--atlas-ink-secondary)]">
                                <span className="truncate max-w-[106px]">
                                  {sNode?.short_label || sNode?.label || rel.source}
                                </span>
                                <span className="text-[var(--atlas-accent)] shrink-0">→</span>
                                <span className="truncate max-w-[106px]">
                                  {tNode?.short_label || tNode?.label || rel.target}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>

                    {sideInspectMenu.clues.length > 0 && (
                      <div className="space-y-1.5">
                        {sideInspectMenu.clues.map((clue, idx) => {
                          const clueEntityHead = (clue.entity_id || "").split(":")[0] || null;
                          const clueMediaId =
                            clue.media_id || (clue.kind === "media" ? clueEntityHead : null);
                          const clueFileId =
                            clue.file_id ||
                            (clue.kind !== "anchor" && clue.kind !== "media"
                              ? clueEntityHead
                              : null);
                          const clueProjectId =
                            clue.project_id ?? sideInspectMenu.fallbackProjectId;
                          const clueThumb = resolveFileThumbUrl({
                            thumbUrl: clue.thumb_url,
                            fileId: clueFileId,
                            mediaId: clueMediaId,
                            ext: clue.ext,
                            name: clue.label,
                            width: 360,
                          });
                          const showThumb =
                            Boolean(clueThumb) ||
                            clue.kind === "media" ||
                            clue.kind === "slide" ||
                            isVisualPreviewableExt(clue.ext || clue.label);

                          return (
                            <motion.div
                              key={clue.id}
                              role="button"
                              tabIndex={0}
                              initial={{ opacity: 0, x: sideInspectMenu.dockRight ? -4 : 4 }}
                              animate={{ opacity: 1, x: 0 }}
                              transition={{ delay: idx * 0.028, duration: 0.16 }}
                              onMouseEnter={(e) => {
                                if (clue.kind !== "anchor") {
                                  triggerUniversalPeek(
                                    {
                                      fileId: clueFileId,
                                      mediaId: clueMediaId,
                                      name: clue.label,
                                      relPath: clue.rel_path,
                                      absPath: clue.abs_path,
                                      ext: clue.ext,
                                      projectId: clueProjectId,
                                      projectName: sideInspectMenu.fallbackProjectName,
                                      humanSummary: clue.human_summary ?? clue.subtitle,
                                      thumbUrl: clueThumb,
                                      deliverableRole: clue.deliverable_role,
                                      roleBadge: clue.role_badge,
                                    },
                                    e.currentTarget
                                  );
                                }
                              }}
                              onMouseLeave={() => scheduleDismissUniversalPeek()}
                              onClick={() => handleClueClick(clue)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter") handleClueClick(clue);
                              }}
                              className="group/row w-full text-left flex items-center gap-2.5 px-2 py-1.5 rounded-[8px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/65 hover:border-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)]/30 transition-colors cursor-pointer"
                            >
                              {showThumb ? (
                                <InlineFileThumb
                                  fileId={clueFileId}
                                  mediaId={clueMediaId}
                                  thumbUrl={clueThumb}
                                  name={clue.label}
                                  ext={clue.ext}
                                  relPath={clue.rel_path}
                                  absPath={clue.abs_path}
                                  projectId={clueProjectId}
                                  widthPx={56}
                                  heightPx={40}
                                  fallbackIcon={
                                    <span className="p-1">
                                      <ClueRelicIcon
                                        kind={clue.kind}
                                        name={clue.label}
                                        ext={clue.ext}
                                        relPath={clue.rel_path}
                                        size={15}
                                      />
                                    </span>
                                  }
                                />
                              ) : (
                                <span className="p-1 shrink-0">
                                  <ClueRelicIcon
                                    kind={clue.kind}
                                    name={clue.label}
                                    ext={clue.ext}
                                    relPath={clue.rel_path}
                                    size={15}
                                  />
                                </span>
                              )}
                              <div className="flex-1 min-w-0">
                                <div className="text-[11px] font-semibold text-[var(--atlas-ink)] truncate">
                                  {clue.kind === "anchor"
                                    ? cleanPreviewText(clue.label)
                                    : clue.label}
                                </div>
                                {(clue.human_summary || clue.subtitle) && (
                                  <div className="text-[10px] text-[var(--atlas-ink-secondary)] line-clamp-1">
                                    {cleanPreviewText(clue.human_summary || clue.subtitle)}
                                  </div>
                                )}
                              </div>
                              <div className="flex items-center gap-1 shrink-0">
                                {clue.kind !== "anchor" && (
                                  <>
                                    {clueProjectId && (
                                      <StructureTriggerButton
                                        projectId={clueProjectId}
                                        targetFileId={clueFileId}
                                        fallbackTitle={
                                          sideInspectMenu.fallbackProjectName ?? clue.label
                                        }
                                        iconOnly
                                        className="!p-1"
                                      />
                                    )}
                                    <CopyPathButton
                                      absPath={clue.abs_path}
                                      relPath={clue.rel_path}
                                      fileId={clueFileId}
                                      mediaId={clueMediaId}
                                      fileName={clue.label}
                                      projectId={clueProjectId}
                                      iconOnly
                                      className="!w-6 !h-6 !p-0"
                                    />
                                  </>
                                )}
                              </div>
                            </motion.div>
                          );
                        })}
                      </div>
                    )}

                    <div className="pt-2 border-t border-[var(--atlas-border)] flex items-center gap-1.5">
                      {isProjectNode(sideInspectMenu.sourceNode) &&
                      sideInspectMenu.sourceProjectId ? (
                        <TactileButton
                          variant="ghost-chip"
                          theme={theme}
                          size="xs"
                          onClick={() => onSelectProject(sideInspectMenu.sourceProjectId!)}
                          className="flex-1 truncate"
                        >
                          查看源{unitNoun}
                        </TactileButton>
                      ) : isConversationNode(sideInspectMenu.sourceNode) && onSelectSession ? (
                        <TactileButton
                          variant="ghost-chip"
                          theme={theme}
                          size="xs"
                          onClick={() => onSelectSession(sideInspectMenu.sourceNode!.id)}
                          className="flex-1 truncate"
                        >
                          查看源对话
                        </TactileButton>
                      ) : null}
                      {isProjectNode(sideInspectMenu.targetNode) &&
                      sideInspectMenu.targetProjectId ? (
                        <TactileButton
                          variant="teal-lock"
                          theme={theme}
                          size="xs"
                          onClick={() => onSelectProject(sideInspectMenu.targetProjectId!)}
                          className="flex-1 truncate"
                        >
                          查看目标{unitNoun}
                        </TactileButton>
                      ) : isConversationNode(sideInspectMenu.targetNode) && onSelectSession ? (
                        <TactileButton
                          variant="teal-lock"
                          theme={theme}
                          size="xs"
                          onClick={() => onSelectSession(sideInspectMenu.targetNode!.id)}
                          className="flex-1 truncate"
                        >
                          查看目标对话
                        </TactileButton>
                      ) : null}
                    </div>
                  </>
                )}
                    </div>
                  </motion.div>,
                  document.body
                )}
            </div>
          )}
        </AnimatePresence>

        {/* Normal-Mode Smart Anti-Occlusion Floating Focus Inspector Glass Card */}
        <AnimatePresence>
          {focusInspector && (
            <motion.div
              key={focusInspector.node.id}
              initial={{ opacity: 0, y: 8, scale: 0.97 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: 0.97 }}
              transition={{ type: "spring", stiffness: 360, damping: 30 }}
              className={`group pointer-events-none absolute bottom-3.5 ${
                inspectorSide === "right" ? "right-3.5" : "left-3.5"
              } w-[288px] max-w-[calc(100%-1.75rem)] rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/94 backdrop-blur-md px-3.5 py-2.5 shadow-xl`}
            >
              <CornerTicks
                tone={focusInspector.node.is_resurface_candidate ? "orbit" : "accent"}
              />
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 min-w-0">
                  <ProjectShapeIcon
                    shape={focusInspector.geo.shape}
                    color={
                      focusInspector.node.is_resurface_candidate
                        ? "var(--atlas-orbit)"
                        : "var(--atlas-accent)"
                    }
                    fill={
                      focusInspector.node.is_resurface_candidate
                        ? "var(--atlas-orbit-soft)"
                        : "var(--atlas-accent-soft)"
                    }
                    size={15}
                  />
                  <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                    {focusInspector.node.label}
                  </span>
                </div>
                <span
                  className="px-1.5 py-0.5 rounded text-[9.5px] font-medium shrink-0 whitespace-nowrap"
                  style={{
                    backgroundColor:
                      STATUS_META[focusInspector.node.status]?.softVar ??
                      "var(--atlas-surface-subtle)",
                    color:
                      STATUS_META[focusInspector.node.status]?.colorVar ??
                      "var(--atlas-ink-secondary)",
                  }}
                >
                  {isConversationNode(focusInspector.node)
                    ? "对话"
                    : (STATUS_META[focusInspector.node.status]?.label ?? focusInspector.geo.zhLabel)}
                </span>
              </div>

              <div className="mt-1 flex items-center gap-3 text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-secondary)]">
                <span>
                  {isConversationNode(focusInspector.node) ? "关键对话" : focusInspector.geo.zhLabel}
                </span>
              </div>

              {focusInspector.connections.length > 0 && (
                <div className="mt-2 pt-1.5 border-t border-[var(--atlas-border)] space-y-1">
                  {focusInspector.connections.slice(0, 4).map((conn) => (
                    <div
                      key={conn.id}
                      className="flex items-center gap-1.5 text-[10.5px] text-[var(--atlas-ink-secondary)]"
                    >
                      <span
                        className="w-1.5 h-1.5 rounded-full shrink-0"
                        style={{
                          backgroundColor: conn.isHierarchy
                            ? "var(--atlas-verified)"
                            : "var(--atlas-accent)",
                        }}
                      />
                      <span className="truncate font-medium text-[var(--atlas-ink)]">
                        {conn.otherLabel}
                      </span>
                      <ArrowRight className="w-2.5 h-2.5 text-[var(--atlas-ink-muted)] shrink-0" />
                      <span className="truncate text-[var(--atlas-ink-muted)]">
                        {conn.mechanism}
                      </span>
                    </div>
                  ))}
                  {focusInspector.connections.length > 4 && (
                    <div className="text-[10px] text-[var(--atlas-ink-muted)] pl-3">
                      +{focusInspector.connections.length - 4} 条关联
                    </div>
                  )}
                </div>
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </section>
  );
}
