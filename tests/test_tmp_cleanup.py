"""The /tmp of earlier sessions of the box is deleted off the start path
(`sandbox.clean_tmp`, started by `Repl.clean_old_tmp`), by the age of the mark
twinloop writes next to each folder, never by the folder's own."""

from __future__ import annotations

import asyncio
import os
import threading
import time

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_subagents import started

from twinloop import sandbox
from twinloop.box import Box
from twinloop.workshop import Workshop

LONG_AGO = (1, 1)


def old_folder(state, session, files=3, marked=True):
    tmp = sandbox.session_tmp(state, session)
    for n in range(files):
        (tmp / f"f{n}").write_text("x")
    mark = state / f"tmp-{session}.used"
    if marked:
        os.utime(mark, LONG_AGO)
    else:
        mark.unlink()
    return tmp


def test_taking_a_tmp_folder_deletes_nothing():
    state = sandbox.state_dir(create=True)
    old = old_folder(state, 1)
    os.utime(old, LONG_AGO)
    mine = sandbox.session_tmp(state, 2)
    assert mine.is_dir() and (old / "f0").exists()
    assert (state / "tmp-2.used").exists() and not (mine / "tmp-2.used").exists()  # where no command in the box reaches it


def test_the_age_is_that_of_twinloops_mark_not_of_the_folder():
    state = sandbox.state_dir(create=True)
    stale, fresh = old_folder(state, 1), sandbox.session_tmp(state, 3)
    os.utime(stale)  # as a cleanup that was cut off leaves it: changed just now
    os.utime(fresh, LONG_AGO)  # a command set its time back; twinloop used it just now
    sandbox.session_tmp(state, 2)
    assert sandbox.clean_tmp(state, 2) == (1, 3)
    assert not stale.exists() and not (state / "tmp-1.used").exists() and fresh.is_dir()


def test_this_sessions_folder_is_never_touched():
    state = sandbox.state_dir(create=True)
    mine = old_folder(state, 2)
    os.utime(mine, LONG_AGO)
    assert sandbox.clean_tmp(state, 2) == (0, 0)
    assert (mine / "f0").exists() and (state / "tmp-2.used").exists()
    assert sandbox.clean_tmp(state, 3) == (1, 3)  # another session's, later


def test_a_half_deleted_folder_is_deleted_by_a_later_cleanup(monkeypatch):
    state = sandbox.state_dir(create=True)
    old = old_folder(state, 1, files=5)
    real = sandbox.remove_tree

    def cut_off(path):  # twinloop was closed in the middle of it
        (path / "f0").unlink()
        raise KeyboardInterrupt

    monkeypatch.setattr(sandbox, "remove_tree", cut_off)
    try:
        sandbox.clean_tmp(state, 2)
    except KeyboardInterrupt:
        pass
    left = state / "gone-tmp-1"
    assert not old.exists() and left.is_dir() and len(list(left.iterdir())) == 4
    monkeypatch.setattr(sandbox, "remove_tree", real)
    os.utime(left)  # its fresh time doesn't keep it
    again = sandbox.session_tmp(state, 1)  # nor does a session with the same number
    assert sandbox.clean_tmp(state, 1) == (1, 4)
    assert not left.exists() and again.is_dir()


def test_a_folder_from_before_the_marks_goes_by_its_own_age():
    state = sandbox.state_dir(create=True)
    old, new = old_folder(state, 1, marked=False), old_folder(state, 3, marked=False)
    os.utime(old, LONG_AGO)
    assert sandbox.clean_tmp(state, 2) == (1, 3)
    assert not old.exists() and new.is_dir()  # an older twinloop may still run in it


