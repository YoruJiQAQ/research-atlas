#!/usr/bin/env python3
"""Visual & Cognitive Declutter Auditor for Software UIs and Scientific Figures.

Zero-dependency Python 3 stdlib CLI implementing static cognitive-load and
plain-language checks grounded in empirical visual-attention and graphical-
perception laws (Treisman & Gelade 1980; Wolfe 2021; Rosenholtz et al. 2007;
Larkin & Simon 1987; Cowan 2001; Cleveland & McGill 1984; Ghoniem et al. 2005).

Always invoke via `uv run` and write structured JSON output to `--output`:
  uv run scripts/declutter_audit.py scan-ui   --path <dir_or_file> --limit <N> --output <out.json>
  uv run scripts/declutter_audit.py scan-plot --path <dir_or_file> --limit <N> --output <out.json>
  uv run scripts/declutter_audit.py suggest   --domain ui|plot --text "..." --limit <N> --output <out.json>
"""

from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        "dist",
        "build",
        ".next",
        ".nuxt",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        "coverage",
    }
)

UI_EXTENSIONS: frozenset[str] = frozenset(
    {".tsx", ".jsx", ".ts", ".js", ".vue", ".svelte", ".html"}
)
PLOT_EXTENSIONS: frozenset[str] = frozenset({".py", ".svg"})

# ---------------------------------------------------------------------------
# Lexicons: Coined Jargon & On-Screen Design Rationale (UI + Scientific Plots)
# ---------------------------------------------------------------------------

UI_JARGON_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"关键决策锚点|会话锚点|推理锚点|关键锚点|知识锚点|纠偏锚点|索引锚点"),
        "对话结论 / 关键对话 / 我的纠正 / 仅摘要记录",
        "Replace abstract '锚点' (anchor) meta-jargon with plain human terms.",
    ),
    (
        re.compile(r"(?<![A-Za-z])锚点"),
        "对话结论 / 关键位置",
        "Avoid exposing internal '锚点' graph terminology in end-user copy.",
    ),
    (
        re.compile(r"语料概况|多模态语料|语料库|语料规模|语料"),
        "文件统计 / 项目文件 / 文件总数",
        "Replace NLP '语料' (corpus) jargon with everyday '文件' / '资料'.",
    ),
    (
        re.compile(r"跨课题关联唤醒|拾遗唤醒|沉睡拾遗|沉睡宝藏|反遗忘唤醒|记忆唤醒"),
        "可复用的旧项目 / 相关旧项目",
        "Replace poetic/algorithmic '唤醒/拾遗' metaphors with plain '可复用的旧项目'.",
    ),
    (
        re.compile(r"有机显微视场|按视场叠层|视场叠层"),
        "电镜与实验图 / 同一位置多张图",
        "Replace coined '有机显微视场/视场叠层' with plain '电镜与实验图 / 同一位置多张图'.",
    ),
    (
        re.compile(r"结构定位"),
        "在项目中的位置",
        "Use concrete spatial action '在项目中的位置' instead of abstract '结构定位'.",
    ),
    (
        re.compile(r"星际寻路|拓扑寻路"),
        "查看关联线索",
        "Use plain task description '查看关联线索' instead of '星际寻路'.",
    ),
    (
        re.compile(r"版本谱系|同源谱系|版本链与冗余|冗余清理|冗余熵"),
        "旧版本与重复 / 历史版本 / 重复清理",
        "Replace '谱系/冗余/熵' with plain '历史版本' or '重复文件'.",
    ),
    (
        re.compile(r"多模态|知识模态|模态切换"),
        "文件类型 / 视图类型",
        "Replace ML '模态' (modality) jargon with '文件类型' or concrete nouns (图表/文档/电镜).",
    ),
    (
        re.compile(r"赋能|抓手|心智负担|感知闭环|颗粒度对齐|编排引擎"),
        "(state the concrete user action directly)",
        "Purge corporate/engineering buzzwords; state what the button or view actually does.",
    ),
    (
        re.compile(
            r"\b(?:Semantic\s+Anchors?|Corpus\s+Telemetry|Knowledge\s+Modality|Resurfacing\s+Orbit|Heuristic\s+Probe)\b",
            re.IGNORECASE,
        ),
        "Key Takeaways / File Stats / File Type / Related Past Work",
        "Replace coined internal architecture nouns with everyday UI labels.",
    ),
)

