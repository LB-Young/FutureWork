"""Deliver peer requests without a controller or a separate routing model."""

import re

from futurework.runtime.agent import Agent
from futurework.runtime.task_factory import Task
from futurework.runtime.team_context import TeamContext


def split_reply(answer: str) -> tuple[str, list[str]]:
    """Only a standalone final control line can request another turn."""
    body, _, last = answer.strip().rpartition("\n")
    last = last.strip()
    if last == "[[swarm:pass]]":
        return "", []
    if last.startswith("[[swarm:handoff:") and last.endswith("]]"):
        targets = last.removeprefix("[[swarm:handoff:")[:-2].split(",")
        return body.strip(), list(dict.fromkeys(t.strip() for t in targets))
    return answer.strip(), []


class SwarmRuntime:
    def __init__(self, context: TeamContext, members: list[Agent]) -> None:
        self.context = context
        self.members = {member.id: member for member in members}
        self.roster = "；".join(f"{m.id}={m.name}（{m.role}）" for m in members)

    def prompt(self, member: Agent, query: str, sources: list[str], last: bool) -> str:
        if len(self.members) == 1:
            return ""  # Keep the original request for single-member external agents.
        origin = "、".join(self.members[key].name for key in sources) or "用户"
        routing = (
            "已到协作上限，请直接给出可用结果并说明未完成事项，不再转交。" if last else
            "需要同伴执行、复核或返修时，在正文中写明交接内容，最后单独一行写 "
            "[[swarm:handoff:成员ID]]，多个ID用英文逗号分隔。可以交回原作者，不可交给自己。"
        )
        return (
            f"你是{member.name}（{member.id}），与群内同伴自主协作。成员：{self.roster}。\n"
            f"原任务：{query}\n本次请求来自{origin}。阅读最新群消息，按职责自行决定是否参与。"
            "没有新增贡献时只输出 [[swarm:pass]]。不要重复他人已完成的工作或工具操作。"
            "有贡献时直接给出成果，任务已完成时给出整合后的最终答复，无需额外标记。"
            + routing
        )

    async def run(self, task: Task) -> int:
        ctx = self.context
        if not self.members:
            raise RuntimeError("team has no active responders")
        query = task.params.message
        mentioned = [m.id for m in self.members.values()
                     if f"@{m.name}" in query or re.search(rf"@{re.escape(m.id)}(?![A-Za-z0-9_-])", query)]
        # One inbox per member. Multiple requests coalesce before the recipient runs.
        pending = {key: [] for key in mentioned or self.members}
        trace = ctx.trace
        trace.record("group_route", request={"text": query, "active": list(self.members), "limit": ctx.max_members},
                     response={"order": list(pending), "mentioned": mentioned})
        trace.record("group_policy", response={"max_rounds": ctx.max_rounds, "max_members": ctx.max_members,
                                               "max_calls": ctx.max_calls})
        calls = completed = 0
        seen = set()
        for round_no in range(1, ctx.max_rounds + 1):
            served = set()
            while pending and len(served) < ctx.max_members and calls < ctx.max_calls:
                key = next((k for k in pending if k not in served and pending[k]), None)
                if key is None:
                    key = next((k for k in pending if k not in served), None)
                if key is None:
                    break
                sources = pending.pop(key)
                member = self.members[key]
                served.add(key)
                calls += 1
                final_round = round_no == ctx.max_rounds
                last = calls == ctx.max_calls or (final_round and len(served) >= min(ctx.max_members, len(self.members)))
                prompt = self.prompt(member, query, sources, last)
                answer = await ctx.ask_member(member, prompt)
                event = {"round": round_no, "agent": key, "sources": sources, "call": calls}
                if answer is None:
                    trace.record("swarm_turn", request=event, response={"action": "failed"})
                    continue
                text, requested = split_reply(answer)
                if not text or (key, text) in seen:
                    trace.record("swarm_turn", request=event, response={"action": "pass" if not text else "duplicate"})
                    continue
                seen.add((key, text))
                targets = []
                for target in requested:
                    if target not in self.members or target == key:
                        continue
                    pending.setdefault(target, []).append(key)
                    targets.append(target)
                if targets:
                    text += "\n" + " ".join(f"@{self.members[t].name}" for t in targets)
                ctx.post(member, text)
                completed += 1
                trace.record("swarm_turn", request=event, response={
                    "action": "handoff" if targets else "reply", "targets": targets, "requested": requested})
            if not pending or calls >= ctx.max_calls:
                break
        trace.record("swarm_end", response={"calls": calls, "completed": completed,
                     "pending": list(pending), "reason": "budget" if pending else "idle"})
        if not completed:
            if trace.failures:
                raise RuntimeError("no swarm member contributed a reply")
            ctx.notice("本次没有成员接手，请补充任务要求或 @ 指定成员。")
        elif pending:
            names = "、".join(self.members[k].name for k in pending if pending[k])
            if names:
                ctx.notice(f"本次协作已达上限，尚未处理的交接涉及{names}。")
        return completed
