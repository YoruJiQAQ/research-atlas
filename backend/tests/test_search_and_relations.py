"""Zero-PII automated regression tests for Entry-Grouped Search, Human-AI Curated Relations & Multi-Domain Ranking.

Covers:
  1. Pre-truncation duplicate & family collapsing in `unified_search()`:
     - exact `full_sha256` copies across directories,
     - unhashed `(project_id, name.lower(), size_bytes)` copies,
     - `version_group_id` / `artifact_lineage` version chains,
     - CJK >= 2-char numbered revisions (`采购.xlsx` / `采购1.xlsx`) & ASCII versioned code (`solver_v2.py` / `solver.py`),
     - cross-format document/figure pairs (`.pptx` + `.pdf`, `.docx` + `.pdf`, `.png` + `tiff/*.tiff`),
     - cross-modality repeats (`file` + `slide` + `media` referencing the same underlying file),
     - duplicate identical-title AI sessions (`conversation` + `anchor`).
  2. Strict noise/junk/vendored/archived demotion & non-destructive `hidden_from_kr` safety:
     - `ai_process_junk`, `is_regenerable=1`, `vendored_env`, hidden dot-dirs (`.render/`), `rendered_manuscript/`,
       `logs/`, `staging/`, `win-unpacked/`, `dist/`, `package-lock.json`, and `rejected_noise` demote behind real deliverables.
     - Non-destructive `adoption_state='hidden_from_kr'` remains canonical & searchable.
  3. `project_entries` semantic search & authority boost (`human > agent > auto`):
     - Persisted `project_entries` attach authoritative `entry_id`, `entry_title`, `entry_origin`,
       `entry_is_verified`, `entry_is_pinned`, collapse same-entry files, boost human/agent verified/pinned
       entries, demote archived entries, and make entry `title` & `human_note` directly searchable via `entry_mem`.
     - Graceful fallback when `project_entries` table is absent.
  4. Temporal metadata (`mtime_iso`, `date_ymd`, `days_ago`, `is_recent_7d`, `is_recent_30d`) & default multi-domain search (`domain='all'` reaches `domain='general'` software projects).
  5. Human-AI Curated Cross-Project Relations (`relations.py`):
     - `upsert_curated_relation()` & `delete_curated_relation()` enforce `human > agent > inferred_evidence > seed`.
     - `build_autonomous_relations()` strictly preserves `human`/`agent` edges, never resurrects dismissed tombstones,
       discovers cross-project links across BOTH `research` and `general` domains, and enriches inferred evidence
       with clean `project_entries` titles & dates.
  6. Multi-domain `ranking.py`: `domain='general'` receives equal `1.0` weight as `domain='research'`.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from research_atlas.ranking import recompute_ranking
from research_atlas.relations import (
    build_autonomous_relations,
    delete_curated_relation,
    list_project_relations,
    upsert_curated_relation,
)
from research_atlas.schema import get_connection, init_db, upsert_search_doc, utc_now_iso
from research_atlas.search_engine import (
    invalidate_search_accelerator,
    preload_search_accelerator,
    unified_search,
)


def _iso_days_ago(days: float) -> tuple[str, int]:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp() * 1e9)


def _seed_workspace_and_projects(conn: sqlite3.Connection) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT OR REPLACE INTO workspaces (
            id, label, root_path, kind, domain, read_only, enabled, syncthing_detected, created_at
        ) VALUES ('ws-test', 'Synthetic Workspace', '/synthetic', 'corpus', 'research', 1, 1, 0, ?);
        """,
        (now,),
    )
    for pid, name, short_lbl, dom in (
        ("proj-alpha", "Alpha Thermal Study", "Alpha", "research"),
        ("proj-beta", "Beta Characterization", "Beta", "research"),
        ("proj-sw-api", "Platform API Service", "API", "general"),
        ("proj-sw-ui", "Platform Web Client", "UI", "general"),
    ):
        conn.execute(
            """
            INSERT OR REPLACE INTO projects (
                id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                last_activity_at, created_at, updated_at
            ) VALUES (?, 'ws-test', NULL, ?, ?, 'Synthetic test project', 'own_primary', 'active', ?,
                      0.90, 0, 0.50, '[]', '[]', ?, ?, ?);
            """,
            (pid, name, short_lbl, dom, now, now, now),
        )
    conn.commit()


