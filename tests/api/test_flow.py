"""Exercise assistant dispatch, config writes, approvals, and both Team modes."""

import asyncio
import json
import tomllib
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from futurework.api.app import create_app
from tests.support import sample_home
from futurework.integrations.model_gateway.gateway import ModelGateway
from futurework.integrations.model_gateway.types import ModelResult, ToolCall
from futurework.runtime.agent_executor import AgentResponse
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.contexts.types import ScopeKey
from futurework.abilities.tools.find_friends_and_teams import handler as directory_handler
from futurework.config_store.writer import ConfigStore
from futurework.services.delegation_service import DelegationService
from futurework.services.message_service import MessageService


def send(client, conversation_id, body):
    """Submit one idempotent user message to a conversation."""
    return client.post(f"/api/v1/conversations/{conversation_id}/messages",
                       json={"client_message_id": str(uuid4()), "body": body})


def test_assistant_dispatch_and_agent_file_survive_restart(tmp_path, monkeypatch):
    async def fake_generate(self, request):
        system = request.messages[0]["content"]
        if "你的名字是小未" in system:
            if any(message.get("role") == "tool" for message in request.messages):
                return ModelResult("专家已经完成。")
            return ModelResult(tool_calls=[ToolCall("delegate", "delegate_task",
                                                    {"request": "请做竞品分析"})])
        return ModelResult("竞品分析初稿已完成")

    monkeypatch.setattr(ModelGateway, "generate", fake_generate)
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    created_response = client.post("/api/v1/agents", json={"name": "竞品专家", "role": "竞品分析",
                                   "capabilities": {"analysis.competitor": 0.95}})
    assert created_response.status_code == 201
    response = send(client, "assistant", "请做竞品分析")
    assert response.status_code == 202
    task = client.get(f"/api/v1/tasks/{response.json()['task_id']}").json()
    assert task["status"] == "completed"
    created = created_response.json()
    with (home / "abilities" / "friends" / f"{created['id']}.toml").open("rb") as source:
        assert tomllib.load(source)["model"]["id"] == "default_fast"
    assert any(item["id"] == created["id"] for item in TestClient(create_app(home)).get("/api/v1/agents").json())


def test_delegation_ack_is_saved_before_friend_finishes(tmp_path):
    app = create_app(sample_home(tmp_path / "home"))
    database = app.state.database
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowFriend:
        async def respond(self, agent, history, scope):
            assert history[-1]["from"] == "delegate"
            assert history[-1]["speaker"] == "小未"
            assert "总任务：分析项目" in history[-1]["text"]
            started.set()
            await release.wait()
            return "项目分析已完成"

    service = DelegationService(database, app.state.config, MessageService(database), SlowFriend(), None)

    async def run():
        pending = asyncio.create_task(service.execute("分析项目", "agent", "research"))
        await asyncio.wait_for(started.wait(), 1)
        messages = database.messages("assistant", 10)
        ack = messages[-1]
        assert ack["speaker"] == "小未"
        assert "知知" in ack["text"] and "后台执行" in ack["text"]
        assignment = database.messages("research", 10)
        assert len(assignment) == 1
        assert assignment[0]["speaker"] == "小未"
        assert assignment[0]["from"] == "delegate"
        assert assignment[0]["task_id"] == ack["task_id"]
        assert database.inbox(app.state.config, "recent") is not None
        release.set()
        outcome = json.loads(await pending)
        assert outcome["status"] == "completed"
        assert database.messages("assistant", 10)[-1]["task_id"] == outcome["task_id"]

    asyncio.run(run())


def test_delegation_ack_is_saved_before_group_finishes(tmp_path):
    app = create_app(sample_home(tmp_path / "home"))
    database = app.state.database
    group = database.group("launch")
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowTeam:
        async def run(self, task):
            started.set()
            await release.wait()
            return ["已完成"]

    service = DelegationService(database, app.state.config, MessageService(database), None, SlowTeam())

    async def run():
        pending = asyncio.create_task(service.execute("讨论发布", "group", group["id"]))
        await asyncio.wait_for(started.wait(), 1)
        ack = database.messages("assistant", 10)[-1]
        assert group["name"] in ack["text"] and "后台执行" in ack["text"]
        assignment = database.messages(group["id"], 10)[-1]
        assert assignment["task_id"] == ack["task_id"]
        assert assignment["speaker"] == "小未" and assignment["from"] == "delegate"
        release.set()
        assert json.loads(await pending)["status"] == "completed"

    asyncio.run(run())


