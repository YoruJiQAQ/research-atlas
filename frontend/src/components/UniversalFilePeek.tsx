import React, {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import {
  ArrowUpRight,
  Check,
  ChevronLeft,
  ChevronRight,
  Clipboard,
  Compass,
  ExternalLink,
  FileText,
  Folder,
  FolderTree,
  Globe,
  Image as ImageIcon,
  MapPin,
  Play,
  ZoomIn,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { resolveFileFormat } from "../lib/fileFormats";
import { FileTypeGlyph } from "./Glyphs";
import {
  dispatchOpenPaginatedPreview,
  triggerExternalOpenAtPage,
} from "./PaginatedDocumentModal";
import {
  FormattedPaperPeekStage,
  isProseDocumentTarget,
} from "./FormattedPaperReader";
import {
  hideFloatingIconTooltip,
  IconActionBtn,
  showFloatingIconTooltip,
} from "./TactileUI";
import {
  buildQueryHighlightTokens,
  cleanPreviewText,
  copyToClipboard,
  dispatchCopyPathToast,
  extractNormalizedExt,
  formatBytes,
  formatHumanSummary,
  formatNumber,
  formatRelativeTime,
  isNonVisualTextExt,
  isVisualPreviewableExt,
  normalizeThumbUrl,
  resolveDeliverableRoleBadge,
  resolveFileThumbUrl,
} from "../lib/format";
import type { SearchMatchLocation } from "../types/atlas";
import type {
  FilePeekPdfPageItem,
  FilePeekResponse,
  FilePeekSlideItem,
  ProjectStructureSummonPayload,
  ThemeMode,
  UniversalPeekSeed,
} from "../types/ui";

/* ---------------------------------------------------------------------------
 * 0. Session-Wide Decoded Thumbnail URL Cache + Short-TTL Transient Failure Guard
 *    (Never permanently poisons PDF/image thumbs if uvicorn restarted!)
 * --------------------------------------------------------------------------- */
const loadedThumbUrls = new Set<string>();
const failedThumbTimestamps = new Map<string, number>();
const FAILED_THUMB_TTL_MS = 10_000;
const PEEK_THUMB_CACHE_V = 7;

function ensureThumbCacheV7(url: string | null | undefined): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  if (!trimmed) return null;
  if (
    !/\/api\/(?:files\/[^/?#]+(?:\/pages\/\d+)?|media\/[^/?#]+|slides\/[^/?#]+\/\d+)\/thumb(?=[?#]|$)/i.test(
      trimmed
    )
  ) {
    return trimmed;
  }
  const hashIdx = trimmed.indexOf("#");
  const base = hashIdx >= 0 ? trimmed.slice(0, hashIdx) : trimmed;
  const hash = hashIdx >= 0 ? trimmed.slice(hashIdx) : "";
  const m = base.match(/([?&])v=(\d+)/i);
  if (m) {
    const cur = Number(m[2]);
    if (Number.isFinite(cur) && cur >= PEEK_THUMB_CACHE_V) return trimmed;
    return `${base.replace(/([?&])v=\d+/i, `$1v=${PEEK_THUMB_CACHE_V}`)}${hash}`;
  }
  return `${base}${base.includes("?") ? "&" : "?"}v=${PEEK_THUMB_CACHE_V}${hash}`;
}

function isThumbRecentlyFailed(url: string | null | undefined): boolean {
  if (!url) return false;
  const ts = failedThumbTimestamps.get(url);
  if (ts === undefined) return false;
  if (Date.now() - ts > FAILED_THUMB_TTL_MS) {
    failedThumbTimestamps.delete(url);
    return false;
  }
  return true;
}

function recordThumbFailure(url: string): void {
  failedThumbTimestamps.set(url, Date.now());
}

function appendRetryParam(url: string, attempt: number): string {
  const cleaned = url.replace(/([?&])retry=\d+/g, "");
  return `${cleaned}${cleaned.includes("?") ? "&" : "?"}retry=${attempt}`;
}

export function highlightTextWithQuery(
  text: string | null | undefined,
  query: string | null | undefined,
  extraTerms?: string[]
): React.ReactNode {
  if (!text) return null;
  const tokens = buildQueryHighlightTokens(query, extraTerms);
  if (tokens.length === 0) return text;

  const patterns = tokens.map((t) => {
    const escaped = t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (/^\d+$/.test(t)) {
      return `(?<!\\d)${escaped}(?!\\d)`;
    }
    if (/^[A-Za-z]{2,3}$/.test(t)) {
      return `(?<![A-Za-z])${escaped}(?![A-Za-z])`;
    }
    return escaped;
  });

  try {
    const regex = new RegExp(`(${patterns.join("|")})`, "gi");
    const parts = text.split(regex);
    return parts.map((part, idx) =>
      idx % 2 === 1 ? (
        <mark
          key={idx}
          className="rounded-[3px] px-0.5 bg-amber-400/30 [.dark_&]:bg-amber-400/25 text-[var(--atlas-ink)] font-semibold"
        >
          {part}
        </mark>
      ) : (
        <span key={idx}>{part}</span>
      )
    );
  } catch {
    return text;
  }
}

/* ---------------------------------------------------------------------------
 * 0B. Global Atlas Folder Jump Bridge (`atlas:jump-to-folder`)
 * --------------------------------------------------------------------------- */
export interface AtlasFolderJumpPayload {
  relPath?: string | null;
  absPath?: string | null;
  fileId?: string | null;
  mediaId?: string | null;
  fileName?: string | null;
  workspaceId?: string | null;
  projectId?: string | null;
  isDirectory?: boolean;
}

export function dispatchAtlasFolderJump(payload: AtlasFolderJumpPayload): void {
  if (typeof window === "undefined") return;
  hideFloatingIconTooltip();
  dismissUniversalPeekImmediate();
  window.dispatchEvent(
    new CustomEvent<AtlasFolderJumpPayload>("atlas:jump-to-folder", {
      detail: payload,
    })
  );
}

/** Crisp Geometric Folder + External North-East Arrow SVG for Windows Explorer */
function ExplorerFolderArrowIcon({ className = "w-3.5 h-3.5 shrink-0" }: { className?: string }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true" className={className}>
      <path
        d="M2 4.2C2 3.54 2.54 3 3.2 3H6.1L7.4 4.4H12.8C13.46 4.4 14 4.94 14 5.6V7.3"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M2 6.2V12.2C2 12.86 2.54 13.4 3.2 13.4H8.3"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      <path
        d="M10.2 13.2L14.1 9.3M14.1 9.3H11.1M14.1 9.3V12.3"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/* ---------------------------------------------------------------------------
 * 1. Crisp 56×40 Inline Preview Thumbnail (<InlineFileThumb />, React.memo)
 *    Directly clickable: jumps to file in Atlas `文件夹` view (Shift/Right-click -> Explorer!)
 * --------------------------------------------------------------------------- */
export interface InlineFileThumbProps {
  fileId?: string | null;
  mediaId?: string | null;
  thumbUrl?: string | null;
  name?: string | null;
  ext?: string | null;
  relPath?: string | null;
  absPath?: string | null;
  workspaceId?: string | null;
  projectId?: string | null;
  page?: number | null;
  fallbackIcon?: React.ReactNode;
  widthPx?: number;
  heightPx?: number;
  maxHeightPx?: number;
  fitNaturalHeight?: boolean;
  showExtBadge?: boolean;
  inFolderExplorer?: boolean;
  clickableJump?: boolean;
  className?: string;
}

function getShortFormatBadge(
  name?: string | null,
  ext?: string | null,
  relPath?: string | null
): string | null {
  const fmt = resolveFileFormat(name, ext, relPath);
  return fmt.shortTag || null;
}

export const InlineFileThumb = memo(function InlineFileThumb({
  fileId,
  mediaId,
  thumbUrl,
  name,
  ext,
  relPath,
  absPath,
  workspaceId,
  projectId,
  page,
  fallbackIcon,
  widthPx = 56,
  heightPx = 40,
  maxHeightPx,
  fitNaturalHeight = false,
  showExtBadge = true,
  inFolderExplorer = false,
  clickableJump = true,
  className = "",
}: InlineFileThumbProps) {
  const cleanFileId = useMemo(() => {
    const raw = (fileId ?? "").trim();
    if (!raw) return "";
    return raw.includes(":") ? raw.split(":")[0] : raw;
  }, [fileId]);

  const cleanMediaId = useMemo(() => {
    const raw = (mediaId ?? "").trim();
    if (!raw) return "";
    return raw.includes(":") ? raw.split(":")[0] : raw;
  }, [mediaId]);

  const primarySrc = useMemo(() => {
    const resolved = resolveFileThumbUrl({
      thumbUrl,
      fileId: cleanFileId,
      mediaId: cleanMediaId,
      ext,
      name,
      width: 360,
      page,
    });
    if (resolved) return ensureThumbCacheV7(resolved);
    const normExt = extractNormalizedExt(ext || name);
    if (
      (normExt === ".html" || normExt === ".htm") &&
      cleanFileId &&
      !cleanFileId.startsWith("syn-") &&
      !cleanFileId.startsWith("ev-")
    ) {
      return `/api/files/${encodeURIComponent(cleanFileId)}/thumb?w=360&v=${PEEK_THUMB_CACHE_V}`;
    }
    return null;
  }, [thumbUrl, cleanFileId, cleanMediaId, ext, name, page]);

  const fallbackApiSrc = useMemo(() => {
    if (isNonVisualTextExt(ext || name)) return null;
    if (
      cleanMediaId &&
      !cleanMediaId.startsWith("syn-") &&
      !cleanMediaId.startsWith("ev-") &&
      !cleanFileId
    ) {
      return `/api/media/${encodeURIComponent(cleanMediaId)}/thumb?w=360&v=${PEEK_THUMB_CACHE_V}`;
    }
    if (!cleanFileId || cleanFileId.startsWith("syn-") || cleanFileId.startsWith("ev-")) {
      return null;
    }
    const normExt = extractNormalizedExt(ext || name);
    if (!isVisualPreviewableExt(ext || name) && normExt !== ".html" && normExt !== ".htm") {
      return null;
    }
    const p = page && page > 0 ? `&page=${Math.floor(page)}` : "";
    return `/api/files/${encodeURIComponent(cleanFileId)}/thumb?w=360${p}&v=${PEEK_THUMB_CACHE_V}`;
  }, [cleanFileId, cleanMediaId, ext, name, page]);

  const initialSrc = useMemo(() => {
    if (primarySrc && !isThumbRecentlyFailed(primarySrc)) return primarySrc;
    if (fallbackApiSrc && !isThumbRecentlyFailed(fallbackApiSrc)) return fallbackApiSrc;
    // Even if recently failed, allow re-attempting primarySrc on fresh mount with retry=1
    return primarySrc || fallbackApiSrc || null;
  }, [primarySrc, fallbackApiSrc]);

  const [currentSrc, setCurrentSrc] = useState<string | null>(initialSrc);
  const [retryStep, setRetryStep] = useState(0);
  const [loaded, setLoaded] = useState<boolean>(() =>
    Boolean(initialSrc && loadedThumbUrls.has(initialSrc))
  );
  const [exhausted, setExhausted] = useState<boolean>(() => !initialSrc);
  const imgRef = useRef<HTMLImageElement>(null);
  const retryTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    setCurrentSrc(initialSrc);
    setRetryStep(0);
    setExhausted(!initialSrc);
    setLoaded(Boolean(initialSrc && loadedThumbUrls.has(initialSrc)));
    return () => {
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
    };
  }, [initialSrc]);

  // Synchronous layout check: if browser cache already decoded the image, mark loaded in 0ms!
  useLayoutEffect(() => {
    const img = imgRef.current;
    if (img && currentSrc && img.complete && img.naturalWidth > 0) {
      loadedThumbUrls.add(currentSrc);
      if (!loaded) setLoaded(true);
    }
  }, [currentSrc, loaded]);

  const formatBadge = showExtBadge ? getShortFormatBadge(name, ext, relPath) : null;
  const canInteractiveJump =
    clickableJump && Boolean(cleanFileId || cleanMediaId || relPath || absPath);

  const triggerExplorerForThumb = useCallback(async () => {
    const resolved = await resolveTargetAbsPath(absPath, cleanFileId, cleanMediaId);
    if (!resolved) return;
    try {
      const res = await atlasApi.openAction({
        target_kind: "explorer_select",
        path: resolved,
      });
      if (res.ok) {
        dispatchCopyPathToast(resolved, "✓ 已在资源管理器定位");
      }
    } catch {
      // Ignore
    }
  }, [absPath, cleanFileId, cleanMediaId]);

  const handleThumbClick = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (!canInteractiveJump) return;
      if (e.altKey) return; // Let Alt+Click bubble to Structure Locator!
      e.stopPropagation();
      e.preventDefault();
      if (e.shiftKey) {
        void triggerExplorerForThumb();
        return;
      }
      // Inside FolderExplorer (or on visual images like .png/.jpg/.svg/.tif), clicking the thumbnail opens the High-Res Lightbox!
      if (inFolderExplorer && (cleanFileId || relPath || absPath)) {
        dispatchOpenPaginatedPreview({
          fileId: cleanFileId || null,
          name: name || (relPath ? relPath.split("/").pop() || "图像预览" : "图像预览"),
          relPath: relPath ?? null,
          absPath: absPath ?? null,
          ext: ext ?? null,
          projectId: projectId ?? null,
          initialPage: page ?? 1,
        });
        return;
      }
      dispatchAtlasFolderJump({
        fileId: cleanFileId || null,
        mediaId: cleanMediaId || null,
        relPath: relPath ?? null,
        absPath: absPath ?? null,
        fileName: name ?? null,
        workspaceId: workspaceId ?? null,
        projectId: projectId ?? null,
      });
    },
    [
      canInteractiveJump,
      inFolderExplorer,
      triggerExplorerForThumb,
      cleanFileId,
      cleanMediaId,
      relPath,
      absPath,
      name,
      ext,
      page,
      workspaceId,
      projectId,
    ]
  );

  const handleThumbContextMenu = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (!canInteractiveJump) return;
      e.stopPropagation();
      e.preventDefault();
      void triggerExplorerForThumb();
    },
    [canInteractiveJump, triggerExplorerForThumb]
  );

  if (!currentSrc || exhausted) {
    if (fallbackIcon) {
      return <>{fallbackIcon}</>;
    }
    const tileW = fitNaturalHeight ? Math.min(widthPx, 52) : widthPx;
    const tileH = fitNaturalHeight ? Math.min(heightPx, 44) : heightPx;
    const iconSize = Math.min(tileW, tileH) >= 36 ? 22 : 17;
    return (
      <div
        onClick={canInteractiveJump ? handleThumbClick : undefined}
        onContextMenu={canInteractiveJump ? handleThumbContextMenu : undefined}
        style={{ width: `${tileW}px`, height: `${tileH}px` }}
        className={`rounded-[6px] border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] flex items-center justify-center shrink-0 text-[var(--atlas-ink-muted)] ${
          canInteractiveJump ? "cursor-pointer hover:border-[var(--atlas-accent)]" : ""
        }`}
      >
        <FileTypeGlyph name={name} ext={ext} relPath={relPath} size={iconSize} />
      </div>
    );
  }

  const effectiveMaxH = maxHeightPx ?? heightPx;

  return (
    <div
      onClick={canInteractiveJump ? handleThumbClick : undefined}
      onContextMenu={canInteractiveJump ? handleThumbContextMenu : undefined}
      style={
        fitNaturalHeight
          ? { maxWidth: `${widthPx}px`, maxHeight: `${effectiveMaxH}px` }
          : { width: `${widthPx}px`, height: `${heightPx}px` }
      }
      className={`group/ithumb relative rounded-[6px] overflow-hidden border border-[var(--atlas-border-strong)]/75 bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] shrink-0 flex items-center justify-center select-none transition-all ${
        fitNaturalHeight ? "w-fit h-fit" : ""
      } ${
        !loaded && fitNaturalHeight ? "min-w-[56px] min-h-[38px]" : ""
      } ${
        canInteractiveJump
          ? "cursor-pointer hover:border-[var(--atlas-accent)] hover:ring-1 hover:ring-[var(--atlas-accent)]/60"
          : ""
      } ${className}`}
    >
      {!loaded && (
        <div className="absolute inset-0 bg-[var(--atlas-surface-elevated)] animate-pulse" />
      )}
      <img
        ref={imgRef}
        src={currentSrc}
        alt={name || "preview"}
        decoding="async"
        loading="lazy"
        onLoad={() => {
          loadedThumbUrls.add(currentSrc);
          failedThumbTimestamps.delete(currentSrc);
          setLoaded(true);
        }}
        onError={() => {
          if (
            fallbackApiSrc &&
            fallbackApiSrc !== currentSrc &&
            !currentSrc.includes("retry=") &&
            !isThumbRecentlyFailed(fallbackApiSrc)
          ) {
            setCurrentSrc(fallbackApiSrc);
            setLoaded(loadedThumbUrls.has(fallbackApiSrc));
            return;
          }
          if (retryStep < 1 && currentSrc.includes("/api/")) {
            const retryUrl = appendRetryParam(fallbackApiSrc || currentSrc, 1);
            setRetryStep(1);
            retryTimerRef.current = window.setTimeout(() => {
              retryTimerRef.current = null;
              setCurrentSrc(retryUrl);
              setLoaded(false);
            }, 320);
            return;
          }
          recordThumbFailure(currentSrc);
          setExhausted(true);
        }}
        style={
          fitNaturalHeight
            ? { maxWidth: `${widthPx}px`, maxHeight: `${effectiveMaxH}px` }
            : undefined
        }
        className={`${
          fitNaturalHeight
            ? "block w-auto h-auto bg-white"
            : "w-full h-full object-cover bg-white"
        } transition-opacity duration-100 ${
          loaded ? "opacity-100" : "opacity-0"
        }`}
      />
      {formatBadge && (
        <span className="pointer-events-none absolute right-0.5 bottom-0.5 px-1 py-0 rounded-[3px] text-[8.5px] font-mono font-semibold leading-[12px] bg-slate-950/72 text-slate-100 backdrop-blur-[2px]">
          {formatBadge}
        </span>
      )}
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 2. In-Memory Peek Cache + Zero-Rerender Singleton Hover Peek Store (30ms)
 * --------------------------------------------------------------------------- */
const peekMemoryCache = new Map<string, FilePeekResponse>();

export function getCachedFilePeek(
  fileId: string,
  query?: string | null
): FilePeekResponse | undefined {
  const qKey = (query ?? "").trim().toLowerCase();
  return peekMemoryCache.get(`${fileId}::${qKey}`) ?? peekMemoryCache.get(`${fileId}::`);
}

export function seedFilePeekCache(fileId: string, partial: Partial<FilePeekResponse>): void {
  if (!fileId) return;
  const baseKey = `${fileId}::`;
  const existing = peekMemoryCache.get(baseKey);
  peekMemoryCache.set(baseKey, {
    file_id: fileId,
    name: partial.name ?? existing?.name ?? "",
    ...existing,
    ...partial,
  });
}

interface AnchorBox {
  top: number;
  left: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

interface PeekStoreSnapshot {
  open: boolean;
  seed: UniversalPeekSeed | null;
  enriched: FilePeekResponse | null;
  loadingEnrich: boolean;
  anchor: AnchorBox | null;
}

const CLOSED_SNAPSHOT: PeekStoreSnapshot = {
  open: false,
  seed: null,
  enriched: null,
  loadingEnrich: false,
  anchor: null,
};

let currentSnapshot: PeekStoreSnapshot = CLOSED_SNAPSHOT;
const storeListeners = new Set<() => void>();
let hoverIntentTimer: number | null = null;
let dismissGraceTimer: number | null = null;
let activeFetchAbort: AbortController | null = null;
let pointerInsidePeekCard = false;

function emitStoreChange() {
  for (const fn of storeListeners) fn();
}

function subscribePeekStore(listener: () => void): () => void {
  storeListeners.add(listener);
  return () => {
    storeListeners.delete(listener);
  };
}

function getPeekStoreSnapshot(): PeekStoreSnapshot {
  return currentSnapshot;
}

export function isUniversalPeekHovered(): boolean {
  return pointerInsidePeekCard;
}

function normalizeCleanFileId(rawId?: string | null): string {
  const trimmed = (rawId ?? "").trim();
  if (!trimmed) return "";
  const base = trimmed.includes(":") ? trimmed.split(":")[0] : trimmed;
  if (base.startsWith("syn-") || base.startsWith("ev-")) return "";
  return base;
}

function toAnchorBox(elOrRect: HTMLElement | DOMRect | null): AnchorBox | null {
  if (!elOrRect) return null;
  const r =
    elOrRect instanceof HTMLElement ? elOrRect.getBoundingClientRect() : elOrRect;
  return {
    top: r.top,
    left: r.left,
    right: r.right,
    bottom: r.bottom,
    width: r.width,
    height: r.height,
  };
}

function buildPathPeekCacheKey(seed?: UniversalPeekSeed | null): string {
  if (!seed) return "";
  const p = (seed.relPath || seed.absPath || "").trim().replace(/\\/g, "/").toLowerCase();
  return p ? `path:${p}` : "";
}

function activatePeekNow(seed: UniversalPeekSeed, anchor: AnchorBox) {
  if (dismissGraceTimer !== null) {
    window.clearTimeout(dismissGraceTimer);
    dismissGraceTimer = null;
  }
  activeFetchAbort?.abort();
  activeFetchAbort = null;

  const cleanFid = normalizeCleanFileId(seed.fileId);
  const pathKey = buildPathPeekCacheKey(seed);
  const primaryIdKey = cleanFid || pathKey;
  const qNorm = (seed.activeQuery ?? "").trim().toLowerCase();
  const exactCacheKey = `${primaryIdKey}::${qNorm}`;
  const cachedExact = primaryIdKey ? peekMemoryCache.get(exactCacheKey) : undefined;
  const cachedBase = primaryIdKey ? peekMemoryCache.get(`${primaryIdKey}::`) : undefined;
  const initialEnriched = cachedExact ?? cachedBase ?? null;

  const canFetchById = Boolean(cleanFid);
  const canFetchByPath = Boolean(!cleanFid && (seed.relPath || seed.absPath));
  const needsFetch = Boolean((canFetchById || canFetchByPath) && !cachedExact);

  currentSnapshot = {
    open: true,
    seed,
    enriched: initialEnriched,
    loadingEnrich: needsFetch,
    anchor,
  };
  emitStoreChange();

  if (needsFetch) {
    const ctrl = new AbortController();
    activeFetchAbort = ctrl;
    const reqPromise = cleanFid
      ? atlasApi.getFilePeek(cleanFid, seed.activeQuery, ctrl.signal)
      : atlasApi.getFilePeekByPath(
          {
            rel_path: seed.relPath,
            abs_path: seed.absPath,
            q: seed.activeQuery,
          },
          ctrl.signal
        );

    reqPromise
      .then((res) => {
        if (ctrl.signal.aborted) return;
        peekMemoryCache.set(exactCacheKey, res);
        if (!qNorm) {
          peekMemoryCache.set(`${primaryIdKey}::`, res);
        } else if (!peekMemoryCache.has(`${primaryIdKey}::`)) {
          peekMemoryCache.set(`${primaryIdKey}::`, { ...res, match_locations: undefined });
        }
        if (res.file_id) {
          peekMemoryCache.set(`${res.file_id}::${qNorm}`, res);
          if (!peekMemoryCache.has(`${res.file_id}::`)) {
            peekMemoryCache.set(`${res.file_id}::`, { ...res, match_locations: undefined });
          }
        }
        const curFid = normalizeCleanFileId(currentSnapshot.seed?.fileId);
        const curPathKey = buildPathPeekCacheKey(currentSnapshot.seed);
        if (
          currentSnapshot.open &&
          ((cleanFid && curFid === cleanFid) || (!cleanFid && pathKey && curPathKey === pathKey))
        ) {
          currentSnapshot = {
            ...currentSnapshot,
            enriched: res,
            loadingEnrich: false,
          };
          emitStoreChange();
        }
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        const curFid = normalizeCleanFileId(currentSnapshot.seed?.fileId);
        const curPathKey = buildPathPeekCacheKey(currentSnapshot.seed);
        if (
          currentSnapshot.open &&
          ((cleanFid && curFid === cleanFid) || (!cleanFid && pathKey && curPathKey === pathKey))
        ) {
          currentSnapshot = {
            ...currentSnapshot,
            loadingEnrich: false,
          };
          emitStoreChange();
        }
      });
  }
}

export function triggerUniversalPeek(
  seed: UniversalPeekSeed,
  anchorElOrRect: HTMLElement | DOMRect | null,
  opts?: { immediate?: boolean }
): void {
  if (typeof window === "undefined") return;
  if (dismissGraceTimer !== null) {
    window.clearTimeout(dismissGraceTimer);
    dismissGraceTimer = null;
  }
  if (hoverIntentTimer !== null) {
    window.clearTimeout(hoverIntentTimer);
    hoverIntentTimer = null;
  }

  const anchor = toAnchorBox(anchorElOrRect);
  if (!anchor || (anchor.width === 0 && anchor.height === 0)) return;

  if (opts?.immediate) {
    activatePeekNow(seed, anchor);
    return;
  }

  // 30 ms hover intent — eliminates accidental flash while remaining imperceptibly instant!
  hoverIntentTimer = window.setTimeout(() => {
    hoverIntentTimer = null;
    const freshAnchor =
      anchorElOrRect instanceof HTMLElement && anchorElOrRect.isConnected
        ? toAnchorBox(anchorElOrRect) ?? anchor
        : anchor;
    activatePeekNow(seed, freshAnchor);
  }, 30);
}

export function scheduleDismissUniversalPeek(delayMs = 90): void {
  if (typeof window === "undefined") return;
  if (hoverIntentTimer !== null) {
    window.clearTimeout(hoverIntentTimer);
    hoverIntentTimer = null;
  }
  if (dismissGraceTimer !== null) {
    window.clearTimeout(dismissGraceTimer);
  }
  dismissGraceTimer = window.setTimeout(() => {
    dismissGraceTimer = null;
    if (pointerInsidePeekCard) return;
    activeFetchAbort?.abort();
    activeFetchAbort = null;
    if (currentSnapshot.open) {
      currentSnapshot = CLOSED_SNAPSHOT;
      emitStoreChange();
    }
  }, delayMs);
}

export function dismissUniversalPeekImmediate(): void {
  if (hoverIntentTimer !== null) {
    window.clearTimeout(hoverIntentTimer);
    hoverIntentTimer = null;
  }
  if (dismissGraceTimer !== null) {
    window.clearTimeout(dismissGraceTimer);
    dismissGraceTimer = null;
  }
  pointerInsidePeekCard = false;
  activeFetchAbort?.abort();
  activeFetchAbort = null;
  if (currentSnapshot.open) {
    currentSnapshot = CLOSED_SNAPSHOT;
    emitStoreChange();
  }
}

/* ---------------------------------------------------------------------------
 * 3. Paired One-Click Copy Path + Open in Explorer Vector Buttons
 *    (<CopyPathButton /> & <OpenInExplorerButton />, React.memo)
 * --------------------------------------------------------------------------- */
async function resolveTargetAbsPath(
  absPath?: string | null,
  fileId?: string | null,
  mediaId?: string | null
): Promise<string> {
  const direct = (absPath ?? "").trim();
  if (direct) return direct;

  const cleanFid = normalizeCleanFileId(fileId);
  if (cleanFid) {
    const cached = getCachedFilePeek(cleanFid);
    if (cached?.abs_path) return cached.abs_path;
    try {
      const peek = await atlasApi.getFilePeek(cleanFid);
      seedFilePeekCache(cleanFid, peek);
      if (peek.abs_path) return peek.abs_path;
    } catch {
      try {
        const fileRec = await atlasApi.getFileById(cleanFid);
        if (fileRec.abs_path) return fileRec.abs_path;
      } catch {
        // Fall through
      }
    }
  }

  const cleanMid = normalizeCleanFileId(mediaId);
  if (cleanMid) {
    try {
      const mediaRec = await atlasApi.getMediaById(cleanMid);
      if (mediaRec.abs_path) return mediaRec.abs_path;
    } catch {
      // Ignore
    }
  }

  return "";
}

export interface OpenInExplorerButtonProps {
  absPath?: string | null;
  fileId?: string | null;
  mediaId?: string | null;
  explorerKind?: "explorer_select" | "explorer_dir";
  label?: string;
  iconOnly?: boolean;
  className?: string;
}

export const OpenInExplorerButton = memo(function OpenInExplorerButton({
  absPath,
  fileId,
  mediaId,
  explorerKind = "explorer_select",
  label = "在 Explorer 打开",
  iconOnly = true,
  className = "",
}: OpenInExplorerButtonProps) {
  const [opened, setOpened] = useState(false);
  const [resolving, setResolving] = useState(false);
  const timerRef = useRef<number | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const hoveredRef = useRef(false);

  const tooltipText = opened ? "✓ 已在 Explorer 打开" : label;

  useEffect(() => {
    if (iconOnly && hoveredRef.current && btnRef.current) {
      showFloatingIconTooltip(btnRef.current, tooltipText, "top");
    }
  }, [iconOnly, tooltipText]);

  useEffect(() => {
    const el = btnRef.current;
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      hideFloatingIconTooltip(el);
    };
  }, []);

  const handleOpenExplorer = useCallback(
    async (e: React.MouseEvent<HTMLButtonElement>) => {
      e.stopPropagation();
      e.preventDefault();

      setResolving(true);
      let resolved = "";
      try {
        resolved = await resolveTargetAbsPath(absPath, fileId, mediaId);
      } finally {
        setResolving(false);
      }
      if (!resolved) return;

      try {
        const res = await atlasApi.openAction({
          target_kind: explorerKind,
          path: resolved,
        });
        if (res.ok) {
          setOpened(true);
          if (timerRef.current !== null) window.clearTimeout(timerRef.current);
          timerRef.current = window.setTimeout(() => setOpened(false), 1400);
          dispatchCopyPathToast(
            resolved,
            explorerKind === "explorer_dir" ? "✓ 已在资源管理器打开目录" : "✓ 已在资源管理器定位"
          );
        }
      } catch {
        // Ignore transient offline error
      }
    },
    [absPath, fileId, mediaId, explorerKind]
  );

  const canResolve = Boolean(
    absPath || normalizeCleanFileId(fileId) || normalizeCleanFileId(mediaId)
  );

  return (
    <button
      ref={btnRef}
      type="button"
      aria-label={tooltipText}
      onClick={(e) => void handleOpenExplorer(e)}
      onMouseEnter={(e) => {
        hoveredRef.current = true;
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, tooltipText, "top");
      }}
      onMouseLeave={(e) => {
        hoveredRef.current = false;
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      onFocus={(e) => {
        hoveredRef.current = true;
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, tooltipText, "top");
      }}
      onBlur={(e) => {
        hoveredRef.current = false;
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      disabled={resolving || !canResolve}
      className={`inline-flex items-center justify-center gap-1 rounded-[7px] border text-[11px] font-medium whitespace-nowrap transition-all select-none ${
        iconOnly ? "w-7 h-7 p-0" : "px-2 py-1"
      } ${
        opened
          ? "bg-emerald-500/18 text-emerald-700 [.dark_&]:text-emerald-300 border-emerald-500/45 shadow-2xs"
          : "bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] border-[var(--atlas-border-strong)]/80 hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)]"
      } disabled:opacity-40 ${className}`}
    >
      {opened ? (
        <Check className="w-3.5 h-3.5 text-emerald-600 [.dark_&]:text-emerald-300 shrink-0" />
      ) : (
        <ExplorerFolderArrowIcon className="w-3.5 h-3.5 shrink-0" />
      )}
      {!iconOnly && <span>{tooltipText}</span>}
    </button>
  );
});

export interface OpenInAtlasFolderButtonProps {
  relPath?: string | null;
  absPath?: string | null;
  fileId?: string | null;
  mediaId?: string | null;
  fileName?: string | null;
  workspaceId?: string | null;
  projectId?: string | null;
  isDirectory?: boolean;
  label?: string;
  iconOnly?: boolean;
  className?: string;
}

export const OpenInAtlasFolderButton = memo(function OpenInAtlasFolderButton({
  relPath,
  absPath,
  fileId,
  mediaId,
  fileName,
  workspaceId,
  projectId,
  isDirectory = false,
  label = "在面板文件夹中打开",
  iconOnly = true,
  className = "",
}: OpenInAtlasFolderButtonProps) {
  const btnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const el = btnRef.current;
    return () => {
      hideFloatingIconTooltip(el);
    };
  }, []);

  const canResolve = Boolean(
    relPath || absPath || normalizeCleanFileId(fileId) || normalizeCleanFileId(mediaId)
  );

  return (
    <button
      ref={btnRef}
      type="button"
      aria-label={label}
      disabled={!canResolve}
      onClick={(e) => {
        e.stopPropagation();
        e.preventDefault();
        hideFloatingIconTooltip(e.currentTarget);
        dispatchAtlasFolderJump({
          relPath,
          absPath,
          fileId,
          mediaId,
          fileName,
          workspaceId,
          projectId,
          isDirectory,
        });
      }}
      onMouseEnter={(e) => {
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, label, "top");
      }}
      onMouseLeave={(e) => {
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      onFocus={(e) => {
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, label, "top");
      }}
      onBlur={(e) => {
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      className={`inline-flex items-center justify-center gap-1 rounded-[7px] border text-[11px] font-medium whitespace-nowrap transition-all select-none ${
        iconOnly ? "w-7 h-7 p-0" : "px-2 py-1"
      } bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] border-[var(--atlas-border-strong)]/80 hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)] disabled:opacity-40 ${className}`}
    >
      <FolderTree className="w-3.5 h-3.5 shrink-0" />
      {!iconOnly && <span>{label}</span>}
    </button>
  );
});

export interface CopyPathButtonProps {
  absPath?: string | null;
  relPath?: string | null;
  fileId?: string | null;
  mediaId?: string | null;
  fileName?: string | null;
  workspaceId?: string | null;
  projectId?: string | null;
  label?: string;
  copiedLabel?: string;
  iconOnly?: boolean;
  showAtlasFolder?: boolean;
  showExplorer?: boolean;
  explorerKind?: "explorer_select" | "explorer_dir";
  explorerLabel?: string;
  atlasFolderLabel?: string;
  className?: string;
  title?: string;
  onCopied?: (absPath: string) => void;
}

export const CopyPathButton = memo(function CopyPathButton({
  absPath,
  relPath,
  fileId,
  mediaId,
  fileName,
  workspaceId,
  projectId,
  label = "复制路径",
  copiedLabel = "✓ 已复制",
  iconOnly = true,
  showAtlasFolder = true,
  showExplorer = true,
  explorerKind = "explorer_select",
  explorerLabel = "在 Explorer 打开",
  atlasFolderLabel = "在面板文件夹中打开",
  className = "",
  title,
  onCopied,
}: CopyPathButtonProps) {
  const [copied, setCopied] = useState(false);
  const [resolving, setResolving] = useState(false);
  const timerRef = useRef<number | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const hoveredRef = useRef(false);

  const tooltipText = copied ? copiedLabel : title ?? label;

  useEffect(() => {
    if (iconOnly && hoveredRef.current && btnRef.current) {
      showFloatingIconTooltip(btnRef.current, tooltipText, "top");
    }
  }, [iconOnly, tooltipText]);

  useEffect(() => {
    const el = btnRef.current;
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      hideFloatingIconTooltip(el);
    };
  }, []);

  const handleCopy = useCallback(
    async (e: React.MouseEvent<HTMLButtonElement>) => {
      e.stopPropagation();
      e.preventDefault();

      setResolving(true);
      let resolved = "";
      try {
        resolved = await resolveTargetAbsPath(absPath, fileId, mediaId);
      } finally {
        setResolving(false);
      }

      if (!resolved) return;

      const ok = await copyToClipboard(resolved);
      if (ok) {
        setCopied(true);
        if (timerRef.current !== null) window.clearTimeout(timerRef.current);
        timerRef.current = window.setTimeout(() => setCopied(false), 1500);
        dispatchCopyPathToast(resolved);
        onCopied?.(resolved);
      }
    },
    [absPath, fileId, mediaId, onCopied]
  );

  const canResolve = Boolean(
    absPath || normalizeCleanFileId(fileId) || normalizeCleanFileId(mediaId)
  );

  const copyBtn = (
    <button
      ref={btnRef}
      type="button"
      aria-label={tooltipText}
      onClick={(e) => void handleCopy(e)}
      onMouseEnter={(e) => {
        hoveredRef.current = true;
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, tooltipText, "top");
      }}
      onMouseLeave={(e) => {
        hoveredRef.current = false;
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      onFocus={(e) => {
        hoveredRef.current = true;
        if (iconOnly) showFloatingIconTooltip(e.currentTarget, tooltipText, "top");
      }}
      onBlur={(e) => {
        hoveredRef.current = false;
        if (iconOnly) hideFloatingIconTooltip(e.currentTarget);
      }}
      disabled={resolving || !canResolve}
      title={iconOnly ? undefined : title ?? (absPath ? `复制完整路径：${absPath}` : "复制完整路径")}
      className={`inline-flex items-center justify-center gap-1 rounded-[7px] border text-[11px] font-medium whitespace-nowrap transition-all select-none ${
        iconOnly ? "w-7 h-7 p-0" : "px-2 py-1"
      } ${
        copied
          ? "bg-emerald-500/18 text-emerald-700 [.dark_&]:text-emerald-300 border-emerald-500/45 shadow-2xs"
          : "bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] border-[var(--atlas-border-strong)]/80 hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)]"
      } disabled:opacity-40 ${className}`}
    >
      {copied ? (
        <Check className="w-3.5 h-3.5 text-emerald-600 [.dark_&]:text-emerald-300 shrink-0" />
      ) : (
        <Clipboard className="w-3.5 h-3.5 shrink-0" />
      )}
      {!iconOnly && <span>{copied ? copiedLabel : label}</span>}
    </button>
  );

  if (!showAtlasFolder && !showExplorer) {
    return copyBtn;
  }

  return (
    <span className="inline-flex items-center gap-1 shrink-0">
      {copyBtn}
      {showAtlasFolder && (
        <OpenInAtlasFolderButton
          relPath={relPath}
          absPath={absPath}
          fileId={fileId}
          mediaId={mediaId}
          fileName={fileName}
          workspaceId={workspaceId}
          projectId={projectId}
          isDirectory={explorerKind === "explorer_dir"}
          label={atlasFolderLabel}
          iconOnly={iconOnly}
          className={className}
        />
      )}
      {showExplorer && (
        <OpenInExplorerButton
          absPath={absPath}
          fileId={fileId}
          mediaId={mediaId}
          explorerKind={explorerKind}
          label={explorerLabel}
          iconOnly={iconOnly}
          className={className}
        />
      )}
    </span>
  );
});

export function dispatchSummonProjectStructure(payload: ProjectStructureSummonPayload): void {
  if (typeof window === "undefined") return;
  dismissUniversalPeekImmediate();
  window.dispatchEvent(
    new CustomEvent("atlas:summon-project-structure", {
      detail: payload,
    })
  );
}

/* ---------------------------------------------------------------------------
 * 4. Unlimited Multi-Page Document Peek Rail & Horizontal Filmstrip (P01 .. PN)
 *    Supports PPTX, PPT, PDF, DOCX/DOC/RTF/ODT, and multi-frame docs with zero
 *    4-page or 60-page caps, lazy loading, wheel/keyboard flip, and click-to-jump.
 * --------------------------------------------------------------------------- */
interface FilePeekDocPageItem {
  page_no: number;
  label: string;
  title?: string | null;
  thumb_url: string;
  fallback_thumb_url?: string | null;
}

const slidesDetailCache = new Map<string, FilePeekSlideItem[]>();
const INITIAL_VISIBLE_PAGES = 120;
const PAGE_EXPAND_CHUNK = 80;

function formatPageCode(pageNo: number, totalPages?: number | null): string {
  const digits = (totalPages ?? 0) >= 100 || pageNo >= 100 ? 3 : 2;
  return `P${String(pageNo).padStart(digits, "0")}`;
}

const DocRailPageThumb = memo(function DocRailPageThumb({
  item,
  isSlideAspect,
  isActive,
  isMatched,
  eager,
  knownPageCount,
  onHoverPage,
  onOpenInternalPage,
  onOpenExternalPage,
  onOutOfRangeError,
}: {
  item: FilePeekDocPageItem;
  isSlideAspect: boolean;
  isActive: boolean;
  isMatched: boolean;
  eager: boolean;
  knownPageCount: number | null;
  onHoverPage: (pageNo: number) => void;
  onOpenInternalPage: (pageNo: number) => void;
  onOpenExternalPage: (pageNo: number) => void;
  onOutOfRangeError: (pageNo: number) => void;
}) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [src, setSrc] = useState<string>(item.thumb_url);
  const [loaded, setLoaded] = useState<boolean>(() => loadedThumbUrls.has(item.thumb_url));
  const [triedFallback, setTriedFallback] = useState(false);
  const [retried, setRetried] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setSrc(item.thumb_url);
    setTriedFallback(false);
    setRetried(false);
    setFailed(false);
    setLoaded(loadedThumbUrls.has(item.thumb_url));
  }, [item.thumb_url]);

  useLayoutEffect(() => {
    const el = imgRef.current;
    if (el && src && el.complete && el.naturalWidth > 0) {
      loadedThumbUrls.add(src);
      if (!loaded) setLoaded(true);
    }
  }, [src, loaded]);

  const pageLabel = item.label || formatPageCode(item.page_no, knownPageCount);
  const captionText =
    item.title && !/^slide\s*#?\d+$/i.test(item.title.trim())
      ? item.title.trim()
      : `第 ${item.page_no} 页`;

  return (
    <div
      data-pdf-rail-page={item.page_no}
      data-peek-page-item={item.page_no}
      onMouseEnter={() => onHoverPage(item.page_no)}
      className={`group/pdfp relative block w-full text-left rounded-[7px] overflow-hidden transition-transform duration-150 ${
        isMatched
          ? isActive
            ? "scale-[1.03] ring-2 ring-amber-400 shadow-[0_8px_22px_-6px_rgba(245,158,11,0.65)]"
            : "ring-2 ring-amber-400/85 opacity-95 hover:opacity-100"
          : isActive
            ? "scale-[1.025] ring-1 ring-[var(--atlas-accent)] shadow-[0_8px_20px_-8px_rgba(14,165,164,0.55)]"
            : "opacity-90 hover:opacity-100 ring-1 ring-black/12 [.dark_&]:ring-white/12"
      }`}
    >
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          if (e.ctrlKey || e.metaKey) {
            onOpenExternalPage(item.page_no);
            return;
          }
          onOpenInternalPage(item.page_no);
        }}
        title={
          item.title
            ? `打开 ${pageLabel} · ${item.title}`
            : `打开第 ${item.page_no} 页`
        }
        className="block w-full text-left"
      >
        <div
          className={`relative w-full bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] overflow-hidden flex items-center justify-center ${
            !loaded && !failed ? (isSlideAspect ? "aspect-[16/9]" : "min-h-[84px]") : ""
          }`}
        >
          {!loaded && !failed && (
            <div
              aria-hidden="true"
              className="absolute inset-0 animate-pulse flex flex-col items-center justify-center gap-1 bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]"
            >
              <FileText className="w-4 h-4 opacity-70" />
              <span className="text-[9px] font-mono">{pageLabel}</span>
            </div>
          )}
          {failed ? (
            <div className="w-full py-5 flex flex-col items-center justify-center gap-1 bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]">
              <FileText className="w-4 h-4 opacity-60" />
              <span className="text-[9px] font-mono">{pageLabel}</span>
            </div>
          ) : (
            <img
              ref={imgRef}
              src={src}
              alt={`${pageLabel} ${captionText}`}
              loading={eager ? "eager" : "lazy"}
              decoding="async"
              onLoad={() => {
                loadedThumbUrls.add(src);
                setLoaded(true);
              }}
              onError={() => {
                if (
                  item.fallback_thumb_url &&
                  !triedFallback &&
                  item.fallback_thumb_url !== src
                ) {
                  setTriedFallback(true);
                  setSrc(item.fallback_thumb_url);
                  setLoaded(loadedThumbUrls.has(item.fallback_thumb_url));
                  return;
                }
                if (
                  (knownPageCount === null && item.page_no > 1) ||
                  (knownPageCount !== null && item.page_no > knownPageCount)
                ) {
                  onOutOfRangeError(item.page_no);
                  return;
                }
                if (!retried) {
                  setRetried(true);
                  const retryBase = item.fallback_thumb_url || item.thumb_url;
                  window.setTimeout(() => {
                    setSrc(appendRetryParam(retryBase, 1));
                    setLoaded(false);
                  }, 300);
                } else {
                  setFailed(true);
                  setLoaded(true);
                }
              }}
              className={`block w-full h-auto bg-white transition-opacity duration-150 ${
                loaded ? "opacity-100" : "opacity-0"
              }`}
            />
          )}

          {isMatched && (
            <span className="pointer-events-none absolute top-1 left-1 px-1.5 py-0.5 rounded text-[8.5px] font-mono font-semibold bg-amber-500 text-slate-950 shadow-xs">
              命中页
            </span>
          )}
        </div>

        <div
          className={`absolute inset-x-0 bottom-0 px-2 py-1 bg-gradient-to-t from-slate-950/92 via-slate-950/68 to-transparent flex items-center justify-between gap-1 transition-opacity ${
            isActive || isMatched ? "opacity-100" : "opacity-85"
          }`}
        >
          <span
            className={`font-mono text-[9.5px] font-semibold tabular-nums shrink-0 ${
              isMatched ? "text-amber-300" : "text-teal-300"
            }`}
          >
            {pageLabel}
          </span>
          <span className="text-[9.5px] text-slate-200 truncate">
            {captionText}
          </span>
        </div>
      </button>

      {/* 1-Click External Open-at-Page Button (`↗`) */}
      <button
        type="button"
        aria-label={`外部打开第 ${item.page_no} 页`}
        title={`外部打开第 ${item.page_no} 页`}
        onClick={(e) => {
          e.stopPropagation();
          onOpenExternalPage(item.page_no);
        }}
        className="absolute top-1 right-1 w-5 h-5 rounded-[5px] bg-slate-950/86 text-teal-200 border border-teal-400/40 flex items-center justify-center opacity-0 group-hover/pdfp:opacity-100 hover:bg-teal-400 hover:text-slate-950 transition-all shadow-xs"
      >
        <ArrowUpRight className="w-3 h-3" />
      </button>
    </div>
  );
});

