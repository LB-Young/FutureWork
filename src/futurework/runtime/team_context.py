"""One group's conversation and reply limits for a single query."""

import httpx

from futurework.contexts.team_trace import TeamTrace
from futurework.runtime.agent import Agent
from futurework.runtime.errors import retry_operation


class TeamContext:
    def __init__(self, database, message_service, config: dict, trace: TeamTrace, *, swarm: bool):
        self.database = database
        self.message_service = message_service
        self.trace = trace
        self.scope = trace.scope
        self.history_limit = config["server"]["message_history_limit"]
        self.prompts = config["prompts"]["swarm" if swarm else "controlled"]
        self.retry = config["retry"]["team_retry"]
        settings = config["group_reply"].get(self.scope.id, {})
        defaults = config["runtime"]
        self.max_rounds = settings.get("max_rounds", 100 if swarm else defaults["max_parallel_agents"])
        self.max_members = settings.get("max_responders_per_round", defaults["max_parallel_agents"])
        self.max_calls = settings.get("max_total_model_calls", 200 if swarm else defaults["max_model_calls"])

    def history(self) -> list[dict]:
        return self.database.context_messages(self.scope, self.history_limit)

    def post(self, agent: Agent, text: str, failed: bool = False) -> None:
        with self.database.transaction() as connection:
            posted = self.message_service.insert(connection, self.scope.id, "agent", agent.name, text)
        self.trace.posted(posted, failed)

    def notice(self, text: str) -> None:
        with self.database.transaction() as connection:
            posted = self.message_service.insert(connection, self.scope.id, "system", "系统", text)
        self.trace.posted(posted)

    async def ask_member(self, member: Agent, prompt: str = "") -> str | None:
        """Refresh history between speakers and keep it stable across retries."""
        history = self.history()
        if prompt:
            history = [*history, {"from": "me", "text": prompt}]
        self.trace.begin("member", member.name)
        try:
            return await retry_operation(lambda: member.run(history, self.scope), self.retry)
        except (RuntimeError, httpx.HTTPError, KeyError, IndexError, ValueError) as error:
            self.post(member, f"模型暂时不可用：{type(error).__name__}。请检查配置后重试。", failed=True)
            return None

    async def member_turn(self, member: Agent) -> bool:
        answer = await self.ask_member(member)
        if answer is None:
            return False
        self.post(member, answer)
        return True