def test_assistant_chat_stays_in_its_own_conversation(tmp_path, monkeypatch):
    async def fake_respond(self, agent, history, scope=None):
        return AgentResponse("你好，我是小未。")

    monkeypatch.setattr("futurework.model.AgentRuntime.respond_with_result", fake_respond)
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    response = send(client, "assistant", "你好")
    assert response.status_code == 202
    assert response.json()["task_id"] is None
    messages = client.get("/api/v1/conversations/assistant/messages").json()
    assert [item["speaker"] for item in messages] == ["你", "小未"]


def test_assistant_directory_tool_reads_current_friends_and_teams(tmp_path, monkeypatch):
    seen = []

    async def fake_generate(self, request):
        if request.messages[-1]["role"] == "tool":
            directory = json.loads(request.messages[-1]["content"])
            seen.append(directory)
            return ModelResult("团队有小未和数据专家，数据组包含数据专家。")
        assert "find_friends_and_teams" in {tool["function"]["name"] for tool in request.tools}
        assert "当前团队 Agent 好友" not in request.messages[0]["content"]
        return ModelResult(tool_calls=[ToolCall("directory-1", "find_friends_and_teams", {})])

    monkeypatch.setattr(ModelGateway, "generate", fake_generate)
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    friend = client.post("/api/v1/agents", json={"name": "数据专家", "role": "分析数据"}).json()
    client.post("/api/v1/groups", json={"name": "数据组", "member_ids": [friend["id"]], "mode": "swarm"})
    assert send(client, "assistant", "团队有哪些人").status_code == 202
    assert any(item["name"] == "数据专家" for item in seen[0]["friends"])
    assert any(team["name"] == "数据组" and team["members"][0]["name"] == "数据专家"
               for team in seen[0]["teams"])
    assert seen[0]["assistant"]["name"] == "小未"

    registry = ToolRegistry("image", ["find_friends_and_teams"], client.app.state.config,
                            scope=ScopeKey("agent", "image"),
                            agent_service=SimpleNamespace(database=client.app.state.database,
                                                          config=client.app.state.config))
    assert not asyncio.run(registry.execute("find_friends_and_teams", {})).success

    service = SimpleNamespace(database=client.app.state.database, config=client.app.state.config,
                              config_store=ConfigStore(home))
    image_matches = json.loads(directory_handler.run({"query": "生成图片", "top_k": 2}, service))
    assert image_matches["matches"][0]["name"] == "图像工程师"
    assert len(image_matches["matches"]) == 2
    new_friend = json.loads(directory_handler.run({"query": "分析数据", "target_kind": "agent", "top_k": 1}, service))
    assert new_friend["matches"][0]["id"] == friend["id"]
    mixed = json.loads(directory_handler.run({"query": "生成图片和视频", "top_k": 3}, service))
    assert mixed["matches"][0]["kind"] == "group"
    only_teams = json.loads(directory_handler.run({"target_kind": "group"}, service))
    assert only_teams["friends"] == [] and only_teams["teams"]
    team_match = json.loads(directory_handler.run({"query": "生成图片和视频", "target_kind": "group", "top_k": 1}, service))
    assert team_match["matches"][0]["kind"] == "group"
    with pytest.raises(ValueError, match="top_k"):
        directory_handler.run({"query": "生成图片", "top_k": client.app.state.config["directory_search"]["max_top_k"] + 1}, service)


