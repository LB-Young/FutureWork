"""Verify entry adapters and a configured process friend run through real tasks."""

import sys
import asyncio
import json
import tomllib
from importlib.resources import files
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from futurework.adapters.api.app import create_app as create_api_app
from futurework.adapters.cli.chat import run as cli_chat
from futurework.adapters.web.app import create_app as create_web_app
from futurework.home import ensure_home
from futurework.integrations.agent_backends.base import AgentBackendError, AgentRequest
from futurework.integrations.agent_backends.subprocess_backend import SubprocessBackend
from futurework.runtime.agent_executor import AgentRuntime
from futurework.runtime.tool_approvals import ToolApprovalStore
from futurework.runtime.errors import UncertainOutcomeError, explain_external_failure
from futurework.contexts.types import ScopeKey
from futurework.services.delegation_service import DelegationService
from futurework.services.message_service import MessageService


def configured_home(tmp_path):
    """Create one executable protocol-v1 Agent and its user-owned profile."""
    home = ensure_home(tmp_path / "home")
    script = home / "workspace" / "agent.py"
    script.write_text(
        '"""Return a scoped reply to a FutureWork process request."""\n'
        'import json, sys\n'
        'request = json.loads(sys.stdin.readline())\n'
        'print(json.dumps({"text": request["scope"]["type"] + ":" + request["message"]}))\n',
        encoding="utf-8",
    )
    (home / "agent_backends.toml").write_text(
        '[profiles.local]\nexecutable = "' + sys.executable + '"\n'
        'arguments = ["' + str(script) + '"]\n'
        'timeout_seconds = 10\n',
        encoding="utf-8",
    )
    (home / "abilities" / "friends" / "external.toml").write_text(
        'schema_version = 1\nid = "external"\nname = "外部伙伴"\n'
        'role = "完成指定请求"\nkind = "friend"\nstatus = "active"\n'
        '[capabilities]\n"coding.review" = 0.9\n'
        '[execution]\nkind = "process"\nprofile = "local"\n',
        encoding="utf-8",
    )
    return home


def test_legacy_bundled_external_profiles_migrate_to_cli_toml(tmp_path):
    home = ensure_home(tmp_path / "home")
    backends_file = home / "agent_backends.toml"
    backends_file.write_text(
        '[profiles.codex_local]\nexecutable = "codex"\nsandbox = "workspace-write"\n'
        '[profiles.openclaw_local]\nexecutable = "openclaw"\n'
        '[profiles.claude_code_local]\nexecutable = "claude"\npermission_mode = "acceptEdits"\n',
        encoding="utf-8")
    friend = home / "abilities" / "friends" / "codex.toml"
    friend.write_text(friend.read_text(encoding="utf-8").replace('kind = "cli"', 'kind = "codex_cli"'),
                      encoding="utf-8")
    ensure_home(home)
    profiles = tomllib.loads(backends_file.read_text(encoding="utf-8"))["profiles"]
    assert profiles["codex_local"]["arguments"][4] == "-C"
    assert "workspace-write" in profiles["codex_local"]["arguments"]
    assert "acceptEdits" in profiles["claude_code_local"]["arguments"]
    assert tomllib.loads(friend.read_text(encoding="utf-8"))["execution"]["kind"] == "cli"
    ensure_home(home)
    assert tomllib.loads(backends_file.read_text(encoding="utf-8"))["profiles"] == profiles


def test_unmodified_legacy_profiles_receive_declarative_defaults(tmp_path):
    home = ensure_home(tmp_path / "home")
    legacy = files("futurework").joinpath("defaults", "legacy_agent_profiles.toml").read_text()
    backends_file = home / "agent_backends.toml"
    backends_file.write_text(legacy, encoding="utf-8")
    ensure_home(home)
    profiles = tomllib.loads(backends_file.read_text(encoding="utf-8"))["profiles"]
    assert "danger-full-access" in profiles["codex_local"]["arguments"]
    assert "-m" not in profiles["codex_local"]["arguments"]
    assert "bypassPermissions" in profiles["claude_code_local"]["arguments"]