DESIGN_RATIONALE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"严格只读映射|零写入竞争|零锁竞争|毫秒级召回|无损架构|静态\s*AST\s*解析|Dual-FTS5|FSRS-\d|UCB1|BM25\s*权重",
            re.IGNORECASE,
        ),
        "Remove backend implementation/algorithm self-commentary from visible UI surfaces.",
    ),
    (
        re.compile(
            r"\b(?:strictly\s+read-only\s+mapping|zero\s+write\s+contention|powered\s+by\s+custom\s+AST|algorithmically\s+surfaced|sub-\d+ms\s+recall)\b",
            re.IGNORECASE,
        ),
        "Do not print architecture bragging or design rationale onto the user interface.",
    ),
    (
        re.compile(r"数据表\s*[（(]\s*(?:约\s*)?\d[\d,]*\s*行|\d[\d,]*\s*行\s*[，,]\s*\d+\s*列\s*[:：]"),
        "Summarize dataset cards by specimen + measurement/method + physical parameters, not raw row/column schema dumps.",
    ),
)

INLINE_SHORTCUT_BANNER_RE = re.compile(
    r"(?:按住\s*(?:Ctrl|Alt|Shift)|双击(?:节点|卡片|此处|空白)|Shift\s*\+\s*点击|Press\s+(?:Ctrl|Cmd|Alt|Shift)\s*\+|Double-click\s+to\s+expand)",
    re.IGNORECASE,
)

# JSX visible copy extraction patterns
_RE_JSX_PROP_LITERAL = re.compile(
    r'\b(?:title|label|placeholder|alt|aria-label|tooltip|heading|subtitle|emptyText|description)\s*=\s*(?:(["\'])((?:\\.|(?!\1).)+)\1|\{\s*(["\'])((?:\\.|(?!\3).)+)\3\s*\})'
)
_RE_JSX_TEXT_NODE = re.compile(r">([^<>{}\r\n]{2,140})<")
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
_RE_BUTTON_TEXT = re.compile(
    r"<button\b[^>]*>\s*([^<>{}\r\n]{2,120})\s*</button>", re.IGNORECASE
)
_RE_BADGE_TOKEN = re.compile(
    r"\b(?:badge|pill|chip|tag)\b|rounded-full[^\"'\n]{0,60}px-[12]\.[05]?",
    re.IGNORECASE,
)

# Scientific plotting patterns
_RE_SNAKE_VAR = re.compile(r"\b[a-zA-Z]+(?:_[a-zA-Z0-9]+){1,}\b")
_RE_PIPELINE_TAG_IN_PLOT = re.compile(
    r"\b(?:v\d+(?:_\d+)?|redraw|replot|fixed|tmp|draft|debug|stage\d+|raw_col|test_fit|final_v\d+)\b|重绘版|修改稿|临时测试",
    re.IGNORECASE,
)
_RE_EDITORIAL_PLOT_CLAIM = re.compile(
    r"\b(?:clearly\s+demonstrates?|proves?\s+that|remarkably|dramatically|novel\s+mechanism|perfect\s+agreement)\b|雄辩证明|完美拟合|显著证明",
    re.IGNORECASE,
)
_RE_QUANT_AXIS_NO_UNIT = re.compile(
    r"^(?:time|temperature|distance|depth|thickness|length|width|current|current\s+density|voltage|potential|energy|activation\s+energy|stress|strain|hardness|concentration|diffusivity|diffusion\s+coefficient|frequency|wavelength|intensity|pressure|velocity|rate|时间|温度|距离|深度|厚度|长度|电流|电流密度|电压|能量|激活能|应力|应变|硬度|浓度|扩散系数|互扩散系数|频率|波长|强度|压强|速率)$",
    re.IGNORECASE,
)
_RE_HAS_UNIT_MARKER = re.compile(
    r"\([^)]+\)|\[[^\]]+\]|/\s*(?:s|ms|min|h|K|°C|℃|m|cm|mm|μm|um|nm|Å|A|V|W|J|eV|Pa|MPa|GPa|Hz|at\.?%|wt\.?%|mol\.?%|a\.?u\.?|cps)\b|(?:°C|℃|μm|nm|at\.%|wt\.%|a\.u\.|cps)",
    re.IGNORECASE,
)

