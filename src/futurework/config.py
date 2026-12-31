"""Adapt user-owned TOML definitions into the runtime configuration snapshot."""

from importlib.resources import files
import errno
from pathlib import Path
import tomllib

from futurework.config_store.loader import load_user_config
from futurework.config_store.friend_migration import private_tools
from futurework.runtime.tool_dispatch import PUBLIC_TOOLS, REPLAY_SAFE_TOOLS, SCHEMAS
from futurework.extension_system.user_tools import discover_user_tools
from futurework.extension_system.skill_tools import SKILL_TOOLS
from futurework.kinds import ASSISTANT


WEB_DIRECTORY = files("futurework").joinpath("web")
DEFAULT_CONFIG = files("futurework").joinpath("defaults", "app.toml")
DEFAULT_CONTEXT = files("futurework").joinpath("defaults", "context.toml")
DEFAULT_TOOLS = files("futurework").joinpath("defaults", "tools.toml")
DEFAULT_MEDIA = files("futurework").joinpath("defaults", "media.toml")
DEFAULT_EXTENSIONS = files("futurework").joinpath("defaults", "extensions.toml")
DEFAULT_RUNTIME = files("futurework").joinpath("defaults", "runtime.toml")


def _merge(base: dict, override: dict) -> dict:
    """Merge user app settings over bundled defaults without changing either input."""
    result = dict(base)
    for key, value in override.items():
        result[key] = _merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def load_config(home: Path) -> dict:
    """Load validated files and materialize Agent and Team database projections."""
    raw = load_user_config(home)
    with DEFAULT_CONFIG.open("rb") as source:
        bundled = tomllib.load(source)
    config = _merge(bundled, raw["app"])
    retries = config["model"]["truncation_retries"]
    if type(retries) is not int or retries < 0:
        raise ValueError("model.truncation_retries must be a non-negative integer")
    for key in ("initial_tool_calls", "additional_tool_calls", "max_calls_per_round"):
        value = config["tool_runtime"][key]
        if type(value) is not int or value <= 0:
            raise ValueError(f"tool_runtime.{key} must be a positive integer")
    roots = config["tool_runtime"]["writable_roots"]
    if not isinstance(roots, list) or any(not isinstance(root, str) or not Path(root).expanduser().is_absolute() for root in roots):
        raise ValueError("tool_runtime.writable_roots must be a list of absolute directories")
    directory = config["directory_search"]
    if any(type(directory.get(key)) is not int or directory[key] <= 0
           for key in ("default_top_k", "max_top_k", "max_query_chars", "max_profile_chars")) or \
       directory["default_top_k"] > directory["max_top_k"] or \
       type(directory.get("min_score")) not in (int, float) or not 0 <= directory["min_score"] <= 1 or \
       type(directory.get("coverage_weight")) not in (int, float) or not 0 <= directory["coverage_weight"] <= 1 or \
       any(type(directory.get(key)) not in (int, float) or directory[key] <= 0 for key in
           ("name_weight", "role_weight", "capability_weight", "member_weight", "profile_weight")):
        raise ValueError("app.toml [directory_search] contains invalid search limits or weights")
    config["user_tools"] = discover_user_tools(home)
    if set(config["user_tools"]) & set(SCHEMAS):
        raise ValueError("user Tool ID conflicts with a built-in Tool")
    config["permissions"]["available_tools"] = [*PUBLIC_TOOLS, *config["user_tools"]]
    config["permissions"]["safe_default_tools"] = [name for name in config["permissions"]["safe_default_tools"] if name in SCHEMAS]
    required = set(bundled["permissions"]["approval_required_tools"]) | set(config["permissions"]["approval_required_tools"])
    config["permissions"]["approval_required_tools"] = [name for name in SCHEMAS if name in required]
    config["permissions"]["approval_required_tools"].extend(config["user_tools"])
    assistant = raw["agents"][ASSISTANT]
    config["ui"]["assistant_name"] = assistant["name"]
    config["ui"]["assistant_role"] = assistant["role"]
    config["models"] = raw["models"]
    with files("futurework").joinpath("defaults", "models.toml").open("rb") as source:
        model_defaults = tomllib.load(source)
    for section in ("ranking", "local_servers"):
        config["models"][section] = _merge(model_defaults[section], raw["models"].get(section, {}))
    if any(type(config["model_discovery"].get(key)) is not int or config["model_discovery"][key] <= 0
           for key in ("refresh_seconds", "timeout_seconds", "fallback_context_window")):
        raise ValueError("app.toml [model_discovery] requires positive integer values")
    with DEFAULT_RUNTIME.open("rb") as source:
        runtime_defaults = tomllib.load(source)
    config["retry"] = {}
    for layer in ("task_retry", "agent_retry", "team_retry"):
        policy = _merge(runtime_defaults[layer], raw["settings"]["runtime"].get(layer, {}))
        if (type(policy.get("max_attempts")) is not int or not 1 <= policy["max_attempts"] <= 5
                or any(type(policy.get(key)) not in (int, float) or policy[key] < 0
                       for key in ("base_backoff_seconds", "max_backoff_seconds"))
                or policy["base_backoff_seconds"] > policy["max_backoff_seconds"]):
            raise ValueError(f"invalid runtime.toml [{layer}] retry policy")
        config["retry"][layer] = policy
    config["agent_backends"] = raw["backends"]
    config["agent_execution"] = {agent_id: item.get("execution", {"kind": "native"})
                                  for agent_id, item in raw["agents"].items()}
    with DEFAULT_MEDIA.open("rb") as source:
        media_defaults = tomllib.load(source)
    user_media = home / "media.toml"
    media_settings = tomllib.loads(user_media.read_text(encoding="utf-8")) if user_media.exists() else {}
    config["media"] = _merge(media_defaults["media"], media_settings.get("media", {}))
    if any(type(config["media"][key]) is not int or config["media"][key] <= 0 for key in
           ("request_timeout_seconds", "task_timeout_seconds", "poll_interval_seconds", "max_image_bytes",
            "max_video_bytes", "max_video_frames", "video_frame_width", "video_timeout_seconds", "max_edit_seconds", "max_video_width")):
        raise ValueError("media.toml contains invalid limits")
    if any(not isinstance(config["media"].get(key), str) or not config["media"][key] for key in ("ffmpeg_path", "ffprobe_path")):
        raise ValueError("media.toml video executables are invalid")
    config["home"] = home
    config["skill_policy"] = raw["settings"]["extensions"]["policy"]
    with DEFAULT_EXTENSIONS.open("rb") as source:
        extension_defaults = tomllib.load(source)
    config["skill_creator"] = _merge(extension_defaults["skill_creator"],
                                    raw["settings"]["extensions"].get("skill_creator", {}))
    config["skill_marketplace"] = _merge(extension_defaults["skill_marketplace"],
                                          raw["settings"]["extensions"].get("skill_marketplace", {}))
    config["mcp_marketplace"] = _merge(extension_defaults["mcp_marketplace"],
                                        raw["settings"]["extensions"].get("mcp_marketplace", {}))
    mcp_marketplace = config["mcp_marketplace"]
    if (mcp_marketplace["registry_url"] != extension_defaults["mcp_marketplace"]["registry_url"] or
            any(type(mcp_marketplace.get(key)) is not int or mcp_marketplace[key] <= 0 for key in
                ("timeout_seconds", "max_query_chars", "search_limit", "max_response_bytes", "max_package_args", "max_arg_chars"))):
        raise ValueError("extensions.toml MCP marketplace settings are invalid")
    marketplace = config["skill_marketplace"]
    if any(type(marketplace.get(key)) is not int or marketplace[key] <= 0 for key in
           ("timeout_seconds", "max_query_chars", "search_per_source", "max_download_bytes", "max_file_bytes", "max_files")) or \
       marketplace["max_file_bytes"] > marketplace["max_download_bytes"]:
        raise ValueError("extensions.toml Skill marketplace settings are invalid")
    if any(type(config["skill_creator"].get(name)) is not int or config["skill_creator"][name] <= 0 for name in
           ("max_name_chars", "max_description_chars", "max_instructions_chars")):
        raise ValueError("extensions.toml Skill creator limits must be positive integers")
    config["workflow"] = _merge(extension_defaults["workflow"], raw["settings"]["extensions"].get("workflow", {}))
    if any(type(config["workflow"].get(name)) is not int or config["workflow"][name] <= 0 for name in
           ("max_steps", "max_input_chars", "max_output_chars")):
        raise ValueError("extensions.toml workflow limits must be positive integers")
    config["mcp"] = _merge(extension_defaults["mcp"], raw["settings"]["extensions"].get("mcp", {}))
    if type(config["mcp"].get("timeout_seconds")) is not int or config["mcp"]["timeout_seconds"] <= 0 or \
       type(config["mcp"].get("max_output_chars")) is not int or config["mcp"]["max_output_chars"] <= 0 or \
       type(config["mcp"].get("shutdown_timeout_seconds")) is not int or config["mcp"]["shutdown_timeout_seconds"] <= 0 or \
       not isinstance(config["mcp"].get("protocol_version"), str):
        raise ValueError("extensions.toml MCP settings are invalid")
    with DEFAULT_TOOLS.open("rb") as source:
        tool_defaults = tomllib.load(source)
    config["tool_execution"] = _merge(tool_defaults["execution"], raw["settings"]["tools"].get("execution", {}))
    policy = config["tool_execution"]
    policy["require_approval_for"] = list(dict.fromkeys(
        [*policy["require_approval_for"], "manage_friend", "manage_team", "provision_ability", "workflow_run",
         *config["user_tools"],
         *(name for name, item in SKILL_TOOLS.items() if item.get("approval_required"))]))
    policy["retry_read_tools"] = list(dict.fromkeys(
        [*policy["retry_read_tools"], *(name for name, item in SKILL_TOOLS.items() if item.get("retry_safe"))]))
    if any(type(policy[key]) is not int or policy[key] < 1 for key in ("max_attempts", "max_input_chars", "max_output_chars")):
        raise ValueError("invalid tool execution integer limit")
    if any(type(policy[key]) not in (int, float) or policy[key] <= 0 for key in
           ("base_backoff_seconds", "max_backoff_seconds", "call_timeout_seconds", "approval_poll_seconds")):
        raise ValueError("invalid tool execution duration")
    if type(policy["input_correction_prompts"]) is not int or policy["input_correction_prompts"] < 0:
        raise ValueError("invalid input correction prompt limit")
    if policy["max_backoff_seconds"] < policy["base_backoff_seconds"]:
        raise ValueError("tool execution max backoff must cover base backoff")
    for key in ("require_approval_for", "retry_read_tools"):
        if not isinstance(policy[key], list) or any(name not in SCHEMAS and name not in config["user_tools"] for name in policy[key]):
            raise ValueError(f"invalid tool execution {key}")
    if not set(policy["retry_read_tools"]).issubset(REPLAY_SAFE_TOOLS):
        raise ValueError("tool retries are restricted to replay-safe built-ins")
    if (not isinstance(policy["retry_http_statuses"], list)
            or any(type(status) is not int or not 100 <= status <= 599 for status in policy["retry_http_statuses"])
            or type(policy["retry_http_5xx"]) is not bool
            or not isinstance(policy["retry_system_errors"], list)):
        raise ValueError("invalid tool retry error classes")
    if any(not isinstance(name, str) or not hasattr(errno, name) for name in policy["retry_system_errors"]):
        raise ValueError("invalid tool retry system error name")
    with DEFAULT_CONTEXT.open("rb") as source:
        context_defaults = tomllib.load(source)
    config["memory"] = _merge(context_defaults["memory"], raw["settings"]["context"].get("memory", {}))
    config["compaction"] = _merge(context_defaults["compaction"], raw["settings"]["context"].get("compaction", {}))
    config["trace"] = _merge(context_defaults["trace"], raw["settings"]["context"].get("trace", {}))
    if type(config["trace"].get("enabled")) is not bool:
        raise ValueError("context.toml [trace] enabled must be a boolean")
    if type(config["memory"]["search_enabled"]) is not bool:
        raise ValueError("context.toml memory.search_enabled must be a boolean")
    if any(type(value) is not int or value <= 0
           for key, value in config["memory"].items() if key != "search_enabled"):
        raise ValueError("context.toml [memory] values must be positive integers")
    compact = config["compaction"]
    if type(compact["enabled"]) is not bool or not 0 < compact["trigger_ratio"] <= 1:
        raise ValueError("invalid context.toml [compaction] switch or ratio")
    if any(type(value) is not int or value <= 0 for key, value in compact.items()
           if key not in {"enabled", "trigger_ratio"}):
        raise ValueError("context.toml [compaction] token and size limits must be positive integers")
    if compact["preserve_head_chars"] + compact["preserve_tail_chars"] >= compact["max_inline_message_chars"]:
        raise ValueError("compaction inline message limit must exceed preserved head and tail")
    config["agent_extensions"] = {agent_id: item.get("extensions", {}) for agent_id, item in raw["agents"].items()}
    config["user_profile"] = raw["settings"]["context"].get("user_profile", {"max_chars": 500})
    if any(type(config["schedule"].get(key)) is not int or config["schedule"][key] <= 0
           for key in ("poll_seconds", "min_interval_seconds", "max_prompt_chars")):
        raise ValueError("schedule settings must be positive integers")
    if type(config["user_profile"].get("max_chars")) is not int or not 1 <= config["user_profile"]["max_chars"] <= 500:
        raise ValueError("context.toml user_profile.max_chars must be between 1 and 500")
    if type(config["worker"].get("mark_interrupted_failed")) is not bool:
        raise ValueError("app.toml worker.mark_interrupted_failed must be boolean")
    config["model"]["available_models"] = list(raw["models"]["models"])
    if config["model"]["default_model"] not in config["model"]["available_models"]:
        raise ValueError("app.toml default_model must name an alias in models.toml")
    decision = config["model"].get("decision_model")
    if decision and raw["models"]["models"].get(decision, {}).get("model_type") != "decision":
        raise ValueError("app.toml decision_model must name a decision model in models.toml")
    if config["model"]["provider"] != "registry":
        raise ValueError("model.provider must be registry")
    config["assistant"] = assistant
    with files("futurework").joinpath("defaults", "prompts.toml").open("rb") as source:
        config["prompts"] = _merge(tomllib.load(source), raw["settings"]["prompts"])
    # Existing installations may still override the two original app-level instructions.
    for section, key, target in (("model", "system_prompt", "system"), ("execution", "step_instruction", "step")):
        if key in raw["app"].get(section, {}):
            config["prompts"]["agent"][target] = raw["app"][section][key]
    config["agent_instructions"] = {}
    config["private_tools"] = {}
    config["service_labels"] = {ASSISTANT: assistant["name"]}
    # Privileged tools are assigned by the shipped definitions only. User
    # definitions may customize instructions but cannot grant themselves access.
    friends = files("futurework").joinpath("abilities", "friends")
    for agent_id, agent in raw["agents"].items():
        source = friends.joinpath(agent_id + ".toml")
        defaults = tomllib.loads(source.read_text(encoding="utf-8")) if source.is_file() else {}
        config["agent_instructions"][agent_id] = _merge(defaults.get("instructions", {}), agent.get("instructions", {}))
        tools = private_tools(defaults)
        if tools:
            config["private_tools"][agent_id] = tools
        for key in [*tools, defaults.get("service")]:
            if key:
                config["service_labels"][key] = f"{agent['name']} {agent_id}"

    config["agents"] = {"seed": []}
    for agent in raw["agents"].values():
        if agent["id"] == ASSISTANT:
            continue
        config["agents"]["seed"].append({
            "id": agent["id"], "name": agent["name"], "role": agent["role"],
            "icon": agent.get("icon", agent["name"][0]),
            "color": agent.get("color", config["ui"]["default_agent_color"]),
            "ink": agent.get("ink", config["ui"]["default_agent_ink"]),
            "model": agent.get("model", {}).get("id", config["model"]["default_model"]),
            "tools": agent.get("tools", agent.get("permissions", {}).get("tools", [])),
            "capabilities": agent.get("capabilities", {}),
            "approval": agent.get("approval", True), "status": agent.get("status", "active"),
        })
    agent_names = {agent["id"]: agent["name"] for agent in config["agents"]["seed"]}
    config["groups"] = {"seed": []}
    config["group_reply"] = {}
    for group in raw["teams"].values():
        config["group_reply"][group["id"]] = group.get("reply", {})
        config["groups"]["seed"].append({
            "id": group["id"], "name": group["name"],
            "role": group.get("role", "、".join(agent_names[member] for member in group["members"])),
            "icon": group.get("icon", group["name"][0]),
            "color": group.get("color", config["ui"]["default_agent_color"]),
            "ink": group.get("ink", config["ui"]["default_agent_ink"]),
            "members": group["members"], "status": group.get("status", "active"),
            "mode": group["mode"],
        })
    config["installed_extensions"] = raw["installed_extensions"]
    return config


def database_path(config: dict, home: Path, override: Path | None = None) -> Path:
    """Resolve relative SQLite paths below the selected user home."""
    path = Path(override or config["server"]["database_path"])
    return path if path.is_absolute() else home / path
