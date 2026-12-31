"""Execute the assistant's explicit delegation tool requests against friends or teams."""

import json
from time import monotonic
from futurework.runtime.errors import ExternalAgentFailure, ToolLimitError
import asyncio
from uuid import uuid4

from futurework.algorithm import TaskPlanner
from futurework.contexts.types import ScopeKey
from futurework.runtime.agent import Agent
from futurework.database import decode_agent, utc_now
from futurework.runtime.run_params import RunParams
from futurework.runtime.task_factory import TaskFactory
from futurework.kinds import ASSISTANT, FRIEND, TEAM, DELEGATION_AUTO


class DelegationService:
    """Create a durable task only after the assistant actually calls delegate_task."""

    def __init__(self, database, config: dict, message_service,
                 agent_runtime, team_runtime) -> None:
        self.database = database
        self.config = config
        self.message_service = message_service
        self.agent_runtime = agent_runtime
        self.team_runtime = team_runtime
        self.planner = TaskPlanner(config)
        self.running: dict[str, asyncio.Task] = {}

    def list_running(self) -> list[dict]:
        """Show exact IDs and requests so the assistant can select the right task."""
        with self.database.transaction() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT id, conversation_id, request, status, created_at FROM tasks WHERE status='running' ORDER BY created_at DESC")]

    def cancel(self, task_id: str) -> dict:
        """Atomically mark an active task cancelled and interrupt its running coroutine."""
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise ValueError("task not found")
            if row["status"] != "running":
                raise ValueError(f"task is already {row['status']}")
            runner = self.running.get(task_id)
            if runner is None or runner.done():
                raise ValueError("task is not running in this server process")
            connection.execute("UPDATE tasks SET status='cancelled' WHERE id=? AND status='running'", (task_id,))
            connection.execute("UPDATE task_steps SET status='cancelled' WHERE task_id=? AND status IN ('assigned', 'running')", (task_id,))
            self.message_service.insert(connection, ASSISTANT, "system", "系统",
                                        f"任务 {task_id} 已终止。请发送修复指令，说明需要调整的地方。", task_id=task_id)
            if row["conversation_id"] != ASSISTANT:
                self.message_service.insert(connection, row["conversation_id"], "system", "系统",
                                            f"{self.config['ui']['assistant_name']}已终止此任务。", task_id=task_id)
            self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "cancelled"})
        runner.cancel()
        return {"task_id": task_id, "status": "cancelled"}

    async def execute(self, request: str, target_kind: str = DELEGATION_AUTO, target_id: str = "") -> str:
        """Plan and run one requested task, reporting persisted step results."""
        if not isinstance(request, str) or not request.strip():
            raise ValueError("delegation request is empty")
        request = request.strip()
        if target_kind not in {DELEGATION_AUTO, FRIEND, TEAM}:
            raise ValueError("unsupported delegation target")
        if target_kind != DELEGATION_AUTO and not target_id:
            raise ValueError("delegation target ID is required")
        if target_kind == TEAM:
            return await self._group(request, target_id)
        if target_kind == FRIEND:
            agent = self.database.agent(target_id)
            if not agent or agent["status"] != "active":
                raise ValueError("delegation friend is unavailable")
            assignments = [(agent, request, "explicit")]
        else:
            with self.database.transaction() as connection:
                agents = [decode_agent(row) for row in connection.execute(
                    "SELECT * FROM agents WHERE status='active'")]
            assignments = []
            missing = []
            for suggestion in self.planner.assign_steps(request, agents):
                agent = self.database.agent(suggestion.agent_id) if suggestion.agent_id else None
                if agent is None:
                    missing.append({"capability": suggestion.capability, "suggested_name": suggestion.suggested_name,
                                    "suggested_role": suggestion.suggested_role})
                else:
                    assignments.append((agent, suggestion.title, suggestion.capability))
            if missing:
                return json.dumps({"task_id": None, "status": "no_matching_friend", "missing": missing,
                                   "next_action": "Use manage_friend with an explicit model, tools and skills, then call delegate_task again."},
                                  ensure_ascii=False)
        task_id = str(uuid4())
        with self.database.transaction() as connection:
            connection.execute("INSERT INTO tasks VALUES (?, ?, ?, 'running', ?)",
                               (task_id, ASSISTANT, request, utc_now()))
            steps = []
            for agent, title, capability in assignments:
                step_id = str(uuid4())
                connection.execute("INSERT INTO task_steps VALUES (?, ?, ?, ?, ?, 'assigned', ?)",
                                   (step_id, task_id, agent["id"], capability, title, agent["version"]))
                steps.append((step_id, agent, title))
            names = "、".join(dict.fromkeys(agent["name"] for _, agent, _ in steps))
            self.message_service.insert(
                connection, ASSISTANT, "agent", self.config["ui"]["assistant_name"],
                f"已将任务交给{names}，正在后台执行。完成后我会在这里汇报结果。",
                task_id=task_id)
            self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "running"})
        self.running[task_id] = asyncio.current_task()
        try:
            return await self._run_steps(task_id, request, steps)
        finally:
            self.running.pop(task_id, None)

    async def _run_steps(self, task_id: str, request: str, steps: list) -> str:
        outputs = []
        for step_id, agent, title in steps:
            prompt = f"{self.config['prompts']['agent']['step']}\n总任务：{request}\n子任务：{title}"
            with self.database.transaction() as connection:
                connection.execute("UPDATE task_steps SET status='running' WHERE id=?", (step_id,))
                assignment = self.message_service.insert(
                    connection, agent["id"], "delegate", self.config["ui"]["assistant_name"],
                    prompt, task_id=task_id)
            started = monotonic()
            try:
                answer = await Agent(agent, self.agent_runtime).run(
                    [{**assignment, "from": "delegate"}], ScopeKey(FRIEND, agent["id"]))
            except (Exception, asyncio.CancelledError) as error:
                elapsed = round((monotonic() - started) * 1000)
                cancelled = isinstance(error, asyncio.CancelledError)
                status = "cancelled" if cancelled else "failed"
                reason = (str(error) if isinstance(error, (ExternalAgentFailure, ToolLimitError))
                          else f"{type(error).__name__}，请查看该好友的 turns.jsonl 日志")
                label = "任务已取消" if cancelled else f"任务失败 · {reason}"
                with self.database.transaction() as connection:
                    connection.execute("UPDATE task_steps SET status=? WHERE id=?", (status, step_id))
                    connection.execute("UPDATE tasks SET status=? WHERE id=? AND status='running'", (status, task_id))
                    self.message_service.insert(connection, agent["id"], "agent", agent["name"],
                                                f"{label}（耗时 {elapsed / 1000:.2f} 秒）", task_id=task_id)
                    self.database.emit(connection, "task.updated", {"task_id": task_id, "status": status})
                if cancelled:
                    raise
                return json.dumps({"task_id": task_id, "status": status, "agent_id": agent["id"],
                                   "duration_ms": elapsed, "error": reason}, ensure_ascii=False)
            outputs.append({"agent_id": agent["id"], "name": agent["name"], "title": title,
                            "duration_ms": round((monotonic() - started) * 1000), "answer": answer})
            with self.database.transaction() as connection:
                connection.execute("UPDATE task_steps SET status='completed' WHERE id=? AND status='running'", (step_id,))
                self.message_service.insert(connection, agent["id"], "agent", agent["name"], answer, task_id=task_id)
                self.database.emit(connection, "task_step.updated",
                                   {"task_id": task_id, "step_id": step_id, "status": "completed"})
        with self.database.transaction() as connection:
            connection.execute("UPDATE tasks SET status='completed' WHERE id=? AND status='running'", (task_id,))
            self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "completed"})
        return json.dumps({"task_id": task_id, "status": "completed", "outputs": outputs}, ensure_ascii=False)

    async def _group(self, request: str, group_id: str) -> str:
        """Send an explicit assignment to a group and execute its own team loop."""
        group = self.database.group(group_id)
        if not group or group["status"] != "active":
            raise ValueError("delegation group is unavailable")
        task_id = str(uuid4())
        with self.database.transaction() as connection:
            connection.execute("INSERT INTO tasks VALUES (?, ?, ?, 'running', ?)",
                               (task_id, group_id, request, utc_now()))
            self.message_service.insert(
                connection, ASSISTANT, "agent", self.config["ui"]["assistant_name"],
                f"已将任务交给群聊「{group['name']}」，正在后台执行。完成后我会在这里汇报结果。",
                task_id=task_id)
            assignment = self.message_service.insert(connection, group_id, "delegate", self.config["ui"]["assistant_name"],
                                        f"请协作处理：{request}", task_id=task_id)
            self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "running"})
        params = RunParams.from_platform("schedule", {**group, "kind": TEAM},
                                         request, f"delegate:{task_id}")
        task = TaskFactory().create(params)
        self.running[task_id] = asyncio.current_task()
        try:
            task.input_message = assignment
            completed = await self.team_runtime.run(task)
            if not completed:
                raise RuntimeError("team produced no completed replies")
        except asyncio.CancelledError:
            with self.database.transaction() as connection:
                connection.execute("UPDATE tasks SET status='cancelled' WHERE id=? AND status='running'", (task_id,))
                self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "cancelled"})
            raise
        except Exception as error:
            with self.database.transaction() as connection:
                connection.execute("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
                self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "failed"})
            return json.dumps({"task_id": task_id, "status": "failed",
                               "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False)
        finally:
            self.running.pop(task_id, None)
        with self.database.transaction() as connection:
            connection.execute("UPDATE tasks SET status='completed' WHERE id=? AND status='running'", (task_id,))
            self.database.emit(connection, "task.updated", {"task_id": task_id, "status": "completed"})
        return json.dumps({"task_id": task_id, "status": "completed", "group_id": group_id,
                           "recent_messages": self.database.messages(group_id, 5)}, ensure_ascii=False)
