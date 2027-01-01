import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, MotionConfig } from "motion/react";
import {
  AlertCircle,
  AppWindow,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  FolderCog,
  FolderTree,
  Hexagon,
  Info,
  MessageSquarePlus,
  RotateCcw,
  Settings,
  ShieldAlert,
  X,
} from "lucide-react";
import {
  ApertureReticleIcon,
  DetentSwitch,
  hideFloatingIconTooltip,
  IconActionBtn,
  RelicAstrolabeIcon,
  RelicEclipseIcon,
  SignalCassetteIcon,
} from "./components/TactileUI";
import { atlasApi } from "./lib/api";
import { copyToClipboard } from "./lib/format";
import {
  dismissAtlasReturnPill,
  goBackAtlasHistory,
  goForwardAtlasHistory,
  pushAtlasHistorySnapshot,
  registerUiStateProvider,
  useAtlasNavHistory,
} from "./lib/navHistory";
import type {
  GraphResponse,
  HealthResponse,
  MediaAssetRecord,
  OnboardingStatusResponse,
  OpenActionKind,
  OptionalModulesConfig,
  OverviewResponse,
  ProjectActionType,
  ProjectSummary,
  QuotePageContext,
  WorkspaceGroupsConfig,
  WorkspaceRecord,
} from "./types/atlas";
import type {
  FolderJumpTarget,
  GraphClue,
  GraphFilterMode,
  ProjectDrawerTarget,
  SearchNavigatePayload,
  SessionJumpTarget,
  SettingsTab,
  SlideInspectorTarget,
  ThemeMode,
  ToastItem,
  ViewTab,
} from "./types/ui";
import { VoyagerLogo } from "./components/Glyphs";
import { CommandSearch } from "./components/CommandSearch";
import { OverviewDeck } from "./components/OverviewDeck";
import { FolderExplorer } from "./components/FolderExplorer";
import {
  MediaGallery,
  MediaLightboxModal,
  SlideDeckModal,
} from "./components/MediaGallery";
import { SessionLocator } from "./components/SessionLocator";
import { AppsHub } from "./components/AppsHub";
import { HygienePanel } from "./components/HygienePanel";
import { ProjectDrawer } from "./components/ProjectDrawer";
import { SettingsModal } from "./components/SettingsModal";
import {
  DEFAULT_OPTIONAL_MODULES,
  OnboardingWizard,
} from "./components/OnboardingWizard";
import { GlobalClickParticles } from "./components/GlobalClickParticles";
import {
  type AtlasFolderJumpPayload,
  dismissUniversalPeekImmediate,
  getCachedFilePeek,
  UniversalFilePeek,
} from "./components/UniversalFilePeek";
import {
  closeProjectStructure,
  ProjectStructurePopover,
  useActiveSpotlightProjectId,
} from "./components/ProjectStructurePopover";
import {
  closePaginatedPreview,
  PaginatedDocumentModal,
  usePaginatedModalOpen,
} from "./components/PaginatedDocumentModal";
import {
  PageQuoteSketchOverlay,
  summonPageQuoteSketch,
} from "./components/PageQuoteSketchOverlay";
import { ErrorBoundary } from "./components/ErrorBoundary";

const THEME_STORAGE_KEY = "atlas-theme";

function loadInitialTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // Ignore storage restriction
  }
  return "light";
}

