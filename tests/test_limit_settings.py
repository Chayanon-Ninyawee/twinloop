"""Limits that were fixed numbers are settings in your own config, with the same defaults: [undo], [drop], [search] and
two more under [subagents]. For each: the default, that a changed value counts, that a wrong one stops the start, and
that a project's file can't set it."""

import dataclasses
import json
import re
import time

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_search import make, write
from tests.test_subagents import Kids, start, started
from twinloop import drop, limits, search, subagents, undo
from twinloop.drop import DropConfig, DropError, Hidden, look
from twinloop.engines.fake import Say, Wait
from twinloop.events import Text
from twinloop.limits import SearchConfig
from twinloop.subagents import SubagentConfig
from twinloop.undo import UndoConfig

GIB = 1 << 30
USER = "/home/you/.config/twinloop/config.toml"
# table, setting, default, a value you might write, what is too small, what is absurdly large
SETTINGS = [
    ("undo", "keep_days", 7, 30, 0, 3651), ("undo", "keep_runs", 200, 50, 0, 100_001),
    ("undo", "run_gib", 2, 1.5, 0, 1025), ("undo", "project_gib", 8, 20, 0, 8193),
    ("drop", "max_files", 20_000, 500, 0, 1_000_001), ("drop", "max_gib", 2, 0.5, 0, 1025),
    ("subagents", "minutes", 20, 45, 0, 1441), ("subagents", "answer_chars", 8_000, 20_000, 0, 1_000_001),
    ("search", "results", 10, 25, 0, 1001), ("search", "lines", 3, 6, 0, 101), ("search", "line_chars", 160, 300, 0, 10_001),
]
NAMES = [f"{table}.{name}" for table, name, *_ in SETTINGS]
IN_USE = {undo: ("KEEP_DAYS", "MAX_RUNS", "MAX_BACKUP_BYTES", "PROJECT_CAP"), drop: ("MAX_FILES", "MAX_SIZE"),
          search: ("MOST", "MOST_LINES", "MOST_CHARS")}


@pytest.fixture(autouse=True)
def the_defaults_again():
    """The values in use are the program's: none is left for the next test."""
    before = {(module, name): getattr(module, name) for module, names in IN_USE.items() for name in names}
    yield
    for (module, name), value in before.items():
        setattr(module, name, value)


def parsed(table, data):
    """What your config gives for one table."""
    if table == "subagents":
        return SubagentConfig.parse(data, USER)
    return getattr(limits.load({} if data is None else {table: data}, USER), table)


def in_use(ui=None):
    """Every limit as the program has it now, by the name of its setting."""
    subs = ui.gate.subagents.cfg if ui is not None else SubagentConfig()
    found = ui.search_limits if ui is not None else SearchConfig()
    return {"undo.keep_days": undo.KEEP_DAYS, "undo.keep_runs": undo.MAX_RUNS, "undo.run_gib": undo.MAX_BACKUP_BYTES / GIB,
            "undo.project_gib": undo.PROJECT_CAP / GIB, "drop.max_files": drop.MAX_FILES, "drop.max_gib": drop.MAX_SIZE / GIB,
            "subagents.minutes": subs.minutes, "subagents.answer_chars": subs.answer_chars,
            "search.results": found.results, "search.lines": found.lines, "search.line_chars": found.line_chars}


DEFAULTS = {f"{table}.{name}": default for table, name, default, *_ in SETTINGS}


# -- the defaults ------------------------------------------------------------------------

@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
def test_the_default_is_what_was_fixed(table, name, default, value, low, high):
    assert getattr(parsed(table, None), name) == default and getattr(parsed(table, {}), name) == default
    assert in_use()[f"{table}.{name}"] == default  # and what the code reads without any config


def test_the_defaults_together():
    assert (UndoConfig(), DropConfig(), SearchConfig()) == (UndoConfig(7, 200, 2, 8), DropConfig(20_000, 2), SearchConfig(10, 3, 160))
    assert (SubagentConfig().minutes, SubagentConfig().answer_chars) == (20, 8_000)
    assert (undo.MAX_BACKUP_BYTES, undo.PROJECT_CAP, drop.MAX_SIZE, subagents.SECONDS) == (2 * GIB, 8 * GIB, 2 * GIB, 1200)


