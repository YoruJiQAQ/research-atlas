import { useSyncExternalStore } from "react";

/**
 * Full-Fidelity Cross-View & Intra-View UI State History Manager.
 *
 * Captures and restores 100% of registered UI slice states (active view tab,
 * open modals/drawers/popovers, camera `{x, y, k}` transforms, filters, search
 * queries, active page/slide/turn, highlights) plus pixel-exact `window.scrollY`
 * and all `[data-atlas-scroll-id]` container scroll offsets.
 *
 * Persisted in `sessionStorage` (`atlas_ui_history_v1`, max 40 snapshots).
 */

const STORAGE_KEY = "atlas_ui_history_v1";
const MAX_HISTORY_SNAPSHOTS = 40;

export interface ScrollOffsetPair {
  top: number;
  left: number;
}

export interface AtlasFullUiSnapshot {
  id: string;
  timestamp: number;
  label: string;
  crossView: boolean;
  windowScrollX: number;
  windowScrollY: number;
  scrollPositions: Record<string, ScrollOffsetPair>;
  slices: Record<string, unknown>;
}

export interface UiStateProvider<T = unknown> {
  capture: () => T;
  restore: (state: T) => void;
  describeLocation?: () => string | null;
}

export interface AtlasNavHistoryStoreSnapshot {
  canGoBack: boolean;
  canGoForward: boolean;
  prevLabel: string | null;
  nextLabel: string | null;
  returnPillLabel: string | null;
  undoCount: number;
  redoCount: number;
}

interface PersistedHistoryPayload {
  undoStack: AtlasFullUiSnapshot[];
  redoStack: AtlasFullUiSnapshot[];
}

const providers = new Map<string, UiStateProvider<unknown>>();
const listeners = new Set<() => void>();

let undoStack: AtlasFullUiSnapshot[] = [];
let redoStack: AtlasFullUiSnapshot[] = [];
let returnPillVisible = false;
let restoringDepth = 0;
let lastPushTimestamp = 0;
let lastPushDigest = "";

function loadFromSessionStorage(): void {
  if (typeof window === "undefined") return;
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw) as Partial<PersistedHistoryPayload>;
    if (Array.isArray(parsed.undoStack)) {
      undoStack = parsed.undoStack.slice(-MAX_HISTORY_SNAPSHOTS);
    }
    if (Array.isArray(parsed.redoStack)) {
      redoStack = parsed.redoStack.slice(-MAX_HISTORY_SNAPSHOTS);
    }
  } catch {
    // Ignore malformed or restricted sessionStorage
  }
}

loadFromSessionStorage();

function saveToSessionStorage(): void {
  if (typeof window === "undefined") return;
  try {
    const payload: PersistedHistoryPayload = {
      undoStack: undoStack.slice(-MAX_HISTORY_SNAPSHOTS),
      redoStack: redoStack.slice(-MAX_HISTORY_SNAPSHOTS),
    };
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // Ignore quota errors
  }
}

let cachedStoreSnapshot: AtlasNavHistoryStoreSnapshot = buildStoreSnapshot();

function buildStoreSnapshot(): AtlasNavHistoryStoreSnapshot {
  const prev = undoStack.length > 0 ? undoStack[undoStack.length - 1] : null;
  const next = redoStack.length > 0 ? redoStack[redoStack.length - 1] : null;
  return {
    canGoBack: undoStack.length > 0,
    canGoForward: redoStack.length > 0,
    prevLabel: prev?.label ?? null,
    nextLabel: next?.label ?? null,
    returnPillLabel: returnPillVisible && prev ? prev.label : null,
    undoCount: undoStack.length,
    redoCount: redoStack.length,
  };
}

function emitChange(): void {
  cachedStoreSnapshot = buildStoreSnapshot();
  for (const fn of listeners) {
    fn();
  }
}

export function isRestoringAtlasHistory(): boolean {
  return restoringDepth > 0;
}

export function registerUiStateProvider<T>(
  key: string,
  provider: UiStateProvider<T>
): () => void {
  providers.set(key, provider as UiStateProvider<unknown>);
  return () => {
    if (providers.get(key) === (provider as UiStateProvider<unknown>)) {
      providers.delete(key);
    }
  };
}

function captureAllScrollPositions(): Record<string, ScrollOffsetPair> {
  const map: Record<string, ScrollOffsetPair> = {};
  if (typeof document === "undefined") return map;
  const nodes = document.querySelectorAll<HTMLElement>("[data-atlas-scroll-id]");
  nodes.forEach((el) => {
    const id = el.getAttribute("data-atlas-scroll-id");
    if (!id) return;
    if (el.scrollTop > 0 || el.scrollLeft > 0) {
      map[id] = { top: el.scrollTop, left: el.scrollLeft };
    } else {
      map[id] = { top: 0, left: 0 };
    }
  });
  return map;
}

