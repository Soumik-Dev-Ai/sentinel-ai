"""Workspace manifest validation, immutable snapshotting, and attempt staging."""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RuntimeName = Literal["python", "javascript", "c", "cpp", "rust", "go"]

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class ManifestValidationError(ValueError):
    """Raised when a workspace manifest, path, link, or size constraint fails."""


def normalize_logical_path(raw: str) -> str:
    """Normalize a workspace-relative POSIX path and reject unsafe constructs."""
    if not isinstance(raw, str) or not raw or not raw.strip():
        raise ManifestValidationError("Path must be a non-empty string")
    if "\x00" in raw:
        raise ManifestValidationError("NUL byte not allowed in path")
    trimmed = raw.strip()
    if trimmed.startswith(("/", "\\")) or trimmed.endswith(("/", "\\")):
        raise ManifestValidationError(f"Path must not start or end with a separator: {raw}")
    posix_candidate = trimmed.replace("\\", "/")
    if PurePosixPath(posix_candidate).is_absolute() or PureWindowsPath(trimmed).drive:
        raise ManifestValidationError(f"Absolute or drive-qualified path rejected: {raw}")
    parts = posix_candidate.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ManifestValidationError(f"Invalid path segment in: {raw}")
    if any(":" in p for p in parts):
        raise ManifestValidationError(f"Colon not allowed in relative segment: {raw}")
    return "/".join(parts)


def validate_identifier(raw: str, label: str = "id") -> str:
    if not isinstance(raw, str) or not _SAFE_ID_RE.match(raw):
        raise ManifestValidationError(f"Invalid {label}: must match {_SAFE_ID_RE.pattern}")
    return raw


class ManifestLimits(BaseModel):
    model_config = ConfigDict(strict=True)
    max_files: int = Field(default=64, ge=1)
    max_depth: int = Field(default=8, ge=1)
    max_file_bytes: int = Field(default=2 * 1024 * 1024, ge=1)
    max_total_bytes: int = Field(default=16 * 1024 * 1024, ge=1)
    max_output_bytes: int = Field(default=8 * 1024 * 1024, ge=1)


class WorkspaceManifest(BaseModel):
    model_config = ConfigDict(strict=True)
    schema_version: int = 1
    run_id: str
    attempt_id: str
    runtime: RuntimeName = "python"
    entry_point: str | None = None
    sources: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    test_paths: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class FileDigest:
    path: str
    byte_count: int
    sha256: str


@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    path: str
    byte_count: int
    sha256: str
    storage_path: Path | None = None


@dataclass
class WorkspaceSnapshot:
    manifest: WorkspaceManifest
    source_bytes: dict[str, bytes] = field(default_factory=dict)
    input_bytes: dict[str, bytes] = field(default_factory=dict)
    digests: dict[str, FileDigest] = field(default_factory=dict)


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


def ensure_no_escaping_links(root: Path, rel_path: str) -> Path:
    """Walk every path segment under root and reject symlinks or Windows junctions."""
    root_resolved = root.resolve()
    if _is_link_or_reparse(root):
        raise ManifestValidationError("Workspace root cannot be a symlink or junction")
    cur = root
    for seg in normalize_logical_path(rel_path).split("/"):
        cur = cur / seg
        if cur.exists() and _is_link_or_reparse(cur):
            raise ManifestValidationError(f"Symlink or junction rejected: {rel_path}")
    try:
        resolved = cur.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError) as exc:
        raise ManifestValidationError(f"Resolved path escapes workspace: {rel_path}") from exc
    return cur


def _normalize_unique(paths: list[str], label: str, max_depth: int) -> list[str]:
    normalized: list[str] = []
    seen_ci: dict[str, str] = {}
    for raw in paths:
        norm = normalize_logical_path(raw)
        if len(norm.split("/")) > max_depth:
            raise ManifestValidationError(f"{label} path exceeds max depth {max_depth}: {norm}")
        low = norm.lower()
        if low in seen_ci:
            raise ManifestValidationError(f"Duplicate/colliding {label} path: {norm}")
        seen_ci[low] = norm
        normalized.append(norm)
    return normalized


