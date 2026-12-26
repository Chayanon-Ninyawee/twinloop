"""Web sites you trust for good (the `t` answer, `[doors] sites` in your settings), on top of the
built-in documentation sites (rules.DOC_SITES).

Fetching a page can go wrong in two ways: the page tells the agent what to
do, or the address itself carries your code to whoever runs the site. So:
- a host is trusted exactly, never its subdomains, and only over https;
- hosts where strangers can post or host pages can't be trusted for good
  (allowing them once or for the session still works);
- an address that could carry data (a query, a long or random-looking part)
  still asks, even on a trusted site.
The lists are files outside every project: one for all projects, and one for
sites a project file asked for and you said yes to, which count only there.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Anyone can write or host pages here (or it forwards anywhere). Subdomains
# count. It can't be complete: the prompt says what trusting means.
STRANGERS_POST = frozenset("""
github.com githubusercontent.com github.io ghcr.io gitlab.com gitlab.io bitbucket.org bitbucket.io codeberg.org
codeberg.page sourceforge.net sourceforge.io sr.ht gitea.com launchpad.net reddit.com redd.it stackoverflow.com
stackexchange.com superuser.com serverfault.com askubuntu.com mathoverflow.net quora.com medium.com dev.to
substack.com wordpress.com blogspot.com blogger.com tumblr.com hashnode.dev hashnode.com ghost.io wixsite.com
weebly.com wikipedia.org wikimedia.org wikibooks.org wiktionary.org fandom.com pypi.org pythonhosted.org npmjs.com
npmjs.org crates.io docs.rs rubygems.org rubydoc.info pkg.go.dev packagist.org nuget.org hub.docker.com quay.io
jsdelivr.net unpkg.com esm.sh pages.dev workers.dev vercel.app now.sh netlify.app netlify.com herokuapp.com web.app
firebaseapp.com glitch.me glitch.com replit.app replit.com repl.co onrender.com fly.dev railway.app surge.sh deno.dev
val.run ngrok.io ngrok.app ngrok-free.app ngrok.dev trycloudflare.com loca.lt amazonaws.com cloudfront.net
azurewebsites.net windows.net azureedge.net appspot.com run.app cloudfunctions.net googleusercontent.com
google.com goo.gl bit.ly t.co tinyurl.com is.gd pastebin.com hastebin.com paste.rs dpaste.com ix.io 0x0.st
transfer.sh x.com twitter.com facebook.com instagram.com threads.net youtube.com youtu.be linkedin.com tiktok.com
discord.com discord.gg slack.com telegram.org t.me ycombinator.com lobste.rs mastodon.social bsky.app notion.site
notion.so gitbook.io hackmd.io codepen.io codesandbox.io stackblitz.com jsfiddle.net observablehq.com huggingface.co
hf.space kaggle.com arxiv.org archive.org archive.is archive.ph sharepoint.com dropbox.com box.com webhook.site
requestbin.com pipedream.net beeceptor.com interact.sh oast.fun oast.pro oast.live oast.site oast.online oast.me
burpcollaborator.net requestcatcher.com readthedocs.build translate.goog web.dev.to nip.io sslip.io
""".split())
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"(?:{_LABEL}\.)+[a-z]{{2,24}}")
_PLAIN_PART = re.compile(r"[A-Za-z0-9._~+@()-]{0,80}")
MAX_PATH = 200


def why_not(host: str) -> str | None:
    """None if this host may be trusted for good, else the reason."""
    if not _HOST.fullmatch(host) or len(host) > 200:
        return "not a plain public host name"
    if any(label.startswith("xn--") for label in host.split(".")):
        return "its name uses letters that can look like others"
    labels = host.split(".")
    if any(".".join(labels[i:]) in STRANGERS_POST for i in range(len(labels) - 1)):
        return "strangers can post pages there"
    if labels[-1] in ("local", "localhost", "internal", "lan", "home", "test", "invalid", "example", "onion"):
        return "not a public host name"
    return None


def host_of(url: str) -> str | None:
    """The host of an ordinary https address on the default port, else None."""
    if not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or (parsed.netloc or "").lower() != (parsed.hostname or ""):
        return None  # another port, user@host ...
    return parsed.hostname or None


def may_carry_data(url: str) -> bool:
    """Could this address smuggle something out? Documentation pages have
    short, readable paths. (A few words can always hide in a path: that's
    why the host has to be one you trust.)"""
    parsed = urlparse(url)
    if parsed.query or "?" in url or parsed.params or len(parsed.path) > MAX_PATH:
        return True
    parts = [*parsed.path.split("/"), parsed.fragment]  # browsers don't send the #part, but not every client is one
    return any(not _PLAIN_PART.fullmatch(part) or _random_looking(part) for part in parts)


def _random_looking(part: str) -> bool:
    """A run of 20+ letters and digits mixed (hex, base64), as in tokens."""
    return any(re.search(r"\d", run) and re.search(r"[A-Za-z]", run) for run in re.findall(r"[A-Za-z0-9]{20,}", part)) \
        or re.search(r"[A-Za-z0-9]{40,}", part) is not None


MAX_SEARCH = 200


def search_may_carry_data(tool_input: dict[str, Any], project: Path) -> str | None:
    """Why this search isn't an ordinary one, or None. It can't find all: a
    few words always fit, and one search can follow another."""
    text = " ".join(str(v) for v in tool_input.values())
    if len(text) > MAX_SEARCH:
        return "it's long"
    if not text.isprintable():
        return "it has hidden characters or several lines"
    if _random_looking(text):
        return "part of it looks like a key or encoded text"
    if str(project) in text or str(Path.home()) in text:
        return "it names a folder of yours"
    return None


def trusted_url(url: str, sites: tuple[str, ...]) -> bool:
    host = host_of(url)
    return host is not None and host in sites and why_not(host) is None and not may_carry_data(url)


# -- the list -----------------------------------------------------------------

def store_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "twinloop" / "trusted_sites.json"


def load(store: Path | None = None) -> tuple[str, ...]:
    """Hosts that no longer qualify are left out; a broken file trusts none."""
    try:
        data = json.loads((store or store_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    return tuple(sorted({h for h in data if isinstance(h, str) and why_not(h) is None})) if isinstance(data, list) else ()


def _save(hosts: set[str], store: Path) -> tuple[str, ...]:
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(hosts), indent=2), encoding="utf-8")
    tmp.replace(store)
    return tuple(sorted(hosts))


def add(host: str, store: Path | None = None) -> tuple[str, ...]:
    host = host.strip().lower()
    if reason := why_not(host):
        raise ValueError(f"{host} can't be trusted for good: {reason}")
    store = store or store_path()
    return _save(set(load(store)) | {host}, store)


def remove(host: str, store: Path | None = None) -> tuple[str, ...]:
    store = store or store_path()
    return _save(set(load(store)) - {host.strip().lower()}, store)


# -- for one project: sites its .twinloop.toml asked for and you said yes to -------

def _here_path() -> Path:
    return store_path().with_name("project_sites.json")


def _load_here() -> dict[str, list[str]]:
    try:
        data = json.loads(_here_path().read_text(encoding="utf-8"))
        return {str(k): [h for h in v if isinstance(h, str)] for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def here(project: Path) -> tuple[str, ...]:
    return tuple(sorted({h for h in _load_here().get(str(project), []) if why_not(h) is None}))


def for_project(project: Path) -> tuple[str, ...]:
    """Every site you trust in this project."""
    from twinloop import projectfile

    # The list for every project is from before sites were lines in a file: `move` in projectdoors.py writes it into this project's.
    return tuple(sorted({*(() if projectfile.moved(project) else load()), *here(project)}))


def set_here(host: str, project: Path, trusted: bool) -> None:
    if trusted and (reason := why_not(host)):
        raise ValueError(f"{host} can't be trusted for good: {reason}")
    data = _load_here()
    hosts = {*here(project)} - {host}
    data[str(project)] = sorted(hosts | {host} if trusted else hosts)
    p = _here_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)
