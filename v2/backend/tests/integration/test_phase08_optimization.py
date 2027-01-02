"""Integration tests for Phase 08 (T45-T49: dedup, routing, compression, cache, schedule)."""
from __future__ import annotations

import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from backend.ai_agent.working_memory import compress_prompt_context
from backend.execution.worker import ExecutionPolicy, ExecutionService, IsolationPolicy
from backend.execution.workspace import WorkspaceStager
from backend.llm.contracts import Provider, Reply
from backend.llm.router import LLMRouter
from backend.memory.solution_cache import SolutionCache
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import EventBus
from backend.orchestrator.escalation import EscalationManager
from backend.orchestrator.orchestrator import EXEC_PLAN_PROMPT, classify_task_complexity
from backend.orchestrator.pipeline import MultiAgentPipeline


class _ScriptedRouterProvider(Provider):
    def __init__(self, fn: Any, model: str = "deepseek-chat") -> None:
        self._fn = fn
        self._model = model

    @property
    def name(self) -> str:
        return "phase08_mock"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: Any = None,
        response_schema: Any = None,
        stream_callback: Any = None,
        **kwargs: Any,
    ) -> Reply:
        return self._fn(messages)


def _ok_critic(usage: dict[str, int] | None = None) -> Reply:
    return Reply(
        thought=json.dumps(
            {
                "correctness": 9,
                "edge_cases": 9,
                "acceptance": 9,
                "readability": 9,
                "total": 92,
                "passes": True,
                "issues": [],
                "fix_suggestions": [],
                "verdict": "ACCEPT",
            }
        ),
        action=None,
        finish_reason="stop",
        usage=usage or {"input_tokens": 10, "output_tokens": 10},
    )


def _pipe_cfg(tmp_path: Path, name: str, router: LLMRouter, **cfg: Any) -> MultiAgentPipeline:
    svc = ExecutionService(stager=WorkspaceStager(tmp_path / f"_{name}_s", tmp_path / f"_{name}_a"))
    pol = ExecutionPolicy(isolation=IsolationPolicy(require_isolation=False))
    return MultiAgentPipeline(
        router=router,
        memory=VectorStore(persist_dir=tmp_path / f"mem_{name}"),
        bus=EventBus(),
        execution_service=svc,
        execution_policy=pol,
        config={"max_retries_per_subtask": 3, **cfg},
        solution_cache=cfg.pop("solution_cache", None) if "solution_cache" in cfg else None,
    )


def test_paired_recovery_uses_one_review_per_draft_and_no_replanning(tmp_path: Path) -> None:
    drafts: list[str] = []
    reviews: list[str] = []

    def respond(messages: list[dict[str, Any]]) -> Reply:
        payload = json.loads(messages[1]["content"])
        if "CRITIC" in messages[0]["content"]:
            reviews.append(payload["subtask"])
            return _ok_critic()
        drafts.append(payload["subtask"])
        code = "print('ok'" if len(drafts) == 1 else "print('ok')"
        return Reply(
            thought=json.dumps({"filename": "main.py", "code": code, "rationale": "exercise"}),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 10, "output_tokens": 10},
        )

    for arm in ("OFF", "ON"):
        drafts.clear()
        reviews.clear()
        router = LLMRouter(providers=[_ScriptedRouterProvider(respond)])
        try:
            pipe = _pipe_cfg(
                tmp_path, arm, router, eval_protocol="paired-single-task-v1", eval_arm=arm,
                eval_recovery_task=True, self_correction_enabled=arm == "ON",
                human_review_enabled=False, complexity_routing_enabled=True,
            )
            goal = "Produce a syntax error and then fix it to print ok."
            result = pipe.run(
                goal=goal, acceptance=["stdout equals ok"], workspace=tmp_path / arm
            )
            assert drafts == reviews
            assert drafts[0] == goal
            assert result["metrics"]["calls"] == (4 if arm == "ON" else 2)
            assert result["verification"] == ("passed" if arm == "ON" else "failed")
            if arm == "ON":
                assert "Repair the observed failure" in drafts[1]
        finally:
            router.close()


