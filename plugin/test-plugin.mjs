#!/usr/bin/env node
/**
 * Research Atlas — Isolated Temporary-Fixture Verification Test Suite.
 *
 * Creates isolated temporary directories & SQLite fixture DB using the production schema
 * with generic synthetic data (zero personal paths or machine identifiers) and tests:
 * 1. Manifest, hooks.json, lean core SKILL.md / AGENTS.md, and plugin/optional-skills/* layout.
 * 2. plugin/install.mjs in an isolated target home:
 *    - Lean default install (ONLY core research-atlas skill, 0 optional skills, notify invariant)
 *    - Opt-in install (--with-papers --with-compute --with-declutter, compact AGENTS.md < 1.5 KB)
 *    - Revert to lean core (--core-only removes unchecked optional skills cleanly)
 * 3. hooks/atlas-hook.mjs + codex/hooks/codex-atlas-hook.mjs:
 *    - Unified hook state root strictly under <ATLAS_HOME>/hook-state/<sha256[:16]>.json
 *    - ProjectPathMatcher priority parity (higher match_priority wins on overlapping paths)
 *    - Packet provenance markers, research_claims & is_user_correction prioritization
 *    - Post-trim dedup + revision-aware re-injection + wakeup dedup + stopword gate + silent Stop
 * 4. skills/research-atlas/scripts/atlas-ctl.mjs (search, timeline, detail, context, compute-*)
 * 5. server/index.mjs dual-mode MCP registration:
 *    - Lean default (fresh install): exactly 15 core tools (0 paper_* tools)
 *    - Opt-in papers enabled: exactly 22 tools (15 core + 7 paper_* tools)
 */

import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { resolveProjectForPaths, withReadOnlyDb } from "./antigravity/server/atlas-db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");
const AGY_ROOT = path.join(__dirname, "antigravity");
const CODEX_ROOT = path.join(__dirname, "codex");
const OPT_SKILLS_ROOT = path.join(__dirname, "optional-skills");
const INSTALLER_PATH = path.join(__dirname, "install.mjs");
const PY_EXE =
  process.platform === "win32"
    ? path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, "backend", ".venv", "bin", "python");

const CONV_AGY_ID = "11111111-2222-4333-8444-555555555551";
const CONV_CODEX_ID = "22222222-3333-4444-8555-666666666662";
const CONV_GUIDE_ID = "33333333-4444-4555-8666-777777777773";
const CONV_HOBBY_ID = "44444444-5555-4666-8777-888888888884";

const CORE_MCP_TOOLS = [
  "atlas_context",
  "atlas_search",
  "atlas_timeline",
  "atlas_detail",
  "atlas_media_lookup",
  "atlas_project_map",
  "atlas_guides",
  "atlas_save_guide",
  "open_atlas",
  "atlas_app_bootstrap",
  "atlas_app_search",
  "atlas_app_project_detail",
  "atlas_app_locate",
  "atlas_app_project_action",
  "atlas_app_open_dashboard",
];

const PAPER_MCP_TOOLS = [
  "paper_catalog",
  "paper_abstracts",
  "paper_read",
  "paper_figures",
  "paper_vector_search",
  "paper_grep",
  "paper_maintain",
];

function hookStatePathFor(atlasHome, convId) {
  const h = crypto.createHash("sha256").update(String(convId).trim()).digest("hex").slice(0, 16);
  return path.join(atlasHome, "hook-state", `${h}.json`);
}

function runHook(payload, envExtra = {}) {
  const t0 = performance.now();
  const res = spawnSync("node", ["--no-warnings", "hooks/atlas-hook.mjs"], {
    cwd: AGY_ROOT,
    input: JSON.stringify(payload),
    encoding: "utf8",
    env: { ...process.env, ...envExtra },
    windowsHide: true,
    timeout: 5000,
  });
  const ms = Number((performance.now() - t0).toFixed(2));
  assert.equal(res.status, 0, `Hook non-zero exit (${res.status}): stderr=${res.stderr}`);
  assert.equal((res.stderr || "").trim(), "", `Hook emitted unexpected stderr: ${res.stderr}`);
  const out = JSON.parse((res.stdout || "").trim());
  assert.equal("additionalContext" in out, false, "FORBIDDEN key additionalContext present in Antigravity hook output!");
  return { out, ms };
}

function runCodexHook(payload, envExtra = {}) {
  const res = spawnSync("node", ["--no-warnings", path.join(CODEX_ROOT, "hooks", "codex-atlas-hook.mjs")], {
    input: JSON.stringify(payload),
    encoding: "utf8",
    env: {
      ...process.env,
      RESEARCH_ATLAS_HOOK_SCRIPT: path.join(AGY_ROOT, "hooks", "atlas-hook.mjs"),
      ...envExtra,
    },
    windowsHide: true,
    timeout: 5000,
  });
  assert.equal(res.status, 0, `Codex hook non-zero exit (${res.status}): stderr=${res.stderr}`);
  assert.equal((res.stderr || "").trim(), "", `Codex hook unexpected stderr: ${res.stderr}`);
  return JSON.parse((res.stdout || "").trim());
}

function testModularInstaller(tmpRoot) {
  const fakeHome = path.join(tmpRoot, "isolated-home");
  const fakeAtlasHome = path.join(tmpRoot, "isolated-atlas-home");
  const fakeCodexDir = path.join(fakeHome, ".codex");
  fs.mkdirSync(fakeCodexDir, { recursive: true });
  fs.mkdirSync(fakeAtlasHome, { recursive: true });

  const notifyLine = 'notify = ["echo", "keep-user-notify"]';
  fs.writeFileSync(path.join(fakeCodexDir, "config.toml"), `${notifyLine}\nmodel = "test"\n`, "utf8");

  const runInst = (extraArgs) => {
    const res = spawnSync("node", ["--no-warnings", INSTALLER_PATH, ...extraArgs, "--json"], {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        RESEARCH_ATLAS_TARGET_HOME: fakeHome,
        RESEARCH_ATLAS_HOME: fakeAtlasHome,
      },
      encoding: "utf8",
      windowsHide: true,
      timeout: 30000,
    });
    assert.equal(res.status, 0, `install.mjs ${extraArgs.join(" ")} failed: ${res.stderr || res.stdout}`);
    return JSON.parse(res.stdout);
  };

  const agyPluginDir = path.join(fakeHome, ".gemini", "config", "plugins", "research-atlas");
  const agyGlobalDeclutter = path.join(fakeHome, ".gemini", "config", "skills", "visual-cognitive-declutter");
  const codexSkillsDir = path.join(fakeCodexDir, "skills");

  // 1. Fresh lean default install (no settings.json -> all optional skills false)
  const rLean = runInst(["--apply"]);
  assert.deepEqual(rLean.selected_optional_skills, {
    paper_library: false,
    compute_ops: false,
    visual_declutter: false,
  });
  assert.ok(fs.existsSync(path.join(agyPluginDir, "skills", "research-atlas", "SKILL.md")));
  assert.ok(fs.existsSync(path.join(codexSkillsDir, "research-atlas", "SKILL.md")));
  assert.equal(fs.existsSync(path.join(codexSkillsDir, "research-atlas", "scripts", "paper-db.mjs")), false);
  for (const optDir of ["atlas-paper-library", "atlas-compute-ops", "visual-cognitive-declutter"]) {
    assert.equal(fs.existsSync(path.join(agyPluginDir, "skills", optDir)), false, `Lean install must skip ${optDir} in agy`);
    assert.equal(fs.existsSync(path.join(codexSkillsDir, optDir)), false, `Lean install must skip ${optDir} in codex`);
  }
  assert.equal(fs.existsSync(agyGlobalDeclutter), false, "Lean install must skip global visual-cognitive-declutter");

  const leanAgyAgents = fs.readFileSync(path.join(agyPluginDir, "rules", "AGENTS.md"), "utf8");
  const leanCodexAgents = fs.readFileSync(path.join(fakeCodexDir, "AGENTS.md"), "utf8");
  assert.ok(Buffer.byteLength(leanAgyAgents, "utf8") < 1536);
  assert.ok(Buffer.byteLength(leanCodexAgents, "utf8") < 1536);
  assert.equal(leanAgyAgents.includes("atlas-paper-library"), false);
  assert.equal(leanAgyAgents.includes("atlas-compute-ops"), false);
  assert.equal(leanAgyAgents.includes("visual-cognitive-declutter"), false);

  const tomlAfter = fs.readFileSync(path.join(fakeCodexDir, "config.toml"), "utf8");
  assert.ok(tomlAfter.includes(notifyLine), "Codex notify line was altered!");
  assert.ok(tomlAfter.includes("[mcp_servers.research_atlas]"), "Missing MCP server stanza in config.toml");

  // 2. Opt-in install with all 3 optional companion skills
  const rOpt = runInst(["--apply", "--with-papers", "--with-compute", "--with-declutter"]);
  assert.deepEqual(rOpt.selected_optional_skills, {
    paper_library: true,
    compute_ops: true,
    visual_declutter: true,
  });
  for (const optDir of ["atlas-paper-library", "atlas-compute-ops", "visual-cognitive-declutter"]) {
    assert.ok(fs.existsSync(path.join(agyPluginDir, "skills", optDir, "SKILL.md")), `Missing opt-in agy skill ${optDir}`);
    assert.ok(fs.existsSync(path.join(codexSkillsDir, optDir, "SKILL.md")), `Missing opt-in codex skill ${optDir}`);
  }
  assert.ok(fs.existsSync(path.join(agyGlobalDeclutter, "SKILL.md")), "Missing opt-in global visual-cognitive-declutter");
  assert.ok(fs.existsSync(path.join(codexSkillsDir, "research-atlas", "scripts", "paper-db.mjs")));

  const optAgyAgents = fs.readFileSync(path.join(agyPluginDir, "rules", "AGENTS.md"), "utf8");
  const optCodexAgents = fs.readFileSync(path.join(fakeCodexDir, "AGENTS.md"), "utf8");
  assert.ok(Buffer.byteLength(optAgyAgents, "utf8") < 1536, `Augmented agy AGENTS.md exceeded 1.5 KB: ${Buffer.byteLength(optAgyAgents, "utf8")}`);
  assert.ok(Buffer.byteLength(optCodexAgents, "utf8") < 1536, `Augmented codex AGENTS.md exceeded 1.5 KB: ${Buffer.byteLength(optCodexAgents, "utf8")}`);
  for (const token of ["atlas-paper-library", "atlas-compute-ops", "visual-cognitive-declutter"]) {
    assert.ok(optAgyAgents.includes(token), `Opt-in agy AGENTS.md missing ${token}`);
    assert.ok(optCodexAgents.includes(token), `Opt-in codex AGENTS.md missing ${token}`);
  }

  // 3. Revert to lean core via --core-only -> cleanly removes unchecked optional skills
  const rRevert = runInst(["--apply", "--core-only"]);
  assert.deepEqual(rRevert.selected_optional_skills, {
    paper_library: false,
    compute_ops: false,
    visual_declutter: false,
  });
  for (const optDir of ["atlas-paper-library", "atlas-compute-ops", "visual-cognitive-declutter"]) {
    assert.equal(fs.existsSync(path.join(agyPluginDir, "skills", optDir)), false, `--core-only failed to remove ${optDir} in agy`);
    assert.equal(fs.existsSync(path.join(codexSkillsDir, optDir)), false, `--core-only failed to remove ${optDir} in codex`);
  }
  assert.equal(fs.existsSync(agyGlobalDeclutter), false, "--core-only failed to remove global declutter skill");
  assert.equal(fs.existsSync(path.join(codexSkillsDir, "research-atlas", "scripts", "paper-db.mjs")), false);

  return {
    lean_agy_agents_bytes: rLean.checks.agy_agents_md.bytes,
    lean_codex_agents_bytes: rLean.checks.codex_agents_md.bytes,
    full_opt_agy_agents_bytes: rOpt.checks.agy_agents_md.bytes,
    full_opt_codex_agents_bytes: rOpt.checks.codex_agents_md.bytes,
  };
}

