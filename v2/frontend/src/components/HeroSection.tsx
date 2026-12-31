import React, { Component, Suspense, useState } from "react";

const LazySpline = React.lazy(() => import("@splinetool/react-spline"));

interface HeroSectionProps {
  onStartProcess: (goal: string, input: string) => void;
}

interface BoundaryState {
  failed: boolean;
}

class SplineErrorBoundary extends Component<
  { children: React.ReactNode; onFail: () => void },
  BoundaryState
> {
  state: BoundaryState = { failed: false };
  static getDerivedStateFromError(): BoundaryState {
    return { failed: true };
  }
  componentDidCatch(): void {
    this.props.onFail();
  }
  render(): React.ReactNode {
    return this.state.failed ? null : this.props.children;
  }
}

export const HeroSection: React.FC<HeroSectionProps> = ({ onStartProcess }) => {
  const [input, setInput] = useState("");
  const [goal, setGoal] = useState("");
  const [lowPower, setLowPower] = useState<boolean>(() => {
    if (typeof window === "undefined") return true;
    const reduced =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    return reduced || Boolean((window as unknown as { __SENTINEL_DISABLE_3D__?: boolean }).__SENTINEL_DISABLE_3D__);
  });
  const [splineReady, setSplineReady] = useState(false);

  // Permit valid tasks with or without extra input text (T53).
  const isReady = goal.trim().length > 0;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (isReady) {
      onStartProcess(goal.trim(), input.trim());
    }
  };

  return (
    <section
      className="relative min-h-screen flex items-center justify-center overflow-hidden"
      style={{ background: "hsl(var(--hero-bg))" }}
    >
      {!lowPower && !splineReady && (
        <button type="button" onClick={() => setSplineReady(true)}
          className="absolute bottom-5 right-5 z-20 rounded-full border border-white/20 px-4 py-2 text-sm text-white/80 hover:bg-white/10">
          Enable 3D background
        </button>
      )}
      {/* Deferred optional 3D background with reduced-motion / low-power / error fallback */}
      <div className="absolute inset-0">
        <div
          className="absolute inset-0"
          style={{
            background:
              "radial-gradient(circle at 50% 40%, hsla(119, 99%, 46%, 0.14), transparent 65%), hsl(var(--hero-bg))",
          }}
        />
        {!lowPower && splineReady && (
          <SplineErrorBoundary onFail={() => setLowPower(true)}>
            <Suspense fallback={null}>
              <LazySpline
                scene="https://prod.spline.design/Slk6b8kz3LRlKiyk/scene.splinecode"
                className="w-full h-full"
              />
            </Suspense>
          </SplineErrorBoundary>
        )}
      </div>

      <div className="absolute inset-0 bg-black/30 z-[1] pointer-events-none" />

      <div className="relative z-10 w-full flex flex-col items-center justify-center px-4">
        <h1 className="text-[clamp(2.5rem,7vw,5rem)] font-bold leading-[1.05] tracking-[-0.05em] text-[hsl(var(--foreground))] uppercase text-center mb-3">
          Sentinel <span className="text-[hsl(var(--primary))]">AI</span>
        </h1>

        <p className="text-[hsl(var(--foreground))]/80 text-[clamp(0.9rem,2vw,1.4rem)] font-light mb-10 text-center max-w-md">
          Self-correcting multi-step agent for code generation
        </p>

        <div className="glass-strong rounded-2xl px-6 py-6 md:px-6 md:py-8 w-full max-w-[29rem] pointer-events-auto">
          <form onSubmit={handleSubmit} className="flex flex-col gap-0">
            <div className="flex flex-col gap-2.5">
              <label
                htmlFor="hero-input"
                className="text-xs uppercase tracking-widest text-[hsl(var(--muted-foreground))] font-medium flex items-center gap-2"
              >
                <span
                  className="w-5 h-5 rounded-md flex items-center justify-center text-[10px] font-bold"
                  style={{
                    background: "hsl(var(--primary))",
                    color: "hsl(var(--primary-foreground))",
                  }}
                >
                  1
                </span>
                Provide your input (optional)
              </label>
              <textarea
                id="hero-input"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="Optional code, data, or context..."
                className="w-full bg-[hsl(var(--hero-bg))] text-[hsl(var(--foreground))] placeholder:text-[hsl(var(--muted-foreground))]/40 text-sm font-light rounded-xl p-4 resize-none focus:outline-none focus:ring-2 focus:ring-[hsl(var(--primary))]/30 transition-all border-[10px] border-[hsl(var(--border))]"
                rows={3}
              />
            </div>

            <div className="flex items-center gap-3 my-5">
              <div className="flex-1 h-[2px]" style={{ background: "hsl(var(--border))" }} />
              <span className="text-[9px] uppercase tracking-[0.2em] text-[hsl(var(--muted-foreground))]/50 font-medium">
                then
              </span>
              <div className="flex-1 h-[2px]" style={{ background: "hsl(var(--border))" }} />
            </div>

            <div className="flex flex-col gap-2.5">
              <label
                htmlFor="hero-goal"
                className="text-xs uppercase tracking-widest text-[hsl(var(--muted-foreground))] font-medium flex items-center gap-2"
              >
                <span
                  className="w-5 h-5 rounded-md flex items-center justify-center text-[10px] font-bold"
                  style={{
                    background: "hsl(var(--primary))",
                    color: "hsl(var(--primary-foreground))",
                  }}
                >
                  2
                </span>
                Define your goal
              </label>
              <textarea
                id="hero-goal"
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                placeholder="e.g. Write a recursive Fibonacci function with unit tests..."
                className="w-full bg-[hsl(var(--hero-bg))] text-[hsl(var(--foreground))] placeholder:text-[hsl(var(--muted-foreground))]/40 text-sm font-light rounded-xl p-4 resize-none focus:outline-none focus:ring-2 focus:ring-[hsl(var(--primary))]/30 transition-all border-[10px] border-[hsl(var(--border))]"
                rows={3}
              />
            </div>

            <button
              type="submit"
              disabled={!isReady}
              className="w-full py-3.5 rounded-xl text-sm font-semibold uppercase tracking-widest cursor-pointer transition-all active:scale-[0.97] disabled:opacity-40 disabled:cursor-not-allowed mt-5"
              style={{
                background: isReady ? "hsl(var(--primary))" : "hsl(var(--muted))",
                color: isReady ? "hsl(var(--primary-foreground))" : "hsl(var(--muted-foreground))",
              }}
            >
              Start the Process
            </button>
          </form>

          <div className="mt-4 flex items-center justify-between text-[10px] text-[hsl(var(--muted-foreground))]/70">
            <span>Multi-LLM fallback • Self-correcting</span>
            <button
              type="button"
              onClick={() => setLowPower((v) => !v)}
              className="underline cursor-pointer"
            >
              {lowPower ? "Enable 3D" : "Low-power mode"}
            </button>
          </div>
        </div>
      </div>
    </section>
  );
};