@needs_bwrap
async def test_a_start_without_a_line_changes_nothing(proj, tmp_path, monkeypatch):  # noqa: F811
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and in_use(ui) == DEFAULTS
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "[undo]\n[drop]\n[search]\n[subagents]\n")
    assert code == 0 and in_use(ui) == DEFAULTS


# -- a changed value: read at start ---------------------------------------------------------

@needs_bwrap
@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
async def test_a_line_in_your_config_counts_from_the_start(proj, tmp_path, monkeypatch, table, name, default, value, low, high):  # noqa: F811
    code, ui, _ = await started(proj, tmp_path, monkeypatch, f"[{table}]\n{name} = {value}\n")
    assert code == 0 and in_use(ui) == {**DEFAULTS, f"{table}.{name}": value}  # this one, and no other


# -- a changed value: what it does ------------------------------------------------------------

def use(table, **data):
    limits.load({table: data}, USER).use()


def backups(proj, n, size=10):  # noqa: F811
    """n finished backups of one file each, oldest first: which of them could be kept."""
    kept = []
    for i in range(n):
        (proj / f"f{i}.bin").write_bytes(b"x" * size)
        b = undo.Backup(proj, None, f"c{i}", session=i + 1)
        kept.append(b.save(f"f{i}.bin"))
        b.finish()
    return kept


def age(proj, days):  # noqa: F811
    """Every backup so far was made this many days ago."""
    for d in undo.project_dir(proj).iterdir():
        if (d / "manifest.json").exists():
            meta = json.loads((d / "manifest.json").read_text())
            meta["started"] = time.time_ns() - int(days * 86400 * 10**9)
            (d / "manifest.json").write_text(json.dumps(meta))


def commands(proj):  # noqa: F811
    return sorted(r["command"] for r in undo.runs(proj))


def test_keep_days(proj):  # noqa: F811
    backups(proj, 2)
    age(proj, 10)
    use("undo", keep_days=30)
    undo._prune(undo.project_dir(proj))
    assert commands(proj) == ["c0", "c1"]  # ten days old, and thirty are kept
    use("undo", keep_days=3)
    undo._prune(undo.project_dir(proj))
    assert commands(proj) == []
    backups(proj, 1)
    age(proj, 10)
    use("undo")
    undo._prune(undo.project_dir(proj))
    assert commands(proj) == []  # the default: a week


def test_keep_runs(proj):  # noqa: F811
    backups(proj, 6)
    undo._prune(undo.project_dir(proj))
    assert len(commands(proj)) == 6
    use("undo", keep_runs=4)
    undo._prune(undo.project_dir(proj))
    assert commands(proj) == ["c2", "c3", "c4", "c5"]  # the newest
    use("undo", keep_runs=1)
    undo._prune(undo.project_dir(proj), session=time.time_ns())  # as a session that began just now tidies
    assert commands(proj) == ["c5"]


def test_run_gib(proj):  # noqa: F811
    big = 12 << 20
    use("undo", run_gib=0.01)  # about 10.7 MiB for one task
    (proj / "big.bin").write_bytes(b"x" * big)
    (proj / "small.bin").write_bytes(b"x" * (1 << 20))
    b = undo.Backup(proj, None, "c", session=1)
    assert not b.save("big.bin") and b.save("small.bin")
    assert "0.01 GiB for one task" in undo.limits_text() and "8 GiB for the project" in undo.limits_text() and "[undo]" in undo.limits_text()
    use("undo", run_gib=0.02)
    assert undo.Backup(proj, None, "c", session=1).save("big.bin")


def test_project_gib(proj):  # noqa: F811
    use("undo", run_gib=0.01, project_gib=0.01)
    assert backups(proj, 3, 6 << 20) == [True, False, False]  # the first fills more than half of what the project may take
    assert "0.01 GiB for the project" in undo.limits_text()
    use("undo", run_gib=0.01, project_gib=0.03)
    assert backups(proj, 2, 6 << 20) == [True, True]


@pytest.fixture
def dropped(tmp_path):
    folder = tmp_path / "downloads" / "photos"
    folder.mkdir(parents=True)
    for i in range(5):
        (folder / f"{i}.txt").write_text("x")
    return folder


