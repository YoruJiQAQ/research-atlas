import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { z } from "zod";

const ToggleAuxPaneResult = z.object({ isError: z.boolean().optional() }).passthrough();

const MODALITIES = [
  { id: "all", label: "All" },
  { id: "doc", label: "Docs" },
  { id: "session", label: "Sessions" },
  { id: "slide", label: "Slides" },
  { id: "media", label: "Media" },
  { id: "code", label: "Code" },
];

const state = {
  view: "search", // search | orbit | sessions
  overview: null,
  dashboardUrl: "http://127.0.0.1:8765",
  query: "",
  modality: "all",
  mode: "local", // local | deepseek
  searchResult: null,
  searching: false,
  sessionQuery: "",
  sessionAgent: "all",
  locateResult: null,
  locating: false,
  selectedProject: null,
  loadingProject: false,
  loading: false,
  error: null,
  toast: null,
  caps: {
    serverTools: false,
    openLinks: false,
    updateModelContext: false,
  },
  attachedPills: [],
};

const root = document.getElementById("app");
const app = new App({ name: "Research Atlas", version: "0.1.0-beta.1" }, {});

let toastTimer = null;
let searchDebounce = null;
let locateDebounce = null;

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  state.toast = msg;
  render();
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    state.toast = null;
    render();
  }, 3200);
}

function relTime(iso) {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso.slice(0, 10);
  const days = Math.floor((Date.now() - ts) / 86400000);
  if (days <= 0) return "today";
  if (days === 1) return "1d ago";
  if (days < 30) return `${days}d ago`;
  return `${Math.floor(days / 30)}mo ago`;
}

function badgeClass(kind) {
  if (kind === "anchor" || kind === "conversation" || kind === "session") return "badge badge-session";
  if (kind === "slide") return "badge badge-slide";
  if (kind === "media") return "badge badge-media";
  if (kind === "project") return "badge badge-project";
  return "badge badge-doc";
}

function applyBootstrapPayload(payload) {
  if (!payload || typeof payload !== "object") return;
  if (payload.dashboardUrl) state.dashboardUrl = payload.dashboardUrl;
  if (payload.view) state.view = payload.view;
  if (typeof payload.query === "string" && payload.query) state.query = payload.query;
  if (payload.overview) state.overview = payload.overview;
  if (payload.initialSearch) state.searchResult = payload.initialSearch;
  if (payload.selectedProject) state.selectedProject = payload.selectedProject;
  state.error = payload.ok === false ? payload.error || "Index not initialized" : null;
  state.loading = false;
  render();
}

