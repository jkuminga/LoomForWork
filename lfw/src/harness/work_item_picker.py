"""Shared JSON and timestamp helpers for web WorkItem selection."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


SCHEMA_VERSION = 1


class SelectionFileError(ValueError):
    """Raised when a picker request or result violates the file contract."""


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""

    return datetime.now(timezone.utc)


def format_timestamp(value: datetime) -> str:
    """Serialize one UTC timestamp in the selection-file format."""

    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_timestamp(value: object, field: str) -> datetime:
    """Parse a required UTC ISO timestamp from a selection file."""

    if not isinstance(value, str):
        raise SelectionFileError(f"{field} must be a string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise SelectionFileError(f"{field} must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise SelectionFileError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    """Atomically publish JSON so a reader never observes a partial file."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def read_json_object(path: Path) -> dict[str, Any]:
    """Read one JSON object or raise a contract-specific error."""

    try:
        with path.open(encoding="utf-8") as source:
            result = json.load(source)
    except (OSError, json.JSONDecodeError) as error:
        raise SelectionFileError(f"cannot read {path.name}") from error
    if not isinstance(result, dict):
        raise SelectionFileError(f"{path.name} must contain a JSON object")
    return result