AXIS_CALL_NAMES: frozenset[str] = frozenset(
    {"set_xlabel", "set_ylabel", "xlabel", "ylabel", "set_zlabel"}
)
TITLE_CALL_NAMES: frozenset[str] = frozenset({"set_title", "title", "suptitle"})
TRACE_CALL_NAMES: frozenset[str] = frozenset(
    {"plot", "scatter", "errorbar", "bar", "barh", "fill_between", "semilogy", "semilogx", "loglog"}
)
DIRECT_ANNOT_CALL_NAMES: frozenset[str] = frozenset({"annotate", "text", "figtext"})


def _iter_target_files(root: Path, allowed_exts: frozenset[str]) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in allowed_exts else []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() in allowed_exts:
                out.append(p)
    return out


def _clean_ui_candidate(raw: str) -> str:
    txt = raw.strip()
    if not txt:
        return ""
    # Ignore pure CSS class lists, URLs, file paths, or code punctuation
    if txt.startswith(("http://", "https://", "/", "./", "../")):
        return ""
    if "flex " in txt or "bg-" in txt or "text-[" in txt or "stroke-" in txt:
        return ""
    return txt


def audit_ui_string(text: str, *, rel_path: str, line_no: int) -> list[dict[str, Any]]:
    """Evaluate a single visible UI string against Principle 1, 2, and 3."""
    findings: list[dict[str, Any]] = []
    cleaned = _clean_ui_candidate(text)
    if not cleaned:
        return findings

    for pat, replacement, reason in UI_JARGON_RULES:
        m = pat.search(cleaned)
        if m:
            findings.append(
                {
                    "category": "coined_jargon",
                    "severity": "high",
                    "file": rel_path,
                    "line": line_no,
                    "matched_token": m.group(0),
                    "snippet": cleaned[:140],
                    "suggested_replacement": replacement,
                    "principle": "Principle 1 (Plain Human Terminology)",
                    "rationale": reason,
                }
            )
            break

    for pat, reason in DESIGN_RATIONALE_RULES:
        m = pat.search(cleaned)
        if m:
            findings.append(
                {
                    "category": "design_rationale_prose",
                    "severity": "high",
                    "file": rel_path,
                    "line": line_no,
                    "matched_token": m.group(0),
                    "snippet": cleaned[:140],
                    "suggested_replacement": "(delete internal architecture prose; show direct operational state only)",
                    "principle": "Principle 2 (No On-Screen Design Self-Commentary)",
                    "rationale": reason,
                }
            )
            break

    m_sc = INLINE_SHORTCUT_BANNER_RE.search(cleaned)
    if m_sc and len(cleaned) >= 10:
        findings.append(
            {
                "category": "inline_shortcut_tutorial",
                "severity": "medium",
                "file": rel_path,
                "line": line_no,
                "matched_token": m_sc.group(0),
                "snippet": cleaned[:140],
                "suggested_replacement": "Move gesture/shortcut tutorials behind a single quiet '?' help icon popover.",
                "principle": "Principle 3 (Pre-Attentive Feature Congestion Control)",
                "rationale": "Persistent inline shortcut banners compete with primary data tokens on every visit.",
            }
        )

    return findings


