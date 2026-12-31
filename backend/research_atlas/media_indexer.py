"""Four-layer multimodal scientific indexer (M1 metadata, M2 OCR, M3 dHash inheritance, M4 embeddings)."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import sqlite3
import struct
import threading
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFile, ImageFont

warnings.filterwarnings("ignore", category=UserWarning, module="PIL")
logging.getLogger("tifffile").setLevel(logging.ERROR)

from . import config as _cfg
from .config import (
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_THUMB_MAX_PX,
    IMAGE_EXTS,
    MAX_THUMBNAIL_PIXELS,
    MICROSCOPY_RAW_EXTS,
    SYNC_CONFLICT_MARKER,
    THUMBS_DIR,
    detect_soffice_path,
    ensure_atlas_dirs,
    is_privacy_excluded,
    load_settings,
)
from .extractors import (
    clean_inline_text,
    clean_slide_caption,
    clean_text,
    compute_dhash_from_pil,
    extract_docx_embedded_media,
    extract_pptx_slide_embedded_image_bytes,
    extract_pptx_slides,
    hamming_distance_hex,
    tokenize_bilingual,
)
from .schema import (
    ensure_migrations,
    ensure_vec_table,
    make_stable_id,
    upsert_search_doc,
    utc_now_iso,
)

from .thumb_engine import (
    UNIVERSAL_MAX_IMAGE_PIXELS,
    ensure_universal_file_thumb,
    render_image_preview_pil,
)

ImageFile.LOAD_TRUNCATED_IMAGES = True
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
Image.MAX_IMAGE_PIXELS = max(int(MAX_THUMBNAIL_PIXELS), UNIVERSAL_MAX_IMAGE_PIXELS)

# ---------------------------------------------------------------------------
# Noise & priority heuristics grounded in folder-audit.md §5
# ---------------------------------------------------------------------------

_SPAM_PATH_MARKERS: tuple[str, ...] = (
    "/.codex-build/",
    "/figures/v2/",
    "/qa_audit",
    "/docx_render_check/",
    "/.tmp_pdfium/",
    "/.mse-plot/",
    "/.chart-data-",
    "/.dsh-vision-router/",
    "/.codex_v19_merge_work/",
    "/ch4_work/",
    "/seminar/参考/writing/",
    "/exports/",
    "/_tmp",
)

_HIGH_VALUE_FIG_MARKERS: tuple[str, ...] = (
    "/publication_figures/",
    "/writing/图片/",
    "/发表整理/figures/",
    "/金相显微镜/",
    "/fib, tem/",
    "/sem/",
    "/solidworks/",
    "/hv/",
    "/output/pdf/",
)

_RE_MAG_SCI = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([kKmM]?)\s*[xX×](?![A-Za-z0-9])"
)
_RE_MAG_FILENAME = _RE_MAG_SCI
_RE_UNIT_SCALE = re.compile(r"unit\s*=\s*([^\s\n]+)", re.IGNORECASE)


def parse_magnification_value(text: str | None) -> float | None:
    """Parse scientific-notation (`1.0581e+06X`) and SI-prefixed (`1.06 Mx`, `2.5 kx`, `18000 x`) magnifications."""
    if not text:
        return None
    for m in _RE_MAG_SCI.finditer(str(text)):
        try:
            v = float(m.group(1))
            prefix = (m.group(2) or "").lower()
            if prefix == "m":
                v *= 1_000_000.0
            elif prefix == "k":
                v *= 1_000.0
            if math.isfinite(v) and 1.0 <= v <= 50_000_000.0:
                return v
        except Exception:
            continue
    return None


def format_magnification_storage(val: float) -> str:
    """Clean canonical magnification string for DB storage (never `1.0581e+06X` or `5472.49X`)."""
    if val >= 100.0:
        return f"{int(round(val))}X"
    r = round(val, 1)
    return f"{int(r)}X" if r == int(r) else f"{r:g}X"


def format_magnification_label(val: float) -> str:
    """Human-readable microscopy magnification label (`1.06 Mx`, `18,000×`, `5,472×`, `10×`)."""
    if val >= 1_000_000.0:
        return f"{val / 1_000_000.0:.2f} Mx"
    if val >= 100.0:
        return f"{int(round(val)):,}×"
    r = round(val, 1)
    return f"{int(r)}×" if r == int(r) else f"{r:g}×"


def _atomic_save_pil(im: Image.Image, dest_path: Path, **save_kwargs: Any) -> bool:
    """Atomically write PIL image via a thread-unique temp file + `os.replace` so concurrent readers never see truncated WebPs."""
    tmp_path = dest_path.with_name(f".{dest_path.stem}.{os.getpid()}.{threading.get_ident()}.tmp{dest_path.suffix}")
    try:
        im.save(str(tmp_path), **save_kwargs)
        os.replace(str(tmp_path), str(dest_path))
        return True
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False

_RAPID_OCR_INSTANCE: Any = None
_RAPID_OCR_TRIED = False


def _is_media_spam_path(rel_path: str) -> bool:
    norm = "/" + rel_path.replace("\\", "/").strip("/").lower() + "/"
    if SYNC_CONFLICT_MARKER in norm:
        return True
    for marker in _SPAM_PATH_MARKERS:
        if marker in norm:
            return True
    return False


def _infer_media_modality(
    rel_path: str,
    ext: str,
    instrument_meta: dict[str, Any] | None = None,
) -> str:
    norm = rel_path.replace("\\", "/").lower()
    ext_l = ext.lower()
    meta = instrument_meta or {}

    if ext_l in (".emd", ".dm5", ".dm4", ".dm3"):
        return "tem"
    if ext_l == ".h5oina":
        return "ebsd"
    if ext_l == ".oipx":
        return "sem"

    # Trust explicit parsed instrument metadata first
    vendor = str(meta.get("instrument_vendor") or "").lower()
    model = str(meta.get("instrument_model") or "").lower()
    if "zeiss" in vendor or "geminisem" in model:
        return "sem"
    if "helios" in model or "dualbeam" in model or "fib" in model:
        return "fib"
    if "talos" in model or "ceta" in str(meta.get("detector") or "").lower():
        return "tem"
    if "oxford" in vendor and meta.get("phases"):
        return "ebsd"

    # Fall back to path & filename cues
    if any(tok in norm for tok in ("ebsd", "ipf", "h5oina", "band contrast")):
        return "ebsd"
    if "fib" in norm and ("tem" not in Path(norm).name):
        return "fib"
    if any(tok in norm for tok in ("/tem ", "/tem/", "tem分析", "ceta", "haadf", "stem")):
        return "tem"
    if any(tok in norm for tok in ("/sem/", "sem-eds", "electron image", "eds")):
        return "sem"
    if any(tok in norm for tok in ("晶相显微镜", "金相显微镜", "olympus", "etching", "grain_method")):
        return "om"
    if any(tok in norm for tok in ("solidworks", "/cad/", "fixture")):
        return "cad"
    if ext_l in (".svg", ".emf") or any(tok in norm for tok in ("publication_figures", "/图片/", "/figures/")):
        return "figure"
    return "plot"


# ---------------------------------------------------------------------------
# M1: Native scientific instrument metadata parsers (TIFF / EMD / H5OINA)
# ---------------------------------------------------------------------------


_PIXEL_SIZE_MIN_NM = 0.001
_PIXEL_SIZE_MAX_NM = 5_000_000.0
_RECIPROCAL_UNITS: frozenset[str] = frozenset(
    {"1/m", "1/nm", "1/um", "1/µm", "1/μm", "m^-1", "nm^-1", "um^-1", "m-1", "nm-1", "rad", "mrad", "1/a", "1/å"}
)
_RE_CAMERA_LEN_NAME = re.compile(r"(?:^|[\s_\-])(\d+(?:\.\d+)?)\s*mm\s*(?:ceta|camera|cl|saed|dp|tem)?\b", re.IGNORECASE)
_RE_DIFFRACTION_NAME = re.compile(r"(?:\bSAED\b|\bDP\b|\bFFT\b|diffract|\b330\s*mm\b|\b\d{2,4}\s*mm\s*ceta\b)", re.IGNORECASE)
_RE_DUP_WORD = re.compile(r"\b([A-Za-z][A-Za-z0-9\-]{1,24})(?:\s+\1\b)+", re.IGNORECASE)


def _infer_coordinate_space(
    modality: str,
    name: str,
    rel_path: str = "",
    *,
    is_diffraction: bool = False,
    signal_code: str | None = None,
) -> str:
    """Classify a media asset's physical coordinate space: real_space | reciprocal_space | spectrum_map | unknown."""
    if is_diffraction or signal_code == "saed" or _RE_DIFFRACTION_NAME.search(name or ""):
        return "reciprocal_space"
    if signal_code == "eds":
        return "spectrum_map"
    mod_l = (modality or "other").lower()
    rel_l = (rel_path or "").replace("\\", "/").lower()
    if mod_l in ("tem", "sem", "fib", "ebsd") and ("/eds data/" in rel_l or "colormix" in (name or "").lower()):
        return "spectrum_map"
    if signal_code in ("haadf", "bf_df", "sem", "ebsd", "om", "overlay") or mod_l in ("tem", "sem", "fib", "om", "ebsd"):
        return "real_space"
    return "unknown"


def _make_file_revision(size_bytes: Any, mtime_ns: Any, source_revision: Any = None) -> str:
    rev = str(source_revision or "").strip()
    if rev:
        return rev
    return f"{int(size_bytes or 0)}:{int(mtime_ns or 0)}"


def _rev_cache_tag(rev: str) -> str:
    return hashlib.sha1((rev or "0:0").encode("utf-8", errors="ignore")).hexdigest()[:10]


def get_slide_preview_quality(
    file_id: str,
    slide_no: int,
    rev: str,
    *,
    db_quality: str | None = None,
    abs_path: Path | None = None,
) -> str:
    """Determine honest slide thumbnail quality: rendered | reconstructed | unavailable."""
    rtag = _rev_cache_tag(rev)
    ren_p = THUMBS_DIR / f"slide_rendered_{file_id}_{rtag}_{int(slide_no)}.webp"
    if ren_p.exists() and ren_p.stat().st_size > 0:
        return "rendered"
    # Legacy LibreOffice cache counts as rendered ONLY when its .lo_ok marker exists and is newer than source file
    leg_marker = THUMBS_DIR / f"slide_page_{file_id}.lo_ok"
    leg_p = THUMBS_DIR / f"slide_page_{file_id}_{int(slide_no)}.webp"
    if leg_marker.exists() and leg_p.exists() and leg_p.stat().st_size > 0:
        stale = False
        if abs_path is not None and abs_path.exists():
            try:
                stale = abs_path.stat().st_mtime > (leg_marker.stat().st_mtime + 2.0)
            except OSError:
                stale = False
        if not stale:
            return "rendered"
    rec_p = THUMBS_DIR / f"slide_reconstructed_{file_id}_{rtag}_{int(slide_no)}.webp"
    if rec_p.exists() and rec_p.stat().st_size > 0:
        return "reconstructed"
    if db_quality in ("rendered", "reconstructed"):
        if db_quality == "rendered":
            return "reconstructed" if (abs_path is not None and abs_path.exists()) else "unavailable"
        return "reconstructed"
    if abs_path is not None and abs_path.exists():
        return "reconstructed"
    return "unavailable"


