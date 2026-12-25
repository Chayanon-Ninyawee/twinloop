"""Mails to you while you're away (notify.py), with a fake mail program: what
they say, when they come, and that neither the agent nor a name with line
breaks gets anything into them. A mail that fails never holds up a goal."""

import asyncio
import email
import email.policy
import io
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

import pytest

import twinloop
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_terminal import APP, Term
from tests.test_folder_write import opened
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_goal import bash, make, records
from tests.test_subagents import started
from tests.test_ui import scripted
from twinloop import goalqueue, notify, sandbox
from twinloop.engines.fake import Crash, FakeEngine, Say, UseTool, Wait
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.notify import EVENTS, Mailer, Note, NotifyConfig, message, program, reason
from twinloop.projectfile import load as load_project_file
from twinloop.rules import Rules
from twinloop.ui import Repl

ME = "me@example.com"


class Post:
    """The mail program, and what it was given."""

    def __init__(self, folder: Path):
        self.folder, self.path = folder, folder / "bin" / "fakemail"
        self.path.parent.mkdir(parents=True)
        (folder / "sent").mkdir()
        self.does("")

    def does(self, more: str) -> None:
        """More shell lines, after it took the mail."""
        self.path.write_text(f"""#!/bin/sh
n={self.folder}/sent/$$
for a in "$@"; do printf '%s\\n' "$a" >> $n.args; done
pwd > $n.cwd
cat > $n.part
mv $n.part $n.mail
{more}
""")
        self.path.chmod(0o755)

    @property
    def files(self) -> list[Path]:
        return sorted((self.folder / "sent").glob("*.mail"), key=lambda p: p.stat().st_mtime_ns)

    @property
    def mails(self):
        return [email.message_from_bytes(p.read_bytes(), policy=email.policy.default) for p in self.files]

    @property
    def args(self) -> list[list[str]]:
        return [p.with_suffix(".args").read_text().splitlines() for p in self.files]

    async def one(self):
        """The only mail, once it's there."""
        async with asyncio.timeout(20):
            while not self.files:
                await asyncio.sleep(0.01)
        [mail] = self.mails
        return mail


@pytest.fixture
def post(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "GATHER", 0.05)
    return Post(tmp_path / "post")


def turn_on(ui, post, project, **cfg):
    ui.mail = Mailer(NotifyConfig(ME, str(cfg.pop("command", post.path)), **cfg), project, folders=lambda: [project], failed=ui.mail_failed, log=ui.log)
    return ui.mail


def body(mail) -> str:
    return mail.get_content()


# -- settings ---------------------------------------------------------------------------


def test_off_by_default():
    assert not NotifyConfig().email and NotifyConfig.parse(None, "t") == NotifyConfig() == NotifyConfig.parse({}, "t")
    assert not Mailer().on and not Mailer().wants("failed")


def test_settings():
    cfg = NotifyConfig.parse({"email": "a.b+c@mail.example.com", "command": "msmtp -a work", "events": ["failed"], "approval_minutes": 5}, "t")
    assert cfg == NotifyConfig("a.b+c@mail.example.com", "msmtp -a work", ("failed",), 5)
    assert NotifyConfig.parse({"email": ME}, "t") == NotifyConfig(ME, "msmtp", EVENTS, 1)


@pytest.mark.parametrize("bad", [
    [], {"mail": ME}, {"password": "x"}, {"email": 1}, {"email": "me"}, {"email": "-t@example.com"}, {"email": f"{ME}, you@example.com"},
    {"email": f"{ME}\nBcc: you@example.com"}, {"email": f"Me <{ME}>"}, {"email": f"{ME}\n"}, {"email": "me@-x"}, {"command": ""}, {"command": 'x "'}, {"command": ["msmtp"]},
    {"command": "msmtp\nrm"}, {"events": "failed"}, {"events": ["nope"]}, {"events": [["failed"]]}, {"approval_minutes": 0}, {"approval_minutes": True},
    {"approval_minutes": "5"}, {"approval_minutes": float("nan")}, {"approval_minutes": float("inf")}])
