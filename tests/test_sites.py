"""Web sites trusted for good: what can be trusted, which addresses still ask,
and adding one from the prompt."""

import asyncio
import io
import json

import pytest

from twinloop import sites
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.policy import Verdict, decide
from twinloop.rules import Rules, parse_rules
from twinloop.ui import Repl

HOST = "docs.example.org"
PAGE = f"https://{HOST}/guide/getting-started.html"


@pytest.mark.parametrize("query", ["python asyncio cancel task", "TypeError: 'NoneType' object is not subscriptable", "rust 1.89 release notes", "กำหนดการ python 3.15"])
def test_for_the_session_covers_ordinary_searches(project, query):
    d = decide("WebSearch", {"query": query}, project, Rules())
    assert d.verdict is Verdict.ASK and d.remember == "WebSearch"


@pytest.mark.parametrize("inp", [{"query": "x " * 101}, {"query": "what is 9f8a7b6c5d4e3f2a1b0c9d8e"}, {"query": "a\nb"}, {"query": "a\x1b[2Kb"},
                                 {"query": "x", "allowed_domains": ["c2VjcmV0IGtleSBpcyA0Mg12.example.com"]}, {"query": "error in {project}/a.py"}])
def test_a_search_that_could_carry_data_out_asks_each_time(project, inp):
    from twinloop.risk import assess

    inp = {**inp, "query": inp["query"].replace("{project}", str(project))}
    d = decide("WebSearch", inp, project, Rules())
    assert d.verdict is Verdict.ASK and d.remember is None and "carry data out" in d.reason
    assert any("could carry something out" in n for n in assess("WebSearch", inp, project).notes)


async def test_allowing_searches_for_the_session_doesnt_cover_those(project):
    gate = PermissionGate(project, rules=parse_rules({}, "t"))
    asked = []

    async def emit(ev):
        asked.append(ev.can_remember)
        ev.approve(remember=True)

    for n, query in enumerate(["python docs", "more python docs", "9f8a7b6c5d4e3f2a1b0c9d8e", "9f8a7b6c5d4e3f2a1b0c9d8e"]):
        await gate.check(str(n), "WebSearch", {"query": query}, emit)
    assert asked == [True, False, False]


@pytest.mark.parametrize("host", [HOST, "requests.readthedocs.io", "flask.palletsprojects.com", "go.dev"])
def test_ordinary_sites_can_be_trusted(host):
    assert sites.why_not(host) is None and sites.add(host) == (host,) and sites.load() == (host,)
    assert sites.remove(host) == () and sites.load() == ()


@pytest.mark.parametrize("host", [
    "github.com", "raw.githubusercontent.com", "someone.github.io", "old.reddit.com", "gist.github.com", "pypi.org",
    "x.s3.amazonaws.com", "abc.ngrok-free.app", "docs.google.com", "webhook.site", "en.wikipedia.org", "a.b.vercel.app",
    "localhost", "127.0.0.1", "10.0.0.1", "[::1]", "printer.local", "intranet", "xn--pypi-4ve.org", "docs.example.org.",
    "*.example.org", "*", "", "a b.org", "docs.example.org/x", "docs.example.org:8443", "döcs.org", "EXAMPLE.org\n",
])
def test_these_can_never_be_trusted_for_good(host):
    assert sites.why_not(host)
    with pytest.raises(ValueError):
        sites.add(host if host.strip().lower() != "example.org" else "github.com")
    assert sites.load() == ()


def test_a_tampered_or_broken_list_trusts_nothing_new():
    p = sites.store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([HOST, "github.com", "*", 3, None]))
    assert sites.load() == (HOST,)
    for bad in ("{", '"docs.example.org"', "{}", "\x00"):
        p.write_text(bad)
        assert sites.load() == ()


def verdict(url, root, trusted=(HOST,), **kw):
    return decide("WebFetch", {"url": url}, root, Rules(sites=trusted, **kw)).verdict


def test_trusted_pages_do_not_ask_and_settings_still_count(project):
    assert verdict(PAGE, project) is Verdict.ALLOW
    assert verdict(f"https://{HOST}/", project) is Verdict.ALLOW and verdict(f"{PAGE}#install", project) is Verdict.ALLOW
    assert verdict(PAGE, project, web="ask") is Verdict.ASK and verdict(PAGE, project, web="deny") is Verdict.DENY
    r = parse_rules({"ask": [f"WebFetch({HOST})"]}, "t")
    assert Rules(sites=(HOST,)).merged(r).sites == (HOST,)
    assert decide("WebFetch", {"url": PAGE}, project, Rules(sites=(HOST,)).merged(r)).verdict is Verdict.ASK
    assert verdict("https://github.com/x", project, trusted=("github.com",)) is Verdict.ASK  # whoever put it there


