"""Read user TOML files into a validated startup configuration snapshot."""

import re
import tomllib
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from futurework.integrations.model_gateway.types import output_token_limit
from futurework.extension_system.skill_loader import load_skills
from futurework.extension_system.workflow_runner import WorkflowRunner
from futurework.extension_system.mcp_client import MCPClient
from futurework.kinds import ASSISTANT, CONTROLLED, EXECUTION_KINDS, FRIEND, NATIVE, SWARM, TEAM, HTTP, PROCESS, CLI


ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def validate_backend_profile(name: str, profile: dict, defaults: dict) -> None:
    """Check a proposed profile using the same rules as startup."""
    if not isinstance(profile, dict):
        raise ValueError(f"Invalid Agent backend profile: {name}")
    profile = {**defaults, **profile}
    if "endpoint" in profile:
        try:
            if not isinstance(profile["endpoint"], str):
                raise ValueError
            endpoint = urlsplit(profile["endpoint"])
            _ = endpoint.port
        except ValueError:
            raise ValueError(f"Invalid Agent backend endpoint or port: {name}") from None
        if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.fragment or endpoint.query:
            raise ValueError(f"Invalid Agent backend endpoint: {name}")
        if endpoint.scheme == "http" and endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError(f"HTTP Agent backend must use loopback: {name}")
    if "health_path" in profile:
        path = profile["health_path"]
        if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_-][A-Za-z0-9_./-]*", path) or ".." in path:
            raise ValueError("health_path must be a local path such as /health")
    if "arguments" in profile and (not isinstance(profile["arguments"], list)
                                   or any(not isinstance(arg, str) for arg in profile["arguments"])):
        raise ValueError(f"Agent backend arguments must be a string array: {name}")
    if "health_arguments" in profile and (not isinstance(profile["health_arguments"], list)
                                          or any(not isinstance(arg, str) for arg in profile["health_arguments"])):
        raise ValueError(f"Agent backend health_arguments must be a string array: {name}")
    if profile.get("response_format", "text") not in {"text", "json"}:
        raise ValueError(f"Agent backend response_format is invalid: {name}")
    if profile.get("response_source", "stdout") not in {"stdout", "file"}:
        raise ValueError(f"Agent backend response_source is invalid: {name}")
    for field in ("response_path", "response_item_path", "response_fallback_path", "failure_path"):
        if field in profile and (not isinstance(profile[field], str)
                                 or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", profile[field])):
            raise ValueError(f"Agent backend {field} is invalid: {name}")
    if "failure_values" in profile and (not isinstance(profile["failure_values"], list)
                                        or any(type(value) not in {str, bool, int} for value in profile["failure_values"])):
        raise ValueError(f"Agent backend failure_values is invalid: {name}")
    if "executable_dir_in_path" in profile and type(profile["executable_dir_in_path"]) is not bool:
        raise ValueError(f"Agent backend executable_dir_in_path is invalid: {name}")
    if "approval_protocol" in profile and profile["approval_protocol"] != "jsonl-v1":
        raise ValueError(f"Agent backend approval_protocol is invalid: {name}")
    if "environment" in profile and (not isinstance(profile["environment"], list)
                                      or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
                                             for key in profile["environment"])):
        raise ValueError(f"Agent backend environment must list variable names: {name}")
    if "auth_env" in profile and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", profile["auth_env"]):
        raise ValueError(f"Agent backend auth_env is invalid: {name}")
    for limit in ("timeout_seconds", "health_timeout_seconds", "max_output_bytes", "max_answer_chars", "max_input_chars", "history_messages"):
        if limit in profile and (type(profile[limit]) is not int or profile[limit] <= 0):
            raise ValueError(f"Invalid Agent backend {limit}: {name}")


