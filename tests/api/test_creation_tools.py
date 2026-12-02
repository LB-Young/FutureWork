"""Verify local model aliases and explicit friend/Team creation tools."""

import asyncio
import json
import tomllib

import httpx
from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.config_store.writer import ConfigStore
from futurework.contexts.types import ScopeKey
from futurework.home import ensure_home
from futurework.integrations.model_gateway.gateway import ModelGateway
from futurework.integrations.model_gateway.types import ModelRequest
from futurework.integrations.model_gateway.adapters import openai_chat
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.services.agent_service import AgentService
from futurework.services.group_service import GroupService
from futurework.services.message_service import MessageService


def test_friends_can_use_distinct_local_model_servers(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    with (home / "models.toml").open("a", encoding="utf-8") as output:
        output.write('''
[providers.ollama_second]
adapter = "openai_chat"
base_url = "http://127.0.0.1:11435/v1"
allow_no_key = true

[providers.vllm_second]
adapter = "openai_chat"
base_url = "http://127.0.0.1:8011/v1"
allow_no_key = true

[models.ollama_second]
context_window = 4096
provider = "ollama_second"
remote_id = "qwen3:8b"
supports_tools = true

[models.vllm_second]
context_window = 8192
provider = "vllm_second"
remote_id = "local-code"
supports_tools = true
''')
    app = create_app(home)
    client = TestClient(app)
    friend_a = client.post("/api/v1/agents", json={
        "name": "本地甲", "role": "总结", "model": "ollama_second",
        "tools": ["read_file"], "skills": ["skill-creator"],
        "capabilities": {"writing.summary": 0.9}})
    friend_b = client.post("/api/v1/agents", json={
        "name": "本地乙", "role": "编码", "model": "vllm_second",
        "tools": [], "skills": [], "capabilities": {"engineering.code": 0.95}})
    assert friend_a.status_code == friend_b.status_code == 201
    assert friend_a.json()["model"] == "ollama_second"
    assert friend_b.json()["model"] == "vllm_second"
    with (home / "abilities" / "friends" / f"{friend_a.json()['id']}.toml").open("rb") as source:
        assert tomllib.load(source)["extensions"]["skills"] == ["skill-creator"]
    gateway = ModelGateway(app.state.config)
    assert gateway.client_for("ollama_second").provider["base_url"].endswith(":11435/v1")
    assert gateway.client_for("vllm_second").provider["base_url"].endswith(":8011/v1")
    calls = []

    def respond(request):
        calls.append((str(request.url), json.loads(request.content)["model"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": "收到"}}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(openai_chat.httpx, "AsyncClient",
                        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    for alias in (friend_a.json()["model"], friend_b.json()["model"]):
        assert asyncio.run(gateway.generate(ModelRequest(alias, [{"role": "user", "content": "你好"}], []))).text == "收到"
    assert calls == [("http://127.0.0.1:11435/v1/chat/completions", "qwen3:8b"),
                     ("http://127.0.0.1:8011/v1/chat/completions", "local-code")]
    assert {friend_a.json()["id"], friend_b.json()["id"]}.issubset({
        item["id"] for item in TestClient(create_app(home)).get("/api/v1/agents").json()})


def test_creation_tools_are_separate_from_delegation(tmp_path):
    home = ensure_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    database = app.state.database
    messages = MessageService(database)
    writer = ConfigStore(home)
    agent_service = AgentService(database, config, writer, messages, app.state.memory_store)
    group_service = GroupService(database, config, writer, app.state.memory_store)
    registry = ToolRegistry("assistant", ["manage_friend", "manage_team"], config,
                            scope=ScopeKey("assistant", "assistant"),
                            agent_service=agent_service, group_service=group_service)
    created = asyncio.run(registry.execute("manage_friend", {
        "name": "新研究员", "role": "竞品分析", "model": "default_fast", "tools": ["read_file"],
        "skills": [], "capabilities": {"analysis.competitor": 0.95}}))
    assert created.success
    friend_id = json.loads(created.content)["id"]
    team = asyncio.run(registry.execute("manage_team", {
        "name": "研究群", "member_ids": [friend_id], "mode": "swarm"}))
    assert team.success
    team_id = json.loads(team.content)["id"]
    assert database.group(team_id)["members"] == [friend_id]
    with (home / "abilities" / "teams" / f"{team_id}.toml").open("rb") as source:
        assert tomllib.load(source)["mode"] == "swarm"
    other = ToolRegistry("image", ["manage_friend"], config,
                         scope=ScopeKey("agent", "image"), agent_service=agent_service)
    assert not asyncio.run(other.execute("manage_friend", {
        "name": "禁止", "role": "禁止", "model": "default_fast", "tools": [], "skills": []})).success


def test_manage_friend_updates_only_existing_friend_identity_for_assistant(tmp_path):
    home = ensure_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    service = AgentService(app.state.database, config, ConfigStore(home),
                           MessageService(app.state.database), app.state.memory_store)
    assistant = ToolRegistry("assistant", ["manage_friend"], config,
                             scope=ScopeKey("assistant", "assistant"), agent_service=service)
    profile = home / "memory" / "agents" / "openclaw" / "profile.md"
    original = profile.read_text(encoding="utf-8")
    updated = asyncio.run(assistant.execute("manage_friend", {
        "operation": "update", "friend_id": "openclaw",
        "identity": {"responsibilities": "负责 xxx 项目的开发"}}))
    assert updated.success
    assert "- 主要职责：负责 xxx 项目的开发" in profile.read_text(encoding="utf-8")
    assert "- 角色：" in profile.read_text(encoding="utf-8")
    assert original != profile.read_text(encoding="utf-8")
    assert "负责 xxx 项目的开发" in app.state.memory_store.prompt_context(
        ScopeKey("assistant", "assistant"), "assistant")
    assert "负责 xxx 项目的开发" in app.state.memory_store.prompt_context(
        ScopeKey("agent", "openclaw"), "openclaw")
    stranger = ToolRegistry("openclaw", ["manage_friend"], config,
                            scope=ScopeKey("agent", "openclaw"), agent_service=service)
    assert not asyncio.run(stranger.execute("manage_friend", {
        "operation": "update", "friend_id": "openclaw",
        "identity": {"responsibilities": "越权"}})).success
    assert not asyncio.run(assistant.execute("manage_friend", {
        "operation": "update", "friend_id": "missing",
        "identity": {"responsibilities": "不存在"}})).success
    assert "越权" not in profile.read_text(encoding="utf-8")


def test_manage_team_updates_members_mode_and_identity_only_for_assistant(tmp_path):
    home = ensure_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    service = GroupService(app.state.database, config, ConfigStore(home), app.state.memory_store)
    assistant = ToolRegistry("assistant", ["manage_team"], config,
                             scope=ScopeKey("assistant", "assistant"), group_service=service)
    group_id = "multimedia"
    path = home / "memory" / "teams" / group_id / "profile.md"
    original = path.read_text(encoding="utf-8")
    result = asyncio.run(assistant.execute("manage_team", {
        "operation": "update", "team_id": group_id,
        "changes": {"name": "内容制作群", "member_ids": ["image", "video"],
                    "mode": "swarm", "purpose": "负责图片与视频内容制作",
                    "collaboration_rules": "先明确素材和验收标准。"}}))
    assert result.success
    assert app.state.database.group(group_id)["members"] == ["image", "video"]
    assert app.state.database.group(group_id)["mode"] == "swarm"
    with (home / "abilities" / "teams" / f"{group_id}.toml").open("rb") as source:
        definition = tomllib.load(source)
    assert definition["name"] == "内容制作群" and definition["members"] == ["image", "video"]
    assert definition["purpose"] == "负责图片与视频内容制作"
    assert "- 主要职责：负责图片与视频内容制作" in path.read_text(encoding="utf-8")
    assert "先明确素材和验收标准" in path.read_text(encoding="utf-8")
    assert "负责图片与视频内容制作" in app.state.memory_store.prompt_context(
        ScopeKey("assistant", "assistant"), "assistant")
    assert original != path.read_text(encoding="utf-8")
    stranger = ToolRegistry("image", ["manage_team"], config,
                            scope=ScopeKey("agent", "image"), group_service=service)
    assert not asyncio.run(stranger.execute("manage_team", {
        "operation": "update", "team_id": group_id, "changes": {"purpose": "越权"}})).success
    assert not asyncio.run(assistant.execute("manage_team", {
        "operation": "update", "team_id": group_id, "changes": {"member_ids": ["missing"]}})).success
    assert "越权" not in path.read_text(encoding="utf-8")
    restarted = create_app(home)
    assert restarted.state.database.group(group_id)["members"] == ["image", "video"]
    assert restarted.state.database.group(group_id)["mode"] == "swarm"
    assert "负责图片与视频内容制作" in restarted.state.memory_store.prompt_context(
        ScopeKey("group", group_id), "assistant")
