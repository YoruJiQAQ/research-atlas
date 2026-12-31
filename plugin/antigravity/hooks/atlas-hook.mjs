#!/usr/bin/env node
/**
 * Research Atlas — Antigravity Lifecycle Hook (SessionStart, PreInvocation, Stop).
 *
 * Hard Invariants:
 * - Zero external npm dependencies (pure Node.js v22 built-ins + node:sqlite).
 * - Strictly read-only access to %LOCALAPPDATA%\ResearchAtlas\atlas.db (or ~/.research-atlas/atlas.db) ({ readOnly: true }).
 * - Never writes inside user workspace directories or <artifactDirectoryPath>. All hook state lives
 *   strictly under <ATLAS_HOME>/hook-state/<sha256(convId)[:16]>.json and
 *   Stop queue lines under <ATLAS_HOME>/dirty.ndjson.
 * - Path matching uses exact Python ProjectPathMatcher priority parity:
 *   (match_priority DESC, rel_path.length DESC).
 * - Post-trim revision-aware dedup: records `entity_kind:entity_id:revision` ONLY for
 *   entries that actually survive character-budget trimming, and includes a packet
 *   provenance marker (`pkt:<shortHash>`) for self-feedback isolation.
 * - NEVER emits `additionalContext` (rejected by Antigravity protojson). Uses strictly
 *   `{"injectSteps":[{"systemMessage":{"systemMessage":"..."}}]}`.
 * - Always fail-open: prints one JSON object on stdout and exits 0.
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import http from "node:http";
import crypto from "node:crypto";
import { fileURLToPath, pathToFileURL } from "node:url";

// Suppress Node v22 ExperimentalWarning for built-in node:sqlite so stderr stays clean.
const _origEmitWarning = process.emitWarning;
process.emitWarning = function filteredEmitWarning(warning, ...args) {
  const msg = typeof warning === "string" ? warning : warning?.message || "";
  const typ = typeof args[0] === "string" ? args[0] : args[0]?.type || warning?.name || "";
  if (typ === "ExperimentalWarning" && msg.includes("SQLite")) return;
  return _origEmitWarning.call(this, warning, ...args);
};

const MAX_STDIN_BYTES = 512 * 1024;
const STDIN_TIMEOUT_MS = 450;
const API_HOST = "127.0.0.1";
const API_PORT = 8765;
const MAX_DOSSIER_CHARS = 1100; // <= ~350 tokens
const MAX_RECALL_CHARS = 1280;  // <= ~400 tokens

const EN_STOPWORDS = new Set([
  "in", "on", "at", "to", "of", "by", "is", "it", "as", "or", "be", "we", "he", "me",
  "my", "so", "no", "do", "go", "up", "if", "an", "us", "am", "hi", "ok",
  "the", "and", "for", "that", "this", "with", "from", "have", "what", "when", "where",
  "which", "who", "whom", "whose", "why", "how", "are", "was", "were", "been", "being",
  "can", "could", "should", "would", "will", "shall", "may", "might", "must", "does",
  "did", "done", "doing", "not", "but", "into", "onto", "over", "under", "about", "above",
  "below", "between", "through", "during", "before", "after", "then", "than", "also",
  "just", "only", "very", "more", "most", "some", "any", "each", "every", "both", "all",
  "please", "help", "show", "tell", "give", "make", "write", "create", "check", "find",
  "list", "read", "open", "file", "files", "folder", "code", "script", "error", "fix",
  "update", "change", "test", "run", "hello", "thanks", "thank", "yes", "okay", "sure",
  "your", "you", "our", "mine", "their", "them", "they", "here", "there", "now", "today",
  "css", "html", "grid", "flex", "gap", "footer", "header", "navbar", "sidebar", "button",
  "margin", "padding", "webpage", "website", "page", "layout", "style", "color", "font",
  "center", "align", "width", "height", "container", "component", "react", "vite", "div",
  "span", "class", "function", "const", "return", "import", "export", "string", "number",
  "array", "object", "json", "http", "port", "server", "client", "build", "install",
  "package", "deploy", "docker", "git", "commit", "branch", "merge", "pull", "push",
  "ctrl", "shift", "alt", "meta", "click", "hover", "drag", "zoom", "pan", "scroll",
  "card", "panel", "modal", "drawer", "canvas", "tooltip", "badge", "pill", "icon",
  "label", "menu", "popup", "graph", "node", "edge", "ui", "ux",
  "svg", "ico", "webp", "png", "jpg", "jpeg", "viewbox", "stroke", "tabler", "lucide",
  "peek", "popover", "portal", "thumb", "thumbnail", "thumbnails", "breadcrumb",
]);

const CJK_STOPWORDS = new Set([
  "刚才", "目前", "现在", "应该", "同时", "并且", "一下", "看看", "还有", "旁边", "点击",
  "显示", "设置", "模式", "问题", "可以", "什么", "这个", "那个", "觉得", "效果", "如何",
  "怎么", "帮我", "请问", "谢谢", "你好", "这些", "那些", "为什么", "哪里", "哪个", "在哪",
  "能够", "需要", "已经", "今天", "昨天", "明天", "我们", "你们", "他们", "自己", "以及",
  "或者", "如果", "因为", "所以", "但是", "不过", "然后", "接着", "查看", "找一下", "查一下",
  "分析一下", "总结一下", "整理一下", "修改", "修复", "报错", "错误", "运行", "执行",
  "代码", "文件", "文件夹", "目录", "函数", "脚本", "测试", "简单", "内容",
  "之前", "以前", "上次", "讨论", "聊过", "提到", "说过", "写一个", "创建一个", "生成一个",
  "按住", "之后", "以后", "还要", "还要在", "按钮", "小选项", "选项", "行星", "主行星",
  "页面", "卡片", "弹窗", "面板", "图标", "颜色", "字体", "样式", "动画", "滚动", "缩放",
  "悬停", "拖拽", "交互", "界面", "前端", "后端", "优化", "改进", "调整", "增加", "加上",
  "去掉", "隐藏", "展开", "折叠", "默认", "感觉", "其实", "还是", "只是", "比如", "例如",
  "时候", "地方", "一点", "一些", "一样", "这样", "那样", "直接", "自动", "手动", "另外",
  "此外", "而且", "希望", "想要", "继续", "完成",
  "角色定位", "截图", "复制路径", "缩略图", "悬浮", "预览", "侧边栏", "画布", "网图", "纸牌",
]);

const CJK_STOPWORD_SPLIT_RE = new RegExp(
  Array.from(CJK_STOPWORDS)
    .sort((a, b) => b.length - a.length)
    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("|"),
  "g"
);

const NON_WORKSPACE_PATH_MARKERS = [
  "/windows/system32",
  "/node_modules/",
  "/.git/",
];

const DOMAIN_SIGNAL_ASCII_RE =
  /(?<![a-z0-9])(?:api|sdk|cli|sql|fts|mcp|rpc|rag|llm|gpu|cpu|hpc|slurm|docker|k8s|pytest|unittest|architecture|benchmark|experiment|simulation|micrograph|diffraction|spectrum|dataset|manuscript|thesis|paper|citation|doi|sem|tem|hrtem|stem|fib|ebsd|xrd|gixrd|eds|dsc|comsol|lammps|vasp|dft|zotero|pptx?|docx?|xlsx?|oipx|h5oina|opju|csv|tsv)(?![a-z0-9])/i;

const DOMAIN_SIGNAL_EXT_RE =
  /\.(?:pptx?|docx?|xlsx?|pdf|tiff?|emd|dm[345]|oipx|h5oina|opju|py|ts|tsx|js|mjs|rs|go|md|tex|bib|lmp|step|stp|csv|yaml|yml|toml)(?![a-z0-9])/i;

const DOMAIN_SIGNAL_CJK_RE =
  /实验|论文|开题|课题|组会|答辩|综述|文献|架构|设计|接口|数据库|性能|基准|仿真|模拟|显微|光谱|衍射|数据集|会话|结论|方案|总结|文档|项目|规程|手册|指南|模型|算法|参数|验证|分析/i;

const META_ROLE_PROMPT_RE =
  /角色定位\s*[（(]?\s*重要\s*[)）]?|角色定位\s*[:：]|角色设定\s*[（(]?\s*重要\s*[)）]?|你现在扮演|作为资深\s*(?:ui|ux|前端|产品)|system\s*prompt\s*[:：]/i;

const ICON_OR_VECTOR_ASSET_RE =
  /\.(?:svg|ico|cur|icns|woff2?|ttf|otf|eot)$/i;

const ICON_ASSET_PATH_RE =
  /(?:^|\/)(?:icons?|tabler-[a-z0-9_-]*|lucide|svg_output|svg_final|assets\/icons?)(?:\/|$)/i;

function isMetaRolePrompt(prompt) {
  return META_ROLE_PROMPT_RE.test(String(prompt || ""));
}

function isIconOrUiAssetRow(r) {
  if (!r || typeof r !== "object") return false;
  const title = String(r.title || r.name || "").trim();
  const rel = String(r.rel_path || "").replace(/\\/g, "/").trim();
  const abs = String(r.abs_path || "").replace(/\\/g, "/").trim();
  return (
    ICON_OR_VECTOR_ASSET_RE.test(title) ||
    ICON_OR_VECTOR_ASSET_RE.test(rel) ||
    ICON_OR_VECTOR_ASSET_RE.test(abs) ||
    ICON_ASSET_PATH_RE.test(rel) ||
    ICON_ASSET_PATH_RE.test(abs)
  );
}

function hasDomainSignal(prompt) {
  const s = String(prompt || "");
  if (isMetaRolePrompt(s)) return false;
  return DOMAIN_SIGNAL_ASCII_RE.test(s) || DOMAIN_SIGNAL_EXT_RE.test(s) || DOMAIN_SIGNAL_CJK_RE.test(s);
}

let _configuredRootsCache = null;

function getConfiguredWorkspaceRoots() {
  if (_configuredRootsCache) return _configuredRootsCache;
  const roots = [];
  if (process.env.RESEARCH_ATLAS_CORPUS_ROOT) {
    const n = normalizeWinPath(process.env.RESEARCH_ATLAS_CORPUS_ROOT);
    if (n) roots.push(n);
  }
  try {
    const sp = path.join(getAtlasHome(), "settings.json");
    if (fs.existsSync(sp)) {
      const s = JSON.parse(fs.readFileSync(sp, "utf8"));
      if (typeof s?.default_corpus_root === "string" && s.default_corpus_root.trim()) {
        const n = normalizeWinPath(s.default_corpus_root);
        if (n && !roots.includes(n)) roots.push(n);
      }
      const groups = s?.workspace_groups?.groups;
      if (Array.isArray(groups)) {
        for (const g of groups) {
          if (!Array.isArray(g?.paths)) continue;
          for (const p of g.paths) {
            const n = normalizeWinPath(p);
            if (n && !roots.includes(n)) roots.push(n);
          }
        }
      }
    }
  } catch {}
  _configuredRootsCache = roots;
  return roots;
}

function isInConfiguredWorkspace(candidatePaths) {
  const roots = getConfiguredWorkspaceRoots();
  if (!roots.length) return false;
  return candidatePaths.some(
    (p) => !isKnownNonWorkspacePath(p) && roots.some((r) => p === r || p.startsWith(r + "/"))
  );
}

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function getAtlasHome() {
  if (process.env.RESEARCH_ATLAS_HOME) {
    return path.resolve(process.env.RESEARCH_ATLAS_HOME);
  }
  const localAppData = process.env.LOCALAPPDATA;
  if (localAppData) {
    return path.join(localAppData, "ResearchAtlas");
  }
  return path.join(os.homedir(), ".research-atlas");
}

function getDbPath() {
  if (process.env.RESEARCH_ATLAS_DB) {
    return path.resolve(process.env.RESEARCH_ATLAS_DB);
  }
  return path.join(getAtlasHome(), "atlas.db");
}

function readStdinJson() {
  return new Promise((resolve) => {
    const chunks = [];
    let total = 0;
    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      process.stdin.off("data", onData);
      process.stdin.off("error", onErr);
      process.stdin.off("end", onEnd);
      try {
        process.stdin.pause();
        process.stdin.destroy();
      } catch {}
      resolve(val);
    };
    const onData = (c) => {
      const buf = Buffer.isBuffer(c) ? c : Buffer.from(c);
      total += buf.length;
      if (total > MAX_STDIN_BYTES) {
        finish(null);
        return;
      }
      chunks.push(buf);
    };
    const onErr = () => finish(null);
    const onEnd = () => {
      try {
        const raw = Buffer.concat(chunks).toString("utf8").trim();
        if (!raw) return finish(null);
        const parsed = JSON.parse(raw);
        finish(parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null);
      } catch {
        finish(null);
      }
    };
    const timer = setTimeout(() => finish(null), STDIN_TIMEOUT_MS);
    process.stdin.on("data", onData);
    process.stdin.on("error", onErr);
    process.stdin.on("end", onEnd);
  });
}

function normalizeWinPath(raw) {
  if (typeof raw !== "string") return "";
  let s = raw.trim();
  if (!s) return "";
  if (s.toLowerCase().startsWith("file://")) {
    try {
      s = fileURLToPath(s);
    } catch {
      s = decodeURIComponent(s.replace(/^file:\/\/\/?/i, ""));
    }
  }
  if (s.startsWith("\\\\?\\UNC\\")) {
    s = "\\\\" + s.slice(8);
  } else if (s.startsWith("\\\\?\\")) {
    s = s.slice(4);
  }
  return s.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
}

function toSafeFileUri(absPath) {
  if (!absPath || typeof absPath !== "string") return "";
  try {
    let clean = absPath.trim();
    if (clean.startsWith("\\\\?\\")) clean = clean.slice(4);
    return pathToFileURL(clean).href;
  } catch {
    return "file:///" + String(absPath).replace(/\\/g, "/").replace(/^\/+/, "");
  }
}

function truncateText(text, maxLen) {
  const clean = String(text ?? "").replace(/\s+/g, " ").trim();
  if (clean.length <= maxLen) return clean;
  return clean.slice(0, Math.max(0, maxLen - 1)).trimEnd() + "…";
}

function safeJsonArray(raw) {
  if (!raw || typeof raw !== "string") return [];
  try {
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === "EPERM");
  }
}

async function openReadOnlyDb() {
  const dbPath = getDbPath();
  if (!fs.existsSync(dbPath)) return null;
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(dbPath, { readOnly: true });
  db.exec("PRAGMA busy_timeout = 1000;");
  db.exec("PRAGMA query_only = ON;");
  return db;
}

function getSchemaCapabilities(db) {
  const colsOf = (tbl) => {
    try {
      return new Set(db.prepare(`PRAGMA table_info(${tbl})`).all().map((r) => r.name));
    } catch {
      return new Set();
    }
  };
  const hasTable = (tbl) => {
    try {
      return Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?").get(tbl));
    } catch {
      return false;
    }
  };
  return {
    filesCols: colsOf("files"),
    anchorCols: colsOf("conversation_anchors"),
    slideCols: colsOf("ppt_slides"),
    hasResearchClaims: hasTable("research_claims"),
  };
}

function isKnownNonWorkspacePath(normPath) {
  if (!normPath) return false;
  return NON_WORKSPACE_PATH_MARKERS.some((m) => normPath.includes(m));
}

function collectCandidatePaths(input) {
  const out = [];
  if (typeof input.cwd === "string" && input.cwd.trim()) {
    out.push(normalizeWinPath(input.cwd));
  }
  if (Array.isArray(input.workspacePaths)) {
    for (const wp of input.workspacePaths) {
      const n = normalizeWinPath(wp);
      if (n && !out.includes(n)) out.push(n);
    }
  }
  return out.filter(Boolean);
}

/**
 * Resolve a directory/workspace path to a Research Atlas project with exact parity
 * to Python `taxonomy.ProjectPathMatcher`:
 *   sort matching rules by (match_priority DESC, rel_path.length DESC, exactMatch DESC).
 */