def scan_ui_path(target_path: Path, limit: int) -> dict[str, Any]:
    files = _iter_target_files(target_path, UI_EXTENSIONS)
    base_dir = target_path if target_path.is_dir() else target_path.parent
    all_findings: list[dict[str, Any]] = []
    by_category: dict[str, int] = {}

    for fp in files:
        try:
            raw = fp.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        rel = fp.relative_to(base_dir).as_posix() if fp != target_path else fp.name
        lines = raw.splitlines()
        seen_line_cat: set[tuple[int, str, str]] = set()

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith(("//", "/*", "*", "import ", "export type ")):
                continue

            candidates: list[str] = []
            for m in _RE_JSX_PROP_LITERAL.finditer(line):
                val = m.group(2) or m.group(4) or ""
                if val:
                    candidates.append(val)
            for m in _RE_JSX_TEXT_NODE.finditer(line):
                candidates.append(m.group(1))
            if not candidates and _RE_CJK.search(line):
                for m_str in re.finditer(r'(["\'`])((?:\\.|(?!\1).){2,160})\1', line):
                    if _RE_CJK.search(m_str.group(2)):
                        candidates.append(m_str.group(2))

            for cand in candidates:
                for fnd in audit_ui_string(cand, rel_path=rel, line_no=idx):
                    dedup_key = (idx, fnd["category"], fnd["matched_token"])
                    if dedup_key not in seen_line_cat:
                        seen_line_cat.add(dedup_key)
                        all_findings.append(fnd)
                        by_category[fnd["category"]] = by_category.get(fnd["category"], 0) + 1

            # Verbose text-heavy button check
            for m_btn in _RE_BUTTON_TEXT.finditer(line):
                btn_txt = m_btn.group(1).strip()
                cjk_len = len(_RE_CJK.findall(btn_txt))
                word_len = len(btn_txt.split())
                if cjk_len > 10 or word_len > 5:
                    dedup_key = (idx, "verbose_button_label", btn_txt[:24])
                    if dedup_key not in seen_line_cat:
                        seen_line_cat.add(dedup_key)
                        all_findings.append(
                            {
                                "category": "verbose_button_label",
                                "severity": "low",
                                "file": rel,
                                "line": idx,
                                "matched_token": btn_txt[:40],
                                "snippet": btn_txt[:120],
                                "suggested_replacement": "Shorten primary CTA to 2-4 words or convert secondary actions to vector icon + hover tooltip.",
                                "principle": "Principle 3 (Vector-Icon Secondary Controls)",
                                "rationale": "Long prose inside buttons inflates card Diffuseness (Green & Petre 1996).",
                            }
                        )
                        by_category["verbose_button_label"] = by_category.get("verbose_button_label", 0) + 1

        # Sliding 18-line window check for multi-badge congestion (>= 4 sibling badge/pill tokens)
        badge_lines = [i + 1 for i, ln in enumerate(lines) if _RE_BADGE_TOKEN.search(ln)]
        if len(badge_lines) >= 4:
            last_flagged = -100
            for pos in range(len(badge_lines) - 3):
                if badge_lines[pos + 3] - badge_lines[pos] <= 16 and badge_lines[pos] - last_flagged > 16:
                    last_flagged = badge_lines[pos]
                    all_findings.append(
                        {
                            "category": "multi_badge_congestion",
                            "severity": "medium",
                            "file": rel,
                            "line": badge_lines[pos],
                            "matched_token": f"4+ badge/pill tokens within lines {badge_lines[pos]}..{badge_lines[pos + 3]}",
                            "snippet": lines[badge_lines[pos] - 1].strip()[:140],
                            "suggested_replacement": "Keep <= 1 persistent colored status badge per card; move secondary metadata to hover peek or plain muted text.",
                            "principle": "Principle 3 (Treisman Conjunction Bottleneck & Rosenholtz Feature Congestion)",
                            "rationale": "Stacking >= 4 badges per card destroys pre-attentive pop-out and inflates color covariance clutter.",
                        }
                    )
                    by_category["multi_badge_congestion"] = by_category.get("multi_badge_congestion", 0) + 1

    return {
        "mode": "scan-ui",
        "target_path": str(target_path.resolve()),
        "files_scanned": len(files),
        "total_findings": len(all_findings),
        "returned_findings": min(len(all_findings), limit),
        "truncated": len(all_findings) > limit,
        "limit": limit,
        "counts_by_category": by_category,
        "findings": all_findings[:limit],
    }


