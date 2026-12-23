"""Register a new external Agent friend and backend profile as validated user TOML."""

from __future__ import annotations

import fcntl
import json
import re
import shutil
from pathlib import Path

import tomlkit

from futurework.abilities.tools.management import atomic_text
from futurework.config import load_config
from futurework.config_store.loader import validate_backend_profile, validate_execution_profile
from futurework.environment import ensure_environment_file


IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PROFILE_FIELDS = {
    "executable", "arguments", "health_arguments", "workdir", "endpoint", "health_path", "auth_env",
    "response_source", "response_format", "response_path", "response_item_path",
    "response_fallback_path", "failure_path", "failure_values", "environment",
    "timeout_seconds", "health_timeout_seconds", "history_messages", "max_input_chars",
    "max_output_bytes", "max_answer_chars", "executable_dir_in_path", "node_bin",
    "approval_protocol",
}


def _id(value: object, label: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or len(value) > 64:
        raise ValueError(f"invalid {label} ID")
    return value


def _validate(friend: dict, backend: dict, config: dict) -> tuple[str, str, str]:
    """Reject unknown fields, secrets, inconsistent protocol choices and collisions."""
    if not isinstance(friend, dict) or not isinstance(backend, dict):
        raise ValueError("friend and backend must be objects")
    if set(friend) != {"id", "name", "role", "capabilities"}:
        raise ValueError("friend needs id, name, role and capabilities only")
    unsupported = set(backend) - PROFILE_FIELDS - {"id", "kind"}
    if unsupported:
        fields = ", ".join(sorted(key if ENV_NAME.fullmatch(key) else "<invalid>" for key in unsupported))
        hint = (" HTTP uses POST and futurework-agent-v1 automatically. Supply endpoint as a URL only."
                if backend.get("kind") == "http" else "")
        raise ValueError(f"Remove unsupported backend fields: {fields}.{hint}")
    friend_id, profile_id = _id(friend["id"], "friend"), _id(backend.get("id"), "profile")
    if friend_id == "assistant" or friend_id in config["agent_execution"] or \
       friend_id in {item["id"] for item in config["groups"]["seed"]}:
        raise FileExistsError(f"Agent ID already exists: {friend_id}")
    if len(config["agents"]["seed"]) >= config["limits"]["max_agents"]:
        raise ValueError("configured Agent friend limit reached")
    if profile_id in config["agent_backends"]["profiles"]:
        raise FileExistsError(f"backend profile already exists: {profile_id}")
    name, role = friend["name"], friend["role"]
    if not isinstance(name, str) or not name.strip() or len(name) > config["limits"]["max_agent_name_chars"] or \
       not isinstance(role, str) or not role.strip() or len(role) > config["limits"]["max_agent_role_chars"]:
        raise ValueError("invalid Agent name or role")
    if name in {config["assistant"]["name"], *(item["name"] for item in config["agents"]["seed"])}:
        raise ValueError("Agent display name already exists")
    capabilities = friend["capabilities"]
    if not isinstance(capabilities, dict) or not capabilities or \
       any(not isinstance(key, str) or not key or type(value) not in {int, float} or not 0 < value <= 1
           for key, value in capabilities.items()):
        raise ValueError("capabilities must map names to scores in (0, 1]")
    kind = backend.get("kind")
    if kind not in {"cli", "process", "http"}:
        raise ValueError("backend kind must be cli, process or http")
    if kind in {"cli", "process"}:
        if not isinstance(backend.get("executable"), str) or not backend["executable"]:
            raise ValueError("CLI/process backend needs executable")
        if not isinstance(backend.get("arguments"), list) or \
           any(not isinstance(arg, str) for arg in backend["arguments"]):
            raise ValueError("CLI/process backend needs an arguments array")
        if kind == "cli" and not any("{prompt}" in arg or "{message}" in arg for arg in backend["arguments"]):
            raise ValueError("CLI arguments need {prompt} or {message}")
    elif not isinstance(backend.get("endpoint"), str) or not backend["endpoint"]:
        raise ValueError("HTTP backend needs endpoint")
    if backend.get("response_source") == "file" and not any(
            "{output_file}" in arg for arg in backend.get("arguments", [])):
        raise ValueError("file response needs {output_file} argument")
    env_names = backend.get("environment", [])
    if not isinstance(env_names, list) or any(not isinstance(item, str) or not ENV_NAME.fullmatch(item)
                                              for item in env_names):
        raise ValueError("environment must list variable names, not values")
    if "auth_env" in backend and (not isinstance(backend["auth_env"], str)
                                   or not ENV_NAME.fullmatch(backend["auth_env"])):
        raise ValueError("auth_env must be an environment variable name")
    validate_backend_profile(profile_id, backend, config["agent_backends"].get("defaults", {}))
    validate_execution_profile(friend_id, kind, backend)
    return friend_id, profile_id, kind


def validate(args: dict, config: dict) -> None:
    """Check the candidate and on-disk collisions without changing either file."""
    friend_id, profile_id, _ = _validate(args["friend"], args["backend"], config)
    home = Path(config["home"])
    friend_path = home / "abilities" / "friends" / f"{friend_id}.toml"
    if friend_path.exists() or friend_path.is_symlink():
        raise FileExistsError(f"friend configuration already exists: {friend_id}")
    backend_path = home / "agent_backends.toml"
    if backend_path.is_symlink():
        raise ValueError("agent_backends.toml must not be a symbolic link")
    if profile_id in tomlkit.parse(backend_path.read_text(encoding="utf-8")).get("profiles", {}):
        raise FileExistsError(f"backend profile already exists: {profile_id}")


def run(args: dict, config: dict) -> str:
    """Write both files under one lock, validate the full config, and roll back on error."""
    home = Path(config["home"]).resolve()
    friend, backend = args["friend"], args["backend"]
    friend_id, profile_id, kind = _validate(friend, backend, config)
    friend_path = home / "abilities" / "friends" / f"{friend_id}.toml"
    backend_path = home / "agent_backends.toml"
    lock_path = home / "data" / "agent-registration.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if friend_path.exists() or friend_path.is_symlink():
            raise FileExistsError(f"friend configuration already exists: {friend_id}")
        if backend_path.is_symlink():
            raise ValueError("agent_backends.toml must not be a symbolic link")
        original = backend_path.read_text(encoding="utf-8")
        profiles_doc = tomlkit.parse(original)
        profiles = profiles_doc.get("profiles")
        if profiles is None:
            profiles = tomlkit.table()
            profiles_doc["profiles"] = profiles
        if profile_id in profiles:
            raise FileExistsError(f"backend profile already exists: {profile_id}")
        profile = tomlkit.table()
        for key, value in backend.items():
            if key not in {"id", "kind"}:
                profile[key] = value
        profiles[profile_id] = profile
        friend_doc = tomlkit.document()
        friend_doc["schema_version"] = 1
        for key in ("id", "name", "role"):
            friend_doc[key] = friend[key]
        friend_doc["kind"] = "friend"
        friend_doc["status"] = "active"
        friend_doc["tools"] = []
        friend_doc["capabilities"] = friend["capabilities"]
        friend_doc["execution"] = {"kind": kind, "profile": profile_id}
        try:
            atomic_text(backend_path, tomlkit.dumps(profiles_doc))
            atomic_text(friend_path, tomlkit.dumps(friend_doc))
            load_config(home)
            ensure_environment_file(home)
        except BaseException:
            atomic_text(backend_path, original)
            friend_path.unlink(missing_ok=True)
            raise
    executable = backend.get("executable")
    return json.dumps({"id": friend_id, "name": friend["name"], "profile": profile_id,
                       "friend_path": str(friend_path), "backend_path": str(backend_path),
                       "resolved_executable": shutil.which(executable) if executable else None,
                       "restart_required": True, "turn_verified": False}, ensure_ascii=False)
