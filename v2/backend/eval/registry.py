"""Versioned benchmark suite registry and provenance validator (T40)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

EVAL_DIR = Path(__file__).resolve().parent
REPO_V2_ROOT = EVAL_DIR.parent.parent


class SuiteValidationError(ValueError):
    """Raised when benchmark suite metadata has duplicate IDs or missing requirements."""


@dataclass(frozen=True)
class BenchmarkTask:
    id: str
    suite_id: str
    suite_version: str
    task_version: str
    language: str
    spec: str
    acceptance: list[Any] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    input_text: str = ""
    fixture_id: str | None = None
    provenance: str = "canonical"  # canonical | historical_preserved | reconstructed | legacy_yaml
    correction_mode: str = "paired_on_off"
    source_path: str = ""
    category: str = ""

    def to_goal_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "suite_id": self.suite_id,
            "suite_version": self.suite_version,
            "task_version": self.task_version,
            "language": self.language,
            "spec": self.spec,
            "acceptance": list(self.acceptance),
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
            "input": self.input_text,
            "files": dict(self.files),
            "fixture_id": self.fixture_id,
            "provenance": self.provenance,
            "category": self.category,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_suite(tasks: list[BenchmarkTask]) -> list[BenchmarkTask]:
    """Enforce unique IDs, non-empty specs, explicit language, and verifiable checks."""
    seen: set[str] = set()
    for t in tasks:
        if not t.id or not t.id.strip():
            raise SuiteValidationError("Benchmark task missing non-empty id")
        if t.id in seen:
            raise SuiteValidationError(f"Duplicate benchmark task id: {t.id}")
        seen.add(t.id)
        if not t.spec or not t.spec.strip():
            raise SuiteValidationError(f"Task {t.id} missing non-empty spec")
        if not t.language or not t.language.strip():
            raise SuiteValidationError(f"Task {t.id} missing language")
        if not t.acceptance and not t.outputs:
            raise SuiteValidationError(
                f"Task {t.id} must declare acceptance checks or expected outputs"
            )
    return tasks


def check_polyglot_sources() -> dict[str, Any]:
    """Resolve duplicate polyglot benchmark JSON copies and confirm hash parity."""
    canonical = EVAL_DIR / "polyglot_benchmark_suite.json"
    duplicate = REPO_V2_ROOT / "polyglot_benchmark_suite.json"
    h_canon = hashlib.sha256(canonical.read_bytes()).hexdigest() if canonical.exists() else ""
    h_dup = hashlib.sha256(duplicate.read_bytes()).hexdigest() if duplicate.exists() else ""
    return {
        "canonical_path": str(canonical),
        "duplicate_path": str(duplicate) if duplicate.exists() else None,
        "canonical_sha256": h_canon,
        "duplicate_sha256": h_dup,
        "synchronized": (not duplicate.exists()) or (h_canon == h_dup),
    }


def load_default_10_suite() -> list[BenchmarkTask]:
    from backend.eval_suite import EVAL_GOALS

    tasks: list[BenchmarkTask] = []
    for g in EVAL_GOALS:
        gid = str(g["id"])
        tasks.append(
            BenchmarkTask(
                id=gid,
                suite_id="default_10",
                suite_version="1.0.0",
                task_version="2.0.0",
                language="python",
                files=dict(g.get("files", {})),
                spec=str(g["spec"]),
                acceptance=list(g.get("acceptance") or ["exit code equals 0"]),
                inputs=list(g.get("inputs") or (["input.txt"] if g.get("input") else [])),
                outputs=list(g.get("outputs") or []),
                input_text=str(g.get("input") or ""),
                fixture_id=gid,
                provenance="canonical",
                source_path="backend/eval_suite.py",
                category="default",
            )
        )
    return validate_suite(tasks)


def load_historical_12_suite() -> list[BenchmarkTask]:
    """Reconstructed specs for historical 12-task baseline (explicitly labeled)."""
    specs: list[tuple[str, str, list[str], list[str], list[str], str]] = [
        (
            "goal_1",
            "Implement singly linked list (append, delete, search, length) with unit tests.",
            ["stdout contains PASS"],
            [],
            ["linked_list.py", "test_linked_list.py"],
            "reconstructed",
        ),
        (
            "goal_2",
            "Compare bubble sort vs merge sort timing on 500 ints and assert equality.",
            ["exit code equals 0"],
            [],
            ["sort_compare.py"],
            "reconstructed",
        ),
        (
            "goal_3",
            "Read data.csv scores and write mean, median, and stdev to stats.txt.",
            ["file stats.txt exists"],
            ["data.csv"],
            ["stats.txt"],
            "reconstructed",
        ),
        (
            "goal_4",
            "Debug broken recursive fibonacci script so fib(10) outputs 55.",
            ["numeric equals 55"],
            [],
            ["buggy_fib.py"],
            "reconstructed",
        ),
        (
            "goal_5",
            "Count word frequencies in essay.txt and output top word counts.",
            ["file word_freq.py exists"],
            ["essay.txt"],
            ["word_freq.py"],
            "reconstructed",
        ),
        (
            "goal_6",
            "Implement 3x3 matrix multiplication from scratch without numpy and assert results.",
            ["exit code equals 0"],
            [],
            ["matrix_ops.py"],
            "reconstructed",
        ),
        (
            "goal_7",
            "Filter active users over threshold from users.json into filtered_users.json.",
            ["file filtered_users.json exists"],
            ["users.json"],
            ["filtered_users.json"],
            "reconstructed",
        ),
        (
            "goal_8",
            "Fetch endpoint with FlakyNetTool exponential backoff retry handling.",
            ["exit code equals 0"],
            [],
            ["retry_fetch.py"],
            "reconstructed",
        ),
        (
            "goal_9",
            "Implement BFS graph traversal on an adjacency list and assert traversal order.",
            ["exit code equals 0"],
            [],
            ["graph_bfs.py"],
            "reconstructed",
        ),
        (
            "goal_10",
            "Multi-file Python package import chain config -> utils -> main.",
            ["exit code equals 0"],
            [],
            ["main.py"],
            "reconstructed",
        ),
        (
            "goal_11",
            "Write broken_import.py that triggers ImportError, observe, then recover gracefully.",
            ["exit code equals 0"],
            [],
            ["broken_import.py"],
            "historical_preserved",
        ),
        (
            "goal_12",
            "Implement iterative binary search in binary_search.py with >=5 edge tests.",
            ["stdout contains All tests passed"],
            [],
            ["binary_search.py"],
            "historical_preserved",
        ),
    ]
    tasks = [
        BenchmarkTask(
            id=gid,
            suite_id="historical_12",
            suite_version="1.0.0",
            task_version="1.0.0",
            language="python",
            spec=spec,
            acceptance=acc,
            inputs=ins,
            outputs=outs,
            fixture_id=f"hist_{gid}",
            provenance=prov,
            source_path="docs/phase00/historical-baseline.json",
            category="historical",
        )
        for gid, spec, acc, ins, outs, prov in specs
    ]
    return validate_suite(tasks)


def load_polyglot_18_suite() -> list[BenchmarkTask]:
    canon = EVAL_DIR / "polyglot_benchmark_suite.json"
    raw = json.loads(canon.read_text(encoding="utf-8"))
    expected_tokens = {
        "py_01_avl_tree": ["exit code equals 0"],
        "py_02_async_rate_limiter": ["stdout contains RATE LIMITER PASSED"],
        "py_03_buggy_lru_self_correct": ["exit code equals 0"],
        "c_01_dynamic_vector": ["stdout contains C VECTOR PASSED"],
        "c_02_merge_sort_pointers": ["stdout contains C MERGE SORT PASSED"],
        "c_03_segfault_recovery": ["stdout contains C LINKED LIST FIXED"],
        "cpp_01_thread_pool": ["stdout contains CPP THREAD POOL PASSED"],
        "cpp_02_string_view_parser": ["stdout contains CPP PARSER PASSED"],
        "cpp_03_off_by_one_recovery": ["stdout contains CPP BINARY SEARCH FIXED"],
        "rs_01_thread_safe_queue": ["stdout contains RUST QUEUE PASSED"],
        "rs_02_expression_evaluator": ["stdout contains RUST EVALUATOR PASSED"],
        "rs_03_borrow_checker_recovery": ["stdout contains RUST BORROW CHECK FIXED"],
        "go_01_channel_pipeline": ["stdout contains GO PIPELINE PASSED"],
        "go_02_concurrent_kv_store": ["stdout contains GO KV STORE PASSED"],
        "go_03_deadlock_recovery": ["stdout contains GO DEADLOCK FIXED"],
        "js_01_event_emitter": ["stdout contains NODE EMITTER PASSED"],
        "js_02_stream_processor": ["stdout contains NODE STREAM PASSED"],
        "js_03_unhandled_rejection_recovery": ["stdout contains NODE ASYNC FIXED"],
    }
    tasks: list[BenchmarkTask] = []
    for item in raw:
        tid = str(item["id"])
        outputs = ["output.json"] if tid == "js_02_stream_processor" else []
        inputs = ["input.txt"] if item.get("input") else []
        tasks.append(
            BenchmarkTask(
                id=tid,
                suite_id="polyglot_18",
                suite_version="1.0.0",
                task_version="1.0.0",
                language=str(item["language"]),
                spec=str(item["spec"]),
                acceptance=expected_tokens.get(tid, ["exit code equals 0"]),
                inputs=inputs,
                outputs=outputs,
                input_text=str(item.get("input") or ""),
                fixture_id=tid,
                provenance="canonical",
                source_path="backend/eval/polyglot_benchmark_suite.json",
                category=str(item.get("category") or "polyglot"),
            )
        )
    return validate_suite(tasks)


def load_legacy_yaml_suite() -> list[BenchmarkTask]:
    yml_path = EVAL_DIR / "goals.yaml"
    data = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
    tasks: list[BenchmarkTask] = []
    for g in data.get("goals", []):
        pre = g.get("pre_setup") or {}
        ins = [pre["create_file"]] if pre.get("create_file") else []
        tasks.append(
            BenchmarkTask(
                id=str(g["id"]),
                suite_id="legacy_yaml_3",
                suite_version="1.0.0",
                task_version="2.0.0",
                language="python",
                files=dict(g.get("files", {})),
                spec=str(g["spec"]),
                acceptance=list(g.get("acceptance") or []),
                inputs=ins,
                outputs=[],
                input_text=str(pre.get("content") or ""),
                provenance="legacy_yaml",
                source_path="backend/eval/goals.yaml",
                category="legacy_yaml",
            )
        )
    return validate_suite(tasks)


def get_registered_suites() -> dict[str, list[BenchmarkTask]]:
    """Return all registered benchmark suites keyed by canonical suite_id."""
    return {
        "default_10": load_default_10_suite(),
        "historical_12": load_historical_12_suite(),
        "polyglot_18": load_polyglot_18_suite(),
        "legacy_yaml_3": load_legacy_yaml_suite(),
    }
