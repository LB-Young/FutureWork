"""Register a pinned Registry MCP package and verify its stdio tool listing."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import tomlkit

from futurework.environment import ensure_environment_file
from futurework.extension_system.mcp_client import MCPClient


PACKAGE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


async def _lookup(identifier: str, version: str, config: dict) -> dict:
    """Recheck the exact package in the official Registry before approval takes effect."""
    settings = config["mcp_marketplace"]
    url = settings["registry_url"]
    if urlsplit(url).scheme != "https" or urlsplit(url).hostname != "registry.modelcontextprotocol.io":
        raise ValueError("MCP Registry URL is not allowed")
    async with httpx.AsyncClient(timeout=settings["timeout_seconds"]) as client:
        async with client.stream("GET", url, params={"search": identifier, "limit": settings["search_limit"]},
                                 follow_redirects=False) as response:
            response.raise_for_status()
            if response.is_redirect:
                raise ValueError("MCP Registry redirect is not allowed")
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > settings["max_response_bytes"]:
                    raise ValueError("MCP Registry response exceeds limit")
                chunks.append(chunk)
    payload = json.loads(b"".join(chunks))
    for entry in payload.get("servers", []):
        server = entry.get("server", entry)
        for package in server.get("packages", []):
            transport = package.get("transport", {})
            kind = transport.get("type") if isinstance(transport, dict) else transport
            if (package.get("registryType") == "npm" and kind == "stdio" and
                    package.get("identifier") == identifier and package.get("version") == version):
                return package
    raise ValueError("exact npm stdio package/version was not found in MCP Registry")


async def install(args: dict, config: dict) -> str:
    """Create one approved MCP manifest, test it, and remove it on connection failure."""
    identifier, version = args["identifier"], args["version"]
    settings = config["mcp_marketplace"]
    if not isinstance(identifier, str) or not PACKAGE.fullmatch(identifier) or \
       not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("invalid MCP package or version")
    supplied = args.get("package_args", [])
    if not isinstance(supplied, list) or len(supplied) > settings["max_package_args"] or \
       any(not isinstance(value, str) or not value or len(value) > settings["max_arg_chars"] or
           "\x00" in value for value in supplied):
        raise ValueError("invalid MCP package arguments")
    package = await _lookup(identifier, version, config)
    variables = package.get("environmentVariables", [])
    if not isinstance(variables, list) or any(not isinstance(item, dict) or
            not isinstance(item.get("name"), str) or not ENV.fullmatch(item["name"])
            for item in variables):
        raise ValueError("invalid Registry environment specification")
    required = package.get("packageArguments", [])
    if not isinstance(required, list) or sum(bool(item.get("isRequired")) for item in required
                                               if isinstance(item, dict)) > len(supplied):
        raise ValueError("required MCP package arguments are missing")
    npm = shutil.which("npx")
    if npm is None:
        raise FileNotFoundError("npx is required to run npm MCP servers")
    name = "mcp-" + re.sub(r"[^a-z0-9_-]+", "-", identifier.split("/")[-1]).strip("-")
    home = Path(config["home"])
    root = home / "abilities" / "mcp"
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"MCP server {name} already exists")
    env_names = list(dict.fromkeys(item["name"] for item in variables))
    manifest = {"schema_version": 1, "id": name, "kind": "mcp", "enabled": True,
                "command": npm, "args": ["--yes", f"{identifier}@{version}", *supplied],
                "env": env_names}
    target.mkdir(mode=0o700)
    try:
        path = target / "manifest.toml"
        path.write_text(tomlkit.dumps(manifest), encoding="utf-8")
        ensure_environment_file(home)
        missing = [item["name"] for item in variables if item.get("isRequired") and
                   not os.environ.get(item["name"])]
        if missing:
            tools, verified = [], False
        else:
            tools = await MCPClient(home, config["mcp"]).list_tools(name)
            verified = True
    except BaseException:
        shutil.rmtree(target)
        raise
    config["installed_extensions"]["mcp"].append(str(path.relative_to(home)))
    return json.dumps({"id": name, "path": str(path), "identifier": identifier, "version": version,
                       "verified": verified, "tool_names": [tool.get("name") for tool in tools],
                       "missing_env": missing, "enabled_for_agents": False}, ensure_ascii=False)
