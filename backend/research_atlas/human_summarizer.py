"""Plain-language 1-sentence human summarizer, mojibake fixer, and optional DeepSeek Flash batch polisher.

Guarantees that every non-excluded indexed file receives a specific, actionable 1-sentence summary explaining:
1. What role the file plays in the project,
2. What concrete technical/scientific/practical content is inside, and
3. Whether it is worth opening (distinguishing submitted finals, core deliverables, workspace READMEs,
   and master scripts from useful AI drafts, process scratch, historical versions, raw frames, and vendored deps).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from . import config as _cfg
from .config import (
    ATLAS_HOME,
    DEFAULT_CORPUS_WORKSPACE_ID,
    MAX_FTS_BODY_CHARS,
    get_deepseek_api_key,
    is_privacy_excluded,
    load_settings,
)
from .schema import (
    delete_search_doc,
    make_stable_id,
    upsert_search_doc,
    utc_now_iso,
)
from .taxonomy import (
    classify_file,
    get_taxonomy_rules,
    is_academic_admin_or_schedule_artifact,
    is_scientific_plot_or_figure_asset,
    is_screenshot_or_camera_photo,
)

HUMAN_SUMMARY_CACHE_PATH = ATLAS_HOME / "human-summary-cache.json"

_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
_RE_WS = re.compile(r"\s+")
_RE_SAFE_SCI_SYMBOLS = re.compile(
    r"(?:°C|℃|±|×|÷|μ|µ|Å|·|—|–|−|…|“|”|‘|’|•|→|←|↔|≤|≥|≠|≈|∞|α|β|γ|δ|ε|η|θ|κ|λ|ν|π|Π|ρ|σ|τ|φ|ω|Ω|Δ|∇|∂|∑|∫|√|⁰|¹|²|³|⁴|⁵|⁶|⁷|⁸|⁹|⁺|⁻|₀|₁|₂|₃|₄|₅|₆|₇|₈|₉)"
)
_RE_LATIN1_RUN = re.compile(r"[\u0080-\u00ff]{2,}")

# Redaction patterns before sending any snippet to external DeepSeek API
_RE_REDACT_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,})\b")
_RE_REDACT_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_RE_REDACT_PHONE = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|\+?\d{2,3}[-\s]?\d{7,11})(?!\d)")
_RE_REDACT_CN_ID = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_RE_REDACT_WIN_USER = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+\\?", re.IGNORECASE)

FORBIDDEN_BOILERPLATE_SUBSTRS: tuple[str, ...] = (
    "已索引，点击展开文本预览",
    "点击展开文本预览",
    "Présentation PowerPoint",
    "General information and instructions",
    "Microsoft Word -",
    "PowerPoint Presentation",
    "Vector plot (1p):",
    "Presentation (",
    "Workbook (",
    "Large PDF (",
    "二进制仪器数据文件",
    "二进制数据文件",
    "个工作表）",
    "材料科学课题实验与计算",
    "金属材料实验样品",
)

_GENERATED_SUMMARY_PREFIXES: tuple[str, ...] = (
    "外部参考文献/技术资料",
    "经典专业教材/工具书参考资料",
    "课题核心研究文档/正式报告",
    "研究生课程报告/助教教学核心文档",
    "研究生教务与行政",
    "正式签署/提交归档文件",
    "第三方开源库与环境文件",
    "纯 AI ",
    "纯临时随手测试草稿",
    "有用 AI ",
    "AI 阶段性模拟",
    "AI 辅助调研",
    "历史迭代旧版",
    "历史目录打包备份归档",
    "论文排版对比组图",
    "核心成果排版成图",
    "科研分析单组曲线",
    "参数扫描生成的单组模拟",
    "数值模拟单次算例",
    "数值模拟单组算例",
    "跨界面 EDS 成分线扫与扩散系数拟合单组诊断子图",
    "工作目录说明 README",
)

_RE_TABULAR_DUMP_BOILERPLATE = re.compile(
    r"(?:数据表\s*[（(]\s*(?:约\s*)?\d|\d[\d,]*\s*行\s*[，,]\s*\d+\s*列\s*[:：]|=[ \t]*\[[-0-9.eE+]+\s*,\s*[-0-9.eE+]+\])",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Authoritative Landmark Human Summaries (Loaded dynamically from local profile)
# ---------------------------------------------------------------------------

LANDMARK_EXACT_BASENAME_SUMMARIES: dict[str, str] = {}

LANDMARK_RELPATH_SUMMARIES: tuple[tuple[str, str], ...] = ()


def _get_landmark_basename_summaries() -> dict[str, str]:
    raw = get_taxonomy_rules().get("landmark_basename_summaries")
    merged = dict(LANDMARK_EXACT_BASENAME_SUMMARIES)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                merged[k.lower()] = v
    return merged


def _get_landmark_relpath_summaries() -> list[tuple[str, str]]:
    raw = get_taxonomy_rules().get("landmark_relpath_summaries")
    out: list[tuple[str, str]] = list(LANDMARK_RELPATH_SUMMARIES)
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                k, v = str(item[0]).lower(), str(item[1])
                if k and v.strip():
                    out.append((k, v))
    elif isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                out.append((k.lower(), v))
    return out


# ---------------------------------------------------------------------------
# Mojibake Detection, GBK/CP1252 Recovery & Boilerplate Rejection
# ---------------------------------------------------------------------------

def has_mojibake(text: str) -> bool:
    """Return True if text contains UTF-8 replacement chars or Latin-1->GBK mojibake runs."""
    if not text:
        return False
    if "\ufffd" in text:
        return True
    stripped = _RE_SAFE_SCI_SYMBOLS.sub("", text)
    if _RE_LATIN1_RUN.search(stripped):
        return True
    return False


def recover_latin1_gbk_mojibake(text: str) -> str:
    """Attempt to recover GBK/GB18030 Chinese characters mis-decoded as Latin-1/CP1252."""
    if not text:
        return ""
    if "\ufffd" in text:
        return _RE_WS.sub(" ", text.replace("\ufffd", " ")).strip()

    def _fix_span(m: re.Match[str]) -> str:
        span = m.group(0)
        for enc in ("latin1", "cp1252"):
            try:
                raw_b = span.encode(enc)
                dec = raw_b.decode("gb18030")
                if _RE_CJK.search(dec) and "\ufffd" not in dec:
                    return dec
            except Exception:
                continue
        return ""

    repaired = re.sub(r"[\u0080-\u00ff]{2,}", _fix_span, text)
    return _RE_WS.sub(" ", repaired).strip()


def _is_already_generated_summary(text: str) -> bool:
    """Structural idempotency guard (`R32` #3): return True if `text` is already a synthesized Research Atlas summary."""
    return is_generated_template_summary(text) or has_recursive_summary_wrap(text)


def _sanitize_against_double_wrap(summary: str) -> str:
    """Guarantee at the return boundary that a summary never embeds another generated summary prefix inside parentheses."""
    s = _RE_WS.sub(" ", (summary or "").strip())
    if not has_recursive_summary_wrap(s):
        return s
    for p in _GENERATED_SUMMARY_PREFIXES:
        for open_br, close_br in (("（", "）"), ("(", ")")):
            needle = open_br + p
            idx = s.find(needle)
            if idx > 4:
                s = s[:idx].rstrip(" ：:—-")
                break
    return s.strip()


def is_generated_template_summary(text: str) -> bool:
    """Return True if `text` is an already-synthesized Research Atlas summary template (never feed back as body/headings!)."""
    t = (text or "").strip()
    if not t:
        return False
    if any(t.startswith(p) for p in _GENERATED_SUMMARY_PREFIXES):
        return True
    if any(
        k in t
        for k in (
            "材料科学课题实验与计算",
            "参数扫描生成的单组模拟过程子图",
            "数值模拟单次算例中间输出数据",
            "围绕材料科学",
            "实验测量与定量分析曲线数据",
        )
    ):
        return True
    return False


def has_recursive_summary_wrap(text: str) -> bool:
    """Detect double-wrapped summaries such as '外部参考文献/技术资料（DOC）：...（外部参考文献/技术资料...'."""
    t = (text or "").strip()
    if not t:
        return False
    for p in _GENERATED_SUMMARY_PREFIXES:
        if t.count(p) >= 2:
            return True
    # Detect template prefix nested inside parentheses after a colon
    for p in ("外部参考文献", "课题核心研究文档", "研究生课程报告", "研究生教务与行政", "第三方开源库"):
        idx = t.find("（" + p)
        if idx == -1:
            idx = t.find("(" + p)
        if idx > 4:
            return True
    return False


def is_low_quality_summary(text: str, filename: str = "") -> bool:
    """Return True if an existing abstract is empty, mojibake, double-wrapped, raw boilerplate, or lacks Chinese explanation."""
    t = (text or "").strip()
    if len(t) < 10:
        return True
    if has_mojibake(t):
        return True
    if has_recursive_summary_wrap(t):
        return True
    if _RE_TABULAR_DUMP_BOILERPLATE.search(t):
        return True
    for bad in FORBIDDEN_BOILERPLATE_SUBSTRS:
        if bad.lower() in t.lower():
            return True
    stem = Path(filename).stem.lower().strip() if filename else ""
    if stem and t.lower().strip() in (stem, filename.lower().strip()):
        return True
    if t.lower() in ("abstract", "introduction", "1. abstract", "summary", "overview"):
        return True
    # Require Chinese characters so the user never sees bare English fragments or raw axis labels
    if not _RE_CJK.search(t):
        return True
    return False


def redact_for_llm(text: str, max_chars: int = 700) -> str:
    """Privacy-redact secrets, emails, phone numbers, IDs, and local user paths before LLM calls."""
    if not text:
        return ""
    s = text[: max_chars * 2]
    s = _RE_REDACT_KEY.sub("[REDACTED_KEY]", s)
    s = _RE_REDACT_EMAIL.sub("[REDACTED_EMAIL]", s)
    s = _RE_REDACT_CN_ID.sub("[REDACTED_ID]", s)
    s = _RE_REDACT_PHONE.sub("[REDACTED_TEL]", s)
    s = _RE_REDACT_WIN_USER.sub("<workspace>/", s)
    s = _RE_WS.sub(" ", s).strip()
    return s[:max_chars]


# ---------------------------------------------------------------------------
# Context & Domain Signal Extractors (Path + Filename + Body)
# ---------------------------------------------------------------------------

def _detect_alloy_and_topic(
    norm_rel: str,
    name: str,
    body_sample: str = "",
    project_id: str | None = None,
) -> str:
    """Infer concrete technical or scientific topic purely from path, filename, and content evidence.

    Returns `""` (empty string) when no concrete topic token matches.
    """
    low_rel = norm_rel.lower().replace("\\", "/").strip("/")
    low_name = name.lower()
    if is_academic_admin_or_schedule_artifact(low_rel, f"/{low_rel}/", low_name, Path(low_name).suffix):
        return ""

    hay = f"{low_rel} {low_name} {body_sample[:400]}".lower()
    topics: list[str] = []
    if any(k in hay for k in ("interdiffusion", "互扩散", "diffusion", "扩散")):
        topics.append("扩散分析")
    if any(k in hay for k in ("fvm", "fem", "finite element", "有限体积", "有限元", "comsol")):
        topics.append("连续介质有限元/有限体积模拟")
    if any(k in hay for k in ("kmc", "monte carlo", "lammps", "molecular dynamics", "分子动力学")):
        topics.append("原子尺度数值模拟")
    if any(k in hay for k in ("dft", "neb", "first-principles", "第一性原理")):
        topics.append("第一性原理计算")
    if any(k in hay for k in ("gixrd", "xrd", "衍射")):
        topics.append("X 射线衍射（XRD）分析")
    if any(k in hay for k in ("ebsd", "sem", "tem", "stem", "电镜")):
        topics.append("显微表征与图像分析")
    if any(k in hay for k in ("hardness", "硬度", "thermal", "测温", "红外")):
        topics.append("热学与力学实验测量")
    if any(k in hay for k in ("solidworks", "cad", "fixture", "装配体")):
        topics.append("三维机械结构设计")
    if any(k in hay for k in ("fastapi", "backend", "api", "schema", "sqlite", "fts5")):
        topics.append("后端服务与数据索引")
    if any(k in hay for k in ("react", "vite", "tailwind", "frontend", "component")):
        topics.append("前端界面组件")
    if any(k in hay for k in ("unittest", "pytest", "vitest", "test_", "benchmark")):
        topics.append("自动化测试与验证")

    return "及".join(topics[:2]) if topics else ""


def _detect_vendored_pkg_name(norm_rel: str, low_name: str, low_ext: str) -> str:
    """Identify the specific 3rd-party open-source library or tool package name."""
    if ".dist-info" in norm_rel:
        m = re.search(r"([a-z0-9_\-]+)-[\d.]+\.dist-info", norm_rel)
        pkg = m.group(1) if m else "Python 第三方包"
        return f"{pkg} Python 依赖包安装元数据（.dist-info）"
    if ".egg-info" in norm_rel:
        m = re.search(r"([a-z0-9_\-]+)\.egg-info", norm_rel)
        pkg = m.group(1) if m else "Python 包"
        return f"{pkg} Python 包构建元数据（.egg-info）"
    if "/node_modules/" in f"/{norm_rel}/":
        return "Node.js 第三方依赖包文件（node_modules）"
    if "/.venv/" in f"/{norm_rel}/" or "/venv/" in f"/{norm_rel}/" or "/site-packages/" in f"/{norm_rel}/":
        return "Python 虚拟环境第三方依赖文件"
    if "/.deps/" in f"/{norm_rel}/" or "/private/deps/" in f"/{norm_rel}/":
        return "本地打包的第三方依赖库文件"
    if "poppler-" in norm_rel:
        return "Poppler PDF 渲染工具链支持文件"
    if low_ext in (".pt", ".pth", ".onnx", ".safetensors", ".pb"):
        return f"预训练机器学习模型权重文件（{low_ext}）"
    if "/build/" in f"/{norm_rel}/" or "/dist/" in f"/{norm_rel}/" or "/portable" in f"/{norm_rel}/":
        return "构建或打包生成的编译中间缓存文件"
    if "icons/tabler-" in norm_rel or "icons/lucide" in norm_rel:
        return "开源矢量 UI 图标素材"
    if low_name in ("license", "license.txt", "contributing.md", "code_of_conduct.md", "authors", "third_party_notices.md"):
        return f"开源项目通用许可或贡献规范说明（{low_name}）"
    return "外部开源工具或运行环境依赖文件"


def _summarize_tabular_and_spectrum_data(
    norm_low: str,
    padded: str,
    name: str,
    low_ext: str,
    project_id: str | None,
    deliverable_role: str,
) -> str:
    """Produce concise plain-Chinese summary for tabular/spectrum/dataset files."""
    low_name = name.lower()
    stem = Path(name).stem
    hay = f"{norm_low} {low_name}"

    if any(k in low_name for k in ("timetable", "time table", "schedule", "课表", "排课")):
        return f"课程或日程排期汇总表（{stem[:36]}）"
    if any(k in hay for k in ("grading", "评分", "成绩", "attendance", "考勤")):
        return f"评分、分组或考勤统计表格（{stem[:36]}）"
    if "采购" in low_name or "报销" in low_name or "inventory" in low_name:
        return f"物料、耗材或费用清单表格（{stem[:36]}）"
    if "文献" in low_name or "literature" in low_name:
        return f"文献调研整理汇总表（{stem[:36]}）"

    parent_lbl = Path(norm_low).parent.name or stem[:24]
    if low_ext in (".raw", ".jip", ".xy") or "/xrd/" in padded or "/gixrd/" in padded:
        return f"「{parent_lbl}」X 射线衍射（XRD）原始谱图与物相匹配数据（{name}）"
    if "测温" in hay or "thermal" in hay or "thermography" in hay:
        return f"「{parent_lbl}」温度测量与热学拟合曲线数据（{name}）"
    if "hardness" in hay or "硬度" in hay:
        return f"「{parent_lbl}」硬度测量与统计曲线数据（{name}）"
    if "ebsd" in hay or "eds" in hay or "sem" in hay or "tem" in hay:
        return f"「{parent_lbl}」显微表征与能谱成分测量数据（{name}）"
    if deliverable_role == "raw_simulation" or any(k in hay for k in ("sim", "solver", "fvm", "fem", "kmc", "sweep")):
        return f"「{parent_lbl}」数值模拟与参数计算结果数据表（{name}）"
    if low_ext in (".xlsx", ".xls", ".ods"):
        return f"「{parent_lbl}」结构化电子表格与汇总数据（{stem[:36]}）"
    return f"「{parent_lbl}」实验或工程定量数据文件（{name}）"


def _extract_headings_and_keywords(text: str, max_items: int = 3) -> list[str]:
    """Extract clean Markdown/prose headings or meaningful topic phrases from extracted body/preview."""
    if not text:
        return []
    cleaned = recover_latin1_gbk_mojibake(text)
    out: list[str] = []
    for raw_ln in cleaned.splitlines()[:80]:
        ln = raw_ln.strip()
        if not ln:
            continue
        # Strip [p.1] PDF markers, markdown '#', bullets
        ln = re.sub(r"^\[p\.\d+\]\s*", "", ln)
        is_heading = ln.startswith("#")
        ln = re.sub(r"^[#>*\-\+\d\.\)\s]+", "", ln).strip()
        ln = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", ln)
        ln = ln.replace("**", "").replace("__", "").replace("`", "").strip(" —-:：|")
        if len(ln) < 4 or len(ln) > 75:
            continue
        if is_generated_template_summary(ln) or has_recursive_summary_wrap(ln):
            continue
        if any(bad.lower() in ln.lower() for bad in FORBIDDEN_BOILERPLATE_SUBSTRS):
            continue
        if ln.lower().startswith(("import ", "from ", "def ", "class ", "http://", "https://", "origin skill:")):
            continue
        if is_heading or _RE_CJK.search(ln) or len(out) == 0:
            if ln not in out:
                out.append(ln)
                if len(out) >= max_items:
                    break
    return out


def _summarize_code_file(
    norm_rel: str,
    name: str,
    low_ext: str,
    deliverable_role: str,
    body_text: str,
) -> str:
    """Parse Python/MATLAB/C++/LAMMPS docstring, imports, and function names into a vernacular summary."""
    lang_map = {
        ".py": "Python",
        ".m": "MATLAB",
        ".lmp": "LAMMPS 分子动力学",
        ".meam": "MEAM 原子间势参数",
        ".cc": "C++",
        ".cpp": "C++",
        ".c": "C",
        ".h": "C/C++ 头文件",
        ".hpp": "C++ 头文件",
        ".cs": "C#",
        ".java": "Java",
        ".ps1": "PowerShell",
        ".bat": "Windows 批处理",
        ".sh": "Shell",
        ".js": "JavaScript",
        ".mjs": "Node.js",
        ".ts": "TypeScript",
        ".tsx": "React 前端组件",
        ".html": "交互式网页可视化",
        ".ipynb": "Jupyter 交互式计算笔记",
    }
    lang = lang_map.get(low_ext, "代码")
    topic = _detect_alloy_and_topic(norm_rel, name, body_text, project_id=None)
    topic_for = f" {topic} 的" if topic else ""

    if low_ext == ".meam":
        return f"LAMMPS 分子动力学势函数参数文件（{name}）：定义多体嵌入原子势参数"
    if low_ext == ".lmp":
        return f"LAMMPS 分子动力学主输入脚本（{name}）：配置模型构建、势函数加载与模拟步数"
    if low_ext == ".html":
        subj = f" {topic} 的" if topic else "交互式"
        return f"Web 可视化交互页面（{name}）：在浏览器中展示{subj}三维结果或图表"

    # Extract Python module docstring & key libraries
    doc_line = ""
    if body_text:
        m_doc = re.search(r'^\s*(?:"""|\'\'\')([\s\S]{6,260}?)(?:"""|\'\'\')', body_text)
        if m_doc:
            first_doc = m_doc.group(1).strip().splitlines()[0].strip()
            if len(first_doc) >= 6:
                doc_line = first_doc[:58]

    libs: list[str] = []
    low_body = (body_text or "")[:6000].lower()
    for marker, label in (
        ("fastapi", "FastAPI"),
        ("react", "React"),
        ("fipy", "FiPy 有限体积"),
        ("scipy", "SciPy 数值拟合"),
        ("pymupdf", "PyMuPDF"),
        ("fitz", "PyMuPDF"),
        ("h5py", "HDF5 读取"),
        ("tifffile", "TIFF 图像"),
        ("torch", "PyTorch"),
        ("ase", "ASE 原子结构"),
        ("openpyxl", "Excel 读写"),
        ("pandas", "Pandas 表格"),
        ("matplotlib", "Matplotlib 绘图"),
    ):
        if f"import {marker}" in low_body or f"from {marker}" in low_body:
            if label not in libs:
                libs.append(label)
        if len(libs) >= 2:
            break
    lib_hint = f"（基于 {'/'.join(libs)}）" if libs else ""

    low_name = name.lower()
    action = "数据计算与处理"
    if any(k in low_name for k in ("plot", "fig", "draw", "render", "triptych", "chart")):
        action = "科研图表绘制与排版导出"
    elif any(k in low_name for k in ("fit", "invert", "fsa", "calibrate")):
        action = "实验曲线拟合与参数反演"
    elif any(k in low_name for k in ("kmc", "askmc", "sim", "solve", "run_", "sweep")):
        action = "数值模拟运行与参数扫描驱动"
    elif any(k in low_name for k in ("segment", "grain", "intercept")):
        action = "金相显微图像晶界分割与粒径统计"
    elif any(k in low_name for k in ("smartmap", "oipx", "decode", "dump", "bridge")):
        action = "仪器二进制数据解析与提取"
    elif any(k in low_name for k in ("preprocess", "clean", "extract", "export")):
        action = "原始实验数据清洗与格式转换"

    detail = f"（{doc_line}）" if doc_line and _RE_CJK.search(doc_line) else ""
    if deliverable_role == "master_code":
        return f"主线 {lang} 脚本{lib_hint}：负责{topic_for}{action}{detail}，属课题核心可复用代码"
    if deliverable_role in ("ai_process_junk", "version_history") or low_name.startswith(("test_", "debug_", "check_", "tmp_", "inspect_")):
        test_target = f" {topic} " if topic else f"（{Path(name).stem[:28]}）"
        return f"AI 调试/单次验证临时 {lang} 脚本：用于中途测试{test_target}的过程代码，非主线入口，无需优先查看"
    return f"{lang} 辅助处理脚本{lib_hint}：用于{topic_for}{action}{detail}"


import threading
_RAPID_OCR_TLS = threading.local()


def _get_thread_rapid_ocr() -> Any:
    inst = getattr(_RAPID_OCR_TLS, "ocr", None)
    if inst is None:
        from rapidocr_onnxruntime import RapidOCR

        inst = RapidOCR()
        _RAPID_OCR_TLS.ocr = inst
    return inst


def inspect_raster_image_intrinsic(abs_path_str: str, *, run_ocr: bool = True) -> dict[str, Any]:
    """Intrinsic visual + EXIF + RapidOCR classifier for un-instrumented raster images (`R32` #2b).

    Classifies purely from image geometry, EXIF camera tags, pixel statistics, and visible OCR text
    (zero reliance on filename prefixes like `QQ截图*`):
    - `ui_icon`: tiny <= 64x64 sprite/icon
    - `timetable_schedule`: weekday grid (`Monday..Friday` / `Mon..Fri` / `周一..周五`) or course schedule headers
    - `admin_form_or_cert`: administrative form, certificate, transcript, or signature page image
    - `ui_or_software_screenshot`: desktop/mobile app dialog, menu bar, QR tutorial, or chat window
    - `classroom_or_camera_photo`: real-world camera EXIF (`Make`/`Model`/`FocalLength`) or scene photo
    - `schematic_or_flowchart`: block/process flowchart or structural schematic without numeric coordinate axes
    - `scientific_plot`: verified numeric coordinate ticks + physical axis/unit tokens
    - `generic_image`: fallback when no stronger visual class applies
    """
    out: dict[str, Any] = {
        "visual_kind": "generic_image",
        "ocr_text": "",
        "exif_camera": "",
        "has_red_markup": False,
        "width_px": 0,
        "height_px": 0,
    }
    if not abs_path_str:
        return out
    p = Path(abs_path_str)
    if not p.exists() or not p.is_file():
        return out
    try:
        import numpy as np
        from PIL import Image

        with Image.open(p) as im:
            w, h = im.size
            out["width_px"] = int(w)
            out["height_px"] = int(h)
            if w <= 64 and h <= 64:
                out["visual_kind"] = "ui_icon"
                return out

            # 1. Inspect EXIF camera metadata (tags 271=Make, 272=Model, 37386=FocalLength)
            try:
                exif = im.getexif()
                if exif:
                    make = str(exif.get(271) or "").strip("\x00 ").strip()
                    model = str(exif.get(272) or "").strip("\x00 ").strip()
                    focal = exif.get(37386)
                    if make or model or focal:
                        cam = f"{make} {model}".strip()
                        if not any(sc in cam.lower() for sc in ("zeiss", "fei", "thermo", "jeol", "olympus", "oxford")):
                            out["exif_camera"] = cam or "camera"
            except Exception:
                pass

            im_rgb = im.convert("RGB")
            if max(w, h) > 1150:
                sc = 1150.0 / max(w, h)
                im_small = im_rgb.resize((max(1, int(w * sc)), max(1, int(h * sc))))
            else:
                im_small = im_rgb
            arr = np.array(im_small)

            # Check for hand-drawn bright red markup circle/annotation on light background
            r_ch, g_ch, b_ch = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
            red_pixels = int(np.sum((r_ch > 205) & (g_ch < 85) & (b_ch < 85)))
            white_ratio = float(np.mean((r_ch > 232) & (g_ch > 232) & (b_ch > 232)))
            total_px = max(1, arr.shape[0] * arr.shape[1])
            if 0.0004 <= (red_pixels / total_px) <= 0.025 and white_ratio > 0.20:
                out["has_red_markup"] = True

            ocr_txt = ""
            if run_ocr:
                ocr_engine = _get_thread_rapid_ocr()
                res, _ = ocr_engine(arr)
                if res:
                    lines = [str(it[1]).strip() for it in res[:24] if len(it) >= 2 and str(it[1]).strip()]
                    ocr_txt = " | ".join(lines)[:1000]
            out["ocr_text"] = ocr_txt

        low_ocr = ocr_txt.lower()
        weekday_hits = sum(
            1
            for d in (
                "monday", "tuesday", "wednesday", "thursday", "friday",
                "mon ", "tue ", "wed ", "thu ", "fri ",
                "thumorn", "thuaftern", "frimorn", "friaftern", "thursdaydate",
                "周一", "周二", "周三", "周四", "周五", "星期一", "星期二", "星期三",
            )
            if d in f" {low_ocr} "
        )
        if weekday_hits >= 2 or any(
            k in low_ocr
            for k in (
                "choose courses", "graduate courses", "max credit", "academic calendar",
                "study week no", "lab week", "thursdayandfridayrotation", "课程表", "周课表", "选课", "校历",
            )
        ):
            out["visual_kind"] = "timetable_schedule"
        elif any(
            k in low_ocr
            for k in (
                "application form", "student id", "transcript of records", "labor service agreement",
                "advisor's approval", "approval of advisor", "申请表", "成绩单", "在读证明",
            )
        ):
            out["visual_kind"] = "admin_form_or_cert"
        elif any(
            k in low_ocr
            for k in (
                "公众号", "二维码", "安装教程", "使用说明", "input parameters for", "select your diffractometer",
                "best space group", "about exit", "file | erase", "settings",
            )
        ):
            out["visual_kind"] = "ui_or_software_screenshot"
        elif out["exif_camera"] or any(k in low_ocr for k in ("vivo ", "xiaomi", "iphone", "huawei")):
            out["visual_kind"] = "classroom_or_camera_photo"
        elif any(
            k in low_ocr
            for k in (
                "intensity", "normalized", "2θ", "2-theta", "degrees", "temperature", "diffusivity",
                "concentration", "arrhenius", "time (s)", "wavelength", "stress", "strain", "hardness", "arb. units",
            )
        ):
            out["visual_kind"] = "scientific_plot"
        elif any(
            k in low_ocr
            for k in ("preparation of", "pure metal", "cut into", "flowchart", "cu - zn", "diffusioncouples", "diffusion couples")
        ):
            out["visual_kind"] = "schematic_or_flowchart"
        elif white_ratio < 0.12 and not ocr_txt:
            out["visual_kind"] = "classroom_or_camera_photo"
    except Exception:
        pass
    return out


def ensure_image_evidence_cache_table(conn: sqlite3.Connection) -> None:
    """Persist intrinsic image visual/OCR inspection results keyed by `(file_id, source_revision)`."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS image_evidence_cache (
            file_id TEXT PRIMARY KEY,
            source_revision TEXT NOT NULL DEFAULT '',
            visual_kind TEXT NOT NULL DEFAULT '',
            ocr_text TEXT NOT NULL DEFAULT '',
            exif_camera TEXT NOT NULL DEFAULT '',
            has_red_markup INTEGER NOT NULL DEFAULT 0,
            width_px INTEGER NOT NULL DEFAULT 0,
            height_px INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        """
    )


