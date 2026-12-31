"""Reject increases in each Ruff rule count relative to Phase 00."""

import collections
import json
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[2]
result = subprocess.run(
    [
        str(
            Path(__import__("sys").executable).parent
            / ("ruff.exe" if __import__("os").name == "nt" else "ruff")
        ),
        "check",
        "backend",
        "--output-format=json",
    ],
    cwd=root,
    capture_output=True,
    text=True,
)
current = collections.Counter(row["code"] for row in json.loads(result.stdout))
budget = json.loads((root / "docs/phase00/lint-budget.json").read_text())
regressions = {rule: count for rule, count in current.items() if count > budget.get(rule, 0)}
print(json.dumps({"counts": current, "regressions": regressions}, indent=2))
raise SystemExit(bool(regressions))