def validate_manifest(
    manifest: WorkspaceManifest,
    limits: ManifestLimits | None = None,
) -> WorkspaceManifest:
    """Normalize and validate structural constraints of a WorkspaceManifest."""
    lim = limits or ManifestLimits()
    if manifest.schema_version != 1:
        raise ManifestValidationError(f"Unsupported schema_version: {manifest.schema_version}")
    run_id = validate_identifier(manifest.run_id, "run_id")
    attempt_id = validate_identifier(manifest.attempt_id, "attempt_id")

    sources = _normalize_unique(manifest.sources, "source", lim.max_depth)
    inputs = _normalize_unique(manifest.inputs, "input", lim.max_depth)
    test_paths = _normalize_unique(manifest.test_paths, "test_path", lim.max_depth)
    outputs = _normalize_unique(manifest.outputs, "output", lim.max_depth)

    all_staged = sources + inputs
    if len(all_staged) > lim.max_files:
        raise ManifestValidationError(
            f"Staged file count {len(all_staged)} exceeds max_files={lim.max_files}"
        )

    staged_ci = {p.lower() for p in sources}
    for inp in inputs:
        if inp.lower() in staged_ci:
            raise ManifestValidationError(f"Colliding logical name across sources/inputs: {inp}")

    entry: str | None = None
    if manifest.entry_point is not None:
        entry = normalize_logical_path(manifest.entry_point)
        if entry not in sources:
            raise ManifestValidationError(
                f"Entry point '{entry}' must be present in manifest sources"
            )
    elif not test_paths:
        if len(sources) != 1:
            raise ManifestValidationError(
                "Ambiguous workspace: explicit entry_point is required when sources != 1"
            )
        entry = sources[0]

    for tp in test_paths:
        if tp not in sources and not any(s.startswith(f"{tp}/") for s in sources):
            raise ManifestValidationError(f"Test path '{tp}' missing from manifest sources")

    for out in outputs:
        out_low = out.lower()
        if out_low in {p.lower() for p in all_staged}:
            raise ManifestValidationError(f"Declared output cannot overwrite staged file: {out}")

    return WorkspaceManifest(
        schema_version=1,
        run_id=run_id,
        attempt_id=attempt_id,
        runtime=manifest.runtime,
        entry_point=entry,
        sources=sources,
        inputs=inputs,
        test_paths=test_paths,
        outputs=outputs,
    )


def _read_regular_checked(
    workspace: Path,
    rel_path: str,
    max_file_bytes: int,
    expected_digest: FileDigest | None = None,
) -> tuple[bytes, FileDigest]:
    path = ensure_no_escaping_links(workspace, rel_path)
    if not path.exists():
        raise ManifestValidationError(f"Declared file missing: {rel_path}")
    st_before = os.lstat(path)
    if not stat.S_ISREG(st_before.st_mode) or _is_link_or_reparse(path):
        raise ManifestValidationError(f"Declared file is not a regular file: {rel_path}")
    if st_before.st_size > max_file_bytes:
        raise ManifestValidationError(
            f"File '{rel_path}' ({st_before.st_size} B) exceeds limit {max_file_bytes} B"
        )
    data = path.read_bytes()
    st_after = os.lstat(path)
    if (
        len(data) > max_file_bytes
        or st_before.st_size != len(data)
        or st_after.st_size != len(data)
    ):
        raise ManifestValidationError(f"File '{rel_path}' changed or exceeded size during read")
    digest_hex = hashlib.sha256(data).hexdigest()
    digest = FileDigest(path=rel_path, byte_count=len(data), sha256=digest_hex)
    if expected_digest is not None and (
        digest.byte_count != expected_digest.byte_count
        or digest.sha256 != expected_digest.sha256
    ):
        raise ManifestValidationError(
            f"File '{rel_path}' changed between validation and staging"
        )
    return data, digest


