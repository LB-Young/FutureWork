# Agent 好友与群聊

小未是个人助理，始终在好友列表置顶。其余好友可以使用 FutureWork 原生模型与工具，也可以连接 Codex、OpenClaw、Claude Code 等独立 Agent。每个好友有自己的职责、配置和私聊历史。

## 创建与配置好友

小未的配置是 `~/.FutureWork/agents/assistant.toml`；其他好友在 `~/.FutureWork/abilities/friends/<ID>.toml`。文件名必须与 `id` 相同。一个简化示例：

```toml
schema_version = 1
id = "research"
name = "知知"
role = "研究与洞察"
kind = "friend"
status = "active"
tools = ["calculator"]

[model]
id = "ollama_local"

[capabilities]
"research.web" = 0.9
```

`role` 说明职责，`capabilities` 帮助小未寻找候选好友；`model` 引用 [models.toml 中的模型别名](/docs/guide/model-providers)。原生好友的 `tools` 是 FutureWork 工具授权；外接好友由外部程序自行管理模型和内部工具，配置方法见[外部 Agent 好友](/docs/guide/external-agents)。

也可以在页面创建好友，或请小未调用 `manage_friend`。创建时可设置名称、职责、模型、工具、Skill 和能力分值；涉及创建或修改身份的操作需要审批。好友长期介绍保存在 `memory/agents/<ID>/profile.md`，只有小未能通过身份管理工具修改。

## 创建与配置群聊

群聊配置在 `~/.FutureWork/abilities/teams/<ID>.toml`。成员填写已有好友的 ID，不复制他们各自的模型与工具配置。`swarm` 由成员协作，`controlled` 由小未持续分析和指派，直到给用户汇报结果。

```toml
schema_version = 1
id = "launch"
name = "产品发布小组"
status = "active"
members = ["design", "write", "plan"]
mode = "controlled"

[reply]
max_responders_per_round = 3
max_rounds = 2
max_total_model_calls = 8

[controller]
agent_id = "assistant"
```

可以在页面选择成员创建群聊，也可以请小未调用 `manage_team` 创建或修改。创建与修改需要审批；小未中控群的 `[controller] agent_id` 为 `assistant`。群聊的长期介绍保存在 `memory/teams/<ID>/profile.md`。

## 小未如何分派

小未需要委派时，应先调用 `find_friends_and_teams` 查询当前好友和群聊，再按职责、能力和成员选择固定目标，调用 `delegate_task`。她会在自己的对话中先展示分派进度，并以“小未”的身份向目标会话发送任务消息。目标好友或群聊的结果会留在对应会话，小未再向你汇报。

若没有合适好友，小未可以提出创建建议并使用 `manage_friend`，但 `delegate_task` 不会暗中创建好友。`auto` 兼容模式只按 `planner.toml` 的规则匹配已有好友，不会自动选择群聊。候选分数只是排序依据，仍需确认目标模型或外部执行器可用。

好友私聊、群聊和小未私聊分别使用独立历史。关于任务状态、终止和审批，参阅[任务、工具与审批](/docs/guide/tools-approvals)；运行时对象与执行链见[运行架构](/docs/guide/architecture)。
