"""Zero-PII unit & integration tests for Unified Artifact Families, Overrides, Lineage, Datasets & Media."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from research_atlas import artifact_families as af  # noqa: E402
from research_atlas import fs_indexer, media_indexer, thumb_engine  # noqa: E402
from research_atlas.schema import get_connection, init_db, utc_now_iso  # noqa: E402


def _seed_workspace_and_project(conn, ws_id: str = "ws-test", proj_id: str = "proj-alpha") -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO workspaces (id, label, root_path, kind, domain, read_only, enabled, created_at)
        VALUES (?, 'Test Workspace', '/tmp/test-ws', 'corpus', 'research', 1, 1, ?);
        """,
        (ws_id, now),
    )
    conn.execute(
        """
        INSERT INTO projects (id, workspace_id, name, short_label, domain, created_at, updated_at)
        VALUES (?, ?, 'Alpha Lab Project', 'Alpha Lab', 'research', ?, ?);
        """,
        (proj_id, ws_id, now, now),
    )
    conn.commit()


def _insert_file(
    conn,
    *,
    fid: str,
    ws_id: str = "ws-test",
    proj_id: str = "proj-alpha",
    rel_path: str,
    abs_path: str = "",
    size_bytes: int = 4096,
    mtime_iso: str = "2026-10-01T10:00:00Z",
    mtime_ns: int = 1_790_848_800_000_000_000,
    verification_tier: str = "canonical",
    verify_weight: float = 0.85,
    is_canonical: int = 1,
    is_regenerable: int = 0,
    archetype: str = "manuscript",
    modality: str = "doc",
    origin: str = "human",
    review_state: str = "unreviewed",
    version_state: str = "current",
    adoption_state: str = "proposed",
    full_sha256: str | None = None,
    content_hash: str | None = None,
) -> None:
    norm = rel_path.replace("\\", "/").strip("/")
    parent_dir = norm.rsplit("/", 1)[0] if "/" in norm else ""
    name = norm.rsplit("/", 1)[-1]
    ext = Path(name).suffix.lower()
    conn.execute(
        """
        INSERT INTO files (
            id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
            size_bytes, mtime_ns, mtime_iso, content_hash, full_sha256, archetype, modality,
            verification_tier, verify_weight, is_canonical, is_regenerable, is_excluded,
            one_line_abstract, metadata_json, indexed_at, origin, review_state, version_state, adoption_state
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '{}', ?, ?, ?, ?, ?);
        """,
        (
            fid,
            ws_id,
            proj_id,
            norm,
            abs_path or f"/tmp/test-ws/{norm}",
            parent_dir,
            name,
            ext,
            size_bytes,
            mtime_ns,
            mtime_iso,
            content_hash,
            full_sha256,
            archetype,
            modality,
            verification_tier,
            verify_weight,
            is_canonical,
            is_regenerable,
            utc_now_iso(),
            origin,
            review_state,
            version_state,
            adoption_state,
        ),
    )


