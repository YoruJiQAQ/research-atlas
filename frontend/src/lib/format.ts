import type {
  AgentKind,
  AnchorKind,
  FileArchetype,
  HygieneFindingType,
  HygieneSeverity,
  MediaAssetRecord,
  MediaModality,
  ProjectOwnership,
  ProjectStatus,
  SearchModality,
  VerificationTier,
} from "../types/atlas";

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—";
  const abs = Math.abs(bytes);
  if (abs < 1024) return `${Math.round(bytes)} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = abs / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2;
  return `${bytes < 0 ? "-" : ""}${value.toFixed(digits)} ${units[idx]}`;
}

export function formatNumber(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  return new Intl.NumberFormat("zh-CN").format(n);
}

export function formatScore(n: number | null | undefined, digits = 2): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  return n.toFixed(digits);
}

export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 100) return `${ms.toFixed(1)} ms`;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

export function formatTokens(tokens: number | null | undefined): string {
  if (!tokens || !Number.isFinite(tokens)) return "—";
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`;
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}k`;
  return String(Math.round(tokens));
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "未知时间";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const diffSec = Math.floor((Date.now() - date.getTime()) / 1000);
  if (diffSec < 0) {
    const absDays = Math.ceil(Math.abs(diffSec) / 86400);
    if (absDays <= 1) return "1 天内";
    return `${absDays} 天后`;
  }
  if (diffSec < 60) return "刚刚";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr} 小时前`;
  const diffDay = Math.floor(diffHr / 24);
  if (diffDay < 30) return `${diffDay} 天前`;
  const diffMon = Math.floor(diffDay / 30);
  if (diffMon < 12) return `${diffMon} 个月前`;
  const diffYr = Math.floor(diffDay / 365);
  return `${diffYr} 年前`;
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${y}-${m}-${day} ${hh}:${mm}`;
}

function parseIsoDateSafe(
  iso: string | null | undefined
): { date: Date; dateOnly: boolean } | null {
  if (!iso) return null;
  const trimmed = iso.trim();
  if (!trimmed) return null;
  const ymdMatch = trimmed.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (ymdMatch) {
    const y = Number(ymdMatch[1]);
    const m = Number(ymdMatch[2]);
    const day = Number(ymdMatch[3]);
    const d = new Date(y, m - 1, day);
    if (!Number.isNaN(d.getTime())) {
      return { date: d, dateOnly: true };
    }
    return null;
  }
  const d = new Date(trimmed);
  if (Number.isNaN(d.getTime())) return null;
  return { date: d, dateOnly: false };
}

export function isIsoRecentDays(
  iso: string | null | undefined,
  days = 7,
  explicitFlag?: boolean | null,
  daysAgo?: number | null
): boolean {
  if (days === 7 && typeof explicitFlag === "boolean") {
    return explicitFlag;
  }
  if (typeof daysAgo === "number" && Number.isFinite(daysAgo)) {
    return daysAgo <= days && daysAgo >= -1;
  }
  const parsed = parseIsoDateSafe(iso);
  if (!parsed) return false;
  const diffDays = (Date.now() - parsed.date.getTime()) / 86_400_000;
  return diffDays <= days && diffDays >= -1;
}

export function formatDateWithRelative(
  iso: string | null | undefined,
  opts?: {
    alwaysIncludeYear?: boolean;
    dateYmd?: string | null;
    daysAgo?: number | null;
  }
): string {
  const parsed = parseIsoDateSafe(iso) ?? parseIsoDateSafe(opts?.dateYmd);
  if (!parsed) {
    if (typeof opts?.daysAgo === "number" && Number.isFinite(opts.daysAgo)) {
      const dAgo = opts.daysAgo;
      if (dAgo < 1) return "今天";
      if (dAgo < 30) return `${Math.max(1, Math.round(dAgo))} 天前`;
      if (dAgo < 365) return `${Math.max(1, Math.floor(dAgo / 30))} 个月前`;
      return `${Math.max(1, Math.floor(dAgo / 365))} 年前`;
    }
    return "";
  }

  const { date, dateOnly } = parsed;
  const now = new Date();
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const sameYear = y === now.getFullYear();
  const datePart = opts?.alwaysIncludeYear || !sameYear ? `${y}-${m}-${day}` : `${m}-${day}`;

  let rel: string;
  if (dateOnly) {
    const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const targetStart = new Date(y, date.getMonth(), date.getDate()).getTime();
    const calDays = Math.round((todayStart - targetStart) / 86_400_000);
    if (calDays < 0) {
      rel = `${Math.abs(calDays)} 天后`;
    } else if (calDays === 0) {
      rel = "今天";
    } else if (calDays < 30) {
      rel = `${calDays} 天前`;
    } else if (calDays < 365) {
      rel = `${Math.max(1, Math.floor(calDays / 30))} 个月前`;
    } else {
      rel = `${Math.max(1, Math.floor(calDays / 365))} 年前`;
    }
  } else {
    const diffSec = Math.floor((now.getTime() - date.getTime()) / 1000);
    if (diffSec < 0) {
      const absSec = Math.abs(diffSec);
      if (absSec < 3600) rel = "刚刚";
      else if (absSec < 86400) rel = "今天";
      else rel = `${Math.ceil(absSec / 86400)} 天后`;
    } else if (diffSec < 60) {
      rel = "刚刚";
    } else if (diffSec < 3600) {
      rel = `${Math.floor(diffSec / 60)} 分钟前`;
    } else if (diffSec < 86400) {
      rel = `${Math.floor(diffSec / 3600)} 小时前`;
    } else {
      const diffDay = Math.floor(diffSec / 86400);
      if (diffDay < 30) rel = `${diffDay} 天前`;
      else if (diffDay < 365) rel = `${Math.max(1, Math.floor(diffDay / 30))} 个月前`;
      else rel = `${Math.max(1, Math.floor(diffDay / 365))} 年前`;
    }
  }

  return `${datePart} · ${rel}`;
}

export function formatShortDateRange(
  oldestIso: string | null | undefined,
  latestIso: string | null | undefined
): string {
  const p1 = parseIsoDateSafe(oldestIso);
  const p2 = parseIsoDateSafe(latestIso);
  if (!p1 && !p2) return "";

  const toYm = (d: Date) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;

  if (p1 && !p2) return toYm(p1.date);
  if (!p1 && p2) return toYm(p2.date);

  const a = p1!.date.getTime() <= p2!.date.getTime() ? p1!.date : p2!.date;
  const b = p1!.date.getTime() <= p2!.date.getTime() ? p2!.date : p1!.date;
  const ymA = toYm(a);
  const ymB = toYm(b);
  return ymA === ymB ? ymA : `${ymA} ~ ${ymB}`;
}

export function dedupeVendorModel(
  vendor: string | null | undefined,
  model: string | null | undefined
): string {
  const v = (vendor ?? "").trim();
  const m = (model ?? "").trim();
  if (!v && !m) return "";
  if (!v) return m;
  if (!m) return v;

  const norm = (s: string) => s.toLowerCase().replace(/[\s/_-]+/g, "");
  const nv = norm(v);
  const nm = norm(m);
  if (nv === nm) return v.length >= m.length ? v : m;
  if (nm.startsWith(nv) || nm.includes(nv)) return m;
  if (nv.startsWith(nm) || nv.includes(nm)) return v;

  // Deduplicate repeated leading word (e.g., "Helios" + "Helios 5 UC" -> "Helios 5 UC")
  const vWords = v.split(/\s+/).filter(Boolean);
  const mWords = m.split(/\s+/).filter(Boolean);
  if (
    vWords.length > 0 &&
    mWords.length > 0 &&
    vWords[vWords.length - 1].toLowerCase() === mWords[0].toLowerCase()
  ) {
    return [...vWords.slice(0, -1), ...mWords].join(" ");
  }
  return `${v} ${m}`;
}

export function isDiffractionMedia(media: MediaAssetRecord): {
  isDiffraction: boolean;
  cameraLengthMm: string | null;
} {
  const meta = media.instrument_meta ?? {};
  const metaFlag = Boolean(meta.is_diffraction);
  const outOfPhysicalBounds =
    media.pixel_size_nm !== null &&
    media.pixel_size_nm !== undefined &&
    (media.pixel_size_nm > 5_000_000 || media.pixel_size_nm < 0.001);
  const nameLower = `${media.name} ${media.rel_path}`.toLowerCase();
  const nameMatch =
    /\b(saed|dp|diffraction|fft)\b/.test(nameLower) ||
    /\d+\s*mm\s*ceta/.test(nameLower);
  const isDiffraction = metaFlag || outOfPhysicalBounds || nameMatch;

  let cameraLengthMm: string | null = null;
  if (meta.camera_length_mm !== undefined && meta.camera_length_mm !== null) {
    cameraLengthMm = `${meta.camera_length_mm} mm`;
  } else {
    const cm = `${media.name} ${media.rel_path}`.match(/(\d{2,4})\s*mm/i);
    if (cm) cameraLengthMm = `${cm[1]} mm`;
  }
  return { isDiffraction, cameraLengthMm };
}

export function shortenInstrumentLabel(
  vendor: string | null | undefined,
  model: string | null | undefined
): string {
  let label = dedupeVendorModel(vendor, model);
  if (!label) return "";
  // Strip verbose manufacturer prefixes & serial numbers so kV / mag / pixel scale stay visible on cards
  label = label
    .replace(/^Carl\s+Zeiss\s+/i, "Zeiss ")
    .replace(/^FEI\s*\/\s*Thermo\s*Fisher\s+/i, "")
    .replace(/^Thermo\s*Fisher\s+(?:Scientific\s+)?/i, "")
    .replace(/^FEI\s+(?=Talos|Helios|Titan|Tecnai)/i, "")
    .replace(/\bTalos\s+TEM\/STEM\b/i, "Talos F200X")
    .replace(/\bGeminiSEM\s*(\d+)[-_]\d{5,}\b/i, "GeminiSEM $1")
    .replace(/[-_]\d{6,}\b/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
  return label;
}

export function formatInstrumentPill(media: MediaAssetRecord): string {
  const parts: string[] = [];
  const vendorModel = shortenInstrumentLabel(media.instrument_vendor, media.instrument_model);
  if (vendorModel) parts.push(vendorModel);

  const diff = isDiffractionMedia(media);
  if (diff.isDiffraction) {
    parts.push(diff.cameraLengthMm ? `SAED 衍射 · ${diff.cameraLengthMm}` : "SAED 衍射");
  } else if (media.magnification) {
    const mag =
      media.magnification.includes("×") || media.magnification.toLowerCase().includes("x")
        ? media.magnification
        : `${media.magnification}×`;
    parts.push(mag);
  }

  if (media.accelerating_kv !== null && media.accelerating_kv !== undefined) {
    parts.push(
      `${Number(media.accelerating_kv).toFixed(media.accelerating_kv % 1 === 0 ? 0 : 1)} kV`
    );
  }

  if (
    !diff.isDiffraction &&
    media.pixel_size_nm !== null &&
    media.pixel_size_nm !== undefined &&
    media.pixel_size_nm >= 0.001 &&
    media.pixel_size_nm <= 5_000_000
  ) {
    const px = media.pixel_size_nm;
    parts.push(
      px >= 1000
        ? `${(px / 1000).toFixed(2)} µm/px`
        : `${px < 10 ? px.toFixed(2) : px.toFixed(1)} nm/px`
    );
  }
  if (media.detector && parts.length < 3) {
    parts.push(media.detector);
  }
  return parts.join(" · ");
}

export function cleanCaptionText(raw: string | null | undefined): string {
  if (!raw) return "";
  return raw
    .replace(/[\u000b\u000c\r]+/g, " ")
    .replace(/\b(\d{1,3})\s*[—–-]\s*\1\s+/g, "Slide $1 · ")
    .replace(/\bSlide\s+(\d{1,3})\s*[—–:-]\s*\1\b/gi, "Slide $1")
    .replace(/\s{2,}/g, " ")
    .trim();
}

export function formatFallbackReason(reason: string | null | undefined): string {
  if (!reason) return "已展示本地检索结果";
  const key = reason.trim().toLowerCase();
  if (key.includes("no_local_candidates") || key.includes("no_candidates")) {
    return "本地索引中未找到匹配文件或对话";
  }
  if (
    key.includes("api_key_not_configured") ||
    key.includes("key_not_configured") ||
    key.includes("no_api_key") ||
    key.includes("missing_key")
  ) {
    return "未配置 DeepSeek API Key，当前显示本地检索结果";
  }
  if (key.includes("offline")) {
    return "已开启离线模式，当前显示本地检索结果";
  }
  if (key.includes("timeout")) {
    return "DeepSeek 响应超时，已自动回退至本地检索结果";
  }
  if (key.includes("401") || key.includes("auth") || key.includes("invalid_api_key")) {
    return "DeepSeek API 鉴权未通过，请检查密钥配置";
  }
  if (
    key.includes("empty_json") ||
    key.includes("parse") ||
    key.includes("invalid_json")
  ) {
    return "智能重排未返回有效摘要，已展示本地检索结果";
  }
  if (
    key.includes("deepseek_api_error") ||
    key.includes("connection") ||
    key.includes("network") ||
    key.includes("rate") ||
    key.includes("429") ||
    key.includes("500") ||
    key.includes("502") ||
    key.includes("503")
  ) {
    return "DeepSeek 服务响应异常，已自动回退至本地检索结果";
  }
  if (/[_:]/.test(reason)) {
    return "已自动回退至本地检索结果";
  }
  return reason;
}

export function isScratchDeckName(name: string | null | undefined): boolean {
  if (!name) return false;
  const lower = name.toLowerCase();
  return (
    lower === "candidate.pptx" ||
    lower === "log_only.pptx" ||
    lower === "round_only.pptx" ||
    lower === "smoke.pptx" ||
    lower.includes("_smoke.") ||
    lower.startsWith("smoke_") ||
    lower.startsWith("smoke.") ||
    lower.startsWith("tmp_") ||
    lower.startsWith("~$")
  );
}

export function isWorkingCopyDeckName(name: string | null | undefined): boolean {
  if (!name) return false;
  const lower = name.toLowerCase();
  return (
    /(?:^|[\s_-])copy(?:\s*\d*)?\.pptx$/i.test(lower) ||
    /_slides(?:\s*v\d+)?\.pptx$/i.test(lower) ||
    /(?:^|[\s_-])marked\.pptx$/i.test(lower) ||
    /^montage[_-]/i.test(lower) ||
    /\bv[12]\.pptx$/i.test(lower) ||
    /(?:副本|草稿|临时|测试|backup|bak|draft)/i.test(lower)
  );
}

export const HIDDEN_INSTRUMENT_META_KEYS = new Set<string>([
  "tag_source",
  "fei_sections",
  "raw_header",
  "debug",
  "parse_notes",
  "parser_version",
  "emd_paths",
  "selected_stream_path",
]);

export const INSTRUMENT_META_LABELS: Record<string, string> = {
  format: "文件格式",
  has_embedded_thumbnail: "内嵌预览",
  top_groups: "HDF5 数据组",
  image_stream_count: "图像流数",
  reciprocal_pixel_inv_nm: "倒空间像素 (nm⁻¹)",
  holder_type: "样品杆",
  source_type: "电子源",
  acquisition_unit: "采集单位",
  dtype: "位深",
  shape: "矩阵尺寸",
  tag_source: "元数据来源",
  fei_sections: "FEI 原始区块",
  is_diffraction: "衍射模式",
  camera_length_mm: "相机长度 (mm)",
  camera_length_m: "相机长度 (m)",
  pixel_unit: "原始标尺单位",
  pixel_size_m: "原始像素尺寸",
  phases: "标定物相",
  ebsd_phases: "EBSD 标定物相",
  step_size_um: "扫描步长 (µm)",
  spot_size: "束斑尺寸",
  dwell_time_us: "驻留时间 (µs)",
  beam_current_pa: "束流 (pA)",
  high_tension_kv: "加速高压 (kV)",
  acquisition_mode: "采集模式",
  detector_name: "探测器名称",
  image_description: "原始描述",
  software: "采集软件",
  operator: "操作者",
  sample: "样品名",
  tilt_deg: "倾角 (°)",
};

export function formatInstrumentMetaValue(key: string, value: unknown): string {
  if (typeof value === "boolean") return value ? "是" : "否";
  if (Array.isArray(value)) return value.join(", ");
  if (value && typeof value === "object") return JSON.stringify(value);
  const raw = String(value ?? "").trim();
  const valueMap: Record<string, string> = {
    velox_emd: "Velox EMD (HDF5)",
    cameraimage: "Ceta 相机成像",
    scanningimage: "STEM 扫描成像",
    diffraction: "SAED 选区衍射",
    saed: "SAED 选区衍射",
    stem: "STEM 扫描透射",
    tem: "TEM 透射成像",
    sem: "SEM 扫描电镜",
  };
  const mapped = valueMap[raw.toLowerCase()];
  if (mapped) return mapped;
  if (/tiff\s+preview\s+unavailable/i.test(raw)) return "暂无法解码该 TIFF 预览";
  if (key === "format" && raw.toLowerCase() === "emd") return "Velox EMD (HDF5)";
  return raw;
}

/**
 * Formats optical/EM magnifications cleanly across scientific notation (`1.0581e+06X`),
 * `Mx`/`kx` suffixes, and floating-point raw strings (`5472.49×` -> `5,472×`).
 */
export function formatMagnification(
  raw: string | number | null | undefined
): string {
  if (raw === null || raw === undefined) return "";
  let val: number | null = null;
  if (typeof raw === "number") {
    val = Number.isFinite(raw) && raw > 0 ? raw : null;
  } else {
    const cleaned = raw.trim().replace(/,/g, "");
    if (!cleaned) return "";
    const match = cleaned.match(
      /^(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([kKmM])?\s*[x×]?$/
    );
    if (!match) return "";
    const base = Number.parseFloat(match[1]);
    if (!Number.isFinite(base) || base <= 0) return "";
    const unit = (match[2] || "").toLowerCase();
    val = unit === "m" ? base * 1e6 : unit === "k" ? base * 1e3 : base;
  }
  if (val === null || !Number.isFinite(val) || val <= 0) return "";
  if (val >= 1e6) return `${(val / 1e6).toFixed(2)} Mx`;
  if (val >= 100) return `${Math.round(val).toLocaleString("en-US")}×`;
  return `${Number(val.toFixed(1))}×`;
}

export function formatProvenanceMethod(method: string | null | undefined): string {
  if (!method) return "来源匹配";
  const key = method.trim().toLowerCase();
  const map: Record<string, string> = {
    exact_embed: "字节完全匹配",
    sha256: "字节完全匹配",
    dhash: "视觉哈希匹配",
    dhash_match: "视觉哈希匹配",
    dhash_ambiguous: "并列候选",
    dhash_tied: "并列候选",
    filename: "文件名匹配",
    sibling: "同目录说明",
    sibling_log: "同目录说明",
    folder_context: "目录上下文",
  };
  return map[key] ?? method;
}

export function formatProvenanceState(state: string | null | undefined): string {
  if (!state) return "";
  const key = state.trim().toLowerCase();
  const map: Record<string, string> = {
    verified: "已验证",
    exact_embed: "嵌入原图",
    unique: "唯一匹配",
    dhash_match: "唯一哈希",
    dhash_ambiguous: "并列候选",
    dhash_tied: "并列候选",
    ambiguous: "并列候选",
    tied: "并列候选",
    candidate: "候选出处",
    folder_context: "目录上下文",
  };
  return map[key] ?? state;
}

/** Thumbnail cache generation shared with backend `THUMB_CACHE_GEN` (bump to discard stale browser caches). */
export const THUMB_CACHE_VERSION = 6;

const THUMB_ROUTE_RE =
  /\/api\/(?:files\/[^/?#]+(?:\/pages\/\d+)?|media\/[^/?#]+|slides\/[^/?#]+\/\d+)\/thumb(?=[?#]|$)/i;

/** Ensure any /api/.../thumb URL carries `v=THUMB_CACHE_VERSION` (upgrading older v=1|2|3). */
export function applyThumbCacheVersion(url: string): string {
  if (!THUMB_ROUTE_RE.test(url)) return url;
  const hashIdx = url.indexOf("#");
  const base = hashIdx >= 0 ? url.slice(0, hashIdx) : url;
  const hash = hashIdx >= 0 ? url.slice(hashIdx) : "";
  const m = base.match(/([?&])v=(\d+)/i);
  if (m) {
    const cur = Number(m[2]);
    if (Number.isFinite(cur) && cur >= THUMB_CACHE_VERSION) return url;
    return `${base.replace(/([?&])v=\d+/i, `$1v=${THUMB_CACHE_VERSION}`)}${hash}`;
  }
  return `${base}${base.includes("?") ? "&" : "?"}v=${THUMB_CACHE_VERSION}${hash}`;
}

export function normalizeThumbUrl(url: string | null | undefined, maxWidth = 360): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  if (!trimmed) return null;
  // Strictly reject raw Windows drive paths (C:\...) or UNC paths (\\...) so cards NEVER load raw full-res files!
  if (/^[A-Za-z]:[\\/]/.test(trimmed) || trimmed.startsWith("\\\\") || trimmed.startsWith("file://")) {
    return null;
  }
  if (trimmed.startsWith("data:")) return trimmed;

  let normalized =
    trimmed.startsWith("http://") || trimmed.startsWith("https://") || trimmed.startsWith("/")
      ? trimmed
      : `/${trimmed}`;

  // Guard: only accept genuine thumbnail/API routes — reject bare relative raw file paths like /figures/plot.png!
  if (
    !normalized.startsWith("http://") &&
    !normalized.startsWith("https://") &&
    !normalized.startsWith("/api/") &&
    !normalized.startsWith("/thumbs/")
  ) {
    return null;
  }

  // Rewrite any accidental /api/files/{id}/raw or /api/media/{id}/raw to bounded /thumb?w= endpoint!
  normalized = normalized.replace(
    /\/api\/(files|media)\/([^/?#]+)\/raw(?=[?#]|$)/i,
    `/api/$1/$2/thumb?w=${maxWidth}`
  );

  // Ensure /api/files/{id}/thumb or /api/media/{id}/thumb always carries bounded ?w= so 47MiB RGBA plots stay <0.4MiB VRAM!
  if (/\/api\/(?:files|media)\/[^/?#]+\/thumb(?=[?#]|$)/i.test(normalized) && !/[?&]w=\d+/i.test(normalized)) {
    normalized += `${normalized.includes("?") ? "&" : "?"}w=${maxWidth}`;
  }
  return applyThumbCacheVersion(normalized);
}

export const VISUAL_PREVIEW_EXTS = new Set<string>([
  ".tif",
  ".tiff",
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".bmp",
  ".svg",
  ".gif",
  ".psd",
  ".emf",
  ".wmf",
  ".emd",
  ".h5oina",
  ".dm3",
  ".dm4",
  ".pdf",
  ".docx",
  ".doc",
  ".rtf",
  ".odt",
  ".pptx",
  ".ppt",
  ".xlsx",
  ".xls",
  ".ods",
  ".csv",
  ".tsv",
  ".dat",
  ".xy",
  ".x_y",
  ".prn",
  ".jdx",
  ".xrdml",
  ".jip",
  ".mph",
  ".opju",
  ".oggu",
  ".opj",
  ".oipx",
  ".ipynb",
  ".lut",
  ".mp4",
  ".avi",
]);

export const NON_VISUAL_TEXT_EXTS = new Set<string>([
  ".md",
  ".markdown",
  ".txt",
  ".rst",
  ".py",
  ".m",
  ".mlx",
  ".cpp",
  ".c",
  ".h",
  ".hpp",
  ".cu",
  ".cuh",
  ".f90",
  ".ts",
  ".tsx",
  ".js",
  ".jsx",
  ".mjs",
  ".cjs",
  ".css",
  ".java",
  ".ijm",
  ".json",
  ".jsonl",
  ".toml",
  ".yaml",
  ".yml",
  ".ini",
  ".cfg",
  ".xml",
  ".tex",
  ".bib",
  ".log",
  ".sh",
  ".bat",
  ".ps1",
]);

export function extractNormalizedExt(extOrName: string | null | undefined): string {
  if (!extOrName) return "";
  const trimmed = extOrName.trim().toLowerCase();
  if (!trimmed) return "";
  if (trimmed.startsWith(".") && !trimmed.slice(1).includes(".")) return trimmed;
  const dot = trimmed.lastIndexOf(".");
  if (dot >= 0 && dot < trimmed.length - 1) {
    return trimmed.slice(dot);
  }
  return "";
}

export function isNonVisualTextExt(extOrName: string | null | undefined): boolean {
  const ext = extractNormalizedExt(extOrName);
  return ext ? NON_VISUAL_TEXT_EXTS.has(ext) : false;
}

export function isVisualPreviewableExt(extOrName: string | null | undefined): boolean {
  const ext = extractNormalizedExt(extOrName);
  if (!ext || NON_VISUAL_TEXT_EXTS.has(ext)) return false;
  return VISUAL_PREVIEW_EXTS.has(ext);
}

export function resolveFileThumbUrl(opts: {
  thumbUrl?: string | null;
  fileId?: string | null;
  mediaId?: string | null;
  ext?: string | null;
  name?: string | null;
  width?: number;
  page?: number | null;
}): string | null {
  const extHint = extractNormalizedExt(opts.ext || opts.name);
  // Never fire /thumb requests on .md or text/code files!
  if (extHint && NON_VISUAL_TEXT_EXTS.has(extHint)) {
    return null;
  }

  const w = opts.width ?? 360;
  const pageNum =
    opts.page && Number.isFinite(opts.page) && opts.page > 0 ? Math.floor(opts.page) : null;
  const rawFid = (opts.fileId ?? "").trim();
  const cleanFid = rawFid
    ? (rawFid.includes(":") ? rawFid.split(":")[0] : rawFid)
    : "";
  const validFid =
    cleanFid && !cleanFid.startsWith("syn-") && !cleanFid.startsWith("ev-") ? cleanFid : "";

  const rawMid = (opts.mediaId ?? "").trim();
  const cleanMid = rawMid
    ? (rawMid.includes(":") ? rawMid.split(":")[0] : rawMid)
    : "";
  const validMid =
    cleanMid && !cleanMid.startsWith("syn-") && !cleanMid.startsWith("ev-") ? cleanMid : "";

  const direct = normalizeThumbUrl(opts.thumbUrl, w);
  if (direct) {
    let out = direct;
    // If caller requested an explicit width or page on a /thumb endpoint, apply it cleanly
    if (/\/api\/(?:files|media)\/[^/?#]+\/thumb/i.test(out)) {
      if (opts.width) {
        out = /[?&]w=\d+/i.test(out)
          ? out.replace(/([?&])w=\d+/i, `$1w=${w}`)
          : `${out}${out.includes("?") ? "&" : "?"}w=${w}`;
      }
      if (pageNum !== null) {
        out = /[?&]page=\d+/i.test(out)
          ? out.replace(/([?&])page=\d+/i, `$1page=${pageNum}`)
          : `${out}${out.includes("?") ? "&" : "?"}page=${pageNum}`;
      }
      out = applyThumbCacheVersion(out);
    }
    return out;
  }

  if (validMid) {
    return `/api/media/${encodeURIComponent(validMid)}/thumb?w=${w}&v=${THUMB_CACHE_VERSION}`;
  }

  if (!validFid) return null;
  if (!isVisualPreviewableExt(opts.ext || opts.name)) return null;
  const pageParam = pageNum !== null ? `&page=${pageNum}` : "";
  return `/api/files/${encodeURIComponent(validFid)}/thumb?w=${w}${pageParam}&v=${THUMB_CACHE_VERSION}`;
}

const BANNED_BOILERPLATE_PATTERNS = [
  /[（(]?\s*已索引[,，]?\s*点击展开文本预览\s*[)）]?/gi,
  /pr[ée]sentation\s+powerpoint/gi,
  /general\s+information\s+and\s+instructions/gi,
  /microsoft\s+word\s*-\s*/gi,
  // Banish raw tabular row/column/range dumps ("数据表 (约 23,752 行, 4 列: frame, abstime · frame=[1, 23751])")
  /数据表\s*[（(][^）)]*(?:行|列|frame|abstime|time)[^）)]*[)）][:：·\s]*/gi,
  /\b[A-Za-z_][A-Za-z0-9_]*\s*=\s*\[[^\]]*\]/g,
];

export function inferSpecimenAndParamsFromPath(
  name?: string | null,
  relPath?: string | null
): { specimen: string; params: string; kind: string } {
  const full = `${relPath ?? ""}/${name ?? ""}`.replace(/\\/g, "/");

  const dirSegs = (relPath ?? "")
    .replace(/\\/g, "/")
    .split("/")
    .filter(Boolean);
  const leafDir = dirSegs[dirSegs.length - 1] || "数据表格";

  if (/timetable|course|schedule|syllabus|课表|课程|选课|排课/i.test(full)) {
    return {
      specimen: leafDir,
      params: "学期课程课表与选课安排表格",
      kind: "tabular_suite",
    };
  }
  if (/grade|grading|成绩|名单|考勤|attendance/i.test(full)) {
    return {
      specimen: leafDir,
      params: "课程教学名单与成绩统计表",
      kind: "tabular_suite",
    };
  }
  if (/采购|报销|预算|清单|inventory/i.test(full)) {
    return {
      specimen: leafDir,
      params: "实验室采购、报销或物资清单表格",
      kind: "tabular_suite",
    };
  }

  // Domain-neutral specimen / dataset label derived directly from folder name
  const specimen = leafDir;

  // Method & key process parameters detection
  let params = "结构化数值表格与测量记录";
  let kind = "tabular_suite";

  if (/heat\s*transfer|测温|cooling_fit|lcm|ir\b|红外/i.test(full)) {
    kind = "ir_thermography";
    // Never fabricate physical current units from bare numeric filenames unless explicit unit tokens exist
    const explicitUnitMatch = full.match(
      /\b(\d{2,4}(?:\.\d+)?)\s*(A\/mm2|A\/mm²|A_mm2|A|amp|amps)\b/i
    );
    const seqMatch = full.match(/(?:^|[\\/ _-])0*(\d{3,4})(?=[_.-]|$)/);
    if (/cooling_fit|lcm/i.test(full)) {
      if (explicitUnitMatch) {
        params = `${explicitUnitMatch[1]} ${explicitUnitMatch[2]} 脉冲加热 · 集总热容 (LCM) 冷却拟合曲线`;
      } else {
        params = seqMatch
          ? `序列 #${seqMatch[1]} · 集总热容 (LCM) 冷却换热拟合数据`
          : "温升与集总热容 (LCM) 冷却拟合数据";
      }
    } else if (explicitUnitMatch) {
      params = `${explicitUnitMatch[1]} ${explicitUnitMatch[2]} 原位红外温度–时间曲线`;
    } else {
      params = seqMatch
        ? `序列 #${seqMatch[1]} · 原位红外温度–时间记录`
        : "原位红外温度–时间序列";
    }
  } else if (/line\s*scan|线扫|面扫|\bsite\s*\d+|eds/i.test(full)) {
    kind = "sem_linescan_eds";
    params = /线扫|line/i.test(full)
      ? "SEM-EDS 跨界面线扫描元素成分分布曲线"
      : "SEM-EDS 多站点面扫/选区元素定量成分分布";
  } else if (/ebsd|h5oina|aztec/i.test(full)) {
    kind = "ebsd_series";
    params = "SEM-EBSD 晶粒取向、KAM 与相分布表征系列";
  } else if (/gixrd|xrd|phase_match/i.test(full)) {
    kind = "xrd_gixrd";
    params = /gixrd/i.test(full)
      ? "掠入射 GIXRD 多温度退火物相衍射谱线"
      : "XRD 衍射峰位与物相标定谱线数据";
  } else if (/profile|fsa|interdiffusion|扩散|matano/i.test(full)) {
    kind = "diffusion_profile";
    params = "跨界面浓度互扩散剖面与扩散系数拟合曲线";
  } else if (/kmc|fvm|comsol|rve|sweep|sim/i.test(full)) {
    kind = "sim_sweep";
    params = "多物理场/连续介质参数扫描计算输出曲线";
  }

  return { specimen, params, kind };
}

