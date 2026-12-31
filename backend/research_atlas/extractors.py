"""Non-destructive content extractors for text, code, PDF, DOCX, XLSX, OPJU, and PPTX."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import logging
import math
import os
import re
import warnings
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageFile

from .config import (
    MAX_FTS_BODY_CHARS,
    MAX_TEXT_EXTRACT_BYTES,
    MAX_THUMBNAIL_PIXELS,
    is_privacy_excluded,
)
from .schema import make_stable_id

warnings.filterwarnings("ignore", category=UserWarning, module="PIL")
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = max(int(MAX_THUMBNAIL_PIXELS), 500_000_000)

# ---------------------------------------------------------------------------
# Bilingual scientific tokenizer (jieba + preserved acronyms & alloy codes)
# ---------------------------------------------------------------------------

_JIEBA_READY = False
_JIEBA_MOD: Any = None

_MSE_CUSTOM_TERMS: tuple[str, ...] = (
    "GP区",
    "GP-I",
    "GP-II",
    "空位",
    "非平衡空位",
    "空位生成",
    "空位浓度",
    "位错",
    "位错钉扎",
    "位错密度",
    "电致塑性",
    "电脉冲",
    "瞬态",
    "生长机理",
    "溶质",
    "析出相",
    "溶解",
    "再结晶",
    "柯肯达尔",
    "互扩散",
    "相场",
    "有限体积",
    "氧化层",
    "晶界",
    "晶粒",
    "异常晶粒长大",
    "显微硬度",
    "预时效",
    "自然时效",
    "烘烤硬化",
    "测温",
    "热影响",
    "红外测温",
    "硅化物",
    "薄膜",
    "线扫",
    "面扫",
    "能谱",
    "背散射",
    "衍射",
    "透射电镜",
    "扫描电镜",
    "聚焦离子束",
    "金相显微镜",
)

_RE_WHITESPACE = re.compile(r"\s+")
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")
_RE_SCI_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_\-\.]{1,24}|[0-9]{3,5}")
_RE_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")
_RE_MD_DECOR = re.compile(r"^[#>*`\-\s=_|]+$")
_RE_PY_DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_RE_XML_TAGS = re.compile(r"<[^>]+>")


def _ensure_jieba() -> Any:
    global _JIEBA_READY, _JIEBA_MOD
    if _JIEBA_READY:
        return _JIEBA_MOD
    _JIEBA_READY = True
    try:
        import jieba  # type: ignore[import-not-found]

        jieba.setLogLevel(logging.ERROR)
        for term in _MSE_CUSTOM_TERMS:
            jieba.add_word(term, freq=20000)
        _JIEBA_MOD = jieba
    except Exception:
        _JIEBA_MOD = None
    return _JIEBA_MOD


def tokenize_bilingual(text: str, max_chars: int = MAX_FTS_BODY_CHARS) -> str:
    """Produce space-separated bilingual search tokens for `docs_fts_uni`.

    Combines `jieba.cut_for_search` on CJK segments with preserved raw English
    technical and scientific acronyms (`API`, `FTS5`, `SEM`, `XRD`, `FEM`),
    and split hyphen/underscore sub-tokens.
    """
    if not text:
        return ""
    clipped = text[:max_chars]
    tokens: list[str] = []
    seen_order: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip()
        if not t:
            return
        tl = t.lower()
        if len(t) == 1 and not _RE_CJK.match(t):
            return
        if tl not in seen_order:
            seen_order.add(tl)
            tokens.append(t)

    # Preserve scientific acronyms / alloy codes + split hyphen/underscore parts
    for m in _RE_SCI_TOKEN.finditer(clipped):
        raw = m.group(0).strip(".-_")
        if not raw:
            continue
        _add(raw)
        if "-" in raw or "_" in raw or "." in raw:
            for part in re.split(r"[-_.]", raw):
                if len(part) >= 2:
                    _add(part)

    # Segment CJK runs with jieba
    jb = _ensure_jieba()
    if jb is not None and _RE_CJK.search(clipped):
        try:
            for seg in jb.cut_for_search(clipped):
                s = seg.strip()
                if not s:
                    continue
                if _RE_CJK.search(s) or len(s) >= 2:
                    _add(s)
        except Exception:
            pass

    return " ".join(tokens)[:max_chars]


def clean_text(text: str, max_chars: int = MAX_FTS_BODY_CHARS) -> str:
    """Normalize control characters (incl. PowerPoint \\x0b vertical tabs) and whitespace."""
    if not text:
        return ""
    s = (
        text.replace("\x00", " ")
        .replace("\x0b", "\n")
        .replace("\x0c", "\n")
        .replace("\u2028", "\n")
        .replace("\u2029", "\n")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.split("\n")]
    out_lines: list[str] = []
    blank_run = 0
    for ln in lines:
        if not ln:
            blank_run += 1
            if blank_run <= 1 and out_lines:
                out_lines.append("")
        else:
            blank_run = 0
            out_lines.append(ln)
    joined = "\n".join(out_lines).strip()
    return joined[:max_chars]


_RE_BARE_NUM = re.compile(r"^\s*\d{1,3}\s*$")
_RE_DUP_NUM_PREFIX = re.compile(r"^\s*(\d{1,3})\s*[—\-–·:]+\s*\1\b\s*")
_RE_DUP_TITLE_SEP = re.compile(r"^\s*([^—\n]{2,60}?)\s*—\s*\1(?=[（(\s：:，,。.\-—]|$)")
_RE_INLINE_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\r]+")


def clean_inline_text(text: str, max_len: int = 400) -> str:
    """Clean single-line titles/captions: strip vertical tabs/control chars and collapse spaces."""
    if not text:
        return ""
    s = _RE_INLINE_CTRL.sub(" ", text)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


_RE_BARE_NUMERIC_PPTX_ABS = re.compile(
    r"^Presentation\s*\(\d+\s*slides?\)\s*:\s*(?:\d{1,3}\s*[;,]\s*)*\d{1,3}\s*$",
    re.IGNORECASE,
)
_RE_SLASH_CMD_PREFIX = re.compile(
    r"^(?:/(?:goal|swarm|plan|compact|grill-me|learn|schedule)\b\s*)+",
    re.IGNORECASE,
)
_RE_MD_LINK_FULL = re.compile(r"\[([^\]]+)\]\((?:file:///|https?://|conversation://|codex://)[^)]+\)")
_RE_MD_LINK_TRUNC = re.compile(r"\[([^\]]+)\]\([^\)]*$")
_RE_MD_TABLE_SEP_LINE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{0,}:?\s*\|?\s*$")
_RE_MD_TABLE_SEP_INLINE = re.compile(r"\|\s*(?::?-{3,}:?\s*\|)+")
_RE_MD_HR_LINE = re.compile(r"^\s*(?:---+|\*\*\*+|===+)\s*$")
_RE_TEX_CMD_ARG = re.compile(r"\\(?:mathrm|text|mathbf|mathit|operatorname|rm|bf)\{([^{}]+)\}")
_RE_TEX_FRAC = re.compile(r"\\(?:d?frac)\{([^{}]+)\}\{([^{}]+)\}")
_RE_TEX_SQRT = re.compile(r"\\sqrt\{([^{}]+)\}")
_RE_TEX_TILDE = re.compile(r"\\(?:wide)?tilde\{([^{}]+)\}")
_RE_TEX_BAR = re.compile(r"\\(?:over)?(?:bar|line)\{([^{}]+)\}")
_RE_TEX_HAT = re.compile(r"\\(?:wide)?hat\{([^{}]+)\}")
_TEX_SYMBOL_MAP: tuple[tuple[str, str], ...] = (
    (r"^{\circ}", "°"),
    (r"^\circ", "°"),
    (r"\circ", "°"),
    (r"\degree", "°"),
    (r"\times", "×"),
    (r"\cdot", "·"),
    (r"\ll", "≪"),
    (r"\gg", "≫"),
    (r"\approx", "≈"),
    (r"\sim", "~"),
    (r"\propto", "∝"),
    (r"\infty", "∞"),
    (r"\partial", "∂"),
    (r"\nabla", "∇"),
    (r"\neq", "≠"),
    (r"\equiv", "≡"),
    (r"\leq", "≤"),
    (r"\le", "≤"),
    (r"\geq", "≥"),
    (r"\ge", "≥"),
    (r"\pm", "±"),
    (r"\rightarrow", "→"),
    (r"\to", "→"),
    (r"\sqrt", "√"),
    (r"\Delta", "Δ"),
    (r"\Omega", "Ω"),
    (r"\Phi", "Φ"),
    (r"\Psi", "Ψ"),
    (r"\mu", "μ"),
    (r"\tau", "τ"),
    (r"\sigma", "σ"),
    (r"\alpha", "α"),
    (r"\beta", "β"),
    (r"\gamma", "γ"),
    (r"\rho", "ρ"),
    (r"\lambda", "λ"),
    (r"\omega", "ω"),
    (r"\varepsilon", "ε"),
    (r"\epsilon", "ε"),
    (r"\theta", "θ"),
    (r"\eta", "η"),
    (r"\kappa", "κ"),
    (r"\nu", "ν"),
    (r"\phi", "φ"),
    (r"\chi", "χ"),
    (r"\psi", "ψ"),
)


def is_bare_numeric_pptx_abstract(text: str) -> bool:
    """Return True if a PPTX abstract only contains bare page numbers (e.g. '26; 27; 28; 29')."""
    s = (text or "").strip()
    if not s:
        return False
    return bool(_RE_BARE_NUMERIC_PPTX_ABS.match(s) or _RE_BARE_NUM.match(s))


def _clean_tex_math(match: re.Match[str]) -> str:
    inner = match.group(1)
    for _ in range(3):
        nxt = _RE_TEX_FRAC.sub(r"(\1)/(\2)", inner)
        nxt = _RE_TEX_SQRT.sub(r"√(\1)", nxt)
        nxt = _RE_TEX_TILDE.sub(r"\1̃", nxt)
        nxt = _RE_TEX_BAR.sub(r"\1̄", nxt)
        nxt = _RE_TEX_HAT.sub(r"\1̂", nxt)
        nxt = _RE_TEX_CMD_ARG.sub(r"\1", nxt)
        if nxt == inner:
            break
        inner = nxt
    for cmd, sym in _TEX_SYMBOL_MAP:
        inner = inner.replace(cmd, sym)
    inner = re.sub(r"\\[,;:! ]", " ", inner)
    inner = re.sub(r"\\(?:left|right|big|Big|quad|qquad|displaystyle)\b", " ", inner)
    inner = inner.replace("{", "").replace("}", "").replace("\\", "")
    return re.sub(r"\s+", " ", inner).strip()


def _clean_single_anchor_line(line: str) -> str:
    s = line.replace("\x0b", " ").replace("\x0c", " ").replace("\r", " ")
    if not s.strip():
        return ""
    if ("|" in s or "-" in s or "*" in s or "=" in s) and (
        _RE_MD_TABLE_SEP_LINE.match(s) or _RE_MD_HR_LINE.match(s)
    ):
        return ""
    if "[" in s:
        s = _RE_MD_LINK_FULL.sub(r"\1", s)
        s = _RE_MD_LINK_TRUNC.sub(r"\1", s)
        # Strip trailing unclosed markdown bracket from truncated anchor titles
        s = re.sub(r"（\[([^\]）]*)$", r"（\1", s)
        s = re.sub(r"\[([^\]\s]{2,40})$", r"\1", s)
    if "<!--" in s:
        s = re.sub(r"<!--.*?-->", " ", s)
    if "/" in s:
        s = _RE_SLASH_CMD_PREFIX.sub("", s.lstrip())
        s = re.sub(
            r"(\bQ:\s*|->\s*|→\s*)(?:/(?:goal|swarm|plan|compact|grill-me|learn|schedule)\b\s*)+",
            r"\1",
            s,
            flags=re.IGNORECASE,
        )
    if "#" in s:
        s = re.sub(r"^\s{0,3}#{1,6}\s+", "", s)
        s = re.sub(r"(?:^|(?<=[\s>→]))#{1,6}\s+", "", s)
    if "|" in s:
        s = _RE_MD_TABLE_SEP_INLINE.sub(" ", s)
        if s.count("|") >= 2:
            cells = [
                c.strip()
                for c in s.strip().strip("|").split("|")
                if c.strip() and not re.match(r"^:?-{2,}:?$", c.strip())
            ]
            s = " · ".join(cells)
    if "---" in s:
        s = re.sub(r"\s+---+\s+", " ", s)
    if "*" in s or "_" in s or "`" in s or "~" in s:
        if "**" in s:
            s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s).replace("**", "")
        if "__" in s:
            s = re.sub(r"__([^_]+)__", r"\1", s)
        if "`" in s:
            s = re.sub(r"`([^`]+)`", r"\1", s).replace("`", "")
        if "~~" in s:
            s = re.sub(r"~~([^~]+)~~", r"\1", s)
    if "$" in s or "\\" in s:
        if "$$" in s:
            s = re.sub(r"\$\$([^$]+)\$\$", _clean_tex_math, s)
        if "$" in s:
            s = re.sub(r"\$([^$\n]{1,120})\$", _clean_tex_math, s)
        if "\\" in s:
            for _ in range(2):
                nxt = _RE_TEX_FRAC.sub(r"(\1)/(\2)", s)
                nxt = _RE_TEX_SQRT.sub(r"√(\1)", nxt)
                nxt = _RE_TEX_TILDE.sub(r"\1̃", nxt)
                nxt = _RE_TEX_BAR.sub(r"\1̄", nxt)
                nxt = _RE_TEX_HAT.sub(r"\1̂", nxt)
                nxt = _RE_TEX_CMD_ARG.sub(r"\1", nxt)
                if nxt == s:
                    break
                s = nxt
            for cmd, sym in _TEX_SYMBOL_MAP:
                if cmd in s:
                    s = s.replace(cmd, sym)
            # Clean residual bare TeX macros & thin spaces (e.g. truncated mid-formula `$t \ll \tau_`, `\,`)
            s = re.sub(r"\\(?:mathrm|text|mathbf|mathit|operatorname|rm|bf|quad|qquad|left|right|widetilde|tilde)\b", " ", s)
            s = re.sub(r"\\[,;:! ]", " ", s)
        # Strip any unclosed/stray `$` delimiters (e.g. DB strings truncated mid-formula!)
        if "$" in s:
            s = s.replace("$", "")
    # Strip trailing dangling subscript/superscript/backslash from mid-formula truncation
    s = re.sub(r"[_^\\]+\s*$", "", s)
    if "Q:" in s or "q:" in s:
        s = re.sub(r"^Q:\s*Files mentioned by the user:\s*(?:->|→)\s*", "", s, flags=re.IGNORECASE)
    return re.sub(r"[ \t]+", " ", s).strip()


_RE_XML_META_BLOCK = re.compile(
    r"<(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE)>",
    re.IGNORECASE | re.DOTALL,
)
_RE_XML_WRAPPER_TAG = re.compile(
    r"</?(?:USER_REQUEST|ADDITIONAL_METADATA|SYSTEM_MESSAGE|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE)>",
    re.IGNORECASE,
)
_RE_LOCAL_TIME_BOILERPLATE = re.compile(
    r"^(?:(?:The\s+current\s+local\s+time\s+is\s*:|当前本地时间\s*[:：]?)\s*[^\n。；;]{3,60}[。；;\s]*)+",
    re.IGNORECASE,
)


def clean_transcript_turn_text(text: str, max_len: int = 4000) -> str:
    """Strip internal agent XML wrappers (<USER_REQUEST>, <ADDITIONAL_METADATA>...</ADDITIONAL_METADATA>) from transcript turns."""
    if not text:
        return ""
    s = text.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n")
    if "<" in s:
        s = _RE_XML_META_BLOCK.sub("", s)
        s = _RE_XML_WRAPPER_TAG.sub("", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s[:max_len]


def clean_anchor_text(text: str, max_len: int = 400, *, preserve_newlines: bool = False) -> str:
    """Strip raw Markdown headings (###), pipe tables, LaTeX $...$, XML wrappers, and /goal prefixes for UI display."""
    if not text:
        return ""
    raw = text.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n")
    if "<" in raw:
        raw = _RE_XML_META_BLOCK.sub(" ", raw)
        raw = _RE_XML_WRAPPER_TAG.sub(" ", raw)
    if preserve_newlines:
        out_lines: list[str] = []
        for ln in raw.split("\n"):
            cl = _clean_single_anchor_line(ln)
            if cl:
                out_lines.append(cl)
        s = "\n".join(out_lines).strip()
    else:
        parts = [_clean_single_anchor_line(ln) for ln in raw.split("\n")]
        s = re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()
    if "时间" in s[:16] or "time" in s[:28].lower():
        s = _RE_LOCAL_TIME_BOILERPLATE.sub("", s).strip()
    if len(s) > max_len:
        cut = re.sub(r"[\$_^\\]+\s*$", "", s[: max_len - 1].rstrip()).rstrip()
        return cut + "…"
    return re.sub(r"[\$_^\\]+\s*$", "", s).strip()


def clean_slide_caption(
    title: str,
    secondary: str = "",
    *,
    slide_no: int | None = None,
    fallback_label: str = "",
    max_len: int = 320,
) -> str:
    """Build a clean deduplicated caption from slide title + notes/body (no \\x0b or '30 — 30')."""
    t = clean_inline_text(title, 200)
    sec = clean_inline_text(secondary, 260)

    # Strip bare slide-number prefix from title when redundant
    if _RE_BARE_NUM.match(t):
        num = t.strip()
        if sec:
            sec = re.sub(rf"^{re.escape(num)}\b[\s—\-–·:]*", "", sec).strip()
            t = f"Slide {slide_no or num}"
        else:
            t = f"Slide {slide_no or num}"

    if t and sec:
        if sec.lower().startswith(t.lower()):
            combined = sec
        elif t.lower().startswith(sec.lower()):
            combined = t
        elif t.startswith("Slide "):
            combined = f"{t} · {sec}"
        else:
            combined = f"{t} — {sec}"
    else:
        combined = t or sec or clean_inline_text(fallback_label, 200)

    combined = _RE_DUP_NUM_PREFIX.sub(lambda m: f"Slide {m.group(1)} · ", combined)
    combined = _RE_DUP_TITLE_SEP.sub(r"\1", combined)
    return clean_inline_text(combined, max_len)


def make_one_line_abstract(text: str, fallback_title: str = "", max_len: int = 220) -> str:
    """Build a crisp 1-sentence abstract from extracted text."""
    if text:
        for line in text.splitlines():
            s = line.strip()
            if not s or len(s) < 6 or _RE_MD_DECOR.match(s):
                continue
            # Strip markdown heading markers / bullet prefixes
            s = re.sub(r"^(?:#{1,6}\s+|[-*•]\s+|\d+\.\s+)", "", s).strip()
            s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
            s = _RE_WHITESPACE.sub(" ", s).strip()
            if len(s) < 6:
                continue
            # Cut at first sentence terminator if long
            if len(s) > max_len:
                for sep in ("。", ". ", "；", "; "):
                    idx = s.find(sep)
                    if 24 <= idx <= max_len:
                        return s[: idx + (1 if sep in ("。", "；") else 1)].strip()
                return s[: max_len - 1].rstrip() + "…"
            return s
    fb = _RE_WHITESPACE.sub(" ", fallback_title).strip()
    return fb[:max_len]


# ---------------------------------------------------------------------------
# Perceptual dHash helpers (shared with media_indexer M3 caption inheritance)
# ---------------------------------------------------------------------------


def compute_dhash_from_pil(img: Image.Image, hash_size: int = 8) -> str | None:
    """Compute a 64-bit difference hash (dHash) as a 16-character lowercase hex string."""
    try:
        gray = img.convert("L").resize(
            (hash_size + 1, hash_size),
            Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS,
        )
        pixels = list(gray.getdata())
        bits = 0
        for row in range(hash_size):
            offset = row * (hash_size + 1)
            for col in range(hash_size):
                bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
        return f"{bits:0{hash_size * hash_size // 4}x}"
    except Exception:
        return None


def compute_dhash_from_bytes(data: bytes) -> tuple[str | None, int | None, int | None]:
    """Decode image bytes safely and return (dhash_hex, width, height)."""
    if not data:
        return None, None, None
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w * h > MAX_THUMBNAIL_PIXELS:
                return None, w, h
            # Normalize 16-bit grayscale images before dHash
            if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
                im_norm = _normalize_high_bitdepth_pil(im)
                dh = compute_dhash_from_pil(im_norm)
            else:
                dh = compute_dhash_from_pil(im)
            return dh, w, h
    except Exception:
        return None, None, None


def _normalize_high_bitdepth_pil(im: Image.Image) -> Image.Image:
    """Normalize 16-bit/float microscopy PIL image via 1%-99% percentile stretch to 8-bit L."""
    try:
        import numpy as np

        arr = np.asarray(im, dtype=np.float32)
        if arr.size == 0:
            return im.convert("L")
        lo, hi = np.percentile(arr, [1.0, 99.0])
        if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
            lo = float(np.nanmin(arr))
            hi = float(np.nanmax(arr))
        if hi <= lo:
            scaled = np.zeros(arr.shape, dtype=np.uint8)
        else:
            scaled = np.clip((arr - lo) / (hi - lo) * 255.0, 0, 255).astype(np.uint8)
        return Image.fromarray(scaled, mode="L")
    except Exception:
        return im.convert("L")


def hamming_distance_hex(h1: str | None, h2: str | None) -> int:
    """Hamming distance between two hex perceptual hashes (returns 64 if invalid)."""
    if not h1 or not h2 or len(h1) != len(h2):
        return 64
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except Exception:
        return 64


# ---------------------------------------------------------------------------
# Format-specific extractors
# ---------------------------------------------------------------------------


def _empty_result(reason: str | None = None, excluded: bool = False) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if reason:
        meta["note"] = reason
    if excluded:
        meta["excluded"] = True
    return {
        "abstract": "",
        "preview": "",
        "body": "",
        "jieba_tokens": "",
        "page_count": None,
        "metadata": meta,
    }


def _read_text_bounded(abs_path: Path, max_bytes: int = 262_144) -> str:
    try:
        size = abs_path.stat().st_size
        if size > MAX_TEXT_EXTRACT_BYTES:
            read_len = min(max_bytes, MAX_TEXT_EXTRACT_BYTES)
        else:
            read_len = min(size, max_bytes)
        with abs_path.open("rb") as f:
            raw = f.read(read_len)
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_text_like(abs_path: Path, ext: str) -> dict[str, Any]:
    raw_text = _read_text_bounded(abs_path)
    if not raw_text:
        return _empty_result("empty_or_unreadable")

    meta: dict[str, Any] = {"format": ext.lstrip(".")}
    abstract = ""

    if ext == ".md":
        headings: list[str] = []
        first_para = ""
        for ln in raw_text.splitlines():
            m = _RE_MD_HEADING.match(ln)
            if m:
                headings.append(m.group(1).strip())
            elif not first_para and ln.strip() and not _RE_MD_DECOR.match(ln):
                first_para = ln.strip()
        if headings:
            meta["headings"] = headings[:8]
            abstract = headings[0]
            if first_para and first_para != headings[0] and len(abstract) < 120:
                abstract = f"{abstract} — {make_one_line_abstract(first_para, max_len=140)}"
    elif ext in (".py", ".pyi"):
        defs: list[str] = []
        doc_match = re.match(r'\s*(?:r|u|f)?(?:\"""(.*?)\"""|\'\'\'(.*?)\'\'\')', raw_text, re.DOTALL)
        doc_line = ""
        if doc_match:
            doc_line = make_one_line_abstract(doc_match.group(1) or doc_match.group(2) or "")
        for ln in raw_text.splitlines()[:400]:
            dm = _RE_PY_DEF.match(ln)
            if dm:
                defs.append(dm.group(1))
        meta["symbols"] = defs[:25]
        if doc_line:
            abstract = doc_line
        elif defs:
            abstract = f"Python module defining {', '.join(defs[:6])}"
    elif ext == ".json":
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                keys = list(obj.keys())[:20]
                meta["top_keys"] = keys
                abstract = f"JSON object ({len(obj)} keys): {', '.join(str(k) for k in keys[:8])}"
            elif isinstance(obj, list):
                meta["list_len"] = len(obj)
                abstract = f"JSON array ({len(obj)} items)"
        except Exception:
            pass
    elif ext == ".csv":
        lines = [ln.strip() for ln in raw_text.splitlines()[:25] if ln.strip()]
        if lines:
            header = lines[0][:300]
            meta["header"] = header
            abstract = f"CSV table columns: {header[:180]}"
            raw_text = "\n".join(lines[:15])

    body = clean_text(raw_text, MAX_FTS_BODY_CHARS)
    if not abstract:
        abstract = make_one_line_abstract(body, fallback_title=abs_path.stem)
    preview = body[:800]
    return {
        "abstract": abstract[:240],
        "preview": preview,
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": None,
        "metadata": meta,
    }


def _extract_pdf(abs_path: Path, rel_path: str = "") -> dict[str, Any]:
    import pymupdf  # Strictly use `pymupdf` (not deprecated `fitz`)

    meta: dict[str, Any] = {"format": "pdf"}
    page_count: int | None = None
    chunks: list[str] = []
    total_chars = 0

    try:
        with pymupdf.open(str(abs_path)) as doc:
            page_count = int(doc.page_count)
            doc_meta = doc.metadata or {}
            if doc_meta.get("title"):
                meta["pdf_title"] = str(doc_meta["title"]).strip()[:200]
            if doc_meta.get("author"):
                meta["pdf_author"] = str(doc_meta["author"]).strip()[:200]

            max_pages = min(page_count, 16)
            for idx in range(max_pages):
                if total_chars >= MAX_FTS_BODY_CHARS:
                    break
                page = doc.load_page(idx)
                txt = (page.get_text("text") or "").strip()
                if txt:
                    chunks.append(f"[p.{idx + 1}] {txt}")
                    total_chars += len(txt) + 8
    except Exception as exc:
        return _empty_result(f"pdf_error:{type(exc).__name__}")

    body = clean_text("\n\n".join(chunks), MAX_FTS_BODY_CHARS)
    norm_rel = rel_path.replace("\\", "/").lower()
    plot_path_hint = any(
        tok in norm_rel for tok in ("comsol/", "figures/", "/plot", "fig_", "fig ", "图片/", "chart")
    )
    # 1-page vector plot detection (COMSOL / matplotlib figure exports vs multi-page papers)
    is_vector_plot = bool(
        page_count == 1 and (len(body) < 420 or (plot_path_hint and len(body) < 900))
    )
    meta["is_vector_plot"] = is_vector_plot
    meta["pdf_kind"] = "vector_plot" if is_vector_plot else "document"

    if is_vector_plot:
        hint_text = make_one_line_abstract(body.replace("[p.1]", "").strip(), fallback_title=abs_path.stem, max_len=160)
        abstract = f"Vector figure/plot (1p): {hint_text}" if hint_text else f"Vector figure/plot: {abs_path.stem}"
    else:
        title_hint = str(meta.get("pdf_title") or "").strip()
        if title_hint and len(title_hint) >= 6:
            abstract = title_hint[:220]
        else:
            abstract = make_one_line_abstract(body.replace("[p.1]", "").strip(), fallback_title=abs_path.stem)

    return {
        "abstract": abstract[:240],
        "preview": body[:800],
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": page_count,
        "metadata": meta,
    }


def _extract_docx(abs_path: Path) -> dict[str, Any]:
    import docx  # python-docx

    meta: dict[str, Any] = {"format": "docx"}
    parts: list[str] = []
    headings: list[str] = []
    total_chars = 0

    try:
        document = docx.Document(str(abs_path))
        para_count = 0
        for p in document.paragraphs:
            txt = (p.text or "").strip()
            if not txt:
                continue
            para_count += 1
            style_name = getattr(getattr(p, "style", None), "name", "") or ""
            if style_name.lower().startswith("heading") and len(headings) < 10:
                headings.append(txt[:160])
            if total_chars < MAX_FTS_BODY_CHARS:
                parts.append(txt)
                total_chars += len(txt)

        table_count = len(document.tables)
        for tbl in document.tables[:12]:
            if total_chars >= MAX_FTS_BODY_CHARS:
                break
            for row in tbl.rows[:25]:
                cells = [re.sub(r"\s+", " ", (c.text or "").strip()) for c in row.cells]
                row_txt = " | ".join(c for c in cells if c)
                if row_txt:
                    parts.append(row_txt)
                    total_chars += len(row_txt)
                    if total_chars >= MAX_FTS_BODY_CHARS:
                        break

        meta["paragraph_count"] = para_count
        meta["table_count"] = table_count
        if headings:
            meta["headings"] = headings
    except Exception as exc:
        return _empty_result(f"docx_error:{type(exc).__name__}")

    body = clean_text("\n".join(parts), MAX_FTS_BODY_CHARS)
    abstract = headings[0] if headings else make_one_line_abstract(body, fallback_title=abs_path.stem)
    return {
        "abstract": abstract[:240],
        "preview": body[:800],
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": None,
        "metadata": meta,
    }


def extract_docx_embedded_media(abs_path: Path, rel_path: str = "") -> list[dict[str, Any]]:
    """Extract embedded images & document caption context from a `.docx` for M3 inheritance."""
    excluded, _ = is_privacy_excluded(rel_path or str(abs_path))
    if excluded or not abs_path.exists():
        return []
    results: list[dict[str, Any]] = []
    try:
        captions: list[str] = []
        with zipfile.ZipFile(str(abs_path), "r") as zf:
            if "word/document.xml" in zf.namelist():
                xml_bytes = zf.read("word/document.xml")
                text_all = _RE_XML_TAGS.sub(" ", xml_bytes.decode("utf-8", errors="ignore"))
                for m in re.finditer(
                    r"(?:Fig(?:ure)?\.?\s*\d+[a-zA-Z]?|图\s*\d+[\.\-\d]*)[^\n。\.]{0,180}",
                    text_all,
                    re.IGNORECASE,
                ):
                    cap = _RE_WHITESPACE.sub(" ", m.group(0)).strip()
                    if cap:
                        captions.append(cap)
            media_entries = [
                n for n in zf.namelist()
                if n.startswith("word/media/") and not n.endswith("/")
            ]
            for idx, entry in enumerate(media_entries[:80]):
                ext = Path(entry).suffix.lower()
                if ext not in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"):
                    continue
                data = zf.read(entry)
                if len(data) < 512 or len(data) > 40 * 1024 * 1024:
                    continue
                sha = hashlib.sha256(data).hexdigest()
                dh, w, h = compute_dhash_from_bytes(data)
                cap_label = captions[idx] if idx < len(captions) else abs_path.stem
                results.append(
                    {
                        "entry": entry,
                        "sha256": sha,
                        "dhash": dh,
                        "width": w,
                        "height": h,
                        "caption_hint": cap_label[:260],
                    }
                )
    except Exception:
        return []
    return results


def _extract_xlsx(abs_path: Path) -> dict[str, Any]:
    import openpyxl

    meta: dict[str, Any] = {"format": "xlsx", "sheets": []}
    lines: list[str] = []
    sheet_summaries: list[str] = []

    wb = None
    try:
        wb = openpyxl.load_workbook(str(abs_path), read_only=True, data_only=True)
        for sheet_name in wb.sheetnames[:24]:
            ws = wb[sheet_name]
            headers: list[str] = []
            col_mins: dict[int, float] = {}
            col_maxs: dict[int, float] = {}
            sample_texts: list[str] = []
            row_count = 0

            for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                if r_idx >= 200:
                    break
                non_empty = [c for c in row[:40] if c is not None and str(c).strip() != ""]
                if not non_empty:
                    continue
                row_count += 1
                if not headers:
                    headers = [str(c).strip()[:60] for c in row[:40] if c is not None and str(c).strip() != ""]
                    continue
                for c_idx, val in enumerate(row[:24]):
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                        if c_idx not in col_mins or val < col_mins[c_idx]:
                            col_mins[c_idx] = float(val)
                        if c_idx not in col_maxs or val > col_maxs[c_idx]:
                            col_maxs[c_idx] = float(val)
                    elif isinstance(val, str) and len(sample_texts) < 12:
                        sv = val.strip()
                        if 2 <= len(sv) <= 80 and sv not in sample_texts:
                            sample_texts.append(sv)

            stats_bits: list[str] = []
            for c_idx in sorted(col_mins.keys())[:6]:
                h_name = headers[c_idx] if c_idx < len(headers) else f"col{c_idx + 1}"
                stats_bits.append(f"{h_name}=[{col_mins[c_idx]:g}..{col_maxs[c_idx]:g}]")

            sheet_info = {
                "name": sheet_name,
                "headers": headers[:25],
                "sampled_rows": row_count,
                "numeric_ranges": stats_bits,
            }
            meta["sheets"].append(sheet_info)
            hdr_str = ", ".join(headers[:12])
            sheet_summaries.append(f"{sheet_name}({hdr_str})" if hdr_str else sheet_name)
            lines.append(f"Sheet [{sheet_name}]: headers={hdr_str}")
            if stats_bits:
                lines.append("  ranges: " + "; ".join(stats_bits))
            if sample_texts:
                lines.append("  samples: " + " | ".join(sample_texts[:8]))
    except Exception as exc:
        return _empty_result(f"xlsx_error:{type(exc).__name__}")
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass

    body = clean_text("\n".join(lines), MAX_FTS_BODY_CHARS)
    abstract = f"Workbook ({len(meta['sheets'])} sheets): " + "; ".join(sheet_summaries[:4])
    return {
        "abstract": abstract[:240],
        "preview": body[:800],
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": len(meta["sheets"]),
        "metadata": meta,
    }


def _extract_xls_legacy(abs_path: Path) -> dict[str, Any]:
    """Best-effort metadata & label extraction from legacy BIFF `.xls` without requiring xlrd."""
    meta: dict[str, Any] = {"format": "xls"}
    try:
        raw = abs_path.read_bytes()[:2_000_000]
        # Extract printable UTF-16LE strings and ASCII labels commonly found in BIFF8 SST/BoundSheet
        utf16_hits = re.findall(rb"(?:[\x20-\x7e]\x00){4,60}", raw)
        decoded: list[str] = []
        seen: set[str] = set()
        for h in utf16_hits:
            s = h.decode("utf-16-le", errors="ignore").strip()
            if len(s) >= 4 and s not in seen and not s.startswith(("Root Entry", "Workbook", "SummaryInformation")):
                seen.add(s)
                decoded.append(s)
                if len(decoded) >= 120:
                    break
        body = clean_text(" | ".join(decoded), MAX_FTS_BODY_CHARS)
        abstract = make_one_line_abstract(body, fallback_title=f"Legacy Excel workbook: {abs_path.stem}")
        meta["extracted_labels"] = len(decoded)
        return {
            "abstract": abstract[:240],
            "preview": body[:800],
            "body": body,
            "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
            "page_count": None,
            "metadata": meta,
        }
    except Exception as exc:
        return _empty_result(f"xls_error:{type(exc).__name__}")


def _extract_opju(abs_path: Path) -> dict[str, Any]:
    """Extract OriginLab `.opju` metadata (handles both ZIP XML and binary `CPYUA` Origin files)."""
    meta: dict[str, Any] = {"format": "opju"}
    tokens: list[str] = []

    try:
        if zipfile.is_zipfile(str(abs_path)):
            meta["container"] = "zip_xml"
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                names = zf.namelist()
                meta["zip_entries"] = names[:40]
                for name in names[:60]:
                    if name.lower().endswith((".xml", ".txt", ".json", ".ogs", ".ini")):
                        try:
                            data = zf.read(name)[:65_536].decode("utf-8", errors="ignore")
                            if name.lower().endswith(".xml"):
                                try:
                                    root = ET.fromstring(data)
                                    for el in root.iter():
                                        for k in ("Name", "LongName", "Label", "Comments", "Units", "Title"):
                                            v = el.attrib.get(k)
                                            if v and v.strip():
                                                tokens.append(f"{k}:{v.strip()}")
                                        if el.text and el.text.strip() and len(el.text.strip()) <= 160:
                                            tokens.append(el.text.strip())
                                except Exception:
                                    tokens.append(_RE_XML_TAGS.sub(" ", data)[:2000])
                            else:
                                tokens.append(data[:2000])
                        except Exception:
                            continue
        else:
            raw = abs_path.read_bytes()[:4_000_000]
            header_line = raw[:48].split(b"\n", 1)[0].decode("ascii", errors="ignore").strip()
            meta["container"] = "origin_cpyua" if header_line.startswith("CPYUA") else "origin_binary"
            if header_line:
                meta["origin_header"] = header_line
            # Check for embedded ZIP stream inside binary wrapper
            pk = raw.find(b"PK\x03\x04")
            if pk != -1:
                try:
                    with zipfile.ZipFile(io.BytesIO(raw[pk:]), "r") as zf:
                        meta["embedded_zip_entries"] = zf.namelist()[:30]
                        tokens.extend(zf.namelist()[:30])
                except Exception:
                    pass
            # Extract readable ASCII/UTF-8 identifiers (sheet/graph/column names)
            seen: set[str] = set()
            for m in re.finditer(rb"[A-Za-z][A-Za-z0-9_\-\.\s/]{3,64}", raw):
                s = m.group(0).decode("ascii", errors="ignore").strip()
                if len(s) >= 4 and s not in seen and not s.startswith(("CPYUA", "PrvwOPJU")):
                    seen.add(s)
                    tokens.append(s)
                    if len(tokens) >= 120:
                        break
    except Exception as exc:
        return _empty_result(f"opju_error:{type(exc).__name__}")

    body = clean_text(" | ".join(tokens), MAX_FTS_BODY_CHARS)
    abstract = f"OriginLab project ({meta.get('container', 'opju')}): {abs_path.stem}"
    if tokens:
        abstract = f"{abstract} — {', '.join(tokens[:5])}"
    return {
        "abstract": abstract[:240],
        "preview": body[:800],
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": None,
        "metadata": meta,
    }


def extract_pptx_slides(
    abs_path: Path,
    file_id: str,
    project_id: str | None = None,
    *,
    compute_media_hashes: bool = True,
    rel_path: str = "",
) -> list[dict[str, Any]]:
    """Extract per-slide text, speaker notes, tables, and embedded image hashes from `.pptx`.

    Binding signature per ARCHITECTURE.md §2:
      `extract_pptx_slides(abs_path: Path, file_id: str, project_id: str | None = None) -> list[dict[str, Any]]`
    """
    excluded, _ = is_privacy_excluded(rel_path or str(abs_path))
    if excluded or not abs_path.exists():
        return []

    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    slides_out: list[dict[str, Any]] = []
    try:
        prs = Presentation(str(abs_path))
    except Exception:
        return []

    def _collect_shape(
        shape: Any,
        body_parts: list[str],
        table_parts: list[str],
        media_items: list[dict[str, Any]],
        title_shape: Any,
    ) -> None:
        if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
            for sub in getattr(shape, "shapes", []):
                _collect_shape(sub, body_parts, table_parts, media_items, title_shape)
            return

        if getattr(shape, "has_text_frame", False) and shape != title_shape:
            txt = (shape.text_frame.text or "").strip()
            if txt:
                body_parts.append(txt)

        if getattr(shape, "has_table", False):
            rows_txt: list[str] = []
            try:
                for row in shape.table.rows:
                    cells = [re.sub(r"\s+", " ", (c.text or "").strip()) for c in row.cells]
                    joined = " | ".join(c for c in cells if c)
                    if joined:
                        rows_txt.append(joined)
            except Exception:
                pass
            if rows_txt:
                table_parts.append("\n".join(rows_txt))

        if compute_media_hashes and getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.PICTURE:
            try:
                img_obj = shape.image
                blob = img_obj.blob
                if blob and 256 <= len(blob) <= 50 * 1024 * 1024:
                    sha = hashlib.sha256(blob).hexdigest()
                    dh, w, h = compute_dhash_from_bytes(blob)
                    media_items.append(
                        {
                            "sha256": sha,
                            "dhash": dh,
                            "ext": f".{(img_obj.ext or 'bin').lower().lstrip('.')}",
                            "width": w,
                            "height": h,
                            "size_bytes": len(blob),
                        }
                    )
            except Exception:
                pass

    for slide_no, slide in enumerate(prs.slides, start=1):
        title_shape = getattr(slide.shapes, "title", None)
        title = ""
        if title_shape is not None and getattr(title_shape, "has_text_frame", False):
            title = clean_inline_text(title_shape.text_frame.text or "", 260)

        body_parts: list[str] = []
        table_parts: list[str] = []
        media_items: list[dict[str, Any]] = []

        for shape in slide.shapes:
            _collect_shape(shape, body_parts, table_parts, media_items, title_shape)

        cleaned_body = clean_text("\n".join(body_parts), 8000)

        # If slide has no explicit title (or only a bare page number like "26"), promote first real line
        if (not title or _RE_BARE_NUM.match(title)) and cleaned_body:
            for cand_ln in cleaned_body.splitlines():
                c = clean_inline_text(cand_ln, 160)
                if 2 <= len(c) <= 140 and not _RE_BARE_NUM.match(c):
                    title = c
                    break
        if _RE_BARE_NUM.match(title):
            title = f"Slide {slide_no}"

        speaker_notes = ""
        try:
            if slide.has_notes_slide and slide.notes_slide and slide.notes_slide.notes_text_frame:
                speaker_notes = clean_text(slide.notes_slide.notes_text_frame.text or "", 4000)
        except Exception:
            speaker_notes = ""

        slide_id = make_stable_id("slide", file_id or str(abs_path), str(slide_no))
        slides_out.append(
            {
                "id": slide_id,
                "file_id": file_id,
                "project_id": project_id,
                "slide_no": slide_no,
                "title": clean_inline_text(title, 260),
                "body_text": cleaned_body,
                "speaker_notes": speaker_notes,
                "tables_text": clean_text("\n".join(table_parts), 4000),
                "embedded_media_hashes": media_items,
            }
        )

    return slides_out


_PPTX_RASTER_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
)