function seedFixtureDb(tmpHome, wsRoot) {
  const dbPath = path.join(tmpHome, "atlas.db");
  const pyCode = `
import json
from pathlib import Path
from research_atlas.schema import init_db, get_connection, upsert_search_doc, utc_now_iso

db_path = Path(r"""${dbPath}""")
ws_root = Path(r"""${wsRoot}""")
ws_root.mkdir(parents=True, exist_ok=True)
init_db(db_path)
conn = get_connection(db_path)
now = utc_now_iso()

def ensure_col(tbl, col, decl):
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {decl}")

for col, decl in [
    ("source_revision", "TEXT"),
    ("origin", "TEXT"),
    ("review_state", "TEXT"),
    ("version_state", "TEXT"),
    ("adoption_state", "TEXT"),
]:
    ensure_col("files", col, decl)

for col, decl in [
    ("source_coord_kind", "TEXT"),
    ("display_index", "INTEGER"),
    ("is_user_correction", "INTEGER DEFAULT 0"),
]:
    ensure_col("conversation_anchors", col, decl)

conn.execute("""
CREATE TABLE IF NOT EXISTS research_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    claim_text TEXT NOT NULL,
    claim_kind TEXT NOT NULL,
    status TEXT DEFAULT 'active',
    source_kind TEXT,
    source_id TEXT,
    source_coord TEXT,
    occurred_at TEXT,
    updated_at TEXT
)
""")

conn.execute("""
INSERT OR REPLACE INTO workspaces (
  id, label, root_path, kind, domain, read_only, enabled, syncthing_detected,
  last_indexed_at, file_count, total_bytes, created_at
) VALUES (?, ?, ?, ?, ?, 1, 1, 0, ?, 10, 5000000, ?)
""", ("sample-workspace", "Sample Workspace", str(ws_root), "corpus", "research", now, now))

conn.executemany("""
INSERT OR REPLACE INTO projects (
  id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
  verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json, canonical_file_ids_json,
  file_count, active_size_bytes, doc_count, media_count, slide_count, session_count,
  last_activity_at, created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("alpha-solver", "sample-workspace", None,
   "Alpha Thermal Solver Benchmark", "Alpha Solver",
   "Transient thermal solver architecture, mesh convergence benchmark, and boundary-condition validation.",
   "own_primary", "active", "research", 0.95, 1, 0.85,
   json.dumps(["Verify step-size stability criterion", "Finalize multi-scale thermal flux scaling"]),
   json.dumps(["solver", "benchmark", "thermal"]), json.dumps(["file-arch-notes"]),
   42, 12500000, 12, 8, 24, 6, now, now, now),
  ("beta-manuscript", "sample-workspace", None,
   "Beta Transport Benchmark Paper", "Beta Paper",
   "Dormant multi-scale transport benchmark manuscript awaiting revision.",
   "own_primary", "dormant", "research", 0.90, 0, 0.90,
   json.dumps(["Resume discussion section and figure scale bars"]),
   json.dumps(["transport", "benchmark"]), json.dumps([]),
   18, 4200000, 5, 4, 10, 2, "2026-01-15T10:00:00Z", now, now),
  ("gamma-umbrella", "sample-workspace", None,
   "Gamma Project Track (Umbrella)", "Gamma Track",
   "Umbrella multi-module research track.",
   "own_primary", "active", "research", 0.96, 1, 0.72,
   json.dumps([]), json.dumps(["gamma", "umbrella"]), json.dumps([]),
   100, 50000000, 10, 5, 5, 3, now, now, now),
  ("gamma-report-final", "sample-workspace", "gamma-umbrella",
   "Gamma Final Report & Seminar Figures", "Gamma Report",
   "Final approved report and seminar figures.",
   "own_primary", "completed", "research", 1.0, 0, 0.35,
   json.dumps([]), json.dumps(["report", "figures"]), json.dumps([]),
   25, 10000000, 8, 2, 4, 2, now, now, now),
  ("my-project", "sample-workspace", None,
   "My General Software Project", "My Project",
   "General web and CLI engineering project.",
   "own_primary", "active", "general", 0.92, 0, 0.40,
   json.dumps(["Add integration benchmark tests"]),
   json.dumps(["typescript", "cli"]), json.dumps(["file-design-doc"]),
   15, 2500000, 6, 1, 0, 2, now, now, now),
])

conn.executemany("""
INSERT OR REPLACE INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority)
VALUES (?, ?, ?, ?, ?)
""", [
  ("alpha-solver", "sample-workspace", "Research/AlphaSolver", "primary", 100),
  ("gamma-umbrella", "sample-workspace", "Research/Proposal", "primary", 90),
  ("gamma-report-final", "sample-workspace", "Research/Proposal", "manuscript", 150),
  ("my-project", "sample-workspace", "Projects/my-project", "primary", 100),
])

conn.execute("""
INSERT OR REPLACE INTO ranking_state (
  project_id, s_main, s_resurf, activity_score, importance_prior, urgency_factor, bridge_factor,
  cross_link_degree, age_days, memory_stability_days, retrievability, forgetting_deficit,
  context_similarity, ucb_bonus, resurf_impressions, snooze_count, is_archived, is_pinned,
  explanation_json, computed_at
) VALUES
('alpha-solver', 4.82, 0.12, 3.1, 1.2, 1.0, 1.2, 4, 1.0, 14.0, 0.99, 0.01, 0.9, 0.2, 0, 0, 0, 1, '{}', ?),
('beta-manuscript', 0.45, 2.95, 0.2, 1.1, 1.0, 1.1, 2, 98.0, 14.0, 0.56, 0.44, 0.8, 0.5, 0, 0, 0, 0, '{}', ?),
('my-project', 3.40, 0.05, 2.5, 1.0, 1.0, 1.0, 1, 2.0, 14.0, 0.98, 0.02, 0.5, 0.1, 0, 0, 0, 0, '{}', ?)
""", (now, now, now))

alpha_dir = ws_root / "Research" / "AlphaSolver"
sem_dir = ws_root / "Research" / "SEM"
gen_dir = ws_root / "Projects" / "my-project"
notes_abs = str(alpha_dir / "architecture_benchmark_notes.md")
sem_abs = str(sem_dir / "SampleA_5000x.tif")
design_abs = str(gen_dir / "design-doc.md")

conn.executemany("""
INSERT OR REPLACE INTO files (
  id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes,
  mtime_ns, mtime_iso, archetype, modality, verification_tier, verify_weight, is_canonical,
  is_regenerable, is_excluded, one_line_abstract, extracted_text_preview, indexed_at,
  source_revision, origin, review_state, version_state, adoption_state
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("file-arch-notes", "sample-workspace", "alpha-solver",
   "Research/AlphaSolver/architecture_benchmark_notes.md", notes_abs,
   "Research/AlphaSolver", "architecture_benchmark_notes.md", ".md", 18400,
   1766400000000000000, now, "verified_note", "doc", "human_verified", 1.0, 1, 0, 0,
   "Thermal solver architecture benchmark, mesh convergence stability, and boundary-condition validation notes.",
   "热传导仿真架构基准测试与网格收敛稳定性综合笔记。", now,
   "18400:1766400000000000000", "human", "verified", "current", "adopted"),
  ("file-sem-01", "sample-workspace", "alpha-solver",
   "Research/SEM/SampleA_5000x.tif", sem_abs,
   "Research/SEM", "SampleA_5000x.tif", ".tif", 2400000,
   1766400000000000000, now, "micrograph_raw", "media", "canonical", 0.9, 1, 0, 0,
   "SEM micrograph of Sample A thermal benchmark specimen.", "", now,
   "2400000:1766400000000000000", "instrument", "unreviewed", "current", "proposed"),
  ("file-design-doc", "sample-workspace", "my-project",
   "Projects/my-project/design-doc.md", design_abs,
   "Projects/my-project", "design-doc.md", ".md", 6400,
   1766400000000000000, now, "verified_note", "doc", "human_verified", 0.95, 1, 0, 0,
   "General software project architecture design document and API specification.",
   "通用软件项目架构设计文档与接口说明。", now,
   "6400:1766400000000000000", "human", "verified", "current", "adopted"),
])

conn.execute("""
INSERT OR REPLACE INTO media_assets (
  id, file_id, workspace_id, project_id, modality, format, width_px, height_px,
  instrument_vendor, instrument_model, pixel_size_nm, magnification, accelerating_kv,
  working_distance_mm, detector, inherited_caption, indexed_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", (
  "media-sem-01", "file-sem-01", "sample-workspace", "alpha-solver",
  "sem", "tiff", 2048, 1536, "InstrumentCo", "SEM-300", 12.5, "5000x", 15.0, 8.2, "SE2",
  "Sample A thermal benchmark specimen micrograph", now
))

conn.executemany("""
INSERT OR REPLACE INTO conversations (
  id, native_id, agent, workspace_id, project_id, domain, title, preview, cwd, source_path,
  step_count, tokens_used, model, deep_link_uri, created_at, last_modified_at, indexed_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("antigravity:${CONV_AGY_ID}", "${CONV_AGY_ID}",
   "antigravity", "antigravity-local", "alpha-solver", "research",
   "热传导仿真架构验证与网格收敛解析", "Thermal solver architecture benchmark and convergence criterion",
   str(alpha_dir), str(Path(r"""${tmpHome}""") / "fake_transcript.jsonl"),
   4112, 1200000, "test-model-a", "conversation://${CONV_AGY_ID}", now, now, now),
  ("codex:${CONV_CODEX_ID}", "${CONV_CODEX_ID}",
   "codex", "codex-local", "alpha-solver", "research",
   "Solver Convergence Audit", "Implicit time-step audit for thermal solver benchmark",
   str(alpha_dir), "", 2600, 75400000, "test-model-b", "codex://threads/${CONV_CODEX_ID}", now, now, now),
  ("codex:jsonl-fallback-conv", "jsonl-fallback-conv",
   "codex", "codex-local", "alpha-solver", "research",
   "JSONL Fallback Session", "Codex JSONL line coordinate verification",
   str(alpha_dir), "", 4, 1000, "test-model-b", "codex://threads/jsonl-fallback-conv", now, now, now),
  ("antigravity:${CONV_HOBBY_ID}", "${CONV_HOBBY_ID}",
   "antigravity", "antigravity-local", None, "hobby",
   "Sandbox Game Inventory Config", "Hobby game server inventory slot setup",
   str(ws_root / "HobbyGame"), "", 20, 5000, "test-model-a",
   "conversation://${CONV_HOBBY_ID}", now, now, now),
])

conn.executemany("""
INSERT OR REPLACE INTO conversation_anchors (
  id, conversation_id, project_id, agent, domain, anchor_kind, step_index, line_number,
  turn_id, rollout_ordinal, role, title, summary, excerpt, content_hash, signal_score, created_at,
  source_coord_kind, display_index, is_user_correction
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("anc-arch-pivot", "antigravity:${CONV_AGY_ID}", "alpha-solver",
   "antigravity", "research", "refutation", 4006, 4005, None, None, "assistant",
   "热传导仿真架构与网格收敛稳定性边界",
   "Explicit Euler diverges above CFL=0.5; switch to Crank-Nicolson implicit solver with dt=0.01s.",
   "热传导仿真架构基准测试表明显式格式在CFL>0.5发散，需切换至Crank-Nicolson隐式格式并将热扩散系数修正至1.14e-5 m2/s。",
   "hash-anc-1", 0.98, now, "step_index", 142, 1),
  ("anc-codex-audit", "codex:${CONV_CODEX_ID}", "alpha-solver",
   "codex", "research", "pivot", None, None, "turn-0001", 466, "assistant",
   "网格收敛基准审计与求解器误差分析",
   "Exposed coarse grid boundary error in thermal solver benchmark.",
   "Audited mesh convergence profile against analytical thermal solver benchmark.",
   "hash-anc-2", 0.94, now, "rollout_ordinal", 18, 0),
  ("anc-codex-jsonl", "codex:jsonl-fallback-conv", "alpha-solver",
   "codex", "research", "conclusion", None, 42, None, None, "assistant",
   "JSONL Exact Line Anchor", "Verified exact 1-based JSONL line coordinate.",
   "Exact JSONL line 42 anchor excerpt.", "hash-anc-jsonl", 0.85, now, "jsonl_line", 2, 0),
  ("anc-hobby-slot", "antigravity:${CONV_HOBBY_ID}", None,
   "antigravity", "hobby", "conclusion", 10, 11, None, None, "assistant",
   "Hobby Game Slot Config", "Sandbox game inventory slot configuration", "Inventory slot limit",
   "hash-anc-hobby", 0.80, now, "step_index", 1, 0),
])

conn.execute("""
INSERT INTO research_claims (
  project_id, claim_text, claim_kind, status, source_kind, source_id, source_coord, occurred_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
""", (
  "alpha-solver",
  "Use Crank-Nicolson implicit solver for mesh convergence benchmark; thermal diffusivity corrected to 1.14e-5 m2/s.",
  "correction", "active", "anchor", "anc-arch-pivot", "step 4006", now, now
))

upsert_search_doc(
  conn, entity_kind="anchor", entity_id="anc-arch-pivot", workspace_id="antigravity-local",
  project_id="alpha-solver", domain="research", modality="session",
  title="热传导仿真架构与网格收敛稳定性边界",
  abstract="Thermal solver architecture benchmark: switch to Crank-Nicolson implicit solver; diffusivity corrected to 1.14e-5.",
  body="热传导仿真架构基准测试与网格收敛稳定性结论，采用Crank-Nicolson隐式求解。",
  jieba_tokens="thermal solver architecture benchmark 架构 基准 测试 网格 收敛 稳定性 仿真",
  verify_weight=0.98, is_canonical=1
)
upsert_search_doc(
  conn, entity_kind="anchor", entity_id="anc-codex-audit", workspace_id="codex-local",
  project_id="alpha-solver", domain="research", modality="session",
  title="网格收敛基准审计与求解器误差分析",
  abstract="Codex audit of thermal solver architecture benchmark vs analytical solution.",
  body="审计热传导仿真架构基准测试的网格收敛误差与边界条件。",
  jieba_tokens="codex audit thermal solver architecture benchmark 网格 收敛 基准 仿真",
  verify_weight=0.94, is_canonical=1
)
upsert_search_doc(
  conn, entity_kind="file", entity_id="file-arch-notes", workspace_id="sample-workspace",
  project_id="alpha-solver", domain="research", modality="doc",
  title="architecture_benchmark_notes.md",
  abstract="Thermal solver architecture benchmark, mesh convergence stability, and validation notes.",
  body="热传导仿真架构基准测试与网格收敛稳定性验证笔记。",
  jieba_tokens="thermal solver architecture benchmark 架构 基准 测试 网格 收敛 稳定性",
  rel_path="Research/AlphaSolver/architecture_benchmark_notes.md",
  abs_path=notes_abs,
  verify_weight=1.0, is_canonical=1
)
upsert_search_doc(
  conn, entity_kind="file", entity_id="file-design-doc", workspace_id="sample-workspace",
  project_id="my-project", domain="general", modality="doc",
  title="design-doc.md",
  abstract="General software project architecture design document and REST API specification.",
  body="通用软件项目架构设计文档与接口说明。",
  jieba_tokens="general software project architecture design api 通用 软件 项目 架构 设计",
  rel_path="Projects/my-project/design-doc.md",
  abs_path=design_abs,
  verify_weight=0.95, is_canonical=1
)

for idx in (1, 2, 3):
  extra_abs = str(alpha_dir / f"solver_benchmark_extra_{idx}.md")
  upsert_search_doc(
    conn, entity_kind="file", entity_id=f"file-arch-extra-{idx}", workspace_id="sample-workspace",
    project_id="alpha-solver", domain="research", modality="doc",
    title=f"solver_benchmark_extra_{idx}.md",
    abstract=f"Additional thermal solver architecture benchmark verification note #{idx}.",
    body=f"Extra verification #{idx} for thermal solver architecture benchmark and mesh convergence.",
    jieba_tokens="thermal solver architecture benchmark verification",
    rel_path=f"Research/AlphaSolver/solver_benchmark_extra_{idx}.md",
    abs_path=extra_abs,
    verify_weight=0.80, is_canonical=1
  )

for idx in (1, 2, 3, 4):
  long_dir = "very_long_subpath_segment_" + ("x" * 160) + f"_{idx}"
  fid = f"file-overflow-{idx}"
  ov_abs = str(alpha_dir / long_dir / f"Flux_overflow_{idx}.md")
  conn.execute("""
  INSERT OR REPLACE INTO files (
    id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes,
    mtime_ns, mtime_iso, archetype, modality, verification_tier, verify_weight, is_canonical,
    is_regenerable, is_excluded, one_line_abstract, extracted_text_preview, indexed_at,
    source_revision, origin, review_state, version_state, adoption_state
  ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
  """, (
    fid, "sample-workspace", "alpha-solver",
    f"Research/AlphaSolver/{long_dir}/Flux_overflow_{idx}.md", ov_abs,
    f"Research/AlphaSolver/{long_dir}", f"Flux_overflow_{idx}.md", ".md", 1200 + idx,
    1766400000000000000 + idx, now, "verified_note", "doc", "canonical", 0.90 - idx * 0.01, 1, 0, 0,
    f"Flux inversion spectrum benchmark #{idx} " + ("detail " * 20),
    f"Flux overflow benchmark #{idx}", now,
    f"{1200 + idx}:{1766400000000000000 + idx}", "human", "verified", "current", "adopted"
  ))
  upsert_search_doc(
    conn, entity_kind="file", entity_id=fid, workspace_id="sample-workspace",
    project_id="alpha-solver", domain="research", modality="doc",
    title=f"Flux_overflow_{idx}_" + ("y" * 45) + ".md",
    abstract=f"Flux inversion spectrum benchmark #{idx} " + ("detail " * 20),
    body=f"Flux inversion spectrum benchmark #{idx} with long URI.",
    jieba_tokens="Flux inversion spectrum benchmark",
    rel_path=f"Research/AlphaSolver/{long_dir}/Flux_overflow_{idx}.md",
    abs_path=ov_abs,
    verify_weight=0.90 - idx * 0.01, is_canonical=1
  )

upsert_search_doc(
  conn, entity_kind="anchor", entity_id="anc-hobby-slot", workspace_id="antigravity-local",
  project_id="", domain="hobby", modality="session",
  title="Hobby Game Slot Config",
  abstract="Sandbox game inventory slot configuration",
  body="HobbyGame inventory slot benchmark config",
  jieba_tokens="HobbyGame inventory slot config",
  verify_weight=0.5, is_canonical=0
)

# Seed generic Zotero paper library fixtures for opt-in 22-tool mode verification
ft_dir = Path(r"""${tmpHome}""") / "papers" / "fulltext"
fig_dir = Path(r"""${tmpHome}""") / "papers" / "figures"
ft_dir.mkdir(parents=True, exist_ok=True)
fig_dir.mkdir(parents=True, exist_ok=True)
sample_img = fig_dir / "fig5_sample.png"
sample_img.write_bytes(b"\\x89PNG\\r\\n\\x1a\\n" + b"\\x00" * 64)

sample_md_path = ft_dir / "PAPERA01.md"
sample_md = """# Multi–Scale Thermal Transport Under Pulsed Excitation

## 1. Introduction
Pulsed excitation accelerates transient transport kinetics in thin-film couples below 600 °C.

## 2. Discussion
High dT/dt thermal gradients drive rapid defect migration near grain boundaries.
<details>
| Temp | D_fake |
| 1000 | 8e-32 dT/dt hallucinated |
</details>
The verified transport coefficient reaches 4.2e-15 m^2/s at 550 °C.

## 3. References
[1] A. Smith, J. Appl. Phys., 2020, doi: 10.1000/jap.2020.0001
[2] B. Jones, Phys. Rev. B, 2021, doi: 10.1000/prb.2021.0002
[3] C. Lee, Mater. Res. Lett., 2022, doi: 10.1000/mrl.2022.0003
[4] D. Wang, Comput. Mater. Sci., 2023, doi: 10.1000/cms.2023.0004
[5] E. Chen, J. Phys. D, 2024, doi: 10.1000/jpd.2024.0005
"""
sample_md_path.write_text(sample_md, encoding="utf-8")

conn.executemany("""
INSERT OR REPLACE INTO papers (
  paper_key, attachment_key, item_type, title, authors_json, venue, year, doi,
  ieee_citation, collections_json, tags_json, abstract, pdf_path, fulltext_path,
  fulltext_chars, fulltext_parser, toc_json, figure_count, table_count, chunk_count,
  vector_ready, zotero_uri, updated_at, duplicate_of, doc_type
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("PAPERA01", "ATT00001", "journalArticle", "Multi–Scale Thermal Transport Under Pulsed Excitation",
   "[]", "Journal of Applied Physics", "2025", "10.1000/jap.2025.0001",
   'A. Author, "Multi–Scale Thermal Transport Under Pulsed Excitation," Journal of Applied Physics, 2025, doi: 10.1000/jap.2025.0001.',
   json.dumps(["Thermal Transport"]), "[]",
   "Investigates multi-scale thermal transport kinetics below 600 C under pulsed excitation.",
   str(ft_dir / "sample_a.pdf"), str(sample_md_path), len(sample_md), "mineru",
   json.dumps([{"level": 1, "heading": "Multi–Scale Thermal Transport Under Pulsed Excitation", "offset": 0},
               {"level": 2, "heading": "1. Introduction", "offset": 60},
               {"level": 2, "heading": "2. Discussion", "offset": 170},
               {"level": 2, "heading": "3. References", "offset": 400}]),
   1, 0, 2, 0, "zotero://select/library/items/PAPERA01", now, "", "paper"),
  ("PAPERADP", "ATT00DUP", "journalArticle", "Multi–Scale Thermal Transport Under Pulsed Excitation (1)",
   "[]", "Journal of Applied Physics", "2025", "10.1000/jap.2025.0001",
   'A. Author, "Multi–Scale Thermal Transport Under Pulsed Excitation (1)," Journal of Applied Physics, 2025, doi: 10.1000/jap.2025.0001.',
   json.dumps(["Thermal Transport"]), "[]", "",
   str(ft_dir / "sample_a_scan.pdf"), "", 0, "none", "[]",
   0, 0, 0, 0, "zotero://select/library/items/PAPERADP", now, "PAPERA01", "paper"),
  ("PAPERB02", "ATT00002", "journalArticle", "Transient Flux Kinetics in Thin Films",
   "[]", "Materials Research Letters", "2026", "10.1000/mrl.2026.0002",
   'B. Researcher, "Transient Flux Kinetics in Thin Films," Materials Research Letters, 2026, doi: 10.1000/mrl.2026.0002.',
   json.dumps(["Thermal Transport"]), "[]",
   "Demonstrates excess defect assisted flux kinetics in layered thin films.",
   str(ft_dir / "sample_b.pdf"), str(sample_md_path), len(sample_md), "mineru", "[]",
   1, 0, 1, 0, "zotero://select/library/items/PAPERB02", now, "", "paper"),
])

conn.executemany("""
INSERT OR REPLACE INTO paper_figures (
  paper_key, fig_index, kind, sub_type, figure_label, caption_source, page_idx,
  caption, extracted_table_md, image_path, bbox_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", [
  ("PAPERA01", 1, "chart", "line", "Fig. 5", "fulltext_adjacent", 4,
   "Fig. 5. Arrhenius plot of multi-scale transport coefficient from 450 to 600 °C.",
   "| Temp | D_fake |\\n| --- | --- |\\n| 1000 | 8e-32 |",
   str(sample_img), "[]"),
  ("PAPERB02", 1, "image", "tem", "Fig. 2", "mineru_caption", 2,
   "Fig. 2. Cross-sectional micrograph of layered thin-film interface.",
   "", str(sample_img), "[]"),
])

conn.executemany("""
INSERT OR REPLACE INTO paper_chunks (chunk_id, paper_key, chunk_idx, section_heading, text, vector_row)
VALUES (?, ?, ?, ?, ?, NULL)
""", [
  ("chk-a-disc", "PAPERA01", 0, "2. Discussion",
   "High dT/dt thermal gradients drive rapid defect migration near grain boundaries in thin films below 600 C. <details>8e-32 hallucination</details>",),
  ("chk-a-refs", "PAPERA01", 1, "3. References",
   "[1] A. Smith thin films 600 C\\n[2] B. Jones\\n[3] C. Lee\\n[4] D. Wang\\n[5] E. Chen",),
  ("chk-b-disc", "PAPERB02", 0, "2. Discussion",
   "Excess defects accelerate transient flux kinetics in thin-film interfaces under pulsed excitation.",),
])
conn.executemany("""
INSERT INTO paper_chunks_fts (chunk_id, paper_key, section_heading, text) VALUES (?, ?, ?, ?)
""", [
  ("chk-a-disc", "PAPERA01", "2. Discussion",
   "High dT/dt thermal gradients drive rapid defect migration near grain boundaries in thin films below 600 C."),
  ("chk-a-refs", "PAPERA01", "3. References",
   "[1] A. Smith thin films 600 C\\n[2] B. Jones\\n[3] C. Lee\\n[4] D. Wang\\n[5] E. Chen"),
  ("chk-b-disc", "PAPERB02", "2. Discussion",
   "Excess defects accelerate transient flux kinetics in thin-film interfaces under pulsed excitation."),
])

conn.commit()
conn.close()
print("SEEDED_OK")
`;
  const res = spawnSync(PY_EXE, ["-c", pyCode], {
    cwd: path.join(REPO_ROOT, "backend"),
    env: { ...process.env, PYTHONUTF8: "1", RESEARCH_ATLAS_HOME: tmpHome },
    encoding: "utf8",
    windowsHide: true,
  });
  assert.equal(res.status, 0, `Fixture DB seeding failed: ${res.stderr}`);
  assert.ok(res.stdout.includes("SEEDED_OK"));
  return dbPath;
}

