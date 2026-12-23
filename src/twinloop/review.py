"""Which changed lines are worth your eyes before code runs outside the sandbox.

Nobody reads a diff of 500 lines in an approval box, so this picks the lines
that could do harm: the network, other programs, your home folder, hidden
text. It works by pattern, on the text of the diff, and never asks a model:
the agent must not be able to talk a line off the list.

It is a reading aid, NOT a safety check. Code can be written to avoid every
pattern here, so nothing may ever be allowed, or shown as less risky, because
this found nothing.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

LONG_LINE = 400
MAX_SCANNED = 5_000  # characters of one line; a longer one is listed for its length anyway


@dataclass(frozen=True)
class Check:
    path: str
    line: int  # in the file as it is now; 0: the whole file
    why: str
    text: str = ""  # raw: clean it before printing


# Most telling first. One line is listed once, for the first that fits.
_WORDS: list[tuple[str, str]] = [
    ("downloads something and runs it", r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:\S*/)?(?:ba|z|da)?sh\b"
                                        r"|\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:python|perl|ruby|node)"),
    ("builds code or names at run time", r"\b(?:eval|exec|execfile|compile|__import__|import_module)\s*\((?<!re\.compile\()"
                                         r"|\bnew\s+Function\s*\(|\b(?:marshal|pickle|dill)\.loads?\b|\bcodecs\.decode\b"
                                         r"|\b(?:b64|b32|b16|b85|a85)decode\b|\bbase64\s+(?:-d|--decode|-D)\b|\bxxd\s+-r\b"
                                         r"|\batob\s*\(|\bfromCharCode\b|\bfromhex\b|(?:^|[;&|]\s*)eval\s"
                                         r"|(?:\\x[0-9a-fA-F]{2}){6}|\bgetattr\s*\(\s*(?:os|sys|builtins|__builtins__)\b"
                                         r"|__builtins__|__subclasses__"),
    ("touches logins, keys or start-up files", r"\.ssh\b|\.aws\b|\.gnupg\b|\.netrc\b|\.npmrc\b|\.pypirc\b|\.kube\b|\.docker/config"
                                               r"|\.git-credentials|\bid_(?:rsa|ed25519|ecdsa)\b|\bauthorized_keys\b|\bkeyring\b"
                                               r"|\bsecret-tool\b|\.credentials\b|\bcredentials\.json\b|\.mozilla\b|google-chrome"
                                               r"|\.(?:bashrc|bash_profile|zshrc|zprofile|profile)\b|\bcrontab\b|\bsystemctl\b"
                                               r"|/etc/(?:passwd|shadow|sudoers|cron)|\bautostart\b|(?:API|AUTH|ACCESS|SECRET)_?(?:KEY|TOKEN)\b"),
    ("uses the network", r"\b(?:requests|httpx|aiohttp|urllib3?|smtplib|ftplib|telnetlib|paramiko|websockets?|socketserver)\b"
                         r"|\bhttp\.client\b|\bsocket\.\w|\bimport\s+socket\b|\bopen_connection\b|\bcreate_connection\b"
                         r"|\bfetch\s*\(|\bXMLHttpRequest\b|\baxios\b|\bnet/http\b|\breqwest\b|\bTcpStream\b|\bUdpSocket\b"
                         r"|require\(\s*['\"](?:node:)?(?:https?|net|dgram|dns|tls)['\"]|from\s+['\"](?:node:)?(?:https?|net|dgram|dns|tls)['\"]"
                         r"|(?:^|[\s'\"`(;&|])(?:curl|wget|ssh|scp|sftp|ncat?|netcat|telnet|socat|rsync)[\s'\"]|/dev/(?:tcp|udp)/"),
    ("runs by itself on install", r"['\"](?:pre|post)?(?:install|prepare|prepack|publish)['\"]\s*:|\bcmdclass\b|\bbuild-backend\b"
                                  r"|\bbackend-path\b"),
    ("uses your home folder or environment", r"(?<![\w.])~/|\bexpanduser\b|\bPath\.home\b|\$\{?HOME\b|\bhomedir\s*\(|/home/|/root/"
                                             r"|\bos\.environ\b(?!\s*\[?\.?setdefault)|\bos\.getenv\b|\bprocess\.env\b|\bgetpwuid\b"),
    ("starts another program", r"\bsubprocess\b|\bos\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork)\b|\bPopen\b"
                               r"|\bcreate_subprocess_\w+|\bpty\.\w|\bchild_process\b|\b(?:exec|spawn|execFile)(?:Sync)?\s*\("
                               r"|\bexec\.Command\b|\bCommand::new\b|\bgetRuntime\b|\bctypes\b|\bdlopen\b|\bsudo\b|\b(?:ba|z)?sh\s+-c\b"),
    ("deletes files or changes who may use them", r"\brmtree\b|\bos\.(?:remove|unlink|rmdir|chmod|chown)\b|\.unlink\s*\(|\brm\s+-\w*[rf]"
                                                  r"|\brimraf\b|\brmSync\b|\bunlinkSync\b|\bchmod\b|\bshred\b"),
]
PATTERNS = [(why, re.compile(pattern)) for why, pattern in _WORDS]
HIDDEN = "hides text"
LONG = f"is a very long line (over {LONG_LINE} characters)"
UNSEEN = "can't be shown"
ORDER = [HIDDEN, *[why for why, _ in _WORDS], LONG, UNSEEN]

# Text pushed out of sight by spaces, and words that mix look-alike alphabets.
_FAR_AWAY = re.compile(r"\S[ \t]{40}[ \t]*\S")
_ALIKE = re.compile(r"[A-Za-z][\u0370-\u03ff\u0400-\u052f]|[\u0370-\u03ff\u0400-\u052f][A-Za-z]")
_HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _why(text: str) -> str | None:
    from twinloop.render import has_control

    part = text[:MAX_SCANNED]
    if has_control(text) or _FAR_AWAY.search(part) or _ALIKE.search(part):
        return HIDDEN
    for why, pattern in PATTERNS:
        if pattern.search(part):
            return why
    return LONG if len(text) > LONG_LINE else None


def line_numbers(lines: list[str]) -> list[int | None]:
    """For each line of one file's diff: its number in the file as it is now,
    if the change added it."""
    out: list[int | None] = []
    at = 0
    for i, line in enumerate(lines):
        added = i > 1 and line.startswith("+")
        out.append(at if added else None)
        if i > 1 and (m := _HUNK.match(line)):
            at = int(m.group(1))
        elif added or (i > 1 and line.startswith(" ")):
            at += 1
    return out


def worth_checking(diff: list[tuple[str, list[str]]]) -> list[Check]:
    """The added lines to look at, most telling first. `diff` is what
    undo.session_diff() and undo.task_diff() return."""
    found: list[Check] = []
    for path, lines in diff:
        if not lines or not lines[0].startswith("--- "):  # "(binary file changed)" ...
            if lines and lines[0] not in ("(new empty file)", "(deleted)", "(only line endings changed)"):
                found.append(Check(path, 0, UNSEEN, lines[0].strip("()")))
            continue
        for line, number in zip(lines, line_numbers(lines), strict=True):
            if number is not None and (why := _why(line[1:])):
                found.append(Check(path, number, why, line[1:]))
    return sorted(found, key=lambda c: ORDER.index(c.why))


def pick(checks: list[Check], n: int) -> list[Check]:
    """The `n` to show when there's no room for all: every kind gets a turn,
    so many harmless lines of one kind can't crowd out the only one of another."""
    turn: Counter[str] = Counter()
    keyed = []
    for c in checks:
        keyed.append((turn[c.why], ORDER.index(c.why), c))
        turn[c.why] += 1
    best = [c for *_, c in sorted(keyed, key=lambda k: k[:2])[:n]]
    return [c for c in checks if c in best][:n]


def count_kinds(checks: list[Check]) -> str:
    """'3 × uses the network, 1 × hides text'."""
    kinds = Counter(c.why for c in checks)
    return ", ".join(f"{kinds[why]} × {why}" for why in ORDER if kinds[why])