def _resolve_pptx_zip_target(target: str) -> str:
    """Resolve a slide relationship target like '../media/image1.png' to 'ppt/media/image1.png'."""
    t = (target or "").strip().replace("\\", "/")
    if not t:
        return ""
    if t.startswith("/"):
        return t.lstrip("/")
    # Relative to ppt/slides/
    parts = ["ppt", "slides"] + t.split("/")
    stack: list[str] = []
    for seg in parts:
        if not seg or seg == ".":
            continue
        if seg == "..":
            if stack:
                stack.pop()
        else:
            stack.append(seg)
    return "/".join(stack)


def list_pptx_slide_image_entries(abs_path: Path, rel_path: str = "") -> dict[int, list[str]]:
    """Fast ZIP-only map `{slide_no: ['ppt/media/image1.png', ...]}` for embedded raster pictures."""
    excluded, _ = is_privacy_excluded(rel_path or str(abs_path))
    if excluded or not abs_path.exists() or not zipfile.is_zipfile(str(abs_path)):
        return {}

    result: dict[int, list[str]] = {}
    try:
        with zipfile.ZipFile(str(abs_path), "r") as zf:
            names_set = set(zf.namelist())
            rel_entries = [
                n for n in names_set
                if n.startswith("ppt/slides/_rels/slide") and n.endswith(".xml.rels")
            ]
            for rel_entry in rel_entries:
                m = re.search(r"slide(\d+)\.xml\.rels$", rel_entry)
                if not m:
                    continue
                slide_no = int(m.group(1))
                try:
                    rel_root = ET.fromstring(zf.read(rel_entry))
                except Exception:
                    continue

                rid_to_target: dict[str, str] = {}
                rels_order: list[str] = []
                for el in rel_root:
                    rtype = str(el.attrib.get("Type") or "")
                    if not rtype.endswith("/image"):
                        continue
                    if str(el.attrib.get("TargetMode") or "").lower() == "external":
                        continue
                    rid = str(el.attrib.get("Id") or "")
                    zip_target = _resolve_pptx_zip_target(str(el.attrib.get("Target") or ""))
                    if not zip_target or zip_target not in names_set:
                        continue
                    ext = Path(zip_target).suffix.lower()
                    if ext not in _PPTX_RASTER_EXTS:
                        continue
                    rid_to_target[rid] = zip_target
                    rels_order.append(zip_target)

                if not rid_to_target:
                    continue

                # Order images by visual appearance in slideN.xml (`r:embed` attributes) if present
                ordered: list[str] = []
                seen_t: set[str] = set()
                slide_xml_entry = f"ppt/slides/slide{slide_no}.xml"
                if slide_xml_entry in names_set:
                    try:
                        s_root = ET.fromstring(zf.read(slide_xml_entry))
                        for node in s_root.iter():
                            for attr_k, attr_v in node.attrib.items():
                                if attr_k.endswith("}embed") or attr_k == "embed":
                                    tgt = rid_to_target.get(str(attr_v))
                                    if tgt and tgt not in seen_t:
                                        seen_t.add(tgt)
                                        ordered.append(tgt)
                    except Exception:
                        pass

                for tgt in rels_order:
                    if tgt not in seen_t:
                        seen_t.add(tgt)
                        ordered.append(tgt)

                if ordered:
                    result[slide_no] = ordered
    except Exception:
        return {}
    return result


