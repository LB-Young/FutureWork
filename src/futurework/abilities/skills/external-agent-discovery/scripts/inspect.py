"""Inspect configured external Agent friends and load a bounded integration playbook."""

from __future__ import annotations

import json
import shutil
from pathlib import Path


TOPICS = {"general", "codex", "claude_code", "openclaw"}


def run(args: dict, config: dict) -> str:
    """Report connection metadata without executing CLIs or exposing environment values."""
    topic = args.get("topic", "general")
    if topic not in TOPICS:
        raise ValueError("unknown external Agent reference topic")
    reference = Path(__file__).resolve().parent.parent / "references" / f"{topic}.md"
    profiles = {}
    for profile_id, profile in sorted(config["agent_backends"]["profiles"].items()):
        executable = profile.get("executable")
        profiles[profile_id] = {
            "executable": executable,
            "resolved_executable": shutil.which(executable) if executable else None,
            "endpoint": profile.get("endpoint"),
            "response_format": profile.get("response_format", "text"),
            "response_source": profile.get("response_source", "stdout"),
            "health_arguments": profile.get("health_arguments", ["--version"]),
            "environment_names": profile.get("environment", []),
        }
    friends = [{"id": item["id"], "name": item["name"],
                "execution": config["agent_execution"][item["id"]]}
               for item in config["agents"]["seed"]
               if config["agent_execution"].get(item["id"], {}).get("kind", "native") != "native"]
    return json.dumps({"profiles": profiles, "friends": friends,
                       "reference": reference.read_text(encoding="utf-8")[:8000],
                       "note": "Executable lookup is not a real Agent turn or account check."},
                      ensure_ascii=False)
