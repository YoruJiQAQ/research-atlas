"""Lean Academic Paper Library Engine for Research Atlas (Zotero + Cached Fulltext + Figures + Vectors).

Solves three concrete research bottlenecks without duplicating Zotero management or black-box QA wrappers:
  1. Never re-convert PDF -> txt every time an agent reads a paper (pre-parsed Markdown/text + extracted figures cached locally).
  2. Never have to tell the agent where papers live (lock-free Zotero snapshot sync + standard IEEE catalog).
  3. Provide complementary vector semantic search (Qwen/Qwen3-Embedding-8B Float32 cosine + FTS5 fallback) alongside fulltext reading.

All state lives strictly under %LOCALAPPDATA%\ResearchAtlas\ (NEVER writes into Zotero or user workspaces).
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from . import config as _cfg
from .config import (
    DEFAULT_DB_PATH,
    DSH_RAG_STORE_DIR,
    MINERU45_KIT_EXE,
    MINERU_DESKTOP_EXE,
    MINERU_LOCAL_API_BASE,
    PAPERS_DIR,
    PAPERS_FIGURES_DIR,
    PAPERS_FULLTEXT_DIR,
    PAPERS_VECTORS_BIN,
    PAPERS_VECTORS_META,
    SECRETS_PATH,
    ZOTERO_HOME,
    ensure_atlas_dirs,
    get_siliconflow_api_key_with_source,
    load_settings,
)
from .schema import ensure_migrations, get_connection, utc_now_iso


def _is_zotero_enabled(settings: dict[str, Any] | None = None) -> bool:
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        try:
            return bool(fn("zotero", settings))
        except Exception:
            return False
    return False


def _is_mineru_enabled(settings: dict[str, Any] | None = None) -> bool:
    fn = getattr(_cfg, "is_optional_module_enabled", None)
    if callable(fn):
        try:
            return bool(fn("mineru", settings))
        except Exception:
            return False
    return False

DEFAULT_SILICONFLOW_BASE = "https://api.siliconflow.cn/v1"
DEFAULT_PAPER_EMBED_MODEL = "Qwen/Qwen3-Embedding-8B"
DEFAULT_PAPER_RERANK_MODEL = "Qwen/Qwen3-Reranker-0.6B"
DEFAULT_PAPER_EMBED_DIM = 4096

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$", re.MULTILINE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DETAILS_BLOCK_RE = re.compile(r"<details>.*?</details>", re.IGNORECASE | re.DOTALL)
_DOI_IN_TEXT_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>)\],;]+)", re.IGNORECASE)
_ARXIV_IN_TEXT_RE = re.compile(r"\barXiv[:\s]*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.IGNORECASE)
_ELSEVIER_PII_RE = re.compile(r"^S\d{12,}[A-Z0-9]*$", re.IGNORECASE)
_FIG_LABEL_RE = re.compile(
    r"^\s*((?:(?:Extended\s+Data|Supplementary)\s+)?(?:Fig(?:ure)?s?\.?|FIG(?:URE)?\.?|Table|TABLE|Scheme|Chart|图|表)\s*[S]?\d+[A-Za-z]?(?:\s*[-–—]\s*\d+)?)\b",
    re.IGNORECASE,
)


def _clean_bib_text(raw: str) -> str:
    """Strip HTML tags/entities (e.g. <i>Ab initio</i>, &ndash;) from Zotero titles/venues."""
    if not raw:
        return ""
    s = html.unescape(str(raw))
    s = _HTML_TAG_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _normalize_venue_casing(venue: str) -> str:
    v = _clean_bib_text(venue).rstrip(",.")
    if not v:
        return ""
    if v.lower() == "science advances":
        return "Science Advances"
    if v.lower() == "nature communications":
        return "Nature Communications"
    return v


def _infer_doc_type(item_type: str, venue: str, doi: str, title: str, collections: list[str]) -> str:
    it = (item_type or "").lower()
    v_l = (venue or "").lower()
    t_l = (title or "").lower()
    d_l = (doi or "").lower()
    if it in ("videorecording", "webpage"):
        return "media"
    if it in ("book", "booksection"):
        return "book"
    if it == "thesis" or "thesis" in t_l or "dissertation" in t_l:
        return "thesis"
    if it == "preprint" or "arxiv" in v_l or "arxiv" in d_l or "biorxiv" in v_l or "chemrxiv" in v_l:
        return "preprint"
    if not venue and not doi and (
        any("草稿" in c for c in collections)
        or any(k in t_l for k in ("proposal", "计划", "草稿", "research statement", "开题"))
    ):
        return "draft"
    return "paper"


# ---------------------------------------------------------------------------
# Provider Config (never prints or exports secrets)
# ---------------------------------------------------------------------------


def load_siliconflow_config() -> dict[str, str]:
    """Load SiliconFlow base URL, embedding/rerank model, and API key from Atlas settings/secrets or DSH fallback."""
    s = load_settings()
    base_url = (
        os.environ.get("SILICONFLOW_BASE_URL", "").strip()
        or str(s.get("siliconflow_base_url") or "").strip()
        or DEFAULT_SILICONFLOW_BASE
    )
    embed_model = (
        os.environ.get("PAPER_EMBEDDING_MODEL", "").strip()
        or str(s.get("paper_embedding_model") or "").strip()
        or DEFAULT_PAPER_EMBED_MODEL
    )
    rerank_model = (
        os.environ.get("PAPER_RERANK_MODEL", "").strip()
        or str(s.get("paper_rerank_model") or "").strip()
        or DEFAULT_PAPER_RERANK_MODEL
    )
    api_key, key_source = get_siliconflow_api_key_with_source()

    return {
        "base_url": base_url.rstrip("/"),
        "api_key": api_key or "",
        "key_source": key_source,
        "embedding_model": embed_model,
        "rerank_model": rerank_model,
    }


# ---------------------------------------------------------------------------
# Standard IEEE Citation Formatter
# ---------------------------------------------------------------------------


def _format_single_ieee_author(first_name: str, last_name: str) -> str:
    fn = (first_name or "").strip()
    ln = (last_name or "").strip()
    if not fn:
        return ln
    if not ln:
        return fn
    # Keep CJK full names intact (e.g. "张伟")
    if re.search(r"[\u4e00-\u9fff]", fn + ln):
        return f"{ln}{fn}"
    # Format western initials: "Jean-Luc" -> "J.-L.", "Zijing" -> "Z.", "A. M." -> "A. M."
    parts = [p for p in re.split(r"\s+", fn) if p]
    initials: list[str] = []
    for part in parts:
        if "-" in part:
            sub = [f"{s[0].upper()}." for s in part.split("-") if s and s[0].isalpha()]
            if sub:
                initials.append("-".join(sub))
        else:
            clean = part.rstrip(".")
            if clean and clean[0].isalpha():
                initials.append(f"{clean[0].upper()}.")
    init_str = " ".join(initials)
    return f"{init_str} {ln}".strip() if init_str else ln


def format_ieee_authors(creators: list[dict[str, Any]]) -> str:
    authors = [c for c in creators if str(c.get("creatorType") or "author") in ("author", "presenter", "programmer")]
    if not authors:
        authors = creators
    names = [
        _format_single_ieee_author(str(c.get("firstName") or ""), str(c.get("lastName") or ""))
        for c in authors
    ]
    names = [n for n in names if n]
    if not names:
        return "Anon."
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    if len(names) <= 6:
        return ", ".join(names[:-1]) + f", and {names[-1]}"
    return f"{names[0]} et al."


def extract_year(date_str: str) -> str:
    m = _YEAR_RE.search(str(date_str or ""))
    return m.group(1) if m else ""


def format_ieee_citation(
    *,
    item_type: str,
    creators: list[dict[str, Any]],
    title: str,
    venue: str = "",
    year: str = "",
    volume: str = "",
    issue: str = "",
    pages: str = "",
    publisher: str = "",
    doi: str = "",
) -> str:
    """Format a clean, HTML-free standard IEEE reference string."""
    auth = format_ieee_authors(creators)
    t_clean = _clean_bib_text(title or "Untitled").rstrip(".")
    v_clean = _normalize_venue_casing(venue)
    y_clean = extract_year(year) or (year or "").strip()
    vol = (volume or "").strip()
    iss = (issue or "").strip()
    pp_raw = (pages or "").strip()
    is_elsevier_pii = bool(_ELSEVIER_PII_RE.match(pp_raw))
    pp = "" if is_elsevier_pii else pp_raw
    pub = _clean_bib_text(publisher).rstrip(",.")
    doi_c = (doi or "").strip().rstrip(".,;")
    if doi_c.lower().startswith("https://doi.org/"):
        doi_c = doi_c[16:]
    elif doi_c.lower().startswith("http://dx.doi.org/"):
        doi_c = doi_c[18:]

    if item_type == "book":
        segs = [f"{auth}, {t_clean}"]
        pub_part = ", ".join(x for x in (pub, y_clean) if x)
        if pub_part:
            segs.append(pub_part)
        out = ". ".join(segs)
        if doi_c:
            out += f", doi: {doi_c}"
        return out.rstrip(".") + "."

    parts: list[str] = [f'{auth}, "{t_clean},"']
    if item_type in ("conferencePaper", "bookSection"):
        if v_clean:
            parts.append(f"in {v_clean}")
        if pub and item_type == "bookSection":
            parts.append(pub)
    else:
        if v_clean:
            parts.append(v_clean)
        elif item_type == "preprint":
            parts.append("Preprint")

    if vol:
        parts.append(f"vol. {vol}")
    if iss:
        parts.append(f"no. {iss}")
    if pp:
        p_prefix = "pp." if ("-" in pp or "–" in pp or "," in pp) else "p."
        parts.append(f"{p_prefix} {pp}")
    elif is_elsevier_pii:
        parts.append("in press")
    if y_clean:
        parts.append(y_clean)
    if doi_c:
        parts.append(f"doi: {doi_c}")

    if len(parts) == 1:
        return f'{auth}, "{t_clean}."'
    return parts[0] + " " + ", ".join(parts[1:]) + "."


# ---------------------------------------------------------------------------
# Lock-Free Zotero SQLite Snapshot Reader
# ---------------------------------------------------------------------------


def _resolve_zotero_pdf_path(att_key: str, raw_path: str, storage_dir: Path) -> Path | None:
    rp = (raw_path or "").strip()
    if not rp:
        # Fallback: inspect storage/<att_key>/*.pdf
        d = storage_dir / att_key
        if d.is_dir():
            pdfs = sorted(d.glob("*.pdf"))
            if pdfs:
                return pdfs[0]
        return None
    if rp.startswith("storage:"):
        fname = rp[len("storage:") :].lstrip("/\\")
        cand = storage_dir / att_key / fname
        if cand.exists():
            return cand
        d = storage_dir / att_key
        if d.is_dir():
            pdfs = sorted(d.glob("*.pdf"))
            if pdfs:
                return pdfs[0]
        return cand
    p = Path(rp)
    return p if p.exists() else None


def read_zotero_snapshot(
    zotero_home: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read all non-deleted regular items + PDF attachments from Zotero via temp copy (zero lock errors!)."""
    if zotero_home is not None:
        zhome = zotero_home
    else:
        cfg_z = str(load_settings().get("paper_zotero_home") or "").strip()
        zhome = Path(cfg_z) if cfg_z else ZOTERO_HOME
    zdb = zhome / "zotero.sqlite"
    storage_dir = zhome / "storage"
    if not zdb.exists():
        raise FileNotFoundError(f"Zotero database not found at {zdb}")

    with tempfile.TemporaryDirectory(prefix="atlas-zotero-snap-") as td:
        snap = Path(td) / "zotero.sqlite"
        shutil.copy2(zdb, snap)
        for suf in ("-wal", "-shm"):
            side = Path(str(zdb) + suf)
            if side.exists():
                try:
                    shutil.copy2(side, Path(str(snap) + suf))
                except OSError:
                    pass

        zconn = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
        zconn.row_factory = sqlite3.Row
        try:
            # 1. Collection hierarchy names
            coll_rows = zconn.execute(
                "SELECT collectionID, collectionName, parentCollectionID FROM collections;"
            ).fetchall()
            coll_map = {int(r["collectionID"]): (str(r["collectionName"]), r["parentCollectionID"]) for r in coll_rows}

            def _coll_path(cid: int) -> str:
                parts: list[str] = []
                cur: int | None = cid
                seen: set[int] = set()
                while cur is not None and cur in coll_map and cur not in seen:
                    seen.add(cur)
                    nm, par = coll_map[cur]
                    parts.append(nm)
                    cur = int(par) if par is not None else None
                return " / ".join(reversed(parts))

            item_colls: dict[int, list[str]] = {}
            for r in zconn.execute("SELECT itemID, collectionID FROM collectionItems;").fetchall():
                item_colls.setdefault(int(r["itemID"]), []).append(_coll_path(int(r["collectionID"])))

            item_tags: dict[int, list[str]] = {}
            for r in zconn.execute(
                "SELECT it.itemID, t.name FROM itemTags it JOIN tags t ON t.tagID = it.tagID;"
            ).fetchall():
                item_tags.setdefault(int(r["itemID"]), []).append(str(r["name"]))

            # 2. Regular non-deleted items
            items_rows = zconn.execute(
                """
                SELECT i.itemID, i.key, it.typeName, i.dateModified
                FROM items i
                JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
                LEFT JOIN deletedItems di ON di.itemID = i.itemID
                WHERE di.itemID IS NULL
                  AND it.typeName NOT IN ('attachment', 'note', 'annotation');
                """
            ).fetchall()
            item_ids = [int(r["itemID"]) for r in items_rows]

            fields_by_item: dict[int, dict[str, str]] = {}
            for r in zconn.execute(
                """
                SELECT id.itemID, f.fieldName, idv.value
                FROM itemData id
                JOIN fields f ON f.fieldID = id.fieldID
                JOIN itemDataValues idv ON idv.valueID = id.valueID;
                """
            ).fetchall():
                fields_by_item.setdefault(int(r["itemID"]), {})[str(r["fieldName"])] = str(r["value"] or "")

            creators_by_item: dict[int, list[dict[str, Any]]] = {}
            for r in zconn.execute(
                """
                SELECT ic.itemID, c.firstName, c.lastName, ct.creatorType, ic.orderIndex
                FROM itemCreators ic
                JOIN creators c ON c.creatorID = ic.creatorID
                JOIN creatorTypes ct ON ct.creatorTypeID = ic.creatorTypeID
                ORDER BY ic.itemID, ic.orderIndex ASC;
                """
            ).fetchall():
                creators_by_item.setdefault(int(r["itemID"]), []).append(
                    {
                        "firstName": str(r["firstName"] or ""),
                        "lastName": str(r["lastName"] or ""),
                        "creatorType": str(r["creatorType"] or "author"),
                    }
                )

            # 3. PDF attachments (prefer attachment with existing PDF file & storageHash)
            atts_by_parent: dict[int, list[dict[str, Any]]] = {}
            standalone_atts: list[dict[str, Any]] = []
            for r in zconn.execute(
                """
                SELECT i.itemID, i.key AS att_key, ia.parentItemID, ia.path, ia.contentType, ia.storageHash
                FROM itemAttachments ia
                JOIN items i ON i.itemID = ia.itemID
                LEFT JOIN deletedItems di ON di.itemID = ia.itemID
                WHERE di.itemID IS NULL
                  AND (ia.contentType = 'application/pdf' OR LOWER(COALESCE(ia.path, '')) LIKE '%.pdf');
                """
            ).fetchall():
                att_key = str(r["att_key"])
                pdf_p = _resolve_zotero_pdf_path(att_key, str(r["path"] or ""), storage_dir)
                att_obj = {
                    "att_key": att_key,
                    "parent_id": int(r["parentItemID"]) if r["parentItemID"] is not None else None,
                    "raw_path": str(r["path"] or ""),
                    "pdf_path": str(pdf_p) if pdf_p else "",
                    "pdf_exists": bool(pdf_p and pdf_p.exists()),
                    "storage_hash": str(r["storageHash"] or ""),
                }
                if att_obj["parent_id"] is not None:
                    atts_by_parent.setdefault(att_obj["parent_id"], []).append(att_obj)
                else:
                    standalone_atts.append(att_obj)

            papers_out: list[dict[str, Any]] = []
            att_to_paper_key: dict[str, str] = {}

            for r in items_rows:
                iid = int(r["itemID"])
                pkey = str(r["key"])
                itype = str(r["typeName"])
                flds = fields_by_item.get(iid, {})
                creators = creators_by_item.get(iid, [])
                title = flds.get("title") or flds.get("shortTitle") or f"Untitled ({pkey})"
                venue = (
                    flds.get("publicationTitle")
                    or flds.get("proceedingsTitle")
                    or flds.get("bookTitle")
                    or flds.get("repository")
                    or flds.get("websiteTitle")
                    or flds.get("institution")
                    or flds.get("university")
                    or ""
                )
                year = extract_year(flds.get("date", ""))
                volume = flds.get("volume", "")
                issue = flds.get("issue", "")
                pages = flds.get("pages", "")
                publisher = flds.get("publisher", "")
                doi = flds.get("DOI", "")
                url = flds.get("url", "")
                abstract = re.sub(r"\s+", " ", flds.get("abstractNote", "")).strip()

                atts = atts_by_parent.get(iid, [])
                atts.sort(key=lambda a: (0 if a["pdf_exists"] else 1, a["att_key"]))
                primary_att = atts[0] if atts else None
                for a in atts:
                    att_to_paper_key[a["att_key"]] = pkey

                ieee = format_ieee_citation(
                    item_type=itype,
                    creators=creators,
                    title=title,
                    venue=venue,
                    year=year,
                    volume=volume,
                    issue=issue,
                    pages=pages,
                    publisher=publisher,
                    doi=doi,
                )
                papers_out.append(
                    {
                        "paper_key": pkey,
                        "attachment_key": primary_att["att_key"] if primary_att else "",
                        "all_attachment_keys": [a["att_key"] for a in atts],
                        "item_type": itype,
                        "title": title,
                        "authors": creators,
                        "venue": venue,
                        "year": year,
                        "volume": volume,
                        "issue": issue,
                        "pages": pages,
                        "doi": doi,
                        "url": url,
                        "ieee_citation": ieee,
                        "collections": sorted(set(item_colls.get(iid, []))),
                        "tags": sorted(set(item_tags.get(iid, []))),
                        "abstract": abstract,
                        "pdf_path": primary_att["pdf_path"] if primary_att else "",
                        "pdf_md5": primary_att["storage_hash"] if primary_att else "",
                        "zotero_uri": f"zotero://select/library/items/{pkey}",
                    }
                )

            # Include standalone PDF attachments not attached to any parent item
            for sa in standalone_atts:
                if not sa["pdf_exists"]:
                    continue
                ak = sa["att_key"]
                stem = Path(sa["pdf_path"]).stem
                att_to_paper_key[ak] = ak
                papers_out.append(
                    {
                        "paper_key": ak,
                        "attachment_key": ak,
                        "all_attachment_keys": [ak],
                        "item_type": "document",
                        "title": stem,
                        "authors": [],
                        "venue": "",
                        "year": extract_year(stem),
                        "volume": "",
                        "issue": "",
                        "pages": "",
                        "doi": "",
                        "url": "",
                        "ieee_citation": format_ieee_citation(
                            item_type="document",
                            creators=[],
                            title=stem,
                            year=extract_year(stem),
                        ),
                        "collections": [],
                        "tags": [],
                        "abstract": "",
                        "pdf_path": sa["pdf_path"],
                        "pdf_md5": sa["storage_hash"],
                        "zotero_uri": f"zotero://select/library/items/{ak}",
                    }
                )

            return papers_out, att_to_paper_key
        finally:
            zconn.close()


