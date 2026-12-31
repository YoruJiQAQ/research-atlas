import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowUpRight, BookOpen, FolderTree, ListTree } from "lucide-react";
import type { DocHeadingItem } from "../types/ui";
import { AtlasMarkdown } from "./AtlasMarkdown";
import { highlightTextWithQuery } from "./UniversalFilePeek";

/* ---------------------------------------------------------------------------
 * 1. Prose Document vs Source-Code / Structured-Config Classifier
 * --------------------------------------------------------------------------- */
const PROSE_DOC_EXTS = new Set<string>([
  ".md",
  ".markdown",
  ".rst",
  ".tex",
  ".html",
  ".htm",
]);

const STRICT_CODE_OR_CONFIG_EXTS = new Set<string>([
  ".py",
  ".pyw",
  ".pyi",
  ".pyx",
  ".pxd",
  ".cpp",
  ".cc",
  ".cxx",
  ".c",
  ".h",
  ".hpp",
  ".hxx",
  ".cu",
  ".cuh",
  ".f90",
  ".f95",
  ".f",
  ".for",
  ".m",
  ".mlx",
  ".ts",
  ".tsx",
  ".js",
  ".jsx",
  ".mjs",
  ".cjs",
  ".css",
  ".scss",
  ".less",
  ".vue",
  ".svelte",
  ".java",
  ".kt",
  ".scala",
  ".groovy",
  ".gradle",
  ".rs",
  ".go",
  ".cs",
  ".rb",
  ".php",
  ".lua",
  ".pl",
  ".r",
  ".jl",
  ".ijm",
  ".sh",
  ".bash",
  ".zsh",
  ".fish",
  ".ps1",
  ".psm1",
  ".bat",
  ".cmd",
  ".sql",
  ".json",
  ".jsonl",
  ".ndjson",
  ".yaml",
  ".yml",
  ".toml",
  ".ini",
  ".cfg",
  ".conf",
  ".env",
  ".properties",
  ".xml",
  ".xsd",
  ".xsl",
  ".plist",
  ".cmake",
  ".mk",
  ".bib",
  ".bst",
  ".cls",
  ".sty",
  ".log",
  ".out",
  ".err",
]);

const STRICT_CODE_FAMILIES = new Set<string>([
  "python",
  "jupyter",
  "matlab",
  "cpp_cuda",
  "web_ts_js",
  "java_jvm",
  "imagej_macro",
  "shell_script",
  "config_structured",
  "dft_quantum",
  "md_trajectory",
  "crystal_structure",
]);

export function isProseDocumentTarget(opts: {
  ext?: string | null;
  name?: string | null;
  family?: string | null;
  previewKind?: string | null;
  docMarkdownBody?: string | null;
}): boolean {
  if (opts.previewKind === "prose_doc") return true;
  if (opts.docMarkdownBody && opts.docMarkdownBody.trim().length > 0) return true;

  const ext = (opts.ext ?? "").trim().toLowerCase();
  const name = (opts.name ?? "").trim();
  const lowerName = name.toLowerCase();

  if (ext && STRICT_CODE_OR_CONFIG_EXTS.has(ext)) return false;
  if (ext && PROSE_DOC_EXTS.has(ext)) return true;

  if (
    /^readme(\.|$)/i.test(lowerName) ||
    /^license(\.|$)/i.test(lowerName) ||
    /^copying(\.|$)/i.test(lowerName) ||
    /^notice(\.|$)/i.test(lowerName) ||
    /^changelog(\.|$)/i.test(lowerName) ||
    /^authors(\.|$)/i.test(lowerName)
  ) {
    return true;
  }

  if (opts.family === "markdown_note") return true;
  if (opts.family && STRICT_CODE_FAMILIES.has(opts.family)) return false;

  if (ext === ".txt") {
    if (
      /requirements|cmakelists|top_level|constraints|manifest/i.test(lowerName) ||
      lowerName.startsWith("log.") ||
      lowerName.endsWith(".log.txt")
    ) {
      return false;
    }
    return true;
  }

  return false;
}

/* ---------------------------------------------------------------------------
 * 2. Scientific LaTeX / HTML / RST / Markdown Normalization & Block Parser
 * --------------------------------------------------------------------------- */
