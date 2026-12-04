"""Search three public Skill catalogs and rank comparable candidates."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

import httpx


ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SOURCES = ("skills.sh", "skillsmp", "clawhub")


def _limits(config: dict) -> dict:
    return config["skill_marketplace"]


async def _get(client: httpx.AsyncClient, url: str, config: dict, *, params: dict | None = None,
               headers: dict | None = None) -> httpx.Response:
    """Fetch only pinned public hosts with bounded responses and no redirects."""
    host = urlsplit(url).hostname
    if urlsplit(url).scheme != "https" or host not in {
        "skills.sh", "www.skills.sh", "skillsmp.com", "clawhub.ai", "api.github.com", "raw.githubusercontent.com"
    }:
        raise ValueError("Skill source host is not allowed")
    async with client.stream("GET", url, params=params, headers=headers, follow_redirects=False) as response:
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("Skill source redirect is not allowed")
        chunks, total = [], 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > _limits(config)["max_download_bytes"]:
                raise ValueError("Skill source response exceeds configured limit")
            chunks.append(chunk)
        # aiter_bytes has already decompressed the payload; don't decode it twice.
        decoded_headers = {key: value for key, value in response.headers.items()
                           if key.lower() not in {"content-encoding", "content-length"}}
        return httpx.Response(response.status_code, headers=decoded_headers, content=b"".join(chunks),
                              request=response.request)


def _candidate(source: str, identifier: str, name: str, description: str, url: str, **extra) -> dict:
    return {"source": source, "identifier": identifier, "name": name[:120],
            "description": description[:500], "url": url, **extra}


async def _skills_sh(client: httpx.AsyncClient, query: str, limit: int, config: dict) -> list[dict]:
    data = (await _get(client, "https://www.skills.sh/api/search", config,
                       params={"q": query, "limit": limit})).json()
    result = []
    for item in data.get("skills", [])[:limit]:
        identifier = item.get("id", "")
        pieces = identifier.split("/")
        if len(pieces) != 3 or not REPO.fullmatch("/".join(pieces[:2])) or not ID.fullmatch(pieces[2]):
            continue
        result.append(_candidate("skills.sh", identifier, str(item.get("name") or pieces[2]),
                                 str(item.get("description") or ""), f"https://skills.sh/{identifier}",
                                 installs=item.get("installs", 0)))
    return result


async def _skillsmp(client: httpx.AsyncClient, query: str, limit: int, config: dict) -> list[dict]:
    """Use the documented SkillsMP keyword API, optionally with a user API key."""
    key = os.environ.get("SKILLSMP_API_KEY", "").strip()
    headers = {"User-Agent": "FutureWork-SkillManager/0.1"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = (await _get(client, "https://skillsmp.com/api/v1/skills/search", config,
                       params={"q": query, "limit": limit}, headers=headers)).json()
    items = data.get("data", {}).get("skills", [])
    result = []
    for item in items[:limit]:
        href = item.get("githubUrl", "")
        parts = urlsplit(href)
        path = [part for part in parts.path.split("/") if part]
        if parts.scheme != "https" or parts.hostname != "github.com" or len(path) < 5 or \
           path[2] != "tree" or not REPO.fullmatch("/".join(path[:2])):
            continue
        # Branch and directory are verified again against GitHub's tree at install time.
        repo, branch, directory = "/".join(path[:2]), path[3], "/".join(path[4:])
        if not directory or any(part in {".", ".."} for part in path[4:]):
            continue
        identifier = f"{repo}@{branch}:{directory}"
        result.append(_candidate("skillsmp", identifier, str(item.get("name") or path[-1]),
                                 str(item.get("description") or ""), href, stars=item.get("stars", 0)))
    return result


async def _clawhub(client: httpx.AsyncClient, query: str, limit: int, config: dict) -> list[dict]:
    data = (await _get(client, "https://clawhub.ai/api/v1/search", config,
                       params={"q": query})).json()
    items = data.get("results", [])
    result = []
    for item in items[:limit]:
        slug = item.get("slug", "")
        if not ID.fullmatch(slug):
            continue
        owner = item.get("ownerHandle") or ""
        result.append(_candidate("clawhub", slug, str(item.get("displayName") or slug),
                                 str(item.get("summary") or item.get("description") or ""),
                                 f"https://clawhub.ai/{owner}/skills/{slug}" if owner else
                                 f"https://clawhub.ai/skills/{slug}", owner=owner,
                                 downloads=item.get("downloads", 0)))
    return result


def _rank(query: str, item: dict) -> float:
    terms = {term.casefold() for term in re.findall(r"[\w-]+", query) if len(term) > 1}
    title = item["name"].casefold()
    detail = (item["description"] + " " + item["identifier"]).casefold()
    return round(sum(3 if term in title else 1 if term in detail else 0 for term in terms)
                 + min(int(item.get("installs") or 0), 100000) / 100000, 3)


async def find(args: dict, config: dict) -> str:
    """Search all three allowed catalogs independently and return ranked evidence."""
    query = args["query"].strip()
    settings = _limits(config)
    if not query or len(query) > settings["max_query_chars"]:
        raise ValueError("invalid Skill search query")
    limit = min(max(1, int(args.get("limit", settings["search_per_source"]))), settings["search_per_source"])
    async with httpx.AsyncClient(timeout=settings["timeout_seconds"]) as client:
        outcomes = await asyncio.gather(_skills_sh(client, query, limit, config),
                                        _skillsmp(client, query, limit, config),
                                        _clawhub(client, query, limit, config), return_exceptions=True)
    candidates, errors = [], {}
    for source, outcome in zip(SOURCES, outcomes):
        if isinstance(outcome, Exception):
            errors[source] = (f"HTTP {outcome.response.status_code}" if isinstance(outcome, httpx.HTTPStatusError)
                              else type(outcome).__name__)
        else:
            candidates.extend(outcome)
    for item in candidates:
        item["match_score"] = _rank(query, item)
    candidates.sort(key=lambda item: (-item["match_score"], item["source"], item["identifier"]))
    return json.dumps({"query": query, "sources_checked": list(SOURCES), "source_errors": errors,
                       "candidates": candidates, "recommended": candidates[0] if candidates else None,
                       "ranking_note": "词项匹配和安装量仅用于候选排序；安装前仍需检查依赖、内容及来源。"},
                      ensure_ascii=False)
