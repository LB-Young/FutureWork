"""Verify DeepSeek requests use the configured alias and environment credential."""

import asyncio
import json

import httpx
import pytest

from futurework.config import load_config
from futurework.home import ensure_home
from futurework.model import respond
from futurework.integrations.model_gateway.adapters import openai_chat
from futurework.integrations.model_gateway.adapters.base import ModelResponseError
from futurework.integrations.model_gateway.gateway import ModelGateway
from futurework.integrations.model_gateway.types import ModelRequest, ModelResult


@pytest.mark.parametrize("alias,key_env,url,remote_id", [
    ("default_fast", "DEEPSEEK_API_KEY", "https://api.deepseek.com/chat/completions", "deepseek-flash"),
    ("zhongkey_deepseek", "ZHONGKEY_API_KEY", "https://www.zhongkey.com/v1/chat/completions", "deepseek-v4.1-flash"),
])
def test_chat_adapter_uses_environment_key(tmp_path, monkeypatch, alias, key_env, url, remote_id):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "已完成"}}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(openai_chat.httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setenv(key_env, "test-only-key")
    agent = {"id": "research", "name": "知知", "role": "研究", "model": alias}
    answer = asyncio.run(respond(agent, [{"from": "me", "text": "你好"}], config))
    assert answer == "已完成"
    assert seen[0].url == url
    assert seen[0].headers["authorization"] == "Bearer test-only-key"
    assert json.loads(seen[0].content)["model"] == remote_id
    assert json.loads(seen[0].content)["max_tokens"] == 8192


def test_gateway_retries_a_transient_deepseek_response(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))
    config["model"]["retry_backoff_seconds"] = 0.001
    attempts = []

    def handle(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "已恢复"}}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(openai_chat.httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-key")
    agent = {"id": "research", "name": "知知", "role": "研究", "model": "default_fast"}
    assert asyncio.run(respond(agent, [{"from": "me", "text": "你好"}], config)) == "已恢复"
    assert len(attempts) == 2


def test_gateway_reuses_an_adapter_for_the_same_model_alias(tmp_path):
    config = load_config(ensure_home(tmp_path / "home"))
    instances = []

    class FakeAdapter:
        def __init__(self, provider, model, options):
            instances.append(self)

        async def generate(self, request):
            return ModelResult(text=request.alias)

    gateway = ModelGateway(config, adapters={"openai_chat": FakeAdapter})
    request = ModelRequest(alias="default_fast", messages=[{"role": "user", "content": "你好"}])
    assert asyncio.run(gateway.generate(request)).text == "default_fast"
    assert asyncio.run(gateway.generate(request)).text == "default_fast"
    assert len(instances) == 1


def test_malformed_provider_output_is_kept_in_scoped_trace(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    original = httpx.AsyncClient
    monkeypatch.setattr(openai_chat.httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text='{"unexpected":"bad"}')),
        **kwargs))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-key")
    agent = {"id": "image", "name": "图像工程师", "role": "图片", "model": "default_fast", "tools": []}
    with pytest.raises(ModelResponseError):
        asyncio.run(respond(agent, [{"from": "me", "text": "请描述"}], config))
    path = home / "memory" / "agents" / "image" / "model_calls.jsonl"
    trace = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert trace[-1]["type"] == "model_error"
    assert trace[-1]["provider_status"] == 200
    assert trace[-1]["provider_response"] == '{"unexpected":"bad"}'


def test_truncated_tool_turn_retries_without_replaying_tools(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    config["models"]["models"]["default_fast"]["max_output_tokens"] = 600
    seen = []

    def handle(request):
        body = json.loads(request.content)
        seen.append(body)
        assert body["max_tokens"] == 600
        if len(seen) == 3:
            assert body["messages"][1:] == seen[1]["messages"][1:]
            assert body["messages"][-1]["content"] == "5"
            return httpx.Response(200, json={"choices": [{"message": {"content": "完成"}}]})
        truncated = len(seen) == 2
        call = {"id": "second" if truncated else "first", "type": "function",
                "function": {"name": "calculator", "arguments": '{"expression":"2' if truncated else '{"expression":"2+3"}'}}
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "length" if truncated else "tool_calls",
            "message": {"content": "", "tool_calls": [call]}}]})

    original = httpx.AsyncClient
    monkeypatch.setattr(openai_chat.httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-key")
    agent = {"id": "research", "name": "研究", "role": "分析", "model": "default_fast", "tools": ["calculator"]}
    assert asyncio.run(respond(agent, [{"from": "me", "text": "算一下"}], config)) == "完成"
    directory = home / "memory/agents/research"
    assert len((directory / "tool_calls.jsonl").read_text().splitlines()) == 1
    events = [json.loads(line) for line in (directory / "model_calls.jsonl").read_text().splitlines()]
    assert [e["error_type"] for e in events if e["type"] == "model_error"] == ["ModelOutputTruncated"]
    assert len(seen) == 3


def test_anthropic_preset_uses_messages(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path))
    monkeypatch.setenv("ZHONGKEY_API_KEY", "test-only")
    original = httpx.AsyncClient

    def respond_messages(request):
        assert str(request.url) == "https://www.zhongkey.com/v1/messages"
        assert request.headers["x-api-key"] == "test-only"
        assert json.loads(request.content)["model"] == "claude-sonnet-4-6"
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond_messages), **kw))
    request = ModelRequest("zhongkey_claude", [{"role": "user", "content": "hello"}])
    assert asyncio.run(ModelGateway(config).generate(request)).text == "ok"
