# 多个本地模型与局域网服务

`models.toml` 的每个 `[providers.<名称>]` 对应一个服务地址，每个 `[models.<别名>]` 对应一个模型。可以同时配置多个本机端口，并让不同好友在各自 TOML 的 `[model] id` 选择不同别名。例如在 `~/.FutureWork/models.toml` 末尾追加：

```toml
[providers.ollama_second]
adapter = "openai_chat"
base_url = "http://127.0.0.1:11435/v1"
allow_no_key = true

[providers.vllm_code]
adapter = "openai_chat"
base_url = "http://127.0.0.1:8011/v1"
allow_no_key = true

[models.ollama_qwen3]
provider = "ollama_second"
remote_id = "qwen3:8b"
context_window = 4096
supports_tools = true

[models.vllm_coder]
provider = "vllm_code"
remote_id = "local-code"
context_window = 32768
supports_tools = true
```

然后给好友甲设置 `[model] id = "ollama_qwen3"`，给好友乙设置 `[model] id = "vllm_coder"`；小未也可以选择其中一个别名。每个模型的 `context_window` 必须按服务实际生效的总窗口填写；上面的数值仅为示例。`supports_tools` 必须与该服务的实际工具调用能力一致；小未若要调用分派、创建等工具，其模型必须支持工具调用。`8011` 只是示例端口，按实际 vLLM 端口填写。修改 `models.toml` 或手写好友 TOML 后重启 FutureWork；在运行中的页面或 API 创建好友时，可以直接选已加载的模型别名。

## 局域网或容器中的推理服务

推理服务运行在另一台局域网机器、容器或 `host.docker.internal` 上时，把 `base_url` 改为客户端实际能访问的地址。非环回地址使用明文 HTTP 必须显式开启 `allow_insecure_http = true`，例如：

```toml
[providers.office_ollama]
adapter = "openai_chat"
base_url = "http://192.168.1.20:11434/v1"
allow_no_key = true
allow_insecure_http = true

[models.office_local]
provider = "office_ollama"
remote_id = "qwen2.5:7b"
context_window = 4096
supports_tools = false
```

这项开关只允许用户明确配置的非加密 HTTP 地址；跨机器传输可能被所在网络观察，能提供 HTTPS 时优先使用 HTTPS。服务绑定在 `0.0.0.0` 时，客户端仍应填写可访问的具体 IP 或主机名。修改后运行 `futurework doctor`，再用 `/v1/models` 检查地址及模型名。

本地示例把 `supports_tools` 设为 `false`，因为不同模型和服务对工具调用的支持不一致。只有在本地服务确实支持 OpenAI 兼容 `tools`/`tool_calls` 请求与响应时，才把它改为 `true`；否则文本对话仍可用，但不会调用内置工具。