def _extract_const_str(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("{...}")
        return "".join(parts)
    return None


def audit_plot_label_string(
    label: str,
    *,
    role: str,
    rel_path: str,
    line_no: int,
) -> list[dict[str, Any]]:
    """Check a plot axis label, legend entry, title, or SVG text node."""
    findings: list[dict[str, Any]] = []
    txt = label.strip()
    if not txt:
        return findings

    # Strip TeX math segments ($...$) before checking for raw snake_case variable leaks
    non_math = re.sub(r"\$[^$]*\$", " ", txt)
    m_snake = _RE_SNAKE_VAR.search(non_math)
    if m_snake:
        tok = m_snake.group(0)
        findings.append(
            {
                "category": "snake_case_or_code_label",
                "severity": "high",
                "file": rel_path,
                "line": line_no,
                "role": role,
                "matched_token": tok,
                "snippet": txt[:140],
                "suggested_replacement": tok.replace("_", " ").capitalize() + (" (unit)" if role == "axis_label" else ""),
                "principle": "Principle 1 (Publication Standard Notation)",
                "rationale": f"Raw code identifier '{tok}' leaked into {role}; replace with physical quantity name, symbol, and unit.",
            }
        )

    m_pipe = _RE_PIPELINE_TAG_IN_PLOT.search(non_math)
    if m_pipe and not (m_snake and m_pipe.group(0) in m_snake.group(0)):
        findings.append(
            {
                "category": "pipeline_revision_tag_in_figure",
                "severity": "high",
                "file": rel_path,
                "line": line_no,
                "role": role,
                "matched_token": m_pipe.group(0),
                "snippet": txt[:140],
                "suggested_replacement": "Remove internal revision/pipeline tags (v1/v2/redraw/fixed/tmp) from visible artwork.",
                "principle": "Principle 2 (No Pipeline Self-Commentary on Figures)",
                "rationale": "Version and pipeline markers belong in filenames/git/manifests, never inside rendered figure labels.",
            }
        )

    m_claim = _RE_EDITORIAL_PLOT_CLAIM.search(txt)
    if m_claim:
        findings.append(
            {
                "category": "editorial_narrative_title",
                "severity": "medium",
                "file": rel_path,
                "line": line_no,
                "role": role,
                "matched_token": m_claim.group(0),
                "snippet": txt[:140],
                "suggested_replacement": "Use neutral specimen/condition identifiers on the plot; keep rhetorical claims in manuscript prose.",
                "principle": "Principle 2 (Objective Figure Labelling)",
                "rationale": "Self-congratulatory narrative claims inside figure titles clutter visual space and violate journal conventions.",
            }
        )

    if role == "axis_label":
        bare = re.sub(r",.*$", "", non_math).strip()
        if _RE_QUANT_AXIS_NO_UNIT.match(bare) and not _RE_HAS_UNIT_MARKER.search(txt):
            findings.append(
                {
                    "category": "missing_axis_unit",
                    "severity": "high",
                    "file": rel_path,
                    "line": line_no,
                    "role": role,
                    "matched_token": txt[:60],
                    "snippet": txt[:140],
                    "suggested_replacement": f"{txt} (<unit>, e.g. s, °C, μm, at.%, a.u.)",
                    "principle": "Principle 1 & mse-plot Truthful Units",
                    "rationale": "Quantitative physical axis label lacks explicit physical units (or '(a.u.)' / '(-)' for dimensionless ratios).",
                }
            )

    return findings


def _estimate_for_iters(iter_node: ast.AST) -> int:
    """Conservatively estimate static iteration count for range(N) or literal sequences."""
    if isinstance(iter_node, (ast.List, ast.Tuple, ast.Set)):
        return max(1, len(iter_node.elts))
    if isinstance(iter_node, ast.Call) and isinstance(iter_node.func, ast.Name) and iter_node.func.id == "range":
        if len(iter_node.args) == 1 and isinstance(iter_node.args[0], ast.Constant) and isinstance(iter_node.args[0].value, int):
            return max(1, int(iter_node.args[0].value))
        if (
            len(iter_node.args) >= 2
            and isinstance(iter_node.args[0], ast.Constant)
            and isinstance(iter_node.args[1], ast.Constant)
            and isinstance(iter_node.args[0].value, int)
            and isinstance(iter_node.args[1].value, int)
        ):
            return max(1, int(iter_node.args[1].value) - int(iter_node.args[0].value))
    return 1


def _scan_python_plot_file(fp: Path, rel: str) -> list[dict[str, Any]]:
    try:
        src = fp.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    try:
        tree = ast.parse(src, filename=str(fp))
    except SyntaxError:
        return []

    parent_mult: dict[int, int] = {}
    for fnode in ast.walk(tree):
        if isinstance(fnode, ast.For):
            mult = _estimate_for_iters(fnode.iter)
            if mult > 1:
                for sub in ast.walk(fnode):
                    if isinstance(sub, ast.Call):
                        parent_mult[id(sub)] = max(parent_mult.get(id(sub), 1), mult)

    findings: list[dict[str, Any]] = []
    labeled_trace_count = 0
    legend_calls: list[int] = []
    direct_annot_calls = 0

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = ""
        if isinstance(node.func, ast.Attribute):
            func_name = node.func.attr
        elif isinstance(node.func, ast.Name):
            func_name = node.func.id

        line_no = getattr(node, "lineno", 1)

        if func_name in AXIS_CALL_NAMES and node.args:
            val = _extract_const_str(node.args[0])
            if val:
                findings.extend(audit_plot_label_string(val, role="axis_label", rel_path=rel, line_no=line_no))

        elif func_name in TITLE_CALL_NAMES and node.args:
            val = _extract_const_str(node.args[0])
            if val:
                findings.extend(audit_plot_label_string(val, role="figure_title", rel_path=rel, line_no=line_no))
                if func_name == "suptitle" and len(val) > 55:
                    findings.append(
                        {
                            "category": "verbose_canvas_suptitle",
                            "severity": "medium",
                            "file": rel,
                            "line": line_no,
                            "role": "suptitle",
                            "matched_token": val[:48] + "...",
                            "snippet": val[:140],
                            "suggested_replacement": "Remove multi-clause suptitle from inside the figure canvas; place explanation in the manuscript caption.",
                            "principle": "Principle 2 & 3 (Canvas Whitespace Conservation)",
                            "rationale": "Long figure suptitles duplicate manuscript captions and compress data aspect ratios.",
                        }
                    )

        elif func_name in TRACE_CALL_NAMES:
            for kw in node.keywords:
                if kw.arg == "label":
                    labeled_trace_count += parent_mult.get(id(node), 1)
                    val = _extract_const_str(kw.value)
                    if val and not val.startswith("_"):
                        findings.extend(
                            audit_plot_label_string(val, role="legend_label", rel_path=rel, line_no=line_no)
                        )

        elif func_name == "legend":
            legend_calls.append(line_no)

        elif func_name in DIRECT_ANNOT_CALL_NAMES:
            direct_annot_calls += 1

        elif func_name in ("bar3d", "Axes3D"):
            findings.append(
                {
                    "category": "perspective_3d_distortion",
                    "severity": "medium",
                    "file": rel,
                    "line": line_no,
                    "role": "projection",
                    "matched_token": func_name,
                    "snippet": f"{func_name}(...)",
                    "suggested_replacement": "Prefer 2D orthogonal heatmap/contour/small-multiples unless plotting true 3D crystal/RVE geometry.",
                    "principle": "Principle 3 (Cleveland & McGill 1984 Zero 3D Foreshortening)",
                    "rationale": "3D perspective foreshortening introduces systematic decoding error on quantitative magnitudes.",
                }
            )

        for kw in node.keywords:
            if kw.arg == "projection" and _extract_const_str(kw.value) == "3d":
                findings.append(
                    {
                        "category": "perspective_3d_distortion",
                        "severity": "medium",
                        "file": rel,
                        "line": line_no,
                        "role": "projection",
                        "matched_token": "projection='3d'",
                        "snippet": "subplot(..., projection='3d')",
                        "suggested_replacement": "Verify true 3D spatial geometry is depicted; use 2D orthogonal axes or contours for 2-variable scalar fields.",
                        "principle": "Principle 3 (Cleveland & McGill 1984 Zero 3D Foreshortening)",
                        "rationale": "3D perspective axes obscure baselines and distort slope/peak comparisons.",
                    }
                )

    if labeled_trace_count > 4 and legend_calls and direct_annot_calls == 0:
        findings.append(
            {
                "category": "detached_legend_overload",
                "severity": "medium",
                "file": rel,
                "line": legend_calls[0],
                "role": "legend",
                "matched_token": f"~{labeled_trace_count} labeled series + detached legend()",
                "snippet": f"~{labeled_trace_count} trace label=... series with 0 direct ax.annotate/ax.text callouts",
                "suggested_replacement": "Cap per-panel hue series at <= 4 (split into small multiples) or label curves directly inline near each trace.",
                "principle": "Principle 3 (Larkin & Simon 1987 Locational Indexing & Cowan K≈4 VWM)",
                "rationale": "Detached legends with > 4 entries force serial eye-movement lookup across the canvas.",
            }
        )

    return findings


def _scan_svg_plot_file(fp: Path, rel: str) -> list[dict[str, Any]]:
    try:
        raw_xml = fp.read_text(encoding="utf-8-sig", errors="replace")
        root = ET.fromstring(raw_xml)
    except (OSError, ET.ParseError):
        return []

    findings: list[dict[str, Any]] = []
    seen_texts: set[str] = set()
    for elem in root.iter():
        tag_local = elem.tag.split("}")[-1].lower()
        if tag_local not in ("text", "tspan"):
            continue
        txt = "".join(elem.itertext()).strip()
        if len(txt) < 3 or txt in seen_texts:
            continue
        seen_texts.add(txt)
        findings.extend(audit_plot_label_string(txt, role="svg_text", rel_path=rel, line_no=1))
    return findings


def scan_plot_path(target_path: Path, limit: int) -> dict[str, Any]:
    files = _iter_target_files(target_path, PLOT_EXTENSIONS)
    base_dir = target_path if target_path.is_dir() else target_path.parent
    all_findings: list[dict[str, Any]] = []
    by_category: dict[str, int] = {}

    for fp in files:
        rel = fp.relative_to(base_dir).as_posix() if fp != target_path else fp.name
        ext = fp.suffix.lower()
        fnds = _scan_python_plot_file(fp, rel) if ext == ".py" else _scan_svg_plot_file(fp, rel)
        for fnd in fnds:
            all_findings.append(fnd)
            by_category[fnd["category"]] = by_category.get(fnd["category"], 0) + 1

    return {
        "mode": "scan-plot",
        "target_path": str(target_path.resolve()),
        "files_scanned": len(files),
        "total_findings": len(all_findings),
        "returned_findings": min(len(all_findings), limit),
        "truncated": len(all_findings) > limit,
        "limit": limit,
        "counts_by_category": by_category,
        "findings": all_findings[:limit],
    }


def suggest_for_texts(raw_text: str, domain: str, limit: int) -> dict[str, Any]:
    items = [seg.strip() for seg in re.split(r"[\r\n|]+", raw_text) if seg.strip()]
    results: list[dict[str, Any]] = []
    total_issues = 0

    for idx, item in enumerate(items[:limit], start=1):
        if domain == "ui":
            issues = audit_ui_string(item, rel_path="<candidate>", line_no=idx)
        else:
            issues = audit_plot_label_string(item, role="axis_label", rel_path="<candidate>", line_no=idx)
        total_issues += len(issues)
        results.append(
            {
                "index": idx,
                "input": item,
                "clean": len(issues) == 0,
                "issues": issues,
            }
        )

    return {
        "mode": "suggest",
        "domain": domain,
        "candidates_checked": len(results),
        "total_issues": total_issues,
        "limit": limit,
        "results": results,
    }


def write_output(data: dict[str, Any], output_file: str) -> None:
    """Write structured JSON output to disk and emit only a concise status line to stdout."""
    out_path = Path(output_file)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        summary_cnt = data.get("total_findings", data.get("total_issues", 0))
        print(f"Success! Mode={data.get('mode')} findings={summary_cnt}. Data written to: {out_path}")
    except (OSError, TypeError) as exc:
        print(f"Error writing output file {output_file}: {exc}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit UI source code and scientific figures for coined jargon and visual-cognitive clutter."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_ui = subparsers.add_parser("scan-ui", help="Scan frontend/desktop UI files for jargon and visual clutter.")
    p_ui.add_argument("--path", required=True, help="Target UI directory or file path.")
    p_ui.add_argument("--limit", type=int, required=True, help="Maximum number of findings to write (required).")
    p_ui.add_argument("--output", required=True, help="Output JSON file path (required).")

    p_plot = subparsers.add_parser("scan-plot", help="Scan Python plotting scripts and SVGs for label/legend clutter.")
    p_plot.add_argument("--path", required=True, help="Target plotting script/SVG directory or file path.")
    p_plot.add_argument("--limit", type=int, required=True, help="Maximum number of findings to write (required).")
    p_plot.add_argument("--output", required=True, help="Output JSON file path (required).")

    p_sug = subparsers.add_parser("suggest", help="Check candidate UI or plot strings separated by '|' or newlines.")
    p_sug.add_argument("--domain", choices=("ui", "plot"), required=True, help="Target domain: 'ui' or 'plot'.")
    p_sug.add_argument("--text", required=True, help="Candidate string(s), delimited by '|' or newlines.")
    p_sug.add_argument("--limit", type=int, required=True, help="Maximum number of candidates to evaluate (required).")
    p_sug.add_argument("--output", required=True, help="Output JSON file path (required).")

    args = parser.parse_args()
    if args.limit <= 0:
        print("Error: --limit must be a positive integer.", file=sys.stderr)
        sys.exit(1)

    if args.command == "scan-ui":
        target = Path(args.path)
        if not target.exists():
            print(f"Error: path does not exist: {target}", file=sys.stderr)
            sys.exit(1)
        data = scan_ui_path(target, limit=args.limit)
    elif args.command == "scan-plot":
        target = Path(args.path)
        if not target.exists():
            print(f"Error: path does not exist: {target}", file=sys.stderr)
            sys.exit(1)
        data = scan_plot_path(target, limit=args.limit)
    elif args.command == "suggest":
        data = suggest_for_texts(args.text, domain=args.domain, limit=args.limit)
    else:
        print(f"Error: unknown command {args.command}", file=sys.stderr)
        sys.exit(1)

    write_output(data, args.output)


if __name__ == "__main__":
    main()
