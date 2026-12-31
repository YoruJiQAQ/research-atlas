#!/usr/bin/env node
/**
 * Research Atlas — Zero-Dependency Fast Read-Only CLI Bridge (`atlas-ctl.mjs`).
 *
 * Works identically inside Antigravity (`~/.gemini/config/plugins/research-atlas/...`)
 * and Codex (`~/.codex/skills/research-atlas/...`).
 *
 * - Direct read-only queries (`search`, `locate`, `projects`, `media`, `timeline`,
 *   `detail`, `status`) use Node v22 built-in `node:sqlite` ({ readOnly: true }):
 *   typical local Dual-FTS5 ~15–50 ms in-process; CLI cold start ~70–105 ms.
 * - Maintenance / Stage-2 LLM / Entry curation calls (`reconcile`, `deepseek`, `entries-*`,
 *   `compute-*`, `save-guide`) delegate to the local API (`http://127.0.0.1:8765`) with
 *   clean fallback to the isolated Python CLI (`backend/.venv/...`).
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import http from "node:http";
import { spawnSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";

// Suppress Node v22 ExperimentalWarning for built-in node:sqlite
const _origEmitWarning = process.emitWarning;
process.emitWarning = function filteredEmitWarning(warning, ...args) {
  const msg = typeof warning === "string" ? warning : warning?.message || "";
  const typ = typeof args[0] === "string" ? args[0] : args[0]?.type || warning?.name || "";
  if (typ === "ExperimentalWarning" && msg.includes("SQLite")) return;
  return _origEmitWarning.call(this, warning, ...args);
};

const API_URL = process.env.RESEARCH_ATLAS_API_URL || "http://127.0.0.1:8765";
const __ctlDir = path.dirname(fileURLToPath(import.meta.url));

function resolveRepoRoot() {
  if (process.env.RESEARCH_ATLAS_REPO) return path.resolve(process.env.RESEARCH_ATLAS_REPO);
  const fromScript = path.resolve(__ctlDir, "..", "..", "..", "..", "..");
  if (fs.existsSync(path.join(fromScript, "backend", "research_atlas"))) {
    return fromScript;
  }
  return path.join(os.homedir(), ".gemini", "antigravity", "scratch", "research-atlas");
}

const DEFAULT_REPO_ROOT = resolveRepoRoot();

function getAtlasHome() {
  if (process.env.RESEARCH_ATLAS_HOME) return path.resolve(process.env.RESEARCH_ATLAS_HOME);
  if (process.env.LOCALAPPDATA) return path.join(process.env.LOCALAPPDATA, "ResearchAtlas");
  return path.join(os.homedir(), ".research-atlas");
}

function getDbPath(overridePath) {
  if (overridePath) return path.resolve(overridePath);
  if (process.env.RESEARCH_ATLAS_DB) return path.resolve(process.env.RESEARCH_ATLAS_DB);
  return path.join(getAtlasHome(), "atlas.db");
}

function toFileUri(absPath) {
  if (!absPath) return "";
  try {
    let s = String(absPath).trim();
    if (s.startsWith("\\\\?\\")) s = s.slice(4);
    return pathToFileURL(s).href;
  } catch {
    return "file:///" + String(absPath).replace(/\\/g, "/").replace(/^\/+/, "");
  }
}

function safeJson(raw, fallback) {
  if (!raw || typeof raw !== "string") return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function getTableColumns(db, tableName) {
  try {
    return new Set(db.prepare(`PRAGMA table_info(${tableName})`).all().map((r) => r.name));
  } catch {
    return new Set();
  }
}

function deriveCoordinate(row, agentOverride = null) {
  const agent = agentOverride || row?.agent || "";
  const explicitKind = typeof row?.source_coord_kind === "string" && row.source_coord_kind.trim()
    ? row.source_coord_kind.trim()
    : null;
  let coordinate_kind = explicitKind;
  if (!coordinate_kind) {
    if (agent === "codex") {
      if (row?.rollout_ordinal != null) coordinate_kind = "rollout_ordinal";
      else if (row?.line_number != null) coordinate_kind = "jsonl_line";
      else coordinate_kind = "unknown";
    } else {
      if (row?.step_index != null) coordinate_kind = "step_index";
      else if (row?.line_number != null) coordinate_kind = "jsonl_line";
      else coordinate_kind = "unknown";
    }
  }
  let coordinate_value = null;
  if (coordinate_kind === "step_index") coordinate_value = row?.step_index ?? null;
  else if (coordinate_kind === "rollout_ordinal") coordinate_value = row?.rollout_ordinal ?? null;
  else if (coordinate_kind === "jsonl_line") coordinate_value = row?.line_number ?? null;
  else coordinate_value = row?.step_index ?? row?.rollout_ordinal ?? row?.line_number ?? null;

  return {
    coordinate_kind,
    coordinate_value,
    display_index: row?.display_index ?? null,
  };
}

function formatSessionUri(agent, nativeId, deepLinkUri) {
  if (deepLinkUri && deepLinkUri.trim()) return deepLinkUri.trim();
  return agent === "codex" ? `codex://threads/${nativeId}` : `conversation://${nativeId}`;
}

async function openDb(dbPath) {
  if (!fs.existsSync(dbPath)) {
    return null;
  }
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(dbPath, { readOnly: true });
  db.exec("PRAGMA busy_timeout = 3000;");
  db.exec("PRAGMA query_only = ON;");
  return db;
}

function escapeFts(term) {
  return `"${String(term).replace(/"/g, '""')}"`;
}

function buildFtsQueries(queryText) {
  const q = String(queryText || "").trim();
  const uniTerms = [];
  const triTerms = [];
  const seenUni = new Set();
  const seenTri = new Set();

  const enMatches = q.match(/[A-Za-z0-9][A-Za-z0-9._-]{1,}/g) || [];
  for (const raw of enMatches) {
    const tok = raw.replace(/^[._-]+|[._-]+$/g, "");
    if (tok.length < 2) continue;
    const tl = tok.toLowerCase();
    if (!seenUni.has(tl)) {
      seenUni.add(tl);
      uniTerms.push(tok);
    }
    if (tok.length >= 3 && !seenTri.has(tl)) {
      seenTri.add(tl);
      triTerms.push(tok);
    }
    if (tok.includes("-")) {
      for (const p of tok.split("-")) {
        const pl = p.toLowerCase();
        if (p.length >= 2 && !seenUni.has(pl)) {
          seenUni.add(pl);
          uniTerms.push(p);
        }
      }
    }
  }

  const cjkRuns = q.match(/[\u4e00-\u9fff]{2,}/g) || [];
  const particleRe = /[的了在和与及对把是中里吗呢啊吧过还也都]+/g;
  for (const run of cjkRuns) {
    const pieces = run.split(particleRe).filter((p) => p.length >= 2);
    for (const rawPiece of pieces) {
      const piece = rawPiece;
      if (!seenUni.has(piece)) {
        seenUni.add(piece);
        uniTerms.push(piece);
      }
      if (piece.length >= 3) {
        if (piece.length <= 6 && !seenTri.has(piece)) {
          seenTri.add(piece);
          triTerms.push(piece);
        }
        for (let i = 0; i <= piece.length - 3 && triTerms.length < 12; i++) {
          const tri = piece.slice(i, i + 3);
          if (!seenTri.has(tri)) {
            seenTri.add(tri);
            triTerms.push(tri);
          }
        }
      }
    }
  }

  return {
    uniQuery: uniTerms.length ? uniTerms.slice(0, 12).map(escapeFts).join(" OR ") : null,
    triQuery: triTerms.length ? triTerms.slice(0, 12).map(escapeFts).join(" OR ") : null,
  };
}

function runLocalSearch(db, { query, modality = "all", projectId = null, domain = "research", limit = 15 }) {
  const t0 = performance.now();
  const { uniQuery, triQuery } = buildFtsQueries(query);
  const filters = ["s.is_excluded = 0"];
  const filterParams = [];
  if (domain && domain !== "all") {
    filters.push("s.domain = ?");
    filterParams.push(domain);
  }
  if (modality && modality !== "all") {
    if (modality === "session") {
      filters.push("s.entity_kind IN ('conversation', 'anchor')");
    } else if (modality === "project") {
      filters.push("s.entity_kind = 'project'");
    } else if (modality === "slide") {
      filters.push("(s.entity_kind = 'slide' OR s.modality = 'slide')");
    } else if (modality === "media") {
      filters.push("(s.entity_kind = 'media' OR s.modality = 'media')");
    } else {
      filters.push("s.modality = ?");
      filterParams.push(modality);
    }
  }
  if (projectId) {
    filters.push("s.project_id = ?");
    filterParams.push(projectId);
  }
  const whereClause = filters.join(" AND ");

  const fused = new Map();
  const channelsUsed = [];

  if (uniQuery) {
    try {
      const rows = db
        .prepare(
          `SELECT s.doc_id, s.entity_kind, s.entity_id, s.workspace_id, s.project_id,
                  s.modality, s.title, s.subtitle, s.abstract, s.body, s.rel_path, s.abs_path,
                  s.verify_weight, s.is_canonical, s.updated_at,
                  bm25(docs_fts_uni, 4.0, 2.5, 1.0, 2.0, 1.5) AS r_score
           FROM docs_fts_uni
           JOIN search_docs s ON s.doc_id = docs_fts_uni.rowid
           WHERE docs_fts_uni MATCH ? AND ${whereClause}
           ORDER BY r_score ASC
           LIMIT 50`
        )
        .all(uniQuery, ...filterParams);
      if (rows.length) channelsUsed.push("fts_uni");
      rows.forEach((row, idx) => {
        const cur = fused.get(row.doc_id) || { row, rUni: null, rTri: null, channels: [] };
        cur.rUni = idx + 1;
        cur.channels.push("fts_uni");
        fused.set(row.doc_id, cur);
      });
    } catch {}
  }

  if (triQuery) {
    try {
      const rows = db
        .prepare(
          `SELECT s.doc_id, s.entity_kind, s.entity_id, s.workspace_id, s.project_id,
                  s.modality, s.title, s.subtitle, s.abstract, s.body, s.rel_path, s.abs_path,
                  s.verify_weight, s.is_canonical, s.updated_at,
                  bm25(docs_fts_tri, 4.0, 2.5, 1.0, 1.5) AS r_score
           FROM docs_fts_tri
           JOIN search_docs s ON s.doc_id = docs_fts_tri.rowid
           WHERE docs_fts_tri MATCH ? AND ${whereClause}
           ORDER BY r_score ASC
           LIMIT 50`
        )
        .all(triQuery, ...filterParams);
      if (rows.length) channelsUsed.push("fts_tri");
      rows.forEach((row, idx) => {
        const cur = fused.get(row.doc_id) || { row, rUni: null, rTri: null, channels: [] };
        cur.rTri = idx + 1;
        cur.channels.push("fts_tri");
        fused.set(row.doc_id, cur);
      });
    } catch {}
  }

  // Fallback LIKE search when query is very short (e.g. 2-char CJK like "空位")
  if (!fused.size && query.trim().length >= 2) {
    const likePat = `%${query.trim()}%`;
    const rows = db
      .prepare(
        `SELECT s.doc_id, s.entity_kind, s.entity_id, s.workspace_id, s.project_id,
                s.modality, s.title, s.subtitle, s.abstract, s.body, s.rel_path, s.abs_path,
                s.verify_weight, s.is_canonical, s.updated_at
         FROM search_docs s
         WHERE ${whereClause}
           AND (s.title LIKE ? OR s.abstract LIKE ? OR s.rel_path LIKE ? OR s.body LIKE ?)
         ORDER BY s.verify_weight DESC, s.updated_at DESC
         LIMIT 30`
      )
      .all(...filterParams, likePat, likePat, likePat, likePat);
    if (rows.length) channelsUsed.push("like_fallback");
    rows.forEach((row, idx) => {
      fused.set(row.doc_id, { row, rUni: idx + 1, rTri: null, channels: ["like_fallback"] });
    });
  }

  const projMap = new Map();
  for (const p of db.prepare("SELECT id, name FROM projects").all()) {
    projMap.set(p.id, p.name);
  }
  const anchorStmt = db.prepare(
    `SELECT a.conversation_id, a.step_index, a.rollout_ordinal, a.agent, c.native_id, c.deep_link_uri
     FROM conversation_anchors a JOIN conversations c ON c.id = a.conversation_id WHERE a.id = ?`
  );
  const convStmt = db.prepare(`SELECT id, native_id, agent, deep_link_uri FROM conversations WHERE id = ?`);
  const slideStmt = db.prepare(`SELECT file_id, slide_no FROM ppt_slides WHERE id = ?`);
  const hasGuidesTbl = Boolean(
    db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_guides'").get()
  );
  const guideStmt = hasGuidesTbl
    ? db.prepare(`SELECT id, category, triggers_json, source_session_id, source_session_uri, source_step FROM archive_guides WHERE id = ?`)
    : null;

  const scored = Array.from(fused.values()).map((item) => {
    const r = item.row;
    const rrf =
      ((item.rUni ? 1.2 / (60 + item.rUni) : 0) + (item.rTri ? 1.0 / (60 + item.rTri) : 0)) *
      (0.85 + 0.15 * (Number(r.verify_weight) || 0.5)) *
      (r.is_canonical ? 1.05 : 1.0) *
      (r.entity_kind === "guide" ? 1.22 : 1.0);
    return { ...item, score: Number(rrf.toFixed(6)) };
  });
  scored.sort((a, b) => b.score - a.score);

  const hits = scored.slice(0, limit).map((item) => {
    const r = item.row;
    const hit = {
      doc_id: r.doc_id,
      ref: `${r.entity_kind}:${r.entity_id}`,
      entity_kind: r.entity_kind,
      entity_id: r.entity_id,
      modality: r.entity_kind === "anchor" || r.entity_kind === "conversation" ? "session" : r.modality,
      workspace_id: r.workspace_id,
      project_id: r.project_id || null,
      project_name: r.project_id ? projMap.get(r.project_id) || null : null,
      title: r.title,
      subtitle: r.subtitle,
      snippet: (r.abstract || r.body || "").replace(/\s+/g, " ").trim().slice(0, 220),
      rel_path: r.rel_path,
      abs_path: r.abs_path,
      file_uri: r.abs_path ? toFileUri(r.abs_path) : null,
      verify_weight: r.verify_weight,
      is_canonical: Boolean(r.is_canonical),
      score: item.score,
      channels: item.channels,
      updated_at: r.updated_at,
    };
    if (r.entity_kind === "anchor") {
      const a = anchorStmt.get(r.entity_id);
      if (a) {
        hit.conversation_id = a.conversation_id;
        hit.step_index = a.step_index;
        hit.rollout_ordinal = a.rollout_ordinal;
        hit.agent = a.agent;
        hit.deep_link_uri = formatSessionUri(a.agent, a.native_id, a.deep_link_uri);
      }
    } else if (r.entity_kind === "conversation") {
      const c = convStmt.get(r.entity_id);
      if (c) {
        hit.conversation_id = c.id;
        hit.agent = c.agent;
        hit.deep_link_uri = formatSessionUri(c.agent, c.native_id, c.deep_link_uri);
      }
    } else if (r.entity_kind === "slide") {
      const sl = slideStmt.get(r.entity_id);
      if (sl) {
        hit.file_id = sl.file_id;
        hit.slide_no = sl.slide_no;
      }
    } else if (r.entity_kind === "guide" && guideStmt) {
      const g = guideStmt.get(r.entity_id);
      if (g) {
        hit.category = g.category;
        hit.triggers = safeJson(g.triggers_json, []);
        hit.source_session_id = g.source_session_id || null;
        hit.source_session_uri = g.source_session_uri || null;
        hit.step_index = g.source_step ?? null;
        if (g.source_session_uri) hit.deep_link_uri = g.source_session_uri;
      }
    }
    return hit;
  });

  return {
    query,
    mode: "local",
    modality,
    stage1_ms: Number((performance.now() - t0).toFixed(2)),
    stage2_ms: null,
    total_hits: scored.length,
    channels_used: channelsUsed,
    hits,
    deepseek: null,
    everything_hits: [],
  };
}

function runLocate(db, { query, agent = "all", projectId = null, domain = "research", limit = 10 }) {
  const t0 = performance.now();
  const res = runLocalSearch(db, { query, modality: "session", projectId, domain, limit: limit * 3 });
  const anchorStmt = db.prepare(
    `SELECT a.*, c.native_id, c.title AS conv_title, c.deep_link_uri, p.name AS project_name
     FROM conversation_anchors a
     JOIN conversations c ON c.id = a.conversation_id
     LEFT JOIN projects p ON p.id = a.project_id
     WHERE a.id = ?`
  );

  const hits = [];
  const seen = new Set();
  for (const h of res.hits) {
    if (h.entity_kind !== "anchor") continue;
    const a = anchorStmt.get(h.entity_id);
    if (!a) continue;
    if (agent !== "all") {
      if (agent === "antigravity" && a.agent !== "antigravity" && a.agent !== "antigravity_cli") continue;
      if (agent === "codex" && a.agent !== "codex") continue;
    }
    if (seen.has(a.id)) continue;
    seen.add(a.id);
    hits.push({
      id: a.id,
      ref: `anchor:${a.id}`,
      conversation_id: a.conversation_id,
      native_conversation_id: a.native_id,
      conversation_title: a.conv_title,
      project_id: a.project_id,
      project_name: a.project_name,
      agent: a.agent,
      domain: a.domain,
      anchor_kind: a.anchor_kind,
      step_index: a.step_index,
      line_number: a.line_number,
      turn_id: a.turn_id,
      rollout_ordinal: a.rollout_ordinal,
      role: a.role,
      title: a.title,
      summary: a.summary,
      excerpt: (a.excerpt || "").slice(0, 320),
      topic_tags: safeJson(a.topic_tags_json, []),
      linked_paths: safeJson(a.linked_paths_json, []),
      hydrated_from_full: Boolean(a.hydrated_from_full),
      signal_score: a.signal_score,
      deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri),
      created_at: a.created_at,
      score: h.score,
    });
    if (hits.length >= limit) break;
  }

  return {
    query,
    elapsed_ms: Number((performance.now() - t0).toFixed(2)),
    total: hits.length,
    hits,
  };
}

function runProjects(db, { projectId = null, domain = "research", status = null, includeResurface = true }) {
  if (projectId) {
    const p = db
      .prepare(
        `SELECT p.*, r.s_main, r.s_resurf, r.age_days, r.retrievability, r.forgetting_deficit,
                r.snoozed_until, r.explanation_json
         FROM projects p
         LEFT JOIN ranking_state r ON r.project_id = p.id
         WHERE p.id = ?`
      )
      .get(projectId);
    if (!p) return { ok: false, error: `Project not found: ${projectId}` };

    const paths = db
      .prepare("SELECT rel_path, path_role, match_priority FROM project_paths WHERE project_id = ? ORDER BY match_priority DESC, LENGTH(rel_path) DESC")
      .all(projectId);
    const canonicalFiles = db
      .prepare(
        `SELECT id, name, rel_path, abs_path, archetype, verification_tier, verify_weight, one_line_abstract, mtime_iso
         FROM files
         WHERE project_id = ? AND is_excluded = 0 AND is_canonical = 1
         ORDER BY verify_weight DESC, mtime_ns DESC
         LIMIT 12`
      )
      .all(projectId)
      .map((f) => ({ ...f, ref: `file:${f.id}`, file_uri: toFileUri(f.abs_path) }));
    const conversations = db
      .prepare(
        `SELECT id, native_id, agent, title, preview, step_count, last_modified_at, deep_link_uri
         FROM conversations
         WHERE project_id = ?
         ORDER BY last_modified_at DESC
         LIMIT 10`
      )
      .all(projectId)
      .map((c) => ({ ...c, ref: `conversation:${c.id}`, deep_link_uri: formatSessionUri(c.agent, c.native_id, c.deep_link_uri) }));
    const anchors = db
      .prepare(
        `SELECT a.id, a.conversation_id, a.agent, a.anchor_kind, a.step_index, a.rollout_ordinal,
                a.title, a.summary, a.signal_score, c.native_id, c.deep_link_uri
         FROM conversation_anchors a
         JOIN conversations c ON c.id = a.conversation_id
         WHERE a.project_id = ?
         ORDER BY a.signal_score DESC, a.created_at DESC
         LIMIT 10`
      )
      .all(projectId)
      .map((a) => ({ ...a, ref: `anchor:${a.id}`, deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri) }));

    return {
      project: {
        ...p,
        open_loops: safeJson(p.open_loops_json, []),
        tags: safeJson(p.tags_json, []),
        canonical_file_ids: safeJson(p.canonical_file_ids_json, []),
      },
      paths,
      canonical_files: canonicalFiles,
      conversations,
      anchors,
    };
  }

  const conds = [];
  const params = [];
  if (domain && domain !== "all") {
    conds.push("p.domain = ?");
    params.push(domain);
  }
  if (status) {
    conds.push("p.status = ?");
    params.push(status);
  }
  const where = conds.length ? `WHERE ${conds.join(" AND ")}` : "";
  const rows = db
    .prepare(
      `SELECT p.id, p.parent_id, p.name, p.short_label, p.summary, p.status, p.domain,
              p.verify_tier, p.is_pinned, p.deadline_at, p.open_loops_json, p.file_count,
              p.media_count, p.slide_count, p.session_count, p.last_activity_at,
              COALESCE(r.s_main, 0) AS s_main, COALESCE(r.s_resurf, 0) AS s_resurf,
              COALESCE(r.age_days, 0) AS age_days, COALESCE(r.forgetting_deficit, 0) AS forgetting_deficit,
              r.snoozed_until
       FROM projects p
       LEFT JOIN ranking_state r ON r.project_id = p.id
       ${where}
       ORDER BY s_main DESC, p.last_activity_at DESC`
    )
    .all(...params);

  const items = rows.map((p) => ({
    id: p.id,
    parent_id: p.parent_id,
    name: p.name,
    short_label: p.short_label,
    summary: p.summary,
    status: p.status,
    domain: p.domain,
    is_pinned: Boolean(p.is_pinned),
    deadline_at: p.deadline_at,
    open_loops: safeJson(p.open_loops_json, []),
    file_count: p.file_count,
    media_count: p.media_count,
    slide_count: p.slide_count,
    session_count: p.session_count,
    last_activity_at: p.last_activity_at,
    s_main: Number((p.s_main || 0).toFixed(4)),
    s_resurf: Number((p.s_resurf || 0).toFixed(4)),
    age_days: Number((p.age_days || 0).toFixed(1)),
    forgetting_deficit: Number((p.forgetting_deficit || 0).toFixed(3)),
    snoozed_until: p.snoozed_until,
  }));

  const result = {
    total: items.length,
    active_radar: items.filter((p) => p.status !== "archived").slice(0, 8),
    items,
  };
  if (includeResurface) {
    result.resurface_orbit = [...items]
      .filter((p) => p.status !== "archived" && p.s_resurf > 0)
      .sort((a, b) => b.s_resurf - a.s_resurf)
      .slice(0, 5);
  }
  return result;
}

function runMedia(db, { query = "", modality = "all", projectId = null, limit = 20 }) {
  const conds = ["f.is_excluded = 0"];
  const params = [];
  if (modality && modality !== "all") {
    conds.push("m.modality = ?");
    params.push(modality);
  }
  if (projectId) {
    conds.push("m.project_id = ?");
    params.push(projectId);
  }
  if (query && query.trim()) {
    const like = `%${query.trim()}%`;
    conds.push(
      "(f.name LIKE ? OR f.rel_path LIKE ? OR m.inherited_caption LIKE ? OR m.ocr_text LIKE ? OR m.instrument_model LIKE ? OR m.vlm_caption LIKE ?)"
    );
    params.push(like, like, like, like, like, like);
  }
  const rows = db
    .prepare(
      `SELECT m.*, f.name, f.rel_path, f.abs_path, f.size_bytes
       FROM media_assets m
       JOIN files f ON f.id = m.file_id
       WHERE ${conds.join(" AND ")}
       ORDER BY (CASE WHEN m.inherited_caption != '' THEN 1 ELSE 0 END) DESC, m.indexed_at DESC
       LIMIT ?`
    )
    .all(...params, limit);

  const items = rows.map((m) => ({
    id: m.id,
    ref: `media:${m.id}`,
    file_id: m.file_id,
    project_id: m.project_id,
    name: m.name,
    rel_path: m.rel_path,
    abs_path: m.abs_path,
    file_uri: toFileUri(m.abs_path),
    modality: m.modality,
    format: m.format,
    width_px: m.width_px,
    height_px: m.height_px,
    size_bytes: m.size_bytes,
    instrument_vendor: m.instrument_vendor,
    instrument_model: m.instrument_model,
    pixel_size_nm: m.pixel_size_nm,
    magnification: m.magnification,
    accelerating_kv: m.accelerating_kv,
    working_distance_mm: m.working_distance_mm,
    detector: m.detector,
    acquisition_time: m.acquisition_time,
    ocr_text: m.ocr_text,
    inherited_caption: m.inherited_caption,
    inherited_from: safeJson(m.inherited_from_json, []),
    vlm_caption: m.vlm_caption,
  }));

  return { total: items.length, items };
}

function runTimeline(db, { sessionId, around = null, window = 5 }) {
  const conv = db
    .prepare(
      `SELECT c.*, p.name AS project_name
       FROM conversations c
       LEFT JOIN projects p ON p.id = c.project_id
       WHERE c.id = ? OR c.native_id = ?
       LIMIT 1`
    )
    .get(sessionId, sessionId);
  if (!conv) return { ok: false, error: `Conversation not found: ${sessionId}` };

  const allAnchors = db
    .prepare(
      `SELECT * FROM conversation_anchors
       WHERE conversation_id = ?
       ORDER BY COALESCE(step_index, rollout_ordinal, line_number, 0) ASC`
    )
    .all(conv.id);

  let anchors = allAnchors;
  if (around !== null && Number.isFinite(around)) {
    const coordOf = (a) => deriveCoordinate(a, conv.agent).coordinate_value ?? 0;
    const ranked = allAnchors.map((a, idx) => ({ a, idx, dist: Math.abs(coordOf(a) - around) }));
    ranked.sort((x, y) => x.dist - y.dist);
    if (ranked.length) {
      const centerIdx = ranked[0].idx;
      const lo = Math.max(0, centerIdx - window);
      const hi = Math.min(allAnchors.length, centerIdx + window + 1);
      anchors = allAnchors.slice(lo, hi);
    }
  }

  const edgeCols = getTableColumns(db, "knowledge_edges");
  const edgeSelect = [
    "source_kind",
    "source_id",
    "target_kind",
    "target_id",
    "edge_type",
    "label",
    edgeCols.has("origin") ? "origin" : "'seed' AS origin",
    edgeCols.has("evidence_count") ? "evidence_count" : "0 AS evidence_count",
  ].join(", ");

  const edges = db
    .prepare(
      `SELECT ${edgeSelect}
       FROM knowledge_edges
       WHERE invalid_at IS NULL
         AND ((source_kind = 'conversation' AND source_id = ?) OR (target_kind = 'conversation' AND target_id = ?))
       LIMIT 20`
    )
    .all(conv.id, conv.id);

  const mappedAnchors = anchors.map((a) => {
    const coord = deriveCoordinate(a, conv.agent);
    return {
      id: a.id,
      ref: `anchor:${a.id}`,
      anchor_kind: a.anchor_kind,
      coordinate_kind: coord.coordinate_kind,
      coordinate_value: coord.coordinate_value,
      display_index: coord.display_index,
      step_index: a.step_index,
      line_number: a.line_number,
      turn_id: a.turn_id,
      rollout_ordinal: a.rollout_ordinal,
      role: a.role,
      title: a.title,
      summary: a.summary,
      excerpt: a.excerpt,
      linked_paths: safeJson(a.linked_paths_json, []),
      hydrated_from_full: Boolean(a.hydrated_from_full),
      is_user_correction: Boolean(a.is_user_correction),
      signal_score: a.signal_score,
      created_at: a.created_at,
    };
  });

  const primaryCoordKind =
    mappedAnchors[0]?.coordinate_kind || (conv.agent === "codex" ? "rollout_ordinal" : "step_index");

  return {
    window_source: "indexed_anchors",
    raw_turns_included: false,
    coordinate_kind: primaryCoordKind,
    conversation: {
      id: conv.id,
      native_id: conv.native_id,
      agent: conv.agent,
      project_id: conv.project_id,
      project_name: conv.project_name,
      domain: conv.domain,
      title: conv.title,
      preview: conv.preview,
      cwd: conv.cwd,
      step_count: conv.step_count,
      tokens_used: conv.tokens_used,
      model: conv.model,
      deep_link_uri: formatSessionUri(conv.agent, conv.native_id, conv.deep_link_uri),
      artifacts: safeJson(conv.artifacts_json, []),
      last_modified_at: conv.last_modified_at,
    },
    around,
    total_anchors: allAnchors.length,
    anchors: mappedAnchors,
    edges,
  };
}

function runDetail(db, refs) {
  const fileCols = getTableColumns(db, "files");
  const slideCols = getTableColumns(db, "ppt_slides");
  const mediaCols = getTableColumns(db, "media_assets");
  const items = [];
  for (const rawRef of refs) {
    const idx = String(rawRef).indexOf(":");
    if (idx === -1) {
      items.push({ ref: rawRef, error: "Invalid ref format; expected kind:id" });
      continue;
    }
    const kind = rawRef.slice(0, idx).toLowerCase();
    const id = rawRef.slice(idx + 1);

    if (kind === "file") {
      const optFileCols = ["source_revision", "origin", "review_state", "version_state", "adoption_state"]
        .filter((c) => fileCols.has(c));
      const f = db
        .prepare(
          `SELECT id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                  size_bytes, mtime_iso, content_hash, archetype, modality, verification_tier,
                  verify_weight, is_canonical, is_regenerable, is_excluded, exclude_reason,
                  one_line_abstract, extracted_text_preview, page_count, metadata_json, indexed_at${
                    optFileCols.length ? ", " + optFileCols.join(", ") : ""
                  }
           FROM files WHERE id = ? AND is_excluded = 0`
        )
        .get(id);
      if (!f) {
        items.push({ entity_kind: "file", entity_id: id, error: "not_found" });
        continue;
      }
      items.push({
        entity_kind: "file",
        entity_id: f.id,
        title: f.name,
        project_id: f.project_id,
        metadata: {
          rel_path: f.rel_path,
          abs_path: f.abs_path,
          archetype: f.archetype,
          modality: f.modality,
          verification_tier: f.verification_tier,
          verify_weight: f.verify_weight,
          is_canonical: Boolean(f.is_canonical),
          source_revision: f.source_revision ?? null,
          origin: f.origin ?? null,
          review_state: f.review_state ?? null,
          version_state: f.version_state ?? null,
          adoption_state: f.adoption_state ?? null,
          size_bytes: f.size_bytes,
          mtime_iso: f.mtime_iso,
          page_count: f.page_count,
          ...safeJson(f.metadata_json, {}),
        },
        content: f.extracted_text_preview || f.one_line_abstract,
        links: { file_uri: toFileUri(f.abs_path) },
      });
    } else if (kind === "slide") {
      const s = db
        .prepare(
          `SELECT s.*, f.name AS file_name, f.rel_path, f.abs_path
           FROM ppt_slides s JOIN files f ON f.id = s.file_id
           WHERE s.id = ? AND f.is_excluded = 0`
        )
        .get(id);
      if (!s) {
        items.push({ entity_kind: "slide", entity_id: id, error: "not_found" });
        continue;
      }
      items.push({
        entity_kind: "slide",
        entity_id: s.id,
        title: s.title || `${s.file_name} #${s.slide_no}`,
        project_id: s.project_id,
        metadata: {
          file_id: s.file_id,
          file_name: s.file_name,
          rel_path: s.rel_path,
          slide_no: s.slide_no,
          source_revision: slideCols.has("source_revision") ? s.source_revision ?? null : null,
          preview_quality: slideCols.has("preview_quality") ? s.preview_quality ?? "reconstructed" : "reconstructed",
        },
        content: [s.body_text, s.speaker_notes ? `Notes: ${s.speaker_notes}` : "", s.tables_text ? `Tables: ${s.tables_text}` : ""]
          .filter(Boolean)
          .join("\n\n"),
        links: { file_uri: toFileUri(s.abs_path) },
      });
    } else if (kind === "media") {
      const m = db
        .prepare(
          `SELECT m.*, f.name, f.rel_path, f.abs_path, f.size_bytes
           FROM media_assets m JOIN files f ON f.id = m.file_id
           WHERE m.id = ? AND f.is_excluded = 0`
        )
        .get(id);
      if (!m) {
        items.push({ entity_kind: "media", entity_id: id, error: "not_found" });
        continue;
      }
      items.push({
        entity_kind: "media",
        entity_id: m.id,
        title: m.name,
        project_id: m.project_id,
        metadata: {
          modality: m.modality,
          format: m.format,
          width_px: m.width_px,
          height_px: m.height_px,
          instrument_vendor: m.instrument_vendor,
          instrument_model: m.instrument_model,
          pixel_size_nm: m.pixel_size_nm,
          magnification: m.magnification,
          accelerating_kv: m.accelerating_kv,
          working_distance_mm: m.working_distance_mm,
          detector: m.detector,
          acquisition_time: m.acquisition_time,
          coordinate_space: mediaCols.has("coordinate_space") ? m.coordinate_space ?? null : null,
          provenance_tier: mediaCols.has("provenance_tier") ? m.provenance_tier ?? null : null,
          selected_stream_path: mediaCols.has("selected_stream_path") ? m.selected_stream_path ?? null : null,
          context_hint: mediaCols.has("context_hint") ? m.context_hint ?? null : null,
          verified_caption: mediaCols.has("verified_caption") ? m.verified_caption ?? null : null,
          instrument_meta: safeJson(m.instrument_meta_json, {}),
          inherited_from: safeJson(m.inherited_from_json, []),
        },
        content: [m.verified_caption, m.inherited_caption, m.vlm_caption, m.ocr_text ? `OCR: ${m.ocr_text}` : ""]
          .filter(Boolean)
          .join("\n"),
        links: { file_uri: toFileUri(m.abs_path) },
      });
    } else if (kind === "anchor") {
      const a = db
        .prepare(
          `SELECT a.*, c.native_id, c.title AS conv_title, c.deep_link_uri, c.source_path
           FROM conversation_anchors a JOIN conversations c ON c.id = a.conversation_id
           WHERE a.id = ?`
        )
        .get(id);
      if (!a) {
        items.push({ entity_kind: "anchor", entity_id: id, error: "not_found" });
        continue;
      }
      const coord = deriveCoordinate(a, a.agent);
      items.push({
        entity_kind: "anchor",
        entity_id: a.id,
        title: a.title || a.conv_title,
        project_id: a.project_id,
        metadata: {
          conversation_id: a.conversation_id,
          native_conversation_id: a.native_id,
          agent: a.agent,
          anchor_kind: a.anchor_kind,
          window_source: "indexed_anchors",
          coordinate_kind: coord.coordinate_kind,
          coordinate_value: coord.coordinate_value,
          display_index: coord.display_index,
          step_index: a.step_index,
          line_number: a.line_number,
          turn_id: a.turn_id,
          rollout_ordinal: a.rollout_ordinal,
          role: a.role,
          is_user_correction: Boolean(a.is_user_correction),
          signal_score: a.signal_score,
          hydrated_from_full: Boolean(a.hydrated_from_full),
          linked_paths: safeJson(a.linked_paths_json, []),
        },
        content: a.excerpt || a.summary,
        links: {
          deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri),
          source_uri: a.source_path ? toFileUri(a.source_path) : null,
        },
      });
    } else if (kind === "conversation") {
      const tl = runTimeline(db, { sessionId: id, around: null, window: 5 });
      if (tl.ok === false) {
        items.push({ entity_kind: "conversation", entity_id: id, error: "not_found" });
      } else {
        items.push({
          entity_kind: "conversation",
          entity_id: tl.conversation.id,
          title: tl.conversation.title,
          project_id: tl.conversation.project_id,
          metadata: tl.conversation,
          content: tl.anchors.slice(0, 8).map((a) => `${a.title}: ${a.summary}`).join("\n"),
          links: { deep_link_uri: tl.conversation.deep_link_uri },
        });
      }
    } else if (kind === "project") {
      const proj = runProjects(db, { projectId: id });
      if (proj.ok === false) {
        items.push({ entity_kind: "project", entity_id: id, error: "not_found" });
      } else {
        items.push({
          entity_kind: "project",
          entity_id: proj.project.id,
          title: proj.project.name,
          project_id: proj.project.id,
          metadata: { status: proj.project.status, open_loops: proj.project.open_loops, paths: proj.paths },
          content: proj.project.summary,
          links: { canonical_files: proj.canonical_files.slice(0, 5).map((f) => f.file_uri) },
        });
      }
    } else if (kind === "guide") {
      const hasGuidesTbl = Boolean(
        db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_guides'").get()
      );
      const g = hasGuidesTbl
        ? db.prepare("SELECT * FROM archive_guides WHERE id = ? OR slug = ? LIMIT 1").get(id, id)
        : null;
      if (!g) {
        items.push({ entity_kind: "guide", entity_id: id, error: "not_found" });
      } else {
        items.push({
          entity_kind: "guide",
          entity_id: g.id,
          title: g.title,
          project_id: g.project_id || null,
          metadata: {
            slug: g.slug,
            category: g.category,
            category_label_zh: GUIDE_CATEGORY_LABELS[g.category] || "操作流程",
            summary: g.summary,
            triggers: safeJson(g.triggers_json, []),
            file_path: g.file_path,
            origin: g.origin,
            source_session_id: g.source_session_id || null,
            source_session_uri: g.source_session_uri || null,
            source_step: g.source_step ?? null,
            is_pinned: Boolean(g.is_pinned),
            updated_at: g.updated_at,
          },
          content: String(g.content_md || g.summary || "").slice(0, 12000),
          links: {
            file_uri: g.file_path ? toFileUri(g.file_path) : null,
            deep_link_uri: g.source_session_uri || null,
          },
        });
      }
    } else {
      items.push({ ref: rawRef, error: `Unsupported entity kind: ${kind}` });
    }
  }
  return { items };
}

const GUIDE_CATEGORY_LABELS = {
  remote_compute: "远程计算",
  workflow: "操作流程",
  instrument_sop: "仪器规程",
  troubleshooting: "排错记录",
  research_summary: "研究总结",
};

function runGuides(db, { query = "", category = null, projectId = null, sessionId = null, includeContent = false, limit = 20 } = {}) {
  const hasTbl = Boolean(
    db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_guides'").get()
  );
  if (!hasTbl) return { ok: true, total: 0, items: [] };
  const conds = [];
  const params = [];
  if (category && category !== "all") {
    conds.push("category = ?");
    params.push(String(category).trim().toLowerCase());
  }
  if (projectId) {
    conds.push("project_id = ?");
    params.push(String(projectId).trim());
  }
  if (sessionId) {
    const s = String(sessionId).trim();
    conds.push("(source_session_id = ? OR source_session_uri = ? OR source_session_id LIKE ?)");
    params.push(s, s, `%${s}%`);
  }
  const where = conds.length ? `WHERE ${conds.join(" AND ")}` : "";
  const cap = Math.max(1, Math.min(Number(limit) || 20, 100));
  const rows = db
    .prepare(`SELECT * FROM archive_guides ${where} ORDER BY is_pinned DESC, updated_at DESC LIMIT ?`)
    .all(...params, cap * 3);

  const mapRow = (r) => {
    const content = String(r.content_md || "");
    const item = {
      id: r.id,
      ref: `guide:${r.id}`,
      slug: r.slug,
      title: r.title,
      category: r.category,
      category_label_zh: GUIDE_CATEGORY_LABELS[r.category] || "操作流程",
      summary: r.summary,
      triggers: safeJson(r.triggers_json, []),
      file_path: r.file_path,
      file_uri: r.file_path ? toFileUri(r.file_path) : "",
      origin: r.origin,
      project_id: r.project_id || null,
      source_session_id: r.source_session_id || null,
      source_session_uri: r.source_session_uri || null,
      source_step: r.source_step ?? null,
      is_pinned: Boolean(r.is_pinned),
      chars: content.length,
      content_preview: content.slice(0, 420),
      updated_at: r.updated_at,
    };
    if (includeContent) item.content_md = content;
    return item;
  };

  const q = String(query || "").trim().toLowerCase();
  if (!q) {
    const out = rows.slice(0, cap).map(mapRow);
    return { ok: true, total: out.length, items: out };
  }
  const tokens = q.split(/[\s\-–—/,，;；]+/).filter(Boolean);
  const scored = [];
  for (const r of rows) {
    const item = mapRow(r);
    const titleL = String(item.title || "").toLowerCase();
    const trigL = item.triggers.join(" ").toLowerCase();
    const sumL = String(item.summary || "").toLowerCase();
    const bodyL = String(r.content_md || "").toLowerCase();
    let score = 0;
    for (const tok of tokens) {
      if (titleL.includes(tok)) score += 4.0;
      if (trigL.includes(tok)) score += 5.0;
      if (sumL.includes(tok)) score += 2.0;
      if (bodyL.includes(tok)) score += 1.0;
    }
    if (score > 0) {
      if (item.is_pinned) score += 0.5;
      scored.push({ score, item });
    }
  }
  scored.sort((a, b) => b.score - a.score);
  const out = scored.slice(0, cap).map((x) => x.item);
  return { ok: true, total: out.length, items: out };
}

function resolveProjectIdByPath(db, targetPath) {
  const cand = String(targetPath || "").trim().replace(/^\\\\\?\\/, "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  if (!cand) return null;
  const wsRows = db
    .prepare(
      `SELECT id, root_path FROM workspaces WHERE enabled = 1 AND domain IN ('research', 'general') AND kind IN ('corpus', 'external_corpus')`
    )
    .all();
  const wsMap = new Map(
    wsRows.map((w) => [w.id, String(w.root_path || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase()])
  );
  const ppRows = db
    .prepare(
      `SELECT pp.project_id, pp.workspace_id, pp.rel_path, pp.match_priority
       FROM project_paths pp JOIN projects p ON p.id = pp.project_id
       WHERE p.domain IN ('research', 'general')`
    )
    .all();
  const matches = [];
  for (const row of ppRows) {
    const normRoot = wsMap.get(row.workspace_id);
    if (!normRoot) continue;
    const rel = String(row.rel_path || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").toLowerCase();
    const full = rel ? `${normRoot}/${rel}` : normRoot;
    const isExact = cand === full;
    if (isExact || cand.startsWith(full + "/")) {
      matches.push({
        project_id: row.project_id,
        priority: Number.isFinite(Number(row.match_priority)) ? Number(row.match_priority) : 100,
        relLen: rel.length,
        isExact: isExact ? 1 : 0,
      });
    }
  }
  if (!matches.length) return null;
  matches.sort((a, b) => b.priority - a.priority || b.relLen - a.relLen || b.isExact - a.isExact);
  return matches[0].project_id;
}

function runContext(db, { projectId = null, targetPath = null, query = "", includeClaims = true, limit = 6 }) {
  let pid = projectId ? String(projectId).trim() : null;
  let resolvedVia = pid ? "project_id" : null;
  if (!pid && targetPath) {
    pid = resolveProjectIdByPath(db, targetPath);
    if (pid) resolvedVia = "path";
  }
  let searchRes = null;
  if (query && String(query).trim()) {
    searchRes = runLocalSearch(db, {
      query: String(query).trim(),
      modality: "all",
      projectId: pid,
      domain: "research",
      limit: Math.max(4, Math.min(limit, 12)),
    });
    if (!pid && searchRes.hits?.length) {
      const h = searchRes.hits.find((x) => x.project_id);
      if (h) {
        pid = h.project_id;
        resolvedVia = "query";
      }
    }
  }
  if (!pid) {
    const pm = runProjects(db, { domain: "research", includeResurface: true });
    let matchedGuides = runGuides(db, { query: String(query || "").trim(), limit: 5 }).items;
    if (!matchedGuides.length) matchedGuides = runGuides(db, { limit: 4 }).items;
    return {
      ok: true,
      mode: "workspace_overview",
      resolved_via: resolvedVia || "overview",
      project: null,
      deliverables_mode: "none",
      key_deliverables: [],
      active_claims: [],
      recent_sessions: [],
      matched_guides: matchedGuides,
      active_radar: (pm.active_radar || []).slice(0, 6),
      query_hits: searchRes ? searchRes.hits : [],
    };
  }
  const p = db.prepare("SELECT * FROM projects WHERE id = ?").get(pid);
  if (!p) return { ok: false, error: `Project not found: ${pid}` };
  const childRows = db.prepare("SELECT id, name, short_label FROM projects WHERE parent_id = ?").all(pid);
  const scopePids = [pid, ...childRows.map((c) => c.id)];
  const ph = scopePids.map(() => "?").join(",");

  const decMap = new Map();
  try {
    for (const dr of db
      .prepare(
        `SELECT d.file_id, d.review_state, d.adoption_state, d.note
         FROM file_decisions d JOIN files f ON f.id = d.file_id
         WHERE f.project_id IN (${ph}) AND COALESCE(d.source, 'user') = 'user'
         ORDER BY d.id ASC`
      )
      .all(...scopePids)) {
      decMap.set(String(dr.file_id), dr);
    }
  } catch {}

  const fCols = new Set(db.prepare("PRAGMA table_info(files)").all().map((r) => r.name));
  const revExpr = fCols.has("review_state") ? "COALESCE(review_state, 'unreviewed')" : "'unreviewed'";
  const adoptExpr = fCols.has("adoption_state") ? "COALESCE(adoption_state, 'proposed')" : "'proposed'";
  const rawDeliv = db
    .prepare(
      `SELECT id, project_id, name, rel_path, abs_path, ext, archetype, one_line_abstract, mtime_iso,
              ${revExpr} AS review_state, ${adoptExpr} AS adoption_state
       FROM files
       WHERE project_id IN (${ph}) AND is_excluded = 0
         AND ${revExpr} != 'rejected' AND ${adoptExpr} != 'withdrawn'
         AND LOWER(name) NOT LIKE 'copy of %' AND LOWER(name) NOT LIKE '%- copy%'
         AND LOWER(name) NOT LIKE '%sync-conflict%' AND LOWER(rel_path) NOT LIKE '%/%20%'
         AND LOWER(COALESCE(ext, '')) NOT IN ('.svg', '.ico', '.csv', '.tsv', '.json', '.npz', '.npy', '.log')
         AND (${revExpr} = 'verified' OR ${adoptExpr} IN ('submitted', 'published') OR is_canonical = 1)
       ORDER BY CASE WHEN ${revExpr} = 'verified' AND ${adoptExpr} IN ('submitted', 'published') THEN 0
                     WHEN ${revExpr} = 'verified' THEN 1
                     WHEN ${adoptExpr} IN ('submitted', 'published') THEN 2 ELSE 3 END ASC,
                verify_weight DESC, mtime_ns DESC
       LIMIT 24`
    )
    .all(...scopePids);

  const mapped = [];
  const seenNm = new Set();
  for (const f of rawDeliv) {
    const nmL = String(f.name || "").toLowerCase();
    if (!nmL || seenNm.has(nmL)) continue;
    seenNm.add(nmL);
    const dec = decMap.get(String(f.id));
    const isU = Boolean(dec && dec.review_state === "verified" && ["submitted", "published", "adopted"].includes(dec.adoption_state));
    const isSub = ["submitted", "published"].includes(String(f.adoption_state || ""));
    const isConf = isU || isSub;
    mapped.push({
      ref: `file:${f.id}`,
      file_id: f.id,
      name: f.name,
      rel_path: f.rel_path,
      file_uri: toFileUri(f.abs_path),
      evidence_tier: isConf ? "confirmed" : "auto_candidate",
      evidence_badge: isU ? (dec.note && /导师|老师/.test(dec.note) ? "已与导师确认" : "已确认成果") : isSub ? "正式提交定稿" : "主线候选·待确认",
      decision_note: dec?.note || null,
      one_line_abstract: f.one_line_abstract,
    });
  }
  const conf = mapped.filter((d) => d.evidence_tier === "confirmed");
  let activeClaims = [];
  if (includeClaims) {
    try {
      activeClaims = db
        .prepare(
          `SELECT id, claim_text, claim_kind, source_coord, occurred_at
           FROM research_claims WHERE project_id IN (${ph}) AND status = 'active'
           ORDER BY CASE WHEN claim_kind = 'correction' THEN 0 WHEN claim_kind = 'decision' THEN 1 ELSE 2 END,
                    COALESCE(updated_at, occurred_at, '') DESC LIMIT 12`
        )
        .all(...scopePids)
        .filter((cl) => {
          const s = String(cl.claim_text || "").trim();
          return s.length >= 6 && !/^#\s*Files mentioned by the user:/i.test(s);
        })
        .slice(0, 5);
    } catch {}
  }
  const recentSessions = db
    .prepare(
      `SELECT id, native_id, agent, title, step_count, last_modified_at, deep_link_uri
       FROM conversations WHERE project_id IN (${ph}) AND domain IN ('research', 'general')
       ORDER BY last_modified_at DESC LIMIT 5`
    )
    .all(...scopePids)
    .map((c) => ({
      ref: `conversation:${c.id}`,
      agent: c.agent,
      title: c.title,
      deep_link_uri: formatSessionUri(c.agent, c.native_id, c.deep_link_uri),
    }));

  const projGuides = runGuides(db, { projectId: pid, limit: 4 }).items;
  const qGuides = query && String(query).trim() ? runGuides(db, { query: String(query).trim(), limit: 4 }).items : [];
  const gSeen = new Set();
  const matchedGuides = [];
  for (const g of [...qGuides, ...projGuides]) {
    if (!gSeen.has(g.id)) {
      gSeen.add(g.id);
      matchedGuides.push(g);
    }
  }

  return {
    ok: true,
    mode: "project_briefing",
    resolved_via: resolvedVia,
    project: {
      id: p.id,
      name: p.name,
      status: p.status,
      summary: p.summary,
      open_loops: safeJson(p.open_loops_json, []),
    },
    deliverables_mode: conf.length > 0 ? "confirmed_only" : "canonical_candidates",
    key_deliverables: (conf.length > 0 ? conf : mapped).slice(0, Math.max(3, Math.min(limit, 8))),
    active_claims: activeClaims,
    recent_sessions: recentSessions,
    matched_guides: matchedGuides.slice(0, 5),
    query_hits: searchRes ? searchRes.hits : [],
  };
}

function runStatus(db, dbPath) {
  if (!db) {
    return { ok: false, db_path: dbPath, db_exists: false, hint: "Run reconcile to build atlas.db." };
  }
  const tables = [
    "workspaces",
    "projects",
    "files",
    "media_assets",
    "ppt_slides",
    "conversations",
    "conversation_anchors",
    "knowledge_edges",
    "hygiene_findings",
    "archive_guides",
    "search_docs",
  ];
  const counts = {};
  for (const t of tables) {
    try {
      counts[t] = db.prepare(`SELECT COUNT(*) AS c FROM ${t}`).get().c;
    } catch {
      counts[t] = 0;
    }
  }
  let schemaVersion = "unknown";
  try {
    const r = db.prepare("SELECT cursor_value FROM index_watermarks WHERE source_key = 'schema_version'").get();
    if (r) schemaVersion = r.cursor_value;
  } catch {}
  return { ok: true, db_path: dbPath, db_exists: true, schema_version: schemaVersion, counts };
}

function httpGetJson(urlStr, timeoutMs = 15000) {
  return new Promise((resolve) => {
    const u = new URL(urlStr);
    let settled = false;
    const done = (v) => {
      if (!settled) {
        settled = true;
        resolve(v);
      }
    };
    const req = http.request(
      { host: u.hostname, port: u.port || 80, path: u.pathname + u.search, method: "GET", timeout: timeoutMs },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          if (res.statusCode !== 200) return done(null);
          try {
            done(JSON.parse(Buffer.concat(chunks).toString("utf8")));
          } catch {
            done(null);
          }
        });
        res.on("error", () => done(null));
      }
    );
    req.on("timeout", () => {
      req.destroy();
      done(null);
    });
    req.on("error", () => done(null));
    req.end();
  });
}

function httpPostJson(urlStr, bodyObj, timeoutMs = 10000, extraHeaders = {}) {
  return new Promise((resolve) => {
    const u = new URL(urlStr);
    const payload = Buffer.from(JSON.stringify(bodyObj || {}), "utf8");
    let settled = false;
    const done = (v) => {
      if (!settled) {
        settled = true;
        resolve(v);
      }
    };
    const req = http.request(
      {
        host: u.hostname,
        port: u.port || 80,
        path: u.pathname + u.search,
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": payload.length, ...extraHeaders },
        timeout: timeoutMs,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          if (res.statusCode < 200 || res.statusCode >= 300) return done(null);
          try {
            done(JSON.parse(Buffer.concat(chunks).toString("utf8")));
          } catch {
            done(null);
          }
        });
        res.on("error", () => done(null));
      }
    );
    req.on("timeout", () => {
      req.destroy();
      done(null);
    });
    req.on("error", () => done(null));
    req.write(payload);
    req.end();
  });
}

function httpRequestJsonDetailed(method, urlStr, bodyObj = null, extraHeaders = {}, timeoutMs = 15000) {
  return new Promise((resolve) => {
    const u = new URL(urlStr);
    const hasBody = bodyObj != null && method !== "GET" && method !== "HEAD";
    const payload = hasBody ? Buffer.from(JSON.stringify(bodyObj), "utf8") : null;
    let settled = false;
    const done = (v) => {
      if (!settled) {
        settled = true;
        resolve(v);
      }
    };
    const headers = { ...extraHeaders };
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
          let parsed = null;
          try {
            parsed = text.trim() ? JSON.parse(text) : {};
          } catch {}
          done({
            ok: res.statusCode >= 200 && res.statusCode < 300,
            status: res.statusCode || 0,
            data: parsed,
            rawText: text.slice(0, 400),
          });
        });
        res.on("error", (e) => done({ ok: false, status: 0, data: null, error: String(e?.message || e) }));
      }
    );
    req.on("timeout", () => {
      req.destroy();
      done({ ok: false, status: 0, data: null, error: "Request timed out" });
    });
    req.on("error", (e) => done({ ok: false, status: 0, data: null, error: String(e?.message || e) }));
    if (payload) req.write(payload);
    req.end();
  });
}

function delegatePythonCliDetailed(pyArgs, { timeoutMs = 180_000, dbPath = null } = {}) {
  const pyExe =
    process.platform === "win32"
      ? path.join(DEFAULT_REPO_ROOT, "backend", ".venv", "Scripts", "python.exe")
      : path.join(DEFAULT_REPO_ROOT, "backend", ".venv", "bin", "python");
  if (!fs.existsSync(pyExe)) {
    return { status: 1, data: { ok: false, error: `Isolated Python runtime not found at ${pyExe}` } };
  }
  const env = { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };
  if (dbPath) env.RESEARCH_ATLAS_DB = dbPath;
  const opts = {
    cwd: path.join(DEFAULT_REPO_ROOT, "backend"),
    env,
    encoding: "utf8",
    windowsHide: true,
  };
  if (timeoutMs > 0) opts.timeout = timeoutMs;
  const res = spawnSync(pyExe, ["-m", "research_atlas.cli", ...pyArgs], opts);
  if (res.error) {
    return { status: 1, data: { ok: false, error: String(res.error.message || res.error) } };
  }
  const stdout = (res.stdout || "").trim();
  if (stdout) {
    try {
      return { status: res.status ?? 0, data: JSON.parse(stdout) };
    } catch {
      return {
        status: res.status ?? 1,
        data: { ok: res.status === 0, stdout, stderr: (res.stderr || "").trim() },
      };
    }
  }
  return {
    status: res.status ?? 1,
    data: { ok: res.status === 0, exit_code: res.status, stderr: (res.stderr || "").trim() },
  };
}

function delegatePythonCli(pyArgs, opts = {}) {
  return delegatePythonCliDetailed(pyArgs, opts).data;
}

const BOOLEAN_FLAGS = new Set([
  "pretty",
  "full",
  "no-media",
  "export-map",
  "pinned",
  "with-content",
  "with-toc",
  "with-mineru-parse",
  "compact",
  "include-duplicates",
  "include-refs",
  "no-rerank",
  "full-chunk",
  "no-embed",
  "no-claims",
  "regex",
  "gpu",
  "needs-gpu",
  "heartbeat",
  "pin",
  "unpin",
  "verify",
  "verified",
  "unverify",
  "archive",
  "archived",
  "unarchive",
  "is-pinned",
  "is-verified",
  "is-archived",
  "include-archived",
  "no-archived",
  "include-process",
  "force",
]);

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const tok = argv[i];
    if (tok.startsWith("--")) {
      const body = tok.slice(2);
      const eqIdx = body.indexOf("=");
      if (eqIdx !== -1) {
        const key = body.slice(0, eqIdx);
        const val = body.slice(eqIdx + 1);
        flags[key] = val;
        continue;
      }
      const key = body;
      const next = argv[i + 1];
      if (BOOLEAN_FLAGS.has(key)) {
        if (next === "true" || next === "false") {
          flags[key] = next === "true";
          i++;
        } else {
          flags[key] = true;
        }
      } else if (next !== undefined && !next.startsWith("--")) {
        flags[key] = next;
        i++;
      } else {
        flags[key] = true;
      }
    } else {
      positional.push(tok);
    }
  }
  return { positional, flags };
}

function numFlag(val) {
  if (val === undefined || val === null || val === "" || typeof val === "boolean") return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

function intFlag(val) {
  const n = numFlag(val);
  return n !== null ? Math.trunc(n) : null;
}

function boolFlag(val) {
  if (val === true) return true;
  if (typeof val === "string") return val.toLowerCase() === "true" || val === "1";
  return false;
}

function optBoolFlag(val) {
  if (val === undefined || val === null) return undefined;
  if (typeof val === "boolean") return val;
  const s = String(val).trim().toLowerCase();
  if (s === "true" || s === "1" || s === "yes") return true;
  if (s === "false" || s === "0" || s === "no") return false;
  return undefined;
}

function resolveToggleFlag(flags, posNames, negName) {
  for (const name of posNames) {
    if (name in flags) {
      const v = optBoolFlag(flags[name]);
      if (v !== undefined) return v;
    }
  }
  if (negName && negName in flags) {
    const v = optBoolFlag(flags[negName]);
    if (v === true) return false;
    if (v === false) return true;
  }
  return undefined;
}

function csvListFlag(val) {
  if (typeof val !== "string") return null;
  return val
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function isApiClientError(resp) {
  if (!resp || resp.ok) return false;
  if (![400, 404, 409, 422].includes(resp.status)) return false;
  if (!resp.data || typeof resp.data !== "object") return false;
  if (resp.status === 404 && resp.data.detail === "Not Found" && !("ok" in resp.data)) {
    return false;
  }
  return true;
}

function printJson(obj, pretty) {
  process.stdout.write(JSON.stringify(obj, null, pretty ? 2 : 0) + "\n");
}

async function main() {
  const { positional, flags } = parseArgs(process.argv.slice(2));
  const cmd = positional[0] || "help";
  const pretty = Boolean(flags.pretty);
  const dbPath = getDbPath(typeof flags.db === "string" ? flags.db : null);

  if (cmd === "help" || cmd === "--help" || cmd === "-h") {
    printJson(
      {
        usage: "node --no-warnings atlas-ctl.mjs <command> [args] [--db <path>] [--pretty]",
        commands: [
          "context [--project <id>] [--path <dir>] [--query <text>] [--limit 6]",
          "search <query> [--mode local|deepseek] [--modality all|doc|code|slide|media|session|data|project] [--project <id>] [--domain all|research|general] [--limit 15]",
          "locate <query> [--agent all|antigravity|codex] [--project <id>] [--domain all|research|general] [--limit 10]",
          "projects [project_id] [--domain all|research|general] [--status <status>] [--include-resurface]",
          "entries-list <project_id> (alias: entries list) [--no-archived] [--include-process]",
          "entries-upsert <project_id> --title \"...\" (alias: entries upsert) [--entry-key <key>] [--summary \"...\"] [--kind workstream|deliverable|manual|dataset|session_group] [--file-ids id1,id2] [--session-ids s1,s2] [--human-note \"...\"] [--pin|--unpin] [--verify|--unverify] [--archive] [--origin agent|human] [--force]",
          "entries-update <project_id> <entry_id> (alias: entries update|patch) [--title \"...\"] [--summary \"...\"] [--human-note \"...\"] [--pin|--unpin] [--verify|--unverify] [--archive|--unarchive] [--add-file-ids id1,id2] [--remove-file-ids id1,id2] [--origin agent|human] [--force]",
          "entries-merge <project_id> --target <entry_id> --sources <id1,id2> (alias: entries merge) [--title \"...\"] [--summary \"...\"] [--origin agent|human]",
          "entries-reset <project_id> <entry_id> (alias: entries reset)",
          "entries-prompt <project_id> (alias: entries prompt)",
          "media [query] [--modality all|sem|tem|fib|om|ebsd|plot|figure|cad] [--project <id>] [--limit 20]",
          "timeline <session_id> [--around <int>] [--window 5]",
          "detail <ref...>   (file:<id>, slide:<id>, media:<id>, anchor:<id>, conversation:<id>, project:<id>, guide:<id>)",
          "guides [query] [--category all|remote_compute|workflow|instrument_sop|troubleshooting|research_summary] [--project <id>] [--session <id>] [--with-content] [--limit 20]",
          "save-guide [--title \"...\"] [--category ...] [--summary \"...\"] [--triggers \"k1,k2\"] [--file <path>] [--content \"...\"] [--content-file <path>] [--session <id>] [--project <id>] [--pinned]",
          "compute-status",
          "compute-recommend --type <batch_short_sweep|multithreaded_short|medium_1_3h|medium_3_6h|long_single_thread|gpu_mlip> [--hours H] [--tasks N] [--gpu]",
          "compute-claim --title \"...\" --target <desktop_cpu|desktop_gpu|remote_cpu|hpc_cluster> [--cores N] [--p-cores P0,P2] [--hpc-partition <partition>] [--hpc-quota-mb M] [--budget-hours H] [--max-eta-multiplier 2.0] [--progress-file <path>] [--workdir <dir>] [--pid N] [--ttl-hours 12] [--session <id>] [--subagent-id <id>] [--project <id>] [--note \"...\"]",
          "compute-update <job_id> [--status running|completed|failed] [--pct P] [--eta-hours H] [--message \"...\"] [--progress-file <path>] [--pid N] [--heartbeat] [--ttl-hours H] [--note \"...\"]",
          "compute-release <job_id> [--status completed|cancelled|failed] [--message \"...\"]",
          "compute-watch <job_id> [--budget-hours H] [--max-eta-multiplier 2.0] [--progress-file <path>] [--poll 3] [--timeout 3600]",
          "papers [query] [--collection <name>] [--year-from Y] [--year-to Y] [--doc-type paper|preprint|book|thesis|draft|media] [--compact] [--include-duplicates]",
          "abstracts <key...> [--with-toc] [--max-abstract-chars 1200]",
          "read-paper <key> [--section toc|<heading>] [--offset 0] [--max-chars 7500] [--with-toc]",
          "figures <key...> [--kind all|chart|image|table] [--index N] [--with-mineru-parse]",
          "vsearch <query> [--top-k 10] [--keys k1,k2] [--max-per-paper 2] [--snippet-chars 450] [--full-chunk] [--include-refs] [--no-rerank]",
          "paper-grep <pattern> [--regex] [--keys k1,k2] [--max-per-paper 3] [--limit 25]",
          "paper-maintain [status|sync|bootstrap_dsh|refresh] [--parser auto|pymupdf|mineru] [--no-embed] [--limit N]",
          "status",
          "reconcile [--full] [--no-media] [--export-map]",
          "deepseek <query> [--modality all] [--project <id>] [--limit 15]",
        ],
      },
      true
    );
    return;
  }

  if (cmd === "reconcile") {
    const pyArgs = ["reconcile", "--json"];
    if (flags.full) pyArgs.push("--full");
    if (flags["no-media"]) pyArgs.push("--no-media");
    if (flags["export-map"]) pyArgs.push("--export-map");
    if (typeof flags.db === "string") pyArgs.push("--db", dbPath);
    printJson(delegatePythonCli(pyArgs), pretty);
    return;
  }

  if (cmd === "save-guide") {
    let contentMd = typeof flags.content === "string" ? flags.content : null;
    if (typeof flags["content-file"] === "string" && fs.existsSync(flags["content-file"])) {
      contentMd = fs.readFileSync(flags["content-file"], "utf8");
    }
    const payload = {
      title: typeof flags.title === "string" ? flags.title : null,
      summary: typeof flags.summary === "string" ? flags.summary : null,
      category: typeof flags.category === "string" ? flags.category : null,
      triggers: typeof flags.triggers === "string" ? flags.triggers : null,
      file_path: typeof flags.file === "string" ? flags.file : null,
      content_md: contentMd,
      source_session: typeof flags.session === "string" ? flags.session : null,
      source_step: flags.step !== undefined ? Number(flags.step) : null,
      project_id: typeof flags.project === "string" ? flags.project : null,
      pinned: Boolean(flags.pinned),
    };
    const hasOverride = Boolean(typeof flags.db === "string" || process.env.RESEARCH_ATLAS_DB || process.env.RESEARCH_ATLAS_HOME);
    const apiResp = hasOverride ? null : await httpPostJson(`${API_URL}/api/guides`, payload, 8000);
    if (apiResp && apiResp.ok) {
      printJson(apiResp, pretty);
      return;
    }
    const pyArgs = ["guides", "--action", "save"];
    if (payload.title) pyArgs.push("--title", payload.title);
    if (payload.summary) pyArgs.push("--summary", payload.summary);
    if (payload.category) pyArgs.push("--category", payload.category);
    if (payload.triggers) pyArgs.push("--triggers", payload.triggers);
    if (payload.file_path) pyArgs.push("--file", payload.file_path);
    if (typeof flags["content-file"] === "string") pyArgs.push("--content-file", flags["content-file"]);
    else if (payload.content_md != null) pyArgs.push("--content", payload.content_md);
    if (payload.source_session) pyArgs.push("--session", payload.source_session);
    if (payload.source_step != null && Number.isFinite(payload.source_step)) pyArgs.push("--step", String(payload.source_step));
    if (payload.project_id) pyArgs.push("--project", payload.project_id);
    if (payload.pinned) pyArgs.push("--pinned");
    if (typeof flags.db === "string") pyArgs.push("--db", dbPath);
    printJson(delegatePythonCli(pyArgs), pretty);
    return;
  }

  if (
    cmd === "entries" ||
    cmd === "entries-list" ||
    cmd === "entries-upsert" ||
    cmd === "entries-update" ||
    cmd === "entries-patch" ||
    cmd === "entries-merge" ||
    cmd === "entries-reset" ||
    cmd === "entries-prompt"
  ) {
    let entriesAction = cmd === "entries" ? String(positional[1] || "").trim().toLowerCase() : cmd.slice("entries-".length);
    const entriesPos = cmd === "entries" ? positional.slice(2) : positional.slice(1);
    if (entriesAction === "patch") entriesAction = "update";

    if (!entriesAction || entriesAction === "help" || entriesAction === "--help" || entriesAction === "-h") {
      printJson(
        {
          ok: Boolean(entriesAction),
          usage: "node --no-warnings atlas-ctl.mjs entries <list|upsert|update|merge|reset|prompt> ...",
          aliases: ["entries-list", "entries-upsert", "entries-update", "entries-merge", "entries-reset", "entries-prompt"],
        },
        pretty
      );
      if (!entriesAction) process.exitCode = 1;
      return;
    }

    const hasExplicitDb = typeof flags.db === "string";
    const hasDbOverride = Boolean(
      hasExplicitDb || process.env.RESEARCH_ATLAS_DB || process.env.RESEARCH_ATLAS_HOME
    );
    const dbArg = hasExplicitDb ? dbPath : process.env.RESEARCH_ATLAS_DB ? dbPath : null;

    const rawOrigin = typeof flags.origin === "string" ? flags.origin.trim().toLowerCase() : "agent";
    if (!["agent", "human", "auto"].includes(rawOrigin)) {
      printJson({ ok: false, error: `Invalid --origin '${rawOrigin}'; expected agent, human, or auto.` }, pretty);
      process.exitCode = 1;
      return;
    }

    const emitApiError = (resp) => {
      const out = "ok" in resp.data ? resp.data : { ok: false, status: resp.status, ...resp.data };
      printJson(out, pretty);
      process.exitCode = 1;
    };

    if (entriesAction === "list") {
      const projectId = String(entriesPos[0] || (typeof flags.project === "string" ? flags.project : "")).trim();
      if (!projectId) {
        printJson({ ok: false, error: "entries-list requires <project_id>." }, pretty);
        process.exitCode = 1;
        return;
      }
      const includeArchived = resolveToggleFlag(flags, ["include-archived"], "no-archived");
      const includeProcess = boolFlag(flags["include-process"]);
      if (!hasDbOverride) {
        const qs = new URLSearchParams();
        if (includeArchived !== undefined) qs.set("include_archived", String(includeArchived));
        if (includeProcess) qs.set("include_process", "true");
        const suffix = qs.toString() ? `?${qs.toString()}` : "";
        const resp = await httpRequestJsonDetailed(
          "GET",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries${suffix}`,
          null,
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }
      const pyArgs = ["entries", "list", projectId];
      if (includeArchived === false) pyArgs.push("--no-archived");
      if (includeProcess) pyArgs.push("--include-process");
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (entriesAction === "upsert") {
      const projectId = String(entriesPos[0] || (typeof flags.project === "string" ? flags.project : "")).trim();
      const title = typeof flags.title === "string" ? flags.title.trim() : "";
      if (!projectId || !title) {
        printJson({ ok: false, error: "entries-upsert requires <project_id> and --title." }, pretty);
        process.exitCode = 1;
        return;
      }
      const entryKey = String(
        typeof flags["entry-key"] === "string"
          ? flags["entry-key"]
          : typeof flags.key === "string"
            ? flags.key
            : ""
      ).trim();
      const summary = typeof flags.summary === "string" ? flags.summary : null;
      const kind = typeof flags.kind === "string" ? flags.kind.trim() : "";
      const fileIds = csvListFlag(flags["file-ids"]);
      const sessionIds = csvListFlag(flags["session-ids"]);
      const humanNote =
        typeof flags["human-note"] === "string"
          ? flags["human-note"]
          : typeof flags.note === "string"
            ? flags.note
            : null;
      const isPinned = resolveToggleFlag(flags, ["pin", "pinned", "is-pinned"], "unpin");
      const isVerified = resolveToggleFlag(flags, ["verify", "verified", "is-verified"], "unverify");
      const isArchived = resolveToggleFlag(flags, ["archive", "archived", "is-archived"], "unarchive");
      const force = boolFlag(flags.force);

      const payload = { title, origin: rawOrigin };
      if (entryKey) payload.entry_key = entryKey;
      if (summary !== null) payload.summary = summary;
      if (kind) payload.kind = kind;
      if (fileIds !== null) payload.file_ids = fileIds;
      if (sessionIds !== null) payload.session_ids = sessionIds;
      if (humanNote !== null) payload.human_note = humanNote;
      if (isPinned !== undefined) payload.is_pinned = isPinned;
      if (isVerified !== undefined) payload.is_verified = isVerified;
      if (isArchived !== undefined) payload.is_archived = isArchived;
      if (force) payload.force = true;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "POST",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries`,
          payload,
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }

      const pyArgs = ["entries", "upsert", projectId, "--title", title, "--origin", rawOrigin];
      if (entryKey) pyArgs.push("--entry-key", entryKey);
      if (summary !== null) pyArgs.push("--summary", summary);
      if (kind) pyArgs.push("--kind", kind);
      if (fileIds !== null && fileIds.length) pyArgs.push("--file-ids", fileIds.join(","));
      if (sessionIds !== null && sessionIds.length) pyArgs.push("--session-ids", sessionIds.join(","));
      if (humanNote !== null) pyArgs.push("--note", humanNote);
      if (isPinned === true) pyArgs.push("--pin");
      if (isVerified === true) pyArgs.push("--verify");
      if (isArchived === true) pyArgs.push("--archive");
      if (force) pyArgs.push("--force");
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (entriesAction === "update") {
      const explicitProj = typeof flags.project === "string" ? flags.project.trim() : "";
      const explicitEntry =
        typeof flags["entry-id"] === "string"
          ? flags["entry-id"].trim()
          : typeof flags.entry === "string"
            ? flags.entry.trim()
            : "";
      let projectId = "";
      let entryId = "";
      if (explicitProj && !explicitEntry && entriesPos.length === 1) {
        projectId = explicitProj;
        entryId = String(entriesPos[0] || "").trim();
      } else {
        projectId = String(entriesPos[0] || explicitProj).trim();
        entryId = String(entriesPos[1] || explicitEntry).trim();
      }
      if (!projectId || !entryId) {
        printJson({ ok: false, error: "entries-update requires <project_id> and <entry_id>." }, pretty);
        process.exitCode = 1;
        return;
      }

      const title = typeof flags.title === "string" ? flags.title.trim() : "";
      const summary = typeof flags.summary === "string" ? flags.summary : null;
      const kind = typeof flags.kind === "string" ? flags.kind.trim() : "";
      const humanNote =
        typeof flags["human-note"] === "string"
          ? flags["human-note"]
          : typeof flags.note === "string"
            ? flags.note
            : null;
      const isPinned = resolveToggleFlag(flags, ["pin", "pinned", "is-pinned"], "unpin");
      const isVerified = resolveToggleFlag(flags, ["verify", "verified", "is-verified"], "unverify");
      const isArchived = resolveToggleFlag(flags, ["archive", "archived", "is-archived"], "unarchive");
      const addFileIds = csvListFlag(flags["add-file-ids"] ?? flags["file-ids"]);
      const removeFileIds = csvListFlag(flags["remove-file-ids"]);
      const addSessionIds = csvListFlag(flags["add-session-ids"] ?? flags["session-ids"]);
      const removeSessionIds = csvListFlag(flags["remove-session-ids"]);
      const force = boolFlag(flags.force);

      const payload = { origin: rawOrigin };
      if (title) payload.title = title;
      if (summary !== null) payload.summary = summary;
      if (kind) payload.kind = kind;
      if (humanNote !== null) payload.human_note = humanNote;
      if (isPinned !== undefined) payload.is_pinned = isPinned;
      if (isVerified !== undefined) payload.is_verified = isVerified;
      if (isArchived !== undefined) payload.is_archived = isArchived;
      if (addFileIds !== null && addFileIds.length) payload.add_file_ids = addFileIds;
      if (removeFileIds !== null && removeFileIds.length) payload.remove_file_ids = removeFileIds;
      if (addSessionIds !== null && addSessionIds.length) payload.add_session_ids = addSessionIds;
      if (removeSessionIds !== null && removeSessionIds.length) payload.remove_session_ids = removeSessionIds;
      if (force) payload.force = true;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "PATCH",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries/${encodeURIComponent(entryId)}`,
          payload,
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }

      const pyArgs = ["entries", "patch", projectId, "--entry-id", entryId, "--origin", rawOrigin];
      if (title) pyArgs.push("--title", title);
      if (summary !== null) pyArgs.push("--summary", summary);
      if (kind) pyArgs.push("--kind", kind);
      if (humanNote !== null) pyArgs.push("--note", humanNote);
      if (isPinned === true) pyArgs.push("--pin");
      if (isVerified === true) pyArgs.push("--verify");
      if (isArchived === true) pyArgs.push("--archive");
      if (addFileIds !== null && addFileIds.length) pyArgs.push("--file-ids", addFileIds.join(","));
      if (addSessionIds !== null && addSessionIds.length) pyArgs.push("--session-ids", addSessionIds.join(","));
      if (force) pyArgs.push("--force");
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (entriesAction === "merge") {
      const projectId = String(entriesPos[0] || (typeof flags.project === "string" ? flags.project : "")).trim();
      const targetId = String(
        typeof flags.target === "string"
          ? flags.target
          : typeof flags["target-entry-id"] === "string"
            ? flags["target-entry-id"]
            : ""
      ).trim();
      const sourceIds = csvListFlag(flags.sources ?? flags["source-ids"] ?? flags["source-entry-ids"]);
      if (!projectId || !targetId || !sourceIds || !sourceIds.length) {
        printJson(
          { ok: false, error: "entries-merge requires <project_id>, --target <entry_id>, and --sources <id1,id2>." },
          pretty
        );
        process.exitCode = 1;
        return;
      }
      const title = typeof flags.title === "string" ? flags.title.trim() : "";
      const summary = typeof flags.summary === "string" ? flags.summary : null;

      const payload = {
        source_entry_ids: sourceIds,
        target_entry_id: targetId,
        origin: rawOrigin,
      };
      if (title) payload.title = title;
      if (summary !== null) payload.summary = summary;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "POST",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries/merge`,
          payload,
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }

      const pyArgs = [
        "entries",
        "merge",
        projectId,
        "--target",
        targetId,
        "--sources",
        sourceIds.join(","),
        "--origin",
        rawOrigin,
      ];
      if (title) pyArgs.push("--title", title);
      if (summary !== null) pyArgs.push("--summary", summary);
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (entriesAction === "reset") {
      const explicitProj = typeof flags.project === "string" ? flags.project.trim() : "";
      const explicitEntry =
        typeof flags["entry-id"] === "string"
          ? flags["entry-id"].trim()
          : typeof flags.entry === "string"
            ? flags.entry.trim()
            : "";
      let projectId = "";
      let entryId = "";
      if (explicitProj && !explicitEntry && entriesPos.length === 1) {
        projectId = explicitProj;
        entryId = String(entriesPos[0] || "").trim();
      } else {
        projectId = String(entriesPos[0] || explicitProj).trim();
        entryId = String(entriesPos[1] || explicitEntry).trim();
      }
      if (!projectId || !entryId) {
        printJson({ ok: false, error: "entries-reset requires <project_id> and <entry_id>." }, pretty);
        process.exitCode = 1;
        return;
      }
      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "POST",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries/${encodeURIComponent(entryId)}/reset`,
          {},
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }
      const pyArgs = ["entries", "reset", projectId, "--entry-id", entryId];
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (entriesAction === "prompt") {
      const projectId = String(entriesPos[0] || (typeof flags.project === "string" ? flags.project : "")).trim();
      if (!projectId) {
        printJson({ ok: false, error: "entries-prompt requires <project_id>." }, pretty);
        process.exitCode = 1;
        return;
      }
      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "GET",
          `${API_URL}/api/projects/${encodeURIComponent(projectId)}/entries/agent-prompt`,
          null,
          {},
          10000
        );
        if (resp.ok && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          return;
        }
        if (isApiClientError(resp)) {
          emitApiError(resp);
          return;
        }
      }
      const pyArgs = ["entries", "prompt", projectId];
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    printJson(
      {
        ok: false,
        error: `Unknown entries action: ${entriesAction}. Expected list, upsert, update, merge, reset, or prompt.`,
      },
      pretty
    );
    process.exitCode = 1;
    return;
  }

  if (
    cmd === "compute-status" ||
    cmd === "compute-recommend" ||
    cmd === "compute-claim" ||
    cmd === "compute-update" ||
    cmd === "compute-release" ||
    cmd === "compute-watch"
  ) {
    const hasExplicitDb = typeof flags.db === "string";
    const hasDbOverride = Boolean(
      hasExplicitDb || process.env.RESEARCH_ATLAS_DB || process.env.RESEARCH_ATLAS_HOME
    );
    const dbArg = hasExplicitDb ? dbPath : process.env.RESEARCH_ATLAS_DB ? dbPath : null;

    if (cmd === "compute-status") {
      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed("GET", `${API_URL}/api/compute/overview`, null, {}, 8000);
        if (resp.ok && resp.data && resp.data.ok) {
          printJson(resp.data, pretty);
          return;
        }
      }
      const pyArgs = ["compute", "status"];
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (cmd === "compute-recommend") {
      const workloadType = String(
        typeof flags.type === "string"
          ? flags.type
          : typeof flags["workload-type"] === "string"
            ? flags["workload-type"]
            : positional[1] || "long_single_thread"
      ).trim();
      const hours = numFlag(flags.hours ?? flags["estimated-hours"]);
      const tasks = intFlag(flags.tasks ?? flags["parallel-tasks"]);
      const needsGpu = boolFlag(flags.gpu ?? flags["needs-gpu"]);
      const payload = { workload_type: workloadType, needs_gpu: needsGpu };
      if (hours != null) payload.estimated_hours = hours;
      if (tasks != null) payload.parallel_tasks = tasks;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed("POST", `${API_URL}/api/compute/recommend`, payload, {}, 8000);
        if (resp.ok && resp.data && resp.data.ok) {
          printJson(resp.data, pretty);
          return;
        }
        if ((resp.status === 400 || resp.status === 422) && resp.data && "ok" in resp.data) {
          printJson(resp.data, pretty);
          process.exitCode = 1;
          return;
        }
      }
      const pyArgs = ["compute", "recommend", "--type", workloadType];
      if (hours != null) pyArgs.push("--hours", String(hours));
      if (tasks != null) pyArgs.push("--tasks", String(tasks));
      if (needsGpu) pyArgs.push("--gpu");
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (cmd === "compute-claim") {
      const title = typeof flags.title === "string" ? flags.title.trim() : "";
      const target = typeof flags.target === "string" ? flags.target.trim() : "";
      if (!title || !target) {
        printJson(
          {
            ok: false,
            error: "compute-claim requires --title and --target (desktop_cpu|desktop_gpu|remote_cpu|hpc_cluster).",
          },
          pretty
        );
        process.exitCode = 1;
        return;
      }
      const cores = intFlag(flags.cores);
      const pCoresStr = typeof flags["p-cores"] === "string" ? flags["p-cores"].trim() : "";
      const pCoresList = pCoresStr
        ? pCoresStr.split(",").map((s) => s.trim()).filter(Boolean)
        : null;
      const hpcPartition = typeof flags["hpc-partition"] === "string" ? flags["hpc-partition"].trim() : "";
      const hpcQuotaMb = numFlag(flags["hpc-quota-mb"]);
      const budgetHours = numFlag(flags["budget-hours"]);
      const maxEtaMult = numFlag(flags["max-eta-multiplier"] ?? flags.multiplier);
      const progressFile = typeof flags["progress-file"] === "string" ? flags["progress-file"].trim() : "";
      const workdir = typeof flags.workdir === "string" ? flags.workdir.trim() : "";
      const pid = intFlag(flags.pid);
      const ttlHours = numFlag(flags["ttl-hours"]);
      const jobId = typeof flags["job-id"] === "string" ? flags["job-id"].trim() : "";
      const sessionId = typeof flags.session === "string" ? flags.session.trim() : "";
      const subagentId = typeof flags["subagent-id"] === "string" ? flags["subagent-id"].trim() : "";
      const projectId = typeof flags.project === "string" ? flags.project.trim() : "";
      const note = typeof flags.note === "string" ? flags.note.trim() : "";

      const payload = { title, target };
      if (jobId) payload.job_id = jobId;
      if (cores != null) payload.cores = cores;
      if (pCoresList && pCoresList.length) payload.p_cores = pCoresList;
      if (hpcPartition) payload.hpc_partition = hpcPartition;
      if (hpcQuotaMb != null) payload.hpc_quota_mb = hpcQuotaMb;
      if (budgetHours != null) payload.budget_hours = budgetHours;
      if (maxEtaMult != null) payload.max_eta_multiplier = maxEtaMult;
      if (progressFile) payload.progress_file = progressFile;
      if (workdir) payload.workdir = workdir;
      if (pid != null) payload.pid = pid;
      if (ttlHours != null) payload.ttl_hours = ttlHours;
      if (sessionId) payload.session_id = sessionId;
      if (subagentId) payload.subagent_id = subagentId;
      if (projectId) payload.project_id = projectId;
      if (note) payload.note = note;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed("POST", `${API_URL}/api/compute/jobs`, payload, {}, 10000);
        if (resp.ok && resp.data) {
          printJson(resp.data, pretty);
          return;
        }
        if (resp.status === 409 && resp.data && typeof resp.data === "object") {
          printJson(resp.data, pretty);
          process.exitCode = resp.data.conflict ? 2 : 1;
          return;
        }
        if ((resp.status === 400 || resp.status === 422) && resp.data && "ok" in resp.data) {
          printJson(resp.data, pretty);
          process.exitCode = 1;
          return;
        }
      }

      const pyArgs = ["compute", "claim", "--title", title, "--target", target];
      if (jobId) pyArgs.push("--job-id", jobId);
      if (cores != null) pyArgs.push("--cores", String(cores));
      if (pCoresList && pCoresList.length) pyArgs.push("--p-cores", pCoresList.join(","));
      if (hpcPartition) pyArgs.push("--hpc-partition", hpcPartition);
      if (hpcQuotaMb != null) pyArgs.push("--hpc-quota-mb", String(hpcQuotaMb));
      if (budgetHours != null) pyArgs.push("--budget-hours", String(budgetHours));
      if (maxEtaMult != null) pyArgs.push("--max-eta-multiplier", String(maxEtaMult));
      if (progressFile) pyArgs.push("--progress-file", progressFile);
      if (workdir) pyArgs.push("--workdir", workdir);
      if (pid != null) pyArgs.push("--pid", String(pid));
      if (ttlHours != null) pyArgs.push("--ttl-hours", String(ttlHours));
      if (sessionId) pyArgs.push("--session", sessionId);
      if (subagentId) pyArgs.push("--subagent-id", subagentId);
      if (projectId) pyArgs.push("--project", projectId);
      if (note) pyArgs.push("--note", note);
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.data?.conflict) process.exitCode = 2;
      else if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (cmd === "compute-update") {
      const jobId = String(positional[1] || (typeof flags["job-id"] === "string" ? flags["job-id"] : "")).trim();
      if (!jobId) {
        printJson({ ok: false, error: "compute-update requires <job_id>." }, pretty);
        process.exitCode = 1;
        return;
      }
      const status = typeof flags.status === "string" ? flags.status.trim() : "";
      const pct = numFlag(flags.pct);
      const etaHours = numFlag(flags["eta-hours"]);
      const message = typeof flags.message === "string" ? flags.message : "";
      const progressFile = typeof flags["progress-file"] === "string" ? flags["progress-file"].trim() : "";
      const pid = intFlag(flags.pid);
      const heartbeat = boolFlag(flags.heartbeat);
      const ttlHours = numFlag(flags["ttl-hours"]);
      const note = typeof flags.note === "string" ? flags.note : "";

      const payload = {};
      if (status) payload.status = status;
      if (pct != null) payload.pct = pct;
      if (etaHours != null) payload.eta_hours = etaHours;
      if (message) payload.message = message;
      if (progressFile) payload.progress_file = progressFile;
      if (pid != null) payload.pid = pid;
      if (heartbeat) payload.heartbeat = true;
      if (ttlHours != null) payload.ttl_hours = ttlHours;
      if (note) payload.note = note;

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "PATCH",
          `${API_URL}/api/compute/jobs/${encodeURIComponent(jobId)}`,
          payload,
          {},
          8000
        );
        if (resp.ok && resp.data) {
          printJson(resp.data, pretty);
          return;
        }
        if ((resp.status === 400 || resp.status === 404 || resp.status === 409 || resp.status === 422) && resp.data && "ok" in resp.data) {
          printJson(resp.data, pretty);
          process.exitCode = 1;
          return;
        }
      }

      const pyArgs = ["compute", "update", jobId];
      if (status) pyArgs.push("--status", status);
      if (pct != null) pyArgs.push("--pct", String(pct));
      if (etaHours != null) pyArgs.push("--eta-hours", String(etaHours));
      if (message) pyArgs.push("--message", message);
      if (progressFile) pyArgs.push("--progress-file", progressFile);
      if (pid != null) pyArgs.push("--pid", String(pid));
      if (heartbeat) pyArgs.push("--heartbeat");
      if (ttlHours != null) pyArgs.push("--ttl-hours", String(ttlHours));
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    if (cmd === "compute-release") {
      const jobId = String(positional[1] || (typeof flags["job-id"] === "string" ? flags["job-id"] : "")).trim();
      if (!jobId) {
        printJson({ ok: false, error: "compute-release requires <job_id>." }, pretty);
        process.exitCode = 1;
        return;
      }
      const status = typeof flags.status === "string" ? flags.status.trim() : "completed";
      const message = typeof flags.message === "string" ? flags.message : "";
      const payload = { status, message };

      if (!hasDbOverride) {
        const resp = await httpRequestJsonDetailed(
          "POST",
          `${API_URL}/api/compute/jobs/${encodeURIComponent(jobId)}/release`,
          payload,
          {},
          8000
        );
        if (resp.ok && resp.data) {
          printJson(resp.data, pretty);
          return;
        }
        if ((resp.status === 400 || resp.status === 404 || resp.status === 409 || resp.status === 422) && resp.data && "ok" in resp.data) {
          printJson(resp.data, pretty);
          process.exitCode = 1;
          return;
        }
      }

      const pyArgs = ["compute", "release", jobId, "--status", status];
      if (message) pyArgs.push("--message", message);
      if (hasExplicitDb) pyArgs.push("--db", dbPath);
      const res = delegatePythonCliDetailed(pyArgs, { dbPath: dbArg });
      printJson(res.data, pretty);
      if (res.status !== 0) process.exitCode = res.status;
      return;
    }

    // cmd === "compute-watch" — zero-token blocking watchdog via local Python CLI
    const jobId = String(positional[1] || (typeof flags["job-id"] === "string" ? flags["job-id"] : "")).trim();
    if (!jobId) {
      printJson({ ok: false, error: "compute-watch requires <job_id>." }, pretty);
      process.exitCode = 1;
      return;
    }
    const budgetHours = numFlag(flags["budget-hours"]);
    const maxEtaMult = numFlag(flags["max-eta-multiplier"] ?? flags.multiplier);
    const progressFile = typeof flags["progress-file"] === "string" ? flags["progress-file"].trim() : "";
    const poll = numFlag(flags.poll);
    const timeoutSec = numFlag(flags.timeout);
    const pyArgs = ["compute", "watch", jobId];
    if (budgetHours != null) pyArgs.push("--budget-hours", String(budgetHours));
    if (maxEtaMult != null) pyArgs.push("--max-eta-multiplier", String(maxEtaMult));
    if (progressFile) pyArgs.push("--progress-file", progressFile);
    if (poll != null) pyArgs.push("--poll", String(poll));
    if (timeoutSec != null) pyArgs.push("--timeout", String(timeoutSec));
    if (hasExplicitDb) pyArgs.push("--db", dbPath);
    const spawnTimeoutMs =
      timeoutSec != null && timeoutSec > 0 ? Math.max(60_000, Math.ceil((timeoutSec + 60) * 1000)) : 3_720_000;
    const res = delegatePythonCliDetailed(pyArgs, { timeoutMs: spawnTimeoutMs, dbPath: dbArg });
    printJson(res.data, pretty);
    if (res.status !== 0) process.exitCode = res.status;
    return;
  }

  if (cmd === "deepseek" || (cmd === "search" && flags.mode === "deepseek")) {
    const q = positional.slice(1).join(" ").trim();
    if (!q) {
      printJson({ ok: false, error: "Missing search query" }, pretty);
      process.exitCode = 1;
      return;
    }
    const qs = new URLSearchParams({
      q,
      mode: "deepseek",
      modality: String(flags.modality || "all"),
      domain: String(flags.domain || "research"),
      limit: String(Number(flags.limit) || 15),
    });
    if (flags.project) qs.set("project_id", String(flags.project));
    const apiResp = await httpGetJson(`${API_URL}/api/search?${qs.toString()}`, 25000);
    if (apiResp) {
      printJson(apiResp, pretty);
      return;
    }
    const pyArgs = ["search", q, "--mode", "deepseek", "--limit", String(Number(flags.limit) || 15), "--json"];
    if (flags.modality) pyArgs.push("--modality", String(flags.modality));
    if (flags.project) pyArgs.push("--project", String(flags.project));
    if (typeof flags.db === "string") pyArgs.push("--db", dbPath);
    const pyResp = delegatePythonCli(pyArgs);
    if (pyResp && pyResp.hits) {
      printJson(pyResp, pretty);
      return;
    }
    // Graceful local Stage-1 fallback
    const db = await openDb(dbPath);
    if (!db) {
      printJson({ ok: false, error: `atlas.db not found at ${dbPath}` }, pretty);
      return;
    }
    try {
      const localRes = runLocalSearch(db, {
        query: q,
        modality: String(flags.modality || "all"),
        projectId: flags.project ? String(flags.project) : null,
        domain: String(flags.domain || "research"),
        limit: Number(flags.limit) || 15,
      });
      localRes.deepseek = { used: false, fallback_reason: "Local API and Python CLI unavailable; returned Stage-1 local results." };
      printJson(localRes, pretty);
    } finally {
      db.close();
    }
    return;
  }

  const db = await openDb(dbPath);
  if (cmd === "status") {
    try {
      printJson(runStatus(db, dbPath), pretty);
    } finally {
      db?.close();
    }
    return;
  }

  if (!db) {
    printJson(
      { ok: false, error: `Research Atlas index not found at ${dbPath}. Run reconcile first.` },
      pretty
    );
    process.exitCode = 1;
    return;
  }

  try {
    if (cmd === "search") {
      const q = positional.slice(1).join(" ").trim();
      if (!q) {
        printJson({ ok: false, error: "Missing search query" }, pretty);
        process.exitCode = 1;
        return;
      }
      printJson(
        runLocalSearch(db, {
          query: q,
          modality: String(flags.modality || "all"),
          projectId: flags.project ? String(flags.project) : null,
          domain: String(flags.domain || "research"),
          limit: Number(flags.limit) || 15,
        }),
        pretty
      );
    } else if (cmd === "locate") {
      const q = positional.slice(1).join(" ").trim();
      if (!q) {
        printJson({ ok: false, error: "Missing locate query" }, pretty);
        process.exitCode = 1;
        return;
      }
      printJson(
        runLocate(db, {
          query: q,
          agent: String(flags.agent || "all"),
          projectId: flags.project ? String(flags.project) : null,
          domain: String(flags.domain || "research"),
          limit: Number(flags.limit) || 10,
        }),
        pretty
      );
    } else if (cmd === "projects" || cmd === "project") {
      printJson(
        runProjects(db, {
          projectId: positional[1] || null,
          domain: String(flags.domain || "research"),
          status: typeof flags.status === "string" ? flags.status : null,
          includeResurface: flags["include-resurface"] !== "false",
        }),
        pretty
      );
    } else if (cmd === "media") {
      printJson(
        runMedia(db, {
          query: positional.slice(1).join(" ").trim(),
          modality: String(flags.modality || "all"),
          projectId: flags.project ? String(flags.project) : null,
          limit: Number(flags.limit) || 20,
        }),
        pretty
      );
    } else if (cmd === "timeline") {
      const sid = positional[1];
      if (!sid) {
        printJson({ ok: false, error: "Missing session_id" }, pretty);
        process.exitCode = 1;
        return;
      }
      const around = flags.around !== undefined ? Number(flags.around) : null;
      printJson(
        runTimeline(db, {
          sessionId: sid,
          around: Number.isFinite(around) ? around : null,
          window: Number(flags.window) || 5,
        }),
        pretty
      );
    } else if (cmd === "context") {
      const q = flags.query ? String(flags.query) : positional.slice(1).join(" ").trim();
      printJson(
        runContext(db, {
          projectId: flags.project ? String(flags.project) : null,
          targetPath: flags.path ? String(flags.path) : null,
          query: q,
          includeClaims: flags["no-claims"] !== true && flags["no-claims"] !== "true",
          limit: Number(flags.limit) || 6,
        }),
        pretty
      );
    } else if (
      cmd === "papers" ||
      cmd === "abstracts" ||
      cmd === "read-paper" ||
      cmd === "figures" ||
      cmd === "vsearch" ||
      cmd === "paper-grep" ||
      cmd === "paper-maintain"
    ) {
      const scriptDir = path.dirname(fileURLToPath(import.meta.url));
      const candPaths = [
        path.join(scriptDir, "paper-db.mjs"),
        path.resolve(scriptDir, "..", "..", "..", "server", "paper-db.mjs"),
      ];
      const paperModPath = candPaths.find((p) => fs.existsSync(p));
      if (!paperModPath) {
        printJson({ ok: false, error: "paper-db.mjs not found alongside atlas-ctl.mjs" }, pretty);
        process.exitCode = 1;
        return;
      }
      const paperDb = await import(pathToFileURL(paperModPath).href);
      if (cmd === "papers") {
        printJson(
          paperDb.queryPaperCatalog(db, {
            collection: flags.collection ? String(flags.collection) : null,
            yearFrom: flags["year-from"] ? Number(flags["year-from"]) : null,
            yearTo: flags["year-to"] ? Number(flags["year-to"]) : null,
            query: flags.query ? String(flags.query) : positional.slice(1).join(" ").trim() || null,
            docType: flags["doc-type"] ? String(flags["doc-type"]) : null,
            includeDuplicates: Boolean(flags["include-duplicates"]),
            compact: flags.full ? false : true,
          }),
          pretty
        );
      } else if (cmd === "abstracts") {
        const keys = positional.slice(1).flatMap((s) => String(s).split(",")).map((s) => s.trim()).filter(Boolean);
        printJson(
          paperDb.queryPaperAbstracts(db, keys, {
            includeToc: Boolean(flags["with-toc"]),
            maxAbstractChars: flags["max-abstract-chars"] !== undefined ? Number(flags["max-abstract-chars"]) : 2400,
          }),
          pretty
        );
      } else if (cmd === "read-paper") {
        const pk = positional[1] || (flags.key ? String(flags.key) : "");
        printJson(
          paperDb.queryPaperRead(db, {
            paperKey: pk,
            section: flags.section ? String(flags.section) : null,
            offset: flags.offset !== undefined ? Number(flags.offset) : 0,
            maxChars: flags["max-chars"] !== undefined ? Number(flags["max-chars"]) : 7500,
            includeToc: flags["with-toc"] ? true : null,
            includeMineruParse: flags["with-mineru-parse"] !== undefined ? Boolean(flags["with-mineru-parse"]) : null,
          }),
          pretty
        );
      } else if (cmd === "figures") {
        const rawKeys = positional.slice(1).flatMap((s) => String(s).split(",")).map((s) => s.trim()).filter(Boolean);
        if (flags.key) rawKeys.push(String(flags.key).trim());
        printJson(
          paperDb.queryPaperFigures(db, {
            paperKeys: rawKeys,
            kind: flags.kind ? String(flags.kind) : "all",
            figIndex: flags.index !== undefined ? Number(flags.index) : null,
            includeMineruParse: flags["with-mineru-parse"] !== undefined ? Boolean(flags["with-mineru-parse"]) : null,
          }),
          pretty
        );
      } else if (cmd === "vsearch") {
        const q = positional.slice(1).join(" ").trim();
        const keyList = flags.keys ? String(flags.keys).split(",").map((s) => s.trim()).filter(Boolean) : null;
        const snippetC = flags["full-chunk"]
          ? null
          : flags["snippet-chars"] !== undefined
            ? Number(flags["snippet-chars"])
            : 280;
        const vres = await paperDb.queryPaperVectorSearch(db, {
          query: q,
          topK: flags["top-k"] ? Number(flags["top-k"]) : Number(flags.limit) || 10,
          paperKeys: keyList,
          rerank: flags["no-rerank"] === true || flags["no-rerank"] === "true" ? false : null,
          maxPerPaper: flags["max-per-paper"] !== undefined ? Number(flags["max-per-paper"]) : null,
          includeRefs: flags["include-refs"] !== undefined ? Boolean(flags["include-refs"]) : null,
          includeDuplicates: Boolean(flags["include-duplicates"]),
          snippetChars: snippetC,
          compact: flags.full ? false : true,
        });
        printJson(vres, pretty);
      } else if (cmd === "paper-grep") {
        const pat = positional.slice(1).join(" ").trim();
        const keyList = flags.keys ? String(flags.keys).split(",").map((s) => s.trim()).filter(Boolean) : null;
        printJson(
          paperDb.queryPaperGrep(db, {
            pattern: pat,
            isRegex: Boolean(flags.regex),
            paperKeys: keyList,
            includeDuplicates: Boolean(flags["include-duplicates"]),
            includeRefs: Boolean(flags["include-refs"]),
            maxPerPaper: flags["max-per-paper"] !== undefined ? Number(flags["max-per-paper"]) : 3,
            limit: flags.limit !== undefined ? Number(flags.limit) : 15,
            compact: flags.full ? false : true,
          }),
          pretty
        );
      } else if (cmd === "paper-maintain") {
        const act = String(flags.action || positional[1] || "status");
        if (act === "status") {
          printJson(paperDb.queryPaperStatus(db), pretty);
        } else {
          const pyArgs = ["papers", "--action", act, "--parser", String(flags.parser || "auto")];
          if (flags["no-embed"]) pyArgs.push("--no-embed");
          if (flags.limit) pyArgs.push("--limit", String(flags.limit));
          if (typeof flags.db === "string") pyArgs.push("--db", dbPath);
          printJson(delegatePythonCli(pyArgs), pretty);
        }
      }
    } else if (cmd === "guides") {
      const q = flags.query ? String(flags.query) : positional.slice(1).join(" ").trim();
      printJson(
        runGuides(db, {
          query: q,
          category: typeof flags.category === "string" ? flags.category : null,
          projectId: typeof flags.project === "string" ? flags.project : null,
          sessionId: typeof flags.session === "string" ? flags.session : null,
          includeContent: Boolean(flags["with-content"]),
          limit: Number(flags.limit) || 20,
        }),
        pretty
      );
    } else if (cmd === "detail") {
      const refs = positional.slice(1);
      if (!refs.length) {
        printJson({ ok: false, error: "Missing entity refs (e.g. file:<id> anchor:<id>)" }, pretty);
        process.exitCode = 1;
        return;
      }
      printJson(runDetail(db, refs), pretty);
    } else {
      printJson({ ok: false, error: `Unknown subcommand: ${cmd}` }, pretty);
      process.exitCode = 1;
    }
  } finally {
    db.close();
  }
}

main().catch((err) => {
  process.stdout.write(JSON.stringify({ ok: false, error: String(err?.message || err) }) + "\n");
  process.exitCode = 1;
});
