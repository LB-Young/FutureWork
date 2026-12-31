"""Create a configured friend or revise its long-term identity for the assistant."""

import json


def run(args: dict, agent_service) -> str:
    """Dispatch an approved create or identity update request."""
    operation = args.get("operation", "create")
    if operation == "update":
        if set(args) - {"operation", "friend_id", "identity"} or "friend_id" not in args or "identity" not in args:
            raise ValueError("update requires friend_id and identity only")
        return json.dumps(agent_service.update_friend_identity(args["friend_id"], args["identity"]), ensure_ascii=False)
    if operation != "create" or set(args) - {"operation", "name", "role", "model", "tools", "skills", "workflows", "mcp", "capabilities"}:
        raise ValueError("invalid manage_friend operation or fields")
    if any(key not in args for key in ("name", "role", "model", "tools", "skills")):
        raise ValueError("create requires name, role, model, tools and skills")
    agent = agent_service.create_agent(args["name"], args["role"], model=args.get("model"),
                                       tools=args.get("tools"), skills=args.get("skills"),
                                       workflows=args.get("workflows"), mcp=args.get("mcp"),
                                       capabilities=args.get("capabilities"))
    return json.dumps({"id": agent["id"], "name": agent["name"], "model": agent["model"],
                       "tools": agent["tools"], "skills": args.get("skills", []),
                       "workflows": args.get("workflows", []), "mcp": args.get("mcp", []),
                       "capabilities": agent["capabilities"]}, ensure_ascii=False)
