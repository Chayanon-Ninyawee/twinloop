"""The tools door: programs outside /usr that the box may use, read only.

twinloop adds well-known program folders by itself, by exact place. It does
not judge what is in them: what keeps your computer safe is the box they run
in. What they contain can be read by the agent, so files that look like
secrets, and sockets, are covered. Anything else on your PATH is only listed;
you add it with `:tools add PATH`. Only ui.py, with what you typed, and
projectdoors.py, after your yes at start, change the list; it's kept outside
every project.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from twinloop import projectfile
from twinloop.secretfiles import is_secret_name
from twinloop.wall import TOOLS, Mount

# Folders below your home, one level per *.
FOLDERS = (
    "~/.nvm/versions/node/*", "~/.local/share/fnm/node-versions/*", "~/.volta/tools/image/node/*", "~/.rustup/toolchains/*",
    "~/.local/share/uv/python/*", "~/.pyenv/versions/*", "~/.rbenv/versions/*", "~/.sdkman/candidates/*/*",
    "~/.local/share/mise/installs/*/*", "~/.asdf/installs/*/*", "~/go/pkg/mod", "~/.cargo/registry", "~/.cargo/git",
    "/nix/store",
)
# Homebrew keeps settings and databases in etc/ and var/: not those.
BREW = "/home/linuxbrew/.linuxbrew"
FOLDERS += tuple(f"{BREW}/{d}" for d in ("Cellar", "opt", "bin", "sbin", "lib", "libexec", "include", "share", "etc/ca-certificates"))
OPENSSL = ("openssl.cnf", "cert.pem", "certs")  # of etc/openssl@<version>: not private/, where keys go
# Downloaded code from public registries: names in there that look like
# secrets are other people's test files. Programs also want to write there.
PUBLIC = ("~/go/pkg/mod", "~/.cargo/registry", "~/.cargo/git", "/nix/store")
# Single programs, looked for in these folders.
BINS = ("~/.local/bin", "~/.cargo/bin", "~/.bun/bin", "~/.deno/bin", "~/go/bin", "~/bin", "/usr/local/bin", "/opt/bin")
PROGRAMS = {
    "uv", "uvx", "ruff", "ty", "mypy", "pyright", "pytest", "black", "poetry", "pdm", "hatch", "bun", "bunx", "deno", "node", "npm", "npx", "pnpm",
    "yarn", "tsc", "cargo", "rustc", "rustup", "rustfmt", "cargo-clippy", "clippy-driver", "cargo-fmt", "rust-analyzer", "cargo-nextest", "gopls",
    "golangci-lint", "staticcheck", "just", "task", "rg", "fd", "jq", "yq", "shellcheck", "shfmt", "hyperfine", "zig", "cmake", "ninja", "meson",
}
UV_TOOLS = "~/.local/share/uv/tools"
# Settings a program above needs to start; they hold no secrets.
SETTINGS = ("~/.rustup/settings.toml",)
# Never in the box, and nothing that contains one of these either.
NEVER = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.kube", "~/.docker", "~/.config", "~/.claude", "~/.mozilla", "~/.pki", "~/.password-store",
         "~/.local/state", "~/.local/share/keyrings", "~/.local/share/twinloop", "~/.thunderbird", "~/.var", "~/.cargo/credentials.toml",
         "~/.npmrc", "~/.netrc", "~/.pypirc", "~/.git-credentials", "~/.bash_history", "/etc", "/proc", "/sys", "/dev", "/run", "/var", "/root",
         "/boot", "/tmp")
MAX_LOOKED_AT = 300_000
MAX_COVERED = 200


@dataclass(frozen=True)
class Tool:
    path: str
    yours: bool  # you added it; else twinloop found it


def _full(p: str, home: Path) -> Path:
    return Path(str(home) + p[1:]) if p.startswith("~") else Path(p)


def _private_state() -> list[Path]:
    from twinloop.memory import data_home, state_home

    return [state_home().absolute(), data_home().absolute()]


def why_not(path: Path, home: Path, project: Path) -> str | None:
    """Why this must never be in the box, or None. Looked at as written and
    with links followed."""
    for p in {Path(os.path.normpath(path)), Path(os.path.realpath(path))}:
        if home == p or home.is_relative_to(p):
            return "it's or contains your home folder"
        if p == project or project.is_relative_to(p) or p.is_relative_to(project):
            return "it's the project, or overlaps it"
        for n in [*(_full(n, home) for n in NEVER), *_private_state()]:
            if home.is_relative_to(n):  # a home folder in an unusual place: its own entries still count
                continue
            if p == n or n.is_relative_to(p) or p.is_relative_to(n):
                return f"{n} must stay outside the box"
    return None


def _trusted_place(path: Path) -> bool:
    """Owned by you or the system, not writable by others, and at this very
    place (no links on the way)."""
    try:
        if Path(os.path.realpath(path)) != path:
            return False
        for p in (path, path.parent):
            st = os.stat(p)
            if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o002 and not st.st_mode & stat.S_ISVTX:
                return False
        return True
    except OSError:
        return False


def _spread(pattern: str, home: Path) -> list[Path]:
    """The folders a pattern means now. Links (nvm's `default`) are left out."""
    found = [Path("/") if pattern.startswith("/") else home]
    for part in Path(pattern.removeprefix("~/")).parts:
        if part == "/":
            continue
        if part != "*":
            found = [f / part for f in found]
            continue
        nxt = []
        for f in found:
            try:
                nxt += sorted(Path(e.path) for e in os.scandir(f) if e.is_dir(follow_symlinks=False) and not e.name.startswith("."))
            except OSError:
                continue
        found = nxt[:200]
    return [f for f in found if f.is_dir()]


def _folder(path: Path, home: Path) -> bool:
    return any(path == f for pat in FOLDERS for f in _spread(pat, home))


def _openssl(inside: list[Path], home: Path, project: Path) -> list[Path]:
    """Homebrew's openssl doesn't start without its settings."""
    out = []
    for d in sorted(Path(BREW, "etc").glob("openssl@*")):
        if not re.fullmatch(r"openssl@\d[\d.]*", d.name) or not _trusted_place(d) or why_not(d, home, project):
            continue
        for p in (d / n for n in OPENSSL):
            if p.is_symlink():
                if any(Path(os.path.realpath(p)).is_relative_to(i) for i in inside):
                    out.append(p)
            elif p.exists() and _trusted_place(p):
                out.append(p)
    return out


def found(home: Path, project: Path) -> list[Path]:
    """What twinloop adds by itself."""
    out: list[Path] = []
    for pattern in FOLDERS:
        out += [p for p in _spread(pattern, home) if _trusted_place(p) and why_not(p, home, project) is None]
    out += _openssl(out, home, project)
    tools = _full(UV_TOOLS, home)
    for d in _spread(f"{UV_TOOLS}/*", home):
        if d.name in PROGRAMS and _trusted_place(d):
            out.append(d)
    out += [p for n in SETTINGS if (p := _full(n, home)).is_file() and _trusted_place(p)]
    inside = tuple(out)
    for folder in BINS:
        base = _full(folder, home)
        try:
            names = sorted(set(os.listdir(base)) & PROGRAMS)
        except OSError:
            continue
        for name in names:
            p = base / name
            real = Path(os.path.realpath(p))
            if not os.access(real, os.X_OK) or not real.is_file():
                continue
            if p.is_symlink():  # fine when it leads into something that is in the box, or to its neighbour
                if any(real.is_relative_to(d) for d in inside) or (real.parent == base and real.name in PROGRAMS):
                    out.append(p)
            elif _trusted_place(p) and not base.is_relative_to("/usr") and why_not(p, home, project) is None:
                out.append(p)
    return [p for p in dict.fromkeys(out) if p != tools]


# -- your list ---------------------------------------------------------------------

def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "tools.json"


def _load() -> dict[str, dict[str, list[str]]]:
    """{"everywhere" or a project's path: {"add": [...], "remove": [...]}}"""
    try:
        data = json.loads(_file().read_text())
        return {str(k): {n: [str(x) for x in v.get(n, ())] for n in ("add", "remove")} for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _save(data: dict[str, dict[str, list[str]]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


def add(raw: str, home: Path, project: Path, everywhere: bool = False) -> Path:
    """You add a program or folder. Raises ValueError with the reason if it
    can't be."""
    p = Path(os.path.normpath(Path(_full(raw, home) if raw.startswith("~") else raw)))
    if not p.is_absolute():
        raise ValueError("give the full path, such as ~/tools/bin or /opt/tool")
    if not p.exists():
        raise ValueError(f"{p} doesn't exist")
    if why := why_not(p, home, project):
        raise ValueError(why)
    if not (p.is_dir() or p.is_file()):
        raise ValueError("it's not a file or folder")
    covered(p)  # too much to look through: say so now
    data = _load()
    for key in ("everywhere", str(project)):
        entry = data.setdefault(key, {"add": [], "remove": []})
        entry["remove"] = [x for x in entry["remove"] if x != str(p)]
    entry = data["everywhere" if everywhere else str(project)]
    entry["add"] = sorted({*entry["add"], str(p)})
    _save(data)
    return p


def remove(raw: str, home: Path, project: Path, everywhere: bool = False) -> bool:
    """Take it out, also one twinloop found by itself. False: wasn't there."""
    p = os.path.normpath(_full(raw, home) if raw.startswith("~") else raw)
    was = p in {t.path for t in listed(home, project)}
    data = _load()
    entry = data.setdefault("everywhere" if everywhere else str(project), {"add": [], "remove": []})
    for key in ("everywhere", str(project)) if everywhere else (str(project),):
        if key in data:
            data[key]["add"] = [x for x in data[key]["add"] if x != p]
    if was:
        entry["remove"] = sorted({*entry["remove"], p})
        _save(data)
    return was


def take_back(path: str, project: Path) -> bool:
    """Undo an add() for this project, and nothing else: what you added for
    every project, or twinloop finds by itself, stays."""
    data = _load()
    entry = data.get(str(project), {"add": [], "remove": []})
    if path not in entry["add"]:
        return False
    entry["add"].remove(path)
    _save(data)
    return True


def without(paths: list[str], home: Path, project: Path) -> None:
    """Exactly these, which twinloop would find by itself, stay out of the box
    in this project (`without_tools` in your own file). It only takes out."""
    data = _load()
    entry = data.setdefault(str(project), {"add": [], "remove": []})
    want = sorted({os.path.normpath(_full(p, home) if p.startswith("~") else p) for p in paths} - set(entry["add"]))
    if entry["remove"] != want:
        entry["remove"] = want
        _save(data)


def hidden(home: Path, project: Path) -> list[str]:
    """What you took out here by command, from before it was a line in a file."""
    data = _load()
    empty: dict[str, list[str]] = {"add": [], "remove": []}
    here, every = data.get(str(project), empty), data.get("everywhere", empty)
    return sorted({*here["remove"], *(x for x in every["remove"] if x not in here["add"])})


def listed(home: Path, project: Path) -> list[Tool]:
    """All of them, as they are now. Yours are checked again each time: a
    folder can have become a link to somewhere else."""
    data = _load()
    empty: dict[str, list[str]] = {"add": [], "remove": []}
    here, every = data.get(str(project), empty), data.get("everywhere", empty)
    if projectfile.moved(project):  # your own file for this project says it all now
        every = empty
    gone = {*here["remove"], *(x for x in every["remove"] if x not in here["add"])}
    mine = [x for x in dict.fromkeys([*every["add"], *here["add"]])
            if x not in gone and os.path.exists(x) and why_not(Path(x), home, project) is None]
    auto = [str(p) for p in found(home, project) if str(p) not in gone and str(p) not in mine]
    return [Tool(x, False) for x in auto] + [Tool(x, True) for x in mine]


# -- into the box --------------------------------------------------------------------

@lru_cache(maxsize=256)
def _covered(path: str, _changed: int) -> tuple[str, ...]:
    out: list[str] = []
    seen = 0
    for folder, _dirs, files in os.walk(path):
        for name in files:
            seen += 1
            p = os.path.join(folder, name)
            hide = False
            if is_secret_name(name):
                hide = True
                if name.casefold().endswith((".pem", ".key")):  # mostly public certificates, which programs need
                    try:
                        with open(p, "rb") as f:
                            hide = b"PRIVATE KEY" in f.read(1 << 20)
                    except OSError:
                        hide = True
            try:
                mode = os.lstat(p).st_mode if hide or "." not in name or name.endswith((".sock", ".socket")) else 0
            except OSError:
                continue
            if stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode) or (hide and stat.S_ISREG(mode)):
                out.append(p)
        if seen > MAX_LOOKED_AT or len(out) > MAX_COVERED:
            raise ValueError(f"{path} holds too many files, or too many that look like secrets: add a smaller folder in it")
    return tuple(out)


def covered(path: Path, again: bool = True) -> tuple[str, ...]:
    """Files in there that the box shows as empty: they look like secrets, or
    are sockets, through which one could talk to a program outside. again:
    look through it anew; else only when its top folder changed, which is
    enough for big folders that only a package manager writes to."""
    if not path.is_dir():
        return ()
    if again:
        return _covered.__wrapped__(str(path), 0)
    return _covered(str(path), os.stat(path).st_mtime_ns)


def mounts(home: Path, project: Path, empty: Path) -> tuple[list[Mount], list[str]]:
    """The entries for wall.args(), and notes about what was left out."""
    out: list[Mount] = []
    notes: list[str] = []
    public = {str(_full(p, home)) for p in PUBLIC}
    tools = sorted(listed(home, project), key=lambda t: t.path)  # a folder before what is in it
    for t in tools:
        p = Path(t.path)
        note = "you added it" if t.yours else "found"
        if any(m.how in ("read", "layer") and p != Path(m.dst) and p.is_relative_to(m.dst) for m in out):
            continue
        if p.is_symlink() and not t.yours:
            out.append(Mount("link", os.readlink(p), str(p), TOOLS, note))
            continue
        real = os.path.realpath(p)
        if str(p) in public:
            out.append(Mount("layer", real, str(p), TOOLS, note))
            continue
        try:
            hide = covered(Path(real), again=t.yours)
        except (OSError, ValueError) as exc:
            notes.append(str(exc))
            continue
        out.append(Mount("read", real, str(p), TOOLS, note))
        out += [Mount("read", str(empty), str(p) + x[len(real):], TOOLS, "covered") for x in hide]
    return out, notes


def path_for(mounts: list[Mount], outside: str) -> str:
    """The PATH inside: yours, as far as it leads to something in the box."""
    dirs = [m.dst for m in mounts if m.how in ("read", "layer")]
    single = {str(Path(m.dst).parent) for m in mounts if m.group == TOOLS and not os.path.isdir(m.dst)}
    ok = []
    for e in outside.split(os.pathsep):
        p = os.path.normpath(e) if os.path.isabs(e) else ""
        if p and (p in single or any(p == d or p.startswith(d + "/") for d in dirs)):
            ok.append(p)
    ok += sorted(single)
    for m in mounts:  # found, but not on the PATH twinloop was started with
        if m.group == TOOLS and os.path.isdir(os.path.join(m.src, "bin")) and not re.search(r"/(uv/tools|opt|Cellar|share|lib)(/|$)", m.dst):
            ok.append(m.dst + "/bin")
    return os.pathsep.join(dict.fromkeys([*ok, "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))


def not_in_the_box(mounts: list[Mount], outside: str, project: Path) -> dict[str, list[str]]:
    """Programs on your PATH that the box doesn't have, by folder."""
    dirs = [m.dst for m in mounts if m.how in ("read", "layer", "link")]
    out: dict[str, list[str]] = {}
    for e in dict.fromkeys(outside.split(os.pathsep)):
        if not os.path.isabs(e) or Path(e).is_relative_to(project):
            continue
        try:
            names = [f.name for f in os.scandir(e) if f.is_file() and os.access(f.path, os.X_OK)]
        except OSError:
            continue
        left = sorted(n for n in names if not any(f"{e}/{n}" == d or f"{e}/{n}".startswith(d + "/") for d in dirs))
        if left and not any(os.path.realpath(e) == os.path.realpath(d) for d in dirs) and not os.path.realpath(e).startswith("/usr/"):
            out[e] = left
    return out
