"""Automated regression tests for authoritative epistemic key-results & zero-scribble guarantees.

Covers:
  1. CSV curve sanity gates (rejecting catalog ID tables, non-monotonic & sawtooth scribbles).
  2. Taxonomy epistemic integrity (never forging heuristic review_state='verified'; Copy-of blocking).
  3. Deliverable evidence engine (root promotion, numbered-run & version supersession, rejection filtering).
  4. Full live-DB invariant sweep across indexed research projects via FastAPI TestClient (when live DB exists).
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research_atlas.api import _STRUCTURE_BASE_CACHE, create_app, query_project_structure
from research_atlas.config import DEFAULT_DB_PATH
from research_atlas.deliverable_evidence import (
    KEY_RESULT_VISUAL_EXTS,
    _detect_root_promoted_files,
    _detect_superseded_numbered_runs,
    _detect_superseded_version_stems,
    _is_flagged_by_conversation_rejection,
    compute_authoritative_key_results,
    is_hard_blocked_key_result,
    normalize_deliverable_stem_family,
    resolve_project_hero,
)
from research_atlas.schema import ensure_migrations, get_connection, init_db
from research_atlas.taxonomy import classify_file
from research_atlas.thumb_engine import _parse_numeric_curve_from_file


class TestDeliverableEvidence(unittest.TestCase):
    # -----------------------------------------------------------------------
    # 1. CSV Curve Sanity Gates (Zero Zig-Zag Scribbles)
    # -----------------------------------------------------------------------

    def test_csv_curve_rejects_catalog_filenames_and_id_headers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            p_cat = tmp_path / "clusters_seed20261205.csv"
            p_cat.write_text(
                "cluster_id,n_items,radius_nm\n"
                "1,12,0.8\n2,45,1.2\n3,8,0.6\n4,60,1.4\n5,15,0.9\n6,30,1.1\n",
                encoding="utf-8",
            )
            self.assertIsNone(_parse_numeric_curve_from_file(p_cat))

            p_bar = tmp_path / "barriers_from_scratch.csv"
            p_bar.write_text(
                "path_id,e_mig_ev,attempt_hz\n"
                "1,0.52,1e13\n2,0.48,1e13\n3,0.61,1e13\n4,0.44,1e13\n5,0.58,1e13\n",
                encoding="utf-8",
            )
            self.assertIsNone(_parse_numeric_curve_from_file(p_bar))

    def test_csv_curve_rejects_non_monotonic_sawtooth_scribbles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            rows = ["time_s,temp_c"]
            for _ in range(3):
                for t in range(0, 100, 10):
                    rows.append(f"{t},{25 + 0.5 * t}")
            p_saw = tmp_path / "multi_sweep_raw.csv"
            p_saw.write_text("\n".join(rows) + "\n", encoding="utf-8")
            self.assertIsNone(_parse_numeric_curve_from_file(p_saw))

            p_chaos = tmp_path / "random_scatter.csv"
            p_chaos.write_text(
                "x_val,y_val\n"
                "10,1\n80,2\n20,3\n90,4\n15,5\n75,6\n30,7\n85,8\n12,9\n95,10\n",
                encoding="utf-8",
            )
            self.assertIsNone(_parse_numeric_curve_from_file(p_chaos))

    def test_csv_curve_accepts_clean_monotonic_physical_curve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            rows = ["time_s,temp_c"] + [f"{t * 0.5:.2f},{25.0 + 3.0 * t:.2f}" for t in range(20)]
            p_ok = tmp_path / "heating_ramp.csv"
            p_ok.write_text("\n".join(rows) + "\n", encoding="utf-8")
            parsed = _parse_numeric_curve_from_file(p_ok)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(len(parsed[0]), 20)

    # -----------------------------------------------------------------------
    # 2. Taxonomy Epistemic Integrity
    # -----------------------------------------------------------------------

    def test_taxonomy_never_forges_verified_without_user_or_submission(self) -> None:
        cls = classify_file(
            "Research/sample-project/project_plan_slides.pptx",
            "project_plan_slides.pptx",
            ".pptx",
            size_bytes=2_000_000,
            project_id="sample-project",
            decision=None,
        )
        self.assertNotEqual(cls.review_state, "verified")
        self.assertNotEqual(cls.verification_tier, "human_verified")

    def test_taxonomy_blocks_copy_of_while_preserving_intentional_revision(self) -> None:
        cls_copy = classify_file(
            "Research/sample-project/Copy of dataset_example.xls",
            "Copy of dataset_example.xls",
            ".xls",
            size_bytes=50_000,
            project_id="sample-project",
        )
        self.assertEqual(cls_copy.verification_tier, "superseded")
        self.assertEqual(cls_copy.is_canonical, 0)

        cls_keep = classify_file(
            "Research/sample-continuum/simulation_review_2026-11-04 - Copy_revised_symbols_eq19.pptx",
            "simulation_review_2026-11-04 - Copy_revised_symbols_eq19.pptx",
            ".pptx",
            size_bytes=500_000,
            project_id="sample-continuum",
        )
        self.assertNotEqual(cls_keep.verification_tier, "superseded")

    def test_taxonomy_classifies_scientific_html_showcase_as_canonical(self) -> None:
        cls = classify_file(
            "Research/sample-project/interactive_3D_data_Showcase.html",
            "interactive_3D_data_Showcase.html",
            ".html",
            size_bytes=450_000,
            project_id="sample-project",
        )
        self.assertEqual(cls.archetype, "interactive_showcase")
        self.assertEqual(cls.is_canonical, 1)
        self.assertEqual(cls.deliverable_role, "core_deliverable")

    # -----------------------------------------------------------------------
    # 3. Deliverable Evidence Rules (Unit Tests)
    # -----------------------------------------------------------------------

    def test_evidence_engine_hard_blocks_tables_copies_and_ghost_paths(self) -> None:
        base_row = {
            "review_state": "unreviewed",
            "adoption_state": "proposed",
            "version_state": "current",
            "verification_tier": "canonical",
            "deliverable_role": "core_deliverable",
        }
        self.assertTrue(is_hard_blocked_key_result("clusters.csv", "Research/x/clusters.csv", ".csv", base_row))
        self.assertTrue(is_hard_blocked_key_result("summary.json", "Research/x/summary.json", ".json", base_row))
        self.assertTrue(is_hard_blocked_key_result("Copy of data.pdf", "Research/x/Copy of data.pdf", ".pdf", base_row))
        self.assertTrue(is_hard_blocked_key_result("1.pptx", "Research/x/1.pptx", ".pptx", base_row))
        self.assertTrue(is_hard_blocked_key_result("fig.png", "Research/Sample%20Study/fig.png", ".png", base_row))
        self.assertTrue(
            is_hard_blocked_key_result("ok.pdf", "Research/x/ok.pdf", ".pdf", {**base_row, "review_state": "rejected"})
        )
        self.assertTrue(
            is_hard_blocked_key_result(
                "hidden.pdf", "Research/x/hidden.pdf", ".pdf", {**base_row, "adoption_state": "hidden_from_kr"}
            )
        )
        self.assertTrue(
            is_hard_blocked_key_result(
                "regen.png", "Research/x/regen.png", ".png", {**base_row, "is_regenerable": 1}
            )
        )
        self.assertTrue(
            is_hard_blocked_key_result(
                "junk.svg", "Research/x/junk.svg", ".svg", {**base_row, "deliverable_role": "ai_process_junk"}
            )
        )
        self.assertTrue(
            is_hard_blocked_key_result("render.pdf", "Research/x/.render_cache/render.pdf", ".pdf", base_row)
        )
        self.assertTrue(
            is_hard_blocked_key_result("doc.pdf", "Research/x/packages/vendor_pkg/doc.pdf", ".pdf", base_row)
        )
        self.assertTrue(
            is_hard_blocked_key_result(
                "oleObject1.png", "Research/x/embedded_projects/word/embeddings/oleObject1.png", ".png", base_row
            )
        )
        self.assertTrue(
            is_hard_blocked_key_result(
                "slide_v05.pdf", "Research/x/private/company_pptx_render_v05/slide_v05.pdf", ".pdf", base_row
            )
        )
        self.assertFalse(is_hard_blocked_key_result("report.pdf", "Research/x/report.pdf", ".pdf", base_row))

    def test_root_promotion_and_supersession_and_review_rejection(self) -> None:
        rows = [
            {
                "id": "root-pdf",
                "rel_path": "Research/Sample Study/Analysis_Report.pdf",
                "name": "Analysis_Report.pdf",
                "ext": ".pdf",
                "size_bytes": 180382,
                "full_sha256": "a" * 64,
                "content_hash": "a" * 64,
                "mtime_ns": 2000,
            },
            {
                "id": "deep-pdf",
                "rel_path": "Research/Sample Study/sim/cases/case_a/outputs/09_final_run/report.pdf",
                "name": "report.pdf",
                "ext": ".pdf",
                "size_bytes": 180382,
                "full_sha256": "a" * 64,
                "content_hash": "a" * 64,
                "mtime_ns": 1000,
            },
            {
                "id": "old-run",
                "rel_path": "Research/Sample Study/sim/cases/case_a/outputs/06_pilot_run/fig2.png",
                "name": "fig2.png",
                "ext": ".png",
                "size_bytes": 50000,
                "full_sha256": "b" * 64,
                "content_hash": "b" * 64,
                "mtime_ns": 1000,
            },
            {
                "id": "new-run",
                "rel_path": "Research/Sample Study/sim/cases/case_a/outputs/09_final_run/fig2.png",
                "name": "fig2.png",
                "ext": ".png",
                "size_bytes": 55000,
                "full_sha256": "c" * 64,
                "content_hash": "c" * 64,
                "mtime_ns": 2000,
            },
            {
                "id": "v02",
                "rel_path": "Research/SamplePartner/report_v02.pdf",
                "name": "report_v02.pdf",
                "ext": ".pdf",
                "size_bytes": 20000,
                "full_sha256": "d" * 64,
                "content_hash": "d" * 64,
                "mtime_ns": 1000,
            },
            {
                "id": "v05",
                "rel_path": "Research/SamplePartner/report_v05.pdf",
                "name": "report_v05.pdf",
                "ext": ".pdf",
                "size_bytes": 25000,
                "full_sha256": "e" * 64,
                "content_hash": "e" * 64,
                "mtime_ns": 3000,
            },
        ]
        promoted, shadowed = _detect_root_promoted_files(rows)  # type: ignore[arg-type]
        self.assertIn("root-pdf", promoted)
        self.assertIn("deep-pdf", shadowed)

        sup_runs = _detect_superseded_numbered_runs(rows)  # type: ignore[arg-type]
        self.assertIn("old-run", sup_runs)
        self.assertNotIn("new-run", sup_runs)

        sup_vers = _detect_superseded_version_stems(rows)  # type: ignore[arg-type]
        self.assertIn("v02", sup_vers)
        self.assertNotIn("v05", sup_vers)

        self.assertTrue(
            _is_flagged_by_conversation_rejection(
                "fig7_contrast.png",
                "Research/Sample Study/outputs/06_pilot_run/fig7_contrast.png",
                {"fig7"},
                {"06_pilot_run"},
                set(),
            )
        )

    # -----------------------------------------------------------------------
    # 3b. Human-AI Collaborative Deliverable Graph (Isolated Generic Fixtures)
    # -----------------------------------------------------------------------

    @staticmethod
    def _create_generic_graph_db(td: str) -> tuple[sqlite3.Connection, datetime]:
        db_path = Path(td) / "deliverable_graph.db"
        init_db(db_path)
        conn = get_connection(db_path)
        ensure_migrations(conn)
        now_dt = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "INSERT INTO workspaces (id, label, root_path, kind, domain, created_at) VALUES ('ws-demo', 'Demo', '/tmp/demo', 'corpus', 'research', ?);",
            (now_iso,),
        )
        conn.execute(
            "INSERT INTO projects (id, workspace_id, name, short_label, domain, created_at, updated_at) VALUES ('proj-alpha', 'ws-demo', 'Alpha Study', 'Alpha', 'research', ?, ?);",
            (now_iso, now_iso),
        )
        conn.execute(
            "INSERT INTO project_paths (project_id, workspace_id, rel_path, path_role) VALUES ('proj-alpha', 'ws-demo', 'Projects/Alpha', 'primary');"
        )
        conn.commit()
        return conn, now_dt

    @staticmethod
    def _insert_generic_file(
        conn: sqlite3.Connection,
        *,
        fid: str,
        name: str,
        rel_path: str,
        ext: str,
        mtime_iso: str,
        mtime_ns: int,
        sha: str = "",
        verify_weight: float = 0.85,
        is_canonical: int = 1,
        is_regenerable: int = 0,
        verification_tier: str = "canonical",
        deliverable_role: str = "core_deliverable",
        review_state: str = "unreviewed",
        adoption_state: str = "adopted",
        metadata_json: str = "{}",
    ) -> None:
        parent_dir = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
        hval = sha or f"{fid}{'a' * max(0, 24 - len(fid))}"
        conn.execute(
            """
            INSERT INTO files (
                id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                is_excluded, one_line_abstract, extracted_text_preview, metadata_json,
                indexed_at, origin, review_state, version_state, adoption_state, deliverable_role
            ) VALUES (
                ?, 'ws-demo', 'proj-alpha', ?, ?, ?, ?, ?,
                96000, ?, ?, ?, ?, 'doc', 'doc', ?, ?, ?, ?,
                0, '', '', ?, '2026-12-31T00:00:00Z', 'human', ?, 'current', ?, ?
            );
            """,
            (
                fid,
                rel_path,
                f"/tmp/demo/{rel_path}",
                parent_dir,
                name,
                ext,
                mtime_ns,
                mtime_iso,
                hval,
                hval,
                verification_tier,
                verify_weight,
                is_canonical,
                is_regenerable,
                metadata_json,
                review_state,
                adoption_state,
                deliverable_role,
            ),
        )

    def test_entry_backed_pinning_authority_blending_and_archive_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                self._insert_generic_file(
                    conn,
                    fid="f-human-rep",
                    name="synthesis_report.pdf",
                    rel_path="Projects/Alpha/synthesis/synthesis_report.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-30T09:00:00Z",
                    mtime_ns=1_798_621_200_000_000_000,
                    verify_weight=0.78,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-agent-rep",
                    name="benchmark_brief.pdf",
                    rel_path="Projects/Alpha/brief/benchmark_brief.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-20T09:00:00Z",
                    mtime_ns=1_797_757_200_000_000_000,
                    verify_weight=0.76,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-auto-ver-rep",
                    name="verified_protocol.pdf",
                    rel_path="Projects/Alpha/protocol/verified_protocol.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-10T09:00:00Z",
                    mtime_ns=1_796_893_200_000_000_000,
                    verify_weight=0.75,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-archived-deck",
                    name="archived_milestone.pptx",
                    rel_path="Projects/Alpha/old_stream/archived_milestone.pptx",
                    ext=".pptx",
                    mtime_iso="2026-12-31T08:00:00Z",
                    mtime_ns=1_798_704_000_000_000_000,
                    verify_weight=0.96,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-junk-svg",
                    name="01_cover.svg",
                    rel_path="Projects/Alpha/slides/01_cover.svg",
                    ext=".svg",
                    mtime_iso="2026-12-31T09:00:00Z",
                    mtime_ns=1_798_707_600_000_000_000,
                    verify_weight=0.99,
                    deliverable_role="ai_process_junk",
                )
                self._insert_generic_file(
                    conn,
                    fid="f-regen-plot",
                    name="temp_preview.png",
                    rel_path="Projects/Alpha/plots/temp_preview.png",
                    ext=".png",
                    mtime_iso="2026-12-31T09:00:00Z",
                    mtime_ns=1_798_707_600_000_000_000,
                    verify_weight=0.99,
                    is_regenerable=1,
                    verification_tier="regenerable",
                )
                conn.execute(
                    """
                    INSERT INTO project_entries (
                        id, project_id, entry_key, title, origin, is_pinned, is_verified, is_archived,
                        representative_file_id, member_file_ids_json, human_note, created_at, updated_at
                    ) VALUES
                      ('ent-human', 'proj-alpha', 'ws:synthesis', 'Core Synthesis Report', 'human', 1, 1, 0, 'f-human-rep', '["f-human-rep"]', 'Human pinned primary outcome', ?, ?),
                      ('ent-agent', 'proj-alpha', 'ws:brief', 'Agent Curated Brief', 'agent', 1, 0, 0, 'f-agent-rep', '["f-agent-rep"]', 'Agent suggested deliverable', ?, ?),
                      ('ent-ver', 'proj-alpha', 'ws:protocol', 'Verified Protocol', 'auto', 0, 1, 0, 'f-auto-ver-rep', '["f-auto-ver-rep"]', '', ?, ?),
                      ('ent-arch', 'proj-alpha', 'ws:old_stream', 'Archived Stream', 'human', 0, 0, 1, 'f-archived-deck', '["f-archived-deck"]', '', ?, ?),
                      ('ent-junk', 'proj-alpha', 'ws:slides', 'Pinned Junk Guard', 'human', 1, 1, 0, 'f-junk-svg', '["f-junk-svg","f-regen-plot"]', '', ?, ?);
                    """,
                    (now_iso, now_iso, now_iso, now_iso, now_iso, now_iso, now_iso, now_iso, now_iso, now_iso),
                )
                conn.commit()

                # Blended mode: human > agent > verified_entry, zero archived/junk/regenerable leaks
                krs, mode = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    now_utc=now_dt,
                )
                fids = [it["file_id"] for it in krs]
                self.assertEqual(fids, ["f-human-rep", "f-agent-rep", "f-auto-ver-rep"])
                self.assertEqual([it["authority_layer"] for it in krs], ["human", "agent", "verified_entry"])
                self.assertEqual(krs[0]["evidence_tier"], "confirmed")
                self.assertEqual(krs[1]["evidence_tier"], "provenance_backed")
                self.assertEqual(krs[0]["entry_id"], "ent-human")
                self.assertEqual(krs[0]["entry_title"], "Core Synthesis Report")
                self.assertEqual(mode, "evidence_candidates")
                self.assertNotIn("f-archived-deck", fids)
                self.assertNotIn("f-junk-svg", fids)
                self.assertNotIn("f-regen-plot", fids)

                # Explicit confirmed_only=True returns strictly Layer-0 confirmed items
                krs_strict, mode_strict = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    confirmed_only=True,
                    now_utc=now_dt,
                )
                self.assertEqual(mode_strict, "confirmed_only")
                self.assertEqual([it["file_id"] for it in krs_strict], ["f-human-rep"])

                # resolve_project_hero reflects the human-pinned entry immediately
                hero = resolve_project_hero(conn, "proj-alpha", now_utc=now_dt)
                self.assertIsNotNone(hero)
                assert hero is not None
                self.assertEqual(hero["hero_file_id"], "f-human-rep")
                self.assertEqual(hero["entry_id"], "ent-human")
                self.assertEqual(hero["date_ymd"], "2026-12-30")
                self.assertTrue(hero["is_recent_7d"])
            finally:
                conn.close()

    def test_file_decisions_pin_non_destructive_hide_and_reconcile_survival(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                self._insert_generic_file(
                    conn,
                    fid="f-hide",
                    name="routine_notes.pdf",
                    rel_path="Projects/Alpha/routine_notes.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-30T10:00:00Z",
                    mtime_ns=1_798_624_800_000_000_000,
                    verify_weight=0.95,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-reject",
                    name="bad_export.pdf",
                    rel_path="Projects/Alpha/bad_export.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-30T10:00:00Z",
                    mtime_ns=1_798_624_800_000_000_000,
                    verify_weight=0.95,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-pin",
                    name="approved_summary.pdf",
                    rel_path="Projects/Alpha/approved_summary.pdf",
                    ext=".pdf",
                    mtime_iso="2026-11-01T10:00:00Z",
                    mtime_ns=1_793_527_200_000_000_000,
                    verify_weight=0.70,
                )
                # Persist decisions: non-destructive hide, human reject overriding agent pin, and explicit pin
                conn.execute(
                    """
                    INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
                    VALUES
                      ('f-hide', 'unreviewed', 'hidden_from_kr', 'Keep searchable, hide from KR', ?, 'user'),
                      ('f-reject', 'approved', 'published', 'Agent nominated', ?, 'agent'),
                      ('f-reject', 'rejected', 'rejected_noise', 'Human rejected noise', ?, 'user'),
                      ('f-pin', 'approved', 'published', 'Pinned key deliverable', ?, 'user');
                    """,
                    (now_iso, now_iso, now_iso, now_iso),
                )
                conn.commit()

                # Simulate full reconcile resetting `files` heuristic columns while `file_decisions` persists
                conn.execute(
                    "UPDATE files SET review_state = 'unreviewed', adoption_state = 'adopted', is_canonical = 1;"
                )
                conn.commit()

                krs, mode = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    now_utc=now_dt,
                )
                fids = [it["file_id"] for it in krs]
                self.assertEqual(fids, ["f-pin"])
                self.assertEqual(mode, "confirmed_only")
                self.assertNotIn("f-hide", fids)
                self.assertNotIn("f-reject", fids)
                # Non-destructive hidden file remains canonical in `files`
                row_hide = conn.execute("SELECT is_canonical FROM files WHERE id = 'f-hide';").fetchone()
                self.assertEqual(int(row_hide["is_canonical"]), 1)

                hero = resolve_project_hero(conn, "proj-alpha", now_utc=now_dt)
                self.assertIsNotNone(hero)
                assert hero is not None
                self.assertEqual(hero["hero_file_id"], "f-pin")
            finally:
                conn.close()

    def test_duplicate_collapse_cjk_versions_and_recency_surfacing(self) -> None:
        # Unit check CJK >=2 revision supersession & normalized stem family
        cjk_rows = [
            {"id": "cjk-1", "name": "汇报1.pptx", "ext": ".pptx", "mtime_ns": 1000},
            {"id": "cjk-2", "name": "汇报2.pptx", "ext": ".pptx", "mtime_ns": 2000},
            {"id": "cjk-v1", "name": "方案_v1.pdf", "ext": ".pdf", "mtime_ns": 1000},
            {"id": "cjk-v2", "name": "方案_v2.pdf", "ext": ".pdf", "mtime_ns": 2000},
            {"id": "fig-1", "name": "图1.png", "ext": ".png", "mtime_ns": 1000},
            {"id": "fig-2", "name": "图2.png", "ext": ".png", "mtime_ns": 2000},
        ]
        sup = _detect_superseded_version_stems(cjk_rows)  # type: ignore[arg-type]
        self.assertIn("cjk-1", sup)
        self.assertNotIn("cjk-2", sup)
        self.assertIn("cjk-v1", sup)
        self.assertNotIn("cjk-v2", sup)
        # Distinct structural figure numbers must NEVER collapse
        self.assertNotIn("fig-1", sup)
        self.assertNotIn("fig-2", sup)

        self.assertEqual(
            normalize_deliverable_stem_family("sample_report_v02.pdf", ".pdf"),
            normalize_deliverable_stem_family("sample_report_v02.pptx", ".pptx"),
        )

        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                # Drop project_entries to also verify graceful behavior when table does not exist
                conn.execute("DROP TABLE IF EXISTS project_entries;")
                conn.commit()

                # Same SHA copy across dirs
                dup_sha = "b" * 64
                self._insert_generic_file(
                    conn,
                    fid="f-sha-1",
                    name="manual_copy_a.pdf",
                    rel_path="Projects/Alpha/manual_copy_a.pdf",
                    ext=".pdf",
                    mtime_iso="2026-06-01T10:00:00Z",
                    mtime_ns=1_780_308_000_000_000_000,
                    sha=dup_sha,
                    verify_weight=0.80,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-sha-2",
                    name="manual_copy_b.pdf",
                    rel_path="Projects/Alpha/sub/manual_copy_b.pdf",
                    ext=".pdf",
                    mtime_iso="2026-06-01T10:00:00Z",
                    mtime_ns=1_780_308_000_000_000_000,
                    sha=dup_sha,
                    verify_weight=0.80,
                )
                # Cross-format pair (.pdf + .pptx of same deliverable)
                self._insert_generic_file(
                    conn,
                    fid="f-xform-pdf",
                    name="quarterly_report_v03.pdf",
                    rel_path="Projects/Alpha/reports/quarterly_report_v03.pdf",
                    ext=".pdf",
                    mtime_iso="2026-10-15T10:00:00Z",
                    mtime_ns=1_792_058_400_000_000_000,
                    verify_weight=0.85,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-xform-pptx",
                    name="quarterly_report_v03.pptx",
                    rel_path="Projects/Alpha/reports/quarterly_report_v03.pptx",
                    ext=".pptx",
                    mtime_iso="2026-10-15T10:00:05Z",
                    mtime_ns=1_792_058_405_000_000_000,
                    verify_weight=0.85,
                )
                # Same-dir prefix-variant interactive HTML pair
                self._insert_generic_file(
                    conn,
                    fid="f-html-base",
                    name="profile_viewer.html",
                    rel_path="Projects/Alpha/web/profile_viewer.html",
                    ext=".html",
                    mtime_iso="2026-08-20T10:00:00Z",
                    mtime_ns=1_787_220_000_000_000_000,
                    verify_weight=0.82,
                )
                self._insert_generic_file(
                    conn,
                    fid="f-html-ref",
                    name="profile_viewer_calibrated.html",
                    rel_path="Projects/Alpha/web/profile_viewer_calibrated.html",
                    ext=".html",
                    mtime_iso="2026-08-20T11:00:00Z",
                    mtime_ns=1_787_223_600_000_000_000,
                    verify_weight=0.82,
                )
                # Brand-new 1-day-old deliverable (must surface #1 with exact temporal + deterministic entry linkage!)
                self._insert_generic_file(
                    conn,
                    fid="f-recent-new",
                    name="instrument_guide_2026.pdf",
                    rel_path="Projects/Alpha/guides/instrument_guide_2026.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-30T12:00:00Z",
                    mtime_ns=1_798_632_000_000_000_000,
                    verify_weight=0.85,
                )
                conn.commit()

                krs, _ = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    now_utc=now_dt,
                )
                fids = [it["file_id"] for it in krs]
                # Recent deliverable surfaces cleanly with exact temporal + entry metadata
                self.assertIn("f-recent-new", fids)
                rec_item = next(it for it in krs if it["file_id"] == "f-recent-new")
                self.assertEqual(rec_item["date_ymd"], "2026-12-30")
                self.assertEqual(rec_item["days_ago"], 1.0)
                self.assertTrue(rec_item["is_recent_7d"])
                self.assertTrue(str(rec_item["entry_id"]).startswith("ent-"))
                self.assertEqual(rec_item["entry_title"], "guides")

                # Zero duplicate slots across SHA, cross-format, and same-dir prefix variants
                self.assertFalse("f-sha-1" in fids and "f-sha-2" in fids)
                self.assertFalse("f-xform-pdf" in fids and "f-xform-pptx" in fids)
                self.assertFalse("f-html-base" in fids and "f-html-ref" in fids)
                self.assertEqual(len(fids), 4)
                xform_item = next(it for it in krs if it["file_id"] in ("f-xform-pdf", "f-xform-pptx"))
                self.assertGreaterEqual(int(xform_item["collapsed_duplicates"]), 1)
            finally:
                conn.close()

    def test_general_software_repo_key_results_and_runtime_noise_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                conn.execute(
                    "INSERT INTO projects (id, workspace_id, name, short_label, domain, created_at, updated_at) VALUES ('proj-sw', 'ws-demo', 'Sample App', 'SampleApp', 'general', ?, ?);",
                    (now_iso, now_iso),
                )
                conn.execute(
                    "INSERT INTO project_paths (project_id, workspace_id, rel_path, path_role) VALUES ('proj-sw', 'ws-demo', '', 'primary');"
                )

                def add_sw_file(
                    fid: str,
                    name: str,
                    rel: str,
                    ext: str,
                    *,
                    vw: float = 0.85,
                    mtime_iso: str = "2026-12-28T10:00:00Z",
                    is_canonical: int = 1,
                    tier: str = "canonical",
                    arch: str = "doc",
                ) -> None:
                    pdir = rel.rsplit("/", 1)[0] if "/" in rel else ""
                    hval = f"{fid}{'c' * max(0, 24 - len(fid))}"
                    conn.execute(
                        """
                        INSERT INTO files (
                            id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                            size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                            modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                            is_excluded, one_line_abstract, extracted_text_preview, metadata_json,
                            indexed_at, origin, review_state, version_state, adoption_state, deliverable_role
                        ) VALUES (
                            ?, 'ws-demo', 'proj-sw', ?, ?, ?, ?, ?,
                            24000, 1798452000000000000, ?, ?, ?, ?, 'doc', ?, ?, ?, 0,
                            0, '', '', '{}', ?, 'human', 'unreviewed', 'current', 'adopted', 'workspace_guide'
                        );
                        """,
                        (fid, rel, f"/tmp/demo/{rel}", pdir, name, ext, mtime_iso, hval, hval, arch, tier, vw, is_canonical, now_iso),
                    )

                add_sw_file("sw-readme", "README.md", "README.md", ".md", vw=0.90)
                add_sw_file("sw-arch", "ARCHITECTURE.md", "ARCHITECTURE.md", ".md", vw=0.90)
                add_sw_file("sw-backup-doc", "BACKUP_AND_RESTORE.md", "BACKUP_AND_RESTORE.md", ".md", vw=0.45, is_canonical=0, tier="ai_draft", arch="ai_dump")
                add_sw_file("sw-doc", "deployment_guide.md", "docs/deployment_guide.md", ".md", vw=0.45, is_canonical=0, tier="ai_draft", arch="ai_dump")
                add_sw_file("sw-src-readme-zh", "README.zh.md", "sources/upstream-kit/README.zh.md", ".md", vw=0.90)
                add_sw_file("sw-src-brand", "BRAND_GUIDELINES.md", "sources/upstream-kit/BRAND_GUIDELINES.md", ".md", vw=0.90)
                add_sw_file("sw-src-brand-zh", "BRAND_GUIDELINES.zh.md", "sources/upstream-kit/BRAND_GUIDELINES.zh.md", ".md", vw=0.90)
                add_sw_file("sw-sub-readme", "README.md", "packages/core/README.md", ".md", vw=0.85)
                add_sw_file("sw-log-png", "crash_dump.png", "logs/crash_dump.png", ".png", vw=0.99, mtime_iso="2026-12-30T12:00:00Z")
                add_sw_file("sw-bak-md", "old_readme.md", "backups/old_readme.md", ".md", vw=0.99, mtime_iso="2026-12-30T12:00:00Z")
                add_sw_file("sw-stg-pdf", "bundle.pdf", "staging/bundle.pdf", ".pdf", vw=0.99, mtime_iso="2026-12-30T12:00:00Z")
                add_sw_file("sw-unp-html", "index.html", "win-unpacked/index.html", ".html", vw=0.99, mtime_iso="2026-12-30T12:00:00Z")
                add_sw_file("sw-dist-html", "index.html", "dist/index.html", ".html", vw=0.99, mtime_iso="2026-12-30T12:00:00Z")
                add_sw_file("sw-sec", "SECURITY.md", "SECURITY.md", ".md", vw=0.95)
                conn.commit()

                krs, mode = compute_authoritative_key_results(
                    conn,
                    project_id="proj-sw",
                    scope_pids=["proj-sw"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-sw"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    now_utc=now_dt,
                )
                self.assertEqual(mode, "evidence_candidates")
                fids = [it["file_id"] for it in krs]
                # Repo-root docs + top-level docs/*.md strictly outrank nested sources/*
                self.assertEqual(set(fids[:4]), {"sw-readme", "sw-arch", "sw-backup-doc", "sw-doc"})
                # Locale dot-suffix duplicates collapse cleanly (never both BRAND_GUIDELINES.md + .zh.md or README.zh.md)
                self.assertNotIn("sw-src-readme-zh", fids)
                self.assertFalse("sw-src-brand" in fids and "sw-src-brand-zh" in fids)
                for blocked in ("sw-log-png", "sw-bak-md", "sw-stg-pdf", "sw-unp-html", "sw-dist-html", "sw-sec", "sw-sub-readme"):
                    self.assertNotIn(blocked, fids)
                doc_item = next(it for it in krs if it["file_id"] == "sw-doc")
                self.assertEqual(doc_item["entry_title"], "docs")
                self.assertEqual(doc_item["preview_kind"], "prose_doc")
                self.assertEqual(doc_item["date_ymd"], "2026-12-28")
                self.assertTrue(doc_item["is_recent_7d"])
            finally:
                conn.close()

    def test_recent_registered_webapp_and_simulation_figure_surfacing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                self._insert_generic_file(
                    conn,
                    fid="f-thesis",
                    name="main_thesis.pdf",
                    rel_path="Projects/Alpha/writing/main_thesis.pdf",
                    ext=".pdf",
                    mtime_iso="2026-11-15T10:00:00Z",
                    mtime_ns=1_794_736_800_000_000_000,
                    verify_weight=0.98,
                    deliverable_role="submitted_final",
                    adoption_state="submitted",
                    review_state="verified",
                )
                # Recent <=14d interactive simulation visualizer registered in web_apps (despite is_regenerable=1)
                conn.execute(
                    """
                    INSERT INTO files (
                        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                        size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                        modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                        is_excluded, one_line_abstract, extracted_text_preview, metadata_json,
                        indexed_at, origin, review_state, version_state, adoption_state, deliverable_role
                    ) VALUES (
                        'f-sim-html', 'ws-demo', 'proj-alpha',
                        'Projects/Alpha/sim/06_run/outputs/stage2_visualizer.html',
                        '/tmp/demo/Projects/Alpha/sim/06_run/outputs/stage2_visualizer.html',
                        'Projects/Alpha/sim/06_run/outputs', 'stage2_visualizer.html', '.html',
                        65000, 1798624800000000000, '2026-12-30T10:00:00Z',
                        'aaaaaaaaaaaaaaaaaaaaaaaa', 'aaaaaaaaaaaaaaaaaaaaaaaa',
                        'interactive_showcase', 'doc', 'regenerable', 0.35, 0, 1,
                        0, '', '', '{}', ?, 'simulation', 'unreviewed', 'current', 'proposed', 'raw_simulation'
                    );
                    """,
                    (now_iso,),
                )
                conn.execute(
                    """
                    INSERT INTO web_apps (id, file_id, abs_path, rel_path, name, title, project_id, is_missing, indexed_at)
                    VALUES ('wa-sim-1', NULL, '/tmp/demo/stage2_visualizer.html', 'Projects/Alpha/sim/06_run/outputs/stage2_visualizer.html',
                            'stage2_visualizer.html', 'Stage 2 Visualizer', 'proj-alpha', 0, ?);
                    """,
                    (now_iso,),
                )
                # Recent <=14d preview animation / temp noise must STAY BLOCKED
                conn.execute(
                    """
                    INSERT INTO files (
                        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                        size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                        modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                        is_excluded, one_line_abstract, extracted_text_preview, metadata_json,
                        indexed_at, origin, review_state, version_state, adoption_state, deliverable_role
                    ) VALUES (
                        'f-sim-noise', 'ws-demo', 'proj-alpha',
                        'Projects/Alpha/sim/06_run/outputs/preview_anim1_t_4h.png',
                        '/tmp/demo/Projects/Alpha/sim/06_run/outputs/preview_anim1_t_4h.png',
                        'Projects/Alpha/sim/06_run/outputs', 'preview_anim1_t_4h.png', '.png',
                        55000, 1798624800000000000, '2026-12-30T10:00:00Z',
                        'bbbbbbbbbbbbbbbbbbbbbbbb', 'bbbbbbbbbbbbbbbbbbbbbbbb',
                        'figure', 'media', 'regenerable', 0.30, 0, 1,
                        0, '', '', '{}', ?, 'simulation', 'unreviewed', 'current', 'proposed', 'raw_simulation'
                    );
                    """,
                    (now_iso,),
                )
                conn.commit()

                krs, _ = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map={},
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=4,
                    now_utc=now_dt,
                )
                fids = [it["file_id"] for it in krs]
                self.assertEqual(fids, ["f-thesis", "f-sim-html"])
                self.assertNotIn("f-sim-noise", fids)
                sim_kr = krs[1]
                self.assertEqual(sim_kr["evidence_tier"], "provenance_backed")
                self.assertEqual(sim_kr["date_ymd"], "2026-12-30")
                self.assertTrue(sim_kr["is_recent_7d"])
            finally:
                conn.close()

    def test_cross_project_isolation_with_unscoped_user_decision_map(self) -> None:
        """SEV-0 regression test: unscoped foreign `user_decision_map` or `file_decisions` MUST NEVER leak across projects."""
        with tempfile.TemporaryDirectory() as td:
            conn, now_dt = self._create_generic_graph_db(td)
            try:
                now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                conn.execute(
                    "INSERT INTO projects (id, workspace_id, name, short_label, domain, created_at, updated_at) VALUES ('proj-beta', 'ws-demo', 'Beta Study', 'Beta', 'research', ?, ?);",
                    (now_iso, now_iso),
                )
                self._insert_generic_file(
                    conn,
                    fid="f-alpha-own",
                    name="alpha_report.pdf",
                    rel_path="Projects/Alpha/alpha_report.pdf",
                    ext=".pdf",
                    mtime_iso="2026-12-29T10:00:00Z",
                    mtime_ns=1_798_538_400_000_000_000,
                    verify_weight=0.85,
                )
                # Insert a pinned file belonging strictly to `proj-beta`
                conn.execute(
                    """
                    INSERT INTO files (
                        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                        size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype,
                        modality, verification_tier, verify_weight, is_canonical, is_regenerable,
                        is_excluded, one_line_abstract, extracted_text_preview, metadata_json,
                        indexed_at, origin, review_state, version_state, adoption_state, deliverable_role
                    ) VALUES (
                        'f-beta-pinned', 'ws-demo', 'proj-beta', 'Projects/Beta/beta_pinned_final.pdf',
                        '/tmp/demo/Projects/Beta/beta_pinned_final.pdf', 'Projects/Beta', 'beta_pinned_final.pdf', '.pdf',
                        120000, 1798624800000000000, '2026-12-30T10:00:00Z',
                        'cccccccccccccccccccccccc', 'cccccccccccccccccccccccc', 'doc', 'doc',
                        'human_verified', 0.99, 1, 0, 0, '', '', '{}', ?, 'human', 'verified', 'current', 'submitted', 'submitted_final'
                    );
                    """,
                    (now_iso,),
                )
                conn.execute(
                    """
                    INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
                    VALUES ('f-beta-pinned', 'verified', 'submitted', 'Pinned for Beta only', ?, 'user');
                    """,
                    (now_iso,),
                )
                conn.commit()

                # Intentionally pass an UNSCOPED caller `user_decision_map` containing `proj-beta`'s pinned file!
                unscoped_decisions = {
                    "f-beta-pinned": {
                        "review_state": "verified",
                        "adoption_state": "submitted",
                        "note": "Pinned for Beta only",
                        "source": "user",
                    }
                }
                krs_alpha, _ = compute_authoritative_key_results(
                    conn,
                    project_id="proj-alpha",
                    scope_pids=["proj-alpha"],
                    scope_sql="project_id IN (?)",
                    scope_params=["proj-alpha"],
                    branches_out=[],
                    user_decision_map=unscoped_decisions,
                    media_id_by_fid={},
                    slide_cnt_by_fid={},
                    max_results=5,
                    now_utc=now_dt,
                )
                alpha_fids = [it["file_id"] for it in krs_alpha]
                self.assertEqual(alpha_fids, ["f-alpha-own"])
                self.assertNotIn("f-beta-pinned", alpha_fids)

                hero_alpha = resolve_project_hero(conn, "proj-alpha", now_utc=now_dt)
                self.assertIsNotNone(hero_alpha)
                assert hero_alpha is not None
                self.assertEqual(hero_alpha["hero_file_id"], "f-alpha-own")
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 4. Live-Corpus End-to-End Invariants Across Indexed Research Projects
    # -----------------------------------------------------------------------

    @unittest.skipUnless(DEFAULT_DB_PATH.exists(), "Live Research Atlas DB not present")
    def test_live_research_projects_authoritative_invariants(self) -> None:
        _STRUCTURE_BASE_CACHE.clear()
        conn = get_connection(DEFAULT_DB_PATH)
        try:
            proj_ids = [
                str(r[0])
                for r in conn.execute("SELECT id FROM projects WHERE domain='research' ORDER BY id;").fetchall()
            ]
            if not proj_ids:
                self.skipTest("No indexed research projects in live DB")

            try:
                from fastapi.testclient import TestClient

                client: TestClient | None = TestClient(create_app(db_path=DEFAULT_DB_PATH, enable_watcher=False))
            except Exception:
                client = None

            # Invariant A: Zero heuristic-forged review_state='verified' rows lacking user/submission backing
            user_verified_fids = {
                str(r[0])
                for r in conn.execute(
                    "SELECT file_id FROM file_decisions WHERE COALESCE(source,'user')='user' AND review_state='verified';"
                ).fetchall()
            }
            forged = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, name, project_id, adoption_state, deliverable_role
                    FROM files
                    WHERE is_excluded = 0
                      AND (review_state = 'verified' OR verification_tier = 'human_verified')
                      AND COALESCE(adoption_state, '') NOT IN ('submitted', 'published')
                      AND COALESCE(deliverable_role, '') != 'submitted_final';
                    """
                ).fetchall()
                if str(r["id"]) not in user_verified_fids
            ]
            self.assertEqual(forged, [], f"Found heuristic-forged verified rows: {forged[:5]}")

            # Invariant B: Sweep ALL indexed research projects for zero clutter, zero duplicates, zero CSV scribbles
            bad_name_re = re.compile(r"(?:^copy\s+of\s+|sync-conflict|^1\.(?:docx|pptx)$|副本)", re.IGNORECASE)
            ext_paper_re = re.compile(r"(?:nature|natcommun|science)_(?:19|20)\d{2}\.pdf$", re.IGNORECASE)

            for pid in proj_ids:
                data = (
                    client.get(f"/api/projects/{pid}/structure").json()
                    if client is not None
                    else query_project_structure(conn, pid)
                )
                self.assertIsNotNone(data, f"Structure endpoint returned None for {pid}")
                assert data is not None
                mode = data.get("key_results_mode")
                krs = data.get("key_results")
                self.assertIn(mode, ("confirmed_only", "evidence_candidates"))
                self.assertIsInstance(krs, list)
                self.assertLessEqual(len(krs), 5)

                child_ids = [
                    str(cr[0])
                    for cr in conn.execute("SELECT id FROM projects WHERE parent_id = ?;", (pid,)).fetchall()
                ]
                allowed_scope_pids = {pid, *child_ids}
                seen_fids: set[str] = set()
                seen_names: set[str] = set()
                for kr in krs:
                    fid = kr["file_id"]
                    nm = kr["name"]
                    rel = str(kr.get("rel_path") or "")
                    ext = str(kr.get("ext") or "").lower()
                    frow_pid = conn.execute("SELECT project_id FROM files WHERE id = ?;", (fid,)).fetchone()
                    self.assertIsNotNone(frow_pid, f"Key result file {fid} missing from files table in {pid}")
                    self.assertIn(
                        str(frow_pid["project_id"] or ""),
                        allowed_scope_pids,
                        f"Cross-project key result leak: {nm} (project={frow_pid['project_id']}) leaked into {pid}",
                    )
                    self.assertNotIn(fid, seen_fids, f"Duplicate file_id {fid} in {pid}")
                    self.assertNotIn(nm.lower(), seen_names, f"Duplicate filename {nm} in {pid}")
                    seen_fids.add(fid)
                    seen_names.add(nm.lower())

                    self.assertIn(ext, KEY_RESULT_VISUAL_EXTS, f"Non-visual extension {ext} ({nm}) in {pid}")
                    self.assertIsNone(bad_name_re.search(nm), f"Blocked copy/scratch file {nm} in {pid}")
                    self.assertNotIn("%20", rel, f"URL-encoded ghost path {rel} in {pid}")
                    self.assertTrue(kr.get("entry_id"), f"Missing entry_id on key result {nm} in {pid}")
                    self.assertTrue(kr.get("entry_title"), f"Missing entry_title on key result {nm} in {pid}")
                    self.assertIn("is_recent_7d", kr, f"Missing is_recent_7d on key result {nm} in {pid}")
                    if kr.get("mtime_iso"):
                        self.assertTrue(kr.get("date_ymd"), f"Missing date_ymd on key result {nm} in {pid}")
                    if mode == "confirmed_only":
                        self.assertEqual(kr["evidence_tier"], "confirmed", f"Unconfirmed leak {nm} in confirmed_only {pid}")
                    if pid not in ("reference-literature-library", "static-textbooks-library"):
                        self.assertIsNone(ext_paper_re.search(nm), f"External paper PDF {nm} leaked into {pid}")

                for br in data.get("branches") or []:
                    for fc in br.get("face_up_cards") or []:
                        fc_nm = str(fc.get("name") or "")
                        fc_rel = str(fc.get("rel_path") or "")
                        self.assertIsNone(bad_name_re.search(fc_nm), f"Blocked copy {fc_nm} in face_up_cards of {pid}")
                        self.assertNotIn("%20", fc_rel, f"Ghost %20 path {fc_rel} in face_up_cards of {pid}")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
