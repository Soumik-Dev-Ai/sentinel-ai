import React from "react";

interface GlassIntroProps {
  onStart: () => void;
}

export const GlassIntro: React.FC<GlassIntroProps> = ({ onStart }) => {
  return (
    <section
      className="fixed inset-0 z-[100] flex items-center justify-center"
      style={{ background: "hsl(var(--hero-bg))" }}
    >
      <div className="absolute inset-0 overflow-hidden pointer-events-none">
        <div
          className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[600px] h-[600px] rounded-full opacity-20"
          style={{
            background:
              "radial-gradient(circle, hsla(119, 99%, 46%, 0.3) 0%, transparent 70%)",
          }}
        />
        <div
          className="absolute inset-0 opacity-[0.04]"
          style={{
            backgroundImage: `
              linear-gradient(hsla(0,0%,100%,0.3) 1px, transparent 1px),
              linear-gradient(90deg, hsla(0,0%,100%,0.3) 1px, transparent 1px)
            `,
            backgroundSize: "60px 60px",
          }}
        />
      </div>

      <div className="relative glass-strong rounded-3xl px-8 py-12 md:py-16 flex flex-col items-center gap-8 max-w-lg mx-4">
        <div className="w-20 h-20 rounded-2xl flex items-center justify-center glass-green">
          <svg
            viewBox="0 0 24 24"
            fill="none"
            className="w-10 h-10"
            stroke="hsl(var(--primary))"
            strokeWidth="1.5"
          >
            <path d="M12 2L3 7v5c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V7l-9-5z" />
            <path d="M9 12l2 2 4-4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </div>

        <div className="text-center">
          <h1 className="text-3xl md:text-4xl font-bold tracking-tight text-[hsl(var(--foreground))] uppercase">
            Sentinel <span className="text-[hsl(var(--primary))]">AI</span>
          </h1>
          <p className="mt-3 text-sm text-[hsl(var(--muted-foreground))] font-light tracking-wide">
            Self-Correcting Multi-Step Agent
          </p>
        </div>

        <button
          type="button"
          onClick={onStart}
          className="relative group px-10 py-4 rounded-xl text-sm font-semibold uppercase tracking-widest cursor-pointer transition-all active:scale-[0.96]"
          style={{
            background: "hsl(var(--primary))",
            color: "hsl(var(--primary-foreground))",
          }}
        >
          Start
        </button>

        <p className="text-[10px] text-[hsl(var(--muted-foreground))] font-light tracking-wider opacity-60">
          POWERED BY MULTI-LLM FALLBACK CHAIN
        </p>
      </div>
    </section>
  );
};
