"""Run against the built image, with no local execution fallback."""

from pathlib import Path
from tempfile import TemporaryDirectory

from backend.execution.limits import ResourceLimits
from backend.execution.worker import ExecutionPolicy, ExecutionService
from backend.execution.workspace import WorkspaceManifest

CASES = {
    "python": (
        "main.py",
        "import os, socket\n"
        "assert os.getuid() == 65534\n"
        "assert os.statvfs('/inputs').f_flag & os.ST_RDONLY\n"
        "assert all(name == 'lo' for _, name in socket.if_nameindex())\n"
        "assert 'OPENAI_API_KEY' not in os.environ\n"
        "print(42)",
    ),
    "javascript": ("main.js", "console.log(42)"),
    "c": ("main.c", '#include <stdio.h>\nint main(){puts("42");}'),
    "cpp": ("main.cpp", "#include <iostream>\nint main(){std::cout<<42;}"),
    "go": ("main.go", 'package main\nimport "fmt"\nfunc main(){fmt.Println(42)}'),
    "rust": ("main.rs", 'fn main(){println!("42");}'),
}


def main() -> None:
    service = ExecutionService()
    policy = ExecutionPolicy(
        resource_limits=ResourceLimits(
            wall_timeout_s=90, cpu_seconds=90, max_disk_bytes=256 * 1024 * 1024
        )
    )
    for runtime, (name, code) in CASES.items():
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / name).write_text(code)
            manifest = WorkspaceManifest(
                run_id="ci-worker",
                attempt_id=runtime,
                runtime=runtime,
                sources=[name],
                entry_point=name,
            )
            result = service.execute_workspace(root, manifest, policy)
            assert result.isolation_enforced and result.ok and result.cleanup_ok, result
            assert result.stdout.strip() == "42", result
            print(runtime, "passed")
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "test_job.py").write_text(
            "from pathlib import Path\ndef test_write():\n"
            "    Path('out.txt').write_text(Path('input.txt').read_text())\n"
        )
        (root / "input.txt").write_text("42")
        manifest = WorkspaceManifest(
            run_id="ci-worker",
            attempt_id="pytest",
            sources=["test_job.py"],
            entry_point="test_job.py",
            test_paths=["test_job.py"],
            inputs=["input.txt"],
            outputs=["out.txt"],
        )
        result = service.execute_workspace(root, manifest, policy, pytest_mode=True)
        assert result.isolation_enforced and result.ok and result.artifacts["out.txt"], result
        retained = result.artifacts["out.txt"].storage_path
        assert retained and retained.read_bytes() == b"42"
    for label, code in [
        ("timeout", "import time; time.sleep(20)"),
        ("quota", "open('a','wb').write(b'x'*700000);open('b','wb').write(b'x'*700000)"),
    ]:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text(code)
            manifest = WorkspaceManifest(
                run_id="ci-worker", attempt_id=label, sources=["main.py"], entry_point="main.py"
            )
            limited = ExecutionPolicy(
                resource_limits=ResourceLimits(wall_timeout_s=5, max_disk_bytes=1024**2)
            )
            result = service.execute_workspace(root, manifest, limited)
            assert result.isolation_enforced and not result.ok and result.cleanup_ok, result
            if label == "timeout":
                assert result.status == "timed_out", result
            else:
                assert "No space left" in result.stderr, result


if __name__ == "__main__":
    main()
