"""Reusable Usage Guides & Session Archive Documents (`archive_guides`).

Bridges two zero-friction authoring paths into one canonical dashboard & tool-recall layer:
  1. Direct save/register via `atlas_save_guide` MCP/CLI/HTTP API (writes to
     `%LOCALAPPDATA%\\ResearchAtlas\\guides\\<slug>.md` or registers an existing path read-only).
  2. Automatic frontmatter detection (`atlas_guide: true`) on any Markdown file saved inside
     indexed user workspaces or `%LOCALAPPDATA%\\ResearchAtlas\\guides\\` via live AtlasWatcher / reconcile.

All archived guides are indexed into `search_docs` with `entity_kind='guide'`, `domain='research'`,
`is_canonical=1`, `verify_weight=1.0`, ensuring workflow / compute / SOP guides summarized from
earlier sessions are immediately discoverable in future Antigravity & Codex runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_CORPUS_ROOT,
    GUIDES_DIR,
    ensure_atlas_dirs,
    is_path_under_roots,
    is_privacy_excluded,
    strip_win_extended_prefix,
)
from .extractors import tokenize_bilingual
from .schema import ensure_migrations, upsert_search_doc, utc_now_iso

GUIDE_CATEGORY_LABELS: dict[str, str] = {
    "remote_compute": "远程计算",
    "workflow": "操作流程",
    "instrument_sop": "仪器规程",
    "troubleshooting": "排错记录",
    "research_summary": "研究总结",
}

_FRONTMATTER_RE = re.compile(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_SLUG_BAD_RE = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+")


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _slugify(title: str) -> str:
    s = _SLUG_BAD_RE.sub("-", str(title or "").strip()).strip("-_")
    if not s:
        s = f"guide-{int(time.time())}"
    return s[:72].lower()


def _normalize_category(raw: str | None) -> str:
    c = str(raw or "").strip().lower()
    if c in GUIDE_CATEGORY_LABELS:
        return c
    if any(k in c for k in ("remote", "hpc", "slurm", "ssh", "cluster", "compute", "远程", "集群", "算力")):
        return "remote_compute"
    if any(k in c for k in ("sop", "instrument", "lab", "sem", "tem", "仪器", "设备", "电镜")):
        return "instrument_sop"
    if any(k in c for k in ("trouble", "fix", "debug", "bug", "排错", "故障")):
        return "troubleshooting"
    if any(k in c for k in ("research", "paper", "thesis", "summary", "研究", "课题", "总结")):
        return "research_summary"
    return "workflow"


def _normalize_session_ref(raw: str | None) -> tuple[str | None, str | None]:
    s = str(raw or "").strip()
    if not s:
        return None, None
    if s.startswith("conversation://"):
        nid = s[len("conversation://") :].strip()
        return f"antigravity:{nid}", f"conversation://{nid}"
    if s.startswith("codex://threads/"):
        nid = s[len("codex://threads/") :].strip()
        return f"codex:{nid}", f"codex://threads/{nid}"
    if s.startswith("antigravity:"):
        nid = s.split(":", 1)[1].strip()
        return s, f"conversation://{nid}"
    if s.startswith("codex:"):
        nid = s.split(":", 1)[1].strip()
        return s, f"codex://threads/{nid}"
    # Bare UUID / native id -> assume Antigravity conversation unless codex prefix
    return f"antigravity:{s}", f"conversation://{s}"


def _clean_yaml_scalar(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1].strip()
    return s


def parse_guide_frontmatter(md_text: str) -> tuple[dict[str, Any], str]:
    """Zero-dependency YAML frontmatter parser for `atlas_guide: true` Markdown docs."""
    m = _FRONTMATTER_RE.match(md_text or "")
    if not m:
        return {}, md_text or ""
    raw_yaml = m.group(1)
    body = (md_text or "")[m.end() :]
    meta: dict[str, Any] = {}
    cur_list_key: str | None = None

    for raw_line in raw_yaml.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and cur_list_key:
            meta.setdefault(cur_list_key, []).append(_clean_yaml_scalar(stripped[2:]))
            continue
        cur_list_key = None
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip()
        if not val:
            meta[key] = []
            cur_list_key = key
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            if not inner:
                meta[key] = []
            else:
                meta[key] = [_clean_yaml_scalar(x) for x in inner.split(",") if _clean_yaml_scalar(x)]
            continue
        low = val.lower()
        if low in ("true", "yes", "on"):
            meta[key] = True
        elif low in ("false", "no", "off"):
            meta[key] = False
        elif re.fullmatch(r"\d+", val):
            meta[key] = int(val)
        else:
            meta[key] = _clean_yaml_scalar(val)
    return meta, body


def _render_guide_frontmatter(
    *,
    title: str,
    category: str,
    summary: str,
    triggers: list[str],
    source_session_uri: str | None,
    project_id: str | None,
    pinned: bool,
) -> str:
    lines = [
        "---",
        "atlas_guide: true",
        f'title: "{title.replace(chr(34), chr(39))}"',
        f"category: {category}",
    ]
    if summary:
        lines.append(f'summary: "{summary.replace(chr(34), chr(39))[:240]}"')
    if triggers:
        t_items = ", ".join(f'"{t.replace(chr(34), chr(39))}"' for t in triggers[:16])
        lines.append(f"triggers: [{t_items}]")
    if source_session_uri:
        lines.append(f'source_session: "{source_session_uri}"')
    if project_id:
        lines.append(f'project_id: "{project_id}"')
    if pinned:
        lines.append("pinned: true")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def _infer_title_and_summary(body_md: str, fallback_name: str) -> tuple[str, str]:
    hm = _H1_RE.search(body_md or "")
    title = hm.group(1).strip() if hm else Path(fallback_name).stem.replace("_", " ").replace("-", " ").strip()
    summary = ""
    for para in re.split(r"\n\s*\n", body_md or ""):
        p = re.sub(r"\s+", " ", para).strip()
        if not p or p.startswith("#") or p.startswith("```") or p.startswith("|") or p.startswith("---"):
            continue
        p = re.sub(r"^[>\-\*\d\.\s]+", "", p).strip()
        if len(p) >= 12:
            summary = p[:220]
            break
    return title or "未命名归档指南", summary


def _guide_id_for_path(abs_path: Path) -> str:
    norm = str(abs_path.resolve(strict=False)).replace("\\", "/").lower()
    return "guide-" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _serialize_guide_row(row: sqlite3.Row | dict[str, Any], *, include_content: bool = False) -> dict[str, Any]:
    d = dict(row)
    fp = str(d.get("file_path") or "")
    p = Path(fp) if fp else None
    cat = str(d.get("category") or "workflow")
    try:
        triggers = json.loads(d.get("triggers_json") or "[]")
    except Exception:
        triggers = []
    content = str(d.get("content_md") or "")
    out: dict[str, Any] = {
        "id": str(d["id"]),
        "ref": f"guide:{d['id']}",
        "slug": str(d.get("slug") or ""),
        "title": str(d.get("title") or ""),
        "category": cat,
        "category_label_zh": GUIDE_CATEGORY_LABELS.get(cat, "操作流程"),
        "summary": str(d.get("summary") or ""),
        "triggers": triggers if isinstance(triggers, list) else [],
        "file_path": fp,
        "file_uri": p.as_uri() if p and fp else "",
        "file_exists": bool(p and p.exists()),
        "origin": str(d.get("origin") or "atlas_store"),
        "project_id": d.get("project_id") or None,
        "source_session_id": d.get("source_session_id") or None,
        "source_session_uri": d.get("source_session_uri") or None,
        "source_step": d.get("source_step"),
        "is_pinned": bool(d.get("is_pinned")),
        "chars": len(content),
        "content_preview": content[:420],
        "created_at": str(d.get("created_at") or ""),
        "updated_at": str(d.get("updated_at") or ""),
    }
    if include_content:
        out["content_md"] = content
    return out


def _sync_guide_search_and_edges(
    conn: sqlite3.Connection,
    *,
    guide_id: str,
    title: str,
    category: str,
    summary: str,
    triggers: list[str],
    abs_path: Path,
    project_id: str | None,
    source_session_id: str | None,
    body_md: str,
    now_iso: str,
) -> None:
    cat_zh = GUIDE_CATEGORY_LABELS.get(category, "操作流程")
    trig_str = " ".join(triggers)
    abstract_line = summary or f"归档指南（{cat_zh}）：{title}"
    search_blob = f"{title} {cat_zh} 归档指南 用法归档 {trig_str} {abstract_line} {body_md[:6000]}"
    jieba_toks = tokenize_bilingual(search_blob)[:8000]

    rel_p = abs_path.name
    try:
        rel_p = abs_path.resolve(strict=False).relative_to(DEFAULT_CORPUS_ROOT.resolve(strict=False)).as_posix()
    except Exception:
        rel_p = f"guides/{abs_path.name}"

    upsert_search_doc(
        conn,
        entity_kind="guide",
        entity_id=guide_id,
        workspace_id="atlas-guides",
        project_id=project_id or "",
        domain="research",  # Always discoverable in default research searches (even when summarized from infra sessions!)
        modality="doc",
        title=title,
        subtitle=f"归档指南 · {cat_zh}" + (f" · {', '.join(triggers[:5])}" if triggers else ""),
        abstract=abstract_line,
        body=f"{trig_str}\n\n{body_md[:18000]}",
        jieba_tokens=jieba_toks,
        rel_path=rel_p,
        abs_path=str(abs_path),
        verify_weight=1.0,
        is_canonical=1,
        is_excluded=0,
    )

    # Link guide -> source session and guide -> project cleanly in knowledge_edges
    if source_session_id:
        conn.execute(
            """
            INSERT OR REPLACE INTO knowledge_edges (
                source_kind, source_id, target_kind, target_id, edge_type, weight,
                label, evidence_anchor, origin, created_at, updated_at
            ) VALUES ('guide', ?, 'conversation', ?, 'summarizes_session', 1.0, ?, '', 'guide_archive', ?, ?);
            """,
            (guide_id, source_session_id, f"归档自会话: {title[:60]}", now_iso, now_iso),
        )
    if project_id:
        conn.execute(
            """
            INSERT OR REPLACE INTO knowledge_edges (
                source_kind, source_id, target_kind, target_id, edge_type, weight,
                label, evidence_anchor, origin, created_at, updated_at
            ) VALUES ('guide', ?, 'project', ?, 'documents_project', 1.0, ?, '', 'guide_archive', ?, ?);
            """,
            (guide_id, project_id, f"操作与用法归档: {title[:60]}", now_iso, now_iso),
        )


def upsert_archive_guide(
    conn: sqlite3.Connection,
    *,
    title: str | None = None,
    summary: str | None = None,
    category: str | None = None,
    triggers: list[str] | str | None = None,
    file_path: str | None = None,
    content_md: str | None = None,
    source_session: str | None = None,
    source_step: int | None = None,
    project_id: str | None = None,
    pinned: bool = False,
) -> dict[str, Any]:
    """Create or register a reusable archive/usage guide and immediately index it into Dual-FTS5.

    Safety invariant: NEVER writes or modifies files inside read-only user workspaces.
    """
    ensure_atlas_dirs()
    ensure_migrations(conn)
    now_iso = utc_now_iso()

    # Normalize trigger list
    trig_list: list[str] = []
    if isinstance(triggers, str):
        trig_list = [t.strip() for t in re.split(r"[,，;；\n]+", triggers) if t.strip()]
    elif isinstance(triggers, list):
        trig_list = [str(t).strip() for t in triggers if str(t).strip()]

    target_path: Path | None = None
    origin = "atlas_store"
    raw_file_text = ""

    if file_path and str(file_path).strip():
        clean_fp = strip_win_extended_prefix(str(file_path).strip())
        target_path = Path(clean_fp).resolve(strict=False)
        if is_privacy_excluded(str(target_path))[0]:
            raise ValueError("Refused to index privacy-excluded file as an archive guide.")
        in_corpus = is_path_under_roots(target_path, [DEFAULT_CORPUS_ROOT])
        in_guides = is_path_under_roots(target_path, [GUIDES_DIR])
        if in_corpus:
            origin = "corpus_frontmatter"
            if not target_path.exists():
                raise FileNotFoundError(f"Corpus guide file does not exist: {target_path}")
            raw_file_text = target_path.read_text(encoding="utf-8", errors="replace")
        elif in_guides:
            origin = "atlas_store"
            if content_md is not None:
                raw_file_text = content_md
            elif target_path.exists():
                raw_file_text = target_path.read_text(encoding="utf-8", errors="replace")
            else:
                raise FileNotFoundError(f"Guide file does not exist: {target_path}")
        else:
            origin = "external_registered"
            if target_path.exists():
                raw_file_text = target_path.read_text(encoding="utf-8", errors="replace")
            elif content_md is not None:
                raw_file_text = content_md
            else:
                raise FileNotFoundError(f"Target guide file does not exist: {target_path}")
    else:
        if not content_md or not str(content_md).strip():
            if not title:
                raise ValueError("Provide either an existing file_path or content_md + title.")
            raw_file_text = f"# {title}\n\n{summary or ''}\n"
        else:
            raw_file_text = str(content_md)
        origin = "atlas_store"

    fm, body_only = parse_guide_frontmatter(raw_file_text)
    inferred_title, inferred_summary = _infer_title_and_summary(body_only, str(target_path or title or "guide"))

    final_title = (str(title).strip() if title else "") or str(fm.get("title") or "").strip() or inferred_title
    final_summary = (str(summary).strip() if summary else "") or str(fm.get("summary") or "").strip() or inferred_summary
    final_cat = _normalize_category(category or fm.get("category"))
    fm_trigs = fm.get("triggers") if isinstance(fm.get("triggers"), list) else []
    merged_trigs = list(dict.fromkeys([*trig_list, *[str(x).strip() for x in fm_trigs if str(x).strip()]]))[:20]

    sess_raw = source_session or fm.get("source_session") or fm.get("session")
    sess_id, sess_uri = _normalize_session_ref(str(sess_raw) if sess_raw else None)
    final_proj = (str(project_id).strip() if project_id else "") or str(fm.get("project_id") or "").strip() or None
    final_pinned = bool(pinned or fm.get("pinned"))
    final_step = source_step if source_step is not None else (int(fm["source_step"]) if isinstance(fm.get("source_step"), int) else None)

    slug = _slugify(final_title)
    if target_path is None:
        target_path = (GUIDES_DIR / f"{slug}.md").resolve(strict=False)

    # Write clean frontmatter + body ONLY when storing inside %LOCALAPPDATA%\ResearchAtlas\guides\
    if origin == "atlas_store" and (content_md is not None or not target_path.exists()):
        full_md = _render_guide_frontmatter(
            title=final_title,
            category=final_cat,
            summary=final_summary,
            triggers=merged_trigs,
            source_session_uri=sess_uri,
            project_id=final_proj,
            pinned=final_pinned,
        ) + body_only.lstrip("\r\n")
        _atomic_write_text(target_path, full_md)
        body_for_index = body_only.strip()
    else:
        body_for_index = body_only.strip()

    guide_id = _guide_id_for_path(target_path)
    content_hash = hashlib.sha1(f"{final_title}|{final_summary}|{','.join(merged_trigs)}|{body_for_index}".encode("utf-8", errors="ignore")).hexdigest()[:16]

    existing = conn.execute("SELECT created_at FROM archive_guides WHERE id = ?;", (guide_id,)).fetchone()
    created_at = str(existing["created_at"]) if existing else now_iso

    conn.execute(
        """
        INSERT INTO archive_guides (
            id, slug, title, category, summary, triggers_json, file_path, origin,
            project_id, source_session_id, source_session_uri, source_step,
            content_md, content_hash, is_pinned, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            slug = excluded.slug,
            title = excluded.title,
            category = excluded.category,
            summary = excluded.summary,
            triggers_json = excluded.triggers_json,
            file_path = excluded.file_path,
            origin = excluded.origin,
            project_id = excluded.project_id,
            source_session_id = excluded.source_session_id,
            source_session_uri = excluded.source_session_uri,
            source_step = excluded.source_step,
            content_md = excluded.content_md,
            content_hash = excluded.content_hash,
            is_pinned = excluded.is_pinned,
            updated_at = excluded.updated_at;
        """,
        (
            guide_id,
            slug,
            final_title,
            final_cat,
            final_summary,
            json.dumps(merged_trigs, ensure_ascii=False),
            str(target_path),
            origin,
            final_proj,
            sess_id,
            sess_uri,
            final_step,
            body_for_index[:60000],
            content_hash,
            1 if final_pinned else 0,
            created_at,
            now_iso,
        ),
    )
    _sync_guide_search_and_edges(
        conn,
        guide_id=guide_id,
        title=final_title,
        category=final_cat,
        summary=final_summary,
        triggers=merged_trigs,
        abs_path=target_path,
        project_id=final_proj,
        source_session_id=sess_id,
        body_md=body_for_index,
        now_iso=now_iso,
    )
    conn.commit()
    row = conn.execute("SELECT * FROM archive_guides WHERE id = ?;", (guide_id,)).fetchone()
    return _serialize_guide_row(row, include_content=True)


def scan_and_sync_guides(conn: sqlite3.Connection) -> dict[str, Any]:
    """Auto-discover & refresh guides from `%LOCALAPPDATA%\\ResearchAtlas\\guides\\*.md`
    and any indexed workspace Markdown file containing `atlas_guide: true` frontmatter."""
    ensure_atlas_dirs()
    ensure_migrations(conn)

    synced = 0
    removed = 0
    seen_paths: set[str] = set()

    # 1. Every .md inside %LOCALAPPDATA%\ResearchAtlas\guides\ is an archive guide automatically
    if GUIDES_DIR.exists():
        for md_p in sorted(GUIDES_DIR.glob("*.md")):
            if md_p.name.startswith("."):
                continue
            try:
                upsert_archive_guide(conn, file_path=str(md_p))
                seen_paths.add(str(md_p.resolve(strict=False)).lower())
                synced += 1
            except Exception:
                continue

    # 2. Auto-detect `atlas_guide: true` frontmatter inside indexed workspace .md files via SQLite index (zero bulk disk opens!)
    try:
        md_rows = conn.execute(
            """
            SELECT f.abs_path, f.project_id
            FROM search_docs sd
            JOIN files f ON f.id = sd.entity_id
            WHERE sd.entity_kind = 'file'
              AND f.is_excluded = 0
              AND LOWER(f.ext) = '.md'
              AND (sd.body LIKE '%atlas_guide:%' OR sd.abstract LIKE '%atlas_guide:%');
            """
        ).fetchall()
    except Exception:
        md_rows = []
    for r in md_rows:
        ap_str = str(r["abs_path"] or "")
        if not ap_str:
            continue
        p = Path(ap_str)
        if not p.exists() or not p.is_file():
            continue
        try:
            with open(p, "rb") as fh:
                head = fh.read(1200).decode("utf-8", errors="ignore")
        except OSError:
            continue
        if "atlas_guide:" not in head.lower():
            continue
        fm, _ = parse_guide_frontmatter(head + "\n---\n")
        if fm.get("atlas_guide") is True:
            try:
                upsert_archive_guide(conn, file_path=str(p), project_id=r["project_id"])
                seen_paths.add(str(p.resolve(strict=False)).lower())
                synced += 1
            except Exception:
                continue

    # 3. Refresh or prune missing previously-registered guides
    for gr in conn.execute("SELECT id, file_path, origin FROM archive_guides;").fetchall():
        fp = Path(str(gr["file_path"] or ""))
        norm = str(fp.resolve(strict=False)).lower()
        if not fp.exists():
            delete_archive_guide(conn, str(gr["id"]))
            removed += 1
        elif gr["origin"] == "external_registered" and norm not in seen_paths:
            try:
                upsert_archive_guide(conn, file_path=str(fp))
                synced += 1
            except Exception:
                pass

    return {"ok": True, "synced": synced, "removed": removed}


def list_archive_guides(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    category: str | None = None,
    project_id: str | None = None,
    session_id: str | None = None,
    include_content: bool = False,
    limit: int = 30,
) -> list[dict[str, Any]]:
    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_guides';"
    ).fetchone()
    if not has_tbl:
        try:
            ensure_migrations(conn)
        except sqlite3.OperationalError:
            return []
    conds: list[str] = []
    params: list[Any] = []
    if category and category != "all":
        conds.append("category = ?")
        params.append(_normalize_category(category))
    if project_id:
        conds.append("project_id = ?")
        params.append(project_id)
    if session_id:
        sid, suri = _normalize_session_ref(session_id)
        conds.append("(source_session_id = ? OR source_session_uri = ? OR source_session_id LIKE ?)")
        params.extend([sid or session_id, suri or session_id, f"%{session_id}%"])

    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    rows = conn.execute(
        f"SELECT * FROM archive_guides {where} ORDER BY is_pinned DESC, updated_at DESC LIMIT ?;",
        (*params, max(1, min(int(limit) * 3, 120))),
    ).fetchall()

    items = [_serialize_guide_row(r, include_content=include_content) for r in rows]
    q = (query or "").strip().lower()
    if not q:
        return items[:limit]

    tokens = [t for t in re.split(r"[\s\-–—/,，;；]+", q) if t]
    scored: list[tuple[float, dict[str, Any]]] = []
    for it, r in zip(items, rows):
        title_l = it["title"].lower()
        trig_l = " ".join(it["triggers"]).lower()
        sum_l = it["summary"].lower()
        body_l = str(r["content_md"] or "").lower()
        score = 0.0
        for tok in tokens:
            if tok in title_l:
                score += 4.0
            if tok in trig_l:
                score += 5.0
            if tok in sum_l:
                score += 2.0
            if tok in body_l:
                score += 1.0
        if score > 0:
            if it["is_pinned"]:
                score += 0.5
            scored.append((score, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored[:limit]]


def delete_archive_guide(conn: sqlite3.Connection, guide_id: str) -> bool:
    ensure_migrations(conn)
    row = conn.execute("SELECT id FROM archive_guides WHERE id = ?;", (guide_id,)).fetchone()
    if not row:
        return False
    conn.execute("DELETE FROM archive_guides WHERE id = ?;", (guide_id,))
    # Trigger `search_docs_ad` cleanly removes rows from external-content FTS5 tables (`docs_fts_uni`, `docs_fts_tri`)
    conn.execute("DELETE FROM search_docs WHERE entity_kind = 'guide' AND entity_id = ?;", (guide_id,))
    conn.execute("DELETE FROM knowledge_edges WHERE source_kind = 'guide' AND source_id = ?;", (guide_id,))
    conn.commit()
    return True