def extract_pptx_slide_embedded_image_bytes(
    abs_path: Path,
    slide_no: int,
    idx: int,
    rel_path: str = "",
) -> tuple[bytes | None, str | None]:
    """Read raw bytes and extension of the `idx`-th embedded image on slide `slide_no`."""
    if idx < 0 or slide_no < 1:
        return None, None
    excluded, _ = is_privacy_excluded(rel_path or str(abs_path))
    if excluded or not abs_path.exists() or not zipfile.is_zipfile(str(abs_path)):
        return None, None

    entries_by_slide = list_pptx_slide_image_entries(abs_path, rel_path=rel_path)
    slide_imgs = entries_by_slide.get(int(slide_no)) or []
    if idx >= len(slide_imgs):
        return None, None

    zip_entry = slide_imgs[idx]
    try:
        with zipfile.ZipFile(str(abs_path), "r") as zf:
            info = zf.getinfo(zip_entry)
            if info.file_size > 60 * 1024 * 1024:
                return None, None
            return zf.read(zip_entry), Path(zip_entry).suffix.lower()
    except Exception:
        return None, None


def _extract_pptx_summary(abs_path: Path, rel_path: str = "") -> dict[str, Any]:
    slides = extract_pptx_slides(
        abs_path,
        file_id="",
        project_id=None,
        compute_media_hashes=False,
        rel_path=rel_path,
    )
    if not slides:
        return _empty_result("pptx_empty_or_unreadable")

    titles = [
        s["title"]
        for s in slides
        if s["title"] and not _RE_BARE_NUM.match(s["title"]) and not re.match(r"^Slide\s+\d+$", s["title"])
    ]
    if not titles:
        titles = [s["title"] for s in slides if s["title"] and not _RE_BARE_NUM.match(s["title"])]
    chunks: list[str] = []
    for s in slides:
        header = f"[Slide {s['slide_no']}] {s['title']}".strip()
        parts = [header]
        if s["body_text"]:
            parts.append(s["body_text"])
        if s["speaker_notes"]:
            parts.append(f"Notes: {s['speaker_notes']}")
        if s["tables_text"]:
            parts.append(s["tables_text"])
        chunks.append("\n".join(parts))

    body = clean_text("\n\n".join(chunks), MAX_FTS_BODY_CHARS)
    first_titles = "; ".join(titles[:4])
    abstract = f"Presentation ({len(slides)} slides): {first_titles}" if first_titles else f"Presentation ({len(slides)} slides): {abs_path.stem}"
    return {
        "abstract": abstract[:240],
        "preview": body[:800],
        "body": body,
        "jieba_tokens": tokenize_bilingual(f"{abs_path.stem} {abstract} {body}"),
        "page_count": len(slides),
        "metadata": {
            "format": "pptx",
            "slide_count": len(slides),
            "first_slide_title": titles[0] if titles else "",
            "slide_titles": titles[:15],
        },
    }


