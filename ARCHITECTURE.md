# Research Atlas — System Architecture (`v0.1.0-beta.1`)

**Repository:** `YoruJiQAQ/research-atlas` (MIT License)  
**Runtime Data Root (`<ATLAS_HOME>`):** `%LOCALAPPDATA%\ResearchAtlas\` (Windows) or `~/.research-atlas/` (macOS/Linux), overridable via `RESEARCH_ATLAS_HOME`  
**Local API Origin:** `http://127.0.0.1:8765`

This document describes the modular backend, frontend, local profile storage, onboarding flow, SQLite schema, REST API, CLI, and Antigravity/Codex plugin architecture of Research Atlas.

---

## 1. Hard Safety Invariants & Privacy Guardrails

1. **Strictly Read-Only Source Access**: Research Atlas NEVER creates, moves, renames, edits, or deletes any file inside user workspace directories, `~/.gemini/antigravity/`, `~/.gemini/antigravity-cli/`, `~/.codex/`, `~/.dsh/`, or `~/Zotero/`.
   - External SQLite databases (`conversation_summaries.db`, `state_5.sqlite`, `thread_history_1.sqlite`, and optional `zotero.sqlite`) are opened exclusively in read-only URI mode (`file:<posix_path>?mode=ro` in Python `sqlite3`, `{ readOnly: true }` in Node `node:sqlite`) with `PRAGMA busy_timeout = 5000`.
   - The installer never edits `~/.gemini/config/config.json` and backs up `~/.codex/config.toml` while verifying any existing `notify` line remains byte-for-byte unchanged.