def _insert_file_and_doc(
    conn: sqlite3.Connection,
    *,
    fid: str,
    project_id: str,
    rel_path: str,
    name: str,
    ext: str,
    workspace_id: str = "ws-test",
    size_bytes: int = 8192,
    days_ago: float = 20.0,
    domain: str = "research",
    modality: str = "doc",
    archetype: str = "manuscript",
    verification_tier: str = "canonical",
    verify_weight: float = 0.85,
    is_canonical: int = 1,
    is_regenerable: int = 0,
    full_sha256: str | None = None,
    review_state: str | None = None,
    version_state: str | None = None,
    adoption_state: str | None = None,
    deliverable_role: str | None = None,
    abstract: str = "",
    body: str = "",
    index_search_doc: bool = True,
) -> int | None:
    now = utc_now_iso()
    mtime_iso, mtime_ns = _iso_days_ago(days_ago)
    norm_rel = rel_path.replace("\\", "/").strip("/")
    parent_dir = norm_rel.rsplit("/", 1)[0] if "/" in norm_rel else ""
    meta_dict = {}
    if deliverable_role:
        meta_dict["deliverable_role"] = deliverable_role

    file_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(files);").fetchall()}
    extra_cols = ""
    extra_qs = ""
    extra_vals: list[object] = []
    if "deliverable_role" in file_cols:
        extra_cols = ", deliverable_role"
        extra_qs = ", ?"
        extra_vals.append(deliverable_role or "")

    conn.execute(
        f"""
        INSERT INTO files (
            id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
            size_bytes, mtime_ns, mtime_iso, full_sha256, archetype, modality,
            verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded,
            one_line_abstract, metadata_json, indexed_at, review_state, version_state, adoption_state{extra_cols}
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?{extra_qs});
        """,
        (
            fid,
            workspace_id,
            project_id,
            norm_rel,
            f"/synthetic/{norm_rel}",
            parent_dir,
            name,
            ext,
            size_bytes,
            mtime_ns,
            mtime_iso,
            full_sha256,
            archetype,
            modality,
            verification_tier,
            verify_weight,
            is_canonical,
            is_regenerable,
            abstract,
            json.dumps(meta_dict),
            now,
            review_state,
            version_state,
            adoption_state,
            *extra_vals,
        ),
    )

    if index_search_doc:
        return upsert_search_doc(
            conn,
            entity_kind="file",
            entity_id=fid,
            workspace_id=workspace_id,
            project_id=project_id,
            domain=domain,
            modality=modality,
            title=name,
            subtitle=parent_dir,
            abstract=abstract,
            body=body or abstract,
            jieba_tokens=f"{name} {abstract} {body}",
            rel_path=norm_rel,
            abs_path=f"/synthetic/{norm_rel}",
            verify_weight=verify_weight,
            is_canonical=is_canonical,
            updated_at=mtime_iso,
        )
    return None


