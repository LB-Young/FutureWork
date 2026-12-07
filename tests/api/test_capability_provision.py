"""Check approved capability creation, execution and friend configuration."""

import asyncio
import json
import sys

from futurework.api.app import create_app
from futurework.config import load_config
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.runtime.tool_execution import ToolCall, ToolExecutionLayer
from tests.support import sample_home


def test_provisioned_tool_runs_for_new_friend_after_reload(tmp_path):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    service = app.state.task_runtime.agent.agent_service
    registry = ToolRegistry("assistant", ["provision_ability"], config,
                            scope=ScopeKey("assistant", "assistant"), agent_service=service)
    script = '"""Return an analyzed value."""\n\ndef run(args, config):\n    return "结果：" + args["topic"]\n'
    args = {"operation": "create", "kind": "tool", "id": "paper_digest",
            "spec": {"description": "分析论文主题", "script": script,
                     "properties": {"topic": {"type": "string"}}, "required": ["topic"]}}
    created = asyncio.run(registry.execute("provision_ability", args))
    assert created.success and json.loads(created.content)["enabled_for_agents"] is False
    assert "paper_digest" in config["permissions"]["available_tools"]
    friend = service.create_agent("论文助手", "整理论文", tools=["paper_digest"], skills=[])
    own = ToolRegistry(friend["id"], ["paper_digest"], config, scope=ScopeKey("agent", friend["id"]))
    assert own.schemas()[0]["function"]["name"] == "paper_digest"
    result = asyncio.run(own.execute("paper_digest", {"topic": "世界模型"}))
    assert result.success and result.content == "结果：世界模型"
    layer = ToolExecutionLayer(own, config, MemoryStore(home, config["memory"]), require_approval=False)
    bad_input = asyncio.run(layer.execute(ToolCall("bad", friend["id"], ScopeKey("agent", friend["id"]),
                                                   "paper_digest", {"topic": 42})))
    assert bad_input.error_code == "invalid_input"
    reloaded = load_config(home)
    assert "paper_digest" in reloaded["permissions"]["available_tools"]
    assert "paper_digest" in reloaded["tool_execution"]["require_approval_for"]
    assert "paper_digest" in ToolRegistry(friend["id"], ["paper_digest"], reloaded).schemas_map


def test_provision_requires_per_item_approval_and_inspect_is_read_only(tmp_path):
    home = sample_home(tmp_path / "home")
    config = load_config(home)
    scope = ScopeKey("assistant", "assistant")
    registry = ToolRegistry("assistant", ["provision_ability"], config, scope=scope)
    store = MemoryStore(home, config["memory"])
    layer = ToolExecutionLayer(registry, config, store, require_approval=False)
    inspected = asyncio.run(layer.execute(ToolCall("inspect", "assistant", scope,
                                                   "provision_ability", {"operation": "inspect"})))
    assert inspected.success and "tools" in json.loads(inspected.content)
    creation = asyncio.run(layer.execute(ToolCall("create", "assistant", scope, "provision_ability", {
        "operation": "create", "kind": "tool", "id": "new_tool",
        "spec": {"description": "Test", "script": "def run(args, config): return 'ok'"}})))
    assert creation.error_code == "approval_unavailable"
    assert not (home / "abilities" / "tools" / "new_tool").exists()

    class Approve:
        def request(self, *args):
            return "approved-call"

        async def wait(self, approval_id):
            return True

        def still_granted(self, agent_id, tool_name):
            return True

    layer.approval_store = Approve()
    approved = asyncio.run(layer.execute(ToolCall("create-approved", "assistant", scope, "provision_ability", {
        "operation": "create", "kind": "tool", "id": "new_tool",
        "spec": {"description": "Test", "script": '"""Example Tool."""\ndef run(args, config): return "ok"'}})))
    assert approved.success and (home / "abilities" / "tools" / "new_tool" / "handler.py").is_file()


def test_provision_mcp_and_workflow_validate_before_exposure(tmp_path):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    config = app.state.config
    service = app.state.task_runtime.agent.agent_service
    server = home / "workspace" / "test_mcp.py"
    server.write_text('''"""Reply to MCP discovery."""
import json
import sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "test", "version": "1"}} if request["method"] == "initialize" else {"tools": []}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
''')
    registry = ToolRegistry("assistant", ["provision_ability"], config,
                            scope=ScopeKey("assistant", "assistant"), agent_service=service)
    mcp = asyncio.run(registry.execute("provision_ability", {
        "operation": "create", "kind": "mcp", "id": "paper_service",
        "spec": {"command": sys.executable, "args": [str(server)], "env": []}}))
    assert mcp.success
    failed_mcp = asyncio.run(registry.execute("provision_ability", {
        "operation": "create", "kind": "mcp", "id": "missing_service",
        "spec": {"command": "/nonexistent/futurework-mcp", "args": [], "env": []}}))
    assert not failed_mcp.success
    assert not (home / "abilities" / "mcp" / "missing_service").exists()
    workflow = asyncio.run(registry.execute("provision_ability", {
        "operation": "create", "kind": "workflow", "id": "paper_review",
        "spec": {"steps": [{"id": "analyze", "kind": "agent_task", "agent_id": "image",
                            "prompt": "分析：{{input}}", "depends_on": []}]}}))
    assert workflow.success
    duplicate = asyncio.run(registry.execute("provision_ability", {
        "operation": "create", "kind": "workflow", "id": "product_launch",
        "spec": {"steps": [{"id": "analyze", "kind": "agent_task", "agent_id": "image",
                            "prompt": "分析", "depends_on": []}]}}))
    assert not duplicate.success
    assert service.create_agent("研究员", "论文研究", tools=["mcp_list", "mcp_call"],
                                skills=[], mcp=["paper_service"], workflows=["paper_review"])
    assert not asyncio.run(registry.execute("provision_ability", {
        "operation": "create", "kind": "workflow", "id": "broken_review",
        "spec": {"steps": [{"id": "analyze", "kind": "agent_task", "agent_id": "missing",
                            "prompt": "分析", "depends_on": []}]}})).success
    assert not (home / "abilities" / "workflows" / "broken_review").exists()
