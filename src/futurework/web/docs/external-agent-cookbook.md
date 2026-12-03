# 外部 Agent 接入 FutureWork：配置手册

这份手册适用于已经独立运行、自己管理模型、工具和 Skill 的 Agent 程序。接入后，它会作为 FutureWork 的一个好友出现：用户可以私聊它，小未可以向它分派任务，也可以把它加入群聊。接入一个新的 CLI 或兼容现有协议的 Agent，通常只需在 `~/.FutureWork/abilities/friends/` 写好友 TOML、在 `~/.FutureWork/agent_backends.toml` 写执行器 profile，无需修改 FutureWork 的 Python 代码。

以下示例中的 `sample_agent`、命令和路径都是占位值。先核对目标程序的实际命令行或服务协议，再替换示例。OpenCode、Hermes Agent 等均按同一方法判断和配置，不需要各自的专属 FutureWork 执行器。

## 1. 先选择接入协议

| 目标程序提供的接口 | `execution.kind` | 适用情况 | FutureWork 内审批 |
| --- | --- | --- | --- |
| 一次性命令，结果写到标准输出或指定文件 | `cli` | 已安装的完整 Agent CLI | 该 CLI 的内部审批不能转发；由它自身管理权限 |
| 可按 FutureWork JSONL 协议读写标准输入输出的进程 | `process` | 自写 Agent，或为现有 Agent 编写的桥接进程 | 设置 `approval_protocol = "jsonl-v1"` 后可展示并回传审批 |
| 接受 FutureWork Agent v1 JSON 的 HTTP 服务 | `http` | 本机或远程 Agent 服务 | 当前 HTTP 协议不支持执行中的审批回传 |

`cli` 适合先把现有 Agent 接进来；需要 FutureWork 承接逐项审批时，接入程序必须能暂停操作、发出审批请求、等待决定，然后继续或取消。单次命令执行结束后才返回文本的 CLI，不具备这个交互能力。把 `approval = true` 写入好友配置，无法替代真实的审批协议。

## 2. 准备目标程序

先在**启动 FutureWork 的同一用户和终端环境**中确认程序可执行：

```bash
command -v <agent命令>
<agent命令> --help
```

确认四件事：

1. 它能否以非交互方式接收一次任务；对应的子命令和参数是什么。
2. 它把最终答复写到标准输出、JSON 字段，还是某个输出文件。
3. 它是否能接收工作目录、超时或会话 ID；不能接收的字段不要放进命令参数。
4. 它需要哪些环境变量；模型账户和内部工具权限先在该程序自身配置好。

运行 `futurework init` 后，确认 `~/.FutureWork/abilities/friends/`、`~/.FutureWork/agent_backends.toml` 和 `~/.FutureWork/workspace/` 已存在。`~/.FutureWork/agents/` 只放小未的 `assistant.toml` 与 `assistant.md`，不放其他好友。可通过 `futurework --home /另一个目录 init` 使用独立的测试用户目录。`workdir` 必须是**已存在**的目录；路径建议使用绝对路径。

## 3. 创建好友 TOML

新建 `~/.FutureWork/abilities/friends/sample_agent.toml`：

```toml
schema_version = 1
id = "sample_agent"
name = "示例 Agent"
role = "分析和处理指定领域的任务"
kind = "friend"
status = "active"
tools = []

[capabilities]
"domain.analysis" = 0.9

[execution]
kind = "cli"
profile = "sample_local"
```

`id` 必须与文件名（不含 `.toml`）相同，且不能与已有好友或群聊 ID 重复。`name` 是界面显示名；`role` 和 `[capabilities]` 用来说明它适合接什么任务。能力分值必须大于 0 且不超过 1。`[execution].profile` 必须指向下一步定义的同名 profile。`kind = "friend"` 表示好友身份，`[execution].kind` 才是执行协议，两者含义不同。

外接 Agent 的模型、工具和 Skill 由目标程序自身管理。这里的 `tools = []` 不会关闭目标程序的内置工具；也不需要给它配置 FutureWork 模型别名。FutureWork 会把当前私聊或群聊作用域的有限历史传给外接 Agent，不会自动混入其他好友的对话。

## 4. 配置一次性 CLI

在 `~/.FutureWork/agent_backends.toml` 末尾新增 profile。下面仅演示**参数与纯文本标准输出**的形式；`run` 不是统一命令，必须按目标程序的帮助信息替换：