def ocr_image_text_readonly(abs_path_str: str, max_lines: int = 18) -> str:
    """Strictly read-only RapidOCR extraction for screenshots / WeChat / QQ / camera images."""
    if not abs_path_str:
        return ""
    p = Path(abs_path_str)
    if not p.exists() or not p.is_file():
        return ""
    try:
        import numpy as np
        from PIL import Image

        ocr_engine = _get_thread_rapid_ocr()
        with Image.open(p) as im:
            w, h = im.size
            if w < 40 or h < 24:
                return ""
            im_rgb = im.convert("RGB")
            if max(w, h) > 1150:
                scale = 1150.0 / max(w, h)
                im_rgb = im_rgb.resize((int(w * scale), int(h * scale)))
            res, _ = ocr_engine(np.array(im_rgb))
            if not res:
                return ""
            lines = [str(item[1]).strip() for item in res[:max_lines] if len(item) >= 2 and str(item[1]).strip()]
            return " | ".join(lines)[:900]
    except Exception:
        return ""


def _read_clean_pdf_or_gbk_hint_readonly(abs_path_str: str, ext_low: str) -> str:
    """Strictly read-only bounded probe for PDFs, Word (.docx/.doc via docpdf_cache), emails (.eml), and UTF-8/GBK text."""
    if not abs_path_str:
        return ""
    p = Path(abs_path_str)
    if not p.exists() or not p.is_file():
        return ""
    try:
        sz = p.stat().st_size
    except OSError:
        return ""

    if ext_low == ".pdf" and 0 < sz <= 45 * 1024 * 1024:
        try:
            import pymupdf

            with pymupdf.open(str(p)) as doc:
                if getattr(doc, "needs_pass", False):
                    return ""
                pieces: list[str] = []
                for idx in range(min(int(doc.page_count), 2)):
                    txt = (doc.load_page(idx).get_text("text") or "").strip()
                    if txt:
                        pieces.append(txt[:800])
                joined = "\n".join(pieces)
                return recover_latin1_gbk_mojibake(joined)
        except Exception:
            return ""
    elif ext_low in (".docx", ".doc", ".rtf", ".odt") and 0 < sz <= 50 * 1024 * 1024:
        if ext_low == ".docx":
            try:
                import docx

                d = docx.Document(str(p))
                chunks = [pr.text.strip() for pr in d.paragraphs[:20] if pr.text.strip()]
                for tbl in d.tables[:2]:
                    for row in tbl.rows[:5]:
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                        if cells:
                            chunks.append(" / ".join(dict.fromkeys(cells)))
                if chunks:
                    return "\n".join(chunks)[:1400]
            except Exception:
                pass
        try:
            import pymupdf
            from .thumb_engine import ensure_office_doc_pdf_proxy

            proxy = ensure_office_doc_pdf_proxy(p, timeout_sec=15.0)
            if proxy and Path(proxy).exists():
                with pymupdf.open(str(proxy)) as doc:
                    pieces = [(doc.load_page(i).get_text("text") or "").strip()[:800] for i in range(min(int(doc.page_count), 2))]
                    return "\n".join(x for x in pieces if x)[:1400]
        except Exception:
            return ""
    elif ext_low == ".eml" and 0 < sz <= 10 * 1024 * 1024:
        try:
            import email

            msg = email.message_from_bytes(p.read_bytes()[:32768])
            subj = str(msg.get("Subject") or "").strip()
            sender = str(msg.get("From") or "").strip()
            return f"Subject: {subj}\nFrom: {sender}".strip()
        except Exception:
            return ""
    elif ext_low in (".csv", ".txt", ".md") and 0 < sz <= 5 * 1024 * 1024:
        try:
            raw = p.read_bytes()[:8192]
            for enc in ("utf-8-sig", "gb18030"):
                try:
                    return raw.decode(enc)[:1200]
                except UnicodeDecodeError:
                    continue
        except OSError:
            return ""
    return ""