# ---------------------------------------------------------------------------
# Static Python AST & JSON Causal Provenance Extractors (Zero Code Execution)
# ---------------------------------------------------------------------------

_PY_AST_PROVENANCE_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_JSON_PROVENANCE_CACHE: dict[tuple[str, int], dict[str, Any]] = {}

_AST_READ_FUNCS: frozenset[str] = frozenset(
    {
        "read_csv",
        "read_excel",
        "read_table",
        "read_fwf",
        "read_parquet",
        "read_json",
        "read_feather",
        "read_hdf",
        "loadtxt",
        "genfromtxt",
        "fromfile",
        "imread",
        "read_text",
        "read_bytes",
    }
)
_AST_WRITE_FUNCS: frozenset[str] = frozenset(
    {
        "savefig",
        "to_csv",
        "to_excel",
        "to_parquet",
        "to_json",
        "to_feather",
        "to_hdf",
        "imwrite",
        "imsave",
        "savetxt",
        "save",
        "savez",
        "savez_compressed",
        "write_text",
        "write_bytes",
    }
)
_AST_KNOWN_FILE_EXTS: frozenset[str] = frozenset(
    {
        ".csv",
        ".tsv",
        ".dat",
        ".xlsx",
        ".xls",
        ".json",
        ".yaml",
        ".yml",
        ".txt",
        ".md",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".jpg",
        ".jpeg",
        ".webp",
        ".bmp",
        ".pdf",
        ".pptx",
        ".docx",
        ".emd",
        ".h5oina",
        ".h5",
        ".hdf5",
        ".npy",
        ".npz",
        ".raw",
        ".opju",
        ".mph",
        ".lmp",
    }
)
_RE_PHYS_CONST_INCLUDE = re.compile(
    r"(?:ALLOY|MATERIAL|SPECIMEN|SAMPLE|CURRENT|DENSITY|VOLTAGE|PULSE|TEMP|AMBIENT|"
    r"DURATION|FREQ|KV|MAG|SKIP|IGNORE|PEAK_HEIGHT|THERMAL_FIT|FIT_INITIAL|RESISTIVITY|"
    r"SPECIFIC_HEAT|THICKNESS|WIDTH|LENGTH|DIFFUSION|ANNEAL|HOLD_TIME)",
    re.IGNORECASE,
)
_RE_STYLE_CONST_EXCLUDE = re.compile(
    r"(?:^COLOR_|^FIG_|^LINE_WIDTH|^MARKER_|^TICK_|^AXIS_|^LEGEND_|^GRID_|^FONT_|"
    r"ZORDER|ALPHA|BBOX|_LABEL$|^SUBPLOT_|^RC_PARAMS$|^SAVE_|^DISPLAY_|^TEXT_|"
    r"^HIDDEN_|^RANDOM_JITTER|^JITTER_|^COL_|^TRACE_COL_|_TEMPLATE$|^NON_INTERACTIVE|"
    r"_INDEX$|_COLUMN_|^HEADER_ROW)",
    re.IGNORECASE,
)
_RE_CORPUS_ABS_PREFIX = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/]+[\\/]+(?:Desktop|Documents)[\\/]+[^\\/]+[\\/]+",
    re.IGNORECASE,
)


