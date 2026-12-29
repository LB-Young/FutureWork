"""Let selected members take one turn each in roster order."""

from futurework.runtime.agent import Agent
from futurework.runtime.task_factory import Task
from futurework.runtime.team_context import TeamContext


class SwarmRuntime:
    def __init__(self, context: TeamContext, members: list[Agent]) -> None:
        self.context = context
        self.members = members

    async def run(self, task: Task) -> int:
        context = self.context
        limit = max(1, min(context.max_members, context.max_calls))
        mentioned = [m for m in self.members if f"@{m.name}" in task.params.message]
        selected = (mentioned or self.members)[:limit]
        context.trace.record("group_route", request={"text": task.params.message, "limit": limit,
                             "active": [m.id for m in self.members]},
                             response={"order": [m.id for m in selected],
                                       "mentioned": [m.id for m in mentioned[:limit]]})
        if not selected:
            raise RuntimeError("team has no active responders")
        completed = 0
        for member in selected:
            if await context.member_turn(member):
                completed += 1
        if not completed:
            raise RuntimeError("all team members failed")
        return completed
