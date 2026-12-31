import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  getEvaluationDetails,
  getEvaluationStatus,
  listEvaluations,
  runEvaluation,
} from "../services/evalApi";

export const EvaluationLab: React.FC<{ onExit?: () => void }> = ({ onExit }) => {
  const [reports, setReports] = useState<any[]>([]);
  const [selectedReport, setSelectedReport] = useState<any | null>(null);
  const [status, setStatus] = useState<any>({ running: false, progress: 0, total: 0 });
  const [customText, setCustomText] = useState("");
  const [inputType, setInputType] = useState<"default" | "text" | "file">("default");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [finishedRun, setFinishedRun] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const prevRunningRef = useRef(false);
  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const timerRef = useRef<number | null>(null);

  const fetchReports = useCallback(async () => {
    try {
      const data = await listEvaluations();
      if (mountedRef.current && Array.isArray(data)) {
        setReports(data);
      }
    } catch (e) {
      if (mountedRef.current) {
        setErrorMsg(e instanceof Error ? e.message : "Failed to load evaluation reports");
      }
    }
  }, []);

  const schedulePoll = useCallback((runningNow: boolean) => {
    if (!mountedRef.current) return;
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    // Back off to 6s when idle; poll every 2s only when actively running (T54).
    const delayMs = runningNow ? 2000 : 6000;
    timerRef.current = window.setTimeout(() => {
      void pollStatus();
    }, delayMs);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const pollStatus = useCallback(async () => {
    if (!mountedRef.current || inFlightRef.current) return;
    inFlightRef.current = true;
    let runningNow = false;
    try {
      const data = await getEvaluationStatus();
      if (!mountedRef.current) return;
      runningNow = Boolean(data?.running);
      setStatus(data || { running: false, progress: 0, total: 0 });
      if (!runningNow && prevRunningRef.current) {
        const failure = data?.error || data?.last_result?.error;
        if (failure || data?.status === "failed" || data?.status === "interrupted") {
          setErrorMsg(`Evaluation failed: ${String(failure || data.status)}`);
        } else if (data?.status === "cancelled") {
          setErrorMsg("Evaluation cancelled");
        } else {
          const updated = await listEvaluations();
          if (mountedRef.current && Array.isArray(updated)) {
            setReports(updated);
            if (updated.length > 0) setFinishedRun(updated[0].run_name);
          }
        }
      }
      prevRunningRef.current = runningNow;
    } catch (e) {
      if (mountedRef.current) {
        setErrorMsg(e instanceof Error ? e.message : "Status poll failed");
      }
    } finally {
      inFlightRef.current = false;
      schedulePoll(runningNow);
    }
  }, [schedulePoll]);

  useEffect(() => {
    mountedRef.current = true;
    void fetchReports();
    void pollStatus();
    return () => {
      mountedRef.current = false;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [fetchReports, pollStatus]);

  const handleRun = async () => {
    setErrorMsg(null);
    try {
      let customGoals = null;
      if (inputType === "file" && fileInputRef.current?.files?.length) {
        const text = await fileInputRef.current.files[0].text();
        customGoals = JSON.parse(text);
      } else if (inputType === "text" && customText.trim()) {
        const trimmed = customText.trim();
        if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
          try {
            const parsed = JSON.parse(trimmed);
            customGoals = Array.isArray(parsed) ? parsed : [parsed];
          } catch {
            customGoals = trimmed
              .split("\n")
              .filter((l) => l.trim().length > 0)
              .map((line, idx) => ({ id: `custom_goal_${idx + 1}`, spec: line.trim(), input: "" }));
          }
        } else {
          customGoals = trimmed
            .split("\n")
            .filter((l) => l.trim().length > 0)
            .map((line, idx) => ({ id: `custom_goal_${idx + 1}`, spec: line.trim(), input: "" }));
        }
      }

      await runEvaluation(customGoals);
      if (!mountedRef.current) return;
      setFinishedRun(null);
      setCustomText("");
      if (fileInputRef.current) fileInputRef.current.value = "";
      void pollStatus();
    } catch (e) {
      if (mountedRef.current) {
        setErrorMsg(
          e instanceof Error ? `Start rejected: ${e.message}` : "Failed to start evaluation"
        );
      }
    }
  };

  const handleSelectReport = async (runName: string) => {
    setErrorMsg(null);
    try {
      const details = await getEvaluationDetails(runName);
      if (!mountedRef.current) return;
      setSelectedReport(details);
      setFinishedRun(null);
    } catch (e) {
      if (mountedRef.current) {
        setErrorMsg(e instanceof Error ? e.message : "Failed to load report details");
      }
    }
  };

  const handleDownloadReport = () => {
    if (!selectedReport) return;
    const base = selectedReport.metrics_baseline || {};
    const sc = selectedReport.metrics_with_self_correction || {};
    const lines = [
      "# Sentinel AI — Evaluation Report",
      `**Run:** ${selectedReport.run_name}`,
      `**Total Goals:** ${selectedReport.total_goals ?? 0}`,
      `SC ON Verified: ${sc.verified_count ?? 0}/${sc.assigned_count ?? 0}`,
      `Baseline Verified: ${base.verified_count ?? 0}/${base.assigned_count ?? 0}`,
      "",
      "```json",
      JSON.stringify(selectedReport, null, 2),
      "```",
    ];
    const blob = new Blob([lines.join("\n")], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${selectedReport.run_name}_performance_analysis.txt`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="eval-lab w-full max-w-6xl mx-auto p-4 sm:p-6">
      <div className="eval-header flex flex-wrap items-center justify-between gap-3 mb-4">
        <h2 className="text-xl font-bold">Evaluation Lab</h2>
        <div className="flex flex-wrap items-center gap-3">
          {onExit && (
            <button type="button" className="back-3d-btn" onClick={onExit}>
              &larr; Exit Lab
            </button>
          )}
          {status.running && (
            <div className="progress-bar min-w-[200px]">
              <div
                className="progress-fill"
                style={{
                  width: `${status.total ? (status.progress / status.total) * 100 : 0}%`,
                }}
              />
              <span>
                Running: {status.current_goal} ({status.progress}/{status.total})
              </span>
            </div>
          )}
        </div>
      </div>

      {errorMsg && (
        <div
          role="alert"
          className="mb-4 px-4 py-2 rounded border border-red-500/40 bg-red-900/30 text-red-200 text-sm flex items-center justify-between gap-2"
        >
          <span>{errorMsg}</span>
          <button type="button" onClick={() => setErrorMsg(null)} className="text-xs underline">
            Dismiss
          </button>
        </div>
      )}

      {reports.length > 0 && !selectedReport && (
        <div className="mb-6 flex flex-wrap gap-2">
          {reports.slice(0, 8).map((r: any) => (
            <button
              type="button"
              key={r.run_name}
              onClick={() => void handleSelectReport(r.run_name)}
              className="px-3 py-1.5 rounded border border-white/15 text-xs hover:bg-white/5 cursor-pointer"
            >
              {r.run_name} {r.provenance === "simulated" ? "(Simulated)" : ""}
            </button>
          ))}
        </div>
      )}

      <div className="eval-content">
        <div className="eval-main">
          {selectedReport ? (
            <div className="report-details space-y-4">
              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={() => {
                    setSelectedReport(null);
                    setFinishedRun(null);
                  }}
                  className="px-3 py-1.5 rounded border border-white/20 text-xs cursor-pointer"
                >
                  &larr; Back to Evaluation Lab
                </button>
                <h3 className="m-0 font-semibold">
                  Evaluation Report: {selectedReport.run_name}
                  {selectedReport.provenance === "simulated" ? " (Simulated)" : ""}
                </h3>
                <button
                  type="button"
                  onClick={handleDownloadReport}
                  className="ml-auto px-3 py-1.5 rounded bg-blue-600 text-white text-xs font-semibold cursor-pointer"
                >
                  Download Report
                </button>
              </div>

              <div className="metrics-grid grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="metric-card">
                  <h4>Self-Correction Enabled (Agent)</h4>
                  <p>
                    Verified:{" "}
                    {selectedReport.metrics_with_self_correction?.verified_count ?? 0}/
                    {selectedReport.metrics_with_self_correction?.assigned_count ??
                      selectedReport.total_goals ??
                      0}{" "}
                    (
                    {((selectedReport.metrics_with_self_correction?.completion_rate ?? 0) * 100).toFixed(
                      0
                    )}
                    %)
                  </p>
                  <p>
                    Avg Steps:{" "}
                    {(selectedReport.metrics_with_self_correction?.avg_steps ?? 0).toFixed(1)} |
                    Self Corrections:{" "}
                    {selectedReport.metrics_with_self_correction?.total_self_corrections ?? 0}
                  </p>
                  <p>
                    Elapsed:{" "}
                    {(
                      selectedReport.metrics_with_self_correction?.total_elapsed_seconds ?? 0
                    ).toFixed(2)}
                    s | Cost:{" "}
                    {selectedReport.metrics_with_self_correction?.has_unknown_cost
                      ? "unknown"
                      : `$${Number(
                          selectedReport.metrics_with_self_correction?.cost_total_usd ?? 0
                        ).toFixed(4)}`}
                  </p>
                </div>
                <div className="metric-card baseline">
                  <h4>No Self-Correction (Baseline)</h4>
                  <p>
                    Verified: {selectedReport.metrics_baseline?.verified_count ?? 0}/
                    {selectedReport.metrics_baseline?.assigned_count ??
                      selectedReport.total_goals ??
                      0}{" "}
                    ({((selectedReport.metrics_baseline?.completion_rate ?? 0) * 100).toFixed(0)}%)
                  </p>
                  <p>
                    Avg Steps: {(selectedReport.metrics_baseline?.avg_steps ?? 0).toFixed(1)} | Self
                    Corrections: {selectedReport.metrics_baseline?.total_self_corrections ?? 0}
                  </p>
                  <p>
                    Elapsed:{" "}
                    {(selectedReport.metrics_baseline?.total_elapsed_seconds ?? 0).toFixed(2)}s |
                    Cost:{" "}
                    {selectedReport.metrics_baseline?.has_unknown_cost
                      ? "unknown"
                      : `$${Number(selectedReport.metrics_baseline?.cost_total_usd ?? 0).toFixed(
                          4
                        )}`}
                  </p>
                </div>
              </div>

              <h4>Detailed Runs</h4>
              <div className="runs-list space-y-3">
                {selectedReport.detailed_runs?.map((run: any, i: number) => (
                  <div key={i} className={`run-card ${run.success ? "success" : "fail"}`}>
                    <h5>
                      {run.goal_id} - {run.self_correction_enabled ? "Agent (SC)" : "Baseline"}
                    </h5>
                    <p>
                      <strong>Goal:</strong> {run.spec}
                    </p>
                    <p>
                      <strong>Status:</strong> {run.status || "historical"} · Verification:{" "}
                      {run.verification || "unverified"}
                      {run.provenance === "simulated"
                        ? " (Simulated)"
                        : run.provenance === "legacy" ||
                            (!run.schema_version && !run.acceptance_digest)
                          ? " (Historical · unverified)"
                          : ""}
                    </p>
                    <p>
                      <strong>Steps:</strong> {run.steps} | <strong>Corrections:</strong>{" "}
                      {run.self_corrections}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          ) : finishedRun ? (
            <div className="eval-setup flex flex-col gap-5 max-w-xl mx-auto mt-16 text-center">
              <h3 className="text-xl text-green-500 m-0">Evaluation test is completed</h3>
              <div>
                <button
                  type="button"
                  onClick={() => void handleSelectReport(finishedRun)}
                  className="px-6 py-3 rounded bg-green-500 text-black font-bold cursor-pointer"
                >
                  Show Result
                </button>
              </div>
            </div>
          ) : (
            <div className="eval-setup flex flex-col gap-5 max-w-xl mx-auto mt-10">
              <h3 className="text-xl text-green-500 m-0">Start a New Evaluation</h3>

              <div className="flex flex-wrap gap-2 pb-2 border-b border-white/10">
                <button type="button" onClick={() => setInputType("default")}>
                  Default Suite
                </button>
                <button type="button" onClick={() => setInputType("text")}>
                  Paste Text
                </button>
                <button type="button" onClick={() => setInputType("file")}>
                  Upload JSON
                </button>
              </div>

              <div className="min-h-[120px]">
                {inputType === "default" && (
                  <p className="text-sm text-white/70">
                    Run the registered benchmark suite with paired self-correction ON vs OFF arms.
                  </p>
                )}
                {inputType === "text" && (
                  <textarea
                    placeholder="Paste a list of goals here (one per line) to evaluate..."
                    value={customText}
                    onChange={(e) => setCustomText(e.target.value)}
                    className="w-full min-h-[120px] p-3 rounded bg-white/5 text-white border border-white/20"
                  />
                )}
                {inputType === "file" && (
                  <input type="file" accept=".json" ref={fileInputRef} title="Upload custom goals" />
                )}
              </div>

              <div className="flex justify-end">
                {status.running ? (
                  <span className="text-green-500 font-bold">Running...</span>
                ) : (
                  <button type="button" onClick={() => void handleRun()} className="run-eval-btn">
                    Run Suite
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
