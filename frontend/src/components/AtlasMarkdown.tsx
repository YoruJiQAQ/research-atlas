import React, { memo, useCallback, useMemo, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";
import { Check, Copy, ExternalLink, FolderTree, MessageSquare } from "lucide-react";
import { atlasApi } from "../lib/api";
import { copyToClipboard } from "../lib/format";
import { triggerExternalOpenAtPage } from "./PaginatedDocumentModal";
import { dispatchAtlasFolderJump } from "./UniversalFilePeek";

export interface AtlasMarkdownProps {
  content: string;
  variant?: "chat" | "paper";
  compact?: boolean;
  className?: string;
  onNavigateSession?: (sessionId: string) => void;
}

/**
 * Normalizes LaTeX delimiters (\[...\], \(...\)) outside fenced code blocks and
 * inline code spans so remark-math + rehype-katex render scientific equations,
 * \boxed{...}, fractions, matrices, and Greek notation without corrupting code.
 */
export function normalizeScientificMarkdown(raw: string): string {
  if (!raw) return "";
  const unix = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  // Split by fenced code blocks (```...``` or ~~~...~~~) and inline code (`...`)
  const codeTokenRe = /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`)/g;
  const parts = unix.split(codeTokenRe);

  return parts
    .map((segment, idx) => {
      // Odd indices are matched code blocks / inline code — keep 100% verbatim!
      if (idx % 2 === 1) return segment;

      let s = segment;

      // Convert \[ ... \] display equations -> $$\n...\n$$
      s = s.replace(/\\\[([\s\S]*?)\\\]/g, (_m, expr: string) => {
        const trimmed = expr.trim();
        return trimmed ? `\n\n$$\n${trimmed}\n$$\n\n` : "";
      });

      // Convert \( ... \) inline equations -> $...$
      s = s.replace(/\\\(([^\n]*?)\\\)/g, (_m, expr: string) => {
        const trimmed = expr.trim();
        return trimmed ? `$${trimmed}$` : "";
      });

      // Ensure single-line $$ ... $$ display equations with multiline content or tight surrounding text parse cleanly
      s = s.replace(/\$\$([\s\S]+?)\$\$/g, (full, expr: string) => {
        if (!expr.includes("\n")) return full;
        return `\n\n$$\n${expr.trim()}\n$$\n\n`;
      });

      // Support standalone \boxed{...} written outside $...$ math delimiters
      s = s.replace(
        /(^|[^$\\A-Za-z])(\\boxed\{(?:[^{}]|\{[^{}]*\})+\})/g,
        (_m, prefix: string, boxedExpr: string) => `${prefix}$${boxedExpr}$`
      );

      return s;
    })
    .join("");
}

function extractNodePlainText(node: React.ReactNode): string {
  if (node === null || node === undefined || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractNodePlainText).join("");
  if (React.isValidElement<{ children?: React.ReactNode }>(node)) {
    return extractNodePlainText(node.props.children);
  }
  return "";
}

const ALERT_META: Record<
  string,
  { label: string; borderCls: string; bgCls: string; titleCls: string }
> = {
  NOTE: {
    label: "说明",
    borderCls: "border-l-sky-500",
    bgCls: "bg-sky-500/[0.07]",
    titleCls: "text-sky-700 dark:text-sky-300",
  },
  TIP: {
    label: "提示",
    borderCls: "border-l-emerald-500",
    bgCls: "bg-emerald-500/[0.07]",
    titleCls: "text-emerald-700 dark:text-emerald-300",
  },
  IMPORTANT: {
    label: "重点",
    borderCls: "border-l-teal-500",
    bgCls: "bg-teal-500/[0.08]",
    titleCls: "text-teal-700 dark:text-teal-300",
  },
  WARNING: {
    label: "注意",
    borderCls: "border-l-amber-500",
    bgCls: "bg-amber-500/[0.09]",
    titleCls: "text-amber-700 dark:text-amber-300",
  },
  CAUTION: {
    label: "警示",
    borderCls: "border-l-rose-500",
    bgCls: "bg-rose-500/[0.09]",
    titleCls: "text-rose-700 dark:text-rose-300",
  },
};

const FencedCodeBlock = memo(function FencedCodeBlock({
  lang,
  code,
  isPaper,
}: {
  lang: string;
  code: string;
  isPaper: boolean;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(
    async (e: React.MouseEvent) => {
      e.stopPropagation();
      const ok = await copyToClipboard(code);
      if (ok) {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1200);
      }
    },
    [code]
  );

  return (
    <div
      onClick={(e) => e.stopPropagation()}
      className={`my-2 rounded-[8px] border overflow-hidden ${
        isPaper
          ? "border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900/90"
          : "border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)]/85"
      }`}
    >
      <div
        className={`px-2.5 py-1 flex items-center justify-between gap-2 border-b text-[10px] font-mono ${
          isPaper
            ? "border-slate-200/85 dark:border-slate-700/85 bg-slate-100/90 dark:bg-slate-800/80 text-slate-600 dark:text-slate-300"
            : "border-[var(--atlas-border)] bg-[var(--atlas-surface)]/75 text-[var(--atlas-ink-muted)]"
        }`}
      >
        <span className="uppercase tracking-wider font-semibold">
          {lang || "code"}
        </span>
        <button
          type="button"
          onClick={(e) => void handleCopy(e)}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:bg-[var(--atlas-surface-subtle)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-accent)] transition-colors"
        >
          {copied ? (
            <>
              <Check className="w-2.5 h-2.5 text-emerald-500" />
              <span className="text-emerald-600 dark:text-emerald-300">已复制</span>
            </>
          ) : (
            <>
              <Copy className="w-2.5 h-2.5" />
              <span>复制</span>
            </>
          )}
        </button>
      </div>
      <pre className="p-2.5 overflow-x-auto atlas-thin-scroll font-mono text-[11px] leading-relaxed text-[var(--atlas-ink)] m-0">
        <code>{code}</code>
      </pre>
    </div>
  );
});

function parseFileHrefTarget(href: string): { winPath: string; line: number | null } | null {
  if (!/^file:\/\//i.test(href)) return null;
  try {
    const hashIdx = href.indexOf("#");
    const rawUrlPart = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
    const hashPart = hashIdx >= 0 ? href.slice(hashIdx + 1) : "";
    const lineMatch = hashPart.match(/^L(\d+)/i);
    const line = lineMatch ? Number(lineMatch[1]) : null;

    let pathPart = decodeURIComponent(rawUrlPart.replace(/^file:\/\/\/?/i, ""));
    if (/^[A-Za-z]:/.test(pathPart)) {
      pathPart = pathPart.replace(/\//g, "\\");
    } else if (!pathPart.startsWith("/")) {
      pathPart = `/${pathPart}`;
    }
    return { winPath: pathPart, line: line && Number.isFinite(line) ? line : null };
  } catch {
    return null;
  }
}

export const AtlasMarkdown = memo(function AtlasMarkdown({
  content,
  variant = "chat",
  compact = false,
  className = "",
  onNavigateSession,
}: AtlasMarkdownProps) {
  const isPaper = variant === "paper";

  const normalized = useMemo(
    () => normalizeScientificMarkdown(content),
    [content]
  );

  const components: Components = useMemo(
    () => ({
      h1: ({ children }) => {
        const plain = extractNodePlainText(children).trim();
        return (
          <h1
            data-atlas-md-heading={plain}
            className={
              isPaper
                ? compact
                  ? "text-[14.5px] font-bold text-slate-900 dark:text-slate-50 mt-2.5 mb-1.5 pb-1 border-b border-slate-200 dark:border-slate-700 leading-snug"
                  : "text-[19px] font-bold text-slate-900 dark:text-slate-50 mt-4 mb-2 pb-1.5 border-b border-slate-200 dark:border-slate-700 leading-snug first:mt-0"
                : "text-[14px] font-bold text-[var(--atlas-ink)] mt-2.5 mb-1 pb-1 border-b border-[var(--atlas-border)] leading-snug first:mt-0"
            }
          >
            {children}
          </h1>
        );
      },
      h2: ({ children }) => {
        const plain = extractNodePlainText(children).trim();
        return (
          <h2
            data-atlas-md-heading={plain}
            className={
              isPaper
                ? compact
                  ? "text-[13px] font-bold text-slate-900 dark:text-slate-100 mt-2 mb-1 leading-snug"
                  : "text-[16px] font-bold text-slate-900 dark:text-slate-100 mt-4 mb-1.5 leading-snug first:mt-0"
                : "text-[13px] font-bold text-[var(--atlas-ink)] mt-2.5 mb-1 leading-snug first:mt-0"
            }
          >
            {children}
          </h2>
        );
      },
      h3: ({ children }) => {
        const plain = extractNodePlainText(children).trim();
        return (
          <h3
            data-atlas-md-heading={plain}
            className={
              isPaper
                ? compact
                  ? "text-[12px] font-semibold text-slate-800 dark:text-slate-100 mt-1.5 mb-0.5 leading-snug"
                  : "text-[14px] font-semibold text-slate-800 dark:text-slate-100 mt-3 mb-1 leading-snug"
                : "text-[12.5px] font-semibold text-[var(--atlas-ink)] mt-2 mb-0.5 leading-snug"
            }
          >
            {children}
          </h3>
        );
      },
      h4: ({ children }) => {
        const plain = extractNodePlainText(children).trim();
        return (
          <h4
            data-atlas-md-heading={plain}
            className="text-xs font-semibold text-[var(--atlas-ink)] mt-1.5 mb-0.5 leading-snug"
          >
            {children}
          </h4>
        );
      },
      p: ({ children }) => (
        <p
          className={
            isPaper
              ? compact
                ? "my-1.5 text-[11.5px] leading-[1.62] text-slate-700 dark:text-slate-200"
                : "my-2 text-[13.5px] leading-[1.74] text-slate-700 dark:text-slate-200"
              : "my-1.5 text-xs leading-[1.68] text-[var(--atlas-ink-secondary)] first:mt-0 last:mb-0"
          }
        >
          {children}
        </p>
      ),
      strong: ({ children }) => (
        <strong
          className={
            isPaper
              ? "font-semibold text-slate-900 dark:text-white"
              : "font-semibold text-[var(--atlas-ink)]"
          }
        >
          {children}
        </strong>
      ),
      em: ({ children }) => <em className="italic">{children}</em>,
      del: ({ children }) => (
        <del className="line-through opacity-70">{children}</del>
      ),
      ul: ({ children }) => (
        <ul
          className={
            isPaper && !compact
              ? "my-2 pl-5 list-disc space-y-1 text-[13.5px] leading-[1.7] text-slate-700 dark:text-slate-200"
              : "my-1.5 pl-5 list-disc space-y-0.5 text-xs leading-[1.65] text-[var(--atlas-ink-secondary)]"
          }
        >
          {children}
        </ul>
      ),
      ol: ({ children }) => (
        <ol
          className={
            isPaper && !compact
              ? "my-2 pl-5 list-decimal space-y-1 text-[13.5px] leading-[1.7] text-slate-700 dark:text-slate-200"
              : "my-1.5 pl-5 list-decimal space-y-0.5 text-xs leading-[1.65] text-[var(--atlas-ink-secondary)]"
          }
        >
          {children}
        </ol>
      ),
      li: ({ children }) => <li className="leading-relaxed">{children}</li>,
      input: ({ type, checked }) => {
        if (type === "checkbox") {
          return (
            <input
              type="checkbox"
              checked={Boolean(checked)}
              readOnly
              className="mr-1.5 align-middle accent-[var(--atlas-accent)] rounded"
            />
          );
        }
        return null;
      },
      hr: () => (
        <hr className="my-2.5 border-0 border-t border-[var(--atlas-border)]" />
      ),
      blockquote: ({ children }) => {
        const plain = extractNodePlainText(children).trim();
        const alertMatch = plain.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*/i);
        if (alertMatch) {
          const kind = alertMatch[1].toUpperCase();
          const meta = ALERT_META[kind] ?? ALERT_META.NOTE;
          const bodyText = plain.slice(alertMatch[0].length).trim();
          return (
            <div
              className={`my-2 rounded-r-[8px] border border-[var(--atlas-border)] border-l-[3px] ${meta.borderCls} ${meta.bgCls} px-3 py-2 space-y-0.5`}
            >
              <div className={`text-[11px] font-semibold ${meta.titleCls}`}>
                {meta.label}
              </div>
              {bodyText && (
                <div className="text-xs leading-relaxed text-[var(--atlas-ink-secondary)]">
                  {bodyText}
                </div>
              )}
            </div>
          );
        }
        return (
          <blockquote className="my-2 pl-3 pr-2.5 py-1.5 rounded-r-[7px] border-l-[3px] border-[var(--atlas-accent)]/65 bg-[var(--atlas-surface-elevated)]/55 text-[var(--atlas-ink-secondary)]">
            {children}
          </blockquote>
        );
      },
      table: ({ children }) => (
        <div
          onClick={(e) => e.stopPropagation()}
          className="my-2.5 overflow-x-auto rounded-[8px] border border-[var(--atlas-border-strong)]/80 bg-[var(--atlas-surface)] shadow-2xs atlas-thin-scroll"
        >
          <table className="w-full border-collapse text-left text-[11.5px] leading-snug tabular-nums">
            {children}
          </table>
        </div>
      ),
      thead: ({ children }) => (
        <thead className="bg-[var(--atlas-surface-elevated)] border-b border-[var(--atlas-border-strong)]/80 text-[var(--atlas-ink)]">
          {children}
        </thead>
      ),
      tbody: ({ children }) => (
        <tbody className="divide-y divide-[var(--atlas-border)]">
          {children}
        </tbody>
      ),
      tr: ({ children }) => (
        <tr className="hover:bg-[var(--atlas-surface-elevated)]/50 transition-colors">
          {children}
        </tr>
      ),
      th: ({ children }) => (
        <th className="px-2.5 py-1.5 font-semibold text-[var(--atlas-ink)] border-r last:border-r-0 border-[var(--atlas-border)]/75 whitespace-nowrap">
          {children}
        </th>
      ),
      td: ({ children }) => (
        <td className="px-2.5 py-1.5 text-[var(--atlas-ink-secondary)] border-r last:border-r-0 border-[var(--atlas-border)]/65 align-top">
          {children}
        </td>
      ),
      pre: ({ children }) => <>{children}</>,
      code: ({ className: codeCls, children }) => {
        const rawCode = String(children ?? "").replace(/\n$/, "");
        const langMatch = /language-([a-zA-Z0-9_+-]+)/.exec(codeCls || "");
        const isBlock = Boolean(langMatch) || rawCode.includes("\n");
        if (isBlock) {
          return (
            <FencedCodeBlock
              lang={langMatch?.[1] ?? ""}
              code={rawCode}
              isPaper={isPaper}
            />
          );
        }
        return (
          <code
            className={
              isPaper
                ? "mx-0.5 px-1.5 py-0.2 rounded-[4px] font-mono text-[0.9em] bg-slate-100 dark:bg-slate-800 border border-slate-200/90 dark:border-slate-700 text-teal-800 dark:text-teal-200 break-words"
                : "mx-0.5 px-1.5 py-0.2 rounded-[4px] font-mono text-[11px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)] text-[var(--atlas-ink)] break-words"
            }
          >
            {children}
          </code>
        );
      },
      a: ({ href, children }) => {
        const url = (href ?? "").trim();
        const fileTarget = parseFileHrefTarget(url);
        if (fileTarget) {
          const baseName =
            fileTarget.winPath.split(/[\\/]/).filter(Boolean).pop() ||
            fileTarget.winPath;
          return (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                if (e.ctrlKey || e.metaKey || fileTarget.line) {
                  void triggerExternalOpenAtPage({
                    absPath: fileTarget.winPath,
                    line: fileTarget.line,
                  });
                  return;
                }
                dispatchAtlasFolderJump({
                  absPath: fileTarget.winPath,
                  fileName: baseName,
                });
              }}
              title={`${fileTarget.winPath}${fileTarget.line ? ` (第 ${fileTarget.line} 行)` : ""} · 点击在文件夹定位，Ctrl+点击打开`}
              className="mx-0.5 inline-flex items-center gap-1 px-1.5 py-0.2 rounded text-[11px] font-medium bg-[var(--atlas-accent-soft)]/60 border border-[var(--atlas-accent)]/35 text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent)] hover:text-white transition-colors align-baseline"
            >
              <FolderTree className="w-2.5 h-2.5 shrink-0" />
              <span>{children}</span>
            </button>
          );
        }

        if (/^(?:conversation|codex):\/\//i.test(url)) {
          const convId = url
            .replace(/^(?:conversation|codex):\/\/(?:threads\/)?/i, "")
            .split(/[/?#]/)[0];
          return (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                if (onNavigateSession && convId) {
                  onNavigateSession(convId);
                } else if (convId) {
                  void atlasApi
                    .openAction({
                      target_kind: url.toLowerCase().startsWith("codex:")
                        ? "codex_thread"
                        : "antigravity_cli",
                      session_id: convId,
                    })
                    .catch(() => {});
                }
              }}
              title={url}
              className="mx-0.5 inline-flex items-center gap-1 px-1.5 py-0.2 rounded text-[11px] font-medium bg-[var(--atlas-accent-soft)]/60 border border-[var(--atlas-accent)]/35 text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent)] hover:text-white transition-colors align-baseline"
            >
              <MessageSquare className="w-2.5 h-2.5 shrink-0" />
              <span>{children}</span>
            </button>
          );
        }

        return (
          <a
            href={url || undefined}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => e.stopPropagation()}
            className="inline-flex items-center gap-0.5 text-[var(--atlas-accent)] underline underline-offset-2 hover:opacity-85 break-all"
          >
            <span>{children}</span>
            {/^https?:\/\//i.test(url) && (
              <ExternalLink className="w-2.5 h-2.5 shrink-0 inline" />
            )}
          </a>
        );
      },
    }),
    [isPaper, compact, onNavigateSession]
  );

  if (!normalized.trim()) {
    return (
      <span className="text-xs text-[var(--atlas-ink-muted)]">
        （该步仅包含工具调用，无正文文本输出）
      </span>
    );
  }

  return (
    <div
      className={`atlas-markdown-body min-w-0 break-words overflow-x-hidden ${className}`}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }]]}
        components={components}
      >
        {normalized}
      </ReactMarkdown>
    </div>
  );
});
