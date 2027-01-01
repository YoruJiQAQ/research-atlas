import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Hexagon,
  Microscope,
  Search,
  Sparkles,
  X,
  ZoomIn,
} from "lucide-react";
import {
  ApertureReticleIcon,
  DetentSwitch,
  IconActionBtn,
  LanternSlideIcon,
  UsageHelpPopover,
} from "./TactileUI";
import {
  CopyPathButton,
  InlineFileThumb,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import { triggerExternalOpenAtPage } from "./PaginatedDocumentModal";
import { registerUiStateProvider } from "../lib/navHistory";
import { atlasApi } from "../lib/api";
import {
  cleanCaptionText,
  dedupeVendorModel,
  formatBytes,
  formatInstrumentMetaValue,
  formatMagnification,
  formatNumber,
  formatProvenanceMethod,
  formatProvenanceState,
  HIDDEN_INSTRUMENT_META_KEYS,
  INSTRUMENT_META_LABELS,
  isDiffractionMedia,
  normalizeThumbUrl,
} from "../lib/format";
import type {
  MediaAssetRecord,
  OpenActionKind,
  ProjectSummary,
  SearchHit,
  SlidesResponse,
} from "../types/atlas";
import type {
  PptSlideExtended,
  SlideInspectorTarget,
  ThemeMode,
} from "../types/ui";
import {
  EmptyGeometry,
  FileTypeGlyph,
  GeometricSkeleton,
} from "./Glyphs";
import { OrganicMicroscopyDeck } from "./OrganicMicroscopyDeck";
import { OrganicPptDeck } from "./OrganicPptDeck";

type GallerySectionMode = "microscopy" | "slides";

function buildHighResThumbUrl(rawUrl: string | null | undefined): string {
  const norm = normalizeThumbUrl(rawUrl);
  if (!norm) return "";
  if (norm.includes("max_px=")) {
    return norm.replace(/max_px=\d+/i, "max_px=1024");
  }
  return `${norm}${norm.includes("?") ? "&" : "?"}max_px=1024`;
}

function resolveSlideDisplayTitle(slide: PptSlideExtended): string {
  const rawTitle = cleanCaptionText(slide.title);
  // Treat empty or bare page-number titles (e.g. "26") cleanly
  if (rawTitle && !/^\d{1,3}$/.test(rawTitle)) {
    return rawTitle;
  }
  const cleanBody = cleanCaptionText(slide.body_text);
  if (cleanBody) {
    const firstLine = cleanBody.split(/[\n。；;]/)[0]?.trim();
    if (firstLine && firstLine.length >= 2) {
      return firstLine.length > 48 ? `${firstLine.slice(0, 46)}…` : firstLine;
    }
  }
  return `第 ${slide.slide_no} 页`;
}

function cleanSlideBodyText(rawBody: string | null | undefined, displayTitle: string): string {
  if (!rawBody) return "";
  const lines = rawBody
    .replace(/[\u000b\u000c\r]+/g, "\n")
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !/^\d{1,3}$/.test(l));

  if (lines.length === 0) return "";
  const norm = (s: string) =>
    s.toLowerCase().replace(/[\s:：\-—·•.,，。!！?？[\]()（）【】「」]+/g, "");
  const titleNorm = norm(displayTitle);
  if (titleNorm.length >= 2) {
    const firstNorm = norm(lines[0]);
    if (
      firstNorm === titleNorm ||
      (firstNorm.length > 0 &&
        (firstNorm.startsWith(titleNorm) || titleNorm.startsWith(firstNorm)) &&
        Math.min(firstNorm.length, titleNorm.length) / Math.max(firstNorm.length, titleNorm.length) > 0.72)
    ) {
      lines.shift();
    }
  }
  return lines.join("\n").trim();
}

function parsePipeTables(tablesText: string): Array<string[][]> | null {
  const cleaned = tablesText.replace(/[\u000b\u000c\r]+/g, "\n").trim();
  if (!cleaned || !cleaned.includes("|")) return null;

  const blocks = cleaned.split(/\n{2,}/);
  const parsed: Array<string[][]> = [];

  for (const block of blocks) {
    const lines = block
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean);
    const pipeLines = lines.filter((l) => l.includes("|"));
    if (pipeLines.length === 0) continue;

    const rows: string[][] = [];
    for (const line of pipeLines) {
      // Skip pure markdown separator rows like |---|---|
      if (/^\|?[\s:-]+\|[\s|:-]*$/.test(line)) continue;
      const trimmed = line.replace(/^\|/, "").replace(/\|$/, "");
      const cells = trimmed.split("|").map((c) => cleanCaptionText(c));
      if (cells.some((c) => c.length > 0)) {
        rows.push(cells);
      }
    }
    if (rows.length > 0) parsed.push(rows);
  }

  return parsed.length > 0 ? parsed : null;
}

/* ---------------------------------------------------------------------------
 * Reusable PPT 逐页透视 Modal / Drawer
 * --------------------------------------------------------------------------- */
