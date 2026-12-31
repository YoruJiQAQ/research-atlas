import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import {
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Compass,
  MessageSquarePlus,
  Minus,
  Plus,
  RotateCcw,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { resolveFileFormat } from "../lib/fileFormats";
import {
  dispatchCopyPathToast,
  extractNormalizedExt,
  formatNumber,
} from "../lib/format";
import {
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
} from "../lib/navHistory";
import type { PptSlideRecord } from "../types/atlas";
import type { DocHeadingItem, ThemeMode } from "../types/ui";
import {
  FormattedPaperModalView,
  isProseDocumentTarget,
} from "./FormattedPaperReader";
import { summonPageQuoteSketch } from "./PageQuoteSketchOverlay";
import { FileTypeGlyph } from "./Glyphs";
import { hideFloatingIconTooltip, IconActionBtn } from "./TactileUI";
import {
  CopyPathButton,
  dismissUniversalPeekImmediate,
  dispatchSummonProjectStructure,
  getCachedFilePeek,
  highlightTextWithQuery,
  seedFilePeekCache,
} from "./UniversalFilePeek";

/* ---------------------------------------------------------------------------
 * Global Imperative Paginated Document & Code-Line Preview Modal Store
 * Supports:
 *  - PDF (1..N pages)
 *  - PPTX / PPT (1..N slides + speaker notes)
 *  - Multi-sheet Excel (.xlsx / .xls / .ods with real Sheet names)
 *  - Multi-frame TIFF (.tif / .tiff), Jupyter (.ipynb), Origin (.opju / .opj)
 *  - Line-numbered Code / Text / Config with target line jump & highlight
 *  - 1-Click External Open at Exact Page / Slide / Sheet / Line (`open_at_page`)
 * --------------------------------------------------------------------------- */

export interface PaginatedPreviewTarget {
  fileId?: string | null;
  name: string;
  relPath?: string | null;
  absPath?: string | null;
  ext?: string | null;
  projectId?: string | null;
  projectName?: string | null;
  initialPage?: number | null;
  initialLine?: number | null;
  totalPages?: number | null;
  sheetNames?: string[] | null;
  activeQuery?: string | null;
  formatFamily?: string | null;
  previewKind?: string | null;
  codeLines?: string[] | null;
  docMarkdownBody?: string | null;
  docHeadings?: DocHeadingItem[] | null;
}

interface PaginatedModalSnapshot {
  open: boolean;
  target: PaginatedPreviewTarget | null;
  activePage: number;
  activeLine: number | null;
  zoomPct: number;
}

const CLOSED_MODAL_SNAP: PaginatedModalSnapshot = {
  open: false,
  target: null,
  activePage: 1,
  activeLine: null,
  zoomPct: 100,
};

let modalSnap: PaginatedModalSnapshot = CLOSED_MODAL_SNAP;
const modalListeners = new Set<() => void>();

function emitModalChange(): void {
  for (const fn of modalListeners) fn();
}

function subscribeModalStore(listener: () => void): () => void {
  modalListeners.add(listener);
  return () => {
    modalListeners.delete(listener);
  };
}

function getModalStoreSnapshot(): PaginatedModalSnapshot {
  return modalSnap;
}

export function usePaginatedModalOpen(): boolean {
  const snap = useSyncExternalStore(
    subscribeModalStore,
    getModalStoreSnapshot,
    () => CLOSED_MODAL_SNAP
  );
  return snap.open;
}

export function dispatchOpenPaginatedPreview(
  target: PaginatedPreviewTarget,
  opts?: { skipHistory?: boolean }
): void {
  if (typeof window === "undefined") return;
  hideFloatingIconTooltip();
  dismissUniversalPeekImmediate();
  if (!opts?.skipHistory) {
    pushAtlasHistorySnapshot(undefined, { crossView: false });
  }
  const startPage =
    target.initialPage && Number.isFinite(target.initialPage) && target.initialPage > 0
      ? Math.floor(target.initialPage)
      : 1;
  const startLine =
    target.initialLine && Number.isFinite(target.initialLine) && target.initialLine > 0
      ? Math.floor(target.initialLine)
      : null;

  modalSnap = {
    open: true,
    target,
    activePage: startPage,
    activeLine: startLine,
    zoomPct: 100,
  };
  emitModalChange();
}

export function closePaginatedPreview(): void {
  hideFloatingIconTooltip();
  if (!modalSnap.open) return;
  modalSnap = CLOSED_MODAL_SNAP;
  emitModalChange();
}

function setModalActivePage(page: number): void {
  if (!modalSnap.open) return;
  const clamped = Math.max(1, Math.floor(page));
  if (clamped === modalSnap.activePage) return;
  modalSnap = { ...modalSnap, activePage: clamped };
  emitModalChange();
}

function setModalZoomPct(zoomPct: number): void {
  if (!modalSnap.open) return;
  const clamped = Math.max(25, Math.min(400, Math.round(zoomPct)));
  if (clamped === modalSnap.zoomPct) return;
  modalSnap = { ...modalSnap, zoomPct: clamped };
  emitModalChange();
}

const LOSSLESS_RAW_IMAGE_EXTS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".gif",
  ".bmp",
  ".svg",
]);

const SINGLE_IMAGE_LIGHTBOX_EXTS = new Set([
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
  ".h5oina",
  ".emf",
  ".wmf",
]);

function cleanFileId(raw?: string | null): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return "";
  const base = trimmed.includes(":") ? trimmed.split(":")[0] : trimmed;
  if (base.startsWith("syn-") || base.startsWith("ev-")) return "";
  return base;
}

