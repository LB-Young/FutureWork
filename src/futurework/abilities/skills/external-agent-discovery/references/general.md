# 通用接入流程

外部 Agent 是独立程序，不需要 FutureWork 模型、Tool、Skill 或 MCP 配置。FutureWork 只负责把当前作用域的任务交给它、显示结果；只有支持 `approval_protocol = "jsonl-v1"` 的 `process` 后端才能逐项转发审批。

1. 在启动 FutureWork 的用户环境下确认可执行文件或 HTTP 服务可用，检查目标 Agent 本身能否独立完成一轮非交互任务。
2. 选择 `cli`、`process` 或 `http`。`cli` 使用无 shell 的 argv 列表，要求 `{prompt}` 或 `{message}`；`process` 接收 FutureWork Agent v1 JSONL；`http` 接受 Agent v1 JSON 请求并返回 `{"text":"..."}`。
3. 核对真实输出形式：纯文本、单个 JSON 的字段路径，或 `{output_file}`；不要把日志混入 JSON 结果。工作目录须真实存在；超时和最大输出受 profile 限制。
4. 用户目录的 `abilities/friends/<id>.toml` 定义好友，`agent_backends.toml [profiles.<id>]` 定义后端。密钥只在 `.env` 存值，profile 只列变量名。
5. 审批配置写入后，重启 FutureWork，再做健康检查和一轮真实聊天。健康检查通常只验证命令或端点，不验证账号、模型及业务输出。之后可再让小未分派一个小任务。

详细字段、占位符及 JSONL 协议见项目 `docs/external-agent-cookbook.md`。