def _plot_format_label(low_ext: str) -> str:
    """Human-readable format label for scientific plot/composite figures."""
    if low_ext in (".tif", ".tiff"):
        return "高清 TIFF"
    if low_ext == ".svg":
        return "矢量 SVG"
    if low_ext == ".pdf":
        return "矢量 PDF"
    return "高清 PNG"


def _describe_publication_plot_detail(norm_low: str, name: str, topic: str) -> str:
    """Translate scientific plot / composite figure filenames & paths into clear vernacular Chinese descriptions."""
    low_name = name.lower()
    stem = Path(name).stem
    hay = f"{norm_low} {low_name}"
    clean_lbl = re.sub(r"[_\-]+", " ", stem).strip()[:42]

    if "arrhenius" in hay:
        return f"阿伦尼乌斯（Arrhenius）拟合与数据对比图（{clean_lbl}）"
    if "triptych" in low_name:
        return f"多子图对比排版三联图（{clean_lbl}）"
    if "xrd" in hay or "gixrd" in hay:
        return f"X 射线衍射（XRD）谱图与特征峰标定组图（{clean_lbl}）"
    if "thermal_fit" in low_name or "thermal" in low_name:
        return f"温升与冷却拟合曲线对比图（{clean_lbl}）"
    prefix_t = f"{topic}" if topic else "数据"
    return f"{prefix_t}定量结果对比与排版组图（{clean_lbl}）"


