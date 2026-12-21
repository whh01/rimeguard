"""Project-local scan defaults and portable, scan-root-relative exclusions."""

from __future__ import annotations

import tomllib
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath
from typing import Any

VALID_SCAN_FORMATS = frozenset({"rich", "json", "markdown", "md", "sarif"})
_BOOLS = {
    "smt",
    "harness",
    "branch_refinement",
    "lazy_load_exemption",
    "fail_on_violation",
    "fail_on_new",
    "show_info",
    "verbose",
}


def _string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def validate_excludes(patterns: list[str]) -> None:
    """Validate CLI and TOML patterns identically, including on an empty scan."""
    for pattern in patterns:
        if (
            not _string(pattern)
            or "\\" in pattern
            or PureWindowsPath(pattern).anchor
            or any(part in ("", ".", "..") for part in pattern.removesuffix("/").split("/"))
        ):
            raise ValueError("exclude requires relative POSIX patterns without . or .. segments")


def is_excluded(relative: str, patterns: list[str]) -> bool:
    """Match validated globs against a Lua file or any directory containing it."""
    parts = relative.split("/")
    for pattern in patterns:
        candidates = parts[:-1] if pattern.endswith("/") else parts
        segments = pattern.removesuffix("/").split("/")
        if len(segments) == 1:
            if any(fnmatchcase(part, segments[0]) for part in candidates):
                return True
            continue

        # Track matched path lengths. A full pattern matching a directory also
        # excludes its descendants. Avoid recursive backtracking on repeated **.
        lengths = {0}
        for segment in segments:
            if segment == "**":
                lengths = set(range(min(lengths), len(candidates) + 1))
            else:
                lengths = {
                    n + 1
                    for n in lengths
                    if n < len(candidates) and fnmatchcase(candidates[n], segment)
                }
            if not lengths:
                break
        if lengths:
            return True
    return False


def load_config(path: Path | None = None, *, disabled: bool = False) -> dict[str, Any]:
    """Load one file. Do not walk parents or trust config inside a scan target."""
    if disabled:
        if path is not None:
            raise ValueError("--config and --no-config are mutually exclusive")
        return {}

    explicit = path is not None
    if path is None:
        path = Path("rimeguard.toml")
        if not path.exists():
            path = Path("pyproject.toml")
            if not path.exists():
                return {}

    try:
        with path.open("rb") as stream:
            values = tomllib.load(stream)
    except (RecursionError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"Invalid TOML in {path.name}") from exc

    if path.name == "pyproject.toml":
        tool = values.get("tool", {})
        if not isinstance(tool, dict):
            raise ValueError("Expected [tool] table in pyproject.toml")
        if explicit and "rimeguard" not in tool:
            raise ValueError("Missing [tool.rimeguard] in pyproject.toml")
        values = tool.get("rimeguard", {})
        if not isinstance(values, dict):
            raise ValueError("Expected [tool.rimeguard] table in pyproject.toml")

    for key, value in values.items():
        if key in _BOOLS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        elif key == "format":
            if not _string(value) or value.lower() not in VALID_SCAN_FORMATS:
                raise ValueError("Invalid scan format")
            values[key] = value.lower()
        elif key in ("rules", "baseline"):
            if not _string(value):
                raise ValueError(f"{key} must be a nonempty path")
            values[key] = path.absolute().parent / value
        elif key in ("assume_absent", "exclude"):
            if not isinstance(value, list) or not all(_string(item) for item in value):
                raise ValueError(f"{key} must be an array of nonempty strings")
            if key == "exclude":
                validate_excludes(value)
        else:
            raise ValueError(f"Unknown scan option: {key}")
    if values.get("fail_on_violation") and values.get("fail_on_new"):
        raise ValueError("fail_on_violation and fail_on_new are mutually exclusive")
    return values