function FramelessDocPagePeekRail({
  fileId,
  pages,
  totalPageCount,
  isSlideAspect,
  activePageNo,
  matchedPageSet,
  autoScrollPageNo,
  isDark,
  maxHeightPx,
  onSelectPage,
  onOpenInternalPage,
  onOpenExternalPage,
  onOutOfRangeError,
}: {
  fileId: string;
  pages: FilePeekDocPageItem[];
  totalPageCount: number | null;
  isSlideAspect: boolean;
  activePageNo: number;
  matchedPageSet: Set<number>;
  autoScrollPageNo: number | null;
  isDark: boolean;
  maxHeightPx: number;
  onSelectPage: (pageNo: number) => void;
  onOpenInternalPage: (pageNo: number) => void;
  onOpenExternalPage: (pageNo: number) => void;
  onOutOfRangeError: (pageNo: number) => void;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const lastAutoScrolledKeyRef = useRef<string>("");
  const [visibleLimit, setVisibleLimit] = useState(INITIAL_VISIBLE_PAGES);

  useEffect(() => {
    setVisibleLimit(INITIAL_VISIBLE_PAGES);
    lastAutoScrolledKeyRef.current = "";
  }, [fileId]);

  useEffect(() => {
    if (activePageNo + 16 > visibleLimit) {
      setVisibleLimit((prev) =>
        Math.max(prev, activePageNo + PAGE_EXPAND_CHUNK)
      );
    }
  }, [activePageNo, visibleLimit]);

  const renderedPages = useMemo(
    () =>
      pages.length <= visibleLimit ? pages : pages.slice(0, visibleLimit),
    [pages, visibleLimit]
  );

  // Auto-scroll smoothly when page changes via wheel, keyboard, or matched query
  useEffect(() => {
    const targetNo = autoScrollPageNo ?? activePageNo;
    if (!targetNo || targetNo < 1) return;
    const key = `${fileId}::${targetNo}::${renderedPages.length}`;
    if (lastAutoScrolledKeyRef.current === key) return;
    const container = scrollRef.current;
    if (!container) return;
    const targetBtn = container.querySelector(
      `[data-peek-page-item="${targetNo}"]`
    ) as HTMLElement | null;
    if (targetBtn) {
      lastAutoScrolledKeyRef.current = key;
      const itemTop = targetBtn.offsetTop;
      const itemBottom = itemTop + targetBtn.offsetHeight;
      const viewTop = container.scrollTop;
      const viewBottom = viewTop + container.clientHeight;
      if (itemTop < viewTop + 20 || itemBottom > viewBottom - 20) {
        const offset =
          itemTop - container.clientHeight * 0.5 + targetBtn.offsetHeight * 0.5;
        container.scrollTo({ top: Math.max(0, offset), behavior: "smooth" });
      }
    }
  }, [fileId, autoScrollPageNo, activePageNo, renderedPages.length]);

  if (pages.length === 0) return null;

  const displayTotal = Math.max(totalPageCount ?? 0, pages.length);
  const counterText = `${formatPageCode(activePageNo, displayTotal)} / ${displayTotal}`;

  return (
    <div
      data-peek-filmstrip="rail"
      data-peek-page-count={displayTotal}
      data-peek-active-page={activePageNo}
      style={{
        width: isSlideAspect ? "196px" : "184px",
        height: `${Math.min(540, Math.max(320, maxHeightPx))}px`,
        background: isDark
          ? "linear-gradient(90deg, rgba(14,165,164,0.06) 0%, rgba(11,17,27,0.88) 14%, rgba(11,17,27,0.88) 86%, rgba(14,165,164,0.06) 100%)"
          : "linear-gradient(90deg, rgba(13,148,136,0.06) 0%, rgba(255,255,255,0.92) 14%, rgba(255,255,255,0.92) 86%, rgba(13,148,136,0.06) 100%)",
        backdropFilter: "blur(14px)",
        boxShadow: isDark
          ? "0 10px 24px -12px rgba(2, 6, 23, 0.72)"
          : "0 10px 24px -12px rgba(15, 23, 42, 0.22)",
      }}
      className="relative shrink-0 flex flex-col overflow-visible select-none rounded-[10px]"
    >
      {/* Left & Right Ultra-Fine Dual Specular Light-Veils */}
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-3 left-0 w-[1.5px]"
        style={{
          background: isDark
            ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.68) 22%, rgba(45,212,191,0.78) 50%, rgba(56,189,248,0.68) 78%, transparent 100%)"
            : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.52) 22%, rgba(14,165,164,0.68) 50%, rgba(13,148,136,0.52) 78%, transparent 100%)",
        }}
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-3 right-0 w-[1.5px]"
        style={{
          background: isDark
            ? "linear-gradient(to bottom, transparent 0%, rgba(56,189,248,0.68) 22%, rgba(45,212,191,0.78) 50%, rgba(56,189,248,0.68) 78%, transparent 100%)"
            : "linear-gradient(to bottom, transparent 0%, rgba(13,148,136,0.52) 22%, rgba(14,165,164,0.68) 50%, rgba(13,148,136,0.52) 78%, transparent 100%)",
        }}
      />

      {/* Compact P01 / N Counter + Prev/Next Steppers */}
      <div className="px-2.5 pt-2 pb-1 flex items-center justify-between gap-1 text-[10px] font-mono text-[var(--atlas-accent)] shrink-0">
        <span className="truncate font-semibold tabular-nums">{counterText}</span>
        {displayTotal > 1 && (
          <div className="inline-flex items-center gap-0.5 shrink-0">
            <button
              type="button"
              aria-label="上一页"
              title="上一页"
              disabled={activePageNo <= 1}
              onClick={(e) => {
                e.stopPropagation();
                onSelectPage(Math.max(1, activePageNo - 1));
              }}
              className="w-4 h-4 rounded flex items-center justify-center text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)] disabled:opacity-30 transition-colors"
            >
              <ChevronLeft className="w-3 h-3" />
            </button>
            <button
              type="button"
              aria-label="下一页"
              title="下一页"
              disabled={activePageNo >= displayTotal}
              onClick={(e) => {
                e.stopPropagation();
                onSelectPage(Math.min(displayTotal, activePageNo + 1));
              }}
              className="w-4 h-4 rounded flex items-center justify-center text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)] disabled:opacity-30 transition-colors"
            >
              <ChevronRight className="w-3 h-3" />
            </button>
          </div>
        )}
      </div>

      {/* Scrollable Page Stream (All 1..N pages, lazy-loaded!) */}
      <div
        ref={scrollRef}
        data-ctrl-wheel-scroll="true"
        onScroll={(e) => {
          if (visibleLimit >= pages.length) return;
          const el = e.currentTarget;
          if (el.scrollTop + el.clientHeight >= el.scrollHeight - 240) {
            setVisibleLimit((prev) => Math.min(pages.length, prev + PAGE_EXPAND_CHUNK));
          }
        }}
        style={{
          maskImage:
            "linear-gradient(to bottom, transparent 0%, black 6%, black 94%, transparent 100%)",
          WebkitMaskImage:
            "linear-gradient(to bottom, transparent 0%, black 6%, black 94%, transparent 100%)",
        }}
        className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto px-3 py-3 space-y-2"
      >
        {renderedPages.map((pg, idx) => (
          <DocRailPageThumb
            key={`${fileId}-doc-p-${pg.page_no}`}
            item={pg}
            isSlideAspect={isSlideAspect}
            isActive={activePageNo === pg.page_no}
            isMatched={matchedPageSet.has(pg.page_no)}
            eager={
              idx < 6 ||
              Math.abs(pg.page_no - activePageNo) <= 2 ||
              matchedPageSet.has(pg.page_no)
            }
            knownPageCount={displayTotal}
            onHoverPage={onSelectPage}
            onOpenInternalPage={onOpenInternalPage}
            onOpenExternalPage={onOpenExternalPage}
            onOutOfRangeError={onOutOfRangeError}
          />
        ))}
        {visibleLimit < pages.length && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              setVisibleLimit((prev) => Math.min(pages.length, prev + PAGE_EXPAND_CHUNK));
            }}
            className="w-full py-1.5 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[10px] font-mono text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)] transition-colors"
          >
            加载更多页 ({renderedPages.length}/{pages.length})
          </button>
        )}
      </div>
    </div>
  );
}