def snapshot_workspace(
    workspace: Path,
    manifest: WorkspaceManifest,
    limits: ManifestLimits | None = None,
    expected_digests: dict[str, FileDigest] | None = None,
) -> WorkspaceSnapshot:
    """Validate manifest, read all declared files into an immutable snapshot."""
    lim = limits or ManifestLimits()
    clean = validate_manifest(manifest, limits=lim)
    source_bytes: dict[str, bytes] = {}
    input_bytes: dict[str, bytes] = {}
    digests: dict[str, FileDigest] = {}
    total_bytes = 0

    for rel in clean.sources:
        data, dig = _read_regular_checked(
            workspace,
            rel,
            lim.max_file_bytes,
            expected_digests.get(rel) if expected_digests else None,
        )
        total_bytes += dig.byte_count
        if total_bytes > lim.max_total_bytes:
            raise ManifestValidationError(
                f"Aggregate input size exceeds max_total_bytes={lim.max_total_bytes}"
            )
        source_bytes[rel] = data
        digests[rel] = dig

    for rel in clean.inputs:
        data, dig = _read_regular_checked(
            workspace,
            rel,
            lim.max_file_bytes,
            expected_digests.get(rel) if expected_digests else None,
        )
        total_bytes += dig.byte_count
        if total_bytes > lim.max_total_bytes:
            raise ManifestValidationError(
                f"Aggregate input size exceeds max_total_bytes={lim.max_total_bytes}"
            )
        input_bytes[rel] = data
        digests[rel] = dig

    return WorkspaceSnapshot(
        manifest=clean,
        source_bytes=source_bytes,
        input_bytes=input_bytes,
        digests=digests,
    )


def _remove_readonly(func, path, _exc) -> None:  # type: ignore[no-untyped-def]
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _fs_segment(raw: str) -> str:
    """Replace identifier colons so staging/artifact paths work on Windows and Docker mounts."""
    return raw.replace(":", "__")


