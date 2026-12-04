---
name: skill-finder
description: "用户想寻找可安装的 Skill 时，搜索 skills.sh、SkillsMP 与 ClawHub，比较适用性与依赖，推荐一个最合适的候选。"
user-invocable: true
---

# 寻找 Skill

1. 从用户任务中提炼具体用途、语言、运行环境和不能接受的依赖；调用 `skill_find` 搜索三个平台。
2. 比较工具返回的每个候选的任务匹配度、来源、描述和可安装性。搜索失败的平台要明确说明，不能声称已比较它。
3. 优先选择任务匹配、来源清楚、内容可获取且依赖最少的候选；流行度只是辅助。给用户一个首选及简短理由，也说明其它较好的候选为何没选。
4. 用户要求安装时，将选中的 `source` 和 `identifier` 交给 `skill_install`。不要用 `bash`、网页脚本或其他路径绕开安装审批。
5. Anthropic 和 Codex 的平台不参与搜索。搜不到合适的 Skill 时直接说明，可根据用户要求用 skill-creator 制作。