def test_max_files(dropped, tmp_path):
    hidden = Hidden(tmp_path / "proj")
    assert look(str(dropped), hidden).files == 5
    use("drop", max_files=4)
    with pytest.raises(DropError, match=r"more than 4 files or 2 GiB \(max_files and max_gib under \[drop\]"):
        look(str(dropped), hidden)
    use("drop", max_files=5)
    assert look(str(dropped), hidden).files == 5


def test_max_gib(dropped, tmp_path):
    hidden = Hidden(tmp_path / "proj")
    with open(dropped / "big.bin", "wb") as f:
        f.truncate(3 * GIB)  # sparse: it takes no room
    with pytest.raises(DropError, match=r"more than 20,000 files or 2 GiB"):
        look(str(dropped), hidden)
    use("drop", max_gib=4)
    assert look(str(dropped), hidden).size > 3 * GIB
    use("drop", max_gib=0.5)
    with pytest.raises(DropError, match=r"more than 20,000 files or 0\.5 GiB"):
        look(str(dropped / "big.bin"), hidden)


@needs_bwrap
async def test_minutes(gate):  # noqa: F811
    cfg = SubagentConfig.parse({"minutes": 1}, USER)
    assert cfg.minutes == 1 and cfg.steps == 40
    Kids(gate, {"slow": [Say("early"), Wait(60)]}, **dataclasses.asdict(dataclasses.replace(cfg, minutes=0.01)))  # 0.6 seconds, to see it
    began = time.monotonic()
    text = (await start(gate, "slow", "quick")).text
    assert "it took longer than 0.01 minutes" in text and "answer to quick" in text and time.monotonic() - began < 30


@needs_bwrap
async def test_answer_chars(gate):  # noqa: F811
    cfg = SubagentConfig.parse({"answer_chars": 600}, USER)
    kids = Kids(gate, {"long": [Say("y" * 700)], "fits": [Say("z" * 600)]}, **dataclasses.asdict(cfg))
    text = (await start(gate, "long", "fits")).text
    long, fits = re.findall(r"<answer-\w+>\n(.*?)\n</answer", text, re.DOTALL)
    assert len(long) == 600 and "it was longer than 600 characters" in long and fits == "z" * 600
    assert "at most 600 characters" in kids.subs.spec()[1]  # what the agent is told
    assert "at most 600 characters" in gate.for_subagent(cfg, gate.shop, "s").guidance  # and each sub-agent


async def listed(project, tmp_path, cfg):
    """`:search needle` over 12 conversations with 5 matching lines each."""
    logs = tmp_path / "logs"
    for day in range(1, 13):
        events = [Text(f"needle number {i} " + "word " * 100) for i in range(5)]
        write(logs, project, f"c{day}", (f"task {day}", events), day=day)
    repl, _, out = make(project, tmp_path)
    repl.search_limits = cfg
    await repl.command(":search needle")
    return out.getvalue(), repl


async def test_results(project, tmp_path):
    text, repl = await listed(project, tmp_path, parsed("search", {"results": 4}))
    assert len(repl._found) == 4 and "12 earlier conversations" in text and "8 more" in text and "the first 4 are listed" in text
    assert "2026-03-09" in text and "2026-03-08" not in text
    text, repl = await listed(project, tmp_path, parsed("search", {"results": 12}))
    assert len(repl._found) == 12 and "more: add a word" not in text
    text, repl = await listed(project, tmp_path, parsed("search", None))
    assert len(repl._found) == 10 and "2 more" in text and "the first 10 are listed" in text


async def test_lines(project, tmp_path):
    text, repl = await listed(project, tmp_path, parsed("search", {"lines": 5}))
    assert [len(f.lines) for f in repl._found] == [5] * 10 and text.count("needle number 4") == 10
    text, repl = await listed(project, tmp_path, parsed("search", {"lines": 1}))
    assert [len(f.lines) for f in repl._found] == [1] * 10
    text, repl = await listed(project, tmp_path, parsed("search", None))
    assert [len(f.lines) for f in repl._found] == [3] * 10


