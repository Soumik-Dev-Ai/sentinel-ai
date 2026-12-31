import { useCallback, useEffect, useRef, useState } from "react";
import { buildWsRunUrl, socketProtocols } from "../config/transport";
import type { CodeLine, TerminalLine } from "../services/agentBridge";
import type {
  CriticVerdict,
  GraphEdgeFE,
  GraphNode,
  MemoryActivity,
  NeedsHumanReview,
  ProvenanceKind,
  RetryStrategyEvent,
  TelemetryUpdate,
  VerificationReportFE,
  VerificationStatus,
} from "../types/multiagent";

export type AgentPhase = "idle" | "running" | "done" | "error";
export type RunMode = "multi" | "react";

const MAX_TERMINAL_LINES = 2000;
const MAX_GRAPH_NODES = 120;
const MAX_GRAPH_EDGES = 240;

const LANG_BY_EXT: Record<string, string> = {
  py: "python",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  ts: "typescript",
  tsx: "tsx",
  jsx: "jsx",
  c: "c",
  h: "c",
  cpp: "cpp",
  cc: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  rs: "rust",
  go: "go",
  sh: "bash",
  json: "json",
  md: "markdown",
  txt: "text",
};

export function inferLanguageFromPath(filename: string): string {
  const ext = filename.split(".").pop()?.toLowerCase() || "";
  return LANG_BY_EXT[ext] || "text";
}

interface MultiAgentMetrics {
  steps: number;
  selfCorrections: number;
  providerSwitches: number;
  tokensTotal: number;
  costTotalUsd: number;
  calls: number;
  budgetRemainingUsd: number | null;
  subtasksResolved: number;
  subtasksTotal: number;
  elapsedSeconds: number;
  memoryEntries: number;
}

interface PendingBatch {
  terminalAppend: TerminalLine[];
  streamDeltas: { tag: string; lineType: TerminalLine["type"]; text: string }[];
  graphNodes: any[];
  graphEdges: GraphEdgeFE[];
  telemetry: TelemetryUpdate | null;
  codeStream: string | null;
}

export interface AgentState {
  terminalLines: TerminalLine[];
  droppedTerminalCount: number;
  codeLines: CodeLine[];
  phase: AgentPhase;
  finalReport: string;
  generatedCode: Record<string, string>;
  outputArtifacts: Record<string, unknown>;
  error: string | null;
  metrics: MultiAgentMetrics;
  verification: VerificationStatus;
  provenance: ProvenanceKind;
  verificationReport: VerificationReportFE | null;

  graphNodes: GraphNode[];
  graphEdges: GraphEdgeFE[];
  telemetry: TelemetryUpdate | null;
  criticVerdicts: CriticVerdict[];
  retryStrategies: RetryStrategyEvent[];
  memoryActivity: MemoryActivity[];
  pendingReview: NeedsHumanReview | null;

  liveCodeStream: string;
  triggerRun: () => void;
  cancelRun: () => void;
  sendEscalationAnswer: (escalation_id: string, answer: string) => void;
  dismissReview: () => void;
  wsRef: React.MutableRefObject<WebSocket | null>;
  startedAt: number | null;
}

const EMPTY_METRICS: MultiAgentMetrics = {
  steps: 0,
  selfCorrections: 0,
  providerSwitches: 0,
  tokensTotal: 0,
  costTotalUsd: 0,
  calls: 0,
  budgetRemainingUsd: null,
  subtasksResolved: 0,
  subtasksTotal: 0,
  elapsedSeconds: 0,
  memoryEntries: 0,
};

function makeEmptyBatch(): PendingBatch {
  return {
    terminalAppend: [],
    streamDeltas: [],
    graphNodes: [],
    graphEdges: [],
    telemetry: null,
    codeStream: null,
  };
}

