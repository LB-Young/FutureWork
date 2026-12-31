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

## Swarm 自主协作

先运行 `ollama pull tev1:0.8b`。未 @ 指定成员且有 2 至 26 名活跃成员时，默认向本机 Ollama 的 `/v1/systemone` 发送本次问题、成员 ID、角色及职责。模型判断谁最适合先处理请求，所有候选按返回概率降序排列。同分保留配置顺序。超过 26 人、服务不可用或结果无效时按原顺序执行。排序只影响初始顺序，后续交接仍然优先。此次排序请求不占成员调用额度。

打开 **设置 → 默认模型**，在「决策模型」选择 Ollama 或 LM Studio 已安装的决策模型并保存。新下载的模型可点「刷新本地模型」重新发现。未识别时在「模型服务」中将类型设为「决策（System One）」。

接入云端时，在 **模型服务** 添加支持 System One 的平台，选择对应协议，填写 HTTPS 服务地址（例如 `https://api.typesafe.ai/v1`）和 Bearer 密钥，保存平台，再添加厂商提供的模型 ID 并选为默认决策模型。Swarm 排序会将问题及成员 ID、职责和角色发送给所选平台。

保存后 `app.toml` 的 `[model].decision_model` 指向模型别名，优先于环境变量，旧版 `[model.jev]` 在首次保存新决策模型前仍然生效。未保存时，可用 `FUTUREWORK_SWARM_DECISION_URL` 和 `FUTUREWORK_SWARM_MODEL` 指定决策服务，或设置 `FUTUREWORK_SWARM_EMBED_URL` 启用向量排序。以下示例使用 LM Studio 的向量模型。

```sh
export FUTUREWORK_SWARM_EMBED_URL=http://127.0.0.1:1234/v1/embeddings
export FUTUREWORK_SWARM_MODEL=text-embedding-nomic-embed-text-v1.5
```

用 `@好友名` 或 `@好友ID` 指定首批处理人，也可以直接发给全群。成员读取最新群消息，自行决定回复、跳过或邀请其他成员。比如让设计师出稿、文案核对标题、设计师根据反馈修改。群内没有中控，也不会额外调用小未汇总。

每轮每位成员最多执行一次，交接请求优先，同一成员尚未处理的请求会合并。没有待处理请求时结束。每轮人数、总轮数和成员调用次数分别受 `max_responders_per_round`、`max_rounds`、`max_total_model_calls` 限制。Swarm 默认最多执行 100 轮，累计调用成员最多 200 次。群聊的 `[reply]` 配置可覆盖这些默认值。跳过和失败也占用调用次数。这里统计成员执行次数，成员内部的工具调用和重试另有预算。

成员普通回复直接发到群里。接入外部 Agent 时，可在回复正文末尾单独写一行 `[[swarm:handoff:design,write]]` 请求群内同伴接手，或只返回 `[[swarm:pass]]` 跳过。用户无需输入这些标记。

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

若没有合适好友，小未可以提出创建建议并使用 `manage_friend`，但 `delegate_task` 不会暗中创建好友。`auto` 兼容模式只按 `app.toml` 中的 `planner` 规则匹配已有好友，不会自动选择群聊。候选分数只是排序依据，仍需确认目标模型或外部执行器可用。

创建原生好友时可以在弹窗中同时选择模型、Tool、Skill、Workflow 和 MCP。填入“还缺少的能力”后，页面会将名称、职责、已选配置和缺口作为任务发给小未；她先委派能力拓展工程师调用 `provision_ability(operation="inspect")` 核对本机能力。现成能力直接授权；缺少 Skill 时委派能力拓展工程师使用 `skill_find` 搜索三个平台，比较候选后通过 `skill_install` 安装，找不到合适来源则用 `skill_create` 创建。缺少 Tool、MCP 或 Workflow 时，能力拓展工程师调用 `provision_ability(operation="create")` **逐项**生成到用户目录，每项需要单独审批，成功后才调用 `manage_friend` 创建好友。若任何能力安装、验证或审批失败，应说明缺口，不创建一个功能不全的好友。

生成的 Tool 是 `~/.FutureWork/abilities/tools/<ID>/manifest.toml` 加 `handler.py`，脚本须以说明文档字符串开头，提供 `run(args, config)` 并返回字符串；每次执行在独立子进程中进行，受好友授权、入参校验、超时与审批控制。MCP 位于 `abilities/mcp/<ID>/manifest.toml`，创建时要通过实际连接与工具列表检查；Workflow 位于 `abilities/workflows/<ID>/workflow.toml`，必须引用现有活跃好友并通过工作流结构校验。未审批的代码或配置不会写入目录，已有同名能力不会被覆盖。模型生成的 Tool 脚本只做语法和入口校验；依赖、业务正确性仍需在实际使用时验证。

群聊是已有好友共同使用的任务空间。中控沿用个人助理小未的身份、模型、工具配置和审批设置。群内指派由中控循环处理，管理好友、管理群聊和跨会话委派等私聊专属工具仍只在小未私聊中可用。

消息按所在会话保存，以下路径相对于 `~/.FutureWork/`。

- 群内指派、成员回复和中控汇总都写入 `memory/teams/<群 ID>/messages.jsonl`。
- 好友私聊、由小未直接委派给该好友的任务及其回复写入 `memory/agents/<好友 ID>/messages.jsonl`。
- 小未私聊中的用户请求、委派进度和结果汇报写入 `memory/assistant/messages.jsonl`。

关于任务状态、终止和审批，参阅[任务、工具与审批](/docs/guide/tools-approvals)；运行时对象与执行链见[运行架构](/docs/guide/architecture)。