def validate_execution_profile(agent_id: str, kind: str, profile: dict) -> None:
    """Check the selected execution mode before persisting a new friend."""
    if kind == HTTP and not profile.get("endpoint"):
        raise ValueError(f"HTTP Agent {agent_id} needs a fixed endpoint")
    if kind in {PROCESS, CLI} and not profile.get("executable"):
        raise ValueError(f"External Agent {agent_id} needs an executable")
    if kind == CLI:
        args = profile.get("arguments")
        if not isinstance(args, list) or not args or not any("{prompt}" in arg or "{message}" in arg for arg in args):
            raise ValueError(f"CLI Agent {agent_id} needs arguments containing {{prompt}} or {{message}}")
        if any(re.search(r"\{[^{}]+\}", arg) and
               any(field not in {"prompt", "message", "scope_id", "session_id", "workdir", "timeout_seconds", "output_file"}
                   for field in re.findall(r"\{([^{}]+)\}", arg)) for arg in args):
            raise ValueError(f"CLI Agent {agent_id} has an unsupported argument placeholder")
        if profile.get("response_source") == "file" and not any("{output_file}" in arg for arg in args):
            raise ValueError(f"CLI Agent {agent_id} must pass {{output_file}} to receive a file response")
        if profile.get("response_item_path") and profile.get("response_format") != "json":
            raise ValueError(f"CLI Agent {agent_id} response_item_path requires JSON")
    if profile.get("approval_protocol") and kind != PROCESS:
        raise ValueError(f"Agent {agent_id} approval_protocol requires process execution")


def read_toml(path: Path) -> dict:
    """Parse one TOML document while retaining its path in validation errors."""
    try:
        with path.open("rb") as source:
            return tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"Cannot read {path}: {error}") from error


def read_definitions(directory: Path) -> dict[str, dict]:
    """Read direct TOML children and require file stems to match safe IDs."""
    result = {}
    for path in sorted(directory.glob("*.toml")):
        item = read_toml(path)
        item_id = item.get("id")
        if item_id != path.stem or not ID_PATTERN.fullmatch(path.stem):
            raise ValueError(f"Definition ID must match a safe filename: {path}")
        result[item_id] = item
    return result


