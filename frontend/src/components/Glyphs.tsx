import { memo } from "react";
import { motion } from "motion/react";
import {
  type FileFormatFamily,
  resolveFileFormat,
} from "../lib/fileFormats";
import type {
  FileArchetype,
  ProjectOwnership,
  ProjectStatus,
  VerificationTier,
} from "../types/atlas";

/* ---------------------------------------------------------------------------
 * 6 Synchronized Semantic Geometric Shapes (Shared 1-to-1: Canvas & SVG)
 * --------------------------------------------------------------------------- */
export type ProjectShapeKind =
  | "umbrella"
  | "diamond"
  | "hexagon"
  | "triangle"
  | "pentagon"
  | "square";

export interface ProjectGeometrySpec {
  shape: ProjectShapeKind;
  zhLabel: string;
  enLabel: string;
  mass: number;
}

export const SHAPE_LEGEND_ITEMS: Array<{
  shape: ProjectShapeKind;
  zhShape: string;
  category: string;
}> = [
  { shape: "umbrella", zhShape: "总课题", category: "主课题群" },
  { shape: "diamond", zhShape: "菱形", category: "论文手稿" },
  { shape: "hexagon", zhShape: "六边形", category: "计算模拟" },
  { shape: "triangle", zhShape: "三角", category: "实验表征" },
  { shape: "pentagon", zhShape: "五边形", category: "合作项目" },
  { shape: "square", zhShape: "方框", category: "工具/资料" },
];

const SHAPE_META_MAP: Record<ProjectShapeKind, ProjectGeometrySpec> = {
  umbrella: { shape: "umbrella", zhLabel: "主项目群", enLabel: "Umbrella", mass: 4.6 },
  diamond: { shape: "diamond", zhLabel: "论文与文档", enLabel: "Manuscript", mass: 2.2 },
  hexagon: { shape: "hexagon", zhLabel: "计算与研发", enLabel: "Compute & Dev", mass: 1.7 },
  triangle: { shape: "triangle", zhLabel: "实验与数据", enLabel: "Experiment", mass: 1.7 },
  pentagon: { shape: "pentagon", zhLabel: "合作项目", enLabel: "Collaborator", mass: 1.8 },
  square: { shape: "square", zhLabel: "工具/资料", enLabel: "Infra & Ref", mass: 1.4 },
};

export interface ProjectGeometryInput {
  id?: string | null;
  name?: string | null;
  ownership?: ProjectOwnership | string | null;
  isUmbrella?: boolean;
  childCount?: number;
  tags?: string[];
}

export function getProjectGeometry(input: ProjectGeometryInput): ProjectGeometrySpec {
  const id = (input.id ?? "").toLowerCase().trim();
  const name = (input.name ?? "").toLowerCase();
  const ownership = (input.ownership ?? "").toLowerCase();
  const text = `${id} ${name} ${(input.tags ?? []).join(" ").toLowerCase()}`;

  if (input.isUmbrella || (input.childCount ?? 0) > 0 || ownership === "umbrella") {
    return SHAPE_META_MAP.umbrella;
  }

  if (
    ownership === "collaborator" ||
    ownership === "industry" ||
    ownership === "external" ||
    /collab|industry|合作|协作|横向/.test(text)
  ) {
    return SHAPE_META_MAP.pentagon;
  }
  if (/paper|thesis|writing|manuscript|seminar|论文|手稿|学位|开题|文档/.test(text)) {
    return SHAPE_META_MAP.diamond;
  }
  if (
    /experiment|coating|oxide|heat-transfer|thermometry|tem|sem|ebsd|fib|实验|表征|测温|涂层/.test(
      text
    )
  ) {
    return SHAPE_META_MAP.triangle;
  }
  if (
    /fvm|kmc|continuum|vacancy|diffusion|sim|model|cad|\bmd\b|app|web|cli|sdk|api|plugin|frontend|backend|模拟|仿真|计算|开发|工程/.test(
      text
    )
  ) {
    return SHAPE_META_MAP.hexagon;
  }
  if (
    ownership === "infra" ||
    ownership === "coursework" ||
    ownership === "reference" ||
    ownership === "personal" ||
    /infra|mcp|meeting|equipment|coursework|reference|library|admin|stray|tool/.test(text)
  ) {
    return SHAPE_META_MAP.square;
  }
  return SHAPE_META_MAP.hexagon;
}

/**
 * Generates regular polygon SVG point string centered at (cx, cy).
 */
function regularPolyPoints(
  cx: number,
  cy: number,
  r: number,
  sides: number,
  rotDeg = -90
): string {
  const rot = (rotDeg * Math.PI) / 180;
  const pts: string[] = [];
  for (let i = 0; i < sides; i += 1) {
    const a = rot + (i * 2 * Math.PI) / sides;
    pts.push(`${(cx + r * Math.cos(a)).toFixed(2)},${(cy + r * Math.sin(a)).toFixed(2)}`);
  }
  return pts.join(" ");
}

/**
 * Tiny crisp inline SVG icon for the 6-shape Constellation Legend & Search hits.
 */
export function ProjectShapeIcon({
  shape,
  color = "var(--atlas-accent)",
  fill = "var(--atlas-accent-soft)",
  size = 15,
}: {
  shape: ProjectShapeKind;
  color?: string;
  fill?: string;
  size?: number;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      {shape === "umbrella" && (
        <>
          <circle
            cx="10"
            cy="10"
            r="8.4"
            stroke={color}
            strokeWidth="0.9"
            strokeDasharray="2 2"
            opacity={0.75}
          />
          <polygon
            points={regularPolyPoints(10, 10, 6.2, 8, -22.5)}
            stroke={color}
            strokeWidth="1.35"
            fill={fill}
          />
          <polygon
            points={regularPolyPoints(10, 10, 3.2, 8, -22.5)}
            stroke={color}
            strokeWidth="0.9"
            fill="none"
          />
          <circle cx="16.4" cy="4.8" r="1.2" fill="var(--atlas-orbit)" />
        </>
      )}

      {shape === "diamond" && (
        <>
          <polygon
            points="10,2.2 17.2,10 10,17.8 2.8,10"
            stroke={color}
            strokeWidth="1.4"
            fill={fill}
          />
          <line x1="6.4" y1="10" x2="13.6" y2="10" stroke={color} strokeWidth="0.85" opacity={0.65} />
          <circle cx="10" cy="10" r="1.5" fill={color} />
        </>
      )}

      {shape === "hexagon" && (
        <>
          <polygon
            points={regularPolyPoints(10, 10, 7.2, 6, -90)}
            stroke={color}
            strokeWidth="1.4"
            fill={fill}
          />
          <circle cx="10" cy="10" r="1.8" fill={color} />
        </>
      )}

      {shape === "triangle" && (
        <>
          <polygon
            points={regularPolyPoints(10, 11.4, 7.6, 3, -90)}
            stroke={color}
            strokeWidth="1.4"
            strokeLinejoin="round"
            fill={fill}
          />
          <circle cx="10" cy="11.6" r="1.5" fill={color} />
        </>
      )}

      {shape === "pentagon" && (
        <>
          <polygon
            points={regularPolyPoints(10, 10.6, 7.3, 5, -90)}
            stroke={color}
            strokeWidth="1.4"
            strokeLinejoin="round"
            fill={fill}
          />
          <circle cx="10" cy="10.6" r="1.6" fill={color} />
        </>
      )}

      {shape === "square" && (
        <>
          <rect
            x="3.4"
            y="3.4"
            width="13.2"
            height="13.2"
            rx="2.6"
            stroke={color}
            strokeWidth="1.4"
            fill={fill}
          />
          <line x1="10" y1="6.2" x2="10" y2="13.8" stroke={color} strokeWidth="0.85" opacity={0.55} />
          <line x1="6.2" y1="10" x2="13.8" y2="10" stroke={color} strokeWidth="0.85" opacity={0.55} />
          <circle cx="10" cy="10" r="1.5" fill={color} />
        </>
      )}
    </svg>
  );
}

