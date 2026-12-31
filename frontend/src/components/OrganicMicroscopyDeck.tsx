import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ChevronLeft,
  ChevronRight,
  Columns2,
  ExternalLink,
  Hexagon,
  Layers,
  Maximize2,
  Microscope,
  MoveHorizontal,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import {
  cleanCaptionText,
  dedupeVendorModel,
  formatBytes,
  formatInstrumentMetaValue,
  formatInstrumentPill,
  formatMagnification,
  formatNumber,
  formatProvenanceMethod,
  formatProvenanceState,
  HIDDEN_INSTRUMENT_META_KEYS,
  INSTRUMENT_META_LABELS,
  isDiffractionMedia,
  normalizeThumbUrl,
  shortenInstrumentLabel,
} from "../lib/format";
import type {
  MediaAssetRecord,
  OpenActionKind,
  ProjectSummary,
} from "../types/atlas";
import type {
  OrganicChannelAsset,
  OrganicFovGroup,
  OrganicLensMode,
  OrganicMediaResponse,
  OrganicSampleStack,
  OrganicSignalId,
  OrganicSlideProvenance,
  ThemeMode,
} from "../types/ui";
import {
  EmptyGeometry,
  FileTypeGlyph,
  GeometricSkeleton,
} from "./Glyphs";
import {
  ApertureReticleIcon,
  CornerTicks,
  DetentSwitch,
  IconActionBtn,
  LanternSlideIcon,
  TiltCard,
} from "./TactileUI";
import {
  CopyPathButton,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import { registerUiStateProvider } from "../lib/navHistory";

/* ---------------------------------------------------------------------------
 * Signal Channel Metadata & Scientific Ordering
 * --------------------------------------------------------------------------- */
export const ORGANIC_SIGNAL_META: Record<
  OrganicSignalId,
  { label: string; short: string; colorVar: string; softVar: string }
> = {
  all: {
    label: "全部信号",
    short: "全部",
    colorVar: "var(--atlas-ink)",
    softVar: "var(--atlas-surface-elevated)",
  },
  haadf: {
    label: "HAADF (Z衬度)",
    short: "HAADF",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  bf_df: {
    label: "BF/DF 明暗场",
    short: "BF/DF",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  eds: {
    label: "EDS 元素面扫",
    short: "EDS",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  saed: {
    label: "SAED 衍射",
    short: "SAED",
    colorVar: "#8B5CF6",
    softVar: "rgba(139, 92, 246, 0.14)",
  },
  sem: {
    label: "SEM 电子像",
    short: "SEM",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  ebsd: {
    label: "EBSD 取向",
    short: "EBSD",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  om: {
    label: "OM 金相原图",
    short: "OM",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  overlay: {
    label: "AI 分割标注",
    short: "标注",
    colorVar: "#EC4899",
    softVar: "rgba(236, 72, 153, 0.14)",
  },
  plot: {
    label: "科研图表",
    short: "图表",
    colorVar: "var(--atlas-ink-secondary)",
    softVar: "var(--atlas-surface-subtle)",
  },
};

const SIGNAL_ORDER: Exclude<OrganicSignalId, "all">[] = [
  "haadf",
  "bf_df",
  "eds",
  "saed",
  "sem",
  "ebsd",
  "om",
  "overlay",
  "plot",
];

function buildHighResThumbUrl(rawUrl: string | null | undefined, maxPx = 1024): string {
  const norm = normalizeThumbUrl(rawUrl);
  if (!norm) return "";
  if (norm.includes("max_px=")) {
    return norm.replace(/max_px=\d+/i, `max_px=${maxPx}`);
  }
  return `${norm}${norm.includes("?") ? "&" : "?"}max_px=${maxPx}`;
}

function formatMagnificationChip(
  fov: Pick<
    OrganicFovGroup,
    "magnification" | "magnification_num" | "is_diffraction" | "camera_length_mm"
  >,
  channel?: OrganicChannelAsset
): string {
  // Match displayed channel's OWN coordinate space so real-space BF/DF channel #1 NEVER shows "SAED 衍射"!
  const diff = channel ? isDiffractionMedia(channel) : null;
  const channelIsDiffraction = channel
    ? channel.coordinate_space === "reciprocal_space" ||
      channel.signal === "saed" ||
      Boolean(channel.is_diffraction) ||
      Boolean(diff?.isDiffraction)
    : Boolean(fov.is_diffraction);

  if (channelIsDiffraction) {
    const cl = channel?.camera_length_mm ?? diff?.cameraLengthMm ?? fov.camera_length_mm;
    return cl
      ? `SAED · ${String(cl).includes("mm") ? cl : `${cl} mm`}`
      : "SAED 衍射";
  }

  const fromChannel = formatMagnification(channel?.magnification ?? channel?.magnification_num);
  if (fromChannel) return fromChannel;
  const fromFov = formatMagnification(fov.magnification);
  if (fromFov) return fromFov;
  if (fov.magnification_num && fov.magnification_num > 0) {
    return formatMagnification(fov.magnification_num);
  }
  return "";
}

function resolveSlideProvenance(
  fov: OrganicFovGroup,
  activeChannel?: OrganicChannelAsset
): { fileId: string; slideNo: number; label: string } | null {
  const candidates: Array<OrganicSlideProvenance | null | undefined> = [
    activeChannel?.slide_provenance,
    activeChannel?.inherited_slide,
    fov.slide_provenance,
    ...(fov.inherited_from ?? []),
    ...((activeChannel?.inherited_from ?? []) as OrganicSlideProvenance[]),
  ];

  for (const cand of candidates) {
    if (!cand) continue;
    const rawFid = cand.file_id || (cand.doc_id ? cand.doc_id.split(":")[0] : null);
    if (!rawFid) continue;
    const slideNo =
      typeof cand.slide_no === "number" && cand.slide_no > 0
        ? cand.slide_no
        : (() => {
            const m = (cand.label || "").match(/(?:slide|p|页)\s*#?\s*(\d{1,3})/i);
            return m ? Number(m[1]) : 1;
          })();
    const deckTitle = cleanCaptionText(cand.deck_name || cand.label || "关联 PPT");
    const shortDeck =
      deckTitle.length > 24 ? `${deckTitle.slice(0, 22)}…` : deckTitle;
    return {
      fileId: rawFid,
      slideNo,
      label: `源自 ${shortDeck} · P${slideNo}`,
    };
  }
  return null;
}

/**
 * Fallback client-side organic classifier if /api/media/organic is unavailable (e.g. pre-restart).
 */
function inferClientSignal(m: MediaAssetRecord): {
  signal: Exclude<OrganicSignalId, "all">;
  label: string;
} {
  const s = `${m.name} ${m.rel_path} ${m.detector || ""}`.toLowerCase();
  if (isDiffractionMedia(m).isDiffraction) return { signal: "saed", label: "SAED 衍射" };
  if (/colormix|eds|smartmap|map data|element|cu k|ni k|si k|fe k|o k|line data/.test(s)) {
    return { signal: "eds", label: "EDS 面扫" };
  }
  if (/haadf/.test(s)) return { signal: "haadf", label: "HAADF (Z衬度)" };
  if (/overlay|mask|seg|grain_method|mobilesam|annotated/.test(s)) {
    return { signal: "overlay", label: "AI 分割标注" };
  }
  if (m.modality === "ebsd" || /ipf|ebsd|kam/.test(s)) {
    return { signal: "ebsd", label: "EBSD 取向图" };
  }
  if (/bf-s|df-s|\bbf\b|\bdf\b|ceta|hrtem/.test(s) || m.modality === "tem") {
    return { signal: "bf_df", label: "BF/DF 明暗场" };
  }
  if (m.modality === "om") return { signal: "om", label: "OM 金相原图" };
  if (m.modality === "sem" || m.modality === "fib") {
    return { signal: "sem", label: m.modality === "fib" ? "FIB-SEM" : "SEM 电子像" };
  }
  return { signal: "plot", label: "科研图表" };
}

function buildFallbackOrganicResponse(
  items: MediaAssetRecord[],
  projectMap: Map<string, ProjectSummary>
): OrganicMediaResponse {
  const signalCounts: Record<string, number> = {};
  const fovGroups: OrganicFovGroup[] = items.map((m) => {
    const inf = inferClientSignal(m);
    signalCounts[inf.signal] = (signalCounts[inf.signal] ?? 0) + 1;
    const ch: OrganicChannelAsset = {
      ...m,
      signal: inf.signal,
      signal_label: inf.label,
    };
    const proj = m.project_id ? projectMap.get(m.project_id) : null;
    return {
      fov_key: `single:${m.id}`,
      title: m.name,
      project_id: m.project_id,
      project_name: proj?.short_label || proj?.name || null,
      sample_condition: proj?.short_label || "未分类样品",
      modality: m.modality,
      primary_signal: inf.signal,
      primary_signal_label: inf.label,
      magnification: m.magnification,
      accelerating_kv: m.accelerating_kv,
      pixel_size_nm: m.pixel_size_nm,
      instrument_label: shortenInstrumentLabel(m.instrument_vendor, m.instrument_model),
      is_diffraction: isDiffractionMedia(m).isDiffraction,
      channel_count: 1,
      channels: [ch],
      inherited_caption: m.inherited_caption,
      mtime_iso: null,
    };
  });

  return {
    total_assets: items.length,
    total_fovs: fovGroups.length,
    signal_counts: signalCounts,
    project_buckets: [],
    fov_groups: fovGroups,
    sample_stacks: [],
  };
}

/* ---------------------------------------------------------------------------
 * Crisp Optical Thumbnail with Shimmer Skeleton & Error Fallback
 * --------------------------------------------------------------------------- */
function OpticalThumbnail({
  src,
  alt,
  className = "w-full h-full object-cover",
  eager = false,
  badgeText,
}: {
  src: string | null;
  alt: string;
  className?: string;
  eager?: boolean;
  badgeText?: string;
}) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
    const el = imgRef.current;
    if (el && src && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    } else {
      setLoaded(false);
    }
  }, [src]);

  if (!src || failed) {
    return (
      <div className="w-full h-full flex flex-col items-center justify-center gap-1.5 bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]">
        <ApertureReticleIcon size={24} />
        <span className="text-[10px] font-mono opacity-80">
          {badgeText || "无预览图"}
        </span>
      </div>
    );
  }

  return (
    <div className="relative w-full h-full overflow-hidden bg-[var(--atlas-surface-subtle)]">
      {!loaded && (
        <div
          aria-hidden="true"
          className="absolute inset-0 animate-pulse bg-gradient-to-br from-[var(--atlas-surface-elevated)] via-[var(--atlas-surface-subtle)] to-[var(--atlas-surface-elevated)]"
        />
      )}
      <img
        ref={imgRef}
        src={src}
        alt={alt}
        loading={eager ? "eager" : "lazy"}
        onLoad={() => setLoaded(true)}
        onError={() => {
          setFailed(true);
          setLoaded(true);
        }}
        className={`${className} transition-opacity duration-200 ${
          loaded ? "opacity-100" : "opacity-0"
        }`}
      />
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Signature Interaction #1: Multi-Channel FOV Specimen Card + Optical Scrub-Peek
 * --------------------------------------------------------------------------- */
function FovSpecimenCard({
  fov,
  compact,
  preferredSignal,
  projectMap,
  onOpenLightbox,
  onOpenProject,
  onOpenSlides,
  onOpenAction,
}: {
  fov: OrganicFovGroup;
  compact?: boolean;
  preferredSignal?: Exclude<OrganicSignalId, "all">;
  projectMap: Map<string, ProjectSummary>;
  onOpenLightbox: (fov: OrganicFovGroup, initialChannelIdx: number) => void;
  onOpenProject: (projectId: string) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const channels = fov.channels ?? [];
  const isMulti = channels.length >= 2;
  const defaultChIdx = useMemo(() => {
    // In `按信号通道` lens, ALWAYS show the lane's matching detector channel face-up (never repeat HAADF in BF/DF or EDS!)
    if (preferredSignal) {
      const bySig = channels.findIndex((c) => c.signal === preferredSignal);
      if (bySig >= 0) return bySig;
    }
    if (!fov.primary_media_id) return 0;
    const found = channels.findIndex((c) => c.id === fov.primary_media_id);
    return found >= 0 ? found : 0;
  }, [channels, fov.primary_media_id, preferredSignal]);
  const [scrubIdx, setScrubIdx] = useState(defaultChIdx);
  const [lockedIdx, setLockedIdx] = useState<number | null>(null);
  const [scrubbing, setScrubbing] = useState(false);

  useEffect(() => {
    setScrubIdx(defaultChIdx);
    setLockedIdx(null);
  }, [defaultChIdx]);

  const activeIdx = Math.min(
    Math.max(0, lockedIdx ?? scrubIdx),
    Math.max(0, channels.length - 1)
  );
  const activeChannel = channels[activeIdx] ?? channels[0];

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!isMulti || lockedIdx !== null) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(0.999, (e.clientX - rect.left) / Math.max(1, rect.width)));
    const nextIdx = Math.floor(relX * channels.length);
    if (nextIdx !== scrubIdx) setScrubIdx(nextIdx);
    if (!scrubbing) setScrubbing(true);
  };

  const handlePointerLeave = () => {
    setScrubbing(false);
    if (lockedIdx === null) setScrubIdx(defaultChIdx);
  };

  const thumb = normalizeThumbUrl(activeChannel?.thumb_url);
  const magChip = formatMagnificationChip(fov, activeChannel);
  const sigMeta =
    ORGANIC_SIGNAL_META[activeChannel?.signal ?? fov.primary_signal] ??
    ORGANIC_SIGNAL_META.sem;
  const instrumentPill = activeChannel
    ? formatInstrumentPill(activeChannel)
    : fov.instrument_label || "";
  const cleanCap = cleanCaptionText(
    activeChannel?.inherited_caption || fov.inherited_caption
  );
  const slideProv = resolveSlideProvenance(fov, activeChannel);
  const proj = fov.project_id ? projectMap.get(fov.project_id) : null;
  const dupCount = fov.duplicate_count ?? activeChannel?.duplicate_count ?? 0;

  // R16: Deduplicate signal badges with counts (`HAADF ×6` · `EDS ×8`) instead of repeating identical tags!
  const deduplicatedSignalGroups = useMemo(() => {
    const map = new Map<
      Exclude<OrganicSignalId, "all">,
      {
        signal: Exclude<OrganicSignalId, "all">;
        indices: number[];
        sampleLabel: string;
      }
    >();
    channels.forEach((ch, idx) => {
      const sig = ch.signal || fov.primary_signal || "sem";
      const existing = map.get(sig);
      if (existing) {
        existing.indices.push(idx);
      } else {
        const meta = ORGANIC_SIGNAL_META[sig] ?? ORGANIC_SIGNAL_META.sem;
        map.set(sig, {
          signal: sig,
          indices: [idx],
          sampleLabel: ch.signal_label || meta.short,
        });
      }
    });
    return Array.from(map.values());
  }, [channels, fov.primary_signal]);

  return (
    <div className="relative group">
      {/* Borderless Luminance Stacked Specimen Plate Silhouette (Soft Shadow Layers, Zero Hard Borders!) */}
      {isMulti && (
        <>
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-2 -bottom-1.5 h-3 rounded-b-[var(--atlas-radius-md)] bg-[var(--atlas-surface-elevated)]/95 shadow-sm transition-transform duration-200 group-hover:translate-y-0.5"
          />
          {channels.length >= 3 && (
            <div
              aria-hidden="true"
              className="pointer-events-none absolute inset-x-4 -bottom-2.5 h-2.5 rounded-b-[var(--atlas-radius-md)] bg-[var(--atlas-surface-subtle)]/85 shadow-xs transition-transform duration-200 group-hover:translate-y-1"
            />
          )}
        </>
      )}

      <TiltCard
        maxTilt={3.8}
        className="relative z-10 flex flex-col"
      >
        <CornerTicks tone={isMulti ? "accent" : "muted"} />

        {/* Optical Stage with Horizontal Scrub-Peek */}
        <div
          onPointerMove={handlePointerMove}
          onPointerLeave={handlePointerLeave}
          onClick={() => onOpenLightbox(fov, activeIdx)}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onOpenLightbox(fov, activeIdx);
            }
          }}
          aria-label={`打开图片组 ${fov.title}（${channels.length} 种拍摄信号）`}
          className={`relative w-full overflow-hidden cursor-pointer select-none bg-white dark:bg-[var(--atlas-surface-elevated)] ${
            compact ? "aspect-[16/11]" : "aspect-[4/3]"
          }`}
        >
          <OpticalThumbnail
            src={thumb}
            alt={activeChannel?.name || fov.title}
            badgeText={activeChannel?.format || fov.modality}
            className="w-full h-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
          />

          {/* Top-Left Live Signal Channel Badge */}
          <span
            className="absolute top-2 left-2 px-1.5 py-0.5 rounded font-mono text-[10px] font-semibold bg-slate-950/82 text-white border border-white/15 backdrop-blur-xs inline-flex items-center gap-1"
          >
            <span
              className="w-1.5 h-1.5 rounded-full"
              style={{ backgroundColor: sigMeta.colorVar }}
            />
            <span>{activeChannel?.signal_label || sigMeta.short}</span>
          </span>

          {/* Top-Right Scale / Channel Counter Chip */}
          <div className="absolute top-2 right-2 flex items-center gap-1">
            {magChip && (
              <span className="px-1.5 py-0.5 rounded font-mono text-[9.5px] bg-slate-950/80 text-slate-100 border border-white/12 tabular-nums">
                {magChip}
              </span>
            )}
            {isMulti && (
              <span className="px-1.5 py-0.5 rounded font-mono text-[9.5px] font-semibold bg-teal-500/90 text-slate-950 tabular-nums">
                {activeIdx + 1}/{channels.length}
              </span>
            )}
          </div>

          {/* Optical Calibration Scrub-Rail along bottom edge on multi-channel cards */}
          {isMulti && (
            <div
              className={`absolute inset-x-0 bottom-0 px-2 pt-4 pb-1.5 bg-gradient-to-t from-slate-950/85 via-slate-950/45 to-transparent transition-opacity duration-150 ${
                scrubbing || lockedIdx !== null ? "opacity-100" : "opacity-80 group-hover:opacity-100"
              }`}
            >
              <div className="flex items-center gap-1">
                {channels.map((ch, idx) => {
                  const isCur = idx === activeIdx;
                  return (
                    <span
                      key={ch.id}
                      className={`h-1 flex-1 rounded-full transition-all duration-150 ${
                        isCur ? "bg-teal-300 shadow-[0_0_6px_rgba(45,212,191,0.85)]" : "bg-white/30"
                      }`}
                    />
                  );
                })}
              </div>
              <div className="mt-1 flex items-center justify-between text-[9.5px] font-mono text-slate-200/90">
                <span className="inline-flex items-center gap-1 truncate">
                  <MoveHorizontal className="w-2.5 h-2.5 text-teal-300 shrink-0" />
                  <span>
                    {lockedIdx !== null
                      ? activeChannel?.signal_label || sigMeta.short
                      : activeChannel?.signal_label || `${channels.length} 通道`}
                  </span>
                </span>
                {activeChannel?.pixel_size_nm &&
                  !fov.is_diffraction &&
                  activeChannel.pixel_size_nm < 5_000_000 && (
                    <span className="tabular-nums shrink-0 opacity-85">
                      {activeChannel.pixel_size_nm >= 1000
                        ? `${(activeChannel.pixel_size_nm / 1000).toFixed(2)} µm/px`
                        : `${activeChannel.pixel_size_nm.toFixed(2)} nm/px`}
                    </span>
                  )}
              </div>
            </div>
          )}
        </div>

        {/* Card Metadata Body */}
        <div className={`flex-1 flex flex-col justify-between gap-2 ${compact ? "p-2.5" : "p-3"}`}>
          <div className="space-y-1.5">
            <div className="flex items-start justify-between gap-1.5">
              <button
                type="button"
                onClick={() => onOpenLightbox(fov, activeIdx)}
                className="text-left text-xs font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-accent)] line-clamp-1 flex-1"
                title={fov.title}
              >
                {fov.title}
              </button>
              {dupCount >= 1 && (
                <span
                  className="px-1.5 py-0.2 rounded text-[9.5px] font-mono bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-muted)] shrink-0"
                  title={`已自动去重合并 ${dupCount} 份字节/哈希相同副本`}
                >
                  去重+{dupCount}
                </span>
              )}
            </div>

            {/* R16: Deduplicated Interactive Signal Group Pills with Counts */}
            {isMulti && (
              <div className="flex flex-wrap items-center gap-1">
                {deduplicatedSignalGroups.map((grp) => {
                  const active = grp.indices.includes(activeIdx);
                  const meta =
                    ORGANIC_SIGNAL_META[grp.signal] ?? ORGANIC_SIGNAL_META.sem;
                  const countSuffix =
                    grp.indices.length > 1 ? ` ×${grp.indices.length}` : "";
                  return (
                    <button
                      key={grp.signal}
                      type="button"
                      onMouseEnter={() => {
                        if (lockedIdx === null && !grp.indices.includes(scrubIdx)) {
                          setScrubIdx(grp.indices[0]);
                        }
                      }}
                      onClick={(e) => {
                        e.stopPropagation();
                        const curPos = grp.indices.indexOf(activeIdx);
                        if (lockedIdx !== null && curPos >= 0) {
                          if (
                            grp.indices.length > 1 &&
                            curPos < grp.indices.length - 1
                          ) {
                            const nextIdx = grp.indices[curPos + 1];
                            setLockedIdx(nextIdx);
                            setScrubIdx(nextIdx);
                          } else {
                            setLockedIdx(null);
                          }
                        } else {
                          const targetIdx =
                            curPos >= 0
                              ? grp.indices[(curPos + 1) % grp.indices.length]
                              : grp.indices[0];
                          setLockedIdx(targetIdx);
                          setScrubIdx(targetIdx);
                        }
                      }}
                      className={`px-1.5 py-0.5 rounded text-[9.5px] font-mono tabular-nums transition-colors ${
                        active
                          ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold ring-1 ring-[var(--atlas-accent)]/50"
                          : "atlas-soft-chip text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                      }`}
                      title={`点击切换/锁定 ${grp.sampleLabel}${
                        grp.indices.length > 1
                          ? `（共 ${grp.indices.length} 张）`
                          : ""
                      }`}
                    >
                      {meta.short}
                      {countSuffix}
                    </button>
                  );
                })}
              </div>
            )}

            {/* Shortened Instrument Pill + Sample Condition */}
            {(instrumentPill || fov.sample_condition) && (
              <div className="flex flex-wrap items-center gap-1">
                {fov.sample_condition && (
                  <span className="px-1.5 py-0.5 rounded text-[9.5px] font-medium bg-[var(--atlas-accent-soft)]/60 text-[var(--atlas-accent)] truncate max-w-[140px]">
                    {fov.sample_condition}
                  </span>
                )}
                {instrumentPill && (
                  <span className="atlas-soft-chip inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9.5px] font-mono text-[var(--atlas-ink-secondary)] truncate max-w-full">
                    <ApertureReticleIcon size={11} />
                    <span className="truncate">{instrumentPill}</span>
                  </span>
                )}
              </div>
            )}

            {/* Inherited PPT Caption + Direct Slide Jump Pill */}
            {slideProv ? (
              <button
                type="button"
                onMouseEnter={(e) =>
                  triggerUniversalPeek(
                    {
                      fileId: slideProv.fileId,
                      name: slideProv.label,
                      ext: ".pptx",
                      slideNo: slideProv.slideNo,
                      projectId: fov.project_id,
                      projectName: proj?.name,
                      humanSummary: cleanCap || slideProv.label,
                    },
                    e.currentTarget
                  )
                }
                onMouseLeave={() => scheduleDismissUniversalPeek()}
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenSlides(slideProv.fileId, slideProv.slideNo, slideProv.label);
                }}
                className="w-full text-left flex items-center gap-1.5 rounded px-2 py-1 bg-[var(--atlas-orbit-soft)]/55 border border-[var(--atlas-orbit)]/30 hover:border-[var(--atlas-orbit)] text-[10px] text-[var(--atlas-ink)] transition-colors"
              >
                <FileTypeGlyph name={slideProv.label} ext=".pptx" size={13} />
                <span className="truncate font-medium">{slideProv.label}</span>
              </button>
            ) : cleanCap ? (
              <div
                className="flex items-start gap-1 rounded px-2 py-1 bg-[var(--atlas-orbit-soft)]/50 text-[10px] text-[var(--atlas-ink)]"
                title={cleanCap}
              >
                <Tag className="w-3 h-3 text-[var(--atlas-orbit)] shrink-0 mt-0.5" />
                <span className="line-clamp-1">{cleanCap}</span>
              </div>
            ) : null}
          </div>

          {/* Card Footer: Project Link + Quick OS Actions */}
          <div className="pt-2 flex items-center justify-between gap-2 text-[10.5px] text-[var(--atlas-ink-muted)]">
            {proj ? (
              <button
                type="button"
                onClick={() => onOpenProject(proj.id)}
                className="inline-flex items-center gap-1 text-[var(--atlas-accent)] hover:underline truncate"
              >
                <Hexagon className="w-2.5 h-2.5 shrink-0" />
                <span className="truncate">{proj.short_label || proj.name}</span>
              </button>
            ) : (
              <span className="font-mono tabular-nums truncate">
                {activeChannel ? formatBytes(activeChannel.size_bytes) : fov.modality}
              </span>
            )}
            {activeChannel && (
              <div className="flex items-center gap-1 shrink-0">
                <CopyPathButton
                  absPath={activeChannel.abs_path}
                  relPath={activeChannel.rel_path}
                  fileId={activeChannel.file_id}
                  mediaId={activeChannel.id}
                  fileName={activeChannel.name}
                  workspaceId={activeChannel.workspace_id}
                  projectId={fov.project_id}
                  iconOnly
                  className="!w-6 !h-6 !p-0"
                />
                <IconActionBtn
                  size="xs"
                  icon={<ExternalLink className="w-3 h-3" />}
                  label="打开原图"
                  onClick={() => onOpenAction("default_app", { path: activeChannel.abs_path })}
                />
              </div>
            )}
          </div>
        </div>
      </TiltCard>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Signature Interaction #2: High-Density Riffle Filmstrip Stack Card (纸牌栈搓牌偷看)
 * Uses Frameless Dual-Edge Luminous Aura to feel airy and kinetic!
 * --------------------------------------------------------------------------- */
function RiffleFilmstripStackCard({
  hiddenFovs,
  compact,
  onExpand,
}: {
  hiddenFovs: OrganicFovGroup[];
  compact?: boolean;
  onExpand: () => void;
}) {
  const [riffleIdx, setRiffleIdx] = useState(0);
  const [hovering, setHovering] = useState(false);

  const cur = hiddenFovs[Math.min(riffleIdx, Math.max(0, hiddenFovs.length - 1))];
  const curChannel = cur?.channels?.find((c) => Boolean(c.thumb_url)) ?? cur?.channels?.[0];
  const thumb = normalizeThumbUrl(curChannel?.thumb_url || cur?.primary_thumb_url);
  const mag = cur ? formatMagnificationChip(cur, curChannel) : "";

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = Math.max(0, Math.min(0.999, (e.clientX - rect.left) / Math.max(1, rect.width)));
    const nextIdx = Math.floor(relX * hiddenFovs.length);
    if (nextIdx !== riffleIdx) setRiffleIdx(nextIdx);
    if (!hovering) setHovering(true);
  };

  return (
    <div className="relative group">
      {/* 3-Layer Stacked Card Silhouette */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-2 -bottom-1.5 h-full rounded-[var(--atlas-radius-md)] border border-[var(--atlas-accent)]/35 bg-[var(--atlas-surface-elevated)]/85 translate-y-1.5 rotate-[1.4deg] transition-transform duration-200 group-hover:rotate-[2.4deg] group-hover:translate-y-2"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-3.5 -bottom-2.5 h-full rounded-[var(--atlas-radius-md)] border border-[var(--atlas-orbit)]/30 bg-[var(--atlas-surface-subtle)]/75 translate-y-2.5 -rotate-[1.6deg] transition-transform duration-200 group-hover:-rotate-[2.6deg] group-hover:translate-y-3"
      />

      <div
        role="button"
        tabIndex={0}
        onClick={onExpand}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onExpand();
          }
        }}
        onPointerMove={handlePointerMove}
        onPointerLeave={() => {
          setHovering(false);
          setRiffleIdx(0);
        }}
        className="relative z-10 h-full rounded-[var(--atlas-radius-md)] overflow-hidden cursor-pointer flex flex-col bg-[var(--atlas-surface)]/92 backdrop-blur-md shadow-[0_12px_32px_-16px_rgba(14,165,164,0.45)] transition-transform duration-200 hover:-translate-y-[2px]"
      >
        {/* Frameless Dual-Edge Luminous Vertical Light-Veils */}
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-2 left-0 w-[1.5px] bg-gradient-to-b from-transparent via-[var(--atlas-accent)]/75 to-transparent z-20"
        />
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-2 right-0 w-[1.5px] bg-gradient-to-b from-transparent via-[var(--atlas-accent)]/75 to-transparent z-20"
        />

        <div
          className={`relative w-full overflow-hidden bg-white dark:bg-[var(--atlas-surface-elevated)] ${
            compact ? "aspect-[16/11]" : "aspect-[4/3]"
          }`}
        >
          <OpticalThumbnail
            src={thumb}
            alt={cur?.title || "更多实验图"}
            eager
            className="w-full h-full object-cover"
          />
          <div className="absolute inset-0 bg-gradient-to-t from-slate-950/90 via-slate-950/35 to-slate-950/20" />

          <span className="absolute top-2 left-2 px-2 py-0.5 rounded-full font-mono text-[10px] font-semibold bg-teal-400/92 text-slate-950 shadow-sm tabular-nums">
            +{hiddenFovs.length} 组
          </span>

          {mag && (
            <span className="absolute top-2 right-2 px-1.5 py-0.5 rounded font-mono text-[9.5px] bg-slate-950/75 text-slate-100 tabular-nums">
              {mag}
            </span>
          )}

          {/* Riffle Progress Bar + Live Title */}
          <div className="absolute inset-x-2.5 bottom-2 space-y-1">
            <div className="flex items-center justify-between text-[10px] font-mono text-teal-200 tabular-nums">
              <span className="truncate max-w-[72%]">{cur?.title || "同条件图片"}</span>
              <span>
                {riffleIdx + 1}/{hiddenFovs.length}
              </span>
            </div>
            <div className="h-1 w-full rounded-full bg-white/25 overflow-hidden">
              <div
                className="h-full rounded-full bg-teal-300 transition-all duration-75"
                style={{
                  width: `${((riffleIdx + 1) / Math.max(1, hiddenFovs.length)) * 100}%`,
                }}
              />
            </div>
          </div>
        </div>

        <div className="p-3 flex-1 flex flex-col items-center justify-center text-center">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-accent)]">
            <Layers className="w-3.5 h-3.5" />
            <span>展开其余 {hiddenFovs.length} 组图片</span>
          </div>
        </div>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Signature Interaction #3: Multi-Channel Split-Curtain Optical Lightbox
 * --------------------------------------------------------------------------- */
