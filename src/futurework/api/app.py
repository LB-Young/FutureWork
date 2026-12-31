"""Assemble the local Agent Team API, workflows, and packaged web application."""

import asyncio
import base64
import binascii
import hashlib
import json
import re
from contextlib import asynccontextmanager, suppress
from html import escape
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import markdown
from markdown.extensions.toc import TocExtension

from futurework.config import WEB_DIRECTORY, database_path, load_config
from futurework.abilities.tools.schedule import ScheduleStore
from futurework.database import Database
from futurework.config_store.writer import ConfigStore
from futurework.contexts.store import MemoryStore
from futurework.contexts.types import ScopeKey
from futurework.home import ensure_home
from futurework.runtime.run_params import RunParams
from futurework.runtime.task_runtime import RequestConflict, TaskRuntime
from futurework.services.execution_modes import execution_modes
from futurework.services.agent_service import AgentService, AgentServiceError
from futurework.services.group_service import GroupService, GroupServiceError
from futurework.services.message_service import MessageService
from futurework.services.model_config_service import ModelConfigService
from futurework.workers.task_worker import TaskRecoveryWorker
from futurework.kinds import ASSISTANT, FRIEND, TEAM, CONTROLLED, NATIVE
from futurework.integrations.model_gateway.local_discovery import LocalModelDiscovery


def new_id() -> str:
    return str(uuid4())


class MessageInput(BaseModel):
    client_message_id: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1)


class AgentInput(BaseModel):
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    model: str | None = None
    tools: list[str] | None = None
    skills: list[str] | None = None
    workflows: list[str] | None = None
    mcp: list[str] | None = None
    capabilities: dict[str, float] | None = None


class AgentPatch(BaseModel):
    expected_version: int
    model: str
    tools: list[str]
    approval: bool
    skills: list[str] | None = None
    workflows: list[str] | None = None
    mcp: list[str] | None = None


class DecisionInput(BaseModel):
    decision: str


class ProviderInput(BaseModel):
    id: str
    adapter: str = "openai_chat"
    base_url: str
    api_key: str = ""
    approve_key_change: bool = False


class ModelConfigInput(BaseModel):
    alias: str
    provider: str
    remote_id: str
    context_window: int
    max_output_tokens: int | None
    supports_tools: bool = True
    model_type: str = "text"


