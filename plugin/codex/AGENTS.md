<!-- research-atlas:start -->
# Research Atlas — Workspace Pointer

- **Read-Only Workspaces**: Never write index/cache/temp files in user workspaces. Atlas state lives under `%LOCALAPPDATA%\ResearchAtlas\` (Win) or `~/.research-atlas/` (`RESEARCH_ATLAS_HOME`).
- **On-Demand Lookup**: Memory is not auto-injected. Call `research_atlas` MCP (`atlas_context`, `atlas_search`, `atlas_guides`, `atlas_project_map`, `atlas_timeline`, `atlas_detail`, `atlas_media_lookup`) or `atlas-ctl.mjs` actively.
- **Agent Init**: For an Onboarding Initialization Prompt, inspect folders read-only, write `taxonomy_profile.json` under Atlas home, trigger reconcile, and verify `/api/health`.
- **Usage Guides**: Check `atlas_guides` for SOPs; archive guides via `atlas_save_guide` or `atlas_guide: true` frontmatter.
- **Citations**: Cite `conversation://<id>` (`step N`), `codex://threads/<id>` (`ord N`), `file:///`; pass `domain` (`all`/`general`/`research`).
<!-- research-atlas:end -->
