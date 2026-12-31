---
name: visual-cognitive-declutter
description: >-
  Eliminates coined engineering/AI jargon, on-screen design-rationale prose,
  multi-badge visual clutter, and detached chart-legend congestion across BOTH
  interactive software UIs (React/Vue/HTML/Desktop) and scientific figures or
  academic slides (Matplotlib/Python/SVG/PPTX). Activate whenever writing,
  reviewing, refactoring, or auditing UI labels, tooltips, empty states, cards,
  dashboards, scientific plot axes, curve labels, legends, figure titles, or
  presentation slides to reduce cognitive load and enforce plain human language.
---

# Visual & Cognitive Declutter (UI + Scientific Figures)

## Overview

`visual-cognitive-declutter` enforces plain human terminology and empirically grounded visual-attention budgets across two surfaces:

1. **Interactive Software UIs** (web apps, desktop panels, IDE plugins, dashboards): replaces coined engineering/AI jargon with everyday words, strips on-screen architecture self-commentary, collapses secondary action text into hover-labeled vector icons, and caps per-card visual tokens within human pre-attentive and working-memory limits.
2. **Scientific Figures & Academic Slides** (Python/Matplotlib scripts, SVG vector artwork, multi-panel manuscripts, PPTX slides): purges raw `snake_case` variable names and pipeline revision tags from figure text, enforces physical quantity + unit notation, replaces overcrowded detached legend boxes with direct inline trace labels, and prevents 3D foreshortening distortion on quantitative data and calibrated micrographs.

For full empirical derivations, equations, and DOI-verified literature boundaries, read [references/jargon-and-cognitive-laws.md](./references/jargon-and-cognitive-laws.md).

## Dependencies

- **`mse-plot`** (optional, when creating or updating Materials Science XRD/GIXRD, TEM/HRTEM + FFT/SAED, or STEM/EDS figures): `mse-plot` owns physical canvas dimensions, `300 dpi` PNG + editable PPTX delivery, `0.60 pt` text outlines, `.mse-plot/project.json` palette persistence, and crystallographic annotations (`Z.A. [uvw]`, measured `d` with `(hkl)`). Use `visual-cognitive-declutter` alongside `mse-plot` to audit axis/legend/panel wording, direct trace labeling, and visual channel count without overriding `mse-plot` physical geometry or journal rules.

## Quick Start

Always invoke the bundled stdlib Python 3 auditor via `uv run` with explicit `--limit` and `--output` arguments (never dump large reports to stdout):

```powershell
# 1. Audit a frontend UI directory for coined jargon, design-rationale prose, and badge clutter
uv run scripts/declutter_audit.py scan-ui --path ./frontend/src --limit 50 --output "$env:TEMP\ui_declutter.json"

# 2. Audit scientific plotting scripts and SVG figures for variable-name leaks, missing units, and legend overload
uv run scripts/declutter_audit.py scan-plot --path ./figures --limit 50 --output "$env:TEMP\plot_declutter.json"

# 3. Check candidate UI labels or figure axis/title strings before committing them
uv run scripts/declutter_audit.py suggest --domain ui --text "关键决策锚点|语料概况|严格只读映射 · FSRS-4 + UCB1" --limit 20 --output "$env:TEMP\suggest_ui.json"
```

## Core Cognitive & Linguistic Principles

### Principle 1: Ban Coined Engineering & AI Jargon ("说人话，消灭自造抽象黑话")

Never expose internal database table names, IR/ML jargon, or coined abstract nouns in UI copy or figure labels. Preserve genuine disciplinary scientific terms (e.g., `HAADF-STEM`, `Arrhenius`, `Z.A. [011]`), while translating system/pipeline concepts into immediate everyday words.

| Surface | Coined Jargon / Raw Token (Forbidden) | Plain Human / Publication Standard (Required) |
| :--- | :--- | :--- |
| **Software UI** | `关键决策锚点` / `会话锚点` / `推理锚点` | `对话结论` / `关键对话` / `我的纠正` |
| **Software UI** | `语料概况` / `多模态语料库` / `知识图谱模态` | `文件统计` / `项目文件` / `文件类型` |
| **Software UI** | `跨课题关联唤醒` / `沉睡拾遗` / `记忆探针` | `可复用的旧项目` / `相关旧项目` |
| **Software UI** | `有机显微视场` / `按视场叠层` / `按信号通道` | `电镜与实验图` / `同一位置多张图` / `按拍摄信号` |
| **Software UI** | `结构定位` / `星际寻路` / `版本谱系与冗余` | `在项目中的位置` / `查看关联线索` / `旧版本与重复` |
| **Software UI** | `精确原文` vs. `仅索引锚点` | `对话原文` vs. `仅摘要记录` |
| **Scientific Plot** | `measured_time_s` / `temp_c_avg` | `Time, t (s)` / `Temperature, T (°C)` or `时间 t (s)` |
| **Scientific Plot** | `stage2_fit_redraw_wide` / `fit_v3_fixed` | `Cooling curve fit` / `冷却拟合曲线` |
| **Scientific Plot** | `norm_feature_probe_v3` / `int_arb` | `Normalized intensity (a.u.)` / `归一化强度 (a.u.)` |
| **Scientific Plot** | `sample_a_500c_run1_dc` | `500 °C Sample A (Run 1)` |

