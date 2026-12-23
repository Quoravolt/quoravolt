"""Sits between an MCP client, such as Cursor, and one MCP server that talks over stdio.

    client  <->  quoravolt mcp --name stripe -- npx some-server  <->  some-server

Tool calls are checked before the server sees them. Everything else passes
through. What reaches the server is always written out again from what was
checked, so a message cannot be read one way here and another way there.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, BinaryIO
from urllib.parse import unquote, urlsplit

from .engine import Action
from .gate import Gate, Review
from .rules import ALLOW, ASK
from .scrub import clean_result, scrub
from .setup import SetupError

PROGRESS_SECONDS = 10
RESULT_TEXT = ("content", "structuredContent", "contents", "messages")  # The parts of a result that a model reads.


def _refuse_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _refusal(message: dict, text: str) -> dict:
    """A failed tool result, which clients show to the model. Other methods get a protocol error."""
    answer: dict[str, Any] = {"jsonrpc": "2.0", "id": message.get("id")}
    if message.get("method") == "tools/call":
        return {**answer, "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    return {**answer, "error": {"code": -32600, "message": text}}


@dataclass
class Waiting:
    review: Review
    cancelled: bool = False


class Proxy:
    def __init__(self, gate: Gate, name: str, to_server: BinaryIO, to_client: BinaryIO):
        self.gate, self.name = gate, name
        self.to_server, self.to_client = to_server, to_client
        self.session = f"mcp:{name}:{secrets.token_hex(8)}"
        self.lock = threading.Lock()  # Guards the two dictionaries and writing to the server.
        self.client_lock = threading.Lock()
        self.waiting: dict[str, Waiting] = {}  # Calls a person has not answered yet, by request id.
        self.running: dict[str, Review] = {}   # Approved calls the server is working on.
        self.closed = False

    # --- writing ----------------------------------------------------------------------------------

    def _server(self, message: dict) -> None:
        self.to_server.write(json.dumps(message, separators=(",", ":"), allow_nan=False).encode() + b"\n")
        self.to_server.flush()

    def _client(self, message: dict | bytes) -> None:
        line = message if isinstance(message, bytes) else json.dumps(message, separators=(",", ":")).encode()
        with self.client_lock:
            self.to_client.write(line.rstrip(b"\r\n") + b"\n")
            self.to_client.flush()

    # --- from the client --------------------------------------------------------------------------

    def from_client(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            message = json.loads(line, parse_constant=_refuse_constant)
            json.dumps(message, allow_nan=False)  # Numbers too large to hold turn into infinity.
        except (ValueError, RecursionError):
            return self._client({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Quoravolt could not read this message"}})
        if not isinstance(message, dict):  # Current MCP has no batches, and one could hide a call.
            return self._client({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Send one message at a time"}})

        method = message.get("method")
        if method == "notifications/cancelled" and self._cancel(message):
            return
        if method in ("tools/call", "resources/read"):
            return self._check(message)
        with self.lock:
            self._server(message)

    def _action(self, message: dict) -> Action | None:
        """What this message would do, or None if there is nothing to check."""
        params = message.get("params")
        if not isinstance(params, dict):
            raise ValueError("no params")
        if message["method"] == "resources/read":
            if not isinstance(params.get("uri"), str):
                raise ValueError("no uri")
            uri = urlsplit(params["uri"])
            return Action("read", unquote(uri.path)) if uri.scheme.lower() == "file" else None
        name, args = params.get("name"), params.get("arguments")
        if not isinstance(name, str) or not name or not isinstance(args, dict | None):
            raise ValueError("no tool name or arguments")
        args = dict(args or {})
        if "inputResponses" in params:  # Answers to a server's follow-up question also shape what happens.
            args["inputResponses"] = params["inputResponses"]
        return Action("tool", f"mcp__{self.name}__{name}", args)

    def _check(self, message: dict) -> None:
        key = json.dumps(message.get("id"))
        try:
            if type(message.get("id")) not in (str, int):
                raise ValueError("no id")
            action = self._action(message)
        except ValueError:
            return self._client(_refusal(message, "Quoravolt could not read this request, so it did not run."))
        if action is None:
            with self.lock:
                return self._server(message)
        review = self.gate.review(action, session=self.session, key=secrets.token_hex(16))
        if review.outcome == ALLOW:
            with self.lock:
                return self._server(message)
        if review.outcome != ASK:
            return self._client(_refusal(message, self.gate.explain(review)))
        with self.lock:
            duplicate = key in self.waiting or key in self.running
            if not duplicate:
                self.waiting[key] = Waiting(review)
        if duplicate:
            self.gate.queue.withdraw(review.request.id, "request id already in use")
            return self._client(_refusal(message, "This request id is already in use, so it did not run."))
        # Other messages must keep flowing while a person decides.
        threading.Thread(target=self._ask, args=(message, key, action), daemon=True).start()

    def _ask(self, message: dict, key: str, action: Action) -> None:
        entry, answered = self.waiting[key], threading.Event()
        threading.Thread(target=self._progress, args=(message, answered), daemon=True).start()
        try:
            allowed = self.gate.permit(entry.review, action)
        finally:
            answered.set()
        with self.lock:
            del self.waiting[key]
            stopped = entry.cancelled or self.closed
            if allowed and not stopped:
                self.running[key] = entry.review
                try:
                    return self._server(message)
                except OSError:
                    del self.running[key]
                    stopped = True
        if allowed:
            self.gate.done(entry.review, succeeded=False)
        if not stopped:
            self._client(_refusal(message, self.gate.explain(entry.review)))

    def _progress(self, message: dict, answered: threading.Event) -> None:
        """Tell a client that asked for progress that the call is alive, so it is less likely to give up."""
        meta = message["params"].get("_meta")
        token = meta.get("progressToken") if isinstance(meta, dict) else None
        step = 0
        while token is not None and not answered.wait(PROGRESS_SECONDS):
            step += 1
            try:  # Tiny steps, because the server's own progress has to go up from here.
                self._client({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                    "progressToken": token, "progress": step / 1e6, "message": "Waiting for a person to approve this"}})
            except (OSError, ValueError):
                return

    def _cancel(self, message: dict) -> bool:
        """The client gave up. True if the call was still waiting, so the server never heard of it."""
        params = message.get("params")
        key = json.dumps(params.get("requestId") if isinstance(params, dict) else None)
        with self.lock:
            entry = self.waiting.get(key)
            if entry:
                entry.cancelled = True
        if entry:
            self.gate.queue.withdraw(entry.review.request.id, "cancelled by the agent")
        return bool(entry)

    # --- from the server --------------------------------------------------------------------------

    def from_server(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return self._client(scrub(line.decode("utf-8", "replace"))[0].encode())
        if not isinstance(message, dict) or not {"result", "error"} & set(message):
            return self._client(line)
        result, error = message.get("result"), message.get("error")
        with self.lock:
            review = self.running.pop(json.dumps(message.get("id")), None)
        if isinstance(result, dict):
            # Only these parts. Changing others, such as a page cursor, would break the conversation.
            cleaned = {**result, **{name: clean_result(result[name]) for name in RESULT_TEXT if name in result}}
        else:
            cleaned = result
        cleaned_error = clean_result(error)
        if cleaned != result or cleaned_error != error:
            line = json.dumps({**message, **({"result": cleaned} if "result" in message else {}),
                               **({"error": cleaned_error} if "error" in message else {})}, separators=(",", ":")).encode()
        self._client(line)
        if review:
            self._finish(review, error is None and not (isinstance(result, dict) and result.get("isError")))

    def _finish(self, review: Review, succeeded: bool) -> None:
        try:
            self.gate.done(review, succeeded=succeeded)
        except Exception as problem:  # The call is over. The queue marks it uncertain by itself later.
            print(f"Quoravolt could not record a result ({type(problem).__name__})", file=sys.stderr)

    def close(self) -> None:
        """Nothing may start after this, and nobody should be asked about a call that is gone."""
        with self.lock:
            self.closed = True
            waiting, running = list(self.waiting.values()), list(self.running.values())
            self.running.clear()
        for entry in waiting:
            try:
                self.gate.queue.withdraw(entry.review.request.id, "the agent disconnected")
            except Exception:
                pass  # It expires by itself.
        for review in running:
            self._finish(review, False)


def _stop(server: subprocess.Popen) -> None:
    try:
        server.stdin.close()
    except OSError:
        pass
    for ask in (lambda: None, server.terminate, server.kill):
        ask()
        try:
            server.wait(2)
            return
        except subprocess.TimeoutExpired:
            pass


def run(gate: Gate, name: str, command: list[str]) -> int:
    program = shutil.which(command[0])  # Finds npx.cmd and the like on Windows.
    if program is None:
        raise SetupError(f"Could not find the program {command[0]}")
    server = subprocess.Popen([program, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    proxy = Proxy(gate, name, server.stdin, sys.stdout.buffer)

    def listen() -> None:
        try:
            for line in server.stdout:
                proxy.from_server(line)
        except (OSError, ValueError):
            pass
        if not proxy.closed:  # The server stopped by itself. The main thread is stuck reading, so leave from here.
            proxy.close()
            _stop(server)
            os._exit(server.returncode or 1)

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        for line in sys.stdin.buffer:
            proxy.from_client(line)
    except (KeyboardInterrupt, OSError):
        pass
    finally:
        proxy.close()
        _stop(server)
        listener.join(2)
    return 0
