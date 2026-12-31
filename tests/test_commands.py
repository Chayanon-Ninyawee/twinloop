import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from twinloop.inputs import CommandLexer, SlashCompleter, known_command, parse_command


@pytest.mark.parametrize("text,expected", [
    (":model", (":model", "")),
    (":model sonnet", (":model", "sonnet")),
    (":new", (":new", "")),
    (":wat", (":wat", "")),              # unknown but command-shaped: warn, don't send to model
    ("/etc/hosts is wrong", None),       # a path: it's a task
    ("/dev has weird files", None),      # a path, even as a single word
    ("/dev", None),
    ("/model", None),                    # old prefix: just text now
    (":)", None),                        # not a command word
    (": model", None),
    ("fix the :model handler", None),    # mentions a command: it's a task
    (" :model", None),
    (":", None),
    (":123", None),
    ("/", None),
])
def test_parse_command(text, expected):
    assert parse_command(text) == expected


@pytest.mark.parametrize("text,expected", [
    (":model sonnet", ":model"), (":quit", ":quit"), (":wat", None), ("explain :model", None), (":models", None),
])
def test_known_command(text, expected):
    assert known_command(text) == expected


def completions(text):
    c = SlashCompleter(lambda: [("sonnet", "→ claude-sonnet-5-6"), ("haiku", "")])
    return [x.text for x in c.get_completions(Document(text), CompleteEvent())]


@pytest.mark.parametrize("text,expected", [
    (":mo", [":model"]),
    (":", [":model", ":new", ":search", ":btw", ":drop", ":compact", ":handoff", ":access", ":config", ":mcp", ":approvals", ":usage", ":waiting", ":goal", ":away", ":notify", ":trust", ":run", ":show", ":todo", ":skill", ":diff", ":review", ":undo", ":rewind", ":memory", ":remember", ":forget", ":help", ":restart", ":exit"]),
    ("/", []),
    ("/mo", []),
    (":)", []),
    (":model ", ["sonnet", "haiku"]),
    (":model so", ["sonnet"]),
    (":model sonnet x", []),
    ("fix the :model handler", []),
    ("explain :mo", []),
    ("/etc/ho", []),
    (":wat ", []),
    (":model\nso", []),
    (":goal ", ["continue", "also", "out", "drop", "aside", "move", "remove"]),
    (":goal d", ["drop"]),
    (":goal always ", []),               # gone: always_continue in the settings
    (":goal draft ", []),                # gone: a goal without a check: line is asked about first
    (":goal fix the d", []),             # a goal's own words are no sub-commands
    (":goal  d", []),
    (":goal mo", ["move"]),
    (":queue st", []),                   # gone: :goal does it
    (":config s", ["shared"]),
    (":memory e", ["edit"]),
    (":review fix a", ["all"]),
    (":image ", []),                     # gone: a picture is a file (tests/test_picture_files.py)
    (":drop r", ["remove"]),
    (":new ", []),                       # a command without any
    (":goals ", []),
    (":goal\nd", []),
])
def test_completion_only_for_commands(text, expected):
    assert completions(text) == expected


def lexed(text):
    doc = Document(text)
    get = CommandLexer().lex_document(doc)
    return [get(i) for i in range(len(doc.lines))]


def test_lexer_highlights_only_real_commands():
    assert lexed(":model sonnet") == [[("class:command", ":model"), ("", " sonnet")]]
    assert lexed(":new") == [[("class:command", ":new"), ("", "")]]
    assert lexed("fix the :model handler") == [[("", "fix the :model handler")]]
    assert lexed(":wat") == [[("", ":wat")]]
    assert lexed("/etc/hosts") == [[("", "/etc/hosts")]]
    assert lexed("/model sonnet") == [[("", "/model sonnet")]]
    assert lexed(":models") == [[("", ":models")]]


async def test_repl_routes_paths_as_tasks_and_warns_on_typos(project, log):
    import io

    from twinloop.engines.fake import FakeEngine, Say
    from twinloop.gate import PermissionGate
    from twinloop.inputs import PlainInput
    from twinloop.ui import Repl

    it = iter(["/etc/hosts has a bad entry", "/dev has weird files", ":wat", ":quit", "never"])

    async def rl():
        try:
            return next(it) + "\n"
        except StopIteration:
            return None

    eng = FakeEngine(PermissionGate(project, log), [Say("ok")])
    out = io.StringIO()
    await Repl(eng, log, PlainInput(rl, out), out).loop()
    assert eng.history == ["/etc/hosts has a bad entry", "/dev has weird files"]  # paths went to the agent
    assert "unknown command :wat" in out.getvalue()        # typo did not
    assert "never" not in eng.history                       # :quit exited


# -- vim-style input: commands arrive as Cmd, typed text is always a task ----------

class VimLikeInput:
    """Stands in for PromptInput: returns scripted results."""

    commands_in_text = False

    def __init__(self, items):
        self.items = list(items)

    async def read(self, prompt, kind):
        return self.items.pop(0) if self.items else None


async def test_cmd_results_run_commands_and_text_is_always_a_task(tmp_path):
    import io

    from twinloop.engines.fake import FakeEngine, Say
    from twinloop.gate import PermissionGate
    from twinloop.inputs import Cmd
    from twinloop.log import EventLog
    from twinloop.ui import Repl

    log = EventLog(tmp_path / "logs")
    eng = FakeEngine(PermissionGate(tmp_path), [Say("ok")])
    out = io.StringIO()
    await Repl(eng, log, VimLikeInput([Cmd(":model large"), ":model small", Cmd(":perms"), Cmd(":q!")]), out).loop()
    text = out.getvalue()
    assert eng.model == "large"                    # the Cmd ran
    assert eng.history == [":model small"]          # typed text went to the agent
    assert "unknown command" not in text and "bye" in text


@pytest.mark.parametrize("cmd", [":q", ":q!", ":qa", ":qa!", ":quit", ":exit"])
def test_vim_quit_spellings(cmd):
    from twinloop.inputs import ALIASES

    parsed = parse_command(cmd)
    assert parsed and ALIASES.get(parsed[0], parsed[0]) == ":exit"


def test_every_sub_command_belongs_to_a_command_and_is_in_its_help():
    from twinloop.inputs import COMMANDS, SUBCOMMANDS

    for before, words in SUBCOMMANDS.items():
        cmd = before.split()[0]
        assert cmd in COMMANDS, before
        for word in words:
            assert " " not in word
            assert word in COMMANDS[cmd], f"{before} {word}: the help of {cmd} doesn't name it"
