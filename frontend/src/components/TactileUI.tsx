import { memo, useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "motion/react";
import type { ThemeMode } from "../types/ui";

/* ---------------------------------------------------------------------------
 * 0. Zero-Rerender Borderless Luminance + Subtle Cursor-Tracked 3D TiltCard
 *    Separates cards via soft ambient elevation & surface luminance rather than
 *    heavy nested borders; mutates DOM transform/glint refs directly (0 re-renders!).
 * --------------------------------------------------------------------------- */
export type TiltCardTone = "neutral" | "amber" | "teal" | "emerald" | "rose";

export interface TiltCardProps extends React.HTMLAttributes<HTMLDivElement> {
  tone?: TiltCardTone;
  maxTilt?: number;
  selected?: boolean;
  glint?: boolean;
  overflow?: "hidden" | "visible";
}

export function TiltCard({
  tone = "neutral",
  maxTilt = 3.6,
  selected = false,
  glint = true,
  overflow = "hidden",
  className = "",
  onPointerMove,
  onPointerLeave,
  children,
  ...rest
}: TiltCardProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  const glintRef = useRef<HTMLDivElement>(null);

  const handleMove = (e: React.PointerEvent<HTMLDivElement>) => {
    onPointerMove?.(e);
    if (e.pointerType === "touch") return;
    const el = cardRef.current;
    if (!el) return;
    // Calm Precision Zones: suppress 3D tilt inside dense scientific reading & comparison panes
    if (el.closest("[data-calm-zone='true']")) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const px = ((e.clientX - rect.left) / rect.width) * 100;
    const py = ((e.clientY - rect.top) / rect.height) * 100;
    const nx = (px / 50) - 1; // -1..1
    const ny = (py / 50) - 1; // -1..1
    const rx = -ny * maxTilt;
    const ry = nx * maxTilt;

    el.style.willChange = "transform";
    el.style.transition = "transform 110ms ease-out";
    el.style.transform = `perspective(950px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) translate3d(0, -1.5px, 0)`;

    if (glintRef.current) {
      glintRef.current.style.setProperty("--tilt-mx", `${px.toFixed(1)}%`);
      glintRef.current.style.setProperty("--tilt-my", `${py.toFixed(1)}%`);
      glintRef.current.style.opacity = "1";
    }
  };

  const handleLeave = (e: React.PointerEvent<HTMLDivElement>) => {
    onPointerLeave?.(e);
    const el = cardRef.current;
    if (el) {
      el.style.transition = "transform 320ms cubic-bezier(0.22, 1, 0.36, 1)";
      el.style.transform = "";
      el.style.willChange = "auto";
    }
    if (glintRef.current) {
      glintRef.current.style.opacity = "0";
    }
  };

  return (
    <div
      ref={cardRef}
      data-tone={tone}
      data-selected={selected ? "true" : undefined}
      onPointerMove={handleMove}
      onPointerLeave={handleLeave}
      className={`atlas-tilt-card rounded-[var(--atlas-radius-md)] ${
        overflow === "visible" ? "overflow-visible" : "overflow-hidden"
      } ${className}`}
      {...rest}
    >
      {glint && <div ref={glintRef} aria-hidden="true" className="atlas-tilt-glint" />}
      {children}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * 1. Citizen Sleeper / Outer Wilds Subtle Corner Registration Ticks
 * --------------------------------------------------------------------------- */
export function CornerTicks({
  tone = "accent",
}: {
  tone?: "accent" | "orbit" | "verified" | "muted";
}) {
  const color =
    tone === "orbit"
      ? "var(--atlas-orbit)"
      : tone === "verified"
        ? "var(--atlas-verified)"
        : tone === "muted"
          ? "var(--atlas-border-strong)"
          : "var(--atlas-accent)";

  const baseCls =
    "pointer-events-none absolute w-2 h-2 opacity-30 group-hover:opacity-95 transition-opacity duration-200";

  return (
    <>
      <span
        aria-hidden="true"
        className={`${baseCls} top-1.5 left-1.5 border-t-[1.5px] border-l-[1.5px] rounded-tl-[2px]`}
        style={{ borderColor: color }}
      />
      <span
        aria-hidden="true"
        className={`${baseCls} top-1.5 right-1.5 border-t-[1.5px] border-r-[1.5px] rounded-tr-[2px]`}
        style={{ borderColor: color }}
      />
      <span
        aria-hidden="true"
        className={`${baseCls} bottom-1.5 left-1.5 border-b-[1.5px] border-l-[1.5px] rounded-bl-[2px]`}
        style={{ borderColor: color }}
      />
      <span
        aria-hidden="true"
        className={`${baseCls} bottom-1.5 right-1.5 border-b-[1.5px] border-r-[1.5px] rounded-br-[2px]`}
        style={{ borderColor: color }}
      />
    </>
  );
}

/* ---------------------------------------------------------------------------
 * 2. Indie-Game Geometric Micro-Sparks Overlay (340ms, Zero Audio, Reduced-Motion Safe)
 *    Launches 7–8 crisp radial SVG diamonds, 4-point star flecks & orbital dots!
 * --------------------------------------------------------------------------- */
const BURST_PARTICLES: Array<{
  angleDeg: number;
  dist: number;
  size: number;
  shape: "diamond" | "star" | "dot";
  delay: number;
  spin: number;
}> = [
  { angleDeg: -82, dist: 23, size: 3.1, shape: "diamond", delay: 0.0, spin: 55 },
  { angleDeg: -34, dist: 19, size: 2.3, shape: "dot", delay: 0.018, spin: 0 },
  { angleDeg: 14, dist: 25, size: 3.3, shape: "star", delay: 0.008, spin: -65 },
  { angleDeg: 58, dist: 18, size: 2.5, shape: "diamond", delay: 0.024, spin: 75 },
  { angleDeg: 108, dist: 24, size: 2.9, shape: "star", delay: 0.012, spin: -50 },
  { angleDeg: 152, dist: 20, size: 2.2, shape: "dot", delay: 0.022, spin: 0 },
  { angleDeg: 198, dist: 25, size: 3.2, shape: "diamond", delay: 0.006, spin: 68 },
  { angleDeg: 242, dist: 17, size: 2.4, shape: "dot", delay: 0.028, spin: 0 },
];

const BURST_EASE: [number, number, number, number] = [0.22, 1, 0.36, 1];

function MicroBurstOverlay({
  burstKey,
  kind,
  color,
}: {
  burstKey: number;
  kind: "spark" | "diamond" | "sonar";
  color: string;
}) {
  if (burstKey === 0) return null;

  return (
    <AnimatePresence>
      <span
        key={burstKey}
        aria-hidden="true"
        className="pointer-events-none absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 w-16 h-16 overflow-visible z-20"
      >
        {/* Crisp Central Geometric Wave / Reticle Ring */}
        <motion.svg
          viewBox="0 0 64 64"
          className="absolute inset-0 w-full h-full overflow-visible"
          initial={{ opacity: 0.9, scale: 0.42 }}
          animate={{ opacity: 0, scale: 1.25 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.32, ease: BURST_EASE }}
        >
          {kind === "spark" && (
            <g stroke={color} strokeWidth="1.4" strokeLinecap="round" fill="none">
              <circle cx="32" cy="32" r="13" opacity="0.65" />
              <line x1="32" y1="9" x2="32" y2="15" />
              <line x1="32" y1="49" x2="32" y2="55" />
              <line x1="9" y1="32" x2="15" y2="32" />
              <line x1="49" y1="32" x2="55" y2="32" />
            </g>
          )}
          {kind === "diamond" && (
            <polygon
              points="32,12 52,32 32,52 12,32"
              fill="none"
              stroke={color}
              strokeWidth="1.4"
            />
          )}
          {kind === "sonar" && (
            <>
              <circle cx="32" cy="32" r="16" fill="none" stroke={color} strokeWidth="1.4" />
              <circle
                cx="32"
                cy="32"
                r="10"
                fill="none"
                stroke={color}
                strokeWidth="1"
                strokeDasharray="2.2 2.4"
              />
            </>
          )}
        </motion.svg>

        {/* 8 Radial Micro-Particles (Diamonds, 4-Point Star Flecks & Orbital Dots) */}
        <svg viewBox="-32 -32 64 64" className="absolute inset-0 w-full h-full overflow-visible">
          {BURST_PARTICLES.map((p, idx) => {
            const rad = (p.angleDeg * Math.PI) / 180;
            const distScale = kind === "sonar" ? 0.92 : kind === "diamond" ? 1.05 : 1.0;
            const tx = Math.cos(rad) * p.dist * distScale;
            const ty = Math.sin(rad) * p.dist * distScale;
            const r = p.size;
            return (
              <motion.g
                key={idx}
                initial={{ x: 0, y: 0, scale: 1.05, opacity: 0.96, rotate: 0 }}
                animate={{ x: tx, y: ty, scale: 0, opacity: 0, rotate: p.spin }}
                transition={{
                  duration: 0.34,
                  delay: p.delay,
                  ease: BURST_EASE,
                }}
              >
                {p.shape === "diamond" && (
                  <polygon
                    points={`0,${-r} ${r * 0.72},0 0,${r} ${-r * 0.72},0`}
                    fill={color}
                  />
                )}
                {p.shape === "star" && (
                  <polygon
                    points={`0,${-r} ${r * 0.32},${-r * 0.32} ${r},0 ${r * 0.32},${r * 0.32} 0,${r} ${-r * 0.32},${r * 0.32} ${-r},0 ${-r * 0.32},${-r * 0.32}`}
                    fill={color}
                  />
                )}
                {p.shape === "dot" && (
                  <circle cx={0} cy={0} r={r * 0.56} fill={color} />
                )}
              </motion.g>
            );
          })}
        </svg>
      </span>
    </AnimatePresence>
  );
}

/* ---------------------------------------------------------------------------
 * 3. TactileButton — Crisp 2D Indie-Game Mechanical Keycap Button
 * --------------------------------------------------------------------------- */
export type TactileButtonVariant =
  | "amber-ignition"
  | "teal-lock"
  | "slate-detent"
  | "ghost-chip";

interface TactileButtonProps
  extends Omit<React.ButtonHTMLAttributes<HTMLButtonElement>, "onAnimationStart" | "onDrag" | "onDragStart" | "onDragEnd"> {
  variant?: TactileButtonVariant;
  theme?: ThemeMode;
  burst?: "spark" | "diamond" | "sonar" | "none";
  size?: "xs" | "sm" | "md";
  active?: boolean;
}

export function TactileButton({
  variant = "slate-detent",
  theme = "light",
  burst = "none",
  size = "sm",
  active = false,
  className = "",
  onClick,
  disabled,
  children,
  type = "button",
  ...rest
}: TactileButtonProps) {
  const [burstKey, setBurstKey] = useState(0);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);

  const handleClick = (e: React.MouseEvent<HTMLButtonElement>) => {
    const inCalmZone = Boolean(e.currentTarget.closest("[data-calm-zone='true']"));
    if (!disabled && burst !== "none" && !inCalmZone) {
      setBurstKey((k) => k + 1);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setBurstKey(0), 380);
    }
    onClick?.(e);
  };

  const sizeCls =
    size === "xs"
      ? "px-2 py-1 text-[11px] rounded-[7px]"
      : size === "md"
        ? "px-3.5 py-2 text-xs rounded-[10px]"
        : "px-2.5 py-1.5 text-xs rounded-[9px]";

  const variantCls = (() => {
    if (variant === "amber-ignition") {
      return theme === "dark"
        ? "bg-[#F59E0B] text-[#0F172A] border border-[#D97706] border-b-[2.5px] border-b-[#92400E] hover:bg-[#FBBF24] font-semibold"
        : "bg-[#B45309] text-white border border-[#92400E] border-b-[2.5px] border-b-[#78350F] hover:bg-[#9A3412] font-semibold";
    }
    if (variant === "teal-lock") {
      if (active) {
        return theme === "dark"
          ? "bg-[#0EA5A4] text-[#04141A] border border-[#2DD4BF]/70 border-b-[2.5px] border-b-[#0F766E] hover:bg-[#2DD4BF] font-semibold"
          : "bg-[#0F766E] text-white border border-[#115E59] border-b-[2.5px] border-b-[#134E4A] hover:bg-[#0D9488] font-semibold";
      }
      return "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/45 border-b-[2.5px] border-b-[var(--atlas-accent)]/75 hover:border-[var(--atlas-accent)] font-medium";
    }
    if (variant === "ghost-chip") {
      return active
        ? "bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)] border border-[var(--atlas-accent)]/60 border-b-[2px] font-medium"
        : "bg-[var(--atlas-surface)] text-[var(--atlas-ink-secondary)] border border-[var(--atlas-border)] border-b-[2px] border-b-[var(--atlas-border-strong)] hover:border-[var(--atlas-accent)]/60 hover:text-[var(--atlas-ink)]";
    }
    // slate-detent
    return "bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink)] border border-[var(--atlas-border-strong)] border-b-[2.5px] border-b-[var(--atlas-border-strong)] hover:border-[var(--atlas-accent)]/70 hover:bg-[var(--atlas-surface)] font-medium";
  })();

  const burstColor =
    variant === "amber-ignition"
      ? "var(--atlas-orbit)"
      : variant === "teal-lock"
        ? "var(--atlas-accent)"
        : "var(--atlas-verified)";

  return (
    <motion.button
      type={type}
      disabled={disabled}
      onClick={handleClick}
      whileTap={disabled ? undefined : { y: 1.5 }}
      transition={{ type: "spring", stiffness: 500, damping: 24 }}
      className={`group/tbtn relative inline-flex items-center justify-center gap-1.5 overflow-visible select-none transition-[background-color,border-color,color,box-shadow] duration-150 active:border-b disabled:opacity-50 disabled:pointer-events-none ${sizeCls} ${variantCls} ${className}`}
      {...rest}
    >
      {/* Subtle diagonal hover sheen sweep */}
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 overflow-hidden rounded-[inherit]"
      >
        <span className="block absolute inset-y-0 -left-full w-1/2 skew-x-[-24deg] bg-gradient-to-r from-transparent via-white/25 to-transparent group-hover/tbtn:translate-x-[360%] transition-transform duration-300 ease-out" />
      </span>

      <span className="relative z-10 inline-flex items-center justify-center gap-1.5">
        {children}
      </span>

      {burst !== "none" && (
        <MicroBurstOverlay burstKey={burstKey} kind={burst} color={burstColor} />
      )}
    </motion.button>
  );
}

/* ---------------------------------------------------------------------------
 * 4. Mechanical Dual-Detent Sliding Switch (Recessed Track + Spring Carriage)
 * --------------------------------------------------------------------------- */
export interface DetentOption<T extends string> {
  id: T;
  label: string;
  sublabel?: string;
  icon?: React.ReactNode;
  accentTone?: "accent" | "orbit" | "verified";
}

export function DetentSwitch<T extends string>({
  options,
  value,
  onChange,
  layoutId,
  size = "sm",
  ariaLabel,
}: {
  options: Array<DetentOption<T>>;
  value: T | null;
  onChange: (next: T) => void;
  layoutId: string;
  size?: "xs" | "sm";
  ariaLabel?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className="inline-flex items-center gap-1 rounded-full p-[3px] bg-[var(--atlas-surface-elevated)] border border-[var(--atlas-border-strong)] shadow-[inset_0_1.5px_3px_rgba(15,23,42,0.12)]"
    >
      {options.map((opt) => {
        const active = opt.id === value;
        const pipColor =
          opt.accentTone === "orbit"
            ? "var(--atlas-orbit)"
            : opt.accentTone === "verified"
              ? "var(--atlas-verified)"
              : "var(--atlas-accent)";
        return (
          <button
            key={opt.id}
            role="tab"
            aria-selected={active}
            type="button"
            onClick={() => onChange(opt.id)}
            className={`relative inline-flex items-center gap-1.5 rounded-full whitespace-nowrap transition-colors ${
              size === "xs" ? "px-2.5 py-1 text-[11.5px]" : "px-3 py-1 text-xs"
            } ${
              active
                ? "text-[var(--atlas-ink)] font-semibold"
                : "text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-ink)]"
            }`}
          >
            {active && (
              <motion.span
                layoutId={layoutId}
                transition={{ type: "spring", stiffness: 460, damping: 30 }}
                className="absolute inset-0 rounded-full bg-[var(--atlas-surface)] border border-[var(--atlas-border-strong)] border-b-[2px] border-b-[var(--atlas-accent)]/60 shadow-[0_2px_6px_-2px_rgba(15,23,42,0.18)]"
              />
            )}
            <span className="relative z-10 inline-flex items-center gap-1.5">
              {/* Illuminated detent pip */}
              <span
                className={`w-1.5 h-1.5 rounded-full transition-all duration-200 ${
                  active ? "scale-100 opacity-100" : "scale-75 opacity-30"
                }`}
                style={{
                  backgroundColor: active ? pipColor : "var(--atlas-ink-muted)",
                  boxShadow: active ? `0 0 6px ${pipColor}` : "none",
                }}
              />
              {opt.icon}
              <span>{opt.label}</span>
              {opt.sublabel && (
                <span className="hidden xl:inline text-[10px] font-mono opacity-60">
                  {opt.sublabel}
                </span>
              )}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * 5. Bespoke 2-Tone Indie-Game Artifact Icons & Micro-Mechanisms
 * --------------------------------------------------------------------------- */

/** Mechanical Survey Pin / Compass Lock: rotates -20deg -> 0deg + diamond lock burst */
export function RelicPinIcon({
  pinned,
  size = 15,
}: {
  pinned: boolean;
  size?: number;
}) {
  return (
    <span className="relative inline-flex items-center justify-center shrink-0">
      <motion.svg
        width={size}
        height={size}
        viewBox="0 0 20 20"
        fill="none"
        aria-hidden="true"
        animate={{ rotate: pinned ? 0 : -20, scale: pinned ? 1.05 : 1 }}
        transition={{ type: "spring", stiffness: 440, damping: 20 }}
      >
        <polygon
          points="10,2.4 15.2,7.6 12.6,10.2 13.8,12.2 6.2,12.2 7.4,10.2 4.8,7.6"
          stroke="currentColor"
          strokeWidth="1.45"
          strokeLinejoin="round"
          fill={pinned ? "var(--atlas-accent-soft)" : "none"}
        />
        <line
          x1="10"
          y1="12.2"
          x2="10"
          y2="17.8"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
        <circle cx="10" cy="7.5" r="1.4" fill="currentColor" />
      </motion.svg>
      <AnimatePresence>
        {pinned && (
          <motion.svg
            key="pin-lock-burst"
            viewBox="0 0 24 24"
            className="pointer-events-none absolute w-6 h-6 overflow-visible"
            aria-hidden="true"
            initial={{ opacity: 0.9, scale: 0.55 }}
            animate={{ opacity: 0, scale: 1.45 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.28, ease: [0.16, 1, 0.3, 1] }}
          >
            <polygon
              points="12,2 22,12 12,22 2,12"
              fill="none"
              stroke="var(--atlas-accent)"
              strokeWidth="1.4"
            />
          </motion.svg>
        )}
      </AnimatePresence>
    </span>
  );
}

/** Orbital Stasis Sandglass: flips 180deg with spring overshoot on click */
export function RelicHourglassIcon({
  flipCount = 0,
  size = 15,
}: {
  flipCount?: number;
  size?: number;
}) {
  return (
    <motion.svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
      animate={{ rotate: flipCount * 180 }}
      transition={{ type: "spring", stiffness: 420, damping: 22 }}
    >
      <line x1="4.5" y1="2.8" x2="15.5" y2="2.8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      <line x1="4.5" y1="17.2" x2="15.5" y2="17.2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      <path
        d="M5.8 3.2 L14.2 3.2 L10.7 9.4 Q10 10 10.7 10.6 L14.2 16.8 L5.8 16.8 L9.3 10.6 Q10 10 9.3 9.4 Z"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinejoin="round"
        fill="var(--atlas-orbit-soft)"
      />
      <polygon points="7.7,15.6 12.3,15.6 10,12.4" fill="var(--atlas-orbit)" />
      <circle cx="10" cy="6.2" r="1" fill="currentColor" opacity="0.7" />
    </motion.svg>
  );
}

/** Ignition Orbital Spark: 4-point beacon star inside broken orbital ring + radial spark ticks */
export function RelicBeaconIcon({
  pulseKey = 0,
  size = 15,
}: {
  pulseKey?: number;
  size?: number;
}) {
  return (
    <span className="relative inline-flex items-center justify-center shrink-0">
      <motion.svg
        width={size}
        height={size}
        viewBox="0 0 20 20"
        fill="none"
        aria-hidden="true"
        animate={{ rotate: pulseKey * 90 }}
        transition={{ type: "spring", stiffness: 380, damping: 22 }}
      >
        <path
          d="M10 2.5 A7.5 7.5 0 0 1 17.5 10 M10 17.5 A7.5 7.5 0 0 1 2.5 10"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinecap="round"
          opacity="0.75"
        />
        <path
          d="M10 4.6 L11.55 8.45 L15.4 10 L11.55 11.55 L10 15.4 L8.45 11.55 L4.6 10 L8.45 8.45 Z"
          stroke="currentColor"
          strokeWidth="1.3"
          strokeLinejoin="round"
          fill="currentColor"
          fillOpacity="0.24"
        />
      </motion.svg>
    </span>
  );
}

/** Sync Radar / Astrolabe Dial: sweeps needle while syncing + pops emerald hex-seal on finish */
export function RelicAstrolabeIcon({
  syncing,
  completedKey = 0,
  size = 17,
}: {
  syncing: boolean;
  completedKey?: number;
  size?: number;
}) {
  return (
    <span className="relative inline-flex items-center justify-center shrink-0">
      <svg width={size} height={size} viewBox="0 0 22 22" fill="none" aria-hidden="true">
        <circle
          cx="11"
          cy="11"
          r="8.4"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeDasharray="3.2 2.4"
          opacity="0.7"
        />
        <circle
          cx="11"
          cy="11"
          r="4.6"
          stroke="currentColor"
          strokeWidth="1.2"
          fill="var(--atlas-accent-soft)"
        />
        <motion.g
          style={{ transformOrigin: "11px 11px" }}
          animate={syncing ? { rotate: 360 } : { rotate: 0 }}
          transition={
            syncing
              ? { duration: 1.15, repeat: Infinity, ease: "linear" }
              : { type: "spring", stiffness: 320, damping: 24 }
          }
        >
          <line
            x1="11"
            y1="11"
            x2="17.8"
            y2="6.2"
            stroke="var(--atlas-accent)"
            strokeWidth="1.65"
            strokeLinecap="round"
          />
          <circle cx="17.8" cy="6.2" r="1.4" fill="var(--atlas-accent)" />
        </motion.g>
        <circle cx="11" cy="11" r="1.6" fill="currentColor" />
      </svg>

      <AnimatePresence>
        {completedKey > 0 && !syncing && (
          <motion.svg
            key={completedKey}
            viewBox="0 0 24 24"
            className="pointer-events-none absolute w-7 h-7 overflow-visible"
            aria-hidden="true"
            initial={{ opacity: 0.95, scale: 0.6 }}
            animate={{ opacity: 0, scale: 1.5 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.34, ease: [0.16, 1, 0.3, 1] }}
          >
            <polygon
              points="12,2 20.6,7 20.6,17 12,22 3.4,17 3.4,7"
              fill="none"
              stroke="var(--atlas-verified)"
              strokeWidth="1.6"
            />
          </motion.svg>
        )}
      </AnimatePresence>
    </span>
  );
}

/** Celestial Eclipse Coin for Theme Toggle: spring-morphing Sun/Moon disc */
export function RelicEclipseIcon({
  theme,
  size = 17,
}: {
  theme: ThemeMode;
  size?: number;
}) {
  const isDark = theme === "dark";
  return (
    <motion.svg
      width={size}
      height={size}
      viewBox="0 0 22 22"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
      animate={{ rotate: isDark ? 180 : 0 }}
      transition={{ type: "spring", stiffness: 380, damping: 24 }}
    >
      <circle
        cx="11"
        cy="11"
        r="8.4"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeDasharray="2 2.5"
        opacity="0.55"
      />
      {isDark ? (
        <path
          d="M13.8 6.4 A5.3 5.3 0 1 0 15.6 14.3 A4.3 4.3 0 1 1 13.8 6.4 Z"
          stroke="var(--atlas-orbit)"
          strokeWidth="1.45"
          fill="var(--atlas-orbit-soft)"
        />
      ) : (
        <>
          <circle
            cx="11"
            cy="11"
            r="4.2"
            stroke="var(--atlas-orbit)"
            strokeWidth="1.45"
            fill="var(--atlas-orbit-soft)"
          />
          <g stroke="var(--atlas-orbit)" strokeWidth="1.35" strokeLinecap="round">
            <line x1="11" y1="3.4" x2="11" y2="5" />
            <line x1="11" y1="17" x2="11" y2="18.6" />
            <line x1="3.4" y1="11" x2="5" y2="11" />
            <line x1="17" y1="11" x2="18.6" y2="11" />
          </g>
        </>
      )}
    </motion.svg>
  );
}

/** Sonar Waypoint / Wax Stamp for Copy, Locate, Slides: expanding sonar + check-stamp morph */
export function RelicPingIcon({
  pinged = false,
  kind = "locate",
  size = 14,
}: {
  pinged?: boolean;
  kind?: "copy" | "locate" | "slides";
  size?: number;
}) {
  return (
    <span className="relative inline-flex items-center justify-center shrink-0">
      <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true">
        {pinged ? (
          <motion.g
            initial={{ scale: 0.65, opacity: 0 }}
            animate={{ scale: 1, opacity: 1 }}
            transition={{ type: "spring", stiffness: 480, damping: 22 }}
          >
            <polygon
              points="10,2.2 16.8,6.1 16.8,13.9 10,17.8 3.2,13.9 3.2,6.1"
              stroke="var(--atlas-verified)"
              strokeWidth="1.45"
              fill="var(--atlas-verified-soft)"
            />
            <path
              d="M6.6 10.2 L9.1 12.6 L13.8 7.5"
              stroke="var(--atlas-verified)"
              strokeWidth="1.65"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </motion.g>
        ) : kind === "copy" ? (
          <>
            <rect
              x="7"
              y="6.8"
              width="9"
              height="9.4"
              rx="1.8"
              stroke="currentColor"
              strokeWidth="1.4"
              fill="var(--atlas-accent-soft)"
            />
            <path
              d="M12.5 6.8 V4.8 A1.6 1.6 0 0 0 10.9 3.2 H5.6 A1.6 1.6 0 0 0 4 4.8 V11.4 A1.6 1.6 0 0 0 5.6 13 H7"
              stroke="currentColor"
              strokeWidth="1.35"
            />
          </>
        ) : kind === "slides" ? (
          <>
            <rect
              x="3"
              y="4.2"
              width="14"
              height="10.2"
              rx="1.8"
              stroke="currentColor"
              strokeWidth="1.4"
              fill="var(--atlas-orbit-soft)"
            />
            <line x1="6.4" y1="8.2" x2="13.6" y2="8.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
            <line x1="6.4" y1="11.2" x2="11" y2="11.2" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
            <line x1="10" y1="14.4" x2="10" y2="17.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
          </>
        ) : (
          <>
            <circle
              cx="10"
              cy="10"
              r="6.2"
              stroke="currentColor"
              strokeWidth="1.35"
              fill="var(--atlas-accent-soft)"
            />
            <line x1="10" y1="2.2" x2="10" y2="5" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
            <line x1="10" y1="15" x2="10" y2="17.8" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
            <line x1="2.2" y1="10" x2="5" y2="10" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
            <line x1="15" y1="10" x2="17.8" y2="10" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
            <circle cx="10" cy="10" r="1.9" fill="currentColor" />
          </>
        )}
      </svg>
    </span>
  );
}

/* ---------------------------------------------------------------------------
 * 6. Bespoke 2-Tone Indie-Game Item Badges (Research Artifacts)
 * --------------------------------------------------------------------------- */

/** Sealed Hex-Medallion — 最终采纳 / 人工核定 */
export function SealedMedallionIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <polygon
        points="10,2 16.9,6 16.9,14 10,18 3.1,14 3.1,6"
        stroke="var(--atlas-verified)"
        strokeWidth="1.45"
        fill="var(--atlas-verified-soft)"
      />
      <polygon
        points="10,5.2 14.1,7.6 14.1,12.4 10,14.8 5.9,12.4 5.9,7.6"
        stroke="var(--atlas-verified)"
        strokeWidth="0.95"
        fill="none"
        opacity="0.7"
      />
      <path
        d="M7.6 10.1 L9.3 11.8 L12.8 8.2"
        stroke="var(--atlas-verified)"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Origami Folded Field-Note Chip — AI草稿 */
export function OrigamiNoteIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <path
        d="M4.2 3.2 H12.4 L16 6.8 V16.8 H4.2 Z"
        stroke="var(--atlas-orbit)"
        strokeWidth="1.4"
        strokeDasharray="2.8 1.8"
        strokeLinejoin="round"
        fill="var(--atlas-orbit-soft)"
      />
      <path
        d="M12.2 3.2 V7 H16"
        stroke="var(--atlas-orbit)"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      <line x1="7" y1="10.4" x2="13" y2="10.4" stroke="var(--atlas-orbit)" strokeWidth="1.2" strokeLinecap="round" />
      <line x1="7" y1="13.4" x2="11" y2="13.4" stroke="var(--atlas-orbit)" strokeWidth="1.2" strokeLinecap="round" />
    </svg>
  );
}

/** Calibrated Aperture Reticle — 显微图 */
export function ApertureReticleIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <circle
        cx="10"
        cy="10"
        r="7.2"
        stroke="var(--atlas-verified)"
        strokeWidth="1.4"
        fill="var(--atlas-verified-soft)"
      />
      <circle cx="10" cy="10" r="3.4" stroke="var(--atlas-verified)" strokeWidth="1.2" />
      <line x1="10" y1="1.6" x2="10" y2="5.4" stroke="var(--atlas-verified)" strokeWidth="1.25" strokeLinecap="round" />
      <line x1="10" y1="14.6" x2="10" y2="18.4" stroke="var(--atlas-verified)" strokeWidth="1.25" strokeLinecap="round" />
      <line x1="1.6" y1="10" x2="5.4" y2="10" stroke="var(--atlas-verified)" strokeWidth="1.25" strokeLinecap="round" />
      <line x1="14.6" y1="10" x2="18.4" y2="10" stroke="var(--atlas-verified)" strokeWidth="1.25" strokeLinecap="round" />
    </svg>
  );
}

/** Lantern-Slide Cartridge — PPT幻灯片 */
export function LanternSlideIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <rect
        x="2.4"
        y="3.6"
        width="13.4"
        height="10.2"
        rx="1.8"
        stroke="var(--atlas-orbit)"
        strokeWidth="1.4"
        fill="var(--atlas-orbit-soft)"
      />
      <path
        d="M5.6 16.4 H17.2 V6.6"
        stroke="var(--atlas-orbit)"
        strokeWidth="1.25"
        strokeLinecap="round"
        strokeLinejoin="round"
        opacity="0.72"
      />
      <rect x="4.8" y="6.2" width="4.4" height="4.8" rx="0.8" fill="var(--atlas-orbit)" fillOpacity="0.45" />
      <line x1="10.8" y1="7.4" x2="13.8" y2="7.4" stroke="var(--atlas-orbit)" strokeWidth="1.25" strokeLinecap="round" />
      <line x1="10.8" y1="10" x2="13.2" y2="10" stroke="var(--atlas-orbit)" strokeWidth="1.2" strokeLinecap="round" />
    </svg>
  );
}

/** Star-Log Signal Cassette — 会话锚点 */
export function SignalCassetteIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <rect
        x="2.4"
        y="4.2"
        width="15.2"
        height="11.6"
        rx="2.4"
        stroke="var(--atlas-accent)"
        strokeWidth="1.4"
        fill="var(--atlas-accent-soft)"
      />
      <circle cx="6.8" cy="10" r="1.8" stroke="var(--atlas-accent)" strokeWidth="1.25" />
      <circle cx="13.2" cy="10" r="1.8" stroke="var(--atlas-accent)" strokeWidth="1.25" />
      <path
        d="M8.6 10 H9.6 L10.2 8.2 L10.8 11.8 L11.4 10"
        stroke="var(--atlas-accent)"
        strokeWidth="1.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Geometric Vault Aegis Crest — 只读守护 */
export function VaultAegisIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" fill="none" aria-hidden="true" className="shrink-0">
      <path
        d="M10 2.2 L16.6 5 V10.2 C16.6 14 13.8 16.8 10 18 C6.2 16.8 3.4 14 3.4 10.2 V5 Z"
        stroke="var(--atlas-verified)"
        strokeWidth="1.45"
        strokeLinejoin="round"
        fill="var(--atlas-verified-soft)"
      />
      <polygon
        points="10,6.6 12.6,8.1 12.6,11.1 10,12.6 7.4,11.1 7.4,8.1"
        stroke="var(--atlas-verified)"
        strokeWidth="1.2"
        fill="var(--atlas-surface)"
      />
      <circle cx="10" cy="9.6" r="1.15" fill="var(--atlas-verified)" />
    </svg>
  );
}