def _select_emd_image_stream(
    hf: Any,
    *,
    is_diffraction: bool = False,
    preferred_stream_path: str | None = None,
    max_px: int = 384,
) -> tuple[str | None, Any | None, Image.Image | None]:
    """Select one canonical HDF5 `/Data/Image/<id>` stream shared by BOTH metadata extraction and thumbnail rendering."""
    import numpy as np

    if "Data" not in hf or "Image" not in hf["Data"]:
        return None, None, None
    img_grp = hf["Data"]["Image"]
    img_ids = list(img_grp.keys())
    if not img_ids:
        return None, None, None

    def _render_stream(stream_key: str) -> tuple[Image.Image | None, float, float, float]:
        grp = img_grp.get(stream_key)
        if grp is None:
            return None, -1.0, 0.0, 0.0
        ds = grp.get("Data") if hasattr(grp, "get") else None
        if ds is None or getattr(ds, "ndim", 0) < 2:
            return None, -1.0, 0.0, 0.0
        h_dim, w_dim = int(ds.shape[0]), int(ds.shape[1])
        if h_dim <= 0 or w_dim <= 0:
            return None, -1.0, 0.0, 0.0
        step = max(1, max(h_dim, w_dim) // (max_px * 2))
        arr = ds[::step, ::step, 0] if ds.ndim == 3 else ds[::step, ::step]
        arr_f = np.asarray(arr, dtype=np.float64)
        if arr_f.size == 0 or not np.isfinite(arr_f).any():
            return None, -1.0, 0.0, 0.0
        if is_diffraction:
            u8 = _stretch_array_log_to_uint8(arr_f, 2.0, 99.7)
        else:
            u8 = _stretch_array_to_uint8(arr_f, 1.0, 99.0)
            if float(u8.mean()) < 10.0:
                u8 = _stretch_array_log_to_uint8(arr_f, 1.0, 99.5)
        u_mean = float(u8.mean())
        u_std = float(u8.std())
        int_bonus = 20.0 if np.issubdtype(ds.dtype, np.integer) else 0.0
        meta_bonus = 10.0 if "Metadata" in grp else 0.0
        score = u_std + min(u_mean, 128.0) * 0.4 + int_bonus + meta_bonus
        im = Image.fromarray(u8, mode="L").convert("RGB")
        im.thumbnail((max_px, max_px))
        return im, score, u_mean, u_std

    # Honor persisted stream binding first for strict metadata <-> thumbnail parity!
    if preferred_stream_path:
        pref_key = str(preferred_stream_path).strip().rstrip("/").split("/")[-1]
        if pref_key in img_grp:
            im_p, _, _, _ = _render_stream(pref_key)
            return f"/Data/Image/{pref_key}", img_grp[pref_key], im_p

    best_key: str | None = None
    best_im: Image.Image | None = None
    best_score = -1.0
    for k in img_ids[:8]:
        im_c, sc, u_mean, u_std = _render_stream(k)
        if im_c is not None and u_std >= 2.0 and sc > best_score:
            best_score = sc
            best_key = k
            best_im = im_c
            if is_diffraction or (u_mean >= 30.0 and u_std >= 25.0 and "Metadata" in img_grp[k]):
                break

    if best_key is None:
        best_key = img_ids[0]
        im_fb, _, _, _ = _render_stream(best_key)
        best_im = im_fb
    return f"/Data/Image/{best_key}", img_grp[best_key], best_im


def clean_vendor_model(vendor: str | None, model: str | None) -> tuple[str | None, str | None]:
    """Deduplicate repeated vendor/model tokens (e.g. 'Helios Helios 5 UC' -> 'Helios 5 UC')."""
    v = clean_inline_text(vendor or "", 120) or None
    m = clean_inline_text(model or "", 160) or None

    if v:
        v = _RE_DUP_WORD.sub(r"\1", v).strip()
    if m:
        m = _RE_DUP_WORD.sub(r"\1", m).strip()

    if v and m:
        v_norm = re.sub(r"[\s/\-_]+", "", v).lower()
        m_norm = re.sub(r"[\s/\-_]+", "", m).lower()
        if m_norm == v_norm:
            m = None
        elif m.lower().startswith(v.lower() + " "):
            stripped = m[len(v) :].strip(" -–/·")
            if stripped:
                m = stripped
    return v, m


def _detect_diffraction_and_sanitize_px(
    filename: str,
    raw_px_nm: float | None,
    *,
    pixel_unit: str | None = None,
    optics_meta: dict[str, Any] | None = None,
) -> tuple[float | None, bool, float | None]:
    """Return `(sanitized_pixel_size_nm, is_diffraction, camera_length_mm)`.

    Enforces real-space physical bounds (`0.001 <= px_nm <= 5_000_000`) and detects
    TEM reciprocal-space diffraction units (`1/m`, `1/nm`, `m^-1`, camera-length filenames).
    """
    unit_l = (pixel_unit or "").strip().lower().replace(" ", "")
    is_recip_unit = unit_l in _RECIPROCAL_UNITS or unit_l.startswith("1/") or unit_l.endswith("^-1")

    cam_len_mm: float | None = None
    if isinstance(optics_meta, dict) and optics_meta.get("CameraLength") is not None:
        try:
            cl_v = float(optics_meta["CameraLength"])
            if cl_v > 0:
                cam_len_mm = round(cl_v * 1000.0 if cl_v < 10.0 else cl_v, 1)
        except Exception:
            pass
    if cam_len_mm is None:
        cm = _RE_CAMERA_LEN_NAME.search(filename or "")
        if cm:
            try:
                val = float(cm.group(1))
                if 20.0 <= val <= 4000.0:
                    cam_len_mm = round(val, 1)
            except Exception:
                pass

    name_is_diff = bool(_RE_DIFFRACTION_NAME.search(filename or ""))
    out_of_bounds = bool(
        raw_px_nm is not None
        and (not math.isfinite(raw_px_nm) or raw_px_nm < _PIXEL_SIZE_MIN_NM or raw_px_nm > _PIXEL_SIZE_MAX_NM)
    )
    is_diff = bool(is_recip_unit or name_is_diff or out_of_bounds)

    if is_diff:
        return None, True, cam_len_mm
    return (round(float(raw_px_nm), 4) if raw_px_nm is not None else None), False, None


def _zeiss_tuple_to_nm(val: Any) -> float | None:
    if not isinstance(val, (tuple, list)) or len(val) < 2:
        return None
    try:
        num = float(val[1])
    except Exception:
        return None
    if num <= 0:
        return None
    unit = str(val[2]).strip().lower() if len(val) >= 3 else "nm"
    if unit in ("nm",):
        return num
    if unit in ("um", "µm", "μm"):
        return num * 1000.0
    if unit in ("pm",):
        return num / 1000.0
    if unit in ("mm",):
        return num * 1e6
    if unit in ("m",):
        return num * 1e9
    return num


def _zeiss_tuple_to_kv(val: Any) -> float | None:
    if not isinstance(val, (tuple, list)) or len(val) < 2:
        return None
    try:
        num = float(val[1])
    except Exception:
        return None
    if num <= 0:
        return None
    unit = str(val[2]).strip().lower() if len(val) >= 3 else "kv"
    if unit == "v":
        return num / 1000.0
    return num


def _zeiss_tuple_to_mm(val: Any) -> float | None:
    if not isinstance(val, (tuple, list)) or len(val) < 2:
        return None
    try:
        num = float(val[1])
    except Exception:
        return None
    if num <= 0:
        return None
    unit = str(val[2]).strip().lower() if len(val) >= 3 else "mm"
    if unit in ("um", "µm", "μm"):
        return num / 1000.0
    if unit == "m":
        return num * 1000.0
    return num


def parse_tiff_metadata(abs_path: Path) -> dict[str, Any]:
    """Read Zeiss SEM (34118), FEI/Helios/Talos (34682), ImageJ (270/282), and Olympus tags."""
    import tifffile

    out: dict[str, Any] = {
        "width_px": None,
        "height_px": None,
        "instrument_vendor": None,
        "instrument_model": None,
        "pixel_size_nm": None,
        "magnification": None,
        "accelerating_kv": None,
        "working_distance_mm": None,
        "detector": None,
        "acquisition_time": None,
        "instrument_meta": {},
    }

    try:
        with tifffile.TiffFile(str(abs_path)) as tf:
            page = tf.pages[0]
            shape = page.shape
            if len(shape) >= 2:
                out["height_px"] = int(shape[0])
                out["width_px"] = int(shape[1])
            out["instrument_meta"]["dtype"] = str(page.dtype)
            out["instrument_meta"]["shape"] = list(shape)

            # 1. Zeiss SmartSEM Tag 34118
            sm = getattr(tf, "sem_metadata", None)
            if isinstance(sm, dict) and sm:
                out["instrument_vendor"] = "Carl Zeiss"
                serial = sm.get("sv_serial_number")
                if isinstance(serial, (tuple, list)) and len(serial) >= 2 and serial[1]:
                    out["instrument_model"] = str(serial[1]).strip()
                else:
                    out["instrument_model"] = "Zeiss SEM"

                px_nm = _zeiss_tuple_to_nm(sm.get("ap_image_pixel_size")) or _zeiss_tuple_to_nm(sm.get("ap_pixel_size"))
                if px_nm is None and "" in sm and isinstance(sm[""], (tuple, list)) and len(sm[""]) > 3:
                    try:
                        raw_m = float(sm[""][3])
                        if 1e-12 < raw_m < 1e-3:
                            px_nm = raw_m * 1e9
                    except Exception:
                        pass
                if px_nm is not None:
                    out["pixel_size_nm"] = round(px_nm, 4)

                mag_t = sm.get("ap_mag")
                if isinstance(mag_t, (tuple, list)) and len(mag_t) >= 2:
                    try:
                        mval = float(mag_t[1])
                        if mval > 0:
                            out["magnification"] = format_magnification_storage(mval)
                    except Exception:
                        pass

                kv = _zeiss_tuple_to_kv(sm.get("ap_actualkv")) or _zeiss_tuple_to_kv(sm.get("ap_manualkv"))
                if kv is not None:
                    out["accelerating_kv"] = round(kv, 3)

                wd = _zeiss_tuple_to_mm(sm.get("ap_wd")) or _zeiss_tuple_to_mm(sm.get("ap_free_wd"))
                if wd is not None:
                    out["working_distance_mm"] = round(wd, 3)

                det = sm.get("dp_detector_type") or sm.get("dp_detector_channel") or sm.get("dp_implied_detector")
                if isinstance(det, (tuple, list)) and len(det) >= 2 and det[1]:
                    out["detector"] = str(det[1]).strip()

                dt_d = sm.get("ap_date")
                dt_t = sm.get("ap_time")
                d_str = str(dt_d[1]).strip() if isinstance(dt_d, (tuple, list)) and len(dt_d) >= 2 else ""
                t_str = str(dt_t[1]).strip() if isinstance(dt_t, (tuple, list)) and len(dt_t) >= 2 else ""
                if d_str or t_str:
                    out["acquisition_time"] = f"{d_str} {t_str}".strip()

                out["instrument_meta"]["tag_source"] = "zeiss_34118"
                if sm.get("sv_version") and isinstance(sm["sv_version"], (tuple, list)) and len(sm["sv_version"]) >= 2:
                    out["instrument_meta"]["software_version"] = str(sm["sv_version"][1])

            # 2. FEI / ThermoFisher Helios FIB & Talos TEM Tag 34682
            fei = getattr(tf, "fei_metadata", None)
            if isinstance(fei, dict) and fei:
                out["instrument_vendor"] = "FEI / ThermoFisher"
                sys_sec = fei.get("System") or {}
                user_sec = fei.get("User") or {}
                scan_sec = fei.get("Scan") or {}
                beam_sec = fei.get("EBeam") or fei.get("Beam") or {}
                img_sec = fei.get("Image") or {}
                det_sec = fei.get("Detectors") or {}

                model_parts = [
                    str(user_sec.get("UserText") or "").strip(),
                    str(sys_sec.get("SystemType") or sys_sec.get("Type") or "").strip(),
                ]
                model_str = " ".join(p for p in model_parts if p).strip()
                out["instrument_model"] = model_str or ("Talos TEM/STEM" if "tem" in str(abs_path).lower() else None)

                pw = scan_sec.get("PixelWidth") or (fei.get("EScan") or {}).get("PixelWidth")
                if pw is not None:
                    try:
                        pw_f = float(pw)
                        if 0 < pw_f < 1e-2:
                            out["pixel_size_nm"] = round(pw_f * 1e9, 4)
                    except Exception:
                        pass

                hv = beam_sec.get("HV") or (fei.get("Beam") or {}).get("HV")
                if hv is not None:
                    try:
                        hv_f = float(hv)
                        out["accelerating_kv"] = round(hv_f / 1000.0 if hv_f > 500 else hv_f, 3)
                    except Exception:
                        pass

                wd = beam_sec.get("WD") or (fei.get("Stage") or {}).get("WorkingDistance")
                if wd is not None:
                    try:
                        wd_f = float(wd)
                        out["working_distance_mm"] = round(wd_f * 1000.0 if wd_f < 0.5 else wd_f, 3)
                    except Exception:
                        pass

                mag = img_sec.get("Mag") or beam_sec.get("Mag")
                if mag is not None:
                    try:
                        m_f = float(mag)
                        if m_f > 0:
                            out["magnification"] = format_magnification_storage(m_f)
                    except Exception:
                        mv = parse_magnification_value(str(mag))
                        out["magnification"] = format_magnification_storage(mv) if mv else str(mag)

                det_name = det_sec.get("Name") or img_sec.get("DetectorName") or (fei.get("Beam") or {}).get("Beam")
                if det_name:
                    out["detector"] = str(det_name).strip()

                u_date = str(user_sec.get("Date") or "").strip()
                u_time = str(user_sec.get("Time") or "").strip()
                if u_date or u_time:
                    out["acquisition_time"] = f"{u_date} {u_time}".strip()

                out["instrument_meta"]["tag_source"] = "fei_34682"
                out["instrument_meta"]["fei_sections"] = list(fei.keys())[:16]

            # 3. ImageJ Tag 270 + Resolution Tags 282/283
            ij = getattr(tf, "imagej_metadata", None)
            if isinstance(ij, dict) and ij:
                out["instrument_meta"]["imagej"] = {k: str(v)[:120] for k, v in list(ij.items())[:12]}
                unit = str(ij.get("unit") or "").strip().lower()
                xres_tag = page.tags.get(282)
                if xres_tag is not None:
                    val = xres_tag.value
                    px_per_unit = None
                    if isinstance(val, tuple) and len(val) == 2 and val[1]:
                        px_per_unit = float(val[0]) / float(val[1])
                    elif isinstance(val, (int, float)) and val > 0:
                        px_per_unit = float(val)
                    if px_per_unit and px_per_unit > 0:
                        out["instrument_meta"]["px_per_unit"] = round(px_per_unit, 4)
                        if out["pixel_size_nm"] is None:
                            if unit in ("um", "µm", "μm", "micron", "microns"):
                                out["pixel_size_nm"] = round(1000.0 / px_per_unit, 4)
                            elif unit == "nm":
                                out["pixel_size_nm"] = round(1.0 / px_per_unit, 4)
                            elif unit == "mm":
                                out["pixel_size_nm"] = round(1e6 / px_per_unit, 4)

            # Also check raw Tag 270 ImageDescription if ImageJ wasn't auto-parsed
            if out["pixel_size_nm"] is None:
                desc_tag = page.tags.get(270)
                if desc_tag and isinstance(desc_tag.value, str) and desc_tag.value.strip():
                    desc_s = desc_tag.value.strip()
                    out["instrument_meta"]["image_description"] = desc_s[:300]
                    um = _RE_UNIT_SCALE.search(desc_s)
                    if um and um.group(1).lower() in ("um", "µm", "μm"):
                        xres_tag = page.tags.get(282)
                        if xres_tag and isinstance(xres_tag.value, tuple) and len(xres_tag.value) == 2 and xres_tag.value[1]:
                            px_per_um = float(xres_tag.value[0]) / float(xres_tag.value[1])
                            if px_per_um > 0:
                                out["pixel_size_nm"] = round(1000.0 / px_per_um, 4)
    except Exception as exc:
        out["instrument_meta"]["tiff_parse_error"] = type(exc).__name__

    # 4. Olympus / OM filename magnification fallback (`5X`, `10x`, `100x`)
    if not out["magnification"]:
        mv_fn = parse_magnification_value(abs_path.stem)
        if mv_fn is not None:
            out["magnification"] = format_magnification_storage(mv_fn)
    if not out["instrument_vendor"] and "olympus" in str(abs_path).lower():
        out["instrument_vendor"] = "Olympus"
        out["instrument_model"] = "Optical Microscope"

    out["instrument_vendor"], out["instrument_model"] = clean_vendor_model(
        out["instrument_vendor"], out["instrument_model"]
    )
    san_px, is_diff, cam_mm = _detect_diffraction_and_sanitize_px(
        abs_path.name, out["pixel_size_nm"]
    )
    out["pixel_size_nm"] = san_px
    if is_diff:
        out["instrument_meta"]["is_diffraction"] = True
        if cam_mm is not None:
            out["instrument_meta"]["camera_length_mm"] = cam_mm

    return out


def parse_emd_metadata(abs_path: Path) -> dict[str, Any]:
    """Read ThermoFisher Velox `.emd` HDF5 acquisition headers from the SAME canonical stream used for thumbnails."""
    import h5py

    out: dict[str, Any] = {
        "width_px": None,
        "height_px": None,
        "instrument_vendor": "FEI / ThermoFisher",
        "instrument_model": "Velox TEM/STEM",
        "pixel_size_nm": None,
        "magnification": None,
        "accelerating_kv": None,
        "working_distance_mm": None,
        "detector": None,
        "acquisition_time": None,
        "selected_stream_path": None,
        "instrument_meta": {"format": "velox_emd"},
    }

    name_is_diff = bool(_RE_DIFFRACTION_NAME.search(abs_path.name))

    try:
        with h5py.File(str(abs_path), "r") as f:
            out["instrument_meta"]["has_embedded_thumbnail"] = "Thumbnail.jpg" in f
            out["instrument_meta"]["top_groups"] = list(f.keys())[:12]

            if "Data" in f and "Image" in f["Data"]:
                img_grp = f["Data"]["Image"]
                img_ids = list(img_grp.keys())
                out["instrument_meta"]["image_stream_count"] = len(img_ids)
                stream_path, chosen_grp, _ = _select_emd_image_stream(
                    f, is_diffraction=name_is_diff, max_px=128
                )
                if stream_path:
                    out["selected_stream_path"] = stream_path
                    out["instrument_meta"]["selected_stream_path"] = stream_path

                meta_grp = chosen_grp
                if meta_grp is None or "Metadata" not in meta_grp:
                    meta_grp = next((img_grp[k] for k in img_ids if "Metadata" in img_grp[k]), None)
                if meta_grp is not None and "Metadata" in meta_grp:
                    raw = meta_grp["Metadata"][:, 0]
                    txt = bytes(raw[raw > 0]).decode("utf-8", errors="replace").strip()
                    meta = json.loads(txt)
                    inst = meta.get("Instrument") or {}
                    optics = meta.get("Optics") or {}
                    binary = meta.get("BinaryResult") or {}
                    acq = meta.get("Acquisition") or {}
                    stage = meta.get("Stage") or {}

                    if inst.get("Manufacturer"):
                        out["instrument_vendor"] = str(inst["Manufacturer"]).strip()
                    if inst.get("InstrumentModel"):
                        out["instrument_model"] = str(inst["InstrumentModel"]).strip()
                    elif inst.get("InstrumentClass"):
                        out["instrument_model"] = str(inst["InstrumentClass"]).strip()

                    acc_v = optics.get("AccelerationVoltage")
                    if acc_v is not None:
                        try:
                            v_f = float(acc_v)
                            out["accelerating_kv"] = round(v_f / 1000.0 if v_f > 500 else v_f, 3)
                        except Exception:
                            pass

                    nom_mag = optics.get("NominalMagnification")
                    if nom_mag is not None:
                        try:
                            nm_f = float(nom_mag)
                            if nm_f > 0:
                                out["magnification"] = format_magnification_storage(nm_f)
                        except Exception:
                            pass

                    img_size = binary.get("ImageSize") or {}
                    if img_size.get("width"):
                        out["width_px"] = int(img_size["width"])
                    if img_size.get("height"):
                        out["height_px"] = int(img_size["height"])

                    px_sz = binary.get("PixelSize") or {}
                    px_unit_x = str(binary.get("PixelUnitX") or binary.get("PixelUnitY") or "").strip()
                    raw_px_nm: float | None = None
                    raw_pw_val: float | None = None
                    if px_sz.get("width"):
                        try:
                            raw_pw_val = float(px_sz["width"])
                            if raw_pw_val > 0:
                                raw_px_nm = raw_pw_val * 1e9
                        except Exception:
                            pass

                    san_px, is_diff, cam_mm = _detect_diffraction_and_sanitize_px(
                        abs_path.name,
                        raw_px_nm,
                        pixel_unit=px_unit_x,
                        optics_meta=optics,
                    )
                    out["pixel_size_nm"] = san_px
                    if is_diff:
                        out["instrument_meta"]["is_diffraction"] = True
                        if cam_mm is not None:
                            out["instrument_meta"]["camera_length_mm"] = cam_mm
                        if px_unit_x:
                            out["instrument_meta"]["pixel_unit"] = px_unit_x
                        if raw_pw_val and px_unit_x.lower() == "1/m":
                            out["instrument_meta"]["reciprocal_pixel_inv_nm"] = round(raw_pw_val / 1e9, 6)

                    if binary.get("Detector"):
                        out["detector"] = str(binary["Detector"]).strip()

                    dt_obj = acq.get("AcquisitionStartDatetime") or acq.get("AcquisitionDatetime") or {}
                    dt_val = dt_obj.get("DateTime") if isinstance(dt_obj, dict) else None
                    if dt_val is not None:
                        try:
                            ts = float(dt_val)
                            out["acquisition_time"] = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        except Exception:
                            out["acquisition_time"] = str(dt_val)

                    if stage.get("HolderType"):
                        out["instrument_meta"]["holder_type"] = str(stage["HolderType"])
                    if acq.get("SourceType"):
                        out["instrument_meta"]["source_type"] = str(acq["SourceType"])
                    if binary.get("AcquisitionUnit"):
                        out["instrument_meta"]["acquisition_unit"] = str(binary["AcquisitionUnit"])
    except Exception as exc:
        out["instrument_meta"]["emd_parse_error"] = type(exc).__name__

    if not out["magnification"]:
        mv_fn = parse_magnification_value(abs_path.stem)
        if mv_fn is not None:
            out["magnification"] = format_magnification_storage(mv_fn)
    out["instrument_vendor"], out["instrument_model"] = clean_vendor_model(
        out["instrument_vendor"], out["instrument_model"]
    )
    return out


def _h5_scalar(obj: Any) -> Any:
    try:
        val = obj[()]
        if hasattr(val, "tolist"):
            val = val.tolist()
        if isinstance(val, list) and len(val) == 1:
            val = val[0]
        if isinstance(val, bytes):
            return val.decode("utf-8", errors="replace").strip()
        return val
    except Exception:
        return None


def parse_h5oina_metadata(abs_path: Path) -> dict[str, Any]:
    """Read Oxford Instruments `.h5oina` EBSD acquisition headers & indexed phases."""
    import h5py

    out: dict[str, Any] = {
        "width_px": None,
        "height_px": None,
        "instrument_vendor": "Oxford Instruments",
        "instrument_model": "AZtec EBSD (.h5oina)",
        "pixel_size_nm": None,
        "magnification": None,
        "accelerating_kv": None,
        "working_distance_mm": None,
        "detector": None,
        "acquisition_time": None,
        "instrument_meta": {"format": "h5oina_ebsd"},
    }

    try:
        with h5py.File(str(abs_path), "r") as f:
            if "Manufacturer" in f:
                m = _h5_scalar(f["Manufacturer"])
                if m:
                    out["instrument_vendor"] = str(m)

            # Find numeric scan group (usually "1")
            scan_key = "1" if "1" in f else next((k for k in f.keys() if k.isdigit()), None)
            if scan_key and scan_key in f:
                scan = f[scan_key]
                if "EBSD" in scan and "Header" in scan["EBSD"]:
                    hdr = scan["EBSD"]["Header"]
                    kv = _h5_scalar(hdr["Beam Voltage"]) if "Beam Voltage" in hdr else None
                    if isinstance(kv, (int, float)) and kv > 0:
                        out["accelerating_kv"] = round(float(kv), 3)

                    acq_dt = _h5_scalar(hdr["Acquisition Date"]) if "Acquisition Date" in hdr else None
                    if acq_dt:
                        out["acquisition_time"] = str(acq_dt)

                    det_sn = _h5_scalar(hdr["Detector Serial Number"]) if "Detector Serial Number" in hdr else None
                    if det_sn:
                        out["detector"] = str(det_sn)

                    step = _h5_scalar(hdr["X Step"]) if "X Step" in hdr else None
                    if isinstance(step, (int, float)) and step > 0:
                        # h5oina X Step is in micrometers
                        out["pixel_size_nm"] = round(float(step) * 1000.0, 4)

                    xc = _h5_scalar(hdr["X Cells"]) if "X Cells" in hdr else None
                    yc = _h5_scalar(hdr["Y Cells"]) if "Y Cells" in hdr else None
                    if isinstance(xc, (int, float)) and isinstance(yc, (int, float)):
                        out["width_px"] = int(xc)
                        out["height_px"] = int(yc)

                    hr = _h5_scalar(hdr["Hit Rate"]) if "Hit Rate" in hdr else None
                    if isinstance(hr, (int, float)):
                        out["instrument_meta"]["hit_rate_pct"] = round(float(hr), 2)

                    if "Phases" in hdr:
                        phases: list[str] = []
                        for pk in hdr["Phases"].keys():
                            pg = hdr["Phases"][pk]
                            if "Phase Name" in pg:
                                pn = _h5_scalar(pg["Phase Name"])
                                if pn:
                                    phases.append(str(pn))
                        if phases:
                            out["instrument_meta"]["phases"] = phases

                if "Electron Image" in scan and "Header" in scan["Electron Image"]:
                    eh = scan["Electron Image"]["Header"]
                    mag = _h5_scalar(eh["Magnification"]) if "Magnification" in eh else None
                    if isinstance(mag, (int, float)) and mag > 0:
                        out["magnification"] = format_magnification_storage(float(mag))
                    wd = _h5_scalar(eh["Working Distance"]) if "Working Distance" in eh else None
                    if isinstance(wd, (int, float)) and wd > 0:
                        out["working_distance_mm"] = round(float(wd), 3)
                    pl = _h5_scalar(eh["Project Label"]) if "Project Label" in eh else None
                    if pl:
                        out["instrument_meta"]["project_label"] = str(pl)
    except Exception as exc:
        out["instrument_meta"]["h5oina_parse_error"] = type(exc).__name__

    return out


# ---------------------------------------------------------------------------
# Safe thumbnail & preview loader (16-bit percentile stretch + panorama OOM guard)
# ---------------------------------------------------------------------------


def _stretch_array_to_uint8(arr: Any, p_lo: float = 1.0, p_hi: float = 99.0) -> Any:
    import numpy as np

    if arr.dtype == np.uint8:
        return arr
    f = arr.astype(np.float32, copy=False)
    finite = f[np.isfinite(f)]
    if finite.size == 0:
        return np.zeros(arr.shape, dtype=np.uint8)
    lo, hi = np.percentile(finite, [p_lo, p_hi])
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        lo = float(finite.min())
        hi = float(finite.max())
    if hi <= lo:
        return np.zeros(arr.shape, dtype=np.uint8)
    scaled = np.clip((f - lo) / (hi - lo) * 255.0, 0.0, 255.0).astype(np.uint8)
    return scaled


def _stretch_array_log_to_uint8(arr: Any, p_lo: float = 2.0, p_hi: float = 99.7) -> Any:
    """Log-scale contrast stretch for high-dynamic-range TEM SAED diffraction patterns."""
    import numpy as np

    f = np.asarray(arr, dtype=np.float64)
    if f.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)
    finite = f[np.isfinite(f)]
    if finite.size == 0:
        return np.zeros(f.shape, dtype=np.uint8)
    p1 = float(np.percentile(finite, 1.0))
    log_arr = np.log1p(np.maximum(0.0, f - p1))
    lf = log_arr[np.isfinite(log_arr)]
    lo, hi = np.percentile(lf, [p_lo, p_hi])
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        lo = float(lf.min())
        hi = float(lf.max())
    if hi <= lo:
        return np.zeros(f.shape, dtype=np.uint8)
    norm = np.clip((log_arr - lo) / (hi - lo), 0.0, 1.0)
    u8 = (norm * 255.0).astype(np.uint8)
    # Gentle gamma lift if central beam still compresses background spots/rings
    if float(u8.mean()) < 20.0:
        u8 = np.clip((norm ** 0.55) * 255.0, 0.0, 255.0).astype(np.uint8)
    return u8


def _pil_luma_stats(im: Image.Image) -> tuple[float, float]:
    import numpy as np

    arr = np.asarray(im.convert("L"), dtype=np.float32)
    if arr.size == 0:
        return 0.0, 0.0
    return float(arr.mean()), float(arr.std())


