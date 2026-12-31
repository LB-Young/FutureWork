"""Discover local Ollama and LM Studio models and register stable model aliases."""

import asyncio
import hashlib
import os
import tempfile
import time
from urllib.parse import urlsplit

import httpx
import tomlkit

from futurework.services.model_config_service import MODEL_CONFIG_LOCK


def _local_url(value: str, fallback: str) -> str:
    """Accept only loopback model servers for automatic discovery."""
    url = (value or fallback).rstrip("/").removesuffix("/v1")
    parts = urlsplit(url)
    if (parts.scheme != "http" or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parts.username or parts.password or parts.query or parts.fragment):
        return ""
    return url


def _alias(provider: str, name: str, endpoint: str) -> str:
    digest = hashlib.sha256(f"{provider}\0{endpoint}\0{name}".encode()).hexdigest()[:10]
    return f"{provider}_auto_{digest}"


class LocalModelDiscovery:
    """Refresh a bounded local catalog; persist generated aliases for later restarts."""

    def __init__(self, config: dict, home) -> None:
        self.config = config
        self.home = home
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.servers = config["models"]["local_servers"]
        self.status = {name: "未查询" for name in self.servers}

    def label(self, alias, model):
        for name, server in self.servers.items():
            if alias.startswith(name + "_auto_"):
                return server["label"] + " · " + model["remote_id"]
        return alias

    async def _query(self, client, name, server):
        provider = self.config["models"]["providers"].get(name, {})
        url = provider.get("base_url", "")
        if server.get("url_env"):
            url = os.getenv(server["url_env"], url)
        endpoint = _local_url(url, server["url"])
        if not endpoint:
            return name, endpoint, {}, "仅支持本机回环地址"
        token = os.getenv(server["api_key_env"]) if server.get("api_key_env") else None
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            if server["protocol"] == "ollama":
                models = await self._ollama(client, endpoint, headers)
            elif server["protocol"] == "lmstudio":
                models = await self._studio(client, endpoint, headers)
            else:
                return name, endpoint, {}, "不支持的发现协议"
            return name, endpoint, models, ""
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return name, endpoint, {}, server["label"] + " 服务不可连接"

    async def refresh(self, *, force: bool = False) -> dict:
        settings = self.config["model_discovery"]
        async with self._lock:
            if not force and time.monotonic() - self._last < settings["refresh_seconds"]:
                return self.status
            providers = self.config["models"]["providers"]
            timeout = settings["timeout_seconds"]
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                results = await asyncio.gather(*(self._query(client, name, server)
                                                 for name, server in self.servers.items()))
            additions = {}
            upgrades = {}
            for provider, endpoint, models, error in results:
                self.status[provider] = error or f"已发现 {len(models)} 个模型"
                if not models:
                    continue
                provider_id = f"{provider}_discovered_{hashlib.sha256(endpoint.encode()).hexdigest()[:10]}"
                discovery = self.config["models"].get("discovery", {})
                if provider_id in discovery.get("excluded_providers", []):
                    continue
                provider_config = {"adapter": "openai_chat", "base_url": endpoint + "/v1", "allow_no_key": True}
                key_env = self.servers[provider].get("api_key_env")
                if key_env and os.getenv(key_env):
                    provider_config = {"adapter": "openai_chat", "base_url": endpoint + "/v1", "api_key_env": key_env}
                providers.setdefault(provider_id, provider_config)
                for name, info in models.items():
                    alias = _alias(provider, name, endpoint)
                    if alias in discovery.get("excluded_aliases", []):
                        continue
                    existing = self.config["models"]["models"].get(alias)
                    kind = info.get("model_type")
                    if existing:
                        if kind and "model_type" not in existing and existing["remote_id"] == name and existing["provider"] == provider_id:
                            upgrades[alias] = kind
                        continue
                    window = info.get("context_window") or settings["fallback_context_window"]
                    additions[alias] = {"provider": provider_id, "remote_id": name,
                                        "context_window": window, "supports_tools": info.get("supports_tools", False)}
                    if kind:
                        additions[alias]["model_type"] = kind
            if additions or upgrades:
                with MODEL_CONFIG_LOCK:
                    current = self.config["models"]["models"]
                    upgrades = {a: k for a, k in upgrades.items() if a in current and "model_type" not in current[a]}
                    additions = {alias: item for alias, item in additions.items()
                                 if alias not in self.config["models"]["models"]
                                 and alias not in self.config["models"].get("discovery", {}).get("excluded_aliases", [])
                                 and item["provider"] not in self.config["models"].get("discovery", {}).get("excluded_providers", [])}
                    if additions or upgrades:
                        self._persist(additions, upgrades)
                        for alias, kind in upgrades.items():
                            current[alias]["model_type"] = kind
                        self.config["models"]["models"].update(additions)
                        self.config["model"]["available_models"] = list(self.config["models"]["models"])
            self._last = time.monotonic()
            return self.status

    def _persist(self, additions: dict, upgrades: dict) -> None:
        """Add only new aliases and provider entries; preserve existing TOML edits."""
        path = self.home / "models.toml"
        document = tomlkit.parse(path.read_text(encoding="utf-8"))
        for provider_id in {entry["provider"] for entry in additions.values()}:
            if provider_id not in document["providers"]:
                document["providers"][provider_id] = self.config["models"]["providers"][provider_id]
        for alias, model in additions.items():
            if alias not in document["models"]:
                document["models"][alias] = model
        for alias, kind in upgrades.items():
            if alias in document["models"]:
                document["models"][alias].setdefault("model_type", kind)
        descriptor, temporary = tempfile.mkstemp(prefix=".models.", suffix=".toml", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(tomlkit.dumps(document))
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    async def _ollama(self, client, endpoint, headers):
        response = await client.get(endpoint + "/api/tags", headers=headers)
        response.raise_for_status()
        payload = response.json()
        names = [item["name"] for item in payload.get("models", []) if isinstance(item, dict) and isinstance(item.get("name"), str)]
        limit = asyncio.Semaphore(8)

        async def describe(name):
            async with limit:
                try:
                    detail = await client.post(endpoint + "/api/show", headers=headers, json={"model": name})
                    detail.raise_for_status()
                    data = detail.json()
                    info = data.get("model_info") or {}
                    lengths = [value for key, value in info.items() if key.endswith(".context_length") and type(value) is int and value > 1]
                    caps = data.get("capabilities") or []
                    kind = "decision" if "decision" in caps else "vision" if "vision" in caps else None
                    return name, {"model_type": kind, "context_window": max(lengths) if lengths else None,
                                  "supports_tools": "tools" in data.get("capabilities", [])}
                except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                    return name, {}

        return dict(await asyncio.gather(*(describe(name) for name in names)))

    async def _studio(self, client, endpoint, headers):
        response = await client.get(endpoint + "/api/v1/models", headers=headers)
        response.raise_for_status()
        payload = response.json()
        models = {}
        for item in payload.get("models", []):
            if not isinstance(item, dict) or item.get("type") not in {"llm", "decision"} or not item.get("key"):
                continue
            caps = item.get("capabilities") or {}
            instances = item.get("loaded_instances") or [{}]
            for instance in instances:
                name = instance.get("id") or item["key"]
                context = item.get("max_context_length") or (instance.get("config") or {}).get("context_length")
                kind = "decision" if item["type"] == "decision" or caps.get("decision") else "vision" if caps.get("vision") else None
                models[name] = {"model_type": kind, "context_window": context if type(context) is int and context > 1 else None,
                                "supports_tools": bool(caps.get("trained_for_tool_use"))}
        return models
