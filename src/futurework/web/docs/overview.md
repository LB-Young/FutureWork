# FutureWork 文档

FutureWork 把个人助理、Agent 好友和协作群聊放在同一个本地工作台。你向小未提问或安排任务；她可查询团队、把任务交给合适的好友或群聊，并在对话中展示进度与结果。你也可以直接与任何好友或群聊对话。

## 从哪里开始

- **第一次使用：**按[安装与初始化](/docs/guide/installation)准备 Python 环境，再跟着[快速开始](/docs/guide/quickstart)完成第一次对话。
- **已经能聊天：**阅读[界面与对话](/docs/guide/interface-api)、[Agent 好友与群聊](/docs/guide/agents-teams)和[任务、工具与审批](/docs/guide/tools-approvals)。
- **要换模型：**从[模型平台与别名](/docs/guide/model-providers)选择云平台，或查看 [Ollama](/docs/guide/ollama)、[vLLM](/docs/guide/vllm) 等本地部署方法。
- **要扩展团队：**查看[Skill、MCP 与 Workflow](/docs/guide/abilities)和[外部 Agent 接入 Cookbook](/docs/guide/external-agent-cookbook)。
- **要调用接口：**先读 [API 接入](/docs/guide/api)，再打开[交互式 API 接口](/docs#api)核对参数。

## 核心概念

| 概念 | 用途 |
| --- | --- |
| 小未 | 个人助理。与普通原生好友使用相同的 Agent 执行循环，额外拥有查询、分派和管理团队的工具。 |
| Agent 好友 | 每个好友有独立职责、配置、私聊与记忆。可使用 FutureWork 原生运行时，也可连接本机或远程的完整 Agent 程序。 |
| 群聊 | 由多个 Agent 好友组成；`swarm` 由成员协作，`controlled` 由小未持续中控。群聊历史和记忆单独保存。 |
| 能力 | 工具、Skill、MCP 与 Workflow 提供执行能力；授权和审批由配置与工具执行层控制。 |
| 用户目录 | `~/.FutureWork/` 存放模型、好友、群聊、扩展与记忆。安装包更新不会覆盖已有自定义配置。 |

## 当前版本的边界

当前版本提供网页、桌面 App、CLI 和无页面 API；内置小未、小T、小V、Skill 管理好友小技、外部 Agent 接入好友小桥、Codex、OpenClaw、Claude Code 和媒体群。外部 CLI 好友能否工作取决于本机是否安装、登录并配置对应程序。部分媒体能力需要额外的模型接口或 FFmpeg。每种模型只在被选用时需要密钥或本地服务。

小未分派出的任务在当前服务进程中执行，可在运行期间终止；服务重启后不会自动续跑旧任务。记忆检索采用关键词匹配，原始消息与模型、工具轨迹按小未、好友或群聊作用域保存。浏览器自动化、BKN、LSP 和生成式视频编辑目前未接入。

项目包版本为 `0.0.1`。这套文档描述当前 `main` 分支的实现；架构方案见[系统设计](https://github.com/LB-Young/FutureWork/blob/main/docs/system-design.md)。
