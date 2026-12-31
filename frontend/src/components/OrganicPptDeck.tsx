import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  FolderOpen,
  GitBranch,
  Layers,
  Sparkles,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import {
  cleanCaptionText,
  compactDirLabel,
  formatBytes,
  formatNumber,
  formatRelativeTime,
  isScratchDeckName,
  isWorkingCopyDeckName,
  normalizeThumbUrl,
} from "../lib/format";
import type { OpenActionKind, ProjectSummary } from "../types/atlas";
import type {
  OrganicPptDeckFamily,
  OrganicPptVersionItem,
  OrganicSlideThumb,
  OrganicSlidesResponse,
  SlideDeckExtended,
  ThemeMode,
} from "../types/ui";
import { EmptyGeometry, FileTypeGlyph, GeometricSkeleton } from "./Glyphs";
import { triggerExternalOpenAtPage } from "./PaginatedDocumentModal";
import {
  CornerTicks,
  IconActionBtn,
  LanternSlideIcon,
  RelicPingIcon,
  SealedMedallionIcon,
  TactileButton,
  TiltCard,
} from "./TactileUI";
import {
  CopyPathButton,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";

const AUTO_PEEK_STORAGE_KEY = "atlas-ppt-auto-peek-versions";
const P5_EASE: [number, number, number, number] = [0.22, 1, 0.36, 1];

function loadAutoPeekPref(): boolean {
  try {
    return localStorage.getItem(AUTO_PEEK_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/* ---------------------------------------------------------------------------
 * Crisp 16:9 Slide Cover / Page Thumbnail with Shimmer Skeleton & Fallback
 * --------------------------------------------------------------------------- */
function SlideThumbImage({
  src,
  fallbackSrc,
  alt,
  eager = false,
  slideNo,
  naturalHeight = false,
}: {
  src: string | null | undefined;
  fallbackSrc?: string | null;
  alt: string;
  eager?: boolean;
  slideNo?: number;
  naturalHeight?: boolean;
}) {
  const normPrimary = normalizeThumbUrl(src);
  const normFallback = normalizeThumbUrl(fallbackSrc);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [activeSrc, setActiveSrc] = useState<string | null>(normPrimary || normFallback);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const next = normPrimary || normFallback;
    setActiveSrc(next);
    setFailed(false);
    // Cached cover URLs (e.g. P01 in Slide-Peek Rail & vN head in Version Fan-Out) may already be
    // synchronously complete in browser memory cache — check imgRef.current.complete so they NEVER stick on shimmer!
    const el = imgRef.current;
    if (el && next && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    } else {
      setLoaded(false);
    }
  }, [normPrimary, normFallback]);

  useEffect(() => {
    const el = imgRef.current;
    if (el && activeSrc && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    }
  }, [activeSrc]);

  if (!activeSrc || failed) {
    return (
      <div
        className={`w-full ${
          naturalHeight ? "py-6" : "h-full"
        } flex flex-col items-center justify-center gap-1 bg-gradient-to-br from-[var(--atlas-surface-elevated)] to-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-muted)]`}
      >
        <LanternSlideIcon size={slideNo ? 16 : 22} />
        <span className="text-[9.5px] font-mono opacity-80">
          {slideNo ? `Slide #${slideNo}` : "PPTX"}
        </span>
      </div>
    );
  }

  return (
    <div
      className={`relative w-full ${
        naturalHeight ? (loaded ? "h-auto" : "min-h-[82px]") : "h-full"
      } overflow-hidden bg-white dark:bg-[var(--atlas-surface-elevated)]`}
    >
      {!loaded && (
        <div
          aria-hidden="true"
          className="absolute inset-0 animate-pulse flex flex-col items-center justify-center gap-0.5 bg-gradient-to-br from-[var(--atlas-surface-elevated)] via-[var(--atlas-surface-subtle)] to-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]"
        >
          <LanternSlideIcon size={slideNo ? 14 : 18} />
          <span className="text-[9px] font-mono opacity-75">
            {slideNo ? `P${String(slideNo).padStart(2, "0")}` : "PPT"}
          </span>
        </div>
      )}
      <img
        ref={imgRef}
        src={activeSrc}
        alt={alt}
        loading={eager ? "eager" : "lazy"}
        decoding="async"
        onLoad={() => setLoaded(true)}
        onError={() => {
          if (normFallback && activeSrc !== normFallback) {
            setActiveSrc(normFallback);
            setLoaded(false);
          } else {
            setFailed(true);
            setLoaded(true);
          }
        }}
        className={`${
          naturalHeight
            ? "block w-full h-auto bg-white"
            : "w-full h-full object-cover bg-white"
        } transition-opacity duration-200 ${
          loaded ? "opacity-100" : "opacity-0"
        }`}
      />
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Reusable Persona-5-Inspired Kinetic Version Fan-Out List
 * (Serene Voyager palette + crisp [0.22,1,0.36,1] 190ms skew-snap + slanted accent wipe bar!)
 * --------------------------------------------------------------------------- */
export interface KineticVersionRow {
  id: string;
  fileId?: string | null;
  title: string;
  ext?: string | null;
  relPath?: string | null;
  versionTag: string;
  meta: string;
  deltaLabel?: string;
  isCanonical?: boolean;
  thumbUrl?: string | null;
  fallbackThumbUrl?: string | null;
  absPath?: string;
  sizeBytes?: number | null;
  mtimeIso?: string | null;
  projectId?: string | null;
  projectName?: string | null;
  humanSummary?: string | null;
  extractedTextPreview?: string | null;
  pageCount?: number | null;
  preferPeekSide?: "left" | "right" | "auto";
  onOpen: () => void;
  onReveal?: () => void;
}

export function KineticVersionFanList({
  layoutScopeId,
  items,
  theme = "light",
}: {
  layoutScopeId: string;
  items: KineticVersionRow[];
  theme?: ThemeMode;
}) {
  const [hoveredId, setHoveredId] = useState<string | null>(null);

  return (
    <div
      className="relative space-y-1.5 pt-1.5 pl-1 pr-2 overflow-visible"
      onMouseLeave={() => setHoveredId(null)}
    >
      {items.map((item, idx) => {
        const isHovered = hoveredId === item.id;
        return (
          <motion.div
            key={item.id}
            initial={{ opacity: 0, x: -24, y: -8, skewX: -6, scale: 0.94 }}
            animate={{
              opacity: 1,
              x: isHovered ? 6 : 0,
              y: 0,
              skewX: 0,
              scale: 1,
            }}
            exit={{ opacity: 0, x: -16, skewX: -4, scale: 0.95 }}
            transition={{
              duration: 0.19,
              delay: Math.min(idx * 0.032, 0.22),
              ease: P5_EASE,
            }}
            onMouseEnter={(e) => {
              setHoveredId(item.id);
              triggerUniversalPeek(
                {
                  fileId: item.fileId ?? item.id,
                  name: item.title,
                  relPath: item.relPath,
                  absPath: item.absPath,
                  ext: item.ext,
                  sizeBytes: item.sizeBytes,
                  mtimeIso: item.mtimeIso,
                  projectId: item.projectId,
                  projectName: item.projectName,
                  humanSummary: item.humanSummary || item.meta,
                  extractedTextPreview: item.extractedTextPreview,
                  thumbUrl: item.thumbUrl,
                  pageCount: item.pageCount,
                  preferSide: item.preferPeekSide ?? "auto",
                },
                e.currentTarget
              );
            }}
            onMouseLeave={() => scheduleDismissUniversalPeek()}
            className="relative rounded-[var(--atlas-radius-sm)] overflow-visible"
          >
            {/* Active Selection Slanted Kinetic Wipe Bar (Persona-5 geometry in serene Voyager Teal!) */}
            {isHovered && (
              <motion.span
                layoutId={`p5-wipe-${layoutScopeId}`}
                transition={{ duration: 0.17, ease: P5_EASE }}
                aria-hidden="true"
                style={{
                  clipPath: "polygon(0 0, 100% 0, 95% 100%, 0 100%)",
                  background:
                    theme === "dark"
                      ? "linear-gradient(90deg, rgba(56,189,248,0.26) 0%, rgba(14,165,164,0.14) 75%, transparent 100%)"
                      : "linear-gradient(90deg, rgba(13,148,136,0.18) 0%, rgba(14,165,164,0.08) 78%, transparent 100%)",
                }}
                className="pointer-events-none absolute -inset-y-0.5 -left-1 -right-1 rounded-xs"
              />
            )}

            <div
              className={`relative z-10 flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] transition-colors ${
                isHovered
                  ? "bg-transparent"
                  : "bg-[var(--atlas-surface-elevated)]/65"
              }`}
              style={{
                borderLeft: isHovered
                  ? "2.5px solid var(--atlas-accent)"
                  : item.isCanonical
                    ? "2px solid var(--atlas-verified)"
                    : "2px solid var(--atlas-border-strong)",
              }}
            >
              <button
                type="button"
                onClick={item.onOpen}
                className="flex items-center gap-2.5 min-w-0 flex-1 text-left"
              >
                {item.thumbUrl !== undefined ? (
                  <div className="w-12 aspect-[16/9] rounded-[3px] overflow-hidden shrink-0 border border-[var(--atlas-border)] bg-[var(--atlas-surface-subtle)]">
                    <SlideThumbImage
                      src={item.thumbUrl}
                      fallbackSrc={item.fallbackThumbUrl}
                      alt={item.title}
                      eager
                      slideNo={1}
                    />
                  </div>
                ) : (
                  <FileTypeGlyph
                    name={item.title}
                    ext={item.ext}
                    relPath={item.relPath}
                    size={18}
                  />
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className={`px-1.5 py-0.2 rounded font-mono text-[9.5px] font-semibold shrink-0 ${
                        item.isCanonical
                          ? "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]"
                          : "bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border)]"
                      }`}
                    >
                      {item.versionTag}
                    </span>
                    <span className="text-[11.5px] font-medium text-[var(--atlas-ink)] truncate">
                      {item.title}
                    </span>
                    {item.deltaLabel && (
                      <span className="font-mono text-[9.5px] text-[var(--atlas-accent)] shrink-0 tabular-nums">
                        {item.deltaLabel}
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)] truncate">
                    {item.meta}
                  </div>
                </div>
              </button>

              {item.onReveal && (
                <IconActionBtn
                  size="xs"
                  icon={<FolderOpen className="w-3 h-3" />}
                  label="资源管理器定位"
                  onClick={(e) => {
                    e.stopPropagation();
                    item.onReveal?.();
                  }}
                />
              )}
            </div>
          </motion.div>
        );
      })}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Frameless Dual-Edge Luminous Scrollable Slide-Peek Strip
 * (Zero outer rectangle box! Vertical mask-image fade + dual specular edge light-veils!)
 * --------------------------------------------------------------------------- */
interface SlidePeekState {
  deck: OrganicPptDeckFamily;
  dockSide: "left" | "right";
  left: number;
  top: number;
  width: number;
  height: number;
}

function FramelessSlidePeekRail({
  peek,
  theme,
  onEnterRail,
  onLeaveRail,
  onSelectSlide,
}: {
  peek: SlidePeekState | null;
  theme: ThemeMode;
  onEnterRail: () => void;
  onLeaveRail: () => void;
  onSelectSlide: (fileId: string, slideNo: number, title: string) => void;
}) {
  const [hoveredSlideNo, setHoveredSlideNo] = useState<number | null>(null);

  const slides: OrganicSlideThumb[] = useMemo(() => {
    if (!peek) return [];
    const encodedId = encodeURIComponent(peek.deck.file_id);
    if (peek.deck.slide_thumbs && peek.deck.slide_thumbs.length > 0) {
      return peek.deck.slide_thumbs.map((sl) => ({
        ...sl,
        thumb_url:
          sl.thumb_url && sl.thumb_url.trim().length > 0
            ? sl.thumb_url
            : sl.slide_no === 1 && peek.deck.cover_thumb_url
              ? peek.deck.cover_thumb_url
              : `/api/slides/${encodedId}/${sl.slide_no}/thumb`,
      }));
    }
    // Synthesize predictable /api/slides/{file_id}/{n}/thumb URLs when slide_count is known
    const count = Math.min(Math.max(0, peek.deck.slide_count || 0), 40);
    return Array.from({ length: count }, (_, idx) => ({
      slide_no: idx + 1,
      title: idx === 0 ? peek.deck.first_slide_title || `Slide #1` : `Slide #${idx + 1}`,
      thumb_url:
        idx === 0 && peek.deck.cover_thumb_url
          ? peek.deck.cover_thumb_url
          : `/api/slides/${encodedId}/${idx + 1}/thumb`,
    }));
  }, [peek]);

  const isDark = theme === "dark";

  return (
    <AnimatePresence>
      {peek && slides.length > 0 && (
        <motion.div
          key={peek.deck.family_id}
          initial={{
            opacity: 0,
            x: peek.dockSide === "right" ? -12 : 12,
            scale: 0.97,
          }}
          animate={{ opacity: 1, x: 0, scale: 1 }}
          exit={{
            opacity: 0,
            x: peek.dockSide === "right" ? -8 : 8,
            scale: 0.98,
          }}
          transition={{ duration: 0.19, ease: P5_EASE }}
          onMouseEnter={onEnterRail}
          onMouseLeave={onLeaveRail}
          style={{
            left: `${peek.left}px`,
            top: `${peek.top}px`,
            height: `${peek.height}px`,
            width: `${peek.width}px`,
          }}
          className="fixed z-[65] pointer-events-auto"
        >
          {/* Invisible 14px Hover Bridge Corridor (< 16px gap, ZERO card button overlap!) */}
          <div
            aria-hidden="true"
            className="absolute inset-y-0"
            style={{
              width: "14px",
              ...(peek.dockSide === "right" ? { left: "-14px" } : { right: "-14px" }),
            }}
          />

          {/* Frameless Ambient Luminous Aura (NO rectangular outer box border!) */}
          <div
            className="relative w-full h-full flex flex-col overflow-visible"
            style={{
              background: isDark
                ? "linear-gradient(90deg, rgba(14,165,164,0.05) 0%, rgba(11,17,27,0.86) 14%, rgba(11,17,27,0.86) 86%, rgba(14,165,164,0.05) 100%)"
                : "linear-gradient(90deg, rgba(13,148,136,0.04) 0%, rgba(255,255,255,0.90) 14%, rgba(255,255,255,0.90) 86%, rgba(13,148,136,0.04) 100%)",
              backdropFilter: "blur(14px)",
              boxShadow: isDark
                ? "0 10px 24px -12px rgba(2, 6, 23, 0.72)"
                : "0 10px 24px -12px rgba(15, 23, 42, 0.22)",
            }}
          >
            {/* Left & Right Ultra-Fine Dual Specular Light-Veils */}
            <span
              aria-hidden="true"
              className="pointer-events-none absolute inset-y-3 left-0 w-[1.5px]"
              style={{
                background: isDark
                  ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.65) 22%, rgba(45,212,191,0.75) 50%, rgba(56,189,248,0.65) 78%, transparent 100%)"
                  : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.5) 22%, rgba(14,165,164,0.65) 50%, rgba(13,148,136,0.5) 78%, transparent 100%)",
              }}
            />
            <span
              aria-hidden="true"
              className="pointer-events-none absolute inset-y-3 right-0 w-[1.5px]"
              style={{
                background: isDark
                  ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.65) 22%, rgba(45,212,191,0.75) 50%, rgba(56,189,248,0.65) 78%, transparent 100%)"
                  : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.5) 22%, rgba(14,165,164,0.65) 50%, rgba(13,148,136,0.5) 78%, transparent 100%)",
              }}
            />

            {/* Minimal Floating Header Pill */}
            <div className="px-3 pt-2 pb-1 flex items-center justify-between gap-1 text-[10px] font-mono text-[var(--atlas-accent)] shrink-0">
              <span className="truncate font-semibold">{slides.length} 页</span>
            </div>

            {/* Silky Wheel-Scrollable 16:9 Slide Column with Top/Bottom Luminous Fade Mask */}
            <div
              data-ctrl-wheel-scroll="true"
              style={{
                maskImage:
                  "linear-gradient(to bottom, transparent 0%, black 11%, black 89%, transparent 100%)",
                WebkitMaskImage:
                  "linear-gradient(to bottom, transparent 0%, black 11%, black 89%, transparent 100%)",
              }}
              className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto px-3 py-5 space-y-2.5"
            >
              {slides.map((sl, idx) => {
                const isHover = hoveredSlideNo === sl.slide_no;
                const cleanTitle = cleanCaptionText(sl.title || "");
                return (
                  <div
                    key={`${peek.deck.file_id}-sl-${sl.slide_no}`}
                    onMouseEnter={() => setHoveredSlideNo(sl.slide_no)}
                    onMouseLeave={() => setHoveredSlideNo(null)}
                    className={`group/sl relative block w-full text-left rounded-[6px] overflow-hidden transition-all duration-150 ${
                      isHover
                        ? "scale-[1.03] shadow-[0_8px_22px_-8px_rgba(14,165,164,0.6)] ring-1 ring-[var(--atlas-accent)]"
                        : "opacity-92 hover:opacity-100 ring-1 ring-black/10 dark:ring-white/10"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={(e) => {
                        if (e.ctrlKey || e.metaKey) {
                          void triggerExternalOpenAtPage({
                            absPath: peek.deck.abs_path,
                            relPath: peek.deck.rel_path,
                            fileId: peek.deck.file_id,
                            page: sl.slide_no,
                            unitLabel: `Slide #${sl.slide_no}`,
                          });
                          return;
                        }
                        onSelectSlide(peek.deck.file_id, sl.slide_no, peek.deck.name);
                      }}
                      title={`点击内部打开第 ${sl.slide_no} 页 · Ctrl+点击外部打开第 ${sl.slide_no} 页`}
                      className="block w-full text-left"
                    >
                      <div className="relative w-full bg-white dark:bg-[var(--atlas-surface-elevated)]">
                        <SlideThumbImage
                          src={sl.thumb_url}
                          fallbackSrc={
                            sl.slide_no === 1
                              ? peek.deck.cover_thumb_url ||
                                `/api/slides/${encodeURIComponent(peek.deck.file_id)}/1/thumb`
                              : undefined
                          }
                          alt={`Slide ${sl.slide_no}`}
                          eager={idx < 14}
                          slideNo={sl.slide_no}
                          naturalHeight
                        />
                      </div>
                      <div
                        className={`absolute inset-x-0 bottom-0 px-2 py-1 bg-gradient-to-t from-slate-950/92 via-slate-950/65 to-transparent flex items-center justify-between gap-1.5 transition-opacity ${
                          isHover ? "opacity-100" : "opacity-85"
                        }`}
                      >
                        <span className="font-mono text-[9.5px] font-semibold text-teal-300 shrink-0 tabular-nums">
                          P{String(sl.slide_no).padStart(2, "0")}
                        </span>
                        <span className="text-[10px] text-white truncate">
                          {cleanTitle || `第 ${sl.slide_no} 页`}
                        </span>
                      </div>
                    </button>

                    {/* 1-Click External PowerPoint Open-at-Slide Button (`↗`) */}
                    <button
                      type="button"
                      aria-label={`外部打开第 ${sl.slide_no} 页`}
                      title={`外部 PowerPoint 直接打开第 ${sl.slide_no} 页`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void triggerExternalOpenAtPage({
                          absPath: peek.deck.abs_path,
                          relPath: peek.deck.rel_path,
                          fileId: peek.deck.file_id,
                          page: sl.slide_no,
                          unitLabel: `Slide #${sl.slide_no}`,
                        });
                      }}
                      className="absolute top-1 right-1 w-5 h-5 rounded-[5px] bg-slate-950/86 text-teal-200 border border-teal-400/40 flex items-center justify-center opacity-0 group-hover/sl:opacity-100 hover:bg-teal-400 hover:text-slate-950 transition-all shadow-xs"
                    >
                      <ArrowUpRight className="w-3 h-3" />
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/* ---------------------------------------------------------------------------
 * Deduplicated Organic PPT Deck Card (16:9 Cover + Slide-Peek + P5 Version Fan!)
 * --------------------------------------------------------------------------- */
function OrganicPptCard({
  deck,
  compact,
  theme,
  ctrlHeld,
  autoPeekVersions,
  projectMap,
  onTriggerPeek,
  onScheduleHidePeek,
  onOpenSlides,
  onOpenProject,
  onOpenAction,
}: {
  deck: OrganicPptDeckFamily;
  compact?: boolean;
  theme: ThemeMode;
  ctrlHeld: boolean;
  autoPeekVersions: boolean;
  projectMap: Map<string, ProjectSummary>;
  onTriggerPeek: (deck: OrganicPptDeckFamily, el: HTMLElement) => void;
  onScheduleHidePeek: () => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const cardRef = useRef<HTMLDivElement>(null);
  const dwellTimerRef = useRef<number | null>(null);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [inlineStripOpen, setInlineStripOpen] = useState(false);

  const versions = deck.versions ?? [];
  const hasVersionFamily = versions.length > 1 || (deck.version_count ?? 0) > 1;
  const dupCount = deck.duplicate_count ?? 0;

  const showCanonicalMedallion =
    Boolean(deck.is_canonical) &&
    deck.slide_count > 0 &&
    !isScratchDeckName(deck.name) &&
    !isWorkingCopyDeckName(deck.name);

  const proj = deck.project_id ? projectMap.get(deck.project_id) : null;
  const coverUrl =
    deck.cover_thumb_url ||
    deck.slide_thumbs?.[0]?.thumb_url ||
    `/api/slides/${encodeURIComponent(deck.file_id)}/1/thumb`;

  const inlineSlideThumbs: OrganicSlideThumb[] = useMemo(() => {
    if (!compact || !inlineStripOpen) return [];
    const encodedId = encodeURIComponent(deck.file_id);
    if (deck.slide_thumbs && deck.slide_thumbs.length > 0) {
      return deck.slide_thumbs.map((sl) => ({
        ...sl,
        thumb_url:
          sl.thumb_url && sl.thumb_url.trim().length > 0
            ? sl.thumb_url
            : `/api/slides/${encodedId}/${sl.slide_no}/thumb`,
      }));
    }
    const count = Math.min(Math.max(0, deck.slide_count || 0), 24);
    return Array.from({ length: count }, (_, idx) => ({
      slide_no: idx + 1,
      title: idx === 0 ? deck.first_slide_title || "Slide #1" : `Slide #${idx + 1}`,
      thumb_url: `/api/slides/${encodedId}/${idx + 1}/thumb`,
    }));
  }, [compact, inlineStripOpen, deck.slide_thumbs, deck.slide_count, deck.file_id, deck.first_slide_title]);

  useEffect(() => {
    return () => {
      if (dwellTimerRef.current !== null) window.clearTimeout(dwellTimerRef.current);
    };
  }, []);

  const handleCardEnter = () => {
    if (autoPeekVersions && hasVersionFamily) {
      setVersionsOpen(true);
    }
    if (dwellTimerRef.current !== null) window.clearTimeout(dwellTimerRef.current);
    // Inside narrow ProjectDrawer (`compact`), show non-occluding left-docked UniversalFilePeek on normal hover
    // AND expand inline horizontal slide strip on Ctrl-hover!
    if (compact) {
      if (ctrlHeld && deck.slide_count > 1) setInlineStripOpen(true);
      if (cardRef.current) {
        triggerUniversalPeek(
          {
            fileId: deck.file_id,
            name: deck.name,
            relPath: deck.rel_path,
            absPath: deck.abs_path,
            ext: ".pptx",
            sizeBytes: deck.size_bytes,
            mtimeIso: deck.mtime_iso,
            projectId: deck.project_id,
            projectName: proj?.name || deck.project_label || null,
            humanSummary: deck.first_slide_title
              ? cleanCaptionText(deck.first_slide_title)
              : undefined,
            thumbUrl: coverUrl,
            pageCount: deck.slide_count,
            preferSide: "left",
          },
          cardRef.current
        );
      }
      return;
    }
    if (deck.slide_count > 0 && cardRef.current) {
      const delay = ctrlHeld ? 40 : 250;
      const el = cardRef.current;
      dwellTimerRef.current = window.setTimeout(() => {
        dwellTimerRef.current = null;
        onTriggerPeek(deck, el);
      }, delay);
    }
  };

  const handleCardLeave = () => {
    if (dwellTimerRef.current !== null) {
      window.clearTimeout(dwellTimerRef.current);
      dwellTimerRef.current = null;
    }
    if (compact) {
      scheduleDismissUniversalPeek();
    } else {
      onScheduleHidePeek();
    }
  };

  // Enforce strict descending version numbering: canonical latest head ALWAYS receives highest v{N}!
  const versionRows: KineticVersionRow[] = useMemo(() => {
    const canonicalPages = deck.slide_count || 0;
    const sorted = [...versions].sort((a, b) => {
      const aHead = a.file_id === deck.file_id || Boolean(a.is_canonical) ? 1 : 0;
      const bHead = b.file_id === deck.file_id || Boolean(b.is_canonical) ? 1 : 0;
      if (aHead !== bHead) return bHead - aHead;
      const aCopy = isWorkingCopyDeckName(a.name) ? 1 : 0;
      const bCopy = isWorkingCopyDeckName(b.name) ? 1 : 0;
      if (aCopy !== bCopy) return aCopy - bCopy;
      if ((a.slide_count || 0) !== (b.slide_count || 0)) {
        return (b.slide_count || 0) - (a.slide_count || 0);
      }
      return (b.mtime_iso || "").localeCompare(a.mtime_iso || "");
    });
    const totalV = sorted.length;
    return sorted.map((v: OrganicPptVersionItem, i: number) => {
      const vNum = Math.max(1, totalV - i);
      const isHead = i === 0;
      const isCopy = !isHead && isWorkingCopyDeckName(v.name);
      const vTag = isHead
        ? showCanonicalMedallion
          ? `v${vNum} · 最新定稿`
          : `v${vNum} · 最新`
        : isCopy
          ? `v${vNum} · 历史副本`
          : `v${vNum}`;
      const delta =
        canonicalPages > 0 && v.slide_count > 0 && v.file_id !== deck.file_id
          ? v.slide_count - canonicalPages
          : 0;
      const deltaLabel =
        delta !== 0 ? `${delta > 0 ? `+${delta}` : delta} 页` : undefined;
      return {
        id: v.file_id,
        fileId: v.file_id,
        title: v.name,
        ext: ".pptx",
        relPath: v.rel_path,
        sizeBytes: v.size_bytes,
        mtimeIso: v.mtime_iso,
        projectId: deck.project_id,
        projectName: proj?.name || deck.project_label || null,
        pageCount: v.slide_count,
        preferPeekSide: compact ? "left" : "auto",
        versionTag: vTag,
        meta: `${v.slide_count} 页 · ${formatBytes(v.size_bytes)}${
          v.mtime_iso ? ` · ${formatRelativeTime(v.mtime_iso)}` : ""
        }`,
        deltaLabel,
        isCanonical: isHead,
        thumbUrl:
          v.cover_thumb_url ||
          (isHead ? deck.cover_thumb_url : null) ||
          `/api/slides/${encodeURIComponent(v.file_id)}/1/thumb`,
        fallbackThumbUrl:
          (isHead ? deck.cover_thumb_url : null) ||
          `/api/slides/${encodeURIComponent(v.file_id)}/1/thumb`,
        absPath: v.abs_path,
        onOpen: () => onOpenSlides(v.file_id, 1, v.name),
        onReveal: v.abs_path
          ? () => onOpenAction("explorer_select", { path: v.abs_path })
          : undefined,
      };
    });
  }, [versions, deck.file_id, deck.slide_count, showCanonicalMedallion, onOpenSlides, onOpenAction]);

  return (
    <div
      ref={cardRef}
      onMouseEnter={handleCardEnter}
      onMouseLeave={handleCardLeave}
      className="relative group"
    >
      {/* Subtle Borderless Stacked Version Deck Silhouette when >1 versions exist */}
      {hasVersionFamily && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-2.5 -bottom-1.5 h-3 rounded-b-[var(--atlas-radius-md)] bg-[var(--atlas-surface-elevated)]/95 shadow-sm transition-transform duration-200 group-hover:translate-y-0.5"
        />
      )}

      <TiltCard
        maxTilt={3.8}
        overflow="visible"
        className="relative z-10 flex flex-col"
      >
        <CornerTicks tone="orbit" />

        {/* Natural-Aspect Pre-Rendered Cover Thumbnail Stage (Zero Letterbox Bars!) */}
        <button
          type="button"
          onClick={() => onOpenSlides(deck.file_id, 1, deck.name)}
          className="relative w-full overflow-hidden rounded-t-[var(--atlas-radius-md)] bg-white dark:bg-[var(--atlas-surface-elevated)] text-left"
        >
        <SlideThumbImage src={coverUrl} alt={deck.name} naturalHeight />

        {/* Page Count & Canonical Badge Overlay (bottom-right so synthetic top-left cover titles stay 100% unobstructed) */}
        <div className="absolute bottom-2 right-2 flex items-center gap-1">
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono text-[10px] font-semibold bg-slate-950/82 text-amber-300 border border-white/12 tabular-nums">
            <LanternSlideIcon size={11} /> {deck.slide_count} 页
          </span>
          {showCanonicalMedallion && (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-950/85 text-emerald-300 border border-emerald-400/35">
              <SealedMedallionIcon size={10} /> 定稿
            </span>
          )}
        </div>
      </button>

      {/* Card Body */}
      <div className={`flex-1 flex flex-col justify-between gap-2.5 ${compact ? "p-3" : "p-3.5"}`}>
        <div className="space-y-1.5">
          <button
            type="button"
            onClick={() => onOpenSlides(deck.file_id, 1, deck.name)}
            className="text-left text-xs sm:text-[13px] font-semibold text-[var(--atlas-ink)] group-hover:text-[var(--atlas-accent)] line-clamp-2 w-full leading-snug"
            title={deck.name}
          >
            {deck.name}
          </button>

          {deck.first_slide_title && (
            <p className="text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-1">
              {cleanCaptionText(deck.first_slide_title)}
            </p>
          )}

          {/* Clean Dedup & Version Family Chips */}
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            {proj ? (
              <button
                type="button"
                onClick={() => onOpenProject(proj.id)}
                className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)]/70 text-[var(--atlas-accent)] hover:underline truncate max-w-[140px]"
              >
                {proj.short_label || proj.name}
              </button>
            ) : deck.project_label ? (
              <span className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)]/60 text-[var(--atlas-accent)] truncate max-w-[140px]">
                {deck.project_label}
              </span>
            ) : null}

            {dupCount >= 1 && (
              <span className="atlas-soft-chip inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] text-[var(--atlas-ink-muted)] tabular-nums">
                <Layers className="w-2.5 h-2.5" /> 已自动合并 {dupCount} 份重复
              </span>
            )}

            {hasVersionFamily && (
              <TactileButton
                variant="ghost-chip"
                theme={theme}
                size="xs"
                burst="diamond"
                active={versionsOpen}
                aria-expanded={versionsOpen}
                onClick={() => setVersionsOpen((v) => !v)}
                className="!rounded-full !px-2 !py-0.5 !text-[10px]"
              >
                <GitBranch className="w-2.5 h-2.5" />
                <span>版本透视 ({versions.length || deck.version_count} 版)</span>
                {versionsOpen ? (
                  <ChevronUp className="w-2.5 h-2.5" />
                ) : (
                  <ChevronDown className="w-2.5 h-2.5" />
                )}
              </TactileButton>
            )}
            {compact && deck.slide_count > 1 && (
              <button
                type="button"
                aria-expanded={inlineStripOpen}
                onClick={() => setInlineStripOpen((v) => !v)}
                className={`atlas-soft-chip inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium transition-colors ${
                  inlineStripOpen
                    ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                    : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)]"
                }`}
              >
                <LanternSlideIcon size={11} />
                <span>{inlineStripOpen ? "收起速览" : "逐页速览"}</span>
              </button>
            )}
          </div>
        </div>

        {/* Narrow-Drawer Inline Horizontal Frameless Slide-Peek Strip (`compact` mode — zero occlusion!) */}
        <AnimatePresence initial={false}>
          {compact && inlineStripOpen && inlineSlideThumbs.length > 0 && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.19, ease: P5_EASE }}
              className="overflow-hidden pt-1.5"
            >
              <div className="atlas-thin-scroll flex items-center gap-2 overflow-x-auto pb-1.5">
                {inlineSlideThumbs.map((sl, idx) => (
                  <div
                    key={`${deck.file_id}-inl-${sl.slide_no}`}
                    className="group/inl relative shrink-0 w-28 rounded-[5px] overflow-hidden shadow-xs hover:ring-1 hover:ring-[var(--atlas-accent)] transition-all"
                  >
                    <button
                      type="button"
                      onClick={(e) => {
                        if (e.ctrlKey || e.metaKey) {
                          void triggerExternalOpenAtPage({
                            absPath: deck.abs_path,
                            relPath: deck.rel_path,
                            fileId: deck.file_id,
                            page: sl.slide_no,
                            unitLabel: `Slide #${sl.slide_no}`,
                          });
                          return;
                        }
                        onOpenSlides(deck.file_id, sl.slide_no, deck.name);
                      }}
                      className="block w-full text-left"
                    >
                      <div className="w-full bg-white dark:bg-[var(--atlas-surface-elevated)]">
                        <SlideThumbImage
                          src={sl.thumb_url}
                          alt={`Slide ${sl.slide_no}`}
                          eager={idx < 8}
                          slideNo={sl.slide_no}
                          naturalHeight
                        />
                      </div>
                      <span className="pointer-events-none absolute bottom-0.5 left-1 px-1 rounded bg-slate-950/80 font-mono text-[9px] text-teal-200 tabular-nums">
                        P{String(sl.slide_no).padStart(2, "0")}
                      </span>
                    </button>
                    <button
                      type="button"
                      aria-label={`外部打开第 ${sl.slide_no} 页`}
                      title={`外部 PowerPoint 直接打开第 ${sl.slide_no} 页`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void triggerExternalOpenAtPage({
                          absPath: deck.abs_path,
                          relPath: deck.rel_path,
                          fileId: deck.file_id,
                          page: sl.slide_no,
                          unitLabel: `Slide #${sl.slide_no}`,
                        });
                      }}
                      className="absolute top-0.5 right-0.5 w-4 h-4 rounded bg-slate-950/85 text-teal-200 flex items-center justify-center opacity-0 group-hover/inl:opacity-100 hover:bg-teal-400 hover:text-slate-950 transition-opacity"
                    >
                      <ArrowUpRight className="w-2.5 h-2.5" />
                    </button>
                  </div>
                ))}
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Persona-5-Inspired Kinetic Version Fan-Out Panel */}
        <AnimatePresence initial={false}>
          {versionsOpen && versionRows.length > 0 && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.2, ease: P5_EASE }}
              className="overflow-hidden pt-1.5"
            >
              <KineticVersionFanList
                layoutScopeId={`ppt-${deck.family_id}`}
                items={versionRows}
                theme={theme}
              />
            </motion.div>
          )}
        </AnimatePresence>

        {/* Footer */}
        <div className="pt-2 flex items-center justify-between gap-2">
          <div className="text-[10.5px] font-mono tabular-nums text-[var(--atlas-ink-muted)] truncate">
            {[
              formatBytes(deck.size_bytes),
              deck.mtime_iso ? formatRelativeTime(deck.mtime_iso) : "",
              deck.parent_dir || compactDirLabel(deck.rel_path),
            ]
              .filter(Boolean)
              .slice(0, 2)
              .join(" · ")}
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <CopyPathButton
              absPath={deck.abs_path}
              relPath={deck.rel_path}
              fileId={deck.file_id}
              fileName={deck.name}
              projectId={deck.project_id}
              iconOnly
              className="!w-7 !h-7 !p-0"
            />
            <IconActionBtn
              tone="accent"
              icon={<RelicPingIcon kind="slides" size={14} />}
              label="逐页浏览"
              onClick={() => onOpenSlides(deck.file_id, 1, deck.name)}
            />
            {deck.abs_path && (
              <IconActionBtn
                icon={<ExternalLink className="w-3.5 h-3.5" />}
                label="打开原 PPTX"
                onClick={() => onOpenAction("default_app", { path: deck.abs_path })}
              />
            )}
          </div>
        </div>
      </div>
      </TiltCard>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Reusable Deduplicated Organic PPTX Deck (`OrganicPptDeck`)
 * --------------------------------------------------------------------------- */
