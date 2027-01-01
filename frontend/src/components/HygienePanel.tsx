import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "motion/react";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  GitBranch,
  HardDrive,
  Hexagon,
  Info,
  ShieldAlert,
} from "lucide-react";
import {
  TiltCard,
  UsageHelpPopover,
} from "./TactileUI";
import {
  CopyPathButton,
  scheduleDismissUniversalPeek,
  triggerUniversalPeek,
} from "./UniversalFilePeek";
import { registerUiStateProvider } from "../lib/navHistory";
import { atlasApi } from "../lib/api";
import {
  formatBytes,
  formatNumber,
  formatRelativeTime,
  HYGIENE_SEVERITY_META,
  HYGIENE_TYPE_LABELS,
} from "../lib/format";
import type {
  HygieneFinding,
  HygieneSeverity,
  OpenActionKind,
  ProjectSummary,
} from "../types/atlas";
import type { HygieneExtendedResponse } from "../types/ui";
import {
  EmptyGeometry,
  FileTypeGlyph,
  GeometricSkeleton,
} from "./Glyphs";

interface HygienePanelProps {
  allProjects: ProjectSummary[];
  activeGroupId?: string;
  onOpenProject: (projectId: string) => void;
  onOpenAction: (kind: OpenActionKind, payload: { path?: string }) => void;
}

const SAMPLE_ANNOTATION_RE =
  /\s+(?:\(([^)]*(?:\b\d+\s*x\b|\b(?:files?|copies|wasted|older|stale|archive|extracted|supersedes|duplicate|conflict|snapshot|total)\b|\b(?:GiB|MiB|KiB|GB|MB|KB|B)\b)[^)]*)\)|（([^）]*(?:份|个文件|副本|重复|多占|替代|快照|压缩包|\b\d+\s*x\b|\b(?:GiB|MiB|KiB|GB|MB|KB|B)\b)[^）]*)）)\s*$/i;

/**
 * Strips trailing diagnostic metadata parentheses (` (5 files, 1.0 MiB)`, ` (5x, ...)`, ` （3 份副本）`)
 * from a backend sample path so Explorer navigation and `<FileTypeGlyph />` extension lookup get the clean path.
 */
function extractCleanSamplePath(raw: string): string {
  return raw
    .replace(SAMPLE_ANNOTATION_RE, "")
    .replace(/\s+\(\d+\s*x[^)]*\)\s*$/i, "")
    .replace(/\s+（[^）]*）\s*$/, "")
    .trim();
}

/**
 * Extracts the human-readable file/folder basename from an annotated sample path
 * (strips trailing `(5 files, 1.0 MiB)` and trailing `/` or `\` first).
 */
function extractCleanSampleName(raw: string): string {
  const clean = extractCleanSamplePath(raw).replace(/[\\/]+$/, "");
  const parts = clean.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || clean || raw;
}

/**
 * Localizes English diagnostic annotations appended to sample path lines while
 * preserving the actual filesystem path verbatim.
 */
function localizeSamplePathLine(raw: string): string {
  return raw.replace(SAMPLE_ANNOTATION_RE, (_full, inner: string) => {
    const localized = inner
      .replace(/\bstale snapshot\b/gi, "陈旧整库快照")
      .replace(/\barchive next to extracted dir\b/gi, "同目录已解压的旧压缩包")
      .replace(/\bsupersedes\s+(\d[\d,]*)\s+older\b/gi, "替代 $1 份旧版")
      .replace(/\b(\d[\d,]*)\s+extra\s+copies\b/gi, "多出 $1 份副本")
      .replace(/\b(\d[\d,]*)\s+copies\b/gi, "$1 份副本")
      .replace(/\b(\d[\d,]*)\s+files?\b/gi, "$1 个文件")
      .replace(/\bwasted\s+/gi, "多占 ")
      .replace(/\bexact[- ]duplicate\b/gi, "完全重复")
      .replace(/\bduplicates?\b/gi, "重复");
    return ` （${localized}）`;
  });
}

