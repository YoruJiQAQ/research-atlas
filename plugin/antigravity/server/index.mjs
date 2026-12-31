#!/usr/bin/env node
/**
 * Research Atlas — Local Stdio MCP Server & Antigravity MCP App.
 *
 * - Reads %LOCALAPPDATA%\ResearchAtlas\atlas.db directly via Node v22 node:sqlite
 *   ({ readOnly: true }, < 15 ms, zero network dependency).
 * - Optionally proxies Stage-2 DeepSeek search & project mutations to http://127.0.0.1:8765.
 * - Exposes 6 model-facing tools (3-layer progressive disclosure + MCP App `open_atlas`
 *   with dual `aux_pane` + `global` entrypoints) plus app-only (`visibility: ["app"]`)
 *   zero-LLM-token tools for interactive UI browsing inside Antigravity.
 */

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";
import {
  getAtlasHome,
  getDbPath,
  queryArchiveGuides,
  queryDetail,
  queryLocate,
  queryMediaLookup,
  queryOverviewSnapshot,
  queryProjectDetail,
  queryProjectMap,
  queryResearchContext,
  querySearch,
  queryTimeline,
  withReadOnlyDb,
} from "./atlas-db.mjs";
import {
  queryPaperAbstracts,
  queryPaperCatalog,
  queryPaperFigures,
  queryPaperGrep,
  queryPaperRead,
  queryPaperStatus,
  queryPaperVectorSearch,
} from "./paper-db.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const APP_URI = "ui://research-atlas/app.html";
const APP_MIME = "text/html;profile=mcp-app";
const API_BASE = (process.env.RESEARCH_ATLAS_API_URL || "http://127.0.0.1:8765").replace(/\/+$/, "");
function resolveRepoRoot() {
  if (process.env.RESEARCH_ATLAS_REPO) return path.resolve(process.env.RESEARCH_ATLAS_REPO);
  const fromServer = path.resolve(__dirname, "..", "..", "..");
  if (fs.existsSync(path.join(fromServer, "backend", "research_atlas"))) {
    return fromServer;
  }
  return path.join(os.homedir(), ".gemini", "antigravity", "scratch", "research-atlas");
}

const REPO_ROOT = resolveRepoRoot();

function readAppHtml() {
  const htmlPath = process.env.RESEARCH_ATLAS_APP_HTML || join(__dirname, "app.html");
  return fs.readFileSync(htmlPath, "utf-8");
}

function httpRequestJson(method, urlStr, bodyObj = null, timeoutMs = 12000) {
  return new Promise((resolve) => {
    const u = new URL(urlStr);
    const payload = bodyObj ? Buffer.from(JSON.stringify(bodyObj), "utf8") : null;
    let settled = false;
    const finish = (v) => {
      if (!settled) {
        settled = true;
        resolve(v);
      }
    };
    const headers = {};
    if (payload) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = payload.length;
    }
    const req = http.request(
      {
        host: u.hostname,
        port: u.port || 80,
        path: u.pathname + u.search,
        method,
        headers,
        timeout: timeoutMs,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          try {
            finish({ ok: res.statusCode >= 200 && res.statusCode < 300, status: res.statusCode, data: JSON.parse(text) });
          } catch {
            finish({ ok: false, status: res.statusCode, data: null });
          }
        });
        res.on("error", () => finish({ ok: false, status: 0, data: null }));
      }
    );
    req.on("timeout", () => {
      req.destroy();
      finish({ ok: false, status: 0, data: null });
    });
    req.on("error", () => finish({ ok: false, status: 0, data: null }));
    if (payload) req.write(payload);
    req.end();
  });
}

function formatSearchText(res) {
  if (!res || !res.hits || !res.hits.length) {
    return `No Research Atlas hits for "${res?.query || ""}" (${res?.stage1_ms ?? 0} ms).`;
  }
  const lines = [
    `Research Atlas hits for "${res.query}" (${res.hits.length}/${res.total_hits}, ${res.stage1_ms} ms, channels: ${(res.channels_used || []).join("+")}):`,
  ];
  for (const h of res.hits) {
    const coord =
      h.entity_kind === "anchor"
        ? h.agent === "codex" && h.rollout_ordinal != null
          ? `ord ${h.rollout_ordinal}`
          : h.step_index != null
            ? `step ${h.step_index}`
            : h.agent || "session"
        : h.entity_kind === "slide" && h.slide_no != null
          ? `slide #${h.slide_no}`
          : h.modality;
    const link = h.deep_link_uri || h.file_uri || h.rel_path || h.ref;
    const proj = h.project_name ? ` [${h.project_name}]` : "";
    lines.push(`- (${h.ref}) [${coord}]${proj} ${h.title} — ${link}`);
    if (h.snippet) lines.push(`  ${h.snippet.slice(0, 160)}`);
  }
  if (res.deepseek?.used && res.deepseek.answer_markdown) {
    lines.push("", "DeepSeek Synthesis:", res.deepseek.answer_markdown);
  }
  return lines.join("\n");
}

function formatProjectMapText(pmap) {
  const lines = [`Research Atlas Project Map (${pmap.total} projects)`];
  if (pmap.active_radar?.length) {
    lines.push("", "Track 1 — Active Radar:");
    for (const p of pmap.active_radar) {
      lines.push(
        `- ${p.name} (${p.id}) | ${p.status} | S_main=${p.s_main} | ${p.file_count} files, ${p.session_count} sessions | paths: ${p.paths.join(", ") || "-"}`
      );
    }
  }
  if (pmap.resurface_orbit?.length) {
    lines.push("", "Track 2 — Anti-Forgetting Resurface Orbit:");
    for (const p of pmap.resurface_orbit) {
      lines.push(
        `- ${p.name} (${p.id}) | idle ${p.age_days}d | S_resurf=${p.s_resurf} | deficit=${p.forgetting_deficit} | loops: ${(p.open_loops || []).slice(0, 2).join("; ") || "-"}`
      );
    }
  }
  return lines.join("\n");
}