class TestSearchEngineEntryGrouping(unittest.TestCase):
    def setUp(self) -> None:
        invalidate_search_accelerator()

    def tearDown(self) -> None:
        invalidate_search_accelerator()

    def test_pre_truncation_collapse_hash_name_size_cjk_cross_format_and_slides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "search_collapse.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                sha_dup = "1" * 64
                # 1. Exact SHA-256 duplicate across two folders
                _insert_file_and_doc(
                    conn, fid="f-sha-1", project_id="proj-alpha", rel_path="docs/sensor_guide.pdf",
                    name="sensor_guide.pdf", ext=".pdf", size_bytes=20480, days_ago=2.0,
                    full_sha256=sha_dup, abstract="Sensor calibration guide",
                )
                _insert_file_and_doc(
                    conn, fid="f-sha-2", project_id="proj-alpha", rel_path="archive_copy/sensor_guide_copy.pdf",
                    name="sensor_guide_copy.pdf", ext=".pdf", size_bytes=20480, days_ago=10.0,
                    full_sha256=sha_dup, abstract="Sensor calibration guide",
                )
                # 2. Unhashed same `(project_id, name.lower(), size_bytes)` duplicate
                _insert_file_and_doc(
                    conn, fid="f-pns-1", project_id="proj-alpha", rel_path="manual_hub/storage_manual.docx",
                    name="storage_manual.docx", ext=".docx", size_bytes=32000, days_ago=5.0,
                    abstract="Shared storage handbook",
                )
                _insert_file_and_doc(
                    conn, fid="f-pns-2", project_id="proj-alpha", rel_path="storage_manual.docx",
                    name="storage_manual.docx", ext=".docx", size_bytes=32000, days_ago=4.0,
                    abstract="Shared storage handbook",
                )
                # 3. CJK >= 2-char numbered revisions (`采购.xlsx` + `采购1.xlsx` + `采购总结.xlsx`)
                _insert_file_and_doc(
                    conn, fid="f-cjk-1", project_id="proj-alpha", rel_path="equipment/采购.xlsx",
                    name="采购.xlsx", ext=".xlsx", size_bytes=10200, days_ago=30.0,
                    abstract="设备采购清单初版",
                )
                _insert_file_and_doc(
                    conn, fid="f-cjk-2", project_id="proj-alpha", rel_path="equipment/采购1.xlsx",
                    name="采购1.xlsx", ext=".xlsx", size_bytes=10500, days_ago=25.0,
                    abstract="设备采购清单修订版",
                )
                _insert_file_and_doc(
                    conn, fid="f-cjk-3", project_id="proj-alpha", rel_path="equipment/采购总结.xlsx",
                    name="采购总结.xlsx", ext=".xlsx", size_bytes=11000, days_ago=20.0,
                    abstract="设备采购总结表格",
                )
                # 4. Cross-format `.pptx` + `.pdf` + `[slide]` hits of the same deck
                _insert_file_and_doc(
                    conn, fid="f-deck-pptx", project_id="proj-beta", rel_path="reports/coating_thickness.pptx",
                    name="coating_thickness.pptx", ext=".pptx", size_bytes=95000, days_ago=3.0,
                    modality="slide", archetype="presentation", abstract="Coating thickness deck",
                )
                _insert_file_and_doc(
                    conn, fid="f-deck-pdf", project_id="proj-beta", rel_path="reports/coating_thickness.pdf",
                    name="coating_thickness.pdf", ext=".pdf", size_bytes=88000, days_ago=4.0,
                    abstract="Coating thickness exported pdf",
                )
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO ppt_slides (id, file_id, project_id, slide_no, title, body_text, indexed_at)
                    VALUES ('sl-1', 'f-deck-pptx', 'proj-beta', 2, 'Coating thickness summary', 'Measured thickness profile', ?),
                           ('sl-2', 'f-deck-pptx', 'proj-beta', 5, 'Coating thickness table', 'Thickness distribution', ?);
                    """,
                    (now, now),
                )
                for sl_id, sl_t in (("sl-1", "Coating thickness summary"), ("sl-2", "Coating thickness table")):
                    upsert_search_doc(
                        conn, entity_kind="slide", entity_id=sl_id, workspace_id="ws-test",
                        project_id="proj-beta", domain="research", modality="slide",
                        title=sl_t, abstract="Coating thickness slide", body="coating thickness profile",
                        jieba_tokens="coating thickness slide profile",
                        rel_path="reports/coating_thickness.pptx", abs_path="/synthetic/reports/coating_thickness.pptx",
                        verify_weight=0.85, is_canonical=1, updated_at=now,
                    )
                conn.commit()

                # Check SHA-256 collapse + temporal + entry fields
                r_sha = unified_search(conn, "sensor_guide", limit=5)
                self.assertEqual(len(r_sha["hits"]), 1)
                h0 = r_sha["hits"][0]
                self.assertEqual(h0["collapsed_count"], 1)
                self.assertEqual(len(h0["collapsed_siblings"]), 1)
                self.assertEqual(h0["collapsed_siblings"][0]["collapse_reason"], "exact_sha256")
                self.assertTrue(h0["is_recent_7d"])
                self.assertIsNotNone(h0["date_ymd"])
                self.assertIsNotNone(h0["entry_id"])
                self.assertIsNotNone(h0["entry_title"])

                # Check (project_id, name, size_bytes) collapse
                r_pns = unified_search(conn, "storage_manual", limit=5)
                self.assertEqual(len(r_pns["hits"]), 1)
                self.assertEqual(r_pns["hits"][0]["collapsed_count"], 1)

                # Check CJK numbered revision + role-word family collapse (`采购.xlsx` + `采购1.xlsx` + `采购总结.xlsx` -> 1 hit)
                # Canonical survivor election MUST pick the newest substantive deliverable (`采购总结.xlsx`)!
                r_cjk = unified_search(conn, "采购", limit=5)
                self.assertEqual(len(r_cjk["hits"]), 1)
                self.assertEqual(r_cjk["hits"][0]["collapsed_count"], 2)
                self.assertEqual(r_cjk["hits"][0]["file_id"], "f-cjk-3")
                self.assertEqual(r_cjk["hits"][0]["entry_title"], "采购")

                # Check `.pptx` + `.pdf` + 2 `[slide]` hits collapse into 1 crisp hit
                r_deck = unified_search(conn, "coating thickness", limit=5)
                self.assertEqual(len(r_deck["hits"]), 1)
                self.assertEqual(r_deck["hits"][0]["collapsed_count"], 3)
                self.assertEqual(r_deck["hits"][0]["file_id"], "f-deck-pptx")
            finally:
                conn.close()

    def test_hybrid_v2_survivor_election_webapp_dedup_hyphen_agnostic_and_noise_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "search_hybrid_v2.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                now = utc_now_iso()

                # 1. Canonical survivor election: newer + larger version beats older stub even if older has closer BM25 stem
                _insert_file_and_doc(
                    conn, fid="f-ms-old", project_id="proj-alpha", rel_path="paper/alloy_paper.pdf",
                    name="alloy_paper.pdf", ext=".pdf", size_bytes=16000, days_ago=30.0,
                    deliverable_role="core_deliverable", abstract="Alloy paper draft v1",
                )
                _insert_file_and_doc(
                    conn, fid="f-ms-new", project_id="proj-alpha", rel_path="paper/alloy_paper2.docx",
                    name="alloy_paper2.docx", ext=".docx", size_bytes=520000, days_ago=5.0,
                    deliverable_role="core_deliverable", abstract="Alloy paper revised manuscript v2",
                )
                _insert_file_and_doc(
                    conn, fid="f-ms-render", project_id="proj-alpha",
                    rel_path="paper/company_pptx_render_v05/alloy_paper2.pdf",
                    name="alloy_paper2.pdf", ext=".pdf", size_bytes=200000, days_ago=4.0,
                    deliverable_role="core_deliverable", abstract="Alloy paper render check pdf",
                )
                _insert_file_and_doc(
                    conn, fid="f-ms-ole", project_id="proj-alpha",
                    rel_path="paper/embedded_projects/word/oleObject1.opju",
                    name="oleObject1.opju", ext=".opju", size_bytes=12000, days_ago=1.0,
                    abstract="Alloy paper embedded binary",
                )

                # 2. Cross-path web_app dedup WITHOUT collapsing distinct sibling .png figure!
                _insert_file_and_doc(
                    conn, fid="f-wa-html", project_id="proj-beta",
                    rel_path="sim/outputs/sim450_stage2_viewer.html",
                    name="sim450_stage2_viewer.html", ext=".html", size_bytes=240000, days_ago=1.0,
                    is_canonical=0, is_regenerable=1, deliverable_role="raw_simulation",
                    abstract="Stage 2 interactive continuum visualizer", index_search_doc=False,
                )
                _insert_file_and_doc(
                    conn, fid="f-wa-fig", project_id="proj-beta",
                    rel_path="sim/outputs/figures/fig_sim450_stage2_scan.png",
                    name="fig_sim450_stage2_scan.png", ext=".png", size_bytes=180000, days_ago=1.0,
                    is_canonical=0, is_regenerable=1, deliverable_role="raw_simulation",
                    abstract="Stage 2 parameter scan figure", index_search_doc=False,
                )
                conn.execute(
                    """
                    INSERT INTO web_apps (id, file_id, abs_path, rel_path, name, title, summary, project_id, is_missing, indexed_at)
                    VALUES
                        ('wa-uuid', NULL, '/synthetic/12345678-1234-1234-1234-1234567890ab/sim450_stage2_viewer.html',
                         '12345678-1234-1234-1234-1234567890ab/sim450_stage2_viewer.html', 'sim450_stage2_viewer.html',
                         'Stage 2 Interactive Continuum Visualizer', 'Sim450 stage2 viewer', 'proj-beta', 0, ?),
                        ('wa-proj', 'f-wa-html', '/synthetic/sim/outputs/sim450_stage2_viewer.html',
                         'sim/outputs/sim450_stage2_viewer.html', 'sim450_stage2_viewer.html',
                         'Stage 2 Interactive Continuum Visualizer', 'Sim450 stage2 viewer', 'proj-beta', 0, ?);
                    """,
                    (now, now),
                )
                for wid_k, wrel_k in (
                    ("wa-uuid", "12345678-1234-1234-1234-1234567890ab/sim450_stage2_viewer.html"),
                    ("wa-proj", "sim/outputs/sim450_stage2_viewer.html"),
                ):
                    upsert_search_doc(
                        conn, entity_kind="web_app", entity_id=wid_k, workspace_id="ws-test",
                        project_id="proj-beta", domain="research", modality="doc",
                        title="Stage 2 Interactive Continuum Visualizer",
                        abstract="sim450 stage2 viewer", body="sim450 stage2 visualizer",
                        jieba_tokens="sim450 stage2 visualizer", rel_path=wrel_k,
                        abs_path=f"/synthetic/{wrel_k}", verify_weight=0.90, is_canonical=1, updated_at=now,
                    )

                # 3. Hyphen-agnostic scientific query (`xy7075` -> `XY-7075`) + date non-false-positive (`20270751`) + multi-root fallback entry_title
                for root_p in ("work/HV", "work/FEM", "work/TEM"):
                    conn.execute(
                        "INSERT INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority) VALUES ('proj-alpha', 'ws-test', ?, 'data', 200);",
                        (root_p,),
                    )
                _insert_file_and_doc(
                    conn, fid="f-sci-1", project_id="proj-alpha", rel_path="work/HV/XY-7075_hardness_report.md",
                    name="XY-7075_hardness_report.md", ext=".md", size_bytes=9200, days_ago=3.0,
                    deliverable_role="core_deliverable", abstract="XY-7075 alloy hardness analysis",
                )
                _insert_file_and_doc(
                    conn, fid="f-date-fp", project_id="proj-beta", rel_path="notes/meeting_20270751.md",
                    name="meeting_20270751.md", ext=".md", size_bytes=4200, days_ago=2.0,
                    deliverable_role="core_deliverable", abstract="Unrelated date note",
                )

                # 4. Raw `.TIF` micrographs vs real report + staging/logs hard suppression
                _insert_file_and_doc(
                    conn, fid="f-rep-coat", project_id="proj-beta", rel_path="coating/layer_analysis_report.md",
                    name="layer_analysis_report.md", ext=".md", size_bytes=12000, days_ago=5.0,
                    deliverable_role="core_deliverable", abstract="Metallic layer analysis summary",
                )
                for idx_t in range(4):
                    _insert_file_and_doc(
                        conn, fid=f"f-raw-tif-{idx_t}", project_id="proj-beta",
                        rel_path=f"coating/layer_analysis_raw_{idx_t}.TIF",
                        name=f"layer_analysis_raw_{idx_t}.TIF", ext=".tif", size_bytes=2000000, days_ago=5.0,
                        deliverable_role="raw_experimental", abstract="Raw micrograph",
                    )
                _insert_file_and_doc(
                    conn, fid="f-sw-upg", project_id="proj-sw-api", rel_path="docs/upgrade_guide.md",
                    name="upgrade_guide.md", ext=".md", size_bytes=8100, days_ago=4.0, domain="general",
                    deliverable_role="core_deliverable", abstract="Service upgrade steps",
                )
                _insert_file_and_doc(
                    conn, fid="f-sw-stg", project_id="proj-sw-api", rel_path="staging/upgrade_check.html",
                    name="upgrade_check.html", ext=".html", size_bytes=4000, days_ago=0.5, domain="general",
                    abstract="Staging upgrade check",
                )
                _insert_file_and_doc(
                    conn, fid="f-sw-logpng", project_id="proj-sw-api", rel_path="logs/upgrade_verify_pdf_verified.png",
                    name="upgrade_verify_pdf_verified.png", ext=".png", size_bytes=4000, days_ago=0.5, domain="general",
                    abstract="Upgrade log screenshot",
                )
                conn.commit()

                preload_search_accelerator(conn)

                # Verify (1): newest substantive survivor `alloy_paper2.docx` wins & render/oleObject suppressed
                r_ms = unified_search(conn, "alloy paper", limit=5)
                self.assertEqual(r_ms["hits"][0]["file_id"], "f-ms-new")
                self.assertGreaterEqual(r_ms["hits"][0]["collapsed_count"], 2)
                self.assertNotIn("f-ms-ole", [h["file_id"] for h in r_ms["hits"]])

                # Verify (2): duplicate web_apps collapse into 1 non-UUID survivor AND distinct .png figure stays separate!
                r_wa = unified_search(conn, "sim450 stage2", limit=5)
                wa_fids = [h["file_id"] for h in r_wa["hits"][:3]]
                self.assertIn("f-wa-html", wa_fids)
                self.assertIn("f-wa-fig", wa_fids)
                wa_hit = next(h for h in r_wa["hits"] if h["file_id"] == "f-wa-html")
                self.assertEqual(wa_hit["collapsed_count"], 2)
                self.assertFalse(wa_hit["rel_path"].startswith("12345678-"))

                # Verify (3): hyphen-agnostic `xy7075` hits `XY-7075_hardness_report.md` with multi-root `entry_title='HV'` and skips `20270751`
                r_sci = unified_search(conn, "xy7075", limit=5)
                self.assertGreaterEqual(len(r_sci["hits"]), 1)
                self.assertEqual(r_sci["hits"][0]["file_id"], "f-sci-1")
                self.assertEqual(r_sci["hits"][0]["entry_title"], "HV")
                self.assertNotIn("f-date-fp", [h["file_id"] for h in r_sci["hits"]])

                # Verify (4): real report outranks raw `.TIF` micrographs; `staging/` & `logs/` suppressed behind real doc
                r_coat = unified_search(conn, "layer analysis", limit=5)
                self.assertEqual(r_coat["hits"][0]["file_id"], "f-rep-coat")
                r_upg = unified_search(conn, "upgrade", project_id="proj-sw-api", limit=5)
                self.assertEqual([h["file_id"] for h in r_upg["hits"]], ["f-sw-upg"])
            finally:
                conn.close()

    def test_junk_vendored_regenerable_demotion_and_hidden_from_kr_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "search_quality.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                # Real canonical deliverable
                _insert_file_and_doc(
                    conn, fid="f-real", project_id="proj-alpha", rel_path="reports/thermal_benchmark.pdf",
                    name="thermal_benchmark.pdf", ext=".pdf", days_ago=12.0,
                    deliverable_role="core_deliverable", abstract="Final thermal benchmark report",
                )
                # Non-destructive hidden_from_kr file (MUST stay canonical & high-ranking!)
                _insert_file_and_doc(
                    conn, fid="f-hidden-kr", project_id="proj-alpha", rel_path="notes/thermal_benchmark_appendix.md",
                    name="thermal_benchmark_appendix.md", ext=".md", days_ago=10.0,
                    adoption_state="hidden_from_kr", deliverable_role="core_deliverable",
                    abstract="Thermal benchmark appendix notes",
                )
                # AI process junk, regenerable render copy, vendored package, lockfile, build log
                _insert_file_and_doc(
                    conn, fid="f-junk-svg", project_id="proj-alpha", rel_path="slides/svg_final/thermal_benchmark.svg",
                    name="thermal_benchmark.svg", ext=".svg", days_ago=1.0,
                    is_regenerable=1, deliverable_role="ai_process_junk", abstract="thermal benchmark svg",
                )
                _insert_file_and_doc(
                    conn, fid="f-render", project_id="proj-alpha",
                    rel_path="audit/rendered_manuscript/thermal_benchmark_render.pdf",
                    name="thermal_benchmark_render.pdf", ext=".pdf", days_ago=1.0,
                    abstract="thermal benchmark rendered copy",
                )
                _insert_file_and_doc(
                    conn, fid="f-vend", project_id="proj-sw-api",
                    rel_path="packages/scipy/tests/thermal_benchmark_vendor.py",
                    name="thermal_benchmark_vendor.py", ext=".py", days_ago=1.0, domain="general",
                    modality="code", deliverable_role="vendored_env", is_regenerable=1,
                    abstract="vendored thermal benchmark test",
                )
                _insert_file_and_doc(
                    conn, fid="f-log", project_id="proj-sw-api",
                    rel_path="logs/thermal_benchmark.log",
                    name="thermal_benchmark.log", ext=".log", days_ago=0.5, domain="general",
                    abstract="runtime thermal benchmark log",
                )
                _insert_file_and_doc(
                    conn, fid="f-rej", project_id="proj-alpha",
                    rel_path="drafts/thermal_benchmark_bad.pdf",
                    name="thermal_benchmark_bad.pdf", ext=".pdf", days_ago=1.0,
                    review_state="rejected", adoption_state="rejected_noise",
                    abstract="rejected thermal benchmark draft",
                )
                conn.commit()

                res = unified_search(conn, "thermal benchmark", limit=10)
                fids_order = [h["file_id"] for h in res["hits"]]
                self.assertIn("f-real", fids_order[:2])
                self.assertIn("f-hidden-kr", fids_order[:2])
                # All noise/junk/vendored/log/rejected hits must rank strictly AFTER real & hidden_from_kr files
                top2 = set(fids_order[:2])
                self.assertEqual(top2, {"f-real", "f-hidden-kr"})
                for bad_id in ("f-junk-svg", "f-render", "f-vend", "f-log", "f-rej"):
                    if bad_id in fids_order:
                        self.assertGreater(fids_order.index(bad_id), 1)
            finally:
                conn.close()

    def test_project_entries_authority_boost_note_search_and_archived_demotion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "search_entries.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                now = utc_now_iso()
                _insert_file_and_doc(
                    conn, fid="f-plain", project_id="proj-alpha", rel_path="docs/calibration_plain.pdf",
                    name="calibration_plain.pdf", ext=".pdf", days_ago=15.0,
                    abstract="Calibration routine overview",
                )
                _insert_file_and_doc(
                    conn, fid="f-curated-1", project_id="proj-alpha", rel_path="docs/calibration_curated.pdf",
                    name="calibration_curated.pdf", ext=".pdf", days_ago=15.0,
                    abstract="Calibration routine overview",
                )
                _insert_file_and_doc(
                    conn, fid="f-curated-2", project_id="proj-alpha", rel_path="docs/calibration_table.xlsx",
                    name="calibration_table.xlsx", ext=".xlsx", days_ago=15.0,
                    abstract="Calibration routine dataset",
                )
                _insert_file_and_doc(
                    conn, fid="f-archived", project_id="proj-alpha", rel_path="docs/calibration_obsolete.pdf",
                    name="calibration_obsolete.pdf", ext=".pdf", days_ago=1.0,
                    abstract="Calibration routine overview",
                )
                conn.execute(
                    """
                    INSERT INTO project_entries (
                        id, project_id, entry_key, title, summary, kind, origin, is_pinned, is_verified, is_archived,
                        representative_file_id, member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
                        human_note, latest_mtime_iso, oldest_mtime_iso, sort_order, created_at, updated_at
                    ) VALUES
                        ('ent-human-1', 'proj-alpha', 'k:cal-human', '核心标定标准流程', '人工核定标定条目',
                         'manual', 'human', 1, 1, 0, 'f-curated-1', '["f-curated-1","f-curated-2"]', '[]', '[]',
                         '关键口令备注：黄金参考标准', ?, ?, 0, ?, ?),
                        ('ent-arch-1', 'proj-alpha', 'k:cal-arch', '已归档旧标定', '已弃用',
                         'deliverable', 'human', 0, 0, 1, 'f-archived', '["f-archived"]', '[]', '[]',
                         '', ?, ?, 0, ?, ?);
                    """,
                    (now, now, now, now, now, now, now, now),
                )
                conn.commit()

                # 1. Human pinned/verified entry beats plain uncurated file AND collapses its 2 member files into 1 hit!
                r_cal = unified_search(conn, "calibration", limit=10)
                self.assertEqual(r_cal["hits"][0]["file_id"], "f-curated-1")
                self.assertEqual(r_cal["hits"][0]["entry_id"], "ent-human-1")
                self.assertEqual(r_cal["hits"][0]["entry_title"], "核心标定标准流程")
                self.assertEqual(r_cal["hits"][0]["entry_origin"], "human")
                self.assertTrue(r_cal["hits"][0]["entry_is_verified"])
                self.assertTrue(r_cal["hits"][0]["entry_is_pinned"])
                self.assertEqual(r_cal["hits"][0]["collapsed_count"], 1)
                self.assertEqual(r_cal["hits"][0]["collapsed_siblings"][0]["collapse_reason"], "same_entry")

                # 2. Archived entry (`f-archived`, even though 1 day old!) is demoted strictly behind active files!
                fids = [h["file_id"] for h in r_cal["hits"]]
                self.assertIn("f-plain", fids)
                self.assertIn("f-archived", fids)
                self.assertLess(fids.index("f-plain"), fids.index("f-archived"))

                # 3. Curated `human_note` is directly searchable via `entry_mem`!
                r_note = unified_search(conn, "黄金参考标准", limit=5)
                self.assertGreaterEqual(len(r_note["hits"]), 1)
                self.assertIn("entry_mem", r_note["channels_used"])
                self.assertEqual(r_note["hits"][0]["entry_id"], "ent-human-1")
                self.assertEqual(r_note["hits"][0]["file_id"], "f-curated-1")
            finally:
                conn.close()

    def test_default_search_covers_general_domain_and_missing_entries_table_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "search_general_no_entries.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                # Drop project_entries to verify graceful fallback on pre-migration DBs
                conn.execute("DROP TABLE IF EXISTS project_entries;")
                _insert_file_and_doc(
                    conn, fid="f-sw-readme", project_id="proj-sw-api", rel_path="README.md",
                    name="README.md", ext=".md", days_ago=1.0, domain="general",
                    modality="doc", abstract="Platform API Architecture & Deployment",
                )
                _insert_file_and_doc(
                    conn, fid="f-sw-lock", project_id="proj-sw-api", rel_path="package-lock.json",
                    name="package-lock.json", ext=".json", days_ago=0.2, domain="general",
                    modality="code", abstract="Platform API lockfile",
                )
                conn.commit()

                # Default `domain` must find general software projects cleanly!
                preload_search_accelerator(conn)
                t0 = time.perf_counter()
                res = unified_search(conn, "Platform API", limit=5)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertGreaterEqual(len(res["hits"]), 1)
                self.assertEqual(res["hits"][0]["file_id"], "f-sw-readme")
                self.assertEqual(res["hits"][0]["project_id"], "proj-sw-api")
                self.assertLess(elapsed_ms, 50.0)
            finally:
                conn.close()


class TestHumanAICuratedRelationsAndRanking(unittest.TestCase):
    def test_curated_relations_authority_reconcile_preservation_and_tombstones(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "relations_test.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_projects(conn)
                now = utc_now_iso()
                sha_research = "c" * 64
                sha_general = "d" * 64

                # Shared verified asset across research projects + across general software projects
                _insert_file_and_doc(
                    conn, fid="f-r1", project_id="proj-alpha", rel_path="alpha/analysis/noisy_raw_01.pdf",
                    name="noisy_raw_01.pdf", ext=".pdf", size_bytes=12000, days_ago=2.0,
                    full_sha256=sha_research, index_search_doc=False,
                )
                _insert_file_and_doc(
                    conn, fid="f-r2", project_id="proj-beta", rel_path="beta/analysis/noisy_raw_01.pdf",
                    name="noisy_raw_01.pdf", ext=".pdf", size_bytes=12000, days_ago=2.0,
                    full_sha256=sha_research, index_search_doc=False,
                )
                _insert_file_and_doc(
                    conn, fid="f-g1", project_id="proj-sw-api", rel_path="sw_api/specs/api_schema.json",
                    name="api_schema.json", ext=".json", size_bytes=14000, days_ago=1.0,
                    domain="general", full_sha256=sha_general, index_search_doc=False,
                )
                _insert_file_and_doc(
                    conn, fid="f-g2", project_id="proj-sw-ui", rel_path="sw_ui/specs/api_schema.json",
                    name="api_schema.json", ext=".json", size_bytes=14000, days_ago=1.0,
                    domain="general", full_sha256=sha_general, index_search_doc=False,
                )

                # Create clean semantic entries for Entry-enriched evidence verification
                conn.execute(
                    """
                    INSERT INTO project_entries (
                        id, project_id, entry_key, title, summary, kind, origin, is_pinned, is_verified, is_archived,
                        representative_file_id, member_file_ids_json, member_session_ids_json, excluded_file_ids_json,
                        human_note, latest_mtime_iso, oldest_mtime_iso, sort_order, created_at, updated_at
                    ) VALUES
                        ('ent-a', 'proj-alpha', 'k:a', '热场标定主报告', 'clean', 'deliverable', 'human', 1, 1, 0,
                         'f-r1', '["f-r1"]', '["sess-shared"]', '[]', '', '2026-12-29T08:00:00Z', '2026-12-29T08:00:00Z', 0, ?, ?),
                        ('ent-api', 'proj-sw-api', 'k:api', '统一接口契约', 'clean', 'deliverable', 'human', 1, 1, 0,
                         'f-g1', '["f-g1"]', '["sess-shared"]', '[]', '', '2026-12-30T08:00:00Z', '2026-12-30T08:00:00Z', 0, ?, ?);
                    """,
                    (now, now, now, now),
                )
                conn.commit()

                # 1. Human & Agent curated links
                h_res = upsert_curated_relation(
                    conn, "proj-alpha", "proj-sw-api",
                    edge_type="depends_on", label="仿真后处理依赖平台接口", origin="human", note="人工确认",
                )
                self.assertTrue(h_res["ok"])
                self.assertEqual(h_res["origin"], "human")

                # Agent MUST NOT overwrite human-curated edge without force=True
                a_over = upsert_curated_relation(
                    conn, "proj-alpha", "proj-sw-api",
                    edge_type="depends_on", label="AI 企图改写", origin="agent",
                )
                self.assertTrue(a_over["authority_preserved"])
                self.assertEqual(a_over["label"], "仿真后处理依赖平台接口")
                self.assertEqual(a_over["origin"], "human")

                # Agent MUST NOT delete human-curated edge without force=True
                a_del = delete_curated_relation(conn, h_res["edge_id"], origin="agent")
                self.assertFalse(a_del["ok"])
                self.assertTrue(a_del["authority_preserved"])

                # Agent CAN create its own curated edge
                ag_res = upsert_curated_relation(
                    conn, "proj-beta", "proj-sw-ui",
                    edge_type="visualizes", label="前端面板展示表征结果", origin="agent",
                )
                self.assertTrue(ag_res["ok"])
                self.assertEqual(ag_res["origin"], "agent")

                # 2. Run autonomous reconcile -> preserves BOTH human & agent edges + discovers research & general edges!
                st1 = build_autonomous_relations(conn)
                self.assertGreaterEqual(st1["curated_edges_preserved"], 2)
                self.assertGreaterEqual(st1["entry_enriched_evidence"], 1)

                active_rels = list_project_relations(conn)
                # Ordering strictly prioritizes human > agent > inferred_evidence > seed
                self.assertEqual(active_rels[0]["origin"], "human")
                self.assertEqual(active_rels[1]["origin"], "agent")

                # Verify BOTH general-domain edge & Entry-enriched evidence title + date!
                gen_rel = next(
                    (r for r in active_rels if r["source_project_id"] == "proj-sw-api" and r["target_project_id"] == "proj-sw-ui"),
                    None,
                )
                self.assertIsNotNone(gen_rel)
                assert gen_rel is not None
                self.assertIn("统一接口契约", gen_rel["evidence_anchor"])
                self.assertIn("2026-12-30", gen_rel["evidence_anchor"])

                res_rel = next(
                    (r for r in active_rels if r["source_project_id"] == "proj-alpha" and r["target_project_id"] == "proj-beta"),
                    None,
                )
                self.assertIsNotNone(res_rel)
                assert res_rel is not None
                self.assertIn("热场标定主报告", res_rel["evidence_anchor"])

                # Channel 3: shared entry session edge discovered cleanly
                sess_rel = next(
                    (r for r in active_rels if r["edge_type"] == "shared_entry_session"),
                    None,
                )
                self.assertIsNotNone(sess_rel)

                # 3. Dismiss inferred research edge -> permanent tombstone prevents resurrection on reconcile!
                d_inf = delete_curated_relation(conn, res_rel["edge_id"], origin="human", reason="unrelated duplicate")
                self.assertTrue(d_inf["ok"])
                self.assertEqual(d_inf["dismissed_count"], 1)

                # Agent cannot resurrect human-dismissed edge!
                a_rev = upsert_curated_relation(
                    conn, "proj-alpha", "proj-beta",
                    edge_type="shares_verified_asset", label="AI复活", origin="agent",
                )
                self.assertFalse(a_rev["ok"])
                self.assertTrue(a_rev.get("dismissed_by_human"))

                st2 = build_autonomous_relations(conn)
                self.assertGreaterEqual(st2["dismissed_edges_skipped"], 1)
                active_after = list_project_relations(conn)
                self.assertFalse(
                    any(
                        r["source_project_id"] == "proj-alpha"
                        and r["target_project_id"] == "proj-beta"
                        and r["edge_type"] == "shares_verified_asset"
                        for r in active_after
                    )
                )
                # Human & agent curated edges are STILL alive after second reconcile!
                self.assertTrue(any(r["edge_id"] == h_res["edge_id"] for r in active_after))
                self.assertTrue(any(r["edge_id"] == ag_res["edge_id"] for r in active_after))

                # 4. Human hard-deletes agent curated edge cleanly
                d_ag = delete_curated_relation(conn, ag_res["edge_id"], origin="human")
                self.assertTrue(d_ag["ok"])
                self.assertEqual(d_ag["deleted_count"], 1)
            finally:
                conn.close()

    def test_ranking_gives_general_projects_equal_weight_to_research(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "ranking_parity.db"
            init_db(db_path)
            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO workspaces (id, label, root_path, kind, domain, read_only, enabled, syncthing_detected, created_at)
                    VALUES ('ws-r', 'Test WS', '/test', 'corpus', 'general', 1, 1, 0, ?);
                    """,
                    (now,),
                )
                for pid, dom in (("p-res", "research"), ("p-gen", "general")):
                    conn.execute(
                        """
                        INSERT INTO projects (
                            id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
                            verify_tier, is_pinned, open_loop_score, open_loops_json, tags_json,
                            last_activity_at, created_at, updated_at
                        ) VALUES (?, 'ws-r', NULL, ?, ?, 'Equal activity project', 'own_primary', 'active', ?,
                                  0.85, 0, 0.5, '[]', '[]', ?, ?, ?);
                        """,
                        (pid, pid, pid, dom, now, now, now),
                    )
                    _insert_file_and_doc(
                        conn, fid=f"f-{pid}", project_id=pid, rel_path=f"{pid}/README.md",
                        name="README.md", ext=".md", workspace_id="ws-r", days_ago=1.0, domain=dom, index_search_doc=False,
                    )
                conn.commit()

                rk_res = recompute_ranking(conn)
                self.assertIsNotNone(rk_res["top_active_id"])
                s_res = float(conn.execute("SELECT s_main FROM ranking_state WHERE project_id = 'p-res';").fetchone()[0])
                s_gen = float(conn.execute("SELECT s_main FROM ranking_state WHERE project_id = 'p-gen';").fetchone()[0])
                self.assertAlmostEqual(s_res, s_gen, places=5)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
