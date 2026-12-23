"""Find the words of a shell command that are plain text to the program: a
grep pattern, a sed script or an awk program. They often look like paths,
variables or redirections ('/^def/,/^$/p') without being any of those.

`mask(cmd)` replaces such words with TEXT, so risk.py only judges the rest.
A word is masked only when we are sure:
- bash passes it on exactly as written (no expansion),
- every option before and after it is one we know, so it can't be a file,
- sed and awk programs can't read, write or run anything by themselves.
Anything else stays as it is, and is judged as before.
"""

from __future__ import annotations

import re

from twinloop.shellscan import SEPARATORS, scan

PLACEHOLDER = "TEXT"
Word = tuple[int, int, "str | None"]  # start, end, value (None: bash would expand it)


def words(text: str) -> list[Word] | None:
    """The words of one simple command as bash would pass them on, or None if
    it can't be read. Redirection operators are words of their own."""
    out: list[Word] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        if text[i] in "<>":
            out.append((i, i + 1, text[i]))
            i += 1
            continue
        start, value, dynamic = i, [], False
        while i < n and not text[i].isspace() and text[i] not in "<>":
            c = text[i]
            if c in "();&|":
                return None
            if c == "'":
                end = text.find("'", i + 1)
                if end < 0:
                    return None
                value.append(text[i + 1:end])
                i = end + 1
            elif c == '"':
                i += 1
                while i < n and text[i] != '"':
                    if text[i] == "\\" and i + 1 < n:
                        value.append(text[i + 1] if text[i + 1] in '$`"\\' else text[i:i + 2])
                        i += 2
                        continue
                    if text[i] == "`" or (text[i] == "$" and re.match(r"[\w{(\[@*#?$!'-]", text[i + 1:i + 2])):
                        dynamic = True
                    value.append(text[i])
                    i += 1
                if i >= n:
                    return None
                i += 1
            elif c == "\\":
                if i + 1 >= n:
                    return None
                value.append(text[i + 1])
                i += 2
            else:
                if c in "$`{}*?[]~":
                    dynamic = True
                value.append(c)
                i += 1
        out.append((start, i, None if dynamic else "".join(value)))
    return out


# -- sed ---------------------------------------------------------------------------

_END = re.compile(r"[ \t]*(?:[;\n]|(?=\})|$)")
_NUMBER_ADDRESS = re.compile(r"\d+(?:~\d+)?|\$")
_SECOND_ADDRESS = re.compile(r"[+~]\d+")


def _delimited(s: str, i: int, delim: str, regex: bool) -> int | None:
    """Index just after the next unescaped `delim`. sed versions disagree on
    a delimiter inside [...], so a pattern with one is refused."""
    d = re.escape(delim)
    m = re.compile(rf"(?:\\[\s\S]|[^\\\n{d}])*{d}").match(s, i)
    if m is None:
        return None
    if regex:
        aware = re.compile(rf"(?:\\[\s\S]|\[\^?\]?(?:\[:\w+:\]|[^\]\n])*\]|[^\\\n\[{d}])*{d}").match(s, i)
        if aware is None or aware.end() != m.end():
            return None
    return m.end()


def _delimiter(s: str, i: int) -> str | None:
    c = s[i:i + 1]
    return c if c and c in "/|#,:@!%+~_;=" else None


def _address(s: str, i: int, second: bool = False) -> int | None:
    """Index after an address at i (i itself if there is none)."""
    if m := _NUMBER_ADDRESS.match(s, i) or (_SECOND_ADDRESS.match(s, i) if second else None):
        return m.end()
    if s[i:i + 1] == "\\":
        i += 1
        delim = _delimiter(s, i)
    elif s[i:i + 1] == "/":
        delim = "/"
    else:
        return i
    end = _delimited(s, i + 1, delim, True) if delim else None
    while end is not None and s[end:end + 1] in ("I", "M"):
        end += 1
    return end


def _blank(s: str, i: int) -> int:
    while s[i:i + 1] in (" ", "\t"):
        i += 1
    return i


def sed_is_text_only(s: str) -> bool:
    """True if this whole sed script only edits the text passing through:
    none of r, R, w, W, e, s///e or s///w, and nothing we can't read."""
    i, n = 0, len(s)
    while True:
        while i < n and s[i] in " \t\n;}":
            i += 1
        if i >= n:
            return True
        end = _address(s, i)
        if end is None:
            return False
        if end > i:
            i = _blank(s, end)
            if s[i:i + 1] == ",":
                start = _blank(s, i + 1)
                end = _address(s, start, second=True)
                if end is None or end == start:
                    return False
                i = _blank(s, end)
        while s[i:i + 1] == "!":
            i = _blank(s, i + 1)
        c = s[i:i + 1]
        i += 1
        if c == "{":
            continue
        if c in ("s", "y"):
            delim = _delimiter(s, i)
            mid = _delimited(s, i + 1, delim, c == "s") if delim else None
            stop = _delimited(s, mid, delim, False) if delim and mid is not None else None
            if stop is None:
                return False
            i = stop
            while c == "s" and i < n and s[i] in "gpiImM0123456789":
                i += 1
        elif c in ("a", "i", "c") and c:
            # The text runs to the end of the script. Several lines, or a text
            # continued in the next -e, are read differently by sed versions.
            return "\n" not in s and not s.endswith("\\") and bool(s[i:].strip())
        elif c in ("b", "t", "T", ":") and c:
            m = re.compile(r"[ \t]*\w*").match(s, i)
            i = m.end() if m else i
        elif c in ("q", "Q", "l") and c:
            m = re.compile(r"[ \t]*\d*").match(s, i)
            i = m.end() if m else i
        elif not c or c not in "=dDgGhHnNpPxz":
            return False
        done = _END.match(s, i)
        if done is None:
            return False
        i = done.end()