/**
 * Detects English backend boilerplate prose even when embedded Chinese filenames
 * or folder paths (e.g. private personal directories) appear inside the sentence.
 */
function looksEnglishBoilerplate(text: string): boolean {
  if (!text) return false;
  const stripped = text.replace(/`[^`]+`/g, " ");
  const cjkCount = (stripped.match(/[\u4e00-\u9fff]/g) ?? []).length;
  if (cjkCount === 0) return true;
  const enWords = (stripped.match(/\b[A-Za-z]{3,}\b/g) ?? []).length;
  if (
    enWords >= 4 &&
    /\b(detected|found|groups?|exact[- ]duplicate|extra copies|redundant|wasted|excluded|isolated|conflict|superseded|archive|reparse|junction|verify|manually|review|consider|remove|delete|keep|clean|files?|copies)\b/i.test(
      stripped
    )
  ) {
    return enWords >= cjkCount * 0.5 || enWords >= 6;
  }
  return false;
}

/**
 * Localizes English backend hygiene titles / recommendations into crisp Chinese
 * while preserving embedded backtick paths (`path/file`) and unified `formatBytes` units.
 */
function localizeHygieneFinding(item: HygieneFinding): {
  title: string;
  detail: string;
  recommendation: string;
} {
  const countStr = formatNumber(item.item_count);
  const sizeStr = item.wasted_bytes > 0 ? formatBytes(item.wasted_bytes) : "";
  const combinedSource = `${item.title} ${item.detail}`;
  const groupMatch = combinedSource.match(/(\d[\d,]*)\s+(?:exact[- ]duplicate\s+)?groups?/i);
  const groupStr = groupMatch ? groupMatch[1] : "";

  let title = item.title;
  if (looksEnglishBoilerplate(title)) {
    const dupTitle = `完全相同的文件（${groupStr ? `${groupStr} 组 · 多出 ` : ""}${countStr} 份${sizeStr ? ` · 可清理 ${sizeStr}` : ""}）`;
    const byTypeTitle: Record<string, string> = {
      secret_exposure: `检测到明文凭据/恢复码（已隔离保护 ${countStr} 项）`,
      pii_excluded: `个人隐私与证件文件已自动隔离（${countStr} 项）`,
      sync_conflict: `Syncthing 同步冲突副本（共 ${countStr} 份）`,
      exact_duplicate: dupTitle,
      duplicate_files: dupTitle,
      redundant_build: `临时编译与缓存文件（${countStr} 项${sizeStr ? ` · ${sizeStr}` : ""}）`,
      stale_archive: `旧压缩包备份（${countStr} 份${sizeStr ? ` · ${sizeStr}` : ""}）`,
      version_clutter: `同一文件的多个旧版本（${countStr} 项）`,
      stray_path_bug: `检测到 URL 编码 / 异常路径（${countStr} 项）`,
      office_lock: `Office 临时锁文件（${countStr} 项）`,
      vendored_dump: `第三方代码库与环境文件（${countStr} 项${sizeStr ? ` · ${sizeStr}` : ""}）`,
      reparse_junction: `NTFS 联接点/符号链接保护（${countStr} 项）`,
      stray_root_file: `根目录散落未归类文件（${countStr} 项）`,
    };
    title = byTypeTitle[item.finding_type] ?? title;
  }

  let detail = item.detail;
  if (looksEnglishBoilerplate(detail)) {
    const sampleBackticks = item.sample_paths
      .slice(0, 2)
      .map((p) => `\`${extractCleanSampleName(p)}\``)
      .join("、");
    const dupDetail = `基于内容哈希识别到${
      groupStr
        ? ` ${groupStr} 组完全重复文件（多出 ${countStr} 份字节一致副本）`
        : ` ${countStr} 份字节完全一致的重复副本`
    }${sizeStr ? `，清理后可释放 ${sizeStr}` : ""}。`;
    const byTypeDetail: Record<string, string> = {
      secret_exposure: `检测到 ${countStr} 份包含明文密钥或恢复码的敏感文件${sampleBackticks ? `（如 ${sampleBackticks}）` : ""}，已在索引层永久硬隔离，禁止进入全文检索、向量库与 DeepSeek 请求。`,
      pii_excluded: `检测到 ${countStr} 份个人隐私/证件类文件${sampleBackticks ? `（如 ${sampleBackticks}）` : ""}，已安全排除在科研检索库之外。`,
      sync_conflict: `多设备 Syncthing 同步产生了 ${countStr} 份冲突副本${sizeStr ? `（额外占用 ${sizeStr}）` : ""}，建议与主文件比对后手动清理旧副本。`,
      exact_duplicate: dupDetail,
      duplicate_files: dupDetail,
      redundant_build: `检测到 ${countStr} 项可随时重新编译/生成的构建或仿真缓存产物${sizeStr ? `，占用 ${sizeStr}` : ""}。`,
      stale_archive: `检测到 ${countStr} 份长期未改动的压缩包归档${sizeStr ? `，占用 ${sizeStr}` : ""}。`,
      version_clutter: `检测到 ${countStr} 份同一文件的早期旧版本，已在项目与文件夹列表中自动折叠在最新版之下。`,
      stray_path_bug: `检测到疑似 URL 转义字符（如 \`EP%20Transient\`）或异常路径结构，可能导致脚本或引用路径失配。`,
      office_lock: `检测到 ${countStr} 个 Office 残留临时锁文件（\`~$*\`），关闭对应文档后可直接删除。`,
      vendored_dump: `检测到 ${countStr} 项外部代码仓库或第三方依赖包${sizeStr ? `（占用 ${sizeStr}）` : ""}，已降低其在科研检索中的权重。`,
      reparse_junction: `检测到 ${countStr} 处 NTFS 目录联接点/符号链接，扫描器已自动防环跳过。`,
      stray_root_file: `工作区根目录存在 ${countStr} 份未归入具体课题子目录的散落文件。`,
    };
    detail = byTypeDetail[item.finding_type] ?? detail;
  }

  let recommendation = item.recommendation;
  if (recommendation && looksEnglishBoilerplate(recommendation)) {
    const dupRec = "点击“定位”核验归属课题，仅保留规范目录下的单一权威版本即可释放磁盘空间。";
    const byTypeRec: Record<string, string> = {
      secret_exposure: "建议尽快移出同步盘并存放至密码管理器（如 Bitwarden / 1Password）；本系统已自动阻断其内容入库。",
      pii_excluded: "保持现状即可，系统已自动排除隐私目录，无需手动操作。",
      sync_conflict: "点击下方“定位”按钮在资源管理器中核对修改时间，保留最新定稿并删除 `.sync-conflict-*` 副本。",
      exact_duplicate: dupRec,
      duplicate_files: dupRec,
      redundant_build: "如当前仿真/编译已定稿，可在资源管理器中安全清空中间缓存目录。",
      stale_archive: "确认压缩包内容已解压或冷备份后，可归档至外部硬盘释放空间。",
      version_clutter: "无需立即删除；如需精简目录，可将历史版本移入 `archive/` 子目录。",
      stray_path_bug: "检查产生该目录的导出脚本或同步规则，并在确认无引用后将内容合并回标准路径。",
      office_lock: "关闭正在运行的 Word/PowerPoint/Excel 后删除残留 `~$` 临时文件。",
      vendored_dump: "确认不再离线调试后可清理外部依赖目录，或保留现状（已自动降噪）。",
      reparse_junction: "无需干预，系统只读遍历已自动防范符号链接循环。",
      stray_root_file: "点击“定位”将根目录散落文件归档至对应课题文件夹。",
    };
    recommendation = byTypeRec[item.finding_type] ?? recommendation;
  }

  return { title, detail, recommendation };
}

