"""Shared destination checks and atomic replacement for CLI exports."""

from __future__ import annotations

import stat
from collections.abc import Iterable
from pathlib import Path
from tempfile import NamedTemporaryFile


def _check_destination(path: Path) -> None:
    # Reject even dangling symlinks. Replacing one would silently detach it.
    if path.suffix.lower() in {".lua", ".toml", ".yaml", ".yml"}:
        raise ValueError("Refusing to overwrite Lua source, configuration or rules")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Output must be a regular file without symbolic or hard links")


def validate_outputs(*outputs: Path | None, inputs: Iterable[Path | None]) -> None:
    """Check all destinations before writing any file, including aliased inputs."""
    seen: set[str] = set()
    existing = []
    for path in outputs:
        if path is None:
            continue
        _check_destination(path)
        # Different spellings may refer to the same new file on macOS/Windows.
        resolved = str(path.resolve()).casefold()
        if resolved in seen:
            raise ValueError("Output files must be different")
        seen.add(resolved)
        if path.exists():
            if any(path.samefile(other) for other in existing):
                raise ValueError("Output files must be different")
            existing.append(path)
    if existing:
        for source in inputs:
            if source and source.exists() and any(source.samefile(out) for out in existing):
                raise ValueError("Refusing to overwrite an input file")


def atomic_write(path: Path, text: str) -> None:
    """Replace only after a complete UTF-8 write, leaving prior contents on failure."""
    _check_destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(text.encode("utf-8"))
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
