"""`@` in the input box: which files it offers, in which order, and what ends
up in the message. The last tests use the real UI in a pseudo-terminal."""

import asyncio
import contextlib
import os
import subprocess
import time

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import tests.test_busy_terminal as terminal
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_terminal import start  # noqa: F401
from twinloop import mentions
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.inputs import INTERRUPT, PromptInput
from twinloop.mentions import Files, TooSlow, as_written, fit, list_project, rank


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=folder, check=True, capture_output=True)


def put(root, *names, text="x\n"):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return root


# -- the list ------------------------------------------------------------------------

def test_files_and_folders_new_ones_too_but_not_deleted_ones(repo):
    put(repo, "a.py", "src/deep/b.py", "gone.py")
    git(repo, "add", "-A")
    put(repo, "new.py")
    (repo / "gone.py").unlink()
    assert list_project(repo) == ["a.py", "new.py", "src/", "src/deep/", "src/deep/b.py"]


@pytest.mark.parametrize("is_repo", [True, False])
def test_gitignore_counts_also_without_a_repository(tmp_path, is_repo):
    root = tmp_path / "p"
    put(root, "keep.py", "x.log", "out/a.o", "sub/keep.txt", "sub/drop.txt", "node_modules/m/index.js")
    put(root, ".gitignore", text="*.log\nout/\n")
    put(root, "sub/.gitignore", text="drop.txt\n")
    if is_repo:
        git(root, "init", "-q")
    assert list_project(root) == [".gitignore", "keep.py", "sub/", "sub/.gitignore", "sub/keep.txt"]
    assert (root / ".git").exists() == is_repo


def test_a_project_that_is_a_folder_in_a_repository(repo):
    put(repo, "other.py", "app/a.py", "app/x.log")
    put(repo, ".gitignore", text="*.log\n")
    assert list_project(repo / "app") == ["a.py"]


def test_repositories_inside_the_project(repo):
    put(repo, "a.py", "lib/b.py", "lib/c.log", "lib/.env")
    put(repo, "lib/.gitignore", text="*.log\n")
    git(repo / "lib", "init", "-q")
    git(repo / "lib", "add", "-f", "b.py", ".env")
    assert list_project(repo) == ["a.py", "lib/", "lib/.gitignore", "lib/b.py"]


def test_secret_files_are_never_offered(repo):
    put(repo, "a.py", ".env", ".env.example", "conf/server.pem", "only/id_rsa", ".env.shared")
    git(repo, "add", "-f", ".env.shared")  # git shows this one anyway: the agent has it too
    (repo / "harmless").symlink_to(".env")
    (repo / "outside").symlink_to("/nowhere/id_ed25519")
    put(repo, "real.txt")
    (repo / "x.pem").symlink_to("real.txt")  # the box hides what a secret name leads to
    assert list_project(repo) == [".env.example", ".env.shared", "a.py"]
    assert {".env", "conf/server.pem", "only/"} <= set(list_project(repo, show_secrets=True))


def test_secret_files_stay_out_when_there_are_too_many_to_hide(repo, monkeypatch):
    monkeypatch.setattr("twinloop.secretfiles.MAX_FILES", 1)
    put(repo, "a.py", ".env", "b.pem", "c.key")
    assert list_project(repo) == ["a.py"]


def test_private_places_of_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    put(tmp_path, "notes.txt", ".bash_history", ".config/x/cookies")
    assert list_project(tmp_path) == ["notes.txt"]


def test_listing_runs_no_program_of_the_project(repo, tmp_path):
    put(repo, "a.py")
    evil = tmp_path / "evil"
    evil.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    evil.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(evil))
    put(repo, ".git/hooks/post-index-change", text=evil.read_text())
    (repo / ".git/hooks/post-index-change").chmod(0o755)
    assert list_project(repo) == ["a.py"] and not (tmp_path / "ran").exists()


def test_odd_names_go_through_shown(repo):
    put(repo, "two\nlines", "esc\x1b[2J.py", "caf\u00e9.py", "right\u202eleft")
    with open(os.fsencode(repo) + b"/latin\xe9.txt", "w"):
        pass
    names = list_project(repo)
    assert "two\\x0alines" in names and "esc\\x1b[2J.py" in names and "caf\u00e9.py" in names
    assert len(names) == 5 and all(n.isprintable() for n in names)


# -- the order -----------------------------------------------------------------------

def test_best_matches_first():
    paths = ["docs/", "docs/inputs.md", "src/", "src/inputs.py", "src/my_inputs.py", "src/reinputs.py", "inputs/old/x.py",
             "src/i_n_p_u_t_s.py", "README.md"]
    assert rank(paths, "INPUTS.py")[0] == "src/inputs.py"
    assert rank(paths, "inputs") == ["src/inputs.py", "docs/inputs.md", "inputs/old/x.py", "src/my_inputs.py", "src/reinputs.py",
                                     "src/i_n_p_u_t_s.py"]
    assert rank(paths, "srcinp")[0] == "src/inputs.py"  # letters in this order are enough
    assert rank(paths, "readme") == ["README.md"] and rank(paths, "zq") == []
    assert rank(paths, "")[:3] == ["README.md", "docs/", "src/"]  # the top of the project
    assert "src/" not in rank(paths, "src/") and rank(paths, "src/")[0] == "src/inputs.py"
    assert len(rank([f"f{i}" for i in range(500)], "f")) == mentions.MOST