def test_assistant_searches_before_delegating_to_a_fixed_friend(tmp_path, monkeypatch):
    calls = []

    async def fake_generate(self, request):
        if "你的名字是小未" not in request.messages[0]["content"]:
            return ModelResult("图像工程师已完成图片方案。")
        if request.messages[-1]["role"] == "tool":
            outcome = json.loads(request.messages[-1]["content"])
            if "matches" in outcome:
                chosen = outcome["matches"][0]
                calls.append(("searched", chosen["id"]))
                return ModelResult(tool_calls=[ToolCall("delegate", "delegate_task", {
                    "request": "生成图片", "target_kind": "agent", "target_id": chosen["id"]})])
            return ModelResult("图片任务已交给图像工程师并完成。")
        calls.append(("search", None))
        return ModelResult(tool_calls=[ToolCall("directory", "find_friends_and_teams", {
            "query": "生成图片", "target_kind": "agent", "top_k": 2})])

    monkeypatch.setattr(ModelGateway, "generate", fake_generate)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    result = send(client, "assistant", "生成图片")
    assert result.status_code == 202
    assert calls == [("search", None), ("searched", "image")]
    task = client.get(f"/api/v1/tasks/{result.json()['task_id']}").json()
    assert task["status"] == "completed"
    assert task["steps"][0]["agent_id"] == "image"


def test_approval_updates_agent_toml(tmp_path):
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    original = client.get("/api/v1/agents/code").json()
    proposal = {"expected_version": original["version"], "model": "default_fast",
                "tools": ["write"], "approval": True}
    pending = client.patch("/api/v1/agents/code", json=proposal)
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending_approval"
    with client.app.state.database.transaction() as connection:
        connection.execute("UPDATE approvals SET expires_at='2000-01-01' WHERE id=?", (pending.json()["approval_id"],))
    client = TestClient(create_app(home))
    review = client.get("/api/v1/approvals").json()[0]
    assert review["id"] == pending.json()["approval_id"] and not review["expires_at"]
    decision = client.post(f"/api/v1/approvals/{pending.json()['approval_id']}/decision", json={"decision": "approve"})
    assert decision.status_code == 200
    with (home / "abilities" / "friends" / "code.toml").open("rb") as source:
        assert tomllib.load(source)["tools"] == ["write"]


def test_swarm_and_controlled_group_replies(tmp_path, monkeypatch):
    async def equal_scores(query, members, settings=None):
        return [0.5] * len(members)

    monkeypatch.setattr("futurework.runtime.swarm_ranker._scores", equal_scores)

    async def fake_respond(self, agent, history, scope=None):
        if agent["id"] == "assistant":
            return "NO_SUMMARY" if "汇报本轮" in history[-1]["text"] else '{"action":"delegate","agent_id":"design"}'
        return f"{agent['name']} 的回复"

    monkeypatch.setattr("futurework.model.AgentRuntime.respond", fake_respond)
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    swarm = client.post("/api/v1/groups", json={"name": "自由讨论", "member_ids": ["design", "write"], "mode": "swarm"})
    assert swarm.status_code == 201
    swarm_id = swarm.json()["id"]
    assert send(client, swarm_id, "一起想想").status_code == 202
    speakers = [item["speaker"] for item in client.get(f"/api/v1/conversations/{swarm_id}/messages").json()]
    assert speakers == ["你", "小绘", "言言"]
    controlled = client.post("/api/v1/groups", json={"name": "中控讨论", "member_ids": ["design", "write"], "mode": "controlled"})
    assert controlled.status_code == 201
    controlled_id = controlled.json()["id"]
    assert send(client, controlled_id, "请安排设计").status_code == 202
    speakers = [item["speaker"] for item in client.get(f"/api/v1/conversations/{controlled_id}/messages").json()]
    assert speakers == ["你", "小绘"]


def test_installed_web_page_and_bootstrap_are_served(tmp_path):
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    assert "FutureWork" in client.get("/").text
    assert "Live Agent Team client" in client.get("/app.js").text
    bootstrap = client.get("/api/v1/bootstrap").json()
    assert bootstrap["model_provider"] == "registry"
    assert "default_fast" in bootstrap["models"]


