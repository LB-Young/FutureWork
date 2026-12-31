"""Upgrade older external agent profiles without replacing custom arguments."""

from pathlib import Path

import tomlkit

from futurework.abilities.tools.management import atomic_text


def migrate_backends(home: Path, resource_root) -> None:
    # Materialize packaged CLI profiles in the user's TOML, preserving connection overrides.
    backends_file = home / "agent_backends.toml"
    backends_doc = tomlkit.parse(backends_file.read_text(encoding="utf-8"))
    profiles = backends_doc.get("profiles", {})
    bundled_backends = tomlkit.parse(
        resource_root.joinpath("agent_backends.toml").read_text(encoding="utf-8")
    )
    legacy_data = tomlkit.parse(
        resource_root.joinpath("legacy_agent_profiles.toml").read_text(encoding="utf-8")
    )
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
        atomic_text(backends_file, tomlkit.dumps(backends_doc))

    for definition in (home / "abilities" / "friends").glob("*.toml"):
        doc = tomlkit.parse(definition.read_text(encoding="utf-8"))
        execution = doc.get("execution", {})
        if (
            execution.get("kind") not in {None, "native", "cli", "process", "http"}
            and execution.get("profile") in profiles
            and "arguments" in profiles[execution["profile"]]
        ):
            execution["kind"] = "cli"
            atomic_text(definition, tomlkit.dumps(doc))