def _summarize_admin_course_screenshot_or_special(
    *,
    norm_low: str,
    padded: str,
    name: str,
    low_name: str,
    low_ext: str,
    project_id: str | None,
    page_count: int | None,
    clean_body: str,
    stem_clean: str,
    meta: dict[str, Any] | None = None,
    headings: list[str] | None = None,
) -> str | None:
    """Accurate vernacular Chinese summaries for admin forms, calendars, timetables, emails, equipment SOPs, instrument files, and screenshots."""
    hay = f"{norm_low} {low_name} {clean_body[:500]}".lower()
    pc_tag = f"（{int(page_count)} 页 PDF）" if (low_ext == ".pdf" and isinstance(page_count, int) and page_count > 0) else f"（{low_ext.upper().lstrip('.') or '文档'}）"

    # 1. Emails (.eml / .msg)
    if low_ext in (".eml", ".msg"):
        return f"电子往来邮件存档（{name}）：工作或教务沟通邮件记录"

    # 2. Instrument & crystallography project/output files & BibTeX bibliographies
    if low_ext in (".bib", ".ris", ".enw"):
        return f"BibTeX 学术参考文献题录库（{name}）：存储论文引用的期刊标题、作者、年份与 DOI 元数据"
    if low_ext in (".mdi", ".plf", ".pid", ".pks", ".dif"):
        return f"X 射线衍射软件寻峰与物相检索工程过程文件（{name}）"
    if low_ext == ".x_y":
        return f"X 射线衍射（XRD）2θ–强度两列衍射谱测量数据文件（{name}）"
    if low_ext in (".cry", ".aps", ".pic", ".dic", ".ind", ".ord", ".ucp", ".sum"):
        return f"粉末衍射指标化与晶胞参数精修程序输入输出文件（{name}）"
    if low_ext in (".cpr", ".crc"):
        return f"EBSD 晶体取向原始采集工程与二进制索引文件（{name}）"
    if low_ext == ".arff":
        return f"图像分割特征分类训练样本文件（Weka ARFF 格式：{name}）"
    if low_ext == ".gem":
        return f"显微图像采集配套工程参数文件（{name}）"

    # 3. Equipment SOPs & Manuals
    if "/设备/" in padded and low_ext in (".doc", ".docx", ".pdf"):
        return f"仪器设备标准操作规程与维护手册{pc_tag}（{stem_clean[:36]}）"

    # 4. Intrinsic Visual / OCR-Classified Screenshots, Diagrams & Camera Photos
    v_kind = str((meta or {}).get("visual_kind") or "")
    has_red_mark = bool((meta or {}).get("has_red_markup"))
    exif_cam = str((meta or {}).get("exif_camera") or "")
    if v_kind in (
        "timetable_schedule",
        "admin_form_or_cert",
        "ui_or_software_screenshot",
        "classroom_or_camera_photo",
        "schematic_or_flowchart",
    ) or is_screenshot_or_camera_photo(norm_low, padded, low_name, low_ext, project_id, visual_kind=v_kind):
        if "公众号" in hay or "安装教程" in hay or "安装步骤" in low_name:
            return "第三方软件安装包附带的下载或安装说明图片，非项目产出文件"
        if v_kind == "timetable_schedule" or any(
            k in hay for k in ("choose courses", "monday | tuesday", "mon | tue", "课程表", "周课表")
        ):
            mark_note = "（含重点标注）" if has_red_mark else ""
            return f"排课或日程安排屏幕截图{mark_note}（{name}）"
        if v_kind == "ui_or_software_screenshot":
            ocr_hint = clean_body.split("|")[0].strip()[:32] if clean_body else stem_clean[:28]
            return f"软件操作界面屏幕截图（{ocr_hint}）：记录参数配置窗口或工具运行状态"
        if v_kind == "admin_form_or_cert":
            ocr_hint = clean_body.split("|")[0].strip()[:32] if clean_body else stem_clean[:28]
            return f"表格、证明或通知页面截图/照片（{ocr_hint}）"
        if v_kind == "schematic_or_flowchart":
            ocr_hint = clean_body.split("|")[0].strip()[:32] if clean_body else stem_clean[:28]
            return f"原理示意或工艺流程框图（{ocr_hint}）"
        if v_kind == "classroom_or_camera_photo" or exif_cam or low_name.startswith(("img_", "dsc", "weixin image", "微信图片")):
            if clean_body and len(clean_body) >= 12:
                ocr_lead = "、".join(seg.strip()[:22] for seg in clean_body.split("|")[:2] if seg.strip())
                if ocr_lead:
                    return f"现场实拍照片（文字内容：{ocr_lead}）"
            return f"现场装置、样品外观或记录实拍照片（{name}）"
        ocr_tail = f"（画面文字：{clean_body.split('|')[0].strip()[:28]}）" if clean_body else ""
        return f"屏幕截图或参考图片（{name}）{ocr_tail}"

    # 5. Academic-Admin Forms, Calendars & Timetables
    if is_academic_admin_or_schedule_artifact(norm_low, padded, low_name, low_ext, content_hint=clean_body):
        if "academic calendar" in hay or "校历" in hay or "study week no" in hay:
            return f"学年校历（Academic Calendar）{pc_tag}：标明学期周次、节假日与考试安排"
        if any(k in hay for k in ("time table", "timetable", "schedule", "课表")):
            return f"学期开课目录与排课时间安排表{pc_tag}"
        lead_h = f"（{headings[0][:38]}）" if headings else ""
        return f"行政与教务备案材料{pc_tag}：{stem_clean[:42]}{lead_h}"

    return None


# ---------------------------------------------------------------------------
# Main Deterministic Vernacular Chinese Summary Generator (All 78,247 Files)
# ---------------------------------------------------------------------------

