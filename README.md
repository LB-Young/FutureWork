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

## 查看 Agent 每一步的输入输出

在另一个终端运行 `futurework monitor`，打开 http://127.0.0.1:8767 。使用自定义数据目录时，运行 `futurework --home /path/to/home monitor --port 8767`，保持与主程序的目录一致。

左侧按 Agent、会话或运行 ID 搜索，中间按时间选择步骤，右侧查看输入和输出。检查工具效果时，可以对照工具原始结果、返回给 Agent 的内容和下一轮模型收到的 tool 消息。切换到「原始事件」可查看请求参数、重试详情和错误信息。页面每 2.5 秒刷新，保留当前选择。

监控只读取 memory 下的诊断日志。请保持 context.toml 的 `[trace]` 下 `enabled = true`。更新并重启主程序后，新执行会记录开始、工具请求和最终结果。旧记录可能缺少这些步骤。「未结束」表示尚未记录结束事件，进程中断后也可能保留此状态。外部 Agent 仅显示 FutureWork 收发的内容及审批记录。

服务仅监听本机，无登录验证。展示和复制时会遮盖部分常见密钥，原始日志仍可能包含完整提示词、文件内容和凭证。请勿转发端口，分享前请检查内容。

### 从一条群聊问题追踪到每位成员

同时重启主程序和 Monitor 后，点击「群聊」，选择群名，再选择一条问题。第一步「群聊全程」显示处理顺序和本轮发到群里的消息。点击消息可定位发送步骤。选择「收到的输入」核对成员实际收到的历史，再选择「模型调用」核对提示词、工具和模型响应。「本次输出」与「发送到群聊」分别对应成员返回值和群内落库消息。

中控模式会显示候选成员、每次调度模型的输入输出、指派、停止条件及汇总。自由讨论会显示活跃成员、@ 命中情况、人数上限和实际发言顺序。每次执行使用独立的 query_id，按 sequence 排序。成员的输入可能包含此前的群聊历史。旧版轨迹缺少关联 ID，只能从 Agent 视图查看。