/**
 * Universal helper to open any file externally at a specific page, slide, sheet, or line
 * via `POST /api/actions/open` (`target_kind: "open_at_page"`), falling back gracefully.
 */
export async function triggerExternalOpenAtPage(opts: {
  absPath?: string | null;
  relPath?: string | null;
  fileId?: string | null;
  page?: number | null;
  line?: number | null;
  unitLabel?: string;
}): Promise<boolean> {
  hideFloatingIconTooltip();
  let resolvedPath = (opts.absPath ?? "").trim();
  const fid = cleanFileId(opts.fileId);

  if (!resolvedPath && fid) {
    const cached = getCachedFilePeek(fid);
    if (cached?.abs_path) {
      resolvedPath = cached.abs_path;
    } else {
      try {
        const peek = await atlasApi.getFilePeek(fid);
        seedFilePeekCache(fid, peek);
        if (peek.abs_path) resolvedPath = peek.abs_path;
      } catch {
        try {
          const rec = await atlasApi.getFileById(fid);
          if (rec.abs_path) resolvedPath = rec.abs_path;
        } catch {
          // Ignore
        }
      }
    }
  }

  if (!resolvedPath && opts.relPath) {
    try {
      const peek = await atlasApi.getFilePeekByPath({ rel_path: opts.relPath });
      if (peek.abs_path) resolvedPath = peek.abs_path;
    } catch {
      // Ignore
    }
  }

  if (!resolvedPath) return false;

  const page =
    opts.page && Number.isFinite(opts.page) && opts.page > 0
      ? Math.floor(opts.page)
      : undefined;
  const line =
    opts.line && Number.isFinite(opts.line) && opts.line > 0
      ? Math.floor(opts.line)
      : undefined;

  try {
    const res = await atlasApi.openAction({
      target_kind: "open_at_page",
      path: resolvedPath,
      page,
      line,
    });
    if (res.ok) {
      const locTag = line
        ? `第 ${line} 行`
        : page
          ? opts.unitLabel || `第 ${page} 页`
          : "原文件";
      dispatchCopyPathToast(resolvedPath, `✓ 已在外部程序打开 ${locTag}`);
      return true;
    }
  } catch {
    // Fallback to default_app or vscode if backend hasn't reloaded yet
  }

  try {
    const fallbackKind = line ? "vscode" : "default_app";
    const res = await atlasApi.openAction({
      target_kind: fallbackKind,
      path: resolvedPath,
      line,
    });
    if (res.ok) {
      dispatchCopyPathToast(resolvedPath, "✓ 已在外部程序打开");
      return true;
    }
  } catch {
    // Ignore
  }
  return false;
}

const ModalRailThumb = memo(function ModalRailThumb({
  fileId,
  pageNo,
  label,
  sublabel,
  isPpt,
  isActive,
  onSelect,
  onExternalOpen,
}: {
  fileId: string;
  pageNo: number;
  label: string;
  sublabel?: string | null;
  isPpt: boolean;
  isActive: boolean;
  onSelect: (pageNo: number) => void;
  onExternalOpen: (pageNo: number) => void;
}) {
  const primaryUrl = isPpt
    ? `/api/slides/${encodeURIComponent(fileId)}/${pageNo}/thumb?v=4`
    : `/api/files/${encodeURIComponent(fileId)}/thumb?w=360&page=${pageNo}&v=6`;
  const fallbackUrl = `/api/files/${encodeURIComponent(fileId)}/thumb?w=360&page=${pageNo}&v=6`;

  const [src, setSrc] = useState(primaryUrl);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setSrc(primaryUrl);
    setFailed(false);
  }, [primaryUrl]);

  return (
    <div
      data-modal-rail-page={pageNo}
      className={`group/mrail relative rounded-[8px] overflow-hidden border transition-all ${
        isActive
          ? "border-[var(--atlas-accent)] ring-2 ring-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/25 shadow-sm"
          : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/80 opacity-85 hover:opacity-100"
      }`}
    >
      <button
        type="button"
        onClick={(e) => {
          if (e.ctrlKey || e.metaKey) {
            onExternalOpen(pageNo);
            return;
          }
          onSelect(pageNo);
        }}
        className="w-full text-left block"
      >
        <div className="w-full bg-white dark:bg-[var(--atlas-surface-elevated)] flex items-center justify-center overflow-hidden">
          {!failed && fileId ? (
            <img
              src={src}
              alt={label}
              loading={pageNo <= 8 || isActive ? "eager" : "lazy"}
              decoding="async"
              onError={() => {
                if (src !== fallbackUrl) {
                  setSrc(fallbackUrl);
                } else {
                  setFailed(true);
                }
              }}
              className="block w-full h-auto bg-white"
            />
          ) : (
            <span className="py-5 font-mono text-[11px] text-[var(--atlas-ink-muted)]">
              {label}
            </span>
          )}
        </div>
        <div className="px-2 py-1 flex items-center justify-between gap-1 text-[10.5px]">
          <span className="font-mono font-semibold text-[var(--atlas-accent)] shrink-0">
            {label}
          </span>
          {sublabel && (
            <span className="text-[var(--atlas-ink-secondary)] truncate">{sublabel}</span>
          )}
        </div>
      </button>

      {/* Corner 1-click External Direct Jump Button (`↗`) */}
      <button
        type="button"
        aria-label={`外部程序打开 ${label}`}
        title={`外部程序直接打开 ${label} (Ctrl+点击)`}
        onClick={(e) => {
          e.stopPropagation();
          onExternalOpen(pageNo);
        }}
        className="absolute top-1.5 right-1.5 w-6 h-6 rounded-[6px] bg-slate-950/85 text-teal-200 border border-teal-400/40 flex items-center justify-center opacity-0 group-hover/mrail:opacity-100 hover:bg-teal-500 hover:text-slate-950 transition-all shadow-sm"
      >
        <ArrowUpRight className="w-3.5 h-3.5" />
      </button>
    </div>
  );
});

