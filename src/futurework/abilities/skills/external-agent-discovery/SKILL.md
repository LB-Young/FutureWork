---
name: external-agent-discovery
description: "用户要把本机或 HTTP 外部 Agent 接入为好友、检查已有外接 Agent 配置或排查接入问题时使用。"
user-invocable: true
---

# 调查外部 Agent 接入

用户提供本机目录时，先用 `find_files` 列出该路径的入口文件，用 `read_file` 查看 README、项目清单和启动脚本，必要时用 `search_file_contents` 核对调用协议。只读取接入所需信息，避免读取密钥。

1. 调用 `inspect_agent_connection` 查看现有 profile、好友、可执行文件位置和对应接入经验。`topic` 可选 `general`、`codex`、`claude_code`、`openclaw`；这几个只是经验示例，其他 Agent 同样按协议判断。
2. 确认目标程序是完整 Agent，能非交互接收一次任务；弄清 CLI / process / HTTP 接口、参数、结果来源、JSON 字段、工作目录、超时及环境变量。不要猜测产品专属参数。
3. 普通 CLI 的内部审批不能自动显示在 FutureWork；要回传审批，目标程序或桥接器必须实现可暂停的 `process` JSONL 协议。外接程序仍自行管理模型、内部工具和 Skill。
4. 检查本机命令是否可解析。已有好友需要健康检查时可调用需审批的 `check_agent_connection(agent_id)`；它会运行配置好的健康命令或 HTTP health 请求，但成功不等于真实任务可运行。缺少实际调用协议时先请用户提供目标程序的帮助输出或接口说明。
5. 给用户解释拟采用的配置和需要验证的具体命令。接入步骤请使用 `external-agent-connect` Skill；不可声称仅检查可执行路径就已完成接入。
