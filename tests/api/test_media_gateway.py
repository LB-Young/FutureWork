"""Exercise real media request protocols with deterministic provider responses."""

import asyncio
import base64

import httpx
import pytest

from futurework.config import load_config
from futurework.home import ensure_home
from futurework.integrations.model_gateway.media import MediaGateway
from futurework.integrations.model_gateway.vision import VisionGateway
from futurework.integrations.model_gateway.credentials import api_key
from futurework.api.app import create_app
from fastapi.testclient import TestClient


def test_dashscope_media_polling(tmp_path, monkeypatch):
    """The generated task ID must be polled and the final URL returned."""
    config = load_config(ensure_home(tmp_path))
    config["media"]["poll_interval_seconds"] = 0.001
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-only")
    calls = []
    def respond(request):
        calls.append(request)
        if request.method == "POST":
            assert request.headers["X-DashScope-Async"] == "enable"
            return httpx.Response(200, json={"output": {"task_id": "task-1", "task_status": "PENDING"}})
        return httpx.Response(200, json={"output": {"task_status": "SUCCEEDED", "results": [{"url": "https://example.com/image.png"}]}})
    result = asyncio.run(MediaGateway(config, httpx.MockTransport(respond)).generate("image_generation", "一只猫"))
    assert result == {"status": "SUCCEEDED", "task_id": "task-1", "urls": ["https://example.com/image.png"], "saved_paths": [], "artifact_urls": []}
    assert [item.method for item in calls] == ["POST", "GET"]


def test_openrouter_base64_image(tmp_path, monkeypatch):
    """OpenRouter base64 responses must yield a user-owned media file."""
    config = load_config(ensure_home(tmp_path))
    config["media"]["aliases"]["image_generation"] = "openrouter_image"
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only")
    content = b"\x89PNG\r\n\x1a\n"
    def respond(request):
        assert request.url.path.endswith("/images")
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(content).decode()}]})
    result = asyncio.run(MediaGateway(config, httpx.MockTransport(respond)).generate("image_generation", "一只猫"))
    assert result["urls"] == []
    assert len(result["saved_paths"]) == 1
    assert result["artifact_urls"][0].startswith("/api/v1/artifacts/media/")
    assert __import__("pathlib").Path(result["saved_paths"][0]).read_bytes() == content


def test_vision_workspace_boundary(tmp_path):
    """Visual models may read image files only from the user workspace."""
    config = load_config(ensure_home(tmp_path))
    image = tmp_path / "workspace" / "picture.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    gateway = VisionGateway(config)
    assert gateway._image_url("picture.png").startswith("data:image/png;base64,")
    with pytest.raises(ValueError):
        gateway._image_url("../models.toml")


def test_upload_image_for_vision(tmp_path):
    """The browser attachment endpoint stores a path the vision tool can read."""
    app = create_app(tmp_path)
    image = b"\x89PNG\r\n\x1a\n"
    with TestClient(app) as client:
        response = client.post("/api/v1/images", json={"filename": "example.png", "media_type": "image/png",
                                                      "data_base64": base64.b64encode(image).decode()})
        assert response.status_code == 201
        relative = response.json()["path"]
        assert (tmp_path / "workspace" / relative).read_bytes() == image
        uploaded_name = relative.rsplit("/", 1)[-1]
        preview = client.get(f"/api/v1/artifacts/uploads/{uploaded_name}")
        assert preview.content == image
        assert preview.headers["content-type"].startswith("image/png")
        assert preview.headers["x-content-type-options"] == "nosniff"
        assert client.get("/api/v1/artifacts/uploads/notes.txt").status_code == 404
        assert client.get("/api/v1/artifacts/uploads/missing.png").status_code == 404
        assert client.post("/api/v1/images", json={"filename": "bad", "media_type": "text/plain", "data_base64": "YQ=="}).status_code == 422
        generated = tmp_path / "data" / "media" / "result.png"
        generated.parent.mkdir(parents=True)
        generated.write_bytes(image)
        assert client.get("/api/v1/artifacts/media/result.png").content == image
        assert client.get("/api/v1/artifacts/media/missing.png").status_code == 404


