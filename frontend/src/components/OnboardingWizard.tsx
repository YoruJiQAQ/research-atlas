import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  BookOpen,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Cpu,
  FileSearch,
  FileText,
  FolderOpen,
  FolderPlus,
  Layers,
  LayoutGrid,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { copyToClipboard, formatNumber } from "../lib/format";
import type {
  OnboardingConfigureRequest,
  OnboardingConfigureResponse,
  OnboardingDiscoverResponse,
  OnboardingPromptResult,
  OnboardingStatusResponse,
  OptionalModuleKey,
  OptionalModulesConfig,
  OptionalSkillKey,
  OptionalSkillsConfig,
} from "../types/atlas";
import type { ThemeMode } from "../types/ui";
import { IconActionBtn } from "./TactileUI";

export const DEFAULT_OPTIONAL_MODULES: OptionalModulesConfig = {
  mineru: false,
  zotero: false,
  deepseek: false,
  compute_ops: false,
  fastembed: false,
  libreoffice: false,
};

export const DEFAULT_OPTIONAL_SKILLS: OptionalSkillsConfig = {
  paper_library: false,
  compute_ops: false,
  visual_declutter: false,
};

export interface OptionalModuleCatalogItem {
  key: OptionalModuleKey;
  title: string;
  description: string;
  dependencyHint: string;
  companionSkillId?: string;
  icon: "zotero" | "mineru" | "deepseek" | "compute_ops" | "libreoffice" | "fastembed";
}

export const OPTIONAL_MODULE_CATALOG: OptionalModuleCatalogItem[] = [
  {
    key: "zotero",
    title: "Zotero 文献库",
    description: "接入本地 Zotero 数据库，统一管理论文目录与 PDF 附件。",
    dependencyHint: "需本机已安装 Zotero 客户端及本地数据库",
    companionSkillId: "atlas-paper-library",
    icon: "zotero",
  },
  {
    key: "mineru",
    title: "MinerU PDF 解析",
    description: "深度提取 PDF 全文、公式与图表内容。",
    dependencyHint: "需本机安装 MinerU（解析较耗算力，建议使用 GPU）",
    companionSkillId: "atlas-paper-library",
    icon: "mineru",
  },
  {
    key: "deepseek",
    title: "DeepSeek 语义搜索",
    description: "联网语义扩写与回答优化，辅助跨词查找与归纳。",
    dependencyHint: "需配置 DeepSeek API Key，查询时联网请求接口",
    icon: "deepseek",
  },
  {
    key: "compute_ops",
    title: "算力监控与调度",
    description: "监控本地或多机 CPU、GPU 负载与计算任务状态。",
    dependencyHint: "仅运行重计算或远程集群任务时需要开启",
    companionSkillId: "atlas-compute-ops",
    icon: "compute_ops",
  },
  {
    key: "libreoffice",
    title: "LibreOffice 文档预览",
    description: "将 Word、PPT、Excel 文档渲染为逐页预览图。",
    dependencyHint: "需本机安装 LibreOffice (soffice) 命令行组件",
    icon: "libreoffice",
  },
  {
    key: "fastembed",
    title: "本地向量检索 (FastEmbed)",
    description: "离线语义向量召回，无需联网即可按含义查找文件。",
    dependencyHint: "首次开启会自动下载本地向量模型并占用一定内存",
    icon: "fastembed",
  },
];

export interface OptionalSkillCatalogItem {
  key: OptionalSkillKey;
  skillId: string;
  title: string;
  description: string;
  linkedHint: string;
  icon: "paper_library" | "compute_ops" | "visual_declutter";
}

export const OPTIONAL_SKILL_CATALOG: OptionalSkillCatalogItem[] = [
  {
    key: "paper_library",
    skillId: "atlas-paper-library",
    title: "论文检索配套 Skill",
    description: "指导 Agent 优先检索本地 Zotero 论文库、MinerU 全文与论文图表说明。",
    linkedHint: "勾选 Zotero 或 MinerU 时自动联动勾选，也可单独开关",
    icon: "paper_library",
  },
  {
    key: "compute_ops",
    skillId: "atlas-compute-ops",
    title: "算力调度配套 Skill",
    description: "指导 Agent 启动重计算前先登记核心/GPU 租约并监控长任务进度。",
    linkedHint: "勾选算力监控与调度时自动联动勾选，也可单独开关",
    icon: "compute_ops",
  },
  {
    key: "visual_declutter",
    skillId: "visual-cognitive-declutter",
    title: "界面与科研绘图减负 Skill",
    description: "审计软件界面文案与科研图表，减少生造术语、多标签拥挤与图例过载。",
    linkedHint: "独立可选 Skill，默认关闭，不随核心插件强行安装",
    icon: "visual_declutter",
  },
];

export function renderOptionalSkillIcon(
  icon: OptionalSkillCatalogItem["icon"],
  className = "w-4 h-4"
) {
  switch (icon) {
    case "paper_library":
      return <BookOpen className={className} />;
    case "compute_ops":
      return <Cpu className={className} />;
    case "visual_declutter":
      return <Wand2 className={className} />;
  }
}

export function renderOptionalModuleIcon(
  icon: OptionalModuleCatalogItem["icon"],
  className = "w-4 h-4"
) {
  switch (icon) {
    case "zotero":
      return <BookOpen className={className} />;
    case "mineru":
      return <FileSearch className={className} />;
    case "deepseek":
      return <Sparkles className={className} />;
    case "compute_ops":
      return <Cpu className={className} />;
    case "libreoffice":
      return <FileText className={className} />;
    case "fastembed":
      return <Search className={className} />;
  }
}

interface WizardDirEntry {
  normKey: string;
  path: string;
  name: string;
  source: "antigravity" | "codex" | "dsh" | "custom" | string;
  exists: boolean;
  file_count_est: number;
  detected_markers: string[];
  already_indexed: boolean;
  isExistingWorkspace?: boolean;
  coveredByExistingRoot?: boolean;
  existingDomain?: string;
  suggested_group: string;
  selected: boolean;
  group_id: string;
  isCustomAdded?: boolean;
}

interface WizardGroupDraft {
  id: string;
  name: string;
  color: string;
  domain: string;
}

export interface OnboardingWizardProps {
  open: boolean;
  theme: ThemeMode;
  initialStatus?: OnboardingStatusResponse | null;
  onClose: () => void;
  onConfigured: (res: OnboardingConfigureResponse) => Promise<void> | void;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

const GROUP_COLORS = [
  "#0ea5a4",
  "#3b82f6",
  "#10b981",
  "#f59e0b",
  "#8b5cf6",
  "#ec4899",
];

const DEFAULT_GROUPS: WizardGroupDraft[] = [
  { id: "general", name: "通用开发", color: "#0ea5a4", domain: "general" },
  { id: "research", name: "科研课题", color: "#3b82f6", domain: "research" },
];

const MARKER_LABELS: Record<string, string> = {
  git: "Git",
  python: "Python",
  node: "Node",
  rust: "Rust",
  web: "Web",
  docs: "文档",
  research: "科研",
};

const SOURCE_LABELS: Record<string, string> = {
  antigravity: "Antigravity",
  codex: "Codex",
  dsh: "DSH",
  custom: "本地目录",
};

const SOURCE_BADGE_CLS: Record<string, string> = {
  antigravity:
    "bg-teal-500/12 text-teal-700 [.dark_&]:text-teal-300 border border-teal-500/30",
  codex:
    "bg-sky-500/12 text-sky-700 [.dark_&]:text-sky-300 border border-sky-500/30",
  dsh:
    "bg-violet-500/12 text-violet-700 [.dark_&]:text-violet-300 border border-violet-500/30",
  custom:
    "bg-slate-500/12 text-slate-700 [.dark_&]:text-slate-300 border border-slate-500/30",
};

const STEP_META: Array<{ id: 1 | 2 | 3 | 4; label: string }> = [
  { id: 1, label: "选择目录" },
  { id: 2, label: "组织方式" },
  { id: 3, label: "可选模块与配套 Skill" },
  { id: 4, label: "生成提示词" },
];

function normalizePathKey(rawPath: string): string {
  return rawPath.trim().replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
}

function extractFolderName(rawPath: string): string {
  const cleaned = rawPath.trim().replace(/[\\/]+$/, "");
  if (!cleaned) return "未命名目录";
  const parts = cleaned.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || cleaned;
}

function slugifyGroupId(name: string, existingIds: Set<string>): string {
  const ascii = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const base = ascii || `group-${existingIds.size + 1}`;
  let candidate = base;
  let seq = 2;
  while (existingIds.has(candidate)) {
    candidate = `${base}-${seq}`;
    seq += 1;
  }
  return candidate;
}

function resolveInitialGroupId(
  suggested: string | undefined,
  groups: WizardGroupDraft[]
): string {
  if (suggested) {
    const exact = groups.find((g) => g.id === suggested || g.domain === suggested);
    if (exact) return exact.id;
  }
  return groups[0]?.id ?? "general";
}

export function OnboardingWizard({
  open,
  theme,
  initialStatus,
  onClose,
  onConfigured,
  onNotify,
}: OnboardingWizardProps) {
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);
  const [discoverData, setDiscoverData] = useState<OnboardingDiscoverResponse | null>(null);

