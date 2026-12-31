import React, { Suspense, useCallback, useState } from "react";
import { GlassIntro } from "./components/GlassIntro";
import { HeroSection } from "./components/HeroSection";
import { useAgentSocket } from "./hooks/useAgentSocket";
import { getSimulatedResult } from "./services/agentBridge";

const AgentWorkspace = React.lazy(() =>
  import("./components/AgentWorkspace").then((m) => ({ default: m.AgentWorkspace }))
);
const EvaluationLab = React.lazy(() =>
  import("./components/EvaluationLab").then((m) => ({ default: m.EvaluationLab }))
);

type AppPhase = "INTRO" | "MAIN" | "WORKSPACE";

const App: React.FC = () => {
  const [phase, setPhase] = useState<AppPhase>("INTRO");
  const [activeGoal, setActiveGoal] = useState("");
  const [inputText, setInputText] = useState("");
  const [showEvalLab, setShowEvalLab] = useState(false);
  const [showDemo, setShowDemo] = useState(false);

  // Never tie activeGoal to tab toggles so switching to Evaluation Lab never restarts the old run.
  const agentState = useAgentSocket(activeGoal, inputText);

  const handleIntroStart = useCallback(() => {
    setPhase("MAIN");
  }, []);

  const handleStartProcess = useCallback((userGoal: string, input: string) => {
    setActiveGoal(userGoal);
    setInputText(input);
    setPhase("WORKSPACE");
  }, []);

  if (showDemo) {
    return (
      <main className="p-8 text-[hsl(var(--foreground))]">
        <h1>Simulated demo — no agent execution</h1>
        <p>This example uses fixed sample data.</p>
        <pre>{Object.values(getSimulatedResult("Demo").generated_code).join("\n")}</pre>
        <button
          type="button"
          onClick={() => {
            setShowDemo(false);
            setPhase("MAIN");
          }}
        >
          Close demo
        </button>
      </main>
    );
  }

  return (
    <div className="min-h-screen" style={{ background: "hsl(var(--hero-bg))", position: "relative" }}>
      {phase !== "INTRO" && !showEvalLab && (
        <button
          type="button"
          onClick={() => setShowEvalLab(true)}
          style={{
            position: "absolute",
            top: "20px",
            right: "20px",
            zIndex: 100,
            padding: "10px 20px",
            background: "transparent",
            color: "white",
            borderRadius: "8px",
            border: "1px solid rgba(255,255,255,0.3)",
            cursor: "pointer",
            fontWeight: "bold",
            backdropFilter: "blur(10px)",
          }}
        >
          Evaluation Lab
        </button>
      )}

      {showEvalLab ? (
        <div
          className="min-h-screen"
          style={{ background: "hsl(var(--hero-bg))", overflow: "auto", position: "relative" }}
        >
          <Suspense fallback={<div className="p-8 text-sm">Loading Evaluation Lab...</div>}>
            <EvaluationLab onExit={() => setShowEvalLab(false)} />
          </Suspense>
        </div>
      ) : (
        <>
          {phase === "MAIN" && (
            <button type="button" onClick={() => setShowDemo(true)}>
              View simulated demo
            </button>
          )}
          {phase === "WORKSPACE" && agentState.phase === "error" && (
            <div role="alert" className="p-4 flex flex-wrap gap-3 items-center">
              <p>{agentState.error}</p>
              <button type="button" onClick={agentState.triggerRun}>
                Retry run
              </button>
              <button type="button" onClick={() => setPhase("MAIN")}>
                Back to task
              </button>
            </div>
          )}
          {phase === "INTRO" && <GlassIntro onStart={handleIntroStart} />}
          {phase === "MAIN" && <HeroSection onStartProcess={handleStartProcess} />}
          {phase === "WORKSPACE" && (
            <Suspense fallback={<div className="p-8 text-sm">Loading Workspace...</div>}>
              <AgentWorkspace
                goal={activeGoal}
                inputText={inputText}
                terminalLines={agentState.terminalLines}
                droppedTerminalCount={agentState.droppedTerminalCount}
                codeLines={agentState.codeLines}
                liveCodeStream={agentState.liveCodeStream}
                phase={agentState.phase}
                finalReport={agentState.finalReport}
                generatedCode={agentState.generatedCode}
                outputArtifacts={agentState.outputArtifacts}
                error={agentState.error}
                metrics={agentState.metrics}
                verification={agentState.verification}
                provenance={agentState.provenance}
                verificationReport={agentState.verificationReport}
                graphNodes={agentState.graphNodes}
                graphEdges={agentState.graphEdges}
                telemetry={agentState.telemetry}
                pendingReview={agentState.pendingReview}
                startedAt={agentState.startedAt}
                onCancelRun={agentState.cancelRun}
                onEscalationAnswer={agentState.sendEscalationAnswer}
                onDismissReview={agentState.dismissReview}
              />
            </Suspense>
          )}
        </>
      )}
    </div>
  );
};

export default App;
