# Research Atlas (`v0.1.0-beta.1`)

> **Prerelease Notice (`v0.1.0-beta.1`)**: Research Atlas is currently in public beta under the [MIT License](./LICENSE). Core read-only indexing, multi-workspace onboarding, Dual-FTS5 search, and Antigravity/Codex MCP tools are functional; API schemas and UI layouts may still evolve before `v1.0.0`.

[English](#english) · [中文说明](#中文说明) · [Architecture](./ARCHITECTURE.md) · [License (MIT)](./LICENSE)

---

<a id="english"></a>

## What Is Research Atlas?

**Research Atlas** is a local-first, strictly read-only workspace organizer, file & media index, and cross-agent conversation lookup system designed for **both general software/engineering projects and scientific research workspaces**.

It builds an isolated SQLite WAL + Dual-FTS5 index outside your project folders so you and your coding/research agents (**Antigravity**, **OpenAI Codex**, **DSH**, or any local MCP-compatible client) can locate files, project timelines, deliverables, figures, and past conversation conclusions in milliseconds without modifying a single file in your working directories.

### Key Capabilities

- **General + Scientific Workspaces**: Index arbitrary local folders alongside auto-detected **Antigravity**, **Codex**, and **DSH** project roots. Manage everything in one **Unified** graph/search space or split them into custom **Workspace Groups** (for example, `General Engineering` and `Scientific Research`).
- **Strictly Read-Only on Source Directories**: Never creates, moves, renames, or modifies files inside user workspaces or agent databases. All state lives exclusively in a local application data directory (`%LOCALAPPDATA%\ResearchAtlas\` on Windows, `~/.research-atlas/` on macOS/Linux, or `$RESEARCH_ATLAS_HOME`).
- **Cross-Agent Session & Decision Lookup**: Indexes Antigravity and Codex transcripts read-only, extracts structured reasoning pivots and user corrections with exact coordinates (`step_index`, `rollout_ordinal`, `jsonl_line`), and connects sessions back to local project files.
- **Fast Local Search & Project Radar**: Dual-FTS5 (`unicode61` + `trigram` + `jieba` Chinese segmentation) delivers local retrieval in ~15–50 ms with zero cloud dependency, paired with active project ranking and dormant-project resurfacing.
- **On-Demand MCP Server & Modular Companion Skills**: Exposes **15 lean core MCP tools** by default (`atlas_context`, `atlas_search`, `atlas_project_map`, `atlas_timeline`, `atlas_detail`, `atlas_media_lookup`, `atlas_guides`, `atlas_save_guide`, `open_atlas`, plus 6 app-only UI tools) and installs only the core `research-atlas` skill. Heavy paper tools (`+7 paper_*` MCP tools) and companion skills (`atlas-paper-library`, `atlas-compute-ops`, `visual-cognitive-declutter`) stay strictly opt-in.

---

## Core Lightweight Architecture vs. Optional Heavy Modules & Companion Skills

Research Atlas installs as a **lightweight local core** (core `research-atlas` skill + 15 core MCP tools). All 6 heavy modules and all 3 companion skills (`plugin/optional-skills/`) are **OFF by default** for new users and can be opted into individually at any time from the Onboarding Wizard, Settings, or `plugin/install.mjs` flags.

| Module / Companion Skill | Default | Role | Opt-In Flag / Requirement |
| :--- | :---: | :--- | :--- |
| **Core Local Index, Web UI & `research-atlas` Skill** | **ON** | Read-only folder crawl, Dual-FTS5 (`unicode61` + `trigram`), project graph, session locator, usage guides, 15 core MCP tools | Python `>= 3.10`, Node.js `>= 22` |
| **Zotero Paper Library (`zotero`)** | **OFF** | Read-only IEEE catalog, abstract screening, and Zotero collection sync (+7 `paper_*` MCP tools when enabled) | Local Zotero installation |
| **MinerU PDF Parser (`mineru`)** | **OFF** | Deep PDF-to-Markdown fulltext, equation, and figure extraction | Local MinerU installation or API |
| **DeepSeek Semantic Search (`deepseek`)** | **OFF** | Stage-2 query expansion, reranking, and bounded-snippet synthesis | DeepSeek API key (`secrets.json` or env) |
| **Compute Ops Broker (`compute_ops`)** | **OFF** | Atomic SQLite lease scheduling across local/remote CPUs, GPUs, and clusters (`compute_profile.json`) | Optional local/remote hardware profile |
| **LibreOffice Previews (`libreoffice`)** | **OFF** | Page-by-page image rendering for `.docx`, `.pptx`, and `.xlsx` files | Local LibreOffice (`soffice`) |
| **Local Vector Search (`fastembed`)** | **OFF** | Offline dense semantic embeddings (`sqlite-vec` + `fastembed`) | Downloads local ONNX embedding model on first enable |
| **Companion Skill: `atlas-paper-library`** | **OFF** | Literature verification workflow for Zotero/MinerU (`plugin/optional-skills/atlas-paper-library/`) | `node plugin/install.mjs --apply --with-papers` |
| **Companion Skill: `atlas-compute-ops`** | **OFF** | Hardware lease gate & zero-token watchdog workflow (`plugin/optional-skills/atlas-compute-ops/`) | `node plugin/install.mjs --apply --with-compute` |
| **Companion Skill: `visual-cognitive-declutter`** | **OFF** | Plain-language UI and scientific-plot declutter auditor (`plugin/optional-skills/visual-cognitive-declutter/`) | `node plugin/install.mjs --apply --with-declutter` |

---

## Installation

### Prerequisites

- **Python** `>= 3.10` (recommended: [`uv`](https://docs.astral.sh/uv/) for fast isolated virtual environments)
- **Node.js** `>= 22.5` (uses built-in `node:sqlite` for zero-dependency hooks, CLI, and MCP server)
- **Git**

### 1. Clone the Repository

```bash
git clone https://github.com/YoruJiQAQ/research-atlas.git
cd research-atlas
```

### 2. Install Backend (`backend/`)

Using `uv` (recommended):

```bash
cd backend
uv venv .venv --python 3.10
uv pip install --python .venv/Scripts/python.exe -e .        # Windows
# uv pip install --python .venv/bin/python -e .              # macOS / Linux
cd ..
```

*(Standard `python -m venv .venv` + `pip install -e .` also works.)*

### 3. Build Frontend (`frontend/`)

```bash
cd frontend
npm install
npm run build
cd ..
```

### 4. Install Agent Plugin (Antigravity & Codex)

First install the MCP server dependencies and verify with a safe `--dry-run`:

```bash
cd plugin/antigravity/server
npm install
cd ../../..

# Lean core install (default: ONLY core research-atlas skill, zero optional skills)
node plugin/install.mjs --dry-run
node plugin/install.mjs --apply

# Optional: opt in to specific companion skills (or pass --all-optional)
# node plugin/install.mjs --apply --with-papers --with-compute --with-declutter
# node plugin/install.mjs --apply --core-only   # remove unchecked optional skills
```

What `plugin/install.mjs --apply` does:
- Copies the lean core Antigravity plugin (MCP server, MCP App, core `AGENTS.md`, core `research-atlas` skill, silent `Stop` hook) into `~/.gemini/config/plugins/research-atlas/`.
- Syncs the core Codex skill (`SKILL.md`, `atlas-ctl.mjs`) into `~/.codex/skills/research-atlas/`.
- Installs ONLY the optional companion skills enabled in `<ATLAS_HOME>/settings.json` (`optional_skills`) or passed via explicit flags (`--with-papers`, `--with-compute`, `--with-declutter`, `--all-optional`), appends ONLY their corresponding 1-line pointer rules to `AGENTS.md` (keeping it strictly `< 1.5 KB`), and skips or cleans up unchecked optional skills.
- Merges the pointer block into `~/.codex/AGENTS.md` using sentinel markers without touching existing instructions.
- Appends `[mcp_servers.research_atlas]` to `~/.codex/config.toml` after creating a `.bak` backup and verifying that any existing `notify` line remains byte-for-byte unchanged.
- Never modifies `~/.gemini/config/config.json` or any user workspace directory.
- Optional Codex lifecycle hooks (`~/.codex/hooks.json`) are opt-in via `--apply --enable-codex-hooks`.

---

## Quick Start & Onboarding Wizard Workflow

### 1. Start the Local Server

```bash
# Windows (PowerShell)
$env:PYTHONUTF8 = "1"
.\backend\.venv\Scripts\python.exe -m research_atlas.cli serve --host 127.0.0.1 --port 8765

# macOS / Linux
PYTHONUTF8=1 ./backend/.venv/bin/python -m research_atlas.cli serve --host 127.0.0.1 --port 8765
```

*(On Windows, you can also run `plugin\windows\start-atlas.bat` to launch the server hidden in the background and open the dashboard.)*

Open **`http://127.0.0.1:8765`** in your browser. On a fresh installation, the **Onboarding Wizard** opens automatically (and can be reopened anytime from the header or Settings).

### 2. Four-Step Onboarding Workflow

1. **Auto-Detect & Select Directories**: Research Atlas automatically discovers existing local project roots from **Antigravity** (`~/.gemini/antigravity/scratch/`, project configs, conversation workspaces), **Codex** (`~/.codex/state_5.sqlite` project roots/cwds), and **DSH** (`$DSH_HOME`, `~/.dsh/` — strictly skipping credential files such as `dsh-ssh.json`). Check the directories you want indexed, or add any custom local folder via the native folder picker or manual path input.
2. **Choose Organization Mode (`Unified` vs. `Grouped`)**:
   - **Unified (`unified`)**: Merge all selected workspaces into one shared graph and search index.
   - **Grouped (`grouped`)**: Create custom groups (e.g., `General Engineering`, `Scientific Research`, `Coursework`) and assign each directory to its group.
3. **Configure Optional Heavy Modules & Companion Skills**: Review the 6 optional modules (`Zotero`, `MinerU`, `DeepSeek`, `Compute Ops`, `LibreOffice`, `FastEmbed`) and 3 companion skills (`atlas-paper-library`, `atlas-compute-ops`, `visual-cognitive-declutter`). Leave them unchecked for a fast lightweight setup (15 core MCP tools + core `research-atlas` skill only), or opt in to only the ones you use.
4. **Copy & Paste the Agent Initialization Prompt**: Click save to persist your workspace selection into local settings and generate a tailored **Agent Initialization Prompt** (`中文` or `English`). Copy the prompt and paste it directly into your AI agent (**Antigravity**, **Codex**, **DSH**, or **Claude Code**). Your agent will:
   1. Inspect the selected directories read-only.
   2. Write your personal project/sub-project structure to `<ATLAS_HOME>/taxonomy_profile.json`.
   3. Trigger a full reconcile (`POST /api/index/trigger` or `atlas-ctl.mjs reconcile --export-map`).
   4. Verify `GET /api/health` and report the indexed summary.

---

## Local Privacy & Read-Only Guarantees

- **Zero Writes Inside User Directories**: Crawlers and extractors open source files and external SQLite databases strictly read-only (`?mode=ro` in Python, `{ readOnly: true }` in Node). NTFS directory junctions/symlinks are detected and skipped to avoid traversal loops.
- **Strict Local Runtime Directory**: All personal data stays strictly outside the repository under `%LOCALAPPDATA%\ResearchAtlas\` (Windows) or `~/.research-atlas/` (macOS/Linux; override via `RESEARCH_ATLAS_HOME`):
  - `atlas.db` — Local SQLite WAL index + Dual-FTS5 tables
  - `settings.json` — Workspace roots, `workspace_groups`, `optional_modules`, UI preferences
  - `secrets.json` — Optional API keys (never returned unmasked by APIs)
  - `taxonomy_profile.json` — Your private project hierarchy and path mapping rules
  - `compute_profile.json` — Optional local/remote hardware pool configuration
  - `guides/`, `thumbs/`, `papers/`, `hook-state/` — Local caches and archived runbooks
- **Privacy Exclusions**: Credential and key files (`.env`, `.env.*`, `dsh-ssh.json`, `secrets.json`, `*.pem`, `*.key`, `id_rsa`, `id_ed25519`, `*recovery-codes*`, plus optional user-defined `privacy_exclude_patterns` in `settings.json`) are excluded from text extraction, thumbnails, embeddings, and external LLM prompts.

---

## Verification & Testing

```bash
# Backend unit test suite
backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v

# Plugin, hook, CLI, and MCP server verification suite (isolated temporary DB)
node --no-warnings plugin/test-plugin.mjs
```

---

<a id="中文说明"></a>

## 中文说明

### 项目简介

**Research Atlas（`v0.1.0-beta.1`）** 是一款本地优先、严格只读的多工作区知识索引与跨 Agent 历史检索工具，**同时支持通用软件/工程项目与科研工作区**。

它在你的项目目录之外维护独立的本地 SQLite WAL + 双通道 FTS5 索引，让用户以及 **Antigravity**、**Codex**、**DSH** 等 AI Agent 能够在不向工作目录写入任何文件的前提下，毫秒级检索本地文档、代码、实验图表、幻灯片与历史对话结论。

### 核心轻量架构、可选扩展模块与可选配套 Skill

新用户默认以**轻量核心**启动（仅安装核心 `research-atlas` Skill 与 15 个核心 MCP 工具）。以下 6 个重型模块与 3 个配套 Skill（`plugin/optional-skills/`）**默认全部关闭**，可在初始化向导、设置或 `plugin/install.mjs` 参数中按需勾选：

| 模块 / 配套 Skill | 默认状态 | 功能说明 | 依赖条件 / 启用参数 |
| :--- | :---: | :--- | :--- |
| **本地只读核心索引、Web 面板与 `research-atlas` Skill** | **默认开启** | 只读目录索引、中英文双通道 FTS5 搜索、项目关系图、跨 Agent 会话定位、用法归档、15 个核心 MCP 工具 | Python `>= 3.10`，Node.js `>= 22` |
| **Zotero 文献库 (`zotero`)** | **默认关闭** | 只读接入本地 Zotero，启用后自动注册 7 个 `paper_*` MCP 工具 | 本地安装 Zotero |
| **MinerU PDF 解析 (`mineru`)** | **默认关闭** | 深度提取学术 PDF 全文、公式与图表 | 本地安装 MinerU 或服务 |
| **DeepSeek 语义搜索 (`deepseek`)** | **默认关闭** | 二阶段语义扩写、重排与摘要综合 | 配置 DeepSeek API Key |
| **算力监控与调度 (`compute_ops`)** | **默认关闭** | 基于 SQLite 原子租约协调本地/多机 CPU、GPU 与集群任务（通过本地 `compute_profile.json` 配置） | 可选本地/远程硬件配置 |
| **LibreOffice 文档预览 (`libreoffice`)** | **默认关闭** | 将 Word/PPT/Excel 渲染为逐页预览图 | 本地安装 LibreOffice |
| **本地向量检索 (`fastembed`)** | **默认关闭** | 离线语义向量检索（`sqlite-vec` + `fastembed`） | 首次开启时下载本地嵌入模型 |
| **配套 Skill：`atlas-paper-library`** | **默认关闭** | Zotero/MinerU 文献目录、摘要、全文与原图核验流程 | `node plugin/install.mjs --apply --with-papers` |
| **配套 Skill：`atlas-compute-ops`** | **默认关闭** | 算力租约申请与零 Token 监听流程 | `node plugin/install.mjs --apply --with-compute` |
| **配套 Skill：`visual-cognitive-declutter`** | **默认关闭** | 界面文案与科研绘图减负审计工具 | `node plugin/install.mjs --apply --with-declutter` |

### 快速开始与初始化向导

1. **安装后端与前端**：
   ```bash
   git clone https://github.com/YoruJiQAQ/research-atlas.git
   cd research-atlas

   # 后端独立虚拟环境
   cd backend
   uv venv .venv --python 3.10
   uv pip install --python .venv/Scripts/python.exe -e .   # Windows
   cd ..

   # 构建前端静态资源
   cd frontend && npm install && npm run build && cd ..

   # 安装 MCP 依赖并同步精简核心插件（默认不塞入可选 Skill；可按需附加 --with-papers / --with-compute / --with-declutter）
   cd plugin/antigravity/server && npm install && cd ../../..
   node plugin/install.mjs --dry-run
   node plugin/install.mjs --apply
   ```
2. **启动本地服务**：
   ```powershell
   $env:PYTHONUTF8 = "1"
   .\backend\.venv\Scripts\python.exe -m research_atlas.cli serve --host 127.0.0.1 --port 8765
   ```
   打开浏览器访问 `http://127.0.0.1:8765`。
3. **四步完成初始化向导**：
   - **步骤 1（自动识别与选择目录）**：自动只读发现本机 Codex、DSH、Antigravity 默认项目目录（绝不读取 `dsh-ssh.json` 或 `.env` 等凭据文件），也可点击「选择本地文件夹」或手动添加任意通用项目目录。
   - **步骤 2（统一管理 / 分组管理）**：选择将所有目录合并在同一空间统一管理（`unified`），或按自定义分组管理（`grouped`，如「通用开发」「科研课题」）。
   - **步骤 3（按需勾选可选模块与配套 Skill）**：按需勾选上述 6 个可选模块与 3 个配套 Skill（新安装默认全关，不会注入无关规则或多余 MCP 工具）。
   - **步骤 4（复制 Agent 初始化提示词）**：保存配置后一键复制生成的提示词（支持中/英文切换），直接粘贴给你的 AI Agent（Antigravity / Codex / DSH / Claude Code）。Agent 将自动只读分析选定目录、将你的个人项目结构写入 `%LOCALAPPDATA%\ResearchAtlas\taxonomy_profile.json`、触发索引更新并校验 `/api/health`。

### 隐私与只读保证

- **绝不向用户项目目录写入任何文件**：索引、缓存、缩略图、个人项目分类（`taxonomy_profile.json`）、算力配置（`compute_profile.json`）、设置（`settings.json`）与密钥（`secrets.json`）全部保存在本机 `%LOCALAPPDATA%\ResearchAtlas\`（Windows）或 `~/.research-atlas/`（macOS/Linux），并已列入 `.gitignore`。
- **凭据硬排除**：自动跳过 `.env`、`dsh-ssh.json`、`secrets.json`、私钥与恢复码文件，绝不提取正文或发送到外部模型。

---

## License

Released under the [MIT License](./LICENSE). Copyright (c) 2026 YoruJiQAQ.
