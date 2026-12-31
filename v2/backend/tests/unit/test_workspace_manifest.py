"""Unit tests for T13: WorkspaceManifest validation, path safety, limits, and TOCTOU checks."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.execution.workspace import (
    ManifestLimits,
    ManifestValidationError,
    WorkspaceManifest,
    ensure_no_escaping_links,
    normalize_logical_path,
    snapshot_workspace,
    validate_manifest,
)


def _mk_manifest(workspace: Path) -> WorkspaceManifest:
    (workspace / "src").mkdir(parents=True, exist_ok=True)
    (workspace / "data").mkdir(parents=True, exist_ok=True)
    (workspace / "src" / "helper.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (workspace / "src" / "main.py").write_text(
        "from helper import add\nprint(add(2, 3))\n", encoding="utf-8"
    )
    (workspace / "data" / "input.txt").write_bytes(b"hello\n")
    (workspace / "data" / "nums.csv").write_text("1,2,3\n", encoding="utf-8")
    return WorkspaceManifest(
        run_id="run-01",
        attempt_id="att-01",
        runtime="python",
        entry_point="src/main.py",
        sources=["src/helper.py", "src/main.py"],
        inputs=["data/input.txt", "data/nums.csv"],
        outputs=["out/result.txt", "out/stats.txt"],
    )


def test_valid_nested_manifest_and_snapshot_digests(tmp_path: Path) -> None:
    manifest = _mk_manifest(tmp_path)
    snap = snapshot_workspace(tmp_path, manifest)

    assert snap.manifest.entry_point == "src/main.py"
    assert snap.digests["src/main.py"].byte_count == (tmp_path / "src" / "main.py").stat().st_size
    assert len(snap.digests["data/nums.csv"].sha256) == 64
    assert snap.input_bytes["data/input.txt"] == b"hello\n"


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.txt",
        "src/../../etc/passwd",
        "/etc/passwd",
        "\\server\\share\\file.txt",
        "C:\\temp\\evil.py",
        "D:/work/main.py",
        "src/\x00main.py",
        "src/",
        "src//main.py",
        "src/./main.py",
        "foo:bar.py",
        "",
    ],
)
def test_normalize_rejects_unsafe_paths(bad_path: str) -> None:
    with pytest.raises(ManifestValidationError):
        normalize_logical_path(bad_path)


def test_rejects_escaping_symlink_or_reparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    link = ws / "leak.py"

    created_real_symlink = False
    try:
        os.symlink(outside, link)
        created_real_symlink = True
    except OSError:
        link.write_text("print('placeholder')", encoding="utf-8")

    if created_real_symlink:
        manifest = WorkspaceManifest(
            run_id="r1",
            attempt_id="a1",
            entry_point="leak.py",
            sources=["leak.py"],
        )
        with pytest.raises(ManifestValidationError, match="Symlink|junction"):
            snapshot_workspace(ws, manifest)
    else:
        import backend.execution.workspace as ws_mod

        monkeypatch.setattr(ws_mod, "_is_link_or_reparse", lambda p: p.name == "leak.py")
        with pytest.raises(ManifestValidationError, match="Symlink|junction"):
            ensure_no_escaping_links(ws, "leak.py")


def test_rejects_ambiguous_missing_entry_point_when_multiple_sources() -> None:
    manifest = WorkspaceManifest(
        run_id="r1",
        attempt_id="a1",
        sources=["a.py", "b.py"],
        entry_point=None,
    )
    with pytest.raises(ManifestValidationError, match="entry_point"):
        validate_manifest(manifest)


def test_rejects_missing_input_or_case_collision(tmp_path: Path) -> None:
    manifest = _mk_manifest(tmp_path)
    missing_in = manifest.model_copy(update={"inputs": ["data/missing.csv"]})
    with pytest.raises(ManifestValidationError, match="Declared file missing"):
        snapshot_workspace(tmp_path, missing_in)

    collision = WorkspaceManifest(
        run_id="r1",
        attempt_id="a1",
        entry_point="src/Main.py",
        sources=["src/Main.py"],
        inputs=["src/main.py"],
    )
    with pytest.raises(ManifestValidationError, match="Colliding logical name"):
        validate_manifest(collision)


def test_size_count_and_depth_limit_boundaries(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x" * 16)
    (tmp_path / "b.txt").write_bytes(b"y" * 16)
    manifest = WorkspaceManifest(
        run_id="r1",
        attempt_id="a1",
        entry_point="a.py",
        sources=["a.py"],
        inputs=["b.txt"],
    )

    # Exact file and total byte boundary succeeds.
    exact_lim = ManifestLimits(max_files=2, max_depth=1, max_file_bytes=16, max_total_bytes=32)
    snap = snapshot_workspace(tmp_path, manifest, limits=exact_lim)
    assert snap.digests["a.py"].byte_count == 16

    # File byte limit + 1 fails.
    (tmp_path / "a.py").write_bytes(b"x" * 17)
    with pytest.raises(ManifestValidationError, match="exceeds limit"):
        snapshot_workspace(tmp_path, manifest, limits=exact_lim)

    # Restore size, verify total bytes limit + 1 fails.
    (tmp_path / "a.py").write_bytes(b"x" * 16)
    tight_total = ManifestLimits(max_files=2, max_depth=1, max_file_bytes=16, max_total_bytes=31)
    with pytest.raises(ManifestValidationError, match="max_total_bytes"):
        snapshot_workspace(tmp_path, manifest, limits=tight_total)

    # Too many files fails.
    tight_count = ManifestLimits(max_files=1, max_depth=1, max_file_bytes=16, max_total_bytes=32)
    with pytest.raises(ManifestValidationError, match="Staged file count"):
        validate_manifest(manifest, limits=tight_count)

    # Exceeding depth limit fails.
    deep_manifest = WorkspaceManifest(
        run_id="r1",
        attempt_id="a1",
        entry_point="d1/d2/d3/main.py",
        sources=["d1/d2/d3/main.py"],
    )
    with pytest.raises(ManifestValidationError, match="max depth"):
        validate_manifest(deep_manifest, limits=ManifestLimits(max_depth=3))


def test_toctou_modification_detected_between_validation_and_staging(tmp_path: Path) -> None:
    manifest = _mk_manifest(tmp_path)
    initial = snapshot_workspace(tmp_path, manifest)

    # Mutate file content after validation snapshot was taken.
    (tmp_path / "src" / "main.py").write_text("print('mutated')\n", encoding="utf-8")
    with pytest.raises(ManifestValidationError, match="changed between validation and staging"):
        snapshot_workspace(tmp_path, manifest, expected_digests=initial.digests)
