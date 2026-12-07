"""Download and install a bounded Skill package after approval."""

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


def _safe_name(name: str) -> str:
    name = name.lower().replace("_", "-")
    if not ID.fullmatch(name):
        raise ValueError("invalid Skill ID")
    return name


def _safe_file(path: str) -> PurePosixPath:
    relative = PurePosixPath(path)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts) or not relative.parts:
        raise ValueError("unsafe Skill package path")
    return relative


async def _github_bundle(client: httpx.AsyncClient, repo: str, branch: str | None,
                         directory: str | None, config: dict) -> tuple[str, dict[str, bytes]]:
    if not REPO.fullmatch(repo):
        raise ValueError("invalid GitHub repository")
    repo_url = f"https://api.github.com/repos/{repo}"
    if branch is None:
        metadata = (await _get(client, repo_url, config)).json()
        branch = metadata["default_branch"]
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or ".." in branch:
        raise ValueError("invalid GitHub branch")
    tree = (await _get(client, f"{repo_url}/git/trees/{quote(branch, safe='')}", config,
                       params={"recursive": "1"})).json()
    if tree.get("truncated"):
        raise ValueError("GitHub tree is truncated")
    entries = [item["path"] for item in tree.get("tree", []) if item.get("type") == "blob"]
    if directory is None:
        matching = [path for path in entries if path.endswith("/SKILL.md") and
                    len(PurePosixPath(path).parts) <= 5]
        if len(matching) != 1:
            raise ValueError("Skill location is ambiguous; choose a directory from its repository")
        directory = str(PurePosixPath(matching[0]).parent)
    _safe_file(directory)
    prefix = directory.rstrip("/") + "/"
    selected = [path for path in entries if path.startswith(prefix)]
    if prefix + "SKILL.md" not in selected:
        raise ValueError("repository directory has no SKILL.md")
    settings = _limits(config)
    if len(selected) > settings["max_files"]:
        raise ValueError("Skill has too many files")
    files: dict[str, bytes] = {}
    total = 0
    for path in selected:
        rel = str(_safe_file(path[len(prefix):]))
        response = await _get(client, f"https://raw.githubusercontent.com/{repo}/{quote(branch, safe='')}/{quote(path, safe='/')}", config)
        total += len(response.content)
        if total > settings["max_download_bytes"]:
            raise ValueError("Skill exceeds total download limit")
        files[rel] = response.content
    return PurePosixPath(directory).name, files


async def _clawhub_bundle(client: httpx.AsyncClient, slug: str, config: dict) -> tuple[str, dict[str, bytes]]:
    if not ID.fullmatch(slug):
        raise ValueError("invalid ClawHub Skill ID")
    detail = (await _get(client, f"https://clawhub.ai/api/v1/skills/{slug}", config)).json()
    owner = detail.get("owner") or {}
    owner = owner.get("handle") if isinstance(owner, dict) else owner
    latest = detail.get("latestVersion") or {}
    version = latest.get("version") if isinstance(latest, dict) else None
    if not version:
        raise ValueError("ClawHub Skill has no latest version")
    params = {"slug": slug, "version": version}
    if owner:
        params["owner"] = owner
    payload = (await _get(client, "https://clawhub.ai/api/v1/download", config, params=params)).content
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            rel = str(_safe_file(entry.filename))
            if len(files) >= _limits(config)["max_files"] or entry.file_size > _limits(config)["max_file_bytes"]:
                raise ValueError("Skill package exceeds file limits")
            files[rel] = archive.read(entry)
    return slug, files


async def install(args: dict, config: dict) -> str:
    """Install a reviewed candidate without running scripts or overwriting files."""
    source, identifier = args["source"], args["identifier"]
    if source not in SOURCES or not isinstance(identifier, str):
        raise ValueError("unknown Skill source or identifier")
    settings = _limits(config)
    async with httpx.AsyncClient(timeout=settings["timeout_seconds"]) as client:
        if source == "clawhub":
            name, files = await _clawhub_bundle(client, identifier, config)
        elif source == "skills.sh":
            parts = identifier.split("/")
            if len(parts) != 3 or not ID.fullmatch(parts[2]):
                raise ValueError("invalid skills.sh identifier")
            repo = "/".join(parts[:2])
            # The catalog slug can live under any common Agent Skill directory.
            tree_error = None
            for directory in (f"skills/{parts[2]}", f".agents/skills/{parts[2]}",
                              f".claude/skills/{parts[2]}"):
                try:
                    name, files = await _github_bundle(client, repo, None, directory, config)
                    break
                except ValueError as error:
                    tree_error = error
            else:
                raise ValueError(f"Skill content not found in common directories: {tree_error}")
        else:
            match = re.fullmatch(r"([^@]+)@([^:]+):(.+)", identifier)
            if not match:
                raise ValueError("invalid SkillsMP identifier")
            name, files = await _github_bundle(client, match[1], match[2], match[3], config)
    name = _safe_name(name)
    if "SKILL.md" not in files:
        raise ValueError("Skill package is missing SKILL.md")
    if len(files) > settings["max_files"] or sum(map(len, files.values())) > settings["max_download_bytes"]:
        raise ValueError("Skill package exceeds limits")
    if len(files["SKILL.md"]) > settings["max_file_bytes"]:
        raise ValueError("SKILL.md exceeds limit")
    text = files["SKILL.md"].decode("utf-8")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError("Skill must have YAML frontmatter")
    root = Path(config["home"]).resolve() / "abilities" / "skills"
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Skill {name} already exists")
    staging = Path(tempfile.mkdtemp(prefix=".skill-install-", dir=root))
    try:
        for rel, content in files.items():
            path = staging.joinpath(*_safe_file(rel).parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (staging / "source.json").write_text(json.dumps({"source": source, "identifier": identifier},
                                                      ensure_ascii=False, indent=2), encoding="utf-8")
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    config["installed_extensions"]["skills"].append(str((target / "SKILL.md").relative_to(config["home"])))
    return json.dumps({"id": name, "path": str(target), "source": source, "identifier": identifier,
                       "files": sorted(files), "enabled_for_agents": False}, ensure_ascii=False)
