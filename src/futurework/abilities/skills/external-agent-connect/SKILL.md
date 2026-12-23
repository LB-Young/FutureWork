---
name: external-agent-connect
description: "目标外部 Agent 的实际协议与参数已核实，用户要求把它注册为 FutureWork 好友时使用。"
user-invocable: true
---

# 将外部 Agent 接为好友

1. 先按 `external-agent-discovery` 核实目标程序的真实非交互输入、输出和权限边界。不要套用 Codex、Claude Code 或 OpenClaw 的参数到其他 Agent。
2. 为用户准备 `friend` 与 `backend` 两个对象并解释：`friend` 包含 `id`、`name`、`role`、`capabilities`；`backend` 包含 `id`、`kind`，CLI/process 需 `executable` 和 `arguments`，HTTP 需 `endpoint`。JSON 输出要给 `response_path` 等字段；文件输出要在 `arguments` 中使用 `{output_file}`。
3. 调用 `register_external_agent`。审批前用户能看到完整参数；工具拒绝覆盖已有好友或 profile，验证失败会恢复原配置。不要把密钥值传给工具，只传 `auth_env` / `environment` 的变量名。
4. 工具成功只表示配置已保存。告诉用户需要重启服务，并执行针对新好友的健康检查与一轮真实任务；未经过真实任务验证时不要声称目标 Agent 已可用。
5. 外接 Agent 的模型、内部工具、内部 Skill 和审批仍由目标程序管理；普通 CLI 和 HTTP 不会把内部逐项审批转发给 FutureWork。需要此功能时先实现 `process` 的 `jsonl-v1` 审批协议。

## HTTP 注册参数

`friend.capabilities` 是能力名称到分数的对象，分数大于 0 且不超过 1。
`backend` 示例为 `{"id":"sample_http","kind":"http","endpoint":"http://127.0.0.1:8765/api/v1/futurework/agent","timeout_seconds":180,"health_timeout_seconds":5}`。
endpoint 仅填写 URL。如果健康检查位于服务根路径 /health，另设 `health_path = "/health"`，否则默认在 endpoint 后追加 /health。适配器自动使用 POST、futurework-agent-v1 和好友 ID，不传 method、protocol、agent_id 或 health_endpoint。
收到 invalid_input 时按错误提示自行修正后提交。用户拒绝后停止，不得重新申请相同操作。