function restoreAllScrollPositions(snapshot: AtlasFullUiSnapshot): void {
  if (typeof window === "undefined" || typeof document === "undefined") return;
  const apply = () => {
    window.scrollTo({
      left: snapshot.windowScrollX || 0,
      top: snapshot.windowScrollY || 0,
      behavior: "auto",
    });
    const entries = Object.entries(snapshot.scrollPositions || {});
    for (const [scrollId, pos] of entries) {
      const escapedId =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(scrollId)
          : scrollId.replace(/["\\]/g, "\\$&");
      const el = document.querySelector<HTMLElement>(
        `[data-atlas-scroll-id="${escapedId}"]`
      );
      if (el) {
        el.scrollTop = pos.top || 0;
        el.scrollLeft = pos.left || 0;
      }
    }
  };

  window.requestAnimationFrame(() => {
    apply();
    window.setTimeout(apply, 75);
  });
}

export function describeCurrentUiLocation(): string {
  // Priority order: highest overlay first, then active view slice
  const priorityOrder = [
    "paginatedModal",
    "projectStructure",
    "projectDrawer",
    "commandSearch",
    "appShell",
    "folderExplorer",
    "mediaGallery",
    "sessionLocator",
    "overviewDeck",
  ];
  for (const key of priorityOrder) {
    const p = providers.get(key);
    const desc = p?.describeLocation?.();
    if (desc && desc.trim()) return desc.trim();
  }
  return "上一视图";
}

function captureCurrentSnapshot(
  explicitLabel?: string,
  crossView = false
): AtlasFullUiSnapshot {
  const slices: Record<string, unknown> = {};
  for (const [key, provider] of providers.entries()) {
    try {
      slices[key] = provider.capture();
    } catch {
      // Keep snapshot resilient even if one slice fails
    }
  }
  const autoLabel = describeCurrentUiLocation();
  const label = (explicitLabel && explicitLabel.trim()) || autoLabel;
  return {
    id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    timestamp: Date.now(),
    label,
    crossView,
    windowScrollX: typeof window !== "undefined" ? window.scrollX : 0,
    windowScrollY: typeof window !== "undefined" ? window.scrollY : 0,
    scrollPositions: captureAllScrollPositions(),
    slices,
  };
}

/**
 * Call RIGHT BEFORE performing a navigation / jump / tab switch / modal transition.
 * Captures the exact pre-jump state so 1-click Back restores it 100%.
 */
export function pushAtlasHistorySnapshot(
  fromLabelOverride?: string,
  opts?: { crossView?: boolean }
): void {
  if (typeof window === "undefined") return;
  if (restoringDepth > 0) return;

  const snap = captureCurrentSnapshot(fromLabelOverride, Boolean(opts?.crossView));
  let digest = "";
  try {
    digest = JSON.stringify(snap.slices);
  } catch {
    digest = snap.id;
  }

  const now = Date.now();
  if (now - lastPushTimestamp < 180 && digest === lastPushDigest) {
    if (opts?.crossView && !returnPillVisible) {
      returnPillVisible = true;
      emitChange();
    }
    return;
  }

  // Also avoid pushing if top of undoStack already has the exact same slice state
  if (undoStack.length > 0) {
    try {
      const topDigest = JSON.stringify(undoStack[undoStack.length - 1].slices);
      if (topDigest === digest) {
        undoStack[undoStack.length - 1] = {
          ...snap,
          crossView: Boolean(opts?.crossView || undoStack[undoStack.length - 1].crossView),
        };
        if (opts?.crossView) returnPillVisible = true;
        saveToSessionStorage();
        emitChange();
        return;
      }
    } catch {
      // Proceed normally
    }
  }

  lastPushTimestamp = now;
  lastPushDigest = digest;

  undoStack = [...undoStack.slice(-(MAX_HISTORY_SNAPSHOTS - 1)), snap];
  redoStack = [];
  if (opts?.crossView) {
    returnPillVisible = true;
  }
  saveToSessionStorage();
  emitChange();
}

function applySnapshotRestore(target: AtlasFullUiSnapshot): void {
  restoringDepth += 1;
  try {
    // Restore appShell first so Keep-Alive activeView is visible before child slices restore
    const appProvider = providers.get("appShell");
    if (appProvider && Object.prototype.hasOwnProperty.call(target.slices, "appShell")) {
      try {
        appProvider.restore(target.slices.appShell);
      } catch {
        // Ignore
      }
    }
    for (const [key, provider] of providers.entries()) {
      if (key === "appShell") continue;
      if (Object.prototype.hasOwnProperty.call(target.slices, key)) {
        try {
          provider.restore(target.slices[key]);
        } catch {
          // Ignore
        }
      }
    }
    restoreAllScrollPositions(target);
  } finally {
    window.setTimeout(() => {
      restoringDepth = Math.max(0, restoringDepth - 1);
    }, 140);
  }
}

export function goBackAtlasHistory(): boolean {
  if (undoStack.length === 0) return false;
  const currentLive = captureCurrentSnapshot(undefined, false);
  const target = undoStack[undoStack.length - 1];
  undoStack = undoStack.slice(0, -1);
  redoStack = [...redoStack.slice(-(MAX_HISTORY_SNAPSHOTS - 1)), currentLive];
  returnPillVisible = false;
  saveToSessionStorage();
  applySnapshotRestore(target);
  emitChange();
  return true;
}

export function goForwardAtlasHistory(): boolean {
  if (redoStack.length === 0) return false;
  const currentLive = captureCurrentSnapshot(undefined, false);
  const target = redoStack[redoStack.length - 1];
  redoStack = redoStack.slice(0, -1);
  undoStack = [...undoStack.slice(-(MAX_HISTORY_SNAPSHOTS - 1)), currentLive];
  returnPillVisible = false;
  saveToSessionStorage();
  applySnapshotRestore(target);
  emitChange();
  return true;
}

export function dismissAtlasReturnPill(): void {
  if (!returnPillVisible) return;
  returnPillVisible = false;
  emitChange();
}

function subscribeHistoryStore(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getHistoryStoreSnapshot(): AtlasNavHistoryStoreSnapshot {
  return cachedStoreSnapshot;
}

export function useAtlasNavHistory(): AtlasNavHistoryStoreSnapshot {
  return useSyncExternalStore(
    subscribeHistoryStore,
    getHistoryStoreSnapshot,
    getHistoryStoreSnapshot
  );
}
