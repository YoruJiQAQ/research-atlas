import { Component, type ErrorInfo, type ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
  mode?: "app" | "portal" | "section";
  label?: string;
  onReset?: () => void;
}

interface ErrorBoundaryState {
  hasError: boolean;
  errorMessage: string;
}

/**
 * React ErrorBoundary isolating runtime render errors at App, Section, or Floating Portal boundaries
 * so an unexpected edge case in any canvas or overlay can never blank the entire workspace.
 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  private lastCrashTs = 0;

  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, errorMessage: "" };
  }

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    const msg =
      error instanceof Error
        ? error.message || error.name
        : typeof error === "string"
          ? error
          : "未知渲染异常";
    return { hasError: true, errorMessage: msg };
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    const scope = this.props.label || this.props.mode || "boundary";
    console.error(`[ResearchAtlas ErrorBoundary:${scope}]`, error, info.componentStack);

    if (this.props.mode === "portal") {
      const now = Date.now();
      const rapidLoop = now - this.lastCrashTs < 1500;
      this.lastCrashTs = now;
      try {
        this.props.onReset?.();
      } catch {
        // Ignore secondary reset errors
      }
      if (!rapidLoop) {
        window.setTimeout(() => {
          this.setState({ hasError: false, errorMessage: "" });
        }, 0);
      }
    }
  }

  private handleRecover = (): void => {
    try {
      this.props.onReset?.();
    } catch {
      // Ignore
    }
    this.setState({ hasError: false, errorMessage: "" });
  };

  render(): ReactNode {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const mode = this.props.mode ?? "section";

    if (mode === "portal") {
      return (
        <div
          role="alert"
          className="fixed bottom-5 right-5 z-[140] max-w-sm rounded-[12px] border border-amber-500/45 bg-[var(--atlas-surface,#ffffff)] text-[var(--atlas-ink,#0f172a)] shadow-xl px-3.5 py-2.5 text-xs flex items-center justify-between gap-3"
        >
          <div className="min-w-0">
            <div className="font-semibold">
              {this.props.label ? `${this.props.label}已自动重置` : "浮层视图已自动重置"}
            </div>
            {this.state.errorMessage && (
              <div className="mt-0.5 text-[11px] opacity-75 truncate">
                {this.state.errorMessage}
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={this.handleRecover}
            className="shrink-0 px-2.5 py-1 rounded-md border border-[var(--atlas-border-strong,#cbd5e1)] bg-[var(--atlas-surface-elevated,#f8fafc)] font-medium hover:opacity-90"
          >
            恢复
          </button>
        </div>
      );
    }

    if (mode === "section") {
      return (
        <div
          role="alert"
          className="rounded-[14px] border border-amber-500/40 bg-[var(--atlas-surface,#ffffff)] text-[var(--atlas-ink,#0f172a)] p-4 flex flex-wrap items-center justify-between gap-3 shadow-sm"
        >
          <div className="min-w-0 space-y-1">
            <div className="text-xs font-semibold">
              {this.props.label ? `${this.props.label}渲染遇到异常` : "该视图区域渲染遇到异常"}
            </div>
            {this.state.errorMessage && (
              <div className="text-[11px] font-mono opacity-75 break-all">
                {this.state.errorMessage}
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={this.handleRecover}
            className="px-3 py-1.5 rounded-lg text-xs font-medium bg-teal-600 text-white hover:bg-teal-500"
          >
            重新加载区域
          </button>
        </div>
      );
    }

    return (
      <div className="min-h-screen w-full flex items-center justify-center p-6 bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100">
        <div className="max-w-md w-full rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-xl p-6 space-y-4">
          <div className="space-y-1">
            <h1 className="text-base font-semibold">界面视图遇到意外异常</h1>
            <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
              系统已拦截此次渲染错误，本地索引与文件数据不受影响。可点击下方按钮恢复当前界面。
            </p>
          </div>
          {this.state.errorMessage && (
            <div className="rounded-lg bg-slate-100 dark:bg-slate-800/80 px-3 py-2 text-[11px] font-mono text-rose-600 dark:text-rose-300 break-all">
              {this.state.errorMessage}
            </div>
          )}
          <div className="flex items-center gap-2 pt-1">
            <button
              type="button"
              onClick={this.handleRecover}
              className="px-3.5 py-2 rounded-lg text-xs font-semibold bg-teal-600 text-white hover:bg-teal-500"
            >
              重置视图并恢复
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-3.5 py-2 rounded-lg text-xs font-medium border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              刷新页面
            </button>
          </div>
        </div>
      </div>
    );
  }
}
