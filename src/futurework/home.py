"""Resolve and initialize the user-owned FutureWork directory without overwrites."""

import os
import shutil
import tomlkit
from importlib.resources import files
from pathlib import Path


DIRECTORIES = {
    "": "用户配置和运行数据的根目录。",
    "agents": "仅存放个人助理 assistant.toml 与 assistant.md。",
    "prompts": "由 Agent TOML 显式引用的提示词文件。",
    "skills": "用户人工安装的 Skill 包，每个包以 SKILL.md 为入口。",
    "workflows": "用户人工编写或安装的 Workflow 定义。",
    "mcp": "用户配置的 MCP 连接定义，不保存明文密钥。",
    "memory": "按会话作用域隔离的记忆文件。",
    "memory/assistant": "小未个人助理私聊的原始消息 JSONL 与经验 Markdown。",
    "memory/agents": "每位 Agent 好友各自的私聊 JSONL、经验 Markdown 和 profile.md 身份介绍。",
    "memory/teams": "每个群聊独立的消息 JSONL、话题索引、profile.md 身份介绍与参与者经验 Markdown。",
    "data": "SQLite、任务产物与其他持久运行数据。",
    "logs": "脱敏后的运行日志。",
    "cache": "可以重新生成的缓存。",
    "workspace": "Agent 内置文件工具允许读取的用户工作区。",
    "abilities": "用户自行安装和构建的能力包；与应用内置 abilities 目录分开。",
    "abilities/tools": "用户工具定义与实现。",
    "abilities/skills": "用户 Skill 包。",
    "abilities/mcp": "用户 MCP 连接定义。",
    "abilities/workflows": "用户 Workflow 定义。",
    "abilities/friends": "内置和用户自建的 Agent 好友 TOML 配置。",
    "abilities/teams": "内置和用户自建的群聊 TOML 配置。",
}

OLD_DIRECTORY_PURPOSES = {
    "agents": "人工编写或应用生成的 Agent 好友 TOML 配置；assistant.toml 定义小未。",
    "abilities/friends": "用户新建的 Agent 好友 TOML。",
    "abilities/teams": "用户新建的群聊 TOML。",
}

LEGACY_TOOL_NAMES = {
    "friend_create": "manage_friend",
    "team_create": "manage_team",
    "team_directory": "find_friends_and_teams",
    "read": "read_file",
    "glob": "find_files",
    "glob_files": "find_files",
    "grep": "search_file_contents",
    "grep_files": "search_file_contents",
    "skill_load": "load_skill",
    "memory_search": "search_memory",
    "user_profile_update": "update_user_profile",
    "web_fetch": "fetch_webpage",
    "url_to_md": "save_webpage_as_markdown",
    "media_generate": "generate_or_edit_media",
    "plan_update": "manage_plan",
    "plan_check": "manage_plan",
    "schedule_create": "manage_schedule",
    "schedule_list": "manage_schedule",
}


def migrate_tool_names(home: Path) -> None:
    """Replace old built-in tool IDs in user TOML without changing unrelated grants."""
    paths = [home / "agents" / "assistant.toml", home / "tools.toml", home / "app.toml"]
    paths.extend(sorted((home / "abilities" / "friends").glob("*.toml")))
    for path in paths:
        if not path.is_file():
            continue
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
        if path.name == "tools.toml":
            lists = [doc.get("execution", {})]
        elif path.name == "app.toml":
            lists = [doc.get("permissions", {})]
        else:
            lists = [doc]
        changed = False
        for section in lists:
            for key in ("tools", "require_approval_for", "retry_read_tools",
                        "available_tools", "safe_default_tools", "approval_required_tools"):
                if key not in section:
                    continue
                names = list(section[key])
                if (path.name == "app.toml" and key == "approval_required_tools"
                        and any(name in names for name in ("glob_files", "grep_files"))):
                    # Retired file aliases were never default-grantable tools.
                    names = [name for name in names if name not in {"read_file", "glob_files", "grep_files"}]
                renamed = list(dict.fromkeys(LEGACY_TOOL_NAMES.get(name, name) for name in names))
                if renamed != list(section[key]):
                    section[key] = renamed
                    changed = True
        if changed:
            from futurework.abilities.tools.management import atomic_text
            atomic_text(path, tomlkit.dumps(doc))