def _sed(args: list[Word]) -> list[Word]:
    scripts: list[Word] = []
    operands: list[Word] = []
    it = iter(args)
    for w in it:
        v = w[2]
        if v is None or not v.startswith("-") or v == "-":
            operands.append(w)
        elif re.fullmatch(r"-[nErsuz]*e", v):
            script = next(it, None)
            if script is None:
                return []
            scripts.append(script)
        elif not (re.fullmatch(r"-[nErsuz]+|-[nErsuz]*i[\w.]*", v) or v in (
                "--quiet", "--silent", "--regexp-extended", "--in-place", "--null-data", "--separate", "--posix")):
            return []  # -f, --expression=, or something we don't know
    scripts = scripts or operands[:1]
    return scripts if all(w[2] is not None and sed_is_text_only(w[2]) for w in scripts) else []


# -- grep and awk ------------------------------------------------------------------

_GREP_FLAGS = {
    "grep": r"-[EFGPHhIacilLnoqrRsvwxz]+", "egrep": r"-[HhIacilLnoqrRsvwxz]+", "fgrep": r"-[HhIacilLnoqrRsvwxz]+",
    "rg": r"-[FHIPSUNacilnoqsvwx]+",
}
_GREP_LONG = re.compile(r"--(?:include|exclude|exclude-dir|color|colour)=.*|--(?:line-number|ignore-case|count|"
                        r"files-with-matches|only-matching|no-heading|hidden|recursive|word-regexp|no-filename)")


def _grep(prog: str, args: list[Word]) -> list[Word]:
    patterns: list[Word] = []
    operands: list[Word] = []
    it = iter(args)
    for w in it:
        v = w[2]
        if v is None or not v.startswith("-") or v == "-":
            operands.append(w)
        elif v == "-e" or v in ("-A", "-B", "-C", "-m"):
            value = next(it, None)
            if value is None or value[2] is None or (v != "-e" and not value[2].isdigit()):
                return []
            if v == "-e":
                patterns.append(value)
        elif not (re.fullmatch(_GREP_FLAGS[prog], v) or re.fullmatch(r"-[ABCm]\d+", v) or _GREP_LONG.fullmatch(v)):
            return []  # -f FILE, --files, --pre ... : the first word may not be a pattern
    patterns = patterns or operands[:1]
    return patterns if all(w[2] is not None for w in patterns) else []


# What lets an awk program reach files or commands by itself.
_AWK_REACHES_OUT = re.compile(r"getline|system|[|<>@\\]|ARGV|ARGC|ENVIRON|PROCINFO")


def _awk(args: list[Word]) -> list[Word]:
    i = 0
    while i < len(args) and (args[i][2] or "").startswith("-"):
        v = args[i][2] or ""
        if v == "-F":
            i += 1
        elif not re.fullmatch(r"-F.{1,3}", v):
            return []
        i += 1
    if i >= len(args) or args[i][2] is None or _AWK_REACHES_OUT.search(args[i][2] or ""):
        return []
    return [args[i]]


# -- the whole command -------------------------------------------------------------

def _text_words(piece: str) -> list[Word]:
    ws = words(piece)
    if not ws or ws[0][2] is None:
        return []
    for start, _, value in ws:
        # An expansion could turn into an option and change what the others mean.
        if value is None and not re.match(r"[\w./]", piece[start]):
            return []
    prog, args = ws[0][2], ws[1:]
    if prog in ("sed", "gsed"):
        return _sed(args)
    if prog in _GREP_FLAGS:
        return _grep(prog, args)
    if prog in ("awk", "gawk", "mawk"):
        return _awk(args)
    return []


def mask(cmd: str) -> str:
    """`cmd` with every word that is certainly plain text replaced by TEXT."""
    if "\n" in cmd or "\r" in cmd:
        return cmd  # comments and here-documents: not worth guessing
    pieces, nesting = scan(cmd)
    if nesting:
        return cmd
    out: list[str] = []
    pos = 0
    for piece in pieces:
        at = cmd.find(piece, pos)
        if at < 0 or SEPARATORS.sub("", cmd[pos:at]).strip():
            return cmd  # not where it should be: don't guess
        out.append(cmd[pos:at])
        last = 0
        for start, end, _ in sorted(_text_words(piece), key=lambda w: w[0]):
            out += [piece[last:start], PLACEHOLDER]
            last = end
        out.append(piece[last:])
        pos = at + len(piece)
    return "".join(out) + cmd[pos:]
