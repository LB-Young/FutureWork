"""Prepare the initial Swarm candidates and apply model scores."""

import re

from futurework.integrations.model_gateway import embeddings, jev
from futurework.runtime.agent import Agent


async def _scores(query: str, members: list[Agent], settings: dict | None = None) -> list[float]:
    criteria = {m.id: f"{m.role}。{m.definition.get('responsibilities', '')}" for m in members}
    if not settings:
        raise ValueError("Missing ranking settings")
    if settings.get("embedding"):
        profiles = list(criteria.values()) + [m.role for m in members]
        prefixes = settings.get("prefixes", {})
        scores = await embeddings.similarities(
            prefixes.get("query", "") + query, [prefixes.get("document", "") + p for p in profiles],
            model=settings["model"], url=settings["url"],
        )
        n = len(members)
        return [(a + b) / 2 for a, b in zip(scores[:n], scores[n:], strict=True)]

    probabilities = await jev.choice_probabilities(
        state=query,
        provider=settings.get("provider"),
        question="first_agent",
        instructions="Which team member is best suited to handle the user's request first?",
        criteria=criteria,
        model=settings["model"], url=settings["url"],
    )
    return [probabilities[m.id] for m in members]


async def rank_candidates(query: str, members: list[Agent], trace, settings: dict | None = None) -> list[Agent]:
    if len(members) < 2 or any(
        f"@{m.name}" in query or re.search(rf"@{re.escape(m.id)}(?![A-Za-z0-9_-])", query)
        for m in members
    ):
        return members
    try:
        scores = await _scores(query, members, settings)
    except ValueError as exc:
        trace.record("swarm_rank", response={"fallback": type(exc.__cause__ or exc).__name__})
        return members
    ranked = sorted(zip(members, scores), key=lambda pair: pair[1], reverse=True)
    trace.record("swarm_rank", response={"scores": {m.id: score for m, score in ranked}})
    return [m for m, _ in ranked]