/** Chubby Whale Vector Icon — DeepSeek Flash 快搜胖鲸鱼 */
export function ChubbyWhaleIcon({
  size = 17,
  active = false,
  spouting = false,
}: {
  size?: number;
  active?: boolean;
  spouting?: boolean;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 22 22"
      fill="none"
      aria-hidden="true"
      className={`shrink-0 ${spouting ? "animate-pulse" : ""}`}
    >
      {/* Tiny joyful water spout */}
      <path
        d="M8.5 5.6 V3.7 M8.5 3.8 C7.7 2.5 6.3 2.5 5.9 3.4 M8.5 3.8 C9.3 2.5 10.7 2.5 11.1 3.4"
        stroke={active ? "#38bdf8" : "currentColor"}
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* Plump rounded whale body + upturned twin tail fluke */}
      <path
        d="M2.6 12.4 C2.6 7.9 6.2 5.9 10.7 6.3 C13.8 6.6 15.4 8.7 16.7 10.6 C17.5 9.2 19.0 8.0 20.3 8.2 C20.0 9.7 19.0 10.9 17.9 11.5 C19.1 12.0 20.1 13.1 20.1 14.4 C18.7 14.4 17.3 13.6 16.4 12.5 C15.1 15.4 12.2 16.9 8.1 16.9 C4.7 16.9 2.6 15.0 2.6 12.4 Z"
        stroke={active ? "#0284c7" : "currentColor"}
        strokeWidth="1.45"
        strokeLinejoin="round"
        fill={active ? "rgba(56, 189, 248, 0.24)" : "rgba(56, 189, 248, 0.10)"}
      />
      {/* Soft belly contour & cute pectoral flipper */}
      <path
        d="M3.9 13.7 C6.1 15.0 9.7 15.1 12.9 14.1 M9.7 14.1 C9.2 15.5 10.5 16.2 11.6 14.8"
        stroke={active ? "#0284c7" : "currentColor"}
        strokeWidth="1.2"
        strokeLinecap="round"
        strokeLinejoin="round"
        opacity="0.82"
      />
      {/* Friendly smile arc & crisp eye dot */}
      <path
        d="M4.3 12.3 Q5.4 13.1 6.6 12.4"
        stroke={active ? "#0284c7" : "currentColor"}
        strokeWidth="1.2"
        strokeLinecap="round"
      />
      <circle
        cx="6.3"
        cy="10.2"
        r="1.05"
        fill={active ? "#0284c7" : "currentColor"}
      />
    </svg>
  );
}