function hasLikelyMojibake(s: string): boolean {
  // Common Latin-1 / CP1252 mojibake sequences from GBK bytes (e.g. ½ªÑà±ó)
  return /[À-ÿ]{3,}/.test(s) && !/\b[A-Za-zÀ-ÿ]{4,}\s+[A-Za-zÀ-ÿ]{3,}\b/.test(s);
}

export function synthesizeFallbackHumanSummary(opts: {
  name?: string | null;
  ext?: string | null;
  relPath?: string | null;
  verificationTier?: VerificationTier | string | null;
  archetype?: FileArchetype | string | null;
  deliverableRole?: string | null;
}): string {
  const name = (opts.name ?? "").trim();
  const lowerName = name.toLowerCase();
  const lowerPath = `${opts.relPath ?? ""}/${name}`.replace(/\\/g, "/").toLowerCase();
  const ext = extractNormalizedExt(opts.ext || name);

  if (
    opts.archetype === "binary_lib" ||
    /\.dist-info|\.egg-info|site-packages|mobilesam|segment-anything/.test(lowerPath) ||
    ["installer", "record", "wheel", "metadata", "top_level.txt"].includes(lowerName)
  ) {
    return "第三方开源库环境依赖文件，非个人科研文档，无需点开。";
  }
  if (/final\s*thesis|学位论文.*定稿/i.test(name)) {
    return "学位论文正式提交定稿文档。";
  }
  if (/inform\s*student\s*thesis\s*sub|gr\s*checks\s*passe/i.test(name)) {
    return "研究生院硕士论文正式提交与格式审核通过确认函（PDF）。";
  }
  if (/advisor'?s?\s*approval|approval\s*of\s*advisor/i.test(name)) {
    return "导师签字审核通过确认文件（PDF）：硕士答辩/论文提交正式行政凭证。";
  }
  if (/^(?:qq截图|微信图片|屏幕截图|screenshot|snipaste)/i.test(name)) {
    return "日常办公、课程或软件界面截图文件。";
  }
  if (
    /postponement|delay|absence|travel|application|registration|certificate|transcript|审批|申请|请假|注册|证明|报销/i.test(
      name
    )
  ) {
    return "研究生教务与行政申请或证明材料。";
  }
  if (/^readme(\.|$)/i.test(lowerName) || lowerName.includes("runbook")) {
    return "工作目录说明 README：梳理当前文件夹结构、核心脚本入口与输入输出对应关系。";
  }
  if (
    opts.verificationTier === "ai_draft" ||
    opts.archetype === "ai_dump" ||
    /^(1|tmp|temp|scratch|test|audit_tmp)\.(docx|md|txt)$/i.test(lowerName)
  ) {
    if (/^(1|tmp|temp|scratch)\./i.test(lowerName) || /log|dump|bak|old/.test(lowerName)) {
      return "纯 AI 过程临时记录/草稿：对话中途生成的过程片段，建议优先查看同目录正式文档。";
    }
    return "AI 辅助调研/推导草稿：记录阶段性方案对比或公式梳理，读正式定稿前可作快速参考。";
  }
  if (ext === ".pptx") {
    return "科研汇报与组会演示幻灯片（PPTX）。";
  }
  if (ext === ".pdf") {
    return "科研论文、报告或参考文献（PDF）。";
  }
  if (ext === ".tif" || ext === ".tiff" || ext === ".emd") {
    if (/figure|fig|triptych|plot/i.test(lowerName)) {
      return "论文排版科研组图与对比图表（TIFF）。";
    }
    return "实验表征原始显微图像（TIFF / EMD）。";
  }
  if ([".png", ".jpg", ".jpeg", ".webp", ".bmp", ".svg"].includes(ext)) {
    return "科研图像与数据可视化结果图。";
  }
  if ([".py", ".m", ".mlx", ".cpp", ".c", ".js", ".ts", ".mjs"].includes(ext)) {
    return "科研计算与数据处理脚本：实现数据读取、模型求解或绘图流程。";
  }
  if ([".csv", ".dat", ".xlsx", ".xls", ".tsv", ".h5oina", ".raw", ".jip"].includes(ext)) {
    const inferred = inferSpecimenAndParamsFromPath(name, opts.relPath);
    return `${inferred.specimen} · ${inferred.params}`;
  }
  if ([".mph", ".mphbin", ".mphtxt"].includes(ext)) {
    return "COMSOL Multiphysics 多物理场有限元仿真模型文件。";
  }
  if ([".opju", ".opj", ".oggu", ".ogg", ".otp"].includes(ext)) {
    return "Origin 科研曲线绘图与拟合工作簿工程。";
  }
  if ([".oipx", ".msa", ".emsa", ".spc", ".rpl", ".bcf"].includes(ext)) {
    return "AZtec / EDS 能谱面扫与成分分析工程文件。";
  }
  if ([".xrdml", ".pcr", ".uxd", ".brml"].includes(ext)) {
    return "X 射线衍射谱线与物相精修数据文件。";
  }
  if ([".cif", ".vasp", ".poscar", ".xyz", ".pdb", ".stru"].includes(ext) || /^(?:poscar|contcar|stru)/i.test(name)) {
    return "晶体单胞结构与原子三维坐标文件。";
  }
  if ([".lmp", ".lammpstrj", ".traj", ".dump", ".meam", ".eam"].includes(ext) || /^(?:xdatcar|in\.|data\.)/i.test(name)) {
    return "分子动力学原子轨迹、构型或势函数文件。";
  }
  if (/^(?:incar|kpoints|outcar|oszicar|chgcar|wavecar|potcar|doscar|eigenval|input|kpt)/i.test(name) || [".upf", ".orb", ".tdb", ".gjf"].includes(ext)) {
    return "第一性原理或热力学计算输入输出文件。";
  }
  if ([".npz", ".npy", ".mat", ".h5", ".hdf5", ".nc", ".parquet"].includes(ext)) {
    return "科学计算多维数组与数值矩阵文件。";
  }
  if ([".ipynb"].includes(ext)) {
    return "Jupyter 交互式数据处理与图表分析笔记本。";
  }
  if ([".sldprt", ".sldasm", ".slddrw", ".step", ".stp", ".stl", ".dwg", ".dxf"].includes(ext)) {
    return "三维 CAD 样品夹具零件、装配体或几何网格模型。";
  }
  if ([".pth", ".pt", ".ckpt", ".safetensors", ".onnx", ".pkl", ".pickle"].includes(ext)) {
    return "机器学习模型权重或序列化参数文件。";
  }
  if ([".sqlite", ".sqlite3", ".db"].includes(ext)) {
    return "SQLite 本地结构化数据库文件。";
  }
  if ([".mp4", ".avi", ".mov", ".mkv", ".webm"].includes(ext)) {
    return "实验过程记录或仿真演化动画视频。";
  }
  if ([".zip", ".7z", ".rar", ".gz", ".tar", ".tgz", ".xz", ".bz2"].includes(ext)) {
    return "项目阶段备份或数据打包压缩归档文件。";
  }
  if ([".docx", ".doc", ".rtf", ".odt", ".tex", ".md"].includes(ext)) {
    return "科研写作手稿或技术说明文档：记录实验分析、机理推导或阶段报告。";
  }
  return `科研工作区文件（${ext || "归档条目"}）：位于 ${compactDirLabel(opts.relPath) || "当前目录"}。`;
}