class WorkspaceStager:
    """Manages fresh per-attempt staging dirs and atomic declared-output publishing."""

    def __init__(
        self,
        staging_root: Path | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        base = staging_root or Path(tempfile.gettempdir()) / "sentinel_staging"
        art = artifacts_root or Path(tempfile.gettempdir()) / "sentinel_artifacts"
        self.staging_root = Path(base)
        self.artifacts_root = Path(art)

    def attempt_dir(self, manifest: WorkspaceManifest) -> Path:
        run_id = validate_identifier(manifest.run_id, "run_id")
        attempt_id = validate_identifier(manifest.attempt_id, "attempt_id")
        return self.staging_root / _fs_segment(run_id) / _fs_segment(attempt_id)

    def stage(self, snapshot: WorkspaceSnapshot) -> Path:
        manifest = snapshot.manifest
        attempt_dir = self.attempt_dir(manifest)
        if attempt_dir.exists():
            self.cleanup(attempt_dir)
        attempt_dir.mkdir(parents=True, exist_ok=False)

        for rel, data in {**snapshot.source_bytes, **snapshot.input_bytes}.items():
            dest = attempt_dir / PurePosixPath(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            expected = snapshot.digests[rel]
            actual = dest.read_bytes()
            if (
                len(actual) != expected.byte_count
                or hashlib.sha256(actual).hexdigest() != expected.sha256
            ):
                raise ManifestValidationError(f"Staged verification mismatch for {rel}")

        for out_rel in manifest.outputs:
            out_parent = (attempt_dir / PurePosixPath(out_rel)).parent
            out_parent.mkdir(parents=True, exist_ok=True)

        return attempt_dir

    def collect_outputs(
        self,
        attempt_dir: Path,
        manifest: WorkspaceManifest,
        limits: ManifestLimits | None = None,
    ) -> dict[str, ArtifactRecord]:
        """Collect only declared regular outputs and publish atomically under run/attempt IDs."""
        lim = limits or ManifestLimits()
        records: dict[str, ArtifactRecord] = {}
        if not manifest.outputs or not attempt_dir.exists():
            return records

        run_art_dir = (
            self.artifacts_root / _fs_segment(manifest.run_id) / _fs_segment(manifest.attempt_id)
        )
        total_out = 0
        for rel in manifest.outputs:
            src_path = ensure_no_escaping_links(attempt_dir, rel)
            if not src_path.exists():
                continue
            st = os.lstat(src_path)
            if not stat.S_ISREG(st.st_mode) or _is_link_or_reparse(src_path):
                raise ManifestValidationError(f"Declared output is not a regular file: {rel}")
            if st.st_size > lim.max_file_bytes:
                raise ManifestValidationError(
                    f"Output '{rel}' exceeds max_file_bytes={lim.max_file_bytes}"
                )
            data = src_path.read_bytes()
            total_out += len(data)
            if total_out > lim.max_output_bytes:
                raise ManifestValidationError(
                    f"Total outputs exceed max_output_bytes={lim.max_output_bytes}"
                )
            digest = hashlib.sha256(data).hexdigest()
            artifact_id = hashlib.sha256(
                f"{manifest.run_id}:{manifest.attempt_id}:{rel}:{digest}".encode()
            ).hexdigest()[:24]

            run_art_dir.mkdir(parents=True, exist_ok=True)
            dest = run_art_dir / PurePosixPath(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".art_", dir=dest.parent)
            try:
                os.write(fd, data)
                os.close(fd)
                os.replace(tmp_name, dest)
            except Exception:
                with contextlib.suppress(OSError):
                    os.close(fd)
                Path(tmp_name).unlink(missing_ok=True)
                raise

            records[rel] = ArtifactRecord(
                artifact_id=artifact_id,
                path=rel,
                byte_count=len(data),
                sha256=digest,
                storage_path=dest,
            )
        return records

    @staticmethod
    def cleanup(attempt_dir: Path) -> None:
        """Idempotently clean up an attempt directory."""
        if attempt_dir.exists():
            shutil.rmtree(attempt_dir, onexc=_remove_readonly)


_SKIP_DIRS = {".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache", ".git", "node_modules"}
_SOURCE_EXTS = {
    ".py",
    ".pyi",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".c",
    ".h",
    ".cpp",
    ".cc",
    ".cxx",
    ".hpp",
    ".rs",
    ".go",
    ".sh",
}


def discover_workspace_files(
    workspace: Path,
    extra_ignore_roots: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Discover safe relative source and input files inside workspace."""
    if not workspace.exists():
        return [], []
    if _is_link_or_reparse(workspace):
        raise ManifestValidationError("Workspace root cannot be a symlink or junction")
    sources: list[str] = []
    inputs: list[str] = []
    ignore = _SKIP_DIRS | (extra_ignore_roots or set())
    for root, dirs, files in os.walk(workspace, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in ignore)
        for d in dirs:
            dp = Path(root) / d
            if _is_link_or_reparse(dp):
                raise ManifestValidationError(f"Symlink directory rejected: {d}")
        for fname in sorted(files):
            fp = Path(root) / fname
            if _is_link_or_reparse(fp):
                raise ManifestValidationError(f"Symlink file rejected: {fname}")
            rel = normalize_logical_path(str(fp.relative_to(workspace)))
            if fp.suffix.lower() in _SOURCE_EXTS:
                sources.append(rel)
            else:
                inputs.append(rel)
    return sources, inputs


def build_manifest_from_workspace(
    workspace: Path,
    run_id: str,
    attempt_id: str,
    runtime: RuntimeName = "python",
    entry_point: str | None = None,
    test_paths: list[str] | None = None,
    outputs: list[str] | None = None,
    limits: ManifestLimits | None = None,
) -> WorkspaceManifest:
    """Construct and validate a WorkspaceManifest from existing workspace files."""
    sources, inputs = discover_workspace_files(workspace)
    norm_entry = normalize_logical_path(entry_point) if entry_point else None
    if norm_entry and norm_entry not in sources and (workspace / norm_entry).is_file():
        sources.append(norm_entry)
    raw = WorkspaceManifest(
        schema_version=1,
        run_id=run_id,
        attempt_id=attempt_id,
        runtime=runtime,
        entry_point=norm_entry,
        sources=sources,
        inputs=inputs,
        test_paths=list(test_paths or []),
        outputs=list(outputs or []),
    )
    return validate_manifest(raw, limits=limits)
