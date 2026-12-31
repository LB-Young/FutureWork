# 外部 Agent 好友

FutureWork 可以把已经独立运行的 Agent 程序接为好友。外接 Agent 自己管理模型、工具和 Skill；FutureWork 负责给它发送当前会话的任务与有限历史，展示结果，并在支持的协议下转发审批。Codex、OpenClaw 和 Claude Code 随初始化安装为配置示例，但实际可用性取决于本机程序和账户。内置好友“Agent 集成工程师”负责调查新程序的实际调用协议，并可经审批写入新的好友 TOML 与后端 profile；她的 `external-agent-discovery` 和 `external-agent-connect` Skill 各自保存流程、参考资料和脚本。写入配置后仍需重启服务，再检查健康状态并完成一轮真实任务。

## 模型、执行模式与进度

Codex、Claude Code 和 OpenClaw 支持在「配置能力」中选择模型，也可填写自定义模型 ID。Codex 从本机模型缓存获取候选项，Claude Code 提供常用别名，OpenClaw 读取本机默认配置。可用性以执行器账号为准。选择「跟随执行器默认模型」并保存会移除模型覆盖参数。

在 Codex 或 Claude Code 好友窗口打开「配置能力」，选择执行模式并保存。新安装默认使用「全部权限 · 直接执行」，可在当前系统账户权限内修改文件和运行命令，务必只分派可信任务。保存会更新同一执行器配置下的所有新任务，进行中的任务保留原模式。Codex 的工作区可写模式默认使用 `~/.FutureWork/workspace`。OpenClaw 沿用自身权限设置。

外接执行器默认超时为 30 分钟，单独设置的超时优先。聊天窗口显示执行阶段和耗时。进程输出字节数包含标准输出和错误输出，部分 CLI 只在结束时输出。委派失败后可在接单好友窗口查看原因，开启追踪后可在该好友记忆目录的 `external_calls.jsonl` 中查看限长输出，日志可能包含敏感信息。

## 选择接入方式

| 执行器 | 适用程序 | 审批能力 |
| --- | --- | --- |
| `cli` | 支持一次性无交互命令的完整 Agent | 内部审批由该程序处理，FutureWork 无法逐项转发 |
| `process` | 可读写 FutureWork JSONL 协议的本机进程 | 开启 `approval_protocol = "jsonl-v1"` 后可转发审批 |
| `http` | 接受 FutureWork Agent v1 JSON 的服务 | 当前无执行中审批回传 |

## 配置位置

好友的显示名、职责和执行类型写在 `~/.FutureWork/abilities/friends/<id>.toml`；实际命令、参数、工作目录、响应解析和环境变量白名单写在 `~/.FutureWork/agent_backends.toml` 的 profile 中。好友 TOML 的 `[execution]` 引用该 profile。用户只需配置文件即可新增兼容协议的 Agent，FutureWork Python 代码无需按产品名称分支。

例如一个 CLI 好友的身份配置如下；执行器 profile 还需单独定义：

```toml
schema_version = 1
id = "my_agent"
name = "专业助手"
role = "按其自身配置执行任务"
kind = "friend"
status = "active"
tools = []

[execution]
kind = "cli"
profile = "my_agent"
```

外接好友的 `tools = []` 不限制目标程序的内部工具。CLI 子进程以当前操作系统用户身份运行，`workdir` 和环境变量白名单也不是操作系统级沙箱。涉及本机写入时，应在目标 Agent 自身配置权限；若希望 FutureWork 展示逐项审批，使用支持审批回传的 JSONL 进程协议。

## 接入步骤

1. 在启动 FutureWork 的同一用户环境中确认目标程序可执行、可无交互接收任务。
2. 选择 `cli`、`process` 或 `http` 协议，写好友 TOML 和执行器 profile。
3. 重启服务，运行 `futurework doctor` 或调用好友的 `/health` 接口。
4. 在该好友私聊发送一个无副作用的测试任务，再让小未把明确任务分派给它。

字段、协议消息、审批示例与排错步骤见[外部 Agent 接入 Cookbook](/docs/guide/external-agent-cookbook)。

## 常见本机执行器问题

- **Codex 报 `model_not_found`**：Codex 当前选中的模型不在该账号可用目录中。先用其 CLI 验证一个可用模型，再在 `agent_backends.toml` 的 `codex_local.arguments` 中为 `exec` 添加 `"-m", "模型ID"`；这样只覆盖 FutureWork 的调用，不改全局 Codex 配置。
- **Claude Code 报 `402 insufficient balance`**：当前 Claude Code 所连接的模型接口余额不足。检查它自身的账号、接口地址及付款状态；修改 FutureWork 的工具权限无法解决余额问题。
- **OpenClaw 报 `exclusive offline state ownership`**：Gateway 正在持有状态目录，而执行器参数含 `--local`。使用 Gateway 时，从 `openclaw_local.arguments` 中去掉 `--local`；只有确认 Gateway 已停且需要离线执行时才保留它。

修改用户目录的 profile 后重启 FutureWork。网页中的失败消息只显示归类后的安全提示；完整命令输出仍保存在对应好友的 `external_calls.jsonl`，用于排查具体原因。