export function formatHumanSummary(opts: {
  humanSummary?: string | null;
  oneLineAbstract?: string | null;
  snippet?: string | null;
  subtitle?: string | null;
  name?: string | null;
  ext?: string | null;
  relPath?: string | null;
  verificationTier?: VerificationTier | string | null;
  archetype?: FileArchetype | string | null;
  deliverableRole?: string | null;
}): string {
  const candidates = [
    opts.humanSummary,
    opts.oneLineAbstract,
    opts.snippet,
    opts.subtitle,
  ];

  for (const raw of candidates) {
    if (!raw) continue;
    let cleaned = raw.trim();
    for (const pat of BANNED_BOILERPLATE_PATTERNS) {
      cleaned = cleaned.replace(pat, "").trim();
    }
    if (!cleaned || hasLikelyMojibake(cleaned)) continue;
    cleaned = cleanPreviewText(cleaned, opts.name);
    for (const pat of BANNED_BOILERPLATE_PATTERNS) {
      cleaned = cleaned.replace(pat, "").trim();
    }
    if (cleaned.length >= 4 && !hasLikelyMojibake(cleaned)) {
      return cleaned;
    }
  }

  return synthesizeFallbackHumanSummary(opts);
}

export type DeliverableRoleTone =
  | "submitted_final"
  | "core_figure"
  | "dir_readme"
  | "useful_ref"
  | "raw_data"
  | "ai_trash"
  | "env_dep";

