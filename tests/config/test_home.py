"""Verify first use initializes user directories without overwriting manual TOML."""

from futurework.bootstrap import validate_home
from futurework.api.app import create_app
from futurework.home import DIRECTORIES, ensure_home
from tests.support import sample_home
from fastapi.testclient import TestClient
import pytest


def test_home_is_initialized_and_manual_config_survives(tmp_path):
    home = sample_home(tmp_path / "custom-home")
    import tomllib
    with (home / "app.toml").open("rb") as source:
        assert tomllib.load(source)["model"]["default_model"] == "default_fast"
    with (home / "agents" / "assistant.toml").open("rb") as source:
        assert tomllib.load(source)["model"]["id"] == "default_fast"
    with (home / "models.toml").open("rb") as source:
        default_model = tomllib.load(source)["models"]["default_fast"]
    assert default_model["provider"] == "deepseek"
    assert default_model["remote_id"] == "deepseek-flash"
    assert all((home / relative / "README.md").is_file() for relative in DIRECTORIES)
    assert "用户配置和运行数据" in (home / "README.md").read_text()
    assert (home / "agents" / "assistant.toml").is_file()
    assert (home / "agents" / "assistant.md").is_file()
    assert {path.stem for path in (home / "agents").glob("*.toml")} == {"assistant"}
    assert not (home / "teams").exists()
    assert (home / "memory" / "agents" / "research" / "profile.md").is_file()
    assert (home / "memory" / "teams" / "launch" / "profile.md").is_file()
    assert (home / "memory" / "assistant" / "messages.jsonl").is_file()
    assert (home / "memory" / "agents" / "research" / "README.md").is_file()
    assert validate_home(home)["teams"]["ideas"]["mode"] == "swarm"
    manual = home / "abilities" / "friends" / "research.toml"
    manual.write_text(manual.read_text().replace('name = "知知"', 'name = "我的研究员"'))
    ensure_home(home)
    assert 'name = "我的研究员"' in manual.read_text()


def test_api_shell_reads_the_selected_home(tmp_path):
    home = ensure_home(tmp_path / "api-home")
    response = TestClient(create_app(home)).get("/api/v1/health")
    assert response.json() == {"status": "ok", "model_provider": "registry"}


def test_existing_friend_and_team_configs_move_with_profiles(tmp_path):
    home = ensure_home(tmp_path / "legacy-home")
    old_team_dir = home / "teams"
    old_team_dir.mkdir()
    files = {
        home / "agents" / "custom.toml": 'id = "custom"\nname = "自定义"\nrole = "研究"\n[model]\nid = "default_fast"\n',
        home / "agents" / "custom.md": "# 我写的人物长期记忆\n",
        old_team_dir / "custom_group.toml": 'id = "custom_group"\nname = "自定义群"\nmode = "swarm"\nmembers = ["custom"]\n',
        old_team_dir / "custom_group.md": "# 我写的群长期记忆\n",
    }
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")
    ensure_home(home)
    assert {path.stem for path in (home / "agents").glob("*.toml")} == {"assistant"}
    assert not old_team_dir.exists()
    for source, content in files.items():
        target = (home / "memory" / ("agents" if source.parent.name == "agents" else "teams")
                  / source.stem / "profile.md"
                  if source.suffix == ".md"
                  else home / "abilities" / ("friends" if source.parent.name == "agents" else "teams") / source.name)
        assert not source.exists()
        assert target.read_text(encoding="utf-8") == content
    assert {"custom", "custom_group"}.issubset(
        set(validate_home(home)["agents"]) | set(validate_home(home)["teams"]))