function syncHostContext(ctx) {
  if (!ctx) return;
  if (ctx.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.dataset.theme = ctx.theme;
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
}

async function refreshBootstrap() {
  if (!state.caps.serverTools) return;
  state.loading = true;
  render();
  try {
    const res = await app.callServerTool({
      name: "atlas_app_bootstrap",
      arguments: { view: state.view, query: state.query || undefined },
    });
    applyBootstrapPayload(res?.structuredContent);
  } catch (err) {
    state.loading = false;
    state.error = err instanceof Error ? err.message : String(err);
    render();
  }
}

async function runSearch() {
  const q = state.query.trim();
  if (!q) {
    state.searchResult = null;
    state.searching = false;
    render();
    return;
  }
  if (!state.caps.serverTools) return;
  state.searching = true;
  render();
  try {
    const res = await app.callServerTool({
      name: "atlas_app_search",
      arguments: {
        query: q,
        modality: state.modality,
        mode: state.mode,
        domain: "all",
        limit: 20,
      },
    });
    state.searchResult = res?.structuredContent || null;
    if (res?.isError) state.error = res?.content?.[0]?.text || "Search failed";
  } catch (err) {
    state.error = err instanceof Error ? err.message : String(err);
  } finally {
    state.searching = false;
    render();
  }
}

async function runLocate() {
  const q = state.sessionQuery.trim();
  if (!q) {
    state.locateResult = null;
    state.locating = false;
    render();
    return;
  }
  if (!state.caps.serverTools) return;
  state.locating = true;
  render();
  try {
    const res = await app.callServerTool({
      name: "atlas_app_locate",
      arguments: { query: q, agent: state.sessionAgent, limit: 15 },
    });
    state.locateResult = res?.structuredContent || null;
  } catch (err) {
    state.error = err instanceof Error ? err.message : String(err);
  } finally {
    state.locating = false;
    render();
  }
}

async function openProjectDetail(projectId) {
  if (!state.caps.serverTools) return;
  state.loadingProject = true;
  render();
  try {
    const res = await app.callServerTool({
      name: "atlas_app_project_detail",
      arguments: { project_id: projectId },
    });
    if (res?.structuredContent?.ok) {
      state.selectedProject = res.structuredContent;
    } else {
      showToast(res?.content?.[0]?.text || "Could not load project");
    }
  } catch (err) {
    showToast(err instanceof Error ? err.message : String(err));
  } finally {
    state.loadingProject = false;
    render();
  }
}

async function performProjectAction(projectId, action) {
  if (!state.caps.serverTools) return;
  try {
    const res = await app.callServerTool({
      name: "atlas_app_project_action",
      arguments: { project_id: projectId, action, snooze_days: action === "snooze" ? 14 : undefined },
    });
    if (res?.isError) {
      showToast(res?.content?.[0]?.text || `Action ${action} unavailable`);
      return;
    }
    showToast(`Applied "${action}" to ${projectId}`);
    await refreshBootstrap();
    if (state.selectedProject?.project?.id === projectId) {
      await openProjectDetail(projectId);
    }
  } catch (err) {
    showToast(err instanceof Error ? err.message : String(err));
  }
}

async function openFileInAuxPane(fileUri, label) {
  if (!fileUri) return;
  try {
    const res = await app.request(
      {
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: fileUri },
      },
      ToggleAuxPaneResult
    );
    if (res?.isError) {
      showToast(`Side-pane preview unavailable here; URI: ${fileUri}`);
    } else {
      showToast(`Opened ${label || "file"} in side pane`);
    }
  } catch {
    showToast(`Side-pane fileView unavailable on this surface (${label || fileUri})`);
  }
}

async function attachAnchorToContext({ label, text }) {
  if (!state.caps.updateModelContext) {
    showToast("Context attachment is available in conversation side-pane view.");
    return;
  }
  const existing = state.attachedPills.filter((p) => p.label !== label);
  existing.push({ label, text });
  state.attachedPills = existing.slice(-5);
  try {
    await app.updateModelContext({
      content: state.attachedPills.map((p) => ({
        type: "text",
        text: p.text,
        _meta: { "com.google.antigravity/ui": { label: p.label } },
      })),
    });
    showToast(`Attached "${label}" to your next chat message`);
  } catch (err) {
    showToast(`Attach failed: ${err instanceof Error ? err.message : String(err)}`);
  }
}

async function clearAttachedContext() {
  if (!state.caps.updateModelContext) return;
  state.attachedPills = [];
  try {
    await app.updateModelContext({ content: [] });
    showToast("Cleared attached Research Atlas anchors");
  } catch {}
}

async function openFullDashboard() {
  try {
    if (state.caps.serverTools) {
      showToast("Checking local Research Atlas dashboard…");
      await app.callServerTool({ name: "atlas_app_open_dashboard", arguments: {} });
    }
    if (state.caps.openLinks) {
      await app.openLink({ url: state.dashboardUrl });
    } else {
      showToast(`Open in browser: ${state.dashboardUrl}`);
    }
  } catch (err) {
    showToast(`Dashboard URL: ${state.dashboardUrl}`);
  }
}

