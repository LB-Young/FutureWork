"""Authorize tool calls and dispatch them to per-tool ability handlers."""

from __future__ import annotations

import re
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from futurework.abilities.tools.bash import handler as bash_handler
from futurework.abilities.tools.delegate_task import handler as delegate_handler
from futurework.abilities.tools.manage_friend import handler as manage_friend_handler
from futurework.services.agent_service import AgentServiceError
from futurework.services.group_service import GroupServiceError
from futurework.abilities.tools.manage_team import handler as manage_team_handler
from futurework.abilities.tools.find_friends_and_teams import handler as find_friends_and_teams_handler
from futurework.abilities.tools.calculator import handler as calculator_handler
from futurework.abilities.tools.edit import handler as edit_handler
from futurework.abilities.tools.find_files import handler as glob_handler
from futurework.abilities.tools.search_file_contents import handler as grep_handler
from futurework.abilities.tools.search_memory import handler as memory_handler
from futurework.abilities.tools.generate_or_edit_media import handler as media_handler
from futurework.abilities.tools.image_analyze import handler as image_handler
from futurework.abilities.tools.video_analyze import handler as video_analyze_handler
from futurework.abilities.tools.video_edit import handler as video_edit_handler
from futurework.abilities.tools.manage_plan import handler as manage_plan_handler
from futurework.abilities.tools.read_file import handler as read_handler
from futurework.abilities.tools.manage_schedule import handler as manage_schedule_handler
from futurework.abilities.tools.provision_ability import handler as provision_ability_handler
from futurework.extension_system.user_tools import invoke_user_tool
from futurework.abilities.tools.load_skill import handler as skill_handler
from futurework.extension_system.skill_tools import SKILL_TOOLS, invoke_skill_tool
from futurework.abilities.tools.save_webpage_as_markdown import handler as save_webpage_as_markdown_handler
from futurework.abilities.tools.update_user_profile import handler as profile_handler
from futurework.abilities.tools.fetch_webpage import handler as fetch_webpage_handler
from futurework.abilities.tools.write import handler as write_handler
from futurework.contexts.retrieval import MemoryRetriever
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.extension_system.mcp_client import MCPClient
from futurework.kinds import ASSISTANT, FRIEND, TEAM, DELEGATION_AUTO


