import json

from fastapi.testclient import TestClient

from futurework.monitor import create_monitor


def test_monitor_incremental_read_and_isolation(tmp_path):
    client = TestClient(create_monitor(tmp_path), base_url="http://localhost")
    assert client.get("/runs").json() == []
    assert not (tmp_path / "memory").exists()
    folder = tmp_path / "memory/assistant"
    folder.mkdir(parents=True)
    path = folder / "turns.jsonl"
    start = dict(run_id="a", type="turn_start", created_at="01", actor_id="assistant",
                 request={"api_key": "hidden", "text": "Bearer abc.def"})
    end = dict(run_id="a", type="turn_error", created_at="02", error="failed")
    path.write_text(json.dumps(start) + "\n{bad}\n" + json.dumps(end)[:10])
    assert client.get("/runs").json()[0]["state"] == "未结束"
    with path.open("a") as stream:
        stream.write(json.dumps(end)[10:] + "\n" + json.dumps(dict(start, run_id="b")) + "\n")
    assert next(r for r in client.get("/runs").json() if r["id"] == "a")["state"] == "异常"
    detail = client.get("/runs/a")
    assert detail.headers["cache-control"] == "no-store"
    assert detail.json() == [dict(start, request={"api_key": "***", "text": "***"}), end]
    assert client.get("/runs", headers={"host": "other.example"}).status_code == 400
    path.unlink()
    assert client.get("/runs/a").status_code == 404


def test_group_query_follows_members_tools_and_controller(tmp_path, monkeypatch):
    from futurework.api.app import create_app
    from futurework.integrations.model_gateway.gateway import ModelGateway
    from futurework.integrations.model_gateway.types import ModelResult, ToolCall
    from tests.support import sample_home

    replies = iter(['{"action":"delegate","agent_id":"design"}', None, "设计方案为 5",
                    '{"action":"delegate","agent_id":"write"}', "文案已完成", "汇总完成",
                    "单人答复", "新方案", "新文案"])

    async def generate(self, request):
        reply = next(replies)
        if reply is None:
            return ModelResult(tool_calls=[ToolCall("calc", "calculator", {"expression": "2+3"})])
        return ModelResult(text=reply)

    monkeypatch.setattr(ModelGateway, "generate", generate)
    home = sample_home(tmp_path / "home")
    client = TestClient(create_app(home))
    monitor = TestClient(create_monitor(home), base_url="http://localhost")

    def group(mode):
        return client.post("/api/v1/groups", json={"name": "发布组" + mode, "mode": mode,
                           "member_ids": ["design", "write"]}).json()["id"]

    def send(target, text):
        response = client.post(f"/api/v1/conversations/{target}/messages",
                               json={"client_message_id": text, "body": text})
        assert response.status_code == 202
        run = monitor.get("/groups").json()[0]
        assert run["query"] == text and run["state"] == "完成"
        events = monitor.get("/groups/" + run["id"]).json()
        assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
        assert {e["query_id"] for e in events} == {run["id"]}
        assert events[0]["request"]["id"] == response.json()["message_id"]
        return events

    events = send(group("controlled"), "先设计，再写文案")
    starts = [e for e in events if e["type"] == "turn_start"]
    assert [e["stage"] for e in starts] == ["controller", "member", "controller", "member", "summary"]
    assert any(m["text"] == "设计方案为 5" for m in starts[3]["request"]["history"])
    assert next(e for e in events if e["type"] == "tool_call")["returned_output"] == "5"
    assert events[-2]["response"]["text"] == "汇总完成"
    swarm = group("swarm")
    assert send(swarm, "@言言 请回复")[1]["response"]["order"] == ["write"]

    async def rank(query, members, settings=None):
        return [0.25, 0.75]

    monkeypatch.setattr("futurework.runtime.swarm_ranker._scores", rank)
    events = send(swarm, "各自发言")
    assert next(e for e in events if e["type"] == "swarm_rank")["response"]["scores"] == {
        "design": 0.25, "write": 0.75,
    }
    assert next(e for e in events if e["type"] == "group_route")["response"]["order"] == ["write", "design"]
    assert len(monitor.get("/groups").json()) == 3
    assert len(monitor.get("/runs").json()) == 8


def test_group_partial_and_total_failure(tmp_path, monkeypatch):
    from futurework.api.app import create_app
    from futurework.integrations.model_gateway.gateway import ModelGateway
    from futurework.integrations.model_gateway.types import ModelResult
    from tests.support import sample_home

    async def generate(self, request):
        if "你的名字是小绘" in request.messages[0]["content"]:
            raise ValueError("invalid member response")
        return ModelResult(text="完成")

    monkeypatch.setattr(ModelGateway, "generate", generate)
    home = sample_home(tmp_path / "home")
    app = create_app(home)
    client = TestClient(app)
    monitor = TestClient(create_monitor(home), base_url="http://localhost")
    group = client.post("/api/v1/groups", json={"name": "执行组", "mode": "swarm",
                        "member_ids": ["design", "write"]}).json()["id"]
    for text in ("两人回复", "@小绘"):
        client.post(f"/api/v1/conversations/{group}/messages", json={"client_message_id": text, "body": text})
    failed, partial = monitor.get("/groups").json()
    assert failed["state"] == "异常" and partial["state"] == "部分失败"
    events = monitor.get("/groups/" + partial["id"]).json()
    assert any(e["type"] == "model_error" and e["actor_id"] == "design" for e in events)
    assert events[-1]["response"] == {"completed": 1, "failed": 1}