/* In-Card Horizontally Scrollable Filmstrip (Used whenever side rail doesn't fit — NEVER capped at 4!) */
const InlineFilmstripThumb = memo(function InlineFilmstripThumb({
  item,
  isSlideAspect,
  isActive,
  isMatched,
  eager,
  knownPageCount,
  onSelectPage,
  onOpenInternalPage,
  onOpenExternalPage,
  onOutOfRangeError,
}: {
  item: FilePeekDocPageItem;
  isSlideAspect: boolean;
  isActive: boolean;
  isMatched: boolean;
  eager: boolean;
  knownPageCount: number | null;
  onSelectPage: (pageNo: number) => void;
  onOpenInternalPage: (pageNo: number) => void;
  onOpenExternalPage: (pageNo: number) => void;
  onOutOfRangeError: (pageNo: number) => void;
}) {
  const [src, setSrc] = useState<string>(item.thumb_url);
  const [triedFallback, setTriedFallback] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setSrc(item.thumb_url);
    setTriedFallback(false);
    setFailed(false);
  }, [item.thumb_url]);

  const pageLabel = item.label || formatPageCode(item.page_no, knownPageCount);

  return (
    <div
      data-peek-page-item={item.page_no}
      onMouseEnter={() => onSelectPage(item.page_no)}
      className={`group/slstrip relative shrink-0 rounded-[6px] overflow-hidden border transition-all bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] ${
        isSlideAspect ? "w-[88px]" : "w-[64px]"
      } ${
        isMatched
          ? isActive
            ? "border-amber-400 ring-2 ring-amber-400/75"
            : "border-amber-400/80 ring-1 ring-amber-400/50"
          : isActive
            ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]"
            : "border-[var(--atlas-border)] opacity-85 hover:opacity-100"
      }`}
    >
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          if (e.ctrlKey || e.metaKey) {
            onOpenExternalPage(item.page_no);
            return;
          }
          onOpenInternalPage(item.page_no);
        }}
        className="w-full block text-left"
        title={
          item.title
            ? `打开 ${pageLabel} · ${item.title}`
            : `打开第 ${item.page_no} 页`
        }
      >
        <div
          className={`w-full flex items-center justify-center overflow-hidden bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] ${
            isSlideAspect ? "aspect-[16/9]" : "aspect-[3/4]"
          }`}
        >
          {failed ? (
            <span className="text-[9px] font-mono text-[var(--atlas-ink-muted)]">
              {pageLabel}
            </span>
          ) : (
            <img
              src={src}
              alt={`${pageLabel}`}
              decoding="async"
              loading={eager ? "eager" : "lazy"}
              className="block w-full h-full object-cover bg-white"
              onError={() => {
                if (
                  item.fallback_thumb_url &&
                  !triedFallback &&
                  item.fallback_thumb_url !== src
                ) {
                  setTriedFallback(true);
                  setSrc(item.fallback_thumb_url);
                  return;
                }
                if (
                  (knownPageCount === null && item.page_no > 1) ||
                  (knownPageCount !== null && item.page_no > knownPageCount)
                ) {
                  onOutOfRangeError(item.page_no);
                  return;
                }
                setFailed(true);
              }}
            />
          )}
        </div>
        <span
          className={`pointer-events-none absolute left-1 bottom-0.5 px-1 rounded text-[8.5px] font-mono font-semibold ${
            isMatched
              ? "bg-amber-500 text-slate-950"
              : "bg-slate-950/82 text-white"
          }`}
        >
          {pageLabel}
        </span>
      </button>
      <button
        type="button"
        aria-label={`外部打开第 ${item.page_no} 页`}
        title={`外部打开第 ${item.page_no} 页`}
        onClick={(e) => {
          e.stopPropagation();
          onOpenExternalPage(item.page_no);
        }}
        className="absolute top-0.5 right-0.5 w-4 h-4 rounded bg-slate-950/85 text-teal-200 flex items-center justify-center opacity-0 group-hover/slstrip:opacity-100 hover:bg-teal-400 hover:text-slate-950 transition-opacity"
      >
        <ArrowUpRight className="w-2.5 h-2.5" />
      </button>
    </div>
  );
});

