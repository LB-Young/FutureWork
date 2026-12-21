# LM Studio 本地模型

在 LM Studio 中下载模型并启动 **Local Server**。默认端口为 `1234`。打开 FutureWork 页面时，程序会查询本机 `http://127.0.0.1:1234/api/v1/models`，把其中的 LLM 模型加入好友配置的模型选项。模型以 `LM Studio · 模型名` 显示；选择并保存后，好友会通过 LM Studio 的 OpenAI 兼容接口执行请求。无需逐个手写模型别名。

如果服务端口不同，在 `~/.FutureWork/.env` 中填写 `LM_STUDIO_BASE_URL`，例如 `http://127.0.0.1:1235`，然后重启 FutureWork。启用 LM Studio 认证时，再填写 `LM_STUDIO_API_TOKEN`。查询范围仅允许本机回环地址；局域网服务请按[多实例与局域网](./local-endpoints)手动配置。

自动发现的模型会追加到 `~/.FutureWork/models.toml`，重启后配置仍在。程序不会覆盖你已有的别名。发现时读取服务提供的上下文长度和工具调用能力；实际请求是否可用仍取决于模型和 LM Studio 的服务设置。若服务报告的长度高于运行时实际配置，请手动调整生成条目中的 `context_window`。

若没有出现模型，检查 Local Server 是否已启动：

```bash
curl http://127.0.0.1:1234/api/v1/models
```

启动或下载新模型后刷新 FutureWork 页面。LM Studio 不可连接时，已有云模型与已配置的本地模型仍会留在列表中。