export interface DeliverableRoleBadgeSpec {
  tone: DeliverableRoleTone;
  label: string;
  className: string;
}

export function resolveDeliverableRoleBadge(opts: {
  deliverableRole?: string | null;
  roleBadge?: string | null;
  verificationTier?: VerificationTier | string | null;
  archetype?: FileArchetype | string | null;
  reviewState?: string | null;
  adoptionState?: string | null;
  isCanonical?: boolean;
  name?: string | null;
  relPath?: string | null;
  humanSummary?: string | null;
}): DeliverableRoleBadgeSpec {
  const roleRaw = `${opts.deliverableRole ?? ""} ${opts.roleBadge ?? ""}`.toLowerCase();
  const exactBadge = (opts.roleBadge ?? "").trim();
  const summaryRaw = (opts.humanSummary ?? "").toLowerCase();
  const nameLower = (opts.name ?? "").toLowerCase();
  const pathLower = `${opts.relPath ?? ""}/${nameLower}`.replace(/\\/g, "/").toLowerCase();

  // 1. Open-source / Vendored Environment Dependency -> Zinc
  if (
    exactBadge === "开源库环境依赖" ||
    roleRaw.includes("vendored_env") ||
    roleRaw.includes("env") ||
    roleRaw.includes("vendor") ||
    roleRaw.includes("开源库") ||
    summaryRaw.includes("第三方开源库") ||
    summaryRaw.includes("非个人科研文档") ||
    opts.archetype === "binary_lib" ||
    /\.dist-info|\.egg-info|site-packages|mobilesam|segment-anything/.test(pathLower)
  ) {
    return {
      tone: "env_dep",
      label: "开源库环境依赖",
      className:
        "bg-zinc-500/14 text-zinc-600 dark:text-zinc-300 border border-zinc-500/30",
    };
  }

  // 2. Pure AI Process Trash / Explicitly Rejected Noise -> Muted Amber-Gray
  //    (NEVER classify non-destructive `hidden_from_kr` or `withdrawn` files as trash!)
  const isHiddenFromKr = opts.adoptionState === "hidden_from_kr";
  const isExplicitRejectedNoise =
    opts.adoptionState === "rejected_noise" ||
    opts.adoptionState === "rejected" ||
    (opts.reviewState === "rejected" &&
      !isHiddenFromKr &&
      opts.adoptionState !== "withdrawn");
  if (
    !isHiddenFromKr &&
    (exactBadge === "纯AI过程垃圾" ||
      roleRaw.includes("ai_process_junk") ||
      roleRaw.includes("trash") ||
      roleRaw.includes("ai_junk") ||
      roleRaw.includes("过程垃圾") ||
      summaryRaw.includes("纯 ai 过程垃圾") ||
      summaryRaw.includes("纯ai过程垃圾") ||
      summaryRaw.includes("废稿") ||
      isExplicitRejectedNoise)
  ) {
    return {
      tone: "ai_trash",
      label: "纯AI过程垃圾",
      className:
        "bg-amber-500/12 text-amber-800/85 [.dark_&]:text-amber-300/85 border border-amber-500/28",
    };
  }

  // 3. Directory README / Runbook -> Blue
  if (
    exactBadge === "工作目录说明" ||
    roleRaw.includes("workspace_guide") ||
    roleRaw.includes("readme") ||
    roleRaw.includes("工作目录说明") ||
    /^readme(\.|$)/i.test(nameLower) ||
    summaryRaw.startsWith("工作目录说明")
  ) {
    return {
      tone: "dir_readme",
      label: "工作目录说明",
      className:
        "bg-sky-500/14 text-sky-700 dark:text-sky-300 border border-sky-500/30",
    };
  }

  // 4. Formally Verified / Submitted Final Deliverable -> Emerald
  //    (Epistemic rigor: reserve strictly for review_state==='verified' or adoption_state in ('submitted','published')
  //     or explicit confirmed submission documents — NEVER unreviewed canonical!)
  const isUnreviewedProposed =
    opts.reviewState === "unreviewed" &&
    (!opts.adoptionState || opts.adoptionState === "proposed");
  if (
    (!isUnreviewedProposed &&
      (exactBadge === "正式提交定稿" ||
        exactBadge === "已核定定稿" ||
        roleRaw.includes("submitted_final") ||
        opts.adoptionState === "submitted" ||
        opts.adoptionState === "published" ||
        opts.reviewState === "verified" ||
        roleRaw.includes("submitted") ||
        roleRaw.includes("正式提交定稿"))) ||
    summaryRaw.includes("正式提交定稿") ||
    summaryRaw.includes("提交审核通过确认函") ||
    /inform\s*student\s*thesis\s*sub|advisor'?s?\s*approval/i.test(nameLower)
  ) {
    return {
      tone: "submitted_final",
      label:
        opts.adoptionState === "submitted" ||
        opts.adoptionState === "published" ||
        /inform\s*student\s*thesis\s*sub|advisor'?s?\s*approval/i.test(nameLower)
          ? "正式提交定稿"
          : "已核定成果",
      className:
        "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/35 font-semibold",
    };
  }

  // 5. Representative / Core Deliverable (Never falsely claim "最终采纳" when review_state==='unreviewed'!)
  if (
    exactBadge === "核心成果图表" ||
    exactBadge === "核心成果文档" ||
    roleRaw.includes("curated_figure") ||
    roleRaw.includes("core_deliverable") ||
    roleRaw.includes("master_code") ||
    opts.adoptionState === "adopted" ||
    opts.verificationTier === "human_verified" ||
    opts.isCanonical ||
    opts.verificationTier === "canonical" ||
    roleRaw.includes("core") ||
    roleRaw.includes("核心成果") ||
    opts.archetype === "plot_figure" ||
    opts.archetype === "manuscript"
  ) {
    const isGenuineAdopted =
      opts.adoptionState === "adopted" || opts.verificationTier === "human_verified";
    return {
      tone: "core_figure",
      label: isGenuineAdopted
        ? "已采纳成果"
        : roleRaw.includes("curated_figure") ||
            opts.archetype === "plot_figure" ||
            opts.archetype === "presentation"
          ? "代表图表"
          : "代表版本",
      className:
        "bg-teal-500/12 text-teal-700 dark:text-teal-300 border border-teal-500/28 font-medium",
    };
  }

  // 6. Raw Experimental / Characterization Frame
  if (
    roleRaw.includes("raw_experimental") ||
    roleRaw.includes("raw_simulation") ||
    opts.verificationTier === "raw_data" ||
    roleRaw.includes("raw_data") ||
    roleRaw.includes("表征") ||
    roleRaw.includes("原始实验") ||
    opts.archetype === "micrograph_raw"
  ) {
    return {
      tone: "raw_data",
      label: "原始实验数据",
      className:
        "bg-cyan-500/12 text-cyan-700 dark:text-cyan-300 border border-cyan-500/28",
    };
  }

  // 7. Useful AI Draft / Historical / Useful Reference
  if (
    exactBadge === "AI 草稿" ||
    roleRaw.includes("ai_useful_draft") ||
    roleRaw.includes("ai草稿") ||
    opts.verificationTier === "ai_draft" ||
    opts.archetype === "ai_dump"
  ) {
    return {
      tone: "useful_ref",
      label: "AI 草稿",
      className:
        "bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/25",
    };
  }

  if (roleRaw.includes("version_history") || roleRaw.includes("旧版")) {
    return {
      tone: "useful_ref",
      label: "旧版本",
      className:
        "bg-slate-500/12 text-slate-600 dark:text-slate-400 border border-slate-500/25",
    };
  }

  return {
    tone: "useful_ref",
    label: exactBadge || "有用参考",
    className:
      "bg-slate-500/12 text-slate-700 dark:text-slate-300 border border-slate-500/28",
  };
}

