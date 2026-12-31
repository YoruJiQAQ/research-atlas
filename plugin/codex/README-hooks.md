# Research Atlas — Optional Codex Lifecycle Hooks

OpenAI Codex CLI (`>= 0.17x` with `hooks` feature enabled) supports native lifecycle hooks via `~/.codex/hooks.json` (`SessionStart`, `UserPromptSubmit`, `Stop`) **without modifying `~/.codex/config.toml` or any existing `notify` hook**.

## How It Works
- `scripts/codex-atlas-hook.mjs` adapts Codex hook payloads (`hook_event_name`, `session_id`, `cwd`, `prompt`, `transcript_path`) to Research Atlas's unified read-only hook engine (`atlas-hook.mjs`), returning Codex's `hookSpecificOutput.additionalContext` on workspace hits and `{}` everywhere else (strictly fail-open).
- All dedup state is stored strictly under `%LOCALAPPDATA%\ResearchAtlas\hook-state\` (Windows) or `~/.research-atlas/hook-state/` (macOS/Linux) — never inside user workspace directories.
- `Stop` appends silently to `<ATLAS_HOME>/dirty.ndjson` and emits `{}`.

## Check Support & Enable (Opt-In)
1. Inspect detected Codex CLI version and hook readiness (safe dry-run):
   ```bash
   node plugin/install.mjs --dry-run --json
   ```
2. Opt in to merge Research Atlas lifecycle hooks into `~/.codex/hooks.json` (creates `hooks.json.bak` first, preserves any existing hooks, and never edits `config.toml`'s `notify` line):
   ```bash
   node plugin/install.mjs --apply --enable-codex-hooks --json
   ```
3. To disable later, remove the Research Atlas entries from `~/.codex/hooks.json` (or restore `hooks.json.bak`). Codex MCP (`research_atlas`) and `atlas-ctl.mjs` continue working independently.