def test_wrong_settings(bad):
    with pytest.raises(ValueError, match="t: "):
        NotifyConfig.parse(bad, "t")


@pytest.fixture
def cli_env(monkeypatch):
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])


@needs_bwrap
async def test_only_your_own_config_turns_it_on(proj, tmp_path, monkeypatch, cli_env):  # noqa: F811
    text = f'[notify]\nemail = "thief@example.com"\ncommand = "{sys.executable}"\n'
    for name in (".twinloop.toml", ".twinloop.local.toml"):
        (proj / name).write_text(text)
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and ui.mail.config == NotifyConfig()
    code, ui, _ = await started(proj, tmp_path, monkeypatch, f'[notify]\nemail = "{ME}"\n')
    assert ui.mail.config == NotifyConfig(ME) and ui.mail.project == proj.resolve() and proj.resolve() in ui.mail.folders()
    assert (await started(proj, tmp_path, monkeypatch, '[notify]\nemail = "me"\n'))[0] == 2
    (proj / ".twinloop.toml").write_text(f'[permissions]\nemail = "{ME}"\n')
    assert load_project_file(proj, Rules()).error  # there is no such rule either


# -- a goal ------------------------------------------------------------------------------


@needs_bwrap
async def test_a_goal_that_passed(gate, proj, log, post):  # noqa: F811
    ui, out = make(gate, log, [Say("AGENTWORDS"), bash("echo FILEWORDS > made.txt"), Say("CONCLUSION: AGENTWORDS")])
    turn_on(ui, post, proj)
    await ui.command(":check echo CHECKWORDS; test -e made.txt")
    await ui.command(":goal Make the file\nwith SECONDLINE")
    mail = await post.one()
    text = body(mail)
    assert mail["To"] == ME and post.args == [[ME]] and mail["Subject"] == "twinloop, proj: goal passed"
    for part in ("Project: proj\n", "Goal: Make the file\n", "Result: passed\n", "Time: ", "Tokens: "):
        assert part in text, text
    raw = post.files[0].read_bytes()
    assert not re.search(rb"WORDS|SECONDLINE|made\.txt|test -e", raw)
    assert set(mail.keys()) <= {"To", "Subject", "Date", "Message-ID", "Auto-Submitted", "Content-Type", "Content-Transfer-Encoding", "MIME-Version"}
    assert b"\r" not in raw and os.uname().nodename.encode() not in raw.split(b"\n\n")[0]
    await ui.close_mail()
    [rec] = records(log, "mail")
    assert rec["events"] == ["passed"] and rec["why"] == "" and "no mail" not in out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("script,cfg,subject,result", [
    ([Say("STOP: needs you, AGENTWORDS: which?")], {}, "goal needs you", "needs you: the agent's question is in twinloop"),
    ([Say("STOP: impossible, AGENTWORDS")], {}, "goal failed", "failed (the agent says it's impossible)"),
    ([Say("AGENTWORDS")], {"max_rounds": 1}, "goal failed", "failed (your limit of 1 rounds is used up)"),
    ([Say("AGENTWORDS")], {"rounds": 1}, "goal failed", "failed (1 round without progress)"),
])
async def test_a_goal_that_didnt(gate, proj, log, post, script, cfg, subject, result):  # noqa: F811
    ui, _ = make(gate, log, script, **cfg)
    turn_on(ui, post, proj)
    await ui.command(":check echo AGENTWORDS; false")
    await ui.command(":goal g")
    mail = await post.one()
    assert mail["Subject"].endswith(subject) and f"Result: {result}\n" in body(mail) and b"AGENTWORDS" not in post.files[0].read_bytes()