def migrate_legacy_definitions(home: Path) -> None:
    """Move old friend and team files beside their abilities without overwriting edits."""
    plans = []
    for source_dir, target_dir, keep in (
        (home / "agents", home / "abilities" / "friends", {"assistant.toml", "assistant.md", "README.md"}),
        (home / "teams", home / "abilities" / "teams", {"README.md"}),
    ):
        if source_dir.is_symlink() or target_dir.is_symlink():
            raise ValueError(f"不能自动迁移符号链接目录：{source_dir} 或 {target_dir}")
        if not source_dir.is_dir():
            continue
        moving = [path for path in source_dir.iterdir() if path.name not in keep]
        for source in moving:
            target = target_dir / source.name
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"不能自动迁移非普通文件：{source}")
            if target.is_symlink() or (target.exists() and
                                       (not target.is_file() or target.read_bytes() != source.read_bytes())):
                raise ValueError(f"迁移配置存在不同内容，已保留两份，请手工合并：{source} 与 {target}")
            plans.append((source, target))
    for source, target in plans:
        if target.exists():
            source.unlink()
        else:
            source.replace(target)
    team_dir = home / "teams"
    if team_dir.is_dir():
        (team_dir / "README.md").unlink(missing_ok=True)
        team_dir.rmdir()


def migrate_identity_profiles(home: Path) -> None:
    """Move old friend and Team Markdown into memory without replacing edits."""
    plans = []
    for category, scope_dir in (("friends", "agents"), ("teams", "teams")):
        for source in sorted((home / "abilities" / category).glob("*.md")):
            if source.name == "README.md" or not source.with_suffix(".toml").is_file():
                continue
            target = home / "memory" / scope_dir / source.stem / "profile.md"
            if source.is_symlink() or target.is_symlink() or not source.is_file():
                raise ValueError(f"不能自动迁移非普通介绍：{source}")
            if target.exists() and (not target.is_file() or target.read_bytes() != source.read_bytes()):
                raise ValueError(f"介绍迁移存在不同内容，已保留两份，请手工合并：{source} 与 {target}")
            plans.append((source, target))
    for source, target in plans:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            source.unlink()
        else:
            source.replace(target)


def refresh_builtin_job_profiles(home: Path) -> None:
    """Refresh only untouched built-in identity lines while preserving user additions."""
    updates = {
        "image": {
            "# 小T · 人物长期记忆": "# 图像工程师 · 人物长期记忆",
        },
        "video": {
            "# 小V · 人物长期记忆": "# 视频工程师 · 人物长期记忆",
        },
        "skill_manager": {
            "# 小技 · 人物长期记忆": "# 能力拓展工程师 · 人物长期记忆",
            "- 角色：Skill 搜索、评估、安装与创建": "- 角色：Tool、Skill、MCP 与 Workflow 能力拓展",
            "- 角色：Skill 与 MCP 搜索、评估、安装，以及 Skill 创建": "- 角色：Tool、Skill、MCP 与 Workflow 能力拓展",
            "- 主要职责：从 skills.sh、SkillsMP 和 ClawHub 搜索并比较候选，只推荐适用且可追溯来源的 Skill；用户确认后安装。用户要新建 Skill 时使用 skill-creator。不得把安装等同于启用。":
                "- 主要职责：先查询已有能力；为任务搜索、比较和安装 Skill 与 MCP，缺少适用来源时创建 Skill 或本地 MCP；按需求逐项实现真实的 Tool 脚本或 Workflow 配置，并完成验证。每项创建或安装都按工具策略审批；只报告已成功的能力，不自行授权给其他好友。",
            "- 主要职责：从 skills.sh、SkillsMP 和 ClawHub 搜索 Skill，从官方 MCP Registry 搜索可用的 stdio MCP；比较候选的适用性、来源和依赖，用户要求安装时走审批。用户要新建 Skill 时使用 skill-creator。安装后不自动授权好友使用。":
                "- 主要职责：先查询已有能力；为任务搜索、比较和安装 Skill 与 MCP，缺少适用来源时创建 Skill 或本地 MCP；按需求逐项实现真实的 Tool 脚本或 Workflow 配置，并完成验证。每项创建或安装都按工具策略审批；只报告已成功的能力，不自行授权给其他好友。",
            "- 擅长能力：skills.search、skills.install、skills.create":
                "- 擅长能力：skills.search、skills.install、skills.create、mcp.search、mcp.install、tools.create、workflows.create",
        },
        "agent_connector": {
            "# 小桥 · 人物长期记忆": "# Agent 集成工程师 · 人物长期记忆",
        },
    }
    for agent_id, replacements in updates.items():
        path = home / "memory" / "agents" / agent_id / "profile.md"
        if not path.is_file() or path.is_symlink():
            continue
        content = path.read_text(encoding="utf-8")
        lines = content.splitlines(keepends=True)
        revised = "".join(replacements.get(line.rstrip("\r\n"), line.rstrip("\r\n")) +
                          line[len(line.rstrip("\r\n")):] for line in lines)
        if revised != content:
            from futurework.abilities.tools.management import atomic_text
            atomic_text(path, revised)


