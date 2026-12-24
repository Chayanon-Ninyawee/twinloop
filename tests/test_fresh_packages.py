"""A goal's check runs with packages installed fresh from the lock file, not
with those the agent could change (installs.fresh, Workshop._fresh). With the
real uv and npm, and the fake registry of test_installs.py."""

import shutil
import subprocess
import sys

import pytest

from tests.test_box import needs_bwrap, private_state  # noqa: F401
from tests.test_box_gate import sh
from tests.test_goal import bash, make
from tests.test_installs import needs_npm, needs_uv, registry  # noqa: F401
from tests.test_installs import proj as packages  # noqa: F401
from tests.test_workshop import shop  # noqa: F401
from twinloop import installs

PY = ".venv/bin/python -c 'import demo_pkg; print(demo_pkg.VALUE)'"
JS = "node -e \"console.log(require('left-demo'))\""
POISON = "echo 'VALUE = 666' > $(ls -d .venv/lib/python*/site-packages/demo_pkg)/__init__.py"


def base(gate):
    return installs.tools_dir(gate.box.state, gate.box.project)


@needs_bwrap
@needs_uv
async def test_a_changed_python_package_does_not_reach_the_check(shop, packages, registry):  # noqa: F811
    assert (await sh(shop, "uv add demo-pkg"))[0]
    await sh(shop, POISON)
    assert "666" in (await sh(shop, PY))[2]
    asked = len(registry[2])
    res, _ = await shop.run_check(PY, 60)
    assert res.passed and res.output.strip() == "42" and res.packages == ((".venv", "uv.lock"),), res
    assert len(registry[2]) == asked, "all of it was in the cache"
    assert "666" in (await sh(shop, PY))[2], "the agent's own stay as they are"
    assert not (base(shop) / "fresh").exists()


@needs_bwrap
@needs_npm
async def test_a_changed_npm_package_does_not_reach_the_check(shop, packages):
    assert (await sh(shop, "npm install left-demo"))[0]
    await sh(shop, "echo 'module.exports = 666' > node_modules/left-demo/i.js; mkdir node_modules/extra; echo > node_modules/extra/index.js")
    assert "666" in (await sh(shop, JS))[2]
    res, _ = await shop.run_check(f"{JS}; ls node_modules", 60)
    assert res.output.split() == ["42", "left-demo"] and res.packages == (("node_modules", "package-lock.json"),), res


@needs_bwrap
@needs_uv
async def test_a_check_cannot_change_the_packages_of_the_next(shop, packages):
    await sh(shop, "uv add demo-pkg")
    assert (await shop.run_check(POISON, 60))[0].passed
    assert (await shop.run_check(PY, 60))[0].output.strip() == "42"
    assert "42" in (await sh(shop, PY))[2], "nor the agent's"


@needs_bwrap
@needs_uv
async def test_what_is_not_in_the_cache_is_downloaded_again(shop, packages):
    await sh(shop, "uv add demo-pkg")
    shutil.rmtree(base(shop) / "cache/uv")
    res, _ = await shop.run_check(PY, 60)
    assert res.passed and res.output.strip() == "42", res


@needs_bwrap
@needs_uv
@pytest.mark.parametrize("trick", ["rm uv.lock", "rm uv.lock; ln -s /etc/hosts uv.lock", "echo nonsense > uv.lock", "rm uv.lock; mkdir uv.lock"])
async def test_without_a_good_lock_file_the_check_fails(shop, packages, trick):
    """Never the agent's packages instead, or it could just break the lock."""
    await sh(shop, "uv add demo-pkg")
    await shop.empty_box()  # your project has the lock now
    await shop.fill_box()
    await sh(shop, f"{POISON}; {trick}")
    res, _ = await shop.run_check("true", 60)
    assert not res.passed and res.code is None and "couldn't be installed fresh" in res.why, res