def test_external_friend_in_web_and_cli(tmp_path):
    home = configured_home(tmp_path)
    client = TestClient(create_web_app(home))
    assert client.get("/api/v1/agents/external/health").json()["ok"]
    response = client.post("/api/v1/conversations/external/messages",
                           json={"client_message_id": str(uuid4()), "body": "你好"})
    assert response.status_code == 202
    messages = client.get("/api/v1/conversations/external/messages").json()
    assert messages[-1]["text"] == "agent:你好"
    assert cli_chat(home, "external", "再见") == "agent:再见"


def test_delegated_external_friend_keeps_xiaowei_task_in_chat(tmp_path):
    app = create_web_app(configured_home(tmp_path))
    database = app.state.database
    service = DelegationService(
        database, app.state.config, MessageService(database),
        AgentRuntime(app.state.config, memory_store=app.state.memory_store), None)
    result = json.loads(asyncio.run(service.execute("分析这个项目", "agent", "external")))
    assert result["status"] == "completed"
    messages = database.messages("external", 10)
    assert [item["speaker"] for item in messages] == ["小未", "外部伙伴"]
    assert messages[0]["from"] == "delegate"
    assert "总任务：分析这个项目" in messages[0]["text"]
    assert messages[1]["text"].startswith("agent:")
    assert all(item["task_id"] == result["task_id"] for item in messages)
    trace_path = app.state.home / "memory" / "agents" / "external" / "external_calls.jsonl"
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [item["type"] for item in trace] == ["external_request", "external_response"]
    assert trace[0]["request"]["prompt"] == messages[0]["text"]
    assert "当前请求：" in trace[0]["transport_input"]["prompt"]
    assert messages[0]["text"] in trace[0]["transport_input"]["prompt"]
    assert trace[1]["response"] == messages[1]["text"]
    assert trace[0]["run_id"] == trace[1]["run_id"]


def test_failed_external_friend_keeps_process_output(tmp_path):
    home = configured_home(tmp_path)
    (home / "workspace" / "agent.py").write_text(
        '"""Emit a failed external Agent turn for trace verification."""\n'
        'import sys\nprint("partial stdout")\nprint("failure detail", file=sys.stderr)\nsys.exit(3)\n',
        encoding="utf-8")
    app = create_web_app(home)
    runtime = AgentRuntime(app.state.config, memory_store=app.state.memory_store)
    with pytest.raises(UncertainOutcomeError):
        asyncio.run(runtime.respond(app.state.database.agent("external"),
                                    [{"from": "me", "text": "请处理"}], ScopeKey("agent", "external")))
    path = home / "memory" / "agents" / "external" / "external_calls.jsonl"
    trace = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [event["type"] for event in trace] == ["external_request", "external_error"]
    assert "partial stdout" in trace[1]["transport_output"]["stdout"]
    assert "failure detail" in trace[1]["transport_output"]["stderr"]


def test_external_failure_explains_account_problem_without_echoing_raw_output(tmp_path):
    home = configured_home(tmp_path)
    (home / "workspace" / "agent.py").write_text(
        '"""Simulate a provider rejecting the external Agent account."""\n'
        'import json, sys\n'
        'print(json.dumps({"result": "API Error: 402 insufficient balance (1008)", '
        '"secret": "sk-sensitive-test-value"}))\n'
        'sys.exit(1)\n', encoding="utf-8")
    client = TestClient(create_web_app(home))
    assert client.post("/api/v1/conversations/external/messages", json={
        "client_message_id": str(uuid4()), "body": "hi"}).status_code == 202
    message = client.get("/api/v1/conversations/external/messages").json()[-1]["text"]
    assert "余额不足（402）" in message
    assert "UncertainOutcomeError" not in message
    assert "sk-sensitive" not in message


@pytest.mark.parametrize(("output", "expected"), [
    ("model_not_found", "模型不受当前账号支持"),
    ("exclusive offline state ownership", "离线模式"),
])
def test_external_failure_categories_use_safe_messages(output, expected):
    error = AgentBackendError("cli failed", {"stderr": output, "stdout": "sk-sensitive-test-value"})
    detail = explain_external_failure(error)
    assert expected in detail
    assert "sk-sensitive" not in detail


