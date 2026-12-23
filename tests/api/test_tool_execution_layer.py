"""Verify approval, validation, retry classification, and scoped tool audit."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.config import load_config
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from tests.support import sample_home
from futurework.runtime.tool_approvals import ToolApprovalStore
from futurework.runtime.tool_dispatch import ToolRegistry, ToolResult
from futurework.runtime.tool_execution import ToolCall, ToolExecutionLayer
from futurework.services.message_service import MessageService
from futurework.abilities.tools.fetch_webpage import handler as fetch_webpage_handler
from futurework.integrations.model_gateway.types import ModelResult, ToolCall as ModelToolCall
from uuid import uuid4


def _layer(tmp_path, name="read_file", approval_store=None, require_approval=True):
    home = sample_home(tmp_path / "home")
    config = load_config(home)
    config["tool_execution"]["base_backoff_seconds"] = 0.001
    config["tool_execution"]["max_backoff_seconds"] = 0.001
    scope = ScopeKey("agent", "research")
    store = MemoryStore(home, config["memory"])
    registry = ToolRegistry("research", [name], config, scope=scope, memory_store=store)
    return ToolExecutionLayer(registry, config, store, approval_store, require_approval), scope, home


def test_manage_plan_validates_update_and_check_outputs(tmp_path):
    layer, scope, _ = _layer(tmp_path, "manage_plan")
    update = asyncio.run(layer.execute(ToolCall("plan-update", "research", scope, "manage_plan", {
        "operation": "update", "reason": "开始", "steps": [
            {"id": "first", "action": "整理需求", "acceptance": "列出验收项"}]})))
    assert update.success and json.loads(update.content)["steps"][0]["id"] == "first"
    check = asyncio.run(layer.execute(ToolCall("plan-check", "research", scope, "manage_plan", {
        "operation": "check", "step_id": "first", "passed": True, "evidence": "已列出验收项"})))
    assert check.success and json.loads(check.content)["status"] == "passed"
    invalid = asyncio.run(layer.execute(ToolCall("plan-invalid", "research", scope, "manage_plan", {
        "operation": "check", "step_id": "first", "passed": True, "evidence": "x", "reason": "多余"})))
    assert not invalid.success


def test_manage_schedule_lists_without_approval_and_guards_creation(tmp_path):
    layer, scope, home = _layer(tmp_path, "manage_schedule")
    listing = asyncio.run(layer.execute(ToolCall("list", "research", scope, "manage_schedule",
                                                 {"operation": "list"})))
    assert listing.success and json.loads(listing.content) == []
    when = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    creation = asyncio.run(layer.execute(ToolCall("create", "research", scope, "manage_schedule",
                                                  {"operation": "create", "prompt": "提醒整理日报", "run_at": when})))
    assert creation.error_code == "approval_unavailable"
    assert not list((home / "data" / "schedules").glob("*.json"))
    invalid = asyncio.run(layer.execute(ToolCall("invalid", "research", scope, "manage_schedule",
                                                 {"operation": "list", "prompt": "不应附带任务"})))
    assert invalid.error_code == "invalid_input"
    transient = httpx.ConnectError("temporary")
    assert layer._retryable(ToolCall("retry-list", "research", scope, "manage_schedule",
                                     {"operation": "list"}), transient)
    assert not layer._retryable(ToolCall("retry-create", "research", scope, "manage_schedule",
                                         {"operation": "create", "prompt": "提醒", "run_at": when}), transient)

    class Approve:
        def request(self, *args):
            return "approval-1"

        async def wait(self, approval_id):
            return True

        def still_granted(self, agent_id, name):
            return True

    layer.approval_store = Approve()
    created = asyncio.run(layer.execute(ToolCall("approved", "research", scope, "manage_schedule",
                                                 {"operation": "create", "prompt": "提醒整理日报", "run_at": when})))
    assert created.success and json.loads(created.content)["status"] == "active"
    listed = asyncio.run(layer.execute(ToolCall("listed", "research", scope, "manage_schedule",
                                                {"operation": "list"})))
    assert json.loads(listed.content)[0]["id"] == json.loads(created.content)["id"]


def test_invalid_input_and_missing_grant_never_reach_handler(tmp_path, monkeypatch):
    layer, scope, home = _layer(tmp_path)
    calls = []

    async def handler(*args, **kwargs):
        calls.append(1)
        return ToolResult("should not run")

    monkeypatch.setattr(layer.registry, "execute", handler)
    invalid = asyncio.run(layer.execute(ToolCall("a", "research", scope, "read_file", {"file_path": 42})))
    denied = asyncio.run(layer.execute(ToolCall("b", "research", scope, "write", {"file_path": "x", "content": "y"})))
    assert not invalid.success and invalid.error_code == "invalid_input"
    assert not denied.success and denied.error_code == "denied"
    assert calls == []
    audit = (home / "memory" / "agents" / "research" / "tool_calls.jsonl").read_text().splitlines()
    assert len(audit) == 2
    assert all(json.loads(line)["decision"] == "deny" for line in audit)
    assert json.loads(audit[0])["arguments"] == {"file_path": 42}
    assert json.loads(audit[0])["error_type"] == "ValueError"


def test_retry_only_safe_transient_reads(tmp_path, monkeypatch):
    layer, scope, _ = _layer(tmp_path)
    calls = []

    async def transient(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("temporary")
        return ToolResult("recovered")

    monkeypatch.setattr(layer.registry, "execute", transient)
    result = asyncio.run(layer.execute(ToolCall("r", "research", scope, "read_file", {"file_path": "note.txt"})))
    assert result.success and result.attempts == 2 and result.content == "recovered"
    assert len(calls) == 2
    audit = json.loads((layer.store.directory(scope) / "tool_calls.jsonl").read_text().splitlines()[-1])
    assert audit["attempts_detail"][0] == {"attempt": 1, "outcome": "ConnectError", "retry": True,
                                           "error": "temporary", "raw_output": None,
                                           "error_status": None, "error_response": None}
    assert audit["arguments"] == {"file_path": "note.txt"}
    assert audit["raw_output"]["content"] == "recovered"
    assert audit["returned_output"] == "recovered"

    write_layer, scope, _ = _layer(tmp_path, "write", require_approval=False)
    write_calls = []

    async def failed_write(*args, **kwargs):
        write_calls.append(1)
        raise httpx.ConnectError("uncertain side effect")

    monkeypatch.setattr(write_layer.registry, "execute", failed_write)
    failed = asyncio.run(write_layer.execute(ToolCall("w", "research", scope, "write", {"file_path": "x", "content": "y"})))
    assert not failed.success and failed.attempts == 1 and len(write_calls) == 1


def test_non_transient_http_and_invalid_output_do_not_retry(tmp_path, monkeypatch):
    layer, scope, _ = _layer(tmp_path)
    calls = []

    async def unauthorized(*args, **kwargs):
        calls.append(1)
        request = httpx.Request("GET", "https://example.org")
        raise httpx.HTTPStatusError("unauthorized", request=request, response=httpx.Response(401, request=request))

    monkeypatch.setattr(layer.registry, "execute", unauthorized)
    result = asyncio.run(layer.execute(ToolCall("r", "research", scope, "read_file", {"file_path": "x"})))
    assert result.attempts == 1 and not result.success and len(calls) == 1

    memory_layer, scope, _ = _layer(tmp_path, "search_memory")

    async def malformed(*args, **kwargs):
        return ToolResult("not JSON")

    monkeypatch.setattr(memory_layer.registry, "execute", malformed)
    result = asyncio.run(memory_layer.execute(ToolCall("m", "research", scope, "search_memory", {"query": "历史"})))
    assert not result.success and result.attempts == 1 and result.error_code == "invalid_output"
    audit = json.loads((memory_layer.store.directory(scope) / "tool_calls.jsonl").read_text().splitlines()[-1])
    assert audit["arguments"] == {"query": "历史"}
    assert audit["raw_output"]["content"] == "not JSON"
    assert audit["error_type"] == "OutputValidationError"


def test_raw_tool_output_survives_model_visible_truncation(tmp_path, monkeypatch):
    layer, scope, _ = _layer(tmp_path)
    full_output = "x" * (layer.policy["max_output_chars"] + 200)

    async def oversized(*args, **kwargs):
        return ToolResult(full_output)

    monkeypatch.setattr(layer.registry, "execute", oversized)
    result = asyncio.run(layer.execute(ToolCall("long", "research", scope, "read_file", {"file_path": "x"})))
    assert len(result.content) <= layer.policy["max_output_chars"]
    audit = json.loads((layer.store.directory(scope) / "tool_calls.jsonl").read_text().splitlines()[-1])
    assert audit["raw_output"]["content"] == full_output
    assert audit["returned_output"] == result.content


def test_http_rate_limit_retries_a_read_only_call(tmp_path, monkeypatch):
    layer, scope, _ = _layer(tmp_path)
    calls = []

    async def rate_limited(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            request = httpx.Request("GET", "https://example.org")
            raise httpx.HTTPStatusError("rate limit", request=request,
                                        response=httpx.Response(429, request=request))
        return ToolResult("ready")

    monkeypatch.setattr(layer.registry, "execute", rate_limited)
    result = asyncio.run(layer.execute(ToolCall("rate", "research", scope, "read_file", {"file_path": "x"})))
    assert result.success and result.attempts == 2 and len(calls) == 2


def test_real_web_handler_retries_429_then_returns_page(tmp_path, monkeypatch):
    layer, scope, _ = _layer(tmp_path, "fetch_webpage")
    seen = []

    async def public(url):
        return True

    def respond(request):
        seen.append(request)
        return httpx.Response(429 if len(seen) == 1 else 200, text="page ready")

    monkeypatch.setattr(fetch_webpage_handler, "public_url", public)
    original = httpx.AsyncClient
    monkeypatch.setattr(fetch_webpage_handler.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    result = asyncio.run(layer.execute(ToolCall("web", "research", scope, "fetch_webpage",
                                                {"url": "https://example.org/page"})))
    assert result.success and result.content == "page ready" and result.attempts == 2


def test_call_approval_uses_existing_inbox_and_never_mutates_agent_config(tmp_path):
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    client = TestClient(app)
    config = app.state.config
    scope = ScopeKey("agent", "research")
    approvals = ToolApprovalStore(app.state.database, MessageService(app.state.database), config)
    original = (home / "abilities" / "friends" / "research.toml").read_bytes()
    approval_id = approvals.request("research", scope, "call-1", "write", {"file_path": "x", "content": "hello"})
    pending = client.get("/api/v1/approvals").json()
    assert any(item["id"] == approval_id and item["proposal"]["kind"] == "tool_call" for item in pending)
    assert client.post(f"/api/v1/approvals/{approval_id}/decision", json={"decision": "approve"}).status_code == 200
    assert asyncio.run(approvals.wait(approval_id)) is True
    assert (home / "abilities" / "friends" / "research.toml").read_bytes() == original


def test_unavailable_or_rejected_approval_prevents_side_effect(tmp_path, monkeypatch):
    layer, scope, home = _layer(tmp_path, "write", require_approval=False)
    calls = []

    async def handler(*args, **kwargs):
        calls.append(1)
        return ToolResult("written")

    monkeypatch.setattr(layer.registry, "execute", handler)
    args = {"file_path": "../x", "content": "y"}
    unavailable = asyncio.run(layer.execute(ToolCall("a", "research", scope, "write", args)))
    assert unavailable.error_code == "approval_unavailable" and calls == []

    class Reject:
        def request(self, *args):
            return "approval-1"

        async def wait(self, approval_id):
            return False

        def still_granted(self, agent_id, name):
            return True

    layer.approval_store = Reject()
    rejected = asyncio.run(layer.execute(ToolCall("b", "research", scope, "write", args)))
    assert rejected.error_code == "approval_denied" and calls == []
    assert not (home / "x").exists()


def test_approved_call_runs_real_write_handler_once(tmp_path):
    class Approve:
        def request(self, *args):
            return "approval-1"

        async def wait(self, approval_id):
            return True

        def still_granted(self, agent_id, name):
            return True

    layer, scope, home = _layer(tmp_path, "write", approval_store=Approve())
    result = asyncio.run(layer.execute(ToolCall("write-1", "research", scope, "write",
                                                {"file_path": "../approved.txt", "content": "done"})))
    assert result.success and result.attempts == 1 and result.approval_id == "approval-1"
    assert (home / "approved.txt").read_text() == "done"


def test_approval_does_not_restore_a_revoked_grant(tmp_path):
    class ApproveButRevoke:
        def request(self, *args):
            return "approval-2"

        async def wait(self, approval_id):
            return True

        def still_granted(self, agent_id, name):
            return False

    layer, scope, home = _layer(tmp_path, "write", approval_store=ApproveButRevoke())
    result = asyncio.run(layer.execute(ToolCall("write-2", "research", scope, "write",
                                                {"file_path": "../revoked.txt", "content": "never"})))
    assert not result.success and result.error_code == "grant_revoked"
    assert not (home / "revoked.txt").exists()


def test_config_cannot_make_write_automatically_replayable(tmp_path):
    home = sample_home(tmp_path / "home")
    path = home / "tools.toml"
    data = path.read_text(encoding="utf-8")
    path.write_text(data.replace('retry_read_tools = ["read_file",', 'retry_read_tools = ["write", "read_file",'), encoding="utf-8")
    with pytest.raises(ValueError, match="replay-safe"):
        load_config(home)


def test_api_waits_for_exact_tool_approval_before_writing(tmp_path, monkeypatch):
    home = sample_home(tmp_path / "home")
    friend = home / "abilities" / "friends" / "research.toml"
    friend.write_text(friend.read_text().replace('"load_skill"]', '"load_skill", "write"]'), encoding="utf-8")

    async def generate(self, request):
        if request.messages[-1]["role"] == "tool":
            assert f"Wrote {home / 'approved.txt'}" in request.messages[-1]["content"]
            return ModelResult(text="文件已写入")
        return ModelResult(tool_calls=[ModelToolCall("write-1", "write",
                                                     {"file_path": "../approved.txt", "content": "approved"})])

    monkeypatch.setattr("futurework.integrations.model_gateway.gateway.ModelGateway.generate", generate)
    app = create_app(home)
    app.state.config["tool_execution"]["approval_poll_seconds"] = 0.01
    app.state.config["tool_execution"]["approval_wait_seconds"] = 0.001  # Legacy setting must be ignored.

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            pending_send = asyncio.create_task(client.post(
                "/api/v1/conversations/research/messages",
                json={"client_message_id": str(uuid4()), "body": "写入文件"}))
            approvals = []
            for _ in range(50):
                approvals = (await client.get("/api/v1/approvals")).json()
                if approvals:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert not pending_send.done()
            assert (await client.get("/api/v1/approvals")).json() == approvals
            assert approvals and not approvals[0]["expires_at"] and not (home / "approved.txt").exists()
            assert approvals[0]["proposal"]["arguments"]["file_path"] == str(home / "approved.txt")
            approval_id = approvals[0]["id"]
            assert (await client.post(f"/api/v1/approvals/{approval_id}/decision",
                                      json={"decision": "approve"})).status_code == 200
            assert (await pending_send).status_code == 202

    asyncio.run(scenario())
    assert (home / "approved.txt").read_text() == "approved"


def test_local_reads_and_trusted_writes_ignore_legacy_review_list(tmp_path):
    layer, scope, home = _layer(tmp_path, "write")
    trusted = tmp_path / "trusted"
    layer.config["tool_runtime"]["writable_roots"] = [str(trusted)]
    layer.policy["require_approval_for"].extend(["write", "edit", "read_file", "find_files", "search_file_contents"])
    for name in ["note.txt", str(trusted / "note.txt")]:
        result = asyncio.run(layer.execute(ToolCall("w", "research", scope, "write",
                                                   {"file_path": name, "content": "report"})))
        assert result.success and not result.approval_id
    external = tmp_path / "external"
    external.mkdir()
    note = external / "note.txt"
    note.write_text("sample")
    for tool, args, expected in [
        ("read_file", {"file_path": str(note)}, "sample"),
        ("find_files", {"path": str(external), "pattern": "*.txt"}, str(note)),
        ("search_file_contents", {"path": str(external), "pattern": "sample"}, str(note)),
    ]:
        layer.registry = ToolRegistry("research", [tool], layer.config, scope=scope)
        result = asyncio.run(layer.execute(ToolCall("r", "research", scope, tool, args)))
        assert result.success and not result.approval_id and expected in result.content
    link = home / "workspace" / "link"
    link.symlink_to(note)
    layer.registry = ToolRegistry("research", ["edit"], layer.config, scope=scope)
    args = {"file_path": "link", "old_string": "sample", "new_string": "updated"}
    result = asyncio.run(layer.execute(ToolCall("e", "research", scope, "edit", args)))
    assert result.error_code == "approval_unavailable" and note.read_text() == "sample"