export function VoyagerLogo({ size = 28 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      <circle
        cx="16"
        cy="16"
        r="13.5"
        stroke="var(--atlas-border-strong)"
        strokeWidth="1"
        strokeDasharray="2 2.5"
      />
      <motion.circle
        cx="16"
        cy="16"
        r="9.5"
        stroke="var(--atlas-accent)"
        strokeWidth="1.25"
        strokeLinecap="round"
        initial={{ pathLength: 0.72, rotate: -35 }}
        animate={{ pathLength: 0.84, rotate: 0 }}
        transition={{ duration: 0.9, ease: [0.16, 1, 0.3, 1] }}
        style={{ transformOrigin: "16px 16px" }}
      />
      <polygon
        points={regularPolyPoints(16, 16, 7.2, 8, -22.5)}
        stroke="var(--atlas-ink)"
        strokeWidth="1.2"
        fill="var(--atlas-accent-soft)"
      />
      <circle cx="16" cy="16" r="2.2" fill="var(--atlas-accent)" />
      <circle cx="25.5" cy="10.5" r="1.6" fill="var(--atlas-orbit)" />
    </svg>
  );
}

export type ProjectVisualTone = "dormant" | "verified" | "active" | "reference";

/**
 * Single authoritative Project Visual Status Color Mapper shared across
 * Constellation planets, Constellation legend dots, Priority Radar medallions,
 * and Umbrella child-project chips so Light & Dark modes NEVER disagree!
 */
export function resolveProjectVisualStatus(p: {
  status: ProjectStatus;
  verify_tier?: number;
  is_resurface_candidate?: boolean;
  kind?: string;
}): {
  tone: ProjectVisualTone;
  label: string;
  colorVar: string;
  softVar: string;
  canvasHexLight: string;
  canvasHexDark: string;
  fillRgbaLight: string;
  fillRgbaDark: string;
} {
  if (p.kind === "conversation") {
    return {
      tone: "active",
      label: "活跃",
      colorVar: "var(--atlas-accent)",
      softVar: "var(--atlas-accent-soft)",
      canvasHexLight: "#0ea5a4",
      canvasHexDark: "#38bdf8",
      fillRgbaLight: "rgba(14, 165, 164, 0.14)",
      fillRgbaDark: "rgba(56, 189, 248, 0.18)",
    };
  }
  if (p.status === "dormant" || p.is_resurface_candidate) {
    return {
      tone: "dormant",
      label: "旧项目",
      colorVar: "var(--atlas-orbit)",
      softVar: "var(--atlas-orbit-soft)",
      canvasHexLight: "#f59e0b",
      canvasHexDark: "#fbbf24",
      fillRgbaLight: "rgba(245, 158, 11, 0.16)",
      fillRgbaDark: "rgba(251, 191, 36, 0.18)",
    };
  }
  // Check reference/archived BEFORE verify_tier so high-trust reference libraries stay Slate everywhere!
  if (p.status === "archived" || p.status === "reference") {
    return {
      tone: "reference",
      label: "参考/归档",
      colorVar: "var(--atlas-slate)",
      softVar: "var(--atlas-surface-subtle)",
      canvasHexLight: "#64748b",
      canvasHexDark: "#94a3b8",
      fillRgbaLight: "rgba(100, 116, 139, 0.14)",
      fillRgbaDark: "rgba(148, 163, 184, 0.16)",
    };
  }
  if (p.status === "completed") {
    return {
      tone: "verified",
      label: "已完结",
      colorVar: "var(--atlas-verified)",
      softVar: "var(--atlas-verified-soft)",
      canvasHexLight: "#10b981",
      canvasHexDark: "#34d399",
      fillRgbaLight: "rgba(16, 185, 129, 0.14)",
      fillRgbaDark: "rgba(52, 211, 153, 0.18)",
    };
  }
  if ((p.verify_tier ?? 0) >= 0.85) {
    return {
      tone: "verified",
      label: "高可信度",
      colorVar: "var(--atlas-verified)",
      softVar: "var(--atlas-verified-soft)",
      canvasHexLight: "#10b981",
      canvasHexDark: "#34d399",
      fillRgbaLight: "rgba(16, 185, 129, 0.14)",
      fillRgbaDark: "rgba(52, 211, 153, 0.18)",
    };
  }
  return {
    tone: "active",
    label: "活跃",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
    canvasHexLight: "#0ea5a4",
    canvasHexDark: "#38bdf8",
    fillRgbaLight: "rgba(14, 165, 164, 0.14)",
    fillRgbaDark: "rgba(56, 189, 248, 0.18)",
  };
}

interface ProjectGlyphProps {
  projectId?: string | null;
  projectName?: string | null;
  status: ProjectStatus;
  ownership?: ProjectOwnership;
  verifyTier: number;
  isUmbrella?: boolean;
  isResurface?: boolean;
  isPinned?: boolean;
  size?: number;
}