function renderHitCard(hit, idx) {
  const kindLabel =
    hit.entity_kind === "anchor"
      ? `${hit.agent || "session"} · ${hit.agent === "codex" ? `ord ${hit.rollout_ordinal ?? "?"}` : `step ${hit.step_index ?? "?"}`}`
      : hit.entity_kind === "slide" && hit.slide_no != null
        ? `slide #${hit.slide_no}`
        : hit.modality || hit.entity_kind;
  const targetUri = hit.deep_link_uri || hit.file_uri || "";
  const isFile = Boolean(hit.file_uri && hit.entity_kind !== "anchor" && hit.entity_kind !== "conversation");

  return `
    <article class="card hit-card">
      <div class="hit-head">
        <span class="${badgeClass(hit.entity_kind)}">${esc(kindLabel)}</span>
        ${hit.project_name ? `<span class="chip">${esc(hit.project_name)}</span>` : ""}
        ${hit.is_canonical ? `<span class="chip chip-ok">canonical</span>` : ""}
        <span class="hit-time">${esc(relTime(hit.updated_at))}</span>
      </div>
      <div class="hit-title">${esc(hit.title || hit.rel_path || hit.ref)}</div>
      ${hit.snippet ? `<p class="hit-snippet">${esc(hit.snippet)}</p>` : ""}
      ${hit.rel_path ? `<div class="hit-path" title="${esc(hit.abs_path || hit.rel_path)}">${esc(hit.rel_path)}</div>` : ""}
      <div class="hit-actions">
        ${isFile ? `<button type="button" class="btn-sm" data-open-file="${esc(hit.file_uri)}" data-label="${esc(hit.title)}">Open in Pane</button>` : ""}
        ${
          state.caps.updateModelContext
            ? `<button type="button" class="btn-sm btn-accent" data-attach-hit="${idx}">Attach Anchor</button>`
            : ""
        }
        ${targetUri ? `<button type="button" class="btn-sm" data-copy="${esc(targetUri)}">Copy URI</button>` : ""}
      </div>
    </article>
  `;
}

function renderSearchTab() {
  const res = state.searchResult;
  const recentFiles = state.overview?.recent_files || [];
  const pillsHtml = MODALITIES.map(
    (m) =>
      `<button type="button" class="pill ${state.modality === m.id ? "pill-active" : ""}" data-mod="${m.id}">${esc(m.label)}</button>`
  ).join("");

  let bodyHtml = "";
  if (state.searching) {
    bodyHtml = `<div class="empty-box">Searching Research Atlas…</div>`;
  } else if (res) {
    const dsBox =
      res.deepseek?.used && res.deepseek.answer_markdown
        ? `<div class="card ds-card"><div class="section-label">DeepSeek Synthesis (${esc(res.deepseek.model)})</div><div class="ds-body">${esc(res.deepseek.answer_markdown)}</div></div>`
        : res.deepseek?.fallback_reason
          ? `<div class="notice-line">${esc(res.deepseek.fallback_reason)}</div>`
          : "";
    bodyHtml = `
      <div class="meta-line">
        <span>${res.total_hits} hits · ${res.stage1_ms} ms</span>
        <span>${esc((res.channels_used || []).join(" + ") || "local")}</span>
      </div>
      ${dsBox}
      ${
        res.hits?.length
          ? `<div class="list">${res.hits.map((h, i) => renderHitCard(h, i)).join("")}</div>`
          : `<div class="empty-box">No research hits matched "${esc(res.query)}".</div>`
      }
    `;
  } else {
    bodyHtml = `
      <div class="section-label">Recent Canonical Artifacts</div>
      ${
        recentFiles.length
          ? `<div class="list">${recentFiles
              .map(
                (f, i) => `
                <article class="card hit-card">
                  <div class="hit-head">
                    <span class="badge badge-doc">${esc(f.archetype || "doc")}</span>
                    ${f.project_name ? `<span class="chip">${esc(f.project_name)}</span>` : ""}
                    <span class="hit-time">${esc(relTime(f.mtime_iso))}</span>
                  </div>
                  <div class="hit-title">${esc(f.name)}</div>
                  ${f.one_line_abstract ? `<p class="hit-snippet">${esc(f.one_line_abstract)}</p>` : ""}
                  <div class="hit-actions">
                    <button type="button" class="btn-sm" data-open-file="${esc(f.file_uri)}" data-label="${esc(f.name)}">Open in Pane</button>
                    ${state.caps.updateModelContext ? `<button type="button" class="btn-sm btn-accent" data-attach-recent="${i}">Attach</button>` : ""}
                  </div>
                </article>`
              )
              .join("")}</div>`
          : `<div class="empty-box">Type any project name, document keyword, figure caption, or session topic (e.g. <code>architecture</code> or <code>experiment-data</code>).</div>`
      }
    `;
  }

  return `
    <div class="search-bar">
      <input id="search-input" class="input" type="search" value="${esc(state.query)}" placeholder="Search docs, micrographs, slides, Antigravity & Codex…" />
      <button type="button" class="btn btn-primary" id="btn-do-search">Go</button>
    </div>
    <div class="filter-row">
      <div class="pills">${pillsHtml}</div>
      <button type="button" class="pill ${state.mode === "deepseek" ? "pill-ds" : ""}" id="btn-toggle-mode" title="Toggle Stage-2 DeepSeek synthesis">
        ${state.mode === "deepseek" ? "✦ DeepSeek" : "⚡ Local"}
      </button>
    </div>
    ${bodyHtml}
  `;
}

