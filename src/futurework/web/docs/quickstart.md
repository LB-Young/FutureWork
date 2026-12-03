# 快速开始

本页从新建 Conda 环境到打开网页，使用默认的 DeepSeek 文本模型。需要本地模型时，完成安装后转到 [Ollama](./ollama) 或 [vLLM](./vllm) 页面。

## 1. 安装

```bash
git clone git@github.com:LB-Young/FutureWork.git
cd FutureWork
conda create -n futurework python=3.12 pip -y
conda activate futurework
python -m pip install -e .
futurework init
```

`futurework init` 在 `~/.FutureWork/` 创建配置、工作区和记忆目录，不覆盖已有自定义配置。完整说明见 [安装与初始化](./installation)。

## 2. 配置默认模型

编辑 `~/.FutureWork/.env`，给 `DEEPSEEK_API_KEY` 赋值。密钥留在本机，不要写入仓库或 Agent TOML。默认的小未与内置原生 Agent 使用 `default_fast` 别名，实际请求 `deepseek-flash`。如果要用其他平台，在 [模型平台与别名](./model-providers) 中配置 Provider 和模型别名，再在好友 TOML 中选择该别名。

## 3. 启动并对话

```bash
futurework serve
```

打开 <http://127.0.0.1:8000/>。先给小未发“你好”，确认模型调用成功；再发“列出目前的 Agent 好友和群聊”，她会查询当前团队。你也可以直接点击左侧好友或群聊，进入各自独立的对话。

需要分派任务时，明确目标和完成标准，例如“请找合适的好友检查这个项目的目录结构，先告诉我分给了谁，再汇报结果”。小未应先查询团队，再决定是否使用 `delegate_task`。实际分派需要目标 Agent 已配置可用的模型或外部执行器；Codex、Claude Code、OpenClaw 等外接好友还需要对应程序在本机可用。

## 4. 查看结果与处理问题

小未的分派进度消息带任务入口。点击“查看任务分派”核对状态；运行中可点击“终止任务”，再填写修复指令。工具需要审批时，切到右侧“待我审批”查看具体操作和参数。[界面与对话](./interface-api)、[任务、工具与审批](./tools-approvals)分别说明完整交互。

如启动后提示模型密钥、连接或工具错误，先阅读 [常见问题与排错](./troubleshooting)。
