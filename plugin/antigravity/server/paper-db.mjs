/**
 * Research Atlas — Lean Paper Library Query Engine (Node v22 node:sqlite + Float32 vectors).
 *
 * Strictly read-only queries over %LOCALAPPDATA%\ResearchAtlas\atlas.db + papers/fulltext/*.md + papers/vectors.bin:
 *   - queryPaperCatalog: Standard IEEE formatted library listing (deduped by default, tokenized Unicode-dash search)
 *   - queryPaperAbstracts: Batch abstract screening before fulltext drill-down (TOC opt-in)
 *   - queryPaperRead: Zero-reconversion cached fulltext reader (heading-bounded section slicing & smart pagination)
 *   - queryPaperFigures: Caption-first verbatim figure/table locator (single or batch keys; MinerU chart parse opt-in only)
 *   - queryPaperVectorSearch: Qwen3-Embedding-8B cosine + Reranker (per-paper diversity, <details> & References filtering)
 *   - queryPaperGrep: Fast exact / regex grep over canonical cached fulltexts (<details>-free)
 *   - queryPaperStatus: Instant DB readiness, duplicate groups & exact pending items summary
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const DEFAULT_SILICONFLOW_BASE = "https://api.siliconflow.cn/v1";
const DEFAULT_EMBED_MODEL = "Qwen/Qwen3-Embedding-8B";
const DEFAULT_RERANK_MODEL = "Qwen/Qwen3-Reranker-0.6B";

function resolveDshStorePath(settings = null) {
  const candidates = [];
  if (process.env.DSH_RAG_STORE_PATH) {
    candidates.push(path.resolve(process.env.DSH_RAG_STORE_PATH));
  }
  if (process.env.RESEARCH_ATLAS_DSH_RAG_STORE) {
    candidates.push(path.join(path.resolve(process.env.RESEARCH_ATLAS_DSH_RAG_STORE), "store.json"));
  }
  if (typeof settings?.dsh_rag_store_path === "string" && settings.dsh_rag_store_path.trim()) {
    candidates.push(path.resolve(settings.dsh_rag_store_path.trim()));
  }
  if (typeof settings?.dsh_rag_store_dir === "string" && settings.dsh_rag_store_dir.trim()) {
    candidates.push(path.join(path.resolve(settings.dsh_rag_store_dir.trim()), "store.json"));
  }
  if (process.env.DSH_HOME) {
    candidates.push(path.join(path.resolve(process.env.DSH_HOME), "data", "dsh-home", "rag-store", "store.json"));
    candidates.push(path.join(path.resolve(process.env.DSH_HOME), "rag-store", "store.json"));
  }
  candidates.push(path.join(os.homedir(), ".dsh", "data", "rag-store", "store.json"));
  candidates.push(path.join(os.homedir(), ".dsh", "rag-store", "store.json"));
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return null;
}

const DETAILS_BLOCK_RE = /<details>[\s\S]*?<\/details>/gi;
const REF_HEADING_RE = /^(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|works\s+cited|acknowledg(?:e)?ments?|参考文献)\b/i;
const HEADING_LINE_RE = /^(#{1,6})\s+(.+?)\s*$/;

let _vecCache = null; // { mtimeMs, size, dim, count, data: Float32Array }
let _settingsCache = null; // { path, mtimeMs, data }

function getAtlasHome() {
  if (process.env.RESEARCH_ATLAS_HOME) return path.resolve(process.env.RESEARCH_ATLAS_HOME);
  if (process.env.LOCALAPPDATA) return path.join(process.env.LOCALAPPDATA, "ResearchAtlas");
  return path.join(os.homedir(), ".research-atlas");
}

export function loadAtlasPaperSettings() {
  const sp = path.join(getAtlasHome(), "settings.json");
  const defaults = {
    offline_mode: false,
    paper_zotero_home: path.join(os.homedir(), "Zotero"),
    paper_parser: "auto",
    siliconflow_base_url: DEFAULT_SILICONFLOW_BASE,
    paper_embedding_model: DEFAULT_EMBED_MODEL,
    paper_rerank_model: DEFAULT_RERANK_MODEL,
    paper_enable_rerank: true,
    paper_vsearch_max_per_paper: 2,
    paper_vsearch_include_refs: false,
    paper_figures_include_mineru_parse: false,
  };
  if (!fs.existsSync(sp)) return defaults;
  try {
    const st = fs.statSync(sp);
    if (_settingsCache && _settingsCache.path === sp && _settingsCache.mtimeMs === st.mtimeMs) {
      return _settingsCache.data;
    }
    const raw = JSON.parse(fs.readFileSync(sp, "utf8"));
    const merged = { ...defaults, ...(raw && typeof raw === "object" ? raw : {}) };
    _settingsCache = { path: sp, mtimeMs: st.mtimeMs, data: merged };
    return merged;
  } catch {
    return defaults;
  }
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

function normalizeSearchText(raw) {
  return String(raw || "")
    .toLowerCase()
    .replace(/[\u2010-\u2015\u2212\-/\\_,:;()\[\]{}'"`]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function stripHallucinatedDetails(text) {
  if (!text || !text.toLowerCase().includes("<details>")) return String(text || "");
  return String(text)
    .replace(DETAILS_BLOCK_RE, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function decodeBasicHtmlEntities(raw) {
  return String(raw || "")
    .replace(/<[^>]+>/g, "")
    .replace(/&ndash;/gi, "–")
    .replace(/&mdash;/gi, "—")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function isReferenceChunk(sectionHeading, text) {
  if (sectionHeading && REF_HEADING_RE.test(String(sectionHeading).trim())) return true;
  const s = String(text || "");
  if (/^\s*(?:#{1,4}\s*)?(?:\d+\.?\s*)?(?:references|bibliography)\b/im.test(s.slice(0, 320))) return true;
  const refMatches = s.match(/(?:^|\n)\s*\[\d{1,3}\]\s+[A-Z]/g);
  if (refMatches && refMatches.length >= 3) return true;
  const numberedAuthorLines = s.match(/(?:^|\n)\s*\d{1,3}\.\s+[A-Z][a-zA-Z\-.']+(?:,\s*[A-Z]\.|\s+[A-Z]\.)/g);
  if (numberedAuthorLines && numberedAuthorLines.length >= 3) return true;
  const authorYearRefs = s.match(/\b[A-Z][a-zA-Z\-]{2,},\s+[A-Z]\.(?:[^\n]{0,120}\b(?:19|20)\d{2}\b)/g);
  if (authorYearRefs && authorYearRefs.length >= 4) return true;
  const doiMatches = s.match(/10\.\d{4,9}\//g);
  if (doiMatches && doiMatches.length >= 4) return true;
  return false;
}

export function getPapersDir() {
  return path.join(getAtlasHome(), "papers");
}

function loadSiliconFlowConfig() {
  const s = loadAtlasPaperSettings();
  let baseUrl = (process.env.SILICONFLOW_BASE_URL || "").trim() || String(s.siliconflow_base_url || "").trim() || DEFAULT_SILICONFLOW_BASE;
  let apiKey = (process.env.SILICONFLOW_API_KEY || "").trim();
  let embeddingModel = (process.env.PAPER_EMBEDDING_MODEL || "").trim() || String(s.paper_embedding_model || "").trim() || DEFAULT_EMBED_MODEL;
  let rerankModel = (process.env.PAPER_RERANK_MODEL || "").trim() || String(s.paper_rerank_model || "").trim() || DEFAULT_RERANK_MODEL;

  const secretsPath = path.join(getAtlasHome(), "secrets.json");
  if (fs.existsSync(secretsPath)) {
    try {
      const sec = JSON.parse(fs.readFileSync(secretsPath, "utf8"));
      if (sec && typeof sec === "object") {
        if (!apiKey && sec.siliconflow_api_key) apiKey = String(sec.siliconflow_api_key).trim();
        if (!s.siliconflow_base_url && sec.siliconflow_base_url) baseUrl = String(sec.siliconflow_base_url).trim();
      }
    } catch {}
  }

  const dshStorePath = resolveDshStorePath(s);
  if (!apiKey && dshStorePath && fs.existsSync(dshStorePath)) {
    try {
      const st = JSON.parse(fs.readFileSync(dshStorePath, "utf8"));
      const sf = st?.providers?.siliconflow;
      if (sf && typeof sf === "object") {
        if (sf.apiKey) apiKey = String(sf.apiKey).trim();
        if (!s.siliconflow_base_url && sf.baseUrl) baseUrl = String(sf.baseUrl).trim();
        if (!s.paper_embedding_model && sf.embeddingModel) embeddingModel = String(sf.embeddingModel).trim();
      }
    } catch {}
  }

  return {
    baseUrl: baseUrl.replace(/\/+$/, ""),
    apiKey,
    embeddingModel,
    rerankModel,
    offlineMode: Boolean(s.offline_mode),
  };
}

function hasPapersTable(db) {
  try {
    return Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='papers'").get());
  } catch {
    return false;
  }
}

export function queryPaperStatus(db) {
  if (!hasPapersTable(db)) {
    return {
      ok: true,
      initialized: false,
      papers_total: 0,
      papers_total_raw: 0,
      papers_canonical: 0,
      duplicate_entries: 0,
      hint: "Papers table not initialized yet. Run paper_maintain(action='bootstrap_dsh') or paper_maintain(action='sync').",
    };
  }
  const cols = getTableColumns(db, "papers");
  const hasDupCol = cols.has("duplicate_of");
  const canonWhere = hasDupCol ? "COALESCE(duplicate_of, '') = ''" : "1=1";
  const c = (sql) => Number(db.prepare(sql).get()?.c || 0);

  const papersTotalRaw = c("SELECT COUNT(*) AS c FROM papers");
  const papersCanonical = c(`SELECT COUNT(*) AS c FROM papers WHERE ${canonWhere}`);
  const dupCount = papersTotalRaw - papersCanonical;
  const withPdf = c(`SELECT COUNT(*) AS c FROM papers WHERE ${canonWhere} AND pdf_path != ''`);
  const mineru = c(`SELECT COUNT(*) AS c FROM papers WHERE ${canonWhere} AND fulltext_parser = 'mineru'`);
  const pymupdf = c(`SELECT COUNT(*) AS c FROM papers WHERE ${canonWhere} AND fulltext_parser = 'pymupdf'`);

  const pendingRows = db
    .prepare(
      `SELECT paper_key, title, pdf_path${hasDupCol ? ", duplicate_of" : ""}
       FROM papers
       WHERE pdf_path != '' AND (fulltext_path = '' OR fulltext_chars = 0)
       ORDER BY paper_key ASC`
    )
    .all();
  const pendingItems = pendingRows
    .filter((r) => !hasDupCol || !String(r.duplicate_of || "").trim())
    .map((r) => ({
      paper_key: r.paper_key,
      title: String(r.title || "").slice(0, 100),
      pdf_path: r.pdf_path || "",
    }));

  const dupGroups = [];
  if (hasDupCol) {
    const dRows = db
      .prepare(
        `SELECT d.paper_key, d.duplicate_of, d.fulltext_parser AS dup_parser,
                c.title, c.fulltext_parser AS canonical_parser
         FROM papers d
         JOIN papers c ON c.paper_key = d.duplicate_of
         WHERE COALESCE(d.duplicate_of, '') != ''
         ORDER BY d.duplicate_of, d.paper_key`
      )
      .all();
    const byCanon = new Map();
    for (const dr of dRows) {
      let g = byCanon.get(dr.duplicate_of);
      if (!g) {
        g = {
          canonical_key: dr.duplicate_of,
          canonical_parser: dr.canonical_parser || "none",
          title: decodeBasicHtmlEntities(dr.title || "").slice(0, 100),
          duplicate_keys: [],
        };
        byCanon.set(dr.duplicate_of, g);
      }
      g.duplicate_keys.push(`${dr.paper_key}(${dr.dup_parser || "none"})`);
    }
    dupGroups.push(...byCanon.values());
  }

  const figures = c("SELECT COUNT(*) AS c FROM paper_figures WHERE kind IN ('image', 'chart')");
  const tables = c("SELECT COUNT(*) AS c FROM paper_figures WHERE kind = 'table'");
  const chunksTotal = c("SELECT COUNT(*) AS c FROM paper_chunks");
  const chunksVec = c("SELECT COUNT(*) AS c FROM paper_chunks WHERE vector_row IS NOT NULL");
  const vecBinPath = path.join(getPapersDir(), "vectors.bin");
  const metaPath = path.join(getPapersDir(), "vectors.meta.json");
  const vmeta = fs.existsSync(metaPath) ? safeJson(fs.readFileSync(metaPath, "utf8"), {}) : {};
  const sf = loadSiliconFlowConfig();

  return {
    ok: true,
    initialized: true,
    papers_total: papersCanonical,
    papers_total_raw: papersTotalRaw,
    papers_canonical: papersCanonical,
    duplicate_entries: dupCount,
    papers_with_pdf: withPdf,
    fulltext_ready: mineru + pymupdf,
    fulltext_mineru: mineru,
    fulltext_pymupdf: pymupdf,
    pending_pdf_parse: pendingItems.length,
    pending_items: pendingItems,
    duplicate_groups: dupGroups,
    figures_total: figures,
    tables_total: tables,
    chunks_total: chunksTotal,
    chunks_vectorized: chunksVec,
    chunks_pending_embed: Math.max(0, chunksTotal - chunksVec),
    vector_dim: vmeta.dim || 4096,
    vector_model: vmeta.model || DEFAULT_EMBED_MODEL,
    vectors_bin_exists: fs.existsSync(vecBinPath),
    siliconflow_configured: Boolean(sf.apiKey),
  };
}

export function queryPaperCatalog(
  db,
  {
    collection = null,
    yearFrom = null,
    yearTo = null,
    query = null,
    docType = null,
    includeDuplicates = false,
    compact = false,
  } = {}
) {
  if (!hasPapersTable(db)) {
    return {
      ok: false,
      error: "Paper library not initialized. Call paper_maintain(action='bootstrap_dsh') or paper_maintain(action='sync') first.",
    };
  }
  const cols = getTableColumns(db, "papers");
  const dupSelect = cols.has("duplicate_of") ? "COALESCE(duplicate_of, '') AS duplicate_of" : "'' AS duplicate_of";
  const dtSelect = cols.has("doc_type") ? "COALESCE(doc_type, 'paper') AS doc_type" : "'paper' AS doc_type";

  const rows = db
    .prepare(
      `SELECT paper_key, attachment_key, item_type, title, venue, year, doi,
              ieee_citation, collections_json, tags_json, pdf_path, fulltext_path,
              fulltext_parser, fulltext_chars, figure_count, table_count,
              chunk_count, vector_ready, zotero_uri, ${dupSelect}, ${dtSelect}
       FROM papers
       ORDER BY CASE WHEN year = '' THEN 1 ELSE 0 END ASC, year DESC, title ASC`
    )
    .all();

  const collLow = collection ? normalizeSearchText(collection) : "";
  const queryTokens = query ? normalizeSearchText(query).split(" ").filter(Boolean) : [];
  const docTypeLow = docType ? String(docType).trim().toLowerCase() : "";
  const yFrom = yearFrom ? Number(yearFrom) : null;
  const yTo = yearTo ? Number(yearTo) : null;

  const collectionsSet = new Set();
  const filtered = [];
  let canonicalTotal = 0;

  for (const r of rows) {
    const isDup = Boolean(r.duplicate_of);
    if (!isDup) canonicalTotal++;
    if (!includeDuplicates && isDup) continue;

    const colls = safeJson(r.collections_json, []);
    for (const c of colls) collectionsSet.add(c);

    if (collLow && !colls.some((c) => normalizeSearchText(c).includes(collLow))) continue;
    if (docTypeLow && String(r.doc_type || "paper").toLowerCase() !== docTypeLow) continue;

    const yrNum = r.year ? Number(r.year) : null;
    if (yFrom && (!yrNum || yrNum < yFrom)) continue;
    if (yTo && (!yrNum || yrNum > yTo)) continue;

    if (queryTokens.length) {
      const hay = normalizeSearchText(
        `${r.paper_key} ${r.ieee_citation} ${r.title} ${r.venue} ${r.doi} ${colls.join(" ")}`
      );
      const hayPadded = ` ${hay} `;
      const allMatch = queryTokens.every((tok) => {
        // Short ASCII tokens (e.g. 'ai', 'ml', 'db', 'io', 'ui') require word boundaries so short codes never match inside unrelated words.
        if (/^[a-z0-9]{1,3}$/.test(tok)) {
          return hayPadded.includes(` ${tok} `);
        }
        return hay.includes(tok);
      });
      if (!allMatch) continue;
    }

    const base = {
      paper_key: r.paper_key,
      year: r.year,
      doc_type: r.doc_type || "paper",
      ieee_citation: r.ieee_citation,
      doi: r.doi || "",
      has_pdf: Boolean(r.pdf_path),
      fulltext_ready: Number(r.fulltext_chars || 0) > 0,
      fulltext_parser: r.fulltext_parser || "none",
      figure_count: Number(r.figure_count || 0),
      table_count: Number(r.table_count || 0),
    };
    if (compact) {
      if (isDup) base.duplicate_of = r.duplicate_of;
      filtered.push(base);
    } else {
      filtered.push({
        ...base,
        item_type: r.item_type,
        collections: colls,
        fulltext_path: r.fulltext_path || null,
        vector_ready: Boolean(r.vector_ready),
        zotero_uri: r.zotero_uri,
        ...(isDup ? { duplicate_of: r.duplicate_of } : {}),
      });
    }
  }

  return {
    ok: true,
    total_in_library: includeDuplicates ? rows.length : canonicalTotal,
    total_raw_items: rows.length,
    duplicates_hidden: includeDuplicates ? 0 : rows.length - canonicalTotal,
    matched_count: filtered.length,
    collections: Array.from(collectionsSet).sort(),
    items: filtered,
  };
}

export function queryPaperAbstracts(db, paperKeys, { includeToc = false, maxAbstractChars = 1600 } = {}) {
  if (!hasPapersTable(db)) {
    return { ok: false, error: "Paper library not initialized." };
  }
  const cleanKeys = (Array.isArray(paperKeys) ? paperKeys : [paperKeys])
    .map((k) => String(k || "").trim())
    .filter(Boolean)
    .slice(0, 40);
  if (!cleanKeys.length) {
    return { ok: false, error: "paper_keys must contain at least 1 Zotero paper_key." };
  }
  const cols = getTableColumns(db, "papers");
  const dtSelect = cols.has("doc_type") ? "COALESCE(doc_type, 'paper') AS doc_type" : "'paper' AS doc_type";
  const dupSelect = cols.has("duplicate_of") ? "COALESCE(duplicate_of, '') AS duplicate_of" : "'' AS duplicate_of";

  const ph = cleanKeys.map(() => "?").join(",");
  const rows = db
    .prepare(
      `SELECT paper_key, attachment_key, title, year, venue, doi, ieee_citation, collections_json,
              abstract, fulltext_path, fulltext_parser, fulltext_chars, toc_json,
              figure_count, table_count, vector_ready, zotero_uri, ${dtSelect}, ${dupSelect}
       FROM papers
       WHERE paper_key IN (${ph}) OR attachment_key IN (${ph})`
    )
    .all(...cleanKeys, ...cleanKeys);

  const byKey = new Map();
  for (const r of rows) {
    byKey.set(r.paper_key, r);
    if (r.attachment_key && !byKey.has(r.attachment_key)) byKey.set(r.attachment_key, r);
  }

  const maxAbs = Number(maxAbstractChars);
  const items = [];
  const missing = [];
  for (const k of cleanKeys) {
    const r = byKey.get(k);
    if (!r) {
      missing.push(k);
      continue;
    }
    let abs = r.abstract || "(No abstract stored; call paper_read to inspect fulltext directly.)";
    if (Number.isFinite(maxAbs) && maxAbs > 0 && abs.length > maxAbs) {
      abs = abs.slice(0, maxAbs) + "...";
    }
    const item = {
      paper_key: r.paper_key,
      ieee_citation: r.ieee_citation,
      year: r.year,
      venue: r.venue,
      doi: r.doi || "",
      doc_type: r.doc_type || "paper",
      collections: safeJson(r.collections_json, []),
      abstract: abs,
      fulltext_ready: Number(r.fulltext_chars || 0) > 0,
      fulltext_chars: Number(r.fulltext_chars || 0),
      fulltext_parser: r.fulltext_parser || "none",
      fulltext_path: r.fulltext_path || null,
      figure_count: Number(r.figure_count || 0),
      table_count: Number(r.table_count || 0),
      vector_ready: Boolean(r.vector_ready),
      zotero_uri: r.zotero_uri,
    };
    if (r.duplicate_of) item.duplicate_of = r.duplicate_of;
    if (includeToc) {
      item.section_outline = safeJson(r.toc_json, [])
        .map((t) => t.heading)
        .slice(0, 20);
    }
    items.push(item);
  }

  return {
    ok: true,
    count: items.length,
    missing_keys: missing,
    workflow_note:
      "Abstracts are for relevance screening only. Do NOT draw final scientific conclusions or quantitative parameters from abstracts alone — read fulltext via paper_read and inspect verbatim figure captions + images via paper_figures.",
    items,
  };
}

function parseHeadingNumberInfo(heading) {
  const h = String(heading || "").trim();
  const rom = /^(I|II|III|IV|V|VI|VII|VIII|IX|X)\.\s+/.exec(h);
  if (rom) {
    return { kind: "roman", numPrefix: rom[1], numDepth: 1 };
  }
  const alpha = /^([A-Z])\.\s+/.exec(h);
  if (alpha) {
    return { kind: "alpha", numPrefix: alpha[1], numDepth: 2 };
  }
  const m = /^(\d+(?:\.\d+)*)\b/.exec(h);
  if (m) {
    const parts = m[1].split(".");
    return { kind: "arabic", numPrefix: m[1], numDepth: parts.length };
  }
  return { kind: "plain", numPrefix: null, numDepth: null };
}

function parseMarkdownHeadings(text) {
  const headings = [];
  const lines = text.split("\n");
  let offset = 0;
  let inFence = false;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();
    if (trimmed.startsWith("```")) {
      inFence = !inFence;
    } else if (!inFence) {
      const m = HEADING_LINE_RE.exec(line);
      if (m) {
        const heading = m[2].replace(/\s+/g, " ").trim();
        if (heading.length >= 2 && heading.length <= 180) {
          const info = parseHeadingNumberInfo(heading);
          headings.push({
            level: m[1].length,
            heading,
            norm: normalizeSearchText(heading),
            kind: info.kind,
            numPrefix: info.numPrefix,
            numDepth: info.numDepth,
            offset,
          });
        }
      }
    }
    offset += line.length + 1;
  }
  return headings;
}

export function queryPaperRead(
  db,
  { paperKey, section = null, offset = 0, maxChars = 16000, includeToc = null, includeMineruParse = null }
) {
  if (!hasPapersTable(db)) {
    return { ok: false, error: "Paper library not initialized." };
  }
  const key = String(paperKey || "").trim();
  if (!key) return { ok: false, error: "Missing paper_key." };

  const r = db
    .prepare(
      `SELECT paper_key, title, ieee_citation, pdf_path, fulltext_path, fulltext_chars,
              fulltext_parser, toc_json, figure_count, table_count, zotero_uri
       FROM papers
       WHERE paper_key = ? OR attachment_key = ?
       LIMIT 1`
    )
    .get(key, key);
  if (!r) return { ok: false, error: `Paper not found: ${key}` };

  if (!r.fulltext_path || !fs.existsSync(r.fulltext_path)) {
    return {
      ok: false,
      error: `Cached fulltext not available for ${r.paper_key}. Run paper_maintain(action='sync') to parse PDF once and cache fulltext.`,
      paper_key: r.paper_key,
      ieee_citation: r.ieee_citation,
      pdf_path: r.pdf_path || null,
    };
  }

  const s = loadAtlasPaperSettings();
  const keepMineru = includeMineruParse === null || includeMineruParse === undefined
    ? Boolean(s.paper_figures_include_mineru_parse)
    : Boolean(includeMineruParse);
  const rawText = fs.readFileSync(r.fulltext_path, "utf8");
  const text = keepMineru ? rawText : stripHallucinatedDetails(rawText);
  const totalChars = text.length;
  const clampedMax = Math.max(800, Math.min(Number(maxChars) || 16000, 48000));
  const headings = parseMarkdownHeadings(text);
  const tocOut = headings.length
    ? headings.map(({ level, heading, offset: off }) => ({ level, heading, offset: off }))
    : safeJson(r.toc_json, []);

  if (section && String(section).trim().toLowerCase() === "toc") {
    return {
      ok: true,
      paper_key: r.paper_key,
      ieee_citation: r.ieee_citation,
      fulltext_parser: r.fulltext_parser,
      fulltext_path: r.fulltext_path,
      fulltext_uri: toFileUri(r.fulltext_path),
      pdf_path: r.pdf_path || null,
      zotero_uri: r.zotero_uri,
      total_chars: totalChars,
      figure_count: Number(r.figure_count || 0),
      table_count: Number(r.table_count || 0),
      toc: tocOut.slice(0, 250),
      content: "",
    };
  }

  let startOffset = Math.max(0, Number(offset) || 0);
  let sliceLimitEnd = totalChars;
  let matchedSection = null;
  let sectionMatchMode = null;

  if (section && String(section).trim()) {
    const secRaw = String(section).trim();
    const secNorm = normalizeSearchText(secRaw);
    const secTokens = secNorm.split(" ").filter(Boolean);

    // Prefer exact/prefix/substring match on REAL Markdown headings (never printed TOC lines!)
    let hitIdx = headings.findIndex((h) => h.norm === secNorm);
    if (hitIdx < 0) hitIdx = headings.findIndex((h) => h.norm.startsWith(secNorm));
    if (hitIdx < 0) hitIdx = headings.findIndex((h) => h.norm.includes(secNorm));
    if (hitIdx < 0 && secTokens.length > 1) {
      hitIdx = headings.findIndex((h) => secTokens.every((tok) => h.norm.includes(tok)));
    }

    if (hitIdx >= 0) {
      const h = headings[hitIdx];
      const baseStart = h.offset;
      // Stop cleanly at the next sibling/higher heading — handles MinerU flat '#' Roman -> Alpha -> Arabic hierarchy (e.g. II. -> B. -> 1. -> 2. -> C.)!
      let boundEnd = totalChars;
      const headingLineEnd = text.indexOf("\n", baseStart);
      const bodyAfterHeadingStart = headingLineEnd >= 0 ? headingLineEnd + 1 : baseStart + h.heading.length + 2;
      for (let j = hitIdx + 1; j < headings.length; j++) {
        const nh = headings[j];
        // Child decimal subsection (e.g. '3' -> '3.1', '3.2')
        if (h.kind === "arabic" && nh.kind === "arabic" && h.numPrefix && nh.numPrefix && nh.numPrefix.startsWith(h.numPrefix + ".")) {
          continue;
        }
        // APS/PRB style: Roman ('II.') contains Alpha ('A.', 'B.') and Arabic ('1.', '2.'); Alpha ('B.') contains Arabic ('1.', '2.')
        if (h.kind === "roman" && (nh.kind === "alpha" || nh.kind === "arabic")) {
          continue;
        }
        if (h.kind === "alpha" && nh.kind === "arabic") {
          continue;
        }
        // If matched heading was a bare container immediately followed by sub-headings (< 60 body chars), advance past sub-headings of a different style
        const bodySoFar = text.slice(bodyAfterHeadingStart, nh.offset).trim().length;
        if (bodySoFar < 60 && nh.kind !== h.kind && nh.kind !== "roman" && !REF_HEADING_RE.test(nh.heading)) {
          continue;
        }
        if (h.kind === "arabic" && nh.kind === "arabic" && h.numDepth !== null && nh.numDepth !== null) {
          if (nh.numDepth <= h.numDepth) {
            boundEnd = nh.offset;
            break;
          }
          continue;
        }
        if (h.kind === "alpha" && nh.kind === "alpha") {
          boundEnd = nh.offset;
          break;
        }
        if (h.kind === "roman" && nh.kind === "roman") {
          boundEnd = nh.offset;
          break;
        }
        if (nh.level <= h.level) {
          boundEnd = nh.offset;
          break;
        }
      }
      startOffset = Math.min(boundEnd, baseStart + Math.max(0, Number(offset) || 0));
      sliceLimitEnd = boundEnd;
      matchedSection = h.heading;
      sectionMatchMode = "heading_bounded";
    } else {
      const idx = text.toLowerCase().indexOf(secRaw.toLowerCase());
      if (idx >= 0) {
        startOffset = Math.max(0, idx - 120);
        matchedSection = secRaw;
        sectionMatchMode = "text_fallback";
      } else {
        sectionMatchMode = "not_found";
      }
    }
  }

  const endOffset = Math.min(sliceLimitEnd, startOffset + clampedMax);
  const slice = text.slice(startOffset, endOffset);
  const hasMoreInScope = endOffset < sliceLimitEnd;
  const hasMoreDoc = endOffset < totalChars;

  // Avoid repeating TOC on paginated reads (offset > 0) or targeted section reads unless explicitly requested
  const wantToc = includeToc === true || (includeToc === null && startOffset === 0 && !section);

  const out = {
    ok: true,
    paper_key: r.paper_key,
    ieee_citation: r.ieee_citation,
    fulltext_parser: r.fulltext_parser,
    fulltext_path: r.fulltext_path,
    fulltext_uri: toFileUri(r.fulltext_path),
    pdf_path: r.pdf_path || null,
    zotero_uri: r.zotero_uri,
    total_chars: totalChars,
    offset: startOffset,
    returned_chars: slice.length,
    section_end_offset: sectionMatchMode === "heading_bounded" ? sliceLimitEnd : null,
    next_offset: hasMoreInScope ? endOffset : null,
    has_more: hasMoreInScope,
    has_more_in_document: hasMoreDoc,
    matched_section: matchedSection,
    section_match_mode: sectionMatchMode,
    figure_count: Number(r.figure_count || 0),
    table_count: Number(r.table_count || 0),
    content: slice,
  };
  if (wantToc) {
    out.toc = tocOut.slice(0, 25);
  }
  return out;
}

function querySinglePaperFigures(db, key, { kind = "all", figIndex = null, includeMineruParse = false, figCols }) {
  const p = db
    .prepare("SELECT paper_key, title, ieee_citation, zotero_uri FROM papers WHERE paper_key = ? OR attachment_key = ? LIMIT 1")
    .get(key, key);
  if (!p) return { ok: false, paper_key: key, error: `Paper not found: ${key}` };

  const conds = ["paper_key = ?"];
  const params = [p.paper_key];
  if (kind && kind !== "all") {
    conds.push("kind = ?");
    params.push(String(kind).toLowerCase());
  }
  if (figIndex !== null && figIndex !== undefined && Number.isFinite(Number(figIndex))) {
    conds.push("fig_index = ?");
    params.push(Number(figIndex));
  }

  const extraSel = [
    figCols.has("figure_label") ? "COALESCE(figure_label, '') AS figure_label" : "'' AS figure_label",
    figCols.has("caption_source") ? "COALESCE(caption_source, '') AS caption_source" : "'' AS caption_source",
  ].join(", ");

  const rows = db
    .prepare(
      `SELECT fig_index, kind, sub_type, page_idx, caption, extracted_table_md, image_path, ${extraSel}
       FROM paper_figures
       WHERE ${conds.join(" AND ")}
       ORDER BY fig_index ASC`
    )
    .all(...params);

  const items = rows.map((r) => {
    const rawParse = String(r.extracted_table_md || "").trim();
    const item = {
      fig_index: r.fig_index,
      kind: r.kind,
      sub_type: r.sub_type || null,
      figure_label: r.figure_label || null,
      page_no: r.page_idx !== null && r.page_idx !== undefined ? Number(r.page_idx) + 1 : null,
      caption: r.caption || "",
      caption_source: r.caption_source || (r.caption ? "mineru_caption" : "none"),
      image_path: r.image_path || null,
      image_exists: Boolean(r.image_path && fs.existsSync(r.image_path)),
      has_mineru_parse: Boolean(rawParse),
    };
    // Caption-first design: MinerU auto-parsed chart/table text is unverified reference only (opt-in!)
    if (includeMineruParse && rawParse) {
      item.mineru_parsed_reference = rawParse;
      item.mineru_parse_warning = "UNVERIFIED auto-parsed output from MinerU (may hallucinate axes/values on charts). Verify against image_path via multimodal read_file.";
    }
    return item;
  });

  return {
    ok: true,
    paper_key: p.paper_key,
    ieee_citation: p.ieee_citation,
    count: items.length,
    items,
  };
}

export function queryPaperFigures(
  db,
  { paperKey = null, paperKeys = null, kind = "all", figIndex = null, includeMineruParse = null } = {}
) {
  if (!hasPapersTable(db)) {
    return { ok: false, error: "Paper library not initialized." };
  }
  const s = loadAtlasPaperSettings();
  const effIncludeMineru = includeMineruParse === null || includeMineruParse === undefined
    ? Boolean(s.paper_figures_include_mineru_parse)
    : Boolean(includeMineruParse);
  const rawList = [];
  if (Array.isArray(paperKeys) && paperKeys.length) {
    rawList.push(...paperKeys);
  }
  if (paperKey) {
    rawList.push(paperKey);
  }
  const cleanKeys = Array.from(
    new Set(
      rawList
        .flatMap((k) => String(k || "").split(","))
        .map((k) => k.trim())
        .filter(Boolean)
    )
  ).slice(0, 15);

  if (!cleanKeys.length) {
    return { ok: false, error: "Provide paper_key or paper_keys (1-15 Zotero keys)." };
  }

  const figCols = getTableColumns(db, "paper_figures");
  const protocolNote =
    "Caption-first figure workflow: locate target figures using verbatim original paper captions above, then batch-inspect their image_path files directly via multimodal read_file. MinerU auto-parsed chart/table text is hidden by default (unverified reference only; pass include_mineru_parse=true only if needed).";

  if (cleanKeys.length === 1) {
    const single = querySinglePaperFigures(db, cleanKeys[0], { kind, figIndex, includeMineruParse: effIncludeMineru, figCols });
    if (!single.ok) return single;
    return {
      ...single,
      include_mineru_parse: effIncludeMineru,
      figure_reading_protocol: protocolNote,
    };
  }

  const papers = [];
  const missingKeys = [];
  let totalFigures = 0;
  for (const k of cleanKeys) {
    const res = querySinglePaperFigures(db, k, { kind, figIndex, includeMineruParse: effIncludeMineru, figCols });
    if (!res.ok) {
      missingKeys.push(k);
    } else {
      papers.push(res);
      totalFigures += res.count;
    }
  }
  return {
    ok: true,
    paper_count: papers.length,
    total_figures: totalFigures,
    missing_keys: missingKeys,
    include_mineru_parse: effIncludeMineru,
    figure_reading_protocol: protocolNote,
    papers,
  };
}

function loadVectorMatrixCached() {
  const binPath = path.join(getPapersDir(), "vectors.bin");
  const metaPath = path.join(getPapersDir(), "vectors.meta.json");
  if (!fs.existsSync(binPath)) return null;
  const st = fs.statSync(binPath);
  const meta = fs.existsSync(metaPath) ? safeJson(fs.readFileSync(metaPath, "utf8"), {}) : {};
  const dim = Number(meta.dim || 4096);
  if (_vecCache && _vecCache.mtimeMs === st.mtimeMs && _vecCache.size === st.size && _vecCache.dim === dim) {
    return _vecCache;
  }
  const buf = fs.readFileSync(binPath);
  const count = Math.floor(buf.byteLength / (dim * 4));
  const data = new Float32Array(buf.buffer, buf.byteOffset, count * dim);
  _vecCache = { mtimeMs: st.mtimeMs, size: st.size, dim, count, model: meta.model || DEFAULT_EMBED_MODEL, data };
  return _vecCache;
}

async function fetchQueryEmbedding(queryText, cfg) {
  const res = await fetch(`${cfg.baseUrl}/embeddings`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${cfg.apiKey}`,
    },
    body: JSON.stringify({
      model: cfg.embeddingModel,
      input: [queryText],
      encoding_format: "float",
    }),
    signal: AbortSignal.timeout(15000),
  });
  if (!res.ok) {
    throw new Error(`SiliconFlow embeddings HTTP ${res.status}`);
  }
  const json = await res.json();
  const emb = json?.data?.[0]?.embedding;
  if (!Array.isArray(emb) || !emb.length) {
    throw new Error("Empty embedding returned by SiliconFlow");
  }
  let normSq = 0;
  for (let i = 0; i < emb.length; i++) normSq += emb[i] * emb[i];
  const inv = 1 / (Math.sqrt(normSq) || 1);
  const qVec = new Float32Array(emb.length);
  for (let i = 0; i < emb.length; i++) qVec[i] = emb[i] * inv;
  return qVec;
}

async function rerankHitsSiliconFlow(queryText, candidates, cfg, topN) {
  if (!cfg.apiKey || candidates.length <= 1) return candidates.slice(0, topN);
  try {
    const res = await fetch(`${cfg.baseUrl}/rerank`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${cfg.apiKey}`,
      },
      body: JSON.stringify({
        model: cfg.rerankModel,
        query: queryText,
        documents: candidates.map((c) => c._clean_text.slice(0, 2200)),
        top_n: Math.min(topN, candidates.length),
        return_documents: false,
      }),
      signal: AbortSignal.timeout(15000),
    });
    if (!res.ok) return candidates.slice(0, topN);
    const json = await res.json();
    const results = json?.results;
    if (!Array.isArray(results) || !results.length) return candidates.slice(0, topN);
    return results
      .map((r) => {
        const orig = candidates[Number(r.index)];
        if (!orig) return null;
        return {
          ...orig,
          rerank_score: Number((r.relevance_score ?? 0).toFixed(4)),
        };
      })
      .filter(Boolean)
      .slice(0, topN);
  } catch {
    return candidates.slice(0, topN);
  }
}

function applyPerPaperCap(items, maxPerPaper, limit) {
  const cap = Number(maxPerPaper);
  if (!Number.isFinite(cap) || cap <= 0) return items.slice(0, limit);
  const counts = new Map();
  const out = [];
  for (const it of items) {
    const n = counts.get(it.paper_key) || 0;
    if (n >= cap) continue;
    counts.set(it.paper_key, n + 1);
    out.push(it);
    if (out.length >= limit) break;
  }
  return out;
}

function formatHitOutput(it, snippetChars, compact = false) {
  const clean = it._clean_text !== undefined ? it._clean_text : stripHallucinatedDetails(it.text);
  const maxC = Number(snippetChars);
  const textOut = Number.isFinite(maxC) && maxC > 0 && clean.length > maxC ? clean.slice(0, maxC) + "..." : clean;
  const out = compact
    ? {
        paper_key: it.paper_key,
        year: it.year,
        section_heading: it.section_heading || "",
        ieee_citation: it.ieee_citation,
        text: textOut,
      }
    : {
        chunk_id: it.chunk_id,
        paper_key: it.paper_key,
        chunk_idx: it.chunk_idx,
        section_heading: it.section_heading || "",
        ieee_citation: it.ieee_citation,
        year: it.year,
        doc_type: it.doc_type || "paper",
        fulltext_path: it.fulltext_path || null,
        zotero_uri: it.zotero_uri || null,
        text: textOut,
      };
  if (it.cosine_score !== undefined) out.cosine_score = it.cosine_score;
  if (it.rerank_score !== undefined) out.rerank_score = it.rerank_score;
  if (it.score !== undefined) out.score = it.score;
  return out;
}

function ftsFallbackPaperSearch(
  db,
  queryText,
  { topK = 10, paperKeys = null, maxPerPaper = 2, includeRefs = false, includeDuplicates = false, snippetChars = null, compact = false } = {}
) {
  const tokens = (String(queryText || "").match(/[A-Za-z0-9][A-Za-z0-9._-]{1,}|[\u4e00-\u9fff]{2,}/g) || []).slice(0, 8);
  if (!tokens.length) return [];
  const ftsQuery = tokens.map((t) => `"${t.replace(/"/g, '""')}"`).join(" OR ");
  const keyFilter = Array.isArray(paperKeys) && paperKeys.length ? paperKeys.map((k) => String(k).trim()).filter(Boolean) : null;
  const pCols = getTableColumns(db, "papers");
  const dupClause = !includeDuplicates && !keyFilter && pCols.has("duplicate_of") ? "AND COALESCE(p.duplicate_of, '') = ''" : "";
  const mediaClause = !includeDuplicates && !keyFilter && pCols.has("doc_type") ? "AND COALESCE(p.doc_type, 'paper') != 'media'" : "";
  const dtSel = pCols.has("doc_type") ? "COALESCE(p.doc_type, 'paper') AS doc_type" : "'paper' AS doc_type";

  try {
    const fetchLim = Math.max(topK * 5, 40);
    const keyClause = keyFilter ? `AND c.paper_key IN (${keyFilter.map(() => "?").join(",")})` : "";
    const sql = `
      SELECT c.chunk_id, c.paper_key, c.chunk_idx, c.section_heading, c.text,
             p.ieee_citation, p.title, p.year, p.fulltext_path, p.zotero_uri, ${dtSel},
             bm25(paper_chunks_fts) AS rank_score
      FROM paper_chunks_fts f
      JOIN paper_chunks c ON c.chunk_id = f.chunk_id
      JOIN papers p ON p.paper_key = c.paper_key
      WHERE paper_chunks_fts MATCH ? ${keyClause} ${dupClause} ${mediaClause}
      ORDER BY rank_score ASC
      LIMIT ?`;
    const params = keyFilter ? [ftsQuery, ...keyFilter, fetchLim] : [ftsQuery, fetchLim];
    const raw = db
      .prepare(sql)
      .all(...params)
      .map((r) => {
        const clean = stripHallucinatedDetails(r.text);
        return {
          chunk_id: r.chunk_id,
          paper_key: r.paper_key,
          chunk_idx: r.chunk_idx,
          section_heading: r.section_heading || "",
          ieee_citation: r.ieee_citation,
          year: r.year,
          doc_type: r.doc_type || "paper",
          fulltext_path: r.fulltext_path || null,
          zotero_uri: r.zotero_uri || null,
          score: Number((-Number(r.rank_score || 0)).toFixed(4)),
          _clean_text: clean,
        };
      })
      .filter((r) => r._clean_text.length >= 25 && (includeRefs || !isReferenceChunk(r.section_heading, r._clean_text)));
    return applyPerPaperCap(raw, maxPerPaper, topK).map((h) => formatHitOutput(h, snippetChars, compact));
  } catch {
    return [];
  }
}

export async function queryPaperVectorSearch(
  db,
  {
    query,
    topK = 10,
    paperKeys = null,
    rerank = null,
    maxPerPaper = null,
    includeRefs = null,
    includeDuplicates = false,
    snippetChars = null,
    compact = false,
  } = {}
) {
  const t0 = performance.now();
  if (!hasPapersTable(db)) {
    return { ok: false, error: "Paper library not initialized." };
  }
  const s = loadAtlasPaperSettings();
  const effRerank = rerank === null || rerank === undefined ? Boolean(s.paper_enable_rerank) : Boolean(rerank);
  const effMaxPerPaper = maxPerPaper === null || maxPerPaper === undefined
    ? Number.isFinite(Number(s.paper_vsearch_max_per_paper)) ? Number(s.paper_vsearch_max_per_paper) : 2
    : Number(maxPerPaper);
  const effIncludeRefs = includeRefs === null || includeRefs === undefined ? Boolean(s.paper_vsearch_include_refs) : Boolean(includeRefs);
  const qClean = String(query || "").trim();
  if (!qClean) return { ok: false, error: "Query must not be empty." };
  const k = Math.max(1, Math.min(Number(topK) || 10, 30));
  const rawKeys = Array.isArray(paperKeys) && paperKeys.length
    ? paperKeys.map((x) => String(x).trim()).filter(Boolean)
    : null;

  // Resolve paperKeys (supports paper_key or attachment_key)
  let allowedKeys = null;
  if (rawKeys && rawKeys.length) {
    const ph = rawKeys.map(() => "?").join(",");
    const resolved = db
      .prepare(`SELECT paper_key FROM papers WHERE paper_key IN (${ph}) OR attachment_key IN (${ph})`)
      .all(...rawKeys, ...rawKeys)
      .map((r) => r.paper_key);
    allowedKeys = new Set(resolved.length ? resolved : rawKeys);
  }

  const sf = loadSiliconFlowConfig();
  const vecMat = loadVectorMatrixCached();
  const ftsOpts = {
    topK: k,
    paperKeys: allowedKeys ? Array.from(allowedKeys) : null,
    maxPerPaper: effMaxPerPaper,
    includeRefs: effIncludeRefs,
    includeDuplicates,
    snippetChars,
    compact,
  };

  if (sf.offlineMode || !sf.apiKey || !vecMat || vecMat.count === 0) {
    const ftsHits = ftsFallbackPaperSearch(db, qClean, ftsOpts);
    return {
      ok: true,
      query: qClean,
      search_mode: "fts_fallback",
      fallback_reason: sf.offlineMode ? "offline_mode_enabled" : (!sf.apiKey ? "siliconflow_api_key_missing" : "vectors_bin_empty"),
      elapsed_ms: Number((performance.now() - t0).toFixed(1)),
      count: ftsHits.length,
      hits: ftsHits,
    };
  }

  let qVec;
  try {
    qVec = await fetchQueryEmbedding(qClean, sf);
  } catch (err) {
    const ftsHits = ftsFallbackPaperSearch(db, qClean, ftsOpts);
    return {
      ok: true,
      query: qClean,
      search_mode: "fts_fallback",
      fallback_reason: String(err?.message || err),
      elapsed_ms: Number((performance.now() - t0).toFixed(1)),
      count: ftsHits.length,
      hits: ftsHits,
    };
  }

  const dim = vecMat.dim;
  if (qVec.length !== dim) {
    const ftsHits = ftsFallbackPaperSearch(db, qClean, ftsOpts);
    return {
      ok: true,
      query: qClean,
      search_mode: "fts_fallback",
      fallback_reason: `vector_dim_mismatch:${qVec.length}!=${dim}`,
      elapsed_ms: Number((performance.now() - t0).toFixed(1)),
      count: ftsHits.length,
      hits: ftsHits,
    };
  }

  // Optional row restriction if paperKeys supplied
  let candidateRows = null;
  if (allowedKeys && allowedKeys.size > 0) {
    const ph = Array.from(allowedKeys).map(() => "?").join(",");
    candidateRows = db
      .prepare(`SELECT vector_row FROM paper_chunks WHERE vector_row IS NOT NULL AND paper_key IN (${ph})`)
      .all(...Array.from(allowedKeys))
      .map((r) => Number(r.vector_row))
      .filter((n) => n >= 0 && n < vecMat.count);
  }

  // Broad initial cosine pool so duplicate / Reference / maxPerPaper filtering never starves top-K
  const rawPoolSize = Math.min(160, Math.max(k * 8, 48));
  const data = vecMat.data;
  const scored = [];

  if (candidateRows) {
    for (const row of candidateRows) {
      const base = row * dim;
      let dot = 0;
      for (let d = 0; d < dim; d++) dot += data[base + d] * qVec[d];
      scored.push({ row, score: dot });
    }
  } else {
    for (let row = 0; row < vecMat.count; row++) {
      const base = row * dim;
      let dot = 0;
      for (let d = 0; d < dim; d++) dot += data[base + d] * qVec[d];
      scored.push({ row, score: dot });
    }
  }

  scored.sort((a, b) => b.score - a.score);
  const topScored = scored.slice(0, rawPoolSize);
  if (!topScored.length) {
    return {
      ok: true,
      query: qClean,
      search_mode: "vector_cosine",
      model: sf.embeddingModel,
      elapsed_ms: Number((performance.now() - t0).toFixed(1)),
      count: 0,
      hits: [],
    };
  }

  const pCols = getTableColumns(db, "papers");
  const dupSel = pCols.has("duplicate_of") ? "COALESCE(p.duplicate_of, '') AS duplicate_of" : "'' AS duplicate_of";
  const dtSel = pCols.has("doc_type") ? "COALESCE(p.doc_type, 'paper') AS doc_type" : "'paper' AS doc_type";

  const phRows = topScored.map(() => "?").join(",");
  const metaRows = db
    .prepare(
      `SELECT c.chunk_id, c.paper_key, c.chunk_idx, c.section_heading, c.text, c.vector_row,
              p.ieee_citation, p.title, p.year, p.fulltext_path, p.zotero_uri, ${dupSel}, ${dtSel}
       FROM paper_chunks c
       JOIN papers p ON p.paper_key = c.paper_key
       WHERE c.vector_row IN (${phRows})`
    )
    .all(...topScored.map((s) => s.row));

  const byVecRow = new Map(metaRows.map((m) => [Number(m.vector_row), m]));
  const filtered = [];
  for (const s of topScored) {
    const m = byVecRow.get(s.row);
    if (!m) continue;
    if (!includeDuplicates && !allowedKeys && m.duplicate_of) continue;
    if (!includeDuplicates && !allowedKeys && m.doc_type === "media") continue;
    const cleanText = stripHallucinatedDetails(m.text);
    if (cleanText.length < 25) continue;
    if (!effIncludeRefs && isReferenceChunk(m.section_heading, cleanText)) continue;
    filtered.push({
      chunk_id: m.chunk_id,
      paper_key: m.paper_key,
      chunk_idx: m.chunk_idx,
      section_heading: m.section_heading || "",
      ieee_citation: m.ieee_citation,
      year: m.year,
      doc_type: m.doc_type || "paper",
      fulltext_path: m.fulltext_path || null,
      zotero_uri: m.zotero_uri || null,
      cosine_score: Number(s.score.toFixed(4)),
      _clean_text: cleanText,
    });
  }

  // Enforce relaxed per-paper cap before rerank (tight pool for scoped keys -> fast!)
  const preCap = allowedKeys && allowedKeys.size <= 3 ? 0 : Math.max(Number(effMaxPerPaper) || 0, 0);
  const rerankPoolMax = allowedKeys ? Math.min(18, Math.max(k * 2, 10)) : Math.min(32, Math.max(k * 3, 18));
  let candidates = preCap > 0
    ? applyPerPaperCap(filtered, preCap + 1, rerankPoolMax)
    : filtered.slice(0, rerankPoolMax);

  let usedRerank = false;
  if (effRerank && candidates.length > 1) {
    const reranked = await rerankHitsSiliconFlow(qClean, candidates, sf, Math.min(candidates.length, Math.max(k * 2, k)));
    usedRerank = Boolean(reranked[0] && reranked[0].rerank_score !== undefined);
    candidates = reranked;
  }

  // Apply final strict maxPerPaper diversity cap unless user scoped to 1-2 explicit keys and didn't request a cap
  const effectiveCap = allowedKeys && allowedKeys.size <= 2 && effMaxPerPaper === 2 ? 0 : effMaxPerPaper;
  const finalHits = applyPerPaperCap(candidates, effectiveCap, k).map((h) => formatHitOutput(h, snippetChars, compact));

  return {
    ok: true,
    query: qClean,
    search_mode: usedRerank ? "vector_cosine+rerank" : "vector_cosine",
    model: sf.embeddingModel,
    rerank_model: usedRerank ? sf.rerankModel : null,
    max_per_paper: effectiveCap,
    references_excluded: !effIncludeRefs,
    vectors_scanned: candidateRows ? candidateRows.length : vecMat.count,
    elapsed_ms: Number((performance.now() - t0).toFixed(1)),
    count: finalHits.length,
    hits: finalHits,
  };
}

export function queryPaperGrep(
  db,
  {
    pattern,
    isRegex = false,
    paperKeys = null,
    includeDuplicates = false,
    includeRefs = false,
    maxPerPaper = 3,
    limit = 25,
    contextChars = 120,
    compact = false,
  } = {}
) {
  const t0 = performance.now();
  if (!hasPapersTable(db)) {
    return { ok: false, error: "Paper library not initialized." };
  }
  const pat = String(pattern || "").trim();
  if (!pat) return { ok: false, error: "Pattern must not be empty." };

  let re;
  try {
    re = isRegex ? new RegExp(pat, "i") : new RegExp(pat.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i");
  } catch (err) {
    return { ok: false, error: `Invalid regex pattern: ${err?.message || err}` };
  }

  const pCols = getTableColumns(db, "papers");
  const conds = ["fulltext_path != ''", "fulltext_chars > 0"];
  const params = [];
  const rawKeys = Array.isArray(paperKeys) && paperKeys.length
    ? paperKeys.map((k) => String(k).trim()).filter(Boolean)
    : null;
  if (rawKeys) {
    const ph = rawKeys.map(() => "?").join(",");
    conds.push(`(paper_key IN (${ph}) OR attachment_key IN (${ph}))`);
    params.push(...rawKeys, ...rawKeys);
  } else if (!includeDuplicates && pCols.has("duplicate_of")) {
    conds.push("COALESCE(duplicate_of, '') = ''");
  }

  const papers = db
    .prepare(
      `SELECT paper_key, ieee_citation, year, fulltext_path, zotero_uri
       FROM papers
       WHERE ${conds.join(" AND ")}
       ORDER BY year DESC, paper_key ASC`
    )
    .all(...params);

  const capPerPaper = Math.max(1, Math.min(Number(maxPerPaper) || 3, 20));
  const maxTotal = Math.max(1, Math.min(Number(limit) || 25, 100));
  const ctxHalf = Math.max(40, Math.min(Number(contextChars) || 140, 320));

  const matches = [];
  let papersMatched = 0;
  let filesScanned = 0;

  for (const p of papers) {
    if (!p.fulltext_path || !fs.existsSync(p.fulltext_path)) continue;
    filesScanned++;
    let raw;
    try {
      raw = fs.readFileSync(p.fulltext_path, "utf8");
    } catch {
      continue;
    }
    const clean = stripHallucinatedDetails(raw);
    if (!re.test(clean)) continue;

    const lines = clean.split("\n");
    let curHeading = "";
    let hitsInPaper = 0;

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const hm = HEADING_LINE_RE.exec(line);
      if (hm) {
        curHeading = hm[2].replace(/\s+/g, " ").trim().slice(0, 140);
      }
      if (!includeRefs && curHeading && REF_HEADING_RE.test(curHeading)) continue;
      const m = re.exec(line);
      if (!m) continue;
      if (hitsInPaper === 0) papersMatched++;
      hitsInPaper++;
      const pos = m.index;
      const start = Math.max(0, pos - ctxHalf);
      const end = Math.min(line.length, pos + m[0].length + ctxHalf);
      const snippet = (start > 0 ? "..." : "") + line.slice(start, end).trim() + (end < line.length ? "..." : "");
      matches.push(
        compact
          ? {
              paper_key: p.paper_key,
              year: p.year,
              line: i + 1,
              section_heading: curHeading,
              snippet,
            }
          : {
              paper_key: p.paper_key,
              year: p.year,
              ieee_citation: p.ieee_citation,
              fulltext_path: p.fulltext_path,
              line: i + 1,
              section_heading: curHeading,
              match: m[0],
              snippet,
            }
      );
      if (hitsInPaper >= capPerPaper || matches.length >= maxTotal) break;
    }
    if (matches.length >= maxTotal) break;
  }

  return {
    ok: true,
    pattern: pat,
    is_regex: Boolean(isRegex),
    files_scanned: filesScanned,
    papers_matched: papersMatched,
    count: matches.length,
    truncated: matches.length >= maxTotal,
    elapsed_ms: Number((performance.now() - t0).toFixed(1)),
    matches,
  };
}