def test_a_mark_without_a_folder_goes_too_and_other_names_stay():
    state = sandbox.state_dir(create=True)
    for name in ("tmp-7.used", "tmp-8.used", "other", "tmp-9"):
        (state / name).write_text("")
        os.utime(state / name, LONG_AGO)
    os.utime(state / "tmp-8.used")
    assert sandbox.clean_tmp(state, 2) == (0, 0)  # tmp-9 is a file, not a folder of ours
    assert sorted(p.name for p in state.iterdir()) == ["other", "tmp-8.used", "tmp-9"]


def test_links_are_not_followed(proj):  # noqa: F811
    state = sandbox.state_dir(create=True)
    old = old_folder(state, 1, files=0)
    (old / "link").symlink_to(proj / "src")
    (state / "tmp-5").symlink_to(proj)
    (state / "tmp-5.used").write_text("")
    os.utime(state / "tmp-5.used", LONG_AGO)
    (state / "tmp-6.used").symlink_to(proj / "run.sh")
    sandbox.clean_tmp(state, 2)
    sandbox.used_tmp(state, 6)  # never through a link
    assert not old.exists() and (proj / "src/a.py").exists() and (proj / "run.sh").stat().st_mtime > 1000


def test_one_line_only_for_a_big_cleanup(monkeypatch):
    assert sandbox.cleaned_line(3, sandbox.TMP_MANY - 1) == ""
    assert sandbox.cleaned_line(1, 600_000) == "deleted the /tmp of 1 earlier session of the box, unused for two days: 600,000 files"
    assert "2 earlier sessions" in sandbox.cleaned_line(2, sandbox.TMP_MANY)


async def test_the_end_of_a_session_marks_its_folder(proj):  # noqa: F811
    state = sandbox.state_dir(create=True)
    shop = Workshop(Box(proj, state), 4)
    shop.plan()
    os.utime(state / "tmp-4.used", LONG_AGO)
    await shop.close()
    assert time.time() - (state / "tmp-4.used").stat().st_mtime < 60
    assert sandbox.clean_tmp(state, 5) == (0, 0)  # kept two days from its end


@needs_bwrap
async def test_the_start_doesnt_wait_for_a_big_old_folder(proj, tmp_path, monkeypatch):  # noqa: F811
    state = sandbox.state_dir(create=True)
    old = old_folder(state, 1, files=20)
    go, where, real = threading.Event(), [], sandbox.clean_tmp

    def slow(*a, **kw):  # as with 600,000 files
        where.append(threading.current_thread())
        go.wait(30)
        return real(*a, **kw)

    monkeypatch.setattr(sandbox, "clean_tmp", slow)
    monkeypatch.setattr(sandbox, "TMP_MANY", 20)
    seen = {}

    async def task(ui, made):
        for _ in range(200):  # the cleanup has begun, and the task runs all the same
            if where:
                break
            await asyncio.sleep(0.01)
        seen["old"], seen["notes"] = (old / "f0").exists(), list(ui._notes)
        seen["mine"] = state / f"tmp-{ui.gate.started_ns}"
        (seen["mine"] / "kept").write_text("x")
        go.set()
        where[0].join(30)
        await asyncio.sleep(0)  # the line comes over the loop, never straight from the thread
        seen["after"] = list(ui._notes)

    code, ui, _ = await started(proj, tmp_path, monkeypatch, "", then=task)
    assert code == 0 and seen["old"] and seen["notes"] == []
    assert where[0] is not threading.main_thread() and where[0].daemon  # the end of twinloop never waits for it
    assert not old.exists() and (seen["mine"] / "kept").exists()
    assert seen["after"] == ["deleted the /tmp of 1 earlier session of the box, unused for two days: 20 files"]


@needs_bwrap
async def test_no_cleanup_without_a_box(proj, tmp_path, monkeypatch):  # noqa: F811
    state = sandbox.state_dir(create=True)
    old = old_folder(state, 1)
    seen = []

    async def task(ui, made):
        seen.append(ui.clean_old_tmp())

    code, _, _ = await started(proj, tmp_path, monkeypatch, "", "--no-box", then=task)
    assert code == 0 and seen == [None] and old.is_dir()