interface OrganicPptDeckProps {
  scope?: "global" | "project";
  projectId?: string;
  includeChildren?: boolean;
  compact?: boolean;
  theme?: ThemeMode;
  query?: string;
  includeScratch?: boolean;
  allProjects: ProjectSummary[];
  fallbackDecks?: SlideDeckExtended[];
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onCountChange?: (stats: { totalDecks: number; dedupedCount: number }) => void;
}

export function OrganicPptDeck({
  scope = "global",
  projectId = "",
  includeChildren = true,
  compact = false,
  theme = "light",
  query = "",
  includeScratch = false,
  allProjects,
  fallbackDecks,
  onOpenSlides,
  onOpenProject,
  onOpenAction,
  onCountChange,
}: OrganicPptDeckProps) {
  const [data, setData] = useState<OrganicSlidesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [autoPeekVersions, setAutoPeekVersions] = useState<boolean>(loadAutoPeekPref);
  const [ctrlHeld, setCtrlHeld] = useState(false);
  const [peekState, setPeekState] = useState<SlidePeekState | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const hideTimerRef = useRef<number | null>(null);
  const railHoveredRef = useRef(false);
  const headerBarRef = useRef<HTMLDivElement | null>(null);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  // Persist Auto-Peek Versions toggle
  useEffect(() => {
    try {
      localStorage.setItem(AUTO_PEEK_STORAGE_KEY, autoPeekVersions ? "1" : "0");
    } catch {
      // Ignore
    }
  }, [autoPeekVersions]);

  // Lightweight Ctrl hold listener so Ctrl accelerates Slide-Peek opening
  useEffect(() => {
    const onDown = (e: KeyboardEvent) => {
      if (e.key === "Control" && !e.altKey && !e.metaKey) setCtrlHeld(true);
      if (e.key === "Escape") setPeekState(null);
    };
    const onUp = (e: KeyboardEvent) => {
      if (e.key === "Control") setCtrlHeld(false);
    };
    const onBlur = () => setCtrlHeld(false);
    window.addEventListener("keydown", onDown);
    window.addEventListener("keyup", onUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onDown);
      window.removeEventListener("keyup", onUp);
      window.removeEventListener("blur", onBlur);
      if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
    };
  }, []);

  const convertFallbackDecks = useCallback(
    (raw: SlideDeckExtended[]): OrganicSlidesResponse => {
      const q = query.trim().toLowerCase();
      const filtered = raw.filter((d) => {
        if (!includeScratch && (d.slide_count <= 0 || isScratchDeckName(d.name))) {
          return false;
        }
        if (q) {
          return (
            d.name.toLowerCase().includes(q) ||
            (d.first_slide_title ?? "").toLowerCase().includes(q) ||
            (d.rel_path ?? "").toLowerCase().includes(q)
          );
        }
        return true;
      });
      const families: OrganicPptDeckFamily[] = filtered.map((d) => {
        const proj = d.project_id ? projectMap.get(d.project_id) : null;
        return {
          family_id: `ppt:${d.file_id}`,
          file_id: d.file_id,
          name: d.name,
          parent_dir: d.parent_dir || compactDirLabel(d.rel_path),
          abs_path: d.abs_path,
          rel_path: d.rel_path,
          project_id: d.project_id,
          project_label: proj?.short_label || proj?.name || null,
          first_slide_title: d.first_slide_title,
          slide_count: d.slide_count,
          size_bytes: d.size_bytes,
          mtime_iso: d.mtime_iso,
          is_canonical: d.is_canonical,
          cover_thumb_url:
            d.cover_image_url ||
            `/api/slides/${encodeURIComponent(d.file_id)}/1/thumb`,
          slide_thumbs: [],
          duplicate_count: 1,
          version_count: 1,
          versions: [],
        };
      });
      return {
        total_decks: families.length,
        total_raw_decks: raw.length,
        deduped_count: Math.max(0, raw.length - families.length),
        decks: families,
      };
    },
    [query, includeScratch, projectMap]
  );

  const fetchOrganicSlides = useCallback(async () => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    try {
      const res = await atlasApi.getOrganicSlides(
        {
          project_id: projectId || undefined,
          include_children: includeChildren,
          q: query.trim() || undefined,
          include_scratch: includeScratch,
          limit: compact ? 30 : 60,
        },
        ctrl.signal
      );
      if (ctrl.signal.aborted) return;
      setData(res);
      onCountChange?.({
        totalDecks: res.total_decks ?? res.decks.length,
        dedupedCount: res.deduped_count ?? 0,
      });
    } catch {
      if (ctrl.signal.aborted) return;
      if (fallbackDecks) {
        const fb = convertFallbackDecks(fallbackDecks);
        setData(fb);
        onCountChange?.({
          totalDecks: fb.total_decks,
          dedupedCount: fb.deduped_count ?? 0,
        });
      }
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  }, [
    projectId,
    includeChildren,
    query,
    includeScratch,
    compact,
    onCountChange,
    fallbackDecks,
    convertFallbackDecks,
  ]);

  useEffect(() => {
    const timer = window.setTimeout(() => void fetchOrganicSlides(), 120);
    return () => window.clearTimeout(timer);
  }, [fetchOrganicSlides]);

  const handleTriggerPeek = useCallback(
    (deck: OrganicPptDeckFamily, el: HTMLElement) => {
      if (hideTimerRef.current !== null) {
        window.clearTimeout(hideTimerRef.current);
        hideTimerRef.current = null;
      }
      const rect = el.getBoundingClientRect();
      const targetRailW = 212;
      const gap = 16;
      const edgePad = 8;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const spaceRight = vw - rect.right;
      const spaceLeft = rect.left;

      let dockSide: "left" | "right";
      let width = targetRailW;
      let left: number;

      // R27 Strict Non-Overlap Rule: NEVER clamp [left, left + width] onto [rect.left, rect.right]!
      if (spaceRight >= targetRailW + gap + edgePad) {
        dockSide = "right";
        left = Math.round(rect.right + gap);
      } else if (spaceLeft >= targetRailW + gap + edgePad) {
        dockSide = "left";
        left = Math.round(rect.left - targetRailW - gap);
      } else {
        dockSide = spaceRight >= spaceLeft ? "right" : "left";
        const avail = Math.floor(
          (dockSide === "right" ? spaceRight : spaceLeft) - gap - edgePad
        );
        if (avail < 124) {
          return;
        }
        width = Math.min(targetRailW, avail);
        left =
          dockSide === "right"
            ? Math.round(rect.right + gap)
            : Math.round(rect.left - width - gap);
      }

      const headerBottom = headerBarRef.current?.getBoundingClientRect().bottom ?? 64;
      const minSafeTop = Math.max(64, Math.ceil(headerBottom) + 10);
      const railH = Math.min(440, Math.max(240, vh - minSafeTop - 16));
      const idealTop = rect.top + rect.height / 2 - railH / 2;
      const top = Math.max(minSafeTop, Math.min(vh - railH - 16, idealTop));

      setPeekState({ deck, dockSide, left, top, width, height: railH });
    },
    []
  );

  const handleScheduleHidePeek = useCallback(() => {
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      if (!railHoveredRef.current) setPeekState(null);
    }, 175);
  }, []);

  const decks = data?.decks ?? [];
  const dedupedCount = data?.deduped_count ?? 0;

  return (
    <div className="space-y-3">
      {/* Header Telemetry & Auto-Peek Versions Toggle */}
      <div ref={headerBarRef} className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--atlas-ink)]">
            <LanternSlideIcon size={15} />
            <span className="tabular-nums">
              {scope === "project" ? "本课题 PPT" : "PPT 演示文稿"}（
              {formatNumber(data?.total_decks ?? decks.length)} 份）
            </span>
          </span>
          {dedupedCount > 0 && (
            <span className="px-2 py-0.5 rounded-full text-[10.5px] bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)] font-medium tabular-nums">
              已归并 {formatNumber(dedupedCount)} 份重复/旧版
            </span>
          )}
          {data?.coverage && data.coverage.total_pptx > 0 && (
            <span className="atlas-soft-chip px-2 py-0.5 rounded-full text-[10px] font-mono text-[var(--atlas-ink-secondary)] tabular-nums">
              已索引{" "}
              {formatNumber(
                data.coverage.canonical_indexed ??
                  data.coverage.decks_indexed ??
                  data.total_decks
              )}{" "}
              / {formatNumber(data.coverage.canonical_total ?? data.coverage.total_pptx)} 份
              {data.coverage.slides_indexed > 0
                ? ` · ${formatNumber(data.coverage.slides_indexed)} 页`
                : ""}
            </span>
          )}
        </div>

        <IconActionBtn
          icon={<Sparkles className="w-3.5 h-3.5" />}
          active={autoPeekVersions}
          label={
            autoPeekVersions
              ? "展开历史版本（已开启）"
              : "展开历史版本"
          }
          onClick={() => setAutoPeekVersions((v) => !v)}
        />
      </div>

      {loading && decks.length === 0 ? (
        <GeometricSkeleton rows={compact ? 2 : 3} />
      ) : decks.length === 0 ? (
        <EmptyGeometry
          title="暂无匹配的 PPTX 幻灯片"
          subtitle="可清空筛选词或切换课题查看全部汇报与组会演示文稿。"
        />
      ) : (
        <div
          className={`grid items-start gap-3 ${
            compact
              ? "grid-cols-1 sm:grid-cols-2"
              : "grid-cols-1 md:grid-cols-2 lg:grid-cols-3"
          }`}
        >
          {decks.map((deck) => (
            <OrganicPptCard
              key={deck.family_id}
              deck={deck}
              compact={compact}
              theme={theme}
              ctrlHeld={ctrlHeld}
              autoPeekVersions={autoPeekVersions}
              projectMap={projectMap}
              onTriggerPeek={handleTriggerPeek}
              onScheduleHidePeek={handleScheduleHidePeek}
              onOpenSlides={onOpenSlides}
              onOpenProject={onOpenProject}
              onOpenAction={onOpenAction}
            />
          ))}
        </div>
      )}

      {/* Floating Frameless Dual-Edge Luminous Scrollable Slide-Peek Rail */}
      <FramelessSlidePeekRail
        peek={peekState}
        theme={theme}
        onEnterRail={() => {
          railHoveredRef.current = true;
          if (hideTimerRef.current !== null) {
            window.clearTimeout(hideTimerRef.current);
            hideTimerRef.current = null;
          }
        }}
        onLeaveRail={() => {
          railHoveredRef.current = false;
          handleScheduleHidePeek();
        }}
        onSelectSlide={(fileId, slideNo, title) => {
          setPeekState(null);
          onOpenSlides(fileId, slideNo, title);
        }}
      />
    </div>
  );
}
