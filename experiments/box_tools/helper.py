"""Runs INSIDE the box and does the agent's file and shell work there.

One JSON request per line on stdin ({"id", "tool", "args"}), one JSON answer
per line on stdout ({"id", "text", "error"}). It checks no paths: the box has
nothing in it except the project, so there is nothing to protect in here.
Only the standard library, because the box has only the system's Python.
"""

import json
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_LINES = 2000
MAX_LINE = 2000
MAX_TEXT = 60_000
MAX_SHELL = 30_000


class ToolError(Exception):
    pass


def cut(text, limit, hint):
    """Keep the start and the end, and always say what is missing."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n[... {len(text) - 2 * half} characters left out. {hint} ...]\n\n{text[-half:]}"


def load(path):
    p = Path(path)
    if p.is_dir():
        raise ToolError(f"{path} is a folder. Use Glob or ls.")
    try:
        data = p.read_bytes()
    except FileNotFoundError:
        raise ToolError(f"{path} does not exist. The current folder is {os.getcwd()}.") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{path} is not a text file.") from None


def read(file_path, offset=1, limit=MAX_LINES):
    text = load(file_path)
    if not text:
        return "[the file is empty]"
    # Only \n ends a line, as in editors and in Claude's own tool.
    lines = text.removesuffix("\n").split("\n")
    first = max(int(offset), 1)
    if first > len(lines):
        raise ToolError(f"the file has only {len(lines)} lines")
    out, size, n = [], 0, first
    for n in range(first, min(first + max(int(limit), 1), len(lines) + 1)):
        line = lines[n - 1]
        if len(line) > MAX_LINE:
            line = f"{line[:MAX_LINE]} [line cut, {len(line)} characters]"
        size += len(line)
        if out and size > MAX_TEXT:
            n -= 1
            break
        out.append(f"{n}\t{line}")
    if n < len(lines):
        out.append(f"[lines {first}-{n} of {len(lines)}; use offset and limit for the rest]")
    return "\n".join(out)


def save(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def write(file_path, content):
    p = Path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    save(p, content)
    return f"Wrote {file_path}"


def edit(file_path, old_string, new_string, replace_all=False):
    if not old_string:
        raise ToolError("old_string is empty. Use Write to create a file.")
    if old_string == new_string:
        raise ToolError("old_string and new_string are the same")
    text = load(file_path)
    found = text.count(old_string)
    if not found:
        raise ToolError("old_string was not found. It must match the file exactly, spaces included.")
    if found > 1 and not replace_all:
        raise ToolError(f"old_string was found {found} times. Add lines around it to make it unique, or set replace_all.")
    save(file_path, text.replace(old_string, new_string))
    return f"Edited {file_path}" + (f" ({found} places)" if found > 1 else "")


def rg(args):
    r = subprocess.run(["rg", "--no-config", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                       timeout=60)
    if r.returncode > 1 and not r.stdout:
        raise ToolError(r.stderr.strip()[:2000])
    return r.stdout.splitlines()


def first_of(lines, limit):
    if len(lines) <= limit:
        return "\n".join(lines) or "No matches"
    return "\n".join(lines[:limit]) + f"\n[{len(lines) - limit} more lines left out; narrow the search or raise head_limit]"


def glob(pattern, path="."):
    def age(f):
        try:
            return -os.stat(f).st_mtime
        except OSError:
            return 0.0
    files = rg(["--files", "--hidden", "--glob", "!.git", "--glob", pattern, "--", path])
    return first_of(sorted(files, key=age), 200)


def grep(pattern, path=".", glob=None, output_mode="files_with_matches", context=0, ignore_case=False, head_limit=250):
    args = ["--hidden", "--glob", "!.git", "--max-columns", "500", "--max-columns-preview", "--sort", "path"]
    if glob:
        args += ["--glob", glob]
    if ignore_case:
        args.append("-i")
    if output_mode == "files_with_matches":
        args.append("-l")
    elif output_mode == "count":
        args += ["-c", "--with-filename"]
    else:
        args += ["-n", "--with-filename", "--no-heading", "-C", str(int(context))]
    return cut(first_of(rg([*args, "-e", pattern, "--", path]), max(int(head_limit), 1)), MAX_TEXT, "Narrow the search.")


def bash(command, timeout=120):
    # Its own process group, so a timeout also ends what it started.
    p = subprocess.Popen(["bash", "-c", command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         start_new_session=True)
    try:
        out, _ = p.communicate(timeout=min(max(float(timeout), 1), 600))
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        raise ToolError(cut(out.decode("utf-8", "replace"), MAX_SHELL, "") + f"\n[stopped after {timeout} seconds]") from None
    text = cut(out.decode("utf-8", "replace").strip("\n"), MAX_SHELL, "Send the output to a file and read parts of it.")
    if p.returncode:
        raise ToolError(f"Exit code {p.returncode}\n{text}")
    return text or "[no output]"


TOOLS = {"Read": read, "Write": write, "Edit": edit, "Glob": glob, "Grep": grep, "Bash": bash}
_out = threading.Lock()


def answer(line):
    req = json.loads(line)
    try:
        text, error = TOOLS[req["tool"]](**req["args"]), False
    except ToolError as exc:
        text, error = str(exc), True
    except Exception as exc:  # the agent can act on it; the helper must stay up
        text, error = f"{type(exc).__name__}: {exc}", True
    with _out:
        print(json.dumps({"id": req["id"], "text": text, "error": error}), flush=True)


def main():
    with ThreadPoolExecutor(8) as pool:
        for line in sys.stdin:
            pool.submit(answer, line)


if __name__ == "__main__":
    main()
