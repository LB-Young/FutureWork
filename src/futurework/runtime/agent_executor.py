"""Execute one Agent model and approved tool loop under fixed run inputs."""

import asyncio
from time import monotonic
import json
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from uuid import uuid4

from futurework.runtime.prompts import build_system_prompt
from futurework.contexts.store import MemoryStore
from futurework.contexts.compactor import ContextCompactor
from futurework.contexts.types import ScopeKey
from futurework.runtime.agent import Agent
from futurework.integrations.model_gateway.adapters.base import ModelOutputTruncated
from futurework.integrations.model_gateway.gateway import ModelGateway
from futurework.integrations.model_gateway.types import ModelRequest
from futurework.runtime.run_spec import AgentRun
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.runtime.tool_execution import ToolCall, ToolExecutionLayer
from futurework.runtime.errors import ToolLimitError, ExternalAgentFailure, UncertainOutcomeError, explain_external_failure, retry_operation
from futurework.kinds import ASSISTANT, FRIEND, TEAM


def _history_role(run: AgentRun, item: dict) -> str:
    """Only the current speaker's own group replies are assistant turns."""
    if item["from"] in {"me", "delegate"}:
        return "user"
    if run.scope.kind == TEAM:
        # Persisted group messages identify their speaker by display name.
        if item.get("sender_kind") != "agent" or item.get("speaker") != run.name:
            return "user"
    return "assistant"


@dataclass(frozen=True)
class AgentResponse:
    """Return a final answer and any task that the Agent chose to delegate."""

    text: str
    task_id: str | None = None
from futurework.integrations.agent_backends import AgentBackendRegistry
from futurework.integrations.agent_backends.base import AgentRequest