### Principle 2: Ban On-Screen Design Rationale & Self-Bragging ("不在界面或图面上写设计原理/算法自夸")

Never print *how* or *why* you engineered the UI, database, or plotting script onto the visible canvas:

- **Forbidden on UIs**: `严格只读映射`, `零写入竞争`, `Dual-FTS5 毫秒级召回`, `FSRS-4 + UCB1 调度`, `基于 AST 静态解析`, `Powered by hybrid vector search`, or multi-sentence empty-state lectures explaining system architecture.
- **Forbidden on Scientific Figures & Slides**: `"Processed by custom Python Savitzky-Golay pipeline"`, `"Redrawn v2 (corrected digitization)"`, `"This figure clearly demonstrates enhanced diffusivity"`, or paragraph captions pasted inside the Matplotlib canvas.
- **Required Replacement**: State **only** direct operational status or physical specimen/condition facts:
  - UI status: `未运行` (`Down`), `暂无匹配文件` (`Empty`), `共 68 份定稿`.
  - Dataset / figure subtitle: `Sample A · 500 °C · 10 min` (specimen + method + key physical parameters; never dump raw row/column counts or `col=[min, max]` debug ranges onto summary cards).

### Principle 3: Pre-Attentive Single-Channel Budget & Spatial Locational Indexing

Apply empirically verified human visual-perception bounds (all primary citations verified by DOI in [references/jargon-and-cognitive-laws.md](./references/jargon-and-cognitive-laws.md)):

