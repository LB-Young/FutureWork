"""Persist and resolve approval requests for exact model-initiated tool calls."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from futurework.abilities.tools.common import WRITE_FIELDS
from futurework.contexts.types import ScopeKey
from futurework.database import utc_now
from futurework.extension_system.skill_tools import SKILL_TOOLS


class ToolApprovalStore:
    """Use the existing approval inbox while binding a decision to one call."""

    def __init__(self, database, message_service, config: dict) -> None:
        self.database = database
        self.message_service = message_service
        self.config = config

    def request(self, agent_id: str, scope: ScopeKey, call_id: str, name: str, arguments: dict) -> str:
        """Save a reviewable proposal and notify the selected conversation."""
        approval_id = str(uuid4())
        proposal = {"kind": "tool_call", "call_id": call_id, "tool": name,
                    "arguments": arguments, "scope": f"{scope.kind}:{scope.id}"}
        description = f"工具调用待审批：{name}；参数：{json.dumps(arguments, ensure_ascii=False, sort_keys=True)}"
        if name in WRITE_FIELDS:
            description = f"申请单次写入授权目录外的文件 {arguments.get(WRITE_FIELDS[name])}\n{description}"
        expires_at = (datetime.now(timezone.utc) + timedelta(
            seconds=self.config["tool_execution"]["approval_wait_seconds"])).isoformat()
        with self.database.transaction() as connection:
            connection.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, NULL)",
                               (approval_id, scope.id, agent_id, description,
                                json.dumps(proposal, ensure_ascii=False), expires_at, utc_now()))
            self.message_service.insert(connection, scope.id, "system", "系统", description, approval_id=approval_id)
            self.database.emit(connection, "approval.created", {"approval_id": approval_id, "conversation_id": scope.id})
        return approval_id

    def request_external(self, agent_id: str, scope: ScopeKey, event: dict) -> str:
        """Bind one external Agent operation to the normal approval inbox."""
        approval_id = str(uuid4())
        proposal = {"kind": "external_operation", "external_id": event["id"],
                    "operation": event.get("operation"), "details": event.get("details")}
        description = f"{agent_id} 请求审批：{event['description']}"
        expires_at = (datetime.now(timezone.utc) + timedelta(
            seconds=self.config["tool_execution"]["approval_wait_seconds"])).isoformat()
        with self.database.transaction() as connection:
            connection.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, NULL)",
                               (approval_id, scope.id, agent_id, description,
                                json.dumps(proposal, ensure_ascii=False), expires_at, utc_now()))
            self.message_service.insert(connection, scope.id, "system", "系统", description,
                                        approval_id=approval_id)
            self.database.emit(connection, "approval.created", {"approval_id": approval_id,
                                                                  "conversation_id": scope.id})
        return approval_id

    async def wait(self, approval_id: str) -> bool:
        """Poll one durable decision until approval, rejection or timeout."""
        policy = self.config["tool_execution"]
        deadline = asyncio.get_running_loop().time() + policy["approval_wait_seconds"]
        while True:
            with self.database.transaction() as connection:
                row = connection.execute("SELECT status FROM approvals WHERE id=?", (approval_id,)).fetchone()
            if row is None or row["status"] in {"rejected", "expired"}:
                return False
            if row["status"] == "approved":
                return True
            if asyncio.get_running_loop().time() >= deadline:
                with self.database.transaction() as connection:
                    connection.execute("UPDATE approvals SET status='expired', decided_at=? WHERE id=? AND status='pending'",
                                       (utc_now(), approval_id))
                return False
            await asyncio.sleep(min(policy["approval_poll_seconds"], max(0.01, deadline - asyncio.get_running_loop().time())))

    def still_granted(self, agent_id: str, tool_name: str) -> bool:
        """Recheck the current Agent grant after a potentially long approval wait."""
        skill_tool = SKILL_TOOLS.get(tool_name)
        if skill_tool:
            selected = skill_tool["skill"] in self.config["agent_extensions"].get(agent_id, {}).get("skills", [])
            if agent_id == "assistant":
                return selected
            agent = self.database.agent(agent_id)
            return bool(selected and agent and agent["status"] == "active")
        if tool_name == "workflow_run":
            return bool(self.config["agent_extensions"].get(agent_id, {}).get("workflows"))
        if agent_id == "assistant":
            grants = set(self.config["assistant"].get("tools", []))
            grants.update({"search_memory", "update_user_profile"})
            return tool_name in grants
        agent = self.database.agent(agent_id)
        return bool(agent and agent["status"] == "active" and
                    (tool_name in agent["tools"] or tool_name in {"search_memory", "update_user_profile"}))

    def cancel(self, approval_id: str) -> None:
        """Close a pending approval when its tool execution is cancelled."""
        with self.database.transaction() as connection:
            connection.execute("UPDATE approvals SET status='expired', decided_at=? WHERE id=? AND status IN ('pending','approved')",
                               (utc_now(), approval_id))