def test_manual_agent_edit_reloads_without_mixing_private_chats(tmp_path, monkeypatch):
    async def fake_respond(self, agent, history, scope=None):
        assert all(item["conversation_id"] == agent["id"] for item in history)
        return f"{agent['name']} 知道这条私聊"

    monkeypatch.setattr("futurework.model.AgentRuntime.respond", fake_respond)
    home = sample_home(tmp_path / "home")
    first = TestClient(create_app(home))
    assert send(first, "research", "只告诉知知的秘密").status_code == 202
    assert first.get("/api/v1/conversations/code/messages").json() == []
    path = home / "abilities" / "friends" / "research.toml"
    path.write_text(path.read_text().replace('role = "研究与洞察"', 'role = "专项研究"'))
    restarted = TestClient(create_app(home))
    assert restarted.get("/api/v1/agents/research").json()["role"] == "专项研究"
    assert len(restarted.get("/api/v1/conversations/research/messages").json()) == 2


def test_controlled_group_can_assign_two_members_and_summarize(tmp_path, monkeypatch):
    decisions = []
    async def fake_respond(self, agent, history, scope=None):
        if agent["id"] == "assistant":
            if "汇报本轮" in history[-1]["text"]:
                return "任务已汇总"
            decisions.append([item["speaker"] for item in history if "speaker" in item])
            return ('{"action":"delegate","agent_id":"design"}' if len(decisions) == 1
                    else '{"action":"delegate","agent_id":"write"}')
        return f"{agent['name']} 已完成"

    monkeypatch.setattr("futurework.model.AgentRuntime.respond", fake_respond)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    response = client.post("/api/v1/groups", json={"name": "联合发布", "member_ids": ["design", "write"], "mode": "controlled"})
    group_id = response.json()["id"]
    assert send(client, group_id, "请设计并写发布文案").status_code == 202
    speakers = [item["speaker"] for item in client.get(f"/api/v1/conversations/{group_id}/messages").json()]
    assert speakers == ["你", "小绘", "言言", "小未"]
    assert len(decisions) == 2
    assert "小绘" in decisions[1]


def test_assistant_settings_follow_friend_approval_flow(tmp_path):
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    assistant = client.get("/api/v1/agents/assistant").json()
    assert client.get("/api/v1/bootstrap").json()["assistant"]["id"] == "assistant"
    assert "delegate_task" in assistant["tools"]
    proposal = {"expected_version": assistant["version"], "model": "default_fast",
                "tools": [*assistant["tools"], "write"], "approval": True}
    pending = client.patch("/api/v1/agents/assistant", json=proposal).json()
    assert pending["status"] == "pending_approval"
    assert "write" not in client.get("/api/v1/agents/assistant").json()["tools"]
    assert client.post(f"/api/v1/approvals/{pending['approval_id']}/decision", json={"decision": "approve"}).status_code == 200
    updated = client.get("/api/v1/agents/assistant").json()
    assert "write" in updated["tools"] and updated["version"] == assistant["version"] + 1
    with (home / "agents" / "assistant.toml").open("rb") as source:
        assert tomllib.load(source)["version"] == updated["version"]
    assert "write" in TestClient(create_app(home)).get("/api/v1/agents/assistant").json()["tools"]
    revised = client.patch("/api/v1/agents/assistant", json={
        "expected_version": updated["version"], "model": updated["model"],
        "tools": [tool for tool in updated["tools"] if tool != "delegate_task"], "approval": True})
    assert revised.json()["status"] == "updated"
    assert "delegate_task" not in client.get("/api/v1/agents/assistant").json()["tools"]


