import React, {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { domToPng } from "modern-screenshot";
import {
  Bot,
  Check,
  Copy,
  Eye,
  GripHorizontal,
  Loader2,
  MapPin,
  MoveUpRight,
  Pencil,
  Plus,
  Square,
  Trash2,
  Type,
  Undo2,
  X,
  Zap,
} from "lucide-react";
import { atlasApi } from "../lib/api";
import { copyToClipboard } from "../lib/format";
import type {
  QuoteAnnotationItem,
  QuoteIntentMode,
  QuotePageContext,
  QuoteTargetAgent,
} from "../types/atlas";
import type { ThemeMode } from "../types/ui";
import { dismissUniversalPeekImmediate } from "./UniversalFilePeek";

/* ---------------------------------------------------------------------------
 * 1. Singleton Store & Global Summon API (`summonPageQuoteSketch`)
 * --------------------------------------------------------------------------- */
interface PageQuoteStoreState {
  open: boolean;
  contextOverride: Partial<QuotePageContext> | null;
  nonce: number;
}

const CLOSED_QUOTE_STORE: PageQuoteStoreState = {
  open: false,
  contextOverride: null,
  nonce: 0,
};

let quoteStoreState: PageQuoteStoreState = CLOSED_QUOTE_STORE;
const quoteListeners = new Set<() => void>();

function emitQuoteStore(): void {
  for (const fn of quoteListeners) fn();
}

function subscribeQuoteStore(listener: () => void): () => void {
  quoteListeners.add(listener);
  return () => quoteListeners.delete(listener);
}

function getQuoteStoreSnapshot(): PageQuoteStoreState {
  return quoteStoreState;
}

export function summonPageQuoteSketch(
  contextOverride?: Partial<QuotePageContext>
): void {
  dismissUniversalPeekImmediate();
  quoteStoreState = {
    open: true,
    contextOverride: contextOverride ?? null,
    nonce: quoteStoreState.nonce + 1,
  };
  emitQuoteStore();
}

export function closePageQuoteSketch(): void {
  if (!quoteStoreState.open) return;
  quoteStoreState = CLOSED_QUOTE_STORE;
  emitQuoteStore();
}

export function usePageQuoteSketchOpen(): boolean {
  return useSyncExternalStore(
    subscribeQuoteStore,
    () => quoteStoreState.open,
    () => false
  );
}

/* ---------------------------------------------------------------------------
 * 2. Vector Sketch Geometry Types & High-DPI Canvas Compositor
 * --------------------------------------------------------------------------- */
type SketchToolKind = "arrow" | "text" | "pen" | "box";

interface SketchPoint {
  x: number;
  y: number;
}

type SketchShape =
  | {
      id: string;
      kind: "arrow";
      color: string;
      x1: number;
      y1: number;
      x2: number;
      y2: number;
    }
  | {
      id: string;
      kind: "box";
      color: string;
      x1: number;
      y1: number;
      x2: number;
      y2: number;
    }
  | {
      id: string;
      kind: "pen";
      color: string;
      points: SketchPoint[];
    }
  | {
      id: string;
      kind: "text";
      color: string;
      x: number;
      y: number;
      text: string;
    };

const SKETCH_COLORS: Array<{ hex: string; label: string }> = [
  { hex: "#ef4444", label: "醒目红" },
  { hex: "#f59e0b", label: "琥珀金" },
  { hex: "#0ea5a4", label: "青色" },
];

const INTENT_MODES: Array<{
  id: QuoteIntentMode;
  label: string;
  placeholder: string;
}> = [
  {
    id: "ask",
    label: "询问页面内容",
    placeholder: "输入关于当前页面、图表或文档的问题（留空也可直接发送手绘标注）…",
  },
  {
    id: "modify_ui_or_data",
    label: "让 AI 修改此页 / 调整归属",
    placeholder: "说明想如何修改此页面的布局、功能或文件分类归属…",
  },
  {
    id: "explain_sketch",
    label: "按图中箭头与文字处理",
    placeholder: "补充一句整体指令（AI 会读取画面上的箭头和文字批注执行）…",
  },
];

function pct(val: number, total: number): string {
  if (!total || total <= 0) return "0%";
  return `${Math.round((Math.max(0, Math.min(total, val)) / total) * 100)}%`;
}

function serializeAnnotationsForBackend(
  shapes: SketchShape[],
  vw: number,
  vh: number
): QuoteAnnotationItem[] {
  const items: QuoteAnnotationItem[] = [];
  for (const s of shapes) {
    if (s.kind === "arrow") {
      items.push({
        kind: "arrow",
        color: s.color,
        coords_norm: `(${pct(s.x1, vw)}, ${pct(s.y1, vh)}) -> (${pct(s.x2, vw)}, ${pct(s.y2, vh)})`,
      });
    } else if (s.kind === "text") {
      const clean = s.text.trim();
      if (!clean) continue;
      items.push({
        kind: "text",
        label: clean,
        color: s.color,
        coords_norm: `(${pct(s.x, vw)}, ${pct(s.y, vh)})`,
      });
    } else if (s.kind === "box") {
      const minX = Math.min(s.x1, s.x2);
      const minY = Math.min(s.y1, s.y2);
      const maxX = Math.max(s.x1, s.x2);
      const maxY = Math.max(s.y1, s.y2);
      items.push({
        kind: "box",
        color: s.color,
        coords_norm: `[${pct(minX, vw)}, ${pct(minY, vh)} .. ${pct(maxX, vw)}, ${pct(maxY, vh)}]`,
      });
    } else if (s.kind === "pen" && s.points.length >= 2) {
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (const p of s.points) {
        if (p.x < minX) minX = p.x;
        if (p.y < minY) minY = p.y;
        if (p.x > maxX) maxX = p.x;
        if (p.y > maxY) maxY = p.y;
      }
      items.push({
        kind: "pen",
        color: s.color,
        coords_norm: `[${pct(minX, vw)}, ${pct(minY, vh)} .. ${pct(maxX, vw)}, ${pct(maxY, vh)}]`,
      });
    }
  }
  return items;
}

function computeArrowHeadPoints(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  headLen = 14
): string {
  const angle = Math.atan2(y2 - y1, x2 - x1);
  const spread = Math.PI / 6.2;
  const lx = x2 - headLen * Math.cos(angle - spread);
  const ly = y2 - headLen * Math.sin(angle - spread);
  const rx = x2 - headLen * Math.cos(angle + spread);
  const ry = y2 - headLen * Math.sin(angle + spread);
  return `${x2.toFixed(1)},${y2.toFixed(1)} ${lx.toFixed(1)},${ly.toFixed(1)} ${rx.toFixed(1)},${ry.toFixed(1)}`;
}

function drawRoundedRectPath(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number
): void {
  const rad = Math.min(r, Math.abs(w) * 0.5, Math.abs(h) * 0.5);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

function paintShapesOntoCanvas(
  ctx: CanvasRenderingContext2D,
  shapes: SketchShape[],
  isDark: boolean
): void {
  const haloColor = isDark ? "rgba(2, 6, 23, 0.85)" : "rgba(255, 255, 255, 0.92)";

  for (const s of shapes) {
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    if (s.kind === "arrow") {
      const dx = s.x2 - s.x1;
      const dy = s.y2 - s.y1;
      const len = Math.hypot(dx, dy);
      if (len >= 4) {
        const angle = Math.atan2(dy, dx);
        const headLen = Math.min(18, Math.max(11, len * 0.24));
        const spread = Math.PI / 6.2;
        const shaftEndX = s.x2 - headLen * 0.55 * Math.cos(angle);
        const shaftEndY = s.y2 - headLen * 0.55 * Math.sin(angle);

        // Contrast halo
        ctx.strokeStyle = haloColor;
        ctx.lineWidth = 6;
        ctx.beginPath();
        ctx.moveTo(s.x1, s.y1);
        ctx.lineTo(shaftEndX, shaftEndY);
        ctx.stroke();

        // Main shaft
        ctx.strokeStyle = s.color;
        ctx.lineWidth = 3.2;
        ctx.beginPath();
        ctx.moveTo(s.x1, s.y1);
        ctx.lineTo(shaftEndX, shaftEndY);
        ctx.stroke();

        // Arrowhead
        const lx = s.x2 - headLen * Math.cos(angle - spread);
        const ly = s.y2 - headLen * Math.sin(angle - spread);
        const rx = s.x2 - headLen * Math.cos(angle + spread);
        const ry = s.y2 - headLen * Math.sin(angle + spread);

        ctx.fillStyle = s.color;
        ctx.strokeStyle = haloColor;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(s.x2, s.y2);
        ctx.lineTo(lx, ly);
        ctx.lineTo(rx, ry);
        ctx.closePath();
        ctx.stroke();
        ctx.fill();
      }
    } else if (s.kind === "box") {
      const x = Math.min(s.x1, s.x2);
      const y = Math.min(s.y1, s.y2);
      const w = Math.abs(s.x2 - s.x1);
      const h = Math.abs(s.y2 - s.y1);
      if (w >= 4 && h >= 4) {
        drawRoundedRectPath(ctx, x, y, w, h, 8);
        ctx.fillStyle = `${s.color}18`;
        ctx.fill();
        ctx.strokeStyle = haloColor;
        ctx.lineWidth = 5;
        ctx.stroke();
        ctx.strokeStyle = s.color;
        ctx.lineWidth = 2.6;
        ctx.stroke();
      }
    } else if (s.kind === "pen" && s.points.length >= 2) {
      ctx.beginPath();
      ctx.moveTo(s.points[0].x, s.points[0].y);
      for (let i = 1; i < s.points.length; i += 1) {
        ctx.lineTo(s.points[i].x, s.points[i].y);
      }
      ctx.strokeStyle = haloColor;
      ctx.lineWidth = 5.4;
      ctx.stroke();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2.8;
      ctx.stroke();
    } else if (s.kind === "text" && s.text.trim()) {
      const lines = s.text.trim().split("\n");
      ctx.font =
        '600 13.5px "Inter", "PingFang SC", "Microsoft YaHei UI", sans-serif';
      const padX = 9;
      const padY = 6;
      const lineH = 18;
      let maxW = 0;
      for (const ln of lines) {
        maxW = Math.max(maxW, ctx.measureText(ln).width);
      }
      const boxW = maxW + padX * 2;
      const boxH = lines.length * lineH + padY * 2 - 2;

      drawRoundedRectPath(ctx, s.x, s.y, boxW, boxH, 7);
      ctx.fillStyle = isDark
        ? "rgba(15, 23, 42, 0.94)"
        : "rgba(255, 255, 255, 0.96)";
      ctx.fill();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2;
      ctx.stroke();

      ctx.fillStyle = isDark ? "#f8fafc" : "#0f172a";
      ctx.textBaseline = "top";
      lines.forEach((ln, idx) => {
        ctx.fillText(ln, s.x + padX, s.y + padY + idx * lineH);
      });
    }
    ctx.restore();
  }
}

async function captureViewportCompositeDataUrl(
  shapes: SketchShape[],
  isDark: boolean,
  overlayRootEl: HTMLElement | null
): Promise<string | null> {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return null;
  }
  const vw = Math.max(320, window.innerWidth);
  const vh = Math.max(240, window.innerHeight);
  const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));

  if (overlayRootEl) {
    overlayRootEl.style.visibility = "hidden";
  }

  let basePngUrl: string | null = null;
  try {
    await new Promise<void>((resolve) =>
      window.requestAnimationFrame(() => resolve())
    );
    basePngUrl = await Promise.race([
      domToPng(document.documentElement, {
        width: vw,
        height: vh,
        scale: dpr,
        backgroundColor: isDark ? "#090d12" : "#fafafa",
        style: {
          transform: "none",
        },
        filter: (node) => {
          if (node instanceof HTMLElement && node.dataset.quoteIgnoreCapture === "true") {
            return false;
          }
          return true;
        },
      }),
      new Promise<null>((resolve) => window.setTimeout(() => resolve(null), 3500)),
    ]);
  } catch {
    basePngUrl = null;
  } finally {
    if (overlayRootEl) {
      overlayRootEl.style.visibility = "visible";
    }
  }

  const canvas = document.createElement("canvas");
  canvas.width = Math.round(vw * dpr);
  canvas.height = Math.round(vh * dpr);
  const ctx = canvas.getContext("2d");
  if (!ctx) return basePngUrl;

  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.fillStyle = isDark ? "#090d12" : "#fafafa";
  ctx.fillRect(0, 0, vw, vh);

  if (basePngUrl) {
    try {
      const img = await new Promise<HTMLImageElement>((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error("img_decode_failed"));
        el.src = basePngUrl!;
      });
      ctx.drawImage(img, 0, 0, vw, vh);
    } catch {
      // Fall back to visible DOM images/canvases below
      paintVisibleDomMediaFallback(ctx, vw, vh);
    }
  } else {
    paintVisibleDomMediaFallback(ctx, vw, vh);
  }

  // Composite crisp high-DPI vector annotations directly on top!
  paintShapesOntoCanvas(ctx, shapes, isDark);
  ctx.restore();

  try {
    return canvas.toDataURL("image/png");
  } catch {
    return basePngUrl;
  }
}