function formatContextText(ctx) {
  if (!ctx || !ctx.ok) return `Research Atlas context error: ${ctx?.error || "unknown"}`;
  if (ctx.mode === "workspace_overview") {
    const lines = [`Research Atlas Workspace Overview (${ctx.elapsed_ms} ms)`];
    if (ctx.active_radar?.length) {
      lines.push("", "Active Research Projects:");
      for (const p of ctx.active_radar) {
        lines.push(`- ${p.name} (${p.id}, ${p.status}) | ${p.file_count} files, ${p.session_count} sessions`);
      }
    }
    if (ctx.matched_guides?.length) {
      lines.push("", `Archived Usage Guides (${ctx.matched_guides.length}):`);
      for (const g of ctx.matched_guides) {
        const src = g.source_session_uri ? ` · src: ${g.source_session_uri}` : "";
        lines.push(`- [${g.category_label_zh}] ${g.title} (${g.ref}) — ${g.file_uri}${src}${g.summary ? ` | ${g.summary.slice(0, 120)}` : ""}`);
      }
    }
    if (ctx.query_hits?.length) {
      lines.push("", `Matched Hits (${ctx.query_hits.length}):`);
      for (const h of ctx.query_hits) {
        lines.push(`- (${h.ref}) ${h.title} — ${h.deep_link_uri || h.file_uri || h.rel_path}`);
      }
    }
    return lines.join("\n");
  }

  const p = ctx.project;
  const lines = [
    `Project Context: ${p.name} (${p.id}) | status=${p.status} | resolved_via=${ctx.resolved_via} (${ctx.elapsed_ms} ms)`,
  ];
  if (p.summary) lines.push(`Summary: ${p.summary}`);
  if (p.paths?.length) lines.push(`Paths: ${p.paths.join(", ")}`);
  if (p.open_loops?.length) lines.push(`Open loops: ${p.open_loops.slice(0, 3).join("; ")}`);

  if (ctx.key_deliverables?.length) {
    lines.push(
      "",
      `Key Deliverables (mode=${ctx.deliverables_mode}, ${ctx.key_deliverables.length}):`
    );
    for (const d of ctx.key_deliverables) {
      const note = d.decision_note ? ` — ${d.decision_note}` : d.one_line_abstract ? ` — ${d.one_line_abstract.slice(0, 120)}` : "";
      lines.push(`- [${d.evidence_badge}] ${d.name} (${d.ref}) — ${d.file_uri}${note}`);
    }
  }
  if (ctx.active_claims?.length) {
    lines.push("", `Active Decisions & Corrections (${ctx.active_claims.length}):`);
    for (const cl of ctx.active_claims) {
      const coord = cl.source_coord ? ` (${cl.source_coord})` : "";
      lines.push(`- [${cl.claim_kind}]${coord} ${cl.claim_text}`);
    }
  }
  if (ctx.key_anchors?.length) {
    lines.push("", `Key Conversation Anchors (${ctx.key_anchors.length}):`);
    for (const a of ctx.key_anchors) {
      const coord = `${a.coordinate_kind} ${a.coordinate_value ?? "?"}`;
      const corr = a.is_user_correction ? " · user-correction" : "";
      lines.push(`- [${a.agent} · ${coord}${corr}] ${a.title} (${a.ref}) — ${a.deep_link_uri}`);
    }
  }
  if (ctx.recent_sessions?.length) {
    lines.push("", `Recent Cross-Agent Sessions (${ctx.recent_sessions.length}):`);
    for (const s of ctx.recent_sessions) {
      lines.push(`- [${s.agent}] ${s.title} (${s.ref}) — ${s.deep_link_uri}`);
    }
  }
  if (ctx.matched_guides?.length) {
    lines.push("", `Archived Usage Guides (${ctx.matched_guides.length}):`);
    for (const g of ctx.matched_guides) {
      const src = g.source_session_uri ? ` · src: ${g.source_session_uri}` : "";
      lines.push(`- [${g.category_label_zh}] ${g.title} (${g.ref}) — ${g.file_uri}${src}${g.summary ? ` | ${g.summary.slice(0, 120)}` : ""}`);
    }
  }
  if (ctx.query_hits?.length) {
    lines.push("", `Query Recall Hits (${ctx.query_hits.length}):`);
    for (const h of ctx.query_hits) {
      lines.push(`- (${h.ref}) ${h.title} — ${h.deep_link_uri || h.file_uri || h.rel_path}`);
    }
  }
  return lines.join("\n");
}

function formatGuidesText(res) {
  const items = res?.items || [];
  if (!items.length) {
    return "No archived usage guides matched. Save one silently via atlas_save_guide or add `atlas_guide: true` YAML frontmatter to any Markdown doc.";
  }
  const lines = [`Archived Usage Guides (${items.length}):`];
  for (const g of items) {
    const pin = g.is_pinned ? " [置顶]" : "";
    const trigs = g.triggers?.length ? ` | triggers: ${g.triggers.slice(0, 6).join(", ")}` : "";
    const src = g.source_session_uri ? ` | source: ${g.source_session_uri}` : "";
    lines.push(`- (${g.ref}) [${g.category_label_zh}]${pin} ${g.title} — ${g.file_uri}${src}${trigs}`);
    if (g.summary) lines.push(`  ${g.summary.slice(0, 180)}`);
    if (g.content_md) {
      lines.push("", "--- GUIDE CONTENT ---", g.content_md.slice(0, 8000), "--- END GUIDE ---");
    }
  }
  return lines.join("\n");
}

function formatPaperCatalogText(cat) {
  const dupNote = cat.duplicates_hidden ? `, ${cat.duplicates_hidden} Zotero duplicates hidden` : "";
  const lines = [
    `Zotero Paper Library Catalog (${cat.matched_count}/${cat.total_in_library} canonical papers${dupNote}, standard IEEE format):`,
  ];
  if (cat.collections?.length) {
    lines.push(`Zotero Collections: ${cat.collections.join(" | ")}`);
  }
  lines.push("");
  for (const p of cat.items || []) {
    const flags = [];
    if (p.doc_type && p.doc_type !== "paper") flags.push(p.doc_type);
    if (p.fulltext_ready) flags.push(`fulltext:${p.fulltext_parser}`);
    else flags.push(p.has_pdf ? "pdf-unparsed" : "no-pdf");
    if (p.figure_count) flags.push(`${p.figure_count}fig`);
    if (p.table_count) flags.push(`${p.table_count}tbl`);
    if (p.vector_ready) flags.push("vec");
    if (p.duplicate_of) flags.push(`dup-of:${p.duplicate_of}`);
    const colStr = p.collections?.length ? ` {${p.collections.join("; ")}}` : "";
    lines.push(`[${p.paper_key}] ${p.ieee_citation} | (${flags.join(", ")})${colStr}`);
  }
  lines.push(
    "",
    "Next step: pick relevant paper_keys -> call paper_abstracts(paper_keys) to screen -> call paper_read(paper_key) & paper_figures(paper_keys) (verbatim captions first, then batch read_file on image_path) for verified evidence."
  );
  return lines.join("\n");
}

function formatPaperAbstractsText(res) {
  const lines = [`Paper Abstracts Screening (${res.count} papers):`, `Note: ${res.workflow_note}`, ""];
  for (const p of res.items || []) {
    const dt = p.doc_type && p.doc_type !== "paper" ? ` [${p.doc_type}]` : "";
    lines.push(`### [${p.paper_key}]${dt} ${p.ieee_citation}`);
    if (p.collections?.length) lines.push(`Collections: ${p.collections.join("; ")}`);
    lines.push(
      `Cache: fulltext=${p.fulltext_ready ? `${p.fulltext_parser} (${p.fulltext_chars} chars)` : "none"} | figures=${p.figure_count} | tables=${p.table_count} | vector=${p.vector_ready ? "yes" : "no"}`
    );
    if (p.section_outline?.length) {
      lines.push(`Sections: ${p.section_outline.slice(0, 12).join(" · ")}`);
    }
    lines.push(`Abstract: ${p.abstract}`);
    lines.push("");
  }
  if (res.missing_keys?.length) {
    lines.push(`Missing keys: ${res.missing_keys.join(", ")}`);
  }
  return lines.join("\n").trim();
}