def test_repeated_delegation_creates_one_task_and_finishes_with_report(tmp_path, monkeypatch):
    async def fake_generate(self, request):
        if "你的名字是小未" not in request.messages[0]["content"]:
            return ModelResult("接入文档已读，配置仍待完成。")
        if not request.tools:
            assert any("已向该接收方委派" in item["content"] for item in request.messages if item["role"] == "tool")
            return ModelResult("文档已读，接入尚未完成。")
        return ModelResult(tool_calls=[ToolCall(str(uuid4()), "delegate_task", {
            "request": "查看接入文档", "target_kind": "agent", "target_id": "agent_connector",
        })])

    monkeypatch.setattr(ModelGateway, "generate", fake_generate)
    app = create_app(sample_home(tmp_path / "home"))
    app.state.config["tool_runtime"]["initial_tool_calls"] = 1
    app.state.config["tool_runtime"]["additional_tool_calls"] = 1
    approvals = app.state.task_runtime.agent.approval_store
    asked = []

    async def decide(approval_id):
        with app.state.database.transaction() as connection:
            proposal = json.loads(connection.execute(
                "SELECT proposal FROM approvals WHERE id=?", (approval_id,)).fetchone()[0])
        asked.append(proposal["used"])
        app.state.task_runtime.agent.agent_service.decide_approval(
            approval_id, "approve" if len(asked) <= 2 else "reject")
        return len(asked) <= 2

    monkeypatch.setattr(approvals, "wait", decide)
    client = TestClient(app)
    response = send(client, "assistant", "接入外部 Agent")
    assert response.status_code == 202
    messages = app.state.database.messages("assistant", 20)
    assert sum("已将任务交给" in message["text"] for message in messages) == 1
    assert messages[-1]["text"] == "文档已读，接入尚未完成。"
    assert asked == [1, 2, 3]
    assert client.get(f"/api/v1/tasks/{response.json()['task_id']}").json()["status"] == "completed"


def test_delegated_registration_corrects_invalid_fields_before_one_review(tmp_path, monkeypatch):
    """Replay a failed HTTP registration with a simulated model and isolated approval."""
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    rounds = []
    reviewed = []
    endpoint = "http://127.0.0.1:8765/api/v1/futurework/agent"
    friend = {"id": "papers_studio", "name": "论文助手", "role": "讨论论文",
              "capabilities": {"paper.digest": 0.95, "paper.discussion": 0.95}}
    backend = {"id": "papers_studio_http", "kind": "http", "endpoint": endpoint,
               "timeout_seconds": 180, "health_timeout_seconds": 5}

    async def generate(self, request):
        last = request.messages[-1]
        if "你的名字是小未" in request.messages[0]["content"]:
            if last["role"] == "tool":
                return ModelResult("配置已写入，重启后验证。")
            return ModelResult(tool_calls=[ToolCall("assignment", "delegate_task", {
                "request": "注册 PapersStudio", "target_kind": "agent", "target_id": "agent_connector"})])
        rounds.append(last["content"])
        if len(rounds) == 2:
            return ModelResult("注册失败，请用户自行排查。")
        if len(rounds) >= 4:
            return ModelResult("注册完成。")
        params = {**backend, "method": "POST", "protocol": "futurework-agent-v1"} if len(rounds) == 1 else {
            **backend, "health_path": "/health"}
        return ModelResult(tool_calls=[ToolCall(str(uuid4()), "register_external_agent",
                                               {"friend": friend, "backend": params})])

    async def approve(approval_id):
        service = app.state.task_runtime.agent.agent_service
        reviewed.extend(service.pending_approvals())
        service.decide_approval(approval_id, "approve")
        return True

    monkeypatch.setattr(ModelGateway, "generate", generate)
    monkeypatch.setattr(app.state.task_runtime.agent.approval_store, "wait", approve)
    assert send(TestClient(app), "assistant", "重新注册 PapersStudio").status_code == 202
    assert "invalid_input" in rounds[1] and "method, protocol" in rounds[1]
    assert len(reviewed) == 1 and reviewed[0]["proposal"]["arguments"]["backend"] == {
        **backend, "health_path": "/health"}
    assert (home / "abilities/friends/papers_studio.toml").exists()
    with (home / "agent_backends.toml").open("rb") as source:
        profile = tomllib.load(source)["profiles"]["papers_studio_http"]
    assert profile["endpoint"] == endpoint and profile["health_path"] == "/health"