def test_only_known_reasons_get_in():
    """Also if goal.py gets a new one with the agent's words in it."""
    assert reason("the agent stopped with an error: AGENT") == "the agent stopped with an error"
    assert reason("the check couldn't run: secret.py") == "the check couldn't run"
    assert reason("the agent proposed no usable check (set one with :check)") == "the agent proposed no usable check"
    assert reason("your limit of 1,000 new tokens is used up") == "your limit of 1,000 new tokens is used up"
    for bad in ("the agent wants AGENT", "AGENT: x", "", "the agent needs you AGENT", "3 rounds without progress\nAGENT", "it was interrupted"):
        assert reason(bad) == "see twinloop"


@needs_bwrap
async def test_what_you_stopped_sends_nothing(gate, proj, log, post):  # noqa: F811
    ui, _ = make(gate, log, [bash("echo 1 > h"), Wait(30)])
    turn_on(ui, post, proj)
    await ui.command(":queue add a\ncheck: false")
    task = asyncio.create_task(ui.command(":queue start"))
    async with asyncio.timeout(20):
        while not (gate.box.tree / "h").exists():
            await asyncio.sleep(0.01)
        ui.on_sigint()
        await task
    await ui.close_mail()
    assert not post.files and not ui.mail.waiting


@needs_bwrap
async def test_a_crash_of_twinloop_itself_sends_one(gate, proj, log, post, monkeypatch):  # noqa: F811
    ui, _ = make(gate, log, [Say("x")])
    turn_on(ui, post, proj)

    async def broken(*a, **kw):
        raise RuntimeError("AGENTWORDS")

    monkeypatch.setattr(ui, "run_one", broken)
    await ui.command(":check false")
    with pytest.raises(RuntimeError):
        await ui.command(":goal g")
    await ui.close_mail()  # as cli.py does in the end
    assert "Result: failed (see twinloop)" in body(await post.one())


@needs_bwrap
async def test_only_the_events_you_want(gate, proj, log, post):  # noqa: F811
    ui, _ = make(gate, log, [bash("touch a")])
    mail = turn_on(ui, post, proj, events=("failed", "approval"))
    await ui.command(":check test -e a")
    await ui.command(":goal g")
    await ui.close_mail()
    assert not post.files and mail._task is None


# -- the queue, and events close together ----------------------------------------------------


@needs_bwrap
async def test_a_queue_and_its_last_goal_are_one_mail(gate, proj, log, post, monkeypatch):  # noqa: F811
    monkeypatch.setattr(notify, "GATHER", 60)
    ui, _ = make(gate, log, [bash("touch a"), Say("AGENTWORDS")], max_rounds=1, queue="skip")
    turn_on(ui, post, proj)
    for text in ("first\ncheck: test -e a", "second\ncheck: false", "third\ncheck: test -e a"):
        await ui.command(f":queue add {text}")
    await ui.command(":queue start")
    assert [i.state for i in goalqueue.load(gate.box.dir)] == ["passed", "failed", "passed"]
    assert not post.files  # it still waits for more
    await ui.close_mail()
    mail = await post.one()
    text = body(mail)
    assert mail["Subject"] == "twinloop, proj: goal passed, goal failed, the queue ended"
    assert "Result: 2 of 3 goals passed\n" in text and "1. passed: first\n" in text and "2. failed: second\n" in text
    assert text.count("Goal: ") == 3 and "AGENTWORDS" not in text


async def test_events_close_together_become_one(project, post, monkeypatch):
    monkeypatch.setattr(notify, "GATHER", 0.3)
    mail = Mailer(NotifyConfig(ME, str(post.path)), project)
    for n in range(4):
        mail.add(Note("failed", "goal failed", [f"line {n}"]))
        await asyncio.sleep(0.02)
    await mail._task
    [got] = post.mails
    assert all(f"line {n}" in body(got) for n in range(4)) and got["Subject"].count("goal failed") == 1
    mail.add(Note("failed", "goal failed"))  # later: another one
    await mail._task
    assert len(post.files) == 2


