"""Verify a task routes by conversation and repeats cannot rerun an Agent."""

import asyncio
from uuid import uuid4

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.runtime.agent_executor import AgentResponse
from futurework.runtime.run_params import RunParams
from futurework.runtime.task_factory import TaskFactory, TaskKind
from tests.support import sample_home


def test_factory_routes_assistant_and_friend_through_one_agent_kind():
    factory = TaskFactory()
    cases = [
        ({"id": "assistant", "kind": "assistant", "name": "小未"}, TaskKind.AGENT_CHAT),
        ({"id": "research", "kind": "agent", "name": "知知"}, TaskKind.AGENT_CHAT),
        ({"id": "ideas", "kind": "group", "name": "灵感", "mode": "swarm"}, TaskKind.GROUP_SWARM),
        ({"id": "launch", "kind": "group", "name": "发布", "mode": "controlled"}, TaskKind.GROUP_CONTROLLED),
    ]
    for target, expected in cases:
        params = RunParams.from_http(target, "  开始处理  ", str(uuid4()))
        task = factory.create(params)
        assert params.message == "开始处理"
        assert task.params is params
        assert task.kind is expected
        assert task.id


def test_duplicate_assistant_request_runs_agent_once(tmp_path, monkeypatch):
    calls = []

    async def respond(self, agent, history, scope=None):
        calls.append(agent["id"])
        return AgentResponse("你好")

    monkeypatch.setattr("futurework.model.AgentRuntime.respond_with_result", respond)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    payload = {"client_message_id": str(uuid4()), "body": "你好"}
    first = client.post("/api/v1/conversations/assistant/messages", json=payload)
    second = client.post("/api/v1/conversations/assistant/messages", json=payload)
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert calls == ["assistant"]
    assert len(client.get("/api/v1/conversations/assistant/messages").json()) == 2
    assert client.post("/api/v1/conversations/research/messages", json=payload).status_code == 409
    assert client.post("/api/v1/conversations/assistant/messages", json={**payload, "body": "不同内容"}).status_code == 409


def test_concurrent_teams_bind_distinct_agents_to_shared_executor(tmp_path, monkeypatch):
    app = create_app(sample_home(tmp_path / "home"))
    runtime = app.state.task_runtime
    turns = []

    async def respond(self, history, scope):
        turns.append((scope.id, self, history))
        await asyncio.sleep(0)
        if self.id == "assistant":
            if "汇报本轮" in history[-1]["text"]:
                return "汇报完成"
            if any(item["text"] == "launch 回复" for item in history):
                return '{"action":"finish"}'
            return '{"action":"delegate","agent_id":"design"}'
        return f"{scope.id} 回复"

    monkeypatch.setattr("futurework.runtime.agent.Agent.run", respond)

    async def run_group(group_id):
        target = dict(app.state.database.group(group_id), kind="group")
        params = RunParams.from_http(target, f"{group_id} 请求 @小绘", str(uuid4()))
        await runtime.handle(params)

    async def run_both():
        await asyncio.gather(run_group("ideas"), run_group("launch"))

    asyncio.run(run_both())
    swarm = [agent for group, agent, _ in turns if group == "ideas"]
    controlled = [agent for group, agent, _ in turns if group == "launch"]
    assert [agent.id for agent in swarm] == ["design"]
    assert [agent.id for agent in controlled] == ["assistant", "design", "assistant", "assistant"]
    assert controlled[0] is controlled[2] is controlled[3]
    assert swarm[0] is not controlled[1]
    for group, agent, history in turns:
        assert agent.runtime is runtime.agent
        assert history[0]["text"] == f"{group} 请求 @小绘"
        other = "ideas" if group == "launch" else "launch"
        assert all(other not in item["text"] for item in history)