export function buildQueryHighlightTokens(
  query: string | null | undefined,
  extraTerms?: string[]
): string[] {
  const combined: string[] = [];
  if (extraTerms && extraTerms.length > 0) {
    for (const t of extraTerms) {
      if (t && t.trim().length >= 2) combined.push(t.trim());
    }
  }
  if (query && query.trim()) {
    const rawParts = query
      .trim()
      .split(/[\s,，;；]+/)
      .map((t) => t.trim())
      .filter((t) => t.length >= 2);
    for (const part of rawParts) {
      const subMatches = part.match(/[A-Za-z0-9._-]+|[\u4e00-\u9fff]+/g);
      if (subMatches && subMatches.length > 1) {
        for (const sm of subMatches) {
          if (sm.length >= 2) combined.push(sm);
        }
      } else {
        combined.push(part);
      }
      // Also split 4+ char CJK compound phrases into 2-char bigrams if needed (e.g. "项目总结" -> "项目", "总结")
      if (/^[\u4e00-\u9fff]{4,6}$/.test(part)) {
        combined.push(part.slice(0, 2));
        combined.push(part.slice(2));
      }
    }
  }
  return Array.from(new Set(combined)).slice(0, 10);
}

export function dispatchCopyPathToast(absPath: string, label = "✓ 已复制完整路径"): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent("atlas:copy-path-toast", {
      detail: { path: absPath, label },
    })
  );
}