function InlineHorizontalPageFilmstrip({
  fileId,
  pages,
  totalPageCount,
  isSlideAspect,
  activePageNo,
  matchedPageSet,
  onSelectPage,
  onOpenInternalPage,
  onOpenExternalPage,
  onOutOfRangeError,
}: {
  fileId: string;
  pages: FilePeekDocPageItem[];
  totalPageCount: number | null;
  isSlideAspect: boolean;
  activePageNo: number;
  matchedPageSet: Set<number>;
  onSelectPage: (pageNo: number) => void;
  onOpenInternalPage: (pageNo: number) => void;
  onOpenExternalPage: (pageNo: number) => void;
  onOutOfRangeError: (pageNo: number) => void;
}) {
  const stripRef = useRef<HTMLDivElement | null>(null);
  const [visibleLimit, setVisibleLimit] = useState(INITIAL_VISIBLE_PAGES);

  useEffect(() => {
    setVisibleLimit(INITIAL_VISIBLE_PAGES);
  }, [fileId]);

  useEffect(() => {
    if (activePageNo + 16 > visibleLimit) {
      setVisibleLimit((prev) => Math.max(prev, activePageNo + PAGE_EXPAND_CHUNK));
    }
  }, [activePageNo, visibleLimit]);

  const renderedPages = useMemo(
    () => (pages.length <= visibleLimit ? pages : pages.slice(0, visibleLimit)),
    [pages, visibleLimit]
  );

  // Convert vertical wheel over the horizontal filmstrip into smooth horizontal scrolling
  useEffect(() => {
    const el = stripRef.current;
    if (!el || pages.length <= 1) return;
    const onWheel = (e: WheelEvent) => {
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      e.preventDefault();
      e.stopPropagation();
      el.scrollLeft += e.deltaY;
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [pages.length]);

  useEffect(() => {
    const container = stripRef.current;
    if (!container) return;
    const targetEl = container.querySelector(
      `[data-peek-page-item="${activePageNo}"]`
    ) as HTMLElement | null;
    if (!targetEl) return;
    const leftEdge = targetEl.offsetLeft;
    const rightEdge = leftEdge + targetEl.offsetWidth;
    if (
      leftEdge < container.scrollLeft + 12 ||
      rightEdge > container.scrollLeft + container.clientWidth - 12
    ) {
      container.scrollTo({
        left: Math.max(0, leftEdge - container.clientWidth * 0.5 + targetEl.offsetWidth * 0.5),
        behavior: "smooth",
      });
    }
  }, [activePageNo, renderedPages.length]);

  if (pages.length <= 1) return null;

  const displayTotal = Math.max(totalPageCount ?? 0, pages.length);

  return (
    <div
      data-peek-filmstrip="horizontal"
      data-peek-page-count={displayTotal}
      data-peek-active-page={activePageNo}
      className="space-y-1 select-none"
    >
      <div className="flex items-center justify-between gap-2 text-[10px] font-mono text-[var(--atlas-ink-muted)]">
        <span className="font-semibold text-[var(--atlas-accent)] tabular-nums">
          {formatPageCode(activePageNo, displayTotal)} / {displayTotal}
        </span>
        <div className="inline-flex items-center gap-0.5">
          <button
            type="button"
            aria-label="上一页"
            title="上一页"
            disabled={activePageNo <= 1}
            onClick={(e) => {
              e.stopPropagation();
              onSelectPage(Math.max(1, activePageNo - 1));
            }}
            className="w-5 h-5 rounded border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] flex items-center justify-center text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] disabled:opacity-35 transition-colors"
          >
            <ChevronLeft className="w-3 h-3" />
          </button>
          <button
            type="button"
            aria-label="下一页"
            title="下一页"
            disabled={activePageNo >= displayTotal}
            onClick={(e) => {
              e.stopPropagation();
              onSelectPage(Math.min(displayTotal, activePageNo + 1));
            }}
            className="w-5 h-5 rounded border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] flex items-center justify-center text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] disabled:opacity-35 transition-colors"
          >
            <ChevronRight className="w-3 h-3" />
          </button>
        </div>
      </div>

      <div
        ref={stripRef}
        data-ctrl-wheel-scroll="true"
        onScroll={(e) => {
          if (visibleLimit >= pages.length) return;
          const el = e.currentTarget;
          if (el.scrollLeft + el.clientWidth >= el.scrollWidth - 240) {
            setVisibleLimit((prev) => Math.min(pages.length, prev + PAGE_EXPAND_CHUNK));
          }
        }}
        className="atlas-thin-scroll flex flex-nowrap items-stretch gap-1.5 overflow-x-auto pb-1"
      >
        {renderedPages.map((pg, idx) => (
          <InlineFilmstripThumb
            key={`${fileId}-strip-p-${pg.page_no}`}
            item={pg}
            isSlideAspect={isSlideAspect}
            isActive={activePageNo === pg.page_no}
            isMatched={matchedPageSet.has(pg.page_no)}
            eager={
              idx < 6 ||
              Math.abs(pg.page_no - activePageNo) <= 2 ||
              matchedPageSet.has(pg.page_no)
            }
            knownPageCount={displayTotal}
            onSelectPage={onSelectPage}
            onOpenInternalPage={onOpenInternalPage}
            onOpenExternalPage={onOpenExternalPage}
            onOutOfRangeError={onOutOfRangeError}
          />
        ))}
        {visibleLimit < pages.length && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              setVisibleLimit((prev) => Math.min(pages.length, prev + PAGE_EXPAND_CHUNK));
            }}
            className="shrink-0 px-2.5 rounded-[6px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[10px] font-mono text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)] transition-colors"
          >
            +{pages.length - renderedPages.length} 页
          </button>
        )}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * 5. Universal Floating Peek Portal Card (<UniversalFilePeek />)
 * --------------------------------------------------------------------------- */
function buildFullDocumentPages(opts: {
  fileId: string;
  ext: string;
  isPptx: boolean;
  isPagedA4Doc: boolean;
  isMultiFrameNonPdf: boolean;
  pageCount: number | null | undefined;
  pdfPages: FilePeekPdfPageItem[] | undefined;
  pageThumbs: Array<string | FilePeekPdfPageItem> | undefined;
  slideThumbs: Array<string | FilePeekSlideItem> | undefined;
  extraSlides: FilePeekSlideItem[] | undefined;
}): FilePeekDocPageItem[] {
  const {
    fileId,
    ext,
    isPptx,
    isPagedA4Doc,
    isMultiFrameNonPdf,
    pageCount,
    pdfPages,
    pageThumbs,
    slideThumbs,
    extraSlides,
  } = opts;
  if (!fileId) return [];
  if (!isPagedA4Doc && !isPptx && !isMultiFrameNonPdf) return [];

  const encodedFid = encodeURIComponent(fileId);
  const byPage = new Map<number, { title?: string | null; label?: string | null; thumbUrl?: string | null }>();
  let maxObservedPage = 0;

  const upsert = (
    pageNo: number,
    entry: { title?: string | null; label?: string | null; thumbUrl?: string | null }
  ) => {
    if (!Number.isFinite(pageNo) || pageNo < 1) return;
    const p = Math.floor(pageNo);
    if (p > maxObservedPage) maxObservedPage = p;
    const prev = byPage.get(p);
    byPage.set(p, {
      title: entry.title || prev?.title || null,
      label: entry.label || prev?.label || null,
      thumbUrl: entry.thumbUrl || prev?.thumbUrl || null,
    });
  };

  if (pdfPages && pdfPages.length > 0) {
    pdfPages.forEach((p, idx) => {
      const pNo = p.page_no || idx + 1;
      upsert(pNo, {
        label: p.label,
        thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(p.thumb_url, 420)),
      });
    });
  }

  if (pageThumbs && pageThumbs.length > 0) {
    pageThumbs.forEach((item, idx) => {
      if (typeof item === "string") {
        upsert(idx + 1, {
          thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(item, 420)),
        });
      } else {
        const pNo = item.page_no || idx + 1;
        upsert(pNo, {
          label: item.label,
          thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(item.thumb_url, 420)),
        });
      }
    });
  }

  if (slideThumbs && slideThumbs.length > 0) {
    slideThumbs.forEach((item, idx) => {
      if (typeof item === "string") {
        upsert(idx + 1, {
          thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(item, 420) ?? item),
        });
      } else {
        const sNo = item.slide_no || idx + 1;
        upsert(sNo, {
          title: item.title,
          thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(item.thumb_url, 420) ?? item.thumb_url),
        });
      }
    });
  }

  if (extraSlides && extraSlides.length > 0) {
    extraSlides.forEach((item, idx) => {
      const sNo = item.slide_no || idx + 1;
      upsert(sNo, {
        title: item.title,
        thumbUrl: ensureThumbCacheV7(normalizeThumbUrl(item.thumb_url, 420) ?? item.thumb_url),
      });
    });
  }

  const declaredCount =
    pageCount && Number.isFinite(pageCount) && pageCount > 0
      ? Math.floor(pageCount)
      : 0;
  // Single-page PDF/DOCX/PPTX stays at 1 until authoritative page_count arrives (zero speculative 404s!)
  const totalPages = Math.max(declaredCount, maxObservedPage, isPagedA4Doc ? 1 : 0);
  if (totalPages <= 0) return [];

  const isLegacyPpt = ext === ".ppt";
  const items: FilePeekDocPageItem[] = [];
  for (let p = 1; p <= totalPages; p += 1) {
    const rec = byPage.get(p);
    const universalThumb = `/api/files/${encodedFid}/thumb?w=420&page=${p}&v=${PEEK_THUMB_CACHE_V}`;
    const slideThumb = `/api/slides/${encodedFid}/${p}/thumb?v=${PEEK_THUMB_CACHE_V}`;
    const primaryUrl =
      rec?.thumbUrl || (isPptx && !isLegacyPpt ? slideThumb : universalThumb);
    const fallbackUrl =
      isPptx && !isLegacyPpt && primaryUrl !== universalThumb
        ? universalThumb
        : primaryUrl !== slideThumb && isPptx && !isLegacyPpt
          ? slideThumb
          : null;

    items.push({
      page_no: p,
      label: rec?.label || formatPageCode(p, totalPages),
      title: rec?.title ?? null,
      thumb_url: primaryUrl,
      fallback_thumb_url: fallbackUrl,
    });
  }
  return items;
}