def synthesize_human_summary(
    *,
    rel_path: str,
    name: str,
    ext: str,
    size_bytes: int = 0,
    page_count: int | None = None,
    project_id: str | None = None,
    archetype: str = "other",
    modality: str = "doc",
    verification_tier: str = "canonical",
    deliverable_role: str = "raw_experimental",
    existing_abstract: str = "",
    body_or_preview: str = "",
    metadata: dict[str, Any] | None = None,
    abs_path: str = "",
    already_not_excluded: bool = False,
) -> str:
    """Produce a clear, specific vernacular Chinese 1-sentence human summary ('人话一句话总结')."""
    norm = rel_path.replace("\\", "/").strip("/")
    norm_low = norm.lower()
    padded = f"/{norm_low}/"
    low_name = name.lower()
    low_ext = ext.lower()
    meta = metadata or {}

    # 0. Privacy guard: NEVER summarize excluded files
    if verification_tier == "excluded" or deliverable_role == "excluded" or (not already_not_excluded and is_privacy_excluded(norm_low)[0]):
        return ""

    # 1. Exact landmark ground-truth lookup (from optional local taxonomy profile)
    for sub_p, landmark_zh in _get_landmark_relpath_summaries():
        if norm_low == sub_p or norm_low.endswith("/" + sub_p):
            return landmark_zh
    if deliverable_role not in ("version_history", "vendored_env") and "/histories/" not in padded and "/backups/" not in padded:
        lm_base = _get_landmark_basename_summaries()
        if low_name in lm_base:
            return lm_base[low_name]

    # Clean up body/preview & existing abstract (fix any Latin-1/GBK mojibake first, and NEVER echo prior generated templates!)
    clean_body = recover_latin1_gbk_mojibake(body_or_preview or "")
    if is_generated_template_summary(clean_body) or has_recursive_summary_wrap(clean_body):
        clean_body = ""
    raw_prev_abs = recover_latin1_gbk_mojibake(existing_abstract or "")
    clean_prev_abs = "" if (is_generated_template_summary(raw_prev_abs) or has_recursive_summary_wrap(raw_prev_abs)) else raw_prev_abs

    need_disk_probe = (
        has_mojibake(existing_abstract)
        or (
            not clean_body
            and (
                deliverable_role in ("submitted_final", "core_deliverable", "workspace_guide")
                or is_academic_admin_or_schedule_artifact(norm_low, padded, low_name, low_ext)
                or "/设备/" in padded
            )
        )
    )
    if need_disk_probe and abs_path:
        probed = _read_clean_pdf_or_gbk_hint_readonly(abs_path, low_ext)
        if probed:
            clean_body = probed
    elif not clean_body and abs_path and is_screenshot_or_camera_photo(norm_low, padded, low_name, low_ext, project_id):
        if any(k in low_name for k in ("截图", "qq图片", "screenshot", "snipaste", "picture")):
            ocr_txt = ocr_image_text_readonly(abs_path)
            if ocr_txt:
                clean_body = ocr_txt

    topic = _detect_alloy_and_topic(norm_low, name, f"{clean_prev_abs} {clean_body[:500]}", project_id=project_id)
    # CRITICAL ANTI-DOUBLE-WRAP INVARIANT: Extract headings ONLY from genuine `clean_body`, NEVER from `existing_abstract`!
    headings = _extract_headings_and_keywords(clean_body, max_items=3)
    stem_clean = re.sub(r"[_\-]+", " ", Path(name).stem).strip()

    # 2. Vendored / Open-Source / Environment / Weight / Installer files
    if deliverable_role == "vendored_env":
        pkg_desc = _detect_vendored_pkg_name(norm_low, low_name, low_ext)
        return f"第三方开源库与环境文件（{pkg_desc}），非个人科研产出文档，无需点开"

    # 2b. Scanned personal handwritten signature image (never classify or summarize as Zeiss SEM!)
    if "signature" in low_name and low_ext in (".tif", ".tiff", ".png", ".jpg", ".jpeg"):
        return "个人英文手写签名扫描图（TIFF）：用于研究生教务申请表或学位论文审批页电子签署留存"

    # 2c. First-class Academic-Admin Forms, Timetables, Emails, Lab Equipment SOPs, Instrument Project Files & Screenshots
    special_zh = _summarize_admin_course_screenshot_or_special(
        norm_low=norm_low,
        padded=padded,
        name=name,
        low_name=low_name,
        low_ext=low_ext,
        project_id=project_id,
        page_count=page_count,
        clean_body=clean_body,
        stem_clean=stem_clean,
        meta=meta,
        headings=headings,
    )
    if special_zh:
        return _sanitize_against_double_wrap(special_zh)

    # 3. Syncthing conflict copies & Superseded Historical Versions
    if ".sync-conflict-" in low_name:
        return f"Syncthing 同步冲突残留副本（{stem_clean[:36]}）：多端同步产生的冗余冲突文件，核对最新定稿后可忽略"

    if deliverable_role == "version_history" or verification_tier == "superseded":
        if archetype == "plot_figure" or is_scientific_plot_or_figure_asset(norm_low, padded, low_name, low_ext):
            fmt_lbl = _plot_format_label(low_ext)
            plot_desc = _describe_publication_plot_detail(norm_low, name, topic)
            return f"排版对比组图历史迭代版（{fmt_lbl}）：{plot_desc}（早期版式或字号调整中间稿，已有新版定稿）"
        if low_ext in (".zip", ".7z", ".rar", ".tar", ".gz"):
            sz_mb = size_bytes / (1024 * 1024)
            sz_str = f"{sz_mb / 1024:.1f} GiB" if sz_mb >= 1024 else f"{sz_mb:.1f} MiB"
            return f"历史目录打包备份归档（{name}，{sz_str}）：阶段性打包留存快照，常规查阅直接看解压后的工作目录即可"
        about_t = f"关于{topic}的早期版本" if topic else "阶段性编辑留存的早期版本"
        return f"历史迭代旧版或备份副本（{stem_clean[:38]}）：{about_t}，已被更新定稿替代"

    # 4. Workspace Guides (README.md / AGENTS.md)
    if deliverable_role == "workspace_guide" or low_name.startswith("readme") or low_name == "agents.md":
        pts = "、".join(h[:24] for h in headings[:2])
        pts_clause = f"（重点涵盖：{pts}）" if pts else ""
        parent_hint = Path(norm).parent.name or "当前目录"
        topic_seg = f"{topic}" if topic else "关键文件、"
        return f"工作目录说明 README：说明了「{parent_hint}」文件夹的目录结构、{topic_seg}数据/脚本入口与运行规范{pts_clause}，进目录建议先看"

    # 5. AI Process Junk vs Useful AI Drafts (Brutally Honest!)
    if deliverable_role == "ai_process_junk":
        if any(k in padded for k in ("/docx_media/", "/docx_imgs/", "/ppt_media/", "/embedded_media/", "/word/media/", "/source_ppt_review", "/manuscript_review/", "/aztec_ui_refs/")):
            return "从 Word/PPT/手册文档拆包导出的内嵌插图缓存：排版或检索核查时自动解包的冗余图片副本，直接查看原文档即可"
        if "_ppt169_" in padded:
            return f"纯 AI 自动做 PPT 过程缓存文件（{name}）：生成幻灯片中途拆分的单页排版/配图素材，直接看最终导出的 PPTX 即可"
        if archetype == "qa_render" or any(
            k in padded
            for k in (
                "/docx_render_check/", "/qa_audit", "/qa_render/", "/qa_report", "/codex_preview_export/",
                "/aging_quiz_versions/", "/diff_pages/", "/a_render/", "/b_render/", "/reference_render/",
                "/final_lo_render", "/figcheck/", "_svpj_inspect",
            )
        ):
            return "纯 AI 排版渲染自检垃圾图：Agent 检查文档/幻灯片页面版式时导出的临时截图，无科研内容增量，无需点开"
        if re.match(r"^\d{1,3}\.", low_name) or low_name in ("新建 ppt 演示文稿.pptx",):
            hint = headings[0][:26] if headings else topic
            hint_clause = f"（涉及{hint}）" if hint else ""
            return f"纯临时随手测试草稿（{name}）：未正式命名的一次性试验片段{hint_clause}，已被正式文件替代，无需点开"
        if "markdown" in low_name and "说话人" in clean_body:
            return "原始录音自动转写流水账草稿：未经人工提炼的多人讨论语音转文字粗稿，仅作原始对话回溯备查"
        return f"纯 AI 过程垃圾（{stem_clean[:32]}）：多轮对话中途生成的临时拼接、提取或调试废稿，已被后续定稿吸收，无需点开"

    if deliverable_role == "ai_useful_draft" or verification_tier == "ai_draft":
        pts = headings[0][:34] if headings else stem_clean[:34]
        t_for = f"针对{topic}" if topic else ""
        t_of = f"{topic}的" if topic else ""
        t_around = f"围绕{topic}" if topic else ""
        if any(k in low_name for k in ("review", "审查", "核查", "audit")):
            return f"有用 AI 审稿/核查草稿：{t_for}整理的「{pts}」问题排查与修改建议，修订正文或复盘细节时可参考"
        if any(k in low_name for k in ("plan", "outline", "blueprint", "大纲", "方案")):
            return f"有用 AI 方案/写作规划草稿：梳理了{t_of}「{pts}」实施框架与推导步骤，动笔或改代码前可速览"
        if "study_card" in low_name or "report" in low_name or "summary" in low_name:
            return f"AI 阶段性模拟/分析小结草稿：记录了{t_of}单组算例（{pts}）的指标输出与诊断，查具体算例参数时可看"
        return f"AI 辅助调研与推导过程笔记：{t_around}整理「{pts}」的中间分析记录，非最终定稿但有参考价值"

    # 6. Code & Master Models (.py / .mph / .sldasm / .step / .lmp / .meam)
    if modality == "code" or low_ext in (".py", ".m", ".lmp", ".meam", ".cc", ".cpp", ".c", ".h", ".cs", ".java", ".ps1", ".bat", ".sh", ".html", ".ipynb"):
        if low_ext in (".json", ".yaml", ".yml", ".toml", ".ini", ".xml", ".cfg"):
            cfg_t = f"{topic}的" if topic else f"「{Path(norm).parent.name or stem_clean[:24]}」的"
            return f"运行参数与元数据配置文件（{name}）：记录{cfg_t}参数设置或导出清单"
        return _summarize_code_file(norm_low, name, low_ext, deliverable_role, clean_body)

    if archetype == "model_cad" or low_ext in (".mph", ".sldasm", ".sldprt", ".step", ".stp", ".opju", ".oggu", ".cif"):
        t_of = f"{topic}的" if topic else ""
        if low_ext in (".opju", ".oggu"):
            return f"Origin 科研绘图与数据拟合主工程（{stem_clean}）：保存{t_of}可编辑实验数据表与成图样式"
        if low_ext == ".mph":
            return f"COMSOL 多物理场有限元主模型（{stem_clean}.mph）：求解{t_of}三维/二维几何、边界条件与耦合场设置"
        if low_ext in (".sldasm", ".step", ".stp"):
            role_tag = "核心三维总装模型" if deliverable_role == "master_code" else "三维机械几何交换模型"
            return f"SolidWorks {role_tag}（{name}）：用于{t_of}电极夹具、样品台与导电接触结构装配图"
        if low_ext == ".sldprt":
            return f"SolidWorks 单个零件三维模型（{stem_clean}）：夹具/样品台子零件图，看整体结构请打开顶层 .SLDASM 总装文件"
        if low_ext == ".cif":
            return f"晶体原子结构文件（{name}）：供{topic + ' ' if topic else ''}晶体学标定或原子模拟使用的晶胞坐标输入"

    # 7. Curated Publication Figures vs Scientific Plot TIFF/SVGs vs Raw Micrographs
    if deliverable_role == "curated_figure":
        fmt = _plot_format_label(low_ext)
        plot_desc = _describe_publication_plot_detail(norm_low, name, topic)
        return f"论文排版对比组图（{fmt}）：{plot_desc}"

    # Defensive guard: check publication/scientific plot markers BEFORE raw SEM/TEM `.tiff` fallback!
    if low_ext in (".tif", ".tiff", ".svg") and (
        archetype == "plot_figure" or is_scientific_plot_or_figure_asset(norm_low, padded, low_name, low_ext)
    ):
        fmt = _plot_format_label(low_ext)
        plot_desc = _describe_publication_plot_detail(norm_low, name, topic)
        return f"科研分析单组曲线/矢量图（{fmt}）：{plot_desc}"

    if archetype == "micrograph_raw" or (deliverable_role == "raw_experimental" and low_ext in (".tif", ".tiff", ".emd", ".h5oina", ".oipx", ".dm3", ".dm4", ".dm5", ".jpg", ".jpeg", ".png", ".bmp")):
        spec_t = f"{topic}样品" if topic else "实验样品"
        if low_ext == ".emd":
            sig = "HAADF-STEM / HRTEM 纳米与原子尺度" if any(k in low_name for k in ("haadf", "stem", "hrtem", "fft")) else "透射电镜（TEM/STEM）与能谱"
            return f"Talos F200X 透射电镜原始采集文件（.emd）：{spec_t}的 {sig} 原始多通道显微数据集"
        if low_ext == ".h5oina":
            return f"牛津仪器 EBSD 晶体取向原始采集数据（.h5oina）：{spec_t}表面的菊池花样标定与晶粒取向分布原件"
        if low_ext == ".oipx":
            return f"牛津仪器 AZtec 扫描电镜能谱工程原件（.oipx）：汇总{spec_t}多个微区视场的电镜图像与 EDS 元素分布总工程"
        if "/晶相显微镜/" in padded or "/03_om_etching_images/" in padded or "dir_overlay" in low_name:
            mag = ""
            m_mag = re.search(r"\b(\d{1,3}\s*[xX])\b", f"{norm} {name}")
            if m_mag:
                mag = f"（{m_mag.group(1).upper()} 倍率）"
            return f"Olympus 金相显微镜（OM）原始显微照片{mag}：记录{spec_t}腐蚀后晶界形貌、涂层厚度或再结晶组织原图"
        if (
            "/fib" in padded
            or "tem" in padded
            or any(k in low_name for k in ("haadf", "ceta", "fft", "bf-s", "df-s", "-net."))
        ):
            return f"FIB / 透射电镜显微图像（{name}）：{spec_t}截面、STEM 元素分布或 FFT 衍射记录"
        sig_tag = "背散射电子（BSD/BSE）成分衬度" if any(k in low_name for k in ("bsd", "bse", "bsed")) else ("二次电子（SE）表面形貌" if "se" in low_name else "微观组织与界面")
        return f"扫描电镜（SEM）原始显微图像（{name}）：采集{spec_t}的{sig_tag}原始视场照片"

    # 7b. ALL Tabular / Spectrum / Non-Text Experimental & Simulation Data (.csv, .xlsx, .xls, .dat, .raw, .jip, .xy, data .txt)
    # STRICT ADDENDUM #116: State ONLY "金属样品 · 测量/计算方法与关键工艺参数" — ZERO row counts, column dumps, sheet lists, or [min, max]!
    is_tabular_or_spectrum = (
        low_ext in (".csv", ".xlsx", ".xls", ".ods", ".dat", ".raw", ".jip", ".xy", ".prn")
        or (low_ext == ".txt" and deliverable_role in ("raw_experimental", "raw_simulation"))
    )
    if is_tabular_or_spectrum:
        return _summarize_tabular_and_spectrum_data(
            norm_low=norm_low,
            padded=padded,
            name=name,
            low_ext=low_ext,
            project_id=project_id,
            deliverable_role=deliverable_role,
        )

    # 8. Auto-Exported AZtec Word Reports & Remaining Raw Experimental Files (NEVER fall through to '外部参考文献/技术资料'!)
    if deliverable_role == "raw_experimental":
        if low_ext in (".docx", ".doc") and re.match(r"^project\s*\d+_site\s*\d+", low_name):
            site_m = re.search(r"(site\s*\d+)", low_name, re.IGNORECASE)
            site_str = site_m.group(1) if site_m else "单视场"
            spec_p = f"{topic}样品" if topic else "电镜分析样品"
            return f"{spec_p} ({site_str}) · 牛津 AZtec 自动导出的 SEM-EDS 微区形貌与元素成分站点报告"
        exp_t = f"{topic} · " if topic else ""
        return _sanitize_against_double_wrap(f"{exp_t}仪器采集或实验分析原始附属文件（{name}）")

    # 9. Bulk Simulation Outputs & Intermediate Analysis Plots (only call verified simulation files '数值模拟')
    if deliverable_role == "raw_simulation":
        t_pref = f"{topic} · " if topic else ""
        has_sim_evidence = any(
            sd in f"{padded} {low_name}"
            for sd in (
                "/comsol/",
                "/simulations/",
                "sweep",
                "param_scan",
                "coupled_field",
                "fvm",
                "fem",
                "kmc",
                "lammps",
            )
        )
        if low_ext in (".png", ".pdf", ".jpg", ".jpeg", ".svg", ".emf", ".bmp", ".webp"):
            if has_sim_evidence:
                return f"{t_pref}数值模拟单组算例输出曲线或场分布子图（{stem_clean[:36]}）"
            if "/solidworks/" in padded or "/cad/" in padded:
                return f"三维装配/草图与工艺流程可视化渲染预览图（{stem_clean[:36]}）"
            return f"{t_pref}数据处理与脚本分析导出的中间图表（{stem_clean[:36]}）"
        if has_sim_evidence:
            return f"{t_pref}数值模拟单次算例中间输出文件（{name}）"
        return f"{t_pref}数据处理过程生成的中间结果文件（{name}）"

    # 10. Presentations (.pptx / .ppt)
    if modality == "slide" or low_ext in (".pptx", ".ppt"):
        sc = page_count or meta.get("slide_count")
        p_tag = f"（共 {int(sc)} 页）" if isinstance(sc, int) and sc > 0 else ""
        pts = "；".join(h[:22] for h in headings[:2])
        pts_note = f"，涵盖{pts}" if pts else ""
        if "/组会/" in padded or "/meetings/" in padded:
            subj = f"围绕{topic}整理的" if topic else "团队"
            return _sanitize_against_double_wrap(f"阶段性例会汇报 PPT{p_tag}：{subj}进展与专题讨论幻灯片{pts_note}")
        if "/设备/" in padded:
            return _sanitize_against_double_wrap(f"仪器设备原理与操作培训 PPT{p_tag}：讲解{stem_clean}操作与参数规范{pts_note}")
        t_of = f"{topic}的" if topic else f"《{stem_clean[:30]}》的"
        return _sanitize_against_double_wrap(f"项目阶段汇报与结果整理 PPT{p_tag}：汇总{t_of}关键图表与分析结论{pts_note}")

    # 12. External Reference Literature, Textbooks & General Reference Docs
    if deliverable_role == "reference_literature":
        pc_note = f"（{int(page_count)} 页 PDF）" if isinstance(page_count, int) and page_count > 1 else f"（{low_ext.upper().lstrip('.')}）"
        title_hint = headings[0][:48] if headings else stem_clean[:48]
        low_body_chk = clean_body[:900].lower()
        if size_bytes >= 15 * 1024 * 1024 and low_ext == ".pdf":
            for_t = f"供查阅{topic}基础理论与手册数据" if topic else "供查阅学科基础理论与工程手册数据"
            return _sanitize_against_double_wrap(f"专业教材/工具书参考资料{pc_note}：《{title_hint}》，{for_t}")
        has_paper_signal = (
            low_ext == ".pdf"
            and (
                any(k in padded for k in ("/articles/", "/references/", "/literature/", "/文献/", "/papers/", "/paper/"))
                or any(k in low_body_chk for k in ("doi.org/", "doi:", "elsevier", "springer", "wiley", "journal of", "physical review", "abstract"))
                or re.match(r"^(?:[a-z]+\d{4}|1-s2\.0-|s\d{5}-)", low_name) is not None
            )
        )
        if has_paper_signal:
            t_note = f"（主题：{topic}）" if topic else ""
            return _sanitize_against_double_wrap(f"外部学术参考文献{pc_note}：《{title_hint}》{t_note}")
        return _sanitize_against_double_wrap(f"参考文档与资料{pc_note}：{title_hint}")

    # 13. Submitted Finals & Core Deliverables (PDF / DOCX / MD)
    pc_tag = f"（{int(page_count)} 页 PDF）" if (low_ext == ".pdf" and isinstance(page_count, int) and page_count > 0) else f"（{low_ext.upper().lstrip('.') or '文档'}）"
    lead_hint = f"：{headings[0][:42]}" if headings else ""
    if deliverable_role == "submitted_final":
        return _sanitize_against_double_wrap(f"正式签署/提交归档文件{pc_tag}：{stem_clean}官方核定定稿{lead_hint}")
    t_clause = f"阐述{topic}的" if topic else "记录"
    return _sanitize_against_double_wrap(f"项目文档/技术报告{pc_tag}：{t_clause}核心分析与结论（{stem_clean[:34]}）{lead_hint}")


