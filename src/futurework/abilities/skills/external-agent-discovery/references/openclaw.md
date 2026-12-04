# OpenClaw 接入经验

内置 profile `openclaw_local` 使用 `openclaw agent --json --session-id {session_id} --timeout {timeout_seconds} --message {prompt}`，健康检查为 `openclaw config validate`。答复从 JSON 的 `result.payloads[*].text` 提取，`status` 为 `error` 或 `failed` 时视为失败。

遇到 `exclusive offline state ownership` 时检查是否同时运行 Gateway 和 `--local`。Gateway 持有状态目录时应去掉 `--local`；只有明确停用 Gateway 且需要离线执行时才考虑它。`--session-id` 由 FutureWork 按好友与会话作用域稳定生成；不应跨好友共用。配置校验通过不代表真实 Agent 回合一定成功。
