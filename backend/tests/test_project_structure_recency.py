"""Regression tests for project structure recency surfacing, deduplication, and Human-AI semantic entries.

100% generic & zero-PII fixtures covering:
1. Recent file promotion (including 202x-dated filenames unaffected by literal `%20` ghost-path guard).
2. Full temporal metadata (`mtime_iso`, `date_ymd`, `days_ago`, `is_recent_7d`) on all layers.
3. Umbrella project aggregation across child projects (files + sessions + entries + timeline).
4. Four global deduplication rules (cross-dir exact/hash/name, CJK numbered revision, AI junk demotion,
   duplicate session anchor collapse) + same-dir `.docx`/`.pdf` format pair collapse.
5. 15 real manuals + 20 AI-draft/regenerable files -> top 5 in `primary_items`, remaining 10 at front of `folded_items`.
6. `folded_is_versions` distinction between version chains vs distinct sibling / `qa_render` files.
7. Semantic `project_entries` clustering, noise isolation, entity stem fusion, chronological `activity_timeline[]`,
   3-tier authority (`human > agent > auto`), REST API CRUD/merge/reset/agent-prompt, and CLI `entries` subcommands.
"""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from research_atlas.api import (
    _STRUCTURE_BASE_CACHE,
    compute_doc_revision_family_key,
    create_app,
    invalidate_all_caches,
    query_project_detail,
    query_project_files,
    query_project_structure,
    record_file_decision,
)
from research_atlas.cli import main as cli_main
from research_atlas.project_entries import is_variant_stem_collapse, query_project_entries
from research_atlas.schema import get_connection, init_db


def _iso_ago(days: float, *, hours: float = 0.0) -> tuple[str, int]:
    dt = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp() * 1e9)


