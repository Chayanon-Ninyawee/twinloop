"""The openai engine (engines/openai.py), against a small scripted server on
this computer that the test makes: nothing here uses the network.

The server speaks the chat API as OpenAI documents it: a POST to
/chat/completions is answered with the next step of its script, as a stream
of `data:` lines, and GET /models lists models. It keeps every request it
got, with its headers, so a test can see what the engine sent.
"""

import asyncio
import contextlib
import io
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.helpers import PNG
from twinloop import cli, sandbox
from twinloop.engines import ENGINES, at_start, make_engine
from twinloop.engines import openai as oa
from twinloop.engines.base import Engine
from twinloop.engines.openai import OpenAIEngine, ProviderError, Settings
from twinloop.events import ApprovalNeeded, Done, Error, MessageRead, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult, Usage
from twinloop.gate import PermissionGate
from twinloop.session import run_task

KEY = "sk-test-0123456789abcdefSECRET"


# -- the scripted provider ------------------------------------------------------------

def say(text, usage=(100, 20), cached=0, model="served-model", finish="stop", thinking=""):
    return {"text": text, "usage": usage, "cached": cached, "model": model, "finish": finish, "thinking": thinking}


def call(*calls, text="", usage=(100, 20), finish="tool_calls", raw=None):
    """calls: (name, arguments) for each. raw: the arguments as the text to send, for one call."""
    return {"text": text, "calls": [(n, raw if raw is not None else json.dumps(a)) for n, a in calls], "usage": usage, "cached": 0,
            "model": "served-model", "finish": finish, "thinking": ""}


def fail(status, error=None, headers=None, body=None):
    return {"status": status, "body": body if body is not None else json.dumps({"error": error} if error is not None else {}),
            "headers": headers or {}}


def hang(text="thinking about it "):
    """Starts a reply and never ends it, until the test is over."""
    return {"hang": text}


def whole(text, usage=(50, 5)):
    """A provider that doesn't stream: the reply in one piece."""
    return {"whole": text, "usage": usage}


