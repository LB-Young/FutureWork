"""Correlate an asynchronous group query with its scoped Agent events."""

from contextvars import ContextVar
from itertools import count

from futurework.contexts.types import ScopeKey
from futurework.kinds import TEAM


class TeamTrace:
    def __init__(self, task, store):
        self.store = store
        self.scope = ScopeKey(TEAM, task.params.conversation_id)
        self.query_id = task.id
        self.sequence = count(1)
        self.stage = "query"
        self.speaker = ""
        self.failures = 0

    def fields(self):
        return {"query_id": self.query_id, "sequence": next(self.sequence),
                "stage": self.stage, "member_name": self.speaker}

    def record(self, kind, **payload):
        if self.store is not None:
            self.store.record(self.scope, "group_queries", {
                "run_id": self.query_id, "type": kind, **payload,
            })

    def begin(self, stage, name):
        self.stage, self.speaker = stage, name

    def posted(self, message, failed=False):
        self.failures += int(failed)
        self.record("group_message", response=message, success=not failed)


active_team: ContextVar[TeamTrace | None] = ContextVar("active_team", default=None)
