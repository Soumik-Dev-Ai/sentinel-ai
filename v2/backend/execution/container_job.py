"""Run one compile/execute sequence on a private, quota-limited tmpfs."""

import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path


def main(inputs: Path = Path("/inputs")) -> int:
    commands, outputs, limit = json.loads(sys.argv[1])
    root = Path.cwd().resolve()
    for source in inputs.rglob("*"):
        dest = root / source.relative_to(inputs)
        if source.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
    (root / ".scratch").mkdir(exist_ok=True)
    for command in commands:
        result = subprocess.run(command, check=False)
        if result.returncode:
            return 125 if command != commands[-1] else result.returncode
    if outputs:
        files = {}
        for name in outputs:
            path = root / name
            if not path.exists():
                continue
            if path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
                return 126
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
            limit -= len(data)
            if limit < 0:
                return 126
            files[name] = base64.b64encode(data).decode("ascii")
        print("\nSENTINEL_OUTPUTS=" + json.dumps(files, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
