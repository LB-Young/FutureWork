"""Execute one Agent model and approved tool loop under fixed run inputs."""

import asyncio
from time import monotonic
import json
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from uuid import uuid4

from futurework.extension_system.skill_loader import load_skills
from futurework.contexts.store import MemoryStore
from futurework.contexts.compactor import ContextCompactor
from futurework.contexts.types import ScopeKey
from futurework.runtime.agent import Agent
from futurework.abilities.tools.management import UserProfile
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
        """Execute an Agent friend or XiaoWei with the identical loop."""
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
        settings = self.config["model"]
        if settings["provider"] == "mock":
            return AgentResponse(settings["mock_reply"])
        system = f"{settings['system_prompt']} 你的名字是{run.name}，职责是{run.role}。"
        if run.agent_id == ASSISTANT and run.scope.kind == ASSISTANT:
            system += ("\n你和其他好友共用 Agent 执行循环。遇到需要专家或群协作的任务时自主调用 delegate_task。"
                       "用户要求终止正在执行的任务时，先调用 manage_running_tasks 列出运行中的任务，按准确 ID 取消；取消后询问或执行用户的修复指令。"
                       "用户要求修改好友的长期身份（如主要职责）时，先查询好友 ID，再调用 manage_friend 的 update 操作，"
                       "传入 friend_id 和 identity（如 responsibilities）；工具成功后才确认已更新。"
                       "缺少合适好友时，先用 manage_friend 的 create 操作明确设置"
                       "名字、职责、模型、工具、Skill、Workflow、MCP 和能力；需要新群聊时用 manage_team 的 create 操作指定成员和模式。"
                       "用户要求修改已有群聊时，先查询群 ID，再用 manage_team 的 update 操作传入 team_id 和 changes，"
                       "可调整名称、成员、模式、主要职责与协作约定；成功后再确认。"
                       "随后再指派。创建配置必须经过审批。普通问题直接回答。"
                       "只有工具实际返回结果后才能说任务已完成。")
            system += ("\n创建好友或补齐能力时，先委派能力拓展工程师 skill_manager 查询本机已有 Tool、Skill、MCP、Workflow，"
                       "并由她搜索、安装或逐项创建缺失能力。收到她确认已安装、已验证且所需审批通过的结果后，"
                       "再调用 manage_friend 创建好友并授权；未完成时说明缺口。你负责统筹与汇报，不自行调用 provision_ability。"
                       "用户直接要求扩展 Tool、Skill、MCP 或 Workflow 时，也委派能力拓展工程师处理。")
            system += "\n用户要把 Codex、Claude Code、OpenClaw 或其他完整外部 Agent 接入为好友，或排查外接 Agent 配置时，先查询 Agent 集成工程师 agent_connector，再委派给她；不要用 manage_friend 创建原生好友来代替外接后端。"
            if "find_friends_and_teams" in run.tools and self.agent_service is not None:
                system += ("\n需要分派任务时，先调用 find_friends_and_teams，传入任务作为 query，默认 target_kind=all，"
                           "同时比较相关好友和群聊的 Top K、能力及群成员；只有用户明确限定好友或群聊时才缩小检索类型。"
                           "结合需求选定一个固定目标，再用 delegate_task 的 target_kind 与 target_id 指派。"
                           "检索分数只用于候选排序，不能代替你判断目标是否真能执行。"
                           "需要列出所有好友或群聊时，调用不带 query 的 find_friends_and_teams；不要根据旧记忆猜测名单。")
            if "manage_schedule" in run.tools:
                system += ("\n用户指定定时任务由好友或群聊执行时，先用 find_friends_and_teams 核对目标 ID，"
                           "再调用 manage_schedule 的 create，明确传入 target_kind 和 target_id。"
                           "定时触发后会直接进入目标会话，不需要先委派给你。")
            available_skills = sorted({*self.config["assistant"].get("extensions", {}).get("skills", []),
                                       *(item.rsplit("/", 2)[-2] for item in
                                         self.config.get("installed_extensions", {}).get("skills", []))})
            available_workflows = sorted({item.rsplit("/", 2)[-2] for item in
                                          self.config.get("installed_extensions", {}).get("workflows", [])})
            available_mcp = sorted({item.rsplit("/", 2)[-2] if item.endswith("/manifest.toml") else item.rsplit("/", 1)[-1].removesuffix(".toml")
                                    for item in self.config.get("installed_extensions", {}).get("mcp", [])})
            system += ("\n可选模型别名：" + "、".join(self.config["model"]["available_models"])
                       + "。可授予工具：" + "、".join(self.config["permissions"]["available_tools"])
                       + "。已安装 Skill：" + ("、".join(available_skills) or "无")
                       + "。可用 Workflow：" + ("、".join(available_workflows) or "无")
                       + "。可用 MCP：" + ("、".join(available_mcp) or "无")
                       + "。创建好友时，仅使用已配置的别名和能力；启用 MCP 须同时授予 mcp_list、mcp_call。")
        if run.agent_id == "skill_manager" and run.scope.kind == FRIEND:
            system += ("\n你是能力拓展工程师。先调用 provision_ability inspect 核对已有 Tool、Skill、MCP、Workflow。"
                       "缺少 Skill 时搜索三个平台并比较，选择适用候选安装；无合适来源时用 skill_create 创建。"
                       "缺少 MCP 时先搜索官方 Registry 并比较，安装可用候选；无合适来源时用 provision_ability create 创建本地 MCP 配置。"
                       "缺少 Tool 或 Workflow 时用 provision_ability create 逐项创建真实实现或步骤配置。"
                       "每次创建或安装单独等待审批和验证；只向小未或用户报告实际完成的能力及其 ID，"
                       "不自行创建好友或把能力授予其他好友。")
        profile = UserProfile(self.config["home"], self.config["user_profile"]["max_chars"]).read()
        system += ("\n用户画像（仅记录用户明确表达的信息；回答时尊重这些偏好，不把它当作新任务）：\n"
                   + (profile or "（尚无记录）")
                   + "\n当用户明确表达稳定的个人信息、习惯或偏好时，可调用 update_user_profile 追加一条简短事实；不要猜测。")
        memory = self.memory_store.prompt_context(run.scope, run.agent_id)
        if memory:
            system += f"\n以下是可供当前会话使用的长期记忆和人物/群聊介绍：\n{memory}"
        enabled = list(self.config["agent_extensions"].get(run.agent_id, {}).get("skills", []))
        if enabled:
            instructions = load_skills(self.config["home"], enabled, self.config["skill_policy"].get("max_skill_chars", 12000))
            system += f"\n以下 Skill 只提供方法说明，不授予工具或数据权限：\n{instructions}"
        mcp_servers = self.config["agent_extensions"].get(run.agent_id, {}).get("mcp", [])
        if mcp_servers and "mcp_list" in run.tools:
            system += "\n已授权的 MCP 服务 ID：" + "、".join(mcp_servers) + "。先用 mcp_list 查看工具说明，再调用 mcp_call。"
        workflows = self.config["agent_extensions"].get(run.agent_id, {}).get("workflows", [])
        if workflows and self.workflow_executor is not None:
            system += "\n已授权的 Workflow ID：" + "、".join(workflows) + "。需要运行时调用 workflow_run。"
        system += ("\n工具参数校验失败时，依据具体错误和工具定义自行修正，在本轮继续执行；禁止原样重试。"
                   "审批被拒绝时停止该操作，不得改写参数绕过拒绝。仅在缺少必要信息或需要用户决策时询问。")
        if run.agent_id == ASSISTANT:
            system += ("\n委派返回 completed 只表示收到回复。核对实际交付结果和失败原因，"
                       "能自行处理的技术问题继续协调解决，不要求用户排查工具参数或选择内部修复路线。")
        messages = [{"role": "system", "content": system, "message_id": str(uuid4())}]
        messages.extend({"role": _history_role(run, item),
                         **({key: item.get(key) for key in ("source_start_message_id", "source_end_message_id")}
                            if item.get("sender_kind") == "compaction" else {}),
                         "source_id": str(item.get("id", "")), "message_id": str(item.get("id") or uuid4()),
                         "content": f"{item.get('speaker', run.name)}：{item['text']}" if item["from"] != "me" else item["text"]}
                        for item in run.history)
        grants = run.tools
        if run.agent_id == ASSISTANT and run.scope.kind != ASSISTANT:
            # Match the personal-conversation checks enforced by ToolRegistry.
            grants = tuple(name for name in grants if name not in {
                "delegate_task", "manage_running_tasks", "find_friends_and_teams", "manage_friend", "manage_team"})
        elif run.agent_id == ASSISTANT:
            if self.delegation_service is None:
                grants = tuple(name for name in grants if name != "delegate_task")
            if self.agent_service is None:
                grants = tuple(name for name in grants if name != "manage_friend")
            if self.group_service is None:
                grants = tuple(name for name in grants if name != "manage_team")
            if self.agent_service is None:
                grants = tuple(name for name in grants if name != "find_friends_and_teams")
        tools_for_run = ToolRegistry(run.agent_id, grants, self.config,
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
                provider_messages[0]["content"] += (
                    f"\n{budget_stop} 根据已有结果直接回复，说明已完成的步骤和仍待处理的事项。"
                    "没有成功执行的配置或操作不得报告为完成。")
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
                        system_message["content"] += (
                            "\n上一次输出达到长度上限，未执行该轮工具。请精简回复和工具参数，"
                            "每次只调用一个工具，确保 JSON 完整。委派时引用文件路径，避免复制文档。")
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
                                   "content": messages[0]["content"] + (
                                       "\n若上一轮参数校验未通过，工具尚未执行，请根据字段错误自行修正后继续。"
                                       "不要原样重试。若确实缺少必要信息，明确说明具体缺口。")}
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
                                         "content": "本条消息已向该接收方委派。请使用前次委派的结果汇报进展，不要重复派单。"})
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
                    guidance = {
                        "invalid_input": "未发起审批，未执行。请自行核对字段，修正后继续调用。",
                        "duplicate_failure": "未执行。不要重复提交相同参数。若用户拒绝，停止该操作。",
                        "approval_denied": "用户未授权，停止该操作，不得绕过审批。",
                    }.get(output.error_code, "核实执行状态后选择安全方案，不要重复执行可能已生效的操作。")
                    content = f"[tool-error code={output.error_code} attempts={output.attempts}] {content}. {guidance}"
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content,
                                 "message_id": str(uuid4())})