def test_headless_api_requires_key_and_uses_same_runtime(tmp_path, monkeypatch):
    home = configured_home(tmp_path)
    monkeypatch.setenv("FUTUREWORK_API_KEY", "local-test-token")
    client = TestClient(create_api_app(home))
    assert client.get("/").status_code == 401
    assert client.get("/api/v1/agents").status_code == 401
    headers = {"Authorization": "Bearer local-test-token"}
    assert client.get("/api/v1/agents", headers=headers).status_code == 200
    result = client.post("/api/v1/conversations/external/messages", headers=headers,
                         json={"client_message_id": str(uuid4()), "body": "API 请求"})
    assert result.status_code == 202
    assert client.get("/api/v1/conversations/external/messages", headers=headers).json()[-1]["text"] == "agent:API 请求"


def test_process_friend_uses_group_scope(tmp_path):
    home = configured_home(tmp_path)
    group = home / "abilities" / "teams" / "external_team.toml"
    group.write_text('schema_version = 1\nid = "external_team"\nname = "外部群"\n'
                     'mode = "swarm"\nmembers = ["external"]\n', encoding="utf-8")
    client = TestClient(create_web_app(home))
    response = client.post("/api/v1/conversations/external_team/messages",
                           json={"client_message_id": str(uuid4()), "body": "群里你好"})
    assert response.status_code == 202
    assert client.get("/api/v1/conversations/external_team/messages").json()[-1]["text"] == "group:群里你好"


def test_codex_and_openclaw_command_contracts(tmp_path):
    """Use executable fakes to verify the actual CLI arguments and response parsing."""
    cli = tmp_path / "fake-agent"
    cli.write_text(
        '#!' + sys.executable + '\n'
        '"""Emulate the Codex and OpenClaw command boundaries."""\n'
        'import json, pathlib, sys\n'
        'args = sys.argv[1:]\n'
        'if "--version" in args or args[:2] == ["config", "validate"]:\n    print("fake-1.0")\n'
        'elif args[0] == "exec":\n'
        '    pathlib.Path(args[args.index("-o") + 1]).write_text("Codex 完成")\n'
        'elif args[0] == "agent":\n'
        '    print(json.dumps({"result": {"payloads": [{"text": "OpenClaw 完成"}]}}))\n'
        'elif args[0] == "-p":\n'
        '    print(json.dumps({"result": "Claude Code 完成"}))\n',
        encoding="utf-8",
    )
    cli.chmod(0o700)
    request = AgentRequest("external", "伙伴", "回答问题", "agent", "external", "你好", ())
    bundled = tomllib.loads(files("futurework").joinpath("defaults", "agent_backends.toml").read_text())
    def backend(name):
        return SubprocessBackend("cli", {**bundled["profiles"][name], "executable": str(cli),
                                         "workdir": str(tmp_path), "timeout_seconds": 5})
    codex = backend("codex_local")
    claw = backend("openclaw_local")
    claude = backend("claude_code_local")
    assert asyncio.run(codex.health())["ok"]
    assert asyncio.run(claw.health())["ok"]
    assert "--local" not in claw.profile["arguments"]
    assert asyncio.run(claude.health())["ok"]
    assert asyncio.run(codex.run(request)) == "Codex 完成"
    assert asyncio.run(claw.run(request)) == "OpenClaw 完成"
    assert asyncio.run(claude.run(request)) == "Claude Code 完成"


