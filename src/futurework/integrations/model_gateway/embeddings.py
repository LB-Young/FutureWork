"""Cosine similarity against an OpenAI-compatible embeddings endpoint."""

import math

import httpx


def _unit(vector):
    length = math.hypot(*vector)
    if not length or not math.isfinite(length):
        raise ValueError("invalid embedding")
    return [v / length for v in vector]


async def similarities(query: str, profiles: list[str], *, model: str, url: str) -> list[float]:
    try:
        if "nomic" in model.lower():
            query = "search_query: " + query
            profiles = ["search_document: " + p for p in profiles]
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            response = await client.post(url, json={"model": model, "input": [query, *profiles]})
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda row: row["index"])
        if [r["index"] for r in rows] != list(range(len(profiles) + 1)):
            raise ValueError("incomplete embeddings")
        q, *vectors = [_unit(r["embedding"]) for r in rows]
        return [sum(a * b for a, b in zip(q, v, strict=True)) for v in vectors]
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Embedding request or response failed") from exc