@pytest.mark.parametrize("url", [
    f"https://{HOST}/?q=code", f"https://{HOST}/a?", f"https://{HOST}/" + "a/" * 150, f"https://{HOST}/{'ab' * 30}",
    f"https://{HOST}/4f9d2c8b7a6e5f4d3c2b1a09", f"https://{HOST}/x/c2VjcmV0IGtleSBmcm9tIC5lbnY1", f"https://{HOST}/a%20b%0Ac",
    f"https://{HOST}/a#4f9d2c8b7a6e5f4d3c2b1a09", f"https://{HOST}/a#k=v&s=x", f"https://{HOST}/a;b=secret", f"https://{HOST}:8443/a", f"http://{HOST}/a", f"https://me@{HOST}/a", f"https://x.{HOST}/a",
    f"https://{HOST}.evil.com/a", f"https://evil.com/{HOST}", f"https://evil.com\\@{HOST}/", f"https://{HOST}/a\n", f"https://{HOST}/é",
])
def test_addresses_that_could_carry_data_or_go_elsewhere_ask(project, url):
    assert verdict(url, project) is Verdict.ASK


async def _chat(project, log, answers, script, rules=None):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=rules or Rules())
    feed = iter(answers)

    async def read():
        return next(feed, None)

    eng = FakeEngine(g, script)
    await Repl(eng, log, PlainInput(read, out), out, gate=g).loop()
    return eng, g, out.getvalue()


def fetch(url):
    return UseTool("WebFetch", {"url": url, "prompt": "x"})


async def test_trusting_from_the_prompt_lasts(project, log):
    script = [fetch(PAGE), fetch(f"https://{HOST}/other"), fetch(f"https://{HOST}/?leak=1")]
    eng, g, out = await _chat(project, log, ["go", "t", "n"], script)
    assert f"t always trust {HOST}" in out and out.count("needs approval") == 2 and "could carry" in out
    assert [s.input["url"] for s in eng.executed] == [PAGE, f"https://{HOST}/other"]
    assert sites.here(project) == (HOST,) and sites.load() == ()                 # in this project, not everywhere
    assert (project / ".twinloop.local.toml").read_text() == f'[doors]\nsites = ["{HOST}"]\n' and "it's a line in .twinloop.local.toml now" in out
    from twinloop import projectfile

    assert [(w.kind, w.what, a.yes, a.file) for w, a in projectfile.answered(project)] == [("site", HOST, True, ".twinloop.local.toml")]


async def test_the_line_goes_into_your_file_and_your_comments_stay(project, log):
    (project / ".twinloop.local.toml").write_text('# mine\n[doors]\nsites = ["a.example.org"]  # the first\ntools = ["rg"]\n')
    await _chat(project, log, ["go", "t"], [fetch(PAGE)])
    assert (project / ".twinloop.local.toml").read_text() == f'# mine\n[doors]\nsites = ["a.example.org", "{HOST}"]  # the first\ntools = ["rg"]\n'


async def test_a_file_that_cant_be_read_is_left_alone_and_the_site_is_still_trusted(project, log):
    (project / ".twinloop.local.toml").write_text("[doors\n")
    eng, g, out = await _chat(project, log, ["go", "t"], [fetch(PAGE)])
    assert "couldn't be written into .twinloop.local.toml" in out and (project / ".twinloop.local.toml").read_text() == "[doors\n"
    assert len(eng.executed) == 1 and sites.here(project) == (HOST,)


async def test_not_offered_where_strangers_post(project, log):
    eng, g, out = await _chat(project, log, ["go", "t", "n"], [fetch("https://github.com/a/b")])
    assert "always trust" not in out and "strangers" in out and not eng.executed and sites.load() == ()
    eng, g, out = await _chat(project, log, ["go", "n"], [fetch(PAGE)], Rules(web="ask"))
    assert "always trust" not in out
    eng, g, out = await _chat(project, log, ["go", "t", "n"], [UseTool("WebSearch", {"query": "x"})])
    assert "always trust" not in out and not eng.executed


async def test_if_the_list_cannot_be_saved_it_is_allowed_once(project, log, monkeypatch):
    def broken(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(sites, "set_here", broken)
    eng, g, out = await _chat(project, log, ["go", "t"], [fetch(PAGE)])
    assert "allowed once" in out and len(eng.executed) == 1 and g.rules.sites == ()


async def test_waiting_fetches_of_that_site_are_answered_but_not_leaky_ones(project):
    g = PermissionGate(project, rules=Rules())
    seen = []

    async def emit(ev):
        seen.append(ev)

    urls = [PAGE, f"https://{HOST}/b", f"https://{HOST}/?x=1"]
    tasks = [asyncio.create_task(g.check(f"t{i}", "WebFetch", {"url": u}, emit)) for i, u in enumerate(urls)]
    while len(seen) < 3:
        await asyncio.sleep(0.01)
    seen[0].approve_site()
    assert [ev.already_allowed for ev in seen] == [True, True, False]
    seen[2].deny()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [True, True, False]


async def test_sites_command(project, log):
    _, g, out = await _chat(project, log, [":sites", f":sites add {HOST}", ":sites add github.com", ":sites", ":perms",
                                           f":sites remove {HOST}", ":sites remove nope.org", ":sites what"], [])
    assert "none yet" in out and "strangers can post" in out and "trusted sites" in out and "usage" in out
    assert "isn't in your list" in out and g.rules.sites == () and sites.load() == ()