/* ---------------------------------------------------------------------------
 * 7. Zero-Rerender Viewport-Clamped Icon Tooltip & Vector-Only Secondary Controls
 *    (<IconActionBtn /> shows vector icon at rest, crisp text pill on hover;
 *     <UsageHelpPopover /> tucks all keyboard/mouse operation hints behind `?` hover)
 * --------------------------------------------------------------------------- */
export type FloatingTooltipSide = "top" | "bottom" | "left" | "right";

let singletonTipEl: HTMLDivElement | null = null;
let singletonTipOwner: HTMLElement | null = null;
let singletonScrollBound = false;

function ensureSingletonTipEl(): HTMLDivElement | null {
  if (typeof document === "undefined") return null;
  if (!singletonTipEl || !singletonTipEl.isConnected) {
    const el = document.createElement("div");
    el.id = "atlas-floating-icon-tip";
    el.setAttribute("role", "tooltip");
    Object.assign(el.style, {
      position: "fixed",
      left: "0px",
      top: "0px",
      zIndex: "140",
      pointerEvents: "none",
      opacity: "0",
      padding: "4px 8px",
      borderRadius: "6px",
      fontSize: "11px",
      fontWeight: "500",
      lineHeight: "1.25",
      whiteSpace: "nowrap",
      backgroundColor: "rgba(15, 23, 42, 0.95)",
      color: "#f8fafc",
      border: "1px solid rgba(148, 163, 184, 0.28)",
      boxShadow: "0 8px 20px -6px rgba(2, 6, 23, 0.55)",
      transition: "opacity 90ms ease-out",
      transform: "translate3d(-9999px, -9999px, 0)",
    });
    document.body.appendChild(el);
    singletonTipEl = el;
  }
  if (!singletonScrollBound && typeof window !== "undefined") {
    singletonScrollBound = true;
    const forceClearTip = () => {
      if (singletonTipEl) {
        singletonTipEl.style.opacity = "0";
        singletonTipOwner = null;
      }
    };
    window.addEventListener("scroll", forceClearTip, { capture: true, passive: true });
    window.addEventListener("pointerdown", forceClearTip, { capture: true, passive: true });
    window.addEventListener(
      "keydown",
      (ev) => {
        if (ev.key === "Escape") forceClearTip();
      },
      { capture: true }
    );
  }
  return singletonTipEl;
}