def _format_ast_stmt_preview(src_lines: list[str], lineno: int, end_lineno: int | None = None, max_chars: int = 112) -> str:
    """Format a 1-based Python statement cleanly onto a single readable preview line (`L26: ...`)."""
    if lineno < 1 or lineno > len(src_lines):
        return ""
    end_ln = min(len(src_lines), max(lineno, int(end_lineno or lineno)))
    if end_ln - lineno > 4:
        end_ln = lineno + 4
    if end_ln == lineno:
        joined = src_lines[lineno - 1].strip()
    else:
        segs = [src_lines[i].strip() for i in range(lineno - 1, end_ln) if src_lines[i].strip()]
        joined = " ".join(segs)
        joined = re.sub(r"\(\s+", "(", joined)
        joined = re.sub(r"\s+\)", ")", joined)
    joined = _RE_CORPUS_ABS_PREFIX.sub("…/", joined)
    joined = re.sub(r"[ \t]{2,}", " ", joined).strip()
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1].rstrip() + "…"
    return f"L{lineno}: {joined}"


def _ast_callee_names(func_node: ast.AST) -> tuple[str, str]:
    """Return `(short_func_name, qualified_func_name)` for an `ast.Call.func` node."""
    if isinstance(func_node, ast.Name):
        return func_node.id, func_node.id
    if isinstance(func_node, ast.Attribute):
        short = func_node.attr
        if isinstance(func_node.value, ast.Name):
            return short, f"{func_node.value.id}.{short}"
        if isinstance(func_node.value, ast.Attribute) and isinstance(func_node.value.value, ast.Name):
            return short, f"{func_node.value.value.id}.{func_node.value.attr}.{short}"
        return short, short
    return "", ""