```toml
[profiles.sample_local]
executable = "/绝对路径/agent-program"
arguments = ["run", "{prompt}"]
workdir = "/绝对路径/已有工作目录"
health_arguments = ["--version"]
response_format = "text"
timeout_seconds = 300
environment = ["PATH", "HOME", "LANG", "TMPDIR"]
```

FutureWork 用 `subprocess` 直接执行 `executable` 和 `arguments` 数组，**不会经过 shell**。不要在参数里写 `$(...)`、`~`、管道或 shell 重定向，并期待它们被展开。使用绝对可执行文件路径最稳妥。参数数组的每一项都是独立的 argv 元素；例如 `"--message", "{prompt}"` 是两项。

### 可用参数占位符

| 占位符 | 传入内容 |
| --- | --- |
| `{prompt}` | 好友名称、职责、当前作用域历史和本次请求组成的完整文本；多数一次性 CLI 使用它 |
| `{message}` | 本次任务原文；仅当外接 Agent 自己管理上下文时使用 |
| `{scope_id}` | 当前私聊或群聊的 ID |
| `{session_id}` | 按好友及会话作用域稳定生成的 UUID；仅当目标 CLI 支持指定已有会话时传入 |
| `{workdir}` | profile 的实际工作目录 |
| `{timeout_seconds}` | profile 的执行超时秒数 |
| `{output_file}` | FutureWork 为本次调用创建的临时结果文件路径 |

`{session_id}` 只是一个稳定值。目标程序如果不能用它创建或恢复会话，就不要将它传给 CLI；此时可以用 `{prompt}` 提供 FutureWork 已保存的有限历史。不要假定不同 Agent 程序的 `--session`、`--resume` 含义相同。

### 结果在 JSON 中

如果标准输出是单个 JSON 文档，例如 `{"result":{"text":"完成"},"error":false}`，配置：

```toml
response_format = "json"
response_path = "result.text"
failure_path = "error"
failure_values = [true]
```

`response_path` 用点分字段逐层取值，最终必须得到非空字符串。若主字段可能缺失或为空，可以用 `response_fallback_path` 指定后备字段。若主字段是对象数组，可用 `response_item_path = "text"` 逐项取字符串并以换行拼接。`failure_path` 的值匹配 `failure_values` 时，本次执行会报告失败。配置成 JSON 时，标准输出必须是一个完整 JSON 文档；混杂日志或多条 JSONL 事件的输出不能直接用这个解析方式。

### 结果写到文件

如果目标 CLI 支持指定结果文件，把 `{output_file}` 作为其参数，并配置：

```toml
arguments = ["run", "--output", "{output_file}", "{prompt}"]
response_source = "file"
response_format = "text"
```

这个临时文件由 FutureWork 创建和读取；目标程序必须确实写入它。Codex 的内置 profile 就采用这种形式。`response_source` 默认为 `stdout`。

### 环境与限额

`environment` 是传给子进程的**环境变量名白名单**，不是赋值表。把目标 Agent 所需的变量名加进去，值由启动 FutureWork 的进程环境或 `~/.FutureWork/.env` 提供；不要把密钥写进 TOML。需要把可执行文件所在目录加到子进程 PATH 时，可设置 `executable_dir_in_path = true`，或者设置 `node_bin = "/绝对路径/bin目录"`。`health_arguments` 默认是 `["--version"]`，只用于健康检查，不代表一次真实任务能成功。

可以在 `[profiles.sample_local]` 调整 `timeout_seconds`、`health_timeout_seconds`、`history_messages`、`max_input_chars`、`max_output_bytes`、`max_answer_chars`。未写时继承 `[defaults]`；结果过长会按上限截取或报错。对于耗时 Agent，先明确提高 `timeout_seconds`，不要让目标程序无限运行。

## 5. 其他接入协议

### `process`：自写 Agent 或桥接进程

把好友 TOML 的 `[execution] kind` 改为 `"process"`，profile 至少设置 `executable` 和 `arguments`。FutureWork 向进程标准输入写入一行 JSON：

```json
{"protocol":"futurework-agent-v1","agent_id":"sample_agent","scope":{"type":"agent","id":"sample_agent"},"message":"本次任务","history":[]}
```

进程处理完后，从标准输出写一行 `{"text":"最终答复"}`。这里的 `history` 是当前作用域的有限消息列表；进程需要自行实现执行逻辑。若要让 FutureWork 展示并回传审批，在 profile 加 `approval_protocol = "jsonl-v1"`。进程遇到待审批操作时输出一行：

```json
{"type":"approval_request","id":"operation-1","description":"将要修改某文件","operation":"write","details":{"path":"目标路径"}}
```

然后读取 FutureWork 写回标准输入的一行决定：