class TestArtifactFamilies(unittest.TestCase):
    # -----------------------------------------------------------------------
    # 1. CJK + ASCII Version Normalization & Structural Sequence Protection
    # -----------------------------------------------------------------------

    def test_cjk_and_ascii_version_collapse_with_structural_protection(self) -> None:
        positive_pairs = [
            ("采购.xlsx", "采购1.xlsx", ".xlsx"),
            ("汇报.pptx", "汇报2.pptx", ".pptx"),
            ("总结.docx", "总结1.docx", ".docx"),
            ("实验记录.docx", "实验记录2.docx", ".docx"),
            ("采购表.xlsx", "采购表_2.xlsx", ".xlsx"),
            ("手册.pdf", "手册 - 副本.pdf", ".pdf"),
            ("质量核查_r07.md", "质量核查_r08.md", ".md"),
            ("report.docx", "report2.docx", ".docx"),
            ("proposal.docx", "proposal_v2.docx", ".docx"),
            ("script_v1_6.py", "script_v1_6_1.py", ".py"),
            ("Site3_2026-04-09_13-07-43.docx", "Site3_2026-04-09_13-11-31.docx", ".docx"),
        ]
        for fa, fb, ext in positive_pairs:
            ka = fs_indexer.compute_canonical_doc_family_keys(fa, ext)
            kb = fs_indexer.compute_canonical_doc_family_keys(fb, ext)
            self.assertIsNotNone(ka, f"Expected valid key for {fa}")
            self.assertIsNotNone(kb, f"Expected valid key for {fb}")
            self.assertEqual(ka[1], kb[1], f"Expected {fa} and {fb} to share trailing_num_base ({ka} vs {kb})")

        protected_pairs = [
            ("fig1.pdf", "fig2.pdf", ".pdf"),
            ("chap1.docx", "chap2.docx", ".docx"),
            ("site1.pdf", "site3.pdf", ".pdf"),
            ("sample1.xlsx", "sample4.xlsx", ".xlsx"),
            ("第1章.docx", "第2章.docx", ".docx"),
            ("图1.pdf", "图2.pdf", ".pdf"),
            ("点1.xlsx", "点3.xlsx", ".xlsx"),
            ("表1.xlsx", "表2.xlsx", ".xlsx"),
            ("零件1.py", "零件2.py", ".py"),
            ("讨论5th_20260129.pptx", "讨论6th_20260811.pptx", ".pptx"),
        ]
        for fa, fb, ext in protected_pairs:
            ka = fs_indexer.compute_canonical_doc_family_keys(fa, ext)
            kb = fs_indexer.compute_canonical_doc_family_keys(fb, ext)
            if ka is not None and kb is not None:
                self.assertNotEqual(ka[1], kb[1], f"Structural sequence pair MUST NOT merge: {fa} vs {fb}")

    # -----------------------------------------------------------------------
    # 2. Cross-Format Export & Same-Entity Companion Grouping in fs_indexer
    # -----------------------------------------------------------------------

    def test_lineage_cjk_cross_format_entity_and_junk_isolation(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            db_path = init_db(Path(td) / "atlas.db")
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_project(conn)
                # CJK 2-char numbered revision + summary companion
                _insert_file(conn, fid="f_buy0", rel_path="equipment/采购.xlsx", mtime_ns=100, mtime_iso="2026-09-01T10:00:00Z")
                _insert_file(conn, fid="f_buy1", rel_path="equipment/采购1.xlsx", mtime_ns=200, mtime_iso="2026-09-05T10:00:00Z")
                _insert_file(conn, fid="f_buys", rel_path="equipment/采购总结.xlsx", mtime_ns=250, mtime_iso="2026-09-06T10:00:00Z")

                # Cross-format .docx + .pdf + same-entity manual family
                _insert_file(conn, fid="f_dev_pdf", rel_path="equipment/FurnaceX.pdf", mtime_ns=150)
                _insert_file(conn, fid="f_dev_doc", rel_path="equipment/FurnaceX操作说明-AB.docx", mtime_ns=200)
                _insert_file(conn, fid="f_dev_exp", rel_path="equipment/FurnaceX操作说明-AB.pdf", mtime_ns=201)
                _insert_file(conn, fid="f_dev_emg", rel_path="equipment/FurnaceX操作应急处理-CD.docx", mtime_ns=210)
                # Unrelated equipment manual (must stay separate!)
                _insert_file(conn, fid="f_other", rel_path="equipment/SpectrometerZ User Guide.pdf", mtime_ns=220)

                # Cross-format .pptx + .pdf
                _insert_file(conn, fid="f_deck_ppt", rel_path="slides/review_deck.pptx", mtime_ns=300)
                _insert_file(conn, fid="f_deck_pdf", rel_path="slides/review_deck.pdf", mtime_ns=301)

                # AI/vendored/hidden dot-dir junk that MUST NOT create version clusters
                _insert_file(conn, fid="f_vend1", rel_path="pkg/packages/samplelib/mod1.py", mtime_ns=100)
                _insert_file(conn, fid="f_vend2", rel_path="pkg/packages/samplelib/mod2.py", mtime_ns=200)
                _insert_file(conn, fid="f_dot1", rel_path="work/.mse-plot/draft1.pdf", mtime_ns=100)
                _insert_file(conn, fid="f_dot2", rel_path="work/.mse-plot/draft2.pdf", mtime_ns=200)
                conn.commit()

                links, clusters, _sup_bytes, _samples = fs_indexer._detect_version_lineage(conn, "ws-test")
                conn.commit()
                self.assertGreaterEqual(links, 5)
                self.assertGreaterEqual(clusters, 3)

                # Verify CJK `采购1.xlsx` supersedes `采购.xlsx`
                sup_row = conn.execute(
                    "SELECT older_file_id, newer_file_id, relation FROM artifact_lineage WHERE older_file_id = 'f_buy0' AND relation = 'supersedes';"
                ).fetchone()
                self.assertIsNotNone(sup_row)
                self.assertEqual(sup_row["newer_file_id"], "f_buy1")

                # Verify `f_buy0` demoted to superseded while `f_dev_doc` (.docx companion of .pdf) stays is_canonical=1!
                f_buy0 = conn.execute("SELECT is_canonical, verification_tier, version_group_id FROM files WHERE id = 'f_buy0';").fetchone()
                self.assertEqual(f_buy0["is_canonical"], 0)
                self.assertEqual(f_buy0["verification_tier"], "superseded")
                self.assertTrue(f_buy0["version_group_id"])

                f_dev_doc = conn.execute("SELECT is_canonical, verification_tier, version_group_id FROM files WHERE id = 'f_dev_doc';").fetchone()
                f_dev_exp = conn.execute("SELECT is_canonical, verification_tier, version_group_id FROM files WHERE id = 'f_dev_exp';").fetchone()
                self.assertEqual(f_dev_doc["is_canonical"], 1, "Editable .docx source MUST stay canonical in format_companion pair")
                self.assertEqual(f_dev_doc["verification_tier"], "canonical")
                self.assertEqual(f_dev_doc["version_group_id"], f_dev_exp["version_group_id"])

                # Verify .pptx + .pdf linked as format_companion
                deck_rel = conn.execute(
                    "SELECT relation FROM artifact_lineage WHERE (older_file_id='f_deck_ppt' AND newer_file_id='f_deck_pdf') OR (older_file_id='f_deck_pdf' AND newer_file_id='f_deck_ppt');"
                ).fetchone()
                self.assertIsNotNone(deck_rel)
                self.assertEqual(deck_rel["relation"], "format_companion")

                # Verify FurnaceX family links via entity_companion while SpectrometerZ stays independent
                ent_rows = conn.execute(
                    "SELECT older_file_id, newer_file_id FROM artifact_lineage WHERE relation = 'entity_companion';"
                ).fetchall()
                ent_ids = {r["older_file_id"] for r in ent_rows} | {r["newer_file_id"] for r in ent_rows}
                self.assertIn("f_dev_pdf", ent_ids)
                self.assertIn("f_dev_emg", ent_ids)
                self.assertNotIn("f_other", ent_ids)

                # Verify vendored & hidden dot-dir files produced ZERO lineage links
                junk_links = conn.execute(
                    "SELECT COUNT(*) FROM artifact_lineage WHERE older_file_id IN ('f_vend1','f_vend2','f_dot1','f_dot2') OR newer_file_id IN ('f_vend1','f_vend2','f_dot1','f_dot2');"
                ).fetchone()[0]
                self.assertEqual(junk_links, 0)
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 3. Small-Doc (>=512 B) Exact SHA-256 Duplicate Detection & Signal Rollup
    # -----------------------------------------------------------------------

    def test_small_doc_duplicate_detection_and_signal_only_rollup(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            f1 = root / "docs" / "guide.md"
            f2 = root / "backup" / "guide_copy.md"
            f1.parent.mkdir(parents=True, exist_ok=True)
            f2.parent.mkdir(parents=True, exist_ok=True)
            payload = ("# Instrumentation Guide\n" + "Calibration notes line.\n" * 40).encode("utf-8")
            self.assertGreater(len(payload), 512)
            self.assertLess(len(payload), 102_400)
            f1.write_bytes(payload)
            f2.write_bytes(payload)

            db_path = init_db(root / "atlas.db")
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_project(conn)
                now_dt = datetime.now(timezone.utc)
                old_dt = now_dt - timedelta(days=45)
                recent_dt = now_dt - timedelta(hours=3)

                _insert_file(
                    conn,
                    fid="f_orig",
                    rel_path="docs/guide.md",
                    abs_path=str(f1),
                    size_bytes=len(payload),
                    mtime_iso=old_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    mtime_ns=int(old_dt.timestamp() * 1e9),
                )
                _insert_file(
                    conn,
                    fid="f_dup",
                    rel_path="backup/guide_copy.md",
                    abs_path=str(f2),
                    size_bytes=len(payload),
                    mtime_iso=recent_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    mtime_ns=int(recent_dt.timestamp() * 1e9),
                )
                # Fresh AI junk, runtime logs, build/staging/unpacked outputs & lockfiles MUST NOT hijack last_activity_at!
                for jfid, jrel, jreg, jtier in (
                    ("f_junk", "work/svg_final/01_cover.svg", 1, "regenerable"),
                    ("f_dll", "bin/helper.dll", 0, "canonical"),
                    ("f_log", "logs/desktop-2026-12-30.log", 0, "canonical"),
                    ("f_log_png", "logs/error_screenshot.png", 0, "canonical"),
                    ("f_dist", "frontend/dist/index.js", 0, "canonical"),
                    ("f_unpacked", "release/win-unpacked/app.asar", 0, "canonical"),
                    ("f_staging", "staging/bundle.js", 0, "canonical"),
                    ("f_backups", "backups/old_state.json", 0, "canonical"),
                    ("f_lock", "package-lock.json", 0, "canonical"),
                ):
                    _insert_file(
                        conn,
                        fid=jfid,
                        rel_path=jrel,
                        size_bytes=2048,
                        mtime_iso=recent_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        mtime_ns=int(recent_dt.timestamp() * 1e9),
                        is_regenerable=jreg,
                        verification_tier=jtier,
                    )
                conn.commit()

                # Also verify media spam filter blocks logs/*.png, backups/, staging/, win-unpacked/, dist/
                self.assertTrue(media_indexer._is_media_spam_path("logs/error_screenshot.png"))
                self.assertTrue(media_indexer._is_media_spam_path("release/win-unpacked/icon.png"))
                self.assertTrue(media_indexer._is_media_spam_path("frontend/dist/hero.png"))
                self.assertTrue(media_indexer._is_media_spam_path("staging/preview.png"))
                self.assertTrue(media_indexer._is_media_spam_path("backups/shot.png"))

                dup_res = fs_indexer._detect_duplicates(conn, "ws-test")
                conn.commit()
                self.assertEqual(dup_res["dup_groups"], 1, "<100KiB non-regenerable markdown duplicate must be detected")
                self.assertEqual(dup_res["extra_files"], 1)

                dup_state = conn.execute("SELECT version_state FROM files WHERE id = 'f_dup';").fetchone()["version_state"]
                self.assertEqual(dup_state, "duplicate")

                fs_indexer._rollup_project_stats(conn, "ws-test")
                conn.commit()
                prow = conn.execute("SELECT velocity_7d, last_activity_at, sparkline_30d_json FROM projects WHERE id = 'proj-alpha';").fetchone()
                # Only `f_orig` (45d ago) is a clean signal file; recent junk/duplicate/dll must NOT create fake 7d activity!
                self.assertEqual(prow["velocity_7d"], 0)
                self.assertEqual(sum(json.loads(prow["sparkline_30d_json"])), 0)
                self.assertEqual(prow["last_activity_at"], old_dt.strftime("%Y-%m-%dT%H:%M:%SZ"))
            finally:
                conn.close()

    # -----------------------------------------------------------------------
    # 4. Persistent Human/Agent Overrides (`human > agent > auto`) Across All Surfaces
    # -----------------------------------------------------------------------

    def test_persistent_overrides_propagate_across_lineage_datasets_and_media(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            p_csv = root / "exp" / "热响应曲线.csv"
            p_auto = root / "exp" / "热响应曲线_fit.png"
            p_custom = root / "exp" / "custom_companion.png"
            p_csv.parent.mkdir(parents=True, exist_ok=True)
            for p in (p_csv, p_auto, p_custom):
                p.write_bytes(b"placeholder-bytes" * 40)

            db_path = init_db(root / "atlas.db")
            conn = get_connection(db_path, read_only=False)
            try:
                _seed_workspace_and_project(conn)
                af.ensure_artifact_overrides_table(conn)

                # Two files with different stems merged by human project_entry + one file split out
                _insert_file(conn, fid="f_a", rel_path="docs/spec_alpha.docx", mtime_ns=100)
                _insert_file(conn, fid="f_b", rel_path="docs/appendix_beta.pdf", mtime_ns=200)
                _insert_file(conn, fid="f_c1", rel_path="docs/notes.md", mtime_ns=100)
                _insert_file(conn, fid="f_c2", rel_path="docs/notes2.md", mtime_ns=200)
                # Non-destructive hidden_from_kr vs destructive rejected_noise
                _insert_file(conn, fid="f_hide_kr", rel_path="docs/valid_summary.pdf", mtime_ns=300)
                _insert_file(conn, fid="f_rej_noise", rel_path="docs/scratch_dump.pdf", mtime_ns=310)
                # Dataset + auto plot + human-pinned companion plot
                _insert_file(conn, fid="f_ds", rel_path="exp/热响应曲线.csv", abs_path=str(p_csv), mtime_ns=400, modality="data")
                _insert_file(conn, fid="f_plt_auto", rel_path="exp/热响应曲线_fit.png", abs_path=str(p_auto), mtime_ns=401, modality="media")
                _insert_file(conn, fid="f_plt_human", rel_path="exp/custom_companion.png", abs_path=str(p_custom), mtime_ns=402, modality="media")

                # Media assets for multi-format figure collapse & human override propagation
                _insert_file(conn, fid="f_fig_png", rel_path="figs/fig3_spectrum.png", size_bytes=20000, modality="media")
                _insert_file(conn, fid="f_fig_svg", rel_path="figs/fig3_spectrum.svg", size_bytes=12000, modality="media")
                _insert_file(conn, fid="f_fig_tif", rel_path="figs/fig3_spectrum_600dpi.tiff", size_bytes=50000, modality="media")
                _insert_file(conn, fid="f_fig_spam", rel_path="figs/.mse-plot/fig3_tmp.png", size_bytes=5000, modality="media")
                for mid, fid_m, fmt_m in (
                    ("m_png", "f_fig_png", "png"),
                    ("m_svg", "f_fig_svg", "svg"),
                    ("m_tif", "f_fig_tif", "tiff"),
                    ("m_spam", "f_fig_spam", "png"),
                ):
                    conn.execute(
                        """
                        INSERT INTO media_assets (id, file_id, workspace_id, project_id, modality, format, indexed_at)
                        VALUES (?, ?, 'ws-test', 'proj-alpha', 'figure', ?, ?);
                        """,
                        (mid, fid_m, fmt_m, utc_now_iso()),
                    )

                # Agent entry vs human override precedence test:
                # 1) Human project_entry merges f_a + f_b with f_a as representative
                conn.execute(
                    """
                    INSERT INTO project_entries (
                        id, project_id, entry_key, title, origin, is_pinned, representative_file_id,
                        member_file_ids_json, created_at, updated_at
                    ) VALUES ('ent-1', 'proj-alpha', 'spec_bundle', 'Spec Bundle', 'human', 1, 'f_a', '["f_a","f_b"]', ?, ?);
                    """,
                    (utc_now_iso(), utc_now_iso()),
                )
                # 2) Human artifact_override splits f_c2 so notes.md and notes2.md do NOT auto-merge
                conn.execute(
                    """
                    INSERT INTO artifact_overrides (file_id, split_isolated, origin, updated_at)
                    VALUES ('f_c2', 1, 'human', ?);
                    """,
                    (utc_now_iso(),),
                )
                # 3) Human companion_file_id overrides dataset-to-plot pairing for f_ds -> f_plt_human
                conn.execute(
                    """
                    INSERT INTO artifact_overrides (file_id, companion_file_id, origin, updated_at)
                    VALUES ('f_ds', 'f_plt_human', 'human', ?);
                    """,
                    (utc_now_iso(),),
                )
                # 4) file_decisions: hidden_from_kr (non-destructive) vs rejected_noise (destructive)
                conn.execute(
                    """
                    INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
                    VALUES ('f_hide_kr', 'unreviewed', 'hidden_from_kr', 'hide from kr only', ?, 'user');
                    """,
                    (utc_now_iso(),),
                )
                conn.execute(
                    """
                    INSERT INTO file_decisions (file_id, review_state, adoption_state, note, decided_at, source)
                    VALUES ('f_rej_noise', 'rejected', 'rejected_noise', 'junk dump', ?, 'user');
                    """,
                    (utc_now_iso(),),
                )
                conn.commit()

                # Check OverrideRegistry authority & semantics
                reg = af.load_override_registry(conn, workspace_id="ws-test")
                self.assertIn("project_entries", reg.sources_loaded)
                self.assertIn("file_decisions", reg.sources_loaded)
                self.assertIn("artifact_overrides", reg.sources_loaded)
                self.assertTrue(reg.is_human_or_agent_pinned("f_a"))
                self.assertFalse(reg.is_rejected("f_hide_kr"), "hidden_from_kr must stay non-destructive")
                self.assertTrue(reg.is_rejected("f_rej_noise"))

                # Verify thumb_engine.infer_file_role_and_summary respects hidden_from_kr vs rejected_noise
                role_hide, _, _ = thumb_engine.infer_file_role_and_summary(
                    {"name": "valid_summary.pdf", "rel_path": "docs/valid_summary.pdf", "ext": ".pdf", "adoption_state": "hidden_from_kr", "is_canonical": 1}
                )
                role_rej, _, _ = thumb_engine.infer_file_role_and_summary(
                    {"name": "scratch_dump.pdf", "rel_path": "docs/scratch_dump.pdf", "ext": ".pdf", "review_state": "rejected", "adoption_state": "rejected_noise", "is_canonical": 1}
                )
                self.assertNotEqual(role_hide, "ai_process_junk")
                self.assertEqual(role_rej, "ai_process_junk")

                # Verify lineage honors human merge (f_a + f_b) and human split (f_c1 != f_c2)
                fs_indexer._detect_version_lineage(conn, "ws-test")
                conn.commit()
                vga = conn.execute("SELECT version_group_id FROM files WHERE id = 'f_a';").fetchone()[0]
                vgb = conn.execute("SELECT version_group_id FROM files WHERE id = 'f_b';").fetchone()[0]
                self.assertTrue(vga and vga == vgb, "Human merge must unify version_group_id")
                vgc1 = conn.execute("SELECT version_group_id FROM files WHERE id = 'f_c1';").fetchone()[0]
                vgc2 = conn.execute("SELECT version_group_id FROM files WHERE id = 'f_c2';").fetchone()[0]
                self.assertEqual(vgc1, "")
                self.assertEqual(vgc2, "")

                # Verify thumb_engine.find_paired_plot_file_row honors human companion override
                paired = thumb_engine.find_paired_plot_file_row(
                    conn,
                    file_id="f_ds",
                    project_id="proj-alpha",
                    name="热响应曲线.csv",
                    rel_path="exp/热响应曲线.csv",
                    parent_dir="exp",
                )
                self.assertIsNotNone(paired)
                self.assertEqual(paired["id"], "f_plt_human")

                # Remove human override and verify CJK auto dataset-to-plot matching picks `热响应曲线_fit.png`!
                conn.execute("DELETE FROM artifact_overrides WHERE file_id = 'f_ds';")
                conn.commit()
                paired_auto = thumb_engine.find_paired_plot_file_row(
                    conn,
                    file_id="f_ds",
                    project_id="proj-alpha",
                    name="热响应曲线.csv",
                    rel_path="exp/热响应曲线.csv",
                    parent_dir="exp",
                )
                self.assertIsNotNone(paired_auto)
                self.assertEqual(paired_auto["id"], "f_plt_auto")

                # Verify media_indexer.build_organic_media_view filters `.mse-plot` spam AND collapses fig3.{png,svg,600dpi.tiff} -> 1 FOV!
                view = media_indexer.build_organic_media_view(conn, project_id="proj-alpha")
                self.assertEqual(view["total_fovs"], 1, f"Expected 1 collapsed figure family, got {view['fov_groups']}")
                self.assertEqual(view["total_assets"], 3, "Spam .mse-plot image must be excluded; 3 figure formats grouped")
                self.assertEqual(view["fov_groups"][0]["channel_count"], 3)
            finally:
                conn.close()

    def test_authority_precedence_human_beats_agent(self) -> None:
        reg = af.OverrideRegistry()
        af._merge_file_override(reg, "f1", authority="agent", role_override="ai_useful_draft", is_rejected=True)
        af._merge_file_override(reg, "f1", authority="human", role_override="core_deliverable", is_pinned_canonical=True)
        # Subsequent lower-authority agent write MUST NOT overwrite human decision
        af._merge_file_override(reg, "f1", authority="agent", role_override="ai_process_junk", is_rejected=True)
        ov = reg.get("f1")
        self.assertIsNotNone(ov)
        self.assertEqual(ov.authority, "human")
        self.assertEqual(ov.role_override, "core_deliverable")
        self.assertTrue(ov.is_pinned_canonical)
        self.assertFalse(ov.is_rejected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
