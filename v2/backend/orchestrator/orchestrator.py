"""Orchestrator agent — decomposes the user's goal into subtasks via Tree-of-Thought.

Workflow:
    1. Generate N=3 distinct approach paths for the goal.
    2. Score each path with an "approach confidence" 0..1.
    3. Keep the highest-scoring path and split it into a list of subtasks.
    4. Route each subtask to the appropriate specialist agent (Coder / Executor).

The orchestrator emits graph_node / agent_started / agent_finished events so
the live execution graph in the frontend can grow over time.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel

from backend.orchestrator.base import Agent, AgentContext, fail, ok
from backend.orchestrator.schemas import PathsResponse, SubtasksResponse

ORCH_SYSTEM_PROMPT = """You are ORCHESTRATOR, the strategic planner of Sentinel AI 2.0.

For any user goal, generate 3 distinct, concise approach paths.

You MUST respond with ONLY a JSON object of this shape (no prose before/after):

{
  "paths": [
    {
      "id": "P1",
      "description": "short description of the approach",
      "steps": ["implement code", "run and verify tests"],
      "confidence": 0.90
    },
    {
      "id": "P2",
      "description": "alternate approach",
      "steps": ["implement code", "run and verify tests"],
      "confidence": 0.80
    },
    {
      "id": "P3",
      "description": "third approach",
      "steps": ["implement code", "run and verify tests"],
      "confidence": 0.70
    }
  ]
}

Rules:
- Describe the actual transformation, inputs and outputs in each path.
- The platform runs the code and verifies acceptance externally. Do not plan a
  self-test or test harness unless the user explicitly requests tests.
- Keep descriptions and steps brief (1-2 sentences each) to conserve tokens.
- Confidence reflects predicted probability of success (0.0 to 1.0).
- Order by confidence descending.
"""

EXEC_PLAN_PROMPT = """Given the chosen approach below, expand it into an ordered list of subtasks.

CHOSEN APPROACH:
{chosen}

Respond with ONLY a JSON object:
{{
  "subtasks": [
    {{
      "id": "S1",
      "desc": "<specific operation, input source and required output>",
      "agent": "coder",
      "model_tier": "coding",
      "filename": null,
      "test_mode": false,
      "test_path": null,
      "force_rerun": false,
      "nondeterministic": false,
      "side_effecting": false
    }}
  ]
}}

Rules:
- IDs must be S1, S2, S3, ... in execution order.
- The coder writes one file. The platform handles sequential Critic review,
  execution and verification. Keep those platform actions out of the description.
  Describe the computation and required outputs instead of copying the example.
  Do not ask the solution to invoke itself or generate verification code.
  Do NOT emit separate `critic` or trailing `executor` subtasks for the same file.
- `model_tier` MUST be selected based on complexity:
   * `strategic` - High intelligence (system architecture, distributed systems, high ambiguity)
   * `coding` - Deep code generation or logic refactoring
   * `fast_eval` - Standard/simple tasks (sorting, binary search, utilities) to save tokens.