def test_bamboo_credential_reference(tmp_path, monkeypatch):
    """The named local key is resolved at runtime and environment wins."""
    root = tmp_path / ".bamboo" / "configs"
    root.mkdir(parents=True)
    (root / "models.yaml").write_text("models:\n  named-model:\n    api_key: test-local-key\n", encoding="utf-8")
    monkeypatch.setattr("futurework.integrations.model_gateway.credentials.Path.home", lambda: tmp_path)
    provider = {"api_key_env": "FUTUREWORK_TEST_KEY", "bamboo_model": "named-model"}
    assert api_key(provider) == "test-local-key"
    monkeypatch.setenv("FUTUREWORK_TEST_KEY", "test-env-key")
    assert api_key(provider) == "test-env-key"
    (root / "models.yaml").write_text('models:\n  named-model:\n    api_key: "${BAMBOO_TEST_KEY}"\n', encoding="utf-8")
    assert api_key({"bamboo_model": "named-model"}) == ""
    monkeypatch.setenv("BAMBOO_TEST_KEY", "resolved-key")
    assert api_key({"bamboo_model": "named-model"}) == "resolved-key"
    monkeypatch.delenv("BAMBOO_TEST_KEY")
    (tmp_path / ".bamboo" / ".env").write_text("BAMBOO_TEST_KEY=local-env-key\n", encoding="utf-8")
    assert api_key({"bamboo_model": "named-model"}) == "local-env-key"


@pytest.fixture
def zhongkey(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path))
    config["media"]["poll_interval_seconds"] = 0.001
    monkeypatch.setenv("ZHONGKEY_API_KEY", "test-main")
    return config


@pytest.mark.parametrize("edit", [False, True])
def test_zhongkey_image(zhongkey, tmp_path, edit):
    import json
    kind = "image_edit" if edit else "image_generation"
    zhongkey["media"]["aliases"][kind] = "zhongkey_image_edit" if edit else "zhongkey_gpt_image_2"
    (tmp_path / "workspace" / "cat.png").write_bytes(b"test-image")

    def respond(request):
        assert request.headers["authorization"] == "Bearer test-main"
        if edit:
            assert request.url.path == "/v1/images/edits"
            assert b'test-image' in request.content and b'filename="cat.png"' in request.content
        else:
            assert request.url.path == "/v1/images/generations"
            assert json.loads(request.content) == {"model": "gpt-image-2", "prompt": "cat"}
        return httpx.Response(200, json={"data": [{"url": "https://example.org/cat.png"}]})

    gateway = MediaGateway(zhongkey, httpx.MockTransport(respond))
    result = asyncio.run(gateway.generate(kind, "cat", "cat.png" if edit else ""))
    assert result["urls"] == ["https://example.org/cat.png"]


@pytest.mark.parametrize("alias,role", [("seedance_2_mini", "reference_image"), ("happywan", "reference_image"),
                                       ("kling_4_5_preview", "first_frame")])
def test_zhongkey_video(zhongkey, monkeypatch, alias, role):
    import json
    zhongkey["media"]["aliases"]["video_generation"] = "zhongkey_" + alias
    monkeypatch.setenv("ZHONGKEY_" + alias.split("_")[0].upper() + "_API_KEY", "test-group")
    source = "https://example.org/ref.jpg"
    endpoint = "/api/v3/contents/generations/tasks"
    statuses = iter(["running", "succeeded"])

    def respond(request):
        assert request.headers["authorization"] == "Bearer test-group"
        if request.method == "POST":
            assert request.url.path == endpoint
            payload = json.loads(request.content)
            assert payload["content"] == [{"type": "text", "text": "cat"},
                                          {"type": "image_url", "role": role, "image_url": {"url": source}}]
            assert payload["duration"] == 5
            return httpx.Response(200, json={"id": "task_1"})
        assert request.url.path == endpoint + "/task_1"
        return httpx.Response(200, json={"status": next(statuses), "content": {"video_url": "https://example.org/v.mp4"}})

    gateway = MediaGateway(zhongkey, httpx.MockTransport(respond))
    result = asyncio.run(gateway.generate("video_generation", "cat", source))
    assert result["urls"] == ["https://example.org/v.mp4"]
    with pytest.raises(ValueError, match="HTTPS"):
        asyncio.run(gateway.generate("video_generation", "cat", "uploads/local.png"))


