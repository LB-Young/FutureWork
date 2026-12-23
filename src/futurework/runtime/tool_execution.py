"""Enforce tool grants, per-call approval, schemas, bounded retries and audit."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from time import perf_counter
from typing import Any

import httpx

from futurework.abilities.tools.common import READ_TOOLS, WRITE_FIELDS, local_path, workspace, writable
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.runtime.tool_dispatch import REPLAY_SAFE_TOOLS, SCHEMAS, ToolRegistry, ToolResult
from futurework.extension_system.skill_tools import SKILL_TOOLS, validate_skill_tool


JSON_OUTPUTS = {"delegate_task": dict, "manage_running_tasks": dict, "manage_friend": dict, "manage_team": dict, "find_friends_and_teams": dict,
                "provision_ability": dict,
                "search_memory": dict, "manage_plan": dict, "workflow_run": dict,
                "manage_schedule": (dict, list), "update_user_profile": str}
JSON_REQUIRED = {"delegate_task": {"task_id", "status"},
                 "manage_friend": {"id", "name"},
                 "manage_team": {"id", "name", "member_ids", "mode"},
                 "find_friends_and_teams": {"assistant", "friends", "teams", "matches", "query", "target_kind"},
                 "search_memory": {"tier", "scope", "matches"},
                 "manage_plan": set(), "workflow_run": {"run_id", "workflow_id", "status", "steps"}}
JSON_OUTPUTS.update({name: dict for name, item in SKILL_TOOLS.items() if item.get("output_format") == "json"})
JSON_REQUIRED.update({name: set(item.get("required_output", [])) for name, item in SKILL_TOOLS.items()
                      if item.get("output_format") == "json"})


class OutputValidationError(ValueError):
    """A tool handler returned content that violates its advertised contract."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Immutable model tool call with the identity and scope fixed by the run."""

    id: str
    agent_id: str
    scope: ScopeKey
    name: str
    arguments: dict[str, Any]


def _error_detail(error: Exception) -> str:
    """Expose actionable validation diagnostics without dumping arbitrary service responses."""
    label = type(error).__name__
    if not isinstance(error, (ValueError, FileExistsError, FileNotFoundError, PermissionError,
                              IsADirectoryError, NotADirectoryError, OutputValidationError)):
        return label
    text = re.sub(r"(?i)\b(?:https?://|sk-)[^\s]+", "[redacted]", str(error))
    text = re.sub(r"(?i)\b[\w-]*(?:token|password|secret|api[_-]?key|authorization|cookie|bearer)\b.*",
                  "[redacted]", text)
    return f"{label}: {' '.join(text.split())[:512]}"


