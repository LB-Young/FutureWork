# FutureWork

FutureWork 是本地运行的 Agent 团队应用。你与个人助理「小未」聊天，小未可把任务交给 Agent 好友或群聊。网页、桌面 App、CLI 和 API 使用同一套执行与记忆逻辑。

当前版本：`0.0.1`。完整的[使用手册](src/futurework/web/manual.md)、[外部 Agent 接入指南](docs/external-agent-cookbook.md)和交互式 API 接口说明，都可以在服务启动后打开 **<http://127.0.0.1:8000/docs>** 查看。

## 安装与启动

以 macOS、Miniconda 为例：

```bash
git clone git@github.com:LB-Young/FutureWork.git
cd FutureWork
conda create -n futurework python=3.12 pip -y
conda activate futurework
python -m pip install -e .
futurework init
```

首次初始化会创建 `~/.FutureWork/`。如使用默认 DeepSeek 模型，在 `~/.FutureWork/.env` 中填写 `DEEPSEEK_API_KEY`；使用本地 Ollama 或 vLLM 时，按照[手册中的本地模型章节](src/futurework/web/manual.md#完全使用本地模型)修改 `models.toml` 和 Agent 配置。

```bash
futurework serve
```

打开 <http://127.0.0.1:8000/> 使用网页；打开 <http://127.0.0.1:8000/docs> 阅读手册或试用 API。其他入口、模型平台、工具权限、审批、记忆和外部 Agent 配置见使用手册。

## 关闭与重启

服务在当前终端运行时，按 `Ctrl+C`，随后重新执行 `futurework serve`。若终端已关闭且端口仍被占用，先确认进程，再停止它：

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN
kill -TERM 12345  # 将 12345 换成确认属于 FutureWork 的 PID
futurework serve
```

先确认进程确实属于 FutureWork，再把示例中的 `12345` 换成实际 PID。修改 `~/.FutureWork/` 中的 TOML 或 `.env` 后也需要重启服务。

## 开发与文档

```bash
python -m pip install -e '.[test]'
python -m pytest -q
```

[系统设计](docs/system-design.md)和[工程目录设计](docs/project-structure.md)记录架构方案；实际使用能力以运行中的手册、接口和代码为准。API 请求与响应可在 `/docs` 的「API 接口」页查看。
