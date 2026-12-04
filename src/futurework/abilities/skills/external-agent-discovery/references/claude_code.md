# Claude Code 接入经验

内置 profile `claude_code_local` 使用 `claude -p --output-format json --permission-mode dontAsk --no-session-persistence {prompt}`。结果从 JSON 的 `result` 字段提取，`is_error = true` 作为失败信号。这是当前内置 profile 的约定，目标版本的实际 CLI 和输出仍需核实。

Claude Code 若返回 `402 insufficient balance`，问题在其账号或模型接口余额；FutureWork 的好友工具权限不能解决。`ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL` 仅作为可选环境变量名传给进程，不在 profile 中保存值。普通 CLI 模式无法转发其内部逐项审批。