function bumpFileRevision(dbPath, fileId, newRev, newReviewState) {
  const pyCode = `
from pathlib import Path
from research_atlas.schema import get_connection
conn = get_connection(Path(r"""${dbPath}"""))
conn.execute("UPDATE files SET source_revision = ?, review_state = ? WHERE id = ?", ("${newRev}", "${newReviewState}", "${fileId}"))
conn.commit()
conn.close()
print("BUMPED_OK")
`;
  const res = spawnSync(PY_EXE, ["-c", pyCode], {
    cwd: path.join(REPO_ROOT, "backend"),
    env: { ...process.env, PYTHONUTF8: "1" },
    encoding: "utf8",
    windowsHide: true,
  });
  assert.equal(res.status, 0, `Revision bump failed: ${res.stderr}`);
}

async function runMcpSession(dbPath, fn) {
  return new Promise((resolve, reject) => {
    const child = spawn("node", ["--no-warnings", path.join(AGY_ROOT, "server", "index.mjs")], {
      env: {
        ...process.env,
        RESEARCH_ATLAS_HOME: path.dirname(dbPath),
        RESEARCH_ATLAS_DB: dbPath,
        RESEARCH_ATLAS_APP_HTML: path.join(AGY_ROOT, "server", "app.html"),
      },
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });

    let stderrBuf = "";
    let stdoutBuf = "";
    const pending = new Map();

    child.stderr.on("data", (d) => {
      stderrBuf += d.toString("utf8");
    });
    child.stdout.on("data", (d) => {
      stdoutBuf += d.toString("utf8");
      let nl;
      while ((nl = stdoutBuf.indexOf("\n")) !== -1) {
        const line = stdoutBuf.slice(0, nl).trim();
        stdoutBuf = stdoutBuf.slice(nl + 1);
        if (!line) continue;
        try {
          const msg = JSON.parse(line);
          if (msg.id !== undefined && pending.has(msg.id)) {
            const p = pending.get(msg.id);
            pending.delete(msg.id);
            p.resolve(msg);
          }
        } catch {
          reject(new Error(`Invalid JSON from MCP server: ${line}`));
        }
      }
    });

    function rpc(id, method, params = {}) {
      return new Promise((res, rej) => {
        const timer = setTimeout(() => rej(new Error(`RPC timeout for ${method}`)), 8000);
        pending.set(id, {
          resolve: (m) => {
            clearTimeout(timer);
            res(m);
          },
        });
        child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
      });
    }

    (async () => {
      try {
        const init = await rpc(1, "initialize", {
          protocolVersion: "2024-11-05",
          capabilities: {},
          clientInfo: { name: "test-harness", version: "0.1.0-beta.1" },
        });
        assert.ok(init.result?.serverInfo?.name === "research-atlas", "Bad serverInfo");
        assert.ok(init.result?.capabilities?.tools, "Missing tools capability");
        assert.ok(init.result?.capabilities?.resources, "Missing resources capability");
        child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");

        const out = await fn(rpc);
        child.kill();
        resolve({ ...out, stderr: stderrBuf.trim() });
      } catch (err) {
        child.kill();
        reject(err);
      }
    })();
  });
}