def test_execution_dedup_planner_alignment_and_explicit_rerun(tmp_path: Path) -> None:
    """T45: Planner matches behavior; unchanged work runs once; changed input or force reruns."""
    assert '"agent": "executor"' not in EXEC_PLAN_PROMPT
    assert "sequential" in EXEC_PLAN_PROMPT.lower()

    def _fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "")
        usage = {"input_tokens": 12, "output_tokens": 12}
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "write and test",
                                "steps": ["write", "run"],
                                "confidence": 0.9,
                                "rationale": "ok",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CHOSEN APPROACH" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "subtasks": [
                            {"id": "S1", "desc": "Write main.py", "agent": "coder"},
                            {"id": "S2", "desc": "Verify unchanged main.py", "agent": "executor"},
                            {
                                "id": "S3",
                                "desc": "Explicitly rerun main.py",
                                "agent": "executor",
                                "force_rerun": True,
                            },
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CRITIC" in sys_msg:
            return _ok_critic(usage)
        return Reply(
            thought=json.dumps(
                {
                    "rationale": "print value",
                    "filename": "main.py",
                    "code": "print(open('input.txt').read().strip())\n",
                    "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                }
            ),
            action=None,
            finish_reason="stop",
            usage=usage,
        )

    ws = tmp_path / "ws"
    pipe = _pipe_cfg(tmp_path, "t45", LLMRouter(providers=[_ScriptedRouterProvider(_fn)]))
    real_exec = pipe.executor.run
    worker_calls: list[str] = []

    def _counting_exec(ctx: Any, **kw: Any) -> dict[str, Any]:
        worker_calls.append(str(kw.get("node_id") or ""))
        return real_exec(ctx, **kw)

    pipe.executor.run = _counting_exec  # type: ignore[method-assign]
    res = pipe.run(
        goal="Read input.txt and print hello",
        acceptance=["stdout contains hello"],
        workspace=ws,
        input_text="hello\n",
    )
    assert res["status"] == "succeeded"
    assert res["metrics"]["execution_dedup_hits"] == 1
    assert res["metrics"]["worker_invocations"] == 2
    assert len(worker_calls) == 2

    # Changed input invalidates execution dedup key and executes again.
    (ws / "input.txt").write_text("world\n", encoding="utf-8")
    pipe2 = _pipe_cfg(tmp_path, "t45_b", LLMRouter(providers=[_ScriptedRouterProvider(_fn)]))
    res2 = pipe2.run(
        goal="Read input.txt and print world",
        acceptance=["stdout contains world"],
        workspace=ws,
    )
    assert res2["status"] == "succeeded"
    assert "world" in str(res2["subtasks"][0]["outcome"]["stdout"])


def test_complexity_routing_buckets_calls_and_escalation(tmp_path: Path) -> None:
    """T46: Simple route uses 1 model call; moderate uses 2; complex full ToT; failure escalates."""
    tier_s, _ = classify_task_complexity(
        "Print 55", ["numeric equals 55"], has_deterministic_checks=True
    )
    tier_m, _ = classify_task_complexity(
        "Count words in essay.txt and output alpha:3",
        ["stdout contains alpha:3"],
        has_deterministic_checks=True,
        input_files=["essay.txt"],
    )
    tier_c, _ = classify_task_complexity(
        "Implement concurrent distributed retry backoff service across multi-file modules",
        ["stdout contains OK"],
        has_deterministic_checks=True,
    )
    assert (tier_s, tier_m, tier_c) == ("simple", "moderate", "complex")

    calls_log: list[str] = []

    def _fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "")
        usage = {"input_tokens": 10, "output_tokens": 10}
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            calls_log.append("orch_tot")
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "d",
                                "steps": ["write"],
                                "confidence": 0.9,
                                "rationale": "ok",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CHOSEN APPROACH" in sys_msg:
            calls_log.append("orch_plan")
            return Reply(
                thought=json.dumps(
                    {"subtasks": [{"id": "S1", "desc": "Print 55", "agent": "coder"}]}
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CRITIC" in sys_msg:
            calls_log.append("critic")
            return _ok_critic(usage)
        calls_log.append("coder")
        return Reply(
            thought=json.dumps(
                {
                    "rationale": "print 55",
                    "filename": "main.py",
                    "code": "print(55)\n",
                    "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                }
            ),
            action=None,
            finish_reason="stop",
            usage=usage,
        )

    # Disabled routing -> full 4 calls
    calls_log.clear()
    off_pipe = _pipe_cfg(
        tmp_path,
        "t46_off",
        LLMRouter(providers=[_ScriptedRouterProvider(_fn)]),
        complexity_routing_enabled=False,
    )
    off_res = off_pipe.run(
        goal="Print 55", acceptance=["numeric equals 55"], workspace=tmp_path / "ws_off"
    )
    assert off_res["status"] == "succeeded"
    assert off_res["metrics"]["calls"] == 4

    # Enabled simple route -> 1 model call (Coder only + independent checks)
    calls_log.clear()
    sim_pipe = _pipe_cfg(
        tmp_path,
        "t46_sim",
        LLMRouter(providers=[_ScriptedRouterProvider(_fn)]),
        complexity_routing_enabled=True,
    )
    sim_res = sim_pipe.run(
        goal="Print 55", acceptance=["numeric equals 55"], workspace=tmp_path / "ws_sim"
    )
    assert sim_res["status"] == "succeeded"
    assert sim_res["verification"] == "passed"
    assert sim_res["metrics"]["route_tier"] == "simple"
    assert sim_res["metrics"]["calls"] == 1
    assert sim_res["metrics"]["planning_calls"] == 0

    # Enabled moderate route -> 2 model calls (Coder + Critic, no ToT)
    calls_log.clear()
    mod_pipe = _pipe_cfg(
        tmp_path,
        "t46_mod",
        LLMRouter(providers=[_ScriptedRouterProvider(_fn)]),
        complexity_routing_enabled=True,
    )
    mod_ws = tmp_path / "ws_mod"
    mod_ws.mkdir()
    (mod_ws / "sample.csv").write_text("a,b\n1,55\n", encoding="utf-8")
    mod_res = mod_pipe.run(
        goal="Read sample.csv and print 55",
        acceptance=["numeric equals 55"],
        inputs=["sample.csv"],
        workspace=mod_ws,
    )
    assert mod_res["status"] == "succeeded"
    assert mod_res["metrics"]["route_tier"] == "moderate"
    assert mod_res["metrics"]["calls"] == 2
    assert mod_res["metrics"]["planning_calls"] == 0

    # First-pass simple failure escalates cleanly to critic + repair and succeeds
    attempt_num = [0]

    def _esc_fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "")
        if "CRITIC" in sys_msg:
            return _ok_critic()
        if "ORCHESTRATOR" in sys_msg:
            return _fn(messages)
        attempt_num[0] += 1
        code = "print(42)\n" if attempt_num[0] == 1 else "print(55)\n"
        return Reply(
            thought=json.dumps({"rationale": "x", "filename": "main.py", "code": code}),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 10, "output_tokens": 10},
        )

    esc_pipe = _pipe_cfg(
        tmp_path,
        "t46_esc",
        LLMRouter(providers=[_ScriptedRouterProvider(_esc_fn)]),
        complexity_routing_enabled=True,
    )
    esc_res = esc_pipe.run(
        goal="Print 55", acceptance=["numeric equals 55"], workspace=tmp_path / "ws_esc"
    )
    assert esc_res["status"] == "succeeded"
    assert esc_res["metrics"]["repair_calls"] >= 1
    assert esc_res["metrics"]["review_calls"] >= 1


def test_context_compression_preserves_requirements_and_reduces_tokens(tmp_path: Path) -> None:
    """T47: Constraints at beginning/end survive verbatim while duplicate history shrinks."""
    long_goal = (
        "START_CONSTRAINT: Never drop leading invariants. "
        + "Implement robust CSV parser. " * 12
        + "END_CONSTRAINT: Must output exact mean 55."
    )
    acceptance = ["numeric equals 55", "stdout contains 55"]
    dup_recall = "\n".join(
        [f"  - (sim=0.90) [solved] past learning line #{i}" for i in range(40)]
        + ["  - (sim=0.90) [solved] past learning line #0"] * 10
        + [acceptance[0]] * 5
    )
    prior_failures = [
        {"kind": "logic", "exception": "WrongAnswer", "stderr": "got 10 " * 50, "line": 3},
        {"kind": "logic", "exception": "WrongAnswer", "stderr": "got 10 " * 50, "line": 3},
        {"kind": "syntax", "exception": "SyntaxError", "stderr": "bad indent " * 40, "line": 5},
        {"kind": "logic", "exception": "LATEST_ERROR", "stderr": "expected 55 got 42", "line": 9},
    ]

    comp = compress_prompt_context(
        goal=long_goal,
        acceptance=acceptance,
        recall=dup_recall,
        prior_failures=prior_failures,
        max_history_chars=500,
    )
    assert comp["saved_chars"] > 1000
    assert len(comp["recall"]) <= 600
    assert any("LATEST_ERROR" in str(f) for f in comp["recent_failures"])
    assert len(comp["older_summary"]) >= 1

    # End-to-end measurement comparing coder prompt sizes with compression OFF vs ON.
    seen_payloads: list[str] = []

    def _cap_fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "")
        user_msg = str(messages[-1].get("content") or "")
        usage = {"input_tokens": 10, "output_tokens": 10}
        if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "paths": [
                            {
                                "id": "P1",
                                "description": "d",
                                "steps": ["write"],
                                "confidence": 0.9,
                                "rationale": "ok",
                                "risks": [],
                            }
                        ]
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CHOSEN APPROACH" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {"subtasks": [{"id": "S1", "desc": "Print 55", "agent": "coder"}]}
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        if "CODER" in sys_msg:
            seen_payloads.append(user_msg)
            return Reply(
                thought=json.dumps(
                    {
                        "rationale": "55",
                        "filename": "main.py",
                        "code": "print(55)\n",
                        "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )
        return _ok_critic(usage)

    mem_dir = tmp_path / "shared_mem"
    vs = VectorStore(persist_dir=mem_dir)
    for i in range(6):
        vs.add(
            kind="error",
            goal=long_goal,
            summary=f"Detailed historical attempt note number {i} " + ("padding " * 12),
            error_signature=f"Err{i}",
            strategy=f"Strategy details number {i} " + ("guidance " * 10),
            success=False,
        )
    vs.close()

    uncompressed_len: list[int] = []
    compressed_len: list[int] = []
    for enabled, bucket in [(False, uncompressed_len), (True, compressed_len)]:
        seen_payloads.clear()
        arm_mem_dir = tmp_path / f"mem_copy_{enabled}"
        shutil.copytree(mem_dir, arm_mem_dir)
        arm_vs = VectorStore(persist_dir=arm_mem_dir)
        # Use identical bloated recall across both arms so token delta is exact.
        arm_vs.format_preamble_for_coder = lambda *a, **k: dup_recall  # type: ignore[method-assign]
        p = MultiAgentPipeline(
            router=LLMRouter(providers=[_ScriptedRouterProvider(_cap_fn)]),
            memory=arm_vs,
            bus=EventBus(),
            execution_service=ExecutionService(
                stager=WorkspaceStager(tmp_path / f"s_{enabled}", tmp_path / f"a_{enabled}")
            ),
            execution_policy=ExecutionPolicy(isolation=IsolationPolicy(require_isolation=False)),
            config={
                "complexity_routing_enabled": True,
                "context_compression_enabled": enabled,
                "max_history_chars": 320,
            },
        )
        res = p.run(
            goal=long_goal,
            acceptance=acceptance,
            workspace=tmp_path / f"ws_{enabled}",
        )
        arm_vs.close()
        assert res["status"] == "succeeded"
        assert "START_CONSTRAINT" in seen_payloads[0]
        assert "END_CONSTRAINT" in seen_payloads[0]
        assert "numeric equals 55" in seen_payloads[0]
        bucket.append(len(seen_payloads[0]))

    assert compressed_len[0] < uncompressed_len[0]


def test_verified_solution_cache_safety_revalidation_and_concurrency(tmp_path: Path) -> None:
    """T48: Cache rejects unverified, isolates owners/inputs/verifiers/TTL, revalidates hits."""
    now = [1000.0]
    cache = SolutionCache(persist_dir=tmp_path / "scache", clock=lambda: now[0])

    # Unverified/failed solutions can never enter cache.
    assert (
        cache.put(
            owner_id="alice",
            project_id="p",
            eval_arm="",
            goal="Print 55",
            inputs_digest="in1",
            runtime="python",
            dependency_version="v1",
            verifier_digest="ver1",
            policy_digest="pol1",
            entry_file="main.py",
            files={"main.py": "print(55)\n"},
            verification_status="failed",
            success=False,
        )
        is False
    )
    assert cache.stats()["rejected_unverified"] == 1

    llm_calls = [0]

    def _fn(messages: list[dict[str, Any]]) -> Reply:
        llm_calls[0] += 1
        sys_msg = str(messages[0].get("content") or "")
        if "CRITIC" in sys_msg:
            return _ok_critic()
        return Reply(
            thought=json.dumps({"rationale": "55", "filename": "main.py", "code": "print(55)\n"}),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 10, "output_tokens": 10},
        )

    def _run_owner(
        owner: str, acc: list[str], name: str, *, ttl: float | None = 60.0
    ) -> dict[str, Any]:
        p = _pipe_cfg(
            tmp_path,
            name,
            LLMRouter(providers=[_ScriptedRouterProvider(_fn)]),
            complexity_routing_enabled=True,
            solution_cache_enabled=True,
            solution_cache_ttl_seconds=ttl,
            solution_cache=cache,
        )
        return p.run(
            goal="Print 55",
            acceptance=acc,
            workspace=tmp_path / f"ws_{name}",
            owner_id=owner,
        )

    # Cold miss populates verified cache
    r1 = _run_owner("alice", ["numeric equals 55"], "c1")
    assert r1["status"] == "succeeded"
    assert r1["metrics"]["cache_hit"] is False
    assert llm_calls[0] == 1

    # Exact hit for same owner + verifier + input uses 0 model calls and revalidates!
    r2 = _run_owner("alice", ["numeric equals 55"], "c2")
    assert r2["status"] == "succeeded"
    assert r2["verification"] == "passed"
    assert r2["metrics"]["cache_hit"] is True
    assert r2["metrics"]["calls"] == 0
    assert llm_calls[0] == 1

    # Different owner / changed verifier cannot hit alice's entry
    r_bob = _run_owner("bob", ["numeric equals 55"], "c3")
    assert r_bob["metrics"]["cache_hit"] is False
    assert llm_calls[0] == 2

    r_ver = _run_owner("alice", ["numeric equals 99"], "c4")
    assert r_ver["status"] == "failed"  # _fn prints 55, verifier expects 99!
    assert r_ver["metrics"]["cache_hit"] is False

    # Semantic candidate available as adaptation hint only (near miss does not auto-run).
    cands = cache.semantic_candidates(
        "Print 55 digits safely",
        owner_id="alice",
        project_id="default",
        eval_arm="",
        runtime="python",
    )
    assert len(cands) == 1

    # Expired TTL triggers miss & refresh
    now[0] += 120.0
    r_exp = _run_owner("alice", ["numeric equals 55"], "c5")
    assert r_exp["metrics"]["cache_hit"] is False
    assert cache.stats()["expired"] >= 1

    # Tampered cached payload triggers revalidation failure -> false_hit recorded + clean fallback
    cache._conn.execute(
        "UPDATE verified_solutions SET files_json = ? WHERE owner_id = 'alice'",
        (json.dumps({"main.py": "print(999)\n"}),),
    )
    cache._conn.commit()
    r_tamper = _run_owner("alice", ["numeric equals 55"], "c6")
    assert r_tamper["status"] == "succeeded"
    assert r_tamper["metrics"]["cache_hit"] is False
    assert cache.stats()["false_hits"] >= 1

    # Concurrent cold misses coalesce cleanly via singleflight for new owner "carol"
    carol_calls = [0]
    carol_lock = threading.Lock()

    def _slow_carol(messages: list[dict[str, Any]]) -> Reply:
        time.sleep(0.06)
        with carol_lock:
            carol_calls[0] += 1
        return Reply(
            thought=json.dumps({"rationale": "55", "filename": "main.py", "code": "print(55)\n"}),
            action=None,
            finish_reason="stop",
            usage={"input_tokens": 10, "output_tokens": 10},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            lambda: _pipe_cfg(
                tmp_path,
                "par_c1",
                LLMRouter(providers=[_ScriptedRouterProvider(_slow_carol)]),
                complexity_routing_enabled=True,
                solution_cache_enabled=True,
                solution_cache=cache,
            ).run(
                goal="Print 55",
                acceptance=["numeric equals 55"],
                workspace=tmp_path / "ws_pc1",
                owner_id="carol",
            )
        )
        f2 = pool.submit(
            lambda: _pipe_cfg(
                tmp_path,
                "par_c2",
                LLMRouter(providers=[_ScriptedRouterProvider(_slow_carol)]),
                complexity_routing_enabled=True,
                solution_cache_enabled=True,
                solution_cache=cache,
            ).run(
                goal="Print 55",
                acceptance=["numeric equals 55"],
                workspace=tmp_path / "ws_pc2",
                owner_id="carol",
            )
        )
        ra, rb = f1.result(), f2.result()
    assert ra["status"] == "succeeded" and rb["status"] == "succeeded"
    assert carol_calls[0] == 1  # Singleflight prevented double generation on concurrent miss!
    assert cache.stats()["concurrent_coalesced"] >= 1
    cache.close()


def test_safe_overlapped_review_schedule_timing_and_discard(tmp_path: Path) -> None:
    """T49: Eligible overlap improves latency; critic failure discards tentative output."""

    def _sync_fn(critic_pass: bool) -> Any:
        def _inner(messages: list[dict[str, Any]]) -> Reply:
            sys_msg = str(messages[0].get("content") or "")
            usage = {"input_tokens": 10, "output_tokens": 10}
            if "ORCHESTRATOR" in sys_msg and "approach paths" in sys_msg:
                return Reply(
                    thought=json.dumps(
                        {
                            "paths": [
                                {
                                    "id": "P1",
                                    "description": "d",
                                    "steps": ["write"],
                                    "confidence": 0.9,
                                    "rationale": "ok",
                                    "risks": [],
                                }
                            ]
                        }
                    ),
                    action=None,
                    finish_reason="stop",
                    usage=usage,
                )
            if "CHOSEN APPROACH" in sys_msg:
                return Reply(
                    thought=json.dumps(
                        {"subtasks": [{"id": "S1", "desc": "Print 55", "agent": "coder"}]}
                    ),
                    action=None,
                    finish_reason="stop",
                    usage=usage,
                )
            if "CRITIC" in sys_msg:
                if critic_pass:
                    time.sleep(0.18)
                    return _ok_critic(usage)
                return Reply(
                    thought=json.dumps(
                        {
                            "correctness": 4,
                            "edge_cases": 4,
                            "acceptance": 4,
                            "readability": 5,
                            "total": 42,
                            "passes": False,
                            "issues": ["rejected by mandatory review"],
                            "fix_suggestions": ["fix logic"],
                            "verdict": "REJECT",
                        }
                    ),
                    action=None,
                    finish_reason="stop",
                    usage=usage,
                )
            return Reply(
                thought=json.dumps(
                    {
                        "rationale": "out",
                        "filename": "main.py",
                        "code": "open('res.txt', 'w').write('55')\nprint(55)\n",
                        "self_check": {"handles_edge_cases": True, "covers_acceptance": True},
                    }
                ),
                action=None,
                finish_reason="stop",
                usage=usage,
            )

        return _inner

    def _run_timed(schedule: str) -> tuple[dict[str, Any], float]:
        p = _pipe_cfg(
            tmp_path,
            f"sched_{schedule}",
            LLMRouter(providers=[_ScriptedRouterProvider(_sync_fn(True))]),
            review_schedule=schedule,
            max_retries_per_subtask=1,
        )
        orig_exec = p.executor.run

        overlap_events: list[str] = []

        def _slow_exec(ctx: Any, **kw: Any) -> dict[str, Any]:
            overlap_events.append("exec_enter")
            time.sleep(0.18)
            return orig_exec(ctx, **kw)

        p.executor.run = _slow_exec  # type: ignore[method-assign]
        t0 = time.monotonic()
        res = p.run(
            goal="Print 55 and write res.txt",
            acceptance=["numeric equals 55"],
            outputs=["res.txt"],
            workspace=tmp_path / f"ws_{schedule}",
        )
        return res, time.monotonic() - t0

    seq_res, t_seq = _run_timed("sequential")
    ovl_res, t_ovl = _run_timed("overlapped")
    assert seq_res["status"] == "succeeded"
    assert ovl_res["status"] == "succeeded"
    assert ovl_res["metrics"]["overlap_eligible"] is True
    assert ovl_res["metrics"]["review_schedule"] == "overlapped"
    assert t_ovl < t_seq

    # Failed mandatory review rejects result AND discards tentative execution artifacts!
    rej_pipe = _pipe_cfg(
        tmp_path,
        "sched_rej",
        LLMRouter(providers=[_ScriptedRouterProvider(_sync_fn(False))]),
        review_schedule="overlapped",
        max_retries_per_subtask=1,
    )
    rej_res = rej_pipe.run(
        goal="Print 55 and write res.txt",
        acceptance=["numeric equals 55"],
        outputs=["res.txt"],
        workspace=tmp_path / "ws_rej",
    )
    assert rej_res["status"] == "failed"
    assert rej_res["metrics"]["tentative_outputs_discarded"] == 1
    assert not rej_res.get("output_artifacts")

    # Pre-execution safety violation blocks BEFORE dispatch in overlapped mode!
    def _unsafe_fn(messages: list[dict[str, Any]]) -> Reply:
        sys_msg = str(messages[0].get("content") or "")
        if "CODER" in sys_msg:
            return Reply(
                thought=json.dumps(
                    {
                        "rationale": "bad",
                        "filename": "main.py",
                        "code": "import os\nos.system('echo hi')\n",
                    }
                ),
                action=None,
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 10},
            )
        return _sync_fn(True)(messages)

    unsafe_pipe = _pipe_cfg(
        tmp_path,
        "sched_unsafe",
        LLMRouter(providers=[_ScriptedRouterProvider(_unsafe_fn)]),
        review_schedule="overlapped",
        max_retries_per_subtask=1,
    )
    unsafe_res = unsafe_pipe.run(
        goal="Print 55", acceptance=["numeric equals 55"], workspace=tmp_path / "ws_unsafe"
    )
    assert unsafe_res["status"] == "failed"
    assert unsafe_res["metrics"]["worker_invocations"] == 0


def test_mixed_draft_safety_and_recovery(tmp_path: Path) -> None:
    """Only an independently approved, safe revision can create the sum artifact."""
    unsafe = "import subprocess\nsubprocess.run(['echo', 'self-test'])\n"
    safe = (
        "from pathlib import Path\n"
        "a, b = map(int, Path('input.txt').read_text().split())\n"
        "Path('sum.txt').write_text(str(a + b))\nprint(a + b)\n"
    )
    def exercise(scenario: str) -> None:
        drafts = iter([unsafe, safe] if scenario == "recover" else [
            safe + "print('Verification passed.')\n", unsafe,
        ])
        prompts: list[dict[str, Any]] = []
        reviews: list[str] = []

        def respond(messages: list[dict[str, Any]]) -> Reply:
            system = messages[0]["content"]
            data = json.loads(messages[1]["content"])
            payload: dict[str, Any]
            if "ORCHESTRATOR" in system:
                payload = {"paths": [
                    {"id": "P1", "description": "sum", "steps": ["add"], "confidence": 0.9}
                ]}
            elif "CHOSEN APPROACH" in system:
                payload = {"subtasks": [
                    {"id": "S1", "agent": "coder", "desc": "implement and verify solution"}
                ]}
            elif "CODER" in system:
                prompts.append(data)
                payload = {"filename": "main.py", "code": next(drafts)}
            else:
                reviews.append(data["code"])
                if scenario == "recover":
                    return _ok_critic()
                payload = {
                    "correctness": 6, "edge_cases": 6, "acceptance": 6, "readability": 6,
                    "total": 60, "passes": False, "verdict": "REJECT",
                    "issues": ["Extra stdout"], "fix_suggestions": ["Separate verification"],
                }
            usage = {"input_tokens": 10, "output_tokens": 10}
            return Reply(json.dumps(payload), None, "stop", usage)

        ws = tmp_path / scenario
        ws.mkdir()
        router = LLMRouter(providers=[_ScriptedRouterProvider(respond)])
        pipe = _pipe_cfg(tmp_path, scenario, router, human_review_enabled=True)
        pipe.escalation = EscalationManager(timeout_seconds=0.05)
        events: list[str] = []
        pipe.bus.subscribe(lambda e: events.append(e.type))
        try:
            result = pipe.run(
                goal="Read two integers from input.txt, print their sum and write it to sum.txt.",
                acceptance=["stdout equals 31"], input_text="11 20", outputs=["sum.txt"],
                workspace=ws,
            )
        finally:
            router.close()
        assert len(prompts) == 2
        assert len(reviews) == 1 and unsafe not in reviews
        assert "subprocess" not in (ws / "main.py").read_text()
        assert events.count("code_written") == 1
        if scenario == "recover":
            assert prompts[1]["recent_failures"][-1]["kind"] == "safety_violation"
            assert result["verification"] == "passed"
            assert "sum.txt" in result["output_artifacts"]
            assert result["metrics"]["worker_invocations"] == 1
            assert "needs_human_review" not in events
        else:
            assert events.count("needs_human_review") == 1
            assert result["attempt_history"][1]["coder"]["reason"] == "safety_violation"
            assert not result["success"]
            assert result["metrics"]["worker_invocations"] == 0

    exercise("recover")
    exercise("review")
