"""How long the way in takes with many small files:

    uv run python experiments/box_tools/copy_speed.py [FILES]
"""

import subprocess
import sys
import tempfile
import time
from pathlib import Path

from twinloop.box import Box


def timed(what, f):
    start = time.perf_counter()
    f()
    print(f"{what:44}{time.perf_counter() - start:7.2f} s")


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 20_000
    with tempfile.TemporaryDirectory(prefix="copy-speed-") as tmp:
        project = Path(tmp).resolve() / "project"
        for i in range(count):
            p = project / f"src/d{i // 100}/f{i}.py"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"value = {i}\n" * 100)
        kind = subprocess.run(["stat", "-f", "-c", "%T", str(project)], capture_output=True, text=True).stdout.strip()
        print(f"{count} files of about 1.5 KB on {kind}")
        timed("plain cp, sharing data where possible", lambda: subprocess.run(
            ["cp", "-a", "--reflink=auto", str(project), str(project.with_name("copy"))], check=True))
        box = Box(project, Path(tmp) / "state")
        timed("today's box: first copy", box.refresh)
        timed("today's box: again, nothing changed", box.refresh)
        (box.tree / "src/d0/f0.py").write_text("changed\n")
        timed("today's box: bring one change out", box.bring_out)
        assert (project / "src/d0/f0.py").read_text() == "changed\n"


if __name__ == "__main__":
    main()