def _eval_ast_path_expr(
    node: ast.AST | None,
    sym_map: dict[str, tuple[str, int]],
    script_dir: str,
) -> tuple[str | None, int | None]:
    """Statically resolve constant/Path/f-string expressions without executing any code."""
    if node is None:
        return None, None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (str, int, float)) and not isinstance(node.value, bool):
            return str(node.value), None
        return None, None
    if isinstance(node, ast.Name):
        if node.id in sym_map:
            return sym_map[node.id]
        return None, None
    if isinstance(node, ast.Attribute):
        bval, bdef = _eval_ast_path_expr(node.value, sym_map, script_dir)
        if bval:
            if node.attr == "parent":
                return str(Path(bval).parent), bdef
            if node.attr == "name":
                return Path(bval).name, bdef
            if node.attr == "stem":
                return Path(bval).stem, bdef
        return None, None
    if isinstance(node, ast.Call):
        short_fn, qual_fn = _ast_callee_names(node.func)
        if isinstance(node.func, ast.Attribute) and short_fn in ("resolve", "expanduser", "absolute"):
            return _eval_ast_path_expr(node.func.value, sym_map, script_dir)
        if short_fn in ("Path", "PurePath", "WindowsPath", "PosixPath"):
            if not node.args:
                return script_dir, None
            parts: list[str] = []
            first_def: int | None = None
            for arg in node.args:
                av, ad = _eval_ast_path_expr(arg, sym_map, script_dir)
                if av is None:
                    return None, None
                parts.append(av)
                if first_def is None and ad is not None:
                    first_def = ad
            return str(Path(*parts)), first_def
        if short_fn == "join" and ("path" in qual_fn.lower() or qual_fn == "join"):
            parts_j: list[str] = []
            first_def_j: int | None = None
            for arg in node.args:
                av, ad = _eval_ast_path_expr(arg, sym_map, script_dir)
                if av is None:
                    return None, None
                parts_j.append(av)
                if first_def_j is None and ad is not None:
                    first_def_j = ad
            return (os.path.join(*parts_j), first_def_j) if parts_j else (None, None)
        if short_fn == "dirname" and node.args:
            av, ad = _eval_ast_path_expr(node.args[0], sym_map, script_dir)
            return (str(Path(av).parent), ad) if av else (None, None)
        if short_fn in ("str", "abspath", "realpath") and node.args:
            return _eval_ast_path_expr(node.args[0], sym_map, script_dir)
        return None, None
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Div):
            lv, ld = _eval_ast_path_expr(node.left, sym_map, script_dir)
            rv, rd = _eval_ast_path_expr(node.right, sym_map, script_dir)
            if lv and rv:
                return str(Path(lv) / rv), (rd or ld)
        elif isinstance(node.op, ast.Add):
            lv, ld = _eval_ast_path_expr(node.left, sym_map, script_dir)
            rv, rd = _eval_ast_path_expr(node.right, sym_map, script_dir)
            if lv is not None and rv is not None:
                return f"{lv}{rv}", (rd or ld)
        return None, None
    if isinstance(node, ast.JoinedStr):
        fparts: list[str] = []
        fdef: int | None = None
        has_lit = False
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                fparts.append(v.value)
                if v.value.strip("/\\._- "):
                    has_lit = True
            elif isinstance(v, ast.FormattedValue):
                fv, fd = _eval_ast_path_expr(v.value, sym_map, script_dir)
                if fv is not None:
                    fparts.append(fv)
                    if fdef is None and fd is not None:
                        fdef = fd
                else:
                    fparts.append("*")
        joined = "".join(fparts).strip()
        if has_lit and joined and joined != "*":
            return joined, fdef
    return None, None


