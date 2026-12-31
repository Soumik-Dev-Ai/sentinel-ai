"""Trusted offline benchmark fixtures with known-good and deliberately wrong pairs (T41)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TrustedFixture:
    fixture_id: str
    language: str
    filename: str
    inputs: dict[str, str]
    acceptance: list[Any]
    expected_outputs: list[str]
    good_files: dict[str, str]
    bad_files: dict[str, str]

    def digest(self) -> str:
        payload = json.dumps(
            {
                "id": self.fixture_id,
                "lang": self.language,
                "inputs": self.inputs,
                "acceptance": self.acceptance,
                "outputs": self.expected_outputs,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


TRUSTED_FIXTURES: dict[str, TrustedFixture] = {
    "csv_stats": TrustedFixture(
        fixture_id="csv_stats",
        language="python",
        filename="csv_analyzer.py",
        inputs={"data.csv": "name,score\na,10\nb,20\nc,30\n"},
        acceptance=[
            {
                "kind": "file_exists",
                "name": "stats_file",
                "target": "stats.txt",
                "trusted_source": "hidden_fixture",
            },
            {
                "kind": "numeric_tolerance",
                "name": "mean_stdout",
                "expected": 20.0,
                "tolerance": 1e-3,
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=["stats.txt"],
        good_files={
            "csv_analyzer.py": (
                "import csv, statistics\n"
                "with open('data.csv', encoding='utf-8') as f:\n"
                "    vals = [float(r['score']) for r in csv.DictReader(f)]\n"
                "mean = statistics.mean(vals)\n"
                "open('stats.txt', 'w', encoding='utf-8').write(f'mean={mean:.2f}\\n')\n"
                "print(mean)\n"
            )
        },
        bad_files={
            "csv_analyzer.py": (
                "open('stats.txt', 'w', encoding='utf-8').write('mean=99.00\\n')\n"
                "print(99.0)\n"
            )
        },
    ),
    "word_count": TrustedFixture(
        fixture_id="word_count",
        language="python",
        filename="word_freq.py",
        inputs={"essay.txt": "alpha beta alpha gamma alpha\n"},
        acceptance=[
            {
                "kind": "stdout_contains",
                "name": "alpha_count",
                "expected": "alpha:3",
                "trusted_source": "hidden_fixture",
            },
            {
                "kind": "file_exists",
                "name": "counts_file",
                "target": "counts.json",
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=["counts.json"],
        good_files={
            "word_freq.py": (
                "import json\n"
                "from collections import Counter\n"
                "words = open('essay.txt', encoding='utf-8').read().split()\n"
                "c = dict(Counter(words))\n"
                "open('counts.json', 'w', encoding='utf-8').write(json.dumps(c))\n"
                "print('alpha:' + str(c.get('alpha', 0)))\n"
            )
        },
        bad_files={
            "word_freq.py": "print('alpha:1')\n"
        },
    ),
    "named_json": TrustedFixture(
        fixture_id="named_json",
        language="python",
        filename="json_transform.py",
        inputs={
            "users.json": json.dumps(
                [
                    {"name": "Ada", "active": True, "score": 95},
                    {"name": "Lin", "active": False, "score": 99},
                    {"name": "Grace", "active": True, "score": 88},
                ]
            )
        },
        acceptance=[
            {
                "kind": "json_match",
                "name": "filtered_json",
                "target": "filtered_users.json",
                "expected": {"active_names": ["Ada", "Grace"]},
                "trusted_source": "hidden_fixture",
            }
        ],
        expected_outputs=["filtered_users.json"],
        good_files={
            "json_transform.py": (
                "import json\n"
                "rows = json.load(open('users.json', encoding='utf-8'))\n"
                "names = [r['name'] for r in rows if r.get('active')]\n"
                "json.dump({'active_names': names}, open('filtered_users.json', 'w'))\n"
                "print('DONE')\n"
            )
        },
        bad_files={
            "json_transform.py": (
                "import json\n"
                "json.dump({'active_names': ['Lin']}, open('filtered_users.json', 'w'))\n"
            )
        },
    ),
    "linked_list": TrustedFixture(
        fixture_id="linked_list",
        language="python",
        filename="linked_list.py",
        inputs={},
        acceptance=[
            {
                "kind": "stdout_contains",
                "name": "linked_stdout",
                "expected": "LINKED_OK",
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=[],
        good_files={
            "linked_list.py": (
                "class Node:\n"
                "    def __init__(self, v, nxt=None): self.v, self.nxt = v, nxt\n"
                "head = Node(1, Node(2, Node(3)))\n"
                "vals = []\n"
                "cur = head\n"
                "while cur:\n"
                "    vals.append(cur.v)\n"
                "    cur = cur.nxt\n"
                "assert vals == [1, 2, 3]\n"
                "print('LINKED_OK')\n"
            )
        },
        bad_files={
            "linked_list.py": "assert [1, 2] == [1, 2, 3]\n"
        },
    ),
    "import_chain": TrustedFixture(
        fixture_id="import_chain",
        language="python",
        filename="main.py",
        inputs={},
        acceptance=[
            {
                "kind": "import_check",
                "name": "import_utils",
                "target": "utils",
                "trusted_source": "hidden_fixture",
            },
            {
                "kind": "stdout_contains",
                "name": "chain_stdout",
                "expected": "CHAIN_55",
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=[],
        good_files={
            "cfg.py": "TARGET = 10\n",
            "utils.py": (
                "import cfg\n"
                "def fib_target():\n"
                "    a, b = 0, 1\n"
                "    for _ in range(cfg.TARGET):\n"
                "        a, b = b, a + b\n"
                "    return a\n"
            ),
            "main.py": "import utils\nprint('CHAIN_' + str(utils.fib_target()))\n",
        },
        bad_files={
            "cfg.py": "TARGET = 9\n",
            "utils.py": "import cfg\ndef fib_target(): return 42\n",
            "main.py": "import utils\nprint('CHAIN_' + str(utils.fib_target()))\n",
        },
    ),
    "error_recovery": TrustedFixture(
        fixture_id="error_recovery",
        language="python",
        filename="broken_import.py",
        inputs={},
        acceptance=[
            {
                "kind": "stdout_contains",
                "name": "fallback_stdout",
                "expected": "FALLBACK_OK",
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=[],
        good_files={
            "broken_import.py": (
                "try:\n"
                "    import nonexistent_optional_pkg\n"
                "except ImportError:\n"
                "    print('FALLBACK_OK')\n"
            )
        },
        bad_files={
            "broken_import.py": "import nonexistent_optional_pkg\nprint('FALLBACK_OK')\n"
        },
    ),
    "js_stream": TrustedFixture(
        fixture_id="js_stream",
        language="javascript",
        filename="stream_calc.js",
        inputs={"input.txt": "10,20,30\n"},
        acceptance=[
            {
                "kind": "file_exists",
                "name": "js_out_file",
                "target": "output.json",
                "trusted_source": "hidden_fixture",
            },
            {
                "kind": "json_match",
                "name": "js_out_json",
                "target": "output.json",
                "expected": {"min": 10, "max": 30, "avg": 20},
                "trusted_source": "hidden_fixture",
            },
        ],
        expected_outputs=["output.json"],
        good_files={
            "stream_calc.js": (
                "const fs = require('fs');\n"
                "const nums = fs.readFileSync('input.txt','utf8')"
                ".trim().split(/[,\\s]+/).map(Number);\n"
                "const sum = nums.reduce((a,b)=>a+b,0);\n"
                "fs.writeFileSync('output.json', JSON.stringify({"
                "min: Math.min(...nums), max: Math.max(...nums), avg: sum/nums.length}));\n"
                "console.log('NODE STREAM PASSED');\n"
            )
        },
        bad_files={
            "stream_calc.js": (
                "const fs = require('fs');\n"
                "fs.writeFileSync('output.json', JSON.stringify({min:0,max:0,avg:0}));\n"
            )
        },
    ),
}


def materialize_fixture(
    fixture: TrustedFixture,
    workspace: Path,
    *,
    variant: str = "good",
    include_inputs: bool = True,
) -> Path:
    """Populate a workspace cleanly with fixture inputs and either good or bad code."""
    workspace.mkdir(parents=True, exist_ok=True)
    if include_inputs:
        for rel, content in fixture.inputs.items():
            fp = workspace / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
    code_map = fixture.good_files if variant == "good" else fixture.bad_files
    for rel, content in code_map.items():
        fp = workspace / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    return workspace / fixture.filename


def run_fixture_check(
    fixture: TrustedFixture,
    workspace: Path,
    *,
    variant: str = "good",
    include_inputs: bool = True,
) -> dict[str, Any]:
    """Execute and independently verify one fixture variant via ExecutionService + checks."""
    from typing import cast

    from backend import config
    from backend.execution.worker import ExecutionService
    from backend.execution.workspace import RuntimeName, WorkspaceManifest
    from backend.verification.checks import evaluate_acceptance, gate_run_outcome
    from backend.verification.spec import compile_acceptance_spec

    target = materialize_fixture(
        fixture, workspace, variant=variant, include_inputs=include_inputs
    )
    files = fixture.good_files if variant == "good" else fixture.bad_files
    spec = compile_acceptance_spec(
        inputs=list(fixture.inputs.keys()),
        outputs=list(fixture.expected_outputs),
        trusted_checks=fixture.acceptance,
    )
    svc = ExecutionService()
    manifest = WorkspaceManifest(
        run_id=f"fixture-{fixture.fixture_id}",
        attempt_id=f"{variant}-{'in' if include_inputs else 'noin'}",
        runtime=cast(RuntimeName, fixture.language),
        entry_point=target.name,
        sources=sorted(files.keys()),
        inputs=list(fixture.inputs.keys()) if include_inputs else [],
        outputs=list(fixture.expected_outputs),
    )
    policy = config.default_execution_policy()
    res = svc.execute_workspace(workspace, manifest, policy=policy)
    report = evaluate_acceptance(
        spec,
        exec_ok=res.ok,
        exit_code=int(res.exit_code),
        stdout=res.stdout,
        stderr=res.stderr,
        workspace=workspace,
        artifacts=res.artifacts,
        execution_service=svc,
        policy=policy,
    )
    status, verif, reason = gate_run_outcome(
        exec_ok=res.ok,
        exec_status=res.status,
        report=report,
        spec=spec,
    )
    return {
        "fixture_id": fixture.fixture_id,
        "variant": variant,
        "digest": fixture.digest(),
        "status": status,
        "verification": verif,
        "reason": reason,
        "report": report.model_dump(),
    }