/**
 * Renders literal Markdown backtick segments (`path/file`) as crisp styled inline <code> pills.
 */
function renderInlineCode(text: string): React.ReactNode {
  if (!text) return null;
  const parts = text.split(/(`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="mx-0.5 px-1.5 py-0.2 rounded font-mono text-[11px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink)]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

export function HygienePanel({
  allProjects,
  activeGroupId = "all",
  onOpenProject,
  onOpenAction: _onOpenAction,
}: HygienePanelProps) {
  void _onOpenAction;
  const [severity, setSeverity] = useState<"all" | HygieneSeverity>("all");
  const [findingType, setFindingType] = useState<string>("");

  const hygieneHistoryRef = useRef({ severity, findingType });
  hygieneHistoryRef.current = { severity, findingType };

  useEffect(() => {
    return registerUiStateProvider("hygienePanel", {
      capture: () => ({ ...hygieneHistoryRef.current }),
      restore: (raw) => {
        if (!raw || typeof raw !== "object") return;
        const snap = raw as Partial<typeof hygieneHistoryRef.current>;
        if (
          snap.severity === "all" ||
          snap.severity === "critical" ||
          snap.severity === "warning" ||
          snap.severity === "info"
        ) {
          setSeverity(snap.severity);
        }
        if (typeof snap.findingType === "string") {
          setFindingType(snap.findingType);
        }
      },
    });
  }, []);
  const [baseline, setBaseline] = useState<HygieneExtendedResponse | null>(null);
  const [data, setData] = useState<HygieneExtendedResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const projectMap = useMemo(
    () => new Map(allProjects.map((p) => [p.id, p])),
    [allProjects]
  );

  const effectiveGroupId = activeGroupId && activeGroupId !== "all" ? activeGroupId : undefined;

  // Always capture unfiltered baseline once so KPI cards & category pills NEVER zero out on filter
  const loadBaseline = useCallback(async () => {
    try {
      const res = (await atlasApi.getHygiene({
        group_id: effectiveGroupId,
        severity: "all",
      })) as HygieneExtendedResponse;
      setBaseline(res);
    } catch {
      // Handled by main loadHygiene error state
    }
  }, [effectiveGroupId]);

  useEffect(() => {
    void loadBaseline();
  }, [loadBaseline]);

  const loadHygiene = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = (await atlasApi.getHygiene({
        group_id: effectiveGroupId,
        severity,
        finding_type: findingType || undefined,
      })) as HygieneExtendedResponse;
      setData(res);
      if (severity === "all" && !findingType) {
        setBaseline(res);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载重复清理列表失败");
    } finally {
      setLoading(false);
    }
  }, [effectiveGroupId, severity, findingType]);

  useEffect(() => {
    void loadHygiene();
  }, [loadHygiene]);

  // Compute invariant unfiltered KPI counts (summing real item_count, never just card count = 1!)
  const invariantStats = useMemo(() => {
    const src = data?.summary ? data : baseline ?? data;
    if (!src) {
      return {
        totalWastedBytes: 0,
        dupBytes: 0,
        privacyItems: 0,
        conflictItems: 0,
        versionItems: 0,
        byType: [] as Array<{ type: string; items: number; cards: number; wasted_bytes: number }>,
      };
    }

    const s = src.summary;
    // Build item-accurate map from baseline items as ground truth fallback
    const itemMap = new Map<string, { items: number; cards: number; wasted_bytes: number }>();
    const baseItems = (baseline ?? src).items ?? [];
    for (const f of baseItems) {
      const cur = itemMap.get(f.finding_type) ?? { items: 0, cards: 0, wasted_bytes: 0 };
      cur.items += Math.max(1, f.item_count || 0);
      cur.cards += 1;
      cur.wasted_bytes += f.wasted_bytes || 0;
      itemMap.set(f.finding_type, cur);
    }

    // Prefer backend invariant summary.by_type when provided
    const byTypeEntries: Array<{ type: string; items: number; cards: number; wasted_bytes: number }> = [];
    if (s?.by_type && Object.keys(s.by_type).length > 0) {
      for (const [type, stat] of Object.entries(s.by_type)) {
        const fallback = itemMap.get(type);
        byTypeEntries.push({
          type,
          items: stat.items ?? fallback?.items ?? stat.count ?? stat.cards ?? 0,
          cards: stat.cards ?? stat.count ?? fallback?.cards ?? 0,
          wasted_bytes: stat.wasted_bytes ?? fallback?.wasted_bytes ?? 0,
        });
      }
    } else if (itemMap.size > 0) {
      for (const [type, stat] of itemMap) {
        byTypeEntries.push({ type, ...stat });
      }
    } else {
      for (const [type, stat] of Object.entries(src.summary_by_type ?? {})) {
        byTypeEntries.push({
          type,
          items: stat.count,
          cards: stat.count,
          wasted_bytes: stat.wasted_bytes,
        });
      }
    }

    byTypeEntries.sort((a, b) => b.wasted_bytes - a.wasted_bytes || b.items - a.items);

    const getItems = (t: string) => byTypeEntries.find((x) => x.type === t)?.items ?? 0;
    const getBytes = (t: string) => byTypeEntries.find((x) => x.type === t)?.wasted_bytes ?? 0;

    return {
      totalWastedBytes: s?.total_wasted_bytes ?? (baseline ?? src).total_wasted_bytes ?? 0,
      dupBytes: getBytes("exact_duplicate") + getBytes("duplicate_files"),
      privacyItems:
        s?.privacy_excluded_count ??
        getItems("secret_exposure") + getItems("pii_excluded"),
      conflictItems: s?.syncthing_conflict_count ?? getItems("sync_conflict"),
      versionItems: s?.version_cluster_count ?? getItems("version_clutter"),
      byType: byTypeEntries,
    };
  }, [data, baseline]);

  const toggleType = (type: string) => {
    setFindingType((prev) => (prev === type ? "" : type));
  };

  return (
    <div className="space-y-4">
      {/* Borderless TiltCard Invariant Unfiltered KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <TiltCard
          maxTilt={3.2}
          tone="amber"
          role="button"
          tabIndex={0}
          onClick={() => {
            setSeverity("all");
            setFindingType("");
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              setSeverity("all");
              setFindingType("");
            }
          }}
          className="text-left p-3.5 cursor-pointer"
        >
          <div className="relative z-10 flex items-center justify-between text-[11px] text-[var(--atlas-ink-muted)]">
            <span>可清理的重复空间</span>
            <HardDrive className="w-4 h-4 text-[var(--atlas-orbit)]" />
          </div>
          <div className="relative z-10 mt-1.5 text-xl font-semibold tabular-nums text-[var(--atlas-orbit)]">
            {baseline || data ? formatBytes(invariantStats.totalWastedBytes) : "—"}
          </div>
          <div className="relative z-10 mt-0.5 text-[11px] text-[var(--atlas-ink-muted)] tabular-nums">
            其中完全重复 {formatBytes(invariantStats.dupBytes)}
          </div>
        </TiltCard>

        <TiltCard
          maxTilt={3.2}
          tone="rose"
          selected={findingType === "secret_exposure" || findingType === "pii_excluded"}
          role="button"
          tabIndex={0}
          onClick={() => toggleType("secret_exposure")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggleType("secret_exposure");
            }
          }}
          className="text-left p-3.5 cursor-pointer"
        >
          <div className="relative z-10 flex items-center justify-between text-[11px] text-[var(--atlas-ink-muted)]">
            <span>隐私与密钥硬隔离</span>
            <ShieldAlert className="w-4 h-4 text-[var(--atlas-danger)]" />
          </div>
          <div className="relative z-10 mt-1.5 flex items-baseline gap-1.5">
            <span className="text-xl font-semibold tabular-nums text-[var(--atlas-danger)]">
              {formatNumber(invariantStats.privacyItems)}
            </span>
            <span className="text-xs text-[var(--atlas-ink-muted)]">份受保护文件</span>
          </div>
        </TiltCard>

        <TiltCard
          maxTilt={3.2}
          tone="amber"
          selected={findingType === "sync_conflict"}
          role="button"
          tabIndex={0}
          onClick={() => toggleType("sync_conflict")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggleType("sync_conflict");
            }
          }}
          className="text-left p-3.5 cursor-pointer"
        >
          <div className="relative z-10 flex items-center justify-between text-[11px] text-[var(--atlas-ink-muted)]">
            <span>Syncthing 冲突副本</span>
            <Copy className="w-4 h-4 text-[var(--atlas-orbit)]" />
          </div>
          <div className="relative z-10 mt-1.5 flex items-baseline gap-1.5">
            <span className="text-xl font-semibold tabular-nums text-[var(--atlas-ink)]">
              {formatNumber(invariantStats.conflictItems)}
            </span>
            <span className="text-xs text-[var(--atlas-ink-muted)]">份冲突副本</span>
          </div>
        </TiltCard>

        <TiltCard
          maxTilt={3.2}
          tone="teal"
          selected={findingType === "version_clutter"}
          role="button"
          tabIndex={0}
          onClick={() => toggleType("version_clutter")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggleType("version_clutter");
            }
          }}
          className="text-left p-3.5 cursor-pointer"
        >
          <div className="relative z-10 flex items-center justify-between text-[11px] text-[var(--atlas-ink-muted)]">
            <span>旧版本文件组</span>
            <GitBranch className="w-4 h-4 text-[var(--atlas-accent)]" />
          </div>
          <div className="relative z-10 mt-1.5 flex items-baseline gap-1.5">
            <span className="text-xl font-semibold tabular-nums text-[var(--atlas-ink)]">
              {formatNumber(invariantStats.versionItems)}
            </span>
            <span className="text-xs text-[var(--atlas-ink-muted)]">份旧版本</span>
          </div>
        </TiltCard>
      </div>

      {/* Borderless Elevated Filter Bar */}
      <div className="atlas-elevated-panel rounded-[var(--atlas-radius-md)] p-3.5 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex items-center gap-1 rounded-full p-1 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-xs">
            {(
              [
                { id: "all", label: "全部" },
                { id: "critical", label: "严重" },
                { id: "warning", label: "警告" },
                { id: "info", label: "提示" },
              ] as const
            ).map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setSeverity(s.id)}
                className={`px-3 py-1 rounded-full transition-colors ${
                  severity === s.id
                    ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] font-medium shadow-2xs border border-[var(--atlas-border-strong)]"
                    : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2">
            {(findingType || severity !== "all") && (
              <button
                type="button"
                onClick={() => {
                  setSeverity("all");
                  setFindingType("");
                }}
                className="text-xs text-[var(--atlas-accent)] hover:underline"
              >
                重置筛选
              </button>
            )}
            <UsageHelpPopover
              items={[
                "点击上方统计卡片可按类别筛选待检查文件",
                "点击右侧文件夹图标可在面板文件夹或资源管理器中查看文件",
                "仅展示待清理文件列表，不会自动修改或删除任何文件",
              ]}
            />
          </div>
        </div>

        {/* Invariant Category Summary Pills (Real affected item counts + wasted bytes) */}
        {invariantStats.byType.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            {invariantStats.byType.map((stat) => {
              const active = findingType === stat.type;
              const label =
                HYGIENE_TYPE_LABELS[stat.type as keyof typeof HYGIENE_TYPE_LABELS] ?? stat.type;
              const pillAria = `${label}，共 ${formatNumber(stat.items)} 份${
                stat.wasted_bytes > 0 ? `，可清理 ${formatBytes(stat.wasted_bytes)}` : ""
              }`;
              return (
                <button
                  key={stat.type}
                  type="button"
                  aria-label={pillAria}
                  aria-pressed={active}
                  onClick={() => toggleType(stat.type)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] border transition-colors tabular-nums ${
                    active
                      ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-medium"
                      : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-border-strong)]"
                  }`}
                >
                  <span>{label}</span>
                  <span className="font-mono text-[10px] opacity-85">
                    {formatNumber(stat.items)} 份
                  </span>
                  {stat.wasted_bytes > 0 && (
                    <span className="font-mono text-[10px] text-[var(--atlas-orbit)]">
                      · {formatBytes(stat.wasted_bytes)}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-[var(--atlas-radius-md)] border border-[var(--atlas-danger)]/40 bg-[var(--atlas-danger-soft)] p-3.5 text-xs text-[var(--atlas-danger)]">
          {error}
        </div>
      )}

      {/* Findings List */}
      {loading && !data ? (
        <GeometricSkeleton rows={4} />
      ) : !data || data.items.length === 0 ? (
        <EmptyGeometry
          title="当前分类下没有需要清理的文件"
          subtitle="可点击上方其他分类标签或“重置筛选”查看全部列表。"
        />
      ) : (
        <div className="space-y-3">
          {data.items.map((item: HygieneFinding) => {
            const sevMeta = HYGIENE_SEVERITY_META[item.severity];
            const typeLabel = HYGIENE_TYPE_LABELS[item.finding_type] ?? item.finding_type;
            const proj = item.project_id ? projectMap.get(item.project_id) : null;
            const isSecurity =
              item.finding_type === "secret_exposure" || item.finding_type === "pii_excluded";
            const localized = localizeHygieneFinding(item);
            const cardTone =
              item.severity === "critical"
                ? "rose"
                : item.severity === "warning"
                  ? "amber"
                  : "neutral";

            return (
              <motion.div
                key={item.id}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
              >
                <TiltCard maxTilt={1.8} tone={cardTone} className="p-4 space-y-3">
                  <div className="relative z-10 flex flex-wrap items-start justify-between gap-2">
                    <div className="space-y-1.5 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {item.severity === "critical" ? (
                          <ShieldAlert className="w-4 h-4 text-[var(--atlas-danger)] shrink-0" />
                        ) : item.severity === "warning" ? (
                          <AlertTriangle className="w-4 h-4 text-[var(--atlas-orbit)] shrink-0" />
                        ) : (
                          <Info className="w-4 h-4 text-[var(--atlas-accent)] shrink-0" />
                        )}
                        <h3 className="text-sm font-semibold text-[var(--atlas-ink)]">
                          {renderInlineCode(localized.title)}
                        </h3>
                        <span
                          className="px-2 py-0.5 rounded-full text-[10px] font-medium"
                          style={{
                            backgroundColor: sevMeta.softVar,
                            color: sevMeta.colorVar,
                          }}
                        >
                          {sevMeta.label}
                        </span>
                        <span className="atlas-soft-chip px-2 py-0.5 rounded-full text-[10px] text-[var(--atlas-ink-secondary)]">
                          {typeLabel}
                        </span>
                        {isSecurity && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] bg-[var(--atlas-verified-soft)] text-[var(--atlas-verified)] font-medium">
                            <CheckCircle2 className="w-3 h-3" /> 已安全隔离
                          </span>
                        )}
                      </div>

                      <p className="text-xs leading-relaxed text-[var(--atlas-ink-secondary)]">
                        {renderInlineCode(localized.detail)}
                      </p>
                    </div>

                    <div className="flex flex-col items-end gap-1 shrink-0 tabular-nums">
                      {item.wasted_bytes > 0 && (
                        <span className="text-xs font-mono font-semibold text-[var(--atlas-orbit)]">
                          {formatBytes(item.wasted_bytes)}
                        </span>
                      )}
                      <span className="text-[11px] text-[var(--atlas-ink-muted)]">
                        涉及 {formatNumber(item.item_count)} 项 · {formatRelativeTime(item.detected_at)}
                      </span>
                      {proj && (
                        <button
                          type="button"
                          onClick={() => onOpenProject(proj.id)}
                          className="inline-flex items-center gap-1 text-[11px] text-[var(--atlas-accent)] hover:underline"
                        >
                          <Hexagon className="w-3 h-3" /> {proj.short_label || proj.name}
                        </button>
                      )}
                    </div>
                  </div>

                  {localized.recommendation && (
                    <div className="relative z-10 atlas-soft-row rounded-[var(--atlas-radius-sm)] px-3 py-2 text-xs leading-relaxed text-[var(--atlas-ink-secondary)]">
                      <span className="font-semibold text-[var(--atlas-ink)] mr-1.5">
                        处置建议：
                      </span>
                      {renderInlineCode(localized.recommendation)}
                    </div>
                  )}

                  {(item.sample_items && item.sample_items.length > 0
                    ? item.sample_items.length
                    : item.sample_paths.length) > 0 && (
                    <div className="relative z-10 space-y-1">
                      <div className="text-[10.5px] font-medium text-[var(--atlas-ink-muted)]">
                        样本路径
                      </div>
                      <div className="space-y-1">
                        {(item.sample_paths.length > 0
                          ? item.sample_paths.slice(0, 6)
                          : (item.sample_items ?? [])
                              .slice(0, 6)
                              .map(
                                (si) =>
                                  si.rel_path || si.abs_path || si.name || ""
                              )
                        ).map((p, idx) => {
                          const rawLine = p || "";
                          const sampleItem = item.sample_items?.[idx] ?? null;
                          const cleanPath = extractCleanSamplePath(rawLine);
                          const sampleName =
                            sampleItem?.name || extractCleanSampleName(rawLine);
                          const isAbsWin = /^[A-Za-z]:[\\/]/.test(cleanPath);
                          const relPath =
                            sampleItem?.rel_path ||
                            (!isAbsWin ? cleanPath : undefined);
                          const absPath =
                            sampleItem?.abs_path ||
                            (isAbsWin ? cleanPath : undefined);
                          const resolvedProjId =
                            (sampleItem as { project_id?: string | null } | null)
                              ?.project_id || item.project_id;

                          return (
                            <div
                              key={`${rawLine}-${idx}`}
                              onMouseEnter={(e) =>
                                triggerUniversalPeek(
                                  {
                                    fileId: sampleItem?.file_id ?? null,
                                    name: sampleName,
                                    relPath,
                                    absPath,
                                    ext: sampleItem?.ext,
                                    sizeBytes: sampleItem?.size_bytes,
                                    mtimeIso: sampleItem?.mtime_iso,
                                    projectId: resolvedProjId,
                                    projectName: proj?.name || null,
                                    humanSummary:
                                      sampleItem?.human_summary ||
                                      localized.title,
                                  },
                                  e.currentTarget
                                )
                              }
                              onMouseLeave={() =>
                                scheduleDismissUniversalPeek()
                              }
                              className="atlas-soft-row flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-[var(--atlas-radius-sm)] text-[11px] hover:ring-1 hover:ring-[var(--atlas-accent)]/45 transition-all cursor-pointer"
                            >
                              <div className="flex items-center gap-2 min-w-0 flex-1">
                                <FileTypeGlyph
                                  name={sampleName}
                                  ext={sampleItem?.ext}
                                  relPath={relPath || cleanPath}
                                  size={16}
                                />
                                <span className="font-mono text-[var(--atlas-ink-secondary)] truncate">
                                  {localizeSamplePathLine(rawLine)}
                                </span>
                              </div>
                              <CopyPathButton
                                absPath={absPath || cleanPath}
                                relPath={relPath}
                                fileId={sampleItem?.file_id ?? null}
                                fileName={sampleName}
                                projectId={resolvedProjId}
                                iconOnly
                                className="!w-6 !h-6 !p-0"
                              />
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </TiltCard>
              </motion.div>
            );
          })}
        </div>
      )}
    </div>
  );
}