def _render_placeholder_pil(title: str, subtitle: str, badge: str, max_px: int = 384) -> Image.Image:
    w = max_px
    h = max(180, int(max_px * 0.68))
    im = Image.new("RGB", (w, h), color=(18, 24, 33))
    draw = ImageDraw.Draw(im)
    # Minimalist Voyager geometric grid lines
    for gx in range(24, w, 32):
        draw.line([(gx, 0), (gx, h)], fill=(28, 38, 52), width=1)
    for gy in range(24, h, 32):
        draw.line([(0, gy), (w, gy)], fill=(28, 38, 52), width=1)
    draw.rectangle([12, 12, w - 13, h - 13], outline=(56, 189, 248), width=2)
    draw.rectangle([22, 22, min(w - 22, 22 + max(72, len(badge) * 8 + 18)), 46], fill=(14, 165, 164))
    draw.text((30, 28), badge[:20].upper(), fill=(255, 255, 255))
    draw.text((24, h // 2 - 12), title[:42], fill=(238, 244, 250))
    draw.text((24, h // 2 + 12), subtitle[:48], fill=(148, 163, 184))
    return im


def _load_safe_pil_preview(
    abs_path: Path,
    ext: str,
    max_px: int = 384,
    modality: str = "other",
    is_diffraction: bool = False,
    selected_stream_path: str | None = None,
) -> Image.Image | None:
    """Safely load a bounded PIL preview image for thumbnails or dHash without OOM."""
    ext_l = ext.lower()
    if not abs_path.exists():
        return None

    diff_flag = bool(is_diffraction or _RE_DIFFRACTION_NAME.search(abs_path.name))

    try:
        # 1. Velox .emd: bind thumbnail strictly to the SAME HDF5 stream used by parse_emd_metadata()!
        if ext_l == ".emd":
            import h5py

            with h5py.File(str(abs_path), "r") as f:
                img_count = len(f["Data"]["Image"].keys()) if ("Data" in f and "Image" in f["Data"]) else 0
                # For multi-stream EMD with bound stream_path, render directly from that exact stream for 100% parity
                if selected_stream_path and img_count > 1:
                    _, _, bound_im = _select_emd_image_stream(
                        f,
                        is_diffraction=diff_flag,
                        preferred_stream_path=selected_stream_path,
                        max_px=max_px,
                    )
                    if bound_im is not None:
                        return bound_im

                if "Thumbnail.jpg" in f and img_count <= 1:
                    try:
                        jpg_bytes = f["Thumbnail.jpg"][()].tobytes()
                        with Image.open(io.BytesIO(jpg_bytes)) as im:
                            cand = im.convert("RGB")
                            m_luma, s_luma = _pil_luma_stats(cand)
                            min_mean = 22.0 if diff_flag else 8.0
                            min_std = 10.0 if diff_flag else 4.0
                            if m_luma >= min_mean and s_luma >= min_std:
                                cand.thumbnail((max_px, max_px))
                                return cand
                    except Exception:
                        pass

                # Read 2D slice from the exact selected HDF5 stream (frame 0 only -> zero GB stack load!)
                _, _, stream_im = _select_emd_image_stream(
                    f,
                    is_diffraction=diff_flag,
                    preferred_stream_path=selected_stream_path,
                    max_px=max_px,
                )
                if stream_im is not None:
                    return stream_im
            return _render_placeholder_pil(abs_path.stem, "ThermoFisher Velox EMD", "TEM/EMD", max_px)

        # 2. Oxford .h5oina EBSD: try Electron Image preview if present, else crisp card
        if ext_l == ".h5oina":
            import h5py

            with h5py.File(str(abs_path), "r") as f:
                scan_key = "1" if "1" in f else next((k for k in f.keys() if k.isdigit()), None)
                if scan_key and "Electron Image" in f[scan_key] and "Data" in f[scan_key]["Electron Image"]:
                    ed = f[scan_key]["Electron Image"]["Data"]
                    for dk in ed.keys():
                        ds = ed[dk]
                        if isinstance(ds, h5py.Dataset) and ds.ndim == 1 and ds.size <= 4_000_000:
                            # Attempt reshape using Header X/Y pixels if available
                            hdr = f[scan_key]["Electron Image"].get("Header")
                            if hdr and "X Cells" in hdr and "Y Cells" in hdr:
                                xc = int(_h5_scalar(hdr["X Cells"]) or 0)
                                yc = int(_h5_scalar(hdr["Y Cells"]) or 0)
                                if xc > 0 and yc > 0 and xc * yc == ds.size:
                                    arr = ds[()].reshape((yc, xc))
                                    u8 = _stretch_array_to_uint8(arr)
                                    out = Image.fromarray(u8, mode="L").convert("RGB")
                                    out.thumbnail((max_px, max_px))
                                    return out
                        elif isinstance(ds, h5py.Dataset) and ds.ndim == 2 and ds.size <= 16_000_000:
                            step = max(1, max(ds.shape) // (max_px * 2))
                            arr = ds[::step, ::step]
                            u8 = _stretch_array_to_uint8(arr)
                            out = Image.fromarray(u8, mode="L").convert("RGB")
                            out.thumbnail((max_px, max_px))
                            return out
            return _render_placeholder_pil(abs_path.stem, "Oxford AZtec EBSD Dataset", "EBSD", max_px)

        # 3. SVG / PDF / TIFF / PSD / Raster Images via High-Performance Open-Source Engine
        if ext_l in (".svg", ".pdf", ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".psd"):
            im_fast = render_image_preview_pil(
                abs_path,
                ext_l,
                max_px=max_px,
                page=1,
                is_diffraction=diff_flag,
            )
            if im_fast is not None:
                return im_fast

        # 6. Other non-renderable microscopy containers (.dm5, .oipx, .psd, .emf)
        return _render_placeholder_pil(abs_path.stem, f"{ext_l.lstrip('.').upper()} asset", modality or ext_l, max_px)
    except Exception:
        return _render_placeholder_pil(abs_path.stem, f"{ext_l.lstrip('.').upper()} preview unavailable", modality or "MEDIA", max_px)


def ensure_thumbnail(
    conn: sqlite3.Connection,
    media_id: str,
    max_px: int = DEFAULT_THUMB_MAX_PX,
    *,
    page: int = 1,
) -> Path | None:
    """Lazily generate and cache a fast WebP thumbnail in `%LOCALAPPDATA%\\ResearchAtlas\\thumbs\\`.

    Binding signature per ARCHITECTURE.md §2:
      `ensure_thumbnail(conn: sqlite3.Connection, media_id: str, max_px: int = 384) -> Path | None`

    Supports BOTH `media_assets.id` AND direct `files.id` across all 78,247 indexed files!
    """
    ensure_atlas_dirs()
    clamped_px = max(64, min(int(max_px), 1600))

    row = conn.execute(
        """
        SELECT m.id AS media_id, m.file_id, m.thumb_rel_path,
               f.rel_path, f.is_excluded
        FROM media_assets m
        JOIN files f ON f.id = m.file_id
        WHERE m.id = ?;
        """,
        (media_id,),
    ).fetchone()

    if row is None:
        # Universal fallback: `media_id` may be a `file_id` (any visual/PDF/PPTX/EMD file in `files`!)
        return ensure_universal_file_thumb(conn, media_id, width=clamped_px, page=page)

    if int(row["is_excluded"] or 0) == 1:
        return None
    excluded, _ = is_privacy_excluded(str(row["rel_path"] or ""))
    if excluded:
        return None

    file_id = str(row["file_id"])
    saved_path = ensure_universal_file_thumb(conn, file_id, width=clamped_px, page=page)
    if saved_path is not None and not row["thumb_rel_path"]:
        try:
            conn.execute(
                "UPDATE media_assets SET thumb_rel_path = ? WHERE id = ?;",
                (saved_path.name, str(row["media_id"])),
            )
            conn.commit()
        except Exception:
            pass
    return saved_path


# ---------------------------------------------------------------------------
# M2: Optional CPU OCR (RapidOCR on onnxruntime==1.20.1)
# ---------------------------------------------------------------------------


def _get_rapid_ocr() -> Any:
    global _RAPID_OCR_INSTANCE, _RAPID_OCR_TRIED
    if _RAPID_OCR_TRIED:
        return _RAPID_OCR_INSTANCE
    _RAPID_OCR_TRIED = True
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]

        _RAPID_OCR_INSTANCE = RapidOCR()
    except Exception:
        _RAPID_OCR_INSTANCE = None
    return _RAPID_OCR_INSTANCE


def run_ocr_on_image(abs_path: Path, ext: str, modality: str = "plot") -> str:
    """Run lightweight CPU RapidOCR on a bounded preview of a plot or micrograph."""
    engine = _get_rapid_ocr()
    if engine is None:
        return ""
    im = _load_safe_pil_preview(abs_path, ext, max_px=1024, modality=modality)
    if im is None:
        return ""
    try:
        import numpy as np

        arr = np.asarray(im)
        res, _ = engine(arr)
        if not res:
            return ""
        texts: list[str] = []
        for item in res:
            if len(item) >= 2 and isinstance(item[1], str):
                conf = float(item[2]) if len(item) >= 3 and item[2] is not None else 1.0
                if conf >= 0.45:
                    s = item[1].strip()
                    if s:
                        texts.append(s)
        return clean_text(" | ".join(texts), 2000)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Fast content hash helper for M3 exact matching
# ---------------------------------------------------------------------------


def _compute_file_sha256(abs_path: Path, max_bytes: int = 80 * 1024 * 1024) -> str | None:
    try:
        st = abs_path.stat()
        if st.st_size > max_bytes:
            return None
        h = hashlib.sha256()
        with abs_path.open("rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Full M1 + M2 + M3 indexing pipeline
# ---------------------------------------------------------------------------


def _build_media_search_text(row: dict[str, Any]) -> tuple[str, str, str]:
    """Assemble (subtitle, abstract, body) for a `media_assets` search_docs row."""
    meta_bits: list[str] = []
    mod = str(row.get("modality") or "media").upper()
    if row.get("instrument_model"):
        meta_bits.append(str(row["instrument_model"]))
    elif row.get("instrument_vendor"):
        meta_bits.append(str(row["instrument_vendor"]))
    if row.get("magnification"):
        meta_bits.append(str(row["magnification"]))
    if row.get("accelerating_kv"):
        meta_bits.append(f"{row['accelerating_kv']:g} kV")
    if row.get("pixel_size_nm"):
        px = float(row["pixel_size_nm"])
        meta_bits.append(f"{px:g} nm/px" if px < 1000 else f"{px / 1000.0:.3g} um/px")
    elif isinstance(row.get("instrument_meta"), dict) and row["instrument_meta"].get("is_diffraction"):
        cl = row["instrument_meta"].get("camera_length_mm")
        meta_bits.append(f"SAED {cl:g} mm" if cl else "SAED Diffraction")
    if row.get("working_distance_mm"):
        meta_bits.append(f"WD {row['working_distance_mm']:g} mm")
    if row.get("detector"):
        meta_bits.append(str(row["detector"]))

    inst_meta = row.get("instrument_meta") or {}
    phases = inst_meta.get("phases") if isinstance(inst_meta, dict) else None
    if phases:
        meta_bits.append("Phases: " + ", ".join(str(p) for p in phases))

    subtitle = f"{mod} · " + " · ".join(meta_bits[:5]) if meta_bits else mod
    verified = str(row.get("verified_caption") or "").strip()
    inherited = str(row.get("inherited_caption") or "").strip()
    ctx_hint = str(row.get("context_hint") or "").strip()
    ocr = str(row.get("ocr_text") or "").strip()
    vlm = str(row.get("vlm_caption") or "").strip()

    abstract = verified or inherited or vlm or ctx_hint or subtitle
    body_parts = [
        str(row.get("name") or ""),
        str(row.get("rel_path") or ""),
        " ".join(meta_bits),
    ]
    if verified:
        body_parts.append(f"Caption: {verified}")
    elif inherited:
        body_parts.append(f"Caption: {inherited}")
    if ctx_hint and ctx_hint != verified and ctx_hint != inherited:
        body_parts.append(f"Context: {ctx_hint}")
    if ocr:
        body_parts.append(f"OCR: {ocr}")
    if vlm:
        body_parts.append(f"Visual: {vlm}")
    return subtitle[:200], abstract[:240], clean_text("\n".join(p for p in body_parts if p), 8000)


def _index_pptx_decks(
    conn: sqlite3.Connection,
    workspace_id: str | None,
    limit: int | None,
    *,
    collect_docx_media: bool = True,
) -> tuple[int, int, dict[str, list[dict[str, Any]]], list[dict[str, Any]], set[str]]:
    """Index canonical non-spam `.pptx` decks into `ppt_slides` & `search_docs` with version-aware invalidation.

    Returns:
      (decks_indexed, slides_indexed, sha_lookup, dhash_candidates, changed_deck_projects)
    """
    ensure_migrations(conn)
    params: list[Any] = []
    ws_clause = ""
    if workspace_id:
        ws_clause = "AND f.workspace_id = ?"
        params.append(workspace_id)

    rows = conn.execute(
        f"""
        SELECT f.id, f.workspace_id, f.project_id, f.rel_path, f.abs_path, f.name,
               f.size_bytes, f.mtime_ns, f.source_revision,
               f.verify_weight, f.is_canonical, f.mtime_iso,
               COALESCE(p.domain, w.domain, 'research') AS domain
        FROM files f
        LEFT JOIN projects p ON p.id = f.project_id
        LEFT JOIN workspaces w ON w.id = f.workspace_id
        WHERE f.ext = '.pptx' AND f.is_excluded = 0 {ws_clause}
        ORDER BY f.is_canonical DESC, f.verify_weight DESC, f.mtime_ns DESC;
        """,
        params,
    ).fetchall()

    now = utc_now_iso()
    decks_indexed = 0
    slides_indexed = 0
    sha_lookup: dict[str, list[dict[str, Any]]] = {}
    dhash_candidates: list[dict[str, Any]] = []
    changed_deck_projects: set[str] = set()

    deck_cap = min(limit, 160) if limit else 160

    for row in rows:
        rel_path = str(row["rel_path"])
        if _is_media_spam_path(rel_path):
            continue
        excluded, _ = is_privacy_excluded(rel_path)
        if excluded:
            continue
        abs_path = Path(str(row["abs_path"]))
        if not abs_path.exists():
            continue

        file_id = str(row["id"])
        project_id = row["project_id"]
        domain = str(row["domain"] or "research")
        file_rev = _make_file_revision(row["size_bytes"], row["mtime_ns"], row["source_revision"])

        # Version-aware check: reuse existing ppt_slides ONLY when revision matches current file_rev!
        existing_slides = conn.execute(
            """
            SELECT id, slide_no, title, speaker_notes, embedded_media_hashes_json, source_revision
            FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;
            """,
            (file_id,),
        ).fetchall()

        revisions_match = bool(
            existing_slides
            and all(str(es["source_revision"] or "") == file_rev for es in existing_slides)
        )

        if revisions_match:
            for es in existing_slides:
                sno = int(es["slide_no"])
                label = clean_inline_text(f"{row['name']} Slide {sno}: {es['title'] or ''}".strip(": "), 180)
                caption_txt = clean_slide_caption(
                    str(es["title"] or ""),
                    str(es["speaker_notes"] or "")[:160],
                    slide_no=sno,
                    fallback_label=label,
                    max_len=300,
                )
                try:
                    embeds = json.loads(es["embedded_media_hashes_json"] or "[]")
                except Exception:
                    embeds = []
                for emb in embeds:
                    rec = {
                        "source_kind": "ppt_slide",
                        "source_id": str(es["id"]),
                        "container_file_id": file_id,
                        "slide_id": str(es["id"]),
                        "slide_number": sno,
                        "project_id": str(project_id or ""),
                        "label": label[:180],
                        "caption": caption_txt[:300],
                        "snippet": caption_txt[:300],
                        "sha256": emb.get("sha256"),
                        "dhash": emb.get("dhash"),
                    }
                    if rec["sha256"]:
                        sha_lookup.setdefault(rec["sha256"], []).append(rec)
                    if rec["dhash"]:
                        dhash_candidates.append(rec)
            continue

        if decks_indexed >= deck_cap:
            continue

        slides = extract_pptx_slides(
            abs_path,
            file_id=file_id,
            project_id=project_id,
            compute_media_hashes=True,
            rel_path=rel_path,
        )
        if not slides:
            continue

        # Purge ALL stale slides, slide search_docs, and legacy slide cache when revision changed (prevents ghost slides on shrunk decks!)
        if existing_slides:
            old_sids = [str(es["id"]) for es in existing_slides]
            if old_sids:
                ph_old = ",".join("?" for _ in old_sids)
                conn.execute(
                    f"DELETE FROM search_docs WHERE entity_kind = 'slide' AND entity_id IN ({ph_old});",
                    old_sids,
                )
            conn.execute("DELETE FROM ppt_slides WHERE file_id = ?;", (file_id,))
            conn.execute("DELETE FROM media_occurrences WHERE container_file_id = ?;", (file_id,))
            if THUMBS_DIR.exists():
                for stale_f in THUMBS_DIR.glob(f"slide_page_{file_id}*"):
                    try:
                        stale_f.unlink(missing_ok=True)
                    except OSError:
                        pass

        decks_indexed += 1
        if project_id:
            changed_deck_projects.add(str(project_id))
        for sl in slides:
            embeds = sl.get("embedded_media_hashes") or []
            sno = int(sl["slide_no"])
            p_qual = get_slide_preview_quality(file_id, sno, file_rev, abs_path=abs_path)
            conn.execute(
                """
                INSERT INTO ppt_slides (
                    id, file_id, project_id, slide_no, title, body_text,
                    speaker_notes, tables_text, embedded_media_hashes_json,
                    thumb_rel_path, indexed_at, source_revision, preview_quality
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                ON CONFLICT(file_id, slide_no) DO UPDATE SET
                    project_id = excluded.project_id,
                    title = excluded.title,
                    body_text = excluded.body_text,
                    speaker_notes = excluded.speaker_notes,
                    tables_text = excluded.tables_text,
                    embedded_media_hashes_json = excluded.embedded_media_hashes_json,
                    indexed_at = excluded.indexed_at,
                    source_revision = excluded.source_revision,
                    preview_quality = excluded.preview_quality;
                """,
                (
                    sl["id"],
                    file_id,
                    project_id,
                    sno,
                    sl["title"],
                    sl["body_text"],
                    sl["speaker_notes"],
                    sl["tables_text"],
                    json.dumps(embeds, ensure_ascii=False),
                    now,
                    file_rev,
                    p_qual,
                ),
            )
            slides_indexed += 1

            slide_title = sl["title"] or f"{row['name']} · Slide {sno}"
            slide_body = clean_text(
                "\n".join(
                    p
                    for p in (sl["title"], sl["body_text"], sl["speaker_notes"], sl["tables_text"])
                    if p
                ),
                8000,
            )
            upsert_search_doc(
                conn,
                entity_kind="slide",
                entity_id=sl["id"],
                workspace_id=str(row["workspace_id"]),
                project_id=str(project_id or ""),
                domain=domain,
                modality="slide",
                title=slide_title[:240],
                subtitle=f"{row['name']} · Slide {sno}",
                abstract=clean_text(sl["title"] or sl["body_text"], 220),
                body=slide_body,
                jieba_tokens=tokenize_bilingual(f"{row['name']} {slide_title} {slide_body}"),
                rel_path=rel_path,
                abs_path=str(abs_path),
                verify_weight=float(row["verify_weight"] or 0.7),
                is_canonical=int(row["is_canonical"] or 0),
                is_excluded=0,
                updated_at=str(row["mtime_iso"] or now),
            )

            label = clean_inline_text(f"{row['name']} Slide {sno}: {sl['title']}".strip(": "), 180)
            caption_txt = clean_slide_caption(
                sl["title"],
                (sl["speaker_notes"] or sl["body_text"][:140]).strip(),
                slide_no=sno,
                fallback_label=label,
                max_len=300,
            )
            for emb in embeds:
                rec = {
                    "source_kind": "ppt_slide",
                    "source_id": sl["id"],
                    "container_file_id": file_id,
                    "slide_id": sl["id"],
                    "slide_number": sno,
                    "project_id": str(project_id or ""),
                    "label": label[:180],
                    "caption": caption_txt[:300],
                    "snippet": caption_txt[:300],
                    "sha256": emb.get("sha256"),
                    "dhash": emb.get("dhash"),
                }
                if rec["sha256"]:
                    sha_lookup.setdefault(rec["sha256"], []).append(rec)
                if rec["dhash"]:
                    dhash_candidates.append(rec)

        if decks_indexed % 15 == 0:
            conn.commit()

    # Also collect embedded media from top canonical DOCX manuscripts for M3 inheritance (only when requested!)
    if collect_docx_media:
        _collect_docx_embedded_media(conn, workspace_id, sha_lookup, dhash_candidates)

    conn.commit()
    return decks_indexed, slides_indexed, sha_lookup, dhash_candidates, changed_deck_projects


def _collect_docx_embedded_media(
    conn: sqlite3.Connection,
    workspace_id: str | None,
    sha_lookup: dict[str, list[dict[str, Any]]],
    dhash_candidates: list[dict[str, Any]],
) -> None:
    params: list[Any] = []
    ws_clause = ""
    if workspace_id:
        ws_clause = "AND f.workspace_id = ?"
        params.append(workspace_id)
    docx_rows = conn.execute(
        f"""
        SELECT f.id, f.project_id, f.rel_path, f.abs_path, f.name
        FROM files f
        WHERE f.ext = '.docx' AND f.is_excluded = 0 AND f.is_canonical = 1 {ws_clause}
        ORDER BY f.verify_weight DESC, f.mtime_ns DESC
        LIMIT 25;
        """,
        params,
    ).fetchall()
    for drow in docx_rows:
        drel = str(drow["rel_path"])
        if _is_media_spam_path(drel):
            continue
        for emb in extract_docx_embedded_media(Path(str(drow["abs_path"])), rel_path=drel):
            rec = {
                "source_kind": "docx",
                "source_id": str(drow["id"]),
                "container_file_id": str(drow["id"]),
                "slide_id": None,
                "slide_number": 0,
                "project_id": str(drow["project_id"] or ""),
                "label": f"{drow['name']}: {emb['caption_hint']}"[:180],
                "caption": str(emb["caption_hint"])[:300],
                "snippet": str(emb["caption_hint"])[:300],
                "sha256": emb.get("sha256"),
                "dhash": emb.get("dhash"),
            }
            if rec["sha256"]:
                sha_lookup.setdefault(rec["sha256"], []).append(rec)
            if rec["dhash"]:
                dhash_candidates.append(rec)


def _find_sibling_context_caption(abs_path: Path, rel_path: str) -> tuple[str, list[dict[str, Any]]]:
    """Derive a deterministic sibling-log or folder-context caption when no slide/DOCX match exists."""
    parent = abs_path.parent
    # Check sibling README.md or experiment .ini/.txt note
    for cand in ("README.md", "readme.md", "notes.md", "info.txt"):
        p = parent / cand
        if p.exists() and p.is_file() and p.stat().st_size < 256_000:
            try:
                head = p.read_text(encoding="utf-8", errors="ignore")[:400].strip()
                first_line = next((ln.strip("# \t") for ln in head.splitlines() if ln.strip()), "")
                if len(first_line) >= 6:
                    return (
                        f"{first_line[:160]} ({abs_path.stem})",
                        [
                            {
                                "source_kind": "sibling_log",
                                "source_id": p.name,
                                "match_method": "sibling",
                                "label": f"{parent.name}/{p.name}",
                            }
                        ],
                    )
            except Exception:
                pass

    # Fallback: meaningful folder context tokens
    parts = [seg for seg in rel_path.replace("\\", "/").split("/")[:-1] if seg and seg.lower() not in ("research", "reports", "figures")]
    ctx = " / ".join(parts[-2:]) if parts else ""
    if ctx:
        return (
            f"{ctx} — {abs_path.stem}"[:240],
            [
                {
                    "source_kind": "folder_context",
                    "source_id": ctx,
                    "match_method": "filename",
                    "label": ctx,
                }
            ],
        )
    return "", []


def index_media_for_workspace(
    conn: sqlite3.Connection,
    workspace_id: str | None = None,
    run_ocr: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Run M1 (TIFF/EMD/H5OINA + PPTX slides), M2 (optional RapidOCR), and M3 (caption inheritance).

    Binding signature per ARCHITECTURE.md §2:
      `index_media_for_workspace(conn: sqlite3.Connection, workspace_id: str | None = None, run_ocr: bool = False, limit: int | None = None) -> dict[str, Any]`
    """
    t0 = time.perf_counter()
    now = utc_now_iso()
    ensure_migrations(conn)

    # Step 1: Index canonical PPTX decks first (defer DOCX media unzip until we know at least 1 media file needs indexing!)
    decks_indexed, slides_indexed, sha_lookup, dhash_candidates, changed_deck_projects = _index_pptx_decks(
        conn, workspace_id=workspace_id, limit=limit, collect_docx_media=False
    )

    # Step 2: Select prioritized media candidates (raw microscopy first, then canonical figures/plots)
    all_exts = sorted(MICROSCOPY_RAW_EXTS | IMAGE_EXTS)
    ext_placeholders = ",".join("?" for _ in all_exts)
    params: list[Any] = list(all_exts)
    ws_clause = ""
    if workspace_id:
        ws_clause = "AND f.workspace_id = ?"
        params.append(workspace_id)

    raw_rows = conn.execute(
        f"""
        SELECT f.id, f.workspace_id, f.project_id, f.rel_path, f.abs_path, f.name, f.ext,
               f.size_bytes, f.content_hash, f.full_sha256, f.verify_weight, f.is_canonical, f.mtime_iso,
               COALESCE(p.domain, w.domain, 'research') AS domain
        FROM files f
        LEFT JOIN projects p ON p.id = f.project_id
        LEFT JOIN workspaces w ON w.id = f.workspace_id
        WHERE f.is_excluded = 0 AND f.ext IN ({ext_placeholders}) {ws_clause}
        ORDER BY
            CASE WHEN f.ext IN ('.tif','.tiff','.emd','.h5oina','.dm5','.dm4','.dm3') THEN 0 ELSE 1 END ASC,
            f.is_canonical DESC,
            f.verify_weight DESC,
            f.mtime_ns DESC;
        """,
        params,
    ).fetchall()

    # Deduplicate by content_hash if already computed on files table, and prioritize raw micrographs + publication figures
    prioritized: list[sqlite3.Row] = []
    seen_hashes: set[str] = set()
    max_items = int(limit) if limit is not None else 2000

    for row in raw_rows:
        rel_path = str(row["rel_path"])
        if _is_media_spam_path(rel_path):
            continue
        excluded, _ = is_privacy_excluded(rel_path)
        if excluded:
            continue
        ext_l = str(row["ext"]).lower()
        norm_rel = "/" + rel_path.replace("\\", "/").lower() + "/"
        is_raw_micro = ext_l in MICROSCOPY_RAW_EXTS
        is_pub_fig = any(m in norm_rel for m in _HIGH_VALUE_FIG_MARKERS)

        # Avoid wasting compute on 20k generic Diffusion/EP* or COMSOL/outputs sweep PNGs unless prioritized
        if not is_raw_micro and not is_pub_fig:
            if any(
                bulk in norm_rel
                for bulk in ("/diffusion/ep", "/comsol/cu_ni_", "/comsol/comsol_models/", "/25 winter/polymers/")
            ):
                continue

        ch = row["content_hash"]
        if ch and ch in seen_hashes:
            continue
        if ch:
            seen_hashes.add(str(ch))

        prioritized.append(row)
        if len(prioritized) >= max_items:
            break

    # Build project-family map (umbrella parent_id or self) so fuzzy dHash NEVER cross-pollinates unrelated projects!
    proj_family: dict[str, str] = {}
    for prow in conn.execute("SELECT id, parent_id FROM projects;").fetchall():
        pid_k = str(prow["id"])
        proj_family[pid_k] = str(prow["parent_id"] or pid_k)

    changed_deck_families = {proj_family.get(p, p) for p in changed_deck_projects}

    # Preload existing media_assets for fast incremental skip (ZERO disk opens / Pillow / dHash when unchanged!)
    existing_media: dict[str, tuple[str, str | None, str | None, str | None]] = {}
    ex_ws_clause = "WHERE workspace_id = ?" if workspace_id else ""
    ex_params = (workspace_id,) if workspace_id else ()
    for mr in conn.execute(
        f"SELECT file_id, indexed_at, project_id, dhash, full_sha256 FROM media_assets {ex_ws_clause};",
        ex_params,
    ).fetchall():
        existing_media[str(mr["file_id"])] = (
            str(mr["indexed_at"] or ""),
            mr["project_id"],
            mr["dhash"],
            mr["full_sha256"],
        )

    pending_rows: list[sqlite3.Row] = []
    media_skipped = 0
    for row in prioritized:
        file_id = str(row["id"])
        ex = existing_media.get(file_id)
        if ex is not None and not run_ocr:
            ex_indexed_at, ex_pid, _ex_dhash, _ex_sha = ex
            file_mtime_iso = str(row["mtime_iso"] or "")
            row_pid = row["project_id"]
            row_fam = proj_family.get(str(row_pid or ""), str(row_pid or ""))
            if (
                ex_indexed_at
                and (not file_mtime_iso or ex_indexed_at >= file_mtime_iso)
                and ex_pid == row_pid
                and (not changed_deck_families or row_fam not in changed_deck_families)
            ):
                media_skipped += 1
                continue
        pending_rows.append(row)

    # Fast no-op exit when neither PPTX decks nor media files changed!
    if not pending_rows and decks_indexed == 0:
        return {
            "media_indexed": 0,
            "media_skipped": media_skipped,
            "m1_instrument_hits": 0,
            "m2_ocr_hits": 0,
            "m3_inherited_hits": 0,
            "dhash_computed": 0,
            "decks_indexed": 0,
            "slides_indexed": 0,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    # Only unzip top canonical DOCX files when there are actually new/updated media files to enrich
    if pending_rows:
        _collect_docx_embedded_media(conn, workspace_id, sha_lookup, dhash_candidates)

    media_indexed = 0
    m1_instrument_hits = 0
    m2_ocr_hits = 0
    m3_inherited_hits = 0
    dhash_computed = 0

    for row in pending_rows:
        file_id = str(row["id"])
        abs_path = Path(str(row["abs_path"]))
        if not abs_path.exists():
            continue

        rel_path = str(row["rel_path"])
        ext_l = str(row["ext"]).lower()
        media_id = make_stable_id("media", file_id)

        # M1 native instrument parsing
        meta_rec: dict[str, Any] = {
            "width_px": None,
            "height_px": None,
            "instrument_vendor": None,
            "instrument_model": None,
            "pixel_size_nm": None,
            "magnification": None,
            "accelerating_kv": None,
            "working_distance_mm": None,
            "detector": None,
            "acquisition_time": None,
            "instrument_meta": {},
        }

        if ext_l in (".tif", ".tiff"):
            meta_rec = parse_tiff_metadata(abs_path)
        elif ext_l == ".emd":
            meta_rec = parse_emd_metadata(abs_path)
        elif ext_l == ".h5oina":
            meta_rec = parse_h5oina_metadata(abs_path)
        elif ext_l in (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"):
            try:
                with Image.open(str(abs_path)) as im:
                    meta_rec["width_px"], meta_rec["height_px"] = im.size
            except Exception:
                pass
            mv_img = parse_magnification_value(abs_path.stem)
            if mv_img is not None:
                meta_rec["magnification"] = format_magnification_storage(mv_img)

        if any(
            meta_rec.get(k) is not None
            for k in ("instrument_vendor", "pixel_size_nm", "accelerating_kv", "working_distance_mm", "detector")
        ):
            m1_instrument_hits += 1

        modality = _infer_media_modality(rel_path, ext_l, meta_rec)
        selected_stream_path = meta_rec.get("selected_stream_path")
        is_diff_meta = bool(meta_rec["instrument_meta"].get("is_diffraction"))
        coordinate_space = _infer_coordinate_space(
            modality, str(row["name"] or ""), rel_path, is_diffraction=is_diff_meta
        )

        # Compute true raw-byte full_sha256 (NO size prefix!) + 64-bit dHash for M3 provenance matching
        raw_full_sha = str(row["full_sha256"] or "").strip() if "full_sha256" in row.keys() else ""
        if len(raw_full_sha) != 64:
            raw_full_sha = _compute_file_sha256(abs_path) or ""
        full_sha256: str | None = raw_full_sha or None
        content_hash = full_sha256 or (str(row["content_hash"]) if row["content_hash"] else None)

        dhash_hex: str | None = None
        if ext_l in (".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".emd"):
            # Skip full pixel decode for huge >150 MiB uncompressed panoramas during bulk pass (thumbnail is lazy!)
            if int(row["size_bytes"] or 0) <= 150 * 1024 * 1024 or ext_l == ".emd":
                prev_im = _load_safe_pil_preview(
                    abs_path,
                    ext_l,
                    max_px=128,
                    modality=modality,
                    is_diffraction=is_diff_meta,
                    selected_stream_path=selected_stream_path,
                )
                if prev_im is not None:
                    dhash_hex = compute_dhash_from_pil(prev_im)
                    if dhash_hex:
                        dhash_computed += 1

        # M2 optional CPU OCR
        ocr_text = ""
        if run_ocr and ext_l in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
            if int(row["size_bytes"] or 0) <= 80 * 1024 * 1024:
                ocr_text = run_ocr_on_image(abs_path, ext_l, modality=modality)
                if ocr_text:
                    m2_ocr_hits += 1

        # M3 Multi-Candidate Provenance & Perceptual-Hash Caption Inheritance:
        #   exact full_sha256 -> multi-candidate dHash (detecting ambiguity/ties!) -> sibling_log -> folder_context
        inherited_caption = ""
        verified_caption = ""
        context_hint = ""
        provenance_tier = "none"
        inherited_from: list[dict[str, Any]] = []
        occ_rows_to_write: list[dict[str, Any]] = []

        exact_hits = sha_lookup.get(full_sha256, []) if full_sha256 else []
        if exact_hits:
            provenance_tier = "exact_embed"
            dedup_exact: list[dict[str, Any]] = []
            seen_ec: set[tuple[str, int]] = set()
            for mrec in exact_hits:
                ckey = (str(mrec.get("container_file_id") or mrec["source_id"]), int(mrec.get("slide_number") or 0))
                if ckey in seen_ec:
                    continue
                seen_ec.add(ckey)
                dedup_exact.append(mrec)
            top_exact = dedup_exact[:5]
            tie_n = len(dedup_exact)
            sec_dist = 0 if tie_n > 1 else None
            matched_caps = [m["caption"] for m in top_exact[:3] if m.get("caption")]
            verified_caption = " | ".join(dict.fromkeys(matched_caps))[:400]
            inherited_caption = verified_caption
            m3_inherited_hits += 1
            for mrec in top_exact:
                inherited_from.append(
                    {
                        "source_kind": mrec["source_kind"],
                        "source_id": mrec["source_id"],
                        "match_method": "sha256",
                        "label": mrec["label"],
                    }
                )
                occ_rows_to_write.append(
                    {
                        "container_file_id": str(mrec.get("container_file_id") or mrec["source_id"]),
                        "slide_id": mrec.get("slide_id"),
                        "slide_number": int(mrec.get("slide_number") or 0),
                        "match_method": "sha256",
                        "match_distance": 0,
                        "second_best_distance": sec_dist,
                        "tie_count": tie_n,
                        "confidence": 1.0,
                        "evidence_state": "exact_embed",
                        "snippet": str(mrec.get("snippet") or mrec.get("caption") or "")[:300],
                    }
                )
        elif dhash_hex and dhash_candidates:
            media_pid = str(row["project_id"] or "")
            media_fam = proj_family.get(media_pid, media_pid)
            is_micro_or_diff = modality in ("tem", "sem", "fib", "ebsd", "om") or is_diff_meta
            max_dist = 4 if is_micro_or_diff else 6

            best_by_target: dict[tuple[str, int], tuple[int, dict[str, Any]]] = {}
            for cand in dhash_candidates:
                cand_pid = str(cand.get("project_id") or "")
                if media_fam and cand_pid:
                    cand_fam = proj_family.get(cand_pid, cand_pid)
                    if cand_fam != media_fam:
                        continue
                dist = hamming_distance_hex(dhash_hex, cand.get("dhash"))
                if dist <= max_dist:
                    tkey = (
                        str(cand.get("container_file_id") or cand["source_id"]),
                        int(cand.get("slide_number") or 0),
                    )
                    prev = best_by_target.get(tkey)
                    if prev is None or dist < prev[0]:
                        best_by_target[tkey] = (dist, cand)

            if best_by_target:
                ranked_cands = sorted(
                    best_by_target.values(),
                    key=lambda x: (x[0], str(x[1].get("container_file_id") or ""), int(x[1].get("slide_number") or 0)),
                )
                best_d = ranked_cands[0][0]
                sec_d = ranked_cands[1][0] if len(ranked_cands) >= 2 else None
                # Count distinct candidates tied at best_d (or within 1 bit when best_d > 0)
                tie_tol = 0 if best_d == 0 else 1
                tie_n = sum(1 for d_v, _ in ranked_cands if d_v <= best_d + tie_tol)
                margin_ok = sec_d is None or (sec_d - best_d) >= 2
                unambiguous = bool(tie_n == 1 and margin_ok and best_d <= (4 if is_micro_or_diff else 5))

                if unambiguous:
                    provenance_tier = "dhash_match"
                    ev_state = "dhash_match"
                    verified_caption = str(ranked_cands[0][1]["caption"])[:400]
                    inherited_caption = verified_caption
                    m3_inherited_hits += 1
                else:
                    provenance_tier = "dhash_ambiguous"
                    ev_state = "dhash_ambiguous"
                    verified_caption = ""
                    inherited_caption = ""
                    lead_cap = str(ranked_cands[0][1]["caption"] or "")[:160]
                    context_hint = f"疑似关联 {tie_n} 处幻灯片 (dHash Δ={best_d}) · {lead_cap}"[:300]

                for d_v, mrec in ranked_cands[:5]:
                    conf = round(max(0.15, (1.0 - float(d_v) / 16.0) / (1.0 if unambiguous else max(1.5, float(tie_n)))), 4)
                    inherited_from.append(
                        {
                            "source_kind": mrec["source_kind"],
                            "source_id": mrec["source_id"],
                            "match_method": "dhash",
                            "label": mrec["label"],
                        }
                    )
                    occ_rows_to_write.append(
                        {
                            "container_file_id": str(mrec.get("container_file_id") or mrec["source_id"]),
                            "slide_id": mrec.get("slide_id"),
                            "slide_number": int(mrec.get("slide_number") or 0),
                            "match_method": "dhash",
                            "match_distance": int(d_v),
                            "second_best_distance": int(sec_d) if sec_d is not None else None,
                            "tie_count": int(tie_n),
                            "confidence": conf,
                            "evidence_state": ev_state,
                            "snippet": str(mrec.get("snippet") or mrec.get("caption") or "")[:300],
                        }
                    )

        if provenance_tier == "none":
            sib_cap, sib_from = _find_sibling_context_caption(abs_path, rel_path)
            if sib_cap and sib_from:
                src_k = str(sib_from[0].get("source_kind") or "")
                if src_k == "sibling_log":
                    provenance_tier = "sibling_log"
                    verified_caption = sib_cap
                    inherited_caption = sib_cap
                    inherited_from = sib_from
                else:
                    provenance_tier = "folder_context"
                    verified_caption = ""
                    context_hint = sib_cap
                    inherited_caption = ""
                    inherited_from = sib_from

        conn.execute(
            """
            INSERT INTO media_assets (
                id, file_id, workspace_id, project_id, modality, format,
                width_px, height_px, content_hash, dhash,
                instrument_vendor, instrument_model, pixel_size_nm, magnification,
                accelerating_kv, working_distance_mm, detector, acquisition_time,
                instrument_meta_json, ocr_text, inherited_caption, inherited_from_json,
                vlm_caption, thumb_rel_path, indexed_at,
                full_sha256, selected_stream_path, coordinate_space,
                provenance_tier, context_hint, verified_caption
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                project_id = excluded.project_id,
                modality = excluded.modality,
                format = excluded.format,
                width_px = COALESCE(excluded.width_px, media_assets.width_px),
                height_px = COALESCE(excluded.height_px, media_assets.height_px),
                content_hash = COALESCE(excluded.content_hash, media_assets.content_hash),
                full_sha256 = COALESCE(excluded.full_sha256, media_assets.full_sha256),
                selected_stream_path = COALESCE(excluded.selected_stream_path, media_assets.selected_stream_path),
                coordinate_space = excluded.coordinate_space,
                dhash = COALESCE(excluded.dhash, media_assets.dhash),
                instrument_vendor = COALESCE(excluded.instrument_vendor, media_assets.instrument_vendor),
                instrument_model = COALESCE(excluded.instrument_model, media_assets.instrument_model),
                pixel_size_nm = COALESCE(excluded.pixel_size_nm, media_assets.pixel_size_nm),
                magnification = COALESCE(excluded.magnification, media_assets.magnification),
                accelerating_kv = COALESCE(excluded.accelerating_kv, media_assets.accelerating_kv),
                working_distance_mm = COALESCE(excluded.working_distance_mm, media_assets.working_distance_mm),
                detector = COALESCE(excluded.detector, media_assets.detector),
                acquisition_time = COALESCE(excluded.acquisition_time, media_assets.acquisition_time),
                instrument_meta_json = excluded.instrument_meta_json,
                ocr_text = CASE WHEN excluded.ocr_text != '' THEN excluded.ocr_text ELSE media_assets.ocr_text END,
                inherited_caption = excluded.inherited_caption,
                inherited_from_json = excluded.inherited_from_json,
                provenance_tier = excluded.provenance_tier,
                context_hint = excluded.context_hint,
                verified_caption = excluded.verified_caption,
                indexed_at = excluded.indexed_at;
            """,
            (
                media_id,
                file_id,
                str(row["workspace_id"]),
                row["project_id"],
                modality,
                ext_l.lstrip("."),
                meta_rec["width_px"],
                meta_rec["height_px"],
                content_hash,
                dhash_hex,
                meta_rec["instrument_vendor"],
                meta_rec["instrument_model"],
                meta_rec["pixel_size_nm"],
                meta_rec["magnification"],
                meta_rec["accelerating_kv"],
                meta_rec["working_distance_mm"],
                meta_rec["detector"],
                meta_rec["acquisition_time"],
                json.dumps(meta_rec["instrument_meta"], ensure_ascii=False),
                ocr_text,
                inherited_caption,
                json.dumps(inherited_from, ensure_ascii=False),
                now,
                full_sha256,
                selected_stream_path,
                coordinate_space,
                provenance_tier,
                context_hint,
                verified_caption,
            ),
        )

        # Persist multi-candidate provenance rows into media_occurrences
        conn.execute("DELETE FROM media_occurrences WHERE media_id = ?;", (media_id,))
        for occ in occ_rows_to_write:
            conn.execute(
                """
                INSERT INTO media_occurrences (
                    media_id, container_file_id, slide_id, slide_number,
                    match_method, match_distance, second_best_distance, tie_count,
                    confidence, evidence_state, snippet, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_id, container_file_id, slide_number, match_method) DO UPDATE SET
                    slide_id = excluded.slide_id,
                    match_distance = excluded.match_distance,
                    second_best_distance = excluded.second_best_distance,
                    tie_count = excluded.tie_count,
                    confidence = excluded.confidence,
                    evidence_state = excluded.evidence_state,
                    snippet = excluded.snippet,
                    created_at = excluded.created_at;
                """,
                (
                    media_id,
                    occ["container_file_id"],
                    occ["slide_id"],
                    occ["slide_number"],
                    occ["match_method"],
                    occ["match_distance"],
                    occ["second_best_distance"],
                    occ["tie_count"],
                    occ["confidence"],
                    occ["evidence_state"],
                    occ["snippet"],
                    now,
                ),
            )

        # Upsert rich multimodal record into search_docs
        search_payload = dict(meta_rec)
        search_payload.update(
            {
                "modality": modality,
                "name": str(row["name"]),
                "rel_path": rel_path,
                "verified_caption": verified_caption,
                "inherited_caption": inherited_caption,
                "context_hint": context_hint,
                "ocr_text": ocr_text,
                "vlm_caption": "",
            }
        )
        subtitle, abstract, body = _build_media_search_text(search_payload)
        upsert_search_doc(
            conn,
            entity_kind="media",
            entity_id=media_id,
            workspace_id=str(row["workspace_id"]),
            project_id=str(row["project_id"] or ""),
            domain=str(row["domain"] or "research"),
            modality="media",
            title=str(row["name"]),
            subtitle=subtitle,
            abstract=abstract,
            body=body,
            jieba_tokens=tokenize_bilingual(f"{row['name']} {subtitle} {body}"),
            rel_path=rel_path,
            abs_path=str(abs_path),
            verify_weight=float(row["verify_weight"] or 0.65),
            is_canonical=int(row["is_canonical"] or 0),
            is_excluded=0,
            updated_at=str(row["mtime_iso"] or now),
            content_hash=content_hash or "",
        )

        media_indexed += 1
        if media_indexed % 100 == 0:
            conn.commit()

    # Refresh project media_count & slide_count summaries cleanly
    conn.execute(
        """
        UPDATE projects SET
            media_count = (SELECT COUNT(*) FROM media_assets m WHERE m.project_id = projects.id),
            slide_count = (SELECT COUNT(*) FROM ppt_slides s WHERE s.project_id = projects.id);
        """
    )
    conn.commit()

    return {
        "media_indexed": media_indexed,
        "media_skipped": media_skipped,
        "m1_instrument_hits": m1_instrument_hits,
        "m2_ocr_hits": m2_ocr_hits,
        "m3_inherited_hits": m3_inherited_hits,
        "dhash_computed": dhash_computed,
        "decks_indexed": decks_indexed,
        "slides_indexed": slides_indexed,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# M4: Optional fastembed + sqlite-vec dense text embeddings
# ---------------------------------------------------------------------------

_FASTEMBED_MODEL: Any = None
_FASTEMBED_MODEL_NAME: str | None = None


def _fastembed_module_enabled(settings: dict[str, Any] | None = None) -> bool:
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        try:
            return bool(fn("fastembed", settings))
        except Exception:
            return False
    return False


def _libreoffice_module_enabled(settings: dict[str, Any] | None = None) -> bool:
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        try:
            return bool(fn("libreoffice", settings))
        except Exception:
            return False
    return False


def get_fastembed_model(model_name: str | None = None, local_files_only: bool = False) -> tuple[Any | None, str | None]:
    """Load `fastembed.TextEmbedding` gracefully without crashing when disabled, offline, or uncached."""
    global _FASTEMBED_MODEL, _FASTEMBED_MODEL_NAME
    if not _fastembed_module_enabled():
        return None, "fastembed_module_disabled"
    target = model_name or DEFAULT_EMBEDDING_MODEL
    if _FASTEMBED_MODEL is not None and _FASTEMBED_MODEL_NAME == target:
        return _FASTEMBED_MODEL, None
    try:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]
    except Exception as exc:
        return None, f"fastembed_import_error:{type(exc).__name__}"

    try:
        kwargs: dict[str, Any] = {"model_name": target}
        if local_files_only:
            kwargs["local_files_only"] = True
        _FASTEMBED_MODEL = TextEmbedding(**kwargs)
        _FASTEMBED_MODEL_NAME = target
        return _FASTEMBED_MODEL, None
    except Exception as exc:
        return None, f"fastembed_load_error:{type(exc).__name__}: {str(exc)[:160]}"


def build_embeddings(
    conn: sqlite3.Connection,
    limit: int = 500,
) -> dict[str, Any]:
    """Optional Tier-2 `fastembed` + `sqlite-vec` embedding builder.

    Binding signature per ARCHITECTURE.md §2:
      `build_embeddings(conn: sqlite3.Connection, limit: int = 500) -> dict[str, Any]`
    Returns `{enabled: False, reason: ...}` cleanly if unavailable or offline without cache.
    """
    settings = load_settings()
    if not _fastembed_module_enabled(settings):
        return {"enabled": False, "embedded": 0, "reason": "fastembed_module_disabled"}
    model_name = str(settings.get("embedding_model") or DEFAULT_EMBEDDING_MODEL)
    dim = int(settings.get("embedding_dim") or DEFAULT_EMBEDDING_DIM)
    offline = bool(settings.get("offline_mode", False))

    if not ensure_vec_table(conn, dim=dim):
        return {"enabled": False, "embedded": 0, "reason": "sqlite_vec_unavailable"}

    model, err = get_fastembed_model(model_name=model_name, local_files_only=offline)
    if model is None:
        return {"enabled": False, "embedded": 0, "reason": err or "fastembed_unavailable"}

    rows = conn.execute(
        """
        SELECT s.doc_id, s.title, s.abstract, s.body
        FROM search_docs s
        LEFT JOIN docs_vec v ON v.doc_id = s.doc_id
        WHERE s.is_excluded = 0 AND v.doc_id IS NULL
        ORDER BY s.verify_weight DESC, s.doc_id DESC
        LIMIT ?;
        """,
        (int(limit),),
    ).fetchall()

    if not rows:
        return {"enabled": True, "embedded": 0, "model": model_name, "dim": dim, "reason": "up_to_date"}

    t0 = time.perf_counter()
    texts = [
        f"{r['title']} {r['abstract']} {str(r['body'] or '')[:600]}".strip()
        for r in rows
    ]
    doc_ids = [int(r["doc_id"]) for r in rows]

    embedded = 0
    try:
        vectors = list(model.embed(texts, batch_size=32))
        for doc_id, vec in zip(doc_ids, vectors):
            vals = [float(x) for x in vec]
            if len(vals) != dim:
                continue
            blob = struct.pack(f"{dim}f", *vals)
            conn.execute(
                "INSERT OR REPLACE INTO docs_vec(doc_id, embedding) VALUES (?, ?);",
                (doc_id, blob),
            )
            embedded += 1
        conn.commit()
    except Exception as exc:
        return {
            "enabled": False,
            "embedded": embedded,
            "reason": f"embed_runtime_error:{type(exc).__name__}: {str(exc)[:160]}",
        }

    return {
        "enabled": True,
        "embedded": embedded,
        "model": model_name,
        "dim": dim,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# Lazy PPTX Embedded Slide Image Cache & Fast Idempotent Metadata Repair
# ---------------------------------------------------------------------------


def ensure_slide_embedded_image(
    abs_path: Path,
    file_id: str,
    slide_no: int,
    idx: int,
    *,
    rel_path: str = "",
    max_px: int = 1280,
) -> Path | None:
    """Extract and cache the `idx`-th embedded picture from a `.pptx` slide as WebP/PNG."""
    ensure_atlas_dirs()
    excluded, _ = is_privacy_excluded(rel_path or str(abs_path))
    if excluded or slide_no < 1 or idx < 0:
        return None

    webp_path = THUMBS_DIR / f"slide_{file_id}_{int(slide_no)}_{int(idx)}.webp"
    if webp_path.exists() and webp_path.stat().st_size > 0:
        return webp_path
    png_path = THUMBS_DIR / f"slide_{file_id}_{int(slide_no)}_{int(idx)}.png"
    if png_path.exists() and png_path.stat().st_size > 0:
        return png_path

    raw_bytes, ext = extract_pptx_slide_embedded_image_bytes(
        abs_path, int(slide_no), int(idx), rel_path=rel_path
    )
    if not raw_bytes:
        return None

    try:
        im: Image.Image | None = None
        if ext in (".tif", ".tiff"):
            import numpy as np
            import tifffile

            with tifffile.TiffFile(io.BytesIO(raw_bytes)) as tf:
                page = tf.pages[0]
                shape = page.shape
                h_px = int(shape[0]) if len(shape) >= 2 else 0
                w_px = int(shape[1]) if len(shape) >= 2 else 0
                if h_px * w_px <= 0 or h_px * w_px > MAX_THUMBNAIL_PIXELS:
                    return None
                arr = page.asarray()
                step = max(1, max(h_px, w_px) // (max_px * 2))
                sub = arr[::step, ::step] if arr.ndim == 2 else (arr[::step, ::step, :3] if arr.shape[2] >= 3 else arr[0, ::step, ::step])
                u8 = _stretch_array_to_uint8(sub)
                im = Image.fromarray(u8, mode="L").convert("RGB") if u8.ndim == 2 else Image.fromarray(u8[:, :, :3], mode="RGB")
        else:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                w, h = opened.size
                if w * h <= 0 or w * h > MAX_THUMBNAIL_PIXELS:
                    return None
                if opened.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
                    import numpy as np

                    u8 = _stretch_array_to_uint8(np.asarray(opened))
                    im = Image.fromarray(u8, mode="L").convert("RGB")
                elif opened.mode in ("RGBA", "LA", "P"):
                    rgba = opened.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    im = bg
                else:
                    im = opened.convert("RGB")

        if im is None:
            return None
        im.thumbnail((max_px, max_px))
        try:
            im.save(str(webp_path), format="WEBP", quality=86, method=4)
            return webp_path
        except Exception:
            im.save(str(png_path), format="PNG", optimize=True)
            return png_path
    except Exception:
        return None


def repair_media_metadata(conn: sqlite3.Connection) -> dict[str, Any]:
    """Idempotent <1s DB repair fixing TEM diffraction scales, vendor duplicates, cross-project dHash leaks, black .emd thumbs, provenance tiers, coordinate_space, and \\x0b captions."""
    t0 = time.perf_counter()
    conn.execute("PRAGMA busy_timeout = 30000;")
    ensure_migrations(conn)
    diffraction_fixed = 0
    vendor_deduped = 0
    mags_repaired = 0
    captions_cleaned = 0
    cross_project_cleaned = 0
    black_thumbs_purged = 0
    slides_cleaned = 0
    media_repaired = 0

    # Project family lookup (umbrella parent_id or self) + slide->project map for cross-project dHash audit
    proj_family: dict[str, str] = {}
    for prow in conn.execute("SELECT id, parent_id FROM projects;").fetchall():
        pid_k = str(prow["id"])
        proj_family[pid_k] = str(prow["parent_id"] or pid_k)
    slide_proj_map: dict[str, str] = {
        str(sr["id"]): str(sr["project_id"] or "")
        for sr in conn.execute("SELECT id, project_id FROM ppt_slides;").fetchall()
    }
    docx_proj_map: dict[str, str] = {
        str(fr["id"]): str(fr["project_id"] or "")
        for fr in conn.execute("SELECT id, project_id FROM files WHERE ext = '.docx';").fetchall()
    }

    rows = conn.execute(
        """
        SELECT m.id, m.file_id, m.project_id, m.modality, m.format, m.pixel_size_nm,
               m.instrument_vendor, m.instrument_model, m.magnification,
               m.accelerating_kv, m.working_distance_mm, m.detector,
               m.instrument_meta_json, m.inherited_caption, m.inherited_from_json,
               m.ocr_text, m.vlm_caption,
               m.full_sha256, m.coordinate_space, m.provenance_tier, m.context_hint, m.verified_caption,
               f.name, f.rel_path, f.abs_path, f.full_sha256 AS file_full_sha256
        FROM media_assets m
        JOIN files f ON f.id = m.file_id;
        """
    ).fetchall()

    for r in rows:
        mid = str(r["id"])
        fname = str(r["name"] or "")
        m_pid = str(r["project_id"] or "")
        m_fam = proj_family.get(m_pid, m_pid)
        orig_px = r["pixel_size_nm"]
        orig_v = r["instrument_vendor"]
        orig_m = r["instrument_model"]
        orig_cap = str(r["inherited_caption"] or "")
        orig_from_json = str(r["inherited_from_json"] or "[]")
        try:
            orig_from = json.loads(orig_from_json)
            if not isinstance(orig_from, list):
                orig_from = []
        except Exception:
            orig_from = []
        try:
            meta = json.loads(r["instrument_meta_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}

        changed = False
        new_cap = orig_cap
        new_from = orig_from

        # 1. Diffraction & pixel_size_nm physical sanity check
        san_px, is_diff, cam_mm = _detect_diffraction_and_sanitize_px(
            fname,
            float(orig_px) if orig_px is not None else None,
            pixel_unit=str(meta.get("pixel_unit") or ""),
        )
        if is_diff and (orig_px is not None or not meta.get("is_diffraction")):
            if cam_mm is None and str(r["format"]).lower() == "emd":
                ap = Path(str(r["abs_path"]))
                if ap.exists():
                    try:
                        parsed = parse_emd_metadata(ap)
                        cam_mm = parsed["instrument_meta"].get("camera_length_mm")
                        if parsed["instrument_meta"].get("reciprocal_pixel_inv_nm"):
                            meta["reciprocal_pixel_inv_nm"] = parsed["instrument_meta"]["reciprocal_pixel_inv_nm"]
                    except Exception:
                        pass
            meta["is_diffraction"] = True
            if cam_mm is not None:
                meta["camera_length_mm"] = cam_mm
            orig_px = None
            diffraction_fixed += 1
            changed = True
        elif san_px != orig_px:
            orig_px = san_px
            changed = True

        # 2. Vendor/model dedup
        new_v, new_m = clean_vendor_model(orig_v, orig_m)
        if new_v != orig_v or new_m != orig_m:
            vendor_deduped += 1
            changed = True

        # 2b. Repair scientific-notation (`1.0581e+06X`), decimal (`5472.49X`), or corrupted `<50` TEM/STEM magnifications
        orig_mag = str(r["magnification"]) if r["magnification"] is not None else None
        new_mag = orig_mag
        if orig_mag:
            mag_v = parse_magnification_value(orig_mag)
            fn_mag_v = parse_magnification_value(fname)
            is_tem_stem = str(r["modality"] or "").lower() in ("tem", "sem", "fib")
            if is_tem_stem and (mag_v is None or mag_v < 50.0) and fn_mag_v is not None and fn_mag_v >= 50.0:
                mag_v = fn_mag_v
            if mag_v is not None:
                clean_mag = format_magnification_storage(mag_v)
                if clean_mag != orig_mag:
                    new_mag = clean_mag
                    mags_repaired += 1
                    changed = True
        elif not meta.get("is_diffraction"):
            fn_mag_v = parse_magnification_value(fname)
            if fn_mag_v is not None:
                new_mag = format_magnification_storage(fn_mag_v)
                mags_repaired += 1
                changed = True

        # 3a. Purge cross-project fuzzy dHash misinheritance across unrelated projects
        if orig_from and m_fam:
            kept_from: list[dict[str, Any]] = []
            dropped_any = False
            for src_item in orig_from:
                if not isinstance(src_item, dict):
                    continue
                skind = str(src_item.get("source_kind") or "")
                smethod = str(src_item.get("match_method") or "")
                sid_ref = str(src_item.get("source_id") or "")
                if smethod == "dhash" and skind in ("ppt_slide", "docx"):
                    src_pid = slide_proj_map.get(sid_ref, "") if skind == "ppt_slide" else docx_proj_map.get(sid_ref, "")
                    src_fam = proj_family.get(src_pid, src_pid)
                    if src_fam and src_fam != m_fam:
                        dropped_any = True
                        continue
                kept_from.append(src_item)
            if dropped_any:
                cross_project_cleaned += 1
                changed = True
                if kept_from:
                    new_from = kept_from
                else:
                    sib_cap, sib_from = _find_sibling_context_caption(
                        Path(str(r["abs_path"])), str(r["rel_path"] or "")
                    )
                    new_cap = sib_cap
                    new_from = sib_from

        # 3b. Caption vertical tabs & duplicated prefix cleanup
        if new_cap:
            cleaned_c = clean_slide_caption(new_cap, "", max_len=400)
            if cleaned_c != new_cap:
                new_cap = cleaned_c
                captions_cleaned += 1
                changed = True

        # 3b-ii. Backfill v1.1.0 coordinate_space, full_sha256, provenance_tier, verified_caption, context_hint
        new_coord_space = _infer_coordinate_space(
            str(r["modality"] or "other"),
            fname,
            str(r["rel_path"] or ""),
            is_diffraction=bool(meta.get("is_diffraction")),
        )
        new_full_sha = r["full_sha256"] or r["file_full_sha256"]
        cur_ptier = str(r["provenance_tier"] or "")
        cur_vcap = str(r["verified_caption"] or "")
        cur_chint = str(r["context_hint"] or "")

        new_ptier = cur_ptier
        new_vcap = cur_vcap
        new_chint = cur_chint
        if not new_ptier:
            if new_from:
                first_src = new_from[0] if isinstance(new_from[0], dict) else {}
                sk = str(first_src.get("source_kind") or "")
                sm = str(first_src.get("match_method") or "")
                if sk in ("ppt_slide", "docx") and sm == "sha256":
                    new_ptier = "exact_embed"
                    new_vcap = new_cap
                    new_chint = ""
                elif sk in ("ppt_slide", "docx") and sm == "dhash":
                    new_ptier = "dhash_match"
                    new_vcap = new_cap
                    new_chint = ""
                elif sk == "sibling_log":
                    new_ptier = "sibling_log"
                    new_vcap = new_cap
                    new_chint = ""
                elif sk == "folder_context":
                    new_ptier = "folder_context"
                    new_vcap = ""
                    new_chint = new_cap
                    new_cap = ""
                else:
                    new_ptier = "none"
            else:
                new_ptier = "none"

        if (
            new_coord_space != (r["coordinate_space"] or "")
            or new_full_sha != r["full_sha256"]
            or new_ptier != cur_ptier
            or new_vcap != cur_vcap
            or new_chint != cur_chint
        ):
            changed = True

        # 3c. Purge stale pitch-black .emd thumbnails OR broken placeholder TIFF thumbnails (e.g. LZW TIFFs)
        fmt_low = str(r["format"]).lower()
        if fmt_low in ("emd", "tif", "tiff") and THUMBS_DIR.exists():
            for cached_p in THUMBS_DIR.glob(f"{mid}_*"):
                if cached_p.suffix.lower() not in (".webp", ".jpg", ".jpeg"):
                    continue
                try:
                    with Image.open(str(cached_p)) as cim:
                        if fmt_low == "emd":
                            cm, cs = _pil_luma_stats(cim)
                            if cm < 14.0 or cs < 4.0:
                                cached_p.unlink(missing_ok=True)
                                black_thumbs_purged += 1
                        else:
                            # Detect Voyager fallback placeholder border pixel (~(56,189,248) at (12,12) on dark (18,24,33) bg)
                            rgb_im = cim.convert("RGB")
                            if rgb_im.width >= 20 and rgb_im.height >= 20:
                                p_bg = rgb_im.getpixel((4, 4))
                                p_bd = rgb_im.getpixel((12, 12))
                                if (
                                    abs(p_bg[0] - 18) <= 8
                                    and abs(p_bg[1] - 24) <= 8
                                    and abs(p_bg[2] - 33) <= 8
                                    and p_bd[2] > 180
                                    and p_bd[1] > 130
                                ):
                                    cached_p.unlink(missing_ok=True)
                                    black_thumbs_purged += 1
                except Exception:
                    try:
                        cached_p.unlink(missing_ok=True)
                        black_thumbs_purged += 1
                    except Exception:
                        pass

        if changed:
            media_repaired += 1
            meta_json = json.dumps(meta, ensure_ascii=False)
            new_from_json = json.dumps(new_from, ensure_ascii=False)
            conn.execute(
                """
                UPDATE media_assets SET
                    pixel_size_nm = ?,
                    magnification = ?,
                    instrument_vendor = ?,
                    instrument_model = ?,
                    instrument_meta_json = ?,
                    inherited_caption = ?,
                    inherited_from_json = ?,
                    full_sha256 = ?,
                    coordinate_space = ?,
                    provenance_tier = ?,
                    context_hint = ?,
                    verified_caption = ?
                WHERE id = ?;
                """,
                (
                    orig_px, new_mag, new_v, new_m, meta_json, new_cap, new_from_json,
                    new_full_sha, new_coord_space, new_ptier, new_chint, new_vcap,
                    mid,
                ),
            )
            payload = {
                "modality": r["modality"],
                "name": fname,
                "rel_path": str(r["rel_path"] or ""),
                "instrument_vendor": new_v,
                "instrument_model": new_m,
                "magnification": new_mag,
                "accelerating_kv": r["accelerating_kv"],
                "pixel_size_nm": orig_px,
                "working_distance_mm": r["working_distance_mm"],
                "detector": r["detector"],
                "instrument_meta": meta,
                "verified_caption": new_vcap,
                "inherited_caption": new_cap,
                "context_hint": new_chint,
                "ocr_text": str(r["ocr_text"] or ""),
                "vlm_caption": str(r["vlm_caption"] or ""),
            }
            sub, abs_txt, body_txt = _build_media_search_text(payload)
            conn.execute(
                """
                UPDATE search_docs SET subtitle = ?, abstract = ?, body = ?
                WHERE entity_kind = 'media' AND entity_id = ?;
                """,
                (sub, abs_txt, body_txt, mid),
            )
            if media_repaired % 50 == 0:
                conn.commit()

    # 4. Clean ppt_slides vertical tabs & bare slide-number titles
    slide_rows = conn.execute(
        "SELECT id, slide_no, title, body_text, speaker_notes, tables_text FROM ppt_slides;"
    ).fetchall()
    for sr in slide_rows:
        sid = str(sr["id"])
        sno = int(sr["slide_no"])
        ot = str(sr["title"] or "")
        ob = str(sr["body_text"] or "")
        on = str(sr["speaker_notes"] or "")
        otbl = str(sr["tables_text"] or "")

        nb = clean_text(ob, 8000)
        nn = clean_text(on, 4000)
        ntbl = clean_text(otbl, 4000)
        nt = clean_inline_text(ot, 260)
        if (not nt or re.match(r"^\d{1,3}$", nt)) and nb:
            for ln in nb.splitlines():
                c = clean_inline_text(ln, 160)
                if 2 <= len(c) <= 140 and not re.match(r"^\d{1,3}$", c):
                    nt = c
                    break
        if re.match(r"^\d{1,3}$", nt):
            nt = f"Slide {sno}"

        if nt != ot or nb != ob or nn != on or ntbl != otbl:
            slides_cleaned += 1
            conn.execute(
                """
                UPDATE ppt_slides SET title = ?, body_text = ?, speaker_notes = ?, tables_text = ?
                WHERE id = ?;
                """,
                (nt, nb, nn, ntbl, sid),
            )
            conn.execute(
                """
                UPDATE search_docs SET title = ?, abstract = ?
                WHERE entity_kind = 'slide' AND entity_id = ?;
                """,
                (nt[:240], clean_inline_text(nt or nb, 220), sid),
            )
            if slides_cleaned % 50 == 0:
                conn.commit()

    # 5. Repair bare-numeric PPTX file abstracts (e.g. 'Presentation (6 slides): 26; 27; 28; 29')
    from .extractors import is_bare_numeric_pptx_abstract

    deck_abstracts_cleaned = 0
    pptx_file_rows = conn.execute(
        """
        SELECT id, name, one_line_abstract
        FROM files
        WHERE ext IN ('.pptx', '.ppt') AND is_excluded = 0;
        """
    ).fetchall()
    for pf in pptx_file_rows:
        fid = str(pf["id"])
        orig_abs = str(pf["one_line_abstract"] or "")
        if not (is_bare_numeric_pptx_abstract(orig_abs) or "\x0b" in orig_abs):
            continue
        sl_rows = conn.execute(
            "SELECT slide_no, title FROM ppt_slides WHERE file_id = ? ORDER BY slide_no ASC;",
            (fid,),
        ).fetchall()
        if not sl_rows:
            continue
        real_titles = [
            clean_inline_text(str(s["title"] or ""), 120)
            for s in sl_rows
            if s["title"]
            and not re.match(r"^\d{1,3}$", str(s["title"]).strip())
            and not re.match(r"^Slide\s+\d+$", str(s["title"]).strip())
        ]
        if real_titles:
            new_abs = f"Presentation ({len(sl_rows)} slides): {'; '.join(real_titles[:4])}"[:240]
        else:
            new_abs = f"Presentation ({len(sl_rows)} slides): {Path(str(pf['name'] or '')).stem}"[:240]
        if new_abs != orig_abs:
            deck_abstracts_cleaned += 1
            conn.execute(
                "UPDATE files SET one_line_abstract = ? WHERE id = ?;",
                (new_abs, fid),
            )
            conn.execute(
                "UPDATE search_docs SET abstract = ? WHERE entity_kind = 'file' AND entity_id = ?;",
                (new_abs, fid),
            )
            if deck_abstracts_cleaned % 50 == 0:
                conn.commit()

    # 6. Strictly reconcile search_docs.is_canonical with files.is_canonical for slides & media
    c1 = conn.execute(
        """
        UPDATE search_docs
        SET is_canonical = (
            SELECT f.is_canonical FROM ppt_slides s JOIN files f ON f.id = s.file_id
            WHERE s.id = search_docs.entity_id
        )
        WHERE entity_kind = 'slide'
          AND EXISTS (
              SELECT 1 FROM ppt_slides s JOIN files f ON f.id = s.file_id
              WHERE s.id = search_docs.entity_id AND f.is_canonical != search_docs.is_canonical
          );
        """
    ).rowcount
    c2 = conn.execute(
        """
        UPDATE search_docs
        SET is_canonical = (
            SELECT f.is_canonical FROM media_assets m JOIN files f ON f.id = m.file_id
            WHERE m.id = search_docs.entity_id
        )
        WHERE entity_kind = 'media'
          AND EXISTS (
              SELECT 1 FROM media_assets m JOIN files f ON f.id = m.file_id
              WHERE m.id = search_docs.entity_id AND f.is_canonical != search_docs.is_canonical
          );
        """
    ).rowcount
    canonical_synced = max(0, int(c1 or 0)) + max(0, int(c2 or 0))

    conn.commit()
    return {
        "media_repaired": media_repaired,
        "diffraction_fixed": diffraction_fixed,
        "vendor_deduped": vendor_deduped,
        "mags_repaired": mags_repaired,
        "captions_cleaned": captions_cleaned,
        "cross_project_cleaned": cross_project_cleaned,
        "black_thumbs_purged": black_thumbs_purged,
        "slides_cleaned": slides_cleaned,
        "deck_abstracts_cleaned": deck_abstracts_cleaned,
        "canonical_synced": canonical_synced,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# Two-Tier 16:9 PPTX Slide Page Thumbnails (Fast Pillow Tier + LibreOffice Pre-Render)
# ---------------------------------------------------------------------------

_FONT_CACHE: dict[tuple[str, int], Any] = {}


def _load_cjk_font(size: int, bold: bool = False) -> Any:
    key = ("b" if bold else "r", int(size))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = (
        ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/segoeuib.ttf")
        if bold
        else ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/segoeui.ttf")
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                font = ImageFont.truetype(fp, size=size)
                _FONT_CACHE[key] = font
                return font
            except Exception:
                continue
    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _decode_embedded_pil(raw_bytes: bytes, ext: str, max_px: int = 340) -> Image.Image | None:
    if not raw_bytes:
        return None
    try:
        if ext in (".tif", ".tiff"):
            import numpy as np
            import tifffile

            with tifffile.TiffFile(io.BytesIO(raw_bytes)) as tf:
                page = tf.pages[0]
                shape = page.shape
                h_px = int(shape[0]) if len(shape) >= 2 else 0
                w_px = int(shape[1]) if len(shape) >= 2 else 0
                if h_px * w_px <= 0 or h_px * w_px > MAX_THUMBNAIL_PIXELS:
                    return None
                arr = page.asarray()
                step = max(1, max(h_px, w_px) // (max_px * 2))
                sub = (
                    arr[::step, ::step]
                    if arr.ndim == 2
                    else (arr[::step, ::step, :3] if arr.shape[2] >= 3 else arr[0, ::step, ::step])
                )
                u8 = _stretch_array_to_uint8(sub)
                im = Image.fromarray(u8, mode="L").convert("RGB") if u8.ndim == 2 else Image.fromarray(u8[:, :, :3], mode="RGB")
        else:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                w, h = opened.size
                if w * h <= 0 or w * h > MAX_THUMBNAIL_PIXELS:
                    return None
                if opened.mode in ("RGBA", "LA", "P"):
                    rgba = opened.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    im = bg
                else:
                    im = opened.convert("RGB")
        im.thumbnail((max_px, max_px))
        return im
    except Exception:
        return None


def _wrap_cjk_lines(text: str, max_chars: int, max_lines: int) -> list[str]:
    clean = clean_inline_text(text, max_chars * (max_lines + 1))
    if not clean:
        return []
    lines: list[str] = []
    cur = ""
    for ch in clean:
        cur += ch
        if len(cur) >= max_chars:
            lines.append(cur.strip())
            cur = ""
            if len(lines) >= max_lines:
                break
    if cur.strip() and len(lines) < max_lines:
        lines.append(cur.strip())
    if len(lines) == max_lines and len(clean) > max_chars * max_lines:
        lines[-1] = lines[-1][: max(1, max_chars - 1)] + "…"
    return lines


def ensure_slide_page_thumb(
    conn: sqlite3.Connection,
    file_id: str,
    slide_no: int,
    *,
    width: int = 360,
    height: int = 202,
) -> Path | None:
    """Serve revision-aware, quality-tagged 16:9 WebP slide thumbnail (rendered first, reconstructed Pillow fallback)."""
    ensure_atlas_dirs()
    if slide_no < 1:
        return None

    try:
        frow = conn.execute(
            "SELECT id, name, rel_path, abs_path, ext, is_excluded, size_bytes, mtime_ns, source_revision FROM files WHERE id = ?;",
            (file_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        frow = conn.execute(
            "SELECT id, name, rel_path, abs_path, ext, is_excluded, size_bytes, mtime_ns, NULL AS source_revision FROM files WHERE id = ?;",
            (file_id,),
        ).fetchone()
    if frow is None or int(frow["is_excluded"] or 0) == 1:
        return None
    rel_p = str(frow["rel_path"] or "")
    excluded, _ = is_privacy_excluded(rel_p)
    if excluded:
        return None

    abs_p = Path(str(frow["abs_path"]))
    rev = _make_file_revision(frow["size_bytes"], frow["mtime_ns"], frow["source_revision"])
    rtag = _rev_cache_tag(rev)

    # 1. Prefer revision-matched LibreOffice rendered cache
    rendered_path = THUMBS_DIR / f"slide_rendered_{file_id}_{rtag}_{int(slide_no)}.webp"
    if rendered_path.exists() and rendered_path.stat().st_size > 0:
        return rendered_path

    # 2. Legacy LibreOffice rendered cache ONLY when .lo_ok marker exists and is not older than the PPTX file!
    legacy_marker = THUMBS_DIR / f"slide_page_{file_id}.lo_ok"
    legacy_path = THUMBS_DIR / f"slide_page_{file_id}_{int(slide_no)}.webp"
    if legacy_marker.exists() and legacy_path.exists() and legacy_path.stat().st_size > 0:
        is_stale = False
        if abs_p.exists():
            try:
                is_stale = abs_p.stat().st_mtime > (legacy_marker.stat().st_mtime + 2.0)
            except OSError:
                is_stale = False
        if not is_stale:
            return legacy_path

    # 3. Revision-matched reconstructed (Fast-Tier Pillow) cache — kept strictly separate from rendered!
    out_path = THUMBS_DIR / f"slide_reconstructed_{file_id}_{rtag}_{int(slide_no)}.webp"
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    srow = conn.execute(
        "SELECT title, body_text, tables_text FROM ppt_slides WHERE file_id = ? AND slide_no = ?;",
        (file_id, int(slide_no)),
    ).fetchone()
    deck_name = str(frow["name"] or "")
    slide_title = clean_inline_text(str(srow["title"] or ""), 120) if srow else ""
    body_text = str(srow["body_text"] or "") if srow else ""
    if not slide_title or re.match(r"^\d{1,3}$", slide_title):
        for ln in body_text.splitlines():
            c = clean_inline_text(ln, 120)
            if 2 <= len(c) <= 120 and not re.match(r"^\d{1,3}$", c):
                slide_title = c
                break
    if not slide_title:
        slide_title = Path(deck_name).stem or f"Slide {slide_no}"

    # Try extracting up to 2 embedded pictures from this slide
    embed_ims: list[Image.Image] = []
    if str(frow["ext"]).lower() == ".pptx" and abs_p.exists():
        for idx in range(2):
            raw_b, ext_i = extract_pptx_slide_embedded_image_bytes(abs_p, int(slide_no), idx, rel_path=rel_p)
            if not raw_b:
                break
            eim = _decode_embedded_pil(raw_b, ext_i or ".png", max_px=340)
            if eim is not None:
                embed_ims.append(eim)

    # Compose crisp 360x202 16:9 Voyager slide card
    canvas = Image.new("RGB", (width, height), color=(250, 250, 248))
    draw = ImageDraw.Draw(canvas)
    # Subtle top accent bar & crisp light slide frame
    draw.rectangle([0, 0, width, 4], fill=(15, 118, 110))
    draw.rectangle([0, 4, width - 1, height - 1], outline=(226, 232, 240), width=1)

    font_title = _load_cjk_font(13, bold=True)
    font_body = _load_cjk_font(10, bold=False)
    font_badge = _load_cjk_font(10, bold=True)

    # Top-right page badge
    badge_txt = f"P{int(slide_no):02d}"
    draw.rounded_rectangle([width - 42, 10, width - 10, 28], radius=4, fill=(240, 253, 250), outline=(153, 246, 228))
    draw.text((width - 35, 13), badge_txt, fill=(15, 118, 110), font=font_badge)

    # Header title starts cleanly at y=52 so top-left/top-right UI badges never obscure cover titles!
    title_lines = _wrap_cjk_lines(slide_title, max_chars=23, max_lines=2)
    ty = 52
    for tl in title_lines:
        draw.text((12, ty), tl, fill=(15, 23, 42), font=font_title)
        ty += 16
    sep_y = max(72, ty + 4)
    draw.line([(12, sep_y), (width - 12, sep_y)], fill=(226, 232, 240), width=1)

    content_top = sep_y + 7
    content_h = height - content_top - 10

    if len(embed_ims) == 1:
        eim = embed_ims[0]
        # If slide has little text, let embedded figure dominate nicely; else split text left + image right
        body_clean = [
            clean_inline_text(ln, 60)
            for ln in body_text.splitlines()
            if clean_inline_text(ln, 60)
            and clean_inline_text(ln, 60).lower() != slide_title.lower()
            and not re.match(r"^\d{1,3}$", clean_inline_text(ln, 60))
        ]
        if len(body_clean) >= 2:
            # Left text column + right framed figure
            by = content_top
            for bl in body_clean[:5]:
                for wl in _wrap_cjk_lines(f"• {bl}", 16, 1):
                    if by + 13 < height - 10:
                        draw.text((12, by), wl, fill=(71, 85, 105), font=font_body)
                        by += 15
            box_x, box_y, box_w, box_h = 178, content_top, width - 190, content_h
        else:
            box_x, box_y, box_w, box_h = 12, content_top, width - 24, content_h
        fitted = eim.copy()
        fitted.thumbnail((max(32, box_w), max(32, box_h)))
        px = box_x + (box_w - fitted.width) // 2
        py = box_y + (box_h - fitted.height) // 2
        draw.rectangle([box_x, box_y, box_x + box_w, box_y + box_h], fill=(248, 250, 252), outline=(226, 232, 240))
        canvas.paste(fitted, (px, py))
    elif len(embed_ims) >= 2:
        half_w = (width - 30) // 2
        for i, eim in enumerate(embed_ims[:2]):
            bx = 12 + i * (half_w + 6)
            fitted = eim.copy()
            fitted.thumbnail((max(32, half_w - 4), max(32, content_h - 4)))
            px = bx + (half_w - fitted.width) // 2
            py = content_top + (content_h - fitted.height) // 2
            draw.rectangle([bx, content_top, bx + half_w, content_top + content_h], fill=(248, 250, 252), outline=(226, 232, 240))
            canvas.paste(fitted, (px, py))
    else:
        # Clean typographic scientific slide preview
        body_clean = [
            clean_inline_text(ln, 90)
            for ln in body_text.splitlines()
            if clean_inline_text(ln, 90)
            and clean_inline_text(ln, 90).lower() != slide_title.lower()
            and not re.match(r"^\d{1,3}$", clean_inline_text(ln, 90))
        ]
        by = content_top + 2
        for bl in body_clean[:6]:
            for wl in _wrap_cjk_lines(f"▪ {bl}", 30, 1):
                if by + 14 < height - 18:
                    draw.text((14, by), wl, fill=(51, 65, 85), font=font_body)
                    by += 17
        # Subtle footer deck stem
        draw.text((14, height - 18), clean_inline_text(Path(deck_name).stem, 36), fill=(148, 163, 184), font=font_body)

    if _atomic_save_pil(canvas, out_path, format="WEBP", quality=84, method=4):
        return out_path
    return None


_FLAGSHIP_DECK_HINTS: tuple[str, ...] = ()


def prerender_canonical_pptx_thumbs(
    conn: sqlite3.Connection,
    *,
    limit_decks: int = 12,
    force: bool = False,
    width: int = 360,
    height: int = 202,
    timeout_s: int = 45,
) -> dict[str, Any]:
    """Pre-render crisp pixel-perfect 16:9 WebP thumbnails for flagship canonical PPTX decks via LibreOffice + PyMuPDF."""
    import shutil
    import subprocess
    import tempfile

    ensure_atlas_dirs()
    ensure_migrations(conn)
    t0 = time.perf_counter()
    if not _libreoffice_module_enabled():
        return {
            "ok": False,
            "enabled": False,
            "reason": "libreoffice_module_disabled",
            "decks_rendered": 0,
            "pages_rendered": 0,
        }
    soffice = detect_soffice_path()
    if not soffice:
        return {"ok": False, "reason": "soffice_not_found", "decks_rendered": 0, "pages_rendered": 0}

    rows = conn.execute(
        """
        SELECT f.id, f.name, f.rel_path, f.abs_path, f.is_canonical, f.size_bytes, f.mtime_ns, f.source_revision,
               COUNT(s.id) AS slide_count
        FROM files f
        JOIN ppt_slides s ON s.file_id = f.id
        WHERE f.ext = '.pptx' AND f.is_excluded = 0
        GROUP BY f.id
        ORDER BY f.is_canonical DESC, slide_count DESC, f.mtime_ns DESC;
        """
    ).fetchall()

    def _deck_priority(r: sqlite3.Row) -> tuple[int, int, int]:
        nm = str(r["name"] or "").lower()
        rel = str(r["rel_path"] or "").lower()
        if "smoke" in nm or "sync-conflict" in nm or "- copy" in nm:
            return (999, 0, 0)
        for idx, hint in enumerate(_FLAGSHIP_DECK_HINTS):
            if nm == hint or hint in nm:
                return (idx, 0, -int(r["slide_count"] or 0))
        if int(r["is_canonical"] or 0) == 1 and "/exports/" not in rel:
            return (100, 0, -int(r["slide_count"] or 0))
        return (200, 0, -int(r["slide_count"] or 0))

    candidates = sorted(rows, key=_deck_priority)
    selected = [r for r in candidates if _deck_priority(r)[0] < 200][: int(limit_decks)]

    import pymupdf

    decks_rendered = 0
    decks_skipped = 0
    pages_rendered = 0
    errors: list[str] = []

    for r in selected:
        fid = str(r["id"])
        abs_p = Path(str(r["abs_path"]))
        rel_p = str(r["rel_path"] or "")
        excluded, _ = is_privacy_excluded(rel_p)
        if excluded or not abs_p.exists():
            continue

        rev = _make_file_revision(r["size_bytes"], r["mtime_ns"], r["source_revision"])
        rtag = _rev_cache_tag(rev)
        marker = THUMBS_DIR / f"slide_rendered_{fid}_{rtag}.lo_ok"
        expected_sc = max(1, int(r["slide_count"] or 1))
        first_thumb = THUMBS_DIR / f"slide_rendered_{fid}_{rtag}_1.webp"
        last_thumb = THUMBS_DIR / f"slide_rendered_{fid}_{rtag}_{expected_sc}.webp"
        # NEVER let a reconstructed Pillow thumbnail satisfy LibreOffice completion!
        if not force and marker.exists() and first_thumb.exists() and last_thumb.exists():
            decks_skipped += 1
            continue

        tmp_dir = Path(tempfile.mkdtemp(prefix="ra_lo_"))
        try:
            prof_dir = tmp_dir / "lo_profile"
            prof_dir.mkdir(exist_ok=True)
            prof_uri = "file:///" + str(prof_dir).replace("\\", "/")
            cmd = [
                str(soffice),
                "--headless",
                "--nologo",
                "--nodefault",
                "--nofirststartwizard",
                f"-env:UserInstallation={prof_uri}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(tmp_dir),
                str(abs_p),
            ]
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_s,
                shell=False,
                check=False,
            )
            pdfs = list(tmp_dir.glob("*.pdf"))
            if proc.returncode != 0 or not pdfs:
                errors.append(f"{r['name']}: lo_rc={proc.returncode}")
                continue
            pdf_path = pdfs[0]
            page_cnt = 0
            with pymupdf.open(str(pdf_path)) as doc:
                page_cnt = int(doc.page_count)
                for p_idx in range(page_cnt):
                    page = doc.load_page(p_idx)
                    pix = page.get_pixmap(dpi=72, alpha=False)
                    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    # Fit cleanly into exact 360x202 16:9 letterboxed WebP
                    im.thumbnail((width, height), Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS)
                    if im.size != (width, height):
                        bg = Image.new("RGB", (width, height), color=(248, 250, 252))
                        bg.paste(im, ((width - im.width) // 2, (height - im.height) // 2))
                        im = bg
                    out_p = THUMBS_DIR / f"slide_rendered_{fid}_{rtag}_{p_idx + 1}.webp"
                    _atomic_save_pil(im, out_p, format="WEBP", quality=84, method=4)
                    try:
                        conn.execute(
                            """
                            UPDATE ppt_slides
                            SET preview_quality = 'rendered', source_revision = ?, thumb_rel_path = ?
                            WHERE file_id = ? AND slide_no = ?;
                            """,
                            (rev, out_p.name, fid, p_idx + 1),
                        )
                    except Exception:
                        pass
                    pages_rendered += 1
            marker.write_text(f"{page_cnt}\n{rev}\n", encoding="utf-8")
            conn.commit()
            decks_rendered += 1
        except Exception as exc:
            errors.append(f"{r['name']}: {type(exc).__name__}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "decks_selected": len(selected),
        "decks_rendered": decks_rendered,
        "decks_skipped": decks_skipped,
        "pages_rendered": pages_rendered,
        "errors": errors,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# 4-Axis Organic Scientific Microscopy FOV Engine (`GET /api/media/organic`)
# ---------------------------------------------------------------------------

_RE_ORG_SAED = re.compile(r"(?:\b330\s*mm\b|\bSAED\b|\bDP\b|FFT|diffract)", re.IGNORECASE)
_RE_ORG_EDS_COLORMIX = re.compile(r"ColorMix", re.IGNORECASE)
_RE_ORG_EDS_LINE = re.compile(r"Line\s*Data", re.IGNORECASE)
_RE_ORG_EDS_ELEM = re.compile(
    r"(?:(?<![A-Za-z])(H|He|Li|Be|B|C|N|O|F|Na|Mg|Al|Si|P|S|Cl|K|Ca|Sc|Ti|V|Cr|Mn|Fe|Co|Ni|Cu|Zn|Ga|Ge|As|Se|Y|Zr|Nb|Mo|Ru|Rh|Pd|Ag|Cd|In|Sn|Sb|Te|Ba|La|Ce|Nd|Hf|Ta|W|Re|Os|Ir|Pt|Au|Pb|Bi)\s*(?:K[αaβb]|L[αa]|M[αa])|(?:^|[\s_-])(H|He|Li|Be|B|C|N|O|F|Na|Mg|Al|Si|P|S|Cl|K|Ca|Sc|Ti|V|Cr|Mn|Fe|Co|Ni|Cu|Zn|Ga|Ge|As|Se|Y|Zr|Nb|Mo|Ru|Rh|Pd|Ag|Cd|In|Sn|Sb|Te|Ba|La|Ce|Nd|Hf|Ta|W|Re|Os|Ir|Pt|Au|Pb|Bi)-(?:net|at|wt|int|k|l|m)\b|(?:at%|wt%))",
)
_RE_ORG_EDS_GEN = re.compile(r"(?:SmartMap|Map\s*Sum\s*Spectrum|Map\s*Data|\bEDS\b|EDS\s*Data)", re.IGNORECASE)
_RE_ORG_BF_TAIL = re.compile(r"(?:\bBF-S\b|\bBF\b)(?:\s*\d+)?$", re.IGNORECASE)
_RE_ORG_DF_TAIL = re.compile(r"(?:\bDF-S\b|\bDF\b)(?:\s*\d+)?$", re.IGNORECASE)
_RE_ORG_HAADF_TAIL = re.compile(r"\bHAADF\b(?:\s*\d+)?$", re.IGNORECASE)
_RE_ORG_OVERLAY_NAME = re.compile(
    r"(?:overlay|mask|_seg\b|segmentation|MobileSAM|晶粒识别叠加|watershed|annotated|_ov\.png$|Trainable\s+Weka|副本测量)",
    re.IGNORECASE,
)
_RE_ORG_EBSD_NAME = re.compile(r"(?:\bIPF\b|\bEBSD\b|\bKAM\b|BC\s*\+\s*IPF|\bGB\b)", re.IGNORECASE)
_RE_ORG_EI_NAME = re.compile(r"Electron\s+Image\s+(\d+)", re.IGNORECASE)
_RE_ORG_TEM_NUM = re.compile(r"^(\d{3,4})\s*-\s*([\d.]+)\s*(?:([kKmM]?)\s*([xX×])|(mm))\b")
_RE_ORG_TEM_DATE = re.compile(r"^(?:FFT\s+of\s+)?(20\d{6})\s+(\d{4})\b", re.IGNORECASE)
_RE_ORG_SITE_PATH = re.compile(r"(.+?/Specimen\s*(\d+)/Site\s*(\d+))(?:/|$)", re.IGNORECASE)
_RE_ORG_SITE_NAME = re.compile(
    r"(?:Project\s*\d+\s*)?(?:Specimen\s*(\d+)\s*)?Site\s*(\d+)(?:\s*Map\s*Data\s*(\d+))?",
    re.IGNORECASE,
)
_RE_ORG_OM_PAIR_SUFFIX = re.compile(
    r"(?:_?(?:full_)?(?:source|overlay(?:_review)?|mask|annotated|binary|seg))?$",
    re.IGNORECASE,
)
_RE_ORG_OM_STEM_PAIR = re.compile(
    r"^(.+?)[_\s]+(source|overlay|overlay_review|mask|annotated)$",
    re.IGNORECASE,
)
_RE_ORG_OM_DIR_OVERLAY = re.compile(r"^(.+?)_v\d+_DIR_overlay$", re.IGNORECASE)
_RE_ORG_OM_COPY_SUFFIX = re.compile(r"(?:\.JPG)?(?:\s*副本(?:测量)?|\s*未偏光)$", re.IGNORECASE)
_RE_ORG_MAG_NUM = _RE_MAG_SCI
_RE_ORG_DATE8 = re.compile(r"(?<!\d)(202\d)[\.\-_]?(\d{2})[\.\-_]?(\d{2})(?!\d)")
_RE_ORG_CL_MM = re.compile(r"\b(\d{2,4})\s*mm\b", re.IGNORECASE)
_RE_COND_EP = re.compile(r"\b(EP\s*350[+-]?|EP\s*450|EP\s*\d+(?:\.\d+)?)\b", re.IGNORECASE)
_RE_COND_FAST = re.compile(r"\bFAST\s*(\d{3})\b", re.IGNORECASE)
_RE_COND_TEM28 = re.compile(r"tem 20260728/([abc])\b")
_RE_COND_TEM21 = re.compile(r"tem 20260721/([0-9a-z]+)\b")
_RE_COND_FURN = re.compile(r"(?:etching[^\n/]*?/|/)?(450|500|550|650)\s*(?:100x|50x|°c|c\b)")


def _fast_stem(name: str) -> str:
    dot = name.rfind(".")
    return name[:dot] if dot > 0 else name


def _classify_organic_signal(
    name: str,
    rel_path: str,
    modality: str,
    fmt: str,
    detector: str | None,
    is_diff_meta: bool = False,
    cam_len_mm: Any = None,
) -> tuple[str, str, str, int]:
    """Return (signal_code, signal_label, channel_short, channel_order)."""
    stem = _fast_stem(name)
    stem_l = stem.lower()
    name_l = name.lower()
    det = (detector or "").strip()
    mod_l = (modality or "other").lower()
    fmt_l = (fmt or "").lower()
    rel_l = rel_path.replace("\\", "/").lower()

    # 0. Guard workflow diagrams / article figures in Writing/图片 or figures/ so they don't misclassify as EDS/SEM
    if mod_l in ("figure", "plot", "cad") and fmt_l in ("png", "svg", "emf", "jpg", "jpeg", "bmp", "oipx"):
        if "/eds data/" not in rel_l and not _RE_ORG_OVERLAY_NAME.search(name):
            if mod_l == "cad":
                return ("plot", "CAD 模型图", "CAD", 82)
            if mod_l == "plot":
                return ("plot", "曲线图表", "图表", 80)
            return ("plot", "科研插图", "插图", 81)

    # 1. SAED / FFT Diffraction
    if is_diff_meta or _RE_ORG_SAED.search(name):
        if "fft" in name_l:
            return ("saed", "FFT 倒空间", "FFT", 62)
        cl = cam_len_mm
        if cl is None:
            m_cl = _RE_ORG_CL_MM.search(name)
            if m_cl:
                cl = float(m_cl.group(1))
        lbl = f"SAED 衍射 ({cl:g} mm)" if cl else "SAED 衍射"
        return ("saed", lbl, "SAED", 60)

    # 2. EDS (ColorMix / Element Maps / Line Scans)
    if _RE_ORG_EDS_COLORMIX.search(name):
        return ("eds", "EDS ColorMix", "ColorMix", 40)
    if _RE_ORG_EDS_LINE.search(name):
        return ("eds", "EDS 线扫", "EDS 线扫", 46)
    m_el = _RE_ORG_EDS_ELEM.search(stem)
    if m_el and (mod_l in ("tem", "sem", "ebsd", "fib") or "/eds data/" in rel_l or "tem" in rel_l):
        el = m_el.group(1) or m_el.group(2)
        if el:
            return ("eds", f"EDS {el} 元素面扫", f"EDS {el}", 45)
        return ("eds", "EDS 元素面扫", "EDS", 42)
    if "/eds data/" in rel_l or det == "SuperXG2" or (
        _RE_ORG_EDS_GEN.search(name) and mod_l in ("tem", "sem", "fib") and not _RE_ORG_EBSD_NAME.search(name) and fmt_l != "h5oina"
    ):
        return ("eds", "EDS 元素面扫", "EDS", 42)

    # 3. STEM / TEM HAADF vs BF-S / DF-S / Ceta (check tail suffix BEFORE generic HAADF substring!)
    if _RE_ORG_BF_TAIL.search(stem) or (det == "BF-S" and fmt_l != "emd"):
        return ("bf_df", "BF-S 明场", "BF-S", 20)
    if _RE_ORG_DF_TAIL.search(stem) or (det == "DF-S" and fmt_l != "emd"):
        return ("bf_df", "DF-S 暗场", "DF-S", 30)
    if _RE_ORG_HAADF_TAIL.search(stem) or (det == "HAADF" and fmt_l != "emd"):
        return ("haadf", "HAADF (Z衬度)", "HAADF", 10)
    if fmt_l == "emd":
        if det == "BF-S":
            return ("bf_df", "BF-S · EMD", "BF-S", 21)
        if det == "DF-S":
            return ("bf_df", "DF-S · EMD", "DF-S", 31)
        if det == "BM-Ceta" or "ceta" in name_l:
            return ("bf_df", "TEM Ceta · EMD", "Ceta", 23)
        if "haadf" in name_l or det == "HAADF":
            return ("haadf", "HAADF · EMD", "HAADF", 14)
        return ("bf_df", "TEM · EMD", "TEM", 25)
    if "haadf" in stem_l:
        return ("haadf", "HAADF (Z衬度)", "HAADF", 10)
    if mod_l == "tem" or "ceta" in stem_l or "hrtem" in stem_l:
        if "hrtem" in stem_l:
            return ("bf_df", "HRTEM 高分辨", "HRTEM", 24)
        if "ceta" in stem_l or det == "BM-Ceta":
            return ("bf_df", "TEM Ceta", "Ceta", 22)
        return ("bf_df", "TEM 透射像", "TEM", 26)

    # 4. SEM Electron Image inside EBSD exports (BSE / SE)
    if _RE_ORG_EI_NAME.search(name):
        if "(bse)" in name_l or det in ("BSD1", "CBS"):
            return ("sem", "SEM BSE 背散射", "BSE", 13)
        return ("sem", "SEM SE 二次电子", "SE", 11)

    # 5. EBSD Orientation Maps / .h5oina
    if fmt_l == "h5oina":
        return ("ebsd", "EBSD 原始数据 (.h5oina)", "h5oina", 38)
    if mod_l == "ebsd" or _RE_ORG_EBSD_NAME.search(name):
        if "ipf" in name_l:
            return ("ebsd", "EBSD IPF 取向图", "EBSD IPF", 35)
        return ("ebsd", "EBSD 取向图", "EBSD", 36)

    # 6. AI Segmentation / DIR Overlay / Masks (check filename so *_source stays OM!)
    if _RE_ORG_OVERLAY_NAME.search(name):
        if "dir_overlay" in name_l:
            return ("overlay", "DIR 标注叠层", "DIR 叠层", 22)
        return ("overlay", "AI 分割叠层", "分割叠层", 20)

    # 7. OM Optical Microscopy
    if mod_l == "om":
        if "未偏光" in name:
            return ("om", "OM 未偏光原图", "OM 未偏光", 12)
        if "副本" in name:
            return ("om", "OM 标尺副本", "OM 标尺", 15)
        return ("om", "OM 金相原图", "OM 原图", 10)

    # 8. SEM / FIB-SEM
    if mod_l == "fib":
        return ("sem", "FIB-SEM", "FIB", 14)
    if mod_l == "sem":
        if det == "InLens":
            return ("sem", "SEM InLens", "InLens", 10)
        if det in ("SE2", "ETD"):
            return ("sem", "SEM SE 二次电子", "SE", 11)
        if det in ("BSD1", "CBS"):
            return ("sem", "SEM BSE 背散射", "BSE", 13)
        return ("sem", "SEM 电子像", "SEM", 15)

    # 9. Plots / Figures / CAD
    if mod_l == "cad":
        return ("plot", "CAD 模型图", "CAD", 82)
    if mod_l == "plot":
        return ("plot", "曲线图表", "图表", 80)
    return ("plot", "科研插图", "插图", 81)


def _compute_fov_key_and_title(
    media_id: str,
    name: str,
    rel_path: str,
    parent_dir: str,
    modality: str,
    signal: str,
) -> tuple[str, str]:
    """Deterministically group same physical Field-of-View across detectors/overlays."""
    stem = _fast_stem(name)
    pdir_norm = parent_dir.replace("\\", "/").strip("/")
    pdir_low = pdir_norm.lower()
    rel_norm = rel_path.replace("\\", "/")

    # 1. FEI / Talos TEM numbered frames: `0386 - 18000 x HAADF-DF-BF ...`, `0005 - 1.06 Mx HAADF ...`, & `330 mm`
    m_tn = _RE_ORG_TEM_NUM.match(stem)
    if m_tn:
        fno, val_s, pref_km, unit_x, unit_mm = m_tn.groups()
        if unit_mm:
            return (f"tem::{pdir_low}::{fno}::{val_s}mm", f"SAED #{fno} · {val_s} mm")
        try:
            mag_v = float(val_s)
            if (pref_km or "").lower() == "m":
                mag_v *= 1_000_000.0
            elif (pref_km or "").lower() == "k":
                mag_v *= 1_000.0
            mag_lbl = format_magnification_label(mag_v)
            key_mag = f"{int(round(mag_v))}x" if mag_v >= 100.0 else f"{mag_v:g}x"
        except Exception:
            mag_lbl = f"{val_s}{pref_km or ''}×"
            key_mag = f"{val_s}{pref_km or ''}x"
        return (f"tem::{pdir_low}::{fno}::{key_mag}", f"FOV #{fno} · {mag_lbl}")

    # 2. Dated TEM/STEM frames: `20251210 0008 HAADF.tif` + `20251210 0008 ColorMix-net.tif`
    m_td = _RE_ORG_TEM_DATE.match(stem)
    if m_td:
        d8, fno = m_td.groups()
        return (f"temd::{pdir_low}::{d8}::{fno}", f"FOV #{fno} · {d8[:4]}-{d8[4:6]}-{d8[6:]}")

    # 3. Oxford EBSD / SEM-EDS hierarchical Specimen/Site directory stack
    if "Specimen" in rel_norm or "specimen" in rel_norm:
        m_sp = _RE_ORG_SITE_PATH.search(rel_norm)
        if m_sp:
            site_root, spec_n, site_n = m_sp.groups()
            return (f"site::{site_root.lower()}", f"Specimen {spec_n} · Site {site_n}")

    # 4. Oxford EBSD / SEM-EDS report files (`Project YYYYMMDD Specimen 1 Site 1 Map Data 1...`)
    if "Site" in stem or "site" in stem:
        m_sn = _RE_ORG_SITE_NAME.search(stem)
        if m_sn and (modality in ("ebsd", "sem") or signal in ("ebsd", "eds", "sem")):
            spec_n, site_n, map_n = m_sn.groups()
            key = f"site::{pdir_low}::s{spec_n or '0'}::site{site_n}::m{map_n or '0'}"
            title = f"SEM Site {site_n}" + (f" · Map {map_n}" if map_n else "")
            return (key, title)

    # 5. SEM Electron Image N
    if stem.startswith(("Electron", "electron")):
        m_ei = _RE_ORG_EI_NAME.match(stem)
        if m_ei:
            ei_n = m_ei.group(1)
            return (f"sem_ei::{pdir_low}::{ei_n}", f"SEM Site #{ei_n}")

    # 6. Olympus OM + DIR_measurements cross-folder pairing (`sample_100x.tif` <-> `DIR_measurements/.../sample_100x_v001_DIR_overlay.tif`)
    if "dir_measurements/" in pdir_low:
        idx_dm = pdir_low.find("/dir_measurements/")
        root_before_dir = pdir_low[:idx_dm] if idx_dm != -1 else ""
        m_dir = _RE_ORG_OM_DIR_OVERLAY.match(stem)
        base = m_dir.group(1).strip() if m_dir else stem
        return (f"om_dir::{root_before_dir}::{base.lower()}", f"OM {base[:34]}")

    # 7. Olympus OM + MobileSAM `A_full_source.png` <-> `A_full_overlay.png`
    if modality == "om" or signal in ("om", "overlay"):
        m_pair = _RE_ORG_OM_STEM_PAIR.match(stem)
        if m_pair:
            base = m_pair.group(1).strip()
            return (f"om_seg::{pdir_low}::{base.lower()}", f"OM {base[:34]}")

    # 8. Olympus OM raw + 副本 / 副本测量 / 未偏光 (shares `om_dir::` key space so DIR_measurements overlays merge cleanly!)
    if modality == "om":
        base_om = _RE_ORG_OM_COPY_SUFFIX.sub("", stem).strip()
        if base_om:
            return (f"om_dir::{pdir_low}::{base_om.lower()}", f"OM {base_om[:34]}")

    # 9. Standalone micrograph / plot / figure
    return (f"single::{media_id}", stem[:42])


def _parse_sample_condition(rel_path: str, name: str, caption: str, project_id: str | None) -> tuple[str, str | None]:
    """Parse sample/condition tag and acquisition date (YYYY-MM-DD) generically from path and metadata."""
    text = f"{rel_path} {name} {caption}"
    tl = text.lower()

    acq_date: str | None = None
    m_d = _RE_ORG_DATE8.search(f"{rel_path} {name}")
    if m_d:
        y, mo, da = m_d.groups()
        if 1 <= int(mo) <= 12 and 1 <= int(da) <= 31:
            acq_date = f"{y}-{mo}-{da}"

    m_ep_sign = _RE_COND_EP.search(text)
    if m_ep_sign:
        tag = m_ep_sign.group(1).replace(" ", "").upper()
        return (tag, acq_date)
    m_fast = _RE_COND_FAST.search(text)
    if m_fast:
        return (f"FAST {m_fast.group(1)}°C", acq_date)
    m_furn = _RE_COND_FURN.search(tl)
    if m_furn:
        return (f"Furnace {m_furn.group(1)}°C", acq_date)

    segs = [
        s.strip()
        for s in rel_path.replace("\\", "/").split("/")[:-1]
        if s.strip() and s.strip().lower() not in ("research", "figures", "images", "output", "outputs", "pdf", "pdfs", "previews", "v001", "reports")
    ]
    return (segs[-1][:28] if segs else "实验样本", acq_date)


def _parse_magnification_scale(
    signal: str,
    magnification: str | None,
    name: str,
    pixel_size_nm: float | None,
    width_px: int | None,
    cam_len_mm: Any = None,
) -> tuple[float | None, str, str]:
    """Return (magnification_num, magnification_label, scale_tier)."""
    if signal == "saed":
        if "fft" in name.lower():
            return (999999.0, "FFT", "reciprocal")
        return (999999.0, f"SAED {cam_len_mm:g} mm" if cam_len_mm else "SAED", "reciprocal")
    if signal == "plot":
        return (None, "图表", "chart")

    mag_val: float | None = None
    mag_lbl = ""
    for src in (magnification or "", name):
        if not src:
            continue
        v = parse_magnification_value(src)
        if v is not None:
            mag_val = round(v) if v >= 100.0 else round(v, 1)
            mag_lbl = format_magnification_label(mag_val)
            break

    if mag_val is None and pixel_size_nm is not None and 0.001 <= float(pixel_size_nm) <= 5_000_000.0:
        px = float(pixel_size_nm)
        # Fixed 1024-px physical reference width guarantees strictly monotonic decreasing nm/px -> increasing mag_val!
        mag_val = round(97656.25 / px, 2)
        if px < 100.0:
            mag_lbl = f"{px:.2f} nm/px"
        elif px < 1000.0:
            mag_lbl = f"{px:g} nm/px"
        else:
            mag_lbl = f"{px / 1000.0:.2f} µm/px"

    if mag_val is None:
        return (None, "未标尺", "macro_om" if signal in ("om", "overlay") else "meso_sem")

    if mag_val < 200.0:
        tier = "macro_om"
    elif mag_val < 5000.0:
        tier = "meso_sem"
    elif mag_val < 50000.0:
        tier = "micro_stem"
    else:
        tier = "nano_hrtem"
    return (mag_val, mag_lbl, tier)


def _shorten_instrument_label(vendor: str | None, model: str | None) -> str:
    v, m = clean_vendor_model(vendor, model)
    raw = m or v or ""
    if not raw:
        return ""
    if "GeminiSEM 450" in raw:
        return "Zeiss GeminiSEM 450"
    if "GeminiSEM 300" in raw:
        return "Zeiss GeminiSEM 300"
    if "Talos" in raw:
        return "Talos F200X"
    if "Helios 5 UC" in raw:
        return "Helios 5 UC"
    if "AZtec" in raw or "h5oina" in raw:
        return "Oxford AZtec EBSD"
    if "Optical Microscope" in raw or (v and "Olympus" in v):
        return "Olympus OM"
    return raw[:28]


_ORGANIC_SNAPSHOT_CACHE: dict[str, tuple[tuple[int, str, int, int], dict[str, Any]]] = {}
_RE_META_CAM_LEN = re.compile(r'"camera_length_mm"\s*:\s*([0-9.]+)')


def _pair_is_pixel_registered_detail(a: dict[str, Any], b: dict[str, Any]) -> tuple[bool, str, str]:
    """Scientifically verify whether two channels in the same FOV share pixel-level real-space registration."""
    sa = str(a.get("coordinate_space") or "unknown")
    sb = str(b.get("coordinate_space") or "unknown")
    if sa in ("reciprocal_space", "unknown") or sb in ("reciprocal_space", "unknown"):
        return False, "", ""
    wa, ha = a.get("width_px"), a.get("height_px")
    wb, hb = b.get("width_px"), b.get("height_px")
    if not (wa and ha and wb and hb and wa > 0 and ha > 0 and wb > 0 and hb > 0):
        return False, "", ""
    ar_a = float(wa) / float(ha)
    ar_b = float(wb) / float(hb)
    if abs(ar_a - ar_b) / max(ar_a, ar_b) > 0.01:
        return False, "", ""

    px_a = a.get("pixel_size_nm")
    px_b = b.get("pixel_size_nm")
    if px_a is not None and px_b is not None and float(px_a) > 0 and float(px_b) > 0:
        px_af, px_bf = float(px_a), float(px_b)
        px_rel = abs(px_af - px_bf) / max(px_af, px_bf)
        fov_a = float(wa) * px_af
        fov_b = float(wb) * px_bf
        fov_rel = abs(fov_a - fov_b) / max(fov_a, fov_b)
        if px_rel <= 0.015 and fov_rel <= 0.02:
            return (
                True,
                f"像素标尺与物理视场已配准验证 (Δpx={px_rel * 100:.2f}%, ΔAR≤1%)",
                "calibrated_scale",
            )
        return False, "", ""

    # Exact pixel-identical OM/micrograph + derived segmentation/DIR overlay pair
    sigs = {str(a.get("signal") or ""), str(b.get("signal") or "")}
    if int(wa) == int(wb) and int(ha) == int(hb):
        if "overlay" in sigs and len(sigs) == 2:
            return True, f"原图与派生叠层像素尺寸完全一致 ({wa}×{ha})", "exact_pixel_overlay"
        if a.get("file_id") and a.get("file_id") == b.get("file_id"):
            return True, f"同原始数据容器多探测器同步采集 ({wa}×{ha})", "same_container_multidetector"

    return False, "", ""


def _pair_is_pixel_registered(a: dict[str, Any], b: dict[str, Any]) -> tuple[bool, str]:
    ok, reason, _ = _pair_is_pixel_registered_detail(a, b)
    return ok, reason


def _compute_pairwise_fov_registration(
    chs: list[dict[str, Any]],
) -> tuple[str, str, dict[str, list[str]], dict[str, str], list[dict[str, Any]]]:
    """Compute exact pairwise registration so unverified/SAED channels never inherit `verified_registered`."""
    verified_pairs: dict[str, list[str]] = {str(c.get("id") or i): [] for i, c in enumerate(chs)}
    pair_reasons: dict[str, str] = {}
    pair_records: list[dict[str, Any]] = []

    if len(chs) <= 1:
        return "unregistered", "单通道视场", verified_pairs, pair_reasons, pair_records

    for i in range(len(chs)):
        for j in range(i + 1, len(chs)):
            ca, cb = chs[i], chs[j]
            ida = str(ca.get("id") or i)
            idb = str(cb.get("id") or j)
            sa = str(ca.get("coordinate_space") or "unknown")
            sb = str(cb.get("coordinate_space") or "unknown")
            ok, reason, method = _pair_is_pixel_registered_detail(ca, cb)
            if ok:
                verified_pairs.setdefault(ida, []).append(idb)
                verified_pairs.setdefault(idb, []).append(ida)
                pair_reasons.setdefault(ida, reason)
                pair_reasons.setdefault(idb, reason)
            pair_records.append(
                {
                    "left_id": ida,
                    "right_id": idb,
                    "verified": ok,
                    "method": method or ("cross_space" if "reciprocal_space" in (sa, sb) else "unverified"),
                    "coordinate_space": sa if sa == sb else f"{sa}+{sb}",
                    "reason": reason or None,
                }
            )

    spaces = {str(c.get("coordinate_space") or "unknown") for c in chs}
    verified_ch_ids = [cid for cid, peers in verified_pairs.items() if peers]
    if spaces == {"reciprocal_space"}:
        return (
            "related_cross_space",
            "倒易空间衍射/FFT 视场组，不适用实空间拉帘叠加",
            verified_pairs,
            pair_reasons,
            pair_records,
        )

    if verified_ch_ids:
        if len(verified_ch_ids) == len(chs) and "reciprocal_space" not in spaces:
            first_reason = next(iter(pair_reasons.values()), "像素标尺与物理视场已配准验证")
            return "verified_registered", first_reason, verified_pairs, pair_reasons, pair_records
        primary_id = str(chs[0].get("id") or 0)
        partial_msg = (
            f"部分实空间通道已像素配准（{len(verified_ch_ids)}/{len(chs)} 通道支持拉帘叠加，"
            "其余倒易空间/未标尺通道仅限并排对照）"
        )
        if verified_pairs.get(primary_id):
            return "verified_registered", partial_msg, verified_pairs, pair_reasons, pair_records
        if "reciprocal_space" in spaces:
            return "related_cross_space", partial_msg, verified_pairs, pair_reasons, pair_records
        return "candidate_same_fov", partial_msg, verified_pairs, pair_reasons, pair_records

    if "reciprocal_space" in spaces and ("real_space" in spaces or "spectrum_map" in spaces):
        return (
            "related_cross_space",
            "实空间像与倒易空间衍射/FFT 跨空间关联视场，禁止像素叠层拉帘（请并排对照）",
            verified_pairs,
            pair_reasons,
            pair_records,
        )

    return (
        "candidate_same_fov",
        "同视场候选通道（缺少一致像素标尺或同维叠层配准，建议并排对照）",
        verified_pairs,
        pair_reasons,
        pair_records,
    )


def _assess_fov_registration(chs: list[dict[str, Any]]) -> tuple[str, str]:
    """Return `(registration_state, registration_reason)` gating split-curtain pixel overlay."""
    st, rsn, _, _, _ = _compute_pairwise_fov_registration(chs)
    return st, rsn


def _get_organic_corpus_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """Load & classify deduplicated media corpus once per DB revision (~30 ms cold, <0.2 ms warm!)."""
    db_file = ""
    try:
        dl = conn.execute("PRAGMA database_list;").fetchall()
        if dl:
            db_file = str(dl[0][2] or "")
    except Exception:
        db_file = ""

    sig_row = conn.execute("SELECT COUNT(*) AS c, COALESCE(MAX(indexed_at), '') AS mx FROM media_assets;").fetchone()
    sl_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM ppt_slides;").fetchone()["c"])
    try:
        occ_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM media_occurrences;").fetchone()["c"])
    except sqlite3.OperationalError:
        occ_cnt = 0
    ver_key = (int(sig_row["c"] or 0), str(sig_row["mx"] or ""), sl_cnt, occ_cnt)

    if db_file:
        cached = _ORGANIC_SNAPSHOT_CACHE.get(db_file)
        if cached and cached[0] == ver_key:
            return cached[1]

    proj_meta: dict[str, dict[str, Any]] = {}
    children_of: dict[str, list[str]] = {}
    proj_family: dict[str, str] = {}
    for pr in conn.execute("SELECT id, parent_id, name, short_label FROM projects;").fetchall():
        pid_k = str(pr["id"])
        par_k = str(pr["parent_id"]) if pr["parent_id"] else None
        proj_meta[pid_k] = {
            "name": str(pr["name"] or pid_k),
            "short_label": str(pr["short_label"] or pr["name"] or pid_k),
            "parent_id": par_k,
        }
        proj_family[pid_k] = par_k or pid_k
        if par_k:
            children_of.setdefault(par_k, []).append(pid_k)

    try:
        rows = conn.execute(
            """
            SELECT m.id, m.file_id, m.workspace_id, m.project_id, m.modality, m.format,
                   m.width_px, m.height_px, m.content_hash, m.full_sha256, m.dhash,
                   m.selected_stream_path, m.coordinate_space, m.provenance_tier,
                   m.context_hint, m.verified_caption,
                   m.instrument_vendor, m.instrument_model, m.pixel_size_nm, m.magnification,
                   m.accelerating_kv, m.working_distance_mm, m.detector, m.acquisition_time,
                   m.instrument_meta_json, m.ocr_text, m.inherited_caption, m.inherited_from_json,
                   m.vlm_caption, m.indexed_at,
                   f.rel_path, f.abs_path, f.parent_dir, f.name, f.size_bytes, f.is_canonical, f.mtime_iso,
                   f.full_sha256 AS file_full_sha256
            FROM media_assets m
            JOIN files f ON f.id = m.file_id
            WHERE f.is_excluded = 0;
            """
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            """
            SELECT m.id, m.file_id, m.workspace_id, m.project_id, m.modality, m.format,
                   m.width_px, m.height_px, m.content_hash, NULL AS full_sha256, m.dhash,
                   NULL AS selected_stream_path, NULL AS coordinate_space, NULL AS provenance_tier,
                   NULL AS context_hint, NULL AS verified_caption,
                   m.instrument_vendor, m.instrument_model, m.pixel_size_nm, m.magnification,
                   m.accelerating_kv, m.working_distance_mm, m.detector, m.acquisition_time,
                   m.instrument_meta_json, m.ocr_text, m.inherited_caption, m.inherited_from_json,
                   m.vlm_caption, m.indexed_at,
                   f.rel_path, f.abs_path, f.parent_dir, f.name, f.size_bytes, f.is_canonical, f.mtime_iso,
                   NULL AS file_full_sha256
            FROM media_assets m
            JOIN files f ON f.id = m.file_id
            WHERE f.is_excluded = 0;
            """
        ).fetchall()

    total_raw_assets = len(rows)

    # Step 1: Universal Deduplication by true full_sha256 FIRST, then content_hash, then (size_bytes, dhash)
    def _rep_rank(r: sqlite3.Row) -> tuple[int, int, int, int]:
        rel_l = str(r["rel_path"] or "").replace("\\", "/").lower()
        nm = str(r["name"] or "")
        is_mirror = 1 if ("/modified/" in rel_l or "副本" in nm or "- copy" in nm.lower()) else 0
        has_cap = 0 if (str(r["verified_caption"] or "").strip() or str(r["inherited_caption"] or "").strip()) else 1
        is_canon = 0 if int(r["is_canonical"] or 0) == 1 else 1
        return (is_mirror, has_cap, is_canon, len(rel_l))

    dedup_buckets: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        fsha = str(r["full_sha256"] or r["file_full_sha256"] or "").strip()
        ch = str(r["content_hash"] or "").strip()
        dh = str(r["dhash"] or "").strip()
        sz = int(r["size_bytes"] or 0)
        if fsha:
            dk = f"fsha:{fsha}"
        elif ch:
            dk = f"sha:{ch}"
        elif dh and sz > 0:
            dk = f"dh:{sz}:{dh}"
        else:
            dk = f"id:{r['id']}"
        dedup_buckets.setdefault(dk, []).append(r)

    unique_rows: list[tuple[sqlite3.Row, int]] = []
    for grp in dedup_buckets.values():
        if len(grp) == 1:
            unique_rows.append((grp[0], 0))
        else:
            grp_sorted = sorted(grp, key=_rep_rank)
            unique_rows.append((grp_sorted[0], len(grp_sorted) - 1))

    # Step 1b: Batch-load multi-candidate media_occurrences (<2 ms!)
    occ_by_mid: dict[str, list[dict[str, Any]]] = {}
    if occ_cnt > 0:
        try:
            for orow in conn.execute(
                """
                SELECT o.id, o.media_id, o.container_file_id, o.slide_id, o.slide_number,
                       o.match_method, o.match_distance, o.second_best_distance,
                       o.tie_count, o.confidence, o.evidence_state, o.snippet, o.created_at,
                       cf.name AS container_name, cf.rel_path AS container_rel_path,
                       cf.project_id AS container_project_id,
                       ps.title AS slide_title
                FROM media_occurrences o
                LEFT JOIN files cf ON cf.id = o.container_file_id
                LEFT JOIN ppt_slides ps ON ps.id = o.slide_id
                WHERE COALESCE(cf.is_excluded, 0) = 0
                ORDER BY o.media_id, o.confidence DESC, COALESCE(o.match_distance, 99) ASC;
                """
            ).fetchall():
                omid = str(orow["media_id"])
                occ_by_mid.setdefault(omid, []).append(
                    {
                        "id": int(orow["id"]),
                        "media_id": omid,
                        "container_file_id": str(orow["container_file_id"]),
                        "container_name": str(orow["container_name"] or "") or None,
                        "container_rel_path": str(orow["container_rel_path"] or "") or None,
                        "slide_id": str(orow["slide_id"]) if orow["slide_id"] else None,
                        "slide_number": int(orow["slide_number"]) if orow["slide_number"] is not None else None,
                        "match_method": str(orow["match_method"] or ""),
                        "match_distance": int(orow["match_distance"]) if orow["match_distance"] is not None else None,
                        "second_best_distance": int(orow["second_best_distance"]) if orow["second_best_distance"] is not None else None,
                        "tie_count": int(orow["tie_count"] or 1),
                        "confidence": round(float(orow["confidence"] or 0.0), 4),
                        "evidence_state": str(orow["evidence_state"] or "") or None,
                        "snippet": str(orow["snippet"] or "") or None,
                        "created_at": str(orow["created_at"] or "") or None,
                        "_slide_title": clean_inline_text(str(orow["slide_title"] or ""), 120),
                        "_project_id": str(orow["container_project_id"] or ""),
                    }
                )
        except sqlite3.OperationalError:
            occ_by_mid = {}

    # Step 2: Batch-resolve PPT slide provenance IDs (<1 ms!)
    slide_ids_needed: set[str] = set()
    parsed_from_by_mid: dict[str, list[dict[str, Any]]] = {}
    for r, _ in unique_rows:
        raw_fj = r["inherited_from_json"]
        if raw_fj and "ppt_slide" in raw_fj:
            mid = str(r["id"])
            try:
                flist = json.loads(raw_fj)
                if isinstance(flist, list):
                    parsed_from_by_mid[mid] = flist
                    for it in flist:
                        if isinstance(it, dict) and it.get("source_kind") == "ppt_slide" and it.get("source_id"):
                            slide_ids_needed.add(str(it["source_id"]))
            except Exception:
                pass

    slide_prov_map: dict[str, dict[str, Any]] = {}
    if slide_ids_needed:
        sids = list(slide_ids_needed)
        ph_s = ",".join("?" for _ in sids)
        for sr in conn.execute(
            f"""
            SELECT s.id, s.file_id, s.project_id, s.slide_no, s.title, f.name AS deck_name
            FROM ppt_slides s
            JOIN files f ON f.id = s.file_id
            WHERE s.id IN ({ph_s}) AND f.is_excluded = 0;
            """,
            sids,
        ).fetchall():
            slide_prov_map[str(sr["id"])] = {
                "slide_id": str(sr["id"]),
                "file_id": str(sr["file_id"]),
                "slide_no": int(sr["slide_no"]),
                "deck_name": str(sr["deck_name"] or ""),
                "slide_title": clean_inline_text(str(sr["title"] or ""), 120),
                "_project_id": str(sr["project_id"] or ""),
            }

    # Step 3: Classify each unique asset cleanly (deferring heavy JSON loads to materialized page_fovs!)
    items: list[dict[str, Any]] = []
    for r, dup_cnt in unique_rows:
        mid = str(r["id"])
        pid = str(r["project_id"]) if r["project_id"] else None
        pinfo = proj_meta.get(pid or "", {"name": pid or "未归类", "short_label": pid or "未归类"})
        pname = pinfo["name"]
        pshort = pinfo["short_label"]
        name = str(r["name"] or "")
        rel_path = str(r["rel_path"] or "")
        parent_dir = str(r["parent_dir"] or "")
        mod_l = str(r["modality"] or "other").lower()
        fmt_l = str(r["format"] or "").lower()

        raw_meta_s = str(r["instrument_meta_json"] or "{}")
        is_diff_meta = '"is_diffraction": true' in raw_meta_s or '"is_diffraction":true' in raw_meta_s
        cam_len_mm: float | None = None
        if "camera_length_mm" in raw_meta_s:
            m_cl = _RE_META_CAM_LEN.search(raw_meta_s)
            if m_cl:
                try:
                    cam_len_mm = float(m_cl.group(1))
                except Exception:
                    cam_len_mm = None

        px_val = float(r["pixel_size_nm"]) if r["pixel_size_nm"] is not None else None
        if px_val is not None and (px_val < 0.001 or px_val > 5_000_000.0):
            px_val = None
            is_diff_meta = True

        inst_v, inst_m = clean_vendor_model(
            str(r["instrument_vendor"]) if r["instrument_vendor"] else None,
            str(r["instrument_model"]) if r["instrument_model"] else None,
        )
        raw_inh_cap = str(r["inherited_caption"] or "").replace("\x0b", " ").strip()[:360]
        raw_ver_cap = str(r["verified_caption"] or "").replace("\x0b", " ").strip()[:360]
        raw_ctx_hint = str(r["context_hint"] or "").replace("\x0b", " ").strip()[:300]
        raw_ptier = str(r["provenance_tier"] or "").strip()
        ocr_t = str(r["ocr_text"] or "").strip()[:1200]
        vlm_t = str(r["vlm_caption"] or "").strip()

        m_fam = proj_family.get(pid or "", pid or "")
        ppt_prov: list[dict[str, Any]] = []
        raw_occ_list = occ_by_mid.get(mid) or []
        public_occs = [{k: v for k, v in o.items() if not k.startswith("_")} for o in raw_occ_list]

        if raw_occ_list:
            for o in raw_occ_list:
                if o.get("slide_id") and (o.get("slide_number") or 0) > 0:
                    dname = str(o.get("container_name") or "")
                    stitle = str(o.get("_slide_title") or o.get("snippet") or "")
                    ppt_prov.append(
                        {
                            "slide_id": str(o["slide_id"]),
                            "file_id": str(o["container_file_id"]),
                            "slide_no": int(o["slide_number"]),
                            "deck_name": dname,
                            "slide_title": stitle[:120],
                            "label": f"{dname} P{o['slide_number']}: {stitle}".strip(": "),
                            "match_method": str(o.get("match_method") or "dhash"),
                            "evidence_state": str(o.get("evidence_state") or ""),
                            "tie_count": int(o.get("tie_count") or 1),
                            "confidence": float(o.get("confidence") or 0.0),
                            "project_id": o.get("_project_id") or None,
                        }
                    )

        raw_from_list = parsed_from_by_mid.get(mid) or []
        if not ppt_prov:
            for it in raw_from_list:
                if not isinstance(it, dict):
                    continue
                if it.get("source_kind") == "ppt_slide":
                    sp = slide_prov_map.get(str(it.get("source_id") or ""))
                    if not sp:
                        continue
                    if it.get("match_method") == "dhash" and m_fam and sp["_project_id"]:
                        if proj_family.get(sp["_project_id"], sp["_project_id"]) != m_fam:
                            continue
                    ppt_prov.append(
                        {
                            "slide_id": sp["slide_id"],
                            "file_id": sp["file_id"],
                            "slide_no": sp["slide_no"],
                            "deck_name": sp["deck_name"],
                            "slide_title": sp["slide_title"],
                            "label": f"{sp['deck_name']} P{sp['slide_no']}: {sp['slide_title']}".strip(": "),
                            "match_method": str(it.get("match_method") or "dhash"),
                            "project_id": sp["_project_id"] or None,
                        }
                    )

        # Harmonize provenance_tier / verified_caption / context_hint even on un-repaired legacy rows
        if not raw_ptier:
            if ppt_prov:
                mth = str(ppt_prov[0].get("match_method") or "")
                raw_ptier = "exact_embed" if mth == "sha256" else "dhash_match"
                raw_ver_cap = raw_ver_cap or raw_inh_cap
            elif '"source_kind": "sibling_log"' in str(r["inherited_from_json"] or ""):
                raw_ptier = "sibling_log"
                raw_ver_cap = raw_ver_cap or raw_inh_cap
            elif '"source_kind": "folder_context"' in str(r["inherited_from_json"] or ""):
                raw_ptier = "folder_context"
                raw_ctx_hint = raw_ctx_hint or raw_inh_cap
                raw_ver_cap = ""
            else:
                raw_ptier = "none"
        clean_cap = raw_ver_cap if raw_ptier in ("exact_embed", "dhash_match", "sibling_log") else ("" if raw_ptier in ("folder_context", "dhash_ambiguous") else raw_inh_cap)

        sig_code, sig_label, ch_short, ch_order = _classify_organic_signal(
            name, rel_path, mod_l, fmt_l, r["detector"], is_diff_meta, cam_len_mm
        )
        coord_space = str(r["coordinate_space"] or "").strip() or _infer_coordinate_space(
            mod_l, name, rel_path, is_diffraction=(is_diff_meta or sig_code == "saed"), signal_code=sig_code
        )
        fov_key, fov_title = _compute_fov_key_and_title(mid, name, rel_path, parent_dir, mod_l, sig_code)
        sample_cond, acq_date = _parse_sample_condition(rel_path, name, clean_cap or raw_ctx_hint, pid)
        mag_num, mag_label, scale_tier = _parse_magnification_scale(
            sig_code,
            str(r["magnification"]) if r["magnification"] else None,
            name,
            px_val,
            int(r["width_px"]) if r["width_px"] is not None else None,
            cam_len_mm,
        )

        search_hay = f"{name} {rel_path} {clean_cap} {raw_ctx_hint} {ocr_t} {vlm_t} {inst_v or ''} {inst_m or ''} {r['detector'] or ''} {sample_cond} {sig_label} {fov_title} {pname}".lower()

        items.append(
            {
                "id": mid,
                "file_id": str(r["file_id"]),
                "workspace_id": str(r["workspace_id"]),
                "project_id": pid,
                "rel_path": rel_path,
                "abs_path": str(r["abs_path"] or ""),
                "name": name,
                "modality": mod_l,
                "format": fmt_l,
                "width_px": int(r["width_px"]) if r["width_px"] is not None else None,
                "height_px": int(r["height_px"]) if r["height_px"] is not None else None,
                "size_bytes": int(r["size_bytes"] or 0),
                "content_hash": str(r["content_hash"]) if r["content_hash"] else None,
                "full_sha256": str(r["full_sha256"] or r["file_full_sha256"]) if (r["full_sha256"] or r["file_full_sha256"]) else None,
                "selected_stream_path": str(r["selected_stream_path"]) if r["selected_stream_path"] else None,
                "coordinate_space": coord_space,
                "provenance_tier": raw_ptier,
                "verified_caption": raw_ver_cap,
                "context_hint": raw_ctx_hint,
                "occurrences": public_occs,
                "dhash": str(r["dhash"]) if r["dhash"] else None,
                "instrument_vendor": inst_v,
                "instrument_model": inst_m,
                "pixel_size_nm": px_val,
                "magnification": str(r["magnification"]) if r["magnification"] else None,
                "accelerating_kv": float(r["accelerating_kv"]) if r["accelerating_kv"] is not None else None,
                "working_distance_mm": float(r["working_distance_mm"]) if r["working_distance_mm"] is not None else None,
                "detector": str(r["detector"]) if r["detector"] else None,
                "acquisition_time": str(r["acquisition_time"]) if r["acquisition_time"] else acq_date,
                "ocr_text": ocr_t,
                "inherited_caption": clean_cap,
                "vlm_caption": vlm_t,
                "thumb_url": f"/api/media/{mid}/thumb",
                "indexed_at": str(r["indexed_at"] or ""),
                "signal": sig_code,
                "signal_label": sig_label,
                "channel_short": ch_short,
                "channel_order": ch_order,
                "sample_condition": sample_cond,
                "magnification_num": mag_num,
                "magnification_label": mag_label,
                "scale_tier": scale_tier,
                "is_diffraction": bool(is_diff_meta or sig_code == "saed"),
                "camera_length_mm": cam_len_mm,
                "duplicate_count": dup_cnt,
                "ppt_provenance": ppt_prov,
                "slide_provenance": ppt_prov[0] if ppt_prov else None,
                "inherited_slide": ppt_prov[0] if ppt_prov else None,
                "_fov_key": fov_key,
                "_fov_title": fov_title,
                "_mtime_iso": str(r["mtime_iso"] or ""),
                "_project_name": pname,
                "_project_short": pshort,
                "_parent_dir": parent_dir,
                "_acq_date": acq_date,
                "_hay": search_hay,
                "_raw_meta_s": raw_meta_s,
                "_raw_from_s": str(r["inherited_from_json"] or "[]"),
                "_inst_short": _shorten_instrument_label(inst_v, inst_m),
            }
        )

    snap = {
        "total_raw_assets": total_raw_assets,
        "deduped_count": total_raw_assets - len(items),
        "children_of": children_of,
        "items": items,
    }
    if db_file:
        _ORGANIC_SNAPSHOT_CACHE[db_file] = (ver_key, snap)
    return snap


def _materialize_channel_dict(c: dict[str, Any]) -> dict[str, Any]:
    """Hydrate JSON fields only for channels actually returned in the requested page (~100 items -> <1 ms)."""
    out = {k: v for k, v in c.items() if not k.startswith("_")}
    try:
        meta = json.loads(c["_raw_meta_s"])
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = {}
    if out["is_diffraction"]:
        meta["is_diffraction"] = True
    try:
        inh_from = json.loads(c["_raw_from_s"])
        if not isinstance(inh_from, list):
            inh_from = []
    except Exception:
        inh_from = []
    out["instrument_meta"] = meta
    out["inherited_from"] = inh_from
    return out


def build_organic_media_view(
    conn: sqlite3.Connection,
    *,
    project_id: str | None = None,
    include_children: bool = True,
    q: str | None = None,
    signal: str = "all",
    modality: str = "all",
    has_caption: bool = False,
    limit_fovs: int = 90,
    offset: int = 0,
) -> dict[str, Any]:
    """4-Axis Organic Scientific Microscopy FOV Engine (`GET /api/media/organic`, <50 ms cold / <10 ms warm)."""
    t0 = time.perf_counter()
    snap = _get_organic_corpus_snapshot(conn)
    children_of: dict[str, list[str]] = snap["children_of"]

    included_project_ids: list[str] = []
    included_set: set[str] | None = None
    rolled_up_from_children = False
    if project_id:
        included_project_ids = [project_id]
        if include_children and project_id in children_of:
            included_project_ids.extend(children_of[project_id])
            rolled_up_from_children = True
        included_set = set(included_project_ids)

    q_low = (q or "").strip().lower()
    mod_filter = (modality or "all").strip().lower()
    sig_filter = (signal or "all").strip().lower()

    fov_map: dict[str, dict[str, Any]] = {}
    matched_raw_count = 0
    matched_dedup_count = 0

    for c in snap["items"]:
        if included_set is not None and c["project_id"] not in included_set:
            continue
        if mod_filter and mod_filter != "all" and c["modality"] != mod_filter:
            continue
        if q_low and q_low not in c["_hay"]:
            continue
        if has_caption and not (c["verified_caption"] or c["inherited_caption"] or c["ocr_text"] or c["vlm_caption"] or c["ppt_provenance"]):
            continue

        matched_raw_count += 1 + int(c["duplicate_count"])
        matched_dedup_count += int(c["duplicate_count"])
        fk = c["_fov_key"]
        grp = fov_map.get(fk)
        if grp is None:
            fov_map[fk] = {
                "fov_key": fk,
                "title": c["_fov_title"],
                "project_id": c["project_id"],
                "project_name": c["_project_name"],
                "project_short": c["_project_short"],
                "sample_condition": c["sample_condition"],
                "parent_dir": c["_parent_dir"],
                "channels": [c],
            }
        else:
            grp["channels"].append(c)

    all_fovs: list[dict[str, Any]] = []
    signal_counts: dict[str, int] = {}
    signal_fov_counts: dict[str, int] = {}
    proj_bucket_acc: dict[str, dict[str, Any]] = {}
    total_assets_all = 0

    for grp in fov_map.values():
        chs = grp["channels"]
        if len(chs) > 1:
            chs.sort(key=lambda c: (int(c["channel_order"]), 1 if c["format"] == "emd" else 0, c["name"].lower()))
        primary = chs[0]
        best_vcap = next((c["verified_caption"] for c in chs if c["verified_caption"]), "")
        best_cap = best_vcap or next((c["inherited_caption"] for c in chs if c["inherited_caption"]), "")
        best_ctx_hint = next((c["context_hint"] for c in chs if c["context_hint"]), "")
        best_ptier = next(
            (c["provenance_tier"] for c in chs if c["provenance_tier"] in ("exact_embed", "dhash_match", "sibling_log")),
            next((c["provenance_tier"] for c in chs if c["provenance_tier"] and c["provenance_tier"] != "none"), "none"),
        )
        best_px = next((c["pixel_size_nm"] for c in chs if c["pixel_size_nm"] is not None), None)
        best_kv = next((c["accelerating_kv"] for c in chs if c["accelerating_kv"] is not None), None)
        best_inst = next((c["_inst_short"] for c in chs if c["_inst_short"]), "")
        best_mag_c = next((c for c in chs if c["magnification_num"] is not None), primary)
        best_date = next((c["_acq_date"] for c in chs if c["_acq_date"]), None)
        best_mtime = max((c["_mtime_iso"] for c in chs), default="")

        seen_sids: set[str] = set()
        merged_ppt: list[dict[str, Any]] = []
        merged_occs: list[dict[str, Any]] = []
        seen_occ_keys: set[tuple[str, int | None, str]] = set()
        for c in chs:
            for pp in c["ppt_provenance"]:
                if pp["slide_id"] not in seen_sids:
                    seen_sids.add(pp["slide_id"])
                    merged_ppt.append(pp)
            for oc in c["occurrences"]:
                okey = (str(oc["container_file_id"]), oc.get("slide_number"), str(oc["match_method"]))
                if okey not in seen_occ_keys:
                    seen_occ_keys.add(okey)
                    merged_occs.append(oc)

        distinct_sigs = list(dict.fromkeys(c["signal"] for c in chs))
        total_dups = sum(int(c["duplicate_count"] or 0) for c in chs)
        total_assets_all += len(chs)
        for c in chs:
            signal_counts[c["signal"]] = signal_counts.get(c["signal"], 0) + 1
        for scode in distinct_sigs:
            signal_fov_counts[scode] = signal_fov_counts.get(scode, 0) + 1

        title = grp["title"]
        if len(chs) >= 2 and "om" in distinct_sigs and "overlay" in distinct_sigs and "原图" not in title:
            title = f"{title} · 原图+叠层"

        is_diff_fov = any(bool(c["is_diffraction"]) for c in chs) or primary["signal"] == "saed"
        cam_len_fov = next((c["camera_length_mm"] for c in chs if c["camera_length_mm"] is not None), None)
        reg_state, reg_reason, v_pairs_map, v_reasons_map, ch_reg_list = _compute_pairwise_fov_registration(chs)

        fov_obj = {
            "fov_key": grp["fov_key"],
            "title": title,
            "project_id": grp["project_id"],
            "project_name": grp["project_name"],
            "project_short": grp["project_short"],
            "sample_condition": grp["sample_condition"],
            "parent_dir": grp["parent_dir"],
            "modality": primary["modality"],
            "primary_modality": primary["modality"],
            "primary_signal": primary["signal"],
            "primary_signal_label": primary["signal_label"],
            "channel_count": len(chs),
            "duplicate_count": total_dups,
            "signals": distinct_sigs,
            "coordinate_space": primary["coordinate_space"],
            "registration_state": reg_state,
            "registration_reason": reg_reason,
            "verified_pair_count": sum(1 for pr in ch_reg_list if pr["verified"]),
            "has_mixed_registration": bool(
                len(chs) > 1
                and any(bool(v_pairs_map.get(str(c["id"]))) for c in chs)
                and not all(bool(v_pairs_map.get(str(c["id"]))) for c in chs)
            ),
            "channel_registrations": ch_reg_list,
            "magnification": best_mag_c["magnification_label"],
            "magnification_num": best_mag_c["magnification_num"],
            "magnification_label": best_mag_c["magnification_label"],
            "scale_tier": best_mag_c["scale_tier"],
            "pixel_size_nm": best_px,
            "accelerating_kv": best_kv,
            "instrument_label": best_inst,
            "is_diffraction": is_diff_fov,
            "camera_length_mm": cam_len_fov,
            "acq_date": best_date,
            "acquisition_date": best_date,
            "mtime_iso": best_mtime or None,
            "inherited_caption": best_cap,
            "verified_caption": best_vcap,
            "context_hint": best_ctx_hint,
            "provenance_tier": best_ptier,
            "occurrences": merged_occs[:8],
            "occurrences_count": len(merged_occs),
            "inherited_from": merged_ppt[:4],
            "ppt_provenance": merged_ppt[:4],
            "slide_provenance": merged_ppt[0] if merged_ppt else None,
            "primary_thumb_url": primary["thumb_url"],
            "primary_media_id": primary["id"],
            "_channels_raw": chs,
            "_v_pairs_map": v_pairs_map,
            "_v_reasons_map": v_reasons_map,
            "_mtime_iso": best_mtime,
            "_has_inst": bool(best_inst or best_px is not None or best_kv is not None),
        }
        all_fovs.append(fov_obj)

        pb_key = grp["project_id"] or "__unassigned__"
        pb = proj_bucket_acc.get(pb_key)
        if pb is None:
            pb = {
                "project_id": grp["project_id"],
                "project_name": grp["project_name"],
                "short_label": grp["project_short"],
                "asset_count": 0,
                "fov_count": 0,
                "multi_channel_fovs": 0,
                "_sigs": set(),
            }
            proj_bucket_acc[pb_key] = pb
        pb["asset_count"] += len(chs)
        pb["fov_count"] += 1
        if len(chs) >= 2:
            pb["multi_channel_fovs"] += 1
        pb["_sigs"].update(distinct_sigs)

    filtered_fovs: list[dict[str, Any]] = []
    for fov in all_fovs:
        if sig_filter and sig_filter != "all":
            if sig_filter not in fov["signals"]:
                continue
            match_ch = next((c for c in fov["_channels_raw"] if c["signal"] == sig_filter), None)
            if match_ch is not None:
                fov = dict(fov)
                fov["primary_signal"] = match_ch["signal"]
                fov["primary_signal_label"] = match_ch["signal_label"]
                fov["primary_thumb_url"] = match_ch["thumb_url"]
                fov["primary_media_id"] = match_ch["id"]
        filtered_fovs.append(fov)

    filtered_fovs.sort(key=lambda f: f["_mtime_iso"], reverse=True)
    filtered_fovs.sort(
        key=lambda f: (
            1 if f["primary_signal"] == "plot" else 0,
            0 if (f["channel_count"] >= 2 and f["primary_signal"] != "plot") else 1,
            -int(f["channel_count"]),
            0 if f["ppt_provenance"] else 1,
            0 if f["_has_inst"] else 1,
            0 if f["inherited_caption"] else 1,
        )
    )

    total_fovs_all = len(all_fovs)
    total_fovs = len(filtered_fovs)
    total_assets = sum(int(f["channel_count"]) for f in filtered_fovs)
    multi_channel_fovs = sum(1 for f in filtered_fovs if f["channel_count"] >= 2)

    # CRITICAL: Build specimen sample_stacks & scale_ladders across the FULL filtered_fovs set BEFORE pagination!
    stack_acc: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for f in filtered_fovs:
        skey = (str(f["project_id"] or ""), str(f["sample_condition"] or "实验样本"))
        stack_acc.setdefault(skey, []).append(f)

    page_fovs_raw = filtered_fovs[int(offset) : int(offset) + int(limit_fovs)]
    page_fovs: list[dict[str, Any]] = []
    for f in page_fovs_raw:
        mat = {k: v for k, v in f.items() if not k.startswith("_")}
        mat_chs = [_materialize_channel_dict(c) for c in f["_channels_raw"]]
        vp_map: dict[str, list[str]] = f.get("_v_pairs_map") or {}
        vr_map: dict[str, str] = f.get("_v_reasons_map") or {}
        for ch in mat_chs:
            cid = str(ch.get("id") or "")
            peers = list(vp_map.get(cid, []))
            ch["verified_pair_ids"] = peers
            if len(mat_chs) <= 1:
                ch["registration_state"] = "unregistered"
                ch["registration_reason"] = "单通道视场"
            elif str(ch.get("coordinate_space") or "") == "reciprocal_space":
                ch["registration_state"] = "related_cross_space"
                ch["registration_reason"] = "倒易空间衍射/FFT 通道，不适用实空间拉帘叠加（请并排对照）"
            elif peers:
                ch["registration_state"] = "verified_registered"
                ch["registration_reason"] = vr_map.get(cid) or mat["registration_reason"]
            else:
                ch["registration_state"] = "candidate_same_fov"
                ch["registration_reason"] = "该通道缺少与同视场其他通道一致的像素标尺或像素尺寸，建议并排对照"
        # Disambiguate duplicate signal_label inside the same FOV (e.g. 'BF-S 明场 · TIF' vs 'BF-S 明场 · EMD')
        if len(mat_chs) > 1:
            lbl_counts: dict[str, int] = {}
            for ch in mat_chs:
                sl = str(ch.get("signal_label") or "")
                lbl_counts[sl] = lbl_counts.get(sl, 0) + 1
            dup_seen: dict[str, int] = {}
            for ch in mat_chs:
                sl = str(ch.get("signal_label") or "")
                if lbl_counts.get(sl, 0) > 1:
                    fmt_tag = str(ch.get("format") or "").upper()
                    if fmt_tag and f"· {fmt_tag}" not in sl and fmt_tag not in sl:
                        cand = f"{sl} · {fmt_tag}"
                    else:
                        cand = sl
                    cnt_c = dup_seen.get(cand, 0) + 1
                    dup_seen[cand] = cnt_c
                    ch["signal_label"] = f"{cand} #{cnt_c}" if cnt_c > 1 else cand
                    cs = str(ch.get("channel_short") or "")
                    if fmt_tag and fmt_tag not in cs:
                        ch["channel_short"] = f"{cs} {fmt_tag}" if cnt_c == 1 else f"{cs} {fmt_tag}#{cnt_c}"
        mat["channels"] = mat_chs
        page_fovs.append(mat)

    sample_stacks: list[dict[str, Any]] = []
    for (spid, scond), sfovs in stack_acc.items():
        # Strictly monotonic macro -> nano -> SAED/FFT ordering
        ladder_sorted = sorted(
            sfovs,
            key=lambda x: (
                0 if x["magnification_num"] is not None else 1,
                float(x["magnification_num"]) if x["magnification_num"] is not None else 0.0,
                -int(x["channel_count"]),
                x["title"],
            ),
        )
        # Deduplicate identical scale labels in scale_ladder (e.g. 100× -> 100× -> 100× collapses to ONE 100× step!)
        dedup_ladder: list[dict[str, Any]] = []
        seen_scale_lbl: dict[str, int] = {}
        for f in ladder_sorted:
            mlbl = str(f["magnification_label"] or "")
            if mlbl and mlbl in seen_scale_lbl:
                # Keep the higher-channel-count representative at this exact scale!
                prev_idx = seen_scale_lbl[mlbl]
                if int(f["channel_count"]) > int(dedup_ladder[prev_idx]["channel_count"]):
                    dedup_ladder[prev_idx] = {
                        "fov_key": f["fov_key"],
                        "title": f["title"],
                        "label": mlbl,
                        "magnification_num": f["magnification_num"],
                        "magnification_label": mlbl,
                        "scale_tier": f["scale_tier"],
                        "primary_signal": f["primary_signal"],
                        "primary_signal_label": f["primary_signal_label"],
                        "channel_count": f["channel_count"],
                        "primary_thumb_url": f["primary_thumb_url"],
                        "primary_media_id": f["primary_media_id"],
                    }
                continue
            if mlbl:
                seen_scale_lbl[mlbl] = len(dedup_ladder)
            dedup_ladder.append(
                {
                    "fov_key": f["fov_key"],
                    "title": f["title"],
                    "label": mlbl,
                    "magnification_num": f["magnification_num"],
                    "magnification_label": mlbl,
                    "scale_tier": f["scale_tier"],
                    "primary_signal": f["primary_signal"],
                    "primary_signal_label": f["primary_signal_label"],
                    "channel_count": f["channel_count"],
                    "primary_thumb_url": f["primary_thumb_url"],
                    "primary_media_id": f["primary_media_id"],
                }
            )
            if len(dedup_ladder) >= 24:
                break
        stack_sigs = list(dict.fromkeys(sig for f in ladder_sorted for sig in f["signals"]))
        sample_stacks.append(
            {
                "stack_key": f"{spid or 'unassigned'}::{scond}",
                "project_id": spid or None,
                "project_name": ladder_sorted[0]["project_name"],
                "sample_condition": scond,
                "fov_count": len(ladder_sorted),
                "asset_count": sum(int(f["channel_count"]) for f in ladder_sorted),
                "multi_channel_fovs": sum(1 for f in ladder_sorted if f["channel_count"] >= 2),
                "signals": stack_sigs,
                "fov_keys": [f["fov_key"] for f in ladder_sorted],
                "scale_ladder": dedup_ladder,
            }
        )
    sample_stacks.sort(
        key=lambda st: (
            0 if any(s != "plot" for s in st["signals"]) else 1,
            -int(st["multi_channel_fovs"]),
            -int(st["fov_count"]),
        )
    )

    project_buckets = sorted(
        [
            {
                "project_id": pb["project_id"],
                "project_name": pb["project_name"],
                "short_label": pb["short_label"],
                "asset_count": pb["asset_count"],
                "fov_count": pb["fov_count"],
                "multi_channel_fovs": pb["multi_channel_fovs"],
                "signals": sorted(pb["_sigs"]),
            }
            for pb in proj_bucket_acc.values()
        ],
        key=lambda x: (-int(x["multi_channel_fovs"]), -int(x["fov_count"]), -int(x["asset_count"])),
    )

    return {
        "total_assets": total_assets,
        "total_assets_all": total_assets_all,
        "total_raw_assets": matched_raw_count if (project_id or q_low or mod_filter != "all" or has_caption) else snap["total_raw_assets"],
        "deduped_count": matched_dedup_count if (project_id or q_low or mod_filter != "all" or has_caption) else snap["deduped_count"],
        "total_fovs": total_fovs,
        "total_fovs_all": total_fovs_all,
        "multi_channel_fovs": multi_channel_fovs,
        "included_project_ids": included_project_ids,
        "rolled_up_from_children": rolled_up_from_children,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "signal_counts": signal_counts,
        "signal_fov_counts": signal_fov_counts,
        "project_buckets": project_buckets,
        "fov_groups": page_fovs,
        "sample_stacks": sample_stacks[:48],
    }
