# Skill、MCP 与 Workflow

内置能力位于安装包的 `src/futurework/abilities/`，按 `tools/`、`skills/`、`mcp/`、`workflows/`、`friends/`、`teams/` 分类。用户专用能力写在 `~/.FutureWork/abilities/` 的同名子目录；修改配置后重启服务。工具的真实执行脚本位于各工具目录的 `handler.py`，不是只靠 manifest 配置。

## Skill

随包提供两个 Skill：`skill-creator` 用于创建和审查技能，`dynamic_plan` 用于复杂任务的分步规划、逐步验收和中途修订。新初始化的小未默认启用这两个 Skill；已有用户目录的配置不会被覆盖，可在“配置能力”中自行启用 `dynamic_plan`。小未可以在用户请求创建技能时调用 `skill_create`，审批通过后写入 `~/.FutureWork/abilities/skills/<技能ID>/`。你也可以手动在该目录放入 `SKILL.md`；旧版 `~/.FutureWork/skills/<技能ID>/` 仍可读取。

安装 Skill 不会自动授权任何好友。打开小未或原生好友对话框，点“配置能力”，在 Skill、Workflow、MCP 区域勾选并保存；也可以在对应的 `agents/assistant.toml` 或 `abilities/friends/<ID>.toml` 中配置：

```toml
[extensions]
skills = ["技能ID"]
workflows = ["工作流ID"]
mcp = ["服务ID"]
```

`load_skill` 只读取当前好友已启用的 Skill。Skill 提供方法说明，不授予额外文件或网络权限。`dynamic_plan` 指导何时规划、如何验收和修订；若要把计划状态保存到系统，还需给该好友授权 `manage_plan` 工具。

## MCP

在 `~/.FutureWork/abilities/mcp/<服务ID>/manifest.toml` 定义服务的 `id`、`enabled`、`command`、`args` 和可选环境变量列表。安装包未来新增并启用的内置 MCP 也会自动出现在配置清单中；内置的 `example_server` 目前是禁用示例，不会显示。好友还必须在 `tools` 中启用 `mcp_list`、`mcp_call`，并在 `[extensions]` 中列出该 MCP 服务。模型先列出工具，再调用服务公开的工具；调用前验证授权与服务清单，默认需单次审批。新增 MCP 授权需要配置审批。当前支持本机 stdio 传输，尚不支持远程 HTTP MCP。

## Workflow

声明式 Workflow 写在 `~/.FutureWork/abilities/workflows/<ID>/workflow.toml`；安装包内启用的 Workflow（当前有 `product_launch`）也会出现在同一配置清单。每个 `agent_task` 步骤包含 `id`、`agent_id`、`prompt` 和 `depends_on`，可以引用 `{{input}}` 和依赖步骤输出。授权给原生好友后，模型可调用 `workflow_run(workflow_id, input)`；只允许运行当前好友配置的 ID，执行前需要审批，不支持工作流递归调用。也可通过 `POST /api/v1/workflows/<ID>/runs` 直接执行，JSON 正文为 `{"input":"用户需求"}`。系统按依赖顺序调用 Agent Runtime，结果逐步保存到 `data/workflows/`；目前不支持任意脚本步骤和并行 DAG。新增 Workflow 授权也需配置审批。

## 定时任务与用户画像

`manage_schedule` 可创建带时区运行时间的任务，或查询已保存计划；服务停止期间不会执行，到下次启动时处理逾期任务。`~/.FutureWork/user.md` 初始为空，最多 500 字。Agent 可以通过 `update_user_profile` 记录用户明确表达的长期习惯与偏好，所有 Agent 会在运行时读取它。画像字数上限由 `context.toml` 控制。

## 图片与视频

小T可调用图片理解、生成和编辑能力，小V可调用视频生成、抽帧理解与本机 FFmpeg 裁剪。媒体群由两者组成，适合跨图片与视频的任务。模型别名在 `media.toml` 配置；云媒体平台需对应密钥，视频理解和本地编辑需要 FFmpeg、FFprobe。生成的图片与编辑输出可通过本地 artifact 接口预览。当前视频理解基于关键帧，不包含完整音轨；视频编辑只支持本地裁剪和可选缩放。

更多默认路径、工具审批和可用模型见[配置文件索引](/docs/guide/configuration)、[任务、工具与审批](/docs/guide/tools-approvals)及[模型平台与别名](/docs/guide/model-providers)。
