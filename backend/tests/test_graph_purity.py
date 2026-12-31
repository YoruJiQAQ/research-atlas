"""Automated regression tests for Constellation Graph purity and auto-discovery guardrails.

Covers:
  1. Legacy `_index_zotero_optional()` never writes `cites_zotero` / `concept` edges even when a
     readable `zotero.sqlite` exists, and proactively purges stray legacy rows.
  2. `query_constellation_graph()` and `GET /api/graph` exclude `concept` / `zotero:*` nodes and
     edges by default (`include_concepts=False`), while allowing explicit opt-in (`include_concepts=True`).
  3. `auto_discover_unrecognized_projects()` rejects paper-title, literature, single-paper, MinerU,
     Zotero storage, web-snapshot, and temp/scratch folders while accepting genuine multi-file
     user research and general software project directories.
  4. Live DB read-only sanity check (when `%LOCALAPPDATA%/ResearchAtlas/atlas.db` exists).
"""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from research_atlas import agent_indexer
from research_atlas.api import create_app, query_constellation_graph
from research_atlas.config import DEFAULT_CORPUS_WORKSPACE_ID, DEFAULT_DB_PATH
from research_atlas.schema import get_connection, init_db, utc_now_iso
from research_atlas.taxonomy import (
    _should_reject_auto_discover_folder,
    auto_discover_unrecognized_projects,
)


def _create_fake_zotero_db(zdb_path: Path) -> None:
    """Create a minimal Zotero-compatible SQLite DB with generic sample paper titles."""
    zconn = sqlite3.connect(str(zdb_path))
    try:
        zconn.executescript(
            """
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, key TEXT NOT NULL);
            CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT NOT NULL);
            CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE itemData (itemID INTEGER NOT NULL, fieldID INTEGER NOT NULL, valueID INTEGER NOT NULL);
            INSERT INTO fields (fieldID, fieldName) VALUES (1, 'title');
            INSERT INTO items (itemID, key) VALUES
                (1, 'ITEM0001'),
                (2, 'ITEM0002'),
                (3, 'ITEM0003'),
                (4, 'ITEM0004'),
                (5, 'ITEM0005');
            INSERT INTO itemDataValues (valueID, value) VALUES
                (1, 'Thermal transport kinetics in layered thin films'),
                (2, 'Smith et al. - 2018 - Numerical stability of finite volume solvers.pdf'),
                (3, 'High-resolution microscopy of catalytic nanoparticles'),
                (4, 'Automated indexing for multi-workspace knowledge graphs'),
                (5, 'Benchmarking local full-text search engines');
            INSERT INTO itemData (itemID, fieldID, valueID) VALUES
                (1, 1, 1), (2, 1, 2), (3, 1, 3), (4, 1, 4), (5, 1, 5);
            """
        )
        zconn.commit()
    finally:
        zconn.close()