  const [entries, setEntries] = useState<WizardDirEntry[]>([]);
  const [sourceFilter, setSourceFilter] = useState<string>("all");
  const [dirSearch, setDirSearch] = useState("");
  const [manualPath, setManualPath] = useState("");
  const [browsingFolder, setBrowsingFolder] = useState(false);

  const [mode, setMode] = useState<"unified" | "grouped">("unified");
  const [groups, setGroups] = useState<WizardGroupDraft[]>(DEFAULT_GROUPS);
  const [newGroupName, setNewGroupName] = useState("");
  const [newGroupDomain, setNewGroupDomain] = useState<string>("general");
  const userTouchedModeRef = useRef(false);

  const [optionalModules, setOptionalModules] = useState<OptionalModulesConfig>({
    ...DEFAULT_OPTIONAL_MODULES,
  });
  const [optionalSkills, setOptionalSkills] = useState<OptionalSkillsConfig>({
    ...DEFAULT_OPTIONAL_SKILLS,
  });

  const [promptLang, setPromptLang] = useState<"zh" | "en">("zh");
  const [promptResult, setPromptResult] = useState<OnboardingPromptResult | null>(null);
  const [loadingPrompt, setLoadingPrompt] = useState(false);
  const [promptError, setPromptError] = useState<string | null>(null);
  const [savingConfig, setSavingConfig] = useState(false);
  const [savedResult, setSavedResult] = useState<OnboardingConfigureResponse | null>(null);
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const lastPromptKeyRef = useRef<string>("");
  const promptReqSeqRef = useRef<number>(0);

  const hydrateFromStatus = useCallback(
    (status: OnboardingStatusResponse | null | undefined): WizardGroupDraft[] => {
      const existingGroups = status?.workspace_groups?.groups ?? [];
      const nextGroups: WizardGroupDraft[] =
        existingGroups.length > 0
          ? existingGroups.map((g, idx) => ({
              id: g.id,
              name: g.name,
              color: g.color || GROUP_COLORS[idx % GROUP_COLORS.length],
              domain: g.domain || (g.id === "research" ? "research" : "general"),
            }))
          : DEFAULT_GROUPS;
      setGroups(nextGroups);
      setMode(status?.workspace_groups?.mode === "grouped" ? "grouped" : "unified");

      const isFresh =
        !status || (!status.onboarding_completed && (status.workspace_count ?? 0) === 0);
      if (isFresh) {
        setOptionalModules({ ...DEFAULT_OPTIONAL_MODULES });
        setOptionalSkills({ ...DEFAULT_OPTIONAL_SKILLS });
      } else {
        setOptionalModules({
          ...DEFAULT_OPTIONAL_MODULES,
          ...(status.optional_modules ?? {}),
        });
        setOptionalSkills({
          ...DEFAULT_OPTIONAL_SKILLS,
          ...(status.optional_skills ?? {}),
        });
      }
      return nextGroups;
    },
    []
  );

  const runDiscover = useCallback(
    async (activeGroups: WizardGroupDraft[]) => {
      setDiscovering(true);
      setDiscoverError(null);
      try {
        const res = await atlasApi.discoverOnboarding();
        setDiscoverData(res);

        const byKey = new Map<string, WizardDirEntry>();
        const existingRootKeys: string[] = [];
        const hasExisting = (res.existing_workspaces ?? []).length > 0;

        for (const ws of res.existing_workspaces ?? []) {
          const normKey = normalizePathKey(ws.root_path);
          if (!normKey || byKey.has(normKey)) continue;
          existingRootKeys.push(normKey);
          const gid = resolveInitialGroupId(ws.group_id || ws.domain, activeGroups);
          byKey.set(normKey, {
            normKey,
            path: ws.root_path,
            name: ws.label || extractFolderName(ws.root_path),
            source: "custom",
            exists: true,
            file_count_est: ws.file_count ?? 0,
            detected_markers: ws.domain === "research" ? ["research"] : [],
            already_indexed: true,
            isExistingWorkspace: true,
            existingDomain: ws.domain || "general",
            suggested_group: ws.group_id || ws.domain || "general",
            selected: true,
            group_id: gid,
          });
        }

        let autoCheckedFresh = 0;
        const freshSelectedKeys: string[] = [];
        for (const cand of res.candidates ?? []) {
          const normKey = normalizePathKey(cand.path);
          if (!normKey) continue;
          const existing = byKey.get(normKey);
          if (existing) {
            existing.source = cand.source || existing.source;
            existing.detected_markers =
              cand.detected_markers.length > 0
                ? cand.detected_markers
                : existing.detected_markers;
            existing.file_count_est = Math.max(
              existing.file_count_est,
              cand.file_count_est ?? 0
            );
            continue;
          }
          const coveredByExistingRoot = existingRootKeys.some((rootKey) =>
            normKey.startsWith(`${rootKey}/`)
          );
          const coveredByFreshSelected = freshSelectedKeys.some((selKey) =>
            normKey.startsWith(`${selKey}/`)
          );
          // When workspaces are already registered, pre-check ONLY the registered roots (never nested subdirs or unadded dirs).
          const shouldSelect =
            !hasExisting &&
            cand.exists &&
            !coveredByFreshSelected &&
            autoCheckedFresh < 8;
          if (shouldSelect) {
            autoCheckedFresh += 1;
            freshSelectedKeys.push(normKey);
          }
          const gid = resolveInitialGroupId(cand.suggested_group, activeGroups);
          byKey.set(normKey, {
            normKey,
            path: cand.path,
            name: cand.name || extractFolderName(cand.path),
            source: cand.source || "custom",
            exists: cand.exists,
            file_count_est: cand.file_count_est ?? 0,
            detected_markers: cand.detected_markers ?? [],
            already_indexed: Boolean(cand.already_indexed),
            coveredByExistingRoot,
            suggested_group: cand.suggested_group || "general",
            selected: shouldSelect,
            group_id: gid,
          });
        }

        setEntries((prev) => {
          const merged = new Map(byKey);
          // Preserve user-added custom folders on rescan
          for (const item of prev) {
            if (item.isCustomAdded && !merged.has(item.normKey)) {
              merged.set(item.normKey, item);
            }
          }
          return Array.from(merged.values());
        });
      } catch (err) {
        setDiscoverError(
          err instanceof Error ? err.message : "自动识别本地目录失败，可手动添加文件夹"
        );
      } finally {
        setDiscovering(false);
      }
    },
    []
  );