def load_user_config(home: Path) -> dict:
    """Load app, model, Agent, Team, and extension references in dependency order."""
    app = read_toml(home / "app.toml")
    server = app.get("server", {})
    if server.get("host") not in {"127.0.0.1", "localhost", "::1"} or not isinstance(server.get("port"), int) or not 1 <= server["port"] <= 65535:
        raise ValueError(f"Invalid loopback server configuration in {home / 'app.toml'}")
    models = read_toml(home / "models.toml")
    backends_path = home / "agent_backends.toml"
    with files("futurework").joinpath("defaults", "agent_backends.toml").open("rb") as source:
        bundled_backends = tomllib.load(source)
    user_backends = read_toml(backends_path) if backends_path.exists() else {}
    if not isinstance(user_backends.get("profiles", {}), dict) or not isinstance(user_backends.get("defaults", {}), dict):
        raise ValueError("agent_backends.toml profiles and defaults must be tables")
    if any(not isinstance(profile, dict) for profile in user_backends.get("profiles", {}).values()):
        raise ValueError("agent_backends.toml profile entries must be tables")
    profile_names = set(bundled_backends.get("profiles", {})) | set(user_backends.get("profiles", {}))
    backends = {"defaults": {**bundled_backends.get("defaults", {}),
                              **user_backends.get("defaults", {})},
                "profiles": {
                    name: {**bundled_backends.get("profiles", {}).get(name, {}),
                           **user_backends.get("profiles", {}).get(name, {})}
                    for name in profile_names}}
    if not isinstance(backends.get("profiles"), dict):
        raise ValueError("agent_backends.toml needs [profiles.*] tables")
    defaults = backends.get("defaults", {})
    if not isinstance(defaults, dict):
        raise ValueError("agent_backends.toml [defaults] must be a table")
    for name, profile in backends["profiles"].items():
        validate_backend_profile(name, profile, defaults)
    settings = {name: read_toml(home / f"{name}.toml") for name in (
        "tools", "matching", "planner", "runtime", "context", "extensions"
    )}
    with files("futurework").joinpath("defaults", "extensions.toml").open("rb") as source:
        extension_defaults = tomllib.load(source)
    workflow_limits = {**extension_defaults["workflow"], **settings["extensions"].get("workflow", {})}
    mcp_settings = {**extension_defaults["mcp"], **settings["extensions"].get("mcp", {})}
    agents = read_definitions(home / "agents")
    if set(agents) != {ASSISTANT}:
        raise ValueError("agents/ 只能包含 assistant.toml；好友定义应放在 abilities/friends/")
    agents.update(read_definitions(home / "abilities" / "friends"))
    teams = read_definitions(home / "abilities" / "teams")
    if ASSISTANT not in agents:
        raise ValueError(f"Missing required Agent: {home / 'agents' / 'assistant.toml'}")
    if set(agents) & set(teams):
        raise ValueError("Agent and Team IDs must not overlap because conversation scopes share IDs")
    model_aliases = set(models.get("models", {}))
    providers = models.get("providers", {})
    for provider_id, provider in providers.items():
        if provider.get("adapter") not in {"openai_chat", "systemone", "anthropic_messages", "http_provider"}:
            raise ValueError(f"Unknown adapter for provider {provider_id}")
        url = provider.get("base_url", "")
        dynamic_url = provider.get("adapter") == "http_provider" and isinstance(url, str) and re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", url)
        parts = urlsplit(url) if isinstance(url, str) and not dynamic_url else None
        loopback = parts is not None and parts.hostname in {"127.0.0.1", "localhost", "::1"}
        http_allowed = parts is not None and parts.scheme == "http" and (loopback or provider.get("allow_insecure_http") is True)
        query_allowed = provider.get("adapter") == "http_provider"
        valid_literal = parts is not None and parts.hostname and (parts.scheme == "https" or http_allowed) and not (parts.username or parts.password or parts.fragment or (parts.query and not query_allowed))
        if (not (dynamic_url or valid_literal)
                or (not provider.get("api_key_env") and provider.get("allow_no_key") is not True)):
            raise ValueError(f"Invalid endpoint or key reference for provider {provider_id}")
    for alias, model in models.get("models", {}).items():
        if model.get("provider") not in providers or not model.get("remote_id"):
            raise ValueError(f"Invalid model alias {alias} in {home / 'models.toml'}")
        if model.get("model_type", "text") not in {"text", "vision", "image_generation", "image_edit", "video_generation", "decision"}:
            raise ValueError(f"Invalid model type for {alias}")
        window = model.get("context_window")
        if type(window) is not int or window <= 0:
            raise ValueError(f"模型 {alias} 必须在 {home / 'models.toml'} 中配置正整数 context_window")
        reserve = output_token_limit(model, app.get("model", {}).get("max_output_tokens", 8192))
        if type(reserve) is not int or reserve <= 0 or (model.get("model_type", "text") in {"text", "vision"} and reserve >= window):
            raise ValueError(f"模型 {alias} 的 max_output_tokens 必须为正整数且小于 context_window")
    for agent_id, agent in agents.items():
        if not agent.get("name") or not agent.get("role") or not isinstance(agent.get("capabilities", {}), dict):
            raise ValueError(f"Incomplete Agent definition: {home / 'agents' / f'{agent_id}.toml'}")
        execution = agent.get("execution", {"kind": NATIVE})
        kind = execution.get("kind", NATIVE)
        if kind not in EXECUTION_KINDS:
            raise ValueError(f"Unknown execution backend for agent {agent_id}: {kind}")
        if kind == NATIVE:
            model_config = agent.get("model")
            if not isinstance(model_config, dict):
                raise ValueError(f"Agent {agent_id} needs a [model] table with id = \"default_fast\"")
            model_alias = model_config.get("id")
            if model_alias not in model_aliases:
                raise ValueError(f"Unknown model alias {model_alias!r} in agent {agent_id}")
        else:
            profile = backends["profiles"].get(execution.get("profile"))
            if not profile:
                raise ValueError(f"Unknown execution profile for agent {agent_id}")
            validate_execution_profile(agent_id, kind, profile)
        extensions = agent.get("extensions", {})
        if not isinstance(extensions, dict):
            raise ValueError(f"Invalid extensions for Agent {agent_id}")
        for extension_type in ("skills", "workflows", "mcp"):
            values = extensions.get(extension_type, [])
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values) or len(values) != len(set(values)):
                raise ValueError(f"Invalid {extension_type} for Agent {agent_id}")
        load_skills(home, extensions.get("skills", []), settings["extensions"]["policy"].get("max_skill_chars", 12000))
        runner = WorkflowRunner(home, workflow_limits)
        for workflow_id in extensions.get("workflows", []):
            runner.load(workflow_id)
        client = MCPClient(home, mcp_settings)
        for server_id in extensions.get("mcp", []):
            client._manifest(server_id)
        if extensions.get("mcp") and not {"mcp_list", "mcp_call"}.issubset(agent.get("tools", [])):
            raise ValueError(f"Agent {agent_id} must grant mcp_list and mcp_call for MCP")
    for team_id, team in teams.items():
        if not team.get("name"):
            raise ValueError(f"Incomplete Team definition: {home / 'teams' / f'{team_id}.toml'}")
        if team.get("mode") not in {SWARM, CONTROLLED}:
            raise ValueError(f"Unknown group mode in team {team_id}")
        members = team.get("members", [])
        if not isinstance(members, list) or len(members) != len(set(members)) or any(member not in agents or member == "assistant" for member in members):
            raise ValueError(f"Invalid members in team {team_id}")
        controller = team.get("controller")
        if team["mode"] == CONTROLLED and (not controller or controller.get("agent_id") != ASSISTANT):
            raise ValueError(f"Controlled team {team_id} requires assistant controller")
        if team["mode"] == SWARM and controller:
            raise ValueError(f"Swarm team {team_id} cannot have a controller")
        reply = team.get("reply", {})
        if any(not isinstance(reply.get(key, 1), int) or reply.get(key, 1) <= 0
               for key in ("max_responders_per_round", "max_rounds", "max_total_model_calls")):
            raise ValueError(f"Invalid reply limits in team {team_id}")
        if team["mode"] == CONTROLLED and reply.get("max_total_model_calls", 8) < 3:
            raise ValueError(f"Controlled team {team_id} needs at least three model calls")
    installed = {
        "skills": sorted(str(path.relative_to(home)) for root in (home / "skills", home / "abilities" / "skills") for path in root.rglob("SKILL.md")),
        "workflows": sorted(str(path.relative_to(home)) for root in (home / "workflows", home / "abilities" / "workflows") for path in root.rglob("workflow.toml")),
        "mcp": sorted(str(path.relative_to(home)) for root in (home / "mcp", home / "abilities" / "mcp") for path in (*root.glob("*.toml"), *root.glob("*/manifest.toml")) if path.name != "README.md"),
    }
    bundled = files("futurework").joinpath("abilities")
    for kind, filename in (("skills", "SKILL.md"), ("workflows", "workflow.toml")):
        for package in bundled.joinpath(kind).iterdir():
            if package.joinpath(filename).is_file():
                installed[kind].append(f"abilities/{kind}/{package.name}/{filename}")
    for package in bundled.joinpath("mcp").iterdir():
        if package.joinpath("manifest.toml").is_file():
            installed["mcp"].append(f"abilities/mcp/{package.name}/manifest.toml")
    available_workflows = []
    runner = WorkflowRunner(home, workflow_limits)
    for path in installed["workflows"]:
        try:
            runner.load(Path(path).parent.name)
        except (ValueError, OSError):
            continue
        available_workflows.append(path)
    installed["workflows"] = available_workflows
    available_mcp = []
    client = MCPClient(home, mcp_settings)
    for path in installed["mcp"]:
        item = Path(path)
        server_id = item.parent.name if item.name == "manifest.toml" else item.stem
        try:
            client._manifest(server_id)
        except (ValueError, OSError):
            continue
        available_mcp.append(path)
    installed["mcp"] = available_mcp
    installed = {kind: sorted(set(paths)) for kind, paths in installed.items()}
    return {"app": app, "models": models, "backends": backends, "settings": settings,
            "agents": agents, "teams": teams, "installed_extensions": installed}
