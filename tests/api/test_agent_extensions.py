"""Verify per-Agent Skill, Workflow and MCP grants survive approval and restart."""

import asyncio
import tomllib
from importlib.resources import files
from shutil import copy2

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.contexts.types import ScopeKey
from futurework.config_store.loader import load_user_config
from futurework.extension_system.mcp_client import MCPClient
from futurework.extension_system.skill_loader import load_skills
from futurework.runtime.tool_dispatch import ToolRegistry
from tests.support import sample_home


def test_friend_extensions_are_approved_persisted_and_scoped(tmp_path):
    home = sample_home(tmp_path / "home")
    skill = home / "abilities" / "skills" / "custom_skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# 自定义技能\n遵守用户要求。", encoding="utf-8")
    mcp = home / "abilities" / "mcp" / "local_tools"
    mcp.mkdir()
    (mcp / "manifest.toml").write_text('id = "local_tools"\nenabled = true\ncommand = "/bin/echo"\n', encoding="utf-8")
    app = create_app(home)
    client = TestClient(app)
    agent = client.get("/api/v1/agents/code").json()
    catalog = client.get("/api/v1/bootstrap").json()["extensions"]
    assert any("custom_skill" in path for path in catalog["skills"])
    assert any("dynamic_plan" in path for path in catalog["skills"])
    assert any("skill-creator" in path for path in catalog["skills"])
    assert any("product_launch" in path for path in catalog["workflows"])
    assert any("local_tools" in path for path in catalog["mcp"])
    assert not any("example_server" in path for path in catalog["mcp"])
    assert "逐步验收" in load_skills(home, ["dynamic_plan"], 12000)
    created = client.post("/api/v1/agents", json={"name": "扩展好友", "role": "处理工作流", "model": "default_fast",
                                                   "tools": ["mcp_list", "mcp_call"], "skills": ["custom_skill"],
                                                   "workflows": ["product_launch"], "mcp": ["local_tools"]})
    assert created.status_code == 201
    assert client.get(f"/api/v1/agents/{created.json()['id']}").json()["extensions"]["workflows"] == ["product_launch"]
    proposal = {"expected_version": agent["version"], "model": agent["model"],
                "tools": [*agent["tools"], "mcp_list", "mcp_call"], "approval": True,
                "skills": ["custom_skill"], "workflows": ["product_launch"], "mcp": ["local_tools"]}
    pending = client.patch("/api/v1/agents/code", json=proposal).json()
    assert pending["status"] == "pending_approval"
    assert not client.get("/api/v1/agents/code").json()["extensions"].get("mcp")
    assert client.post(f"/api/v1/approvals/{pending['approval_id']}/decision", json={"decision": "approve"}).status_code == 200
    with (home / "abilities" / "friends" / "code.toml").open("rb") as source:
        assert tomllib.load(source)["extensions"] == {"skills": ["custom_skill"],
                                                       "workflows": ["product_launch"], "mcp": ["local_tools"]}
    assert TestClient(create_app(home)).get("/api/v1/agents/code").json()["extensions"]["mcp"] == ["local_tools"]

    assistant = client.get("/api/v1/agents/assistant").json()
    assistant_update = client.patch("/api/v1/agents/assistant", json={
        "expected_version": assistant["version"], "model": assistant["model"],
        "tools": assistant["tools"], "approval": True,
        "skills": ["custom_skill"], "workflows": ["product_launch"], "mcp": []}).json()
    assert assistant_update["status"] == "pending_approval"
    assert client.post(f"/api/v1/approvals/{assistant_update['approval_id']}/decision", json={"decision": "approve"}).status_code == 200
    assert TestClient(create_app(home)).get("/api/v1/agents/assistant").json()["extensions"]["workflows"] == ["product_launch"]

    async def run():
        async def workflow(workflow_id, user_input):
            return {"workflow_id": workflow_id, "input": user_input}
        registry = ToolRegistry("code", agent["tools"], app.state.config, ScopeKey("agent", "code"),
                                workflow_executor=workflow)
        assert "workflow_run" in [item["function"]["name"] for item in registry.schemas()]
        good = await registry.execute("workflow_run", {"workflow_id": "product_launch", "input": "需求"})
        assert good.success and "product_launch" in good.content
        denied = await registry.execute("workflow_run", {"workflow_id": "other", "input": "需求"})
        assert not denied.success
    asyncio.run(run())


def test_extension_validation_rejects_unknown_or_missing_mcp_tools(tmp_path):
    client = TestClient(create_app(sample_home(tmp_path / "home")))
    agent = client.get("/api/v1/agents/code").json()
    base = {"expected_version": agent["version"], "model": agent["model"],
            "tools": agent["tools"], "approval": True}
    assert client.patch("/api/v1/agents/code", json={**base, "skills": ["missing"]}).status_code == 422
    assert client.patch("/api/v1/agents/code", json={**base, "workflows": ["missing"]}).status_code == 422
    assert client.patch("/api/v1/agents/code", json={**base, "mcp": ["missing"]}).status_code == 422


def test_granted_workflow_executes_real_steps_and_records_outputs(tmp_path):
    app = create_app(sample_home(tmp_path / "home"))

    async def answer(agent, history, scope):
        return f"{agent['id']} 完成了 {history[-1]['text']}"

    app.state.task_runtime.agent.respond = answer
    result = asyncio.run(app.state.task_runtime.run_workflow("product_launch", "发布会"))
    assert result["status"] == "completed"
    assert set(result["steps"]) == {"image", "video"}
    assert "发布会" in result["steps"]["image"]["output"]
    assert app.state.database.messages("image", 10)[-1]["text"] == result["steps"]["image"]["output"]


def test_future_bundled_mcp_can_be_loaded_without_user_copy(tmp_path, monkeypatch):
    home = sample_home(tmp_path / "home")
    package = tmp_path / "package"
    defaults = package / "defaults"
    defaults.mkdir(parents=True)
    for filename in ("agent_backends.toml", "extensions.toml"):
        copy2(files("futurework").joinpath("defaults", filename), defaults / filename)
    for kind in ("skills", "workflows"):
        (package / "abilities" / kind).mkdir(parents=True)
    manifest = package / "abilities" / "mcp" / "bundled_tools" / "manifest.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('id = "bundled_tools"\nenabled = true\ncommand = "/bin/echo"\n', encoding="utf-8")
    monkeypatch.setattr("futurework.extension_system.mcp_client.files", lambda _: package)
    monkeypatch.setattr("futurework.config_store.loader.files", lambda _: package)
    client = MCPClient(home, {"timeout_seconds": 1})
    assert client._manifest("bundled_tools")["command"] == "/bin/echo"
    assert "abilities/mcp/bundled_tools/manifest.toml" in load_user_config(home)["installed_extensions"]["mcp"]
