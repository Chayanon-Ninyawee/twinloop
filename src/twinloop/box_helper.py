"""Runs INSIDE the box and does the agent's file and shell work there.

One JSON request per line on stdin ({"id", "tool", "args"}, or {"cancel": id}),
one JSON answer per line on stdout ({"id", "text", "error"}, plus "image" and
"type" for pictures). It checks no paths: the box holds nothing it shouldn't
reach. Commands run as the same user and could tamper with it, so twinloop
takes its answers as text for the model and nothing more.

Only the standard library, and nothing from twinloop: this file, and
box_browser.py, box_screen.py, box_vm.py and box_mcp.py next to it for the Browser, Screen
and VM tools and MCP servers, are all of twinloop that exists in the box.
"""

import base64
import importlib.util
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_LINES = 2000
MAX_LINE = 2000
MAX_TEXT = 60_000
MAX_SHELL = 30_000
MAX_READ = 50 << 20  # a bigger file isn't loaded at all
MAX_IMAGE = 3_500_000
MAX_FILE = 20 << 30  # one file any program in the box may write
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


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
    if not p.exists():
        raise ToolError(f"{path} does not exist in the box. The current folder is {os.getcwd()}.")
    if not p.is_file():
        raise ToolError(f"{path} is not a regular file.")
    if p.stat().st_size > MAX_READ:
        raise ToolError(f"{path} is {p.stat().st_size >> 20} MB. Use a command such as head, tail or grep on it.")
    return p.read_bytes()


def load_text(path):
    try:
        return load(path).decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{path} is not a UTF-8 text file. Use a command such as file, xxd or iconv on it.") from None


