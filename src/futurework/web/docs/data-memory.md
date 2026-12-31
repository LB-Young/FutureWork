# 用户数据目录

安装包的源码位于 `src/futurework/`，运行数据放在用户目录中。默认结构：

```text
~/.FutureWork/
├── app.toml                 # 服务、模型、规划、权限和工具运行参数
├── models.toml              # 平台实例与模型别名
├── user.md                  # 空白起始、最多 500 字的共享用户画像
├── agents/                 # 仅 assistant.toml 与 assistant.md
├── abilities/              # 内置及用户自建能力
│   ├── friends/            # 内置和自建好友的 <id>.toml
│   ├── teams/              # 内置和自建群聊的 <id>.toml
│   └── tools/skills/mcp/workflows/  # 用户扩展能力
├── skills/                 # 人工安装的 Skill
├── workflows/              # 预留的 Workflow 定义
├── mcp/                    # 预留的 MCP 连接定义
├── workspace/              # 内置文件工具的默认工作区
├── memory/
│   ├── assistant/          # 小未私聊 messages.jsonl、experiences.md 与执行轨迹 JSONL
│   ├── agents/<id>/        # 好友私聊 messages.jsonl、experiences.md、profile.md 与执行轨迹 JSONL
│   └── teams/<id>/         # 群聊 messages.jsonl、profile.md、overview.md、topics/<话题>/<参与者>.md 与执行轨迹 JSONL
├── data/                   # SQLite、plans/ 与 schedules/
├── logs/                   # 运行日志目录
└── cache/                  # 可重建缓存
```

首次初始化也会写入其他配置文件，例如 `tools.toml`、`prompts.toml`、`runtime.toml`、`context.toml`、`extensions.toml`。初始化时在用户目录生成的子目录说明文件是**用户本地文件**；仓库 GitHub 只跟踪根目录这一份 `README.md`。

默认目录名从旧版 `~/.futurework` 改为 `~/.FutureWork`。第一次执行 `futurework init` 或 `futurework serve` 时，如果新目录不存在且旧目录存在，会先复制旧目录（保留旧目录作为备份），再补齐缺失的内置配置。使用 `FUTUREWORK_HOME` 或 `--home` 时只作用于指定路径。`pip install -e .` 安装包和命令本身不会运行初始化钩子；安装后执行一次 `futurework init` 即可创建数据目录。旧版 `agents/` 中除 assistant 外的配置与 Markdown、旧版 `teams/` 中的群聊文件会在初始化时移入 `abilities/friends/`、`abilities/teams/`；若目标存在不同内容，初始化报错并保留原文件，避免覆盖。迁移后删除旧 `teams/` 目录。修改配置后重启服务生效。

首次初始化会从 TOML 生成缺失的 `memory/agents/<id>/profile.md`、`memory/teams/<id>/profile.md` 人物或群聊长期介绍，包含角色、性格或协作职责等初始内容；以后可直接编辑 Markdown，程序不会覆盖。旧的 `abilities/friends/<id>.md` 和 `abilities/teams/<id>.md` 在初始化时迁入各自记忆目录；如目标有不同内容，保留两份并报错。小未的介绍在 `agents/assistant.md`。小未每次调用模型时加载所有 Agent 和群聊的介绍全文；目前自动分派的 Agent 排名仍由能力分值规则决定。她在个人私聊中只读取自己的经验，在群中控时只读取当前群的经验。好友私聊只读取该好友的经验，群成员只读取该群的经验和自己的角色介绍，不能自动读取私聊经验。

`messages.jsonl` 保存 SQLite 已提交消息的完整原文、发送者、时间、消息 ID 和关联任务/审批 ID；群聊日志保留每个发言人的名字。Markdown 经验由当前版本按用户请求和 Agent 回复自动提取若干行，写入 `experiences.md` 或群聊的主题/参与者文件，并以 `source` 标记关联原消息；它是可编辑的简要记录，不是模型生成的深度反思。`overview.md` 索引群聊处理过的话题，主题目录的 `index.md` 索引参与者经验。启动时会补齐数据库中尚未镜像的消息，重复启动不会重复追加。`context.toml` 的 `[memory]` 表控制经验提取行数、长度、主题名长度和注入提示词的经验长度；原始 JSONL 不截断。介绍 Markdown 全文会进入小未提示词，维护时应控制其篇幅。

## 完整执行轨迹与排错

每个作用域独立保存执行轨迹：小未私聊在 `~/.FutureWork/memory/assistant/`，好友私聊在 `memory/agents/<好友ID>/`，群聊在 `memory/teams/<群ID>/`。群聊中每个成员的模型与工具调用写到**群聊目录**，记录中用 `actor_id` 区分人员；好友被小未单独指派时写到该好友的私聊目录。下列文件均为逐行 JSON，可以按 `run_id` 查同一次 Agent 执行、按 `model_call_id` 查一次模型请求与结果、按 `call_id` 查工具调用、按 `task_id` 查分派任务：

| 文件 | 记录内容 |
| --- | --- |
| `messages.jsonl` | 用户、小未、好友及群成员实际显示的消息原文，含 `id`、`speaker`、`sender_kind`、`task_id`。 |
| `model_calls.jsonl` | 每次模型请求的完整 `messages`、工具 schema、模型别名及与请求位置对应的 `message_ids`；下一行记录模型文本及工具调用参数，失败时写 `model_error`、错误详情及可取得的供应商响应原文。压缩摘要使用 `phase = "compaction"`。 |
| `tool_calls.jsonl` | 模型提交的完整 `arguments`、审批决定、每次执行的原始输出或错误、最终返回给模型的 `returned_output`；包括校验失败与拒绝执行。 |
| `compactions.jsonl` | 压缩前后的完整消息列表、参与压缩的 `source_messages`、`source_start_message_id`、`source_end_message_id`、摘要文本及估算量。 |
| `external_calls.jsonl` | Codex、OpenClaw、Claude Code 或自写外部 Agent 的输入、实际 CLI 提示词或 HTTP JSON，以及完整捕获的输出或失败详情。 |