def _init_seeded_temp_db(tmp_dir: Path) -> Path:
    """Create an isolated temp DB with 3 synthetic research projects and 2 project-to-project edges."""
    db_path = tmp_dir / "atlas_test.db"
    init_db(db_path)
    conn = get_connection(db_path, read_only=False)
    try:
        now = utc_now_iso()
        for pid, name, short_lbl in (
            ("project-alpha", "Project Alpha Study", "Alpha"),
            ("project-beta", "Project Beta Modeling", "Beta"),
            ("project-gamma", "Project Gamma Validation", "Gamma"),
        ):
            conn.execute(
                """
                INSERT OR REPLACE INTO projects (
                    id, workspace_id, parent_id, name, short_label, summary, ownership,
                    status, domain, verify_tier, is_pinned, open_loop_score,
                    open_loops_json, tags_json, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, 'Synthetic project for graph purity tests',
                          'own_primary', 'active', 'research', 0.90, 0, 0.3, '[]', '["demo"]', ?, ?);
                """,
                (pid, DEFAULT_CORPUS_WORKSPACE_ID, name, short_lbl, now, now),
            )
        conn.execute(
            """
            INSERT INTO knowledge_edges (
                source_kind, source_id, target_kind, target_id,
                edge_type, label, weight, evidence_anchor, valid_at, created_at
            ) VALUES
                ('project', 'project-alpha', 'project', 'project-beta', 'supports', 'Alpha feeds Beta', 0.9, 'seed', ?, ?),
                ('project', 'project-beta', 'project', 'project-gamma', 'verifies', 'Beta verified by Gamma', 0.85, 'seed', ?, ?);
            """,
            (now, now, now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


class TestGraphPurity(unittest.TestCase):
    # -----------------------------------------------------------------------
    # 1. Retired `_index_zotero_optional()` Guardrail & Proactive Purge
    # -----------------------------------------------------------------------

    def test_index_zotero_optional_disabled_and_purges_legacy_edges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            db_path = _init_seeded_temp_db(tmp_path)
            fake_zotero_home = tmp_path / "zotero_home"
            fake_zotero_home.mkdir(parents=True, exist_ok=True)
            _create_fake_zotero_db(fake_zotero_home / "zotero.sqlite")

            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                baseline_proj_edges = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM knowledge_edges WHERE source_kind = 'project' AND target_kind = 'project';"
                    ).fetchone()[0]
                )
                self.assertEqual(baseline_proj_edges, 2)

                # Inject legacy Zotero concept edges + companion edge_evidence row
                cur = conn.execute(
                    """
                    INSERT INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, created_at
                    ) VALUES ('project', 'project-alpha', 'concept', 'zotero:ITEM0001',
                              'cites_zotero', 'Legacy Zotero paper 1', 0.70,
                              'zotero://select/library/items/ITEM0001', ?, ?);
                    """,
                    (now, now),
                )
                legacy_eid = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, created_at
                    ) VALUES ('project', 'project-beta', 'concept', 'zotero:ITEM0002',
                              'cites_zotero', 'Smith et al. - 2018 - Solver.pdf', 0.70,
                              'zotero://select/library/items/ITEM0002', ?, ?);
                    """,
                    (now, now),
                )
                conn.execute(
                    """
                    INSERT INTO edge_evidence (
                        edge_id, evidence_tier, source_kind, source_id, title, detail, occurred_at
                    ) VALUES (?, 'inferred_evidence', 'concept', 'zotero:ITEM0001',
                              'Legacy Zotero paper 1', 'legacy test', ?);
                    """,
                    (legacy_eid, now),
                )
                conn.commit()

                with patch.object(agent_indexer, "ZOTERO_HOME", fake_zotero_home):
                    linked, status = agent_indexer._index_zotero_optional(conn)
                    self.assertEqual(linked, 0)
                    self.assertEqual(status, "disabled_by_paper_library")

                    # Second run with readable zotero.sqlite still writes 0 edges
                    linked2, status2 = agent_indexer._index_zotero_optional(conn)
                    self.assertEqual(linked2, 0)
                    self.assertEqual(status2, "disabled_by_paper_library")

                rem_cites = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM knowledge_edges WHERE edge_type = 'cites_zotero';"
                    ).fetchone()[0]
                )
                rem_zotero_target = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM knowledge_edges WHERE LOWER(target_id) LIKE 'zotero:%' OR LOWER(source_id) LIKE 'zotero:%';"
                    ).fetchone()[0]
                )
                rem_ev = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM edge_evidence WHERE edge_id = ?;",
                        (legacy_eid,),
                    ).fetchone()[0]
                )
                after_proj_edges = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM knowledge_edges WHERE source_kind = 'project' AND target_kind = 'project';"
                    ).fetchone()[0]
                )
                self.assertEqual(rem_cites, 0)
                self.assertEqual(rem_zotero_target, 0)
                self.assertEqual(rem_ev, 0)
                self.assertEqual(after_proj_edges, baseline_proj_edges)
            finally:
                conn.close()

    def test_index_all_agents_return_shape_and_proactive_purge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            db_path = _init_seeded_temp_db(tmp_path)
            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, created_at
                    ) VALUES ('project', 'project-alpha', 'concept', 'zotero:ITEM0001',
                              'cites_zotero', 'Legacy Zotero paper', 0.70,
                              'zotero://select/library/items/ITEM0001', ?, ?);
                    """,
                    (now, now),
                )
                conn.commit()

                with (
                    patch.object(agent_indexer, "_index_antigravity", return_value=(12, 0, set())),
                    patch.object(agent_indexer, "_index_codex", return_value=(34, 0, set())),
                ):
                    res = agent_indexer.index_all_agents(conn)

                self.assertEqual(res["antigravity_convs"], 12)
                self.assertEqual(res["codex_convs"], 34)
                self.assertEqual(res["anchors_upserted"], 0)
                self.assertEqual(res["edges_upserted"], 0)
                self.assertEqual(res["zotero_status"], "disabled_by_paper_library")
                self.assertIn("elapsed_s", res)

                rem = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM knowledge_edges WHERE edge_type = 'cites_zotero';"
                    ).fetchone()[0]
                )
                self.assertEqual(rem, 0)
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 2. `query_constellation_graph()` & `GET /api/graph` Concept Isolation
    # -----------------------------------------------------------------------

    def test_constellation_graph_excludes_concepts_and_zotero_by_default(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            db_path = _init_seeded_temp_db(tmp_path)
            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO knowledge_edges (
                        source_kind, source_id, target_kind, target_id,
                        edge_type, label, weight, evidence_anchor, valid_at, created_at
                    ) VALUES
                        ('project', 'project-alpha', 'concept', 'zotero:ITEM0001',
                         'cites_zotero', 'Polluting Zotero Paper', 0.70,
                         'zotero://select/library/items/ITEM0001', ?, ?),
                        ('project', 'project-beta', 'concept', 'concept:solver_stability',
                         'relates_to', 'Solver Stability', 0.80, 'manual', ?, ?),
                        ('concept', 'concept:thermal_transport', 'project', 'project-gamma',
                         'relates_to', 'Thermal Transport', 0.75, 'manual', ?, ?);
                    """,
                    (now, now, now, now, now, now),
                )
                conn.commit()

                # Default query_constellation_graph() must emit 0 concept / zotero:* nodes or edges
                graph_default = query_constellation_graph(conn, domain="research")
                nodes = graph_default["nodes"]
                edges = graph_default["edges"]
                node_ids = {str(n["id"]) for n in nodes}

                project_nodes = [n for n in nodes if n["kind"] == "project"]
                concept_nodes = [n for n in nodes if n["kind"] == "concept"]
                zotero_nodes = [n for n in nodes if str(n["id"]).lower().startswith("zotero:")]
                self.assertEqual(len(project_nodes), 3)
                self.assertEqual(concept_nodes, [])
                self.assertEqual(zotero_nodes, [])

                for e in edges:
                    self.assertNotEqual(e["edge_type"], "cites_zotero")
                    self.assertFalse(str(e["source"]).lower().startswith("zotero:"))
                    self.assertFalse(str(e["target"]).lower().startswith("zotero:"))
                    self.assertIn(str(e["source"]), node_ids)
                    self.assertIn(str(e["target"]), node_ids)

                # Ego mode (hops=2) must also ignore concept / zotero:* nodes & edges by default
                ego_default = query_constellation_graph(
                    conn, project_id="project-alpha", hops=2, domain="research"
                )
                self.assertEqual([n for n in ego_default["nodes"] if n["kind"] == "concept"], [])
                self.assertEqual(
                    [n for n in ego_default["nodes"] if str(n["id"]).lower().startswith("zotero:")],
                    [],
                )

                # Explicit opt-in include_concepts=True still works if ever requested
                graph_opt_in = query_constellation_graph(
                    conn, domain="research", include_concepts=True
                )
                opt_in_concepts = {n["id"] for n in graph_opt_in["nodes"] if n["kind"] == "concept"}
                self.assertIn("zotero:ITEM0001", opt_in_concepts)
                self.assertIn("concept:solver_stability", opt_in_concepts)
                self.assertIn("concept:thermal_transport", opt_in_concepts)
            finally:
                conn.close()

            # Verify FastAPI route GET /api/graph defaults include_concepts=False
            app = create_app(db_path=db_path, enable_watcher=False)
            with TestClient(app) as client:
                resp = client.get("/api/graph")
                self.assertEqual(resp.status_code, 200)
                payload = resp.json()
                self.assertEqual(len([n for n in payload["nodes"] if n["kind"] == "project"]), 3)
                self.assertEqual([n for n in payload["nodes"] if n["kind"] == "concept"], [])
                self.assertEqual(
                    [n for n in payload["nodes"] if str(n["id"]).lower().startswith("zotero:")],
                    [],
                )

                resp_opt = client.get("/api/graph?include_concepts=true")
                self.assertEqual(resp_opt.status_code, 200)
                self.assertGreaterEqual(
                    len([n for n in resp_opt.json()["nodes"] if n["kind"] == "concept"]),
                    3,
                )

            # Wait for daemon preload thread to release SQLite file handle on Windows before tmpdir cleanup
            for t in threading.enumerate():
                if t.name == "atlas-search-preload" and t.is_alive():
                    t.join(timeout=10.0)

    # -----------------------------------------------------------------------
    # 3. `auto_discover_unrecognized_projects()` Guardrails (Research + General)
    # -----------------------------------------------------------------------

    def test_auto_discover_rejects_papers_mineru_zotero_temp_and_accepts_real_projects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            db_path = tmp_path / "discover_test.db"
            init_db(db_path)

            ws_id = "test-corpus"
            corpus_root = tmp_path / "corpus"
            research_dir = corpus_root / "Research"
            research_dir.mkdir(parents=True, exist_ok=True)

            def _make_files(folder: Path, files: dict[str, str]) -> Path:
                folder.mkdir(parents=True, exist_ok=True)
                for rel, body in files.items():
                    fp = folder / rel
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_text(body, encoding="utf-8")
                return folder

            # --- Folders that MUST BE REJECTED ---
            rejected_folders = [
                # 1. Citation folder ("Author et al. - YYYY - ...")
                _make_files(
                    research_dir / "Smith et al. - 2018 - Numerical stability of iterative solvers",
                    {"Smith2018.pdf": "%PDF-1.4", "notes.md": "# notes", "plot.py": "print(1)"},
                ),
                # 2. Citation folder ("Author - YYYY - Title")
                _make_files(
                    research_dir / "Jones - 2022 - Survey of distributed storage engines",
                    {"jones2022.pdf": "%PDF-1.4", "summary.md": "summary"},
                ),
                # 3. Long raw English paper-title folder
                _make_files(
                    research_dir / "Effect of boundary conditions on convergence of iterative matrix solvers in practice",
                    {"paper.pdf": "%PDF-1.4", "abstract.txt": "abstract", "fig1.png": "png"},
                ),
                # 4. Literature collection folder names
                _make_files(corpus_root / "Articles", {"a.pdf": "%PDF", "b.pdf": "%PDF", "index.xlsx": "x"}),
                _make_files(research_dir / "literature", {"a.pdf": "%PDF", "summary.docx": "x"}),
                _make_files(research_dir / "参考", {"ref1.pdf": "%PDF", "notes.docx": "x"}),
                _make_files(research_dir / "文献库", {"ref1.pdf": "%PDF", "notes.py": "x"}),
                # 5. MinerU named folder & benign-named MinerU parse output
                _make_files(
                    research_dir / "mineru_output",
                    {"full.md": "# parsed", "doc_content_list.json": "[]", "images/01.jpg": "jpg"},
                ),
                _make_files(
                    research_dir / "parsed_paper_bundle",
                    {
                        "auto/paper_content_list.json": "[]",
                        "auto/paper_middle.json": "{}",
                        "auto/full.md": "# parsed",
                        "auto/images/fig1.jpg": "jpg",
                    },
                ),
                # 6. Zotero named folder & benign-named Zotero storage layout
                _make_files(
                    research_dir / "zotero_backup",
                    {"zotero.sqlite": "sqlite", "ITEM0001/paper.pdf": "%PDF"},
                ),
                _make_files(
                    research_dir / "local_item_cache",
                    {
                        "ITEM0001/paper1.pdf": "%PDF",
                        "ITEM0002/paper2.pdf": "%PDF",
                        ".zotero-ft-cache": "cache",
                    },
                ),
                # 7. Single-paper folder (benign name, 1 PDF + bib/notes)
                _make_files(
                    research_dir / "single_reference_drop",
                    {"ref2004.pdf": "%PDF-1.4", "ref2004.bib": "@article{}", "notes.md": "note"},
                ),
                # 8. Pure PDF dump (multiple PDFs + extracted images, 0 authored work)
                _make_files(
                    research_dir / "weekend_reading_pack",
                    {
                        "paper1.pdf": "%PDF",
                        "paper2.pdf": "%PDF",
                        "images/f1.png": "png",
                        "images/f2.png": "png",
                        "images/f3.png": "png",
                    },
                ),
                # 9. Zotero / browser web snapshot (`article.html` + `article_files/app.js`)
                _make_files(
                    research_dir / "saved_journal_webpage",
                    {
                        "article.html": "<html></html>",
                        "article_files/app.js": "console.log(1)",
                        "article_files/style.css": "body{}",
                    },
                ),
                # 10. Temp, scratch, OS defaults, empty, single-file & URL-encoded stray
                _make_files(research_dir / "tmp", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "_tmp_debug", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "scratch_exp", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "New folder", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "临时", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "Sample%20Study", {"a.py": "1", "b.py": "2"}),
                _make_files(research_dir / "empty_folder", {}),
                _make_files(research_dir / "single_file_only", {"todo.md": "only one file"}),
            ]

            # --- Genuine multi-file research & software projects that MUST BE ACCEPTED ---
            accepted_1 = _make_files(
                research_dir / "Signal_Processing_Pipeline_2027",
                {
                    "README.md": "# Signal Processing Pipeline",
                    "solver_driver.py": "def run(): pass\n",
                    "calibration_table.xlsx": "xlsx-bytes",
                    "background_paper.pdf": "%PDF-1.4",
                },
            )
            accepted_2 = _make_files(
                corpus_root / "Thermal_Model_Study",
                {
                    "manuscript_draft.docx": "docx",
                    "group_seminar.pptx": "pptx",
                    "thermal_curves.csv": "T,HF\n100,0.1\n",
                },
            )
            accepted_3 = _make_files(
                research_dir / "Project_Design_Notes",
                {
                    "README.md": "# Design Notes",
                    "architecture_notes.md": "# Architecture",
                    "experiment_matrix.md": "# Matrix",
                },
            )
            accepted_sw = _make_files(
                corpus_root / "web-analytics-service",
                {
                    "package.json": '{"name": "web-analytics-service"}',
                    "README.md": "# Web Analytics Service",
                    "src/app.ts": "export const start = () => true;\n",
                },
            )
            (accepted_sw / ".git").mkdir(exist_ok=True)

            # Spot-check rejection helper directly
            for rf in rejected_folders:
                rel = rf.relative_to(corpus_root).as_posix()
                rej, reason = _should_reject_auto_discover_folder(rf, rel)
                self.assertTrue(rej, f"Expected folder to be rejected: {rel}")
                self.assertIsNotNone(reason)

            for af in (accepted_1, accepted_2, accepted_3, accepted_sw):
                rel = af.relative_to(corpus_root).as_posix()
                rej, reason = _should_reject_auto_discover_folder(af, rel)
                self.assertFalse(rej, f"Expected real project folder to be accepted: {rel} (rejected: {reason})")

            conn = get_connection(db_path, read_only=False)
            try:
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO workspaces (
                        id, label, root_path, kind, domain, read_only, enabled, syncthing_detected, created_at
                    ) VALUES (?, 'Test Corpus', ?, 'corpus', 'research', 1, 1, 0, ?);
                    """,
                    (ws_id, str(corpus_root), now),
                )
                conn.commit()

                created = auto_discover_unrecognized_projects(conn, ws_id, corpus_root, domain="research")
                self.assertEqual(created, 4)

                discovered_paths = {
                    str(r["rel_path"])
                    for r in conn.execute(
                        "SELECT rel_path FROM project_paths WHERE workspace_id = ?;", (ws_id,)
                    ).fetchall()
                }
                self.assertEqual(
                    discovered_paths,
                    {
                        "Research/Signal_Processing_Pipeline_2027",
                        "Thermal_Model_Study",
                        "Research/Project_Design_Notes",
                        "web-analytics-service",
                    },
                )

                # Idempotency check: second call adds 0 duplicates
                created_again = auto_discover_unrecognized_projects(conn, ws_id, corpus_root, domain="research")
                self.assertEqual(created_again, 0)
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 4. Live DB Read-Only Graph Purity Invariant (when live DB exists)
    # -----------------------------------------------------------------------

    def test_live_db_graph_purity_invariant(self) -> None:
        if not DEFAULT_DB_PATH.exists():
            self.skipTest(f"Live DB not present at {DEFAULT_DB_PATH}")
        conn = get_connection(DEFAULT_DB_PATH, read_only=True)
        try:
            cites_zotero = int(
                conn.execute(
                    "SELECT COUNT(*) FROM knowledge_edges WHERE edge_type = 'cites_zotero';"
                ).fetchone()[0]
            )
            proj_research = int(
                conn.execute("SELECT COUNT(*) FROM projects WHERE domain = 'research';").fetchone()[0]
            )
            graph = query_constellation_graph(conn, domain="research")
            node_ids = {str(n["id"]) for n in graph["nodes"]}

            self.assertEqual(cites_zotero, 0)
            self.assertEqual(len([n for n in graph["nodes"] if n["kind"] == "project"]), proj_research)
            self.assertEqual([n for n in graph["nodes"] if n["kind"] == "concept"], [])
            self.assertEqual(
                [n for n in graph["nodes"] if str(n["id"]).lower().startswith("zotero:")],
                [],
            )
            for e in graph["edges"]:
                self.assertIn(str(e["source"]), node_ids)
                self.assertIn(str(e["target"]), node_ids)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
