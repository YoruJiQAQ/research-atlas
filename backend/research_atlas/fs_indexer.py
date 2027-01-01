"""Strictly read-only filesystem crawler, incremental indexer, version lineage, duplicate & hygiene detector."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import struct
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .artifact_families import (
    BULK_DEDUP_MIN_BYTES,
    DOC_LINEAGE_EXTS,
    SMALL_DOC_DEDUP_EXTS,
    SMALL_DOC_DEDUP_MIN_BYTES,
    build_artifact_families,
    compute_canonical_doc_family_keys,
    extract_version_rank,
    is_signal_file_for_rollup,
    load_override_registry,
    rank_duplicate_keeper,
    select_family_canonical,
)
from . import config as _cfg
from .config import (
    DEFAULT_CORPUS_WORKSPACE_ID,
    MAX_FTS_BODY_CHARS,
    MAX_TEXT_EXTRACT_BYTES,
    SYNC_CONFLICT_MARKER,
    TEXT_EXTRACTABLE_EXTS,
    is_privacy_excluded,
    is_reparse_point,
    is_vendored_skip_dir,
    is_workspace_scratch_dump,
    should_skip_dir,
    should_skip_filename,
)
from .schema import (
    delete_search_doc,
    ensure_migrations,
    make_stable_id,
    upsert_search_doc,
    utc_now_iso,
)
from .taxonomy import (
    ProjectPathMatcher,
    auto_discover_unrecognized_projects,
    classify_file,
    seed_projects,
)
from .human_summarizer import (
    _is_already_generated_summary,
    _read_clean_pdf_or_gbk_hint_readonly,
    _sanitize_against_double_wrap,
    batch_polish_summaries_deepseek,
    ensure_files_summary_columns,
    ensure_human_summary_cache_table,
    ensure_image_evidence_cache_table,
    fix_plot_tiff_and_svg_summaries,
    has_mojibake,
    inspect_raster_image_intrinsic,
    is_low_quality_summary,
    load_disk_summary_cache,
    recover_latin1_gbk_mojibake,
    select_top_candidates_for_llm_polish,
    synthesize_human_summary,
)

try:
    import jieba

    jieba.setLogLevel(60)
except Exception:  # pragma: no cover
    jieba = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Tokenization & Lightweight Standalone Content Extraction
# ---------------------------------------------------------------------------

_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
_RE_MD_NOISE = re.compile(r"^[#>*`\-\s|:=]+$")
_RE_WS = re.compile(r"\s+")
_RE_WORD_TOKENS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-\.]*|[\u4e00-\u9fff]+")

# Domain terms added to jieba dictionary so alloy codes & MSE physics terms never split badly
_JIEBA_INIT = False
_DOMAIN_DICT_TERMS: tuple[str, ...] = (
    "校历",
    "课表",
    "选课",
    "排课",
    "在读证明",
    "成绩单",
    "劳务协议",
    "位错钉扎",
    "空位生成机制",
    "空位生成",
    "非平衡空位",
    "生长机理",
    "电脉冲",
    "电流拥挤",
    "柯肯达尔",
    "柯肯达尔孔洞",
    "晶界无析出带",
    "自然时效",
    "预时效",
    "烤漆硬化",
    "相变驱动力",
    "固溶度线",
    "守恒方程",
    "电子风",
    "互扩散",
    "硅化物",
    "金相显微镜",
    "有限体积",
    "有限元",
    "分子动力学",
    "数值模拟",
    "单元测试",
    "架构设计",
)


def tokenize_for_fts(text: str, max_chars: int = 12_000) -> str:
    """Produce space-separated search tokens combining jieba CJK segmentation and raw acronyms."""
    global _JIEBA_INIT
    if not text:
        return ""
    sample = text[:max_chars]
    if jieba is not None:
        if not _JIEBA_INIT:
            for term in _DOMAIN_DICT_TERMS:
                jieba.add_word(term, freq=50000)
            _JIEBA_INIT = True
        if _RE_CJK.search(sample):
            tokens = [t.strip() for t in jieba.cut_for_search(sample) if t.strip()]
            return " ".join(tokens)[:MAX_FTS_BODY_CHARS]
    tokens = _RE_WORD_TOKENS.findall(sample)
    return " ".join(tokens)[:MAX_FTS_BODY_CHARS]


_RE_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_RE_MD_IMG = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_RE_ITALIC_UNDERSCORE = re.compile(r"(?<![A-Za-z0-9])_([^_\n]{2,120})_(?![A-Za-z0-9])")
_RE_LATEX_BOILERPLATE = re.compile(
    r"^(?:%\s*(?:options\s+for\s+packages|!tex|encoding)|\\(?:documentclass|usepackage|newcommand|renewcommand|setlength|makeatletter|makeatother|begin\{document\}|end\{document\}|pagestyle|hypersetup|geometry|definecolor|lstset))",
    re.IGNORECASE,
)
_RE_CODING_COOKIE = re.compile(r"^\s*#?\s*-\*-\s*coding\s*:.*?-\*-\s*$", re.IGNORECASE)
_RE_DIRTY_ABSTRACT = re.compile(
    r"(?:^\s*[>#]|—\s*>|\*\*|__|<!--|!\[|-\*-\s*coding:|%\s*Options\s+for\s+packages|\x0b|(?<![A-Za-z0-9])_[^_\n]{2,120}_(?![A-Za-z0-9]))",
    re.IGNORECASE,
)


def clean_abstract_text(raw: str, fallback_title: str = "", *, max_len: int = 220) -> str:
    """Strip Markdown, HTML comments, LaTeX boilerplate, coding cookies, and control chars."""
    if not raw:
        return fallback_title[:max_len]
    txt = raw.replace("\x0b", " ").replace("\r", "\n")
    txt = _RE_HTML_COMMENT.sub(" ", txt)
    txt = _RE_MD_IMG.sub(" ", txt)
    txt = _RE_MD_LINK.sub(r"\1", txt)
    # Remove inline blockquote / heading markers even after ' — ' separators
    txt = re.sub(r"(?:^|\s—\s)\s*>{1,3}\s*", lambda m: " — " if "—" in m.group(0) else "", txt)
    txt = re.sub(r"(?:^|\s)#{1,6}\s+", " ", txt)
    txt = re.sub(r"\s*---+\s*", " ", txt)
    txt = _RE_CODING_COOKIE.sub("", txt)
    txt = re.sub(r"%\s*Options\s+for\s+packages[^\n]*", "", txt, flags=re.IGNORECASE)
    txt = txt.replace("**", "").replace("__", "").replace("`", "")
    txt = _RE_ITALIC_UNDERSCORE.sub(r"\1", txt)
    # Clean stray leading/trailing punctuation or empty separators
    txt = re.sub(r"\s*—\s*(?:—\s*)+", " — ", txt)
    txt = _RE_WS.sub(" ", txt).strip(" \t\n—-•*>:|")
    if len(txt) < 3 or _RE_MD_NOISE.match(txt):
        return fallback_title[:max_len]
    if len(txt) > max_len:
        txt = txt[: max_len - 3].rstrip() + "..."
    return txt


def _make_one_line_abstract(text: str, fallback_title: str = "") -> str:
    """Distill raw text/markdown/code/LaTeX into a clean 1-sentence human-readable abstract (<= 220 chars)."""
    if not text:
        return fallback_title[:220]
    cleaned_full = _RE_HTML_COMMENT.sub("", text.replace("\x0b", " "))
    lines = cleaned_full.splitlines()
    picked: list[str] = []
    in_code_block = False
    in_frontmatter = False
    for idx, raw in enumerate(lines[:100]):
        line = raw.strip()
        if idx == 0 and line == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if line == "---":
                in_frontmatter = False
            continue
        if line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not line:
            continue
        if _RE_MD_NOISE.match(line) or _RE_CODING_COOKIE.match(line) or _RE_LATEX_BOILERPLATE.match(line):
            continue
        if line.startswith(("![", "<img", "---", "<!--", "% ")):
            continue
        # Extract LaTeX \title{...} or \section{...} cleanly
        m_tex = re.match(r"^\\(?:title|section|subsection|chapter)\*?\{(.+?)\}\s*$", line)
        if m_tex:
            line = m_tex.group(1).strip()
        # Strip markdown headings, blockquotes, list bullets, links, emphasis
        clean = re.sub(r"^>+\s*", "", line)
        clean = re.sub(r"^#{1,6}\s+", "", clean)
        clean = re.sub(r"^[\-\*\+]\s+", "", clean)
        clean = _RE_MD_IMG.sub("", clean)
        clean = _RE_MD_LINK.sub(r"\1", clean)
        clean = clean.replace("**", "").replace("__", "").replace("`", "")
        clean = _RE_ITALIC_UNDERSCORE.sub(r"\1", clean).strip()
        if len(clean) < 4:
            continue
        if clean.startswith(("import ", "from ", "#!/", "# -*-", "-*- coding")):
            continue
        if re.match(r"^https?://\S+$", clean):
            continue
        picked.append(clean)
        if sum(len(p) for p in picked) >= 180 or len(picked) >= 2:
            break

    joined = " — ".join(picked) if picked else fallback_title
    return clean_abstract_text(joined, fallback_title=fallback_title)


def _extract_jsonl_summary(abs_path: Path, rel_path: str) -> dict[str, Any]:
    """Produce a concise, bounded 1-line summary for .jsonl structured record logs."""
    try:
        size = abs_path.stat().st_size
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    sample_limit = 2 * 1024 * 1024
    approx = False
    line_count = 0
    sample_keys: list[str] = []
    preview_lines: list[str] = []

    try:
        with abs_path.open("rb") as fh:
            data = fh.read(sample_limit)
        if not data:
            abstract = "JSONL 空记录文件（0 行）"
            return {
                "abstract": abstract,
                "preview": abstract,
                "body": abstract,
                "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path} {abstract}"),
                "page_count": 0,
                "metadata": {"jsonl_lines": 0},
            }
        nl_count = data.count(b"\n")
        if size > sample_limit and len(data) > 0:
            approx = True
            line_count = max(1, int(round(nl_count * (size / len(data)))))
        else:
            line_count = nl_count + (0 if data.endswith(b"\n") else 1)

        text_head = data[:32768].decode("utf-8", errors="replace")
        for ln in text_head.splitlines()[:20]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict) and not sample_keys:
                    sample_keys = [str(k) for k in list(obj.keys())[:6]]
                preview_lines.append(ln[:160])
                if len(preview_lines) >= 3 and sample_keys:
                    break
            except Exception:
                continue
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    approx_prefix = "约 " if approx else ""
    if sample_keys:
        abstract = f"JSONL 结构化记录（{approx_prefix}{line_count:,} 行；字段：{', '.join(sample_keys)}）"
    else:
        abstract = f"JSONL 结构化记录（{approx_prefix}{line_count:,} 行）"
    preview = abstract + (" | " + preview_lines[0] if preview_lines else "")
    body = abstract + "\n" + "\n".join(preview_lines)
    return {
        "abstract": abstract[:220],
        "preview": preview[:600],
        "body": body[:4000],
        "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path} {abstract} {' '.join(sample_keys)}"),
        "page_count": line_count,
        "metadata": {"jsonl_lines": line_count, "approx": approx, "keys": sample_keys},
    }


def _decode_bytes_utf8_or_gbk(raw_bytes: bytes) -> str:
    """Decode text bytes trying UTF-8 first, then GB18030 (for Chinese instrument CSVs/TXTs), then UTF-8 replace."""
    if not raw_bytes:
        return ""
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _abstract_needs_refresh(prev_abstract: str, ext: str, should_extract: bool, name: str = "") -> bool:
    if not prev_abstract:
        return True
    if is_low_quality_summary(prev_abstract, filename=name):
        return True
    if should_extract and _RE_DIRTY_ABSTRACT.search(prev_abstract):
        return True
    return False


def _fallback_extract_text(abs_path: Path, ext: str, rel_path: str) -> dict[str, Any]:
    """Fast, strictly read-only, zero-dependency fallback text extractor for md/txt/code/docx/pptx/xlsx."""
    low_ext = ext.lower()
    body = ""
    page_count: int | None = None
    metadata: dict[str, Any] = {}

    try:
        size = abs_path.stat().st_size
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    if low_ext in TEXT_EXTRACTABLE_EXTS:
        if size <= min(MAX_TEXT_EXTRACT_BYTES, 2 * 1024 * 1024):
            try:
                raw_bytes = abs_path.read_bytes()[:65536]
                body = _decode_bytes_utf8_or_gbk(raw_bytes)
            except OSError:
                body = ""
    elif low_ext == ".docx" and size <= 35 * 1024 * 1024:
        try:
            with zipfile.ZipFile(abs_path, "r") as zf:
                if "word/document.xml" in zf.namelist():
                    xml_bytes = zf.read("word/document.xml")[:512_000]
                    root = ET.fromstring(xml_bytes)
                    texts: list[str] = []
                    total_len = 0
                    for elem in root.iter():
                        if elem.tag.endswith("}t") and elem.text:
                            texts.append(elem.text)
                            total_len += len(elem.text)
                            if total_len >= 12_000:
                                break
                    body = " ".join(texts)
        except Exception:
            body = ""
    elif low_ext == ".pptx" and size <= 120 * 1024 * 1024:
        try:
            with zipfile.ZipFile(abs_path, "r") as zf:
                slide_names = sorted(
                    (n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
                    key=lambda s: int(re.search(r"(\d+)", s).group(1)),  # type: ignore[union-attr]
                )
                page_count = len(slide_names)
                metadata["slide_count"] = page_count
                slide_chunks: list[str] = []
                total_len = 0
                for sname in slide_names[:45]:
                    xml_bytes = zf.read(sname)[:120_000]
                    root = ET.fromstring(xml_bytes)
                    stexts = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                    if stexts:
                        chunk = " ".join(stexts[:30])
                        slide_chunks.append(chunk)
                        total_len += len(chunk)
                        if total_len >= 12_000:
                            break
                body = "\n".join(slide_chunks)
        except Exception:
            body = ""
    elif low_ext == ".xlsx" and size <= 25 * 1024 * 1024:
        try:
            with zipfile.ZipFile(abs_path, "r") as zf:
                sheets: list[str] = []
                if "xl/workbook.xml" in zf.namelist():
                    wb = ET.fromstring(zf.read("xl/workbook.xml"))
                    for el in wb.iter():
                        if el.tag.endswith("}sheet") and el.attrib.get("name"):
                            sheets.append(el.attrib["name"])
                shared: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    ss = ET.fromstring(zf.read("xl/sharedStrings.xml")[:256_000])
                    for el in ss.iter():
                        if el.tag.endswith("}t") and el.text and el.text.strip():
                            shared.append(el.text.strip())
                            if len(shared) >= 120:
                                break
                metadata["sheets"] = sheets[:30]
                parts = []
                if sheets:
                    parts.append("Sheets: " + ", ".join(sheets[:20]))
                if shared:
                    parts.append("Columns/Labels: " + ", ".join(shared[:60]))
                body = "\n".join(parts)
        except Exception:
            body = ""
    elif low_ext == ".opju" and size <= 30 * 1024 * 1024:
        try:
            with zipfile.ZipFile(abs_path, "r") as zf:
                names = zf.namelist()[:40]
                metadata["opju_entries"] = len(names)
                body = "OriginLab project entries: " + ", ".join(names[:20])
        except Exception:
            body = ""

    body_clean = body[:MAX_FTS_BODY_CHARS]
    abstract = _make_one_line_abstract(body_clean, fallback_title=abs_path.stem)
    preview = _RE_WS.sub(" ", body_clean[:600]).strip()
    tokens = tokenize_for_fts(f"{abs_path.name} {rel_path} {abstract} {body_clean[:8000]}")
    return {
        "abstract": abstract,
        "preview": preview,
        "body": body_clean,
        "jieba_tokens": tokens,
        "page_count": page_count,
        "metadata": metadata,
    }


_RE_CSV_UNITS_ALLOYS = re.compile(
    r"(?:°C|℃|\b(?:K|ms|nm|μm|um|HV|eV|wt%|at%|MPa|GPa|kV|mA|Hz|MHz|GHz|J/cm2)\b)",
    re.IGNORECASE,
)


def _extract_pdf_bounded(abs_path: Path, rel_path: str) -> dict[str, Any]:
    """Bounded read-only PDF full-text extraction (first 12 pages, <=12,000 chars, [p.N] markers, <=40 MiB)."""
    try:
        size = abs_path.stat().st_size
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    if size > 40 * 1024 * 1024:
        return {
            "abstract": f"Large PDF ({size / (1024**2):.1f} MiB, metadata-only)",
            "preview": "",
            "body": "",
            "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path}"),
            "page_count": None,
            "metadata": {"format": "pdf", "skipped_reason": "oversize_40mb"},
        }

    # Prefer explicit extractors.extract_pdf_text if provided by search-media-builder
    try:
        from . import extractors  # type: ignore[attr-defined]

        pdf_fn = getattr(extractors, "extract_pdf_text", None)
        if callable(pdf_fn):
            res = pdf_fn(abs_path, rel_path)
            if isinstance(res, dict) and res.get("body"):
                return res
    except Exception:
        pass

    try:
        import pymupdf  # Strictly use pymupdf, never deprecated fitz
    except ImportError:
        return _extract_content_safe(abs_path, ".pdf", rel_path)

    page_count: int | None = None
    meta: dict[str, Any] = {"format": "pdf"}
    chunks: list[str] = []
    total_chars = 0
    max_pages = 12
    max_chars = 12_000

    try:
        with pymupdf.open(str(abs_path)) as doc:
            if getattr(doc, "needs_pass", False):
                return {
                    "abstract": f"Encrypted PDF: {abs_path.stem}",
                    "preview": "",
                    "body": "",
                    "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path}"),
                    "page_count": int(doc.page_count),
                    "metadata": {"format": "pdf", "encrypted": True},
                }
            page_count = int(doc.page_count)
            dmeta = doc.metadata or {}
            if dmeta.get("title"):
                meta["pdf_title"] = str(dmeta["title"]).strip()[:200]
            if dmeta.get("author"):
                meta["pdf_author"] = str(dmeta["author"]).strip()[:200]

            for idx in range(min(page_count, max_pages)):
                if total_chars >= max_chars:
                    break
                page = doc.load_page(idx)
                txt = (page.get_text("text") or "").strip()
                if not txt:
                    continue
                remaining = max_chars - total_chars
                piece = f"[p.{idx + 1}] " + txt[:remaining]
                chunks.append(piece)
                total_chars += len(piece)
    except Exception as exc:
        return {
            "abstract": clean_abstract_text(abs_path.stem),
            "preview": "",
            "body": "",
            "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path}"),
            "page_count": page_count,
            "metadata": {"format": "pdf", "pdf_error": type(exc).__name__},
        }

    body = "\n\n".join(chunks)[:max_chars]
    norm_rel = rel_path.replace("\\", "/").lower()
    plot_hint = any(k in norm_rel for k in ("comsol/", "figures/", "/plot", "fig_", "图片/", "chart"))
    is_vector_plot = bool(page_count == 1 and (len(body) < 420 or (plot_hint and len(body) < 900)))
    meta["is_vector_plot"] = is_vector_plot
    meta["pdf_kind"] = "vector_plot" if is_vector_plot else "document"

    title_hint = str(meta.get("pdf_title") or "").strip()
    if has_mojibake(title_hint):
        repaired_title = recover_latin1_gbk_mojibake(title_hint)
        title_hint = repaired_title if (_RE_CJK.search(repaired_title) and not has_mojibake(repaired_title)) else ""
        meta["pdf_title"] = title_hint
    if is_vector_plot:
        clean_hint = _make_one_line_abstract(body.replace("[p.1]", ""), fallback_title=abs_path.stem)
        abstract = clean_abstract_text(f"Vector plot (1p): {clean_hint}", fallback_title=abs_path.stem)
    elif title_hint and len(title_hint) >= 6:
        abstract = clean_abstract_text(title_hint, fallback_title=abs_path.stem)
    else:
        abstract = _make_one_line_abstract(body.replace("[p.1]", ""), fallback_title=abs_path.stem)

    preview = clean_abstract_text(body[:700], fallback_title=abstract, max_len=650)
    tokens = tokenize_for_fts(f"{abs_path.name} {rel_path} {abstract} {body[:8000]}")
    return {
        "abstract": abstract,
        "preview": preview,
        "body": body,
        "jieba_tokens": tokens,
        "page_count": page_count,
        "metadata": meta,
    }


def _is_printable_text_char(ch: str) -> bool:
    """Return True for printable ASCII, whitespace, CJK, and common scientific symbols."""
    if ch in "\t\r\n":
        return True
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E:
        return True
    if (
        0x3000 <= cp <= 0x303F
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xFF00 <= cp <= 0xFFEF
    ):
        return True
    # Common Latin-1 / Greek / mathematical & scientific punctuation (°, ±, µ, ×, –, —, ℃, Ω, α–ω, ², ³)
    if 0x00A0 <= cp <= 0x024F or 0x0370 <= cp <= 0x03FF or 0x2000 <= cp <= 0x22FF:
        return True
    return False


def _is_binary_text_sample(head_bytes: bytes) -> bool:
    """Detect binary data streams (e.g., Oxford/HKL EBSD .dat tiles) before text decoding.

    Rejects a sample if ANY of the following hold on the first 8 KiB:
    1. Contains a NUL byte (`\\x00`).
    2. Invalid UTF-8 replacement (`\\ufffd`) ratio exceeds 1%.
    3. Printable ASCII/CJK/scientific character ratio is below 90%.
    """
    if not head_bytes:
        return False
    probe = head_bytes[:8192]
    if b"\x00" in probe:
        return True
    # Avoid penalizing a valid multi-byte UTF-8 sequence split right at the 8 KiB slice boundary
    if len(head_bytes) > 8192:
        trimmed = 0
        while probe and trimmed < 3 and (probe[-1] & 0xC0) == 0x80:
            probe = probe[:-1]
            trimmed += 1
        if probe and probe[-1] >= 0xC0:
            probe = probe[:-1]
    if not probe:
        return True
    sample_text = probe.decode("utf-8", errors="replace").lstrip("\ufeff")
    if not sample_text:
        return True
    ufffd_ratio = sample_text.count("\ufffd") / len(sample_text)
    if ufffd_ratio > 0.01:
        # Check if probe is actually valid GB18030/GBK text (e.g. Chinese CSV exported on Windows)
        try:
            gbk_text = probe.decode("gb18030")
            gbk_print_ratio = sum(1 for ch in gbk_text if _is_printable_text_char(ch)) / max(1, len(gbk_text))
            if gbk_print_ratio >= 0.92:
                return False
        except UnicodeDecodeError:
            pass
        return True
    printable_ratio = sum(1 for ch in sample_text if _is_printable_text_char(ch)) / len(sample_text)
    if printable_ratio < 0.90:
        return True
    return False


def _extract_csv_dat_summary(abs_path: Path, ext: str, rel_path: str) -> dict[str, Any]:
    """Fast lightweight 16 KiB structural schema summary for text CSV/DAT experimental tables."""
    try:
        size = abs_path.stat().st_size
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    if size == 0 or size > 50 * 1024 * 1024:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    try:
        with abs_path.open("rb") as fh:
            head_bytes = fh.read(16384)
    except OSError:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": None, "metadata": {}}

    # Guard against binary instrument streams (e.g., Oxford/HKL EBSD .dat files)
    if _is_binary_text_sample(head_bytes):
        ext_low = ext.lower()
        bin_abs = synthesize_human_summary(
            rel_path=rel_path,
            name=abs_path.name,
            ext=ext_low,
            deliverable_role="raw_experimental",
        )
        return {
            "abstract": bin_abs,
            "preview": "",
            "body": "",
            "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path} {bin_abs}"),
            "page_count": None,
            "metadata": {"format": ext_low.lstrip("."), "binary": True},
        }

    text = _decode_bytes_utf8_or_gbk(head_bytes)
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return {"abstract": "", "preview": "", "body": "", "jieba_tokens": "", "page_count": 0, "metadata": {}}

    # Estimate row count from average line byte length
    nl_count = head_bytes.count(b"\n")
    if size > len(head_bytes) and nl_count > 0:
        est_rows = max(nl_count, int(round(nl_count * (size / len(head_bytes)))))
        approx = True
    else:
        est_rows = len(raw_lines)
        approx = False

    # Skip comment preamble lines to locate header
    data_lines = [ln for ln in raw_lines if not ln.startswith(("#", "//", "%"))]
    if not data_lines:
        data_lines = raw_lines

    first_line = data_lines[0]
    if first_line.count(",") >= 1:
        delim = ","
    elif first_line.count("\t") >= 1:
        delim = "\t"
    elif first_line.count(";") >= 1:
        delim = ";"
    else:
        delim = None

    def _split_row(line: str) -> list[str]:
        parts = line.split(delim) if delim else line.split()
        return [p.strip().strip('"').strip("'") for p in parts if p.strip() != ""]

    first_cells = _split_row(first_line)
    # Check if first row is header (has non-numeric strings) vs pure numeric data
    def _is_num(val: str) -> bool:
        try:
            float(val)
            return True
        except ValueError:
            return False

    has_header = any(not _is_num(c) for c in first_cells) if first_cells else False
    headers = first_cells[:16] if has_header else [f"col{i + 1}" for i in range(min(len(first_cells), 12))]
    sample_rows = data_lines[1:40] if has_header else data_lines[:40]

    # Sample numeric min/max per column (up to 6 numeric columns)
    col_mins: dict[int, float] = {}
    col_maxs: dict[int, float] = {}
    for row_line in sample_rows:
        cells = _split_row(row_line)
        for ci, cell in enumerate(cells[: min(len(headers), 10)]):
            try:
                v = float(cell)
            except ValueError:
                continue
            if ci not in col_mins or v < col_mins[ci]:
                col_mins[ci] = v
            if ci not in col_maxs or v > col_maxs[ci]:
                col_maxs[ci] = v

    range_notes: list[str] = []
    for ci in sorted(col_mins)[:4]:
        cname = headers[ci] if ci < len(headers) else f"col{ci + 1}"
        range_notes.append(f"{cname}=[{col_mins[ci]:.4g}, {col_maxs[ci]:.4g}]")

    found_tokens = sorted({m.group(0) for m in _RE_CSV_UNITS_ALLOYS.finditer(f"{abs_path.name} {text[:4096]}")})[:8]
    approx_tag = "约 " if approx else ""
    # STRICT ADDENDUM #116: Visible abstract states ONLY specimen + measurement/process parameters (ZERO row/column/[min,max] spam!).
    # Keep column headers & sample ranges strictly inside `body` for hidden FTS5 search recall.
    abstract = synthesize_human_summary(
        rel_path=rel_path,
        name=abs_path.name,
        ext=ext,
        deliverable_role="raw_experimental",
    )
    body_parts = [
        abstract,
        f"Table {abs_path.name} ({approx_tag}{est_rows:,} rows, {len(headers)} cols)",
        f"Columns: {', '.join(headers)}",
    ]
    if found_tokens:
        body_parts.append(f"Units/Alloys: {', '.join(found_tokens)}")
    if range_notes:
        body_parts.append(f"Sample ranges: {'; '.join(range_notes)}")
    body = "\n".join(body_parts)
    return {
        "abstract": abstract,
        "preview": abstract,
        "body": body[:4000],
        "jieba_tokens": tokenize_for_fts(f"{abs_path.name} {rel_path} {body}"),
        "page_count": est_rows,
        "metadata": {
            "format": ext.lstrip("."),
            "est_rows": est_rows,
            "approx": approx,
            "columns": headers,
            "units_alloys": found_tokens,
        },
    }


def _extract_content_safe(abs_path: Path, ext: str, rel_path: str) -> dict[str, Any]:
    """Call sibling search-media-builder extractors if available, else fast standalone fallback."""
    try:
        from . import extractors  # type: ignore[attr-defined]

        fn = getattr(extractors, "extract_file_content", None)
        if callable(fn):
            res = fn(abs_path, ext, rel_path)
            if isinstance(res, dict):
                return res
    except Exception:
        pass
    return _fallback_extract_text(abs_path, ext, rel_path)


# ---------------------------------------------------------------------------
# True Raw-Byte SHA-256 & Sampled Fast Fingerprinting (Never reads 7 GiB blindly)
# ---------------------------------------------------------------------------

_FULL_HASH_LIMIT = 4 * 1024 * 1024  # 4 MiB: direct full raw-byte SHA-256
_CHUNK_SAMPLE = 256 * 1024  # 256 KiB head + mid + tail for > 4 MiB pre-screening
_MAX_VERIFY_DUP_FILE_BYTES = 1500 * 1024 * 1024  # Skip full-stream verification above 1.5 GiB
_MAX_VERIFY_DUP_BUDGET_BYTES = 8 * 1024 * 1024 * 1024  # Cap full-stream verification per scan at 8 GiB


def compute_full_sha256(abs_path: Path) -> str | None:
    """Compute true raw-byte SHA-256 of file contents (NO size prefix — matches PPTX/DOCX embedded media)."""
    try:
        h = hashlib.sha256()
        with abs_path.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def compute_file_fingerprints(abs_path: Path, size_bytes: int) -> tuple[str | None, str | None, str | None]:
    """Return (fast_fingerprint, fingerprint_algorithm, full_sha256).

    - Files <= 4 MiB: computes true raw-byte SHA-256 (`sha256_full`) with NO size prefix;
      fast_fingerprint == full_sha256.
    - Files > 4 MiB: computes sampled head+mid+tail fingerprint (`sampled_256k_v1`),
      leaving full_sha256=None until duplicate verification promotes colliding buckets.
    """
    try:
        if size_bytes <= _FULL_HASH_LIMIT:
            full = compute_full_sha256(abs_path)
            if full is None:
                return None, None, None
            return full, "sha256_full", full

        h = hashlib.sha256()
        h.update(struct.pack("<Q", size_bytes))
        with abs_path.open("rb") as fh:
            h.update(fh.read(_CHUNK_SAMPLE))
            mid = max(0, (size_bytes // 2) - (_CHUNK_SAMPLE // 2))
            fh.seek(mid)
            h.update(fh.read(_CHUNK_SAMPLE))
            tail = max(0, size_bytes - _CHUNK_SAMPLE)
            fh.seek(tail)
            h.update(fh.read(_CHUNK_SAMPLE))
        return h.hexdigest(), "sampled_256k_v1", None
    except OSError:
        return None, None, None


def compute_fast_fingerprint(abs_path: Path, size_bytes: int) -> str | None:
    """Backward-compatible wrapper returning fast_fingerprint (true raw SHA-256 for <=4 MiB)."""
    fp, _, _ = compute_file_fingerprints(abs_path, size_bytes)
    return fp


def _fast_dir_footprint(root: Path, max_entries: int = 25_000) -> tuple[int, int]:
    """Quick strictly read-only byte & file count inside a skipped build/vendored/PII folder (reparse-safe)."""
    total_files = 0
    total_bytes = 0
    stack: list[Path] = [root]
    visited = 0
    while stack and visited < max_entries:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    visited += 1
                    if visited > max_entries:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not is_reparse_point(entry.path):
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total_files += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total_files, total_bytes


# ---------------------------------------------------------------------------
# Multi-Round Version Lineage, Cross-Format & Companion Family Detection
# (Unified engine delegated to `artifact_families.py`)
# ---------------------------------------------------------------------------


def _extract_version_rank(name: str) -> tuple[int, int, int, int, int, int]:
    """Extract comparable numeric version rank from filename (delegated to `artifact_families`)."""
    return extract_version_rank(name)


def _normalize_lineage_cluster(project_id: str | None, parent_dir: str, name: str, ext: str) -> str | None:
    """Compute cross-directory named version chain key from optional profile rules; otherwise None."""
    from .taxonomy import get_taxonomy_rules

    rules = get_taxonomy_rules().get("lineage_cluster_rules")
    if not isinstance(rules, list) or not rules:
        return None
    low_name = name.lower()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        req_pid = rule.get("project_id")
        if req_pid and req_pid != project_id:
            continue
        req_exts = rule.get("exts") or []
        if req_exts and ext not in req_exts:
            continue
        kws = rule.get("keywords") or []
        key_tpl = str(rule.get("cluster_key") or "").strip()
        if key_tpl and any(str(k).lower() in low_name for k in kws if k):
            return key_tpl.replace("{ext}", ext)
    return None


def _detect_version_lineage(conn: sqlite3.Connection, workspace_id: str) -> tuple[int, int, int, list[str]]:
    """Detect unified version chains, cross-format export pairs, same-entity families, and human/agent overrides.

    Delegates normalization, CJK/ASCII revision collapse, junk isolation, and `human > agent > auto` override
    propagation to `artifact_families.py`, persists `artifact_lineage`, and backfills `files.version_group_id`.
    """
    ensure_files_summary_columns(conn)
    now = utc_now_iso()
    ov_reg = load_override_registry(conn, workspace_id=workspace_id)

    rows = conn.execute(
        """
        SELECT id, project_id, rel_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso,
               content_hash, full_sha256, archetype, is_regenerable, origin, review_state,
               adoption_state, verification_tier, verify_weight, is_canonical, version_group_id, metadata_json
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0;
        """,
        (workspace_id,),
    ).fetchall()

    fam = build_artifact_families(
        rows,
        overrides=ov_reg,
        named_cluster_fn=_normalize_lineage_cluster,
    )

    # Prune old family/version lineage rows for this workspace before rebuilding cleanly (keep `duplicate_of`)
    conn.execute(
        """
        DELETE FROM artifact_lineage
        WHERE relation IN ('supersedes', 'format_companion', 'entity_companion', 'curated_family')
          AND newer_file_id IN (SELECT id FROM files WHERE workspace_id = ?);
        """,
        (workspace_id,),
    )

    lineage_links = 0
    cluster_count = 0
    superseded_bytes = 0
    sample_paths: list[str] = []
    vgrp_map: dict[str, str] = {}
    fam_kind_map: dict[str, str] = {}

    # 1. Same-format multi-round version chains (`supersedes`)
    for ckey, members in fam.version_clusters.items():
        if len(members) < 2:
            continue
        cluster_count += 1
        vgrp_id = make_stable_id("vgrp", workspace_id, ckey)
        for mr in members:
            mfid = str(mr["id"])
            vgrp_map[mfid] = vgrp_id
            fam_kind_map[mfid] = "version_chain"

        ordered = select_family_canonical(members, overrides=ov_reg, prefer_format_priority=False)
        canonical = ordered[0]
        canonical_id = str(canonical["id"])

        if canonical["verification_tier"] in ("human_verified", "canonical") or ov_reg.is_human_or_agent_pinned(canonical_id):
            conn.execute(
                "UPDATE files SET is_canonical = 1, version_state = 'current' WHERE id = ?;",
                (canonical_id,),
            )
            conn.execute(
                "UPDATE search_docs SET is_canonical = 1 WHERE entity_kind = 'file' AND entity_id = ?;",
                (canonical_id,),
            )

        if len(sample_paths) < 12:
            sample_paths.append(f"{canonical['rel_path']} (supersedes {len(ordered) - 1} older)")

        for older in ordered[1:]:
            older_id = str(older["id"])
            if older_id == canonical_id:
                continue
            superseded_bytes += int(older["size_bytes"] or 0)
            reason = f"Superseded by latest canonical version '{canonical['name']}' in cluster {ckey}"
            conn.execute(
                """
                INSERT OR REPLACE INTO artifact_lineage (
                    cluster_key, older_file_id, newer_file_id, relation,
                    confidence, reason, valid_from, invalid_at, created_at
                ) VALUES (?, ?, ?, 'supersedes', 0.92, ?, ?, ?, ?);
                """,
                (
                    vgrp_id,
                    older_id,
                    canonical_id,
                    reason,
                    str(older["mtime_iso"]),
                    str(canonical["mtime_iso"]),
                    now,
                ),
            )
            lineage_links += 1
            if older["verification_tier"] != "human_verified" and not ov_reg.is_human_or_agent_pinned(older_id):
                conn.execute(
                    """
                    UPDATE files
                    SET is_canonical = 0,
                        verification_tier = 'superseded',
                        version_state = 'historical',
                        adoption_state = CASE WHEN adoption_state IN ('submitted','published') THEN adoption_state ELSE 'withdrawn' END,
                        verify_weight = MIN(verify_weight, 0.25)
                    WHERE id = ?;
                    """,
                    (older_id,),
                )
                conn.execute(
                    """
                    UPDATE search_docs
                    SET is_canonical = 0, verify_weight = MIN(verify_weight, 0.25)
                    WHERE entity_kind = 'file' AND entity_id = ?;
                    """,
                    (older_id,),
                )

    # 2. Same-directory cross-format companion pairs (`.docx`+`.pdf`, `.pptx`+`.pdf`, `.md`+`.html`)
    # NOTE: Never mark editable source documents as `superseded` or `is_canonical = 0`!
    for ckey, members in fam.cross_format_clusters.items():
        if len(members) < 2:
            continue
        cluster_count += 1
        vgrp_id = make_stable_id("vgrp", workspace_id, ckey)
        ordered = select_family_canonical(members, overrides=ov_reg, prefer_format_priority=True)
        primary = ordered[0]
        primary_id = str(primary["id"])
        for mr in ordered:
            mfid = str(mr["id"])
            vgrp_map[mfid] = vgrp_id
            fam_kind_map[mfid] = "cross_format"
        for comp in ordered[1:]:
            comp_id = str(comp["id"])
            if comp_id == primary_id:
                continue
            reason = f"Cross-format companion of '{primary['name']}' in family {ckey}"
            conn.execute(
                """
                INSERT OR REPLACE INTO artifact_lineage (
                    cluster_key, older_file_id, newer_file_id, relation,
                    confidence, reason, valid_from, invalid_at, created_at
                ) VALUES (?, ?, ?, 'format_companion', 0.95, ?, ?, NULL, ?);
                """,
                (
                    vgrp_id,
                    comp_id,
                    primary_id,
                    reason,
                    str(comp["mtime_iso"]),
                    now,
                ),
            )
            lineage_links += 1

    # 3. Same-directory same-entity companion families (e.g. equipment manual suites)
    for ckey, members in fam.entity_clusters.items():
        if len(members) < 2:
            continue
        cluster_count += 1
        efam_id = make_stable_id("efam", workspace_id, ckey)
        ordered = select_family_canonical(members, overrides=ov_reg, prefer_format_priority=True)
        primary = ordered[0]
        primary_id = str(primary["id"])
        for mr in ordered:
            mfid = str(mr["id"])
            vgrp_map.setdefault(mfid, efam_id)
            fam_kind_map.setdefault(mfid, "entity_companion")
        for comp in ordered[1:]:
            comp_id = str(comp["id"])
            if comp_id == primary_id:
                continue
            reason = f"Same-entity companion of '{primary['name']}' in family {ckey}"
            conn.execute(
                """
                INSERT OR REPLACE INTO artifact_lineage (
                    cluster_key, older_file_id, newer_file_id, relation,
                    confidence, reason, valid_from, invalid_at, created_at
                ) VALUES (?, ?, ?, 'entity_companion', 0.88, ?, ?, NULL, ?);
                """,
                (
                    efam_id,
                    comp_id,
                    primary_id,
                    reason,
                    str(comp["mtime_iso"]),
                    now,
                ),
            )
            lineage_links += 1

    # 4. Persistent Human/Agent curated family merges (`human > agent > auto`)
    for fam_id, members in fam.forced_clusters.items():
        if len(members) < 2:
            continue
        cluster_count += 1
        vgrp_id = make_stable_id("cfam", workspace_id, fam_id)
        forced_rep = ov_reg.family_representative.get(fam_id)
        ordered = select_family_canonical(
            members, overrides=ov_reg, prefer_format_priority=True, forced_rep_id=forced_rep
        )
        primary = ordered[0]
        primary_id = str(primary["id"])
        for mr in ordered:
            mfid = str(mr["id"])
            vgrp_map[mfid] = vgrp_id
            fam_kind_map[mfid] = "curated_override"
        for comp in ordered[1:]:
            comp_id = str(comp["id"])
            if comp_id == primary_id:
                continue
            reason = f"Curated family merge with '{primary['name']}' ({fam_id})"
            conn.execute(
                """
                INSERT OR REPLACE INTO artifact_lineage (
                    cluster_key, older_file_id, newer_file_id, relation,
                    confidence, reason, valid_from, invalid_at, created_at
                ) VALUES (?, ?, ?, 'curated_family', 1.0, ?, ?, NULL, ?);
                """,
                (
                    vgrp_id,
                    comp_id,
                    primary_id,
                    reason,
                    str(comp["mtime_iso"]),
                    now,
                ),
            )
            lineage_links += 1

    # Backfill `files.version_group_id` + `metadata_json` across all changed rows in workspace
    vgrp_updates: list[tuple[str, str, str]] = []
    for r in rows:
        fid_r = str(r["id"])
        target_vg = vgrp_map.get(fid_r, "")
        target_fk = fam_kind_map.get(fid_r, "")
        cur_vg = str(r["version_group_id"] or "")
        raw_meta = str(r["metadata_json"] or "{}")
        needs_meta_fk = bool(target_fk and f'"artifact_family_kind": "{target_fk}"' not in raw_meta)
        if target_vg != cur_vg or needs_meta_fk:
            try:
                meta_d = json.loads(raw_meta)
                if not isinstance(meta_d, dict):
                    meta_d = {}
            except Exception:
                meta_d = {}
            if target_vg:
                meta_d["version_group_id"] = target_vg
                if target_fk:
                    meta_d["artifact_family_kind"] = target_fk
            else:
                meta_d.pop("version_group_id", None)
                meta_d.pop("artifact_family_kind", None)
            vgrp_updates.append((target_vg, json.dumps(meta_d, ensure_ascii=False), fid_r))
    if vgrp_updates:
        conn.executemany(
            "UPDATE files SET version_group_id = ?, metadata_json = ? WHERE id = ?;",
            vgrp_updates,
        )

    return lineage_links, cluster_count, superseded_bytes, sample_paths


# ---------------------------------------------------------------------------
# Two-Stage Duplicate Detection: Fast Sample Screen -> True Full SHA-256 Verification
# ---------------------------------------------------------------------------

def _detect_duplicates(conn: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    """Detect exact full-SHA-256 verified duplicates (`>=512 B` for non-regenerable docs/tables/code, `>=100 KiB` bulk)."""
    now = utc_now_iso()
    ov_reg = load_override_registry(conn, workspace_id=workspace_id)
    rows = conn.execute(
        """
        SELECT id, rel_path, abs_path, name, ext, size_bytes, mtime_ns, mtime_iso,
               fast_fingerprint, fingerprint_algorithm, full_sha256,
               verification_tier, is_canonical, is_regenerable
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0 AND size_bytes >= ?;
        """,
        (workspace_id, SMALL_DOC_DEDUP_MIN_BYTES),
    ).fetchall()

    # Pre-group by exact size_bytes (filtering `<100 KiB` strictly to non-regenerable docs/tables/code so I/O stays tiny!)
    by_size: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        sz = int(r["size_bytes"] or 0)
        if sz < BULK_DEDUP_MIN_BYTES:
            if int(r["is_regenerable"] or 0) == 1:
                continue
            ext_l = str(r["ext"] or "").lower()
            if ext_l not in SMALL_DOC_DEDUP_EXTS:
                continue
        by_size[sz].append(r)

    # Stage 1: Compute/reuse fast_fingerprint (true raw SHA-256 for <=4 MiB, sampled for >4 MiB)
    fp_updates: list[tuple[str | None, str | None, str | None, str | None, str | None, str]] = []
    # Map (size_bytes, fast_fingerprint) -> list of (row, full_sha256)
    candidate_buckets: dict[tuple[int, str], list[tuple[sqlite3.Row, str | None]]] = defaultdict(list)

    for size_bytes, group in by_size.items():
        if len(group) < 2:
            continue
        for r in group:
            fp = r["fast_fingerprint"]
            algo = r["fingerprint_algorithm"]
            full_h = r["full_sha256"]
            # Upgrade legacy size-prefixed hashes or missing fingerprints cleanly
            if not fp or (size_bytes <= _FULL_HASH_LIMIT and (algo != "sha256_full" or not full_h)):
                fp, algo, full_h = compute_file_fingerprints(Path(str(r["abs_path"])), size_bytes)
                if fp:
                    verified_at = now if full_h else None
                    # content_hash stores full_sha256 when verified (strict compatibility with media_indexer!)
                    fp_updates.append((fp, algo, full_h, verified_at, full_h, str(r["id"])))
            if fp:
                candidate_buckets[(size_bytes, str(fp))].append((r, full_h))

    if fp_updates:
        conn.executemany(
            """
            UPDATE files
            SET fast_fingerprint = ?,
                fingerprint_algorithm = ?,
                full_sha256 = COALESCE(?, full_sha256),
                hash_verified_at = COALESCE(?, hash_verified_at),
                content_hash = COALESCE(?, content_hash)
            WHERE id = ?;
            """,
            fp_updates,
        )
        conn.commit()

    # Stage 2: For colliding (size_bytes, fast_fingerprint) buckets with >4 MiB files,
    # stream-verify true raw-byte full_sha256 within safe I/O budget.
    verified_groups: dict[str, list[sqlite3.Row]] = defaultdict(list)
    suspected_buckets: list[tuple[int, list[sqlite3.Row]]] = []
    full_hash_updates: list[tuple[str, str, str, str]] = []
    verified_budget_used = 0

    for (size_bytes, _fp), entries in candidate_buckets.items():
        if len(entries) < 2:
            continue

        if size_bytes <= _FULL_HASH_LIMIT:
            for r, full_h in entries:
                if full_h:
                    verified_groups[full_h].append(r)
            continue

        # Large >4 MiB collision bucket: verify full_sha256 if within safe byte limits
        bucket_need_bytes = sum(size_bytes for _r, fh in entries if not fh)
        can_verify = (
            size_bytes <= _MAX_VERIFY_DUP_FILE_BYTES
            and (verified_budget_used + bucket_need_bytes) <= _MAX_VERIFY_DUP_BUDGET_BYTES
        )
        if not can_verify:
            suspected_buckets.append((size_bytes, [r for r, _ in entries]))
            continue

        resolved_all = True
        local_by_full: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for r, full_h in entries:
            if not full_h:
                full_h = compute_full_sha256(Path(str(r["abs_path"])))
                if full_h:
                    verified_budget_used += size_bytes
                    full_hash_updates.append((full_h, now, full_h, str(r["id"])))
                else:
                    resolved_all = False
            if full_h:
                local_by_full[full_h].append(r)

        if resolved_all:
            for fh_val, grp in local_by_full.items():
                if len(grp) >= 2:
                    verified_groups[fh_val].extend(grp)
        else:
            suspected_buckets.append((size_bytes, [r for r, _ in entries]))

    if full_hash_updates:
        conn.executemany(
            """
            UPDATE files
            SET full_sha256 = ?, hash_verified_at = ?, content_hash = ?
            WHERE id = ?;
            """,
            full_hash_updates,
        )
        conn.commit()

    conn.execute(
        """
        DELETE FROM artifact_lineage
        WHERE relation = 'duplicate_of'
          AND newer_file_id IN (SELECT id FROM files WHERE workspace_id = ?);
        """,
        (workspace_id,),
    )

    dup_groups = 0
    extra_files = 0
    wasted_bytes = 0
    top_samples: list[tuple[int, str]] = []
    lineage_inserts: list[tuple[Any, ...]] = []
    dup_file_ids: list[str] = []

    for h, members in verified_groups.items():
        if len(members) < 2:
            continue
        dup_groups += 1
        extra = len(members) - 1
        size_b = int(members[0]["size_bytes"] or 0)
        wasted = extra * size_b
        extra_files += extra
        wasted_bytes += wasted

        ordered = sorted(members, key=lambda r: rank_duplicate_keeper(r, overrides=ov_reg), reverse=True)
        keeper = ordered[0]
        if wasted >= 10 * 1024 * 1024:
            top_samples.append((wasted, f"{keeper['rel_path']} ({len(ordered)}x, {wasted / (1024**2):.1f} MiB verified)"))

        for dup in ordered[1:]:
            dup_fid = str(dup["id"])
            if not ov_reg.is_human_or_agent_pinned(dup_fid):
                dup_file_ids.append(dup_fid)
            dup_ext = str(dup["ext"] or "").lower()
            if (size_b >= 1024 * 1024 or dup_ext in SMALL_DOC_DEDUP_EXTS) and len(lineage_inserts) < 3500:
                lineage_inserts.append(
                    (
                        f"dup::{h[:12]}",
                        dup_fid,
                        str(keeper["id"]),
                        f"SHA-256 verified exact duplicate ({size_b:,} bytes) of {keeper['rel_path']}",
                        str(dup["mtime_iso"]),
                        now,
                    )
                )

    if dup_file_ids:
        conn.executemany(
            "UPDATE files SET version_state = 'duplicate' WHERE id = ? AND verification_tier != 'human_verified';",
            [(fid,) for fid in dup_file_ids],
        )

    if lineage_inserts:
        conn.executemany(
            """
            INSERT OR REPLACE INTO artifact_lineage (
                cluster_key, older_file_id, newer_file_id, relation,
                confidence, reason, valid_from, created_at
            ) VALUES (?, ?, ?, 'duplicate_of', 1.0, ?, ?, ?);
            """,
            lineage_inserts,
        )

    # Summarize unverified suspected duplicates (explicitly kept out of confirmed reclaimable space)
    suspected_groups = len(suspected_buckets)
    suspected_extra = sum(len(m) - 1 for _, m in suspected_buckets)
    suspected_bytes = sum((len(m) - 1) * sb for sb, m in suspected_buckets)
    suspected_samples = [
        f"{m[0]['rel_path']} ({len(m)}x, {((len(m) - 1) * sb) / (1024**2):.1f} MiB suspected)"
        for sb, m in sorted(suspected_buckets, key=lambda x: (len(x[1]) - 1) * x[0], reverse=True)[:10]
    ]

    top_samples.sort(key=lambda x: x[0], reverse=True)
    return {
        "dup_groups": dup_groups,
        "extra_files": extra_files,
        "wasted_bytes": wasted_bytes,
        "samples": [s for _, s in top_samples[:12]],
        "suspected_groups": suspected_groups,
        "suspected_extra": suspected_extra,
        "suspected_bytes": suspected_bytes,
        "suspected_samples": suspected_samples,
    }


# ---------------------------------------------------------------------------
# Hygiene Findings Persistence
# ---------------------------------------------------------------------------

def _upsert_hygiene_finding(
    conn: sqlite3.Connection,
    *,
    finding_id: str,
    workspace_id: str,
    project_id: str | None,
    finding_type: str,
    severity: str,
    title: str,
    detail: str,
    wasted_bytes: int,
    item_count: int,
    sample_paths: list[str],
    recommendation: str,
    detected_at: str,
) -> None:
    eff_project_id: str | None = project_id
    if eff_project_id:
        pr_chk = conn.execute(
            "SELECT 1 FROM projects WHERE id = ? AND workspace_id = ?;",
            (eff_project_id, workspace_id),
        ).fetchone()
        if pr_chk is None:
            eff_project_id = None
    conn.execute(
        """
        INSERT INTO hygiene_findings (
            id, workspace_id, project_id, finding_type, severity, title, detail,
            wasted_bytes, item_count, sample_paths_json, recommendation, is_dismissed, detected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        ON CONFLICT(id) DO UPDATE SET
            project_id = excluded.project_id,
            severity = excluded.severity,
            title = excluded.title,
            detail = excluded.detail,
            wasted_bytes = excluded.wasted_bytes,
            item_count = excluded.item_count,
            sample_paths_json = excluded.sample_paths_json,
            recommendation = excluded.recommendation,
            detected_at = excluded.detected_at;
        """,
        (
            finding_id,
            workspace_id,
            eff_project_id,
            finding_type,
            severity,
            title,
            detail,
            int(wasted_bytes),
            int(item_count),
            json.dumps(sample_paths[:20], ensure_ascii=False),
            recommendation,
            detected_at,
        ),
    )


# ---------------------------------------------------------------------------
# Project Rollups & Project-Level Search Docs
# ---------------------------------------------------------------------------

def _rollup_project_stats(conn: sqlite3.Connection, workspace_id: str) -> None:
    """Compute file counts, sizes, signal-only velocities/sparklines/last_activity_at, and canonical file IDs per project."""
    now_dt = datetime.now(timezone.utc)
    ov_reg = load_override_registry(conn, workspace_id=workspace_id)

    projects = conn.execute(
        "SELECT id, parent_id, name, short_label, summary, domain, verify_tier, open_loops_json, tags_json FROM projects WHERE workspace_id = ?;",
        (workspace_id,),
    ).fetchall()
    proj_ids = {str(p["id"]) for p in projects}
    children_map: dict[str, list[str]] = defaultdict(list)
    for p in projects:
        if p["parent_id"]:
            children_map[str(p["parent_id"])].append(str(p["id"]))

    file_rows = conn.execute(
        """
        SELECT id, project_id, rel_path, name, ext, size_bytes, mtime_ns, mtime_iso, modality, archetype,
               verification_tier, verify_weight, is_canonical, is_regenerable,
               origin, review_state, version_state, adoption_state
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0 AND project_id IS NOT NULL;
        """,
        (workspace_id,),
    ).fetchall()

    # Anchor 30-day sparkline window to max(now, max signal file mtime) so junk spikes never shift the window
    max_sig_ns = 0
    max_any_ns = 0
    signal_flags: list[bool] = []
    for r in file_rows:
        mns = int(r["mtime_ns"] or 0)
        if mns > max_any_ns:
            max_any_ns = mns
        is_sig = is_signal_file_for_rollup(r, overrides=ov_reg)
        signal_flags.append(is_sig)
        if is_sig and mns > max_sig_ns:
            max_sig_ns = mns

    anchor_ns = max_sig_ns or max_any_ns
    if anchor_ns > 0:
        max_dt = datetime.fromtimestamp(anchor_ns / 1e9, tz=timezone.utc)
        ref_dt = max(now_dt, max_dt) if (max_dt - now_dt).days <= 2 else now_dt
    else:
        ref_dt = now_dt

    t7 = int((ref_dt - timedelta(days=7)).timestamp() * 1e9)
    t30 = int((ref_dt - timedelta(days=30)).timestamp() * 1e9)
    t90 = int((ref_dt - timedelta(days=90)).timestamp() * 1e9)
    day0_ts = (ref_dt - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    stats: dict[str, dict[str, Any]] = {
        pid: {
            "file_count": 0,
            "active_size_bytes": 0,
            "doc_count": 0,
            "media_count": 0,
            "slide_count": 0,
            "velocity_7d": 0,
            "velocity_30d": 0,
            "velocity_90d": 0,
            "sparkline": [0] * 30,
            "last_activity_ns": 0,
            "last_activity_iso": None,
            "fallback_activity_ns": 0,
            "fallback_activity_iso": None,
            "canon_candidates": [],  # (is_pinned_or_sub, verify_weight, mtime_ns, file_id)
        }
        for pid in proj_ids
    }

    for r, is_sig in zip(file_rows, signal_flags):
        pid = str(r["project_id"])
        st = stats.get(pid)
        if st is None:
            continue
        sz = int(r["size_bytes"] or 0)
        mns = int(r["mtime_ns"] or 0)
        mod = str(r["modality"] or "")
        fid = str(r["id"])

        st["file_count"] += 1
        st["active_size_bytes"] += sz
        if mod == "doc":
            st["doc_count"] += 1
        elif mod == "media":
            st["media_count"] += 1
        elif mod == "slide":
            st["slide_count"] += 1

        if mns > st["fallback_activity_ns"]:
            st["fallback_activity_ns"] = mns
            st["fallback_activity_iso"] = str(r["mtime_iso"])

        # Strictly exclude regenerable/AI-junk/vendored/duplicates/rejected files from recency & sparkline velocity!
        if is_sig:
            if mns >= t7:
                st["velocity_7d"] += 1
            if mns >= t30:
                st["velocity_30d"] += 1
                day_idx = int((mns / 1e9 - day0_ts) // 86400)
                if 0 <= day_idx < 30:
                    st["sparkline"][day_idx] += 1
            if mns >= t90:
                st["velocity_90d"] += 1

            if mns > st["last_activity_ns"]:
                st["last_activity_ns"] = mns
                st["last_activity_iso"] = str(r["mtime_iso"])

            if (int(r["is_canonical"] or 0) == 1 and float(r["verify_weight"] or 0.0) >= 0.75) or ov_reg.is_human_or_agent_pinned(fid):
                is_sub = 2 if ov_reg.is_human_or_agent_pinned(fid) else (1 if str(r["adoption_state"] or "") in ("submitted", "published") else 0)
                st["canon_candidates"].append((is_sub, float(r["verify_weight"] or 0.0), mns, fid))

    # Roll up child project metrics into umbrella parent projects
    for parent_id, child_ids in children_map.items():
        pst = stats.get(parent_id)
        if pst is None:
            continue
        for cid in child_ids:
            cst = stats.get(cid)
            if cst is None:
                continue
            pst["file_count"] += cst["file_count"]
            pst["active_size_bytes"] += cst["active_size_bytes"]
            pst["doc_count"] += cst["doc_count"]
            pst["media_count"] += cst["media_count"]
            pst["slide_count"] += cst["slide_count"]
            pst["velocity_7d"] += cst["velocity_7d"]
            pst["velocity_30d"] += cst["velocity_30d"]
            pst["velocity_90d"] += cst["velocity_90d"]
            for i in range(30):
                pst["sparkline"][i] += cst["sparkline"][i]
            if cst["last_activity_ns"] > pst["last_activity_ns"]:
                pst["last_activity_ns"] = cst["last_activity_ns"]
                pst["last_activity_iso"] = cst["last_activity_iso"]
            if cst["fallback_activity_ns"] > pst["fallback_activity_ns"]:
                pst["fallback_activity_ns"] = cst["fallback_activity_ns"]
                pst["fallback_activity_iso"] = cst["fallback_activity_iso"]
            child_sorted = sorted(cst["canon_candidates"], key=lambda x: (x[0], x[1], x[2]), reverse=True)
            pst["canon_candidates"].extend(child_sorted[:5])

    now_iso = utc_now_iso()
    for p in projects:
        pid = str(p["id"])
        st = stats[pid]
        eff_last_iso = st["last_activity_iso"] or st["fallback_activity_iso"]
        st["canon_candidates"].sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        seen_ids: set[str] = set()
        top_canon: list[str] = []
        for _, _, _, fid in st["canon_candidates"]:
            if fid not in seen_ids:
                seen_ids.add(fid)
                top_canon.append(fid)
                if len(top_canon) >= 8:
                    break

        conn.execute(
            """
            UPDATE projects SET
                file_count = ?,
                active_size_bytes = ?,
                doc_count = ?,
                media_count = ?,
                slide_count = ?,
                velocity_7d = ?,
                velocity_30d = ?,
                velocity_90d = ?,
                sparkline_30d_json = ?,
                last_activity_at = COALESCE(?, last_activity_at),
                canonical_file_ids_json = ?,
                updated_at = ?
            WHERE id = ?;
            """,
            (
                st["file_count"],
                st["active_size_bytes"],
                st["doc_count"],
                st["media_count"],
                st["slide_count"],
                st["velocity_7d"],
                st["velocity_30d"],
                st["velocity_90d"],
                json.dumps(st["sparkline"]),
                eff_last_iso,
                json.dumps(top_canon),
                now_iso,
                pid,
            ),
        )

        # Upsert project into unified search_docs for instant project search
        tags = json.loads(p["tags_json"] or "[]")
        loops = json.loads(p["open_loops_json"] or "[]")
        path_rows = conn.execute(
            "SELECT rel_path FROM project_paths WHERE project_id = ? ORDER BY match_priority ASC;",
            (pid,),
        ).fetchall()
        safe_paths = [
            str(pr["rel_path"])
            for pr in path_rows
            if not is_privacy_excluded(str(pr["rel_path"]))[0]
        ]
        rel_paths_str = " ".join(safe_paths)
        body_text = " ".join(tags) + "\n" + "\n".join(loops) + "\n" + rel_paths_str
        upsert_search_doc(
            conn,
            entity_kind="project",
            entity_id=pid,
            workspace_id=workspace_id,
            project_id=pid,
            domain=str(p["domain"]),
            modality="project",
            title=str(p["name"]),
            subtitle=str(p["short_label"]),
            abstract=str(p["summary"]),
            body=body_text[:MAX_FTS_BODY_CHARS],
            jieba_tokens=tokenize_for_fts(f"{p['name']} {p['short_label']} {p['summary']} {body_text}"),
            rel_path=safe_paths[0] if safe_paths else "",
            abs_path="",
            verify_weight=float(p["verify_tier"]),
            is_canonical=1,
            is_excluded=0,
            updated_at=eff_last_iso or now_iso,
            content_hash=make_stable_id(pid, str(p["summary"]), body_text),
        )


# ---------------------------------------------------------------------------
# Main Public Entry Point: scan_workspace
# ---------------------------------------------------------------------------

def scan_workspace(
    conn: sqlite3.Connection,
    workspace_id: str = DEFAULT_CORPUS_WORKSPACE_ID,
    extract_text: bool = True,
) -> dict[str, Any]:
    """Strictly read-only incremental scan of a corpus workspace.

    Updates `files`, `artifact_lineage`, `hygiene_findings`, `search_docs`, `projects`, and `workspaces`.
    Returns: {scanned_files, excluded_files, new_or_updated, lineage_links, hygiene_count, elapsed_s}.
    """
    t0 = time.perf_counter()
    try:
        conn.execute("PRAGMA busy_timeout = 120000;")
    except sqlite3.Error:
        pass
    ensure_migrations(conn)
    ensure_files_summary_columns(conn)
    ensure_human_summary_cache_table(conn)

    # Preload persistent LLM-polished human summaries (disk + SQLite table) so re-scans always preserve them
    llm_summary_cache: dict[str, tuple[str, str]] = {}
    for fid_k, entry_v in load_disk_summary_cache().items():
        llm_summary_cache[fid_k] = (str(entry_v.get("source_revision") or ""), str(entry_v.get("summary_zh") or ""))
    try:
        for cr in conn.execute("SELECT file_id, source_revision, summary_zh FROM human_summary_cache;").fetchall():
            if cr["summary_zh"]:
                llm_summary_cache[str(cr["file_id"])] = (str(cr["source_revision"] or ""), str(cr["summary_zh"]))
    except sqlite3.Error:
        pass
    ws = conn.execute(
        "SELECT id, root_path, domain, kind FROM workspaces WHERE id = ?;",
        (workspace_id,),
    ).fetchone()
    if ws is None:
        raise ValueError(f"Unknown workspace_id: {workspace_id}")

    root_path = Path(str(ws["root_path"]))
    ws_domain = str(ws["domain"])
    if not root_path.exists() or not root_path.is_dir():
        return {
            "scanned_files": 0,
            "excluded_files": 0,
            "new_or_updated": 0,
            "lineage_links": 0,
            "hygiene_count": 0,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    # Seed any taxonomy_profile.json projects targeting this workspace BEFORE auto-discovery
    seed_projects(conn, workspace_id)
    auto_discover_unrecognized_projects(conn, workspace_id, root_path, domain=ws_domain)

    matcher = ProjectPathMatcher.from_db(conn, workspace_id)
    explicit_project_rel_prefixes: set[str] = {
        str(r["rel_path"]).replace("\\", "/").strip("/").lower()
        for r in conn.execute(
            "SELECT rel_path FROM project_paths WHERE workspace_id = ?;",
            (workspace_id,),
        ).fetchall()
        if str(r["rel_path"] or "").strip()
    }
    proj_domain_rows = conn.execute(
        "SELECT id, domain FROM projects WHERE workspace_id = ?;", (workspace_id,)
    ).fetchall()
    proj_domains: dict[str, str] = {str(r["id"]): str(r["domain"]) for r in proj_domain_rows}

    # Preload authoritative user file decisions (latest decision per file_id wins)
    file_decisions_map: dict[str, dict[str, Any]] = {}
    try:
        for dr in conn.execute(
            """
            SELECT file_id, review_state, adoption_state, note, decided_at, source
            FROM file_decisions
            ORDER BY decided_at ASC, id ASC;
            """
        ).fetchall():
            file_decisions_map[str(dr["file_id"])] = {
                "review_state": dr["review_state"],
                "adoption_state": dr["adoption_state"],
                "note": dr["note"],
                "decided_at": dr["decided_at"],
                "source": dr["source"],
            }
    except sqlite3.Error:
        pass

    # Preload existing file signatures for fast incremental skipping & in-place invalidation
    # tuple: (id, mtime_ns, size_bytes, project_id, is_excluded, verification_tier, is_canonical,
    #         one_line_abstract, source_revision, origin, review_state, adoption_state, extracted_text_preview)
    existing_map: dict[str, tuple[Any, ...]] = {}
    for r in conn.execute(
        """
        SELECT id, rel_path, mtime_ns, size_bytes, project_id, is_excluded,
               verification_tier, is_canonical, one_line_abstract, source_revision,
               origin, review_state, adoption_state, extracted_text_preview
        FROM files
        WHERE workspace_id = ?;
        """,
        (workspace_id,),
    ).fetchall():
        existing_map[str(r["rel_path"])] = (
            str(r["id"]),
            int(r["mtime_ns"]),
            int(r["size_bytes"]),
            r["project_id"],
            int(r["is_excluded"]),
            str(r["verification_tier"] or ""),
            int(r["is_canonical"]),
            str(r["one_line_abstract"] or ""),
            str(r["source_revision"] or ""),
            str(r["origin"] or ""),
            str(r["review_state"] or ""),
            str(r["adoption_state"] or ""),
            r["extracted_text_preview"],
        )

    now_iso = utc_now_iso()
    seen_rel_paths: set[str] = set()
    failed_dirs: list[str] = []
    scanned_files = 0
    excluded_files = 0
    new_or_updated = 0
    total_active_bytes = 0
    csv_dat_extracted = 0
    _MAX_CSV_DAT_PER_SCAN = 1500

    # Hygiene accumulators
    reparse_junctions: list[str] = []
    secret_paths: list[tuple[str, int]] = []
    pii_paths: list[str] = []
    pii_files = 0
    pii_bytes = 0
    sync_conflicts: list[str] = []
    sync_conflict_bytes = 0
    office_locks: list[str] = []
    office_lock_bytes = 0
    redundant_build_paths: list[str] = []
    redundant_build_files = 0
    redundant_build_bytes = 0
    vendored_paths: list[str] = []
    vendored_files = 0
    vendored_bytes = 0
    stray_url_paths: list[str] = []
    stray_root_paths: list[str] = []
    stray_root_bytes = 0
    stale_archives: list[str] = []
    stale_archive_bytes = 0

    # Track sibling dir names per parent to spot zip-next-to-extracted-folder
    dir_names_by_parent: dict[str, set[str]] = defaultdict(set)
    candidate_archives: list[tuple[str, str, str, int]] = []  # (parent_rel, stem_low, rel_path, size)

    # Batch buffers for fast SQLite inserts & in-place invalidation
    file_upserts: list[tuple[Any, ...]] = []
    search_upserts: list[dict[str, Any]] = []
    search_deletes: list[str] = []
    invalidated_slide_file_ids: list[str] = []
    img_evidence_upserts: list[tuple[Any, ...]] = []
    ocr_budget_left = [120]  # bounded fresh OCR per incremental scan (mutable cell for closure-free decrement)
    ensure_image_evidence_cache_table(conn)
    img_evidence_cache_map: dict[str, dict[str, Any]] = {}
    for _ier in conn.execute(
        "SELECT file_id, source_revision, visual_kind, ocr_text, exif_camera, has_red_markup, width_px, height_px FROM image_evidence_cache;"
    ).fetchall():
        img_evidence_cache_map[str(_ier["file_id"])] = {
            "source_revision": str(_ier["source_revision"] or ""),
            "visual_kind": str(_ier["visual_kind"] or ""),
            "ocr_text": str(_ier["ocr_text"] or ""),
            "exif_camera": str(_ier["exif_camera"] or ""),
            "has_red_markup": bool(_ier["has_red_markup"]),
            "width_px": int(_ier["width_px"] or 0),
            "height_px": int(_ier["height_px"] or 0),
        }
    conn.commit()

    def _flush_batches() -> None:
        nonlocal file_upserts, search_upserts, search_deletes, invalidated_slide_file_ids, img_evidence_upserts
        if img_evidence_upserts:
            conn.executemany(
                """
                INSERT OR REPLACE INTO image_evidence_cache (
                    file_id, source_revision, visual_kind, ocr_text, exif_camera,
                    has_red_markup, width_px, height_px, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                img_evidence_upserts,
            )
            img_evidence_upserts = []
        if file_upserts:
            conn.executemany(
                """
                INSERT INTO files (
                    id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                    size_bytes, mtime_ns, mtime_iso, content_hash, archetype, modality,
                    verification_tier, verify_weight, is_canonical, is_regenerable,
                    is_excluded, exclude_reason, one_line_abstract, extracted_text_preview,
                    page_count, metadata_json, indexed_at,
                    fast_fingerprint, fingerprint_algorithm, full_sha256, hash_verified_at,
                    source_revision, origin, review_state, version_state, adoption_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_id, rel_path) DO UPDATE SET
                    project_id = excluded.project_id,
                    abs_path = excluded.abs_path,
                    parent_dir = excluded.parent_dir,
                    name = excluded.name,
                    ext = excluded.ext,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    mtime_iso = excluded.mtime_iso,
                    content_hash = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.content_hash
                        ELSE COALESCE(excluded.content_hash, files.content_hash)
                    END,
                    fast_fingerprint = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.fast_fingerprint
                        ELSE COALESCE(excluded.fast_fingerprint, files.fast_fingerprint)
                    END,
                    fingerprint_algorithm = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.fingerprint_algorithm
                        ELSE COALESCE(excluded.fingerprint_algorithm, files.fingerprint_algorithm)
                    END,
                    full_sha256 = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.full_sha256
                        ELSE COALESCE(excluded.full_sha256, files.full_sha256)
                    END,
                    hash_verified_at = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.hash_verified_at
                        ELSE COALESCE(excluded.hash_verified_at, files.hash_verified_at)
                    END,
                    source_revision = excluded.source_revision,
                    archetype = excluded.archetype,
                    modality = excluded.modality,
                    verification_tier = excluded.verification_tier,
                    verify_weight = excluded.verify_weight,
                    is_canonical = excluded.is_canonical,
                    is_regenerable = excluded.is_regenerable,
                    is_excluded = excluded.is_excluded,
                    exclude_reason = excluded.exclude_reason,
                    origin = excluded.origin,
                    review_state = excluded.review_state,
                    version_state = excluded.version_state,
                    adoption_state = excluded.adoption_state,
                    one_line_abstract = CASE
                        WHEN excluded.is_excluded = 1 THEN ''
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.one_line_abstract
                        WHEN excluded.one_line_abstract != '' THEN excluded.one_line_abstract
                        ELSE files.one_line_abstract
                    END,
                    extracted_text_preview = CASE
                        WHEN excluded.is_excluded = 1 THEN ''
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.extracted_text_preview
                        WHEN excluded.extracted_text_preview != '' THEN excluded.extracted_text_preview
                        ELSE files.extracted_text_preview
                    END,
                    page_count = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.page_count
                        ELSE COALESCE(excluded.page_count, files.page_count)
                    END,
                    metadata_json = CASE
                        WHEN files.source_revision IS NOT excluded.source_revision THEN excluded.metadata_json
                        WHEN excluded.metadata_json != '{}' THEN excluded.metadata_json
                        ELSE files.metadata_json
                    END,
                    indexed_at = excluded.indexed_at;
                """,
                file_upserts,
            )
            file_upserts = []
        if invalidated_slide_file_ids:
            for sfid in invalidated_slide_file_ids:
                slide_rows = conn.execute(
                    "SELECT id FROM ppt_slides WHERE file_id = ?;", (sfid,)
                ).fetchall()
                for sr in slide_rows:
                    delete_search_doc(conn, "slide", str(sr["id"]))
                conn.execute("DELETE FROM ppt_slides WHERE file_id = ?;", (sfid,))
            invalidated_slide_file_ids = []
        for sdoc in search_upserts:
            upsert_search_doc(conn, **sdoc)
        search_upserts = []
        for fid in search_deletes:
            delete_search_doc(conn, "file", fid)
        search_deletes = []
        conn.commit()

    # Deferred directory footprint paths (only walked if we actually update hygiene_findings!)
    deferred_pii_dirs: list[tuple[Path, str]] = []
    deferred_build_dirs: list[tuple[Path, str]] = []
    deferred_vendored_dirs: list[tuple[Path, str]] = []
    existing_hygiene_pre = int(
        conn.execute(
            "SELECT COUNT(*) FROM hygiene_findings WHERE workspace_id = ?;",
            (workspace_id,),
        ).fetchone()[0]
    )

    stack: list[tuple[Path, str]] = [(root_path, "")]
    while stack:
        cur_dir, cur_rel = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                entries = list(it)
        except OSError:
            # Record failed directory so stale-file pruning NEVER deletes unreadable subtrees!
            failed_dirs.append(cur_rel)
            continue

        for entry in entries:
            name = entry.name
            rel_posix = f"{cur_rel}/{name}" if cur_rel else name

            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue

            if is_dir:
                dir_names_by_parent[cur_rel].add(name.lower())

                # CRITICAL GUARD 1: NTFS reparse points / directory junctions
                if is_reparse_point(entry.path):
                    reparse_junctions.append(rel_posix)
                    continue

                # URL-encoded stray bug check
                if "%20" in name:
                    stray_url_paths.append(rel_posix)

                # CRITICAL GUARD 2: Hard privacy-excluded directories (never read contents!)
                priv_dir, priv_reason = is_privacy_excluded(rel_posix)
                if priv_dir:
                    deferred_pii_dirs.append((Path(entry.path), rel_posix))
                    continue

                # Heavy/vendored/temp/scratch directory skips
                rel_low_dir = rel_posix.lower()
                is_explicit_proj_dir = any(
                    ep == rel_low_dir or ep.startswith(rel_low_dir + "/")
                    for ep in explicit_project_rel_prefixes
                )
                skip_dir, skip_reason = should_skip_dir(name, rel_posix)
                if not skip_dir and not is_explicit_proj_dir and cur_rel == "" and name.startswith("_"):
                    skip_dir, skip_reason = True, "root_scratch_dir"
                if skip_dir:
                    low_rel = rel_posix.lower()
                    if any(
                        k in low_rel
                        for k in ("/dist", "/portable", "/release_", ".codex-build")
                    ):
                        deferred_build_dirs.append((Path(entry.path), rel_posix))
                    elif skip_reason in (
                        "vendored_dump",
                        "root_scratch_dir",
                        "skip_dir:.tmp_pdfium",
                        "skip_dir:.mse-plot",
                        "skip_dir:.dsh-vision-router",
                        "skip_dir:src_dump",
                    ) or (
                        skip_reason
                        and skip_reason.startswith(("skip_prefix:", "hidden_dot_dir:", "skip_pattern:"))
                    ):
                        deferred_vendored_dirs.append((Path(entry.path), rel_posix))
                    continue

                stack.append((Path(entry.path), rel_posix))
                continue

            # Regular file entry
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            size_bytes = int(st.st_size)
            mtime_ns = int(st.st_mtime_ns)
            ext = Path(name).suffix.lower()
            prev = existing_map.get(rel_posix)
            src_rev = f"{size_bytes}:{mtime_ns}"

            # CRITICAL GUARD 3 (runs BEFORE fast-skip so policy tightening immediately quarantines existing rows!):
            # Privacy-excluded file (NEVER read content!)
            priv_file, priv_reason = is_privacy_excluded(rel_posix)
            if priv_file:
                excluded_files += 1
                if priv_reason == "secret_exposure":
                    secret_paths.append((rel_posix, size_bytes))
                else:
                    pii_paths.append(rel_posix)
                    pii_files += 1
                    pii_bytes += size_bytes
                fid = make_stable_id(workspace_id, rel_posix)
                pid = matcher.match(rel_posix)
                seen_rel_paths.add(rel_posix)
                if prev is None or prev[4] != 1 or prev[1] != mtime_ns or prev[2] != size_bytes or (prev[12] or "") != "":
                    new_or_updated += 1
                    mtime_iso = datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    file_upserts.append(
                        (
                            fid, workspace_id, pid, rel_posix, entry.path, cur_rel, name, ext,
                            size_bytes, mtime_ns, mtime_iso, None, "other", "doc",
                            "excluded", 0.0, 0, 0, 1, priv_reason or "pii_excluded", "", "", None, "{}", now_iso,
                            None, None, None, None, src_rev, "human", "unknown", "current", "withdrawn",
                        )
                    )
                    search_deletes.append(fid)
                continue

            # CRITICAL GUARD 3b (runs BEFORE scratch & fast-skip): OS junk, Office locks, temp files, Syncthing conflicts
            skip_file, skip_f_reason = should_skip_filename(name)
            if skip_file:
                if skip_f_reason == "os_junk":
                    continue
                if skip_f_reason in ("office_lock", "temp_file"):
                    office_locks.append(rel_posix)
                    office_lock_bytes += size_bytes
                    continue
                if skip_f_reason == "sync_conflict":
                    sync_conflicts.append(f"{rel_posix} ({size_bytes / (1024**2):.1f} MiB)")
                    sync_conflict_bytes += size_bytes
                    excluded_files += 1
                    # Record in files with is_excluded=1 so FolderExplorer Clutter mode can surface it, never in search_docs
                    fid = make_stable_id(workspace_id, rel_posix)
                    pid = matcher.match(rel_posix)
                    seen_rel_paths.add(rel_posix)
                    if prev is None or prev[1] != mtime_ns or prev[2] != size_bytes or prev[4] != 1:
                        new_or_updated += 1
                        mtime_iso = datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        file_upserts.append(
                            (
                                fid, workspace_id, pid, rel_posix, entry.path, cur_rel, name, ext,
                                size_bytes, mtime_ns, mtime_iso, None, "other", "doc",
                                "superseded", 0.0, 0, 0, 1, "sync_conflict", "", "", None, "{}", now_iso,
                                None, None, None, None, src_rev, "unknown", "unreviewed", "duplicate", "withdrawn",
                            )
                        )
                        search_deletes.append(fid)
                    continue

            # CRITICAL GUARD 4 (runs BEFORE fast-skip!): Workspace-root scratch dumps & general-workspace *.log files
            if is_workspace_scratch_dump(rel_posix, name, ext, ws_domain):
                excluded_files += 1
                fid = make_stable_id(workspace_id, rel_posix)
                pid = matcher.match(rel_posix)
                seen_rel_paths.add(rel_posix)
                if prev is None or prev[4] != 1 or prev[1] != mtime_ns or prev[2] != size_bytes or (prev[12] or "") != "":
                    new_or_updated += 1
                    mtime_iso = datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    file_upserts.append(
                        (
                            fid, workspace_id, pid, rel_posix, entry.path, cur_rel, name, ext,
                            size_bytes, mtime_ns, mtime_iso, None, "ai_dump", "doc",
                            "excluded", 0.0, 0, 1, 1, "scratch_dump", "", "", None, "{}", now_iso,
                            None, None, None, None, src_rev, "unknown", "unreviewed", "current", "withdrawn",
                        )
                    )
                    search_deletes.append(fid)
                continue

            # ULTRA-FAST PATH: already-indexed active file with identical (mtime_ns, size_bytes) and no override decision!
            if (
                prev is not None
                and prev[4] == 0
                and prev[1] == mtime_ns
                and prev[2] == size_bytes
                and prev[8] == src_rev
                and prev[7]
                and prev[12] is not None
                and prev[0] not in file_decisions_map
            ):
                scanned_files += 1
                total_active_bytes += size_bytes
                seen_rel_paths.add(rel_posix)
                if cur_rel == "":
                    stray_root_paths.append(f"{rel_posix} ({size_bytes / (1024**2):.1f} MiB)")
                    stray_root_bytes += size_bytes
                if ext in (".zip", ".7z", ".rar") and size_bytes >= 500 * 1024 * 1024:
                    stale_archives.append(f"{rel_posix} ({size_bytes / (1024**3):.2f} GiB stale snapshot)")
                    stale_archive_bytes += size_bytes
                elif ext in (".zip", ".7z", ".rar") and size_bytes >= 50 * 1024 * 1024:
                    candidate_archives.append((cur_rel, Path(name).stem.lower(), rel_posix, size_bytes))
                continue

            # Active file
            scanned_files += 1
            total_active_bytes += size_bytes
            seen_rel_paths.add(rel_posix)

            # Root stray files & large stale archives tracking
            if cur_rel == "":
                stray_root_paths.append(f"{rel_posix} ({size_bytes / (1024**2):.1f} MiB)")
                stray_root_bytes += size_bytes
            if ext in (".zip", ".7z", ".rar") and size_bytes >= 500 * 1024 * 1024:
                stale_archives.append(f"{rel_posix} ({size_bytes / (1024**3):.2f} GiB stale snapshot)")
                stale_archive_bytes += size_bytes
            elif ext in (".zip", ".7z", ".rar") and size_bytes >= 50 * 1024 * 1024:
                candidate_archives.append((cur_rel, Path(name).stem.lower(), rel_posix, size_bytes))

            fid = make_stable_id(workspace_id, rel_posix)
            pid = matcher.match(rel_posix)
            src_rev = f"{size_bytes}:{mtime_ns}"
            decision = file_decisions_map.get(fid)
            cached_ev_pre = img_evidence_cache_map.get(fid)
            pre_visual_kind = (
                str(cached_ev_pre.get("visual_kind") or "")
                if cached_ev_pre is not None and cached_ev_pre.get("source_revision") == src_rev
                else ""
            )
            cls = classify_file(
                rel_posix,
                name,
                ext,
                size_bytes=size_bytes,
                project_id=pid,
                decision=decision,
                visual_kind=pre_visual_kind,
            )
            f_domain = proj_domains.get(pid, ws_domain) if pid else ws_domain

            # Decide whether to extract text & index into search_docs
            should_search_index = (
                cls.verification_tier in ("human_verified", "canonical", "reference", "ai_draft")
                and cls.deliverable_role != "vendored_env"
                and cls.is_regenerable == 0
                and cls.archetype not in ("binary_lib", "qa_render", "archive")
                and ext not in (".svg", ".ico")
            )

            is_csv_dat_extract = (
                ext in (".csv", ".dat")
                and f_domain == "research"
                and cls.is_regenerable == 0
                and size_bytes <= 50 * 1024 * 1024
            )
            should_extract = (
                extract_text
                and should_search_index
                and (
                    (
                        ext in (
                            ".md", ".txt", ".py", ".tex", ".rst", ".html", ".htm",
                            ".docx", ".doc", ".rtf", ".odt",
                            ".pptx", ".ppt", ".xlsx", ".xls", ".ods",
                            ".opju", ".yaml", ".yml", ".toml", ".jsonl", ".eml", ".bib",
                        )
                        and size_bytes <= 120 * 1024 * 1024
                        and not (ext == ".py" and cls.verification_tier == "reference")
                    )
                    or (ext == ".pdf" and size_bytes <= 40 * 1024 * 1024)
                    or is_csv_dat_extract
                )
            )

            prev = existing_map.get(rel_posix)
            content_changed = prev is not None and (prev[1] != mtime_ns or prev[2] != size_bytes or prev[8] != src_rev)
            # Only backfill legacy rows whose extracted_text_preview is literally NULL (never re-open already-checked binary .dat or scanned .pdf with ''!)
            needs_pdf_or_csv_backfill = (
                prev is not None
                and should_extract
                and ext in (".pdf", ".csv", ".dat")
                and prev[12] is None
                and not str(prev[7] or "").startswith("二进制")
                and not (is_csv_dat_extract and csv_dat_extracted >= _MAX_CSV_DAT_PER_SCAN)
            )
            cached_llm_pre = llm_summary_cache.get(fid)
            llm_summary_preserved = bool(
                cached_llm_pre
                and cached_llm_pre[1]
                and prev is not None
                and cached_llm_pre[1] == prev[7]
            )
            if (
                prev is not None
                and not content_changed
                and prev[3] == pid
                and prev[4] == 0
                and (prev[5] == cls.verification_tier or prev[5] == "superseded")
                and (prev[6] == cls.is_canonical or prev[5] == "superseded")
                and prev[9] == cls.origin
                and prev[10] == cls.review_state
                and (prev[11] == cls.adoption_state or prev[5] == "superseded")
                and (llm_summary_preserved or not _abstract_needs_refresh(prev[7], ext, should_extract, name=name))
                and not needs_pdf_or_csv_backfill
            ):
                continue  # Unchanged incremental fast-skip!

            new_or_updated += 1
            mtime_iso = datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            # In-place invalidation: refresh fingerprints and clear stale slides/search_docs when content changed!
            fast_fp: str | None = None
            fp_algo: str | None = None
            full_sha: str | None = None
            hash_ver_at: str | None = None
            if content_changed:
                if ext in (".pptx", ".ppt"):
                    invalidated_slide_file_ids.append(fid)
                if size_bytes <= _FULL_HASH_LIMIT:
                    fast_fp, fp_algo, full_sha = compute_file_fingerprints(Path(entry.path), size_bytes)
                    hash_ver_at = now_iso if full_sha else None
                else:
                    fast_fp, fp_algo, full_sha = compute_file_fingerprints(Path(entry.path), size_bytes)
            elif prev is None and size_bytes <= _FULL_HASH_LIMIT and should_search_index and ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".pdf", ".pptx", ".docx"):
                fast_fp, fp_algo, full_sha = compute_file_fingerprints(Path(entry.path), size_bytes)
                hash_ver_at = now_iso if full_sha else None

            raw_extracted_abstract = ""
            preview = ""
            body = ""
            jieba_tok = ""
            page_count: int | None = None
            metadata: dict[str, Any] = {}

            if should_extract:
                if ext == ".jsonl":
                    extracted = _extract_jsonl_summary(Path(entry.path), rel_posix)
                elif ext == ".pdf":
                    extracted = _extract_pdf_bounded(Path(entry.path), rel_posix)
                elif is_csv_dat_extract:
                    if csv_dat_extracted < _MAX_CSV_DAT_PER_SCAN:
                        extracted = _extract_csv_dat_summary(Path(entry.path), ext, rel_posix)
                        csv_dat_extracted += 1
                    else:
                        extracted = {}
                else:
                    extracted = _extract_content_safe(Path(entry.path), ext, rel_posix)
                    if not extracted.get("body") and ext in (".doc", ".docx", ".rtf", ".odt", ".eml"):
                        probed_doc = _read_clean_pdf_or_gbk_hint_readonly(entry.path, ext)
                        if probed_doc:
                            extracted = {**extracted, "body": probed_doc, "preview": probed_doc[:500]}
                raw_abs = str(extracted.get("abstract") or "")
                raw_body = str(extracted.get("body") or "")
                if _RE_DIRTY_ABSTRACT.search(raw_abs) and raw_body:
                    raw_extracted_abstract = _make_one_line_abstract(raw_body, fallback_title=Path(name).stem)
                else:
                    raw_extracted_abstract = clean_abstract_text(raw_abs, fallback_title=Path(name).stem) if raw_abs else ""
                preview = clean_abstract_text(str(extracted.get("preview") or ""), fallback_title="", max_len=650)
                body = raw_body[:MAX_FTS_BODY_CHARS]
                jieba_tok = str(extracted.get("jieba_tokens") or "")
                pc = extracted.get("page_count")
                page_count = int(pc) if isinstance(pc, int) else None
                if isinstance(extracted.get("metadata"), dict):
                    metadata = dict(extracted["metadata"])

            # Content-first intrinsic visual + local OCR inspection on un-instrumented raster images (`R32` #2b)
            # Lock-safe: reuse revision-matched cached evidence, cap fresh OCR per scan, and buffer cache writes into
            # `_flush_batches` so no SQLite write transaction is ever held open while OCR runs.
            visual_kind = ""
            if (
                ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
                and cls.deliverable_role not in ("vendored_env", "ai_process_junk")
                and cls.archetype not in ("micrograph_raw", "qa_render")
                and size_bytes <= 25 * 1024 * 1024
                and not any(
                    bulk_m in f"/{rel_posix.lower()}/"
                    for bulk_m in (
                        "/comsol/", "/diffusion/ep", "/diffusion/furnace", "/diffusion/tem", "/cuni_publication_figures/",
                        "/matcraft/cases/", "/docx_render_check/", "/qa_render/", "/qa_report", "/codex_preview_export/",
                        "/aging_quiz_versions/", "/diff_pages/", "/a_render/", "/b_render/", "/reference_render/",
                        "/word/media/", "/embedded_media/", "/docx_imgs/", "/aztec_ui_refs/", "_ppt169_",
                        "/report_assets/papers/", "/4 polymer old/data/", "/writing/计算/", "/hypothesis/",
                    )
                )
            ):
                cached_ev = img_evidence_cache_map.get(fid)
                img_ev: dict[str, Any] | None = None
                if cached_ev is not None and cached_ev.get("source_revision") == src_rev:
                    img_ev = cached_ev
                elif ocr_budget_left[0] > 0:
                    ocr_budget_left[0] -= 1
                    img_ev = inspect_raster_image_intrinsic(entry.path, run_ocr=True)
                    img_evidence_upserts.append(
                        (
                            fid, src_rev, str(img_ev.get("visual_kind") or ""), str(img_ev.get("ocr_text") or ""),
                            str(img_ev.get("exif_camera") or ""), 1 if img_ev.get("has_red_markup") else 0,
                            int(img_ev.get("width_px") or 0), int(img_ev.get("height_px") or 0), now_iso,
                        )
                    )
            else:
                img_ev = None
            if img_ev is not None:
                visual_kind = str(img_ev.get("visual_kind") or "")
                if visual_kind:
                    metadata["visual_kind"] = visual_kind
                if img_ev.get("has_red_markup"):
                    metadata["has_red_markup"] = True
                if img_ev.get("exif_camera"):
                    metadata["exif_camera"] = img_ev["exif_camera"]
                ocr_t = str(img_ev.get("ocr_text") or "")
                if ocr_t and not body:
                    body = ocr_t
                    preview = ocr_t[:500]

            # Re-classify WITH real extracted document content & visual/OCR evidence (`R32` #2 Content-First!)
            if body or preview or visual_kind:
                cls = classify_file(
                    rel_posix, name, ext,
                    size_bytes=size_bytes,
                    project_id=pid,
                    decision=decision,
                    content_hint=(body or preview)[:1200],
                    visual_kind=visual_kind,
                )
                should_search_index = (
                    cls.verification_tier in ("human_verified", "canonical", "reference", "ai_draft")
                    and cls.deliverable_role != "vendored_env"
                    and cls.is_regenerable == 0
                    and cls.archetype not in ("binary_lib", "qa_render", "archive")
                    and ext not in (".svg", ".ico")
                )

            metadata["deliverable_role"] = cls.deliverable_role

            # Preserve revision-matched LLM-polished human summary if valid; otherwise synthesize content-grounded Chinese summary!
            cached_llm = llm_summary_cache.get(fid)
            if (
                cached_llm
                and (cached_llm[0] == src_rev or not content_changed)
                and cached_llm[1]
                and not is_low_quality_summary(cached_llm[1], name)
            ):
                one_line_abstract = cached_llm[1]
            else:
                safe_prev_abs = "" if _is_already_generated_summary(raw_extracted_abstract) else raw_extracted_abstract
                one_line_abstract = synthesize_human_summary(
                    rel_path=rel_posix,
                    name=name,
                    ext=ext,
                    size_bytes=size_bytes,
                    page_count=page_count,
                    project_id=pid,
                    archetype=cls.archetype,
                    modality=cls.modality,
                    verification_tier=cls.verification_tier,
                    deliverable_role=cls.deliverable_role,
                    existing_abstract=safe_prev_abs,
                    body_or_preview=body or preview,
                    metadata=metadata,
                    abs_path=entry.path,
                )

            file_upserts.append(
                (
                    fid, workspace_id, pid, rel_posix, entry.path, cur_rel, name, ext,
                    size_bytes, mtime_ns, mtime_iso, full_sha, cls.archetype, cls.modality,
                    cls.verification_tier, cls.verify_weight, cls.is_canonical, cls.is_regenerable,
                    0, None, one_line_abstract, preview, page_count,
                    json.dumps(metadata, ensure_ascii=False), now_iso,
                    fast_fp, fp_algo, full_sha, hash_ver_at,
                    src_rev, cls.origin, cls.review_state, cls.version_state, cls.adoption_state,
                )
            )

            if should_search_index:
                jieba_tok = tokenize_for_fts(f"{name} {rel_posix} {one_line_abstract} {body[:8000]}")
                search_upserts.append(
                    {
                        "entity_kind": "file",
                        "entity_id": fid,
                        "workspace_id": workspace_id,
                        "project_id": pid or "",
                        "domain": f_domain,
                        "modality": cls.modality,
                        "title": name,
                        "subtitle": cur_rel,
                        "abstract": one_line_abstract,
                        "body": body,
                        "jieba_tokens": jieba_tok,
                        "rel_path": rel_posix,
                        "abs_path": entry.path,
                        "verify_weight": cls.verify_weight,
                        "is_canonical": cls.is_canonical,
                        "is_excluded": 0,
                        "updated_at": mtime_iso,
                        "content_hash": full_sha or make_stable_id(fid, src_rev),
                    }
                )
            elif prev is not None:
                search_deletes.append(fid)

            if len(file_upserts) >= 500:
                _flush_batches()

    _flush_batches()

    # Prune deleted files ONLY outside directories that hit OS/permission errors!
    def _under_failed_dir(rp: str) -> bool:
        for fd in failed_dirs:
            if fd == "" or rp == fd or rp.startswith(fd + "/"):
                return True
        return False

    stale_rels = [
        rp for rp in existing_map
        if rp not in seen_rel_paths and not _under_failed_dir(rp)
    ]
    if stale_rels:
        for rp in stale_rels:
            fid = existing_map[rp][0]
            delete_search_doc(conn, "file", fid)
            conn.execute("DELETE FROM files WHERE id = ?;", (fid,))

    # Check archives kept next to extracted sibling directories
    for parent_rel, stem_low, rel_p, sz in candidate_archives:
        sibs = dir_names_by_parent.get(parent_rel, set())
        base_token = stem_low.split("-")[0].split("_")[0]
        if stem_low in sibs or (len(base_token) >= 4 and any(s.startswith(base_token) for s in sibs)):
            stale_archives.append(f"{rel_p} ({sz / (1024**2):.1f} MiB archive next to extracted dir)")
            stale_archive_bytes += sz

    # Enforce updated privacy & scratch rules across any remaining active rows in this workspace
    # (guarantees zero stale secrets/cookies/scratch rows survive even during fast incremental reconcile!)
    swept_fids: list[str] = []
    for arow in conn.execute(
        "SELECT id, rel_path, name, ext FROM files WHERE workspace_id = ? AND is_excluded = 0;",
        (workspace_id,),
    ).fetchall():
        arp = str(arow["rel_path"] or "")
        anm = str(arow["name"] or "")
        aext = str(arow["ext"] or "")
        afid = str(arow["id"])
        p_hit, p_rsn = is_privacy_excluded(arp)
        if p_hit:
            conn.execute(
                """
                UPDATE files
                SET is_excluded = 1, exclude_reason = ?, verification_tier = 'excluded',
                    verify_weight = 0.0, is_canonical = 0, one_line_abstract = '',
                    extracted_text_preview = '', adoption_state = 'withdrawn'
                WHERE id = ?;
                """,
                (p_rsn or "secret_exposure", afid),
            )
            swept_fids.append(afid)
        elif is_workspace_scratch_dump(arp, anm, aext, ws_domain):
            conn.execute(
                """
                UPDATE files
                SET is_excluded = 1, exclude_reason = 'scratch_dump', archetype = 'ai_dump',
                    verification_tier = 'excluded', verify_weight = 0.0, is_canonical = 0,
                    is_regenerable = 1, one_line_abstract = '', extracted_text_preview = '',
                    adoption_state = 'withdrawn'
                WHERE id = ?;
                """,
                (afid,),
            )
            swept_fids.append(afid)
    # Also purge any lingering search_docs / media_assets / text previews on already-excluded rows
    for erow in conn.execute(
        """
        SELECT f.id
        FROM files f
        WHERE f.workspace_id = ? AND f.is_excluded = 1
          AND (
              COALESCE(f.extracted_text_preview, '') != ''
              OR EXISTS (SELECT 1 FROM search_docs sd WHERE sd.entity_kind = 'file' AND sd.entity_id = f.id)
              OR EXISTS (SELECT 1 FROM media_assets ma WHERE ma.file_id = f.id)
          );
        """,
        (workspace_id,),
    ).fetchall():
        efid = str(erow["id"])
        conn.execute("UPDATE files SET one_line_abstract = '', extracted_text_preview = '' WHERE id = ?;", (efid,))
        swept_fids.append(efid)
    if swept_fids:
        for sfid in dict.fromkeys(swept_fids):
            delete_search_doc(conn, "file", sfid)
            conn.execute("DELETE FROM media_assets WHERE file_id = ?;", (sfid,))
        new_or_updated += len(swept_fids)

    conn.commit()

    # Fast no-op exit when 0 files were added, updated, or deleted (avoid full-table lineage, SHA-256 dup & rollup churn!)
    existing_hygiene = existing_hygiene_pre
    if new_or_updated == 0 and not stale_rels and existing_map and existing_hygiene > 0:
        lineage_links = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM artifact_lineage
                WHERE relation = 'supersedes'
                  AND newer_file_id IN (SELECT id FROM files WHERE workspace_id = ?);
                """,
                (workspace_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "UPDATE workspaces SET file_count = ?, total_bytes = ?, last_indexed_at = ? WHERE id = ?;",
            (scanned_files, total_active_bytes, now_iso, workspace_id),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO index_watermarks (source_key, cursor_value, meta_json, updated_at)
            VALUES (?, ?, ?, ?);
            """,
            (
                f"fs:{workspace_id}",
                now_iso,
                json.dumps(
                    {
                        "scanned_files": scanned_files,
                        "excluded_files": excluded_files,
                        "new_or_updated": 0,
                        "lineage_links": lineage_links,
                        "hygiene_count": existing_hygiene,
                        "fast_noop": True,
                    }
                ),
                now_iso,
            ),
        )
        conn.commit()
        return {
            "scanned_files": scanned_files,
            "excluded_files": excluded_files,
            "new_or_updated": 0,
            "lineage_links": lineage_links,
            "hygiene_count": existing_hygiene,
            "fast_noop": True,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    # Resolve deferred skipped-dir footprints ONLY when files changed or hygiene table is empty
    for dp, drel in deferred_pii_dirs:
        cnt, bts = _fast_dir_footprint(dp)
        pii_paths.append(f"{drel}/ ({cnt} files, {bts / (1024**2):.1f} MiB)")
        pii_files += cnt
        pii_bytes += bts
        excluded_files += cnt
    for dp, drel in deferred_build_dirs:
        cnt, bts = _fast_dir_footprint(dp)
        redundant_build_paths.append(f"{drel}/ ({bts / (1024**2):.1f} MiB)")
        redundant_build_files += cnt
        redundant_build_bytes += bts
    for dp, drel in deferred_vendored_dirs:
        cnt, bts = _fast_dir_footprint(dp)
        vendored_paths.append(f"{drel}/ ({cnt} files, {bts / (1024**2):.1f} MiB)")
        vendored_files += cnt
        vendored_bytes += bts

    # Version lineage & two-stage SHA-256 verified duplicate detection
    lineage_links, cluster_count, superseded_bytes, lineage_samples = _detect_version_lineage(conn, workspace_id)
    dup_res = _detect_duplicates(conn, workspace_id)
    dup_groups = int(dup_res["dup_groups"])
    dup_extra_files = int(dup_res["extra_files"])
    dup_wasted_bytes = int(dup_res["wasted_bytes"])
    dup_samples = list(dup_res["samples"])
    suspected_groups = int(dup_res["suspected_groups"])
    suspected_extra = int(dup_res["suspected_extra"])
    suspected_bytes = int(dup_res["suspected_bytes"])
    suspected_samples = list(dup_res["suspected_samples"])

    # Record structured Hygiene findings (strictly read-only recommendations!)
    hygiene_count = 0

    if secret_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "secret_exposure"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="secret_exposure",
            severity="critical",
            title="Plaintext Credentials / Recovery Codes Detected (Hard-Excluded)",
            detail=f"Detected {len(secret_paths)} sensitive credential file(s) inside synced workspace. Research Atlas has hard-excluded them from all text extraction, FTS5 search, and AI prompts without reading their contents.",
            wasted_bytes=sum(b for _, b in secret_paths),
            item_count=len(secret_paths),
            sample_paths=[p for p, _ in secret_paths],
            recommendation="Move credential/recovery code files out of Syncthing-synced folders into a password manager.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if pii_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "pii_excluded"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="pii_excluded",
            severity="warning",
            title="Personal Identity, Visa & Crack Directories Hard-Excluded",
            detail=f"Safely excluded {pii_files:,} files ({pii_bytes / (1024**2):.1f} MiB) across visa/passport/admissions/crack paths from indexing and AI context.",
            wasted_bytes=0,
            item_count=pii_files,
            sample_paths=pii_paths,
            recommendation="No action required for Atlas privacy safety; optionally relocate personal visa files outside research sync.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if sync_conflicts:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "sync_conflict"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="sync_conflict",
            severity="warning",
            title=f"{len(sync_conflicts)} Syncthing Conflict Copies Detected ({sync_conflict_bytes / (1024**3):.2f} GiB)",
            detail=f"Found {len(sync_conflicts)} *.sync-conflict-* artifacts consuming {sync_conflict_bytes / (1024**2):.1f} MiB. Hidden from search by default.",
            wasted_bytes=sync_conflict_bytes,
            item_count=len(sync_conflicts),
            sample_paths=sync_conflicts,
            recommendation="Inspect conflict copies against latest canonical decks/manuscripts in Explorer and remove obsolete copies.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if dup_groups > 0:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "exact_duplicate"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="exact_duplicate",
            severity="warning",
            title=f"{dup_groups:,} SHA-256 Verified Exact Duplicate Groups ({dup_wasted_bytes / (1024**3):.2f} GiB Reclaimable)",
            detail=f"Confirmed {dup_extra_files:,} full-SHA-256 byte-identical extra copies (>= 100 KB) across {dup_groups:,} groups.",
            wasted_bytes=dup_wasted_bytes,
            item_count=dup_extra_files,
            sample_paths=dup_samples,
            recommendation="Deduplicate redundant staging copies manually after confirming canonical location; Atlas already deduplicates them in search.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if suspected_groups > 0:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "suspected_duplicate"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="suspected_duplicate",
            severity="info",
            title=f"{suspected_groups:,} Suspected Large Duplicate Groups ({suspected_bytes / (1024**3):.2f} GiB Unverified)",
            detail=f"Detected {suspected_extra:,} large (>4 MiB) sampled-fingerprint collisions not yet full-SHA-256 verified (excluded from confirmed reclaimable space).",
            wasted_bytes=0,
            item_count=suspected_extra,
            sample_paths=suspected_samples,
            recommendation="Verify full SHA-256 before reclaiming space on oversized (>1.5 GiB) archives or batch duplicates.",
            detected_at=now_iso,
        )
        hygiene_count += 1
    else:
        conn.execute(
            "DELETE FROM hygiene_findings WHERE id = ?;",
            (make_stable_id(workspace_id, "suspected_duplicate"),),
        )

    if cluster_count > 0:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "version_clutter"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="version_clutter",
            severity="info",
            title=f"{cluster_count} Multi-Round Version Iteration Chains Collapsed",
            detail=f"Detected {lineage_links} superseded historical drafts across {cluster_count} version clusters ({superseded_bytes / (1024**2):.1f} MiB), cleanly collapsed under canonical latest versions.",
            wasted_bytes=superseded_bytes,
            item_count=lineage_links,
            sample_paths=lineage_samples,
            recommendation="Use Project Drawer -> Versions tab to review or archive old drafts safely.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if stale_archives:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "stale_archive"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="stale_archive",
            severity="warning",
            title=f"Large Stale / Redundant Archives ({stale_archive_bytes / (1024**3):.2f} GiB)",
            detail=f"Found {len(stale_archives)} large snapshot/redundant archives alongside extracted folders.",
            wasted_bytes=stale_archive_bytes,
            item_count=len(stale_archives),
            sample_paths=stale_archives,
            recommendation="Offload cold .7z/.zip snapshots to archival storage to save sync bandwidth and disk space.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if stray_url_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "stray_path_bug"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="stray_path_bug",
            severity="warning",
            title="URL-Encoded Directory Name (%20) Detected",
            detail=f"Detected {len(stray_url_paths)} directory path(s) containing literal '%20' URL-encoding artifacts created by external tools.",
            wasted_bytes=0,
            item_count=len(stray_url_paths),
            sample_paths=stray_url_paths,
            recommendation="Merge any unique files into the intended folder and delete the URL-encoded duplicate directory.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if redundant_build_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "redundant_build"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="redundant_build",
            severity="warning",
            title=f"Redundant Build / Staging Outputs ({redundant_build_bytes / (1024**3):.2f} GiB Skipped)",
            detail=f"Skipped {redundant_build_files:,} build artifacts across {len(redundant_build_paths)} build/dist/staging directories.",
            wasted_bytes=redundant_build_bytes,
            item_count=len(redundant_build_paths),
            sample_paths=redundant_build_paths,
            recommendation="Retain only final verified release artifacts and prune intermediate build staging directories.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if vendored_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "vendored_dump"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="vendored_dump",
            severity="info",
            title=f"Vendored Dependencies & Agent Temp Caches Skipped ({vendored_bytes / (1024**2):.1f} MiB)",
            detail=f"Excluded {vendored_files:,} files in {len(vendored_paths)} vendored/temp directories (`packages/`, `deps/`, `src_dump/`, `.tmp_pdfium/`, `.chart-data-*`, `.mse-plot/`, `.dsh-vision-router/`).",
            wasted_bytes=vendored_bytes,
            item_count=len(vendored_paths),
            sample_paths=vendored_paths,
            recommendation="Safe to prune agent temporary render caches; vendored site-packages should live outside Syncthing.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if reparse_junctions:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "reparse_junction"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="reparse_junction",
            severity="info",
            title=f"{len(reparse_junctions)} NTFS Directory Junctions Safely Guarded",
            detail="Detected NTFS reparse points (shared `node_modules` junctions) and skipped descending into them to prevent duplicate logical disk inflation.",
            wasted_bytes=0,
            item_count=len(reparse_junctions),
            sample_paths=reparse_junctions,
            recommendation="No cleanup required unless removing parent temporary AI build folders.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if office_locks:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "office_lock"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="office_lock",
            severity="info",
            title=f"{len(office_locks)} Office Lock & Autosave Temp Files ({office_lock_bytes / (1024**2):.1f} MiB)",
            detail="Skipped `~$*` Office lock files and `~WRL*.tmp` autosave dumps from active indexing.",
            wasted_bytes=office_lock_bytes,
            item_count=len(office_locks),
            sample_paths=office_locks,
            recommendation="Safe to delete orphan `~$*` locks and `~WRL*.tmp` once Office applications are closed.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    if stray_root_paths:
        _upsert_hygiene_finding(
            conn,
            finding_id=make_stable_id(workspace_id, "stray_root_file"),
            workspace_id=workspace_id,
            project_id=None,
            finding_type="stray_root_file",
            severity="info",
            title=f"{len(stray_root_paths)} Loose Files at Workspace Root Virtually Mapped",
            detail="Loose files at the workspace root are tracked virtually without moving anything on disk.",
            wasted_bytes=stray_root_bytes,
            item_count=len(stray_root_paths),
            sample_paths=stray_root_paths,
            recommendation="Keep as-is (Atlas routes them virtually) or organize manually when convenient.",
            detected_at=now_iso,
        )
        hygiene_count += 1

    # Sync mirrored human_summary & deliverable_role columns + optional DeepSeek Flash polish (only when deepseek module enabled)
    ensure_files_summary_columns(conn)
    conn.commit()  # never hold a SQLite write lock across network LLM calls
    ds_enabled_fn = getattr(_cfg, "is_optional_module_enabled", None)
    deepseek_on = bool(ds_enabled_fn("deepseek")) if callable(ds_enabled_fn) else False
    if new_or_updated > 0 and deepseek_on:
        try:
            recent_cands = select_top_candidates_for_llm_polish(conn, target_total=min(60, max(20, new_or_updated)))
            if recent_cands:
                pol = batch_polish_summaries_deepseek(recent_cands, batch_size=20, max_workers=4)
                if pol.get("newly_polished", 0) > 0:
                    cache_map = pol.get("cache", {})
                    for rc in recent_cands:
                        fid_rc = rc["file_id"]
                        ent = cache_map.get(fid_rc)
                        if ent and ent.get("summary_zh"):
                            szh = ent["summary_zh"]
                            conn.execute(
                                "INSERT OR REPLACE INTO human_summary_cache (file_id, source_revision, rel_path, summary_zh, model, updated_at) VALUES (?, ?, ?, ?, ?, ?);",
                                (fid_rc, rc["source_revision"], rc["rel_path"], szh, ent.get("model", "deepseek-flash"), ent.get("updated_at", now_iso)),
                            )
                            conn.execute("UPDATE files SET one_line_abstract = ?, human_summary = ? WHERE id = ?;", (szh, szh, fid_rc))
                            sd_cur = conn.execute(
                                "SELECT doc_id, title, rel_path, body FROM search_docs WHERE entity_kind = 'file' AND entity_id = ?;",
                                (fid_rc,),
                            ).fetchone()
                            if sd_cur is not None:
                                new_toks = tokenize_for_fts(
                                    f"{sd_cur['title']} {sd_cur['rel_path']} {szh} {str(sd_cur['body'] or '')[:8000]}"
                                )
                                conn.execute(
                                    "UPDATE search_docs SET abstract = ?, jieba_tokens = ? WHERE doc_id = ?;",
                                    (szh, new_toks, int(sd_cur["doc_id"])),
                                )
        except Exception:
            pass
    conn.execute(
        """
        UPDATE files
        SET human_summary = one_line_abstract,
            deliverable_role = COALESCE(json_extract(metadata_json, '$.deliverable_role'), deliverable_role, '')
        WHERE workspace_id = ? AND is_excluded = 0
          AND (human_summary != one_line_abstract OR deliverable_role = '');
        """,
        (workspace_id,),
    )

    # Roll up per-project statistics and workspace totals
    _rollup_project_stats(conn, workspace_id)

    conn.execute(
        """
        UPDATE workspaces
        SET file_count = ?, total_bytes = ?, last_indexed_at = ?
        WHERE id = ?;
        """,
        (scanned_files, total_active_bytes, now_iso, workspace_id),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO index_watermarks (source_key, cursor_value, meta_json, updated_at)
        VALUES (?, ?, ?, ?);
        """,
        (
            f"fs:{workspace_id}",
            now_iso,
            json.dumps(
                {
                    "scanned_files": scanned_files,
                    "excluded_files": excluded_files,
                    "new_or_updated": new_or_updated,
                    "lineage_links": lineage_links,
                    "hygiene_count": hygiene_count,
                }
            ),
            now_iso,
        ),
    )
    conn.commit()

    return {
        "scanned_files": scanned_files,
        "excluded_files": excluded_files,
        "new_or_updated": new_or_updated,
        "lineage_links": lineage_links,
        "hygiene_count": hygiene_count,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


def clean_binary_dat_mojibake(conn: sqlite3.Connection) -> dict[str, Any]:
    """Repair any existing U+FFFD mojibake rows in `files` and `search_docs` in <1s.

    - Binary `.dat`/`.csv` rows containing `\\ufffd` are rewritten to a clean Chinese
      summary (`二进制仪器数据文件 (.dat)` / `二进制数据文件 (.csv)`) with empty preview
      and empty FTS body (triggers automatically keep `docs_fts_uni` & `docs_fts_tri` in sync).
    - Any remaining non-binary text rows with stray `\\ufffd` characters have `\\ufffd`
      stripped cleanly while preserving their real extracted text.
    """
    t0 = time.perf_counter()
    dat_files_cleaned = 0
    other_files_cleaned = 0
    search_docs_cleaned = 0

    bad_file_rows = conn.execute(
        """
        SELECT f.id, f.name, f.rel_path, f.ext, f.one_line_abstract, f.extracted_text_preview, f.metadata_json
        FROM files f
        WHERE instr(f.one_line_abstract, char(65533)) > 0
           OR instr(f.extracted_text_preview, char(65533)) > 0
           OR (LOWER(f.ext) = '.dat' AND f.metadata_json LIKE '%"binary": true%' AND f.one_line_abstract = '')
           OR EXISTS (
               SELECT 1 FROM search_docs sd
               WHERE sd.entity_kind = 'file' AND sd.entity_id = f.id
                 AND (instr(sd.abstract, char(65533)) > 0 OR instr(sd.body, char(65533)) > 0)
           );
        """
    ).fetchall()

    for r in bad_file_rows:
        fid = str(r["id"])
        ext_low = str(r["ext"] or "").lower()
        name = str(r["name"] or "")
        rel_path = str(r["rel_path"] or "")

        if ext_low in (".dat", ".csv"):
            clean_abs = synthesize_human_summary(
                rel_path=rel_path,
                name=name,
                ext=ext_low,
                deliverable_role="raw_experimental",
            )
            try:
                meta = json.loads(str(r["metadata_json"] or "{}"))
                if not isinstance(meta, dict):
                    meta = {}
            except Exception:
                meta = {}
            meta["format"] = ext_low.lstrip(".")
            meta["binary"] = True
            conn.execute(
                """
                UPDATE files
                SET one_line_abstract = ?, extracted_text_preview = '', metadata_json = ?
                WHERE id = ?;
                """,
                (clean_abs, json.dumps(meta, ensure_ascii=False), fid),
            )
            dat_files_cleaned += 1

            cur = conn.execute(
                """
                UPDATE search_docs
                SET abstract = ?, body = '', jieba_tokens = ?
                WHERE entity_kind = 'file' AND entity_id = ?;
                """,
                (clean_abs, tokenize_for_fts(f"{name} {rel_path}"), fid),
            )
            search_docs_cleaned += int(cur.rowcount or 0)
        else:
            old_abs = str(r["one_line_abstract"] or "")
            old_prev = str(r["extracted_text_preview"] or "")
            new_abs = _RE_WS.sub(" ", old_abs.replace("\ufffd", "")).strip()
            new_prev = _RE_WS.sub(" ", old_prev.replace("\ufffd", "")).strip()
            if new_abs != old_abs or new_prev != old_prev:
                conn.execute(
                    """
                    UPDATE files
                    SET one_line_abstract = ?, extracted_text_preview = ?
                    WHERE id = ?;
                    """,
                    (new_abs, new_prev, fid),
                )
                other_files_cleaned += 1

            sd_row = conn.execute(
                """
                SELECT doc_id, title, abstract, body, jieba_tokens
                FROM search_docs
                WHERE entity_kind = 'file' AND entity_id = ?;
                """,
                (fid,),
            ).fetchone()
            if sd_row is not None:
                sd_abs = str(sd_row["abstract"] or "")
                sd_body = str(sd_row["body"] or "")
                sd_tok = str(sd_row["jieba_tokens"] or "")
                if "\ufffd" in sd_abs or "\ufffd" in sd_body or "\ufffd" in sd_tok:
                    conn.execute(
                        """
                        UPDATE search_docs
                        SET abstract = ?, body = ?, jieba_tokens = ?
                        WHERE doc_id = ?;
                        """,
                        (
                            sd_abs.replace("\ufffd", ""),
                            sd_body.replace("\ufffd", ""),
                            sd_tok.replace("\ufffd", ""),
                            int(sd_row["doc_id"]),
                        ),
                    )
                    search_docs_cleaned += 1

    # Catch any non-file search_docs rows (if any) containing stray U+FFFD
    extra_sd_rows = conn.execute(
        """
        SELECT doc_id, title, abstract, body, jieba_tokens
        FROM search_docs
        WHERE instr(title, char(65533)) > 0
           OR instr(abstract, char(65533)) > 0
           OR instr(body, char(65533)) > 0
           OR instr(jieba_tokens, char(65533)) > 0;
        """
    ).fetchall()
    for sr in extra_sd_rows:
        conn.execute(
            """
            UPDATE search_docs
            SET title = ?, abstract = ?, body = ?, jieba_tokens = ?
            WHERE doc_id = ?;
            """,
            (
                str(sr["title"] or "").replace("\ufffd", ""),
                str(sr["abstract"] or "").replace("\ufffd", ""),
                str(sr["body"] or "").replace("\ufffd", ""),
                str(sr["jieba_tokens"] or "").replace("\ufffd", ""),
                int(sr["doc_id"]),
            ),
        )
        search_docs_cleaned += 1

    conn.commit()
    return {
        "dat_files_cleaned": dat_files_cleaned,
        "other_files_cleaned": other_files_cleaned,
        "search_docs_cleaned": search_docs_cleaned,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# Full Corpus Deep Re-Curation & Vernacular Human Summary Enrichment
# ---------------------------------------------------------------------------

def recurate_all_files_and_summaries(
    conn: sqlite3.Connection,
    run_llm_polish: bool = True,
    *,
    workspace_id: str = DEFAULT_CORPUS_WORKSPACE_ID,
    llm_target_total: int = 380,
) -> dict[str, Any]:
    """Re-curate all indexed workspace files in place: refresh project mappings, deliverable tiers, mojibake repair, and human summaries.

    1. Seeds any profile-defined `project_paths` for the default workspace.
    2. Re-runs `classify_file` + `_detect_version_lineage` so vendored deps/weights/installers get `vendored_env`,
       raw frames/bulk outputs get `raw_experimental`/`raw_simulation` (`is_canonical=0`), and true deliverables lead canonical views.
    3. Generates 1-sentence human summaries (`one_line_abstract`) for all non-excluded files.
    4. Optionally batch-polishes top visible READMEs, Markdown drafts, DOCXs, PDFs, PPTXs, and scripts
       via live DeepSeek Flash (`thinking: disabled`) when `optional_modules.deepseek` is enabled.
    5. Synchronizes `search_docs` and rolls up `projects`.
    """
    t0 = time.perf_counter()
    try:
        conn.execute("PRAGMA busy_timeout = 120000;")
    except sqlite3.Error:
        pass
    ensure_migrations(conn)
    ensure_files_summary_columns(conn)
    ensure_human_summary_cache_table(conn)
    clean_binary_dat_mojibake(conn)

    if workspace_id == DEFAULT_CORPUS_WORKSPACE_ID:
        seed_projects(conn, workspace_id)

    ws_row = conn.execute("SELECT domain FROM workspaces WHERE id = ?;", (workspace_id,)).fetchone()
    ws_domain = str(ws_row["domain"]) if ws_row else "research"
    matcher = ProjectPathMatcher.from_db(conn, workspace_id)
    proj_domains = {
        str(r["id"]): str(r["domain"])
        for r in conn.execute("SELECT id, domain FROM projects WHERE workspace_id = ?;", (workspace_id,)).fetchall()
    }

    # Snapshot BEFORE deliverable counts per project
    before_counts: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        """
        SELECT project_id,
               COUNT(*) AS total,
               SUM(CASE WHEN is_canonical = 1 THEN 1 ELSE 0 END) AS canonical,
               SUM(CASE WHEN verification_tier = 'ai_draft' THEN 1 ELSE 0 END) AS ai_draft
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0 AND project_id IS NOT NULL
        GROUP BY project_id;
        """,
        (workspace_id,),
    ).fetchall():
        before_counts[str(r["project_id"])] = {
            "total": int(r["total"] or 0),
            "canonical": int(r["canonical"] or 0),
            "ai_draft": int(r["ai_draft"] or 0),
        }

    # Authoritative user file decisions
    file_decisions_map: dict[str, dict[str, Any]] = {}
    try:
        for dr in conn.execute(
            "SELECT file_id, review_state, adoption_state, note, decided_at, source FROM file_decisions ORDER BY decided_at ASC, id ASC;"
        ).fetchall():
            file_decisions_map[str(dr["file_id"])] = {
                "review_state": dr["review_state"],
                "adoption_state": dr["adoption_state"],
                "note": dr["note"],
                "decided_at": dr["decided_at"],
                "source": dr["source"],
            }
    except sqlite3.Error:
        pass

    # Merge disk + SQLite persistent LLM summary cache
    merged_cache = load_disk_summary_cache()
    for cr in conn.execute(
        "SELECT file_id, source_revision, rel_path, summary_zh, model, updated_at FROM human_summary_cache;"
    ).fetchall():
        fid_c = str(cr["file_id"])
        if fid_c not in merged_cache and cr["summary_zh"]:
            merged_cache[fid_c] = {
                "source_revision": str(cr["source_revision"] or ""),
                "rel_path": str(cr["rel_path"] or ""),
                "summary_zh": str(cr["summary_zh"]),
                "model": str(cr["model"] or "deepseek-flash"),
                "updated_at": str(cr["updated_at"] or ""),
            }

    # Preload persistent intrinsic image visual/OCR evidence (`R32` #2b)
    ensure_image_evidence_cache_table(conn)
    img_evidence_map: dict[str, dict[str, Any]] = {}
    for ier in conn.execute(
        "SELECT file_id, source_revision, visual_kind, ocr_text, exif_camera, has_red_markup, width_px, height_px FROM image_evidence_cache;"
    ).fetchall():
        img_evidence_map[str(ier["file_id"])] = {
            "source_revision": str(ier["source_revision"] or ""),
            "visual_kind": str(ier["visual_kind"] or ""),
            "ocr_text": str(ier["ocr_text"] or ""),
            "exif_camera": str(ier["exif_camera"] or ""),
            "has_red_markup": bool(ier["has_red_markup"]),
            "width_px": int(ier["width_px"] or 0),
            "height_px": int(ier["height_px"] or 0),
        }

    # Pass 1: Re-classify all non-excluded files WITH content_hint + visual_kind (`R32` #2 Content-First!)
    rows = conn.execute(
        """
        SELECT f.id, f.project_id, f.rel_path, f.abs_path, f.parent_dir, f.name, f.ext,
               f.size_bytes, f.mtime_iso, f.page_count, f.one_line_abstract,
               f.extracted_text_preview, f.metadata_json, f.source_revision, f.full_sha256,
               COALESCE(sd.body, '') AS sd_body
        FROM files f
        LEFT JOIN search_docs sd ON sd.entity_kind = 'file' AND sd.entity_id = f.id
        WHERE f.workspace_id = ? AND f.is_excluded = 0;
        """,
        (workspace_id,),
    ).fetchall()

    cls_updates: list[tuple[Any, ...]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    for r in rows:
        fid = str(r["id"])
        rel_p = str(r["rel_path"])
        name = str(r["name"])
        ext = str(r["ext"] or "").lower()
        sz = int(r["size_bytes"] or 0)
        pid = matcher.match(rel_p) or (str(r["project_id"]) if r["project_id"] else None)
        decision = file_decisions_map.get(fid)
        try:
            meta = json.loads(str(r["metadata_json"] or "{}"))
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}
        img_ev = img_evidence_map.get(fid)
        v_kind = str(meta.get("visual_kind") or "")
        ocr_hint = str(meta.get("ocr_text") or "")
        if img_ev:
            if img_ev["visual_kind"]:
                v_kind = img_ev["visual_kind"]
                meta["visual_kind"] = v_kind
            if img_ev["ocr_text"]:
                ocr_hint = img_ev["ocr_text"]
                meta["ocr_text"] = ocr_hint[:900]
            if img_ev["has_red_markup"]:
                meta["has_red_markup"] = True
            if img_ev["exif_camera"]:
                meta["exif_camera"] = img_ev["exif_camera"]
        raw_hint = str(r["sd_body"] or r["extracted_text_preview"] or ocr_hint or "")
        if _is_already_generated_summary(raw_hint):
            raw_hint = ""
        cls = classify_file(
            rel_p,
            name,
            ext,
            size_bytes=sz,
            project_id=pid,
            decision=decision,
            content_hint=raw_hint[:1200],
            visual_kind=v_kind,
        )
        meta["deliverable_role"] = cls.deliverable_role
        meta_by_id[fid] = meta

        cls_updates.append(
            (
                pid,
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
                json.dumps(meta, ensure_ascii=False),
                fid,
            )
        )

    conn.executemany(
        """
        UPDATE files
        SET project_id = ?,
            archetype = ?,
            modality = ?,
            verification_tier = ?,
            verify_weight = ?,
            is_canonical = ?,
            is_regenerable = ?,
            origin = ?,
            review_state = ?,
            version_state = ?,
            adoption_state = ?,
            metadata_json = ?
        WHERE id = ?;
        """,
        cls_updates,
    )
    conn.commit()

    # Pass 2: Version lineage detection (demotes older multi-round drafts to superseded / historical)
    lineage_links, cluster_count, _sup_bytes, _samples = _detect_version_lineage(conn, workspace_id)
    # Sync metadata_json.deliverable_role = 'version_history' (and preserve version_group_id) on lineage-superseded rows
    sup_rows = conn.execute(
        """
        SELECT id, version_group_id, metadata_json FROM files
        WHERE workspace_id = ? AND is_excluded = 0 AND verification_tier = 'superseded';
        """,
        (workspace_id,),
    ).fetchall()
    sup_meta_updates: list[tuple[str, str]] = []
    for sr in sup_rows:
        sfid = str(sr["id"])
        vg_s = str(sr["version_group_id"] or "")
        meta = meta_by_id.get(sfid)
        if meta is None:
            try:
                meta = json.loads(str(sr["metadata_json"] or "{}"))
            except Exception:
                meta = {}
        if vg_s:
            meta["version_group_id"] = vg_s
        if meta.get("deliverable_role") not in ("vendored_env", "version_history"):
            meta["deliverable_role"] = "version_history"
            meta_by_id[sfid] = meta
            sup_meta_updates.append((json.dumps(meta, ensure_ascii=False), sfid))
    if sup_meta_updates:
        conn.executemany("UPDATE files SET metadata_json = ? WHERE id = ?;", sup_meta_updates)
    conn.commit()

    # Pass 3: Optional Live DeepSeek Flash Batch Polishing (only when optional_modules.deepseek is enabled)
    ds_enabled_fn = getattr(_cfg, "is_optional_module_enabled", None)
    deepseek_on = bool(ds_enabled_fn("deepseek")) if callable(ds_enabled_fn) else False
    effective_llm = bool(run_llm_polish and deepseek_on)
    llm_stats: dict[str, Any] = {"enabled": effective_llm, "total_cached": len(merged_cache)}
    if effective_llm:
        candidates = select_top_candidates_for_llm_polish(conn, target_total=llm_target_total)
        polish_res = batch_polish_summaries_deepseek(candidates, existing_cache=merged_cache)
        merged_cache = polish_res.pop("cache", merged_cache)
        llm_stats.update(polish_res)

    if merged_cache:
        cache_rows = [
            (
                fid_k,
                str(v.get("source_revision") or ""),
                str(v.get("rel_path") or ""),
                str(v.get("summary_zh") or ""),
                str(v.get("model") or "deepseek-flash"),
                str(v.get("updated_at") or utc_now_iso()),
            )
            for fid_k, v in merged_cache.items()
            if v.get("summary_zh")
        ]
        conn.executemany(
            """
            INSERT OR REPLACE INTO human_summary_cache (
                file_id, source_revision, rel_path, summary_zh, model, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            cache_rows,
        )
        conn.commit()

    # Pass 4: Synthesize vernacular Chinese 1-sentence human summaries for ALL 78,247 non-excluded files & sync search_docs
    refreshed_rows = conn.execute(
        """
        SELECT f.id, f.project_id, f.rel_path, f.abs_path, f.parent_dir, f.name, f.ext,
               f.size_bytes, f.mtime_iso, f.page_count, f.archetype, f.modality,
               f.verification_tier, f.verify_weight, f.is_canonical, f.is_regenerable,
               f.one_line_abstract, f.extracted_text_preview, f.metadata_json,
               f.source_revision, f.full_sha256,
               sd.doc_id AS sd_doc_id, COALESCE(sd.body, '') AS sd_body,
               COALESCE(sd.jieba_tokens, '') AS sd_jieba_tokens,
               COALESCE(sd.abstract, '') AS sd_abstract,
               COALESCE(sd.project_id, '') AS sd_project_id,
               COALESCE(sd.is_canonical, 0) AS sd_is_canonical,
               COALESCE(sd.verify_weight, 0.0) AS sd_verify_weight
        FROM files f
        LEFT JOIN search_docs sd ON sd.entity_kind = 'file' AND sd.entity_id = f.id
        WHERE f.workspace_id = ? AND f.is_excluded = 0;
        """,
        (workspace_id,),
    ).fetchall()

    abs_updates: list[tuple[str, str]] = []
    sd_deletes: list[str] = []
    sd_updates: list[tuple[Any, ...]] = []
    sd_inserts: list[dict[str, Any]] = []

    for r in refreshed_rows:
        fid = str(r["id"])
        rel_p = str(r["rel_path"])
        name = str(r["name"])
        ext = str(r["ext"] or "").lower()
        pid = str(r["project_id"]) if r["project_id"] else None
        meta = meta_by_id.get(fid)
        if meta is None:
            try:
                meta = json.loads(str(r["metadata_json"] or "{}"))
            except Exception:
                meta = {}
        role = str(meta.get("deliverable_role") or "raw_experimental")
        src_rev = str(r["source_revision"] or "")
        sd_body = str(r["sd_body"] or "")
        preview = str(r["extracted_text_preview"] or "")
        ocr_meta = str(meta.get("ocr_text") or "")
        eff_body_or_preview = sd_body or preview or ocr_meta

        cached_entry = merged_cache.get(fid)
        is_tabular_non_prose = ext in (".csv", ".xlsx", ".xls", ".ods", ".dat", ".raw", ".jip", ".xy", ".prn")
        if (
            not is_tabular_non_prose
            and cached_entry
            and cached_entry.get("summary_zh")
            and not is_low_quality_summary(str(cached_entry["summary_zh"]), name)
            and (not cached_entry.get("source_revision") or cached_entry["source_revision"] == src_rev)
            and role not in ("vendored_env", "excluded")
            and not ("academic calendar" in name.lower() and "校历" not in str(cached_entry["summary_zh"]))
        ):
            human_zh = _sanitize_against_double_wrap(str(cached_entry["summary_zh"]))
        else:
            human_zh = synthesize_human_summary(
                rel_path=rel_p,
                name=name,
                ext=ext,
                size_bytes=int(r["size_bytes"] or 0),
                page_count=int(r["page_count"]) if r["page_count"] is not None else None,
                project_id=pid,
                archetype=str(r["archetype"] or "other"),
                modality=str(r["modality"] or "doc"),
                verification_tier=str(r["verification_tier"] or "canonical"),
                deliverable_role=role,
                existing_abstract=str(r["one_line_abstract"] or ""),
                body_or_preview=eff_body_or_preview,
                metadata=meta,
                abs_path=str(r["abs_path"] or ""),
            )

        if human_zh != str(r["one_line_abstract"] or ""):
            abs_updates.append((human_zh, fid))

        vtier = str(r["verification_tier"] or "")
        is_regen = int(r["is_regenerable"] or 0)
        arch = str(r["archetype"] or "")
        should_index = (
            vtier in ("human_verified", "canonical", "reference", "ai_draft")
            and role != "vendored_env"
            and is_regen == 0
            and arch not in ("binary_lib", "qa_render", "archive")
            and ext not in (".svg", ".ico")
        )

        has_sd = r["sd_doc_id"] is not None
        f_domain = proj_domains.get(pid, ws_domain) if pid else ws_domain
        if not should_index:
            if has_sd:
                sd_deletes.append(fid)
        else:
            base_sd_body = sd_body if sd_body else ocr_meta
            body_had_moji = has_mojibake(base_sd_body)
            clean_sd_body = recover_latin1_gbk_mojibake(base_sd_body) if body_had_moji else base_sd_body
            prev_toks = str(r["sd_jieba_tokens"] or "")
            summary_or_body_changed = (
                not has_sd
                or not prev_toks
                or body_had_moji
                or "\ufffd" in prev_toks
                or human_zh != str(r["sd_abstract"] or "")
                or clean_sd_body != sd_body
            )
            if summary_or_body_changed:
                toks = tokenize_for_fts(f"{name} {rel_p} {human_zh} {clean_sd_body[:8000]}")
            else:
                toks = prev_toks
            if has_sd:
                vw_new = float(r["verify_weight"] or 0.5)
                ic_new = int(r["is_canonical"] or 0)
                if (
                    summary_or_body_changed
                    or (pid or "") != str(r["sd_project_id"] or "")
                    or ic_new != int(r["sd_is_canonical"] or 0)
                    or abs(vw_new - float(r["sd_verify_weight"] or 0.0)) > 1e-4
                ):
                    sd_updates.append(
                        (
                            pid or "",
                            f_domain,
                            str(r["modality"] or "doc"),
                            human_zh,
                            clean_sd_body,
                            toks,
                            vw_new,
                            ic_new,
                            int(r["sd_doc_id"]),
                        )
                    )
            else:
                sd_inserts.append(
                    {
                        "entity_kind": "file",
                        "entity_id": fid,
                        "workspace_id": workspace_id,
                        "project_id": pid or "",
                        "domain": f_domain,
                        "modality": str(r["modality"] or "doc"),
                        "title": name,
                        "subtitle": str(r["parent_dir"] or ""),
                        "abstract": human_zh,
                        "body": clean_sd_body,
                        "jieba_tokens": toks,
                        "rel_path": rel_p,
                        "abs_path": str(r["abs_path"] or ""),
                        "verify_weight": float(r["verify_weight"] or 0.5),
                        "is_canonical": int(r["is_canonical"] or 0),
                        "is_excluded": 0,
                        "updated_at": str(r["mtime_iso"] or utc_now_iso()),
                        "content_hash": str(r["full_sha256"] or "") or make_stable_id(fid, src_rev),
                    }
                )

    if abs_updates:
        conn.executemany(
            "UPDATE files SET one_line_abstract = ?, human_summary = ? WHERE id = ?;",
            [(h_zh, h_zh, f_id) for h_zh, f_id in abs_updates],
        )
    conn.execute(
        """
        UPDATE files
        SET human_summary = one_line_abstract,
            deliverable_role = COALESCE(json_extract(metadata_json, '$.deliverable_role'), deliverable_role, '')
        WHERE workspace_id = ? AND is_excluded = 0
          AND (human_summary != one_line_abstract OR deliverable_role = '');
        """,
        (workspace_id,),
    )
    for fid_del in sd_deletes:
        delete_search_doc(conn, "file", fid_del)
    if sd_updates:
        conn.executemany(
            """
            UPDATE search_docs
            SET project_id = ?,
                domain = ?,
                modality = ?,
                abstract = ?,
                body = ?,
                jieba_tokens = ?,
                verify_weight = ?,
                is_canonical = ?
            WHERE doc_id = ?;
            """,
            sd_updates,
        )
    for sdoc in sd_inserts:
        upsert_search_doc(conn, **sdoc)
    conn.commit()

    #Also sync ppt_slides.project_id and media_assets.project_id in case any file moved project_id (e.g. 26 Winter thesis approvals)
    conn.execute(
        """
        UPDATE ppt_slides
        SET project_id = (SELECT f.project_id FROM files f WHERE f.id = ppt_slides.file_id)
        WHERE EXISTS (SELECT 1 FROM files f WHERE f.id = ppt_slides.file_id AND f.project_id IS NOT ppt_slides.project_id);
        """
    )
    conn.execute(
        """
        UPDATE media_assets
        SET project_id = (SELECT f.project_id FROM files f WHERE f.id = media_assets.file_id)
        WHERE EXISTS (SELECT 1 FROM files f WHERE f.id = media_assets.file_id AND f.project_id IS NOT media_assets.project_id);
        """
    )

    # Pass 5: Roll up per-project statistics, canonical file lists, and rebuild Dual-FTS5 indexes (`docs_fts_uni` + `docs_fts_tri`)
    _rollup_project_stats(conn, workspace_id)
    conn.execute("INSERT INTO docs_fts_uni(docs_fts_uni) VALUES('rebuild');")
    conn.execute("INSERT INTO docs_fts_tri(docs_fts_tri) VALUES('rebuild');")
    conn.commit()

    # Snapshot AFTER counts & quality invariants
    after_counts: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        """
        SELECT project_id,
               COUNT(*) AS total,
               SUM(CASE WHEN is_canonical = 1 THEN 1 ELSE 0 END) AS canonical,
               SUM(CASE WHEN verification_tier = 'ai_draft' THEN 1 ELSE 0 END) AS ai_draft
        FROM files
        WHERE workspace_id = ? AND is_excluded = 0 AND project_id IS NOT NULL
        GROUP BY project_id;
        """,
        (workspace_id,),
    ).fetchall():
        after_counts[str(r["project_id"])] = {
            "total": int(r["total"] or 0),
            "canonical": int(r["canonical"] or 0),
            "ai_draft": int(r["ai_draft"] or 0),
        }

    empty_abs_cnt = int(
        conn.execute(
            "SELECT COUNT(*) FROM files WHERE workspace_id = ? AND is_excluded = 0 AND TRIM(one_line_abstract) = '';",
            (workspace_id,),
        ).fetchone()[0]
    )

    return {
        "ok": True,
        "workspace_id": workspace_id,
        "total_recurated": len(refreshed_rows),
        "abstracts_updated": len(abs_updates),
        "empty_abstracts_remaining": empty_abs_cnt,
        "search_docs_pruned": len(sd_deletes),
        "search_docs_updated": len(sd_updates),
        "search_docs_inserted": len(sd_inserts),
        "lineage_clusters": cluster_count,
        "lineage_links": lineage_links,
        "llm_polish": llm_stats,
        "before_counts": before_counts,
        "after_counts": after_counts,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }
