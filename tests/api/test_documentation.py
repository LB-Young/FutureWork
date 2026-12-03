"""Ensure bundled user manuals and interactive API reference share the /docs entry."""

import json

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.config import WEB_DIRECTORY


def test_documentation_has_manual_cookbook_and_api(tmp_path):
    client = TestClient(create_app(tmp_path / "home", include_web=False))

    manual = client.get("/docs")
    assert manual.status_code == 200
    assert "text/html" in manual.headers["content-type"]
    assert "项目概览" in manual.text
    assert "开始使用" in manual.text
    assert "模型接入" in manual.text
    assert "/docs/guide/quickstart" in manual.text
    assert "API 接口" in manual.text
    assert 'data-src="/docs/api"' in manual.text
    assert "{{DOC_CONTENT}}" not in manual.text

    quickstart = client.get("/docs/guide/quickstart")
    assert quickstart.status_code == 200
    assert "DEEPSEEK_API_KEY" in quickstart.text
    assert "查看结果与处理问题" in quickstart.text
    assert 'class="nav-page active" href="/docs/guide/quickstart"' in quickstart.text

    local = client.get("/docs/guide/ollama")
    assert local.status_code == 200
    assert "qwen3:8b" in local.text

    cookbook = client.get("/docs/guide/external-agent-cookbook")
    assert cookbook.status_code == 200
    assert "外部 Agent 接入 FutureWork" in cookbook.text
    assert "execution.kind" in cookbook.text
    assert client.get("/docs/external-agents", follow_redirects=False).status_code == 307
    assert client.get("/docs/guide/unknown").status_code == 404

    sections = json.loads(WEB_DIRECTORY.joinpath("docs-nav.json").read_text(encoding="utf-8"))["sections"]
    slugs = [page["slug"] for section in sections for page in section["pages"]]
    assert len(slugs) == len(set(slugs))
    for slug in slugs:
        page = client.get(f"/docs/guide/{slug}")
        assert page.status_code == 200, slug
        assert "{{DOC_CONTENT}}" not in page.text

    swagger = client.get("/docs/api")
    assert swagger.status_code == 200
    assert "Swagger UI" in swagger.text
    schema = client.get("/openapi.json").json()
    assert "/api/v1/conversations/{conversation_id}/messages" in schema["paths"]
    assert "/docs" not in schema["paths"]
