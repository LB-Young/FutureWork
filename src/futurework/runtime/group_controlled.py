"""Run a controlled Team with XiaoWei deciding after every member reply."""

import json

import httpx

from futurework.runtime.agent import Agent
from futurework.runtime.errors import retry_operation
from futurework.runtime.task_factory import Task
from futurework.runtime.team_context import TeamContext


SUMMARY_RULE = (
    "用户能直接看到所有成员回复。默认无需总结，包括成员已说明需要用户补充什么的情况。"
    "仅当用户明确要求总结、需要整合多方结论、指出分歧或补充尚未说明的重要阻塞时才总结。"
)


class ControlledRuntime:
    """Let the controller choose one available member at a time."""

    def __init__(self, context: TeamContext, members: list[Agent], controller: Agent) -> None:
        self.context = context
        self.members = members
        self.controller = controller

    async def next_member(self, active: list[Agent], text: str, history: list[dict]) -> tuple[Agent | None, bool]:
        roster = "；".join(f"{member.id}={member.name}（{member.role}）" for member in active)
        prompt = (f"你正在主持本群协作。原始任务：{text}\n可继续指派：{roster}\n"
                  '阅读最新群聊记录，决定下一步。只返回 JSON：'
                  '{"action":"delegate","agent_id":"候选ID"} 或 {"action":"finish","needs_summary":false}。'
                  f'{SUMMARY_RULE}需要总结时将 needs_summary 设为 true。'
                  '每次只指派一位成员；成员完成后你会再次决策。')
        answer = await self.controller.run(history + [{"from": "me", "text": prompt}], self.context.scope)
        try:
            decision = json.loads(answer)
        except (ValueError, TypeError) as error:
            raise ValueError("controller returned invalid JSON") from error
        if decision.get("action") == "finish":
            return None, decision.get("needs_summary") is True
        member_id = decision.get("agent_id")
        if member_id is None and isinstance(decision.get("agent_ids"), list):
            member_id = next((item for item in decision["agent_ids"]
                              if any(member.id == item for member in active)), None)
        if decision.get("action", "delegate") != "delegate" or not isinstance(member_id, str):
            raise ValueError("controller returned invalid action")
        chosen = next((member for member in active if member.id == member_id), None)
        if chosen is None:
            raise ValueError("controller selected an unavailable member")
        return chosen, False

    async def run(self, task: Task) -> int:
        context = self.context
        trace = context.trace
        max_rounds, max_members, max_calls = context.max_rounds, context.max_members, context.max_calls
        trace.record("group_policy", response={"max_rounds": max_rounds, "max_members": max_members,
                                               "max_calls": max_calls})
        if max_calls < 3:
            raise RuntimeError("controlled team needs at least three model calls")
        completed = 0
        calls = 0
        attempted = set()
        stop = "budget"
        direct_prompt = None
        while completed < max_rounds and completed < max_members and calls + 2 < max_calls:
            history = context.history()
            available = [member for member in self.members if member.id not in attempted]
            trace.begin("controller", self.controller.name)
            trace.record("group_candidates", request={"round": calls // 2 + 1,
                         "active": [m.id for m in available]})
            if not available:
                stop = "no_candidates"
                break
            try:
                chosen, needs_summary = await retry_operation(
                    lambda: self.next_member(available, task.params.message, history),
                    context.retry)
            except (RuntimeError, httpx.HTTPError, KeyError, IndexError, ValueError) as error:
                trace.record("controller_error", error_type=type(error).__name__, error=str(error))
                if completed:
                    stop = "controller_error"
                    break
                raise RuntimeError("team controller could not select a member") from error
            calls += 1
            trace.record("group_route", response={"chosen": chosen.id if chosen else None})
            if chosen is None:
                stop = "no_selection"
                if completed and not needs_summary:
                    return completed
                if not attempted:
                    roster = "；".join(f"{m.name}（{m.role}）" for m in available)
                    direct_prompt = (
                        f"本群可用成员及职责：{roster}。无需介绍调度过程。"
                        "请直接回答用户的问题，不要输出调度 JSON，也不要声称已执行任务。"
                        f"用户问题：{task.params.message}")
                break
            attempted.add(chosen.id)
            if await context.member_turn(chosen):
                completed += 1
            calls += 1
        if not completed and direct_prompt is None:
            raise RuntimeError("no team member completed a reply")
        history = context.history()
        prompt = direct_prompt or (
            f"原始任务：{task.params.message}\n{SUMMARY_RULE}"
            "无需总结时只返回 NO_SUMMARY。否则请简短汇报本轮结果，仅依据实际回复，"
            "只写需要补充的内容，不介绍路由、分工或自己的名字。")
        trace.begin("summary", self.controller.name)
        trace.record("group_summary", request={"completed": completed, "calls_before_summary": calls,
                                              "stop_reason": stop})
        summary = await retry_operation(
            lambda: self.controller.run(history + [{"from": "me", "text": prompt}], context.scope),
            context.retry)
        if direct_prompt or summary.strip() != "NO_SUMMARY":
            context.post(self.controller, summary)
        return completed
