"""Bind an existing Agent definition to the shared executor, without owning history."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from futurework.contexts.types import ScopeKey

if TYPE_CHECKING:
    from futurework.runtime.agent_executor import AgentResponse, AgentRuntime


@dataclass(frozen=True)
class Agent:
    definition: dict
    runtime: "AgentRuntime"

    @property
    def id(self) -> str:
        return self.definition["id"]

    @property
    def name(self) -> str:
        return self.definition["name"]

    @property
    def role(self) -> str:
        return self.definition["role"]

    async def run(self, history: list[dict], scope: ScopeKey) -> str:
        return await self.runtime.respond(self.definition, history, scope)

    async def run_with_result(self, history: list[dict], scope: ScopeKey) -> "AgentResponse":
        """Preserve delegated task IDs for the originating conversation."""
        return await self.runtime.respond_with_result(self.definition, history, scope)
