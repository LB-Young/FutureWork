---
name: mcp-install
description: "审批后安装 MCP Registry 中可兼容的 npm stdio 服务，并验证连接。"
user-invocable: true
---

# 安装 MCP

1. 只使用 `mcp_find` 返回的 Registry 候选，核对包名、版本、用途与所需环境变量。
2. 给用户说明将执行的包、必需参数和环境变量，再调用 `mcp_install`；此调用必须审批。
3. 工具会写入 `~/.FutureWork/abilities/mcp/<ID>/manifest.toml`，并尝试启动以验证 MCP 工具列表。连接失败时回滚配置；缺少密钥时记录待配置状态，不填入密钥值。
4. 安装成功后告知用户需要在 `.env` 填写哪些变量，以及需单独为好友授权 MCP ID；不得声称已自动授予好友。