export function ProjectGlyph({
  projectId,
  projectName,
  status,
  ownership = "own_primary",
  verifyTier,
  isUmbrella = false,
  isResurface = false,
  isPinned = false,
  size = 34,
}: ProjectGlyphProps) {
  // Arc encodes evidence/trust tier (可信度层级) — never fabricated task completion %
  const trustLevel = Math.max(0.12, Math.min(1, verifyTier || 0.45));
  const r = 13.8;
  const circumference = 2 * Math.PI * r;
  const dashOffset = circumference * (1 - trustLevel);

  const visual = resolveProjectVisualStatus({
    status,
    verify_tier: verifyTier,
    is_resurface_candidate: isResurface,
  });
  const ringColor = visual.colorVar;
  const fillColor = visual.softVar;

  const coreDash =
    verifyTier >= 0.72
      ? undefined
      : verifyTier >= 0.4
        ? "2.4 1.8"
        : "1.4 2.2";

  const { shape } = getProjectGeometry({
    id: projectId,
    name: projectName,
    ownership,
    isUmbrella,
  });

  const fillOpacity = status === "archived" ? 0.35 : 0.82;

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 36 36"
      fill="none"
      aria-hidden="true"
      className="shrink-0 overflow-visible"
    >
      {/* Dotted outer orbital halo for dormant resurfacing candidates OR umbrella stars (static at idle for 0% GPU/CPU) */}
      {(isResurface || shape === "umbrella") && (
        <circle
          cx="18"
          cy="18"
          r="16.9"
          stroke={isResurface ? "var(--atlas-orbit)" : ringColor}
          strokeWidth={isResurface ? "1.2" : "0.95"}
          strokeDasharray={isResurface ? "1.8 3" : "3 3.5"}
          opacity={isResurface ? 0.88 : 0.55}
        />
      )}

      {/* Track circle */}
      <circle
        cx="18"
        cy="18"
        r={r}
        stroke="var(--atlas-border)"
        strokeWidth="1.4"
      />

      {/* Animated verification / progress arc */}
      <motion.circle
        cx="18"
        cy="18"
        r={r}
        stroke={ringColor}
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeDasharray={circumference}
        initial={{ strokeDashoffset: circumference }}
        animate={{ strokeDashoffset: dashOffset }}
        transition={{ duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
        transform="rotate(-90 18 18)"
      />

      {/* 1. Double-Ringed Octagon Planet (Umbrella) */}
      {shape === "umbrella" && (
        <>
          <polygon
            points={regularPolyPoints(18, 18, 8.6, 8, -22.5)}
            stroke={ringColor}
            strokeWidth="1.35"
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <polygon
            points={regularPolyPoints(18, 18, 4.9, 8, -22.5)}
            stroke={ringColor}
            strokeWidth="1"
            fill="none"
            opacity={0.85}
          />
          <circle cx="29.5" cy="9.5" r="1.6" fill="var(--atlas-orbit)" />
          <circle cx="18" cy="18" r={isPinned ? 2.5 : 2} fill={ringColor} />
        </>
      )}

      {/* 2. Precision Faceted Diamond (Paper / Manuscript / Thesis) */}
      {shape === "diamond" && (
        <>
          <polygon
            points="18,8.8 26.8,18 18,27.2 9.2,18"
            stroke={ringColor}
            strokeWidth="1.35"
            strokeDasharray={coreDash}
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <line x1="13.2" y1="18" x2="22.8" y2="18" stroke={ringColor} strokeWidth="0.85" opacity={0.55} />
          <circle cx="18" cy="18" r={isPinned ? 2.5 : 1.9} fill={ringColor} />
        </>
      )}

      {/* 3. Sharp Lattice Hexagon (Simulation / Modeling) */}
      {shape === "hexagon" && (
        <>
          <polygon
            points={regularPolyPoints(18, 18, 8.2, 6, -90)}
            stroke={ringColor}
            strokeWidth="1.35"
            strokeDasharray={coreDash}
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <circle cx="18" cy="18" r={isPinned ? 2.5 : 1.9} fill={ringColor} />
        </>
      )}

      {/* 4. Equilateral Prism Triangle (Experiment / Characterization) */}
      {shape === "triangle" && (
        <>
          <polygon
            points={regularPolyPoints(18, 19.6, 8.9, 3, -90)}
            stroke={ringColor}
            strokeWidth="1.35"
            strokeLinejoin="round"
            strokeDasharray={coreDash}
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <circle cx="18" cy="19.6" r={isPinned ? 2.3 : 1.8} fill={ringColor} />
        </>
      )}

      {/* 5. Precision Pentagon (Collaborator / Industry) */}
      {shape === "pentagon" && (
        <>
          <polygon
            points={regularPolyPoints(18, 18.8, 8.4, 5, -90)}
            stroke={ringColor}
            strokeWidth="1.35"
            strokeLinejoin="round"
            strokeDasharray={coreDash}
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <circle cx="18" cy="18.6" r={isPinned ? 2.4 : 1.9} fill={ringColor} />
        </>
      )}

      {/* 6. Rounded Technical Reticle Square (Infra / Meetings / Reference / Coursework) */}
      {shape === "square" && (
        <>
          <rect
            x="11.2"
            y="11.2"
            width="13.6"
            height="13.6"
            rx="2.8"
            stroke={ringColor}
            strokeWidth="1.35"
            strokeDasharray={coreDash}
            fill={fillColor}
            fillOpacity={fillOpacity}
          />
          <line x1="18" y1="13.4" x2="18" y2="22.6" stroke={ringColor} strokeWidth="0.85" opacity={0.5} />
          <line x1="13.4" y1="18" x2="22.6" y2="18" stroke={ringColor} strokeWidth="0.85" opacity={0.5} />
          <circle cx="18" cy="18" r={isPinned ? 2.4 : 1.9} fill={ringColor} />
        </>
      )}
    </svg>
  );
}

interface ArtifactGlyphProps {
  tier: VerificationTier;
  archetype?: FileArchetype;
  isConflict?: boolean;
  isDuplicate?: boolean;
  isStray?: boolean;
  size?: number;
}

export function ArtifactGlyph({
  tier,
  archetype,
  isConflict = false,
  isDuplicate = false,
  isStray = false,
  size = 20,
}: ArtifactGlyphProps) {
  if (tier === "excluded") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <polygon
          points="6.5,2.5 13.5,2.5 17.5,6.5 17.5,13.5 13.5,17.5 6.5,17.5 2.5,13.5 2.5,6.5"
          stroke="var(--atlas-danger)"
          strokeWidth="1.3"
          fill="var(--atlas-danger-soft)"
        />
        <line x1="6" y1="6" x2="14" y2="14" stroke="var(--atlas-danger)" strokeWidth="1.3" />
      </svg>
    );
  }

  if (isConflict || isDuplicate) {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <rect
          x="3.5"
          y="3.5"
          width="9"
          height="9"
          rx="1.5"
          stroke={isConflict ? "var(--atlas-danger)" : "var(--atlas-orbit)"}
          strokeWidth="1.25"
          fill={isConflict ? "var(--atlas-danger-soft)" : "var(--atlas-orbit-soft)"}
        />
        <rect
          x="7.5"
          y="7.5"
          width="9"
          height="9"
          rx="1.5"
          stroke={isConflict ? "var(--atlas-danger)" : "var(--atlas-orbit)"}
          strokeWidth="1.25"
          strokeDasharray="2 1.5"
          fill="var(--atlas-surface)"
        />
      </svg>
    );
  }

  if (tier === "human_verified") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <polygon
          points="10,2.2 17.8,10 10,17.8 2.2,10"
          stroke="var(--atlas-verified)"
          strokeWidth="1.4"
          fill="var(--atlas-verified-soft)"
        />
        <circle cx="10" cy="10" r="2.4" fill="var(--atlas-verified)" />
      </svg>
    );
  }

  if (tier === "canonical") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <polygon
          points="10,2.4 16.6,6.2 16.6,13.8 10,17.6 3.4,13.8 3.4,6.2"
          stroke="var(--atlas-accent)"
          strokeWidth="1.4"
          fill="var(--atlas-accent-soft)"
        />
        <circle cx="10" cy="10" r="2" fill="var(--atlas-accent)" />
      </svg>
    );
  }

  if (tier === "ai_draft" || archetype === "ai_dump") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <rect
          x="3.5"
          y="3.5"
          width="13"
          height="13"
          rx="2.5"
          stroke="var(--atlas-orbit)"
          strokeWidth="1.35"
          strokeDasharray="2.4 1.8"
          fill="var(--atlas-orbit-soft)"
        />
        <circle cx="10" cy="10" r="1.8" fill="var(--atlas-orbit)" />
      </svg>
    );
  }

  if (tier === "regenerable" || archetype === "sim_output" || archetype === "binary_lib") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <polygon
          points="10,3 17,16 3,16"
          stroke="var(--atlas-slate)"
          strokeWidth="1.25"
          strokeDasharray="2 1.6"
          fill="var(--atlas-surface-subtle)"
        />
      </svg>
    );
  }

  if (tier === "superseded") {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <circle
          cx="10"
          cy="10"
          r="6.2"
          stroke="var(--atlas-ink-muted)"
          strokeWidth="1.2"
          strokeDasharray="2.2 2.2"
        />
        <circle cx="10" cy="10" r="1.6" fill="var(--atlas-ink-muted)" opacity="0.7" />
      </svg>
    );
  }

  if (isStray) {
    return (
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
        <polygon
          points="10,2.6 16.5,10 10,17.4 3.5,10"
          stroke="var(--atlas-orbit)"
          strokeWidth="1.25"
          strokeDasharray="2.2 1.8"
          fill="var(--atlas-orbit-soft)"
        />
        <circle cx="10" cy="10" r="1.4" fill="var(--atlas-orbit)" />
      </svg>
    );
  }

  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" className="shrink-0" aria-hidden="true">
      <circle
        cx="10"
        cy="10"
        r="6.2"
        stroke="var(--atlas-ink-secondary)"
        strokeWidth="1.3"
        fill="var(--atlas-surface-subtle)"
      />
      <circle cx="10" cy="10" r="1.6" fill="var(--atlas-ink-secondary)" />
    </svg>
  );
}