def test_live_activity_tracks_overlapping_turns_and_group_members(tmp_path, monkeypatch):
    """Concurrent, cancelled and group turns must leave an accurate runtime snapshot."""
    import httpx

    app = create_app(sample_home(tmp_path / "home"))
    runtime = app.state.task_runtime.agent
    entered = asyncio.Event()
    release = asyncio.Event()

    async def generate(self, request):
        entered.set()
        await release.wait()
        return ModelResult("收到")

    monkeypatch.setattr(ModelGateway, "generate", generate)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def snapshot():
                return (await client.get("/api/v1/activity")).json()

            async def post(target):
                return await client.post(f"/api/v1/conversations/{target}/messages",
                                         json={"client_message_id": str(uuid4()), "body": "hi"})

            assert await snapshot() == []
            with runtime.track_activity("code"):
                first = asyncio.create_task(post("code"))
                await asyncio.wait_for(entered.wait(), 3)
                assert await snapshot() == ["code"]
                first.cancel()
                await first
                assert await snapshot() == ["code"]
            assert await snapshot() == []
            entered.clear()
            group = next(g for g in app.state.database.groups() if g["mode"] == "swarm")
            task = asyncio.create_task(post(group["id"]))
            await asyncio.wait_for(entered.wait(), 3)
            active = await snapshot()
            assert group["id"] in active and set(group["members"]).intersection(active)
            release.set()
            assert (await task).status_code == 202
            assert await snapshot() == []

    asyncio.run(scenario())


def test_history_views_follow_compaction_sources_without_truncating_chat(tmp_path):
    """Display summaries at their actual source boundaries, never as stored chat messages."""
    app = create_app(sample_home(tmp_path / "home"))
    client = TestClient(app)
    app.state.config["server"]["message_history_limit"] = 2
    store = app.state.memory_store
    scope = ScopeKey("agent", "code")
    service = MessageService(app.state.database)
    with app.state.database.transaction() as connection:
        ids = [service.insert(connection, "code", "agent", "测试", str(i))["id"] for i in range(6)]
    path = "/api/v1/conversations/code/messages"
    assert len(client.get(path).json()) == 2
    assert [m["id"] for m in client.get(path + "?view=latest").json()] == ids
    for stage, refs in enumerate(([ids[0], ids[1]], ["s0", ids[2], ids[3], "tool-id"]), 1):
        store.record(scope, "compactions", {
            "type": "context_compaction", "summary_message_id": f"s{stage - 1}",
            "source_ids": refs, "source_start_message_id": ids[0], "source_end_message_id": refs[-1],
            "summary": f"摘要 {stage}", "source_messages": ["private trace"]})
    latest = client.get(path + "?view=latest").json()
    assert [m["id"] for m in latest] == ["s1", *ids[4:]]
    assert latest[0]["stage"] == 2 and latest[0]["text"] == "摘要 2"
    assert "source_messages" not in latest[0]
    assert [m["id"] for m in client.get(path + "?view=all").json()] == ids
    assert [m["id"] for m in client.get(path + "?view=stages").json()] == [
        *ids[:2], "s0", *ids[2:4], "s1", *ids[4:]]
    assert "摘要 2" not in client.get("/api/v1/conversations/assistant/messages?view=stages").text
    assert client.get(path + "?view=invalid").status_code == 422


