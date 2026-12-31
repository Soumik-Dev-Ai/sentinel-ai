import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { inferLanguageFromPath } from "../hooks/useAgentSocket";
import type { AgentPhase } from "../hooks/useAgentSocket";
import type { CodeLine, TerminalLine } from "../services/agentBridge";
import type {
  GraphEdgeFE,
  GraphNode,
  NeedsHumanReview,
  ProvenanceKind,
  TelemetryUpdate,
  VerificationReportFE,
  VerificationStatus,
} from "../types/multiagent";
import { ExecutionGraph } from "./ExecutionGraph";
import { HumanReviewModal } from "./HumanReviewModal";
import { TelemetryDashboard } from "./TelemetryDashboard";

const ROW_HEIGHT = 22;
const VIRTUAL_THRESHOLD = 120;
const OVERSCAN_ROWS = 12;

function getCodeStyle(type: string): React.CSSProperties {
  switch (type) {
    case "comment":
      return { color: "hsl(var(--muted-foreground))", fontStyle: "italic" };
    case "code":
      return { color: "hsl(var(--foreground))" };
    case "error":
      return { color: "hsl(0, 84%, 60%)", textDecoration: "line-through", opacity: 0.6 };
    case "recovery":
      return { color: "hsl(280, 80%, 65%)", fontStyle: "italic" };
    case "fix":
    case "success":
      return { color: "hsl(var(--primary))", fontWeight: 600 };
    default:
      return { color: "hsl(var(--muted-foreground))" };
  }
}

function getTerminalStyle(type: string): React.CSSProperties {
  switch (type) {
    case "step":
    case "user":
    case "success":
      return { color: "hsl(var(--primary))", fontWeight: 500 };
    case "action":
    case "tool":
      return { color: "hsl(var(--accent))" };
    case "error":
      return { color: "hsl(0, 84%, 60%)" };
    case "recovery":
      return { color: "hsl(280, 80%, 65%)" };
    default:
      return { color: "hsl(var(--muted-foreground))" };
  }
}

const CodeBox = memo<{ lines: CodeLine[]; running: boolean }>(({ lines, running }) => {
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines.length]);

  const visibleLines = lines.length > 800 ? lines.slice(-800) : lines;

  return (
    <div className="flex flex-col h-full">
      <div
        className="flex items-center gap-2 px-2 py-3"
        style={{ borderBottom: "1px solid hsl(var(--border))" }}
      >
        <div className="flex gap-1.5">
          <div className="w-2.5 h-2.5 rounded-full bg-red-500/70" />
          <div className="w-2.5 h-2.5 rounded-full bg-yellow-500/70" />
          <div className="w-2.5 h-2.5 rounded-full bg-green-500/70" />
        </div>
        <span className="text-[10px] uppercase tracking-widest text-[hsl(var(--muted-foreground))] ml-2">
          Code Generation
        </span>
        {running && (
          <div className="ml-auto w-2 h-2 rounded-full bg-[hsl(var(--primary))] animate-pulse" />
        )}
      </div>
      <div
        ref={scrollRef}
        className="flex-1 overflow-y-auto px-2 py-4 terminal-text"
        style={{ background: "hsl(0, 0%, 6%)" }}
      >
        {visibleLines.map((line, idx) => (
          <div key={idx} style={getCodeStyle(line.type)} className="py-0.5">
            {line.text || "\u00A0"}
          </div>
        ))}
        {running && <span className="terminal-cursor" />}
      </div>
    </div>
  );
});

const TerminalBox = memo<{
  lines: TerminalLine[];
  droppedCount?: number;
  running: boolean;
}>(({ lines, droppedCount = 0, running }) => {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportH, setViewportH] = useState(420);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    setViewportH(el.clientHeight || 420);
    el.scrollTop = el.scrollHeight;
    setScrollTop(el.scrollTop);
  }, [lines.length]);

  const handleScroll = useCallback((e: React.UIEvent<HTMLDivElement>) => {
    setScrollTop(e.currentTarget.scrollTop);
    setViewportH(e.currentTarget.clientHeight || 420);
  }, []);

  const useVirtual = lines.length > VIRTUAL_THRESHOLD;
  const startIdx = useVirtual
    ? Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN_ROWS)
    : 0;
  const endIdx = useVirtual
    ? Math.min(lines.length, Math.ceil((scrollTop + viewportH) / ROW_HEIGHT) + OVERSCAN_ROWS)
    : lines.length;
  const topPad = useVirtual ? startIdx * ROW_HEIGHT : 0;
  const bottomPad = useVirtual ? Math.max(0, (lines.length - endIdx) * ROW_HEIGHT) : 0;
  const slice = lines.slice(startIdx, endIdx);

  return (
    <div className="flex flex-col h-full">
      <div
        className="flex items-center gap-2 px-2 py-3"
        style={{ borderBottom: "1px solid hsl(var(--border))" }}
      >
        <div className="flex gap-1.5">
          <div className="w-2.5 h-2.5 rounded-full bg-red-500/70" />
          <div className="w-2.5 h-2.5 rounded-full bg-yellow-500/70" />
          <div className="w-2.5 h-2.5 rounded-full bg-green-500/70" />
        </div>
        <span className="text-[10px] uppercase tracking-widest text-[hsl(var(--muted-foreground))] ml-2">
          Terminal ({lines.length}{droppedCount > 0 ? `, +${droppedCount} trimmed` : ""})
        </span>
      </div>
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        data-testid="terminal-scroll"
        className="flex-1 overflow-y-auto px-2 py-4 terminal-text"
        style={{ background: "hsl(0, 0%, 10%)" }}
      >
        {topPad > 0 && <div style={{ height: topPad }} aria-hidden="true" />}
        {slice.map((line, offset) => (
          <div
            key={startIdx + offset}
            style={getTerminalStyle(line.type)}
            className="py-0.5 whitespace-pre-wrap"
          >
            {line.text}
          </div>
        ))}
        {bottomPad > 0 && <div style={{ height: bottomPad }} aria-hidden="true" />}
        {running && <span className="terminal-cursor" />}
      </div>
    </div>
  );
});

