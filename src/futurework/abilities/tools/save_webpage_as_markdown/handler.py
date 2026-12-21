"""Fetch a public page and save its readable text as Markdown."""

from pathlib import Path

from futurework.abilities.tools.common import display_path, replace_file, workspace, write_target
from futurework.abilities.tools.fetch_webpage.handler import fetch_public


async def run(args: dict, config: dict, *, approved_path: Path | None = None) -> str:
    """Write a bounded Markdown capture after URL and target validation."""
    url = args["url"]
    content = await fetch_public(url, config)
    root = workspace(config)
    path = write_target(config, args.get("output_path") or "web-page.md", approved_path)
    if path.exists() and not args.get("overwrite", False):
        raise ValueError("output file already exists")
    markdown = f"# 网页内容\n\n来源：{url}\n\n{content}\n"
    if len(markdown.encode("utf-8")) > config["tool_runtime"]["max_file_bytes"]:
        raise ValueError("page exceeds file limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, markdown)
    return f"Saved {display_path(root, path)}"