export function PaginatedDocumentModal({ theme = "light" }: { theme?: ThemeMode }) {
  const snap = useSyncExternalStore(
    subscribeModalStore,
    getModalStoreSnapshot,
    () => CLOSED_MODAL_SNAP
  );

  const [enrichedTotalPages, setEnrichedTotalPages] = useState<number | null>(null);
  const [enrichedSheets, setEnrichedSheets] = useState<string[] | null>(null);
  const [enrichedAbsPath, setEnrichedAbsPath] = useState<string | null>(null);
  const [enrichedRelPath, setEnrichedRelPath] = useState<string | null>(null);
  const [enrichedFileId, setEnrichedFileId] = useState<string | null>(null);
  const [enrichedPreviewKind, setEnrichedPreviewKind] = useState<string | null>(null);
  const [enrichedCodeLines, setEnrichedCodeLines] = useState<string[] | null>(null);
  const [enrichedDocBody, setEnrichedDocBody] = useState<string | null>(null);
  const [enrichedDocHeadings, setEnrichedDocHeadings] = useState<DocHeadingItem[] | null>(
    null
  );
  const [pptSlides, setPptSlides] = useState<PptSlideRecord[] | null>(null);
  const [stageLoading, setStageLoading] = useState(false);
  const [stageFailed, setStageFailed] = useState(false);
  const [stageFallbackUsed, setStageFallbackUsed] = useState(false);
  const [pageInput, setPageInput] = useState("1");
  const [naturalDims, setNaturalDims] = useState<{ w: number; h: number } | null>(null);
  const [isPanningImage, setIsPanningImage] = useState(false);

  const railScrollRef = useRef<HTMLDivElement | null>(null);
  const stageWrapRef = useRef<HTMLDivElement | null>(null);
  const stageScrollRef = useRef<HTMLDivElement | null>(null);
  const panDragRef = useRef<{
    startX: number;
    startY: number;
    origScrollLeft: number;
    origScrollTop: number;
  } | null>(null);
  const codeContainerRef = useRef<HTMLDivElement | null>(null);

  // Register with Full-Fidelity UI History so Back/Forward restores open paginated view + exact page!
  useEffect(() => {
    return registerUiStateProvider<PaginatedModalSnapshot>("paginatedModal", {
      capture: () => modalSnap,
      restore: (saved) => {
        modalSnap = saved ?? CLOSED_MODAL_SNAP;
        emitModalChange();
      },
      describeLocation: () => {
        if (!modalSnap.open || !modalSnap.target) return null;
        return `预览：${modalSnap.target.name} (P${modalSnap.activePage})`;
      },
    });
  }, []);

  const target = snap.target;
  const fid = cleanFileId(target?.fileId) || cleanFileId(enrichedFileId);
  const ext = extractNormalizedExt(target?.ext || target?.name);
  const resolvedFmt = useMemo(
    () =>
      resolveFileFormat(
        target?.name,
        target?.ext,
        target?.relPath,
        target?.formatFamily
      ),
    [target?.name, target?.ext, target?.relPath, target?.formatFamily]
  );

  const isPpt = resolvedFmt.family === "ppt";
  const isExcel = resolvedFmt.family === "excel";
  const mergedDocBody = enrichedDocBody ?? target?.docMarkdownBody ?? null;
  const mergedDocHeadings = enrichedDocHeadings ?? target?.docHeadings ?? null;
  const effectivePreviewKind = enrichedPreviewKind ?? target?.previewKind ?? null;

  const isProseReaderMode = useMemo(
    () =>
      !resolvedFmt.isVisualThumb &&
      !resolvedFmt.isPaginated &&
      isProseDocumentTarget({
        ext,
        name: target?.name,
        family: resolvedFmt.family,
        previewKind: effectivePreviewKind,
        docMarkdownBody: mergedDocBody,
      }),
    [
      resolvedFmt.isVisualThumb,
      resolvedFmt.isPaginated,
      resolvedFmt.family,
      ext,
      target?.name,
      effectivePreviewKind,
      mergedDocBody,
    ]
  );

  const isCodeOrTextMode =
    !isProseReaderMode &&
    !resolvedFmt.isVisualThumb &&
    !resolvedFmt.isPaginated &&
    (Boolean(snap.activeLine) ||
      Boolean(target?.codeLines?.length) ||
      Boolean(enrichedCodeLines?.length));

  // Fetch /peek (or /slides for PPTX) on target open to populate exact page_count, sheet_names, abs_path, prose body, or lines
  useEffect(() => {
    if (!snap.open || !target) return;
    setEnrichedTotalPages(target.totalPages ?? null);
    setEnrichedSheets(target.sheetNames ?? null);
    setEnrichedAbsPath(target.absPath ?? null);
    setEnrichedRelPath(target.relPath ?? null);
    setEnrichedFileId(cleanFileId(target.fileId) || null);
    setEnrichedPreviewKind(target.previewKind ?? null);
    setEnrichedCodeLines(target.codeLines ?? null);
    setEnrichedDocBody(target.docMarkdownBody ?? null);
    setEnrichedDocHeadings(target.docHeadings ?? null);
    setPptSlides(null);

    const ctrl = new AbortController();

    const applyPeek = (res: Awaited<ReturnType<typeof atlasApi.getFilePeek>>) => {
      if (ctrl.signal.aborted) return;
      if (res.file_id) setEnrichedFileId(cleanFileId(res.file_id) || null);
      if (res.preview_kind) setEnrichedPreviewKind(res.preview_kind);
      if (res.page_count && res.page_count > 0) setEnrichedTotalPages(res.page_count);
      if (res.sheet_names && res.sheet_names.length > 0) {
        setEnrichedSheets(res.sheet_names);
        if (!res.page_count || res.page_count < res.sheet_names.length) {
          setEnrichedTotalPages(res.sheet_names.length);
        }
      }
      if (res.abs_path) setEnrichedAbsPath(res.abs_path);
      if (res.rel_path) setEnrichedRelPath(res.rel_path);
      if (res.doc_markdown_body) {
        setEnrichedDocBody(res.doc_markdown_body);
      } else if (res.extracted_text_preview) {
        setEnrichedDocBody((prev) => prev || res.extracted_text_preview || null);
      }
      if (res.doc_headings && res.doc_headings.length > 0) {
        setEnrichedDocHeadings(res.doc_headings);
      }
      const lines =
        res.structured_preview?.lines ??
        (res.extracted_text_preview
          ? res.extracted_text_preview.split(/\r?\n/)
          : null);
      if (lines && lines.length > 0) {
        setEnrichedCodeLines(lines);
      }
    };

    const seedFid = cleanFileId(target.fileId);
    if (seedFid) {
      const cached = getCachedFilePeek(seedFid, target.activeQuery);
      if (cached) applyPeek(cached);
      atlasApi
        .getFilePeek(seedFid, target.activeQuery, ctrl.signal)
        .then((res) => {
          seedFilePeekCache(seedFid, res);
          applyPeek(res);
        })
        .catch(() => {
          // Ignore
        });

      if (isPpt) {
        atlasApi
          .getSlides(seedFid)
          .then((sRes) => {
            if (ctrl.signal.aborted) return;
            setPptSlides(sRes.slides || []);
            if (sRes.total_slides > 0) {
              setEnrichedTotalPages(sRes.total_slides);
            }
          })
          .catch(() => {
            // Ignore
          });
      }
    } else if (target.relPath || target.absPath) {
      atlasApi
        .getFilePeekByPath(
          {
            rel_path: target.relPath,
            abs_path: target.absPath,
            q: target.activeQuery,
          },
          ctrl.signal
        )
        .then(applyPeek)
        .catch(() => {
          // Ignore
        });
    }

    return () => ctrl.abort();
  }, [snap.open, target, isPpt]);

  const sheetNames = enrichedSheets ?? target?.sheetNames ?? null;
  const totalPages = useMemo(() => {
    if (sheetNames && sheetNames.length > 0) {
      return Math.max(sheetNames.length, enrichedTotalPages ?? 1, snap.activePage);
    }
    return Math.max(1, enrichedTotalPages ?? target?.totalPages ?? snap.activePage ?? 1);
  }, [sheetNames, enrichedTotalPages, target?.totalPages, snap.activePage]);

  useEffect(() => {
    setPageInput(String(snap.activePage));
  }, [snap.activePage]);

  // Auto-scroll left thumbnail rail to activePage
  useEffect(() => {
    if (!snap.open) return;
    const container = railScrollRef.current;
    if (!container) return;
    const el = container.querySelector<HTMLElement>(
      `[data-modal-rail-page="${snap.activePage}"]`
    );
    if (el) {
      const offset =
        el.offsetTop - container.clientHeight * 0.5 + el.offsetHeight * 0.5;
      container.scrollTo({ top: Math.max(0, offset), behavior: "smooth" });
    }
  }, [snap.open, snap.activePage, totalPages]);

  // Auto-scroll code viewer to activeLine
  useEffect(() => {
    if (!snap.open || !snap.activeLine) return;
    const container = codeContainerRef.current;
    if (!container) return;
    const lineEl = container.querySelector<HTMLElement>(
      `[data-code-line="${snap.activeLine}"]`
    );
    if (lineEl) {
      lineEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [snap.open, snap.activeLine, enrichedCodeLines]);

  // Keyboard navigation (`Escape`, `ArrowLeft/Right`, `PageUp/PageDown`)
  useEffect(() => {
    if (!snap.open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        closePaginatedPreview();
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.altKey) return; // Leave Alt+Left/Right for global UI state history!

      if (e.key === "ArrowLeft" || e.key === "PageUp") {
        e.preventDefault();
        setModalActivePage(Math.max(1, snap.activePage - 1));
      } else if (e.key === "ArrowRight" || e.key === "PageDown") {
        e.preventDefault();
        setModalActivePage(Math.min(totalPages, snap.activePage + 1));
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        setModalZoomPct(snap.zoomPct + 20);
      } else if (e.key === "-") {
        e.preventDefault();
        setModalZoomPct(snap.zoomPct - 20);
      } else if (e.key === "0") {
        e.preventDefault();
        setModalZoomPct(100);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [snap.open, snap.activePage, snap.zoomPct, totalPages]);

  // Non-passive wheel zoom (Ctrl+Wheel, or plain wheel on single-image Lightbox!) & page step on visual stage
  useEffect(() => {
    const el = stageWrapRef.current;
    if (!snap.open || !el || isCodeOrTextMode || isProseReaderMode) return;
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey || totalPages <= 1) {
        e.preventDefault();
        e.stopPropagation();
        const step = e.deltaY < 0 ? 18 : -18;
        setModalZoomPct(snap.zoomPct + step);
        return;
      }
      if (snap.zoomPct <= 100 && totalPages > 1) {
        e.preventDefault();
        e.stopPropagation();
        const next = Math.max(
          1,
          Math.min(totalPages, snap.activePage + (e.deltaY > 0 ? 1 : -1))
        );
        setModalActivePage(next);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [
    snap.open,
    snap.zoomPct,
    snap.activePage,
    totalPages,
    isCodeOrTextMode,
    isProseReaderMode,
  ]);

  const isSingleImageMode =
    !isCodeOrTextMode &&
    !isProseReaderMode &&
    totalPages <= 1 &&
    (SINGLE_IMAGE_LIGHTBOX_EXTS.has(ext) ||
      resolvedFmt.family.startsWith("image") ||
      resolvedFmt.family.startsWith("microscopy"));

  const isLosslessRawImage = isSingleImageMode && LOSSLESS_RAW_IMAGE_EXTS.has(ext);

  const stagePrimaryUrl = useMemo(() => {
    if (!fid || isCodeOrTextMode || isProseReaderMode) return "";
    if (isLosslessRawImage) {
      return `/api/files/${encodeURIComponent(fid)}/raw?v=4`;
    }
    const targetW = isSingleImageMode ? 2400 : 1600;
    return `/api/files/${encodeURIComponent(fid)}/thumb?w=${targetW}&page=${snap.activePage}&v=6`;
  }, [fid, isCodeOrTextMode, isProseReaderMode, isLosslessRawImage, isSingleImageMode, snap.activePage]);

  const stageSlideFallbackUrl = useMemo(() => {
    if (!fid) return "";
    if (isLosslessRawImage) {
      return `/api/files/${encodeURIComponent(fid)}/thumb?w=2400&page=1&v=6`;
    }
    if (isPpt) {
      return `/api/slides/${encodeURIComponent(fid)}/${snap.activePage}/thumb?v=4`;
    }
    return "";
  }, [fid, isLosslessRawImage, isPpt, snap.activePage]);

  useEffect(() => {
    if (!snap.open || !stagePrimaryUrl) return;
    setStageLoading(true);
    setStageFailed(false);
    setStageFallbackUsed(false);
    setNaturalDims(null);
  }, [snap.open, fid, snap.activePage, stagePrimaryUrl]);

  const activeSheetName =
    sheetNames && sheetNames[snap.activePage - 1]
      ? sheetNames[snap.activePage - 1]
      : null;

  const activeSlideRecord = useMemo(() => {
    if (!pptSlides) return null;
    return pptSlides.find((s) => s.slide_no === snap.activePage) ?? null;
  }, [pptSlides, snap.activePage]);

  const activeUnitLabel = isProseReaderMode
    ? "原文档"
    : isCodeOrTextMode
      ? snap.activeLine
        ? `第 ${snap.activeLine} 行`
        : "全文预览"
      : isSingleImageMode
        ? "原图"
        : isExcel && activeSheetName
          ? `表 ${snap.activePage}: ${activeSheetName}`
          : isPpt
            ? `Slide #${snap.activePage}`
            : `第 ${snap.activePage} 页`;

  const handleExternalOpenCurrent = useCallback(
    (overridePage?: number) => {
      const p = overridePage ?? snap.activePage;
      const sheetLbl =
        isExcel && sheetNames && sheetNames[p - 1]
          ? `工作表 ${sheetNames[p - 1]}`
          : isPpt
            ? `Slide #${p}`
            : `第 ${p} 页`;
      void triggerExternalOpenAtPage({
        absPath: enrichedAbsPath || target?.absPath,
        relPath: enrichedRelPath || target?.relPath,
        fileId: fid,
        page: isCodeOrTextMode || isProseReaderMode ? undefined : p,
        line:
          isCodeOrTextMode || isProseReaderMode
            ? snap.activeLine ?? undefined
            : undefined,
        unitLabel: isProseReaderMode ? "原文档" : sheetLbl,
      });
    },
    [
      snap.activePage,
      snap.activeLine,
      isExcel,
      isPpt,
      isCodeOrTextMode,
      isProseReaderMode,
      sheetNames,
      enrichedAbsPath,
      enrichedRelPath,
      target?.absPath,
      target?.relPath,
      fid,
    ]
  );

  // Strict React Hook Invariant: conditional return appears ONLY AFTER all hooks!
  if (!snap.open || !target || typeof document === "undefined") {
    return null;
  }

  const resolvedAbs = enrichedAbsPath || target.absPath || "";
  const resolvedRel = enrichedRelPath || target.relPath || "";
  const codeLines = enrichedCodeLines || target.codeLines || [];
  const isDark =
    theme === "dark" || document.documentElement.classList.contains("dark");

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${target.name} 分页检视`}
      data-paginated-document-modal="true"
      data-calm-zone="true"
      onClick={() => closePaginatedPreview()}
      className="fixed inset-0 z-[105] bg-slate-950/76 backdrop-blur-md flex items-center justify-center p-3 sm:p-5"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          backgroundColor: isDark ? "#0B111B" : "#FFFFFF",
        }}
        className="w-full max-w-[1340px] h-[90vh] rounded-[16px] border border-[var(--atlas-border-strong)] shadow-2xl flex flex-col overflow-hidden"
      >
        {/* Top Precision Toolbar */}
        <div className="px-4 py-2.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)] flex flex-wrap items-center justify-between gap-3 shrink-0">
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            <FileTypeGlyph
              name={target.name}
              ext={ext}
              relPath={resolvedRel}
              family={target.formatFamily}
              size={22}
              showTag
            />
            <div className="min-w-0">
              <div className="text-xs sm:text-sm font-semibold text-[var(--atlas-ink)] truncate">
                {target.name}
              </div>
              <div className="flex items-center gap-2 text-[10.5px] text-[var(--atlas-ink-muted)] truncate">
                {target.projectName && (
                  <span className="text-[var(--atlas-accent)] font-medium">
                    {target.projectName}
                  </span>
                )}
                {naturalDims && (
                  <span className="font-mono text-[10px] text-[var(--atlas-ink-secondary)] shrink-0 tabular-nums">
                    {naturalDims.w} × {naturalDims.h} px
                  </span>
                )}
                {resolvedRel && <span className="font-mono truncate">{resolvedRel}</span>}
              </div>
            </div>
          </div>

          {/* Center Page / Sheet Stepper + Zoom */}
          {!isCodeOrTextMode && (
            <div className="flex items-center gap-2 shrink-0">
              {!isProseReaderMode && (!isSingleImageMode || totalPages > 1) && (
                <div className="inline-flex items-center gap-1 rounded-[9px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] px-1.5 py-1">
                  <button
                    type="button"
                    disabled={snap.activePage <= 1}
                    onClick={() => setModalActivePage(snap.activePage - 1)}
                    aria-label="上一页"
                    className="p-1 rounded hover:bg-[var(--atlas-surface)] text-[var(--atlas-ink)] disabled:opacity-35"
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                  </button>

                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      const parsed = Number.parseInt(pageInput, 10);
                      if (Number.isFinite(parsed)) {
                        setModalActivePage(Math.max(1, Math.min(totalPages, parsed)));
                      }
                    }}
                    className="inline-flex items-center gap-1 text-xs font-mono tabular-nums"
                  >
                    <input
                      type="text"
                      inputMode="numeric"
                      value={pageInput}
                      onChange={(e) => setPageInput(e.target.value)}
                      aria-label="跳转到页码"
                      className="w-10 text-center rounded bg-[var(--atlas-surface)] border border-[var(--atlas-border)] py-0.5 text-xs font-semibold text-[var(--atlas-ink)]"
                    />
                    <span className="text-[var(--atlas-ink-muted)]">
                      / {formatNumber(totalPages)}
                    </span>
                  </form>

                  <button
                    type="button"
                    disabled={snap.activePage >= totalPages}
                    onClick={() => setModalActivePage(snap.activePage + 1)}
                    aria-label="下一页"
                    className="p-1 rounded hover:bg-[var(--atlas-surface)] text-[var(--atlas-ink)] disabled:opacity-35"
                  >
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}

              {/* Zoom Controls */}
              <div className="hidden md:inline-flex items-center gap-0.5 rounded-[9px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] px-1 py-1 text-[11px] font-mono tabular-nums">
                <button
                  type="button"
                  aria-label="缩小"
                  onClick={() => setModalZoomPct(snap.zoomPct - 20)}
                  className="p-1 rounded hover:bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)]"
                >
                  <Minus className="w-3 h-3" />
                </button>
                <span className="px-1.5 text-[var(--atlas-ink)]">{snap.zoomPct}%</span>
                <button
                  type="button"
                  aria-label="放大"
                  onClick={() => setModalZoomPct(snap.zoomPct + 20)}
                  className="p-1 rounded hover:bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)]"
                >
                  <Plus className="w-3 h-3" />
                </button>
                {snap.zoomPct !== 100 && (
                  <button
                    type="button"
                    aria-label="重置缩放"
                    onClick={() => setModalZoomPct(100)}
                    className="p-1 rounded hover:bg-[var(--atlas-surface)] text-[var(--atlas-accent)]"
                  >
                    <RotateCcw className="w-3 h-3" />
                  </button>
                )}
              </div>
            </div>
          )}

          {/* Right Direct External Open-at-Page + Sketch/Quote + Folder/Copy + Close */}
          <div className="flex items-center gap-1.5 shrink-0">
            <IconActionBtn
              tone="orbit"
              icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
              label="在此页手绘批注并引用问 AI"
              onClick={() =>
                summonPageQuoteSketch({
                  surface: "document_modal",
                  surface_label_zh: `文档分页检视（${target.name} · ${activeUnitLabel}）`,
                  project_id: target.projectId ?? null,
                  project_name: target.projectName ?? null,
                  file_id: fid || null,
                  file_name: target.name,
                  file_abs_path: resolvedAbs || null,
                  file_rel_path: resolvedRel || null,
                  page_no: isProseReaderMode || isCodeOrTextMode ? null : snap.activePage,
                  ui_component_path:
                    "frontend/src/components/PaginatedDocumentModal.tsx",
                  extra_summary: `当前打开位置：${activeUnitLabel}`,
                })
              }
            />

            <button
              type="button"
              onClick={() => handleExternalOpenCurrent()}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-[8px] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-95 shadow-xs transition-opacity"
            >
              <span>外部打开 {activeUnitLabel}</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </button>

            {(target.projectId || fid) && (
              <IconActionBtn
                icon={<Compass className="w-3.5 h-3.5" />}
                label="在项目中的位置"
                onClick={(e) => {
                  const cx = e.clientX;
                  const cy = e.clientY;
                  closePaginatedPreview();
                  dispatchSummonProjectStructure({
                    projectId: target.projectId,
                    targetFileId: fid || null,
                    clientX: cx,
                    clientY: cy,
                    fallbackTitle: target.projectName || target.name,
                  });
                }}
              />
            )}

            <CopyPathButton
              absPath={resolvedAbs}
              relPath={resolvedRel}
              fileId={fid}
              fileName={target.name}
              projectId={target.projectId}
            />

            <IconActionBtn
              icon={<X className="w-4 h-4" />}
              label="关闭 (Esc)"
              onClick={() => closePaginatedPreview()}
            />
          </div>
        </div>

        {/* Excel Multi-Sheet Horizontal Tab Bar when sheet_names exist */}
        {isExcel && sheetNames && sheetNames.length > 0 && (
          <div className="px-4 py-1.5 border-b border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/70 flex items-center gap-1.5 overflow-x-auto atlas-thin-scroll shrink-0">
            {sheetNames.map((sName, idx) => {
              const pNo = idx + 1;
              const active = pNo === snap.activePage;
              return (
                <button
                  key={`${sName}-${pNo}`}
                  type="button"
                  onClick={(e) => {
                    if (e.ctrlKey || e.metaKey) {
                      handleExternalOpenCurrent(pNo);
                      return;
                    }
                    setModalActivePage(pNo);
                  }}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[7px] text-xs whitespace-nowrap border transition-colors ${
                    active
                      ? "bg-[var(--atlas-accent)] text-white border-[var(--atlas-accent)] font-semibold"
                      : "bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] border-[var(--atlas-border)] hover:border-[var(--atlas-accent)]"
                  }`}
                >
                  <span className="font-mono text-[10px] opacity-80">#{pNo}</span>
                  <span>{sName}</span>
                </button>
              );
            })}
          </div>
        )}

        {/* Main Body: Formatted Paper Reader OR Left Thumbnail Rail + Center High-Res Visual / Line-Code Stage */}
        <div className="flex-1 min-h-0 flex overflow-hidden">
          {isProseReaderMode ? (
            <FormattedPaperModalView
              rawBody={
                mergedDocBody ||
                (codeLines.length > 0 ? codeLines.join("\n") : "")
              }
              headings={mergedDocHeadings}
              ext={ext}
              activeQuery={target.activeQuery}
              initialLine={snap.activeLine}
              zoomPct={snap.zoomPct}
              onOpenExternalAtLine={(ln) =>
                void triggerExternalOpenAtPage({
                  absPath: resolvedAbs,
                  relPath: resolvedRel,
                  fileId: fid,
                  line: ln ?? undefined,
                })
              }
            />
          ) : (
            <>
              {!isCodeOrTextMode && totalPages > 1 && fid && (
                <aside
                  ref={railScrollRef}
                  data-atlas-scroll-id="paginated-modal-rail"
                  className="w-48 sm:w-56 border-r border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/55 overflow-y-auto atlas-thin-scroll p-2.5 space-y-2 shrink-0"
                >
                  {Array.from({ length: Math.min(totalPages, 120) }, (_, idx) => {
                    const pNo = idx + 1;
                    const sheetLbl =
                      isExcel && sheetNames && sheetNames[idx]
                        ? sheetNames[idx]
                        : isPpt && pptSlides?.[idx]?.title
                          ? pptSlides[idx].title
                          : null;
                    return (
                      <ModalRailThumb
                        key={`${fid}-mrail-${pNo}`}
                        fileId={fid}
                        pageNo={pNo}
                        label={
                          isExcel
                            ? `S${String(pNo).padStart(2, "0")}`
                            : `P${String(pNo).padStart(2, "0")}`
                        }
                        sublabel={sheetLbl}
                        isPpt={isPpt}
                        isActive={pNo === snap.activePage}
                        onSelect={(n) => setModalActivePage(n)}
                        onExternalOpen={(n) => handleExternalOpenCurrent(n)}
                      />
                    );
                  })}
                </aside>
              )}

              {/* Center Stage */}
              {isCodeOrTextMode ? (
            <div
              ref={codeContainerRef}
              data-atlas-scroll-id="paginated-modal-code"
              className="flex-1 min-w-0 overflow-auto atlas-thin-scroll bg-slate-950 text-slate-100 p-4 font-mono text-xs leading-relaxed"
            >
              {codeLines.length > 0 ? (
                codeLines.map((line, idx) => {
                  const lineNo = idx + 1;
                  const isTargetLine = snap.activeLine === lineNo;
                  return (
                    <div
                      key={lineNo}
                      data-code-line={lineNo}
                      onClick={() => {
                        modalSnap = { ...modalSnap, activeLine: lineNo };
                        emitModalChange();
                      }}
                      className={`flex items-start gap-3 px-2 py-0.5 rounded cursor-pointer ${
                        isTargetLine
                          ? "bg-amber-500/22 ring-1 ring-amber-400/60 text-amber-100"
                          : "hover:bg-white/5"
                      }`}
                    >
                      <span className="w-10 text-right text-slate-500 select-none shrink-0 tabular-nums">
                        {lineNo}
                      </span>
                      <span className="whitespace-pre-wrap break-all flex-1">
                        {highlightTextWithQuery(line, target.activeQuery)}
                      </span>
                    </div>
                  );
                })
              ) : (
                <div className="text-slate-400 py-8 text-center">
                  暂无可展开的文本行，可点击右上角在外部编辑器打开。
                </div>
              )}
            </div>
          ) : (
            <div
              ref={stageWrapRef}
              className="flex-1 min-w-0 flex flex-col overflow-hidden bg-[var(--atlas-surface-subtle)]"
            >
              <div
                ref={stageScrollRef}
                onPointerDown={(e) => {
                  if (e.button !== 0 || snap.zoomPct <= 100) return;
                  const sc = stageScrollRef.current;
                  if (!sc) return;
                  e.preventDefault();
                  try {
                    sc.setPointerCapture(e.pointerId);
                  } catch {
                    // Ignore InvalidStateError on cancelled/synthetic pointers
                  }
                  setIsPanningImage(true);
                  panDragRef.current = {
                    startX: e.clientX,
                    startY: e.clientY,
                    origScrollLeft: sc.scrollLeft,
                    origScrollTop: sc.scrollTop,
                  };
                }}
                onPointerMove={(e) => {
                  if (!isPanningImage || !panDragRef.current || !stageScrollRef.current) return;
                  stageScrollRef.current.scrollLeft =
                    panDragRef.current.origScrollLeft - (e.clientX - panDragRef.current.startX);
                  stageScrollRef.current.scrollTop =
                    panDragRef.current.origScrollTop - (e.clientY - panDragRef.current.startY);
                }}
                onPointerUp={(e) => {
                  if (!isPanningImage) return;
                  try {
                    stageScrollRef.current?.releasePointerCapture(e.pointerId);
                  } catch {
                    // Ignore
                  }
                  setIsPanningImage(false);
                  panDragRef.current = null;
                }}
                onPointerCancel={() => {
                  setIsPanningImage(false);
                  panDragRef.current = null;
                }}
                className={`flex-1 min-h-0 overflow-auto atlas-thin-scroll flex p-4 relative ${
                  snap.zoomPct > 100
                    ? isPanningImage
                      ? "items-start justify-start cursor-grabbing"
                      : "items-start justify-start cursor-grab"
                    : "items-center justify-center"
                }`}
              >
                {stageLoading && !stageFailed && (
                  <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                    <span className="px-3 py-1.5 rounded-full text-xs bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border-strong)] shadow-sm animate-pulse">
                      正在加载 {activeUnitLabel} 高清画面…
                    </span>
                  </div>
                )}

                {!stageFailed && stagePrimaryUrl ? (
                  <img
                    src={
                      stageFallbackUsed && stageSlideFallbackUrl
                        ? stageSlideFallbackUrl
                        : stagePrimaryUrl
                    }
                    alt={`${target.name} - ${activeUnitLabel}`}
                    draggable={false}
                    onDoubleClick={() => setModalZoomPct(snap.zoomPct === 100 ? 200 : 100)}
                    style={{
                      width: snap.zoomPct === 100 ? undefined : `${snap.zoomPct}%`,
                      maxWidth: snap.zoomPct === 100 ? "100%" : "none",
                      maxHeight: snap.zoomPct === 100 ? "100%" : "none",
                    }}
                    onLoad={(ev) => {
                      const im = ev.currentTarget;
                      if (im.naturalWidth > 0 && im.naturalHeight > 0) {
                        setNaturalDims({ w: im.naturalWidth, h: im.naturalHeight });
                      }
                      setStageLoading(false);
                    }}
                    onError={() => {
                      if (!stageFallbackUsed && stageSlideFallbackUrl) {
                        setStageFallbackUsed(true);
                      } else {
                        setStageLoading(false);
                        setStageFailed(true);
                      }
                    }}
                    className={`block w-auto h-auto object-contain rounded-[8px] bg-white border border-[var(--atlas-border)] shadow-xl select-none ${
                      snap.zoomPct > 100 ? "m-auto" : ""
                    }`}
                  />
                ) : (
                  <div className="text-center space-y-3 px-6 py-10 rounded-[12px] bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] shadow-md max-w-md">
                    <FileTypeGlyph
                      name={target.name}
                      ext={ext}
                      relPath={resolvedRel}
                      size={36}
                      showTag
                      className="justify-center"
                    />
                    <div className="text-xs leading-relaxed">
                      该页暂无位图缓存，可直接调用外部程序打开并定位到 {activeUnitLabel}。
                    </div>
                    <button
                      type="button"
                      onClick={() => handleExternalOpenCurrent()}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[8px] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-95"
                    >
                      <span>外部打开 {activeUnitLabel}</span>
                      <ArrowUpRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}
              </div>

              {/* PPT Slide Title / Extracted Notes Strip when available */}
              {activeSlideRecord &&
                (activeSlideRecord.title ||
                  activeSlideRecord.body_text ||
                  activeSlideRecord.speaker_notes) && (
                  <div className="px-4 py-2.5 border-t border-[var(--atlas-border)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] text-xs space-y-1 max-h-28 overflow-y-auto atlas-thin-scroll shrink-0">
                    {activeSlideRecord.title && (
                      <div className="font-semibold text-[var(--atlas-accent)]">
                        {highlightTextWithQuery(
                          activeSlideRecord.title,
                          target.activeQuery
                        )}
                      </div>
                    )}
                    {activeSlideRecord.body_text && (
                      <div className="text-[11px] text-[var(--atlas-ink-secondary)] line-clamp-2">
                        {highlightTextWithQuery(
                          activeSlideRecord.body_text,
                          target.activeQuery
                        )}
                      </div>
                    )}
                  </div>
                )}
            </div>
          )}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