def test_migration_rejects_conflicts_before_moving_any_files(tmp_path):
    home = ensure_home(tmp_path / "conflict-home")
    old_friend = home / "agents" / "custom.toml"
    old_friend.write_text('id = "custom"\nname = "旧版本"\n', encoding="utf-8")
    old_team_dir = home / "teams"
    old_team_dir.mkdir()
    old_team = old_team_dir / "custom_group.toml"
    old_team.write_text('id = "custom_group"\nname = "旧群"\n', encoding="utf-8")
    new_team = home / "abilities" / "teams" / "custom_group.toml"
    new_team.write_text('id = "custom_group"\nname = "不同内容"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="不同内容"):
        ensure_home(home)
    assert old_friend.is_file()
    assert old_team.is_file()
    assert new_team.read_text(encoding="utf-8").endswith('"不同内容"\n')


def test_friend_profile_migration_preserves_content_and_rejects_conflicts(tmp_path):
    home = ensure_home(tmp_path / "profiles")
    old = home / "abilities" / "friends" / "openclaw.md"
    target = home / "memory" / "agents" / "openclaw" / "profile.md"
    original = target.read_text(encoding="utf-8")
    target.unlink()
    old.write_text(original + "\n- 主要职责：用户自定义项目\n", encoding="utf-8")
    ensure_home(home)
    assert not old.exists()
    assert target.read_text(encoding="utf-8").endswith("用户自定义项目\n")
    old.write_text("# 旧介绍\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不同内容"):
        ensure_home(home)
    assert old.read_text(encoding="utf-8") == "# 旧介绍\n"
    assert target.read_text(encoding="utf-8").endswith("用户自定义项目\n")


def test_team_profile_migration_preserves_content_and_rejects_conflicts(tmp_path):
    home = ensure_home(tmp_path / "team-profiles")
    old = home / "abilities" / "teams" / "multimedia.md"
    target = home / "memory" / "teams" / "multimedia" / "profile.md"
    target.unlink()
    old.write_text("# 用户写的群聊介绍\n\n- 主要职责：媒体协作\n", encoding="utf-8")
    ensure_home(home)
    assert not old.exists()
    assert "媒体协作" in target.read_text(encoding="utf-8")
    old.write_text("# 另一份介绍\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不同内容"):
        ensure_home(home)
    assert old.read_text(encoding="utf-8") == "# 另一份介绍\n"
    assert "媒体协作" in target.read_text(encoding="utf-8")


def test_old_assistant_skill_reference_is_migrated_without_replacing_custom_tools(tmp_path):
    home = ensure_home(tmp_path / "migration-home")
    assistant = home / "agents" / "assistant.toml"
    old = assistant.read_text().replace('"skill-creator"', '"dynamic_plan"').replace('"skill_create", ', '')
    assistant.write_text(old)
    ensure_home(home)
    updated = assistant.read_text()
    assert '"skill-creator"' in updated and '"skill_create"' in updated
    assert '"dynamic_plan"' not in updated
    assert validate_home(home)["agents"]["assistant"]["extensions"]["skills"] == ["skill-creator"]


def test_lan_local_model_requires_explicit_http_opt_in(tmp_path):
    home = ensure_home(tmp_path / "local-home")
    models = home / "models.toml"
    original = models.read_text()
    models.write_text(original.replace("http://127.0.0.1:11434/v1", "http://192.168.1.20:11434/v1"))
    with pytest.raises(ValueError, match="Invalid endpoint"):
        validate_home(home)
    models.write_text(models.read_text().replace(
        'base_url = "http://192.168.1.20:11434/v1"\nallow_no_key = true\nallow_insecure_http = false',
        'base_url = "http://192.168.1.20:11434/v1"\nallow_no_key = true\nallow_insecure_http = true',
    ))
    assert validate_home(home)["models"]["providers"]["ollama"]["allow_insecure_http"] is True


def test_existing_model_windows_are_added_only_for_matching_builtins(tmp_path):
    home = ensure_home(tmp_path / "existing")
    models = home / "models.toml"
    original = models.read_text()
    models.write_text(original.replace("[models.default_fast]\ncontext_window = 128000",
                                       "[models.default_fast]")
                      .replace("[models.ollama_local]\n# Ollama often serves a smaller num_ctx than the model's advertised maximum.\ncontext_window = 4096",
                               "[models.ollama_local]\n# Ollama often serves a smaller num_ctx than the model's advertised maximum."))
    ensure_home(home)
    import tomllib
    with models.open("rb") as source:
        configured = tomllib.load(source)["models"]
    assert configured["default_fast"]["context_window"] == 128000
    assert configured["ollama_local"]["context_window"] == 4096
    models.write_text(models.read_text().replace('remote_id = "qwen2.5:7b"', 'remote_id = "qwen3:0.6b"')
                      .replace("context_window = 4096\n", "", 1))
    ensure_home(home)
    import pytest
    with pytest.raises(ValueError, match="ollama_local.*context_window"):
        validate_home(home)


def test_custom_model_without_window_is_rejected(tmp_path):
    home = ensure_home(tmp_path / "custom-model")
    models = home / "models.toml"
    with models.open("a", encoding="utf-8") as output:
        output.write('\n[models.custom_local]\nprovider = "ollama"\nremote_id = "qwen3:0.6b"\n')
    with pytest.raises(ValueError, match="custom_local.*context_window"):
        validate_home(home)