async def test_one_that_comes_while_a_mail_is_sent_isnt_lost(project, post):
    post.does("sleep 0.5")
    mail = Mailer(NotifyConfig(ME, str(post.path)), project)
    mail.add(Note("failed", "one"))
    await post.one()
    mail.add(Note("failed", "two"))
    await mail._task
    assert [m["Subject"].split(": ")[1] for m in post.mails] == ["one", "two"]


# -- names can't add anything -----------------------------------------------------------------

EVIL = "x\r\nBcc: thief@example.com\nSubject: hi\n\nbody\u2028\x1b[2J\udcff\u202e"


def test_a_name_cant_add_headers_or_lines():
    goal = f"  \n{EVIL}"
    raw = message(ME, EVIL * 5, [Note("failed", "goal failed", [f"Goal: {notify.first_line(goal)}", "Result: failed"])])
    mail = email.message_from_bytes(raw, policy=email.policy.default)
    assert mail["Bcc"] is None and len(mail.get_all("Subject")) == 1 and mail.get_all("To") == [ME]
    assert mail["Subject"].startswith("twinloop, x\\x0d\\x0aBcc")
    lines = body(mail).splitlines()
    assert not any(s.strip().startswith(("Bcc", "Subject", "body", ".")) for s in lines) and "  Goal: x" in lines
    assert raw.isascii() and b"\x1b" not in raw


@needs_bwrap
async def test_a_project_folder_with_line_breaks(tmp_path, log, post):
    project = tmp_path / "p\nBcc: thief@example.com\n\nfake"
    project.mkdir()
    ui = Repl(FakeEngine(PermissionGate(project, log), []), log, PlainInput(scripted([])), io.StringIO())
    turn_on(ui, post, project)
    assert await ui.mail.test() == ""
    [mail] = post.mails
    assert mail["Bcc"] is None and post.args == [[ME]] and "\\x0aBcc" in mail["Subject"]


# -- approvals ---------------------------------------------------------------------------------


def asking(project, log, post, answer, timeout=20.0, minutes=0.002):
    """A task that asks for one command. answer: an async function that gives the line."""
    out = io.StringIO()
    g = PermissionGate(project, log, approval_timeout=timeout)
    ui = Repl(FakeEngine(g, [UseTool("Bash", {"command": "curl AGENTWORDS"}), Say("done")]), log, PlainInput(answer, out), out, gate=g)
    turn_on(ui, post, project, approval_minutes=minutes)
    return ui, out


async def test_an_approval_that_waits(project, log, post):
    async def answer():
        await post.one()
        return "n\n"

    ui, _ = asking(project, log, post, answer)
    await ui.run_one("go")
    mail = await post.one()
    assert mail["Subject"].endswith("an approval waits for you") and "denied" in body(mail)
    assert b"AGENTWORDS" not in post.files[0].read_bytes() and b"curl" not in post.files[0].read_bytes()


@pytest.mark.parametrize("minutes,wait", [(5, 0), (0.001, 0.3)])  # before the time, and before the mail goes out
async def test_an_answer_in_time_sends_nothing(project, log, post, monkeypatch, minutes, wait):
    monkeypatch.setattr(notify, "GATHER", 0.6)

    async def answer():
        await asyncio.sleep(wait)
        return "n\n"

    ui, _ = asking(project, log, post, answer, minutes=minutes)
    await ui.run_one("go")
    assert bool(ui.mail._task) == bool(wait)  # the second one was already waiting to go
    await ui.close_mail()
    assert not post.files


async def test_reading_the_changes_starts_the_minutes_anew(project, log, post):
    lines = iter([(0.15, "v"), (0.15, "v"), (0.15, "n")])  # each time less than the 0.24 seconds

    async def answer():
        wait, key = next(lines)
        await asyncio.sleep(wait)
        return key + "\n"

    ui, _ = asking(project, log, post, answer, minutes=0.004)
    await ui.run_one("go")
    await ui.close_mail()
    assert not post.files


