"""Persist one inbound turn and route it to an Agent or Team loop."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar

from futurework.integrations.model_gateway.adapters.base import ModelOutputTruncated
from futurework.runtime.team_runtime import TeamRuntime
from futurework.runtime.agent_executor import AgentRuntime
from futurework.runtime.tool_approvals import ToolApprovalStore
from futurework.services.delegation_service import DelegationService
from futurework.runtime.errors import ExternalAgentFailure, ToolLimitError, retry_operation
from futurework.runtime.run_params import RunParams
from futurework.runtime.task_factory import Task, TaskFactory, TaskKind, TaskResult
from futurework.extension_system.workflow_runner import WorkflowRunner
from futurework.contexts.types import ScopeKey
from futurework.kinds import FRIEND


_workflow_active: ContextVar[bool] = ContextVar("futurework_workflow_active", default=False)


class RequestConflict(Exception):
    """A client message ID already belongs to another conversation."""


class TaskRuntime:
    """Own idempotency, task lifecycle, routing, and replay-safe task recovery."""

    def __init__(self, *, database, config: dict, message_service,
                 agent_service, group_service, memory_store) -> None:
        self.database = database
        self.config = config
        self.message_service = message_service
        self.factory = TaskFactory()
        self.agent = AgentRuntime(config, memory_store=memory_store,
                                  approval_store=ToolApprovalStore(database, message_service, config))
        self.team = TeamRuntime(database, config, message_service, self.agent)
        self.agent.delegation_service = DelegationService(
            database, config, message_service, self.agent, self.team)
        self.agent.agent_service = agent_service
        self.agent.group_service = group_service
        self.workflow_runner = WorkflowRunner(config["home"], config["workflow"])
        self.agent.workflow_executor = self.run_workflow

    async def run_workflow(self, workflow_id: str, user_input: str) -> dict:
        """Execute one granted workflow without allowing recursive workflow calls."""
        if _workflow_active.get():
            raise ValueError("nested workflow runs are not supported")
        token = _workflow_active.set(True)
        try:
            async def execute_step(agent_id: str, prompt: str) -> str:
                agent = self.database.agent(agent_id)
                if not agent or agent["status"] != "active":
                    raise ValueError(f"workflow Agent {agent_id} is unavailable")
                answer = await self.agent.respond(agent, [{"from": "me", "text": prompt}], ScopeKey(FRIEND, agent_id))
                with self.database.transaction() as connection:
                    self.message_service.insert(connection, agent_id, "system", "Workflow", prompt)
                    self.message_service.insert(connection, agent_id, "agent", agent["name"], answer)
                return answer
            return await self.workflow_runner.run(workflow_id, user_input, execute_step)
        finally:
            _workflow_active.reset(token)

    def _duplicate(self, connection, params: RunParams) -> TaskResult | None:
        """Return the original result for a repeated client message ID."""
        row = connection.execute(
            "SELECT id, task_id, conversation_id, text FROM messages WHERE client_message_id=?",
            (params.client_message_id,),
        ).fetchone()
        if row is None:
            return None
        if row["conversation_id"] != params.conversation_id or row["text"] != params.message:
            raise RequestConflict("client message ID already used with different content")
        return TaskResult(message_id=row["id"], task_id=row["task_id"])

    async def handle(self, params: RunParams) -> TaskResult:
        """Build a task from the target alone, without intent classification."""
        with self.database.transaction() as connection:
            duplicate = self._duplicate(connection, params)
            if duplicate:
                return duplicate
        return await self.run(self.factory.create(params))

    async def run(self, task: Task) -> TaskResult:
        """Commit the user turn, then delegate execution to a typed Runtime."""
        params = task.params
        with self.database.transaction() as connection:
            duplicate = self._duplicate(connection, params)
            if duplicate:
                return duplicate
            user_message = self.message_service.insert(
                connection, params.conversation_id, "user", "你",
                params.message, params.client_message_id)
        task.status = "running"
        try:
            if task.kind is TaskKind.AGENT_CHAT:
                response = await retry_operation(
                    lambda: self.agent.handle_conversation(task, self.database, self.message_service),
                    self.config["retry"]["task_retry"])
                task_id = response.task_id
                if task_id:
                    with self.database.transaction() as connection:
                        connection.execute("UPDATE messages SET task_id=? WHERE id=?",
                                           (task_id, user_message["id"]))
            elif task.kind in {TaskKind.GROUP_SWARM, TaskKind.GROUP_CONTROLLED}:
                task.input_message = user_message
                await self.team.run(task)
                task_id = None
            else:
                raise ValueError(f"unsupported task kind: {task.kind}")
        except asyncio.CancelledError:
            task.status = "cancelled"
            return TaskResult(message_id=user_message["id"], status="cancelled")
        except Exception as error:
            task.status = "failed"
            reason = error.user_detail if isinstance(error, ExternalAgentFailure) else type(error).__name__
            if isinstance(error, (ModelOutputTruncated, ToolLimitError)):
                reason = str(error)
            with self.database.transaction() as connection:
                self.message_service.insert(
                    connection, params.conversation_id, "system", "系统",
                    f"执行失败：{reason}。消息已保存；请检查配置或稍后重试。")
            return TaskResult(message_id=user_message["id"], status="failed")
        task.status = "completed"
        return TaskResult(message_id=user_message["id"], task_id=task_id)
