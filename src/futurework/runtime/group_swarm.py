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

    def prompt(self, member: Agent, query: str, sources: list[str], last: bool, speakers: list[str]) -> str:
        if len(self.members) == 1:
            return ""  # Keep the original request for single-member external agents.
        origin = "、".join(self.members[key].name for key in sources) or "用户"
        routing = (
            "已到协作上限，不再转交。若确需发言，只给出可用结果和未完成事项。" if last else
            "普通回答只输出正文，禁止附加交接标记。仅有明确未完成的工作必须交给同伴时，在正文中写明交接内容，最后单独一行写 "
            "[[swarm:handoff:成员ID]]，多个ID用英文逗号分隔。可以交回原作者，不可交给自己。"
        )
        if sources:
            participation = f"{origin}已明确向你交接。请执行交接中尚未完成的工作，直接给出结果。"
        elif speakers and re.search(
            r"(?:你们|大家|两位|二位|各位|每位成员|每人)(?:都|请)?(?:各自|分别|依次|逐一)(?:说|讲|发言|回复|回答|介绍|给出|提出|分享|表达|谈)"
            r"|(?:分别|各自|逐一|依次)发言", query,
        ):
            participation = "用户明确要求分别发言。请直接给出你自己的独立回答，不要代替他人发言。"
        elif speakers:
            participation = (
                f"本轮已有{'、'.join(speakers)}发言。先阅读他们的回复。"
                "若用户要求各自发言，请只回答你负责的部分。若有重大错误或尚未完成的必要工作，请纠正或补齐。"
                "否则，已有回复完整回答用户问题时，只输出 [[swarm:pass]]，不要解释或调用工具。"
                "例如用户只问该找谁，已有成员正确指出负责人，只输出 [[swarm:pass]]。反之，用户要求分别说明分工时，你自己的分工仍未回答，必须直接说明。"
            )
        else:
            participation = "你是本轮第一位发言人。请直接解决用户的问题。"
        return (
            f"你是{member.name}（{member.id}），与群内同伴自主协作。成员：{self.roster}。\n"
            f"原任务：{query}\n本次请求来自{origin}。{routing}\n"
            "只说新增内容。不要复述结论、附和、推介能力、延伸到用户没问的步骤或重复已完成的工具操作。"
            "没有必要贡献时只输出 [[swarm:pass]]。\n"
            f"{participation}"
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
        speakers = []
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
                prompt = self.prompt(member, query, sources, last, speakers)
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
                if member.name not in speakers:
                    speakers.append(member.name)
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
