"""High-Performance Open-Source Universal Thumbnail & Preview Engine.

Combines:
  1. `pyvips` (`libvips 8.18+` C/SIMD shrink-on-load streaming decoder) as primary fast path
     for huge publication figures (132 MP+ LZW RGBA TIFFs) and standard raster/SVG assets.
  2. `tifffile` + `imagecodecs` (C LZW/Deflate/ZSTD codecs) with automatic percentile contrast
     stretch (1%–99.5%) and `log1p` reciprocal-space stretch for 16-bit/32-bit float dark
     STEM/TEM/SAED/EBSD scientific TIFFs.
  3. `cv2.imdecode` (`IMREAD_REDUCED_COLOR_*` via UTF-16 safe `np.fromfile`) + `Pillow`
     (`Image.MAX_IMAGE_PIXELS = 500_000_000`) secondary fallbacks.
  4. `pymupdf` (`MuPDF` C engine) ~10–15 ms arbitrary PDF page renderer (`?page=N`).
  5. Velox `.emd` / Oxford `.h5oina` HDF5 stream preview & `.pptx` 16:9 slide delegation.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import sqlite3
import threading
import warnings
from pathlib import Path
from typing import Any

from PIL import Image, ImageFile

from .artifact_families import (
    ROLE_BADGE_MAP,
    classify_artifact_hygiene,
    find_paired_plot_candidate,
    infer_dataset_suite_info,
)
from . import config as _cfg
from .config import THUMBS_DIR, detect_soffice_path, ensure_atlas_dirs, is_privacy_excluded

warnings.filterwarnings("ignore", category=UserWarning, module="PIL")
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
logging.getLogger("tifffile").setLevel(logging.ERROR)

ImageFile.LOAD_TRUNCATED_IMAGES = True
# Eliminate DecompressionBombWarning/Error on 132+ MP (14455x9122) publication figures
UNIVERSAL_MAX_IMAGE_PIXELS = 500_000_000
Image.MAX_IMAGE_PIXELS = UNIVERSAL_MAX_IMAGE_PIXELS

VISUAL_IMAGE_EXTS: frozenset[str] = frozenset(
    {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".svg", ".gif", ".psd", ".emf", ".wmf", ".jip"}
)
MICROSCOPY_PREVIEW_EXTS: frozenset[str] = frozenset({".emd", ".h5oina", ".oipx"})
OFFICE_PAGED_DOC_EXTS: frozenset[str] = frozenset({".docx", ".doc", ".rtf", ".odt"})
DOC_PREVIEW_EXTS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".doc", ".rtf", ".odt", ".pptx", ".ppt", ".xlsx", ".xls", ".ods", ".ipynb", ".html", ".htm"}
)
CURVE_DATA_EXTS: frozenset[str] = frozenset(
    {".csv", ".tsv", ".dat", ".xy", ".x_y", ".prn", ".jdx", ".xrdml", ".raw", ".lut"}
)
CONTAINER_SCI_EXTS: frozenset[str] = frozenset(
    {".mph", ".opju", ".oggu", ".opj", ".mp4", ".avi", ".npy", ".npz", ".vasp", ".poscar", ".cif", ".xyz", ".extxyz", ".stl", ".dxf"}
)
PAGINATED_THUMB_EXTS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".doc", ".rtf", ".odt", ".pptx", ".ppt", ".tif", ".tiff", ".xlsx", ".xls", ".ods", ".opju", ".oggu", ".opj", ".ipynb"}
)
UNIVERSAL_THUMB_EXTS: frozenset[str] = (
    VISUAL_IMAGE_EXTS | MICROSCOPY_PREVIEW_EXTS | DOC_PREVIEW_EXTS | CURVE_DATA_EXTS | CONTAINER_SCI_EXTS
)
_RE_POSCAR_THUMB_NAME = re.compile(r"^(?:poscar|contcar)(?:$|[_.\-0-9])", re.IGNORECASE)

_RE_DIFFRACTION_NAME = re.compile(
    r"(?:\bSAED\b|\bDP\b|\bFFT\b|diffract|\b330\s*mm\b|\b\d{2,4}\s*mm\s*ceta\b)",
    re.IGNORECASE,
)

# Pure publication-white alpha composite background (#175: zero gray/black rims on transparent plots/SVGs/PNGs)
_ALPHA_BG_RGB = [255.0, 255.0, 255.0]
_ALPHA_BG_TUPLE = (255, 255, 255)

_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}
_PDF_PAGE_COUNT_CACHE: dict[str, int] = {}
_PPTX_SLIDE_COUNT_CACHE: dict[tuple[str, int, int], int] = {}
_PDF_DOC_CACHE_GUARD = threading.Lock()
_PDF_DOC_CACHE: dict[str, tuple[int, threading.Lock, Any]] = {}

_PYVIPS_AVAILABLE: bool | None = None


def _get_cached_pdf_doc(abs_path: Path) -> tuple[threading.Lock, Any] | None:
    """Thread-safe 4-slot `pymupdf.Document` LRU cache so scrolling PDF pages 1..N never re-parses xref/fonts."""
    import pymupdf

    key = str(abs_path)
    try:
        mtime_ns = int(abs_path.stat().st_mtime_ns)
    except OSError:
        return None

    with _PDF_DOC_CACHE_GUARD:
        ent = _PDF_DOC_CACHE.get(key)
        if ent is not None and ent[0] == mtime_ns:
            return ent[1], ent[2]
        if ent is not None:
            _PDF_DOC_CACHE.pop(key, None)
        if len(_PDF_DOC_CACHE) >= 4:
            old_k = next(iter(_PDF_DOC_CACHE.keys()))
            _, old_lk, old_doc = _PDF_DOC_CACHE.pop(old_k)
            try:
                with old_lk:
                    old_doc.close()
            except Exception:
                pass
        try:
            doc = pymupdf.open(key)
        except Exception:
            return None
        doc_lk = threading.Lock()
        _PDF_DOC_CACHE[key] = (mtime_ns, doc_lk, doc)
        _PDF_PAGE_COUNT_CACHE[key] = int(doc.page_count)
        return doc_lk, doc


def get_pdf_page_count(abs_path: Path | str) -> int | None:
    """Fast (<1.5 ms, in-memory cached) PyMuPDF header `page_count` reader for `.pdf` files."""
    key = str(abs_path or "")
    if not key:
        return None
    cached = _PDF_PAGE_COUNT_CACHE.get(key)
    if cached is not None:
        return cached
    p = Path(key)
    if not p.exists() or not p.is_file():
        return None
    try:
        import pymupdf

        with pymupdf.open(str(p)) as doc:
            cnt = int(doc.page_count)
        if cnt > 0:
            if len(_PDF_PAGE_COUNT_CACHE) > 4096:
                _PDF_PAGE_COUNT_CACHE.clear()
            _PDF_PAGE_COUNT_CACHE[key] = cnt
            return cnt
    except Exception:
        return None
    return None


def get_pptx_slide_count(abs_path: Path | str) -> int | None:
    """Fast (<1 ms, stat-memoized) OOXML ZIP slide counter for `.pptx` (and ZIP-based `.ppt`)."""
    import zipfile

    key = str(abs_path or "")
    if not key:
        return None
    p = Path(key)
    try:
        st = p.stat()
        if st.st_size <= 0:
            return None
        ckey = (str(p).lower(), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None

    cached = _PPTX_SLIDE_COUNT_CACHE.get(ckey)
    if cached is not None:
        return cached

    try:
        with p.open("rb") as fh:
            if fh.read(4) != b"PK\x03\x04":
                return None
        with zipfile.ZipFile(str(p), "r") as zf:
            cnt = sum(
                1
                for n in zf.namelist()
                if n.startswith("ppt/slides/slide") and n.endswith(".xml")
            )
        if cnt > 0:
            if len(_PPTX_SLIDE_COUNT_CACHE) > 4096:
                _PPTX_SLIDE_COUNT_CACHE.clear()
            _PPTX_SLIDE_COUNT_CACHE[ckey] = cnt
            return cnt
    except Exception:
        return None
    return None


def get_document_page_count(
    conn: sqlite3.Connection | None,
    file_id: str,
    abs_path: Path | str,
    ext_l: str,
    *,
    db_page_count: int | None = None,
) -> int | None:
    """Resolve accurate unlimited total page/slide/sheet count across PDF, Office docs, PPTX/PPT, TIFF, IPYNB, OPJU."""
    e = normalize_ext(ext_l, str(abs_path))
    p = Path(str(abs_path or ""))
    db_pc = int(db_page_count) if (db_page_count is not None and int(db_page_count) > 0) else None

    if e == ".pdf":
        live_pc = get_pdf_page_count(p) if p.is_file() else None
        return live_pc or db_pc
    if e in OFFICE_PAGED_DOC_EXTS:
        if p.is_file():
            live_pc = get_office_doc_page_count(p, file_id=file_id)
            if live_pc and live_pc > 0:
                return live_pc
        return db_pc or 1
    if e == ".pptx":
        db_slides = 0
        if conn is not None and file_id:
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM ppt_slides WHERE file_id = ?;",
                    (file_id,),
                ).fetchone()
                db_slides = int(row[0] or 0) if row else 0
            except Exception:
                db_slides = 0
        zip_slides = get_pptx_slide_count(p) if p.is_file() else None
        best = max(db_slides, int(zip_slides or 0), int(db_pc or 0))
        return best if best > 0 else None
    if e == ".ppt":
        zip_slides = get_pptx_slide_count(p) if p.is_file() else None
        if zip_slides and zip_slides > 0:
            return zip_slides
        return db_pc or 1
    if e in (".xlsx", ".xlsm", ".xls", ".ods"):
        if p.is_file():
            sheets = extract_spreadsheet_sheets_preview(p, e)
            if sheets:
                return len(sheets)
        return db_pc
    if e in (".opju", ".oggu", ".opj"):
        if p.is_file():
            pngs, _ = extract_origin_previews_and_meta(p)
            if pngs:
                return len(pngs)
        return db_pc
    if e == ".ipynb":
        if p.is_file():
            figs, _ = extract_ipynb_figures_and_outline(p)
            if figs:
                return len(figs)
        return db_pc
    if e in (".tif", ".tiff"):
        if db_pc and db_pc > 1:
            return db_pc
        if p.is_file():
            try:
                with Image.open(str(p)) as pim:
                    nf = int(getattr(pim, "n_frames", 1) or 1)
                    if nf > 1:
                        return nf
            except Exception:
                pass
        return db_pc
    return db_pc


def list_document_preview_pages(
    conn: sqlite3.Connection | None,
    file_id: str,
    *,
    abs_path: Path | str,
    ext_l: str,
    name: str = "",
    db_page_count: int | None = None,
    width: int = 420,
    offset: int = 0,
    limit: int = 0,
) -> dict[str, Any]:
    """Return unlimited `1..N` preview page descriptors for PPTX, PPT, PDF, DOCX/Office, XLSX, OPJU, IPYNB, TIFF.

    When `limit == 0` (default), returns ALL `1..N` pages without any 4/8/60 cap; optional `offset` + `limit`
    allows windowed pagination for very large documents while preserving exact `total_pages`.
    """
    e = normalize_ext(ext_l, name or str(abs_path))
    p = Path(str(abs_path or ""))
    w = max(120, min(int(width), 1600))
    total_pages = get_document_page_count(conn, file_id, p, e, db_page_count=db_page_count) or 0
    off = max(0, int(offset))
    lim = max(0, int(limit))

    all_pages: list[dict[str, Any]] = []
    slide_thumbs: list[dict[str, Any]] = []
    pdf_pages: list[dict[str, Any]] = []

    if e == ".pptx":
        titles_by_no: dict[int, str] = {}
        if conn is not None and file_id:
            try:
                srows = conn.execute(
                    "SELECT slide_no, title FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;",
                    (file_id,),
                ).fetchall()
                for sr in srows:
                    sno = int(sr["slide_no"])
                    st = re.sub(r"\s+", " ", str(sr["title"] or "")).strip()[:90]
                    if st and not re.match(r"^\d{1,3}$", st):
                        titles_by_no[sno] = st
                if srows:
                    total_pages = max(total_pages, int(srows[-1]["slide_no"]), len(srows))
            except Exception:
                pass
        if total_pages <= 0:
            total_pages = 1
        for sno in range(1, total_pages + 1):
            stitle = titles_by_no.get(sno) or (
                (Path(name).stem[:90] if sno == 1 and name else "") or f"Slide #{sno}"
            )
            url = f"/api/slides/{file_id}/{sno}/thumb"
            slide_thumbs.append(
                {
                    "slide_no": sno,
                    "page_no": sno,
                    "label": f"P{sno:02d}",
                    "title": stitle,
                    "thumb_url": url,
                }
            )
            all_pages.append(
                {
                    "page_no": sno,
                    "slide_no": sno,
                    "label": f"P{sno:02d}",
                    "title": stitle,
                    "thumb_url": url,
                }
            )
    elif e == ".ppt":
        total_pages = max(1, total_pages)
        for sno in range(1, total_pages + 1):
            url = f"/api/files/{file_id}/thumb?w={w}&page={sno}&v={THUMB_CACHE_GEN}"
            rec = {
                "slide_no": sno,
                "page_no": sno,
                "label": f"P{sno:02d}",
                "title": f"Slide #{sno}",
                "thumb_url": url,
            }
            slide_thumbs.append(rec)
            all_pages.append(rec)
    elif e == ".pdf" or e in OFFICE_PAGED_DOC_EXTS:
        if total_pages > 0:
            for p_i in range(1, total_pages + 1):
                rec = {
                    "page_no": p_i,
                    "label": f"P{p_i:02d}",
                    "thumb_url": f"/api/files/{file_id}/thumb?w={w}&page={p_i}&v={THUMB_CACHE_GEN}",
                }
                pdf_pages.append(rec)
                all_pages.append(rec)
    elif e in (".xlsx", ".xlsm", ".xls", ".ods"):
        sheets = extract_spreadsheet_sheets_preview(p, e) if p.is_file() else []
        total_pages = len(sheets) if sheets else total_pages
        for s_i, sh in enumerate(sheets, start=1):
            all_pages.append(
                {
                    "page_no": s_i,
                    "label": str(sh.get("name") or f"Sheet{s_i}")[:24],
                    "thumb_url": f"/api/files/{file_id}/thumb?w={w}&page={s_i}&v={THUMB_CACHE_GEN}",
                }
            )
    elif e in (".opju", ".oggu", ".opj", ".ipynb", ".tif", ".tiff") and total_pages > 1:
        for p_i in range(1, total_pages + 1):
            all_pages.append(
                {
                    "page_no": p_i,
                    "label": f"#{p_i}",
                    "thumb_url": f"/api/files/{file_id}/thumb?w={w}&page={p_i}&v={THUMB_CACHE_GEN}",
                }
            )

    if lim > 0:
        sliced_pages = all_pages[off : off + lim]
        sliced_pdf = pdf_pages[off : off + lim]
        sliced_slides = slide_thumbs[off : off + lim]
        has_more = (off + lim) < len(all_pages)
    else:
        sliced_pages = all_pages[off:] if off > 0 else all_pages
        sliced_pdf = pdf_pages[off:] if off > 0 else pdf_pages
        sliced_slides = slide_thumbs[off:] if off > 0 else slide_thumbs
        has_more = False

    return {
        "total_pages": total_pages,
        "offset": off,
        "limit": lim,
        "has_more": has_more,
        "pages": sliced_pages,
        "pdf_pages": sliced_pdf,
        "slide_thumbs": sliced_slides,
    }


def _has_pyvips() -> bool:
    global _PYVIPS_AVAILABLE
    if _PYVIPS_AVAILABLE is not None:
        return _PYVIPS_AVAILABLE
    try:
        import pyvips  # noqa: F401

        _PYVIPS_AVAILABLE = True
    except Exception:
        _PYVIPS_AVAILABLE = False
    return _PYVIPS_AVAILABLE


def normalize_ext(ext: str | None, fallback_name: str = "") -> str:
    raw = (ext or "").strip().lower()
    if not raw and fallback_name:
        raw = Path(fallback_name).suffix.lower()
    if raw and not raw.startswith("."):
        raw = "." + raw
    return raw


def is_thumbable_file(name: str = "", ext: str | None = None) -> bool:
    e = normalize_ext(ext, name)
    if e in UNIVERSAL_THUMB_EXTS:
        return True
    nm = Path(name or "").name
    if nm and _RE_POSCAR_THUMB_NAME.match(nm):
        return True
    return False


def is_thumbable_ext(ext: str | None, fallback_name: str = "") -> bool:
    return is_thumbable_file(fallback_name, ext)


def infer_preview_kind(ext: str | None, fallback_name: str = "") -> str:
    """Classify file extension into UI preview_kind: image|pdf|pptx|prose_doc|text|code|data|binary."""
    e = normalize_ext(ext, fallback_name)
    nm = Path(fallback_name or "").name
    nm_l = nm.lower()
    if e in VISUAL_IMAGE_EXTS or e in MICROSCOPY_PREVIEW_EXTS or e in (".mph", ".opju", ".oggu", ".opj", ".lut", ".mp4", ".avi", ".stl", ".dxf"):
        return "image"
    if e == ".pdf":
        return "pdf"
    if e in OFFICE_PAGED_DOC_EXTS:
        return "word_paged"
    if e in (".pptx", ".ppt"):
        return "pptx"
    if e in (".cif", ".vasp", ".poscar", ".xyz", ".extxyz") or (nm and _RE_POSCAR_THUMB_NAME.match(nm)):
        return "image"
    if e in (".html", ".htm"):
        return "interactive_html"
    if e in (".md", ".markdown", ".rst", ".cff", ".tex") or (
        not e and nm_l.startswith(("readme", "license", "copying", "notice", "changelog"))
    ):
        return "prose_doc"
    if e in (
        ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".c", ".cc", ".cpp",
        ".h", ".hh", ".hpp", ".cu", ".cuh", ".m", ".mlx", ".ijm", ".sh", ".ps1", ".bat",
        ".cmd", ".sql", ".lmp", ".java", ".go", ".cs", ".rb", ".cmake",
    ):
        return "code"
    if e in (
        ".csv", ".tsv", ".dat", ".xy", ".x_y", ".prn", ".jdx", ".xrdml", ".raw",
        ".xlsx", ".xls", ".ods", ".json", ".jsonl", ".ndjson", ".npz", ".npy", ".mat",
        ".h5", ".hdf5", ".yaml", ".yml", ".ipynb",
    ):
        return "data"
    if e in (".txt", ".bib", ".ini", ".cfg", ".toml", ".log", ".out", ".xml"):
        return "text"
    return "binary"


# Disk cache generation + browser cache-bust tag for every `/api/files/{id}/thumb` image.
# Bump this whenever the rendering of an existing file changes, so stale `.webp` files on disk
# and in the browser are never served again.
THUMB_CACHE_GEN = "7"


def make_file_thumb_url(
    file_id: str | None,
    ext: str | None,
    *,
    fallback_name: str = "",
    width: int = 360,
    page: int | None = None,
    is_excluded: bool = False,
) -> str | None:
    """Return canonical `/api/files/{file_id}/thumb?w=...` URL for any visual/scientific/document file."""
    if is_excluded or not file_id:
        return None
    e = normalize_ext(ext, fallback_name)
    if not is_thumbable_file(fallback_name, e):
        return None
    w = max(64, min(int(width), 1600))
    if page is not None and int(page) >= 1 and e in PAGINATED_THUMB_EXTS:
        return f"/api/files/{file_id}/thumb?w={w}&page={int(page)}&v={THUMB_CACHE_GEN}"
    return f"/api/files/{file_id}/thumb?w={w}&v={THUMB_CACHE_GEN}"


def _make_rev_tag(size_bytes: Any, mtime_ns: Any, source_revision: Any = None) -> str:
    rev = str(source_revision or "").strip()
    if not rev:
        rev = f"{int(size_bytes or 0)}:{int(mtime_ns or 0)}"
    return hashlib.sha1(rev.encode("utf-8", errors="ignore")).hexdigest()[:10]


def _get_inflight_lock(key: str) -> threading.Lock:
    with _INFLIGHT_GUARD:
        lk = _INFLIGHT_LOCKS.get(key)
        if lk is None:
            if len(_INFLIGHT_LOCKS) > 2048:
                _INFLIGHT_LOCKS.clear()
            lk = threading.Lock()
            _INFLIGHT_LOCKS[key] = lk
        return lk


def _atomic_write_bytes(data: bytes, dest_path: Path) -> bool:
    if not data:
        return False
    tmp = dest_path.with_name(
        f".{dest_path.stem}.{os.getpid()}.{threading.get_ident()}.tmp{dest_path.suffix}"
    )
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(dest_path))
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _to_white_rgb(im: Image.Image) -> Image.Image:
    """Composite any RGBA/LA/palette-transparent PIL image onto pure (255, 255, 255) white (never black!)."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, _ALPHA_BG_TUPLE)
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _save_pil_to_webp(im: Image.Image, dest_path: Path, quality: int = 82) -> bool:
    """Encode PIL Image to WebP (using libvips fast C encoder when available, Pillow fallback)."""
    rgb = _to_white_rgb(im)

    if _has_pyvips():
        try:
            import pyvips

            raw = rgb.tobytes()
            vim = pyvips.Image.new_from_memory(raw, rgb.width, rgb.height, 3, "uchar")
            buf = vim.webpsave_buffer(Q=quality, effort=2, strip=True)
            if _atomic_write_bytes(buf, dest_path):
                return True
        except Exception:
            pass

    buf_io = io.BytesIO()
    try:
        rgb.save(buf_io, format="WEBP", quality=quality, method=3)
        return _atomic_write_bytes(buf_io.getvalue(), dest_path)
    except Exception:
        return False


