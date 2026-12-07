"""Load explicitly approved, user-owned Tool scripts from the abilities directory."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import tomllib
from pathlib import Path


SAFE_ID = re.compile(r"^[a-z][a-z0-9_]*$")
TYPES = {"string", "integer", "boolean", "array", "object"}


def discover_user_tools(home: Path) -> dict[str, dict]:
    """Validate manifests without importing user scripts during discovery."""
    root = home / "abilities" / "tools"
    catalog = {}
    if not root.is_dir():
        return catalog
    if root.is_symlink() or not root.resolve().is_relative_to(home.resolve()):
        raise ValueError("user Tool directory escapes the selected home")
    for directory in root.iterdir():
        manifest = directory / "manifest.toml"
        if not directory.is_dir() or not manifest.is_file() or directory.is_symlink() or manifest.is_symlink():
            continue
        with manifest.open("rb") as source:
            item = tomllib.load(source)
        name = item.get("id")
        if not isinstance(name, str) or not SAFE_ID.fullmatch(name) or name != directory.name:
            raise ValueError("invalid user Tool ID")
        if item.get("enabled") is not True:
            continue
        script = directory / "handler.py"
        if not script.is_file() or script.is_symlink() or not script.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"missing or unsafe Tool script: {name}")
        description = item.get("description")
        properties = item.get("properties", {})
        required = item.get("required", [])
        if (not isinstance(description, str) or not description.strip() or
                not isinstance(properties, dict) or not isinstance(required, list) or
                not set(required).issubset(properties) or
                any(not SAFE_ID.fullmatch(key) or not isinstance(value, dict) or
                    value.get("type") not in TYPES for key, value in properties.items())):
            raise ValueError(f"invalid user Tool schema: {name}")
        catalog[name] = {"description": description, "properties": properties,
                         "required": required, "path": script}
    return catalog


async def invoke_user_tool(item: dict, args: dict, config: dict) -> str:
    """Run approved user code in a cancellable child process, outside the server loop."""
    payload = json.dumps({"args": args, "config": config}, ensure_ascii=False, default=str).encode()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "futurework.extension_system.user_tool_worker", str(item["path"]),
        cwd=config["home"] / "workspace", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await process.communicate(payload)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if len(output) > config["tool_execution"]["max_output_chars"] * 4:
        raise ValueError("user Tool returned excessive output")
    try:
        result = json.loads(output)
    except (ValueError, UnicodeDecodeError) as error:
        raise RuntimeError("user Tool returned invalid output") from error
    if process.returncode or not result.get("ok"):
        raise RuntimeError(result.get("error", "user Tool failed"))
    if not isinstance(result.get("result"), str):
        raise ValueError("user Tool must return text")
    return result["result"]
