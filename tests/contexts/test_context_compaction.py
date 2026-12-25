"""Verify bounded context summaries, tool turn integrity, and scoped records."""

import asyncio
import json

from futurework.config import load_config
from futurework.contexts.compactor import ContextCompactor
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from tests.support import sample_home
from futurework.integrations.model_gateway.types import ModelRequest, ModelResult


class Gateway:
    """Return a short summary or a configured provider failure."""

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider unavailable")
        return ModelResult(text="目标：整理设计；约束：保留历史；待办：完成页面。")


def _setup(tmp_path, gateway):
    home = sample_home(tmp_path / "home")
    config = load_config(home)
    config["models"]["models"]["default_fast"]["context_window"] = 1200
    config["models"]["models"]["default_fast"]["max_output_tokens"] = 200
    config["compaction"].update(trigger_ratio=0.3, minimum_remaining_tokens=100,
                                preserve_recent_messages=2, max_passes=1, max_summary_chars=300)
    store = MemoryStore(home, config["memory"])
    return ContextCompactor(config, gateway, store), store


def test_compacts_old_history_and_preserves_recent_and_raw_records(tmp_path):
    gateway = Gateway()
    compactor, store = _setup(tmp_path, gateway)
    scope = ScopeKey("agent", "research")
    raw = store.directory(scope) / "messages.jsonl"
    raw.write_text('{"id":"original","text":"source"}\n', encoding="utf-8")
    messages = [{"role": "system", "content": "rules"}]
    messages.extend({"role": "user", "content": "旧要求" + str(i) * 900, "source_id": f"m{i}"}
                    for i in range(6))
    request = ModelRequest("default_fast", messages)
    result = asyncio.run(compactor.compact(request, scope, "research"))
    assert gateway.calls == 1
    assert result.messages[-2:] == messages[-2:]
    assert result.messages[1]["content"].startswith("【较早会话摘要】")
    assert len(result.messages) < len(messages)
    record = json.loads((store.directory(scope) / "compactions.jsonl").read_text(encoding="utf-8"))
    assert record["source_ids"] == ["m0", "m1", "m2", "m3"]
    assert record["source_start_message_id"] == "m0"
    assert record["source_end_message_id"] == "m3"
    assert record["source_messages"][0]["content"] == messages[1]["content"]
    assert record["messages_before"][1]["content"] == messages[1]["content"]
    assert record["messages_after"][1]["content"] == result.messages[1]["content"]
    model_events = [json.loads(line) for line in
                    (store.directory(scope) / "model_calls.jsonl").read_text().splitlines()]
    assert [event["type"] for event in model_events] == ["model_request", "model_response"]
    assert model_events[0]["request"]["messages"][1]["content"]
    assert model_events[1]["response"]["text"]
    assert record["scope"] == "agent:research"
    assert raw.read_text(encoding="utf-8") == '{"id":"original","text":"source"}\n'
    assert not (store.directory(ScopeKey("assistant", "assistant")) / "compactions.jsonl").exists()


def test_tool_call_and_results_remain_together(tmp_path):
    compactor, _ = _setup(tmp_path, Gateway())
    messages = [{"role": "system", "content": "rules"},
                {"role": "user", "content": "旧问题" * 500},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "call-1"}]},
                {"role": "tool", "tool_call_id": "call-1", "content": "结果"},
                {"role": "user", "content": "最新要求"}]
    result = asyncio.run(compactor.compact(ModelRequest("default_fast", messages),
                                          ScopeKey("assistant", "assistant"), "assistant"))
    roles = [item["role"] for item in result.messages]
    assert roles[-3:] == ["assistant", "tool", "user"]


def test_provider_failure_uses_bounded_excerpt(tmp_path):
    gateway = Gateway(fail=True)
    compactor, store = _setup(tmp_path, gateway)
    messages = [{"role": "system", "content": "rules"}]
    messages.extend({"role": "user", "content": "old" * 500, "source_id": str(i)} for i in range(5))
    result = asyncio.run(compactor.compact(ModelRequest("default_fast", messages),
                                          ScopeKey("group", "launch"), "research"))
    assert len(result.messages) < len(messages)
    record = json.loads((store.directory(ScopeKey("group", "launch")) / "compactions.jsonl").read_text())
    assert record["method"] == "excerpt"
    assert record["actor_id"] == "research"
    model_events = [json.loads(line) for line in
                    (store.directory(ScopeKey("group", "launch")) / "model_calls.jsonl").read_text().splitlines()]
    assert [event["type"] for event in model_events] == ["model_request", "model_error"]
    assert model_events[1]["error"] == "provider unavailable"


def test_each_alias_uses_its_own_window_and_output_reserve(tmp_path):
    compactor, _ = _setup(tmp_path, Gateway())
    compactor.models["small"] = {"context_window": 4096}
    compactor.models["large"] = {"context_window": 32768}
    request = [{"role": "user", "content": "a" * 9000}]
    small = compactor.evaluate(ModelRequest("small", request))
    large = compactor.evaluate(ModelRequest("large", request))
    assert small.should_compact
    assert not large.should_compact
    assert large.remaining_tokens == 32768 - large.input_tokens - 8192
    assert small.remaining_tokens == 4096 - small.input_tokens - 2048


def test_uncompressible_fixed_prompt_raises_before_provider_call(tmp_path):
    gateway = Gateway()
    compactor, _ = _setup(tmp_path, gateway)
    import pytest
    with pytest.raises(ValueError, match="无法继续压缩"):
        asyncio.run(compactor.compact(
            ModelRequest("default_fast", [{"role": "system", "content": "x" * 10000}]),
            ScopeKey("assistant", "assistant"), "assistant"))
    assert gateway.calls == 0


def test_manual_compaction_folds_every_chunk_and_commits_once(tmp_path):
    gateway = Gateway()
    compactor, store = _setup(tmp_path, gateway)
    compactor.policy["max_source_chars"] = 100
    compactor.trace_enabled = False
    scope = ScopeKey("agent", "research")
    rows = [{"id": "m1", "sender_kind": "user", "speaker": "你", "text": "长对话" * 125}]
    result = asyncio.run(compactor.manual(scope, "research", "default_fast", rows))
    assert gateway.calls > 1 and result["count"] == 1
    event = json.loads((store.directory(scope) / "compactions.jsonl").read_text())
    assert event["source_ids"] == ["m1"] and "source_messages" not in event
