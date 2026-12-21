"""Find local files by a bounded glob pattern."""

from itertools import islice
from pathlib import Path

from futurework.abilities.tools.common import display_path, local_path, workspace


def run(args: dict, config: dict) -> str:
    """List matching files under the requested directory."""
    settings = config["tool_runtime"]
    pattern = args["pattern"]
    if not isinstance(pattern, str) or len(pattern) > settings["max_pattern_chars"] or ".." in Path(pattern).parts or Path(pattern).is_absolute():
        raise ValueError("invalid glob")
    root = workspace(config)
    search_root = local_path(root, args.get("path", "."))
    if not search_root.is_dir():
        raise NotADirectoryError(str(search_root))
    matches = (path for path in islice(search_root.glob(pattern), settings["max_scanned_files"])
               if path.is_file())
    count = max(1, min(int(args.get("limit", settings["max_matches"])), settings["max_matches"]))
    return "\n".join(display_path(root, path) for path in islice(matches, count))
