# Web、App、CLI 与 API 入口

四种入口使用同一套消息、任务、群聊和审批逻辑。配置与历史统一存放在当前用户的 `~/.FutureWork/`，切换入口不会复制另一份团队。

## 网页

```bash
futurework serve
```

默认打开 <http://127.0.0.1:8000/>。端口在 `app.toml [server]` 中配置；本机端口被占用时，先停止旧服务或更换端口。

## 桌面 App

```bash
futurework app
```

桌面入口用 pywebview 打开同一服务。它读取相同用户目录和端口配置；如果该端口已有服务占用，应先核对并停止原进程。

## 终端单次对话

```bash
futurework chat --conversation assistant --message "帮我梳理今天的工作"
futurework chat --conversation image --message "介绍你的职责"
```

`--conversation` 可选择小未或已配置的好友、群聊 ID。消息仍写入对应会话历史。

## 无页面 API

```bash
futurework api
```

该模式不挂载聊天页面，业务接口要求 Bearer 密钥。运行前在 `~/.FutureWork/.env` 设置 `FUTUREWORK_API_KEY`，或在 `app.toml [entrypoints.api]` 指定另一个密钥变量名。调用示例和参数见 [API 接入](/docs/guide/api)及[交互式 API 文档](/docs#api)。