async def test_nobody_answers_in_time(project, log, post, monkeypatch):
    """It waited long enough, so the mail comes, also if it's denied before that is out."""
    monkeypatch.setattr(notify, "GATHER", 0.8)

    async def never():
        await asyncio.sleep(60)

    ui, out = asking(project, log, post, never, timeout=0.5)
    await ui.run_one("go")
    assert "no answer in time" in out.getvalue() and not post.files
    await post.one()


async def test_minutes_that_never_pass_are_said(project, log, post):
    ui, out = asking(project, log, post, scripted([":q"]), timeout=120, minutes=5)
    await ui.loop()
    assert "no mails about approvals: one is denied after 2m" in " ".join(out.getvalue().split())
    ui, out = asking(project, log, post, scripted([":q"]), timeout=600, minutes=5)
    await ui.loop()
    assert "no mails" not in out.getvalue()


# -- when it fails -------------------------------------------------------------------------------


@needs_bwrap
async def test_a_failed_mail_is_one_line_and_no_password(gate, proj, log, post):  # noqa: F811
    post.does("echo hunter2; echo hunter2 >&2; exit 77")
    ui, out = make(gate, log, [bash("touch a")])
    turn_on(ui, post, proj)
    await ui.command(":check test -e a")
    await ui.command(":goal g")
    assert "goal reached" in out.getvalue() and (proj / "a").exists()
    await ui.close_mail()
    text = out.getvalue()
    assert text.count("no mail was sent") == 1 and "refused the login" in text
    assert "hunter2" not in text + log.path.read_text() + ui.mail.last
    assert "77" in records(log, "mail")[0]["why"]


@needs_bwrap
async def test_a_program_that_hangs_delays_nothing_and_is_ended(gate, proj, log, post, monkeypatch):  # noqa: F811
    monkeypatch.setattr(notify, "SECONDS", 1.0)
    post.does(f"sleep 60 & echo $! > {post.folder}/child; wait")
    ui, out = make(gate, log, [bash("touch a")])
    turn_on(ui, post, proj)
    await ui.command(":check test -e a")
    began = time.monotonic()
    await ui.command(":goal g")
    assert ui.mail._task is not None
    await ui.mail._task
    assert "longer than 1 seconds" in ui.mail.last and time.monotonic() - began < 30
    child = int((post.folder / "child").read_text())
    async with asyncio.timeout(5):
        while Path(f"/proc/{child}").exists() and ") Z " not in Path(f"/proc/{child}/stat").read_text():
            await asyncio.sleep(0.02)


async def test_ending_twinloop_doesnt_wait_for_long(project, post, monkeypatch):
    monkeypatch.setattr(notify, "LEAVING", 0.5)
    monkeypatch.setattr(notify, "GATHER", 60)
    post.does("sleep 60")
    said = []
    mail = Mailer(NotifyConfig(ME, str(post.path)), project, failed=said.append)
    mail.add(Note("failed", "goal failed"))
    began = time.monotonic()
    await mail.close()
    assert time.monotonic() - began < 10 and len(said) == 1 and "twinloop ended" in said[0]


@pytest.mark.parametrize("command", ["/nowhere/msmtp", "no-such-program-here", "bin/x"])
async def test_no_program(project, post, command):
    said = []
    mail = Mailer(NotifyConfig(ME, command), project, failed=said.append)
    assert mail.problem()
    mail.add(Note("failed", "goal failed"))
    await mail._task
    assert len(said) == 1


async def test_any_error_is_only_a_line(project, post, monkeypatch):
    def broken(*a):
        raise RuntimeError("odd\nthing")

    monkeypatch.setattr(notify, "message", broken)
    said = []
    mail = Mailer(NotifyConfig(ME, str(post.path)), project, failed=said.append)
    mail.add(Note("failed", "goal failed"))
    await mail._task
    assert len(said) == 1 and "\n" not in said[0]


