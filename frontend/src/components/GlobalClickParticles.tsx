import { useEffect, useRef } from "react";
import type { ThemeMode } from "../types/ui";

interface ClickParticle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  age: number;
  life: number;
  size: number;
  shape: "diamond" | "star" | "dot";
  color: string;
  rot: number;
  vRot: number;
}

interface ClickRipple {
  x: number;
  y: number;
  age: number;
  life: number;
  rStart: number;
  rEnd: number;
  shape: "diamond" | "circle";
  color: string;
  lineWidth: number;
  dashed: boolean;
}

const THIN_SCROLLBAR_STYLE_ID = "atlas-thin-scrollbar-style";
const THIN_SCROLLBAR_CSS = `
.atlas-thin-scroll {
  scrollbar-width: thin;
  scrollbar-color: rgba(148, 163, 184, 0.34) transparent;
}
.atlas-thin-scroll::-webkit-scrollbar {
  width: 5px;
  height: 5px;
}
.atlas-thin-scroll::-webkit-scrollbar-track {
  background: transparent;
}
.atlas-thin-scroll::-webkit-scrollbar-thumb {
  background: rgba(148, 163, 184, 0.32);
  border-radius: 999px;
}
.atlas-thin-scroll::-webkit-scrollbar-thumb:hover {
  background: rgba(14, 165, 164, 0.58);
}
[data-theme="dark"] .atlas-thin-scroll {
  scrollbar-color: rgba(148, 163, 184, 0.28) transparent;
}
[data-theme="dark"] .atlas-thin-scroll::-webkit-scrollbar-thumb {
  background: rgba(148, 163, 184, 0.26);
}
[data-theme="dark"] .atlas-thin-scroll::-webkit-scrollbar-thumb:hover {
  background: rgba(56, 189, 248, 0.56);
}

/* Borderless Luminance + Layered Ambient Elevation Surfaces (Eliminates Nested Box Borders!) */
.atlas-elevated-panel {
  border: 0;
  background-color: #ffffff;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 8px 24px -6px rgba(15, 23, 42, 0.07);
}
[data-theme="dark"] .atlas-elevated-panel {
  background-color: #111824;
  box-shadow: 0 4px 22px -4px rgba(0, 0, 0, 0.52), inset 0 1px 0 rgba(255, 255, 255, 0.055);
}

.atlas-tilt-card {
  position: relative;
  border: 0;
  background: #ffffff;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 8px 24px -6px rgba(15, 23, 42, 0.07);
  transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1), opacity 200ms ease;
}
.atlas-tilt-card:hover {
  box-shadow: 0 2px 5px rgba(15, 23, 42, 0.05), 0 14px 32px -8px rgba(15, 23, 42, 0.12);
}
.atlas-tilt-card[data-tone="amber"] {
  background: linear-gradient(158deg, #fffdf7 0%, #fff7e8 100%);
  box-shadow: 0 1px 2px rgba(180, 83, 9, 0.05), 0 10px 26px -8px rgba(217, 119, 6, 0.14);
}
.atlas-tilt-card[data-tone="amber"]:hover {
  box-shadow: 0 2px 6px rgba(180, 83, 9, 0.07), 0 16px 34px -8px rgba(217, 119, 6, 0.2);
}
.atlas-tilt-card[data-tone="teal"] {
  background: linear-gradient(158deg, #ffffff 0%, #f1fbfb 100%);
}
.atlas-tilt-card[data-tone="emerald"] {
  background: linear-gradient(158deg, #ffffff 0%, #f1fbf6 100%);
}
.atlas-tilt-card[data-tone="rose"] {
  background: linear-gradient(158deg, #ffffff 0%, #fff5f6 100%);
  box-shadow: 0 1px 2px rgba(220, 38, 38, 0.05), 0 8px 24px -6px rgba(220, 38, 38, 0.1);
}
.atlas-tilt-card[data-selected="true"] {
  box-shadow: 0 0 0 1.5px var(--atlas-accent), 0 14px 32px -8px rgba(14, 165, 164, 0.22);
}

[data-theme="dark"] .atlas-tilt-card {
  background: #111824;
  box-shadow: 0 4px 22px -4px rgba(0, 0, 0, 0.52), inset 0 1px 0 rgba(255, 255, 255, 0.055);
}
[data-theme="dark"] .atlas-tilt-card:hover {
  background: #131c2a;
  box-shadow: 0 12px 32px -6px rgba(0, 0, 0, 0.68), inset 0 1px 0 rgba(255, 255, 255, 0.1);
}
[data-theme="dark"] .atlas-tilt-card[data-tone="amber"] {
  background: linear-gradient(158deg, rgba(251, 191, 36, 0.085) 0%, #141923 100%);
  box-shadow: 0 6px 24px -6px rgba(0, 0, 0, 0.56), inset 0 1px 0 rgba(251, 191, 36, 0.16);
}
[data-theme="dark"] .atlas-tilt-card[data-tone="teal"] {
  background: linear-gradient(158deg, rgba(56, 189, 248, 0.08) 0%, #111824 100%);
}
[data-theme="dark"] .atlas-tilt-card[data-tone="emerald"] {
  background: linear-gradient(158deg, rgba(52, 211, 153, 0.08) 0%, #111824 100%);
}
[data-theme="dark"] .atlas-tilt-card[data-tone="rose"] {
  background: linear-gradient(158deg, rgba(248, 113, 113, 0.09) 0%, #161722 100%);
  box-shadow: 0 6px 24px -6px rgba(0, 0, 0, 0.58), inset 0 1px 0 rgba(248, 113, 113, 0.16);
}
[data-theme="dark"] .atlas-tilt-card[data-selected="true"] {
  box-shadow: 0 0 0 1.5px var(--atlas-accent), 0 14px 34px -8px rgba(56, 189, 248, 0.28);
}

.atlas-tilt-glint {
  pointer-events: none;
  position: absolute;
  inset: 0;
  border-radius: inherit;
  opacity: 0;
  transition: opacity 260ms ease;
  background: radial-gradient(
    260px circle at var(--tilt-mx, 50%) var(--tilt-my, 50%),
    rgba(255, 255, 255, 0.5),
    transparent 68%
  );
  z-index: 2;
}
[data-theme="dark"] .atlas-tilt-glint {
  background: radial-gradient(
    260px circle at var(--tilt-mx, 50%) var(--tilt-my, 50%),
    rgba(56, 189, 248, 0.11),
    transparent 68%
  );
}

/* Soft Borderless Inner Chips & Rows (Replaces Box-in-Box Border Fatigue) */
.atlas-soft-chip {
  border: 0;
  background-color: rgba(15, 23, 42, 0.045);
}
.atlas-soft-chip:hover {
  background-color: rgba(14, 165, 164, 0.11);
}
[data-theme="dark"] .atlas-soft-chip {
  background-color: rgba(255, 255, 255, 0.065);
}
[data-theme="dark"] .atlas-soft-chip:hover {
  background-color: rgba(56, 189, 248, 0.14);
}

.atlas-soft-row {
  border: 0;
  background-color: rgba(15, 23, 42, 0.032);
}
.atlas-soft-row:hover {
  background-color: rgba(14, 165, 164, 0.08);
}
[data-theme="dark"] .atlas-soft-row {
  background-color: rgba(255, 255, 255, 0.042);
}
[data-theme="dark"] .atlas-soft-row:hover {
  background-color: rgba(56, 189, 248, 0.1);
}
`;

