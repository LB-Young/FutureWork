"""Compose configured instructions with the current actor's authorized context."""

from futurework.abilities.tools.management import UserProfile
from futurework.extension_system.skill_loader import load_skills
from futurework.kinds import ASSISTANT, FRIEND


def _catalog(config: dict) -> str:
    installed = config.get("installed_extensions", {})

    def names(category):
        paths = installed.get(category, [])
        ids = {
            p.rsplit("/", 2)[-2]
            if category != "mcp" or p.endswith("/manifest.toml")
            else p.rsplit("/", 1)[-1].removesuffix(".toml")
            for p in paths
        }
        if category == "skills":
            ids.update(config["assistant"].get("extensions", {}).get("skills", []))
        return "、".join(sorted(ids)) or "无"

    return config["prompts"]["agent"]["catalog"].format(
        models="、".join(config["model"]["available_models"]),
        tools="、".join(config["permissions"]["available_tools"]),
        skills=names("skills"),
        workflows=names("workflows"),
        mcp=names("mcp"),
    )


def build_system_prompt(config, run, store, *, directory, workflows):
    """Use the same private-scope boundaries as the tool dispatcher."""
    prompts = config["prompts"]["agent"]
    instructions = config["agent_instructions"].get(run.agent_id, {})
    parts = [prompts["system"] + " " + prompts["identity"].format(name=run.name, role=run.role)]
    if run.scope.kind in {ASSISTANT, FRIEND} and run.scope.id == run.agent_id:
        private = instructions.get("private", "")
        for key, value in config["service_labels"].items():
            private = private.replace("{" + key + "}", value)
        parts.append(private)
        for tool in run.tools:
            if tool in instructions and (tool != "find_friends_and_teams" or directory):
                parts.append(instructions[tool])
        if run.agent_id == ASSISTANT:
            parts.append(_catalog(config))
    profile = UserProfile(config["home"], config["user_profile"]["max_chars"]).read()
    parts.append(prompts["profile"].format(profile=profile or "（尚无记录）"))
    memory = store.prompt_context(run.scope, run.agent_id)
    if memory:
        parts.append(prompts["memory"].format(memory=memory))
    extensions = config["agent_extensions"].get(run.agent_id, {})
    if extensions.get("skills"):
        skills = load_skills(
            config["home"], extensions["skills"], config["skill_policy"].get("max_skill_chars", 12000)
        )
        parts.append(prompts["skills"].format(instructions=skills))
    if extensions.get("mcp") and "mcp_list" in run.tools:
        parts.append(prompts["mcp"].format(names="、".join(extensions["mcp"])))
    if extensions.get("workflows") and workflows:
        parts.append(prompts["workflows"].format(names="、".join(extensions["workflows"])))
    parts.extend([prompts["tools"], instructions.get("always", "")])
    return "\n".join(part for part in parts if part)