# ---------------------------------------------------------------------------
# Fulltext TOC, Abstract Backfill, Chunking & MinerU / PyMuPDF Extraction
# ---------------------------------------------------------------------------


def extract_toc_from_markdown(text: str) -> list[dict[str, Any]]:
    toc: list[dict[str, Any]] = []
    for m in _HEADING_RE.finditer(text):
        lvl = len(m.group(1))
        heading = re.sub(r"\s+", " ", m.group(2)).strip()
        if len(heading) < 2 or len(heading) > 160:
            continue
        toc.append({"level": lvl, "heading": heading, "offset": m.start()})
        if len(toc) >= 250:
            break
    return toc


def _strip_hallucinated_chart_details(text: str) -> str:
    """Remove MinerU VLM-guessed <details> chart tables before chunking/embedding so hallucinations never pollute vector search."""
    if not text or "<details>" not in text.lower():
        return text
    return _DETAILS_BLOCK_RE.sub("", text)


def _clean_caption_candidate(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    return re.sub(r"^[\*_#>\s]+", "", s).strip()


def _extract_fig_label(caption: str) -> str:
    m = _FIG_LABEL_RE.match(_clean_caption_candidate(caption))
    return m.group(1).strip() if m else ""


def _recover_caption_from_fulltext(fulltext_md: str, img_filename: str) -> str:
    """Recover verbatim paper caption adjacent to `![](images/<img_filename>)` in fulltext Markdown."""
    if not fulltext_md or not img_filename:
        return ""
    idx = fulltext_md.find(img_filename)
    if idx < 0:
        return ""
    # Look at the next 2800 chars (after any <details>...</details> block) AND preceding 700 chars
    after_raw = fulltext_md[idx : idx + 2800]
    after_clean = _DETAILS_BLOCK_RE.sub("\n", after_raw)
    after_lines = [ln.strip() for ln in after_clean.splitlines()[1:] if ln.strip() and not ln.strip().startswith("![")]
    for ln in after_lines[:6]:
        cand = _clean_caption_candidate(ln)
        if _FIG_LABEL_RE.match(cand):
            return cand[:3000]
    before_raw = fulltext_md[max(0, idx - 700) : idx]
    before_lines = [ln.strip() for ln in before_raw.splitlines() if ln.strip() and not ln.strip().startswith("![")]
    for ln in reversed(before_lines[-5:]):
        cand = _clean_caption_candidate(ln)
        if _FIG_LABEL_RE.match(cand):
            return cand[:3000]
    return ""


def _enrich_paper_metadata_from_fulltext(conn: sqlite3.Connection, paper_key: str, text: str) -> None:
    """Read-only backfill of missing DOI / year in atlas.db from cached paper header and regenerate clean IEEE citation."""
    r = conn.execute(
        """
        SELECT item_type, title, authors_json, venue, year, volume, issue, pages, doi, collections_json
        FROM papers WHERE paper_key = ?;
        """,
        (paper_key,),
    ).fetchone()
    if not r:
        return
    head = (text or "")[:3500]
    doi = str(r["doi"] or "").strip()
    year = str(r["year"] or "").strip()
    venue = str(r["venue"] or "").strip()
    changed = False

    if not doi:
        dm = _DOI_IN_TEXT_RE.search(head)
        if dm:
            doi = dm.group(1).rstrip(".,;)")
            changed = True
        else:
            am = _ARXIV_IN_TEXT_RE.search(head)
            if am:
                doi = f"10.48550/arXiv.{am.group(1)}"
                if not venue:
                    venue = "arXiv"
                changed = True
    if not year:
        ym = _YEAR_RE.search(head[:1800])
        if ym:
            year = ym.group(1)
            changed = True

    try:
        authors = json.loads(r["authors_json"] or "[]")
    except Exception:
        authors = []
    try:
        colls = json.loads(r["collections_json"] or "[]")
    except Exception:
        colls = []

    new_ieee = format_ieee_citation(
        item_type=str(r["item_type"] or "journalArticle"),
        creators=authors,
        title=str(r["title"] or ""),
        venue=venue,
        year=year,
        volume=str(r["volume"] or ""),
        issue=str(r["issue"] or ""),
        pages=str(r["pages"] or ""),
        doi=doi,
    )
    doc_type = _infer_doc_type(str(r["item_type"] or ""), venue, doi, str(r["title"] or ""), colls)
    conn.execute(
        """
        UPDATE papers
        SET doi = ?, year = ?, venue = ?, ieee_citation = ?, doc_type = ?
        WHERE paper_key = ?;
        """,
        (doi, year, venue, new_ieee, doc_type, paper_key),
    )


def _norm_dedup_title(title: str) -> str:
    s = unicodedata.normalize("NFKC", _clean_bib_text(title)).lower()
    # Strip web-page site suffixes ("... | Journal of Applied Physics | AIP Publishing")
    s = re.sub(r"\s+\|\s+.*$", "", s)
    # Strip Zotero exported filename suffixes ("... - 2010 - Author(1)")
    s = re.sub(r"\s*[-–—]\s*(?:19|20)\d{2}\s*[-–—]\s*.*$", "", s)
    s = re.sub(r"\(\d+\)\s*$", "", s)
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", s)
    return s


def _norm_dedup_abstract(abstract: str) -> str:
    s = unicodedata.normalize("NFKC", _clean_bib_text(abstract)).lower()
    s = re.sub(r"\$[^$]{1,40}\$", "", s)  # remove LaTeX formulas so MinerU vs PyMuPDF match
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", s)
    return s[:140]


def _extract_fulltext_title_norm(fulltext_path: str) -> str:
    if not fulltext_path:
        return ""
    fp = Path(fulltext_path)
    if not fp.exists():
        return ""
    try:
        head = fp.read_text(encoding="utf-8", errors="ignore")[:1800]
    except OSError:
        return ""
    for m in _HEADING_RE.finditer(head):
        h = m.group(2).strip()
        if len(h) >= 22 and not re.match(r"^(?:page\s+\d+|abstract|introduction|contents)\b", h, re.IGNORECASE):
            return _norm_dedup_title(h)
    return ""


def reconcile_paper_duplicates_and_doc_types(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read-only canonical selection across duplicate Zotero items (never modifies Zotero!).

    Canonical priority: MinerU > PyMuPDF > no-PDF, then figure+table count, then metadata completeness.
    If the MinerU winner lacks clean Zotero bibliographic metadata (e.g. bare filename title '23_19')
    that a duplicate entry has, enrich the canonical atlas.db row with the clean citation metadata.
    """
    rows = conn.execute(
        """
        SELECT paper_key, item_type, title, authors_json, venue, year, volume, issue, pages, doi,
               ieee_citation, collections_json, abstract, pdf_path, fulltext_path, fulltext_parser,
               fulltext_chars, figure_count, table_count, vector_ready
        FROM papers;
        """
    ).fetchall()

    # Reset duplicate_of first & refresh doc_type cleanly
    conn.execute("UPDATE papers SET duplicate_of = '';")
    buckets: dict[str, list[dict[str, Any]]] = {}

    for r in rows:
        d = dict(r)
        pk = str(d["paper_key"])
        doi_l = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(d["doi"] or "").strip(), flags=re.IGNORECASE).lower().rstrip(".,;")
        title_s = str(d["title"] or "")
        nt = _norm_dedup_title(title_s)
        na = _norm_dedup_abstract(str(d["abstract"] or ""))
        try:
            colls = json.loads(d["collections_json"] or "[]")
        except Exception:
            colls = []
        dt = _infer_doc_type(str(d["item_type"] or ""), str(d["venue"] or ""), doi_l, title_s, colls)
        conn.execute("UPDATE papers SET doc_type = ? WHERE paper_key = ?;", (dt, pk))

        if doi_l and len(doi_l) >= 8:
            buckets.setdefault(f"doi:{doi_l}", []).append(d)
        if len(nt) >= 18:
            buckets.setdefault(f"title:{nt}", []).append(d)
        if len(na) >= 85:
            buckets.setdefault(f"abs:{na[:95]}", []).append(d)
        # Also index first real Markdown title heading for bare-filename standalone PDFs (e.g. '23_19')
        if len(nt) < 18 and d.get("fulltext_path"):
            ft_nt = _extract_fulltext_title_norm(str(d["fulltext_path"]))
            if len(ft_nt) >= 22:
                buckets.setdefault(f"title:{ft_nt}", []).append(d)

    # Union-find over paper_keys sharing DOI, normalized title, fulltext heading, or abstract prefix
    parent: dict[str, str] = {str(r["paper_key"]): str(r["paper_key"]) for r in rows}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for grp in buckets.values():
        if len(grp) < 2:
            continue
        first_k = str(grp[0]["paper_key"])
        for other in grp[1:]:
            _union(first_k, str(other["paper_key"]))

    row_by_pk = {str(r["paper_key"]): dict(r) for r in rows}
    clusters: dict[str, list[dict[str, Any]]] = {}
    for pk in row_by_pk:
        clusters.setdefault(_find(pk), []).append(row_by_pk[pk])

    dup_count = 0
    dup_groups_summary: list[dict[str, Any]] = []

    def _meta_richness(item: dict[str, Any]) -> int:
        try:
            auths = json.loads(item.get("authors_json") or "[]")
        except Exception:
            auths = []
        tlen = len(_norm_dedup_title(str(item.get("title") or "")))
        return (
            (3 if item.get("doi") else 0)
            + (2 if item.get("venue") else 0)
            + (2 if auths else 0)
            + (1 if item.get("year") else 0)
            + (1 if tlen >= 20 else 0)
        )

    def _canon_rank(item: dict[str, Any]) -> tuple[int, int, int, int, int]:
        parser = str(item.get("fulltext_parser") or "none")
        p_rank = 2 if parser == "mineru" else (1 if parser == "pymupdf" else 0)
        has_pdf = 1 if str(item.get("pdf_path") or "").strip() else 0
        ft_ok = 1 if int(item.get("fulltext_chars") or 0) > 0 else 0
        richness = int(item.get("figure_count") or 0) + int(item.get("table_count") or 0) * 3
        return (p_rank, ft_ok, has_pdf, richness, _meta_richness(item))

    for clist in clusters.values():
        if len(clist) < 2:
            continue
        clist.sort(key=_canon_rank, reverse=True)
        winner = clist[0]
        w_key = str(winner["paper_key"])

        # If a duplicate carries substantially richer Zotero metadata (e.g. real title/authors/DOI vs '23_19'), borrow it in atlas.db!
        best_meta = max(clist, key=_meta_richness)
        if _meta_richness(best_meta) > _meta_richness(winner) + 1:
            merged_colls = sorted(
                set(json.loads(winner.get("collections_json") or "[]"))
                | set(json.loads(best_meta.get("collections_json") or "[]"))
            )
            conn.execute(
                """
                UPDATE papers
                SET item_type = ?, title = ?, authors_json = ?, venue = ?, year = ?,
                    volume = ?, issue = ?, pages = ?, doi = ?, ieee_citation = ?,
                    collections_json = ?
                WHERE paper_key = ?;
                """,
                (
                    best_meta["item_type"],
                    best_meta["title"],
                    best_meta["authors_json"],
                    best_meta["venue"],
                    best_meta["year"],
                    best_meta["volume"],
                    best_meta["issue"],
                    best_meta["pages"],
                    best_meta["doi"],
                    best_meta["ieee_citation"],
                    json.dumps(merged_colls, ensure_ascii=False),
                    w_key,
                ),
            )
            winner["title"] = best_meta["title"]

        losers: list[str] = []
        for loser in clist[1:]:
            l_key = str(loser["paper_key"])
            conn.execute("UPDATE papers SET duplicate_of = ? WHERE paper_key = ?;", (w_key, l_key))
            losers.append(l_key)
            dup_count += 1
        dup_groups_summary.append(
            {
                "canonical_key": w_key,
                "canonical_parser": winner.get("fulltext_parser") or "none",
                "title": str(winner.get("title") or "")[:100],
                "duplicate_keys": losers,
            }
        )
    conn.commit()
    return {"duplicate_count": dup_count, "duplicate_groups": dup_groups_summary}


def extract_abstract_from_fulltext(text: str) -> str:
    """Extract abstract text from parsed Markdown/txt if Zotero abstractNote is blank."""
    head = text[:12000]
    m = re.search(
        r"(?:^|\n)(?:#{1,4}\s*)?(?:abstract|a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|摘\s*要)\b[:.\s]*\n+(.*?)(?:\n#{1,4}\s|\n\s*(?:keywords?|index terms|1\.?\s+introduction|引言|关键词)\b|\Z)",
        head,
        re.IGNORECASE | re.DOTALL,
    )
    if m:
        cand = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(cand) >= 60:
            return cand[:2200]
    # Secondary heuristic: first substantial non-heading paragraph within first 5000 chars
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", head[:5000])]
    for p in paras:
        if len(p) >= 180 and not p.startswith("#") and not p.startswith("|") and not p.startswith("!["):
            return p[:1800]
    return ""


def _clean_html_table_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    s = html.unescape(raw_html)
    # Convert simple HTML table rows/cells to Markdown-like pipe lines
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", s, flags=re.IGNORECASE | re.DOTALL)
    if rows:
        md_lines: list[str] = []
        for idx, r in enumerate(rows[:40]):
            cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, flags=re.IGNORECASE | re.DOTALL)
            cleaned = [re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", c)).strip() for c in cells]
            if cleaned:
                md_lines.append("| " + " | ".join(cleaned) + " |")
                if idx == 0:
                    md_lines.append("| " + " | ".join("---" for _ in cleaned) + " |")
        if md_lines:
            return "\n".join(md_lines)[:6000]
    return re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", s)).strip()[:4000]


def parse_mineru_figures(
    content_list_path: Path,
    images_dir: Path | None,
    fulltext_md: str = "",
) -> list[dict[str, Any]]:
    """Extract chart, image, and table entries with verbatim paper caption priority (two-stage caption recovery)."""
    if not content_list_path.exists():
        return []
    try:
        raw = json.loads(content_list_path.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(raw, str):
            raw = json.loads(raw)
        if not isinstance(raw, list):
            return []
    except Exception:
        return []

    figs: list[dict[str, Any]] = []
    idx = 0
    for b_i, block in enumerate(raw):
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "").lower()
        if btype not in ("chart", "image", "table", "figure"):
            continue
        kind = "image" if btype == "figure" else btype
        cap_list = (
            block.get("chart_caption")
            or block.get("image_caption")
            or block.get("img_caption")
            or block.get("table_caption")
            or []
        )
        foot_list = (
            block.get("chart_footnote")
            or block.get("image_footnote")
            or block.get("table_footnote")
            or []
        )
        if isinstance(cap_list, str):
            cap_list = [cap_list]
        if isinstance(foot_list, str):
            foot_list = [foot_list]
        caption = " ".join(str(x).strip() for x in cap_list if str(x).strip())
        footnote = " ".join(str(x).strip() for x in foot_list if str(x).strip())
        if footnote:
            caption = f"{caption} ({footnote})".strip() if caption else footnote
        caption = re.sub(r"\s+", " ", caption).strip()
        cap_source = "mineru_caption" if caption else ""

        img_rel = str(block.get("img_path") or block.get("image_path") or "").strip()
        img_abs = ""
        img_fname = ""
        if img_rel and images_dir is not None:
            img_fname = Path(img_rel).name
            cand = images_dir / img_fname
            if cand.exists():
                img_abs = str(cand)

        # Stage-2 verbatim caption recovery: if MinerU left caption blank, inspect same-page adjacent text blocks & fulltext MD!
        cur_pidx = block.get("page_idx")
        if not caption:
            for neighbor_idx in (b_i + 1, b_i - 1, b_i + 2, b_i - 2):
                if 0 <= neighbor_idx < len(raw) and isinstance(raw[neighbor_idx], dict):
                    nb = raw[neighbor_idx]
                    nb_pidx = nb.get("page_idx")
                    if cur_pidx is not None and nb_pidx is not None and nb_pidx != cur_pidx:
                        continue
                    nb_type = str(nb.get("type") or "").lower()
                    if nb_type in ("text", "image_caption", "table_caption", "chart_caption", "caption"):
                        ntxt = _clean_caption_candidate(str(nb.get("text") or ""))
                        if _FIG_LABEL_RE.match(ntxt):
                            caption = ntxt[:3000]
                            cap_source = "adjacent_text_block"
                            break
        if not caption and fulltext_md and img_fname:
            rec = _recover_caption_from_fulltext(fulltext_md, img_fname)
            if rec:
                caption = rec
                cap_source = "fulltext_adjacent"

        # Skip tiny logo/header images that have neither caption nor table content and are tiny (< 10 KiB)
        if kind == "image" and not caption and img_abs:
            try:
                if Path(img_abs).stat().st_size < 10_240:
                    continue
            except OSError:
                pass

        table_md = ""
        if kind == "chart" and block.get("content"):
            cand_md = str(block.get("content") or "").strip()
            # Reject obvious MinerU runaway hallucinations (<nl> tokens or >45 rows)
            if "<nl>" not in cand_md and cand_md.count("\n") <= 45:
                table_md = cand_md[:6000]
        elif kind == "table" and block.get("table_body"):
            table_md = _clean_html_table_to_text(str(block.get("table_body") or ""))

        if not img_abs and not caption and not table_md:
            continue

        idx += 1
        figs.append(
            {
                "fig_index": idx,
                "kind": kind,
                "sub_type": str(block.get("sub_type") or ""),
                "figure_label": _extract_fig_label(caption),
                "caption_source": cap_source or "none",
                "page_idx": int(block["page_idx"]) if block.get("page_idx") is not None else None,
                "caption": caption[:3000],
                "extracted_table_md": table_md,
                "image_path": img_abs,
                "bbox_json": json.dumps(block.get("bbox") or []),
            }
        )
    return figs


def _parse_pdf_via_pymupdf(pdf_path: Path, paper_key: str) -> tuple[str, list[dict[str, Any]]]:
    """Fast local fallback PDF -> Markdown + embedded figure image extractor via PyMuPDF."""
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    fig_dir = PAPERS_FIGURES_DIR / paper_key
    pages_md: list[str] = []
    figs: list[dict[str, Any]] = []
    fig_idx = 0
    seen_xrefs: set[int] = set()

    try:
        for pno in range(len(doc)):
            page = doc[pno]
            txt = (page.get_text("text") or "").strip()
            if txt:
                pages_md.append(f"## Page {pno + 1}\n\n{txt}")

            # Extract non-trivial embedded figure images (>= 180x140 px, <= 40 per paper)
            if fig_idx < 40:
                cap_matches = re.findall(
                    r"(?:Fig(?:ure)?\.?\s*\d+[A-Za-z]?[^\n]{0,220}|Table\s*\d+[^\n]{0,220})",
                    txt,
                    flags=re.IGNORECASE,
                )
                cap_hint = cap_matches[0].strip() if cap_matches else ""
                for img_info in page.get_images(full=True):
                    xref = int(img_info[0])
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)
                    try:
                        base_img = doc.extract_image(xref)
                        w = int(base_img.get("width") or 0)
                        h = int(base_img.get("height") or 0)
                        ibytes = base_img.get("image") or b""
                        if w < 180 or h < 140 or len(ibytes) < 8_192:
                            continue
                        ext = str(base_img.get("ext") or "png").lower()
                        if ext not in ("png", "jpg", "jpeg", "webp"):
                            ext = "png"
                        fig_dir.mkdir(parents=True, exist_ok=True)
                        fig_idx += 1
                        out_p = fig_dir / f"p{pno + 1}_fig{fig_idx}.{ext}"
                        out_p.write_bytes(ibytes)
                        figs.append(
                            {
                                "fig_index": fig_idx,
                                "kind": "image",
                                "sub_type": "pymupdf_embed",
                                "page_idx": pno,
                                "caption": cap_hint[:600],
                                "extracted_table_md": "",
                                "image_path": str(out_p),
                                "bbox_json": "[]",
                            }
                        )
                        if fig_idx >= 40:
                            break
                    except Exception:
                        continue
    finally:
        doc.close()

    return "\n\n".join(pages_md), figs


def parse_mineru_v45_structured(
    structured_path: Path,
    images_dir: Path | None,
    fulltext_md: str = "",
) -> list[dict[str, Any]]:
    """Extract verbatim-caption figures, charts, and tables from MinerU 4.5 structured_content.json (or middle_json 2.1)."""
    if not structured_path.exists():
        return []
    try:
        raw = json.loads(structured_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    pages = raw.get("pages") if isinstance(raw, dict) else None
    if not isinstance(pages, list):
        return []

    figs: list[dict[str, Any]] = []
    idx = 0
    for p_pos, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        pidx = int(page["page_idx"]) if page.get("page_idx") is not None else p_pos
        blocks = page.get("blocks") or []
        if not isinstance(blocks, list):
            continue
        for b_i, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "").lower()
            if btype not in ("chart", "image", "table", "figure"):
                continue
            kind = "image" if btype == "figure" else btype

            # Extract captions & footnotes (supports both structured_content.json and middle_json 2.1 nested content)
            cap_parts: list[str] = []
            foot_parts: list[str] = []
            img_rel = str(block.get("image_source") or block.get("image_path") or "").strip()
            table_md = ""

            if isinstance(block.get("captions"), list):
                for c in block["captions"]:
                    txt = c.get("content") if isinstance(c, dict) else str(c)
                    if txt and str(txt).strip():
                        cap_parts.append(str(txt).strip())
            if isinstance(block.get("footnotes"), list):
                for f in block["footnotes"]:
                    txt = f.get("content") if isinstance(f, dict) else str(f)
                    if txt and str(txt).strip():
                        foot_parts.append(str(txt).strip())

            # Middle JSON 2.1 nested content list fallback
            bcontent = block.get("content")
            if isinstance(bcontent, list):
                for sub in bcontent:
                    if not isinstance(sub, dict):
                        continue
                    stype = str(sub.get("type") or "").lower()
                    if stype.endswith("_caption") or stype == "caption":
                        for cc in (sub.get("content") or []):
                            if isinstance(cc, dict) and cc.get("content"):
                                cap_parts.append(str(cc["content"]).strip())
                    elif stype.endswith("_footnote") or stype == "footnote":
                        for ff in (sub.get("content") or []):
                            if isinstance(ff, dict) and ff.get("content"):
                                foot_parts.append(str(ff["content"]).strip())
                    elif stype.endswith("_body"):
                        if not img_rel and sub.get("image_path"):
                            img_rel = str(sub["image_path"]).strip()
                        if kind == "table" and isinstance(sub.get("content"), str) and sub["content"].strip():
                            table_md = _clean_html_table_to_text(sub["content"])
            elif isinstance(bcontent, str) and kind == "table" and bcontent.strip():
                table_md = bcontent.strip()[:6000]

            caption = " ".join(cap_parts).strip()
            footnote = " ".join(foot_parts).strip()
            if footnote:
                caption = f"{caption} ({footnote})".strip() if caption else footnote
            caption = re.sub(r"\s+", " ", caption).strip()
            cap_source = "mineru45_caption" if caption else ""

            img_abs = ""
            img_fname = ""
            if img_rel and images_dir is not None:
                img_fname = Path(img_rel).name
                cand = images_dir / img_fname
                if cand.exists():
                    img_abs = str(cand)

            # Stage-2 fallback: same-page adjacent text blocks or fulltext adjacent caption
            if not caption:
                for neighbor_idx in (b_i + 1, b_i - 1, b_i + 2, b_i - 2):
                    if 0 <= neighbor_idx < len(blocks) and isinstance(blocks[neighbor_idx], dict):
                        nb = blocks[neighbor_idx]
                        if str(nb.get("type") or "").lower() in ("text", "caption", "image_caption", "table_caption"):
                            ntxt_raw = nb.get("content") if isinstance(nb.get("content"), str) else ""
                            ntxt = _clean_caption_candidate(ntxt_raw)
                            if _FIG_LABEL_RE.match(ntxt):
                                caption = ntxt[:3000]
                                cap_source = "adjacent_text_block"
                                break
            if not caption and fulltext_md and img_fname:
                rec = _recover_caption_from_fulltext(fulltext_md, img_fname)
                if rec:
                    caption = rec
                    cap_source = "fulltext_adjacent"

            if kind == "image" and not caption and img_abs:
                try:
                    if Path(img_abs).stat().st_size < 4_096:
                        continue
                except OSError:
                    pass
            if not img_abs and not caption and not table_md:
                continue

            idx += 1
            figs.append(
                {
                    "fig_index": idx,
                    "kind": kind,
                    "sub_type": "mineru45_webp" if img_abs.lower().endswith(".webp") else "",
                    "figure_label": _extract_fig_label(caption),
                    "caption_source": cap_source or "none",
                    "page_idx": pidx,
                    "caption": caption[:3000],
                    "extracted_table_md": table_md,
                    "image_path": img_abs,
                    "bbox_json": json.dumps(block.get("bbox") or []),
                }
            )
    return figs


def _parse_pdf_via_mineru45(
    pdf_path: Path,
    paper_key: str,
    *,
    tier: str = "standard",
) -> tuple[str, list[dict[str, Any]]] | None:
    """High-fidelity native Windows GPU MinerU 4.5 parse via `mineru-kit parse --format zip --disable-image-analysis`."""
    if not MINERU45_KIT_EXE.exists():
        return None
    import subprocess

    eff_tier = tier if tier in ("basic", "standard", "advanced") else "standard"
    out_dir = PAPERS_FIGURES_DIR / f"{paper_key}_mineru45"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_zip = out_dir / f"{paper_key}.zip"
    if out_zip.exists():
        try:
            out_zip.unlink()
        except OSError:
            pass

    cmd = [
        str(MINERU45_KIT_EXE),
        "parse",
        str(pdf_path),
        "-o",
        str(out_zip),
        "--format",
        "zip",
        "--tier",
        eff_tier,
        "--disable-image-analysis",
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=900,
    )
    if res.returncode != 0 or not out_zip.exists():
        return None

    try:
        with zipfile.ZipFile(out_zip, "r") as zf:
            zf.extractall(out_dir)
    except Exception:
        return None
    finally:
        try:
            out_zip.unlink()
        except OSError:
            pass

    md_path = out_dir / "markdown.md"
    if not md_path.exists():
        mds = sorted(out_dir.rglob("*.md"))
        if not mds:
            return None
        md_path = mds[0]
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    if not text.strip():
        return None

    img_dir = out_dir / "images"
    sc_path = out_dir / "structured_content.json"
    mj_path = out_dir / "middle_json.json"
    figs: list[dict[str, Any]] = []
    if sc_path.exists():
        figs = parse_mineru_v45_structured(sc_path, img_dir if img_dir.exists() else None, fulltext_md=text)
    elif mj_path.exists():
        figs = parse_mineru_v45_structured(mj_path, img_dir if img_dir.exists() else None, fulltext_md=text)
    return text, figs


def _parse_pdf_via_mineru_desktop(pdf_path: Path, paper_key: str, *, tier: str = "standard") -> tuple[str, list[dict[str, Any]]] | None:
    """High-fidelity local MinerU parse: prefers isolated MinerU 4.5 GPU venv, falls back to legacy CLI."""
    if not _is_mineru_enabled():
        return None
    if MINERU45_KIT_EXE.exists():
        res45 = _parse_pdf_via_mineru45(pdf_path, paper_key, tier=tier)
        if res45 is not None and res45[0].strip():
            return res45

    if not MINERU_DESKTOP_EXE.exists():
        return None
    import subprocess

    out_dir = PAPERS_FIGURES_DIR / f"{paper_key}_mineru"
    out_dir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [str(MINERU_DESKTOP_EXE), "-p", str(pdf_path), "-o", str(out_dir), "-m", "auto", "-b", "pipeline", "-l", "ch"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if res.returncode != 0:
        return None
    mds = sorted(out_dir.rglob("*.md"))
    if not mds:
        return None
    text = mds[0].read_text(encoding="utf-8", errors="ignore")
    cls = sorted(out_dir.rglob("*_content_list.json"))
    figs: list[dict[str, Any]] = []
    if cls:
        img_dir = cls[0].parent / "images"
        figs = parse_mineru_figures(cls[0], img_dir if img_dir.exists() else None, fulltext_md=text)
    return text, figs


def _mineru_api_healthy(api_base: str = MINERU_LOCAL_API_BASE) -> bool:
    if not _is_mineru_enabled():
        return False
    try:
        req = urllib.request.Request(f"{api_base.rstrip('/')}/docs", method="GET")
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def chunk_markdown_text(
    paper_key: str,
    text: str,
    *,
    chunk_size: int = 4096,
    overlap: int = 400,
) -> list[dict[str, Any]]:
    """Smart paragraph/heading chunker stripping MinerU <details> chart hallucinations before vector indexing."""
    cleaned = _strip_hallucinated_chart_details(text or "").strip()
    if not cleaned:
        return []
    paras = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[dict[str, Any]] = []
    cur_parts: list[str] = []
    cur_len = 0
    cur_heading = ""
    chunk_heading = ""

    def _flush() -> None:
        nonlocal cur_parts, cur_len, chunk_heading
        if not cur_parts:
            return
        body = "\n\n".join(cur_parts).strip()
        if not body:
            cur_parts = []
            cur_len = 0
            return
        idx = len(chunks)
        h = hashlib.sha1(f"{paper_key}:{idx}:{body[:120]}".encode("utf-8", errors="ignore")).hexdigest()[:10]
        chunks.append(
            {
                "chunk_id": f"{paper_key}-{idx}-{h}",
                "paper_key": paper_key,
                "chunk_idx": idx,
                "section_heading": chunk_heading[:160],
                "text": body,
            }
        )
        # Keep trailing overlap
        tail = body[-overlap:] if overlap > 0 and len(body) > overlap else ""
        cur_parts = [tail] if tail else []
        cur_len = len(tail)
        chunk_heading = cur_heading

    for para in paras:
        hm = _HEADING_RE.match(para)
        if hm:
            cur_heading = re.sub(r"\s+", " ", hm.group(2)).strip()
            if not chunk_heading:
                chunk_heading = cur_heading
        if len(para) > chunk_size:
            if cur_parts:
                _flush()
            pos = 0
            step = max(512, chunk_size - overlap)
            while pos < len(para):
                part = para[pos : pos + chunk_size]
                idx = len(chunks)
                h = hashlib.sha1(f"{paper_key}:{idx}:{part[:120]}".encode("utf-8", errors="ignore")).hexdigest()[:10]
                chunks.append(
                    {
                        "chunk_id": f"{paper_key}-{idx}-{h}",
                        "paper_key": paper_key,
                        "chunk_idx": idx,
                        "section_heading": cur_heading[:160],
                        "text": part,
                    }
                )
                pos += step
            continue

        if cur_len + len(para) + 2 > chunk_size and cur_parts:
            _flush()
        if not chunk_heading:
            chunk_heading = cur_heading
        cur_parts.append(para)
        cur_len += len(para) + 2

    if cur_parts:
        # Flush final remainder only if it adds non-overlap content
        if not chunks or len("\n\n".join(cur_parts)) > overlap + 40:
            _flush()
    return chunks


# ---------------------------------------------------------------------------
# SiliconFlow Embedding Client (L2-normalized Float32 append to vectors.bin)
# ---------------------------------------------------------------------------


def _call_siliconflow_embeddings(texts: list[str], cfg: dict[str, str], timeout_s: float = 45.0) -> list[list[float]]:
    if not cfg.get("api_key"):
        raise RuntimeError("SiliconFlow API key not configured")
    payload = json.dumps(
        {
            "model": cfg.get("embedding_model") or DEFAULT_PAPER_EMBED_MODEL,
            "input": texts,
            "encoding_format": "float",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{cfg['base_url']}/embeddings",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
    vecs: list[list[float]] = []
    for it in items:
        emb = [float(x) for x in (it.get("embedding") or [])]
        norm = math.sqrt(sum(v * v for v in emb)) or 1.0
        vecs.append([v / norm for v in emb])
    return vecs


def _load_vectors_meta() -> dict[str, Any]:
    if PAPERS_VECTORS_META.exists():
        try:
            return json.loads(PAPERS_VECTORS_META.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "dim": DEFAULT_PAPER_EMBED_DIM,
        "count": 0,
        "model": DEFAULT_PAPER_EMBED_MODEL,
        "dtype": "float32",
        "normalized": True,
    }


def _save_vectors_meta(meta: dict[str, Any]) -> None:
    ensure_atlas_dirs()
    PAPERS_VECTORS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def embed_pending_chunks(conn: sqlite3.Connection, *, max_chunks: int | None = None, batch_size: int = 16) -> dict[str, Any]:
    """Incrementally embed only chunks where vector_row IS NULL and append normalized Float32 rows to vectors.bin."""
    cfg = load_siliconflow_config()
    if not cfg.get("api_key"):
        return {"ok": False, "embedded": 0, "skipped_reason": "siliconflow_api_key_not_configured"}

    lim_sql = f"LIMIT {int(max_chunks)}" if max_chunks and max_chunks > 0 else ""
    pending = conn.execute(
        f"SELECT chunk_id, paper_key, text FROM paper_chunks WHERE vector_row IS NULL ORDER BY paper_key, chunk_idx {lim_sql};"
    ).fetchall()
    if not pending:
        return {"ok": True, "embedded": 0, "total_vectors": _load_vectors_meta().get("count", 0)}

    ensure_atlas_dirs()
    meta = _load_vectors_meta()
    cur_count = int(meta.get("count") or 0)
    dim = int(meta.get("dim") or DEFAULT_PAPER_EMBED_DIM)
    if PAPERS_VECTORS_BIN.exists():
        actual_rows = PAPERS_VECTORS_BIN.stat().st_size // (dim * 4)
        cur_count = actual_rows

    embedded = 0
    affected_papers: set[str] = set()
    errors: list[str] = []

    with open(PAPERS_VECTORS_BIN, "ab") as f_bin:
        for i in range(0, len(pending), batch_size):
            batch = pending[i : i + batch_size]
            texts = [str(r["text"])[:8000] for r in batch]
            try:
                vecs = _call_siliconflow_embeddings(texts, cfg)
                if len(vecs) != len(batch):
                    raise RuntimeError(f"Embedding count mismatch: expected {len(batch)}, got {len(vecs)}")
                for r, vec in zip(batch, vecs):
                    if cur_count == 0 and len(vec) > 0:
                        dim = len(vec)
                    if len(vec) != dim:
                        raise RuntimeError(f"Embedding dim mismatch: expected {dim}, got {len(vec)}")
                    f_bin.write(struct.pack(f"<{dim}f", *vec))
                    conn.execute(
                        "UPDATE paper_chunks SET vector_row = ? WHERE chunk_id = ?;",
                        (cur_count, str(r["chunk_id"])),
                    )
                    cur_count += 1
                    embedded += 1
                    affected_papers.add(str(r["paper_key"]))
                conn.commit()
            except Exception as exc:
                errors.append(str(exc))
                break

    meta["dim"] = dim
    meta["count"] = cur_count
    meta["model"] = cfg.get("embedding_model") or DEFAULT_PAPER_EMBED_MODEL
    meta["updated_at"] = utc_now_iso()
    _save_vectors_meta(meta)

    for pk in affected_papers:
        _refresh_paper_counts(conn, pk)
    conn.commit()

    return {
        "ok": len(errors) == 0,
        "embedded": embedded,
        "total_vectors": cur_count,
        "dim": dim,
        "errors": errors,
    }


def _refresh_paper_counts(conn: sqlite3.Connection, paper_key: str) -> None:
    fig_c = int(
        conn.execute(
            "SELECT COUNT(*) FROM paper_figures WHERE paper_key = ? AND kind IN ('image', 'chart');",
            (paper_key,),
        ).fetchone()[0]
    )
    tbl_c = int(
        conn.execute(
            "SELECT COUNT(*) FROM paper_figures WHERE paper_key = ? AND kind = 'table';",
            (paper_key,),
        ).fetchone()[0]
    )
    chk_row = conn.execute(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN vector_row IS NOT NULL THEN 1 ELSE 0 END) AS vecs FROM paper_chunks WHERE paper_key = ?;",
        (paper_key,),
    ).fetchone()
    chk_total = int(chk_row["total"] or 0)
    chk_vecs = int(chk_row["vecs"] or 0)
    conn.execute(
        """
        UPDATE papers
        SET figure_count = ?, table_count = ?, chunk_count = ?, vector_ready = ?, updated_at = ?
        WHERE paper_key = ?;
        """,
        (fig_c, tbl_c, chk_total, 1 if (chk_total > 0 and chk_vecs == chk_total) else 0, utc_now_iso(), paper_key),
    )


def _compute_file_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Bootstrap from Existing DSH RAG Store (Zero Re-Parsing / Zero Re-Embedding!)
# ---------------------------------------------------------------------------


def bootstrap_from_dsh(
    conn: sqlite3.Connection,
    *,
    dsh_store_dir: Path | None = None,
    zotero_home: Path | None = None,
) -> dict[str, Any]:
    """One-time idempotent import of Zotero IEEE metadata + existing DSH MinerU fulltext, figures, and 8,140 vectors."""
    t0 = time.perf_counter()
    ensure_atlas_dirs()
    ensure_migrations(conn)

    z_papers, att_to_pkey = read_zotero_snapshot(zotero_home)
    now_iso = utc_now_iso()

    # 1. Upsert all Zotero items with standard IEEE citations
    for zp in z_papers:
        conn.execute(
            """
            INSERT INTO papers (
                paper_key, attachment_key, item_type, title, authors_json, venue, year,
                volume, issue, pages, doi, url, ieee_citation, collections_json, tags_json,
                abstract, pdf_path, pdf_md5, zotero_uri, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_key) DO UPDATE SET
                attachment_key = excluded.attachment_key,
                item_type = excluded.item_type,
                title = excluded.title,
                authors_json = excluded.authors_json,
                venue = excluded.venue,
                year = excluded.year,
                volume = excluded.volume,
                issue = excluded.issue,
                pages = excluded.pages,
                doi = excluded.doi,
                url = excluded.url,
                ieee_citation = excluded.ieee_citation,
                collections_json = excluded.collections_json,
                tags_json = excluded.tags_json,
                abstract = CASE WHEN excluded.abstract != '' THEN excluded.abstract ELSE papers.abstract END,
                pdf_path = excluded.pdf_path,
                pdf_md5 = CASE WHEN excluded.pdf_md5 != '' THEN excluded.pdf_md5 ELSE papers.pdf_md5 END,
                zotero_uri = excluded.zotero_uri,
                updated_at = excluded.updated_at;
            """,
            (
                zp["paper_key"],
                zp["attachment_key"],
                zp["item_type"],
                zp["title"],
                json.dumps(zp["authors"], ensure_ascii=False),
                zp["venue"],
                zp["year"],
                zp["volume"],
                zp["issue"],
                zp["pages"],
                zp["doi"],
                zp["url"],
                zp["ieee_citation"],
                json.dumps(zp["collections"], ensure_ascii=False),
                json.dumps(zp["tags"], ensure_ascii=False),
                zp["abstract"],
                zp["pdf_path"],
                zp["pdf_md5"],
                zp["zotero_uri"],
                now_iso,
            ),
        )
    conn.commit()

    # 2. Locate primary DSH KB (largest vec.bin / raw directory)
    dsh_root = dsh_store_dir or DSH_RAG_STORE_DIR
    kbs_dir = dsh_root / "kbs"
    best_kb: Path | None = None
    if kbs_dir.exists():
        cands = [d for d in kbs_dir.iterdir() if d.is_dir() and (d / "vec.bin").exists() and (d / "chunks.json").exists()]
        if cands:
            cands.sort(key=lambda d: (d / "vec.bin").stat().st_size, reverse=True)
            best_kb = cands[0]

    if best_kb is None:
        return {
            "ok": True,
            "zotero_items": len(z_papers),
            "dsh_imported_fulltexts": 0,
            "dsh_imported_figures": 0,
            "dsh_imported_vectors": 0,
            "note": "No pre-built DSH KB with vec.bin found; Zotero catalog synced.",
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }

    # Find raw/src-* and artifacts/src-*
    raw_dirs = [d for d in (best_kb / "raw").iterdir() if d.is_dir()] if (best_kb / "raw").exists() else []
    art_dirs = [d for d in (best_kb / "artifacts").iterdir() if d.is_dir()] if (best_kb / "artifacts").exists() else []
    raw_dir = raw_dirs[0] if raw_dirs else None
    art_dir = art_dirs[0] if art_dirs else None

    fulltext_imported = 0
    figures_imported = 0
    tables_imported = 0

    if raw_dir is not None:
        for txt_file in sorted(raw_dir.glob("*.txt")):
            att_key = txt_file.stem
            pkey = att_to_pkey.get(att_key)
            if not pkey:
                # Check if paper_key matches directly
                exists_r = conn.execute("SELECT paper_key FROM papers WHERE paper_key = ?;", (att_key,)).fetchone()
                if exists_r:
                    pkey = att_key
                else:
                    continue

            text = txt_file.read_text(encoding="utf-8", errors="ignore")
            dest_md = PAPERS_FULLTEXT_DIR / f"{pkey}.md"
            dest_md.write_text(text, encoding="utf-8")
            toc = extract_toc_from_markdown(text)

            cur_abs = str(conn.execute("SELECT abstract FROM papers WHERE paper_key = ?;", (pkey,)).fetchone()[0] or "")
            new_abs = cur_abs if len(cur_abs) >= 40 else (extract_abstract_from_fulltext(text) or cur_abs)

            art_subdir_str = ""
            if art_dir is not None:
                cl_path = art_dir / f"{att_key}.content_list.json"
                img_dir = art_dir / f"{att_key}.images"
                if cl_path.exists():
                    art_subdir_str = str(img_dir if img_dir.exists() else art_dir)
                    figs = parse_mineru_figures(cl_path, img_dir if img_dir.exists() else None, fulltext_md=text)
                    conn.execute("DELETE FROM paper_figures WHERE paper_key = ?;", (pkey,))
                    for fg in figs:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO paper_figures
                                (paper_key, fig_index, kind, sub_type, figure_label, caption_source,
                                 page_idx, caption, extracted_table_md, image_path, bbox_json)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                pkey,
                                fg["fig_index"],
                                fg["kind"],
                                fg["sub_type"],
                                fg.get("figure_label", ""),
                                fg.get("caption_source", "mineru_caption"),
                                fg["page_idx"],
                                fg["caption"],
                                fg["extracted_table_md"],
                                fg["image_path"],
                                fg["bbox_json"],
                            ),
                        )
                        if fg["kind"] == "table":
                            tables_imported += 1
                        else:
                            figures_imported += 1

            conn.execute(
                """
                UPDATE papers
                SET fulltext_path = ?, fulltext_chars = ?, fulltext_parser = 'mineru',
                    toc_json = ?, artifacts_dir = ?, abstract = ?, updated_at = ?
                WHERE paper_key = ?;
                """,
                (
                    str(dest_md),
                    len(text),
                    json.dumps(toc, ensure_ascii=False),
                    art_subdir_str,
                    new_abs,
                    now_iso,
                    pkey,
                ),
            )
            _enrich_paper_metadata_from_fulltext(conn, pkey, text)
            fulltext_imported += 1
        conn.commit()

    # 3. Import pre-computed chunks + vectors.bin (1-to-1 Float32 zero re-embedding!)
    vec_json = json.loads((best_kb / "vec.json").read_text(encoding="utf-8"))
    vec_ids: list[str] = list(vec_json.get("ids") or [])
    dim = int(vec_json.get("dim") or DEFAULT_PAPER_EMBED_DIM)
    vec_row_by_id = {cid: idx for idx, cid in enumerate(vec_ids)}

    shutil.copy2(best_kb / "vec.bin", PAPERS_VECTORS_BIN)
    _save_vectors_meta(
        {
            "dim": dim,
            "count": len(vec_ids),
            "model": DEFAULT_PAPER_EMBED_MODEL,
            "dtype": "float32",
            "normalized": True,
            "bootstrapped_from": str(best_kb),
            "updated_at": now_iso,
        }
    )

    chunks_raw = json.loads((best_kb / "chunks.json").read_text(encoding="utf-8"))
    conn.execute("DELETE FROM paper_chunks;")
    conn.execute("DELETE FROM paper_chunks_fts;")

    chunks_imported = 0
    vectors_linked = 0
    touched_papers: set[str] = set()

    # Propagate nearest preceding Markdown heading across consecutive chunks of the same paper!
    last_heading_by_paper: dict[str, str] = {}
    for ch in chunks_raw:
        cid = str(ch.get("id") or "")
        file_ref = str(ch.get("file") or "")
        att_key = Path(file_ref).stem
        pkey = att_to_pkey.get(att_key)
        if not pkey:
            continue
        ctext = str(ch.get("text") or "")
        if not ctext.strip():
            continue
        cidx = int(ch.get("idx") or 0)
        vrow = vec_row_by_id.get(cid)
        hm = _HEADING_RE.search(ctext)
        if hm:
            sec_h = re.sub(r"\s+", " ", hm.group(2)).strip()[:160]
            last_heading_by_paper[pkey] = sec_h
        else:
            sec_h = last_heading_by_paper.get(pkey, "")
        fts_text = _strip_hallucinated_chart_details(ctext)

        conn.execute(
            """
            INSERT OR REPLACE INTO paper_chunks (chunk_id, paper_key, chunk_idx, section_heading, text, vector_row)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (cid, pkey, cidx, sec_h, ctext, vrow),
        )
        conn.execute(
            "INSERT INTO paper_chunks_fts (chunk_id, paper_key, section_heading, text) VALUES (?, ?, ?, ?);",
            (cid, pkey, sec_h, fts_text),
        )
        chunks_imported += 1
        if vrow is not None:
            vectors_linked += 1
        touched_papers.add(pkey)

    for pk in touched_papers:
        _refresh_paper_counts(conn, pk)
    # Also refresh papers that had fulltext/figures without chunks
    for r in conn.execute("SELECT paper_key FROM papers WHERE fulltext_chars > 0;").fetchall():
        pk = str(r["paper_key"])
        if pk not in touched_papers:
            _refresh_paper_counts(conn, pk)
    dedup_info = reconcile_paper_duplicates_and_doc_types(conn)
    conn.commit()

    return {
        "ok": True,
        "zotero_items": len(z_papers),
        "dsh_kb": best_kb.name,
        "dsh_imported_fulltexts": fulltext_imported,
        "dsh_imported_figures": figures_imported,
        "dsh_imported_tables": tables_imported,
        "dsh_imported_chunks": chunks_imported,
        "dsh_linked_vectors": vectors_linked,
        "vector_dim": dim,
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


# ---------------------------------------------------------------------------
# Incremental Maintenance Command (Zotero Sync + Parse New PDFs + Embed Delta)
# ---------------------------------------------------------------------------


def get_paper_library_status(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_migrations(conn)
    cfg_settings = load_settings()
    zotero_on = _is_zotero_enabled(cfg_settings)
    mineru_on = _is_mineru_enabled(cfg_settings)
    if not zotero_on:
        return {
            "ok": True,
            "enabled": False,
            "zotero_enabled": False,
            "mineru_enabled": mineru_on,
            "message": "Zotero paper library module is disabled. Enable optional_modules.zotero in Settings to sync local Zotero papers.",
            "papers_total_raw": 0,
            "papers_canonical": 0,
            "duplicate_entries": 0,
            "papers_with_pdf": 0,
            "fulltext_ready": 0,
            "fulltext_mineru": 0,
            "fulltext_pymupdf": 0,
            "pending_pdf_parse": 0,
            "pending_items": [],
            "duplicate_groups": [],
            "figures_total": 0,
            "tables_total": 0,
            "chunks_total": 0,
            "chunks_vectorized": 0,
            "chunks_pending_embed": 0,
            "vector_dim": DEFAULT_PAPER_EMBED_DIM,
            "vector_model": DEFAULT_PAPER_EMBED_MODEL,
            "vectors_bin_exists": False,
            "siliconflow_configured": False,
            "mineru_api_online": False,
            "mineru45_ready": False,
            "mineru45_path": "",
        }
    tot = int(conn.execute("SELECT COUNT(*) FROM papers;").fetchone()[0])
    canon_tot = int(conn.execute("SELECT COUNT(*) FROM papers WHERE COALESCE(duplicate_of, '') = '';").fetchone()[0])
    dup_tot = tot - canon_tot
    with_pdf = int(conn.execute("SELECT COUNT(*) FROM papers WHERE COALESCE(duplicate_of, '') = '' AND pdf_path != '';").fetchone()[0])
    parsed_mineru = int(conn.execute("SELECT COUNT(*) FROM papers WHERE COALESCE(duplicate_of, '') = '' AND fulltext_parser = 'mineru';").fetchone()[0])
    parsed_pymupdf = int(conn.execute("SELECT COUNT(*) FROM papers WHERE COALESCE(duplicate_of, '') = '' AND fulltext_parser = 'pymupdf';").fetchone()[0])
    pending_rows = conn.execute(
        """
        SELECT paper_key, title, pdf_path, duplicate_of
        FROM papers
        WHERE pdf_path != '' AND (fulltext_path = '' OR fulltext_chars = 0)
        ORDER BY COALESCE(duplicate_of, '') ASC, paper_key ASC;
        """
    ).fetchall()
    pending_canonical = [
        {"paper_key": str(r["paper_key"]), "title": str(r["title"] or "")[:100], "pdf_path": str(r["pdf_path"] or "")}
        for r in pending_rows
        if not str(r["duplicate_of"] or "")
    ]
    dup_rows = conn.execute(
        """
        SELECT d.paper_key, d.duplicate_of, d.fulltext_parser AS dup_parser,
               c.title, c.fulltext_parser AS canonical_parser
        FROM papers d
        JOIN papers c ON c.paper_key = d.duplicate_of
        WHERE COALESCE(d.duplicate_of, '') != ''
        ORDER BY d.duplicate_of, d.paper_key;
        """
    ).fetchall()
    dup_groups: dict[str, dict[str, Any]] = {}
    for dr in dup_rows:
        ck = str(dr["duplicate_of"])
        g = dup_groups.setdefault(
            ck,
            {
                "canonical_key": ck,
                "canonical_parser": str(dr["canonical_parser"] or "none"),
                "title": _clean_bib_text(str(dr["title"] or ""))[:100],
                "duplicate_keys": [],
            },
        )
        g["duplicate_keys"].append(f"{dr['paper_key']}({dr['dup_parser'] or 'none'})")

    fig_cnt = int(conn.execute("SELECT COUNT(*) FROM paper_figures WHERE kind IN ('image', 'chart');").fetchone()[0])
    tbl_cnt = int(conn.execute("SELECT COUNT(*) FROM paper_figures WHERE kind = 'table';").fetchone()[0])
    chk_total = int(conn.execute("SELECT COUNT(*) FROM paper_chunks;").fetchone()[0])
    chk_vec = int(conn.execute("SELECT COUNT(*) FROM paper_chunks WHERE vector_row IS NOT NULL;").fetchone()[0])
    chk_pending = chk_total - chk_vec
    vmeta = _load_vectors_meta()
    sf_cfg = load_siliconflow_config()

    return {
        "ok": True,
        "enabled": True,
        "zotero_enabled": True,
        "mineru_enabled": mineru_on,
        "papers_total_raw": tot,
        "papers_canonical": canon_tot,
        "duplicate_entries": dup_tot,
        "papers_with_pdf": with_pdf,
        "fulltext_ready": parsed_mineru + parsed_pymupdf,
        "fulltext_mineru": parsed_mineru,
        "fulltext_pymupdf": parsed_pymupdf,
        "pending_pdf_parse": len(pending_canonical),
        "pending_items": pending_canonical,
        "duplicate_groups": list(dup_groups.values()),
        "figures_total": fig_cnt,
        "tables_total": tbl_cnt,
        "chunks_total": chk_total,
        "chunks_vectorized": chk_vec,
        "chunks_pending_embed": chk_pending,
        "vector_dim": vmeta.get("dim", DEFAULT_PAPER_EMBED_DIM),
        "vector_model": vmeta.get("model", DEFAULT_PAPER_EMBED_MODEL),
        "vectors_bin_exists": PAPERS_VECTORS_BIN.exists(),
        "siliconflow_configured": bool(sf_cfg.get("api_key")),
        "mineru_api_online": _mineru_api_healthy() if mineru_on else False,
        "mineru45_ready": bool(mineru_on and MINERU45_KIT_EXE.exists()),
        "mineru45_path": str(MINERU45_KIT_EXE) if (mineru_on and MINERU45_KIT_EXE.exists()) else "",
    }


def refresh_existing_enrichment(
    conn: sqlite3.Connection,
    *,
    dsh_store_dir: Path | None = None,
) -> dict[str, Any]:
    """Non-destructive in-place refresh of IEEE citations, DOI/year enrichment, dedup, verbatim captions,
    chunk section headings, and <details>-free FTS5 index.

    CRITICAL INVARIANT: NEVER overwrites vectors.bin or paper_chunks.vector_row!
    """
    t0 = time.perf_counter()
    ensure_atlas_dirs()
    ensure_migrations(conn)

    # 1. Locate DSH MinerU artifacts directory (if present) for two-stage verbatim caption recovery
    dsh_root = dsh_store_dir or DSH_RAG_STORE_DIR
    art_dirs: list[Path] = []
    kbs_dir = dsh_root / "kbs"
    if kbs_dir.exists():
        for kb in kbs_dir.iterdir():
            adir = kb / "artifacts"
            if adir.is_dir():
                for sub in adir.iterdir():
                    if sub.is_dir():
                        art_dirs.append(sub)

    def _find_mineru_content_list(att_key: str, artifacts_dir_str: str) -> tuple[Path | None, Path | None]:
        candidates: list[tuple[Path, Path]] = []
        if artifacts_dir_str:
            ap = Path(artifacts_dir_str)
            if ap.name.endswith(".images"):
                cl = ap.parent / f"{ap.name[:-7]}.content_list.json"
                candidates.append((cl, ap))
            elif att_key:
                candidates.append((ap / f"{att_key}.content_list.json", ap / f"{att_key}.images"))
        if att_key:
            for ad in art_dirs:
                candidates.append((ad / f"{att_key}.content_list.json", ad / f"{att_key}.images"))
        for cl, imd in candidates:
            if cl.exists():
                return cl, (imd if imd.exists() else None)
        return None, None

    # 2. Refresh IEEE citations (strip HTML/PII), backfill DOI/year, update TOC up to 250 headings, recover verbatim captions
    rows = conn.execute(
        """
        SELECT paper_key, attachment_key, fulltext_path, fulltext_parser, artifacts_dir
        FROM papers;
        """
    ).fetchall()

    papers_enriched = 0
    mineru_papers_refreshed = 0
    captions_before = int(conn.execute("SELECT COUNT(*) FROM paper_figures WHERE TRIM(COALESCE(caption, '')) != '';").fetchone()[0])
    pymupdf_figs_labeled = 0

    for r in rows:
        pk = str(r["paper_key"])
        att_key = str(r["attachment_key"] or "")
        ft_path_s = str(r["fulltext_path"] or "")
        parser_name = str(r["fulltext_parser"] or "")
        art_str = str(r["artifacts_dir"] or "")

        ft_text = ""
        if ft_path_s and Path(ft_path_s).exists():
            try:
                ft_text = Path(ft_path_s).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                ft_text = ""

        _enrich_paper_metadata_from_fulltext(conn, pk, ft_text)
        papers_enriched += 1

        if ft_text:
            toc = extract_toc_from_markdown(ft_text)
            conn.execute(
                "UPDATE papers SET toc_json = ? WHERE paper_key = ?;",
                (json.dumps(toc, ensure_ascii=False), pk),
            )

        if parser_name == "mineru":
            cl_path, img_dir = _find_mineru_content_list(att_key, art_str)
            if cl_path is not None:
                figs = parse_mineru_figures(cl_path, img_dir, fulltext_md=ft_text)
                conn.execute("DELETE FROM paper_figures WHERE paper_key = ?;", (pk,))
                for fg in figs:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO paper_figures
                            (paper_key, fig_index, kind, sub_type, figure_label, caption_source,
                             page_idx, caption, extracted_table_md, image_path, bbox_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            pk,
                            fg["fig_index"],
                            fg["kind"],
                            fg["sub_type"],
                            fg.get("figure_label", ""),
                            fg.get("caption_source", "none"),
                            fg["page_idx"],
                            fg["caption"],
                            fg["extracted_table_md"],
                            fg["image_path"],
                            fg["bbox_json"],
                        ),
                    )
                mineru_papers_refreshed += 1
        elif parser_name == "pymupdf":
            pf_rows = conn.execute(
                "SELECT id, caption FROM paper_figures WHERE paper_key = ?;", (pk,)
            ).fetchall()
            for pf in pf_rows:
                cap = str(pf["caption"] or "").strip()
                lbl = _extract_fig_label(cap)
                src = "pymupdf_page_match" if cap else "none"
                conn.execute(
                    "UPDATE paper_figures SET figure_label = ?, caption_source = ? WHERE id = ?;",
                    (lbl, src, int(pf["id"])),
                )
                pymupdf_figs_labeled += 1

        _refresh_paper_counts(conn, pk)

    conn.commit()
    captions_after = int(conn.execute("SELECT COUNT(*) FROM paper_figures WHERE TRIM(COALESCE(caption, '')) != '';").fetchone()[0])
    recovered_via_stage2 = int(
        conn.execute(
            "SELECT COUNT(*) FROM paper_figures WHERE caption_source IN ('adjacent_text_block', 'fulltext_adjacent');"
        ).fetchone()[0]
    )

    # 3. Canonical read-only deduplication & doc_type refresh
    dedup_res = reconcile_paper_duplicates_and_doc_types(conn)

    # 4. Propagate nearest preceding Markdown heading across paper_chunks & rebuild <details>-free FTS5 (PRESERVES vector_row!)
    chunk_rows = conn.execute(
        "SELECT chunk_id, paper_key, chunk_idx, section_heading, text FROM paper_chunks ORDER BY paper_key ASC, chunk_idx ASC;"
    ).fetchall()
    conn.execute("DELETE FROM paper_chunks_fts;")
    last_heading_by_paper: dict[str, str] = {}
    headings_propagated = 0
    for ch in chunk_rows:
        cid = str(ch["chunk_id"])
        pk = str(ch["paper_key"])
        ctext = str(ch["text"] or "")
        fts_text = _strip_hallucinated_chart_details(ctext)
        hm = _HEADING_RE.search(fts_text)
        if hm:
            sec_h = re.sub(r"\s+", " ", hm.group(2)).strip()[:160]
            last_heading_by_paper[pk] = sec_h
        else:
            sec_h = last_heading_by_paper.get(pk, str(ch["section_heading"] or ""))
            if sec_h and not str(ch["section_heading"] or "").strip():
                headings_propagated += 1
        if sec_h != str(ch["section_heading"] or ""):
            conn.execute(
                "UPDATE paper_chunks SET section_heading = ? WHERE chunk_id = ?;",
                (sec_h, cid),
            )
        conn.execute(
            "INSERT INTO paper_chunks_fts (chunk_id, paper_key, section_heading, text) VALUES (?, ?, ?, ?);",
            (cid, pk, sec_h, fts_text),
        )
    conn.commit()

    return {
        "ok": True,
        "action": "refresh",
        "papers_enriched": papers_enriched,
        "mineru_papers_refreshed": mineru_papers_refreshed,
        "pymupdf_figs_labeled": pymupdf_figs_labeled,
        "captions_before": captions_before,
        "captions_after": captions_after,
        "captions_recovered_stage2": recovered_via_stage2,
        "duplicates_resolved": dedup_res["duplicate_count"],
        "chunk_headings_propagated": headings_propagated,
        "vectors_preserved": int(conn.execute("SELECT COUNT(*) FROM paper_chunks WHERE vector_row IS NOT NULL;").fetchone()[0]),
        "status": get_paper_library_status(conn),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


def maintain_paper_library(
    conn: sqlite3.Connection,
    *,
    action: str = "sync",
    parser: str = "auto",
    embed: bool = True,
    limit: int | None = None,
    zotero_home: Path | None = None,
) -> dict[str, Any]:
    """Unified database maintenance entrypoint (`status` | `bootstrap_dsh` | `sync` | `refresh`)."""
    ensure_atlas_dirs()
    ensure_migrations(conn)

    if action == "status":
        return get_paper_library_status(conn)
    cfg_settings = load_settings()
    zotero_on = _is_zotero_enabled(cfg_settings)
    mineru_on = _is_mineru_enabled(cfg_settings)
    if not zotero_on and zotero_home is None:
        return {
            "ok": True,
            "enabled": False,
            "zotero_enabled": False,
            "mineru_enabled": mineru_on,
            "action": action,
            "message": "Zotero paper library module is disabled. Enable optional_modules.zotero in Settings to run sync/refresh.",
            "status": get_paper_library_status(conn),
        }
    if action == "refresh":
        return refresh_existing_enrichment(conn)
    if action == "bootstrap_dsh":
        res = bootstrap_from_dsh(conn, zotero_home=zotero_home)
        res["status"] = get_paper_library_status(conn)
        return res

    # action == "sync": incremental Zotero metadata sync + parse only new/changed PDFs + embed only new chunks
    t0 = time.perf_counter()
    eff_parser = parser if parser and parser != "auto" else str(cfg_settings.get("paper_parser") or "auto")
    eff_tier = str(cfg_settings.get("paper_mineru_tier") or "standard")
    z_papers, _ = read_zotero_snapshot(zotero_home)
    now_iso = utc_now_iso()

    existing_map = {
        str(r["paper_key"]): dict(r)
        for r in conn.execute(
            "SELECT paper_key, pdf_md5, fulltext_path, fulltext_chars, fulltext_parser FROM papers;"
        ).fetchall()
    }
    z_keys = {zp["paper_key"] for zp in z_papers}

    # Remove items deleted from Zotero (keep vectors.bin append-only; SQLite rows won't reference orphan vector_rows)
    deleted_keys = [k for k in existing_map.keys() if k not in z_keys]
    for dk in deleted_keys:
        conn.execute("DELETE FROM papers WHERE paper_key = ?;", (dk,))
        conn.execute("DELETE FROM paper_figures WHERE paper_key = ?;", (dk,))
        conn.execute("DELETE FROM paper_chunks WHERE paper_key = ?;", (dk,))
        conn.execute("DELETE FROM paper_chunks_fts WHERE paper_key = ?;", (dk,))

    # Upsert Zotero metadata & detect new/changed PDFs
    need_parse: list[dict[str, Any]] = []
    for zp in z_papers:
        pk = zp["paper_key"]
        pdf_p_str = zp["pdf_path"]
        pdf_md5 = zp["pdf_md5"]
        if not pdf_md5 and pdf_p_str and Path(pdf_p_str).exists():
            try:
                pdf_md5 = _compute_file_md5(Path(pdf_p_str))
            except OSError:
                pdf_md5 = ""

        prev = existing_map.get(pk)
        conn.execute(
            """
            INSERT INTO papers (
                paper_key, attachment_key, item_type, title, authors_json, venue, year,
                volume, issue, pages, doi, url, ieee_citation, collections_json, tags_json,
                abstract, pdf_path, pdf_md5, zotero_uri, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_key) DO UPDATE SET
                attachment_key = excluded.attachment_key,
                item_type = excluded.item_type,
                title = excluded.title,
                authors_json = excluded.authors_json,
                venue = excluded.venue,
                year = excluded.year,
                volume = excluded.volume,
                issue = excluded.issue,
                pages = excluded.pages,
                doi = excluded.doi,
                url = excluded.url,
                ieee_citation = excluded.ieee_citation,
                collections_json = excluded.collections_json,
                tags_json = excluded.tags_json,
                abstract = CASE WHEN excluded.abstract != '' THEN excluded.abstract ELSE papers.abstract END,
                pdf_path = excluded.pdf_path,
                pdf_md5 = CASE WHEN excluded.pdf_md5 != '' THEN excluded.pdf_md5 ELSE papers.pdf_md5 END,
                zotero_uri = excluded.zotero_uri,
                updated_at = excluded.updated_at;
            """,
            (
                pk,
                zp["attachment_key"],
                zp["item_type"],
                zp["title"],
                json.dumps(zp["authors"], ensure_ascii=False),
                zp["venue"],
                zp["year"],
                zp["volume"],
                zp["issue"],
                zp["pages"],
                zp["doi"],
                zp["url"],
                zp["ieee_citation"],
                json.dumps(zp["collections"], ensure_ascii=False),
                json.dumps(zp["tags"], ensure_ascii=False),
                zp["abstract"],
                pdf_p_str,
                pdf_md5,
                zp["zotero_uri"],
                now_iso,
            ),
        )

        has_ft = bool(prev and prev["fulltext_path"] and Path(prev["fulltext_path"]).exists() and int(prev["fulltext_chars"] or 0) > 0)
        md5_changed = bool(prev and pdf_md5 and prev["pdf_md5"] and prev["pdf_md5"] != pdf_md5)
        if pdf_p_str and Path(pdf_p_str).exists() and (not has_ft or md5_changed):
            need_parse.append({"paper_key": pk, "pdf_path": Path(pdf_p_str), "abstract": zp["abstract"]})
    conn.commit()

    # Reconcile canonical duplicates BEFORE parsing so scanned duplicate PDFs whose canonical copy is already parsed are skipped!
    reconcile_paper_duplicates_and_doc_types(conn)
    parsed_keys = {
        str(r["paper_key"])
        for r in conn.execute("SELECT paper_key FROM papers WHERE fulltext_chars > 0;").fetchall()
    }
    dup_map = {
        str(r["paper_key"]): str(r["duplicate_of"] or "")
        for r in conn.execute("SELECT paper_key, duplicate_of FROM papers WHERE COALESCE(duplicate_of, '') != '';").fetchall()
    }
    need_parse = [
        it for it in need_parse
        if not (dup_map.get(it["paper_key"]) and dup_map[it["paper_key"]] in parsed_keys)
    ]

    if limit and limit > 0:
        need_parse = need_parse[: int(limit)]

    parsed_ok = 0
    parse_errors: list[dict[str, str]] = []
    new_chunks_cnt = 0

    for item in need_parse:
        pk = item["paper_key"]
        pdf_p: Path = item["pdf_path"]
        try:
            text = ""
            figs: list[dict[str, Any]] = []
            used_parser = "pymupdf"
            if mineru_on and (eff_parser == "mineru" or (eff_parser == "auto" and MINERU45_KIT_EXE.exists())):
                m_res = _parse_pdf_via_mineru_desktop(pdf_p, pk, tier=eff_tier)
                if m_res is not None and m_res[0].strip():
                    text, figs = m_res
                    used_parser = "mineru"
            if not text.strip():
                text, figs = _parse_pdf_via_pymupdf(pdf_p, pk)
                used_parser = "pymupdf"
            if not text.strip():
                raise RuntimeError("Empty text extracted from PDF")
            dest_md = PAPERS_FULLTEXT_DIR / f"{pk}.md"
            dest_md.write_text(text, encoding="utf-8")
            toc = extract_toc_from_markdown(text)
            cur_abs = str(item["abstract"] or "")
            new_abs = cur_abs if len(cur_abs) >= 40 else (extract_abstract_from_fulltext(text) or cur_abs)

            conn.execute("DELETE FROM paper_figures WHERE paper_key = ?;", (pk,))
            for fg in figs:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO paper_figures
                        (paper_key, fig_index, kind, sub_type, figure_label, caption_source,
                         page_idx, caption, extracted_table_md, image_path, bbox_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        pk,
                        fg["fig_index"],
                        fg["kind"],
                        fg["sub_type"],
                        fg.get("figure_label", _extract_fig_label(fg.get("caption", ""))),
                        fg.get("caption_source", "pymupdf_page_match" if used_parser == "pymupdf" else "mineru_caption"),
                        fg["page_idx"],
                        fg["caption"],
                        fg["extracted_table_md"],
                        fg["image_path"],
                        fg["bbox_json"],
                    ),
                )

            conn.execute("DELETE FROM paper_chunks WHERE paper_key = ?;", (pk,))
            conn.execute("DELETE FROM paper_chunks_fts WHERE paper_key = ?;", (pk,))
            chunks = chunk_markdown_text(pk, text)
            for ch in chunks:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO paper_chunks (chunk_id, paper_key, chunk_idx, section_heading, text, vector_row)
                    VALUES (?, ?, ?, ?, ?, NULL);
                    """,
                    (ch["chunk_id"], pk, ch["chunk_idx"], ch["section_heading"], ch["text"]),
                )
                conn.execute(
                    "INSERT INTO paper_chunks_fts (chunk_id, paper_key, section_heading, text) VALUES (?, ?, ?, ?);",
                    (ch["chunk_id"], pk, ch["section_heading"], ch["text"]),
                )
                new_chunks_cnt += 1

            conn.execute(
                """
                UPDATE papers
                SET fulltext_path = ?, fulltext_chars = ?, fulltext_parser = ?,
                    toc_json = ?, artifacts_dir = ?, abstract = ?, updated_at = ?
                WHERE paper_key = ?;
                """,
                (
                    str(dest_md),
                    len(text),
                    used_parser,
                    json.dumps(toc, ensure_ascii=False),
                    str(PAPERS_FIGURES_DIR / pk) if figs else "",
                    new_abs,
                    utc_now_iso(),
                    pk,
                ),
            )
            _enrich_paper_metadata_from_fulltext(conn, pk, text)
            _refresh_paper_counts(conn, pk)
            conn.commit()
            parsed_ok += 1
        except Exception as exc:
            parse_errors.append({"paper_key": pk, "error": str(exc)[:200]})

    # Refresh read-only canonical dedup, HTML-clean IEEE citations & doc_type across all papers
    for fr in conn.execute("SELECT paper_key, fulltext_path FROM papers WHERE fulltext_path != '';").fetchall():
        fp = Path(str(fr["fulltext_path"] or ""))
        if fp.exists():
            try:
                _enrich_paper_metadata_from_fulltext(conn, str(fr["paper_key"]), fp.read_text(encoding="utf-8", errors="ignore")[:4000])
            except OSError:
                pass
    dedup_res = reconcile_paper_duplicates_and_doc_types(conn)

    embed_res: dict[str, Any] = {"ok": True, "embedded": 0, "skipped_reason": "disabled"}
    if embed:
        embed_res = embed_pending_chunks(conn)

    return {
        "ok": len(parse_errors) == 0,
        "action": "sync",
        "zotero_items": len(z_papers),
        "removed_deleted": len(deleted_keys),
        "parsed_new_or_changed": parsed_ok,
        "new_chunks_created": new_chunks_cnt,
        "parse_errors": parse_errors,
        "duplicates_resolved": dedup_res["duplicate_count"],
        "embedding": embed_res,
        "status": get_paper_library_status(conn),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }
