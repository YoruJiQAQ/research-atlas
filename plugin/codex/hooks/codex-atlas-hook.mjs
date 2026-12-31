#!/usr/bin/env node
/**
 * Research Atlas — Optional OpenAI Codex Lifecycle Hook Adapter.
 *
 * Bridges Codex lifecycle hook events (`SessionStart`, `UserPromptSubmit`, `Stop`)
 * to Research Atlas's unified read-only hook engine (`atlas-hook.mjs`), sharing
 * `%LOCALAPPDATA%\ResearchAtlas\hook-state\` and `dirty.ndjson`.
 *
 * Hard Safety Invariants:
 * - Zero external dependencies, strict fail-open (always emits valid JSON and exits 0).
 * - Never writes inside user workspace directories or modifies ~/.codex/config.toml (`notify` untouched).
 * - Translates Research Atlas packets to Codex `hookSpecificOutput.additionalContext`
 *   on `SessionStart` / `UserPromptSubmit`, and stays 100% silent (`{}`) on `Stop`.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const MAX_STDIN_BYTES = 512 * 1024;
const STDIN_TIMEOUT_MS = 450;

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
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
      if (total > MAX_STDIN_BYTES) return finish(null);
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

function resolveAtlasHookPath() {
  const candidates = [
    process.env.RESEARCH_ATLAS_HOOK_SCRIPT,
    path.join(os.homedir(), ".gemini", "config", "plugins", "research-atlas", "hooks", "atlas-hook.mjs"),
    path.resolve(__dirname, "..", "..", "antigravity", "hooks", "atlas-hook.mjs"),
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return null;
}

async function main() {
  const input = await readStdinJson();
  if (!input) return emit({});

  const hookEvent =
    typeof input.hook_event_name === "string"
      ? input.hook_event_name
      : typeof input.hookEventName === "string"
        ? input.hookEventName
        : "";
  const sessionId = String(input.session_id || input.thread_id || input.conversationId || "default").trim();
  const cwd = typeof input.cwd === "string" ? input.cwd : "";
  const transcriptPath = typeof input.transcript_path === "string" ? input.transcript_path : "";
  const prompt = typeof input.prompt === "string" ? input.prompt : typeof input.user_prompt === "string" ? input.user_prompt : "";

  let mapped = null;
  if (hookEvent === "SessionStart") {
    mapped = {
      hookEventName: "SessionStart",
      conversationId: `codex:${sessionId}`,
      cwd,
      workspacePaths: cwd ? [cwd] : [],
    };
  } else if (hookEvent === "UserPromptSubmit") {
    mapped = {
      hookEventName: "PreInvocation",
      invocationNum: 0,
      conversationId: `codex:${sessionId}`,
      cwd,
      workspacePaths: cwd ? [cwd] : [],
      lastUserInput: prompt,
    };
  } else if (hookEvent === "Stop") {
    mapped = {
      hookEventName: "Stop",
      conversationId: `codex:${sessionId}`,
      cwd,
      transcriptPath,
      terminationReason: "NO_TOOL_CALL",
      continuationActive: false,
    };
  } else {
    return emit({});
  }

  const atlasHookPath = resolveAtlasHookPath();
  if (!atlasHookPath) return emit({});

  const res = spawnSync(process.execPath, ["--no-warnings", atlasHookPath], {
    input: JSON.stringify(mapped),
    encoding: "utf8",
    env: process.env,
    windowsHide: true,
    timeout: 4500,
  });

  if (res.status !== 0 || hookEvent === "Stop") {
    return emit({});
  }

  try {
    const out = JSON.parse((res.stdout || "").trim() || "{}");
    const msg = out?.injectSteps?.[0]?.systemMessage?.systemMessage;
    if (typeof msg === "string" && msg.trim()) {
      return emit({
        hookSpecificOutput: {
          hookEventName: hookEvent,
          additionalContext: msg,
        },
      });
    }
  } catch {}
  return emit({});
}

main().catch(() => {
  try {
    emit({});
  } catch {}
});
