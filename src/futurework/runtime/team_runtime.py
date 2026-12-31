"""Route a group task to the runtime that owns its execution mode."""

import asyncio

from futurework.contexts.team_trace import TeamTrace, active_team
from futurework.runtime.agent import Agent
from futurework.runtime.team_context import TeamContext
from futurework.runtime.group_controlled import ControlledRuntime
from futurework.runtime.group_swarm import SwarmRuntime
from futurework.integrations.model_gateway.jev import decision_settings
from futurework.runtime.swarm_ranker import rank_candidates
from futurework.runtime.task_factory import Task, TaskKind


class TeamRuntime:
    """Select a group runtime without running a group execution loop here."""

    def __init__(self, database, config: dict, message_service, agent_runtime) -> None:
        self.agent_runtime = agent_runtime
        self.store = agent_runtime.memory_store if config["trace"]["enabled"] else None
        self.database = database
        self.message_service = message_service
        self.config = config
        self._active_traces: set[TeamTrace] = set()

    def active_speakers(self) -> dict[str, list[str]]:
        speakers: dict[str, set[str]] = {}
        for trace in self._active_traces:
            if trace.speaker:
                speakers.setdefault(trace.scope.id, set()).add(trace.speaker)
        return {group: sorted(names) for group, names in speakers.items()}

    async def run(self, task: Task) -> int:
        """Dispatch a normalized task to its mode-specific runtime."""
        params = task.params
        trace = TeamTrace(task, self.store)
        token = active_team.set(trace)
        self._active_traces.add(trace)
        try:
            trace.record("group_start", group_name=params.target.name, mode=params.target.record["mode"],
                         query=params.message, request=task.input_message, source=params.source,
                         members=params.target.record["members"])
            with self.agent_runtime.track_activity(params.conversation_id):
                context = TeamContext(self.database, self.message_service, self.config, trace,
                                      swarm=task.kind == TaskKind.GROUP_SWARM)
                members = []
                for member_id in params.target.record["members"]:
                    definition = self.database.agent(member_id)
                    if definition and definition["status"] == "active":
                        members.append(Agent(definition, self.agent_runtime))

                if task.kind == TaskKind.GROUP_CONTROLLED:
                    controller = Agent(self.agent_runtime.agent_service.assistant(), self.agent_runtime)
                    runtime = ControlledRuntime(context, members, controller)
                elif task.kind == TaskKind.GROUP_SWARM:
                    members = await rank_candidates(params.message, members, trace, decision_settings(self.config))
                    runtime = SwarmRuntime(context, members)
                else:
                    raise ValueError("TeamRuntime requires a group task")
                completed = await runtime.run(task)
            trace.begin("result", "")
            trace.record("group_end", response={"completed": completed, "failed": trace.failures})
            return completed
        except (Exception, asyncio.CancelledError) as error:
            trace.record("group_error", error_type=type(error).__name__, error=str(error))
            raise
        finally:
            self._active_traces.discard(trace)
            active_team.reset(token)
