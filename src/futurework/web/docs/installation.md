# 安装与首次运行

以下步骤以 macOS 的 zsh 和 Miniconda 为例，从新建环境到打开网页。先安装 Miniconda，并克隆仓库、进入项目根目录；如果仓库已经在本机，直接进入现有目录即可：

```bash
git clone git@github.com:LB-Young/FutureWork.git
cd FutureWork
conda create -n futurework python=3.12 pip -y
conda activate futurework
python -m pip install -e .
python -c 'import sys; print(sys.executable)'
futurework init
futurework serve
```

如果 `conda activate` 提示需要初始化 shell，先执行 `conda init zsh`，关闭并重新打开终端，然后从 `conda activate futurework` 继续。`python -c` 应打印 `.../miniconda3/envs/futurework/bin/python`；安装和启动都应在这个环境中进行。以后每次打开新终端，先进入仓库并执行 `conda activate futurework`，再运行 `futurework serve`。升级代码后，在该环境中重新执行 `python -m pip install -e .`；项目采用可编辑安装，通常只需重启服务即可加载代码改动。

`futurework init` 创建用户目录和缺失的初始配置；默认位置是 `~/.FutureWork/`。首次与云模型对话前，在 `~/.FutureWork/.env` 中填写对应密钥；无需把密钥写进仓库。`futurework serve` 默认监听 `127.0.0.1:8000`，浏览器打开 <http://127.0.0.1:8000/>，接口文档在 <http://127.0.0.1:8000/docs>。若要改端口，编辑 `~/.FutureWork/app.toml` 的 `[server] port`，保存后重启；例如设为 `8001`，页面就是 <http://127.0.0.1:8001/>。

另开一个终端，可用以下命令验证服务和配置：

```bash
conda activate futurework
curl http://127.0.0.1:8000/api/v1/health
futurework doctor
```

若已改成 `8001`，把 `curl` 中的端口也改成 `8001`。`futurework doctor` 会检查 TOML 和外部 Agent 的本机 CLI 状态；未安装某个可选外部执行器时会返回非零状态，但这不妨碍已配置好的内置 Agent 和网页运行。它不会连接模型服务，也不能验证模型 ID、账户余额或密钥是否可用。

## 关闭并重新启动服务

如果 `futurework serve` 正在当前终端前台运行，按 `Ctrl+C` 停止；等待出现 `Application shutdown complete` 后，确认已进入 `futurework` Conda 环境，再执行 `futurework serve`。

如果终端已经关闭，或启动时报 `address already in use`，先查看占用端口的进程：

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN
```

确认输出的进程确实是要关闭的 FutureWork 服务后，记下 `PID` 列，用实际数字替换下面示例中的 `12345`，再重新启动：

```bash
kill -TERM 12345
conda activate futurework
futurework serve
```

如果此前用其他端口启动（例如 `8001`），把查询命令里的 `8000` 换成对应端口。不要仅凭端口号关闭不认识的进程；先检查 `COMMAND` 和 `PID`。密钥可填写在下述 `.env` 中，修改后重启服务。

`futurework init` 会生成权限为 `0600` 的 `~/.FutureWork/.env`。初始配置让小未和示例 Agent 使用 DeepSeek，可在该文件中填写：

```dotenv
DEEPSEEK_API_KEY=你的密钥
```

保存后运行 `futurework serve`；Web、App、API 和 CLI 入口都会自动读取所选用户目录的 `.env`。其中预列 DeepSeek、OpenAI、阿里云、Kimi、MiniMax、中科云、OpenRouter、Anthropic、MiMo、智谱、公司 HTTP 代理、无页面 API、Claude Code 和 Codex 等所需变量；用不到的项留空。默认由启动进程里的同名环境变量优先；如果某个外接程序必须使用用户 `.env` 中的值，可在 `~/.FutureWork/environment_policy.toml` 设置 `[precedence] prefer_home_values = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"]` 等变量名。这里仅列名称，密钥值仍只放在 `.env`。密钥不要写入 `models.toml`、Agent TOML 或 Git。只使用下述本地模型时，无需配置 DeepSeek 密钥。

初始化和每次启动只会在 `.env` **末尾追加缺少的变量名**，不会删除或改写已有赋值。安装新 Skill、MCP 或配置新的模型变量后再次运行 `futurework init`；通过 `skill_create` 创建且说明中引用了新变量的 Skill 会立即把变量名追加到 `.env`。网页 **模型管理** 提供单独的密钥修改入口：只有你填写新密钥并明确确认后，才会替换该变量的值；其他变量不会被删除或修改。网页填写的密钥会在 `environment_policy.toml` 中设为优先于启动进程同名变量，保存后立即加载。`.env` 不提交仓库。`FUTUREWORK_HOME` 决定去哪个目录找 `.env`，因此它应在启动命令的环境中或用 `--home` 指定，不能靠 `.env` 自己改变目录。

可以用 `FUTUREWORK_HOME` 指向另一个用户目录，也可以把 `--home` 放在命令前：

```bash
futurework --home /path/to/my-futurework init
futurework --home /path/to/my-futurework doctor
futurework --home /path/to/my-futurework serve
```

首次初始化只复制缺失的默认文件，**不会覆盖已有的 `~/.FutureWork/models.toml`、`app.toml` 或手写 Agent/Team 定义**。更新程序后若想使用新增模型别名，请手工合并示例配置。修改 TOML 后重启服务，使新配置进入下一次运行。
