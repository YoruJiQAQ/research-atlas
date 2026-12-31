/**
 * Research Atlas — Read-Only SQLite Query Engine for MCP Server (Node v22 node:sqlite).
 *
 * Strictly opens %LOCALAPPDATA%\ResearchAtlas\atlas.db with { readOnly: true } and
 * PRAGMA query_only = ON, completing local Dual-FTS5 & relational queries in < 15 ms.
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { pathToFileURL } from "node:url";

// Suppress Node v22 ExperimentalWarning for built-in node:sqlite
const _origEmitWarning = process.emitWarning;
process.emitWarning = function filteredEmitWarning(warning, ...args) {
  const msg = typeof warning === "string" ? warning : warning?.message || "";
  const typ = typeof args[0] === "string" ? args[0] : args[0]?.type || warning?.name || "";
  if (typ === "ExperimentalWarning" && msg.includes("SQLite")) return;
  return _origEmitWarning.call(this, warning, ...args);
};

let _DatabaseSync = null;

async function getDatabaseSync() {
  if (!_DatabaseSync) {
    const mod = await import("node:sqlite");
    _DatabaseSync = mod.DatabaseSync;
  }
  return _DatabaseSync;
}

export function getAtlasHome() {
  if (process.env.RESEARCH_ATLAS_HOME) return path.resolve(process.env.RESEARCH_ATLAS_HOME);
  if (process.env.LOCALAPPDATA) return path.join(process.env.LOCALAPPDATA, "ResearchAtlas");
  return path.join(os.homedir(), ".research-atlas");
}

export function getDbPath() {
  if (process.env.RESEARCH_ATLAS_DB) return path.resolve(process.env.RESEARCH_ATLAS_DB);
  return path.join(getAtlasHome(), "atlas.db");
}

export function toFileUri(absPath) {
  if (!absPath) return "";
  try {
    let s = String(absPath).trim();
    if (s.startsWith("\\\\?\\")) s = s.slice(4);
    return pathToFileURL(s).href;
  } catch {
    return "file:///" + String(absPath).replace(/\\/g, "/").replace(/^\/+/, "");
  }
}

export function formatSessionUri(agent, nativeId, deepLinkUri) {
  if (deepLinkUri && typeof deepLinkUri === "string" && deepLinkUri.trim()) {
    return deepLinkUri.trim();
  }
  return agent === "codex" ? `codex://threads/${nativeId}` : `conversation://${nativeId}`;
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

export function deriveCoordinate(row, agentOverride = null) {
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

/**
 * Resolve path(s) to a Research Atlas project with exact parity to Python
 * `taxonomy.ProjectPathMatcher`: sort by (match_priority DESC, rel_path.length DESC).
 */
