"""Comprehensive zero-PII tests for WebApp purity, blank-preview rejection, real HTML thumbs & unlimited multi-page peeks."""

from __future__ import annotations

import hashlib
import io
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from research_atlas import apps_hub, search_engine, thumb_engine, webapp_previews
from research_atlas.schema import ensure_migrations, get_connection, init_db, utc_now_iso


def _make_rich_png(path: Path, *, bg: tuple[int, int, int] = (24, 32, 48)) -> Path:
    im = Image.new("RGB", (640, 400), bg)
    draw = ImageDraw.Draw(im)
    draw.rectangle([20, 20, 620, 80], fill=(14, 165, 164))
    draw.rectangle([20, 100, 300, 360], fill=(245, 158, 11))
    draw.ellipse([340, 120, 580, 360], fill=(59, 130, 246), outline=(255, 255, 255), width=4)
    im.save(path, format="PNG")
    return path


def _make_blank_png(path: Path, *, color: tuple[int, int, int] = (255, 255, 255)) -> Path:
    im = Image.new("RGB", (640, 400), color)
    im.save(path, format="PNG")
    return path


def _make_synthetic_pptx(path: Path, slide_count: int = 12) -> Path:
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>',
        )
        for i in range(1, slide_count + 1):
            zf.writestr(
                f"ppt/slides/slide{i}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Synthetic Slide {i}</a:t></a:r></a:p>"
                f"<a:p><a:r><a:t>Measurement summary for page {i}</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
            )
    return path


def _make_synthetic_pdf(path: Path, page_count: int = 75) -> Path:
    import pymupdf

    doc = pymupdf.open()
    for i in range(1, page_count + 1):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 96), f"Synthetic Multi-Page PDF Report - Page {i} of {page_count}", fontsize=16)
        pg.insert_text((72, 132), f"Quantitative dataset record index #{i}", fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _make_synthetic_multipage_docx(path: Path, para_count: int = 240) -> Path:
    body_paras = []
    for i in range(1, para_count + 1):
        if i % 20 == 1:
            body_paras.append(
                "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr>"
                f"<w:r><w:t>Section {(i // 20) + 1}: Technical Findings</w:t></w:r></w:p>"
            )
        body_paras.append(
            "<w:p><w:r><w:t>"
            f"Paragraph {i}: Detailed engineering analysis covering thermal conductivity, phase stability, "
            "and statistical uncertainty intervals across multiple independent laboratory batches."
            "</w:t></w:r></w:p>"
        )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + "".join(body_paras) + "</w:body></w:document>"
    )
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return path


def _make_3d_html(title: str = "Alloy 3D Atom Viewer", extra: str = "") -> str:
    js_body = (
        "const scene = new THREE.Scene();"
        "const renderer = new THREE.WebGLRenderer({antialias:true});"
        "const controls = new OrbitControls(camera, renderer.domElement);"
        "function animate(){ requestAnimationFrame(animate); renderer.render(scene, camera); }"
        "document.getElementById('btn-play').addEventListener('click', animate);"
        + ("/* interactive 3d lattice simulation step */\n" * 60)
        + extra
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body>"
        f"<h1>{title}</h1><canvas id='viewport'></canvas>"
        "<button id='btn-play'>Play</button><input type='range' min='0' max='100' value='50'/>"
        f"<script>{js_body}</script></body></html>"
    )


def _make_canvas_tool_html(title: str = "Region Selector Tool", extra_js: str = "") -> str:
    js_body = (
        "const canvas = document.getElementById('roi');"
        "const ctx = canvas.getContext('2d');"
        "function redraw(){ ctx.fillStyle='#0ea5a4'; ctx.fillRect(10,10,200,120); }"
        "document.getElementById('mode').addEventListener('click', redraw);"
        "document.getElementById('reset').addEventListener('click', redraw);"
        + ("/* interactive canvas region state handler */\n" * 60)
        + extra_js
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body>"
        f"<h1>{title}</h1><canvas id='roi' width='640' height='400'></canvas>"
        "<button id='mode'>Switch Mode</button><button id='reset'>Reset</button>"
        "<input type='range' min='1' max='10' value='5'/>"
        f"<script>{js_body}</script></body></html>"
    )


def _make_static_report_html(title: str = "Four Temperature Interpretive Report") -> str:
    paras = "".join(
        f"<h2>Section {i}: Temperature System Item Analysis</h2>"
        f"<p>Static analytical discussion paragraph {i} comparing four temperature curves and fitted slopes.</p>"
        for i in range(1, 10)
    )
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>{title}</title>"
        '<script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js"></script>'
        "<style>body{font-family:sans-serif;background:#fff;color:#111;padding:24px}</style>"
        f"</head><body><main><h1>{title}</h1>{paras}</main></body></html>"
    )