function renderOrbitTab() {
  const active = state.overview?.active_radar || [];
  const resurf = state.overview?.resurface_orbit || [];
  const sel = state.selectedProject;

  const detailHtml = sel
    ? `<section class="card detail-card">
        <div class="detail-head">
          <div>
            <div class="detail-title">${esc(sel.project.name)}</div>
            <div class="meta-line">${esc(sel.project.id)} · ${esc(sel.project.status)} · ${sel.project.file_count} files · ${sel.project.session_count} sessions</div>
          </div>
          <button type="button" class="btn-sm" id="btn-close-proj">Close</button>
        </div>
        ${sel.project.summary ? `<p class="hit-snippet">${esc(sel.project.summary)}</p>` : ""}
        <div class="hit-actions">
          <button type="button" class="btn-sm" data-proj-action="pin" data-pid="${esc(sel.project.id)}">${sel.project.is_pinned ? "Pinned" : "Pin"}</button>
          <button type="button" class="btn-sm" data-proj-action="snooze" data-pid="${esc(sel.project.id)}">Snooze 14d</button>
          <button type="button" class="btn-sm" data-proj-action="resume" data-pid="${esc(sel.project.id)}">Resume</button>
        </div>
        ${
          sel.project.open_loops?.length
            ? `<div class="sub-block"><div class="section-label">Open Loops</div><ul class="tight-list">${sel.project.open_loops
                .map((l) => `<li>${esc(l)}</li>`)
                .join("")}</ul></div>`
            : ""
        }
        ${
          sel.canonical_files?.length
            ? `<div class="sub-block"><div class="section-label">Canonical Files</div>${sel.canonical_files
                .slice(0, 5)
                .map(
                  (f) => `<div class="mini-row">
                    <span class="mini-name" title="${esc(f.rel_path)}">${esc(f.name)}</span>
                    <button type="button" class="btn-xs" data-open-file="${esc(f.file_uri)}" data-label="${esc(f.name)}">Open</button>
                  </div>`
                )
                .join("")}</div>`
            : ""
        }
        ${
          sel.conversations?.length
            ? `<div class="sub-block"><div class="section-label">Recent Sessions</div>${sel.conversations
                .slice(0, 4)
                .map(
                  (c) => `<div class="mini-row">
                    <span class="mini-name">[${esc(c.agent)}] ${esc(c.title || c.native_id)}</span>
                    <button type="button" class="btn-xs" data-copy="${esc(c.deep_link_uri)}">URI</button>
                  </div>`
                )
                .join("")}</div>`
            : ""
        }
      </section>`
    : "";

  return `
    ${detailHtml}
    <div class="section-label">Track 2 · Anti-Forgetting Resurface Orbit</div>
    ${
      resurf.length
        ? `<div class="list">${resurf
            .map(
              (p) => `
              <article class="card orbit-card orbit-resurf" data-open-proj="${esc(p.id)}">
                <div class="hit-head">
                  <span class="badge badge-warn">idle ${p.age_days}d</span>
                  <span class="chip">deficit ${(p.forgetting_deficit * 100).toFixed(0)}%</span>
                  <span class="hit-time">S_resurf ${p.s_resurf.toFixed(2)}</span>
                </div>
                <div class="hit-title">${esc(p.name)}</div>
                ${p.open_loops?.[0] ? `<p class="hit-snippet">${esc(p.open_loops[0])}</p>` : ""}
              </article>`
            )
            .join("")}</div>`
        : `<div class="empty-box">No dormant projects currently flagged for resurfacing.</div>`
    }

    <div class="section-label" style="margin-top:12px;">Track 1 · Active Research Radar</div>
    ${
      active.length
        ? `<div class="list">${active
            .map(
              (p) => `
              <article class="card orbit-card" data-open-proj="${esc(p.id)}">
                <div class="hit-head">
                  <span class="badge badge-project">${esc(p.status)}</span>
                  ${p.is_pinned ? `<span class="chip chip-ok">pinned</span>` : ""}
                  <span class="hit-time">S_main ${p.s_main.toFixed(2)}</span>
                </div>
                <div class="hit-title">${esc(p.name)}</div>
                <div class="meta-line">${p.file_count} files · ${p.media_count} media · ${p.session_count} sessions</div>
              </article>`
            )
            .join("")}</div>`
        : `<div class="empty-box">No indexed projects yet.</div>`
    }
  `;
}

