---
name: mcp-finder
description: "为用户搜索、比较官方 MCP Registry 中可接入 FutureWork 的 MCP 服务。"
user-invocable: true
---

# 搜索 MCP

1. 从需求提炼用途，调用 `mcp_find`。该工具仅返回当前 FutureWork 能使用的 npm stdio 候选。
2. 比较候选的描述、发布来源、包版本、环境变量和必需参数；说明未搜到或无法兼容的情况。
3. 推荐最适用的候选并说明理由。搜索排序只是线索，不代表包已经安全审核。
4. 用户要求安装时将候选的 `identifier`、`version` 和必要的 `package_args` 交给 `mcp_install`。不得绕过审批直接执行安装命令。