class AgentRuntime:
    """Execute one AgentRun using owned model and tool dependencies."""

    def __init__(self, config: dict, model_gateway: ModelGateway | None = None,
                 memory_store: MemoryStore | None = None, approval_store=None) -> None:
        self.config = config
        self.model_gateway = model_gateway or ModelGateway(config)
        self.memory_store = memory_store or MemoryStore(config["home"], config["memory"], config["ui"]["assistant_name"])
        self.memory_store.ensure_profiles()
        self.compactor = ContextCompactor(config, self.model_gateway, self.memory_store)
        self.approval_store = approval_store
        self.backends = AgentBackendRegistry(config)
        self.delegation_service = None
        self.agent_service = None
        self.group_service = None
        self.workflow_executor = None
        self.active: Counter[str] = Counter()

        self.executions = {}

    def execution_snapshot(self):
        now = monotonic()
        return [{**fields, "elapsed_seconds": int(now - started)}
                for started, fields in self.executions.values()]

    @contextmanager
    def track_activity(self, conversation_id: str):
        """Keep concurrent turns visible until the last one exits, including cancellation."""
        self.active[conversation_id] += 1
        try:
            yield
        finally:
            self.active[conversation_id] -= 1
            if not self.active[conversation_id]:
                del self.active[conversation_id]

    async def respond(self, agent: dict, history: list[dict], scope: ScopeKey | None = None) -> str:
        """Convert persistence records into a scoped execution object."""
        return (await self.respond_with_result(agent, history, scope)).text

    async def handle_conversation(self, task, database, message_service) -> AgentResponse:
        """Own the entire personal assistant or friend turn after task routing."""
        if task.params.target.kind == ASSISTANT:
            agent = self.agent_service.assistant()
            scope = ScopeKey(ASSISTANT, ASSISTANT)
        elif task.params.target.kind == FRIEND:
            agent = task.params.target.record
            scope = ScopeKey(FRIEND, agent["id"])
        else:
            raise ValueError("AgentRuntime requires an Agent conversation")
        history = database.context_messages(scope,
                                            self.config["server"]["message_history_limit"])
        response = await Agent(agent, self).run_with_result(history, scope)
        with database.transaction() as connection:
            message_service.insert(connection, task.params.conversation_id, "agent",
                                   agent["name"], response.text, task_id=response.task_id)
        return response

    async def respond_with_result(self, agent: dict, history: list[dict],
                                  scope: ScopeKey | None = None) -> AgentResponse:
        """Execute an Agent friend or the assistant with the identical loop."""
        return await self.run_with_result(AgentRun.from_records(agent, history, self.config, scope))

    async def run(self, run: AgentRun) -> str:
        """Ask the configured provider using only this run's history and grants."""
        return (await self.run_with_result(run)).text

    async def run_with_result(self, run: AgentRun) -> AgentResponse:
        """Track direct, delegated, external, workflow and group member turns."""
        with self.track_activity(run.agent_id):
            run_id = str(uuid4())

            def record(kind, **fields):
                if self.config["trace"]["enabled"]:
                    self.memory_store.record(run.scope, "turns", {
                        "type": kind, "run_id": run_id, "actor_id": run.agent_id, **fields,
                    })

            record("turn_start", request={"history": run.history, "tools": run.tools,
                                          "role": run.role, "model": run.model_alias})
            started = monotonic()
            self.executions[run_id] = (started, {"agent_id": run.agent_id, "stage": "准备执行"})
            try:
                result = await self._execute_turn(run, run_id)
            except (Exception, asyncio.CancelledError) as error:
                record("turn_error", duration_ms=round((monotonic() - started) * 1000), error_type=type(error).__name__, error=str(error))
                raise
            finally:
                self.executions.pop(run_id, None)
            record("turn_end", response=asdict(result), duration_ms=round((monotonic() - started) * 1000))
            return result

    async def _execute_turn(self, run: AgentRun, run_id: str) -> AgentResponse:
        """Run one Agent loop with bounded model recovery and tool feedback."""
        trace = self.config["trace"]["enabled"]
        task_id = next((item.get("task_id") for item in reversed(run.history)
                        if item.get("task_id")), None)
        started, progress = self.executions[run_id]
        backend = self.backends.for_agent(run.agent_id)
        if backend is not None:
            timeout = backend.profile.get("timeout_seconds", 1800)
            progress.update(stage="调用外接服务", timeout_seconds=timeout)
            if hasattr(backend, "progress"):
                backend.progress = progress
            latest_user = next((item for item in reversed(run.history)
                                if item.get("from") in {"me", "delegate"}), None)
            external_request = AgentRequest(
                agent_id=run.agent_id, name=run.name, role=run.role,
                scope_type=run.scope.kind, scope_id=run.scope.id,
                prompt=latest_user["text"] if latest_user else (run.history[-1]["text"] if run.history else ""),
                history=run.history)
            call_id = str(uuid4())
            if trace:
                self.memory_store.record(run.scope, "external_calls", {
                    "type": "external_request", "timeout_seconds": timeout, "run_id": run_id, "task_id": task_id,
                    "call_id": call_id, "actor_id": run.agent_id,
                    "backend_kind": self.config["agent_execution"].get(run.agent_id, {}).get("kind"),
                    "request": asdict(external_request),
                    "transport_input": backend.trace_input(external_request),
                })
            try:
                if self.approval_store is not None and self.config["agent_execution"].get(run.agent_id, {}).get("kind") == "process":
                    async def approve_external(event: dict) -> bool:
                        approval_id = self.approval_store.request_external(run.agent_id, run.scope, event)
                        if trace:
                            self.memory_store.record(run.scope, "external_calls", {
                                "type": "external_approval_request", "run_id": run_id,
                                "task_id": task_id, "call_id": call_id, "approval_id": approval_id,
                                "actor_id": run.agent_id, "event": event})
                        try:
                            permitted = await self.approval_store.wait(approval_id)
                        except asyncio.CancelledError:
                            self.approval_store.cancel(approval_id)
                            raise
                        if trace:
                            self.memory_store.record(run.scope, "external_calls", {
                                "type": "external_approval_decision", "run_id": run_id,
                                "task_id": task_id, "call_id": call_id, "approval_id": approval_id,
                                "actor_id": run.agent_id, "decision": "approve" if permitted else "reject"})
                        return permitted
                    external_result = await backend.run_detailed(external_request, approval=approve_external)
                else:
                    external_result = await backend.run_detailed(external_request)
                answer = external_result.text
            except asyncio.CancelledError:
                if trace:
                    self.memory_store.record(run.scope, "external_calls", {
                        "type": "external_error", "duration_ms": round((monotonic() - started) * 1000), "run_id": run_id, "task_id": task_id,
                        "call_id": call_id, "actor_id": run.agent_id,
                        "error_type": "CancelledError", "error": "external call cancelled",
                    })
                raise
            except Exception as error:
                if trace:
                    self.memory_store.record(run.scope, "external_calls", {
                        "type": "external_error", "duration_ms": round((monotonic() - started) * 1000), "run_id": run_id, "task_id": task_id,
                        "call_id": call_id, "actor_id": run.agent_id,
                        "error_type": type(error).__name__, "error": str(error),
                        "transport_output": getattr(error, "transport_output", None),
                        "http_response": (getattr(error.response, "text", None)
                                          if getattr(error, "response", None) is not None else None),
                    })
                detail = explain_external_failure(error)
                output = getattr(error, "transport_output", None)
                if isinstance(output, dict) and isinstance(output.get("exit_code"), int):
                    detail += f"（退出码 {output['exit_code']}）"
                if "timed out" in str(error):
                    detail += f"（上限 {timeout} 秒）"
                raise ExternalAgentFailure(detail) from error
            if trace:
                self.memory_store.record(run.scope, "external_calls", {
                    "type": "external_response", "duration_ms": round((monotonic() - started) * 1000), "run_id": run_id, "task_id": task_id,
                    "call_id": call_id, "actor_id": run.agent_id, "response": answer,
                    "transport_output": external_result.transport_output,
                })
            return AgentResponse(answer)
        prompts = self.config["prompts"]["agent"]
        system = build_system_prompt(self.config, run, self.memory_store,
                                     directory=self.agent_service is not None,
                                     workflows=self.workflow_executor is not None)
        messages = [{"role": "system", "content": system, "message_id": str(uuid4())}]
        messages.extend({"role": _history_role(run, item),
                         **({key: item.get(key) for key in ("source_start_message_id", "source_end_message_id")}
                            if item.get("sender_kind") == "compaction" else {}),
                         "source_id": str(item.get("id", "")), "message_id": str(item.get("id") or uuid4()),
                         "content": f"{item.get('speaker', run.name)}：{item['text']}" if item["from"] != "me" else item["text"]}
                        for item in run.history)
        tools_for_run = ToolRegistry(run.agent_id, run.tools, self.config,
                                     scope=run.scope, memory_store=self.memory_store,
                                     delegation_service=self.delegation_service,
                                     agent_service=self.agent_service, group_service=self.group_service,
                                     workflow_executor=self.workflow_executor)
        tool_executor = ToolExecutionLayer(tools_for_run, self.config, self.memory_store,
                                           approval_store=self.approval_store,
                                           require_approval=run.require_tool_approval, run_id=run_id)
        tools = tools_for_run.schemas() if self.model_gateway.supports_tools(run.model_alias) else []
        delegated_task_id = None
        tool_used = False
        delegated_targets = set()
        budget = self.config["tool_runtime"]["initial_tool_calls"]
        increment = self.config["tool_runtime"]["additional_tool_calls"]
        used = 0
        budget_stop = ""
        corrections = self.config["tool_execution"]["input_correction_prompts"]
        correct_input = False
        while True:
            round_tools = [] if budget_stop else tools
            try:
                compacted = await self.compactor.compact(ModelRequest(run.model_alias, messages, round_tools),
                                                         run.scope, run.agent_id, run_id)
            except Exception as error:
                if trace:
                    self.memory_store.record(run.scope, "model_calls", {
                        "type": "model_preparation_error", "run_id": run_id,
                        "task_id": task_id, "actor_id": run.agent_id,
                        "alias": run.model_alias, "request": {
                            "messages": messages, "tools": tools},
                        "error_type": type(error).__name__, "error": str(error),
                    })
                raise
            messages = compacted.messages
            provider_messages = [{key: value for key, value in item.items()
                                  if key in {"role", "content", "tool_calls", "tool_call_id", "name"}}
                                 for item in messages]
            if not round_tools and tools:
                provider_messages[0]["content"] += "\n" + prompts["budget"].format(reason=budget_stop)
            request = ModelRequest(alias=run.model_alias, messages=provider_messages, tools=round_tools)
            progress["stage"] = "等待模型回复"
            async def generate_traced():
                model_call_id = str(uuid4())
                if trace:
                    self.memory_store.record(run.scope, "model_calls", {
                        "type": "model_request", "phase": "agent", "run_id": run_id,
                        "task_id": task_id, "model_call_id": model_call_id,
                        "actor_id": run.agent_id, "alias": run.model_alias,
                        "message_ids": [item.get("message_id") for item in messages],
                        "request": {"messages": request.messages, "tools": request.tools},
                    })
                try:
                    result = await self.model_gateway.generate(request)
                except asyncio.CancelledError:
                    if trace:
                        self.memory_store.record(run.scope, "model_calls", {
                            "type": "model_error", "phase": "agent", "run_id": run_id,
                            "task_id": task_id, "model_call_id": model_call_id,
                            "actor_id": run.agent_id, "alias": run.model_alias,
                            "error_type": "CancelledError", "error": "model call cancelled",
                        })
                    raise
                except Exception as error:
                    if trace:
                        provider_response = getattr(error, "response", None)
                        self.memory_store.record(run.scope, "model_calls", {
                            "type": "model_error", "phase": "agent", "run_id": run_id,
                            "task_id": task_id, "model_call_id": model_call_id,
                            "actor_id": run.agent_id, "alias": run.model_alias,
                            "error_type": type(error).__name__, "error": str(error),
                            "provider_status": getattr(provider_response, "status_code", getattr(error, "status_code", None)),
                            "provider_response": getattr(provider_response, "text", getattr(error, "response_text", None)),
                        })
                    raise
                if trace:
                    self.memory_store.record(run.scope, "model_calls", {
                        "type": "model_response", "phase": "agent", "run_id": run_id,
                        "task_id": task_id, "model_call_id": model_call_id,
                        "actor_id": run.agent_id, "alias": run.model_alias,
                        "response": asdict(result),
                    })
                return result
            # Regenerate only the incomplete turn. Previous tool results remain in the request.
            retries = self.config["model"]["truncation_retries"]
            try:
                for attempt in range(retries + 1):
                    try:
                        result = await retry_operation(generate_traced, self.config["retry"]["agent_retry"])
                        break
                    except ModelOutputTruncated:
                        if attempt == retries:
                            raise
                        system_message = dict(provider_messages[0])
                        system_message["content"] += "\n" + prompts["truncated"]
                        request = ModelRequest(run.model_alias, [system_message, *provider_messages[1:]], round_tools)
            except ModelOutputTruncated:
                raise
            except Exception as error:
                if tool_used:
                    raise UncertainOutcomeError("Agent failed after tool activity; automatic replay is unsafe") from error
                raise
            if not result.tool_calls:
                if correct_input and corrections and not budget_stop and used < budget:
                    corrections -= 1
                    correct_input = False
                    messages[0] = {**messages[0], "message_id": str(uuid4()),
                                   "content": messages[0]["content"] + "\n" + prompts["correct_input"]}
                    continue
                return AgentResponse(result.text, delegated_task_id)
            limit = self.config["tool_runtime"]["max_calls_per_round"]
            if not round_tools:
                raise ToolLimitError("本轮未开放工具，模型请求的工具未执行")
            if len(result.tool_calls) > limit:
                raise ToolLimitError(f"模型一次请求了 {len(result.tool_calls)} 次工具调用，超过单轮上限 {limit}，本轮未执行")
            messages.append({"role": "assistant", "content": result.text,
                             "message_id": str(uuid4()),
                             "tool_calls": [{"id": call.id, "type": "function", "function": {"name": call.name,
                                             "arguments": json.dumps(call.arguments)}} for call in result.tool_calls]})
            for call in result.tool_calls:
                progress["stage"] = f"调用工具 · {call.name}"
                if used == budget and not budget_stop:
                    if self.approval_store is None:
                        budget_stop = "工具额度已用完，当前入口没有审批通道。"
                    else:
                        approval_id = self.approval_store.request_budget(
                            run.agent_id, run.name, run.scope, run_id, used, increment)
                        try:
                            if await self.approval_store.wait(approval_id):
                                budget += increment
                            else:
                                budget_stop = "工具额度未获追加。"
                        except asyncio.CancelledError:
                            self.approval_store.cancel(approval_id)
                            raise
                if budget_stop:
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "message_id": str(uuid4()), "content": budget_stop + " 本次工具未执行。"})
                    continue
                used += 1
                if call.name == "delegate_task":
                    target = (call.arguments.get("target_kind", "auto"), call.arguments.get("target_id", ""))
                    if all(isinstance(part, str) for part in target) and target in delegated_targets:
                        messages.append({"role": "tool", "tool_call_id": call.id, "message_id": str(uuid4()),
                                         "content": prompts["duplicate_delegation"]})
                        continue
                tool_used = True
                if trace:
                    self.memory_store.record(run.scope, "turns", {
                        "type": "tool_request", "run_id": run_id, "actor_id": run.agent_id,
                        "call_id": call.id, "tool": call.name, "arguments": call.arguments,
                    })
                output = await tool_executor.execute(ToolCall(call.id, run.agent_id, run.scope,
                                                              call.name, call.arguments))
                if call.name == "delegate_task" and output.success:
                    try:
                        new_task_id = json.loads(output.content).get("task_id")
                        if new_task_id:
                            delegated_targets.add(target)
                            task_id = delegated_task_id = new_task_id
                    except (ValueError, TypeError):
                        pass
                correct_input = output.error_code == "invalid_input"
                content = output.content
                if not output.success:
                    errors = self.config["prompts"]["tool_errors"]
                    guidance = errors.get(output.error_code, errors["default"])
                    content = f"[tool-error code={output.error_code} attempts={output.attempts}] {content}. {guidance}"
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content,
                                 "message_id": str(uuid4())})
