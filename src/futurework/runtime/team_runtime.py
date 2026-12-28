"""Route a group task to the runtime that owns its execution mode."""

import asyncio

from futurework.contexts.team_trace import TeamTrace, active_team
from futurework.runtime.group_controlled import ControlledRuntime
from futurework.runtime.group_swarm import SwarmRuntime
from futurework.runtime.task_factory import Task, TaskKind


class TeamRuntime:
    """Select a group runtime without running a group execution loop here."""

    def __init__(self, database, config: dict, message_service, agent_runtime) -> None:
        self.agent_runtime = agent_runtime
        self.store = agent_runtime.memory_store if config["trace"]["enabled"] else None
        self.swarm = SwarmRuntime(database, config, message_service, agent_runtime)
        self.controlled = ControlledRuntime(database, config, message_service, agent_runtime)

    async def run(self, task: Task) -> int:
        """Dispatch a normalized task to its mode-specific runtime."""
        params = task.params
        trace = TeamTrace(task, self.store)
        token = active_team.set(trace)
        try:
            trace.record("group_start", group_name=params.target.name, mode=params.target.record["mode"],
                         query=params.message, request=task.input_message, source=params.source,
                         members=params.target.record["members"])
            with self.agent_runtime.track_activity(params.conversation_id):
                runtime = {TaskKind.GROUP_SWARM: self.swarm, TaskKind.GROUP_CONTROLLED: self.controlled}[task.kind]
                completed = await runtime.run(task, trace)
            trace.begin("result", "")
            trace.record("group_end", response={"completed": completed, "failed": trace.failures})
            return completed
        except (Exception, asyncio.CancelledError) as error:
            trace.record("group_error", error_type=type(error).__name__, error=str(error))
            raise
        finally:
            active_team.reset(token)
