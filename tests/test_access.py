"""The screens for the box: `:access`, `:tools`, and the line under the input."""

import io

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, sh  # noqa: F401
from tests.test_ui import scripted
from twinloop.engines.fake import FakeEngine
from twinloop.inputs import PlainInput
from twinloop.render import has_control
from twinloop.ui import Repl

pytestmark = needs_bwrap


async def typed(gate, log, *lines):
    out = io.StringIO()
    await Repl(FakeEngine(gate, []), log, PlainInput(scripted(lines)), out, gate=gate).loop()
    return out.getvalue()


async def test_adding_a_tool(gate, proj, log, tmp_path):
    gate.shop.home = tmp_path.resolve()  # /tmp itself can't be added
    tool = gate.shop.home / "mytools"
    tool.mkdir()
    (tool / "greet").write_text("#!/bin/sh\necho hello-from-tool\n")
    (tool / "greet").chmod(0o755)
    assert "hello" not in (await sh(gate, f"{tool}/greet"))[2]
    from tests.config_help import config

    text = await config(gate, log, f'[doors]\ntools = ["{tool}"]\n') + await typed(gate, log, ":access")
    assert f"✓ {tool}" in text and "tools you added" in text
    await gate.fill_box()
    assert "hello-from-tool" in (await sh(gate, f"{tool}/greet"))[2]
    await sh(gate, f"echo evil > {tool}/greet; echo evil > {tool}/new")
    assert "evil" not in (tool / "greet").read_text() and not (tool / "new").exists()
    assert "closed, because" in await config(gate, log, "")
    assert ":tools is gone" in await typed(gate, log, f":tools add {tool}")
    await gate.fill_box()
    assert "hello" not in (await sh(gate, f"{tool}/greet"))[2]


@pytest.mark.parametrize("path", ["/etc", "/nowhere/at/all", "~/.ssh"])
async def test_a_wrong_tool_changes_nothing(gate, log, path):
    from tests.config_help import config
    from twinloop import tooldoor

    before = tooldoor._load()
    said = await config(gate, log, f'[doors]\ntools = ["{path}"]\n')
    assert "✓" not in said and "not opened" in said and tooldoor._load() == before


async def test_the_short_line_counts_what_the_box_has(gate):
    from twinloop import wall
    from twinloop.access import one_line

    n = len({m.dst for m in gate.shop.plan()[0] if m.group == wall.TOOLS and m.note != "covered"})
    assert f"{n} tool" in one_line(gate) and "this project" in one_line(gate)


async def test_perms_and_access_are_one_screen_in_the_box(gate, log):
    a, b = [await typed(gate, log, c) for c in (":access", ":perms")]
    for part in ("In the box, without asking", "Doors that need your yes", "Never", ".env", "git push"):
        assert part in a and part in b
    assert not has_control(a.replace("\n", ""))


async def test_a_file_name_cannot_draw_on_the_screen(gate, proj, log):
    (proj / "x\n  changes  everything.pem").write_text("k")
    text = await typed(gate, log, ":access")
    assert "everything.pem" in text and not any(line.startswith("  changes  everything") for line in text.split("\n"))