export function showFloatingIconTooltip(
  anchorEl: HTMLElement | null,
  label: string,
  preferredSide: FloatingTooltipSide = "top"
): void {
  if (!anchorEl || !label) return;
  const tip = ensureSingletonTipEl();
  if (!tip) return;

  singletonTipOwner = anchorEl;
  tip.textContent = label;

  const rect = anchorEl.getBoundingClientRect();
  if (rect.width === 0 && rect.height === 0) return;

  const tipW = tip.offsetWidth || 68;
  const tipH = tip.offsetHeight || 24;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const gap = 6;

  let side = preferredSide;
  if (side === "top" && rect.top < tipH + gap + 6) side = "bottom";
  else if (side === "bottom" && vh - rect.bottom < tipH + gap + 6) side = "top";

  let x = rect.left + rect.width * 0.5 - tipW * 0.5;
  let y = rect.top - tipH - gap;

  if (side === "bottom") {
    y = rect.bottom + gap;
  } else if (side === "left") {
    x = rect.left - tipW - gap;
    y = rect.top + rect.height * 0.5 - tipH * 0.5;
  } else if (side === "right") {
    x = rect.right + gap;
    y = rect.top + rect.height * 0.5 - tipH * 0.5;
  }

  x = Math.max(8, Math.min(vw - tipW - 8, x));
  y = Math.max(8, Math.min(vh - tipH - 8, y));

  tip.style.transform = `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0)`;
  tip.style.opacity = "1";
}