function appendImmutableTerminal(
  prev: TerminalLine[],
  deltas: { tag: string; lineType: TerminalLine["type"]; text: string }[],
  direct: TerminalLine[]
): { next: TerminalLine[]; dropped: number } {
  let next = prev.slice();
  for (const d of deltas) {
    if (d.tag === "__THOUGHT__") {
      const last = next[next.length - 1];
      if (last && last.type === "info" && last.text.includes("Initializing AI reasoning step")) {
        next[next.length - 1] = { ...last, type: "step", text: last.text + "\n" + d.text };
      } else if (last && last.type === "step") {
        next[next.length - 1] = { ...last, text: last.text + d.text };
      } else {
        next.push({ text: "Thinking: " + d.text, type: "step", delay: 0 });
      }
      continue;
    }
    const last = next[next.length - 1];
    if (last && last.type === d.lineType && last.text.startsWith(d.tag)) {
      next[next.length - 1] = { ...last, text: last.text + d.text };
    } else {
      next.push({ text: `${d.tag} ${d.text}`, type: d.lineType, delay: 0 });
    }
  }
  if (direct.length > 0) next = next.concat(direct);
  if (next.length > MAX_TERMINAL_LINES) {
    const excess = next.length - MAX_TERMINAL_LINES;
    return { next: next.slice(excess), dropped: excess };
  }
  return { next, dropped: 0 };
}

