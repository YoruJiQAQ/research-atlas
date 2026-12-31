import { useCallback, useEffect, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  BookOpen,
  CheckCircle2,
  Database,
  FolderCog,
  FolderPlus,
  HardDrive,
  Loader2,
  Lock,
  Moon,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  Sun,
  WifiOff,
  X,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { ChubbyWhaleIcon, IconActionBtn, UsageHelpPopover } from "./TactileUI";
import {
  DEFAULT_OPTIONAL_MODULES,
  DEFAULT_OPTIONAL_SKILLS,
  OPTIONAL_MODULE_CATALOG,
  OPTIONAL_SKILL_CATALOG,
  renderOptionalModuleIcon,
  renderOptionalSkillIcon,
} from "./OnboardingWizard";
import { formatBytes, formatDateTime, formatLatency, formatNumber } from "../lib/format";
import type {
  DeepSeekTestResponse,
  DomainKind,
  HealthResponse,
  IndexStatusResponse,
  OptionalModuleKey,
  OptionalModulesConfig,
  OptionalSkillKey,
  OptionalSkillsConfig,
  PaperLibraryStatusResponse,
  PaperMineruTier,
  PaperParserMode,
  SettingsPublicResponse,
  SiliconFlowTestResponse,
  WorkspaceKind,
  WorkspaceRecord,
} from "../types/atlas";
import type { SettingsTab, ThemeMode } from "../types/ui";

interface SettingsModalProps {
  open: boolean;
  initialTab: SettingsTab;
  theme: ThemeMode;
  health: HealthResponse | null;
  workspaces: WorkspaceRecord[];
  onClose: () => void;
  onThemeChange: (theme: ThemeMode) => void;
  onOpenOnboarding?: () => void;
  onSettingsUpdated?: () => Promise<void> | void;
  onWorkspacesUpdated: () => Promise<void>;
  onIndexCompleted: () => Promise<void>;
  onNotify: (tone: "info" | "success" | "warning" | "error", title: string, detail?: string) => void;
}

const WORKSPACE_KIND_LABELS: Record<WorkspaceKind, string> = {
  corpus: "主工作区文件夹",
  external_corpus: "外部资料文件夹",
  agent_antigravity: "Antigravity 对话记录",
  agent_codex: "Codex 对话记录",
  reference_zotero: "Zotero 文献库",
};

const WORKSPACE_DOMAIN_LABELS: Record<DomainKind, string> = {
  general: "通用项目",
  research: "科研",
  infra: "基建",
  coursework: "课程",
  personal: "个人",
  hobby: "兴趣",
};

function renderWorkspaceMetrics(ws: WorkspaceRecord): string {
  if (ws.kind === "agent_antigravity" || ws.kind === "agent_codex") {
    if (ws.total_bytes > 0) {
      return `实时会话库 · ${formatBytes(ws.total_bytes)} · 上次同步 ${formatDateTime(ws.last_indexed_at)}`;
    }
    return `实时会话库 · 上次同步 ${formatDateTime(ws.last_indexed_at)}`;
  }
  if (ws.kind === "reference_zotero") {
    if (ws.file_count === 0 && ws.total_bytes === 0) {
      return "未检测到本地文献库或 Zotero 桌面端锁定中（安全跳过）";
    }
    return `${formatNumber(ws.file_count)} 条文献 · ${formatBytes(ws.total_bytes)}`;
  }
  return `${formatNumber(ws.file_count)} 文件 · ${formatBytes(ws.total_bytes)} · 上次索引 ${formatDateTime(ws.last_indexed_at)}`;
}

export function SettingsModal({
  open,
  initialTab,
  theme,
  health,
  workspaces,
  onClose,
  onThemeChange,
  onOpenOnboarding,
  onSettingsUpdated,
  onWorkspacesUpdated,
  onIndexCompleted,
  onNotify,
}: SettingsModalProps) {
  const [tab, setTab] = useState<SettingsTab>(initialTab);
  const [settings, setSettings] = useState<SettingsPublicResponse | null>(null);
  const [loadingSettings, setLoadingSettings] = useState(false);

  // Editable DeepSeek / search settings (Model locked to deepseek-flash!)
  const LOCKED_DEEPSEEK_MODEL = "deepseek-flash";
  const [baseUrl, setBaseUrl] = useState("https://api.deepseek.com");
  const [timeoutS, setTimeoutS] = useState(20);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [offlineMode, setOfflineMode] = useState(false);
  const [enableOcr, setEnableOcr] = useState(false);
  const [enableEmbeddings, setEnableEmbeddings] = useState(false);
  const [optionalModules, setOptionalModules] = useState<OptionalModulesConfig>({
    ...DEFAULT_OPTIONAL_MODULES,
  });
  const [optionalSkills, setOptionalSkills] = useState<OptionalSkillsConfig>({
    ...DEFAULT_OPTIONAL_SKILLS,
  });
  const [saving, setSaving] = useState(false);

  // DeepSeek test result
  const [testingDs, setTestingDs] = useState(false);
  const [dsTestResult, setDsTestResult] = useState<DeepSeekTestResponse | null>(null);

  // Paper Library (Zotero + SiliconFlow + Agent Defaults) settings
  const [paperZoteroHome, setPaperZoteroHome] = useState("");
  const [paperParser, setPaperParser] = useState<PaperParserMode>("auto");
  const [paperMineruTier, setPaperMineruTier] = useState<PaperMineruTier>("standard");
  const [sfBaseUrl, setSfBaseUrl] = useState("https://api.siliconflow.cn/v1");
  const [sfApiKeyInput, setSfApiKeyInput] = useState("");
  const [paperEmbedModel, setPaperEmbedModel] = useState("Qwen/Qwen3-Embedding-8B");
  const [paperRerankModel, setPaperRerankModel] = useState("Qwen/Qwen3-Reranker-0.6B");
  const [paperEnableRerank, setPaperEnableRerank] = useState(true);
  const [paperMaxPerPaper, setPaperMaxPerPaper] = useState(2);
  const [paperIncludeRefs, setPaperIncludeRefs] = useState(false);
  const [paperIncludeMineruParse, setPaperIncludeMineruParse] = useState(false);
  const [paperStatus, setPaperStatus] = useState<PaperLibraryStatusResponse | null>(null);
  const [testingSf, setTestingSf] = useState(false);
  const [sfTestResult, setSfTestResult] = useState<SiliconFlowTestResponse | null>(null);
  const [maintainingPapers, setMaintainingPapers] = useState(false);

  // Add workspace form
  const [wsLabel, setWsLabel] = useState("");
  const [wsRootPath, setWsRootPath] = useState("");
  const [wsKind, setWsKind] = useState<WorkspaceKind>("external_corpus");
  const [wsDomain, setWsDomain] = useState<DomainKind>("general");
  const [addingWs, setAddingWs] = useState(false);

  // Index status & trigger
  const [indexStatus, setIndexStatus] = useState<IndexStatusResponse | null>(null);
  const [indexScope, setIndexScope] = useState<"all" | "fs" | "agents" | "media" | "ranking">("all");
  const [runOcrOnTrigger, setRunOcrOnTrigger] = useState(false);
  const [triggering, setTriggering] = useState(false);

  useEffect(() => {
    if (open) setTab(initialTab);
  }, [open, initialTab]);

  const loadSettingsAndStatus = useCallback(async () => {
    setLoadingSettings(true);
    try {
      const [s, st, ps] = await Promise.all([
        atlasApi.getSettings().catch(() => null),
        atlasApi.getIndexStatus().catch(() => null),
        atlasApi.getPaperStatus().catch(() => null),
      ]);
      if (s) {
        setSettings(s);
        setBaseUrl(s.deepseek_base_url || "https://api.deepseek.com");
        setTimeoutS(s.deepseek_timeout_s || 20);
        setOfflineMode(Boolean(s.offline_mode));
        setEnableOcr(Boolean(s.enable_ocr));
        setEnableEmbeddings(Boolean(s.enable_embeddings));
        setOptionalModules({
          ...DEFAULT_OPTIONAL_MODULES,
          ...(s.optional_modules ?? {}),
        });
        setOptionalSkills({
          ...DEFAULT_OPTIONAL_SKILLS,
          ...(s.optional_skills ?? {}),
        });
        setApiKeyInput("");
        // Paper Library fields
        if (s.paper_zotero_home) setPaperZoteroHome(s.paper_zotero_home);
        setPaperParser((s.paper_parser as PaperParserMode) || "auto");
        setPaperMineruTier((s.paper_mineru_tier as PaperMineruTier) || "standard");
        setSfBaseUrl(s.siliconflow_base_url || "https://api.siliconflow.cn/v1");
        setPaperEmbedModel(s.paper_embedding_model || "Qwen/Qwen3-Embedding-8B");
        setPaperRerankModel(s.paper_rerank_model || "Qwen/Qwen3-Reranker-0.6B");
        setPaperEnableRerank(s.paper_enable_rerank !== false);
        setPaperMaxPerPaper(
          typeof s.paper_vsearch_max_per_paper === "number" ? s.paper_vsearch_max_per_paper : 2
        );
        setPaperIncludeRefs(Boolean(s.paper_vsearch_include_refs));
        setPaperIncludeMineruParse(Boolean(s.paper_figures_include_mineru_parse));
        setSfApiKeyInput("");
      }
      if (st) setIndexStatus(st);
      if (ps) setPaperStatus(ps);
    } finally {
      setLoadingSettings(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setDsTestResult(null);
    setSfTestResult(null);
    void loadSettingsAndStatus();
  }, [open, loadSettingsAndStatus]);

  useEffect(() => {
    if (!open || !paperStatus?.maintenance_job?.running) return;
    const id = window.setInterval(async () => {
      try {
        const ps = await atlasApi.getPaperStatus();
        setPaperStatus(ps);
        if (!ps.maintenance_job?.running) {
          if (ps.maintenance_job?.error) {
            onNotify("warning", "论文库维护结束（有提示）", ps.maintenance_job.error);
          } else {
            onNotify(
              "success",
              "论文库维护完成",
              `${ps.papers_canonical} 篇规范文献 · ${ps.chunks_vectorized}/${ps.chunks_total} 条向量`
            );
          }
        }
      } catch {
        // Ignore transient poll error
      }
    }, 1800);
    return () => window.clearInterval(id);
  }, [open, paperStatus?.maintenance_job?.running, onNotify]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || !indexStatus?.running) return;
    const id = window.setInterval(async () => {
      try {
        const st = await atlasApi.getIndexStatus();
        setIndexStatus(st);
        if (!st.running) {
          onNotify("success", "增量同步完成", `任务 ${st.last_job?.scope ?? "all"} 已更新索引`);
          await onIndexCompleted();
        }
      } catch {
        // Ignore transient poll error
      }
    }, 1800);
    return () => window.clearInterval(id);
  }, [open, indexStatus?.running, onIndexCompleted, onNotify]);

  const handleSaveSettings = async (clearKey = false) => {
    setSaving(true);
    try {
      const updated = await atlasApi.updateSettings({
        deepseek_base_url: baseUrl.trim(),
        deepseek_model: LOCKED_DEEPSEEK_MODEL,
        deepseek_timeout_s: Number(timeoutS) || 20,
        deepseek_api_key: apiKeyInput.trim() ? apiKeyInput.trim() : undefined,
        clear_deepseek_key: clearKey ? true : undefined,
        offline_mode: offlineMode,
        enable_ocr: enableOcr,
        enable_embeddings: enableEmbeddings,
        theme,
      });
      setSettings(updated);
      setApiKeyInput("");
      await onSettingsUpdated?.();
      onNotify(
        "success",
        clearKey ? "已清除 DeepSeek API 密钥" : "设置已保存"
      );
    } catch (err) {
      onNotify("error", "保存设置失败", err instanceof Error ? err.message : undefined);
    } finally {
      setSaving(false);
    }
  };

  const handleSaveOptionalModules = async (
    nextModules?: OptionalModulesConfig,
    nextSkills?: OptionalSkillsConfig
  ) => {
    const modPayload = nextModules ?? optionalModules;
    const skillPayload = nextSkills ?? optionalSkills;
    setSaving(true);
    try {
      const updated = await atlasApi.updateSettings({
        optional_modules: { ...modPayload },
        optional_skills: { ...skillPayload },
      });
      setSettings(updated);
      if (updated.optional_modules) {
        setOptionalModules({
          ...DEFAULT_OPTIONAL_MODULES,
          ...updated.optional_modules,
        });
      }
      if (updated.optional_skills) {
        setOptionalSkills({
          ...DEFAULT_OPTIONAL_SKILLS,
          ...updated.optional_skills,
        });
      }
      await onSettingsUpdated?.();
      onNotify("success", "扩展模块与配套 Skill 开关已保存");
    } catch (err) {
      onNotify("error", "保存扩展开关失败", err instanceof Error ? err.message : undefined);
    } finally {
      setSaving(false);
    }
  };

  const handleSavePaperSettings = async (clearSfKey = false) => {
    setSaving(true);
    try {
      const updated = await atlasApi.updateSettings({
        paper_zotero_home: paperZoteroHome.trim(),
        paper_parser: paperParser,
        paper_mineru_tier: paperMineruTier,
        siliconflow_base_url: sfBaseUrl.trim(),
        siliconflow_api_key: sfApiKeyInput.trim() ? sfApiKeyInput.trim() : undefined,
        clear_siliconflow_key: clearSfKey ? true : undefined,
        paper_embedding_model: paperEmbedModel.trim() || "Qwen/Qwen3-Embedding-8B",
        paper_rerank_model: paperRerankModel.trim() || "Qwen/Qwen3-Reranker-0.6B",
        paper_enable_rerank: paperEnableRerank,
        paper_vsearch_max_per_paper: Math.max(0, Math.min(10, Number(paperMaxPerPaper) || 0)),
        paper_vsearch_include_refs: paperIncludeRefs,
        paper_figures_include_mineru_parse: paperIncludeMineruParse,
      });
      setSettings(updated);
      setSfApiKeyInput("");
      const ps = await atlasApi.getPaperStatus().catch(() => null);
      if (ps) setPaperStatus(ps);
      onNotify("success", clearSfKey ? "已清除本机 SiliconFlow 密钥" : "论文库设置已保存");
    } catch (err) {
      onNotify("error", "保存论文库设置失败", err instanceof Error ? err.message : undefined);
    } finally {
      setSaving(false);
    }
  };

  const handleTestSiliconFlow = async () => {
    setTestingSf(true);
    setSfTestResult(null);
    try {
      const res = await atlasApi.testSiliconFlow({
        api_key: sfApiKeyInput.trim() || undefined,
        base_url: sfBaseUrl.trim() || undefined,
        embedding_model: paperEmbedModel.trim() || undefined,
      });
      setSfTestResult(res);
      if (res.ok) {
        onNotify(
          "success",
          "SiliconFlow 连接正常",
          `${res.model} (${res.vector_dim ?? 4096}d) · ${formatLatency(res.latency_ms)}`
        );
      } else {
        onNotify("warning", "SiliconFlow 连接未通过", res.error ?? undefined);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "请求失败";
      setSfTestResult({ ok: false, model: paperEmbedModel, latency_ms: 0, error: msg });
      onNotify("error", "测试连接失败", msg);
    } finally {
      setTestingSf(false);
    }
  };

  const handleMaintainPapers = async (action: "sync" | "refresh") => {
    setMaintainingPapers(true);
    try {
      const res = await atlasApi.triggerPaperMaintain({
        action,
        parser: paperParser,
        embed: true,
      });
      const ps = await atlasApi.getPaperStatus().catch(() => null);
      if (ps) setPaperStatus(ps);
      onNotify(
        "info",
        res.started
          ? action === "sync"
            ? "已启动 Zotero 增量同步"
            : "已启动元信息与图注刷新"
          : "维护任务正在进行",
        res.message
      );
    } catch (err) {
      onNotify("error", "触发论文库维护失败", err instanceof Error ? err.message : undefined);
    } finally {
      setMaintainingPapers(false);
    }
  };

  const handleTestDeepSeek = async () => {
    setTestingDs(true);
    setDsTestResult(null);
    try {
      const res = await atlasApi.testDeepSeek({
        api_key: apiKeyInput.trim() || undefined,
        base_url: baseUrl.trim() || undefined,
        model: LOCKED_DEEPSEEK_MODEL,
      });
      setDsTestResult(res);
      if (res.ok) {
        onNotify("success", "DeepSeek 连接测试成功", `${LOCKED_DEEPSEEK_MODEL} · ${formatLatency(res.latency_ms)}`);
      } else {
        onNotify("warning", "DeepSeek 连接未通过", res.error);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "请求失败";
      setDsTestResult({ ok: false, model: LOCKED_DEEPSEEK_MODEL, latency_ms: 0, error: msg });
      onNotify("error", "测试连接失败", msg);
    } finally {
      setTestingDs(false);
    }
  };

  const handleAddWorkspace = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!wsLabel.trim() || !wsRootPath.trim()) return;
    setAddingWs(true);
    try {
      const created = await atlasApi.createWorkspace({
        label: wsLabel.trim(),
        root_path: wsRootPath.trim(),
        kind: wsKind,
        domain: wsDomain,
        enabled: true,
      });
      setWsLabel("");
      setWsRootPath("");
      await onWorkspacesUpdated();
      onNotify("success", "已注册新工作区", `${created.label} (${created.root_path})`);
    } catch (err) {
      onNotify("error", "注册工作区失败", err instanceof Error ? err.message : undefined);
    } finally {
      setAddingWs(false);
    }
  };

  const handleTriggerIndex = async () => {
    setTriggering(true);
    try {
      const res = await atlasApi.triggerIndex({
        scope: indexScope,
        run_ocr: runOcrOnTrigger,
        async_run: true,
      });
      const st = await atlasApi.getIndexStatus().catch(() => null);
      if (st) setIndexStatus(st);
      onNotify(
        "info",
        res.started ? "已启动增量同步任务" : "同步任务状态更新",
        `范围：${res.scope} (${res.status})`
      );
      if (!st?.running) {
        await onIndexCompleted();
      }
    } catch (err) {
      onNotify("error", "触发增量索引失败", err instanceof Error ? err.message : undefined);
    } finally {
      setTriggering(false);
    }
  };

  // Explicit 100% opaque palette for crisp zero-bleed form surfaces
  const isDark = theme === "dark";
  const dialogBg = isDark ? "#0F1622" : "#FFFFFF";
  const headerFooterBg = isDark ? "#131C2B" : "#F8FAFC";
  const cardBg = isDark ? "#151F2E" : "#F8FAFC";
  const inputBg = isDark ? "#0B111A" : "#FFFFFF";

  return (
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center p-4">
          {/* Dimmed Solid-Blur Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-slate-950/60 backdrop-blur-sm"
          />

          {/* 100% Opaque Solid Dialog Card with Fixed Header + Scrollable Body + Fixed Footer */}
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-labelledby="settings-modal-title"
            initial={{ opacity: 0, scale: 0.97, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 8 }}
            transition={{ type: "spring", stiffness: 380, damping: 32 }}
            style={{ backgroundColor: dialogBg }}
            className="relative z-10 w-full max-w-2xl max-h-[85vh] rounded-[var(--atlas-radius-lg)] border border-[var(--atlas-border-strong)] shadow-[0_24px_72px_-12px_rgba(2,6,23,0.48)] flex flex-col overflow-hidden"
          >
            {/* Fixed Header */}
            <div
              style={{ backgroundColor: headerFooterBg }}
              className="shrink-0 px-5 py-3 border-b border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <h2
                id="settings-modal-title"
                className="text-sm font-semibold text-[var(--atlas-ink)]"
              >
                设置
              </h2>
              <div className="flex items-center gap-1.5">
                <UsageHelpPopover
                  items={[
                    "API 密钥仅保存在本机受限权限配置文件中，不会回传前端",
                    "所有工作区均采用只读扫描，不会修改或移动源目录文件",
                  ]}
                />
                <IconActionBtn
                  tooltipSide="bottom"
                  icon={<X className="w-4 h-4" />}
                  label="关闭 (Esc)"
                  onClick={onClose}
                />
              </div>
            </div>

            {/* Fixed Tabs Bar */}
            <div
              role="tablist"
              aria-label="系统设置分类"
              style={{ backgroundColor: dialogBg }}
              className="shrink-0 flex items-center gap-1 px-5 border-b border-[var(--atlas-border)]"
            >
              {(
                [
                  { id: "deepseek", label: "外观与搜索", icon: Sparkles },
                  { id: "modules", label: "扩展功能", icon: SlidersHorizontal },
                  { id: "papers", label: "论文库", icon: BookOpen },
                  { id: "workspaces", label: "工作区与分组", icon: HardDrive },
                  { id: "sync", label: "索引与同步", icon: RefreshCw },
                ] as const
              ).map((item) => {
                const Icon = item.icon;
                const active = tab === item.id;
                return (
                  <button
                    key={item.id}
                    id={`settings-tab-${item.id}`}
                    role="tab"
                    aria-selected={active}
                    aria-controls={`settings-panel-${item.id}`}
                    type="button"
                    onClick={() => setTab(item.id)}
                    className={`relative inline-flex items-center gap-1.5 px-3 py-2.5 text-xs transition-colors ${
                      active
                        ? "text-[var(--atlas-ink)] font-semibold"
                        : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                    }`}
                  >
                    <Icon className="w-3.5 h-3.5" />
                    <span>{item.label}</span>
                    {active && (
                      <motion.span
                        layoutId="settings-tab-line"
                        transition={{ type: "spring", stiffness: 380, damping: 30 }}
                        className="absolute left-2 right-2 bottom-0 h-0.5 rounded-full bg-[var(--atlas-accent)]"
                      />
                    )}
                  </button>
                );
              })}
            </div>

            {/* Scrollable Middle Body */}
            <div
              role="tabpanel"
              id={`settings-panel-${tab}`}
              aria-labelledby={`settings-tab-${tab}`}
              className="atlas-thin-scroll flex-1 min-h-0 overflow-y-auto p-5 space-y-4"
            >
              {loadingSettings && !settings && (
                <div className="flex items-center gap-2 text-xs text-[var(--atlas-ink-muted)]">
                  <Loader2 className="w-4 h-4 animate-spin" /> 正在读取本机配置...
                </div>
              )}

              {/* Tab 1: DeepSeek + Offline + Theme */}
              {tab === "deepseek" && (
                <div className="space-y-4">
                  {/* Theme Toggle Card */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-3.5 flex items-center justify-between gap-3"
                  >
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      主题外观
                    </div>
                    <div
                      style={{ backgroundColor: inputBg }}
                      className="inline-flex rounded-full p-0.5 border border-[var(--atlas-border-strong)] shrink-0"
                    >
                      <button
                        type="button"
                        onClick={() => onThemeChange("light")}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs ${
                          theme === "light"
                            ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                            : "text-[var(--atlas-ink-muted)]"
                        }`}
                      >
                        <Sun className="w-3.5 h-3.5" /> 浅色
                      </button>
                      <button
                        type="button"
                        onClick={() => onThemeChange("dark")}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs ${
                          theme === "dark"
                            ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                            : "text-[var(--atlas-ink-muted)]"
                        }`}
                      >
                        <Moon className="w-3.5 h-3.5" /> 暗色
                      </button>
                    </div>
                  </div>

                  {/* DeepSeek Config Card */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <ChubbyWhaleIcon size={17} active />
                        <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                          DeepSeek 快搜
                        </span>
                        <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-muted)]">
                          {LOCKED_DEEPSEEK_MODEL}
                        </span>
                      </div>
                      {settings?.deepseek_key_configured ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-mono bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]">
                          <CheckCircle2 className="w-3 h-3" />
                          已配置 {settings.deepseek_key_masked || "sk-••••"}
                        </span>
                      ) : (
                        <span className="px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                          未配置密钥（本地检索不受影响）
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
                      <label htmlFor="atlas-ds-base-url" className="sm:col-span-2 space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">Base URL</span>
                        <input
                          id="atlas-ds-base-url"
                          aria-label="DeepSeek Base URL"
                          type="text"
                          value={baseUrl}
                          onChange={(e) => setBaseUrl(e.target.value)}
                          placeholder="https://api.deepseek.com"
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                      <label htmlFor="atlas-ds-timeout" className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">超时 (秒)</span>
                        <input
                          id="atlas-ds-timeout"
                          aria-label="DeepSeek 请求超时时间（秒）"
                          type="number"
                          min={3}
                          max={120}
                          value={timeoutS}
                          onChange={(e) => setTimeoutS(Number(e.target.value))}
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs tabular-nums text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                    </div>

                    <div className="space-y-1 text-xs">
                      <label htmlFor="atlas-ds-api-key" className="block space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">
                          API Key（留空则保留现有密钥）
                        </span>
                        <input
                          id="atlas-ds-api-key"
                          aria-label="DeepSeek API Key"
                          type="password"
                          value={apiKeyInput}
                          onChange={(e) => setApiKeyInput(e.target.value)}
                          placeholder={
                            settings?.deepseek_key_configured
                              ? "输入新密钥以覆盖现有配置..."
                              : "sk-..."
                          }
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        disabled={testingDs}
                        onClick={() => void handleTestDeepSeek()}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90 disabled:opacity-50"
                      >
                        {testingDs ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Sparkles className="w-3.5 h-3.5" />
                        )}
                        测试连接
                      </button>

                      {settings?.deepseek_key_configured && (
                        <button
                          type="button"
                          disabled={saving}
                          onClick={() => void handleSaveSettings(true)}
                          className="px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-danger)]/40 text-[var(--atlas-danger)] hover:bg-[var(--atlas-danger-soft)]"
                        >
                          清除已存密钥
                        </button>
                      )}
                    </div>

                    {dsTestResult && (
                      <div
                        className={`rounded-[var(--atlas-radius-sm)] border px-3 py-2 text-xs ${
                          dsTestResult.ok
                            ? "border-[var(--atlas-verified)]/45 bg-[var(--atlas-verified-soft)] text-[var(--atlas-ink)]"
                            : "border-[var(--atlas-danger)]/45 bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)]"
                        }`}
                      >
                        {dsTestResult.ok ? (
                          <div className="space-y-0.5">
                            <div className="font-medium text-[var(--atlas-verified)]">
                              连接正常 · {dsTestResult.model} · {formatLatency(dsTestResult.latency_ms)}
                            </div>
                            {dsTestResult.reply_preview && (
                              <div className="text-[11px] text-[var(--atlas-ink-secondary)]">
                                响应预览：{dsTestResult.reply_preview}
                              </div>
                            )}
                          </div>
                        ) : (
                          <div>连接失败：{dsTestResult.error}</div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Privacy & Engine Feature Toggles */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-2.5 text-xs"
                  >
                    <label htmlFor="atlas-toggle-offline" className="flex items-center justify-between gap-3 cursor-pointer">
                      <span className="flex items-center gap-2">
                        <WifiOff className="w-3.5 h-3.5 text-[var(--atlas-orbit)] shrink-0" />
                        <span>
                          <strong className="text-[var(--atlas-ink)]">离线模式</strong>
                          <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                            禁止发送外部 API 请求，仅使用本地检索。
                          </span>
                        </span>
                      </span>
                      <input
                        id="atlas-toggle-offline"
                        aria-label="严格离线模式"
                        type="checkbox"
                        checked={offlineMode}
                        onChange={(e) => setOfflineMode(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>

                    <label htmlFor="atlas-toggle-ocr" className="flex items-center justify-between gap-3 cursor-pointer pt-2 border-t border-[var(--atlas-border)]">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">图像文字识别 (OCR)</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          提取图表坐标轴与显微图标尺文字。
                        </span>
                      </span>
                      <input
                        id="atlas-toggle-ocr"
                        aria-label="启用本地 CPU OCR"
                        type="checkbox"
                        checked={enableOcr}
                        onChange={(e) => setEnableOcr(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>

                    <label htmlFor="atlas-toggle-embeddings" className="flex items-center justify-between gap-3 cursor-pointer pt-2 border-t border-[var(--atlas-border)]">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">中英双语语义向量</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          跨中英术语召回（如 thermal conductivity ↔ 热导率）。
                        </span>
                      </span>
                      <input
                        id="atlas-toggle-embeddings"
                        aria-label="启用本地语义向量"
                        type="checkbox"
                        checked={enableEmbeddings}
                        onChange={(e) => setEnableEmbeddings(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>
                  </div>
                </div>
              )}

              {/* Tab 2: Optional Modules & Companion Skills */}
              {tab === "modules" && (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs text-[var(--atlas-ink-muted)]">
                      以下扩展模块与配套 Skill 默认关闭，按需开启即可。
                    </p>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setOptionalModules({ ...DEFAULT_OPTIONAL_MODULES });
                          setOptionalSkills({ ...DEFAULT_OPTIONAL_SKILLS });
                        }}
                        className="px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                      >
                        轻量默认（全部关闭）
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setOptionalModules({
                            mineru: true,
                            zotero: true,
                            deepseek: true,
                            compute_ops: true,
                            fastembed: true,
                            libreoffice: true,
                          });
                          setOptionalSkills({
                            paper_library: true,
                            compute_ops: true,
                            visual_declutter: true,
                          });
                        }}
                        className="px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                      >
                        全部开启
                      </button>
                      {onOpenOnboarding && (
                        <button
                          type="button"
                          onClick={onOpenOnboarding}
                          className="inline-flex items-center gap-1.5 px-3 py-1 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90"
                        >
                          <FolderCog className="w-3.5 h-3.5" />
                          重新打开目录初始化向导
                        </button>
                      )}
                    </div>
                  </div>

                  <div className="space-y-2">
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      可选功能模块
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      {OPTIONAL_MODULE_CATALOG.map((mod) => {
                        const enabled = Boolean(optionalModules[mod.key]);
                        return (
                          <button
                            key={mod.key}
                            type="button"
                            role="switch"
                            aria-checked={enabled}
                            onClick={() => {
                              const nextEnabled = !optionalModules[mod.key as OptionalModuleKey];
                              setOptionalModules((prev) => ({
                                ...prev,
                                [mod.key]: nextEnabled,
                              }));
                              if (nextEnabled) {
                                if (mod.key === "zotero" || mod.key === "mineru") {
                                  setOptionalSkills((prev) =>
                                    prev.paper_library ? prev : { ...prev, paper_library: true }
                                  );
                                } else if (mod.key === "compute_ops") {
                                  setOptionalSkills((prev) =>
                                    prev.compute_ops ? prev : { ...prev, compute_ops: true }
                                  );
                                }
                              }
                            }}
                            style={{ backgroundColor: cardBg }}
                            className={`text-left rounded-[var(--atlas-radius-md)] border p-3.5 flex items-start justify-between gap-3 transition-colors ${
                              enabled
                                ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/35"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                            }`}
                          >
                            <div className="min-w-0 space-y-1">
                              <div className="flex items-center gap-2 text-xs font-semibold text-[var(--atlas-ink)]">
                                <span
                                  className={
                                    enabled
                                      ? "text-[var(--atlas-accent)]"
                                      : "text-[var(--atlas-ink-muted)]"
                                  }
                                >
                                  {renderOptionalModuleIcon(mod.icon, "w-4 h-4")}
                                </span>
                                <span>{mod.title}</span>
                              </div>
                              <p className="text-[11px] text-[var(--atlas-ink-muted)] leading-relaxed">
                                {mod.description}
                              </p>
                              {mod.companionSkillId && (
                                <div className="font-mono text-[10px] text-[var(--atlas-ink-secondary)]">
                                  配套 Skill: {mod.companionSkillId}
                                </div>
                              )}
                            </div>

                            <span
                              aria-hidden="true"
                              className={`mt-0.5 relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
                                enabled
                                  ? "bg-[var(--atlas-accent)]"
                                  : "bg-slate-300 [.dark_&]:bg-slate-700"
                              }`}
                            >
                              <span
                                className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${
                                  enabled ? "translate-x-4.5" : "translate-x-0.5"
                                }`}
                              />
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div className="space-y-2 pt-1">
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      配套可选 Skill（默认关闭，仅安装勾选项）
                    </div>
                    <div className="grid grid-cols-1 gap-2.5">
                      {OPTIONAL_SKILL_CATALOG.map((sk) => {
                        const enabled = Boolean(optionalSkills[sk.key]);
                        return (
                          <button
                            key={sk.key}
                            type="button"
                            role="switch"
                            aria-checked={enabled}
                            onClick={() =>
                              setOptionalSkills((prev) => ({
                                ...prev,
                                [sk.key]: !prev[sk.key as OptionalSkillKey],
                              }))
                            }
                            style={{ backgroundColor: cardBg }}
                            className={`text-left rounded-[var(--atlas-radius-md)] border p-3 flex items-start justify-between gap-3 transition-colors ${
                              enabled
                                ? "border-[var(--atlas-accent)] ring-1 ring-[var(--atlas-accent)]/35"
                                : "border-[var(--atlas-border)] hover:border-[var(--atlas-border-strong)]"
                            }`}
                          >
                            <div className="min-w-0 space-y-1">
                              <div className="flex items-center gap-2 text-xs font-semibold text-[var(--atlas-ink)]">
                                <span
                                  className={
                                    enabled
                                      ? "text-[var(--atlas-accent)]"
                                      : "text-[var(--atlas-ink-muted)]"
                                  }
                                >
                                  {renderOptionalSkillIcon(sk.icon, "w-4 h-4")}
                                </span>
                                <span>
                                  {sk.title} ({sk.skillId})
                                </span>
                              </div>
                              <p className="text-[11px] text-[var(--atlas-ink-muted)] leading-relaxed">
                                {sk.description}
                              </p>
                            </div>

                            <span
                              aria-hidden="true"
                              className={`mt-0.5 relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
                                enabled
                                  ? "bg-[var(--atlas-accent)]"
                                  : "bg-slate-300 [.dark_&]:bg-slate-700"
                              }`}
                            >
                              <span
                                className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${
                                  enabled ? "translate-x-4.5" : "translate-x-0.5"
                                }`}
                              />
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}

              {/* Tab 3: Paper Library (Zotero + Cached Fulltext + SiliconFlow Vectors + Agent Defaults) */}
              {tab === "papers" && (
                <div className="space-y-4">
                  {(!optionalModules.zotero || paperStatus?.enabled === false) && (
                    <div className="rounded-[var(--atlas-radius-md)] border border-amber-500/40 bg-amber-500/10 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="text-amber-800 [.dark_&]:text-amber-200">
                        Zotero 文献库扩展功能当前未开启，开启后可同步本地论文与 PDF。
                      </span>
                      <button
                        type="button"
                        onClick={() => setTab("modules")}
                        className="px-2.5 py-1 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-amber-500/45 text-amber-800 [.dark_&]:text-amber-200 hover:bg-amber-500/15"
                      >
                        前往扩展功能开启
                      </button>
                    </div>
                  )}
                  {/* Card 1: Zotero Library Status & Maintenance */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <BookOpen className="w-4 h-4 text-[var(--atlas-accent)]" />
                        <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                          Zotero 文献库
                        </span>
                        {paperStatus?.mineru45_ready && (
                          <span className="px-2 py-0.5 rounded-full font-mono text-[10px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]">
                            MinerU 4.5 GPU
                          </span>
                        )}
                      </div>
                      {paperStatus?.maintenance_job?.running ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                          <Loader2 className="w-3 h-3 animate-spin" />
                          {paperStatus.maintenance_job.action === "refresh" ? "刷新中" : "同步中"}
                        </span>
                      ) : paperStatus && paperStatus.pending_pdf_parse > 0 ? (
                        <span className="px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                          待解析 {paperStatus.pending_pdf_parse} 篇
                        </span>
                      ) : paperStatus ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]">
                          <CheckCircle2 className="w-3 h-3" />
                          已就绪
                        </span>
                      ) : null}
                    </div>

                    {paperStatus && (
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
                        <div
                          style={{ backgroundColor: inputBg }}
                          className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] px-2.5 py-2"
                        >
                          <div className="text-[10.5px] text-[var(--atlas-ink-muted)]">规范文献</div>
                          <div className="font-semibold tabular-nums text-[var(--atlas-ink)]">
                            {formatNumber(paperStatus.papers_canonical)}
                            {paperStatus.duplicate_entries > 0 && (
                              <span className="ml-1 text-[10px] font-normal text-[var(--atlas-ink-muted)]">
                                (合并 {paperStatus.duplicate_entries} 重复)
                              </span>
                            )}
                          </div>
                        </div>
                        <div
                          style={{ backgroundColor: inputBg }}
                          className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] px-2.5 py-2"
                        >
                          <div className="text-[10.5px] text-[var(--atlas-ink-muted)]">全文缓存</div>
                          <div className="font-semibold tabular-nums text-[var(--atlas-ink)]">
                            {formatNumber(paperStatus.fulltext_ready)} / {formatNumber(paperStatus.papers_with_pdf)}
                          </div>
                        </div>
                        <div
                          style={{ backgroundColor: inputBg }}
                          className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] px-2.5 py-2"
                        >
                          <div className="text-[10.5px] text-[var(--atlas-ink-muted)]">图表</div>
                          <div className="font-semibold tabular-nums text-[var(--atlas-ink)]">
                            {formatNumber(paperStatus.figures_total)} 图 · {formatNumber(paperStatus.tables_total)} 表
                          </div>
                        </div>
                        <div
                          style={{ backgroundColor: inputBg }}
                          className="rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border)] px-2.5 py-2"
                        >
                          <div className="text-[10.5px] text-[var(--atlas-ink-muted)]">向量分块</div>
                          <div className="font-semibold tabular-nums text-[var(--atlas-ink)]">
                            {formatNumber(paperStatus.chunks_vectorized)} / {formatNumber(paperStatus.chunks_total)}
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                      <label htmlFor="atlas-paper-zotero" className="sm:col-span-2 space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">Zotero 数据目录</span>
                        <input
                          id="atlas-paper-zotero"
                          type="text"
                          value={paperZoteroHome}
                          onChange={(e) => setPaperZoteroHome(e.target.value)}
                          placeholder="~/Zotero"
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                      <label htmlFor="atlas-paper-parser" className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">新增 PDF 解析引擎</span>
                        <select
                          id="atlas-paper-parser"
                          value={paperParser}
                          onChange={(e) => setPaperParser(e.target.value as PaperParserMode)}
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)]"
                        >
                          <option value="auto">自动（优先 MinerU 4.5 GPU）</option>
                          <option value="mineru">仅 MinerU 4.5 GPU</option>
                          <option value="pymupdf">PyMuPDF 本地快速</option>
                        </select>
                      </label>
                      <label htmlFor="atlas-paper-mineru-tier" className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">MinerU 解析档位</span>
                        <select
                          id="atlas-paper-mineru-tier"
                          value={paperMineruTier}
                          onChange={(e) => setPaperMineruTier(e.target.value as PaperMineruTier)}
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-xs text-[var(--atlas-ink)]"
                        >
                          <option value="standard">标准高精度 (standard)</option>
                          <option value="basic">轻量快速 (basic)</option>
                          <option value="advanced">复杂扫描件 (advanced)</option>
                        </select>
                      </label>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        disabled={maintainingPapers || Boolean(paperStatus?.maintenance_job?.running)}
                        onClick={() => void handleMaintainPapers("sync")}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90 disabled:opacity-50"
                      >
                        <RefreshCw
                          className={`w-3.5 h-3.5 ${
                            paperStatus?.maintenance_job?.running && paperStatus.maintenance_job.action === "sync"
                              ? "animate-spin"
                              : ""
                          }`}
                        />
                        增量同步 Zotero
                      </button>
                      <button
                        type="button"
                        disabled={maintainingPapers || Boolean(paperStatus?.maintenance_job?.running)}
                        onClick={() => void handleMaintainPapers("refresh")}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] disabled:opacity-50"
                      >
                        <RefreshCw
                          className={`w-3.5 h-3.5 ${
                            paperStatus?.maintenance_job?.running && paperStatus.maintenance_job.action === "refresh"
                              ? "animate-spin"
                              : ""
                          }`}
                        />
                        刷新元信息与图注
                      </button>
                    </div>

                    {paperStatus?.maintenance_job?.error && (
                      <div className="flex items-center gap-1.5 text-xs text-[var(--atlas-danger)]">
                        <ShieldAlert className="w-3.5 h-3.5 shrink-0" />
                        <span>{paperStatus.maintenance_job.error}</span>
                      </div>
                    )}
                  </div>

                  {/* Card 2: SiliconFlow Embedding & Rerank */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                        向量检索与重排 (SiliconFlow)
                      </span>
                      {settings?.siliconflow_key_configured ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-mono bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]">
                          <CheckCircle2 className="w-3 h-3" />
                          {settings.siliconflow_key_source === "dsh_fallback"
                            ? `沿用 DSH ${settings.siliconflow_key_masked || ""}`
                            : `已配置 ${settings.siliconflow_key_masked || "sk-••••"}`}
                        </span>
                      ) : (
                        <span className="px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]">
                          未配置密钥（仅用本地关键词检索）
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                      <label htmlFor="atlas-sf-base-url" className="sm:col-span-2 space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">Base URL</span>
                        <input
                          id="atlas-sf-base-url"
                          type="text"
                          value={sfBaseUrl}
                          onChange={(e) => setSfBaseUrl(e.target.value)}
                          placeholder="https://api.siliconflow.cn/v1"
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                      <label htmlFor="atlas-sf-embed-model" className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">向量模型</span>
                        <input
                          id="atlas-sf-embed-model"
                          type="text"
                          value={paperEmbedModel}
                          onChange={(e) => setPaperEmbedModel(e.target.value)}
                          placeholder="Qwen/Qwen3-Embedding-8B"
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                      <label htmlFor="atlas-sf-rerank-model" className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">重排模型</span>
                        <input
                          id="atlas-sf-rerank-model"
                          type="text"
                          value={paperRerankModel}
                          onChange={(e) => setPaperRerankModel(e.target.value)}
                          placeholder="Qwen/Qwen3-Reranker-0.6B"
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                      <label htmlFor="atlas-sf-api-key" className="sm:col-span-2 space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">
                          API Key（留空则保留现有密钥）
                        </span>
                        <input
                          id="atlas-sf-api-key"
                          type="password"
                          value={sfApiKeyInput}
                          onChange={(e) => setSfApiKeyInput(e.target.value)}
                          placeholder={
                            settings?.siliconflow_key_configured
                              ? "输入新密钥以覆盖现有配置..."
                              : "sk-..."
                          }
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                        />
                      </label>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        disabled={testingSf}
                        onClick={() => void handleTestSiliconFlow()}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:opacity-90 disabled:opacity-50"
                      >
                        {testingSf ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Sparkles className="w-3.5 h-3.5" />
                        )}
                        测试连接
                      </button>
                      {settings?.siliconflow_key_source === "atlas_secrets" && (
                        <button
                          type="button"
                          disabled={saving}
                          onClick={() => void handleSavePaperSettings(true)}
                          className="px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs border border-[var(--atlas-danger)]/40 text-[var(--atlas-danger)] hover:bg-[var(--atlas-danger-soft)]"
                        >
                          清除本机密钥
                        </button>
                      )}
                    </div>

                    {sfTestResult && (
                      <div
                        className={`rounded-[var(--atlas-radius-sm)] border px-3 py-2 text-xs ${
                          sfTestResult.ok
                            ? "border-[var(--atlas-verified)]/45 bg-[var(--atlas-verified-soft)] text-[var(--atlas-ink)]"
                            : "border-[var(--atlas-danger)]/45 bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)]"
                        }`}
                      >
                        {sfTestResult.ok ? (
                          <div className="font-medium text-[var(--atlas-verified)]">
                            连接正常 · {sfTestResult.model} ({sfTestResult.vector_dim ?? 4096} 维) ·{" "}
                            {formatLatency(sfTestResult.latency_ms)}
                          </div>
                        ) : (
                          <div>连接失败：{sfTestResult.error}</div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Card 3: Agent Retrieval & Figure Reading Defaults */}
                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-2.5 text-xs"
                  >
                    <div className="text-xs font-semibold text-[var(--atlas-ink)] pb-1">
                      Agent 检索与读图默认项
                    </div>

                    <label htmlFor="atlas-paper-rerank-toggle" className="flex items-center justify-between gap-3 cursor-pointer">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">启用向量结果重排</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          对召回段落做二次相关性排序，提升长综述命中率。
                        </span>
                      </span>
                      <input
                        id="atlas-paper-rerank-toggle"
                        type="checkbox"
                        checked={paperEnableRerank}
                        onChange={(e) => setPaperEnableRerank(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>

                    <label htmlFor="atlas-paper-max-per" className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--atlas-border)]">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">单篇文献最多命中条数</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          避免单篇长文献占满前排结果（0 表示不限制）。
                        </span>
                      </span>
                      <input
                        id="atlas-paper-max-per"
                        type="number"
                        min={0}
                        max={10}
                        value={paperMaxPerPaper}
                        onChange={(e) => setPaperMaxPerPaper(Number(e.target.value))}
                        style={{ backgroundColor: inputBg }}
                        className="w-16 px-2.5 py-1 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs tabular-nums text-center text-[var(--atlas-ink)]"
                      />
                    </label>

                    <label htmlFor="atlas-paper-refs-toggle" className="flex items-center justify-between gap-3 cursor-pointer pt-2 border-t border-[var(--atlas-border)]">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">语义搜索包含参考文献</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          默认跳过文末 References 列表，仅检索正文与讨论。
                        </span>
                      </span>
                      <input
                        id="atlas-paper-refs-toggle"
                        type="checkbox"
                        checked={paperIncludeRefs}
                        onChange={(e) => setPaperIncludeRefs(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>

                    <label htmlFor="atlas-paper-mineru-parse-toggle" className="flex items-center justify-between gap-3 cursor-pointer pt-2 border-t border-[var(--atlas-border)]">
                      <span>
                        <strong className="text-[var(--atlas-ink)]">图表查询默认附带 MinerU 识别数据</strong>
                        <span className="block text-[11px] text-[var(--atlas-ink-muted)]">
                          关闭时仅返回原论文图注与图片路径，由 Agent 直接读图核对。
                        </span>
                      </span>
                      <input
                        id="atlas-paper-mineru-parse-toggle"
                        type="checkbox"
                        checked={paperIncludeMineruParse}
                        onChange={(e) => setPaperIncludeMineruParse(e.target.checked)}
                        className="accent-[var(--atlas-accent)] w-4 h-4 shrink-0"
                      />
                    </label>
                  </div>
                </div>
              )}

              {/* Tab 4: Workspaces Registry */}
              {tab === "workspaces" && (
                <div className="space-y-4">
                  {onOpenOnboarding && (
                    <div
                      style={{ backgroundColor: cardBg }}
                      className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-3.5 flex flex-wrap items-center justify-between gap-3"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                          自动识别本地目录与分组管理
                        </div>
                        <div className="text-[11px] text-[var(--atlas-ink-muted)]">
                          {settings?.workspace_groups?.mode === "grouped"
                            ? `当前为按组管理（${settings.workspace_groups.groups.length} 个分组）`
                            : "当前为全部统一管理"}
                          ，可随时重新选择目录或生成 Agent 初始化提示词。
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={onOpenOnboarding}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 shrink-0"
                      >
                        <FolderCog className="w-3.5 h-3.5" />
                        重新打开目录初始化向导
                      </button>
                    </div>
                  )}

                  <div className="space-y-2">
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      已注册工作区 ({workspaces.length})
                    </div>
                    {workspaces.map((ws) => (
                      <div
                        key={ws.id}
                        style={{ backgroundColor: cardBg }}
                        className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-3 flex items-start justify-between gap-3"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-xs font-semibold text-[var(--atlas-ink)]">
                              {ws.label}
                            </span>
                            <span
                              style={{ backgroundColor: inputBg }}
                              className="px-1.5 py-0.5 rounded text-[10px] border border-[var(--atlas-border)] text-[var(--atlas-ink-secondary)]"
                            >
                              {WORKSPACE_KIND_LABELS[ws.kind] ?? ws.kind}
                            </span>
                            <span className="px-1.5 py-0.5 rounded text-[10px] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]">
                              {WORKSPACE_DOMAIN_LABELS[ws.domain] ?? ws.domain}
                            </span>
                            {ws.read_only && (
                              <span className="inline-flex items-center gap-0.5 text-[10px] text-[var(--atlas-verified)]">
                                <Lock className="w-2.5 h-2.5" /> 只读
                              </span>
                            )}
                          </div>
                          <div className="font-mono text-[10.5px] text-[var(--atlas-ink-secondary)] break-all">
                            {ws.root_path}
                          </div>
                          <div className="text-[10.5px] tabular-nums text-[var(--atlas-ink-muted)]">
                            {renderWorkspaceMetrics(ws)}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Add New Workspace Form */}
                  <form
                    onSubmit={handleAddWorkspace}
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-dashed border-[var(--atlas-border-strong)] p-4 space-y-3"
                  >
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--atlas-ink)]">
                      <FolderPlus className="w-4 h-4 text-[var(--atlas-accent)]" />
                      <span>添加工作区</span>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                      <input
                        type="text"
                        required
                        value={wsLabel}
                        onChange={(e) => setWsLabel(e.target.value)}
                        placeholder="工作区名称（如 My Projects）"
                        style={{ backgroundColor: inputBg }}
                        className="px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                      />
                      <div className="grid grid-cols-2 gap-2">
                        <select
                          aria-label="选择工作区类型"
                          value={wsKind}
                          onChange={(e) => setWsKind(e.target.value as WorkspaceKind)}
                          style={{ backgroundColor: inputBg }}
                          className="px-2 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)]"
                        >
                          <option value="external_corpus">外部资料文件夹</option>
                          <option value="corpus">主工作区文件夹</option>
                          <option value="reference_zotero">Zotero 文献库</option>
                        </select>
                        <select
                          aria-label="选择所属领域"
                          value={wsDomain}
                          onChange={(e) => setWsDomain(e.target.value as DomainKind)}
                          style={{ backgroundColor: inputBg }}
                          className="px-2 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)]"
                        >
                          <option value="general">通用项目 general</option>
                          <option value="research">科研 research</option>
                          <option value="infra">基建 infra</option>
                          <option value="coursework">课程 coursework</option>
                          <option value="personal">个人 personal</option>
                        </select>
                      </div>
                    </div>
                    <input
                      type="text"
                      required
                      value={wsRootPath}
                      onChange={(e) => setWsRootPath(e.target.value)}
                      placeholder="绝对路径，例如 ~/Projects/my-workspace"
                      style={{ backgroundColor: inputBg }}
                      className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] font-mono text-xs text-[var(--atlas-ink)] focus:outline-none focus:border-[var(--atlas-accent)]"
                    />
                    <div className="flex justify-end">
                      <button
                        type="submit"
                        disabled={addingWs}
                        className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                      >
                        {addingWs ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <FolderPlus className="w-3.5 h-3.5" />
                        )}
                        添加工作区
                      </button>
                    </div>
                  </form>
                </div>
              )}

              {/* Tab 3: Watcher & Incremental Re-index */}
              {tab === "sync" && (
                <div className="space-y-4">
                  {health && (
                    <div
                      style={{ backgroundColor: cardBg }}
                      className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 text-xs font-semibold text-[var(--atlas-ink)]">
                          <Database className="w-4 h-4 text-[var(--atlas-accent)]" />
                          <span>本地索引状态</span>
                        </div>
                        <span
                          className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10px] font-medium ${
                            health.watcher_running
                              ? "bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]"
                              : "bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]"
                          }`}
                        >
                          <span className="w-1.5 h-1.5 rounded-full bg-current" />
                          {health.watcher_running ? "自动监听已开启" : "监听未开启"}
                        </span>
                      </div>
                      <div className="font-mono text-[10.5px] text-[var(--atlas-ink-muted)] break-all">
                        {health.db_path} · v{health.version}
                      </div>
                      <div className="flex flex-wrap gap-1.5 text-[10.5px]">
                        {[
                          { label: "全文索引", ok: health.capabilities.dual_fts5 },
                          { label: "语义向量", ok: health.capabilities.sqlite_vec },
                          { label: "向量编码", ok: health.capabilities.fastembed },
                          { label: "OCR", ok: health.capabilities.rapidocr },
                          { label: "幻灯片渲染", ok: health.capabilities.soffice_available },
                          { label: "DeepSeek", ok: health.capabilities.deepseek_configured },
                        ].map((cap) => (
                          <span
                            key={cap.label}
                            className={`px-2 py-0.5 rounded-full font-mono border ${
                              cap.ok
                                ? "border-[var(--atlas-verified)]/40 bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)]"
                                : "border-[var(--atlas-border)] text-[var(--atlas-ink-muted)]"
                            }`}
                          >
                            {cap.ok ? "✓" : "○"} {cap.label}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}

                  <div
                    style={{ backgroundColor: cardBg }}
                    className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-border)] p-4 space-y-3"
                  >
                    <div className="text-xs font-semibold text-[var(--atlas-ink)]">
                      增量同步与索引校准
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                      <label className="space-y-1">
                        <span className="text-[11px] text-[var(--atlas-ink-muted)]">同步范围</span>
                        <select
                          value={indexScope}
                          onChange={(e) =>
                            setIndexScope(
                              e.target.value as "all" | "fs" | "agents" | "media" | "ranking"
                            )
                          }
                          style={{ backgroundColor: inputBg }}
                          className="w-full px-3 py-1.5 rounded-[var(--atlas-radius-sm)] border border-[var(--atlas-border-strong)] text-[var(--atlas-ink)]"
                        >
                          <option value="all">全量增量同步（文件 + 会话 + 图像）</option>
                          <option value="fs">仅扫描工作区文件</option>
                          <option value="agents">仅同步 AI 会话记录</option>
                          <option value="media">仅提取显微图与 PPT</option>
                          <option value="ranking">仅更新课题活跃度排序</option>
                        </select>
                      </label>
                      <label className="flex items-center gap-2 pt-5 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={runOcrOnTrigger}
                          onChange={(e) => setRunOcrOnTrigger(e.target.checked)}
                          className="accent-[var(--atlas-accent)] w-4 h-4"
                        />
                        <span className="text-[var(--atlas-ink-secondary)]">
                          本次同步附带执行 CPU OCR 提取
                        </span>
                      </label>
                    </div>

                    <div className="text-[11px] text-[var(--atlas-ink-muted)]">
                      {indexStatus?.running
                        ? `正在运行同步任务 (${indexStatus.current_job_id ?? ""})...`
                        : indexStatus?.last_job
                          ? `上次任务：${indexStatus.last_job.scope} · ${indexStatus.last_job.status}`
                          : `上次全量索引：${formatDateTime(health?.last_indexed_at)}`}
                    </div>

                    {indexStatus?.last_job?.error && (
                      <div className="flex items-center gap-1.5 text-xs text-[var(--atlas-danger)]">
                        <ShieldAlert className="w-3.5 h-3.5 shrink-0" />
                        <span>{indexStatus.last_job.error}</span>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Fixed Non-Clipping Footer */}
            <div
              style={{ backgroundColor: headerFooterBg }}
              className="shrink-0 px-5 py-3 border-t border-[var(--atlas-border)] flex items-center justify-between gap-3"
            >
              <button
                type="button"
                onClick={onClose}
                className="px-3.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-medium border border-[var(--atlas-border-strong)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)] transition-colors"
              >
                {tab === "deepseek" || tab === "modules" || tab === "papers" ? "取消" : "关闭"}
              </button>

              {tab === "deepseek" && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveSettings(false)}
                  className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                >
                  {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  保存设置
                </button>
              )}

              {tab === "modules" && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveOptionalModules()}
                  className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                >
                  {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  保存开关
                </button>
              )}

              {tab === "papers" && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSavePaperSettings(false)}
                  className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                >
                  {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  保存设置
                </button>
              )}

              {tab === "sync" && (
                <button
                  type="button"
                  disabled={triggering || Boolean(indexStatus?.running)}
                  onClick={() => void handleTriggerIndex()}
                  className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-[var(--atlas-radius-sm)] text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-90 disabled:opacity-50"
                >
                  <RefreshCw
                    className={`w-3.5 h-3.5 ${
                      triggering || indexStatus?.running ? "animate-spin" : ""
                    }`}
                  />
                  {indexStatus?.running ? "同步进行中..." : "立即增量同步"}
                </button>
              )}
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