@pytest.mark.parametrize("target", ["assistant", "code", "group"])
def test_manual_compaction_reuses_only_summary_and_new_turns(tmp_path, monkeypatch, target):
    """Manual compaction is scoped, incremental, and retained across a restart."""
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    client = TestClient(app)
    if target == "group":
        target = app.state.database.groups()[0]["id"]
    path = f"/api/v1/conversations/{target}"
    requests = []

    async def generate(self, request):
        requests.append(request)
        return ModelResult(text=f"阶段摘要{len(requests)}")

    monkeypatch.setattr(ModelGateway, "generate", generate)
    service = MessageService(app.state.database)

    def add(text):
        with app.state.database.transaction() as connection:
            return service.insert(connection, target, "user", "你", text)["id"]

    assert client.post(path + "/compact").json()["status"] == "unchanged"
    first = add("第一轮的独有内容")
    add("第二轮的独有内容")
    app.state.config["server"]["message_history_limit"] = 1
    assert client.post(path + "/compact").json()["count"] == 2
    assert "第一轮的独有内容" in requests[0].messages[-1]["content"]
    assert client.post(path + "/compact").json()["status"] == "unchanged"
    last = add("新增问题")
    assert client.post(path + "/compact").json()["count"] == 1
    source = requests[1].messages[-1]["content"]
    assert "阶段摘要1" in source and "新增问题" in source and "独有内容" not in source
    assert len(requests) == 2
    client = TestClient(create_app(home))
    latest = client.get(path + "/messages?view=latest").json()
    assert len(latest) == 1 and latest[0]["text"] == "阶段摘要2"
    assert latest[0]["source_start_message_id"] == first and latest[0]["source_end_message_id"] == last
    assert len(client.get(path + "/messages?view=all").json()) == 3
    assert len(client.get(path + "/messages?view=stages").json()) == 5
    if target in {"assistant", "code"}:
        assert send(client, target, "接着回答").status_code == 202
        context = str(requests[-1].messages)
        assert "阶段摘要2" in context and "接着回答" in context and "独有内容" not in context


def test_manual_compaction_failure_preserves_history(tmp_path, monkeypatch):
    app = create_app(sample_home(tmp_path / "home"))
    client = TestClient(app)
    path = "/api/v1/conversations/assistant"
    with app.state.database.transaction() as connection:
        MessageService(app.state.database).insert(connection, "assistant", "user", "你", "原始提问")
    with app.state.task_runtime.agent.track_activity("assistant"):
        assert client.post(path + "/compact").status_code == 409

    async def fail(self, request):
        raise RuntimeError("private error")

    monkeypatch.setattr(ModelGateway, "generate", fail)
    response = client.post(path + "/compact")
    assert response.status_code == 502 and "private error" not in response.text
    assert client.get(path + "/messages?view=latest").json()[0]["text"] == "原始提问"
    assert client.get("/api/v1/activity").json() == []


def test_controlled_group_can_answer_without_delegation(tmp_path, monkeypatch):
    prompts = []

    async def fake_respond(self, agent, history, scope=None):
        assert agent["id"] == "assistant"
        prompts.append(history[-1]["text"])
        return '{"action":"finish"}' if len(prompts) == 1 else "小绘负责设计，言言负责写作。"

    monkeypatch.setattr("futurework.model.AgentRuntime.respond", fake_respond)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    group = client.post("/api/v1/groups", json={
        "name": "中控讨论", "member_ids": ["design", "write"], "mode": "controlled"}).json()
    group_id = group["id"]
    assert send(client, group_id, "这个团队能干嘛").status_code == 202
    messages = client.get(f"/api/v1/conversations/{group_id}/messages").json()
    assert [m["speaker"] for m in messages] == ["你", "小未"]
    assert messages[-1]["text"] == "小绘负责设计，言言负责写作。"
    assert len(prompts) == 2
    assert all(word in prompts[-1] for word in ("小绘", "言言", "这个团队能干嘛"))


def test_team_reuses_private_agents_and_keeps_messages_in_workspace(tmp_path, monkeypatch):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    client = TestClient(app)
    profiles = {}

    async def respond(self, agent, history, scope):
        if scope.kind != "group":
            profiles[agent["id"]] = agent
            return AgentResponse("个人回复")
        assert scope.id == "launch"
        assert agent == {k: v for k, v in profiles[agent["id"]].items() if k != "kind"}
        assert all("个人回复" not in item["text"] for item in history)
        if agent["id"] == "design":
            return AgentResponse("群内设计稿")
        if "汇报本轮" in history[-1]["text"]:
            return AgentResponse("群内汇总")
        if any(item["text"] == "群内设计稿" for item in history):
            return AgentResponse('{"action":"finish"}')
        return AgentResponse('{"action":"delegate","agent_id":"design"}')

    monkeypatch.setattr("futurework.model.AgentRuntime.respond_with_result", respond)
    for target in ("assistant", "design", "launch"):
        assert send(client, target, "开始处理").status_code == 202
    assert "delegate_task" in profiles["assistant"]["tools"]
    service = app.state.task_runtime.agent.delegation_service
    result = asyncio.run(service.execute("单独委派设计", "agent", "design"))
    assert json.loads(result)["status"] == "completed"

    def log(directory):
        return (home / "memory" / directory / "messages.jsonl").read_text(encoding="utf-8")

    team = log("teams/launch")
    friend = log("agents/design")
    assert "群内设计稿" in team and "群内汇总" not in team
    assert "个人回复" not in team and "单独委派设计" not in team
    assert "单独委派设计" in friend and friend.count("个人回复") == 2
    assert "群内" not in friend and "群内" not in log("assistant")


