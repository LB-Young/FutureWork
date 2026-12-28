"""Read-only local viewer. Keep offsets, never a second copy of the trace corpus."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

LOGS = ("group_queries", "turns", "model_calls", "tool_calls", "external_calls", "compactions")
SECRET = re.compile(r"api[-_]?key|authorization|password|secret|access_token|refresh_token|cookie", re.I)


def redact(value):
    if isinstance(value, dict):
        return {k: "***" if SECRET.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"(?i)bearer\s+[\w.~-]+|sk-[\w-]{12,}", "***", value)
    return value


@dataclass(slots=True)
class Entry:
    path: Path
    offset: int
    at: str
    run: str
    actor: str
    scope: str
    kind: str
    query_id: str
    sequence: int
    metadata: dict | None

    @classmethod
    def parse(cls, event, path, offset):
        kind = str(event.get("type", ""))
        metadata = None
        if kind == "group_start":
            metadata = {"name": redact(str(event.get("group_name", ""))),
                        "query": redact(str(event.get("query", "")))[:160],
                        "mode": str(event.get("mode", ""))}
        elif kind == "group_end" and isinstance(event.get("response"), dict):
            metadata = {"partial": bool(event["response"].get("failed"))}
        elif kind == "group_error":
            metadata = {"cancelled": event.get("error_type") == "CancelledError"}
        return cls(path, offset, str(event.get("created_at", "")), str(event["run_id"]),
                   str(event.get("actor_id", "")), str(event.get("scope", "")), kind,
                   str(event.get("query_id", "")), event.get("sequence", 0), metadata)


class TraceIndex:
    def __init__(self, home):
        self.root = home / "memory"
        self.files = {}
        self.lock = Lock()

    def scan(self):
        paths = {p for folder in ("assistant", "agents/*", "teams/*") for name in LOGS
                 for p in self.root.glob(f"{folder}/{name}.jsonl")
                 if p.is_file() and p.resolve() == p.absolute()}
        for path in self.files.keys() - paths:
            del self.files[path]
        for path in paths:
            info = path.stat()
            inode, offset, rows, stamp = self.files.get(path, (None, 0, [], None))
            if inode == info.st_ino and stamp == (info.st_size, info.st_mtime_ns):
                continue
            if inode != info.st_ino or info.st_size <= offset:
                offset, rows = 0, []
            with path.open("rb") as stream:
                stream.seek(offset)
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        break
                    start, offset = offset, stream.tell()
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(event, dict) or not event.get("run_id"):
                        continue
                    rows.append(Entry.parse(event, path, start))
            self.files[path] = info.st_ino, offset, rows, (info.st_size, info.st_mtime_ns)

    def read(self, selected, groups=False):
        with self.lock:
            self.scan()
            rows = [row for _, _, entries, _ in self.files.values() for row in entries
                    if (row.query_id if groups else row.path.name != "group_queries.jsonl")]
            if selected is not None:
                matches = [r for r in rows if (r.query_id if groups else r.run) == selected]
                if not matches:
                    raise HTTPException(404)
                events = []
                for row in sorted(matches, key=lambda r: r.sequence if groups else r.at):
                    with row.path.open("rb") as stream:
                        stream.seek(row.offset)
                        event = json.loads(stream.readline())
                    if event.get("query_id" if groups else "run_id") == selected:
                        events.append(redact(event))
                return events

            runs = {}
            states = ({"group_start": "未结束", "group_end": "完成", "group_error": "异常"}
                      if groups else {"turn_start": "未结束", "turn_end": "完成", "turn_error": "异常"})
            for row in sorted(rows, key=lambda r: r.at):
                key = row.query_id if groups else row.run
                run = runs.setdefault(key, dict(id=key, actor=row.actor, scope=row.scope,
                                                start=row.at, count=0, state="历史"))
                run.update(last=row.at, count=run["count"] + 1)
                if row.kind in states:
                    run["state"] = states[row.kind]
                if groups and row.metadata:
                    run.update(row.metadata)
                    if run.get("partial"):
                        run["state"] = "部分失败"
                    if run.get("cancelled"):
                        run["state"] = "已取消"
            return list(reversed(runs.values()))


def create_monitor(home: Path):
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    index = TraceIndex(home)

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        return response

    @app.get("/")
    def page():
        return FileResponse(Path(__file__).with_name("monitor.html"))

    @app.get("/runs")
    def runs():
        return index.read(None)

    @app.get("/runs/{key}")
    def detail(key: str):
        return index.read(key)

    @app.get("/groups")
    def groups():
        return index.read(None, groups=True)

    @app.get("/groups/{key}")
    def group_detail(key: str):
        return index.read(key, groups=True)

    return app