def test_zhongkey_wan_download(zhongkey, tmp_path):
    zhongkey["media"]["aliases"]["video_generation"] = "zhongkey_wan3"
    content = b"\x00\x00\x00\x18ftypisom"

    def respond(request):
        if request.method == "POST":
            assert request.url.path == "/v1/videos"
            assert b"wan3.0-video" in request.content
            return httpx.Response(200, json={"id": "video_1"})
        if request.url.path == "/v1/videos/video_1":
            return httpx.Response(200, json={"status": "completed"})
        assert request.url.path == "/v1/videos/video_1/content"
        return httpx.Response(200, content=content)

    gateway = MediaGateway(zhongkey, httpx.MockTransport(respond))
    result = asyncio.run(gateway.generate("video_generation", "cat"))
    assert (tmp_path / "data/media" / result["artifact_urls"][0].split("/")[-1]).read_bytes() == content


def test_zhongkey_video_failure_and_timeout(zhongkey):
    zhongkey["media"]["aliases"]["video_generation"] = "zhongkey_seedance_2"
    def respond(request):
        return httpx.Response(200, json={"id": "task_2"} if request.method == "POST" else {"status": "failed"})

    gateway = MediaGateway(zhongkey, httpx.MockTransport(respond))
    with pytest.raises(RuntimeError, match="task_2"):
        asyncio.run(gateway.generate("video_generation", "cat"))
    zhongkey["media"]["task_timeout_seconds"] = 0
    result = asyncio.run(gateway.generate("video_generation", "cat"))
    assert result["status"] == "PENDING" and result["task_id"] == "task_2"


@pytest.mark.parametrize("kind,path", [("image_generation", "/images/generations"), ("video_generation", "/videos")])
def test_standard_media_needs_no_extra_protocol(tmp_path, monkeypatch, kind, path):
    config = load_config(ensure_home(tmp_path))
    config["models"]["providers"]["example"] = {
        "adapter": "openai_chat", "api_key_env": "EXAMPLE_API_KEY", "base_url": "https://example.org/proxy/v1",
    }
    config["models"]["models"]["custom"] = {"model_type": kind, "provider": "example", "remote_id": "custom-id"}
    config["media"]["aliases"][kind] = "custom"
    monkeypatch.setenv("EXAMPLE_API_KEY", "test-only")

    def respond(request):
        assert str(request.url) == "https://example.org/proxy/v1" + path
        assert request.headers["authorization"] == "Bearer test-only"
        assert b"custom-id" in request.content
        return httpx.Response(200, json={"id": "video_1", "status": "completed",
                                         "data": [{"url": "https://example.org/result"}]})

    result = asyncio.run(MediaGateway(config, httpx.MockTransport(respond)).generate(kind, "cat"))
    assert result["urls"] == ["https://example.org/result"]


def test_content_tasks_role_and_endpoint_follow_config(zhongkey, monkeypatch):
    import json

    zhongkey["media"]["aliases"]["video_generation"] = "zhongkey_seedance_2"
    model = zhongkey["models"]["models"]["zhongkey_seedance_2"]
    model["remote_id"] = "custom-id"
    model["extra_body"].update(endpoint="/custom/tasks", image_role="first_frame")
    zhongkey["models"]["providers"]["zhongkey"]["base_url"] = "https://example.org/v1"
    monkeypatch.setenv("ZHONGKEY_SEEDANCE_API_KEY", "must-not-be-forwarded")

    def respond(request):
        assert request.headers["authorization"] == "Bearer test-main"
        assert str(request.url) == "https://example.org/custom/tasks"
        assert json.loads(request.content)["content"][1]["role"] == "first_frame"
        return httpx.Response(200, json={"id": "v", "status": "succeeded",
                                         "content": {"video_url": "https://example.org/v.mp4"}})

    gateway = MediaGateway(zhongkey, httpx.MockTransport(respond))
    result = asyncio.run(gateway.generate("video_generation", "cat", "https://example.org/ref.jpg"))
    assert result["urls"] == ["https://example.org/v.mp4"]