export function SlideDeckModal({
  target,
  onClose,
  onOpenAction,
}: {
  target: SlideInspectorTarget | null;
  onClose: () => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  const [data, setData] = useState<SlidesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeSlideNo, setActiveSlideNo] = useState<number>(1);
  const [zoomImageUrl, setZoomImageUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!target) {
      setData(null);
      setZoomImageUrl(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    setZoomImageUrl(null);
    setActiveSlideNo(target.initialSlideNo ?? 1);
    atlasApi
      .getSlides(target.fileId)
      .then((res) => {
        if (!cancelled) {
          setData(res);
          const wanted = target.initialSlideNo ?? 1;
          const hasWanted = res.slides.some((s) => s.slide_no === wanted);
          setActiveSlideNo(hasWanted ? wanted : res.slides[0]?.slide_no ?? 1);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "加载 PPT 幻灯片失败");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [target]);

  const slides = (data?.slides ?? []) as PptSlideExtended[];
  const activeIdx = slides.findIndex((s) => s.slide_no === activeSlideNo);
  const activeSlide = activeIdx >= 0 ? slides[activeIdx] : slides[0] ?? null;

  const parsedTables = useMemo(
    () => (activeSlide?.tables_text ? parsePipeTables(activeSlide.tables_text) : null),
    [activeSlide]
  );

  useEffect(() => {
    if (!target) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        if (zoomImageUrl) setZoomImageUrl(null);
        else onClose();
      } else if (!zoomImageUrl && e.key === "ArrowRight" && activeIdx >= 0 && activeIdx < slides.length - 1) {
        setActiveSlideNo(slides[activeIdx + 1].slide_no);
      } else if (!zoomImageUrl && e.key === "ArrowLeft" && activeIdx > 0) {
        setActiveSlideNo(slides[activeIdx - 1].slide_no);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [target, onClose, activeIdx, slides, zoomImageUrl]);

  const galleryImages = useMemo(() => {
    const out: string[] = [];
    const seen = new Set<string>();
    const pushUrl = (raw: string | null | undefined) => {
      const u = normalizeThumbUrl(raw);
      if (!u || seen.has(u)) return;
      seen.add(u);
      out.push(u);
    };
    if (activeSlide?.embedded_image_urls) {
      for (const u of activeSlide.embedded_image_urls) pushUrl(u);
    }
    // Only fall back to slide.thumb_url if there are no embedded images (eliminates duplicate hero image!)
    if (out.length === 0 && activeSlide?.thumb_url) {
      pushUrl(activeSlide.thumb_url);
    }
    return out;
  }, [activeSlide]);

  const activeDisplayTitle = useMemo(
    () => (activeSlide ? resolveSlideDisplayTitle(activeSlide) : ""),
    [activeSlide]
  );

  const cleanedSlideBody = useMemo(
    () =>
      activeSlide ? cleanSlideBodyText(activeSlide.body_text, activeDisplayTitle) : "",
    [activeSlide, activeDisplayTitle]
  );

  return (
    <AnimatePresence>
      {target && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`PPT 逐页透视：${data?.file.name ?? target.title ?? "幻灯片"}`}
          data-slide-deck-modal="true"
          data-calm-zone="true"
          className="fixed inset-0 z-[105] flex items-center justify-center p-4"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/50 backdrop-blur-[2px]"
          />
          <motion.div
            initial={{ opacity: 0, scale: 0.97, y: 10 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 10 }}
            transition={{ type: "spring", stiffness: 360, damping: 30 }}
            className="relative z-10 w-full max-w-5xl h-[85vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] shadow-2xl flex flex-col overflow-hidden"
          >
            {/* Header */}
            <div className="px-5 py-3.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/75 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2.5 min-w-0">
                <LanternSlideIcon size={17} />
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-[var(--atlas-ink)] truncate">
                    {data?.file.name ?? target.title ?? "PPT 逐页透视"}
                  </h3>
                  {data && (
                    <div className="text-[11px] font-mono text-[var(--atlas-ink-muted)] truncate">
                      {data.file.rel_path} · 共 {data.total_slides} 页 · {formatBytes(data.file.size_bytes)}
                    </div>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {data && (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        triggerExternalOpenAtPage({
                          absPath: data.file.abs_path,
                          relPath: data.file.rel_path,
                          fileId: data.file.id,
                          page: activeSlide?.slide_no ?? activeSlideNo,
                          unitLabel: `Slide #${activeSlide?.slide_no ?? activeSlideNo}`,
                        })
                      }
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-[11px] font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-92 transition-opacity shadow-2xs"
                      title="直接用外部程序打开并跳转到当前幻灯片页码"
                    >
                      <span>外部打开第 {activeSlide?.slide_no ?? activeSlideNo} 页</span>
                      <ArrowUpRight className="w-3.5 h-3.5" />
                    </button>
                    <IconActionBtn
                      tone="accent"
                      tooltipSide="bottom"
                      icon={<ExternalLink className="w-3.5 h-3.5" />}
                      label="打开原 PPTX"
                      onClick={() => onOpenAction("default_app", { path: data.file.abs_path })}
                    />
                    <CopyPathButton
                      absPath={data.file.abs_path}
                      relPath={data.file.rel_path}
                      fileId={data.file.id}
                      fileName={data.file.name}
                      workspaceId={data.file.workspace_id}
                      projectId={data.file.project_id}
                    />
                  </>
                )}
                <IconActionBtn
                  tooltipSide="bottom"
                  icon={<X className="w-4 h-4" />}
                  label="关闭 (Esc)"
                  onClick={onClose}
                />
              </div>
            </div>

            {/* Body */}
            <div className="flex-1 min-h-0 flex flex-col md:flex-row">
              {loading && (
                <div className="p-6 w-full">
                  <GeometricSkeleton rows={4} />
                </div>
              )}
              {error && !loading && (
                <div className="p-6 text-xs text-[var(--atlas-danger)]">{error}</div>
              )}
              {!loading && !error && slides.length === 0 && (
                <div className="p-6 w-full">
                  <EmptyGeometry title="未提取到幻灯片页面" subtitle="该 PPTX 可能为空文档或受加密保护，可点击右上角打开原文件查看。" />
                </div>
              )}

              {!loading && !error && slides.length > 0 && (
                <>
                  {/* Left Slide Strip */}
                  <aside className="md:w-64 border-b md:border-b-0 md:border-r border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/40 overflow-y-auto p-2.5 space-y-1.5 max-h-44 md:max-h-none">
                    {slides.map((slide) => {
                      const active = slide.slide_no === activeSlide?.slide_no;
                      const displayTitle = resolveSlideDisplayTitle(slide);
                      return (
                        <div
                          key={slide.id}
                          className={`group/srow relative rounded-[var(--atlas-radius-sm)] border transition-colors ${
                            active
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)]/45 text-[var(--atlas-ink)]"
                              : "border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-border-strong)]"
                          }`}
                        >
                          <button
                            type="button"
                            onClick={(e) => {
                              if ((e.ctrlKey || e.metaKey) && data) {
                                triggerExternalOpenAtPage({
                                  absPath: data.file.abs_path,
                                  relPath: data.file.rel_path,
                                  fileId: data.file.id,
                                  page: slide.slide_no,
                                  unitLabel: `Slide #${slide.slide_no}`,
                                });
                                return;
                              }
                              setActiveSlideNo(slide.slide_no);
                            }}
                            className="w-full text-left p-2.5 pr-7"
                          >
                            <div className="flex items-center justify-between text-[10px] font-mono tabular-nums text-[var(--atlas-ink-muted)]">
                              <span>Slide #{slide.slide_no}</span>
                              {slide.embedded_media_count > 0 && (
                                <span className="text-[var(--atlas-accent)]">
                                  {slide.embedded_media_count} 图
                                </span>
                              )}
                            </div>
                            <div className="mt-0.5 text-xs font-medium text-[var(--atlas-ink)] line-clamp-2">
                              {displayTitle}
                            </div>
                          </button>
                          {data && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                triggerExternalOpenAtPage({
                                  absPath: data.file.abs_path,
                                  relPath: data.file.rel_path,
                                  fileId: data.file.id,
                                  page: slide.slide_no,
                                  unitLabel: `Slide #${slide.slide_no}`,
                                });
                              }}
                              title={`外部打开第 ${slide.slide_no} 页 (Ctrl+点击)`}
                              className="absolute top-2 right-1.5 w-5 h-5 rounded flex items-center justify-center text-[var(--atlas-ink-muted)] hover:text-white hover:bg-[var(--atlas-accent)] opacity-0 group-hover/srow:opacity-100 transition-opacity"
                            >
                              <ArrowUpRight className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </aside>

                  {/* Right Active Slide Stage */}
                  {activeSlide && (
                    <div className="flex-1 overflow-y-auto p-5 space-y-4">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="px-2 py-0.5 rounded font-mono text-xs font-semibold bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] tabular-nums">
                            Slide {activeSlide.slide_no} / {slides.length}
                          </span>
                          {(galleryImages.length > 0 || activeSlide.embedded_media_count > 0) && (
                            <span className="px-2 py-0.5 rounded text-[11px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                              内嵌 {galleryImages.length || activeSlide.embedded_media_count} 张影像
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            disabled={activeIdx <= 0}
                            onClick={() =>
                              activeIdx > 0 && setActiveSlideNo(slides[activeIdx - 1].slide_no)
                            }
                            className="p-1.5 rounded border border-[var(--atlas-border)] disabled:opacity-40 hover:border-[var(--atlas-accent)]"
                            title="上一页 (←)"
                          >
                            <ChevronLeft className="w-4 h-4" />
                          </button>
                          <button
                            type="button"
                            disabled={activeIdx < 0 || activeIdx >= slides.length - 1}
                            onClick={() =>
                              activeIdx < slides.length - 1 &&
                              setActiveSlideNo(slides[activeIdx + 1].slide_no)
                            }
                            className="p-1.5 rounded border border-[var(--atlas-border)] disabled:opacity-40 hover:border-[var(--atlas-accent)]"
                            title="下一页 (→)"
                          >
                            <ChevronRight className="w-4 h-4" />
                          </button>
                        </div>
                      </div>

                      {/* Single Deduplicated Adaptive Slide Image Gallery (Zero Duplicate Hero Banner!) */}
                      {galleryImages.length > 0 && (
                        <div className="space-y-2">
                          <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                            页面内嵌显微图与图表
                          </div>
                          {galleryImages.length === 1 ? (
                            <button
                              type="button"
                              onClick={() => setZoomImageUrl(galleryImages[0])}
                              className="group relative w-full rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-subtle)] overflow-hidden flex items-center justify-center p-2 hover:border-[var(--atlas-accent)] transition-colors"
                            >
                              <img
                                src={galleryImages[0]}
                                alt={`Slide ${activeSlide.slide_no} 图 1`}
                                loading="eager"
                                className="max-h-80 max-w-full object-contain group-hover:scale-[1.015] transition-transform duration-200"
                              />
                              <span className="absolute bottom-2 right-2 p-1.5 rounded bg-slate-950/75 text-white opacity-0 group-hover:opacity-100 transition-opacity">
                                <ZoomIn className="w-3.5 h-3.5" />
                              </span>
                            </button>
                          ) : (
                            <div
                              className={`grid gap-2.5 ${
                                galleryImages.length <= 4
                                  ? "grid-cols-2"
                                  : "grid-cols-2 sm:grid-cols-3"
                              }`}
                            >
                              {galleryImages.map((imgUrl, idx) => (
                                <button
                                  key={`${activeSlide.id}-img-${idx}`}
                                  type="button"
                                  onClick={() => setZoomImageUrl(imgUrl)}
                                  className="group relative rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-subtle)] overflow-hidden aspect-[4/3] flex items-center justify-center hover:border-[var(--atlas-accent)] transition-colors"
                                >
                                  <img
                                    src={imgUrl}
                                    alt={`Slide ${activeSlide.slide_no} 图 ${idx + 1}`}
                                    loading="lazy"
                                    className="w-full h-full object-contain group-hover:scale-[1.03] transition-transform duration-200"
                                    onError={(e) => {
                                      (e.currentTarget.parentElement as HTMLElement).style.display = "none";
                                    }}
                                  />
                                  <span className="absolute bottom-1.5 right-1.5 p-1 rounded bg-slate-950/70 text-white opacity-0 group-hover:opacity-100 transition-opacity">
                                    <ZoomIn className="w-3.5 h-3.5" />
                                  </span>
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      )}

                      {/* Slide Title & Deduplicated Body */}
                      <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/45 p-5 space-y-3">
                        <h4 className="text-base font-semibold text-[var(--atlas-ink)]">
                          {activeDisplayTitle}
                        </h4>
                        {cleanedSlideBody ? (
                          <div className="text-xs leading-relaxed whitespace-pre-wrap text-[var(--atlas-ink-secondary)]">
                            {cleanedSlideBody}
                          </div>
                        ) : galleryImages.length === 0 ? (
                          <p className="text-xs italic text-[var(--atlas-ink-muted)]">
                            （本页以图像/公式为主，无正文文本块）
                          </p>
                        ) : null}
                      </div>

                      {/* Styled HTML Table Parser for Pipe-Delimited Slide Tables (High #2) */}
                      {activeSlide.tables_text && (
                        <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] p-4 space-y-2.5">
                          <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                            页面数据表格
                          </div>
                          {parsedTables ? (
                            <div className="space-y-3 overflow-x-auto">
                              {parsedTables.map((rows, tIdx) => (
                                <table
                                  key={tIdx}
                                  className="w-full border-collapse text-xs tabular-nums"
                                >
                                  <thead>
                                    <tr className="bg-[var(--atlas-surface-elevated)]">
                                      {rows[0].map((cell, cIdx) => (
                                        <th
                                          key={cIdx}
                                          className="border border-[var(--atlas-border)] px-2.5 py-1.5 text-left font-semibold text-[var(--atlas-ink)]"
                                        >
                                          {cell || "—"}
                                        </th>
                                      ))}
                                    </tr>
                                  </thead>
                                  {rows.length > 1 && (
                                    <tbody>
                                      {rows.slice(1).map((row, rIdx) => (
                                        <tr
                                          key={rIdx}
                                          className="odd:bg-[var(--atlas-surface)] even:bg-[var(--atlas-surface-elevated)]/35"
                                        >
                                          {row.map((cell, cIdx) => (
                                            <td
                                              key={cIdx}
                                              className="border border-[var(--atlas-border)] px-2.5 py-1.5 text-[var(--atlas-ink-secondary)]"
                                            >
                                              {cell || "—"}
                                            </td>
                                          ))}
                                        </tr>
                                      ))}
                                    </tbody>
                                  )}
                                </table>
                              ))}
                            </div>
                          ) : (
                            <pre className="text-[11px] font-mono whitespace-pre-wrap text-[var(--atlas-ink-secondary)] overflow-x-auto">
                              {activeSlide.tables_text.replace(/[\u000b\u000c\r]+/g, "\n")}
                            </pre>
                          )}
                        </div>
                      )}

                      {activeSlide.speaker_notes && (
                        <div className="rounded-[var(--atlas-radius-md)] border border-dashed border-[var(--atlas-accent)]/50 bg-[var(--atlas-accent-soft)]/30 p-4 space-y-1">
                          <div className="text-[11px] font-semibold text-[var(--atlas-accent)]">
                            演讲者备注
                          </div>
                          <p className="text-xs leading-relaxed whitespace-pre-wrap text-[var(--atlas-ink)]">
                            {activeSlide.speaker_notes.replace(/[\u000b\u000c\r]+/g, "\n").trim()}
                          </p>
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          </motion.div>

          {/* Click-to-Zoom Embedded Slide Image Overlay */}
          <AnimatePresence>
            {zoomImageUrl && (
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                onClick={() => setZoomImageUrl(null)}
                className="fixed inset-0 z-[110] bg-slate-950/85 backdrop-blur-xs flex items-center justify-center p-6 cursor-zoom-out"
              >
                <img
                  src={zoomImageUrl}
                  alt="放大预览"
                  className="max-h-[90vh] max-w-[92vw] object-contain rounded-lg shadow-2xl border border-white/15"
                />
                <button
                  type="button"
                  onClick={() => setZoomImageUrl(null)}
                  className="absolute top-5 right-5 p-2 rounded-full bg-slate-900/90 text-white hover:bg-slate-800"
                >
                  <X className="w-5 h-5" />
                </button>
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}
    </AnimatePresence>
  );
}

/* ---------------------------------------------------------------------------
 * Reusable Micrograph Lightbox Modal
 * --------------------------------------------------------------------------- */
export function MediaLightboxModal({
  media,
  projectName,
  onClose,
  onOpenProject,
  onOpenAction,
}: {
  media: MediaAssetRecord | null;
  projectName?: string | null;
  onClose: () => void;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}) {
  useEffect(() => {
    if (!media) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [media, onClose]);

  const extraMetaEntries = useMemo(() => {
    if (!media?.instrument_meta) return [];
    return Object.entries(media.instrument_meta)
      .filter(
        ([k, v]) =>
          !HIDDEN_INSTRUMENT_META_KEYS.has(k) &&
          v !== null &&
          v !== undefined &&
          String(v).trim() !== ""
      )
      .slice(0, 12);
  }, [media]);

  const diffInfo = useMemo(() => (media ? isDiffractionMedia(media) : null), [media]);
  const [occurrencesExpanded, setOccurrencesExpanded] = useState(false);

  useEffect(() => {
    setOccurrencesExpanded(false);
  }, [media?.id]);

  const provenanceInfo = useMemo(() => {
    if (!media) return null;
    const tier = media.provenance_tier || "";
    const occurrences = media.occurrences ?? [];
    const verifiedCap = cleanCaptionText(media.verified_caption || "");
    const contextHint = cleanCaptionText(media.context_hint || "");
    const fallbackCap = cleanCaptionText(media.inherited_caption || "");
    const isFolderOnly = tier === "folder_context";
    const tierMap: Record<string, string> = {
      exact_embed: "嵌入原图匹配",
      dhash_match: "哈希视觉匹配",
      dhash_ambiguous: `疑似同源 · 并列 ${Math.max(2, occurrences.length)} 处`,
      sibling_log: "同目录说明",
      folder_context: "目录上下文",
    };
    return {
      tier,
      badgeLabel: tier ? tierMap[tier] ?? tier : "",
      occurrences,
      verifiedCap: verifiedCap || (!isFolderOnly ? fallbackCap : ""),
      contextHint: contextHint || (isFolderOnly ? fallbackCap : ""),
    };
  }, [media]);

  return (
    <AnimatePresence>
      {media && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`显微图预览：${media.name}`}
          data-media-lightbox-modal="true"
          data-calm-zone="true"
          className="fixed inset-0 z-[105] flex items-center justify-center p-4"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/60 backdrop-blur-[2px]"
          />
          <motion.div
            initial={{ opacity: 0, scale: 0.96 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.96 }}
            transition={{ type: "spring", stiffness: 380, damping: 32 }}
            className="relative z-10 w-full max-w-5xl max-h-[88vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] shadow-2xl overflow-hidden grid grid-cols-1 lg:grid-cols-12"
          >
            {/* Left Image Stage (Zero Letterbox Black Bars) */}
            <div className="lg:col-span-7 bg-[var(--atlas-surface-subtle)] border-b lg:border-b-0 lg:border-r border-[var(--atlas-border)] flex items-center justify-center p-4 min-h-[280px] relative">
              {media.thumb_url ? (
                <img
                  src={buildHighResThumbUrl(media.thumb_url)}
                  alt={media.name}
                  className="block max-h-[72vh] max-w-full w-auto h-auto object-contain rounded-[8px] bg-white border border-[var(--atlas-border)] shadow-lg"
                />
              ) : (
                <div className="text-[var(--atlas-ink-muted)] text-xs flex flex-col items-center gap-2">
                  <Microscope className="w-8 h-8 opacity-60" />
                  <span>暂无预览缩略图</span>
                </div>
              )}
              <span className="absolute top-3 left-3 px-2 py-0.5 rounded font-mono text-[10px] uppercase bg-slate-900/82 text-white border border-white/15 backdrop-blur-xs">
                {media.modality} · {media.format}
              </span>
            </div>

            {/* Right Metadata Inspector */}
            <div className="lg:col-span-5 flex flex-col max-h-[88vh]">
              <div className="px-4 py-3 border-b border-[var(--atlas-border)] flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-[var(--atlas-ink)] break-all">
                    {media.name}
                  </h3>
                  <div className="mt-0.5 text-[10.5px] font-mono text-[var(--atlas-ink-muted)] truncate">
                    {media.rel_path}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  className="p-1 rounded text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)]"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-4">
                {/* Action Row */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <IconActionBtn
                    tone="accent"
                    icon={<ExternalLink className="w-3.5 h-3.5" />}
                    label="打开原图"
                    onClick={() => onOpenAction("default_app", { path: media.abs_path })}
                  />
                  <CopyPathButton
                    absPath={media.abs_path}
                    relPath={media.rel_path}
                    fileId={media.file_id}
                    mediaId={media.id}
                    fileName={media.name}
                    workspaceId={media.workspace_id}
                    projectId={media.project_id}
                  />
                  {media.project_id && (
                    <button
                      type="button"
                      onClick={() => {
                        onClose();
                        onOpenProject(media.project_id!);
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-accent)]/40 bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                    >
                      <Hexagon className="w-3 h-3" /> {projectName || media.project_id}
                    </button>
                  )}
                </div>

                {/* Honest Provenance & Caption Block (Separates Verified Caption vs Folder Context + Expandable Occurrences) */}
                {provenanceInfo &&
                  (provenanceInfo.verifiedCap ||
                    provenanceInfo.contextHint ||
                    provenanceInfo.occurrences.length > 0) && (
                    <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-orbit)]/45 bg-[var(--atlas-orbit-soft)]/35 p-3 space-y-2">
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-semibold text-[var(--atlas-ink)]">
                        <Sparkles className="w-3.5 h-3.5 text-[var(--atlas-orbit)]" />
                        <span>
                          {provenanceInfo.verifiedCap
                            ? "继承自 PPT / 文档图注"
                            : "目录上下文提示"}
                        </span>
                        {provenanceInfo.badgeLabel && (
                          <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]">
                            {provenanceInfo.badgeLabel}
                          </span>
                        )}
                      </div>
                      {provenanceInfo.verifiedCap && (
                        <p className="text-xs leading-relaxed text-[var(--atlas-ink)]">
                          {provenanceInfo.verifiedCap}
                        </p>
                      )}
                      {provenanceInfo.contextHint &&
                        provenanceInfo.contextHint !== provenanceInfo.verifiedCap && (
                          <div className="rounded px-2 py-1.5 bg-[var(--atlas-surface)]/80 border border-[var(--atlas-border)] text-[11px] text-[var(--atlas-ink-secondary)]">
                            <span className="font-medium text-[var(--atlas-ink-muted)] mr-1">
                              目录上下文：
                            </span>
                            {provenanceInfo.contextHint}
                          </div>
                        )}
                      {provenanceInfo.occurrences.length > 1 ? (
                        <div className="pt-1 border-t border-[var(--atlas-border)]/70 space-y-1">
                          <button
                            type="button"
                            onClick={() => setOccurrencesExpanded((v) => !v)}
                            className="text-[10.5px] font-medium text-[var(--atlas-accent)] hover:underline"
                          >
                            {occurrencesExpanded
                              ? "收起候选出处"
                              : `展开全部 ${provenanceInfo.occurrences.length} 处候选匹配`}
                          </button>
                          {occurrencesExpanded && (
                            <div className="space-y-1">
                              {provenanceInfo.occurrences.map((occ, idx) => {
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
                                          projectId: media.project_id,
                                          projectName,
                                        },
                                        e.currentTarget
                                      )
                                    }
                                    onMouseLeave={() =>
                                      scheduleDismissUniversalPeek()
                                    }
                                    className="px-2 py-1 rounded bg-[var(--atlas-surface)] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] text-[10px] font-mono text-[var(--atlas-ink-secondary)] flex items-center gap-1.5 transition-colors cursor-pointer"
                                  >
                                    <FileTypeGlyph
                                      name={cName}
                                      relPath={occ.container_rel_path}
                                      size={14}
                                    />
                                    <span className="truncate">
                                      {cName}
                                      {occ.slide_number
                                        ? ` · P${occ.slide_number}`
                                        : ""}{" "}
                                      · {formatProvenanceMethod(occ.match_method)}
                                      {occ.match_distance !== null &&
                                      occ.match_distance !== undefined
                                        ? ` · Δ=${occ.match_distance}`
                                        : ""}
                                      {occ.evidence_state
                                        ? ` · ${formatProvenanceState(
                                            occ.evidence_state
                                          )}`
                                        : ""}
                                    </span>
                                  </div>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      ) : media.inherited_from.length > 0 ? (
                        <div className="flex flex-wrap gap-1 pt-1">
                          {media.inherited_from.map((src, i) => {
                            const srcAny = src as {
                              file_id?: string | null;
                              doc_id?: string | null;
                              rel_path?: string | null;
                              slide_no?: number | null;
                              label: string;
                              match_method: string;
                            };
                            const srcFileId =
                              srcAny.file_id ||
                              (srcAny.doc_id ? srcAny.doc_id.split(":")[0] : null);
                            const cleanLbl = cleanCaptionText(src.label);
                            return (
                              <span
                                key={i}
                                onMouseEnter={(e) => {
                                  if (srcFileId || srcAny.rel_path) {
                                    triggerUniversalPeek(
                                      {
                                        fileId: srcFileId,
                                        name: cleanLbl,
                                        relPath: srcAny.rel_path,
                                        slideNo: srcAny.slide_no ?? undefined,
                                        projectId: media.project_id,
                                        projectName,
                                      },
                                      e.currentTarget
                                    );
                                  }
                                }}
                                onMouseLeave={() =>
                                  scheduleDismissUniversalPeek()
                                }
                                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono bg-[var(--atlas-surface)] border border-[var(--atlas-border)] hover:border-[var(--atlas-accent)] text-[var(--atlas-ink-secondary)] transition-colors"
                              >
                                <FileTypeGlyph
                                  name={cleanLbl}
                                  relPath={srcAny.rel_path}
                                  size={13}
                                />
                                <span>
                                  {formatProvenanceMethod(src.match_method)} ·{" "}
                                  {cleanLbl}
                                </span>
                              </span>
                            );
                          })}
                        </div>
                      ) : null}
                    </div>
                  )}

                {/* Native Instrument Metadata Grid */}
                <div className="space-y-2">
                  <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                    仪器标定参数
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-xs tabular-nums">
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">仪器型号</div>
                      <div className="font-medium text-[var(--atlas-ink)]">
                        {dedupeVendorModel(media.instrument_vendor, media.instrument_model) || "—"}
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
                          : formatMagnification(media.magnification) || media.magnification || "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">加速电压</div>
                      <div className="font-mono font-medium text-[var(--atlas-ink)]">
                        {media.accelerating_kv !== null ? `${media.accelerating_kv} kV` : "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">
                        {diffInfo?.isDiffraction ? "倒易空间" : "像素标尺"}
                      </div>
                      <div className="font-mono font-medium text-[var(--atlas-ink)]">
                        {diffInfo?.isDiffraction
                          ? "衍射空间（非实空间比例）"
                          : media.pixel_size_nm !== null &&
                              media.pixel_size_nm >= 0.001 &&
                              media.pixel_size_nm <= 5_000_000
                            ? media.pixel_size_nm >= 1000
                              ? `${(media.pixel_size_nm / 1000).toFixed(2)} µm/px`
                              : `${media.pixel_size_nm.toFixed(2)} nm/px`
                            : "—"}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">分辨率 / 大小</div>
                      <div className="font-mono text-[11px] text-[var(--atlas-ink)]">
                        {media.width_px && media.height_px
                          ? `${media.width_px}×${media.height_px}`
                          : "—"}{" "}
                        · {formatBytes(media.size_bytes)}
                      </div>
                    </div>
                    <div className="p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                      <div className="text-[10px] text-[var(--atlas-ink-muted)]">探测器 / WD</div>
                      <div className="font-mono text-[11px] text-[var(--atlas-ink)]">
                        {media.detector || "—"}
                        {media.working_distance_mm !== null
                          ? ` · ${media.working_distance_mm} mm`
                          : ""}
                      </div>
                    </div>
                    {media.selected_stream_path && (
                      <div className="col-span-2 p-2 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
                        <div className="text-[10px] text-[var(--atlas-ink-muted)]">
                          数据流路径
                        </div>
                        <div
                          className="font-mono text-[10.5px] text-[var(--atlas-ink)] truncate"
                          title={media.selected_stream_path}
                        >
                          {media.selected_stream_path}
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

                {media.ocr_text && (
                  <div className="space-y-1">
                    <div className="text-[11px] font-semibold text-[var(--atlas-ink-muted)]">
                      OCR 标尺 / 坐标轴提取
                    </div>
                    <pre className="p-2.5 rounded bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[11px] font-mono whitespace-pre-wrap text-[var(--atlas-ink-secondary)]">
                      {media.ocr_text}
                    </pre>
                  </div>
                )}
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}

/* ---------------------------------------------------------------------------
 * Main MediaGallery View (Organic Microscopy Engine + Deduplicated Organic PPTX Deck)
 * --------------------------------------------------------------------------- */
interface MediaGalleryProps {
  allProjects: ProjectSummary[];
  initialProjectId?: string;
  activeGroupId?: string;
  domain?: "research" | "general" | "all";
  theme?: ThemeMode;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
  onOpenSlides: (fileId: string, initialSlideNo?: number, title?: string) => void;
  onOpenLightbox?: (media: MediaAssetRecord) => void;
}

export function MediaGallery({
  allProjects,
  initialProjectId = "",
  activeGroupId = "all",
  domain = "all",
  theme = "light",
  onOpenProject,
  onOpenAction,
  onOpenSlides,
}: MediaGalleryProps) {
  const [section, setSection] = useState<GallerySectionMode>("microscopy");
  const [mediaQuery, setMediaQuery] = useState("");
  const [slideQuery, setSlideQuery] = useState("");
  const [projectId, setProjectId] = useState(initialProjectId);
  const [hasCaptionOnly, setHasCaptionOnly] = useState(false);
  const [showScratchDecks, setShowScratchDecks] = useState(false);

  const [mediaStats, setMediaStats] = useState<{
    totalAssets: number;
    totalFovs: number;
  }>({ totalAssets: 0, totalFovs: 0 });
  const [pptStats, setPptStats] = useState<{
    totalDecks: number;
    dedupedCount: number;
  }>({ totalDecks: 0, dedupedCount: 0 });

  const [slideHits, setSlideHits] = useState<SearchHit[]>([]);
  const slideHitAbortRef = useRef<AbortController | null>(null);

  const galleryHistoryRef = useRef({
    section,
    mediaQuery,
    slideQuery,
    projectId,
    hasCaptionOnly,
    showScratchDecks,
  });
  galleryHistoryRef.current = {
    section,
    mediaQuery,
    slideQuery,
    projectId,
    hasCaptionOnly,
    showScratchDecks,
  };

  useEffect(() => {
    return registerUiStateProvider("mediaGallery", {
      capture: () => ({ ...galleryHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof galleryHistoryRef.current>;
        if (snap.section === "microscopy" || snap.section === "slides") {
          setSection(snap.section);
        }
        if (typeof snap.mediaQuery === "string") setMediaQuery(snap.mediaQuery);
        if (typeof snap.slideQuery === "string") setSlideQuery(snap.slideQuery);
        if (typeof snap.projectId === "string") setProjectId(snap.projectId);
        if (typeof snap.hasCaptionOnly === "boolean") {
          setHasCaptionOnly(snap.hasCaptionOnly);
        }
        if (typeof snap.showScratchDecks === "boolean") {
          setShowScratchDecks(snap.showScratchDecks);
        }
      },
    });
  }, []);

  useEffect(() => {
    if (initialProjectId !== undefined) {
      setProjectId(initialProjectId);
    }
  }, [initialProjectId]);

  useEffect(() => {
    if (projectId && !allProjects.some((p) => p.id === projectId)) {
      setProjectId("");
    }
  }, [activeGroupId, allProjects, projectId]);

  // Preload organic PPT count badge cleanly on mount so `PPT幻灯片 N` always displays a real count
  useEffect(() => {
    let cancelled = false;
    atlasApi
      .getOrganicSlides({
        project_id: projectId || undefined,
        domain: activeGroupId !== "all" ? domain : undefined,
        group_id: activeGroupId !== "all" ? activeGroupId : undefined,
        include_children: true,
        include_scratch: false,
        limit: 1,
      })
      .then((res) => {
        if (!cancelled) {
          setPptStats({
            totalDecks: res.total_decks ?? res.decks.length,
            dedupedCount: res.deduped_count ?? 0,
          });
        }
      })
      .catch(() => {
        // Fallback silently if endpoint not restarted yet
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, activeGroupId, domain]);

  // Slide-page level FTS5 search hits when user types a query in PPT mode
  const fetchSlideHits = useCallback(async () => {
    slideHitAbortRef.current?.abort();
    const qTrim = slideQuery.trim();
    if (section !== "slides" || !qTrim) {
      setSlideHits([]);
      return;
    }
    const ctrl = new AbortController();
    slideHitAbortRef.current = ctrl;
    try {
      const res = await atlasApi.search(
        {
          q: qTrim,
          modality: "slide",
          project_id: projectId || undefined,
          domain: activeGroupId !== "all" ? domain : "all",
          group_id: activeGroupId !== "all" ? activeGroupId : undefined,
          limit: 24,
        },
        ctrl.signal
      );
      if (!ctrl.signal.aborted) setSlideHits(res.hits);
    } catch {
      // Ignore abort
    }
  }, [section, slideQuery, projectId, activeGroupId, domain]);

  useEffect(() => {
    const t = window.setTimeout(() => void fetchSlideHits(), 150);
    return () => window.clearTimeout(t);
  }, [fetchSlideHits]);

  const activeQueryValue = section === "slides" ? slideQuery : mediaQuery;
  const setActiveQueryValue = section === "slides" ? setSlideQuery : setMediaQuery;

  return (
    <div className="space-y-4">
      {/* Borderless Elevated Top Control Deck: Organic Microscopy vs Deduplicated PPTX Switcher */}
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <DetentSwitch<GallerySectionMode>
            layoutId="media-gallery-primary-mode"
            ariaLabel="显微图库与 PPT 切换"
            value={section}
            onChange={setSection}
            options={[
              {
                id: "microscopy",
                label:
                  mediaStats.totalFovs > 0
                    ? `电镜与实验图 (${formatNumber(mediaStats.totalFovs)})`
                    : "电镜与实验图",
                sublabel:
                  mediaStats.totalAssets > 0
                    ? `${formatNumber(mediaStats.totalAssets)} 图`
                    : undefined,
                icon: <ApertureReticleIcon size={14} />,
                accentTone: "accent",
              },
              {
                id: "slides",
                label:
                  pptStats.totalDecks > 0
                    ? `PPT 幻灯片 (${formatNumber(pptStats.totalDecks)})`
                    : "PPT 幻灯片",
                icon: <LanternSlideIcon size={14} />,
                accentTone: "orbit",
              },
            ]}
          />

          <div className="flex flex-wrap items-center gap-2">
            {section === "microscopy" ? (
              <button
                type="button"
                onClick={() => setHasCaptionOnly((v) => !v)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs border transition-colors ${
                  hasCaptionOnly
                    ? "border-[var(--atlas-orbit)] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)] font-medium"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                <Sparkles className="w-3 h-3" />
                仅看含图注
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setShowScratchDecks((v) => !v)}
                className={`px-2.5 py-1 rounded-full text-xs border transition-colors ${
                  showScratchDecks
                    ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]"
                }`}
              >
                {showScratchDecks ? "隐藏临时 PPT" : "包含临时 PPT"}
              </button>
            )}

            <UsageHelpPopover
              items={[
                "在多张同位置电镜图卡片上左右移动鼠标可快速切换信号",
                "点击图片卡片打开大图与并排对比窗口",
                "鼠标停留 PPT 卡片即可呼出侧边逐页预览条",
              ]}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative flex-1 min-w-[220px]">
            <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={activeQueryValue}
              onChange={(e) => setActiveQueryValue(e.target.value)}
              placeholder={
                section === "slides"
                  ? "搜索 PPT 文件名、页面标题、数据表或备注…"
                  : "搜索样品条件、信号通道 (HAADF / EDS / SAED) 或图注…"
              }
              className="w-full pl-8 pr-8 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-xs text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)]"
            />
            {activeQueryValue && (
              <button
                type="button"
                onClick={() => setActiveQueryValue("")}
                aria-label="清空筛选"
                className="absolute right-2 top-1/2 -translate-y-1/2 p-0.5 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          <select
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
            aria-label="按项目筛选"
            className="text-xs rounded-[var(--atlas-radius-sm)] px-2.5 py-1.5 border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] focus:outline-none focus:border-[var(--atlas-accent)]"
          >
            <option value="">全部项目</option>
            {allProjects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.short_label || p.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Main Section Stage */}
      {section === "microscopy" ? (
        <OrganicMicroscopyDeck
          scope="global"
          projectId={projectId}
          includeChildren={true}
          theme={theme}
          allProjects={allProjects}
          query={mediaQuery}
          hasCaptionOnly={hasCaptionOnly}
          onOpenProject={onOpenProject}
          onOpenAction={onOpenAction}
          onOpenSlides={onOpenSlides}
          onStatsChange={(st) =>
            setMediaStats({ totalAssets: st.totalAssets, totalFovs: st.totalFovs })
          }
        />
      ) : (
        <div className="space-y-4">
          {slideHits.length > 0 && (
            <div className="space-y-2">
              <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                逐页命中结果 ({slideHits.length})
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                {slideHits.map((hit) => {
                  const resolvedHitFileId =
                    hit.file_id || hit.entity_id.split(":")[0];
                  const slideNo = hit.slide_no ?? 1;
                  const slideThumb =
                    hit.thumb_url ||
                    `/api/slides/${encodeURIComponent(resolvedHitFileId)}/${slideNo}/thumb`;
                  return (
                    <div
                      key={`${hit.entity_id}-${hit.doc_id}`}
                      role="button"
                      tabIndex={0}
                      onMouseEnter={(e) =>
                        triggerUniversalPeek(
                          {
                            fileId: resolvedHitFileId,
                            name: hit.title,
                            ext: ".pptx",
                            relPath: hit.rel_path,
                            absPath: hit.abs_path,
                            projectId: hit.project_id,
                            projectName: hit.project_name,
                            humanSummary: hit.human_summary,
                            snippet: hit.snippet,
                            slideNo,
                            thumbUrl: slideThumb,
                            matchLocations: hit.match_locations,
                            activeQuery: slideQuery,
                          },
                          e.currentTarget
                        )
                      }
                      onMouseLeave={() => scheduleDismissUniversalPeek()}
                      onClick={(e) => {
                        if (e.ctrlKey || e.metaKey) {
                          triggerExternalOpenAtPage({
                            absPath: hit.abs_path,
                            relPath: hit.rel_path,
                            fileId: resolvedHitFileId,
                            page: slideNo,
                            unitLabel: `Slide #${slideNo}`,
                          });
                          return;
                        }
                        onOpenSlides(resolvedHitFileId, slideNo, hit.title);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          onOpenSlides(resolvedHitFileId, slideNo, hit.title);
                        }
                      }}
                      className="group/shit text-left p-3 rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] bg-[var(--atlas-surface)] hover:border-[var(--atlas-accent)] transition-colors flex items-start gap-3 cursor-pointer"
                    >
                      <InlineFileThumb
                        fileId={resolvedHitFileId}
                        thumbUrl={slideThumb}
                        name={hit.title}
                        ext=".pptx"
                        relPath={hit.rel_path}
                        absPath={hit.abs_path}
                        projectId={hit.project_id}
                        page={slideNo}
                        widthPx={88}
                        heightPx={58}
                        fitNaturalHeight
                        showExtBadge={false}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-1.5">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <FileTypeGlyph
                              name={hit.title}
                              ext=".pptx"
                              relPath={hit.rel_path}
                              size={15}
                            />
                            <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                              {cleanCaptionText(hit.title)}
                            </span>
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            <span className="px-2 py-0.5 rounded font-mono text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                              Slide #{slideNo}
                            </span>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                triggerExternalOpenAtPage({
                                  absPath: hit.abs_path,
                                  relPath: hit.rel_path,
                                  fileId: resolvedHitFileId,
                                  page: slideNo,
                                  unitLabel: `Slide #${slideNo}`,
                                });
                              }}
                              title={`外部打开第 ${slideNo} 页 (Ctrl+点击)`}
                              className="w-6 h-6 rounded flex items-center justify-center border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)] hover:text-white hover:bg-[var(--atlas-accent)] hover:border-[var(--atlas-accent)] transition-colors"
                            >
                              <ArrowUpRight className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        </div>
                        {hit.snippet && (
                          <p className="mt-1 text-xs text-[var(--atlas-ink-secondary)] line-clamp-2">
                            {cleanCaptionText(hit.snippet)}
                          </p>
                        )}
                        <div className="mt-1 text-[10px] font-mono text-[var(--atlas-ink-muted)] truncate">
                          {hit.rel_path}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <OrganicPptDeck
            scope="global"
            projectId={projectId}
            includeChildren={true}
            theme={theme}
            query={slideQuery}
            includeScratch={showScratchDecks}
            allProjects={allProjects}
            onOpenSlides={onOpenSlides}
            onOpenProject={onOpenProject}
            onOpenAction={onOpenAction}
            onCountChange={setPptStats}
          />
        </div>
      )}
    </div>
  );
}