export function OpticalSplitLightbox({
  fov,
  initialChannelIdx = 0,
  sameSampleFovs = [],
  projectMap,
  theme = "light",
  onClose,
  onSelectFov,
  onOpenProject,
  onOpenSlides,
  onOpenAction,
}: {
  fov: OrganicFovGroup | null;
  initialChannelIdx?: number;
  sameSampleFovs?: OrganicFovGroup[];
  projectMap: Map<string, ProjectSummary>;
  theme?: ThemeMode;
  onClose: () => void;
  onSelectFov?: (nextFov: OrganicFovGroup) => void;
  onOpenProject: (projectId: string) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const channels = fov?.channels ?? [];
  const canSplit = channels.length >= 2;

  const [activeIdx, setActiveIdx] = useState(initialChannelIdx);
  const [splitMode, setSplitMode] = useState(false);
  const [leftIdx, setLeftIdx] = useState(0);
  const [rightIdx, setRightIdx] = useState(1);
  const [splitPct, setSplitPct] = useState(50);
  const [draggingDivider, setDraggingDivider] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!fov) return;
    const chs = fov.channels ?? [];
    const safeIdx = Math.min(initialChannelIdx, Math.max(0, chs.length - 1));
    setActiveIdx(safeIdx);
    setSplitMode(false);
    setSplitPct(50);
    setLeftIdx(0);
    // In `related_cross_space` FOVs (e.g. real-space HRTEM + reciprocal FFT/SAED), pair Left real-space with FIRST reciprocal channel!
    const isRecipCh = (c: OrganicChannelAsset) =>
      c.coordinate_space === "reciprocal_space" ||
      c.signal === "saed" ||
      Boolean(c.is_diffraction) ||
      isDiffractionMedia(c).isDiffraction;
    const leftIsRecip = chs[0] ? isRecipCh(chs[0]) : false;
    const crossSpaceIdx = chs.findIndex((c, i) => i > 0 && isRecipCh(c) !== leftIsRecip);
    const contrastIdx = chs.findIndex(
      (c, i) => i > 0 && (c.signal === "eds" || c.signal === "overlay")
    );
    const defaultRight =
      crossSpaceIdx > 0
        ? crossSpaceIdx
        : contrastIdx > 0
          ? contrastIdx
          : Math.min(1, Math.max(0, chs.length - 1));
    setRightIdx(defaultRight);
  }, [fov, initialChannelIdx]);

  useEffect(() => {
    if (!fov) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      } else if (splitMode && e.key === "ArrowLeft") {
        setSplitPct((p) => Math.max(5, p - 4));
      } else if (splitMode && e.key === "ArrowRight") {
        setSplitPct((p) => Math.min(95, p + 4));
      } else if (!splitMode && channels.length > 1 && e.key === "ArrowLeft") {
        setActiveIdx((i) => (i - 1 + channels.length) % channels.length);
      } else if (!splitMode && channels.length > 1 && e.key === "ArrowRight") {
        setActiveIdx((i) => (i + 1) % channels.length);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [fov, onClose, splitMode, channels.length]);

  const updateDividerFromClientX = useCallback((clientX: number) => {
    const el = stageRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const pct = ((clientX - rect.left) / Math.max(1, rect.width)) * 100;
    setSplitPct(Math.max(4, Math.min(96, pct)));
  }, []);

  const activeChannel = channels[activeIdx] ?? channels[0] ?? null;
  const leftChannel = channels[leftIdx] ?? channels[0] ?? null;
  const rightChannel = channels[rightIdx] ?? channels[Math.min(1, channels.length - 1)] ?? null;
  const [experimentalOverlay, setExperimentalOverlay] = useState(false);
  const [occurrencesOpen, setOccurrencesOpen] = useState(false);

  useEffect(() => {
    setExperimentalOverlay(false);
    setOccurrencesOpen(false);
  }, [fov, leftIdx, rightIdx]);

  // 3-Tier Scientific Registration Gate (NEVER label uncalibrated pairs "像素级比对", NEVER split-curtain real vs reciprocal!)
  const pairComparison = useMemo(() => {
    if (!fov || !leftChannel || !rightChannel || channels.length < 2) {
      return {
        tier: "candidate_same_fov" as const,
        reason: "",
        scaleLabel: "",
      };
    }
    const isRecip = (c: OrganicChannelAsset) =>
      c.coordinate_space === "reciprocal_space" ||
      c.signal === "saed" ||
      Boolean(c.is_diffraction) ||
      isDiffractionMedia(c).isDiffraction;

    const leftRecip = isRecip(leftChannel);
    const rightRecip = isRecip(rightChannel);
    if (leftRecip !== rightRecip || fov.registration_state === "related_cross_space") {
      return {
        tier: "related_cross_space" as const,
        reason:
          fov.registration_reason ||
          "实空间显微像与倒易空间衍射图处于不同物理坐标系，采用并排关联对照视图。",
        scaleLabel: "",
      };
    }

    const formatPxScale = (nm: number | null | undefined) => {
      if (nm === null || nm === undefined || nm < 0.001 || nm > 5_000_000) return "";
      return nm >= 1000 ? `${(nm / 1000).toFixed(2)} µm/px` : `${nm.toFixed(2)} nm/px`;
    };

    // Pair-level registration verification (#130/#137 Astra §B-2):
    // Check explicit pairwise `verified_pair_ids` / `channel_registrations` FIRST so SAED or
    // uncalibrated channels inside a mixed multi-channel FOV NEVER inherit FOV-wide verified_registered!
    const hasExplicitChannelPairs =
      Array.isArray(leftChannel.verified_pair_ids) ||
      Array.isArray(rightChannel.verified_pair_ids) ||
      Array.isArray(fov.channel_registrations) ||
      Array.isArray(fov.verified_pair_ids);

    let pairExplicitlyVerified = false;
    if (Array.isArray(leftChannel.verified_pair_ids)) {
      pairExplicitlyVerified = leftChannel.verified_pair_ids.includes(rightChannel.id);
    } else if (Array.isArray(rightChannel.verified_pair_ids)) {
      pairExplicitlyVerified = rightChannel.verified_pair_ids.includes(leftChannel.id);
    } else if (Array.isArray(fov.channel_registrations)) {
      pairExplicitlyVerified = fov.channel_registrations.some((cr) => {
        const lid = cr.left_id ?? cr.leftId;
        const rid = cr.right_id ?? cr.rightId;
        return (
          Boolean(cr.verified) &&
          ((lid === leftChannel.id && rid === rightChannel.id) ||
            (lid === rightChannel.id && rid === leftChannel.id))
        );
      });
    } else if (Array.isArray(fov.verified_pair_ids)) {
      pairExplicitlyVerified = fov.verified_pair_ids.some((entry) => {
        if (Array.isArray(entry)) {
          return (
            (entry[0] === leftChannel.id && entry[1] === rightChannel.id) ||
            (entry[0] === rightChannel.id && entry[1] === leftChannel.id)
          );
        }
        return (
          entry === `${leftChannel.id}|${rightChannel.id}` ||
          entry === `${rightChannel.id}|${leftChannel.id}`
        );
      });
    }

    if (pairExplicitlyVerified || (!hasExplicitChannelPairs && fov.registration_state === "verified_registered")) {
      return {
        tier: "verified_registered" as const,
        reason: fov.registration_reason || "同源标定像元尺度与长宽比一致，支持精确拉帘比对。",
        scaleLabel: formatPxScale(leftChannel.pixel_size_nm ?? rightChannel.pixel_size_nm),
      };
    }

    if (hasExplicitChannelPairs && !pairExplicitlyVerified) {
      return {
        tier: "candidate_same_fov" as const,
        reason:
          "当前所选双通道未通过逐对像元标尺配准核验，默认采用无畸变并排对照视图。",
        scaleLabel: "",
      };
    }

    // Defensive client verification when backend hasn't populated registration_state yet
    const lNm = leftChannel.pixel_size_nm;
    const rNm = rightChannel.pixel_size_nm;
    const lRatio =
      leftChannel.width_px && leftChannel.height_px
        ? leftChannel.width_px / leftChannel.height_px
        : null;
    const rRatio =
      rightChannel.width_px && rightChannel.height_px
        ? rightChannel.width_px / rightChannel.height_px
        : null;
    const sameEmd =
      leftChannel.format?.toLowerCase().includes("emd") &&
      leftChannel.abs_path === rightChannel.abs_path;
    const scaleMatch =
      lNm && rNm && Math.abs(lNm - rNm) / Math.max(lNm, rNm) <= 0.03;
    const ratioMatch =
      lRatio && rRatio && Math.abs(lRatio - rRatio) / Math.max(lRatio, rRatio) <= 0.01;

    if (
      !leftRecip &&
      !rightRecip &&
      (sameEmd || (scaleMatch && (ratioMatch || (!lRatio && !rRatio))))
    ) {
      return {
        tier: "verified_registered" as const,
        reason: sameEmd
          ? "同一次 Velox EMD 多流同步采集，坐标空间一致。"
          : "双通道标定像元尺度差异 ≤ 3% 且画幅比例一致。",
        scaleLabel: formatPxScale(lNm ?? rNm),
      };
    }

    return {
      tier: "candidate_same_fov" as const,
      reason:
        fov.registration_reason ||
        "同一位置多张图缺少完全一致的像素标尺，默认采用左右并排对比。",
      scaleLabel: "",
    };
  }, [fov, leftChannel, rightChannel, channels.length]);

  const showSplitCurtain =
    splitMode &&
    canSplit &&
    (pairComparison.tier === "verified_registered" ||
      (pairComparison.tier === "candidate_same_fov" && experimentalOverlay));

  const showSideBySideCompare =
    splitMode && canSplit && !showSplitCurtain;

  const extraMetaEntries = useMemo(() => {
    if (!activeChannel?.instrument_meta) return [];
    return Object.entries(activeChannel.instrument_meta)
      .filter(
        ([k, v]) =>
          !HIDDEN_INSTRUMENT_META_KEYS.has(k) &&
          v !== null &&
          v !== undefined &&
          String(v).trim() !== ""
      )
      .slice(0, 12);
  }, [activeChannel]);

  const diffInfo = useMemo(
    () => (activeChannel ? isDiffractionMedia(activeChannel) : null),
    [activeChannel]
  );

  const provenanceMeta = useMemo(() => {
    if (!fov || !activeChannel) return null;
    const tier = activeChannel.provenance_tier || fov.provenance_tier || "";
    const occurrences =
      (activeChannel.occurrences && activeChannel.occurrences.length > 0
        ? activeChannel.occurrences
        : fov.occurrences) ?? [];
    const verifiedCap = cleanCaptionText(
      activeChannel.verified_caption || fov.verified_caption || ""
    );
    const contextHint = cleanCaptionText(
      activeChannel.context_hint || fov.context_hint || ""
    );
    const fallbackCap = cleanCaptionText(
      activeChannel.inherited_caption || fov.inherited_caption || ""
    );
    const tierBadges: Record<string, { label: string; tone: "verified" | "teal" | "orbit" | "slate" }> = {
      exact_embed: { label: "嵌入原图匹配", tone: "verified" },
      dhash_match: { label: "哈希视觉匹配", tone: "teal" },
      dhash_ambiguous: {
        label: `疑似同源 · 并列 ${Math.max(2, occurrences.length)} 处`,
        tone: "orbit",
      },
      sibling_log: { label: "同目录说明", tone: "teal" },
      folder_context: { label: "目录上下文", tone: "slate" },
    };
    const badge = tier ? tierBadges[tier] ?? null : null;
    const isFolderOnly = tier === "folder_context";
    return {
      tier,
      badge,
      occurrences,
      verifiedCap: verifiedCap || (!isFolderOnly ? fallbackCap : ""),
      contextHint: contextHint || (isFolderOnly ? fallbackCap : ""),
    };
  }, [fov, activeChannel]);

  const slideProv = useMemo(
    () => (fov ? resolveSlideProvenance(fov, activeChannel ?? undefined) : null),
    [fov, activeChannel]
  );

  const proj = fov?.project_id ? projectMap.get(fov.project_id) : null;

  return (
    <AnimatePresence>
      {fov && activeChannel && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`光学显微灯箱：${fov.title}`}
          data-calm-zone="true"
          className="fixed inset-0 z-[70] flex items-center justify-center p-3 sm:p-4"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/68 backdrop-blur-[3px]"
          />

          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 8 }}
            transition={{ type: "spring", stiffness: 380, damping: 32 }}
            style={{ backgroundColor: theme === "dark" ? "#0F1622" : "#FFFFFF" }}
            className="relative z-10 w-full max-w-6xl max-h-[90vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-2xl overflow-hidden grid grid-cols-1 lg:grid-cols-12"
          >
            {/* Left Optical Imaging Stage + Channel Deck Strip (Zero Letterbox Black Bars) */}
            <div className="lg:col-span-7 bg-[var(--atlas-surface-subtle)] border-b lg:border-b-0 lg:border-r border-[var(--atlas-border)] flex flex-col min-h-[340px] max-h-[90vh]">
              {/* Top Channel Deck Strip & Split-Curtain Switch */}
              <div className="px-3.5 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/85 flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  {channels.map((ch, idx) => {
                    const isCur = !splitMode && idx === activeIdx;
                    const meta = ORGANIC_SIGNAL_META[ch.signal] ?? ORGANIC_SIGNAL_META.sem;
                    return (
                      <button
                        key={ch.id}
                        type="button"
                        onClick={() => {
                          setSplitMode(false);
                          setActiveIdx(idx);
                        }}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-mono transition-all border ${
                          isCur
                            ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-ink)] font-semibold shadow-2xs"
                            : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        <span
                          className="w-1.5 h-1.5 rounded-full"
                          style={{ backgroundColor: meta.colorVar }}
                        />
                        <span>{ch.signal_label || meta.short}</span>
                      </button>
                    );
                  })}
                </div>

                {canSplit && (
                  <button
                    type="button"
                    onClick={() => {
                      setSplitMode((v) => !v);
                      setExperimentalOverlay(false);
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition-colors ${
                      splitMode
                        ? "border-[var(--atlas-orbit)] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]"
                        : "border-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)]"
                    }`}
                  >
                    <Columns2 className="w-3.5 h-3.5" />
                    <span>
                      {splitMode
                        ? "退出对照视图"
                        : pairComparison.tier === "verified_registered"
                          ? "已验证拉帘比对"
                          : pairComparison.tier === "related_cross_space"
                            ? "形貌图 ↔ 衍射花样对比"
                            : "同一位置并排对比"}
                    </span>
                  </button>
                )}
              </div>

              {/* Scientific Comparison Control Bar (3-Tier Honest Registration Gate) */}
              {splitMode && canSplit && (
                <div className="px-3.5 py-2 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)]/90 space-y-1.5 text-[11px] text-[var(--atlas-ink-secondary)]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-[var(--atlas-accent)] font-mono font-semibold">左 L:</span>
                      <select
                        aria-label="左侧对照通道"
                        value={leftIdx}
                        onChange={(e) => setLeftIdx(Number(e.target.value))}
                        className="rounded px-2 py-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      >
                        {channels.map((ch, idx) => (
                          <option key={ch.id} value={idx}>
                            {ch.signal_label || ch.name}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="flex items-center gap-2">
                      {pairComparison.tier === "verified_registered" ? (
                        <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)] border border-[var(--atlas-verified)]/35 tabular-nums">
                          已验证配准
                          {pairComparison.scaleLabel ? ` (${pairComparison.scaleLabel})` : ""} ·{" "}
                          {Math.round(splitPct)}%
                        </span>
                      ) : pairComparison.tier === "related_cross_space" ? (
                        <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/35">
                          实空间 ↔ 倒易空间并排
                        </span>
                      ) : (
                        <>
                          <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] border border-[var(--atlas-orbit)]/35">
                            {experimentalOverlay
                              ? `手动对齐对比（未标定）· ${Math.round(splitPct)}%`
                              : "同一位置并排（未标定对齐）"}
                          </span>
                          <button
                            type="button"
                            onClick={() => setExperimentalOverlay((v) => !v)}
                            className="px-2 py-0.5 rounded-full text-[10px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] hover:border-[var(--atlas-orbit)] hover:text-[var(--atlas-orbit)] transition-colors"
                          >
                            {experimentalOverlay ? "左右并排" : "重叠拉帘"}
                          </button>
                        </>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5">
                      <span className="text-[var(--atlas-orbit)] font-mono font-semibold">右 R:</span>
                      <select
                        aria-label="右侧对照通道"
                        value={rightIdx}
                        onChange={(e) => setRightIdx(Number(e.target.value))}
                        className="rounded px-2 py-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-orbit)]"
                      >
                        {channels.map((ch, idx) => (
                          <option key={ch.id} value={idx}>
                            {ch.signal_label || ch.name}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
              )}

              {/* Optical Viewport */}
              <div
                ref={stageRef}
                onPointerDown={(e) => {
                  if (!showSplitCurtain) return;
                  setDraggingDivider(true);
                  updateDividerFromClientX(e.clientX);
                  try {
                    e.currentTarget.setPointerCapture(e.pointerId);
                  } catch {
                    // Ignore InvalidStateError
                  }
                }}
                onPointerMove={(e) => {
                  if (!showSplitCurtain || !draggingDivider) return;
                  updateDividerFromClientX(e.clientX);
                }}
                onPointerUp={(e) => {
                  if (!draggingDivider) return;
                  setDraggingDivider(false);
                  try {
                    e.currentTarget.releasePointerCapture(e.pointerId);
                  } catch {
                    // Ignore
                  }
                }}
                onPointerCancel={() => setDraggingDivider(false)}
                className={`relative flex-1 min-h-[300px] flex items-center justify-center p-4 overflow-hidden select-none ${
                  showSplitCurtain ? "cursor-ew-resize" : ""
                }`}
              >
                {showSplitCurtain && leftChannel && rightChannel ? (
                  <div className="relative w-fit h-fit max-w-full max-h-[68vh] rounded-[8px] overflow-hidden shadow-xl border border-[var(--atlas-border)] bg-white flex items-center justify-center">
                    {/* Right Channel Base Layer */}
                    <img
                      src={buildHighResThumbUrl(rightChannel.thumb_url, 1024)}
                      alt={rightChannel.name}
                      draggable={false}
                      className="block max-h-[66vh] max-w-full w-auto h-auto object-contain pointer-events-none"
                    />

                    {/* Left Channel Clipped Overlay Layer */}
                    <img
                      src={buildHighResThumbUrl(leftChannel.thumb_url, 1024)}
                      alt={leftChannel.name}
                      draggable={false}
                      style={{
                        clipPath: `inset(0 ${Math.max(0, 100 - splitPct)}% 0 0)`,
                      }}
                      className="absolute inset-0 w-full h-full object-contain pointer-events-none"
                    />

                    {/* Precision Luminous Vertical Optical Divider */}
                    <div
                      style={{ left: `${splitPct}%` }}
                      className="pointer-events-none absolute inset-y-2 -translate-x-1/2 w-[2px] bg-gradient-to-b from-teal-300/30 via-teal-300 to-teal-300/30 shadow-[0_0_12px_rgba(45,212,191,0.9)]"
                    >
                      <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-7 h-7 rounded-full bg-slate-950/90 border border-teal-300 text-teal-200 flex items-center justify-center shadow-lg">
                        <MoveHorizontal className="w-3.5 h-3.5" />
                      </div>
                    </div>

                    {/* HUD Corner Labels */}
                    <span className="pointer-events-none absolute top-2 left-2 px-2 py-0.5 rounded font-mono text-[10px] bg-slate-950/85 text-teal-200 border border-teal-400/40">
                      L · {leftChannel.signal_label || leftChannel.name}
                    </span>
                    <span className="pointer-events-none absolute top-2 right-2 px-2 py-0.5 rounded font-mono text-[10px] bg-slate-950/85 text-amber-200 border border-amber-400/40">
                      R · {rightChannel.signal_label || rightChannel.name}
                    </span>
                  </div>
                ) : showSideBySideCompare && leftChannel && rightChannel ? (
                  <div className="w-full max-h-[68vh] grid grid-cols-1 sm:grid-cols-2 gap-3 items-center">
                    {[
                      { side: "L", ch: leftChannel, tone: "border-teal-400/45 text-teal-200" },
                      { side: "R", ch: rightChannel, tone: "border-amber-400/45 text-amber-200" },
                    ].map(({ side, ch, tone }) => {
                      const chDiff = isDiffractionMedia(ch);
                      const isRecip =
                        ch.coordinate_space === "reciprocal_space" || chDiff.isDiffraction;
                      return (
                        <div
                          key={`${side}-${ch.id}`}
                          className="relative flex flex-col items-center justify-center rounded-[10px] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] p-2.5 shadow-sm"
                        >
                          <img
                            src={buildHighResThumbUrl(ch.thumb_url, 1024)}
                            alt={ch.name}
                            draggable={false}
                            className="block max-h-[54vh] max-w-full w-auto h-auto object-contain rounded-[6px] bg-white border border-[var(--atlas-border)]"
                          />
                          <div className="mt-2 w-full flex flex-wrap items-center justify-between gap-1 text-[10px] font-mono tabular-nums">
                            <span className={`px-1.5 py-0.5 rounded bg-slate-950/85 border ${tone}`}>
                              {side} · {ch.signal_label || ch.name}
                            </span>
                            <span className="text-[var(--atlas-ink-secondary)]">
                              {isRecip
                                ? chDiff.cameraLengthMm
                                  ? `倒易空间 · 相机长 ${chDiff.cameraLengthMm}`
                                  : "倒易空间 (SAED/FFT)"
                                : ch.pixel_size_nm && ch.pixel_size_nm >= 0.001 && ch.pixel_size_nm <= 5_000_000
                                  ? ch.pixel_size_nm >= 1000
                                    ? `实空间 · ${(ch.pixel_size_nm / 1000).toFixed(2)} µm/px`
                                    : `实空间 · ${ch.pixel_size_nm.toFixed(2)} nm/px`
                                  : ch.magnification || "实空间（未标定像元）"}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : activeChannel.thumb_url ? (
                  <img
                    src={buildHighResThumbUrl(activeChannel.thumb_url, 1024)}
                    alt={activeChannel.name}
                    className="block max-h-[70vh] max-w-full w-auto h-auto object-contain rounded-[8px] bg-white border border-[var(--atlas-border)] shadow-xl"
                  />
                ) : (
                  <div className="text-[var(--atlas-ink-muted)] text-xs flex flex-col items-center gap-2">
                    <Microscope className="w-8 h-8 opacity-60" />
                    <span>暂无预览缩略图</span>
                  </div>
                )}

                {/* Prev / Next Channel Floating Arrows in Single View */}
                {!splitMode && channels.length > 1 && (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        setActiveIdx((i) => (i - 1 + channels.length) % channels.length)
                      }
                      aria-label="上一通道"
                      className="absolute left-3 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-slate-900/80 border border-white/15 text-white hover:border-teal-400 transition-colors"
                    >
                      <ChevronLeft className="w-4 h-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setActiveIdx((i) => (i + 1) % channels.length)}
                      aria-label="下一通道"
                      className="absolute right-3 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-slate-900/80 border border-white/15 text-white hover:border-teal-400 transition-colors"
                    >
                      <ChevronRight className="w-4 h-4" />
                    </button>
                  </>
                )}

                {/* Top-Left Modality Badge (Keeps Bottom-Left Micrograph Scale Bars 100% Unobstructed!) */}
                {!splitMode && (
                  <span className="absolute top-3 left-3 px-2 py-0.5 rounded font-mono text-[10px] uppercase bg-slate-900/85 text-slate-200 border border-white/15">
                    {activeChannel.modality} · {activeChannel.format}
                  </span>
                )}
              </div>
            </div>

            {/* Right Organic Cross-Link Telemetry Rail */}
            <div className="lg:col-span-5 flex flex-col max-h-[90vh]">
              <div className="px-4 py-3 border-b border-[var(--atlas-border)] flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <h3 className="text-sm font-semibold text-[var(--atlas-ink)] break-all">
                      {fov.title}
                    </h3>
                    {fov.sample_condition && (
                      <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                        {fov.sample_condition}
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                    {activeChannel.rel_path}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="关闭灯箱"
                  className="p-1 rounded text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)]"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="atlas-thin-scroll flex-1 overflow-y-auto p-4 space-y-4">
                {/* Vector-Icon Actions + Clickable Project Badge */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <IconActionBtn
                    tone="accent"
                    icon={<ExternalLink className="w-3.5 h-3.5" />}
                    label="打开原图"
                    onClick={() =>
                      onOpenAction("default_app", { path: activeChannel.abs_path })
                    }
                  />
                  <CopyPathButton
                    absPath={activeChannel.abs_path}
                    relPath={activeChannel.rel_path}
                    fileId={activeChannel.file_id}
                    mediaId={activeChannel.id}
                    fileName={activeChannel.name}
                    workspaceId={activeChannel.workspace_id}
                    projectId={fov.project_id}
                  />
                  {fov.project_id && (
                    <button
                      type="button"
                      onClick={() => {
                        onClose();
                        onOpenProject(fov.project_id!);
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)]"
                    >
                      <Hexagon className="w-3 h-3" />
                      {proj?.short_label || proj?.name || fov.project_name || fov.project_id}
                    </button>
                  )}
                </div>

                {/* Honest Multi-Occurrence Provenance & Caption Card (Separates Verified Caption vs Folder Context!) */}
                {(slideProv ||
                  provenanceMeta?.verifiedCap ||
                  provenanceMeta?.contextHint ||
                  (provenanceMeta?.occurrences.length ?? 0) > 0) && (
                  <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-orbit)]/40 bg-[var(--atlas-orbit-soft)]/35 p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-semibold text-[var(--atlas-ink)]">
                        <Sparkles className="w-3.5 h-3.5 text-[var(--atlas-orbit)]" />
                        <span>
                          {provenanceMeta?.verifiedCap
                            ? "PPT / 文档来源图注"
                            : "目录上下文提示"}
                        </span>
                        {provenanceMeta?.badge && (
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                              provenanceMeta.badge.tone === "verified"
                                ? "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]"
                                : provenanceMeta.badge.tone === "teal"
                                  ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                                  : provenanceMeta.badge.tone === "orbit"
                                    ? "bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]"
                                    : "bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]"
                            }`}
                          >
                            {provenanceMeta.badge.label}
                          </span>
                        )}
                      </div>
                      {slideProv && (
                        <button
                          type="button"
                          onClick={() => {
                            onClose();
                            onOpenSlides(slideProv.fileId, slideProv.slideNo, slideProv.label);
                          }}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium bg-[var(--atlas-surface)] border border-[var(--atlas-orbit)]/55 text-[var(--atlas-orbit)] hover:bg-[var(--atlas-orbit)] hover:text-white transition-colors"
                        >
                          <LanternSlideIcon size={11} />
                          <span>直达 P{slideProv.slideNo}</span>
                        </button>
                      )}
                    </div>

                    {provenanceMeta?.verifiedCap && (
                      <p className="text-xs leading-relaxed text-[var(--atlas-ink)]">
                        {provenanceMeta.verifiedCap}
                      </p>
                    )}

                    {provenanceMeta?.contextHint &&
                      provenanceMeta.contextHint !== provenanceMeta.verifiedCap && (
                        <div className="rounded px-2 py-1.5 bg-[var(--atlas-surface)]/80 border border-[var(--atlas-border)] text-[11px] text-[var(--atlas-ink-secondary)]">
                          <span className="font-medium text-[var(--atlas-ink-muted)] mr-1">
                            目录上下文：
                          </span>
                          {provenanceMeta.contextHint}
                        </div>
                      )}

                    {/* Expandable Multi-Candidate Occurrences List */}
                    {provenanceMeta && provenanceMeta.occurrences.length > 1 && (
                      <div className="pt-1 border-t border-[var(--atlas-border)]/70 space-y-1.5">
                        <button
                          type="button"
                          onClick={() => setOccurrencesOpen((v) => !v)}
                          className="text-[10.5px] font-medium text-[var(--atlas-accent)] hover:underline"
                        >
                          {occurrencesOpen
                            ? "收起全部候选出处"
                            : `展开查看全部 ${provenanceMeta.occurrences.length} 处匹配出处`}
                        </button>
                        {occurrencesOpen && (
                          <div className="space-y-1">
                            {provenanceMeta.occurrences.map((occ, idx) => {
                              const cName =
                                occ.container_name ||
                                occ.container_rel_path ||
                                occ.container_file_id;
                              return (
                                <div
                                  key={`${occ.container_file_id}-${occ.slide_number ?? idx}-${idx}`}
                                  onMouseEnter={(e) =>
                                    triggerUniversalPeek(
                                      {
                                        fileId: occ.container_file_id,
                                        name: cName,
                                        relPath: occ.container_rel_path,
                                        slideNo: occ.slide_number ?? undefined,
                                        projectId: fov.project_id,
                                        projectName: proj?.name,
                                      },
                                      e.currentTarget
                                    )
                                  }
                                  onMouseLeave={() =>
                                    scheduleDismissUniversalPeek()
                                  }
                                  className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-[var(--atlas-surface)] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] text-[10.5px] transition-colors cursor-pointer"
                                >
                                  <div className="flex items-center gap-1.5 min-w-0">
                                    <FileTypeGlyph
                                      name={cName}
                                      relPath={occ.container_rel_path}
                                      size={15}
                                    />
                                    <div className="min-w-0">
                                      <div className="font-medium text-[var(--atlas-ink)] truncate">
                                        {cName}
                                        {occ.slide_number
                                          ? ` · P${occ.slide_number}`
                                          : ""}
                                      </div>
                                      <div className="text-[9.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                                        {formatProvenanceMethod(occ.match_method)}
                                        {occ.match_distance !== null &&
                                        occ.match_distance !== undefined
                                          ? ` · Δ=${occ.match_distance}`
                                          : ""}
                                        {occ.evidence_state
                                          ? ` · ${formatProvenanceState(
                                              occ.evidence_state
                                            )}`
                                          : ""}
                                      </div>
                                    </div>
                                  </div>
                                  {occ.container_file_id && occ.slide_number && (
                                    <button
                                      type="button"
                                      onClick={() => {
                                        onClose();
                                        onOpenSlides(
                                          occ.container_file_id,
                                          occ.slide_number ?? 1,
                                          occ.container_name || undefined
                                        );
                                      }}
                                      className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:underline shrink-0"
                                    >
                                      查看
                                    </button>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* Same-Sample Scale Ladder Strip (Step Up/Down Magnification!) */}
                {sameSampleFovs.length > 1 && onSelectFov && (
                  <div className="space-y-1.5">
                    <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                      同样品倍率序列
                    </div>
                    <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                      {sameSampleFovs.slice(0, 12).map((stepFov) => {
                        const isCur = stepFov.fov_key === fov.fov_key;
                        const stepMag =
                          formatMagnificationChip(stepFov, stepFov.channels[0]) ||
                          ORGANIC_SIGNAL_META[stepFov.primary_signal]?.short ||
                          stepFov.modality;
                        const stepThumb = normalizeThumbUrl(stepFov.channels[0]?.thumb_url);
                        return (
                          <button
                            key={stepFov.fov_key}
                            type="button"
                            onClick={() => onSelectFov(stepFov)}
                            className={`shrink-0 w-20 rounded-[var(--atlas-radius-sm)] border overflow-hidden text-left transition-all ${
                              isCur
                                ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-accent)]/60 opacity-80 hover:opacity-100"
                            }`}
                          >
                            <div className="h-11 bg-white dark:bg-[var(--atlas-surface-elevated)]">
                              <OpticalThumbnail
                                src={stepThumb}
                                alt={stepFov.title}
                                className="w-full h-full object-cover"
                              />
                            </div>
                            <div className="px-1.5 py-1 bg-[var(--atlas-surface-elevated)] font-mono text-[9.5px] text-[var(--atlas-ink)] truncate tabular-nums">
                              {stepMag}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Native Instrument Telemetry Grid (100% Chinese Velox EMD + TIFF + EBSD!) */}
                <div className="space-y-2">
                  <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                    仪器标定参数
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-xs tabular-nums">
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">仪器型号</div>
                      <div className="font-medium text-[var(--atlas-ink)] truncate">
                        {dedupeVendorModel(
                          activeChannel.instrument_vendor,
                          activeChannel.instrument_model
                        ) || "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">
                        {diffInfo?.isDiffraction ? "成像模式" : "放大倍率"}
                      </div>
                      <div className="font-mono font-medium text-[var(--atlas-ink)]">
                        {diffInfo?.isDiffraction
                          ? diffInfo.cameraLengthMm
                            ? `SAED 衍射 · ${diffInfo.cameraLengthMm}`
                            : "SAED 衍射"
                          : formatMagnification(activeChannel.magnification || fov.magnification) ||
                            activeChannel.magnification ||
                            fov.magnification ||
                            "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">加速电压</div>
                      <div className="font-mono font-medium text-[var(--atlas-ink)]">
                        {activeChannel.accelerating_kv !== null
                          ? `${activeChannel.accelerating_kv} kV`
                          : "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">
                        {diffInfo?.isDiffraction ? "倒易空间" : "像素标尺"}
                      </div>
                      <div className="font-mono font-medium text-[var(--atlas-ink)]">
                        {diffInfo?.isDiffraction
                          ? "衍射空间（倒易晶格）"
                          : activeChannel.pixel_size_nm !== null &&
                              activeChannel.pixel_size_nm >= 0.001 &&
                              activeChannel.pixel_size_nm <= 5_000_000
                            ? activeChannel.pixel_size_nm >= 1000
                              ? `${(activeChannel.pixel_size_nm / 1000).toFixed(2)} µm/px`
                              : `${activeChannel.pixel_size_nm.toFixed(2)} nm/px`
                            : "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">分辨率 / 大小</div>
                      <div className="font-mono text-[11px] text-[var(--atlas-ink)]">
                        {activeChannel.width_px && activeChannel.height_px
                          ? `${activeChannel.width_px}×${activeChannel.height_px}`
                          : "—"}{" "}
                        · {formatBytes(activeChannel.size_bytes)}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">信号通道 / 探测器</div>
                      <div className="font-mono text-[11px] text-[var(--atlas-ink)] truncate">
                        {activeChannel.signal_label || activeChannel.detector || "—"}
                      </div>
                    </div>
                    {(activeChannel.selected_stream_path || fov.selected_stream_path) && (
                      <div className="col-span-2 p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                        <div className="text-[10px] text-[var(--atlas-ink-muted)]">
                          数据流路径
                        </div>
                        <div
                          className="font-mono text-[10.5px] text-[var(--atlas-ink)] truncate"
                          title={activeChannel.selected_stream_path || fov.selected_stream_path || ""}
                        >
                          {activeChannel.selected_stream_path || fov.selected_stream_path}
                        </div>
                      </div>
                    )}
                  </div>

                  {extraMetaEntries.length > 0 && (
                    <div className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] p-2.5 space-y-1 text-[11px]">
                      {extraMetaEntries.map(([k, v]) => {
                        const zhKey = INSTRUMENT_META_LABELS[k] ?? k;
                        const valStr = formatInstrumentMetaValue(k, v);
                        return (
                          <div key={k} className="flex items-center justify-between gap-2">
                            <span className="text-[var(--atlas-ink-muted)] truncate">
                              {zhKey}
                            </span>
                            <span className="font-mono text-[var(--atlas-ink-secondary)] truncate max-w-[210px]">
                              {valStr}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}

/* ---------------------------------------------------------------------------
 * Reusable Scientific Organic Microscopy Engine (`OrganicMicroscopyDeck`)
 * Works in full-screen `显微图与PPT` AND embedded compact inside `ProjectDrawer`!
 * --------------------------------------------------------------------------- */
interface OrganicMicroscopyDeckProps {
  scope?: "global" | "project";
  projectId?: string;
  includeChildren?: boolean;
  compact?: boolean;
  theme?: ThemeMode;
  allProjects: ProjectSummary[];
  query?: string;
  hasCaptionOnly?: boolean;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onExpandFullscreen?: (projectId: string) => void;
  onStatsChange?: (stats: {
    totalAssets: number;
    totalFovs: number;
    signalCounts: Record<string, number>;
  }) => void;
}

export function OrganicMicroscopyDeck({
  scope = "global",
  projectId = "",
  includeChildren = true,
  compact = false,
  theme = "light",
  allProjects,
  query = "",
  hasCaptionOnly = false,
  onOpenProject,
  onOpenAction,
  onOpenSlides,
  onExpandFullscreen,
  onStatsChange,
}: OrganicMicroscopyDeckProps) {
  const [lens, setLens] = useState<OrganicLensMode>("fov");
  const [signalFilter, setSignalFilter] = useState<OrganicSignalId>("all");
  const [data, setData] = useState<OrganicMediaResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});

  const microHistoryRef = useRef({ lens, signalFilter, expandedGroups });
  microHistoryRef.current = { lens, signalFilter, expandedGroups };

  useEffect(() => {
    if (scope !== "global") return;
    return registerUiStateProvider("organicMicroscopy", {
      capture: () => ({ ...microHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof microHistoryRef.current>;
        if (
          snap.lens === "fov" ||
          snap.lens === "signal" ||
          snap.lens === "project_scale"
        ) {
          setLens(snap.lens);
        }
        if (typeof snap.signalFilter === "string") {
          setSignalFilter(snap.signalFilter as OrganicSignalId);
        }
        if (snap.expandedGroups && typeof snap.expandedGroups === "object") {
          setExpandedGroups(snap.expandedGroups);
        }
      },
    });
  }, [scope]);
  const [lightboxState, setLightboxState] = useState<{
    fov: OrganicFovGroup;
    initialChannelIdx: number;
    siblings: OrganicFovGroup[];
  } | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  const fetchOrganic = useCallback(async () => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const res = await atlasApi.getOrganicMedia(
        {
          project_id: projectId || undefined,
          include_children: includeChildren,
          q: query.trim() || undefined,
          signal: signalFilter,
          has_caption: hasCaptionOnly,
          limit_fovs: compact ? 48 : 96,
          offset: 0,
        },
        ctrl.signal
      );
      if (ctrl.signal.aborted) return;
      setData(res);
      onStatsChange?.({
        totalAssets: res.total_assets,
        totalFovs: res.total_fovs,
        signalCounts: res.signal_counts ?? {},
      });
    } catch (err) {
      if (ctrl.signal.aborted) return;
      // Graceful fallback to legacy /api/media if /api/media/organic is not restarted yet
      try {
        const legacy = await atlasApi.getMedia(
          {
            project_id: projectId || undefined,
            q: query.trim() || undefined,
            has_caption: hasCaptionOnly,
            limit: compact ? 24 : 48,
          },
          ctrl.signal
        );
        if (ctrl.signal.aborted) return;
        const synth = buildFallbackOrganicResponse(legacy.items, projectMap);
        setData(synth);
        onStatsChange?.({
          totalAssets: legacy.total,
          totalFovs: synth.total_fovs,
          signalCounts: synth.signal_counts,
        });
      } catch {
        setError(err instanceof Error ? err.message : "加载电镜与实验图失败");
      }
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  }, [
    projectId,
    includeChildren,
    query,
    signalFilter,
    hasCaptionOnly,
    compact,
    onStatsChange,
    projectMap,
  ]);

  useEffect(() => {
    const timer = window.setTimeout(() => void fetchOrganic(), 120);
    return () => window.clearTimeout(timer);
  }, [fetchOrganic]);

  const fovGroups = data?.fov_groups ?? [];
  const signalCounts = data?.signal_counts ?? {};

  // Build Signal Channel Lanes (for `按信号通道 Signal` lens)
  const signalLanes = useMemo(() => {
    const buckets = new Map<Exclude<OrganicSignalId, "all">, OrganicFovGroup[]>();
    for (const fov of fovGroups) {
      const seenSignals = new Set<Exclude<OrganicSignalId, "all">>();
      for (const ch of fov.channels) {
        if (ch.signal) seenSignals.add(ch.signal);
      }
      if (seenSignals.size === 0 && fov.primary_signal) {
        seenSignals.add(fov.primary_signal);
      }
      for (const sig of seenSignals) {
        const arr = buckets.get(sig) ?? [];
        arr.push(fov);
        buckets.set(sig, arr);
      }
    }
    return SIGNAL_ORDER.filter((sig) => (buckets.get(sig)?.length ?? 0) > 0).map((sig) => ({
      signal: sig,
      meta: ORGANIC_SIGNAL_META[sig],
      fovs: buckets.get(sig) ?? [],
    }));
  }, [fovGroups]);

  // Normalize Project × Sample Scale Stacks (supports backend `sample_stacks` with `fovs` OR `fov_keys`, or client grouping!)
  const normalizedStacks = useMemo(() => {
    const fovByKey = new Map(fovGroups.map((f) => [f.fov_key, f]));
    const rawStacks = data?.sample_stacks ?? [];
    if (rawStacks.length > 0) {
      const resolved: Array<{
        key: string;
        projectId: string | null;
        projectName: string;
        sampleCondition: string;
        scaleLabels: string[];
        fovs: OrganicFovGroup[];
      }> = [];
      for (let i = 0; i < rawStacks.length; i += 1) {
        const st: OrganicSampleStack = rawStacks[i];
        const fovs =
          st.fovs && st.fovs.length > 0
            ? st.fovs
            : (st.fov_keys ?? [])
                .map((k) => fovByKey.get(k))
                .filter((x): x is OrganicFovGroup => Boolean(x));
        if (fovs.length === 0) continue;
        const sortedFovs = [...fovs].sort(
          (a, b) => (a.magnification_num ?? 0) - (b.magnification_num ?? 0)
        );
        const ladderLabels =
          st.scale_ladder && st.scale_ladder.length > 0
            ? st.scale_ladder
                .map((x) => (typeof x === "string" ? x : x.label || ""))
                .filter(Boolean)
            : Array.from(
                new Set(
                  sortedFovs
                    .map((f) => formatMagnificationChip(f, f.channels[0]))
                    .filter(Boolean)
                )
              );
        resolved.push({
          key: st.stack_key || `${st.project_id || "none"}-${st.sample_condition}-${i}`,
          projectId: st.project_id,
          projectName:
            st.project_name ||
            (st.project_id ? projectMap.get(st.project_id)?.short_label : null) ||
            "科研影像",
          sampleCondition: st.sample_condition || "常规条件",
          scaleLabels: ladderLabels,
          fovs: sortedFovs,
        });
      }
      if (resolved.length > 0) return resolved;
    }

    // Client fallback clustering by project + sample_condition
    const map = new Map<string, OrganicFovGroup[]>();
    for (const fov of fovGroups) {
      const cond = fov.sample_condition || "常规样品";
      const k = `${fov.project_id || "none"}::${cond}`;
      const list = map.get(k) ?? [];
      list.push(fov);
      map.set(k, list);
    }
    return Array.from(map.entries())
      .map(([k, fovs]) => {
        const first = fovs[0];
        const sortedFovs = [...fovs].sort(
          (a, b) => (a.magnification_num ?? 0) - (b.magnification_num ?? 0)
        );
        const proj = first.project_id ? projectMap.get(first.project_id) : null;
        return {
          key: k,
          projectId: first.project_id,
          projectName: proj?.short_label || proj?.name || first.project_name || "科研影像",
          sampleCondition: first.sample_condition || "常规样品",
          scaleLabels: Array.from(
            new Set(
              sortedFovs
                .map((f) => formatMagnificationChip(f, f.channels[0]))
                .filter(Boolean)
            )
          ),
          fovs: sortedFovs,
        };
      })
      .sort((a, b) => b.fovs.length - a.fovs.length);
  }, [data, fovGroups, projectMap]);

  const openFovLightbox = useCallback(
    (fov: OrganicFovGroup, initialIdx = 0, siblings?: OrganicFovGroup[]) => {
      const related =
        siblings ??
        fovGroups
          .filter(
            (other) =>
              other.project_id === fov.project_id &&
              (fov.sample_condition
                ? other.sample_condition === fov.sample_condition
                : true)
          )
          .sort((a, b) => (a.magnification_num ?? 0) - (b.magnification_num ?? 0));
      setLightboxState({
        fov,
        initialChannelIdx: initialIdx,
        siblings: related.length > 1 ? related : [fov],
      });
    },
    [fovGroups]
  );

  const visibleSignals = useMemo(
    () =>
      SIGNAL_ORDER.filter(
        (sig) => (signalCounts[sig] ?? 0) > 0 || sig === signalFilter
      ),
    [signalCounts, signalFilter]
  );

  // 4-Column Grid Symmetry: fold at 3+1=4 (or 7+1=8) so EVERY row fills symmetrically with zero orphan gaps!
  const foldThreshold = compact ? 4 : 4;
  const gridColsCls = compact
    ? "grid-cols-1 sm:grid-cols-2 gap-3"
    : "grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3.5";

  return (
    <div className="space-y-3.5">
      {/* Control Strip: Three-Lens Mechanical Detent Switcher + Telemetry + Optional Fullscreen CTA */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <DetentSwitch<OrganicLensMode>
            layoutId={`organic-media-lens-${scope}-${projectId || "all"}`}
            size="xs"
            ariaLabel="显微组织视角切换"
            value={lens}
            onChange={setLens}
            options={[
              {
                id: "fov",
                label: "同一位置多张图",
                accentTone: "accent",
              },
              {
                id: "signal",
                label: "按拍摄信号",
                accentTone: "verified",
              },
              {
                id: "project_scale",
                label: "按项目与倍数",
                accentTone: "orbit",
              },
            ]}
          />

          {data && (
            <span className="text-[11px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
              {formatNumber(data.total_fovs)} 组位置 · {formatNumber(data.total_assets)} 张图
              {data.deduped_count && data.deduped_count > 0
                ? ` · 已去重 ${formatNumber(data.deduped_count)}`
                : ""}
            </span>
          )}
        </div>

        {scope === "project" && projectId && onExpandFullscreen && (
          <IconActionBtn
            tone="accent"
            icon={<Maximize2 className="w-3.5 h-3.5" />}
            label="全屏打开显微图库"
            onClick={() => onExpandFullscreen(projectId)}
          />
        )}
      </div>

      {/* Signal Channel Filter Pills */}
      {visibleSignals.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setSignalFilter("all")}
            className={`px-2.5 py-1 rounded-full text-[11px] border transition-colors ${
              signalFilter === "all"
                ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
            }`}
          >
            全部信号
          </button>
          {visibleSignals.map((sig) => {
            const meta = ORGANIC_SIGNAL_META[sig];
            const active = signalFilter === sig;
            const cnt = signalCounts[sig] ?? 0;
            return (
              <button
                key={sig}
                type="button"
                onClick={() => setSignalFilter((prev) => (prev === sig ? "all" : sig))}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] border transition-colors tabular-nums ${
                  active
                    ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-ink)] font-semibold"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-border-strong)]"
                }`}
              >
                <span
                  className="w-1.5 h-1.5 rounded-full"
                  style={{ backgroundColor: meta.colorVar }}
                />
                <span>{meta.short}</span>
                {cnt > 0 && (
                  <span className="font-mono text-[10px] opacity-75">
                    {formatNumber(cnt)}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      {error && (
        <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] p-3 text-xs text-[var(--atlas-danger)]">
          {error}
        </div>
      )}

      {/* Main Content Stage */}
      {loading && fovGroups.length === 0 ? (
        <GeometricSkeleton rows={compact ? 2 : 4} />
      ) : fovGroups.length === 0 ? (
        <EmptyGeometry
          title="当前筛选条件下暂无电镜与实验图"
          subtitle="可切换上方拍摄信号或清空搜索词，查看全部 TEM / SEM / OM / EBSD 与数据图表。"
        />
      ) : lens === "fov" ? (
        /* Lens 1: Multi-Channel FOV Specimen Stack Grid */
        <div className={`grid ${gridColsCls}`}>
          {fovGroups.map((fov) => (
            <FovSpecimenCard
              key={fov.fov_key}
              fov={fov}
              compact={compact}
              projectMap={projectMap}
              onOpenLightbox={(f, idx) => openFovLightbox(f, idx)}
              onOpenProject={onOpenProject}
              onOpenSlides={onOpenSlides}
              onOpenAction={onOpenAction}
            />
          ))}
        </div>
      ) : lens === "signal" ? (
        /* Lens 2: Signal Channel Horizontal Lanes (with Riffle Filmstrip Stack for >6 FOVs!) */
        <div className="space-y-5">
          {signalLanes.map((lane) => {
            const expanded = Boolean(expandedGroups[`sig:${lane.signal}`]);
            const shouldFold = !expanded && lane.fovs.length > foldThreshold;
            const shown = shouldFold ? lane.fovs.slice(0, foldThreshold - 1) : lane.fovs;
            const hidden = shouldFold ? lane.fovs.slice(foldThreshold - 1) : [];

            return (
              <section key={lane.signal} className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className="w-2.5 h-2.5 rounded-full"
                      style={{ backgroundColor: lane.meta.colorVar }}
                    />
                    <h3 className="text-xs font-semibold text-[var(--atlas-ink)]">
                      {lane.meta.label}
                    </h3>
                    <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-muted)] tabular-nums">
                      {lane.fovs.length} 组
                    </span>
                  </div>
                  {expanded && lane.fovs.length > foldThreshold && (
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedGroups((prev) => ({
                          ...prev,
                          [`sig:${lane.signal}`]: false,
                        }))
                      }
                      className="text-[11px] text-[var(--atlas-accent)] hover:underline"
                    >
                      收起更多图片
                    </button>
                  )}
                </div>

                <div className={`grid ${gridColsCls}`}>
                  {shown.map((fov) => (
                    <FovSpecimenCard
                      key={`${lane.signal}-${fov.fov_key}`}
                      fov={fov}
                      compact={compact}
                      preferredSignal={lane.signal}
                      projectMap={projectMap}
                      onOpenLightbox={(f, idx) => openFovLightbox(f, idx, lane.fovs)}
                      onOpenProject={onOpenProject}
                      onOpenSlides={onOpenSlides}
                      onOpenAction={onOpenAction}
                    />
                  ))}
                  {hidden.length > 0 && (
                    <RiffleFilmstripStackCard
                      hiddenFovs={hidden}
                      compact={compact}
                      onExpand={() =>
                        setExpandedGroups((prev) => ({
                          ...prev,
                          [`sig:${lane.signal}`]: true,
                        }))
                      }
                    />
                  )}
                </div>
              </section>
            );
          })}
        </div>
      ) : (
        /* Lens 3: Project × Specimen Condition + Physical Magnification Scale Ladder! */
        <div className="space-y-5">
          {normalizedStacks.map((stack) => {
            const expanded = Boolean(expandedGroups[`stack:${stack.key}`]);
            const shouldFold = !expanded && stack.fovs.length > foldThreshold;
            const shown = shouldFold ? stack.fovs.slice(0, foldThreshold - 1) : stack.fovs;
            const hidden = shouldFold ? stack.fovs.slice(foldThreshold - 1) : [];

            return (
              <section
                key={stack.key}
                className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    {stack.projectId ? (
                      <button
                        type="button"
                        onClick={() => onOpenProject(stack.projectId!)}
                        className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--atlas-accent)] hover:underline"
                      >
                        <Hexagon className="w-3.5 h-3.5 shrink-0" />
                        <span>{stack.projectName}</span>
                      </button>
                    ) : (
                      <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                        {stack.projectName}
                      </span>
                    )}
                    <span className="px-2 py-0.5 rounded-full text-[10.5px] font-medium bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)]">
                      {stack.sampleCondition}
                    </span>
                    <span className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] tabular-nums">
                      {stack.fovs.length} 组
                    </span>
                  </div>

                  {/* Visual Physical Magnification Scale Ladder */}
                  {stack.scaleLabels.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1 text-[10px] font-mono text-[var(--atlas-ink-secondary)]">
                      {stack.scaleLabels.slice(0, 6).map((step, sIdx) => (
                        <span key={`${step}-${sIdx}`} className="inline-flex items-center gap-1">
                          {sIdx > 0 && <span className="text-[var(--atlas-ink-muted)]">→</span>}
                          <span className="px-1.5 py-0.5 rounded bg-[var(--atlas-surface)] border border-[var(--atlas-border)]">
                            {step}
                          </span>
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <div className={`grid ${gridColsCls}`}>
                  {shown.map((fov) => (
                    <FovSpecimenCard
                      key={`${stack.key}-${fov.fov_key}`}
                      fov={fov}
                      compact={compact}
                      projectMap={projectMap}
                      onOpenLightbox={(f, idx) => openFovLightbox(f, idx, stack.fovs)}
                      onOpenProject={onOpenProject}
                      onOpenSlides={onOpenSlides}
                      onOpenAction={onOpenAction}
                    />
                  ))}
                  {hidden.length > 0 && (
                    <RiffleFilmstripStackCard
                      hiddenFovs={hidden}
                      compact={compact}
                      onExpand={() =>
                        setExpandedGroups((prev) => ({
                          ...prev,
                          [`stack:${stack.key}`]: true,
                        }))
                      }
                    />
                  )}
                </div>

                {expanded && stack.fovs.length > foldThreshold && (
                  <div className="flex justify-end">
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedGroups((prev) => ({
                          ...prev,
                          [`stack:${stack.key}`]: false,
                        }))
                      }
                      className="text-[11px] text-[var(--atlas-accent)] hover:underline"
                    >
                      收起更多图片
                    </button>
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}

      {/* Multi-Channel Split-Curtain Optical Lightbox */}
      <OpticalSplitLightbox
        fov={lightboxState?.fov ?? null}
        initialChannelIdx={lightboxState?.initialChannelIdx ?? 0}
        sameSampleFovs={lightboxState?.siblings ?? []}
        projectMap={projectMap}
        theme={theme}
        onClose={() => setLightboxState(null)}
        onSelectFov={(nextFov) =>
          setLightboxState((prev) =>
            prev ? { ...prev, fov: nextFov, initialChannelIdx: 0 } : null
          )
        }
        onOpenProject={onOpenProject}
        onOpenSlides={onOpenSlides}
        onOpenAction={onOpenAction}
      />
    </div>
  );
}
