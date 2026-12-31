"""Preserve existing files when migrating legacy directories, tools and limits."""

from pathlib import Path

import tomlkit

from futurework.abilities.tools.management import atomic_text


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
            for key in (
                "tools",
                "require_approval_for",
                "retry_read_tools",
                "available_tools",
                "safe_default_tools",
                "approval_required_tools",
            ):
                if key not in section:
                    continue
                names = list(section[key])
                if (
                    path.name == "app.toml"
                    and key == "approval_required_tools"
                    and any(name in names for name in ("glob_files", "grep_files"))
                ):
                    # Retired file aliases were never default-grantable tools.
                    names = [name for name in names if name not in {"read_file", "glob_files", "grep_files"}]
                renamed = list(dict.fromkeys(LEGACY_TOOL_NAMES.get(name, name) for name in names))
                if renamed != list(section[key]):
                    section[key] = renamed
                    changed = True
        if changed:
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
            if target.is_symlink() or (
                target.exists() and (not target.is_file() or target.read_bytes() != source.read_bytes())
            ):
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


def migrate_limits(home: Path, resource_root) -> None:
    """Replace the obsolete single-round setting with the current output budget."""
    app_file = home / "app.toml"
    app_doc = tomlkit.parse(app_file.read_text(encoding="utf-8"))
    tool_settings = app_doc.get("tool_runtime", {})
    if "max_rounds" in tool_settings:
        del tool_settings["max_rounds"]
        settings = app_doc.get("model", {})
        if settings.get("max_output_tokens") == 600:
            settings["max_output_tokens"] = tomlkit.parse(
                resource_root.joinpath("app.toml").read_text(encoding="utf-8")
            )["model"]["max_output_tokens"]
        atomic_text(app_file, tomlkit.dumps(app_doc))