export function Sparkline30d({
  values,
  width = 64,
  height = 18,
  color = "var(--atlas-accent)",
}: {
  values: number[];
  width?: number;
  height?: number;
  color?: string;
}) {
  const safe = values && values.length >= 2 ? values : [0, 0, 0, 0, 0, 0];
  const max = Math.max(...safe, 1);
  const padX = 2;
  const padY = 2.5;
  const usableW = width - padX * 2;
  const usableH = height - padY * 2;
  const hasActivity = safe.some((v) => v > 0);

  const points = safe.map((v, idx) => {
    const x = padX + (idx / Math.max(1, safe.length - 1)) * usableW;
    const y = hasActivity ? height - padY - (v / max) * usableH : height - padY - 1;
    return { x, y };
  });

  const polyline = points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const last = points[points.length - 1];

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      <line
        x1={padX}
        y1={height - padY}
        x2={width - padX}
        y2={height - padY}
        stroke="var(--atlas-border)"
        strokeWidth="0.75"
      />
      <polyline
        points={polyline}
        fill="none"
        stroke={hasActivity ? color : "var(--atlas-ink-muted)"}
        strokeOpacity={hasActivity ? 0.95 : 0.35}
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {hasActivity && last && (
        <circle cx={last.x} cy={last.y} r="1.9" fill={color} />
      )}
    </svg>
  );
}

export function RetrievabilityArc({
  retrievability,
  size = 40,
}: {
  retrievability: number;
  size?: number;
}) {
  const clamped = Math.max(0.05, Math.min(1, Number.isFinite(retrievability) ? retrievability : 0.5));
  const r = 15.5;
  const circ = 2 * Math.PI * r;
  const offset = circ * (1 - clamped);
  const pct = Math.round(clamped * 100);

  return (
    <div
      className="relative inline-flex items-center justify-center shrink-0"
      style={{ width: size, height: size }}
    >
      <svg width={size} height={size} viewBox="0 0 40 40" fill="none" aria-hidden="true">
        <circle
          cx="20"
          cy="20"
          r={r}
          stroke="var(--atlas-orbit-soft)"
          strokeWidth="2.5"
        />
        <motion.circle
          cx="20"
          cy="20"
          r={r}
          stroke="var(--atlas-orbit)"
          strokeWidth="2.5"
          strokeLinecap="round"
          strokeDasharray={circ}
          initial={{ strokeDashoffset: circ }}
          animate={{ strokeDashoffset: offset }}
          transition={{ duration: 0.75, ease: [0.16, 1, 0.3, 1] }}
          transform="rotate(-90 20 20)"
        />
      </svg>
      <span className="absolute text-[10px] font-semibold tabular-nums text-[var(--atlas-orbit)]">
        {pct}%
      </span>
    </div>
  );
}

