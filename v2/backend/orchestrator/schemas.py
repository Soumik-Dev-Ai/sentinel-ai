"""Local validation is mandatory even when a provider accepts JSON schemas."""

from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)


def safe_filename(value: str) -> str:
    if not value.strip() or PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise ValueError("Filename must be relative")
    if ".." in value.replace("\\", "/").split("/"):
        raise ValueError("Filename escapes workspace")
    return value


class PlanPath(BaseModel):
    model_config = ConfigDict(strict=True)
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    steps: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @field_validator("steps")
    @classmethod
    def nonempty_steps(cls, value: list[str]) -> list[str]:
        if any(not step.strip() for step in value):
            raise ValueError("Empty step")
        return value


class Subtask(BaseModel):
    model_config = ConfigDict(strict=True)
    id: str = Field(min_length=1)
    desc: str = Field(min_length=1)
    agent: Literal["coder", "executor", "critic"]
    model_tier: Literal["strategic", "coding", "fast_eval"] = "coding"
    filename: str | None = None
    test_mode: bool = False
    test_path: str | None = None
    force_rerun: bool = False
    nondeterministic: bool = False
    side_effecting: bool = False

    @field_validator("filename", "test_path")
    @classmethod
    def path(cls, value: str | None) -> str | None:
        return safe_filename(value) if value is not None else value


class CriticVerdict(BaseModel):
    correctness: StrictInt = Field(ge=0, le=10)
    edge_cases: StrictInt = Field(ge=0, le=10)
    acceptance: StrictInt = Field(ge=0, le=10)
    readability: StrictInt = Field(ge=0, le=10)
    total: StrictInt = Field(ge=0, le=100)
    passes: StrictBool
    verdict: Literal["ACCEPT", "REJECT"]
    issues: list[str] = Field(default_factory=list)
    fix_suggestions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self) -> "CriticVerdict":
        if self.passes != (self.verdict == "ACCEPT"):
            raise ValueError("Conflicting verdict")
        return self


class PathsResponse(BaseModel):
    paths: list[PlanPath] = Field(min_length=1)


class SubtasksResponse(BaseModel):
    subtasks: list[Subtask] = Field(min_length=1)
