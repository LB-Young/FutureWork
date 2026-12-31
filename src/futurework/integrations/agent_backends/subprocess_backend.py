"""Execute bounded local Agent CLIs with explicit arguments and scoped input."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
from contextlib import suppress
import tempfile
from typing import Awaitable, Callable
from uuid import uuid5, NAMESPACE_URL

from .base import AgentBackendError, AgentBackendResult, AgentRequest
from futurework.kinds import PROCESS, CLI


class SubprocessBackend:
    """Execute one declarative CLI profile or the cooperative JSONL process protocol."""

    def __init__(self, kind: str, profile: dict, prompt_template: str = "{prompt}"):
        self.prompt_template = prompt_template
        self.progress = {}
        self.kind = kind
        self.profile = profile

    def trace_input(self, request: AgentRequest) -> dict:
        """Return the exact CLI prompt and bounded history used for this turn."""
        history = request.recent_history(self.profile.get("history_messages", 20))
        transcript = "\n".join(f"{item.get('speaker', item.get('from', '消息'))}: {item.get('text', '')}"
                               for item in history)
        prompt = self.prompt_template.format(name=request.name, role=request.role, history=transcript, prompt=request.prompt)
        session_id = str(uuid5(NAMESPACE_URL, f"futurework:{request.agent_id}:{request.scope_type}:{request.scope_id}"))
        return {"prompt": prompt, "message": request.prompt, "history": history,
                "scope_id": request.scope_id, "session_id": session_id}

    def _binary(self) -> str:
        name = self.profile.get("executable")
        if not name or not (path := shutil.which(name)):
            raise RuntimeError(f"{self.kind} executable is unavailable: {name}")
        return path

    def _environment(self, binary: str) -> dict[str, str]:
        allowed = self.profile.get("environment", ["PATH", "HOME", "LANG", "TMPDIR"])
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        node_bin = self.profile.get("node_bin") or (str(Path(binary).parent)
                                                    if self.profile.get("executable_dir_in_path") else None)
        if node_bin:
            env["PATH"] = f"{node_bin}:{env.get('PATH', '')}"
        return env

    async def health(self) -> dict:
        binary = self._binary()
        command = [binary, *self.profile.get("health_arguments", ["--version"])]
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
        timeout = self.profile.get("timeout_seconds", 1800)
        workdir = Path(self.profile.get("workdir", tempfile.gettempdir())).expanduser().resolve()
        if not workdir.is_dir():
            raise ValueError(f"external Agent workdir does not exist: {workdir}")
        with tempfile.TemporaryDirectory(prefix="futurework-agent-") as temporary:
            result_file = Path(temporary) / "last.txt"
            if self.kind == CLI:
                values = {key: str(transport_input[key]) for key in ("prompt", "message", "scope_id", "session_id")}
                values.update({"workdir": str(workdir), "timeout_seconds": str(timeout),
                               "output_file": str(result_file)})
                command = [binary, *(self._expand_argument(arg, values) for arg in self.profile["arguments"])]
            else:
                command = [binary, *self.profile.get("arguments", [])]
            process = await asyncio.create_subprocess_exec(*command, cwd=workdir, start_new_session=os.name == "posix", env=self._environment(binary),
                                                            stdin=asyncio.subprocess.PIPE if self.kind == PROCESS else asyncio.subprocess.DEVNULL,
                                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            payload = json.dumps({"protocol": "futurework-agent-v1", "agent_id": request.agent_id,
                                  "scope": {"type": request.scope_type, "id": request.scope_id},
                                  "message": request.prompt, "history": history}, ensure_ascii=False).encode() + b"\n"
            limit = self.profile.get("max_output_bytes", 1000000)
            buffers = {"stdout": bytearray(), "stderr": bytearray()}
            self.progress.update(stage="进程执行中", output_bytes=0)

            def capture(key, data):
                self.progress["output_bytes"] += len(data)
                buffers[key].extend(data[:max(0, limit + 1 - len(buffers[key]))])

            async def drain(key):
                stream = getattr(process, key)
                while chunk := await stream.read(16384):
                    capture(key, chunk)

            cooperative = self.kind == PROCESS and self.profile.get("approval_protocol") == "jsonl-v1"
            readers = [asyncio.create_task(drain("stderr"))]
            if not cooperative:
                readers.append(asyncio.create_task(drain("stdout")))
            try:
                async with asyncio.timeout(timeout) as timer:
                    if cooperative:
                        await self._exchange_process(process, payload, approval, timer, capture)
                    elif self.kind == PROCESS:
                        try:
                            process.stdin.write(payload)
                            await process.stdin.drain()
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        finally:
                            process.stdin.close()
                    await process.wait()
                    await asyncio.wait(readers)
                    for reader in readers:
                        reader.result()
            except (Exception, asyncio.CancelledError) as error:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    elif process.returncode is None:
                        process.kill()
                if cooperative:
                    readers.append(asyncio.create_task(drain("stdout")))
                await asyncio.gather(*readers, return_exceptions=True)
                await process.wait()
                if isinstance(error, TimeoutError):
                    raise AgentBackendError(f"{self.kind} timed out", {
                        **{k: v.decode(errors="replace") for k, v in buffers.items()},
                        "exit_code": process.returncode, "timeout_seconds": timeout}) from error
                raise
            stdout, stderr = buffers["stdout"], buffers["stderr"]
            transport_output = {"stdout": stdout.decode(errors="replace"),
                                "stderr": stderr.decode(errors="replace"),
                                "exit_code": process.returncode}
            if len(stdout) > limit or len(stderr) > limit:
                raise AgentBackendError(f"{self.kind} output exceeds configured limit", transport_output)
            if process.returncode:
                detail = (stderr or stdout).decode(errors="replace")[-500:]
                raise AgentBackendError(f"{self.kind} failed (exit {process.returncode}): {detail}", transport_output)
            if self.kind == CLI:
                if self.profile.get("response_source", "stdout") == "file":
                    if not result_file.is_file():
                        raise AgentBackendError("external CLI did not write its response file", transport_output)
                    if result_file.stat().st_size > limit:
                        raise AgentBackendError("external CLI response file exceeds configured limit", transport_output)
                    raw = result_file.read_text(encoding="utf-8")
                    transport_output["response_file"] = raw
                else:
                    raw = stdout.decode(errors="replace")
                answer = self._parse_response(raw, transport_output)
            else:
                try:
                    raw = stdout.decode().strip()
                    result = json.loads(raw.splitlines()[-1])
                except (ValueError, IndexError) as error:
                    raise AgentBackendError(f"{self.kind} returned invalid JSON", transport_output) from error
                answer = result.get("text", "")
            if not isinstance(answer, str) or not answer.strip():
                raise AgentBackendError(f"{self.kind} returned no answer", transport_output)
            return AgentBackendResult(answer.strip()[:self.profile.get("max_answer_chars", 50000)],
                                      {**transport_output, "answer": answer})

    @staticmethod
    def _field(value, path: str):
        """Read a dotted JSON object path without evaluating profile content."""
        for key in path.split("."):
            value = value[key]
        return value

    def _parse_response(self, raw: str, transport_output: dict) -> str:
        """Extract text, JSON fields, or a list of payloads according to the profile."""
        if self.profile.get("response_format", "text") == "text":
            return raw.strip()
        try:
            result = json.loads(raw)
            failure_path = self.profile.get("failure_path")
            try:
                failure_value = self._field(result, failure_path) if failure_path else None
            except (KeyError, TypeError):
                failure_value = None
            if failure_path and failure_value in self.profile.get("failure_values", [True]):
                raise AgentBackendError("external CLI reported a failed turn", transport_output)
            try:
                value = self._field(result, self.profile.get("response_path", "text"))
            except (KeyError, TypeError):
                if not self.profile.get("response_fallback_path"):
                    raise
                value = self._field(result, self.profile["response_fallback_path"])
            if isinstance(value, list):
                item_path = self.profile["response_item_path"]
                value = "\n".join(self._field(item, item_path) for item in value)
            if not value and self.profile.get("response_fallback_path"):
                value = self._field(result, self.profile["response_fallback_path"])
            return value
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise AgentBackendError("external CLI returned invalid JSON response", transport_output) from error

    @staticmethod
    def _expand_argument(argument: str, values: dict[str, str]) -> str:
        """Substitute only known fields in one argv element, without a shell."""
        for key, value in values.items():
            argument = argument.replace("{" + key + "}", value)
        return argument

    async def _exchange_process(self, process, payload: bytes,
                                approval: Callable[[dict], Awaitable[bool]] | None, timer: asyncio.Timeout, capture) -> None:
        """Exchange JSONL approval requests with a cooperative external Agent."""
        process.stdin.write(payload)
        await process.stdin.drain()
        while line := await process.stdout.readline():
            capture("stdout", line)
            try:
                event = json.loads(line)
            except ValueError as error:
                raise AgentBackendError("external Agent emitted invalid JSONL", {"stdout": line.decode(errors="replace")}) from error
            if event.get("type") != "approval_request":
                continue
            if not isinstance(event.get("id"), str) or not isinstance(event.get("description"), str):
                raise AgentBackendError("external Agent approval request is incomplete", {"event": event})
            permitted = False
            if approval is not None:
                # Charge only active process time, even across multiple approvals.
                loop = asyncio.get_running_loop()
                remaining = timer.when() - loop.time()
                timer.reschedule(None)
                permitted = await approval(event)
                timer.reschedule(loop.time() + remaining)
            process.stdin.write((json.dumps({"type": "approval_decision", "id": event["id"],
                                             "decision": "approve" if permitted else "reject"}) + "\n").encode())
            await process.stdin.drain()
        process.stdin.close()