# ---------------------------------------------------------------------------
# Persistent Cache & Live DeepSeek Flash Batch Polishing (~350-400 Top Docs)
# ---------------------------------------------------------------------------

def ensure_files_summary_columns(conn: sqlite3.Connection) -> None:
    """Idempotently ensure `files.human_summary`, `files.deliverable_role`, and `files.version_group_id` exist."""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info('files');").fetchall()}
    if "human_summary" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN human_summary TEXT NOT NULL DEFAULT '';")
    if "deliverable_role" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN deliverable_role TEXT NOT NULL DEFAULT '';")
    if "version_group_id" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN version_group_id TEXT NOT NULL DEFAULT '';")
    ensure_image_evidence_cache_table(conn)


def ensure_human_summary_cache_table(conn: sqlite3.Connection) -> None:
    """Create persistent SQLite cache table so LLM-polished summaries survive all future re-scans."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS human_summary_cache (
            file_id TEXT PRIMARY KEY,
            source_revision TEXT NOT NULL DEFAULT '',
            rel_path TEXT NOT NULL DEFAULT '',
            summary_zh TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT 'deepseek-flash',
            updated_at TEXT NOT NULL
        );
        """
    )


def load_disk_summary_cache(cache_path: Path | None = None) -> dict[str, dict[str, str]]:
    """Load `%LOCALAPPDATA%\\ResearchAtlas\\human-summary-cache.json` (`{file_id: {source_revision, rel_path, summary_zh, model, updated_at}}`)."""
    target = cache_path or HUMAN_SUMMARY_CACHE_PATH
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict) and v.get("summary_zh")}
    except Exception:
        pass
    return {}


def save_disk_summary_cache(cache: dict[str, dict[str, str]], cache_path: Path | None = None) -> Path:
    """Atomically persist `human-summary-cache.json` under `%LOCALAPPDATA%\\ResearchAtlas\\`."""
    target = cache_path or HUMAN_SUMMARY_CACHE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def _parse_llm_json_map(raw_content: str) -> dict[str, str]:
    """Robustly parse `{"summaries": {"0": "...", ...}}` even if wrapped in ```json fences."""
    if not raw_content:
        return {}
    txt = raw_content.strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    snippet = txt[start : end + 1]
    snippet = re.sub(r",\s*([}\]])", r"\1", snippet)
    try:
        obj = json.loads(snippet)
    except Exception:
        return {}
    if not isinstance(obj, dict):
        return {}
    inner = obj.get("summaries") if isinstance(obj.get("summaries"), dict) else obj
    out: dict[str, str] = {}
    if isinstance(inner, dict):
        for k, v in inner.items():
            if isinstance(v, str) and v.strip():
                out[str(k).strip()] = _RE_WS.sub(" ", v.strip()).strip("\"'")
    return out


def select_top_candidates_for_llm_polish(
    conn: sqlite3.Connection,
    *,
    target_total: int = 380,
) -> list[dict[str, Any]]:
    """Select top visible READMEs, Markdown drafts, Word/PDF/PPTX docs, emails, OCR'd screenshots, and master scripts across all projects."""
    ensure_image_evidence_cache_table(conn)
    rows = conn.execute(
        """
        SELECT f.id, f.project_id, f.rel_path, f.name, f.ext, f.size_bytes,
               f.verification_tier, f.verify_weight, f.is_canonical, f.source_revision,
               f.one_line_abstract, f.extracted_text_preview, f.metadata_json,
               COALESCE(sd.body, '') AS fts_body,
               COALESCE(iec.ocr_text, '') AS img_ocr,
               COALESCE(iec.visual_kind, '') AS img_vkind,
               COALESCE(p.name, '') AS project_name
        FROM files f
        LEFT JOIN search_docs sd ON sd.entity_kind = 'file' AND sd.entity_id = f.id
        LEFT JOIN image_evidence_cache iec ON iec.file_id = f.id
        LEFT JOIN projects p ON p.id = f.project_id
        WHERE f.is_excluded = 0
          AND f.project_id IS NOT NULL
          AND f.ext IN ('.md', '.docx', '.doc', '.rtf', '.odt', '.pdf', '.pptx', '.ppt', '.py', '.txt', '.eml', '.png', '.jpg', '.jpeg')
          AND f.size_bytes > 40
        ORDER BY f.is_canonical DESC, f.verify_weight DESC, f.mtime_ns DESC;
        """
    ).fetchall()

    lm_base = _get_landmark_basename_summaries()
    lm_rels = _get_landmark_relpath_summaries()
    by_proj: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        rel = str(r["rel_path"] or "")
        low_rel = rel.lower()
        low_name = str(r["name"] or "").lower()
        ext_low = str(r["ext"] or "").lower()
        if is_privacy_excluded(low_rel)[0]:
            continue
        # Skip landmark exact basenames that already have hand-crafted authoritative summaries
        if low_name in lm_base or any(
            low_rel == sp or low_rel.endswith("/" + sp) for sp, _ in lm_rels
        ):
            continue
        try:
            meta = json.loads(str(r["metadata_json"] or "{}"))
        except Exception:
            meta = {}
        role = str(meta.get("deliverable_role") or "")
        if role in ("vendored_env", "raw_simulation", "raw_experimental", "excluded"):
            continue
        # For raster images, ONLY include genuine screenshots/schedules/diagrams with extracted OCR text!
        img_ocr = str(r["img_ocr"] or "")
        img_vkind = str(r["img_vkind"] or "")
        if ext_low in (".png", ".jpg", ".jpeg"):
            if not img_ocr or img_vkind in ("", "scientific_plot", "ui_icon"):
                continue
        # Skip pure QA render checks or deep duplicate histories beyond representative samples
        if any(
            k in f"/{low_rel}/"
            for k in (
                "/docx_render_check/", "/final_lo_render", "/qa_render/", "/icons/tabler-",
                "_ppt169_",
            )
        ):
            continue

        raw_body = str(r["fts_body"] or r["extracted_text_preview"] or img_ocr or "")
        if _is_already_generated_summary(raw_body):
            raw_body = ""
        snippet = redact_for_llm(recover_latin1_gbk_mojibake(raw_body), max_chars=520)
        if not snippet and ext_low not in (".pptx", ".ppt"):
            continue

        # Priority score for LLM polishing: READMEs, academic-admin/timetables/OCR screenshots, core deliverables, & useful AI drafts first!
        prio = float(r["verify_weight"] or 0.5)
        if low_name.startswith("readme") or role == "workspace_guide":
            prio += 2.0
        elif img_ocr and ext_low in (".png", ".jpg", ".jpeg"):
            prio += 1.75
        elif role in ("submitted_final", "core_deliverable"):
            prio += 1.6
        elif role == "ai_useful_draft":
            prio += 1.4
        elif role == "master_code" and ext_low == ".py":
            prio += 1.1
        elif role == "ai_process_junk" and ext_low in (".md", ".docx", ".txt"):
            prio += 0.8
        elif role == "reference_literature":
            prio += 0.55

        pid = str(r["project_id"])
        by_proj.setdefault(pid, []).append(
            {
                "file_id": str(r["id"]),
                "project_id": pid,
                "project_name": str(r["project_name"] or pid),
                "rel_path": rel,
                "name": str(r["name"]),
                "ext": ext_low,
                "size_bytes": int(r["size_bytes"] or 0),
                "deliverable_role": role,
                "verification_tier": str(r["verification_tier"] or ""),
                "source_revision": str(r["source_revision"] or ""),
                "snippet": snippet,
                "prio": prio,
            }
        )

    for pid in by_proj:
        by_proj[pid].sort(key=lambda x: x["prio"], reverse=True)

    # Round-robin pick across all projects so every project gets thorough coverage
    picked: list[dict[str, Any]] = []
    proj_keys = sorted(by_proj.keys())
    idx = 0
    while len(picked) < target_total:
        added_in_round = 0
        for pid in proj_keys:
            bucket = by_proj[pid]
            proj_cap = 42
            if idx < len(bucket) and idx < proj_cap:
                picked.append(bucket[idx])
                added_in_round += 1
                if len(picked) >= target_total:
                    break
        if added_in_round == 0:
            break
        idx += 1

    return picked


