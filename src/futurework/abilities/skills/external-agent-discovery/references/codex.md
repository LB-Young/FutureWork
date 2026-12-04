# Codex 接入经验

内置 profile `codex_local` 使用 `codex exec`，把 `{prompt}` 作为非交互任务，并用 `-o {output_file}` 读取最终答复。`--skip-git-repo-check` 允许在非 Git 工作区启动；`-s read-only` 是当前内置配置的沙箱级别；`-C {workdir}` 设工作目录。它们是当前内置配置的选择，接入其他版本前要核对该版本 `codex exec --help`。

Codex 报 `model_not_found` 时，先独立验证该账号当前可用模型；必要时在该 profile 参数中显式加 `-m`，不要猜测默认模型。普通 CLI 模式不会把 Codex 内部审批实时转发给 FutureWork。`CODEX_HOME` 可通过 `.env` 提供，但不应把凭据写入 TOML。