def migrate_builtin_planner_names(home: Path) -> None:
    """Keep old planner suggestions aligned with renamed built-in media friends."""
    path = home / "app.toml"
    if not path.is_file():
        return
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    changed = False
    for rule in doc.get("planner", {}).get("rules", []):
        old_name = rule.get("agent_name")
        if old_name in {"小T", "小V"}:
            rule["agent_name"] = {"小T": "图像工程师", "小V": "视频工程师"}[old_name]
            changed = True
    if changed:
        from futurework.abilities.tools.management import atomic_text
        atomic_text(path, tomlkit.dumps(doc))


def home_path(override: str | Path | None = None) -> Path:
    """Choose an explicit home, FUTUREWORK_HOME, or ~/.FutureWork."""
    selected = override if override is not None else os.environ.get("FUTUREWORK_HOME")
    return Path(selected).expanduser().resolve() if selected else Path.home() / ".FutureWork"


def ensure_home(override: str | Path | None = None) -> Path:
    """Create documented directories and missing bundled defaults on first use."""
    home = home_path(override)
    resource_root = files("futurework").joinpath("defaults")
    abilities_root = files("futurework").joinpath("abilities")
    legacy = Path.home() / ".futurework"
    if override is None and not os.environ.get("FUTUREWORK_HOME") and legacy.is_dir() and not home.exists():
        shutil.copytree(legacy, home, symlinks=True)
    for relative, purpose in DIRECTORIES.items():
        directory = home / relative
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        explanation = directory / "README.md"
        if not explanation.exists():
            explanation.write_text(f"# {directory.name}\n\n{purpose}\n", encoding="utf-8")
        elif relative in OLD_DIRECTORY_PURPOSES and explanation.read_text(encoding="utf-8") == (
                f"# {directory.name}\n\n{OLD_DIRECTORY_PURPOSES[relative]}\n"):
            explanation.write_text(f"# {directory.name}\n\n{purpose}\n", encoding="utf-8")
    migrate_legacy_definitions(home)
    for source in resource_root.iterdir():
        if not source.name.endswith(".toml") or source.name in {"environment.toml", "legacy_agent_profiles.toml", "preset_updates.toml"}:
            continue
        target = home / source.name
        if not target.exists():
            target.write_bytes(source.read_bytes())
    migrate_tool_names(home)
    migrate_builtin_planner_names(home)
    app_file = home / "app.toml"
    app_doc = tomlkit.parse(app_file.read_text(encoding="utf-8"))
    tool_settings = app_doc.get("tool_runtime", {})
    if "max_rounds" in tool_settings:
        del tool_settings["max_rounds"]
        settings = app_doc.get("model", {})
        if settings.get("max_output_tokens") == 600:
            settings["max_output_tokens"] = 8192
        from futurework.abilities.tools.management import atomic_text
        atomic_text(app_file, tomlkit.dumps(app_doc))
    # Materialize packaged CLI profiles in the user's TOML, preserving connection overrides.
    backends_file = home / "agent_backends.toml"
    backends_doc = tomlkit.parse(backends_file.read_text(encoding="utf-8"))
    profiles = backends_doc.get("profiles", {})
    bundled_backends = tomlkit.parse(resource_root.joinpath("agent_backends.toml").read_text(encoding="utf-8"))
    legacy_data = tomlkit.parse(resource_root.joinpath("legacy_agent_profiles.toml").read_text(encoding="utf-8"))
    legacy_defaults = legacy_data["profiles"]
    migrated = False
    for name, bundled in bundled_backends.get("profiles", {}).items():
        if name not in profiles or "arguments" in profiles[name]:
            continue
        existing = profiles[name]
        if name in legacy_defaults and dict(existing) == dict(legacy_defaults[name]):
            profiles[name] = bundled
            migrated = True
            continue
        args = list(bundled["arguments"])
        for key, flag in legacy_data["argument_replacements"].items():
            if key in existing and flag in args:
                args[args.index(flag) + 1] = existing[key]
        for key, rule in legacy_data["argument_insertions"].items():
            if key in existing and rule["before"] in args:
                at = args.index(rule["before"])
                args[at:at] = [rule["flag"], existing[key]]
        existing["arguments"] = args
        for key, value in bundled.items():
            if key != "arguments" and key not in existing:
                existing[key] = value
        for key in (*legacy_data["argument_replacements"], *legacy_data["argument_insertions"]):
            if key in existing:
                del existing[key]
        migrated = True
    if migrated:
        from futurework.abilities.tools.management import atomic_text
        atomic_text(backends_file, tomlkit.dumps(backends_doc))
    # Add known limits to old installations without changing chosen models or user limits.
    models_file = home / "models.toml"
    bundled_models = tomlkit.parse(resource_root.joinpath("models.toml").read_text(encoding="utf-8"))
    user_models = tomlkit.parse(models_file.read_text(encoding="utf-8"))
    changed = False
    # Preset additions are versioned separately from protocol implementations.
    version = user_models.get("presets_version", 0)
    if version < bundled_models["presets_version"] and "providers" in user_models and "models" in user_models:
        with resource_root.joinpath("preset_updates.toml").open("rb") as source:
            updates = tomlkit.parse(source.read().decode("utf-8"))
        for update in updates.get("media_update", []):
            if version >= update["version"]:
                continue
            presets = {m["remote_id"]: m["extra_body"] for m in bundled_models["models"].values()
                       if m["provider"] == update["provider"] and m.get("model_type") == "video_generation"}
            for model in user_models["models"].values():
                extra = model.get("extra_body", {})
                preset = presets.get(model.get("remote_id"))
                if (model.get("provider") != update["provider"] or not preset
                        or update["protocols"].get(extra.get("protocol", "")) != preset["protocol"]):
                    continue
                extra["protocol"] = preset["protocol"]
                for field in update["fields"]:
                    if field in preset:
                        extra.setdefault(field, preset[field])
        for update in updates["add"]:
            if version >= update["version"]:
                continue
            name = update["provider"]
            bundled = bundled_models["providers"][name]
            providers = user_models["providers"]
            if update.get("new_provider"):
                if name in providers:
                    continue
                providers[name] = bundled
            if providers.get(name) != bundled:
                continue
            for alias in update["aliases"]:
                user_models["models"].setdefault(alias, bundled_models["models"][alias])
        user_models["presets_version"] = bundled_models["presets_version"]
        changed = True
    for alias, model in user_models.get("models", {}).items():
        reference = bundled_models["models"].get(alias)
        if (reference is not None and "context_window" not in model
                and model.get("provider") == reference.get("provider")
                and model.get("remote_id") == reference.get("remote_id")):
            model["context_window"] = reference["context_window"]
            changed = True
    if changed:
        from futurework.abilities.tools.management import atomic_text
        atomic_text(models_file, tomlkit.dumps(user_models))
    assistant_file = home / "agents" / "assistant.toml"
    if assistant_file.is_file():
        assistant_doc = tomlkit.parse(assistant_file.read_text(encoding="utf-8"))
        tools = list(assistant_doc.get("tools", []))
        # Skill creation now belongs to the dedicated built-in friend.
        if "skill_create" in tools:
            assistant_doc["tools"] = [name for name in tools if name != "skill_create"]
            tools = list(assistant_doc["tools"])
        extensions = assistant_doc.get("extensions", {})
        if "skill-creator" in extensions.get("skills", []):
            extensions["skills"] = [name for name in extensions["skills"] if name != "skill-creator"]
        coordinator_tools = ("delegate_task", "manage_running_tasks", "manage_friend", "manage_team", "find_friends_and_teams")
        tools = [name for name in tools if name != "provision_ability"]
        tools.extend(name for name in coordinator_tools if name not in tools)
        assistant_doc["tools"] = tools
        if assistant_doc.as_string() != assistant_file.read_text(encoding="utf-8"):
            from futurework.abilities.tools.management import atomic_text
            atomic_text(assistant_file, tomlkit.dumps(assistant_doc))
    user_profile = home / "user.md"
    user_profile.touch(exist_ok=True)
    for category in ("friends", "teams"):
        target_dir = home / "abilities" / category
        for source in abilities_root.joinpath(category).iterdir():
            if source.name.endswith(".toml"):
                target = home / "agents" / source.name if source.stem == "assistant" else target_dir / source.name
                if not target.exists():
                    target.write_bytes(source.read_bytes())
        if category == "friends":
            for agent_id, old_name, new_name in (("image", "小T", "图像工程师"),
                                                  ("video", "小V", "视频工程师")):
                definition = target_dir / f"{agent_id}.toml"
                if definition.is_file():
                    doc = tomlkit.parse(definition.read_text(encoding="utf-8"))
                    if doc.get("name") == old_name:
                        doc["name"] = new_name
                        from futurework.abilities.tools.management import atomic_text
                        atomic_text(definition, tomlkit.dumps(doc))
            manager_file = target_dir / "skill_manager.toml"
            if manager_file.is_file():
                manager = tomlkit.parse(manager_file.read_text(encoding="utf-8"))
                original = manager.as_string()
                old_skills = ["skill-finder", "skill-install", "skill-creator"]
                if list(manager.get("extensions", {}).get("skills", [])) == old_skills:
                    manager["extensions"]["skills"] = [*old_skills, "mcp-finder", "mcp-install"]
                    manager["capabilities"]["mcp.search"] = 1.0
                    manager["capabilities"]["mcp.install"] = 1.0
                    manager["responsibilities"] = ("从 skills.sh、SkillsMP 和 ClawHub 搜索 Skill，从官方 MCP Registry 搜索可用的 stdio MCP；"
                                                   "比较候选的适用性、来源和依赖，用户要求安装时走审批。用户要新建 Skill 时使用 skill-creator。安装后不自动授权好友使用。")
                if manager.get("name") == "小技":
                    manager["name"] = "能力拓展工程师"
                if manager.get("role") in {"Skill 搜索、评估、安装与创建", "Skill 与 MCP 搜索、评估、安装，以及 Skill 创建"}:
                    manager["role"] = "Tool、Skill、MCP 与 Workflow 能力拓展"
                old_responsibility = "从 skills.sh、SkillsMP 和 ClawHub 搜索 Skill，从官方 MCP Registry 搜索可用的 stdio MCP；比较候选的适用性、来源和依赖，用户要求安装时走审批。用户要新建 Skill 时使用 skill-creator。安装后不自动授权好友使用。"
                if manager.get("responsibilities") == old_responsibility:
                    manager["responsibilities"] = "先查询已有能力；为任务搜索、比较和安装 Skill 与 MCP，缺少适用来源时创建 Skill 或本地 MCP；按需求逐项实现真实的 Tool 脚本或 Workflow 配置，并完成验证。每项创建或安装都按工具策略审批；只报告已成功的能力，不自行授权给其他好友。"
                manager_tools = list(manager.get("tools", []))
                if "provision_ability" not in manager_tools:
                    manager["tools"] = [*manager_tools, "provision_ability"]
                manager["capabilities"]["tools.create"] = 1.0
                manager["capabilities"]["workflows.create"] = 1.0
                if manager.as_string() != original:
                    from futurework.abilities.tools.management import atomic_text
                    atomic_text(manager_file, tomlkit.dumps(manager))
            connector_file = target_dir / "agent_connector.toml"
            if connector_file.is_file():
                connector = tomlkit.parse(connector_file.read_text(encoding="utf-8"))
                original = connector.as_string()
                if connector.get("name") == "小桥":
                    connector["name"] = "Agent 集成工程师"
                if connector.get("tools") == ["load_skill"] and "file_tools_migrated" not in connector:
                    connector["tools"] = ["load_skill", "find_files", "read_file", "search_file_contents"]
                if "file_tools_migrated" not in connector:
                    connector["file_tools_migrated"] = True
                if connector.as_string() != original:
                    from futurework.abilities.tools.management import atomic_text
                    atomic_text(connector_file, tomlkit.dumps(connector))
        if category == "friends":
            for definition in target_dir.glob("*.toml"):
                doc = tomlkit.parse(definition.read_text(encoding="utf-8"))
                execution = doc.get("execution", {})
                if (execution.get("kind") not in {None, "native", "cli", "process", "http"}
                        and execution.get("profile") in profiles
                        and "arguments" in profiles[execution["profile"]]):
                    execution["kind"] = "cli"
                    from futurework.abilities.tools.management import atomic_text
                    atomic_text(definition, tomlkit.dumps(doc))
        memory_root = home / "memory" / ("agents" if category == "friends" else "teams")
        for definition in target_dir.glob("*.toml"):
            memory_dir = memory_root / definition.stem
            memory_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            explanation = memory_dir / "README.md"
            if not explanation.exists():
                explanation.write_text(
                    f"# {definition.stem}\n\n这里存放 {definition.stem} 对应的独立记忆；不同 Agent 或 Team 的内容不得混用。\n", encoding="utf-8"
                )
    from futurework.contexts.store import MemoryStore

    migrate_identity_profiles(home)
    MemoryStore(home).ensure_profiles()
    refresh_builtin_job_profiles(home)
    from futurework.environment import ensure_environment_file, load_environment

    ensure_environment_file(home)
    load_environment(home)
    return home
