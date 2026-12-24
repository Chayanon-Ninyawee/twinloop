"""How long the box takes to copy a project in: first copy, then with nothing
changed. `uv run python experiments/profile_copy.py [files] [--profile]`"""

import cProfile
import pstats
import shutil
import sys
import tempfile
import time
from pathlib import Path

from twinloop.box import Box

n = int(next((a for a in sys.argv[1:] if a.isdigit()), 20_000))
top = Path(tempfile.mkdtemp())
proj = top / "proj"
for i in range(n):
    d = proj / f"d{i % 50}" / f"e{i % 400}"
    if i < 20_000:
        d.mkdir(parents=True, exist_ok=True)
    (d / f"f{i}.txt").write_text(f"file {i}\n" * 150)
try:
    t = time.perf_counter()
    shutil.copytree(proj, top / "plain")
    print(f"plain copy      {time.perf_counter() - t:.2f} s")
    box = Box(proj, top / "state")
    prof = cProfile.Profile() if "--profile" in sys.argv else None
    for what in ("first refresh", "second refresh", "third refresh", "bring_out"):
        t = time.perf_counter()
        if prof and what.startswith("third" if "--later" in sys.argv else "first"):
            prof.enable()
        (box.bring_out if what == "bring_out" else box.refresh)()
        if prof:
            prof.disable()
        print(f"{what:15} {time.perf_counter() - t:.2f} s")
    if prof:
        pstats.Stats(prof).sort_stats("tottime").print_stats(22)
finally:
    shutil.rmtree(top)