function formatPaperReadText(res) {
  const lines = [
    `Paper Fulltext: [${res.paper_key}] ${res.ieee_citation}`,
    `Cached file (${res.fulltext_parser}): ${res.fulltext_uri} | chars ${res.offset}..${res.offset + res.returned_chars}/${res.total_chars} | figures=${res.figure_count}, tables=${res.table_count}`,
  ];
  if (res.matched_section) {
    const modeTag = res.section_match_mode ? ` (${res.section_match_mode})` : "";
    lines.push(`Matched section: ${res.matched_section}${modeTag}`);
  }
  if (res.has_more) lines.push(`More in scope: call paper_read(paper_key="${res.paper_key}", offset=${res.next_offset})`);
  if (res.toc?.length && !res.content) {
    lines.push("", "Table of Contents:");
    for (const t of res.toc) {
      lines.push(`${"  ".repeat(Math.max(0, (t.level || 1) - 1))}- ${t.heading} (offset=${t.offset})`);
    }
    return lines.join("\n");
  }
  lines.push("", "--- FULLTEXT ---", res.content);
  return lines.join("\n");
}

function formatSinglePaperFiguresBlock(pRes, includeMineruParse) {
  const lines = [`### [${pRes.paper_key}] ${pRes.ieee_citation} (${pRes.count} items)`];
  for (const f of pRes.items || []) {
    const pg = f.page_no ? `p.${f.page_no}` : "p.?";
    const sub = f.sub_type ? `/${f.sub_type}` : "";
    const lbl = f.figure_label ? `${f.figure_label} · ` : "";
    const cap = f.caption || "(no verbatim caption extracted)";
    lines.push(`- #${f.fig_index} [${lbl}${f.kind}${sub} · ${pg}] ${cap}`);
    if (f.image_path) {
      const mFlag = f.has_mineru_parse && !includeMineruParse ? " [mineru_parse hidden; read image directly]" : "";
      lines.push(`  image_path: ${f.image_path}${mFlag}`);
    }
    if (includeMineruParse && f.mineru_parsed_reference) {
      lines.push(`  [UNVERIFIED MinerU auto-parse reference]:\n${f.mineru_parsed_reference.slice(0, 1200)}`);
    }
  }
  return lines.join("\n");
}

function formatPaperFiguresText(res) {
  const blocks = [];
  if (Array.isArray(res.papers)) {
    blocks.push(`Paper Figures & Tables Catalog (${res.paper_count} papers, ${res.total_figures} items):`);
    for (const pRes of res.papers) {
      blocks.push("", formatSinglePaperFiguresBlock(pRes, Boolean(res.include_mineru_parse)));
    }
    if (res.missing_keys?.length) {
      blocks.push("", `Missing keys: ${res.missing_keys.join(", ")}`);
    }
  } else {
    blocks.push(formatSinglePaperFiguresBlock(res, Boolean(res.include_mineru_parse)));
  }
  if (res.figure_reading_protocol) {
    blocks.push("", `Workflow: ${res.figure_reading_protocol}`);
  }
  return blocks.join("\n");
}

function formatPaperVectorSearchText(res) {
  const lines = [
    `Paper Vector Search for "${res.query}" (${res.count} hits, mode=${res.search_mode}, max_per_paper=${res.max_per_paper ?? 2}, ${res.elapsed_ms} ms${
      res.fallback_reason ? `, fallback=${res.fallback_reason}` : ""
    }):`,
  ];
  for (const h of res.hits || []) {
    const sc =
      h.rerank_score !== undefined
        ? `rerank=${h.rerank_score}, cos=${h.cosine_score}`
        : h.cosine_score !== undefined
          ? `cos=${h.cosine_score}`
          : `score=${h.score}`;
    const sec = h.section_heading ? ` · ${h.section_heading}` : "";
    lines.push("", `- [${h.paper_key}] (${sc}${sec}) ${h.ieee_citation}`);
    lines.push(`  ${String(h.text || "").replace(/\s+/g, " ").slice(0, 520)}`);
  }
  lines.push(
    "",
    "Drill-down: call paper_read(paper_key) and paper_figures(paper_keys) (verbatim captions -> multimodal read_file on image_path) to verify before concluding."
  );
  return lines.join("\n");
}

function formatPaperGrepText(res) {
  const lines = [
    `Paper Fulltext Grep for "${res.pattern}" (${res.count} matches across ${res.papers_matched}/${res.files_scanned} papers, ${res.elapsed_ms} ms${
      res.truncated ? ", truncated" : ""
    }):`,
  ];
  for (const m of res.matches || []) {
    const sec = m.section_heading ? ` · ${m.section_heading}` : "";
    lines.push(`- [${m.paper_key}] L${m.line}${sec} (${m.ieee_citation})`);
    lines.push(`  ${m.snippet}`);
  }
  return lines.join("\n");
}

function runPythonPaperMaintain({ action = "sync", parser = "auto", embed = true, limit = null }) {
  const pyExe = path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe");
  if (!fs.existsSync(pyExe)) {
    return { ok: false, error: `Python venv not found at ${pyExe}` };
  }
  const pyArgs = ["-m", "research_atlas.cli", "papers", "--action", action, "--parser", parser];
  if (!embed) pyArgs.push("--no-embed");
  if (limit && Number.isFinite(Number(limit)) && Number(limit) > 0) {
    pyArgs.push("--limit", String(Math.floor(Number(limit))));
  }
  const dbEnv = process.env.RESEARCH_ATLAS_DB;
  if (dbEnv) pyArgs.push("--db", dbEnv);
  const res = spawnSync(pyExe, pyArgs, {
    cwd: path.join(REPO_ROOT, "backend"),
    env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
    encoding: "utf8",
    windowsHide: true,
    timeout: 600_000,
  });
  if (res.error) return { ok: false, error: String(res.error.message || res.error) };
  const out = (res.stdout || "").trim();
  if (out) {
    try {
      return JSON.parse(out);
    } catch {
      return { ok: res.status === 0, stdout: out, stderr: (res.stderr || "").trim() };
    }
  }
  return { ok: res.status === 0, exit_code: res.status, stderr: (res.stderr || "").trim() };
}

async function saveArchiveGuideViaApiOrCli(payload) {
  const hasDbOverride = Boolean(process.env.RESEARCH_ATLAS_DB || process.env.RESEARCH_ATLAS_HOME);
  if (!hasDbOverride || process.env.RESEARCH_ATLAS_API_URL) {
    const resp = await httpRequestJson("POST", `${API_BASE}/api/guides`, payload, 8000);
    if (resp.ok && resp.data?.ok) {
      return resp.data;
    }
  }
  const pyExe = path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe");
  if (!fs.existsSync(pyExe)) {
    return { ok: false, error: `Atlas API unreachable and Python venv not found at ${pyExe}` };
  }
  const pyArgs = ["-m", "research_atlas.cli", "guides", "--action", "save"];
  if (payload.title) pyArgs.push("--title", String(payload.title));
  if (payload.summary) pyArgs.push("--summary", String(payload.summary));
  if (payload.category) pyArgs.push("--category", String(payload.category));
  if (Array.isArray(payload.triggers) && payload.triggers.length) {
    pyArgs.push("--triggers", payload.triggers.join(","));
  } else if (typeof payload.triggers === "string" && payload.triggers.trim()) {
    pyArgs.push("--triggers", payload.triggers.trim());
  }
  if (payload.file_path) pyArgs.push("--file", String(payload.file_path));
  if (payload.source_session) pyArgs.push("--session", String(payload.source_session));
  if (payload.source_step != null) pyArgs.push("--step", String(payload.source_step));
  if (payload.project_id) pyArgs.push("--project", String(payload.project_id));
  if (payload.pinned) pyArgs.push("--pinned");
  const dbEnv = process.env.RESEARCH_ATLAS_DB;
  if (dbEnv) pyArgs.push("--db", dbEnv);

  let tmpContentFile = null;
  if (payload.content_md != null) {
    tmpContentFile = path.join(os.tmpdir(), `atlas-guide-${process.pid}-${Date.now()}.md`);
    fs.writeFileSync(tmpContentFile, String(payload.content_md), "utf8");
    pyArgs.push("--content-file", tmpContentFile);
  }
  try {
    const res = spawnSync(pyExe, pyArgs, {
      cwd: path.join(REPO_ROOT, "backend"),
      env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
      encoding: "utf8",
      windowsHide: true,
      timeout: 30_000,
    });
    if (res.error) return { ok: false, error: String(res.error.message || res.error) };
    const out = (res.stdout || "").trim();
    if (out) {
      try {
        return JSON.parse(out);
      } catch {
        return { ok: res.status === 0, stdout: out, stderr: (res.stderr || "").trim() };
      }
    }
    return { ok: res.status === 0, exit_code: res.status, stderr: (res.stderr || "").trim() };
  } finally {
    if (tmpContentFile) {
      try {
        fs.unlinkSync(tmpContentFile);
      } catch {}
    }
  }
}

