"""Verify a running delegated task stops, persists cancellation, and stays stopped."""

import asyncio
import httpx

from futurework.api.app import create_app
from futurework.home import ensure_home
from futurework.kinds import FRIEND
from futurework.runtime.agent_executor import AgentRuntime
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.contexts.types import ScopeKey
from futurework.kinds import ASSISTANT


def test_cancel_running_delegation(tmp_path, monkeypatch):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_respond(self, agent, history, scope):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(AgentRuntime, "respond", slow_respond)
    app = create_app(ensure_home(tmp_path / "home"))
    with app.state.database.transaction() as connection:
        app.state.database.insert_agent(connection, {
            "id": "worker", "name": "测试好友", "role": "分析项目", "icon": "测",
            "color": "#ffffff", "ink": "#000000", "model": "default_fast",
            "tools": [], "capabilities": {}, "approval": False, "status": "active", "version": 1})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            request = asyncio.create_task(app.state.task_runtime.agent.delegation_service.execute(
                "分析项目", FRIEND, "worker"))
            await asyncio.wait_for(started.wait(), 3)
            running = app.state.task_runtime.agent.delegation_service.list_running()
            assert len(running) == 1
            task_id = running[0]["id"]
            stop = await client.post(f"/api/v1/tasks/{task_id}/cancel")
            assert stop.status_code == 200
            await asyncio.wait_for(cancelled.wait(), 3)
            try:
                await asyncio.wait_for(request, 3)
                assert False, "delegation should be cancelled"
            except asyncio.CancelledError:
                pass
            task = (await client.get(f"/api/v1/tasks/{task_id}")).json()
            assert task["status"] == "cancelled"
            assert task["steps"][0]["status"] == "cancelled"
            assert (await client.post(f"/api/v1/tasks/{task_id}/cancel")).status_code == 409
            messages = (await client.get("/api/v1/conversations/assistant/messages")).json()
            assert any("已终止" in item["text"] for item in messages)

    asyncio.run(scenario())


def test_only_assistant_personal_chat_can_control_tasks(tmp_path):
    app = create_app(ensure_home(tmp_path / "home"))
    service = app.state.task_runtime.agent.delegation_service

    async def scenario():
        assistant = ToolRegistry(ASSISTANT, ["manage_running_tasks"], app.state.config,
                                 scope=ScopeKey(ASSISTANT, ASSISTANT), delegation_service=service)
        result = await assistant.execute("manage_running_tasks", {"operation": "list"})
        assert result.success and '"tasks": []' in result.content
        friend = ToolRegistry("friend", ["manage_running_tasks"], app.state.config,
                              scope=ScopeKey(FRIEND, "friend"), delegation_service=service)
        denied = await friend.execute("manage_running_tasks", {"operation": "list"})
        assert not denied.success

    asyncio.run(scenario())
