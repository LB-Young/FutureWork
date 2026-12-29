"""Exercise actual group history with scripted peer decisions and no controller."""

from uuid import uuid4

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from tests.support import sample_home


def run_swarm(tmp_path, monkeypatch, answers, query="@小绘 做设计", **limits):
    app = create_app(sample_home(tmp_path / "home"))
    app.state.config["group_reply"]["ideas"].update(limits)
    turns = []

    async def respond(self, history, scope):
        assert app.state.task_runtime.team.active_speakers() == {"ideas": [self.name]}
        turns.append((self.id, history))
        answer = answers[len(turns) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr("futurework.runtime.agent.Agent.run", respond)
    response = TestClient(app).post("/api/v1/conversations/ideas/messages",
                                    json={"body": query, "client_message_id": str(uuid4())})
    assert response.status_code == 202
    messages = app.state.database.messages("ideas", 100)
    assert not any("执行失败" in m["text"] for m in messages)
    assert app.state.task_runtime.team.active_speakers() == {}
    return turns, messages[1:]


def test_peer_review_returns_to_author(tmp_path, monkeypatch):
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "请审阅初稿\n[[swarm:handoff:write]]",
        "标题太长，请修订\n[[swarm:handoff:design]]",
        "修订完成",
    ])
    assert [key for key, _ in turns] == ["design", "write", "design"]
    assert "标题太长" in turns[-1][1][-2]["text"]
    assert [m["text"] for m in messages] == ["请审阅初稿\n@言言", "标题太长，请修订\n@小绘", "修订完成"]


def test_peer_requests_are_scoped_and_coalesced(tmp_path, monkeypatch):
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "请两位评估\n[[swarm:handoff:design,assistant,unknown,write,research,write]]",
        "请核查资料\n[[swarm:handoff:research]]",
        "资料已核查",
    ])
    assert [key for key, _ in turns] == ["design", "write", "research"]
    assert "小绘、言言" in turns[-1][1][-1]["text"]
    assert messages[0]["text"] == "请两位评估\n@言言 @知知"


def test_pass_and_failure_do_not_block_peers(tmp_path, monkeypatch):
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "[[swarm:pass]]", RuntimeError("offline"), "文案完成",
    ], query="一起讨论")
    assert len(turns) == 3
    assert [m["speaker"] for m in messages] == ["小绘", "言言"]
    assert messages[-1]["text"] == "文案完成"


def test_all_pass_is_not_a_model_failure(tmp_path, monkeypatch):
    _, messages = run_swarm(tmp_path, monkeypatch, ["[[swarm:pass]]"])
    assert len(messages) == 1 and messages[0]["sender_kind"] == "system"
    assert "没有成员接手" in messages[0]["text"]


def test_turn_budget_and_round_capacity(tmp_path, monkeypatch):
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "请检查\n[[swarm:handoff:write]]", "需要返工\n[[swarm:handoff:design]]",
    ], max_responders_per_round=1, max_rounds=4, max_total_model_calls=2)
    assert [key for key, _ in turns] == ["design", "write"]
    assert "已到协作上限" in turns[-1][1][-1]["text"]
    assert messages[-2]["text"] == "需要返工\n@小绘"
    assert "协作已达上限" in messages[-1]["text"]


def test_duplicate_handoff_stops_cycle(tmp_path, monkeypatch):
    forward = "请检查\n[[swarm:handoff:write]]"
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        forward, "需要返工\n[[swarm:handoff:design]]", forward,
    ], max_rounds=5)
    assert len(turns) == 3 and len(messages) == 2


def test_round_limit_prevents_return_to_previous_speaker(tmp_path, monkeypatch):
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "请检查\n[[swarm:handoff:write]]", "需要返工\n[[swarm:handoff:design]]",
    ], max_rounds=1)
    assert len(turns) == 2
    assert "协作已达上限" in messages[-1]["text"]
