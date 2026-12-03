# vLLM 本地模型

安装与模型下载由 vLLM 自身负责。以下示例把 vLLM 放在 `8001` 端口，避开 FutureWork 默认的 `8000` 端口：

```bash
vllm serve Qwen/Qwen2.5-7B-Instruct --host 127.0.0.1 --port 8001
curl http://127.0.0.1:8001/v1/models
```

新用户目录中的对应配置为：

```toml
[providers.vllm]
adapter = "openai_chat"
base_url = "http://127.0.0.1:8001/v1"
allow_no_key = true
allow_insecure_http = false

[models.vllm_local]
provider = "vllm"
remote_id = "Qwen/Qwen2.5-7B-Instruct"
context_window = 32768
supports_tools = false
```

将小未、已有好友或新建 Agent 的模型别名按上一节的方法改为 `vllm_local`。`context_window` 必须按 vLLM 实际启动时生效的总窗口调整，不能直接照搬示例值。如果 vLLM 使用了 `--served-model-name`，`remote_id` 要与其公开的名称一致。若推理服务要求 Bearer 密钥，在 Provider 表中填写 `api_key_env = "你的环境变量名"`，并把 `allow_no_key` 设为 `false`；密钥仍由环境变量提供。
