"""Verify the dedicated external Agent friend discovers profiles and registers safely."""

import asyncio
import json

from futurework.config import load_config
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.extension_system.skill_tools import SKILL_TOOLS, invoke_skill_tool
from futurework.home import ensure_home
from futurework.runtime.run_spec import AgentRun
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.runtime.tool_execution import ToolCall, ToolExecutionLayer


def _candidate():
    return {"friend": {"id": "sample_external", "name": "示例助手", "role": "解释示例任务",
                       "capabilities": {"domain.example": 0.9}},
            "backend": {"id": "sample_external_local", "kind": "cli", "executable": "/bin/echo",
                        "arguments": ["{prompt}"], "response_format": "text",
                        "environment": ["PATH", "HOME"]}}


def test_connector_skills_are_scoped_and_reference_existing_profiles(tmp_path):
    config = load_config(ensure_home(tmp_path / "home"))
    connector = next(item for item in config["agents"]["seed"] if item["id"] == "agent_connector")
    assert set(connector["tools"]) == {"load_skill", "read_file", "find_files", "search_file_contents"}
    assert connector["name"] == "Agent 集成工程师"
    assert {"inspect_agent_connection", "check_agent_connection", "register_external_agent"}.issubset(
        AgentRun.from_records(connector, [], config).tools)
    assert "register_external_agent" not in config["assistant"]["tools"]
    assert SKILL_TOOLS["register_external_agent"]["approval_required"] is True
    output = json.loads(asyncio.run(invoke_skill_tool("inspect_agent_connection", {"topic": "openclaw"}, config)))
    assert output["profiles"]["openclaw_local"]["executable"] == "openclaw"
    assert "exclusive offline state ownership" in output["reference"]
    assert any(item["id"] == "codex" for item in output["friends"])


def test_connector_registration_validates_and_rolls_back(tmp_path):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    backend_file = home / "agent_backends.toml"
    original = backend_file.read_text(encoding="utf-8")
    candidate = _candidate()
    broken = _candidate()
    broken["backend"]["arguments"] = ["{unsupported}", "{prompt}"]
    try:
        asyncio.run(invoke_skill_tool("register_external_agent", broken, config))
    except ValueError:
        pass
    else:
        raise AssertionError("unsupported template argument was accepted")
    assert backend_file.read_text(encoding="utf-8") == original
    assert not (home / "abilities/friends/sample_external.toml").exists()
    result = json.loads(asyncio.run(invoke_skill_tool("register_external_agent", candidate, config)))
    assert result["restart_required"] is True and result["turn_verified"] is False
    assert result["resolved_executable"] == "/bin/echo"
    updated = load_config(home)
    assert updated["agent_execution"]["sample_external"] == {"kind": "cli", "profile": "sample_external_local"}
    assert "sample_external_local" in updated["agent_backends"]["profiles"]
    health = json.loads(asyncio.run(invoke_skill_tool("check_agent_connection",
                                                      {"agent_id": "sample_external"}, updated)))
    assert health["ok"] is True and health["turn_probed"] is False
    try:
        asyncio.run(invoke_skill_tool("register_external_agent", candidate, updated))
    except FileExistsError:
        pass
    else:
        raise AssertionError("existing external Agent was overwritten")


def test_connector_registration_requires_review_even_if_friend_disables_optional_approval(tmp_path):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    scope = ScopeKey("agent", "agent_connector")
    registry = ToolRegistry("agent_connector", ["register_external_agent"], config, scope=scope)
    layer = ToolExecutionLayer(registry, config, MemoryStore(home), require_approval=False)
    result = asyncio.run(layer.execute(ToolCall("call-1", "agent_connector", scope,
                                                "register_external_agent", _candidate())))
    assert result.error_code == "approval_unavailable"
    assert not (home / "abilities/friends/sample_external.toml").exists()


def test_invalid_registration_cannot_repeat_or_leak_secret(tmp_path):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    scope = ScopeKey("agent", "agent_connector")
    name = "register_external_agent"
    registry = ToolRegistry(scope.id, [name], config, scope=scope)
    layer = ToolExecutionLayer(registry, config, MemoryStore(home))
    args = _candidate()
    args["backend"].update(method="POST", token="credential-value")
    first = asyncio.run(layer.execute(ToolCall("one", scope.id, scope, name, args)))
    repeated = asyncio.run(layer.execute(ToolCall("two", scope.id, scope, name, dict(reversed(args.items())))))
    assert first.error_code == "invalid_input" and "method" in first.content
    assert repeated.error_code == "duplicate_failure"
    assert "credential-value" not in first.content + repeated.content
    args["backend"] = {"id": "example", "kind": "http", "endpoint": "POST http://localhost:8765/agent"}
    assert asyncio.run(layer.execute(ToolCall("three", scope.id, scope, name, args))).error_code == "invalid_input"
    args["backend"].update(endpoint="http://localhost:8765/agent", health_path="//remote.example/health")
    assert asyncio.run(layer.execute(ToolCall("four", scope.id, scope, name, args))).error_code == "invalid_input"


def test_http_health_path_does_not_change_operation_endpoint(monkeypatch):
    import httpx
    from futurework.integrations.agent_backends.http_backend import HttpBackend

    urls = []

    async def get(self, url, **kwargs):
        urls.append(str(url))
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    endpoint = "http://127.0.0.1:8765/api/v1/futurework/agent"
    for overrides in ({}, {"health_path": "/health"}):
        backend = HttpBackend({"endpoint": endpoint, **overrides})
        assert asyncio.run(backend.health())["ok"]
        assert backend.endpoint == endpoint
    assert urls == [endpoint + "/health", "http://127.0.0.1:8765/health"]
