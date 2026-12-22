import asyncio
import json

from twinloop.events import ApprovalNeeded, Done, Error, Text, ToolRequest, ToolResult, event_to_dict


def test_every_event_kind_serializes_to_json():
    loop = asyncio.new_event_loop()
    try:
        evs = [
            Text("hi"),
            ToolRequest("t1", "Read", {"file_path": "a.py"}),
            ToolResult("t1", "ok"),
            ApprovalNeeded("t1", "Bash", {"command": "make"}, "shell", _future=loop.create_future()),
            Done("completed"),
            Error("boom"),
        ]
        kinds = [json.loads(json.dumps(event_to_dict(e)))["kind"] for e in evs]
    finally:
        loop.close()
    assert kinds == ["text", "tool_request", "tool_result", "approval_needed", "done", "error"]


def test_approval_future_not_serialized_and_answer_is_once():
    loop = asyncio.new_event_loop()
    try:
        fut = loop.create_future()
        ev = ApprovalNeeded("t1", "Bash", {}, "shell", _future=fut)
        assert "_future" not in event_to_dict(ev)
        ev.deny()
        ev.approve()  # second answer ignored
        assert fut.result().ok is False
    finally:
        loop.close()