function resolveProjectForPaths(db, candidatePaths) {
  if (!candidatePaths.length) return null;

  const wsRows = db
    .prepare(
      `SELECT id, label, root_path, kind, domain
       FROM workspaces
       WHERE enabled = 1 AND domain IN ('research', 'general') AND kind IN ('corpus', 'external_corpus')`
    )
    .all();

  if (!wsRows.length) return null;
  const wsById = new Map();
  for (const ws of wsRows) {
    wsById.set(ws.id, { ...ws, normRoot: normalizeWinPath(ws.root_path) });
  }

  const ppRows = db
    .prepare(
      `SELECT pp.project_id, pp.workspace_id, pp.rel_path, pp.path_role, pp.match_priority,
              p.name, p.short_label, p.summary, p.status, p.domain, p.open_loops_json,
              p.file_count, p.media_count, p.slide_count, p.session_count, p.last_activity_at
       FROM project_paths pp
       JOIN projects p ON p.id = pp.project_id
       WHERE p.domain IN ('research', 'general')`
    )
    .all();

  const matches = [];
  for (const cand of candidatePaths) {
    if (isKnownNonWorkspacePath(cand)) continue;
    for (const row of ppRows) {
      const ws = wsById.get(row.workspace_id);
      if (!ws || !ws.normRoot) continue;
      const rel = String(row.rel_path || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").toLowerCase();
      const fullPath = rel ? `${ws.normRoot}/${rel}` : ws.normRoot;

      const isExact = cand === fullPath;
      const isPrefix = !isExact && cand.startsWith(fullPath + "/");
      if (isExact || isPrefix) {
        matches.push({
          project: row,
          workspace: ws,
          priority: Number.isFinite(Number(row.match_priority)) ? Number(row.match_priority) : 100,
          relLen: rel.length,
          isExact: isExact ? 1 : 0,
        });
      }
    }
  }

  if (matches.length) {
    matches.sort((a, b) => {
      if (b.priority !== a.priority) return b.priority - a.priority; // match_priority DESC
      if (b.relLen !== a.relLen) return b.relLen - a.relLen;         // len(rel_path) DESC
      return b.isExact - a.isExact;
    });
    return { kind: "project", project: matches[0].project, workspace: matches[0].workspace };
  }

  // Check if cwd is directly at a registered workspace corpus root
  for (const cand of candidatePaths) {
    if (isKnownNonWorkspacePath(cand)) continue;
    for (const ws of wsById.values()) {
      if (cand === ws.normRoot || cand.startsWith(ws.normRoot + "/")) {
        return { kind: "workspace", workspace: ws };
      }
    }
  }
  return null;
}

function makePacketId(parts) {
  return crypto.createHash("sha256").update(parts.join("|")).digest("hex").slice(0, 8);
}

function handleSessionStart(db, input) {
  const candidates = collectCandidatePaths(input);
  if (!candidates.length) return {};

  const resolved = resolveProjectForPaths(db, candidates);
  if (!resolved) return {};
  const caps = getSchemaCapabilities(db);

  if (resolved.kind === "workspace") {
    const topProjects = db
      .prepare(
        `SELECT p.id, p.name, p.status, p.session_count, p.file_count,
                COALESCE(r.s_main, 0) AS s_main, COALESCE(r.s_resurf, 0) AS s_resurf
         FROM projects p
         LEFT JOIN ranking_state r ON r.project_id = p.id
         WHERE p.workspace_id = ? AND p.domain IN ('research', 'general') AND p.status != 'archived'
         ORDER BY s_main DESC, p.last_activity_at DESC
         LIMIT 5`
      )
      .all(resolved.workspace.id);
    if (!topProjects.length) return {};
    const pkt = makePacketId(["ws", resolved.workspace.id, ...topProjects.map((p) => p.id)]);
    const headerLines = [
      `[Research Atlas · 工作区档案 · pkt:${pkt}]`,
      `Workspace: ${resolved.workspace.label} (strictly read-only; index in %LOCALAPPDATA%\\ResearchAtlas\\)`,
      `Top active tracks:`,
    ];
    const bodyLines = topProjects.map(
      (p) => `- ${truncateText(p.name, 64)} (${p.id}, ${p.status}, ${p.file_count} files, ${p.session_count} sessions)`
    );
    const footerLine = "Drill-down: call `atlas_project_map` or `atlas_search` before scanning folders.";
    return makeInjectResponse(assembleBudgetedMessage(headerLines, bodyLines, footerLine, MAX_DOSSIER_CHARS));
  }

  const proj = resolved.project;
  const canonicalFiles = db
    .prepare(
      `SELECT id, name, rel_path, abs_path, archetype, one_line_abstract
       FROM files
       WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 1
         AND LOWER(COALESCE(ext, '')) NOT IN ('.svg', '.ico')
       ORDER BY verify_weight DESC, mtime_ns DESC
       LIMIT 6`
    )
    .all(proj.project_id)
    .filter((f) => !isIconOrUiAssetRow(f))
    .slice(0, 3);

  const recentConvs = db
    .prepare(
      `SELECT id, native_id, agent, title, last_modified_at, deep_link_uri
       FROM conversations
       WHERE project_id = ? AND domain IN ('research', 'general')
       ORDER BY last_modified_at DESC
       LIMIT 3`
    )
    .all(proj.project_id);

  let activeClaims = [];
  if (caps.hasResearchClaims) {
    try {
      activeClaims = db
        .prepare(
          `SELECT id, claim_text, claim_kind, source_coord
           FROM research_claims
           WHERE project_id = ? AND status = 'active'
           ORDER BY CASE WHEN claim_kind = 'correction' THEN 0 ELSE 1 END,
                    COALESCE(updated_at, occurred_at, '') DESC
           LIMIT 2`
        )
        .all(proj.project_id);
    } catch {}
  }

  const openLoops = safeJsonArray(proj.open_loops_json)
    .map((x) => (typeof x === "string" ? x.trim() : ""))
    .filter(Boolean)
    .slice(0, 2);

  const pkt = makePacketId([
    "proj",
    proj.project_id,
    ...canonicalFiles.map((f) => f.id),
    ...recentConvs.map((c) => c.id),
  ]);

  const headerLines = [
    `[Research Atlas · 项目档案 · pkt:${pkt}]`,
    `Project: ${truncateText(proj.name, 72)} (${proj.project_id}) | ${proj.status} | Files:${proj.file_count} Media:${proj.media_count} Slides:${proj.slide_count} Sessions:${proj.session_count}`,
  ];
  const bodyLines = [];
  if (proj.summary) {
    bodyLines.push(`Summary: ${truncateText(proj.summary, 115)}`);
  }
  if (activeClaims.length) {
    bodyLines.push("Active decisions/corrections:");
    for (const cl of activeClaims) {
      const coord = cl.source_coord ? ` (${cl.source_coord})` : "";
      bodyLines.push(`- [${cl.claim_kind}] ${truncateText(cl.claim_text, 78)}${coord}`);
    }
  }
  if (canonicalFiles.length) {
    bodyLines.push("Canonical files:");
    for (const f of canonicalFiles) {
      const rel = String(f.rel_path || "");
      const compactRel = rel.length <= 68 ? rel : `…/${rel.slice(-(66))}`;
      const absHint = f.one_line_abstract ? ` — ${truncateText(f.one_line_abstract, 40)}` : "";
      bodyLines.push(`- ${truncateText(f.name, 48)} (${compactRel})${absHint}`);
    }
  }
  if (recentConvs.length) {
    bodyLines.push("Recent sessions:");
    for (const c of recentConvs) {
      const link = formatSessionLink(c.agent, c.native_id, c.deep_link_uri);
      bodyLines.push(`- [${c.agent}] ${truncateText(c.title || c.native_id, 46)} (${link})`);
    }
  }
  if (openLoops.length) {
    bodyLines.push(`Open loops: ${openLoops.map((l) => truncateText(l, 58)).join("; ")}`);
  }
  const footerLine = "Drill-down: call `atlas_search`, `atlas_timeline`, or `atlas_detail` before rescanning folders.";

  return makeInjectResponse(assembleBudgetedMessage(headerLines, bodyLines, footerLine, MAX_DOSSIER_CHARS));
}

function cleanUserPrompt(raw) {
  if (typeof raw !== "string") return "";
  let s = raw;
  const metaIdx = s.indexOf("<ADDITIONAL_METADATA>");
  if (metaIdx !== -1) s = s.slice(0, metaIdx);
  s = s.replace(/<\/?USER_REQUEST>/gi, " ");
  return s.replace(/\s+/g, " ").trim();
}

function escapeFtsTerm(term) {
  return `"${String(term).replace(/"/g, '""')}"`;
}

function extractQueryTerms(prompt) {
  const uniTerms = [];
  const triTerms = [];
  const matchUnits = [];
  const seenUni = new Set();
  const seenTri = new Set();
  const seenUnits = new Set();

  // 1. English / alphanumeric / identifier tokens (2+ chars, incl. API, CLI, SQL, v2)
  const enMatches = prompt.match(/[A-Za-z0-9][A-Za-z0-9._-]{1,}/g) || [];
  for (const rawTok of enMatches) {
    const tok = rawTok.replace(/^[._-]+|[._-]+$/g, "");
    if (tok.length < 2) continue;
    const tl = tok.toLowerCase();
    if (EN_STOPWORDS.has(tl)) continue;
    if (/^\d{1,3}$/.test(tl)) continue; // skip bare small numbers like "10", "2"
    if (!seenUni.has(tl)) {
      seenUni.add(tl);
      uniTerms.push(tok);
    }
    if (!seenUnits.has(tl)) {
      seenUnits.add(tl);
      matchUnits.push(tl);
    }
    if (tok.includes("-")) {
      for (const part of tok.split("-")) {
        const pl = part.toLowerCase();
        if (part.length >= 2 && !EN_STOPWORDS.has(pl) && !seenUni.has(pl)) {
          seenUni.add(pl);
          uniTerms.push(part);
        }
      }
    }
  }

  // 2. CJK runs: strip/split conversational stopwords first, then split on particles
  const cjkRuns = prompt.match(/[\u4e00-\u9fff]{2,}/g) || [];
  const particleRe = /[的了在和与及对把是中里吗呢啊吧过还也都挺很不到从由为用去来看查找问说讲做请帮将给被向着平]+/g;
  for (const run of cjkRuns) {
    const stripped = run.replace(CJK_STOPWORD_SPLIT_RE, " ");
    const pieces = stripped
      .split(/[\s]+/)
      .flatMap((seg) => seg.split(particleRe))
      .filter((p) => p.length >= 2);
    for (const piece of pieces) {
      if (CJK_STOPWORDS.has(piece)) continue;
      const effective = piece;

      if (!seenUni.has(effective)) {
        seenUni.add(effective);
        uniTerms.push(effective);
      }
      if (!seenUnits.has(effective)) {
        seenUnits.add(effective);
        matchUnits.push(effective);
      }
      if (effective.length >= 3) {
        if (effective.length <= 6 && !seenTri.has(effective)) {
          seenTri.add(effective);
          triTerms.push(effective);
        } else if (effective.length > 6) {
          for (let i = 0; i <= effective.length - 4 && triTerms.length < 6; i += 2) {
            const chunk = effective.slice(i, i + 4);
            if (!CJK_STOPWORDS.has(chunk) && !seenTri.has(chunk)) {
              seenTri.add(chunk);
              triTerms.push(chunk);
            }
          }
        }
      }
    }
  }

  return {
    uniTerms: uniTerms.slice(0, 8),
    triTerms: triTerms.slice(0, 5),
    matchUnits: matchUnits.slice(0, 10),
    hasExplicitResearchMarker: hasDomainSignal(prompt),
  };
}

/**
 * Unified Atlas-local hook state path:
 * STRICTLY <ATLAS_HOME>/hook-state/<sha256(convId)[:16]>.json
 * (NEVER writes into <artifactDirectoryPath>/scratch/ or user workspace directories).
 */
function getHookStatePath(input) {
  const convId = String(input.conversationId || input.session_id || "default").trim();
  const h = crypto.createHash("sha256").update(convId).digest("hex").slice(0, 16);
  return path.join(getAtlasHome(), "hook-state", `${h}.json`);
}

function hashPrompt(cleanedPrompt) {
  return crypto.createHash("sha256").update(String(cleanedPrompt || "")).digest("hex");
}

function loadConvHookState(statePath, conversationId) {
  try {
    if (!fs.existsSync(statePath)) {
      return { injected: new Set(), lastPromptHash: null };
    }
    const raw = JSON.parse(fs.readFileSync(statePath, "utf8"));
    if (!raw || typeof raw !== "object") {
      return { injected: new Set(), lastPromptHash: null };
    }
    const convEntry = raw.conversations && raw.conversations[conversationId];
    if (convEntry && typeof convEntry === "object" && !Array.isArray(convEntry)) {
      const list = Array.isArray(convEntry.injected) ? convEntry.injected : [];
      return {
        injected: new Set(list.filter((x) => typeof x === "string")),
        lastPromptHash: typeof convEntry.lastPromptHash === "string" ? convEntry.lastPromptHash : null,
      };
    }
    const list = Array.isArray(convEntry)
      ? convEntry
      : Array.isArray(raw.injected)
        ? raw.injected
        : [];
    const lph = typeof raw.lastPromptHash === "string" ? raw.lastPromptHash : null;
    return {
      injected: new Set(list.filter((x) => typeof x === "string")),
      lastPromptHash: lph,
    };
  } catch {
    return { injected: new Set(), lastPromptHash: null };
  }
}

function saveConvHookState(statePath, conversationId, injectedSet, lastPromptHash) {
  try {
    fs.mkdirSync(path.dirname(statePath), { recursive: true });
    let data = { lastPromptHash: null, conversations: {} };
    if (fs.existsSync(statePath)) {
      try {
        const prev = JSON.parse(fs.readFileSync(statePath, "utf8"));
        if (prev && typeof prev === "object" && prev.conversations && typeof prev.conversations === "object") {
          data = prev;
        }
      } catch {}
    }
    data.lastPromptHash = lastPromptHash || null;
    data.conversations[conversationId] = {
      lastPromptHash: lastPromptHash || null,
      injected: Array.from(injectedSet).slice(-160),
    };
    data.updatedAt = new Date().toISOString();
    fs.writeFileSync(statePath, JSON.stringify(data, null, 2), "utf8");
  } catch {
    // Strictly fail-open
  }
}

function formatSessionLink(agent, nativeId, deepLinkUri) {
  if (deepLinkUri && typeof deepLinkUri === "string" && deepLinkUri.trim()) {
    return deepLinkUri.trim();
  }
  if (agent === "codex") return `codex://threads/${nativeId}`;
  return `conversation://${nativeId}`;
}

function formatAnchorCoord(a) {
  const kind = a.source_coord_kind || "";
  if (kind === "jsonl_line" && a.line_number != null) return `line ${a.line_number}`;
  if (kind === "rollout_ordinal" && a.rollout_ordinal != null) return `ord ${a.rollout_ordinal}`;
  if (kind === "step_index" && a.step_index != null) return `step ${a.step_index}`;
  if (a.agent === "codex") {
    if (a.rollout_ordinal != null) return `ord ${a.rollout_ordinal}`;
    if (a.line_number != null) return `line ${a.line_number}`;
    return "codex";
  }
  return a.step_index != null ? `step ${a.step_index}` : "antigravity";
}

function computeEntityRevision(db, caps, row) {
  const kind = row.entity_kind;
  const id = row.entity_id;
  try {
    if (kind === "file") {
      const selParts = ["CAST(mtime_ns AS TEXT) AS mtime_str", "content_hash"];
      if (caps.filesCols.has("source_revision")) selParts.push("source_revision");
      if (caps.filesCols.has("review_state")) selParts.push("review_state");
      if (caps.filesCols.has("adoption_state")) selParts.push("adoption_state");
      const f = db.prepare(`SELECT ${selParts.join(", ")} FROM files WHERE id = ?`).get(id);
      if (f) {
        const baseRev = f.source_revision || f.mtime_str || f.content_hash || row.updated_at || "v1";
        const decRev = [f.review_state || "", f.adoption_state || ""].filter(Boolean).join("/");
        return decRev ? `${baseRev}:${decRev}` : String(baseRev);
      }
    } else if (kind === "slide") {
      if (caps.slideCols.has("source_revision")) {
        const s = db.prepare("SELECT source_revision, indexed_at FROM ppt_slides WHERE id = ?").get(id);
        if (s) return String(s.source_revision || s.indexed_at || row.updated_at || "v1");
      }
    } else if (kind === "anchor") {
      const selParts = ["content_hash"];
      if (caps.anchorCols.has("is_user_correction")) selParts.push("is_user_correction");
      const a = db.prepare(`SELECT ${selParts.join(", ")} FROM conversation_anchors WHERE id = ?`).get(id);
      if (a) {
        return `${a.content_hash || row.updated_at || "v1"}${a.is_user_correction ? ":u" : ""}`;
      }
    }
  } catch {}
  return String(row.content_hash || row.updated_at || "v1");
}

function queryMatchingResearchClaims(db, caps, projectIds, compiledUnits, alreadyInjected) {
  if (!caps.hasResearchClaims) return [];
  try {
    const rows = db
      .prepare(
        `SELECT id, project_id, claim_text, claim_kind, status, source_kind, source_id, source_coord, occurred_at, updated_at
         FROM research_claims
         WHERE status = 'active'
         ORDER BY CASE WHEN claim_kind = 'correction' THEN 0 WHEN claim_kind = 'decision' THEN 1 ELSE 2 END,
                  COALESCE(updated_at, occurred_at, '') DESC
         LIMIT 40`
      )
      .all();
    const out = [];
    const projSet = new Set(projectIds.filter(Boolean));
    for (const cl of rows) {
      const rev = String(cl.updated_at || cl.occurred_at || cl.status || "active");
      const dedupKey = `claim:${cl.id}:${rev}`;
      if (alreadyInjected.has(dedupKey)) continue;

      const textLow = String(cl.claim_text || "").toLowerCase();
      let unitHits = 0;
      for (const { u, isAscii, re } of compiledUnits) {
        if (isAscii ? re.test(textLow) : textLow.includes(u)) unitHits++;
      }
      const sameProj = projSet.has(cl.project_id);
      if (unitHits >= 1 || (sameProj && (cl.claim_kind === "correction" || cl.claim_kind === "decision"))) {
        out.push({
          dedupKey,
          score: unitHits * 2 + (sameProj ? 1.5 : 0) + (cl.claim_kind === "correction" ? 1.0 : 0.4),
          claim: cl,
        });
      }
    }
    out.sort((a, b) => b.score - a.score);
    return out.slice(0, 2);
  } catch {
    return [];
  }
}

function handlePreInvocation(db, input, preloadedState = null) {
  // Strictly gate on invocationNum === 0 (once per user turn, zero overhead on follow-up tool loops)
  if (input.invocationNum !== 0) return {};

  const cleanedPrompt = cleanUserPrompt(input.lastUserInput);
  if (cleanedPrompt.length < 12) return {};

  const convId = String(input.conversationId || input.session_id || "default").trim();
  const statePath = getHookStatePath(input);
  const promptHash = hashPrompt(cleanedPrompt);
  const convState = preloadedState || loadConvHookState(statePath, convId);
  if (convState.lastPromptHash && convState.lastPromptHash === promptHash) {
    return {};
  }

  // Never auto-inject on meta-role instructions ("角色定位（重要）")
  if (isMetaRolePrompt(cleanedPrompt)) {
    saveConvHookState(statePath, convId, convState.injected, promptHash);
    return {};
  }

  const { uniTerms, triTerms, matchUnits, hasExplicitResearchMarker } = extractQueryTerms(cleanedPrompt);
  if (!uniTerms.length && !triTerms.length) {
    saveConvHookState(statePath, convId, convState.injected, promptHash);
    return {};
  }

  // Require at least one genuine domain signal OR cwd inside a registered/configured workspace
  const candidates = collectCandidatePaths(input);
  const resolvedCtx = resolveProjectForPaths(db, candidates);
  const inWorkspace = Boolean(resolvedCtx) || isInConfiguredWorkspace(candidates);
  if ((!inWorkspace && !hasExplicitResearchMarker) || (candidates.some(isKnownNonWorkspacePath) && !hasExplicitResearchMarker)) {
    saveConvHookState(statePath, convId, convState.injected, promptHash);
    return {};
  }

  const caps = getSchemaCapabilities(db);
  const fused = new Map();

  if (uniTerms.length) {
    const uniQuery = uniTerms.map(escapeFtsTerm).join(" OR ");
    try {
      const rows = db
        .prepare(
          `SELECT s.doc_id, s.entity_kind, s.entity_id, s.project_id, s.modality,
                  s.title, s.subtitle, s.abstract, s.body, s.rel_path, s.abs_path,
                  s.verify_weight, s.is_canonical, s.updated_at, s.content_hash,
                  bm25(docs_fts_uni, 4.0, 2.5, 1.0, 2.0, 1.5) AS rank_score
           FROM docs_fts_uni
           JOIN search_docs s ON s.doc_id = docs_fts_uni.rowid
           WHERE docs_fts_uni MATCH ?
             AND s.is_excluded = 0
             AND s.domain IN ('research', 'general')
           ORDER BY rank_score ASC
           LIMIT 20`
        )
        .all(uniQuery);
      rows
        .filter((row) => !isIconOrUiAssetRow(row))
        .forEach((row, idx) => {
          const entry = fused.get(row.doc_id) || { row, rUni: null, rTri: null, bm25Uni: null, bm25Tri: null };
          entry.rUni = idx + 1;
          entry.bm25Uni = row.rank_score;
          fused.set(row.doc_id, entry);
        });
    } catch {}
  }

  if (triTerms.length) {
    const triQuery = triTerms.map(escapeFtsTerm).join(" OR ");
    try {
      const rows = db
        .prepare(
          `SELECT s.doc_id, s.entity_kind, s.entity_id, s.project_id, s.modality,
                  s.title, s.subtitle, s.abstract, s.body, s.rel_path, s.abs_path,
                  s.verify_weight, s.is_canonical, s.updated_at, s.content_hash,
                  bm25(docs_fts_tri, 4.0, 2.5, 1.0, 1.5) AS rank_score
           FROM docs_fts_tri
           JOIN search_docs s ON s.doc_id = docs_fts_tri.rowid
           WHERE docs_fts_tri MATCH ?
             AND s.is_excluded = 0
             AND s.domain IN ('research', 'general')
           ORDER BY rank_score ASC
           LIMIT 20`
        )
        .all(triQuery);
      rows
        .filter((row) => !isIconOrUiAssetRow(row))
        .forEach((row, idx) => {
          const entry = fused.get(row.doc_id) || { row, rUni: null, rTri: null, bm25Uni: null, bm25Tri: null };
          entry.rTri = idx + 1;
          entry.bm25Tri = row.rank_score;
          fused.set(row.doc_id, entry);
        });
    } catch {}
  }

  const compiledUnits = matchUnits.map((u) => {
    const isAscii = /^[a-z0-9._-]+$/i.test(u);
    const re = isAscii
      ? new RegExp(`(?<![a-z0-9])${u.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![a-z0-9])`, "i")
      : null;
    return { u, isAscii, re };
  });

  // Lookup is_user_correction flags for candidate anchors if migrated column exists
  const userCorrectionIds = new Set();
  if (caps.anchorCols.has("is_user_correction") && fused.size) {
    const ancIds = [];
    for (const item of fused.values()) {
      if (item.row.entity_kind === "anchor") ancIds.push(item.row.entity_id);
    }
    if (ancIds.length) {
      try {
        const placeholders = ancIds.map(() => "?").join(",");
        const corrRows = db
          .prepare(`SELECT id FROM conversation_anchors WHERE is_user_correction = 1 AND id IN (${placeholders})`)
          .all(...ancIds);
        for (const cr of corrRows) userCorrectionIds.add(cr.id);
      } catch {}
    }
  }

  const scored = [];
  for (const item of fused.values()) {
    const r = item.row;
    const hayTitle = `${r.title} ${r.subtitle} ${r.rel_path}`.toLowerCase();
    const hayFull = `${hayTitle} ${r.abstract} ${(r.body || "").slice(0, 1500)}`.toLowerCase();

    let unitHits = 0;
    let titleHits = 0;
    for (const { u, isAscii, re } of compiledUnits) {
      const matchedFull = isAscii ? re.test(hayFull) : hayFull.includes(u);
      if (matchedFull) {
        unitHits++;
        if (isAscii ? re.test(hayTitle) : hayTitle.includes(u)) titleHits++;
      } else if (!isAscii && u.length >= 4 && /[\u4e00-\u9fff]/.test(u)) {
        for (let i = 0; i <= u.length - 3; i++) {
          if (hayFull.includes(u.slice(i, i + 3))) {
            unitHits += 0.6;
            break;
          }
        }
      }
    }

    const isUserCorrection = r.entity_kind === "anchor" && userCorrectionIds.has(r.entity_id);
    const dualChannel = item.rUni !== null && item.rTri !== null;
    const isHighSignalEntity =
      isUserCorrection ||
      r.entity_kind === "anchor" ||
      r.entity_kind === "conversation" ||
      r.entity_kind === "project" ||
      r.entity_kind === "slide" ||
      r.entity_kind === "media" ||
      Number(r.verify_weight) >= 0.85;

    const passesGate =
      (dualChannel && unitHits >= 1.5) ||
      unitHits >= 2 ||
      (hasExplicitResearchMarker && unitHits >= 1 && (titleHits >= 1 || isHighSignalEntity));
    if (!passesGate) continue;

    let rrf = (item.rUni ? 1.2 / (60 + item.rUni) : 0) + (item.rTri ? 1.0 / (60 + item.rTri) : 0);
    rrf *= 0.85 + 0.15 * (Number(r.verify_weight) || 0.5);
    if (isUserCorrection) rrf *= 1.45;
    else if (r.entity_kind === "anchor" || r.entity_kind === "conversation") rrf *= 1.22;
    if (r.is_canonical) rrf *= 1.08;
    rrf *= 1 + 0.18 * Math.min(4, unitHits) + 0.12 * Math.min(3, titleHits);

    scored.push({ ...item, score: rrf, unitHits, dualChannel, isUserCorrection });
  }

  scored.sort((a, b) => b.score - a.score);

  const alreadyInjected = convState.injected;
  const matchedProjIds = scored.slice(0, 4).map((s) => s.row.project_id).filter(Boolean);
  if (resolvedCtx?.kind === "project") matchedProjIds.unshift(resolvedCtx.project.project_id);

  // Query active user decisions/corrections from research_claims (if table exists)
  const claimMatches = queryMatchingResearchClaims(db, caps, matchedProjIds, compiledUnits, alreadyInjected);

  // Attach revision-aware dedupKey and filter out already-injected revisions
  const fresh = [];
  for (const s of scored) {
    const rev = computeEntityRevision(db, caps, s.row);
    const dedupKey = `${s.row.entity_kind}:${s.row.entity_id}:${rev}`;
    if (alreadyInjected.has(dedupKey)) continue;
    fresh.push({ ...s, dedupKey });
  }

  if (!fresh.length && !claimMatches.length) {
    saveConvHookState(statePath, convId, alreadyInjected, promptHash);
    return {};
  }

  // Pick up to 4 diverse high-signal hits (reserving room for any matched claims)
  const maxEntityPicks = Math.max(2, 4 - Math.min(1, claimMatches.length));
  const picked = [];
  let sessionCount = 0;
  let artifactCount = 0;
  for (const item of fresh) {
    if (picked.length >= maxEntityPicks) break;
    const isSess = item.row.entity_kind === "anchor" || item.row.entity_kind === "conversation";
    if (
      isSess &&
      !item.isUserCorrection &&
      sessionCount >= 2 &&
      fresh.some((f) => f.row.entity_kind !== "anchor" && f.row.entity_kind !== "conversation" && !picked.includes(f))
    ) {
      continue;
    }
    if (
      !isSess &&
      artifactCount >= 2 &&
      fresh.some((f) => (f.row.entity_kind === "anchor" || f.row.entity_kind === "conversation") && !picked.includes(f))
    ) {
      continue;
    }
    picked.push(item);
    if (isSess) sessionCount++;
    else artifactCount++;
  }

  if (!picked.length && !claimMatches.length) {
    saveConvHookState(statePath, convId, alreadyInjected, promptHash);
    return {};
  }

  const ancExtraCols = [
    caps.anchorCols.has("source_coord_kind") ? "a.source_coord_kind" : "NULL AS source_coord_kind",
    caps.anchorCols.has("is_user_correction") ? "a.is_user_correction" : "0 AS is_user_correction",
  ].join(", ");

  const anchorStmt = db.prepare(
    `SELECT a.id, a.conversation_id, a.agent, a.anchor_kind, a.step_index, a.line_number, a.rollout_ordinal,
            a.title, a.summary, ${ancExtraCols}, c.native_id, c.title AS conv_title, c.deep_link_uri
     FROM conversation_anchors a
     JOIN conversations c ON c.id = a.conversation_id
     WHERE a.id = ?`
  );
  const convStmt = db.prepare(
    `SELECT id, native_id, agent, title, preview, deep_link_uri FROM conversations WHERE id = ?`
  );
  const slideStmt = db.prepare(
    `SELECT s.slide_no, s.title, f.name AS file_name, f.abs_path
     FROM ppt_slides s JOIN files f ON f.id = s.file_id
     WHERE s.id = ?`
  );
  const mediaStmt = db.prepare(
    `SELECT m.modality, m.instrument_model, m.magnification, m.inherited_caption, f.name, f.abs_path
     FROM media_assets m JOIN files f ON f.id = m.file_id
     WHERE m.id = ?`
  );

  const footerLine = "Drill-down: call `atlas_timeline`, `atlas_detail`, or `atlas-ctl.mjs` for full context.";
  const bulletSpecs = [];

  // Surface matched active research_claims first (user corrections & decisions)
  for (const cm of claimMatches.slice(0, 1)) {
    const cl = cm.claim;
    const coordTag = cl.source_coord ? ` · ${cl.source_coord}` : "";
    bulletSpecs.push({
      dedupKey: cm.dedupKey,
      prefix: `- [claim · ${cl.claim_kind}${coordTag}] ${truncateText(cl.claim_text, 96)}`,
      snippet: "",
    });
  }

  for (const item of picked) {
    const r = item.row;
    const dedupKey = item.dedupKey;

    if (r.entity_kind === "anchor") {
      const a = anchorStmt.get(r.entity_id);
      if (a) {
        const coord = formatAnchorCoord(a);
        const corrFlag = a.is_user_correction ? " · user-correction" : "";
        const link = formatSessionLink(a.agent, a.native_id, a.deep_link_uri);
        bulletSpecs.push({
          dedupKey,
          prefix: `- [${a.agent} · ${coord}${corrFlag}] ${truncateText(a.title || a.conv_title, 58)} (${link})`,
          snippet: a.summary || r.abstract || "",
        });
        continue;
      }
    } else if (r.entity_kind === "conversation") {
      const c = convStmt.get(r.entity_id);
      if (c) {
        const link = formatSessionLink(c.agent, c.native_id, c.deep_link_uri);
        bulletSpecs.push({
          dedupKey,
          prefix: `- [${c.agent} session] ${truncateText(c.title || r.title, 62)} (${link})`,
          snippet: c.preview || r.abstract || "",
        });
        continue;
      }
    } else if (r.entity_kind === "slide") {
      const sl = slideStmt.get(r.entity_id);
      if (sl) {
        bulletSpecs.push({
          dedupKey,
          prefix: `- [Slide #${sl.slide_no} · ${truncateText(sl.file_name, 40)}] ${truncateText(sl.title || r.title, 52)} (${toSafeFileUri(sl.abs_path)})`,
          snippet: r.abstract || "",
        });
        continue;
      }
    } else if (r.entity_kind === "media") {
      const m = mediaStmt.get(r.entity_id);
      if (m) {
        const tag = [m.modality?.toUpperCase(), m.instrument_model, m.magnification].filter(Boolean).join(" ");
        bulletSpecs.push({
          dedupKey,
          prefix: `- [Media · ${tag || "image"}] ${truncateText(m.name, 46)} (${toSafeFileUri(m.abs_path)})`,
          snippet: m.inherited_caption || r.abstract || "",
        });
        continue;
      }
    }

    const fileUri = r.abs_path ? toSafeFileUri(r.abs_path) : r.rel_path;
    const tag = r.is_canonical ? `${r.entity_kind} · canonical` : r.entity_kind;
    bulletSpecs.push({
      dedupKey,
      prefix: `- [${tag}] ${truncateText(r.title, 62)} (${fileUri})`,
      snippet: r.abstract || "",
    });
  }

  // Reserve exact header + footer budget first (using placeholder 8-char pkt hash length)
  const subHeader = "Matched verified claims, anchors & artifacts (read-only index; auto-injected context):";
  const headerPlaceholder = `[Research Atlas · 任务上下文 · pkt:00000000]`;
  const reserved = headerPlaceholder.length + 1 + subHeader.length + footerLine.length + 2;
  const totalBodyBudget = Math.max(120, MAX_RECALL_CHARS - reserved);
  const perBulletCap = Math.max(90, Math.floor((totalBodyBudget - bulletSpecs.length) / Math.max(1, bulletSpecs.length)));

  const bodyLines = [];
  const actuallyInjectedKeys = [];
  let usedBody = 0;

  for (let i = 0; i < bulletSpecs.length; i++) {
    const spec = bulletSpecs[i];
    const remainingTotal = totalBodyBudget - usedBody - (bodyLines.length > 0 ? 1 : 0);
    if (remainingTotal < 48) break;
    const lineCap = Math.min(remainingTotal, Math.max(perBulletCap, spec.prefix.length + 32));
    let line = spec.prefix;
    if (spec.snippet) {
      const snippetRoom = lineCap - line.length - 3; // " — "
      if (snippetRoom >= 20) {
        line += ` — ${truncateText(spec.snippet, Math.min(92, snippetRoom))}`;
      }
    }
    if (line.length > remainingTotal) {
      if (bodyLines.length > 0 && spec.prefix.length > remainingTotal) {
        break; // Drop overflow bullet cleanly; do NOT mark dropped items as injected
      }
      line = truncateText(line, remainingTotal);
    }
    bodyLines.push(line);
    actuallyInjectedKeys.push(spec.dedupKey);
    usedBody += line.length + (bodyLines.length > 1 ? 1 : 0);
  }

  if (!bodyLines.length) {
    saveConvHookState(statePath, convId, alreadyInjected, promptHash);
    return {};
  }

  // Post-trim dedup: mark ONLY the entries that actually appeared in the emitted packet!
  for (const k of actuallyInjectedKeys) {
    alreadyInjected.add(k);
  }
  saveConvHookState(statePath, convId, alreadyInjected, promptHash);

  const pktHash = makePacketId([promptHash.slice(0, 12), ...actuallyInjectedKeys]);
  const headerLines = [`[Research Atlas · 任务上下文 · pkt:${pktHash}]`, subHeader];
  return makeInjectResponse([...headerLines, ...bodyLines, footerLine].join("\n"));
}

function pingLocalIndexerIfReachable() {
  return new Promise((resolve) => {
    const atlasHome = getAtlasHome();
    const daemonInfoPath = path.join(atlasHome, "daemon.json");
    let timeoutMs = 25;

    if (fs.existsSync(daemonInfoPath)) {
      try {
        const info = JSON.parse(fs.readFileSync(daemonInfoPath, "utf8"));
        if (info && Number.isInteger(info.pid) && !isPidAlive(info.pid)) {
          return resolve();
        }
        timeoutMs = 80;
      } catch {}
    }

    let settled = false;
    let req;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      try {
        req?.destroy();
      } catch {}
      done();
    }, timeoutMs);

    try {
      const payload = Buffer.from(JSON.stringify({ scope: "agents", async_run: true }), "utf8");
      req = http.request(
        {
          host: API_HOST,
          port: API_PORT,
          method: "POST",
          path: "/api/index/trigger",
          headers: {
            "Content-Type": "application/json",
            "Content-Length": payload.length,
          },
        },
        (res) => {
          res.resume();
          res.on("end", done);
          res.on("error", done);
        }
      );
      req.on("error", done);
      req.write(payload);
      req.end();
    } catch {
      done();
    }
  });
}

