"""Classify failures consistently at task, Agent, Team and tool boundaries."""

import asyncio
import httpx


class ToolLimitError(RuntimeError):
    """A safe explanation of rejected model tool calls."""


class UncertainOutcomeError(RuntimeError):
    """A prior tool or external Agent may already have changed outside state."""


class ExternalAgentFailure(UncertainOutcomeError):
    """Expose a bounded, credential-free reason while retaining full trace data."""

    def __init__(self, detail: str) -> None:
        self.user_detail = detail
        super().__init__(detail)


def explain_external_failure(error: Exception) -> str:
    """Classify known backend failures without echoing arbitrary CLI output."""
    output = getattr(error, "transport_output", None)
    captured = " ".join(str(output.get(key, ""))[-4000:] for key in ("stdout", "stderr")) if isinstance(output, dict) else ""
    details = (str(error) + " " + captured).lower()
    if "model_not_found" in details or "model is not supported" in details:
        return "外接 Agent 选择的模型不受当前账号支持；请在其执行器配置中选择可用模型"
    if "insufficient balance" in details or "insufficient_balance" in details:
        return "外接 Agent 的模型接口返回余额不足（402）；请检查该接口账户"
    if "exclusive offline state ownership" in details:
        return "外接 Agent 的离线模式与正在运行的 Gateway 冲突；请检查执行器参数并去掉离线模式"
    if "executable is unavailable" in details:
        return "外接 Agent 程序不可用；请检查 executable 路径和 PATH"
    if "timed out" in details:
        return "外接 Agent 执行超时；请检查服务状态与执行器超时配置"
    return "外接 Agent 执行失败；请查看该好友记忆目录中的 external_calls.jsonl"


def retryable(error: BaseException) -> bool:
    """Retry only transport failures without an uncertain side effect."""
    if isinstance(error, (UncertainOutcomeError, PermissionError, ValueError, KeyError, TypeError,
                          asyncio.CancelledError)):
        return False
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {408, 429, 500, 502, 503, 504}
    return isinstance(error, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError,
                              TimeoutError, ConnectionError))


async def retry_operation(operation, policy: dict):
    """Apply one configured bounded retry budget to a replay-safe operation."""
    attempts = policy["max_attempts"]
    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as error:
            if attempt + 1 >= attempts or not retryable(error):
                raise
            await asyncio.sleep(min(policy["max_backoff_seconds"],
                                    policy["base_backoff_seconds"] * 2 ** attempt))
