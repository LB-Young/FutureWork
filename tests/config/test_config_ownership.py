"""Guard configuration ownership, user edits, and private tool authorization."""

from pathlib import Path

import tomlkit

from futurework.config import load_config
from futurework.contexts.store import MemoryStore
from futurework.home import ensure_home
from futurework.runtime.prompts import build_system_prompt
from futurework.runtime.run_spec import AgentRun


def test_restart_preserves_explicit_grant_removals(tmp_path):
    home = ensure_home(tmp_path)
    assistant = home / "agents/assistant.toml"
    manager = home / "abilities/friends/skill_manager.toml"
    for path, tool in ((assistant, "manage_friend"), (manager, "provision_ability")):
        doc = tomlkit.parse(path.read_text())
        doc["tools"].remove(tool)
        if path == manager:
            doc["extensions"]["skills"].remove("mcp-install")
            doc["capabilities"]["tools.create"] = 0.5
        path.write_text(tomlkit.dumps(doc))
    expected = {path: path.read_bytes() for path in (assistant, manager)}
    ensure_home(home)
    ensure_home(home)
    assert {path: path.read_bytes() for path in expected} == expected


def test_configured_identity_and_private_instructions(tmp_path):
    home = ensure_home(tmp_path)
    path = home / "abilities/friends/skill_manager.toml"
    doc = tomlkit.parse(path.read_text())
    doc["name"] = "本机维护员"
    doc["instructions"]["private"] = "只在私聊显示这条指令"
    path.write_text(tomlkit.dumps(doc))
    config = load_config(ensure_home(home))
    manager = next(agent for agent in config["agents"]["seed"] if agent["id"] == "skill_manager")
    assert config["service_labels"]["provision_ability"] == "本机维护员 skill_manager"
    run = AgentRun.from_records(manager, [], config)
    prompt = build_system_prompt(
        config, run, MemoryStore(home, config["memory"]), directory=True, workflows=True
    )
    assert "你的名字是本机维护员" in prompt
    assert "只在私聊显示这条指令" in prompt


def test_editable_definition_cannot_claim_a_privileged_tool(tmp_path):
    home = ensure_home(tmp_path)
    path = home / "abilities/friends/image.toml"
    doc = tomlkit.parse(path.read_text())
    doc["private_tools"] = ["provision_ability"]
    doc["tools"].append("provision_ability")
    path.write_text(tomlkit.dumps(doc))
    config = load_config(home)
    assert "provision_ability" not in config["private_tools"].get("image", [])
    assert "provision_ability" not in config["permissions"]["available_tools"]
    from futurework.runtime.tool_dispatch import ToolRegistry
    from futurework.contexts.types import ScopeKey

    registry = ToolRegistry(
        "image", doc["tools"], config, scope=ScopeKey("agent", "image"), agent_service=object()
    )
    assert "provision_ability" not in registry.grants


def test_runtime_does_not_embed_builtin_identities_or_cloud_endpoints():
    root = Path(__file__).resolve().parents[2] / "src/futurework"
    literals = set()
    for path in (root / "abilities").glob("*/*.toml"):
        if path.parent.name in {"friends", "teams"}:
            name = tomlkit.parse(path.read_text())["name"]
            if not name.isascii():
                literals.add(name)
    models = tomlkit.parse((root / "defaults/models.toml").read_text())
    literals.update(
        item["base_url"] for item in models["providers"].values() if item["base_url"].startswith("https://")
    )
    for path in [*root.rglob("*.py"), root / "web/app.js", root / "web/index.html"]:
        text = path.read_text()
        assert not [value for value in literals if value in text], path
