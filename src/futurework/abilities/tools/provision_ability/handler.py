"""Inspect installed capabilities or create one approved local Tool, MCP, or Workflow."""

from __future__ import annotations

import ast
import json
import re
import shutil
from pathlib import Path

import tomlkit

from futurework.extension_system.user_tools import SAFE_ID, TYPES, discover_user_tools
from futurework.extension_system.mcp_client import MCPClient
from futurework.extension_system.workflow_runner import WorkflowRunner
from futurework.kinds import ASSISTANT


async def run(args: dict, config: dict, agent_service=None) -> str:
    """Create exactly one capability per approved call and publish it to this process."""
    home = Path(config["home"])
    operation = args.get("operation")
    if operation == "inspect":
        if set(args) != {"operation"}:
            raise ValueError("inspect takes no other fields")
        installed = config["installed_extensions"]
        def identifiers(kind: str) -> list[str]:
            return sorted({Path(path).stem if kind == "mcp" and Path(path).name != "manifest.toml"
                           else Path(path).parent.name for path in installed.get(kind, [])})
        return json.dumps({
            "tools": config["permissions"]["available_tools"],
            "skills": identifiers("skills"),
            "mcp": identifiers("mcp"),
            "workflows": identifiers("workflows"),
        }, ensure_ascii=False)
    if operation != "create" or set(args) != {"operation", "kind", "id", "spec"}:
        raise ValueError("create requires kind, id and spec")
    kind, name, definition = args["kind"], args["id"], args["spec"]
    if kind not in {"tool", "mcp", "workflow"} or not isinstance(name, str) or not SAFE_ID.fullmatch(name):
        raise ValueError("invalid capability kind or ID")
    if not isinstance(definition, dict):
        raise ValueError("capability spec must be an object")
    extension_kind = "workflows" if kind == "workflow" else kind
    if kind != "tool" and any((Path(path).stem if kind == "mcp" and Path(path).name != "manifest.toml"
                               else Path(path).parent.name) == name
                              for path in config["installed_extensions"].get(extension_kind, [])):
        raise ValueError("capability ID already exists")
    if kind == "tool":
        from futurework.runtime.tool_dispatch import SCHEMAS
        if name in SCHEMAS or name in config["user_tools"]:
            raise ValueError("Tool ID already exists")
        description, script = definition.get("description"), definition.get("script")
        properties, required = definition.get("properties", {}), definition.get("required", [])
        if (not isinstance(description, str) or not description.strip() or
                not isinstance(script, str) or not script.strip() or
                not isinstance(properties, dict) or not isinstance(required, list) or
                not set(required).issubset(properties) or
                any(not isinstance(key, str) or not SAFE_ID.fullmatch(key) or
                    not isinstance(value, dict) or value.get("type") not in TYPES
                    for key, value in properties.items())):
            raise ValueError("invalid Tool description, script or schema")
        parsed_script = ast.parse(script)
        if not ast.get_docstring(parsed_script):
            raise ValueError("Tool script must start with a module description")
        if not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run"
                   and len(node.args.args) == 2 for node in parsed_script.body):
            raise ValueError("Tool script must define run(args, config)")
        payload = {"schema_version": 1, "id": name, "kind": "tool", "enabled": True,
                   "description": description, "properties": properties, "required": required}
        directory = home / "abilities" / "tools" / name
        files = {"manifest.toml": tomlkit.dumps(payload), "handler.py": script}
    elif kind == "mcp":
        command = definition.get("command")
        argv, env = definition.get("args", []), definition.get("env", [])
        if (not isinstance(command, str) or not command.strip() or
                not isinstance(argv, list) or any(not isinstance(value, str) for value in argv) or
                not isinstance(env, list) or any(not isinstance(value, str) or
                    not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) for value in env)):
            raise ValueError("invalid MCP command, arguments or environment names")
        payload = {"schema_version": 1, "id": name, "kind": "mcp", "enabled": True,
                   "command": command, "args": argv, "env": env}
        directory = home / "abilities" / "mcp" / name
        files = {"manifest.toml": tomlkit.dumps(payload)}
    else:
        steps = definition.get("steps")
        payload = {"schema_version": 1, "id": name, "kind": "workflow", "enabled": True,
                   "steps": steps}
        WorkflowRunner(home, config["workflow"])._validate(payload, name)
        if agent_service is None or any(not (agent := agent_service.database.agent(step["agent_id"])) or
                                        agent["status"] != "active" for step in steps):
            raise ValueError("Workflow references an unavailable friend")
        directory = home / "abilities" / "workflows" / name
        files = {"workflow.toml": tomlkit.dumps(payload)}
    if directory.exists() or directory.is_symlink():
        raise FileExistsError(f"capability {name} already exists")
    directory.mkdir(parents=True, mode=0o700)
    try:
        for filename, content in files.items():
            (directory / filename).write_text(content, encoding="utf-8")
        if kind == "tool":
            installed = discover_user_tools(home)[name]
        elif kind == "mcp":
            from futurework.environment import ensure_environment_file
            ensure_environment_file(home)
            await MCPClient(home, config["mcp"]).list_tools(name)
        else:
            WorkflowRunner(home, config["workflow"]).load(name)
    except Exception:
        shutil.rmtree(directory)
        raise
    if kind == "tool":
        config["user_tools"][name] = installed
        config["permissions"]["available_tools"].append(name)
        config["tool_execution"]["require_approval_for"].append(name)
    else:
        path = directory / ("manifest.toml" if kind == "mcp" else "workflow.toml")
        config["installed_extensions"]["mcp" if kind == "mcp" else "workflows"].append(str(path.relative_to(home)))
    from futurework.environment import ensure_environment_file
    ensure_environment_file(home)
    return json.dumps({"id": name, "kind": kind, "path": str(directory),
                       "enabled_for_agents": False}, ensure_ascii=False)
