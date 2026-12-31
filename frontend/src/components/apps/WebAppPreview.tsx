import { memo, useEffect, useRef, useState } from "react";
import { AppWindow, Box, Film, FileText, Wrench } from "lucide-react";
import type { ProjectWebAppItem } from "../../types/atlas";

const queuedPreviewPings = new Set<string>();

function resolvePreviewSrc(app: ProjectWebAppItem, revisionNonce: number): string {
  const base =
    app.preview_url ||
    app.thumb_url ||
    `/api/apps/web/preview/${encodeURIComponent(app.id)}`;
  const stamp = app.preview_updated_at
    ? encodeURIComponent(app.preview_updated_at.slice(0, 19))
    : "";
  const sep = base.includes("?") ? "&" : "?";
  if (stamp) return `${base}${sep}u=${stamp}`;
  if (revisionNonce > 0) return `${base}${sep}r=${revisionNonce}`;
  return base;
}

function KindIcon({ kind, className }: { kind: string; className?: string }) {
  if (kind === "3d_viewer") return <Box className={className} />;
  if (kind === "interactive_tool") return <Wrench className={className} />;
  if (kind === "animation") return <Film className={className} />;
  if (kind === "visual_report") return <FileText className={className} />;
  return <AppWindow className={className} />;
}

export const WebAppPreview = memo(function WebAppPreview({
  app,
  revisionNonce = 0,
  eager = false,
  compact = false,
  className = "",
}: {
  app: ProjectWebAppItem;
  revisionNonce?: number;
  eager?: boolean;
  compact?: boolean;
  className?: string;
}) {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const status = app.preview_status || "ready";
  const isRendering = status === "pending" || status === "rendering";
  const isFailed = status === "failed";
  const src = resolvePreviewSrc(app, revisionNonce);

  const [loaded, setLoaded] = useState(false);
  const [imgError, setImgError] = useState(false);

  // Trigger on-demand render queue once if backend hasn't started rendering this app yet
  useEffect(() => {
    if (status !== "pending") return;
    const key = `${app.id}:${app.sha256 || ""}`;
    if (queuedPreviewPings.has(key)) return;
    queuedPreviewPings.add(key);
    void fetch(`/api/apps/web/preview/${encodeURIComponent(app.id)}`).catch(() => {
      // Non-blocking on-demand trigger
    });
  }, [app.id, app.sha256, status]);

  useEffect(() => {
    setImgError(false);
    const el = imgRef.current;
    if (el && !isRendering && !isFailed && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    } else {
      setLoaded(false);
    }
  }, [src, isRendering, isFailed]);

  return (
    <div
      className={`relative aspect-[16/10] w-full overflow-hidden bg-[var(--atlas-surface-elevated)] ${className}`}
    >
      {isRendering ? (
        <div className="absolute inset-0 animate-pulse flex flex-col items-center justify-center gap-1.5 bg-gradient-to-br from-[var(--atlas-surface-elevated)] via-[var(--atlas-surface-subtle)] to-[var(--atlas-surface-elevated)] text-[var(--atlas-ink-muted)]">
          <KindIcon kind={app.app_kind} className={compact ? "w-4 h-4 opacity-70" : "w-6 h-6 opacity-70"} />
          {!compact && (
            <span className="text-[10.5px] font-mono opacity-80">正在生成网页预览…</span>
          )}
        </div>
      ) : isFailed || imgError ? (
        <div
          className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 px-3 text-center text-[var(--atlas-ink-muted)]"
          style={{
            background:
              "linear-gradient(135deg, var(--atlas-surface-elevated) 0%, var(--atlas-surface-subtle) 100%)",
          }}
        >
          <KindIcon
            kind={app.app_kind}
            className={compact ? "w-4 h-4 text-[var(--atlas-accent)]" : "w-6 h-6 text-[var(--atlas-accent)]"}
          />
          {!compact && (
            <span className="text-[11px] font-medium text-[var(--atlas-ink-secondary)] line-clamp-1">
              {app.app_kind_label || "项目网页"}
            </span>
          )}
        </div>
      ) : (
        <>
          {!loaded && (
            <div
              aria-hidden="true"
              className="absolute inset-0 animate-pulse bg-gradient-to-br from-[var(--atlas-surface-elevated)] via-[var(--atlas-surface-subtle)] to-[var(--atlas-surface-elevated)]"
            />
          )}
          <img
            ref={imgRef}
            src={src}
            alt={app.title}
            loading={eager ? "eager" : "lazy"}
            decoding="async"
            onLoad={() => setLoaded(true)}
            onError={() => {
              setImgError(true);
              setLoaded(true);
            }}
            className={`w-full h-full object-cover object-top transition-opacity duration-200 ${
              loaded ? "opacity-100" : "opacity-0"
            }`}
          />
        </>
      )}
    </div>
  );
});