2. **NTFS Reparse Point & Symlink Guard**: Directory crawlers call `config.is_reparse_point(path)` (`GetFileAttributesW & 0x0400` on Windows, `Path.is_symlink()` on POSIX) before descending into any directory so junctions and symlink loops (such as nested `node_modules`) are never traversed.
3. **Privacy & Credential Hard Exclusions**: Files matching `config.is_privacy_excluded(rel_path)` — including `.env`, `.env.*` (except safe templates like `.env.example`), `dsh-ssh.json`, `secrets.json`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa`, `id_ed25519`, `*recovery-codes*`, plus any user-defined `privacy_exclude_patterns` in `settings.json` — are never read for text extraction, thumbnails, embeddings, or external LLM prompts. Onboarding auto-discovery enforces the same exclusion list.
4. **No Secret Leakage**: Optional API keys (`DEEPSEEK_API_KEY`, `SILICONFLOW_API_KEY`) are read from environment variables or local `<ATLAS_HOME>/secrets.json`. REST APIs expose only booleans (`*_configured`) and masked previews (`sk-••••1234`).
5. **Lightweight Core by Default**: All 6 heavy/optional modules (`mineru`, `zotero`, `deepseek`, `compute_ops`, `fastembed`, `libreoffice`) default to `False` in `config.DEFAULT_OPTIONAL_MODULES` and are guarded via `config.is_optional_module_enabled(name)`.

---

## 2. Repository & Runtime Data Layout

### 2.1 Repository Structure

```text
research-atlas/
├── LICENSE                                      # MIT License
├── README.md                                    # Bilingual user guide & quick start
├── ARCHITECTURE.md                              # System architecture specification
├── .gitignore                                   # Excludes venvs, DBs, profiles, secrets, caches
├── backend/
│   ├── pyproject.toml                           # Python >= 3.10 package manifest
│   ├── research_atlas/
│   │   ├── __init__.py                          # Package version
│   │   ├── config.py                            # Dynamic paths, optional_modules, workspace_groups, privacy guards
│   │   ├── onboarding.py                        # Read-only AGY/Codex/DSH dir discovery, folder picker, prompt generator
│   │   ├── schema.py                            # SQLite WAL DDL, Dual-FTS5, optional vec0, migrations
│   │   ├── taxonomy.py                          # Externalized taxonomy_profile.json loader + generic project discovery
│   │   ├── fs_indexer.py                        # Read-only crawler, dedup, version lineage, hygiene findings
│   │   ├── agent_indexer.py                     # Antigravity + Codex read-only session & anchor indexers
│   │   ├── ranking.py                           # Dual-Track S_main + S_resurf (FSRS-4/UCB1) & closed-loop actions
│   │   ├── watcher.py                           # watchfiles live daemon + dirty.ndjson queue consumer
│   │   ├── reconcile.py                         # Full/incremental orchestrator + atlas-map.json + AGENTS-core.md
│   │   ├── extractors.py                        # MD/code/PDF/DOCX/XLSX/PPTX/OPJU extractors
│   │   ├── media_indexer.py                     # TIFF/HDF5/PPTX slide indexing, optional OCR, dHash caption inheritance
│   │   ├── thumb_engine.py                      # Safe thumbnail generation (optional LibreOffice rendering)
│   │   ├── search_engine.py                     # Stage-1 Dual-FTS5/RRF + optional FastEmbed + optional Stage-2 DeepSeek
│   │   ├── deliverable_evidence.py              # Confirmed deliverable & version evidence helpers
│   │   ├── guides_store.py                      # Archived usage guides & YAML frontmatter detector
│   │   ├── paper_library.py                     # Optional Zotero/MinerU cached fulltext, caption-first figures & vectors
│   │   ├── compute_broker.py                    # Optional atomic SQLite hardware lease broker + compute_profile.json
│   │   ├── apps_hub.py                          # Live sessions, local web-app registry & optional compute console
│   │   ├── webapp_previews.py                   # Preview metadata for local web apps
│   │   ├── human_summarizer.py                  # Concise plain-language summaries
│   │   ├── actions.py                           # Allowlisted OS/IDE/agent launcher + settings/API checks
│   │   ├── api.py                               # FastAPI REST server on 127.0.0.1:8765 + static frontend mount
│   │   ├── cli.py                               # Deterministic --json CLI
│   │   └── __main__.py                          # `python -m research_atlas` entrypoint
│   └── tests/                                   # Unit & sanitization test suites
├── frontend/
│   ├── package.json                             # React 19 + Vite 6 + Tailwind v4 + Motion + D3 + Graphology
│   └── src/
│       ├── types/atlas.ts                       # Authoritative REST API TypeScript types
│       ├── lib/api.ts                           # Typed fetch client
│       ├── App.tsx                              # Dashboard shell + domain/group switcher
│       └── components/
│           ├── OnboardingWizard.tsx             # 4-step workspace discovery, grouping, optional modules & prompt copy
│           ├── CommandSearch.tsx                # Local & optional DeepSeek search bar
│           ├── ConstellationGraph.tsx           # Canvas 2D project relationship graph
│           ├── OverviewDeck.tsx                 # Active projects & dormant resurface radar
│           ├── ProjectDrawer.tsx                # Project deliverables, lineage & sessions
│           ├── FolderExplorer.tsx               # Directory tree & disk footprint treemap
│           ├── MediaGallery.tsx                 # Figures, micrographs & slide inspector
│           ├── SessionLocator.tsx               # Cross-agent conversation anchor locator
│           ├── AppsHub.tsx                      # Local web apps, live sessions & optional compute console
│           ├── HygienePanel.tsx                 # Clutter, duplicate, conflict & security alerts
│           └── SettingsModal.tsx                # Workspaces, optional_modules, API keys & re-index controls
└── plugin/
    ├── install.mjs                              # Idempotent installer (--dry-run, --apply, --core-only, --with-papers/compute/declutter, --all-optional, --enable-codex-hooks)
    ├── test-plugin.mjs                          # Isolated temporary-fixture suite (tests both lean 15-tool core & full 22-tool opt-in modes)
    ├── antigravity/                             # Lean core: plugin.json, hooks.json, atlas-hook.mjs, AGENTS.md, skills/research-atlas, MCP server/app
    ├── codex/                                   # Lean core: AGENTS.md, skills/research-atlas/SKILL.md, optional hooks adapter & mcp-snippet.toml
    ├── optional-skills/                         # Opt-in companion skills (default OFF; never bundled into fresh installs)
    │   ├── atlas-paper-library/SKILL.md         # Zotero/MinerU IEEE catalog, fulltext & caption-first figure workflow
    │   ├── atlas-compute-ops/SKILL.md           # Atomic compute lease gate & zero-token watchdog workflow
    │   └── visual-cognitive-declutter/          # Plain-language UI & scientific figure declutter auditor
    └── windows/                                 # Zero-console-flash VBS/BAT launchers & Task Scheduler template
