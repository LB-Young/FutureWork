"""Resolve local file access, workspace boundaries and atomic file writes for built-in tools."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def workspace(config: dict) -> Path:
    """Resolve the configured workspace once for a tool invocation."""
    raw = Path(config["tool_runtime"]["workspace"]).expanduser()
    return (raw if raw.is_absolute() else config["home"] / raw).resolve()


READ_TOOLS = {"read_file", "find_files", "search_file_contents"}
WRITE_FIELDS = {"write": "file_path", "edit": "file_path", "save_webpage_as_markdown": "output_path"}


def local_path(root: Path, name: str) -> Path:
    """Use the workspace as the base for relative paths, including parent references."""
    return (root / Path(name).expanduser()).resolve()


def display_path(root: Path, path: Path) -> str:
    """Keep workspace results short and external results directly reusable."""
    return str(path.relative_to(root) if path.is_relative_to(root) else path)


def writable(config: dict, target: Path) -> bool:
    """Check a canonical target against the workspace and explicitly trusted directories."""
    roots = config["tool_runtime"].get("writable_roots", [])
    return target.is_relative_to(workspace(config)) or any(
        target.is_relative_to(Path(root).expanduser().resolve()) for root in roots
    )


def write_target(config: dict, name: str, approved_path: Path | None) -> Path:
    """Direct callers cannot write outside trusted roots without a matching approval."""
    target = local_path(workspace(config), name)
    if approved_path is not None:
        if target != approved_path:
            raise PermissionError("write destination changed after approval")
    elif not writable(config, target):
        raise PermissionError("writing outside authorized directories requires approval")
    return target


def within(root: Path, name: str) -> Path:
    """Reject traversal and symlinks outside the workspace."""
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise ValueError("path escapes the configured workspace")
    return target


def replace_file(path: Path, content: str) -> None:
    """Atomically replace a UTF-8 workspace file."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
