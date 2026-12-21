"""Call an OpenAI compatible Chat Completions endpoint for text responses."""

import json

import httpx

from futurework.integrations.model_gateway.types import ModelRequest, ModelResult, ToolCall, output_token_limit
from futurework.integrations.model_gateway.adapters.base import ModelAdapter, ModelOutputTruncated, ModelResponseError
from futurework.integrations.model_gateway.credentials import api_key


class OpenAIChatAdapter(ModelAdapter):
    """Translate requests for the configured provider instance."""

    async def generate(self, request: ModelRequest) -> ModelResult:
        """Send an OpenAI compatible Chat Completions request."""
        provider, model, options = self.provider, self.model, self.options
        env_name = provider.get("api_key_env", "")
        key = api_key(provider)
        if not key and not provider.get("allow_no_key", False):
            raise RuntimeError(f"缺少模型密钥环境变量 {env_name}")
        url = provider["base_url"].rstrip("/") + "/chat/completions"
        body = {"model": model["remote_id"], "messages": request.messages,
                "max_tokens": output_token_limit(model, options["max_output_tokens"])}
        if model.get("temperature", options.get("temperature")) is not None:
            body["temperature"] = model.get("temperature", options["temperature"])
        if request.tools and model.get("supports_tools", True):
            body["tools"] = request.tools
        body.update(model.get("extra_body", {}))
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        headers.update(provider.get("extra_headers", {}))
        async with httpx.AsyncClient(timeout=options["timeout_seconds"]) as client:
            response = await client.post(
                url, headers=headers, json=body,
            )
            response.raise_for_status()
            try:
                choice = response.json()["choices"][0]
                if choice.get("finish_reason") == "length":
                    raise ModelOutputTruncated(
                        f"模型 {request.alias} 输出被截断（本轮上限 {body['max_tokens']} tokens），"
                        "本轮工具未执行。请在设置中提高模型最大输出长度或缩短任务描述",
                        response.text, response.status_code)
                message = choice["message"]
                content = message.get("content") or ""
                calls = [ToolCall(id=item["id"], name=item["function"]["name"],
                                  arguments=json.loads(item["function"].get("arguments") or "{}"))
                         for item in message.get("tool_calls", [])]
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
                raise ModelResponseError("模型返回了无效的 Chat Completion", response.text,
                                         response.status_code) from error
        if not isinstance(content, str) or (not content.strip() and not calls):
            raise ModelResponseError("模型返回了空内容", response.text, response.status_code)
        return ModelResult(text=content.strip(), tool_calls=calls)


async def generate(request: ModelRequest, provider: dict, model: dict, options: dict) -> ModelResult:
    """Compatibility entry point for direct adapter callers."""
    return await OpenAIChatAdapter(provider, model, options).generate(request)
