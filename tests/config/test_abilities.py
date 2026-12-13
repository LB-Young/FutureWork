"""Verify minimal defaults, Skill creation, user profile, plans, and schedules."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from importlib.resources import files

from futurework.abilities.tools.schedule import ScheduleStore
from futurework.config import load_config
from futurework.contexts.types import ScopeKey
from futurework.contexts.store import MemoryStore
from futurework.home import ensure_home
import futurework.home as home_module
from futurework.runtime.tool_dispatch import ToolRegistry
from futurework.runtime.agent_executor import AgentRuntime
from futurework.runtime.run_spec import AgentRun
from futurework.integrations.model_gateway.types import ModelResult
from futurework.algorithm import TaskPlanner
from futurework.api.app import create_app
from fastapi.testclient import TestClient
from futurework.runtime.tool_dispatch import SCHEMAS


def test_new_home_installs_multimedia_and_user_ability_directories(tmp_path):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    assert {item["id"] for item in config["agents"]["seed"]} == {"image", "video", "codex", "openclaw", "claude_code", "skill_manager", "agent_connector"}
    assert {path.stem for path in (home / "agents").glob("*.toml")} == {"assistant"}
    assert {path.stem for path in (home / "abilities" / "friends").glob("*.toml")} == {"image", "video", "codex", "openclaw", "claude_code", "skill_manager", "agent_connector"}
    assert {path.stem for path in (home / "abilities" / "teams").glob("*.toml")} == {"multimedia"}
    assert not (home / "teams").exists()
    bootstrap = TestClient(create_app(home)).get("/api/v1/bootstrap").json()
    assert {agent["name"] for agent in bootstrap["agents"]} == {"图像工程师", "视频工程师", "Codex", "OpenClaw", "Claude Code", "能力拓展工程师", "Agent 集成工程师"}
    assert [group["name"] for group in bootstrap["groups"]] == ["媒体群"]
    skill_root = files("futurework").joinpath("abilities", "skills")
    assert {path.name for path in skill_root.iterdir() if path.joinpath("SKILL.md").is_file()} == {"skill-creator", "dynamic_plan", "skill-finder", "skill-install", "mcp-finder", "mcp-install", "external-agent-discovery", "external-agent-connect"}
    assert (home / "user.md").read_text(encoding="utf-8") == ""
    for name in ("tools", "skills", "mcp", "workflows", "friends", "teams"):
        assert (home / "abilities" / name).is_dir()
    assert config["agent_extensions"]["assistant"]["skills"] == ["dynamic_plan"]
    assert set(config["agent_extensions"]["skill_manager"]["skills"]) == {"skill-creator", "skill-finder", "skill-install", "mcp-finder", "mcp-install"}
    manager = next(item for item in config["agents"]["seed"] if item["id"] == "skill_manager")
    assert manager["tools"] == ["load_skill", "provision_ability"]
    assert {"skill_create", "skill_find", "skill_install", "mcp_find", "mcp_install"}.issubset(
        AgentRun.from_records(manager, [], config).tools)
    agents = [{**item, "status": "active"} for item in config["agents"]["seed"]]
    assert any(item.agent_id == "image" for item in TaskPlanner(config).assign_steps("生成图片", agents))
    assert any(item.agent_id == "video" for item in TaskPlanner(config).assign_steps("生成视频", agents))


def test_existing_assistant_gets_creation_tools_without_losing_grants(tmp_path):
    home = ensure_home(tmp_path / "home")
    path = home / "agents" / "assistant.toml"
    source = path.read_text(encoding="utf-8")
    path.write_text(source.replace('"manage_friend", "manage_team", ', ''), encoding="utf-8")
    ensure_home(home)
    config = load_config(home)
    assert {"delegate_task", "manage_friend", "manage_team", "calculator"}.issubset(
        set(config["assistant"]["tools"]))
    assert "provision_ability" not in config["assistant"]["tools"]


def test_existing_job_profiles_are_renamed_without_replacing_custom_notes(tmp_path):
    home = ensure_home(tmp_path / "home")
    for agent_id, current_name, previous_name in (("image", "图像工程师", "小T"),
                                                   ("video", "视频工程师", "小V")):
        definition = home / "abilities/friends" / f"{agent_id}.toml"
        definition.write_text(definition.read_text().replace(f'name = "{current_name}"', f'name = "{previous_name}"'))
        identity = home / "memory/agents" / agent_id / "profile.md"
        identity.write_text(identity.read_text().replace(f"# {current_name}", f"# {previous_name}") +
                            "\n用户自定义补充。\n")
    planner = home / "app.toml"
    planner.write_text(planner.read_text().replace('agent_name = "图像工程师"', 'agent_name = "小T"')
                       .replace('agent_name = "视频工程师"', 'agent_name = "小V"'))
    manager_file = home / "abilities/friends/skill_manager.toml"
    manager_file.write_text(manager_file.read_text().replace('name = "能力拓展工程师"', 'name = "小技"')
                            .replace('"load_skill", "provision_ability"', '"load_skill"'))
    connector_file = home / "abilities/friends/agent_connector.toml"
    connector_file.write_text(connector_file.read_text().replace('name = "Agent 集成工程师"', 'name = "小桥"'))
    profile = home / "memory/agents/skill_manager/profile.md"
    profile.write_text(profile.read_text().replace("# 能力拓展工程师", "# 小技") + "\n用户补充的工作习惯。\n")
    assistant = home / "agents/assistant.toml"
    assistant.write_text(assistant.read_text().replace('"manage_team", ', '"manage_team", "provision_ability", '))
    ensure_home(home)
    config = load_config(home)
    manager = next(item for item in config["agents"]["seed"] if item["id"] == "skill_manager")
    assert manager["name"] == "能力拓展工程师"
    assert "provision_ability" in manager["tools"]
    assert "provision_ability" not in config["assistant"]["tools"]
    assert "# 能力拓展工程师" in profile.read_text()
    assert "用户补充的工作习惯" in profile.read_text()
    assert "# Agent 集成工程师" in (home / "memory/agents/agent_connector/profile.md").read_text()
    assert "# 图像工程师" in (home / "memory/agents/image/profile.md").read_text()
    assert "# 视频工程师" in (home / "memory/agents/video/profile.md").read_text()
    assert "用户自定义补充" in (home / "memory/agents/image/profile.md").read_text()
    assert 'agent_name = "图像工程师"' in planner.read_text()
    assert 'agent_name = "视频工程师"' in planner.read_text()
    assert {item["name"] for item in config["agents"]["seed"] if item["id"] in {"image", "video"}} == {
        "图像工程师", "视频工程师"}
    assert {"manage_friend", "manage_team"}.issubset(
        set(config["tool_execution"]["require_approval_for"]))


def test_existing_tool_names_migrate_without_duplicate_grants(tmp_path):
    home = ensure_home(tmp_path / "old-tools")
    assistant = home / "agents" / "assistant.toml"
    source = assistant.read_text(encoding="utf-8")
    for new, old in (("manage_friend", "friend_create"),
                     ("manage_team", "team_create"),
                     ("find_friends_and_teams", "team_directory")):
        source = source.replace(f'"{new}"', f'"{old}"')
    assistant.write_text(source, encoding="utf-8")
    policy = home / "tools.toml"
    policy.write_text(policy.read_text(encoding="utf-8")
                      .replace('"manage_friend"', '"friend_create"')
                      .replace('"manage_team"', '"team_create"'), encoding="utf-8")
    ensure_home(home)
    config = load_config(home)
    names = config["assistant"]["tools"]
    assert {"manage_friend", "manage_team", "find_friends_and_teams", "calculator"}.issubset(names)
    assert len(names) == len(set(names))
    assert not {"friend_create", "team_create", "team_directory"}.intersection(names)
    assert {"manage_friend", "manage_team"}.issubset(config["tool_execution"]["require_approval_for"])
    assert '"friend_create"' not in assistant.read_text(encoding="utf-8")
    assert '"team_create"' not in policy.read_text(encoding="utf-8")


def test_merged_plan_and_file_tools_migrate_from_old_grants(tmp_path):
    home = ensure_home(tmp_path / "merged-tools")
    assistant = home / "agents" / "assistant.toml"
    text = assistant.read_text(encoding="utf-8")
    text = text.replace('"manage_plan"', '"plan_update", "plan_check"')
    text = text.replace('"read_file", "find_files", "search_file_contents", "load_skill"',
                        '"read", "read_file", "glob", "glob_files", "grep", "grep_files", "skill_load"')
    assistant.write_text(text, encoding="utf-8")
    policy = home / "tools.toml"
    policy.write_text(policy.read_text(encoding="utf-8")
                      .replace('"read_file", "find_files", "search_file_contents"',
                               '"read", "read_file", "glob", "glob_files", "grep", "grep_files"'),
                      encoding="utf-8")
    ensure_home(home)
    config = load_config(home)
    grants = config["assistant"]["tools"]
    assert {"manage_plan", "read_file", "find_files", "search_file_contents", "load_skill"}.issubset(grants)
    assert len(grants) == len(set(grants))
    assert len(config["tool_execution"]["retry_read_tools"]) == len(
        set(config["tool_execution"]["retry_read_tools"]))
    assert {"plan_update", "plan_check", "read", "glob", "grep", "skill_load"}.isdisjoint(grants)


def test_user_profile_shared_and_bounded_and_plan_revisions(tmp_path):
    home = ensure_home(tmp_path / "home")
    config = load_config(home)
    registry = ToolRegistry("research", ["manage_plan"], config,
                            scope=ScopeKey("agent", "research"))
    update = lambda name, args: asyncio.run(registry.execute(name, args))
    assert update("update_user_profile", {"fact": "喜欢中文简洁回答"}).success
    assert "喜欢中文简洁回答" in (home / "user.md").read_text()
    assert not update("update_user_profile", {"fact": "x" * 501}).success
    steps = [{"id": "first", "action": "整理需求", "acceptance": "列出三项需求"},
             {"id": "second", "action": "实现界面", "acceptance": "页面可加载"}]
    assert update("manage_plan", {"operation": "update", "steps": steps, "reason": "开始"}).success
    assert update("manage_plan", {"operation": "check", "step_id": "first", "passed": True, "evidence": "已列出三项需求"}).success
    revision = [steps[0], {"id": "second", "action": "先做接口", "acceptance": "接口返回 200"}]
    assert update("manage_plan", {"operation": "update", "steps": revision, "reason": "需要接口"}).success
    assert not update("manage_plan", {"operation": "update", "steps": [revision[1]], "reason": "删除已完成"}).success


def test_schedule_persists_and_dispatches_once(tmp_path):
    home = ensure_home(tmp_path / "home")
    store = ScheduleStore(home, load_config(home)["schedule"])
    due = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    job = store.create("提醒我整理日报", due)
    assert store.list()[0]["id"] == job["id"]
    assert (job["target_kind"], job["target_id"]) == ("assistant", "assistant")
    config = load_config(home)
    registry = ToolRegistry("assistant", ["manage_schedule"], config, scope=ScopeKey("assistant", "assistant"))
    assert job["id"] in asyncio.run(registry.execute("manage_schedule", {"operation": "list"})).content
    path = store.directory / f"{job['id']}.json"
    content = path.read_text().replace(due, (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    path.write_text(content)
    seen = []

    async def dispatch(item):
        seen.append(item["prompt"])

    assert asyncio.run(store.run_due(dispatch)) == 1
    assert asyncio.run(store.run_due(dispatch)) == 0
    assert seen == ["提醒我整理日报"]


def test_schedule_destinations_and_legacy_plan(tmp_path):
    home = ensure_home(tmp_path / "home")
    store = ScheduleStore(home, load_config(home)["schedule"])
    due = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    friend = store.create("检查论文", due, target_kind="agent", target_id="image")
    group = store.create("团队总结", due, target_kind="group", target_id="multimedia")
    old = store.create("旧提醒", due)
    legacy_path = store.directory / f"{old['id']}.json"
    legacy = json.loads(legacy_path.read_text())
    legacy.pop("target_kind")
    legacy.pop("target_id")
    legacy_path.write_text(json.dumps(legacy))
    jobs = {job["id"]: job for job in store.list()}
    assert (jobs[friend["id"]]["target_kind"], jobs[friend["id"]]["target_id"]) == ("agent", "image")
    assert (jobs[group["id"]]["target_kind"], jobs[group["id"]]["target_id"]) == ("group", "multimedia")
    assert (jobs[old["id"]]["target_kind"], jobs[old["id"]]["target_id"]) == ("assistant", "assistant")


def test_existing_schedule_grants_merge_without_duplication(tmp_path):
    home = ensure_home(tmp_path / "schedule-migration")
    assistant = home / "agents" / "assistant.toml"
    assistant.write_text(assistant.read_text(encoding="utf-8").replace(
        '"manage_schedule"', '"schedule_create", "schedule_list"'), encoding="utf-8")
    policy = home / "tools.toml"
    policy.write_text(policy.read_text(encoding="utf-8")
                      .replace('"manage_schedule"', '"schedule_create"', 1)
                      .replace('"manage_schedule"', '"schedule_list"', 1), encoding="utf-8")
    ensure_home(home)
    config = load_config(home)
    assert config["assistant"]["tools"].count("manage_schedule") == 1
    assert config["tool_execution"]["require_approval_for"].count("manage_schedule") == 1
    assert config["tool_execution"]["retry_read_tools"].count("manage_schedule") == 1


def test_default_home_copies_legacy_data_without_overwriting(tmp_path, monkeypatch):
    monkeypatch.setattr(home_module.Path, "home", lambda: tmp_path)
    legacy = tmp_path / ".futurework"
    legacy.mkdir()
    (legacy / "user.md").write_text("- 习惯：中文答复\n", encoding="utf-8")
    current = ensure_home()
    assert current == tmp_path / ".FutureWork"
    assert (current / "user.md").read_text() == "- 习惯：中文答复\n"
    (current / "user.md").write_text("- 新偏好\n")
    ensure_home()
    assert (current / "user.md").read_text() == "- 新偏好\n"


def test_user_friend_definition_and_profile_are_loaded(tmp_path):
    home = ensure_home(tmp_path / "home")
    source = home / "abilities" / "friends" / "helper.toml"
    source.write_text('id = "helper"\nname = "助手"\nrole = "记录"\ntools = []\n[model]\nid = "default_fast"\n', encoding="utf-8")
    config = load_config(home)
    assert "helper" in {item["id"] for item in config["agents"]["seed"]}
    store = MemoryStore(home, config["memory"])
    store.ensure_profiles()
    assert (home / "memory" / "agents" / "helper" / "profile.md").is_file()
    assert "助手" in store.prompt_context(ScopeKey("agent", "helper"), "helper")


def test_every_agent_sees_user_profile_and_skill_manager_gets_creator(tmp_path):
    home = ensure_home(tmp_path / "home")
    (home / "user.md").write_text("- 偏好：中文简答\n", encoding="utf-8")
    config = load_config(home)

    class Gateway:
        def supports_tools(self, alias):
            return True

        async def generate(self, request):
            assert "中文简答" in request.messages[0]["content"]
            if "你的名字是能力拓展工程师" in request.messages[0]["content"]:
                assert "创建 FutureWork Skill" in request.messages[0]["content"]
                assert "当前团队 Agent 好友" not in request.messages[0]["content"]
                assert "skill_create" in {item["function"]["name"] for item in request.tools}
                assert "skill_find" in {item["function"]["name"] for item in request.tools}
            else:
                assert "skill_create" not in {item["function"]["name"] for item in request.tools}
            return ModelResult(text="完成")

    runtime = AgentRuntime(config, model_gateway=Gateway())
    for item_id in ("assistant", "image", "skill_manager"):
        agent = {"id": item_id, "name": {"assistant": "小未", "image": "图像工程师", "skill_manager": "能力拓展工程师"}[item_id],
                 "role": "助理", "model": "default_fast",
                 "tools": config["assistant"]["tools"] if item_id == "assistant" else
                 ["skill_find", "skill_install", "skill_create"] if item_id == "skill_manager" else []}
        assert asyncio.run(runtime.respond(agent, [{"from": "me", "text": "你好"}])) == "完成"


def test_skill_creation_request_runs_in_manager_scope(tmp_path):
    """XiaoWei delegates Skill work to the dedicated friend."""
    config = load_config(ensure_home(tmp_path / "home"))
    assert "skill_create" not in config["assistant"]["tools"]
    manager = next(item for item in config["agents"]["seed"] if item["id"] == "skill_manager")
    assert "skill_create" in AgentRun.from_records(manager, [], config).tools
    assert "delegate_task" in config["assistant"]["tools"]
    assert "delegate_task" in SCHEMAS