def test_as_written_and_fit():
    assert as_written("src/a.py") == "src/a.py"
    assert as_written("my file.txt") == '"my file.txt"'
    assert as_written('a "b".txt') == "'a \"b\".txt'"
    assert as_written("a'\"b") == '"a\'\\"b"'
    assert fit("src/a.py", 20) == "src/a.py" and fit("very/long/way/to/a.py", 8) == "…to/a.py"


def test_fast_with_20000_files(repo):
    for i in range(100):
        (repo / f"pkg_{i}").mkdir()
        for j in range(200):
            (repo / f"pkg_{i}/module_{j}.py").touch()
    begin = time.monotonic()
    names = list_project(repo)
    assert len(names) == 20_100 and time.monotonic() - begin < 5
    for query in ("", "m", "module_19", "pkg7mod3", "nothing_like_it", "e" * 30):
        begin = time.monotonic()
        rank(names, query)
        assert time.monotonic() - begin < 0.25, query  # about 0.02 s


# -- the box -------------------------------------------------------------------------

@pytest.fixture
def box(tmp_path, repo):
    put(repo, "src/alpha.py", "src/beta.py", "my file.txt", "my docs/plan b.md", ".env", "dataclass.py", "example.com")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        b = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        b.files = Files(repo)
        yield b, pipe


@contextlib.asynccontextmanager
async def reading(box, kind="task"):
    b, pipe = box
    t = asyncio.ensure_future(b.read("❯ ", kind))
    while not b.tasks.app.is_running:
        await asyncio.sleep(0.005)
    try:
        yield b.tasks.default_buffer, t
    finally:
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t


def offered(buf):
    return [c.text for c in buf.complete_state.completions] if buf.complete_state else []


async def until(what, seconds=5):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end
        await asyncio.sleep(0.01)


async def settle(box, keys):
    box[1].send_text(keys)
    await asyncio.sleep(0.4)


def paste(text):
    return f"\x1b[200~{text}\x1b[201~"


async def test_filters_as_you_type_and_enter_takes_the_chosen_one(box):
    async with reading(box) as (buf, t):
        box[1].send_text("look at @")
        await until(lambda: "src/" in offered(buf))
        assert ".env" not in offered(buf)
        box[1].send_text("alp")
        await until(lambda: offered(buf)[:1] == ["src/alpha.py"])
        box[1].send_text("x")
        await until(lambda: buf.text.endswith("x") and not offered(buf))
        box[1].send_text("\x7f")  # a correction
        await until(lambda: offered(buf)[:1] == ["src/alpha.py"])
        await settle(box, "\t")
        assert buf.text == "look at src/alpha.py"
        await settle(box, "\r")
        assert buf.text == "look at src/alpha.py" and not buf.complete_state and not t.done()
        await settle(box, "\rplease\x13")
        assert await t == "look at src/alpha.py\nplease"


async def test_enter_without_a_choice_is_a_new_line_and_never_sends(box):
    async with reading(box) as (buf, t):
        box[1].send_text("@alp")
        await until(lambda: offered(buf))
        await settle(box, "\r")
        assert buf.text == "@alp\n" and not t.done()


async def test_arrows_choose_too(box):
    async with reading(box) as (buf, _):
        box[1].send_text("@.py")
        await until(lambda: len(offered(buf)) == 3)
        want = offered(buf)
        await settle(box, "\x1b[B\x1b[B")
        assert buf.text == want[1]
        await settle(box, "\x1b[A\r")
        assert buf.text == want[0]


async def test_a_folder_then_what_is_in_it(box):
    async with reading(box) as (buf, _):
        box[1].send_text("@src")
        await until(lambda: "src/" in offered(buf))
        await settle(box, "\t\r")
        assert buf.text == "src/"
        box[1].send_text("be")
        await until(lambda: offered(buf) == ["src/beta.py"])
        await settle(box, "\t\r")
        assert buf.text == "src/beta.py"


async def test_names_with_spaces(box):
    async with reading(box) as (buf, _):
        box[1].send_text("see @myfi")
        await until(lambda: '"my file.txt"' in offered(buf))
        await settle(box, "\t\r")
        assert buf.text == 'see "my file.txt"'
        box[1].send_text(' and @"plan b')
        await until(lambda: offered(buf) == ['"my docs/plan b.md"'])
        await settle(box, "\t\r")
        assert buf.text == 'see "my file.txt" and "my docs/plan b.md"'