def _looks_like_file_ref(val: str) -> bool:
    s = (val or "").strip()
    if not s or len(s) > 420 or "\n" in s or s in (".", "..", "*"):
        return False
    ext = Path(s.replace("*", "x")).suffix.lower()
    return ext in _AST_KNOWN_FILE_EXTS


def _normalize_resolved_ref(raw_ref: str, script_dir: Path) -> tuple[str, str]:
    """Return `(resolved_abs_or_norm_path, basename)` relative to `script_dir` when appropriate."""
    cleaned = raw_ref.strip().strip('"').strip("'")
    p_obj = Path(cleaned.replace("*", "__WILD__"))
    bname = p_obj.name.replace("__WILD__", "*")
    if os.path.isabs(cleaned):
        norm_p = os.path.normpath(cleaned)
        return norm_p, bname
    # Relative path or bare filename in script's directory
    cand = os.path.normpath(str(script_dir / cleaned))
    return cand, bname


def extract_python_io_provenance(py_path: Path | str) -> dict[str, Any]:
    """Statically parse a `.py` script with `ast.parse` to extract IO dependencies, constants & preview lines.

    NEVER executes user code and NEVER parses truncated `search_docs.body`.
    Cached in-memory by `(abs_path, mtime_ns)`.
    """
    abs_p = Path(py_path)
    empty = {
        "reads": [],
        "generates": [],
        "constants": {},
        "constant_entries": [],
        "script_preview_lines": [],
    }
    excluded, _ = is_privacy_excluded(str(abs_p))
    if excluded or not abs_p.exists() or not abs_p.is_file():
        return empty
    try:
        st = abs_p.stat()
        if st.st_size <= 0 or st.st_size > 1_600_000:
            return empty
    except OSError:
        return empty

    cache_key = (str(abs_p), int(st.st_mtime_ns))
    cached = _PY_AST_PROVENANCE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        raw_bytes = abs_p.read_bytes()
        try:
            src = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            src = raw_bytes.decode("gb18030", errors="replace")
        tree = ast.parse(src, filename=str(abs_p))
    except Exception:
        return empty

    src_lines = src.splitlines()
    script_dir = abs_p.resolve().parent
    script_dir_s = str(script_dir)
    sym_map: dict[str, tuple[str, int]] = {"__file__": (str(abs_p.resolve()), 1)}
    sym_end_line: dict[str, int] = {}

    constants: dict[str, Any] = {}
    constant_entries: list[dict[str, Any]] = []

    def _record_assign(targets: list[ast.AST], value_node: ast.AST | None, lineno: int, end_lineno: int | None, is_module_top: bool) -> None:
        if value_node is None:
            return
        val_s, _ = _eval_ast_path_expr(value_node, sym_map, script_dir_s)
        raw_const: Any = None
        if isinstance(value_node, ast.Constant) and isinstance(value_node.value, (str, int, float)) and not isinstance(value_node.value, bool):
            raw_const = value_node.value
        elif isinstance(value_node, ast.UnaryOp) and isinstance(value_node.op, ast.USub) and isinstance(value_node.operand, ast.Constant) and isinstance(value_node.operand.value, (int, float)):
            raw_const = -value_node.operand.value

        for tgt in targets:
            if isinstance(tgt, ast.Name):
                vname = tgt.id
                if val_s is not None:
                    sym_map[vname] = (val_s, lineno)
                    sym_end_line[vname] = int(end_lineno or lineno)
                if (
                    is_module_top
                    and raw_const is not None
                    and _RE_PHYS_CONST_INCLUDE.search(vname)
                    and not _RE_STYLE_CONST_EXCLUDE.search(vname)
                    and not _looks_like_file_ref(str(raw_const))
                ):
                    constants[vname] = raw_const
                    constant_entries.append(
                        {
                            "name": vname,
                            "value": raw_const,
                            "line": lineno,
                            "preview": _format_ast_stmt_preview(src_lines, lineno, end_lineno),
                        }
                    )

    # Pass 1: Module-level assignments (in order), then function/main-block assignments
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            _record_assign(stmt.targets, stmt.value, stmt.lineno, getattr(stmt, "end_lineno", stmt.lineno), True)
        elif isinstance(stmt, ast.AnnAssign):
            _record_assign([stmt.target], stmt.value, stmt.lineno, getattr(stmt, "end_lineno", stmt.lineno), True)

    for node in ast.walk(tree):
        if node in tree.body:
            continue
        if isinstance(node, ast.Assign):
            _record_assign(node.targets, node.value, node.lineno, getattr(node, "end_lineno", node.lineno), False)
        elif isinstance(node, ast.AnnAssign):
            _record_assign([node.target], node.value, node.lineno, getattr(node, "end_lineno", node.lineno), False)

    reads_out: list[dict[str, Any]] = []
    generates_out: list[dict[str, Any]] = []
    seen_reads: set[str] = set()
    seen_gens: set[str] = set()

    def _extract_open_mode(call_node: ast.Call, mode_arg_idx: int = 1) -> str:
        if len(call_node.args) > mode_arg_idx:
            mv, _ = _eval_ast_path_expr(call_node.args[mode_arg_idx], sym_map, script_dir_s)
            if mv:
                return mv.lower()
        for kw in call_node.keywords:
            if kw.arg == "mode":
                mv, _ = _eval_ast_path_expr(kw.value, sym_map, script_dir_s)
                if mv:
                    return mv.lower()
        return "r"

    def _first_path_arg(call_node: ast.Call, kw_names: tuple[str, ...]) -> ast.AST | None:
        if call_node.args:
            return call_node.args[0]
        for kw in call_node.keywords:
            if kw.arg in kw_names:
                return kw.value
        return None

    # Sort all Call nodes by line number for deterministic provenance order
    call_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    call_nodes.sort(key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)))

    for cnode in call_nodes:
        short_fn, qual_fn = _ast_callee_names(cnode.func)
        if not short_fn or short_fn in ("loads", "dumps"):
            continue
        c_line = int(getattr(cnode, "lineno", 1))
        c_end = int(getattr(cnode, "end_lineno", c_line) or c_line)

        relation: str | None = None
        target_expr: ast.AST | None = None

        if short_fn in ("read_text", "read_bytes") and isinstance(cnode.func, ast.Attribute):
            relation = "reads"
            target_expr = cnode.func.value
        elif short_fn in ("write_text", "write_bytes") and isinstance(cnode.func, ast.Attribute):
            relation = "generates"
            target_expr = cnode.func.value
        elif short_fn in _AST_READ_FUNCS or (short_fn == "load" and any(p in qual_fn.lower() for p in ("np.", "numpy.", "torch.", "tifffile."))):
            relation = "reads"
            target_expr = _first_path_arg(cnode, ("filepath_or_buffer", "io", "fname", "file", "path", "fp"))
        elif short_fn in _AST_WRITE_FUNCS:
            relation = "generates"
            target_expr = _first_path_arg(cnode, ("fname", "path_or_buf", "excel_writer", "path", "file", "fp"))
        elif short_fn in ("open", "File", "ZipFile"):
            if isinstance(cnode.func, ast.Attribute) and short_fn == "open" and qual_fn not in (
                "Image.open",
                "pymupdf.open",
                "fitz.open",
                "io.open",
                "codecs.open",
                "gzip.open",
            ):
                # Path.open(mode=...)
                mode_s = _extract_open_mode(cnode, mode_arg_idx=0)
                target_expr = cnode.func.value
            else:
                mode_s = _extract_open_mode(cnode, mode_arg_idx=1)
                target_expr = _first_path_arg(cnode, ("file", "name", "filename", "fp"))
            relation = "generates" if any(ch in mode_s for ch in ("w", "a", "x")) else "reads"
        elif short_fn in ("glob", "rglob") and isinstance(cnode.func, ast.Attribute):
            base_v, base_d = _eval_ast_path_expr(cnode.func.value, sym_map, script_dir_s)
            pat_v, _ = _eval_ast_path_expr(cnode.args[0], sym_map, script_dir_s) if cnode.args else (None, None)
            if base_v and pat_v and _looks_like_file_ref(pat_v):
                comb = str(Path(base_v) / pat_v)
                norm_p, bname = _normalize_resolved_ref(comb, script_dir)
                key_l = norm_p.lower()
                if key_l not in seen_reads:
                    seen_reads.add(key_l)
                    reads_out.append(
                        {
                            "raw_ref": comb,
                            "resolved_path": norm_p,
                            "basename": bname,
                            "is_glob": "*" in bname,
                            "func": qual_fn,
                            "call_line": c_line,
                            "def_line": base_d,
                            "preview": _format_ast_stmt_preview(src_lines, c_line, c_end),
                        }
                    )
            continue

        if not relation or target_expr is None:
            continue

        # Trace symbol definition line if argument is a variable name (`INPUT_CSV`, `figure_png_path`)
        arg_sym_name = target_expr.id if isinstance(target_expr, ast.Name) else None
        res_val, def_ln = _eval_ast_path_expr(target_expr, sym_map, script_dir_s)
        if not res_val or not _looks_like_file_ref(res_val):
            continue
        if arg_sym_name and arg_sym_name in sym_map:
            def_ln = sym_map[arg_sym_name][1]

        norm_p, bname = _normalize_resolved_ref(res_val, script_dir)
        key_l = norm_p.lower()
        rec = {
            "raw_ref": res_val,
            "resolved_path": norm_p,
            "basename": bname,
            "is_glob": "*" in bname,
            "symbol": arg_sym_name,
            "func": qual_fn,
            "call_line": c_line,
            "def_line": def_ln,
            "def_preview": (
                _format_ast_stmt_preview(src_lines, def_ln, sym_end_line.get(arg_sym_name or "", def_ln))
                if def_ln
                else ""
            ),
            "preview": _format_ast_stmt_preview(src_lines, c_line, c_end),
        }
        if relation == "reads":
            if key_l not in seen_reads:
                seen_reads.add(key_l)
                reads_out.append(rec)
        else:
            if key_l not in seen_gens:
                seen_gens.add(key_l)
                generates_out.append(rec)

    # Fallback: capture explicit top-level `INPUT_*` / `SOURCE_*` or `OUTPUT_*` / `FIG_*_PATH` file constants
    # when passed into indirect helper functions so provenance is still complete.
    for vname, (vval, vln) in sym_map.items():
        if vname == "__file__" or not _looks_like_file_ref(vval):
            continue
        vn_u = vname.upper()
        norm_p, bname = _normalize_resolved_ref(vval, script_dir)
        key_l = norm_p.lower()
        if vn_u.startswith(("INPUT_", "SOURCE_", "RAW_FILE", "DATA_FILE")) and key_l not in seen_reads:
            seen_reads.add(key_l)
            reads_out.append(
                {
                    "raw_ref": vval,
                    "resolved_path": norm_p,
                    "basename": bname,
                    "is_glob": "*" in bname,
                    "symbol": vname,
                    "func": "const_input",
                    "call_line": vln,
                    "def_line": vln,
                    "def_preview": _format_ast_stmt_preview(src_lines, vln, sym_end_line.get(vname, vln)),
                    "preview": _format_ast_stmt_preview(src_lines, vln, sym_end_line.get(vname, vln)),
                }
            )

    # Assemble crisp, line-sorted `script_preview_lines` (Z = -1 Code Bubble lens on DatasetSuiteCard!)
    picked_lines: dict[int, str] = {}
    for r_it in reads_out[:2]:
        if r_it.get("def_line") and r_it.get("def_preview"):
            picked_lines.setdefault(int(r_it["def_line"]), str(r_it["def_preview"]))
        if r_it.get("call_line") and r_it.get("preview"):
            picked_lines.setdefault(int(r_it["call_line"]), str(r_it["preview"]))
    ranked_consts = sorted(
        constant_entries,
        key=lambda c: (
            0
            if re.search(
                r"(?:ALLOY|MATERIAL|SPECIMEN|CURRENT|VOLTAGE|PULSE|SKIP|IGNORE|PEAK_HEIGHT|AMBIENT|ANNEAL|HOLD_TIME)",
                str(c["name"]),
                re.IGNORECASE,
            )
            else 1,
            int(c["line"]),
        ),
    )
    for c_it in ranked_consts[:4]:
        if c_it.get("line") and c_it.get("preview"):
            picked_lines.setdefault(int(c_it["line"]), str(c_it["preview"]))
    # Prefer figure/image outputs first in preview lines, then summary CSV outputs
    gens_for_preview = sorted(
        generates_out,
        key=lambda g: (0 if Path(str(g["basename"]).replace("*", "x")).suffix.lower() in (".png", ".svg", ".tif", ".tiff", ".pdf") else 1, int(g["call_line"])),
    )
    for g_it in gens_for_preview[:2]:
        if g_it.get("def_line") and g_it.get("def_preview") and len(picked_lines) < 9:
            picked_lines.setdefault(int(g_it["def_line"]), str(g_it["def_preview"]))
        if g_it.get("call_line") and g_it.get("preview"):
            picked_lines.setdefault(int(g_it["call_line"]), str(g_it["preview"]))

    if not picked_lines:
        for idx, raw_ln in enumerate(src_lines[:45], start=1):
            st_ln = raw_ln.strip()
            if st_ln and not st_ln.startswith(("#", '"""', "'''", "import ", "from ")):
                picked_lines[idx] = _format_ast_stmt_preview(src_lines, idx, idx)
                if len(picked_lines) >= 6:
                    break

    preview_lines = [picked_lines[k] for k in sorted(picked_lines)[:9] if picked_lines[k]]
    res_obj = {
        "reads": reads_out,
        "generates": generates_out,
        "constants": constants,
        "constant_entries": constant_entries,
        "script_preview_lines": preview_lines,
    }
    if len(_PY_AST_PROVENANCE_CACHE) >= 512:
        _PY_AST_PROVENANCE_CACHE.pop(next(iter(_PY_AST_PROVENANCE_CACHE)))
    _PY_AST_PROVENANCE_CACHE[cache_key] = res_obj
    return res_obj