function convertInlineLatexMath(expr: string): string {
  let out = expr
    .replace(/\\(?:left|right|bigl|bigr|Bigl|Bigr)(?![a-zA-Z])\s*/g, "");
  for (let pass = 0; pass < 3; pass += 1) {
    out = out
      .replace(/\\boxed\{([^{}]*)\}/g, "\uE000$1\uE001")
      .replace(
        /\\(?:mathrm|text|mathbf|mathit|mathsf|mathtt|operatorname|boldsymbol|bm)\{([^{}]*)\}/g,
        "$1"
      )
      .replace(/\\sqrt\{([^{}]*)\}/g, "√($1)")
      .replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, "($1)/($2)");
  }
  return out
    .replace(/\^\s*\{\s*\\circ\s*\}\s*C/g, "°C")
    .replace(/\^\s*\\circ\s*C/g, "°C")
    .replace(/\\circ(?![a-zA-Z])/g, "°")
    .replace(/\\times(?![a-zA-Z])/g, "×")
    .replace(/\\cdot(?![a-zA-Z])/g, "·")
    .replace(/\\approx(?![a-zA-Z])/g, "≈")
    .replace(/\\sim(?![a-zA-Z])/g, "∼")
    .replace(/\\(?:leq|le)(?![a-zA-Z])/g, "≤")
    .replace(/\\(?:geq|ge)(?![a-zA-Z])/g, "≥")
    .replace(/\\(?:neq|ne)(?![a-zA-Z])/g, "≠")
    .replace(/\\pm(?![a-zA-Z])/g, "±")
    .replace(/\\nabla(?![a-zA-Z])/g, "∇")
    .replace(/\\partial(?![a-zA-Z])/g, "∂")
    .replace(/\\infty(?![a-zA-Z])/g, "∞")
    .replace(/\\(?:rightarrow|to)(?![a-zA-Z])/g, "→")
    .replace(/\\(?:leftarrow)(?![a-zA-Z])/g, "←")
    .replace(/\\(?:leftrightarrow)(?![a-zA-Z])/g, "↔")
    .replace(/\\alpha(?![a-zA-Z])/g, "α")
    .replace(/\\beta(?![a-zA-Z])/g, "β")
    .replace(/\\gamma(?![a-zA-Z])/g, "γ")
    .replace(/\\delta(?![a-zA-Z])/g, "δ")
    .replace(/\\epsilon(?![a-zA-Z])/g, "ε")
    .replace(/\\varepsilon(?![a-zA-Z])/g, "ε")
    .replace(/\\theta(?![a-zA-Z])/g, "θ")
    .replace(/\\lambda(?![a-zA-Z])/g, "λ")
    .replace(/\\mu(?![a-zA-Z])/g, "µ")
    .replace(/\\pi(?![a-zA-Z])/g, "π")
    .replace(/\\rho(?![a-zA-Z])/g, "ρ")
    .replace(/\\sigma(?![a-zA-Z])/g, "σ")
    .replace(/\\tau(?![a-zA-Z])/g, "τ")
    .replace(/\\phi(?![a-zA-Z])/g, "φ")
    .replace(/\\omega(?![a-zA-Z])/g, "ω")
    .replace(/\\Delta(?![a-zA-Z])/g, "Δ")
    .replace(/\\Sigma(?![a-zA-Z])/g, "Σ")
    .replace(/\\Omega(?![a-zA-Z])/g, "Ω")
    .replace(/\\(?:,|;|:|quad|qquad|!)/g, " ")
    .replace(/[{}]/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

function decodeHtmlEntities(s: string): string {
  return s
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'");
}

function normalizeProseSource(raw: string, ext?: string | null): string {
  if (!raw) return "";
  let text = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const cleanExt = (ext ?? "").trim().toLowerCase();

  if (
    cleanExt === ".html" ||
    cleanExt === ".htm" ||
    (/^\s*<!doctype\s+html|^\s*<html\b/i.test(text) && /<\/[a-z]+>/i.test(text))
  ) {
    text = text
      .replace(/<script[\s\S]*?<\/script>/gi, "")
      .replace(/<style[\s\S]*?<\/style>/gi, "")
      .replace(/<head[\s\S]*?<\/head>/gi, "")
      .replace(/<h1[^>]*>([\s\S]*?)<\/h1>/gi, "\n# $1\n")
      .replace(/<h2[^>]*>([\s\S]*?)<\/h2>/gi, "\n## $1\n")
      .replace(/<h3[^>]*>([\s\S]*?)<\/h3>/gi, "\n### $1\n")
      .replace(/<h[4-6][^>]*>([\s\S]*?)<\/h[4-6]>/gi, "\n### $1\n")
      .replace(/<li[^>]*>([\s\S]*?)<\/li>/gi, "\n- $1")
      .replace(/<blockquote[^>]*>([\s\S]*?)<\/blockquote>/gi, "\n> $1\n")
      .replace(/<pre[^>]*>([\s\S]*?)<\/pre>/gi, "\n```\n$1\n```\n")
      .replace(/<code[^>]*>([\s\S]*?)<\/code>/gi, "`$1`")
      .replace(/<(?:strong|b)[^>]*>([\s\S]*?)<\/(?:strong|b)>/gi, "**$1**")
      .replace(/<(?:em|i)[^>]*>([\s\S]*?)<\/(?:em|i)>/gi, "*$1*")
      .replace(/<(?:p|div|section|article|tr|br\s*\/?)[^>]*>/gi, "\n")
      .replace(/<\/(?:p|div|section|article|tr)>/gi, "\n")
      .replace(/<\/(?:td|th)>/gi, " | ")
      .replace(/<[^>]+>/g, "");
    text = decodeHtmlEntities(text);
  } else if (cleanExt === ".tex" || /\\(?:documentclass|section|begin\{document\})/.test(text)) {
    text = text
      .replace(/^\s*%.*$/gm, "")
      .replace(
        /\\(?:documentclass|usepackage|PassOptionsToPackage|bibliographystyle|pagestyle|setlength|newcommand|renewcommand)(?:\[[^\]]*\])?\{[^{}]*\}/g,
        ""
      )
      .replace(/\\begin\{document\}|\\end\{document\}|\\maketitle|\\tableofcontents/g, "")
      .replace(/\\title\{([^{}]*)\}/g, "\n# $1\n")
      .replace(/\\author\{([^{}]*)\}/g, "\n> $1\n")
      .replace(/\\begin\{abstract\}/g, "\n## Abstract\n")
      .replace(/\\end\{abstract\}/g, "\n")
      .replace(/\\section\*?\{([^{}]*)\}/g, "\n# $1\n")
      .replace(/\\subsection\*?\{([^{}]*)\}/g, "\n## $1\n")
      .replace(/\\subsubsection\*?\{([^{}]*)\}/g, "\n### $1\n")
      .replace(/\\paragraph\*?\{([^{}]*)\}/g, "\n**$1** ")
      .replace(/\\begin\{(?:itemize|enumerate)\}|\\end\{(?:itemize|enumerate)\}/g, "\n")
      .replace(/^\s*\\item\s+/gm, "- ")
      .replace(/\\textbf\{([^{}]*)\}/g, "**$1**")
      .replace(/\\(?:textit|emph)\{([^{}]*)\}/g, "*$1*")
      .replace(/\\texttt\{([^{}]*)\}/g, "`$1`")
      .replace(/\\cite\{([^{}]*)\}/g, "[$1]")
      .replace(/\\(?:ref|eqref)\{([^{}]*)\}/g, "($1)")
      .replace(/\\label\{[^{}]*\}/g, "");
  } else if (cleanExt === ".rst") {
    text = text.replace(/``([^`\n]+)``/g, "`$1`");
  }

  return text.replace(/\n{4,}/g, "\n\n\n").trim();
}

export type PaperDocBlock =
  | { kind: "heading"; level: 1 | 2 | 3; text: string; line: number }
  | { kind: "paragraph"; text: string; line: number }
  | {
      kind: "list";
      ordered: boolean;
      items: Array<{ marker: string; text: string }>;
      line: number;
    }
  | { kind: "quote"; lines: string[]; line: number }
  | { kind: "table"; headers: string[]; rows: string[][]; line: number }
  | { kind: "code"; lang: string; code: string; line: number }
  | { kind: "hr"; line: number };

function stripHeadingMarkup(s: string): string {
  return s
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/\s+#+\s*$/, "")
    .trim();
}

function isPipeTableRow(line: string): boolean {
  const t = line.trim();
  if (!t.includes("|")) return false;
  const pipeCount = (t.match(/\|/g) ?? []).length;
  return pipeCount >= 2 || (t.startsWith("|") && t.endsWith("|"));
}

function isPipeSeparatorRow(line: string): boolean {
  return /^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(line);
}

function splitPipeCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

export function parseFormattedDocumentBlocks(
  rawBody: string,
  providedHeadings?: DocHeadingItem[] | null,
  ext?: string | null
): { blocks: PaperDocBlock[]; headings: DocHeadingItem[] } {
  const normalized = normalizeProseSource(rawBody, ext);
  if (!normalized) {
    return { blocks: [], headings: providedHeadings ?? [] };
  }

  const lines = normalized.split("\n");
  const blocks: PaperDocBlock[] = [];
  const extractedHeadings: DocHeadingItem[] = [];

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    const lineNo = i + 1;

    if (!trimmed) {
      i += 1;
      continue;
    }

    // 1. Fenced Code Block (``` or ~~~)
    const fenceMatch = trimmed.match(/^(`{3,}|~{3,})\s*([a-zA-Z0-9_+-]*)$/);
    if (fenceMatch) {
      const fence = fenceMatch[1].slice(0, 3);
      const lang = fenceMatch[2] || "";
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1; // skip closing fence
      blocks.push({
        kind: "code",
        lang,
        code: codeLines.join("\n"),
        line: lineNo,
      });
      continue;
    }

    // 2. Horizontal Rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ kind: "hr", line: lineNo });
      i += 1;
      continue;
    }

    // 3. ATX Heading (# / ## / ###)
    const atxMatch = trimmed.match(/^(#{1,6})\s+(.+)$/);
    if (atxMatch) {
      const rawLevel = atxMatch[1].length;
      const level: 1 | 2 | 3 = rawLevel === 1 ? 1 : rawLevel === 2 ? 2 : 3;
      const cleanH = stripHeadingMarkup(atxMatch[2]);
      if (cleanH) {
        blocks.push({ kind: "heading", level, text: cleanH, line: lineNo });
        extractedHeadings.push({ level, text: cleanH, line: lineNo });
      }
      i += 1;
      continue;
    }

    // 4. Setext / RST Underlined Heading (`Title\n====` or `Title\n----` or `Title\n~~~~`)
    if (
      i + 1 < lines.length &&
      trimmed.length >= 2 &&
      trimmed.length <= 120 &&
      !trimmed.startsWith("|") &&
      !trimmed.startsWith(">")
    ) {
      const nextTrim = lines[i + 1].trim();
      if (/^={3,}$/.test(nextTrim) || /^-{3,}$/.test(nextTrim) || /^~{3,}$/.test(nextTrim)) {
        const level: 1 | 2 | 3 = nextTrim.startsWith("=")
          ? 1
          : nextTrim.startsWith("-")
            ? 2
            : 3;
        const cleanH = stripHeadingMarkup(trimmed);
        if (cleanH) {
          blocks.push({ kind: "heading", level, text: cleanH, line: lineNo });
          extractedHeadings.push({ level, text: cleanH, line: lineNo });
          i += 2;
          continue;
        }
      }
    }

    // 5. Markdown Pipe Table
    if (
      isPipeTableRow(trimmed) &&
      i + 1 < lines.length &&
      (isPipeSeparatorRow(lines[i + 1]) || isPipeTableRow(lines[i + 1]))
    ) {
      const tableLines: string[] = [];
      while (i < lines.length && isPipeTableRow(lines[i])) {
        tableLines.push(lines[i]);
        i += 1;
      }
      const contentRows = tableLines
        .filter((tl) => !isPipeSeparatorRow(tl))
        .map(splitPipeCells)
        .filter((cells) => cells.some((c) => c.length > 0));
      if (contentRows.length > 0) {
        blocks.push({
          kind: "table",
          headers: contentRows[0],
          rows: contentRows.slice(1),
          line: lineNo,
        });
        continue;
      }
    }

    // 6. Blockquote / Callout (`> ...`)
    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        const qContent = lines[i]
          .trim()
          .replace(/^>\s?/, "")
          .replace(/^\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*/i, "");
        if (qContent) quoteLines.push(qContent);
        i += 1;
      }
      if (quoteLines.length > 0) {
        blocks.push({ kind: "quote", lines: quoteLines, line: lineNo });
      }
      continue;
    }

    // 7. Bullet or Ordered List
    const bulletMatch = trimmed.match(/^([-*+•])\s+(.+)$/);
    const orderedMatch = trimmed.match(/^(\d{1,3}[.)])\s+(.+)$/);
    if (bulletMatch || orderedMatch) {
      const isOrdered = Boolean(orderedMatch);
      const items: Array<{ marker: string; text: string }> = [];
      while (i < lines.length) {
        const curTrim = lines[i].trim();
        const bm = curTrim.match(/^([-*+•])\s+(.+)$/);
        const om = curTrim.match(/^(\d{1,3}[.)])\s+(.+)$/);
        if (isOrdered && om) {
          items.push({ marker: om[1], text: om[2] });
          i += 1;
        } else if (!isOrdered && bm) {
          items.push({ marker: "•", text: bm[2] });
          i += 1;
        } else if (
          items.length > 0 &&
          /^\s{2,}\S/.test(lines[i]) &&
          !curTrim.startsWith("#") &&
          !curTrim.startsWith("```")
        ) {
          items[items.length - 1].text += ` ${curTrim}`;
          i += 1;
        } else {
          break;
        }
      }
      blocks.push({ kind: "list", ordered: isOrdered, items, line: lineNo });
      continue;
    }

    // 8. Flowing Prose Paragraph (joins consecutive wrapped prose lines)
    const paraLines: string[] = [];
    while (i < lines.length) {
      const pTrim = lines[i].trim();
      if (
        !pTrim ||
        /^(#{1,6})\s+/.test(pTrim) ||
        /^(`{3,}|~{3,})/.test(pTrim) ||
        /^(?:-{3,}|\*{3,}|_{3,})$/.test(pTrim) ||
        pTrim.startsWith(">") ||
        /^([-*+•]|\d{1,3}[.)])\s+/.test(pTrim) ||
        (isPipeTableRow(pTrim) &&
          i + 1 < lines.length &&
          isPipeSeparatorRow(lines[i + 1]))
      ) {
        break;
      }
      if (
        paraLines.length > 0 &&
        i + 1 < lines.length &&
        /^={3,}$|^-{3,}$|^~{3,}$/.test(lines[i + 1].trim())
      ) {
        break;
      }
      paraLines.push(pTrim);
      i += 1;
    }
    if (paraLines.length > 0) {
      blocks.push({
        kind: "paragraph",
        text: paraLines.join(" "),
        line: lineNo,
      });
    } else {
      i += 1;
    }
  }

  const headings =
    extractedHeadings.length > 0
      ? extractedHeadings
      : (providedHeadings ?? []).filter((h) => Boolean(h.text));

  return { blocks, headings };
}

/* ---------------------------------------------------------------------------
 * 3. Inline Typographic Formatter (**bold**, *italic*, `code`, [link], $math$)
 * --------------------------------------------------------------------------- */
export function renderFormattedPaperInline(
  rawText: string,
  activeQuery?: string | null,
  keyPrefix = "in"
): React.ReactNode {
  if (!rawText) return null;

  // Normalize markdown links [label](url), \boxed{}, and $...$ / $$...$$ math first
  const prepped = rawText
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, (_m, alt: string) =>
      alt ? `[图: ${alt}]` : ""
    )
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/\\boxed\{([^{}]+)\}/g, "\uE000$1\uE001")
    .replace(/\$\$([^$]+)\$\$/g, (_m, expr: string) =>
      `\uE002${convertInlineLatexMath(expr)}\uE003`
    )
    .replace(/\$([^$\n]+)\$/g, (_m, expr: string) =>
      `\uE002${convertInlineLatexMath(expr)}\uE003`
    );

  const tokens = prepped.split(
    /(\uE000[^\uE001]+\uE001|\uE002[^\uE003]+\uE003|`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g
  );

  return tokens.map((tok, idx) => {
    if (!tok) return null;
    const k = `${keyPrefix}-${idx}`;

    if (tok.startsWith("\uE000") && tok.endsWith("\uE001")) {
      return (
        <span
          key={k}
          className="mx-0.5 inline-flex items-center px-1.5 py-0.2 rounded border border-teal-500/45 bg-teal-500/10 font-mono text-[0.92em] font-semibold text-slate-900 dark:text-slate-100"
        >
          {highlightTextWithQuery(tok.slice(1, -1), activeQuery)}
        </span>
      );
    }

    if (tok.startsWith("\uE002") && tok.endsWith("\uE003")) {
      const inner = tok.slice(1, -1);
      if (inner.includes("\uE000")) {
        return (
          <React.Fragment key={k}>
            {renderFormattedPaperInline(inner, activeQuery, `${k}-m`)}
          </React.Fragment>
        );
      }
      return (
        <span
          key={k}
          className="font-serif italic text-slate-900 dark:text-slate-100 px-0.5"
        >
          {highlightTextWithQuery(inner, activeQuery)}
        </span>
      );
    }

    if (tok.startsWith("`") && tok.endsWith("`") && tok.length >= 3) {
      return (
        <code
          key={k}
          className="mx-0.5 px-1.5 py-0.2 rounded-[4px] font-mono text-[0.9em] bg-slate-100 dark:bg-slate-800 border border-slate-200/90 dark:border-slate-700 text-teal-800 dark:text-teal-200"
        >
          {highlightTextWithQuery(tok.slice(1, -1), activeQuery)}
        </code>
      );
    }

    if (tok.startsWith("**") && tok.endsWith("**") && tok.length >= 5) {
      return (
        <strong
          key={k}
          className="font-semibold text-slate-950 dark:text-white"
        >
          {highlightTextWithQuery(tok.slice(2, -2), activeQuery)}
        </strong>
      );
    }

    if (tok.startsWith("*") && tok.endsWith("*") && tok.length >= 3) {
      return (
        <em key={k} className="italic">
          {highlightTextWithQuery(tok.slice(1, -1), activeQuery)}
        </em>
      );
    }

    return (
      <React.Fragment key={k}>
        {highlightTextWithQuery(tok, activeQuery)}
      </React.Fragment>
    );
  });
}

/* ---------------------------------------------------------------------------
 * 4. Shared Block List Renderer (Used in Both Hover Peek & Full Modal Reader)
 * --------------------------------------------------------------------------- */
export const FormattedPaperBlocksView = memo(function FormattedPaperBlocksView({
  blocks,
  activeQuery,
  compact = false,
}: {
  blocks: PaperDocBlock[];
  activeQuery?: string | null;
  compact?: boolean;
}) {
  const bodySizeCls = compact
    ? "text-[11.5px] leading-[1.64]"
    : "text-[13.5px] leading-[1.74]";

  return (
    <div className={`${bodySizeCls} text-slate-800 dark:text-slate-100 space-y-2.5`}>
      {blocks.map((blk, idx) => {
        const key = `blk-${blk.kind}-${blk.line}-${idx}`;

        if (blk.kind === "heading") {
          const hCls =
            blk.level === 1
              ? compact
                ? "text-[13px] font-bold text-slate-950 dark:text-white pt-1 pb-0.5 border-b border-slate-200/80 dark:border-slate-700/75"
                : "text-lg font-bold text-slate-950 dark:text-white pt-2 pb-1 border-b border-slate-200 dark:border-slate-700"
              : blk.level === 2
                ? compact
                  ? "text-[12px] font-bold text-slate-900 dark:text-slate-50 pt-1"
                  : "text-[15px] font-bold text-slate-900 dark:text-slate-50 pt-2"
                : compact
                  ? "text-[11.5px] font-semibold text-teal-800 dark:text-teal-300 pt-0.5"
                  : "text-[13.5px] font-semibold text-teal-800 dark:text-teal-300 pt-1.5";
          return (
            <div
              key={key}
              data-doc-heading-line={blk.line}
              className={`${hCls} leading-snug break-words`}
            >
              {renderFormattedPaperInline(blk.text, activeQuery, key)}
            </div>
          );
        }

        if (blk.kind === "paragraph") {
          return (
            <p
              key={key}
              data-doc-block-line={blk.line}
              className="whitespace-normal break-words text-slate-700 dark:text-slate-200"
            >
              {renderFormattedPaperInline(blk.text, activeQuery, key)}
            </p>
          );
        }

        if (blk.kind === "list") {
          return (
            <ul
              key={key}
              data-doc-block-line={blk.line}
              className="space-y-1 pl-1"
            >
              {blk.items.map((it, iIdx) => (
                <li
                  key={`${key}-li-${iIdx}`}
                  className="flex items-start gap-2 text-slate-700 dark:text-slate-200"
                >
                  <span className="font-mono text-[0.9em] text-teal-700 dark:text-teal-300 font-semibold shrink-0 select-none mt-[1px]">
                    {it.marker}
                  </span>
                  <span className="whitespace-normal break-words flex-1 min-w-0">
                    {renderFormattedPaperInline(
                      it.text,
                      activeQuery,
                      `${key}-li-${iIdx}`
                    )}
                  </span>
                </li>
              ))}
            </ul>
          );
        }

        if (blk.kind === "quote") {
          return (
            <blockquote
              key={key}
              data-doc-block-line={blk.line}
              className="border-l-[3px] border-teal-500 bg-teal-500/[0.06] dark:bg-teal-400/[0.08] rounded-r-[6px] pl-3 pr-2.5 py-1.5 space-y-1 text-slate-700 dark:text-slate-200"
            >
              {blk.lines.map((ql, qIdx) => (
                <div key={`${key}-q-${qIdx}`} className="whitespace-normal break-words">
                  {renderFormattedPaperInline(ql, activeQuery, `${key}-q-${qIdx}`)}
                </div>
              ))}
            </blockquote>
          );
        }

        if (blk.kind === "table") {
          return (
            <div
              key={key}
              data-doc-block-line={blk.line}
              className="overflow-x-auto atlas-thin-scroll rounded-[7px] border border-slate-200 dark:border-slate-700"
            >
              <table className="w-full border-collapse text-left tabular-nums text-[11px]">
                <thead>
                  <tr className="bg-slate-100/90 dark:bg-slate-800/90 text-slate-900 dark:text-slate-100">
                    {blk.headers.map((h, cIdx) => (
                      <th
                        key={`${key}-th-${cIdx}`}
                        className="px-2.5 py-1.5 font-semibold border-b border-r last:border-r-0 border-slate-200 dark:border-slate-700"
                      >
                        {renderFormattedPaperInline(
                          h || "—",
                          activeQuery,
                          `${key}-th-${cIdx}`
                        )}
                      </th>
                    ))}
                  </tr>
                </thead>
                {blk.rows.length > 0 && (
                  <tbody className="divide-y divide-slate-200/80 dark:divide-slate-700/80">
                    {blk.rows.map((row, rIdx) => (
                      <tr
                        key={`${key}-tr-${rIdx}`}
                        className="odd:bg-white dark:odd:bg-slate-900/60 even:bg-slate-50/70 dark:even:bg-slate-800/35"
                      >
                        {row.map((cell, cIdx) => (
                          <td
                            key={`${key}-td-${rIdx}-${cIdx}`}
                            className="px-2.5 py-1 text-slate-700 dark:text-slate-200 border-r last:border-r-0 border-slate-200/75 dark:border-slate-700/75"
                          >
                            {renderFormattedPaperInline(
                              cell || "—",
                              activeQuery,
                              `${key}-td-${rIdx}-${cIdx}`
                            )}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                )}
              </table>
            </div>
          );
        }

        if (blk.kind === "code") {
          return (
            <pre
              key={key}
              data-doc-block-line={blk.line}
              className="rounded-[7px] bg-slate-100 dark:bg-slate-800/95 border border-slate-200/90 dark:border-slate-700 px-2.5 py-2 font-mono text-[10.5px] leading-relaxed text-slate-800 dark:text-slate-100 overflow-x-auto atlas-thin-scroll"
            >
              {highlightTextWithQuery(blk.code, activeQuery)}
            </pre>
          );
        }

        return (
          <hr
            key={key}
            className="border-0 border-t border-slate-200 dark:border-slate-700 my-1.5"
          />
        );
      })}
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 5. Hover Peek Formatted Academic Paper Stage (<FormattedPaperPeekStage />)
 * --------------------------------------------------------------------------- */
export const FormattedPaperPeekStage = memo(function FormattedPaperPeekStage({
  rawBody,
  headings: providedHeadings,
  ext,
  activeQuery,
  onOpenFullReader,
  onOpenExternalLine,
  onJumpToFolder,
}: {
  rawBody: string;
  headings?: DocHeadingItem[] | null;
  ext?: string | null;
  activeQuery?: string | null;
  onOpenFullReader: (line?: number | null) => void;
  onOpenExternalLine: (line?: number | null) => void;
  onJumpToFolder: () => void;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [activeHeadingLine, setActiveHeadingLine] = useState<number | null>(null);

  const normalizedMd = useMemo(
    () => normalizeProseSource(rawBody, ext),
    [rawBody, ext]
  );

  const { blocks, headings } = useMemo(
    () => parseFormattedDocumentBlocks(rawBody, providedHeadings, ext),
    [rawBody, providedHeadings, ext]
  );

  // Native non-passive wheel isolation so scrolling over the Peek paper sheet scrolls the document smoothly!
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.stopPropagation();
      const canScroll = el.scrollHeight > el.clientHeight + 1;
      if (!canScroll) {
        e.preventDefault();
        return;
      }
      const atTop = el.scrollTop <= 0 && e.deltaY < 0;
      const atBottom =
        el.scrollTop + el.clientHeight >= el.scrollHeight - 1 && e.deltaY > 0;
      if (atTop || atBottom) {
        e.preventDefault();
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [blocks.length]);

  const scrollToHeading = useCallback(
    (h: DocHeadingItem, e: React.MouseEvent) => {
      e.stopPropagation();
      if (e.ctrlKey || e.metaKey) {
        onOpenExternalLine(h.line);
        return;
      }
      setActiveHeadingLine(h.line);
      const container = scrollRef.current;
      if (!container) return;
      const mdHeadings = Array.from(
        container.querySelectorAll<HTMLElement>("[data-atlas-md-heading]")
      );
      const normWanted = h.text.trim().toLowerCase();
      const matchedMdHeading = mdHeadings.find((el) => {
        const val = (el.getAttribute("data-atlas-md-heading") || "").trim().toLowerCase();
        return val === normWanted || (normWanted.length >= 3 && val.includes(normWanted));
      });
      const target =
        matchedMdHeading ??
        container.querySelector<HTMLElement>(
          `[data-doc-heading-line="${h.line}"]`
        );
      if (target) {
        container.scrollTo({
          top: Math.max(0, target.offsetTop - 8),
          behavior: "smooth",
        });
      } else {
        onOpenFullReader(h.line);
      }
    },
    [onOpenExternalLine, onOpenFullReader]
  );

  if (blocks.length === 0) return null;

  return (
    <div className="group/paperstage relative rounded-[10px] bg-white dark:bg-slate-900/95 text-slate-800 dark:text-slate-100 border border-slate-200/95 dark:border-slate-700/85 hover:border-[var(--atlas-accent)] shadow-[inset_0_1px_0_rgba(255,255,255,0.6),0_1px_3px_rgba(15,23,42,0.05)] overflow-hidden transition-colors">
      {/* Top Section Jump Bar when >= 2 headings exist */}
      {headings.length >= 2 && (
        <div className="px-2.5 py-1.5 border-b border-slate-200/85 dark:border-slate-700/80 bg-slate-50/95 dark:bg-slate-800/75 flex items-center gap-1 overflow-x-auto atlas-thin-scroll">
          <ListTree className="w-3 h-3 text-teal-600 dark:text-teal-300 shrink-0 mr-0.5" />
          {headings.slice(0, 12).map((h, idx) => {
            const isActive = activeHeadingLine === h.line;
            return (
              <button
                key={`${h.line}-${idx}`}
                type="button"
                onClick={(e) => scrollToHeading(h, e)}
                title={`${h.text}（点击定位章节 · Ctrl+点击外部打开）`}
                className={`px-2 py-0.5 rounded-[5px] text-[10px] whitespace-nowrap border transition-colors shrink-0 max-w-[140px] truncate ${
                  isActive
                    ? "bg-teal-600 text-white border-teal-600 font-semibold"
                    : "bg-white dark:bg-slate-900/90 text-slate-700 dark:text-slate-200 border-slate-200 dark:border-slate-700 hover:border-teal-500 hover:text-teal-700 dark:hover:text-teal-300"
                }`}
              >
                {h.text}
              </button>
            );
          })}
        </div>
      )}

      {/* Interactive Scrollable White Academic Paper Sheet */}
      <div
        ref={scrollRef}
        data-ctrl-wheel-scroll="true"
        onClick={(e) => {
          e.stopPropagation();
          const sel = window.getSelection()?.toString() ?? "";
          if (sel.trim().length > 0) return;
          if (e.ctrlKey || e.metaKey) {
            onOpenExternalLine(activeHeadingLine ?? 1);
            return;
          }
          onOpenFullReader(activeHeadingLine);
        }}
        className="relative max-h-[240px] overflow-y-auto overscroll-contain atlas-thin-scroll px-3.5 py-3 cursor-pointer"
      >
        {normalizedMd.trim().length > 0 ? (
          <AtlasMarkdown content={normalizedMd} variant="paper" compact />
        ) : (
          <FormattedPaperBlocksView
            blocks={blocks}
            activeQuery={activeQuery}
            compact
          />
        )}
      </div>

      {/* Hover Action Pills (Full Reader + Folder Locate) */}
      <div className="pointer-events-none absolute right-2 bottom-2 flex items-center gap-1 opacity-0 group-hover/paperstage:opacity-100 transition-opacity">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onOpenFullReader(activeHeadingLine);
          }}
          className="pointer-events-auto inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-medium bg-white/95 dark:bg-slate-900/95 text-teal-700 dark:text-teal-200 border border-teal-500/45 hover:bg-teal-600 hover:text-white shadow-sm transition-colors"
        >
          <BookOpen className="w-2.5 h-2.5" />
          <span>全文阅读</span>
        </button>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onJumpToFolder();
          }}
          className="pointer-events-auto inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-medium bg-white/95 dark:bg-slate-900/95 text-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600 hover:border-teal-500 hover:text-teal-700 shadow-sm transition-colors"
          title="在面板文件夹中打开"
        >
          <FolderTree className="w-2.5 h-2.5" />
        </button>
      </div>
    </div>
  );
});

/* ---------------------------------------------------------------------------
 * 6. Full-Height Formatted Paper Reader View (<FormattedPaperModalView />)
 *    With Left Table-of-Contents Chapter Rail + White Publication Paper Sheet
 * --------------------------------------------------------------------------- */
export const FormattedPaperModalView = memo(function FormattedPaperModalView({
  rawBody,
  headings: providedHeadings,
  ext,
  activeQuery,
  initialLine,
  zoomPct = 100,
  onOpenExternalAtLine,
}: {
  rawBody: string;
  headings?: DocHeadingItem[] | null;
  ext?: string | null;
  activeQuery?: string | null;
  initialLine?: number | null;
  zoomPct?: number;
  onOpenExternalAtLine: (line?: number | null) => void;
}) {
  const sheetScrollRef = useRef<HTMLDivElement | null>(null);
  const [activeLine, setActiveLine] = useState<number | null>(initialLine ?? null);

  const normalizedMd = useMemo(
    () => normalizeProseSource(rawBody, ext),
    [rawBody, ext]
  );

  const { blocks, headings } = useMemo(
    () => parseFormattedDocumentBlocks(rawBody, providedHeadings, ext),
    [rawBody, providedHeadings, ext]
  );

  const scrollToLine = useCallback(
    (lineNo: number, headingText?: string) => {
      setActiveLine(lineNo);
      const container = sheetScrollRef.current;
      if (!container) return;
      const targetTitle =
        headingText ??
        headings.find((h) => h.line === lineNo)?.text ??
        null;
      if (targetTitle) {
        const normWanted = targetTitle.trim().toLowerCase();
        const mdHeadings = Array.from(
          container.querySelectorAll<HTMLElement>("[data-atlas-md-heading]")
        );
        const matched = mdHeadings.find((el) => {
          const val = (el.getAttribute("data-atlas-md-heading") || "")
            .trim()
            .toLowerCase();
          return (
            val === normWanted ||
            (normWanted.length >= 3 && val.includes(normWanted))
          );
        });
        if (matched) {
          matched.scrollIntoView({ behavior: "smooth", block: "start" });
          return;
        }
      }
      const exactHeading = container.querySelector<HTMLElement>(
        `[data-doc-heading-line="${lineNo}"]`
      );
      if (exactHeading) {
        exactHeading.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    },
    [headings]
  );

  useEffect(() => {
    if (initialLine && initialLine > 0 && blocks.length > 0) {
      const id = window.requestAnimationFrame(() => scrollToLine(initialLine));
      return () => window.cancelAnimationFrame(id);
    }
  }, [initialLine, blocks.length, scrollToLine]);

  return (
    <div className="flex-1 min-w-0 min-h-0 flex overflow-hidden">
      {/* Left Table-of-Contents Chapter Rail */}
      {headings.length > 0 && (
        <aside
          data-atlas-scroll-id="paginated-modal-toc"
          data-ctrl-wheel-scroll="true"
          className="w-56 sm:w-64 border-r border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 overflow-y-auto atlas-thin-scroll p-3 space-y-1 shrink-0"
        >
          <div className="px-2 pb-1.5 mb-1 border-b border-[var(--atlas-border)] flex items-center gap-1.5 text-[11px] font-semibold text-[var(--atlas-ink-secondary)]">
            <ListTree className="w-3.5 h-3.5 text-[var(--atlas-accent)]" />
            <span>章节目录 ({headings.length})</span>
          </div>
          {headings.map((h, idx) => {
            const active = activeLine === h.line;
            const indentCls =
              h.level === 1 ? "pl-2 font-semibold" : h.level === 2 ? "pl-4" : "pl-6 text-[11px]";
            return (
              <div
                key={`${h.line}-${idx}`}
                className={`group/toc relative rounded-[7px] transition-colors ${
                  active
                    ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
                    : "hover:bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                }`}
              >
                <button
                  type="button"
                  onClick={(e) => {
                    if (e.ctrlKey || e.metaKey) {
                      onOpenExternalAtLine(h.line);
                      return;
                    }
                    scrollToLine(h.line, h.text);
                  }}
                  className={`w-full text-left py-1.5 pr-7 text-xs leading-snug truncate ${indentCls}`}
                  title={h.text}
                >
                  {h.text}
                </button>
                <button
                  type="button"
                  title="外部编辑器打开此章节 (Ctrl+点击)"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenExternalAtLine(h.line);
                  }}
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 w-5 h-5 rounded flex items-center justify-center text-[var(--atlas-ink-muted)] hover:text-white hover:bg-[var(--atlas-accent)] opacity-0 group-hover/toc:opacity-100 transition-opacity"
                >
                  <ArrowUpRight className="w-3 h-3" />
                </button>
              </div>
            );
          })}
        </aside>
      )}

      {/* Center White Academic Publication Paper Sheet */}
      <div
        ref={sheetScrollRef}
        data-atlas-scroll-id="paginated-modal-paper"
        data-ctrl-wheel-scroll="true"
        className="flex-1 min-w-0 overflow-y-auto atlas-thin-scroll bg-[var(--atlas-surface-subtle)] p-4 sm:p-6"
      >
        <article
          style={{
            zoom: zoomPct !== 100 ? `${zoomPct}%` : undefined,
          }}
          className="max-w-[820px] mx-auto rounded-[12px] bg-white dark:bg-slate-900/95 border border-slate-200/95 dark:border-slate-700/85 shadow-xl px-6 sm:px-10 py-6 sm:py-8"
        >
          {normalizedMd.trim().length > 0 ? (
            <AtlasMarkdown content={normalizedMd} variant="paper" />
          ) : blocks.length > 0 ? (
            <FormattedPaperBlocksView
              blocks={blocks}
              activeQuery={activeQuery}
              compact={false}
            />
          ) : (
            <div className="py-12 text-center text-xs text-[var(--atlas-ink-muted)]">
              暂无可展示的文档正文，可点击右上角在外部程序中打开。
            </div>
          )}
        </article>
      </div>
    </div>
  );
});