SCHEMAS = {
    "delegate_task": ("Assign a task to an existing Agent friend or Team; XiaoWei only. "
                      "When find_friends_and_teams is granted, use it with query=task to search candidates, then set target_kind and target_id "
                      "to the chosen fixed target. If none fits, use manage_friend or manage_team first. "
                      "Assign at most once per recipient for each user message. Include the full goal in that assignment, then report actual results and blockers.",
                      {"request": {"type": "string"},
                       "target_kind": {"type": "string", "enum": [DELEGATION_AUTO, FRIEND, TEAM]},
                       "target_id": {"type": "string"}}, ["request"]),
    "manage_running_tasks": ("List running delegated tasks (operation=list), or stop one by exact task_id (operation=cancel). XiaoWei personal chat only. After cancellation ask the user for correction or process their new instructions as a fresh task.",
                             {"operation": {"type": "string", "enum": ["list", "cancel"]},
                              "task_id": {"type": "string"}}, ["operation"]),
    "manage_friend": ("Create a friend (operation=create, name, role, model, tools, skills, optional workflows and mcp) only after all requested abilities exist; inspect and provision missing ones first. "
                      "Or update an existing friend's identity Markdown (operation=update, friend_id, identity object with role, personality, responsibilities, capabilities_description or working_style). Only XiaoWei's personal chat may call this tool. Requires approval.",
                      {"operation": {"type": "string", "enum": ["create", "update"]},
                       "friend_id": {"type": "string"}, "identity": {"type": "object"},
                       "name": {"type": "string"}, "role": {"type": "string"},
                       "model": {"type": "string"},
                       "tools": {"type": "array", "items": {"type": "string"}},
                       "skills": {"type": "array", "items": {"type": "string"}},
                       "workflows": {"type": "array", "items": {"type": "string"}},
                       "mcp": {"type": "array", "items": {"type": "string"}},
                       "capabilities": {"type": "object"}}, []),
    "provision_ability": ("Inspect installed abilities (operation=inspect), or create exactly one missing local Tool, MCP or Workflow after approval (operation=create, kind, id, spec). "
                          "Tool spec: description, properties, required, Python script starting with a module docstring and defining run(args, config). MCP spec: command, args, env names. "
                          "Workflow spec: steps. Never overwrite an installed ability. Only the ability expansion engineer's private chat may use this tool.",
                          {"operation": {"type": "string", "enum": ["inspect", "create"]},
                           "kind": {"type": "string", "enum": ["tool", "mcp", "workflow"]},
                           "id": {"type": "string"}, "spec": {"type": "object"}}, ["operation"]),
    "manage_team": ("Create a Team (operation=create, name, member_ids, mode) or update one (operation=update, team_id, changes object with optional name, member_ids, mode, purpose, collaboration_rules). Only XiaoWei's personal chat may call this tool; approval required.",
                    {"operation": {"type": "string", "enum": ["create", "update"]},
                     "team_id": {"type": "string"}, "changes": {"type": "object"},
                     "name": {"type": "string"},
                     "member_ids": {"type": "array", "items": {"type": "string"}},
                     "mode": {"type": "string", "enum": ["controlled", "swarm"]}},
                    []),
    "find_friends_and_teams": ("List active Agent friends and Teams, or search related friends and Teams for a task. "
                       "Use query with optional top_k and target_kind=all (default) to compare both friends and Teams "
                       "before delegating to a fixed target; filter only when the user explicitly narrows the type; "
                       "without query, list all. XiaoWei's personal conversation only.",
                       {"query": {"type": "string"}, "top_k": {"type": "integer"},
                        "target_kind": {"type": "string", "enum": ["all", FRIEND, TEAM]}}, []),
    "video_analyze": ("Analyze sampled frames of a workspace video with the vision model.",
                      {"source": {"type": "string"}, "prompt": {"type": "string"}}, ["source"]),
    "video_edit": ("Trim and optionally resize a workspace video into an MP4 file.",
                   {"source": {"type": "string"}, "start_seconds": {"type": "integer"},
                    "duration_seconds": {"type": "integer"}, "width": {"type": "integer"}},
                   ["source", "start_seconds", "duration_seconds"]),
    "mcp_list": ("List tools from an enabled MCP server.", {"server_id": {"type": "string"}}, ["server_id"]),
    "mcp_call": ("Call an advertised tool on an enabled MCP server after user approval.",
                 {"server_id": {"type": "string"}, "tool_name": {"type": "string"},
                  "arguments": {"type": "object"}}, ["server_id", "tool_name", "arguments"]),
    "workflow_run": ("Run a workflow explicitly enabled for this Agent; its steps may call other Agents.",
                     {"workflow_id": {"type": "string"}, "input": {"type": "string"}}, ["workflow_id", "input"]),
    "image_analyze": ("Analyze an HTTPS image URL or an image path in the user workspace.",
                      {"image_url": {"type": "string"}, "prompt": {"type": "string"}}, ["image_url"]),
    "generate_or_edit_media": ("Generate an image, edit an image, or generate a video. For Zhongkey use a workspace path for image edits and an optional public HTTPS image_url for Seedance, HappyWan or Kling video.",
                       {"kind": {"type": "string", "enum": ["image_generation", "image_edit", "video_generation"]},
                        "prompt": {"type": "string"}, "image_url": {"type": "string"}}, ["kind", "prompt"]),
    "calculator": ("Evaluate basic arithmetic.", {"expression": {"type": "string"}}, ["expression"]),
    "read_file": ("Read any accessible local UTF-8 file by absolute or workspace-relative path with optional line bounds.",
             {"file_path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}}, ["file_path"]),
    "find_files": ("List local files matching a relative glob. Set path to any local directory, including absolute paths.",
             {"pattern": {"type": "string"}, "path": {"type": "string"}, "limit": {"type": "integer"}}, ["pattern"]),
    "search_file_contents": ("Search text files in any local directory (absolute path supported) with a regular expression.",
             {"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"},
              "context": {"type": "integer"}, "limit": {"type": "integer"}}, ["pattern"]),
    "write": ("Write a UTF-8 file. Outside authorized directories approval is required.",
              {"file_path": {"type": "string"}, "content": {"type": "string"}}, ["file_path", "content"]),
    "edit": ("Replace exact text in a local file. Outside authorized directories approval is required.",
             {"file_path": {"type": "string"}, "old_string": {"type": "string"},
              "new_string": {"type": "string"}, "mode": {"type": "string"},
              "edits": {"type": "array", "items": {"type": "object"}}}, ["file_path"]),
    "load_skill": ("Load an enabled Skill's full instructions.",
                   {"name": {"type": "string"}}, ["name"]),
    "search_memory": ("Search scoped experience first, then raw messages if no experience matches.",
                      {"query": {"type": "string"}, "limit": {"type": "integer"},
                       "group_id": {"type": "string"}}, ["query"]),
    "update_user_profile": ("Record an explicit user fact or preference in the shared 500-character profile.",
                            {"fact": {"type": "string"}}, ["fact"]),
    "manage_plan": ("Create or revise plan steps (operation=update, steps, reason), or record one acceptance result (operation=check, step_id, passed, evidence).",
                    {"operation": {"type": "string", "enum": ["update", "check"]},
                     "steps": {"type": "array", "items": {"type": "object"}},
                     "reason": {"type": "string"}, "step_id": {"type": "string"},
                     "passed": {"type": "boolean"}, "evidence": {"type": "string"}}, ["operation"]),
    "manage_schedule": ("Create a future request for this conversation (operation=create, prompt, timezone-aware run_at, optional interval_seconds). "
                        "XiaoWei may set target_kind and target_id together to deliver directly to an active friend or Team; "
                        "look up the exact ID with find_friends_and_teams first. On execution the target runs in its own chat, without XiaoWei delegation. "
                        "Use operation=list to inspect saved schedules. Creation may require approval; listing does not.",
                        {"operation": {"type": "string", "enum": ["create", "list"]},
                         "prompt": {"type": "string"}, "run_at": {"type": "string"},
                         "interval_seconds": {"type": "integer"},
                         "target_kind": {"type": "string", "enum": [ASSISTANT, FRIEND, TEAM]},
                         "target_id": {"type": "string"}}, ["operation"]),
    "fetch_webpage": ("Fetch public web page text.",
                  {"url": {"type": "string"}, "max_length": {"type": "integer"}}, ["url"]),
    "save_webpage_as_markdown": ("Fetch a public page and save Markdown. Outside authorized directories approval is required.",
                 {"url": {"type": "string"}, "output_path": {"type": "string"},
                  "overwrite": {"type": "boolean"}}, ["url"]),
    "bash": ("Execute an approved shell command in the workspace.",
             {"command": {"type": "string"}, "cwd": {"type": "string"},
              "timeout": {"type": "integer"}}, ["command"]),
}

if set(SCHEMAS) & set(SKILL_TOOLS):
    raise ValueError("Skill tool name conflicts with a built-in tool")
SCHEMAS.update({name: (item["description"], item["properties"], item["required"])
                for name, item in SKILL_TOOLS.items()})

PUBLIC_TOOLS = tuple(name for name in SCHEMAS if name not in SKILL_TOOLS and name not in {
    "search_memory", "update_user_profile", "delegate_task", "manage_running_tasks",
    "manage_friend", "manage_team", "find_friends_and_teams", "provision_ability", "workflow_run"})
REPLAY_SAFE_TOOLS = frozenset({"calculator", "read_file", "find_files", "search_file_contents",
                               "search_memory", "load_skill", "fetch_webpage", "manage_schedule", "find_friends_and_teams"}
                              | {name for name, item in SKILL_TOOLS.items() if item.get("retry_safe")})


@dataclass(frozen=True, slots=True)
class ToolRequest:
    """One authorized tool invocation in an Agent run."""

    agent_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Bounded text returned to the model after tool execution."""

    content: str
    success: bool = True
    error_code: str = ""
    attempts: int = 1
    approval_id: str = ""


def schemas_for(grants: list[str] | tuple[str, ...], catalog: dict | None = None) -> list[dict]:
    """Expose only implemented tools explicitly granted to this Agent."""
    catalog = SCHEMAS if catalog is None else catalog
    return [{"type": "function", "function": {"name": name, "description": catalog[name][0],
            "parameters": {"type": "object", "properties": catalog[name][1], "required": catalog[name][2],
                           "additionalProperties": False}}} for name in grants if name in catalog]


class ToolRegistry:
    """Authorize one run's tools and dispatch into their real ability handlers."""

    def __init__(self, agent_id: str, grants: tuple[str, ...] | list[str], config: dict,
                 scope: ScopeKey | None = None, memory_store: MemoryStore | None = None,
                 delegation_service=None, agent_service=None, group_service=None, workflow_executor=None) -> None:
        self.agent_id = agent_id
        self.scope = scope
        self.memory_retriever = MemoryRetriever(memory_store) if scope and memory_store and config["memory"]["search_enabled"] else None
        intrinsic = ("update_user_profile",)
        if self.memory_retriever:
            intrinsic += ("search_memory",)
        self.grants = tuple(dict.fromkeys((*grants, *intrinsic))) if scope else tuple(grants)
        self.config = config
        self.user_tools = config.get("user_tools", {})
        self.schemas_map = {**SCHEMAS, **{name: (item["description"], item["properties"], item["required"])
                                        for name, item in self.user_tools.items()}}
        self.delegation_service = delegation_service
        self.agent_service = agent_service
        self.group_service = group_service
        self.workflows = tuple(config.get("agent_extensions", {}).get(agent_id, {}).get("workflows", []))
        self.workflow_executor = workflow_executor
        if self.workflows and workflow_executor is not None:
            self.grants = tuple(dict.fromkeys((*self.grants, "workflow_run")))

    def schemas(self) -> list[dict]:
        """Expose only the tool schemas granted to this Agent."""
        return schemas_for(self.grants, self.schemas_map)

    def _authorized(self, request: ToolRequest) -> ToolResult | None:
        """Reject unrecognized, cross-Agent or ungranted tool calls."""
        if request.agent_id != self.agent_id:
            return ToolResult("tool belongs to another Agent", False)
        if request.name not in self.schemas_map or request.name not in self.grants:
            return ToolResult("tool is not granted", False)
        skill_tool = SKILL_TOOLS.get(request.name)
        if skill_tool and skill_tool["skill"] not in self.config["agent_extensions"].get(self.agent_id, {}).get("skills", []):
            return ToolResult("Skill is not enabled for this Agent", False)
        if not isinstance(request.arguments, dict):
            return ToolResult("invalid tool arguments", False)
        return None

    def execute_sync(self, request: ToolRequest, *, raise_errors: bool = False,
                     approved_path: Path | None = None) -> ToolResult:
        """Call a synchronous built-in handler after grant and argument checks."""
        denied = self._authorized(request)
        if denied:
            return denied
        name = request.name
        args = dict(request.arguments)
        if name == "read_file":
            args["path"] = args.get("file_path")
        try:
            if name == "calculator":
                content = calculator_handler.run(args, self.config)
            elif name in {"read_file", "find_files", "search_file_contents", "write", "edit"}:
                handler = {"read_file": read_handler, "find_files": glob_handler, "search_file_contents": grep_handler,
                           "write": write_handler, "edit": edit_handler}[name]
                if name in {"write", "edit"}:
                    content = handler.run(args, self.config, approved_path=approved_path)
                else:
                    content = handler.run(args, self.config)
            elif name == "load_skill":
                content = skill_handler.run(args, self.config, self.agent_id)
            else:
                return ToolResult("tool requires asynchronous dispatch", False)
            # The execution layer needs the raw handler result for its private trace.
            # Legacy direct callers still receive the configured display limit.
            limit = self.config["tool_runtime"]["max_result_chars"]
            return ToolResult((content if raise_errors else content[:limit]) or "(no result)")
        except (OSError, ValueError, TypeError, KeyError, PermissionError, SyntaxError,
                ZeroDivisionError, OverflowError, re.error) as error:
            if raise_errors:
                raise
            return ToolResult(f"tool failed: {type(error).__name__}", False)

    async def execute(self, name: str, arguments: dict[str, Any], *, raise_errors: bool = False,
                     approved_path: Path | None = None) -> ToolResult:
        """Call the bound scoped, network, shell or synchronous ability handler."""
        request = ToolRequest(self.agent_id, name, arguments)
        denied = self._authorized(request)
        if denied:
            return denied
        try:
            if name == "delegate_task":
                if self.agent_id != ASSISTANT or self.scope is None or self.scope.kind != ASSISTANT or self.delegation_service is None:
                    return ToolResult("delegation is available only to XiaoWei's personal conversation", False)
                content = await delegate_handler.run(arguments, self.delegation_service)
            elif name == "manage_running_tasks":
                if self.agent_id != ASSISTANT or self.scope is None or self.scope.kind != ASSISTANT or self.delegation_service is None:
                    return ToolResult("task control is available only to XiaoWei's personal conversation", False)
                if arguments["operation"] == "list":
                    content = json.dumps({"tasks": self.delegation_service.list_running()}, ensure_ascii=False)
                else:
                    if not arguments.get("task_id"):
                        raise ValueError("task_id is required for cancel")
                    content = json.dumps(self.delegation_service.cancel(arguments["task_id"]), ensure_ascii=False)
            elif name == "find_friends_and_teams":
                if self.agent_id != ASSISTANT or self.scope is None or self.scope.kind != ASSISTANT or self.agent_service is None:
                    return ToolResult("team directory is available only to XiaoWei's personal conversation", False)
                content = find_friends_and_teams_handler.run(arguments, self.agent_service)
            elif name in {"manage_friend", "manage_team"}:
                if self.agent_id != ASSISTANT or self.scope is None or self.scope.kind != ASSISTANT:
                    return ToolResult("creation is available only to XiaoWei's personal conversation", False)
                if name == "manage_friend":
                    if self.agent_service is None:
                        return ToolResult("friend creation service is unavailable", False)
                    content = manage_friend_handler.run(arguments, self.agent_service)
                else:
                    if self.group_service is None:
                        return ToolResult("team creation service is unavailable", False)
                    content = manage_team_handler.run(arguments, self.group_service)
            elif name == "provision_ability":
                if self.agent_id != "skill_manager" or self.scope is None or self.scope.kind != FRIEND or self.scope.id != "skill_manager":
                    return ToolResult("ability provisioning is available only to the ability expansion engineer's private conversation", False)
                content = await provision_ability_handler.run(arguments, self.config, self.agent_service)
            elif name == "search_memory":
                if self.memory_retriever is None or self.scope is None:
                    return ToolResult("memory search is unavailable for this run", False)
                content = memory_handler.run(arguments, self.config, self.memory_retriever, self.scope, self.agent_id)
            elif name == "manage_plan":
                if self.scope is None:
                    return ToolResult("plan scope is unavailable", False)
                content = manage_plan_handler.run(arguments, self.config, self.scope, self.agent_id)
            elif name == "update_user_profile":
                if self.scope is None:
                    return ToolResult("profile scope is unavailable", False)
                content = profile_handler.run(arguments, self.config)
            elif name == "manage_schedule":
                if self.scope is None:
                    return ToolResult("schedule scope is unavailable", False)
                content = manage_schedule_handler.run(arguments, self.config, self.scope,
                                                      self.agent_service, self.group_service)
            elif name == "fetch_webpage":
                content = await fetch_webpage_handler.run(arguments, self.config)
            elif name in SKILL_TOOLS:
                content = await invoke_skill_tool(name, arguments, self.config)
            elif name in self.user_tools:
                content = await invoke_user_tool(self.user_tools[name], arguments, self.config)
            elif name == "generate_or_edit_media":
                content = await media_handler.run(arguments, self.config)
            elif name == "image_analyze":
                content = await image_handler.run(arguments, self.config)
            elif name == "video_analyze":
                content = await video_analyze_handler.run(arguments, self.config)
            elif name == "video_edit":
                content = await video_edit_handler.run(arguments, self.config)
            elif name in {"mcp_list", "mcp_call"}:
                server_id = arguments["server_id"]
                if server_id not in self.config["agent_extensions"].get(self.agent_id, {}).get("mcp", []):
                    return ToolResult("MCP server is not enabled for this Agent", False)
                mcp_client = MCPClient(self.config["home"], self.config["mcp"])
                if name == "mcp_list":
                    content = json.dumps(await mcp_client.list_tools(server_id), ensure_ascii=False)
                else:
                    content = await mcp_client.call_tool(server_id, arguments["tool_name"], arguments["arguments"])
            elif name == "workflow_run":
                if arguments["workflow_id"] not in self.config["agent_extensions"].get(self.agent_id, {}).get("workflows", []) or self.workflow_executor is None:
                    return ToolResult("workflow is not enabled for this Agent", False)
                outcome = await self.workflow_executor(arguments["workflow_id"], arguments["input"])
                steps = outcome.get("steps", {})
                budget = max(200, (self.config["tool_execution"]["max_output_chars"] - 2000) // max(1, len(steps)))
                summary = {**outcome, "steps": {step_id: {**step, "output": step["output"][:budget]}
                                                 for step_id, step in steps.items()}}
                content = json.dumps(summary, ensure_ascii=False)
            elif name == "save_webpage_as_markdown":
                content = await save_webpage_as_markdown_handler.run(arguments, self.config, approved_path=approved_path)
            elif name == "bash":
                content, success = await bash_handler.run(arguments, self.config)
                return ToolResult(content, success)
            else:
                return self.execute_sync(request, raise_errors=raise_errors, approved_path=approved_path)
            return ToolResult(content)
        except (OSError, ValueError, TypeError, KeyError, PermissionError, httpx.HTTPError,
                AgentServiceError, GroupServiceError) as error:
            if raise_errors:
                raise
            return ToolResult(f"tool failed: {type(error).__name__}", False)


def execute(request: ToolRequest, grants: list[str], config: dict) -> ToolResult:
    """Compatibility entry point for synchronous tool callers."""
    return ToolRegistry(request.agent_id, grants, config).execute_sync(request)


async def execute_async(request: ToolRequest, grants: list[str], config: dict) -> ToolResult:
    """Compatibility entry point for asynchronous tool callers."""
    return await ToolRegistry(request.agent_id, grants, config).execute(request.name, request.arguments)
