# 开发、测试与常见问题

在仓库根目录安装测试依赖并运行测试：

```bash
python -m pip install -e '.[test]'
python -m pytest -q
```

测试使用临时用户目录和模拟 HTTP 响应，不需要真实云平台密钥，也不会自动下载 Ollama/vLLM 模型。要预览早期静态设计原型，可在仓库根目录运行 `python -m http.server 4173`，然后打开 <http://127.0.0.1:4173/frontend/>。

**启动后提示缺少 `DEEPSEEK_API_KEY`：** 检查小未的 `agents/assistant.toml` 和正在参与回复的好友 TOML 是否仍引用 `default_fast`。只改 `app.toml` 的默认模型仅影响之后创建且未显式指定模型的 Agent。

**本地模型连接失败：** 先用 `curl <base_url>/models` 检查本地服务；核对端口、模型实际名称和服务绑定地址。FutureWork 默认使用 `8000`，示例 vLLM 使用 `8001`。局域网 HTTP 需要 `allow_insecure_http = true`。

**模型返回 404 或参数错误：** 检查 `remote_id` 是否与服务公开的模型名相同，以及服务是否提供 OpenAI 兼容的 `/v1/chat/completions`。默认本地示例关闭工具调用；如果本地模型不支持工具协议，不要把 `supports_tools` 改为 `true`。

**改了 TOML 却没有生效：** 当前配置在服务启动时读取；运行 `futurework doctor` 检查，再重启 `futurework serve`。用户目录现有文件不会因升级自动覆盖。

**工具没有执行：** 检查 Agent TOML 的 `tools` 列表、模型的 `supports_tools` 和本地模型是否真的支持工具调用。`load_skill` 还要求对应 Skill 已在该 Agent 的 `[extensions]` 启用；`bash` 额外要求 `allow_shell = true`。旧用户目录若仍在 `app.toml` 里保存中文占位工具名，页面会自动过滤这些未实现的名称。