export function UniversalFilePeek({ theme = "light" }: { theme?: ThemeMode }) {
  const snap = useSyncExternalStore(
    subscribePeekStore,
    getPeekStoreSnapshot,
    () => CLOSED_SNAPSHOT
  );

  const cardRef = useRef<HTMLDivElement>(null);
  const stageBoxRef = useRef<HTMLDivElement>(null);
  const stageImgRef = useRef<HTMLImageElement>(null);
  const [cardHeight, setCardHeight] = useState(410);
  const [selectedPageOverride, setSelectedPageOverride] = useState<number | null>(null);
  const [stageSrcFailed, setStageSrcFailed] = useState(false);
  const [stageRetryAttempt, setStageRetryAttempt] = useState(0);
  const [stageFallbackUsed, setStageFallbackUsed] = useState(false);
  const [stageLoaded, setStageLoaded] = useState(false);
  const [hiddenDocPages, setHiddenDocPages] = useState<Record<number, boolean>>({});
  const [extraSlides, setExtraSlides] = useState<FilePeekSlideItem[] | undefined>(undefined);
  const [htmlLiveMode, setHtmlLiveMode] = useState(false);
  const [htmlPreviewIdx, setHtmlPreviewIdx] = useState(0);

  const seed = snap.seed;
  const enriched = snap.enriched;
  const cleanFid = normalizeCleanFileId(seed?.fileId || enriched?.file_id);
  const cleanMid = normalizeCleanFileId(seed?.mediaId);

  // Reset per-target overrides when target changes
  const targetIdentity = `${seed?.fileId ?? ""}|${seed?.relPath ?? ""}|${seed?.absPath ?? ""}|${seed?.name ?? ""}|${seed?.activeQuery ?? ""}`;
  useEffect(() => {
    setSelectedPageOverride(null);
    setStageSrcFailed(false);
    setStageRetryAttempt(0);
    setStageFallbackUsed(false);
    setHiddenDocPages({});
    setExtraSlides(cleanFid ? slidesDetailCache.get(cleanFid) : undefined);
    setHtmlLiveMode(false);
    setHtmlPreviewIdx(0);
  }, [targetIdentity, cleanFid]);

  // Measure actual card height for rock-solid viewport clamping
  useLayoutEffect(() => {
    const el = cardRef.current;
    if (!el || !snap.open) return;
    const measure = () => {
      const h = el.offsetHeight;
      if (h > 40) setCardHeight(h);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [snap.open, targetIdentity, snap.enriched, htmlLiveMode]);

  const mergedName = enriched?.name || seed?.name || "";
  const mergedExt = extractNormalizedExt(
    enriched?.ext || seed?.ext || mergedName
  );
  const mergedRelPath = enriched?.rel_path ?? seed?.relPath ?? "";
  const mergedAbsPath = enriched?.abs_path ?? seed?.absPath ?? "";
  const mergedProjectId = enriched?.project_id ?? seed?.projectId ?? null;
  const mergedProjectName = enriched?.project_name ?? seed?.projectName ?? null;
  const mergedSize = enriched?.size_bytes ?? seed?.sizeBytes ?? null;
  const mergedMtime = enriched?.mtime_iso ?? seed?.mtimeIso ?? null;
  const mergedPageCount = enriched?.page_count ?? seed?.pageCount ?? null;
  const mergedLineCount = enriched?.line_count ?? seed?.lineCount ?? null;
  const mergedSheetNames = enriched?.sheet_names ?? seed?.sheetNames ?? null;
  const mergedFormatFamily = enriched?.format_family ?? seed?.formatFamily ?? null;
  const mergedStructuredPreview =
    enriched?.structured_preview ?? seed?.structuredPreview ?? null;

  const resolvedFormat = useMemo(
    () => resolveFileFormat(mergedName, mergedExt, mergedRelPath, mergedFormatFamily),
    [mergedName, mergedExt, mergedRelPath, mergedFormatFamily]
  );

  const matchLocations: SearchMatchLocation[] = useMemo(() => {
    if (enriched?.match_locations && enriched.match_locations.length > 0) {
      return enriched.match_locations.slice(0, 4);
    }
    if (seed?.matchLocations && seed.matchLocations.length > 0) {
      return seed.matchLocations.slice(0, 4);
    }
    return [];
  }, [enriched?.match_locations, seed?.matchLocations]);

  const matchedPageSet = useMemo(() => {
    const s = new Set<number>();
    for (const loc of matchLocations) {
      if (loc.page && loc.page > 0) s.add(loc.page);
      if (loc.slide_no && loc.slide_no > 0) s.add(loc.slide_no);
    }
    if (seed?.slideNo && seed.slideNo > 0) s.add(seed.slideNo);
    return s;
  }, [matchLocations, seed?.slideNo]);

  const firstMatchedPageNo = useMemo(() => {
    for (const loc of matchLocations) {
      if (loc.page && loc.page > 0) return loc.page;
      if (loc.slide_no && loc.slide_no > 0) return loc.slide_no;
    }
    if (seed?.slideNo && seed.slideNo > 0) return seed.slideNo;
    return null;
  }, [matchLocations, seed?.slideNo]);

  const defaultMatchedPage = useMemo(() => {
    if (selectedPageOverride !== null) return selectedPageOverride;
    return firstMatchedPageNo;
  }, [selectedPageOverride, firstMatchedPageNo]);

  const isPptx =
    resolvedFormat.family === "ppt" || enriched?.preview_kind === "pptx";
  const isPdf =
    resolvedFormat.family === "pdf" || enriched?.preview_kind === "pdf";
  const isPagedOfficeDoc =
    resolvedFormat.family === "word" ||
    [".docx", ".doc", ".rtf", ".odt"].includes(mergedExt) ||
    enriched?.preview_kind === "word_paged";
  const isPagedA4Doc = isPdf || isPagedOfficeDoc;
  const isExcel = resolvedFormat.family === "excel";
  const isHtmlFile =
    mergedExt === ".html" ||
    mergedExt === ".htm" ||
    enriched?.preview_kind === "interactive_html";
  const isNonVisualText = !isHtmlFile && isNonVisualTextExt(mergedExt || mergedName);
  const isVisualStage =
    !isNonVisualText &&
    (isHtmlFile ||
      isPptx ||
      isPagedA4Doc ||
      isExcel ||
      enriched?.preview_kind === "image" ||
      resolvedFormat.isVisualThumb ||
      isVisualPreviewableExt(mergedExt || mergedName) ||
      Boolean(enriched?.thumb_url || seed?.thumbUrl));

  const isMultiFrameNonPdf =
    !isPagedA4Doc &&
    !isExcel &&
    !isHtmlFile &&
    (isPptx ||
      (resolvedFormat.isPaginated && (mergedPageCount ?? 0) > 1));

  const isPaginatedDoc =
    !isHtmlFile &&
    (isPagedA4Doc ||
      isPptx ||
      Boolean(mergedSheetNames && mergedSheetNames.length > 1) ||
      (resolvedFormat.isPaginated && (mergedPageCount ?? 0) > 1));

  // On-demand full PPTX slide metadata fetch if /peek returned truncated slides or lacked titles
  useEffect(() => {
    if (!snap.open || !isPptx || mergedExt === ".ppt" || !cleanFid || snap.loadingEnrich) return;
    const cached = slidesDetailCache.get(cleanFid);
    if (cached) {
      setExtraSlides(cached);
      return;
    }
    const existingCount = enriched?.slide_thumbs?.length ?? 0;
    const declaredCount = mergedPageCount ?? 0;
    if (declaredCount > 0 && existingCount >= declaredCount) return;

    let cancelled = false;
    atlasApi
      .getSlides(cleanFid)
      .then((res) => {
        if (cancelled) return;
        const mapped: FilePeekSlideItem[] = (res.slides ?? []).map((sl) => ({
          slide_no: sl.slide_no,
          title: sl.title,
          thumb_url: `/api/slides/${encodeURIComponent(cleanFid)}/${sl.slide_no}/thumb?v=${PEEK_THUMB_CACHE_V}`,
        }));
        if (mapped.length > 0) {
          slidesDetailCache.set(cleanFid, mapped);
          setExtraSlides(mapped);
        }
      })
      .catch(() => {
        // Non-blocking fallback; pageCount synthesis still covers all 1..N slides
      });
    return () => {
      cancelled = true;
    };
  }, [snap.open, isPptx, mergedExt, cleanFid, snap.loadingEnrich, enriched?.slide_thumbs?.length, mergedPageCount]);

  const allDocumentPages = useMemo(() => {
    if (!cleanFid || isHtmlFile) return [];
    const raw = buildFullDocumentPages({
      fileId: cleanFid,
      ext: mergedExt,
      isPptx,
      isPagedA4Doc,
      isMultiFrameNonPdf,
      pageCount: mergedPageCount,
      pdfPages: enriched?.pdf_pages,
      pageThumbs: enriched?.page_thumbs,
      slideThumbs: enriched?.slide_thumbs,
      extraSlides,
    });
    return raw.filter((item) => !hiddenDocPages[item.page_no]);
  }, [
    cleanFid,
    isHtmlFile,
    mergedExt,
    isPptx,
    isPagedA4Doc,
    isMultiFrameNonPdf,
    mergedPageCount,
    enriched?.pdf_pages,
    enriched?.page_thumbs,
    enriched?.slide_thumbs,
    extraSlides,
    hiddenDocPages,
  ]);

  const totalNavPages = useMemo(() => {
    if (isExcel && mergedSheetNames && mergedSheetNames.length > 0) {
      return mergedSheetNames.length;
    }
    if (allDocumentPages.length > 0) {
      return allDocumentPages[allDocumentPages.length - 1]?.page_no ?? allDocumentPages.length;
    }
    return mergedPageCount && mergedPageCount > 0 ? mergedPageCount : 1;
  }, [isExcel, mergedSheetNames, allDocumentPages, mergedPageCount]);

  const handleOutOfRangeDocPage = useCallback((badPageNo: number) => {
    setHiddenDocPages((prev) => {
      if (prev[badPageNo]) return prev;
      const next = { ...prev };
      const upper = Math.max(badPageNo + 16, totalNavPages);
      for (let p = badPageNo; p <= upper; p += 1) {
        next[p] = true;
      }
      return next;
    });
  }, [totalNavPages]);

  const htmlPreviewCandidates = useMemo(() => {
    if (!isHtmlFile) return [] as string[];
    const list: string[] = [];
    const pushUnique = (u: string | null | undefined) => {
      const cleaned = (u ?? "").trim();
      if (cleaned && !list.includes(cleaned)) list.push(cleaned);
    };
    if (enriched?.web_app_preview_url) pushUnique(enriched.web_app_preview_url);
    if (enriched?.html_preview_url) pushUnique(enriched.html_preview_url);
    if (enriched?.web_app_id) {
      pushUnique(`/api/apps/web/preview/${encodeURIComponent(enriched.web_app_id)}`);
    }
    if (enriched?.thumb_url) {
      pushUnique(ensureThumbCacheV7(normalizeThumbUrl(enriched.thumb_url, 640)));
    }
    if (seed?.thumbUrl) {
      pushUnique(ensureThumbCacheV7(normalizeThumbUrl(seed.thumbUrl, 640)));
    }
    if (cleanFid) {
      pushUnique(`/api/files/${encodeURIComponent(cleanFid)}/thumb?w=640&v=${PEEK_THUMB_CACHE_V}`);
    }
    return list;
  }, [
    isHtmlFile,
    enriched?.web_app_preview_url,
    enriched?.html_preview_url,
    enriched?.web_app_id,
    enriched?.thumb_url,
    seed?.thumbUrl,
    cleanFid,
  ]);

  const htmlLiveUrl = useMemo(() => {
    if (!isHtmlFile) return null;
    if (enriched?.web_app_serve_url) return enriched.web_app_serve_url;
    if (enriched?.serve_url) return enriched.serve_url;
    if (enriched?.html_serve_url) return enriched.html_serve_url;
    if (enriched?.web_app_id) {
      return `/api/apps/serve/${encodeURIComponent(enriched.web_app_id)}`;
    }
    if (cleanFid) {
      return `/api/files/${encodeURIComponent(cleanFid)}/html`;
    }
    return null;
  }, [
    isHtmlFile,
    enriched?.web_app_serve_url,
    enriched?.serve_url,
    enriched?.html_serve_url,
    enriched?.web_app_id,
    cleanFid,
  ]);

  const activeDocPageNo = useMemo(() => {
    const raw = selectedPageOverride ?? defaultMatchedPage ?? 1;
    if (totalNavPages > 0) {
      return Math.max(1, Math.min(totalNavPages, raw));
    }
    return Math.max(1, raw);
  }, [selectedPageOverride, defaultMatchedPage, totalNavPages]);

  const activeDocPageObj = useMemo(
    () => allDocumentPages.find((p) => p.page_no === activeDocPageNo) ?? null,
    [allDocumentPages, activeDocPageNo]
  );

  const stageThumbUrl = useMemo(() => {
    if (!isVisualStage) return null;
    if (isHtmlFile) {
      const cand = htmlPreviewCandidates[htmlPreviewIdx] ?? null;
      if (!cand) return null;
      return stageRetryAttempt > 0 ? appendRetryParam(cand, stageRetryAttempt) : cand;
    }
    if (activeDocPageObj) {
      const base =
        stageFallbackUsed && activeDocPageObj.fallback_thumb_url
          ? activeDocPageObj.fallback_thumb_url
          : activeDocPageObj.thumb_url;
      return stageRetryAttempt > 0 ? appendRetryParam(base, stageRetryAttempt) : base;
    }
    if (isPagedA4Doc && cleanFid) {
      const base = `/api/files/${encodeURIComponent(cleanFid)}/thumb?w=420&page=${activeDocPageNo}&v=${PEEK_THUMB_CACHE_V}`;
      return stageRetryAttempt > 0 ? appendRetryParam(base, stageRetryAttempt) : base;
    }
    if (selectedPageOverride !== null && cleanFid) {
      const base = `/api/files/${encodeURIComponent(cleanFid)}/thumb?w=420&page=${selectedPageOverride}&v=${PEEK_THUMB_CACHE_V}`;
      return stageRetryAttempt > 0 ? appendRetryParam(base, stageRetryAttempt) : base;
    }
    const baseThumb = ensureThumbCacheV7(
      normalizeThumbUrl(enriched?.thumb_url || seed?.thumbUrl, 420)
    );
    if (baseThumb) {
      return stageRetryAttempt > 0 ? appendRetryParam(baseThumb, stageRetryAttempt) : baseThumb;
    }
    if (!cleanFid && cleanMid) {
      const base = `/api/media/${encodeURIComponent(cleanMid)}/thumb?w=420&v=${PEEK_THUMB_CACHE_V}`;
      return stageRetryAttempt > 0 ? appendRetryParam(base, stageRetryAttempt) : base;
    }
    if (cleanFid) {
      const p = defaultMatchedPage ? `&page=${defaultMatchedPage}` : "";
      const base = `/api/files/${encodeURIComponent(cleanFid)}/thumb?w=420${p}&v=${PEEK_THUMB_CACHE_V}`;
      return stageRetryAttempt > 0 ? appendRetryParam(base, stageRetryAttempt) : base;
    }
    return null;
  }, [
    isVisualStage,
    isHtmlFile,
    htmlPreviewCandidates,
    htmlPreviewIdx,
    activeDocPageObj,
    stageFallbackUsed,
    isPagedA4Doc,
    activeDocPageNo,
    selectedPageOverride,
    cleanFid,
    cleanMid,
    enriched?.thumb_url,
    seed?.thumbUrl,
    defaultMatchedPage,
    stageRetryAttempt,
  ]);

  useEffect(() => {
    setStageFallbackUsed(false);
    setStageRetryAttempt(0);
  }, [activeDocPageNo]);

  useEffect(() => {
    setStageSrcFailed(false);
    setStageLoaded(Boolean(stageThumbUrl && loadedThumbUrls.has(stageThumbUrl)));
  }, [stageThumbUrl]);

  useLayoutEffect(() => {
    const img = stageImgRef.current;
    if (img && stageThumbUrl && img.complete && img.naturalWidth > 0) {
      loadedThumbUrls.add(stageThumbUrl);
      if (!stageLoaded) setStageLoaded(true);
    }
  }, [stageThumbUrl, stageLoaded]);

  const humanSummary = useMemo(
    () =>
      formatHumanSummary({
        humanSummary: enriched?.human_summary ?? seed?.humanSummary,
        oneLineAbstract: enriched?.one_line_abstract ?? seed?.oneLineAbstract,
        snippet: seed?.snippet,
        name: mergedName,
        ext: mergedExt,
        relPath: mergedRelPath,
        verificationTier: enriched?.verification_tier ?? seed?.verificationTier,
        archetype: enriched?.archetype ?? seed?.archetype,
        deliverableRole: enriched?.deliverable_role ?? seed?.deliverableRole,
      }),
    [
      enriched?.human_summary,
      enriched?.one_line_abstract,
      enriched?.verification_tier,
      enriched?.archetype,
      enriched?.deliverable_role,
      seed?.humanSummary,
      seed?.oneLineAbstract,
      seed?.snippet,
      seed?.verificationTier,
      seed?.archetype,
      seed?.deliverableRole,
      mergedName,
      mergedExt,
      mergedRelPath,
    ]
  );

  const roleBadge = useMemo(
    () =>
      resolveDeliverableRoleBadge({
        deliverableRole: enriched?.deliverable_role ?? seed?.deliverableRole,
        roleBadge: enriched?.role_badge ?? seed?.roleBadge,
        verificationTier: enriched?.verification_tier ?? seed?.verificationTier,
        archetype: enriched?.archetype ?? seed?.archetype,
        reviewState: enriched?.review_state ?? seed?.reviewState,
        adoptionState: enriched?.adoption_state ?? seed?.adoptionState,
        isCanonical: enriched?.is_canonical ?? seed?.isCanonical,
        name: mergedName,
        relPath: mergedRelPath,
        humanSummary,
      }),
    [
      enriched?.deliverable_role,
      enriched?.verification_tier,
      enriched?.archetype,
      enriched?.review_state,
      enriched?.adoption_state,
      enriched?.is_canonical,
      seed?.deliverableRole,
      seed?.verificationTier,
      seed?.archetype,
      seed?.reviewState,
      seed?.adoptionState,
      seed?.isCanonical,
      mergedName,
      mergedRelPath,
      humanSummary,
    ]
  );

  const hasVisibleVisualStage = Boolean(
    (isHtmlFile && htmlLiveMode && htmlLiveUrl) ||
      (isVisualStage && stageThumbUrl && !stageSrcFailed)
  );

  const mergedDocBody =
    enriched?.doc_markdown_body ?? seed?.docMarkdownBody ?? "";
  const mergedDocHeadings =
    enriched?.doc_headings ?? seed?.docHeadings ?? null;

  const isProseDoc = useMemo(
    () =>
      !hasVisibleVisualStage &&
      isProseDocumentTarget({
        ext: mergedExt,
        name: mergedName,
        family: resolvedFormat.family,
        previewKind: enriched?.preview_kind,
        docMarkdownBody: mergedDocBody,
      }),
    [
      hasVisibleVisualStage,
      mergedExt,
      mergedName,
      resolvedFormat.family,
      enriched?.preview_kind,
      mergedDocBody,
    ]
  );

  const proseRawBody = useMemo(() => {
    if (!isProseDoc) return "";
    if (mergedDocBody && mergedDocBody.trim().length > 0) return mergedDocBody;
    const rawPreview =
      enriched?.extracted_text_preview || seed?.extractedTextPreview || "";
    if (rawPreview.trim().length > 0) return rawPreview;
    if (enriched?.text_outline && enriched.text_outline.length > 0) {
      return enriched.text_outline.join("\n\n");
    }
    return "";
  }, [
    isProseDoc,
    mergedDocBody,
    enriched?.extracted_text_preview,
    seed?.extractedTextPreview,
    enriched?.text_outline,
  ]);

  const hasProseStage = Boolean(isProseDoc && proseRawBody.trim().length > 0);

  const codeOrSnippetLines = useMemo(() => {
    if (hasVisibleVisualStage || isProseDoc) return [];
    if (
      mergedStructuredPreview?.lines &&
      mergedStructuredPreview.lines.length > 0
    ) {
      return mergedStructuredPreview.lines.slice(0, 8);
    }
    if (enriched?.text_outline && enriched.text_outline.length > 0) {
      return enriched.text_outline.slice(0, 8);
    }
    const rawPreview = enriched?.extracted_text_preview || seed?.extractedTextPreview || "";
    if (!rawPreview) return [];
    return rawPreview
      .split(/\r?\n/)
      .map((l) => l.trimEnd())
      .filter((l) => l.trim().length > 0)
      .slice(0, 8);
  }, [
    hasVisibleVisualStage,
    isProseDoc,
    mergedStructuredPreview?.lines,
    enriched?.text_outline,
    enriched?.extracted_text_preview,
    seed?.extractedTextPreview,
  ]);

  const structuredRows = useMemo(() => {
    const rawRows = mergedStructuredPreview?.rows;
    if (!rawRows || rawRows.length === 0) return [];
    return rawRows
      .slice(0, 7)
      .map((r) => {
        if (Array.isArray(r)) {
          return { label: String(r[0] ?? ""), value: String(r[1] ?? "") };
        }
        return {
          label: String(r.label ?? r.key ?? ""),
          value: r.value === null || r.value === undefined ? "—" : String(r.value),
        };
      })
      .filter((r) => r.label || r.value);
  }, [mergedStructuredPreview?.rows]);

  const archiveTreeEntries = useMemo(() => {
    const tree = mergedStructuredPreview?.tree;
    if (!tree || tree.length === 0) return [];
    return tree.slice(0, 8);
  }, [mergedStructuredPreview?.tree]);

  const structuredBadges = useMemo(
    () => (mergedStructuredPreview?.badges ?? []).filter(Boolean).slice(0, 4),
    [mergedStructuredPreview?.badges]
  );

  const openHtmlInBrowserTab = useCallback(() => {
    if (htmlLiveUrl) {
      window.open(htmlLiveUrl, "_blank", "noopener,noreferrer");
      return;
    }
    if (mergedAbsPath) {
      void atlasApi.openAction({ target_kind: "default_app", path: mergedAbsPath });
    }
  }, [htmlLiveUrl, mergedAbsPath]);

  const openInternalAt = useCallback(
    (page?: number | null, line?: number | null) => {
      if (isHtmlFile) {
        openHtmlInBrowserTab();
        return;
      }
      dispatchOpenPaginatedPreview({
        fileId: cleanFid || null,
        name: mergedName,
        relPath: mergedRelPath || null,
        absPath: mergedAbsPath || null,
        ext: mergedExt || null,
        projectId: mergedProjectId,
        projectName: mergedProjectName,
        initialPage: page ?? activeDocPageNo,
        initialLine: line ?? null,
        totalPages:
          mergedSheetNames && mergedSheetNames.length > 0
            ? mergedSheetNames.length
            : Math.max(mergedPageCount ?? 0, allDocumentPages.length) || null,
        sheetNames: mergedSheetNames,
        activeQuery: seed?.activeQuery ?? null,
        formatFamily: resolvedFormat.family,
        previewKind: isProseDoc ? "prose_doc" : enriched?.preview_kind ?? null,
        codeLines: codeOrSnippetLines.length > 0 ? codeOrSnippetLines : null,
        docMarkdownBody: proseRawBody || null,
        docHeadings: mergedDocHeadings,
      });
    },
    [
      isHtmlFile,
      openHtmlInBrowserTab,
      cleanFid,
      mergedName,
      mergedRelPath,
      mergedAbsPath,
      mergedExt,
      mergedProjectId,
      mergedProjectName,
      activeDocPageNo,
      mergedSheetNames,
      mergedPageCount,
      allDocumentPages.length,
      seed?.activeQuery,
      resolvedFormat.family,
      isProseDoc,
      enriched?.preview_kind,
      codeOrSnippetLines,
      proseRawBody,
      mergedDocHeadings,
    ]
  );

  const openExternalAt = useCallback(
    (page?: number | null, line?: number | null, unitLabel?: string) => {
      void triggerExternalOpenAtPage({
        absPath: mergedAbsPath,
        relPath: mergedRelPath,
        fileId: cleanFid,
        page,
        line,
        unitLabel,
      });
    },
    [mergedAbsPath, mergedRelPath, cleanFid]
  );

  // Keyboard navigation: Escape dismisses; Left/Right/PageUp/PageDown/Home/End flips ALL 1..N pages!
  useEffect(() => {
    if (!snap.open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        dismissUniversalPeekImmediate();
        return;
      }
      if (!isPaginatedDoc || totalNavPages <= 1) return;
      const t = e.target as HTMLElement | null;
      if (
        t instanceof HTMLInputElement ||
        t instanceof HTMLTextAreaElement ||
        t instanceof HTMLSelectElement ||
        Boolean(t?.isContentEditable)
      ) {
        return;
      }
      if (e.key === "ArrowRight" || e.key === "PageDown") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedPageOverride((prev) => {
          const cur = prev ?? defaultMatchedPage ?? 1;
          return Math.min(totalNavPages, cur + 1);
        });
      } else if (e.key === "ArrowLeft" || e.key === "PageUp") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedPageOverride((prev) => {
          const cur = prev ?? defaultMatchedPage ?? 1;
          return Math.max(1, cur - 1);
        });
      } else if (e.key === "Home") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedPageOverride(1);
      } else if (e.key === "End") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedPageOverride(totalNavPages);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [snap.open, isPaginatedDoc, totalNavPages, defaultMatchedPage]);

  // Non-passive native wheel listener on EVERY multi-page document stage (PPTX, PDF, DOCX, Excel, multi-frame!)
  useEffect(() => {
    const el = stageBoxRef.current;
    if (!snap.open || !el || !isPaginatedDoc || totalNavPages <= 1 || htmlLiveMode) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const cur = activeDocPageNo;
      const next = Math.max(1, Math.min(totalNavPages, cur + (e.deltaY > 0 ? 1 : -1)));
      if (next !== cur) setSelectedPageOverride(next);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [snap.open, isPaginatedDoc, totalNavPages, activeDocPageNo, htmlLiveMode, stageThumbUrl, stageSrcFailed]);

  if (!snap.open || !seed || !snap.anchor || typeof document === "undefined") {
    return null;
  }

  const cardW = 384;
  const hasSidePageRailRaw =
    Boolean(cleanFid) &&
    !isHtmlFile &&
    (allDocumentPages.length > 1 || (isPagedA4Doc && allDocumentPages.length > 0));
  const railGap = 10;
  const railW = isPptx ? 196 : 184;
  const margin = 12;
  const gap = 16;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const anchor = snap.anchor;

  const fullAssemblyW = cardW + railGap + railW;
  const spaceRight = vw - anchor.right - margin;
  const spaceLeft = anchor.left - margin;

  // Strict Zero-Button-Overlap Docking:
  // 1) Try full assembly (card + side rail) strictly outside [anchor.left, anchor.right]
  // 2) Else try cardW alone strictly outside [anchor.left, anchor.right] (in-card scrollable horizontal filmstrip activates automatically!)
  // 3) Only for wide full-row anchors where neither side fits, dock ABOVE or BELOW the row
  let hasSidePageRail = hasSidePageRailRaw && vw >= 624;
  let totalAssemblyW = hasSidePageRail ? fullAssemblyW : cardW;
  let placedSide: "left" | "right" = "right";
  let verticalDock: "above" | "below" | null = null;
  let left = margin;

  const tryHorizontalDock = (w: number): { side: "left" | "right"; x: number } | null => {
    if (seed.preferSide === "left") {
      if (spaceLeft >= w + gap) return { side: "left", x: anchor.left - gap - w };
      if (spaceRight >= w + gap) return { side: "right", x: anchor.right + gap };
      return null;
    }
    if (spaceRight >= w + gap) return { side: "right", x: anchor.right + gap };
    if (spaceLeft >= w + gap) return { side: "left", x: anchor.left - gap - w };
    return null;
  };

  let horiz = tryHorizontalDock(totalAssemblyW);
  if (!horiz && hasSidePageRail) {
    const cardOnlyHoriz = tryHorizontalDock(cardW);
    if (cardOnlyHoriz) {
      hasSidePageRail = false;
      totalAssemblyW = cardW;
      horiz = cardOnlyHoriz;
    }
  }

  const maxAllowedH = Math.max(260, vh - margin * 2);
  const effectiveAssemblyH = hasSidePageRail
    ? Math.max(cardHeight, Math.min(480, maxAllowedH))
    : cardHeight;

  let top: number;
  if (horiz) {
    placedSide = horiz.side;
    left = Math.max(margin, Math.min(vw - totalAssemblyW - margin, horiz.x));
    const desiredTop = anchor.top - 24;
    top = Math.max(
      margin,
      Math.min(Math.max(margin, vh - effectiveAssemblyH - margin), desiredTop)
    );
  } else {
    // Wide row fallback: dock strictly BELOW or ABOVE the hovered row, keeping right-side action buttons 100% uncovered!
    const spaceBelow = vh - anchor.bottom - margin;
    const spaceAbove = anchor.top - margin;
    verticalDock =
      spaceBelow >= Math.min(effectiveAssemblyH, 300) || spaceBelow >= spaceAbove
        ? "below"
        : "above";
    top =
      verticalDock === "below"
        ? Math.min(
            Math.max(margin, vh - Math.min(effectiveAssemblyH, 360) - margin),
            anchor.bottom + 10
          )
        : Math.max(margin, anchor.top - effectiveAssemblyH - 10);
    // Keep card shifted leftward clear of the row's right-end action cluster (~210px)
    const maxSafeLeft = Math.max(margin, anchor.right - 210 - totalAssemblyW);
    const preferredRowLeft = Math.min(maxSafeLeft, Math.max(margin, anchor.left + 64));
    left = Math.max(margin, Math.min(vw - totalAssemblyW - margin, preferredRowLeft));
    placedSide = "right";
  }

  const isDark =
    theme === "dark" || document.documentElement.classList.contains("dark");

  return createPortal(
    <div
      data-universal-file-peek="true"
      onMouseEnter={() => {
        pointerInsidePeekCard = true;
        if (dismissGraceTimer !== null) {
          window.clearTimeout(dismissGraceTimer);
          dismissGraceTimer = null;
        }
      }}
      onMouseLeave={() => {
        pointerInsidePeekCard = false;
        scheduleDismissUniversalPeek(85);
      }}
      style={{
        left: `${Math.round(left)}px`,
        top: `${Math.round(top)}px`,
      }}
      className={`fixed z-[95] flex items-start gap-2.5 ${
        placedSide === "left" ? "flex-row-reverse" : "flex-row"
      }`}
    >
      {/* Hover Bridge Corridor strictly smaller than gap (14px < 16px, or 10px vertical) — ZERO button overlap! */}
      <div
        aria-hidden="true"
        className="pointer-events-auto absolute"
        style={
          verticalDock === "below"
            ? { left: 0, right: 0, top: "-10px", height: "10px" }
            : verticalDock === "above"
              ? { left: 0, right: 0, bottom: "-10px", height: "10px" }
              : placedSide === "right"
                ? { top: 0, bottom: 0, left: "-14px", width: "14px" }
                : { top: 0, bottom: 0, right: "-14px", width: "14px" }
        }
      />

      <div
        ref={cardRef}
        data-ctrl-wheel-scroll="true"
        style={{
          width: `${cardW}px`,
          maxHeight: `${maxAllowedH}px`,
          transform: "none",
          backgroundColor: isDark ? "#0D131D" : "#FFFFFF",
          boxShadow: isDark
            ? "0 24px 60px -12px rgba(2, 6, 23, 0.85), 0 0 0 1px rgba(148, 163, 184, 0.22)"
            : "0 24px 56px -12px rgba(15, 23, 42, 0.26), 0 0 0 1px rgba(15, 23, 42, 0.11)",
        }}
        className="atlas-thin-scroll rounded-[14px] overflow-y-auto p-3 space-y-2 select-text transition-opacity duration-100"
      >
      {/* Top Title + Bespoke Vector Format Icon (Cowan K<=4 VWM Budget & Single-Channel Badge Restraint) */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-start gap-2 min-w-0 flex-1">
          <FileTypeGlyph
            name={mergedName}
            ext={mergedExt}
            relPath={mergedRelPath}
            family={resolvedFormat.family}
            size={20}
            className="mt-0.5"
          />
          <div className="min-w-0 flex-1">
            <div className="text-xs font-semibold text-[var(--atlas-ink)] break-all leading-snug line-clamp-2">
              {mergedName}
            </div>
            <div className="mt-0.5 flex items-center gap-1.5 text-[10.5px] truncate">
              <span
                style={{ color: resolvedFormat.accentColor }}
                className="font-mono font-semibold shrink-0"
              >
                {resolvedFormat.shortTag}
              </span>
              {mergedProjectName ? (
                <span className="text-[var(--atlas-accent)] font-medium truncate">
                  · {mergedProjectName}
                </span>
              ) : (
                <span className="text-[var(--atlas-ink-muted)] truncate">
                  · {resolvedFormat.labelZh}
                </span>
              )}
            </div>
          </div>
        </div>
        {(roleBadge.tone === "submitted_final" ||
          roleBadge.tone === "ai_trash" ||
          roleBadge.tone === "env_dep") && (
          <span
            className={`px-2 py-0.5 rounded-full text-[10px] whitespace-nowrap shrink-0 ${roleBadge.className}`}
          >
            {roleBadge.label}
          </span>
        )}
      </div>

      {/* STAGE A: High-Clarity Visual & Real Web HTML Preview Stage */}
      {hasVisibleVisualStage && (
        <div className="space-y-1.5">
          {isHtmlFile && htmlLiveMode && htmlLiveUrl ? (
            <div
              data-peek-html-live="true"
              className="relative w-full rounded-[10px] overflow-hidden border border-[var(--atlas-accent)] bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] shadow-2xs"
            >
              <iframe
                title={mergedName || "网页交互预览"}
                src={htmlLiveUrl}
                sandbox="allow-scripts allow-same-origin allow-downloads allow-popups"
                className="block w-full aspect-[16/10] bg-white border-0"
              />
              <div className="absolute top-1.5 right-1.5 flex items-center gap-1">
                <button
                  type="button"
                  aria-label="返回网页截图"
                  title="返回网页截图"
                  onClick={(e) => {
                    e.stopPropagation();
                    setHtmlLiveMode(false);
                  }}
                  className="w-6 h-6 rounded-md bg-slate-950/88 text-slate-100 border border-white/15 hover:border-[var(--atlas-accent)] hover:text-teal-300 flex items-center justify-center shadow-sm transition-colors"
                >
                  <ImageIcon className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  aria-label="在新标签页打开"
                  title="在新标签页打开"
                  onClick={(e) => {
                    e.stopPropagation();
                    openHtmlInBrowserTab();
                  }}
                  className="w-6 h-6 rounded-md bg-slate-950/88 text-teal-200 border border-teal-400/40 hover:bg-teal-400 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ) : stageThumbUrl ? (
          <div
            ref={stageBoxRef}
            data-ctrl-wheel-pageturn={
              isPaginatedDoc && totalNavPages > 1 ? "true" : undefined
            }
            data-peek-html-stage={isHtmlFile ? "true" : undefined}
            onClick={(e) => {
              e.stopPropagation();
              if (isHtmlFile) {
                openHtmlInBrowserTab();
                return;
              }
              if (e.ctrlKey || e.metaKey) {
                openExternalAt(isPaginatedDoc ? activeDocPageNo : undefined);
                return;
              }
              if (e.shiftKey) {
                void resolveTargetAbsPath(mergedAbsPath, cleanFid, cleanMid).then((p) => {
                  if (p) {
                    void atlasApi.openAction({ target_kind: "explorer_select", path: p }).then((r) => {
                      if (r.ok) dispatchCopyPathToast(p, "✓ 已在资源管理器定位");
                    });
                  }
                });
                return;
              }
              if ((isPaginatedDoc || isVisualStage) && (cleanFid || mergedRelPath || mergedAbsPath)) {
                openInternalAt(isPaginatedDoc ? activeDocPageNo : 1);
                return;
              }
              dispatchAtlasFolderJump({
                fileId: cleanFid || null,
                mediaId: cleanMid || null,
                relPath: mergedRelPath || null,
                absPath: mergedAbsPath || null,
                fileName: mergedName || null,
                projectId: mergedProjectId,
              });
            }}
            onContextMenu={(e) => {
              e.preventDefault();
              e.stopPropagation();
              void resolveTargetAbsPath(mergedAbsPath, cleanFid, cleanMid).then((p) => {
                if (p) {
                  void atlasApi.openAction({ target_kind: "explorer_select", path: p }).then((r) => {
                    if (r.ok) dispatchCopyPathToast(p, "✓ 已在资源管理器定位");
                  });
                }
              });
            }}
            className={`group/peekstage relative mx-auto rounded-[10px] overflow-hidden overscroll-contain bg-white [.dark_&]:bg-[var(--atlas-surface-elevated)] flex items-center justify-center border border-[var(--atlas-border-strong)] hover:border-[var(--atlas-accent)] cursor-pointer transition-colors shadow-2xs ${
              isHtmlFile ? "w-full" : "w-fit max-w-full"
            } ${
              !stageLoaded ? "min-w-[240px] min-h-[120px]" : "min-w-[216px]"
            }`}
          >
            {!stageLoaded && (
              <div className="absolute inset-0 bg-[var(--atlas-surface-elevated)] animate-pulse flex items-center justify-center text-[11px] text-[var(--atlas-ink-muted)]">
                {isHtmlFile ? "网页预览加载中…" : "预览加载中…"}
              </div>
            )}
            <img
              ref={stageImgRef}
              src={stageThumbUrl}
              alt={mergedName}
              decoding="async"
              onLoad={() => {
                loadedThumbUrls.add(stageThumbUrl);
                setStageLoaded(true);
              }}
              onError={() => {
                if (isHtmlFile && htmlPreviewIdx + 1 < htmlPreviewCandidates.length) {
                  setHtmlPreviewIdx((idx) => idx + 1);
                  setStageRetryAttempt(0);
                  setStageLoaded(false);
                  return;
                }
                if (
                  activeDocPageObj?.fallback_thumb_url &&
                  !stageFallbackUsed &&
                  activeDocPageObj.fallback_thumb_url !== stageThumbUrl
                ) {
                  setStageFallbackUsed(true);
                  setStageLoaded(false);
                  return;
                }
                if (stageRetryAttempt < 1) {
                  window.setTimeout(() => {
                    setStageRetryAttempt(1);
                    setStageLoaded(false);
                  }, 320);
                } else {
                  setStageSrcFailed(true);
                }
              }}
              className={`block bg-white transition-opacity duration-100 ${
                isHtmlFile
                  ? "w-full h-auto max-h-[308px] object-contain"
                  : "w-auto h-auto max-w-[356px] max-h-[308px]"
              } ${stageLoaded ? "opacity-100" : "opacity-0"}`}
            />

            {/* Stage Overlay Context Pill + Quick Controls */}
            <div className="pointer-events-none absolute left-2 bottom-2 right-2 flex items-center justify-between gap-1.5">
              <div className="pointer-events-auto inline-flex items-center gap-0.5 rounded-md bg-slate-950/84 text-slate-100 border border-white/12 backdrop-blur-xs px-1.5 py-0.5 text-[10px] font-mono font-medium whitespace-nowrap shrink-0">
                {isPaginatedDoc && totalNavPages > 1 && (
                  <button
                    type="button"
                    aria-label="上一页"
                    title="上一页"
                    disabled={activeDocPageNo <= 1}
                    onClick={(e) => {
                      e.stopPropagation();
                      setSelectedPageOverride(Math.max(1, activeDocPageNo - 1));
                    }}
                    className="p-0.5 rounded hover:text-teal-300 disabled:opacity-35 transition-colors"
                  >
                    <ChevronLeft className="w-3 h-3" />
                  </button>
                )}
                <span className="px-0.5 tabular-nums">
                  {isHtmlFile
                    ? "HTML 网页"
                    : isPdf
                      ? matchedPageSet.has(activeDocPageNo)
                        ? `PDF · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages} · 命中`
                        : `PDF · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages}`
                      : isPagedOfficeDoc
                        ? (() => {
                            const docTag =
                              mergedExt === ".docx"
                                ? "DOCX"
                                : mergedExt === ".rtf"
                                  ? "RTF"
                                  : mergedExt === ".odt"
                                    ? "ODT"
                                    : "DOC";
                            return matchedPageSet.has(activeDocPageNo)
                              ? `${docTag} · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages} · 命中`
                              : `${docTag} · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages}`;
                          })()
                        : isExcel && mergedSheetNames && mergedSheetNames[activeDocPageNo - 1]
                          ? `表 ${activeDocPageNo}/${totalNavPages}: ${mergedSheetNames[activeDocPageNo - 1]}`
                          : isPptx
                            ? `PPT · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages}`
                            : isPaginatedDoc
                              ? `${resolvedFormat.shortTag} · ${formatPageCode(activeDocPageNo, totalNavPages)} / ${totalNavPages}`
                              : resolvedFormat.shortTag}
                </span>
                {isPaginatedDoc && totalNavPages > 1 && (
                  <button
                    type="button"
                    aria-label="下一页"
                    title="下一页"
                    disabled={activeDocPageNo >= totalNavPages}
                    onClick={(e) => {
                      e.stopPropagation();
                      setSelectedPageOverride(Math.min(totalNavPages, activeDocPageNo + 1));
                    }}
                    className="p-0.5 rounded hover:text-teal-300 disabled:opacity-35 transition-colors"
                  >
                    <ChevronRight className="w-3 h-3" />
                  </button>
                )}
              </div>

              <div className="pointer-events-auto inline-flex items-center gap-1 opacity-0 group-hover/peekstage:opacity-100 focus-within:opacity-100 transition-opacity">
                {isHtmlFile && htmlLiveUrl && (
                  <button
                    type="button"
                    aria-label="实时交互预览"
                    title="在当前卡片中实时交互预览"
                    onClick={(e) => {
                      e.stopPropagation();
                      setHtmlLiveMode(true);
                    }}
                    className="w-6 h-6 rounded-md bg-slate-950/90 text-teal-200 border border-teal-400/45 hover:bg-teal-400 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                  >
                    <Play className="w-3 h-3" />
                  </button>
                )}
                {isHtmlFile && (
                  <button
                    type="button"
                    aria-label="在新标签页打开"
                    title="在浏览器新标签页打开"
                    onClick={(e) => {
                      e.stopPropagation();
                      openHtmlInBrowserTab();
                    }}
                    className="w-6 h-6 rounded-md bg-slate-950/90 text-amber-200 border border-amber-400/45 hover:bg-amber-400 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                  >
                    <ExternalLink className="w-3 h-3" />
                  </button>
                )}
                {!isPaginatedDoc && !isHtmlFile && (cleanFid || mergedRelPath || mergedAbsPath) && (
                  <button
                    type="button"
                    aria-label="查看大图"
                    title="查看大图"
                    onClick={(e) => {
                      e.stopPropagation();
                      openInternalAt(1);
                    }}
                    className="w-6 h-6 rounded-md bg-slate-950/90 text-amber-200 border border-amber-400/45 hover:bg-amber-400 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                  >
                    <ZoomIn className="w-3 h-3" />
                  </button>
                )}
                {isPaginatedDoc && (
                  <button
                    type="button"
                    aria-label={`外部打开第 ${activeDocPageNo} 页`}
                    title={`外部打开第 ${activeDocPageNo} 页`}
                    onClick={(e) => {
                      e.stopPropagation();
                      openExternalAt(activeDocPageNo);
                    }}
                    className="w-6 h-6 rounded-md bg-slate-950/90 text-amber-200 border border-amber-400/45 hover:bg-amber-400 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                  >
                    <ArrowUpRight className="w-3 h-3" />
                  </button>
                )}
                <button
                  type="button"
                  aria-label="在面板文件夹中打开"
                  title="在面板文件夹中打开"
                  onClick={(e) => {
                    e.stopPropagation();
                    dispatchAtlasFolderJump({
                      fileId: cleanFid || null,
                      mediaId: cleanMid || null,
                      relPath: mergedRelPath || null,
                      absPath: mergedAbsPath || null,
                      fileName: mergedName || null,
                      projectId: mergedProjectId,
                    });
                  }}
                  className="w-6 h-6 rounded-md bg-slate-950/88 text-teal-200 border border-teal-400/40 hover:bg-teal-500 hover:text-slate-950 flex items-center justify-center shadow-sm transition-colors"
                >
                  <FolderTree className="w-3 h-3" />
                </button>
              </div>
            </div>
          </div>
          ) : null}

          {/* Excel Multi-Sheet Interactive Strip (`Sheet 1..K`: hover previews, click opens internal sheet, ↗ opens external!) */}
          {isExcel && mergedSheetNames && mergedSheetNames.length > 1 && (
            <div className="flex items-center gap-1 overflow-x-auto atlas-thin-scroll pb-0.5">
              {mergedSheetNames.map((sName, idx) => {
                const sNo = idx + 1;
                const active = activeDocPageNo === sNo;
                return (
                  <div
                    key={`${sName}-${sNo}`}
                    onMouseEnter={() => setSelectedPageOverride(sNo)}
                    className={`group/sh inline-flex items-center rounded-[6px] border text-[10.5px] shrink-0 transition-colors ${
                      active
                        ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                        : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        if (e.ctrlKey || e.metaKey) {
                          openExternalAt(sNo, null, `工作表 ${sName}`);
                          return;
                        }
                        openInternalAt(sNo);
                      }}
                      className="px-2 py-0.5 inline-flex items-center gap-1"
                    >
                      <span className="font-mono text-[9.5px] opacity-75">#{sNo}</span>
                      <span className="max-w-[96px] truncate">{sName}</span>
                    </button>
                    <button
                      type="button"
                      title={`外部 Excel 打开 ${sName}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        openExternalAt(sNo, null, `工作表 ${sName}`);
                      }}
                      className="pr-1.5 pl-0.5 py-0.5 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-accent)]"
                    >
                      <ArrowUpRight className="w-2.5 h-2.5" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}

          {/* Unlimited Scrollable Horizontal Filmstrip (Automatic when side rail doesn't fit — ALL 1..N pages!) */}
          {!hasSidePageRail && allDocumentPages.length > 1 && (
            <InlineHorizontalPageFilmstrip
              fileId={cleanFid}
              pages={allDocumentPages}
              totalPageCount={totalNavPages}
              isSlideAspect={isPptx}
              activePageNo={activeDocPageNo}
              matchedPageSet={matchedPageSet}
              onSelectPage={(pNo) => setSelectedPageOverride(pNo)}
              onOpenInternalPage={(pNo) => openInternalAt(pNo)}
              onOpenExternalPage={(pNo) =>
                openExternalAt(pNo, null, isPptx ? `Slide #${pNo}` : `第 ${pNo} 页`)
              }
              onOutOfRangeError={handleOutOfRangeDocPage}
            />
          )}

          {/* Optional Compact Structured Badges alongside Visual Stage */}
          {structuredBadges.length > 0 && (
            <div className="flex flex-wrap items-center gap-1">
              {structuredBadges.map((b, idx) => (
                <span
                  key={idx}
                  className="px-1.5 py-0.5 rounded text-[9.5px] font-mono bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]"
                >
                  {b}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {/* HTML Fallback Action Bar when screenshot unavailable and prose/info stage renders */}
      {isHtmlFile && !hasVisibleVisualStage && (htmlLiveUrl || mergedAbsPath) && (
        <div className="rounded-[9px] border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)]/75 px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]">
          <span className="inline-flex items-center gap-1.5 text-[var(--atlas-ink-secondary)] truncate">
            <Globe className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
            <span className="truncate">HTML 网页文件</span>
          </span>
          <div className="inline-flex items-center gap-1 shrink-0">
            {htmlLiveUrl && (
              <IconActionBtn
                size="xs"
                tone="accent"
                icon={<Play className="w-3 h-3" />}
                label="实时交互预览"
                onClick={(e) => {
                  e.stopPropagation();
                  setHtmlLiveMode(true);
                }}
              />
            )}
            <IconActionBtn
              size="xs"
              icon={<ExternalLink className="w-3 h-3" />}
              label="在新标签页打开"
              onClick={(e) => {
                e.stopPropagation();
                openHtmlInBrowserTab();
              }}
            />
          </div>
        </div>
      )}

      {/* STAGE A2: Formatted Academic Paper Document Reader Stage (.md / .rst / .tex / .html / prose .txt / README*) */}
      {!hasVisibleVisualStage && hasProseStage && (
        <FormattedPaperPeekStage
          rawBody={proseRawBody}
          headings={mergedDocHeadings}
          ext={mergedExt}
          activeQuery={seed.activeQuery}
          onOpenFullReader={(line) => openInternalAt(1, line ?? null)}
          onOpenExternalLine={(line) => openExternalAt(null, line ?? 1)}
          onJumpToFolder={() =>
            dispatchAtlasFolderJump({
              fileId: cleanFid || null,
              mediaId: cleanMid || null,
              relPath: mergedRelPath || null,
              absPath: mergedAbsPath || null,
              fileName: mergedName || null,
              projectId: mergedProjectId,
            })
          }
        />
      )}

      {/* STAGE B: Line-Numbered Syntax / Code / Config Stage (Strictly for Real Code & Configs!) */}
      {!hasVisibleVisualStage && !hasProseStage && codeOrSnippetLines.length > 0 && (
        <div
          onClick={(e) => {
            e.stopPropagation();
            if (e.ctrlKey || e.metaKey) {
              const firstLine = matchLocations.find((m) => m.line && m.line > 0)?.line ?? 1;
              openExternalAt(null, firstLine);
              return;
            }
            const firstLine = matchLocations.find((m) => m.line && m.line > 0)?.line ?? null;
            openInternalAt(1, firstLine);
          }}
          className="group/peekcode relative rounded-[9px] bg-slate-950/94 text-slate-200 border border-slate-800/80 hover:border-[var(--atlas-accent)] px-2.5 py-2 font-mono text-[10.5px] leading-relaxed space-y-0.5 max-h-[146px] overflow-hidden cursor-pointer transition-colors"
        >
          {codeOrSnippetLines.map((line, idx) => (
            <div key={idx} className="flex items-start gap-2 truncate">
              <span className="w-5 text-right text-slate-500 select-none shrink-0 tabular-nums">
                {idx + 1}
              </span>
              <span className="truncate flex-1">
                {highlightTextWithQuery(line, seed.activeQuery)}
              </span>
            </div>
          ))}
          <button
            type="button"
            title="在面板文件夹中打开"
            onClick={(e) => {
              e.stopPropagation();
              dispatchAtlasFolderJump({
                fileId: cleanFid || null,
                mediaId: cleanMid || null,
                relPath: mergedRelPath || null,
                absPath: mergedAbsPath || null,
                fileName: mergedName || null,
                projectId: mergedProjectId,
              });
            }}
            className="absolute right-2 bottom-1.5 inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9.5px] font-sans font-medium bg-slate-950/90 text-teal-200 border border-teal-400/35 opacity-0 group-hover/peekcode:opacity-100 hover:bg-teal-500 hover:text-slate-950 transition-all"
          >
            <FolderTree className="w-2.5 h-2.5" />
            <span>文件夹定位</span>
          </button>
        </div>
      )}

      {/* STAGE C: Structured Key-Value Spec Table Stage (Tensor / Crystal / AZtec / CAD / SQLite / Binary) */}
      {!hasVisibleVisualStage &&
        !hasProseStage &&
        codeOrSnippetLines.length === 0 &&
        structuredRows.length > 0 && (
          <div className="rounded-[10px] border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)]/65 px-2.5 py-2 space-y-1.5">
            {(mergedStructuredPreview?.title || structuredBadges.length > 0) && (
              <div className="flex flex-wrap items-center justify-between gap-1">
                {mergedStructuredPreview?.title && (
                  <span className="text-[10.5px] font-semibold text-[var(--atlas-ink)]">
                    {mergedStructuredPreview.title}
                  </span>
                )}
                {structuredBadges.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1">
                    {structuredBadges.map((b, i) => (
                      <span
                        key={i}
                        className="px-1.5 py-0.2 rounded font-mono text-[9.5px] bg-[var(--atlas-surface)] border border-[var(--atlas-border)] text-[var(--atlas-accent)]"
                      >
                        {b}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}
            <div className="divide-y divide-[var(--atlas-border)]/70 text-[11px]">
              {structuredRows.map((row, idx) => (
                <div key={idx} className="py-1 flex items-start justify-between gap-2">
                  <span className="text-[var(--atlas-ink-muted)] shrink-0">
                    {row.label}
                  </span>
                  <span className="font-mono text-[10.5px] text-[var(--atlas-ink)] text-right break-all line-clamp-2">
                    {highlightTextWithQuery(row.value, seed.activeQuery)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

      {/* STAGE D: Archive Directory Tree Stage (.zip / .7z / .rar / .tar.gz / .jar / .whl) */}
      {!hasVisibleVisualStage &&
        !hasProseStage &&
        codeOrSnippetLines.length === 0 &&
        archiveTreeEntries.length > 0 && (
          <div className="rounded-[10px] bg-slate-950/92 text-slate-200 border border-slate-800/80 px-2.5 py-2 space-y-1 font-mono text-[10.5px]">
            <div className="flex items-center justify-between text-[10px] font-sans text-amber-300 font-medium pb-0.5 border-b border-slate-800">
              <span>
                {mergedStructuredPreview?.title || "归档目录结构"}
              </span>
              {mergedStructuredPreview?.entry_count ? (
                <span className="font-mono">
                  共 {formatNumber(mergedStructuredPreview.entry_count)} 项
                </span>
              ) : null}
            </div>
            {archiveTreeEntries.map((entry, idx) => {
              const isDir = entry.endsWith("/");
              return (
                <div key={idx} className="flex items-center gap-1.5 truncate">
                  {isDir ? (
                    <Folder className="w-3 h-3 text-amber-400 shrink-0" />
                  ) : (
                    <FileTypeGlyph name={entry} size={13} />
                  )}
                  <span className="truncate">{entry}</span>
                </div>
              );
            })}
          </div>
        )}

      {/* STAGE E: Guaranteed Universal File-Spec Fallback Stage (0% Blank Guarantee across all 347+ extensions!) */}
      {!hasVisibleVisualStage &&
        !hasProseStage &&
        codeOrSnippetLines.length === 0 &&
        structuredRows.length === 0 &&
        archiveTreeEntries.length === 0 && (
          <div
            onClick={(e) => {
              e.stopPropagation();
              dispatchAtlasFolderJump({
                fileId: cleanFid || null,
                mediaId: cleanMid || null,
                relPath: mergedRelPath || null,
                absPath: mergedAbsPath || null,
                fileName: mergedName || null,
                projectId: mergedProjectId,
              });
            }}
            className="rounded-[10px] border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)]/65 hover:border-[var(--atlas-accent)] px-3 py-2.5 flex items-center gap-3 cursor-pointer transition-colors"
          >
            <FileTypeGlyph
              name={mergedName}
              ext={mergedExt}
              relPath={mergedRelPath}
              family={resolvedFormat.family}
              size={30}
            />
            <div className="min-w-0 flex-1 space-y-0.5 text-[11px]">
              <div className="font-semibold text-[var(--atlas-ink)] flex items-center gap-1.5">
                <span>{resolvedFormat.labelZh}</span>
                {snap.loadingEnrich && (
                  <span className="text-[10px] font-normal text-[var(--atlas-accent)] animate-pulse">
                    读取详情…
                  </span>
                )}
              </div>
              <div className="font-mono text-[10px] text-[var(--atlas-ink-muted)] truncate">
                {[
                  mergedExt || resolvedFormat.shortTag,
                  mergedSize !== null ? formatBytes(mergedSize) : null,
                  mergedMtime ? formatRelativeTime(mergedMtime) : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
            </div>
          </div>
        )}

      {/* 2. Prominent Vernacular Chinese "人话一句话总结" (13.5px high-contrast) */}
      <div className="rounded-[10px] bg-[var(--atlas-surface-elevated)]/85 border border-[var(--atlas-border)] px-3 py-2">
        <div className="text-[13.5px] leading-[1.48] font-medium text-[var(--atlas-ink)]">
          {highlightTextWithQuery(humanSummary, seed.activeQuery)}
        </div>
      </div>

      {/* 3. In-Target Search Match Locations (when active query or match_locations exist) */}
      {matchLocations.length > 0 && (
        <div className="rounded-[10px] border border-[var(--atlas-accent)]/35 bg-[var(--atlas-accent-soft)]/25 px-2.5 py-2 space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-[10.5px] font-semibold text-[var(--atlas-accent)]">
            <span className="inline-flex items-center gap-1">
              <MapPin className="w-3 h-3" />
              命中位置 ({matchLocations.length})
            </span>
          </div>
          <div className="space-y-1.5">
            {matchLocations.map((loc, idx) => {
              const targetPage = loc.page ?? loc.slide_no ?? null;
              const targetLine = loc.line ?? null;
              const excerpt = cleanPreviewText(loc.excerpt || loc.snippet || "");
              const isPageActive =
                targetPage !== null &&
                (selectedPageOverride ?? defaultMatchedPage) === targetPage;
              return (
                <div
                  key={`${loc.label}-${idx}`}
                  onMouseEnter={() => {
                    if (isPaginatedDoc && targetPage && targetPage > 0) {
                      setSelectedPageOverride(targetPage);
                    }
                  }}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (e.ctrlKey || e.metaKey) {
                      openExternalAt(targetPage, targetLine, loc.label);
                      return;
                    }
                    openInternalAt(targetPage, targetLine);
                  }}
                  title="点击内部跳转预览 · 右侧按钮或 Ctrl+点击外部打开此位置"
                  className={`group/mloc rounded-[7px] px-2 py-1.5 border text-[11px] cursor-pointer transition-colors ${
                    isPageActive
                      ? "border-[var(--atlas-accent)] bg-[var(--atlas-surface)]"
                      : "border-[var(--atlas-border)] bg-[var(--atlas-surface)]/80 hover:border-[var(--atlas-accent)]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex items-center gap-1.5 min-w-0 flex-1">
                      <span className="px-1.5 py-0.5 rounded font-mono text-[10px] font-semibold bg-amber-500/18 text-amber-800 [.dark_&]:text-amber-300 border border-amber-500/35 shrink-0">
                        [{loc.label}]
                      </span>
                      {excerpt ? (
                        <span className="text-[var(--atlas-ink-secondary)] line-clamp-2 leading-snug">
                          {highlightTextWithQuery(
                            excerpt,
                            seed.activeQuery,
                            loc.matched_terms
                          )}
                        </span>
                      ) : (
                        <span className="text-[var(--atlas-ink-muted)]">
                          命中此位置
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      aria-label={`外部打开 ${loc.label}`}
                      title={`外部程序直接跳转到 ${loc.label}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        openExternalAt(targetPage, targetLine, loc.label);
                      }}
                      className="w-5 h-5 rounded flex items-center justify-center text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)] shrink-0"
                    >
                      <ArrowUpRight className="w-3 h-3" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 4. Compact Metadata Footer + Structure Trigger + Copy Path */}
      <div className="pt-1.5 border-t border-[var(--atlas-border)] space-y-1.5">
        {mergedRelPath && (
          <div
            className="font-mono text-[10px] text-[var(--atlas-ink-muted)] truncate"
            title={mergedAbsPath || mergedRelPath}
          >
            {mergedRelPath}
          </div>
        )}
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-[10.5px] tabular-nums text-[var(--atlas-ink-muted)]">
            {mergedSize !== null && mergedSize !== undefined && (
              <span>{formatBytes(mergedSize)}</span>
            )}
            {mergedMtime && <span>{formatRelativeTime(mergedMtime)}</span>}
            {mergedLineCount && mergedLineCount > 0 ? (
              <span>{formatNumber(mergedLineCount)} 行</span>
            ) : mergedSheetNames && mergedSheetNames.length > 0 ? (
              <span>{mergedSheetNames.length} 张表</span>
            ) : (totalNavPages > 1 || (mergedPageCount && mergedPageCount > 0)) && resolvedFormat.isPaginated ? (
              <span>{Math.max(mergedPageCount ?? 0, totalNavPages)} 页</span>
            ) : null}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {(mergedProjectId || cleanFid) && (
              <IconActionBtn
                icon={<Compass className="w-3.5 h-3.5" />}
                label="在项目中的位置"
                onClick={(e) => {
                  e.stopPropagation();
                  dispatchSummonProjectStructure({
                    projectId: mergedProjectId,
                    targetFileId: cleanFid || null,
                    clientX: e.clientX,
                    clientY: e.clientY,
                    fallbackTitle: mergedProjectName || mergedName,
                  });
                }}
              />
            )}
            <CopyPathButton
              absPath={mergedAbsPath}
              relPath={mergedRelPath}
              fileId={cleanFid}
              mediaId={cleanMid}
              fileName={mergedName}
              projectId={mergedProjectId}
              showAtlasFolder={false}
              label="复制路径"
            />
          </div>
        </div>
      </div>
      </div>

      {/* Frameless Dual-Edge Luminous Scrollable Document Page-Peek Rail (ALL 1..N pages for PPTX/PDF/DOCX!) */}
      {hasSidePageRail && (
        <FramelessDocPagePeekRail
          fileId={cleanFid}
          pages={allDocumentPages}
          totalPageCount={totalNavPages}
          isSlideAspect={isPptx}
          activePageNo={activeDocPageNo}
          matchedPageSet={matchedPageSet}
          autoScrollPageNo={selectedPageOverride ?? firstMatchedPageNo}
          isDark={isDark}
          maxHeightPx={maxAllowedH}
          onSelectPage={(pNo) => setSelectedPageOverride(pNo)}
          onOpenInternalPage={(pNo) => openInternalAt(pNo)}
          onOpenExternalPage={(pNo) =>
            openExternalAt(pNo, null, isPptx ? `Slide #${pNo}` : `第 ${pNo} 页`)
          }
          onOutOfRangeError={handleOutOfRangeDocPage}
        />
      )}
    </div>,
    document.body
  );
}