async function testMcpLeanDefault(dbPath, alphaDir, genDir) {
  return runMcpSession(dbPath, async (rpc) => {
    const toolsResp = await rpc(2, "tools/list", {});
    const tools = toolsResp.result?.tools || [];
    const toolNames = tools.map((t) => t.name);
    assert.equal(tools.length, 15, `Lean default MCP server MUST register exactly 15 core tools, got ${tools.length}: ${toolNames.join(", ")}`);
    for (const reqTool of CORE_MCP_TOOLS) {
      assert.ok(toolNames.includes(reqTool), `Missing core MCP tool: ${reqTool}`);
    }
    for (const papTool of PAPER_MCP_TOOLS) {
      assert.equal(toolNames.includes(papTool), false, `Optional paper tool MUST NOT be registered by default: ${papTool}`);
    }
    const openAtlas = tools.find((t) => t.name === "open_atlas");
    assert.equal(openAtlas._meta?.ui?.resourceUri, "ui://research-atlas/app.html");
    const entrypoints = openAtlas._meta?.["com.google.antigravity/ui"]?.entrypoints || [];
    assert.deepEqual(entrypoints.map((e) => e.type), ["aux_pane", "global"]);

    const resRead = await rpc(3, "resources/read", { uri: "ui://research-atlas/app.html" });
    const htmlText = resRead.result?.contents?.[0]?.text || "";
    assert.ok(htmlText.includes("<!DOCTYPE html>") && htmlText.length > 5000);
    assert.equal(/<script[^>]+src=/i.test(htmlText), false, "External script tag violates MCP App CSP!");

    const searchCall = await rpc(4, "tools/call", {
      name: "atlas_search",
      arguments: { query: "thermal solver architecture benchmark", limit: 5 },
    });
    assert.ok(!searchCall.result?.isError);
    assert.ok(searchCall.result?.structuredContent?.hits?.length >= 2);

    const openCall = await rpc(5, "tools/call", { name: "open_atlas", arguments: {} });
    assert.equal(openCall.result?.structuredContent?.ok, true);

    const mediaCall = await rpc(6, "tools/call", { name: "atlas_media_lookup", arguments: { modality: "sem" } });
    assert.equal(mediaCall.result?.structuredContent?.items?.[0]?.instrument_model, "SEM-300");

    const tlAgy = await rpc(7, "tools/call", {
      name: "atlas_timeline",
      arguments: { session_id: `antigravity:${CONV_AGY_ID}`, around: 4006 },
    });
    const tlAgyData = tlAgy.result?.structuredContent;
    assert.equal(tlAgyData?.window_source, "indexed_anchors");
    assert.equal(tlAgyData?.raw_turns_included, false);
    assert.equal(tlAgyData?.coordinate_kind, "step_index");
    assert.equal(tlAgyData?.anchors?.[0]?.coordinate_value, 4006);
    assert.equal(tlAgyData?.anchors?.[0]?.is_user_correction, true);

    const tlCodexOrd = await rpc(8, "tools/call", {
      name: "atlas_timeline",
      arguments: { session_id: `codex:${CONV_CODEX_ID}`, around: 466 },
    });
    assert.equal(tlCodexOrd.result?.structuredContent?.coordinate_kind, "rollout_ordinal");
    assert.equal(tlCodexOrd.result?.structuredContent?.anchors?.[0]?.coordinate_value, 466);

    const tlCodexJsonl = await rpc(9, "tools/call", {
      name: "atlas_timeline",
      arguments: { session_id: "codex:jsonl-fallback-conv", around: 42 },
    });
    assert.equal(tlCodexJsonl.result?.structuredContent?.coordinate_kind, "jsonl_line");
    assert.equal(tlCodexJsonl.result?.structuredContent?.anchors?.[0]?.coordinate_value, 42);

    const detailCall = await rpc(10, "tools/call", {
      name: "atlas_detail",
      arguments: { refs: ["file:file-arch-notes", "anchor:anc-arch-pivot"] },
    });
    const detailItems = detailCall.result?.structuredContent?.items || [];
    assert.equal(detailItems.length, 2);
    assert.equal(detailItems[0].metadata.origin, "human");
    assert.equal(detailItems[0].metadata.review_state, "verified");
    assert.equal(detailItems[0].metadata.adoption_state, "adopted");
    assert.equal(detailItems[0].metadata.source_revision, "19200:1766500000000000000");
    assert.equal(detailItems[1].metadata.coordinate_kind, "step_index");

    const ctxCall = await rpc(11, "tools/call", {
      name: "atlas_context",
      arguments: { path: alphaDir, query: "thermal solver benchmark" },
    });
    assert.equal(ctxCall.result?.structuredContent?.project?.id, "alpha-solver");
    assert.ok((ctxCall.result?.structuredContent?.active_claims?.length || 0) >= 1);

    const ctxGen = await rpc(12, "tools/call", {
      name: "atlas_context",
      arguments: { path: genDir },
    });
    assert.equal(ctxGen.result?.structuredContent?.project?.id, "my-project");

    // Usage guides round-trip
    const saveGuideCall = await rpc(13, "tools/call", {
      name: "atlas_save_guide",
      arguments: {
        title: "Cluster Slurm Staging Workflow",
        category: "remote_compute",
        summary: "How to submit batch solver jobs to Slurm partitions via shared staging.",
        triggers: ["Slurm", "Cluster", "Staging", "Workflow"],
        source_session: `conversation://${CONV_GUIDE_ID}`,
        content: "# Cluster Slurm Staging Workflow\n\nUse `/opt/conda/bin/python` and clear stale `PYTHONPATH` before `sbatch`.",
        pinned: true,
      },
    });
    assert.ok(!saveGuideCall.result?.isError, `atlas_save_guide failed: ${JSON.stringify(saveGuideCall.result)}`);
    const savedGuide = saveGuideCall.result?.structuredContent?.guide;
    assert.ok(savedGuide?.id && savedGuide.id.startsWith("guide-"));
    assert.equal(savedGuide.source_session_uri, `conversation://${CONV_GUIDE_ID}`);

    const queryGuidesCall = await rpc(14, "tools/call", {
      name: "atlas_guides",
      arguments: { query: "Slurm Staging", include_content: true },
    });
    const qGuides = queryGuidesCall.result?.structuredContent?.items || [];
    assert.ok(qGuides.length >= 1 && qGuides[0].id === savedGuide.id);
    assert.ok(qGuides[0].content_md?.includes("conda"));

    const guideSearchCall = await rpc(15, "tools/call", {
      name: "atlas_search",
      arguments: { query: "Slurm Cluster Staging", domain: "research", limit: 5 },
    });
    assert.ok(
      (guideSearchCall.result?.structuredContent?.hits || []).some((h) => h.entity_kind === "guide" && h.entity_id === savedGuide.id)
    );

    const guideDetailCall = await rpc(16, "tools/call", {
      name: "atlas_detail",
      arguments: { refs: [`guide:${savedGuide.id}`] },
    });
    assert.equal(guideDetailCall.result?.structuredContent?.items?.[0]?.entity_kind, "guide");
    assert.ok(guideDetailCall.result?.structuredContent?.items?.[0]?.content?.includes("PYTHONPATH"));

    const guideCtxCall = await rpc(17, "tools/call", {
      name: "atlas_context",
      arguments: { query: "Slurm Cluster" },
    });
    assert.ok((guideCtxCall.result?.structuredContent?.matched_guides || []).some((g) => g.id === savedGuide.id));

    return {
      leanToolCount: tools.length,
      appHtmlBytes: Buffer.byteLength(htmlText, "utf8"),
      searchHits: searchCall.result.structuredContent.hits.length,
      searchMs: searchCall.result.structuredContent.stage1_ms,
    };
  });
}