function paintVisibleDomMediaFallback(
  ctx: CanvasRenderingContext2D,
  vw: number,
  vh: number
): void {
  try {
    const mediaEls = document.querySelectorAll<HTMLImageElement | HTMLCanvasElement>(
      "canvas, img"
    );
    mediaEls.forEach((el) => {
      if (el.closest("[data-quote-ignore-capture='true']")) return;
      const r = el.getBoundingClientRect();
      if (r.width < 12 || r.height < 12) return;
      if (r.bottom < 0 || r.right < 0 || r.top > vh || r.left > vw) return;
      try {
        ctx.drawImage(el, r.left, r.top, r.width, r.height);
      } catch {
        // Ignore cross-origin or incomplete image
      }
    });
  } catch {
    // Ignore
  }
}

function buildClientFallbackPrompt(
  ctx: QuotePageContext,
  intentMode: QuoteIntentMode,
  instruction: string,
  annotations: QuoteAnnotationItem[]
): string {
  const lines: string[] = [
    "[Research Atlas 页面引用]",
    `页面位置：${ctx.surface_label_zh}`,
  ];
  if (ctx.project_name || ctx.project_id) {
    lines.push(
      `所属项目：${ctx.project_name || ctx.project_id}${
        ctx.project_id && ctx.project_name ? ` (${ctx.project_id})` : ""
      }`
    );
  }
  if (ctx.folder_rel_path) {
    lines.push(`当前目录：${ctx.folder_rel_path}`);
  }
  if (ctx.file_name || ctx.file_abs_path) {
    const posix = (ctx.file_abs_path ?? "").replace(/\\/g, "/");
    const filePart = posix
      ? `[${ctx.file_name || posix}](file:///${posix.replace(/^\/+/, "")})`
      : ctx.file_name || "";
    lines.push(
      `目标文件：${filePart}${ctx.page_no ? ` · 第 ${ctx.page_no} 页` : ""}`
    );
  }
  if (ctx.extra_summary) {
    lines.push(`当前视图摘要：${ctx.extra_summary}`);
  }
  if (annotations.length > 0) {
    lines.push("手绘草稿批注：");
    annotations.forEach((a) => {
      const kindZh =
        a.kind === "arrow"
          ? "箭头"
          : a.kind === "text"
            ? "文字批注"
            : a.kind === "box"
              ? "框选"
              : "画笔";
      lines.push(
        `- [${kindZh}] ${a.coords_norm || ""}${a.label ? `: "${a.label}"` : ""}`
      );
    });
  }
  if (intentMode === "modify_ui_or_data" || ctx.ui_component_path) {
    lines.push(
      `面板源码与数据入口：research-atlas${
        ctx.ui_component_path ? ` · 对应前端组件：${ctx.ui_component_path}` : ""
      }`
    );
  }
  lines.push(
    `用户诉求：${
      instruction.trim() || "请结合上述引用页面与手绘标注内容进行分析或修改处理。"
    }`
  );
  return lines.join("\n");
}

