# Empirical Visual-Attention Laws & Plain-Language Lexicon (UI + Scientific Figures)

All literature citations and quantitative parameters below were verified directly against original abstracts or open-access full texts via DOI / OpenAlex / arXiv. Never cite unverified heuristics as perceptual laws.

---

## 1. Abbreviation & Symbol Definitions

- **FIT (Feature-Integration Theory，特征整合理论)**: Early-vision model distinguishing parallel single-feature extraction from serial focal-attention conjunction binding.
- **GS6 (Guided Search 6.0，引导搜索模型 6.0 版)**: Quantitative visual-search model combining top-down, bottom-up, history, value, and scene-syntax guidance in a spatial priority map.
- **FC (Feature Congestion，特征拥挤度)**: Objective visual-clutter metric proportional to the volume of the local covariance ellipsoid across CIELab color, luminance contrast, and orientation channels.
- **VWM (Visual Working Memory，视觉工作记忆)**: Online focal-attention store holding at most $K \approx 3\text{–}4$ bound visual objects simultaneously.
- **CDs (Cognitive Dimensions of Notations，符号认知维度框架)**: Orthogonal trade-off dimensions (visibility, juxtaposability, diffuseness, hidden dependencies, secondary notation) governing notation usability.
- **LOD (Level of Detail，语义细节分级)**: Discrete scale-dependent structural representation changes during semantic zooming.

---

## 2. DOI-Verified Cognitive & Graphical Perception Laws

### Law 1 — Pre-Attentive Single-Channel Isolation vs. Conjunction Bottleneck

