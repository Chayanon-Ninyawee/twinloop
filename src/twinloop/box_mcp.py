"""Runs INSIDE the box, loaded by box_helper.py: twinloop's MCP client.

    helper -> run(args) -> JSON-RPC, one message per line -> the server's stdin
                        <- its stdout; the end of its stderr is kept for errors

A server is a program in the box like any other: it has what a command there
has, and ends with the box. What it says ends up in an answer, which is only
data (see box_helper.py); mcpservers.py checks it again outside.

The client offers the server nothing: no files, no model, no questions to the
user. Only the standard library, and nothing from twinloop.
"""

import base64
import binascii
import contextlib
import json
import os
import select
import signal
import subprocess
import threading
import time

VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")  # those that begin with `initialize`
MODERN = "2026-07-28"  # this one has no beginning: each request says who asks
CLIENT = {"name": "twinloop", "version": "1"}

START = 30.0            # seconds to start and list its tools
PING = 5.0              # ... for a sign of life after a call took too long
WRITE = 10.0            # ... to take a message from us
MAX_CALLS = 8           # at once, for each server
MAX_LINE = 10 << 20     # bytes of one message
MAX_LIST = 2 << 20      # characters of the whole list of tools
MAX_PAGES = 50
MAX_TOOLS = 500         # looked at; fewer are used
MAX_TEXT = 60_000       # characters of an answer
MAX_IMAGE = 3_500_000   # bytes, as in box_helper.py
KEPT = 4000             # bytes of what it prints as errors
PICTURES = ((b"\x89PNG", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"), (b"RIFF", "image/webp"))


class Problem(Exception):
    pass


class Late(Exception):
    pass


class Refused(Exception):
    """The server answered with an error."""

    def __init__(self, error):
        error = error if isinstance(error, dict) else {}
        self.code = error.get("code")
        super().__init__(str(error.get("message") or "no reason given")[:2000])


class Turn:
    """One request of the helper: it can be cancelled at any moment."""

    def __init__(self):
        self.cancelled = False
        self.event = threading.Event()


class Server:
    def __init__(self, name, command, run):
        self.name, self.command, self.run = name, command, run  # run: how often it was started in this box
        self.dead = ""  # why it ended
        self.modern = False
        self.ids = 0
        self.waiting = {}  # id of a request -> its answer, once there
        self.lock = threading.Lock()
        self.writing = threading.Lock()
        self.calls = threading.Semaphore(MAX_CALLS)
        self.gone = threading.Event()
        self.said = b""
        self.noise = ""  # the first line on stdout that is no message
        self.proc = subprocess.Popen(["/bin/bash", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0, start_new_session=True)
        os.set_blocking(self.proc.stdin.fileno(), False)
        self.errors = threading.Thread(target=self._errors, daemon=True)
        self.errors.start()
        threading.Thread(target=self._read, daemon=True).start()

    # -- its process -------------------------------------------------------------------

    def _errors(self):
        with contextlib.suppress(OSError, ValueError):
            while data := os.read(self.proc.stderr.fileno(), 65536):
                self.said = (self.said + data)[-KEPT:]

    def _read(self):
        fd, buffer, why = self.proc.stdout.fileno(), bytearray(), ""
        try:
            while not why:
                if not select.select([fd], [], [], 0.5)[0]:
                    if self.proc.poll() is not None:  # a program it left running can hold the pipe open
                        break
                    continue
                data = os.read(fd, 1 << 20)
                if not data:
                    break
                old = len(buffer)
                buffer += data
                if buffer.find(b"\n", old) >= 0:
                    *lines, rest = bytes(buffer).split(b"\n")
                    buffer = bytearray(rest)
                    for line in lines:
                        if len(line) <= MAX_LINE:
                            self._take(line)
                        else:
                            why = f"it sent a message of more than {MAX_LINE >> 20} MB"
                if len(buffer) > MAX_LINE:
                    why = f"it sent a message of more than {MAX_LINE >> 20} MB"
        except Exception as exc:  # whatever it sent: nobody may wait for ever
            why = f"what it sent can't be read ({type(exc).__name__})"
        self.end(why)

    def end(self, why=""):
        """It's over, for all who wait. why: twinloop's reason; empty: it ended by itself."""
        code = None
        if not why:
            with contextlib.suppress(subprocess.TimeoutExpired):
                code = self.proc.wait(1)
        with contextlib.suppress(OSError):
            os.killpg(self.proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(5)
        self.errors.join(0.5)
        if not why:
            why = "it closed its output" if code is None else f"it was ended by signal {-code}" if code < 0 else f"it ended with exit code {code}"
        with self.lock:
            if not self.dead:
                self.dead = why
        self.gone.set()
        for slot in list(self.waiting.values()):
            slot["turn"].event.set()

    def last_words(self):
        said = self.said.decode("utf-8", "replace").strip() or self.noise
        return f". The last it printed:\n{said[-2000:]}" if said else ""

    def over(self):
        return Problem(f"the MCP server {self.name} stopped: {self.dead}{self.last_words()}")

    # -- messages ------------------------------------------------------------------------

    def _take(self, line):
        if not line.strip():
            return
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict):
            self.noise = self.noise or line[:500].decode("utf-8", "replace")
            return
        n, method = msg.get("id"), msg.get("method")
        if isinstance(method, str):
            if isinstance(n, (int, str)):  # it asks for something: we have nothing for it
                back = {"result": {}} if method == "ping" else {"error": {"code": -32601, "message": "this client doesn't offer that"}}
                with contextlib.suppress(Problem):
                    self.send({"jsonrpc": "2.0", "id": n, **back})
            return
        slot = self.waiting.get(n) if isinstance(n, int) else None
        if slot is not None and "msg" not in slot:
            slot["msg"] = msg
            slot["turn"].event.set()

    def send(self, msg):
        rest = memoryview(json.dumps(msg).encode() + b"\n")
        fd, until = self.proc.stdin.fileno(), time.monotonic() + WRITE
        with self.writing:
            while rest:
                if self.dead:
                    raise self.over()
                try:
                    rest = rest[os.write(fd, rest[:65536]):]
                except BlockingIOError:
                    if time.monotonic() > until:  # half a message is out: nothing can follow it
                        self.end(f"it didn't read what it was sent for {WRITE:.0f} seconds")
                        raise self.over() from None
                    select.select([], [fd], [], 0.2)
                except OSError:  # it's ending: the reader knows how in a moment
                    if not self.gone.wait(3):
                        self.end("it closed its input")
                    raise self.over() from None

    def ask(self, turn, method, params, seconds):
        """The result of one request. Raises Late, Refused or Problem."""
        if self.modern:
            params = {**params, "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientInfo": CLIENT,
                                          "io.modelcontextprotocol/clientCapabilities": {}}}
        with self.lock:
            self.ids += 1
            n = self.ids
            slot = self.waiting[n] = {"turn": turn}
        turn.event.clear()
        try:
            self.send({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
            until = time.monotonic() + seconds
            while "msg" not in slot:
                if self.dead:
                    raise self.over()
                left = until - time.monotonic()
                if left <= 0 or turn.cancelled:
                    if method not in ("initialize", "server/discover"):
                        self.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": n, "reason": "no longer needed"}})
                    if turn.cancelled:
                        raise Problem("stopped")
                    raise Late
                turn.event.wait(min(left, 1))
                turn.event.clear()
        finally:
            self.waiting.pop(n, None)
        msg = slot["msg"]
        if "error" in msg:
            raise Refused(msg["error"])
        if not isinstance(msg.get("result"), dict):
            raise Problem(f"the MCP server {self.name} sent an answer without a result")
        return msg["result"]

    # -- what twinloop asks for ------------------------------------------------------------

    def hello(self, turn, until):
        left = lambda: until - time.monotonic()  # noqa: E731
        try:
            said = self.ask(turn, "initialize", {"protocolVersion": VERSIONS[-1], "capabilities": {}, "clientInfo": CLIENT}, left())
        except Refused as no:  # only the newer kind of server does that
            self.modern = True
            try:
                known = self.ask(turn, "server/discover", {}, left()).get("supportedVersions")
            except Refused:
                known = None
            if not isinstance(known, list) or MODERN not in known:
                raise Problem(f"the MCP server {self.name} refused to start talking: {no}") from None
            return
        version = said.get("protocolVersion")
        if version not in VERSIONS:
            raise Problem(f"the MCP server {self.name} speaks version {str(version)[:40]!r} of the protocol, which twinloop doesn't know")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tools(self, turn, until):
        out, cursor, seen, size = [], None, set(), 0
        for _ in range(MAX_PAGES):
            try:
                page = self.ask(turn, "tools/list", {} if cursor is None else {"cursor": cursor}, until - time.monotonic())
            except Refused as no:
                if no.code == -32601 and not out:  # it has none at all
                    return [], False
                raise Problem(f"the MCP server {self.name} didn't list its tools: {no}") from None
            for t in page.get("tools") if isinstance(page.get("tools"), list) else ():
                if not isinstance(t, dict):
                    continue
                t = {k: t.get(k) for k in ("name", "description", "inputSchema")}
                size += len(json.dumps(t))
                if size > MAX_LIST:
                    raise Problem(f"the list of tools of the MCP server {self.name} is longer than {MAX_LIST >> 20} MB")
                out.append(t)
            cursor = page.get("nextCursor")
            if len(out) >= MAX_TOOLS:
                return out[:MAX_TOOLS], cursor is not None or len(out) > MAX_TOOLS
            if not isinstance(cursor, str) or cursor in seen:
                return out, False
            seen.add(cursor)
        return out, True


def cut(text):
    if len(text) <= MAX_TEXT:
        return text
    half = MAX_TEXT // 2
    return f"{text[:half]}\n\n[... {len(text) - 2 * half} characters left out ...]\n\n{text[-half:]}"


def picture(item):
    data = item.get("data")
    if not isinstance(data, str) or len(data) > MAX_IMAGE * 4 // 3 + 4:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    return next(({"image": data, "type": kind} for first, kind in PICTURES if raw.startswith(first)), None)


def content(result):
    """Its answer as text, at most one picture, and whether the tool says it failed."""
    if result.get("resultType") not in (None, "complete"):
        raise Problem("the tool wants to ask something back, which twinloop doesn't offer")
    texts, image = [], {}
    items = result.get("content")
    for c in items if isinstance(items, list) else ():
        kind = c.get("type") if isinstance(c, dict) else None
        if kind == "text":
            texts.append(str(c.get("text", "")))
        elif kind == "image":
            found = None if image else picture(c)
            image = image or found or {}
            if found is None:
                texts.append("[a picture was left out: only one for each answer, PNG, JPEG, GIF or WebP, up to 3.5 MB]")
        elif kind == "resource_link":
            texts.append(f"[a link: {str(c.get('name', ''))[:200]} {str(c.get('uri', ''))[:1000]}]")
        elif kind == "resource" and isinstance(c.get("resource"), dict):
            r = c["resource"]
            texts.append(r["text"] if isinstance(r.get("text"), str) else f"[a file was left out: {str(r.get('uri', ''))[:1000]}]")
        else:
            texts.append(f"[left out: {str(kind)[:40]}, which twinloop can't show]")
    if not texts and not image and result.get("structuredContent") is not None:
        texts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    return cut("\n".join(texts)), image, result.get("isError") is True


servers = {}  # name -> Server
_starting = {}  # name -> lock: calls at the same moment start it once
_turns = {}  # the helper's request id -> Turn
_all = threading.Lock()


def running(name, command, turn):
    """The server, started if it isn't running."""
    with _all:
        lock = _starting.setdefault(name, threading.Lock())
    until = time.monotonic() + START
    while not lock.acquire(timeout=0.5):
        if turn.cancelled or time.monotonic() > until:
            raise Problem("stopped" if turn.cancelled else f"the MCP server {name} is still starting")
    try:
        old = servers.get(name)
        if old is not None and not old.dead and old.command == command:
            return old
        if old is not None:
            old.end("replaced")
        new = servers[name] = Server(name, command, old.run + 1 if old else 1)
        try:
            new.hello(turn, time.monotonic() + START)
        except Late:
            new.end("it took too long to start")
            raise Problem(f"the MCP server {name} didn't answer within {START:.0f} seconds after its start{new.last_words()}") from None
        except Exception:
            new.end("it couldn't be used")
            raise
        return new
    finally:
        lock.release()


def list_tools(name, command, turn):
    s = running(name, command, turn)
    try:
        tools, more = s.tools(turn, time.monotonic() + START)
    except Late:
        s.end("it took too long to list its tools")
        raise Problem(f"the MCP server {name} didn't list its tools within {START:.0f} seconds{s.last_words()}") from None
    return {"text": json.dumps({"run": s.run, "tools": tools, "more": more})}


def call(name, command, turn, tool, inputs, seconds):
    s = running(name, command, turn)
    if not s.calls.acquire(blocking=False):
        raise Problem(f"{MAX_CALLS} calls to the MCP server {name} are running already: wait for one of them")
    try:
        text, image, failed = content(s.ask(turn, "tools/call", {"name": tool, "arguments": inputs}, seconds))
        return {"text": json.dumps({"run": s.run, "text": text, "failed": failed}), **image}
    except Refused as no:
        raise Problem(f"the MCP server {name} refused: {no}") from None
    except Late:
        try:
            s.ask(turn, "ping", {}, PING)
        except Refused:
            pass  # that's an answer too
        except Late:
            s.end("it didn't answer any more")
            raise Problem(f"no answer within {seconds:.0f} seconds, and the MCP server {name} doesn't react any more, so it was stopped. "
                          "The next call starts it again") from None
        raise Problem(f"no answer within {seconds:.0f} seconds. The call was cancelled; the MCP server {name} is still running") from None
    finally:
        s.calls.release()


def run(args, _id=None):
    turn = _turns[_id] = Turn()
    try:
        name, command = args["name"], args["command"]
        if args["action"] == "list":
            return list_tools(name, command, turn)
        return call(name, command, turn, args["tool"], args["inputs"], float(args["seconds"]))
    finally:
        _turns.pop(_id, None)


def cancel(_id):
    turn = _turns.get(_id)
    if turn is not None:
        turn.cancelled = True
        turn.event.set()