/* ---------------------------------------------------------------------------
 * 3. Main Overlay Component (<PageQuoteSketchOverlay />)
 * --------------------------------------------------------------------------- */
export interface PageQuoteSketchOverlayProps {
  theme: ThemeMode;
  fallbackContext: QuotePageContext;
  onNotify: (
    tone: "info" | "success" | "warning" | "error",
    title: string,
    detail?: string
  ) => void;
}

export const PageQuoteSketchOverlay = memo(function PageQuoteSketchOverlay({
  theme,
  fallbackContext,
  onNotify,
}: PageQuoteSketchOverlayProps) {
  const snap = useSyncExternalStore(
    subscribeQuoteStore,
    getQuoteStoreSnapshot,
    () => CLOSED_QUOTE_STORE
  );

  const [tool, setTool] = useState<SketchToolKind>("arrow");
  const [color, setColor] = useState<string>("#ef4444");
  const [passthrough, setPassthrough] = useState(false);
  const [shapes, setShapes] = useState<SketchShape[]>([]);
  const [draftShape, setDraftShape] = useState<SketchShape | null>(null);
  const [editingTextId, setEditingTextId] = useState<string | null>(null);

  const [intentMode, setIntentMode] = useState<QuoteIntentMode>("ask");
  const [instruction, setInstruction] = useState("");
  const [busyTarget, setBusyTarget] = useState<QuoteTargetAgent | null>(null);
  const [copiedFlash, setCopiedFlash] = useState(false);

  // Draggable floating studio dock coordinates
  const [dockPos, setDockPos] = useState<{ x: number; y: number } | null>(null);
  const dockRef = useRef<HTMLDivElement | null>(null);
  const overlayRootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const drawSessionRef = useRef<{
    id: string;
    kind: "arrow" | "box" | "pen";
    startX: number;
    startY: number;
    points: SketchPoint[];
  } | null>(null);

  const textDragRef = useRef<{
    id: string;
    startClientX: number;
    startClientY: number;
    origX: number;
    origY: number;
    moved: boolean;
  } | null>(null);

  const dockDragRef = useRef<{
    startClientX: number;
    startClientY: number;
    origX: number;
    origY: number;
  } | null>(null);

  // Reset per-summon transient drawing/input state when newly summoned
  useEffect(() => {
    if (!snap.open) return;
    setTool("arrow");
    setPassthrough(false);
    setShapes([]);
    setDraftShape(null);
    setEditingTextId(null);
    setIntentMode("ask");
    setInstruction("");
    setBusyTarget(null);
    setCopiedFlash(false);
    const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    const dockW = Math.min(540, vw - 24);
    setDockPos({
      x: Math.max(12, Math.round((vw - dockW) * 0.5)),
      y: Math.max(14, vh - 218),
    });
  }, [snap.open, snap.nonce]);

  // Global Ctrl+Shift+A toggle shortcut + Esc / Ctrl+Z inside overlay
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "a") {
        e.preventDefault();
        if (quoteStoreState.open) {
          closePageQuoteSketch();
        } else {
          summonPageQuoteSketch();
        }
        return;
      }

      if (!snap.open) return;

      const target = e.target as HTMLElement | null;
      const inTextInput =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        Boolean(target?.isContentEditable);

      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        if (editingTextId) {
          setEditingTextId(null);
          return;
        }
        closePageQuoteSketch();
        return;
      }

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !inTextInput) {
        e.preventDefault();
        setShapes((prev) => prev.slice(0, -1));
      }
    };

    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [snap.open, editingTextId]);

  // Merge active DOM context + summon contextOverride + App fallbackContext
  const effectiveContext: QuotePageContext = useMemo(() => {
    const ov = snap.contextOverride;
    const base: QuotePageContext = {
      ...fallbackContext,
      ...ov,
      surface: ov?.surface || fallbackContext.surface || "overview_deck",
      surface_label_zh:
        ov?.surface_label_zh || fallbackContext.surface_label_zh || "项目总览工作台",
    };

    if (!ov && typeof document !== "undefined") {
      const docModal = document.querySelector("[aria-modal='true']");
      const structModal = document.querySelector(
        "[data-project-structure-popover='true']"
      );
      if (docModal) {
        const label = docModal.getAttribute("aria-label") || "";
        base.surface = "document_modal";
        base.surface_label_zh = label || "文档分页检视";
        base.ui_component_path =
          "frontend/src/components/PaginatedDocumentModal.tsx";
      } else if (structModal) {
        base.surface = "project_structure_canvas";
        base.surface_label_zh = "项目空间结构画布";
        base.ui_component_path =
          "frontend/src/components/ProjectStructurePopover.tsx";
      }
    }
    return base;
  }, [fallbackContext, snap.contextOverride]);

  const effectiveIntentMode: QuoteIntentMode = useMemo(() => {
    if (
      intentMode === "ask" &&
      shapes.length > 0 &&
      instruction.trim().length === 0
    ) {
      return "explain_sketch";
    }
    return intentMode;
  }, [intentMode, shapes.length, instruction]);

  const handleDispatch = useCallback(
    async (targetAgent: QuoteTargetAgent) => {
      if (busyTarget) return;
      setEditingTextId(null);
      setBusyTarget(targetAgent);

      const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
      const vh = typeof window !== "undefined" ? window.innerHeight : 800;
      const isDark =
        theme === "dark" ||
        (typeof document !== "undefined" &&
          document.documentElement.classList.contains("dark"));

      // Filter out empty text callouts
      const cleanShapes = shapes.filter(
        (s) => s.kind !== "text" || s.text.trim().length > 0
      );
      const annotationItems = serializeAnnotationsForBackend(
        cleanShapes,
        vw,
        vh
      );

      try {
        const imageDataUrl = await captureViewportCompositeDataUrl(
          cleanShapes,
          isDark,
          overlayRootRef.current
        );

        const res = await atlasApi.quoteToAgent({
          target_agent: targetAgent,
          intent_mode: effectiveIntentMode,
          user_instruction: instruction.trim() || null,
          image_data_url: imageDataUrl,
          annotation_items: annotationItems,
          page_context: effectiveContext,
        });

        const promptToCopy =
          res.quoted_prompt ||
          buildClientFallbackPrompt(
            effectiveContext,
            effectiveIntentMode,
            instruction,
            annotationItems
          );
        await copyToClipboard(promptToCopy);

        if (targetAgent === "copy_only") {
          setCopiedFlash(true);
          window.setTimeout(() => setCopiedFlash(false), 1500);
          onNotify(
            "success",
            "✓ 已保存带批注截图并复制页面引用",
            res.saved_image_path
              ? `截图已存至 ${res.saved_image_path} · 可直接 Ctrl+V 粘贴到对话`
              : "引用内容已复制，可直接 Ctrl+V 粘贴到对话"
          );
        } else {
          onNotify(
            "success",
            "✓ 已跳转会话并复制带批注页面引用",
            "完整引用与截图路径已复制到剪贴板，可直接 Ctrl+V 粘贴发送"
          );
          closePageQuoteSketch();
        }
      } catch (err) {
        // Resilient fallback if backend hasn't reloaded yet: copy structured prompt + trigger openAction!
        const fallbackPrompt = buildClientFallbackPrompt(
          effectiveContext,
          effectiveIntentMode,
          instruction,
          annotationItems
        );
        await copyToClipboard(fallbackPrompt);

        if (targetAgent !== "copy_only") {
          try {
            if (
              targetAgent === "antigravity_new" ||
              targetAgent === "antigravity_session"
            ) {
              await atlasApi.openAction({
                target_kind: "antigravity_prompt",
                prompt: fallbackPrompt.slice(0, 1400),
              });
            } else if (
              (targetAgent === "codex_new" || targetAgent === "codex_session") &&
              effectiveContext.file_abs_path
            ) {
              await atlasApi.openAction({
                target_kind: "vscode",
                path: effectiveContext.file_abs_path,
              });
            }
          } catch {
            // Ignore secondary launch error
          }
        }

        onNotify(
          "info",
          "✓ 已复制当前页面引用到剪贴板",
          err instanceof Error
            ? `可直接 Ctrl+V 粘贴到 AI 对话（${err.message}）`
            : "可直接 Ctrl+V 粘贴到 AI 对话"
        );
        if (targetAgent !== "copy_only") {
          closePageQuoteSketch();
        }
      } finally {
        setBusyTarget(null);
      }
    },
    [
      busyTarget,
      theme,
      shapes,
      effectiveIntentMode,
      instruction,
      effectiveContext,
      onNotify,
    ]
  );

  // Canvas pointer handlers for drawing arrows, boxes, pen strokes, and placing text callouts
  const handleCanvasPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (passthrough || e.button !== 0) return;
    if ((e.target as HTMLElement | null)?.closest("[data-sketch-text-item='true']")) {
      return;
    }

    if (editingTextId) {
      setEditingTextId(null);
    }

    const x = e.clientX;
    const y = e.clientY;
    const id = `sk-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;

    if (tool === "text") {
      e.preventDefault();
      e.stopPropagation();
      const newText: SketchShape = {
        id,
        kind: "text",
        color,
        x,
        y,
        text: "",
      };
      setShapes((prev) => [...prev, newText]);
      setEditingTextId(id);
      return;
    }

    e.preventDefault();
    e.stopPropagation();
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Ignore InvalidStateError on cancelled/synthetic pointers
    }

    drawSessionRef.current = {
      id,
      kind: tool,
      startX: x,
      startY: y,
      points: [{ x, y }],
    };

    if (tool === "arrow") {
      setDraftShape({ id, kind: "arrow", color, x1: x, y1: y, x2: x, y2: y });
    } else if (tool === "box") {
      setDraftShape({ id, kind: "box", color, x1: x, y1: y, x2: x, y2: y });
    } else {
      setDraftShape({ id, kind: "pen", color, points: [{ x, y }] });
    }
  };

  const handleCanvasPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const sess = drawSessionRef.current;
    if (!sess) return;
    const x = e.clientX;
    const y = e.clientY;

    if (sess.kind === "arrow") {
      setDraftShape({
        id: sess.id,
        kind: "arrow",
        color,
        x1: sess.startX,
        y1: sess.startY,
        x2: x,
        y2: y,
      });
    } else if (sess.kind === "box") {
      setDraftShape({
        id: sess.id,
        kind: "box",
        color,
        x1: sess.startX,
        y1: sess.startY,
        x2: x,
        y2: y,
      });
    } else {
      const lastPt = sess.points[sess.points.length - 1];
      if (!lastPt || Math.hypot(x - lastPt.x, y - lastPt.y) >= 2.5) {
        sess.points.push({ x, y });
        setDraftShape({
          id: sess.id,
          kind: "pen",
          color,
          points: [...sess.points],
        });
      }
    }
  };

  const handleCanvasPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const sess = drawSessionRef.current;
    if (!sess) return;
    drawSessionRef.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore
    }

    const x = e.clientX;
    const y = e.clientY;
    const dist = Math.hypot(x - sess.startX, y - sess.startY);

    if (sess.kind === "arrow" && dist >= 8) {
      setShapes((prev) => [
        ...prev,
        {
          id: sess.id,
          kind: "arrow",
          color,
          x1: sess.startX,
          y1: sess.startY,
          x2: x,
          y2: y,
        },
      ]);
    } else if (sess.kind === "box" && dist >= 8) {
      setShapes((prev) => [
        ...prev,
        {
          id: sess.id,
          kind: "box",
          color,
          x1: sess.startX,
          y1: sess.startY,
          x2: x,
          y2: y,
        },
      ]);
    } else if (sess.kind === "pen" && sess.points.length >= 2) {
      setShapes((prev) => [
        ...prev,
        {
          id: sess.id,
          kind: "pen",
          color,
          points: [...sess.points],
        },
      ]);
    }

    setDraftShape(null);
  };

  // Placed text callout drag-to-reposition & dock drag handlers
  useEffect(() => {
    if (!snap.open) return;
    const onWinMove = (ev: PointerEvent) => {
      if (dockDragRef.current) {
        const d = dockDragRef.current;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const dockW = dockRef.current?.offsetWidth || 520;
        const dockH = dockRef.current?.offsetHeight || 180;
        const nx = Math.max(
          8,
          Math.min(vw - dockW - 8, d.origX + (ev.clientX - d.startClientX))
        );
        const ny = Math.max(
          8,
          Math.min(vh - dockH - 8, d.origY + (ev.clientY - d.startClientY))
        );
        setDockPos({ x: Math.round(nx), y: Math.round(ny) });
      }
      if (textDragRef.current) {
        const td = textDragRef.current;
        const dx = ev.clientX - td.startClientX;
        const dy = ev.clientY - td.startClientY;
        if (!td.moved && Math.hypot(dx, dy) >= 4) {
          td.moved = true;
        }
        if (td.moved) {
          const nx = Math.max(6, Math.min(window.innerWidth - 60, td.origX + dx));
          const ny = Math.max(6, Math.min(window.innerHeight - 36, td.origY + dy));
          setShapes((prev) =>
            prev.map((s) =>
              s.id === td.id && s.kind === "text"
                ? { ...s, x: Math.round(nx), y: Math.round(ny) }
                : s
            )
          );
        }
      }
    };
    const onWinUp = () => {
      if (textDragRef.current && !textDragRef.current.moved) {
        setEditingTextId(textDragRef.current.id);
      }
      textDragRef.current = null;
      dockDragRef.current = null;
    };
    window.addEventListener("pointermove", onWinMove);
    window.addEventListener("pointerup", onWinUp);
    return () => {
      window.removeEventListener("pointermove", onWinMove);
      window.removeEventListener("pointerup", onWinUp);
    };
  }, [snap.open]);

  if (!snap.open || typeof document === "undefined") return null;

  const isDark =
    theme === "dark" || document.documentElement.classList.contains("dark");
  const haloColor = isDark ? "rgba(2, 6, 23, 0.88)" : "rgba(255, 255, 255, 0.94)";
  const allRenderedShapes = draftShape ? [...shapes, draftShape] : shapes;
  const activeAnnotationCount = shapes.filter(
    (s) => s.kind !== "text" || s.text.trim().length > 0
  ).length;
  const activeModeSpec =
    INTENT_MODES.find((m) => m.id === intentMode) ?? INTENT_MODES[0];

  const contextSummaryChip = [
    effectiveContext.surface_label_zh,
    effectiveContext.project_name || effectiveContext.file_name || "",
    effectiveContext.page_no ? `第 ${effectiveContext.page_no} 页` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  return createPortal(
    <div
      ref={overlayRootRef}
      data-page-quote-sketch-overlay="true"
      data-quote-ignore-capture="true"
      className="fixed inset-0 z-[120] pointer-events-none select-none"
    >
      {/* Subtle Screen Frame Guide Border so user sees live Sketch & Quote Studio is active */}
      <div
        aria-hidden="true"
        className={`pointer-events-none fixed inset-0 border-[2px] transition-colors ${
          passthrough ? "border-sky-400/35 border-dashed" : "border-amber-400/60"
        }`}
      />

      {/* Full-Viewport Transparent Interactive Vector Drawing Surface */}
      <div
        onPointerDown={handleCanvasPointerDown}
        onPointerMove={handleCanvasPointerMove}
        onPointerUp={handleCanvasPointerUp}
        onPointerCancel={handleCanvasPointerUp}
        className={`fixed inset-0 ${
          passthrough
            ? "pointer-events-none"
            : tool === "text"
              ? "pointer-events-auto cursor-text"
              : "pointer-events-auto cursor-crosshair"
        }`}
      >
        <svg className="w-full h-full overflow-visible">
          {allRenderedShapes.map((s) => {
            if (s.kind === "arrow") {
              const len = Math.hypot(s.x2 - s.x1, s.y2 - s.y1);
              if (len < 3) return null;
              const angle = Math.atan2(s.y2 - s.y1, s.x2 - s.x1);
              const headLen = Math.min(18, Math.max(11, len * 0.24));
              const endX = s.x2 - headLen * 0.55 * Math.cos(angle);
              const endY = s.y2 - headLen * 0.55 * Math.sin(angle);
              const pts = computeArrowHeadPoints(s.x1, s.y1, s.x2, s.y2, headLen);
              return (
                <g key={s.id}>
                  <line
                    x1={s.x1}
                    y1={s.y1}
                    x2={endX}
                    y2={endY}
                    stroke={haloColor}
                    strokeWidth="6"
                    strokeLinecap="round"
                  />
                  <line
                    x1={s.x1}
                    y1={s.y1}
                    x2={endX}
                    y2={endY}
                    stroke={s.color}
                    strokeWidth="3.2"
                    strokeLinecap="round"
                  />
                  <polygon
                    points={pts}
                    fill={s.color}
                    stroke={haloColor}
                    strokeWidth="1.5"
                    strokeLinejoin="round"
                  />
                </g>
              );
            }

            if (s.kind === "box") {
              const x = Math.min(s.x1, s.x2);
              const y = Math.min(s.y1, s.y2);
              const w = Math.abs(s.x2 - s.x1);
              const h = Math.abs(s.y2 - s.y1);
              if (w < 3 || h < 3) return null;
              return (
                <g key={s.id}>
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    rx="8"
                    fill={s.color}
                    fillOpacity="0.09"
                    stroke={haloColor}
                    strokeWidth="5"
                  />
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    rx="8"
                    fill="none"
                    stroke={s.color}
                    strokeWidth="2.6"
                  />
                </g>
              );
            }

            if (s.kind === "pen" && s.points.length >= 2) {
              const ptsStr = s.points
                .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
                .join(" ");
              return (
                <g key={s.id}>
                  <polyline
                    points={ptsStr}
                    fill="none"
                    stroke={haloColor}
                    strokeWidth="5.4"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                  <polyline
                    points={ptsStr}
                    fill="none"
                    stroke={s.color}
                    strokeWidth="2.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </g>
              );
            }

            return null;
          })}
        </svg>

        {/* Placed Draggable & Inline-Editable Text Callouts */}
        {shapes.map((s) => {
          if (s.kind !== "text") return null;
          const isEditing = editingTextId === s.id;
          return (
            <div
              key={s.id}
              data-sketch-text-item="true"
              style={{
                left: `${s.x}px`,
                top: `${s.y}px`,
                borderColor: s.color,
              }}
              onPointerDown={(e) => {
                if (isEditing) return;
                e.stopPropagation();
                textDragRef.current = {
                  id: s.id,
                  startClientX: e.clientX,
                  startClientY: e.clientY,
                  origX: s.x,
                  origY: s.y,
                  moved: false,
                };
              }}
              className={`pointer-events-auto fixed rounded-[7px] border-2 px-2 py-1 shadow-lg ${
                isDark
                  ? "bg-slate-900/95 text-slate-50"
                  : "bg-white/96 text-slate-900"
              } ${isEditing ? "cursor-text" : "cursor-move"}`}
            >
              {isEditing ? (
                <input
                  type="text"
                  autoFocus
                  value={s.text}
                  placeholder="输入文字批注，回车完成…"
                  onChange={(e) => {
                    const val = e.target.value;
                    setShapes((prev) =>
                      prev.map((item) =>
                        item.id === s.id && item.kind === "text"
                          ? { ...item, text: val }
                          : item
                      )
                    );
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      setEditingTextId(null);
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      e.stopPropagation();
                      setEditingTextId(null);
                    }
                  }}
                  onBlur={() => {
                    setEditingTextId((cur) => (cur === s.id ? null : cur));
                    setShapes((prev) =>
                      prev.filter(
                        (item) =>
                          item.id !== s.id ||
                          item.kind !== "text" ||
                          item.text.trim().length > 0
                      )
                    );
                  }}
                  className="bg-transparent outline-none text-[13px] font-semibold min-w-[140px]"
                />
              ) : (
                <div className="text-[13px] font-semibold whitespace-pre-wrap leading-snug">
                  {s.text || "点击编辑"}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Draggable Floating Sketch & 1-Click Agent Quote Dock */}
      <div
        ref={dockRef}
        style={{
          left: `${dockPos?.x ?? 24}px`,
          top: `${dockPos?.y ?? 24}px`,
          width: "min(548px, calc(100vw - 24px))",
          boxShadow: isDark
            ? "0 26px 64px -14px rgba(2, 6, 23, 0.92), 0 0 0 1px rgba(251, 191, 36, 0.35)"
            : "0 24px 58px -14px rgba(15, 23, 42, 0.30), 0 0 0 1px rgba(245, 158, 11, 0.38)",
        }}
        className={`pointer-events-auto fixed rounded-[14px] p-3 space-y-2.5 backdrop-blur-xl ${
          isDark ? "bg-slate-950/94 text-slate-100" : "bg-white/96 text-slate-900"
        }`}
      >
        {/* Row 1: Drag Handle + Context Pill + Sketch Tools + Colors + Close */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div
            onPointerDown={(e) => {
              if ((e.target as HTMLElement | null)?.closest("button")) return;
              e.preventDefault();
              dockDragRef.current = {
                startClientX: e.clientX,
                startClientY: e.clientY,
                origX: dockPos?.x ?? 24,
                origY: dockPos?.y ?? 24,
              };
            }}
            title="按住拖动工具面板位置"
            className="flex items-center gap-1.5 min-w-0 flex-1 cursor-grab active:cursor-grabbing"
          >
            <GripHorizontal className="w-3.5 h-3.5 text-[var(--atlas-ink-muted)] shrink-0" />
            <MapPin className="w-3.5 h-3.5 text-amber-500 shrink-0" />
            <span className="text-[11.5px] font-semibold truncate">
              引用：{contextSummaryChip}
            </span>
            {activeAnnotationCount > 0 && (
              <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono font-semibold bg-amber-500/18 text-amber-600 dark:text-amber-300 border border-amber-500/35 shrink-0 tabular-nums">
                {activeAnnotationCount} 处批注
              </span>
            )}
          </div>

          <button
            type="button"
            onClick={() => closePageQuoteSketch()}
            title="退出批注与引用 (Esc)"
            className="p-1 rounded-md text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)] hover:bg-[var(--atlas-surface-subtle)]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Row 2: Sketch Drawing Tools + Color Dots + Undo/Clear/Passthrough */}
        <div className="flex flex-wrap items-center justify-between gap-1.5 pt-0.5">
          <div className="inline-flex items-center gap-1 rounded-lg p-0.5 bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
            {(
              [
                { id: "arrow" as const, label: "箭头", icon: MoveUpRight },
                { id: "text" as const, label: "文字", icon: Type },
                { id: "pen" as const, label: "画笔", icon: Pencil },
                { id: "box" as const, label: "框选", icon: Square },
              ] as const
            ).map((t) => {
              const Icon = t.icon;
              const active = !passthrough && tool === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => {
                    setPassthrough(false);
                    setTool(t.id);
                  }}
                  className={`inline-flex items-center gap-1 px-2 py-1 rounded-[6px] text-[11px] font-medium transition-colors ${
                    active
                      ? "bg-[var(--atlas-surface)] text-[var(--atlas-ink)] shadow-2xs border border-[var(--atlas-border-strong)]"
                      : "text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
                  }`}
                >
                  <Icon className="w-3 h-3" />
                  <span>{t.label}</span>
                </button>
              );
            })}
          </div>

          <div className="flex items-center gap-1.5">
            {/* 3 High-Contrast Color Dots */}
            <div className="inline-flex items-center gap-1 px-1.5 py-1 rounded-lg bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border)]">
              {SKETCH_COLORS.map((c) => (
                <button
                  key={c.hex}
                  type="button"
                  title={c.label}
                  aria-label={c.label}
                  onClick={() => setColor(c.hex)}
                  style={{ backgroundColor: c.hex }}
                  className={`w-3.5 h-3.5 rounded-full transition-transform ${
                    color === c.hex
                      ? "scale-125 ring-2 ring-offset-1 ring-[var(--atlas-ink)]"
                      : "opacity-75 hover:opacity-100"
                  }`}
                />
              ))}
            </div>

            <button
              type="button"
              disabled={shapes.length === 0}
              onClick={() => setShapes((prev) => prev.slice(0, -1))}
              title="撤销上一笔 (Ctrl+Z)"
              className="p-1.5 rounded-lg border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)] disabled:opacity-35"
            >
              <Undo2 className="w-3.5 h-3.5" />
            </button>

            <button
              type="button"
              disabled={shapes.length === 0}
              onClick={() => setShapes([])}
              title="清空全部手绘批注"
              className="p-1.5 rounded-lg border border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-danger)] disabled:opacity-35"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>

            <button
              type="button"
              onClick={() => setPassthrough((v) => !v)}
              title={
                passthrough
                  ? "当前可操作原页面 · 点击恢复画面批注"
                  : "临时穿透以滚动或操作底层页面"
              }
              className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] transition-colors ${
                passthrough
                  ? "border-sky-500 bg-sky-500/15 text-sky-600 dark:text-sky-300 font-semibold"
                  : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:text-[var(--atlas-ink)]"
              }`}
            >
              <Eye className="w-3 h-3" />
              <span>操作原页</span>
            </button>
          </div>
        </div>

        {/* Row 3: Quick Intent Mode Chips */}
        <div className="flex flex-wrap items-center gap-1">
          {INTENT_MODES.map((m) => {
            const active = intentMode === m.id;
            return (
              <button
                key={m.id}
                type="button"
                onClick={() => {
                  setIntentMode(m.id);
                  inputRef.current?.focus();
                }}
                className={`px-2.5 py-0.5 rounded-full text-[11px] border transition-colors ${
                  active
                    ? "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] font-semibold"
                    : "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)]/60 text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)]/60"
                }`}
              >
                {m.label}
              </button>
            );
          })}
        </div>

        {/* Row 4: Question / Modification Instruction Input */}
        <div>
          <input
            ref={inputRef}
            type="text"
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleDispatch(
                  effectiveContext.project_id
                    ? "antigravity_session"
                    : "antigravity_new"
                );
              }
            }}
            placeholder={activeModeSpec.placeholder}
            className="w-full px-3 py-1.5 rounded-[8px] border border-[var(--atlas-border-strong)] bg-[var(--atlas-surface)] text-xs text-[var(--atlas-ink)] placeholder:text-[var(--atlas-ink-muted)] focus:outline-none focus:border-[var(--atlas-accent)] select-text"
          />
        </div>

        {/* Row 5: 1-Click Agent Session Jump & Copy Quote Dispatch Bar */}
        <div className="flex flex-wrap items-center justify-between gap-1.5 pt-0.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {/* Split Antigravity Button: Project Session Jump + New Session */}
            <div className="inline-flex items-center rounded-[8px] overflow-hidden border border-[var(--atlas-accent)]/60 shadow-2xs">
              <button
                type="button"
                disabled={busyTarget !== null}
                onClick={() =>
                  void handleDispatch(
                    effectiveContext.project_id
                      ? "antigravity_session"
                      : "antigravity_new"
                  )
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-semibold bg-[var(--atlas-accent)] text-white hover:opacity-95 disabled:opacity-50 transition-opacity"
                title="保存带批注截图、复制引用包并跳转到关联 Antigravity 会话"
              >
                {busyTarget === "antigravity_session" ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Bot className="w-3.5 h-3.5" />
                )}
                <span>跳转 Antigravity</span>
              </button>
              <button
                type="button"
                disabled={busyTarget !== null}
                onClick={() => void handleDispatch("antigravity_new")}
                title="新建 Antigravity 会话并带入本页引用与批注图"
                className="inline-flex items-center gap-0.5 px-2 py-1.5 text-[11px] font-medium bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent)] hover:text-white border-l border-[var(--atlas-accent)]/35 disabled:opacity-50 transition-colors"
              >
                {busyTarget === "antigravity_new" ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <Plus className="w-3 h-3" />
                )}
                <span>新会话</span>
              </button>
            </div>

            {/* Codex Session Jump */}
            <button
              type="button"
              disabled={busyTarget !== null}
              onClick={() =>
                void handleDispatch(
                  effectiveContext.project_id ? "codex_session" : "codex_new"
                )
              }
              title="保存带批注截图、复制引用包并跳转到 Codex 会话"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-[8px] border border-emerald-500/45 bg-emerald-500/12 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500 hover:text-white text-xs font-semibold disabled:opacity-50 transition-colors"
            >
              {busyTarget === "codex_session" || busyTarget === "codex_new" ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Zap className="w-3.5 h-3.5" />
              )}
              <span>跳转 Codex</span>
            </button>
          </div>

          {/* Copy Annotated Screenshot + Structured Quote Only (for immediate Ctrl+V in current chat!) */}
          <button
            type="button"
            disabled={busyTarget !== null}
            onClick={() => void handleDispatch("copy_only")}
            title="保存合成批注截图并复制完整页面引用（可直接 Ctrl+V 粘贴到当前打开的 AI 对话）"
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-[8px] border text-xs font-medium transition-colors disabled:opacity-50 ${
              copiedFlash
                ? "border-emerald-500 bg-emerald-500/18 text-emerald-700 dark:text-emerald-300"
                : "border-[var(--atlas-border-strong)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)]"
            }`}
          >
            {busyTarget === "copy_only" ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : copiedFlash ? (
              <Check className="w-3.5 h-3.5 text-emerald-500" />
            ) : (
              <Copy className="w-3.5 h-3.5" />
            )}
            <span>{copiedFlash ? "已复制引用" : "复制引用与截图"}</span>
          </button>
        </div>
      </div>
    </div>,
    document.body
  );
});
