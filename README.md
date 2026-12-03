# FutureWork

FutureWork 是运行在本机的 Agent 团队。你可以与个人助理「小未」对话，让她把任务交给 Agent 好友或群聊；也可以直接与好友、群聊交流。项目提供网页、桌面 App、CLI 和 API 入口，支持多个云平台与本地模型。

## 快速开始

需要 Python 3.12。以下示例使用 Conda 和默认的 DeepSeek 模型：

```bash
git clone git@github.com:LB-Young/FutureWork.git
cd FutureWork
conda create -n futurework python=3.12 pip -y
conda activate futurework
python -m pip install -e .
futurework init
```

在 `~/.FutureWork/.env` 中填写 `DEEPSEEK_API_KEY`，然后启动：

```bash
futurework serve
```

打开 [聊天页面](http://127.0.0.1:8000/)与小未对话。使用 Ollama、vLLM 或其他平台时，按文档配置对应模型，无需填写 DeepSeek 密钥。

## 文档

[使用手册与 API 接口](http://127.0.0.1:8000/docs)按入门、使用指南、模型接入、扩展集成和配置排错分章。安装、服务重启、外部 Agent 接入等完整步骤都在手册中；服务未启动时也可阅读[文档首页](src/futurework/web/docs/overview.md)。