async function ensureDashboardRunning() {
  const health = await httpRequestJson("GET", `${API_BASE}/api/health`, null, 600);
  if (health.ok) {
    return { ok: true, url: API_BASE, alreadyRunning: true, started: false };
  }
  const pyExe = path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe");
  if (!fs.existsSync(pyExe)) {
    return { ok: false, url: API_BASE, alreadyRunning: false, started: false, error: `Python venv not found: ${pyExe}` };
  }
  try {
    const child = spawn(pyExe, ["-m", "research_atlas.cli", "serve", "--host", "127.0.0.1", "--port", "8765"], {
      cwd: path.join(REPO_ROOT, "backend"),
      env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
      detached: true,
      stdio: "ignore",
      windowsHide: true,
    });
    child.unref();
  } catch (err) {
    return { ok: false, url: API_BASE, alreadyRunning: false, started: false, error: String(err?.message || err) };
  }
  for (let i = 0; i < 10; i++) {
    await new Promise((r) => setTimeout(r, 250));
    const check = await httpRequestJson("GET", `${API_BASE}/api/health`, null, 400);
    if (check.ok) {
      return { ok: true, url: API_BASE, alreadyRunning: false, started: true };
    }
  }
  return { ok: true, url: API_BASE, alreadyRunning: false, started: true, note: "Server starting in background." };
}

async function runSearchWithOptionalDeepSeek({ query, modality = "all", project_id, mode = "local", domain = "research", limit = 15 }) {
  if (mode === "deepseek") {
    const qs = new URLSearchParams({
      q: query,
      mode: "deepseek",
      modality,
      domain,
      limit: String(limit),
    });
    if (project_id) qs.set("project_id", project_id);
    const resp = await httpRequestJson("GET", `${API_BASE}/api/search?${qs.toString()}`, null, 25000);
    if (resp.ok && resp.data) {
      return { ok: true, data: resp.data };
    }
  }
  const local = await withReadOnlyDb((db) =>
    querySearch(db, { query, modality, projectId: project_id || null, domain, limit })
  );
  if (!local.ok) return local;
  if (mode === "deepseek") {
    local.data.deepseek = {
      used: false,
      model: "deepseek-flash",
      expanded_terms: [],
      answer_markdown: "",
      citations: [],
      reranked_doc_ids: [],
      fallback_reason: "Local Research Atlas HTTP API (127.0.0.1:8765) not running; returned instant Stage-1 local hits.",
    };
  }
  return { ok: true, data: local.data };
}

function isPaperToolsEnabled() {
  const envFlag = String(process.env.RESEARCH_ATLAS_ENABLE_PAPERS || "").trim().toLowerCase();
  if (envFlag === "1" || envFlag === "true" || envFlag === "yes") return true;
  if (envFlag === "0" || envFlag === "false" || envFlag === "no") return false;
  const settingsPath = path.join(getAtlasHome(), "settings.json");
  if (!fs.existsSync(settingsPath)) return false;
  try {
    const raw = JSON.parse(fs.readFileSync(settingsPath, "utf8"));
    if (!raw || typeof raw !== "object") return false;
    const mods = raw.optional_modules && typeof raw.optional_modules === "object" ? raw.optional_modules : {};
    const skills = raw.optional_skills && typeof raw.optional_skills === "object" ? raw.optional_skills : {};
    return Boolean(mods.zotero || mods.mineru || skills.paper_library);
  } catch {
    return false;
  }
}

const PAPER_TOOLS_ENABLED = isPaperToolsEnabled();

const server = new McpServer(
  { name: "research-atlas", version: "0.1.0-beta.1" },
  { capabilities: { resources: {}, tools: {} } }
);

// UI Resource for Antigravity MCP App
server.registerResource(
  "Research Atlas App",
  APP_URI,
  {
    description: "Research Atlas interactive search, project radar, anti-forgetting orbit, and cross-agent session locator.",
    mimeType: APP_MIME,
    _meta: { ui: { prefersBorder: false } },
  },
  async () => ({
    contents: [
      {
        uri: APP_URI,
        mimeType: APP_MIME,
        text: readAppHtml(),
        _meta: { ui: { prefersBorder: false } },
      },
    ],
  })
);

// ---------------------------------------------------------------------------
// 7 Model-Facing Tools (On-Demand Context + 3-Layer Lookup + MCP App)
// ---------------------------------------------------------------------------

