"""Define the request and result contract shared by external Agent adapters."""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


@dataclass(frozen=True)
class AgentRequest:
    agent_id: str
    name: str
    role: str
    scope_type: str
    scope_id: str
    prompt: str
    history: tuple[dict, ...]

    def recent_history(self, limit: int) -> tuple[dict, ...]:
        """Keep the current summary alongside the configured number of recent turns."""
        recent = self.history[-limit:]
        if len(self.history) > limit and self.history[0].get("sender_kind") == "compaction":
            return (self.history[0], *recent)
        return recent


@dataclass(frozen=True)
class AgentBackendResult:
    """Keep the displayed answer separate from the complete transport output."""

    text: str
    transport_output: Any


class AgentBackendError(RuntimeError):
    """Carry a failed backend's complete captured output into the scoped trace."""

    def __init__(self, message: str, transport_output: Any = None) -> None:
        super().__init__(message)
        self.transport_output = transport_output


class AgentBackend(Protocol):
    """A backend returns a final answer without writing FutureWork messages."""

    def trace_input(self, request: AgentRequest) -> dict: ...

    async def run_detailed(self, request: AgentRequest,
                           approval: Callable[[dict], Awaitable[bool]] | None = None) -> AgentBackendResult: ...

    async def run(self, request: AgentRequest) -> str: ...

    async def health(self) -> dict: ...
