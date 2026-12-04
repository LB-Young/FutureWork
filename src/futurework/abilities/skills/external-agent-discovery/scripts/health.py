"""Run one configured external Agent health command through its existing backend."""

from __future__ import annotations

import json
import httpx

from futurework.integrations.agent_backends import AgentBackendRegistry


async def run(args: dict, config: dict) -> str:
    """Check only registered external friends and label this as a health probe."""
    agent_id = args["agent_id"]
    execution = config["agent_execution"].get(agent_id, {})
    if execution.get("kind") not in {"cli", "process", "http"}:
        raise ValueError("agent_id is not a configured external Agent friend")
    backend = AgentBackendRegistry(config).for_agent(agent_id)
    try:
        result = await backend.health()
        return json.dumps({"agent_id": agent_id, **result, "turn_probed": False}, ensure_ascii=False)
    except (OSError, RuntimeError, ValueError, TimeoutError, httpx.HTTPError) as error:
        return json.dumps({"agent_id": agent_id, "ok": False, "turn_probed": False,
                           "error_type": type(error).__name__, "error": str(error)[:1000]}, ensure_ascii=False)