function convertLatexSymbols(inner: string): string {
  let out = inner
    // Always strip \left / \right FIRST so \le NEVER collides with \left!
    .replace(/\\(?:left|right)(?![a-zA-Z])\s*/g, "")
    .replace(/\\(?:bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr)(?![a-zA-Z])\s*/g, "");

  // Iteratively unwrap nested \boxed{}, \mathrm{}, \mathbf{}, \text{}, \tilde{}, \sqrt{}, \frac{}{}
  for (let pass = 0; pass < 3; pass += 1) {
    out = out
      .replace(/\\boxed\{([^{}]*)\}/g, "[$1]")
      .replace(/\\(?:mathrm|text|mathbf|mathit|mathsf|mathtt|operatorname|boldsymbol|bm)\{([^{}]*)\}/g, "$1")
      .replace(/\\(?:widetilde|tilde)\{([^{}]*)\}/g, "$1̃")
      .replace(/\\(?:widehat|hat)\{([^{}]*)\}/g, "$1̂")
      .replace(/\\(?:overline|bar)\{([^{}]*)\}/g, "$1̄")
      .replace(/\\sqrt\{([^{}]*)\}/g, "√($1)")
      .replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, "($1)/($2)");
  }

  return out
    .replace(/\^\s*\{\s*\\circ\s*\}\s*C/g, "°C")
    .replace(/\^\s*\\circ\s*C/g, "°C")
    .replace(/\^\s*\{\s*\\circ\s*\}/g, "°")
    .replace(/\^\s*\\circ(?![a-zA-Z])/g, "°")
    .replace(/\\circ(?![a-zA-Z])/g, "°")
    .replace(/\\(?:mathrm|text|mathbf|mathit|mathsf|mathtt|operatorname|boldsymbol|bm|widetilde|tilde|widehat|hat|overline|bar|displaystyle|textstyle)(?![a-zA-Z])/g, "")
    .replace(/\\(?:ln|log|exp|sin|cos|tan|max|min|lim|sup|inf)(?![a-zA-Z])/g, (m) => m.slice(1))
    .replace(/\\(?:,|;|:|quad|qquad|!|\s)/g, " ")
    .replace(/\\ll(?![a-zA-Z])/g, "≪")
    .replace(/\\gg(?![a-zA-Z])/g, "≫")
    .replace(/\\times(?![a-zA-Z])/g, "×")
    .replace(/\\cdot(?![a-zA-Z])/g, "·")
    .replace(/\\approx(?![a-zA-Z])/g, "≈")
    .replace(/\\sim(?![a-zA-Z])/g, "∼")
    .replace(/\\(?:leq|le)(?![a-zA-Z])/g, "≤")
    .replace(/\\(?:geq|ge)(?![a-zA-Z])/g, "≥")
    .replace(/\\(?:neq|ne)(?![a-zA-Z])/g, "≠")
    .replace(/\\in(?![a-zA-Z])/g, "∈")
    .replace(/\\pm(?![a-zA-Z])/g, "±")
    .replace(/\\mp(?![a-zA-Z])/g, "∓")
    .replace(/\\nabla(?![a-zA-Z])/g, "∇")
    .replace(/\\partial(?![a-zA-Z])/g, "∂")
    .replace(/\\mu(?![a-zA-Z])/g, "µ")
    .replace(/\\pi(?![a-zA-Z])/g, "π")
    .replace(/\\tau(?![a-zA-Z])/g, "τ")
    .replace(/\\sigma(?![a-zA-Z])/g, "σ")
    .replace(/\\rho(?![a-zA-Z])/g, "ρ")
    .replace(/\\eta(?![a-zA-Z])/g, "η")
    .replace(/\\lambda(?![a-zA-Z])/g, "λ")
    .replace(/\\omega(?![a-zA-Z])/g, "ω")
    .replace(/\\alpha(?![a-zA-Z])/g, "α")
    .replace(/\\beta(?![a-zA-Z])/g, "β")
    .replace(/\\gamma(?![a-zA-Z])/g, "γ")
    .replace(/\\delta(?![a-zA-Z])/g, "δ")
    .replace(/\\epsilon(?![a-zA-Z])/g, "ε")
    .replace(/\\varepsilon(?![a-zA-Z])/g, "ε")
    .replace(/\\theta(?![a-zA-Z])/g, "θ")
    .replace(/\\phi(?![a-zA-Z])/g, "φ")
    .replace(/\\varphi(?![a-zA-Z])/g, "φ")
    .replace(/\\Delta(?![a-zA-Z])/g, "Δ")
    .replace(/\\Sigma(?![a-zA-Z])/g, "Σ")
    .replace(/\\Pi(?![a-zA-Z])/g, "Π")
    .replace(/\\Omega(?![a-zA-Z])/g, "Ω")
    .replace(/\\(?:rightarrow|to)(?![a-zA-Z])/g, "→")
    .replace(/\\(?:leftarrow|gets)(?![a-zA-Z])/g, "←")
    .replace(/\\(?:leftrightarrow)(?![a-zA-Z])/g, "↔")
    .replace(/\\infty(?![a-zA-Z])/g, "∞")
    .replace(/[{}\\]/g, "")
    .replace(/\s{2,}/g, " ");
}

function replaceLatexDelimiters(text: string): string {
  return text
    .replace(/\\\[([\s\S]*?)\\\]/g, (_m, inner: string) => convertLatexSymbols(inner))
    .replace(/\\\(([\s\S]*?)\\\)/g, (_m, inner: string) => convertLatexSymbols(inner))
    .replace(/\$\$([^$]+)\$\$/g, (_m, inner: string) => convertLatexSymbols(inner))
    .replace(/\$([^$\n]+)\$/g, (_m, inner: string) => convertLatexSymbols(inner))
    .replace(/\$\$?([^$\n]+)$/gm, (_m, tail: string) => convertLatexSymbols(tail));
}

/**
 * Strips raw Markdown syntax tokens, truncated/unclosed LaTeX `$...` formulas,
 * and collapses repeated leading title/headline sentences so anchor excerpts
 * and card summaries read like clean editorial prose.
 */
