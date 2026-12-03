# API 接入

网页、桌面 App、CLI 与无页面 API 都进入相同的任务运行逻辑。接口路径以 `/api/v1` 开头；请求、响应、字段约束和在线试用请打开 [交互式 API 接口](/docs#api)。

## 服务模式

`futurework serve` 启动网页和 API；`futurework api` 只启动 API。无页面 API 模式要求在 `~/.FutureWork/.env` 设置 `FUTUREWORK_API_KEY`，业务请求携带 `Authorization: Bearer <密钥>`。不要把密钥提交到仓库。

## 最小请求

先查询健康状态，再发送消息。每次消息使用唯一 `client_message_id`，用于识别重复请求；`assistant` 是小未会话 ID。

```bash
curl http://127.0.0.1:8000/api/v1/health
curl -X POST http://127.0.0.1:8000/api/v1/conversations/assistant/messages \
  -H 'Content-Type: application/json' \
  -d '{"client_message_id":"example-001","body":"你好"}'
```

第二个命令适用于 `futurework serve`；如果运行的是 `futurework api`，还需添加 Bearer 请求头。模型执行可能持续一段时间；可通过会话消息接口和 `/api/v1/events` 观察进度。任务分派后使用 `/api/v1/tasks/{task_id}` 查询状态，运行中可用 `/api/v1/tasks/{task_id}/cancel` 终止。

接口总览及真实 schema 以 [交互式 API 接口](/docs#api) 为准；不要从示例猜测全部可选字段。
