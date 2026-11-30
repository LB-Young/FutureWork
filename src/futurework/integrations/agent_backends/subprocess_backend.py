"""Execute bounded local Agent CLIs with explicit arguments and scoped input."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Awaitable, Callable
from uuid import uuid5, NAMESPACE_URL

from .base import AgentBackendError, AgentBackendResult, AgentRequest
from futurework.kinds import CODEX, OPENCLAW, CLAUDE_CODE, PROCESS, CLI


class SubprocessBackend:
    """Dispatch Codex, OpenClaw or JSON-line process profiles."""

    def __init__(self, kind: str, profile: dict):
        self.kind = kind
        self.profile = profile

    def trace_input(self, request: AgentRequest) -> dict:
        """Return the exact CLI prompt and bounded history used for this turn."""
        history = request.history[-self.profile.get("history_messages", 20):]
        prompt = (f"你是{request.name}。职责：{request.role}。仅依据以下当前会话材料完成请求。\n"
                  + "\n".join(f"{item.get('speaker', item.get('from', '消息'))}: {item.get('text', '')}"
                              for item in history)
                  + f"\n当前请求：{request.prompt}")
        session_id = str(uuid5(NAMESPACE_URL, f"futurework:{request.agent_id}:{request.scope_type}:{request.scope_id}"))
        return {"prompt": prompt, "message": request.prompt, "history": history,
                "scope_id": request.scope_id, "session_id": session_id}

    def _binary(self) -> str:
        name = self.profile.get("executable", {CODEX: "codex", OPENCLAW: "openclaw",
                                                CLAUDE_CODE: "claude"}.get(self.kind))
        if not name or not (path := shutil.which(name)):
            raise RuntimeError(f"{self.kind} executable is unavailable: {name}")
        return path

    def _environment(self, binary: str) -> dict[str, str]:
        allowed = self.profile.get("environment", ["PATH", "HOME", "LANG", "TMPDIR"])
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        node_bin = self.profile.get("node_bin") or (str(Path(binary).parent) if self.kind == OPENCLAW else None)
        if node_bin:
            env["PATH"] = f"{node_bin}:{env.get('PATH', '')}"
        return env

    async def health(self) -> dict:
        binary = self._binary()
        command = [binary, *(self.profile.get("health_arguments", ["config", "validate"] if self.kind == OPENCLAW else ["--version"]))]
        process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.PIPE, env=self._environment(binary))
        stdout, stderr = await asyncio.wait_for(process.communicate(), self.profile.get("health_timeout_seconds", 10))
        detail = stderr.decode(errors="replace").strip() or stdout.decode(errors="replace").strip()
        return {"ok": process.returncode == 0, "version": stdout.decode(errors="replace").strip()[:1000] if process.returncode == 0 else "",
                "error": detail[-1000:] if process.returncode else "",
                "turn_probed": False}

    async def run(self, request: AgentRequest) -> str:
        return (await self.run_detailed(request)).text

    async def run_detailed(self, request: AgentRequest,
                           approval: Callable[[dict], Awaitable[bool]] | None = None) -> AgentBackendResult:
        """Return a bounded answer and complete captured CLI output for diagnosis."""
        binary = self._binary()
        transport_input = self.trace_input(request)
        history = transport_input["history"]
        prompt = transport_input["prompt"]
        if len(prompt) > self.profile.get("max_input_chars", 40000):
            raise ValueError("external Agent input exceeds configured limit")
        timeout = self.profile.get("timeout_seconds", 120)
        workdir = Path(self.profile.get("workdir", tempfile.gettempdir())).expanduser().resolve()
        if not workdir.is_dir():
            raise ValueError(f"external Agent workdir does not exist: {workdir}")
        with tempfile.TemporaryDirectory(prefix="futurework-agent-") as temporary:
            result_file = Path(temporary) / "last.txt"
            if self.kind == CODEX:
                sandbox = self.profile.get("sandbox", "read-only")
                if sandbox not in {"read-only", "workspace-write"}:
                    raise ValueError("Codex sandbox must be read-only or workspace-write")
                command = [binary, "exec", "--skip-git-repo-check", "-s", sandbox, "-C", str(workdir),
                           "-o", str(result_file)]
                if self.profile.get("model"):
                    command += ["-m", self.profile["model"]]
                command.append(prompt)
            elif self.kind == OPENCLAW:
                session = transport_input["session_id"]
                command = [binary, "agent", "--local", "--json", "--session-id", session,
                           "--timeout", str(timeout), "--message", prompt]
                if self.profile.get("openclaw_agent_id"):
                    command += ["--agent", self.profile["openclaw_agent_id"]]
            elif self.kind == CLAUDE_CODE:
                mode = self.profile.get("permission_mode", "dontAsk")
                if mode not in {"plan", "dontAsk", "default", "acceptEdits"}:
                    raise ValueError("unsupported Claude Code permission mode")
                command = [binary, "-p", "--output-format", "json",
                           "--permission-mode", mode, "--no-session-persistence", prompt]
            elif self.kind == CLI:
                values = {key: str(transport_input[key]) for key in ("prompt", "message", "scope_id", "session_id")}
                command = [binary, *(self._expand_argument(arg, values) for arg in self.profile["arguments"])]
            else:
                command = [binary, *self.profile.get("arguments", [])]
            process = await asyncio.create_subprocess_exec(*command, cwd=workdir, env=self._environment(binary),
                                                            stdin=asyncio.subprocess.PIPE if self.kind == PROCESS else asyncio.subprocess.DEVNULL,
                                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            payload = json.dumps({"protocol": "futurework-agent-v1", "agent_id": request.agent_id,
                                  "scope": {"type": request.scope_type, "id": request.scope_id},
                                  "message": request.prompt, "history": history}, ensure_ascii=False).encode() + b"\n"
            try:
                if self.kind == PROCESS and self.profile.get("approval_protocol") == "jsonl-v1":
                    stdout, stderr = await asyncio.wait_for(
                        self._exchange_process(process, payload, approval), timeout)
                else:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(payload if self.kind == PROCESS else None), timeout)
            except asyncio.TimeoutError as error:
                process.kill()
                partial_stdout, partial_stderr = await process.communicate()
                raise AgentBackendError(f"{self.kind} timed out", {
                    "stdout": partial_stdout.decode(errors="replace"),
                    "stderr": partial_stderr.decode(errors="replace"),
                    "exit_code": process.returncode}) from error
            transport_output = {"stdout": stdout.decode(errors="replace"),
                                "stderr": stderr.decode(errors="replace"),
                                "exit_code": process.returncode}
            limit = self.profile.get("max_output_bytes", 1000000)
            if len(stdout) > limit or len(stderr) > limit:
                raise AgentBackendError(f"{self.kind} output exceeds configured limit", transport_output)
            if process.returncode:
                detail = stderr.decode(errors="replace")[-500:]
                if self.kind == CLAUDE_CODE:
                    try:
                        detail = str(json.loads(stdout.decode()).get("result", detail))[:500]
                    except (ValueError, TypeError):
                        pass
                raise AgentBackendError(f"{self.kind} failed (exit {process.returncode}): {detail}", transport_output)
            if self.kind == CODEX:
                answer = result_file.read_text(encoding="utf-8") if result_file.exists() else ""
            elif self.kind == CLI:
                raw = stdout.decode(errors="replace").strip()
                if self.profile.get("response_format", "text") == "json":
                    try:
                        value = json.loads(raw)
                        for key in self.profile.get("response_path", "text").split("."):
                            value = value[key]
                        answer = value
                    except (ValueError, TypeError, KeyError) as error:
                        raise AgentBackendError("external CLI returned invalid JSON response", transport_output) from error
                else:
                    answer = raw
            else:
                try:
                    raw = stdout.decode().strip()
                    result = json.loads(raw if self.kind in {OPENCLAW, CLAUDE_CODE} else raw.splitlines()[-1])
                except (ValueError, IndexError) as error:
                    raise AgentBackendError(f"{self.kind} returned invalid JSON", transport_output) from error
                if self.kind == OPENCLAW:
                    if result.get("status") in {"error", "failed"}:
                        raise AgentBackendError("OpenClaw reported a failed Agent turn", transport_output)
                    payloads = result.get("result", {}).get("payloads", result.get("payloads", []))
                    answer = "\n".join(part.get("text", "") for part in payloads if isinstance(part, dict))
                    if not answer:
                        answer = result.get("text", "")
                elif self.kind == CLAUDE_CODE:
                    if result.get("is_error"):
                        raise AgentBackendError("Claude Code reported a failed Agent turn", transport_output)
                    answer = result.get("result", "")
                else:
                    answer = result.get("text", "")
            if not isinstance(answer, str) or not answer.strip():
                raise AgentBackendError(f"{self.kind} returned no answer", transport_output)
            return AgentBackendResult(answer.strip()[:self.profile.get("max_answer_chars", 50000)],
                                      {**transport_output, "answer": answer})

    @staticmethod
    def _expand_argument(argument: str, values: dict[str, str]) -> str:
        """Substitute only known fields in one argv element, without a shell."""
        for key, value in values.items():
            argument = argument.replace("{" + key + "}", value)
        return argument

    async def _exchange_process(self, process, payload: bytes,
                                approval: Callable[[dict], Awaitable[bool]] | None) -> tuple[bytes, bytes]:
        """Exchange JSONL approval requests with a cooperative external Agent."""
        process.stdin.write(payload)
        await process.stdin.drain()
        lines = []
        stderr_task = asyncio.create_task(process.stderr.read())
        while line := await process.stdout.readline():
            lines.append(line)
            try:
                event = json.loads(line)
            except ValueError as error:
                raise AgentBackendError("external Agent emitted invalid JSONL", {"stdout": b"".join(lines).decode(errors="replace")}) from error
            if event.get("type") != "approval_request":
                continue
            if not isinstance(event.get("id"), str) or not isinstance(event.get("description"), str):
                raise AgentBackendError("external Agent approval request is incomplete", {"event": event})
            permitted = await approval(event) if approval is not None else False
            process.stdin.write((json.dumps({"type": "approval_decision", "id": event["id"],
                                             "decision": "approve" if permitted else "reject"}) + "\n").encode())
            await process.stdin.drain()
        process.stdin.close()
        stderr = await stderr_task
        await process.wait()
        return b"".join(lines), stderr