async function handleStop(input) {
  if (input.terminationReason !== "NO_TOOL_CALL" || Boolean(input.continuationActive)) {
    return {};
  }

  try {
    const atlasHome = getAtlasHome();
    fs.mkdirSync(atlasHome, { recursive: true });
    const dirtyPath = path.join(atlasHome, "dirty.ndjson");
    const record = {
      conversationId: typeof input.conversationId === "string" ? input.conversationId : "",
      transcriptPath: typeof input.transcriptPath === "string" ? input.transcriptPath : "",
      cwd: typeof input.cwd === "string" ? input.cwd : "",
      ts: new Date().toISOString(),
    };
    fs.appendFileSync(dirtyPath, JSON.stringify(record) + "\n", "utf8");
  } catch {
    // Fail open
  }

  await pingLocalIndexerIfReachable();
  return {};
}

function assembleBudgetedMessage(headerLines, bodyLines, footerLine, maxChars) {
  const headerBlock = headerLines.join("\n");
  const reserved = headerBlock.length + footerLine.length + 2;
  const bodyBudget = Math.max(80, maxChars - reserved);
  const kept = [];
  let used = 0;

  for (const rawLine of bodyLines) {
    const sepLen = kept.length > 0 ? 1 : 0;
    const remaining = bodyBudget - used - sepLen;
    if (remaining < 24) break;
    if (rawLine.length <= remaining) {
      kept.push(rawLine);
      used += sepLen + rawLine.length;
    } else {
      const trimmed = truncateText(rawLine, remaining);
      kept.push(trimmed);
      used += sepLen + trimmed.length;
      break;
    }
  }

  return [headerBlock, ...kept, footerLine].filter(Boolean).join("\n");
}