def test_configured_cli_friend_uses_argv_and_json_response(tmp_path):
    """A new CLI Agent needs only a profile and friend TOML, not a Python adapter."""
    home = ensure_home(tmp_path / "home")
    script = home / "workspace" / "agent.py"
    script.write_text(
        '"""Echo the configured CLI argument as JSON."""\n'
        'import json, sys\n'
        'print(json.dumps({"result": {"text": sys.argv[1]}}))\n', encoding="utf-8")
    (home / "agent_backends.toml").write_text(
        '[profiles.custom]\nexecutable = "' + sys.executable + '"\n'
        'arguments = ["' + str(script) + '", "{message}"]\n'
        'response_format = "json"\nresponse_path = "result.text"\n', encoding="utf-8")
    (home / "abilities" / "friends" / "custom.toml").write_text(
        'schema_version = 1\nid = "custom"\nname = "自定义助手"\nrole = "完成请求"\n'
        'kind = "friend"\nstatus = "active"\n[capabilities]\n"general" = 0.9\n'
        '[execution]\nkind = "cli"\nprofile = "custom"\n', encoding="utf-8")
    client = TestClient(create_web_app(home))
    response = client.post("/api/v1/conversations/custom/messages",
                           json={"client_message_id": str(uuid4()), "body": "你好"})
    assert response.status_code == 202
    assert client.get("/api/v1/conversations/custom/messages").json()[-1]["text"] == "你好"
    assert next(agent for agent in client.get("/api/v1/bootstrap").json()["agents"]
                if agent["id"] == "custom")["execution_kind"] == "cli"
    assert client.patch("/api/v1/agents/custom", json={"expected_version": 1, "model": "default_fast",
                                                      "tools": [], "approval": True}).status_code == 422


def test_process_approval_protocol_round_trip(tmp_path):
    """An external Agent pauses for a decision and receives the exact answer."""
    script = tmp_path / "agent.py"
    script.write_text(
        '"""Request approval and wait for the matching decision."""\n'
        'import json, sys\n'
        'request = json.loads(sys.stdin.readline())\n'
        'print(json.dumps({"type": "approval_request", "id": "op-1", '
        '"description": "修改文件", "operation": "write"}), flush=True)\n'
        'decision = json.loads(sys.stdin.readline())\n'
        'print(json.dumps({"text": request["message"] + ":" + decision["decision"]}), flush=True)\n',
        encoding="utf-8")
    backend = SubprocessBackend("process", {"executable": sys.executable,
                                "arguments": [str(script)], "workdir": str(tmp_path),
                                "approval_protocol": "jsonl-v1", "timeout_seconds": 1})
    request = AgentRequest("custom", "伙伴", "执行", "agent", "custom", "任务", ())
    async def approve(event):
        await asyncio.sleep(1.1)  # Waiting for the user must not consume process time.
        assert event["id"] == "op-1"
        return True
    assert asyncio.run(backend.run_detailed(request, approval=approve)).text == "任务:approve"
    assert asyncio.run(backend.run_detailed(request)).text == "任务:reject"


def test_process_approval_appears_in_inbox_and_returns_decision(tmp_path):
    """The runtime persists an external approval and relays the user's decision."""
    home = configured_home(tmp_path)
    script = home / "workspace" / "agent.py"
    script.write_text(
        '"""Wait for a FutureWork approval before completing a request."""\n'
        'import json, sys\n'
        'json.loads(sys.stdin.readline())\n'
        'print(json.dumps({"type": "approval_request", "id": "write-1", '
        '"description": "写入报告", "operation": "write", "details": {"path": "report.md"}}), flush=True)\n'
        'decision = json.loads(sys.stdin.readline())\n'
        'print(json.dumps({"text": decision["decision"]}), flush=True)\n', encoding="utf-8")
    with (home / "agent_backends.toml").open("a", encoding="utf-8") as output:
        output.write('approval_protocol = "jsonl-v1"\n')
    app = create_web_app(home)
    client = TestClient(app)
    database = app.state.database
    service = MessageService(database)
    runtime = AgentRuntime(app.state.config, memory_store=app.state.memory_store,
                           approval_store=ToolApprovalStore(database, service, app.state.config))

    async def run():
        turn = asyncio.create_task(runtime.respond(database.agent("external"),
                                   [{"from": "me", "text": "请写报告"}], ScopeKey("agent", "external")))
        for _ in range(100):
            approvals = client.get("/api/v1/approvals").json()
            if approvals:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("external approval did not appear")
        assert approvals[0]["proposal"]["external_id"] == "write-1"
        assert database.messages("external", 10)[-1]["approval_id"] == approvals[0]["id"]
        assert client.post(f"/api/v1/approvals/{approvals[0]['id']}/decision",
                           json={"decision": "approve"}).status_code == 200
        assert await turn == "approve"

    asyncio.run(run())


