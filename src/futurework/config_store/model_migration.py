"""Upgrade model presets and known context limits from bundled model metadata."""

from pathlib import Path

import tomlkit

from futurework.abilities.tools.management import atomic_text


def migrate_models(home: Path, resource_root) -> None:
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
            presets = {
                m["remote_id"]: m["extra_body"]
                for m in bundled_models["models"].values()
                if m["provider"] == update["provider"] and m.get("model_type") == "video_generation"
            }
            for model in user_models["models"].values():
                extra = model.get("extra_body", {})
                preset = presets.get(model.get("remote_id"))
                if (
                    model.get("provider") != update["provider"]
                    or not preset
                    or update["protocols"].get(extra.get("protocol", "")) != preset["protocol"]
                ):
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
        if (
            reference is not None
            and "context_window" not in model
            and model.get("provider") == reference.get("provider")
            and model.get("remote_id") == reference.get("remote_id")
        ):
            model["context_window"] = reference["context_window"]
            changed = True
    if changed:
        atomic_text(models_file, tomlkit.dumps(user_models))
