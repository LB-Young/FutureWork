# 模型配置说明

从左侧导航栏底部进入 **设置 → 模型服务**，可以添加或修改平台连接、填写 API 密钥、添加或修改模型别名与参数。在 **设置 → 默认模型** 为语言对话、决策、视觉理解、视频理解、图片生成、图片编辑和视频生成分别选择模型并保存。语言对话用于新建好友，视频理解使用抽帧分析，默认跟随视觉理解。现有好友的模型仍在各自的 **配置能力** 中选择。密钥仅保存在本机 `.env`，页面只显示是否已配置，修改时要求明确确认。

页面保存的平台和模型会写入 `~/.FutureWork/models.toml`；语言和决策默认值写入 `~/.FutureWork/app.toml`，媒体默认值写入 `~/.FutureWork/media.toml`。可以直接修改这两个文件，修改后重启 `futurework serve` 生效。网页保存则会立即更新当前服务。密钥单独存于 `~/.FutureWork/.env`，不会写入模型配置文件。

在模型管理页选择已有模型后可以删除。**正在使用的模型不能删除**：页面显示默认模型、小未、好友或媒体能力等占用来源，服务端也会拒绝删除请求。先在相应配置中换用其他模型，再删除原模型。平台下仍有模型时，平台也不能删除；删除平台不会清除 `.env` 中已有的密钥。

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
| 中科云 | `zhongkey_deepseek`、`zhongkey_kimi`、`zhongkey_glm`、`zhongkey_minimax`、`zhongkey_gemini` | `ZHONGKEY_API_KEY` |
| 中科云（Anthropic Messages） | `zhongkey_claude` | `ZHONGKEY_API_KEY` |
| OpenRouter | `openrouter_default` | `OPENROUTER_API_KEY` |
| Ollama | `ollama_local` | 默认不需要 |
| LM Studio | 自动发现后生成别名 | 默认不需要；启用认证时填写 `LM_STUDIO_API_TOKEN` |
| vLLM | `vllm_local` | 默认不需要 |
| 公司 HTTP 代理 | `company_http_local` | `HTTP_PROVIDER_API_KEY`；地址由 `HTTP_PROVIDER_BASE_URL` 提供 |

这些是**可编辑的示例别名**，不是对第三方账号权限或模型可用性的保证。供应商若调整模型名、端点或参数，请修改对应 TOML。可以自行新增符合 OpenAI Chat Completions 协议的平台；`adapter = "openai_chat"` 即可复用现有适配器。公司代理使用上文所述的独立 `http_provider` 格式；其他任意自定义 HTTP 格式仍不支持。请求的超时、重试、温度和默认输出长度由 `~/.FutureWork/app.toml` 的 `[model]` 管理；模型条目还可以单独设置 `temperature`、`max_output_tokens`。图片、视频和视觉模型的当前能力见下文媒体能力说明。

打开网页时，FutureWork 还会查询本机 Ollama 的 `/api/tags` 和 LM Studio 的 `/api/v1/models`，把发现的模型加入模型目录，按平台报告的能力识别决策和视觉模型。打开设置或点击「刷新本地模型」会立即重新扫描。若平台未报告正确类型，可在「模型服务」手动更正。发现的模型以 `Ollama · 模型名` 或 `LM Studio · 模型名` 显示；系统会在 `~/.FutureWork/models.toml` 中追加稳定别名和连接配置，供重启后使用，不覆盖已有模型配置。服务关闭或查询失败时，已配置的模型仍可选。后台自动发现默认间隔为 30 秒；`app.toml` 的 `[model_discovery]` 可调整刷新间隔、超时与回退上下文窗口。LM Studio 默认查询 `http://127.0.0.1:1234`，可在 `.env` 中设置 `LM_STUDIO_BASE_URL` 和可选的 `LM_STUDIO_API_TOKEN`。自动发现的上下文窗口只作初值，请按服务实际设置检查 `context_window`；`supports_tools` 按本地服务报告的能力填写。嵌入模型等不支持对话的模型虽然可能出现于目录中，不能用于 Agent 对话。