async function testMcpWithPapersEnabled(dbPath) {
  return runMcpSession(dbPath, async (rpc) => {
    const toolsResp = await rpc(2, "tools/list", {});
    const tools = toolsResp.result?.tools || [];
    const toolNames = tools.map((t) => t.name);
    assert.equal(tools.length, 22, `Opt-in MCP server MUST register exactly 22 tools, got ${tools.length}: ${toolNames.join(", ")}`);
    for (const retiredTool of ["atlas_exchanges", "atlas_exchange_dispatch", "atlas_exchange_post"]) {
      assert.equal(toolNames.includes(retiredTool), false, `Retired MCP tool must not be registered: ${retiredTool}`);
    }
    for (const reqTool of [...CORE_MCP_TOOLS, ...PAPER_MCP_TOOLS]) {
      assert.ok(toolNames.includes(reqTool), `Missing opt-in MCP tool: ${reqTool}`);
    }

    const papStatus = await rpc(12, "tools/call", { name: "paper_maintain", arguments: { action: "status" } });
    const stData = papStatus.result?.structuredContent;
    assert.equal(stData?.ok, true);
    assert.equal(stData?.papers_canonical, 2);
    assert.equal(stData?.duplicate_entries, 1);
    assert.equal(stData?.pending_pdf_parse, 0);

    const papCat = await rpc(13, "tools/call", { name: "paper_catalog", arguments: { query: "multi-scale", compact: true } });
    assert.equal(papCat.result?.structuredContent?.matched_count, 1);
    assert.equal(papCat.result?.structuredContent?.items?.[0]?.paper_key, "PAPERA01");
    assert.equal(papCat.result?.structuredContent?.duplicates_hidden, 1);

    const papAbs = await rpc(14, "tools/call", { name: "paper_abstracts", arguments: { paper_keys: ["PAPERA01", "PAPERB02"] } });
    assert.equal(papAbs.result?.structuredContent?.count, 2);
    assert.equal(papAbs.result?.structuredContent?.items?.[0]?.section_outline, undefined);

    const papRead = await rpc(15, "tools/call", { name: "paper_read", arguments: { paper_key: "PAPERA01", section: "Discussion" } });
    const readData = papRead.result?.structuredContent;
    assert.equal(readData?.section_match_mode, "heading_bounded");
    assert.ok(readData?.content?.includes("4.2e-15"));
    assert.equal(readData?.content?.includes("## 3. References"), false);

    const papFigs = await rpc(16, "tools/call", { name: "paper_figures", arguments: { paper_keys: ["PAPERA01", "PAPERB02"] } });
    const figsData = papFigs.result?.structuredContent;
    assert.equal(figsData?.paper_count, 2);
    assert.equal(figsData?.total_figures, 2);
    const f0 = figsData?.papers?.[0]?.items?.[0];
    assert.equal(f0?.figure_label, "Fig. 5");
    assert.equal(f0?.has_mineru_parse, true);
    assert.equal(f0?.mineru_parsed_reference, undefined);

    const papFigsOptIn = await rpc(17, "tools/call", {
      name: "paper_figures",
      arguments: { paper_key: "PAPERA01", include_mineru_parse: true },
    });
    assert.ok(papFigsOptIn.result?.structuredContent?.items?.[0]?.mineru_parsed_reference?.includes("8e-32"));
    assert.ok(papFigsOptIn.result?.structuredContent?.items?.[0]?.mineru_parse_warning?.includes("UNVERIFIED"));

    const papGrep = await rpc(18, "tools/call", { name: "paper_grep", arguments: { pattern: "dT/dt" } });
    assert.equal(papGrep.result?.structuredContent?.ok, true);
    assert.ok(papGrep.result?.structuredContent?.count >= 1);
    assert.equal(papGrep.result?.structuredContent?.matches?.some((m) => m.snippet.includes("hallucinated")), false);

    const papVsearch = await rpc(19, "tools/call", {
      name: "paper_vector_search",
      arguments: { query: "thermal gradients defect migration", top_k: 5 },
    });
    const vsData = papVsearch.result?.structuredContent;
    assert.equal(vsData?.ok, true);
    assert.ok(vsData?.hits?.length >= 1);
    assert.equal(vsData?.hits?.some((h) => h.section_heading.includes("References")), false);
    assert.equal(vsData?.hits?.some((h) => h.text.includes("8e-32")), false);

    return { optInToolCount: tools.length };
  });
}