export function cleanPreviewText(
  raw: string | null | undefined,
  duplicateTitle?: string | null
): string {
  if (!raw) return "";
  let text = raw
    .replace(/<USER_SETTINGS_CHANGE>[\s\S]*?(?:<\/USER_SETTINGS_CHANGE>|$)/gi, " ")
    .replace(/<ADDITIONAL_METADATA>[\s\S]*?(?:<\/ADDITIONAL_METADATA>|$)/gi, " ")
    .replace(/<CONTEXT_SUMMARY>[\s\S]*?(?:<\/CONTEXT_SUMMARY>|$)/gi, " ")
    .replace(/<send_user_message_[^>]*>[\s\S]*?(?:<\/send_user_message_[^>]*>|$)/gi, " ")
    .replace(/<\/?send_user_message_[a-z0-9_]*[^>]*>?/gi, " ")
    .replace(/<\/?USER_REQUEST>/gi, " ")
    .replace(/<\/?SYSTEM_MESSAGE>/gi, " ")
    .replace(/当前本地时间\s*[\d:：\-/\s年月日星期周]+[。，,;；]*/g, " ")
    .replace(/<!--[\s\S]*?-->/g, " ")
    .replace(/```[\s\S]*?```/g, " ")
    // Strip prompt/tool harness prefixes and slash commands (/goal, /swarm, /plan, Q: Files mentioned...)
    .replace(/^\s*\/(?:goal|swarm|plan|grill-me|compact|schedule|learn)\b[\s:：-]*/gim, "")
    .replace(/Q:\s*Files mentioned by the user:\s*(?:->|→)?/gi, "")
    .replace(/^%\s*Options for packages[^\n]*/gim, " ")
    .replace(/^%\s*[^\n]{0,120}$/gm, " ")
    .replace(/\\(?:documentclass|usepackage|PassOptionsToPackage|newcommand|renewcommand)(?:\[[^\]]*\])?\{[^}]*\}/g, " ")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/:codex-[a-z0-9_-]+\[[^\]]*\](?:\{[^}]*\})?/gi, " ")
    .replace(/【\d*:?[^】]*†[^】]*】/g, " ")
    .replace(/\\boxed\{([^{}]*)\}/g, "$1")
    // Strip markdown headings & horizontal rules anywhere (start of line or inline)
    .replace(/(?:^|\s)#{1,6}\s+/g, " ")
    .replace(/^\s*([-*_]){3,}\s*$/gm, " ")
    .replace(/\s+-{3,}\s+/g, " ")
    // Strip markdown pipe-table separator rows & pipe delimiters
    .replace(/^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$/gm, " ")
    .replace(/\s*\|\s*/g, " · ")
    .replace(/^\s*>\s?/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "• ");

  // Clean matched & truncated LaTeX ($...$, $$...$$, \(...\), \[...\]) into readable scientific notation
  text = replaceLatexDelimiters(text)
    // Strip ANY remaining stray `$` delimiters & dangling trailing subscript `_` / `^` / `\`
    .replace(/\$+/g, "")
    .replace(/[_^\\]+(?=\s*(?:[….,，。;；]|$))/g, "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/(^|\s)_([^_\n]+)_(\s|$)/g, "$1$2$3")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/[*~]{2,}/g, "")
    .replace(/[\u000b\u000c\r]+/g, " ")
    .replace(/\s*\r?\n+\s*/g, " ")
    .replace(/(?:\s*·\s*){2,}/g, " · ")
    .replace(/^[\s·•]+|[\s·_^\\]+$/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();

  if (duplicateTitle) {
    const cleanTitle = duplicateTitle
      .replace(/^\s{0,3}#{1,6}\s+/, "")
      .replace(/\*\*([^*]+)\*\*/g, "$1")
      .replace(/`([^`]+)`/g, "$1")
      .trim();
    if (cleanTitle.length >= 4) {
      const norm = (s: string) =>
        s.toLowerCase().replace(/[\s:：\-—·•.,，。!！?？[\]()（）【】「」]+/g, "");
      const normTitle = norm(cleanTitle);
      if (normTitle.length >= 4) {
        // If text starts directly with cleanTitle, strip the duplicated prefix
        if (text.toLowerCase().startsWith(cleanTitle.toLowerCase())) {
          text = text.slice(cleanTitle.length).replace(/^[\s:：\-—·•.,，。]+/, "").trim();
        } else {
          // Check first sentence/segment
          const firstSegMatch = text.match(/^([^。！？!?\n]{4,120})[。！？!?]?\s*(.*)$/);
          if (firstSegMatch) {
            const firstSegNorm = norm(firstSegMatch[1]);
            if (
              firstSegNorm === normTitle ||
              (firstSegNorm.length > 0 &&
                normTitle.includes(firstSegNorm) &&
                firstSegNorm.length >= normTitle.length * 0.75)
            ) {
              const remainder = firstSegMatch[2]?.trim();
              if (remainder) text = remainder;
            }
          }
        }
      }
    }
  }

  return text;
}

/**
 * Sanitizes harness XML wrapper tags and Codex internal citation tokens while
 * 100% preserving GFM pipe tables, # headings, **bold**, lists, fenced code blocks,
 * links, and LaTeX math ($...$, $$...$$, \(...\), \[...\], \boxed{...}) for <AtlasMarkdown />.
 */
export function sanitizeSessionMarkdown(raw: string | null | undefined): string {
  if (!raw) return "";
  return raw
    .replace(/<USER_SETTINGS_CHANGE>[\s\S]*?(?:<\/USER_SETTINGS_CHANGE>|$)/gi, "")
    .replace(/<ADDITIONAL_METADATA>[\s\S]*?(?:<\/ADDITIONAL_METADATA>|$)/gi, "")
    .replace(/<CONTEXT_SUMMARY>[\s\S]*?(?:<\/CONTEXT_SUMMARY>|$)/gi, "")
    .replace(/<send_user_message_[^>]*>[\s\S]*?(?:<\/send_user_message_[^>]*>|$)/gi, "")
    .replace(/<\/?send_user_message_[a-z0-9_]*[^>]*>?/gi, "")
    .replace(/<\/?USER_REQUEST>/gi, "")
    .replace(/<\/?SYSTEM_MESSAGE>/gi, "")
    .replace(/:codex-[a-z0-9_-]+\[[^\]]*\](?:\{[^}]*\})?/gi, "")
    .replace(/【\d*:?[^】]*†[^】]*】/g, "")
    .replace(/\r\n/g, "\n")
    .replace(/\n{4,}/g, "\n\n\n")
    .trim();
}

/**
 * Truncates long Markdown turns cleanly at block boundaries without ever slicing
 * mid-table (`|...|`), mid-code-fence (```), or mid-display-equation (`$$`).
 */
export function truncateMarkdownPreservingBlocks(
  md: string,
  maxChars = 560
): { preview: string; isTruncated: boolean } {
  if (!md || md.length <= maxChars) {
    return { preview: md, isTruncated: false };
  }
  const lines = md.split("\n");
  const out: string[] = [];
  let charCount = 0;
  let inFence = false;
  let inMathBlock = false;
  let i = 0;

  while (i < lines.length) {
    const ln = lines[i];
    const trimmed = ln.trim();

    if (/^(`{3,}|~{3,})/.test(trimmed)) {
      inFence = !inFence;
    } else if (trimmed === "$$") {
      inMathBlock = !inMathBlock;
    }

    const isTableLine = !inFence && trimmed.includes("|") && /^\|?.+\|.+\|?$/.test(trimmed);

    out.push(ln);
    charCount += ln.length + 1;
    i += 1;

    // Keep consuming until any active code fence, display math block, or GFM table finishes
    if (charCount >= maxChars && !inFence && !inMathBlock) {
      if (isTableLine) {
        while (
          i < lines.length &&
          lines[i].trim().includes("|") &&
          out.length < 28
        ) {
          out.push(lines[i]);
          i += 1;
        }
      }
      break;
    }
  }

  if (inFence) out.push("```");
  if (inMathBlock) out.push("$$");

  const preview = out.join("\n").trimEnd();
  return {
    preview,
    isTruncated: i < lines.length,
  };
}

/* ---------------------------------------------------------------------------
 * Shared Two-Pass Multi-Version Document Family Grouper (R29)
 * --------------------------------------------------------------------------- */
export interface FileVersionEntry<T extends { id: string; name: string } = any> {
  file: T;
  tag: string;
}

export interface FileVersionGroup<T extends { id: string; name: string } = any> {
  key: string;
  canonical: T;
  history: Array<FileVersionEntry<T>>;
  isConflictGroup: boolean;
  isDuplicateGroup: boolean;
}

const MULTI_VERSION_DOC_EXTS = new Set<string>([
  ".docx",
  ".doc",
  ".rtf",
  ".odt",
  ".pptx",
  ".ppt",
  ".pdf",
  ".xlsx",
  ".xls",
  ".ods",
  ".md",
  ".markdown",
  ".tex",
]);

const STRUCTURAL_INDEX_TAIL_RE =
  /(?:(?:^|[\s_-])(?:chap|chapter|part|sec|section|fig|figure|scheme|table|tab|page|slide|step|stage|case|run|sample|specimen|site|fov|hw|homework|lec|lecture|week|lab|quiz|exam)|(?:^|[\s_-])(?:第|图|表|章|节|点|样品|样本|试样|区域|批次))$/i;

function isSufficientRevisionStem(stem: string): boolean {
  const cjkCount = (stem.match(/[\u4e00-\u9fff]/g) ?? []).length;
  if (cjkCount >= 2) return true;
  return stem.replace(/[\s_-]+/g, "").length >= 4;
}

const GENERIC_DIR_SCOPED_STEMS = new Set<string>([
  "readme",
  "skill",
  "license",
  "changelog",
  "index",
  "main",
  "init",
  "setup",
  "config",
  "notes",
  "summary",
  "todo",
]);

export function isConflictFileRecord(file: { name: string }): boolean {
  const lower = file.name.toLowerCase();
  return (
    lower.includes("sync-conflict") ||
    lower.includes("conflict") ||
    lower.includes("冲突")
  );
}

function computeNormalizedVersionKeys(file: {
  name: string;
  ext?: string | null;
  rel_path?: string | null;
  parent_dir?: string | null;
}): {
  explicitKey: string;
  candidateDocKey: string | null;
} {
  const ext = extractNormalizedExt(file.ext || file.name);
  const dot = file.name.lastIndexOf(".");
  const rawBase = (dot > 0 ? file.name.slice(0, dot) : file.name).trim();

  let working = rawBase;
  let hadExplicit = false;

  for (let pass = 0; pass < 3; pass += 1) {
    const next = working
      .replace(/\.sync-conflict-[^\s]+/gi, "")
      .replace(/\s*(?:\(\d+\)|（\d+）)$/g, "")
      .replace(
        /(?:^|[\s_-])(?:copy|副本|backup|bak|old|draft|final|revised|rev|修改版|最终版|定稿)[\s_-]*\d*$/gi,
        ""
      )
      .replace(/(?:^|[\s_-])v\d+(?:\.\d+)*$/gi, "")
      .replace(/[\s_-]+$/g, "");
    if (next !== working) {
      hadExplicit = true;
      working = next;
    } else {
      break;
    }
  }

  const normExplicitStem = (working || rawBase)
    .replace(/[\s_-]+/g, " ")
    .trim()
    .toLowerCase();

  const dirScope = GENERIC_DIR_SCOPED_STEMS.has(normExplicitStem)
    ? `${(
        file.parent_dir ||
        (file.rel_path ?? "").replace(/\\/g, "/").split("/").slice(0, -1).join("/")
      ).toLowerCase()}::`
    : "";

  const explicitKey = hadExplicit
    ? `explicit:${dirScope}${normExplicitStem}|${ext}`
    : `exact:${dirScope}${rawBase.replace(/[\s_-]+/g, " ").trim().toLowerCase()}|${ext}`;

  if (!MULTI_VERSION_DOC_EXTS.has(ext)) {
    return { explicitKey, candidateDocKey: null };
  }

  // Candidate trailing-number-stripped stem for document/office formats:
  // strips ` 1`, `-1`, `_2`, or 1-2 trailing digits after letter/CJK (both CJK >= 2 chars & ASCII >= 4 chars),
  // while never stripping 4-digit years (`2025`) or structural index stems (`Chapter 1`, `Figure 2`, `图1`, `样品2`).
  const strippedTrailingNum = (working || rawBase)
    .replace(
      /(?:[\s_-]+(?!19\d{2}$|20\d{2}$)\d{1,2}|(?<=[a-zA-Z\u4e00-\u9fff])(?!19\d{2}$|20\d{2}$)\d{1,2})$/,
      ""
    )
    .replace(/[\s_-]+/g, " ")
    .trim();

  const candidateStem =
    isSufficientRevisionStem(strippedTrailingNum) &&
    !STRUCTURAL_INDEX_TAIL_RE.test(strippedTrailingNum)
      ? strippedTrailingNum.toLowerCase()
      : normExplicitStem;

  const candidateScope = GENERIC_DIR_SCOPED_STEMS.has(candidateStem)
    ? `${(
        file.parent_dir ||
        (file.rel_path ?? "").replace(/\\/g, "/").split("/").slice(0, -1).join("/")
      ).toLowerCase()}::`
    : "";

  const candidateDocKey = isSufficientRevisionStem(candidateStem)
    ? `docfam:${candidateScope}${candidateStem}|${ext}`
    : null;

  return { explicitKey, candidateDocKey };
}

export function groupMultiVersionFileRecords<
  T extends {
    id: string;
    name: string;
    ext?: string | null;
    rel_path?: string | null;
    parent_dir?: string | null;
    content_hash?: string | null;
    is_canonical?: boolean;
    verify_weight?: number;
    mtime_iso?: string | null;
    adoption_state?: string | null;
    deliverable_role?: string | null;
  },
>(
  files: T[],
  opts?: { preserveFirstAppearOrder?: boolean }
): Array<FileVersionGroup<T>> {
  if (files.length === 0) return [];

  const hashCounts = new Map<string, number>();
  for (const f of files) {
    if (f.content_hash) {
      hashCounts.set(f.content_hash, (hashCounts.get(f.content_hash) ?? 0) + 1);
    }
  }

  // Pass 1: count how many sibling files share each candidateDocKey
  const keyInfos = files.map((f) => ({
    file: f,
    ...computeNormalizedVersionKeys(f),
  }));
  const docFamCounts = new Map<string, number>();
  for (const info of keyInfos) {
    if (info.candidateDocKey) {
      docFamCounts.set(
        info.candidateDocKey,
        (docFamCounts.get(info.candidateDocKey) ?? 0) + 1
      );
    }
  }

  // Pass 2: assign final bucket key (collapse by candidateDocKey ONLY when >= 2 siblings match!)
  const buckets = new Map<string, T[]>();
  for (const info of keyInfos) {
    const useDocFam =
      info.candidateDocKey !== null &&
      (docFamCounts.get(info.candidateDocKey) ?? 0) >= 2;
    const bucketKey = useDocFam ? info.candidateDocKey! : info.explicitKey;
    const list = buckets.get(bucketKey) ?? [];
    list.push(info.file);
    buckets.set(bucketKey, list);
  }

  const groups: Array<FileVersionGroup<T>> = [];

  for (const [bKey, bucket] of buckets) {
    if (bucket.length === 1) {
      const f = bucket[0];
      const isDup = Boolean(
        f.content_hash && (hashCounts.get(f.content_hash) ?? 0) > 1
      );
      groups.push({
        key: f.id,
        canonical: f,
        history: [],
        isConflictGroup: isConflictFileRecord(f),
        isDuplicateGroup: isDup,
      });
      continue;
    }

    const sorted = [...bucket].sort((a, b) => {
      const aSub =
        a.adoption_state === "submitted" || a.deliverable_role === "submitted_final"
          ? 1
          : 0;
      const bSub =
        b.adoption_state === "submitted" || b.deliverable_role === "submitted_final"
          ? 1
          : 0;
      if (aSub !== bSub) return bSub - aSub;
      if (Boolean(a.is_canonical) !== Boolean(b.is_canonical)) {
        return a.is_canonical ? -1 : 1;
      }
      const aConf = isConflictFileRecord(a) ? 1 : 0;
      const bConf = isConflictFileRecord(b) ? 1 : 0;
      if (aConf !== bConf) return aConf - bConf;
      if ((a.verify_weight ?? 0) !== (b.verify_weight ?? 0)) {
        return (b.verify_weight ?? 0) - (a.verify_weight ?? 0);
      }
      return (b.mtime_iso || "").localeCompare(a.mtime_iso || "");
    });

    const canonical = sorted[0];
    const history: Array<FileVersionEntry<T>> = sorted.slice(1).map((f) => ({
      file: f,
      tag: isConflictFileRecord(f)
        ? "冲突副本"
        : canonical.content_hash && f.content_hash === canonical.content_hash
          ? "完全重复"
          : "历史版本",
    }));

    groups.push({
      key: `${bKey}::${canonical.id}`,
      canonical,
      history,
      isConflictGroup: bucket.some((f) => isConflictFileRecord(f)),
      isDuplicateGroup: history.some((h) => h.tag === "完全重复"),
    });
  }

  if (!opts?.preserveFirstAppearOrder) {
    groups.sort((a, b) => {
      if (Boolean(a.canonical.is_canonical) !== Boolean(b.canonical.is_canonical)) {
        return a.canonical.is_canonical ? -1 : 1;
      }
      if ((a.canonical.verify_weight ?? 0) !== (b.canonical.verify_weight ?? 0)) {
        return (b.canonical.verify_weight ?? 0) - (a.canonical.verify_weight ?? 0);
      }
      return (b.canonical.mtime_iso || "").localeCompare(a.canonical.mtime_iso || "");
    });
  }

  return groups;
}

/**
 * Cleans multi-paragraph Antigravity / Codex session turns while preserving paragraph
 * structure: strips <USER_REQUEST> / <ADDITIONAL_METADATA> XML harness tags,
 * formats LaTeX math symbols cleanly, and softens raw Markdown syntax.
 */
export function cleanSessionTurnText(raw: string | null | undefined): string {
  if (!raw) return "";
  const stripped = raw
    .replace(/<USER_SETTINGS_CHANGE>[\s\S]*?(?:<\/USER_SETTINGS_CHANGE>|$)/gi, "")
    .replace(/<ADDITIONAL_METADATA>[\s\S]*?(?:<\/ADDITIONAL_METADATA>|$)/gi, "")
    .replace(/<CONTEXT_SUMMARY>[\s\S]*?(?:<\/CONTEXT_SUMMARY>|$)/gi, "")
    .replace(/<send_user_message_[^>]*>[\s\S]*?(?:<\/send_user_message_[^>]*>|$)/gi, "")
    .replace(/<\/?send_user_message_[a-z0-9_]*[^>]*>?/gi, "")
    .replace(/<\/?USER_REQUEST>/gi, "")
    .replace(/<\/?SYSTEM_MESSAGE>/gi, "")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\((?:file:\/\/|https?:\/\/)[^)]*\)/g, "$1")
    .replace(/:codex-[a-z0-9_-]+\[[^\]]*\](?:\{[^}]*\})?/gi, "")
    .replace(/【\d*:?[^】]*†[^】]*】/g, "")
    .replace(/^\s*#{1,6}\s+(.+)$/gm, "【$1】")
    .replace(/^\s*([-*_]){3,}\s*$/gm, "");
  return replaceLatexDelimiters(stripped)
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/\r\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export function compactDirLabel(relPath: string | null | undefined): string {
  if (!relPath) return "";
  const norm = relPath.replace(/\\/g, "/");
  const idx = norm.lastIndexOf("/");
  if (idx <= 0) return "/";
  const dir = norm.slice(0, idx);
  const segs = dir.split("/").filter(Boolean);
  if (segs.length <= 2) return segs.join("/");
  // Preserve immediate parent + grandparent (`…/skill-name/references`) so colliding basenames stay distinct!
  return `…/${segs[segs.length - 2]}/${segs[segs.length - 1]}`;
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export const STATUS_META: Record<
  ProjectStatus,
  { label: string; en: string; colorVar: string; softVar: string }
> = {
  active: {
    label: "活跃推进",
    en: "Active",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  dormant: {
    label: "暂缓旧项目",
    en: "Dormant",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  completed: {
    label: "阶段完成",
    en: "Completed",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  archived: {
    label: "已归档",
    en: "Archived",
    colorVar: "var(--atlas-slate)",
    softVar: "var(--atlas-surface-subtle)",
  },
  reference: {
    label: "参考资料",
    en: "Reference",
    colorVar: "var(--atlas-ink-muted)",
    softVar: "var(--atlas-surface-subtle)",
  },
};

export const OWNERSHIP_META: Record<ProjectOwnership, { label: string; short: string }> = {
  own_primary: { label: "第一作者 / 主线", short: "主线" },
  co_author: { label: "共同作者", short: "共作" },
  collaborator: { label: "协作课题", short: "协作" },
  industry: { label: "产学研 / 企业", short: "横向" },
  infra: { label: "工具与基建", short: "基建" },
  coursework: { label: "课程与助教", short: "课程" },
  reference: { label: "文献与参考库", short: "文献" },
  personal: { label: "行政与个人", short: "行政" },
};

export const VERIFICATION_META: Record<
  VerificationTier,
  { label: string; short: string; colorVar: string; softVar: string }
> = {
  human_verified: {
    label: "人工审核 Verified",
    short: "人工审核",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  canonical: {
    label: "当前代表版本",
    short: "代表版本",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  reference: {
    label: "有用参考 Ref",
    short: "参考",
    colorVar: "var(--atlas-ink-secondary)",
    softVar: "var(--atlas-surface-subtle)",
  },
  ai_draft: {
    label: "AI 草稿",
    short: "AI 草稿",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  regenerable: {
    label: "可重生成文件",
    short: "可重生成",
    colorVar: "var(--atlas-slate)",
    softVar: "var(--atlas-surface-subtle)",
  },
  superseded: {
    label: "旧版本",
    short: "旧版本",
    colorVar: "var(--atlas-ink-muted)",
    softVar: "var(--atlas-surface-subtle)",
  },
  excluded: {
    label: "隐私排除 Excluded",
    short: "已排除",
    colorVar: "var(--atlas-danger)",
    softVar: "var(--atlas-danger-soft)",
  },
};

export const ARCHETYPE_LABELS: Record<FileArchetype, string> = {
  manuscript: "论文/手稿",
  verified_note: "核定笔记",
  ai_dump: "AI 草稿",
  reference_doc: "参考文献",
  presentation: "PPT幻灯片",
  spreadsheet: "实验表格",
  code: "代码脚本",
  model_cad: "仿真/CAD",
  micrograph_raw: "原始显微图",
  plot_figure: "科研图表",
  qa_render: "校对渲染",
  sim_output: "仿真输出",
  archive: "压缩归档",
  binary_lib: "外部库/Repo",
  config: "配置文件",
  other: "其他文件",
};

export const SEARCH_MODALITY_LABELS: Array<{ id: SearchModality; label: string }> = [
  { id: "all", label: "全部" },
  { id: "project", label: "项目" },
  { id: "doc", label: "文档" },
  { id: "media", label: "显微图/图表" },
  { id: "slide", label: "PPT幻灯片" },
  { id: "data", label: "实验数据" },
  { id: "session", label: "AI 对话" },
  { id: "code", label: "代码" },
];

export const MEDIA_MODALITY_LABELS: Record<MediaModality | "all" | "slides", string> = {
  all: "全部影像",
  tem: "TEM",
  sem: "SEM",
  fib: "FIB",
  om: "OM 光学",
  ebsd: "EBSD",
  plot: "数据图表",
  figure: "论文插图",
  cad: "CAD/模型",
  slide_embed: "PPT内嵌",
  other: "其他",
  slides: "PPT幻灯片",
};

export const ANCHOR_KIND_META: Record<
  AnchorKind,
  { label: string; colorVar: string; softVar: string }
> = {
  conclusion: {
    label: "对话结论",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  pivot: {
    label: "方案调整",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  refutation: {
    label: "排除错误方案",
    colorVar: "var(--atlas-danger)",
    softVar: "var(--atlas-danger-soft)",
  },
  bug_fix: {
    label: "修复报错",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  parameter_correction: {
    label: "参数修改",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  hypothesis: {
    label: "初步设想",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  artifact_summary: {
    label: "结果小结",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
  question: {
    label: "待解决问题",
    colorVar: "var(--atlas-ink-secondary)",
    softVar: "var(--atlas-surface-subtle)",
  },
};

export const AGENT_META: Record<
  AgentKind,
  { label: string; short: string; colorVar: string; softVar: string }
> = {
  antigravity: {
    label: "Antigravity",
    short: "AGY",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  antigravity_cli: {
    label: "Antigravity CLI",
    short: "AGY-CLI",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
  codex: {
    label: "Codex",
    short: "CODEX",
    colorVar: "var(--atlas-verified)",
    softVar: "var(--atlas-verified-soft)",
  },
};

export const HYGIENE_TYPE_LABELS: Record<HygieneFindingType, string> = {
  secret_exposure: "敏感凭据隔离",
  pii_excluded: "个人隐私隔离",
  sync_conflict: "Syncthing 同步冲突",
  exact_duplicate: "完全重复文件",
  redundant_build: "临时编译缓存",
  stale_archive: "旧压缩包备份",
  version_clutter: "旧版本文件",
  stray_path_bug: "URL编码/路径异常",
  office_lock: "Office 临时锁文件",
  vendored_dump: "第三方代码库文件",
  reparse_junction: "NTFS 联接点",
  stray_root_file: "根目录散落文件",
};

export const HYGIENE_SEVERITY_META: Record<
  HygieneSeverity,
  { label: string; colorVar: string; softVar: string }
> = {
  critical: {
    label: "严重",
    colorVar: "var(--atlas-danger)",
    softVar: "var(--atlas-danger-soft)",
  },
  warning: {
    label: "警告",
    colorVar: "var(--atlas-orbit)",
    softVar: "var(--atlas-orbit-soft)",
  },
  info: {
    label: "提示",
    colorVar: "var(--atlas-accent)",
    softVar: "var(--atlas-accent-soft)",
  },
};

export const EDGE_TYPE_LABELS: Record<string, string> = {
  parent_of: "子课题",
  parent_child: "子课题",
  umbrella: "子课题",
  shares_mechanism: "共享物理机制",
  shares_alloy: "共享合金体系",
  uses_script: "复用仿真/代码",
  discusses: "会话讨论",
  refines: "演进深化",
  contradicts: "观点修订",
  cross_agent_link: "跨智能体引用",
  cites: "文献/文件引用",
};

export function describeResurfaceReason(
  ranking: {
    age_days: number;
    retrievability: number;
    context_similarity: number;
    forgetting_deficit: number;
    cross_link_degree?: number;
    resurf_reason_detail?: string | null;
    explanation?: Record<string, number | string | boolean>;
  } | null,
  openLoops: string[]
): string {
  const backendDetail = ranking?.resurf_reason_detail?.trim();
  if (backendDetail) return backendDetail;
  if (!ranking) return "高价值课题长期未更新，建议复盘。";
  const parts: string[] = [];
  if (ranking.age_days >= 14) {
    parts.push(`已静默 ${Math.round(ranking.age_days)} 天`);
  }
  if ((ranking.cross_link_degree ?? 0) > 0) {
    parts.push(`关联 ${ranking.cross_link_degree} 条跨课题线索`);
  } else if (ranking.context_similarity >= 0.35) {
    parts.push("与当前活跃机制存在关联");
  }
  if (openLoops.length > 0) {
    parts.push(`含 ${openLoops.length} 项待闭环问题`);
  }
  if (parts.length === 0) {
    return "高可信度阶段性休眠课题，建议按需复盘。";
  }
  return parts.join(" · ");
}