```

### 2.2 Local Runtime Storage (`<ATLAS_HOME>`, Strictly Gitignored)

```text
<ATLAS_HOME>/                                    # %LOCALAPPDATA%\ResearchAtlas\ or ~/.research-atlas/
├── atlas.db (+ -wal / -shm)                     # Authoritative SQLite WAL index
├── settings.json                                # default_corpus_root, workspace_groups, optional_modules, onboarding_completed
├── secrets.json                                 # Optional API keys (never committed)
├── taxonomy_profile.json                        # User/agent-authored project hierarchy, project_paths & baseline edges
├── compute_profile.json                         # Optional local/remote hardware pool specs for compute_ops
├── guides/                                      # Archived Markdown runbooks & SOPs
├── thumbs/                                      # Lazily rendered WebP/JPEG thumbnails
├── papers/                                      # Optional Zotero/MinerU fulltext, extracted figures & vectors.bin
├── hook-state/                                  # Per-conversation hook dedup JSON (<sha256(convId)[:16]>.json)
├── dirty.ndjson                                 # Silent Stop-hook incremental refresh queue
├── daemon.json                                  # Active server PID metadata
├── atlas-map.json                               # Exported lightweight workspace/project summary map
└── AGENTS-core.md                               # Generated summary pointer
```

---

## 3. Multi-Workspace Onboarding, Profiles & Optional Modules

### 3.1 Onboarding Flow (`onboarding.py`)

1. **Read-Only Auto-Discovery (`GET /api/onboarding/discover`)**:
   - **Antigravity (`agy`)**: Scans `~/.gemini/antigravity/scratch/*`, `~/.gemini/config/projects/*.json`, and distinct `workspace_uris` from `~/.gemini/antigravity/conversation_summaries.db` (read-only).
   - **Codex (`codex`)**: Reads distinct existing `project_roots` and recent `threads.cwd` from `~/.codex/state_5.sqlite` (read-only) plus `~/.codex/worktrees/*`.
   - **DSH (`dsh`)**: Checks `DSH_HOME`, `DSH_WORKSPACE`, `~/.dsh/profiles/`, and `~/.dsh/data/` (strictly skipping `dsh-ssh.json` and all credential files).
   - Deduplicates normalized paths, detects lightweight project markers (`git`, `python`, `node`, `rust`, `docs`, `research`, `web`), estimates file counts, marks `already_indexed`, and suggests `general` vs. `research`.
2. **Native Folder Picker (`POST /api/onboarding/browse-folder`)**: Opens a native OS folder selection dialog so users can add arbitrary directories anywhere on disk.
3. **Configuration (`POST /api/onboarding/configure`)**:
   - Registers selected directories in `workspaces` with `domain` (`general` or `research`) and `group_id`.
   - Persists `workspace_groups` (`mode: "unified" | "grouped"`, `active_group_id`, `groups: [{id, name, color, domain, paths}]`), `optional_modules`, and `onboarding_completed: true` in `<ATLAS_HOME>/settings.json`.
   - Generates tailored Chinese (`prompt_zh`) and English (`prompt_en`) **Agent Initialization Prompts** via `generate_agent_init_prompt()`.
4. **Agent Initialization Protocol**: When the user pastes the generated prompt into any AI agent, the agent inspects the chosen directories read-only, writes `<ATLAS_HOME>/taxonomy_profile.json`, triggers `POST /api/index/trigger` (or `atlas-ctl.mjs reconcile --export-map`), and verifies `GET /api/health`.

### 3.2 Externalized Profiles

- **`taxonomy_profile.json` (`taxonomy.py`)**: If present under `<ATLAS_HOME>`, `load_taxonomy_profile()` seeds user-defined logical projects, multi-folder `project_paths` (with `match_priority`), and baseline `knowledge_edges`. When absent (fresh open-source install), `seed_projects()` inserts `0` hardcoded projects and relies cleanly on dynamic multi-domain project discovery (`auto_discover_unrecognized_projects()`) for both software repositories and research folders while rejecting single-paper dumps, Zotero storage, MinerU outputs, and temp directories.
- **`compute_profile.json` (`compute_broker.py`)**: Standardizes four pool targets (`desktop_cpu`, `desktop_gpu`, `remote_cpu`, `hpc_cluster`). When `optional_modules.compute_ops` is `False`, the broker returns a lightweight `{enabled: false, resource_pools: {}, jobs: [], active_leases: [], broker_warnings: []}` state without scanning remote telemetry. When enabled, it auto-detects local CPU/hostname dynamically and overlays `<ATLAS_HOME>/compute_profile.json` if present.

### 3.3 Optional Heavy Modules & Companion Skills (`DEFAULT_OPTIONAL_MODULES`, `DEFAULT_OPTIONAL_SKILLS`)

| Key | Default | Guarded Components |
| :--- | :---: | :--- |
| `optional_modules.zotero` | `False` | `paper_library.py` Zotero snapshot & MCP `paper_*` tool registration |
| `optional_modules.mineru` | `False` | `paper_library.py` MinerU PDF parsing & MCP `paper_*` tool registration |
| `optional_modules.deepseek` | `False` | `search_engine.py` Stage-2 semantic expansion & synthesis |
| `optional_modules.compute_ops` | `False` | `compute_broker.py`, `apps_hub.py`, `ComputeConsoleTab.tsx` |
| `optional_modules.fastembed` | `False` | `media_indexer.py` / `search_engine.py` / `reconcile.py` local dense embeddings |
| `optional_modules.libreoffice` | `False` | `thumb_engine.py` / `extractors.py` Office document page rendering |
| `optional_skills.paper_library` | `False` | `plugin/optional-skills/atlas-paper-library/` (`--with-papers`) |
| `optional_skills.compute_ops` | `False` | `plugin/optional-skills/atlas-compute-ops/` (`--with-compute`) |
| `optional_skills.visual_declutter` | `False` | `plugin/optional-skills/visual-cognitive-declutter/` (`--with-declutter`) |

---

## 4. Authoritative SQLite WAL Schema (`<ATLAS_HOME>/atlas.db`)

Defined in [schema.py](./backend/research_atlas/schema.py). Connections use `WAL`, `busy_timeout=5000`, `mmap_size=268435456`, and `cache_size=-32000`.

### 4.1 Core Relational Tables

1. **`workspaces`**: `id`, `label`, `root_path UNIQUE`, `kind` (`corpus|agent_antigravity|agent_codex|reference_zotero|external_corpus`), `domain` (`general|research|coursework|infra`), `group_id`, `read_only`, `enabled`, `syncthing_detected`, `last_indexed_at`, `file_count`, `total_bytes`, `created_at`.
2. **`projects`**: `id`, `workspace_id`, `parent_id`, `name`, `short_label`, `summary`, `ownership`, `status`, `domain`, `group_id`, `verify_tier`, `is_pinned`, `deadline_at`, `open_loop_score`, `open_loops_json`, `tags_json`, `canonical_file_ids_json`, counts, velocity metrics, `last_activity_at`, timestamps.
3. **`project_paths`**: Maps multi-directory logical projects `(project_id, workspace_id, rel_path, path_role, match_priority)`.
4. **`files`**: File inventory, hashes, archetypes, modality, 4-dimension status (`origin`, `review_state`, `version_state`, `adoption_state`, `source_revision`), privacy exclusion flags, previews, and metadata JSON.
5. **`artifact_lineage`**: `supersedes`, `duplicate_of`, `derived_from`, and `conflict_copy` relationships.
6. **`media_assets`**: Microscopy/plot/figure metadata (TIFF/HDF5 instrument tags, dimensions, dHash, optional OCR, inherited slide captions, thumbnail path).
7. **`ppt_slides`**: Per-slide titles, body text, speaker notes, tables, and embedded image hashes.
8. **`conversations`** & **`conversation_anchors`**: Read-only Antigravity and Codex session metadata and reasoning-pivot anchors with explicit `source_coord_kind` (`step_index` | `rollout_ordinal` | `jsonl_line`), `display_index`, and `is_user_correction`.
9. **`research_claims`** & **`file_decisions`**: Active user decisions, corrections, and confirmed deliverable markers.
10. **`knowledge_edges`** & **`edge_evidence`**: Typed project/session/file edges (default constellation graph excludes Zotero concept nodes to keep project topology pure).
11. **`ranking_state`**: Dual-Track `s_main` and `s_resurf` (FSRS-4 retrievability + UCB1 exploration), snooze/archive state, and JSON explanations.
12. **`hygiene_findings`**: Read-only clutter, duplicate, sync-conflict, and privacy-exclusion alerts.
13. **`archive_guides`**: Reusable operational guides and session summary archives indexed into Dual-FTS5.
14. **`index_watermarks`** & **`search_docs`**: Incremental sync cursors and external-content backing table for FTS5 and optional vectors.
15. **Optional Module Tables**: `papers`, `paper_figures`, `paper_chunks`, `paper_chunks_fts` (for `zotero`/`mineru`); `compute_jobs`, `compute_leases` (for `compute_ops`).

### 4.2 Virtual Search Tables & Triggers

- **`docs_fts_uni`** (`fts5`, `unicode61 remove_diacritics 2`): Matches short technical acronyms (`API`, `CLI`, `SQL`, `TEM`) and `jieba`-segmented Chinese terms.
- **`docs_fts_tri`** (`fts5`, `trigram`): Matches unspaced CJK substrings and partial filenames (`len >= 3`).
- **`search_docs_ai` / `ad` / `au` triggers**: Keep both FTS5 indexes synchronized on every write.
- **`docs_vec`** (optional `sqlite-vec` `vec0`): Created lazily only when `optional_modules.fastembed` is enabled.

---

## 5. Ranking & Search Algorithms

### 5.1 Dual-Track Ranking (`ranking.py`)

- **Track 1 ($S_{\text{main}}$)**: Combines weighted recent activity $W_{\text{evt}, i} = 10 N_{\text{doc}} + 6 N_{\text{agent}} + 4 N_{\text{code}} + 0.05 N_{\text{sim}}$ with time decay $A_i = \ln(1 + W_{\text{evt}, i}) \cdot (t_{\text{age}, i} + 1.0)^{-1.2}$, deadline urgency $U_i$, cross-link centrality $B_i$, verification prior $w_{\text{verify}, i}$, and pin boost.
- **Track 2 ($S_{\text{resurf}}$, idle $t_{\text{age}, i} \ge 7\text{ d}$)**: Uses FSRS-style retrievability $R_i = (1 + t_{\text{age}, i} / (9 S_i))^{-1}$, forgetting deficit $\Delta R_i = 1 - R_i$, open-loop weight $L_i$, context similarity, and UCB1 exploration bonus. Closed-loop user actions (`snooze`, `resume`, `archive`, `pin`, `unpin`, `set_deadline`) update stability $S_i$ and state deterministically.

### 5.2 Two-Stage Search (`search_engine.py`)

- **Stage-1 Local Retrieval (~15–50 ms)**: Weighted RRF ($k=60$) fusing `docs_fts_uni`, `docs_fts_tri`, optional `docs_vec` (when `fastembed` enabled), and media caption hits, modulated by 1-hop graph boost and `verify_weight`.
- **Stage-2 Optional DeepSeek (`mode=deepseek`)**: Active only when `optional_modules.deepseek` is enabled, `offline_mode=False`, and an API key is configured. Sends only bounded non-excluded snippets (`<= 300` chars, max 15 hits) and falls back cleanly to Stage-1 results on any error or when disabled.

---

## 6. FastAPI REST API (`http://127.0.0.1:8765`)

All JSON payloads match [frontend/src/types/atlas.ts](./frontend/src/types/atlas.ts). FastAPI mounts built `frontend/dist/` at `/` with SPA fallback.

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/health` | Service status, DB counts, `optional_modules`, `onboarding_completed`, `workspace_groups` |
| `GET /api/onboarding/status` | Initialization state, workspace/project counts, optional modules, workspace groups |
| `GET /api/onboarding/discover` | Read-only auto-discovery of local Antigravity, Codex, and DSH project directories |
| `POST /api/onboarding/browse-folder` | Native OS folder picker returning `{ path }` |
| `POST /api/onboarding/configure` | Save selected workspaces, grouping mode, and `optional_modules`; returns `init_prompt` |
| `POST /api/onboarding/generate-prompt` | Live preview of bilingual (`prompt_zh`, `prompt_en`) Agent Initialization Prompts |
| `GET /api/overview` | Active radar, resurface orbit, recent canonical files, anchors, and counts (`domain`, `group_id`) |
| `GET /api/projects`, `GET /api/projects/{id}`, `POST /api/projects/{id}/action` | Project inventory, detail drawer, and `snooze`/`resume`/`archive`/`pin`/`unpin`/`set_deadline` |
| `GET /api/folders/tree`, `GET /api/folders/footprint` | Virtual directory tree and disk footprint treemap |
| `GET /api/graph` | Pure project relationship graph (`domain`, `group_id`, `include_sessions`, `include_concepts=false`) |
| `GET /api/search` | Stage-1 local and optional Stage-2 DeepSeek search across modalities, domains, and groups |
| `GET /api/media`, `GET /api/media/{id}/thumb`, `GET /api/slides/{file_id}` | Figures/micrographs metadata, lazy WebP/JPEG thumbnails, and slide text/notes |
| `GET /api/sessions`, `GET /api/sessions/{id}/timeline`, `GET /api/sessions/locate` | Antigravity & Codex sessions, indexed anchor windows, and pivot search |
| `GET /api/guides`, `POST /api/guides` | Query and archive reusable operational guides |
| `GET /api/compute/*`, `POST /api/compute/*` | Optional Compute Ops Broker (`compute_ops` module) |
| `GET /api/hygiene`, `GET/POST /api/workspaces`, `GET/PATCH/POST /api/settings` | Hygiene alerts, workspace registration, optional modules & settings |
| `POST /api/index/trigger`, `GET /api/index/status`, `POST /api/actions/open` | Reconcile triggers, status polling, and allowlisted OS/IDE/agent launchers (`shell=False`) |

---

## 7. CLI, MCP Server, MCP App & Agent Plugin Parity

- **Python CLI (`python -m research_atlas.cli`)**: Deterministic `--json` subcommands (`index`, `search`, `locate`, `project`, `media`, `timeline`, `detail`, `guides`, `papers`, `compute`, `onboarding`, `reconcile`, `serve`).
- **Zero-Dependency Node CLI (`atlas-ctl.mjs`)**: Directly opens `<ATLAS_HOME>/atlas.db` via Node v22 `node:sqlite` (`{ readOnly: true }`) for low-latency lookups and delegates write/maintenance actions to the local API or isolated Python venv.
- **Stdio MCP Server (`plugin/antigravity/server/index.mjs`)**: Reads `<ATLAS_HOME>/settings.json` (`RESEARCH_ATLAS_HOME` aware). By default registers **15 lean core tools** (9 model-facing tools: `atlas_context`, `atlas_search`, `atlas_timeline`, `atlas_detail`, `atlas_media_lookup`, `atlas_project_map`, `atlas_guides`, `atlas_save_guide`, `open_atlas` MCP App with `aux_pane` + `global` entrypoints + 6 app-only `visibility: ["app"]` UI tools). Registers the 7 optional `paper_*` literature tools (**22 total**) ONLY when `optional_modules.zotero`, `optional_modules.mineru`, or `optional_skills.paper_library` is enabled.
- **Modular Companion Skills & Installer (`plugin/install.mjs`)**:
  - Installs ONLY the lean core `research-atlas` skill and lean `AGENTS.md` by default; skips and cleans up unchecked optional skills from target plugin/Codex directories.
  - Reads `optional_skills` / `optional_modules` from `<ATLAS_HOME>/settings.json` and accepts explicit CLI flags (`--core-only`, `--with-papers`, `--with-compute`, `--with-declutter`, `--all-optional`), appending compact 1-line rules ONLY for enabled companion skills while keeping `AGENTS.md` strictly `<= 45` lines and `< 1.5 KB`.
- **Hooks & Codex Parity**:
  - Antigravity `hooks.json` registers only the silent `Stop` hook (`hooks/atlas-hook.mjs`), appending to `<ATLAS_HOME>/dirty.ndjson` and always returning `{}`. Memory lookup is strictly on-demand via MCP/CLI.
  - Optional Codex lifecycle hooks (`plugin/codex/hooks/codex-atlas-hook.mjs`) are opt-in via `node plugin/install.mjs --apply --enable-codex-hooks` and share `<ATLAS_HOME>/hook-state/` without modifying `~/.codex/config.toml`'s `notify` line.
  - Always-on pointer rules (`plugin/antigravity/rules/AGENTS.md`, `plugin/codex/AGENTS.md`) remain `<= 45` lines and `< 1.5 KB`.
