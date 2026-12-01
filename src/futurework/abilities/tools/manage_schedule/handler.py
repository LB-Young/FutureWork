"""Create or list persistent assistant schedules through one scoped tool."""

import json

from futurework.abilities.tools.schedule import ScheduleStore


def run(args: dict, config: dict) -> str:
    """Dispatch a validated create or list operation."""
    store = ScheduleStore(config["home"], config["schedule"])
    operation = args.get("operation")
    if operation == "create":
        if not {"operation", "prompt", "run_at"}.issubset(args) or set(args) - {
                "operation", "prompt", "run_at", "interval_seconds"}:
            raise ValueError("schedule create requires prompt and run_at")
        result = store.create(args["prompt"], args["run_at"], args.get("interval_seconds"))
    elif operation == "list":
        if set(args) != {"operation"}:
            raise ValueError("schedule list takes no other arguments")
        result = store.list()
    else:
        raise ValueError("invalid schedule operation")
    return json.dumps(result, ensure_ascii=False)
