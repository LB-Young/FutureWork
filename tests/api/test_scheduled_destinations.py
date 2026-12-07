"""Verify due jobs execute in the chosen assistant, friend, or Team conversation."""

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from futurework.abilities.tools.schedule import ScheduleStore
from futurework.api.app import create_app, dispatch_scheduled_request
from futurework.contexts.types import ScopeKey
from futurework.runtime.agent_executor import AgentResponse
from futurework.runtime.tool_dispatch import ToolRegistry
from tests.support import sample_home


def test_scheduled_jobs_dispatch_directly_to_each_runtime(tmp_path, monkeypatch):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    database = app.state.database
    config = app.state.config
    runtime = app.state.task_runtime
    group = TestClient(app).post("/api/v1/groups", json={
        "name": "定时研究群", "member_ids": ["image", "video"], "mode": "swarm"}).json()

    async def friend_reply(agent, history, scope):
        expected_kind = "assistant" if agent["id"] == "assistant" else "agent"
        assert scope == ScopeKey(expected_kind, agent["id"])
        return AgentResponse(f"{agent['name']}直接回复")

    async def group_reply(agent, history, scope):
        assert scope == ScopeKey("group", group["id"])
        return f"{agent['name']}在群内回复"

    monkeypatch.setattr(runtime.agent, "respond_with_result", friend_reply)
    monkeypatch.setattr(runtime.agent, "respond", group_reply)
    store = ScheduleStore(home, config["schedule"])
    due = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    for kind, target_id in (("assistant", "assistant"), ("agent", "image"), ("group", group["id"])):
        job = store.create(f"投递给{kind}", due, target_kind=kind, target_id=target_id)
        asyncio.run(dispatch_scheduled_request(job, database, config, runtime))
        history = database.messages(target_id, 100)
        assert any(item["text"] == f"投递给{kind}" for item in history)
        assert any("直接回复" in item["text"] or "在群内回复" in item["text"] for item in history)
    assert not any(item["text"] == "投递给agent" for item in database.messages("assistant", 100))
    assert not any(item["text"] == "投递给group" for item in database.messages("assistant", 100))


def test_schedule_tool_checks_target_and_friends_cannot_redirect(tmp_path):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    database = app.state.database
    service = type("Service", (), {"database": database})()
    when = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    assistant = ToolRegistry("assistant", ["manage_schedule"], config,
                             scope=ScopeKey("assistant", "assistant"),
                             agent_service=service, group_service=service)
    args = {"operation": "create", "prompt": "分析论文", "run_at": when,
            "target_kind": "agent", "target_id": "image"}
    created = asyncio.run(assistant.execute("manage_schedule", args))
    assert created.success and '"target_id": "image"' in created.content
    group = asyncio.run(assistant.execute("manage_schedule", {
        **args, "target_kind": "group", "target_id": "multimedia"}))
    assert group.success and '"target_id": "multimedia"' in group.content
    assert not asyncio.run(assistant.execute("manage_schedule", {**args, "target_id": "missing"})).success
    friend = ToolRegistry("image", ["manage_schedule"], config,
                          scope=ScopeKey("agent", "image"),
                          agent_service=service, group_service=service)
    assert not asyncio.run(friend.execute("manage_schedule", {**args, "target_id": "video"})).success
    own = asyncio.run(friend.execute("manage_schedule", {
        "operation": "create", "prompt": "我的提醒", "run_at": when}))
    assert own.success and '"target_id": "image"' in own.content
