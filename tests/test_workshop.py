"""What gets into the box: tools, packages, and the places they're mounted on."""

import os
import shutil
import subprocess
import sys
import socket
import threading

import pytest

from tests.test_box import needs_bwrap, private_state  # noqa: F401
from tests.test_box_gate import Asked, read, sh, use
from tests.test_installs import needs_npm, needs_uv, registry  # noqa: F401
from tests.test_installs import proj as packages  # noqa: F401
from twinloop import installs, tooldoor, wall
from twinloop.gate import PermissionGate
from twinloop.rules import parse_rules
from twinloop.wall import Mount


@pytest.fixture
def home(tmp_path):
    h = (tmp_path / "home").resolve()
    h.mkdir()
    return h


@pytest.fixture
def proj(home):
    p = home / "code/app"
    p.mkdir(parents=True)
    return p


def program(path, text="#!/bin/sh\necho hi\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def names(home, proj):
    return {t.path.removeprefix(str(home)) for t in tooldoor.listed(home, proj) if t.path.startswith(str(home))}


# -- which tools ---------------------------------------------------------------------

def test_known_tools_are_found_and_others_are_not(home, proj):
    program(home / ".local/bin/ruff")
    program(home / ".local/bin/my-deploy")
    program(home / ".nvm/versions/node/v22/bin/node")
    program(home / ".local/share/uv/tools/mypy/bin/mypy")
    program(home / ".local/share/uv/tools/private-tool/bin/x")
    os.symlink(home / ".local/share/uv/tools/mypy/bin/mypy", home / ".local/bin/mypy")
    assert names(home, proj) == {"/.local/bin/ruff", "/.local/bin/mypy", "/.nvm/versions/node/v22", "/.local/share/uv/tools/mypy"}


def test_a_known_name_that_leads_elsewhere_is_not_taken(home, proj):
    program(home / "private/thing")
    (home / ".local/bin").mkdir(parents=True)
    os.symlink(home / "private/thing", home / ".local/bin/uv")
    (home / ".nvm/versions").mkdir(parents=True)
    os.symlink(home / "private", home / ".nvm/versions/node")
    (home / ".rustup/toolchains").mkdir(parents=True)
    os.symlink(home, home / ".rustup/toolchains/stable")
    program(home / ".local/bin/rg").parent.chmod(0o777)  # anyone could have put it there
    assert names(home, proj) == set()


@pytest.mark.parametrize("path", ["~", "~/..", "/", "/etc", "/etc/ssl", "~/.ssh", "~/.ssh/keys", "~/.config/gh", "~/.claude", "~/.local", "~/.local/share",
                                  "~/.local/state/twinloop", "~/code", "~/code/app", "~/code/app/bin", "/proc/self/root", "/run/user", "/var/run",
                                  "~/tricky", "~/x/../.ssh", "relative/path", "~/missing"])
def test_what_can_never_be_added(home, proj, path):
    for d in (".ssh/keys", ".config/gh", ".claude", ".local/share", ".local/state/twinloop", "code/app/bin", "x"):
        (home / d).mkdir(parents=True, exist_ok=True)
    os.symlink(home / ".ssh", home / "tricky")
    with pytest.raises(ValueError):
        tooldoor.add(path, home, proj)
    assert names(home, proj) == set()


def test_add_and_take_out(home, proj):
    other = home / "code/other"
    other.mkdir()
    program(home / "tools/bin/mine")
    program(home / ".local/bin/ruff")
    tooldoor.add("~/tools", home, proj)
    assert names(home, proj) == {"/tools", "/.local/bin/ruff"} and names(home, other) == {"/.local/bin/ruff"}
    tooldoor.without(["~/.local/bin/ruff"], home, proj)                         # one twinloop finds by itself: without_tools
    assert names(home, proj) == {"/tools"} and "/.local/bin/ruff" in names(home, other)
    tooldoor.without([], home, proj)
    assert names(home, proj) == {"/tools", "/.local/bin/ruff"}
    assert tooldoor.take_back(str(home / "tools"), proj) and names(home, proj) == {"/.local/bin/ruff"}
    assert not tooldoor.take_back(str(home / "tools"), proj)
    tooldoor.add("~/tools", home, proj, everywhere=True)                         # from before: for every project,
    assert "/tools" in names(home, other)
    from twinloop import projectfile

    projectfile.set_moved(other)                                                 # until that project's own file says what is open
    assert "/tools" not in names(home, other) and "/tools" in names(home, proj)


def test_an_added_folder_that_became_a_link_is_dropped(home, proj):
    program(home / "tools/x")
    (home / ".ssh").mkdir()
    tooldoor.add("~/tools", home, proj)
    shutil.rmtree(home / "tools")
    os.symlink(home / ".ssh", home / "tools")
    assert names(home, proj) == set()


def test_secrets_and_sockets_in_a_tool_folder_are_covered(home, proj, tmp_path):
    d = home / "t"
    program(d / "run")
    (d / ".env").write_text("KEY=1")
    (d / "id_rsa").write_text("k")
    (d / "public.pem").write_text("-----BEGIN CERTIFICATE-----")
    (d / "private.pem").write_text("-----BEGIN PRIVATE KEY-----")
    s = socket.socket(socket.AF_UNIX)
    here = os.open(d, os.O_PATH)
    s.bind(f"/proc/self/fd/{here}/agent.sock")
    tooldoor.add("~/t", home, proj)
    mounts, notes = tooldoor.mounts(home, proj, tmp_path / "empty")
    s.close()
    os.close(here)
    assert {os.path.basename(m.dst) for m in mounts if m.note == "covered" and m.dst.startswith(str(d))} == {".env", "id_rsa", "private.pem", "agent.sock"} and not notes


def test_homebrew_openssl_gets_its_settings_but_never_its_keys(home, proj, monkeypatch):
    """Any version: the list once named @3 only, and @4 didn't start in the box."""
    brew = home / "brew"
    monkeypatch.setattr(tooldoor, "BREW", str(brew))
    monkeypatch.setattr(tooldoor, "FOLDERS", (f"{brew}/etc/ca-certificates",))
    program(brew / "etc/ca-certificates/cert.pem")
    program(home / ".ssh/id")
    for version in ("openssl@3", "openssl@4", "openssl@4-backup"):
        program(brew / "etc" / version / "openssl.cnf")
        program(brew / "etc" / version / "private/mykey")
    os.symlink(brew / "etc/ca-certificates/cert.pem", brew / "etc/openssl@4/cert.pem")
    os.symlink(home / ".ssh", brew / "etc/openssl@4/certs")
    os.symlink(home / ".ssh", brew / "etc/openssl@5")
    assert {n.removeprefix("/brew/etc/") for n in names(home, proj)} == {
        "ca-certificates", "openssl@3/openssl.cnf", "openssl@4/openssl.cnf", "openssl@4/cert.pem"}


# -- where things are mounted -----------------------------------------------------------

@pytest.mark.parametrize("folder", [True, False])
def test_mount_points_never_follow_a_link(tmp_path, folder):
    out, tree = tmp_path / "out", tmp_path / "tree"
    out.mkdir()
    tree.mkdir()
    src = tmp_path / "src"
    src.mkdir() if folder else src.write_text("")
    ms = [Mount("write", str(tree), "/p", wall.PROJECT), Mount("read", str(src), "/p/a/b/c", wall.TOOLS)]
    os.symlink(out, tree / "a")
    wall.make_points(ms)
    assert not (tree / "a").is_symlink() and (tree / "a/b/c").is_dir() == folder and not list(out.iterdir())
    shutil.rmtree(tree / "a/b")
    os.symlink(out, tree / "a/b")
    wall.make_points(ms)
    assert (tree / "a/b/c").exists() and not list(out.iterdir())
    (tree / "a/b/c").rmdir() if folder else (tree / "a/b/c").unlink()
    os.symlink(out / "new", tree / "a/b/c")
    wall.make_points(ms)
    assert not (tree / "a/b/c").is_symlink() and not list(out.iterdir())


def test_a_package_list_swapped_while_it_is_read(tmp_path):
    """A program in the box can do this at any moment. It must not hang us or
    make us read another file."""
    (tmp_path / "other.toml").write_text('[build-system]\nrequires = ["private-name"]\n')
    f = tmp_path / "pyproject.toml"
    os.symlink(tmp_path / "other.toml", f)
    assert installs._build_needs(tmp_path) == []
    f.unlink()
    os.mkfifo(f)
    got = []
    t = threading.Thread(target=lambda: got.append(installs._build_needs(tmp_path)), daemon=True)
    t.start()
    t.join(3)
    assert got == [[]]


# -- packages --------------------------------------------------------------------------

@pytest.fixture
async def shop(packages, registry, log, monkeypatch):  # noqa: F811
    """A gate whose installs reach the fake registry."""
    ca, port, _ = registry
    shutil.copy(ca, packages / "ca.crt")
    real = installs.plan

    def plan(command, root):
        fetch = real(command, root)
        return fetch and {**fetch, "files": [*fetch["files"], "ca.crt"], "hosts": {h: ["127.0.0.1", port] for h in fetch["hosts"]},
                          "env": {"SSL_CERT_FILE": "ca.crt", "NODE_EXTRA_CA_CERTS": "ca.crt"}}

    monkeypatch.setattr(installs, "plan", plan)
    g = PermissionGate(packages, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    await g.fill_box()
    yield g
    await g.shop.close()


@needs_bwrap
@needs_uv
async def test_uv_in_the_box(shop, packages):
    ok, asked, out = await sh(shop, "uv add demo-pkg")
    assert ok and not asked and "demo-pkg" in (await read(shop, "pyproject.toml")).text, out
    assert "demo-pkg" not in (packages / "pyproject.toml").read_text()
    assert "42" in (await sh(shop, "uv run python -c 'import demo_pkg; print(demo_pkg.VALUE)'"))[2]
    await shop.empty_box()
    assert "demo-pkg" in (packages / "pyproject.toml").read_text() and not (packages / ".venv").exists()
    await shop.fill_box()
    assert "42" in (await sh(shop, ".venv/bin/python -c 'import demo_pkg; print(demo_pkg.VALUE)'"))[2]


@needs_bwrap
@needs_npm
async def test_npm_in_the_box(shop, packages):
    ok, asked, out = await sh(shop, "npm install left-demo")
    assert ok and not asked
    assert "42" in (await sh(shop, "node -e \"console.log(require('left-demo'))\""))[2], out
    out = (await sh(shop, "cat node_modules/left-demo/net.txt"))[2]
    assert "ENETUNREACH" in out or "EHOSTUNREACH" in out
    # Nothing put in the cache by a command is there for the next download.
    await sh(shop, "cp source.py /run/twinloop/cache/stolen")
    cache = installs.tools_dir(shop.box.state, packages.resolve()) / "cache"
    assert cache.is_dir() and not any(b"my code" in p.read_bytes() for p in cache.rglob("*") if p.is_file())


@needs_bwrap
@needs_uv
async def test_uv_pip_install_into_a_copy_of_your_venv(shop, packages):
    subprocess.run(["uv", "venv", "-q", "--offline", "--python", sys.executable, str(packages / ".venv")], check=True)
    before = sorted(str(p) for p in (packages / ".venv").rglob("*"))
    await shop.fill_box()
    ok, asked, out = await sh(shop, "uv pip install -r requirements.txt")
    assert ok and not asked
    assert "42" in (await sh(shop, ".venv/bin/python -c 'import demo_pkg; print(demo_pkg.VALUE)'"))[2], out
    await shop.empty_box()
    assert sorted(str(p) for p in (packages / ".venv").rglob("*")) == before


@needs_bwrap
@needs_npm
async def test_a_hostile_copy_stays_in_the_box(shop, packages, tmp_path):
    """Links planted in the box's own node_modules aren't followed outside it."""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f").write_text("keep")
    (packages / "node_modules").mkdir()
    await shop.fill_box()
    await sh(shop, "npm install left-demo")
    await sh(shop, f"ln -s {victim} node_modules/link; chmod 000 node_modules/left-demo")
    (packages / "node_modules/mine").write_text("x")  # you change yours: the copy is deleted
    await shop.fill_box()
    out = (await sh(shop, "ls node_modules"))[2]
    assert "mine" in out and "link" not in out and (victim / "f").read_text() == "keep"
    left = installs.tools_dir(shop.box.state, packages.resolve())
    assert not [p.name for p in left.iterdir() if p.name.startswith("node_modules") and p.name != "node_modules.from"]


@needs_bwrap
@needs_npm
@pytest.mark.parametrize("perms", [{"installs": "ask"}, {"ask": ["Bash(npm install*)"]}])
async def test_your_settings_decide_and_a_yes_really_installs(shop, perms):
    shop.rules = parse_rules(perms, "t")
    ok, asked, _ = await sh(shop, "npm install left-demo")
    assert not ok and asked and not (await sh(shop, "ls node_modules/left-demo"))[2].startswith("hook")
    ok, asked, out = await sh(shop, "npm install left-demo", yes=True)
    assert ok and asked and "42" in (await sh(shop, "node -e \"console.log(require('left-demo'))\""))[2], out
    shop.rules = parse_rules({"deny": ["Bash(npm *)"]}, "t")
    assert (await sh(shop, "npm install left-demo"))[:2] == (False, False)


@pytest.mark.live
@needs_bwrap
@needs_uv
@needs_npm
async def test_live_installs_from_the_real_registries(packages, log):  # noqa: F811
    g = PermissionGate(packages, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    await g.fill_box()
    await sh(g, "uv add iniconfig")
    assert "ok" in (await sh(g, "uv run python -c 'import iniconfig; print(\"ok\")'"))[2]
    await sh(g, "npm install is-number")
    assert "true" in (await sh(g, "node -e \"console.log(require('is-number')(5))\""))[2]
    await g.shop.close()


@needs_bwrap
async def test_a_failed_download_says_so_and_runs_nothing(shop):
    _, _, ans = await use(shop, "Bash", {"command": "npm install not-there"})
    assert ans.error and "couldn't be downloaded" in ans.text
    assert "not-there" not in (await read(shop, "package.json")).text


@needs_bwrap
async def test_the_download_step_has_only_the_lists(shop, packages, monkeypatch):
    (packages / ".env").write_text("KEY=hunter2")
    real = installs.plan

    def probe(command, root):
        fetch = real(command, root)
        code = ("import os, socket\nprint('files', sorted(os.listdir('.')))\nprint('tmp', os.listdir('/tmp'))\n"
                f"print('source', os.path.exists({str(packages / 'source.py')!r}))\n"
                "try: socket.create_connection(('1.1.1.1', 443), 3); print('REACHED')\nexcept OSError: print('no way')\n"
                "raise SystemExit(5)")
        return fetch and {**fetch, "steps": [[["/usr/bin/env", "python3", "-c", code], True]]}

    monkeypatch.setattr(installs, "plan", probe)
    ans = await shop.use("Bash", {"command": "uv sync"}, Asked())
    assert ans.error and "source False" in ans.text and "no way" in ans.text and "REACHED" not in ans.text, ans.text
    assert "files ['ca.crt', 'pyproject.toml']" in ans.text