export function hideFloatingIconTooltip(ownerEl?: HTMLElement | null): void {
  if (!singletonTipEl) return;
  if (
    ownerEl &&
    singletonTipOwner &&
    singletonTipOwner.isConnected &&
    singletonTipOwner !== ownerEl
  ) {
    return;
  }
  singletonTipEl.style.opacity = "0";
  singletonTipOwner = null;
}

export type IconActionTone = "neutral" | "accent" | "verified" | "orbit" | "danger";

export interface IconActionBtnProps
  extends Omit<React.ButtonHTMLAttributes<HTMLButtonElement>, "children" | "title"> {
  icon: React.ReactNode;
  label: string;
  active?: boolean;
  tone?: IconActionTone;
  size?: "xs" | "sm";
  tooltipSide?: FloatingTooltipSide;
  badgeDot?: "verified" | "orbit" | "muted" | null;
}

export const IconActionBtn = memo(function IconActionBtn({
  icon,
  label,
  active = false,
  tone = "neutral",
  size = "sm",
  tooltipSide = "top",
  badgeDot = null,
  className = "",
  disabled,
  onMouseEnter,
  onMouseLeave,
  onFocus,
  onBlur,
  ...rest
}: IconActionBtnProps) {
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const hoveredRef = useRef(false);

  useEffect(() => {
    if (hoveredRef.current && btnRef.current) {
      showFloatingIconTooltip(btnRef.current, label, tooltipSide);
    }
  }, [label, tooltipSide]);

  useEffect(() => {
    const el = btnRef.current;
    return () => {
      hideFloatingIconTooltip(el);
    };
  }, []);

  const sizeCls = size === "xs" ? "w-6 h-6 rounded-[6px]" : "w-7 h-7 rounded-[7px]";

  const toneCls = active
    ? tone === "verified"
      ? "border-emerald-500/55 bg-emerald-500/18 text-emerald-700 dark:text-emerald-300"
      : tone === "orbit"
        ? "border-[var(--atlas-orbit)]/55 bg-[var(--atlas-orbit-soft)] text-[var(--atlas-orbit)]"
        : tone === "danger"
          ? "border-[var(--atlas-danger)]/55 bg-[var(--atlas-danger-soft)] text-[var(--atlas-danger)]"
          : "border-[var(--atlas-accent)] bg-[var(--atlas-accent-soft)] text-[var(--atlas-accent)]"
    : tone === "verified"
      ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/20 hover:border-emerald-500/60"
      : tone === "orbit"
        ? "border-[var(--atlas-orbit)]/40 bg-[var(--atlas-orbit-soft)]/55 text-[var(--atlas-orbit)] hover:bg-[var(--atlas-orbit-soft)] hover:border-[var(--atlas-orbit)]"
        : tone === "danger"
          ? "border-[var(--atlas-border)] bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)] hover:border-[var(--atlas-danger)]/55 hover:text-[var(--atlas-danger)] hover:bg-[var(--atlas-danger-soft)]/50"
          : tone === "accent"
            ? "border-[var(--atlas-accent)]/45 bg-[var(--atlas-accent-soft)]/60 text-[var(--atlas-accent)] hover:bg-[var(--atlas-accent-soft)] hover:border-[var(--atlas-accent)]"
            : "border-[var(--atlas-border-strong)]/75 bg-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-secondary)] hover:border-[var(--atlas-accent)] hover:text-[var(--atlas-accent)] hover:bg-[var(--atlas-surface)]";

  return (
    <button
      ref={btnRef}
      type="button"
      aria-label={label}
      disabled={disabled}
      onMouseEnter={(e) => {
        hoveredRef.current = true;
        showFloatingIconTooltip(e.currentTarget, label, tooltipSide);
        onMouseEnter?.(e);
      }}
      onMouseLeave={(e) => {
        hoveredRef.current = false;
        hideFloatingIconTooltip(e.currentTarget);
        onMouseLeave?.(e);
      }}
      onFocus={(e) => {
        hoveredRef.current = true;
        showFloatingIconTooltip(e.currentTarget, label, tooltipSide);
        onFocus?.(e);
      }}
      onBlur={(e) => {
        hoveredRef.current = false;
        hideFloatingIconTooltip(e.currentTarget);
        onBlur?.(e);
      }}
      className={`relative inline-flex items-center justify-center shrink-0 border transition-colors select-none disabled:opacity-40 ${sizeCls} ${toneCls} ${className}`}
      {...rest}
    >
      {icon}
      {badgeDot && (
        <span
          aria-hidden="true"
          className={`absolute -top-0.5 -right-0.5 w-1.5 h-1.5 rounded-full ${
            badgeDot === "verified"
              ? "bg-[var(--atlas-verified)]"
              : badgeDot === "orbit"
                ? "bg-[var(--atlas-orbit)]"
                : "border border-[var(--atlas-slate)]/70 bg-[var(--atlas-surface)]"
          }`}
        />
      )}
    </button>
  );
});