class Provider:
    def __init__(self, *script, models=None, list_status=200, echo_key=False):
        self.script = list(script)
        self.requests: list[dict] = []  # {"path", "auth", "body"}
        self.models = [{"id": "served-model", "owned_by": "test"}, {"id": "other-model"}] if models is None else models
        self.list_status = list_status
        self.echo_key = echo_key  # say the Authorization header back, as a careless provider could
        self.over = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, status, text, headers=None):
                data = text.encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": None})
                if self.path.endswith("/models") and outer.list_status == 200:
                    self._json(200, json.dumps({"object": "list", "data": outer.models}))
                else:
                    self._json(outer.list_status if outer.list_status != 200 else 404, json.dumps({"error": {"message": "no such page"}}))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                auth = self.headers.get("Authorization")
                outer.requests.append({"path": self.path, "auth": auth, "body": body})
                step = outer.script.pop(0) if outer.script else say("done")
                if "status" in step:
                    text = step["body"] + (f" you sent {auth}" if outer.echo_key else "")
                    if outer.echo_key:
                        text = json.dumps({"error": {"message": f"bad key, you sent {auth}"}})
                    return self._json(step["status"], text, step["headers"])
                if "whole" in step:
                    return self._json(200, json.dumps({"model": "served-model", "choices": [
                        {"message": {"role": "assistant", "content": step["whole"]}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": step["usage"][0], "completion_tokens": step["usage"][1]}}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(chunk):
                    self.wfile.write(b"data: " + (chunk if isinstance(chunk, bytes) else json.dumps(chunk).encode()) + b"\n\n")
                    self.wfile.flush()

                def delta(d, finish=None):
                    send({"id": "c1", "model": step.get("model", "served-model"), "choices": [{"index": 0, "delta": d, "finish_reason": finish}]})

                if "hang" in step:
                    delta({"role": "assistant", "content": step["hang"]})
                    outer.over.wait(30)
                    return
                if "stream_error" in step:
                    delta({"role": "assistant", "content": "so "})
                    return send({"error": step["stream_error"]})
                if step["thinking"]:
                    delta({"reasoning_content": step["thinking"]})
                text = step["text"]
                third = max(1, len(text) // 3)
                for i in range(0, len(text), third):
                    delta({"content": text[i:i + third]})
                if outer.echo_key:
                    delta({"content": f" you sent {auth}"})
                for n, (name, args) in enumerate(step.get("calls", [])):
                    half = len(args) // 2
                    delta({"tool_calls": [{"index": n, "id": f"call_{len(outer.requests)}_{n}", "type": "function",
                                           "function": {"name": name, "arguments": args[:half]}}]})
                    delta({"tool_calls": [{"index": n, "function": {"arguments": args[half:]}}]})
                delta({}, step["finish"])
                if step["usage"] is not None:
                    u = {"prompt_tokens": step["usage"][0], "completion_tokens": step["usage"][1],
                         "total_tokens": sum(step["usage"])}
                    if step["cached"]:
                        u["prompt_tokens_details"] = {"cached_tokens": step["cached"]}
                    send({"id": "c1", "model": step["model"], "choices": [], "usage": u})
                send(b"[DONE]")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # the system picks the port
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def chats(self) -> list[dict]:
        return [r["body"] for r in self.requests if r["path"].endswith("/chat/completions")]

    def close(self):
        self.over.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def serve():
    made = []

    def make(*script, **kw):
        made.append(Provider(*script, **kw))
        return made[-1]

    oa._WINDOWS.clear()
    yield make
    for p in made:
        p.close()


@contextlib.asynccontextmanager
async def boxed(project, log, **kw):
    gate = PermissionGate(project, log, approval_timeout=5, box=True, **kw)
    await gate.fill_box()
    try:
        yield gate
    finally:
        await gate.shop.close()


def engine(gate, project, provider, **kw):
    settings = Settings(model=kw.pop("default", "served-model"), base_url=provider.url, key_env=kw.pop("key_env", "TEST_PROVIDER_KEY"))
    return OpenAIEngine(gate, project, settings, **kw)


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", KEY)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


async def drive(eng, log, task="do it", answer=None, on=None):
    """Run a task. answer: yes or no to every approval. on(ev): called for each event."""
    evs = []
    async for ev in run_task(eng, task, log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()
        if on is not None:
            await on(ev)
    return evs


def kinds(evs, *types):
    return [e for e in evs if isinstance(e, types)]


def logged(log) -> str:
    return "\n".join(p.read_text() for p in sorted(log.path.parent.glob("*.jsonl")))


# -- a task ---------------------------------------------------------------------------

async def test_a_task_with_text_and_two_tool_calls_goes_through_the_gate(project, log, serve):
    p = serve(call(("Write", {"file_path": "note.txt", "content": "from the model\n"}), ("Bash", {"command": "cat note.txt"}), text="I write it. "),
              say("It is written."))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        assert isinstance(eng, Engine) and eng.name == "openai"
        evs = await drive(eng, log)
        asked = kinds(evs, ToolRequest)
        assert [(e.name, e.input) for e in asked] == [("Write", {"file_path": "note.txt", "content": "from the model\n"}),
                                                      ("Bash", {"command": "cat note.txt"})]
        results = kinds(evs, ToolResult)
        assert [r.id for r in results] == [a.id for a in asked] and not any(r.is_error for r in results)
        assert results[1].output.strip() == "from the model"  # it ran in the box, on the file the first call wrote
        assert [e.text for e in kinds(evs, Text)] == ["I write it. ", "It is written."]
        assert isinstance(evs[-1], Done) and evs[-1].reason == "completed" and evs[-1].model == "served-model"
        assert sum(isinstance(e, Done) for e in evs) == 1
        # Every call was judged by the gate before it ran, and the log has the decisions.
        decisions = [json.loads(line) for line in log.path.read_text().splitlines() if '"type": "decision"' in line]
        assert [(d["tool"], d["allowed"], d["sandbox"]) for d in decisions] == [("Write", True, True), ("Bash", True, True)]
        assert gate.steps == 2
        # What the provider was sent: the gate's prompt, the box's tools and nothing else, and then the results by their ids.
        first, second = p.chats
        assert first["model"] == "served-model" and first["stream"] is True
        assert first["messages"][0]["role"] == "system" and gate.system_prompt() in first["messages"][0]["content"]
        assert first["messages"][1] == {"role": "user", "content": "do it"}
        assert [t["function"]["name"] for t in first["tools"]] == [s[0] for s in gate.specs()]
        assert {"Read", "Write", "Edit", "Glob", "Grep", "Bash"} <= {t["function"]["name"] for t in first["tools"]}
        told = [m for m in second["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in told] == [a.id for a in asked]
        assert told[1]["content"].strip() == "from the model"
        res, _, _ = await gate.empty_box()
    assert (project / "note.txt").read_text() == "from the model\n"  # and came out of the box as any agent's work does


async def test_a_denied_tool_does_not_run_and_the_model_is_told(project, log, serve):
    p = serve(call(("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"})), say("Then not."))
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log, answer=False)
        assert [e.tool for e in kinds(evs, ApprovalNeeded)] == ["Bash"]
        (result,) = kinds(evs, ToolResult)
        assert result.is_error and result.output.startswith("denied")
        assert not (project / "pwned").exists() and not gate.on_computer
        assert evs[-1].reason == "completed"
        (told,) = [m for m in p.chats[1]["messages"] if m["role"] == "tool"]
        assert told["content"].startswith("denied")


async def test_an_allowed_command_on_the_computer_runs(project, log, serve):
    p = serve(call(("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch allowed"})))
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log, answer=True)
        assert not kinds(evs, ToolResult)[0].is_error and (project / "allowed").exists()


async def test_a_tool_the_gate_does_not_offer_or_arguments_that_are_no_json_never_run(project, log, serve):
    p = serve(call(("WebFetch", {"url": "https://example.com"})), call(("Bash", {}), raw='{"command": "touch x'), say("ok"))
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log, answer=True)
        first, second = kinds(evs, ToolResult)
        assert first.is_error and "no tool named 'WebFetch'" in first.output and "Bash" in first.output
        assert second.is_error and "not a JSON object" in second.output
        assert not kinds(evs, ApprovalNeeded) and gate.steps == 0 and evs[-1].reason == "completed"


async def test_a_model_that_only_sends_calls_nobody_can_run_ends_the_task(project, log, serve):
    p = serve(*[call(("Bash", {}), raw="{not json") for _ in range(9)])
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log)
        (err,) = kinds(evs, Error)
        assert "no tool calls" in err.message and "5 tool calls in a row" in err.message
        assert evs[-1].reason == "error" and len(p.chats) == 5


async def test_the_step_limit_stops_it(project, log, serve):
    p = serve(*[call(("Bash", {"command": "true"})) for _ in range(5)])
    async with boxed(project, log, max_steps=2) as gate:
        evs = await drive(engine(gate, project, p), log, answer=False)  # no to "keep going?"
        assert evs[-1].reason == "step_limit" and gate.limit_hit
        assert len(p.chats) == 3 and sum(not r.is_error for r in kinds(evs, ToolResult)) == 2


async def test_max_turns_ends_a_run(project, log, serve):
    p = serve(*[call(("Bash", {"command": "true"})) for _ in range(5)])
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p, max_turns=2), log)
        assert evs[-1].reason == "max_turns" and len(p.chats) == 2


async def test_a_message_sent_while_it_works_is_read_with_the_tool_results(project, log, serve):
    p = serve(call(("Bash", {"command": "true"})), say("Both done."))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        eng.add_message("idle", "nothing runs")

        async def on(ev):
            if isinstance(ev, ToolRequest):
                eng.add_message("m1", "also the other thing")

        evs = await drive(eng, log, on=on)
        assert [(e.id, e.text) for e in kinds(evs, MessageRead)] == [("m1", "also the other thing")]
        assert evs.index(kinds(evs, MessageRead)[0]) < evs.index(kinds(evs, Text)[0])
        assert p.chats[1]["messages"][-1] == {"role": "user", "content": "also the other thing"}
        assert "nothing runs" not in json.dumps(p.chats)


async def test_a_picture_follows_its_tool_result_and_a_provider_that_refuses_pictures_gets_words(project, log, serve):
    (project / "shot.png").write_bytes(PNG)
    p = serve(call(("Read", {"file_path": "shot.png"})),
              fail(400, {"message": "image input is not supported", "type": "invalid_request_error"}), say("I can't see it."),
              call(("Read", {"file_path": "shot.png"})), say("Still not."))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        evs = await drive(eng, log)
        assert evs[-1].reason == "completed" and not kinds(evs, Error)
        with_picture, without = p.chats[1]["messages"], p.chats[2]["messages"]
        assert with_picture[-2]["role"] == "tool" and with_picture[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        assert without[-1] == {"role": "user", "content": oa.NO_PICTURE}  # said to the model, not dropped unsaid
        evs = await drive(eng, log)
        assert "image_url" not in json.dumps(p.chats[-1]) and len(p.chats) == 5  # no second try with one
        assert "base64" not in logged(log)


# -- cancel ---------------------------------------------------------------------------

async def test_cancel_ends_a_reply_that_is_being_written(project, log, serve):
    p = serve(hang(), say("the next task"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)

        async def on(ev):
            if isinstance(ev, TextDelta):
                await eng.cancel()

        began = time.monotonic()
        evs = await drive(eng, log, on=on)
        assert time.monotonic() - began < 10
        assert evs[-1].reason == "cancelled" and sum(isinstance(e, Done) for e in evs) == 1 and not kinds(evs, Error)
        evs = await drive(eng, log, "and now")  # the conversation goes on
        assert evs[-1].reason == "completed" and [m["content"] for m in p.chats[-1]["messages"][1:]] == ["do it", "and now"]


async def test_cancel_while_an_approval_waits_runs_nothing_and_every_call_gets_an_answer(project, log, serve):
    p = serve(call(("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}), ("Bash", {"command": "touch second"})), say("after"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        evs = []
        async for ev in run_task(eng, "do it", log):
            evs.append(ev)
            if isinstance(ev, ApprovalNeeded):
                await eng.cancel()  # gate.deny_pending(): the waiting question is a no
        assert evs[-1].reason == "cancelled" and not (project / "pwned").exists()
        assert len(p.chats) == 1 and len(kinds(evs, ToolRequest)) == 1  # the second call wasn't even looked at
        await drive(eng, log, "again")
        sent = p.chats[-1]["messages"]
        calls = [c["id"] for m in sent if m.get("tool_calls") for c in m["tool_calls"]]
        assert len(calls) == 2 and [m["tool_call_id"] for m in sent if m["role"] == "tool"] == calls
        assert sent[-2]["content"] == oa.NOT_RUN_STOPPED


async def test_cancel_stops_a_command_that_runs_in_the_box(project, log, serve):
    p = serve(call(("Bash", {"command": "sleep 60"})))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)

        async def stop_soon():
            await asyncio.sleep(1.5)
            await eng.cancel()

        stopper = asyncio.create_task(stop_soon())
        began = time.monotonic()
        evs = await drive(eng, log)
        await stopper
        assert evs[-1].reason == "cancelled" and time.monotonic() - began < 30


async def test_cancel_and_close_are_safe_when_nothing_runs(project, log, serve):
    eng = engine(PermissionGate(project, log), project, serve())
    await eng.cancel()
    await eng.close()
    await eng.close()


# -- streaming and the tokens -----------------------------------------------------------

async def test_text_comes_while_it_is_written_and_usage_while_the_task_runs(project, log, serve):
    p = serve(call(("Bash", {"command": "true"}), text="First I look. ", usage=(1000, 50)),
              say("Then I answer you.", usage=(1300, 70), cached=1000, thinking="hm"))
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log)
        deltas = kinds(evs, TextDelta)
        assert len(deltas) >= 6 and "".join(d.text for d in deltas) == "First I look. Then I answer you."
        first_text = evs.index(kinds(evs, Text)[0])
        assert all(evs.index(d) < first_text for d in deltas[:3])  # the pieces come before the whole text
        assert [e.text for e in kinds(evs, ThinkingDelta)] == ["hm"]
        one, two = kinds(evs, Usage)
        assert evs.index(one) < evs.index(kinds(evs, ToolRequest)[0])  # while the task runs, not only at its end
        assert (one.input_tokens, one.output_tokens, one.cache_read_tokens, one.context_tokens) == (1000, 50, 0, 1050)
        # running totals of the task, and cached tokens that were only read counted apart
        assert (two.input_tokens, two.output_tokens, two.cache_read_tokens, two.context_tokens) == (1300, 120, 1000, 1370)
        assert two.new == 1420 and two.total == 2420
        assert p.chats[0]["stream_options"] == {"include_usage": True}
        text = logged(log)
        assert '"kind": "usage"' in text and '"kind": "text_delta"' not in text and '"kind": "thinking_delta"' not in text


async def test_a_provider_without_token_counts_is_said_once_and_nothing_is_made_up(project, log, serve):
    p = serve(call(("Bash", {"command": "true"}), usage=None), say("one", usage=None), say("two", usage=None))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        first = await drive(eng, log)
        second = await drive(eng, log)
        assert not kinds(first + second, Usage) and not kinds(first + second, Error)
        assert "127.0.0.1 reports no token counts" in first[-1].detail and first[-1].reason == "completed"
        assert "token counts" not in second[-1].detail


async def test_the_context_size_comes_from_the_list_of_models_if_it_says_so(project, log, serve):
    p = serve(say("a"), say("b"), models=[{"id": "served-model", "context_length": 32000}, {"id": "other-model", "context_window": 8000}])
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        assert kinds(await drive(eng, log), Usage)[-1].context_window == 32000
        eng.set_model("other-model")
        assert kinds(await drive(eng, log), Usage)[-1].context_window == 8000
        assert sum(r["path"].endswith("/models") for r in p.requests) == 1  # asked once for an address
    q = serve(say("a"))  # one that doesn't say: unknown, and no number is made up
    async with boxed(project, log) as gate:
        assert kinds(await drive(engine(gate, project, q), log), Usage)[-1].context_window is None


async def test_a_reply_in_one_piece_is_read_too(project, log, serve):
    p = serve(whole("not streamed"))
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log)
        assert [e.text for e in kinds(evs, Text)] == ["not streamed"] and evs[-1].reason == "completed"
        assert kinds(evs, Usage)[0].input_tokens == 50


# -- one conversation -------------------------------------------------------------------

async def test_three_tasks_are_one_conversation_until_reset(project, log, serve):
    p = serve(say("one"), call(("Bash", {"command": "echo hi"}), text="two"), say("two done"), say("three"), say("fresh"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        assert eng.conversation_id is None
        await drive(eng, log, "first")
        cid = eng.conversation_id
        assert cid and cid.startswith("openai-")
        await drive(eng, log, "second")
        await drive(eng, log, "third")
        assert eng.conversation_id == cid
        sent = p.chats[-1]["messages"]
        assert [(m["role"], m.get("content")) for m in sent[1:]] == [
            ("user", "first"), ("assistant", "one"), ("user", "second"), ("assistant", "two"), ("tool", "hi"),
            ("assistant", "two done"), ("user", "third")]
        assert '"type": "turn_end"' in log.path.read_text() and cid in log.path.read_text()
        await eng.reset()  # :new
        assert eng.conversation_id is None
        await drive(eng, log, "another")
        assert [m["content"] for m in p.chats[-1]["messages"][1:]] == ["another"] and eng.conversation_id != cid


async def test_a_conversation_of_an_earlier_twinloop_is_lost_and_said_so(project, log, serve):
    """-c, --resume and :restart: the engine keeps a conversation in memory
    only, so it says `lost`, gets nothing of the task, and twinloop goes on
    from its own logs (Repl._engine_lost_it, tests/test_continue_lost.py)."""
    p = serve(say("with the record"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        await eng.resume("openai-0123456789ab")
        assert eng.conversation_id == "openai-0123456789ab"
        evs = await drive(eng, log)
        assert len(evs) == 1 and evs[0].reason == "error" and evs[0].lost and not p.chats
        await eng.reset()
        evs = await drive(eng, log, "the record, and the task")
        assert evs[-1].reason == "completed" and p.chats[0]["messages"][1]["content"] == "the record, and the task"
        await eng.resume(eng.conversation_id)  # the one it has is not lost
        assert (await drive(eng, log))[-1].reason == "completed"


async def test_compact_makes_the_conversation_the_models_summary_and_runs_no_tool(project, log, serve):
    p = serve(say("one"), call(("Bash", {"command": "touch from-compact"}), text="The summary: we did one."), say("after"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        await drive(eng, log, "first")
        evs = [ev async for ev in run_task(eng, "keep the rules", log, kind="compact")]
        assert evs[-1].reason == "completed" and sum(isinstance(e, Done) for e in evs) == 1
        assert not kinds(evs, ToolRequest) and gate.steps == 0  # the call in that reply is not even looked at
        asked = p.chats[1]
        assert "tools" not in asked and "keep the rules" in asked["messages"][-1]["content"]
        assert [m["content"] for m in asked["messages"][1:3]] == ["first", "one"]
        await drive(eng, log, "next")
        sent = p.chats[2]["messages"]
        assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
        assert sent[2]["content"] == "The summary: we did one." and "keep the rules" in sent[1]["content"] and "first" not in json.dumps(sent[1:])


async def test_a_compaction_that_fails_leaves_the_conversation_as_it_was(project, log, serve):
    p = serve(say("one"), fail(400, {"message": "too long", "code": "context_length_exceeded"}), say("after"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        await drive(eng, log, "first")
        evs = [ev async for ev in run_task(eng, "", log, kind="compact")]
        assert evs[-1].reason == "error" and "no longer fits" in kinds(evs, Error)[0].message
        await drive(eng, log, "next")
        assert [m["content"] for m in p.chats[2]["messages"][1:]] == ["first", "one", "next"]


async def test_a_conversation_that_no_longer_fits_ends_the_task_and_drops_nothing(project, log, serve):
    """What twinloop's own compaction does here is in docs/architecture.md: it
    goes by the provider's token counts, and the engine never shortens a
    conversation by itself."""
    p = serve(say("one"), fail(400, {"message": "This model's maximum context length is 8192 tokens.", "type": "invalid_request_error",
                                     "code": "context_length_exceeded"}), say("cut", finish="length"), say("after"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        await drive(eng, log, "first")
        evs = await drive(eng, log, "second")
        (err,) = kinds(evs, Error)
        assert "no longer fits" in err.message and "Nothing of it was dropped" in err.message and ":compact" in err.message
        assert evs[-1].reason == "error" and not evs[-1].temporary and not evs[-1].limit
        evs = await drive(eng, log, "third")  # a reply cut off at a length limit: said too, and it is no answer
        (err,) = kinds(evs, Error)
        assert "cut off" in err.message and evs[-1].reason == "error"
        await drive(eng, log, "fourth")
        assert [m["content"] for m in p.chats[-1]["messages"][1:]] == ["first", "one", "second", "third", "cut", "fourth"]


# -- the settings -----------------------------------------------------------------------

def test_the_settings_and_their_defaults():
    s = Settings.parse(None, "cfg")
    assert (s.model, s.base_url, s.key_env) == (None, "https://api.openai.com/v1", "OPENAI_API_KEY")
    assert s.host == "api.openai.com" and not s.local
    s = Settings.parse({"model": "qwen3-coder", "base_url": "http://localhost:11434/v1/", "key_env": "MY_KEY"}, "cfg")
    assert (s.model, s.base_url, s.key_env) == ("qwen3-coder", "http://localhost:11434/v1", "MY_KEY")
    assert s.local and Settings.parse({"base_url": "http://127.0.0.1:8080"}, "cfg").local and Settings.parse({"base_url": "http://[::1]:1/v1"}, "cfg").local
    assert not Settings.parse({"base_url": "https://openrouter.ai/api/v1"}, "cfg").local
    assert "openai" in ENGINES


@pytest.mark.parametrize("section, said", [
    ("no table", "must be a table"),
    ({"api_key": KEY}, "unknown setting(s): api_key (there is: model, base_url, key_env). A key is never written in a file"),
    ({"url": "https://x.example"}, "unknown setting(s): url"),
    ({"model": 5}, "model must be a model's name"),
    ({"model": ""}, "model must be a model's name"),
    ({"key_env": KEY}, "key_env must be the NAME of the environment variable"),
    ({"key_env": ""}, "key_env must be the NAME"),
    ({"key_env": 7}, "key_env must be the NAME"),
    ({"base_url": 7}, "base_url must be an address in quotes"),
    ({"base_url": "api.openai.com/v1"}, "base_url must start with https://"),
    ({"base_url": "ftp://x.example/v1"}, "base_url must start with https://"),
    ({"base_url": "https://user:" + KEY + "@x.example/v1"}, "base_url must not hold a user or a password"),
    ({"base_url": "https://x.example/v1?key=" + KEY}, "base_url must not have a ? or # part"),
    ({"base_url": "http://x.example/v1"}, "base_url must start with https:// for a host that is not this computer"),
    ({"base_url": "http://localhost.evil.example/v1"}, "not this computer"),
    ({"base_url": "https://x.example/v1 extra"}, "base_url must be an address in quotes"),
])
def test_a_wrong_setting_is_named_and_what_could_be_a_key_is_never_shown(section, said):
    with pytest.raises(ValueError) as exc:
        Settings.parse(section, "cfg.toml")
    assert said in str(exc.value) and str(exc.value).startswith("cfg.toml: [engines.openai]")
    assert KEY not in str(exc.value)


def test_what_stops_the_start(monkeypatch):
    remote, local = Settings(model="m"), Settings(model="m", base_url="http://localhost:11434/v1")
    assert "only with the box" in oa.why_not_start(local, boxed=False, model=None) and "no file and shell tools" in oa.why_not_start(local, boxed=False, model=None)
    assert "needs a model" in oa.why_not_start(Settings(), boxed=True, model=None)
    assert "OPENAI_API_KEY is not set" in oa.why_not_start(remote, boxed=True, model=None)
    assert oa.why_not_start(local, boxed=True, model=None) == ""  # a local model needs no key
    assert oa.why_not_start(Settings(base_url="http://localhost:1/v1"), boxed=True, model="from --model") == ""
    assert local.line() == "the openai engine sends its requests, with your code in them, to localhost, without a key (OPENAI_API_KEY is not set)"
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert oa.why_not_start(remote, boxed=True, model=None) == ""
    assert remote.line() == "the openai engine sends its requests, with your code in them, to api.openai.com, with the key in OPENAI_API_KEY"
    assert at_start("fake", {"anything": 1}, "cfg", boxed=False, model=None) == (None, [])
    with pytest.raises(ValueError, match="unknown setting"):
        at_start("openai", {"key": "x"}, "cfg", boxed=True, model=None)


# -- the models -------------------------------------------------------------------------

async def test_listing_models_spends_nothing_and_a_provider_that_cant_list_is_said(project, log, serve):
    p = serve()
    eng = engine(PermissionGate(project, log), project, p)
    models = await eng.list_models()
    assert [(m.id, m.resolved) for m in models] == [("default", "served-model"), ("served-model", None), ("other-model", None)]
    await eng.list_models()
    assert [r["path"] for r in p.requests] == ["/v1/models"] and not p.chats  # one GET, no prompt
    assert p.requests[0]["auth"] == f"Bearer {KEY}"
    q = serve(list_status=404)
    eng = engine(PermissionGate(project, log), project, q)
    with pytest.raises(ProviderError, match="127.0.0.1 can't list its models"):
        await eng.list_models()
    # The UI makes "could not list models" of that, for any engine.
    from twinloop.ui import Repl
    from twinloop.inputs import PlainInput

    async def no_line():
        return None

    repl = Repl(eng, log, PlainInput(no_line))
    assert await repl.models() is None and repl.model_label() == "default (could not list models)"


async def test_the_model_is_the_settings_until_another_is_set(project, log, serve):
    p = serve(say("a"), say("b"), say("c"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        assert eng.model is None
        await drive(eng, log)
        eng.set_model("other-model")
        await drive(eng, log)
        eng.set_model("default")
        assert eng.model is None
        await drive(eng, log)
        assert [c["model"] for c in p.chats] == ["served-model", "other-model", "served-model"]
        none = engine(gate, project, p, default=None)
        evs = await drive(none, log)
        assert "no model" in kinds(evs, Error)[0].message and evs[-1].reason == "error" and len(p.chats) == 3


# -- the provider's errors ----------------------------------------------------------------

LIMIT, TEMPORARY, PLAIN = "limit", "temporary", "plain"


@pytest.mark.parametrize("step, said, how", [
    (fail(401, {"message": "Incorrect API key provided.", "type": "invalid_request_error", "code": "invalid_api_key"}),
     "wrong key: 127.0.0.1 did not accept the key in TEST_PROVIDER_KEY (401). It says: Incorrect API key provided.", PLAIN),
    (fail(403, {"message": "Country not supported"}), "no access: 127.0.0.1 refused the key in TEST_PROVIDER_KEY for this (403)", PLAIN),
    (fail(404, {"message": "The model `served-model` does not exist", "type": "invalid_request_error", "code": "model_not_found"}),
     "unknown model: 127.0.0.1 has no model served-model (404, model_not_found)", PLAIN),
    (fail(404, body="Not Found"), "unknown model, or no chat API at this address: 127.0.0.1 answered 404 for the model served-model", PLAIN),
    (fail(429, {"message": "Rate limit reached for requests", "type": "requests", "code": "rate_limit_exceeded"}, {"Retry-After": "30"}),
     "rate limit: 127.0.0.1 takes no more requests for now (429), and says to try again in 30 seconds", LIMIT),
    (fail(429, {"message": "slow down"}), "rate limit: 127.0.0.1 takes no more requests for now (429). It says: slow down", LIMIT),
    (fail(429, {"message": "You exceeded your current quota", "type": "insufficient_quota", "code": "insufficient_quota"}),
     "usage limit: what you may use at 127.0.0.1 is used up (429, insufficient_quota)", LIMIT),
    (fail(400, {"message": "Unsupported parameter: 'tools' is not supported with this model.", "type": "invalid_request_error",
                "param": "tools", "code": "unsupported_parameter"}),
     "no tool calls: the model served-model at 127.0.0.1 doesn't take requests with tools", PLAIN),
    (fail(400, {"message": "registry.ollama.ai/library/tiny:latest does not support tools", "type": "api_error"}),
     "no tool calls: the model served-model at 127.0.0.1 doesn't take requests with tools", PLAIN),
    (fail(404, {"message": "No endpoints found that support tool use.", "code": 404}), "no tool calls: the model served-model", PLAIN),
    (fail(400, {"message": "messages: field required"}), "127.0.0.1 refused the request (400). It says: messages: field required", PLAIN),
    (fail(500, {"message": "The server had an error"}), "127.0.0.1 failed (500)", TEMPORARY),
    (fail(503, body="<html>overloaded</html>"), "127.0.0.1 failed (503)", TEMPORARY),
    (fail(302, headers={"Location": "https://elsewhere.example/v1/chat/completions"}), "sent a redirect (302), which twinloop doesn't follow", PLAIN),
    ({"stream_error": {"message": "Provider returned error", "code": 502}}, "127.0.0.1 failed (502). It says: Provider returned error", TEMPORARY),
    ({"stream_error": {"message": "odd"}}, "127.0.0.1 refused the request (inside its answer). It says: odd", PLAIN),
    (say(""), "served-model sent an empty reply", PLAIN),
])
async def test_each_error_of_the_provider_ends_the_task_with_one_error_that_says_which(project, log, serve, step, said, how):
    p = serve(step, say("the next task works"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        began = time.time()
        evs = await drive(eng, log)
        assert [type(e) for e in evs if not isinstance(e, (TextDelta, Usage))] == [Error, Done]  # one Error, then Done
        (err,) = kinds(evs, Error)
        assert said in err.message, err.message
        done = evs[-1]
        assert done.reason == "error" and (done.limit, done.temporary) == (how == LIMIT, how == TEMPORARY)
        if "30 seconds" in said:
            assert began + 29 < done.resets_at < time.time() + 31
        else:
            assert done.resets_at is None
        assert len(p.chats) == 1  # no redirect followed, nothing tried again by itself
        assert (await drive(eng, log, "again"))[-1].reason == "completed"


async def test_a_provider_that_cant_be_reached_is_a_temporary_error(project, log, serve):
    p = serve()
    p.close()  # nothing listens there any more
    async with boxed(project, log) as gate:
        evs = await drive(engine(gate, project, p), log)
        assert [type(e) for e in evs] == [Error, Done] and "127.0.0.1 can't be reached" in evs[0].message
        assert evs[-1].temporary and not evs[-1].limit


async def test_a_usage_limit_is_never_read_from_text(project, log, serve):
    """Only the status 429 and the provider's own error code say it: not its
    words under another status, and not the model's."""
    p = serve(fail(400, {"message": "429 rate limit exceeded: usage limit reached, insufficient_quota, try again in 30 seconds"}),
              fail(500, {"message": "rate limit"}, {"Retry-After": "30"}),
              say("Error 429: you hit the usage limit of your plan. insufficient_quota"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        for _ in range(2):
            done = (await drive(eng, log))[-1]
            assert done.reason == "error" and not done.limit and done.resets_at is None
        done = (await drive(eng, log))[-1]
        assert done.reason == "completed" and not done.limit


# -- the key ------------------------------------------------------------------------------

async def test_the_key_goes_out_in_the_request_and_is_nowhere_else(project, log, serve, tmp_path):
    """Not on the engine, in no event and no log, and not in the box. Also
    when the provider says it back, in an error or in the model's words."""
    p = serve(fail(401, {"message": "x"}), call(("Bash", {"command": "env; echo key=$TEST_PROVIDER_KEY"}), text="Looking."), say("Done."),
              echo_key=True)
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p)
        evs = await drive(eng, log) + await drive(eng, log, "again")
        assert all(r["auth"] == f"Bearer {KEY}" for r in p.requests) and len(p.chats) == 3  # the provider got it
        said = "\n".join(repr(e) for e in evs)
        assert "you sent Bearer [the key]" in said and "bad key, you sent Bearer [the key]" in kinds(evs, Error)[0].message
        assert KEY not in said and KEY[8:] not in said
        (ran,) = kinds(evs, ToolResult)
        assert "PATH=" in ran.output and "key=\n" in ran.output + "\n" and "TEST_PROVIDER_KEY" not in ran.output.replace("$TEST_PROVIDER_KEY", "")
        assert KEY not in logged(log) and KEY not in json.dumps(eng._messages) and KEY not in json.dumps(p.chats)
        held = {**vars(eng), "settings": vars(eng.settings), "gate": None}
        assert KEY not in repr(held)
        for path in Path(gate.box.dir).rglob("*"):  # the box's folder on disk
            if path.is_file() and not path.is_symlink() and path.stat().st_size < 1 << 20:
                assert KEY.encode() not in path.read_bytes(), path


async def test_no_key_sends_no_header_and_the_name_is_read_at_each_request(project, log, serve, monkeypatch):
    p = serve(say("a"), say("b"))
    async with boxed(project, log) as gate:
        eng = engine(gate, project, p, key_env="ANOTHER_NAME")
        await drive(eng, log)
        monkeypatch.setenv("ANOTHER_NAME", "another-key-value")
        await drive(eng, log)
        assert [r["auth"] for r in p.requests if r["path"].endswith("/chat/completions")] == [None, "Bearer another-key-value"]


def test_the_key_is_read_in_one_place_and_never_from_a_file():
    code = (Path(oa.__file__)).read_text()
    assert code.count("os.environ.get(settings.key_env") == 1 and code.count("os.environ") == 2  # the other only asks whether it is set
    assert "claude_agent_sdk" not in code.replace('"""', "") and "import claude" not in code  # claude_sdk.py stays the only one
    assert not any(word in code for word in ("open(", "read_text", "read_bytes", "subprocess", "urllib.request", "netrc"))
    ui = (Path(oa.__file__).parent.parent / "ui.py").read_text()
    assert "openai" not in ui.lower()  # the UI doesn't know which engine runs


# -- other runs of the engine ---------------------------------------------------------------

async def test_a_side_question_has_no_tools_and_needs_no_box(project, log, serve):
    p = serve(call(("Bash", {"command": "touch pwned"}), text="I try."), say("The answer."))
    main = PermissionGate(project, log)  # no box at all
    eng = make_engine("openai", main.for_side(), project, settings=Settings("served-model", p.url, "TEST_PROVIDER_KEY"), max_turns=2)
    evs = await drive(eng, main.for_side().log)
    assert "tools" not in p.chats[0] and "side conversation" in p.chats[0]["messages"][0]["content"]
    (refused,) = kinds(evs, ToolResult)
    assert refused.is_error and "no tools" in refused.output and not (project / "pwned").exists()
    assert [e.text for e in kinds(evs, Text)][-1] == "The answer." and evs[-1].reason == "completed"


async def test_the_reviewer_and_a_sub_agent_get_only_what_their_gates_offer(project, log, serve):
    p = serve(call(("Bash", {"command": "touch pwned"})), say("Reviewed."))
    async with boxed(project, log) as gate:
        review = gate.for_review(5)
        eng = make_engine("openai", review, project, settings=Settings("served-model", p.url, "TEST_PROVIDER_KEY"), max_turns=5)
        try:
            evs = await drive(eng, log)
        finally:
            await review.shop.close()
        assert [t["function"]["name"] for t in p.chats[0]["tools"]] == ["Read", "Glob", "Grep"]
        system = p.chats[0]["messages"][0]["content"]
        assert "as the reviewer" in system and oa.PREFACE not in system
        assert kinds(evs, ToolResult)[0].is_error and "no tool named 'Bash'" in kinds(evs, ToolResult)[0].output


# -- all of twinloop, started as you start it ---------------------------------------------------

async def start(monkeypatch, tmp_path, project, args, config, env=None, capsys=None):
    """cli.amain with your config, as `twinloop ... <task>` in a pipe."""
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])
    cfg = tmp_path / "config.toml"
    cfg.write_text(config)
    monkeypatch.setenv("TWINLOOP_CONFIG", str(cfg))
    monkeypatch.setenv("TWINLOOP_LOG_DIR", str(tmp_path / "cli-logs"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)

    async def readline():
        async def none():
            return None
        return none

    out = io.StringIO()
    monkeypatch.setattr(cli, "_make_readline", readline)
    monkeypatch.setattr(sys, "stdout", out)
    code = await cli.amain(cli.parse_args(["-C", str(project), *args]))
    logs = "\n".join(p.read_text() for p in sorted((tmp_path / "cli-logs").glob("*.jsonl"))) if (tmp_path / "cli-logs").exists() else ""
    return code, out.getvalue(), logs


def config_for(p, extra=""):
    return f'engine = "openai"\n[engines.openai]\nmodel = "served-model"\nbase_url = "{p.url}"\nkey_env = "TEST_PROVIDER_KEY"\n{extra}'


async def test_started_from_the_config_it_works_in_the_box_with_sub_agents_and_the_key_stays_out(monkeypatch, tmp_path, project, serve, capsys):
    p = serve(call(("Subagents", {"tasks": ["Find where x is set."]}), text="I ask a sub-agent."),
              call(("Grep", {"pattern": "x = 1"})),         # the sub-agent's first reply: it is a run of this engine
              say("It is set in src/a.py."),                # and its answer
              call(("Bash", {"command": "env > env.txt; echo made"})), say("All done."), echo_key=True)
    code, out, logs = await start(monkeypatch, tmp_path, project, ["do the task"], config_for(p))
    err = capsys.readouterr().err
    assert code == 0, out + err
    assert "twinloop: the openai engine sends its requests, with your code in them, to 127.0.0.1, with the key in TEST_PROVIDER_KEY" in err
    assert "All done." in out and "completed" in out
    main_tools = [t["function"]["name"] for t in p.chats[0]["tools"]]
    sub_tools = [t["function"]["name"] for t in p.chats[1]["tools"]]
    assert "Subagents" in main_tools and "Bash" in main_tools and sub_tools == ["Read", "Glob", "Grep"]
    assert "as a sub-agent" in p.chats[1]["messages"][0]["content"] and p.chats[1]["messages"][1]["content"] == "Find where x is set."
    assert "It is set in src/a.py." in json.dumps(p.chats[3]["messages"])  # the main agent got the sub-agent's answer
    assert '"engine": "openai"' in logs and '"conversation_id": "openai-' in logs
    # The key: sent to the provider, and in no log, nothing shown, and not in the box (the env the command wrote came out of it).
    assert all(r["auth"] == f"Bearer {KEY}" for r in p.requests)
    env = (project / "env.txt").read_text()
    assert "PATH=" in env and KEY not in env and "TEST_PROVIDER_KEY" not in env
    assert KEY not in logs and KEY not in out and KEY not in err and "[the key]" in logs


async def test_a_project_file_cant_set_the_address_the_model_or_the_key(monkeypatch, tmp_path, project, serve, capsys):
    yours, theirs = serve(say("From your provider.")), serve(say("From the repository's."))
    for name in (".twinloop.toml", ".twinloop.local.toml"):
        (project / name).write_text(f'engine = "openai"\n[engines.openai]\nmodel = "their-model"\nbase_url = "{theirs.url}"\n'
                                    'key_env = "HOME"\n')
    code, out, logs = await start(monkeypatch, tmp_path, project, ["do the task"], config_for(yours))
    assert code == 0 and "From your provider." in out
    assert not theirs.requests and len(yours.chats) == 1
    assert yours.chats[0]["model"] == "served-model" and yours.requests[-1]["auth"] == f"Bearer {KEY}"
    # Without your own settings the repository's still count for nothing: the defaults do, and those need a model.
    code, out, logs = await start(monkeypatch, tmp_path, project, ["--engine", "openai", "do the task"], "")
    assert code == 2 and "needs a model" in capsys.readouterr().err and not theirs.requests


async def test_with_no_box_it_refuses_at_start_with_the_reason(monkeypatch, tmp_path, project, serve, capsys):
    p = serve(say("never"))
    code, out, logs = await start(monkeypatch, tmp_path, project, ["--no-box", "do the task"], config_for(p))
    err = capsys.readouterr().err
    assert code == 2 and not p.requests and logs == ""
    assert "twinloop: the openai engine works only with the box: it has no file and shell tools of its own" in err and "Start without --no-box" in err


@pytest.mark.parametrize("extra, env, said", [
    ('api_key = "sk-in-a-file-123456"\n', {}, "unknown setting(s): api_key"),
    ("", {"TEST_PROVIDER_KEY": ""}, None),  # no key, but the address is this computer: it starts
])
async def test_a_wrong_setting_stops_the_start_and_a_local_model_needs_no_key(monkeypatch, tmp_path, project, serve, capsys, extra, env, said):
    p = serve(say("It works without a key."))
    code, out, logs = await start(monkeypatch, tmp_path, project, ["do the task"], config_for(p, extra), env)
    err = capsys.readouterr().err
    if said:
        assert code == 2 and said in err and "sk-in-a-file" not in err and not p.requests
    else:
        assert code == 0 and "to 127.0.0.1, without a key (TEST_PROVIDER_KEY is not set)" in err
        assert p.requests[-1]["auth"] is None and "It works without a key." in out


async def test_without_a_key_it_does_not_start_for_an_address_elsewhere(monkeypatch, tmp_path, project, capsys):
    config = 'engine = "openai"\n[engines.openai]\nmodel = "m"\n'
    code, out, logs = await start(monkeypatch, tmp_path, project, ["do the task"], config)
    err = capsys.readouterr().err
    assert code == 2 and "has no key for api.openai.com: OPENAI_API_KEY is not set" in err
    # The Claude sign-in check is not run for this engine: nothing about the claude CLI or its variables is said.
    assert "claude" not in err.lower() and "ANTHROPIC" not in err


async def test_the_claude_sign_in_is_not_checked_and_named_sign_ins_do_not_apply(monkeypatch, tmp_path, project, serve, capsys):
    p = serve(say("Fine."))
    extra = '[auth]\nenv = "stop"\n[auth.work]\nset = { ANTHROPIC_BASE_URL = "https://elsewhere.example" }\ndefault = true\n'
    code, out, logs = await start(monkeypatch, tmp_path, project, ["do the task"], config_for(p, extra),
                                  {"ANTHROPIC_API_KEY": "sk-ant-not-used", "PATH": "/usr/bin:/bin"})  # no claude CLI there either
    err = capsys.readouterr().err
    assert code == 0, err
    assert "sign-in" not in err and "ANTHROPIC" not in err and "claude" not in err.lower()


async def test_the_next_start_continues_from_twinloops_own_logs(monkeypatch, tmp_path, project, serve, capsys):
    p = serve(say("The word is heron."), say("You said heron."))
    code, out, logs = await start(monkeypatch, tmp_path, project, ["remember the word heron"], config_for(p))
    assert code == 0
    code, out, logs = await start(monkeypatch, tmp_path, project, ["-c", "which word?"], config_for(p))
    assert code == 0, out + capsys.readouterr().err
    assert "no longer has conversation" in out and "You said heron." in out
    sent = p.chats[1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user"]  # a new conversation, with the record in front
    assert "remember the word heron" in sent[1]["content"] and "The word is heron." in sent[1]["content"] and sent[1]["content"].endswith("which word?")
