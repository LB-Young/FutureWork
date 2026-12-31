"""Check MCP Registry discovery, approval, installation and rollback without network access."""

import asyncio
import importlib.util
import json
import tomllib

import pytest

from futurework.config import load_config
from futurework.extension_system.skill_tools import SKILL_TOOLS
from futurework.home import ensure_home


def _script(name):
    spec = importlib.util.spec_from_file_location("test_" + name, str(SKILL_TOOLS[name]["path"]))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _package():
    return {"registryType": "npm", "identifier": "@example/mcp-clock", "version": "1.2.3",
            "transport": {"type": "stdio"},
            "environmentVariables": [{"name": "CLOCK_TOKEN", "isRequired": True}],
            "packageArguments": []}


def test_search_filters_unusable_transports_and_reports_requirements(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))
    finder = _script("mcp_find")

    async def registry(client, config, query, limit):
        return {"servers": [{"server": {"name": "Clock", "description": "Clock MCP",
                              "packages": [_package(), {**_package(), "transport": {"type": "streamable-http"}}]}}]}

    monkeypatch.setattr(finder, "_registry", registry)
    result = json.loads(asyncio.run(finder.find({"query": "clock"}, config)))
    assert len(result["candidates"]) == 1
    assert result["recommended"]["required_env"] == ["CLOCK_TOKEN"]


def test_install_waits_for_env_and_does_not_grant_friend(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))
    installer = _script("mcp_install")

    async def lookup(identifier, version, config):
        return _package()

    monkeypatch.setattr(installer, "_lookup", lookup)
    monkeypatch.delenv("CLOCK_TOKEN", raising=False)
    result = json.loads(asyncio.run(installer.install({"identifier": "@example/mcp-clock", "version": "1.2.3"}, config)))
    assert not result["verified"] and result["missing_env"] == ["CLOCK_TOKEN"]
    assert result["enabled_for_agents"] is False
    with open(result["path"], "rb") as source:
        manifest = tomllib.load(source)
    assert manifest["args"] == ["--yes", "@example/mcp-clock@1.2.3"]
    assert "CLOCK_TOKEN=" in (tmp_path / "home/.env").read_text()
    assert result["id"] not in config["agent_extensions"]["skill_manager"].get("mcp", [])
    assert result["path"] in [str(config["home"] / item) for item in config["installed_extensions"]["mcp"]]
    restarted = load_config(ensure_home(tmp_path / "home"))
    assert any(item.endswith("/mcp-mcp-clock/manifest.toml") for item in restarted["installed_extensions"]["mcp"])
    with pytest.raises(FileExistsError):
        asyncio.run(installer.install({"identifier": "@example/mcp-clock", "version": "1.2.3"}, config))
    assert "mcp_install" in config["tool_execution"]["require_approval_for"]


def test_install_rolls_back_when_stdio_validation_fails(tmp_path, monkeypatch):
    config = load_config(ensure_home(tmp_path / "home"))
    installer = _script("mcp_install")

    async def lookup(identifier, version, config):
        return {**_package(), "environmentVariables": []}

    async def fail(self, server_id):
        raise RuntimeError("cannot connect")

    monkeypatch.setattr(installer, "_lookup", lookup)
    monkeypatch.setattr(installer.MCPClient, "list_tools", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(installer.install({"identifier": "@example/mcp-clock", "version": "1.2.3"}, config))
    assert not (tmp_path / "home/abilities/mcp/mcp-mcp-clock").exists()
    assert config["installed_extensions"]["mcp"] == []


def test_existing_skill_manager_receives_mcp_skills_without_losing_other_edits(tmp_path):
    home = ensure_home(tmp_path / "home")
    path = home / "abilities/friends/skill_manager.toml"
    text = path.read_text().replace("schema_version = 2", "schema_version = 1").replace('"skill-creator", "mcp-finder", "mcp-install"', '"skill-creator"')
    text = text.replace('personality = "审慎、清楚，比较候选后说明选择依据和依赖风险。"',
                        'personality = "用户自定义"')
    path.write_text(text)
    ensure_home(home)
    updated = path.read_text()
    assert '"mcp-finder", "mcp-install"' in updated
    assert 'personality = "用户自定义"' in updated