def test_controlled_group_can_request_summary_on_finish(tmp_path, monkeypatch):
    async def respond(self, agent, history, scope=None):
        if agent["id"] == "design":
            return "设计稿已经完成，正在等确认。"
        if "汇报本轮" in history[-1]["text"]:
            return "待确认设计稿。"
        if history[-2]["text"].startswith("设计稿"):
            return '{"action":"finish","needs_summary":true}'
        return '{"action":"delegate","agent_id":"design"}'

    monkeypatch.setattr("futurework.model.AgentRuntime.respond", respond)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    assert send(client, "launch", "请小绘更新进度，小未总结待办").status_code == 202
    messages = client.get("/api/v1/conversations/launch/messages").json()
    assert [item["speaker"] for item in messages] == ["你", "小绘", "小未"]
    assert messages[-1]["text"] == "待确认设计稿。"


def test_controlled_group_maps_history_from_each_speakers_perspective(tmp_path, monkeypatch):
    requests = []

    async def generate(self, request):
        messages = request.messages[1:]
        requests.append(messages)
        last = messages[-1]["content"]
        if "只返回 JSON" in last:
            if messages[-2]["content"] == "小绘：设计答复":
                return ModelResult('{"action":"finish"}')
            return ModelResult('{"action":"delegate","agent_id":"design"}')
        if "汇报本轮" in last:
            return ModelResult("小未总结")
        return ModelResult("设计答复")

    monkeypatch.setattr(ModelGateway, "generate", generate)
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    for query in ("介绍能力", "可以提取视频文字吗"):
        assert send(client, "launch", query).status_code == 202
    assert len(requests) == 6
    member = requests[4]
    assert member[-1]["content"].endswith("可以提取视频文字吗")
    assert member[-1]["role"] == "user"
    assert [m["content"] for m in member if m["role"] == "assistant"] == ["小绘：设计答复"]
    controller = requests[5]
    assert controller[-2]["content"] == "小绘：设计答复"
    assert controller[-2]["role"] == "user"
    assert controller[-3]["role"] == "user"


def test_edit_group_settings_preserves_conversation(tmp_path):
    app = create_app(sample_home(tmp_path / "home"))
    client = TestClient(app)
    group = client.post("/api/v1/groups", json={"name": "媒体群", "member_ids": ["write", "design"]}).json()
    group_id = group["id"]
    with app.state.database.transaction() as connection:
        app.state.task_runtime.team.message_service.insert(connection, group_id, "agent", "小未", "原有消息")
    path = f"/api/v1/groups/{group_id}"
    settings = {"name": "设计群", "member_ids": ["design"], "mode": "swarm"}
    assert client.put(path, json=settings).status_code == 200
    updated = next(g for g in client.get("/api/v1/bootstrap").json()["groups"] if g["id"] == group_id)
    assert (updated["name"], updated["members"], updated["mode"]) == ("设计群", ["design"], "swarm")
    assert app.state.database.messages(group_id, 10)[0]["text"] == "原有消息"
    assert client.put(path, json={**settings, "member_ids": []}).status_code == 422
    assert client.put(path, json={**settings, "mode": "invalid"}).status_code == 422
    assert app.state.database.group(group_id)["mode"] == "swarm"