def stretch_scientific_array_to_uint8(
    arr: Any,
    *,
    p_lo: float = 1.0,
    p_hi: float = 99.5,
    is_diffraction: bool = False,
) -> Any:
    """Contrast-stretch 16-bit/32-bit float scientific arrays (percentile or SAED log1p) to crisp uint8."""
    import numpy as np

    a = np.asarray(arr)
    if a.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)

    if not is_diffraction and a.dtype == np.uint8:
        a_min, a_max = int(a.min()), int(a.max())
        if a_max >= 48 or a_max <= a_min:
            return a

    f = a.astype(np.float32, copy=False)
    finite = f[np.isfinite(f)]
    if finite.size == 0:
        return np.zeros(a.shape, dtype=np.uint8)

    if is_diffraction:
        p1 = float(np.percentile(finite, 1.0))
        log_arr = np.log1p(np.maximum(0.0, f - p1))
        lf = log_arr[np.isfinite(log_arr)]
        lo, hi = np.percentile(lf, [2.0, 99.7]) if lf.size else (0.0, 1.0)
        if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
            lo, hi = float(lf.min()), float(lf.max())
        if hi <= lo:
            return np.zeros(a.shape, dtype=np.uint8)
        norm = np.clip((log_arr - lo) / (hi - lo), 0.0, 1.0)
        u8 = (norm * 255.0).astype(np.uint8)
        if float(u8.mean()) < 20.0:
            u8 = np.clip((norm ** 0.55) * 255.0, 0.0, 255.0).astype(np.uint8)
        return u8

    lo, hi = np.percentile(finite, [p_lo, p_hi])
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        lo, hi = float(finite.min()), float(finite.max())
    if hi <= lo:
        return np.zeros(a.shape, dtype=np.uint8)
    u8 = np.clip((f - lo) / (hi - lo) * 255.0, 0.0, 255.0).astype(np.uint8)
    if float(u8.mean()) < 10.0 and float(u8.std()) < 18.0 and hi > lo:
        return stretch_scientific_array_to_uint8(arr, is_diffraction=True)
    return u8


def _decode_via_pyvips_to_webp(
    abs_path: Path,
    ext_l: str,
    target_w: int,
    *,
    page: int = 1,
    is_diffraction: bool = False,
) -> bytes | None:
    """Primary C/SIMD shrink-on-load fast path via `pyvips` (`libvips 8.18+`)."""
    if is_diffraction or not _has_pyvips():
        return None
    try:
        import pyvips

        src_spec = str(abs_path)
        if ext_l in (".tif", ".tiff") and int(page) > 1:
            src_spec = f"{abs_path}[page={int(page) - 1}]"

        vim = pyvips.Image.thumbnail(src_spec, int(target_w)).copy_memory()
        if vim.width <= 0 or vim.height <= 0:
            return None

        if vim.interpretation not in ("srgb", "b-w", "rgb"):
            try:
                vim = vim.colourspace("srgb")
            except Exception:
                pass
        if vim.format != "uchar":
            if ext_l in (".tif", ".tiff"):
                return None
            vim = vim.cast("uchar")

        if vim.hasalpha():
            bg = _ALPHA_BG_RGB if vim.bands >= 4 else [_ALPHA_BG_RGB[0]]
            vim = vim.flatten(background=bg)
        if vim.bands > 3:
            vim = vim.extract_band(0, n=3)
        elif vim.bands == 2:
            vim = vim.extract_band(0)

        if ext_l in (".tif", ".tiff"):
            avg_v = float(vim.avg())
            dev_v = float(vim.deviate())
            if avg_v < 11.0 or dev_v < 2.2 or (avg_v > 253.5 and dev_v < 1.2):
                return None

        return vim.webpsave_buffer(Q=82, effort=2, strip=True)
    except Exception:
        return None


def _decode_tiff_scientific_pil(
    abs_path: Path,
    target_w: int,
    *,
    page: int = 1,
    is_diffraction: bool = False,
) -> Image.Image | None:
    """Scientific TIFF decoder (`tifffile` + `imagecodecs` C codecs) with auto-percentile / SAED log1p stretch."""
    try:
        import numpy as np
        import tifffile

        with tifffile.TiffFile(str(abs_path)) as tf:
            if not tf.pages:
                return None
            p_idx = max(0, min(int(page) - 1, len(tf.pages) - 1))
            pg = tf.pages[p_idx]
            shape = pg.shape
            if len(shape) < 2:
                return None

            if len(shape) == 3 and shape[0] in (3, 4) and shape[1] > 16 and shape[2] > 16:
                h_px, w_px = int(shape[1]), int(shape[2])
            elif len(shape) >= 3 and shape[-1] not in (1, 2, 3, 4):
                h_px, w_px = int(shape[-2]), int(shape[-1])
            else:
                h_px, w_px = int(shape[0]), int(shape[1])

            if h_px <= 0 or w_px <= 0 or h_px * w_px > UNIVERSAL_MAX_IMAGE_PIXELS:
                return None

            step = max(1, max(h_px, w_px) // (target_w * 2))
            arr = None
            if p_idx == 0 and (h_px * w_px > 25_000_000):
                try:
                    mm = tifffile.memmap(str(abs_path), mode="r")
                    arr = mm
                except Exception:
                    arr = None
            if arr is None:
                arr = pg.asarray()

            arr_np = np.asarray(arr)
            alpha_sub = None
            if arr_np.ndim == 2:
                sub = np.array(arr_np[::step, ::step])
            elif arr_np.ndim == 3:
                if arr_np.shape[2] == 4:
                    sub = np.array(arr_np[::step, ::step, :3])
                    alpha_sub = np.array(arr_np[::step, ::step, 3])
                elif arr_np.shape[2] == 3:
                    sub = np.array(arr_np[::step, ::step, :3])
                elif arr_np.shape[2] == 2:
                    sub = np.array(arr_np[::step, ::step, 0])
                    alpha_sub = np.array(arr_np[::step, ::step, 1])
                elif arr_np.shape[2] == 1:
                    sub = np.array(arr_np[::step, ::step, 0])
                elif arr_np.shape[0] in (3, 4) and arr_np.shape[1] > 16:
                    sub = np.transpose(np.array(arr_np[:3, ::step, ::step]), (1, 2, 0))
                    if arr_np.shape[0] == 4:
                        alpha_sub = np.array(arr_np[3, ::step, ::step])
                else:
                    sub = np.array(arr_np[0, ::step, ::step])
            elif arr_np.ndim >= 4:
                sub = np.array(arr_np[0, ::step, ::step, :3])
            else:
                return None

            del arr

            u8 = stretch_scientific_array_to_uint8(
                sub, p_lo=1.0, p_hi=99.5, is_diffraction=is_diffraction
            )
            if is_diffraction and u8.ndim == 3 and u8.shape[2] >= 3 and float(u8.mean()) < 15.0:
                u8 = stretch_scientific_array_to_uint8(sub[:, :, 0], is_diffraction=True)

            if alpha_sub is not None:
                a_u8 = (
                    alpha_sub
                    if alpha_sub.dtype == np.uint8
                    else stretch_scientific_array_to_uint8(alpha_sub, p_lo=0.0, p_hi=100.0)
                )
                a_f = (a_u8.astype(np.float32) / 255.0)[..., None]
                rgb_f = (
                    np.repeat(u8[..., None], 3, axis=2).astype(np.float32)
                    if u8.ndim == 2
                    else u8[:, :, :3].astype(np.float32)
                )
                bg_f = np.array(_ALPHA_BG_TUPLE, dtype=np.float32).reshape((1, 1, 3))
                comp = np.clip(rgb_f * a_f + bg_f * (1.0 - a_f), 0.0, 255.0).astype(np.uint8)
                im = Image.fromarray(comp, mode="RGB")
            elif u8.ndim == 2:
                im = Image.fromarray(u8, mode="L").convert("RGB")
            elif u8.ndim == 3 and u8.shape[2] >= 3:
                im = Image.fromarray(u8[:, :, :3], mode="RGB")
            else:
                im = Image.fromarray(u8.squeeze()).convert("RGB")

            if im.width > target_w:
                new_h = max(1, round(im.height * (target_w / im.width)))
                resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                im = im.resize((target_w, new_h), resample)
            return im
    except Exception:
        return None


def _decode_cv2_fallback_pil(
    abs_path: Path,
    target_w: int,
    *,
    is_diffraction: bool = False,
) -> Image.Image | None:
    """Secondary fallback via OpenCV `cv2.imdecode` (UTF-16 CJK path safe via `np.fromfile`)."""
    try:
        import cv2
        import numpy as np

        st_size = abs_path.stat().st_size
        if st_size <= 0 or st_size > 350 * 1024 * 1024:
            return None
        raw_buf = np.fromfile(str(abs_path), dtype=np.uint8)
        if raw_buf.size == 0:
            return None

        flag = cv2.IMREAD_UNCHANGED
        if st_size > 40 * 1024 * 1024 and target_w <= 640:
            flag = cv2.IMREAD_REDUCED_COLOR_4
        elif st_size > 15 * 1024 * 1024 and target_w <= 640:
            flag = cv2.IMREAD_REDUCED_COLOR_2

        mat = cv2.imdecode(raw_buf, flag)
        if mat is None or mat.size == 0:
            mat = cv2.imdecode(raw_buf, cv2.IMREAD_COLOR)
        if mat is None or mat.size == 0:
            return None

        h_px, w_px = int(mat.shape[0]), int(mat.shape[1])
        if w_px > target_w * 2:
            scale = (target_w * 2) / float(w_px)
            mat = cv2.resize(
                mat,
                (max(1, round(w_px * scale)), max(1, round(h_px * scale))),
                interpolation=cv2.INTER_AREA,
            )

        if mat.dtype != np.uint8 or is_diffraction:
            if mat.ndim == 3 and mat.shape[2] == 4:
                bgr = stretch_scientific_array_to_uint8(mat[:, :, :3], is_diffraction=is_diffraction)
                alpha = stretch_scientific_array_to_uint8(mat[:, :, 3], p_lo=0.0, p_hi=100.0)
                mat = np.dstack([bgr, alpha])
            else:
                mat = stretch_scientific_array_to_uint8(mat, is_diffraction=is_diffraction)

        if mat.ndim == 2:
            rgb = cv2.cvtColor(mat, cv2.COLOR_GRAY2RGB)
        elif mat.ndim == 3 and mat.shape[2] == 4:
            rgba = cv2.cvtColor(mat, cv2.COLOR_BGRA2RGBA)
            a_f = (rgba[:, :, 3:4].astype(np.float32)) / 255.0
            bg_f = np.array(_ALPHA_BG_TUPLE, dtype=np.float32).reshape((1, 1, 3))
            rgb = np.clip(rgba[:, :, :3].astype(np.float32) * a_f + bg_f * (1.0 - a_f), 0, 255).astype(np.uint8)
        else:
            rgb = cv2.cvtColor(mat[:, :, :3], cv2.COLOR_BGR2RGB)

        if rgb.shape[1] > target_w:
            new_h = max(1, round(rgb.shape[0] * (target_w / float(rgb.shape[1]))))
            rgb = cv2.resize(rgb, (target_w, new_h), interpolation=cv2.INTER_AREA)

        return Image.fromarray(rgb, mode="RGB")
    except Exception:
        return None


def _decode_pillow_fallback_pil(
    abs_path: Path,
    ext_l: str,
    target_w: int,
    *,
    page: int = 1,
    is_diffraction: bool = False,
) -> Image.Image | None:
    """Tertiary fallback via Pillow (`Image.MAX_IMAGE_PIXELS = 500_000_000`)."""
    try:
        import numpy as np

        with Image.open(str(abs_path)) as pim:
            if int(page) > 1 and getattr(pim, "n_frames", 1) > 1:
                try:
                    pim.seek(min(int(page) - 1, int(pim.n_frames) - 1))
                except Exception:
                    pass
            w, h = pim.size
            if w <= 0 or h <= 0 or w * h > UNIVERSAL_MAX_IMAGE_PIXELS:
                return None
            if ext_l in (".jpg", ".jpeg"):
                try:
                    pim.draft("RGB", (target_w * 2, target_w * 2))
                except Exception:
                    pass

            if pim.mode in ("I;16", "I;16B", "I;16L", "I", "F") or is_diffraction:
                arr_p = np.asarray(pim)
                u8 = stretch_scientific_array_to_uint8(arr_p, is_diffraction=is_diffraction)
                out = (
                    Image.fromarray(u8, mode="L").convert("RGB")
                    if u8.ndim == 2
                    else Image.fromarray(u8[:, :, :3], mode="RGB")
                )
            elif pim.mode in ("RGBA", "LA") or (pim.mode == "P" and "transparency" in pim.info):
                rgba = pim.convert("RGBA")
                bg = Image.new("RGB", rgba.size, _ALPHA_BG_TUPLE)
                bg.paste(rgba, mask=rgba.split()[3])
                out = bg
            else:
                out = pim.convert("RGB")

            if out.width > target_w:
                new_h = max(1, round(out.height * (target_w / float(out.width))))
                resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                out = out.resize((target_w, new_h), resample)
            return out
    except Exception:
        return None


_DOC_DIGEST_MEM_CACHE: dict[tuple[str, int, int], str] = {}


def compute_office_doc_proxy_key(
    abs_path: Path,
    *,
    content_hash: str | None = None,
    file_id: str = "",
    rtag: str = "",
) -> str:
    """Fast (<0.15 ms, memoized) content-addressed key for `.docx/.doc/.rtf/.odt` PDF proxies.

    Uses sampled binary content digest (`size + head_64KB + mid_64KB + tail_64KB`) so duplicate
    copies across folders (even >20 MB Word manuscripts with `content_hash IS NULL`) share one proxy!
    """
    try:
        st = abs_path.stat()
        sz = int(st.st_size)
        mns = int(st.st_mtime_ns)
        mkey = (str(abs_path), sz, mns)
        cached = _DOC_DIGEST_MEM_CACHE.get(mkey)
        if cached:
            return cached
        h = hashlib.sha1(f"{sz}:".encode("ascii"))
        with abs_path.open("rb") as f:
            if sz <= 196_608:
                h.update(f.read())
            else:
                h.update(f.read(65_536))
                f.seek(sz // 2)
                h.update(f.read(65_536))
                f.seek(max(0, sz - 65_536))
                h.update(f.read(65_536))
        dig = h.hexdigest()[:20]
        if len(_DOC_DIGEST_MEM_CACHE) > 4096:
            _DOC_DIGEST_MEM_CACHE.clear()
        _DOC_DIGEST_MEM_CACHE[mkey] = dig
        return dig
    except OSError:
        ch = (content_hash or "").strip()
        if ch:
            return hashlib.sha1(ch.encode("utf-8", errors="ignore")).hexdigest()[:20]
        return hashlib.sha1(f"{file_id}:{rtag}".encode("utf-8", errors="ignore")).hexdigest()[:20]


def _build_office_doc_story_fallback_pdf(abs_path: Path, ext_l: str, dest_pdf: Path) -> bool:
    """Fast (<30 ms) pure-Python `pymupdf.Story` white A4 multi-page PDF fallback with embedded `word/media/*` figures."""
    import html as _html
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        import pymupdf
    except Exception:
        return False

    html_parts: list[str] = [
        "<html><head><style>"
        "body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.48; color: #0f172a; }"
        "h1 { font-size: 15pt; font-weight: bold; color: #0f172a; margin: 10pt 0 6pt 0; }"
        "h2 { font-size: 12.5pt; font-weight: bold; color: #1e293b; margin: 9pt 0 4pt 0; }"
        "h3 { font-size: 11pt; font-weight: bold; color: #334155; margin: 7pt 0 3pt 0; }"
        "p { margin: 0 0 6pt 0; }"
        "table { width: 100%; border-collapse: collapse; margin: 6pt 0; font-size: 9pt; }"
        "td, th { border: 0.5pt solid #cbd5e1; padding: 3pt 5pt; }"
        "th { background-color: #f1f5f9; font-weight: bold; }"
        "div.fig { text-align: center; margin: 8pt 0; }"
        "</style></head><body>"
    ]
    arch = pymupdf.Archive()
    added_blocks = 0

    try:
        if ext_l == ".docx" and abs_path.is_file():
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                nset = set(zf.namelist())
                rels_img: dict[str, str] = {}
                if "word/_rels/document.xml.rels" in nset:
                    r_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                    for rel_el in r_root.iter():
                        rid = rel_el.attrib.get("Id", "")
                        tgt = rel_el.attrib.get("Target", "").lstrip("/")
                        if rid and tgt:
                            full_t = tgt if tgt.startswith("word/") else f"word/{tgt}"
                            if full_t in nset and any(full_t.lower().endswith(ix) for ix in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff")):
                                rels_img[rid] = full_t

                loaded_imgs: dict[str, str] = {}
                if "word/document.xml" in nset:
                    root_w = ET.fromstring(zf.read("word/document.xml"))
                    body_el = next((el for el in root_w if el.tag.endswith("}body") or el.tag == "body"), root_w)
                    for child in body_el:
                        ctg = child.tag.split("}")[-1]
                        if ctg == "p":
                            style_v = ""
                            p_texts: list[str] = []
                            p_imgs: list[str] = []
                            for sub in child.iter():
                                stg = sub.tag.split("}")[-1]
                                if stg == "pStyle":
                                    for ak, av in sub.attrib.items():
                                        if ak.endswith("val"):
                                            style_v = av.lower()
                                elif stg == "t" and sub.text:
                                    p_texts.append(sub.text)
                                elif stg == "blip":
                                    for ak, av in sub.attrib.items():
                                        if ak.endswith("embed") and av in rels_img:
                                            p_imgs.append(rels_img[av])
                            txt_line = re.sub(r"\s+", " ", "".join(p_texts)).strip()
                            if txt_line:
                                esc = _html.escape(txt_line)
                                if "heading1" in style_v or "title" in style_v or (added_blocks == 0 and len(txt_line) < 160):
                                    html_parts.append(f"<h1>{esc}</h1>")
                                elif "heading2" in style_v:
                                    html_parts.append(f"<h2>{esc}</h2>")
                                elif "heading3" in style_v:
                                    html_parts.append(f"<h3>{esc}</h3>")
                                else:
                                    html_parts.append(f"<p>{esc}</p>")
                                added_blocks += 1
                            for mp in p_imgs[:3]:
                                if len(loaded_imgs) < 48 and mp not in loaded_imgs:
                                    try:
                                        raw_im = zf.read(mp)
                                        with Image.open(io.BytesIO(raw_im)) as pim:
                                            rgb_im = _to_white_rgb(pim)
                                            if rgb_im.width > 720:
                                                nh = max(1, round(rgb_im.height * 720 / float(rgb_im.width)))
                                                rgb_im = rgb_im.resize((720, nh))
                                            bio = io.BytesIO()
                                            rgb_im.save(bio, format="JPEG", quality=82)
                                            alias = f"img_{len(loaded_imgs)}.jpg"
                                            arch.add(bio.getvalue(), alias)
                                            loaded_imgs[mp] = alias
                                    except Exception:
                                        pass
                                alias_ready = loaded_imgs.get(mp)
                                if alias_ready:
                                    html_parts.append(f'<div class="fig"><img src="{alias_ready}" width="420"/></div>')
                                    added_blocks += 1
                        elif ctg == "tbl":
                            t_rows: list[str] = []
                            for tr_i, tr in enumerate(child):
                                if not tr.tag.endswith("tr"):
                                    continue
                                cells_h: list[str] = []
                                for tc in tr:
                                    if not tc.tag.endswith("tc"):
                                        continue
                                    ct = re.sub(r"\s+", " ", "".join(t.text or "" for t in tc.iter() if t.tag.endswith("t"))).strip()
                                    tag_c = "th" if tr_i == 0 else "td"
                                    cells_h.append(f"<{tag_c}>{_html.escape(ct[:80])}</{tag_c}>")
                                if cells_h:
                                    t_rows.append("<tr>" + "".join(cells_h[:8]) + "</tr>")
                                if len(t_rows) >= 24:
                                    break
                            if t_rows:
                                html_parts.append("<table>" + "".join(t_rows) + "</table>")
                                added_blocks += 1
                        if added_blocks >= 2000:
                            break
        elif ext_l == ".odt" and abs_path.is_file():
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                if "content.xml" in zf.namelist():
                    r_odt = ET.fromstring(zf.read("content.xml"))
                    for pel in r_odt.iter():
                        ptg = pel.tag.split("}")[-1]
                        if ptg in ("h", "p"):
                            ptxt = re.sub(r"\s+", " ", "".join(pel.itertext())).strip()
                            if ptxt:
                                tag_o = "h2" if ptg == "h" else "p"
                                html_parts.append(f"<{tag_o}>{_html.escape(ptxt)}</{tag_o}>")
                                added_blocks += 1
                                if added_blocks >= 300:
                                    break
        elif ext_l == ".rtf" and abs_path.is_file():
            raw_r = abs_path.read_bytes()[:262_144].decode("latin-1", errors="ignore")
            stripped_r = re.sub(r"\\[a-zA-Z]+\d*\s?|[{}]", " ", raw_r)
            for ln in stripped_r.splitlines():
                ls = re.sub(r"\s+", " ", ln).strip()
                if len(ls) >= 3:
                    html_parts.append(f"<p>{_html.escape(ls)}</p>")
                    added_blocks += 1
                    if added_blocks >= 250:
                        break
        elif ext_l == ".doc" and abs_path.is_file():
            raw_d = abs_path.read_bytes()[:524_288]
            for m16 in re.finditer(rb"(?:[\x20-\x7e\u4e00-\u9fff]\x00){5,120}", raw_d):
                s16 = m16.group(0).decode("utf-16-le", errors="ignore").strip()
                if s16 and not any(k in s16.lower() for k in ("microsoft", "normal.dot", "times new roman", "calibri", "root entry")):
                    html_parts.append(f"<p>{_html.escape(s16)}</p>")
                    added_blocks += 1
                    if added_blocks >= 250:
                        break
    except Exception:
        pass

    if added_blocks == 0:
        html_parts.append(f"<h1>{_html.escape(abs_path.name)}</h1>")
        sz_s = f"{abs_path.stat().st_size:,} B" if abs_path.exists() else "0 B"
        html_parts.append(f"<p>Office 文档（{ext_l.upper().lstrip('.')} · {sz_s}）</p>")

    html_parts.append("</body></html>")
    full_html = "".join(html_parts)

    try:
        story = pymupdf.Story(html=full_html, archive=arch)
        mediabox = pymupdf.paper_rect("a4")
        where = mediabox + (42, 42, -42, -42)
        bio_pdf = io.BytesIO()
        writer = pymupdf.DocumentWriter(bio_pdf)
        more = 1
        page_guard = 0
        while more and page_guard < 300:
            page_guard += 1
            dev = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(dev)
            writer.end_page()
        writer.close()
        pdf_bytes = bio_pdf.getvalue()
        return _atomic_write_bytes(pdf_bytes, dest_pdf)
    except Exception:
        return False


def ensure_office_doc_pdf_proxy(
    abs_path: Path,
    *,
    file_id: str = "",
    content_hash: str | None = None,
    rtag: str = "",
    timeout_sec: float = 60.0,
) -> Path | None:
    """Resolve cached multi-page WYSIWYG PDF proxy (`%LOCALAPPDATA%\\ResearchAtlas\\thumbs\\docpdf_cache\\`).

    Primary: `soffice.exe --headless --convert-to pdf` with isolated per-call temp profile & outdir.
    Fallback: `<30 ms` `PyMuPDF.Story` white A4 layout with embedded `word/media/*` images.
    """
    import shutil
    import subprocess
    import uuid

    if not abs_path.exists() or not abs_path.is_file():
        return None
    ensure_atlas_dirs()
    docpdf_dir = THUMBS_DIR / "docpdf_cache"
    docpdf_dir.mkdir(parents=True, exist_ok=True)

    key = compute_office_doc_proxy_key(abs_path, content_hash=content_hash, file_id=file_id, rtag=rtag)
    dest_pdf = docpdf_dir / f"docpdf_{key}.pdf"
    if dest_pdf.exists() and dest_pdf.stat().st_size > 100:
        return dest_pdf

    ext_l = normalize_ext(abs_path.suffix, abs_path.name)
    lk = _get_inflight_lock(dest_pdf.name)
    with lk:
        if dest_pdf.exists() and dest_pdf.stat().st_size > 100:
            return dest_pdf

        lo_enabled_fn = getattr(_cfg, "is_optional_module_enabled", None)
        lo_enabled = bool(lo_enabled_fn("libreoffice")) if callable(lo_enabled_fn) else False
        soffice_bin = detect_soffice_path() if lo_enabled else None
        if soffice_bin and Path(soffice_bin).is_file() and not abs_path.name.startswith("~$"):
            work_root = docpdf_dir / f"_lo_{os.getpid()}_{uuid.uuid4().hex[:8]}"
            prof_dir = work_root / "prof"
            out_dir = work_root / "out"
            try:
                prof_dir.mkdir(parents=True, exist_ok=True)
                out_dir.mkdir(parents=True, exist_ok=True)
                prof_uri = prof_dir.resolve().as_uri()
                cmd = [
                    str(soffice_bin),
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    "--nodefault",
                    "--nofirststartwizard",
                    f"-env:UserInstallation={prof_uri}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(out_dir),
                    str(abs_path),
                ]
                subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=timeout_sec,
                    shell=False,
                    check=False,
                )
                gen_pdfs = list(out_dir.glob("*.pdf"))
                if gen_pdfs and gen_pdfs[0].stat().st_size > 100:
                    os.replace(str(gen_pdfs[0]), str(dest_pdf))
                    return dest_pdf
            except Exception:
                pass
            finally:
                shutil.rmtree(work_root, ignore_errors=True)

        if _build_office_doc_story_fallback_pdf(abs_path, ext_l, dest_pdf):
            return dest_pdf
    return None


def get_office_doc_page_count(
    abs_path: Path,
    *,
    file_id: str = "",
    content_hash: str | None = None,
    rtag: str = "",
) -> int | None:
    """Return exact page count of cached/converted `.docx/.doc/.rtf/.odt` PDF proxy (<0.3 ms cached)."""
    proxy = ensure_office_doc_pdf_proxy(abs_path, file_id=file_id, content_hash=content_hash, rtag=rtag)
    if proxy is None:
        return None
    return get_pdf_page_count(proxy)


def _render_pdf_page_to_webp(abs_path: Path, target_w: int, page: int, dest_path: Path) -> bool:
    """Render 1-based `page` of a PDF to WebP at width `target_w` in ~10–20 ms via cached PyMuPDF C engine.

    Returns `False` (triggering clean HTTP 404) when `page > doc.page_count` so UI scrollable
    page-peek rails never render duplicate copies of the final page.
    """
    try:
        import pymupdf

        pair = _get_cached_pdf_doc(abs_path)
        if pair is None:
            return False
        doc_lk, doc = pair
        with doc_lk:
            total_pages = int(doc.page_count)
            if total_pages <= 0 or int(page) < 1 or int(page) > total_pages:
                return False
            pg = doc.load_page(int(page) - 1)
            rect = pg.rect
            scale = max(0.25, min(float(target_w) / max(float(rect.width), 1.0), 4.0))
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)

        if _has_pyvips():
            try:
                import pyvips

                vim = pyvips.Image.new_from_memory(
                    pix.samples, pix.width, pix.height, pix.n, "uchar"
                )
                buf = vim.webpsave_buffer(Q=80, effort=1, strip=True)
                if _atomic_write_bytes(buf, dest_path):
                    return True
            except Exception:
                pass
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _save_pil_to_webp(im, dest_path, quality=80)
    except Exception:
        return False


def _render_svg_to_webp(abs_path: Path, target_w: int, dest_path: Path) -> bool:
    """Render `.svg` natively via `PyMuPDF` C vector engine (works on Windows without librsvg) or `libvips`."""
    vips_bytes = _decode_via_pyvips_to_webp(abs_path, ".svg", target_w)
    if vips_bytes and _atomic_write_bytes(vips_bytes, dest_path):
        return True
    try:
        import pymupdf

        with pymupdf.open(str(abs_path)) as doc:
            if doc.page_count <= 0:
                return False
            pg = doc.load_page(0)
            rect = pg.rect
            scale = max(0.35, min(float(target_w) / max(float(rect.width), 1.0), 6.0))
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _save_pil_to_webp(im, dest_path, quality=84)
    except Exception:
        return False


def _extract_compact_table_or_doc_rows(abs_path: Path, ext_l: str) -> tuple[list[str], list[list[str]]]:
    """Read up to 5 compact header/value preview rows from 1-row scalar CSV, mapping CSV, XLSX, or MD (<6 ms)."""
    import zipfile
    import xml.etree.ElementTree as ET

    if not abs_path.exists() or not abs_path.is_file():
        return ([], [])

    if ext_l == ".xlsx":
        try:
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                names_set = set(zf.namelist())
                shared: list[str] = []
                if "xl/sharedStrings.xml" in names_set:
                    root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in root_ss.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            txt = "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                            shared.append(re.sub(r"\s+", " ", txt).strip())

                # Follow workbook sheet tab order when available, falling back to natural sheet1, sheet2... sort
                ordered_sheets: list[str] = []
                sheet_titles: list[str] = []
                if "xl/workbook.xml" in names_set:
                    try:
                        rels_map: dict[str, str] = {}
                        if "xl/_rels/workbook.xml.rels" in names_set:
                            root_rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                            for rel_el in root_rels.iter():
                                rid = rel_el.attrib.get("Id", "")
                                tgt = rel_el.attrib.get("Target", "").lstrip("/")
                                if rid and tgt:
                                    rels_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                        root_wb = ET.fromstring(zf.read("xl/workbook.xml"))
                        for sh_el in root_wb.iter():
                            if sh_el.tag.endswith("}sheet") or sh_el.tag == "sheet":
                                sh_nm = sh_el.attrib.get("name", "").strip()
                                if sh_nm:
                                    sheet_titles.append(sh_nm[:24])
                                for k_attr, v_attr in sh_el.attrib.items():
                                    if k_attr.endswith("}id") or k_attr == "r:id":
                                        cand_p = rels_map.get(v_attr, "")
                                        if cand_p in names_set and cand_p not in ordered_sheets:
                                            ordered_sheets.append(cand_p)
                    except Exception:
                        pass

                for wn in sorted(
                    (n for n in names_set if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                    key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)],
                ):
                    if wn not in ordered_sheets:
                        ordered_sheets.append(wn)

                best_grid: list[list[str]] = []
                for sheet_name in ordered_sheets:
                    try:
                        root_sh = ET.fromstring(zf.read(sheet_name))
                    except Exception:
                        continue
                    grid: list[list[str]] = []
                    for r_el in root_sh.iter():
                        if not (r_el.tag.endswith("}row") or r_el.tag == "row"):
                            continue
                        row_vals: list[str] = []
                        for c_el in r_el:
                            if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                                continue
                            ctype = c_el.attrib.get("t", "")
                            val_txt = ""
                            for child in c_el:
                                if child.tag.endswith("}v") or child.tag == "v":
                                    raw_v = (child.text or "").strip()
                                    if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                                        val_txt = shared[int(raw_v)]
                                    else:
                                        val_txt = raw_v
                                elif child.tag.endswith("}is") or child.tag == "is":
                                    val_txt = "".join(t.text or "" for t in child.iter() if t.text).strip()
                            if val_txt:
                                row_vals.append(val_txt[:32])
                            if len(row_vals) >= 4:
                                break
                        if row_vals:
                            grid.append(row_vals)
                        if len(grid) >= 6:
                            break
                    if len(grid) >= 2:
                        best_grid = grid
                        break
                    if grid and not best_grid:
                        best_grid = grid

                if best_grid:
                    return (best_grid[0][:4], best_grid[1:6])
                if sheet_titles:
                    return (["工作表目录"], [[f"Sheet · {st}"] for st in sheet_titles[:5]])
                return ([], [])
        except Exception:
            return ([], [])

    # Never fall through to raw text decoding on binary containers / Office / image archives (#166)
    if ext_l in (
        ".xlsx", ".xls", ".xlsm", ".xlsb", ".docx", ".doc", ".pptx", ".ppt",
        ".pdf", ".zip", ".7z", ".rar", ".gz", ".psd", ".emf", ".emd", ".h5oina", ".opju", ".mph",
    ):
        return ([], [])

    try:
        with abs_path.open("rb") as f:
            raw = f.read(16_384)
        if (
            raw.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"%PDF", b"8BPS", b"\x89HDF"))
            or b"\x00" in raw[:512]
        ):
            return ([], [])
        try:
            txt = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            txt = raw.decode("gb18030", errors="replace")
    except Exception:
        return ([], [])

    raw_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    if not raw_lines:
        return ([], [])

    if ext_l in (".csv", ".tsv", ".dat"):
        sample = raw_lines[0]
        delim = "," if "," in sample else ("\t" if "\t" in sample else (";" if ";" in sample else None))
        rows_parsed: list[list[str]] = []
        for ln in raw_lines[:7]:
            if ln.startswith(("#", "//")):
                continue
            cells = [c.strip().strip('"').strip("'")[:32] for c in (ln.split(delim) if delim else ln.split())]
            cells = [c for c in cells if c != ""]
            if cells:
                rows_parsed.append(cells[:4])
        if len(rows_parsed) == 2 and len(rows_parsed[0]) >= 2 and len(rows_parsed[0]) == len(rows_parsed[1]):
            # 1-row scalar summary CSV (e.g. `summary_metrics.csv`) -> transpose into crisp Key : Value rows!
            hdr_full = [c.strip().strip('"')[:26] for c in (raw_lines[0].split(delim) if delim else raw_lines[0].split())]
            val_full = [c.strip().strip('"')[:26] for c in (raw_lines[1].split(delim) if delim else raw_lines[1].split())]
            kv_rows = [[h, v] for h, v in list(zip(hdr_full, val_full))[:5] if h or v]
            return (["参数指标", "统计数值"], kv_rows)
        if rows_parsed:
            return (rows_parsed[0][:4], rows_parsed[1:6])

    # Markdown / text / code preview lines
    clean_lns: list[list[str]] = []
    for ln in raw_lines[:8]:
        s = re.sub(r"^[#>*`\-\s]+", "", ln).strip()
        if len(s) >= 2:
            clean_lns.append([s[:58]])
        if len(clean_lns) >= 5:
            break
    return ([], clean_lns)