  // Initialize state and scan on open
  useEffect(() => {
    if (!open) return;
    setStep(1);
    setSourceFilter("all");
    setDirSearch("");
    setManualPath("");
    setPromptResult(null);
    setPromptError(null);
    setSavedResult(null);
    setCopiedPrompt(false);
    lastPromptKeyRef.current = "";
    userTouchedModeRef.current = false;

    let cancelled = false;
    void (async () => {
      const status =
        (await atlasApi.getOnboardingStatus().catch(() => null)) ??
        initialStatus ??
        null;
      if (cancelled) return;
      const activeGroups = hydrateFromStatus(status);
      await runDiscover(activeGroups);
    })();
    return () => {
      cancelled = true;
    };
  }, [open, initialStatus, hydrateFromStatus, runDiscover]);

  // Escape key closes modal
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const selectedEntries = useMemo(
    () => entries.filter((e) => e.selected),
    [entries]
  );

  const sourceCounts = useMemo(() => {
    const counts: Record<string, number> = {
      all: entries.length,
      antigravity: 0,
      codex: 0,
      dsh: 0,
      custom: 0,
    };
    for (const item of entries) {
      const key = item.source in counts ? item.source : "custom";
      counts[key] = (counts[key] ?? 0) + 1;
    }
    return counts;
  }, [entries]);

  const visibleEntries = useMemo(() => {
    const q = dirSearch.trim().toLowerCase();
    return entries.filter((item) => {
      if (sourceFilter !== "all") {
        const normalizedSource =
          item.source === "antigravity" || item.source === "codex" || item.source === "dsh"
            ? item.source
            : "custom";
        if (normalizedSource !== sourceFilter) return false;
      }
      if (q) {
        return (
          item.name.toLowerCase().includes(q) ||
          item.path.toLowerCase().includes(q) ||
          item.detected_markers.some((m) => m.toLowerCase().includes(q))
        );
      }
      return true;
    });
  }, [entries, sourceFilter, dirSearch]);

  const addManualOrPickedPath = useCallback(
    (rawPath: string) => {
      const trimmed = rawPath.trim().replace(/^["']|["']$/g, "");
      if (!trimmed) return;
      const normKey = normalizePathKey(trimmed);
      if (!normKey) return;

      const defaultGroupId = groups[0]?.id ?? "general";
      let alreadyExisted = false;

      setEntries((prev) => {
        const found = prev.find((item) => item.normKey === normKey);
        if (found) {
          alreadyExisted = true;
          return prev.map((item) =>
            item.normKey === normKey ? { ...item, selected: true } : item
          );
        }
        return [
          {
            normKey,
            path: trimmed,
            name: extractFolderName(trimmed),
            source: "custom",
            exists: true,
            file_count_est: 0,
            detected_markers: [],
            already_indexed: false,
            suggested_group: "general",
            selected: true,
            group_id: defaultGroupId,
            isCustomAdded: true,
          },
          ...prev,
        ];
      });

      onNotify(
        "success",
        alreadyExisted ? "已选中该目录" : "已添加目录",
        trimmed
      );
    },
    [groups, onNotify]
  );

  const handleBrowseFolder = async () => {
    setBrowsingFolder(true);
    try {
      const res = await atlasApi.browseOnboardingFolder();
      if (res?.path) {
        addManualOrPickedPath(res.path);
      }
    } catch (err) {
      onNotify(
        "warning",
        "未能打开系统文件夹选择框",
        err instanceof Error ? err.message : "可直接粘贴目录路径添加"
      );
    } finally {
      setBrowsingFolder(false);
    }
  };

  const handleAddManualSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!manualPath.trim()) return;
    addManualOrPickedPath(manualPath);
    setManualPath("");
  };

  const toggleEntry = (normKey: string) => {
    setEntries((prev) =>
      prev.map((item) =>
        item.normKey === normKey ? { ...item, selected: !item.selected } : item
      )
    );
    setSavedResult(null);
  };

  const removeCustomEntry = (normKey: string) => {
    setEntries((prev) => prev.filter((item) => item.normKey !== normKey));
    setSavedResult(null);
  };

  const existingSelectedCount = useMemo(
    () => selectedEntries.filter((e) => e.isExistingWorkspace || e.already_indexed).length,
    [selectedEntries]
  );

  const newlySelectedEntries = useMemo(
    () => selectedEntries.filter((e) => !e.isExistingWorkspace && !e.already_indexed),
    [selectedEntries]
  );

  const existingWorkspacesCount = useMemo(
    () => entries.filter((e) => e.isExistingWorkspace).length,
    [entries]
  );

  const shouldSuggestGrouped = useMemo(() => {
    if (selectedEntries.length < 2) return false;
    if (existingSelectedCount > 0 && newlySelectedEntries.length > 0) return true;
    const domains = new Set(
      selectedEntries.map((e) => e.existingDomain || e.suggested_group || "general")
    );
    return domains.size >= 2;
  }, [selectedEntries, existingSelectedCount, newlySelectedEntries.length]);

  const prepareStep2Grouping = useCallback(() => {
    if (userTouchedModeRef.current) return;
    if (!shouldSuggestGrouped) return;

    // When adding new workspace(s) alongside existing indexed workspace(s),
    // suggest independent grouped mode and offer a clean dedicated group for new DSH/general dirs.
    setMode("grouped");

    const hasNewDsh = newlySelectedEntries.some((e) => e.source === "dsh");
    if (hasNewDsh && !groups.some((g) => g.id === "dsh-workspace" || g.id === "dsh")) {
      const existingIds = new Set(groups.map((g) => g.id));
      const dshGroupId = slugifyGroupId("dsh-workspace", existingIds);
      const nextColor = GROUP_COLORS[groups.length % GROUP_COLORS.length];
      setGroups((prev) => [
        ...prev,
        { id: dshGroupId, name: "DSH 工作区", color: nextColor, domain: "general" },
      ]);
      setEntries((prev) =>
        prev.map((item) =>
          item.selected && !item.isExistingWorkspace && item.source === "dsh"
            ? { ...item, group_id: dshGroupId }
            : item
        )
      );
    }
  }, [shouldSuggestGrouped, newlySelectedEntries, groups]);

  const handleQuickCreateGroupForNewDirs = () => {
    if (newlySelectedEntries.length === 0) return;
    const hasDsh = newlySelectedEntries.some((e) => e.source === "dsh");
    const baseName = hasDsh
      ? "DSH 工作区"
      : newlySelectedEntries.length === 1
        ? newlySelectedEntries[0].name
        : "新增项目组";
    const existingIds = new Set(groups.map((g) => g.id));
    const newId = slugifyGroupId(hasDsh ? "dsh-workspace" : baseName, existingIds);
    const color = GROUP_COLORS[groups.length % GROUP_COLORS.length];
    setGroups((prev) => [...prev, { id: newId, name: baseName, color, domain: "general" }]);
    const newKeys = new Set(newlySelectedEntries.map((e) => e.normKey));
    setEntries((prev) =>
      prev.map((item) =>
        newKeys.has(item.normKey) ? { ...item, group_id: newId } : item
      )
    );
    setMode("grouped");
    userTouchedModeRef.current = true;
    setSavedResult(null);
    onNotify("success", `已创建独立分组「${baseName}」`, `已将 ${newlySelectedEntries.length} 个新增目录分配到该分组`);
  };

  const handleToggleAllVisible = (checked: boolean) => {
    const visibleKeys = new Set(visibleEntries.map((v) => v.normKey));
    setEntries((prev) =>
      prev.map((item) => {
        if (!visibleKeys.has(item.normKey)) return item;
        // Preserve already-indexed workspaces when bulk-unchecking candidate dirs
        if (!checked && item.isExistingWorkspace) return item;
        return { ...item, selected: checked };
      })
    );
    setSavedResult(null);
  };

