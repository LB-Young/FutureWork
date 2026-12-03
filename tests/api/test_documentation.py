"""Ensure bundled user manuals and interactive API reference share the /docs entry."""

from fastapi.testclient import TestClient

from futurework.api.app import create_app


def test_documentation_has_manual_cookbook_and_api(tmp_path):
    client = TestClient(create_app(tmp_path / "home", include_web=False))

    manual = client.get("/docs")
    assert manual.status_code == 200
    assert "text/html" in manual.headers["content-type"]
    assert "完全使用本地模型" in manual.text
    assert 'id="完全使用本地模型"' in manual.text
    assert "关闭并重新启动服务" in manual.text
    assert "API 接口" in manual.text
    assert 'data-src="/docs/api"' in manual.text
    assert "{{DOC_CONTENT}}" not in manual.text

    cookbook = client.get("/docs/external-agents")
    assert cookbook.status_code == 200
    assert "外部 Agent 接入 FutureWork" in cookbook.text
    assert "execution.kind" in cookbook.text

    swagger = client.get("/docs/api")
    assert swagger.status_code == 200
    assert "Swagger UI" in swagger.text
    schema = client.get("/openapi.json").json()
    assert "/api/v1/conversations/{conversation_id}/messages" in schema["paths"]
    assert "/docs" not in schema["paths"]