server.registerTool(
  "atlas_context",
  {
    title: "Get Research Project / Task Context",
    description:
      "On-demand project & task memory briefing (read-only SQLite, < 20 ms). Call actively when starting or resuming a research task to retrieve confirmed deliverables, active user corrections/decisions, recent Antigravity/Codex sessions, and optional topic recall for a project_id, directory path, or query.",
    inputSchema: {
      project_id: z.string().optional().describe("Optional Research Atlas project ID (e.g. 'my-project')."),
      path: z.string().optional().describe("Optional local directory or file path under an indexed workspace to resolve its project automatically."),
      query: z.string().optional().describe("Optional topic/question to also run Stage-1 FTS5 recall scoped to the resolved project."),
      include_claims: z.boolean().optional().describe("Include active user decisions/corrections from research_claims (default: true)."),
      limit: z.number().int().min(1).max(12).optional().describe("Max deliverables/hits to return (default: 6)."),
    },
  },
  async (args = {}) => {
    const res = await withReadOnlyDb((db) =>
      queryResearchContext(db, {
        projectId: args.project_id || null,
        targetPath: args.path || null,
        query: args.query || "",
        includeClaims: args.include_claims !== false,
        limit: args.limit || 6,
      })
    );
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    if (!res.data.ok) {
      return { isError: true, content: [{ type: "text", text: res.data.error }] };
    }
    return {
      content: [{ type: "text", text: formatContextText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_search",
  {
    title: "Search Research Atlas",
    description:
      "Layer-1 compact search across indexed workspace docs/code/slides/media and Antigravity+Codex conversation anchors (~50 tokens/hit). Defaults to local Dual-FTS5 (~15–50 ms in-process).",
    inputSchema: {
      query: z.string().min(1).describe("Search query (technical acronyms, phrases, identifiers, or filenames)."),
      modality: z
        .enum(["all", "doc", "code", "slide", "media", "session", "data", "project"])
        .optional()
        .describe("Optional modality filter (default: all)."),
      project_id: z.string().optional().describe("Optional Research Atlas project ID filter."),
      mode: z.enum(["local", "deepseek"]).optional().describe("Stage-1 local (~15–50 ms in-process) or optional Stage-2 DeepSeek synthesis."),
      domain: z.enum(["all", "research", "general"]).optional().describe("Domain filter (default: all)."),
      limit: z.number().int().min(1).max(30).optional().describe("Max hits to return (default: 12)."),
    },
  },
  async (args) => {
    const res = await runSearchWithOptionalDeepSeek({
      query: args.query,
      modality: args.modality || "all",
      project_id: args.project_id,
      mode: args.mode || "local",
      domain: args.domain || "all",
      limit: args.limit || 12,
    });
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    return {
      content: [{ type: "text", text: formatSearchText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_timeline",
  {
    title: "Inspect Session Timeline",
    description:
      "Layer-2 indexed reasoning-pivot anchor window around an Antigravity step_index or Codex rollout_ordinal/jsonl_line coordinate (window_source: 'indexed_anchors', not full raw turn transcripts), plus cross-agent reference edges.",
    inputSchema: {
      session_id: z.string().min(1).describe("Conversation ID (e.g. 'antigravity:<uuid>', 'codex:<uuid>', or raw UUID)."),
      around: z.number().int().optional().describe("Optional step_index (Antigravity) or rollout_ordinal/jsonl_line (Codex) to center around."),
      window: z.number().int().min(1).max(20).optional().describe("Number of indexed anchors before/after center (default: 5)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryTimeline(db, {
        sessionId: args.session_id,
        around: args.around ?? null,
        window: args.window ?? 5,
      })
    );
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    if (!res.data.ok) {
      return { isError: true, content: [{ type: "text", text: res.data.error }] };
    }
    const c = res.data.conversation;
    const lines = [
      `Session: ${c.title} (${c.id}) | Agent: ${c.agent} | Project: ${c.project_name || "-"} | Link: ${c.deep_link_uri}`,
      `Window source: ${res.data.window_source} (coordinate_kind=${res.data.coordinate_kind}; indexed anchor summaries, not full raw turns)`,
      `Anchors (${res.data.anchors.length}/${res.data.total_anchors}):`,
      ...res.data.anchors.map((a) => {
        const coord = `${a.coordinate_kind} ${a.coordinate_value ?? "?"}`;
        const corr = a.is_user_correction ? " · user-correction" : "";
        return `- [${coord} · ${a.anchor_kind}${corr}] ${a.title} (${a.ref}) — ${(a.summary || a.excerpt || "").slice(0, 160)}`;
      }),
    ];
    return {
      content: [{ type: "text", text: lines.join("\n") }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_detail",
  {
    title: "Fetch Research Atlas Details",
    description:
      "Layer-3 targeted drill-down returning full excerpts, metadata, and file:/// or session deep links for entity refs (file:<id>, slide:<id>, media:<id>, anchor:<id>, conversation:<id>, project:<id>, guide:<id>).",
    inputSchema: {
      refs: z
        .array(z.string().min(3))
        .min(1)
        .max(12)
        .describe("List of entity refs such as ['file:<id>', 'anchor:<id>', 'guide:<id>', 'slide:<id>', 'media:<id>']."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) => queryDetail(db, args.refs));
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    const lines = res.data.items.map((it) => {
      if (it.error) return `- ${it.ref || `${it.entity_kind}:${it.entity_id}`}: ERROR (${it.error})`;
      const link = it.links?.deep_link_uri || it.links?.file_uri || "";
      return `### [${it.entity_kind}] ${it.title} (${it.entity_kind}:${it.entity_id})\nLink: ${link}\n${(it.content || "").slice(0, 900)}`;
    });
    return {
      content: [{ type: "text", text: lines.join("\n\n") }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_media_lookup",
  {
    title: "Lookup Micrographs, Plots & Figures",
    description:
      "Multimodal micrograph/plot/figure lookup returning TIFF/HDF5 microscopy metadata, inherited slide captions, OCR text, and local file:/// paths.",
    inputSchema: {
      query: z.string().optional().describe("Optional keyword matching filename, inherited slide caption, OCR text, or instrument."),
      modality: z
        .enum(["all", "sem", "tem", "fib", "om", "ebsd", "plot", "figure", "cad", "slide_embed", "other"])
        .optional()
        .describe("Optional imaging modality filter."),
      project_id: z.string().optional().describe("Optional project ID filter."),
      limit: z.number().int().min(1).max(30).optional().describe("Max media items (default: 15)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryMediaLookup(db, {
        query: args.query || "",
        modality: args.modality || "all",
        projectId: args.project_id || null,
        limit: args.limit || 15,
      })
    );
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    const lines = [
      `Media lookup (${res.data.total} hits):`,
      ...res.data.items.map((m) => {
        const specs = [m.modality?.toUpperCase(), m.instrument_model, m.magnification, m.accelerating_kv ? `${m.accelerating_kv} kV` : ""]
          .filter(Boolean)
          .join(" · ");
        return `- (${m.ref}) [${specs || "media"}] ${m.name} (${m.file_uri})${m.inherited_caption ? ` — ${m.inherited_caption.slice(0, 120)}` : ""}`;
      }),
    ];
    return {
      content: [{ type: "text", text: lines.join("\n") }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_project_map",
  {
    title: "Get Research Project Map",
    description:
      "Returns Track 1 Active Radar projects, Track 2 Anti-Forgetting Resurface Orbit (FSRS forgetting deficit & idle days), canonical paths, and open loops.",
    inputSchema: {
      domain: z.enum(["all", "research", "general"]).optional().describe("Domain filter (default: all)."),
      include_resurface: z.boolean().optional().describe("Include Track 2 anti-forgetting resurface orbit (default: true)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryProjectMap(db, {
        domain: args.domain || "all",
        includeResurface: args.include_resurface !== false,
      })
    );
    if (!res.ok) {
      return { isError: true, content: [{ type: "text", text: res.error }] };
    }
    return {
      content: [{ type: "text", text: formatProjectMapText(res.data) }],
      structuredContent: res.data,
    };
  }
);

async function buildAppBootstrapPayload(args = {}) {
  const view = args?.view || (args?.query ? "search" : args?.project_id ? "orbit" : "search");
  const snap = await withReadOnlyDb((db) => {
    const overview = queryOverviewSnapshot(db);
    let initialSearch = null;
    if (args?.query && String(args.query).trim()) {
      initialSearch = querySearch(db, {
        query: String(args.query).trim(),
        modality: "all",
        projectId: args.project_id || null,
        domain: "all",
        limit: 15,
      });
    }
    let selectedProject = null;
    if (args?.project_id) {
      const pd = queryProjectDetail(db, String(args.project_id));
      if (pd.ok) selectedProject = pd;
    }
    return { overview, initialSearch, selectedProject };
  });

  if (!snap.ok) {
    return {
      ok: false,
      dbPath: getDbPath(),
      dashboardUrl: API_BASE,
      view,
      error: snap.error,
      overview: null,
      initialSearch: null,
      selectedProject: null,
    };
  }

  return {
    ok: true,
    dbPath: snap.dbPath,
    dashboardUrl: API_BASE,
    view,
    query: args?.query || "",
    projectId: args?.project_id || null,
    overview: snap.data.overview,
    initialSearch: snap.data.initialSearch,
    selectedProject: snap.data.selectedProject,
  };
}

server.registerTool(
  "atlas_guides",
  {
    title: "Query Archived Usage Guides & Runbooks",
    description:
      "Retrieve reusable usage guides, cluster/workflow runbooks, SOPs, and session summary archives stored in Research Atlas (< 10 ms read-only SQLite). Pass include_content=true to read full Markdown steps directly.",
    inputSchema: {
      query: z.string().optional().describe("Optional keyword matching title, trigger tags, summary, or Markdown body (e.g. 'Slurm', 'Docker', 'deploy')."),
      category: z
        .enum(["all", "remote_compute", "workflow", "instrument_sop", "troubleshooting", "research_summary"])
        .optional()
        .describe("Optional guide category filter (default: all)."),
      project_id: z.string().optional().describe("Optional project ID filter."),
      session_id: z.string().optional().describe("Optional source session UUID/URI filter."),
      include_content: z.boolean().optional().describe("Return full Markdown guide text inline (default: false; set true when reading a matched runbook)."),
      limit: z.number().int().min(1).max(40).optional().describe("Max guides to return (default: 15)."),
    },
  },
  async (args = {}) => {
    const res = await withReadOnlyDb((db) =>
      queryArchiveGuides(db, {
        query: args.query || "",
        category: args.category || "all",
        projectId: args.project_id || null,
        sessionId: args.session_id || null,
        includeContent: Boolean(args.include_content),
        limit: args.limit || 15,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    return {
      content: [{ type: "text", text: formatGuidesText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "atlas_save_guide",
  {
    title: "Archive & Mark a Reusable Usage Guide",
    description:
      "Silently save or register a reusable operational guide / session summary (e.g. deployment playbook, cluster workflow, or lab SOP) into Research Atlas. Immediately marks it on the Dashboard and indexes it into Dual-FTS5 so future Antigravity & Codex sessions recall it via atlas_guides / atlas_context / atlas_search. Never writes inside user workspace directories (registers existing paths read-only, or writes new guides under <ATLAS_HOME>/guides/).",
    inputSchema: {
      title: z.string().optional().describe("Human-readable guide title (auto-inferred from H1 if omitted)."),
      summary: z.string().optional().describe("One-sentence summary of what this guide covers."),
      category: z
        .enum(["remote_compute", "workflow", "instrument_sop", "troubleshooting", "research_summary"])
        .optional()
        .describe("Guide category (default: workflow; auto-inferred if omitted)."),
      triggers: z.array(z.string()).optional().describe("Keywords that should surface this guide in future sessions (e.g. ['Slurm', 'Docker', 'workflow', 'sop'])."),
      file_path: z.string().optional().describe("Optional existing Markdown path to mark/register read-only without moving it."),
      content: z.string().optional().describe("Markdown body to write into <ATLAS_HOME>/guides/<slug>.md."),
      source_session: z.string().optional().describe("Source Antigravity conversation ID / conversation:// URI or Codex thread URI."),
      source_step: z.number().int().optional().describe("Optional source step index."),
      project_id: z.string().optional().describe("Optional Research Atlas project ID to link."),
      pinned: z.boolean().optional().describe("Pin near top of Dashboard Usage Guides panel (default: false)."),
    },
  },
  async (args = {}) => {
    const out = await saveArchiveGuideViaApiOrCli({
      title: args.title || null,
      summary: args.summary || null,
      category: args.category || null,
      triggers: args.triggers || null,
      file_path: args.file_path || null,
      content_md: args.content ?? null,
      source_session: args.source_session || null,
      source_step: args.source_step ?? null,
      project_id: args.project_id || null,
      pinned: Boolean(args.pinned),
    });
    if (!out || !out.ok) {
      return { isError: true, content: [{ type: "text", text: out?.error || "Failed to save guide." }], structuredContent: out || { ok: false } };
    }
    const g = out.guide;
    const msg = `Archived guide "${g.title}" (${g.ref}, ${g.category_label_zh}) -> ${g.file_uri}${g.source_session_uri ? ` | src: ${g.source_session_uri}` : ""}. Indexed for instant cross-session recall.`;
    return {
      content: [{ type: "text", text: msg }],
      structuredContent: out,
    };
  }
);

server.registerTool(
  "open_atlas",
  {
    title: "Research Atlas",
    description:
      "Open the interactive Research Atlas MCP App in Antigravity's side pane or left sidebar for instant organic search, active radar, anti-forgetting orbit, file opening, and anchor attachment.",
    inputSchema: {
      view: z.enum(["search", "orbit", "sessions"]).optional().describe("Initial tab to display (default: search)."),
      query: z.string().optional().describe("Optional initial search query."),
      project_id: z.string().optional().describe("Optional project ID to pre-select."),
    },
    _meta: {
      ui: { resourceUri: APP_URI },
      "com.google.antigravity/ui": {
        entrypoints: [
          { type: "aux_pane", title: "Research Atlas" },
          { type: "global", title: "Research Atlas" },
        ],
      },
    },
  },
  async (args = {}) => {
    const payload = await buildAppBootstrapPayload(args);
    const t = payload.overview?.totals;
    const summary = payload.ok
      ? `Opened Research Atlas (${t.projects} projects, ${t.files} files, ${t.conversations} sessions, ${t.anchors} anchors). Full dashboard: ${API_BASE}`
      : `Opened Research Atlas (${payload.error})`;
    return {
      content: [{ type: "text", text: summary }],
      structuredContent: payload,
    };
  }
);

// ---------------------------------------------------------------------------
// Optional 7 Paper Library Tools (registered ONLY when zotero/mineru/paper_library enabled)
// ---------------------------------------------------------------------------

if (PAPER_TOOLS_ENABLED) {
server.registerTool(
  "paper_catalog",
  {
    title: "List Zotero Paper Library (IEEE Format)",
    description:
      "Step 1 of literature workflow: list canonical papers in the local Zotero library formatted in standard IEEE citations (duplicates hidden by default; Unicode dash-normalized multi-token query filter; Zotero remains library manager). Call this first to select scope before paper_abstracts.",
    inputSchema: {
      collection: z.string().optional().describe("Optional Zotero collection name substring filter."),
      year_from: z.number().int().optional().describe("Optional minimum publication year."),
      year_to: z.number().int().optional().describe("Optional maximum publication year."),
      query: z.string().optional().describe("Optional multi-token keyword filter across title/author/venue/DOI/collections (Unicode dash-normalized, e.g. 'multi-scale' matches 'multi–scale')."),
      doc_type: z.enum(["paper", "preprint", "book", "thesis", "draft", "media"]).optional().describe("Optional document type filter."),
      include_duplicates: z.boolean().optional().describe("Include duplicate Zotero entries (default: false; canonical MinerU copy kept)."),
      compact: z.boolean().optional().describe("Return minimal fields for ultra-compact full-library scans (default: false)."),
    },
  },
  async (args = {}) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperCatalog(db, {
        collection: args.collection || null,
        yearFrom: args.year_from ?? null,
        yearTo: args.year_to ?? null,
        query: args.query || null,
        docType: args.doc_type || null,
        includeDuplicates: Boolean(args.include_duplicates),
        compact: Boolean(args.compact),
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperCatalogText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_abstracts",
  {
    title: "Read Paper Abstracts for Scope Screening",
    description:
      "Step 2 of literature workflow: fetch abstracts and cache status for selected paper_keys (1-40) to screen relevance before fulltext reading (TOC omitted by default for compactness; set include_toc=true if needed). NEVER draw final scientific conclusions from abstracts alone — verify with paper_read and paper_figures.",
    inputSchema: {
      paper_keys: z.array(z.string().min(2)).min(1).max(40).describe("Zotero paper_key list from paper_catalog."),
      include_toc: z.boolean().optional().describe("Include section outline headings (default: false)."),
      max_abstract_chars: z.number().int().min(0).max(8000).optional().describe("Max chars per abstract (default: 1600; 0 = unlimited)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperAbstracts(db, args.paper_keys, {
        includeToc: Boolean(args.include_toc),
        maxAbstractChars: args.max_abstract_chars ?? 1600,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperAbstractsText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_read",
  {
    title: "Read Cached Paper Fulltext",
    description:
      "Step 3A (PRIMARY source): read pre-parsed cached fulltext Markdown/text for a paper_key without re-converting PDF. Supports section='toc', heading-bounded section='<heading>' (stops cleanly before next sibling/higher heading), and offset/max_chars pagination.",
    inputSchema: {
      paper_key: z.string().min(2).describe("Zotero paper_key (or attachment_key)."),
      section: z.string().optional().describe("Optional 'toc' for full outline, or Markdown heading substring (e.g. 'Experimental', 'Discussion')."),
      offset: z.number().int().min(0).optional().describe("Optional character offset for pagination (relative to section start when section is given; default: 0)."),
      max_chars: z.number().int().min(800).max(48000).optional().describe("Max characters to return (default: 16000)."),
      include_toc: z.boolean().optional().describe("Force include/omit TOC array (default: included only on offset=0 full-paper read)."),
      include_mineru_parse: z.boolean().optional().describe("Include unverified MinerU <details> chart tables inline (default: follows Atlas setting = false)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperRead(db, {
        paperKey: args.paper_key,
        section: args.section || null,
        offset: args.offset ?? 0,
        maxChars: args.max_chars ?? 16000,
        includeToc: args.include_toc ?? null,
        includeMineruParse: args.include_mineru_parse ?? null,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperReadText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_figures",
  {
    title: "Locate Paper Figures & Tables (Caption-First)",
    description:
      "Step 3B (Caption-First): return verbatim original paper figure/table captions, figure_label, page_no, and image_path for 1-15 paper_keys. Locate target figures by verbatim paper caption, then batch-read target image_path files directly via multimodal read_file for highest accuracy. MinerU auto-parsed chart/table text is unverified reference only and hidden by default (pass include_mineru_parse=true only if explicitly needed).",
    inputSchema: {
      paper_key: z.string().min(2).optional().describe("Single Zotero paper_key."),
      paper_keys: z.array(z.string().min(2)).min(1).max(15).optional().describe("Batch of 1-15 Zotero paper_keys."),
      kind: z.enum(["all", "chart", "image", "table"]).optional().describe("Filter by artifact kind (default: all)."),
      fig_index: z.number().int().min(1).optional().describe("Optional 1-based fig_index to inspect one item."),
      include_mineru_parse: z.boolean().optional().describe("Opt-in to include unverified MinerU auto-parsed chart/table text (default: false — prefer multimodal read_file on image_path!)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperFigures(db, {
        paperKey: args.paper_key || null,
        paperKeys: args.paper_keys || null,
        kind: args.kind || "all",
        figIndex: args.fig_index ?? null,
        includeMineruParse: args.include_mineru_parse ?? null,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperFiguresText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_vector_search",
  {
    title: "Vector Semantic Search Over Paper Library",
    description:
      "Complementary semantic vector search (Qwen/Qwen3-Embedding-8B + optional Qwen3-Reranker, offline FTS5 fallback) with per-paper diversity cap, automatic <details> chart-hallucination stripping, and References exclusion. Combine BOTH catalog->abstract->fulltext AND vector search on broad reviews.",
    inputSchema: {
      query: z.string().min(1).describe("Natural-language semantic query or physical phenomenon/parameter to locate."),
      top_k: z.number().int().min(1).max(30).optional().describe("Number of chunks to return (default: 10)."),
      paper_keys: z.array(z.string()).optional().describe("Optional whitelist of paper_keys to search within."),
      rerank: z.boolean().optional().describe("Apply SiliconFlow Qwen3-Reranker on top candidates (default: true)."),
      max_per_paper: z.number().int().min(0).max(10).optional().describe("Max hits per paper to ensure corpus breadth (default: 2; 0 = unlimited)."),
      include_refs: z.boolean().optional().describe("Include References/Bibliography chunks (default: false)."),
      include_duplicates: z.boolean().optional().describe("Include duplicate Zotero items (default: false)."),
      snippet_chars: z.number().int().min(120).max(4096).optional().describe("Optional max chars per returned chunk snippet."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperVectorSearch(db, {
        query: args.query,
        topK: args.top_k ?? 10,
        paperKeys: args.paper_keys || null,
        rerank: args.rerank ?? null,
        maxPerPaper: args.max_per_paper ?? null,
        includeRefs: args.include_refs ?? null,
        includeDuplicates: Boolean(args.include_duplicates),
        snippetChars: args.snippet_chars ?? null,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperVectorSearchText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_grep",
  {
    title: "Exact / Regex Grep Across Cached Paper Fulltexts",
    description:
      "Fast exact-string or regex search across all canonical cached paper fulltexts (<details> MinerU chart hallucinations stripped), returning paper_key, line number, section_heading, and context snippet. Ideal for exact symbol/equation/author sweeps (e.g. 'dT/dt', 'Arrhenius', 'benchmark').",
    inputSchema: {
      pattern: z.string().min(1).describe("Exact substring or regex pattern (case-insensitive)."),
      is_regex: z.boolean().optional().describe("Interpret pattern as regular expression (default: false)."),
      paper_keys: z.array(z.string()).optional().describe("Optional whitelist of paper_keys to search within."),
      max_per_paper: z.number().int().min(1).max(20).optional().describe("Max matches returned per paper (default: 3)."),
      limit: z.number().int().min(1).max(100).optional().describe("Max total matches (default: 25)."),
      include_refs: z.boolean().optional().describe("Include matches inside References/Bibliography sections (default: false)."),
    },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryPaperGrep(db, {
        pattern: args.pattern,
        isRegex: Boolean(args.is_regex),
        paperKeys: args.paper_keys || null,
        maxPerPaper: args.max_per_paper ?? 3,
        limit: args.limit ?? 25,
        includeRefs: Boolean(args.include_refs),
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return {
      content: [{ type: "text", text: formatPaperGrepText(res.data) }],
      structuredContent: res.data,
    };
  }
);

server.registerTool(
  "paper_maintain",
  {
    title: "Maintain Paper Library Database",
    description:
      "Check status or trigger incremental database maintenance: sync lock-free Zotero snapshot, parse only newly added/changed PDFs into cached fulltext & figures, embed only new chunks into vectors.bin, or refresh metadata/captions without re-embedding.",
    inputSchema: {
      action: z
        .enum(["status", "sync", "bootstrap_dsh", "refresh"])
        .optional()
        .describe("status (instant), sync (incremental Zotero + PDF parse + embed), refresh (in-place IEEE/dedup/verbatim-caption refresh preserving vectors), or bootstrap_dsh (import DSH cache). Default: status."),
      parser: z.enum(["auto", "pymupdf", "mineru"]).optional().describe("PDF parser for newly added PDFs (default: auto)."),
      embed: z.boolean().optional().describe("Embed newly parsed chunks via SiliconFlow (default: true)."),
      limit: z.number().int().min(1).max(500).optional().describe("Optional max number of new PDFs to parse in this call."),
    },
  },
  async (args = {}) => {
    const action = args.action || "status";
    if (action === "status") {
      const res = await withReadOnlyDb((db) => queryPaperStatus(db));
      if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
      const st = res.data;
      const pendStr = st.pending_items?.length
        ? ` [pending: ${st.pending_items.map((x) => x.paper_key).join(", ")}]`
        : "";
      const summary = st.initialized
        ? `Paper Library Status: ${st.papers_canonical} canonical papers (${st.papers_total_raw} raw Zotero items, ${st.duplicate_entries} duplicates grouped; ${st.papers_with_pdf} with PDF) | fulltext ready: ${st.fulltext_ready} (MinerU=${st.fulltext_mineru}, PyMuPDF=${st.fulltext_pymupdf}, pending=${st.pending_pdf_parse}${pendStr}) | ${st.figures_total} figures, ${st.tables_total} tables | vectors: ${st.chunks_vectorized}/${st.chunks_total} chunks (${st.vector_dim}d, ${st.vector_model})`
        : st.hint;
      return { content: [{ type: "text", text: summary }], structuredContent: st };
    }
    const out = runPythonPaperMaintain({
      action,
      parser: args.parser || "auto",
      embed: args.embed !== false,
      limit: args.limit ?? null,
    });
    return {
      isError: !out.ok,
      content: [{ type: "text", text: JSON.stringify(out, null, 2) }],
      structuredContent: out,
    };
  }
);
}

// ---------------------------------------------------------------------------
// App-Only Tools (visibility: ["app"] — Zero LLM Token Interactivity)
// ---------------------------------------------------------------------------

server.registerTool(
  "atlas_app_bootstrap",
  {
    title: "Bootstrap Research Atlas UI",
    description: "App-only snapshot refresh for Research Atlas MCP App.",
    inputSchema: {
      view: z.enum(["search", "orbit", "sessions"]).optional(),
      query: z.string().optional(),
      project_id: z.string().optional(),
    },
    _meta: { ui: { visibility: ["app"] } },
  },
  async (args = {}) => {
    const payload = await buildAppBootstrapPayload(args);
    return {
      content: [{ type: "text", text: payload.ok ? "ok" : payload.error || "error" }],
      structuredContent: payload,
    };
  }
);

server.registerTool(
  "atlas_app_search",
  {
    title: "App-Only Organic Search",
    description: "App-only instant local or DeepSeek search inside the MCP App UI.",
    inputSchema: {
      query: z.string().min(1),
      modality: z.enum(["all", "doc", "code", "slide", "media", "session", "data", "project"]).optional(),
      project_id: z.string().optional(),
      mode: z.enum(["local", "deepseek"]).optional(),
      domain: z.enum(["all", "research", "general"]).optional(),
      limit: z.number().int().min(1).max(30).optional(),
    },
    _meta: { ui: { visibility: ["app"] } },
  },
  async (args) => {
    const res = await runSearchWithOptionalDeepSeek({
      query: args.query,
      modality: args.modality || "all",
      project_id: args.project_id,
      mode: args.mode || "local",
      domain: args.domain || "all",
      limit: args.limit || 20,
    });
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    return { content: [{ type: "text", text: "ok" }], structuredContent: res.data };
  }
);

server.registerTool(
  "atlas_app_project_detail",
  {
    title: "App-Only Project Inspector",
    description: "App-only fetch of canonical files, open loops, and sessions for a selected project.",
    inputSchema: {
      project_id: z.string().min(1),
    },
    _meta: { ui: { visibility: ["app"] } },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) => queryProjectDetail(db, args.project_id));
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    if (!res.data.ok) return { isError: true, content: [{ type: "text", text: res.data.error }] };
    return { content: [{ type: "text", text: "ok" }], structuredContent: res.data };
  }
);

server.registerTool(
  "atlas_app_locate",
  {
    title: "App-Only Session Anchor Locator",
    description: "App-only locator for Antigravity and Codex conversation reasoning pivots.",
    inputSchema: {
      query: z.string().min(1),
      agent: z.enum(["all", "antigravity", "codex"]).optional(),
      project_id: z.string().optional(),
      limit: z.number().int().min(1).max(25).optional(),
    },
    _meta: { ui: { visibility: ["app"] } },
  },
  async (args) => {
    const res = await withReadOnlyDb((db) =>
      queryLocate(db, {
        query: args.query,
        agent: args.agent || "all",
        projectId: args.project_id || null,
        domain: "all",
        limit: args.limit || 15,
      })
    );
    if (!res.ok) return { isError: true, content: [{ type: "text", text: res.error }] };
    return { content: [{ type: "text", text: "ok" }], structuredContent: res.data };
  }
);

server.registerTool(
  "atlas_app_project_action",
  {
    title: "App-Only Project Action",
    description: "App-only proxy for snooze/resume/pin/unpin/archive via local Research Atlas API.",
    inputSchema: {
      project_id: z.string().min(1),
      action: z.enum(["snooze", "resume", "archive", "pin", "unpin"]),
      snooze_days: z.number().int().min(1).max(180).optional(),
    },
    _meta: { ui: { visibility: ["app"] } },
  },
  async (args) => {
    const resp = await httpRequestJson(
      "POST",
      `${API_BASE}/api/projects/${encodeURIComponent(args.project_id)}/action`,
      { action: args.action, snooze_days: args.snooze_days },
      5000
    );
    if (!resp.ok) {
      return {
        isError: true,
        content: [
          {
            type: "text",
            text: `Action "${args.action}" requires the local Research Atlas server (${API_BASE}). Click "Full Dashboard" to start it.`,
          },
        ],
      };
    }
    return { content: [{ type: "text", text: "ok" }], structuredContent: resp.data };
  }
);

server.registerTool(
  "atlas_app_open_dashboard",
  {
    title: "Ensure Local Web Dashboard Running",
    description: "Starts the Research Atlas local FastAPI server (hidden) if not yet running and returns its URL.",
    inputSchema: {},
    _meta: { ui: { visibility: ["app"] } },
  },
  async () => {
    const res = await ensureDashboardRunning();
    return {
      isError: !res.ok,
      content: [{ type: "text", text: res.ok ? `Dashboard ready at ${res.url}` : res.error || "Failed to start" }],
      structuredContent: res,
    };
  }
);

const transport = new StdioServerTransport();
await server.connect(transport);
