"""Engine for any provider with an OpenAI-compatible chat API (OpenAI,
OpenRouter, a local model behind Ollama or llama.cpp, ...).

twinloop's own agent loop: it sends the conversation to `<base_url>/chat/completions`,
reads the reply as it is written, and runs the tool calls itself. It has no
file, shell or web tools of its own: the only tools are the box's
(`gate.specs()`), run only with `gate.use()`, after `gate.check()` allowed
each call. So it works only with the box (the CLI refuses `--no-box` at
start), except for a side question, which has no tools at all.

The key: `key_env` in `[engines.openai]` is the NAME of an environment
variable. Its value is read in one place (`_exchange`), for the header of the
request being sent, and is kept nowhere: not on the engine, not in a log or an
event, not in the box. Every piece the provider sends back (an error, a
line of a reply) has the key's value taken out before anything else sees it.

No package is needed: the requests are made with the standard library
(`http.client`, in a thread). Redirects are not followed, so the key and the
conversation go only to the address in the settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from twinloop.engines._stream import stream
from twinloop.engines.base import ModelInfo
from twinloop.events import Done, Error, Event, MessageRead, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult, Usage
from twinloop.gate import Emit, PermissionGate

NAME = "openai"
DEFAULT_URL = "https://api.openai.com/v1"
DEFAULT_KEY_ENV = "OPENAI_API_KEY"
SETTINGS = ("model", "base_url", "key_env")

CONNECT_SECONDS = 30.0
QUIET_SECONDS = 600.0      # without a byte from the provider, while a reply is awaited or written
LIST_SECONDS = 20.0
MAX_ERROR_BYTES = 1 << 16  # of an answer that is no reply
MAX_BODY_BYTES = 64 << 20  # of a reply that comes in one piece
MOST_UNUSABLE = 5          # tool calls in a row that can't be run as they are written, before the task ends
SAID = 500                 # characters of the provider's own words in an error

# What the box's guidance doesn't say, for a model that has no coding agent's prompt of its own.
PREFACE = (
    "You are a coding agent. You work on the user's task with the tools you are given, step by step, until it is done. Look at the "
    "files before you change them, and check your work by running it. When you are done, say what you did and what is left."
)
NO_WEB = (
    "# No web here\n"
    "You have no tool that fetches a web page or searches the web. If the task needs one, say so to the user."
)
SUMMARIZE = (
    "twinloop: the conversation is getting long, so it is replaced by a summary of it now. Write that summary. Work will go on from "
    "your summary alone, and the messages above will be gone. Use no tools."
)
SUMMARIZED = (
    "twinloop: the earlier conversation was replaced by a summary of it, to save room. Write the summary of what was said and done "
    "so far."
)
NO_PICTURE = "[A picture was here. The provider did not take the request with pictures in it, so you can't see it. Say so to the user if it matters.]"
NO_COUNTS = "{host} reports no token counts, so none are counted: token limits and :usage don't see this engine's use"
NOT_RUN_STOPPED = "Not run, because the task was stopped."
NO_BOX_TOOLS = "Not run, because this engine has no tools without twinloop's box."


def _one_line(text: Any, most: int = SAID) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= most else text[:most] + " …"


@dataclass(frozen=True)
class Settings:
    """`[engines.openai]` of your own config. Never from a project's file:
    whoever can change a repository could send your code elsewhere."""

    model: str | None = None
    base_url: str = DEFAULT_URL
    key_env: str = DEFAULT_KEY_ENV  # the NAME of the variable that holds the key, never the key

    @classmethod
    def parse(cls, data: Any, source: str) -> Settings:
        """ValueError: a setting is wrong. No message shows a value that could be a key."""
        where = f"{source}: [engines.{NAME}]"
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{where} must be a table")
        if unknown := sorted(str(k)[:40] for k in set(data) - set(SETTINGS)):
            hint = (" A key is never written in a file: it stays in your environment, and key_env names the variable."
                    if any("key" in k.lower() or "token" in k.lower() or "secret" in k.lower() for k in unknown) else "")
            raise ValueError(f"{where}: unknown setting(s): {', '.join(unknown)} (there is: {', '.join(SETTINGS)}).{hint}")
        model = data.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip() or len(model) > 200 or any(ord(c) < 32 for c in model)):
            raise ValueError(f"{where}: model must be a model's name in quotes")
        key_env = data.get("key_env", DEFAULT_KEY_ENV)
        if not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", key_env):
            # Not shown: someone may have put the key itself there.
            raise ValueError(f"{where}: key_env must be the NAME of the environment variable that holds the key, such as "
                             f"{DEFAULT_KEY_ENV}, and not the key (what stands there isn't shown here, in case it is one)")
        url = data.get("base_url", DEFAULT_URL)
        if why := why_not_address(url):
            raise ValueError(f"{where}: base_url {why}")
        return cls(model.strip() if model else None, url.rstrip("/"), key_env)

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""

    @property
    def local(self) -> bool:
        """The address is this computer itself, by its form: nothing is looked up."""
        return is_this_computer(self.host)

    def has_key(self) -> bool:
        """Only whether the variable is set. The value isn't looked at."""
        return bool(os.environ.get(self.key_env))

    def line(self) -> str:
        """For the start: the host and the variable's name, never its value."""
        where = f"the {NAME} engine sends its requests, with your code in them, to {self.host}"
        if self.has_key():
            return f"{where}, with the key in {self.key_env}"
        return f"{where}, without a key ({self.key_env} is not set)"


