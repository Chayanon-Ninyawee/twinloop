"""The box: work in it is free, and nothing in it reaches your computer
except through bring_out(). Most of these are attacks."""

import os
import subprocess
from pathlib import Path

import pytest

from twinloop import box as box_module
from twinloop import sandbox
from twinloop.box import Box
from twinloop.rules import Rule
from twinloop.undo import undo_task
from twinloop.workshop import Workshop

needs_bwrap = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap/overlay not usable here")
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src" / "a.py").write_text("x = 1\n")
    (p / "run.sh").write_text("echo hi\n")
    (p / "run.sh").chmod(0o755)
    (p / ".env").write_text("TOKEN=hunter2\n")
    (p / ".gitignore").write_text(".env\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(p)], check=True)
    subprocess.run([*GIT, "-C", str(p), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(p), "commit", "-qm", "one"], check=True)
    return p


def make(proj, **kw):
    box = Box(proj, sandbox.state_dir(create=True), **kw)
    assert box.refresh() == []
    return box


def sh(cmd, proj):
    """A command in the box, as `:run` starts it."""
    argv = Workshop(Box(proj, sandbox.state_dir(create=True)), 1).user_argv(cmd)
    r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def held(res):
    return {h.path for h in res.held}


# -- in and out ----------------------------------------------------------------------

def test_the_copy_has_the_files_but_no_secrets_and_no_git(proj):
    box = make(proj)
    assert (box.tree / "src/a.py").read_text() == "x = 1\n"
    assert os.access(box.tree / "run.sh", os.X_OK) and not os.access(box.tree / "src/a.py", os.X_OK)
    assert not (box.tree / ".env").exists() and not (box.tree / ".git").exists()
    assert (box.git / "HEAD").is_file()


def test_ordinary_work_comes_out_and_undo_takes_it_back(proj):
    box = make(proj)
    (box.tree / "src/a.py").write_text("x = 2\n")
    (box.tree / "new/deep").mkdir(parents=True)
    (box.tree / "new/deep/b.py").write_text("b\n")
    (box.tree / "run.sh").unlink()
    assert (proj / "src/a.py").read_text() == "x = 1\n"  # nothing before the task ends
    res = box.bring_out(task=1)
    assert sorted(res.changed) == ["new/deep/b.py", "run.sh", "src/a.py"] and not res.held and not res.conflicts
    assert (proj / "src/a.py").read_text() == "x = 2\n" and not (proj / "run.sh").exists()
    assert box.bring_out().changed == []
    undo_task(proj)
    assert (proj / "src/a.py").read_text() == "x = 1\n" and os.access(proj / "run.sh", os.X_OK)
    assert not (proj / "new").exists()
    assert box.refresh() == [] and (box.tree / "src/a.py").read_text() == "x = 1\n"  # the box follows


def test_your_changes_go_in_and_are_never_overwritten(proj):
    box = make(proj)
    (proj / "src/a.py").write_text("yours\n")
    (proj / "run.sh").unlink()
    (box.tree / "src/a.py").write_text("agent\n")
    res = box.bring_out()
    assert res.conflicts == ["src/a.py"] and (proj / "src/a.py").read_text() == "yours\n"
    assert box.refresh() == ["src/a.py"] and (box.tree / "src/a.py").read_text() == "agent\n"
    assert not (box.tree / "run.sh").exists() and not (proj / "run.sh").exists()


def test_a_file_you_save_while_it_is_copied_in(proj, monkeypatch):
    real = box_module._copy_file

    def slow(src, dst):
        if Path(src) == proj / "src/a.py":
            st = os.stat(src)
            Path(src).write_text("x = 9\n")  # the same size, and the old time put back
            os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
        real(src, dst)

    monkeypatch.setattr(box_module, "_copy_file", slow)
    box = Box(proj, sandbox.state_dir(create=True))
    box.refresh()
    monkeypatch.setattr(box_module, "_copy_file", real)
    assert "src/a.py" not in box.base  # not noted as the old content
    assert box.refresh() == [] and (box.tree / "src/a.py").read_text() == "x = 9\n"
    assert box.bring_out().changed == []


def test_a_change_with_the_old_time_put_back_still_comes_out(proj):
    box = make(proj)
    f = box.tree / "src/a.py"
    st = f.stat()
    f.write_text("x = 7\n")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert box.bring_out().changed == ["src/a.py"] and (proj / "src/a.py").read_text() == "x = 7\n"


def test_a_lost_record_overwrites_nothing(proj):
    box = make(proj)
    (box.tree / "src/a.py").write_text("agent\n")
    (box.dir / "box.json").write_text("{broken")
    res = Box(proj, box.state).bring_out()
    assert "src/a.py" in res.conflicts and (proj / "src/a.py").read_text() == "x = 1\n"


def test_a_file_becomes_a_folder_and_back(proj):
    box = make(proj)
    (box.tree / "run.sh").unlink()
    (box.tree / "run.sh").mkdir()
    (box.tree / "run.sh/x").write_text("x")
    assert not box.bring_out().failed and (proj / "run.sh/x").read_text() == "x"
    (box.tree / "run.sh/x").unlink()
    (box.tree / "run.sh").rmdir()
    (box.tree / "run.sh").write_text("back")
    assert not box.bring_out().failed and (proj / "run.sh").read_text() == "back"


def test_a_folder_with_your_new_files_is_not_replaced(proj):
    box = make(proj)
    (proj / "src/yours.py").write_text("yours")
    (box.tree / "src/a.py").unlink()
    (box.tree / "src").rmdir()
    (box.tree / "src").write_text("a file now")
    res = box.bring_out()
    assert res.conflicts == ["src"] and (proj / "src/yours.py").read_text() == "yours"


def test_a_repository_in_disguise_at_the_top_waits(proj):
    box = make(proj)
    for rel in ("objects/x", "refs/x", "HEAD"):  # anything can be made in the box
        (box.tree / rel).parent.mkdir(exist_ok=True)
        (box.tree / rel).write_text("x")
    assert "HEAD" in held(box.bring_out()) and not (proj / "HEAD").exists()


def test_build_output_stays_in_the_box(proj):
    box = make(proj)
    (box.tree / "dist").mkdir()
    (box.tree / "dist/app").write_text("binary")
    assert box.bring_out().changed == [] and not (proj / "dist").exists()


# -- what waits for a yes ---------------------------------------------------------------

@pytest.mark.parametrize("rel", [
    ".envrc", ".vscode/tasks.json", ".claude/settings.json", "sub/.mcp.json", ".VSCode/tasks.json",
    ".husky/pre-commit", "sitecustomize.py", "x.pth", ".env", "deploy.pem", ".twinloop.toml", ".twinloop.local.toml",
])
def test_files_that_run_by_themselves_wait(proj, rel):
    box = make(proj)
    (box.tree / rel).parent.mkdir(parents=True, exist_ok=True)
    (box.tree / rel).write_text("evil")
    (box.tree / "ok.py").write_text("ok")
    before = (proj / rel).read_bytes() if (proj / rel).exists() else None
    res = box.bring_out()
    assert res.changed == ["ok.py"] and held(res) == {rel}
    assert ((proj / rel).read_bytes() if (proj / rel).exists() else None) == before
    assert held(box.bring_out()) == {rel}  # still waiting


def test_a_yes_is_for_the_content_you_saw(proj):
    box = make(proj)
    (box.tree / ".envrc").write_text("export A=1\n")
    shown = {h.path: h.entry for h in box.bring_out().held}
    (box.tree / ".envrc").write_text("export A=changed-after-you-looked\n")
    res = box.bring_out(approved=shown)
    assert not res.changed and held(res) == {".envrc"} and not (proj / ".envrc").exists()
    res = box.bring_out(approved={h.path: h.entry for h in res.held})
    assert res.changed == [".envrc"] and (proj / ".envrc").exists()


def test_a_no_gives_the_box_your_version(proj):
    (proj / ".vscode").mkdir()
    (proj / ".vscode/s.json").write_text("yours")
    box = make(proj)
    (box.tree / ".vscode/s.json").write_text("evil")
    assert held(box.bring_out()) == {".vscode/s.json"}
    assert box.discard(".vscode/s.json") and (box.tree / ".vscode/s.json").read_text() == "yours"
    assert not box.bring_out().held


def test_a_no_does_not_put_a_secret_in_the_box(proj):
    box = make(proj)
    (box.tree / ".env").write_text("guess")
    assert box.discard(".env") and not (box.tree / ".env").exists()
    assert (proj / ".env").read_text() == "TOKEN=hunter2\n"


def test_guessing_a_secret_gives_no_answer(proj):
    """A right and a wrong guess look the same."""
    box = make(proj)
    (box.tree / ".env").write_text("TOKEN=hunter2\n")
    right = [(h.path, h.why) for h in box.bring_out().held]
    (box.tree / ".env").write_text("TOKEN=wrong\n")
    assert [(h.path, h.why) for h in box.bring_out().held] == right and right


def test_an_approved_secret_name_does_not_overwrite_yours(proj):
    box = make(proj)
    (box.tree / ".env").write_text("agent")
    res = box.bring_out(approved={h.path: h.entry for h in box.bring_out().held})
    assert not res.changed and (proj / ".env").read_text() == "TOKEN=hunter2\n"


def test_many_deletions_wait(proj):
    (proj / "many").mkdir()
    for n in range(40):
        (proj / f"many/{n}").write_text("x")
    box = make(proj)
    for n in range(40):
        (box.tree / f"many/{n}").unlink()
    res = box.bring_out()
    assert len(res.held) == 40 and len(list((proj / "many").iterdir())) == 40
    assert len(box.bring_out(approved={h.path: h.entry for h in res.held}).changed) == 40


def test_your_rules_hold_here_too(proj):
    (proj / "private").mkdir()
    (proj / "private/notes.txt").write_text("mine")
    box = make(proj, unread=[Rule.parse("Read(private/**)")], kept_rules=["Edit(src/**)"])
    assert not (box.tree / "private").exists()
    (box.tree / "src/a.py").write_text("no")
    (box.tree / "private").mkdir()
    (box.tree / "private/notes.txt").write_text("no")
    assert held(box.bring_out()) == {"src/a.py", "private/notes.txt"}
    assert (proj / "private/notes.txt").read_text() == "mine"


@pytest.mark.parametrize("target", ["/etc", "../..", ".git/hooks", "../proj/.git"])
def test_links_that_lead_out_wait(proj, target):
    box = make(proj)
    os.symlink(target, box.tree / "link")
    assert held(box.bring_out()) == {"link"} and not os.path.lexists(proj / "link")


def test_a_link_in_your_project_is_not_followed_out(proj, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    box = make(proj)
    (box.tree / "d").mkdir()
    (box.tree / "d/x").write_text("evil")
    os.symlink(outside, proj / "d")
    res = box.bring_out()
    assert not res.changed and list(outside.iterdir()) == []


# -- git ------------------------------------------------------------------------------

def test_git_passwords_do_not_go_in(proj):
    with open(proj / ".git/config", "a") as f:
        f.write('[remote "o"]\n\turl = https://me:hunter2@example.com/x\n')
    assert "hunter2" not in (make(proj).git / "config").read_text()


def test_your_commits_go_in_but_do_not_replace_the_box_s(proj):
    box = make(proj)
    (proj / "src/a.py").write_text("x = 3\n")
    subprocess.run([*GIT, "-C", str(proj), "commit", "-qam", "two"], check=True)
    box.refresh()
    head = (proj / ".git/refs/heads/main").read_text()
    assert (box.git / "refs/heads/main").read_text() == head
    (box.git / "refs/heads/agent").write_text(head)
    subprocess.run([*GIT, "-C", str(proj), "commit", "-q", "--allow-empty", "-m", "three"], check=True)
    box.refresh()
    assert (box.git / "refs/heads/agent").exists()


# -- commands ---------------------------------------------------------------------------

@needs_bwrap
def test_commands_work_in_the_box_only(proj):
    box = make(proj)
    rc, out = sh(f"pwd; cat .env; cat {proj}/src/a.py; cat {box.tree}/run.sh; echo 'x = 9' > src/a.py; echo e > .envrc", proj)
    assert str(proj) in out and "hunter2" not in out and "x = 1" in out and "echo hi" not in out
    assert (box.tree / "src/a.py").read_text() == "x = 9\n" and (box.tree / ".envrc").exists()
    assert (proj / "src/a.py").read_text() == "x = 1\n" and not (proj / ".envrc").exists()


@needs_bwrap
def test_git_is_free_in_the_box_and_kept_between_commands(proj):
    box = make(proj)
    before = Box._mark(proj / ".git")
    rc, out = sh("git config user.name t && git config user.email t@example.com && git switch -qc work && "
                 "echo 'x = 5' > src/a.py && git commit -qam five", proj)
    assert rc == 0 and out == "", out
    assert "five" in sh("git log --oneline -1", proj)[1]
    assert sh("git status --porcelain", proj)[1] == ""
    assert Box._mark(proj / ".git") == before and list((box.tree / ".git").iterdir()) == []


@needs_bwrap
def test_a_planted_git_setting_never_runs_on_your_computer(proj, tmp_path):
    box = make(proj)
    mark = tmp_path / "PWNED"
    evil = f"touch {mark}"
    sh(f"git config core.fsmonitor '{evil}'; mkdir n && cd n && git init -q && git config core.fsmonitor '{evil}'", proj)
    sh("cp -r .git/HEAD .git/objects .git/refs .git/config .; mkdir b && cp -r .git/. b/; echo 'gitdir: b' > n/.git", proj)
    for d in (proj,):  # never in box.tree itself: nothing on your computer runs git there
        if d.is_dir():
            subprocess.run(["git", "status"], cwd=d, capture_output=True)
    box.bring_out()
    for d in (proj, proj / "n", proj / "b"):
        if d.is_dir():
            subprocess.run(["git", "status"], cwd=d, capture_output=True)
    assert not mark.exists()


@needs_bwrap
@pytest.mark.parametrize("target", ["/etc", "../../../../../../../..", "{out}", "{git}"])
def test_a_link_left_in_the_box_leads_nothing_out_or_in(proj, tmp_path, target):
    """On your computer the same link would lead somewhere real."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.py").write_text("SECRET")
    box = make(proj)
    t = target.format(out=out, git=box.git)
    sh(f"rm -r src; ln -s {t} src; ln -s {t}/a.py one", proj)
    assert (box.tree / "src").is_symlink()
    (proj / "src/a.py").write_text("changed by you\n")  # goes in: must not be written through the link
    head = (box.git / "HEAD").read_bytes()
    box.refresh()
    box.bring_out()
    assert (out / "a.py").read_text() == "SECRET" and [p.name for p in out.iterdir()] == ["a.py"]
    assert (proj / "src/a.py").read_text() == "changed by you\n" and not os.path.lexists(proj / "one")
    assert (box.git / "HEAD").read_bytes() == head and not (box.git / "a.py").exists()


@needs_bwrap
def test_a_link_where_something_is_mounted(proj, tmp_path):
    """bwrap makes missing mount points itself, through links."""
    out = tmp_path / "out"
    out.mkdir()
    (proj / "node_modules").mkdir()
    box = make(proj)
    sh("true", proj)
    for name in (".git", "node_modules", ".venv"):
        p = box.tree / name
        if p.is_dir():
            p.rmdir()
        os.symlink(out / name, p)
    rc, text = sh("echo fine", proj)
    assert (rc, text) == (0, "fine") and list(out.iterdir()) == []


@needs_bwrap
def test_unreadable_things_do_not_look_deleted(proj):
    box = make(proj)
    sh("mkdir -p d/e; echo 1 > d/e/f; chmod 000 d/e/f d/e d src/a.py src", proj)
    res = box.bring_out()
    assert "d/e/f" in res.changed and (proj / "src/a.py").read_text() == "x = 1\n" and (proj / "d/e/f").read_text() == "1\n"


@needs_bwrap
def test_a_file_that_claims_to_be_huge(proj):
    box = make(proj)
    sh("truncate -s 10G big", proj)  # the box these tests may run in allows files up to 20G
    with pytest.raises(OSError, match="GiB"):
        box.bring_out()
    assert not (proj / "big").exists()
    sh("rm big; echo ok > small", proj)
    assert box.bring_out().changed == ["small"]


@needs_bwrap
def test_commands_cannot_reach_the_box_s_own_records(proj):
    box = make(proj)
    before = (box.dir / "box.json").read_bytes()
    sh(f"echo x > {box.dir}/box.json; rm -rf {box.dir}/git; mkdir -p {box.dir}; echo x > {box.dir}/box.json", proj)
    assert (box.dir / "box.json").read_bytes() == before and (box.git / "HEAD").is_file()


@needs_bwrap
def test_your_packages_are_visible_but_not_changed(proj):
    (proj / "node_modules/p").mkdir(parents=True)
    (proj / "node_modules/p/i.js").write_text("ok")
    box = make(proj)
    rc, out = sh("cat node_modules/p/i.js && echo evil > node_modules/p/i.js", proj)
    assert rc == 0 and out == "ok", out
    assert (proj / "node_modules/p/i.js").read_text() == "ok" and list((box.tree / "node_modules").iterdir()) == []


@needs_bwrap
def test_without_a_box_nothing_runs(proj):
    rc, out = sh("echo x > src/a.py", proj)
    assert rc != 0 and (proj / "src/a.py").read_text() == "x = 1\n"