删除自动发现的模型或平台后，`models.toml` 的 `[discovery]` 会记录排除项，重启和刷新时不会重新加入。若手工删除自动发现条目但没有设置排除项，运行中的本地服务下次刷新时仍会重新发现它；需要恢复网页删除过的条目，可移除对应的 `excluded_aliases` 或 `excluded_providers` 项并重启。


对话模型默认最多生成 8192 tokens，可在模型设置中单独调整。上下文采用内置模型配置或本地服务报告的上限，接入未提供窗口信息的自定义模型时可填写该模型支持的长度。窗口过小而无法容纳默认输出预算时，FutureWork 使用窗口的一半作为未设定输出上限的回退值，为输入留出空间。已有的模型参数会保留。

## 中科云

在「设置 → 模型服务」选择 `zhongkey`，保存[中科云](https://www.zhongkey.com) 的 API 令牌。在好友的「配置能力」中选择模型，例如 `zhongkey_deepseek`。升级后首次启动会补充中科云平台和未占用的别名，已有同名平台保持原配置。

平台使用 `openai_chat`，地址为 `https://www.zhongkey.com/v1`。添加其他对话模型时，填写令牌有权使用的原始模型 ID。预设按 64,000 token 估算上下文预算，并启用工具调用。请按实际渠道限制调整窗口，若渠道不支持工具调用，请关闭该选项。

同一令牌也可通过 `zhongkey_anthropic` 调用支持 Anthropic Messages 的模型，例如 `zhongkey_claude`。两个连接共享 `ZHONGKEY_API_KEY`，更改密钥会同时影响两者。请先核实令牌分组支持所选模型。

### 中科云图片与视频

在「设置 → 默认模型」中按能力选择预设并保存。升级会保留当前默认模型。

使用 OpenAI 兼容连接时，新增图片生成、编辑和视频模型会按模型类型使用 `/images/generations`、`/images/edits` 和 `/videos`。支持这些接口的服务只需填写连接和模型信息。下表中的 Seedance、HappyWan 和可灵使用独立的异步任务协议 `content_tasks`，在模型的 `extra_body` 中配置站内路径 `endpoint` 和参考图角色 `image_role`。独立分组令牌仅在服务地址与 `key_base_url` 匹配时生效。

| 能力 | 可选预设 | 输入和结果 |
| --- | --- | --- |
| 图片生成 | `zhongkey_gpt_image_2`、GPT Image 2.5 / 2.6 的 Flare 和 Sunburst 版本、`zhongkey_seedream` | 输入提示词，返回图片链接或保存 Base64 图片 |
| 图片编辑 | `zhongkey_image_edit` | 输入提示词和工作区图片路径，使用 OpenAI 兼容的图片编辑接口，需渠道支持 |
| 视频生成 | `zhongkey_seedance_2`、`zhongkey_seedance_2_fast`、`zhongkey_seedance_2_mini`、`zhongkey_seedance_2_5`、`zhongkey_seedance_2_5_flash`、`zhongkey_happywan`、`zhongkey_happywan_prime` | 文生视频，可附一张公网 HTTPS 参考图 |
| 视频生成 | `zhongkey_kling_4_5_preview` | 文生视频，可附一张公网 HTTPS 首帧图 |
| 视频生成 | `zhongkey_wan3` | 按 OpenAI Videos 协议提交文本，返回链接或保存 MP4，需渠道支持 |

视频默认使用平台令牌。若账号按模型分组，在用户目录的 `.env` 中分别填写 `ZHONGKEY_SEEDANCE_API_KEY`、`ZHONGKEY_HAPPYWAN_API_KEY`、`ZHONGKEY_KLING_API_KEY` 或 `ZHONGKEY_WAN3_API_KEY`，重启后对应分组优先使用独立令牌。

[Seedance 和 HappyWan](https://zhongkey.com/docs/video/) 以及[可灵](https://zhongkey.com/docs/video/kling.html) 预设为 5 秒、480p、16:9，按平台规则计费。参考图地址须在生成期间有效。视频任务超时后返回 PENDING 和任务 ID，可在平台查看进度，重复提交可能再次计费。
