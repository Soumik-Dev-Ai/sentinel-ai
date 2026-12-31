> Historical benchmark outcomes and dollar estimates are unverified. See docs/BENCHMARK_REPORT.md.

[Phase 10.5 status](docs/phase10.5/README.md) · [V2 implementation plan](docs/roadmap/plan.md) · [Progress and next tasks](docs/roadmap/todo.md)

<div align="center">

# 🛡️ Sentinel AI 2.0
### Autonomous Self-Correcting Multi-Agent Software Engineering Platform

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.5-3178C6?style=for-the-badge&logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Vite](https://img.shields.io/badge/Vite-5.4-646CFF?style=for-the-badge&logo=vite&logoColor=white)](https://vitejs.dev/)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-3.4-38B2AC?style=for-the-badge&logo=tailwind-css&logoColor=white)](https://tailwindcss.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=for-the-badge)](https://opensource.org/licenses/MIT)

**[Live Web App (Vercel)](https://sentinel-ai-private.vercel.app/)** • **[Backend API & ZeroGPU Space (Hugging Face)](https://soumik041-sentinel-ai.hf.space)** • **[Documentation Index](#-documentation-index)**

<p align="center">
  <em>Sentinel AI is a production-grade, distributed multi-agent system designed to solve complex software engineering challenges. It combines Tree-of-Thought planning, specialized subtask synthesis, LLM-as-a-Judge semantic auditing, sandboxed polyglot compilation/execution (Python, Go, Rust, C, C++, JavaScript), long-term RAG vector memory, and self-healing failure recovery.</em>
</p>

---

</div>

## 📌 Executive Summary

Modern LLMs struggle with multi-step algorithmic problem solving, complex compilation constraints, edge-case validation, and runtime error recovery. **Sentinel AI 2.0** replaces monolithic single-prompt generation with a **decoupled, self-correcting multi-agent architecture** that mirrors real-world software engineering teams:

1. **Strategic Planning:** An Orchestrator evaluates 3 distinct candidate paths with confidence metrics before decomposing a goal.
2. **Context-Aware Synthesis:** Coder queries a persistent Turso (`libSQL`) + FAISS RAG vector store for historical solutions and generates full-file implementations across 6 polyglot languages.
3. **Pre-Execution Guardrails:** A structural AST scanner rejects unsafe system patterns before code touches disk or hardware.
4. **LLM-as-a-Judge Review:** A specialized Critic audits the code against correctness, edge cases, acceptance criteria, and cleanliness (rejecting below score 80).
5. **Sandboxed Polyglot Execution:** Isolated execution engine enforces virtual memory caps, CPU time limits, and compilation toolchains for Python, Go, Rust, C, C++, and Node.js.
6. **Adaptive Recovery:** If a test or compilation fails, the RetryRouter analyzes stderr and mutates repair strategies (syntax patching, algorithmic rewriting, or human escalation).

---

## 🏗️ Architecture & Execution Pipeline

```mermaid
graph TD
    User([User Goal & Context]) --> Orch[1. Orchestrator: Tree-of-Thought]
    
    subgraph Planning Phase
        Orch --> P1[Path P1: Confidence 0.92]
        Orch --> P2[Path P2: Confidence 0.85]
        Orch --> P3[Path P3: Confidence 0.68]
        P1 --> Subtasks[Decomposed Subtask DAG]
    end

    subgraph Synthesis & Memory
        Subtasks --> RAG[(RAG VectorStore: Historical Patterns)]
        RAG --> Coder[2. Coder Agent: Polyglot Synthesis]
    end

    subgraph Verification & Sandbox
        Coder --> AST{AST Guardrails Scanner}
        AST -- Banned Pattern --> RejectAST[Immediate Strategy Mutation]
        AST -- Safe Code --> Critic[3. Critic Agent: LLM-as-a-Judge]
        Critic -- Score < 80 --> RetryCritic[Self-Correction Prompt Loop]
        Critic -- Score >= 80 --> Sandbox[4. Polyglot Sandbox Execution]
    end

    subgraph Self-Healing Loop
        Sandbox -- Exit Code == 0 --> Success([5. Success: Store in RAG & Final Report])
        Sandbox -- Exit Code != 0 --> Router{Adaptive RetryRouter}
        Router -- Syntax Error --> Patch[Strategy: Line Patch]
        Router -- Logic Failure --> Rewrite[Strategy: Full Rewrite]
        Router -- Budget Exhausted --> Human[Human-in-the-Loop Escalation]
        Patch --> Coder
        Rewrite --> Coder
        RetryCritic --> Coder
    end

    style User fill:#1e1e2e,stroke:#89b4fa,stroke-width:2px,color:#cdd6f4
    style Orch fill:#181825,stroke:#b4befe,stroke-width:2px,color:#cdd6f4
    style Coder fill:#181825,stroke:#a6e3a1,stroke-width:2px,color:#cdd6f4
    style Critic fill:#181825,stroke:#fab387,stroke-width:2px,color:#cdd6f4
    style Sandbox fill:#181825,stroke:#89dceb,stroke-width:2px,color:#cdd6f4
    style Success fill:#11111b,stroke:#a6e3a1,stroke-width:3px,color:#a6e3a1
    style Human fill:#311b92,stroke:#f38ba8,stroke-width:2px,color:#f38ba8
```

---

## ⚡ Key Platform Capabilities

<details open>
<summary><b>1. Multi-Language Polyglot Sandboxing</b></summary>
<br>

Sentinel AI 2.0 is not limited to Python. It features native, sandboxed compilation and execution across 6 primary systems and scripting languages:

| Language | Runtime / Compiler | File Extension | Isolation Guardrails |
| :--- | :--- | :---: | :--- |
| **Python** | Python 3.11 / 3.12 | `.py` | AST pre-execution scanner, memory capping |
| **Golang** | Go 1.22+ (`go run` / `go build`) | `.go` | `GOMAXPROCS=1`, `CGO_ENABLED=0`, memory sandbox |
| **Rust** | Rustc / Cargo (`rustc -O`) | `.rs` | Virtual memory limits, subprocess isolation |
| **C** | GCC (`gcc -O2 -Wall -Wextra`) | `.c` | Static bounds checking, heap allocator validation |
| **C++** | G++ (`g++ -O2 -std=c++20`) | `.cpp` | Virtual memory sandbox, wall-clock timeout |
| **JavaScript** | Node.js v20+ / v24+ | `.js` | Isolated V8 runtime context, execution timeout |

</details>

<details open>
<summary><b>2. Resilient 7-Provider LLM Tier Routing</b></summary>
<br>

To ensure 99.9% uptime and zero-cost or cost-optimized execution, Sentinel AI incorporates a dynamic multi-provider routing matrix with automated rate-limit recovery and health-checking:

```
[Tier 1: Ultra-Fast Inference]  ──► Groq (Llama 3.3 70B, GPT-OSS 120B)
           │ (Fail / 429)
[Tier 2: High-Context Reasoning] ──► NVIDIA NIM (Nemotron 70B, Gemma 4 31B)
           │ (Fail / 429)
[Tier 3: Free Tier Aggregator]   ──► OpenRouter (Free DeepSeek R1, Llama 3)
           │ (Fail / 429)
[Tier 4: Enterprise Scale]       ──► SambaNova / OpenCode / Cohere / Cerebras
           │ (Fail / Offline)
[Tier 5: Local Air-Gapped Fallback] ──► Local Ollama / vLLM Offline Protocol
```

</details>

<details>
<summary><b>3. LLM-as-a-Judge Code Review (Critic Agent)</b></summary>
<br>

Before executing any code, the Critic agent independently parses the synthesized source and scores it across four orthogonal dimensions:
- **Correctness (0-10):** Algorithmic validity, logic soundness, and mathematical correctness.
- **Edge Cases (0-10):** Handling of empty inputs, boundary values, integer overflow, and off-by-one errors.
- **Acceptance Criteria (0-10):** Strict adherence to the user's requirements and constraints.
- **Maintainability & Cleanliness (0-10):** Docstrings, inline annotations, idiomatic language patterns.

If the aggregate normalized score is **`< 80`**, the code is automatically rejected with explicit critique feedback sent back to the Coder for targeted revision.
</details>

<details>
<summary><b>4. AST Safety & Prohibited Pattern Shield</b></summary>
<br>

All Python scripts are subjected to a rigorous AST inspection before execution. Sentinel AI blocks:
- Arbitrary subprocess executions (`subprocess`, `os.system`, `pty`).
- Destructive file system modifications (`shutil.rmtree`, `os.remove`, `os.rmdir`).
- Raw network socket binding (`socket`, `urllib.request`, `requests` unless explicitly permitted).
- Unsafe memory introspection (`ctypes`, `__import__`).
</details>

<details>
<summary><b>5. Long-Term RAG Vector Memory</b></summary>
<br>

Sentinel AI persists historical patterns and run telemetry in **Turso (`libSQL`)** using native `F32_BLOB(256)` vector embeddings and `vector_distance_cos` similarity over Hrana HTTP v2 (with automatic local FAISS / SQLite fallback when offline).
- **Success Recall:** Every solved problem and passing test suite is indexed in the `memories` table. When new goals are received, the Coder agent retrieves the top-$k$ most similar implementations to seed its context.
- **Failure Adaptation:** Common error patterns and their successful resolution strategies are stored to prevent repeating past mistakes.
</details>

---

## 📊 Benchmark Results

Measured on the standardized 12-task Evaluation Lab benchmark suite (`eval_1791864368`):

| Evaluation Metric | Baseline (Self-Correction OFF) | Sentinel AI 2.0 (Self-Correction ON) | Net Performance Lift |
| :--- | :---: | :---: | :---: |
| **Task Completion Rate** | **75.0%** (9 / 12) | **100.0%** (12 / 12) | **+25.0%** (+33.3% relative lift) |
| **Total Self-Corrections** | **0** | **8** | Fully autonomous self-healing |
| **Avg. Corrections / Task** | **0.00** | **0.67** (2.67 on healed tasks) | Zero human intervention needed |
| **Average Subtask Steps** | **2.75** | **2.75** | Optimal plan density |
| **Average Token Cost** | **$0.014** | **$0.023** | Nominal cost for guaranteed correctness |

*See [`docs/BENCHMARK_REPORT.md`](./docs/BENCHMARK_REPORT.md) and [`docs/phase07/README.md`](./docs/phase07/README.md) for verified benchmark reports and suite specifications.*

---

## 🚀 Getting Started

### 1. Prerequisites
- **Python:** 3.12+ (`uv sync --locked --all-extras --python 3.12` or `pip install -r requirements.txt`)
- **Node.js:** v24+ (React 19, Vite 8, Tailwind CSS 4)
- **Compilers (Optional locally; preinstalled in `Dockerfile.worker`):** `gcc`, `g++`, `golang-go`, `rustc`
- **LLM API Key:** Configure placeholder `.env.example` keys before running live providers (offline CI/tests require zero external keys).

---

### 2. Quick Installation

```bash
cd v2
cp .env.example .env

# Option A (Recommended): uv locked environment
uv sync --locked --all-extras --python 3.12

# Option B: standard virtualenv + pip
python -m venv .venv
pip install -r requirements.txt
```

---

### 3. Running Locally (FastAPI vs Gradio)

#### Option A: FastAPI Backend (`port 8000`) + Vite Frontend (`port 5173`)
```bash
# Terminal 1 (Backend API + WebSockets on 8000)
uvicorn backend.server.server:app --reload --port 8000

# Terminal 2 (Frontend dev server proxying /api, /health, /ws -> 8000)
cd frontend && npm ci && npm run dev
```
- **Health check:** `GET http://127.0.0.1:8000/health` -> `{"status":"ok","version":"2.0"}`
- **Metrics / Alerts:** `http://127.0.0.1:8000/api/metrics` and `/api/alerts`
- **WebSocket:** `ws://127.0.0.1:8000/ws/run`
- **UI:** `http://localhost:5173`

#### Option B: Standalone Gradio Space Entrypoint (`app.py`)
```bash
python app.py
```
Starts the standalone Gradio showcase UI independently of the FastAPI + React WebSocket stack.

---

### 4. Container & Worker Images (`Dockerfile` & `Dockerfile.worker`)

```bash
# Build minimal non-root API + compiled Vite frontend image (uses $PORT or 7860)
docker build -t sentinel-ai-api:2.0 -f Dockerfile .
docker run -p 7860:7860 --env-file .env sentinel-ai-api:2.0

# Build isolated polyglot worker image (GCC/G++/Rust/Go/Node, UID 65534, zero API secrets)
docker build -t sentinel-worker:latest -f Dockerfile.worker .
```

See [Operations Runbook](./docs/OPERATIONS.md) and [Release & Recovery](./docs/RELEASE.md) for health checks, alert families, and restore procedures.

---

## 📡 WebSocket API Protocol

The frontend communicates with the backend in real time via `ws://<host>:<port>/ws/run`.

### Client Initiates Run:
```json
{
  "type": "start",
  "goal": "Write a recursive semi-palindrome partition solver with unit tests in Go.",
  "input": "String s = 'abcabc', k = 2",
  "mode": "multi"
}
```

### Server Event Stream:
| Event Type | Description |
| :--- | :--- |
| `agent_started` | Indicates which agent (Orchestrator, Coder, Critic, Executor) is currently acting. |
| `graph_node` | Incremental node updates for the real-time ReactFlow execution tree. |
| `code_written` | Emitted when Coder synthesizes or patches a source file. |
| `critic_verdict` | Scores, feedback, and PASS/FAIL verdict from Critic. |
| `code_executed` | Sandbox execution output (`exit_code`, `stdout`, `stderr`, duration). |
| `telemetry_update` | Live token counters, cumulative USD cost, and per-agent token breakdown. |
| `needs_human_review`| Triggered when an agent requests clarification or confirmation on low confidence. |
| `completed` | Final report, overall metrics, and generated artifacts payload. |

---

## 📂 Repository Structure (v1 vs v2 Architecture)

```text
├── v1/                             # Version 1.0 — Original Single-Agent ReAct System
│   ├── backend/                    # Original ReAct loop, tools, and router
│   ├── frontend/                   # Original React dashboard
│   ├── docs/                       # v1 documentation specifications
│   ├── reports/                    # v1 test reports & artifacts
│   ├── requirements.txt            # v1 dependencies
│   └── README.md                   # v1 architecture summary
│
├── v2/                             # Version 2.0 — Multi-Agent Self-Correcting Platform
│   ├── app.py                      # ZeroGPU entry point (FastAPI + Gradio)
│   ├── Dockerfile                  # Multi-stage polyglot container specification
│   ├── packages.txt                # Linux distribution packages (gcc, go, rustc, nodejs)
│   ├── requirements.txt            # v2 dependencies
│   ├── backend/
│   │   ├── config.py               # Centralized configuration & environment loader
│   │   ├── eval_suite.py           # Evaluation Lab automated benchmark runner
│   │   ├── ai_agent/               # Long-term semantic working memory & vector index
│   │   ├── llm/                    # 7-Provider resilient router & provider adapters
│   │   ├── orchestrator/           # Multi-agent core (Orchestrator, Coder, Critic, Executor)
│   │   ├── recovery/               # Adaptive failure categorization & strategy mutation
│   │   ├── server/                 # FastAPI REST and WebSocket server endpoints
│   │   ├── telemetry/              # Distributed span tracing & real-time cost calculation
│   │   ├── tools/                  # Polyglot sandbox execution engine & AST guardrails
│   │   └── tests/                  # Unit tests (155+ offline tests) & merciless E2E suites
│   ├── docs/                       # Technical specifications, PRD, and architecture reports
│   │   ├── ARCHITECTURE.md         # Detailed system architecture & sequence diagrams
│   │   ├── BENCHMARK_REPORT.md     # 12-task benchmark analysis & metrics
│   │   ├── PRD.md                  # Product Requirements Document
│   │   ├── TECH_STACK.md           # Technology stack & provider matrix
│   │   └── legacy_v1/              # Archived v1.0 documentation
│   └── frontend/                   # Modern React 18 + Vite + Tailwind CSS web dashboard
│       ├── src/
│       │   ├── components/         # HeroSection, AgentWorkspace, ExecutionGraph, Telemetry
│       │   ├── hooks/              # useAgentSocket (real-time WebSocket state management)
│       │   └── services/           # REST API client & evaluation bridge
│       └── package.json            # Frontend dependencies & build scripts
│
└── README.md                       # Root Repository Index & Quickstart
```

---

## 📚 Documentation Index

- **[System Architecture (ARCHITECTURE.md)](./v2/docs/ARCHITECTURE.md)**: Deep dive into the multi-agent state machine, WebSocket lifecycle, and IPC protocol.
- **[Benchmark Report (BENCHMARK_REPORT.md)](./v2/docs/BENCHMARK_REPORT.md)**: Empirical comparison of Self-Correction ON vs OFF across 12 canonical tasks.
- **[Product Requirements Document (PRD.md)](./v2/docs/PRD.md)**: Functional requirements, user workflows, and error recovery specifications.
- **[Tech Stack Reference (TECH_STACK.md)](./v2/docs/TECH_STACK.md)**: Exhaustive breakdown of libraries, runtimes, and LLM providers.
- **[Testing & Verification Plan (TESTING_PLAN.md)](./v2/docs/TESTING_PLAN.md)**: Test suites, coverage requirements, and sandbox safety criteria.
- **[Version 1 Archive (v1/README.md)](./v1/README.md)**: Complete original Version 1.0 documentation.

---

## 📄 License

This project is open-source software licensed under the **[MIT License](https://opensource.org/licenses/MIT)**.
