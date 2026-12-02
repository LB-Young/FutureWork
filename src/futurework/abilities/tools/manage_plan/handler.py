"""Create or revise a scoped plan and check acceptance evidence for its steps."""

import json

from futurework.abilities.tools.management import DynamicPlan
from futurework.contexts.types import ScopeKey


def run(args: dict, config: dict, scope: ScopeKey, actor_id: str) -> str:
    """Dispatch one validated plan update or step check."""
    plan = DynamicPlan(config["home"], scope, actor_id, config["limits"]["max_plan_steps"])
    if args.get("operation") == "update":
        if set(args) != {"operation", "steps", "reason"}:
            raise ValueError("plan update requires steps and reason")
        result = plan.update(args["steps"], args["reason"])
    elif args.get("operation") == "check":
        if set(args) != {"operation", "step_id", "passed", "evidence"}:
            raise ValueError("plan check requires step_id, passed and evidence")
        result = plan.check(args["step_id"], args["passed"], args["evidence"])
    else:
        raise ValueError("invalid plan operation")
    return json.dumps(result, ensure_ascii=False)
