"""Shared validation primitives for Scene and transform schemas."""
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Issue:
    field: str
    reason: str
    source: str | None = None


class SceneError(ValueError):
    """Public local contract error; ordinary task failure is not this exception."""
    def __init__(self, code: str, field: str, reason: str, source: Path | None = None):
        self.code = code
        self.message = f"{field}: {reason}"
        self.issues = (Issue(field, reason, str(source) if source is not None else None),)
        self.effect = "not_started"
        super().__init__(self.message)


def _keys(value: Any, required: set[str], optional: set[str], field: str) -> None:
    if not isinstance(value, Mapping):
        raise SceneError("SCENE_INVALID", field, "expected a JSON object")
    missing = required - value.keys()
    extra = value.keys() - required - optional
    if missing or extra:
        raise SceneError("SCENE_INVALID", field, f"missing fields {sorted(missing)}; unknown fields {sorted(extra)}")


def _id(value: Any, field: str) -> None:
    if (not isinstance(value, str) or not value or value in (".", "..")
            or any(c.isspace() or ord(c) < 32 or c in "/\\" for c in value)):
        raise SceneError("SCENE_INVALID", field, "expected a nonempty ID, independent of filesystem paths")