  const handleAddGroup = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newGroupName.trim();
    if (!trimmed) return;
    const existingIds = new Set(groups.map((g) => g.id));
    const id = slugifyGroupId(trimmed, existingIds);
    const color = GROUP_COLORS[groups.length % GROUP_COLORS.length];
    setGroups((prev) => [...prev, { id, name: trimmed, color, domain: newGroupDomain }]);
    setNewGroupName("");
    setSavedResult(null);
  };

  const handleRenameGroup = (id: string, nextName: string) => {
    setGroups((prev) =>
      prev.map((g) => (g.id === id ? { ...g, name: nextName } : g))
    );
    setSavedResult(null);
  };

  const handleChangeGroupDomain = (id: string, nextDomain: string) => {
    setGroups((prev) =>
      prev.map((g) => (g.id === id ? { ...g, domain: nextDomain } : g))
    );
    setSavedResult(null);
  };

  const handleDeleteGroup = (id: string) => {
    if (groups.length <= 1) return;
    const remaining = groups.filter((g) => g.id !== id);
    const fallbackId = remaining[0].id;
    setGroups(remaining);
    setEntries((prev) =>
      prev.map((item) =>
        item.group_id === id ? { ...item, group_id: fallbackId } : item
      )
    );
    setSavedResult(null);
  };

  const handleAssignEntryGroup = (normKey: string, groupId: string) => {
    setEntries((prev) =>
      prev.map((item) =>
        item.normKey === normKey ? { ...item, group_id: groupId } : item
      )
    );
    setSavedResult(null);
  };

  const toggleOptionalModule = (key: OptionalModuleKey) => {
    const nextEnabled = !optionalModules[key];
    setOptionalModules((prev) => ({ ...prev, [key]: nextEnabled }));
    if (nextEnabled) {
      if (key === "zotero" || key === "mineru") {
        setOptionalSkills((prev) =>
          prev.paper_library ? prev : { ...prev, paper_library: true }
        );
      } else if (key === "compute_ops") {
        setOptionalSkills((prev) =>
          prev.compute_ops ? prev : { ...prev, compute_ops: true }
        );
      }
    }
    setSavedResult(null);
    setCopiedPrompt(false);
    lastPromptKeyRef.current = "";
  };

  const toggleOptionalSkill = (key: OptionalSkillKey) => {
    setOptionalSkills((prev) => ({ ...prev, [key]: !prev[key] }));
    setSavedResult(null);
    setCopiedPrompt(false);
    lastPromptKeyRef.current = "";
  };

  const applyOptionalModulePreset = (preset: "lightweight" | "all_on") => {
    const nextValue = preset === "all_on";
    setOptionalModules({
      mineru: nextValue,
      zotero: nextValue,
      deepseek: nextValue,
      compute_ops: nextValue,
      fastembed: nextValue,
      libreoffice: nextValue,
    });
    setOptionalSkills({
      paper_library: nextValue,
      compute_ops: nextValue,
      visual_declutter: nextValue,
    });
    setSavedResult(null);
    setCopiedPrompt(false);
    lastPromptKeyRef.current = "";
  };

  const buildPayload = useCallback((): OnboardingConfigureRequest => {
    const groupMap = new Map(groups.map((g) => [g.id, g]));
    const fallbackGroup = groups[0];
    return {
      selected_dirs: selectedEntries.map((entry) => {
        const assignedGroup =
          mode === "grouped"
            ? groupMap.get(entry.group_id) ?? fallbackGroup
            : undefined;
        const domain =
          assignedGroup?.domain ||
          entry.existingDomain ||
          (entry.suggested_group === "research" ? "research" : "general");
        return {
          path: entry.path,
          name: entry.name,
          source: entry.source,
          group_id: mode === "grouped" ? assignedGroup?.id : undefined,
          domain,
        };
      }),
      mode,
      groups:
        mode === "grouped"
          ? groups.map((g) => ({
              id: g.id,
              name: g.name.trim() || g.id,
              color: g.color,
              domain: g.domain,
            }))
          : [],
      optional_modules: { ...optionalModules },
      optional_skills: { ...optionalSkills },
      language: promptLang,
    };
  }, [groups, selectedEntries, mode, optionalModules, optionalSkills, promptLang]);

  const loadPromptPreview = useCallback(
    async (force = false) => {
      const payload = buildPayload();
      if (payload.selected_dirs.length === 0) return;
      const key = JSON.stringify(payload);
      if (!force && lastPromptKeyRef.current === key) return;
      const reqSeq = ++promptReqSeqRef.current;
      setLoadingPrompt(true);
      setPromptError(null);
      try {
        const res = await atlasApi.generateOnboardingPrompt(payload);
        if (promptReqSeqRef.current !== reqSeq) return;
        lastPromptKeyRef.current = key;
        setPromptResult(res);
      } catch (err) {
        if (promptReqSeqRef.current !== reqSeq) return;
        setPromptError(
          err instanceof Error ? err.message : "生成初始化提示词失败，请重试"
        );
      } finally {
        if (promptReqSeqRef.current === reqSeq) {
          setLoadingPrompt(false);
        }
      }
    },
    [buildPayload]
  );

  // Immediately keep Step 4 Agent Initialization Prompt synced when toggling Step 3 optional modules or entering Step 4
  useEffect(() => {
    if (!open) return;
    if (step === 4) {
      if (savedResult?.init_prompt) {
        setPromptResult(savedResult.init_prompt);
        return;
      }
      void loadPromptPreview(false);
      return;
    }
    if (step === 3 && selectedEntries.length > 0) {
      const timer = window.setTimeout(() => {
        void loadPromptPreview(false);
      }, 120);
      return () => window.clearTimeout(timer);
    }
  }, [open, step, savedResult, selectedEntries.length, loadPromptPreview]);

  const handleSaveAndApply = async () => {
    if (selectedEntries.length === 0) {
      onNotify("warning", "请先选择至少一个目录");
      return;
    }
    setSavingConfig(true);
    setPromptError(null);
    try {
      const payload = buildPayload();
      const res = await atlasApi.configureOnboarding(payload);
      setSavedResult(res);
      lastPromptKeyRef.current = JSON.stringify(payload);
      if (res.init_prompt) {
        setPromptResult(res.init_prompt);
      }
      onNotify(
        "success",
        "目录与扩展功能配置已保存",
        res.workspaces_added > 0
          ? `新增 ${res.workspaces_added} 个工作区，可复制下方提示词给 Agent 开始初始化`
          : "已更新工作区与分组配置"
      );
      await onConfigured(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "保存配置失败";
      setPromptError(msg);
      onNotify("error", "保存初始化配置失败", msg);
    } finally {
      setSavingConfig(false);
    }
  };

  const activePromptText =
    promptLang === "zh"
      ? promptResult?.prompt_zh || ""
      : promptResult?.prompt_en || "";

  const handleCopyPrompt = async () => {
    if (!activePromptText) return;
    const ok = await copyToClipboard(activePromptText);
    if (ok) {
      setCopiedPrompt(true);
      onNotify(
        "success",
        "已复制提示词",
        "直接粘贴给 Antigravity / Codex / DSH 等任意 Agent 即可开始初始化"
      );
      window.setTimeout(() => setCopiedPrompt(false), 3200);
    } else {
      onNotify("warning", "复制失败", "请手动选中文本框中的内容复制");
    }
  };

  const enabledModulesCount = useMemo(
    () => Object.values(optionalModules).filter(Boolean).length,
    [optionalModules]
  );

  const enabledSkillsCount = useMemo(
    () => Object.values(optionalSkills).filter(Boolean).length,
    [optionalSkills]
  );

  const enabledModuleTitles = useMemo(
    () =>
      OPTIONAL_MODULE_CATALOG.filter((m) => Boolean(optionalModules[m.key])).map(
        (m) => m.title
      ),
    [optionalModules]
  );

  const enabledSkillIds = useMemo(
    () =>
      OPTIONAL_SKILL_CATALOG.filter((s) => Boolean(optionalSkills[s.key])).map(
        (s) => s.skillId
      ),
    [optionalSkills]
  );

  const totalOptionalCount =
    OPTIONAL_MODULE_CATALOG.length + OPTIONAL_SKILL_CATALOG.length;
  const enabledOptionalTotal = enabledModulesCount + enabledSkillsCount;

  const isDark = theme === "dark";
  const dialogBg = isDark ? "#0F1622" : "#FFFFFF";
  const headerFooterBg = isDark ? "#131C2B" : "#F8FAFC";
  const cardBg = isDark ? "#151F2E" : "#F8FAFC";
  const inputBg = isDark ? "#0B111A" : "#FFFFFF";

  const canAdvanceFromStep1 = selectedEntries.length > 0;

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-[75] flex items-center justify-center p-4"
          data-testid="onboarding-wizard-modal"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/60 backdrop-blur-sm"
          />

          <motion.div
            role="dialog"
            aria-modal="true"
            aria-labelledby="onboarding-wizard-title"
            initial={{ opacity: 0, scale: 0.97, y: 10 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 10 }}
            transition={{ type: "spring", stiffness: 380, damping: 32 }}
            style={{ backgroundColor: dialogBg }}
            className="relative z-10 w-full max-w-3xl max-h-[88vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-[0_24px_72px_-12px_rgba(2,6,23,0.48)] flex flex-col overflow-hidden"
          >
            {/* Header */}
            <div
              style={{ backgroundColor: headerFooterBg }}
              className="shrink-0 px-5 py-3.5 border-b border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <div className="min-w-0">
                <h2
                  id="onboarding-wizard-title"
                  className="text-sm font-semibold text-[var(--atlas-ink)]"
                >
                  工作区初始化向导
                </h2>
                <p className="text-[11px] text-[var(--atlas-ink-muted)] mt-0.5">
                  选择需要纳入索引的本地项目目录，按需开启扩展功能并生成 Agent 初始化提示词。
                </p>
              </div>
              <IconActionBtn
                tooltipSide="bottom"
                icon={<X className="w-4 h-4" />}
                label="关闭"
                onClick={onClose}
              />
            </div>

            {/* Step Indicator Strip */}
            <div
              style={{ backgroundColor: dialogBg }}
              className="shrink-0 px-5 py-2.5 border-b border-[var(--atlas-border)] flex items-center gap-2 overflow-x-auto"
            >
              {STEP_META.map((item, idx) => {
                const isCurrent = step === item.id;
                const isPassed = step > item.id;
                const canClick =
                  item.id === 1 || (canAdvanceFromStep1 && item.id <= 4);
                return (
                  <div key={item.id} className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      disabled={!canClick}
                      onClick={() => {
                        if (!canClick) return;
                        if (item.id === 2 && step === 1) {
                          prepareStep2Grouping();
                        }
                        setStep(item.id);
                      }}
                      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs transition-colors ${
                        isCurrent
                          ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                          : isPassed
                            ? "text-emerald-700 [.dark_&]:text-emerald-300 hover:bg-[var(--atlas-surface-elevated)]"
                            : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] disabled:opacity-45"
                      }`}
                    >
                      <span
                        className={`w-4 h-4 rounded-full inline-flex items-center justify-center text-[10px] font-mono ${
                          isCurrent
                            ? "bg-[var(--atlas-accent)] text-white"
                            : isPassed
                              ? "bg-emerald-500 text-white"
                              : "border border-[var(--atlas-border-strong)]"
                        }`}
                      >
                        {isPassed ? <Check className="w-2.5 h-2.5" /> : item.id}
                      </span>
                      <span>
                        {item.id === 3
                          ? `${item.label} (${enabledOptionalTotal}/${totalOptionalCount})`
                          : item.label}
                      </span>
                    </button>
                    {idx < STEP_META.length - 1 && (
                      <span className="w-4 h-px bg-[var(--atlas-border-strong)]" />
                    )}
                  </div>
                );
              })}
            </div>

            {/* Scrollable Body */}
            <div className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto p-5 space-y-4">
              {/* STEP 1: Auto-Discover & Select Directories */}
              {step === 1 && (
                <div className="space-y-4">
                  {existingWorkspacesCount > 0 && (
                    <div className="rounded-[var(--atlas-radius-sm)] border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-800 [.dark_&]:text-emerald-200 flex items-center justify-between gap-2">
                      <span>
                        已保留当前 {existingWorkspacesCount} 个已登记工作区。继续勾选新目录将在原基础上增量添加，不会覆盖既有项目与分类。
                      </span>
                    </div>
                  )}

                  {/* Source Filter Strip + Rescan */}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {(
                        [
                          { id: "all", label: "全部" },
                          { id: "antigravity", label: "Antigravity" },
                          { id: "codex", label: "Codex" },
                          { id: "dsh", label: "DSH" },
                          { id: "custom", label: "本地目录" },
                        ] as const
                      ).map((src) => {
                        const count = sourceCounts[src.id] ?? 0;
                        const active = sourceFilter === src.id;
                        if (src.id !== "all" && count === 0 && !discoverData?.sources?.[src.id]?.detected) {
                          return null;
                        }
                        return (
                          <button
                            key={src.id}
                            type="button"
                            onClick={() => setSourceFilter(src.id)}
                            className={`px-2.5 py-1 rounded-full text-xs transition-colors ${
                              active
                                ? "bg-[var(--atlas-accent)] text-white font-medium"
                                : "border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                            }`}
                          >
                            {src.label} ({count})
                          </button>
                        );
                      })}
                    </div>

                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleToggleAllVisible(true)}
                        disabled={visibleEntries.length === 0}
                        className="px-2 py-1 rounded text-[11px] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] disabled:opacity-40"
                      >
                        全选当前
                      </button>
                      <button
                        type="button"
                        onClick={() => handleToggleAllVisible(false)}
                        disabled={visibleEntries.length === 0}
                        className="px-2 py-1 rounded text-[11px] text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] disabled:opacity-40"
                      >
                        取消全选
                      </button>
                      <IconActionBtn
                        size="xs"
                        icon={
                          <RefreshCw
                            className={`w-3.5 h-3.5 ${discovering ? "animate-spin" : ""}`}
                          />
                        }
                        label="重新扫描本地目录"
                        disabled={discovering}
                        onClick={() => void runDiscover(groups)}
                      />
                    </div>
                  </div>

                  {/* Add Local Folder Controls */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-3 space-y-2.5"
                  >
                    <form
                      onSubmit={handleAddManualSubmit}
                      className="flex flex-wrap items-center gap-2"
                    >
                      <button
                        type="button"
                        disabled={browsingFolder}
                        onClick={() => void handleBrowseFolder()}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90 disabled:opacity-50 shrink-0"
                      >
                        {browsingFolder ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <FolderOpen className="w-3.5 h-3.5" />
                        )}
                        选择本地文件夹
                      </button>

                      <input
                        type="text"
                        value={manualPath}
                        onChange={(e) => setManualPath(e.target.value)}
                        placeholder="或输入本地文件夹绝对路径，例如 ~/Projects/my-app"
                        aria-label="手动输入本地目录路径"
                        style={{ backgroundColor: inputBg }}
                        className="flex-1 min-w-[200px] px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      />

                      <button
                        type="submit"
                        disabled={!manualPath.trim()}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] disabled:opacity-45 shrink-0"
                      >
                        <FolderPlus className="w-3.5 h-3.5" />
                        添加目录
                      </button>
                    </form>

                    {entries.length > 6 && (
                      <div className="relative">
                        <Search className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" />
                        <input
                          type="text"
                          value={dirSearch}
                          onChange={(e) => setDirSearch(e.target.value)}
                          placeholder="筛选已发现的目录名称或路径..."
                          aria-label="筛选目录"
                          style={{ backgroundColor: inputBg }}
                          className="w-full pl-8 pr-3 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </div>
                    )}
                  </div>

                  {discoverError && (
                    <div className="rounded-[var(--atlas-radius-sm)] border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 [.dark_&]:text-amber-200">
                      {discoverError}
                    </div>
                  )}

                  {/* Discovered & Selected Directories List */}
                  {discovering && entries.length === 0 ? (
                    <div className="py-10 flex items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
                      <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)]" />
                      <span>正在自动识别 Codex、DSH、Antigravity 与现有工作区目录...</span>
                    </div>
                  ) : visibleEntries.length === 0 ? (
                    <div
                      style={{ backgroundColor: cardBg }}
                      className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-8 text-center text-xs text-[var(--atlas-ink-muted)]"
                    >
                      当前筛选下没有目录。可点击上方「选择本地文件夹」或手动粘贴路径添加。
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {visibleEntries.map((entry) => {
                        const sourceKey =
                          entry.source in SOURCE_LABELS ? entry.source : "custom";
                        const markerText = entry.detected_markers
                          .map((m) => MARKER_LABELS[m.toLowerCase()] ?? m)
                          .join(" · ");
                        const metaParts = [
                          entry.isExistingWorkspace
                            ? "已登记工作区 · 保留原分组"
                            : entry.coveredByExistingRoot
                              ? "已包含在已登记工作区"
                              : null,
                          markerText || null,
                          entry.file_count_est > 0
                            ? `约 ${formatNumber(entry.file_count_est)} 个文件`
                            : null,
                          !entry.isExistingWorkspace &&
                          !entry.coveredByExistingRoot &&
                          entry.already_indexed
                            ? "已索引"
                            : null,
                          !entry.exists ? "目录不存在" : null,
                        ].filter(Boolean);

                        return (
                          <div
                            key={entry.normKey}
                            style={{ backgroundColor: cardBg }}
                            className={`rounded-[var(--atlas-radius-md)] border p-3 flex items-start gap-3 transition-colors ${
                              entry.selected
                                ? "border-[var(--atlas-accent)]/60"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={entry.selected}
                              onChange={() => toggleEntry(entry.normKey)}
                              aria-label={`选择目录 ${entry.name}`}
                              className="mt-0.5 accent-[var(--atlas-accent)] w-4 h-4 shrink-0 cursor-pointer"
                            />
                            <div
                              onClick={() => toggleEntry(entry.normKey)}
                              className="flex-1 min-w-0 cursor-pointer space-y-1"
                            >
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-xs font-semibold text-[var(--atlas-ink)] truncate">
                                  {entry.name}
                                </span>
                                <span
                                  className={`px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 ${
                                    SOURCE_BADGE_CLS[sourceKey]
                                  }`}
                                >
                                  {SOURCE_LABELS[sourceKey]}
                                </span>
                              </div>
                              <div
                                className="font-mono text-[11px] text-[var(--atlas-ink-secondary)] truncate"
                                title={entry.path}
                              >
                                {entry.path}
                              </div>
                              {metaParts.length > 0 && (
                                <div className="text-[11px] text-[var(--atlas-ink-muted)] tabular-nums">
                                  {metaParts.join(" · ")}
                                </div>
                              )}
                            </div>
                            {entry.isCustomAdded && (
                              <IconActionBtn
                                size="xs"
                                icon={<Trash2 className="w-3.5 h-3.5" />}
                                label="移除目录"
                                onClick={() => removeCustomEntry(entry.normKey)}
                              />
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* STEP 2: Organization Mode (Unified vs Grouped) */}
              {step === 2 && (
                <div className="space-y-4">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <button
                      type="button"
                      onClick={() => {
                        userTouchedModeRef.current = true;
                        setMode("unified");
                        setSavedResult(null);
                      }}
                      style={{ backgroundColor: cardBg }}
                      className={`text-left rounded-[var(--atlas-radius-md)] border p-4 space-y-2 transition-colors ${
                        mode === "unified"
                          ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/50"
                          : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--atlas-ink)]">
                          <Layers className="w-4 h-4 text-[var(--atlas-accent)]" />
                          全部统一管理
                        </span>
                        <span
                          className={`w-4 h-4 rounded-full border flex items-center justify-center ${
                            mode === "unified"
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent)] text-white"
                              : "border-[var(--atlas-border-strong)]"
                          }`}
                        >
                          {mode === "unified" && <Check className="w-2.5 h-2.5" />}
                        </span>
                      </div>
                      <p className="text-xs text-[var(--atlas-ink-muted)] leading-relaxed">
                        所有选中的目录合并在同一个图谱与搜索空间内，适合日常统一查看与检索。
                      </p>
                    </button>

                    <button
                      type="button"
                      onClick={() => {
                        userTouchedModeRef.current = true;
                        setMode("grouped");
                        setSavedResult(null);
                      }}
                      style={{ backgroundColor: cardBg }}
                      className={`text-left rounded-[var(--atlas-radius-md)] border p-4 space-y-2 transition-colors ${
                        mode === "grouped"
                          ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/50"
                          : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--atlas-ink)]">
                          <LayoutGrid className="w-4 h-4 text-sky-600 [.dark_&]:text-sky-400" />
                          分组独立管理
                        </span>
                        <span
                          className={`w-4 h-4 rounded-full border flex items-center justify-center ${
                            mode === "grouped"
                              ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent)] text-white"
                              : "border-[var(--atlas-border-strong)]"
                          }`}
                        >
                          {mode === "grouped" && <Check className="w-2.5 h-2.5" />}
                        </span>
                      </div>
                      <p className="text-xs text-[var(--atlas-ink-muted)] leading-relaxed">
                        按用途划分独立分组（如科研课题、DSH 工作区），各分组项目图谱与列表互不混杂，也可按需合并查看。
                      </p>
                    </button>
                  </div>

                  {mode === "grouped" && (
                    <div className="space-y-4">
                      {/* Manage Groups */}
                      <div
                        style={{ backgroundColor: cardBg }}
                        className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                            管理分组 ({groups.length})
                          </div>
                          {newlySelectedEntries.length > 0 && (
                            <button
                              type="button"
                              onClick={handleQuickCreateGroupForNewDirs}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-[11px] font-medium border border-[var(--atlas-accent)]/60 bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90"
                            >
                              <Plus className="w-3 h-3" />
                              为新增目录新建独立分组
                            </button>
                          )}
                        </div>

                        <div className="space-y-2">
                          {groups.map((grp) => (
                            <div
                              key={grp.id}
                              className="flex flex-wrap items-center gap-2"
                            >
                              <span
                                className="w-3 h-3 rounded-full shrink-0"
                                style={{ backgroundColor: grp.color }}
                              />
                              <input
                                type="text"
                                value={grp.name}
                                onChange={(e) => handleRenameGroup(grp.id, e.target.value)}
                                aria-label={`分组名称 ${grp.name}`}
                                style={{ backgroundColor: inputBg }}
                                className="flex-1 min-w-[140px] px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                              />
                              <select
                                value={grp.domain}
                                onChange={(e) =>
                                  handleChangeGroupDomain(grp.id, e.target.value)
                                }
                                aria-label={`分组类型 ${grp.name}`}
                                style={{ backgroundColor: inputBg }}
                                className="px-2 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)]"
                              >
                                <option value="general">通用项目</option>
                                <option value="research">科研课题</option>
                                <option value="coursework">课程资料</option>
                                <option value="infra">工具与基建</option>
                              </select>
                              <IconActionBtn
                                size="xs"
                                icon={<Trash2 className="w-3.5 h-3.5" />}
                                label="删除分组"
                                disabled={groups.length <= 1}
                                onClick={() => handleDeleteGroup(grp.id)}
                              />
                            </div>
                          ))}
                        </div>

                        <form
                          onSubmit={handleAddGroup}
                          className="pt-2 border-t border-[var(--atlas-border)] flex flex-wrap items-center gap-2"
                        >
                          <input
                            type="text"
                            value={newGroupName}
                            onChange={(e) => setNewGroupName(e.target.value)}
                            placeholder="新分组名称，例如：个人工具、课程实验"
                            aria-label="新分组名称"
                            style={{ backgroundColor: inputBg }}
                            className="flex-1 min-w-[160px] px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                          />
                          <select
                            value={newGroupDomain}
                            onChange={(e) => setNewGroupDomain(e.target.value)}
                            aria-label="新分组类型"
                            style={{ backgroundColor: inputBg }}
                            className="px-2 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)]"
                          >
                            <option value="general">通用项目</option>
                            <option value="research">科研课题</option>
                            <option value="coursework">课程资料</option>
                            <option value="infra">工具与基建</option>
                          </select>
                          <button
                            type="submit"
                            disabled={!newGroupName.trim()}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90 disabled:opacity-45"
                          >
                            <Plus className="w-3.5 h-3.5" />
                            新建分组
                          </button>
                        </form>
                      </div>

                      {/* Assign Directories to Groups */}
                      <div
                        style={{ backgroundColor: cardBg }}
                        className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-2.5"
                      >
                        <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                          分配已选目录到分组 ({selectedEntries.length})
                        </div>
                        <div className="space-y-2">
                          {selectedEntries.map((entry) => (
                            <div
                              key={entry.normKey}
                              className="flex flex-wrap items-center justify-between gap-2 py-1.5 border-b border-[var(--atlas-border)]/60 last:border-b-0"
                            >
                              <div className="min-w-0 flex-1">
                                <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--atlas-ink)] truncate">
                                  <span className="truncate">{entry.name}</span>
                                  <span className="text-[10.5px] font-normal text-[var(--atlas-ink-muted)] shrink-0">
                                    {entry.isExistingWorkspace ? "· 已登记" : "· 新增"}
                                  </span>
                                </div>
                                <div
                                  className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] truncate"
                                  title={entry.path}
                                >
                                  {entry.path}
                                </div>
                              </div>
                              <select
                                value={
                                  groups.some((g) => g.id === entry.group_id)
                                    ? entry.group_id
                                    : groups[0]?.id ?? "general"
                                }
                                onChange={(e) =>
                                  handleAssignEntryGroup(entry.normKey, e.target.value)
                                }
                                aria-label={`为 ${entry.name} 选择分组`}
                                style={{ backgroundColor: inputBg }}
                                className="px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)] shrink-0"
                              >
                                {groups.map((grp) => (
                                  <option key={grp.id} value={grp.id}>
                                    {grp.name || grp.id}
                                  </option>
                                ))}
                              </select>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* STEP 3: Optional Modules & Companion Skills (Default-Off Directly Checkable Cards + Presets) */}
              {step === 3 && (
                <div className="space-y-4" data-testid="onboarding-optional-modules-step">
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2.5"
                  >
                    <div className="text-xs text-[var(--atlas-ink-secondary)]">
                      以下扩展功能与配套 Skill 均<strong className="text-[var(--atlas-ink)]">默认关闭</strong>，仅安装你勾选的项目
                      <span className="ml-1.5 font-mono text-[11px] text-[var(--atlas-ink-muted)] tabular-nums">
                        （模块 {enabledModulesCount}/{OPTIONAL_MODULE_CATALOG.length} · Skill {enabledSkillsCount}/{OPTIONAL_SKILL_CATALOG.length}）
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => applyOptionalModulePreset("lightweight")}
                        className={`px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs transition-colors border ${
                          enabledOptionalTotal === 0
                            ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                            : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        轻量默认（全部关闭）
                      </button>
                      <button
                        type="button"
                        onClick={() => applyOptionalModulePreset("all_on")}
                        className={`px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs transition-colors border ${
                          enabledOptionalTotal === totalOptionalCount
                            ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                            : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        全部开启
                      </button>
                    </div>
                  </div>

                  {/* Section A: Optional Functional Modules */}
                  <div className="space-y-2">
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      可选功能模块（{enabledModulesCount}/{OPTIONAL_MODULE_CATALOG.length}）
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      {OPTIONAL_MODULE_CATALOG.map((mod) => {
                        const enabled = Boolean(optionalModules[mod.key]);
                        return (
                          <label
                            key={mod.key}
                            htmlFor={`onboarding-mod-${mod.key}`}
                            style={{ backgroundColor: cardBg }}
                            className={`cursor-pointer select-none rounded-[var(--atlas-radius-md)] border p-3.5 flex items-start gap-3 transition-colors ${
                              enabled
                                ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/35"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                            }`}
                          >
                            <input
                              id={`onboarding-mod-${mod.key}`}
                              type="checkbox"
                              checked={enabled}
                              onChange={() => toggleOptionalModule(mod.key)}
                              className="mt-0.5 accent-[var(--atlas-accent)] w-4 h-4 shrink-0 cursor-pointer"
                            />

                            <div className="flex-1 min-w-0 space-y-1.5">
                              <div className="flex items-center justify-between gap-2">
                                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-ink)] min-w-0">
                                  <span
                                    className={
                                      enabled
                                        ? "text-[var(--atlas-accent)] shrink-0"
                                        : "text-[var(--atlas-ink-muted)] shrink-0"
                                    }
                                  >
                                    {renderOptionalModuleIcon(mod.icon, "w-4 h-4")}
                                  </span>
                                  <span className="truncate">{mod.title}</span>
                                </span>

                                <span
                                  className={`px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 ${
                                    enabled
                                      ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                                      : "bg-slate-500/10 text-slate-600 [.dark_&]:text-slate-400"
                                  }`}
                                >
                                  {enabled ? "已开启" : "默认关闭"}
                                </span>
                              </div>

                              <p className="text-[11.5px] text-[var(--atlas-ink-secondary)] leading-relaxed">
                                {mod.description}
                              </p>

                              <div className="text-[10.5px] text-[var(--atlas-ink-muted)] leading-snug space-y-0.5">
                                <div>资源与依赖：{mod.dependencyHint}</div>
                                {mod.companionSkillId && (
                                  <div className="font-mono text-[10px] text-[var(--atlas-ink-secondary)]">
                                    配套 Skill: {mod.companionSkillId}
                                  </div>
                                )}
                              </div>
                            </div>
                          </label>
                        );
                      })}
                    </div>
                  </div>

                  {/* Section B: Optional Companion Agent Skills */}
                  <div className="space-y-2 pt-1">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                        配套可选 Skill（{enabledSkillsCount}/{OPTIONAL_SKILL_CATALOG.length}）
                      </span>
                      <span className="text-[11px] text-[var(--atlas-ink-muted)]">
                        默认仅安装核心 research-atlas，未勾选的配套 Skill 不会注入 Agent。
                      </span>
                    </div>

                    <div className="grid grid-cols-1 gap-2.5">
                      {OPTIONAL_SKILL_CATALOG.map((sk) => {
                        const enabled = Boolean(optionalSkills[sk.key]);
                        return (
                          <label
                            key={sk.key}
                            htmlFor={`onboarding-skill-${sk.key}`}
                            style={{ backgroundColor: cardBg }}
                            className={`cursor-pointer select-none rounded-[var(--atlas-radius-md)] border p-3 flex items-start gap-3 transition-colors ${
                              enabled
                                ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/35"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                            }`}
                          >
                            <input
                              id={`onboarding-skill-${sk.key}`}
                              type="checkbox"
                              checked={enabled}
                              onChange={() => toggleOptionalSkill(sk.key)}
                              className="mt-0.5 accent-[var(--atlas-accent)] w-4 h-4 shrink-0 cursor-pointer"
                            />

                            <div className="flex-1 min-w-0 space-y-1">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-ink)] min-w-0">
                                  <span
                                    className={
                                      enabled
                                        ? "text-[var(--atlas-accent)] shrink-0"
                                        : "text-[var(--atlas-ink-muted)] shrink-0"
                                    }
                                  >
                                    {renderOptionalSkillIcon(sk.icon, "w-4 h-4")}
                                  </span>
                                  <span>
                                    {sk.title} ({sk.skillId})
                                  </span>
                                </span>

                                <span
                                  className={`px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 ${
                                    enabled
                                      ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                                      : "bg-slate-500/10 text-slate-600 [.dark_&]:text-slate-400"
                                  }`}
                                >
                                  {enabled ? "已开启" : "默认关闭"}
                                </span>
                              </div>

                              <p className="text-[11.5px] text-[var(--atlas-ink-secondary)] leading-relaxed">
                                {sk.description}
                              </p>

                              <div className="text-[10.5px] text-[var(--atlas-ink-muted)]">
                                {sk.linkedHint}
                              </div>
                            </div>
                          </label>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}

              {/* STEP 4: Save & Copy Agent Initialization Prompt */}
              {step === 4 && (
                <div className="space-y-4">
                  {/* Compact Configuration Summary */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-3.5 space-y-2 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="flex flex-wrap items-center gap-2 text-[var(--atlas-ink-secondary)] tabular-nums">
                        <span>
                          已选 <strong className="text-[var(--atlas-ink)]">{selectedEntries.length}</strong> 个目录
                        </span>
                        <span className="text-[var(--atlas-ink-muted)]">·</span>
                        <span>
                          {mode === "grouped"
                            ? `分组独立管理（${groups.length} 组）`
                            : "全部统一管理"}
                        </span>
                        <span className="text-[var(--atlas-ink-muted)]">·</span>
                        <span>
                          {enabledOptionalTotal > 0
                            ? `可选模块 ${enabledModulesCount} 项 · 配套 Skill ${enabledSkillsCount} 项`
                            : "全部保持关闭（轻量默认）"}
                        </span>
                      </div>

                      {savedResult ? (
                        <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-700 [.dark_&]:text-emerald-300">
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          配置已保存
                        </span>
                      ) : (
                        <button
                          type="button"
                          disabled={savingConfig || selectedEntries.length === 0}
                          onClick={() => void handleSaveAndApply()}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                        >
                          {savingConfig && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                          保存配置并应用
                        </button>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-[var(--atlas-border)]/70 text-[11px] text-[var(--atlas-ink-muted)]">
                      <div className="min-w-0 space-y-0.5">
                        <div className="truncate">
                          {enabledModuleTitles.length > 0
                            ? `已启用模块：${enabledModuleTitles.join("、")}`
                            : "已启用模块：无（仅使用核心浏览与本地全文搜索）"}
                        </div>
                        <div className="truncate font-mono text-[10.5px]">
                          {enabledSkillIds.length > 0
                            ? `配套 Skill：research-atlas + ${enabledSkillIds.join(", ")}`
                            : "配套 Skill：仅核心 research-atlas（不安装额外可选 Skill）"}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => setStep(3)}
                        className="text-[var(--atlas-accent)] hover:underline shrink-0"
                      >
                        调整勾选
                      </button>
                    </div>
                  </div>

                  {/* Prompt Toolbar + Copy Action */}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="inline-flex rounded-full p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-xs">
                      <button
                        type="button"
                        onClick={() => setPromptLang("zh")}
                        className={`px-3 py-1 rounded-full transition-colors ${
                          promptLang === "zh"
                            ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs"
                            : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        中文
                      </button>
                      <button
                        type="button"
                        onClick={() => setPromptLang("en")}
                        className={`px-3 py-1 rounded-full transition-colors ${
                          promptLang === "en"
                            ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs"
                            : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                        }`}
                      >
                        English
                      </button>
                    </div>

                    <div className="flex items-center gap-2">
                      <IconActionBtn
                        size="xs"
                        icon={
                          <RefreshCw
                            className={`w-3.5 h-3.5 ${loadingPrompt ? "animate-spin" : ""}`}
                          />
                        }
                        label="重新生成提示词"
                        disabled={loadingPrompt}
                        onClick={() => void loadPromptPreview(true)}
                      />
                      <button
                        type="button"
                        disabled={!activePromptText}
                        onClick={() => void handleCopyPrompt()}
                        className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold transition-colors disabled:opacity-45 ${
                          copiedPrompt
                            ? "bg-emerald-600 text-white"
                            : "bg-[var(--atlas-accent)] text-white hover:opacity-90"
                        }`}
                      >
                        {copiedPrompt ? (
                          <Check className="w-3.5 h-3.5" />
                        ) : (
                          <Copy className="w-3.5 h-3.5" />
                        )}
                        {copiedPrompt ? "已复制提示词" : "一键复制提示词"}
                      </button>
                    </div>
                  </div>

                  {copiedPrompt && (
                    <div className="rounded-[var(--atlas-radius-sm)] border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-800 [.dark_&]:text-emerald-200">
                      已复制！直接粘贴给 Antigravity / Codex / DSH 等任意 Agent 即可开始初始化。
                      {!savedResult && "（如需将上述目录与分组写入本机配置，请点击“保存配置并应用”。）"}
                    </div>
                  )}

                  {promptError && (
                    <div className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] px-3 py-2 text-xs text-[var(--atlas-danger)]">
                      {promptError}
                    </div>
                  )}

                  {/* Scrollable Prompt Box */}
                  <div
                    style={{ backgroundColor: inputBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border-strong)] overflow-hidden"
                  >
                    {loadingPrompt && !activePromptText ? (
                      <div className="p-8 flex items-center justify-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
                        <Loader2 className="w-4 h-4 animate-spin text-[var(--atlas-accent)]" />
                        <span>正在生成 Agent 初始化提示词...</span>
                      </div>
                    ) : (
                      <pre className="atlas-thin-scroll p-4 max-h-[320px] overflow-y-auto whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-[var(--atlas-ink)]">
                        {activePromptText || "暂无提示词内容，请先点击上一步选择至少一个目录。"}
                      </pre>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Footer */}
            <div
              style={{ backgroundColor: headerFooterBg }}
              className="shrink-0 px-5 py-3 border-t border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <div className="flex items-center gap-2">
                {step > 1 ? (
                  <button
                    type="button"
                    onClick={() => setStep((s) => (s > 1 ? ((s - 1) as 1 | 2 | 3 | 4) : 1))}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] transition-colors"
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                    上一步
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={onClose}
                    className="px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] transition-colors"
                  >
                    稍后再说
                  </button>
                )}
                {step === 1 && (
                  <span className="text-xs text-[var(--atlas-ink-muted)] tabular-nums">
                    {selectedEntries.length > 0
                      ? `已选 ${selectedEntries.length} 个目录`
                      : "请至少选择一个目录"}
                  </span>
                )}
              </div>

              <div className="flex items-center gap-2">
                {step < 4 ? (
                  <button
                    type="button"
                    disabled={step === 1 && !canAdvanceFromStep1}
                    onClick={() => {
                      if (step === 1) {
                        prepareStep2Grouping();
                      }
                      setStep((s) => (s < 4 ? ((s + 1) as 1 | 2 | 3 | 4) : 4));
                    }}
                    className="inline-flex items-center gap-1 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-45"
                  >
                    <span>{step === 3 ? "下一步：生成提示词" : "下一步"}</span>
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                ) : (
                  <>
                    {!savedResult ? (
                      <>
                        <button
                          type="button"
                          onClick={onClose}
                          className="px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] transition-colors"
                        >
                          暂不保存关闭
                        </button>
                        <button
                          type="button"
                          disabled={savingConfig || selectedEntries.length === 0}
                          onClick={() => void handleSaveAndApply()}
                          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                        >
                          {savingConfig && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                          保存配置并应用
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 transition-colors"
                      >
                        完成
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
