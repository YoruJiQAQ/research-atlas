#!/usr/bin/env node
/**
 * Research Atlas — Safe Idempotent Installer for Antigravity Plugin & Codex Parity.
 *
 * Usage:
 *   node plugin/install.mjs --dry-run                             (default; preview planned actions)
 *   node plugin/install.mjs --apply                               (apply lean core + any skills enabled in settings.json)
 *   node plugin/install.mjs --apply --core-only                   (lean core research-atlas skill only; skips/cleans optional skills)
 *   node plugin/install.mjs --apply --with-papers                 (opt in to optional atlas-paper-library skill)
 *   node plugin/install.mjs --apply --with-compute                (opt in to optional atlas-compute-ops skill)
 *   node plugin/install.mjs --apply --with-declutter              (opt in to optional visual-cognitive-declutter skill)
 *   node plugin/install.mjs --apply --all-optional                (opt in to all 3 optional companion skills)
 *   node plugin/install.mjs --apply --enable-codex-hooks          (also opt-in merge ~/.codex/hooks.json)
 *
 * Hard Safety Invariants:
 * - NEVER writes inside any configured user workspace/corpus directory.
 * - NEVER touches ~/.gemini/config/config.json.
 * - Backs up ~/.codex/config.toml before editing and verifies Codex's existing
 *   `notify` line is byte-for-byte unchanged after writing.
 * - Preserves all existing content in ~/.codex/AGENTS.md (uses sentinel block).
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_AGY = path.join(__dirname, "antigravity");
const SRC_CODEX = path.join(__dirname, "codex");
const SRC_OPTIONAL_SKILLS = path.join(__dirname, "optional-skills");

const HOME = process.env.RESEARCH_ATLAS_TARGET_HOME
  ? path.resolve(process.env.RESEARCH_ATLAS_TARGET_HOME)
  : os.homedir();
const TARGET_AGY_PLUGIN = path.join(HOME, ".gemini", "config", "plugins", "research-atlas");
const TARGET_AGY_GLOBAL_SKILLS = path.join(HOME, ".gemini", "config", "skills");
const TARGET_CODEX_SKILLS = path.join(HOME, ".codex", "skills");
const TARGET_CODEX_SKILL = path.join(TARGET_CODEX_SKILLS, "research-atlas");
const TARGET_CODEX_AGENTS_MD = path.join(HOME, ".codex", "AGENTS.md");
const TARGET_CODEX_CONFIG_TOML = path.join(HOME, ".codex", "config.toml");
const TARGET_CODEX_HOOKS_JSON = path.join(HOME, ".codex", "hooks.json");

const OPTIONAL_SKILL_SPECS = [
  {
    key: "paper_library",
    dirName: "atlas-paper-library",
    withFlag: "--with-papers",
    noFlag: "--no-papers",
    syncAgyGlobal: false,
    ruleLine:
      "- **Papers (Opt-In)**: Load `atlas-paper-library` (`paper_catalog` -> `paper_abstracts` -> `paper_read`/`paper_figures`; never conclude from abstracts alone).",
  },
  {
    key: "compute_ops",
    dirName: "atlas-compute-ops",
    withFlag: "--with-compute",
    noFlag: "--no-compute",
    syncAgyGlobal: false,
    ruleLine:
      "- **Compute (Opt-In)**: Load `atlas-compute-ops`; run `atlas-ctl.mjs compute-status` + `compute-claim` before heavy jobs and release on exit.",
  },
  {
    key: "visual_declutter",
    dirName: "visual-cognitive-declutter",
    withFlag: "--with-declutter",
    noFlag: "--no-declutter",
    syncAgyGlobal: true,
    ruleLine:
      "- **Declutter (Opt-In)**: Load `visual-cognitive-declutter` when reviewing UI copy or scientific plots.",
  },
];

function getAtlasHome() {
  if (process.env.RESEARCH_ATLAS_HOME) return path.resolve(process.env.RESEARCH_ATLAS_HOME);
  if (process.env.LOCALAPPDATA) return path.join(process.env.LOCALAPPDATA, "ResearchAtlas");
  return path.join(HOME, ".research-atlas");
}

function readLocalSettings() {
  const settingsPath = path.join(getAtlasHome(), "settings.json");
  try {
    if (fs.existsSync(settingsPath)) {
      const parsed = JSON.parse(fs.readFileSync(settingsPath, "utf8"));
      return parsed && typeof parsed === "object" ? parsed : {};
    }
  } catch {}
  return {};
}

function loadProtectedCorpusRoots(settings) {
  const roots = new Set([path.join(HOME, ".gemini", "config", "config.json").toLowerCase()]);
  if (process.env.RESEARCH_ATLAS_CORPUS_ROOT) {
    roots.add(path.resolve(process.env.RESEARCH_ATLAS_CORPUS_ROOT).toLowerCase());
  }
  if (typeof settings?.default_corpus_root === "string" && settings.default_corpus_root.trim()) {
    roots.add(path.resolve(settings.default_corpus_root.trim()).toLowerCase());
  }
  const groups = settings?.workspace_groups?.groups;
  if (Array.isArray(groups)) {
    for (const g of groups) {
      if (!Array.isArray(g?.paths)) continue;
      for (const p of g.paths) {
        if (typeof p === "string" && p.trim()) {
          roots.add(path.resolve(p.trim()).toLowerCase());
        }
      }
    }
  }
  return Array.from(roots);
}

function resolveOptionalSkillsSelection(settings, argsSet) {
  const mods = settings?.optional_modules && typeof settings.optional_modules === "object" ? settings.optional_modules : {};
  const skills = settings?.optional_skills && typeof settings.optional_skills === "object" ? settings.optional_skills : {};

  // Fresh install defaults to all false; explicit optional_skills overrides optional_modules fallback
  const selected = {
    paper_library: Boolean(
      skills.paper_library !== undefined ? skills.paper_library : (mods.zotero || mods.mineru || false)
    ),
    compute_ops: Boolean(
      skills.compute_ops !== undefined ? skills.compute_ops : (mods.compute_ops || false)
    ),
    visual_declutter: Boolean(skills.visual_declutter || false),
  };

  if (argsSet.has("--core-only")) {
    selected.paper_library = false;
    selected.compute_ops = false;
    selected.visual_declutter = false;
  }
  if (argsSet.has("--all-optional")) {
    selected.paper_library = true;
    selected.compute_ops = true;
    selected.visual_declutter = true;
  }
  for (const spec of OPTIONAL_SKILL_SPECS) {
    if (argsSet.has(spec.withFlag)) selected[spec.key] = true;
    if (argsSet.has(spec.noFlag)) selected[spec.key] = false;
  }
  return selected;
}

function composeAgentsMd(baseText, selectedSkills, { hasSentinels = false } = {}) {
  const extraLines = OPTIONAL_SKILL_SPECS
    .filter((spec) => selectedSkills[spec.key])
    .map((spec) => spec.ruleLine);
  if (!extraLines.length) {
    return baseText.endsWith("\n") ? baseText : baseText + "\n";
  }
  const trimmed = baseText.trimEnd();
  if (hasSentinels) {
    const endMarker = "<!-- research-atlas:end -->";
    const idx = trimmed.lastIndexOf(endMarker);
    if (idx !== -1) {
      const head = trimmed.slice(0, idx).trimEnd();
      return `${head}\n${extraLines.join("\n")}\n${endMarker}\n`;
    }
  }
  return `${trimmed}\n${extraLines.join("\n")}\n`;
}

const LOCAL_SETTINGS = readLocalSettings();
const FORBIDDEN_PATHS = loadProtectedCorpusRoots(LOCAL_SETTINGS);

function assertSafeTarget(targetPath) {
  const resolved = path.resolve(targetPath).toLowerCase();
  for (const forbidden of FORBIDDEN_PATHS) {
    if (resolved === forbidden || resolved.startsWith(forbidden + path.sep)) {
      throw new Error(`SAFETY ABORT: Refusing to touch protected path: ${targetPath}`);
    }
  }
}

function copyTreeFiltered(srcDir, dstDir, { excludeNames = new Set(), dryRun = true }) {
  assertSafeTarget(dstDir);
  const copied = [];
  function walk(curSrc, curDst) {
    const entries = fs.readdirSync(curSrc, { withFileTypes: true });
    if (!dryRun) fs.mkdirSync(curDst, { recursive: true });
    for (const ent of entries) {
      if (excludeNames.has(ent.name)) continue;
      const sPath = path.join(curSrc, ent.name);
      const dPath = path.join(curDst, ent.name);
      if (ent.isDirectory()) {
        walk(sPath, dPath);
      } else if (ent.isFile()) {
        if (!dryRun) {
          fs.copyFileSync(sPath, dPath);
        }
        copied.push(path.relative(dstDir, dPath));
      }
    }
  }
  walk(srcDir, dstDir);
  return copied;
}

function removeDirIfPresent(targetDir, { dryRun = true }) {
  assertSafeTarget(targetDir);
  if (!fs.existsSync(targetDir)) return false;
  if (!dryRun) {
    fs.rmSync(targetDir, { recursive: true, force: true });
  }
  return true;
}

function mergeAgentsMd(existingRaw, newBlock) {
  const startMarker = "<!-- research-atlas:start -->";
  const endMarker = "<!-- research-atlas:end -->";
  const trimmedNew = newBlock.trim();

  if (!existingRaw || !existingRaw.trim()) {
    return { mode: "create", content: trimmedNew + "\n" };
  }
  const sIdx = existingRaw.indexOf(startMarker);
  const eIdx = existingRaw.indexOf(endMarker);
  if (sIdx !== -1 && eIdx !== -1 && eIdx > sIdx) {
    const updated =
      existingRaw.slice(0, sIdx) + trimmedNew + existingRaw.slice(eIdx + endMarker.length);
    return {
      mode: updated === existingRaw ? "unchanged" : "update_block",
      content: updated.endsWith("\n") ? updated : updated + "\n",
    };
  }
  const sep = existingRaw.endsWith("\n\n") ? "" : existingRaw.endsWith("\n") ? "\n" : "\n\n";
  return { mode: "append", content: existingRaw + sep + trimmedNew + "\n" };
}

function extractNotifyLine(tomlText) {
  const lines = tomlText.split(/\r?\n/);
  return lines.find((l) => /^\s*notify\s*=/.test(l)) ?? null;
}

function buildCodexMcpBlock(installedServerIndexPath) {
  return [
    "",
    "# Research Atlas — Read-only local SQLite WAL MCP server",
    "[mcp_servers.research_atlas]",
    'command = "node"',
    `args = ["--no-warnings", '${installedServerIndexPath}']`,
    "startup_timeout_sec = 30",
    "",
    "[mcp_servers.research_atlas.env]",
    'RESEARCH_ATLAS_API_URL = "http://127.0.0.1:8765"',
    "",
  ].join("\n");
}

function findCodexBinaries() {
  const desktopFound = [];
  const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
  const desktopBinRoot = path.join(localAppData, "OpenAI", "Codex", "bin");
  try {
    if (fs.existsSync(desktopBinRoot)) {
      for (const ent of fs.readdirSync(desktopBinRoot, { withFileTypes: true })) {
        if (!ent.isDirectory()) continue;
        const exe = path.join(desktopBinRoot, ent.name, "codex.exe");
        if (fs.existsSync(exe)) {
          const st = fs.statSync(exe);
          desktopFound.push({ kind: "desktop_exe", path: exe, mtimeMs: st.mtimeMs });
        }
      }
    }
  } catch {}
  desktopFound.sort((a, b) => b.mtimeMs - a.mtimeMs);
  const found = desktopFound.slice(0, 1).map(({ kind, path: p }) => ({ kind, path: p }));
  const appData = process.env.APPDATA || path.join(os.homedir(), "AppData", "Roaming");
  const npmCmd = path.join(appData, "npm", "codex.cmd");
  if (fs.existsSync(npmCmd)) found.push({ kind: "npm_cmd", path: npmCmd });
  return found;
}

export function detectCodexHookSupport() {
  const bins = findCodexBinaries();
  const info = {
    detectedBinaries: [],
    preferredVersion: null,
    hooksFeatureSupported: false,
    hooksFeatureStatus: "unknown",
    hooksJsonPath: TARGET_CODEX_HOOKS_JSON,
    hooksJsonExists: fs.existsSync(TARGET_CODEX_HOOKS_JSON),
    researchAtlasHooksConfigured: false,
    optInCommand: "node plugin/install.mjs --apply --enable-codex-hooks",
  };

  for (const bin of bins) {
    try {
      const verRes =
        bin.kind === "npm_cmd"
          ? spawnSync("cmd.exe", ["/c", bin.path, "--version"], { encoding: "utf8", windowsHide: true, timeout: 4000 })
          : spawnSync(bin.path, ["--version"], { encoding: "utf8", windowsHide: true, timeout: 4000 });
      const verText = (verRes.stdout || "").trim();
      const entry = { kind: bin.kind, path: bin.path, version: verText || null };
      if (!info.preferredVersion && verText) info.preferredVersion = verText;

      if (bin.kind === "desktop_exe" || !info.hooksFeatureSupported) {
        const featRes =
          bin.kind === "npm_cmd"
            ? spawnSync("cmd.exe", ["/c", bin.path, "features", "list"], { encoding: "utf8", windowsHide: true, timeout: 4000 })
            : spawnSync(bin.path, ["features", "list"], { encoding: "utf8", windowsHide: true, timeout: 4000 });
        const featOut = (featRes.stdout || "") + "\n" + (featRes.stderr || "");
        const m = featOut.match(/^\s*hooks\s+(\S+)\s+(true|false)\s*$/m);
        if (m) {
          entry.hooksFeature = `${m[1]} (${m[2]})`;
          if (m[2] === "true") {
            info.hooksFeatureSupported = true;
            info.hooksFeatureStatus = `${m[1]} (${m[2]})`;
          } else if (info.hooksFeatureStatus === "unknown") {
            info.hooksFeatureStatus = `${m[1]} (${m[2]})`;
          }
        }
      }
      info.detectedBinaries.push(entry);
    } catch {}
  }

  if (info.hooksJsonExists) {
    try {
      const raw = fs.readFileSync(TARGET_CODEX_HOOKS_JSON, "utf8");
      info.researchAtlasHooksConfigured = raw.includes("codex-atlas-hook.mjs");
    } catch {}
  }
  return info;
}

function mergeCodexHooksJson(existingObj, templateObj) {
  const out = existingObj && typeof existingObj === "object" && !Array.isArray(existingObj)
    ? JSON.parse(JSON.stringify(existingObj))
    : {};
  if (!out.hooks || typeof out.hooks !== "object" || Array.isArray(out.hooks)) {
    out.hooks = {};
  }
  let added = 0;
  for (const [eventName, groups] of Object.entries(templateObj.hooks || {})) {
    if (!Array.isArray(out.hooks[eventName])) out.hooks[eventName] = [];
    const alreadyPresent = JSON.stringify(out.hooks[eventName]).includes("codex-atlas-hook.mjs");
    if (!alreadyPresent) {
      out.hooks[eventName].push(...groups);
      added++;
    }
  }
  return { merged: out, addedEvents: added };
}

function main() {
  const args = new Set(process.argv.slice(2));
  const apply = args.has("--apply");
  const dryRun = !apply;
  const enableCodexHooks = args.has("--enable-codex-hooks");
  const asJson = args.has("--json");
  const selectedSkills = resolveOptionalSkillsSelection(LOCAL_SETTINGS, args);

  const report = {
    mode: dryRun ? "dry-run" : "apply",
    timestamp: new Date().toISOString(),
    selected_optional_skills: selectedSkills,
    actions: [],
    warnings: [],
    checks: {},
  };

  // Pre-flight verification of built assets
  const appHtmlPath = path.join(SRC_AGY, "server", "app.html");
  const serverNodeModules = path.join(SRC_AGY, "server", "node_modules");
  if (!fs.existsSync(appHtmlPath)) {
    throw new Error(`Missing built MCP App HTML at ${appHtmlPath}. Run 'node build-ui.mjs' first.`);
  }
  if (!fs.existsSync(path.join(serverNodeModules, "@modelcontextprotocol", "sdk"))) {
    throw new Error(`Missing MCP SDK in ${serverNodeModules}. Run 'npm install' in server/ first.`);
  }

  // Compose AGENTS.md (core + ONLY enabled optional 1-line rules) and verify <= 1.5 KB budget
  const agyAgentsBase = fs.readFileSync(path.join(SRC_AGY, "rules", "AGENTS.md"), "utf8");
  const codexAgentsBase = fs.readFileSync(path.join(SRC_CODEX, "AGENTS.md"), "utf8");
  const agyAgentsText = composeAgentsMd(agyAgentsBase, selectedSkills, { hasSentinels: false });
  const codexAgentsText = composeAgentsMd(codexAgentsBase, selectedSkills, { hasSentinels: true });
  report.checks.agy_agents_md = {
    lines: agyAgentsText.trimEnd().split(/\r?\n/).length,
    bytes: Buffer.byteLength(agyAgentsText, "utf8"),
  };
  report.checks.codex_agents_md = {
    lines: codexAgentsText.trimEnd().split(/\r?\n/).length,
    bytes: Buffer.byteLength(codexAgentsText, "utf8"),
  };
  if (report.checks.agy_agents_md.bytes >= 1536 || report.checks.codex_agents_md.bytes >= 1536) {
    throw new Error(
      `SAFETY ABORT: Composed AGENTS.md exceeds 1.5 KB budget (agy=${report.checks.agy_agents_md.bytes}B, codex=${report.checks.codex_agents_md.bytes}B).`
    );
  }
  report.checks.codex_hooks = detectCodexHookSupport();

  // 1. Install lean core Antigravity plugin -> ~/.gemini/config/plugins/research-atlas/
  const agyFiles = copyTreeFiltered(SRC_AGY, TARGET_AGY_PLUGIN, {
    excludeNames: new Set([
      "esbuild",
      "@esbuild",
      ".bin",
      "ui-src.js",
      "build-ui.mjs",
      "visual-cognitive-declutter",
      "atlas-paper-library",
      "atlas-compute-ops",
    ]),
    dryRun,
  });
  const installedAgyRulesPath = path.join(TARGET_AGY_PLUGIN, "rules", "AGENTS.md");
  assertSafeTarget(installedAgyRulesPath);
  if (!dryRun) {
    fs.mkdirSync(path.dirname(installedAgyRulesPath), { recursive: true });
    fs.writeFileSync(installedAgyRulesPath, agyAgentsText, "utf8");
  }
  report.actions.push({
    target: TARGET_AGY_PLUGIN,
    action: dryRun ? "would_sync_antigravity_plugin_core" : "synced_antigravity_plugin_core",
    fileCount: agyFiles.length,
  });

  // 2. Install lean core Codex skill -> ~/.codex/skills/research-atlas/
  assertSafeTarget(TARGET_CODEX_SKILL);
  const codexSkillSrc = path.join(SRC_CODEX, "skills", "research-atlas", "SKILL.md");
  const ctlSrc = path.join(SRC_AGY, "skills", "research-atlas", "scripts", "atlas-ctl.mjs");
  const paperDbSrc = path.join(SRC_AGY, "server", "paper-db.mjs");
  const codexHookSrc = path.join(SRC_CODEX, "hooks", "codex-atlas-hook.mjs");
  const codexHooksTemplateSrc = path.join(SRC_CODEX, "hooks.template.json");
  const codexHooksReadmeSrc = path.join(SRC_CODEX, "README-hooks.md");
  const codexCoreFiles = [
    "SKILL.md",
    "scripts/atlas-ctl.mjs",
    "scripts/codex-atlas-hook.mjs",
    "hooks.template.json",
    "README-hooks.md",
  ];
  const targetCodexPaperDb = path.join(TARGET_CODEX_SKILL, "scripts", "paper-db.mjs");
  if (selectedSkills.paper_library && fs.existsSync(paperDbSrc)) {
    codexCoreFiles.splice(2, 0, "scripts/paper-db.mjs");
  }

  if (!dryRun) {
    fs.mkdirSync(path.join(TARGET_CODEX_SKILL, "scripts"), { recursive: true });
    fs.copyFileSync(codexSkillSrc, path.join(TARGET_CODEX_SKILL, "SKILL.md"));
    fs.copyFileSync(ctlSrc, path.join(TARGET_CODEX_SKILL, "scripts", "atlas-ctl.mjs"));
    if (selectedSkills.paper_library && fs.existsSync(paperDbSrc)) {
      fs.copyFileSync(paperDbSrc, targetCodexPaperDb);
    } else if (fs.existsSync(targetCodexPaperDb)) {
      fs.unlinkSync(targetCodexPaperDb);
    }
    fs.copyFileSync(codexHookSrc, path.join(TARGET_CODEX_SKILL, "scripts", "codex-atlas-hook.mjs"));
    fs.copyFileSync(codexHooksTemplateSrc, path.join(TARGET_CODEX_SKILL, "hooks.template.json"));
    fs.copyFileSync(codexHooksReadmeSrc, path.join(TARGET_CODEX_SKILL, "README-hooks.md"));
  }
  report.actions.push({
    target: TARGET_CODEX_SKILL,
    action: dryRun ? "would_sync_codex_skill_core" : "synced_codex_skill_core",
    files: codexCoreFiles,
  });

  // 2b. Optional companion skills (opt-in ONLY; unchecked skills are skipped and stale copies removed!)
  for (const spec of OPTIONAL_SKILL_SPECS) {
    const srcSkillDir = path.join(SRC_OPTIONAL_SKILLS, spec.dirName);
    const dstAgyPluginSkill = path.join(TARGET_AGY_PLUGIN, "skills", spec.dirName);
    const dstCodexSkill = path.join(TARGET_CODEX_SKILLS, spec.dirName);
    const dstAgyGlobalSkill = spec.syncAgyGlobal ? path.join(TARGET_AGY_GLOBAL_SKILLS, spec.dirName) : null;

    if (selectedSkills[spec.key]) {
      if (!fs.existsSync(srcSkillDir)) {
        report.warnings.push(`Optional skill source missing: ${srcSkillDir}`);
        continue;
      }
      const agyOptFiles = copyTreeFiltered(srcSkillDir, dstAgyPluginSkill, {
        excludeNames: new Set(["__pycache__"]),
        dryRun,
      });
      report.actions.push({
        target: dstAgyPluginSkill,
        action: dryRun ? `would_install_optional_skill_${spec.key}` : `installed_optional_skill_${spec.key}`,
        files: agyOptFiles,
      });

      const codexOptFiles = copyTreeFiltered(srcSkillDir, dstCodexSkill, {
        excludeNames: new Set(["__pycache__"]),
        dryRun,
      });
      report.actions.push({
        target: dstCodexSkill,
        action: dryRun ? `would_install_codex_optional_skill_${spec.key}` : `installed_codex_optional_skill_${spec.key}`,
        files: codexOptFiles,
      });

      if (dstAgyGlobalSkill) {
        const globalOptFiles = copyTreeFiltered(srcSkillDir, dstAgyGlobalSkill, {
          excludeNames: new Set(["__pycache__"]),
          dryRun,
        });
        report.actions.push({
          target: dstAgyGlobalSkill,
          action: dryRun ? `would_install_agy_global_optional_skill_${spec.key}` : `installed_agy_global_optional_skill_${spec.key}`,
          files: globalOptFiles,
        });
      }
    } else {
      const removedAgy = removeDirIfPresent(dstAgyPluginSkill, { dryRun });
      const removedCodex = removeDirIfPresent(dstCodexSkill, { dryRun });
      const removedGlobal = dstAgyGlobalSkill ? removeDirIfPresent(dstAgyGlobalSkill, { dryRun }) : false;
      report.actions.push({
        target: spec.dirName,
        action:
          removedAgy || removedCodex || removedGlobal
            ? dryRun
              ? `would_remove_unchecked_optional_skill_${spec.key}`
              : `removed_unchecked_optional_skill_${spec.key}`
            : `optional_skill_skipped_${spec.key}`,
        optInFlag: spec.withFlag,
      });
    }
  }

  // 3. Install/merge Codex AGENTS.md -> ~/.codex/AGENTS.md (preserving existing content)
  assertSafeTarget(TARGET_CODEX_AGENTS_MD);
  const existingAgents = fs.existsSync(TARGET_CODEX_AGENTS_MD)
    ? fs.readFileSync(TARGET_CODEX_AGENTS_MD, "utf8")
    : "";
  const mergedAgents = mergeAgentsMd(existingAgents, codexAgentsText);
  if (!dryRun && mergedAgents.mode !== "unchanged") {
    fs.mkdirSync(path.dirname(TARGET_CODEX_AGENTS_MD), { recursive: true });
    fs.writeFileSync(TARGET_CODEX_AGENTS_MD, mergedAgents.content, "utf8");
  }
  report.actions.push({
    target: TARGET_CODEX_AGENTS_MD,
    action: dryRun ? `would_${mergedAgents.mode}_codex_agents_md` : `codex_agents_md_${mergedAgents.mode}`,
    existingBytes: Buffer.byteLength(existingAgents, "utf8"),
    newBytes: Buffer.byteLength(mergedAgents.content, "utf8"),
  });

  // 4. Append [mcp_servers.research_atlas] cleanly to ~/.codex/config.toml (idempotent + .bak + notify invariant)
  assertSafeTarget(TARGET_CODEX_CONFIG_TOML);
  if (!fs.existsSync(TARGET_CODEX_CONFIG_TOML)) {
    report.warnings.push(`Codex config.toml not found at ${TARGET_CODEX_CONFIG_TOML}; skipped MCP registration.`);
  } else {
    const beforeToml = fs.readFileSync(TARGET_CODEX_CONFIG_TOML, "utf8");
    const notifyBefore = extractNotifyLine(beforeToml);
    const hasSection = /^\s*\[mcp_servers\.research_atlas\]/m.test(beforeToml);
    const installedServerIndex = path.join(TARGET_AGY_PLUGIN, "server", "index.mjs");
    const backupPath = TARGET_CODEX_CONFIG_TOML + ".bak";

    if (hasSection) {
      report.actions.push({
        target: TARGET_CODEX_CONFIG_TOML,
        action: "codex_config_toml_already_configured",
        notifyPreserved: Boolean(notifyBefore),
      });
    } else {
      const block = buildCodexMcpBlock(installedServerIndex);
      const sep = beforeToml.endsWith("\n") ? "" : "\n";
      const afterToml = beforeToml + sep + block;
      const notifyAfter = extractNotifyLine(afterToml);
      if (notifyBefore !== notifyAfter) {
        throw new Error("SAFETY ABORT: Codex notify line check failed before writing config.toml!");
      }
      if (!dryRun) {
        fs.copyFileSync(TARGET_CODEX_CONFIG_TOML, backupPath);
        fs.writeFileSync(TARGET_CODEX_CONFIG_TOML, afterToml, "utf8");
        const verifyRead = fs.readFileSync(TARGET_CODEX_CONFIG_TOML, "utf8");
        if (extractNotifyLine(verifyRead) !== notifyBefore) {
          fs.copyFileSync(backupPath, TARGET_CODEX_CONFIG_TOML);
          throw new Error("SAFETY ABORT: Post-write notify verification failed; restored backup!");
        }
      }
      report.actions.push({
        target: TARGET_CODEX_CONFIG_TOML,
        action: dryRun ? "would_append_codex_mcp_server" : "appended_codex_mcp_server",
        backupPath,
        notifyPreserved: notifyBefore === notifyAfter,
        serverEntry: installedServerIndex,
      });
    }
  }

  // 5. Optional opt-in Codex lifecycle hooks -> ~/.codex/hooks.json (NEVER touches config.toml notify!)
  assertSafeTarget(TARGET_CODEX_HOOKS_JSON);
  if (enableCodexHooks) {
    const rawTemplate = fs.readFileSync(codexHooksTemplateSrc, "utf8");
    const resolvedSkillDir = TARGET_CODEX_SKILL.replace(/\\/g, "/");
    const templateObj = JSON.parse(rawTemplate.replace(/\$\{CODEX_SKILL_DIR\}/g, resolvedSkillDir));
    let existingHooks = null;
    if (fs.existsSync(TARGET_CODEX_HOOKS_JSON)) {
      existingHooks = JSON.parse(fs.readFileSync(TARGET_CODEX_HOOKS_JSON, "utf8"));
    }
    const { merged, addedEvents } = mergeCodexHooksJson(existingHooks, templateObj);
    if (addedEvents === 0) {
      report.actions.push({
        target: TARGET_CODEX_HOOKS_JSON,
        action: "codex_hooks_json_already_configured",
      });
    } else {
      const hooksBackup = TARGET_CODEX_HOOKS_JSON + ".bak";
      if (!dryRun) {
        if (fs.existsSync(TARGET_CODEX_HOOKS_JSON)) {
          fs.copyFileSync(TARGET_CODEX_HOOKS_JSON, hooksBackup);
        }
        fs.mkdirSync(path.dirname(TARGET_CODEX_HOOKS_JSON), { recursive: true });
        fs.writeFileSync(TARGET_CODEX_HOOKS_JSON, JSON.stringify(merged, null, 2) + "\n", "utf8");
      }
      report.actions.push({
        target: TARGET_CODEX_HOOKS_JSON,
        action: dryRun ? "would_merge_codex_hooks_json" : "merged_codex_hooks_json",
        addedEvents,
        backupPath: fs.existsSync(TARGET_CODEX_HOOKS_JSON) ? hooksBackup : null,
      });
    }
  } else {
    report.actions.push({
      target: TARGET_CODEX_HOOKS_JSON,
      action: "codex_hooks_opt_in_skipped",
      hooksSupported: report.checks.codex_hooks.hooksFeatureSupported,
      hint: "Pass --enable-codex-hooks to merge into ~/.codex/hooks.json (config.toml notify is never touched).",
    });
  }

  if (asJson) {
    process.stdout.write(JSON.stringify(report, null, 2) + "\n");
  } else {
    const enabledList = OPTIONAL_SKILL_SPECS.filter((s) => selectedSkills[s.key]).map((s) => s.dirName);
    console.log(`Research Atlas Installer [${report.mode}]`);
    console.log(`  Optional skills: ${enabledList.length ? enabledList.join(", ") : "none (lean core only)"}`);
    for (const act of report.actions) {
      console.log(`  - ${act.action}: ${act.target}`);
    }
    if (report.warnings.length) {
      for (const w of report.warnings) console.log(`  ! ${w}`);
    }
    console.log(
      `  Checks: agy AGENTS.md (${report.checks.agy_agents_md.lines} lines, ${report.checks.agy_agents_md.bytes}B), ` +
        `codex AGENTS.md (${report.checks.codex_agents_md.lines} lines, ${report.checks.codex_agents_md.bytes}B), ` +
        `codex CLI=${report.checks.codex_hooks.preferredVersion || "none"} hooks=${report.checks.codex_hooks.hooksFeatureStatus}`
    );
    if (dryRun) {
      console.log("  Dry-run complete (no files written). Re-run with --apply to install.");
    }
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