function renderSessionsTab() {
  const anchors = state.locateResult ? state.locateResult.hits : state.overview?.recent_anchors || [];
  return `
    <div class="search-bar">
      <input id="locate-input" class="input" type="search" value="${esc(state.sessionQuery)}" placeholder="Locate Antigravity & Codex pivots (e.g. architecture, benchmark)…" />
      <button type="button" class="btn btn-primary" id="btn-do-locate">Locate</button>
    </div>
    <div class="filter-row">
      <div class="pills">
        ${["all", "antigravity", "codex"]
          .map(
            (a) =>
              `<button type="button" class="pill ${state.sessionAgent === a ? "pill-active" : ""}" data-agent="${a}">${esc(a)}</button>`
          )
          .join("")}
      </div>
      ${state.locateResult ? `<span class="meta-inline">${state.locateResult.total} anchors · ${state.locateResult.elapsed_ms} ms</span>` : ""}
    </div>
    <div class="section-label">${state.locateResult ? "Matched Reasoning Pivots" : "High-Signal Recent Anchors"}</div>
    ${
      state.locating
        ? `<div class="empty-box">Locating session coordinates…</div>`
        : anchors.length
          ? `<div class="list">${anchors
              .map((a, i) => {
                const coord = a.agent === "codex" ? `ord ${a.rollout_ordinal ?? "?"}` : `step ${a.step_index ?? "?"}`;
                return `
                  <article class="card hit-card">
                    <div class="hit-head">
                      <span class="badge badge-session">${esc(a.agent)} · ${esc(coord)}</span>
                      ${a.project_name ? `<span class="chip">${esc(a.project_name)}</span>` : ""}
                      <span class="hit-time">${esc(relTime(a.created_at))}</span>
                    </div>
                    <div class="hit-title">${esc(a.title || a.conversation_title)}</div>
                    <p class="hit-snippet">${esc(a.summary || a.excerpt || "")}</p>
                    <div class="hit-path">${esc(a.deep_link_uri)}</div>
                    <div class="hit-actions">
                      ${
                        state.caps.updateModelContext
                          ? `<button type="button" class="btn-sm btn-accent" data-attach-anchor="${i}">Attach Anchor</button>`
                          : ""
                      }
                      <button type="button" class="btn-sm" data-copy="${esc(a.deep_link_uri)}">Copy URI</button>
                    </div>
                  </article>`;
              })
              .join("")}</div>`
          : `<div class="empty-box">No conversation anchors found.</div>`
    }
  `;
}

