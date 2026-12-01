"""Create Team definitions and persist their group conversation identity."""

import json
import re
from uuid import uuid4

from futurework.abilities.tools.management import atomic_text
from futurework.database import utc_now
from futurework.contexts.types import ScopeKey
from futurework.kinds import ASSISTANT, SWARM, CONTROLLED, TEAM


class GroupServiceError(Exception):
    """A rejected Team configuration with an API mappable status."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class GroupService:
    """Validate and create groups using loaded config and Agent records."""

    def __init__(self, database, config: dict, config_store, memory_store=None) -> None:
        self.database = database
        self.config = config
        self.config_store = config_store
        self.memory_store = memory_store

    def create(self, name: str, member_ids: list[str], mode: str) -> dict:
        """Persist a group and its TOML definition in one rollback batch."""
        members = list(dict.fromkeys(member_ids))
        if (not name.strip() or len(name.strip()) > self.config["limits"]["max_group_name_chars"]
                or not members or len(members) > self.config["limits"]["max_group_members"]
                or ASSISTANT in members):
            raise GroupServiceError(422, "invalid group name or member count")
        if mode not in {SWARM, CONTROLLED}:
            raise GroupServiceError(422, "invalid group mode")
        agents = [self.database.agent(member) for member in members]
        if any(not agent or agent["status"] != "active" for agent in agents):
            raise GroupServiceError(422, "group contains unknown agent")
        group_id = str(uuid4())
        group = {"id": group_id, "name": name.strip(), "role": "、".join(agent["name"] for agent in agents),
                 "icon": name.strip()[0], "color": self.config["ui"]["default_agent_color"],
                 "ink": self.config["ui"]["default_agent_ink"], "members": members,
                 "status": "active", "mode": mode}
        with self.config_store.batch() as write_config, self.database.transaction() as connection:
            connection.execute("INSERT INTO groups VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (group_id, group["name"], group["role"], group["icon"], group["color"],
                                group["ink"], json.dumps(members), utc_now(), "active", mode))
            write_config("teams", group)
            self.database.emit(connection, "group.created", {"group_id": group_id})
        if self.memory_store is not None:
            self.memory_store.ensure_profile(ScopeKey(TEAM, group_id))
        return group

    def update(self, team_id: str, changes: dict) -> dict:
        """Revise a Team's membership, mode and identity with bounded validated input."""
        if not isinstance(team_id, str) or not isinstance(changes, dict) or not changes or not set(changes).issubset(
                {"name", "member_ids", "mode", "purpose", "collaboration_rules"}):
            raise GroupServiceError(422, "invalid Team update")
        group = self.database.group(team_id)
        if not group or group["status"] != "active":
            raise GroupServiceError(404, "Team not found")
        name = changes.get("name", group["name"])
        members = changes.get("member_ids", group["members"])
        mode = changes.get("mode", group["mode"])
        if (not isinstance(name, str) or not name.strip()
                or len(name.strip()) > self.config["limits"]["max_group_name_chars"]):
            raise GroupServiceError(422, "invalid Team name")
        if (not isinstance(members, list) or not members or len(members) > self.config["limits"]["max_group_members"]
                or any(not isinstance(member, str) for member in members)
                or len(members) != len(set(members)) or ASSISTANT in members):
            raise GroupServiceError(422, "invalid Team members")
        if mode not in {SWARM, CONTROLLED}:
            raise GroupServiceError(422, "invalid Team mode")
        agents = [self.database.agent(member) for member in members]
        if any(not agent or agent["status"] != "active" for agent in agents):
            raise GroupServiceError(422, "Team contains unknown or inactive friend")
        max_chars = self.config["memory"]["max_identity_field_chars"]
        for field in ("purpose", "collaboration_rules"):
            if field in changes:
                value = changes[field]
                if (not isinstance(value, str) or not value.strip() or len(value) > max_chars
                        or any(ord(char) < 32 and char not in "\n\t" for char in value)
                        or field == "purpose" and "\n" in value):
                    raise GroupServiceError(422, f"invalid Team {field}")
        if self.memory_store is None:
            raise GroupServiceError(503, "Team memory is unavailable")
        scope = ScopeKey(TEAM, team_id)
        with self.memory_store.lock:
            self.memory_store.ensure_profile(scope)
            profile = self.memory_store.profile_path(scope)
            original = profile.read_text(encoding="utf-8")
            content = original
            values = {"群 ID": team_id, "协作模式": mode,
                      "成员": "、".join(members)}
            if "purpose" in changes:
                values["主要职责"] = changes["purpose"].strip()
            for label, value in values.items():
                line = f"- {label}：{value}"
                content, count = re.subn(rf"(?m)^- {re.escape(label)}：.*$", lambda _: line, content, count=1)
                if not count:
                    content = content.rstrip() + "\n" + line + "\n"
            if "name" in changes:
                content = re.sub(r"(?m)^# .* · 群聊长期记忆$",
                                 lambda _: f"# {name.strip()} · 群聊长期记忆", content, count=1)
            if "collaboration_rules" in changes:
                replacement = f"## 协作约定\n\n{changes['collaboration_rules'].strip()}\n\n"
                content, count = re.subn(r"(?ms)^## 协作约定\n.*?(?=^## |\Z)",
                                         lambda _: replacement, content, count=1)
                if not count:
                    content = content.rstrip() + "\n\n" + replacement
            revised = {**group, "name": name.strip(), "members": members, "mode": mode,
                       "role": "、".join(agent["name"] for agent in agents),
                       "icon": name.strip()[0]}
            if "purpose" in changes:
                revised["purpose"] = changes["purpose"].strip()
            try:
                with self.config_store.batch() as write_config, self.database.transaction() as connection:
                    write_config("teams", revised)
                    connection.execute("UPDATE groups SET name=?, role=?, icon=?, members=?, mode=? WHERE id=?",
                                       (revised["name"], revised["role"], revised["icon"],
                                        json.dumps(members), mode, team_id))
                    atomic_text(profile, content)
                    self.database.emit(connection, "group.updated", {"group_id": team_id})
            except Exception:
                atomic_text(profile, original)
                raise
        return {"id": team_id, "name": revised["name"], "member_ids": members,
                "mode": mode, "updated_fields": list(changes)}
