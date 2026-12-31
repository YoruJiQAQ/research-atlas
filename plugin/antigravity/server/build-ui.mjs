import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = dirname(fileURLToPath(import.meta.url));

const result = await esbuild.build({
  entryPoints: [join(__dirname, "ui-src.js")],
  bundle: true,
  format: "iife",
  minify: true,
  target: ["es2022"],
  write: false,
});

const bundledJs = result.outputFiles[0].text.replace(/<\/script/gi, "<\\/script");

const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Research Atlas</title>
  <style>
    :root {
      color-scheme: light dark;
      --ra-bg: var(--color-background-primary, #f9f8f5);
      --ra-surface: var(--color-background-secondary, #ffffff);
      --ra-surface-alt: var(--color-background-tertiary, rgba(15, 23, 42, 0.04));
      --ra-border: var(--color-border-primary, rgba(15, 23, 42, 0.12));
      --ra-text: var(--color-text-primary, #141923);
      --ra-muted: var(--color-text-secondary, #526071);
      --ra-faint: var(--color-text-tertiary, #7f8c9a);
      --ra-accent: #0f766e;
      --ra-accent-soft: rgba(15, 118, 110, 0.11);
      --ra-amber: #d97706;
      --ra-amber-soft: rgba(217, 119, 6, 0.13);
      --ra-blue: #0284c7;
      --ra-blue-soft: rgba(2, 132, 199, 0.11);
      --ra-font: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei UI", sans-serif);
      --ra-mono: ui-monospace, "Cascadia Code", Consolas, monospace;
    }
    [data-theme="dark"] {
      --ra-bg: var(--color-background-primary, #14171d);
      --ra-surface: var(--color-background-secondary, #1c212b);
      --ra-surface-alt: var(--color-background-tertiary, rgba(255, 255, 255, 0.05));
      --ra-border: var(--color-border-primary, rgba(255, 255, 255, 0.12));
      --ra-text: var(--color-text-primary, #edf1f7);
      --ra-muted: var(--color-text-secondary, #9ca8b8);
      --ra-faint: var(--color-text-tertiary, #6d7989);
      --ra-accent: #2dd4bf;
      --ra-accent-soft: rgba(45, 212, 191, 0.15);
      --ra-amber: #f59e0b;
      --ra-amber-soft: rgba(245, 158, 11, 0.16);
      --ra-blue: #38bdf8;
      --ra-blue-soft: rgba(56, 189, 248, 0.15);
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--ra-bg);
      color: var(--ra-text);
      font-family: var(--ra-font);
      font-size: 12px;
      line-height: 1.48;
      font-variant-numeric: tabular-nums;
    }
    .shell {
      max-width: 820px;
      margin: 0 auto;
      padding: 12px 14px 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      min-height: 100vh;
    }
    .header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .brand-glyph { flex-shrink: 0; }
    .brand-title {
      font-size: 13.5px;
      font-weight: 650;
      letter-spacing: -0.01em;
    }
    .brand-sub {
      font-size: 10.5px;
      color: var(--ra-muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .header-actions {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-shrink: 0;
    }
    .tabs {
      display: flex;
      gap: 4px;
      border-bottom: 1px solid var(--ra-border);
      padding-bottom: 6px;
    }
    .tab {
      font: inherit;
      font-size: 11.5px;
      font-weight: 500;
      padding: 4px 10px;
      border-radius: 6px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--ra-muted);
      cursor: pointer;
    }
    .tab:hover { color: var(--ra-text); background: var(--ra-surface-alt); }
    .tab-active {
      color: var(--ra-text);
      background: var(--ra-surface);
      border-color: var(--ra-border);
      font-weight: 600;
    }
    .search-bar {
      display: flex;
      gap: 6px;
    }
    .input {
      flex: 1;
      min-width: 0;
      font: inherit;
      font-size: 12px;
      padding: 6px 10px;
      border-radius: 8px;
      border: 1px solid var(--ra-border);
      background: var(--ra-surface);
      color: var(--ra-text);
      outline: none;
    }
    .input:focus { border-color: var(--ra-accent); }
    .filter-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 6px;
      margin-bottom: 8px;
    }
    .pills { display: flex; flex-wrap: wrap; gap: 4px; }
    .pill {
      font: inherit;
      font-size: 10.5px;
      padding: 2px 8px;
      border-radius: 999px;
      border: 1px solid var(--ra-border);
      background: transparent;
      color: var(--ra-muted);
      cursor: pointer;
    }
    .pill:hover { color: var(--ra-text); }
    .pill-active {
      background: var(--ra-accent-soft);
      border-color: var(--ra-accent);
      color: var(--ra-accent);
      font-weight: 600;
    }
    .pill-ds {
      background: var(--ra-amber-soft);
      border-color: var(--ra-amber);
      color: var(--ra-amber);
      font-weight: 600;
    }
    .btn, .btn-sm, .btn-xs {
      font: inherit;
      border-radius: 6px;
      border: 1px solid var(--ra-border);
      background: var(--ra-surface);
      color: var(--ra-text);
      cursor: pointer;
    }
    .btn { font-size: 11.5px; padding: 4px 10px; }
    .btn-sm { font-size: 10.5px; padding: 2px 8px; color: var(--ra-muted); }
    .btn-sm:hover, .btn:hover { border-color: var(--ra-accent); color: var(--ra-text); }
    .btn-xs { font-size: 10px; padding: 1px 6px; color: var(--ra-muted); }
    .btn-primary {
      background: var(--ra-accent);
      border-color: var(--ra-accent);
      color: #ffffff;
      font-weight: 600;
    }
    .btn-primary:hover { opacity: 0.92; color: #ffffff; }
    .btn-accent {
      background: var(--ra-accent-soft);
      border-color: var(--ra-accent);
      color: var(--ra-accent);
      font-weight: 600;
    }
    .main { flex: 1; display: flex; flex-direction: column; gap: 6px; }
    .list { display: flex; flex-direction: column; gap: 7px; }
    .card {
      background: var(--ra-surface);
      border: 1px solid var(--ra-border);
      border-radius: 9px;
      padding: 9px 11px;
    }
    .orbit-card { cursor: pointer; transition: border-color 0.14s ease; }
    .orbit-card:hover { border-color: var(--ra-accent); }
    .orbit-resurf { border-left: 3px solid var(--ra-amber); }
    .hit-head {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 5px;
      margin-bottom: 4px;
    }
    .badge {
      font-size: 10px;
      font-weight: 600;
      padding: 1px 6px;
      border-radius: 4px;
      text-transform: uppercase;
      letter-spacing: 0.02em;
    }
    .badge-doc { background: var(--ra-surface-alt); color: var(--ra-muted); }
    .badge-session { background: var(--ra-blue-soft); color: var(--ra-blue); }
    .badge-slide { background: var(--ra-amber-soft); color: var(--ra-amber); }
    .badge-media { background: var(--ra-accent-soft); color: var(--ra-accent); }
    .badge-project { background: var(--ra-accent-soft); color: var(--ra-accent); }
    .badge-warn { background: var(--ra-amber-soft); color: var(--ra-amber); }
    .chip {
      font-size: 10px;
      padding: 1px 6px;
      border-radius: 999px;
      border: 1px solid var(--ra-border);
      color: var(--ra-muted);
    }
    .chip-ok { border-color: var(--ra-accent); color: var(--ra-accent); }
    .hit-time {
      margin-left: auto;
      font-size: 10px;
      color: var(--ra-faint);
    }
    .hit-title {
      font-size: 12.5px;
      font-weight: 600;
      color: var(--ra-text);
      word-break: break-word;
    }
    .hit-snippet {
      margin: 4px 0 0;
      font-size: 11.5px;
      color: var(--ra-muted);
      word-break: break-word;
    }
    .hit-path {
      margin-top: 4px;
      font-family: var(--ra-mono);
      font-size: 10px;
      color: var(--ra-faint);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .hit-actions {
      margin-top: 7px;
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
    }
    .section-label {
      font-size: 10.5px;
      font-weight: 650;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--ra-faint);
      margin-bottom: 4px;
    }
    .meta-line {
      display: flex;
      justify-content: space-between;
      font-size: 10.5px;
      color: var(--ra-faint);
      margin-bottom: 4px;
    }
    .meta-inline { font-size: 10.5px; color: var(--ra-faint); }
    .detail-card { border-color: var(--ra-accent); margin-bottom: 8px; }
    .detail-head { display: flex; justify-content: space-between; gap: 8px; align-items: flex-start; }
    .detail-title { font-size: 13px; font-weight: 650; }
    .sub-block { margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--ra-border); }
    .mini-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 2px 0;
      font-size: 11px;
    }
    .mini-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ra-text); }
    .tight-list { margin: 4px 0 0 16px; padding: 0; font-size: 11px; color: var(--ra-muted); }
    .ds-card { border-color: var(--ra-amber); margin-bottom: 8px; }
    .ds-body { white-space: pre-wrap; font-size: 11.5px; }
    .attached-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 5px 9px;
      border-radius: 7px;
      background: var(--ra-accent-soft);
      border: 1px solid var(--ra-accent);
      font-size: 10.5px;
      color: var(--ra-accent);
    }
    .link-btn {
      font: inherit;
      font-size: 10.5px;
      background: transparent;
      border: none;
      color: inherit;
      text-decoration: underline;
      cursor: pointer;
    }
    .empty-box {
      padding: 14px 12px;
      border-radius: 9px;
      border: 1px dashed var(--ra-border);
      color: var(--ra-muted);
      text-align: center;
      font-size: 11.5px;
    }
    .error-box {
      padding: 8px 10px;
      border-radius: 8px;
      border: 1px solid rgba(229, 72, 77, 0.4);
      background: rgba(229, 72, 77, 0.08);
      color: #e5484d;
      font-size: 11px;
    }
    .notice-line { font-size: 11px; color: var(--ra-amber); margin-bottom: 6px; }
    .toast {
      position: sticky;
      bottom: 8px;
      padding: 6px 10px;
      border-radius: 8px;
      background: var(--ra-surface);
      border: 1px solid var(--ra-accent);
      color: var(--ra-text);
      font-size: 11px;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.12);
    }
    .footer {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding-top: 8px;
      border-top: 1px solid var(--ra-border);
      font-size: 10px;
      color: var(--ra-faint);
    }
    .mono { font-family: var(--ra-mono); }
  </style>
</head>
<body>
  <div id="app"></div>
  <script>${bundledJs}</script>
</body>
</html>
`;

const outPath = join(__dirname, "app.html");
writeFileSync(outPath, html, "utf-8");
console.log(`Built ${outPath} (${Buffer.byteLength(html)} bytes)`);