def _polish_one_batch_deepseek(
    batch: list[dict[str, Any]],
    *,
    api_key: str,
    base_url: str,
    model: str,
    timeout_s: float = 30.0,
) -> dict[str, str]:
    """Call DeepSeek Flash (`thinking: disabled`) on a batch of <=20 items and return `{file_id: summary_zh}`."""
    from openai import OpenAI

    items_payload = []
    for i, item in enumerate(batch):
        items_payload.append(
            {
                "idx": str(i),
                "project": item["project_name"][:48],
                "rel_path": item["rel_path"],
                "role_hint": item["deliverable_role"],
                "size_kb": round(item["size_bytes"] / 1024.0, 1),
                "content_snippet": item["snippet"][:460],
            }
        )

    sys_prompt = (
        "仅根据提取到的文档正文/表格表头/图片OCR文字与目录上下文，用一句平实中文（24～74个汉字）概括该文件的真实内容与用途；"
        "严禁在无证据时套用材料科学、金属样品或数值模拟话术！\n"
        "【硬性核验准则】：\n"
        "1. 绝对禁止输出“材料科学课题实验与计算”、“金属材料实验样品”等兜底假词；无模拟求解器证据的图片绝不可写成“参数扫描生成的单组模拟过程子图”！\n"
        "2. 按真实证据如实定性：\n"
        "   - 教务/行政申请表格、在读证明、成绩单、劳务协议、往来邮件：直接点明是什么表格/公函、涉及什么事务。\n"
        "   - 课表、校历与选课截图：Academic Calendar 必须明确写出“校历”（如“研究生院 2025–2026 学年校历（Academic Calendar）…”）；排课表/选课截图根据 OCR 星期列/课程代码点明是哪学期的选课界面、实验轮转日程表或周课表截图。\n"
        "   - 课程讲义、软件作业、期末报告或助教批改样本：点明具体课程主题与文件性质（区分本人课程报告与助教批改的学生报告）。\n"
        "   - 软件界面截图、流程图或现场实拍照片：如实概括 OCR 文字对应的软件窗口、实验流程框图或课堂/实验实拍内容。\n"
        "   - 设备手册与采购清单：点明具体仪器 SOP 或耗材清单。\n"
        "   - 学术文献与教材：点明论文或教材的具体研究主题。\n"
        "   - 具备明确证据的科研数据、模拟、代码或论文手稿：仅在路径/正文确有具体合金、表征或求解器证据时写出对应体系与方法；AI 临时废稿直说“纯 AI 过程垃圾……无需点开”。\n"
        "3. 不要复读英文文件名，不要嵌套包裹已有摘要。严格只输出 JSON：{\"summaries\": {\"0\": \"...\", \"1\": \"...\"}}。"
    )

    user_prompt = json.dumps({"files": items_payload}, ensure_ascii=False)

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s)
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=2200,
        temperature=0.15,
        extra_body={"thinking": {"type": "disabled"}},
    )
    content = (resp.choices[0].message.content or "").strip()
    parsed = _parse_llm_json_map(content)

    out: dict[str, str] = {}
    for i, item in enumerate(batch):
        cand = parsed.get(str(i), "").strip()
        if cand and 14 <= len(cand) <= 165 and not is_low_quality_summary(cand, item["name"]):
            out[item["file_id"]] = cand
    return out


