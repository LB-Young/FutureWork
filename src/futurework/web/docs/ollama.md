# Ollama 本地模型

启动 Ollama 后刷新 FutureWork 页面，程序会自动读取 `/api/tags` 中的全部已安装模型，并在好友模型下拉框以 `Ollama · 模型名` 展示。发现的模型会追加到 `~/.FutureWork/models.toml`，已有配置不会被覆盖。以下手工配置仍适用于自定义端口、上下文窗口或工具能力。

先安装 Ollama，然后在终端准备模型和服务。若 Ollama 已作为系统服务运行，无需再次执行 `ollama serve`。

```bash
ollama pull qwen2.5:7b
ollama serve
```

在另一个终端确认兼容接口可以访问：

```bash
curl http://127.0.0.1:11434/v1/models
```

新用户目录已经包含以下配置；如果是旧用户目录，把相应表加入 `~/.FutureWork/models.toml`，或按实际端口、模型名修改已有表：

```toml
[providers.ollama]
adapter = "openai_chat"
base_url = "http://127.0.0.1:11434/v1"
allow_no_key = true
allow_insecure_http = false

[models.ollama_local]
provider = "ollama"
remote_id = "qwen2.5:7b"
supports_tools = false
context_window = 4096
```

`remote_id` 必须是 Ollama 中实际存在的模型名；可以运行 `ollama list` 核对。上面的初始示例关闭了工具调用，因此选用它的小未只能聊天，不能调用 `delegate_task` 等工具。若要让小未协调团队，应选用本机已安装且支持工具调用的模型，并在 `~/.FutureWork/models.toml` 中调整该别名。例如已安装 `qwen3:8b` 时：

```toml
[models.ollama_local]
provider = "ollama"
remote_id = "qwen3:8b"
supports_tools = true
context_window = 40960
```

`context_window` 应填写该模型在当前服务中**实际可用的输入与输出总窗口**，单位为 Token。Ollama 的模型理论最大长度不等于实际 `num_ctx`；例如 `qwen3:0.6b` 如果按默认 4096 Token 运行，就先设置 `context_window = 4096`。提高 Ollama 的 `num_ctx` 并确认服务确实生效后，才相应调大该值。vLLM 同样按启动时生效的模型窗口填写。每个模型别名可独立配置，所以不同好友可分别使用不同的 Ollama、vLLM 实例与窗口。小模型若连系统提示词、工具定义和最近消息都容纳不了，压缩无法解决，需要缩短提示词或换更大窗口的模型。

`qwen3:0.6b` 等小模型可能能回答短问题，却无法稳定处理小未较长的人物介绍、群聊信息和工具说明，表现为重复问候或忽略当前问题。`supports_tools` 只有在所选模型实际支持 Ollama 工具调用时才能设为 `true`。接着把 `~/.FutureWork/agents/assistant.toml` 中的 `[model] id` 改为 `ollama_local`，让小未的聊天、任务分派工具调用和群中控也使用本地模型：

```toml
[model]
id = "ollama_local"
```

如果希望**新建 Agent 的默认模型**是 Ollama，把 `~/.FutureWork/app.toml` 中的 `[model] default_model` 改为 `ollama_local`。已有好友不会跟着改变；请逐个修改 `~/.FutureWork/abilities/friends/<好友ID>.toml` 的 `[model] id`，或者在页面为好友改模型。检查配置并重启：

```bash
futurework doctor
futurework serve
```

小未和所有会参与的好友都选用本地别名后，正常对话不需要 `DEEPSEEK_API_KEY`。本地模型本身仍需有足够资源运行，并能按 OpenAI Chat Completions 格式返回文本。
