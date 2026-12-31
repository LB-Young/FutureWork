"""Check local model discovery, catalog display, persistence, and offline fallback."""

import httpx
import tomllib
from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.home import ensure_home
from futurework.integrations.model_gateway import local_discovery


def test_bootstrap_discovers_and_persists_local_models(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    original = httpx.AsyncClient

    def respond(request):
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools"],
                                              "model_info": {"qwen3.context_length": 8192}})
        if path == "/api/v1/models":
            return httpx.Response(200, json={"models": [{"type": "llm", "key": "local/phi",
                "capabilities": {"trained_for_tool_use": True}, "max_context_length": 131072,
                "loaded_instances": []}]})
        raise AssertionError(path)

    monkeypatch.setattr(local_discovery.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    with TestClient(create_app(home)) as client:
        first = client.get("/api/v1/bootstrap").json()
        labels = first["model_labels"]
        assert "Ollama · qwen3:8b" in labels.values()
        assert "LM Studio · local/phi" in labels.values()
        for alias in first["models"]:
            if alias.endswith("_auto"):
                raise AssertionError("generated aliases need stable hashes")
        assert first["local_model_discovery"]["ollama"] == "已发现 1 个模型"
    saved = (home / "models.toml").read_text()
    assert 'remote_id = "qwen3:8b"' in saved
    assert 'remote_id = "local/phi"' in saved
    assert "context_window = 131072" in saved

    with TestClient(create_app(home)) as client:
        second = client.get("/api/v1/bootstrap").json()
        assert first["models"] == second["models"]
        assert second["model_labels"] == labels
        page = client.get("/").text
        assert "app.js?v=" in page
        assert 'id="settingsButton"' in page
        assert 'id="settingsPage"' in page
        assert 'class="brand-mark" role="img" aria-label="FutureWork"' in page
        assert 'id="brandHome"' not in page
        assert 'id="sidebar" data-view="assistant"' in page
        assert 'class="rail-label">好友</span>' in page
        assert 'class="rail-label">群聊</span>' in page


def test_local_servers_offline_do_not_break_bootstrap(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    original = httpx.AsyncClient

    def fail(request):
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(local_discovery.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(fail), **kwargs))
    with TestClient(create_app(home)) as client:
        payload = client.get("/api/v1/bootstrap").json()
        assert "default_fast" in payload["models"]
        assert payload["local_model_discovery"]["ollama"] == "Ollama 服务不可连接"


def test_deleted_discovered_model_and_provider_stay_deleted(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    original = httpx.AsyncClient

    def respond(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "temporary:1b"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["tools"]})
        if request.url.path == "/api/v1/models":
            return httpx.Response(200, json={"models": []})
        raise AssertionError(request.url.path)

    monkeypatch.setattr(local_discovery.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    with TestClient(create_app(home)) as client:
        models = client.get("/api/v1/models/config").json()["models"]
        discovered = next(item for item in models if item["remote_id"] == "temporary:1b")
        alias, provider = discovered["alias"], discovered["provider"]
        assert not discovered["used_by"]
        assert client.delete(f"/api/v1/models/aliases/{alias}").status_code == 200
        assert client.delete(f"/api/v1/models/providers/{provider}").status_code == 200

    with (home / "models.toml").open("rb") as source:
        saved = tomllib.load(source)
    assert alias in saved["discovery"]["excluded_aliases"]
    assert provider in saved["discovery"]["excluded_providers"]
    with TestClient(create_app(home)) as client:
        assert alias not in client.get("/api/v1/bootstrap").json()["models"]
        catalog = client.get("/api/v1/models/config").json()
        assert provider not in [item["id"] for item in catalog["providers"]]


def test_rescan_decision_models_and_upgrade_existing_alias(tmp_path, monkeypatch):
    home = ensure_home(tmp_path / "home")
    original = httpx.AsyncClient
    fresh = False

    def respond(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "unknown-router"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["decision"] if fresh else []})
        assert request.url.path == "/api/v1/models"
        return httpx.Response(200, json={"models": [
            {"type": "llm", "key": "test-vl", "capabilities": {"vision": True}},
            {"type": "decision", "key": "vendor/choice"},
        ] if fresh else []})

    monkeypatch.setattr(local_discovery.httpx, "AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    with TestClient(create_app(home)) as client:
        client.get("/api/v1/models/config")
        fresh = True
        catalog = client.get("/api/v1/models/config?rescan=true").json()
        by_id = {m["remote_id"]: m for m in catalog["models"]}
        assert by_id["test-vl"]["model_type"] == "vision"
        for name in ("unknown-router", "vendor/choice"):
            model = by_id[name]
            assert model["model_type"] == "decision"
            assert model["alias"] not in client.get("/api/v1/bootstrap").json()["models"]
    saved = tomllib.loads((home / "models.toml").read_text())
    assert saved["models"][by_id["unknown-router"]["alias"]]["model_type"] == "decision"