/** Quiet `?` Hover Operation & Shortcut Guide (<UsageHelpPopover />) */
export const UsageHelpPopover = memo(function UsageHelpPopover({
  items,
  label = "操作说明",
  className = "",
}: {
  items: string[];
  label?: string;
  className?: string;
}) {
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const hideTimerRef = useRef<number | null>(null);
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<{ left: number; top: number; width: number }>({
    left: 0,
    top: 0,
    width: 268,
  });

  const computePosition = useCallback(() => {
    const el = triggerRef.current;
    if (!el || typeof window === "undefined") return;
    const rect = el.getBoundingClientRect();
    const panelW = 272;
    const estH = Math.min(340, 28 + items.length * 24);
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let left = rect.right - panelW;
    left = Math.max(10, Math.min(vw - panelW - 10, left));

    let top = rect.bottom + 7;
    if (top + estH > vh - 10 && rect.top > estH + 12) {
      top = rect.top - estH - 7;
    }
    setCoords({ left: Math.round(left), top: Math.round(top), width: panelW });
  }, [items.length]);

  const showNow = useCallback(() => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
    computePosition();
    setOpen(true);
  }, [computePosition]);

  const scheduleHide = useCallback(() => {
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      setOpen(false);
    }, 110);
  }, []);

  useEffect(() => {
    return () => {
      if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
    };
  }, []);

  if (items.length === 0) return null;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-expanded={open}
        onMouseEnter={showNow}
        onMouseLeave={scheduleHide}
        onFocus={showNow}
        onBlur={scheduleHide}
        onClick={(e) => {
          e.stopPropagation();
          if (open) setOpen(false);
          else showNow();
        }}
        className={`inline-flex items-center justify-center w-6 h-6 rounded-full border border-[var(--atlas-border-strong)]/70 bg-[var(--atlas-surface-elevated)]/80 text-[var(--atlas-ink-muted)] hover:text-[var(--atlas-accent)] hover:border-[var(--atlas-accent)] transition-colors shrink-0 select-none ${className}`}
      >
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="6.4" stroke="currentColor" strokeWidth="1.35" opacity="0.85" />
          <path
            d="M6.35 6.1C6.55 5.25 7.22 4.75 8.08 4.75C9.04 4.75 9.72 5.32 9.72 6.16C9.72 6.84 9.28 7.25 8.66 7.62C8.18 7.9 7.96 8.22 7.96 8.78V9.05"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
          <circle cx="8" cy="11.25" r="0.8" fill="currentColor" />
        </svg>
      </button>

      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            role="tooltip"
            onMouseEnter={showNow}
            onMouseLeave={scheduleHide}
            style={{
              left: `${coords.left}px`,
              top: `${coords.top}px`,
              width: `${coords.width}px`,
            }}
            className="fixed z-[135] rounded-[10px] border border-slate-700/75 bg-slate-950/95 text-slate-100 shadow-2xl px-3 py-2.5 space-y-1.5 text-[11px] leading-snug backdrop-blur-md select-none"
          >
            {items.map((item, idx) => (
              <div key={idx} className="flex items-start gap-1.5 text-slate-200">
                <span className="mt-1.5 w-1 h-1 rounded-full bg-teal-400 shrink-0" />
                <span>{item}</span>
              </div>
            ))}
          </div>,
          document.body
        )}
    </>
  );
});
