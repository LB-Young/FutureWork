"""Execute configured media models with bounded polling."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from pathlib import Path
from uuid import uuid4

import httpx
from futurework.integrations.model_gateway.credentials import api_key


class MediaGateway:
    """Resolve media aliases and normalize generated URLs or binary images."""

    def __init__(self, config: dict, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.transport = transport

    def alias_for(self, kind: str) -> str:
        alias = self.config["media"]["aliases"].get(kind, "")
        if not alias or alias not in self.config["models"]["models"]:
            raise ValueError(f"未配置 {kind} 媒体模型别名")
        model = self.config["models"]["models"][alias]
        if model.get("model_type") != kind:
            raise ValueError(f"模型 {alias} 的类型不是 {kind}")
        return alias

    async def generate(self, kind: str, prompt: str, image_url: str = "") -> dict:
        """Send a media request; never send generated content or provider keys to logs."""
        if not prompt.strip():
            raise ValueError("媒体提示词不能为空")
        alias = self.alias_for(kind)
        model = self.config["models"]["models"][alias]
        provider = self.config["models"]["providers"][model["provider"]]
        extra = model.get("extra_body", {})
        protocol = extra.get("protocol")
        if not protocol and provider["adapter"] == "openai_chat":
            protocol = "openai_video" if kind == "video_generation" else "openai_images"
        base = model.get("base_url", provider["base_url"]).rstrip("/")
        group_env = extra.get("api_key_env") if base == extra.get("key_base_url") else None
        key = (api_key({"api_key_env": group_env}) if group_env else "") or api_key(provider)
        if not key and not provider.get("allow_no_key", False):
            raise RuntimeError(f"缺少模型密钥环境变量 {provider.get('api_key_env', '')}")
        if image_url and kind != "image_edit" and protocol != "content_tasks":
            raise ValueError("当前模型不支持参考图")
        if kind == "image_edit" and not image_url:
            raise ValueError("图片编辑需要 image_url")
        headers = {"Authorization": f"Bearer {key}", **provider.get("extra_headers", {})}
        timeout = self.config["media"]["request_timeout_seconds"]
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            if protocol == "dashscope_async":
                inputs = {"prompt": prompt}
                if image_url:
                    inputs[extra.get("input_fields", {}).get("image_url", "image_url")] = image_url
                payload = {"model": model["remote_id"], "input": inputs}
                parameters = extra.get("parameters", {})
                if parameters:
                    payload["parameters"] = parameters
                response = await client.post(base + "/" + extra["endpoint"].lstrip("/"),
                                             headers={**headers, "X-DashScope-Async": "enable"}, json=payload)
                response.raise_for_status()
                data = response.json()
                task_id = data.get("output", {}).get("task_id")
                if not task_id:
                    raise RuntimeError("媒体服务未返回任务 ID")
                deadline = time.monotonic() + self.config["media"]["task_timeout_seconds"]
                while data.get("output", {}).get("task_status") not in {"SUCCEEDED", "FAILED", "CANCELED"}:
                    if time.monotonic() >= deadline:
                        return {"status": "PENDING", "task_id": task_id, "urls": [], "saved_paths": []}
                    await asyncio.sleep(self.config["media"]["poll_interval_seconds"])
                    response = await client.get(base + "/tasks/" + task_id, headers=headers)
                    response.raise_for_status()
                    data = response.json()
                status = data["output"]["task_status"]
                if status != "SUCCEEDED":
                    raise RuntimeError(f"媒体任务 {task_id} 失败：{status}")
            elif protocol in {"content_tasks", "openai_video"}:
                return await self._video(client, base, headers, model, prompt, image_url, protocol)
            elif protocol == "openai_images" and kind == "image_edit":
                from .vision import VisionGateway
                source = VisionGateway(self.config)._image_url(image_url)
                if not source.startswith("data:"):
                    raise ValueError("图片编辑需要工作区内的图片文件")
                mime, encoded = source[5:].split(";base64,", 1)
                response = await client.post(base + "/images/edits", headers=headers,
                                             data={"model": model["remote_id"], "prompt": prompt},
                                             files={"image": (Path(image_url).name, base64.b64decode(encoded), mime)})
                response.raise_for_status()
                data = response.json()
                task_id = ""
            elif protocol in {"openrouter_images", "openai_images"}:
                endpoint = "/images/generations" if protocol == "openai_images" else "/images"
                payload = {"model": model["remote_id"], "prompt": prompt, **extra.get("parameters", {})}
                response = await client.post(base + "/" + extra.get("endpoint", endpoint).lstrip("/"),
                                             headers=headers, json=payload)
                response.raise_for_status()
                data = response.json()
                task_id = ""
            else:
                raise ValueError(f"不支持的媒体协议：{protocol}")
            urls = self._urls(data)
            saved = self._save_base64(data)
            if protocol == "openai_images" and not (urls or saved):
                raise RuntimeError("图片服务未返回图片地址或数据")
            return {"status": "SUCCEEDED", "task_id": task_id, "urls": urls, "saved_paths": saved,
                    "artifact_urls": ["/api/v1/artifacts/media/" + Path(path).name for path in saved]}

    @staticmethod
    def _urls(data: object) -> list[str]:
        urls: list[str] = []
        def visit(value: object) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in {"url", "image_url", "video_url", "output_url"} and isinstance(child, str) and child.startswith("https://"):
                        urls.append(child)
                    elif isinstance(child, (dict, list)):
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        visit(data)
        return list(dict.fromkeys(urls))

    def _save_base64(self, data: object) -> list[str]:
        paths: list[str] = []
        root = Path(self.config["home"]) / "data" / "media"
        def visit(value: object) -> None:
            if isinstance(value, dict):
                encoded = value.get("b64_json")
                if isinstance(encoded, str):
                    raw = encoded.split(",", 1)[-1]
                    content = base64.b64decode(raw, validate=True)
                    if len(content) > self.config["media"]["max_image_bytes"]:
                        raise ValueError("媒体结果超过文件大小限制")
                    root.mkdir(parents=True, exist_ok=True)
                    path = root / f"{uuid4().hex}.png"
                    path.write_bytes(content)
                    paths.append(str(path))
                else:
                    for child in value.values():
                        if isinstance(child, (dict, list)):
                            visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        visit(data)
        return paths

    async def _video(self, client, base, headers, model, prompt, image_url, protocol):
        extra = model.get("extra_body", {})
        content_tasks = protocol == "content_tasks"
        payload = {**extra.get("parameters", {}), "model": model["remote_id"]}
        if content_tasks:
            path = extra.get("endpoint", "")
            if not path.startswith("/") or path.startswith("//"):
                raise ValueError("视频任务接口需要站内绝对路径")
            endpoint = str(httpx.URL(base).copy_with(path=path.rstrip("/")))
            content = [{"type": "text", "text": prompt}]
            if image_url:
                url = httpx.URL(image_url)
                if url.scheme != "https" or not url.host or url.userinfo:
                    raise ValueError("视频参考图需要公网可访问的 HTTPS 地址")
                role = extra.get("image_role", "reference_image")
                content.append({"type": "image_url", "image_url": {"url": image_url}, "role": role})
            response = await client.post(endpoint, headers=headers, json={**payload, "content": content})
        else:
            endpoint = base + "/videos"
            fields = {**payload, "prompt": prompt}
            response = await client.post(endpoint, headers=headers,
                                         files={key: (None, str(value)) for key, value in fields.items()})
        response.raise_for_status()
        data = response.json()
        task_id = data.get("id") or data.get("task_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
            raise RuntimeError("视频服务未返回有效任务 ID")
        task_url = f"{endpoint}/{task_id}"
        deadline = time.monotonic() + self.config["media"]["task_timeout_seconds"]
        while True:
            status = str(data.get("status", "queued")).lower()
            if status in {"completed", "succeeded", "success"}:
                break
            if status in {"failed", "cancelled", "canceled", "expired", "error"} or data.get("error"):
                raise RuntimeError(f"视频任务 {task_id} 失败：{status}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"status": "PENDING", "task_id": task_id, "urls": [], "saved_paths": [], "artifact_urls": []}
            await asyncio.sleep(min(remaining, self.config["media"]["poll_interval_seconds"]))
            response = await client.get(task_url, headers=headers)
            response.raise_for_status()
            data = response.json()

        urls = self._urls(data.get("content", {}) if content_tasks else data)
        saved = []
        if not urls:
            if content_tasks:
                raise RuntimeError(f"视频任务 {task_id} 未返回视频地址")
            # OpenAI video jobs can expose the file via a separate authenticated endpoint.
            async with client.stream("GET", task_url + "/content", headers=headers) as response:
                if response.is_redirect and response.headers.get("location", "").startswith("https://"):
                    urls.append(response.headers["location"])
                else:
                    response.raise_for_status()
                    video = bytearray()
                    async for block in response.aiter_bytes():
                        if len(video) + len(block) > self.config["media"]["max_video_bytes"]:
                            raise ValueError("生成视频超过文件大小限制")
                        video.extend(block)
                    if video[4:8] != b"ftyp":
                        raise RuntimeError(f"视频任务 {task_id} 未返回 MP4 文件")
                    path = Path(self.config["home"]) / "data" / "media" / f"{uuid4().hex}.mp4"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(video)
                    saved.append(str(path))
        return {"status": "SUCCEEDED", "task_id": task_id, "urls": urls, "saved_paths": saved,
                "artifact_urls": ["/api/v1/artifacts/media/" + Path(path).name for path in saved]}