```json
{"type":"approval_decision","id":"operation-1","decision":"approve"}
```

`decision` 也可能是 `reject`。进程必须在收到 `approve` 后才执行对应操作；拒绝或超时需要停止该操作。最后仍要输出 `{"text":"最终答复"}`。不设置 `approval_protocol` 的普通进程没有审批回传能力。

### `http`：现有 Agent 服务

把好友的 `[execution] kind` 改为 `"http"`，profile 设置 `endpoint = "http://127.0.0.1:端口/agent"` 或 HTTPS 地址。服务接收与上面相同的 FutureWork Agent v1 JSON，并返回 `{"text":"最终答复"}`。明文 HTTP 仅允许本机环回地址；远程服务必须使用 HTTPS。需要 Bearer 鉴权时，profile 设置 `auth_env = "AGENT_API_KEY"`，再在启动环境或 `~/.FutureWork/.env` 中提供该变量。健康检查向 endpoint 的 `/health` 子路径发 GET 请求；当前 HTTP 协议不提供运行中的审批交互。

## 6. 验证接入

保存两份 TOML 后**重启 FutureWork**，再按以下顺序检查：

```bash
futurework init
futurework doctor
futurework chat --conversation sample_agent --message "请用一句话介绍你的能力"
```

`doctor` 会检查全部外接好友；任一可选外接程序缺失都可能使整个命令返回非零。服务已运行时，也可以针对目标好友请求：

```bash
curl http://127.0.0.1:8000/api/v1/agents/sample_agent/health
```

健康检查通过后，再发送真实聊天请求；健康检查只验证程序或接口可达，不验证模型账号、工具或最终答复。确认左侧出现新好友、其对话显示用户消息和答复，再让小未给它分派一个小任务。若要放入群聊，在 `~/.FutureWork/abilities/teams/<群ID>.toml` 的 `members` 数组中加入好友 ID，并重启服务。群成员执行仍由群聊 runtime 调用同一个外接执行器。

## 7. 常见失败与排查

| 现象 | 检查位置 |
| --- | --- |
| 启动时报未知 profile 或好友 ID | `abilities/friends/<id>.toml` 的文件名、`id`、`[execution].profile` 与 `agent_backends.toml` 的 `[profiles.<名字>]` 是否一致 |
| `doctor` 报可执行文件不可用 | `executable` 的绝对路径、执行权限、启动 FutureWork 时的 PATH |
| 健康检查成功，但对话失败 | 直接运行目标 CLI 的一次性任务；检查模型账号、`arguments`、`workdir` 和 `environment` |
| Codex 返回 `model_not_found` | 在 `codex_local.arguments` 的 `exec` 后加 `"-m", "已验证可用的模型ID"`，避免继承当前不可用的全局模型 |
| Claude Code 返回 402 | 检查 Claude Code 所用模型接口的余额或账单；此错误来自外部程序账户 |
| OpenClaw 报离线状态目录占用 | Gateway 运行时去掉 `openclaw_local.arguments` 中的 `--local`，让请求走 Gateway |
| JSON 解析失败或回复为空 | 检查真实标准输出是否为单个 JSON，以及 `response_path`、`response_item_path`、`response_fallback_path` |
| 未找到结果文件 | `response_source = "file"` 时是否把 `{output_file}` 传给目标 CLI，目标程序是否真的写入 |
| 超时或结果过长 | 调整 `timeout_seconds`、`max_output_bytes`、`max_answer_chars`，并检查目标程序是否卡在自身交互或审批提示 |
| 审批没有出现在 FutureWork | 普通 `cli` 和 `http` 不转发内部审批；使用支持 `approval_protocol = "jsonl-v1"` 的进程桥接 |

外接调用的请求、输出和错误会写入该好友作用域的 `~/.FutureWork/memory/agents/<id>/external_calls.jsonl`；群聊内的调用写入相应群聊作用域。聊天消息另在会话历史中保存。排查时先看对应作用域，不要只看网页最终答复。修改 TOML 后必须重启服务，旧进程不会自动重新加载 profile。

## 8. 最小接入清单

1. 目标程序本身能完成一次任务，并确定其输入和输出形式。
2. `abilities/friends/<id>.toml` 声明好友身份、职责、能力和 `[execution]`。
3. `agent_backends.toml` 声明同名 profile 的实际命令或服务协议。
4. 重启 FutureWork，运行健康检查与真实的一轮聊天。
5. 需要审批回传时，使用支持等待决定的 `process` JSONL 协议；普通 CLI 的内部权限仍在目标程序自身配置。
