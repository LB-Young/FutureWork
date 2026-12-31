"""Initialize the local workspace and coordinate configuration upgrades."""

import os
import shutil
from importlib.resources import files
from pathlib import Path

from futurework.config_store.backend_migration import migrate_backends
from futurework.config_store.friend_migration import install_friend
from futurework.config_store.migrations import (
    migrate_identity_profiles,
    migrate_legacy_definitions,
    migrate_limits,
    migrate_tool_names,
)
from futurework.config_store.model_migration import migrate_models
from futurework.contexts.store import MemoryStore
from futurework.environment import ensure_environment_file, load_environment
from futurework.kinds import ASSISTANT


DIRECTORIES = {
    "": "用户配置和运行数据的根目录。",
    "agents": "仅存放个人助理 assistant.toml 与 assistant.md。",
    "skills": "用户人工安装的 Skill 包，每个包以 SKILL.md 为入口。",
    "workflows": "用户人工编写或安装的 Workflow 定义。",
    "mcp": "用户配置的 MCP 连接定义，不保存明文密钥。",
    "memory": "按会话作用域隔离的记忆文件。",
    "memory/assistant": "个人助理私聊的原始消息 JSONL 与经验 Markdown。",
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
    migrate_legacy_definitions(home)
    migrate_identity_profiles(home)
    for source in resource_root.iterdir():
        if not source.name.endswith(".toml") or source.name in {
            "environment.toml",
            "legacy_agent_profiles.toml",
            "preset_updates.toml",
        }:
            continue
        target = home / source.name
        if not target.exists():
            target.write_bytes(source.read_bytes())
    install_definitions(home, abilities_root)
    migrate_tool_names(home)
    migrate_limits(home, resource_root)
    migrate_backends(home, resource_root)
    migrate_models(home, resource_root)
    (home / "user.md").touch(exist_ok=True)
    MemoryStore(home).ensure_profiles()
    ensure_environment_file(home)
    load_environment(home)
    return home


def install_definitions(home: Path, abilities_root) -> None:
    """Seed missing built-ins and create scope directories for user definitions."""
    for category, scope in (("friends", "agents"), ("teams", "teams")):
        target_dir = home / "abilities" / category
        for source in abilities_root.joinpath(category).iterdir():
            if not source.name.endswith(".toml"):
                continue
            destination = home / "agents" if source.stem == ASSISTANT else target_dir
            target = destination / source.name
            if category == "friends":
                install_friend(target, source, home)
            elif not target.exists():
                target.write_bytes(source.read_bytes())
        memory_root = home / "memory" / scope
        for definition in target_dir.glob("*.toml"):
            memory_dir = memory_root / definition.stem
            memory_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            explanation = memory_dir / "README.md"
            if not explanation.exists():
                explanation.write_text(
                    f"# {definition.stem}\n\n这里存放 {definition.stem} 对应的独立记忆；不同 Agent 或 Team 的内容不得混用。\n",
                    encoding="utf-8",
                )