class ToolExecutionLayer:
    """Own all model-originated tool execution decisions for one Agent run."""

    def __init__(self, registry: ToolRegistry, config: dict, store: MemoryStore,
                 approval_store=None, require_approval: bool = True,
                 run_id: str = "") -> None:
        self.registry = registry
        self.config = config
        self.store = store
        self.approval_store = approval_store
        self.require_approval = require_approval
        self.policy = config["tool_execution"]
        self.run_id = run_id
        self.failed_calls: dict[str, str] = {}

    def _validate_input(self, call: ToolCall) -> None:
        """Validate the exact schema advertised to the model before any side effect."""
        if call.agent_id != self.registry.agent_id or call.scope != self.registry.scope:
            raise PermissionError("tool call identity or scope mismatch")
        if call.name not in self.registry.schemas_map or call.name not in self.registry.grants:
            raise PermissionError("tool is not granted")
        if not isinstance(call.arguments, dict):
            raise ValueError("tool arguments must be an object")
        encoded = json.dumps(call.arguments, ensure_ascii=False, allow_nan=False)
        if len(encoded) > self.policy["max_input_chars"]:
            raise ValueError("tool arguments exceed configured limit")
        _, properties, required = self.registry.schemas_map[call.name]
        if any(key not in call.arguments for key in required) or any(key not in properties for key in call.arguments):
            raise ValueError("tool arguments do not match advertised fields")
        expected = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
        for key, value in call.arguments.items():
            kind = properties[key]["type"]
            if kind == "integer":
                valid = type(value) is int
            else:
                valid = isinstance(value, expected[kind])
            if not valid:
                raise ValueError(f"invalid type for {key}")
            if "enum" in properties[key] and value not in properties[key]["enum"]:
                raise ValueError(f"invalid value for {key}")
        if call.name == "manage_schedule":
            keys = set(call.arguments)
            if call.arguments["operation"] == "list" and keys != {"operation"}:
                raise ValueError("schedule list takes no other arguments")
            if call.arguments["operation"] == "create" and (
                    not {"operation", "prompt", "run_at"}.issubset(keys) or
                    keys - {"operation", "prompt", "run_at", "interval_seconds", "target_kind", "target_id"} or
                    ("target_kind" in keys) != ("target_id" in keys)):
                raise ValueError("schedule create requires prompt and run_at")
        if call.name == "provision_ability":
            keys = set(call.arguments)
            if (call.arguments["operation"] == "inspect" and keys != {"operation"}) or (
                    call.arguments["operation"] == "create" and keys != {"operation", "kind", "id", "spec"}):
                raise ValueError("invalid ability provision arguments")

    def _validate_output(self, call: ToolCall, result: ToolResult) -> ToolResult:
        """Check result shape and keep model-visible text within the configured budget."""
        if not isinstance(result, ToolResult) or not isinstance(result.content, str):
            raise OutputValidationError("tool handler returned an invalid result")
        if not result.success:
            return result
        if call.name in JSON_OUTPUTS:
            try:
                parsed = json.loads(result.content)
            except json.JSONDecodeError as error:
                raise OutputValidationError("tool returned invalid JSON") from error
            if not isinstance(parsed, JSON_OUTPUTS[call.name]):
                raise OutputValidationError("tool JSON output has the wrong shape")
            if call.name in JSON_REQUIRED and not JSON_REQUIRED[call.name].issubset(parsed):
                raise OutputValidationError("tool JSON output is missing required fields")
            if call.name == "manage_plan":
                expected = ({"steps"} if call.arguments.get("operation") == "update"
                            else {"id", "status", "evidence"})
                if not expected.issubset(parsed):
                    raise OutputValidationError("plan output is missing required fields")
            if call.name == "manage_schedule":
                if call.arguments["operation"] == "list":
                    if not isinstance(parsed, list):
                        raise OutputValidationError("schedule list must return a list")
                elif not isinstance(parsed, dict) or not {"id", "prompt", "run_at", "status", "target_kind", "target_id"}.issubset(parsed):
                    raise OutputValidationError("schedule create output is missing required fields")
            if len(result.content) > self.policy["max_output_chars"]:
                raise OutputValidationError("structured tool output exceeds configured limit")
        if len(result.content) > self.policy["max_output_chars"]:
            cap = self.policy["max_output_chars"]
            marker = "\n[输出已截断]"
            result = ToolResult(result.content[:max(0, cap - len(marker))] + marker[:cap], True)
        return result

    def _retryable(self, call: ToolCall, error: Exception) -> bool:
        """Follow Bamboo's transient classification, then require a safe read tool."""
        if call.name not in REPLAY_SAFE_TOOLS or call.name not in self.policy["retry_read_tools"]:
            return False
        if call.name == "manage_schedule" and call.arguments.get("operation") != "list":
            return False
        if isinstance(error, httpx.HTTPStatusError):
            status = error.response.status_code
            return status in self.policy["retry_http_statuses"] or (self.policy["retry_http_5xx"] and 500 <= status <= 599)
        if isinstance(error, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, TimeoutError)):
            return True
        if isinstance(error, OSError):
            numbers = {getattr(errno, name) for name in self.policy["retry_system_errors"]}
            return error.errno in numbers
        return False

    def _audit(self, call: ToolCall, decision: str, result: ToolResult, duration_ms: int,
               attempts_detail: list[dict] | None = None, raw_output: Any = None,
               error: Exception | None = None) -> None:
        """Append exact input, handler output, model-visible output, and all failures."""
        scope = self.registry.scope
        if scope is None or not self.config["trace"]["enabled"]:
            return
        arguments_hash = hashlib.sha256(json.dumps(call.arguments, ensure_ascii=False,
                                                   sort_keys=True, default=str).encode()).hexdigest()
        self.store.record(scope, "tool_calls", {
            "type": "tool_call", "run_id": self.run_id,
            "actor_id": call.agent_id, "call_id": call.id, "tool": call.name,
            "arguments": call.arguments,
            "arguments_sha256": arguments_hash, "decision": decision, "success": result.success,
            "raw_output": asdict(raw_output) if isinstance(raw_output, ToolResult) else raw_output,
            "returned_output": result.content,
            "error_type": type(error).__name__ if error else None,
            "error": str(error) if error else None,
            "error_code": result.error_code, "attempts": result.attempts,
            "attempts_detail": attempts_detail or [],
            "approval_id": result.approval_id, "duration_ms": duration_ms,
        })

    async def execute(self, call: ToolCall) -> ToolResult:
        """Authorize once, await review if needed, then retry only safe transient reads."""
        started = perf_counter()
        approval_id = ""
        target = None
        arguments = call.arguments
        fingerprint = hashlib.sha256(json.dumps(
            [call.agent_id, call.scope.kind, call.scope.id, call.name, arguments],
            sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()
        if fingerprint in self.failed_calls:
            result = ToolResult("Identical failed call blocked. Change the arguments or approach. "
                                + self.failed_calls[fingerprint], False, "duplicate_failure")
            self._audit(call, "deny", result, int((perf_counter() - started) * 1000))
            return result
        try:
            self._validate_input(call)
            validate_skill_tool(call.name, arguments, self.config)
            if call.name in WRITE_FIELDS:
                field = WRITE_FIELDS[call.name]
                name = arguments.get(field) or ("web-page.md" if field == "output_path" else "")
                if not name:
                    raise ValueError("missing destination")
                target = local_path(workspace(self.config), name)
                arguments = {**arguments, field: str(target)}
                external_write = not writable(self.config, target)
        except (ValueError, TypeError, OSError, RuntimeError, KeyError) as error:
            result = ToolResult(f"tool call denied before approval: {_error_detail(error)}", False,
                                "denied" if isinstance(error, PermissionError) else "invalid_input")
            if result.error_code == "invalid_input":
                self.failed_calls[fingerprint] = result.content
            self._audit(call, "deny", result, int((perf_counter() - started) * 1000), error=error)
            return result
        requires_review = ((self.require_approval or call.name in {"manage_friend", "manage_team", "provision_ability", "workflow_run"}
                            or SKILL_TOOLS.get(call.name, {}).get("approval_required", False))
                           and call.name in self.policy["require_approval_for"]
                           and not (call.name == "manage_schedule" and call.arguments["operation"] == "list")
                           and not (call.name == "provision_ability" and call.arguments["operation"] == "inspect"))
        # File access uses the resolved destination even with legacy tools.toml policies.
        if target is not None:
            requires_review = external_write
        elif call.name in READ_TOOLS:
            requires_review = False
        if requires_review:
            if self.approval_store is None:
                result = ToolResult("tool call requires approval; approval channel unavailable", False, "approval_unavailable")
                self._audit(call, "ask", result, int((perf_counter() - started) * 1000))
                return result
            approval_id = self.approval_store.request(call.agent_id, call.scope, call.id, call.name, arguments)
            try:
                approved = await self.approval_store.wait(approval_id)
            except asyncio.CancelledError:
                self.approval_store.cancel(approval_id)
                self._audit(call, "cancelled", ToolResult("approval wait cancelled", False, "cancelled", approval_id=approval_id),
                            int((perf_counter() - started) * 1000))
                raise
            if not approved:
                result = ToolResult("tool call approval denied", False, "approval_denied", approval_id=approval_id)
                self.failed_calls[fingerprint] = result.content
                self._audit(call, "deny", result, int((perf_counter() - started) * 1000))
                return result
            if not self.approval_store.still_granted(call.agent_id, call.name):
                result = ToolResult("tool grant was revoked before execution", False, "grant_revoked", approval_id=approval_id)
                self._audit(call, "deny", result, int((perf_counter() - started) * 1000))
                return result
        attempts = 0
        attempts_detail = []
        while attempts < self.policy["max_attempts"]:
            attempts += 1
            output = None
            try:
                output = await asyncio.wait_for(
                    self.registry.execute(call.name, arguments, raise_errors=True,
                                          approved_path=target if requires_review else None),
                    timeout=(SKILL_TOOLS.get(call.name, {}).get("timeout_seconds")
                             or (None if call.name in {"delegate_task", "workflow_run"}
                                 else self.policy["call_timeout_seconds"])))
                result = self._validate_output(call, output)
                result = ToolResult(result.content, result.success, result.error_code,
                                    attempts, approval_id)
                if approval_id and not result.success:
                    self.failed_calls[fingerprint] = result.content[:512]
                attempts_detail.append({"attempt": attempts, "outcome": "success" if result.success else "handler_failure",
                                        "retry": False, "raw_output": asdict(output),
                                        "returned_output": result.content})
                self._audit(call, "allow", result, int((perf_counter() - started) * 1000),
                            attempts_detail, raw_output=output)
                return result
            except asyncio.CancelledError:
                self._audit(call, "cancelled", ToolResult("tool call cancelled", False, "cancelled", attempts, approval_id),
                            int((perf_counter() - started) * 1000), attempts_detail, raw_output=output)
                raise
            except Exception as error:
                retry = attempts < self.policy["max_attempts"] and self._retryable(call, error)
                provider_response = getattr(error, "response", None)
                attempts_detail.append({"attempt": attempts, "outcome": type(error).__name__,
                                        "retry": retry, "error": str(error),
                                        "raw_output": asdict(output) if isinstance(output, ToolResult) else output,
                                        "error_status": getattr(provider_response, "status_code", None),
                                        "error_response": getattr(provider_response, "text", None)})
                if not retry:
                    detail = f"tool failed: {_error_detail(error)}"
                    if approval_id or isinstance(error, (ValueError, FileExistsError)):
                        self.failed_calls[fingerprint] = detail
                    result = ToolResult(detail, False,
                                        "transient_exhausted" if self._retryable(call, error) else
                                        "invalid_output" if isinstance(error, OutputValidationError) else "execution_error",
                                        attempts, approval_id)
                    self._audit(call, "allow", result, int((perf_counter() - started) * 1000),
                                attempts_detail, raw_output=output, error=error)
                    return result
                delay = min(self.policy["max_backoff_seconds"],
                            self.policy["base_backoff_seconds"] * 2 ** (attempts - 1))
                await asyncio.sleep(delay)
        raise RuntimeError("tool execution retry loop exhausted unexpectedly")