def extract_json_provenance(json_path: Path | str) -> dict[str, Any]:
    """Extract verified script/input/parameter provenance from `analysis_parameters.json` (<1 ms, cached)."""
    abs_p = Path(json_path)
    empty: dict[str, Any] = {
        "source_script": None,
        "data_directory": None,
        "files": [],
        "parameters_summary_zh": "",
        "raw_params": {},
    }
    excluded, _ = is_privacy_excluded(str(abs_p))
    if excluded or not abs_p.exists() or not abs_p.is_file():
        return empty
    try:
        st = abs_p.stat()
        if st.st_size <= 0 or st.st_size > 262_144:
            return empty
    except OSError:
        return empty

    ck = (str(abs_p), int(st.st_mtime_ns))
    if ck in _JSON_PROVENANCE_CACHE:
        return _JSON_PROVENANCE_CACHE[ck]

    try:
        obj = json.loads(abs_p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return empty
    if not isinstance(obj, dict):
        return empty

    src_script = str(obj.get("source_script") or "").strip() or None
    data_dir = str(obj.get("data_directory") or "").strip() or None
    raw_files = obj.get("files")
    files_list = [str(x).strip() for x in raw_files if str(x).strip()] if isinstance(raw_files, list) else []

    summary_parts: list[str] = []
    if obj.get("current_density_A_mm2") is not None:
        summary_parts.append(f"{obj['current_density_A_mm2']} A/mm²")
    elif obj.get("current_A") is not None:
        summary_parts.append(f"{obj['current_A']} A")
    if obj.get("peak_height_min_C") is not None:
        summary_parts.append(f"峰值 ≥{obj['peak_height_min_C']} °C")
    if obj.get("skip_first_peaks") is not None:
        summary_parts.append(f"忽略前 {obj['skip_first_peaks']} 峰")
    if obj.get("error_bar_mode") in ("std", "sem"):
        summary_parts.append("均值±SD" if obj["error_bar_mode"] == "std" else "均值±SEM")

    res = {
        "source_script": src_script,
        "data_directory": data_dir,
        "files": files_list,
        "parameters_summary_zh": " · ".join(summary_parts),
        "raw_params": obj,
    }
    if len(_JSON_PROVENANCE_CACHE) >= 256:
        _JSON_PROVENANCE_CACHE.pop(next(iter(_JSON_PROVENANCE_CACHE)))
    _JSON_PROVENANCE_CACHE[ck] = res
    return res


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


def extract_file_content(abs_path: Path, ext: str, rel_path: str = "") -> dict[str, Any]:
    """Extract clean, bounded content & bilingual tokens for supported research files.

    Binding signature per ARCHITECTURE.md §2:
      `extract_file_content(abs_path: Path, ext: str, rel_path: str = "") -> dict[str, Any]`
    """
    abs_path = Path(abs_path)
    check_rel = rel_path or str(abs_path)
    excluded, reason = is_privacy_excluded(check_rel)
    if excluded:
        return _empty_result(reason or "privacy_excluded", excluded=True)

    if not abs_path.exists() or not abs_path.is_file():
        return _empty_result("file_not_found")

    ext_norm = ext.lower() if ext.startswith(".") else f".{ext.lower()}" if ext else abs_path.suffix.lower()

    try:
        if ext_norm == ".pdf":
            return _extract_pdf(abs_path, rel_path=rel_path)
        if ext_norm == ".docx":
            return _extract_docx(abs_path)
        if ext_norm == ".xlsx":
            return _extract_xlsx(abs_path)
        if ext_norm == ".xls":
            return _extract_xls_legacy(abs_path)
        if ext_norm == ".opju":
            return _extract_opju(abs_path)
        if ext_norm == ".pptx":
            return _extract_pptx_summary(abs_path, rel_path=rel_path)
        if ext_norm in (
            ".md",
            ".txt",
            ".py",
            ".pyi",
            ".ts",
            ".tsx",
            ".js",
            ".mjs",
            ".json",
            ".yaml",
            ".yml",
            ".toml",
            ".tex",
            ".bib",
            ".lmp",
            ".ini",
            ".cfg",
            ".csv",
            ".xml",
            ".html",
            ".htm",
        ):
            return _extract_text_like(abs_path, ext_norm)
    except Exception as exc:
        return _empty_result(f"extract_error:{type(exc).__name__}")

    return _empty_result(f"unsupported_ext:{ext_norm}")
