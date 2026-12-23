# 任务、工具与审批

FutureWork 在 Agent 执行工具前检查身份、会话作用域、工具授权、参数和审批状态。小未管理团队的工具只在她的个人私聊中开放；其他好友不能代替她修改团队身份或取消任务。

## 分派与终止任务

小未通常先用 `find_friends_and_teams` 按任务查找候选，再用 `delegate_task` 指派给固定好友或群聊。分派后，对话会出现带任务 ID 的进度消息，目标会话也会显示小未发出的指令。任务完成后，小未汇报结果。

如果发现任务跑题，在进度卡片点击“终止任务”。服务端把任务和未完成步骤记为 `cancelled`，取消当前正在执行的调用；原历史保留。页面会切回小未，并填入关联原任务 ID 的修复指令前缀，补充要求后发送即可作为新请求处理。也可以让小未使用 `manage_running_tasks` 先列出运行任务，再按准确 ID 取消。已经完成、失败或终止的任务不能重复取消。该能力只针对当前服务进程中正在运行的已分派任务。

## 内置工具

| 工具 | 用途 | 主要约束 |
| --- | --- | --- |
| `calculator` | 基础算术 | 不执行 Python 代码 |
| `read_file`、`find_files`、`search_file_contents` | 读取、查找和搜索本机文件 | 可跨目录读取，限制文件大小和返回量 |
| `write`、`edit` | 写入和精确修改文件 | 授权目录内直接写入，其他位置逐次审批 |
| `fetch_webpage`、`save_webpage_as_markdown` | 获取公共网页并保存内容 | 拒绝本机与私有 IP；保存位置按文件写入规则审批 |
| `search_memory`、`update_user_profile` | 分层检索历史、补充用户画像 | 限于当前授权作用域；画像限制 500 字 |
| `load_skill`、`skill_create` | 读取已启用 Skill、创建新 Skill | 创建需要审批；安装不自动授予权限 |
| `manage_plan`、`manage_schedule` | 动态计划与定时任务 | 定时任务创建需要审批 |
| `find_friends_and_teams`、`delegate_task`、`manage_running_tasks` | 查询团队、分派与终止任务 | 仅小未个人私聊使用 |
| `manage_friend`、`manage_team` | 创建或修改好友、群聊 | 仅小未个人私聊使用，必须审批 |
| `provision_ability` | 列出已安装能力，或生成本地 Tool、MCP、Workflow | 仅能力拓展工程师私聊可用；创建逐项审批，查询免审批 |
| `image_analyze`、`video_analyze`、`generate_or_edit_media`、`video_edit` | 媒体理解、生成与本地视频编辑 | 依赖对应模型或 FFmpeg，生成与编辑可要求审批 |
| `mcp_list`、`mcp_call` | 列出并调用已启用的 MCP 服务工具 | MCP 调用需要授权和审批 |
| `bash` | 在工作区执行命令 | 需明确启用；没有操作系统级沙箱 |

`find_friends_and_teams` 不传参数时列出当前好友和群聊；带 `query`、`target_kind`、`top_k` 时返回相关候选及分数。分数来自本地文本检索，不等于可执行性或权限保证。`manage_plan` 使用 `operation=update` 改计划、`operation=check` 验收步骤；`manage_schedule` 使用 `operation=create` 创建、`operation=list` 查询。创建时可同时传 `target_kind` 与 `target_id` 指定小未、好友或群聊；省略时使用当前对话。跨对话指定目标仅小未私聊可用。触发后直接进入目标对话，群聊按自身模式执行。计划保存在 `~/.FutureWork/data/schedules/<计划ID>.json`，已有计划缺少目标字段时仍投递小未。

## 授权与审批

所有审批均无截止时间。配置变更、工具调用、工具额度追加和外接 Agent 操作会等待用户决定，只有批准后才执行相应操作。等待期间请保持服务运行，重启不能恢复运行中的调用。

好友 TOML 的 `tools` 列表决定能否调用工具。页面为原生好友增加 `write`、`edit`、`bash` 等高风险授权时会生成**配置变更审批**；批准后写回 TOML。模型真正调用工具时，还会依据 `tools.toml [execution] require_approval_for` 触发**单次调用审批**，展示具体参数；拒绝后不会执行。小未创建或修改好友、群聊始终需要审批。

已获得读取工具的好友可以直接读取系统账号可访问的本机文件。相对路径以 `~/.FutureWork/workspace/` 为基准，也支持绝对路径、`~` 和 `../`。读取结果会进入模型上下文和工具记录。

`write`、`edit` 和 `save_webpage_as_markdown` 按解析符号链接后的目标判断。工作区和额外授权目录内直接写入，其他位置必须逐次批准，即使关闭好友的可选审批也一样。批准只对本次操作生效。旧版 `require_approval_for` 中的文件工具按此规则处理。

在 `~/.FutureWork/app.toml` 已有的 `[tool_runtime]` 下添加 `writable_roots = ["~/Documents/MyProject"]` 并重启，可额外授权项目目录。默认为空列表。

`bash` 还需在 `~/.FutureWork/app.toml` 中显式启用：

```toml
[tool_runtime]
allow_shell = true
```

这只控制 FutureWork 是否开放命令工具，不是本机文件或网络沙箱。外接 Agent 的内部工具权限由外接程序自行管理；普通 CLI 不能把内部审批转发到 FutureWork。

## 失败、重试与审计

工具执行层先检查入参，再按权限与审批策略执行 handler，最后校验返回内容。每次调用的入参、输出或错误、审批决定及重试尝试写入当前作用域的 `tool_calls.jsonl`。HTTP `408`、`429`、`5xx`、超时和临时连接错误可能被判为暂时故障；只有配置为可重放的读类工具会自动重试。写文件、命令和定时任务创建不会自动重放，避免副作用重复发生。

参数、审批、输出上限和重试策略分别在 `tools.toml`、`runtime.toml` 和 `app.toml` 中配置。旧工具名在 `futurework init` 时迁移为当前名称；原历史 JSONL 不改写。工具扩展的安装方式见 [Skill、MCP 与 Workflow](/docs/guide/abilities)，执行记录见[记忆与历史](/docs/guide/data-memory)。


## 工具调用额度

每个原生 Agent 的新任务默认有 200 次工具调用额度。同一轮请求的多个工具逐个计数。超过额度还需使用工具时，任务暂停并在待审批列表中请求增加 50 次。批准后原任务继续，每次用完都可以再申请。拒绝后 Agent 根据已有结果汇报。管理员可在 `app.toml` 的 `[tool_runtime]` 中调整 `initial_tool_calls` 与 `additional_tool_calls`。外接 Agent 的内部工具由各自执行器管理。
