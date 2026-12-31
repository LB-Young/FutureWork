"""Manage user-owned model providers, credentials, aliases, and live runtime state."""

import json
import os
import re
import tempfile
import threading
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit

from futurework.environment import NAME, ensure_environment_file, load_environment
from futurework.integrations.model_gateway import jev
from futurework.integrations.model_gateway.types import output_token_limit
from futurework.integrations.model_gateway.credentials import api_key


ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
MODEL_CONFIG_LOCK = threading.RLock()


MEDIA_TYPES = {
    "image_understanding": "vision", "video_understanding": "vision",
    "image_generation": "image_generation", "image_edit": "image_edit",
    "video_generation": "video_generation",
}


class ModelConfigService:
    """Persist model settings without putting credentials in TOML or API responses."""

    def __init__(self, home: Path, config: dict, database=None) -> None:
        self.home = home
        self.config = config
        self.database = database
        self.lock = MODEL_CONFIG_LOCK

    @staticmethod
    def _replace(path: Path, content: str) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}.", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def catalog(self) -> dict:
        """Return public connection and model metadata, never credential values."""
        providers = self.config["models"]["providers"]
        models = self.config["models"]["models"]
        usage = self._usage_map()
        decision = jev.decision_settings(self.config)
        return {"providers": [{"id": name, "adapter": item["adapter"], "base_url": item["base_url"],
                                "api_key_env": item.get("api_key_env", ""),
                                "has_key": bool(api_key(item)), "allow_no_key": item.get("allow_no_key", False)}
                               for name, item in providers.items()],
                "models": [{"alias": alias, "provider": item["provider"], "remote_id": item["remote_id"],
                            "context_window": item["context_window"], "configured_output_tokens": item.get("max_output_tokens"),
                            "max_output_tokens": output_token_limit(item, self.config["model"]["max_output_tokens"]),
                            "supports_tools": item.get("supports_tools", True), "model_type": item.get("model_type", "text"),
                            "used_by": usage.get(alias, [])}
                           for alias, item in models.items()],
                "defaults": {"language": self.config["model"]["default_model"],
                             "decision": self.config["model"].get("decision_model", ""),
                             **{k: self.config["media"]["aliases"].get(k, "") for k in MEDIA_TYPES}},
                "jev": {k: decision[k] for k in ("url", "model")} if decision else {
                    "url": os.getenv("FUTUREWORK_SWARM_DECISION_URL", jev.DEFAULT_URL),
                    "model": os.getenv("FUTUREWORK_SWARM_MODEL", "tev1:0.8b")
                             if not os.getenv("FUTUREWORK_SWARM_EMBED_URL") else "tev1:0.8b",
                },
                "embedding_active": bool(os.getenv("FUTUREWORK_SWARM_EMBED_URL") and not self.config["model"].get("jev") and not self.config["model"].get("decision_model")),
                "default_model": self.config["model"]["default_model"],
                "default_output_tokens": self.config["model"]["max_output_tokens"]}

    def save_provider(self, name: str, adapter: str, base_url: str, *, key: str = "",
                      approve_key_change: bool = False) -> dict:
        if not ID.fullmatch(name) or adapter not in {"openai_chat", "systemone", "anthropic_messages"}:
            raise ValueError("平台 ID 或协议无效")
        url = urlsplit(base_url.rstrip("/"))
        loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if url.scheme not in ({"http", "https"} if loopback else {"https"}) or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("接口地址必须是有效的 HTTPS 地址或本机 HTTP 地址")
        if len(base_url) > 500 or len(key) > 4096 or "\n" in key or "\r" in key:
            raise ValueError("接口地址或密钥无效")
        with self.lock:
            existing = self.config["models"]["providers"].get(name, {})
            if existing and any(model["provider"] == name for model in self.config["models"]["models"].values()) and existing["adapter"] != adapter:
                raise ValueError("已有模型使用此平台，不能直接改变协议")
            if key and not approve_key_change:
                raise PermissionError("填写或更换密钥需要你明确确认")
            env_name = existing.get("api_key_env") or f"FUTUREWORK_MODEL_{name.upper().replace('-', '_')}_API_KEY"
            if not NAME.fullmatch(env_name):
                raise ValueError("密钥环境变量名无效")
            provider = {"adapter": adapter, "base_url": base_url.rstrip("/"),
                        "api_key_env": env_name}
            if loopback and not key and existing.get("allow_no_key", True):
                provider["allow_no_key"] = True
            path = self.home / "models.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            old = document["providers"].get(name)
            table = old if old is not None else tomlkit.table()
            for field in ("adapter", "base_url", "api_key_env", "allow_no_key"):
                if field in provider:
                    table[field] = provider[field]
                elif field in table and field == "allow_no_key":
                    del table[field]
            document["providers"][name] = table
            discovery = document.get("discovery")
            if discovery and name in discovery.get("excluded_providers", []):
                discovery["excluded_providers"] = [item for item in discovery["excluded_providers"] if item != name]
            self._replace(path, tomlkit.dumps(document))
            updated = {**existing, **provider}
            if "allow_no_key" not in provider:
                updated.pop("allow_no_key", None)
            self.config["models"]["providers"][name] = updated
            if discovery:
                self.config["models"]["discovery"] = dict(discovery)
            if key:
                self._save_key(env_name, key)
            return self.catalog()

    def _save_key(self, name: str, value: str) -> None:
        """Write one confirmed key change while preserving every other .env entry."""
        ensure_environment_file(self.home)
        path = self.home / ".env"
        if path.is_symlink():
            raise ValueError(".env 不能是符号链接")
        lines = path.read_text(encoding="utf-8").splitlines()
        assignment = re.compile(rf"^\s*(?:export\s+)?{re.escape(name)}\s*=")
        replacement = f"{name}={json.dumps(value, ensure_ascii=False)}"
        positions = [index for index, line in enumerate(lines) if assignment.match(line)]
        if positions:
            lines[positions[-1]] = replacement
        else:
            lines.append(replacement)
        self._replace(path, "\n".join(lines) + "\n")
        os.chmod(path, 0o600)
        policy_path = self.home / "environment_policy.toml"
        policy = tomlkit.parse(policy_path.read_text(encoding="utf-8"))
        preferred = list(policy["precedence"].get("prefer_home_values", []))
        if name not in preferred:
            policy["precedence"]["prefer_home_values"] = [*preferred, name]
            self._replace(policy_path, tomlkit.dumps(policy))
        load_environment(self.home)

    def save_model(self, alias: str, provider: str, remote_id: str, context_window: int,
                   max_output_tokens: int | None, supports_tools: bool, model_type: str) -> dict:
        if not ID.fullmatch(alias) or provider not in self.config["models"]["providers"] or not remote_id.strip():
            raise ValueError("模型别名、平台或模型 ID 无效")
        if model_type not in {"text", "vision", "image_generation", "image_edit", "video_generation", "decision"}:
            raise ValueError("模型类型无效")
        if self.config["models"]["providers"][provider]["adapter"] == "systemone" and model_type != "decision":
            raise ValueError("System One 平台只支持决策模型")
        if (type(context_window) is not int or not 2 <= context_window <= 10000000
                or (max_output_tokens is not None and not 0 < max_output_tokens < context_window)):
            raise ValueError("上下文窗口须大于最大输出长度")
        if len(remote_id) > 300:
            raise ValueError("模型 ID 过长")
        model = {"provider": provider, "remote_id": remote_id.strip(), "context_window": context_window,
                 "supports_tools": supports_tools,
                 "model_type": model_type}
        if max_output_tokens is not None:
            model["max_output_tokens"] = max_output_tokens
        with self.lock:
            path = self.home / "models.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            existing = self.config["models"]["models"].get(alias)
            if existing and existing.get("model_type", "text") != model_type and self._model_references(alias):
                raise ValueError("请先更换使用该模型的默认配置或成员，再修改模型类型")
            table = document["models"].get(alias)
            table = table if table is not None else tomlkit.table()
            if max_output_tokens is None and "max_output_tokens" in table:
                del table["max_output_tokens"]
            for name, value in model.items():
                table[name] = value
            document["models"][alias] = table
            discovery = document.get("discovery")
            if discovery and alias in discovery.get("excluded_aliases", []):
                discovery["excluded_aliases"] = [item for item in discovery["excluded_aliases"] if item != alias]
            self._replace(path, tomlkit.dumps(document))
            self.config["models"]["models"][alias] = {**self.config["models"]["models"].get(alias, {}), **model}
            if max_output_tokens is None:
                self.config["models"]["models"][alias].pop("max_output_tokens", None)
            if discovery:
                self.config["models"]["discovery"] = dict(discovery)
            self.config["model"]["available_models"] = list(self.config["models"]["models"])
            return self.catalog()

    def set_capability(self, kind: str, alias: str) -> dict:
        with self.lock:
            if kind == "language":
                return self.set_default(alias)
            if kind not in MEDIA_TYPES and kind != "decision":
                raise ValueError("未知模型能力")
            model = self.config["models"]["models"].get(alias)
            if not (kind == "video_understanding" and not alias):
                if not model or model.get("model_type") != MEDIA_TYPES.get(kind, "decision"):
                    raise ValueError("模型不存在或与所选能力不匹配")
            if kind == "decision":
                path = self.home / "app.toml"
                doc = tomlkit.parse(path.read_text(encoding="utf-8"))
                doc["model"]["decision_model"] = alias
                doc["model"].pop("jev", None)
                self._replace(path, tomlkit.dumps(doc))
                self.config["model"]["decision_model"] = alias
                self.config["model"].pop("jev", None)
            else:
                path = self.home / "media.toml"
                doc = tomlkit.parse(path.read_text(encoding="utf-8") if path.exists() else "schema_version = 1\n")
                if "media" not in doc:
                    doc["media"] = tomlkit.table()
                if "aliases" not in doc["media"]:
                    doc["media"]["aliases"] = tomlkit.table()
                doc["media"]["aliases"][kind] = alias
                self._replace(path, tomlkit.dumps(doc))
                self.config["media"]["aliases"][kind] = alias
            return self.catalog()

    def set_jev(self, model: str, url: str) -> dict:
        model, url = model.strip(), url.strip().rstrip("/")
        if not model or any(c.isspace() or not c.isprintable() for c in model):
            raise ValueError("请填写有效的决策模型 ID")
        endpoint = urlsplit(url)
        if (endpoint.scheme not in {"http", "https"} or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
                or endpoint.username is not None or endpoint.password is not None or endpoint.query
                or endpoint.fragment or endpoint.path != "/v1/systemone" or endpoint.port == 0):
            raise ValueError("请填写本机的 /v1/systemone 接口地址")
        with self.lock:
            path = self.home / "app.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            settings = {"model": model, "url": url}
            document["model"].pop("decision_model", None)
            document["model"]["jev"] = settings
            self._replace(path, tomlkit.dumps(document))
            self.config["model"].pop("decision_model", None)
            self.config["model"]["jev"] = settings
            return self.catalog()

    def set_default(self, alias: str) -> dict:
        if alias not in self.config["models"]["models"]:
            raise ValueError("模型不存在")
        if self.config["models"]["models"][alias].get("model_type", "text") not in {"text", "vision"}:
            raise ValueError("默认模型必须支持对话")
        with self.lock:
            path = self.home / "app.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            document["model"]["default_model"] = alias
            self._replace(path, tomlkit.dumps(document))
            self.config["model"]["default_model"] = alias
            return self.catalog()

    def delete_model(self, alias: str) -> dict:
        """Remove an unused model and suppress rediscovery of local aliases."""
        with self.lock:
            models = self.config["models"]["models"]
            if alias not in models:
                raise KeyError("模型不存在")
            references = self._model_references(alias)
            if references:
                raise ValueError("模型仍在使用：" + "、".join(references) + "。请先更换相关配置。")
            path = self.home / "models.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            discovery = None
            if alias.startswith(("ollama_auto_", "lmstudio_auto_")):
                discovery = document.get("discovery") or tomlkit.table()
                excluded = list(discovery.get("excluded_aliases", []))
                if alias not in excluded:
                    discovery["excluded_aliases"] = [*excluded, alias]
                document["discovery"] = discovery
            del document["models"][alias]
            self._replace(path, tomlkit.dumps(document))
            del models[alias]
            if discovery:
                self.config["models"]["discovery"] = dict(discovery)
            self.config["model"]["available_models"] = list(models)
            return self.catalog()

    def delete_provider(self, name: str) -> dict:
        """Remove a platform after every model has moved elsewhere."""
        with self.lock:
            providers = self.config["models"]["providers"]
            if name not in providers:
                raise KeyError("平台不存在")
            aliases = [alias for alias, model in self.config["models"]["models"].items()
                       if model["provider"] == name]
            if aliases:
                raise ValueError("平台仍有模型：" + "、".join(aliases) + "。请先删除或迁移模型。")
            path = self.home / "models.toml"
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
            discovery = None
            if name.startswith(("ollama_discovered_", "lmstudio_discovered_")):
                discovery = document.get("discovery") or tomlkit.table()
                excluded = list(discovery.get("excluded_providers", []))
                if name not in excluded:
                    discovery["excluded_providers"] = [*excluded, name]
                document["discovery"] = discovery
            del document["providers"][name]
            self._replace(path, tomlkit.dumps(document))
            del providers[name]
            if discovery:
                self.config["models"]["discovery"] = dict(discovery)
            return self.catalog()

    def _model_references(self, alias: str) -> list[str]:
        return self._usage_map().get(alias, [])

    def _usage_map(self) -> dict[str, list[str]]:
        """Collect runtime and on-disk references, including inactive native Agents."""
        usage = {alias: [] for alias in self.config["models"]["models"]}

        def add(alias: str, label: str) -> None:
            if alias in usage and label not in usage[alias]:
                usage[alias].append(label)

        add(self.config["model"]["default_model"], "新建好友的默认模型")
        add(self.config["model"].get("decision_model"), "默认决策模型")
        add(self.config["assistant"]["model"]["id"], "小未")
        for item in self.config["agents"]["seed"]:
            if self.config["agent_execution"].get(item["id"], {}).get("kind", "native") == "native":
                add(item["model"], item["name"])
        if self.database is not None:
            with self.database.transaction() as connection:
                for row in connection.execute("SELECT id, name, model FROM agents"):
                    if self.config["agent_execution"].get(row["id"], {}).get("kind", "native") == "native":
                        add(row["model"], row["name"])
        for root in (self.home / "agents", self.home / "abilities" / "friends"):
            for path in root.glob("*.toml"):
                with path.open("rb") as source:
                    definition = tomllib.load(source)
                if definition.get("execution", {}).get("kind", "native") == "native":
                    add(definition.get("model", {}).get("id", ""), definition.get("name", path.stem))
        for kind, alias in self.config["media"].get("aliases", {}).items():
            add(alias, f"媒体能力 {kind}")
        return usage
