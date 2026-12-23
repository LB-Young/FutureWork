"""Discover script backed tools from each bundled Skill's own manifest and scripts directory."""

from __future__ import annotations

import importlib.util
import inspect
import re
import tomllib
from importlib.resources import files


NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def discover_skill_tools() -> dict[str, dict]:
    """Return declarative tools without importing any Skill script during discovery."""
    catalog = {}
    root = files("futurework").joinpath("abilities", "skills")
    for skill in root.iterdir():
        manifest = skill.joinpath("manifest.toml")
        if not manifest.is_file():
            continue
        with manifest.open("rb") as source:
            definition = tomllib.load(source)
        if not definition.get("enabled", False):
            continue
        for tool in definition.get("tools", []):
            name, script, function = tool["name"], tool["script"], tool["function"]
            if not NAME.fullmatch(name) or not NAME.fullmatch(function) or "/" in script or \
               not re.fullmatch(r"[a-z][a-z0-9_]*\.py", script):
                raise ValueError(f"invalid Skill tool declaration: {skill.name}")
            path = skill.joinpath("scripts", script)
            if not path.is_file() or name in catalog:
                raise ValueError(f"missing or duplicate Skill tool: {name}")
            if not isinstance(tool.get("description"), str) or not tool["description"] or \
               not isinstance(tool.get("properties"), dict) or not isinstance(tool.get("required"), list) or \
               not set(tool["required"]).issubset(tool["properties"]):
                raise ValueError(f"invalid Skill tool schema: {name}")
            if type(tool.get("approval_required", False)) is not bool or type(tool.get("retry_safe", False)) is not bool or \
               type(tool.get("timeout_seconds", 1)) is not int or tool.get("timeout_seconds", 1) <= 0:
                raise ValueError(f"invalid Skill tool execution policy: {name}")
            catalog[name] = {**tool, "path": path, "skill": skill.name}
    return catalog


SKILL_TOOLS = discover_skill_tools()


def _load_script(name: str):
    """Load only the selected Skill's script and call its declared entry point."""
    tool = SKILL_TOOLS[name]
    spec = importlib.util.spec_from_file_location(f"futurework_skill_{name}", str(tool["path"]))
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load Skill tool: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_skill_tool(name: str, args: dict, config: dict) -> None:
    """Run an optional read-only validator from the bundled Skill before review."""
    if validator := SKILL_TOOLS.get(name, {}).get("validator"):
        getattr(_load_script(name), validator)(args, config)


async def invoke_skill_tool(name: str, args: dict, config: dict) -> str:
    """Execute the declared Skill handler only after authorization."""
    result = getattr(_load_script(name), SKILL_TOOLS[name]["function"])(args, config)
    return await result if inspect.isawaitable(result) else result
