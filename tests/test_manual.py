"""The front page stays short, the manual lists every command, and no link in them leads nowhere."""

import re
from pathlib import Path

from twinloop.inputs import COMMANDS

ROOT = Path(__file__).parent.parent
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs" / "manual").glob("*.md"))]
LINK = re.compile(r"\]\(([^)\s]+)\)")


def headings(path):
    out, fence = set(), False
    for line in path.read_text().splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence and (m := re.match(r"#{1,6} (.*)", line)):
            out.add(re.sub(r"[^\w\- ]", "", m[1].strip().lower()).replace(" ", "-"))
    return out


def test_the_front_page_is_short():
    lines = (ROOT / "README.md").read_text().splitlines()
    assert len(lines) <= 200, "the details belong in docs/manual"


def test_every_command_is_in_the_manuals_list():
    text = (ROOT / "docs/manual/README.md").read_text().split("## All commands", 1)[1]
    for command in COMMANDS:
        assert f"| `{command}`" in text, command


def test_no_link_leads_nowhere():
    assert len(PAGES) > 8
    for page in PAGES:
        for target in LINK.findall(page.read_text()):
            if re.match(r"[a-z]+:", target):  # another site
                continue
            file, _, anchor = target.partition("#")
            there = (page.parent / file).resolve() if file else page
            assert there.is_file(), f"{page.name}: {target}"
            if anchor and there.suffix == ".md":
                assert anchor in headings(there), f"{page.name}: {target}"
