"""Create or list persistent assistant schedules through one scoped tool."""

import json

from futurework.abilities.tools.schedule import ScheduleStore
from futurework.kinds import ASSISTANT, FRIEND, TEAM


def run(args: dict, config: dict, scope=None, agent_service=None, group_service=None) -> str:
    """Create a schedule for the current chat or a selected active destination."""
    store = ScheduleStore(config["home"], config["schedule"])
    operation = args.get("operation")
    if operation == "create":
        if not {"operation", "prompt", "run_at"}.issubset(args) or set(args) - {
                "operation", "prompt", "run_at", "interval_seconds", "target_kind", "target_id"}:
            raise ValueError("schedule create requires prompt and run_at")
        if ("target_kind" in args) != ("target_id" in args):
            raise ValueError("target_kind and target_id must be provided together")
        target_kind = args.get("target_kind", scope.kind if scope else ASSISTANT)
        target_id = args.get("target_id", scope.id if scope else ASSISTANT)
        if scope and (target_kind, target_id) != (scope.kind, scope.id) and scope.kind != ASSISTANT:
            raise ValueError("only the assistant can schedule another conversation")
        if target_kind == FRIEND and agent_service is not None:
            target = agent_service.database.agent(target_id)
            if not target or target["status"] != "active":
                raise ValueError("scheduled friend is unavailable")
        elif target_kind == TEAM and group_service is not None:
            target = group_service.database.group(target_id)
            if not target or target["status"] != "active":
                raise ValueError("scheduled Team is unavailable")
        result = store.create(args["prompt"], args["run_at"], args.get("interval_seconds"),
                              target_kind, target_id)
    elif operation == "list":
        if set(args) != {"operation"}:
            raise ValueError("schedule list takes no other arguments")
        result = store.list()
    else:
        raise ValueError("invalid schedule operation")
    return json.dumps(result, ensure_ascii=False)
