"""Choice probabilities from a Jev-compatible System One endpoint."""

import os

import httpx

from futurework.integrations.model_gateway.credentials import api_key


def decision_settings(config: dict) -> dict:
    alias = config["model"].get("decision_model")
    if not alias:
        if config["model"].get("jev"):
            return config["model"]["jev"]
        defaults = config["models"]["ranking"]
        embedding = os.getenv("FUTUREWORK_SWARM_EMBED_URL")
        model = os.getenv("FUTUREWORK_SWARM_MODEL", defaults["embedding_model" if embedding else "decision_model"])
        prefixes = next((pair for name, pair in defaults["embedding_prefixes"].items()
                         if name.casefold() in model.casefold()), {})
        return {"embedding": bool(embedding), "prefixes": prefixes, "model": model,
                "url": embedding or os.getenv("FUTUREWORK_SWARM_DECISION_URL", defaults["decision_url"])}
    model = config["models"]["models"][alias]
    provider = config["models"]["providers"][model["provider"]]
    base = provider["base_url"].rstrip("/")
    return {"model": model["remote_id"], "provider": provider,
            "url": base if base.endswith("/systemone") else base + "/systemone"}


async def choice_probabilities(
    *, state: str, question: str, instructions: str, criteria: dict[str, str],
    model: str, url: str, provider: dict | None = None,
) -> dict[str, float]:
    """Return probabilities keyed by caller-supplied option IDs."""
    if not 2 <= len(criteria) <= 26:
        raise ValueError("System One choice requires 2 to 26 options")
    payload = {
        "model": model,
        "state": state,
        "questions": {
            question: {"type": "choice", "instructions": instructions, "criteria": criteria},
        },
    }
    headers = {}
    if provider:
        key = api_key(provider)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif not provider.get("allow_no_key"):
            raise ValueError("Missing decision model credentials")
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False, headers=headers) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
        probs = response.json()["answers"][question]["probabilities"]
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError) as exc:
        raise ValueError("System One request or response failed") from exc
    if not isinstance(probs, dict) or probs.keys() != criteria.keys():
        raise ValueError("invalid decision candidates")
    if any(type(p) not in (int, float) or not 0 <= p <= 1 for p in probs.values()) or not any(probs.values()):
        raise ValueError("invalid decision probabilities")
    return probs
