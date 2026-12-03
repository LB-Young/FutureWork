# 模型配置说明

`~/.FutureWork/models.toml` 把**平台连接**和**模型别名**分开。`[providers.<名称>]` 指定协议适配器、接口地址、密钥环境变量；`[models.<别名>]` 指定平台、平台原生模型 ID 和工具能力。Agent 只引用模型别名。`openai_chat` 在 `base_url` 后接 `/chat/completions`，`anthropic_messages` 使用 Messages 协议，`http_provider` 则直接请求完整的 `base_url`。

| 平台或示例 | 默认别名 | 密钥环境变量 |
| --- | --- | --- |
| DeepSeek | `default_fast`（默认别名，请求模型名为 `deepseek-flash`）、`deepseek_flash`（同一模型的显式别名） | `DEEPSEEK_API_KEY` |
| Kimi | `kimi_k3` | `MOONSHOT_API_KEY` |
| MiniMax | `minimax_m3` | `MINIMAX_API_KEY` |
| 小米 MiMo | `mimo_default` | `MIMO_API_KEY` |
| OpenAI GPT | `gpt_default` | `OPENAI_API_KEY` |
| Claude | `claude_default` | `ANTHROPIC_API_KEY` |
| 阿里云千问 | `aliyun_qwen_plus` | `DASHSCOPE_API_KEY` |
| 智谱 | `zhipu_glm` | `ZHIPU_API_KEY` |
| OpenRouter | `openrouter_default` | `OPENROUTER_API_KEY` |
| Ollama | `ollama_local` | 默认不需要 |
| vLLM | `vllm_local` | 默认不需要 |
| 公司 HTTP 代理 | `company_http_local` | `HTTP_PROVIDER_API_KEY`；地址由 `HTTP_PROVIDER_BASE_URL` 提供 |

这些是**可编辑的示例别名**，不是对第三方账号权限或模型可用性的保证。供应商若调整模型名、端点或参数，请修改对应 TOML。可以自行新增符合 OpenAI Chat Completions 协议的平台；`adapter = "openai_chat"` 即可复用现有适配器。公司代理使用上文所述的独立 `http_provider` 格式；其他任意自定义 HTTP 格式仍不支持。请求的超时、重试、温度和默认输出长度由 `~/.FutureWork/app.toml` 的 `[model]` 管理；模型条目还可以单独设置 `temperature`、`max_output_tokens`。图片、视频和视觉模型的当前能力见下文媒体能力说明。