function makeInjectResponse(message) {
  return {
    injectSteps: [
      {
        systemMessage: {
          systemMessage: message,
        },
      },
    ],
  };
}

async function main() {
  const input = await readStdinJson();
  if (!input) return emit({});

  const event = typeof input.hookEventName === "string" ? input.hookEventName : "";
  if (event === "Stop") {
    await handleStop(input);
    return emit({});
  }

  let preloadedConvState = null;
  if (event === "PreInvocation") {
    // Zero-SQLite fast path before importing node:sqlite
    if (input.invocationNum !== 0) return emit({});
    const cleaned = cleanUserPrompt(input.lastUserInput);
    if (cleaned.length < 12) return emit({});
    const convId = String(input.conversationId || input.session_id || "default").trim();
    const statePath = getHookStatePath(input);
    const promptHash = hashPrompt(cleaned);
    preloadedConvState = loadConvHookState(statePath, convId);
    if (preloadedConvState.lastPromptHash && preloadedConvState.lastPromptHash === promptHash) {
      return emit({});
    }
    if (isMetaRolePrompt(cleaned)) {
      saveConvHookState(statePath, convId, preloadedConvState.injected, promptHash);
      return emit({});
    }
    const { uniTerms, triTerms } = extractQueryTerms(cleaned);
    if (!uniTerms.length && !triTerms.length) {
      saveConvHookState(statePath, convId, preloadedConvState.injected, promptHash);
      return emit({});
    }
    const candidates = collectCandidatePaths(input);
    if (!isInConfiguredWorkspace(candidates) && !hasDomainSignal(cleaned)) {
      saveConvHookState(statePath, convId, preloadedConvState.injected, promptHash);
      return emit({});
    }
  }

  if (event !== "SessionStart" && event !== "PreInvocation") {
    return emit({});
  }

  let db = null;
  try {
    db = await openReadOnlyDb();
    if (!db) return emit({});
    const result =
      event === "SessionStart"
        ? handleSessionStart(db, input)
        : handlePreInvocation(db, input, preloadedConvState);
    return emit(result || {});
  } catch {
    return emit({});
  } finally {
    try {
      db?.close();
    } catch {}
  }
}

main().catch(() => {
  try {
    emit({});
  } catch {}
});
