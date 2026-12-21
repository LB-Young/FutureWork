"""Write a bounded UTF-8 file atomically at an authorized destination."""

from pathlib import Path

from futurework.abilities.tools.common import display_path, replace_file, workspace, write_target


def run(args: dict, config: dict, *, approved_path: Path | None = None) -> str:
    """Create or replace the selected file after validating the content size."""
    content = args["content"]
    if not isinstance(content, str) or len(content.encode("utf-8")) > config["tool_runtime"]["max_file_bytes"]:
        raise ValueError("content exceeds file limit")
    root = workspace(config)
    path = write_target(config, args["file_path"], approved_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, content)
    return f"Wrote {display_path(root, path)}"