export function resolveProjectForPaths(db, candidatePaths) {
  const normList = (Array.isArray(candidatePaths) ? candidatePaths : [candidatePaths])
    .filter((p) => typeof p === "string" && p.trim())
    .map((p) => p.trim().replace(/^\\\\\?\\/, "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase());
  if (!normList.length) return null;

  const wsRows = db
    .prepare(
      `SELECT id, label, root_path, kind, domain
       FROM workspaces
       WHERE enabled = 1 AND domain IN ('research', 'general') AND kind IN ('corpus', 'external_corpus')`
    )
    .all();
  const wsById = new Map(
    wsRows.map((w) => [
      w.id,
      { ...w, normRoot: String(w.root_path || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase() },
    ])
  );
  const ppRows = db
    .prepare(
      `SELECT pp.project_id, pp.workspace_id, pp.rel_path, pp.path_role, pp.match_priority, p.name, p.status
       FROM project_paths pp
       JOIN projects p ON p.id = pp.project_id
       WHERE p.domain IN ('research', 'general')`
    )
    .all();

  const matches = [];
  for (const cand of normList) {
    for (const row of ppRows) {
      const ws = wsById.get(row.workspace_id);
      if (!ws || !ws.normRoot) continue;
      const rel = String(row.rel_path || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").toLowerCase();
      const fullPath = rel ? `${ws.normRoot}/${rel}` : ws.normRoot;
      const isExact = cand === fullPath;
      const isPrefix = !isExact && cand.startsWith(fullPath + "/");
      if (isExact || isPrefix) {
        matches.push({
          project_id: row.project_id,
          project_name: row.name,
          status: row.status,
          workspace_id: row.workspace_id,
          rel_path: row.rel_path,
          match_priority: Number.isFinite(Number(row.match_priority)) ? Number(row.match_priority) : 100,
          relLen: rel.length,
          isExact: isExact ? 1 : 0,
        });
      }
    }
  }
  if (!matches.length) return null;
  matches.sort((a, b) => {
    if (b.match_priority !== a.match_priority) return b.match_priority - a.match_priority;
    if (b.relLen !== a.relLen) return b.relLen - a.relLen;
    return b.isExact - a.isExact;
  });
  return matches[0];
}

function escapeFts(term) {
  return `"${String(term).replace(/"/g, '""')}"`;
}

export function buildFtsQueries(queryText) {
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

export async function withReadOnlyDb(fn) {
  const dbPath = getDbPath();
  if (!fs.existsSync(dbPath)) {
    return {
      ok: false,
      dbExists: false,
      dbPath,
      error: `Research Atlas index not yet initialized at ${dbPath}. Run reconcile to populate atlas.db.`,
    };
  }
  const DatabaseSync = await getDatabaseSync();
  const db = new DatabaseSync(dbPath, { readOnly: true });
  try {
    db.exec("PRAGMA busy_timeout = 3000;");
    db.exec("PRAGMA query_only = ON;");
    const data = await fn(db);
    return { ok: true, dbExists: true, dbPath, data };
  } finally {
    try {
      db.close();
    } catch {}
  }
}

export function querySearch(db, { query, modality = "all", projectId = null, domain = "research", limit = 15 }) {
  const t0 = performance.now();
  const { uniQuery, triQuery } = buildFtsQueries(query);
  const filters = ["s.is_excluded = 0"];
  const params = [];

  if (domain && domain !== "all") {
    filters.push("s.domain = ?");
    params.push(domain);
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
      params.push(modality);
    }
  }
  if (projectId) {
    filters.push("s.project_id = ?");
    params.push(projectId);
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
        .all(uniQuery, ...params);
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
        .all(triQuery, ...params);
      if (rows.length) channelsUsed.push("fts_tri");
      rows.forEach((row, idx) => {
        const cur = fused.get(row.doc_id) || { row, rUni: null, rTri: null, channels: [] };
        cur.rTri = idx + 1;
        cur.channels.push("fts_tri");
        fused.set(row.doc_id, cur);
      });
    } catch {}
  }

  if (!fused.size && String(query || "").trim().length >= 2) {
    const like = `%${String(query).trim()}%`;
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
      .all(...params, like, like, like, like);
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
    ? db.prepare(
        `SELECT id, category, summary, triggers_json, source_session_id, source_session_uri, source_step, file_path
         FROM archive_guides WHERE id = ?`
      )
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
  };
}

export function queryLocate(db, { query, agent = "all", projectId = null, domain = "research", limit = 12 }) {
  const t0 = performance.now();
  const res = querySearch(db, { query, modality: "session", projectId, domain, limit: limit * 3 });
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

export function queryTimeline(db, { sessionId, around = null, window = 5 }) {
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
      const center = ranked[0].idx;
      anchors = allAnchors.slice(Math.max(0, center - window), Math.min(allAnchors.length, center + window + 1));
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
      excerpt: (a.excerpt || "").slice(0, 600),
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
    ok: true,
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

export function queryDetail(db, refs) {
  const fileCols = getTableColumns(db, "files");
  const slideCols = getTableColumns(db, "ppt_slides");
  const mediaCols = getTableColumns(db, "media_assets");
  const items = [];
  for (const rawRef of refs) {
    const idx = String(rawRef).indexOf(":");
    if (idx === -1) {
      items.push({ ref: rawRef, error: "Invalid ref; expected kind:id" });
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
        content: (f.extracted_text_preview || f.one_line_abstract || "").slice(0, 3000),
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
          .join("\n\n")
          .slice(0, 3000),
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
        content: (a.excerpt || a.summary || "").slice(0, 3000),
        links: {
          deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri),
          source_uri: a.source_path ? toFileUri(a.source_path) : null,
        },
      });
    } else if (kind === "conversation") {
      const tl = queryTimeline(db, { sessionId: id, around: null, window: 5 });
      if (!tl.ok) {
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
      const pd = queryProjectDetail(db, id);
      if (!pd.ok) {
        items.push({ entity_kind: "project", entity_id: id, error: "not_found" });
      } else {
        items.push({
          entity_kind: "project",
          entity_id: pd.project.id,
          title: pd.project.name,
          project_id: pd.project.id,
          metadata: { status: pd.project.status, open_loops: pd.project.open_loops, paths: pd.paths },
          content: pd.project.summary,
          links: { canonical_files: pd.canonical_files.slice(0, 6).map((f) => f.file_uri) },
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
      items.push({ ref: rawRef, error: `Unsupported kind: ${kind}` });
    }
  }
  return { items };
}

export function queryMediaLookup(db, { query = "", modality = "all", projectId = null, limit = 15 }) {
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

export function queryProjectMap(db, { domain = "research", includeResurface = true }) {
  const conds = [];
  const params = [];
  if (domain && domain !== "all") {
    conds.push("p.domain = ?");
    params.push(domain);
  }
  const where = conds.length ? `WHERE ${conds.join(" AND ")}` : "";
  const rows = db
    .prepare(
      `SELECT p.id, p.parent_id, p.name, p.short_label, p.summary, p.status, p.domain,
              p.verify_tier, p.is_pinned, p.deadline_at, p.open_loops_json, p.tags_json,
              p.file_count, p.active_size_bytes, p.media_count, p.slide_count, p.session_count,
              p.last_activity_at,
              COALESCE(r.s_main, 0) AS s_main, COALESCE(r.s_resurf, 0) AS s_resurf,
              COALESCE(r.age_days, 0) AS age_days, COALESCE(r.forgetting_deficit, 0) AS forgetting_deficit,
              COALESCE(r.retrievability, 1) AS retrievability, r.snoozed_until
       FROM projects p
       LEFT JOIN ranking_state r ON r.project_id = p.id
       ${where}
       ORDER BY s_main DESC, p.last_activity_at DESC`
    )
    .all(...params);

  const pathRows = db
    .prepare("SELECT project_id, rel_path, path_role FROM project_paths ORDER BY match_priority DESC, LENGTH(rel_path) DESC")
    .all();
  const pathsByProj = new Map();
  for (const pr of pathRows) {
    if (!pathsByProj.has(pr.project_id)) pathsByProj.set(pr.project_id, []);
    pathsByProj.get(pr.project_id).push(pr.rel_path);
  }

  const projects = rows.map((p) => ({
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
    tags: safeJson(p.tags_json, []),
    paths: (pathsByProj.get(p.id) || []).slice(0, 4),
    file_count: p.file_count,
    active_size_bytes: p.active_size_bytes,
    media_count: p.media_count,
    slide_count: p.slide_count,
    session_count: p.session_count,
    last_activity_at: p.last_activity_at,
    s_main: Number((p.s_main || 0).toFixed(4)),
    s_resurf: Number((p.s_resurf || 0).toFixed(4)),
    age_days: Number((p.age_days || 0).toFixed(1)),
    forgetting_deficit: Number((p.forgetting_deficit || 0).toFixed(3)),
    retrievability: Number((p.retrievability ?? 1).toFixed(3)),
    snoozed_until: p.snoozed_until,
  }));

  const activeRadar = projects.filter((p) => p.status !== "archived").slice(0, 8);
  const resurfaceOrbit = includeResurface
    ? [...projects]
        .filter((p) => p.status !== "archived" && p.s_resurf > 0)
        .sort((a, b) => b.s_resurf - a.s_resurf)
        .slice(0, 5)
    : [];

  return {
    total: projects.length,
    active_radar: activeRadar,
    resurface_orbit: resurfaceOrbit,
    projects,
  };
}

export function queryProjectDetail(db, projectId) {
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
       LIMIT 10`
    )
    .all(projectId)
    .map((f) => ({ ...f, ref: `file:${f.id}`, file_uri: toFileUri(f.abs_path) }));
  const conversations = db
    .prepare(
      `SELECT id, native_id, agent, title, preview, step_count, last_modified_at, deep_link_uri
       FROM conversations
       WHERE project_id = ?
       ORDER BY last_modified_at DESC
       LIMIT 8`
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
       LIMIT 8`
    )
    .all(projectId)
    .map((a) => ({ ...a, ref: `anchor:${a.id}`, deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri) }));

  return {
    ok: true,
    project: {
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
      tags: safeJson(p.tags_json, []),
      file_count: p.file_count,
      media_count: p.media_count,
      slide_count: p.slide_count,
      session_count: p.session_count,
      s_main: Number((p.s_main || 0).toFixed(4)),
      s_resurf: Number((p.s_resurf || 0).toFixed(4)),
      age_days: Number((p.age_days || 0).toFixed(1)),
      forgetting_deficit: Number((p.forgetting_deficit || 0).toFixed(3)),
      snoozed_until: p.snoozed_until,
      last_activity_at: p.last_activity_at,
    },
    paths,
    canonical_files: canonicalFiles,
    conversations,
    anchors,
  };
}

const GUIDE_CATEGORY_LABELS = {
  remote_compute: "远程计算",
  workflow: "操作流程",
  instrument_sop: "仪器规程",
  troubleshooting: "排错记录",
  research_summary: "研究总结",
};

export function queryArchiveGuides(
  db,
  { query = "", category = null, projectId = null, sessionId = null, includeContent = false, limit = 20 } = {}
) {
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
      created_at: r.created_at,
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

function isNoisyClaimText(txt) {
  const s = String(txt || "").trim();
  if (s.length < 6) return true;
  if (/^#\s*Files mentioned by the user:/i.test(s)) return true;
  if (/^##\s*New Text Document/i.test(s)) return true;
  return false;
}

/**
 * On-demand project & task memory briefing (replaces passive SessionStart / PreInvocation hooks).
 * Resolves project by `projectId`, directory/file `targetPath`, or `query`, and returns:
 * - Authoritative confirmed deliverables (`file_decisions` user-verified / submitted finals) first,
 *   falling back to vetted canonical candidates labeled `unconfirmed_candidate`.
 * - Active `research_claims` (user corrections & decisions, excluding raw prompt wrappers).
 * - Recent cross-agent sessions & top reasoning anchors.
 * - Optional Dual-FTS5 task recall when `query` is supplied.
 */
export function queryResearchContext(
  db,
  { projectId = null, targetPath = null, query = "", includeClaims = true, limit = 6 } = {}
) {
  const t0 = performance.now();
  let resolvedPid = projectId ? String(projectId).trim() : null;
  let resolvedVia = resolvedPid ? "project_id" : null;

  if (!resolvedPid && targetPath && String(targetPath).trim()) {
    const m = resolveProjectForPaths(db, String(targetPath).trim());
    if (m && m.project_id) {
      resolvedPid = m.project_id;
      resolvedVia = "path";
    }
  }

  let searchResult = null;
  const qClean = String(query || "").trim();
  if (qClean) {
    searchResult = querySearch(db, {
      query: qClean,
      modality: "all",
      projectId: resolvedPid,
      domain: "research",
      limit: Math.max(4, Math.min(limit, 12)),
    });
    if (!resolvedPid && searchResult.hits?.length) {
      const topProjHit = searchResult.hits.find((h) => h.project_id);
      if (topProjHit) {
        resolvedPid = topProjHit.project_id;
        resolvedVia = "query";
      }
    }
  }

  // If no project could be resolved, return top active tracks + optional query hits + matched guides
  if (!resolvedPid) {
    const pmap = queryProjectMap(db, { domain: "research", includeResurface: true });
    let matchedGuides = queryArchiveGuides(db, { query: qClean, includeContent: false, limit: 5 }).items;
    if (!matchedGuides.length && qClean) {
      matchedGuides = queryArchiveGuides(db, { includeContent: false, limit: 4 }).items;
    }
    return {
      ok: true,
      mode: "workspace_overview",
      resolved_via: resolvedVia || "overview",
      elapsed_ms: Number((performance.now() - t0).toFixed(2)),
      project: null,
      deliverables_mode: "none",
      key_deliverables: [],
      active_claims: [],
      recent_sessions: [],
      key_anchors: [],
      matched_guides: matchedGuides,
      active_radar: pmap.active_radar.slice(0, 6),
      resurface_orbit: pmap.resurface_orbit.slice(0, 4),
      query_hits: searchResult ? searchResult.hits : [],
    };
  }

  const p = db
    .prepare(
      `SELECT p.*, r.s_main, r.s_resurf, r.age_days, r.forgetting_deficit
       FROM projects p
       LEFT JOIN ranking_state r ON r.project_id = p.id
       WHERE p.id = ?`
    )
    .get(resolvedPid);
  if (!p) {
    return { ok: false, error: `Project not found: ${resolvedPid}` };
  }

  const childRows = db.prepare("SELECT id, name, short_label FROM projects WHERE parent_id = ?").all(resolvedPid);
  const scopePids = [resolvedPid, ...childRows.map((c) => c.id)];
  const phScope = scopePids.map(() => "?").join(",");

  const paths = db
    .prepare(
      `SELECT rel_path, path_role, match_priority
       FROM project_paths
       WHERE project_id = ?
       ORDER BY match_priority DESC, LENGTH(rel_path) DESC
       LIMIT 6`
    )
    .all(resolvedPid);

  const filesCols = getTableColumns(db, "files");
  const hasReview = filesCols.has("review_state");
  const hasAdopt = filesCols.has("adoption_state");
  const hasDecisionsTbl = Boolean(
    db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_decisions'").get()
  );

  const userDecisionMap = new Map();
  if (hasDecisionsTbl) {
    try {
      const decRows = db
        .prepare(
          `SELECT d.file_id, d.review_state, d.adoption_state, d.note
           FROM file_decisions d
           JOIN files f ON f.id = d.file_id
           WHERE f.project_id IN (${phScope}) AND COALESCE(d.source, 'user') = 'user'
           ORDER BY d.id ASC`
        )
        .all(...scopePids);
      for (const dr of decRows) {
        userDecisionMap.set(String(dr.file_id), {
          review_state: String(dr.review_state || ""),
          adoption_state: String(dr.adoption_state || ""),
          note: String(dr.note || ""),
        });
      }
    } catch {}
  }

  const revExpr = hasReview ? "COALESCE(review_state, 'unreviewed')" : "'unreviewed'";
  const adoptExpr = hasAdopt ? "COALESCE(adoption_state, 'proposed')" : "'proposed'";
  const rawDeliverables = db
    .prepare(
      `SELECT id, project_id, name, rel_path, abs_path, ext, archetype, verification_tier,
              verify_weight, is_canonical, one_line_abstract, mtime_iso,
              ${revExpr} AS review_state, ${adoptExpr} AS adoption_state
       FROM files
       WHERE project_id IN (${phScope}) AND is_excluded = 0
         AND ${revExpr} != 'rejected'
         AND ${adoptExpr} != 'withdrawn'
         AND LOWER(name) NOT LIKE 'copy of %'
         AND LOWER(name) NOT LIKE '%- copy%'
         AND LOWER(name) NOT LIKE '%sync-conflict%'
         AND LOWER(rel_path) NOT LIKE '%/%20%'
         AND LOWER(COALESCE(ext, '')) NOT IN ('.svg', '.ico', '.csv', '.tsv', '.json', '.npz', '.npy', '.log')
         AND (
             ${revExpr} = 'verified'
             OR ${adoptExpr} IN ('submitted', 'published')
             OR is_canonical = 1
         )
       ORDER BY
         CASE
           WHEN ${revExpr} = 'verified' AND ${adoptExpr} IN ('submitted', 'published') THEN 0
           WHEN ${revExpr} = 'verified' THEN 1
           WHEN ${adoptExpr} IN ('submitted', 'published') THEN 2
           ELSE 3
         END ASC,
         verify_weight DESC, mtime_ns DESC
       LIMIT 24`
    )
    .all(...scopePids);

  const mappedDeliverables = [];
  const seenNames = new Set();
  for (const f of rawDeliverables) {
    const nmL = String(f.name || "").toLowerCase();
    if (!nmL || seenNames.has(nmL)) continue;
    const dec = userDecisionMap.get(String(f.id));
    const isUserConfirmed = Boolean(
      dec &&
        dec.review_state === "verified" &&
        ["submitted", "published", "adopted"].includes(dec.adoption_state)
    );
    const isOfficialSubmitted = ["submitted", "published"].includes(String(f.adoption_state || ""));
    const isConfirmed = isUserConfirmed || isOfficialSubmitted;
    const badge = isUserConfirmed
      ? dec.note && (dec.note.includes("导师") || dec.note.includes("老师"))
        ? "已与导师确认"
        : "已确认成果"
      : isOfficialSubmitted
        ? "正式提交定稿"
        : "主线候选·待确认";
    seenNames.add(nmL);
    mappedDeliverables.push({
      ref: `file:${f.id}`,
      file_id: f.id,
      project_id: f.project_id,
      name: f.name,
      rel_path: f.rel_path,
      file_uri: toFileUri(f.abs_path),
      ext: f.ext,
      archetype: f.archetype,
      one_line_abstract: f.one_line_abstract,
      mtime_iso: f.mtime_iso,
      evidence_tier: isConfirmed ? "confirmed" : "auto_candidate",
      evidence_badge: badge,
      decision_note: dec?.note || null,
    });
  }

  const confirmedOnly = mappedDeliverables.filter((d) => d.evidence_tier === "confirmed");
  const deliverablesMode = confirmedOnly.length > 0 ? "confirmed_only" : "canonical_candidates";
  const keyDeliverables = (confirmedOnly.length > 0 ? confirmedOnly : mappedDeliverables).slice(
    0,
    Math.max(3, Math.min(limit, 8))
  );

  let activeClaims = [];
  if (includeClaims) {
    const hasClaimsTbl = Boolean(
      db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_claims'").get()
    );
    if (hasClaimsTbl) {
      try {
        activeClaims = db
          .prepare(
            `SELECT id, project_id, claim_text, claim_kind, source_kind, source_id, source_coord, occurred_at
             FROM research_claims
             WHERE project_id IN (${phScope}) AND status = 'active'
             ORDER BY CASE WHEN claim_kind = 'correction' THEN 0 WHEN claim_kind = 'decision' THEN 1 ELSE 2 END,
                      COALESCE(updated_at, occurred_at, '') DESC
             LIMIT 12`
          )
          .all(...scopePids)
          .filter((cl) => !isNoisyClaimText(cl.claim_text))
          .slice(0, 5);
      } catch {}
    }
  }

  const recentSessions = db
    .prepare(
      `SELECT id, native_id, agent, title, preview, step_count, last_modified_at, deep_link_uri
       FROM conversations
       WHERE project_id IN (${phScope}) AND domain IN ('research', 'general')
       ORDER BY last_modified_at DESC
       LIMIT 5`
    )
    .all(...scopePids)
    .map((c) => ({
      ref: `conversation:${c.id}`,
      id: c.id,
      agent: c.agent,
      title: c.title,
      step_count: c.step_count,
      last_modified_at: c.last_modified_at,
      deep_link_uri: formatSessionUri(c.agent, c.native_id, c.deep_link_uri),
    }));

  const anchorCols = getTableColumns(db, "conversation_anchors");
  const corrSel = anchorCols.has("is_user_correction") ? "a.is_user_correction" : "0 AS is_user_correction";
  const kindSel = anchorCols.has("source_coord_kind") ? "a.source_coord_kind" : "NULL AS source_coord_kind";
  const keyAnchors = db
    .prepare(
      `SELECT a.id, a.conversation_id, a.agent, a.anchor_kind, a.step_index, a.rollout_ordinal, a.line_number,
              a.title, a.summary, a.signal_score, ${corrSel}, ${kindSel}, c.native_id, c.deep_link_uri
       FROM conversation_anchors a
       JOIN conversations c ON c.id = a.conversation_id
       WHERE a.project_id IN (${phScope}) AND a.domain IN ('research', 'general')
       ORDER BY ${anchorCols.has("is_user_correction") ? "a.is_user_correction DESC, " : ""}a.signal_score DESC, a.created_at DESC
       LIMIT 5`
    )
    .all(...scopePids)
    .map((a) => {
      const coord = deriveCoordinate(a, a.agent);
      return {
        ref: `anchor:${a.id}`,
        conversation_id: a.conversation_id,
        agent: a.agent,
        anchor_kind: a.anchor_kind,
        coordinate_kind: coord.coordinate_kind,
        coordinate_value: coord.coordinate_value,
        is_user_correction: Boolean(a.is_user_correction),
        title: a.title,
        summary: a.summary,
        deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri),
      };
    });

  const projGuides = queryArchiveGuides(db, { projectId: resolvedPid, includeContent: false, limit: 4 }).items;
  const qGuides = qClean ? queryArchiveGuides(db, { query: qClean, includeContent: false, limit: 4 }).items : [];
  const guideSeen = new Set();
  const matchedGuides = [];
  for (const g of [...qGuides, ...projGuides]) {
    if (!guideSeen.has(g.id)) {
      guideSeen.add(g.id);
      matchedGuides.push(g);
    }
  }

  return {
    ok: true,
    mode: "project_briefing",
    resolved_via: resolvedVia,
    elapsed_ms: Number((performance.now() - t0).toFixed(2)),
    project: {
      id: p.id,
      name: p.name,
      short_label: p.short_label,
      status: p.status,
      summary: p.summary,
      open_loops: safeJson(p.open_loops_json, []),
      child_projects: childRows.map((c) => ({ id: c.id, label: c.short_label || c.name })),
      paths: paths.map((r) => r.rel_path),
      file_count: p.file_count,
      session_count: p.session_count,
      last_activity_at: p.last_activity_at,
    },
    deliverables_mode: deliverablesMode,
    key_deliverables: keyDeliverables,
    active_claims: activeClaims,
    recent_sessions: recentSessions,
    key_anchors: keyAnchors,
    matched_guides: matchedGuides.slice(0, 5),
    query_hits: searchResult ? searchResult.hits : [],
  };
}

export function queryOverviewSnapshot(db) {
  const countOf = (sql) => {
    try {
      return Number(db.prepare(sql).get().c || 0);
    } catch {
      return 0;
    }
  };
  const totals = {
    projects: countOf("SELECT COUNT(*) AS c FROM projects WHERE domain IN ('research', 'general')"),
    files: countOf("SELECT COUNT(*) AS c FROM files WHERE is_excluded = 0"),
    media: countOf("SELECT COUNT(*) AS c FROM media_assets"),
    slides: countOf("SELECT COUNT(*) AS c FROM ppt_slides"),
    conversations: countOf("SELECT COUNT(*) AS c FROM conversations WHERE domain IN ('research', 'general')"),
    anchors: countOf("SELECT COUNT(*) AS c FROM conversation_anchors WHERE domain IN ('research', 'general')"),
    hygiene: countOf("SELECT COUNT(*) AS c FROM hygiene_findings WHERE is_dismissed = 0"),
    guides: countOf("SELECT COUNT(*) AS c FROM archive_guides"),
  };
  const pmap = queryProjectMap(db, { domain: "all", includeResurface: true });
  const recentAnchors = db
    .prepare(
      `SELECT a.id, a.conversation_id, a.agent, a.anchor_kind, a.step_index, a.rollout_ordinal,
              a.title, a.summary, a.signal_score, a.created_at,
              c.native_id, c.title AS conv_title, c.deep_link_uri, p.name AS project_name
       FROM conversation_anchors a
       JOIN conversations c ON c.id = a.conversation_id
       LEFT JOIN projects p ON p.id = a.project_id
       WHERE a.domain IN ('research', 'general')
       ORDER BY a.signal_score DESC, a.created_at DESC
       LIMIT 10`
    )
    .all()
    .map((a) => ({
      id: a.id,
      ref: `anchor:${a.id}`,
      conversation_id: a.conversation_id,
      native_id: a.native_id,
      conversation_title: a.conv_title,
      project_name: a.project_name,
      agent: a.agent,
      anchor_kind: a.anchor_kind,
      step_index: a.step_index,
      rollout_ordinal: a.rollout_ordinal,
      title: a.title,
      summary: a.summary,
      deep_link_uri: formatSessionUri(a.agent, a.native_id, a.deep_link_uri),
      created_at: a.created_at,
    }));

  const recentFiles = db
    .prepare(
      `SELECT f.id, f.name, f.rel_path, f.abs_path, f.archetype, f.one_line_abstract,
              f.mtime_iso, f.project_id, p.name AS project_name
       FROM files f
       LEFT JOIN projects p ON p.id = f.project_id
       WHERE f.is_excluded = 0 AND f.is_canonical = 1
       ORDER BY f.mtime_ns DESC
       LIMIT 8`
    )
    .all()
    .map((f) => ({ ...f, ref: `file:${f.id}`, file_uri: toFileUri(f.abs_path) }));

  const archiveGuides = queryArchiveGuides(db, { limit: 8 }).items;

  return {
    totals,
    active_radar: pmap.active_radar,
    resurface_orbit: pmap.resurface_orbit,
    recent_anchors: recentAnchors,
    recent_files: recentFiles,
    archive_guides: archiveGuides,
  };
}