function render() {
  const t = state.overview?.totals;
  const statsLine = t
    ? `${t.projects} projects · ${t.files} files · ${t.conversations} sessions · ${t.anchors} anchors`
    : state.loading
      ? "Loading index…"
      : "Index not yet populated";

  const attachedHtml =
    state.attachedPills.length > 0
      ? `<div class="attached-bar">
          <span>Attached (${state.attachedPills.length}): ${state.attachedPills.map((p) => esc(p.label)).join(", ")}</span>
          <button type="button" class="link-btn" id="btn-clear-attached">Clear</button>
        </div>`
      : "";

  const contentHtml =
    state.view === "orbit"
      ? renderOrbitTab()
      : state.view === "sessions"
        ? renderSessionsTab()
        : renderSearchTab();

  root.innerHTML = `
    <div class="shell">
      <header class="header">
        <div class="brand">
          <svg class="brand-glyph" viewBox="0 0 32 32" width="20" height="20" aria-hidden="true">
            <circle cx="16" cy="16" r="12" fill="none" stroke="currentColor" stroke-opacity="0.28" stroke-width="1.4" stroke-dasharray="2.5 2.5"/>
            <ellipse cx="16" cy="16" rx="13" ry="5.6" transform="rotate(-28 16 16)" fill="none" stroke="var(--ra-accent)" stroke-width="1.8"/>
            <polygon points="16,11.5 20,16 16,20.5 12,16" fill="var(--ra-amber)"/>
          </svg>
          <div>
            <div class="brand-title">Research Atlas</div>
            <div class="brand-sub">${esc(statsLine)}</div>
          </div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn" id="btn-refresh" ${state.loading ? "disabled" : ""} title="Refresh index snapshot">↻</button>
          <button type="button" class="btn btn-primary" id="btn-dashboard" title="Open full standalone Research Atlas Web Dashboard">Dashboard ↗</button>
        </div>
      </header>

      <nav class="tabs" role="tablist">
        <button type="button" class="tab ${state.view === "search" ? "tab-active" : ""}" data-tab="search">Search</button>
        <button type="button" class="tab ${state.view === "orbit" ? "tab-active" : ""}" data-tab="orbit">Orbit & Radar</button>
        <button type="button" class="tab ${state.view === "sessions" ? "tab-active" : ""}" data-tab="sessions">Sessions</button>
      </nav>

      ${state.error ? `<div class="error-box">${esc(state.error)}</div>` : ""}
      ${attachedHtml}

      <main class="main">${contentHtml}</main>

      ${state.toast ? `<div class="toast">${esc(state.toast)}</div>` : ""}

      <footer class="footer">
        <span>Read-only SQLite WAL · Zero LLM tokens in UI</span>
        <span class="mono">127.0.0.1:8765</span>
      </footer>
    </div>
  `;

  bindEvents();
}