def _render_tabular_or_doc_card_to_webp(
    abs_path: Path,
    name: str,
    rel_path: str,
    ext_l: str,
    one_line_abstract: str,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Render a crisp 2x-supersampled full-bleed publication-white table / document preview WebP card (<12 ms, zero dark border)."""
    from PIL import ImageDraw

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    sw, sh = w * 2, h * 2
    im = Image.new("RGB", (sw, sh), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)

    pad = 28
    # Subtle top accent stripe on pure white edge-to-edge paper canvas (0px dark outer margin!)
    accent_rgb = (2, 132, 199) if ext_l in (".csv", ".tsv", ".dat", ".xlsx", ".xls", ".ods") else (13, 148, 136)
    draw.rectangle([0, 0, sw, 6], fill=accent_rgb)

    f_title = _get_curve_font(23, bold=True)
    f_badge = _get_curve_font(17, bold=True)
    f_cell = _get_curve_font(18, bold=False)
    f_sub = _get_curve_font(17, bold=False)

    ext_tag = (ext_l.lstrip(".").upper() or "FILE")[:6]
    bw = max(76, len(ext_tag) * 16 + 26)
    draw.rounded_rectangle([pad, 20, pad + bw, 50], radius=8, fill=accent_rgb)
    draw.text((pad + 13, 24), ext_tag, fill=(255, 255, 255), font=f_badge)

    stem_title = Path(name or abs_path.name).stem[:32]
    draw.text((pad + bw + 16, 22), stem_title, fill=(15, 23, 42), font=f_title)
    draw.line([(pad, 62), (sw - pad, 62)], fill=(226, 232, 240), width=2)

    headers, rows = _extract_compact_table_or_doc_rows(abs_path, ext_l)
    y_cur = 72
    inner_w = sw - pad * 2

    if headers:
        ncols = max(1, min(len(headers), 4))
        col_w = inner_w // ncols
        draw.rounded_rectangle([pad, y_cur, sw - pad, y_cur + 34], radius=6, fill=(241, 245, 249))
        for ci, h_txt in enumerate(headers[:ncols]):
            draw.text((pad + ci * col_w + 10, y_cur + 6), str(h_txt)[:18], fill=(3, 105, 161), font=f_sub)
        y_cur += 40
        for ri, r_cells in enumerate(rows[:4]):
            if y_cur + 30 > sh - 16:
                break
            if ri % 2 == 1:
                draw.rectangle([pad, y_cur, sw - pad, y_cur + 30], fill=(248, 250, 252))
            for ci, c_txt in enumerate(r_cells[:ncols]):
                draw.text((pad + ci * col_w + 10, y_cur + 4), str(c_txt)[:20], fill=(15, 23, 42), font=f_cell)
            y_cur += 32
    elif rows:
        for r_cells in rows[:5]:
            if y_cur + 30 > sh - 16:
                break
            draw.text((pad + 6, y_cur + 4), str(r_cells[0])[:50], fill=(30, 41, 59), font=f_cell)
            y_cur += 34
    else:
        sub_txt = (one_line_abstract or rel_path or name)[:88]
        draw.text((pad + 6, y_cur + 18), sub_txt[:44], fill=(15, 23, 42), font=f_cell)
        if len(sub_txt) > 44:
            draw.text((pad + 6, y_cur + 52), sub_txt[44:88], fill=(71, 85, 105), font=f_sub)

    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
    out_im = im.resize((w, h), resample)
    return _save_pil_to_webp(out_im, dest_path, quality=84)


_CURVE_FONT_CACHE: dict[tuple[bool, int], Any] = {}


def _get_curve_font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    key = (bold, int(size))
    if key in _CURVE_FONT_CACHE:
        return _CURVE_FONT_CACHE[key]
    cands = (
        ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/segoeuib.ttf")
        if bold
        else ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/segoeui.ttf")
    )
    for fp in cands:
        if Path(fp).exists():
            try:
                fnt = ImageFont.truetype(fp, size=size)
                _CURVE_FONT_CACHE[key] = fnt
                return fnt
            except Exception:
                continue
    fnt = ImageFont.load_default()
    _CURVE_FONT_CACHE[key] = fnt
    return fnt


def find_paired_plot_file_row(
    conn: sqlite3.Connection,
    *,
    file_id: str,
    project_id: str | None,
    name: str,
    rel_path: str,
    parent_dir: str,
) -> sqlite3.Row | None:
    """Locate an existing sibling/child curve plot (`.png`, `.svg`, `.tif`, `.pdf`) via unified `artifact_families` (<2 ms)."""
    return find_paired_plot_candidate(
        conn,
        file_id=file_id,
        project_id=project_id,
        name=name,
        rel_path=rel_path,
        parent_dir=parent_dir,
        privacy_check_fn=is_privacy_excluded,
        check_disk_exists=True,
    )


def _parse_numeric_curve_from_file(
    abs_path: Path,
) -> tuple[list[float], list[float], list[float] | None, str, str, str | None] | None:
    """Fast bounded parser (<8 ms) extracting `(xs, ys1, ys2, x_label, y1_label, y2_label)` from genuine 1D CSV/TSV/DAT curves."""
    # Never draw a connected polyline for catalog/summary/barrier/cluster tables unless explicitly a 1D curve/timeseries
    stem_l = abs_path.stem.lower()
    _non_curve_tokens = (
        "clusters",
        "cluster_audit",
        "barriers",
        "summary",
        "table",
        "audit",
        "matrix",
        "catalog",
        "database",
        "metadata",
        "manifest",
        "benchmark",
        "stats",
        "registry",
        "weights",
        "evidence",
    )
    _explicit_curve_tokens = (
        "curve",
        "timeseries",
        "time_series",
        "profile",
        "spectrum",
        "cooling",
        "thermo",
        "diffraction",
        "xrd",
        "gixrd",
        "line_data",
        "linedata",
    )
    if any(k in stem_l for k in _non_curve_tokens) and not any(k in stem_l for k in _explicit_curve_tokens):
        return None
    try:
        st_size = abs_path.stat().st_size
        if st_size <= 0:
            return None
        # Read head + evenly strided blocks across large multi-megabyte IR thermography CSVs!
        lines: list[str] = []
        with abs_path.open("rb") as f:
            if st_size <= 131_072:
                raw = f.read(131_072)
                text = raw.decode("utf-8-sig", errors="replace")
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            else:
                head_raw = f.read(16_384).decode("utf-8-sig", errors="replace")
                head_lines = [ln.strip() for ln in head_raw.splitlines()[:-1] if ln.strip()]
                lines.extend(head_lines[:40])
                n_chunks = 24
                stride = max(16_384, (st_size - 16_384) // n_chunks)
                for ci in range(1, n_chunks + 1):
                    off = min(st_size - 2048, 16_384 + ci * stride)
                    if off <= 16_384:
                        continue
                    f.seek(off)
                    blk = f.read(4096).decode("utf-8", errors="ignore")
                    blk_lines = blk.splitlines()
                    for bl in blk_lines[1:-1][:18]:
                        if bl.strip():
                            lines.append(bl.strip())
    except Exception:
        return None

    # Strip comment lines starting with `#` or `%` (keep last comment as potential header)
    data_start = 0
    comment_hdr = ""
    while data_start < len(lines) and lines[data_start].startswith(("#", "%", "//")):
        comment_hdr = lines[data_start].lstrip("#%/ \t")
        data_start += 1
    lines = lines[data_start:]
    if len(lines) < 3:
        return None

    sample_ln = lines[min(2, len(lines) - 1)]
    delim = "," if "," in sample_ln else ("\t" if "\t" in sample_ln else (";" if ";" in sample_ln else None))

    def _split(ln: str) -> list[str]:
        parts = ln.split(delim) if delim else ln.split()
        return [p.strip().strip('"').strip("'").lstrip("\ufeff") for p in parts]

    def _to_float(s: str) -> float | None:
        if not s or ":" in s:
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except Exception:
            return None

    first_cells = _split(lines[0])
    first_floats = [_to_float(c) for c in first_cells]
    has_header = sum(1 for v in first_floats if v is not None) < max(1, len(first_cells) // 2)
    if has_header:
        headers = [c[:28] or f"col{i+1}" for i, c in enumerate(first_cells)]
        row_lines = lines[1:]
    else:
        hdr_cells = _split(comment_hdr) if comment_hdr else []
        headers = (
            [c[:28] for c in hdr_cells]
            if len(hdr_cells) == len(first_cells)
            else [f"Col {i+1}" for i in range(len(first_cells))]
        )
        row_lines = lines

    ncols = len(headers)
    if ncols < 1:
        return None

    parsed_rows: list[list[float | None]] = []
    for ln in row_lines[:1800]:
        cells = _split(ln)
        if len(cells) < ncols:
            continue
        vals = [_to_float(cells[i]) for i in range(min(ncols, 16))]
        if sum(1 for v in vals if v is not None) >= 1:
            parsed_rows.append(vals)

    if len(parsed_rows) < 3:
        return None

    eff_cols = len(parsed_rows[0])
    valid_cols: list[int] = []
    for ci in range(eff_cols):
        col_vals = [r[ci] for r in parsed_rows if r[ci] is not None]
        if len(col_vals) >= max(3, int(len(parsed_rows) * 0.7)):
            valid_cols.append(ci)

    if not valid_cols:
        return None

    if len(valid_cols) == 1:
        y_col = valid_cols[0]
        ys = [float(r[y_col]) for r in parsed_rows if r[y_col] is not None]
        xs = [float(i) for i in range(len(ys))]
        return xs, ys, None, "Index", headers[y_col], None

    # Smart X-column selection: prefer time/distance/2theta/keV/pixel over 0..N `frame` index!
    x_col = valid_cols[0]
    for ci in valid_cols[:4]:
        hl = headers[ci].lower()
        if any(k in hl for k in ("reltime", "time", "distance", "pos", "um", "μm", "nm", "pixel", "2theta", "theta", "kev", "energy", "x")):
            if "abstime" not in hl:
                x_col = ci
                break

    # Reject discrete catalog / ID X-axes (e.g. `cluster_id`, `path_id`, `seed`, `rank`, `n_cu`):
    # a table indexed by discrete object/path IDs is a catalog table, NOT a continuous 1D curve!
    x_hdr_l = headers[x_col].strip().lower()
    _non_curve_x_headers = (
        "cluster_id",
        "path_id",
        "barrier_id",
        "case_id",
        "run_id",
        "sample_id",
        "file_id",
        "seed",
        "rank",
        "n_cu",
        "n_vac",
        "n_atoms",
        "site",
        "row",
    )
    if x_hdr_l in _non_curve_x_headers or x_hdr_l.endswith("_id"):
        return None

    # Smart Y-column selection: prefer temperature/max/wt%/at%/intensity/cps/concentration
    rem_cols = [ci for ci in valid_cols if ci != x_col]
    # Drop `frame` / `index` from Y candidates if another physical column exists
    phys_y = [
        ci for ci in rem_cols
        if headers[ci].lower() not in ("frame", "index", "id", "step", "peak_order", "used_for_mean")
    ] or rem_cols

    def _y_priority(ci: int) -> tuple[int, float]:
        hl = headers[ci].lower()
        vals = [float(r[ci]) for r in parsed_rows if r[ci] is not None]
        span = (max(vals) - min(vals)) if vals else 0.0
        prio = 0
        if any(k in hl for k in ("[c]", "temp", "max", "wt%", "at%", "conc", "profile", "measured", "intensity", "cps", "counts")):
            prio = 2
        elif span > 0:
            prio = 1
        return (prio, span)

    phys_y_sorted = sorted(phys_y, key=_y_priority, reverse=True)
    y1_col = phys_y_sorted[0]
    y2_col: int | None = None
    if len(phys_y_sorted) >= 2:
        # Include 2nd curve if comparable scale (e.g. Cu & Ni diffusion profile or measured vs fitted)
        v1 = [float(r[y1_col]) for r in parsed_rows if r[y1_col] is not None]
        v2 = [float(r[phys_y_sorted[1]]) for r in parsed_rows if r[phys_y_sorted[1]] is not None]
        s1 = (max(v1) - min(v1)) if v1 else 0.0
        s2 = (max(v2) - min(v2)) if v2 else 0.0
        if s1 > 0 and 0.15 <= (s2 / s1) <= 6.0:
            y2_col = phys_y_sorted[1]

    xs_out: list[float] = []
    y1_out: list[float] = []
    y2_out: list[float] = []
    for r in parsed_rows:
        xv = r[x_col]
        yv1 = r[y1_col]
        if xv is None or yv1 is None:
            continue
        if y2_col is not None and r[y2_col] is None:
            continue
        xs_out.append(float(xv))
        y1_out.append(float(yv1))
        if y2_col is not None:
            y2_out.append(float(r[y2_col]))  # type: ignore[arg-type]

    if len(xs_out) < 3:
        return None

    # Strict monotonicity & non-sawtooth gate:
    # A real 1D curve y(x) must progress largely monotonically along x (<= 10% direction reversals)
    # and must not have repeated multi-run reset jumps back across >25% of the x-range.
    if len(set(xs_out)) < 3:
        return None
    x_span_chk = max(xs_out) - min(xs_out)
    if x_span_chk <= 1e-12:
        return None
    pos_steps = 0
    neg_steps = 0
    big_back_jumps = 0
    for xi in range(1, len(xs_out)):
        dx = xs_out[xi] - xs_out[xi - 1]
        if dx > 1e-12:
            pos_steps += 1
        elif dx < -1e-12:
            neg_steps += 1
            if -dx > 0.25 * x_span_chk:
                big_back_jumps += 1
    nz_steps = pos_steps + neg_steps
    if nz_steps < 2:
        return None
    if big_back_jumps >= 2:
        return None
    if nz_steps >= 4 and min(pos_steps, neg_steps) > max(2, int(nz_steps * 0.10)):
        return None

    # Clean ugly FLIR header like `014.seq:矩形 1 [C]:max` -> `T_max (°C)`
    def _clean_axis_lbl(h: str) -> str:
        hl = h.lower()
        if "[c]" in hl or "temp" in hl:
            return "T (°C)"
        if "reltime" in hl or "time_s" in hl:
            return "t (s)"
        return re.sub(r"^\d+\.seq:", "", h).strip()[:22]

    return (
        xs_out,
        y1_out,
        y2_out if y2_col is not None else None,
        _clean_axis_lbl(headers[x_col]),
        _clean_axis_lbl(headers[y1_col]),
        _clean_axis_lbl(headers[y2_col]) if y2_col is not None else None,
    )


def _render_custom_spec_card_to_webp(
    *,
    badge_text: str,
    badge_rgb: tuple[int, int, int],
    title_text: str,
    subtitle_text: str = "",
    headers: list[str] | None = None,
    rows: list[list[str]] | None = None,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Render a crisp resolution-independent 2x-supersampled publication-white scientific specification / HTML / sheet WebP card."""
    from PIL import ImageDraw

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    # Always draw in a fixed, bold, legible 1040x650 logical space (2x of 520x325) so typography
    # scales proportionally and stays crisp at EVERY target_w (360px, 480px, 960px)!
    sw, sh = 1040, 650
    im = Image.new("RGB", (sw, sh), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)

    pad = 40
    draw.rectangle([0, 0, sw, 10], fill=badge_rgb)

    f_title = _get_curve_font(34, bold=True)
    f_badge = _get_curve_font(22, bold=True)
    f_cell = _get_curve_font(24, bold=False)
    f_sub = _get_curve_font(23, bold=False)

    b_tag = (badge_text or "FILE")[:10]
    bw = max(118, len(b_tag) * 20 + 36)
    draw.rounded_rectangle([pad, 30, pad + bw, 76], radius=12, fill=badge_rgb)
    draw.text((pad + 18, 38), b_tag, fill=(255, 255, 255), font=f_badge)

    draw.text((pad + bw + 20, 32), (title_text or "")[:24], fill=(15, 23, 42), font=f_title)
    y_cur = 96
    if subtitle_text:
        draw.text((pad + 2, y_cur), subtitle_text[:44], fill=(3, 105, 161), font=f_sub)
        y_cur += 44
    else:
        y_cur += 12
    draw.line([(pad, y_cur - 6), (sw - pad, y_cur - 6)], fill=(226, 232, 240), width=3)
    y_cur += 12

    inner_w = sw - pad * 2
    hdrs = headers or []
    r_list = rows or []

    if hdrs:
        ncols = max(1, min(len(hdrs), 4))
        col_w = inner_w // ncols
        draw.rounded_rectangle([pad, y_cur, sw - pad, y_cur + 50], radius=10, fill=(241, 245, 249))
        for ci, h_txt in enumerate(hdrs[:ncols]):
            draw.text((pad + ci * col_w + 14, y_cur + 11), str(h_txt)[:15], fill=(3, 105, 161), font=f_sub)
        y_cur += 62
        for ri, r_cells in enumerate(r_list[:6]):
            if y_cur + 52 > sh - 20:
                break
            if ri % 2 == 1:
                draw.rounded_rectangle([pad, y_cur, sw - pad, y_cur + 48], radius=6, fill=(248, 250, 252))
            for ci, c_txt in enumerate(r_cells[:ncols]):
                draw.text((pad + ci * col_w + 14, y_cur + 10), str(c_txt)[:17], fill=(15, 23, 42), font=f_cell)
            y_cur += 54
    elif r_list:
        for ri, r_cells in enumerate(r_list[:6]):
            if y_cur + 56 > sh - 22:
                break
            if len(r_cells) >= 2:
                if ri % 2 == 1:
                    draw.rounded_rectangle([pad, y_cur, sw - pad, y_cur + 54], radius=8, fill=(248, 250, 252))
                draw.text((pad + 12, y_cur + 12), str(r_cells[0])[:12], fill=(71, 85, 105), font=f_sub)
                draw.text((pad + int(inner_w * 0.28), y_cur + 12), str(r_cells[1])[:30], fill=(15, 23, 42), font=f_cell)
            elif r_cells:
                draw.text((pad + 10, y_cur + 12), str(r_cells[0])[:42], fill=(30, 41, 59), font=f_cell)
            y_cur += 62

    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
    out_im = im.resize((w, h), resample)
    return _save_pil_to_webp(out_im, dest_path, quality=85)


def _render_xy_series_to_webp(
    xs: list[float],
    ys1: list[float],
    ys2: list[float] | None,
    x_lbl: str,
    y1_lbl: str,
    y2_lbl: str | None,
    head_txt: str,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Shared 2x-supersampled full-bleed publication-white scientific $(x, y)$ curve plotter (zero dark outer border)."""
    from PIL import ImageDraw

    if len(xs) < 3 or len(ys1) < 3:
        return False

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    sw, sh = w * 2, h * 2
    im = Image.new("RGB", (sw, sh), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)

    pad_l, pad_r, pad_t, pad_b = 86, 26, 70, 56
    pw = max(40, sw - pad_l - pad_r)
    ph = max(40, sh - pad_t - pad_b)

    draw.rounded_rectangle([pad_l, pad_t, pad_l + pw, pad_t + ph], radius=6, fill=(250, 252, 255), outline=(203, 213, 225), width=2)
    for gi in range(1, 4):
        gy = pad_t + int(ph * gi / 4)
        draw.line([(pad_l + 2, gy), (pad_l + pw - 2, gy)], fill=(226, 232, 240), width=2)
    for gi in range(1, 5):
        gx = pad_l + int(pw * gi / 5)
        draw.line([(gx, pad_t + 2), (gx, pad_t + ph - 2)], fill=(226, 232, 240), width=2)

    x_min, x_max = min(xs), max(xs)
    if x_max <= x_min:
        x_max = x_min + 1.0
    all_y = ys1 + (ys2 or [])
    y_min, y_max = min(all_y), max(all_y)
    y_span = y_max - y_min
    if y_span <= 1e-12:
        y_min -= 0.5
        y_max += 0.5
        y_span = 1.0
    else:
        y_min -= y_span * 0.06
        y_max += y_span * 0.10
        y_span = y_max - y_min

    def _to_pts(x_arr: list[float], y_arr: list[float]) -> list[tuple[int, int]]:
        n = len(x_arr)
        max_buckets = 180
        if n <= max_buckets * 2:
            idxs = list(range(n))
        else:
            idxs = []
            bsize = n / float(max_buckets)
            for bi in range(max_buckets):
                s_i = int(bi * bsize)
                e_i = min(n, int((bi + 1) * bsize))
                if e_i <= s_i:
                    continue
                seg = range(s_i, e_i)
                i_min = min(seg, key=lambda k: y_arr[k])
                i_max = max(seg, key=lambda k: y_arr[k])
                idxs.extend(sorted({s_i, i_min, i_max, e_i - 1}))
        pts: list[tuple[int, int]] = []
        for idx in idxs:
            px = pad_l + 6 + int((x_arr[idx] - x_min) / (x_max - x_min) * (pw - 12))
            py = pad_t + ph - 6 - int((y_arr[idx] - y_min) / y_span * (ph - 12))
            pts.append((px, py))
        return pts

    if ys2 and len(ys2) == len(xs):
        pts2 = _to_pts(xs, ys2)
        if len(pts2) >= 2:
            draw.line(pts2, fill=(217, 119, 6), width=4, joint="curve")

    pts1 = _to_pts(xs, ys1)
    if len(pts1) >= 2:
        draw.line(pts1, fill=(2, 132, 199), width=5, joint="curve")

    peak_idx = max(range(len(ys1)), key=lambda i: ys1[i])
    pk_x = pad_l + 6 + int((xs[peak_idx] - x_min) / (x_max - x_min) * (pw - 12))
    pk_y = pad_t + ph - 6 - int((ys1[peak_idx] - y_min) / y_span * (ph - 12))
    draw.ellipse([pk_x - 8, pk_y - 8, pk_x + 8, pk_y + 8], fill=(13, 148, 136), outline=(255, 255, 255), width=3)

    f_title = _get_curve_font(22, bold=True)
    f_sub = _get_curve_font(17, bold=False)
    f_axis = _get_curve_font(17, bold=False)

    draw.text((pad_l, 12), (head_txt or "")[:36], fill=(15, 23, 42), font=f_title)
    peak_val = max(ys1)
    min_val = min(ys1)
    stat_pill = f"Peak {peak_val:.4g}  |  Range [{min_val:.4g} .. {peak_val:.4g}]"
    draw.text((pad_l, 41), stat_pill[:48], fill=(2, 132, 199), font=f_sub)

    draw.text((10, pad_t + 2), f"{max(all_y):.4g}", fill=(71, 85, 105), font=f_axis)
    draw.text((10, pad_t + ph - 24), f"{min(all_y):.4g}", fill=(71, 85, 105), font=f_axis)
    y_legend = f"{y1_lbl}" + (f" / {y2_lbl}" if y2_lbl else "")
    draw.text((10, pad_t + ph // 2 - 12), y_legend[:10], fill=(15, 23, 42), font=f_axis)
    draw.text((pad_l, pad_t + ph + 12), f"{x_min:.4g}", fill=(71, 85, 105), font=f_axis)
    draw.text((pad_l + pw // 2 - 36, pad_t + ph + 12), x_lbl[:18], fill=(15, 23, 42), font=f_axis)
    draw.text((pad_l + pw - 86, pad_t + ph + 12), f"{x_max:.4g}", fill=(71, 85, 105), font=f_axis)

    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
    out_im = im.resize((w, h), resample)
    return _save_pil_to_webp(out_im, dest_path, quality=84)


def extract_spreadsheet_sheets_preview(abs_path: Path, ext_l: str) -> list[dict[str, Any]]:
    """Extract all worksheets (`[{name, headers, rows}]`) in workbook order for `.xlsx`, `.ods`, and `.xls` (<8 ms)."""
    import struct as _struct
    import xml.etree.ElementTree as ET
    import zipfile

    if not abs_path.exists() or not abs_path.is_file():
        return []

    sheets_out: list[dict[str, Any]] = []

    if ext_l in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                names_set = set(zf.namelist())
                shared: list[str] = []
                if "xl/sharedStrings.xml" in names_set:
                    root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in root_ss.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            txt = "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                            shared.append(re.sub(r"\s+", " ", txt).strip())

                ordered_entries: list[tuple[str, str]] = []
                if "xl/workbook.xml" in names_set:
                    try:
                        rels_map: dict[str, str] = {}
                        if "xl/_rels/workbook.xml.rels" in names_set:
                            root_rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                            for rel_el in root_rels.iter():
                                rid = rel_el.attrib.get("Id", "")
                                tgt = rel_el.attrib.get("Target", "").lstrip("/")
                                if rid and tgt:
                                    rels_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                        root_wb = ET.fromstring(zf.read("xl/workbook.xml"))
                        for sh_el in root_wb.iter():
                            if sh_el.tag.endswith("}sheet") or sh_el.tag == "sheet":
                                sh_nm = sh_el.attrib.get("name", "").strip() or f"Sheet{len(ordered_entries)+1}"
                                cand_p = ""
                                for k_attr, v_attr in sh_el.attrib.items():
                                    if k_attr.endswith("}id") or k_attr == "r:id":
                                        cand_p = rels_map.get(v_attr, "")
                                if cand_p in names_set:
                                    ordered_entries.append((sh_nm, cand_p))
                    except Exception:
                        pass

                if not ordered_entries:
                    for idx_w, wn in enumerate(
                        sorted(
                            (n for n in names_set if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                            key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)],
                        ),
                        start=1,
                    ):
                        ordered_entries.append((f"Sheet{idx_w}", wn))

                for sh_title, sh_xml_path in ordered_entries:
                    grid: list[list[str]] = []
                    try:
                        root_sh = ET.fromstring(zf.read(sh_xml_path))
                        for r_el in root_sh.iter():
                            if not (r_el.tag.endswith("}row") or r_el.tag == "row"):
                                continue
                            row_vals: list[str] = []
                            for c_el in r_el:
                                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                                    continue
                                ctype = c_el.attrib.get("t", "")
                                val_txt = ""
                                for child in c_el:
                                    if child.tag.endswith("}v") or child.tag == "v":
                                        raw_v = (child.text or "").strip()
                                        if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                                            val_txt = shared[int(raw_v)]
                                        else:
                                            val_txt = raw_v
                                    elif child.tag.endswith("}is") or child.tag == "is":
                                        val_txt = "".join(t.text or "" for t in child.iter() if t.text).strip()
                                if val_txt:
                                    row_vals.append(val_txt[:30])
                                if len(row_vals) >= 6:
                                    break
                            if row_vals:
                                grid.append(row_vals)
                            if len(grid) >= 10:
                                break
                    except Exception:
                        grid = []
                    sheets_out.append(
                        {
                            "name": sh_title[:28],
                            "headers": grid[0][:6] if grid else [],
                            "rows": grid[1:10] if len(grid) >= 2 else [],
                        }
                    )
        except Exception:
            return []
        return sheets_out

    if ext_l == ".ods":
        try:
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                if "content.xml" not in zf.namelist():
                    return []
                root_ods = ET.fromstring(zf.read("content.xml"))
                for tbl in root_ods.iter():
                    if not (tbl.tag.endswith("}table") or tbl.tag == "table"):
                        continue
                    t_name = next((v for k, v in tbl.attrib.items() if k.endswith("}name") or k == "name"), f"Sheet{len(sheets_out)+1}")
                    grid_o: list[list[str]] = []
                    for tr in tbl:
                        if not (tr.tag.endswith("}table-row") or tr.tag == "table-row"):
                            continue
                        r_vals: list[str] = []
                        for tc in tr:
                            if not (tc.tag.endswith("}table-cell") or tc.tag == "table-cell"):
                                continue
                            cell_txt = " ".join((p.text or "").strip() for p in tc.iter() if p.text and p.text.strip()).strip()
                            if cell_txt:
                                r_vals.append(cell_txt[:30])
                            if len(r_vals) >= 6:
                                break
                        if r_vals:
                            grid_o.append(r_vals)
                        if len(grid_o) >= 10:
                            break
                    sheets_out.append(
                        {
                            "name": str(t_name)[:28],
                            "headers": grid_o[0][:6] if grid_o else [],
                            "rows": grid_o[1:10] if len(grid_o) >= 2 else [],
                        }
                    )
        except Exception:
            return []
        return sheets_out

    if ext_l == ".xls":
        # Fast pure-stdlib BIFF8 `BoundSheet8` (opcode 0x0085) + printable cell string scanner (<5 ms on 11 MB .xls!)
        try:
            with abs_path.open("rb") as f:
                buf = f.read(min(abs_path.stat().st_size, 2 * 1024 * 1024))
            biff_sheets: list[str] = []
            i = 0
            n_b = len(buf)
            while i + 12 < n_b and len(biff_sheets) < 16:
                pos_op = buf.find(b"\x85\x00", i)
                if pos_op == -1 or pos_op + 12 >= n_b:
                    break
                rec_len = _struct.unpack_from("<H", buf, pos_op + 2)[0]
                if 8 <= rec_len <= 264 and pos_op + 4 + rec_len <= n_b:
                    vis_grbit = buf[pos_op + 8]
                    sh_type = buf[pos_op + 9]
                    cch = buf[pos_op + 10]
                    uni_fl = buf[pos_op + 11]
                    if vis_grbit in (0, 1, 2) and sh_type in (0, 2) and 1 <= cch <= 64:
                        if (uni_fl & 1) and pos_op + 12 + cch * 2 <= pos_op + 4 + rec_len:
                            raw_nm = buf[pos_op + 12 : pos_op + 12 + cch * 2].decode("utf-16-le", errors="ignore").strip()
                        elif (uni_fl == 0) and pos_op + 12 + cch <= pos_op + 4 + rec_len:
                            raw_nm = buf[pos_op + 12 : pos_op + 12 + cch].decode("latin-1", errors="ignore").strip()
                        else:
                            raw_nm = ""
                        if raw_nm and all(ord(ch) >= 32 for ch in raw_nm) and raw_nm not in biff_sheets:
                            biff_sheets.append(raw_nm[:28])
                i = pos_op + 2

            # Extract sample readable SST / label strings for preview rows
            sample_strs: list[str] = []
            for m_asc in re.finditer(rb"[\x20-\x7e]{4,36}", buf[:262_144]):
                s_a = m_asc.group(0).decode("ascii", errors="ignore").strip()
                if s_a and not any(k in s_a.lower() for k in ("microsoft", "excel", "root entry", "workbook", "arial", "calibri", "宋体")):
                    if s_a not in sample_strs and s_a not in biff_sheets:
                        sample_strs.append(s_a[:28])
                        if len(sample_strs) >= 24:
                            break
            if not biff_sheets:
                biff_sheets = ["Sheet1"]
            for s_idx, sh_nm in enumerate(biff_sheets):
                chunk = sample_strs[s_idx * 3 : s_idx * 3 + 8] or sample_strs[:8]
                rows_xls = [chunk[k : k + 2] for k in range(0, min(len(chunk), 8), 2)]
                sheets_out.append(
                    {
                        "name": sh_nm,
                        "headers": ["字段 / 样品标签", "表内记录摘要"] if rows_xls else ["工作表名称"],
                        "rows": rows_xls[:4] if rows_xls else [[sh_nm]],
                    }
                )
        except Exception:
            return []
        return sheets_out

    return []


def extract_mph_summary_and_image(abs_path: Path) -> tuple[bytes | None, dict[str, Any]]:
    """Read COMSOL `.mph` ZIP container (<4 ms): extract `modelimage_large.png` or `modelinfo.xml` solver metadata."""
    import xml.etree.ElementTree as ET
    import zipfile

    meta: dict[str, Any] = {"version": "COMSOL Multiphysics", "mesh_bins": 0}
    img_bytes: bytes | None = None
    try:
        with zipfile.ZipFile(str(abs_path), "r") as zf:
            nlist = zf.namelist()
            nset = set(nlist)
            meta["mesh_bins"] = sum(1 for n in nlist if n.endswith(".mphbin"))
            for img_cand in ("modelimage_large.png", "modelimage.png"):
                if img_cand in nset:
                    img_bytes = zf.read(img_cand)
                    break
            if img_bytes is None:
                alt_png = next((n for n in nlist if n.lower().endswith(".png") and "image" in n.lower()), None)
                if alt_png:
                    img_bytes = zf.read(alt_png)
            if "fileversion" in nset:
                fv = zf.read("fileversion")[:128].decode("utf-8", errors="ignore").strip()
                if fv:
                    meta["version"] = fv.splitlines()[0].strip()[:36]
            if "modelinfo.xml" in nset:
                root = ET.fromstring(zf.read("modelinfo.xml"))
                for k in ("comsolVersion", "title", "description", "nodeType", "lastComputationTime", "lastComputationDate"):
                    v = root.attrib.get(k, "").strip()
                    if v:
                        meta[k] = v[:48]
                for el in root.iter():
                    for k in ("comsolVersion", "title", "nodeType", "lastComputationTime"):
                        if k not in meta and el.attrib.get(k):
                            meta[k] = el.attrib[k].strip()[:48]
    except Exception:
        pass
    return img_bytes, meta


def extract_origin_previews_and_meta(abs_path: Path) -> tuple[list[bytes], list[str]]:
    """Scan first 1 MiB of Origin `.opju` / `.oggu` / `.opj` for embedded `PrvwOPJU` PNG streams (<2 ms)."""
    pngs: list[bytes] = []
    books: list[str] = []
    try:
        with abs_path.open("rb") as f:
            buf = f.read(1_048_576)
        pos = 0
        sig_png = b"\x89PNG\r\n\x1a\n"
        sig_end = b"IEND\xaeB`\x82"
        while len(pngs) < 64:
            p0 = buf.find(sig_png, pos)
            if p0 == -1:
                break
            p1 = buf.find(sig_end, p0 + 8)
            if p1 == -1:
                break
            raw_png = buf[p0 : p1 + 8]
            if 120 <= len(raw_png) <= 600_000:
                pngs.append(raw_png)
            pos = p1 + 8
        for m in re.finditer(rb"(?:Book\d+|Sheet\d+|Graph\d+|[A-Za-z0-9_]{3,24}\.OTP)", buf[:262_144]):
            tok = m.group(0).decode("ascii", errors="ignore")
            if tok not in books:
                books.append(tok)
                if len(books) >= 8:
                    break
    except Exception:
        pass
    return pngs, books


def extract_oipx_summary_and_image(abs_path: Path) -> tuple[Image.Image | None, dict[str, Any]]:
    """Open Oxford AZtec `.oipx` SQLite 3 project read-only (<4 ms), extracting preview bitmap & EDS counts."""
    import numpy as np

    info: dict[str, Any] = {"tables": [], "samples": [], "elements": [], "electron_images": 0, "edx_spectra": 0}
    preview_im: Image.Image | None = None
    try:
        with abs_path.open("rb") as f:
            if not f.read(16).startswith(b"SQLite format 3"):
                return None, info
        c = sqlite3.connect(f"file:{abs_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        try:
            tbls = [str(r[0]) for r in c.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()]
            info["tables"] = tbls
            tset = set(tbls)
            for t_cnt, k_dst in (("ElectronImages", "electron_images"), ("EDXSpectra", "edx_spectra"), ("XrayMapImages", "xray_maps")):
                if t_cnt in tset:
                    try:
                        info[k_dst] = int(c.execute(f'SELECT COUNT(*) FROM "{t_cnt}";').fetchone()[0])
                    except Exception:
                        pass
            if "Samples" in tset:
                try:
                    cols = [str(r[1]) for r in c.execute('PRAGMA table_info("Samples");').fetchall()]
                    nm_col = next((x for x in cols if "name" in x.lower() or "title" in x.lower() or "label" in x.lower()), None)
                    if nm_col:
                        info["samples"] = [str(r[0])[:32] for r in c.execute(f'SELECT "{nm_col}" FROM "Samples" LIMIT 4;').fetchall() if r[0]]
                except Exception:
                    pass
            if "IdentifiedElements" in tset:
                try:
                    cols = [str(r[1]) for r in c.execute('PRAGMA table_info("IdentifiedElements");').fetchall()]
                    el_col = next((x for x in cols if any(k in x.lower() for k in ("symbol", "element", "atomic", "name"))), cols[-1] if cols else None)
                    if el_col:
                        els = [str(r[0]).strip() for r in c.execute(f'SELECT DISTINCT "{el_col}" FROM "IdentifiedElements" LIMIT 12;').fetchall() if r[0] is not None]
                        info["elements"] = els[:10]
                except Exception:
                    pass
            for b_tbl in ("Display256LinearARGBData", "DisplayARGBData"):
                if b_tbl in tset and preview_im is None:
                    try:
                        cols = [str(r[1]) for r in c.execute(f'PRAGMA table_info("{b_tbl}");').fetchall()]
                        for col_n in reversed(cols):
                            row_b = c.execute(f'SELECT "{col_n}" FROM "{b_tbl}" WHERE "{col_n}" IS NOT NULL LIMIT 1;').fetchone()
                            if row_b and isinstance(row_b[0], (bytes, memoryview)):
                                raw_b = bytes(row_b[0])
                                if raw_b.startswith((b"\x89PNG", b"\xff\xd8\xff", b"BM")):
                                    preview_im = Image.open(io.BytesIO(raw_b)).convert("RGB")
                                    break
                                if len(raw_b) >= 4096 and len(raw_b) % (256 * 4) == 0:
                                    h_px = len(raw_b) // (256 * 4)
                                    if 32 <= h_px <= 1024:
                                        arr = np.frombuffer(raw_b, dtype=np.uint8).reshape((h_px, 256, 4))
                                        # BGRA / ARGB -> pick non-constant RGB channels cleanly
                                        rgb = arr[:, :, 1:4] if int(arr[:, :, 0].min()) >= 250 else arr[:, :, 2::-1]
                                        preview_im = Image.fromarray(rgb, mode="RGB")
                                        break
                    except Exception:
                        pass
        finally:
            c.close()
    except Exception:
        pass
    return preview_im, info


def extract_ipynb_figures_and_outline(abs_path: Path) -> tuple[list[bytes], dict[str, Any]]:
    """Parse Jupyter `.ipynb` JSON (<4 ms): extract Base64 output plots + Markdown headings + cell counts."""
    import base64

    figs: list[bytes] = []
    meta: dict[str, Any] = {"md_cells": 0, "code_cells": 0, "headings": [], "code_samples": []}
    try:
        with abs_path.open("rb") as f:
            obj = json.loads(f.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
        for cell in obj.get("cells") or []:
            if not isinstance(cell, dict):
                continue
            ctype = str(cell.get("cell_type") or "")
            src_raw = cell.get("source") or []
            src_txt = "".join(src_raw) if isinstance(src_raw, list) else str(src_raw)
            if ctype == "markdown":
                meta["md_cells"] += 1
                for ln in src_txt.splitlines():
                    ls = ln.strip()
                    if ls.startswith("#"):
                        h_clean = ls.lstrip("#").strip()
                        if h_clean and len(meta["headings"]) < 6:
                            meta["headings"].append(h_clean[:64])
            elif ctype == "code":
                meta["code_cells"] += 1
                for ln in src_txt.splitlines():
                    ls = ln.strip()
                    if ls and not ls.startswith("#") and len(meta["code_samples"]) < 5:
                        meta["code_samples"].append(ls[:64])
                        break
                for out_item in cell.get("outputs") or []:
                    if not isinstance(out_item, dict):
                        continue
                    data_d = out_item.get("data")
                    if isinstance(data_d, dict):
                        for mime in ("image/png", "image/jpeg"):
                            b64_v = data_d.get(mime)
                            if b64_v and len(figs) < 64:
                                b64_s = "".join(b64_v) if isinstance(b64_v, list) else str(b64_v)
                                try:
                                    figs.append(base64.b64decode(b64_s))
                                except Exception:
                                    pass
    except Exception:
        pass
    return figs, meta


def _parse_npy_raw_header(buf: bytes) -> tuple[str, tuple[int, ...]] | None:
    """Zero-pickle raw `.npy` v1/v2/v3 header parser (`\\x93NUMPY`)."""
    import ast as _ast
    import struct as _struct

    if len(buf) < 12 or not buf.startswith(b"\x93NUMPY"):
        return None
    major = buf[6]
    if major == 1:
        hlen = _struct.unpack_from("<H", buf, 8)[0]
        hoff = 10
    else:
        hlen = _struct.unpack_from("<I", buf, 8)[0]
        hoff = 12
    if len(buf) < hoff + hlen:
        return None
    try:
        hdr_s = buf[hoff : hoff + hlen].decode("latin-1").strip()
        hdr_d = _ast.literal_eval(hdr_s)
        if isinstance(hdr_d, dict):
            descr = str(hdr_d.get("descr") or "")
            shape_raw = hdr_d.get("shape") or ()
            shape = tuple(int(x) for x in shape_raw) if isinstance(shape_raw, tuple) else ()
            return descr, shape
    except Exception:
        return None
    return None


def extract_npy_npz_summary(abs_path: Path, ext_l: str) -> dict[str, Any]:
    """Zero-pickle `<2 ms` tensor schema inspector for `.npy` and `.npz`."""
    import zipfile

    out: dict[str, Any] = {"arrays": []}
    try:
        if ext_l == ".npy":
            with abs_path.open("rb") as f:
                parsed = _parse_npy_raw_header(f.read(512))
            if parsed:
                out["arrays"].append({"name": abs_path.stem, "dtype": parsed[0], "shape": list(parsed[1])})
        elif ext_l == ".npz":
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                for zn in zf.namelist()[:24]:
                    if not zn.endswith(".npy"):
                        continue
                    with zf.open(zn, "r") as zf_in:
                        parsed = _parse_npy_raw_header(zf_in.read(512))
                    if parsed:
                        out["arrays"].append({"name": zn[:-4], "dtype": parsed[0], "shape": list(parsed[1])})
    except Exception:
        pass
    return out


def _apply_scientific_viridis_lut(norm_u8: Any) -> Any:
    """Fast vectorized Viridis-like perceptual colormap (`uint8 (H, W)` -> `uint8 (H, W, 3)`)."""
    import numpy as np

    stops_x = np.array([0.0, 64.0, 128.0, 192.0, 255.0], dtype=np.float32)
    stops_r = np.array([68.0, 59.0, 33.0, 94.0, 253.0], dtype=np.float32)
    stops_g = np.array([1.0, 82.0, 145.0, 201.0, 231.0], dtype=np.float32)
    stops_b = np.array([84.0, 139.0, 140.0, 98.0, 37.0], dtype=np.float32)
    lut = np.zeros((256, 3), dtype=np.uint8)
    xs = np.arange(256, dtype=np.float32)
    lut[:, 0] = np.interp(xs, stops_x, stops_r).astype(np.uint8)
    lut[:, 1] = np.interp(xs, stops_x, stops_g).astype(np.uint8)
    lut[:, 2] = np.interp(xs, stops_x, stops_b).astype(np.uint8)
    return lut[norm_u8]


def _render_npy_npz_to_webp(abs_path: Path, fname_s: str, ext_l: str, target_w: int, dest_path: Path) -> bool:
    """Render 2D numeric field heatmap or 1D curve from `.npy`/`.npz` strictly with `allow_pickle=False` (<12 ms)."""
    import numpy as np
    from PIL import ImageDraw

    schema = extract_npy_npz_summary(abs_path, ext_l)
    arrays = schema.get("arrays") or []
    arr_val = None
    chosen_meta: dict[str, Any] | None = None

    try:
        if ext_l == ".npy":
            chosen_meta = arrays[0] if arrays else None
            if chosen_meta and not str(chosen_meta["dtype"]).endswith("O"):
                mm = np.load(str(abs_path), mmap_mode="r", allow_pickle=False)
                arr_val = mm
        elif ext_l == ".npz":
            # Prefer a 2D numeric field <= 25 MB uncompressed for instant heatmap
            with np.load(str(abs_path), allow_pickle=False) as zdata:
                best_k = None
                for a_info in arrays:
                    dt_s = str(a_info["dtype"])
                    shp = a_info["shape"]
                    if dt_s.endswith(("O", "S", "U")) or not shp:
                        continue
                    n_el = 1
                    for d_i in shp:
                        n_el *= max(1, int(d_i))
                    if len(shp) in (2, 3) and 16 <= n_el <= 6_000_000:
                        best_k = a_info["name"]
                        chosen_meta = a_info
                        break
                    if best_k is None and 4 <= n_el <= 2_000_000:
                        best_k = a_info["name"]
                        chosen_meta = a_info
                if best_k is not None and best_k in zdata:
                    arr_val = zdata[best_k]
    except Exception:
        arr_val = None

    if arr_val is not None:
        try:
            sq = np.squeeze(arr_val)
            if sq.ndim == 3 and sq.shape[0] <= 4 and sq.shape[1] >= 8 and sq.shape[2] >= 8:
                sq = sq[0]
            elif sq.ndim == 3 and sq.shape[2] <= 4 and sq.shape[0] >= 8 and sq.shape[1] >= 8:
                sq = sq[:, :, 0]

            if sq.ndim == 2 and sq.shape[0] >= 4 and sq.shape[1] >= 4:
                sy = max(1, sq.shape[0] // 360)
                sx = max(1, sq.shape[1] // 480)
                sub = np.asarray(sq[::sy, ::sx], dtype=np.float32)
                sub = np.nan_to_num(sub, nan=0.0, posinf=0.0, neginf=0.0)
                lo, hi = float(np.percentile(sub, 1.0)), float(np.percentile(sub, 99.0))
                if hi <= lo:
                    lo, hi = float(sub.min()), float(sub.max())
                span = (hi - lo) if hi > lo else 1.0
                u8 = np.clip((sub - lo) * (255.0 / span), 0, 255).astype(np.uint8)
                rgb_map = _apply_scientific_viridis_lut(u8)
                heat_im = Image.fromarray(rgb_map, mode="RGB")

                w = max(240, min(int(target_w), 960))
                aspect = max(0.35, min(2.2, float(heat_im.height) / float(max(1, heat_im.width))))
                h = max(110, round(w * aspect))
                resample = Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
                fitted = heat_im.resize((w, h), resample)
                draw = ImageDraw.Draw(fitted)
                f_sm = _get_curve_font(12, bold=True)
                lbl_nm = chosen_meta["name"] if chosen_meta else Path(fname_s).stem
                shp_s = "×".join(str(x) for x in sq.shape)
                tag_s = f"{lbl_nm[:18]} ({shp_s} · {sq.dtype})"[:40]
                tw = min(w - 16, 18 + len(tag_s) * 7)
                draw.rounded_rectangle([8, 8, 8 + tw, 28], radius=5, fill=(255, 255, 255), outline=(203, 213, 225), width=1)
                draw.text((14, 10), tag_s, fill=(15, 23, 42), font=f_sm)
                return _save_pil_to_webp(fitted, dest_path, quality=84)

            if sq.ndim == 1 and sq.size >= 4:
                step1 = max(1, sq.size // 600)
                ys = [float(v) for v in np.nan_to_num(sq[::step1], nan=0.0)]
                xs = [float(i * step1) for i in range(len(ys))]
                lbl_nm = chosen_meta["name"] if chosen_meta else Path(fname_s).stem
                return _render_xy_series_to_webp(
                    xs, ys, None, "Index", str(sq.dtype), None, f"{lbl_nm} ({sq.size})", target_w, dest_path
                )
        except Exception:
            pass

    rows_s = [[a["name"][:20], f"{'×'.join(str(d) for d in a['shape']) or 'scalar'} ({a['dtype']})"] for a in arrays[:5]]
    return _render_custom_spec_card_to_webp(
        badge_text=ext_l.lstrip(".").upper() or "NPZ",
        badge_rgb=(2, 132, 199),
        title_text=Path(fname_s).stem,
        subtitle_text=f"科学张量容器 · 共 {len(arrays)} 个多维数组",
        headers=["数组字段名", "维度 Shape (Dtype)"] if rows_s else None,
        rows=rows_s or [["文件大小", f"{abs_path.stat().st_size:,} B"]],
        target_w=target_w,
        dest_path=dest_path,
    )


_ELEMENT_RGB_PALETTE: dict[str, tuple[int, int, int]] = {
    "Al": (148, 163, 184),
    "Cu": (249, 115, 22),
    "Ni": (16, 185, 129),
    "Mg": (132, 204, 22),
    "Zn": (129, 140, 248),
    "Si": (56, 189, 248),
    "Ti": (192, 132, 252),
    "Zr": (45, 212, 191),
    "Fe": (239, 68, 68),
    "O": (244, 63, 94),
    "C": (203, 213, 225),
    "H": (248, 250, 252),
    "Mo": (96, 165, 250),
    "Li": (167, 243, 208),
}


def extract_crystal_unit_cell(abs_path: Path, name: str, ext_l: str) -> dict[str, Any]:
    """Fast `<5 ms` crystal/atomistic header & coordinate parser for `POSCAR*`, `CONTCAR*`, `.vasp`, `.cif`, `.xyz`, `.extxyz`."""
    res: dict[str, Any] = {"formula": "", "natoms": 0, "cell_summary": "", "coords": [], "elements": []}
    try:
        with abs_path.open("rb") as f:
            head = f.read(196_608).decode("utf-8", errors="ignore")
        lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
        if not lines:
            return res

        nm_l = (name or abs_path.name).lower()
        is_poscar = ext_l in (".vasp", ".poscar") or bool(_RE_POSCAR_THUMB_NAME.match(nm_l))

        if is_poscar and len(lines) >= 8:
            scale = float(lines[1].split()[0])
            vecs = [[float(x) * scale for x in lines[2 + k].split()[:3]] for k in range(3)]
            la = math.sqrt(sum(c * c for c in vecs[0]))
            lb = math.sqrt(sum(c * c for c in vecs[1]))
            lc = math.sqrt(sum(c * c for c in vecs[2]))
            res["cell_summary"] = f"a={la:.2f} Å, b={lb:.2f} Å, c={lc:.2f} Å"
            tok5 = lines[5].split()
            if tok5 and not tok5[0].lstrip("+-").isdigit():
                elems = tok5
                counts = [int(x) for x in lines[6].split() if x.isdigit()]
                c_idx = 7
            else:
                elems = ["Atom"] * len(tok5)
                counts = [int(x) for x in tok5 if x.isdigit()]
                c_idx = 6
            res["natoms"] = sum(counts)
            res["formula"] = " ".join(f"{e}{c}" for e, c in zip(elems, counts))
            if c_idx < len(lines) and lines[c_idx][0].lower() == "s":
                c_idx += 1
            mode_s = lines[c_idx].lower() if c_idx < len(lines) else "direct"
            is_direct = mode_s.startswith("d")
            c_idx += 1
            if res["natoms"] <= 2000:
                expanded_els: list[str] = []
                for e, cnt in zip(elems, counts):
                    expanded_els.extend([e] * cnt)
                coords: list[tuple[str, float, float, float]] = []
                for a_i in range(min(res["natoms"], len(lines) - c_idx)):
                    pts = lines[c_idx + a_i].split()
                    if len(pts) < 3:
                        break
                    u, v, w_c = float(pts[0]), float(pts[1]), float(pts[2])
                    if is_direct:
                        x = u * vecs[0][0] + v * vecs[1][0] + w_c * vecs[2][0]
                        y = u * vecs[0][1] + v * vecs[1][1] + w_c * vecs[2][1]
                        z = u * vecs[0][2] + v * vecs[1][2] + w_c * vecs[2][2]
                    else:
                        x, y, z = u, v, w_c
                    coords.append((expanded_els[a_i] if a_i < len(expanded_els) else "Al", x, y, z))
                res["coords"] = coords
                res["box_vecs"] = vecs
            return res

        if ext_l in (".xyz", ".extxyz") and len(lines) >= 3 and lines[0].split()[0].isdigit():
            nat = int(lines[0].split()[0])
            res["natoms"] = nat
            comment = lines[1]
            m_lat = re.search(r'Lattice="([^"]+)"', comment)
            if m_lat:
                nums = [float(x) for x in m_lat.group(1).split()[:9]]
                if len(nums) == 9:
                    la = math.sqrt(nums[0] ** 2 + nums[1] ** 2 + nums[2] ** 2)
                    lb = math.sqrt(nums[3] ** 2 + nums[4] ** 2 + nums[5] ** 2)
                    lc = math.sqrt(nums[6] ** 2 + nums[7] ** 2 + nums[8] ** 2)
                    res["cell_summary"] = f"a={la:.2f} Å, b={lb:.2f} Å, c={lc:.2f} Å"
            coords_x: list[tuple[str, float, float, float]] = []
            el_cnt: dict[str, int] = {}
            if nat <= 2000:
                for ln in lines[2 : 2 + nat]:
                    pts = ln.split()
                    if len(pts) >= 4:
                        el = re.sub(r"[^A-Za-z]", "", pts[0])[:2].capitalize() or "At"
                        el_cnt[el] = el_cnt.get(el, 0) + 1
                        coords_x.append((el, float(pts[1]), float(pts[2]), float(pts[3])))
            res["coords"] = coords_x
            if el_cnt:
                res["formula"] = " ".join(f"{e}{c}" for e, c in el_cnt.items())
            return res

        if ext_l == ".cif":
            def _cif_num(tag: str) -> float | None:
                m = re.search(rf"{re.escape(tag)}\s+([-+0-9.]+)", head)
                return float(m.group(1)) if m else None

            la, lb, lc = _cif_num("_cell_length_a"), _cif_num("_cell_length_b"), _cif_num("_cell_length_c")
            if la and lb and lc:
                res["cell_summary"] = f"a={la:.2f} Å, b={lb:.2f} Å, c={lc:.2f} Å"
            m_f = re.search(r"_chemical_formula_sum\s+['\"]?([^'\"\r\n]+)", head)
            if m_f:
                res["formula"] = m_f.group(1).strip()[:32]
            m_sg = re.search(r"_symmetry_space_group_name_H-M\s+['\"]?([^'\"\r\n]+)", head) or re.search(
                r"_space_group_name_H-M_alt\s+['\"]?([^'\"\r\n]+)", head
            )
            if m_sg:
                res["space_group"] = m_sg.group(1).strip()[:24]
            # Parse fractional coordinate lines (`El Label x y z ...` or `El x y z`)
            coords_c: list[tuple[str, float, float, float]] = []
            sx, sy, sz = la or 10.0, lb or 10.0, lc or 10.0
            for ln in lines:
                if ln.startswith(("_", "loop_", "data_", "#")):
                    continue
                pts = ln.split()
                if len(pts) >= 4:
                    el = re.sub(r"[^A-Za-z]", "", pts[0])[:2].capitalize()
                    if not el:
                        continue
                    for off_c in (1, 2):
                        if len(pts) >= off_c + 3:
                            try:
                                u = float(re.sub(r"\(\d+\)$", "", pts[off_c]))
                                v = float(re.sub(r"\(\d+\)$", "", pts[off_c + 1]))
                                w_c = float(re.sub(r"\(\d+\)$", "", pts[off_c + 2]))
                                if -2.0 <= u <= 3.0 and -2.0 <= v <= 3.0 and -2.0 <= w_c <= 3.0:
                                    coords_c.append((el, u * sx, v * sy, w_c * sz))
                                    break
                            except ValueError:
                                continue
                    if len(coords_c) >= 1200:
                        break
            res["coords"] = coords_c
            res["natoms"] = len(coords_c)
    except Exception:
        pass
    return res


def _render_crystal_to_webp(abs_path: Path, fname_s: str, ext_l: str, target_w: int, dest_path: Path) -> bool:
    """Render 2D isometric unit-cell atomistic projection WebP (<10 ms) for `POSCAR*`, `.vasp`, `.cif`, `.xyz`."""
    from PIL import ImageDraw

    info = extract_crystal_unit_cell(abs_path, fname_s, ext_l)
    coords: list[tuple[str, float, float, float]] = info.get("coords") or []
    if len(coords) < 1:
        return _render_custom_spec_card_to_webp(
            badge_text=(ext_l.lstrip(".").upper() or fname_s[:6].upper()),
            badge_rgb=(5, 150, 105),
            title_text=fname_s,
            subtitle_text=info.get("formula") or "晶体学与原子结构文件",
            rows=[
                ["化学组成", info.get("formula") or "—"],
                ["晶胞常数", info.get("cell_summary") or "—"],
                ["空间群", info.get("space_group") or "—"],
                ["原子总数", str(info.get("natoms") or "—")],
            ],
            target_w=target_w,
            dest_path=dest_path,
        )

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    sw, sh = w * 2, h * 2
    im = Image.new("RGB", (sw, sh), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle([16, 66, sw - 16, sh - 12], radius=10, fill=(248, 250, 252), outline=(226, 232, 240), width=2)

    # Gentle isometric tilt so 3D crystal planes & unit cell edges read cleanly without hiding atoms
    ca, sa = 0.866, 0.500
    cb, sb = 0.940, 0.342
    proj_pts: list[tuple[float, float, float, str]] = []
    for el, x, y, z in coords:
        xp = x * ca - y * sa
        yp = (x * sa + y * ca) * sb + z * cb
        zp = -(x * sa + y * ca) * cb + z * sb
        proj_pts.append((zp, xp, yp, el))
    proj_pts.sort(key=lambda t: t[0])

    xs = [p[1] for p in proj_pts]
    ys = [p[2] for p in proj_pts]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    span = max(xmax - xmin, ymax - ymin, 1e-6)
    cx_m, cy_m = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
    box_w, box_h = sw - 96, sh - 116
    scale = min(box_w, box_h) / span
    ox, oy = sw // 2, 66 + (sh - 78) // 2

    # Draw unit-cell wireframe if `box_vecs` available
    bvecs = info.get("box_vecs")
    if bvecs and len(bvecs) == 3:
        corners = []
        for i0 in (0, 1):
            for i1 in (0, 1):
                for i2 in (0, 1):
                    vx = i0 * bvecs[0][0] + i1 * bvecs[1][0] + i2 * bvecs[2][0]
                    vy = i0 * bvecs[0][1] + i1 * bvecs[1][1] + i2 * bvecs[2][1]
                    vz = i0 * bvecs[0][2] + i1 * bvecs[1][2] + i2 * bvecs[2][2]
                    px = int(ox + ((vx * ca - vy * sa) - cx_m) * scale)
                    py = int(oy - (((vx * sa + vy * ca) * sb + vz * cb) - cy_m) * scale)
                    corners.append((px, py))
        edges_12 = ((0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7))
        for e0, e1 in edges_12:
            draw.line([corners[e0], corners[e1]], fill=(148, 163, 184), width=2)

    rad = max(4, min(18, int(90.0 / math.sqrt(max(1, len(proj_pts))))))
    for _, xp, yp, el in proj_pts:
        px = int(ox + (xp - cx_m) * scale)
        py = int(oy - (yp - cy_m) * scale)
        col = _ELEMENT_RGB_PALETTE.get(el, (2, 132, 199))
        hi_col = tuple(min(255, c + 55) for c in col)
        draw.ellipse([px - rad, py - rad, px + rad, py + rad], fill=col, outline=(51, 65, 85), width=2)
        if rad >= 7:
            hr = max(2, rad // 3)
            draw.ellipse([px - rad // 2, py - rad // 2, px - rad // 2 + hr, py - rad // 2 + hr], fill=hi_col)

    f_title = _get_curve_font(21, bold=True)
    f_sub = _get_curve_font(16, bold=False)
    head_l = f"{fname_s[:20]}  ·  {info.get('formula') or f'{len(coords)} atoms'}"[:44]
    draw.text((20, 10), head_l, fill=(15, 23, 42), font=f_title)
    sub_l = info.get("cell_summary") or info.get("space_group") or f"N = {info.get('natoms') or len(coords)} atoms"
    draw.text((20, 38), sub_l[:54], fill=(5, 150, 105), font=f_sub)

    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
    return _save_pil_to_webp(im.resize((w, h), resample), dest_path, quality=84)


def _render_xrdml_or_raw_to_webp(abs_path: Path, fname_s: str, ext_l: str, target_w: int, dest_path: Path) -> bool:
    """Render PANalytical `.xrdml` or Bruker `RAW*` XRD curve (or EDS `.rpl` hyperspectral spec card)."""
    import struct as _struct
    import xml.etree.ElementTree as ET

    if ext_l == ".xrdml":
        try:
            root = ET.fromstring(abs_path.read_bytes())
            start_2t, end_2t = 10.0, 90.0
            ys: list[float] = []
            for el in root.iter():
                t = el.tag.split("}")[-1]
                if t == "positions" and "2theta" in str(el.attrib.get("axis", "")).lower():
                    for ch in el:
                        ct = ch.tag.split("}")[-1]
                        if ct == "startPosition" and ch.text:
                            start_2t = float(ch.text.strip())
                        elif ct == "endPosition" and ch.text:
                            end_2t = float(ch.text.strip())
                elif t in ("intensities", "counts") and el.text and not ys:
                    ys = [float(x) for x in el.text.split() if x.strip()]
            if len(ys) >= 4:
                step = (end_2t - start_2t) / max(1, len(ys) - 1)
                xs = [start_2t + i * step for i in range(len(ys))]
                return _render_xy_series_to_webp(
                    xs, ys, None, "2θ (deg)", "Counts", None, f"XRD · {Path(fname_s).stem}", target_w, dest_path
                )
        except Exception:
            pass

    if ext_l == ".raw":
        try:
            with abs_path.open("rb") as f:
                buf = f.read(min(abs_path.stat().st_size, 262_144))
            if buf.startswith(b"RAW"):
                # Bruker/Siemens binary XRD spectrum: scan tail float32 intensity run
                n_fl = (len(buf) - 512) // 4
                if n_fl >= 32:
                    vals = _struct.unpack_from(f"<{n_fl}f", buf, len(buf) - n_fl * 4)
                    clean_y = [float(v) for v in vals if 0.0 <= v <= 1e9 and not math.isnan(v)]
                    if len(clean_y) >= 32 and max(clean_y) > 0:
                        xs = [10.0 + 80.0 * i / max(1, len(clean_y) - 1) for i in range(len(clean_y))]
                        return _render_xy_series_to_webp(
                            xs, clean_y, None, "2θ (deg)", "Intensity", None, f"Bruker XRD · {Path(fname_s).stem}", target_w, dest_path
                        )
            # Check paired Oxford EDS `.rpl` header in same directory
            rpl_cand = abs_path.with_suffix(".rpl")
            if rpl_cand.exists():
                rpl_txt = rpl_cand.read_bytes()[:4096].decode("utf-8", errors="ignore")
                kv_rows = []
                for ln in rpl_txt.splitlines():
                    pts = ln.strip().split(None, 1)
                    if len(pts) == 2 and pts[0].lower() in ("width", "height", "depth", "data-type", "data-length", "record-by"):
                        kv_rows.append([pts[0], pts[1][:28]])
                if kv_rows:
                    return _render_custom_spec_card_to_webp(
                        badge_text="EDS-RAW",
                        badge_rgb=(124, 58, 237),
                        title_text=Path(fname_s).stem,
                        subtitle_text="Oxford EDS 高光谱三维能谱体数据 (配对 .rpl)",
                        headers=["体数据参数", "数值"],
                        rows=kv_rows[:5],
                        target_w=target_w,
                        dest_path=dest_path,
                    )
            # ASCII numeric `.raw` (e.g. DeePMD `type.raw` / `coord.raw`)
            if b"\x00" not in buf[:256] and _render_csv_curve_to_webp(abs_path, str(abs_path), target_w, dest_path):
                return True
        except Exception:
            pass
    return _render_custom_spec_card_to_webp(
        badge_text=ext_l.lstrip(".").upper() or "RAW",
        badge_rgb=(79, 70, 229),
        title_text=Path(fname_s).stem,
        subtitle_text=f"原始测量谱数据 · {abs_path.stat().st_size:,} B",
        rows=[["文件名", fname_s], ["字节数", f"{abs_path.stat().st_size:,} B"]],
        target_w=target_w,
        dest_path=dest_path,
    )


def _render_lut_colorbar_to_webp(abs_path: Path, fname_s: str, target_w: int, dest_path: Path) -> bool:
    """Render ImageJ 256-entry RGB `.lut` pseudocolor lookup table gradient + R/G/B channel response curves."""
    from PIL import ImageDraw

    rgb_lut: list[tuple[int, int, int]] = []
    try:
        raw = abs_path.read_bytes()
        if len(raw) == 768:
            rgb_lut = [(raw[i], raw[256 + i], raw[512 + i]) for i in range(256)]
        elif len(raw) >= 800 and raw.startswith(b"ICOL"):
            off = len(raw) - 768
            rgb_lut = [(raw[off + i], raw[off + 256 + i], raw[off + 512 + i]) for i in range(256)]
        else:
            txt = raw[:16384].decode("utf-8", errors="ignore")
            for ln in txt.splitlines():
                nums = [int(float(x)) for x in re.findall(r"\d+(?:\.\d+)?", ln)]
                if len(nums) >= 3:
                    r_v, g_v, b_v = (nums[-3], nums[-2], nums[-1])
                    rgb_lut.append((max(0, min(255, r_v)), max(0, min(255, g_v)), max(0, min(255, b_v))))
                if len(rgb_lut) >= 256:
                    break
    except Exception:
        rgb_lut = []

    if not rgb_lut:
        rgb_lut = [(i, i, i) for i in range(256)]
    while len(rgb_lut) < 256:
        rgb_lut.append(rgb_lut[-1])

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    im = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    f_t = _get_curve_font(15, bold=True)
    draw.text((16, 10), f"LUT · {Path(fname_s).stem}"[:32], fill=(15, 23, 42), font=f_t)

    bar_x0, bar_x1 = 16, w - 16
    bar_y0, bar_y1 = 36, 76
    bw = max(1, bar_x1 - bar_x0)
    for px in range(bw):
        idx = min(255, int(px * 256 / bw))
        draw.line([(bar_x0 + px, bar_y0), (bar_x0 + px, bar_y1)], fill=rgb_lut[idx])
    draw.rectangle([bar_x0, bar_y0, bar_x1, bar_y1], outline=(203, 213, 225), width=1)

    # R / G / B transfer curves below colorbar
    cy0, cy1 = 88, h - 14
    ch_h = max(16, cy1 - cy0)
    draw.rounded_rectangle([bar_x0, cy0 - 2, bar_x1, cy1 + 2], radius=4, fill=(248, 250, 252), outline=(226, 232, 240), width=1)
    for ch_i, ch_col in enumerate(((220, 38, 38), (22, 163, 74), (2, 132, 199))):
        pts = [
            (bar_x0 + int(i * bw / 255), cy1 - int(rgb_lut[i][ch_i] * ch_h / 255))
            for i in range(0, 256, 4)
        ]
        draw.line(pts, fill=ch_col, width=2)
    return _save_pil_to_webp(im, dest_path, quality=84)


def _render_video_frame_to_webp(abs_path: Path, fname_s: str, target_w: int, dest_path: Path) -> bool:
    """Extract 10%-duration keyframe from `.mp4` / `.avi` via `cv2.VideoCapture` (<20 ms) with spec overlay."""
    try:
        import cv2
        from PIL import ImageDraw

        cap = cv2.VideoCapture(str(abs_path))
        if not cap.isOpened():
            return False
        try:
            n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if n_frames > 10:
                cap.set(cv2.CAP_PROP_POS_FRAMES, max(1, int(n_frames * 0.10)))
            ok, frame = cap.read()
            if not ok or frame is None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = cap.read()
        finally:
            cap.release()
        if not ok or frame is None:
            return False
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        im = Image.fromarray(rgb, mode="RGB")
        if im.width > target_w:
            nh = max(1, round(im.height * target_w / float(im.width)))
            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            im = im.resize((target_w, nh), resample)
        draw = ImageDraw.Draw(im)
        dur_s = (n_frames / fps) if (fps > 0.1 and n_frames > 0) else 0.0
        tag = f"▶ {vw}×{vh}" + (f" · {fps:.0f}fps · {dur_s:.1f}s" if dur_s > 0 else "")
        f_sm = _get_curve_font(12, bold=True)
        draw.rounded_rectangle([8, im.height - 28, min(im.width - 8, 18 + len(tag) * 8), im.height - 6], radius=5, fill=(15, 23, 42))
        draw.text((14, im.height - 25), tag[:36], fill=(248, 250, 252), font=f_sm)
        return _save_pil_to_webp(im, dest_path, quality=82)
    except Exception:
        return False


def _render_stl_or_dxf_to_webp(abs_path: Path, fname_s: str, ext_l: str, target_w: int, dest_path: Path) -> bool:
    """Render 2D CAD wireframe projection for `.dxf` / `.stl` (<12 ms)."""
    import struct as _struct
    from PIL import ImageDraw

    segs_2d: list[tuple[float, float, float, float]] = []
    sub_lbl = ""
    try:
        if ext_l == ".dxf":
            txt = abs_path.read_bytes()[:524_288].decode("utf-8", errors="ignore")
            lines = [ln.strip() for ln in txt.splitlines()]
            i = 0
            n = len(lines)
            while i + 1 < n and len(segs_2d) < 1500:
                if lines[i] == "0" and lines[i + 1] == "LINE":
                    coords: dict[str, float] = {}
                    j = i + 2
                    while j + 1 < n and lines[j] != "0":
                        if lines[j] in ("10", "20", "11", "21"):
                            try:
                                coords[lines[j]] = float(lines[j + 1])
                            except ValueError:
                                pass
                        j += 2
                    if all(k in coords for k in ("10", "20", "11", "21")):
                        segs_2d.append((coords["10"], coords["20"], coords["11"], coords["21"]))
                    i = j
                else:
                    i += 1
            sub_lbl = f"AutoCAD DXF 几何图元 · {len(segs_2d)} 条线段"
        elif ext_l == ".stl":
            raw = abs_path.read_bytes()[:1_048_576]
            if len(raw) >= 84 and not raw[:32].lstrip().lower().startswith(b"solid "):
                n_tri = min(_struct.unpack_from("<I", raw, 80)[0], (len(raw) - 84) // 50)
                step_t = max(1, n_tri // 600)
                for ti in range(0, n_tri, step_t):
                    off = 84 + ti * 50 + 12
                    v = _struct.unpack_from("<9f", raw, off)
                    pts = [(v[0] * 0.86 - v[1] * 0.5, (v[0] * 0.5 + v[1] * 0.86) * 0.35 + v[2] * 0.94),
                           (v[3] * 0.86 - v[4] * 0.5, (v[3] * 0.5 + v[4] * 0.86) * 0.35 + v[5] * 0.94),
                           (v[6] * 0.86 - v[7] * 0.5, (v[6] * 0.5 + v[7] * 0.86) * 0.35 + v[8] * 0.94)]
                    segs_2d.extend([(pts[0][0], pts[0][1], pts[1][0], pts[1][1]),
                                    (pts[1][0], pts[1][1], pts[2][0], pts[2][1]),
                                    (pts[2][0], pts[2][1], pts[0][0], pts[0][1])])
                sub_lbl = f"STL 三角网格 · {n_tri:,} 个面片"
    except Exception:
        pass

    if not segs_2d:
        return _render_custom_spec_card_to_webp(
            badge_text=ext_l.lstrip(".").upper() or "CAD",
            badge_rgb=(217, 119, 6),
            title_text=Path(fname_s).stem,
            subtitle_text=sub_lbl or "三维 CAD 工程几何模型",
            rows=[["文件名", fname_s], ["文件体积", f"{abs_path.stat().st_size:,} B"]],
            target_w=target_w,
            dest_path=dest_path,
        )

    w = max(240, min(int(target_w), 960))
    h = max(150, round(w * 0.625))
    im = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle([10, 32, w - 10, h - 8], radius=8, fill=(248, 250, 252), outline=(226, 232, 240), width=1)
    xs = [s[0] for s in segs_2d] + [s[2] for s in segs_2d]
    ys = [s[1] for s in segs_2d] + [s[3] for s in segs_2d]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    span = max(xmax - xmin, ymax - ymin, 1e-6)
    sc = min(w - 44, h - 58) / span
    cx, cy = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
    ox, oy = w // 2, 32 + (h - 40) // 2
    for x0, y0, x1, y1 in segs_2d:
        draw.line([(int(ox + (x0 - cx) * sc), int(oy - (y0 - cy) * sc)),
                   (int(ox + (x1 - cx) * sc), int(oy - (y1 - cy) * sc))], fill=(2, 132, 199), width=1)
    draw.text((12, 8), f"{Path(fname_s).stem[:22]} · {sub_lbl}"[:48], fill=(15, 23, 42), font=_get_curve_font(13, bold=True))
    return _save_pil_to_webp(im, dest_path, quality=84)


def _render_legacy_ppt_to_webp(
    conn: sqlite3.Connection,
    file_id: str,
    abs_path: Path,
    fname_s: str,
    page_no: int,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Render `.ppt` seamlessly: `PK\\x03\\x04` renamed OOXML ZIPs or OLE2 `Pictures` embedded PNG/JPEG streams!"""
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        with abs_path.open("rb") as f:
            head8 = f.read(8)
        if head8.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                nlist = zf.namelist()
                slides = sorted(
                    (n for n in nlist if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                    key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)],
                )
                if slides:
                    if page_no > len(slides):
                        return False
                    sl_xml = slides[page_no - 1]
                    # Check slide rels for embedded image first
                    rel_p = f"ppt/slides/_rels/{Path(sl_xml).name}.rels"
                    if rel_p in nlist:
                        r_root = ET.fromstring(zf.read(rel_p))
                        for r_el in r_root.iter():
                            tgt = r_el.attrib.get("Target", "")
                            if any(tgt.lower().endswith(ext_i) for ext_i in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif")):
                                media_p = "ppt/" + tgt.lstrip("./").lstrip("/")
                                if not media_p.startswith("ppt/media/") and "media/" in tgt:
                                    media_p = "ppt/media/" + tgt.split("media/", 1)[1]
                                if media_p in nlist:
                                    with Image.open(io.BytesIO(zf.read(media_p))) as im_p:
                                        rgb = _to_white_rgb(im_p)
                                        if rgb.width > target_w:
                                            nh = max(1, round(rgb.height * target_w / float(rgb.width)))
                                            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                                            rgb = rgb.resize((target_w, nh), resample)
                                        if _save_pil_to_webp(rgb, dest_path, quality=84):
                                            return True
                    root_sl = ET.fromstring(zf.read(sl_xml))
                    txts = [t.text.strip() for t in root_sl.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text and t.text.strip()]
                    bullets = [[f"• {ln[:48]}"] for ln in txts[1:7]] or [["(无文字图层幻灯片)"]]
                    return _render_custom_spec_card_to_webp(
                        badge_text=f"SLIDE {page_no}/{len(slides)}",
                        badge_rgb=(217, 119, 6),
                        title_text=txts[0][:32] if txts else Path(fname_s).stem,
                        subtitle_text=fname_s[:48],
                        rows=bullets,
                        target_w=target_w,
                        dest_path=dest_path,
                    )

        # OLE2 binary `.ppt`: scan embedded PNG / JPEG streams inside `Pictures`!
        buf = abs_path.read_bytes()[:16 * 1024 * 1024]
        imgs_found: list[bytes] = []
        p0 = 0
        while len(imgs_found) < 120:
            i_png = buf.find(b"\x89PNG\r\n\x1a\n", p0)
            if i_png == -1:
                break
            i_end = buf.find(b"IEND\xaeB`\x82", i_png + 8)
            if i_end == -1:
                break
            if 256 <= (i_end + 8 - i_png) <= 4_000_000:
                imgs_found.append(buf[i_png : i_end + 8])
            p0 = i_end + 8
        j0 = 0
        while len(imgs_found) < 120:
            i_jpg = buf.find(b"\xff\xd8\xff", j0)
            if i_jpg == -1:
                break
            i_jend = buf.find(b"\xff\xd9", i_jpg + 4)
            if i_jend == -1:
                break
            if 512 <= (i_jend + 2 - i_jpg) <= 4_000_000:
                imgs_found.append(buf[i_jpg : i_jend + 2])
            j0 = i_jend + 2

        if imgs_found:
            if page_no > len(imgs_found):
                return False
            chosen_b = imgs_found[max(1, page_no) - 1]
            with Image.open(io.BytesIO(chosen_b)) as im_o:
                rgb = _to_white_rgb(im_o)
                if rgb.width > target_w:
                    nh = max(1, round(rgb.height * target_w / float(rgb.width)))
                    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                    rgb = rgb.resize((target_w, nh), resample)
                if _save_pil_to_webp(rgb, dest_path, quality=84):
                    return True
    except Exception:
        pass

    return _render_custom_spec_card_to_webp(
        badge_text=f"PPT #{page_no}",
        badge_rgb=(217, 119, 6),
        title_text=Path(fname_s).stem,
        subtitle_text=f"PowerPoint 演示文稿 · {abs_path.stat().st_size // 1024:,} KiB",
        rows=[["文件名", fname_s], ["格式容器", "Microsoft PowerPoint Binary (OLE2)"]],
        target_w=target_w,
        dest_path=dest_path,
    )


def render_image_preview_pil(
    abs_path: Path,
    ext: str,
    *,
    max_px: int = 384,
    page: int = 1,
    is_diffraction: bool = False,
) -> Image.Image | None:
    """Decode any image/TIFF/SVG/PDF page into a bounded RGB `PIL.Image` (for dHash, OCR, or fallback)."""
    if not abs_path.exists():
        return None
    ext_l = normalize_ext(ext, abs_path.name)
    diff_flag = bool(is_diffraction or _RE_DIFFRACTION_NAME.search(abs_path.name))

    if ext_l == ".pdf":
        try:
            import pymupdf

            with pymupdf.open(str(abs_path)) as doc:
                if doc.page_count <= 0:
                    return None
                p_idx = max(0, min(int(page) - 1, int(doc.page_count) - 1))
                pg = doc.load_page(p_idx)
                scale = max(0.25, min(float(max_px) / max(float(pg.rect.width), 1.0), 3.0))
                pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        except Exception:
            return None

    vips_webp = _decode_via_pyvips_to_webp(
        abs_path, ext_l, max_px, page=page, is_diffraction=diff_flag
    )
    if vips_webp:
        try:
            with Image.open(io.BytesIO(vips_webp)) as im:
                return im.convert("RGB")
        except Exception:
            pass

    if ext_l in (".tif", ".tiff"):
        im_sci = _decode_tiff_scientific_pil(
            abs_path, max_px, page=page, is_diffraction=diff_flag
        )
        if im_sci is not None:
            return im_sci

    if ext_l == ".svg":
        try:
            import pymupdf

            with pymupdf.open(str(abs_path)) as doc:
                pg = doc.load_page(0)
                scale = max(0.25, min(float(max_px) / max(float(pg.rect.width), 1.0), 3.0))
                pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        except Exception:
            pass

    im_cv = _decode_cv2_fallback_pil(abs_path, max_px, is_diffraction=diff_flag)
    if im_cv is not None:
        return im_cv

    return _decode_pillow_fallback_pil(
        abs_path, ext_l, max_px, page=page, is_diffraction=diff_flag
    )


def _render_honest_html_doc_card_to_webp(
    abs_path: Path,
    fname_s: str,
    rel_path: str,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Honest fallback preview card for `.html` files when headless Chromium capture is unavailable.

    Displays ONLY genuine `<title>`, headings (`<h1>..<h3>`), and visible body excerpt from the file.
    NEVER fabricates `3D WEB`, `模拟电镜`, `晶带轴对照`, or `模块 1/2/3` placeholders!
    """
    from .webapp_previews import extract_html_document_outline

    outline = extract_html_document_outline(abs_path)
    title_txt = str(outline.get("title") or "").strip()
    headings = [str(h).strip() for h in (outline.get("headings") or []) if str(h).strip()]
    excerpts = [str(x).strip() for x in (outline.get("excerpt_lines") or []) if str(x).strip()]
    size_bytes = int(outline.get("size_bytes") or 0)
    size_lbl = (
        f"{size_bytes / (1024.0 * 1024.0):.1f} MiB"
        if size_bytes >= 1024 * 1024
        else f"{max(1, size_bytes // 1024)} KiB"
    )

    display_title = title_txt or Path(fname_s).stem
    subtitle_txt = f"HTML 文档 · {size_lbl}"
    rows: list[list[str]] = [["文件名", fname_s[:40]]]
    for h_s in headings[:3]:
        rows.append(["标题", h_s[:40]])
    for ex_s in excerpts[:2]:
        if len(rows) >= 5:
            break
        rows.append(["摘要", ex_s[:42]])
    if len(rows) < 3 and rel_path:
        rows.append(["路径", rel_path.replace("\\", "/")[-40:]])

    return _render_custom_spec_card_to_webp(
        badge_text="HTML",
        badge_rgb=(51, 65, 85),
        title_text=display_title[:34],
        subtitle_text=subtitle_txt[:56],
        rows=rows[:5],
        target_w=target_w,
        dest_path=dest_path,
    )


# Backward-compatible alias (never fabricates `3D WEB / 模拟电镜`)
_render_html_showcase_card_to_webp = _render_honest_html_doc_card_to_webp


def _find_cached_webapp_screenshot(
    conn: sqlite3.Connection,
    file_id: str,
    abs_path: Path,
    file_size: int | None = None,
) -> Path | None:
    """Look up an existing verified non-blank headless browser screenshot for this `.html` file (<1 ms)."""
    from .webapp_previews import is_cached_preview_blank, preview_cache_path

    abs_norm = str(abs_path)
    try:
        rows = conn.execute(
            """
            SELECT id, sha256, size_bytes, preview_path, preview_status
            FROM web_apps
            WHERE file_id = ? OR LOWER(abs_path) = LOWER(?)
            ORDER BY CASE WHEN preview_status = 'ready' THEN 0 ELSE 1 END, preview_updated_at DESC
            LIMIT 4;
            """,
            (file_id, abs_norm),
        ).fetchall()
    except Exception:
        rows = []

    for r in rows:
        if file_size is not None and int(r["size_bytes"] or 0) > 0 and int(r["size_bytes"]) != int(file_size):
            continue
        p_str = str(r["preview_path"] or "")
        if p_str:
            pp = Path(p_str)
            if pp.exists() and pp.stat().st_size > 1024 and not is_cached_preview_blank(pp):
                return pp
        sha = str(r["sha256"] or "")
        if sha:
            cp = preview_cache_path(sha, app_id=str(r["id"] or ""))
            if cp.exists() and cp.stat().st_size > 1024 and not is_cached_preview_blank(cp):
                return cp
    return None


def _render_real_html_thumb_to_webp(
    conn: sqlite3.Connection,
    file_id: str,
    abs_path: Path,
    fname_s: str,
    rel_path: str,
    rtag: str,
    file_size: int | None,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Render a genuine webpage screenshot WebP for any `.html` file (cached screenshot -> bounded Chromium -> honest fallback)."""
    from .webapp_previews import render_html_file_thumbnail_png

    png_src = _find_cached_webapp_screenshot(conn, file_id, abs_path, file_size=file_size)
    if png_src is None:
        png_src = render_html_file_thumbnail_png(
            abs_path,
            cache_key=f"{file_id}:{rtag}",
            title_hint=Path(fname_s).stem,
            timeout_s=10.0,
        )

    if png_src is not None and png_src.exists():
        try:
            with Image.open(str(png_src)) as pim:
                rgb = _to_white_rgb(pim)
                if rgb.width > target_w:
                    nh = max(1, round(rgb.height * target_w / float(max(1, rgb.width))))
                    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                    rgb = rgb.resize((target_w, nh), resample)
                if _save_pil_to_webp(rgb, dest_path, quality=85):
                    return True
        except Exception:
            pass

    return _render_honest_html_doc_card_to_webp(abs_path, fname_s, rel_path, target_w, dest_path)


def ensure_universal_file_thumb(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    width: int = 480,
    page: int = 1,
) -> Path | None:
    """Render & cache a crisp WebP thumbnail for ANY visual/document file across all 78,247 `files` rows!"""
    ensure_atlas_dirs()
    clamped_w = max(64, min(int(width), 2400))
    page_no = max(1, int(page))

    try:
        frow = conn.execute(
            """
            SELECT id, project_id, name, rel_path, abs_path, parent_dir, ext, size_bytes, mtime_ns,
                   is_excluded, source_revision, one_line_abstract
            FROM files
            WHERE id = ?;
            """,
            (file_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        frow = conn.execute(
            """
            SELECT id, project_id, name, rel_path, abs_path, '' AS parent_dir, ext, size_bytes, mtime_ns,
                   is_excluded, NULL AS source_revision, '' AS one_line_abstract
            FROM files
            WHERE id = ?;
            """,
            (file_id,),
        ).fetchone()

    # Cross-ID Fallback (#146): If `file_id` is actually a `media_assets.id` or `ppt_slides.id`, resolve seamlessly!
    if frow is None:
        try:
            m_alt = conn.execute("SELECT file_id FROM media_assets WHERE id = ? LIMIT 1;", (file_id,)).fetchone()
            if m_alt is not None and str(m_alt["file_id"]) != file_id:
                return ensure_universal_file_thumb(conn, str(m_alt["file_id"]), width=clamped_w, page=page_no)
        except sqlite3.OperationalError:
            pass
        try:
            s_alt = conn.execute("SELECT file_id, slide_no FROM ppt_slides WHERE id = ? LIMIT 1;", (file_id,)).fetchone()
            if s_alt is not None and str(s_alt["file_id"]) != file_id:
                s_pg = int(s_alt["slide_no"]) if s_alt["slide_no"] is not None else page_no
                return ensure_universal_file_thumb(conn, str(s_alt["file_id"]), width=clamped_w, page=s_pg)
        except sqlite3.OperationalError:
            pass
        return None

    if int(frow["is_excluded"] or 0) == 1:
        return None

    rel_path = str(frow["rel_path"] or "")
    excluded, _ = is_privacy_excluded(rel_path)
    if excluded:
        return None

    abs_path = Path(str(frow["abs_path"] or ""))
    fname_s = str(frow["name"] or abs_path.name)
    ola_s = str(frow["one_line_abstract"] or "")
    ext_l = normalize_ext(str(frow["ext"] or ""), fname_s)

    is_poscar_f = bool(_RE_POSCAR_THUMB_NAME.match(fname_s))

    # Non-visual document/code/markdown files hit via legacy `/thumb` URL -> render clean document preview card (`200 image/webp`)!
    if not is_poscar_f and ext_l not in UNIVERSAL_THUMB_EXTS and ext_l != ".txt":
        rtag_doc = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
        doc_cache = THUMBS_DIR / f"fdoc{THUMB_CACHE_GEN}_{frow['id']}_{rtag_doc}_w{clamped_w}.webp"
        if doc_cache.exists() and doc_cache.stat().st_size > 0:
            return doc_cache
        lock_d = _get_inflight_lock(doc_cache.name)
        with lock_d:
            if doc_cache.exists() and doc_cache.stat().st_size > 0:
                return doc_cache
            if _render_tabular_or_doc_card_to_webp(abs_path, fname_s, rel_path, ext_l, ola_s, clamped_w, doc_cache):
                return doc_cache
        return None

    # HTML Files (.html, .htm): prefer real cached/headless browser screenshot, NEVER fake `3D WEB / 模拟电镜`!
    if ext_l in (".html", ".htm"):
        if not abs_path.exists() or not abs_path.is_file():
            return None
        rtag_h = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
        html_cache = THUMBS_DIR / f"fhtml{THUMB_CACHE_GEN}_{frow['id']}_{rtag_h}_w{clamped_w}.webp"
        if html_cache.exists() and html_cache.stat().st_size > 0:
            return html_cache
        lock_h = _get_inflight_lock(html_cache.name)
        with lock_h:
            if html_cache.exists() and html_cache.stat().st_size > 0:
                return html_cache
            fsize_i = int(frow["size_bytes"]) if frow["size_bytes"] is not None else None
            if _render_real_html_thumb_to_webp(
                conn,
                str(frow["id"]),
                abs_path,
                fname_s,
                rel_path,
                rtag_h,
                fsize_i,
                clamped_w,
                html_cache,
            ):
                return html_cache
        return None

    # Multi-Sheet Spreadsheets (.xlsx, .xls, .ods) with `?page=1..K` worksheet selection!
    if ext_l in (".xlsx", ".xls", ".ods"):
        if not abs_path.exists() or not abs_path.is_file():
            return None
        rtag_xl = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
        xl_cache = THUMBS_DIR / f"fcurve{THUMB_CACHE_GEN}_{frow['id']}_{rtag_xl}_p{page_no}_w{clamped_w}.webp"
        if xl_cache.exists() and xl_cache.stat().st_size > 0:
            return xl_cache
        lock_xl = _get_inflight_lock(xl_cache.name)
        with lock_xl:
            if xl_cache.exists() and xl_cache.stat().st_size > 0:
                return xl_cache
            sheets = extract_spreadsheet_sheets_preview(abs_path, ext_l)
            if sheets:
                if page_no > len(sheets) and page_no > 1:
                    return None
                sh = sheets[min(page_no, len(sheets)) - 1]
                sh_badge = f"{ext_l.lstrip('.').upper()} {min(page_no, len(sheets))}/{len(sheets)}"
                if _render_custom_spec_card_to_webp(
                    badge_text=sh_badge,
                    badge_rgb=(5, 150, 105),
                    title_text=Path(fname_s).stem,
                    subtitle_text=f"工作表 #{min(page_no, len(sheets))}：{sh['name']}",
                    headers=sh["headers"] or ["工作表内容"],
                    rows=sh["rows"] or [["(当前工作表无预览单元格，请切换其他工作表)"]],
                    target_w=clamped_w,
                    dest_path=xl_cache,
                ):
                    return xl_cache
            elif _render_tabular_or_doc_card_to_webp(abs_path, fname_s, rel_path, ext_l, ola_s, clamped_w, xl_cache):
                return xl_cache
        return None

    # Tabular / Curve Datasets (.csv, .tsv, .dat, .xy, .x_y, .prn, .jdx, spectrum .txt):
    if ext_l in (".csv", ".tsv", ".dat", ".xy", ".x_y", ".prn", ".jdx", ".txt"):
        rtag_c = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
        curve_cache = THUMBS_DIR / f"fcurve{THUMB_CACHE_GEN}_{frow['id']}_{rtag_c}_w{clamped_w}.webp"
        if curve_cache.exists() and curve_cache.stat().st_size > 0:
            return curve_cache

        pdir = str(frow["parent_dir"] or "") or (
            rel_path.replace("\\", "/").rsplit("/", 1)[0] if "/" in rel_path.replace("\\", "/") else ""
        )
        paired_row = find_paired_plot_file_row(
            conn,
            file_id=str(frow["id"]),
            project_id=str(frow["project_id"]) if frow["project_id"] else None,
            name=fname_s,
            rel_path=rel_path,
            parent_dir=pdir,
        )
        if paired_row is not None and str(paired_row["id"]) != str(frow["id"]):
            paired_thumb = ensure_universal_file_thumb(
                conn, str(paired_row["id"]), width=clamped_w, page=1
            )
            if paired_thumb is not None and paired_thumb.exists():
                try:
                    _atomic_write_bytes(paired_thumb.read_bytes(), curve_cache)
                    return curve_cache
                except Exception:
                    return paired_thumb

        if not abs_path.exists() or not abs_path.is_file():
            return None
        lock_c = _get_inflight_lock(curve_cache.name)
        with lock_c:
            if curve_cache.exists() and curve_cache.stat().st_size > 0:
                return curve_cache
            if _render_csv_curve_to_webp(abs_path, rel_path, clamped_w, curve_cache):
                return curve_cache
            if _render_tabular_or_doc_card_to_webp(abs_path, fname_s, rel_path, ext_l, ola_s, clamped_w, curve_cache):
                return curve_cache
        return None

    if ext_l == ".pptx":
        from .media_indexer import ensure_slide_page_thumb

        # Strict bounds guard: return None (404) when page_no exceeds real slide count so 1..N rails never show ghost slides
        known_slides = get_document_page_count(conn, file_id, abs_path, ext_l)
        if known_slides is not None and known_slides > 0 and page_no > known_slides:
            return None

        target_h = max(90, round(clamped_w * 202.0 / 360.0))
        if clamped_w == 360:
            return ensure_slide_page_thumb(conn, file_id, page_no, width=360, height=202)
        rtag_ppt = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
        ppt_custom = THUMBS_DIR / f"fthumb{THUMB_CACHE_GEN}_{file_id}_{rtag_ppt}_p{page_no}_w{clamped_w}.webp"
        if ppt_custom.exists() and ppt_custom.stat().st_size > 0:
            return ppt_custom
        base_slide = ensure_slide_page_thumb(
            conn, file_id, page_no, width=max(360, clamped_w), height=max(202, target_h)
        )
        if base_slide and base_slide.exists():
            if clamped_w <= 400:
                return base_slide
            try:
                with Image.open(str(base_slide)) as sim:
                    if _save_pil_to_webp(sim, ppt_custom, quality=84):
                        return ppt_custom
            except Exception:
                pass
            return base_slide
        return None

    if not abs_path.exists() or not abs_path.is_file():
        return None

    rtag = _make_rev_tag(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
    eff_page = page_no if ext_l in PAGINATED_THUMB_EXTS else 1
    cache_path = THUMBS_DIR / f"fthumb{THUMB_CACHE_GEN}_{file_id}_{rtag}_p{eff_page}_w{clamped_w}.webp"
    if cache_path.exists() and cache_path.stat().st_size > 0:
        return cache_path

    lock = _get_inflight_lock(cache_path.name)
    with lock:
        if cache_path.exists() and cache_path.stat().st_size > 0:
            return cache_path

        if ext_l == ".pdf":
            if _render_pdf_page_to_webp(abs_path, clamped_w, eff_page, cache_path):
                return cache_path
            return None

        if ext_l in OFFICE_PAGED_DOC_EXTS:
            pdf_proxy = ensure_office_doc_pdf_proxy(abs_path, file_id=file_id, rtag=rtag)
            if pdf_proxy is not None and _render_pdf_page_to_webp(pdf_proxy, clamped_w, eff_page, cache_path):
                return cache_path
            return None

        if ext_l == ".ppt":
            if _render_legacy_ppt_to_webp(conn, file_id, abs_path, fname_s, eff_page, clamped_w, cache_path):
                return cache_path
            return None

        if ext_l == ".mph":
            mph_png, mph_meta = extract_mph_summary_and_image(abs_path)
            if mph_png:
                try:
                    with Image.open(io.BytesIO(mph_png)) as mim:
                        rgb = _to_white_rgb(mim)
                        if rgb.width > clamped_w:
                            nh = max(1, round(rgb.height * clamped_w / float(rgb.width)))
                            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                            rgb = rgb.resize((clamped_w, nh), resample)
                        if _save_pil_to_webp(rgb, cache_path, quality=85):
                            return cache_path
                except Exception:
                    pass
            rows_m = [
                ["仿真内核", mph_meta.get("comsolVersion") or mph_meta.get("version") or "COMSOL Multiphysics"],
                ["求解状态", mph_meta.get("nodeType") or "多物理场模型"],
                ["求解耗时", mph_meta.get("lastComputationTime") or "—"],
                ["二进制网格流", f"{mph_meta.get('mesh_bins', 0)} 个 .mphbin 组件"],
                ["文件体积", f"{abs_path.stat().st_size / (1024*1024):.2f} MiB"],
            ]
            if _render_custom_spec_card_to_webp(
                badge_text="COMSOL",
                badge_rgb=(37, 99, 235),
                title_text=mph_meta.get("title") or Path(fname_s).stem,
                subtitle_text=mph_meta.get("description") or fname_s[:52],
                headers=["模型参数", "求解器记录"],
                rows=rows_m,
                target_w=clamped_w,
                dest_path=cache_path,
            ):
                return cache_path
            return None

        if ext_l in (".opju", ".oggu", ".opj"):
            op_pngs, op_books = extract_origin_previews_and_meta(abs_path)
            if op_pngs:
                if eff_page > len(op_pngs) and eff_page > 1:
                    return None
                raw_op = op_pngs[min(eff_page, len(op_pngs)) - 1]
                try:
                    from PIL import ImageFilter

                    with Image.open(io.BytesIO(raw_op)) as oim:
                        rgb = _to_white_rgb(oim)
                        nh = max(1, round(rgb.height * clamped_w / float(max(1, rgb.width))))
                        resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                        rgb = rgb.resize((clamped_w, nh), resample)
                        if oim.width < clamped_w:
                            rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.0, percent=110, threshold=2))
                        if _save_pil_to_webp(rgb, cache_path, quality=85):
                            return cache_path
                except Exception:
                    pass
            if _render_custom_spec_card_to_webp(
                badge_text=ext_l.lstrip(".").upper(),
                badge_rgb=(234, 88, 12),
                title_text=Path(fname_s).stem,
                subtitle_text="OriginLab 科研绘图与数据拟合项目",
                headers=["工作簿 / 图窗对象", "状态"] if op_books else None,
                rows=[[b, "Origin 对象"] for b in op_books[:5]] or [["文件名", fname_s]],
                target_w=clamped_w,
                dest_path=cache_path,
            ):
                return cache_path
            return None

        if ext_l == ".oipx":
            oipx_im, oipx_info = extract_oipx_summary_and_image(abs_path)
            if oipx_im is not None:
                nh = max(1, round(oipx_im.height * clamped_w / float(max(1, oipx_im.width))))
                resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                if _save_pil_to_webp(oipx_im.resize((clamped_w, nh), resample), cache_path, quality=84):
                    return cache_path
            els_s = ", ".join(oipx_info.get("elements") or []) or "多元素定量谱"
            smps_s = ", ".join(oipx_info.get("samples") or []) or Path(fname_s).stem
            if _render_custom_spec_card_to_webp(
                badge_text="AZtec EDS",
                badge_rgb=(124, 58, 237),
                title_text=Path(fname_s).stem,
                subtitle_text=f"样品: {smps_s}",
                headers=["AZtec 表征统计", "数值"],
                rows=[
                    ["电镜视场图像", f"{oipx_info.get('electron_images', 0)} 幅"],
                    ["EDS 能谱采集数", f"{oipx_info.get('edx_spectra', 0)} 条"],
                    ["检出特征元素", els_s[:34]],
                    ["数据库表数量", f"{len(oipx_info.get('tables') or [])} 张 SQLite 表"],
                ],
                target_w=clamped_w,
                dest_path=cache_path,
            ):
                return cache_path
            return None

        if ext_l == ".ipynb":
            nb_figs, nb_meta = extract_ipynb_figures_and_outline(abs_path)
            if nb_figs:
                if eff_page > len(nb_figs) and eff_page > 1:
                    return None
                raw_fg = nb_figs[min(eff_page, len(nb_figs)) - 1]
                try:
                    with Image.open(io.BytesIO(raw_fg)) as nim:
                        rgb = _to_white_rgb(nim)
                        if rgb.width > clamped_w:
                            nh = max(1, round(rgb.height * clamped_w / float(rgb.width)))
                            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                            rgb = rgb.resize((clamped_w, nh), resample)
                        if _save_pil_to_webp(rgb, cache_path, quality=85):
                            return cache_path
                except Exception:
                    pass
            nb_rows = [[f"§ {h}"] for h in (nb_meta.get("headings") or [])[:4]] or [
                [c] for c in (nb_meta.get("code_samples") or [])[:4]
            ] or [["Cells", f"{nb_meta.get('code_cells', 0)} code · {nb_meta.get('md_cells', 0)} markdown"]]
            if _render_custom_spec_card_to_webp(
                badge_text="JUPYTER",
                badge_rgb=(234, 88, 12),
                title_text=Path(fname_s).stem,
                subtitle_text=f"{nb_meta.get('code_cells', 0)} 个代码单元 · {nb_meta.get('md_cells', 0)} 个文档单元",
                rows=nb_rows,
                target_w=clamped_w,
                dest_path=cache_path,
            ):
                return cache_path
            return None

        if ext_l in (".xrdml", ".raw"):
            if _render_xrdml_or_raw_to_webp(abs_path, fname_s, ext_l, clamped_w, cache_path):
                return cache_path
            return None

        if ext_l == ".lut":
            if _render_lut_colorbar_to_webp(abs_path, fname_s, clamped_w, cache_path):
                return cache_path
            return None

        if ext_l in (".mp4", ".avi"):
            if _render_video_frame_to_webp(abs_path, fname_s, clamped_w, cache_path):
                return cache_path
            if _render_custom_spec_card_to_webp(
                badge_text=ext_l.lstrip(".").upper(),
                badge_rgb=(225, 29, 72),
                title_text=Path(fname_s).stem,
                subtitle_text=f"实验视频媒体 · {abs_path.stat().st_size / (1024*1024):.2f} MiB",
                rows=[["文件名", fname_s]],
                target_w=clamped_w,
                dest_path=cache_path,
            ):
                return cache_path
            return None

        if ext_l in (".npy", ".npz"):
            if _render_npy_npz_to_webp(abs_path, fname_s, ext_l, clamped_w, cache_path):
                return cache_path
            return None

        if is_poscar_f or ext_l in (".vasp", ".poscar", ".cif", ".xyz", ".extxyz"):
            if _render_crystal_to_webp(abs_path, fname_s, ext_l, clamped_w, cache_path):
                return cache_path
            return None

        if ext_l in (".stl", ".dxf"):
            if _render_stl_or_dxf_to_webp(abs_path, fname_s, ext_l, clamped_w, cache_path):
                return cache_path
            return None

        if ext_l in (".svg", ".emf", ".wmf"):
            if _render_svg_to_webp(abs_path, clamped_w, cache_path):
                return cache_path
            if ext_l == ".svg":
                return None

        is_diff = bool(_RE_DIFFRACTION_NAME.search(abs_path.name))
        sel_stream: str | None = None
        modality = "other"
        try:
            mrow = conn.execute(
                """
                SELECT modality, instrument_meta_json, selected_stream_path
                FROM media_assets
                WHERE file_id = ?
                LIMIT 1;
                """,
                (file_id,),
            ).fetchone()
            if mrow is not None:
                modality = str(mrow["modality"] or "other")
                sel_stream = str(mrow["selected_stream_path"] or "") or None
                meta_obj = json.loads(mrow["instrument_meta_json"] or "{}")
                if isinstance(meta_obj, dict):
                    if meta_obj.get("is_diffraction"):
                        is_diff = True
                    if not sel_stream and meta_obj.get("selected_stream_path"):
                        sel_stream = str(meta_obj["selected_stream_path"])
        except Exception:
            pass

        if ext_l in (".emd", ".h5oina"):
            from .media_indexer import _load_safe_pil_preview

            im_h5 = _load_safe_pil_preview(
                abs_path,
                ext_l,
                max_px=clamped_w,
                modality=modality,
                is_diffraction=is_diff,
                selected_stream_path=sel_stream,
            )
            if im_h5 is not None and _save_pil_to_webp(im_h5, cache_path, quality=82):
                return cache_path
            return None

        vips_webp = _decode_via_pyvips_to_webp(
            abs_path, ext_l, clamped_w, page=eff_page, is_diffraction=is_diff
        )
        if vips_webp and _atomic_write_bytes(vips_webp, cache_path):
            return cache_path

        if ext_l in (".tif", ".tiff"):
            im_tiff = _decode_tiff_scientific_pil(
                abs_path, clamped_w, page=eff_page, is_diffraction=is_diff
            )
            if im_tiff is not None and _save_pil_to_webp(im_tiff, cache_path, quality=82):
                return cache_path

        im_cv = _decode_cv2_fallback_pil(abs_path, clamped_w, is_diffraction=is_diff)
        if im_cv is not None and _save_pil_to_webp(im_cv, cache_path, quality=82):
            return cache_path

        im_pil = _decode_pillow_fallback_pil(
            abs_path, ext_l, clamped_w, page=eff_page, is_diffraction=is_diff
        )
        if im_pil is not None and _save_pil_to_webp(im_pil, cache_path, quality=82):
            return cache_path

        # Final resilient card fallback for `.psd` / `.emf` / `.wmf` / `.jip` containers so `/thumb` never 404s
        if ext_l in (".psd", ".emf", ".wmf", ".jip") and _render_tabular_or_doc_card_to_webp(
            abs_path, fname_s, rel_path, ext_l, ola_s, clamped_w, cache_path
        ):
            return cache_path

    return None


def _render_csv_curve_to_webp(
    abs_path: Path,
    rel_path: str,
    target_w: int,
    dest_path: Path,
) -> bool:
    """Render a 2x-supersampled anti-aliased scientific $(x, y)$ curve preview WebP directly from CSV/DAT/XY/PRN/JDX."""
    parsed = _parse_numeric_curve_from_file(abs_path)
    if parsed is None:
        return False
    xs, ys1, ys2, x_lbl, y1_lbl, y2_lbl = parsed
    _, spec_lbl, _ = infer_dataset_specimen_and_params(rel_path, abs_path.name, abs_path.suffix.lower())
    return _render_xy_series_to_webp(
        xs, ys1, ys2, x_lbl, y1_lbl, y2_lbl, f"{spec_lbl} · {abs_path.stem}", target_w, dest_path
    )

_BOILERPLATE_SUMMARY_PATTERNS: tuple[str, ...] = (
    "(已索引，点击展开文本预览)",
    "已索引，点击展开文本预览",
    "présentation powerpoint",
    "presentation powerpoint",
    "general information and instructions",
    "microsoft word -",
    "数据表（",
    "数据表 (",
    "csv table columns:",
    "workbook (",
    "legacy excel workbook:",
)
_RE_MOJIBAKE = re.compile(r"(?:[À-ÿ]{3,}|Ã¤|Ã¥|Ã¶|Â£|â€)")
_RE_COL_RANGE_SPAM = re.compile(r"\b[A-Za-z0-9_]+\s*=\s*\[[-+0-9.eE]+,\s*[-+0-9.eE]+\]")


def infer_dataset_specimen_and_params(
    rel_path: str, name: str, ext_l: str = "", *, project_id: str | None = None
) -> tuple[str, str, str]:
    """Infer `(suite_kind, specimen_label, params_label)` via unified `artifact_families.infer_dataset_suite_info`."""
    return infer_dataset_suite_info(rel_path, name, ext_l, project_id=project_id)


def _row_val(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        return obj[key] if key in obj.keys() else default
    except Exception:
        return default


def infer_file_role_and_summary(row: Any) -> tuple[str, str, str]:
    """Return `(deliverable_role, role_badge, human_summary)` seamlessly before & after DB re-curation."""
    name = str(_row_val(row, "name") or _row_val(row, "title") or "").strip()
    name_l = name.lower()
    rel_path = str(_row_val(row, "rel_path") or "").replace("\\", "/")
    rel_l = "/" + rel_path.lower().strip("/") + "/"
    ext_l = normalize_ext(str(_row_val(row, "ext") or ""), name)
    archetype = str(_row_val(row, "archetype") or "").lower()
    vtier = str(_row_val(row, "verification_tier") or "").lower()
    origin = str(_row_val(row, "origin") or "").lower()
    adopt = str(_row_val(row, "adoption_state") or "").lower()
    review = str(_row_val(row, "review_state") or "").lower()
    vstate = str(_row_val(row, "version_state") or "").lower()
    is_canon = bool(int(_row_val(row, "is_canonical") or 0))
    is_reg = bool(int(_row_val(row, "is_regenerable") or 0))
    size_b = int(_row_val(row, "size_bytes") or 0)

    meta_raw = _row_val(row, "metadata")
    if meta_raw is None:
        meta_raw = _row_val(row, "metadata_json")
    meta_dict: dict[str, Any] = {}
    if isinstance(meta_raw, dict):
        meta_dict = meta_raw
    elif isinstance(meta_raw, str) and meta_raw.strip().startswith("{"):
        try:
            parsed_m = json.loads(meta_raw)
            if isinstance(parsed_m, dict):
                meta_dict = parsed_m
        except Exception:
            meta_dict = {}

    from .taxonomy import get_taxonomy_rules

    tax_rules = get_taxonomy_rules()
    sub_basenames = {str(x).lower() for x in (tax_rules.get("submitted_final_basenames") or ()) if x}
    landmark_base = {
        str(k).lower(): str(v)
        for k, v in (tax_rules.get("landmark_basename_summaries") or {}).items()
        if isinstance(k, str) and isinstance(v, str)
    }

    hyg = classify_artifact_hygiene(
        rel_path,
        name,
        ext_l,
        archetype=archetype,
        verification_tier=vtier,
        origin=origin,
        review_state=review,
        adoption_state=adopt,
        is_regenerable=is_reg,
        size_bytes=size_b,
        metadata=meta_dict,
    )

    # Explicit role override takes precedence; non-destructive `hidden_from_kr` never forces `ai_process_junk`
    role = str(meta_dict.get("role_override") or meta_dict.get("deliverable_role") or "").strip()
    if adopt == "rejected_noise" or (review == "rejected" and adopt not in ("hidden_from_kr", "withdrawn")):
        role = "ai_process_junk"
    elif hyg.is_vendored:
        role = "vendored_env"
    elif hyg.tier == "ai_process_junk" and role not in ("submitted_final",):
        role = "ai_process_junk"
    elif ext_l == ".pdf" and name_l.endswith("_one_page_report.pdf"):
        role = "core_deliverable"

    if role not in ROLE_BADGE_MAP:
        if hyg.is_vendored:
            role = "vendored_env"
        elif adopt in ("submitted", "published") or name_l in sub_basenames:
            role = "submitted_final"
        elif vstate in ("historical", "duplicate") or vtier == "superseded" or hyg.is_copy_or_conflict:
            role = "version_history"
        elif hyg.tier == "ai_process_junk":
            role = "ai_process_junk"
        elif name_l in ("readme.md", "readme.txt", "agents.md", "runbook.md") or name_l.startswith("readme_"):
            role = "workspace_guide"
        elif (
            archetype == "plot_figure"
            or any(
                p in rel_l
                for p in (
                    "/publication_figures/",
                    "/发表整理/figures/",
                    "/writing/图片/",
                )
            )
        ) and ext_l in (".tif", ".tiff", ".png", ".svg", ".pdf", ".jpg", ".jpeg"):
            role = "curated_figure"
        elif (
            origin == "instrument"
            or archetype == "micrograph_raw"
            or ext_l in (".emd", ".h5oina", ".dm3", ".dm4", ".dm5", ".oipx", ".raw")
            or (
                ext_l in (".tif", ".tiff", ".bmp", ".jpg", ".jpeg", ".png", ".dat", ".csv")
                and any(
                    m in rel_l
                    for m in (
                        "/sem/",
                        "/fib, tem/",
                        "/tem ",
                        "/tem/",
                        "/晶相显微镜/",
                        "/ebsd/",
                        "/eds",
                        "/diffusion/ep",
                    )
                )
            )
        ):
            role = "raw_experimental"
        elif (
            origin == "simulation"
            or archetype == "sim_output"
            or ext_l in (".lammpstrj", ".vtk", ".vtu", ".npz", ".npy", ".mph", ".rst")
            or (ext_l in (".csv", ".dat", ".log") and not is_canon)
        ):
            role = "raw_simulation"
        elif vtier == "ai_draft" or origin == "agent" or archetype == "ai_dump":
            role = "ai_process_junk" if (size_b > 0 and size_b < 380) else "ai_useful_draft"
        elif vtier == "reference" or archetype == "reference_doc" or (origin == "external" and ext_l == ".pdf"):
            role = "reference_literature"
        elif ext_l in (".py", ".m", ".mlx", ".cpp", ".ts", ".tsx", ".mjs") and is_canon:
            role = "master_code"
        elif is_canon or review == "verified" or adopt in ("adopted", "hidden_from_kr"):
            role = "core_deliverable"
        else:
            role = "ai_useful_draft" if ext_l in (".md", ".txt", ".docx") else "core_deliverable"

    badge = ROLE_BADGE_MAP.get(role, "核心成果文档")

    raw_abs = str(
        _row_val(row, "human_summary")
        or _row_val(row, "one_line_abstract")
        or _row_val(row, "abstract")
        or ""
    ).strip()

    needs_synth = (
        not raw_abs
        or len(raw_abs) < 4
        or any(bp in raw_abs.lower() for bp in _BOILERPLATE_SUMMARY_PATTERNS)
        or bool(_RE_MOJIBAKE.search(raw_abs))
        or bool(_RE_COL_RANGE_SPAM.search(raw_abs))
        or raw_abs.lower() == name_l
        or raw_abs.lower() == Path(name).stem.lower()
    )

    if not needs_synth:
        human_summary = raw_abs
    elif ext_l in (".csv", ".tsv", ".dat", ".xlsx", ".xls", ".raw", ".jip") and role not in ("vendored_env", "ai_process_junk"):
        _, spec_lbl, param_lbl = infer_dataset_specimen_and_params(rel_path, name, ext_l)
        human_summary = f"{spec_lbl} · {param_lbl}"
    else:
        parent_seg = Path(rel_path).parent.name if rel_path else ""
        stem = Path(name).stem if name else "未命名文件"
        if name_l in landmark_base:
            human_summary = landmark_base[name_l]
        elif role == "vendored_env":
            human_summary = f"第三方开源库或运行环境依赖文件（{parent_seg or ext_l or 'env'}），非项目核心产出文档"
        elif role == "ai_process_junk":
            human_summary = "纯 AI 过程垃圾：对话或构建中途生成的临时测试废稿，已被后续版本替代，无需点开"
        elif role == "workspace_guide":
            human_summary = f"工作目录说明 README：说明「{parent_seg or stem}」目录结构、脚本入口与数据对应关系"
        elif role == "curated_figure":
            human_summary = f"科研成果排版图表（{ext_l.lstrip('.').upper()}）：{stem}（所属目录：{parent_seg}）"
        elif role == "raw_experimental":
            human_summary = f"实验与显微表征原始采集数据（{ext_l.lstrip('.').upper()}）：{stem}（{parent_seg}）"
        elif role == "raw_simulation":
            human_summary = f"数值模拟与计算输出数据文件（{ext_l.lstrip('.').upper()}）：{stem}（{parent_seg}）"
        elif role == "reference_literature":
            human_summary = f"外部参考学术文献/资料（{ext_l.lstrip('.').upper()}）：{stem}"
        elif role == "version_history":
            human_summary = f"历史迭代旧版/备份文件：{stem}（同目录已有更新定稿）"
        elif role == "ai_useful_draft":
            human_summary = f"AI 辅助整理的方案/分析草稿（{ext_l.lstrip('.').upper()}）：{stem}"
        elif role == "master_code":
            human_summary = f"主线科研计算与数据处理脚本（{ext_l.lstrip('.').upper()}）：{stem}"
        else:
            human_summary = f"课题核心科研文档（{ext_l.lstrip('.').upper() or 'DOC'}）：{stem}"

    return role, badge, human_summary[:240]