@pytest.mark.parametrize("agent,flag,default,choice", [
    ("codex", "-s", "danger-full-access", "read-only"),
    ("claude_code", "--permission-mode", "bypassPermissions", "plan"),
])
def test_execution_modes_persist_and_apply_to_new_calls(tmp_path, agent, flag, default, choice):
    home = ensure_home(tmp_path / "home")
    app = create_web_app(home)
    client = TestClient(app)
    path = f"/api/v1/agents/{agent}/execution-mode"
    result = client.get(path).json()
    assert result["mode"] == default and result["timeout_seconds"] == 1800
    assert app.state.config["tool_runtime"]["max_calls_per_round"] == 30
    registry = app.state.task_runtime.agent.backends
    original = registry.for_agent(agent).profile["arguments"]
    assert client.put(path, json={"mode": "--unknown"}).status_code == 422
    assert client.put(path, json={"mode": choice}).json()["mode"] == choice
    args = registry.for_agent(agent).profile["arguments"]
    assert args[args.index(flag) + 1] == choice
    assert original[original.index(flag) + 1] == default
    assert TestClient(create_web_app(home)).get(path).json()["mode"] == choice


def test_delegation_timeout_keeps_partial_output_and_reports_failure(tmp_path):
    home = configured_home(tmp_path)
    (home / "workspace" / "agent.py").write_text(
        'import time, sys\nprint("private text", flush=True)\n'
        'print("partial error", file=sys.stderr, flush=True)\ntime.sleep(10)\n')
    app = create_web_app(home)
    config = app.state.config
    config["agent_backends"]["profiles"]["local"]["timeout_seconds"] = 1
    runtime = app.state.task_runtime.agent

    async def run():
        task = asyncio.create_task(runtime.delegation_service.execute("测试", "agent", "external"))
        await asyncio.sleep(.5)
        snapshot = runtime.execution_snapshot()
        assert snapshot[0]["output_bytes"] > 0 and "private text" not in str(snapshot)
        return json.loads(await task)

    result = asyncio.run(run())
    assert not runtime.execution_snapshot()
    assert result["status"] == "failed" and result["duration_ms"] >= 990
    message = app.state.database.messages("external", 10)[-1]
    assert message["task_status"] == "failed" and message["task_id"] == result["task_id"]
    assert "超时" in message["text"] and "private text" not in message["text"]
    trace = home / "memory" / "agents" / "external" / "external_calls.jsonl"
    event = json.loads(trace.read_text().splitlines()[-1])
    assert event["duration_ms"] >= 990
    assert "private text" in event["transport_output"]["stdout"]
    assert "partial error" in event["transport_output"]["stderr"]


@pytest.mark.parametrize("agent,flag", [("codex", "-m"), ("claude_code", "--model"), ("openclaw", "--model")])
def test_external_model_override(tmp_path, agent, flag):
    home = ensure_home(tmp_path / "home")
    app = create_web_app(home)
    client = TestClient(app)
    path = f"/api/v1/agents/{agent}/execution-mode"
    registry = app.state.task_runtime.agent.backends
    original = registry.for_agent(agent).profile["arguments"].copy()
    assert client.put(path, json={"model": "--bad"}).status_code == 422
    model = "provider/test-v1:2"
    assert client.put(path, json={"model": model}).json()["model"] == model
    args = registry.for_agent(agent).profile["arguments"]
    assert args[args.index(flag)+1] == model
    assert TestClient(create_web_app(home)).get(path).json()["model"] == model
    assert client.put(path, json={"model": ""}).json()["model"] == ""
    assert registry.for_agent(agent).profile["arguments"] == original