function easeOutCubic(t: number): number {
  const u = 1 - Math.max(0, Math.min(1, t));
  return 1 - u * u * u;
}

function easeOutP5(t: number): number {
  const u = 1 - Math.max(0, Math.min(1, t));
  return 1 - u * u * u * u;
}

function isDestructiveOrAsyncControl(el: HTMLElement): boolean {
  const txt = `${el.textContent || ""} ${el.getAttribute("aria-label") || ""} ${el.getAttribute("title") || ""}`.toLowerCase();
  if (el.getAttribute("data-async") === "true") return true;
  return /归档|延后|驳回|删除|清空|撤销|同步|核定|测试连接|archive|snooze|reject|delete|reset|sync|resume/.test(
    txt
  );
}

function resolveInteractiveAccent(el: HTMLElement, isDark: boolean): string {
  // Never fire premature success-colored particles on unconfirmed pointerdown for destructive/async actions!
  if (isDestructiveOrAsyncControl(el)) {
    return isDark ? "#94a3b8" : "#64748b";
  }
  const cls = typeof el.className === "string" ? el.className : "";
  const txt = `${cls} ${el.getAttribute("data-tone") || ""}`.toLowerCase();
  if (
    txt.includes("orbit") ||
    txt.includes("amber") ||
    txt.includes("#f59e0b") ||
    txt.includes("#b45309")
  ) {
    return isDark ? "#fbbf24" : "#d97706";
  }
  if (
    txt.includes("verified") ||
    txt.includes("emerald") ||
    txt.includes("#10b981") ||
    txt.includes("#059669")
  ) {
    return isDark ? "#34d399" : "#059669";
  }
  if (
    txt.includes("danger") ||
    txt.includes("rose") ||
    txt.includes("#ef4444") ||
    txt.includes("#dc2626")
  ) {
    return isDark ? "#f87171" : "#dc2626";
  }
  return isDark ? "#38bdf8" : "#0ea5a4";
}