class TestWebAppPurityAndPeeks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="atlas_webapp_purity_")
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "atlas_test.db"
        self.previews_dir = self.root / "app_previews"
        self.thumbs_dir = self.root / "thumbs"
        self.previews_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)

        init_db(self.db_path)
        self.conn = get_connection(self.db_path, read_only=False)
        ensure_migrations(self.conn)

        self._p_prev_dir = mock.patch.object(webapp_previews, "APP_PREVIEWS_DIR", self.previews_dir)
        self._p_ah_prev_dir = mock.patch.object(apps_hub, "APP_PREVIEWS_DIR", self.previews_dir)
        self._p_thumbs_dir = mock.patch.object(thumb_engine, "THUMBS_DIR", self.thumbs_dir)
        self._p_prev_dir.start()
        self._p_ah_prev_dir.start()
        self._p_thumbs_dir.start()

    def tearDown(self) -> None:
        self._p_thumbs_dir.stop()
        self._p_ah_prev_dir.stop()
        self._p_prev_dir.stop()
        try:
            self.conn.close()
        except Exception:
            pass
        with thumb_engine._PDF_DOC_CACHE_GUARD:
            for _k, (_m, lk, doc) in list(thumb_engine._PDF_DOC_CACHE.items()):
                try:
                    with lk:
                        doc.close()
                except Exception:
                    pass
            thumb_engine._PDF_DOC_CACHE.clear()
        self._tmp.cleanup()

    # -----------------------------------------------------------------------
    # 1. Eliminate Fake `3D WEB / 模拟电镜` HTML Thumbnails
    # -----------------------------------------------------------------------

    def test_html_thumbnail_prefers_cached_screenshot_and_never_fabricates_3d_web(self) -> None:
        self.assertGreaterEqual(int(thumb_engine.THUMB_CACHE_GEN), 7)
        url = thumb_engine.make_file_thumb_url("f-html-1", ".html", fallback_name="four_temperature_report.html")
        self.assertIsNotNone(url)
        self.assertIn(f"v={thumb_engine.THUMB_CACHE_GEN}", str(url))

        ws_dir = self.root / "ws" / "reports"
        ws_dir.mkdir(parents=True, exist_ok=True)
        html_p = ws_dir / "four_temperature_detailed_interpretive_report.html"
        html_p.write_text(_make_static_report_html("Four Temperature Detailed Interpretive Report"), encoding="utf-8")

        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, created_at) VALUES (?, ?, 'corpus', ?, 1, ?);",
            ("ws-main", "Main Workspace", str(self.root / "ws"), now),
        )
        st = html_p.stat()
        self.conn.execute(
            """
            INSERT INTO files (
                id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext,
                size_bytes, mtime_ns, mtime_iso, is_excluded, indexed_at
            ) VALUES (?, 'ws-main', NULL, ?, ?, 'reports', ?, '.html', ?, ?, ?, 0, ?);
            """,
            (
                "f-report-1",
                "reports/four_temperature_detailed_interpretive_report.html",
                str(html_p),
                html_p.name,
                st.st_size,
                st.st_mtime_ns,
                now,
                now,
            ),
        )

        # Case A: Cached verified non-blank screenshot in web_apps is reused directly
        cached_png = _make_rich_png(self.previews_dir / "real_report_capture.png", bg=(15, 23, 42))
        self.conn.execute(
            """
            INSERT INTO web_apps (
                id, file_id, abs_path, rel_path, source_origin, name, title, size_bytes,
                sha256, preview_path, preview_status, is_missing, indexed_at
            ) VALUES ('wa-rep-1', 'f-report-1', ?, ?, 'workspace', ?, 'Report', ?, 'abc123', ?, 'ready', 1, ?);
            """,
            (
                str(html_p),
                "reports/four_temperature_detailed_interpretive_report.html",
                html_p.name,
                st.st_size,
                str(cached_png),
                now,
            ),
        )
        self.conn.commit()

        thumb_out = thumb_engine.ensure_universal_file_thumb(self.conn, "f-report-1", width=480)
        self.assertIsNotNone(thumb_out)
        assert thumb_out is not None
        self.assertTrue(thumb_out.exists())
        with Image.open(thumb_out) as im:
            self.assertEqual(im.size[0], 480)
            # Top-left pixel comes from our dark navy real screenshot background, NOT white fake SVG card!
            px = im.convert("RGB").getpixel((5, 5))
            self.assertLess(sum(px) / 3.0, 90.0)

        # Case B: When browser is unavailable & no cached PNG exists, honest fallback NEVER fabricates `3D WEB` or `模拟电镜`
        captured_calls: list[dict[str, object]] = []
        orig_card = thumb_engine._render_custom_spec_card_to_webp

        def _spy_card(**kwargs):
            captured_calls.append(dict(kwargs))
            return orig_card(**kwargs)

        fallback_dest = self.thumbs_dir / "honest_fallback.webp"
        with mock.patch.object(webapp_previews, "detect_headless_browser", return_value=None), mock.patch.object(
            thumb_engine, "_render_custom_spec_card_to_webp", side_effect=_spy_card
        ):
            ok = thumb_engine._render_honest_html_doc_card_to_webp(
                html_p, html_p.name, "reports/" + html_p.name, 480, fallback_dest
            )
        self.assertTrue(ok)
        self.assertTrue(fallback_dest.exists())
        self.assertEqual(len(captured_calls), 1)
        call_kw = captured_calls[0]
        self.assertEqual(call_kw["badge_text"], "HTML")
        combined_text = str(call_kw)
        self.assertNotIn("3D WEB", combined_text)
        self.assertNotIn("模拟电镜", combined_text)
        self.assertNotIn("晶带轴", combined_text)
        self.assertNotIn("模块 1", combined_text)
        self.assertIn("Four Temperature Detailed", str(call_kw["title_text"]))

    # -----------------------------------------------------------------------
    # 2. Structural Interactive WebApp Classifier (Zero Brittle Name Hacks)
    # -----------------------------------------------------------------------

    def test_structural_classifier_rejects_non_apps_and_keeps_genuine_apps(self) -> None:
        base = self.root / "corpus"

        def _write(rel: str, content: str) -> tuple[Path, str]:
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p, rel

        # MUST-REJECT samples
        reject_cases = [
            # Vendored matplotlib WebAgg stub (<2 KiB + path + markers)
            _write(
                "project_a/packages/matplotlib/backends/web_backend/all_figures.html",
                "<html><head><title>MPL | WebAgg current figures</title></head><body>{{ figures }}</body></html>",
            ),
            # PyInstaller / Dask Jinja2 server template
            _write(
                "project_a/portable_build/app/_internal/distributed/http/templates/task.html",
                "<html><head><title>Task: {{ ts.key }}</title></head><body>{% block content %}<table></table>{% endblock %}</body></html>"
                + (" " * 2500),
            ),
            # Unbuilt Vite SPA source stub
            _write(
                "tool_repo/packages/web/index.html",
                '<!doctype html><html><head><title>App</title></head><body><div id="root"></div>'
                '<script type="module" src="/src/main.tsx"></script></body></html>' + (" " * 2100),
            ),
            # Static Markdown-to-HTML figure comparison report (MathJax only, 0 app JS)
            _write(
                "project_a/reports/arrhenius_comparison_report.html",
                _make_static_report_html("Official Arrhenius Comparison Report"),
            ),
            # Static guide with trivial clipboard copy-button JS only (<600 B)
            _write(
                "project_a/guides/production_guide.html",
                "<!doctype html><html><head><title>Production Guide</title></head><body>"
                "<main><h1>Production Guide</h1><pre>run --all</pre><button>Copy</button>"
                + ("<p>Detailed prose instruction line for operators.</p>" * 40)
                + "<script>document.querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>navigator.clipboard.writeText('x')));</script>"
                "</body></html>",
            ),
            # Static docs generator site (`site/` + Sphinx/MkDocs markers)
            _write(
                "project_a/site/setup.html",
                '<!doctype html><html><head><meta name="generator" content="MkDocs 1.6"/>'
                "<title>Setup Guide</title></head><body><div class='md-sidebar'></div>"
                + ("<p>Documentation content.</p>" * 50)
                + "</body></html>",
            ),
            # Static docs page inside `/docs/` with only tab/language switches (no canvas/3D/plot)
            _write(
                "tool_repo/docs/guide.html",
                "<!doctype html><html><head><title>Scenario Guide</title></head><body>"
                "<nav><button id='lang'>EN</button><button class='tab'>A</button><button class='tab'>B</button><button class='tab'>C</button></nav>"
                + ("<p>Documentation guide text.</p>" * 40)
                + "<script>"
                + "document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>b.classList.add('active')));" * 20
                + "</script></body></html>",
            ),
            # Scraped third-party forum / HTTP 404 page
            _write(
                "project_b/captures/thread_123.html",
                '<!doctype html><html><head><meta property="og:site_name" content="ExampleForum"/>'
                '<title>Forum Post - Powered by Discuz!</title></head><body><p>Scraped post</p>'
                + ("<p>Forum reply</p>" * 40)
                + "</body></html>",
            ),
            _write(
                "project_b/captures/err.html",
                "<html><head><title>404 Not Found</title></head><body><h1>404 Not Found</h1>" + (" " * 2200) + "</body></html>",
            ),
            # Host-coupled MCP plugin server widget
            _write(
                "plugin_pkg/plugin/server/app.html",
                "<!doctype html><html><head><title>MCP Quota Widget</title></head><body>"
                "<div id='root'></div><script>const lib='@modelcontextprotocol/ext-apps'; window.parent.postMessage({method:'ui/initialize'},'*');"
                + ("/* bundle */\n" * 120)
                + "</script></body></html>",
            ),
            # Temp / backup / leading-underscore scratch HTML
            _write("project_a/tmp/preview_export.html", _make_3d_html("Temp Export")),
            _write("project_a/widget-backup-2026/index.html", _make_3d_html("Backup Copy")),
            _write("project_a/_scratch_capture.html", _make_3d_html("Scratch File")),
        ]
        for p, rel in reject_cases:
            res = webapp_previews.classify_html_document(p, rel_path=rel)
            self.assertFalse(
                res["is_interactive_app"],
                f"Expected REJECT for {rel}, got KEEP ({res['app_kind']}, signals={res['signals']})",
            )

        # MUST-KEEP samples
        keep_cases = [
            _write("project_a/webapp/crystal_3d_viewer.html", _make_3d_html("Crystal 3D Viewer")),
            _write(
                "project_a/outputs/plot_3d.html",
                '<!doctype html><html><head><title>3D Scatter</title>'
                '<script src="https://cdn.plot.ly/plotly-latest.min.js"></script></head><body>'
                "<div id='gd'></div><script>Plotly.newPlot('gd', [{type:'scatter3d', x:[1,2], y:[3,4], z:[5,6]}]);"
                + ("/* 3d trace data points payload */\n" * 80)
                + "</script></body></html>",
            ),
            _write("project_a/reports/roi_selector_tool.html", _make_canvas_tool_html("ROI Selector Tool")),
            # Dynamic SVG app where SVG namespace is stored in a variable `ns`
            _write(
                "viz_conv/boundary_comparison.html",
                "<!doctype html><html><head><title>Boundary Condition Interactive Plot</title></head><body>"
                "<div id='viz'><h3>Boundary Comparison</h3><button id='toggle'>Toggle Flux</button>"
                "<input id='amp' type='range' min='1' max='10' value='4'/><script>"
                "const ns='http://www.w3.org/2000/svg';"
                "function el(t){ return document.createElementNS(ns, t); }"
                "const svg = el('svg'); document.getElementById('viz').appendChild(svg);"
                "function draw(){ const p=el('path'); p.setAttribute('d','M0,0 L10,10'); svg.appendChild(p); }"
                "document.getElementById('toggle').addEventListener('click', draw);"
                "document.getElementById('amp').addEventListener('input', draw);"
                + ("/* compute boundary condition profile curves */\n" * 60)
                + "</script></div></body></html>",
            ),
            # Compact interactive multi-slider physics demo
            _write(
                "viz_conv/diffusion_cells.html",
                "<section><h3>Three-Cell Diffusion</h3>"
                "<input id='c1' type='range' min='1' max='10' value='5'/>"
                "<input id='c2' type='range' min='1' max='10' value='2'/>"
                "<button id='step'>Step</button>"
                "<div id='bar1'></div><div id='bar2'></div><output id='out'>5</output><script>"
                "const c1=document.getElementById('c1'), c2=document.getElementById('c2');"
                "const b1=document.getElementById('bar1'), b2=document.getElementById('bar2');"
                "const out=document.getElementById('out');"
                "function update(){ const flux=Number(c1.value)-Number(c2.value);"
                "out.textContent=String(flux); b1.style.height=(c1.value*10)+'px'; b2.style.height=(c2.value*10)+'px'; }"
                "c1.addEventListener('input', update); c2.addEventListener('input', update);"
                "document.getElementById('step').addEventListener('click', update);"
                + ("/* three-cell chemical potential diffusion flux calculation */\n" * 45)
                + "</script></section>",
            ),
            # Genuine canvas simulator stored inside `/docs/`
            _write("hw_proj/docs/pixel_simulator.html", _make_canvas_tool_html("Pixel Simulator")),
            # Huge standalone app (>350 KiB) with JS engine in tail
            _write(
                "sim_proj/large_viewer.html",
                "<!doctype html><html><head><title>Large 3D Engine</title></head><body><canvas id='c'></canvas>"
                "<script type='application/json'>" + ("0" * 340_000) + "</script>"
                "<script>const r=new THREE.WebGLRenderer(); function loop(){requestAnimationFrame(loop);}</script></body></html>",
            ),
        ]
        for p, rel in keep_cases:
            res = webapp_previews.classify_html_document(p, rel_path=rel)
            self.assertTrue(
                res["is_interactive_app"],
                f"Expected KEEP for {rel}, got REJECT ({res['rejection_reason']}, signals={res['signals']})",
            )

    # -----------------------------------------------------------------------
    # 3. Blank-Preview Detection & Rejection
    # -----------------------------------------------------------------------

    def test_blank_preview_detector_and_recapture_rejection(self) -> None:
        blank_p = _make_blank_png(self.root / "pure_white.png", color=(255, 255, 255))
        rich_p = _make_rich_png(self.root / "rich_app.png")

        with Image.open(blank_p) as im_b:
            stat_b = webapp_previews.analyze_preview_blankness(im_b)
        with Image.open(rich_p) as im_r:
            stat_r = webapp_previews.analyze_preview_blankness(im_r)

        self.assertTrue(stat_b["is_blank"])
        self.assertLess(stat_b["std_dev"], 1.0)
        self.assertGreaterEqual(stat_b["uniform_ratio"], 0.99)
        self.assertLess(stat_b["entropy_bits"], 0.1)
        self.assertLess(stat_b["edge_density"], 0.005)
        self.assertFalse(stat_r["is_blank"])
        self.assertGreater(stat_r["std_dev"], 20.0)
        self.assertGreater(stat_r["entropy_bits"], 0.5)
        self.assertGreater(stat_r["edge_density"], 0.015)
        self.assertTrue(webapp_previews.is_cached_preview_blank(blank_p))
        self.assertFalse(webapp_previews.is_cached_preview_blank(rich_p))

        # Mock headless browser always producing pure white -> render_web_app_preview MUST return status='blank' and NOT persist blank PNG
        html_p = self.root / "blank_stub_app.html"
        html_p.write_text(_make_canvas_tool_html("Broken Empty Canvas"), encoding="utf-8")

        def _fake_run(cmd, **kwargs):
            for arg in cmd:
                if str(arg).startswith("--screenshot="):
                    out_f = Path(str(arg).split("=", 1)[1])
                    _make_blank_png(out_f)
            return mock.Mock(returncode=0, stderr="")

        with mock.patch.object(webapp_previews, "detect_headless_browser", return_value=Path("fake_browser.exe")), mock.patch.object(
            webapp_previews.subprocess, "run", side_effect=_fake_run
        ):
            res = webapp_previews.render_web_app_preview(html_p, "deadbeef12345678", app_id="wa-blank-1", force=True)

        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "blank")
        self.assertTrue(res["is_blank"])
        self.assertFalse(webapp_previews.preview_cache_path("deadbeef12345678").exists())

    # -----------------------------------------------------------------------
    # 4. Stacking, Generic `index.html` Isolation, Workspace-Group Scoping & Human>Agent>Auto Curation
    # -----------------------------------------------------------------------

    def test_stacking_group_isolation_and_human_curation_survival(self) -> None:
        now = utc_now_iso()
        ws_a = self.root / "ws_alpha"
        ws_b = self.root / "ws_beta"
        ws_a.mkdir(parents=True, exist_ok=True)
        ws_b.mkdir(parents=True, exist_ok=True)

        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, group_id, created_at) VALUES ('ws-alpha', 'Alpha', 'corpus', ?, 1, 'research', ?);",
            (str(ws_a), now),
        )
        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, group_id, created_at) VALUES ('ws-beta', 'Beta', 'corpus', ?, 1, 'general-ops', ?);",
            (str(ws_b), now),
        )
        self.conn.execute(
            "INSERT INTO projects (id, workspace_id, name, short_label, domain, group_id, created_at, updated_at) VALUES ('proj-alpha', 'ws-alpha', 'Alpha Research', 'Alpha', 'research', 'research', ?, ?);",
            (now, now),
        )
        self.conn.execute(
            "INSERT INTO projects (id, workspace_id, name, short_label, domain, group_id, created_at, updated_at) VALUES ('proj-beta', 'ws-beta', 'Beta Tools', 'Beta', 'general', 'general-ops', ?, ?);",
            (now, now),
        )

        # Sibling variant tools in proj-alpha (MUST stack into 1 card with 2 versions!)
        f_v1 = ws_a / "reports" / "Zone2_框选工具.html"
        f_v2 = ws_a / "reports" / "Zone2_框选工具_真实计数.html"
        f_v1.parent.mkdir(parents=True, exist_ok=True)
        f_v1.write_text(_make_canvas_tool_html("Zone 2 交互式框选工具", extra_js="/* v1 */"), encoding="utf-8")
        f_v2.write_text(_make_canvas_tool_html("Zone 2 交互式框选工具 · 真实计数模式", extra_js="/* v2 */"), encoding="utf-8")

        # Two unrelated `index.html` apps in ws_b (MUST stay 2 separate stacks, NOT collide!)
        f_b1 = ws_b / "audio_dsp" / "ui" / "index.html"
        f_b2 = ws_b / "audio_dsp" / "abx_workbench" / "index.html"
        f_b1.parent.mkdir(parents=True, exist_ok=True)
        f_b2.parent.mkdir(parents=True, exist_ok=True)
        f_b1.write_text(_make_canvas_tool_html("DSP Calibrator", extra_js="/* dsp */"), encoding="utf-8")
        f_b2.write_text(_make_canvas_tool_html("Blind ABX Workbench", extra_js="/* abx */"), encoding="utf-8")

        # Static report + blank-preview stub in ws_a (MUST be purged!)
        f_rep = ws_a / "reports" / "static_summary_report.html"
        f_rep.write_text(_make_static_report_html("Static Summary Report"), encoding="utf-8")
        f_blank = ws_a / "reports" / "blank_canvas_tool.html"
        f_blank.write_text(_make_canvas_tool_html("Blank Canvas Tool", extra_js="/* blank */"), encoding="utf-8")

        def _insert_file_and_app(fid: str, wid: str, pid: str, abs_p: Path, rel_p: str, preview_blank: bool = False) -> str:
            st = abs_p.stat()
            sha = hashlib.sha256(abs_p.read_bytes()).hexdigest()
            self.conn.execute(
                """
                INSERT INTO files (id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso, is_excluded, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '.html', ?, ?, ?, 0, ?);
                """,
                (fid, wid, pid, rel_p, str(abs_p), str(Path(rel_p).parent), abs_p.name, st.st_size, st.st_mtime_ns, now, now),
            )
            aid = apps_hub._make_web_app_id(abs_p)
            png_p = webapp_previews.preview_cache_path(sha, app_id=aid)
            if preview_blank:
                _make_blank_png(png_p)
            else:
                _make_rich_png(png_p)
            self.conn.execute(
                """
                INSERT INTO web_apps (
                    id, file_id, abs_path, rel_path, source_origin, name, title, summary,
                    app_kind, app_kind_label, project_id, sha256, size_bytes, created_at, updated_at,
                    auto_tags_json, stack_key, preview_path, preview_status, is_missing, indexed_at
                ) VALUES (?, ?, ?, ?, 'workspace', ?, ?, 'summary', 'interactive_tool', '交互分析工具', ?, ?, ?, ?, ?, '[]', ?, ?, 'ready', 0, ?);
                """,
                (aid, fid, str(abs_p), rel_p, abs_p.name, abs_p.stem, pid, sha, st.st_size, now, now, f"old-{aid}", str(png_p), now),
            )
            return aid

        aid_v1 = _insert_file_and_app("f-v1", "ws-alpha", "proj-alpha", f_v1, "reports/Zone2_框选工具.html")
        aid_v2 = _insert_file_and_app("f-v2", "ws-alpha", "proj-alpha", f_v2, "reports/Zone2_框选工具_真实计数.html")
        aid_b1 = _insert_file_and_app("f-b1", "ws-beta", "proj-beta", f_b1, "audio_dsp/ui/index.html")
        aid_b2 = _insert_file_and_app("f-b2", "ws-beta", "proj-beta", f_b2, "audio_dsp/abx_workbench/index.html")
        _insert_file_and_app("f-rep", "ws-alpha", "proj-alpha", f_rep, "reports/static_summary_report.html")
        _insert_file_and_app("f-blk", "ws-alpha", "proj-alpha", f_blank, "reports/blank_canvas_tool.html", preview_blank=True)
        self.conn.commit()

        # Check all apps: static report + blank preview MUST be filtered out; Zone2 stacked (1 stack, 2 versions); 2 index.html separate!
        res_all = apps_hub.list_project_web_apps(self.conn, auto_sync_if_empty=False, db_path=self.db_path)
        self.assertEqual(res_all["total"], 4)
        self.assertEqual(res_all["total_stacks"], 3)
        zone2_stacks = [st for st in res_all["stacks"] if any(v["id"] in (aid_v1, aid_v2) for v in st["versions"])]
        self.assertEqual(len(zone2_stacks), 1)
        self.assertEqual(zone2_stacks[0]["version_count"], 2)

        b_stacks = [st for st in res_all["stacks"] if any(v["id"] in (aid_b1, aid_b2) for v in st["versions"])]
        self.assertEqual(len(b_stacks), 2)

        # Strict group isolation: research vs general-ops
        res_research = apps_hub.list_project_web_apps(self.conn, group_id="research", auto_sync_if_empty=False, db_path=self.db_path)
        self.assertEqual({it["id"] for it in res_research["items"]}, {aid_v1, aid_v2})
        res_general = apps_hub.list_project_web_apps(self.conn, group_id="general-ops", auto_sync_if_empty=False, db_path=self.db_path)
        self.assertEqual({it["id"] for it in res_general["items"]}, {aid_b1, aid_b2})

        # Human > Agent > Auto curation + sync_web_apps survival
        p_hum = apps_hub.patch_web_app(
            self.conn,
            aid_v1,
            custom_title="Curated Zone 2 Tool",
            is_pinned=True,
            origin="human",
            db_path=self.db_path,
        )
        self.assertTrue(p_hum["ok"])
        self.assertEqual(p_hum["override_origin"], "human")

        # Agent attempt to clobber human title / pin MUST be blocked!
        p_agt = apps_hub.patch_web_app(
            self.conn,
            aid_v1,
            custom_title="Agent Attempted Overwrite",
            is_pinned=False,
            origin="agent",
            db_path=self.db_path,
        )
        self.assertTrue(p_agt["blocked_by_human"])
        self.assertEqual(p_agt["app"]["title"], "Curated Zone 2 Tool")
        self.assertTrue(p_agt["app"]["is_pinned"])

        # Hide aid_b2 as human and verify survival across full sync_web_apps (mocking out host brain/codex/scratch dirs)
        apps_hub.patch_web_app(self.conn, aid_b2, is_hidden=True, origin="human", db_path=self.db_path)
        with mock.patch.object(apps_hub, "ANTIGRAVITY_HOME", self.root / "empty_ag"), mock.patch.object(
            apps_hub, "ANTIGRAVITY_CLI_HOME", self.root / "empty_ag_cli"
        ), mock.patch.object(apps_hub, "CODEX_HOME", self.root / "empty_codex"):
            apps_hub.sync_web_apps(self.conn, db_path=self.db_path, queue_previews=False)

        after_sync = apps_hub.list_project_web_apps(self.conn, auto_sync_if_empty=False, db_path=self.db_path)
        visible_ids = {it["id"] for it in after_sync["items"]}
        self.assertIn(aid_v1, visible_ids)
        self.assertNotIn(aid_b2, visible_ids)
        v1_after = next(it for it in after_sync["items"] if it["id"] == aid_v1)
        self.assertEqual(v1_after["title"], "Curated Zone 2 Tool")
        self.assertTrue(v1_after["is_pinned"])

    # -----------------------------------------------------------------------
    # 5. Unlimited Multi-Page Document Previews (PPTX 12p, PDF 75p, DOCX >=8p)
    # -----------------------------------------------------------------------

    def test_unlimited_multipage_document_previews_pptx_pdf_docx(self) -> None:
        now = utc_now_iso()
        docs_dir = self.root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, created_at) VALUES ('ws-docs', 'Docs', 'corpus', ?, 1, ?);",
            (str(docs_dir), now),
        )

        # 5a. 12-slide PPTX (must NEVER cap at 4 or 8!)
        pptx_p = _make_synthetic_pptx(docs_dir / "sample_deck_12p.pptx", slide_count=12)
        st_p = pptx_p.stat()
        self.conn.execute(
            """
            INSERT INTO files (id, workspace_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso, page_count, is_excluded, indexed_at)
            VALUES ('f-pptx-12', 'ws-docs', 'sample_deck_12p.pptx', ?, '', 'sample_deck_12p.pptx', '.pptx', ?, ?, ?, 12, 0, ?);
            """,
            (str(pptx_p), st_p.st_size, st_p.st_mtime_ns, now, now),
        )
        for sno in range(1, 13):
            self.conn.execute(
                """
                INSERT INTO ppt_slides (id, file_id, slide_no, title, body_text, indexed_at)
                VALUES (?, 'f-pptx-12', ?, ?, ?, ?);
                """,
                (f"sl-{sno}", sno, f"Slide Title {sno}", f"Content of slide {sno}", now),
            )

        # 5b. 75-page PDF (must NEVER cap at 4 or 60!)
        pdf_p = _make_synthetic_pdf(docs_dir / "sample_manual_75p.pdf", page_count=75)
        st_pdf = pdf_p.stat()
        self.conn.execute(
            """
            INSERT INTO files (id, workspace_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso, page_count, is_excluded, indexed_at)
            VALUES ('f-pdf-75', 'ws-docs', 'sample_manual_75p.pdf', ?, '', 'sample_manual_75p.pdf', '.pdf', ?, ?, ?, 75, 0, ?);
            """,
            (str(pdf_p), st_pdf.st_size, st_pdf.st_mtime_ns, now, now),
        )

        # 5c. Multi-page DOCX (>= 8 pages via Story fallback, must NEVER cap at 4!)
        docx_p = _make_synthetic_multipage_docx(docs_dir / "sample_thesis.docx", para_count=220)
        st_dx = docx_p.stat()
        self.conn.execute(
            """
            INSERT INTO files (id, workspace_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso, is_excluded, indexed_at)
            VALUES ('f-docx-multi', 'ws-docs', 'sample_thesis.docx', ?, '', 'sample_thesis.docx', '.docx', ?, ?, ?, 0, ?);
            """,
            (str(docx_p), st_dx.st_size, st_dx.st_mtime_ns, now, now),
        )
        self.conn.commit()

        # Verify PPTX 12/12 listing + page 12 render + page 13 clean None (404)
        pptx_pages = thumb_engine.list_document_preview_pages(
            self.conn, "f-pptx-12", abs_path=pptx_p, ext_l=".pptx", name=pptx_p.name
        )
        self.assertEqual(pptx_pages["total_pages"], 12)
        self.assertEqual(len(pptx_pages["slide_thumbs"]), 12)
        self.assertEqual(pptx_pages["slide_thumbs"][-1]["slide_no"], 12)
        with mock.patch("research_atlas.media_indexer.THUMBS_DIR", self.thumbs_dir):
            t_p12 = thumb_engine.ensure_universal_file_thumb(self.conn, "f-pptx-12", width=420, page=12)
            t_p13 = thumb_engine.ensure_universal_file_thumb(self.conn, "f-pptx-12", width=420, page=13)
        self.assertIsNotNone(t_p12)
        assert t_p12 is not None
        self.assertTrue(t_p12.exists())
        self.assertIsNone(t_p13)

        # Verify PDF 75/75 listing + page 75 render + page 76 clean None (404)
        pdf_pages = thumb_engine.list_document_preview_pages(
            self.conn, "f-pdf-75", abs_path=pdf_p, ext_l=".pdf", name=pdf_p.name
        )
        self.assertEqual(pdf_pages["total_pages"], 75)
        self.assertEqual(len(pdf_pages["pdf_pages"]), 75)
        self.assertEqual(pdf_pages["pdf_pages"][-1]["page_no"], 75)
        p75_img = thumb_engine.ensure_universal_file_thumb(self.conn, "f-pdf-75", width=420, page=75)
        p76_img = thumb_engine.ensure_universal_file_thumb(self.conn, "f-pdf-75", width=420, page=76)
        self.assertIsNotNone(p75_img)
        assert p75_img is not None
        self.assertTrue(p75_img.exists())
        self.assertIsNone(p76_img)

        # Verify DOCX >= 8 pages listing + last page render + out-of-range clean None (404)
        docx_pages = thumb_engine.list_document_preview_pages(
            self.conn, "f-docx-multi", abs_path=docx_p, ext_l=".docx", name=docx_p.name
        )
        self.assertGreaterEqual(docx_pages["total_pages"], 8)
        self.assertEqual(len(docx_pages["pdf_pages"]), docx_pages["total_pages"])
        last_dx_p = docx_pages["total_pages"]
        dx_last_img = thumb_engine.ensure_universal_file_thumb(self.conn, "f-docx-multi", width=420, page=last_dx_p)
        dx_oob_img = thumb_engine.ensure_universal_file_thumb(self.conn, "f-docx-multi", width=420, page=last_dx_p + 1)
        self.assertIsNotNone(dx_last_img)
        assert dx_last_img is not None
        self.assertTrue(dx_last_img.exists())
        self.assertIsNone(dx_oob_img)

    # -----------------------------------------------------------------------
    # 6. Hybrid A+B (v2) Adversarial Generalization Probes (`adv1`-`adv5`) & Group Path Scoping
    # -----------------------------------------------------------------------

    def test_hybrid_v2_adversarial_generalization_and_group_path_scoping(self) -> None:
        base = self.root / "adv_suite"

        # adv1: Interactive canvas app placed inside a user folder named `manuscript_review/` -> MUST KEEP
        p1 = base / "manuscript_review" / "arrhenius_interactive_viewer.html"
        p1.parent.mkdir(parents=True, exist_ok=True)
        p1.write_text(
            "<!doctype html><html><head><title>Arrhenius Interactive Fit</title></head><body>"
            "<canvas id='plot' width='800' height='500'></canvas>"
            "<input id='temp' type='range' min='300' max='900' value='500'/>"
            "<button id='reset'>Reset</button><script>"
            "const c=document.getElementById('plot').getContext('2d');"
            "function draw(t){c.clearRect(0,0,800,500);c.beginPath();for(let x=0;x<800;x++){"
            "c.lineTo(x,400-200*Math.exp(-x/(t+1)));}c.stroke();}"
            "document.getElementById('temp').addEventListener('input',e=>draw(Number(e.target.value)));"
            "document.getElementById('reset').addEventListener('click',()=>draw(500));"
            "draw(500);" + ("// scientific plotting kernel\n" * 45) + "</script></body></html>",
            encoding="utf-8",
        )
        r1 = webapp_previews.classify_html_document(p1, rel_path="manuscript_review/arrhenius_interactive_viewer.html")
        self.assertTrue(r1["is_interactive_app"], f"adv1 failed: {r1['rejection_reason']}")

        # adv2: Client-side Markdown docs page outside `site/` (with 3Dmol snippet) -> MUST REJECT
        p2 = base / "guides" / "developer_guide.html"
        p2.parent.mkdir(parents=True, exist_ok=True)
        md_body = "# Developer Guide\\n\\n## Architecture\\n\\n" + ("This guide describes module setup and CLI flags. " * 60)
        p2.write_text(
            "<!doctype html><html><head><title>Developer Guide</title>"
            "<script src='https://cdn.jsdelivr.net/npm/marked/marked.min.js'></script>"
            "<script src='https://cdnjs.cloudflare.com/ajax/libs/3Dmol/2.0.4/3Dmol-min.js'></script>"
            "</head><body><div id='doc-body'></div><script>"
            f"const DOC_MD = `{md_body}`;\n"
            "function renderMd(md, el){ el.innerHTML = marked.parse(md); "
            "el.querySelectorAll('.mol').forEach(m=>{ const v=$3Dmol.createViewer(m); v.render(); }); }\n"
            "renderMd(DOC_MD, document.getElementById('doc-body'));</script></body></html>",
            encoding="utf-8",
        )
        r2 = webapp_previews.classify_html_document(p2, rel_path="guides/developer_guide.html")
        self.assertFalse(r2["is_interactive_app"], "adv2 client-side Markdown doc must be rejected")

        # adv3: Multi-file local webapp (`index.html` + `./src/engine.js`) -> MUST KEEP
        p3 = base / "lattice_sim" / "index.html"
        p3_js = base / "lattice_sim" / "src" / "engine.js"
        p3_js.parent.mkdir(parents=True, exist_ok=True)
        p3.write_text(
            "<!doctype html><html><head><title>Lattice Diffusion Simulator</title></head><body>"
            "<canvas id='sim' width='640' height='480'></canvas>"
            "<input id='rate' type='range' min='1' max='10'/><button id='play'>Play</button>"
            "<script type='module' src='./src/engine.js'></script></body></html>",
            encoding="utf-8",
        )
        p3_js.write_text(
            "const ctx = document.getElementById('sim').getContext('2d');\n"
            "let running = true;\n"
            "function step(){ ctx.fillRect(10,10,50,50); if(running) requestAnimationFrame(step); }\n"
            "document.getElementById('rate').addEventListener('input', ()=>{ step(); });\n"
            "document.getElementById('play').addEventListener('click', ()=>{ running=!running; step(); });\n"
            + ("const _k = Math.sin(1.23) * Math.cos(4.56);\n" * 60),
            encoding="utf-8",
        )
        r3 = webapp_previews.classify_html_document(p3, rel_path="lattice_sim/index.html")
        self.assertTrue(r3["is_interactive_app"], f"adv3 failed: {r3['rejection_reason']}")

        # adv4: Native Tauri IPC desktop settings shell (`window.__TAURI__` in sibling JS) -> MUST REJECT
        p4 = base / "desktop_ui" / "settings.html"
        p4_js = base / "desktop_ui" / "settings.js"
        p4.parent.mkdir(parents=True, exist_ok=True)
        p4.write_text(
            "<!doctype html><html><head><title>Desktop Settings</title></head><body>"
            "<input id='host' type='text'/><button id='save'>Save</button>"
            "<script src='./settings.js'></script></body></html>",
            encoding="utf-8",
        )
        p4_js.write_text(
            "const invoke = window.__TAURI__.core.invoke;\n"
            "document.getElementById('save').addEventListener('click', ()=>invoke('save_cfg', {h: document.getElementById('host').value}));\n"
            + ("console.log('tauri bridge');\n" * 50),
            encoding="utf-8",
        )
        r4 = webapp_previews.classify_html_document(p4, rel_path="desktop_ui/settings.html")
        self.assertFalse(r4["is_interactive_app"], "adv4 Tauri IPC shell must be rejected")

        # Pure backend REST admin panel (`fetch('/api/...')` with 0 canvas/viz/range) -> MUST REJECT
        p_rest = base / "admin_ui" / "panel.html"
        p_rest.parent.mkdir(parents=True, exist_ok=True)
        p_rest.write_text(
            "<!doctype html><html><head><title>Admin Panel</title></head><body>"
            "<input id='q' type='text'/><button id='load'>Load</button><div id='out'></div><script>"
            "async function load(){ const r=await fetch('/api/status'); document.getElementById('out').innerHTML=await r.text(); }"
            "document.getElementById('load').addEventListener('click', load);"
            "document.getElementById('q').addEventListener('input', load);"
            + ("/* rest admin controller */\n" * 60)
            + "</script></body></html>",
            encoding="utf-8",
        )
        r_rest = webapp_previews.classify_html_document(p_rest, rel_path="admin_ui/panel.html")
        self.assertFalse(r_rest["is_interactive_app"], "Backend REST-only admin panel must be rejected")

        # adv5: Cross-directory unseen variant suffix stacking via Union-Find (zero hardcoded mode words!)
        p5a = base / "eds_v1" / "EDS_Analyzer.html"
        p5b = base / "eds_v2" / "EDS_Analyzer_CuKalpha.html"
        p5a.parent.mkdir(parents=True, exist_ok=True)
        p5b.parent.mkdir(parents=True, exist_ok=True)
        body_tpl = (
            "<!doctype html><html><head><title>{title}</title></head><body>"
            "<canvas id='roi-canvas'></canvas><input id='thresh' type='range' min='0' max='100'/>"
            "<button id='export-csv'>Export</button><div id='roi-stats'></div><div id='spectrum-panel'></div>"
            "<script>const c=document.getElementById('roi-canvas').getContext('2d');"
            "document.getElementById('thresh').addEventListener('input',()=>c.fillRect(0,0,10,10));"
            "document.getElementById('export-csv').addEventListener('click',()=>console.log('{mode}'));"
            + ("const _x = Math.exp(-0.5);\n" * 40) + "</script></body></html>"
        )
        p5a.write_text(body_tpl.format(title="EDS 氧化层分析仪", mode="base"), encoding="utf-8")
        p5b.write_text(body_tpl.format(title="EDS 氧化层分析仪 · Cu-Kα 标定", mode="cuka"), encoding="utf-8")
        sk1, _ = apps_hub._compute_stack_key_and_title(p5a, "eds_v1/EDS_Analyzer.html", "EDS 氧化层分析仪", "proj-x", None)
        sk2, _ = apps_hub._compute_stack_key_and_title(p5b, "eds_v2/EDS_Analyzer_CuKalpha.html", "EDS 氧化层分析仪 · Cu-Kα 标定", "proj-x", None)
        stack_items = [
            {"id": "a", "name": p5a.name, "title": "EDS 氧化层分析仪", "abs_path": str(p5a), "project_id": "proj-x", "stack_key": sk1, "custom_stack_key": None},
            {"id": "b", "name": p5b.name, "title": "EDS 氧化层分析仪 · Cu-Kα 标定", "abs_path": str(p5b), "project_id": "proj-x", "stack_key": sk2, "custom_stack_key": None},
        ]
        apps_hub._consolidate_sibling_stack_keys(stack_items)
        self.assertEqual(stack_items[0]["stack_key"], stack_items[1]["stack_key"])

        # Workspace-group scoping via `workspace_groups.groups[].paths` even when DB `group_id` is empty!
        now = utc_now_iso()
        ws_ext = self.root / "ext_group_root"
        ws_ext.mkdir(parents=True, exist_ok=True)
        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, group_id, created_at) VALUES ('ws-ext-paths', 'Ext', 'corpus', ?, 1, '', ?);",
            (str(ws_ext), now),
        )
        self.conn.commit()
        fake_wg = {
            "mode": "grouped",
            "active_group_id": "ext-grp",
            "groups": [
                {"id": "ext-grp", "name": "External Group", "domain": "general", "paths": [str(ws_ext)]},
            ],
        }
        with mock.patch.object(apps_hub._cfg, "get_workspace_groups", return_value=fake_wg):
            scope = apps_hub._resolve_group_scope_for_web_apps(self.conn, "ext-grp")
        self.assertIsNotNone(scope)
        assert scope is not None
        self.assertIn("ws-ext-paths", scope["workspace_ids"])
        self.assertFalse(scope["is_research_group"])

    # -----------------------------------------------------------------------
    # 7. WebApp `search_docs` Workspace/Domain Isolation & Stale Stamp Self-Healing
    # -----------------------------------------------------------------------

    def test_webapp_search_docs_never_leak_general_workspace_apps_into_research_search(self) -> None:
        now = utc_now_iso()
        ws_res = self.root / "ws_research_iso"
        ws_gen = self.root / "ws_general_iso"
        codex_home = self.root / "fake_codex"
        codex_viz_dir = codex_home / "visualizations" / "2026" / "11" / "06" / "11111111-2222-3333-4444-555555555555"
        ws_res.mkdir(parents=True, exist_ok=True)
        ws_gen.mkdir(parents=True, exist_ok=True)
        codex_viz_dir.mkdir(parents=True, exist_ok=True)

        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, domain, group_id, created_at) "
            "VALUES ('ws-res', 'Research Corpus', 'corpus', ?, 1, 'research', 'research', ?);",
            (str(ws_res), now),
        )
        self.conn.execute(
            "INSERT INTO workspaces (id, label, kind, root_path, enabled, domain, group_id, created_at) "
            "VALUES ('ws-gen', 'General Ops Workspace', 'external_corpus', ?, 1, 'general', 'general-ops', ?);",
            (str(ws_gen), now),
        )
        self.conn.execute(
            "INSERT INTO projects (id, workspace_id, name, short_label, domain, group_id, created_at, updated_at) "
            "VALUES ('proj-res', 'ws-res', 'Alloy Diffusion Research', 'Alloy', 'research', 'research', ?, ?);",
            (now, now),
        )
        self.conn.execute(
            "INSERT INTO projects (id, workspace_id, name, short_label, domain, group_id, created_at, updated_at) "
            "VALUES ('proj-gen', 'ws-gen', 'Sensor Firmware Tools', 'Sensor', 'general', 'general-ops', ?, ?);",
            (now, now),
        )
        # Register Codex conversation linked to `proj-gen` so Codex visualization inherits general project!
        self.conn.execute(
            "INSERT INTO conversations (id, native_id, agent, project_id, title, last_modified_at, indexed_at) "
            "VALUES ('codex:11111111-2222-3333-4444-555555555555', '11111111-2222-3333-4444-555555555555', "
            "'codex', 'proj-gen', 'Sensor OLED Preview Session', ?, ?);",
            (now, now),
        )

        # 1. Research interactive app
        app_res = ws_res / "alloy_lattice_3d.html"
        app_res.write_text(_make_3d_html("QuantumLattice3D Research Viewer"), encoding="utf-8")

        # 2. General-workspace app WITH project_id (`proj-gen`)
        app_gen_proj = ws_gen / "sensor_oled_preview.html"
        app_gen_proj.write_text(_make_canvas_tool_html("ZetaSensorX9 OLED Simulator"), encoding="utf-8")

        # 3. General-workspace root app WITHOUT project_id (unassigned standalone general app)
        app_gen_root = ws_gen / "prism_puzzle_game.html"
        app_gen_root.write_text(_make_3d_html("ZetaPrismPuzzle99 Standalone"), encoding="utf-8")

        # 4. Codex visualization belonging to `proj-gen`
        app_codex_gen = codex_viz_dir / "sensor_widget.html"
        app_codex_gen.write_text(_make_canvas_tool_html("ZetaCodexDisplay88 Widget"), encoding="utf-8")

        def _ins_file(fid: str, wid: str, pid: str | None, p: Path) -> None:
            st = p.stat()
            self.conn.execute(
                """
                INSERT INTO files (id, workspace_id, project_id, rel_path, abs_path, parent_dir, name, ext, size_bytes, mtime_ns, mtime_iso, is_excluded, indexed_at)
                VALUES (?, ?, ?, ?, ?, '', ?, '.html', ?, ?, ?, 0, ?);
                """,
                (fid, wid, pid, p.name, str(p), p.name, st.st_size, st.st_mtime_ns, now, now),
            )

        _ins_file("f-res-1", "ws-res", "proj-res", app_res)
        _ins_file("f-gen-1", "ws-gen", "proj-gen", app_gen_proj)
        _ins_file("f-gen-2", "ws-gen", None, app_gen_root)

        # Also plant a stale orphaned web_app row in search_docs to verify purge
        self.conn.execute(
            """
            INSERT INTO search_docs (entity_kind, entity_id, workspace_id, project_id, domain, modality, title, is_excluded, updated_at)
            VALUES ('web_app', 'wa-orphan-deleted', 'ws-res', '', 'research', 'doc', 'ZetaOrphanGhost77', 0, ?);
            """,
            (now,),
        )
        self.conn.commit()

        with mock.patch.object(apps_hub, "ANTIGRAVITY_HOME", self.root / "empty_ag"), mock.patch.object(
            apps_hub, "ANTIGRAVITY_CLI_HOME", self.root / "empty_ag_cli"
        ), mock.patch.object(apps_hub, "CODEX_HOME", codex_home):
            apps_hub.sync_web_apps(self.conn, db_path=self.db_path, queue_previews=False)

        sd_rows = {
            str(r["entity_id"]): (str(r["workspace_id"]), str(r["project_id"]), str(r["domain"]))
            for r in self.conn.execute(
                "SELECT entity_id, workspace_id, project_id, domain FROM search_docs WHERE entity_kind = 'web_app';"
            ).fetchall()
        }
        aid_res = apps_hub._make_web_app_id(app_res)
        aid_gen_proj = apps_hub._make_web_app_id(app_gen_proj)
        aid_gen_root = apps_hub._make_web_app_id(app_gen_root)
        aid_codex_gen = apps_hub._make_web_app_id(app_codex_gen)

        self.assertEqual(sd_rows[aid_res], ("ws-res", "proj-res", "research"))
        self.assertEqual(sd_rows[aid_gen_proj], ("ws-gen", "proj-gen", "general"))
        self.assertEqual(sd_rows[aid_gen_root], ("ws-gen", "", "general"))
        self.assertEqual(sd_rows[aid_codex_gen], ("ws-gen", "proj-gen", "general"))
        self.assertNotIn("wa-orphan-deleted", sd_rows)

        # Verify self-healing: corrupt search_docs back to wrong workspace_id/domain on unchanged files & re-sync!
        self.conn.execute(
            "UPDATE search_docs SET workspace_id = 'ws-res', domain = 'research' WHERE entity_kind = 'web_app' AND entity_id IN (?, ?, ?);",
            (aid_gen_proj, aid_gen_root, aid_codex_gen),
        )
        self.conn.commit()
        with mock.patch.object(apps_hub, "ANTIGRAVITY_HOME", self.root / "empty_ag"), mock.patch.object(
            apps_hub, "ANTIGRAVITY_CLI_HOME", self.root / "empty_ag_cli"
        ), mock.patch.object(apps_hub, "CODEX_HOME", codex_home):
            apps_hub.sync_web_apps(self.conn, db_path=self.db_path, queue_previews=False)

        sd_healed = {
            str(r["entity_id"]): (str(r["workspace_id"]), str(r["project_id"]), str(r["domain"]))
            for r in self.conn.execute(
                "SELECT entity_id, workspace_id, project_id, domain FROM search_docs WHERE entity_kind = 'web_app';"
            ).fetchall()
        }
        self.assertEqual(sd_healed[aid_gen_proj], ("ws-gen", "proj-gen", "general"))
        self.assertEqual(sd_healed[aid_gen_root], ("ws-gen", "", "general"))
        self.assertEqual(sd_healed[aid_codex_gen], ("ws-gen", "proj-gen", "general"))

        # End-to-end search isolation check via `search_engine.unified_search`!
        for q_leak in ("ZetaSensorX9", "ZetaPrismPuzzle99", "ZetaCodexDisplay88"):
            res_r = search_engine.unified_search(
                self.conn,
                query=q_leak,
                domain="research",
                workspace_ids={"ws-res"},
                project_ids={"proj-res"},
                limit=10,
            )
            self.assertEqual(
                res_r["hits"],
                [],
                f"General-workspace web_app leaked into research search for {q_leak}: {res_r['hits']}",
            )
            res_g = search_engine.unified_search(
                self.conn,
                query=q_leak,
                domain="all",
                workspace_ids={"ws-gen"},
                project_ids={"proj-gen"},
                limit=10,
            )
            self.assertTrue(
                any(h.get("entity_kind") == "web_app" for h in res_g["hits"]),
                f"Expected general-workspace web_app hit for {q_leak} in general group search",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