def pdf(path, pages):
    if not shutil.which("pdftotext"):
        raise ToolError("pdftotext isn't installed on this computer, so PDF files can't be read.")
    first, _, last = str(pages or "1-20").partition("-")
    if not first.isdigit() or not (last or first).isdigit():
        raise ToolError('pages looks like "3" or "1-20"')
    r = subprocess.run(["pdftotext", "-layout", "-f", first, "-l", last or first, "--", os.path.abspath(path), "-"],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if r.returncode:
        raise ToolError(r.stderr.decode("utf-8", "replace")[:2000])
    text = r.stdout.decode("utf-8", "replace").replace("\f", "\n[next page]\n")
    return f"[text of pages {first}-{last or first}]\n" + cut(text, MAX_TEXT, "Read fewer pages.")


def read(file_path, offset=1, limit=MAX_LINES, pages=None):
    kind = Path(file_path).suffix.lower()
    if kind in IMAGES:
        data = load(file_path)
        if len(data) > MAX_IMAGE:
            raise ToolError(f"the picture is too big ({len(data) >> 20} MB). Make a smaller copy first.")
        return {"text": f"[picture {file_path}]", "image": base64.b64encode(data).decode(), "type": IMAGES[kind]}
    if kind == ".pdf":
        load(file_path)
        return pdf(file_path, pages)
    text = load_text(file_path)
    if not text:
        return "[the file is empty]"
    lines = text.removesuffix("\n").split("\n")  # only \n ends a line, as in editors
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
    # In place, so the file's mode and links stay as they are.
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def write(file_path, content):
    p = Path(file_path)
    if p.exists() and not p.is_file():
        raise ToolError(f"{file_path} is not a regular file.")
    p.parent.mkdir(parents=True, exist_ok=True)
    save(p, content)
    return f"Wrote {file_path}"


def edit(file_path, old_string, new_string, replace_all=False):
    if not old_string:
        raise ToolError("old_string is empty. Use Write to create a file.")
    if old_string == new_string:
        raise ToolError("old_string and new_string are the same")
    text = load_text(file_path)
    found = text.count(old_string)
    if not found and "\r\n" in text and "\r" not in old_string:
        # Read doesn't show \r, so the agent can't know about it.
        old_string, new_string = old_string.replace("\n", "\r\n"), new_string.replace("\n", "\r\n")
        found = text.count(old_string)
    if not found:
        raise ToolError("old_string was not found. It must match the file exactly, spaces included.")
    if found > 1 and not replace_all:
        raise ToolError(f"old_string was found {found} times. Add lines around it to make it unique, or set replace_all.")
    save(file_path, text.replace(old_string, new_string))
    return f"Edited {file_path}" + (f" ({found} places)" if found > 1 else "")


def rg(args):
    exe = shutil.which("rg")
    if not exe:
        raise ToolError("ripgrep (rg) isn't installed on this computer. Use find and grep in Bash.")
    r = subprocess.run([exe, "--no-config", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if r.returncode > 1 and not r.stdout:
        raise ToolError(r.stderr.decode("utf-8", "replace").strip()[:2000])
    return r.stdout.decode("utf-8", "replace").splitlines()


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
    return first_of(sorted(rg(["--files", "--hidden", "--glob", "!.git", "--glob", pattern, "--", path]), key=age), 200)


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


running = {}  # request id -> its command


def bash(command, timeout=120, _id=None):
    # The output goes to a file, not a pipe: a server started with & would
    # keep a pipe open, and the call would wait for it.
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(["/bin/bash", "-c", command], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
        running[_id] = p
        late = False
        try:
            p.wait(min(max(float(timeout), 1), 3600))
        except subprocess.TimeoutExpired:
            late = True
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        finally:
            running.pop(_id, None)
        size = out.seek(0, 2)
        out.seek(0)
        if size > 4 * MAX_SHELL:  # don't load gigabytes to show their ends
            head = out.read(2 * MAX_SHELL)
            out.seek(size - 2 * MAX_SHELL)
            text = head.decode("utf-8", "replace")[:MAX_SHELL // 2] + f"\n\n[... about {size - MAX_SHELL} bytes left out. Send the output " \
                "to a file and read parts of it. ...]\n\n" + out.read(2 * MAX_SHELL).decode("utf-8", "replace")[-MAX_SHELL // 2:].strip("\n")
        else:
            text = cut(out.read().decode("utf-8", "replace").strip("\n"), MAX_SHELL, "Send the output to a file and read parts of it.")
    if late:
        raise ToolError(f"{text}\n[stopped after {timeout} seconds]")
    if p.returncode:
        raise ToolError(f"Exit code {p.returncode}\n{text}")
    return text or "[no output]"


_drivers = {}  # box_browser.py, box_screen.py, box_vm.py and box_mcp.py, once they're needed
_driving = {}  # request id -> which of them has it
_loading = threading.Lock()


def drive(name, args, _id):
    with _loading:
        if name not in _drivers:
            path = Path(__file__).with_name(f"{name}.py")
            if not path.is_file():
                raise ToolError(f"there is no {name.removeprefix('box_')} in this box")
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _drivers[name] = module
    driver = _driving[_id] = _drivers[name]
    try:
        return driver.run(args, _id)
    except driver.Problem as exc:
        raise ToolError(str(exc)) from None
    finally:
        _driving.pop(_id, None)


def browser(_id=None, **args):
    return drive("box_browser", args, _id)


def screen(_id=None, **args):
    return drive("box_screen", args, _id)


def vm(_id=None, **args):
    return drive("box_vm", args, _id)


def mcp(_id=None, **args):
    return drive("box_mcp", args, _id)


TOOLS = {"Read": read, "Write": write, "Edit": edit, "Glob": glob, "Grep": grep, "Bash": bash, "Browser": browser, "Screen": screen, "VM": vm,
         "MCP": mcp}
_out = threading.Lock()


def answer(req):
    try:
        args = {k: v for k, v in req["args"].items() if not k.startswith("_")}
        if req["tool"] in ("Bash", "Browser", "Screen", "VM", "MCP"):
            args["_id"] = req["id"]
        out, error = TOOLS[req["tool"]](**args), False
    except ToolError as exc:
        out, error = str(exc), True
    except Exception as exc:  # the agent can act on it; the helper must stay up
        out, error = f"{type(exc).__name__}: {exc}", True
    line = json.dumps({"id": req["id"], "error": error, **(out if isinstance(out, dict) else {"text": out})})
    with _out:
        print(line, flush=True)


def main():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE, MAX_FILE))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a write that is too big fails instead of ending us
    try:  # when memory runs out, the box goes first, not your desktop
        Path("/proc/self/oom_score_adj").write_text("900")
    except OSError:
        pass
    print(json.dumps({"id": 0, "text": "ready", "error": False}), flush=True)
    with ThreadPoolExecutor(32) as pool:
        for line in sys.stdin:
            req = json.loads(line)
            if "cancel" in req:
                p = running.get(req["cancel"])
                if p is not None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except OSError:
                        pass
                elif (driver := _driving.get(req["cancel"])) is not None:
                    driver.cancel(req["cancel"])
            else:
                pool.submit(answer, req)


if __name__ == "__main__":
    main()