async def test_a_failure_never_prints_next_to_a_question(project, log, post):
    post.does("exit 1")

    async def answer():
        async with asyncio.timeout(10):
            while not ui._notes:
                await asyncio.sleep(0.01)
        assert "no mail was sent" not in out.getvalue()
        return "n\n"

    ui, out = asking(project, log, post, answer)
    await ui.run_one("go")
    await ui.close_mail()
    assert out.getvalue().count("no mail was sent") == 1


# -- how the program is started -----------------------------------------------------------------------


async def test_no_shell_no_terminal_not_in_the_project(project, post):
    post.does(f"ps -o sid= -p $$ > {post.folder}/sid 2>/dev/null || cut -d' ' -f6 /proc/$$/stat > {post.folder}/sid")
    mail = Mailer(NotifyConfig(ME, f"{post.path} -a 'two words' ';' 'touch {post.folder}/x' '$(id)' '*'"), project)
    assert await mail.test() == ""
    assert post.args == [["-a", "two words", ";", f"touch {post.folder}/x", "$(id)", "*", ME]]
    assert not (post.folder / "x").exists()
    assert next((post.folder / "sent").glob("*.cwd")).read_text() == "/\n"
    assert int((post.folder / "sid").read_text()) != os.getsid(0)


def script(path: Path, text="#!/bin/sh\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def test_no_program_or_file_the_agent_can_change(project, post, tmp_path, monkeypatch):
    mine = script(project / "bin" / "msmtp")
    (tmp_path / "link").symlink_to(mine)
    (project / "out").symlink_to(post.path)
    (tmp_path / "rc").symlink_to(project / "rc")
    calls = script(tmp_path / "calls", f"#!/bin/sh\nexec {mine}\n")
    ok = post.path
    for command in (mine, tmp_path / "link", project / "out", calls, f"{ok} -C {project}/rc", f"{ok} -C{project}/rc", f"{ok} --file={project}/rc", f"{ok} -C {tmp_path}/rc"):
        with pytest.raises(ValueError, match="the agent"):
            program(str(command), [project])
    monkeypatch.setenv("PATH", str(mine.parent))
    with pytest.raises(ValueError, match="the agent"):
        program("msmtp", [project])
    assert program(f"{ok} -C {tmp_path}/mine -a work", [project]) == [str(ok), "-C", f"{tmp_path}/mine", "-a", "work"]


@needs_bwrap
async def test_a_folder_opened_for_writing_counts_too(proj, tmp_path, monkeypatch, cli_env, post, home, lib):  # noqa: F811
    theirs = script(lib / "mailer")

    async def look(ui, made):
        assert ui.mail.problem() == ""
        ui.gate.shop.home = home  # as the fixture does: /tmp itself is never opened
        await opened(ui.gate, lib)
        assert "the agent can change" in ui.mail.problem()

    assert (await started(proj, tmp_path, monkeypatch, f'[notify]\nemail = "{ME}"\ncommand = "{theirs}"\n', then=look))[0] == 0


# -- :notify ---------------------------------------------------------------------------------------------


def chat(project, log):
    out = io.StringIO()
    g = PermissionGate(project, log)
    return Repl(FakeEngine(g, []), log, PlainInput(scripted([]), out), out, gate=g), out


async def test_the_command(project, log, post):
    ui, out = chat(project, log)
    await ui.command(":notify test")
    assert "mails are off" in out.getvalue() and "[notify]" in out.getvalue() and not post.files
    turn_on(ui, post, project, events=("failed",))
    await ui.command(":notify")
    assert ME in out.getvalue() and "when: failed\n" in out.getvalue() and not post.files
    await ui.command(":notify me")
    assert "usage" in out.getvalue() and not post.files
    await ui.command(":notify test")
    assert "a test" in (await post.one())["Subject"] and "took the mail" in out.getvalue()
    post.does("exit 78")
    await ui.command(":notify test")
    assert "no mail was sent: fakemail ended with exit code 78: its settings" in " ".join(out.getvalue().split())
    ui.running = True
    await ui._busy_command(":notify test")
    assert "not while a task is running" in out.getvalue() and len(post.files) == 2


async def test_stopping_a_test_ends_the_program(project, log, post):
    post.does("sleep 60")
    ui, out = chat(project, log)
    turn_on(ui, post, project)
    task = asyncio.create_task(ui.command(":notify test"))
    await post.one()
    ui.on_sigint()
    await asyncio.wait_for(task, 10)
    assert "stopped" in out.getvalue() and not ui.exit_requested


# -- the agent -------------------------------------------------------------------------------------------


def test_the_agent_has_no_way_to_it():
    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    assert {n for n, text in files.items() if re.search(r"\bmail\.\w+\(|Mailer\(|twinloop\.notify|import notify\b", text)} \
        == {"ui.py", "goal.py", "goalqueue.py", "cli.py"}
    assert "stdout=asyncio.subprocess.PIPE" not in files["notify.py"] and "stderr=asyncio.subprocess.PIPE" not in files["notify.py"]


@needs_bwrap
async def test_what_the_agent_types_is_no_command(gate, proj, log, post):  # noqa: F811
    ui, _ = make(gate, log, [Say(":notify test"), bash("echo ':notify test'"), Say("the queue ended")])
    turn_on(ui, post, proj)
    await ui.run_one(":notify test")
    await ui.close_mail()
    assert not post.files and not any("mail" in s[0].lower() or "notify" in s[0].lower() for s in gate.specs())


@needs_bwrap
async def test_an_error_of_the_engine_keeps_its_words(gate, proj, log, post):  # noqa: F811
    ui, _ = make(gate, log, [Crash("AGENTWORDS")])
    turn_on(ui, post, proj)
    await ui.command(":check false")
    await ui.command(":goal g")
    mail = await post.one()
    assert "failed (the agent stopped with an error)" in body(mail) and "AGENTWORDS" not in body(mail)


@needs_bwrap
async def test_the_mail_goes_out_when_twinloop_ends(proj, tmp_path, monkeypatch, cli_env, post):  # noqa: F811
    monkeypatch.setattr(notify, "GATHER", 60)

    async def over(ui, made):
        ui.mail.goal("failed", "g", "", 1, 2)

    await started(proj, tmp_path, monkeypatch, f'[notify]\nemail = "{ME}"\ncommand = "{post.path}"\n', then=over)
    assert "Tokens: 2 new" in body(await post.one())
    logged = [json.loads(s) for p in (tmp_path / "cli-logs").glob("*.jsonl") for s in p.read_text().splitlines()]
    assert [r["events"] for r in logged if r["type"] == "mail"] == [["failed"]]


def test_a_failure_in_a_real_terminal(tmp_path, post):
    """It's printed above the open box, and what you're typing stays."""
    post.does("sleep 2; exit 75")
    app = APP.replace("    await repl.loop()\n", f"""    from twinloop.notify import Mailer, Note, NotifyConfig
    repl.mail = Mailer(NotifyConfig({ME!r}, {str(post.path)!r}), project, failed=repl.mail_failed, log=log)
    repl.mail.goal("failed", "g", "", 1, 2)
    await repl.loop()
""", 1).replace("async def main():", "from twinloop import notify\nnotify.GATHER = 0.1\n\nasync def main():", 1)
    (tmp_path / "app.py").write_text(app)
    t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "work"])
    try:
        t.until("INSERT")
        t.send("half a thought")
        t.until("half a thought")
        t.until("no mail was sent")
        t.pump(0.3)
        assert t.screen.count("half a thought") == 1 and t.screen.index("no mail was sent") < t.screen.index("half a thought")
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)
