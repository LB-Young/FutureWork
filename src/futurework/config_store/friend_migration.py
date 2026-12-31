"""Apply declared friend upgrades only to matching legacy definitions."""

from pathlib import Path

import tomlkit

from futurework.abilities.tools.management import atomic_text


def private_tools(definition: dict) -> list[str]:
    """Resolve privileged tools only from the packaged friend's original grants."""
    from futurework.runtime.tool_dispatch import BUILTIN_TOOLS

    return [name for name in definition.get("tools", []) if BUILTIN_TOOLS.get(name, {}).get("private")]


def install_friend(path: Path, source, home: Path) -> None:
    """Keep policy and upgrade metadata in the distribution, outside writable grants."""
    defaults = tomlkit.parse(source.read_text(encoding="utf-8"))
    if not path.exists():
        for key in ("upgrade", "service"):
            defaults.pop(key, None)
        atomic_text(path, tomlkit.dumps(defaults))
        return
    upgrade = defaults.get("upgrade", {})
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    old_name = upgrade.get("previous_name")
    rename = old_name and doc.get("name") == old_name
    outdated = doc.get("schema_version", 1) < defaults["schema_version"]
    changed = rename or outdated
    for section, key, retired in (
        (doc, "tools", "retired_tools"),
        (doc.get("extensions", {}), "skills", "retired_skills"),
    ):
        if set(section.get(key, ())).intersection(upgrade.get(retired, ())):
            section[key] = [item for item in section[key] if item not in upgrade[retired]]
            changed = True
    if not changed:
        return
    if rename:
        doc["name"] = defaults["name"]
        profile = home / "memory" / "agents" / path.stem / "profile.md"
        if profile.is_file() and not profile.is_symlink():
            content = profile.read_text(encoding="utf-8")
            title = f"# {old_name} · 人物长期记忆"
            if content.partition("\n")[0] == title:
                atomic_text(profile, f"# {defaults['name']} · 人物长期记忆" + content[len(title) :])
    if outdated:
        doc["schema_version"] = defaults["schema_version"]
        extensions = doc.get("extensions", {})
        if "previous_skills" in upgrade and extensions.get("skills") == upgrade["previous_skills"]:
            extensions["skills"] = defaults["extensions"]["skills"]
            for key, value in defaults.get("capabilities", {}).items():
                doc.setdefault("capabilities", {}).setdefault(key, value)
    if outdated and (grants := private_tools(defaults)):
        doc["tools"] = list(dict.fromkeys([*doc.get("tools", []), *grants]))
    atomic_text(path, tomlkit.dumps(doc))