/**
 * GlobalClickParticles — Unified museum-grade Voyager click micro-particles across the entire app:
 * - Interactive button/tab/link clicks: crisp 7-particle directional geometric spark burst + tight 16px lock-ring (280ms).
 * - Blank-space / grid clicks: serene concentric diamond + circle ripple (4->28px, 360ms) + 6 soft floating sparks.
 * - Zero idle CPU: RAF loop runs ONLY while active particles/ripples exist, then stops completely.
 * - Respects prefers-reduced-motion: reduce strictly.
 * - Skips ConstellationGraph's own <canvas> so planet clicks never double-burst.
 */
export function GlobalClickParticles({ theme }: { theme: ThemeMode }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const themeRef = useRef(theme);
  themeRef.current = theme;

  // Inject sleek 5px custom scrollbar style once for frameless overlays & drawers
  useEffect(() => {
    if (document.getElementById(THIN_SCROLLBAR_STYLE_ID)) return;
    const styleEl = document.createElement("style");
    styleEl.id = THIN_SCROLLBAR_STYLE_ID;
    styleEl.textContent = THIN_SCROLLBAR_CSS;
    document.head.appendChild(styleEl);
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const particles: ClickParticle[] = [];
    const ripples: ClickRipple[] = [];
    let rafId = 0;
    let lastTs = 0;
    let viewW = window.innerWidth;
    let viewH = window.innerHeight;

    const syncCanvasSize = () => {
      viewW = window.innerWidth;
      viewH = window.innerHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(viewW * dpr));
      canvas.height = Math.max(1, Math.floor(viewH * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    syncCanvasSize();
    window.addEventListener("resize", syncCanvasSize);

    const tick = (now: number) => {
      if (particles.length === 0 && ripples.length === 0) {
        ctx.clearRect(0, 0, viewW, viewH);
        rafId = 0;
        return;
      }

      const dt = Math.min(0.045, Math.max(0.001, (now - lastTs) / 1000));
      lastTs = now;
      ctx.clearRect(0, 0, viewW, viewH);

      // 1. Render & advance geometric ripples
      for (let i = ripples.length - 1; i >= 0; i -= 1) {
        const rp = ripples[i];
        rp.age += dt;
        if (rp.age >= rp.life) {
          ripples.splice(i, 1);
          continue;
        }
        const t = rp.age / rp.life;
        const ease = rp.dashed ? easeOutCubic(t) : easeOutP5(t);
        const r = rp.rStart + (rp.rEnd - rp.rStart) * ease;
        const alpha = (1 - t) * (1 - t) * 0.72;

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = rp.color;
        ctx.lineWidth = rp.lineWidth;
        if (rp.dashed) ctx.setLineDash([2.5, 3]);
        ctx.beginPath();
        if (rp.shape === "diamond") {
          ctx.moveTo(rp.x, rp.y - r);
          ctx.lineTo(rp.x + r, rp.y);
          ctx.lineTo(rp.x, rp.y + r);
          ctx.lineTo(rp.x - r, rp.y);
          ctx.closePath();
        } else {
          ctx.arc(rp.x, rp.y, r, 0, Math.PI * 2);
        }
        ctx.stroke();
        ctx.restore();
      }

      // 2. Render & advance micro-particles
      const damp = Math.exp(-dt * 5.8);
      for (let i = particles.length - 1; i >= 0; i -= 1) {
        const p = particles[i];
        p.age += dt;
        if (p.age >= p.life) {
          particles.splice(i, 1);
          continue;
        }
        p.vx *= damp;
        p.vy *= damp;
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.rot += p.vRot * dt;

        const t = p.age / p.life;
        const fade = (1 - t) * (1 - t) * (1 - t);
        const sz = p.size * (0.35 + 0.65 * (1 - t));

        ctx.save();
        ctx.globalAlpha = fade * 0.92;
        ctx.fillStyle = p.color;
        ctx.translate(p.x, p.y);
        if (p.shape === "diamond") {
          ctx.rotate(p.rot);
          ctx.beginPath();
          ctx.moveTo(0, -sz);
          ctx.lineTo(sz * 0.72, 0);
          ctx.lineTo(0, sz);
          ctx.lineTo(-sz * 0.72, 0);
          ctx.closePath();
          ctx.fill();
        } else if (p.shape === "star") {
          ctx.rotate(p.rot);
          ctx.beginPath();
          ctx.moveTo(0, -sz * 1.15);
          ctx.lineTo(sz * 0.34, -sz * 0.34);
          ctx.lineTo(sz * 1.15, 0);
          ctx.lineTo(sz * 0.34, sz * 0.34);
          ctx.lineTo(0, sz * 1.15);
          ctx.lineTo(-sz * 0.34, sz * 0.34);
          ctx.lineTo(-sz * 1.15, 0);
          ctx.lineTo(-sz * 0.34, -sz * 0.34);
          ctx.closePath();
          ctx.fill();
        } else {
          ctx.beginPath();
          ctx.arc(0, 0, sz * 0.62, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      if (particles.length > 0 || ripples.length > 0) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        ctx.clearRect(0, 0, viewW, viewH);
        rafId = 0;
      }
    };

    const ensureLoop = () => {
      if (!rafId) {
        lastTs = performance.now();
        rafId = window.requestAnimationFrame(tick);
      }
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

      const target = e.target as HTMLElement | null;
      // Do not double-emit inside ConstellationGraph's interactive canvas (it renders its own planet-color bursts!)
      if (
        target instanceof HTMLCanvasElement &&
        target.closest("[data-atlas-constellation='true']")
      ) {
        return;
      }
      // Avoid distracting bursts inside text inputs / scrollbars
      if (
        target instanceof HTMLInputElement &&
        target.type !== "checkbox" &&
        target.type !== "radio"
      ) {
        return;
      }
      if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) {
        return;
      }

      const isDark = themeRef.current === "dark";
      const x = e.clientX;
      const y = e.clientY;
      const interactive = target?.closest(
        'button, [role="tab"], [role="button"], a, summary, input[type="checkbox"]'
      ) as HTMLElement | null;

      // Calm Precision Zones (Microscopy Lightbox, Session Transcript, Drawer full-text preview):
      // suppress blank-space ripples & decorative clutter completely so reading & image comparison stay rock-steady!
      const inCalmZone = Boolean(target?.closest("[data-calm-zone='true']"));
      if (inCalmZone && !interactive) {
        return;
      }

      // Cap total particles tightly so rapid clicks never slow down even on low-end GPUs
      if (particles.length > 84) particles.splice(0, particles.length - 84);
      if (ripples.length > 16) ripples.splice(0, ripples.length - 16);

      if (interactive) {
        // Inside calm zones, keep even interactive clicks whisper-subtle (no burst over micrographs/transcripts)
        if (inCalmZone) {
          return;
        }
        const accent = resolveInteractiveAccent(interactive, isDark);
        // Tight 16px geometric lock-ring
        ripples.push({
          x,
          y,
          age: 0,
          life: 0.25,
          rStart: 3.5,
          rEnd: 17,
          shape: "circle",
          color: accent,
          lineWidth: 1.35,
          dashed: false,
        });
        // Crisp 7-particle directional geometric micro-spark burst (280ms)
        const baseAngle = Math.random() * Math.PI * 2;
        const shapes: ClickParticle["shape"][] = [
          "diamond",
          "star",
          "dot",
          "diamond",
          "dot",
          "star",
          "diamond",
        ];
        for (let i = 0; i < 7; i += 1) {
          const ang = baseAngle + (i / 7) * Math.PI * 2 + (Math.random() - 0.5) * 0.28;
          const spd = 68 + Math.random() * 68;
          particles.push({
            x,
            y,
            vx: Math.cos(ang) * spd,
            vy: Math.sin(ang) * spd,
            age: 0,
            life: 0.26 + Math.random() * 0.05,
            size: i % 2 === 0 ? 2.6 + Math.random() * 0.7 : 1.7 + Math.random() * 0.6,
            shape: shapes[i],
            color: accent,
            rot: Math.random() * Math.PI,
            vRot: (Math.random() - 0.5) * 9,
          });
        }
      } else {
        // Blank-space click: serene Voyager concentric geometric diamond + circle ripple (4 -> 28px, 360ms) + 6 soft sparks
        const mainColor = isDark ? "#38bdf8" : "#0ea5a4";
        const secondaryColor = isDark ? "#94a3b8" : "#64748b";
        ripples.push({
          x,
          y,
          age: 0,
          life: 0.36,
          rStart: 4,
          rEnd: 28,
          shape: "diamond",
          color: mainColor,
          lineWidth: 1.15,
          dashed: false,
        });
        ripples.push({
          x,
          y,
          age: 0,
          life: 0.34,
          rStart: 3,
          rEnd: 21,
          shape: "circle",
          color: secondaryColor,
          lineWidth: 0.9,
          dashed: true,
        });
        const baseAngle = Math.random() * Math.PI * 2;
        for (let i = 0; i < 6; i += 1) {
          const ang = baseAngle + (i / 6) * Math.PI * 2 + (Math.random() - 0.5) * 0.35;
          const spd = 34 + Math.random() * 44;
          particles.push({
            x,
            y,
            vx: Math.cos(ang) * spd,
            vy: Math.sin(ang) * spd,
            age: 0,
            life: 0.34 + Math.random() * 0.08,
            size: 1.6 + Math.random() * 0.95,
            shape: i % 2 === 0 ? "diamond" : "dot",
            color: i % 3 === 0 ? mainColor : secondaryColor,
            rot: Math.random() * Math.PI,
            vRot: (Math.random() - 0.5) * 5.5,
          });
        }
      }

      ensureLoop();
    };

    window.addEventListener("pointerdown", onPointerDown, { passive: true });
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("resize", syncCanvasSize);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="fixed inset-0 w-full h-full pointer-events-none z-[95]"
    />
  );
}