Under **FIT** (Treisman & Gelade, 1980, [https://doi.org/10.1016/0010-0285(80)90005-5](https://doi.org/10.1016/0010-0285(80)90005-5)) and **GS6** (Wolfe, 2021, [https://doi.org/10.3758/s13423-020-01859-9](https://doi.org/10.3758/s13423-020-01859-9)), expected visual target acquisition time $T_{\text{search}}(N)$ (in $\text{ms}$) across $N$ competing visual items obeys:

$$T_{\text{search}}(N) = T_0 + s(\mathbf{f}, C_{\text{FC}}) \cdot N$$

where $T_0 \approx 200\text{–}300\text{ ms}$ is baseline object-recognition and response latency, $\mathbf{f}$ is the vector of feature dimensions defining the target, and $C_{\text{FC}}$ is local **FC** (Rosenholtz, Li, & Nakano, 2007, [https://doi.org/10.1167/7.2.17](https://doi.org/10.1167/7.2.17)):

1. **Single separable channel ($m = 1$, low $C_{\text{FC}}$)**: Slope $s \approx 0\text{–}5\text{ ms/item}$ (single fixation `< 200–250 ms`; Healey & Enns, 2012, [https://doi.org/10.1109/tvcg.2011.127](https://doi.org/10.1109/tvcg.2011.127)).
2. **Covert conjunction search ($m \ge 2$, moderate $C_{\text{FC}}$)**: Selective attention shifts at $\sim 20\text{ items/s}$, degrading target-present slope to $s \approx 25\text{–}45\text{ ms/item}$ ($45\text{–}90\text{ ms/item}$ target-absent).
3. **Overt fixation reading under high badge/color clutter ($m \ge 3$, high $C_{\text{FC}}$)**: Eye fixations proceed at $3\text{–}4\text{ items/s}$, yielding target-present slope $s \approx 125\text{–}175\text{ ms/item}$ and target-absent slope $s \approx 250\text{–}350\text{ ms/item}$. Rosenholtz et al. (2007) explicitly demonstrate that **color variability** inflates $C_{\text{FC}}$ independently of edge density.

**Engineering & Plotting Implications**:
- **UI**: Cap persistent colored status pills at `<= 1` per card; mute non-focal chrome to neutral low-contrast gray; convert secondary action buttons into pure vector icons with hover-only text tooltips.
- **Scientific Plots**: Never combine heavy colored outer group frames, multi-colored gridlines, and 6+ saturated trace hues in a single panel. Reserve high chromatic contrast exclusively for the primary data comparison.

---

### Law 2 — Planar Locational Indexing & Working-Memory Slot Conservation ($K \approx 4$)

Larkin & Simon (1987, [https://doi.org/10.1111/j.1551-6708.1987.tb00863.x](https://doi.org/10.1111/j.1551-6708.1987.tb00863.x)) prove that a diagram outperforms a list **if and only if** elements required in the same inference step are **indexed by adjacent planar coordinates**, eliminating symbolic label matching across distant regions. Simultaneously, **VWM** holds only $K \approx 4$ bound objects ($3\text{–}5$ chunks; Cowan, 2001, [https://doi.org/10.1017/s0140525x01003922](https://doi.org/10.1017/s0140525x01003922); Luck & Vogel, 1997, [https://doi.org/10.1038/36846](https://doi.org/10.1038/36846)).

**Failure Boundary** (Petre, 1995, [https://doi.org/10.1145/203241.203251](https://doi.org/10.1145/203241.203251)): Unordered boxes or detached symbol legends destroy expert readership conventions, making graphical reading *slower* than structured text.

**Engineering & Plotting Implications**:
- **UI**: Co-locate tightly coupled `[Input Data] -> [Method/Script Snippet] -> [Output Figure]` along a consistent directional axis (or local $Z$-stack; Bragdon et al., 2010 *Code Bubbles*, [https://doi.org/10.1145/1753326.1753706](https://doi.org/10.1145/1753326.1753706)), and expose at most `<= 4` unbound numeric metrics on any summary card.
- **Scientific Plots**: Detached legend boxes with $> 4$ symbol-color pairs force $O(M)$ back-and-forth saccades that overflow VWM. Place concise condition labels (`Sample A (500 °C)`, `Control (550 °C)`, `Peak (210)`) **directly adjacent** to the corresponding curve or diffraction peak, and split $> 4$ competing curve families into aligned small-multiple panels.

---

### Law 3 — Quantitative Perceptual Hierarchy, Node-Link Readability Collapse ($|V| > 20$), & Semantic Zooming

1. **Perceptual Decoding Precision** (Cleveland & McGill, 1984, [https://doi.org/10.1080/01621459.1984.10478080](https://doi.org/10.1080/01621459.1984.10478080); Franconeri et al., 2021, [https://doi.org/10.1177/15291006211051956](https://doi.org/10.1177/15291006211051956)):
   $$\text{Position on common scale} > \text{Non-aligned position} > \text{Length / Angle} > \text{Area} > \text{Volume / Curvature} > \text{Color saturation / Shading}$$
   - Never encode continuous percentages as circular arc areas on summary cards when a single priority order suffices.
   - Never apply 3D perspective tilt (`Axes3D` on 2D surfaces, CSS `rotateX`/`rotateY`) to quantitative curves or calibrated micrographs; 3D foreshortening systematically distorts slope, peak ratio, and scale-bar perception.
2. **Node-Link Readability Threshold** (Ghoniem, Fekete, & Castagliola, 2005, [https://doi.org/10.1057/palgrave.ivs.9500092](https://doi.org/10.1057/palgrave.ivs.9500092)):
   - For vertex counts $|V| > 20$ and rising edge density, node-link diagrams underperform tables/matrices on lookup and counting tasks, excelling **only** at sparse path-tracing. Keep visible active graph vertices $|V_{\text{visible}}| \le 20\text{–}28$, suppress resting floating edge-text pills, and provide a compact list/table view for exhaustive inventory tasks.
3. **Space-Scale Semantic Zoom & Anti-Premature Formalization** (Furnas & Bederson, 1995, [https://doi.org/10.1145/223904.223934](https://doi.org/10.1145/223904.223934); Green & Petre, 1996, [https://doi.org/10.1006/jvlc.1996.0009](https://doi.org/10.1006/jvlc.1996.0009); Shipman & Marshall, 1999, [https://doi.org/10.1023/a:1008716330212](https://doi.org/10.1023/a:1008716330212)):
   - When zoomed out ($k < 0.72$), drop secondary subtitles/badges (**Semantic LOD**) rather than geometrically shrinking text below `8–9 px` into high-frequency FC clutter.
   - Never fabricate pseudo-formal certainty badges (`Adopted`, `Verified`, or guessed physical units) without deterministic underlying evidence.

---

## 3. Comprehensive Plain-Language Rewrite Lexicon

### 3.1 Software UI Copy (Chinese & English)

| Category | Forbidden Coined / Self-Referential Copy | Plain Human Copy |
| :--- | :--- | :--- |
| Memory / Chat | `关键决策锚点` / `会话锚点` / `推理锚点` / `Semantic Anchor` | `对话结论` / `关键对话` / `Key takeaway` |
| User Corrections | `纠偏锚点` / `负反馈对齐节点` | `我的纠正` / `当时拍板` / `Your correction` |
| Corpus / Stats | `多模态语料概况` / `知识资产全景` / `Corpus Telemetry` | `文件统计` / `项目概览` / `File stats` |
| Resurfacing | `跨课题关联唤醒` / `沉睡拾遗` / `反遗忘轨道共振` | `可复用的旧项目` / `相关旧项目` / `Related past work` |
| Spatial / Graph | `结构定位` / `星际寻路` / `拓扑溯源探针` | `在项目中的位置` / `查看关联线索` / `Locate in project` |
| Grouping | `视场叠层` / `同源谱系簇` / `冗余熵清理` | `同一位置多张图` / `历史版本` / `重复清理` |
| Ranking / DB | `FSRS-4 + UCB1 综合评分` / `Dual-FTS5 只读零竞争架构` | *(Delete entirely from UI; sort silently in backend)* |
| Dataset Card | `数据表（约 12,480 行，8 列：time_s=[0, 12.4], temp=[24.1, 512]）` | `Sample A (#08) · 500 °C 红外测温与冷却拟合曲线` |

### 3.2 Scientific Figures & Academic Slides

| Violation Class | Bad Plot / Slide Text | Publication-Grade Fix |
| :--- | :--- | :--- |
| Raw `snake_case` axis | `ax.set_xlabel("inv_temp_1000_over_T")` | `ax.set_xlabel(r"$1000 / T\ (\mathrm{K}^{-1})$")` |
| Missing physical unit | `ax.set_ylabel("Interdiffusion coefficient")` | `ax.set_ylabel(r"Interdiffusion coefficient, $\tilde{D}\ (\mathrm{m}^2\,\mathrm{s}^{-1})$")` |
| Pipeline tag in legend | `label="sample_a_500c_v1_5_fixed"` | `label="Sample A (500 °C)"` *(or direct inline trace callout)* |
| Editorial bragging title | `ax.set_title("Clearly demonstrates 10x faster diffusion (v3 redraw)")` | *(Remove narrative title for journal panel; put `500 °C Sample A` panel tag `(a)` top-left and place interpretation in manuscript text)* |
| Detached 8-line legend | `ax.legend(loc="best")` with 8 overlapping colored lines | Split into 2 aligned panels (`Condition A` vs. `Control`, $\le 4$ traces each) with direct inline temperature labels (`350 °C`, `400 °C`, `450 °C`, `500 °C`) |
