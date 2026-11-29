"""Verify exact model/tool traces remain scoped and include failed calls."""

import asyncio
import json
import stat

import pytest

from futurework.config import load_config
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.integrations.model_gateway.types import ModelResult, ToolCall
from futurework.runtime.agent_executor import AgentRuntime
from tests.support import sample_home


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_model_and_tool_round_trip_records_full_inputs_and_outputs(tmp_path):
    home = sample_home(tmp_path / "home")
    config = load_config(home)
    store = MemoryStore(home, config["memory"])
    scope = ScopeKey("agent", "research")

    class Gateway:
        calls = 0

        def supports_tools(self, alias):
            return True

        async def generate(self, request):
            self.calls += 1
            if self.calls == 1:
                return ModelResult(tool_calls=[ToolCall("calc-1", "calculator", {"expression": "2+3"})])
            return ModelResult(text="结果是 5")

    runtime = AgentRuntime(config, model_gateway=Gateway(), memory_store=store)
    agent = {"id": "research", "name": "知知", "role": "研究", "model": "default_fast", "tools": ["calculator"]}
    assert asyncio.run(runtime.respond(agent, [{"id": "user-1", "from": "me", "text": "2+3?"}], scope)) == "结果是 5"
    directory = store.directory(scope)
    model = _lines(directory / "model_calls.jsonl")
    assert [entry["type"] for entry in model] == ["model_request", "model_response", "model_request", "model_response"]
    assert model[0]["request"]["messages"][-1]["content"] == "2+3?"
    assert model[0]["message_ids"][-1] == "user-1"
    assert model[1]["response"]["tool_calls"][0]["arguments"] == {"expression": "2+3"}
    assert model[2]["request"]["messages"][-1] == {"role": "tool", "tool_call_id": "calc-1", "content": "5"}
    assert model[3]["response"]["text"] == "结果是 5"
    tool = _lines(directory / "tool_calls.jsonl")[0]
    assert tool["arguments"] == {"expression": "2+3"}
    assert tool["raw_output"]["content"] == "5" and tool["returned_output"] == "5"
    assert tool["run_id"] == model[0]["run_id"] == model[3]["run_id"]
    assert stat.S_IMODE((directory / "model_calls.jsonl").stat().st_mode) == 0o600
    assert not (home / "memory" / "assistant" / "model_calls.jsonl").exists()


def test_failed_model_call_keeps_request_and_error(tmp_path):
    home = sample_home(tmp_path / "home")
    config = load_config(home)
    store = MemoryStore(home, config["memory"])
    scope = ScopeKey("agent", "research")

    class Gateway:
        def supports_tools(self, alias):
            return False

        async def generate(self, request):
            raise ValueError("invalid provider response")

    runtime = AgentRuntime(config, model_gateway=Gateway(), memory_store=store)
    agent = {"id": "research", "name": "知知", "role": "研究", "model": "default_fast", "tools": []}
    with pytest.raises(ValueError, match="invalid provider response"):
        asyncio.run(runtime.respond(agent, [{"id": "user-2", "from": "me", "text": "原始问题"}], scope))
    events = _lines(store.directory(scope) / "model_calls.jsonl")
    assert [entry["type"] for entry in events] == ["model_request", "model_error"]
    assert events[0]["request"]["messages"][-1]["content"] == "原始问题"
    assert events[1]["error"] == "invalid provider response"
    assert events[0]["model_call_id"] == events[1]["model_call_id"]
