"""Verify browser model settings APIs persist safe values and update live state."""

import tomllib

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.home import ensure_home


def test_model_settings_create_provider_model_and_default(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    with TestClient(create_app(home)) as client:
        provider = {"id": "my_local", "adapter": "openai_chat", "base_url": "http://127.0.0.1:17777/v1"}
        assert client.put("/api/v1/models/providers", json=provider).status_code == 200
        model = {"alias": "my_model", "provider": "my_local", "remote_id": "qwen3:8b",
                 "context_window": 8192, "max_output_tokens": 1000, "supports_tools": True, "model_type": "text"}
        assert client.put("/api/v1/models/aliases", json=model).status_code == 200
        catalog = client.get("/api/v1/models/config").json()
        assert catalog["default_output_tokens"] == 8192
        assert next(m for m in catalog["models"] if m["alias"] == "my_model")["configured_output_tokens"] == 1000
        inherited = client.put("/api/v1/models/aliases", json={**model, "max_output_tokens": None})
        assert inherited.status_code == 200
        entry = next(m for m in inherited.json()["models"] if m["alias"] == "my_model")
        assert entry["configured_output_tokens"] is None
        assert entry["max_output_tokens"] == 4096
        assert "my_model" in client.get("/api/v1/bootstrap").json()["models"]
        assert client.put("/api/v1/models/default", json={"alias": "my_model"}).status_code == 200
        assert client.get("/api/v1/models/config").json()["default_model"] == "my_model"
    with (home / "models.toml").open("rb") as source:
        saved = tomllib.load(source)
    assert saved["providers"]["my_local"]["base_url"] == provider["base_url"]
    assert saved["models"]["my_model"]["remote_id"] == "qwen3:8b"
    assert "max_output_tokens" not in saved["models"]["my_model"]
    with (home / "app.toml").open("rb") as source:
        assert tomllib.load(source)["model"]["default_model"] == "my_model"
    with TestClient(create_app(home)) as client:
        assert "my_model" in client.get("/api/v1/bootstrap").json()["models"]


def test_model_key_requires_explicit_confirmation_and_never_echoes(tmp_path):
    home = ensure_home(tmp_path / "home")
    payload = {"id": "my_cloud", "adapter": "openai_chat", "base_url": "https://example.com/v1",
               "api_key": "secret-for-test"}
    with TestClient(create_app(home)) as client:
        refused = client.put("/api/v1/models/providers", json=payload)
        assert refused.status_code == 409
        assert "my_cloud" not in (home / "models.toml").read_text()
        approved = client.put("/api/v1/models/providers", json={**payload, "approve_key_change": True})
        assert approved.status_code == 200
        assert "secret-for-test" not in approved.text
        catalog = client.get("/api/v1/models/config").json()
        assert "secret-for-test" not in str(catalog)
        assert next(item for item in catalog["providers"] if item["id"] == "my_cloud")["has_key"]
    assert "secret-for-test" in (home / ".env").read_text()
    assert "secret-for-test" not in (home / "models.toml").read_text()


def test_only_unused_models_and_empty_providers_can_be_deleted(tmp_path):
    home = ensure_home(tmp_path / "home")
    provider = {"id": "temporary_local", "adapter": "openai_chat", "base_url": "http://127.0.0.1:17777/v1"}
    model = {"alias": "temporary_model", "provider": "temporary_local", "remote_id": "qwen3:8b",
             "context_window": 8192, "max_output_tokens": 1000, "supports_tools": True, "model_type": "text"}
    with TestClient(create_app(home)) as client:
        assert client.put("/api/v1/models/providers", json=provider).status_code == 200
        assert client.put("/api/v1/models/aliases", json=model).status_code == 200
        assert client.delete("/api/v1/models/providers/temporary_local").status_code == 409
        assert client.delete("/api/v1/models/aliases/default_fast").status_code == 409
        assert client.delete("/api/v1/models/aliases/aliyun_wanx_t2i").status_code == 409
        created = client.post("/api/v1/agents", json={"name": "临时分析师", "role": "分析测试数据", "model": "temporary_model"})
        assert created.status_code == 201
        refused = client.delete("/api/v1/models/aliases/temporary_model")
        assert refused.status_code == 409
        assert "临时分析师" in refused.json()["detail"]
        catalog = client.get("/api/v1/models/config").json()
        used = next(item for item in catalog["models"] if item["alias"] == "temporary_model")
        assert "临时分析师" in used["used_by"]
        assert "temporary_model" in (home / "models.toml").read_text()

    second_home = ensure_home(tmp_path / "separate")
    with TestClient(create_app(second_home)) as client:
        assert client.put("/api/v1/models/providers", json=provider).status_code == 200
        assert client.put("/api/v1/models/aliases", json=model).status_code == 200
        assert client.delete("/api/v1/models/aliases/temporary_model").status_code == 200
        assert client.delete("/api/v1/models/providers/temporary_local").status_code == 200
        assert "temporary_model" not in client.get("/api/v1/bootstrap").json()["models"]
    with (second_home / "models.toml").open("rb") as source:
        saved = tomllib.load(source)
    assert "temporary_model" not in saved["models"]
    assert "temporary_local" not in saved["providers"]


def test_jev_live_settings_and_restart(tmp_path, monkeypatch):
    from uuid import uuid4
    from tests.support import sample_home
    from futurework.integrations.model_gateway import jev

    home = sample_home(tmp_path / "home")
    selected = {"model": "test-decision", "url": "http://127.0.0.1:1234/v1/systemone"}
    calls = []

    async def decide(**kwargs):
        calls.append(kwargs)
        return {"research": 0.1, "design": 0.2, "write": 0.7}

    async def reply(self, history, scope):
        return self.id

    monkeypatch.setattr(jev, "choice_probabilities", decide)
    monkeypatch.setattr("futurework.runtime.agent.Agent.run", reply)
    monkeypatch.setenv("FUTUREWORK_SWARM_EMBED_URL", "http://localhost:9999")
    with TestClient(create_app(home)) as client:
        for invalid in [{"model": " "}, {"url": "https://example.com/v1/systemone"}]:
            assert client.put("/api/v1/models/jev", json=selected | invalid).status_code == 422
        saved = client.put("/api/v1/models/jev", json=selected).json()
        assert saved["jev"] == selected and not saved["embedding_active"]
        path = "/api/v1/conversations/ideas/messages"
        assert client.post(path, json={"body": "写文案", "client_message_id": str(uuid4())}).status_code == 202
        assert client.get(path).json()[1]["text"] == "write"
        assert calls[0]["model"] == selected["model"] and calls[0]["url"] == selected["url"]
    with TestClient(create_app(home)) as client:
        assert client.get("/api/v1/models/config").json()["jev"] == selected