async def test_line_chars(project, tmp_path):
    def longest(repl):
        return max(len(line) for f in repl._found for _, line in f.lines)

    _, repl = await listed(project, tmp_path, parsed("search", {"line_chars": 40}))
    assert 30 < longest(repl) <= 42  # with the … that says it was cut
    _, repl = await listed(project, tmp_path, parsed("search", {"line_chars": 400}))
    assert 380 < longest(repl) <= 402
    _, repl = await listed(project, tmp_path, parsed("search", None))
    assert 150 < longest(repl) <= 162


# -- a wrong value ----------------------------------------------------------------------------

@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
def test_a_wrong_value_is_refused_with_the_line_and_what_is_allowed(table, name, default, value, low, high):
    whole = isinstance(default, int) and name not in ("run_gib", "project_gib", "max_gib", "minutes")
    wrong = [low, -1, high, 10**12, "many", True, [1], float("inf"), float("nan"), *([1.5] if whole else [])]
    for value in wrong:
        with pytest.raises(ValueError) as exc:
            parsed(table, {name: value})
        said = str(exc.value)
        assert said.startswith(f"{USER}: [{table}] {name} = "), said  # which file, table and line
        assert ("a whole number from " if whole else "a number from ") in said and f"(default {default:,})" in said, said
    with pytest.raises(ValueError, match=rf"unknown {table} setting\(s\): {name}s"):
        parsed(table, {name + "s": default})
    with pytest.raises(ValueError, match=rf"\[{table}\] must be a table"):
        parsed(table, 5)


def test_fractions_where_they_make_sense():
    assert parsed("undo", {"run_gib": 0.5, "project_gib": 0.5}).run_gib == 0.5 and parsed("drop", {"max_gib": 0.25}).max_gib == 0.25
    assert parsed("subagents", {"minutes": 2.5}).minutes == 2.5


def test_one_task_cannot_take_more_than_the_project():
    with pytest.raises(ValueError, match=r"\[undo\] project_gib = 1: it must be at least run_gib \(2\)"):
        parsed("undo", {"project_gib": 1})
    with pytest.raises(ValueError, match=r"\[undo\] project_gib = 8: it must be at least run_gib \(9\)"):
        parsed("undo", {"run_gib": 9})


@needs_bwrap
@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
async def test_a_wrong_value_stops_the_start(proj, tmp_path, monkeypatch, capsys, table, name, default, value, low, high):  # noqa: F811
    for value in (low, high, '"many"'):
        capsys.readouterr()
        code, ui, made = await started(proj, tmp_path, monkeypatch, f"[{table}]\n{name} = {value}\n")
        err = capsys.readouterr().err
        assert code == 2 and ui is None and not made  # no task ran, and no engine was made
        assert f"config.toml: [{table}] {name} = {value}: it must be a" in err and " from " in err and " to " in err, err
        assert in_use() == DEFAULTS  # and nothing of it counts


# -- a project's file -------------------------------------------------------------------------

@needs_bwrap
@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
@pytest.mark.parametrize("file", [".twinloop.toml", ".twinloop.local.toml"])
async def test_a_project_file_cannot_set_it(proj, tmp_path, monkeypatch, file, table, name, default, value, low, high):  # noqa: F811
    (proj / file).write_text(f"[{table}]\n{name} = {value}\n")
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and in_use(ui) == DEFAULTS
    (proj / file).write_text(f"[{table}]\n{name} = 0\n")  # nor stop your start with a wrong one
    code, ui, _ = await started(proj, tmp_path, monkeypatch, f"[{table}]\n{name} = {value}\n")
    assert code == 0 and in_use(ui) == {**DEFAULTS, f"{table}.{name}": value}  # yours counts, beside it


@pytest.mark.parametrize("table, name, default, value, low, high", SETTINGS, ids=NAMES)
def test_nor_as_a_rule_or_a_door(proj, table, name, default, value, low, high):  # noqa: F811
    from twinloop.projectfile import load
    from twinloop.rules import Rules

    for section in ("permissions", "doors"):
        (proj / ".twinloop.toml").write_text(f"[{section}]\n{name} = {value}\n")
        pf = load(proj, Rules())
        assert (pf.error or pf.door_error) and not pf.wants and not pf.doors
