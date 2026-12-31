"""Automated regression tests for authoritative epistemic key-results & zero-scribble guarantees.

Covers:
  1. CSV curve sanity gates (rejecting catalog ID tables, non-monotonic & sawtooth scribbles).
  2. Taxonomy epistemic integrity (never forging heuristic review_state='verified'; Copy-of blocking).
  3. Deliverable evidence engine (root promotion, numbered-run & version supersession, rejection filtering).
  4. Full live-DB invariant sweep across indexed research projects via FastAPI TestClient (when live DB exists).
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from research_atlas.api import _STRUCTURE_BASE_CACHE, create_app, query_project_structure
from research_atlas.config import DEFAULT_DB_PATH
from research_atlas.deliverable_evidence import (
    KEY_RESULT_VISUAL_EXTS,
    _detect_root_promoted_files,
    _detect_superseded_numbered_runs,
    _detect_superseded_version_stems,
    _is_flagged_by_conversation_rejection,
    is_hard_blocked_key_result,
)
from research_atlas.schema import get_connection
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

                seen_fids: set[str] = set()
                seen_names: set[str] = set()
                for kr in krs:
                    fid = kr["file_id"]
                    nm = kr["name"]
                    rel = str(kr.get("rel_path") or "")
                    ext = str(kr.get("ext") or "").lower()
                    self.assertNotIn(fid, seen_fids, f"Duplicate file_id {fid} in {pid}")
                    self.assertNotIn(nm.lower(), seen_names, f"Duplicate filename {nm} in {pid}")
                    seen_fids.add(fid)
                    seen_names.add(nm.lower())

                    self.assertIn(ext, KEY_RESULT_VISUAL_EXTS, f"Non-visual extension {ext} ({nm}) in {pid}")
                    self.assertIsNone(bad_name_re.search(nm), f"Blocked copy/scratch file {nm} in {pid}")
                    self.assertNotIn("%20", rel, f"URL-encoded ghost path {rel} in {pid}")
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
