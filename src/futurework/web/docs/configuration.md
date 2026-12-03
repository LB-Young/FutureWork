# 配置文件索引

FutureWork 执行 `futurework init` 后，在 `~/.FutureWork/` 下加载用户配置。下面按“我要修改什么”列出入口。修改配置后重启 `futurework serve`；初始化会补齐缺少的文件，但不会覆盖已有 TOML。`~/.FutureWork/.env` 只追加缺失的变量名，不删除或修改已有赋值。

| 需求 | 配置文件 | 说明 |
| --- | --- | --- |
| 云平台密钥、公司代理地址、API 密钥 | `.env` | 赋值留在本机；已有值由用户手动修改 |
| 服务端口、默认模型、运行限制 | `app.toml` | `[server]`、`[model]` 等表 |
| 模型提供方、接口、模型别名、上下文长度 | `models.toml` | 每个模型独立设置 `context_window` |
| 小未的身份、模型、工具 | `agents/assistant.toml` | 小未介绍在同目录的 `assistant.md` |
| Agent 好友 | `abilities/friends/<id>.toml` | 人物长期介绍在 `memory/agents/<id>/profile.md` |
| 群聊 | `abilities/teams/<id>.toml` | 群介绍在 `memory/teams/<id>/profile.md` |
| Codex 等外部 Agent 的实际命令或 HTTP 地址 | `agent_backends.toml` | 好友 TOML 的 `[execution]` 引用 profile |
| 工具审批、超时、重试 | `tools.toml`、`runtime.toml` | 审批与各执行层重试分开配置 |
| 长上下文、记忆检索和压缩 | `context.toml` | 按模型窗口估算，历史按作用域隔离 |
| 媒体模型与 FFmpeg | `media.toml` | 图片与视频的模型别名及处理限制 |
| Skill、MCP、Workflow | `abilities/skills/`、`abilities/mcp/`、`abilities/workflows/` | 用户专用扩展能力 |

配置模型时，从 [模型平台与别名](./model-providers) 开始；配置好友和群聊时参阅 [Agent 好友与群聊](./agents-teams)。完整运行目录和记忆结构见 [记忆与历史](./data-memory)。
