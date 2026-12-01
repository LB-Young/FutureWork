"""Create or revise one Team through the validated GroupService."""

import json


def run(args: dict, group_service) -> str:
    """Dispatch an approved create or update request for a Team."""
    operation = args.get("operation", "create")
    if operation == "update":
        if set(args) - {"operation", "team_id", "changes"} or "team_id" not in args or "changes" not in args:
            raise ValueError("update requires team_id and changes only")
        return json.dumps(group_service.update(args["team_id"], args["changes"]), ensure_ascii=False)
    if operation != "create" or set(args) - {"operation", "name", "member_ids", "mode"}:
        raise ValueError("invalid team_create operation or fields")
    if any(key not in args for key in ("name", "member_ids", "mode")):
        raise ValueError("create requires name, member_ids and mode")
    team = group_service.create(args["name"], args["member_ids"], args["mode"])
    return json.dumps({"id": team["id"], "name": team["name"],
                       "member_ids": team["members"], "mode": team["mode"]}, ensure_ascii=False)