async def test_an_address_or_pasted_code_does_not_open_it(box):
    async with reading(box) as (buf, _):
        for keys in ("me@example", paste("@dataclass"), paste("x = 1\r\n@data"), "@" + "\x7f" + paste("@data"), paste("me@example.com")):
            await settle(box, keys)
            assert not buf.complete_state, keys
            await settle(box, "c")  # and typing on after it
            assert not buf.complete_state, keys
            await settle(box, "\r")
        assert "x = 1\n@datac\n" in buf.text
        await settle(box, paste("@alph"))
        box[1].send_text("\t")  # unless you ask
        await until(lambda: buf.text.endswith("\nsrc/alpha.py"))


async def test_esc_closes_it(box):
    async with reading(box) as (buf, t):
        box[1].send_text("@alp")
        await until(lambda: offered(buf))
        box[1].send_text("\x1b")
        await until(lambda: not buf.complete_state)
        await asyncio.sleep(0.4)
        assert not buf.complete_state and buf.text == "@alp" and not t.done()


async def test_while_an_approval_waits_tab_is_for_the_approval(box):
    async with reading(box, "busy") as (buf, _):
        box[1].send_text("@alp")
        await until(lambda: offered(buf))
        assert box[0].composing()
        box[0].waiting = True
        await settle(box, "\t")
        assert box[0].answer_now and buf.text == "@alp"


async def test_the_next_message_starts_without_a_mention(box):
    async with reading(box) as (buf, t):
        box[1].send_text("@src")
        await until(lambda: "src/" in offered(buf))
        await settle(box, "\t\r\x13")
        assert await t == "src/"
    async with reading(box) as (buf, _):
        await settle(box, "src/al")
        assert not buf.complete_state


async def test_a_new_file_is_there_at_the_next_mention(box, repo):
    async with reading(box) as (buf, _):
        box[1].send_text("@alp")
        await until(lambda: offered(buf))
        put(repo, "alpine.py")
        box[1].send_text(" @alp")
        await until(lambda: "alpine.py" in offered(buf))


async def test_a_project_that_is_too_big_says_so(box, monkeypatch):
    def slow(*_):
        raise TooSlow

    monkeypatch.setattr(mentions, "list_project", slow)
    async with reading(box) as (buf, t):
        await settle(box, "@alp")
        assert not buf.complete_state and "too many files" in "".join(x[1] for x in box[0]._status())
        await settle(box, " ok\x13")
        assert await t == "@alp ok"


async def test_a_slow_list_does_not_hold_up_typing_or_leaving(box, monkeypatch):
    monkeypatch.setattr(mentions, "list_project", lambda *_: time.sleep(1.5) or ["src/alpha.py"])
    async with reading(box) as (buf, t):
        begin = time.monotonic()
        box[1].send_text("@al")
        await until(lambda: buf.text == "@al", 1)
        box[1].send_text("\x03\x03")  # two: with text in the box the first only says how to exit (test_ctrl_c.py)
        assert await t is INTERRUPT and time.monotonic() - begin < 1


@needs_bwrap
def test_the_cli_does_not_attach_a_mentioned_file_itself(gate, proj):  # noqa: F811
    """It would read it from the project, past the gate."""
    async def noone(ev):
        pass

    assert ClaudeSDKEngine(gate, proj).build_options(noone).env["CLAUDE_CODE_DISABLE_FILE_MENTIONS"] == "1"


# -- on the screen -------------------------------------------------------------------

def test_the_list_on_the_screen_while_a_task_runs(start, tmp_path):  # noqa: F811
    t = start("slow")
    t.until("Thinking…")
    project = tmp_path / "proj"
    put(project, *(f"src/part_{i}.py" for i in range(20)), "src/the one.py", ".env")
    (project / "bad\x1b[2J\nname.py").touch()
    t.send("read @part_1")
    t.until("src/part_1.py")
    lines = t.screen.splitlines()
    box_end = next(i for i, line in enumerate(lines) if line.startswith("╰"))
    assert "src/part_1.py" in lines[box_end + 1] and "read @part_1" in t.screen and "Tab or ↓" in t.screen
    assert "Pondering." in t.screen
    t.send("\t\r")
    assert "read src/part_1.py" in t.screen and "src/part_10.py" not in t.screen and t.screen.count("╭") == 1
    t.send(" @badname")
    t.until("bad\\x1b[2J\\x0aname.py")
    t.send("\t\r\x13")
    assert "queued: read src/part_1.py bad\\x1b[2J\\x0aname.py" in t.screen


def test_a_narrow_terminal_shows_the_end_of_a_long_path(tmp_path, monkeypatch, request):
    monkeypatch.setattr(terminal, "COLS", 60)
    t = request.getfixturevalue("start")("slow")
    put(tmp_path / "proj", "deep/" * 14 + "the_end.py")
    t.send("@the_end")
    t.until("/the_end.py")
    assert "…" in next(line for line in t.screen.splitlines() if "/the_end.py" in line)