def batch_polish_summaries_deepseek(
    candidates: list[dict[str, Any]],
    *,
    existing_cache: dict[str, dict[str, str]] | None = None,
    batch_size: int = 20,
    max_workers: int = 6,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """Polish candidate summaries via live `deepseek-flash` (`thinking: disabled`) with disk caching."""
    t0 = time.perf_counter()
    cache = dict(existing_cache) if existing_cache is not None else load_disk_summary_cache(cache_path)

    to_fetch: list[dict[str, Any]] = []
    cache_hits = 0
    for c in candidates:
        fid = c["file_id"]
        prev = cache.get(fid)
        if (
            prev
            and prev.get("source_revision") == c["source_revision"]
            and prev.get("summary_zh")
            and not is_low_quality_summary(prev["summary_zh"], c["name"])
        ):
            cache_hits += 1
        else:
            to_fetch.append(c)

    s = load_settings()
    ds_enabled_fn = getattr(_cfg, "is_optional_module_enabled", None)
    deepseek_on = bool(ds_enabled_fn("deepseek", s)) if callable(ds_enabled_fn) else False
    if not deepseek_on:
        return {
            "candidates": len(candidates),
            "cache_hits": cache_hits,
            "newly_polished": 0,
            "failed_batches": 0,
            "skipped_reason": "deepseek_module_disabled",
            "cache": cache,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    api_key = get_deepseek_api_key()
    base_url = str(s.get("deepseek_base_url") or "https://api.deepseek.com").strip()
    model = "deepseek-flash"

    if not to_fetch or not api_key or bool(s.get("offline_mode", False)):
        return {
            "candidates": len(candidates),
            "cache_hits": cache_hits,
            "newly_polished": 0,
            "failed_batches": 0,
            "skipped_reason": None if not to_fetch else ("offline_mode" if s.get("offline_mode") else "no_api_key"),
            "cache": cache,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    batches = [to_fetch[i : i + batch_size] for i in range(0, len(to_fetch), batch_size)]
    newly_polished = 0
    failed_batches = 0
    now_iso = utc_now_iso()
    by_id = {c["file_id"]: c for c in to_fetch}

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(batches)))) as pool:
        fut_map = {
            pool.submit(
                _polish_one_batch_deepseek,
                b,
                api_key=api_key,
                base_url=base_url,
                model=model,
            ): b
            for b in batches
        }
        for fut in as_completed(fut_map):
            try:
                res_map = fut.result()
                for fid, summary_zh in res_map.items():
                    c = by_id[fid]
                    cache[fid] = {
                        "source_revision": c["source_revision"],
                        "rel_path": c["rel_path"],
                        "summary_zh": summary_zh,
                        "model": model,
                        "updated_at": now_iso,
                    }
                    newly_polished += 1
            except Exception:
                failed_batches += 1

    if newly_polished > 0:
        save_disk_summary_cache(cache, cache_path)

    return {
        "candidates": len(candidates),
        "cache_hits": cache_hits,
        "newly_polished": newly_polished,
        "failed_batches": failed_batches,
        "total_cached": len(cache),
        "cache": cache,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


def fix_plot_tiff_and_svg_summaries(
    conn: sqlite3.Connection,
    workspace_id: str = DEFAULT_CORPUS_WORKSPACE_ID,
) -> dict[str, Any]:
    """Fast targeted (< 0.5s) in-place patch fixing publication plot TIFF/SVG classifications & human summaries.

    Re-classifies and re-summarizes `.tif`, `.tiff`, and `.svg` rows so publication figures become
    `archetype='plot_figure'`, `deliverable_role='curated_figure'` (or `'version_history'`) and
    syncs `search_docs` and `projects.canonical_file_ids_json` in a single fast transaction.
    """
    t0 = time.perf_counter()
    try:
        conn.execute("PRAGMA cache_size = -65536;")
        conn.execute("PRAGMA temp_store = MEMORY;")
    except sqlite3.Error:
        pass

    ws_row = conn.execute("SELECT domain FROM workspaces WHERE id = ?;", (workspace_id,)).fetchone()
    ws_domain = str(ws_row["domain"]) if ws_row else "research"
    proj_domains = {
        str(r["id"]): str(r["domain"])
        for r in conn.execute("SELECT id, domain FROM projects WHERE workspace_id = ?;", (workspace_id,)).fetchall()
    }

    decisions_map: dict[str, dict[str, Any]] = {}
    try:
        for dr in conn.execute(
            "SELECT file_id, review_state, adoption_state, note, decided_at, source FROM file_decisions ORDER BY decided_at ASC, id ASC;"
        ).fetchall():
            decisions_map[str(dr["file_id"])] = {
                "review_state": dr["review_state"],
                "adoption_state": dr["adoption_state"],
                "note": dr["note"],
                "decided_at": dr["decided_at"],
                "source": dr["source"],
            }
    except sqlite3.Error:
        pass

    # Fast indexed UNION ALL query (<25ms): uses idx_files_ext_mtime per extension + sqlite_autoindex_files_2 prefix ranges
    _cols = """
        id, project_id, rel_path, abs_path, parent_dir, name, ext,
        size_bytes, page_count, mtime_iso, full_sha256, source_revision,
        archetype, modality, verification_tier, verify_weight,
        is_canonical, is_regenerable, origin, review_state,
        version_state, adoption_state, one_line_abstract, metadata_json
    """
    rows = conn.execute(
        f"""
        SELECT {_cols} FROM files WHERE ext = '.tif' AND workspace_id = ? AND is_excluded = 0
        UNION ALL
        SELECT {_cols} FROM files WHERE ext = '.tiff' AND workspace_id = ? AND is_excluded = 0
        UNION ALL
        SELECT {_cols} FROM files WHERE ext = '.svg' AND workspace_id = ? AND is_excluded = 0;
        """,
        (workspace_id, workspace_id, workspace_id),
    ).fetchall()

    cls_updates: list[tuple[Any, ...]] = []
    abs_only_updates: list[tuple[str, str]] = []
    candidate_sd_fids: list[str] = []
    staged_index_ops: list[tuple[str, sqlite3.Row, Any, str, bool]] = []
    touched_canon_projs: set[str] = set()
    curated_figures_now = 0
    plot_tiffs_fixed = 0
    svgs_rescued_from_junk = 0

    for r in rows:
        fid = str(r["id"])
        rel_p = str(r["rel_path"] or "")
        name = str(r["name"] or "")
        ext = str(r["ext"] or "").lower()
        sz = int(r["size_bytes"] or 0)
        pid = str(r["project_id"]) if r["project_id"] else None

        cls = classify_file(
            rel_path=rel_p,
            name=name,
            ext=ext,
            size_bytes=sz,
            project_id=pid,
            decision=decisions_map.get(fid),
            already_not_excluded=True,
        )
        if cls.deliverable_role == "curated_figure":
            curated_figures_now += 1

        raw_meta_str = str(r["metadata_json"] or "{}")
        m_role = re.search(r'"deliverable_role"\s*:\s*"([^"]*)"', raw_meta_str)
        prev_role = m_role.group(1) if m_role else ""
        old_abs = str(r["one_line_abstract"] or "")
        old_arch = str(r["archetype"] or "")
        old_canon = int(r["is_canonical"] or 0)

        cls_changed = (
            prev_role != cls.deliverable_role
            or old_arch != cls.archetype
            or str(r["modality"] or "") != cls.modality
            or str(r["verification_tier"] or "") != cls.verification_tier
            or old_canon != cls.is_canonical
            or int(r["is_regenerable"] or 0) != cls.is_regenerable
            or abs(float(r["verify_weight"] or 0.0) - cls.verify_weight) > 1e-4
            or str(r["origin"] or "") != cls.origin
            or str(r["review_state"] or "") != cls.review_state
            or str(r["version_state"] or "") != cls.version_state
            or str(r["adoption_state"] or "") != cls.adoption_state
        )

        # Fast-skip untouched raw microscope frames & raw per-line sweep plots whose classification is unchanged and summary is clean
        if (
            not cls_changed
            and cls.deliverable_role in ("raw_experimental", "raw_simulation", "vendored_env")
            and old_abs
            and "扫描电镜" not in (old_abs if cls.archetype == "plot_figure" else "")
            and "纯 AI" not in (old_abs if cls.deliverable_role != "ai_process_junk" else "")
            and "垃圾" not in (old_abs if cls.deliverable_role != "ai_process_junk" else "")
        ):
            continue

        new_abs = synthesize_human_summary(
            rel_path=rel_p,
            name=name,
            ext=ext,
            size_bytes=sz,
            page_count=int(r["page_count"]) if r["page_count"] is not None else None,
            project_id=pid,
            archetype=cls.archetype,
            modality=cls.modality,
            verification_tier=cls.verification_tier,
            deliverable_role=cls.deliverable_role,
            existing_abstract=old_abs,
            body_or_preview="",
            metadata=None,
            abs_path="",
            already_not_excluded=True,
        )

        if ext in (".tif", ".tiff") and "扫描电镜" in old_abs and cls.archetype == "plot_figure":
            plot_tiffs_fixed += 1
        if ext == ".svg" and ("纯 AI" in old_abs or "垃圾" in old_abs) and cls.deliverable_role != "ai_process_junk":
            svgs_rescued_from_junk += 1

        changed = cls_changed or (new_abs != old_abs)
        if cls_changed:
            try:
                meta = json.loads(raw_meta_str)
                if not isinstance(meta, dict):
                    meta = {}
            except Exception:
                meta = {}
            meta["deliverable_role"] = cls.deliverable_role
            meta_str = json.dumps(meta, ensure_ascii=False)
            if pid and (old_canon != cls.is_canonical):
                touched_canon_projs.add(pid)
            cls_updates.append(
                (
                    cls.archetype,
                    cls.modality,
                    cls.verification_tier,
                    cls.verify_weight,
                    cls.is_canonical,
                    cls.is_regenerable,
                    cls.origin,
                    cls.review_state,
                    cls.version_state,
                    cls.adoption_state,
                    meta_str,
                    new_abs,
                    fid,
                )
            )
        elif new_abs != old_abs:
            abs_only_updates.append((new_abs, fid))

        should_index = (
            cls.verification_tier in ("human_verified", "canonical", "reference", "ai_draft")
            and cls.deliverable_role != "vendored_env"
            and cls.is_regenerable == 0
            and cls.archetype not in ("binary_lib", "qa_render", "archive")
            and ext not in (".svg", ".ico")
        )
        if changed:
            candidate_sd_fids.append(fid)
            staged_index_ops.append((fid, r, cls, new_abs, should_index))

    # Fetch search_docs metadata ONLY for rows that actually changed (or SVGs to ensure 0 SVGs in search_docs)
    sd_by_fid: dict[str, sqlite3.Row] = {}
    for chunk_start in range(0, len(candidate_sd_fids), 800):
        chunk = candidate_sd_fids[chunk_start : chunk_start + 800]
        ph = ",".join("?" for _ in chunk)
        for sdr in conn.execute(
            f"SELECT entity_id, doc_id, abstract, is_canonical, verify_weight FROM search_docs WHERE entity_kind = 'file' AND entity_id IN ({ph});",
            chunk,
        ).fetchall():
            sd_by_fid[str(sdr["entity_id"])] = sdr

    sd_deletes: list[tuple[str,]] = []
    sd_updates: list[tuple[Any, ...]] = []
    sd_upserts: list[tuple[Any, ...]] = []
    for fid, r, cls, new_abs, should_index in staged_index_ops:
        sdr = sd_by_fid.get(fid)
        if not should_index:
            if sdr is not None:
                sd_deletes.append((fid,))
        else:
            pid = str(r["project_id"]) if r["project_id"] else None
            name = str(r["name"] or "")
            rel_p = str(r["rel_path"] or "")
            f_domain = proj_domains.get(pid, ws_domain) if pid else ws_domain
            tok_text = re.sub(r"[_/\\.\-]+", " ", f"{name} {rel_p} {new_abs}")[:MAX_FTS_BODY_CHARS]
            if sdr is not None:
                if (
                    new_abs != str(sdr["abstract"] or "")
                    or cls.is_canonical != int(sdr["is_canonical"] or 0)
                    or abs(cls.verify_weight - float(sdr["verify_weight"] or 0.0)) > 1e-4
                ):
                    sd_updates.append(
                        (
                            cls.modality,
                            new_abs,
                            tok_text,
                            cls.verify_weight,
                            cls.is_canonical,
                            int(sdr["doc_id"]),
                        )
                    )
            else:
                sd_upserts.append(
                    (
                        "file",
                        fid,
                        workspace_id,
                        pid or "",
                        f_domain,
                        cls.modality,
                        name,
                        str(r["parent_dir"] or ""),
                        new_abs,
                        "",
                        tok_text,
                        rel_p,
                        str(r["abs_path"] or ""),
                        cls.verify_weight,
                        cls.is_canonical,
                        0,
                        str(r["mtime_iso"] or utc_now_iso()),
                        str(r["full_sha256"] or "") or make_stable_id(fid, str(r["source_revision"] or "")),
                    )
                )

    if cls_updates:
        conn.executemany(
            """
            UPDATE files
            SET archetype = ?,
                modality = ?,
                verification_tier = ?,
                verify_weight = ?,
                is_canonical = ?,
                is_regenerable = ?,
                origin = ?,
                review_state = ?,
                version_state = ?,
                adoption_state = ?,
                metadata_json = ?,
                one_line_abstract = ?
            WHERE id = ?;
            """,
            cls_updates,
        )
    if abs_only_updates:
        conn.executemany("UPDATE files SET one_line_abstract = ? WHERE id = ?;", abs_only_updates)
    if sd_deletes:
        conn.executemany("DELETE FROM search_docs WHERE entity_kind = 'file' AND entity_id = ?;", sd_deletes)
    if sd_updates:
        conn.executemany(
            """
            UPDATE search_docs
            SET modality = ?,
                abstract = ?,
                jieba_tokens = ?,
                verify_weight = ?,
                is_canonical = ?
            WHERE doc_id = ?;
            """,
            sd_updates,
        )
    if sd_upserts:
        conn.executemany(
            """
            INSERT INTO search_docs (
                entity_kind, entity_id, workspace_id, project_id, domain, modality,
                title, subtitle, abstract, body, jieba_tokens, rel_path, abs_path,
                verify_weight, is_canonical, is_excluded, updated_at, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_kind, entity_id) DO UPDATE SET
                project_id = excluded.project_id,
                domain = excluded.domain,
                modality = excluded.modality,
                abstract = excluded.abstract,
                jieba_tokens = excluded.jieba_tokens,
                verify_weight = excluded.verify_weight,
                is_canonical = excluded.is_canonical,
                updated_at = excluded.updated_at;
            """,
            sd_upserts,
        )

    # Fast (<5ms) refresh of projects.canonical_file_ids_json ONLY for touched projects & their parents via idx_files_project
    if touched_canon_projs:
        projs = conn.execute("SELECT id, parent_id FROM projects WHERE workspace_id = ?;", (workspace_id,)).fetchall()
        parent_of: dict[str, str] = {}
        children_map: dict[str, list[str]] = {}
        for p in projs:
            pid_p = str(p["id"])
            if p["parent_id"]:
                par = str(p["parent_id"])
                parent_of[pid_p] = par
                children_map.setdefault(par, []).append(pid_p)
        target_projs = set(touched_canon_projs)
        for tp in list(touched_canon_projs):
            if tp in parent_of:
                par = parent_of[tp]
                target_projs.add(par)
                target_projs.update(children_map.get(par, []))
        ph_p = ",".join("?" for _ in target_projs)
        canon_by_proj: dict[str, list[tuple[int, float, int, str]]] = {tp: [] for tp in target_projs}
        for cr in conn.execute(
            f"""
            SELECT id, project_id, verify_weight, mtime_ns, adoption_state
            FROM files
            WHERE project_id IN ({ph_p}) AND is_canonical = 1 AND is_excluded = 0 AND verify_weight >= 0.75;
            """,
            tuple(target_projs),
        ).fetchall():
            cpid = str(cr["project_id"])
            is_sub = 1 if str(cr["adoption_state"] or "") == "submitted" else 0
            canon_by_proj[cpid].append((is_sub, float(cr["verify_weight"]), int(cr["mtime_ns"]), str(cr["id"])))
        for par_id, cids in children_map.items():
            if par_id in canon_by_proj:
                for cid in cids:
                    cs = sorted(canon_by_proj.get(cid, []), key=lambda x: (x[0], x[1], x[2]), reverse=True)
                    canon_by_proj[par_id].extend(cs[:5])
        now_iso = utc_now_iso()
        proj_updates: list[tuple[str, str, str]] = []
        for pid_u in target_projs:
            cands = sorted(canon_by_proj[pid_u], key=lambda x: (x[0], x[1], x[2]), reverse=True)
            top_ids: list[str] = []
            seen: set[str] = set()
            for _, _, _, cfid in cands:
                if cfid not in seen:
                    seen.add(cfid)
                    top_ids.append(cfid)
                    if len(top_ids) >= 8:
                        break
            proj_updates.append((json.dumps(top_ids), now_iso, pid_u))
        conn.executemany(
            "UPDATE projects SET canonical_file_ids_json = ?, updated_at = ? WHERE id = ?;",
            proj_updates,
        )

    conn.commit()
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "workspace_id": workspace_id,
        "scanned_rows": len(rows),
        "updated_files": len(cls_updates) + len(abs_only_updates),
        "plot_tiffs_fixed": plot_tiffs_fixed,
        "svgs_rescued_from_junk": svgs_rescued_from_junk,
        "curated_figures_now": curated_figures_now,
        "search_docs_deleted": len(sd_deletes),
        "search_docs_updated": len(sd_updates),
        "search_docs_inserted": len(sd_upserts),
        "elapsed_ms": elapsed_ms,
    }


def recurate_all_files_and_summaries(
    conn: sqlite3.Connection,
    run_llm_polish: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Convenience entry point delegating to `fs_indexer.recurate_all_files_and_summaries`."""
    from .fs_indexer import recurate_all_files_and_summaries as _recurate

    return _recurate(conn, run_llm_polish=run_llm_polish, **kwargs)