export function useAgentSocket(
  goal: string,
  inputText = "",
  mode: RunMode = "multi",
  acceptance: string[] = []
): AgentState {
  const [runId, setRunId] = useState(0);
  const [terminalLines, setTerminalLines] = useState<TerminalLine[]>([]);
  const [droppedTerminalCount, setDroppedTerminalCount] = useState(0);
  const [codeLines, setCodeLines] = useState<CodeLine[]>([]);
  const [phase, setPhase] = useState<AgentPhase>("idle");
  const [finalReport, setFinalReport] = useState("");
  const [generatedCode, setGeneratedCode] = useState<Record<string, string>>({});
  const [outputArtifacts, setOutputArtifacts] = useState<Record<string, unknown>>({});
  const [error, setError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<MultiAgentMetrics>(EMPTY_METRICS);
  const [verification, setVerification] = useState<VerificationStatus>("unverified");
  const [provenance, setProvenance] = useState<ProvenanceKind>("live");
  const [verificationReport, setVerificationReport] = useState<VerificationReportFE | null>(null);

  const [graphNodes, setGraphNodes] = useState<GraphNode[]>([]);
  const [graphEdges, setGraphEdges] = useState<GraphEdgeFE[]>([]);
  const [telemetry, setTelemetry] = useState<TelemetryUpdate | null>(null);
  const [criticVerdicts, setCriticVerdicts] = useState<CriticVerdict[]>([]);
  const [retryStrategies, setRetryStrategies] = useState<RetryStrategyEvent[]>([]);
  const [memoryActivity, setMemoryActivity] = useState<MemoryActivity[]>([]);
  const [pendingReview, setPendingReview] = useState<NeedsHumanReview | null>(null);
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [liveCodeStream, setLiveCodeStream] = useState<string>("");

  const actionBuffer = useRef("");
  const streamCodeBuffer = useRef("");
  const streamCall = useRef("");
  const wsRef = useRef<WebSocket | null>(null);
  const activeSocketSeqRef = useRef(0);
  const batchRef = useRef<PendingBatch>(makeEmptyBatch());
  const flushTimerRef = useRef<number | null>(null);

  const cancelScheduledFlush = useCallback(() => {
    if (flushTimerRef.current !== null) {
      if (typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(flushTimerRef.current);
      } else {
        clearTimeout(flushTimerRef.current);
      }
      flushTimerRef.current = null;
    }
  }, []);

  const flushBatch = useCallback(() => {
    flushTimerRef.current = null;
    const b = batchRef.current;
    if (
      b.terminalAppend.length === 0 &&
      b.streamDeltas.length === 0 &&
      b.graphNodes.length === 0 &&
      b.graphEdges.length === 0 &&
      b.telemetry === null &&
      b.codeStream === null
    ) {
      return;
    }
    batchRef.current = makeEmptyBatch();

    if (b.streamDeltas.length > 0 || b.terminalAppend.length > 0) {
      let droppedNow = 0;
      setTerminalLines((prev) => {
        const res = appendImmutableTerminal(prev, b.streamDeltas, b.terminalAppend);
        droppedNow = res.dropped;
        return res.next;
      });
      if (droppedNow > 0) {
        setDroppedTerminalCount((c) => c + droppedNow);
      }
    }

    if (b.graphNodes.length > 0) {
      setGraphNodes((prev) => {
        const next = prev.slice();
        for (const msg of b.graphNodes) {
          const idx = next.findIndex((n) => n.id === msg.id);
          if (idx === -1) {
            next.push({
              id: msg.id,
              label: msg.label ?? msg.id,
              agent: msg.agent ?? "agent",
              status: (msg.status as GraphNode["status"]) ?? "active",
              parent: msg.parent,
              meta: msg.meta,
              ts: msg.ts,
            });
          } else {
            const cur = next[idx];
            next[idx] = {
              ...cur,
              ...msg,
              label: msg.label ?? cur.label,
              agent: msg.agent ?? cur.agent,
              status: (msg.status as GraphNode["status"]) ?? cur.status,
              meta: msg.meta ?? cur.meta,
            };
          }
        }
        return next.length > MAX_GRAPH_NODES ? next.slice(next.length - MAX_GRAPH_NODES) : next;
      });
    }

    if (b.graphEdges.length > 0) {
      setGraphEdges((prev) => {
        const seen = new Set(prev.map((e) => e.id));
        const next = prev.slice();
        for (const e of b.graphEdges) {
          if (!seen.has(e.id)) {
            seen.add(e.id);
            next.push(e);
          }
        }
        return next.length > MAX_GRAPH_EDGES ? next.slice(next.length - MAX_GRAPH_EDGES) : next;
      });
    }

    if (b.telemetry !== null) {
      const tt = b.telemetry;
      setTelemetry(tt);
      setMetrics((m) => ({
        ...m,
        tokensTotal: tt.total_tokens,
        costTotalUsd: tt.total_cost_usd,
        calls: tt.calls,
        budgetRemainingUsd: tt.budget_remaining_usd,
      }));
    }

    if (b.codeStream !== null) {
      setLiveCodeStream(b.codeStream);
    }
  }, []);

  const scheduleFlush = useCallback(() => {
    if (flushTimerRef.current !== null) return;
    if (typeof requestAnimationFrame === "function") {
      flushTimerRef.current = requestAnimationFrame(() => flushBatch());
    } else {
      flushTimerRef.current = window.setTimeout(() => flushBatch(), 16);
    }
  }, [flushBatch]);

  const handleMessage = useCallback(
    (msg: any) => {
      const type = msg.type as string;
      const b = batchRef.current;

      switch (type) {
        case "terminal_line":
          b.terminalAppend.push({
            text: msg.text ?? "",
            type: (msg.line_type as TerminalLine["type"]) || "info",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "stream_thought":
          b.streamDeltas.push({
            tag: "__THOUGHT__",
            lineType: "step",
            text: msg.token || "",
          });
          scheduleFlush();
          break;

        case "agent_stream": {
          const token = msg.token || "";
          const kind = msg.kind || "thought";
          const call = String(msg.call_id || "");
          if (call && call !== streamCall.current) {
            streamCodeBuffer.current = "";
            streamCall.current = call;
            b.codeStream = "";
          }
          const lineType: TerminalLine["type"] = kind === "action" ? "action" : "step";
          b.streamDeltas.push({
            tag: `[${msg.agent || "agent"}] (${kind})${call ? " " + call : ""}`,
            lineType,
            text: token,
          });
          if (kind === "action") {
            streamCodeBuffer.current += token;
            if (streamCodeBuffer.current.length > 64_000) {
              streamCodeBuffer.current = streamCodeBuffer.current.slice(-32_000);
            }
            if (streamCodeBuffer.current.includes("```")) {
              const codeMatch = streamCodeBuffer.current.match(/```python\n([\s\S]*?)```/);
              if (codeMatch) b.codeStream = codeMatch[1];
            }
          }
          scheduleFlush();
          break;
        }

        case "stream_action": {
          actionBuffer.current += msg.token || "";
          if (actionBuffer.current.length > 64_000) {
            actionBuffer.current = actionBuffer.current.slice(-32_000);
          }
          const match = actionBuffer.current.match(/"content"\s*:\s*"(.*)/s);
          if (match) {
            const raw = match[1]
              .replace(/\\n/g, "\n")
              .replace(/\\"/g, '"')
              .replace(/\\\\/g, "\\");
            b.codeStream = raw;
            scheduleFlush();
          }
          break;
        }

        case "code_update":
        case "code_written": {
          flushBatch();
          if (type === "code_written") setError(null);
          actionBuffer.current = "";
          streamCodeBuffer.current = "";
          const path = msg.path || "unknown";
          const content: string = msg.content || "";
          setCodeLines([
            { text: `# ${path}`, type: "comment", delay: 0 },
            ...content.split("\n").map((line: string) => ({
              text: line,
              type: (line.trim().startsWith("#") ? "comment" : "code") as CodeLine["type"],
              delay: 0,
            })),
            { text: "", type: "blank" as const, delay: 0 },
          ]);
          setLiveCodeStream("");
          break;
        }

        case "agent_started":
          b.terminalAppend.push({
            text: `▶ ${msg.agent || "agent"}: ${msg.label || ""}`,
            type: "step",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "agent_finished":
          b.terminalAppend.push({
            text: `✓ ${msg.agent || "agent"}: ${msg.status || "ok"}`,
            type: msg.status === "ok" || msg.status === "success" ? "success" : "error",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "graph_node":
          b.graphNodes.push(msg);
          if (msg.parent) {
            b.graphEdges.push({
              id: `${msg.parent}->${msg.id}`,
              source: msg.parent,
              target: msg.id,
              animated: msg.status === "active",
            });
          }
          scheduleFlush();
          break;

        case "graph_edge":
          b.graphEdges.push({
            id: msg.id,
            source: msg.source,
            target: msg.target,
            animated: msg.animated,
          });
          scheduleFlush();
          break;

        case "critic_verdict": {
          const v: CriticVerdict = {
            filename: msg.filename,
            passes: msg.passes,
            verdict: msg.verdict,
            scores: msg.scores,
            issues: msg.issues || [],
            fix_suggestions: msg.fix_suggestions || [],
          };
          setCriticVerdicts((prev) => [...prev, v]);
          b.terminalAppend.push({
            text: `[CRITIC] ${v.verdict} — score: ${v.scores?.total ?? 0}/100`,
            type: v.passes ? "success" : "error",
            delay: 0,
          });
          scheduleFlush();
          break;
        }

        case "code_executed": {
          if (msg.ok) {
            b.terminalAppend.push({
              text: `[EXEC ✓] ${msg.filename} exit=${msg.exit_code}`,
              type: "success",
              delay: 0,
            });
          } else {
            b.terminalAppend.push({
              text: `[EXEC ✗] ${msg.filename}: ${msg.error_type || "failure"}\n${(
                msg.details || JSON.stringify(msg.parsed_traceback || {})
              ).slice(0, 400)}`,
              type: "error",
              delay: 0,
            });
          }
          if (msg.stdout) {
            b.terminalAppend.push({
              text: `[stdout]\n${String(msg.stdout).slice(0, 600)}`,
              type: "success",
              delay: 0,
            });
          }
          if (msg.stderr) {
            b.terminalAppend.push({
              text: `[stderr]\n${String(msg.stderr).slice(0, 600)}`,
              type: "error",
              delay: 0,
            });
          }
          scheduleFlush();
          break;
        }

        case "retry_strategy": {
          const r: RetryStrategyEvent = {
            subtask_id: msg.subtask_id,
            category: msg.category,
            exception: msg.exception,
            strategy: msg.strategy,
            attempt: msg.attempt,
            wait_seconds: msg.wait_seconds,
            guidance: msg.guidance,
          };
          setRetryStrategies((prev) => [...prev, r]);
          b.terminalAppend.push({
            text: `[RETRY] ${r.subtask_id} — ${r.strategy} (attempt ${r.attempt}, ${r.category})\nguidance: ${r.guidance.slice(0, 240)}`,
            type: "recovery",
            delay: 0,
          });
          scheduleFlush();
          break;
        }

        case "memory_recall":
          setMemoryActivity((prev) => [...prev, { kind: "solved", query: msg.query, n: msg.n }]);
          b.terminalAppend.push({
            text: `[MEMORY] RAG recall (${msg.n} entries): ${(msg.query || "").slice(0, 80)}`,
            type: "success",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "memory_stored":
          setMemoryActivity((prev) => [
            ...prev,
            { kind: msg.kind, subtask_id: msg.subtask_id, filename: msg.filename },
          ]);
          break;

        case "needs_human_review":
          flushBatch();
          setPendingReview({
            escalation_id: msg.escalation_id,
            subtask_id: msg.subtask_id,
            question: msg.question,
            confidence: msg.confidence,
            context_summary: msg.context_summary || {},
            timeout_seconds: msg.timeout_seconds,
          });
          break;

        case "resume_from_human":
          setPendingReview(null);
          b.terminalAppend.push({
            text: `[HUMAN ✉] ${msg.subtask_id}: ${msg.answer}`,
            type: "success",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "telemetry_update":
          b.telemetry = {
            total_input_tokens: msg.total_input_tokens || 0,
            total_output_tokens: msg.total_output_tokens || 0,
            total_tokens: msg.total_tokens || 0,
            total_cost_usd: msg.total_cost_usd || 0,
            per_agent: msg.per_agent || {},
            budget_remaining_tokens: msg.budget_remaining_tokens ?? null,
            budget_remaining_usd: msg.budget_remaining_usd ?? null,
            budget_exhausted: !!msg.budget_exhausted,
            budget_reason: msg.budget_reason || "",
            calls: msg.calls || 0,
          };
          scheduleFlush();
          break;

        case "step_recorded":
        case "correction_applied":
          b.terminalAppend.push({
            text: `[${type}] step recorded`,
            type: "recovery",
            delay: 0,
          });
          scheduleFlush();
          break;

        case "completed": {
          // Always flush pending stream fragments synchronously before sealing report!
          flushBatch();
          const r = msg.result || {};
          const genCode: Record<string, string> =
            r.generated_code && typeof r.generated_code === "object" ? r.generated_code : {};
          const outArts: Record<string, unknown> =
            r.output_artifacts && typeof r.output_artifacts === "object" ? r.output_artifacts : {};

          setGeneratedCode(genCode);
          setOutputArtifacts(outArts);
          setMetrics((m) => ({
            ...m,
            steps: r.steps_taken ?? m.steps,
            selfCorrections: r.self_corrections ?? m.selfCorrections,
            providerSwitches: r.metrics?.provider_switches ?? m.providerSwitches,
            subtasksResolved: (r.subtasks || []).filter((s: any) => s.resolved).length ?? 0,
            subtasksTotal: (r.subtasks || []).length ?? 0,
            elapsedSeconds: r.metrics?.elapsed_seconds ?? 0,
            memoryEntries: r.metrics?.memory_entries ?? 0,
            tokensTotal: r.metrics?.tokens_total ?? m.tokensTotal,
            costTotalUsd: r.metrics?.cost_total_usd ?? m.costTotalUsd,
            calls: r.metrics?.calls ?? m.calls,
            budgetRemainingUsd: r.metrics?.budget_remaining_usd ?? m.budgetRemainingUsd,
          }));

          const vStatus: VerificationStatus = r.verification || "unverified";
          const pKind: ProvenanceKind =
            r.provenance || (r.schema_version === 1 ? "live" : "legacy");
          const vReport: VerificationReportFE | null = r.verification_report || null;
          setVerification(vStatus);
          setProvenance(pKind);
          setVerificationReport(vReport);

          // Store report summary cleanly without duplicating generated_code blocks (T52).
          let finalOut: string =
            r.final_output && typeof r.final_output === "string" ? r.final_output : "Run complete.";
          finalOut += `\n\nVerification: ${vStatus} | Provenance: ${pKind}`;
          if (vReport?.checks?.length) {
            const failed = vReport.checks.filter((c) => c.status === "failed");
            if (failed.length > 0) {
              finalOut +=
                "\nFailed Assertions:\n" +
                failed
                  .map((c) => `- ${c.name}: expected ${c.expected}, observed ${c.observed} (${c.reason})`)
                  .join("\n");
            }
          }
          setFinalReport(finalOut);

          const ok = r.status === "succeeded" || (!r.status && r.success === true);
          setPhase(ok ? "done" : "error");
          setError(ok ? null : r.reason || r.status || "Run failed");
          setPendingReview(null);
          setStartedAt(null);
          break;
        }

        case "error":
          flushBatch();
          setError(msg.message || "Unknown error");
          setPhase("error");
          setStartedAt(null);
          break;
      }
    },
    [flushBatch, scheduleFlush]
  );

  useEffect(() => {
    if (!goal) return;

    const mySeq = ++activeSocketSeqRef.current;
    cancelScheduledFlush();
    batchRef.current = makeEmptyBatch();

    setTerminalLines([]);
    setDroppedTerminalCount(0);
    setCodeLines([]);
    setPhase("running");
    setFinalReport("");
    setGeneratedCode({});
    setOutputArtifacts({});
    setError(null);
    setMetrics(EMPTY_METRICS);
    setGraphNodes([]);
    setGraphEdges([]);
    setTelemetry(null);
    setCriticVerdicts([]);
    setRetryStrategies([]);
    setMemoryActivity([]);
    setPendingReview(null);
    setStartedAt(Date.now());
    setLiveCodeStream("");
    setVerification("unverified");
    setProvenance("live");
    setVerificationReport(null);
    actionBuffer.current = "";
    streamCodeBuffer.current = "";

    let cancelled = false;
    let completed = false;
    let ws: WebSocket | null = null;

    const connectionFailed = () => {
      if (cancelled || completed || mySeq !== activeSocketSeqRef.current) return;
      completed = true;
      flushBatch();
      setError("Connection lost. The run did not complete. Retry explicitly.");
      setPhase("error");
      setStartedAt(null);
    };

    try {
      ws = new WebSocket(buildWsRunUrl(), socketProtocols());
      wsRef.current = ws;

      ws.onopen = () => {
        if (cancelled || mySeq !== activeSocketSeqRef.current) {
          ws?.close();
          return;
        }
        ws?.send(
          JSON.stringify({
            type: "start",
            goal,
            input: inputText,
            mode,
            acceptance,
          })
        );
      };

      ws.onmessage = (event) => {
        if (cancelled || completed || mySeq !== activeSocketSeqRef.current) return;
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "completed") completed = true;
          handleMessage(msg);
        } catch {
          // ignore malformed messages
        }
      };

      ws.onerror = () => {
        if (cancelled || mySeq !== activeSocketSeqRef.current) return;
        ws?.close();
        connectionFailed();
      };

      ws.onclose = connectionFailed;
    } catch {
      if (!cancelled && mySeq === activeSocketSeqRef.current) connectionFailed();
    }

    return () => {
      cancelled = true;
      cancelScheduledFlush();
      if (ws?.readyState === WebSocket.OPEN && !completed) {
        ws.send(JSON.stringify({ type: "cancel" }));
      }
      ws?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [goal, inputText, runId, mode]);

  const triggerRun = useCallback(() => setRunId((n) => n + 1), []);

  const cancelRun = useCallback(() => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "cancel" }));
    }
    flushBatch();
    setPhase("error");
    setError("cancelled");
    setStartedAt(null);
  }, [flushBatch]);

  const sendEscalationAnswer = useCallback((escalation_id: string, answer: string) => {
    wsRef.current?.send(JSON.stringify({ type: "escalation_answer", escalation_id, answer }));
    setPendingReview(null);
  }, []);

  const dismissReview = useCallback(() => {
    if (pendingReview) {
      wsRef.current?.send(
        JSON.stringify({ type: "escalation_dismiss", escalation_id: pendingReview.escalation_id })
      );
    }
    setPendingReview(null);
  }, [pendingReview]);

  return {
    terminalLines,
    droppedTerminalCount,
    codeLines,
    phase,
    finalReport,
    generatedCode,
    outputArtifacts,
    error,
    metrics,
    verification,
    provenance,
    verificationReport,
    graphNodes,
    graphEdges,
    telemetry,
    criticVerdicts,
    retryStrategies,
    memoryActivity,
    pendingReview,
    liveCodeStream,
    triggerRun,
    cancelRun,
    sendEscalationAnswer,
    dismissReview,
    wsRef,
    startedAt,
  };
}
