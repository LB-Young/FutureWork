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
    async def unavailable(query, members, settings=None):
        raise ValueError("missing embeddings")

    monkeypatch.setattr("futurework.runtime.swarm_ranker._scores", unavailable)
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


def test_swarm_default_limits(tmp_path):
    from types import SimpleNamespace
    from futurework.runtime.team_context import TeamContext

    config = create_app(sample_home(tmp_path / "home")).state.config
    config["group_reply"].pop("ideas")
    trace = SimpleNamespace(scope=SimpleNamespace(id="ideas"))
    context = TeamContext(None, None, config, trace, swarm=True)
    assert (context.max_rounds, context.max_calls) == (100, 200)


def test_rank_unmentioned_members_preserves_ties(tmp_path, monkeypatch):
    async def scores(query, members, settings=None):
        return [0.2, 0.2, 0.9]

    monkeypatch.setattr("futurework.runtime.swarm_ranker._scores", scores)
    turns, _ = run_swarm(tmp_path, monkeypatch, ["初稿", "资料", "插图"], query="写文案")
    assert [key for key, _ in turns] == ["write", "research", "design"]


def test_systemone_initial_order_and_handoff(tmp_path, monkeypatch):
    import httpx

    monkeypatch.delenv("FUTUREWORK_SWARM_EMBED_URL", raising=False)
    monkeypatch.delenv("FUTUREWORK_SWARM_MODEL", raising=False)
    monkeypatch.delenv("FUTUREWORK_SWARM_DECISION_URL", raising=False)
    requests = []

    async def decide(self, url, *, json):
        requests.append((url, json))
        answer = {"probabilities": {"research": 0.05, "write": 0.8, "design": 0.15}}
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"answers": {"first_agent": answer}})

    monkeypatch.setattr(httpx.AsyncClient, "post", decide)
    turns, _ = run_swarm(tmp_path, monkeypatch, [
        "请核实\n[[swarm:handoff:research]]", "已核实", "配图",
    ], query="写一篇文案")
    assert [key for key, _ in turns] == ["write", "research", "design"]
    (url, payload), = requests
    assert url == "http://127.0.0.1:11434/v1/systemone"
    assert payload["model"] == "tev1:0.8b"
    assert payload["state"] == "写一篇文案"
    question = payload["questions"]["first_agent"]
    assert question["type"] == "choice"
    assert "文案" in question["criteria"]["write"]


def test_systemone_incomplete_result_keeps_every_member(tmp_path, monkeypatch):
    import httpx

    monkeypatch.delenv("FUTUREWORK_SWARM_EMBED_URL", raising=False)

    async def decide(self, url, *, json):
        answer = {"probabilities": {"write": 1.0}}
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"answers": {"first_agent": answer}})

    monkeypatch.setattr(httpx.AsyncClient, "post", decide)
    turns, _ = run_swarm(tmp_path, monkeypatch, ["资料", "配图", "文案"], query="写文案")
    assert [key for key, _ in turns] == ["research", "design", "write"]


def test_answered_question_allows_silent_peers(tmp_path, monkeypatch):
    async def rank(query, members, settings=None):
        return [0.1, 0.8, 0.1]

    monkeypatch.setattr("futurework.runtime.swarm_ranker._scores", rank)
    turns, messages = run_swarm(tmp_path, monkeypatch, [
        "设计界面找我。", "[[swarm:pass]]", "[[swarm:pass]]",
    ], query="设计界面该找谁？")
    assert [m["text"] for m in messages] == ["设计界面找我。"]
    assert "第一位发言人" in turns[0][1][-1]["text"]
    for _, history in turns[1:]:
        prompt = history[-1]["text"]
        assert "本轮已有小绘发言" in prompt
        assert "已有回复完整回答用户问题时，只输出 [[swarm:pass]]" in prompt
