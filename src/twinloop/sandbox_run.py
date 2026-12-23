"""The sandbox runner: `python -I -m twinloop.sandbox_run <spec>`.

Started by the shell line from sandbox.wrap(), with an empty environment.
Runs the command in bwrap on an overlay of the project, then copies the
changes back, without protected paths and only when the command exited by
itself. Everything here runs OUTSIDE the sandbox, so it uses no PATH, runs
no other program than bwrap (by absolute path), and trusts nothing it finds
in the overlay's upper layer: names, file types and symlinks are all
handled as hostile data.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from twinloop.sandbox import PROTECTED, bwrap_args, remove_tree, unusable_reason

OPAQUE_XATTRS = ("user.overlay.opaque", "trusted.overlay.opaque")


def say(msg: str) -> None:
    try:
        sys.stderr.write(f"twinloop sandbox: {msg}\n")
        sys.stderr.flush()
    except OSError:
        pass


def is_whiteout(st: os.stat_result) -> bool:
    return stat.S_ISCHR(st.st_mode) and st.st_rdev == 0


def is_opaque(path: str) -> bool:
    for name in OPAQUE_XATTRS:
        try:
            if os.getxattr(path, name, follow_symlinks=False) in (b"y", b"x"):
                return True
        except OSError:
            continue
    return False


class CopyBack:
    """Apply an overlay upper layer to the real project, safely."""

    def __init__(self, upper: Path, project: Path):
        self.upper = upper
        self.project = project.resolve()
        self.kept_out: list[str] = []
        self.skipped: list[str] = []

    # -- helpers --------------------------------------------------------------

    def protected(self, rel: str) -> bool:
        return any(part in PROTECTED for part in Path(rel).parts)

    def target_dir_ok(self, rel_dir: str) -> bool:
        """The folder we're about to write into is a real folder inside the
        project, reached without following any symlink."""
        cur = self.project
        for part in Path(rel_dir).parts:
            cur = cur / part
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                return True  # will be created by us, as a real folder
            if not stat.S_ISDIR(st.st_mode):  # symlink or file in the way
                return False
        return True

    def remove(self, rel: str) -> None:
        """Delete a path in the project, but never anything protected inside it."""
        target = self.project / rel
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(st.st_mode):
            os.unlink(target)
            return
        keep = False
        for name in os.listdir(target):
            child = f"{rel}/{name}"
            if self.protected(child):
                keep = True
                self.kept_out.append(child + " (not deleted)")
                continue
            self.remove(child)
        if not keep:
            try:
                os.rmdir(target)
            except OSError:
                pass

    # -- the walk ----------------------------------------------------------------

    def apply(self) -> None:
        self._dir("")

    def _dir(self, rel: str) -> None:
        src_dir = self.upper / rel if rel else self.upper
        try:
            names = sorted(os.listdir(src_dir))
        except OSError:
            return
        if rel and is_opaque(str(src_dir)):
            # the folder was replaced: drop what the upper layer doesn't have
            dst = self.project / rel
            if os.path.isdir(dst) and not os.path.islink(dst):
                for name in os.listdir(dst):
                    if name not in names:
                        self.remove(f"{rel}/{name}")
        for name in names:
            child = f"{rel}/{name}" if rel else name
            if self.protected(child):
                self.kept_out.append(child)
                continue
            try:
                self._entry(src_dir / name, rel, child)
            except OSError as exc:  # e.g. a read-only folder of yours: skip it, go on
                self.skipped.append(f"{child} ({exc.strerror})")

    def _entry(self, src: Path, rel: str, child: str) -> None:
        st = os.lstat(src)
        if is_whiteout(st):
            if self.target_dir_ok(rel):
                self.remove(child)
        elif stat.S_ISDIR(st.st_mode):
            if not self.target_dir_ok(rel):
                self.skipped.append(child)
                return
            dst = self.project / child
            if os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst)):
                os.unlink(dst)  # a folder replaced a file or a symlink (never followed)
            if not os.path.lexists(dst):
                os.mkdir(dst, (stat.S_IMODE(st.st_mode) & 0o777) | 0o700)
            self._dir(child)
        elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            if not self.target_dir_ok(rel):
                self.skipped.append(child)
                return
            self._place(src, child, st)
        else:
            self.skipped.append(child)  # fifos, devices, sockets: never copied

    def _place(self, src: Path, rel: str, st: os.stat_result) -> None:
        dst = self.project / rel
        parent = dst.parent
        if os.path.isdir(dst) and not os.path.islink(dst):
            self.remove(rel)  # a file replaced a folder
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".twinloop-tmp-")
        os.close(fd)
        try:
            if stat.S_ISLNK(st.st_mode):
                os.unlink(tmp)
                os.symlink(os.readlink(src), tmp)
            else:
                with open(src, "rb") as fin, open(tmp, "wb") as fout:
                    while chunk := fin.read(1 << 20):
                        fout.write(chunk)
                os.chmod(tmp, stat.S_IMODE(st.st_mode) & 0o777)  # no setuid/setgid/sticky
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(tmp, dst)  # replaces a symlink itself, never its target
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def run(spec: dict) -> int:
    project = Path(spec["project"])
    reason = unusable_reason(project, Path(spec["home"]))
    if reason:
        say(f"not run: {reason}")
        return 126
    state = Path(spec["state"])
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    box = Path(tempfile.mkdtemp(dir=state, prefix="run-"))
    upper, work = box / "upper", box / "work"
    upper.mkdir()
    work.mkdir()
    proc = None
    stopped = False

    def stop(signum, frame):  # killed / timed out / Ctrl+C: copy nothing
        nonlocal stopped
        stopped = True
        if proc is not None and proc.poll() is None:
            proc.kill()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    try:
        argv = bwrap_args(project, upper, work, read=spec["read"], env=spec["env"],
                          home=Path(spec["home"]), bwrap=spec["bwrap"])
        argv += ["--", "/bin/bash", "-c", spec["command"]]
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, env={})
        rc = proc.wait()
        if stopped:
            say("stopped before it finished: none of its changes were kept")
            return 143
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)  # don't leave a half-applied copy
        cb = CopyBack(upper, project)
        cb.apply()
        if cb.kept_out:
            shown = ", ".join(sorted(set(cb.kept_out))[:8])
            say(f"kept out of the project (protected): {shown}")
        if cb.skipped:
            say(f"not copied back (unsafe target): {', '.join(sorted(set(cb.skipped))[:8])}")
        return rc
    finally:
        remove_tree(box)


def main() -> None:
    try:
        spec = json.loads(base64.urlsafe_b64decode(sys.argv[1]))
    except (IndexError, ValueError) as exc:
        say(f"bad arguments: {exc}")
        sys.exit(2)
    sys.exit(run(spec))


if __name__ == "__main__":
    main()