export default function App() {
  const [theme, setTheme] = useState<ThemeMode>(loadInitialTheme);

  // R31 Global Capture-Phase Ctrl+Wheel Scroll Handler:
  // Prevents Chromium from hijacking Ctrl+Wheel as Browser Page Zoom (and stops underlying canvas zoom)
  // whenever rolling the wheel inside any [data-ctrl-wheel-scroll="true"] floating menu, rail, or popover!
  useEffect(() => {
    const onGlobalCtrlWheelScroll = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      const target = e.target as Element | null;
      if (!target || typeof target.closest !== "function") return;
      if (target.closest("[data-ctrl-wheel-pageturn='true']")) return;
      const scroller = target.closest<HTMLElement>("[data-ctrl-wheel-scroll='true']");
      if (!scroller) return;

      e.preventDefault();
      e.stopPropagation();

      const dy =
        e.deltaMode === 1
          ? e.deltaY * 36
          : e.deltaMode === 2
            ? e.deltaY * scroller.clientHeight * 0.85
            : e.deltaY;
      const dx =
        e.deltaMode === 1
          ? e.deltaX * 36
          : e.deltaMode === 2
            ? e.deltaX * scroller.clientWidth * 0.85
            : e.deltaX;

      if (dy !== 0) scroller.scrollTop += dy;
      if (dx !== 0) scroller.scrollLeft += dx;
    };

    window.addEventListener("wheel", onGlobalCtrlWheelScroll, {
      passive: false,
      capture: true,
    });
    return () =>
      window.removeEventListener("wheel", onGlobalCtrlWheelScroll, {
        capture: true,
      });
  }, []);
  const [activeView, setActiveView] = useState<ViewTab>("projects");
  const [visitedViews, setVisitedViews] = useState<Record<ViewTab, boolean>>({
    projects: true,
    folders: false,
    media: false,
    sessions: false,
    apps: false,
    hygiene: false,
  });
  const [domain, setDomain] = useState<"research" | "general" | "all">("research");
  const [activeGroupId, setActiveGroupId] = useState<string>("all");
  const [graphFilterMode, setGraphFilterMode] = useState<GraphFilterMode>("all");

  // Core data state
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [onboardingStatus, setOnboardingStatus] =
    useState<OnboardingStatusResponse | null>(null);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [allProjects, setAllProjects] = useState<ProjectSummary[]>([]);
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceRecord[]>([]);
  const autoPromptedOnboardingRef = useRef(false);
  const autoDomainInitRef = useRef(false);
  const autoGroupInitRef = useRef(false);
  const coreReqSeqRef = useRef(0);
  const graphReqSeqRef = useRef(0);

  const [loadingCore, setLoadingCore] = useState(true);
  const [loadingGraph, setLoadingGraph] = useState(true);
  const [syncingQuick, setSyncingQuick] = useState(false);
  const [syncCompletedKey, setSyncCompletedKey] = useState(0);
  const [backendError, setBackendError] = useState<string | null>(null);

  // Overlays & Deep Navigation Targets
  const [drawerTarget, setDrawerTarget] = useState<ProjectDrawerTarget | null>(null);
  const [lastSelectedProjectId, setLastSelectedProjectId] = useState<string | null>(null);
  const [folderJumpTarget, setFolderJumpTarget] = useState<FolderJumpTarget | null>(null);
  const [slideTarget, setSlideTarget] = useState<SlideInspectorTarget | null>(null);
  const [lightboxMedia, setLightboxMedia] = useState<MediaAssetRecord | null>(null);
  const [mediaProjectFilter, setMediaProjectFilter] = useState<string>("");
  const [sessionJumpTarget, setSessionJumpTarget] = useState<SessionJumpTarget | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("deepseek");
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const activeSpotlightProjectId = useActiveSpotlightProjectId();
  const paginatedModalOpen = usePaginatedModalOpen();
  const navHistory = useAtlasNavHistory();

  // Keep visitedViews updated whenever activeView changes so Keep-Alive retains mounted tabs
  useEffect(() => {
    setVisitedViews((prev) =>
      prev[activeView] ? prev : { ...prev, [activeView]: true }
    );
  }, [activeView]);

  const switchActiveView = useCallback(
    (next: ViewTab) => {
      if (next === activeView) return;
      hideFloatingIconTooltip();
      pushAtlasHistorySnapshot(undefined, { crossView: true });
      setActiveView(next);
    },
    [activeView]
  );

  const openProjectDrawer = useCallback((next: ProjectDrawerTarget) => {
    hideFloatingIconTooltip();
    pushAtlasHistorySnapshot(undefined, { crossView: false });
    setLastSelectedProjectId(next.projectId);
    setDrawerTarget(next);
  }, []);

  const openSlideDeck = useCallback(
    (fileId: string, initialSlideNo?: number, title?: string) => {
      hideFloatingIconTooltip();
      pushAtlasHistorySnapshot(undefined, { crossView: false });
      setSlideTarget({ fileId, initialSlideNo, title });
    },
    []
  );

  const handleJumpToFolder = useCallback(
    (
      relPath: string,
      opts?: {
        workspaceId?: string;
        fileId?: string | null;
        fileName?: string | null;
        projectId?: string | null;
        skipHistory?: boolean;
      }
    ) => {
      hideFloatingIconTooltip();
      if (!opts?.skipHistory) {
        pushAtlasHistorySnapshot(undefined, { crossView: true });
      }
      setDrawerTarget(null);
      setFolderJumpTarget({
        workspaceId: opts?.workspaceId,
        relPath,
        highlightFileId: opts?.fileId ?? null,
        highlightFileName: opts?.fileName ?? null,
        projectId: opts?.projectId ?? null,
        nonce: Date.now(),
      });
      setActiveView("folders");
    },
    []
  );

  // Switch between Projects and Folders with unified selection/path awareness
  const handlePrimaryLensChange = useCallback(
    async (next: "projects" | "folders") => {
      if (next !== activeView) {
        hideFloatingIconTooltip();
        pushAtlasHistorySnapshot(undefined, { crossView: true });
      }
      setActiveView(next);
      if (next === "folders") {
        const activePid = drawerTarget?.projectId || lastSelectedProjectId;
        if (activePid) {
          try {
            const detail = await atlasApi.getProjectDetail(activePid);
            const primaryPath =
              detail.paths.find((p) => p.path_role === "primary") ?? detail.paths[0];
            if (primaryPath) {
              setFolderJumpTarget({
                workspaceId: primaryPath.workspace_id || detail.project.workspace_id,
                relPath: primaryPath.rel_path || "",
                projectId: activePid,
                nonce: Date.now(),
              });
            }
          } catch {
            // Keep current folder view cleanly
          }
        }
      }
    },
    [activeView, drawerTarget?.projectId, lastSelectedProjectId]
  );

  // Lock document body scroll whenever any Drawer or Modal is open (eliminates double Windows scrollbars!)
  const hasBlockingOverlay = Boolean(
    drawerTarget ||
      slideTarget ||
      lightboxMedia ||
      settingsOpen ||
      onboardingOpen ||
      paginatedModalOpen
  );
  useEffect(() => {
    if (!hasBlockingOverlay) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prevOverflow;
    };
  }, [hasBlockingOverlay]);

  // Apply theme to documentElement (`data-theme` + `.dark`)
  useEffect(() => {
    const root = document.documentElement;
    if (theme === "dark") {
      root.dataset.theme = "dark";
      root.classList.add("dark");
    } else {
      delete root.dataset.theme;
      root.classList.remove("dark");
    }
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore
    }
  }, [theme]);

  const notify = useCallback(
    (tone: ToastItem["tone"], title: string, detail?: string) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      setToasts((prev) => [...prev.slice(-3), { id, tone, title, detail }]);
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, 4200);
    },
    []
  );

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  // Global listener for 1-click Copy Path & Ctrl+C Copy Path confirmation toasts
  useEffect(() => {
    const onCopyToast = (ev: Event) => {
      const custom = ev as CustomEvent<{ path?: string; label?: string }>;
      if (custom.detail?.path) {
        notify(
          "success",
          custom.detail.label || "✓ 已复制完整路径",
          custom.detail.path
        );
      }
    };
    window.addEventListener("atlas:copy-path-toast", onCopyToast);
    return () => window.removeEventListener("atlas:copy-path-toast", onCopyToast);
  }, [notify]);

  // Global listener for 1-click "在面板文件夹中打开" & Clickable Thumbnail Folder Jump!
  useEffect(() => {
    const splitDirAndFile = (rawRel: string, isDir?: boolean) => {
      const norm = rawRel.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
      if (!norm) return { dir: "", name: null as string | null };
      if (isDir) return { dir: norm, name: null as string | null };
      const parts = norm.split("/").filter(Boolean);
      if (parts.length <= 1) {
        return /\.[A-Za-z0-9]{1,8}$/.test(norm)
          ? { dir: "", name: norm }
          : { dir: norm, name: null };
      }
      return {
        dir: parts.slice(0, -1).join("/"),
        name: parts[parts.length - 1] ?? null,
      };
    };

    const matchWorkspaceFromAbs = (abs: string) => {
      const normAbs = abs.replace(/\//g, "\\").replace(/\\+$/, "");
      const lowerAbs = normAbs.toLowerCase();
      for (const ws of workspaces) {
        if (ws.kind !== "corpus" && ws.kind !== "external_corpus") continue;
        const root = (ws.root_path || "").replace(/\//g, "\\").replace(/\\+$/, "");
        if (!root) continue;
        const lowerRoot = root.toLowerCase();
        if (lowerAbs === lowerRoot) {
          return { workspaceId: ws.id, rel: "" };
        }
        if (lowerAbs.startsWith(`${lowerRoot}\\`)) {
          return {
            workspaceId: ws.id,
            rel: normAbs.slice(root.length + 1).replace(/\\/g, "/"),
          };
        }
      }
      return null;
    };

    const onFolderJump = (ev: Event) => {
      const detail = (ev as CustomEvent<AtlasFolderJumpPayload>).detail;
      if (!detail) return;

      // Snapshot 100% of current state (including Spotlight / Popover / Drawer / Modal) BEFORE closing them!
      pushAtlasHistorySnapshot(undefined, { crossView: true });

      closePaginatedPreview();
      closeProjectStructure();
      dismissUniversalPeekImmediate();
      setDrawerTarget(null);
      setSlideTarget(null);
      setLightboxMedia(null);
      setSettingsOpen(false);

      const finishJump = (opts: {
        dir: string;
        workspaceId?: string;
        fileId?: string | null;
        fileName?: string | null;
        projectId?: string | null;
      }) => {
        handleJumpToFolder(opts.dir, {
          workspaceId: opts.workspaceId,
          fileId: opts.fileId ?? null,
          fileName: opts.fileName ?? null,
          projectId: opts.projectId ?? null,
          skipHistory: true,
        });
        notify(
          "success",
          "已在面板文件夹中定位",
          opts.fileName
            ? `${opts.dir ? `${opts.dir}/` : ""}${opts.fileName}`
            : opts.dir || "根目录"
        );
      };

      void (async () => {
        const cleanFid = (detail.fileId ?? "").trim().split(":")[0] || "";
        const cleanMid = (detail.mediaId ?? "").trim().split(":")[0] || "";

        if (detail.relPath && detail.relPath.trim()) {
          let wsId = detail.workspaceId || undefined;
          if (!wsId && detail.absPath) {
            wsId = matchWorkspaceFromAbs(detail.absPath)?.workspaceId;
          }
          const { dir, name } = splitDirAndFile(detail.relPath, detail.isDirectory);
          finishJump({
            dir,
            workspaceId: wsId,
            fileId: cleanFid || null,
            fileName: detail.fileName || name,
            projectId: detail.projectId,
          });
          return;
        }

        if (detail.absPath && detail.absPath.trim()) {
          const matched = matchWorkspaceFromAbs(detail.absPath.trim());
          if (matched) {
            const { dir, name } = splitDirAndFile(matched.rel, detail.isDirectory);
            finishJump({
              dir,
              workspaceId: matched.workspaceId,
              fileId: cleanFid || null,
              fileName: detail.fileName || name,
              projectId: detail.projectId,
            });
            return;
          }
        }

        if (cleanFid) {
          const cached = getCachedFilePeek(cleanFid);
          if (cached?.rel_path) {
            const wsId =
              detail.workspaceId ||
              (cached.abs_path ? matchWorkspaceFromAbs(cached.abs_path)?.workspaceId : undefined);
            const { dir, name } = splitDirAndFile(cached.rel_path, detail.isDirectory);
            finishJump({
              dir,
              workspaceId: wsId,
              fileId: cleanFid,
              fileName: detail.fileName || cached.name || name,
              projectId: detail.projectId || cached.project_id,
            });
            return;
          }
          try {
            const fileRec = await atlasApi.getFileById(cleanFid);
            const dir =
              fileRec.parent_dir?.replace(/\\/g, "/") ??
              splitDirAndFile(fileRec.rel_path, false).dir;
            finishJump({
              dir,
              workspaceId: fileRec.workspace_id,
              fileId: fileRec.id,
              fileName: fileRec.name,
              projectId: fileRec.project_id,
            });
            return;
          } catch {
            // Fall through
          }
        }

        if (cleanMid) {
          try {
            const mediaRec = await atlasApi.getMediaById(cleanMid);
            const wsId = mediaRec.abs_path
              ? matchWorkspaceFromAbs(mediaRec.abs_path)?.workspaceId
              : undefined;
            const { dir, name } = splitDirAndFile(mediaRec.rel_path, false);
            finishJump({
              dir,
              workspaceId: wsId,
              fileId: mediaRec.file_id,
              fileName: mediaRec.name || name,
              projectId: mediaRec.project_id,
            });
            return;
          } catch {
            // Fall through
          }
        }

        if (detail.absPath) {
          await atlasApi.openAction({
            target_kind: detail.isDirectory ? "explorer_dir" : "explorer_select",
            path: detail.absPath,
          });
          notify("info", "该路径不在面板工作区内，已在 Explorer 打开", detail.absPath);
        }
      })();
    };

    window.addEventListener("atlas:jump-to-folder", onFolderJump);
    return () => window.removeEventListener("atlas:jump-to-folder", onFolderJump);
  }, [workspaces, handleJumpToFolder, notify]);

  const optionalModules = useMemo<OptionalModulesConfig>(
    () => ({
      ...DEFAULT_OPTIONAL_MODULES,
      ...(health?.optional_modules ?? {}),
      ...(onboardingStatus?.optional_modules ?? {}),
    }),
    [health?.optional_modules, onboardingStatus?.optional_modules]
  );

  const workspaceGroups = useMemo<WorkspaceGroupsConfig>(
    () =>
      onboardingStatus?.workspace_groups ??
      health?.workspace_groups ?? {
        mode: "unified",
        active_group_id: "all",
        groups: [],
      },
    [onboardingStatus?.workspace_groups, health?.workspace_groups]
  );

  const resolveDefaultGroupId = useCallback((wg: WorkspaceGroupsConfig | undefined): string => {
    if (!wg || wg.mode !== "grouped" || wg.groups.length === 0) return "all";
    if (
      wg.active_group_id &&
      wg.active_group_id !== "all" &&
      wg.groups.some((g) => g.id === wg.active_group_id)
    ) {
      return wg.active_group_id;
    }
    const researchGrp = wg.groups.find(
      (g) => g.domain === "research" || g.id === "research"
    );
    if (researchGrp) return researchGrp.id;
    return wg.groups[0].id;
  }, []);

  const activeGroup = useMemo(
    () =>
      workspaceGroups.mode === "grouped" && activeGroupId !== "all"
        ? workspaceGroups.groups.find((g) => g.id === activeGroupId) ?? null
        : null,
    [workspaceGroups, activeGroupId]
  );

  const effectiveQueryScope = useMemo(() => {
    if (activeGroupId !== "all") {
      const effDomain: "research" | "general" | "all" =
        activeGroup?.domain === "research" ? "research" : "all";
      return { domain: effDomain, groupId: activeGroupId };
    }
    return { domain, groupId: undefined as string | undefined };
  }, [activeGroupId, activeGroup?.domain, domain]);

  const handleGroupChange = useCallback(
    (nextGroupId: string) => {
      if (!nextGroupId || nextGroupId === "all") {
        setActiveGroupId("all");
        setDomain("all");
        return;
      }
      const grp = workspaceGroups.groups.find((g) => g.id === nextGroupId);
      setActiveGroupId(nextGroupId);
      if (grp?.domain === "research") {
        setDomain("research");
      } else if (grp?.domain === "general") {
        setDomain("general");
      } else {
        setDomain("all");
      }
    },
    [workspaceGroups.groups]
  );

  const loadCoreData = useCallback(async () => {
    const reqSeq = ++coreReqSeqRef.current;
    setLoadingCore(true);
    setBackendError(null);
    const effectiveDomain = effectiveQueryScope.domain;
    const effectiveGroupId = effectiveQueryScope.groupId;
    try {
      const [h, obStatus, ov, projRes, wsRes] = await Promise.all([
        atlasApi.getHealth(),
        atlasApi.getOnboardingStatus().catch(() => null),
        atlasApi.getOverview({
          domain: effectiveDomain,
          group_id: effectiveGroupId,
          limit_active: 12,
          limit_resurf: 4,
        }),
        atlasApi.getProjects({
          domain: effectiveDomain,
          group_id: effectiveGroupId,
          sort: "s_main",
        }),
        atlasApi.getWorkspaces(),
      ]);
      if (coreReqSeqRef.current !== reqSeq) return;
      setHealth(h);
      if (obStatus) {
        setOnboardingStatus(obStatus);
        if (
          !obStatus.onboarding_completed &&
          obStatus.workspace_count === 0 &&
          !autoPromptedOnboardingRef.current
        ) {
          autoPromptedOnboardingRef.current = true;
          setOnboardingOpen(true);
        }
      }
      setOverview(ov);
      setAllProjects(projRes.items);
      setWorkspaces(wsRes.items);

      const resolvedGroups = obStatus?.workspace_groups ?? h?.workspace_groups;
      if (
        !autoGroupInitRef.current &&
        resolvedGroups?.mode === "grouped" &&
        resolvedGroups.groups.length > 0
      ) {
        autoGroupInitRef.current = true;
        autoDomainInitRef.current = true;
        const defaultGid = resolveDefaultGroupId(resolvedGroups);
        const defaultGrp = resolvedGroups.groups.find((g) => g.id === defaultGid);
        setActiveGroupId(defaultGid);
        setDomain(
          defaultGrp?.domain === "research"
            ? "research"
            : defaultGrp?.domain === "general"
              ? "general"
              : "all"
        );
      } else if (!autoDomainInitRef.current) {
        autoDomainInitRef.current = true;
        const corpusWs = wsRes.items.filter(
          (w) => w.kind === "corpus" || w.kind === "external_corpus"
        );
        if (
          domain === "research" &&
          corpusWs.length > 0 &&
          !corpusWs.some((w) => w.domain === "research")
        ) {
          setDomain("all");
        }
      }
    } catch (err) {
      if (coreReqSeqRef.current !== reqSeq) return;
      setBackendError(
        err instanceof Error
          ? err.message
          : "无法连接到 Research Atlas 本地 API (http://127.0.0.1:8765)"
      );
    } finally {
      if (coreReqSeqRef.current === reqSeq) {
        setLoadingCore(false);
      }
    }
  }, [domain, effectiveQueryScope.domain, effectiveQueryScope.groupId, resolveDefaultGroupId]);

  const loadGraphData = useCallback(async () => {
    const reqSeq = ++graphReqSeqRef.current;
    setLoadingGraph(true);
    const effectiveDomain = effectiveQueryScope.domain;
    const effectiveGroupId = effectiveQueryScope.groupId;
    try {
      const g = await atlasApi.getGraph({
        domain: effectiveDomain,
        group_id: effectiveGroupId,
        include_sessions: graphFilterMode === "sessions",
        include_files: false,
        limit_nodes: 120,
      });
      if (graphReqSeqRef.current !== reqSeq) return;
      setGraph(g);
    } catch {
      // Handled by core banner if API offline
    } finally {
      if (graphReqSeqRef.current === reqSeq) {
        setLoadingGraph(false);
      }
    }
  }, [effectiveQueryScope.domain, effectiveQueryScope.groupId, graphFilterMode]);

  useEffect(() => {
    void loadCoreData();
  }, [loadCoreData]);

  useEffect(() => {
    void loadGraphData();
  }, [loadGraphData]);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  const hasGeneralProjects = useMemo(
    () =>
      workspaces.some((w) => w.domain === "general") ||
      allProjects.some((p) => p.domain === "general") ||
      workspaceGroups.groups.some((g) => g.domain === "general"),
    [workspaces, allProjects, workspaceGroups.groups]
  );

  // Reset stale group selection if active group no longer exists
  useEffect(() => {
    if (
      activeGroupId !== "all" &&
      (workspaceGroups.mode !== "grouped" ||
        !workspaceGroups.groups.some((g) => g.id === activeGroupId))
    ) {
      setActiveGroupId(
        workspaceGroups.mode === "grouped" && workspaceGroups.groups.length > 0
          ? resolveDefaultGroupId(workspaceGroups)
          : "all"
      );
    }
  }, [activeGroupId, workspaceGroups, resolveDefaultGroupId]);

  const handleEnableComputeOps = useCallback(async () => {
    try {
      await atlasApi.updateSettings({
        optional_modules: {
          ...optionalModules,
          compute_ops: true,
        },
      });
      const st = await atlasApi.getOnboardingStatus().catch(() => null);
      if (st) setOnboardingStatus(st);
      const h = await atlasApi.getHealth().catch(() => null);
      if (h) setHealth(h);
      notify("success", "已开启算力监控与调度");
    } catch (err) {
      notify(
        "error",
        "开启算力监控失败",
        err instanceof Error ? err.message : undefined
      );
    }
  }, [optionalModules, notify]);

  // Register AppShell slice with Full-Fidelity UI State History + Global Back/Forward Shortcuts & Mouse Side Buttons
  const appStateRef = useRef({
    activeView,
    domain,
    activeGroupId,
    graphFilterMode,
    drawerTarget,
    slideTarget,
    lightboxMedia,
    mediaProjectFilter,
  });
  appStateRef.current = {
    activeView,
    domain,
    activeGroupId,
    graphFilterMode,
    drawerTarget,
    slideTarget,
    lightboxMedia,
    mediaProjectFilter,
  };

  useEffect(() => {
    const viewLabels: Record<ViewTab, string> = {
      projects: "项目",
      folders: "文件夹",
      media: "电镜与PPT",
      sessions: "AI 对话",
      apps: "应用",
      hygiene: "重复清理",
    };
    return registerUiStateProvider("appShell", {
      capture: () => ({ ...appStateRef.current }),
      restore: (saved: typeof appStateRef.current) => {
        if (!saved) return;
        setActiveView(saved.activeView);
        setDomain(saved.domain);
        if (typeof saved.activeGroupId === "string") {
          setActiveGroupId(saved.activeGroupId);
        }
        setGraphFilterMode(saved.graphFilterMode);
        setDrawerTarget(saved.drawerTarget ?? null);
        setSlideTarget(saved.slideTarget ?? null);
        setLightboxMedia(saved.lightboxMedia ?? null);
        setMediaProjectFilter(saved.mediaProjectFilter ?? "");
      },
      describeLocation: () => {
        const cur = appStateRef.current;
        if (cur.slideTarget) {
          return `PPT：${cur.slideTarget.title || "幻灯片"}`;
        }
        if (cur.lightboxMedia) {
          return `电镜图：${cur.lightboxMedia.name}`;
        }
        if (cur.drawerTarget) {
          const pName =
            projectMap.get(cur.drawerTarget.projectId)?.short_label ||
            projectMap.get(cur.drawerTarget.projectId)?.name ||
            cur.drawerTarget.projectId;
          return `项目抽屉：${pName}`;
        }
        if (cur.activeView === "projects" || cur.activeView === "hygiene") {
          return viewLabels[cur.activeView];
        }
        return null;
      },
    });
  }, [projectMap]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        if (e.key === "ArrowLeft") {
          if (goBackAtlasHistory()) {
            e.preventDefault();
            e.stopPropagation();
          }
        } else if (e.key === "ArrowRight") {
          if (goForwardAtlasHistory()) {
            e.preventDefault();
            e.stopPropagation();
          }
        }
      }
    };

    const onMouseUp = (e: MouseEvent) => {
      if (e.button === 3) {
        e.preventDefault();
        goBackAtlasHistory();
      } else if (e.button === 4) {
        e.preventDefault();
        goForwardAtlasHistory();
      }
    };

    const onAuxClick = (e: MouseEvent) => {
      if (e.button === 3 || e.button === 4) {
        e.preventDefault();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("mouseup", onMouseUp);
    window.addEventListener("auxclick", onAuxClick);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("mouseup", onMouseUp);
      window.removeEventListener("auxclick", onAuxClick);
    };
  }, []);

  // Centralized allowlisted OS/IDE/Agent open action handler
  const handleOpenAction = useCallback(
    async (
      kind: OpenActionKind,
      payload: {
        path?: string;
        page?: number;
        line?: number;
        session_id?: string;
        prompt?: string;
      }
    ) => {
      try {
        const res = await atlasApi.openAction({
          target_kind: kind,
          ...payload,
        });
        if (res.ok) {
          const labels: Record<OpenActionKind, string> = {
            explorer_select: "已在资源管理器中定位文件",
            explorer_dir: "已在资源管理器中打开目录",
            default_app: "已调用默认应用打开",
            open_at_page: payload.page
              ? `已在外部程序打开第 ${payload.page} 页`
              : "已调用外部程序打开指定位置",
            vscode: "已在 VS Code 中打开",
            codex_thread: "正在唤起 Codex 会话",
            codex_new: "正在新建 Codex 会话",
            antigravity_cli: "已启动 Antigravity CLI",
            antigravity_prompt: "正在唤起 Antigravity",
            zotero_item: "正在唤起 Zotero 条目",
          };
          notify("success", labels[kind] ?? res.message, res.fallback_command || res.message);
        } else {
          if (res.fallback_command) {
            await copyToClipboard(res.fallback_command);
            notify(
              "warning",
              "客户端协议不可用，已复制备用命令",
              res.fallback_command
            );
          } else {
            notify("warning", "未能打开目标", res.message);
          }
        }
      } catch (err) {
        notify(
          "error",
          "打开操作失败",
          err instanceof Error ? err.message : "请检查后端服务状态"
        );
      }
    },
    [notify]
  );

  // Centralized closed-loop Dual-Track Project Action handler
  const handleProjectAction = useCallback(
    async (projectId: string, action: ProjectActionType, snoozeDays?: number) => {
      const projName = projectMap.get(projectId)?.short_label || projectId;
      try {
        await atlasApi.postProjectAction(projectId, {
          action,
          snooze_days: snoozeDays,
        });
        const messages: Record<ProjectActionType, string> = {
          snooze: `已将「${projName}」延后 ${snoozeDays ?? 14} 天`,
          resume: `已将「${projName}」移回正在做的项目`,
          shelve: `已将「${projName}」移至右侧旧项目`,
          archive: `已归档「${projName}」`,
          pin: `已置顶「${projName}」`,
          unpin: `已取消置顶「${projName}」`,
          set_deadline: `已更新「${projName}」里程碑期限`,
        };
        notify("success", messages[action]);
        await Promise.all([loadCoreData(), loadGraphData()]);
      } catch (err) {
        notify(
          "error",
          "更新项目状态失败",
          err instanceof Error ? err.message : undefined
        );
      }
    },
    [projectMap, notify, loadCoreData, loadGraphData]
  );

  const handleJumpSession = useCallback(
    (sessionId: string, coordinate?: number | null, anchorId?: string | null) => {
      hideFloatingIconTooltip();
      pushAtlasHistorySnapshot(undefined, { crossView: true });
      setActiveView("sessions");
      setSessionJumpTarget({
        sessionId,
        aroundCoordinate: coordinate ?? null,
        highlightAnchorId: anchorId ?? null,
        nonce: Date.now(),
      });
    },
    []
  );

  const handleOpenGraphClue = useCallback(
    async (clue: GraphClue) => {
      if (clue.kind === "slide") {
        const fid = clue.file_id || clue.entity_id.split(":")[0];
        if (fid) {
          openSlideDeck(fid, 1, clue.label);
          return;
        }
      }

      if (clue.kind === "anchor") {
        const sid = clue.session_id || clue.entity_id;
        if (sid) {
          handleJumpSession(sid, clue.step_index ?? null, clue.entity_id);
          return;
        }
      }

      if (clue.kind === "media") {
        const targetMediaId = clue.media_id || clue.entity_id;
        let matched: MediaAssetRecord | null = null;
        if (targetMediaId) {
          try {
            matched = await atlasApi.getMediaById(targetMediaId);
          } catch {
            matched = null;
          }
        }
        if (!matched) {
          try {
            const res = await atlasApi.getMedia({
              project_id: clue.project_id || undefined,
              limit: 48,
            });
            matched =
              res.items.find(
                (m) =>
                  (targetMediaId && m.id === targetMediaId) ||
                  (clue.file_id && m.file_id === clue.file_id)
              ) ?? null;
          } catch {
            matched = null;
          }
        }
        if (matched) {
          setLightboxMedia(matched);
          return;
        }
        notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", clue.label);
        return;
      }

      // Default: doc / canonical file -> resolve exact file if needed, never silently guess
      const targetFileId = clue.file_id || clue.entity_id;
      if (clue.project_id) {
        openProjectDrawer({
          projectId: clue.project_id,
          initialTab: "canonical",
          highlightFileId: targetFileId,
        });
        return;
      }
      if (targetFileId) {
        try {
          const exactFile = await atlasApi.getFileById(targetFileId);
          if (exactFile.project_id) {
            openProjectDrawer({
              projectId: exactFile.project_id,
              initialTab:
                exactFile.verification_tier === "ai_draft" || exactFile.archetype === "ai_dump"
                  ? "drafts"
                  : "canonical",
              highlightFileId: exactFile.id,
            });
            return;
          }
          if (exactFile.parent_dir || exactFile.rel_path) {
            const folderPath = exactFile.parent_dir || exactFile.rel_path.split(/[\\/]/).slice(0, -1).join("/");
            handleJumpToFolder(folderPath, {
              workspaceId: exactFile.workspace_id,
              fileId: exactFile.id,
              fileName: exactFile.name,
            });
            return;
          }
        } catch {
          // Handled below
        }
      }
      notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", clue.label);
    },
    [handleJumpSession, openProjectDrawer, handleJumpToFolder, notify]
  );

  // Organic search result navigation across every entity modality (ZERO silent items[0] fallback!)
  const handleSearchNavigate = useCallback(
    async (payload: SearchNavigatePayload) => {
      if (payload.entityKind === "guide") {
        setActiveView("projects");
        window.setTimeout(() => {
          window.dispatchEvent(
            new CustomEvent("atlas:open-guide", {
              detail: { guideId: payload.entityId },
            })
          );
        }, 40);
        return;
      }

      if (payload.entityKind === "project") {
        openProjectDrawer({ projectId: payload.entityId });
        return;
      }

      if (payload.entityKind === "slide") {
        const fid = payload.fileId || payload.entityId.split(":")[0];
        if (!fid) {
          notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", payload.title);
          return;
        }
        openSlideDeck(fid, payload.slideNo ?? 1, payload.title);
        return;
      }

      if (payload.entityKind === "media") {
        let exact: MediaAssetRecord | null = null;
        if (payload.entityId) {
          try {
            exact = await atlasApi.getMediaById(payload.entityId);
          } catch {
            exact = null;
          }
        }
        if (!exact) {
          try {
            const res = await atlasApi.getMedia({
              q: payload.title || undefined,
              project_id: payload.projectId || undefined,
              limit: 48,
            });
            exact =
              res.items.find(
                (m) =>
                  (payload.entityId && m.id === payload.entityId) ||
                  (payload.fileId && m.file_id === payload.fileId)
              ) ?? null;
            if (!exact && payload.projectId) {
              const byProj = await atlasApi.getMedia({
                project_id: payload.projectId,
                limit: 64,
              });
              exact =
                byProj.items.find(
                  (m) =>
                    (payload.entityId && m.id === payload.entityId) ||
                    (payload.fileId && m.file_id === payload.fileId)
                ) ?? null;
            }
          } catch {
            exact = null;
          }
        }
        if (exact) {
          setLightboxMedia(exact);
          return;
        }
        notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", payload.title);
        return;
      }

      if (payload.entityKind === "conversation" || payload.entityKind === "anchor") {
        const convId = payload.conversationId || payload.entityId;
        if (!convId) {
          notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", payload.title);
          return;
        }
        handleJumpSession(
          convId,
          payload.coordinate,
          payload.entityKind === "anchor" ? payload.entityId : null
        );
        return;
      }

      // File hit: prefer exact file lookup so project_id / tab / folder path are 100% accurate
      const targetFileId = payload.fileId ?? payload.entityId;
      if (payload.absPath?.toLowerCase().endsWith(".pptx") && targetFileId) {
        openSlideDeck(targetFileId, 1, payload.title);
        return;
      }
      if (targetFileId) {
        try {
          const exactFile = await atlasApi.getFileById(targetFileId);
          if (exactFile.ext?.toLowerCase() === ".pptx") {
            openSlideDeck(exactFile.id, 1, exactFile.name);
            return;
          }
          const resolvedProjId = exactFile.project_id || payload.projectId;
          if (resolvedProjId) {
            openProjectDrawer({
              projectId: resolvedProjId,
              initialTab:
                exactFile.verification_tier === "ai_draft" || exactFile.archetype === "ai_dump"
                  ? "drafts"
                  : "canonical",
              highlightFileId: exactFile.id,
            });
            return;
          }
          if (exactFile.rel_path) {
            const folderPath = exactFile.parent_dir || exactFile.rel_path.split(/[\\/]/).slice(0, -1).join("/");
            handleJumpToFolder(folderPath, {
              workspaceId: exactFile.workspace_id,
              fileId: exactFile.id,
              fileName: exactFile.name,
            });
            return;
          }
        } catch {
          // Graceful fallback to known payload fields without guessing another entity
        }
      }
      if (payload.projectId) {
        openProjectDrawer({
          projectId: payload.projectId,
          initialTab: "canonical",
          highlightFileId: targetFileId,
        });
      } else if (payload.absPath) {
        void handleOpenAction("explorer_select", { path: payload.absPath });
      } else {
        notify("warning", "未找到该精确条目，可能已被移除或不在当前视图", payload.title);
      }
    },
    [handleJumpSession, handleOpenAction, openProjectDrawer, openSlideDeck, handleJumpToFolder, notify]
  );

  const handleQuickSync = async () => {
    setSyncingQuick(true);
    try {
      const res = await atlasApi.triggerIndex({ scope: "all", async_run: false });
      notify(
        "success",
        "增量同步已完成",
        `范围：${res.scope} · 状态：${res.status}`
      );
      await Promise.all([loadCoreData(), loadGraphData()]);
      setSyncCompletedKey((k) => k + 1);
    } catch (err) {
      notify(
        "error",
        "增量同步失败",
        err instanceof Error ? err.message : undefined
      );
    } finally {
      setSyncingQuick(false);
    }
  };

  const criticalHygieneCount = overview?.critical_hygiene?.length ?? 0;

  const activePageQuoteContext = useMemo<QuotePageContext>(() => {
    if (drawerTarget) {
      const p = projectMap.get(drawerTarget.projectId);
      return {
        surface: "project_drawer",
        surface_label_zh: "项目文件详情抽屉",
        project_id: drawerTarget.projectId,
        project_name: p?.name || drawerTarget.projectId,
        file_id: drawerTarget.highlightFileId ?? null,
        ui_component_path: "frontend/src/components/ProjectDrawer.tsx",
      };
    }
    if (activeSpotlightProjectId) {
      const p = projectMap.get(activeSpotlightProjectId);
      return {
        surface: "project_structure_canvas",
        surface_label_zh: "项目空间结构画布",
        project_id: activeSpotlightProjectId,
        project_name: p?.name || activeSpotlightProjectId,
        ui_component_path: "frontend/src/components/ProjectStructurePopover.tsx",
      };
    }
    if (activeView === "folders") {
      return {
        surface: "folder_explorer",
        surface_label_zh: "物理文件夹浏览器",
        folder_rel_path: folderJumpTarget?.relPath ?? "/",
        project_id: folderJumpTarget?.projectId ?? null,
        ui_component_path: "frontend/src/components/FolderExplorer.tsx",
      };
    }
    if (activeView === "media") {
      return {
        surface: "media_gallery",
        surface_label_zh: "电镜与 PPT 图库",
        project_id: mediaProjectFilter || null,
        project_name: mediaProjectFilter
          ? projectMap.get(mediaProjectFilter)?.name ?? null
          : null,
        ui_component_path: "frontend/src/components/MediaGallery.tsx",
      };
    }
    if (activeView === "sessions") {
      return {
        surface: "session_locator",
        surface_label_zh: "AI 对话记录与时间线",
        ui_component_path: "frontend/src/components/SessionLocator.tsx",
      };
    }
    if (activeView === "apps") {
      return {
        surface: "apps_hub",
        surface_label_zh: "应用：项目网页、计算中控与会话交换",
        ui_component_path: "frontend/src/components/AppsHub.tsx",
      };
    }
    if (activeView === "hygiene") {
      return {
        surface: "hygiene_panel",
        surface_label_zh: "重复文件与空间清理",
        ui_component_path: "frontend/src/components/HygienePanel.tsx",
      };
    }
    const selProj = lastSelectedProjectId
      ? projectMap.get(lastSelectedProjectId) ?? null
      : null;
    return {
      surface: "overview_deck",
      surface_label_zh: "项目总览与关联画布",
      project_id: selProj?.id ?? null,
      project_name: selProj?.name ?? null,
      ui_component_path: "frontend/src/components/OverviewDeck.tsx",
    };
  }, [
    drawerTarget,
    activeSpotlightProjectId,
    activeView,
    folderJumpTarget,
    mediaProjectFilter,
    lastSelectedProjectId,
    projectMap,
  ]);

  return (
    <MotionConfig reducedMotion="user">
      <div className="min-h-screen flex flex-col atlas-grid-bg bg-[var(--atlas-bg)] text-[var(--atlas-ink)]">
        {/* Clean Single-Row Voyager Architectural Header (Stays crisp above Spotlight backdrop!) */}
        <header
          className={`sticky top-0 ${
            activeSpotlightProjectId ? "z-[62]" : "z-40"
          } border-b border-[var(--atlas-border)] bg-[var(--atlas-surface)]/92 backdrop-blur-md`}
        >
          <div className="max-w-[1440px] mx-auto px-4 sm:px-6 h-14 flex items-center justify-between gap-3">
            {/* Brand Identity */}
            <button
              type="button"
              onClick={() => switchActiveView("projects")}
              className="flex items-center gap-2.5 shrink-0 text-left"
            >
              <VoyagerLogo size={28} />
              <div className="leading-tight">
                <div className="flex items-center gap-1.5">
                  <span className="text-sm font-semibold tracking-tight text-[var(--atlas-ink)]">
                    Research Atlas
                  </span>
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      health?.status === "ok"
                        ? "bg-[var(--atlas-verified)]"
                        : backendError
                          ? "bg-[var(--atlas-danger)]"
                          : "bg-[var(--atlas-orbit)]"
                    }`}
                  />
                </div>
              </div>
            </button>

            {/* Primary Mechanical Dual-Detent Switcher ("项目 ⇄ 文件夹") + Back/Forward History + Secondary Views */}
            <nav
              aria-label="主导航"
              className="flex items-center gap-2 overflow-x-auto py-1"
            >
              {/* One-Click Back / Forward Full-Fidelity UI History Vector Buttons */}
              <div className="inline-flex items-center gap-1 shrink-0">
                <IconActionBtn
                  icon={<ArrowLeft className="w-3.5 h-3.5" />}
                  label={
                    navHistory.canGoBack && navHistory.prevLabel
                      ? `返回上一状态：${navHistory.prevLabel} (Alt+← / 鼠标侧键)`
                      : "返回上一状态 (Alt+←)"
                  }
                  tooltipSide="bottom"
                  disabled={!navHistory.canGoBack}
                  onClick={() => goBackAtlasHistory()}
                  className="!rounded-full !w-7 !h-7"
                />
                <IconActionBtn
                  icon={<ArrowRight className="w-3.5 h-3.5" />}
                  label={
                    navHistory.canGoForward && navHistory.nextLabel
                      ? `前进：${navHistory.nextLabel} (Alt+→)`
                      : "前进 (Alt+→)"
                  }
                  tooltipSide="bottom"
                  disabled={!navHistory.canGoForward}
                  onClick={() => goForwardAtlasHistory()}
                  className="!rounded-full !w-7 !h-7"
                />
              </div>

              <span className="hidden sm:inline-block h-4 w-px bg-[var(--atlas-border-strong)]" />
              {/* Mechanical Dual-Detent Lens Switch */}
              <div
                className={
                  activeSpotlightProjectId && activeView === "projects"
                    ? "rounded-full ring-2 ring-[var(--atlas-accent)] shadow-[0_0_18px_rgba(14,165,164,0.42)] transition-shadow"
                    : ""
                }
              >
                <DetentSwitch<"projects" | "folders">
                  layoutId="primary-lens-detent"
                  ariaLabel="项目视角与文件夹视角切换"
                  value={
                    activeView === "projects" || activeView === "folders"
                      ? activeView
                      : null
                  }
                  onChange={(next) => void handlePrimaryLensChange(next)}
                  options={[
                    {
                      id: "projects",
                      label: "项目",
                      icon: <Hexagon className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />,
                      accentTone: "accent",
                    },
                    {
                      id: "folders",
                      label: "文件夹",
                      icon: <FolderTree className="w-3.5 h-3.5 text-[var(--atlas-verified)]" />,
                      accentTone: "verified",
                    },
                  ]}
                />
              </div>

              <span className="hidden sm:inline-block h-4 w-px bg-[var(--atlas-border-strong)]" />

              {/* Secondary Tabs with Bespoke 2-Tone Indie Relics */}
              <div className="inline-flex items-center gap-1">
                {(
                  [
                    {
                      id: "media",
                      label: "电镜与PPT",
                      icon: <ApertureReticleIcon size={15} />,
                      badge: 0,
                    },
                    {
                      id: "sessions",
                      label: "AI 对话",
                      icon: <SignalCassetteIcon size={15} />,
                      badge: 0,
                    },
                    {
                      id: "apps",
                      label: "应用",
                      icon: <AppWindow className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />,
                      badge: 0,
                    },
                    {
                      id: "hygiene",
                      label: "重复清理",
                      icon: <ShieldAlert className="w-3.5 h-3.5 text-[var(--atlas-orbit)]" />,
                      badge: criticalHygieneCount,
                    },
                  ] as const
                ).map((item) => {
                  const active = activeView === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => switchActiveView(item.id)}
                      className={`relative inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full text-xs whitespace-nowrap transition-colors ${
                        active
                          ? "text-[var(--atlas-ink)] font-semibold"
                          : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-elevated)]"
                      }`}
                    >
                      {active && (
                        <motion.span
                          layoutId="secondary-nav-pill"
                          transition={{ type: "spring", stiffness: 420, damping: 30 }}
                          className="absolute inset-0 rounded-full bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] border-b-[2px] border-b-[var(--atlas-accent)]/55"
                        />
                      )}
                      <span className="relative z-10 inline-flex items-center">{item.icon}</span>
                      <span className="relative z-10">{item.label}</span>
                      {item.badge > 0 && (
                        <span
                          className={`relative z-10 px-1.5 py-0.2 rounded-full text-[10px] font-mono tabular-nums font-semibold ${
                            theme === "dark"
                              ? "bg-rose-500/25 text-rose-200 border border-rose-400/40"
                              : "bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)] border border-[var(--atlas-danger)]/30"
                          }`}
                        >
                          {item.badge}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            </nav>

            {/* Right Vector Utility Controls (Hover label only) */}
            <div className="flex items-center gap-1.5 shrink-0">
              <IconActionBtn
                tone="orbit"
                icon={<MessageSquarePlus className="w-3.5 h-3.5" />}
                label="引用当前页问 AI / 手绘批注 (Ctrl+Shift+A)"
                tooltipSide="bottom"
                onClick={() => summonPageQuoteSketch()}
                className="!rounded-full !w-8 !h-8"
              />

              <IconActionBtn
                icon={
                  <RelicAstrolabeIcon
                    syncing={syncingQuick}
                    completedKey={syncCompletedKey}
                    size={16}
                  />
                }
                label={syncingQuick ? "正在同步…" : "增量同步"}
                tooltipSide="bottom"
                disabled={syncingQuick}
                onClick={() => void handleQuickSync()}
                className="!rounded-full !w-8 !h-8"
              />

              <IconActionBtn
                icon={<RelicEclipseIcon theme={theme} size={16} />}
                label={theme === "light" ? "切换暗色" : "切换浅色"}
                tooltipSide="bottom"
                onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
                className="!rounded-full !w-8 !h-8"
              />

              <IconActionBtn
                icon={<FolderCog className="w-3.5 h-3.5" />}
                label="初始化 / 目录管理"
                tooltipSide="bottom"
                onClick={() => setOnboardingOpen(true)}
                className="!rounded-full !w-8 !h-8"
              />

              <IconActionBtn
                icon={<Settings className="w-3.5 h-3.5" />}
                label="设置"
                tooltipSide="bottom"
                onClick={() => {
                  setSettingsTab("deepseek");
                  setSettingsOpen(true);
                }}
                className="!rounded-full !w-8 !h-8"
              />
            </div>
          </div>
        </header>

        {/* Hero Central Organic Search Bar (Always Accessible + Ctrl+K) */}
        <CommandSearch
          health={health}
          domain={domain}
          groupId={activeGroupId}
          onNavigate={(payload) => void handleSearchNavigate(payload)}
          onOpenSettings={(t) => {
            setSettingsTab(t ?? "deepseek");
            setSettingsOpen(true);
          }}
          onOpenFile={(absPath, kind) => void handleOpenAction(kind, { path: absPath })}
        />

        {/* Resilient Backend Error Notice */}
        {backendError && (
          <div className="max-w-[1440px] w-full mx-auto px-4 sm:px-6 pt-3">
            <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-danger)]/45 bg-[var(--atlas-danger-soft)] px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--atlas-danger)]">
              <div className="flex items-center gap-2">
                <AlertCircle className="w-4 h-4 shrink-0" />
                <span>
                  后端连接异常：{backendError}（请确认 FastAPI 服务正在{" "}
                  <code className="font-mono">http://127.0.0.1:8765</code> 运行）
                </span>
              </div>
              <button
                type="button"
                onClick={() => {
                  void loadCoreData();
                  void loadGraphData();
                }}
                className="px-2.5 py-1 rounded bg-[var(--atlas-surface)] border border-[var(--atlas-danger)]/40 text-[var(--atlas-danger)] font-medium hover:opacity-90"
              >
                重试连接
              </button>
            </div>
          </div>
        )}

        {/* Keep-Alive Active View Stage (Preserves 100% scroll, filters, expanded nodes & state across visited tabs!) */}
        <main className="flex-1 max-w-[1440px] w-full mx-auto px-4 sm:px-6 py-4">
          {visitedViews.projects && (
            <div
              className={activeView === "projects" ? "block" : "hidden"}
              aria-hidden={activeView !== "projects"}
            >
              <ErrorBoundary mode="section" label="项目总览与关系画布">
                <OverviewDeck
                  isActive={activeView === "projects"}
                  overview={overview}
                  allProjects={allProjects}
                  graph={graph}
                  loading={loadingCore}
                  graphLoading={loadingGraph}
                  theme={theme}
                  domain={domain}
                  onDomainChange={(nextDomain) => {
                    setActiveGroupId("all");
                    setDomain(nextDomain);
                  }}
                  workspaceGroups={workspaceGroups}
                  activeGroupId={activeGroupId}
                  onGroupChange={handleGroupChange}
                  hasGeneralProjects={hasGeneralProjects}
                  onOpenOnboarding={() => setOnboardingOpen(true)}
                  graphFilterMode={graphFilterMode}
                  onGraphFilterModeChange={setGraphFilterMode}
                  selectedProjectId={drawerTarget?.projectId ?? null}
                  onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                  onOpenClue={(clue) => void handleOpenGraphClue(clue)}
                  onProjectAction={handleProjectAction}
                  onJumpSession={handleJumpSession}
                  onSwitchView={switchActiveView}
                />
              </ErrorBoundary>
            </div>
          )}

          {visitedViews.folders && (
            <div
              className={activeView === "folders" ? "block" : "hidden"}
              aria-hidden={activeView !== "folders"}
            >
              <FolderExplorer
                workspaces={workspaces}
                allProjects={allProjects}
                workspaceGroups={workspaceGroups}
                activeGroupId={activeGroupId}
                reclaimableBytes={overview?.totals.reclaimable_bytes}
                jumpTarget={folderJumpTarget}
                onOpenOnboarding={() => setOnboardingOpen(true)}
                onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
                onOpenSlides={(fileId, slideNo, title) =>
                  openSlideDeck(fileId, slideNo, title)
                }
              />
            </div>
          )}

          {visitedViews.media && (
            <div
              className={activeView === "media" ? "block" : "hidden"}
              aria-hidden={activeView !== "media"}
            >
              <MediaGallery
                allProjects={allProjects}
                initialProjectId={mediaProjectFilter}
                activeGroupId={activeGroupId}
                domain={effectiveQueryScope.domain}
                theme={theme}
                onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
                onOpenSlides={(fileId, slideNo, title) =>
                  openSlideDeck(fileId, slideNo, title)
                }
                onOpenLightbox={(m) => setLightboxMedia(m)}
              />
            </div>
          )}

          {visitedViews.sessions && (
            <div
              className={activeView === "sessions" ? "block" : "hidden"}
              aria-hidden={activeView !== "sessions"}
            >
              <SessionLocator
                allProjects={allProjects}
                activeGroupId={activeGroupId}
                domain={effectiveQueryScope.domain}
                jumpTarget={sessionJumpTarget}
                onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
                onNotify={notify}
              />
            </div>
          )}

          {visitedViews.apps && (
            <div
              className={activeView === "apps" ? "block" : "hidden"}
              aria-hidden={activeView !== "apps"}
            >
              <ErrorBoundary mode="section" label="应用中心">
                <AppsHub
                  isActive={activeView === "apps"}
                  theme={theme}
                  allProjects={allProjects}
                  activeGroupId={activeGroupId}
                  optionalModules={optionalModules}
                  onEnableComputeOps={handleEnableComputeOps}
                  onOpenSettings={(t) => {
                    setSettingsTab(t ?? "modules");
                    setSettingsOpen(true);
                  }}
                  onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                  onJumpSession={handleJumpSession}
                  onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
                  onNotify={notify}
                />
              </ErrorBoundary>
            </div>
          )}

          {visitedViews.hygiene && (
            <div
              className={activeView === "hygiene" ? "block" : "hidden"}
              aria-hidden={activeView !== "hygiene"}
            >
              <HygienePanel
                allProjects={allProjects}
                activeGroupId={activeGroupId}
                onOpenProject={(pid) => openProjectDrawer({ projectId: pid })}
                onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
              />
            </div>
          )}
        </main>

        {/* Post-Jump Contextual Floating Return Pill ("↩ 返回：{prev.label}") */}
        <AnimatePresence>
          {navHistory.returnPillLabel && (
            <motion.div
              key="atlas-return-pill"
              initial={{ opacity: 0, y: 12, scale: 0.95 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, scale: 0.95 }}
              transition={{ type: "spring", stiffness: 420, damping: 28 }}
              className="fixed bottom-5 left-5 z-[88] inline-flex items-center rounded-full border border-[var(--atlas-accent)]/55 bg-[var(--atlas-surface)]/96 backdrop-blur-md shadow-xl overflow-hidden"
            >
              <button
                type="button"
                onClick={() => goBackAtlasHistory()}
                className="inline-flex items-center gap-1.5 pl-3.5 pr-2.5 py-2 text-xs font-semibold text-[var(--atlas-ink)] hover:text-[var(--atlas-accent)] transition-colors"
              >
                <RotateCcw className="w-3.5 h-3.5 text-[var(--atlas-accent)] shrink-0" />
                <span className="max-w-[240px] truncate">
                  返回：{navHistory.returnPillLabel}
                </span>
              </button>
              <button
                type="button"
                aria-label="关闭返回提示"
                onClick={() => dismissAtlasReturnPill()}
                className="px-2 py-2 border-l border-[var(--atlas-border)] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] transition-colors"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Global Overlays: Project Drawer, PPT Slide Inspector, Media Lightbox, Settings Modal */}
        <ProjectDrawer
          target={drawerTarget}
          theme={theme}
          allProjects={allProjects}
          initialProjectSummary={
            drawerTarget?.projectId
              ? projectMap.get(drawerTarget.projectId) ?? null
              : null
          }
          onClose={() => setDrawerTarget(null)}
          onSelectProject={(pid) => openProjectDrawer({ projectId: pid })}
          onProjectAction={handleProjectAction}
          onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
          onOpenSlides={(fileId, slideNo, title) =>
            openSlideDeck(fileId, slideNo, title)
          }
          onJumpToFolder={handleJumpToFolder}
          onOpenMediaLightbox={(m) => setLightboxMedia(m)}
          onOpenMediaFullscreen={(pid) => {
            pushAtlasHistorySnapshot(undefined, { crossView: true });
            setDrawerTarget(null);
            setMediaProjectFilter(pid);
            setActiveView("media");
          }}
          onJumpSession={handleJumpSession}
          onNotify={notify}
        />

        <SlideDeckModal
          target={slideTarget}
          onClose={() => setSlideTarget(null)}
          onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
        />

        <MediaLightboxModal
          media={lightboxMedia}
          projectName={
            lightboxMedia?.project_id
              ? projectMap.get(lightboxMedia.project_id)?.name ?? null
              : null
          }
          onClose={() => setLightboxMedia(null)}
          onOpenProject={(pid) => setDrawerTarget({ projectId: pid })}
          onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
        />

        <SettingsModal
          open={settingsOpen}
          initialTab={settingsTab}
          theme={theme}
          health={health}
          workspaces={workspaces}
          onClose={() => setSettingsOpen(false)}
          onThemeChange={setTheme}
          onOpenOnboarding={() => {
            setSettingsOpen(false);
            setOnboardingOpen(true);
          }}
          onSettingsUpdated={async () => {
            await Promise.all([loadCoreData(), loadGraphData()]);
          }}
          onWorkspacesUpdated={async () => {
            const res = await atlasApi.getWorkspaces();
            setWorkspaces(res.items);
          }}
          onIndexCompleted={async () => {
            await Promise.all([loadCoreData(), loadGraphData()]);
          }}
          onNotify={notify}
        />

        <OnboardingWizard
          open={onboardingOpen}
          theme={theme}
          initialStatus={onboardingStatus}
          onClose={() => setOnboardingOpen(false)}
          onConfigured={async (res) => {
            setOnboardingStatus((prev) => ({
              initialized: true,
              onboarding_completed: true,
              workspace_count: Math.max(
                prev?.workspace_count ?? 0,
                res.workspaces?.length ?? 0
              ),
              project_count: prev?.project_count ?? 0,
              optional_modules: res.optional_modules,
              optional_skills: res.optional_skills ?? prev?.optional_skills,
              workspace_groups: res.workspace_groups,
            }));
            if (
              res.workspace_groups?.mode === "grouped" &&
              res.workspace_groups.groups.length > 0
            ) {
              autoGroupInitRef.current = true;
              const nextGid =
                activeGroupId !== "all" &&
                res.workspace_groups.groups.some((g) => g.id === activeGroupId)
                  ? activeGroupId
                  : resolveDefaultGroupId(res.workspace_groups);
              const nextGrp = res.workspace_groups.groups.find((g) => g.id === nextGid);
              setActiveGroupId(nextGid);
              setDomain(
                nextGrp?.domain === "research"
                  ? "research"
                  : nextGrp?.domain === "general"
                    ? "general"
                    : "all"
              );
            }
            await Promise.all([loadCoreData(), loadGraphData()]);
          }}
          onNotify={notify}
        />

        {/* Refined Toast Notification Stack */}
        <div
          aria-live="polite"
          className="fixed right-4 bottom-4 z-[80] flex flex-col gap-2 max-w-sm w-[calc(100vw-2rem)] pointer-events-none"
        >
          <AnimatePresence>
            {toasts.map((t) => (
              <motion.div
                key={t.id}
                initial={{ opacity: 0, y: 12, scale: 0.96 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: 8, scale: 0.96 }}
                transition={{ type: "spring", stiffness: 380, damping: 30 }}
                className="pointer-events-auto rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)]/96 backdrop-blur-md shadow-xl px-3.5 py-2.5 flex items-start gap-2.5"
              >
                {t.tone === "success" ? (
                  <CheckCircle2 className="w-4 h-4 text-[var(--atlas-verified)] shrink-0 mt-0.5" />
                ) : t.tone === "error" ? (
                  <AlertCircle className="w-4 h-4 text-[var(--atlas-danger)] shrink-0 mt-0.5" />
                ) : t.tone === "warning" ? (
                  <ShieldAlert className="w-4 h-4 text-[var(--atlas-orbit)] shrink-0 mt-0.5" />
                ) : (
                  <Info className="w-4 h-4 text-[var(--atlas-accent)] shrink-0 mt-0.5" />
                )}
                <div className="flex-1 min-w-0">
                  <div className="text-xs font-semibold text-[var(--atlas-ink)]">{t.title}</div>
                  {t.detail && (
                    <div className="mt-0.5 text-[11px] text-[var(--atlas-ink-secondary)] break-all line-clamp-2">
                      {t.detail}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => dismissToast(t.id)}
                  className="p-0.5 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </motion.div>
            ))}
          </AnimatePresence>
        </div>
      </div>
      {/* Universal Zero-Lag Hover Peek Portal + Paginated Preview Modal + Cursor/Spotlight Project Structure Portal */}
      <ErrorBoundary
        mode="portal"
        label="悬浮预览窗"
        onReset={() => dismissUniversalPeekImmediate()}
      >
        <UniversalFilePeek theme={theme} />
      </ErrorBoundary>
      <ErrorBoundary
        mode="portal"
        label="高清文档/大图检视"
        onReset={() => closePaginatedPreview()}
      >
        <PaginatedDocumentModal theme={theme} />
      </ErrorBoundary>
      <ErrorBoundary
        mode="portal"
        label="项目空间画布"
        onReset={() => closeProjectStructure()}
      >
        <ProjectStructurePopover
          theme={theme}
          onOpenProject={(pid, opts) =>
            openProjectDrawer({
              projectId: pid,
              initialTab: opts?.initialTab,
              highlightFileId: opts?.highlightFileId ?? null,
            })
          }
          onOpenSlides={(fileId, slideNo, title) =>
            openSlideDeck(fileId, slideNo, title)
          }
          onOpenMediaLightbox={(m) => setLightboxMedia(m)}
          onJumpSession={handleJumpSession}
          onOpenAction={(kind, payload) => void handleOpenAction(kind, payload)}
        />
      </ErrorBoundary>
      {/* Omnipresent 1-Click Page Quote & On-Page Arrow/Text Sketch Studio (Ctrl+Shift+A) */}
      <ErrorBoundary mode="portal" label="页面手绘批注">
        <PageQuoteSketchOverlay
          theme={theme}
          fallbackContext={activePageQuoteContext}
          onNotify={notify}
        />
      </ErrorBoundary>
      {/* Unified Global Click Particle Layer (Blank-Space Voyager Ripples + Universal Button Micro-Sparks) */}
      <GlobalClickParticles theme={theme} />
    </MotionConfig>
  );
}
