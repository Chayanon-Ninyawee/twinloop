"""For tests: your own settings file for a project, written as `:config` does it."""

from twinloop import configfile, projectdoors
from twinloop.rules import LOCAL_FILE


async def config(gate, log, text, name=LOCAL_FILE):
    """The file becomes this text, as if you had written it in your editor
    with `:config`. Gives what twinloop said."""
    project, said = gate.project_root, []
    before = projectdoors.keys(project, gate.rules, name)
    configfile.write(project, name, text.encode())
    await projectdoors.edited(project, gate, log, gate.rules, name, before, lambda words, err=False: said.append(words))
    await gate.fill_box()
    return "\n".join(said)


def folders(*paths, write=False):
    return "[doors]\nfolders = [" + ", ".join(f'{{ path = "{p}"{", access = \"write\"" if write else ""} }}' for p in paths) + "]\n"
