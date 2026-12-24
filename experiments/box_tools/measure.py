"""Compare Claude's own tools ("own") with tools that run in a box ("box").

    uv run python experiments/box_tools/measure.py

Uses your Claude login through the official CLI, and some of your allowance.
Works only in new temporary folders. In both ways, commands run in the box
(no network, no home folder). Nothing here is part of twinloop itself.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import shlex
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from box import HERE, Box, box_args
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    ToolAnnotations,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    tool,
)
from tasks import TASKS, Task

from twinloop.auth import preflight

OWN = ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
PREFIX = "mcp__box__"
MAX_SECONDS = 300


def _schema(required: str, **props: Any) -> dict[str, Any]:
    kinds = {str: "string", int: "integer", bool: "boolean"}
    return {"type": "object", "required": required.split(), "additionalProperties": False,
            "properties": {k: v if isinstance(v, dict) else {"type": kinds[v]} for k, v in props.items()}}


SPECS: list[tuple[str, str, dict[str, Any], bool]] = [  # name, description, inputs, only reads
    ("Read", "Read a text file. Lines come numbered (number, tab, text). Returns up to 2000 lines; use offset and limit for a part "
             "of a long file.", _schema("file_path", file_path=str, offset=int, limit=int), True),
    ("Write", "Create a file, or replace all of it. To change part of a file use Edit.",
     _schema("file_path content", file_path=str, content=str), False),
    ("Edit", "Replace exact text in a file. old_string must match exactly, without the line numbers Read adds, and be unique unless "
             "replace_all is true.", _schema("file_path old_string new_string", file_path=str, old_string=str, new_string=str,
                                             replace_all=bool), False),
    ("Glob", "Find files by name, such as **/*.py. Newest first.", _schema("pattern", pattern=str, path=str), True),
    ("Grep", "Search file contents with a ripgrep regular expression.",
     _schema("pattern", pattern=str, path=str, glob=str, output_mode={"type": "string", "enum": ["files_with_matches", "content", "count"]},
             context=int, ignore_case=bool, head_limit=int), True),
    ("Bash", "Run a bash command in the project folder. Each call starts there again. timeout is in seconds (default 120, at most "
             "600). Use Read, Edit, Glob and Grep for files instead of cat, sed, find and grep.",
     _schema("command", command=str, timeout=int), False),
]


def box_server(box: Box, spent: list[float]) -> Any:
    def make(name: str, text: str, schema: dict[str, Any], reads: bool) -> Any:
        @tool(name, text, schema, annotations=ToolAnnotations(readOnlyHint=reads, maxResultSizeChars=100_000))
        async def run(args: dict[str, Any]) -> dict[str, Any]:
            start = time.perf_counter()
            out, failed = await box.call(name, args)
            if name != "Bash":  # how long a command takes is up to the command
                spent.append(time.perf_counter() - start)
            return {"content": [{"type": "text", "text": out}], "is_error": failed}
        return run
    return create_sdk_mcp_server("box", tools=[make(*s) for s in SPECS])


def decide(way: str, project: Path, name: str, inp: dict[str, Any]) -> dict[str, Any] | None:
    """The input to run with, or None for no."""
    if way == "box":
        return inp if name.startswith(PREFIX) else None
    if name == "Bash":
        return {**inp, "command": shlex.join([*box_args(project), "/usr/bin/bash", "-c", str(inp.get("command", ""))]),
                "run_in_background": False}
    if name not in OWN:
        return None
    path = (project / str(inp.get("file_path") or inp.get("path") or ".")).resolve()
    if not path.is_relative_to(project) or ".." in str(inp.get("pattern", "")) or (name == "Glob" and str(inp.get("pattern", "")).startswith(("/", "~"))):
        return None
    return inp


def options(way: str, project: Path, cli: Path, model: str | None, server: Any) -> ClaudeAgentOptions:
    async def hook(data: dict[str, Any], _tid: str | None, _ctx: Any) -> dict[str, Any]:
        inp = data.get("tool_input") or {}
        run = decide(way, project, str(data.get("tool_name", "")), inp)
        out: dict[str, Any] = {"hookEventName": "PreToolUse", "permissionDecision": "deny" if run is None else "allow",
                               "permissionDecisionReason": "not available here" if run is None else "ok"}
        if run is not None and run != inp:
            out["updatedInput"] = run
        return {"hookSpecificOutput": out}

    async def second(name: str, inp: dict[str, Any], _ctx: Any) -> Any:
        # The hook has decided already; a wrapped command must not be wrapped twice.
        done = way == "own" and name == "Bash" and str(inp.get("command", "")).startswith(shlex.join(box_args(project)))
        run = inp if done else decide(way, project, name, inp)
        return PermissionResultDeny(message="not available here") if run is None else PermissionResultAllow(updated_input=run)

    return ClaudeAgentOptions(
        cwd=str(project), cli_path=str(cli), model=model, max_turns=40,
        tools=OWN if way == "own" else [],
        mcp_servers={"box": server} if way == "box" else {},
        strict_mcp_config=True, setting_sources=[], allowed_tools=[], permission_mode="default",
        system_prompt={"type": "preset", "preset": "claude_code"},
        can_use_tool=second,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[hook], timeout=30, on_failure="block")]},
        # Load the box's tools at the start, not through an extra search step.
        env={"ENABLE_TOOL_SEARCH": "false", "GIT_DIR": "/dev/null", "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1"})


def passes(project: Path, task: Task) -> bool:
    """The hidden test, run in the box too: it runs code the agent wrote."""
    (project / "test_hidden_check.py").write_text(task.hidden)
    r = subprocess.run([*box_args(project), "/usr/bin/python3", "-m", "unittest", "test_hidden_check"], capture_output=True, timeout=60)
    return r.returncode == 0


async def one(way: str, task: Task | None, cli: Path, model: str | None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="box-tools-") as tmp:
        project = Path(tmp).resolve() / "project"
        project.mkdir()
        for name, text in (task.files if task else {}).items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        out: dict[str, Any] = {"way": way, "task": task.name if task else "warm-up", "calls": {}, "failed_calls": 0, "passed": False,
                               "error": None}
        spent: list[float] = []
        async with contextlib.AsyncExitStack() as stack:
            server = box_server(await stack.enter_async_context(Box(project)), spent) if way == "box" else None
            start = time.perf_counter()
            try:
                async with asyncio.timeout(MAX_SECONDS):
                    async with ClaudeSDKClient(options=options(way, project, cli, model, server)) as client:
                        await client.query(task.prompt if task else "Reply with only: ok")
                        async for msg in client.receive_response():
                            note(msg, out)
            except Exception as exc:
                out["error"] = f"{type(exc).__name__}: {exc}"[:300]
            out["seconds"] = round(time.perf_counter() - start, 1)
        out["file_tool_ms"] = round(1000 * statistics.median(spent), 2) if spent else None
        if task and not out["error"]:
            try:
                out["passed"] = passes(project, task)
            except subprocess.TimeoutExpired:
                out["error"] = "the hidden test took too long"
        return out


def note(msg: Any, out: dict[str, Any]) -> None:
    if isinstance(msg, SystemMessage) and msg.subtype == "init":
        out["tools"], out["model"] = sorted(msg.data.get("tools") or []), msg.data.get("model")
    elif isinstance(msg, AssistantMessage):
        for b in msg.content:
            if isinstance(b, ToolUseBlock):
                name = b.name.removeprefix(PREFIX)
                out["calls"][name] = out["calls"].get(name, 0) + 1
    elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
        out["failed_calls"] += sum(bool(b.is_error) for b in msg.content if isinstance(b, ToolResultBlock))
    elif isinstance(msg, ResultMessage):
        u = msg.usage or {}
        out.update(turns=msg.num_turns, cost=msg.total_cost_usd or 0.0, api_seconds=round(msg.duration_api_ms / 1000, 1),
                   new=u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0), cached=u.get("cache_read_input_tokens", 0),
                   written=u.get("output_tokens", 0))
        if msg.is_error:
            out["error"] = f"{msg.subtype}: {msg.result or ''}"[:300]


def show(runs: list[dict[str, Any]]) -> None:
    print(f"\n{'task':9}{'way':5}{'passed':>8}{'steps':>7}{'calls':>7}{'failed':>8}{'new tok':>9}{'cached':>9}{'written':>9}"
          f"{'cost $':>8}{'seconds':>9}   (averages)")
    names = list(dict.fromkeys(r["task"] for r in runs))
    for name in [*names, "ALL TASKS"]:
        for way in ("own", "box"):
            rs = [r for r in runs if r["way"] == way and (r["task"] == name or (name == "ALL TASKS" and r["task"] != "warm-up"))]
            ok = [r for r in rs if "cost" in r]
            if not ok:
                continue

            def avg(key: str) -> float:
                return statistics.mean(r[key] for r in ok)
            calls = statistics.mean(sum(r["calls"].values()) for r in ok)
            print(f"{name:9}{way:5}{sum(r['passed'] for r in rs):>5}/{len(rs)}{avg('turns'):>7.1f}{calls:>7.1f}{avg('failed_calls'):>8.1f}"
                  f"{avg('new'):>9.0f}{avg('cached'):>9.0f}{avg('written'):>9.0f}{avg('cost'):>8.3f}{avg('seconds'):>9.1f}")
    for r in runs:
        if r["error"]:
            print(f"ERROR {r['task']} {r['way']}: {r['error']}")
    for way in ("own", "box"):
        print(f"tools Claude saw ({way}):", *sorted({t for r in runs if r["way"] == way for t in r.get("tools", [])}))
    ms = [r["file_tool_ms"] for r in runs if r["file_tool_ms"]]
    print("models:", *sorted({str(r.get("model")) for r in runs}), "| one file tool call in the box:",
          f"{statistics.median(ms)} ms" if ms else "not measured")


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--at-once", type=int, default=6)
    p.add_argument("--model")
    a = p.parse_args()
    cli = preflight().cli_path
    # First a tiny request each way: shows the fixed cost, and fills the
    # prompt cache so the first real run doesn't pay for the others.
    runs = [await one(way, None, cli, a.model) for way in ("own", "box")]
    if any(r["error"] for r in runs):
        show(runs)
        raise SystemExit("the warm-up failed, so nothing else was run")
    free = asyncio.Semaphore(a.at_once)

    async def limited(way: str, task: Task) -> dict[str, Any]:
        async with free:
            return await one(way, task, cli, a.model)
    runs += await asyncio.gather(*(limited(w, t) for _ in range(a.repeat) for t in TASKS for w in ("own", "box")))
    (HERE / "results.json").write_text(json.dumps(runs, indent=1) + "\n")
    show(runs)


if __name__ == "__main__":
    asyncio.run(main())