def _seed_workspace_and_project(
    conn: sqlite3.Connection,
    *,
    ws_id: str = "ws-test",
    project_id: str = "sample-lab-project",
    name: str = "Sample Lab Project",
    short_label: str = "Sample Lab",
    parent_id: str | None = None,
    project_roots: list[str] | None = None,
    domain: str = "research",
) -> None:
    now_iso, _ = _iso_ago(0)
    conn.execute(
        """
        INSERT OR IGNORE INTO workspaces (id, label, root_path, kind, domain, created_at)
        VALUES (?, ?, ?, 'corpus', ?, ?);
        """,
        (ws_id, "Test Workspace", "/tmp/test_workspace", domain, now_iso),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO projects (
            id, workspace_id, parent_id, name, short_label, summary, ownership, status, domain,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'own_primary', 'active', ?, ?, ?);
        """,
        (project_id, ws_id, parent_id, name, short_label, f"Summary for {name}", domain, now_iso, now_iso),
    )
    for idx, rp in enumerate(project_roots or []):
        conn.execute(
            """
            INSERT OR IGNORE INTO project_paths (project_id, workspace_id, rel_path, path_role, match_priority)
            VALUES (?, ?, ?, 'primary', ?);
            """,
            (project_id, ws_id, rp, 100 + idx),
        )
    conn.commit()


def _insert_file(
    conn: sqlite3.Connection,
    *,
    fid: str,
    project_id: str,
    rel_path: str,
    days_ago: float,
    hours_ago: float = 0.0,
    ws_id: str = "ws-test",
    size_bytes: int = 120_000,
    full_sha256: str | None = None,
    archetype: str = "reference_doc",
    modality: str = "doc",
    verification_tier: str = "canonical",
    verify_weight: float = 0.80,
    is_canonical: int = 1,
    is_regenerable: int = 0,
    origin: str | None = "human",
    review_state: str = "unreviewed",
    version_state: str = "current",
    adoption_state: str = "adopted",
    metadata_json: str = "{}",
    mtime_iso_override: str | None = None,
) -> None:
    iso, ns = _iso_ago(days_ago, hours=hours_ago)
    if mtime_iso_override:
        iso = mtime_iso_override
        ns = int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1e9)
    p = Path(rel_path)
    parent_dir = str(p.parent).replace("\\", "/")
    if parent_dir == ".":
        parent_dir = ""
    conn.execute(
        """
        INSERT INTO files (
            id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
            size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype, modality,
            verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded,
            one_line_abstract, extracted_text_preview, metadata_json, indexed_at,
            origin, review_state, version_state, adoption_state
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, '', ?, ?, ?, ?, ?, ?);
        """,
        (
            fid,
            ws_id,
            project_id,
            rel_path,
            f"/tmp/test_workspace/{rel_path}",
            parent_dir,
            p.name,
            p.suffix.lower(),
            size_bytes,
            ns,
            iso,
            full_sha256,
            full_sha256,
            archetype,
            modality,
            verification_tier,
            verify_weight,
            is_canonical,
            is_regenerable,
            f"Summary for {p.name}",
            metadata_json,
            iso,
            origin,
            review_state,
            version_state,
            adoption_state,
        ),
    )


def _insert_session_and_anchor(
    conn: sqlite3.Connection,
    *,
    conv_id: str,
    anchor_id: str,
    project_id: str,
    agent: str,
    title: str,
    summary: str,
    days_ago: float,
    hours_ago: float = 0.0,
    signal_score: float = 0.85,
    is_user_correction: int = 1,
    rollout_ordinal: int | None = 7,
) -> None:
    iso, _ = _iso_ago(days_ago, hours=hours_ago)
    conn.execute(
        """
        INSERT OR IGNORE INTO conversations (
            id, native_id, agent, project_id, domain, title, preview, cwd, source_path,
            deep_link_uri, created_at, last_modified_at, indexed_at
        ) VALUES (?, ?, ?, ?, 'research', ?, ?, '', '', ?, ?, ?, ?);
        """,
        (
            conv_id,
            conv_id,
            agent,
            project_id,
            title,
            summary,
            f"{agent}://session/{conv_id}",
            iso,
            iso,
            iso,
        ),
    )
    conn.execute(
        """
        INSERT INTO conversation_anchors (
            id, conversation_id, project_id, agent, domain, anchor_kind,
            rollout_ordinal, title, summary, excerpt, content_hash,
            is_duplicate_branch, signal_score, created_at, source_coord_kind, is_user_correction
        ) VALUES (?, ?, ?, ?, 'research', 'conclusion', ?, ?, ?, ?, ?, 0, ?, ?, 'rollout_ordinal', ?);
        """,
        (
            anchor_id,
            conv_id,
            project_id,
            agent,
            rollout_ordinal,
            title,
            summary,
            summary,
            f"hash-{anchor_id}",
            signal_score,
            iso,
            is_user_correction,
        ),
    )


class TestProjectStructureRecencyAndEntries(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.db_path = Path(self._td.name) / "atlas_test.db"
        init_db(self.db_path)
        _STRUCTURE_BASE_CACHE.clear()

    def tearDown(self) -> None:
        _STRUCTURE_BASE_CACHE.clear()
        try:
            self._td.cleanup()
        except OSError:
            import shutil

            shutil.rmtree(self._td.name, ignore_errors=True)

    # -----------------------------------------------------------------------
    # 1. Recency Surfacing, Promotion, Temporal Metadata & %20 Guard
    # -----------------------------------------------------------------------

    def test_recent_file_surfaced_promoted_and_all_layers_dated(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-recency",
                name="Sample Equipment & Notes",
                project_roots=["Workspace/manuals"],
            )
            # 1 day ago file whose filename includes "2026" (must NOT trip literal `%20` guard!)
            _insert_file(
                conn,
                fid="f-recent-guide",
                project_id="proj-recency",
                rel_path="Workspace/manuals/Device_Guide_20260201(1).pdf",
                days_ago=1,
                verify_weight=0.75,
            )
            # Literal `%20` ghost path must still be blocked from visible cards
            _insert_file(
                conn,
                fid="f-ghost-pct20",
                project_id="proj-recency",
                rel_path="Workspace/manuals/Ghost%20Folder/shadow.pdf",
                days_ago=0.5,
                verify_weight=0.95,
            )
            # 7 older high-priority docx manuscripts that would previously bury the 1-day-ago PDF
            for i in range(7):
                _insert_file(
                    conn,
                    fid=f"f-old-doc-{i}",
                    project_id="proj-recency",
                    rel_path=f"Workspace/manuals/Legacy_Procedure_{i}.docx",
                    days_ago=240 + i * 10,
                    archetype="manuscript",
                    verify_weight=0.95,
                )
            # Pair of numeric CSVs for a data suite
            csv_dir = Path(self._td.name) / "csv_suite"
            csv_dir.mkdir(parents=True, exist_ok=True)
            for idx in (1, 2):
                p_csv = csv_dir / f"ramp_{idx}.csv"
                p_csv.write_text("time_s,value\n0,1.0\n1,2.0\n2,3.1\n3,4.2\n4,5.4\n", encoding="utf-8")
                iso, ns = _iso_ago(20 + idx)
                conn.execute(
                    """
                    INSERT INTO files (
                        id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                        size_bytes, mtime_ns, mtime_iso, archetype, modality, verification_tier,
                        verify_weight, is_canonical, is_regenerable, is_excluded, one_line_abstract,
                        extracted_text_preview, metadata_json, indexed_at, origin, review_state,
                        version_state, adoption_state
                    ) VALUES (?, 'ws-test', 'proj-recency', ?, ?, 'Workspace/data', ?, '.csv',
                              64, ?, ?, 'raw_data', 'data', 'canonical', 0.7, 1, 0, 0, 'Curve', '', '{}', ?,
                              'human', 'unreviewed', 'current', 'adopted');
                    """,
                    (f"f-csv-{idx}", f"Workspace/data/ramp_{idx}.csv", str(p_csv), p_csv.name, ns, iso, iso),
                )
            _insert_session_and_anchor(
                conn,
                conv_id="codex:sess-1",
                anchor_id="anc-1",
                project_id="proj-recency",
                agent="codex",
                title="Review calibration protocol for sample chamber",
                summary="Confirmed thermocouple baseline calibration.",
                days_ago=3,
            )
            conn.commit()

            st = query_project_structure(conn, "proj-recency")
            self.assertIsNotNone(st)
            assert st is not None

            # Top-level `last_activity_at` & `recent_activity`
            self.assertTrue(st["last_activity_at"])
            ra = st["recent_activity"]
            self.assertEqual(ra["window_days"], 7)
            self.assertGreaterEqual(ra["recent_file_count"], 1)
            self.assertEqual(ra["recent_session_count"], 1)
            self.assertGreaterEqual(len(ra["latest_items"]), 2)

            # `latest_items` strictly sorted by mtime_iso DESC and puts 1-day-ago PDF at top (ghost `%20` excluded!)
            isos = [it["mtime_iso"] for it in ra["latest_items"] if it.get("mtime_iso")]
            self.assertEqual(isos, sorted(isos, reverse=True))
            self.assertEqual(ra["latest_items"][0]["file_id"], "f-recent-guide")
            self.assertTrue(ra["latest_items"][0]["is_recent_7d"])
            self.assertTrue(ra["latest_items"][0]["date_ymd"])
            self.assertIsNotNone(ra["latest_items"][0]["days_ago"])
            self.assertNotIn("f-ghost-pct20", [it.get("file_id") for it in ra["latest_items"]])

            # Promoted into docs branch visible top items (NOT buried in folded stack!)
            docs_br = next(b for b in st["branches"] if b["branch_id"] == "br-proj-recency-docs")
            vis_ids = [c["file_id"] for c in docs_br["face_up_cards"]]
            self.assertIn("f-recent-guide", vis_ids[:2])
            self.assertNotIn("f-ghost-pct20", vis_ids)

            # Every branch, visible item, folded item, key_result, key_session, data_suite has temporal metadata
            for br in st["branches"]:
                self.assertIn("latest_mtime_iso", br)
                self.assertIn("oldest_mtime_iso", br)
                self.assertIn("recent_count_7d", br)
                self.assertIn("recent_count_30d", br)
                self.assertIn("folded_is_versions", br)
                for c in [*br["face_up_cards"], *br["folded_items"]]:
                    self.assertIn("mtime_iso", c)
                    self.assertIn("date_ymd", c)
                    self.assertIn("days_ago", c)
                    self.assertIn("is_recent_7d", c)
                for stk in br["card_stacks"]:
                    for tc in stk["top_cards"]:
                        self.assertIn("mtime_iso", tc)
                        self.assertIn("date_ymd", tc)
                        self.assertIn("days_ago", tc)
                        self.assertIn("is_recent_7d", tc)
                for ds in br.get("data_suites") or []:
                    self.assertTrue(ds.get("mtime_iso"))
                    self.assertTrue(ds.get("date_ymd"))
                    self.assertIsNotNone(ds.get("days_ago"))
                    self.assertIn("is_recent_7d", ds)

            for kr in st["key_results"]:
                self.assertTrue(kr.get("mtime_iso"))
                self.assertTrue(kr.get("date_ymd"))
                self.assertIsNotNone(kr.get("days_ago"))
                self.assertIn("is_recent_7d", kr)

            for ks in st["key_sessions"]:
                self.assertTrue(ks.get("mtime_iso"))
                self.assertTrue(ks.get("date_ymd"))
                self.assertIsNotNone(ks.get("days_ago"))
                self.assertIn("is_recent_7d", ks)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 2. Umbrella Project Aggregation Across Child Projects
    # -----------------------------------------------------------------------

    def test_umbrella_project_aggregates_child_recent_files_and_sessions(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn, project_id="umb-root", name="Umbrella Program", short_label="Umbrella"
            )
            _seed_workspace_and_project(
                conn,
                project_id="umb-child-a",
                name="Child Subproject Alpha",
                short_label="Child Alpha",
                parent_id="umb-root",
                project_roots=["Workspace/alpha"],
            )
            _seed_workspace_and_project(
                conn,
                project_id="umb-child-b",
                name="Child Subproject Beta",
                short_label="Child Beta",
                parent_id="umb-root",
                project_roots=["Workspace/beta"],
            )
            _insert_file(
                conn,
                fid="f-umb-old",
                project_id="umb-child-a",
                rel_path="Workspace/alpha/old_summary.pdf",
                days_ago=90,
            )
            _insert_file(
                conn,
                fid="f-umb-new",
                project_id="umb-child-b",
                rel_path="Workspace/beta/fresh_solver_report.html",
                days_ago=0,
                hours_ago=6,
                archetype="interactive_showcase",
            )
            _insert_session_and_anchor(
                conn,
                conv_id="antigravity:umb-sess",
                anchor_id="anc-umb-1",
                project_id="umb-child-b",
                agent="antigravity",
                title="Validate solver convergence on child beta",
                summary="Checked steady-state flux balance.",
                days_ago=0,
                hours_ago=2,
            )
            conn.commit()

            st = query_project_structure(conn, "umb-root")
            self.assertIsNotNone(st)
            assert st is not None
            self.assertTrue(st["is_umbrella"])
            self.assertEqual(st["recent_activity"]["recent_file_count"], 1)
            self.assertEqual(st["recent_activity"]["recent_session_count"], 1)

            latest = st["recent_activity"]["latest_items"]
            self.assertEqual(latest[0]["kind"], "session")
            self.assertEqual(latest[0]["project_id"], "umb-child-b")
            self.assertEqual(latest[0]["project_label"], "Child Beta")
            self.assertEqual(latest[1]["file_id"], "f-umb-new")
            self.assertEqual(latest[1]["project_id"], "umb-child-b")
            self.assertEqual(latest[1]["branch_label"], "Child Beta")
            self.assertEqual(st["last_activity_at"], latest[0]["mtime_iso"])

            # Child Beta branch carries promoted recent file & recent_count_7d == 1
            beta_br = next(b for b in st["branches"] if b["subproject_id"] == "umb-child-b")
            self.assertEqual(beta_br["recent_count_7d"], 1)
            self.assertEqual(beta_br["face_up_cards"][0]["file_id"], "f-umb-new")

            # Timeline buckets include today's items from child beta
            buckets = {b["bucket"]: b for b in st["activity_timeline"]}
            self.assertTrue("today" in buckets or "yesterday" in buckets)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 3. Four Global Deduplication Rules (#285)
    # -----------------------------------------------------------------------

    def test_four_global_deduplication_rules(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-dedup",
                name="Deduplication Suite",
                project_roots=["Workspace/manuals"],
            )
            # Rule 1: Exact same-name across directories + exact sha256 duplicate under different name
            _insert_file(
                conn,
                fid="f-nas-root",
                project_id="proj-dedup",
                rel_path="共享存储说明.docx",
                days_ago=30,
                size_bytes=760_000,
                archetype="manuscript",
            )
            _insert_file(
                conn,
                fid="f-nas-sub",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/共享存储说明.docx",
                days_ago=31,
                size_bytes=670_000,
                archetype="manuscript",
            )
            shared_sha = "a" * 64
            _insert_file(
                conn,
                fid="f-sha-1",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/Protocol_Primary.pdf",
                days_ago=20,
                size_bytes=500_000,
                full_sha256=shared_sha,
            )
            _insert_file(
                conn,
                fid="f-sha-2",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/Protocol_Mirror.pdf",
                days_ago=21,
                size_bytes=500_000,
                full_sha256=shared_sha,
            )

            # Rule 2: CJK numbered revision collapse (`采购.xlsx` + `采购1.xlsx` + `采购总结.xlsx`)
            _insert_file(
                conn,
                fid="f-cjk-sum",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/采购总结.xlsx",
                days_ago=40,
                size_bytes=10_200,
                modality="data",
                archetype="spreadsheet",
            )
            _insert_file(
                conn,
                fid="f-cjk-v1",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/采购1.xlsx",
                days_ago=42,
                size_bytes=9_900,
                modality="data",
                archetype="spreadsheet",
            )
            _insert_file(
                conn,
                fid="f-cjk-v0",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/采购.xlsx",
                days_ago=43,
                size_bytes=10_100,
                modality="data",
                archetype="spreadsheet",
            )

            # Rule 3: AI intermediate junk (`01_cover.svg` x 3 copies across dirs) demoted behind real visuals
            _insert_file(
                conn,
                fid="f-real-fig",
                project_id="proj-dedup",
                rel_path="Workspace/manuals/publication_figures/fig1_result.png",
                days_ago=25,
                modality="media",
                archetype="figure",
                metadata_json='{"deliverable_role":"curated_figure"}',
            )
            for idx, sub in enumerate(("svg_final", "svg_output", "backup/run1")):
                _insert_file(
                    conn,
                    fid=f"f-ai-svg-{idx}",
                    project_id="proj-dedup",
                    rel_path=f"Workspace/manuals/deck/{sub}/01_cover.svg",
                    days_ago=5,
                    modality="media",
                    archetype="qa_render",
                    verification_tier="regenerable",
                    is_canonical=0,
                    is_regenerable=1,
                    origin="agent",
                    version_state="historical",
                    adoption_state="withdrawn",
                    metadata_json='{"deliverable_role":"ai_process_junk"}',
                )

            # Rule 4: Repeated identical-title Codex sub-call anchors + same conversation_id duplicate
            for idx in range(3):
                _insert_session_and_anchor(
                    conn,
                    conv_id=f"codex:dup-{idx}",
                    anchor_id=f"anc-dup-{idx}",
                    project_id="proj-dedup",
                    agent="codex",
                    title="Use the built-in image_gen tool to generate a raster diagram:",
                    summary="Generated diagram batch.",
                    days_ago=10,
                    hours_ago=idx * 0.01,
                    signal_score=0.90,
                )
            _insert_session_and_anchor(
                conn,
                conv_id="antigravity:unique-1",
                anchor_id="anc-unique-1",
                project_id="proj-dedup",
                agent="antigravity",
                title="Analyze experimental thermal drift results",
                summary="Quantified baseline drift rate.",
                days_ago=12,
                signal_score=0.80,
            )
            conn.commit()

            st = query_project_structure(conn, "proj-dedup")
            self.assertIsNotNone(st)
            assert st is not None

            # Verify Rule 1: only 1 `共享存储说明.docx` visible AND zero copies in folded top previews; only 1 sha copy visible
            docs_br = next(b for b in st["branches"] if b["branch_id"] == "br-proj-dedup-docs")
            vis_doc_names = [c["name"] for c in docs_br["face_up_cards"]]
            self.assertEqual(vis_doc_names.count("共享存储说明.docx"), 1)
            self.assertNotIn("共享存储说明.docx", [c["name"] for c in docs_br["folded_items"]])
            self.assertEqual(
                sum(1 for c in docs_br["face_up_cards"] if c["file_id"] in ("f-sha-1", "f-sha-2")),
                1,
            )

            # Verify Rule 2: CJK numbered revision (`采购.xlsx` collapsed behind `采购1.xlsx` while `采购总结.xlsx` stays visible!)
            data_br = next(b for b in st["branches"] if b["branch_id"] == "br-proj-dedup-data")
            vis_data_names = [c["name"] for c in data_br["face_up_cards"]]
            self.assertIn("采购总结.xlsx", vis_data_names)
            self.assertIn("采购1.xlsx", vis_data_names)
            self.assertNotIn("采购.xlsx", vis_data_names)

            # Verify Rule 3: Real figure is #1 in visuals, `01_cover.svg` is NEVER visible & deduplicated in folded_items
            vis_br = next(b for b in st["branches"] if b["branch_id"] == "br-proj-dedup-visuals")
            self.assertEqual([c["file_id"] for c in vis_br["face_up_cards"]], ["f-real-fig"])
            folded_vis_names = [c["name"] for c in vis_br["folded_items"]]
            self.assertEqual(folded_vis_names.count("01_cover.svg"), 1)
            self.assertFalse(vis_br["folded_is_versions"])

            # Verify Rule 4: 3 identical Codex anchors collapsed to 1, allowing distinct session to surface
            ks_titles = [k["title"] for k in st["key_sessions"]]
            self.assertEqual(len(ks_titles), 2)
            self.assertEqual(sum(1 for t in ks_titles if "image_gen" in t), 1)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 4. 15 Distinct Manuals + 20 AI-Draft/Regenerable Files (#286)
    # -----------------------------------------------------------------------

    def test_fifteen_real_manuals_surface_top5_and_remaining10_before_ai_drafts(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-manuals",
                name="Equipment Manuals Library",
                project_roots=["Workspace/equipment"],
            )
            # 15 distinct real manuals (newest at day 1..15) + 1 same-dir `.docx` pair for manual #03
            for i in range(1, 16):
                _insert_file(
                    conn,
                    fid=f"f-manual-{i:02d}",
                    project_id="proj-manuals",
                    rel_path=f"Workspace/equipment/Unit_{i:02d}_Guide.pdf",
                    days_ago=i * 2,
                    verify_weight=0.80,
                )
            _insert_file(
                conn,
                fid="f-manual-03-docx",
                project_id="proj-manuals",
                rel_path="Workspace/equipment/Unit_03_Guide.docx",
                days_ago=7,
                verify_weight=0.80,
            )
            # 20 AI-draft / regenerable files (even with newer timestamps!)
            for j in range(20):
                _insert_file(
                    conn,
                    fid=f"f-aidraft-{j:02d}",
                    project_id="proj-manuals",
                    rel_path=f"Workspace/equipment/drafts/ai_note_{j:02d}.md",
                    days_ago=0.2 + j * 0.05,
                    verification_tier="ai_draft",
                    is_canonical=0,
                    is_regenerable=1,
                    origin="agent",
                    version_state="candidate",
                    adoption_state="proposed",
                )
            conn.commit()

            st = query_project_structure(conn, "proj-manuals")
            self.assertIsNotNone(st)
            assert st is not None
            docs_br = next(b for b in st["branches"] if b["branch_id"] == "br-proj-manuals-docs")

            primary_ids = [c["file_id"] for c in docs_br["primary_items"]]
            self.assertEqual(len(primary_ids), 5)
            self.assertTrue(all(fid.startswith("f-manual-") and not fid.endswith("-docx") for fid in primary_ids))
            # Every item carries non-empty `subfolder_label`
            for item in [*docs_br["primary_items"], *docs_br["folded_items"]]:
                self.assertTrue(item.get("subfolder_label"))

            # Remaining 10 distinct real manuals MUST appear at positions 0..9 of `folded_items` BEFORE all AI drafts!
            folded = docs_br["folded_items"]
            self.assertGreaterEqual(len(folded), 30)
            front_10_ids = [c["file_id"] for c in folded[:10]]
            all_15_ids = {f"f-manual-{i:02d}" for i in range(1, 16)}
            self.assertEqual(set(primary_ids) | set(front_10_ids), all_15_ids)
            # Zero AI drafts ahead of the 10 real manuals
            self.assertTrue(all(c["verification_tier"] != "ai_draft" for c in folded[:10]))
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 5. `folded_is_versions` True for Version Chains vs False for Distinct Siblings
    # -----------------------------------------------------------------------

    def test_folded_is_versions_distinguishes_version_chains_vs_siblings(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(conn, project_id="proj-ver", name="Version Chain Project")
            _insert_file(conn, fid="v4", project_id="proj-ver", rel_path="Docs/proposal_v4.pdf", days_ago=2)
            for idx in (1, 2, 3):
                _insert_file(
                    conn,
                    fid=f"v{idx}",
                    project_id="proj-ver",
                    rel_path=f"Docs/proposal_v{idx}.pdf",
                    days_ago=20 - idx * 3,
                    verification_tier="superseded",
                    is_canonical=0,
                    version_state="historical",
                    adoption_state="proposed",
                )
            _seed_workspace_and_project(conn, project_id="proj-sib", name="Distinct Siblings Project")
            _insert_file(conn, fid="s0", project_id="proj-sib", rel_path="Docs/main_overview.pdf", days_ago=2)
            for nm in ("alpha_spec.md", "beta_guide.md", "gamma_notes.md", "delta_appendix.md"):
                _insert_file(
                    conn,
                    fid=f"sib-{nm}",
                    project_id="proj-sib",
                    rel_path=f"Docs/{nm}",
                    days_ago=15,
                    verification_tier="unreviewed",
                    is_canonical=0,
                    adoption_state="proposed",
                )
            conn.commit()

            st_ver = query_project_structure(conn, "proj-ver")
            st_sib = query_project_structure(conn, "proj-sib")
            assert st_ver is not None and st_sib is not None
            self.assertTrue(st_ver["branches"][0]["folded_is_versions"])
            self.assertFalse(st_sib["branches"][0]["folded_is_versions"])
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 6. Semantic `project_entries` Clustering, Noise Isolation & Entity Fusion (#288)
    # -----------------------------------------------------------------------

    def test_semantic_entries_clustering_noise_isolation_and_entity_fusion(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-sem",
                name="Semantic Workspace",
                project_roots=["Workspace/equipment", "Workspace/meetings"],
            )
            # 1. Flat entity stem fusion: ToolX (.pdf + 操作说明.pdf/.docx + 操作应急处理.docx) -> 1 `ToolX` entry
            _insert_file(conn, fid="tx-1", project_id="proj-sem", rel_path="Workspace/equipment/ToolX.pdf", days_ago=20)
            _insert_file(conn, fid="tx-2", project_id="proj-sem", rel_path="Workspace/equipment/ToolX操作说明.pdf", days_ago=18)
            _insert_file(conn, fid="tx-3", project_id="proj-sem", rel_path="Workspace/equipment/ToolX操作说明.docx", days_ago=19)
            _insert_file(conn, fid="tx-4", project_id="proj-sem", rel_path="Workspace/equipment/ToolX操作应急处理.docx", days_ago=17)

            # 2. Root + subfolder entity fusion: `使用共享存储.docx` (root & sub) + `共享存储.docx` -> 1 `共享存储` entry
            _insert_file(conn, fid="st-1", project_id="proj-sem", rel_path="使用共享存储.docx", days_ago=10, size_bytes=750_000)
            _insert_file(conn, fid="st-2", project_id="proj-sem", rel_path="Workspace/equipment/使用共享存储.docx", days_ago=11, size_bytes=680_000)
            _insert_file(conn, fid="st-3", project_id="proj-sem", rel_path="Workspace/equipment/共享存储.docx", days_ago=30, size_bytes=20_000)

            # 3. Flat + matching subfolder fusion: `采购.xlsx` + `采购1.xlsx` + `采购总结.xlsx` + `采购/vendor_a.pdf` -> 1 `采购` entry
            _insert_file(conn, fid="pr-1", project_id="proj-sem", rel_path="Workspace/equipment/采购总结.xlsx", days_ago=14, modality="data")
            _insert_file(conn, fid="pr-2", project_id="proj-sem", rel_path="Workspace/equipment/采购1.xlsx", days_ago=15, modality="data")
            _insert_file(conn, fid="pr-3", project_id="proj-sem", rel_path="Workspace/equipment/采购.xlsx", days_ago=16, modality="data")
            _insert_file(conn, fid="pr-4", project_id="proj-sem", rel_path="Workspace/equipment/采购/vendor_a.pdf", days_ago=13)

            # 4. Cohesive subfolder workstream rolling up nested AI process / svg_final / log / lock artifacts
            _insert_file(
                conn,
                fid="ws-main",
                project_id="proj-sem",
                rel_path="Workspace/meetings/26.10.28_review/final_deck.pptx",
                days_ago=1,
                archetype="presentation",
                modality="slide",
            )
            for idx in range(10):
                _insert_file(
                    conn,
                    fid=f"ws-svg-{idx}",
                    project_id="proj-sem",
                    rel_path=f"Workspace/meetings/26.10.28_review/projects/build_v1/svg_final/{idx:02d}_slide.svg",
                    days_ago=1,
                    modality="media",
                    archetype="qa_render",
                    verification_tier="regenerable",
                    is_canonical=0,
                    is_regenerable=1,
                    origin="agent",
                    version_state="historical",
                    adoption_state="withdrawn",
                    metadata_json='{"deliverable_role":"ai_process_junk"}',
                )
            _insert_file(
                conn,
                fid="ws-log",
                project_id="proj-sem",
                rel_path="Workspace/meetings/26.10.28_review/projects/build_v1/validation/workflow.log",
                days_ago=1,
                modality="data",
                verification_tier="regenerable",
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
            )
            conn.commit()

            res = query_project_entries(conn, "proj-sem")
            self.assertIsNotNone(res)
            assert res is not None
            entries = res["entries"]
            by_title = {e["title"]: e for e in entries}

            # Zero top-level entries spawned by SVG/log noise!
            self.assertEqual(len(entries), 4, f"Unexpected entries: {[e['title'] for e in entries]}")
            self.assertIn("ToolX", by_title)
            self.assertEqual(by_title["ToolX"]["primary_count"], 3)
            self.assertEqual(by_title["ToolX"]["versions_count"], 1)  # .docx duplicate folded

            self.assertIn("共享存储", by_title)
            self.assertEqual(by_title["共享存储"]["primary_count"], 1)
            self.assertEqual(by_title["共享存储"]["primary_files"][0]["file_id"], "st-1")
            self.assertEqual(by_title["共享存储"]["versions_count"], 2)

            self.assertIn("采购", by_title)
            self.assertEqual(by_title["采购"]["primary_count"], 3)  # 采购总结.xlsx + 采购1.xlsx + vendor_a.pdf
            self.assertEqual(by_title["采购"]["versions_count"], 1)  # 采购.xlsx folded

            self.assertIn("26.10.28_review", by_title)
            ws_ent = by_title["26.10.28_review"]
            self.assertEqual(ws_ent["primary_count"], 1)
            self.assertEqual(ws_ent["primary_files"][0]["file_id"], "ws-main")
            self.assertEqual(ws_ent["process_count"], 11)
            self.assertTrue(ws_ent["is_recent_7d"])

            # Chronological timeline populated with valid buckets & delta_label
            self.assertGreaterEqual(len(res["activity_timeline"]), 1)
            first_bucket = res["activity_timeline"][0]
            self.assertIn(first_bucket["bucket"], ("today", "yesterday", "this_week", "this_month", "earlier"))
            self.assertTrue(first_bucket["items"][0]["delta_label"])
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 7. REST API, 3-Tier Authority (`human > agent > auto`), Merge, Reset & CLI
    # -----------------------------------------------------------------------

    def test_entries_rest_api_cli_three_tier_authority_merge_and_reset(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-collab",
                name="Collaborative Project",
                project_roots=["Workspace/docs"],
            )
            _insert_file(conn, fid="c-1", project_id="proj-collab", rel_path="Workspace/docs/Alpha_Guide.pdf", days_ago=5)
            _insert_file(conn, fid="c-2", project_id="proj-collab", rel_path="Workspace/docs/Beta_Notes.pdf", days_ago=8)
            _insert_file(conn, fid="c-3", project_id="proj-collab", rel_path="Workspace/docs/Gamma_Spec.pdf", days_ago=12)
            conn.commit()
        finally:
            conn.close()

        with TestClient(create_app(db_path=self.db_path, enable_watcher=False)) as client:
            # 1. GET /entries & embedded in /structure
            r_list = client.get("/api/projects/proj-collab/entries")
            self.assertEqual(r_list.status_code, 200)
            ents = r_list.json()["entries"]
            self.assertEqual(len(ents), 3)

            r_struct = client.get("/api/projects/proj-collab/structure")
            self.assertEqual(r_struct.status_code, 200)
            self.assertEqual(len(r_struct.json()["entries"]), 3)
            self.assertGreaterEqual(len(r_struct.json()["activity_timeline"]), 1)

            alpha_ent = next(e for e in ents if "Alpha" in e["title"])
            beta_ent = next(e for e in ents if "Beta" in e["title"])

            # 2. Human PATCH (rename + note + pin + verify)
            r_patch = client.patch(
                f"/api/projects/proj-collab/entries/{alpha_ent['id']}",
                json={
                    "title": "Alpha Verified Manual",
                    "human_note": "Confirmed by lab lead",
                    "is_pinned": True,
                    "is_verified": True,
                    "origin": "human",
                },
            )
            self.assertEqual(r_patch.status_code, 200)
            patched = r_patch.json()["entry"]
            self.assertEqual(patched["title"], "Alpha Verified Manual")
            self.assertEqual(patched["origin"], "human")
            self.assertTrue(patched["is_pinned"])
            self.assertTrue(patched["is_verified"])

            # 3. 3-Tier Authority: Agent upsert targeting same entry_key MUST NOT overwrite human title/note!
            r_agent = client.post(
                "/api/projects/proj-collab/entries",
                json={
                    "entry_key": alpha_ent["entry_key"],
                    "title": "Agent Attempted Overwrite",
                    "summary": "Agent summary",
                    "file_ids": ["c-3"],
                    "origin": "agent",
                },
            )
            self.assertEqual(r_agent.status_code, 200)
            self.assertTrue(r_agent.json()["authority_preserved"])
            self.assertEqual(r_agent.json()["entry"]["title"], "Alpha Verified Manual")
            self.assertEqual(r_agent.json()["entry"]["human_note"], "Confirmed by lab lead")
            # New file_id attached cleanly without losing human title!
            self.assertIn("c-3", r_agent.json()["entry"]["member_file_ids"])

            # 4. New matching file added on disk attaches to human entry without overwriting title & updates recency
            conn = get_connection(self.db_path)
            try:
                _insert_file(
                    conn,
                    fid="c-1-new",
                    project_id="proj-collab",
                    rel_path="Workspace/docs/Alpha_Guide_v2.pdf",
                    days_ago=0,
                    hours_ago=1,
                )
                conn.commit()
            finally:
                conn.close()
            r_after_new = client.get("/api/projects/proj-collab/entries").json()
            alpha_after = next(e for e in r_after_new["entries"] if e["id"] == alpha_ent["id"])
            self.assertEqual(alpha_after["title"], "Alpha Verified Manual")
            self.assertTrue(alpha_after["is_recent_7d"])
            self.assertIn("c-1-new", alpha_after["member_file_ids"])

            # 5. Merge Beta into Alpha -> persists cleanly (Beta disappears from top level)
            r_merge = client.post(
                "/api/projects/proj-collab/entries/merge",
                json={
                    "source_entry_ids": [beta_ent["id"]],
                    "target_entry_id": alpha_ent["id"],
                    "title": "Alpha + Beta Unified",
                    "origin": "human",
                },
            )
            self.assertEqual(r_merge.status_code, 200)
            self.assertEqual(r_merge.json()["entry"]["title"], "Alpha + Beta Unified")
            self.assertIn("c-2", r_merge.json()["entry"]["member_file_ids"])
            self.assertEqual(r_merge.json()["total_entries"], 1)

            # 6. Agent Prompt endpoint returns valid generic prompt
            r_prompt = client.get("/api/projects/proj-collab/entries/agent-prompt")
            self.assertEqual(r_prompt.status_code, 200)
            p_body = r_prompt.json()
            self.assertIn("proj-collab", p_body["prompt_zh"])
            self.assertIn("human > agent > auto", p_body["prompt_zh"])
            self.assertIn("entries-upsert", p_body["prompt_zh"])

            # 7. Reset reverts override & merge cleanly back to auto entries
            r_reset = client.post(f"/api/projects/proj-collab/entries/{alpha_ent['id']}/reset")
            self.assertEqual(r_reset.status_code, 200)
            self.assertGreaterEqual(r_reset.json()["total_entries"], 3)

        # 8. CLI `entries list|upsert|merge|prompt|reset` smoke check
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--db", str(self.db_path), "entries", "list", "proj-collab"])
        self.assertEqual(rc, 0)
        cli_list = json.loads(buf.getvalue())
        self.assertTrue(cli_list["ok"])
        self.assertGreaterEqual(len(cli_list["entries"]), 3)

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(
                [
                    "--db",
                    str(self.db_path),
                    "entries",
                    "upsert",
                    "proj-collab",
                    "--entry-key",
                    "agent-workstream",
                    "--title",
                    "Agent Curated Workstream",
                    "--summary",
                    "Grouped via CLI.",
                    "--file-ids",
                    "c-2,c-3",
                    "--pin",
                    "--origin",
                    "agent",
                ]
            )
        self.assertEqual(rc2, 0)
        cli_up = json.loads(buf2.getvalue())
        self.assertTrue(cli_up["ok"])
        self.assertEqual(cli_up["entry"]["origin"], "agent")
        self.assertTrue(cli_up["entry"]["is_pinned"])

    # -----------------------------------------------------------------------
    # 8. #300 + #303 Root-Cause Fixes: Zombie Merge Prevention, Container Descent,
    #    Knowledge-Edge Session Binding, Dot-Dir/Vendored Isolation, Non-Destructive hidden_from_kr
    # -----------------------------------------------------------------------

    def test_zombie_merge_prevention_container_descent_edge_binding_and_hidden_from_kr(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-arch300",
                name="Software & Research Hybrid",
                project_roots=["Repo"],
            )
            # 1. Heterogeneous container descent (`src/auth`, `src/billing`) + hidden dot-dir + vendored dist-info packages + binary payloads
            _insert_file(conn, fid="s-auth", project_id="proj-arch300", rel_path="Repo/src/auth/login.py", days_ago=3, modality="code")
            _insert_file(conn, fid="s-bill", project_id="proj-arch300", rel_path="Repo/src/billing/invoice.py", days_ago=4, modality="code")
            _insert_file(conn, fid="s-dot", project_id="proj-arch300", rel_path="Repo/.mse-plot/hidden_render.pdf", days_ago=0.5)
            _insert_file(conn, fid="s-dist", project_id="proj-arch300", rel_path="Repo/packages/samplelib-1.0.dist-info/METADATA", days_ago=1, modality="code")
            _insert_file(conn, fid="s-pkg", project_id="proj-arch300", rel_path="Repo/packages/samplelib/core.py", days_ago=1, modality="code")
            _insert_file(conn, fid="s-dll", project_id="proj-arch300", rel_path="Repo/bin/helper_runtime.dll", days_ago=1, modality="data")

            # 2. Explicit knowledge_edges (`conversation -> discusses -> file`) session binding
            _insert_session_and_anchor(
                conn,
                conv_id="codex:edge-sess",
                anchor_id="anc-edge-1",
                project_id="proj-arch300",
                agent="codex",
                title="Debug OAuth token expiry in login flow",
                summary="Fixed refresh window.",
                days_ago=2,
            )
            now_iso, _ = _iso_ago(2)
            conn.execute(
                """
                INSERT INTO knowledge_edges (
                    source_kind, source_id, target_kind, target_id, edge_type, label, weight, created_at
                ) VALUES ('conversation', 'codex:edge-sess', 'file', 's-auth', 'discusses', 'discusses login.py', 0.95, ?);
                """,
                (now_iso,),
            )
            conn.commit()
        finally:
            conn.close()

        # Verify CJK >= 2 revision family key globally in `api.py`
        self.assertEqual(
            compute_doc_revision_family_key("采购1.xlsx", ".xlsx"),
            compute_doc_revision_family_key("采购.xlsx", ".xlsx"),
        )
        self.assertNotEqual(
            compute_doc_revision_family_key("图1.png", ".png"),
            compute_doc_revision_family_key("图2.png", ".png"),
        )

        with TestClient(create_app(db_path=self.db_path, enable_watcher=False)) as client:
            st = client.get("/api/projects/proj-arch300/structure").json()
            entries = st["entries"]
            titles = [e["title"] for e in entries]
            # Heterogeneous `src/` descended cleanly into `src/auth` and `src/billing`
            self.assertIn("src/auth", titles)
            self.assertIn("src/billing", titles)
            # Zero hidden dot-dir, vendored packages, or DLL noise at top level
            all_primary_ids = {f["file_id"] for e in entries for f in e["primary_files"]}
            self.assertNotIn("s-dot", all_primary_ids)
            self.assertNotIn("s-pkg", all_primary_ids)
            self.assertNotIn("s-dll", all_primary_ids)

            # Session bound specifically to `src/auth` via `knowledge_edges`
            auth_ent = next(e for e in entries if e["title"] == "src/auth")
            bill_ent = next(e for e in entries if e["title"] == "src/billing")
            self.assertEqual([s["session_id"] for s in auth_ent["related_sessions"]], ["codex:edge-sess"])

            # Merge `src/billing` into `src/auth`, then add a BRAND-NEW file into `Repo/src/billing/`!
            # Anti-zombie check: new file MUST attach to merged entry and NEVER resurrect `src/billing`!
            r_merge = client.post(
                "/api/projects/proj-arch300/entries/merge",
                json={
                    "source_entry_ids": [bill_ent["id"]],
                    "target_entry_id": auth_ent["id"],
                    "title": "Auth & Billing Core",
                    "origin": "human",
                },
            )
            self.assertEqual(r_merge.status_code, 200)
            self.assertIn(bill_ent["entry_key"], r_merge.json()["entry"].get("absorbed_keys", []))

            conn = get_connection(self.db_path)
            try:
                _insert_file(
                    conn,
                    fid="s-bill-new",
                    project_id="proj-arch300",
                    rel_path="Repo/src/billing/refunds.py",
                    days_ago=0,
                    hours_ago=1,
                    modality="code",
                )
                conn.commit()
            finally:
                conn.close()

            after_ents = client.get("/api/projects/proj-arch300/entries").json()["entries"]
            self.assertEqual(len(after_ents), 1, f"Merged entry resurrected as zombie: {[e['title'] for e in after_ents]}")
            self.assertEqual(after_ents[0]["title"], "Auth & Billing Core")
            self.assertIn("s-bill-new", after_ents[0]["member_file_ids"])
            self.assertTrue(after_ents[0]["is_recent_7d"])

            # Non-destructive `hidden_from_kr` preserves `is_canonical=1` & `review_state != 'rejected'`
            r_hide = client.post(
                "/api/files/s-auth/decision",
                json={"adoption_state": "hidden_from_kr", "note": "Keep searchable, hide from KR"},
            )
            self.assertEqual(r_hide.status_code, 200)
            self.assertTrue(r_hide.json()["is_canonical"])
            conn = get_connection(self.db_path)
            try:
                frow = conn.execute("SELECT is_canonical, review_state, metadata_json FROM files WHERE id = 's-auth';").fetchone()
                self.assertEqual(int(frow["is_canonical"]), 1)
                self.assertNotEqual(str(frow["review_state"]), "rejected")
                self.assertTrue(json.loads(frow["metadata_json"]).get("hidden_from_kr"))
            finally:
                conn.close()

            # Explicit `rejected_noise` demotes `is_canonical=0` & `review_state='rejected'`
            r_rej = client.post(
                "/api/files/s-bill/decision",
                json={"review_state": "rejected_noise", "adoption_state": "rejected_noise", "note": "Process noise"},
            )
            self.assertEqual(r_rej.status_code, 200)
            self.assertFalse(r_rej.json()["is_canonical"])
            conn = get_connection(self.db_path)
            try:
                frow2 = conn.execute("SELECT is_canonical, review_state FROM files WHERE id = 's-bill';").fetchone()
                self.assertEqual(int(frow2["is_canonical"]), 0)
                self.assertEqual(str(frow2["review_state"]), "rejected")
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 9. Cross-Domain Blocker 1 & 5: Empty-Root Software Repo Grouping,
    #    Editable .egg-info Safety, General Branch Labels & Log Recency Protection
    # -----------------------------------------------------------------------

    def test_empty_root_software_repo_grouping_general_labels_and_log_hijack_prevention(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-sw-app",
                name="Sample Fullstack App",
                short_label="Sample App",
                project_roots=[""],
                domain="general",
            )
            # Root docs + core top-level dirs (`backend/`, `frontend/`, `docs/`, `desktop/`)
            _insert_file(conn, fid="sw-readme", project_id="proj-sw-app", rel_path="README.md", days_ago=10)
            _insert_file(conn, fid="sw-arch", project_id="proj-sw-app", rel_path="ARCHITECTURE.md", days_ago=12)
            _insert_file(conn, fid="sw-be-toml", project_id="proj-sw-app", rel_path="backend/pyproject.toml", days_ago=15, modality="code")
            _insert_file(conn, fid="sw-be-api", project_id="proj-sw-app", rel_path="backend/pkg_core/api.py", days_ago=5, modality="code")
            # Editable install `.egg-info` next to `backend/pyproject.toml` MUST NOT hide `backend/`!
            _insert_file(conn, fid="sw-be-egg", project_id="proj-sw-app", rel_path="backend/pkg_core.egg-info/PKG-INFO", days_ago=15, modality="code")
            _insert_file(conn, fid="sw-fe-api", project_id="proj-sw-app", rel_path="frontend/src/lib/api.ts", days_ago=6, modality="code")
            _insert_file(conn, fid="sw-fe-ui", project_id="proj-sw-app", rel_path="frontend/src/App.tsx", days_ago=6, modality="code")
            # Human markdown docs indexed with legacy `ai_draft` default MUST still surface in `ws:docs`!
            _insert_file(
                conn,
                fid="sw-doc-1",
                project_id="proj-sw-app",
                rel_path="docs/deployment-guide.md",
                days_ago=7,
                verification_tier="ai_draft",
                origin=None,
                archetype="ai_dump",
            )
            # Desktop module with scratch `_old1`/`_old2` scripts (must fold, NOT primary)
            _insert_file(conn, fid="sw-dk-main", project_id="proj-sw-app", rel_path="desktop/src/main.mjs", days_ago=8, modality="code")
            _insert_file(conn, fid="sw-dk-old1", project_id="proj-sw-app", rel_path="desktop/work_old1.mjs", days_ago=4, modality="code")
            _insert_file(conn, fid="sw-dk-old2", project_id="proj-sw-app", rel_path="desktop/work_old2.mjs", days_ago=4, modality="code")

            # Runtime noise (newer timestamps! MUST NOT hijack `last_activity_at` or spawn entries/branch cards!)
            _insert_file(
                conn,
                fid="sw-log-today",
                project_id="proj-sw-app",
                rel_path="logs/desktop-today.log",
                days_ago=0.05,
                is_regenerable=1,
                modality="data",
            )
            _insert_file(
                conn,
                fid="sw-log-shot",
                project_id="proj-sw-app",
                rel_path="logs/verify-screenshot.png",
                days_ago=0.1,
                modality="media",
            )
            _insert_file(conn, fid="sw-bak", project_id="proj-sw-app", rel_path="backups/20260101/README.md", days_ago=0.2)
            _insert_file(conn, fid="sw-stg", project_id="proj-sw-app", rel_path="staging/check.mjs", days_ago=0.2, modality="code")
            _insert_file(conn, fid="sw-unp", project_id="proj-sw-app", rel_path="packages/win-unpacked/LICENSE.electron.txt", days_ago=0.2)
            _insert_file(conn, fid="sw-lock", project_id="proj-sw-app", rel_path="frontend/package-lock.json", days_ago=0.2, modality="code")
            _insert_file(conn, fid="sw-state", project_id="proj-sw-app", rel_path="state/active.json", days_ago=0.05, is_regenerable=1, modality="data")
            conn.commit()

            st = query_project_structure(conn, "proj-sw-app")
            self.assertIsNotNone(st)
            assert st is not None
            entries = st["entries"]
            keys = {e["entry_key"] for e in entries}

            # Top-level dirs preserved without shattering AND without false merging `backend/api.py` + `frontend/api.ts`
            self.assertTrue({"ws:backend", "ws:frontend", "ws:docs", "ws:desktop"}.issubset(keys), f"Got keys: {keys}")
            self.assertLessEqual(len(entries), 10)
            be_ent = next(e for e in entries if e["entry_key"] == "ws:backend")
            fe_ent = next(e for e in entries if e["entry_key"] == "ws:frontend")
            dk_ent = next(e for e in entries if e["entry_key"] == "ws:desktop")
            self.assertIn("sw-be-api", [f["file_id"] for f in be_ent["primary_files"]])
            self.assertNotIn("sw-fe-api", [f["file_id"] for f in be_ent["primary_files"]])
            self.assertIn("sw-fe-api", [f["file_id"] for f in fe_ent["primary_files"]])
            # `_old1`/`_old2` folded into versions_and_duplicates, NOT primary!
            self.assertNotIn("sw-dk-old1", [f["file_id"] for f in dk_ent["primary_files"]])
            self.assertNotIn("sw-dk-old2", [f["file_id"] for f in dk_ent["primary_files"]])

            # Runtime noise NEVER spawns entries or leaks into visible branch cards
            all_vis_paths = [
                f["rel_path"]
                for e in entries
                for f in e["primary_files"]
            ] + [
                c["rel_path"]
                for b in st["branches"]
                for c in b["face_up_cards"]
            ]
            for bad_prefix in ("logs/", "backups/", "staging/", "packages/win-unpacked/", "state/", "package-lock.json"):
                self.assertFalse(any(bad_prefix in p for p in all_vis_paths), f"Leaked {bad_prefix} in {all_vis_paths}")

            # `last_activity_at` MUST NOT be hijacked by `logs/desktop-today.log` (0.05d ago -> must be >= 3 days ago)
            real_cutoff_iso, _ = _iso_ago(2.0)
            self.assertLess(str(st["last_activity_at"]), real_cutoff_iso)

            # General/software branch labels (ZERO academic labels like 显微表征 / 实验与计算)
            br_labels = [b["label"] for b in st["branches"]]
            self.assertIn("核心文档与说明", br_labels)
            self.assertIn("源码与模块", br_labels)
            for lbl in br_labels:
                self.assertNotIn("显微表征", lbl)
                self.assertNotIn("实验与计算", lbl)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 10. Cross-Domain Blocker 2: Multi-Root Workstream Preservation,
    #     Render-Intermediate Isolation & Cross-Entry Byte-Identical Dedup
    # -----------------------------------------------------------------------

    def test_multi_root_project_preserves_workstreams_and_cross_entry_dedup(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-multi-root",
                name="Multi-Modality Study",
                project_roots=[
                    "Work/models",
                    "Work/scripts",
                    "Work/exp_a",
                    "Work/exp_b",
                    "Work/outputs",
                    "Papers/Main_Manuscript_2026.docx",
                ],
            )
            _insert_file(conn, fid="mr-ms", project_id="proj-multi-root", rel_path="Papers/Main_Manuscript_2026.docx", days_ago=2)
            _insert_file(conn, fid="mr-mod-1", project_id="proj-multi-root", rel_path="Work/models/case_a/report.md", days_ago=8)
            # 10 flat scripts under Work/scripts -> MUST stay 1 cohesive `ws:scripts` workstream (zero 10-entry shattering!)
            for i in range(10):
                _insert_file(
                    conn,
                    fid=f"mr-sc-{i:02d}",
                    project_id="proj-multi-root",
                    rel_path=f"Work/scripts/run_sweep_{i:02d}.py",
                    days_ago=6 + i * 0.2,
                    modality="code",
                )
            # Byte-identical `summary.xlsx` copied in both `exp_a` and `exp_b`
            _insert_file(conn, fid="mr-ea-uniq", project_id="proj-multi-root", rel_path="Work/exp_a/peaks_a.csv", days_ago=5, modality="data")
            _insert_file(
                conn,
                fid="mr-ea-dup",
                project_id="proj-multi-root",
                rel_path="Work/exp_a/summary.xlsx",
                days_ago=5,
                size_bytes=48_000,
                full_sha256="b" * 64,
                modality="data",
            )
            _insert_file(conn, fid="mr-ea-ini", project_id="proj-multi-root", rel_path="Work/exp_a/measuredata/inst_001.ini", days_ago=5, modality="code")
            _insert_file(conn, fid="mr-eb-uniq", project_id="proj-multi-root", rel_path="Work/exp_b/fits_b.csv", days_ago=12, modality="data")
            _insert_file(
                conn,
                fid="mr-eb-dup",
                project_id="proj-multi-root",
                rel_path="Work/exp_b/summary.xlsx",
                days_ago=12,
                size_bytes=48_000,
                full_sha256="b" * 64,
                modality="data",
            )
            # Client deck in `outputs/pdf/` vs intermediate render PDF inside `models/private/company_pptx_render_v05/`
            _insert_file(conn, fid="mr-out-pptx", project_id="proj-multi-root", rel_path="Work/outputs/pdf/Client_Deck_v05.pptx", days_ago=4)
            _insert_file(
                conn,
                fid="mr-ren-pdf",
                project_id="proj-multi-root",
                rel_path="Work/models/private/company_pptx_render_v05/Client_Deck_v05.pdf",
                days_ago=4,
            )
            conn.commit()

            st = query_project_structure(conn, "proj-multi-root")
            assert st is not None
            entries = st["entries"]
            self.assertEqual(len(entries), 6, f"Expected 6 workstreams, got {[e['title'] for e in entries]}")

            all_prim_ids = [f["file_id"] for e in entries for f in e["primary_files"]]
            # Intermediate render PDF & instrument measuredata `.ini` isolated off primary surface
            self.assertNotIn("mr-ren-pdf", all_prim_ids)
            self.assertNotIn("mr-ea-ini", all_prim_ids)
            # Byte-identical `summary.xlsx` surfaces in primary_files at most ONCE across all entries
            summary_prim_hits = [fid for fid in all_prim_ids if fid in ("mr-ea-dup", "mr-eb-dup")]
            self.assertEqual(len(summary_prim_hits), 1)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 11. Cross-Domain Blocker 3: Multi-Repo Infra SQL Rollup Preserves
    #     Configured Upstream Repos & Blocks Archive-Epoch / Dist-Info Noise
    # -----------------------------------------------------------------------

    def test_multi_repo_infra_preserves_sparse_configured_repos_and_blocks_epoch_noise(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-infra-repos",
                name="Compute Infra Tooling",
                project_roots=["Repos/tool_alpha", "Repos/tool_beta", "Repos/tool_gamma", "Repos/tools_misc"],
                domain="infra",
            )
            # Local repo with canonical README
            _insert_file(conn, fid="ir-a-rm", project_id="proj-infra-repos", rel_path="Repos/tool_alpha/README.md", days_ago=5)
            # Upstream cloned repos tagged `is_regenerable=1, origin='external', adoption_state='withdrawn', metadata_json='{"deliverable_role":"vendored_env"}'`
            for r_slug in ("tool_beta", "tool_gamma"):
                _insert_file(
                    conn,
                    fid=f"ir-{r_slug}-rm",
                    project_id="proj-infra-repos",
                    rel_path=f"Repos/{r_slug}/README.md",
                    days_ago=3,
                    is_canonical=0,
                    is_regenerable=1,
                    verification_tier="regenerable",
                    origin="external",
                    adoption_state="withdrawn",
                    metadata_json='{"deliverable_role":"vendored_env"}',
                )
                _insert_file(
                    conn,
                    fid=f"ir-{r_slug}-py",
                    project_id="proj-infra-repos",
                    rel_path=f"Repos/{r_slug}/src/core.py",
                    days_ago=3,
                    modality="code",
                    is_canonical=0,
                    is_regenerable=1,
                    verification_tier="regenerable",
                    origin="external",
                    adoption_state="withdrawn",
                    metadata_json='{"deliverable_role":"vendored_env"}',
                )
            # Misc tools folder with a real PDF guide + an ancient 1999 bundled tool `readme.txt`
            _insert_file(conn, fid="ir-m-pdf", project_id="proj-infra-repos", rel_path="Repos/tools_misc/Guide_2026.pdf", days_ago=20)
            _insert_file(
                conn,
                fid="ir-m-1999",
                project_id="proj-infra-repos",
                rel_path="Repos/tools_misc/legacy_bin/readme.txt",
                days_ago=9999,
                mtime_iso_override="1999-07-19T12:00:00Z",
            )
            conn.commit()

            pe = query_project_entries(conn, "proj-infra-repos")
            assert pe is not None
            ents = pe["entries"]
            titles = {e["title"] for e in ents}
            self.assertEqual(titles, {"tool_alpha", "tool_beta", "tool_gamma", "tools_misc"})
            # All 4 repos surfaced with non-empty primary_files, and 1999 legacy readme.txt excluded!
            all_prim_ids = {f["file_id"] for e in ents for f in e["primary_files"]}
            self.assertIn("ir-tool_beta-rm", all_prim_ids)
            self.assertIn("ir-tool_gamma-rm", all_prim_ids)
            self.assertIn("ir-m-pdf", all_prim_ids)
            self.assertNotIn("ir-m-1999", all_prim_ids)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 12. Candidate v2: Functional Subdir Collapse, Zero-Primary Ghost Guard
    #     & Hard Embedded OLE / Manuscript Review Blocking
    # -----------------------------------------------------------------------

    def test_functional_subdir_collapse_ghost_guard_and_embedded_ole_block(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="umb-v2",
                name="Umbrella Program V2",
                short_label="Umbrella V2",
                project_roots=["Work/Program"],
            )
            _seed_workspace_and_project(
                conn,
                project_id="umb-v2-case",
                name="Case Alpha Kinetics",
                short_label="Case Alpha",
                parent_id="umb-v2",
                project_roots=["Work/Program/cases/case_alpha"],
            )
            # Functional subdirs + numbered sub-runs inside child case must collapse UP into Case Alpha
            _insert_file(conn, fid="v2-web", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/webapp/viewer_3d.html", days_ago=2, archetype="interactive_showcase")
            _insert_file(conn, fid="v2-fig", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/figures/fig1_main.pdf", days_ago=3)
            _insert_file(conn, fid="v2-scr", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/scripts/step2_fit.py", days_ago=4, modality="code", archetype="code")
            _insert_file(conn, fid="v2-src", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/src/kernel.py", days_ago=5, modality="code", archetype="code")
            _insert_file(conn, fid="v2-out", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/outputs/09_full_run/fig3_panel.pdf", days_ago=3)
            _insert_file(conn, fid="v2-run", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/run_02_sweep/sweep_report.md", days_ago=6)
            _insert_file(conn, fid="v2-tst", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/tests/test_kernel.py", days_ago=6, modality="code", archetype="code")

            # Child file sitting directly at umbrella trunk root must NOT spawn opaque `title="Work"` entry!
            _insert_file(conn, fid="v2-trunk-child", project_id="umb-v2-case", rel_path="Work/Program/Case_Alpha_Overview_Report.md", days_ago=2)

            # Withdrawn / copy-only clusters must NEVER spawn zero-primary ghost entries!
            _insert_file(
                conn,
                fid="v2-ghost-copy",
                project_id="umb-v2-case",
                rel_path="Copy of legacy_aging_sheet.xls",
                days_ago=30,
                is_canonical=0,
                verification_tier="superseded",
                version_state="historical",
                adoption_state="withdrawn",
            )
            _insert_file(
                conn,
                fid="v2-ghost-sup",
                project_id="umb-v2",
                rel_path="Work/Program/obsolete_deck(1).pptx",
                days_ago=40,
                is_canonical=0,
                verification_tier="superseded",
                version_state="historical",
                adoption_state="withdrawn",
            )

            # Hard-blocked embedded OLE / manuscript_review / docx_media artifacts must NEVER surface!
            _insert_file(conn, fid="v2-ole", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/embedded_projects/word/oleObject1.opju", days_ago=1, modality="data")
            _insert_file(conn, fid="v2-mrev", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/manuscript_review/pages_1.png", days_ago=1, modality="media")
            _insert_file(conn, fid="v2-dmed", project_id="umb-v2-case", rel_path="Work/Program/cases/case_alpha/docx_media/image12.tiff", days_ago=1, modality="media")
            conn.commit()

            invalidate_all_caches()
            st = query_project_structure(conn, "umb-v2")
            assert st is not None
            entries = st["entries"]
            titles = {e["title"] for e in entries}

            # Zero ghosts (every auto entry has >= 1 primary file or >= 1 session)
            for e in entries:
                self.assertTrue(
                    e["primary_count"] > 0 or e["session_count"] > 0,
                    f"Ghost entry detected: {e['title']} ({e['entry_key']})",
                )
            # Zero opaque generic subdir titles or umbrella parent root leak
            for bad_title in ("webapp", "figures", "scripts", "src", "Work", "tests", "run_02_sweep", "outputs/09_full_run"):
                self.assertNotIn(bad_title, titles, f"Opaque title leaked: {bad_title} in {titles}")
            self.assertIn("Case Alpha", titles)
            self.assertIn("Case_Alpha_Overview_Report", titles)

            # Zero embedded OLE / manuscript_review / docx_media leaks across entries AND branches
            all_surfaced_ids = {f["file_id"] for e in entries for f in e["primary_files"]} | {
                c["file_id"] for b in st["branches"] for c in b["face_up_cards"]
            }
            for blocked_id in ("v2-ole", "v2-mrev", "v2-dmed"):
                self.assertNotIn(blocked_id, all_surfaced_ids)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 13. Candidate v2: Syntactic Variant Stem Dedup, Raw-Triplet Collapse,
    #     Sparse Multi-Repo README Dedup & `files?tab=adopted` Collapse
    # -----------------------------------------------------------------------

    def test_variant_stem_raw_triplet_sparse_readme_dedup_and_adopted_tab_collapse(self) -> None:
        # Direct purely-syntactic variant collapse assertions
        self.assertTrue(
            is_variant_stem_collapse("dir", ".pptx", "summary ep13", "dir", ".pptx", "summary ep13 tuned with additions")
        )
        self.assertTrue(
            is_variant_stem_collapse("dir", ".html", "site2_oxide_selector", "dir", ".html", "site2_oxide_selector_exact_count")
        )
        self.assertFalse(
            is_variant_stem_collapse("dir", ".pptx", "summary ep13", "dir", ".pptx", "summary ep14")
        )

        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-m4-dedup",
                name="M4 Dedup Verification",
                project_roots=["Work/M4"],
            )
            # 1. Syntactic variant chain in same folder -> newest/extended survivor wins
            _insert_file(conn, fid="m4-ep-base", project_id="proj-m4-dedup", rel_path="Work/M4/Summary EP13.pptx", days_ago=12, size_bytes=200_000, archetype="presentation")
            _insert_file(conn, fid="m4-ep-tuned", project_id="proj-m4-dedup", rel_path="Work/M4/Summary EP13 tuned.pptx", days_ago=8, size_bytes=260_000, archetype="presentation")
            _insert_file(conn, fid="m4-ep-add", project_id="proj-m4-dedup", rel_path="Work/M4/Summary EP13 tuned with additions.pptx", days_ago=3, size_bytes=340_000, archetype="presentation")
            # 2. Interactive tool variant pair
            _insert_file(conn, fid="m4-html-base", project_id="proj-m4-dedup", rel_path="Work/M4/Site2_Selector_Tool.html", days_ago=10, size_bytes=500_000, archetype="interactive_showcase")
            _insert_file(conn, fid="m4-html-rev", project_id="proj-m4-dedup", rel_path="Work/M4/Site2_Selector_Tool_Exact.html", days_ago=5, size_bytes=520_000, archetype="interactive_showcase")
            # 3. Cross-format revision pair (`manuscript2.docx` newer beats `manuscript.pdf` older)
            _insert_file(conn, fid="m4-ms-pdf", project_id="proj-m4-dedup", rel_path="Work/M4/paper_manuscript.pdf", days_ago=20, size_bytes=900_000, archetype="manuscript")
            _insert_file(conn, fid="m4-ms-doc2", project_id="proj-m4-dedup", rel_path="Work/M4/paper_manuscript2.docx", days_ago=4, size_bytes=950_000, archetype="manuscript")
            # 4. Raw-instrument multi-ext triplet inside cohesive subfolder -> collapses to 1 primary + 2 folded!
            for idx, ext_t in enumerate((".plf", ".jip", ".mdi")):
                _insert_file(
                    conn,
                    fid=f"m4-trip-{idx}",
                    project_id="proj-m4-dedup",
                    rel_path=f"Work/M4/xrd_run/1_Sample{ext_t}",
                    days_ago=9,
                    size_bytes=50_000 + idx * 1000,
                    modality="data",
                    archetype="raw_data",
                )
            conn.commit()

            invalidate_all_caches()
            pe = query_project_entries(conn, "proj-m4-dedup")
            assert pe is not None
            xrd_ent = next(e for e in pe["entries"] if e["title"] == "xrd_run")
            self.assertEqual(xrd_ent["primary_count"], 1)
            self.assertEqual(xrd_ent["versions_count"], 2)

            # `files?tab=adopted` collapses variant stems & cross-format pairs with `collapsed_versions`
            pf = query_project_files(conn, "proj-m4-dedup", tab="adopted", limit=50)
            assert pf is not None
            by_name = {it["name"]: it for it in pf["items"]}
            self.assertIn("Summary EP13 tuned with additions.pptx", by_name)
            self.assertNotIn("Summary EP13.pptx", by_name)
            self.assertEqual(by_name["Summary EP13 tuned with additions.pptx"]["version_count"], 3)
            self.assertEqual(by_name["Summary EP13 tuned with additions.pptx"]["collapsed_count"], 2)

            self.assertIn("Site2_Selector_Tool_Exact.html", by_name)
            self.assertNotIn("Site2_Selector_Tool.html", by_name)
            self.assertEqual(by_name["Site2_Selector_Tool_Exact.html"]["version_count"], 2)

            self.assertIn("paper_manuscript2.docx", by_name)
            self.assertNotIn("paper_manuscript.pdf", by_name)
            self.assertEqual(by_name["paper_manuscript2.docx"]["version_count"], 2)

            # 5. Sparse multi-repo infra with 3 nested `README.md` files deduplicates to 1 `README.md` + distinct files!
            _seed_workspace_and_project(
                conn,
                project_id="proj-sparse-readme",
                name="Sparse Multi-Repo",
                project_roots=["Repos/alpha", "Repos/beta", "Repos/gamma"],
                domain="infra",
            )
            for idx, sub_rm in enumerate(("Repos/alpha/README.md", "Repos/alpha/sub_a/README.md", "Repos/alpha/sub_b/README.md")):
                _insert_file(
                    conn,
                    fid=f"sr-rm-{idx}",
                    project_id="proj-sparse-readme",
                    rel_path=sub_rm,
                    days_ago=3 + idx,
                    is_canonical=0,
                    is_regenerable=1,
                    verification_tier="regenerable",
                    origin="external",
                    adoption_state="withdrawn",
                    metadata_json='{"deliverable_role":"vendored_env"}',
                )
            _insert_file(
                conn,
                fid="sr-toml",
                project_id="proj-sparse-readme",
                rel_path="Repos/alpha/pyproject.toml",
                days_ago=4,
                modality="code",
                is_canonical=0,
                is_regenerable=1,
                verification_tier="regenerable",
                origin="external",
                adoption_state="withdrawn",
                metadata_json='{"deliverable_role":"vendored_env"}',
            )
            _insert_file(conn, fid="sr-beta", project_id="proj-sparse-readme", rel_path="Repos/beta/README.md", days_ago=5)
            _insert_file(conn, fid="sr-gamma", project_id="proj-sparse-readme", rel_path="Repos/gamma/README.md", days_ago=6)
            conn.commit()

            invalidate_all_caches()
            pe_sr = query_project_entries(conn, "proj-sparse-readme")
            assert pe_sr is not None
            alpha_ent = next(e for e in pe_sr["entries"] if e["title"] == "alpha")
            alpha_names = [f["name"].lower() for f in alpha_ent["primary_files"]]
            self.assertEqual(alpha_names.count("readme.md"), 1)
            self.assertIn("pyproject.toml", alpha_names)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 14. Candidate v2: Recent Simulation Visualizers, Figures & Author Scripts
    # -----------------------------------------------------------------------

    def test_recent_simulation_visualizer_figure_and_author_script_surfacing(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-sim-recent",
                name="Simulation Visualizer & Scripts",
                project_roots=["Work/SimStudy"],
            )
            # Older canonical markdown notes inside workstream
            _insert_file(conn, fid="sr-note", project_id="proj-sim-recent", rel_path="Work/SimStudy/model_a/notes.md", days_ago=40)
            # Recent (1d ago) simulation HTML visualizer + plot figure (is_regenerable=1, origin='simulation')
            _insert_file(
                conn,
                fid="sr-viz",
                project_id="proj-sim-recent",
                rel_path="Work/SimStudy/model_a/outputs/stage2_visualizer.html",
                days_ago=1,
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
                archetype="code",
                verification_tier="regenerable",
                adoption_state="proposed",
            )
            _insert_file(
                conn,
                fid="sr-fig",
                project_id="proj-sim-recent",
                rel_path="Work/SimStudy/model_a/outputs/figures/fig_stage2_scan.png",
                days_ago=1,
                modality="media",
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
                archetype="plot_figure",
                verification_tier="regenerable",
                adoption_state="proposed",
            )
            # Non-process author plot script (is_regenerable=1, origin='simulation', archetype='code')
            _insert_file(
                conn,
                fid="sr-py",
                project_id="proj-sim-recent",
                rel_path="Work/SimStudy/model_a/build_fig1.py",
                days_ago=2,
                modality="code",
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
                archetype="code",
                verification_tier="regenerable",
                adoption_state="proposed",
            )
            # Process / hidden-dir HTML & script MUST stay blocked!
            _insert_file(
                conn,
                fid="sr-tmp-html",
                project_id="proj-sim-recent",
                rel_path="Work/SimStudy/model_a/tmp/preview.html",
                days_ago=0.5,
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
                archetype="code",
                verification_tier="regenerable",
                adoption_state="proposed",
            )
            _insert_file(
                conn,
                fid="sr-dot-py",
                project_id="proj-sim-recent",
                rel_path="Work/SimStudy/model_a/.hidden_cache/helper.py",
                days_ago=0.5,
                modality="code",
                is_canonical=0,
                is_regenerable=1,
                origin="simulation",
                archetype="code",
                verification_tier="regenerable",
                adoption_state="proposed",
            )
            conn.commit()

            invalidate_all_caches()
            pe = query_project_entries(conn, "proj-sim-recent")
            assert pe is not None
            model_ent = next(e for e in pe["entries"] if e["title"] == "model_a")
            prim_ids = {f["file_id"] for f in model_ent["primary_files"]}
            self.assertIn("sr-viz", prim_ids)
            self.assertIn("sr-fig", prim_ids)
            self.assertIn("sr-py", prim_ids)
            self.assertNotIn("sr-tmp-html", prim_ids)
            self.assertNotIn("sr-dot-py", prim_ids)

            det = query_project_detail(conn, "proj-sim-recent")
            assert det is not None
            det_rec_ids = {f["id"] for f in det["recent_files"]}
            self.assertIn("sr-viz", det_rec_ids)
            self.assertIn("sr-fig", det_rec_ids)
            self.assertNotIn("sr-tmp-html", det_rec_ids)

            with TestClient(create_app(db_path=self.db_path, enable_watcher=False)) as client:
                ov = client.get("/api/overview").json()
                ov_ids = {f["id"] for f in ov.get("recent_canonical_files", [])}
                self.assertIn("sr-viz", ov_ids)
                self.assertIn("sr-fig", ov_ids)
                self.assertNotIn("sr-tmp-html", ov_ids)
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # 15. SEV-0 Regression Guard: User `file_decisions` Strictly Project-Scoped
    # -----------------------------------------------------------------------

    def test_user_file_decisions_never_leak_across_projects(self) -> None:
        conn = get_connection(self.db_path)
        try:
            _seed_workspace_and_project(
                conn,
                project_id="proj-iso-alpha",
                name="Isolated Project Alpha",
                project_roots=["Work/Alpha"],
            )
            _seed_workspace_and_project(
                conn,
                project_id="proj-iso-beta",
                name="Isolated Project Beta",
                project_roots=["Work/Beta"],
            )
            _insert_file(conn, fid="iso-a-pin", project_id="proj-iso-alpha", rel_path="Work/Alpha/Alpha_Approved_Report.pdf", days_ago=2, archetype="manuscript")
            _insert_file(conn, fid="iso-b-doc", project_id="proj-iso-beta", rel_path="Work/Beta/Beta_Primary_Manuscript.pdf", days_ago=3, archetype="manuscript", adoption_state="submitted")
            conn.commit()

            # Pin `iso-a-pin` inside `proj-iso-alpha` via user file_decision
            record_file_decision(
                conn,
                "iso-a-pin",
                review_state="verified",
                adoption_state="submitted",
                note="Confirmed final report for Alpha",
            )
            invalidate_all_caches()

            st_alpha = query_project_structure(conn, "proj-iso-alpha")
            st_beta = query_project_structure(conn, "proj-iso-beta")
            assert st_alpha is not None and st_beta is not None

            alpha_kr_ids = [kr["file_id"] for kr in st_alpha["key_results"]]
            beta_kr_ids = [kr["file_id"] for kr in st_beta["key_results"]]
            beta_branch_ids = [c["file_id"] for b in st_beta["branches"] for c in b["face_up_cards"]]
            beta_entry_ids = [f["file_id"] for e in st_beta["entries"] for f in e["primary_files"]]

            self.assertIn("iso-a-pin", alpha_kr_ids)
            self.assertNotIn("iso-a-pin", beta_kr_ids)
            self.assertNotIn("iso-a-pin", beta_branch_ids)
            self.assertNotIn("iso-a-pin", beta_entry_ids)
            self.assertIn("iso-b-doc", beta_kr_ids)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