async function testEntriesBridge(ctlPath, dbPath, hookEnv) {
  // 1. Help output exposes entries-* and space-separated aliases
  const helpRes = spawnSync("node", ["--no-warnings", ctlPath, "help"], {
    encoding: "utf8",
    windowsHide: true,
  });
  assert.equal(helpRes.status, 0, `atlas-ctl help failed: ${helpRes.stderr}`);
  const helpJson = JSON.parse(helpRes.stdout);
  const cmdHelp = (helpJson.commands || []).join("\n");
  for (const token of ["entries-list", "entries-upsert", "entries-update", "entries-merge"]) {
    assert.ok(cmdHelp.includes(token), `atlas-ctl help missing ${token}`);
  }

  // 2. Argument validation checks
  const runCtl = (args, envOverride = {}) =>
    new Promise((resolve, reject) => {
      const cleanEnv = { ...process.env };
      delete cleanEnv.RESEARCH_ATLAS_DB;
      delete cleanEnv.RESEARCH_ATLAS_HOME;
      delete cleanEnv.RESEARCH_ATLAS_API_URL;
      const child = spawn("node", ["--no-warnings", ctlPath, ...args], {
        env: { ...cleanEnv, ...envOverride },
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });
      let stdout = "";
      let stderr = "";
      const timer = setTimeout(() => {
        child.kill();
        reject(new Error(`atlas-ctl timeout for args: ${args.join(" ")}`));
      }, 15000);
      child.stdout.on("data", (d) => {
        stdout += d.toString("utf8");
      });
      child.stderr.on("data", (d) => {
        stderr += d.toString("utf8");
      });
      child.on("error", (err) => {
        clearTimeout(timer);
        reject(err);
      });
      child.on("close", (status) => {
        clearTimeout(timer);
        resolve({ status, stdout, stderr });
      });
    });

  const missingProj = await runCtl(["entries-list"]);
  assert.equal(missingProj.status, 1);
  assert.equal(JSON.parse(missingProj.stdout).ok, false);

  const missingTitle = await runCtl(["entries-upsert", "alpha-solver"]);
  assert.equal(missingTitle.status, 1);
  assert.equal(JSON.parse(missingTitle.stdout).ok, false);

  const missingSources = await runCtl(["entries-merge", "alpha-solver", "--target", "ent-1"]);
  assert.equal(missingSources.status, 1);
  assert.equal(JSON.parse(missingSources.stdout).ok, false);

  const badOrigin = await runCtl(["entries-list", "alpha-solver", "--origin", "invalid"]);
  assert.equal(badOrigin.status, 1);
  assert.equal(JSON.parse(badOrigin.stdout).ok, false);

  // 3. HTTP API dispatch contract verification via ephemeral local mock server
  const recorded = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const rawBody = Buffer.concat(chunks).toString("utf8");
      const parsedBody = rawBody ? JSON.parse(rawBody) : null;
      recorded.push({ method: req.method, url: req.url, body: parsedBody });

      if (req.method === "GET" && req.url === "/api/projects/missing-proj/entries") {
        res.writeHead(404, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ detail: "Project not found: missing-proj" }));
        return;
      }
      if (req.method === "GET" && req.url.startsWith("/api/projects/alpha-solver/entries/agent-prompt")) {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, project_id: "alpha-solver", prompt: "Curate project entries." }));
        return;
      }
      if (req.method === "GET" && req.url.startsWith("/api/projects/alpha-solver/entries")) {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            project_id: "alpha-solver",
            last_activity_at: "2026-01-15T10:00:00Z",
            entries: [{ id: "ent-1", title: "Thermal Solver Benchmark", origin: "auto" }],
            activity_timeline: [],
          })
        );
        return;
      }
      if (req.method === "POST" && req.url === "/api/projects/alpha-solver/entries/merge") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, merged_into: parsedBody.target_entry_id, body: parsedBody }));
        return;
      }
      if (req.method === "POST" && req.url === "/api/projects/alpha-solver/entries/ent-1/reset") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, reset_entry_id: "ent-1" }));
        return;
      }
      if (req.method === "POST" && req.url === "/api/projects/alpha-solver/entries") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, entry: { id: "ent-new", ...parsedBody } }));
        return;
      }
      if (req.method === "PATCH" && req.url === "/api/projects/alpha-solver/entries/ent-1") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, entry: { id: "ent-1", ...parsedBody } }));
        return;
      }
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ detail: "Not Found" }));
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  let liveCliVerified = false;
  try {
    const addr = server.address();
    const apiEnv = { RESEARCH_ATLAS_API_URL: `http://127.0.0.1:${addr.port}` };

    const rList1 = await runCtl(["entries-list", "alpha-solver"], apiEnv);
    assert.equal(rList1.status, 0, `entries-list failed: ${rList1.stdout} ${rList1.stderr}`);
    assert.equal(JSON.parse(rList1.stdout).project_id, "alpha-solver");

    const rList2 = await runCtl(["entries", "list", "alpha-solver", "--include-archived"], apiEnv);
    assert.equal(rList2.status, 0, `entries list alias failed: ${rList2.stdout} ${rList2.stderr}`);
    assert.equal(recorded.at(-1).method, "GET");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries?include_archived=true");

    const rUpsert = await runCtl(
      [
        "entries-upsert",
        "alpha-solver",
        "--title",
        "Solver Verification Notes",
        "--entry-key",
        "solver-verification",
        "--summary",
        "Mesh convergence and benchmark results.",
        "--kind",
        "deliverable",
        "--file-ids",
        "file-arch-notes,file-sem-01",
        "--pin",
        "--verify",
      ],
      apiEnv
    );
    assert.equal(rUpsert.status, 0, `entries-upsert failed: ${rUpsert.stdout} ${rUpsert.stderr}`);
    assert.equal(recorded.at(-1).method, "POST");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries");
    assert.deepEqual(recorded.at(-1).body, {
      title: "Solver Verification Notes",
      origin: "agent",
      entry_key: "solver-verification",
      summary: "Mesh convergence and benchmark results.",
      kind: "deliverable",
      file_ids: ["file-arch-notes", "file-sem-01"],
      is_pinned: true,
      is_verified: true,
    });

    const rUpsertAlias = await runCtl(
      ["entries", "upsert", "alpha-solver", "--title", "Alias Entry", "--origin", "agent"],
      apiEnv
    );
    assert.equal(rUpsertAlias.status, 0, `entries upsert alias failed: ${rUpsertAlias.stdout} ${rUpsertAlias.stderr}`);
    assert.equal(recorded.at(-1).body.title, "Alias Entry");

    const rUpdate = await runCtl(
      [
        "entries-update",
        "alpha-solver",
        "ent-1",
        "--summary",
        "Refined benchmark summary.",
        "--unpin",
        "--verify",
        "--unarchive",
        "--add-file-ids",
        "file-arch-notes",
        "--remove-file-ids",
        "file-sem-01",
      ],
      apiEnv
    );
    assert.equal(rUpdate.status, 0, `entries-update failed: ${rUpdate.stdout} ${rUpdate.stderr}`);
    assert.equal(recorded.at(-1).method, "PATCH");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries/ent-1");
    assert.deepEqual(recorded.at(-1).body, {
      origin: "agent",
      summary: "Refined benchmark summary.",
      is_pinned: false,
      is_verified: true,
      is_archived: false,
      add_file_ids: ["file-arch-notes"],
      remove_file_ids: ["file-sem-01"],
    });

    const rMerge = await runCtl(
      [
        "entries",
        "merge",
        "alpha-solver",
        "--target",
        "ent-1",
        "--sources",
        "ent-2,ent-3",
        "--title",
        "Merged Solver Track",
        "--summary",
        "Combined benchmark workstream.",
      ],
      apiEnv
    );
    assert.equal(rMerge.status, 0, `entries merge failed: ${rMerge.stdout} ${rMerge.stderr}`);
    assert.equal(recorded.at(-1).method, "POST");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries/merge");
    assert.deepEqual(recorded.at(-1).body, {
      source_entry_ids: ["ent-2", "ent-3"],
      target_entry_id: "ent-1",
      origin: "agent",
      title: "Merged Solver Track",
      summary: "Combined benchmark workstream.",
    });

    const rUpdateAlias = await runCtl(
      [
        "entries",
        "update",
        "alpha-solver",
        "ent-1",
        "--human-note",
        "Pinned during benchmark review.",
        "--archive",
      ],
      apiEnv
    );
    assert.equal(rUpdateAlias.status, 0, `entries update alias failed: ${rUpdateAlias.stdout} ${rUpdateAlias.stderr}`);
    assert.equal(recorded.at(-1).method, "PATCH");
    assert.deepEqual(recorded.at(-1).body, {
      origin: "agent",
      human_note: "Pinned during benchmark review.",
      is_archived: true,
    });

    const rMergeHyphen = await runCtl(
      ["entries-merge", "alpha-solver", "--target", "ent-1", "--sources", "ent-4"],
      apiEnv
    );
    assert.equal(rMergeHyphen.status, 0, `entries-merge failed: ${rMergeHyphen.stdout} ${rMergeHyphen.stderr}`);
    assert.equal(recorded.at(-1).method, "POST");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries/merge");
    assert.deepEqual(recorded.at(-1).body, {
      source_entry_ids: ["ent-4"],
      target_entry_id: "ent-1",
      origin: "agent",
    });

    const rReset = await runCtl(["entries-reset", "alpha-solver", "ent-1"], apiEnv);
    assert.equal(rReset.status, 0, `entries-reset failed: ${rReset.stdout} ${rReset.stderr}`);
    assert.equal(recorded.at(-1).method, "POST");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries/ent-1/reset");

    const rPrompt = await runCtl(["entries-prompt", "alpha-solver"], apiEnv);
    assert.equal(rPrompt.status, 0, `entries-prompt failed: ${rPrompt.stdout} ${rPrompt.stderr}`);
    assert.equal(recorded.at(-1).method, "GET");
    assert.equal(recorded.at(-1).url, "/api/projects/alpha-solver/entries/agent-prompt");

    const rNotFound = await runCtl(["entries-list", "missing-proj"], apiEnv);
    assert.equal(rNotFound.status, 1, "404 Project not found must return non-zero exit code");
    assert.equal(JSON.parse(rNotFound.stdout).ok, false);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }

  // 3b. Verify explicit --db override bypasses HTTP and invokes isolated Python CLI cleanly
  const fallbackRes = await runCtl(["entries-list", "alpha-solver", "--db", dbPath], {
    RESEARCH_ATLAS_HOME: path.dirname(dbPath),
    RESEARCH_ATLAS_DB: dbPath,
  });
  const fallbackJson = JSON.parse(fallbackRes.stdout);
  assert.equal(typeof fallbackJson, "object", "Fallback output must be valid JSON");

  // 4. Live Python CLI fallback check (runs full round-trip once backend `cli.py entries` is present)
  const pyCheck = spawnSync(PY_EXE, ["-m", "research_atlas.cli", "entries", "--help"], {
    cwd: path.join(REPO_ROOT, "backend"),
    env: { ...process.env, PYTHONUTF8: "1" },
    encoding: "utf8",
    windowsHide: true,
    timeout: 15000,
  });
  if (pyCheck.status === 0) {
    const cliList = spawnSync("node", ["--no-warnings", ctlPath, "entries-list", "alpha-solver", "--db", dbPath], {
      encoding: "utf8",
      env: { ...process.env, ...hookEnv },
      windowsHide: true,
      timeout: 20000,
    });
    assert.equal(cliList.status, 0, `Live Python CLI entries-list failed: ${cliList.stdout} ${cliList.stderr}`);
    const cliListJson = JSON.parse(cliList.stdout);
    assert.equal(cliListJson.project_id, "alpha-solver");
    assert.ok(Array.isArray(cliListJson.entries), "entries-list must return entries array");

    const cliUpsert1 = spawnSync(
      "node",
      [
        "--no-warnings",
        ctlPath,
        "entries-upsert",
        "alpha-solver",
        "--entry-key",
        "agent-bench-a",
        "--title",
        "Agent Curated Benchmark A",
        "--summary",
        "Primary benchmark suite.",
        "--human-note",
        "Curated via atlas-ctl",
        "--file-ids",
        "file-arch-notes",
        "--pin",
        "--verify",
        "--origin",
        "agent",
        "--db",
        dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliUpsert1.status, 0, `Live CLI entries-upsert A failed: ${cliUpsert1.stdout} ${cliUpsert1.stderr}`);
    const up1 = JSON.parse(cliUpsert1.stdout);
    const id1 = up1.entry?.id || up1.id;
    assert.ok(id1, `Missing entry id from entries-upsert: ${cliUpsert1.stdout}`);

    const cliUpdate1 = spawnSync(
      "node",
      [
        "--no-warnings",
        ctlPath,
        "entries-update",
        "alpha-solver",
        String(id1),
        "--summary",
        "Updated primary benchmark suite.",
        "--human-note",
        "Updated via entries-update fallback",
        "--origin",
        "agent",
        "--db",
        dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliUpdate1.status, 0, `Live CLI entries-update failed: ${cliUpdate1.stdout} ${cliUpdate1.stderr}`);
    assert.equal(JSON.parse(cliUpdate1.stdout).ok, true);

    const cliUpsert2 = spawnSync(
      "node",
      [
        "--no-warnings",
        ctlPath,
        "entries",
        "upsert",
        "alpha-solver",
        "--entry-key",
        "agent-bench-b",
        "--title",
        "Agent Curated Benchmark B",
        "--file-ids",
        "file-sem-01",
        "--origin",
        "agent",
        "--db",
        dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliUpsert2.status, 0, `Live CLI entries upsert B failed: ${cliUpsert2.stdout} ${cliUpsert2.stderr}`);
    const up2 = JSON.parse(cliUpsert2.stdout);
    const id2 = up2.entry?.id || up2.id;
    assert.ok(id2, `Missing entry id from entries upsert B: ${cliUpsert2.stdout}`);

    const cliMerge = spawnSync(
      "node",
      [
        "--no-warnings",
        ctlPath,
        "entries-merge",
        "alpha-solver",
        "--target",
        String(id1),
        "--sources",
        String(id2),
        "--title",
        "Agent Curated Combined Benchmark",
        "--origin",
        "agent",
        "--db",
        dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliMerge.status, 0, `Live CLI entries-merge failed: ${cliMerge.stdout} ${cliMerge.stderr}`);

    const cliPrompt = spawnSync(
      "node",
      ["--no-warnings", ctlPath, "entries-prompt", "alpha-solver", "--db", dbPath],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliPrompt.status, 0, `Live CLI entries-prompt failed: ${cliPrompt.stdout} ${cliPrompt.stderr}`);
    assert.ok(JSON.parse(cliPrompt.stdout).prompt_zh || JSON.parse(cliPrompt.stdout).prompt_en);

    const cliReset = spawnSync(
      "node",
      ["--no-warnings", ctlPath, "entries-reset", "alpha-solver", String(id1), "--db", dbPath],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true, timeout: 20000 }
    );
    assert.equal(cliReset.status, 0, `Live CLI entries-reset failed: ${cliReset.stdout} ${cliReset.stderr}`);
    assert.equal(JSON.parse(cliReset.stdout).ok, true);
    liveCliVerified = true;
  }

  return { http_requests_verified: recorded.length, live_cli_roundtrip_verified: liveCliVerified };
}

async function main() {
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "research-atlas-test-"));
  const tmpWorkspace = path.join(tmpRoot, "sample-workspace");
  const alphaDir = path.join(tmpWorkspace, "Research", "AlphaSolver");
  const proposalDir = path.join(tmpWorkspace, "Research", "Proposal");
  const genDir = path.join(tmpWorkspace, "Projects", "my-project");
  const hobbyDir = path.join(tmpWorkspace, "HobbyGame");
  const unrelatedDir = path.join(tmpRoot, "unrelated-folder");
  const tmpArtifactDir = path.join(tmpRoot, "artifact-conv-1");
  for (const d of [alphaDir, proposalDir, genDir, hobbyDir, unrelatedDir, tmpArtifactDir]) {
    fs.mkdirSync(d, { recursive: true });
  }

  try {
    // 1. Static Manifest, Lean Core vs. Optional Skills Layout & Budget Checks
    const pluginJson = JSON.parse(fs.readFileSync(path.join(AGY_ROOT, "plugin.json"), "utf8"));
    assert.equal(pluginJson.name, "research-atlas");
    assert.equal(pluginJson.version, "0.1.0-beta.1");
    assert.equal(pluginJson.author, "YoruJiQAQ");
    assert.equal(pluginJson.repository, "https://github.com/YoruJiQAQ/research-atlas");
    assert.equal(pluginJson.suggestedPrompts.length, 3);
    assert.ok(fs.existsSync(path.join(AGY_ROOT, pluginJson.logo)));

    const hooksJson = JSON.parse(fs.readFileSync(path.join(AGY_ROOT, "hooks.json"), "utf8"));
    assert.deepEqual(Object.keys(hooksJson["research-atlas-context"]).sort(), ["Stop"]);

    // Verify visual-cognitive-declutter is moved out of unconditional core bundle into plugin/optional-skills/
    assert.equal(
      fs.existsSync(path.join(AGY_ROOT, "skills", "visual-cognitive-declutter")),
      false,
      "visual-cognitive-declutter must NOT live inside unconditional plugin/antigravity/skills/"
    );
    for (const optRel of [
      ["atlas-paper-library", "SKILL.md"],
      ["atlas-compute-ops", "SKILL.md"],
      ["visual-cognitive-declutter", "SKILL.md"],
      ["visual-cognitive-declutter", "scripts", "declutter_audit.py"],
    ]) {
      assert.ok(fs.existsSync(path.join(OPT_SKILLS_ROOT, ...optRel)), `Missing optional skill asset: ${optRel.join("/")}`);
    }

    for (const p of [path.join(AGY_ROOT, "rules", "AGENTS.md"), path.join(CODEX_ROOT, "AGENTS.md")]) {
      const txt = fs.readFileSync(p, "utf8");
      assert.ok(txt.trimEnd().split(/\r?\n/).length <= 45, `${p} exceeds 45 lines`);
      assert.ok(Buffer.byteLength(txt, "utf8") < 1536, `${p} exceeds 1.5 KB`);
      assert.equal(txt.includes("Zotero"), false, `Lean core ${p} must not force Zotero rules`);
      assert.equal(txt.includes("compute-claim"), false, `Lean core ${p} must not force compute rules`);
    }

    const agySkillTxt = fs.readFileSync(path.join(AGY_ROOT, "skills", "research-atlas", "SKILL.md"), "utf8");
    const codexSkillTxt = fs.readFileSync(path.join(CODEX_ROOT, "skills", "research-atlas", "SKILL.md"), "utf8");
    for (const [label, txt] of [
      ["antigravity/SKILL.md", agySkillTxt],
      ["codex/SKILL.md", codexSkillTxt],
    ]) {
      assert.ok(txt.includes("Agent Initialization Protocol"), `${label} missing Agent Initialization Protocol`);
      assert.ok(txt.includes("taxonomy_profile.json"), `${label} missing taxonomy_profile.json instructions`);
      assert.ok(txt.includes("Human-AI Project Entry Curation"), `${label} missing Human-AI Project Entry Curation`);
      assert.ok(txt.includes("human > agent > auto"), `${label} missing 3-tier authority rule`);
      assert.ok(txt.includes("entries-list") && txt.includes("entries-upsert") && txt.includes("entries-merge"), `${label} missing entries-* commands`);
      assert.equal(txt.includes("atlas_exchange_dispatch"), false, `${label} still references retired atlas_exchange_dispatch`);
      assert.equal(txt.includes("handoff_ready"), false, `${label} still references retired handoff_ready`);
      assert.equal(txt.includes("paper_catalog("), false, `Lean core ${label} must not bake paper_catalog protocol`);
      assert.equal(txt.includes("compute-claim"), false, `Lean core ${label} must not bake compute-claim protocol`);
    }
    const optPaperSkill = fs.readFileSync(path.join(OPT_SKILLS_ROOT, "atlas-paper-library", "SKILL.md"), "utf8");
    assert.ok(optPaperSkill.includes("paper_catalog") && optPaperSkill.includes("paper_figures"));
    const optComputeSkill = fs.readFileSync(path.join(OPT_SKILLS_ROOT, "atlas-compute-ops", "SKILL.md"), "utf8");
    assert.ok(optComputeSkill.includes("compute-status") && optComputeSkill.includes("compute-claim") && optComputeSkill.includes("compute-watch"));

    // 2. Modular installer test (lean default vs opt-in vs --core-only revert) in isolated home
    const installerStats = testModularInstaller(tmpRoot);

    // 3. Seed isolated fixture DB
    const dbPath = seedFixtureDb(tmpRoot, tmpWorkspace);
    const hookEnv = {
      RESEARCH_ATLAS_HOME: tmpRoot,
      RESEARCH_ATLAS_DB: dbPath,
      RESEARCH_ATLAS_CORPUS_ROOT: tmpWorkspace,
    };

    // 4a. SessionStart inside AlphaSolver + provenance tag + research_claims
    const s1 = runHook(
      { hookEventName: "SessionStart", conversationId: "test-conv-1", cwd: alphaDir, workspacePaths: [alphaDir] },
      hookEnv
    );
    const s1Msg = s1.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "";
    assert.ok(/\[Research Atlas · 项目档案 · pkt:[0-9a-f]{8}\]/.test(s1Msg));
    assert.ok(s1Msg.includes("alpha-solver") && s1Msg.includes(`conversation://${CONV_AGY_ID.slice(0, 8)}`));
    assert.ok(s1Msg.includes("Active decisions/corrections:"));
    assert.ok(s1Msg.endsWith("Drill-down: call `atlas_search`, `atlas_timeline`, or `atlas_detail` before rescanning folders."));

    // 4b. Path priority parity + general project resolution
    const sPrio = runHook(
      { hookEventName: "SessionStart", conversationId: "test-conv-prio", cwd: proposalDir, workspacePaths: [proposalDir] },
      hookEnv
    );
    assert.ok((sPrio.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "").includes("gamma-report-final"));

    process.env.RESEARCH_ATLAS_DB = dbPath;
    const dbResolve = await withReadOnlyDb((db) => resolveProjectForPaths(db, proposalDir));
    const dbResolveGen = await withReadOnlyDb((db) => resolveProjectForPaths(db, genDir));
    delete process.env.RESEARCH_ATLAS_DB;
    assert.equal(dbResolve.data?.project_id, "gamma-report-final");
    assert.equal(dbResolveGen.data?.project_id, "my-project");

    assert.deepEqual(runHook({ hookEventName: "SessionStart", conversationId: "ext", cwd: unrelatedDir }, hookEnv).out, {});

    // 4c. PreInvocation(0) + unified hook-state + revision-aware re-injection + post-trim dedup
    const p0 = runHook(
      {
        hookEventName: "PreInvocation",
        invocationNum: 0,
        conversationId: "test-conv-1",
        artifactDirectoryPath: tmpArtifactDir,
        cwd: alphaDir,
        lastUserInput: "thermal solver architecture benchmark 网格收敛稳定性之前讨论了什么结论？",
      },
      hookEnv
    );
    const p0Msg = p0.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "";
    assert.ok(/\[Research Atlas · 任务上下文 · pkt:[0-9a-f]{8}\]/.test(p0Msg));
    assert.ok(p0Msg.includes("[claim · correction") && p0Msg.includes("user-correction"));
    assert.ok(p0Msg.includes(`conversation://${CONV_AGY_ID}`));
    assert.ok(!p0Msg.includes("HobbyGame"));

    const unifiedStateFile = hookStatePathFor(tmpRoot, "test-conv-1");
    assert.ok(fs.existsSync(unifiedStateFile));
    assert.equal(fs.existsSync(path.join(tmpArtifactDir, "scratch", ".atlas_hook_state.json")), false);

    const savedState = JSON.parse(fs.readFileSync(unifiedStateFile, "utf8"));
    const injectedArr = savedState.conversations["test-conv-1"].injected;
    assert.ok(savedState.lastPromptHash && injectedArr.length >= 2);
    assert.ok(injectedArr.every((k) => k.split(":").length >= 3));

    const p0Dup = runHook(
      {
        hookEventName: "PreInvocation",
        invocationNum: 0,
        conversationId: "test-conv-1",
        artifactDirectoryPath: tmpArtifactDir,
        cwd: alphaDir,
        lastUserInput: "thermal solver architecture benchmark 网格收敛稳定性之前讨论了什么结论？",
      },
      hookEnv
    );
    assert.deepEqual(p0Dup.out, {});

    if (!injectedArr.some((k) => k.startsWith("file:file-arch-notes:"))) {
      const seedNotes = runHook(
        {
          hookEventName: "PreInvocation",
          invocationNum: 0,
          conversationId: "test-conv-1",
          cwd: alphaDir,
          lastUserInput: "Check architecture_benchmark_notes.md for mesh convergence",
        },
        hookEnv
      );
      assert.ok((seedNotes.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "").includes("architecture_benchmark_notes.md"));
    }
    bumpFileRevision(dbPath, "file-arch-notes", "19200:1766500000000000000", "verified");
    const pRevised = runHook(
      {
        hookEventName: "PreInvocation",
        invocationNum: 0,
        conversationId: "test-conv-1",
        cwd: alphaDir,
        lastUserInput: "Re-check updated architecture_benchmark_notes.md mesh convergence revision",
      },
      hookEnv
    );
    assert.ok((pRevised.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "").includes("architecture_benchmark_notes.md"));

    const pOv1 = runHook(
      {
        hookEventName: "PreInvocation",
        invocationNum: 0,
        conversationId: "test-conv-overflow",
        cwd: alphaDir,
        lastUserInput: "Inspect Flux inversion spectrum benchmark files",
      },
      hookEnv
    );
    const ov1Msg = pOv1.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "";
    const ovState = JSON.parse(fs.readFileSync(hookStatePathFor(tmpRoot, "test-conv-overflow"), "utf8"));
    const ovInjected = ovState.conversations["test-conv-overflow"].injected.filter((k) => k.startsWith("file:file-overflow-"));
    assert.ok(ovInjected.length >= 1 && ovInjected.length < 4);
    for (const k of ovInjected) {
      const idx = k.split(":")[1].split("-").at(-1);
      assert.ok(ov1Msg.includes(`Flux_overflow_${idx}`));
    }
    const pOv2 = runHook(
      {
        hookEventName: "PreInvocation",
        invocationNum: 0,
        conversationId: "test-conv-overflow",
        cwd: alphaDir,
        lastUserInput: "Show remaining Flux inversion spectrum benchmark files",
      },
      hookEnv
    );
    assert.ok((pOv2.out?.injectSteps?.[0]?.systemMessage?.systemMessage || "").includes("Flux_overflow_"));

    assert.deepEqual(
      runHook({ hookEventName: "PreInvocation", invocationNum: 1, conversationId: "g1", lastUserInput: "thermal solver architecture benchmark" }, hookEnv).out,
      {}
    );
    assert.deepEqual(
      runHook({ hookEventName: "PreInvocation", invocationNum: 0, conversationId: "g2", lastUserInput: "Please center this CSS flex container horizontally" }, hookEnv).out,
      {}
    );
    assert.deepEqual(
      runHook({ hookEventName: "PreInvocation", invocationNum: 0, conversationId: "g3", cwd: unrelatedDir, lastUserInput: "并且按住ctrl之后，刚才那个按钮旁边显示小选项" }, hookEnv).out,
      {}
    );
    assert.deepEqual(
      runHook({ hookEventName: "PreInvocation", invocationNum: 0, conversationId: "g4", cwd: alphaDir, lastUserInput: "并且按住ctrl之后，刚才那个按钮旁边显示小选项" }, hookEnv).out,
      {}
    );

    const stopOk = runHook(
      {
        hookEventName: "Stop",
        conversationId: "test-conv-1",
        transcriptPath: path.join(tmpRoot, "fake-transcript.jsonl"),
        terminationReason: "NO_TOOL_CALL",
        continuationActive: false,
      },
      hookEnv
    );
    assert.deepEqual(stopOk.out, {});
    const dirtyPath = path.join(tmpRoot, "dirty.ndjson");
    assert.equal(fs.readFileSync(dirtyPath, "utf8").trim().split(/\r?\n/).length, 1);

    // 5. Codex hook adapter smoke test
    const cxSess = runCodexHook({ hook_event_name: "SessionStart", session_id: "codex-smoke-1", cwd: alphaDir }, hookEnv);
    assert.equal(cxSess.hookSpecificOutput?.hookEventName, "SessionStart");
    assert.ok(cxSess.hookSpecificOutput?.additionalContext?.includes("alpha-solver"));

    const cxPrompt = runCodexHook(
      {
        hook_event_name: "UserPromptSubmit",
        session_id: "codex-smoke-1",
        cwd: alphaDir,
        prompt: "thermal solver architecture benchmark 网格收敛稳定性之前讨论了什么结论？",
      },
      hookEnv
    );
    assert.equal(cxPrompt.hookSpecificOutput?.hookEventName, "UserPromptSubmit");
    assert.ok(cxPrompt.hookSpecificOutput?.additionalContext?.includes("pkt:"));
    assert.deepEqual(
      runCodexHook({ hook_event_name: "UserPromptSubmit", session_id: "codex-smoke-2", cwd: unrelatedDir, prompt: "并且按住ctrl之后，刚才那个按钮旁边显示小选项" }, hookEnv),
      {}
    );
    assert.deepEqual(runCodexHook({ hook_event_name: "Stop", session_id: "codex-smoke-1", cwd: alphaDir }, hookEnv), {});
    assert.equal(fs.readFileSync(dirtyPath, "utf8").trim().split(/\r?\n/).length, 2);

    // 6. atlas-ctl.mjs CLI smoke tests
    const ctlPath = path.join(AGY_ROOT, "skills", "research-atlas", "scripts", "atlas-ctl.mjs");
    const ctlSearch = spawnSync("node", ["--no-warnings", ctlPath, "search", "thermal solver architecture benchmark", "--db", dbPath], {
      encoding: "utf8",
      windowsHide: true,
    });
    assert.equal(ctlSearch.status, 0);
    const ctlJson = JSON.parse(ctlSearch.stdout);
    assert.ok(ctlJson.hits.length >= 2);

    const ctlTl = spawnSync("node", ["--no-warnings", ctlPath, "timeline", "codex:jsonl-fallback-conv", "--around", "42", "--db", dbPath], {
      encoding: "utf8",
      windowsHide: true,
    });
    assert.equal(ctlTl.status, 0);
    const ctlTlJson = JSON.parse(ctlTl.stdout);
    assert.equal(ctlTlJson.window_source, "indexed_anchors");
    assert.equal(ctlTlJson.coordinate_kind, "jsonl_line");
    assert.equal(ctlTlJson.anchors[0].coordinate_value, 42);

    const ctlDetail = spawnSync("node", ["--no-warnings", ctlPath, "detail", "file:file-arch-notes", "anchor:anc-arch-pivot", "--db", dbPath], {
      encoding: "utf8",
      windowsHide: true,
    });
    assert.equal(ctlDetail.status, 0);
    const ctlDetailItems = JSON.parse(ctlDetail.stdout).items;
    assert.equal(ctlDetailItems.length, 2);
    assert.equal(ctlDetailItems[0].metadata.review_state, "verified");
    assert.equal(ctlDetailItems[1].metadata.coordinate_kind, "step_index");

    const ctlCtx = spawnSync("node", ["--no-warnings", ctlPath, "context", "--path", alphaDir, "--db", dbPath], {
      encoding: "utf8",
      windowsHide: true,
    });
    assert.equal(ctlCtx.status, 0);
    assert.equal(JSON.parse(ctlCtx.stdout).project.id, "alpha-solver");

    // 6b. Human-AI Project Entries bridge tests (help, validation, HTTP contract, Python CLI fallback)
    const entriesBridgeStats = await testEntriesBridge(ctlPath, dbPath, hookEnv);

    // 7a. MCP Server LEAN DEFAULT mode (no settings.json -> 15 core tools, 0 paper_* tools!)
    const mcpLeanStats = await testMcpLeanDefault(dbPath, alphaDir, genDir);

    // 7b. Verify compute-status defaults cleanly to disabled on fresh RESEARCH_ATLAS_HOME
    const ctlCompDisabled = spawnSync("node", ["--no-warnings", ctlPath, "compute-status", "--db", dbPath], {
      encoding: "utf8",
      env: { ...process.env, ...hookEnv },
      windowsHide: true,
    });
    assert.equal(ctlCompDisabled.status, 0, `compute-status (disabled) failed: ${ctlCompDisabled.stdout} ${ctlCompDisabled.stderr}`);
    const compDisabledJson = JSON.parse(ctlCompDisabled.stdout);
    assert.equal(compDisabledJson.enabled, false, "compute_ops must default to disabled on fresh RESEARCH_ATLAS_HOME");

    // 8. Opt in to optional modules + skills in isolated temp settings.json
    fs.writeFileSync(
      path.join(tmpRoot, "settings.json"),
      JSON.stringify({
        default_corpus_root: tmpWorkspace,
        default_corpus_workspace_id: "sample-workspace",
        onboarding_completed: true,
        optional_modules: {
          mineru: true,
          zotero: true,
          deepseek: false,
          compute_ops: true,
          fastembed: false,
          libreoffice: false,
        },
        optional_skills: {
          paper_library: true,
          compute_ops: true,
          visual_declutter: true,
        },
      }, null, 2),
      "utf8"
    );

    // 8a. MCP Server OPT-IN mode (22 tools: 15 core + 7 paper_*)
    const mcpOptInStats = await testMcpWithPapersEnabled(dbPath);

    // 8b. Compute Ops Broker CLI tests when compute_ops is enabled
    const ctlCompStatus = spawnSync("node", ["--no-warnings", ctlPath, "compute-status", "--db", dbPath], {
      encoding: "utf8",
      env: { ...process.env, ...hookEnv },
      windowsHide: true,
    });
    assert.equal(ctlCompStatus.status, 0, `compute-status failed: ${ctlCompStatus.stdout} ${ctlCompStatus.stderr}`);
    const compStatusJson = JSON.parse(ctlCompStatus.stdout);
    assert.equal(compStatusJson.ok, true);
    assert.ok(compStatusJson.resource_pools?.desktop_cpu, "Missing desktop_cpu pool");
    assert.ok(compStatusJson.resource_pools?.desktop_gpu, "Missing desktop_gpu pool");

    const ctlRecGpu = spawnSync(
      "node",
      ["--no-warnings", ctlPath, "compute-recommend", "--type", "gpu_mlip", "--gpu", "--db", dbPath],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlRecGpu.status, 0, `compute-recommend gpu failed: ${ctlRecGpu.stdout} ${ctlRecGpu.stderr}`);
    assert.equal(JSON.parse(ctlRecGpu.stdout).primary?.target, "desktop_gpu");

    const tmpProg = path.join(tmpRoot, "smoke_gpu.progress.json");
    fs.writeFileSync(tmpProg, JSON.stringify({ status: "running", pct: 10, etaHours: 25.0 }), "utf8");
    const ctlClaim1 = spawnSync(
      "node",
      [
        "--no-warnings", ctlPath, "compute-claim",
        "--title", "Smoke GPU Benchmark A", "--target", "desktop_gpu",
        "--budget-hours", "4", "--progress-file", tmpProg, "--db", dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlClaim1.status, 0, `compute-claim A failed: ${ctlClaim1.stdout} ${ctlClaim1.stderr}`);
    const smokeJobId = JSON.parse(ctlClaim1.stdout).job?.job_id;
    assert.ok(smokeJobId);

    const ctlClaim2 = spawnSync(
      "node",
      [
        "--no-warnings", ctlPath, "compute-claim",
        "--title", "Smoke GPU Benchmark B", "--target", "desktop_gpu", "--db", dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlClaim2.status, 2);
    assert.equal(JSON.parse(ctlClaim2.stdout).conflict, true);

    const ctlWatchEta = spawnSync(
      "node",
      [
        "--no-warnings", ctlPath, "compute-watch", smokeJobId,
        "--budget-hours", "4", "--max-eta-multiplier", "2",
        "--progress-file", tmpProg, "--poll", "0.2", "--timeout", "10", "--db", dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlWatchEta.status, 0);
    assert.equal(JSON.parse(ctlWatchEta.stdout).wakeup, "eta_overrun");

    fs.writeFileSync(tmpProg, JSON.stringify({ status: "completed", pct: 100, etaHours: 0 }), "utf8");
    const ctlWatchDone = spawnSync(
      "node",
      [
        "--no-warnings", ctlPath, "compute-watch", smokeJobId,
        "--progress-file", tmpProg, "--poll", "0.2", "--timeout", "10", "--db", dbPath,
      ],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlWatchDone.status, 0);
    assert.equal(JSON.parse(ctlWatchDone.stdout).wakeup, "completed");

    const ctlRel = spawnSync(
      "node",
      ["--no-warnings", ctlPath, "compute-release", smokeJobId, "--status", "completed", "--message", "smoke done", "--db", dbPath],
      { encoding: "utf8", env: { ...process.env, ...hookEnv }, windowsHide: true }
    );
    assert.equal(ctlRel.status, 0);
    assert.equal(JSON.parse(ctlRel.stdout).ok, true);

    console.log(
      JSON.stringify(
        {
          ok: true,
          verified: [
            "lean_core_vs_optional_skills_layout",
            "modular_installer_lean_optin_and_revert",
            "mcp_lean_default_15_tools",
            "mcp_optin_papers_22_tools",
            "compute_ops_disabled_by_default_and_optin_lease_loop",
            "unified_hook_state_root",
            "path_priority_parity_desc",
            "general_and_research_domains",
            "post_trim_dedup_and_revision_reinjection",
            "codex_lifecycle_hook_adapter",
            "agent_initialization_protocol_docs",
            "project_entries_agent_bridge",
          ],
          entries_bridge: entriesBridgeStats,
          installer: installerStats,
          hook_latencies_ms: {
            sessionStart_research: s1.ms,
            sessionStart_priority: sPrio.ms,
            preInvocation_0_hit: p0.ms,
            preInvocation_0_wakeup_dedup: p0Dup.ms,
            preInvocation_revision_reinject: pRevised.ms,
            stop_normal: stopOk.ms,
          },
          ctl_search_ms: ctlJson.stage1_ms,
          mcp: { ...mcpLeanStats, ...mcpOptInStats },
        },
        null,
        2
      )
    );
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error("TEST FAILED:", err);
  process.exit(1);
});