function bindEvents() {
  document.getElementById("btn-refresh")?.addEventListener("click", () => void refreshBootstrap());
  document.getElementById("btn-dashboard")?.addEventListener("click", () => void openFullDashboard());
  document.getElementById("btn-clear-attached")?.addEventListener("click", () => void clearAttachedContext());
  document.getElementById("btn-close-proj")?.addEventListener("click", () => {
    state.selectedProject = null;
    render();
  });

  document.querySelectorAll("[data-tab]").forEach((el) => {
    el.addEventListener("click", () => {
      state.view = el.getAttribute("data-tab");
      render();
    });
  });

  const searchInput = document.getElementById("search-input");
  if (searchInput) {
    searchInput.addEventListener("input", (e) => {
      state.query = e.target.value;
      clearTimeout(searchDebounce);
      searchDebounce = setTimeout(() => void runSearch(), 220);
    });
    searchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        clearTimeout(searchDebounce);
        void runSearch();
      }
    });
  }
  document.getElementById("btn-do-search")?.addEventListener("click", () => void runSearch());

  document.querySelectorAll("[data-mod]").forEach((el) => {
    el.addEventListener("click", () => {
      state.modality = el.getAttribute("data-mod");
      if (state.query.trim()) void runSearch();
      else render();
    });
  });

  document.getElementById("btn-toggle-mode")?.addEventListener("click", () => {
    state.mode = state.mode === "local" ? "deepseek" : "local";
    if (state.query.trim()) void runSearch();
    else render();
  });

  const locateInput = document.getElementById("locate-input");
  if (locateInput) {
    locateInput.addEventListener("input", (e) => {
      state.sessionQuery = e.target.value;
      clearTimeout(locateDebounce);
      locateDebounce = setTimeout(() => void runLocate(), 240);
    });
    locateInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        clearTimeout(locateDebounce);
        void runLocate();
      }
    });
  }
  document.getElementById("btn-do-locate")?.addEventListener("click", () => void runLocate());

  document.querySelectorAll("[data-agent]").forEach((el) => {
    el.addEventListener("click", () => {
      state.sessionAgent = el.getAttribute("data-agent");
      if (state.sessionQuery.trim()) void runLocate();
      else render();
    });
  });

  document.querySelectorAll("[data-open-proj]").forEach((el) => {
    el.addEventListener("click", () => {
      const pid = el.getAttribute("data-open-proj");
      if (pid) void openProjectDetail(pid);
    });
  });

  document.querySelectorAll("[data-proj-action]").forEach((el) => {
    el.addEventListener("click", () => {
      const pid = el.getAttribute("data-pid");
      const act = el.getAttribute("data-proj-action");
      if (pid && act) void performProjectAction(pid, act);
    });
  });

  document.querySelectorAll("[data-open-file]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const uri = el.getAttribute("data-open-file");
      const label = el.getAttribute("data-label");
      void openFileInAuxPane(uri, label);
    });
  });

  document.querySelectorAll("[data-copy]").forEach((el) => {
    el.addEventListener("click", async (e) => {
      e.stopPropagation();
      const val = el.getAttribute("data-copy") || "";
      try {
        await navigator.clipboard.writeText(val);
        showToast(`Copied: ${val}`);
      } catch {
        showToast(val);
      }
    });
  });

  document.querySelectorAll("[data-attach-hit]").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.getAttribute("data-attach-hit"));
      const hit = state.searchResult?.hits?.[idx];
      if (!hit) return;
      const uri = hit.deep_link_uri || hit.file_uri || hit.rel_path || hit.ref;
      void attachAnchorToContext({
        label: `Atlas: ${(hit.title || hit.ref).slice(0, 36)}`,
        text: `[Research Atlas Anchor] (${hit.ref}) ${hit.title}\nURI: ${uri}\nSnippet: ${hit.snippet || ""}`,
      });
    });
  });

  document.querySelectorAll("[data-attach-recent]").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.getAttribute("data-attach-recent"));
      const f = state.overview?.recent_files?.[idx];
      if (!f) return;
      void attachAnchorToContext({
        label: `File: ${f.name.slice(0, 36)}`,
        text: `[Research Atlas Canonical File] ${f.name}\nURI: ${f.file_uri}\nAbstract: ${f.one_line_abstract || ""}`,
      });
    });
  });

  document.querySelectorAll("[data-attach-anchor]").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.getAttribute("data-attach-anchor"));
      const list = state.locateResult ? state.locateResult.hits : state.overview?.recent_anchors || [];
      const a = list[idx];
      if (!a) return;
      const coord = a.agent === "codex" ? `ord ${a.rollout_ordinal ?? "?"}` : `step ${a.step_index ?? "?"}`;
      void attachAnchorToContext({
        label: `${a.agent} ${coord}: ${(a.title || "").slice(0, 28)}`,
        text: `[Research Atlas Session Anchor] (${a.ref}, ${a.agent} ${coord})\nTitle: ${a.title || a.conversation_title}\nURI: ${a.deep_link_uri}\nSummary: ${a.summary || a.excerpt || ""}`,
      });
    });
  });
}

// Register handlers BEFORE connect() per MCP Apps spec
app.ontoolinput = ({ arguments: args } = {}) => {
  if (args?.view) state.view = args.view;
  if (args?.query) state.query = args.query;
  if (!state.overview) {
    state.loading = true;
    render();
  }
};

app.ontoolresult = (result) => {
  if (result?.structuredContent) {
    applyBootstrapPayload(result.structuredContent);
  } else if (result?.isError) {
    state.error = result?.content?.[0]?.text || "Tool execution failed";
    state.loading = false;
    render();
  }
};

app.onhostcontextchanged = (ctx) => {
  syncHostContext(ctx);
};

render();

(async () => {
  try {
    await app.connect();
    syncHostContext(app.getHostContext());
    const caps = app.getHostCapabilities() || {};
    state.caps = {
      serverTools: Boolean(caps.serverTools),
      openLinks: Boolean(caps.openLinks),
      updateModelContext: Boolean(caps.updateModelContext),
    };
    render();

    setTimeout(() => {
      if (!state.overview && state.caps.serverTools) {
        void refreshBootstrap();
      }
    }, 280);
  } catch (err) {
    state.error = `MCP App connection failed: ${err instanceof Error ? err.message : String(err)}`;
    render();
  }
})();
