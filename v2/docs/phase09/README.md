# Phase 09 Evidence Report — Improve the Frontend Experience (T50–T54)

## Scope
- **Tasks:** `T50` (unified HTTP + WebSocket transport config `transport.ts`, `/api`/`/health`/`/ws` Vite dev proxy, `cancelRun()`, stale-socket sequence isolation, tab switching without rerunning the old goal), `T51` (animation-frame fragment batching, immutable bounded `terminalLines`/`graphNodes`/`graphEdges` windows, synchronous flush before completion/approval/error, virtualized `TerminalBox` viewport), `T52` (removed duplicate source code from `pipeline.py::_compose_final_output` and `useAgentSocket.ts`, canonical per-file `[data-testid="artifact-code-block"]` rendering with language/nested path metadata and on-demand `Export Text`), `T53` (lazy `AgentWorkspace`/`EvaluationLab`, CSS `GlassIntro`/`TelemetryDashboard`, deferred/optional `@splinetool/react-spline` with reduced-motion/low-power/error boundary, `modulePreload` filtering `< 150 KB` initial JS gzip, blank input allowed, `index.html` + `favicon.svg` fixed), `T54` (idle-backoff non-overlapping Evaluation Lab polling with unmount cleanup, accessible `[role="alert"]` errors, explicit `(Simulated)` / `unknown` cost labels, narrow `375px` responsive layout).
- **Host / Environment:** Windows, isolated `v2/.phase00-clean` (Python 3.12.0), Node v24.16.0 / Vite v8.1.4, Microsoft Edge headless via Playwright. `v1/` untouched (`V1_CHANGED:0`), `HEAD` at `7c3056a2e47bca47585a03a427688f45b174b9cd`.
- **Key Files Added / Modified:**
  - `frontend/src/config/transport.ts`, `frontend/vite.config.ts`, `frontend/src/services/evalApi.ts`, `frontend/src/services/agentBridge.ts` — Unified HTTP/WS resolution (`resolveTransportConfig`, `buildWsRunUrl`, `authHeaders`) and dev proxy + Vite `modulePreload` chunk splitting.
  - `frontend/src/hooks/useAgentSocket.ts` — RequestAnimationFrame fragment batching, immutable bounded windows (`MAX_TERMINAL_LINES=2000`), `activeSocketSeqRef` stale-socket guard, `cancelRun()`, canonical `generatedCode`/`outputArtifacts` state, and `inferLanguageFromPath`.
  - `frontend/src/components/AgentWorkspace.tsx`, `backend/orchestrator/pipeline.py` — Virtualized `TerminalBox` (`ROW_HEIGHT=22`), non-duplicated canonical artifact code blocks in `FinalContent`, `buildReportExportText` download helper, and `Cancel Run` button.
  - `frontend/src/App.tsx`, `frontend/src/components/HeroSection.tsx`, `frontend/src/components/GlassIntro.tsx`, `frontend/src/components/TelemetryDashboard.tsx`, `frontend/src/components/EvaluationLab.tsx`, `frontend/index.html`, `frontend/public/favicon.svg` — Lazy route chunks, deferred/protected 3D Spline, blank-input valid task support, idle-backoff polling, and responsive narrow UI.
  - `frontend/tests/test_phase09_ui.py` — Automated Edge Playwright suite covering `T50`–`T54`.

## Verification Results (Post-Final-Edit)
- **Production Bundle (`npm run build` / `tsc && vite build`):** exited `0` (`built in 1.71s`, saved in [frontend_build.txt](frontend_build.txt)).
  - Initial HTML entry JS + `modulepreload` chunks: **`65,199` gzipped bytes (`~63.7 KiB`, `< 150 KB` target)** — `index` (`9.17 KB`), `rolldown-runtime` (`0.50 KB`), `vendor-react` (`56.34 KB`). `vendor-spline` (`1,462.79 KB` gzip), `vendor-flow` (`48.54 KB` gzip), `vendor-motion` (`40.91 KB` gzip), `AgentWorkspace`, and `EvaluationLab` are excluded from initial preloads.
- **Playwright Edge Suites (`vite` on `127.0.0.1:5175`):**
  - `tests/test_run_lifecycle.py`: exited `0` (`LIFECYCLE_EXIT:0`).
  - `tests/test_phase09_ui.py`: exited `0` (`P9_UI_EXIT:0`) — verified transport resolution, tab switch with zero rerun (`T50`), `10,000` streamed fragments virtualized into **`36` DOM rows** with preserved `needs_human_review` & completion (`T51`), non-duplicated Python + nested `src/lib.rs` blocks (`T52`), `65,199` byte initial gzip & empty-input submit with blocked 3D fallback (`T53`), and `375x812` Evaluation Lab polling backoff, `HTTP 429` inline alert, `(Simulated)` / `Cost: unknown`, and zero orphan timers after unmount (`T54`).
- **Backend Full Offline Pytest + Coverage** (saved in [pytest.txt](pytest.txt)):
  - **`297 passed, 6 skipped in 75.71s`**, **`83%` total coverage** (`8226 stmts, 1374 miss`).
- **Scripted E2E (`HEVA_E2E=1`)** (saved in [e2e_runner.txt](e2e_runner.txt)): `1 passed in 1.46s` (`E2E_EXIT:0`).
- **Lint & Type Checks** (saved in [mypy.txt](mypy.txt)):
  - `python backend/scripts/check_lint_budget.py`: exited `0`, `0` regressions.
  - `ruff check backend/orchestrator/pipeline.py`: `All checks passed!`.
  - `mypy --strict --follow-imports=silent backend/orchestrator/pipeline.py`: `Success: no issues found in 1 source file`.
  - Global `mypy backend`: `1` pre-existing error across `74` checked files (`together_provider.py:16`).

## Remaining Risks & Open Debt
- Backend offline coverage (`83%`) remains below `85%`, `1` pre-existing mypy error remains in `together_provider.py`, and 6 Docker/native-compiler tests remain skipped on Windows — targeted in Phase 10 (`T55`–`T61`).
- `@splinetool/react-spline` chunk itself remains large (`1,462.79 KB` gzip) when dynamically loaded in 3D-enabled mode, mitigated by initial-bundle exclusion, low-power toggle, and `SplineErrorBoundary`.

## Rollback Notes
- All transport, chunk-splitting, and streaming-batch changes are localized to `frontend/` except removing duplicated source text from `pipeline.py::_compose_final_output` (canonical `generated_code` remains unchanged); `useAgentSocket` keeps backward-compatible display for legacy reports lacking `generated_code`.
