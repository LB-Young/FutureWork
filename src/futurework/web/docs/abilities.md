# Skill、MCP 与 Workflow

内置能力位于安装包的 `src/futurework/abilities/`，按 `tools/`、`skills/`、`mcp/`、`workflows/`、`friends/`、`teams/` 分类。用户专用能力写在 `~/.FutureWork/abilities/` 的同名子目录；修改配置后重启服务。通用工具的脚本位于 `tools/<名称>/handler.py`；Skill 专属工具的脚本位于对应 Skill 的 `scripts/`，由其 `manifest.toml` 声明入口。

能力拓展工程师可用 `provision_ability` 查询已安装能力，并逐项生成缺失的本地 Tool、MCP 或 Workflow；小未只负责委派和汇总。创建操作始终要求审批；Tool 源码或 MCP 命令会完整展示在审批参数里。新 Tool 的 manifest 声明输入 schema，运行时代码在同目录的 `handler.py`；系统只在好友明确授权后执行，生成的 Tool 默认需要逐次调用审批。MCP 创建时实际连接并列出工具，Workflow 创建时验证步骤和目标好友。Skill 的搜索、安装和创建，以及 MCP 的搜索、安装由能力拓展工程师负责。新增能力会更新当前服务中的可用目录，并持久保存到用户目录，重启后仍可加载。

## Skill

随包提供八个 Skill：`dynamic_plan` 用于复杂任务的分步规划；`skill-finder`、`skill-install`、`skill-creator`、`mcp-finder`、`mcp-install` 由内置好友“能力拓展工程师”使用；`external-agent-discovery`、`external-agent-connect` 由内置好友“Agent 集成工程师”使用。每个 Skill 的执行代码放在自己的 `scripts/` 目录，`manifest.toml` 可以声明任意多个工具入口；好友在 `[extensions].skills` 选择后自动获得该 Skill 声明的工具。停用内置 Skill 只需从好友 TOML 中移除其 ID；用户安装的 Skill 在移除引用后，还可删除其用户目录。不必修改全局工具注册代码。小未接到 Skill 搜索、安装或制作需求时会委派给能力拓展工程师。能力拓展工程师通过 `skill_find` 分别搜索 skills.sh、SkillsMP、ClawHub，返回候选、排序依据和各站失败信息；人工判断适用性与依赖后推荐一个。SkillsMP 可匿名搜索，若触发额度或站点限制，可在 `.env` 中填写 `SKILLSMP_API_KEY`。`skill_install` 和 `skill_create` 需要单次审批，成功后写入 `~/.FutureWork/abilities/skills/<技能ID>/`。安装不会自动启用或执行其中的脚本；已有目录不会被覆盖。你也可以手动在该目录放入 `SKILL.md`；旧版 `~/.FutureWork/skills/<技能ID>/` 仍可读取。

安装 Skill 不会自动授权任何好友。打开小未或原生好友对话框，点“配置能力”，在 Skill、Workflow、MCP 区域勾选并保存；也可以在对应的 `agents/assistant.toml` 或 `abilities/friends/<ID>.toml` 中配置：

```toml
[extensions]
skills = ["技能ID"]
workflows = ["工作流ID"]
mcp = ["服务ID"]
```

`load_skill` 只读取当前好友已启用的 Skill。Skill 提供方法说明，不授予额外文件或网络权限。`dynamic_plan` 指导何时规划、如何验收和修订；若要把计划状态保存到系统，还需给该好友授权 `manage_plan` 工具。

## MCP

能力拓展工程师使用 `mcp_find` 搜索官方 MCP Registry，返回当前支持的 npm stdio 服务、所需环境变量和参数，并比较后推荐。`mcp_install` 需要逐次审批，按 Registry 中的精确包版本生成 `~/.FutureWork/abilities/mcp/<ID>/manifest.toml`，使用本机 `npx` 启动并验证工具列表。缺少必需环境变量时先安装配置并提示在 `.env` 中填写；填写后重启服务再验证连接。连接失败时删除刚创建的配置。安装不会自动给任何好友授权 MCP。当前搜索与安装仅覆盖 npm stdio 包；其它传输方式或手工构建的 MCP 请使用 `provision_ability` 或自行配置。

在 `~/.FutureWork/abilities/mcp/<服务ID>/manifest.toml` 定义服务的 `id`、`enabled`、`command`、`args` 和可选环境变量列表。安装包未来新增并启用的内置 MCP 也会自动出现在配置清单中；内置的 `example_server` 目前是禁用示例，不会显示。好友还必须在 `tools` 中启用 `mcp_list`、`mcp_call`，并在 `[extensions]` 中列出该 MCP 服务。模型先列出工具，再调用服务公开的工具；调用前验证授权与服务清单，默认需单次审批。新增 MCP 授权需要配置审批。当前支持本机 stdio 传输，尚不支持远程 HTTP MCP。

## Workflow

声明式 Workflow 写在 `~/.FutureWork/abilities/workflows/<ID>/workflow.toml`；安装包内启用的 Workflow（当前有 `product_launch`）也会出现在同一配置清单。每个 `agent_task` 步骤包含 `id`、`agent_id`、`prompt` 和 `depends_on`，可以引用 `{{input}}` 和依赖步骤输出。授权给原生好友后，模型可调用 `workflow_run(workflow_id, input)`；只允许运行当前好友配置的 ID，执行前需要审批，不支持工作流递归调用。也可通过 `POST /api/v1/workflows/<ID>/runs` 直接执行，JSON 正文为 `{"input":"用户需求"}`。系统按依赖顺序调用 Agent Runtime，结果逐步保存到 `data/workflows/`；目前不支持任意脚本步骤和并行 DAG。新增 Workflow 授权也需配置审批。

## 定时任务与用户画像

`manage_schedule` 可创建带时区运行时间的任务，或查询已保存计划。默认投递到创建计划时所在的对话：小未私聊、好友私聊或群聊。小未也可以先用 `find_friends_and_teams` 查询准确 ID，再在创建时同时指定 `target_kind`（`assistant`、`agent` 或 `group`）和 `target_id`，把任务直接投给好友或群聊。到点后任务进入该目标的对话及对应 Runtime；群聊沿用自身的 Swarm 或中控模式，不会先绕到小未私聊。给原生好友使用定时工具时需在其配置中授权 `manage_schedule`；创建仍按工具策略审批。旧计划没有目标字段时继续投递小未。服务停止期间不会执行，到下次启动时处理逾期任务。当前重复任务使用固定秒数间隔，尚不支持按时区计算日历日或自动替换提示词中的日期。`~/.FutureWork/user.md` 初始为空，最多 500 字。Agent 可以通过 `update_user_profile` 记录用户明确表达的长期习惯与偏好，所有 Agent 会在运行时读取它。画像字数上限由 `context.toml` 控制。

## 图片与视频

图像工程师可调用图片理解、生成和编辑能力，视频工程师可调用视频生成、抽帧理解与本机 FFmpeg 裁剪。媒体群由两者组成，适合跨图片与视频的任务。模型别名在 `media.toml` 配置；云媒体平台需对应密钥，视频理解和本地编辑需要 FFmpeg、FFprobe。生成的图片与编辑输出可通过本地 artifact 接口预览。当前视频理解基于关键帧，不包含完整音轨；视频编辑只支持本地裁剪和可选缩放。

更多默认路径、工具审批和可用模型见[配置文件索引](/docs/guide/configuration)、[任务、工具与审批](/docs/guide/tools-approvals)及[模型平台与别名](/docs/guide/model-providers)。
