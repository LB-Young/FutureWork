# 公司 HTTP 模型代理

如果公司模型使用 Bamboo 的 `http_provider.py` 协议，应选用 `adapter = "http_provider"`，而非 `openai_chat`。此协议把 `base_url` 当作**完整 POST 地址**，不会自动拼接 `/chat/completions`；请求外层是 `model`、`request`、`timeout`，其中 `request.messages` 的文本内容是 `[{"type":"text","text":"..."}]` 格式。响应既可直接返回 Chat Completion，也可用 `result` 包住它；适配器同时识别 `success`、`code`、`errorCode` 业务状态和工具调用。

新用户目录内置以下示例；旧用户目录需手工把相应表加到 `~/.FutureWork/models.toml`：

```toml
[providers.company_http]
adapter = "http_provider"
base_url = "${HTTP_PROVIDER_BASE_URL}"
api_key_env = "HTTP_PROVIDER_API_KEY"
allow_insecure_http = true

[models.company_http_local]
provider = "company_http"
remote_id = "local_openai-gpt-5.2-chat"
context_window = 128000
supports_tools = false
temperature = 1.0
max_output_tokens = 4096
timeout_seconds = 60

[models.company_http_local.extra_body]
timeout = 30
```

运行前在启动 FutureWork 的终端设置公司代理的**完整地址**和访问密钥：

```bash
export HTTP_PROVIDER_BASE_URL="https://公司代理的完整请求地址"
export HTTP_PROVIDER_API_KEY="你的访问密钥"
futurework doctor
futurework serve
```

上面的地址只是填写位置，不是实际可访问地址。`context_window` 也必须改为公司服务实际开放的输入与输出总窗口。`HTTP_PROVIDER_BASE_URL` 只有选用该模型时才会读取；`futurework doctor` 可在未设置公司环境变量时检查其他配置。实际 `remote_id` 应按公司服务要求修改；当前示例会按 Bamboo 的规则将开头的 `local_` 去掉后发送。模型如需额外请求字段，可在 `[models.company_http_local.extra_body.request]` 下填写；如需额外请求头，可在 `[providers.company_http.extra_headers]` 或 `[models.company_http_local.extra_headers]` 下填写。请求头的值也可以写成完整的 `${环境变量名}` 引用，使用时再解析。只有公司服务支持同样的工具调用格式时，才把 `supports_tools` 设为 `true`。

切换小未及好友的方法与 Ollama 相同：将各自 TOML 的 `[model] id` 改为 `company_http_local`；将 `app.toml` 的 `[model] default_model` 改成该别名，会影响之后创建且未显式指定模型的 Agent。服务使用局域网明文 HTTP 时保留 `allow_insecure_http = true`；使用 HTTPS 可以设为 `false`。不要把公司真实端点、密钥或内部请求头提交到仓库。