class JevModelInput(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    url: str = Field(min_length=1, max_length=500)


class DefaultModelInput(BaseModel):
    alias: str


class GroupInput(BaseModel):
    name: str = Field(min_length=1)
    member_ids: list[str] = Field(min_length=1)
    mode: str = CONTROLLED


class GroupSettingsInput(GroupInput):
    mode: str = Field(...)


class ReadInput(BaseModel):
    message_id: str


class ImageUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    media_type: str
    data_base64: str


class VideoUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    media_type: str
    data_base64: str


class WorkflowInput(BaseModel):
    input: str = Field(min_length=1)


def scheduled_target(job: dict, database: Database, config: dict) -> dict:
    """Resolve an active scheduled destination, including legacy assistant jobs."""
    kind = job.get("target_kind", ASSISTANT)
    target_id = job.get("target_id", ASSISTANT)
    if kind == ASSISTANT and target_id == ASSISTANT:
        return {"id": ASSISTANT, "kind": ASSISTANT, "name": config["ui"]["assistant_name"]}
    if kind == FRIEND:
        friend = database.agent(target_id)
        if friend and friend["status"] == "active":
            return {**friend, "kind": FRIEND}
    if kind == TEAM:
        group = database.group(target_id)
        if group and group["status"] == "active":
            return {**group, "kind": TEAM}
    raise ValueError("scheduled destination is unavailable")


async def dispatch_scheduled_request(job: dict, database: Database, config: dict,
                                     task_runtime: TaskRuntime) -> None:
    """Submit a due job to its selected Agent or Team runtime."""
    target = scheduled_target(job, database, config)
    params = RunParams.from_platform("schedule", target, job["prompt"],
                                     f"schedule:{job['id']}:{job['last_run_at']}")
    result = await task_runtime.handle(params)
    if result.status == "failed":
        raise RuntimeError("scheduled request failed")


def create_app(home: str | Path | None = None, db_path: str | Path | None = None,
               *, include_web: bool = True, source: str = "web") -> FastAPI:
    user_home = ensure_home(home)
    config = load_config(user_home)
    local_models = LocalModelDiscovery(config, user_home)
    config_store = ConfigStore(user_home)
    database = Database(database_path(config, user_home, Path(db_path) if db_path else None))
    database.initialize(config)
    model_service = ModelConfigService(user_home, config, database)
    memory_store = MemoryStore(user_home, config["memory"], config["ui"]["assistant_name"])
    memory_store.ensure_profiles()
    with database.transaction() as connection:
        memory_store.sync(connection)
    database.journal = memory_store
    app = FastAPI(title="FutureWork API", version="0.0.1", docs_url="/docs/api")
    app.state.config = config
    app.state.database = database
    app.state.memory_store = memory_store
    app.state.home = user_home
    docs_navigation = json.loads(WEB_DIRECTORY.joinpath("docs-nav.json").read_text(encoding="utf-8"))["sections"]
    doc_pages = [page for section in docs_navigation for page in section["pages"]]
    pages_by_slug = {page["slug"]: page for page in doc_pages}

    def page_url(slug: str) -> str:
        return "/docs" if slug == "overview" else f"/docs/guide/{slug}"

    def documentation_page(slug: str) -> HTMLResponse:
        """Render one bundled manual chapter with its cross-page navigation."""
        page = pages_by_slug.get(slug)
        if page is None:
            raise HTTPException(404, "documentation page not found")
        source = WEB_DIRECTORY.joinpath("docs", f"{slug}.md").read_text(encoding="utf-8")
        def heading_slug(value: str, separator: str) -> str:
            """Keep Chinese heading text in stable, readable fragment IDs."""
            words = re.sub(r"[^\w\s-]", "", value.casefold())
            return re.sub(r"\s+", separator, words).strip(separator)

        renderer = markdown.Markdown(extensions=[TocExtension(slugify=heading_slug), "tables", "fenced_code", "sane_lists"])
        article = renderer.convert(source)
        template = WEB_DIRECTORY.joinpath("docs.html").read_text(encoding="utf-8")
        navigation = "".join(
            f'<div class="nav-group"><h2>{escape(section["title"])}</h2>' + "".join(
                f'<a class="nav-page{" active" if item["slug"] == slug else ""}" '
                f'href="{page_url(item["slug"])}">{escape(item["title"])}</a>'
                for item in section["pages"]) + "</div>"
            for section in docs_navigation)
        position = doc_pages.index(page)
        adjacent = "".join(
            f'<a href="{page_url(item["slug"])}"><small>{label}</small>{escape(item["title"])}</a>'
            for label, item in (("上一篇", doc_pages[position - 1]) if position else ("", None),
                                ("下一篇", doc_pages[position + 1]) if position + 1 < len(doc_pages) else ("", None))
            if item is not None)
        html = (template.replace("{{DOC_TITLE}}", escape(page["title"]))
                .replace("{{DOC_NAV}}", navigation)
                .replace("{{DOC_ADJACENT}}", adjacent)
                .replace("{{DOC_TOC}}", renderer.toc)
                .replace("{{DOC_CONTENT}}", article))
        return HTMLResponse(html)

    @app.get("/docs", include_in_schema=False)
    def user_manual():
        return documentation_page("overview")

    @app.get("/docs/guide/{slug}", include_in_schema=False)
    def guide_page(slug: str):
        return documentation_page(slug)

    @app.get("/docs/external-agents", include_in_schema=False)
    def external_agent_manual():
        return RedirectResponse(page_url("external-agent-cookbook"), status_code=307)

    def get_conversation(conversation_id: str) -> dict:
        if conversation_id == ASSISTANT:
            return {"id": ASSISTANT, "name": config["ui"]["assistant_name"], "kind": ASSISTANT}
        agent = database.agent(conversation_id)
        if agent and agent["status"] == "active":
            return {**agent, "kind": FRIEND}
        group = database.group(conversation_id)
        if group and group["status"] == "active":
            return {**group, "kind": TEAM}
        raise HTTPException(404, "conversation not found")

    message_service = MessageService(database)
    agent_service = AgentService(database, config, config_store, message_service, memory_store)
    group_service = GroupService(database, config, config_store, memory_store)

    @app.exception_handler(AgentServiceError)
    @app.exception_handler(GroupServiceError)
    async def service_error(request: Request, error: AgentServiceError | GroupServiceError):
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    task_runtime = TaskRuntime(database=database, config=config,
                               message_service=message_service, agent_service=agent_service,
                               group_service=group_service, memory_store=memory_store)
    app.state.task_runtime = task_runtime
    agent_runtime = task_runtime.agent
    recovery_worker = TaskRecoveryWorker(database, config, message_service, task_runtime)
    scheduler = ScheduleStore(user_home, config["schedule"])

    async def scheduled_request(job: dict) -> None:
        await dispatch_scheduled_request(job, database, config, task_runtime)

    async def schedule_loop() -> None:
        while True:
            await scheduler.run_due(scheduled_request)
            await asyncio.sleep(config["schedule"]["poll_seconds"])

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        schedule_task = asyncio.create_task(schedule_loop())
        recovery_task = asyncio.create_task(recovery_worker.recover())
        try:
            yield
        finally:
            schedule_task.cancel()
            recovery_task.cancel()
            with suppress(asyncio.CancelledError):
                await schedule_task
            with suppress(asyncio.CancelledError):
                await recovery_task

    app.router.lifespan_context = lifespan

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok", "model_provider": config["model"]["provider"]}

    @app.get("/api/v1/bootstrap")
    async def bootstrap():
        await local_models.refresh()
        pending_approval_count = len(agent_service.pending_approvals())
        return {
            "agents": [{**agent, "extensions": config["agent_extensions"].get(agent["id"], {}), "execution_kind": config["agent_execution"].get(agent["id"], {}).get("kind", "native")}
                       for agent in database.agents()], "assistant": agent_service.assistant(), "groups": database.groups(),
            "ui": config["ui"], "default_model": config["model"]["default_model"],
            "models": [a for a, m in config["models"]["models"].items() if m.get("model_type", "text") in {"text", "vision"}],
            "model_labels": {alias: ("Ollama · " + model["remote_id"] if alias.startswith("ollama_auto_") else
                                     "LM Studio · " + model["remote_id"] if alias.startswith("lmstudio_auto_") else alias)
                             for alias, model in config["models"]["models"].items()},
            "local_model_discovery": local_models.status,
            "tools": config["permissions"]["available_tools"],
            "assistant_tools": list(dict.fromkeys([*config["permissions"]["available_tools"],
                                                     "delegate_task", "manage_running_tasks", "manage_friend", "manage_team", "find_friends_and_teams"])),
            "ability_engineer_tools": list(dict.fromkeys([*config["permissions"]["available_tools"], "provision_ability"])),
            "model_provider": config["model"]["provider"],
            "pending_approval_count": pending_approval_count,
            "extensions": config["installed_extensions"],
        }

    @app.get("/api/v1/models/config")
    async def model_catalog(rescan: bool = False):
        await local_models.refresh(force=rescan)
        return {**model_service.catalog(), "discovery": local_models.status}

    @app.put("/api/v1/models/providers")
    def save_model_provider(body: ProviderInput):
        try:
            return model_service.save_provider(body.id, body.adapter, body.base_url,
                                               key=body.api_key, approve_key_change=body.approve_key_change)
        except PermissionError as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.put("/api/v1/models/aliases")
    def save_model_alias(body: ModelConfigInput):
        try:
            return model_service.save_model(**body.model_dump())
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.delete("/api/v1/models/aliases/{alias}")
    def delete_model_alias(alias: str):
        try:
            return model_service.delete_model(alias)
        except KeyError as error:
            raise HTTPException(404, str(error.args[0])) from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.delete("/api/v1/models/providers/{provider_id}")
    def delete_model_provider(provider_id: str):
        try:
            return model_service.delete_provider(provider_id)
        except KeyError as error:
            raise HTTPException(404, str(error.args[0])) from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.put("/api/v1/models/defaults/{kind}")
    def set_capability_default(kind: str, body: DefaultModelInput):
        try:
            return model_service.set_capability(kind, body.alias)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.put("/api/v1/models/jev")
    def set_jev_model(body: JevModelInput):
        try:
            return model_service.set_jev(body.model, body.url)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.put("/api/v1/models/default")
    def set_default_model(body: DefaultModelInput):
        try:
            return model_service.set_default(body.alias)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/v1/extensions")
    def extensions():
        return config["installed_extensions"]

    @app.post("/api/v1/workflows/{workflow_id}/runs", status_code=201)
    async def run_workflow(workflow_id: str, body: WorkflowInput):
        """Execute a bounded declarative workflow through existing Agent runtimes."""
        try:
            return await task_runtime.run_workflow(workflow_id, body.input)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/v1/agents")
    def agents():
        return database.agents()

    @app.get("/api/v1/agents/{agent_id}")
    def agent(agent_id: str):
        result = agent_service.assistant() if agent_id == ASSISTANT else database.agent(agent_id)
        if not result:
            raise HTTPException(404, "agent not found")
        return {**result, "extensions": config["agent_extensions"].get(agent_id, {})}

    @app.get("/api/v1/agents/{agent_id}/execution-mode")
    def read_mode(agent_id: str):
        if not database.agent(agent_id):
            raise HTTPException(404, "agent not found")
        try:
            return execution_modes(config, config_store, agent_id)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.put("/api/v1/agents/{agent_id}/execution-mode")
    def update_mode(agent_id: str, body: dict[str, str]):
        if not database.agent(agent_id):
            raise HTTPException(404, "agent not found")
        try:
            if not body or body.keys() - {"mode", "model"}:
                raise ValueError("请指定执行模式或模型")
            return execution_modes(config, config_store, agent_id, body.get("mode"), body.get("model"))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/v1/agents/{agent_id}/health")
    async def agent_health(agent_id: str):
        """Probe a configured external backend without running a user task."""
        record = database.agent(agent_id)
        if not record:
            raise HTTPException(404, "agent not found")
        backend = agent_runtime.backends.for_agent(agent_id)
        if backend is None:
            return {"agent_id": agent_id, "kind": "native", "ok": True, "model_probed": False}
        try:
            status = await backend.health()
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError) as error:
            status = {"ok": False, "error": f"{type(error).__name__}: {error}"}
        return {"agent_id": agent_id, "kind": config["agent_execution"][agent_id]["kind"], **status}

    @app.post("/api/v1/agents", status_code=201)
    def create_agent(body: AgentInput):
        return agent_service.create_agent(body.name, body.role, model=body.model,
                                          tools=body.tools, skills=body.skills,
                                          workflows=body.workflows, mcp=body.mcp,
                                          capabilities=body.capabilities)

    @app.patch("/api/v1/agents/{agent_id}")
    def patch_agent(agent_id: str, body: AgentPatch):
        return agent_service.patch_agent(agent_id, body.model_dump())

    @app.get("/api/v1/conversations")
    def conversations():
        return [{"id": ASSISTANT, "kind": ASSISTANT, "name": config["ui"]["assistant_name"]}] + [
            {"id": item["id"], "kind": FRIEND, "name": item["name"]} for item in database.agents()
        ] + [{"id": item["id"], "kind": TEAM, "name": item["name"]} for item in database.groups()]

    @app.post("/api/v1/groups", status_code=201)
    def create_group(body: GroupInput):
        return group_service.create(body.name, body.member_ids, body.mode)

    @app.put("/api/v1/groups/{group_id}")
    def update_group(group_id: str, body: GroupSettingsInput):
        return group_service.update(group_id, body.model_dump())

    @app.get("/api/v1/conversations/{conversation_id}/messages")
    def messages(conversation_id: str, view: Literal["latest", "all", "stages"] | None = None):
        """Keep the bounded API default, with explicit full-history views for the chat UI."""
        conversation = get_conversation(conversation_id)
        if view is None:
            return database.messages(conversation_id, config["server"]["message_history_limit"])
        scope = ScopeKey(conversation["kind"], conversation_id)
        if view == "latest":
            return database.context_messages(scope)
        return memory_store.history_view(scope, database.messages(conversation_id, -1), view)

    @app.post("/api/v1/conversations/{conversation_id}/compact")
    async def compact_conversation(conversation_id: str):
        """Summarize only this session, independently of automatic token thresholds."""
        conversation = get_conversation(conversation_id)
        scope = ScopeKey(conversation["kind"], conversation_id)
        if conversation_id in agent_runtime.active:
            raise HTTPException(409, "当前会话正在执行任务，请结束后再压缩")
        native = scope.kind == FRIEND and config["agent_execution"].get(conversation_id, {}).get("kind", NATIVE) == NATIVE
        alias = conversation["model"] if native else config["assistant"]["model"]["id"]
        actor = conversation_id if native else ASSISTANT
        with agent_runtime.track_activity(conversation_id):
            history = database.context_messages(scope)
            try:
                result = await agent_runtime.compactor.manual(scope, actor, alias, history)
            except Exception as error:
                raise HTTPException(502, f"压缩失败（{type(error).__name__}），请检查模型配置后重试") from error
            if result["status"] == "compacted":
                with database.transaction() as connection:
                    database.emit(connection, "context.compacted", {"conversation_id": conversation_id})
            return result

    @app.post("/api/v1/images", status_code=201)
    def upload_image(body: ImageUpload):
        """Store a small image in the user workspace for visual model tools."""
        allowed = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
        if body.media_type not in allowed or len(body.data_base64) > config["media"]["max_image_bytes"] * 2:
            raise HTTPException(422, "不支持的图片类型或文件过大")
        try:
            content = base64.b64decode(body.data_base64, validate=True)
        except binascii.Error as error:
            raise HTTPException(422, "图片编码无效") from error
        if not content or len(content) > config["media"]["max_image_bytes"]:
            raise HTTPException(422, "图片为空或超出大小限制")
        signatures = {"image/png": content.startswith(b"\x89PNG\r\n\x1a\n"),
                      "image/jpeg": content.startswith(b"\xff\xd8\xff"),
                      "image/webp": content.startswith(b"RIFF") and content[8:12] == b"WEBP",
                      "image/gif": content.startswith((b"GIF87a", b"GIF89a"))}
        if not signatures[body.media_type]:
            raise HTTPException(422, "图片内容与声明的类型不符")
        target = user_home / "workspace" / "uploads" / f"{uuid4().hex}{allowed[body.media_type]}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return {"path": str(target.relative_to(user_home / "workspace"))}

    @app.post("/api/v1/videos", status_code=201)
    def upload_video(body: VideoUpload):
        """Store a bounded local video for keyframe analysis or editing."""
        allowed = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
        if body.media_type not in allowed or len(body.data_base64) > config["media"]["max_video_bytes"] * 2:
            raise HTTPException(422, "不支持的视频类型或文件过大")
        try:
            content = base64.b64decode(body.data_base64, validate=True)
        except binascii.Error as error:
            raise HTTPException(422, "视频编码无效") from error
        if not content or len(content) > config["media"]["max_video_bytes"]:
            raise HTTPException(422, "视频为空或超出大小限制")
        valid = content.startswith(b"\x1a\x45\xdf\xa3") if body.media_type == "video/webm" else content[4:8] == b"ftyp"
        if not valid:
            raise HTTPException(422, "视频内容与声明的类型不符")
        target = user_home / "workspace" / "uploads" / f"{uuid4().hex}{allowed[body.media_type]}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return {"path": str(target.relative_to(user_home / "workspace"))}

    @app.get("/api/v1/artifacts/{kind}/{filename}")
    def artifact(kind: str, filename: str):
        """Expose generated media and validated uploads to the local conversation UI."""
        if kind not in {"media", "outputs", "uploads"} or filename != Path(filename).name or not filename:
            raise HTTPException(404, "artifact not found")
        if kind == "uploads" and not re.fullmatch(r"[0-9a-f]{32}\.(?:png|jpg|webp|gif|mp4|mov|webm)", filename):
            raise HTTPException(404, "artifact not found")
        root = {"media": user_home / "data" / "media", "outputs": user_home / "workspace" / "outputs",
                "uploads": user_home / "workspace" / "uploads"}[kind]
        path = (root / filename).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise HTTPException(404, "artifact not found")
        return FileResponse(path, filename=filename, content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/api/v1/conversations/{conversation_id}/messages", status_code=202)
    async def send_message(conversation_id: str, body: MessageInput):
        conversation = get_conversation(conversation_id)
        params = RunParams.from_platform(source, conversation, body.body, body.client_message_id)
        if not params.message or len(params.message) > config["limits"]["max_message_chars"]:
            raise HTTPException(422, "message is empty or too long")
        try:
            result = await task_runtime.handle(params)
        except RequestConflict as error:
            raise HTTPException(409, str(error)) from error
        return result.as_response()

    @app.post("/api/v1/conversations/{conversation_id}/read")
    def mark_read(conversation_id: str, body: ReadInput):
        get_conversation(conversation_id)
        with database.transaction() as connection:
            requested = connection.execute("SELECT rowid FROM messages WHERE id=? AND conversation_id=?", (body.message_id, conversation_id)).fetchone()
            if not requested:
                raise HTTPException(404, "message not found")
            current = connection.execute("SELECT messages.rowid FROM read_marks JOIN messages ON messages.id=read_marks.message_id WHERE read_marks.conversation_id=?", (conversation_id,)).fetchone()
            if current and current["rowid"] >= requested["rowid"]:
                return {"status": "ok"}
            connection.execute("INSERT INTO read_marks VALUES (?, ?) ON CONFLICT(conversation_id) DO UPDATE SET message_id=excluded.message_id",
                               (conversation_id, body.message_id))
            database.emit(connection, "inbox.updated", {"conversation_id": conversation_id})
        return {"status": "ok"}

    @app.get("/api/v1/inbox")
    def inbox(view: str = "recent"):
        if view not in {"recent", "all", "approvals"}:
            raise HTTPException(422, "invalid inbox view")
        return database.inbox(config, view)

    @app.get("/api/v1/approvals")
    def approvals():
        return agent_service.pending_approvals()

    @app.post("/api/v1/approvals/{approval_id}/decision")
    def decide(approval_id: str, body: DecisionInput):
        return agent_service.decide_approval(approval_id, body.decision)

    @app.get("/api/v1/tasks/{task_id}")
    def task(task_id: str):
        with database.transaction() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                raise HTTPException(404, "task not found")
            steps = [dict(item) for item in connection.execute("SELECT * FROM task_steps WHERE task_id=?", (task_id,))]
            return {**dict(row), "steps": steps}

    @app.post("/api/v1/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str):
        try:
            return task_runtime.agent.delegation_service.cancel(task_id)
        except ValueError as error:
            raise HTTPException(404 if str(error) == "task not found" else 409, str(error)) from error

    @app.get("/api/v1/activity")
    async def active_conversations():
        """Snapshot live conversation IDs without exposing prompts or persisted task history."""
        return sorted(agent_runtime.active)

    @app.get("/api/v1/events")
    async def events(request: Request, after: int = 0):
        async def stream():
            sequence = max(0, after)
            idle = 0.0
            previous = None
            previous_speakers = None
            previous_progress = None
            while not await request.is_disconnected():
                active = sorted(agent_runtime.active)
                if active != previous:
                    previous = active
                    yield f"event: activity.snapshot\ndata: {json.dumps(active)}\n\n"
                progress = agent_runtime.execution_snapshot()
                if progress != previous_progress:
                    previous_progress = progress
                    yield f"event: execution.progress\ndata: {json.dumps(progress)}\n\n"
                speakers = task_runtime.team.active_speakers()
                if speakers != previous_speakers:
                    previous_speakers = speakers
                    yield f"event: group.speakers\ndata: {json.dumps(speakers)}\n\n"
                found = database.events_after(sequence, config["server"]["event_batch_size"])
                for event in found:
                    sequence = event["sequence"]
                    yield f"id: {sequence}\nevent: {event['type']}\ndata: {event['payload']}\n\n"
                if found:
                    idle = 0.0
                else:
                    idle += config["server"]["event_poll_seconds"]
                    if idle >= config["server"]["event_heartbeat_seconds"]:
                        yield ": heartbeat\n\n"
                        idle = 0.0
                await asyncio.sleep(config["server"]["event_poll_seconds"])
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    if include_web:
        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        def web_index():
            # Recompute on navigation so a running server also picks up local edits.
            def versioned_asset(match):
                path = match.group(2)
                digest = hashlib.sha256((WEB_DIRECTORY / path).read_bytes()).hexdigest()[:16]
                return f'{match.group(1)}"{path}?v={digest}"'

            template = (WEB_DIRECTORY / "index.html").read_text(encoding="utf-8")
            html = re.sub(r'(src=|href=)"([\w/-]+(?:\.[\w-]+)*\.(?:css|js))"', versioned_asset, template)
            return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=str(WEB_DIRECTORY), html=True), name="frontend")
    return app