@needs_bwrap
@needs_uv
async def test_the_lock_file_decides_not_what_was_put_there_by_hand(shop, packages):
    await sh(shop, "uv sync")
    assert (await sh(shop, "uv pip install demo-pkg"))[0] and "42" in (await sh(shop, PY))[2]
    res, _ = await shop.run_check(PY, 60)
    assert not res.passed and "demo_pkg" in res.output


@needs_bwrap
@needs_uv
async def test_groups_and_extras_are_installed_again_and_a_gone_one_is_no_problem(shop, packages):
    await sh(shop, "uv add --group test demo-pkg")
    assert (await shop.run_check(PY, 60))[0].output.strip() == "42"
    text = (packages / "pyproject.toml").read_text()
    await sh(shop, f"cat > pyproject.toml <<'E'\n{text}E")
    assert (await sh(shop, "uv lock"))[0]
    res, _ = await shop.run_check("true", 60)
    assert res.passed, res


@needs_bwrap
@needs_uv
async def test_a_failed_install_leaves_you_with_your_own_packages(shop, packages):
    """It made a copy the agent can change, but installed nothing."""
    subprocess.run(["uv", "venv", "-q", "--offline", "--python", sys.executable, str(packages / ".venv")], check=True)
    (packages / ".venv/tool").write_text("yours")
    await shop.fill_box()
    await sh(shop, "uv pip install not-there")
    await sh(shop, "echo changed > .venv/tool")
    assert "changed" in (await sh(shop, "cat .venv/tool"))[2]
    res, _ = await shop.run_check("cat .venv/tool; echo again > .venv/tool", 60)
    assert res.output.strip() == "yours" and res.packages == ((".venv", "yours"),)
    assert (packages / ".venv/tool").read_text() == "yours"


@needs_bwrap
@needs_uv
async def test_without_any_lock_file_it_says_so(shop, packages):
    (packages / "pyproject.toml").unlink()
    await shop.fill_box()
    await sh(shop, "uv venv -q; true")
    await sh(shop, "uv pip install demo-pkg")
    res, _ = await shop.run_check("true", 60)
    assert res.passed and res.packages == ((".venv", ""),)


@needs_bwrap
@needs_uv
async def test_a_check_that_is_only_tried_gets_them_too(shop, packages):
    await sh(shop, "uv add demo-pkg")
    await sh(shop, POISON)
    assert (await shop.try_check(PY, 60)).output.strip() == "42"


@needs_bwrap
@needs_uv
async def test_a_goal_cannot_be_passed_with_a_changed_package(shop, packages, log):
    ui, out = make(shop, log, [bash("uv add demo-pkg"), bash(POISON)], rounds=1)
    await ui.command(f":check {PY} | grep -q 666")
    await ui.command(":goal x")
    assert "goal not reached" in out.getvalue() and "goal reached" not in out.getvalue()
    await ui.command(f":check {PY} | grep -q 42")
    await ui.command(":goal continue")
    assert "goal reached" in out.getvalue() and "installed fresh from uv.lock, which the agent changed" in out.getvalue()


def test_the_note_is_forgotten_with_the_copy(tmp_path):
    state, proj = tmp_path / "state", tmp_path / "p"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='a'\nversion='0'\n")
    (proj / "uv.lock").write_text("")
    fetch = installs.plan("uv sync --group a --extra b --all-groups", proj)
    installs.prepare(state, proj, fetch)
    assert installs.fresh(state, proj, proj) == [(".venv", "yours", [])]
    installs.installed(state, proj, fetch)
    assert installs.fresh(state, proj, proj) == [(".venv", "uv.lock", [
        ["uv", "sync", "--frozen", "--group", "a", "--extra", "b", "--all-groups"], ["uv", "sync", "--frozen"]])]
    installs.installed(state, proj, installs.plan("uv lock", proj))
    installs.installed(state, proj, installs.plan("uv add --optional c --dev x", proj))
    assert installs.fresh(state, proj, proj)[0][2][0][-2:] == ["--extra", "c"]
    (proj / ".venv").mkdir()  # you install something yourself: the copy starts again
    installs.prepare(state, proj, fetch)
    assert installs.fresh(state, proj, proj) == [(".venv", "yours", [])]
