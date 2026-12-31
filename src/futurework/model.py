"""Provide compatibility functions for callers of the original model module."""

from futurework.runtime.agent_executor import AgentRuntime


async def respond(agent: dict, history: list[dict], config: dict) -> str:
    """Compatibility entry point for integrations that still pass records."""
    return await AgentRuntime(config).respond(agent, history)