- Only emit an `executor` subtask when running a separate test suite (`test_mode=True`).
- Keep the plan minimal (1 `coder` subtask per script; 2-3 max for distinct modules).
"""

_COMPLEX_RE = re.compile(
    r"\b(?:multi[- ]?file|package|import chain|distributed|concurrent|async|asyncio|"
    r"database|migration|api server|microservice|websocket|backoff|retry|matrix|"
    r"linked list|adversarial|security|thread|lock)\b",
    re.IGNORECASE,
)
_MODERATE_RE = re.compile(
    r"\b(?:csv|json|yaml|sort|benchmark|unit test|pytest|class\b|binary search|"
    r"regex|parse|graph|bfs|dfs|file|module|polyglot|rust|c\+\+|golang)\b",
    re.IGNORECASE,
)


def classify_task_complexity(
    goal: str,
    acceptance: list[str] | None = None,
    *,
    has_deterministic_checks: bool = False,
    input_files: list[str] | None = None,
    expected_outputs: list[str] | None = None,
    hidden_tests_dir: str | None = None,
) -> tuple[Literal["simple", "moderate", "complex"], list[str]]:
    """Classify goal complexity with auditable rules for Phase 08 routing (T46)."""
    reasons: list[str] = []
    clean_goal = (goal or "").strip()
    rules = acceptance or []
    n_inputs = len(input_files or [])
    n_outputs = len(expected_outputs or [])

    if hidden_tests_dir:
        reasons.append("hidden_tests_fixture")
    if n_inputs > 1:
        reasons.append(f"multiple_inputs:{n_inputs}")
    if n_outputs > 1:
        reasons.append(f"multiple_outputs:{n_outputs}")
    if _COMPLEX_RE.search(clean_goal):
        reasons.append("complex_domain_keywords")
    if len(clean_goal) > 320:
        reasons.append(f"long_goal:{len(clean_goal)}")
    if len(rules) > 3:
        reasons.append(f"many_rules:{len(rules)}")
    if not has_deterministic_checks:
        reasons.append("no_deterministic_checks")

    if any(
        r.startswith(
            ("hidden_tests", "multiple_", "complex_domain", "long_goal", "many_rules")
        )
        for r in reasons
    ):
        return "complex", reasons

    if not has_deterministic_checks:
        # Unchecked NL goals require full review + ToT safety.
        return "complex", reasons

    if n_inputs == 1 or n_outputs == 1 or len(clean_goal) > 180 or _MODERATE_RE.search(clean_goal):
        if n_inputs == 1:
            reasons.append("single_input_file")
        if n_outputs == 1:
            reasons.append("single_output_file")
        if len(clean_goal) > 180:
            reasons.append("medium_goal_length")
        if _MODERATE_RE.search(clean_goal):
            reasons.append("moderate_domain_keywords")
        return "moderate", reasons

    reasons.append("single_file_deterministic_simple")
    return "simple", reasons


class Orchestrator(Agent):
    name = "orchestrator"
    human_label = "Orchestrator"

    def __init__(self, num_paths: int = 3) -> None:
        super().__init__()
        self._num_paths = num_paths

    def run(self, ctx: AgentContext, **kw: Any) -> dict[str, Any]:
        ctx.bus.emit("agent_started", agent=self.name, label="Tree-of-Thought planning")
        root_id = "orchestrator"
        self.add_graph_node(
            ctx,
            node_id=root_id,
            label=f"🎯 Plan: {ctx.goal[:56]}{'...' if len(ctx.goal) > 56 else ''}",
            agent="orchestrator",
            status="active",
        )

        # 1. ToT generation
        paths_reply = self._llm_chat(
            ctx,
            messages=[
                {"role": "system", "content": ORCH_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "goal": ctx.goal,
                            "acceptance": ctx.acceptance,
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            response_schema=PathsResponse.model_json_schema(),
            stream=False,
        )
        paths = self._parse_paths(paths_reply.thought or "")
        if not paths:
            repair = self._llm_chat(
                ctx,
                messages=[
                    {"role": "system", "content": ORCH_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "goal": ctx.goal,
                                "repair": "Return a complete paths object matching the schema.",
                            }
                        ),
                    },
                ],
                stream=False,
            )
            paths = self._parse_paths(repair.thought or "")
        if not paths:
            return fail("invalid_paths")

        for i, p in enumerate(paths):
            self.add_graph_node(
                ctx,
                node_id=f"plan_{p.get('id', i + 1)}",
                label=f"Path {p.get('id', i + 1)} · conf={p.get('confidence', 0):.2f}",
                agent="orchestrator",
                status="candidate",
                parent=root_id,
                meta={"conf": p.get("confidence", 0)},
            )

        # 2. Select the highest-confidence path.
        chosen = max(paths, key=lambda p: float(p.get("confidence", 0.0)))
        ctx.bus.emit(
            "terminal_line",
            text=f"[ORCH] Chose path {chosen.get('id')} conf={chosen.get('confidence', 0):.2f}",
            line_type="success",
        )

        # Highlight chosen path node and dim the others.
        for i, p in enumerate(paths):
            if p is chosen:
                self.update_graph_node(ctx, f"plan_{p.get('id', i + 1)}", status="selected")
            else:
                self.update_graph_node(ctx, f"plan_{p.get('id', i + 1)}", status="rejected")

        # 3. Expand chosen into a crisp subtask list.
        exec_reply = self._llm_chat(
            ctx,
            messages=[
                {
                    "role": "system",
                    "content": EXEC_PLAN_PROMPT.format(chosen=chosen.get("description", "")),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "goal": ctx.goal,
                            "acceptance": ctx.acceptance,
                            "chosen_path_steps": chosen.get("steps", []),
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            response_schema=SubtasksResponse.model_json_schema(),
            stream=False,
        )
        subtasks = self._parse_subtasks(exec_reply.thought or "")

        if not subtasks:
            repair = self._llm_chat(
                ctx,
                messages=[
                    {
                        "role": "system",
                        "content": EXEC_PLAN_PROMPT.format(chosen=chosen["description"]),
                    },
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "goal": ctx.goal,
                                "repair": "Return a complete subtasks object with unique IDs.",
                            }
                        ),
                    },
                ],
                stream=False,
            )
            subtasks = self._parse_subtasks(repair.thought or "")
        if not subtasks:
            return fail("invalid_subtasks")

        for s in subtasks:
            sid = str(s.get("id") or f"S{len(subtasks)} ")
            self.add_graph_node(
                ctx,
                node_id=sid,
                label=f"{sid} · {str(s.get('desc'))[:48]}",
                agent=str(s.get("agent", "coder")),
                status="pending",
                parent=f"plan_{chosen.get('id', 1)}",
            )

        ctx.bus.emit("agent_finished", agent=self.name, status="ok")
        self.update_graph_node(ctx, root_id, status="success")
        return ok(
            plan={
                "chosen_path": chosen,
                "all_paths": paths,
                "subtasks": subtasks,
            }
        )

    # ---------- parsing helpers ----------

    def _parse_paths(self, text: str) -> list[dict[str, Any]]:
        from backend.orchestrator.schemas import PlanPath

        return self._parse_validated(text, "paths", PlanPath)

    def _parse_subtasks(self, text: str) -> list[dict[str, Any]]:
        from backend.orchestrator.schemas import Subtask

        return self._parse_validated(text, "subtasks", Subtask)

    def _parse_validated(
        self, text: str, key: str, schema: type[BaseModel]
    ) -> list[dict[str, Any]]:
        try:
            data = json.loads(self._strip_codefence(text))
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                return []
            items = [
                schema.model_validate(item).model_dump(exclude_none=True) for item in data[key]
            ]
            if not items or len({item["id"] for item in items}) != len(items):
                return []
            return items
        except (ValueError, TypeError):
            return []

    @staticmethod
    def _strip_codefence(s: str) -> str:
        s = s.strip()
        if s.startswith("```"):
            s = s[3:]
            if s.startswith("json"):
                s = s[4:]
        if s.endswith("```"):
            s = s[:-3]
        return s.strip()
