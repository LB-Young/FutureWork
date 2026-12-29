# 运行架构

这一页供开发者理解请求和上下文如何流转。实际接口字段以[交互式 API 文档](/docs#api)为准，用户可先阅读[快速开始](/docs/guide/quickstart)。

## 入口到 Runtime

Web、App、CLI 和 API 把请求封装为 `RunParams`，再由 `TaskFactory` 根据会话目标生成 `agent_chat`、`group_swarm` 或 `group_controlled` Task。工厂不调用模型，也不写数据库。`TaskRuntime` 负责消息幂等、用户消息持久化、运行时路由和任务级错误处理；具体的模型与工具循环在 `AgentRuntime` 或群模式 Runtime 中执行。

小未和好友通过 `Agent` 对象调用共享的 `AgentRuntime`，会话历史由调用方传入。小未在个人私聊中决定调用 `delegate_task` 时，工具执行层才创建持久分派任务。

每次收到群任务，`TeamRuntime.run()` 按群成员顺序加载活跃好友，创建本次任务的 `Agent` 对象和 `TeamContext`，只初始化当前模式的执行器。上下文负责读取群历史、写入群消息、记录执行过程和提供回复上限。每位成员发言前都会读取最新群历史。

- `SwarmRuntime` 将任务交给被 @ 的活跃成员，未匹配时向全群开放。成员自主回复、跳过或请求其他成员接力。群内交接优先，同一轮每人最多执行一次，已发言者收到新请求后可在下一轮继续。
- `ControlledRuntime` 额外接收小未作为中控。同一次任务的选人、再次决策和汇总共用这个对象。

## 对象与依赖

一次 Agent 执行把身份、会话历史、模型别名和工具授权组成 `AgentRun`；模型与工具调用继续使用 `ModelRequest`、`ModelResult`、`ToolRequest`、`ToolResult` 传递。HTTP、TOML 和 SQLite 边界使用映射对象，进入运行层后转换为带类型的对象。

API 启动时创建数据库、消息和配置服务。TaskRuntime 一次性装配 AgentRuntime、TeamRuntime、审批和分派服务；模型网关按模型别名缓存适配器。Agent、Team、Task 和工具执行层有各自的重试约束，参数位于 `runtime.toml`、`tools.toml` 和 `app.toml`。

## 上下文与恢复

小未私聊、好友私聊和群聊拥有独立历史。群成员的回复保存在群会话中，不写到该好友私聊。执行轨迹按当前作用域写入 JSONL；长上下文压缩不会改写原始消息。服务重启时不会自动重放可能已有副作用的未完成任务。详见[记忆与历史](/docs/guide/data-memory)。

更完整的设计背景见仓库内的[系统设计](https://github.com/LB-Young/FutureWork/blob/main/docs/system-design.md)和[工程目录设计](https://github.com/LB-Young/FutureWork/blob/main/docs/project-structure.md)。
