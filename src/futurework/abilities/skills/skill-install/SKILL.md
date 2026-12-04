---
name: skill-install
description: "用户选定候选 Skill 并要求安装时，检查来源和依赖，经审批安装到 FutureWork 用户能力目录。"
user-invocable: true
---

# 安装 Skill

1. 仅安装 `skill_find` 给出的候选；核对 source、identifier、仓库或发布者和任务用途。
2. 告知用户将安装的技能、来源以及可能包含脚本、网络访问或环境变量等依赖。对有风险或不完整的内容，不要假设可直接运行。
3. 调用 `skill_install`；该工具经过用户审批，且不会覆盖已有同名目录。审批未通过不得声称完成。
4. 安装后核对工具返回的路径、文件列表和 `SKILL.md`。安装仅使技能可被发现；要让某位好友使用它，还需单独在好友配置中启用，并配置所需工具权限。
