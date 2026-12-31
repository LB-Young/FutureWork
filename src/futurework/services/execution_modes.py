"""Manage only known CLI mode flags, preserving all other profile arguments."""

import json
import os
import re
from pathlib import Path

import tomlkit

MODES = {
    "codex": (("-s", "--sandbox"), {
        "danger-full-access": "全部权限 · 直接执行",
        "workspace-write": "工作区可写",
        "read-only": "只读",
    }),
    "claude": (("--permission-mode",), {
        "bypassPermissions": "全部权限 · 直接执行",
        "acceptEdits": "自动接受编辑",
        "auto": "自动判断",
        "manual": "手动审批",
        "dontAsk": "拒绝未授权操作",
        "plan": "仅规划",
    }),
}


MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+\[\]-]{0,199}")


def model_choices(binary):
    """Read local model identifiers only. A missing cache still allows manual entry."""
    if binary == "claude":
        return ["sonnet", "opus", "haiku"]
    try:
        if binary == "codex":
            root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            cache = json.loads((root / "models_cache.json").read_text())
            names = [m["slug"] for m in cache["models"] if m.get("visibility") != "hide"]
        else:
            defaults = json.loads((Path.home() / ".openclaw/openclaw.json").read_text())["agents"]["defaults"]
            model = defaults.get("model", {})
            names = [model.get("primary") if isinstance(model, dict) else model, *defaults.get("models", {})]
        return list(dict.fromkeys(n for n in names if isinstance(n, str) and MODEL_ID.fullmatch(n)))[:100]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []


def execution_modes(config, store, agent_id, mode=None, model=None):
    execution = config["agent_execution"].get(agent_id, {})
    name = execution.get("profile")
    backends = config["agent_backends"]
    with store.lock:
        profile = backends["profiles"].get(name, {})
        timeout = profile.get("timeout_seconds", backends["defaults"].get("timeout_seconds", 1800))
        result = {"timeout_seconds": timeout, "options": {}}
        binary = Path(profile.get("executable", "")).name
        if execution.get("kind") != "cli" or binary not in {*MODES, "openclaw"}:
            if mode is not None or model is not None:
                raise ValueError("该执行器自行管理权限和模型")
            return result
        flags, options = MODES.get(binary, ((), {}))
        args = list(profile["arguments"])
        original = args.copy()
        positions = [i + 1 for i, arg in enumerate(args) if arg in flags]
        if options:
            if (len(positions) != 1 or positions[0] >= len(args) or args[positions[0]] not in options
                    or any(a.startswith("--dangerously-") or a.startswith(tuple(f + "=" for f in flags)) for a in args)):
                raise ValueError("当前自定义参数无法安全切换，请检查 agent_backends.toml")
            result["mode"] = args[positions[0]]
        if mode is not None:
            if mode not in options:
                raise ValueError("无效执行模式")
            args[positions[0]] = result["mode"] = mode

        # OpenClaw uses -m for the message, not for the model.
        model_flags = ("-m", "--model") if binary == "codex" else ("--model",)
        indices = [i for i, arg in enumerate(args) if arg in model_flags]
        if (len(indices) > 1 or any(a.startswith(("--model=", "-m=")) for a in args)
                or indices and (indices[0] + 1 >= len(args) or args[indices[0]+1].startswith("-"))):
            raise ValueError("模型参数格式不支持，请检查 agent_backends.toml")
        current = args[indices[0]+1] if indices else ""
        if model is not None:
            model = model.strip()
            if model and not MODEL_ID.fullmatch(model):
                raise ValueError("请输入有效的模型 ID")
            if indices:
                i = indices[0]
                args[i:i+2] = [args[i], model] if model else []
            elif model:
                i = 1 if binary in ("codex", "openclaw") else 0
                args[i:i] = [model_flags[0], model]
            current = model
        if args != original:
            path = store.home / "agent_backends.toml"
            if path.is_symlink():
                raise ValueError("无法写入符号链接")
            doc = tomlkit.parse(path.read_text(encoding="utf-8"))
            disk = doc.get("profiles", {}).get(name, {})
            if disk.get("arguments") != original or disk.get("executable") != profile["executable"]:
                raise ValueError("执行器配置已在外部更改，请重启后再试")
            disk["arguments"] = args
            store._replace(path, tomlkit.dumps(doc).encode())
            profile["arguments"] = args
        return {**result, "options": options, "profile": name, "model": current,
                "models": model_choices(binary),
                "workdir": str(profile.get("workdir", store.home / "workspace"))}
