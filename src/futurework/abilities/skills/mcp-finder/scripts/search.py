"""Search the official MCP Registry and return compatible stdio npm candidates."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx


PACKAGE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


async def _registry(client: httpx.AsyncClient, config: dict, query: str, limit: int) -> dict:
    """Fetch one bounded page from the pinned public Registry endpoint."""
    settings = config["mcp_marketplace"]
    url = settings["registry_url"]
    if urlsplit(url).scheme != "https" or urlsplit(url).hostname != "registry.modelcontextprotocol.io":
        raise ValueError("MCP Registry URL is not allowed")
    async with client.stream("GET", url, params={"search": query, "limit": limit},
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
    return json.loads(b"".join(chunks))


def _candidates(payload: dict) -> list[dict]:
    """Discard remote transports and packages that cannot be pinned to npm."""
    result = []
    for entry in payload.get("servers", []):
        server = entry.get("server", entry)
        name = server.get("name", "")
        if not isinstance(name, str) or len(name) > 200:
            continue
        for package in server.get("packages", []):
            identifier, version = package.get("identifier"), package.get("version")
            transport = package.get("transport", {})
            transport_type = transport.get("type") if isinstance(transport, dict) else transport
            if (package.get("registryType") != "npm" or transport_type != "stdio" or
                    not isinstance(identifier, str) or not PACKAGE.fullmatch(identifier) or
                    not isinstance(version, str) or not VERSION.fullmatch(version)):
                continue
            variables = package.get("environmentVariables", [])
            if not isinstance(variables, list) or any(not isinstance(item, dict) or
                    not ENV.fullmatch(str(item.get("name", ""))) for item in variables):
                continue
            required_args = [item.get("name", "argument") for item in package.get("packageArguments", [])
                             if isinstance(item, dict) and item.get("isRequired")]
            result.append({"server_name": name, "identifier": identifier, "version": version,
                           "description": str(server.get("description") or "")[:500],
                           "repository": server.get("repository", {}),
                           "required_env": [item["name"] for item in variables if item.get("isRequired")],
                           "optional_env": [item["name"] for item in variables if not item.get("isRequired")],
                           "required_package_args": required_args,
                           "registry_url": "https://registry.modelcontextprotocol.io/"})
    return result


async def find(args: dict, config: dict) -> str:
    """Rank compatible candidates without downloading or executing server code."""
    settings = config["mcp_marketplace"]
    query = args["query"].strip()
    if not query or len(query) > settings["max_query_chars"]:
        raise ValueError("invalid MCP search query")
    limit = min(max(1, int(args.get("limit", settings["search_limit"]))), settings["search_limit"])
    try:
        async with httpx.AsyncClient(timeout=settings["timeout_seconds"]) as client:
            candidates = _candidates(await _registry(client, config, query, limit))
        terms = {term.lower() for term in re.findall(r"[\w-]+", query) if len(term) > 1}
        for item in candidates:
            title = (item["server_name"] + " " + item["identifier"]).lower()
            detail = item["description"].lower()
            item["match_score"] = sum(3 if term in title else 1 if term in detail else 0 for term in terms)
        candidates.sort(key=lambda item: (-item["match_score"], len(item["required_package_args"]), item["identifier"]))
        errors = {}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        candidates, errors = [], {"official_registry": type(error).__name__}
    return json.dumps({"query": query, "candidates": candidates,
                       "recommended": candidates[0] if candidates else None,
                       "source_errors": errors,
                       "ranking_note": "按关键词和所需参数排序；安装前仍需审查发布者、包依赖及用途。"}, ensure_ascii=False)