1. **Single-Channel Pre-Attentive Pop-Out & Feature Congestion Control**
   - Grounded in **FIT** (Feature-Integration Theory，特征整合理论; Treisman & Gelade, 1980, [https://doi.org/10.1016/0010-0285(80)90005-5](https://doi.org/10.1016/0010-0285(80)90005-5)), **GS6** (Guided Search 6.0，引导搜索模型 6.0 版; Wolfe, 2021, [https://doi.org/10.3758/s13423-020-01859-9](https://doi.org/10.3758/s13423-020-01859-9)), and **FC** (Feature Congestion，特征拥挤度; Rosenholtz et al., 2007, [https://doi.org/10.1167/7.2.17](https://doi.org/10.1167/7.2.17)).
   - **UI Rule**: Display **at most 1** persistent colored status badge per card. Render secondary row/card controls (`复制路径`, `在文件夹中打开`, `在资源管理器打开`, `放大检视`) as **pure vector icons** revealing text tooltips only on hover/focus. Consolidate all keyboard/mouse shortcut hints (`Ctrl+K`, `Alt+Click`, wheel zoom) behind **one** quiet `?` help icon.
2. **Locational Indexing & Visual Working Memory Limit ($K \approx 4$)**
   - Grounded in **Locational Indexing** (平面位置索引; Larkin & Simon, 1987, [https://doi.org/10.1111/j.1551-6708.1987.tb00863.x](https://doi.org/10.1111/j.1551-6708.1987.tb00863.x)) and **VWM** (Visual Working Memory，视觉工作记忆容量上限 $K \approx 3\text{–}4$ 个绑定客体; Cowan, 2001, [https://doi.org/10.1017/s0140525x01003922](https://doi.org/10.1017/s0140525x01003922); Luck & Vogel, 1997, [https://doi.org/10.1038/36846](https://doi.org/10.1038/36846)).
   - **Scientific Figure Rule**: Detached multi-entry legend boxes force repeated eye-movement symbol matching across the canvas that overflows $K \approx 4$ VWM slots. Keep **at most 4** distinct hue series per panel (use small multiples/facets beyond 4), label curves/peaks/regimes **directly inline** adjacent to each trace whenever geometry permits, and strip decorative top/right box grids or redundant `suptitle` headers.
3. **Graphical Perception Accuracy & Zero 3D Foreshortening**
   - Grounded in Cleveland & McGill (1984, [https://doi.org/10.1080/01621459.1984.10478080](https://doi.org/10.1080/01621459.1984.10478080)) and Ghoniem et al. (2005, [https://doi.org/10.1057/palgrave.ivs.9500092](https://doi.org/10.1057/palgrave.ivs.9500092)).
   - **Orthogonality & Scale Rule**: Never apply 3D perspective tilt (`Axes3D` on 2D functions, CSS `rotateX`/`rotateY`) to quantitative plots or calibrated micrographs with scale bars—inspection surfaces must remain at `0°` orthogonal projection. On node-link graphs, cap simultaneously visible active nodes at $|V_{\text{visible}}| \le 20\text{–}28$ and hide resting edge-label pills until hover/focus.

## Utility Scripts

`scripts/declutter_audit.py` is a zero-dependency Python 3 stdlib CLI. Every subcommand requires `--limit` and `--output` and writes structured JSON to `--output`.

### 1. `scan-ui`: Audit Frontend / Desktop UI Source Files

Scans `.tsx`, `.jsx`, `.ts`, `.js`, `.vue`, `.svelte`, `.html`, and UI `.py` files for coined jargon, on-screen design-rationale prose, inline shortcut banners / verbose button text, and multi-badge card congestion:

```powershell
uv run scripts/declutter_audit.py scan-ui --path ./frontend/src --limit 100 --output "$env:TEMP\ui_audit.json"
```

### 2. `scan-plot`: Audit Python Plotting Scripts & SVG Figures

Uses **AST** (Abstract Syntax Tree，抽象语法树) inspection on `.py` plotting scripts (`matplotlib`, `seaborn`, `plotly`) and XML text extraction on `.svg` figures to flag `snake_case` / variable-name labels, missing physical axis units, editorial/revision titles, `> 4`-entry legend overload without direct annotations, and 3D projection on 2D data:

```powershell
uv run scripts/declutter_audit.py scan-plot --path ./scripts/plots --limit 100 --output "$env:TEMP\plot_audit.json"
```

### 3. `suggest`: Check & Rewrite Candidate Strings

Validates `|`- or newline-delimited candidate labels for `--domain ui` or `--domain plot` before inserting them into code:

```powershell
uv run scripts/declutter_audit.py suggest --domain plot --text "ep_temp_c|stage2_redraw_final|This plot clearly demonstrates Arrhenius fit" --limit 20 --output "$env:TEMP\plot_suggest.json"
```

## Workflow

1. **Run Baseline Audit**: Execute `uv run scripts/declutter_audit.py scan-ui` (for software interfaces) or `scan-plot` (for Python plotting code and `.svg` outputs) with `--limit` and `--output` pointing to a scratch JSON file.
2. **Inspect Grouped Findings**: Read the JSON `summary` and `findings` array. Separate true user-facing violations from domain-valid technical identifiers.
3. **Apply Plain-Language & Visual-Budget Fixes**:
   - **For UIs**: Replace coined nouns using Principle 1, delete architecture self-explanations, convert secondary text buttons to vector-icon + hover-tooltip controls, move inline shortcut banners into one `?` popover, and cap persistent card badges at `<= 1`.
   - **For Scientific Figures**: Format axis labels as `Quantity, symbol (unit)` (e.g., `Interdiffusion coefficient, D̃ (m² s⁻¹)` or `Temperature, T (°C)`), delete `v2_fixed`/`redraw`/narrative `suptitle` text, replace `> 3`-item detached legends with direct `ax.annotate` / `ax.text` curve labels (or facets when series `> 4`), and if Materials Science XRD/TEM/STEM layouts are involved, render final PNG + editable PPTX through `mse-plot`.
4. **Re-Run Auditor to Zero Findings**: Re-execute `declutter_audit.py` and confirm `total_findings == 0` (or verify every remaining notice is an intentional disciplinary term) plus clean build/plot rendering.

## Common Mistakes

- **Over-purging real scientific terminology**: Never "simplify" standard disciplinary terms (`HAADF-STEM`, `Kirkendall`, `Boltzmann-Matano`, `Z.A. [110]`, `cps`) into vague lay words. Only eliminate *coined software/AI meta-jargon* and *raw code variable names*.
- **Replacing text clutter with ambiguous mystery icons**: Converting secondary actions (`Copy path`, `Open in folder`, `Open in Explorer`) to vector-only icons **requires** distinct icon geometry plus an immediate hover/focus plain-language tooltip (`title` / `aria-label`).
- **Forcing inline curve labels onto intersecting traces**: When 3–4 noisy experimental traces overlap tightly across the entire domain, direct text callouts can collide with data pixels; use a compact 2–4 item borderless in-whitespace key or split into aligned small multiples (`sharex=True`).
- **Dumping audit JSON to stdout**: Always pass `--output <file.json>` and inspect targeted keys programmatically so large repositories never flood the agent context window.
