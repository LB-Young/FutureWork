"""Exercise three-source discovery and Skill installation without network access."""

import asyncio
import io
import json
import zipfile

import pytest

from futurework.extension_system.skill_tools import SKILL_TOOLS
from futurework.config import load_config
from futurework.home import ensure_home
from futurework.runtime.tool_dispatch import SCHEMAS


class Response:
    """Small HTTP response fixture for marketplace API contracts."""

    def __init__(self, body):
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.text = self.content.decode(errors="replace")

    def json(self):
        return json.loads(self.content)


def test_find_compares_three_sources_and_reports_partial_errors(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))

    async def get(client, url, config, *, params=None, headers=None):
        if "skills.sh" in url:
            return Response({"skills": [{"id": "acme/skills/python-review", "name": "python-review",
                                         "description": "Review Python code", "installs": 10}]})
        if "skillsmp" in url:
            return Response({"data": {"skills": [{"name": "python-review", "description": "Review Python code",
                    "githubUrl": "https://github.com/acme/skills/tree/main/skills/python-review"}]}})
        return Response({"results": [{"slug": "python-review", "displayName": "Python review",
                                      "summary": "Review Python code"}]})

    import importlib.util
    spec = importlib.util.spec_from_file_location("test_skill_finder", str(SKILL_TOOLS["skill_find"]["path"]))
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    monkeypatch.setattr(handler, "_get", get)
    result = json.loads(asyncio.run(handler.find({"query": "python review"}, config)))
    assert {item["source"] for item in result["candidates"]} == set(handler.SOURCES)
    assert result["recommended"] in result["candidates"]
    assert result["source_errors"] == {}

    async def partial(client, url, config, *, params=None, headers=None):
        if "skillsmp" in url:
            raise ValueError("site unavailable")
        return await get(client, url, config, params=params, headers=headers)

    monkeypatch.setattr(handler, "_get", partial)
    result = json.loads(asyncio.run(handler.find({"query": "python review"}, config)))
    assert result["source_errors"] == {"skillsmp": "ValueError"}
    assert len(result["candidates"]) == 2


def test_clawhub_install_is_bounded_and_never_overwrites(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("SKILL.md", "---\nname: python-review\ndescription: Review Python\n---\n\nCheck code.\n")
        output.writestr("scripts/check.py", "print('not run')\n")

    async def get(client, url, config, *, params=None, headers=None):
        if url.endswith("/download"):
            return Response(archive.getvalue())
        return Response({"latestVersion": {"version": "1.0.0"}, "owner": {"handle": "acme"}})

    import importlib.util
    spec = importlib.util.spec_from_file_location("test_skill_install", str(SKILL_TOOLS["skill_install"]["path"]))
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    monkeypatch.setattr(handler, "_get", get)
    args = {"source": "clawhub", "identifier": "python-review"}
    result = json.loads(asyncio.run(handler.install(args, config)))
    assert result["enabled_for_agents"] is False
    assert (tmp_path / "home/abilities/skills/python-review/scripts/check.py").is_file()
    with pytest.raises(FileExistsError):
        asyncio.run(handler.install(args, config))
    assert "skill_install" in SCHEMAS
    assert "skill_install" in config["tool_execution"]["require_approval_for"]


def test_skill_tool_scripts_are_owned_by_their_packages():
    assert {"skill_find", "skill_install", "skill_create"}.issubset(SKILL_TOOLS)
    for name in ("skill_find", "skill_install", "skill_create"):
        declaration = SKILL_TOOLS[name]
        assert declaration["path"].parent.name == "scripts"
        assert declaration["path"].parent.parent.name == declaration["skill"]