export function EmptyGeometry({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center text-center py-12 px-6 rounded-[var(--atlas-radius-md)] border border-dashed border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/60">
      <svg width="56" height="56" viewBox="0 0 56 56" fill="none" aria-hidden="true" className="mb-3 opacity-80">
        <circle cx="28" cy="28" r="24" stroke="var(--atlas-border-strong)" strokeWidth="1" strokeDasharray="3 3" />
        <polygon
          points="28,12 41.8,20 41.8,36 28,44 14.2,36 14.2,20"
          stroke="var(--atlas-accent)"
          strokeWidth="1.2"
          fill="var(--atlas-accent-soft)"
          fillOpacity="0.45"
        />
        <circle cx="28" cy="28" r="3" fill="var(--atlas-accent)" />
        <circle cx="44" cy="14" r="2" fill="var(--atlas-orbit)" />
      </svg>
      <p className="text-sm font-medium text-[var(--atlas-ink)]">{title}</p>
      {subtitle && (
        <p className="mt-1 text-xs text-[var(--atlas-ink-muted)] max-w-md">{subtitle}</p>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function GeometricSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="space-y-3" aria-busy="true">
      {Array.from({ length: rows }).map((_, i) => (
        <div
          key={i}
          className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] p-4 animate-pulse"
        >
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-full bg-[var(--atlas-surface-subtle)]" />
            <div className="flex-1 space-y-2">
              <div className="h-3.5 w-1/3 rounded bg-[var(--atlas-surface-subtle)]" />
              <div className="h-2.5 w-2/3 rounded bg-[var(--atlas-surface-elevated)]" />
            </div>
            <div className="h-4 w-16 rounded bg-[var(--atlas-surface-subtle)]" />
          </div>
        </div>
      ))}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * 32+1 Bespoke Scientific & General Vector File-Type Icons (<FileTypeGlyph />)
 * Decoupled 100% from verification polygons so every extension has an
 * unmistakable geometric silhouette across all 14 UI surfaces!
 * --------------------------------------------------------------------------- */
export interface FileTypeGlyphProps {
  name?: string | null;
  ext?: string | null;
  relPath?: string | null;
  family?: FileFormatFamily | string | null;
  size?: number;
  showTag?: boolean;
  className?: string;
}

function renderFamilyArtwork(family: FileFormatFamily, c: string, fill: string) {
  switch (family) {
    case "pdf":
      // 1. PDF: Manuscript sheet + crimson bookmark ribbon + dual-column paper lines
      return (
        <>
          <rect x="4" y="2.5" width="16" height="19" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M14.2 2.5V8.6L16.1 7.2L18 8.6V2.5" fill={c} fillOpacity="0.32" stroke={c} strokeWidth="1.25" strokeLinejoin="round" />
          <line x1="6.8" y1="7.2" x2="11.6" y2="7.2" stroke={c} strokeWidth="1.5" strokeLinecap="round" />
          <line x1="6.8" y1="11.6" x2="11.2" y2="11.6" stroke={c} strokeWidth="1.3" strokeLinecap="round" />
          <line x1="13" y1="11.6" x2="17.2" y2="11.6" stroke={c} strokeWidth="1.3" strokeLinecap="round" />
          <line x1="6.8" y1="14.8" x2="11.2" y2="14.8" stroke={c} strokeWidth="1.3" strokeLinecap="round" />
          <line x1="13" y1="14.8" x2="17.2" y2="14.8" stroke={c} strokeWidth="1.3" strokeLinecap="round" />
          <line x1="6.8" y1="18" x2="17.2" y2="18" stroke={c} strokeWidth="1.3" strokeLinecap="round" opacity="0.8" />
        </>
      );

    case "word":
      // 2. Word: Folded-corner manuscript + crisp geometric W emblem
      return (
        <>
          <path d="M5 2.5H14.8L19.5 7.2V19.3C19.5 20.5 18.5 21.5 17.3 21.5H5C3.9 21.5 3 20.6 3 19.5V4.5C3 3.4 3.9 2.5 5 2.5Z" fill={fill} stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M14.6 2.5V7.4H19.5" stroke={c} strokeWidth="1.35" strokeLinejoin="round" />
          <path d="M6.4 10.6L8.2 17.4L10.6 12.4L13 17.4L14.8 10.6" stroke={c} strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case "excel":
      // 3. Excel: Structured green matrix grid + header bar
      return (
        <>
          <rect x="3.5" y="3.5" width="17" height="17" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M3.5 8.5H20.5M9.5 8.5V20.5M15 8.5V20.5M3.5 12.5H20.5M3.5 16.5H20.5" stroke={c} strokeWidth="1.25" />
          <rect x="4.2" y="4.2" width="15.6" height="3.8" rx="1.2" fill={c} fillOpacity="0.28" />
        </>
      );

    case "ppt":
      // 4. PowerPoint: 16:9 widescreen projection frame + pie chart + bullet bars
      return (
        <>
          <rect x="2.5" y="4.2" width="19" height="13.6" rx="2.2" fill={fill} stroke={c} strokeWidth="1.5" />
          <line x1="12" y1="17.8" x2="12" y2="21" stroke={c} strokeWidth="1.5" strokeLinecap="round" />
          <line x1="8.5" y1="21" x2="15.5" y2="21" stroke={c} strokeWidth="1.5" strokeLinecap="round" />
          <circle cx="8.2" cy="11" r="3" stroke={c} strokeWidth="1.35" fill={c} fillOpacity="0.22" />
          <path d="M8.2 8V11H11.2" stroke={c} strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
          <line x1="13.6" y1="9.4" x2="18.2" y2="9.4" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <line x1="13.6" y1="12.6" x2="17" y2="12.6" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
        </>
      );

    case "markdown_note":
      // 5. Markdown: Crisp M + downward arrow inside note frame
      return (
        <>
          <rect x="2.5" y="4.5" width="19" height="15" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M5.6 15.2V8.8L8.4 12.3L11.2 8.8V15.2" stroke={c} strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M16.4 8.8V15.2M16.4 15.2L14.1 12.8M16.4 15.2L18.7 12.8" stroke={c} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case "latex_bib":
      // 6. LaTeX / BibTeX: Mathematical Sigma Σ + citation bracket
      return (
        <>
          <rect x="3.5" y="3" width="17" height="18" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M16.2 7.2H8.2L12.6 12L8.2 16.8H16.2" stroke={c} strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case "text_log":
      // 7. Plain Text & Log: Ruled log lines + timestamp bullets
      return (
        <>
          <rect x="4" y="3" width="16" height="18" rx="2.2" fill={fill} stroke={c} strokeWidth="1.5" />
          <circle cx="7.2" cy="8" r="0.95" fill={c} />
          <line x1="9.8" y1="8" x2="17" y2="8" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <circle cx="7.2" cy="12" r="0.95" fill={c} />
          <line x1="9.8" y1="12" x2="16.2" y2="12" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <circle cx="7.2" cy="16" r="0.95" fill={c} />
          <line x1="9.8" y1="16" x2="14.6" y2="16" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
        </>
      );

    case "comsol_mph":
      // 8. COMSOL Multiphysics: Triangulated FEM Mesh Polygon + Nodal Vertices
      return (
        <>
          <polygon points="12,2.5 20.5,7.4 19,17.8 9.2,21.2 3.4,14.2 5.2,5.6" fill={fill} stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M5.2 5.6L12.4 11.4L12 2.5M20.5 7.4L12.4 11.4L19 17.8M9.2 21.2L12.4 11.4L3.4 14.2M5.2 5.6L19 17.8" stroke={c} strokeWidth="1.15" strokeLinejoin="round" />
          <circle cx="12.4" cy="11.4" r="1.7" fill={c} />
          <circle cx="12" cy="2.5" r="1.2" fill={c} />
          <circle cx="20.5" cy="7.4" r="1.2" fill={c} />
          <circle cx="19" cy="17.8" r="1.2" fill={c} />
          <circle cx="9.2" cy="21.2" r="1.2" fill={c} />
          <circle cx="3.4" cy="14.2" r="1.2" fill={c} />
        </>
      );

    case "origin_plot":
      // 9. OriginLab: Calibrated XY Axes + Fitted Curve + Error-Bar Data Points
      return (
        <>
          <rect x="2.8" y="2.8" width="18.4" height="18.4" rx="2.6" fill={fill} stroke={c} strokeWidth="1.3" opacity="0.7" />
          <path d="M5.6 5.2V18.4H19" stroke={c} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M6.6 16.4C9.2 15.8 10.8 10.4 13.8 9.2C15.8 8.4 17.2 6.8 18.4 6.2" stroke={c} strokeWidth="1.65" strokeLinecap="round" />
          <line x1="10.2" y1="10.2" x2="10.2" y2="14.4" stroke={c} strokeWidth="1.2" strokeLinecap="round" />
          <circle cx="10.2" cy="12.3" r="1.4" fill={c} />
          <line x1="15" y1="6.3" x2="15" y2="10.5" stroke={c} strokeWidth="1.2" strokeLinecap="round" />
          <circle cx="15" cy="8.4" r="1.4" fill={c} />
        </>
      );

    case "microscopy_emd_ebsd":
      // 10. TEM / STEM / EBSD: Electron-Optic Aperture + Kikuchi Diffraction Bands
      return (
        <>
          <circle cx="12" cy="12" r="9" fill={fill} stroke={c} strokeWidth="1.55" />
          <path d="M5.4 8.2L18.6 15.8M5.4 15.8L18.6 8.2M12 3.2V20.8" stroke={c} strokeWidth="1.15" opacity="0.78" />
          <circle cx="12" cy="12" r="3.1" fill="var(--atlas-surface)" stroke={c} strokeWidth="1.45" />
          <circle cx="12" cy="12" r="1.25" fill={c} />
        </>
      );

    case "aztec_eds":
      // 11. AZtec / EDS: Characteristic X-Ray Kα / Lα Spectral Peaks above Baseline
      return (
        <>
          <rect x="2.8" y="3.2" width="18.4" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M4.8 17.6H6.8L8.4 7.2L10 17.6H11.6L12.9 11.4L14.2 17.6H15.6L16.8 13.8L17.9 17.6H19.4" stroke={c} strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="8.4" cy="6.2" r="1.1" fill={c} />
        </>
      );

    case "xrd_diffraction":
      // 12. XRD Diffraction: Sharp Bragg 2θ Reflections + Miller Tick Marks
      return (
        <>
          <rect x="2.8" y="3.2" width="18.4" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M4.6 15.8H7.2L8.3 11.2L9.3 15.8H11.6L12.8 5.8L14 15.8H16.2L17.1 9.6L18 15.8H19.4" stroke={c} strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
          <line x1="8.3" y1="17.6" x2="8.3" y2="19.1" stroke={c} strokeWidth="1.35" strokeLinecap="round" />
          <line x1="12.8" y1="17.6" x2="12.8" y2="19.1" stroke={c} strokeWidth="1.35" strokeLinecap="round" />
          <line x1="17.1" y1="17.6" x2="17.1" y2="19.1" stroke={c} strokeWidth="1.35" strokeLinecap="round" />
        </>
      );

    case "crystal_structure":
      // 13. Crystal Structure (POSCAR / CIF): Isometric Unit Cell + Atomic Lattice Sites
      return (
        <>
          <polygon points="12,3 19.8,7.5 19.8,16.5 12,21 4.2,16.5 4.2,7.5" fill={fill} stroke={c} strokeWidth="1.45" strokeLinejoin="round" />
          <path d="M4.2 7.5L12 12L19.8 7.5M12 12V21" stroke={c} strokeWidth="1.25" strokeLinejoin="round" />
          <circle cx="12" cy="3" r="1.7" fill={c} />
          <circle cx="19.8" cy="7.5" r="1.6" fill={c} />
          <circle cx="4.2" cy="7.5" r="1.6" fill={c} />
          <circle cx="12" cy="12" r="2" fill={c} />
          <circle cx="12" cy="21" r="1.6" fill={c} />
        </>
      );

    case "md_trajectory":
      // 14. MD Trajectory (LAMMPS): Simulation Box + Kinetic Particle Velocity Vectors
      return (
        <>
          <rect x="3.2" y="3.2" width="17.6" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.45" strokeDasharray="3 1.8" />
          <circle cx="7.4" cy="8.2" r="1.8" fill={c} />
          <path d="M9.2 8.2H13.4M13.4 8.2L11.7 6.7M13.4 8.2L11.7 9.7" stroke={c} strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="16.2" cy="14.8" r="1.9" fill={c} />
          <path d="M9.6 15.8C11.4 13.6 12.8 14.8 14.2 14.8" stroke={c} strokeWidth="1.35" strokeLinecap="round" />
          <circle cx="8.2" cy="16.2" r="1.4" stroke={c} strokeWidth="1.3" fill="var(--atlas-surface)" />
        </>
      );

    case "dft_quantum":
      // 15. DFT / First-Principles (VASP / ABACUS): d-Orbital Four-Lobe Wavefunction + Nucleus
      return (
        <>
          <circle cx="12" cy="12" r="9.2" fill={fill} stroke={c} strokeWidth="1.2" strokeDasharray="2.4 2" />
          <ellipse cx="12" cy="12" rx="8.2" ry="3.1" transform="rotate(45 12 12)" stroke={c} strokeWidth="1.45" fill={c} fillOpacity="0.14" />
          <ellipse cx="12" cy="12" rx="8.2" ry="3.1" transform="rotate(-45 12 12)" stroke={c} strokeWidth="1.45" fill={c} fillOpacity="0.14" />
          <circle cx="12" cy="12" r="2" fill={c} />
        </>
      );

    case "tensor_array":
      // 16. Tensor / Array (.npz / .npy / .mat / .h5): 3D Sliced Tensor Cube
      return (
        <>
          <polygon points="12,2.8 20,7.2 20,16.8 12,21.2 4,16.8 4,7.2" fill={fill} stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M4 7.2L12 11.6L20 7.2M12 11.6V21.2" stroke={c} strokeWidth="1.35" />
          <path d="M8 5L16 9.4V19M4 12L12 16.4L20 12" stroke={c} strokeWidth="1.05" opacity="0.72" />
        </>
      );

    case "curve_table":
      // 17. Sampled Curve Table (.csv / .tsv / .dat): Mini Waveform Strip + Table Columns
      return (
        <>
          <rect x="3" y="3.2" width="18" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M5.4 11.2C7.2 6.8 9.2 6.8 11.2 10.6C13 14 15.2 13.8 18.6 7.4" stroke={c} strokeWidth="1.65" strokeLinecap="round" />
          <line x1="3" y1="15.2" x2="21" y2="15.2" stroke={c} strokeWidth="1.2" />
          <line x1="9" y1="15.2" x2="9" y2="20.8" stroke={c} strokeWidth="1.2" />
          <line x1="15" y1="15.2" x2="15" y2="20.8" stroke={c} strokeWidth="1.2" />
        </>
      );

    case "cad_3d":
      // 18. 3D CAD (.sldprt / .step / .stl / .dwg): Isometric Machined Flange + Axis Triad
      return (
        <>
          <polygon points="12,3 20,7.5 20,15.5 12,20 4,15.5 4,7.5" fill={fill} stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <ellipse cx="12" cy="7.6" rx="3.4" ry="1.9" stroke={c} strokeWidth="1.35" fill="var(--atlas-surface)" />
          <path d="M4 7.5L12 12L20 7.5M12 12V20" stroke={c} strokeWidth="1.25" />
        </>
      );

    case "python":
      // 19. Python: Interlocking Dual-Block Serpent Geometry + Eye Dots
      return (
        <>
          <rect x="3" y="3" width="18" height="18" rx="3.4" fill={fill} stroke={c} strokeWidth="1.4" />
          <path d="M8.8 6.4H13.4C14.8 6.4 15.6 7.2 15.6 8.5V11.2C15.6 12.1 14.9 12.8 14 12.8H10C8.8 12.8 8 13.6 8 14.8V15.5H6.8C5.8 15.5 5.2 14.7 5.2 13.6V10.6C5.2 9.5 6 8.8 7.1 8.8H12.4" stroke={c} strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M15.2 17.6H10.6C9.2 17.6 8.4 16.8 8.4 15.5V12.8M16.8 8.6H17.4C18.3 8.6 18.8 9.4 18.8 10.4V13.4C18.8 14.5 18 15.2 16.9 15.2H11.6" stroke={c} strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="10.2" cy="7.9" r="0.85" fill={c} />
          <circle cx="13.8" cy="16.1" r="0.85" fill={c} />
        </>
      );

    case "jupyter":
      // 20. Jupyter (.ipynb): Dual Tilted Orbital Crescents + Three Moons
      return (
        <>
          <rect x="3" y="3" width="18" height="18" rx="3.2" fill={fill} stroke={c} strokeWidth="1.35" opacity="0.85" />
          <path d="M5.8 10.4C7.2 7.8 16.8 7.8 18.2 10.4" stroke={c} strokeWidth="1.8" strokeLinecap="round" />
          <path d="M5.8 13.6C7.2 16.2 16.8 16.2 18.2 13.6" stroke={c} strokeWidth="1.8" strokeLinecap="round" />
          <circle cx="17.2" cy="6.4" r="1.25" fill={c} />
          <circle cx="6.8" cy="17.8" r="1.35" fill={c} />
          <circle cx="6.8" cy="6.6" r="0.95" fill={c} opacity="0.8" />
        </>
      );

    case "matlab":
      // 21. MATLAB (.m / .mlx): L-Shaped Eigenmode 3D Membrane Peak Surface
      return (
        <>
          <rect x="3" y="3" width="18" height="18" rx="2.6" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M5.2 16.6L9.4 13.2L14.2 6.2L18.8 15.8L13.4 17.8L9.6 15.2L5.2 16.6Z" fill={c} fillOpacity="0.26" stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M14.2 6.2L13.4 17.8M9.4 13.2L18.8 15.8" stroke={c} strokeWidth="1.05" opacity="0.75" />
        </>
      );

    case "cpp_cuda":
      // 22. C / C++ / CUDA: Hexagon Core + Dual ++ Crosshairs
      return (
        <>
          <polygon points="12,2.5 20.2,7.2 20.2,16.8 12,21.5 3.8,16.8 3.8,7.2" fill={fill} stroke={c} strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M10.8 9.2C9.9 8.4 8.2 8.5 7.3 9.6C6.3 10.8 6.3 13.2 7.3 14.4C8.2 15.5 9.9 15.6 10.8 14.8" stroke={c} strokeWidth="1.65" strokeLinecap="round" />
          <path d="M13.6 10.2V13.8M11.8 12H15.4M17.4 10.2V13.8M15.6 12H19.2" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
        </>
      );

    case "web_ts_js":
      // 23. TypeScript / JS / Web: Code Angle Brackets </>
      return (
        <>
          <rect x="3" y="3.5" width="18" height="17" rx="2.6" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M8.8 9.2L5.6 12L8.8 14.8M15.2 9.2L18.4 12L15.2 14.8M13.2 8.2L10.8 15.8" stroke={c} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case "java_jvm":
      // 24. Java / JVM: Steaming Cup + Layered JVM Stack
      return (
        <>
          <rect x="3.2" y="3.2" width="17.6" height="17.6" rx="2.6" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M7.2 11.2H14.8V14.2C14.8 16.1 13.3 17.4 11 17.4C8.7 17.4 7.2 16.1 7.2 14.2V11.2Z" stroke={c} strokeWidth="1.45" strokeLinejoin="round" />
          <path d="M14.8 12H16.2C17.1 12 17.7 12.6 17.7 13.4C17.7 14.2 17.1 14.8 16.2 14.8H14.8" stroke={c} strokeWidth="1.35" />
          <path d="M9.6 6.4C9 7.4 10.2 8.2 9.6 9.2M12.6 6.4C12 7.4 13.2 8.2 12.6 9.2" stroke={c} strokeWidth="1.3" strokeLinecap="round" />
        </>
      );

    case "imagej_macro":
      // 25. ImageJ Macro / LUT: Microscope Reticle + Calibration Scale Bar + LUT Gradient
      return (
        <>
          <rect x="3" y="3.2" width="18" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <circle cx="10.2" cy="10.4" r="3.8" stroke={c} strokeWidth="1.4" />
          <path d="M10.2 5.4V7.4M10.2 13.4V15.4M5.2 10.4H7.2M13.2 10.4H15.2" stroke={c} strokeWidth="1.25" strokeLinecap="round" />
          <rect x="16.4" y="6.2" width="2.2" height="11.6" rx="0.8" fill={c} fillOpacity="0.45" stroke={c} strokeWidth="1.1" />
          <line x1="5.8" y1="17.6" x2="13.4" y2="17.6" stroke={c} strokeWidth="1.7" strokeLinecap="round" />
        </>
      );

    case "shell_script":
      // 26. Shell / Build (>_): Terminal Prompt Window
      return (
        <>
          <rect x="2.8" y="4" width="18.4" height="16" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M6.4 9.2L9.8 12L6.4 14.8" stroke={c} strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
          <line x1="11.6" y1="15" x2="16.8" y2="15" stroke={c} strokeWidth="1.7" strokeLinecap="round" />
        </>
      );

    case "config_structured":
      // 27. Structured Config ({ } JSON / YAML / TOML / XML): Curly Braces + Key-Value Dots
      return (
        <>
          <rect x="3.2" y="3.2" width="17.6" height="17.6" rx="2.6" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M9.2 7.2C7.9 7.2 7.4 7.8 7.4 9V10.6C7.4 11.4 6.8 12 6 12C6.8 12 7.4 12.6 7.4 13.4V15C7.4 16.2 7.9 16.8 9.2 16.8" stroke={c} strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M14.8 7.2C16.1 7.2 16.6 7.8 16.6 9V10.6C16.6 11.4 17.2 12 18 12C17.2 12 16.6 12.6 16.6 13.4V15C16.6 16.2 16.1 16.8 14.8 16.8" stroke={c} strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="12" cy="10.4" r="1.05" fill={c} />
          <circle cx="12" cy="13.8" r="1.05" fill={c} />
        </>
      );

    case "ml_checkpoint":
      // 28. ML Checkpoint (.pth / .pt / .onnx / .safetensors): Layered Neural Weight Graph
      return (
        <>
          <rect x="3" y="3" width="18" height="18" rx="2.8" fill={fill} stroke={c} strokeWidth="1.45" />
          <path d="M7.2 7.4L12 12L16.8 7.4M7.2 16.6L12 12L16.8 16.6M7.2 7.4L16.8 16.6M7.2 16.6L16.8 7.4" stroke={c} strokeWidth="1.2" opacity="0.8" />
          <circle cx="7.2" cy="7.4" r="1.65" fill={c} />
          <circle cx="7.2" cy="16.6" r="1.65" fill={c} />
          <circle cx="12" cy="12" r="1.95" fill={c} />
          <circle cx="16.8" cy="7.4" r="1.65" fill={c} />
          <circle cx="16.8" cy="16.6" r="1.65" fill={c} />
        </>
      );

    case "sqlite_db":
      // 29. SQLite / DB: Three-Tier Relational Cylinder Stack
      return (
        <>
          <ellipse cx="12" cy="6" rx="7.2" ry="2.7" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M4.8 6V18C4.8 19.5 8 20.7 12 20.7C16 20.7 19.2 19.5 19.2 18V6" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M4.8 10.2C4.8 11.7 8 12.9 12 12.9C16 12.9 19.2 11.7 19.2 10.2" stroke={c} strokeWidth="1.35" />
          <path d="M4.8 14.2C4.8 15.7 8 16.9 12 16.9C16 16.9 19.2 15.7 19.2 14.2" stroke={c} strokeWidth="1.35" />
        </>
      );

    case "image_raster_vector":
      // 30. Raster & Vector Image: Framed Landscape + Sun Disc + Bezier Peak
      return (
        <>
          <rect x="3" y="3.8" width="18" height="16.4" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <circle cx="8.4" cy="8.8" r="1.7" fill={c} />
          <path d="M4.2 17.6L9.4 12.6L13.2 15.8L16.2 12.2L20 17.6" stroke={c} strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case "video_media":
      // 31. Video & Media: Film Sprocket Frame + Play Triangle
      return (
        <>
          <rect x="2.8" y="4" width="18.4" height="16" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <line x1="6.6" y1="4" x2="6.6" y2="20" stroke={c} strokeWidth="1.2" opacity="0.7" />
          <line x1="17.4" y1="4" x2="17.4" y2="20" stroke={c} strokeWidth="1.2" opacity="0.7" />
          <polygon points="10.3,9 15.4,12 10.3,15" fill={c} stroke={c} strokeWidth="1.2" strokeLinejoin="round" />
        </>
      );

    case "archive_bundle":
      // 32. Archive Bundle (.zip / .7z / .rar / .tar.gz): Carton + Alternating Zipper Teeth
      return (
        <>
          <rect x="3.5" y="3.2" width="17" height="17.6" rx="2.4" fill={fill} stroke={c} strokeWidth="1.5" />
          <path d="M12 3.2V14.5" stroke={c} strokeWidth="1.3" strokeDasharray="1.8 1.8" />
          <line x1="10.3" y1="6" x2="13.7" y2="6" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <line x1="10.3" y1="8.8" x2="13.7" y2="8.8" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <line x1="10.3" y1="11.6" x2="13.7" y2="11.6" stroke={c} strokeWidth="1.4" strokeLinecap="round" />
          <rect x="10.1" y="14.2" width="3.8" height="3.8" rx="1" fill={c} />
        </>
      );

    case "binary_exec":
    default:
      // 32b. Compiled Binary / Shared Library (.dll / .exe / .pyd / .so): IC Microprocessor Chip + Pins
      return (
        <>
          <rect x="6" y="6" width="12" height="12" rx="2" fill={fill} stroke={c} strokeWidth="1.5" />
          <rect x="9.2" y="9.2" width="5.6" height="5.6" rx="1" fill={c} fillOpacity="0.3" stroke={c} strokeWidth="1.25" />
          <path d="M9 3.2V6M12 3.2V6M15 3.2V6M9 18V20.8M12 18V20.8M15 18V20.8M3.2 9H6M3.2 12H6M3.2 15H6M18 9H20.8M18 12H20.8M18 15H20.8" stroke={c} strokeWidth="1.35" strokeLinecap="round" />
        </>
      );
  }
}

export const FileTypeGlyph = memo(function FileTypeGlyph({
  name,
  ext,
  relPath,
  family: backendFamily,
  size = 20,
  showTag = false,
  className = "",
}: FileTypeGlyphProps) {
  const resolved = resolveFileFormat(name, ext, relPath, backendFamily);

  return (
    <span
      title={`${resolved.labelZh} (${resolved.shortTag})`}
      className={`inline-flex items-center gap-1 shrink-0 select-none ${className}`}
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        aria-hidden="true"
        className="shrink-0"
      >
        {renderFamilyArtwork(resolved.family, resolved.accentColor, resolved.tintColor)}
      </svg>
      {showTag && (
        <span
          style={{
            color: resolved.accentColor,
            backgroundColor: resolved.tintColor,
          }}
          className="px-1 py-0.2 rounded-[3px] font-mono text-[9px] font-semibold leading-tight tracking-tight"
        >
          {resolved.shortTag}
        </span>
      )}
    </span>
  );
});