例如压缩记录中的 `source_start_message_id = "m1"`、`source_end_message_id = "m8"` 表示本次摘要覆盖从 m1 到 m8 的旧消息；`summary_message_id` 是新摘要自己的 ID。工具回复在模型输入中也有独立 `message_id`，可用 `model_calls.jsonl` 的位置映射与压缩记录对照。排查某次执行时，可在目标记忆目录运行 `rg '运行ID' *.jsonl` 查出跨文件的模型、工具和压缩事件。所有轨迹默认由 `context.toml [trace] enabled = true` 开启；设为 `false` 只停写模型、工具与压缩调试轨迹，聊天消息与经验仍照常保存，改动后重启服务生效。轨迹记录的是运行时**实际收到和交给下一层的内容**，不会补造已经由工具 handler 自身按配置限制掉的外部内容。它们可能包含用户输入、文件片段和工具参数，请只在本机受信任的用户目录中查看，不要上传到 Git。

## 手动压缩当前会话

在小未、好友私聊或群聊的标题栏点击 **压缩上下文**，位置在 **消息视图** 左侧。首次压缩会读取当前会话的全部原始消息。再次点击时，模型只接收上一份摘要和此后新增的消息。若没有新消息，不调用模型。长对话会按模型窗口分段处理，全部成功后才保存本次摘要。会话正在执行任务时，请等任务结束后再压缩。

原生好友使用各自的模型。群聊和外接好友使用小未配置的模型进行总结，消息只取自目标会话。若模型使用云端 API，对话内容会发送给该服务。外接程序自身维护的历史不受影响。

完成后自动切换至 **最新摘要 + 后续消息**。在 **消息视图** 中选择 **全部消息** 可查看原文，选择 **全部消息 + 各阶段摘要** 可对照历次摘要。切换视图不会改变模型输入。手动摘要和来源 ID 保存在对应记忆目录的 `compactions.jsonl`，即使关闭调试轨迹也会保留。开启轨迹时可通过 `phase = "manual_compaction"` 查看本次模型调用。

## 记忆检索与长上下文压缩

模型可调用 `search_memory(query, limit?, group_id?)`。小未和好友私聊先搜索各自的 `experiences.md`，没有相关命中再查各自的 `messages.jsonl`。群聊成员先查本群 `topics/*/<成员ID>.md`，再查 `overview.md` 和本群其他成员的经验文件；索引命中时会附带话题下的成员经验。仍未命中时，先查本人在本群的原始消息，再查本群全部原始消息。返回值是 JSON，包含命中层级、文件相对路径、内容、评分和可用的源消息 ID。好友私聊无法指定其他群；小未私聊只有明确指定已配置的群 ID 才能检索该群。当前检索为关键词匹配，不是向量语义搜索；中文用连续双字片段匹配。`context.toml [memory]` 中的 `search_*` 参数控制开关、文件/日志扫描量、结果数和长度。

运行时按当前模型别名的 `context_window`、`max_output_tokens`（未填写时用 `app.toml [model] max_output_tokens`，与实际模型请求一致）、完整消息和工具定义估算 Token。每个模型都必须在 `models.toml` 中明确填写正整数 `context_window`；旧目录中未改名的内置模型会在初始化时补齐缺失窗口，用户已设置的值不会被覆盖；更换了 `remote_id` 的模型和新建模型需手动设置。达到触发比例或剩余预算阈值时，保留最近消息与完整工具调用轮次，将更早的消息交给当前模型总结为一条摘要；模型失败时使用有限长度的原文摘录。摘要请求也受同一模型窗口限制。后续对话从已保存的最近摘要继续，不会修改 SQLite 原始消息或 `messages.jsonl`。压缩记录写入当前作用域的 `compactions.jsonl`，保存参与者、源片段起止消息 ID、完整原文、摘要、方法和压缩前后估算量。`[compaction]` 提供触发比例、剩余预算阈值、最近消息数量、压缩轮数和摘要长度等配置；剩余阈值最多取窗口的十分之一，避免小模型始终触发压缩。估算器按 UTF-8 字节数估算，实际平台 Token 计数可能不同；如果固定的系统提示词或最近消息本身超过模型窗口，会明确报错，需要扩大模型窗口或缩短输入。修改配置后重启服务生效。

## 配置归属

| 内容 | 用户目录下的文件 |
| --- | --- |
| 个人助理 | `agents/assistant.toml` |
| 好友身份、工具、专属指令 | `abilities/friends/<id>.toml` |
| 群聊名称、成员、模式与回复限制 | `abilities/teams/<id>.toml` |
| 通用指令、协作模式和工具纠错提示 | `prompts.toml` |
| 模型、平台、发现服务和排序模型 | `models.toml` |
| 默认模型选择与匹配规则 | `app.toml`、`media.toml` |

好友和群聊的 Markdown 介绍保留个人补充内容。程序只在缺少文件时生成初始介绍。旧版好友升级时，只有匹配旧标题的行会随内置名称更新。内置好友能申请的专属工具由程序包内的好友定义和工具声明共同限定，用户编辑配置不能扩大专属权限。