export function buildReportExportText(
  goal: string,
  report: string,
  generatedCode: Record<string, string>,
  outputArtifacts: Record<string, unknown>
): string {
  const parts = [`Goal: ${goal}`, "", report.trim()];
  const artKeys = Object.keys(outputArtifacts || {});
  if (artKeys.length > 0) {
    parts.push("", "Declared Artifacts:", ...artKeys.map((k) => `- ${k}`));
  }
  const codeEntries = Object.entries(generatedCode || {});
  if (codeEntries.length > 0) {
    parts.push("", "=== Canonical Generated Files ===");
    for (const [filename, content] of codeEntries) {
      const lang = inferLanguageFromPath(filename);
      parts.push(`\n--- ${filename} (${lang}) ---\n${content}`);
    }
  }
  return parts.join("\n");
}

const FinalContent = memo<{
  goal: string;
  report: string;
  generatedCode: Record<string, string>;
  outputArtifacts: Record<string, unknown>;
}>(({ goal, report, generatedCode, outputArtifacts }) => {
  const codeEntries = useMemo(() => Object.entries(generatedCode || {}), [generatedCode]);
  const artifactKeys = useMemo(() => Object.keys(outputArtifacts || {}), [outputArtifacts]);

  const handleExportText = useCallback(() => {
    const txt = buildReportExportText(goal, report, generatedCode, outputArtifacts);
    const blob = new Blob([txt], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "sentinel_run_report.txt";
    a.click();
    URL.revokeObjectURL(url);
  }, [goal, report, generatedCode, outputArtifacts]);

  return (
    <div className="flex flex-col h-full">
      <div
        className="flex items-center gap-2 px-3 py-3"
        style={{ borderBottom: "1px solid hsla(119, 99%, 46%, 0.15)" }}
      >
        <div className="flex gap-1.5">
          <div className="w-2.5 h-2.5 rounded-full" style={{ background: "hsl(var(--primary))", opacity: 0.7 }} />
          <div className="w-2.5 h-2.5 rounded-full" style={{ background: "hsl(var(--primary))", opacity: 0.4 }} />
          <div className="w-2.5 h-2.5 rounded-full" style={{ background: "hsl(var(--primary))", opacity: 0.2 }} />
        </div>
        <span className="text-[10px] uppercase tracking-widest text-[hsl(var(--primary))] ml-2 font-medium">
          Agent Report — Complete
        </span>
        <button
          type="button"
          onClick={handleExportText}
          className="ml-auto px-2.5 py-1 rounded text-[10px] uppercase tracking-wider border border-[hsl(var(--border))] text-[hsl(var(--foreground))] hover:bg-white/5 cursor-pointer"
        >
          Export Text
        </button>
      </div>
      <div
        data-testid="final-report-body"
        className="flex-1 overflow-y-auto px-4 py-6 md:px-6 md:py-8"
        style={{ background: "hsl(0, 0%, 5%)" }}
      >
        <div className="space-y-3 text-sm text-[hsl(var(--foreground))] font-light leading-relaxed">
          {report.split("\n").map((para, i) => {
            if (para.startsWith("####") || para.startsWith("###")) {
              return (
                <h3 key={i} className="text-lg text-[hsl(var(--primary))] font-semibold mt-4 mb-2">
                  {para.replace(/#/g, "").trim()}
                </h3>
              );
            }
            if (para.startsWith("```")) return null;
            return <p key={i} className="whitespace-pre-wrap">{para}</p>;
          })}

          {artifactKeys.length > 0 && (
            <div className="pt-3 border-t border-white/10">
              <h4 className="text-xs uppercase tracking-widest text-[hsl(var(--primary))] mb-2">
                Declared Artifacts
              </h4>
              <ul className="list-disc pl-5 text-xs space-y-1">
                {artifactKeys.map((k) => (
                  <li key={k}>{k}</li>
                ))}
              </ul>
            </div>
          )}

          {codeEntries.length > 0 && (
            <div className="pt-4 border-t border-white/10 space-y-4">
              <h4 className="text-xs uppercase tracking-widest text-[hsl(var(--primary))]">
                Generated Source Artifacts ({codeEntries.length})
              </h4>
              {codeEntries.map(([filename, content]) => {
                const lang = inferLanguageFromPath(filename);
                return (
                  <div
                    key={filename}
                    data-testid="artifact-code-block"
                    data-path={filename}
                    data-language={lang}
                    className="rounded-xl overflow-hidden border border-white/10 bg-black/50"
                  >
                    <div className="flex items-center justify-between px-3 py-1.5 text-[11px] bg-white/5 border-b border-white/10">
                      <span className="font-mono text-[hsl(var(--foreground))]">{filename}</span>
                      <span className="uppercase tracking-wider text-[10px] text-[hsl(var(--primary))]">
                        {lang}
                      </span>
                    </div>
                    <pre className="p-3 text-xs font-mono overflow-x-auto text-[hsl(var(--foreground))]">
                      <code className={`language-${lang}`}>{content}</code>
                    </pre>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

type WorkPhase = "RUNNING" | "DONE" | "MERGED";

interface AgentWorkspaceProps {
  goal: string;
  inputText?: string;
  terminalLines: TerminalLine[];
  droppedTerminalCount?: number;
  codeLines: CodeLine[];
  liveCodeStream?: string;
  phase: AgentPhase;
  finalReport: string;
  generatedCode?: Record<string, string>;
  outputArtifacts?: Record<string, unknown>;
  error: string | null;
  metrics: Record<string, any>;
  verification?: VerificationStatus;
  provenance?: ProvenanceKind;
  verificationReport?: VerificationReportFE | null;
  graphNodes: GraphNode[];
  graphEdges: GraphEdgeFE[];
  telemetry: TelemetryUpdate | null;
  pendingReview: NeedsHumanReview | null;
  startedAt: number | null;
  onCancelRun?: () => void;
  onEscalationAnswer: (id: string, answer: string) => void;
  onDismissReview: () => void;
}

export const AgentWorkspace: React.FC<AgentWorkspaceProps> = ({
  goal,
  terminalLines,
  droppedTerminalCount = 0,
  codeLines,
  liveCodeStream = "",
  phase: agentPhase,
  finalReport,
  generatedCode = {},
  outputArtifacts = {},
  error,
  metrics,
  verification = "unverified",
  provenance = "live",
  verificationReport = null,
  graphNodes,
  graphEdges,
  telemetry,
  pendingReview,
  startedAt,
  onCancelRun,
  onEscalationAnswer,
  onDismissReview,
}) => {
  const [workPhase, setWorkPhase] = useState<WorkPhase>("RUNNING");

  useEffect(() => {
    if (agentPhase === "done") {
      const t = setTimeout(() => setWorkPhase("DONE"), 300);
      return () => clearTimeout(t);
    }
  }, [agentPhase]);

  useEffect(() => {
    setWorkPhase("RUNNING");
  }, [goal]);

  const handleShowFinal = useCallback(() => setWorkPhase("MERGED"), []);

  const isMerged = workPhase === "MERGED";
  const running = agentPhase === "running";

  const displayLines = useMemo(() => {
    if (liveCodeStream) {
      return [
        { text: "# live_code_stream.py", type: "comment" as const, delay: 0 },
        ...liveCodeStream.split("\n").map((line: string) => ({
          text: line,
          type: (line.trim().startsWith("#") ? "comment" : "code") as CodeLine["type"],
          delay: 0,
        })),
      ];
    }
    return codeLines;
  }, [liveCodeStream, codeLines]);

  return (
    <div
      className="w-full min-h-screen flex flex-col items-center justify-start px-3 sm:px-4 py-20"
      style={{ background: "hsl(var(--hero-bg))" }}
    >
      <HumanReviewModal
        review={pendingReview}
        onSubmit={onEscalationAnswer}
        onDismiss={onDismissReview}
      />

      {error && (
        <div
          role="alert"
          className="mb-4 px-6 py-3 rounded-xl text-sm"
          style={{
            background: "hsla(0, 84%, 30%, 0.3)",
            color: "hsl(0, 84%, 70%)",
            border: "1px solid hsla(0, 84%, 50%, 0.3)",
          }}
        >
          {error}
        </div>
      )}

      <div className="mb-6 text-center relative flex flex-col items-center justify-center w-full">
        {isMerged && (
          <button
            type="button"
            onClick={() => setWorkPhase("DONE")}
            className="sm:absolute sm:left-0 sm:top-1/2 sm:-translate-y-1/2 mb-2 sm:mb-0 flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-semibold uppercase tracking-widest text-[hsl(var(--muted-foreground))] hover:text-[hsl(var(--foreground))] hover:bg-white/5 cursor-pointer"
          >
            Back to Graph
          </button>
        )}
        <p className="text-[10px] uppercase tracking-widest text-[hsl(var(--muted-foreground))] mb-1">
          {isMerged ? "Final Report" : "Processing Goal • Multi-Agent v2"}
        </p>
        <p className="text-xs uppercase tracking-widest mb-1 text-[hsl(var(--muted-foreground))]">
          Verification: {verification} · {provenance === "legacy" ? "Historical" : provenance}
          {verificationReport?.failed_count ? ` (${verificationReport.failed_count} failed)` : ""}
        </p>
        <p className="text-sm text-[hsl(var(--foreground))] font-light max-w-lg truncate">
          "{goal}"
        </p>
      </div>

      {!isMerged && (
        <div
          className="w-full grid grid-cols-1 lg:grid-cols-3 gap-4 mb-6"
          style={{ maxWidth: "95rem" }}
        >
          <div className="glass rounded-2xl overflow-hidden h-[360px] lg:h-[420px] lg:col-span-2">
            <ExecutionGraph
              nodes={graphNodes}
              edges={graphEdges}
              isRunning={running}
              height="100%"
            />
          </div>
          <div className="min-h-[260px] lg:h-[420px]">
            <TelemetryDashboard
              telemetry={telemetry}
              startedAt={startedAt}
              isRunning={running}
            />
          </div>
        </div>
      )}

      <div className="w-full" style={{ maxWidth: isMerged ? "54rem" : "72rem" }}>
        <div className={`grid gap-4 ${isMerged ? "grid-cols-1" : "grid-cols-1 lg:grid-cols-2"}`}>
          {!isMerged && (
            <div className="glass rounded-2xl overflow-hidden h-[380px] md:h-[480px]">
              <TerminalBox
                lines={terminalLines}
                droppedCount={droppedTerminalCount}
                running={running}
              />
            </div>
          )}
          {!isMerged && (
            <div className="glass rounded-2xl overflow-hidden h-[380px] md:h-[480px]">
              <CodeBox lines={displayLines} running={running} />
            </div>
          )}
          {isMerged && (
            <div className="glass-green rounded-2xl overflow-hidden h-[500px] md:h-[580px]">
              <FinalContent
                goal={goal}
                report={finalReport}
                generatedCode={generatedCode}
                outputArtifacts={outputArtifacts}
              />
            </div>
          )}
        </div>
      </div>

      <div className="mt-8 flex flex-col items-center gap-4">
        {workPhase === "RUNNING" && (
          <div className="flex items-center gap-4">
            <span className="text-xs text-[hsl(var(--muted-foreground))] uppercase tracking-widest">
              {agentPhase === "idle" ? "Connecting..." : "Multi-Agent Pipeline Processing..."}
            </span>
            {running && onCancelRun && (
              <button
                type="button"
                onClick={onCancelRun}
                className="px-3 py-1 rounded-lg text-xs uppercase tracking-wider border border-red-500/40 text-red-400 hover:bg-red-500/10 cursor-pointer"
              >
                Cancel Run
              </button>
            )}
          </div>
        )}
        {workPhase === "DONE" && (
          <div className="flex flex-col items-center gap-4">
            <span className="text-xs text-[hsl(var(--primary))] uppercase tracking-widest font-medium">
              Process Finished
            </span>
            {metrics.steps > 0 && (
              <div className="flex flex-wrap gap-4 justify-center text-[10px] text-[hsl(var(--muted-foreground))] uppercase tracking-widest">
                <span>Subtasks: {metrics.subtasksTotal ?? metrics.steps}</span>
                <span>Resolved: {metrics.subtasksResolved ?? metrics.steps}</span>
                <span>Corrections: {metrics.selfCorrections}</span>
                <span>Switches: {metrics.providerSwitches}</span>
                {metrics.tokensTotal > 0 && <span>Tokens: {metrics.tokensTotal}</span>}
                {metrics.costTotalUsd > 0 && (
                  <span>Cost: ${metrics.costTotalUsd.toFixed(4)}</span>
                )}
              </div>
            )}
            <button
              type="button"
              onClick={handleShowFinal}
              className="px-8 py-3.5 rounded-xl text-sm font-semibold uppercase tracking-widest cursor-pointer"
              style={{
                background: "hsl(var(--primary))",
                color: "hsl(var(--primary-foreground))",
              }}
            >
              Show the Final Output
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