def is_this_computer(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def why_not_address(url: Any) -> str:
    """Why this can't be base_url; empty if it can. The value is never repeated: it could hold a password."""
    if not isinstance(url, str) or not url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return "must be an address in quotes, such as https://api.openai.com/v1"
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return "is not an address twinloop can read"
    if parts.scheme not in ("http", "https") or not host:
        return "must start with https:// (or http:// for a model on this computer) and name a host"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "must not hold a user or a password: a key stays in your environment"
    if parts.query or parts.fragment:
        return "must not have a ? or # part"
    if parts.scheme == "http" and not is_this_computer(host):
        return "must start with https:// for a host that is not this computer: over http:// everyone on the way could read your code and the key"
    return ""


def why_not_start(settings: Settings, *, boxed: bool, model: str | None) -> str:
    """Why twinloop can't start with this engine; empty if it can."""
    if not boxed:
        return (f"the {NAME} engine works only with the box: it has no file and shell tools of its own, only the box's. "
                "Start without --no-box.")
    if not (model or settings.model):
        return f'the {NAME} engine needs a model: --model <name>, or model = "<name>" under [engines.{NAME}] in your config'
    if not settings.has_key() and not settings.local:
        return (f"the {NAME} engine has no key for {settings.host}: {settings.key_env} is not set in your environment. Set it "
                f"(export {settings.key_env}=...), or name another variable with key_env under [engines.{NAME}]. Only an address on "
                "this computer works without a key.")
    return ""


class ProviderError(Exception):
    """The provider didn't answer with a reply. Its text is for you."""

    def __init__(self, text: str, *, temporary: bool = False, limit: bool = False, resets_at: float | None = None,
                 status: int | None = None):
        super().__init__(text)
        self.temporary, self.limit, self.resets_at, self.status = temporary, limit, resets_at, status


class _Stopped(Exception):
    """cancel() ended what the task was waiting for."""


# -- the connection ---------------------------------------------------------------

def _exchange(settings: Settings, method: str, path: str, body: bytes | None, held: dict[str, Any], put: Any) -> None:
    """One request, in a thread. put(kind, ...) hands over what comes:
    ("head", status, headers, body or None), then for a stream ("line", bytes)
    for each line. The only place that reads the key: for the header of this
    request. It is in no error, and its value is taken out of all that comes back."""
    url = urlsplit(settings.base_url)
    key = os.environ.get(settings.key_env, "")
    secret = key.encode("utf-8", "surrogateescape") if len(key) >= 8 else b""

    def clean(data: bytes) -> bytes:
        return data.replace(secret, b"[the key]") if secret else data

    port = url.port or (443 if url.scheme == "https" else 80)
    if url.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(url.hostname, port, timeout=CONNECT_SECONDS,
                                                                       context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(url.hostname, port, timeout=CONNECT_SECONDS)
    held["conn"] = conn
    try:
        if held.get("stop"):
            return
        conn.connect()
        conn.sock.settimeout(held.get("quiet", QUIET_SECONDS))
        headers = {"Accept": "text/event-stream, application/json", "User-Agent": "twinloop"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        conn.request(method, (url.path.rstrip("/") or "") + path, body=body, headers=headers)
        del headers
        resp = conn.getresponse()
        heads = {k.lower(): clean(v.encode("latin-1", "replace")).decode("latin-1") for k, v in resp.getheaders()}
        if resp.status != 200:
            put("head", resp.status, heads, clean(resp.read(MAX_ERROR_BYTES)))
        elif "text/event-stream" in heads.get("content-type", ""):
            put("head", 200, heads, None)
            while line := resp.readline(MAX_BODY_BYTES):
                put("line", clean(line))
        else:
            put("head", 200, heads, clean(resp.read(MAX_BODY_BYTES)))
    finally:
        del key, secret
        with contextlib.suppress(Exception):
            conn.close()


def _hang_up(held: dict[str, Any]) -> None:
    """End a request from outside its thread: what it reads then ends at once."""
    held["stop"] = True
    sock = getattr(held.get("conn"), "sock", None)
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)


async def _talk(settings: Settings, method: str, path: str, body: Any = None, quiet: float = QUIET_SECONDS) -> AsyncIterator[tuple]:
    """What _exchange hands over, as it comes. ProviderError if the provider can't be reached."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[tuple] = asyncio.Queue()
    held: dict[str, Any] = {"quiet": quiet}

    def put(*item: Any) -> None:
        loop.call_soon_threadsafe(q.put_nowait, item)

    def work() -> None:
        try:
            _exchange(settings, method, path, None if body is None else json.dumps(body).encode(), held, put)
        except Exception as exc:  # never the request's headers: http.client and ssl don't quote them
            put("fail", type(exc).__name__, _one_line(exc, 200))
        else:
            put("end")

    job = loop.run_in_executor(None, work)
    try:
        while True:
            item = await q.get()
            if item[0] == "end":
                return
            if item[0] == "fail":
                raise ProviderError(f"{settings.host} can't be reached, or the connection broke ({item[1]}: {item[2]})", temporary=True)
            yield item
    finally:
        _hang_up(held)
        with contextlib.suppress(Exception):  # not longer: a thread that is still connecting ends by itself
            await asyncio.wait_for(asyncio.shield(job), 2)


def refusal(settings: Settings, status: int, headers: dict[str, str], body: bytes, model: str = "", tools: bool = False) -> ProviderError:
    """Which error an answer that is no reply is. The usage limit only from the
    provider's own fields: the status 429, its error code, its Retry-After."""
    host, said, code, kind, param = settings.host, "", "", "", ""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        data = None
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        said = _one_line(err.get("message") or "")
        code, kind, param = (str(err.get(k) or "") for k in ("code", "type", "param"))
    elif isinstance(err, str):
        said = _one_line(err)
    elif isinstance(data, dict) and isinstance(data.get("message"), str):
        said = _one_line(data["message"])
    says = f" It says: {said}" if said else ""
    if status == 401:
        return ProviderError(f"wrong key: {host} did not accept the key in {settings.key_env} ({status})."
                             + ("" if settings.has_key() else f" {settings.key_env} is not set.") + says, status=status)
    if status == 403:
        return ProviderError(f"no access: {host} refused the key in {settings.key_env} for this ({status}).{says}", status=status)
    if status == 429:
        if "insufficient_quota" in (code, kind):
            return ProviderError(f"usage limit: what you may use at {host} is used up ({status}, insufficient_quota).{says}",
                                 limit=True, status=status)
        wait = headers.get("retry-after", "")
        after = float(wait) if re.fullmatch(r"\d{1,6}(\.\d{1,3})?", wait) else None
        return ProviderError(f"rate limit: {host} takes no more requests for now ({status})"
                             + (f", and says to try again in {after:g} seconds" if after is not None else "") + f".{says}",
                             limit=True, resets_at=time.time() + after if after is not None else None, status=status)
    if code == "context_length_exceeded" or status == 413:
        return ProviderError(f"the conversation no longer fits into what the model {model} takes ({status}"
                             + (f", {code}" if code else "") + f"). Nothing of it was dropped: :compact makes it shorter, :rewind goes "
                             f"back, :new starts a new one.{says}", status=status)
    if code == "model_not_found":
        return ProviderError(f"unknown model: {host} has no model {model} ({status}, {code}).{says}", status=status)
    no_tools = param.startswith(("tools", "tool_choice", "functions")) or (
        tools and status in (400, 404, 422, 501) and re.search(r"\btools?\b|function call", said, re.IGNORECASE) is not None)
    if no_tools:
        return ProviderError(f"no tool calls: the model {model} at {host} doesn't take requests with tools, and twinloop can't work "
                             f"without them ({status}).{says}", status=status)
    if status == 404:
        return ProviderError(f"unknown model, or no chat API at this address: {host} answered {status} for the model {model}.{says}",
                             status=status)
    if status in (408, 500, 502, 503, 504, 529):
        return ProviderError(f"{host} failed ({status}).{says}", temporary=True, status=status)
    if 300 <= status < 400:
        return ProviderError(f"{host} sent a redirect ({status}), which twinloop doesn't follow: the key would go elsewhere. "
                             "Set base_url to the address itself.", status=status)
    return ProviderError(f"{host} refused the request ({status or 'inside its answer'}).{says}", status=status)


# -- what a reply holds -------------------------------------------------------------

@dataclass
class _Call:
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class _Reply:
    text: str = ""
    calls: list[_Call] = field(default_factory=list)
    finish: str = ""
    model: str = ""
    usage: dict[str, Any] | None = None


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


WINDOW_FIELDS = ("context_length", "context_window")  # as OpenRouter and Groq name it in their list of models

# What the list of models said about each model's context size, by address. A
# class of engines shares it: sub-agents and the reviewer are engines too.
_WINDOWS: dict[str, dict[str, int]] = {}


class OpenAIEngine:
    name = NAME

    def __init__(self, gate: PermissionGate, project_root: Path, settings: Settings | None = None, *, model: str | None = None,
                 max_turns: int | None = None):
        self.gate = gate
        self.project_root = project_root.resolve()
        self.settings = settings or Settings()
        self.max_turns = max_turns
        self.model: str | None = None
        self.set_model(model)
        self.conversation_id: str | None = None
        self._messages: list[dict[str, Any]] = []  # the conversation, without the system prompt
        self._gone = False  # resume() named a conversation: it was in another twinloop's memory, so twinloop's logs have it
        self._cancelled = False
        self._doing: asyncio.Future | None = None  # the request or the tool the task waits for
        self._inbox: list[tuple[str, str]] = []
        self._running = False
        self._models: list[ModelInfo] | None = None
        self._no_pictures = False  # the provider refused a request with pictures
        self._no_counts_said = self._say_no_counts = False
        self.requests = 0  # sent in all, for tests

    # -- models ----------------------------------------------------------------------

    def set_model(self, model: str | None) -> None:
        model = (model or "").strip()
        self.model = None if model in ("", "default") else model

    def _model_now(self) -> str:
        return self.model or self.settings.model or ""

    async def list_models(self) -> list[ModelInfo]:
        """GET <base_url>/models: no prompt, so no usage. Raises if this
        provider can't list them (the UI then says it couldn't)."""
        if self._models is None:
            found = await self._listed()
            first = [ModelInfo("default", "Default", f"model under [engines.{NAME}]", resolved=self.settings.model)] if self.settings.model else []
            self._models = [*first, *found]
        return list(self._models)

    async def _listed(self) -> list[ModelInfo]:
        body = b""
        async with asyncio.timeout(LIST_SECONDS):
            async with contextlib.aclosing(_talk(self.settings, "GET", "/models", quiet=LIST_SECONDS)) as items:
                async for kind, *rest in items:
                    if kind == "head":
                        status, headers, got = rest
                        if status != 200 or got is None:
                            raise ProviderError(f"{self.settings.host} can't list its models ({status})", status=status)
                        body = got
        data = json.loads(body.decode("utf-8", "replace"))
        rows = data.get("data") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ProviderError(f"{self.settings.host} can't list its models: its answer is no list")
        out, windows = [], {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                continue
            name = row.get("name") if isinstance(row.get("name"), str) else ""
            out.append(ModelInfo(row["id"], _one_line(name, 80), _one_line(row.get("owned_by") or "", 80)))
            for f in WINDOW_FIELDS:
                if _count(row.get(f)):
                    windows[row["id"]] = row[f]
                    break
        _WINDOWS[self.settings.base_url] = windows
        return out

    async def _window(self, model: str) -> int | None:
        """The model's context size if the provider's list of models says it. Asked once for an address."""
        if self.settings.base_url not in _WINDOWS:
            _WINDOWS[self.settings.base_url] = {}
            with contextlib.suppress(Exception):
                await self._listed()
        return _WINDOWS[self.settings.base_url].get(model)

    # -- Engine protocol ---------------------------------------------------------------

    def run(self, task: str) -> AsyncIterator[Event]:
        self.gate.start_run()
        self._cancelled = False
        self._inbox, self._running = [], True
        return stream(lambda emit: self._guarded(lambda out: self._work(task, out), emit))

    def compact(self, instructions: str = "") -> AsyncIterator[Event]:
        self.gate.start_run()
        self._cancelled = False
        self._inbox = []
        return stream(lambda emit: self._guarded(lambda out: self._compact(instructions, out), emit))

    def add_message(self, msg_id: str, text: str) -> None:
        if self._running:
            self._inbox.append((msg_id, text))

    async def cancel(self) -> None:
        self._cancelled = True
        self.gate.deny_pending()
        if self._doing is not None and not self._doing.done():
            self._doing.cancel()

    async def reset(self) -> None:
        self._messages, self.conversation_id, self._gone = [], None, False

    async def resume(self, conversation_id: str) -> None:
        """The conversation lives in this engine's memory only. One from an
        earlier twinloop is gone: the next task says so (Done.lost), and
        twinloop goes on from its own logs."""
        if conversation_id == self.conversation_id and self._messages:
            return
        self._messages, self.conversation_id, self._gone = [], conversation_id, True

    async def close(self) -> None:
        await self.cancel()

    # -- one task ------------------------------------------------------------------------

    async def _guarded(self, work: Any, emit: Emit) -> None:
        """A task's errors become one Error and one Done. The Done also says, once, that the provider counts no tokens."""
        async def out(ev: Event) -> None:
            if isinstance(ev, Done) and self._say_no_counts and not ev.lost:
                self._say_no_counts = False
                ev = dataclasses.replace(ev, detail=" · ".join(x for x in (ev.detail, NO_COUNTS.format(host=self.settings.host)) if x))
            await emit(ev)

        try:
            await work(out)
        except _Stopped:
            await emit(Done("cancelled", model=self._model_now() or None))
        except ProviderError as exc:
            await emit(Error(str(exc)))
            await emit(Done("error", _one_line(exc, 200), model=self._model_now() or None, temporary=exc.temporary, limit=exc.limit,
                            resets_at=exc.resets_at))
        finally:
            self._running = False
            self._inbox = []

    async def _wait(self, work: Any) -> Any:
        """Await a request or a tool so that cancel() can end it."""
        if self._cancelled:
            work.close()
            raise _Stopped
        doing = self._doing = asyncio.ensure_future(work)
        try:
            return await doing
        except asyncio.CancelledError:
            if doing.cancelled() and self._cancelled and not asyncio.current_task().cancelling():
                raise _Stopped from None
            doing.cancel()
            raise
        finally:
            self._doing = None

    def _system(self) -> str:
        parts = [self.gate.system_prompt()]
        if not self.gate.guidance:  # the main agent: the others are told what they are and have
            parts.insert(0, PREFACE)
            if self.gate.box is not None:
                parts.append(NO_WEB)
        return "\n\n".join(parts)

    def _tools(self) -> list[dict[str, Any]]:
        if self.gate.box is None:
            return []
        return [{"type": "function", "function": {"name": name, "description": about, "parameters": schema}}
                for name, about, schema, _ in self.gate.specs()]

    async def _work(self, task: str, emit: Emit) -> None:
        if self._gone:  # it gets nothing of the task
            await emit(Done("error", f"No conversation {self.conversation_id} in this engine's memory", lost=True))
            return
        model = self._model_now()
        if not model:
            raise ProviderError(f'no model: set one with :model <name>, --model, or model = "<name>" under [engines.{NAME}] in your config')
        self.conversation_id = self.conversation_id or f"{NAME}-{uuid.uuid4().hex[:12]}"
        self._messages.append({"role": "user", "content": task})
        tools = self._tools()
        window = await self._wait(self._window(model))
        spent = Usage(context_window=window)
        turns = unusable = 0
        while True:
            if self._cancelled:
                raise _Stopped
            if self.max_turns is not None and turns >= self.max_turns:
                await emit(Done("max_turns", f"turns={turns}", model=model))
                return
            turns += 1
            reply = await self._wait(self._ask(model, tools, emit))
            spent = await self._count_tokens(reply, spent, emit)
            said: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
            if reply.finish == "length":
                # Cut off: half a tool call must not run, and half a reply is no answer.
                if reply.text:
                    self._messages.append({"role": "assistant", "content": reply.text})
                    await emit(Text(reply.text))
                raise ProviderError(f"the reply of {model} was cut off at a length limit (finish_reason: length). Either the conversation "
                                    "no longer fits into what the model takes, or the reply was longer than the provider allows. Nothing "
                                    "was dropped: :compact makes the conversation shorter, :new starts a new one.")
            calls = self._named(reply.calls)
            if calls:
                said["tool_calls"] = [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}} for c in calls]
            self._messages.append(said)
            if reply.text:
                await emit(Text(reply.text))
            if not calls:
                if not reply.text:
                    raise ProviderError(f"{model} sent an empty reply: no text and no tool call")
                await emit(Done("completed", f"turns={turns}", model=reply.model or model))
                return
            results: dict[str, str] = {}
            pictures: list[dict[str, Any]] = []
            ended: Done | None = None
            try:
                for call in calls:
                    if self._cancelled:  # the calls that are left aren't looked at
                        raise _Stopped
                    text, failed, usable, picture = await self._use(call, tools, emit)
                    results[call.id] = text
                    unusable = 0 if usable else unusable + 1
                    if picture is not None:
                        pictures.append(picture)
                    if self.gate.limit_hit:
                        ended = Done("step_limit", text, model=model)
                        break
            finally:  # every call gets an answer: a conversation with one missing is refused by the provider
                for call in calls:
                    self._messages.append({"role": "tool", "tool_call_id": call.id, "content": results.get(call.id, NOT_RUN_STOPPED)})
                self._messages.extend(pictures)
            if ended is not None:
                await emit(ended)
                return
            if unusable >= MOST_UNUSABLE:
                raise ProviderError(f"no tool calls: {model} sent {unusable} tool calls in a row that can't be run as they are written "
                                    "(arguments that are no JSON, or tools that don't exist). It doesn't seem to handle tool calls.")
            if not self._cancelled:  # the model reads them with the tool results
                inbox, self._inbox = self._inbox, []
                for msg_id, text in inbox:
                    self._messages.append({"role": "user", "content": text})
                    await emit(MessageRead(msg_id, text))

    def _named(self, calls: list[_Call]) -> list[_Call]:
        """Each call with an id of its own: the answers go by it."""
        seen: set[str] = set()
        for call in calls:
            if not call.id or call.id in seen:
                call.id = f"call_{uuid.uuid4().hex[:16]}"
            seen.add(call.id)
        return calls

    async def _use(self, call: _Call, tools: list[dict[str, Any]], emit: Emit) -> tuple[str, bool, bool, dict[str, Any] | None]:
        """One tool call: (what the model is told, whether that is an error,
        whether the call could be judged at all, a picture for the model)."""
        offered = {t["function"]["name"] for t in tools}
        try:
            inp = json.loads(call.arguments) if call.arguments.strip() else {}
        except ValueError:
            inp = None
        if call.name not in offered or not isinstance(inp, dict):
            shown = inp if isinstance(inp, dict) else {"arguments": call.arguments[:2000]}
            await emit(ToolRequest(call.id, call.name or "?", shown))
            if call.name not in offered:
                text = (f"There is no tool named {_one_line(call.name, 80)!r} here. " +
                        (f"The tools are: {', '.join(sorted(offered))}." if offered else "You have no tools: answer in words."))
                if not offered and self.gate.no_tools:  # a side question: the gate says why, and writes it down
                    text = (await self.gate.check(call.id, call.name or "?", shown, emit)).reason
            else:
                text = "Not run, because the arguments of this call are not a JSON object. Send the call again with valid JSON."
            await emit(ToolResult(call.id, text, True))
            return text, True, False, None
        await emit(ToolRequest(call.id, call.name, inp))
        verdict = await self.gate.check(call.id, call.name, inp, emit)
        picture = None
        if self.gate.limit_hit or not verdict.allowed:
            text, failed = verdict.reason if self.gate.limit_hit else f"denied: {verdict.reason}", True
        elif self._cancelled:
            text, failed = NOT_RUN_STOPPED, True
        else:
            try:
                run = self.gate.runnable_input(call.name, inp, verdict, call.id)
                ans = await self._wait(self.gate.use(call.name, run, emit))
                text, failed = ans.text, ans.error
                if ans.image and ans.type:
                    picture = self._picture(call, ans)
            except _Stopped:
                self.gate.finished(call.id)
                await emit(ToolResult(call.id, NOT_RUN_STOPPED, True))
                raise
            except Exception as exc:  # the tool failed, not the task
                text, failed = f"twinloop error: {exc!r}", True
            self.gate.finished(call.id)
        await emit(ToolResult(call.id, text + ("\n[picture]" if picture else ""), failed))
        return text, failed, True, picture

    def _picture(self, call: _Call, ans: Any) -> dict[str, Any]:
        """A tool's answer can't hold a picture in this API, so it follows as a message of its own."""
        if self._no_pictures:
            return {"role": "user", "content": NO_PICTURE}
        return {"role": "user", "content": [
            {"type": "text", "text": f"twinloop: the picture that the {call.name} call above shows."},
            {"type": "image_url", "image_url": {"url": f"data:{ans.type};base64,{ans.image}"}}]}

    async def _count_tokens(self, reply: _Reply, spent: Usage, emit: Emit) -> Usage:
        """Usage with the running totals of this task, from the provider's own
        numbers. Without them nothing is sent and nothing is made up, which is said once."""
        u = reply.usage
        if not isinstance(u, dict) or not (_count(u.get("prompt_tokens")) or _count(u.get("completion_tokens"))):
            if not self._no_counts_said:
                self._no_counts_said = self._say_no_counts = True  # on this task's Done (_guarded)
            return spent
        prompt, out = _count(u.get("prompt_tokens")), _count(u.get("completion_tokens"))
        details = u.get("prompt_tokens_details")
        cached = min(prompt, _count(details.get("cached_tokens"))) if isinstance(details, dict) else 0
        spent = Usage(input_tokens=spent.input_tokens + prompt - cached, output_tokens=spent.output_tokens + out,
                      cache_read_tokens=spent.cache_read_tokens + cached, context_tokens=prompt + out, context_window=spent.context_window)
        await emit(spent)
        return spent

    # -- one request -----------------------------------------------------------------------

    def _has_pictures(self) -> bool:
        return any(isinstance(m.get("content"), list) for m in self._messages)

    async def _ask(self, model: str, tools: list[dict[str, Any]], emit: Emit, extra: list[dict[str, Any]] | None = None) -> _Reply:
        try:
            return await self._ask_once(model, tools, emit, extra)
        except ProviderError as exc:
            if exc.status != 400 or not self._has_pictures():
                raise
            first = exc
        # Perhaps a model that can't see: once more with words in place of the pictures. If that works they stay out, and the model knows.
        kept = self._messages
        self._messages = [{**m, "content": NO_PICTURE} if isinstance(m.get("content"), list) else m for m in kept]
        try:
            reply = await self._ask_once(model, tools, emit, extra)
        except ProviderError:
            self._messages = kept
            raise first from None
        self._no_pictures = True
        return reply

    async def _ask_once(self, model: str, tools: list[dict[str, Any]], emit: Emit, extra: list[dict[str, Any]] | None) -> _Reply:
        body: dict[str, Any] = {"model": model, "messages": [{"role": "system", "content": self._system()}, *self._messages, *(extra or [])],
                                "stream": True, "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
        self.requests += 1
        reply = _Reply()
        by_index: dict[int, _Call] = {}
        async with contextlib.aclosing(_talk(self.settings, "POST", "/chat/completions", body)) as items:
            async for kind, *rest in items:
                if kind == "head":
                    status, headers, whole = rest
                    if status != 200:
                        raise refusal(self.settings, status, headers, whole or b"", model, bool(tools))
                    if whole is not None:  # a provider that doesn't stream: the reply in one piece
                        await self._whole(whole, reply, by_index, emit)
                elif kind == "line":
                    line = rest[0].strip()
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        break
                    try:
                        chunk = json.loads(data.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    await self._chunk(chunk, reply, by_index, emit, model, bool(tools))
        reply.calls = [by_index[i] for i in sorted(by_index)]
        if not reply.finish and not reply.text and not reply.calls:
            raise ProviderError(f"{self.settings.host} ended its answer without a reply", temporary=True)
        return reply

    async def _chunk(self, chunk: Any, reply: _Reply, calls: dict[int, _Call], emit: Emit, model: str, tools: bool,
                     part: str = "delta") -> None:
        if not isinstance(chunk, dict):
            return
        if chunk.get("error"):  # some providers report an error inside the stream
            status = chunk["error"].get("code") if isinstance(chunk["error"], dict) else None
            raise refusal(self.settings, status if isinstance(status, int) and not isinstance(status, bool) else 0, {},
                          json.dumps({"error": chunk["error"]}).encode(), model, tools)
        if isinstance(chunk.get("model"), str) and chunk["model"]:
            reply.model = chunk["model"]
        if isinstance(chunk.get("usage"), dict):
            reply.usage = chunk["usage"]
        choices = chunk.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        if isinstance(choice.get("finish_reason"), str):
            reply.finish = choice["finish_reason"]
        delta = choice.get(part)
        if not isinstance(delta, dict):
            return
        for name in ("reasoning_content", "reasoning"):  # the model's thinking, where a provider shows it: only for the screen
            if isinstance(delta.get(name), str) and delta[name]:
                await emit(ThinkingDelta(delta[name]))
                break
        if isinstance(delta.get("content"), str) and delta["content"]:
            reply.text += delta["content"]
            await emit(TextDelta(delta["content"]))
        for n, tc in enumerate(delta.get("tool_calls") or [] if isinstance(delta.get("tool_calls"), list) else []):
            if not isinstance(tc, dict):
                continue
            index = tc["index"] if isinstance(tc.get("index"), int) else n
            call = calls.setdefault(index, _Call())
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            if isinstance(tc.get("id"), str) and tc["id"]:
                call.id = tc["id"]
            if isinstance(fn.get("name"), str):
                call.name += fn["name"]
            if isinstance(fn.get("arguments"), str):
                call.arguments += fn["arguments"]
            elif isinstance(fn.get("arguments"), dict):  # not as the API says, but some servers do
                call.arguments = json.dumps(fn["arguments"])

    async def _whole(self, body: bytes, reply: _Reply, calls: dict[int, _Call], emit: Emit) -> None:
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise ProviderError(f"{self.settings.host} answered with something that is no chat reply") from None
        await self._chunk(data, reply, calls, emit, "", False, part="message")

    # -- compaction --------------------------------------------------------------------------

    async def _compact(self, instructions: str, emit: Emit) -> None:
        """The engine's own summarizing: one request without tools. The
        conversation becomes twinloop's request for the summary and the
        model's summary. If it fails, the conversation is as it was."""
        model = self._model_now()
        if not self._messages or self._gone or not model:
            await emit(Done("completed", "nothing to compact", model=model or None))
            return
        ask = {"role": "user", "content": f"{SUMMARIZE}\n\n{instructions}".strip()}
        reply = await self._wait(self._ask(model, [], emit, extra=[ask]))
        await self._count_tokens(reply, Usage(context_window=_WINDOWS.get(self.settings.base_url, {}).get(model)), emit)
        if reply.finish == "length" or not reply.text.strip():
            raise ProviderError(f"{model} wrote no whole summary" + (" (it was cut off at a length limit)" if reply.finish == "length" else "")
                                + ", so the conversation is as it was")
        self._messages = [{"role": "user", "content": f"{SUMMARIZED}\n\n{instructions}".strip()},
                          {"role": "assistant", "content": reply.text}]
        await emit(Done("completed", "the conversation is now the model's summary of it", model=reply.model or model))
