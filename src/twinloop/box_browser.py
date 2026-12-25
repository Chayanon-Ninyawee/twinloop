"""Runs INSIDE the box, loaded by box_helper.py: drives a headless Chromium
for the agent's Browser tool.

    helper -> run(args) -> DevTools commands over a pipe -> Chromium
                        <- events: console, requests, dialogs, tabs

The box is the wall: it has no network, so the browser reaches only servers
in the box, and it holds no profile or login of yours. The browser is one of
the box's processes and ends with it. What a page says ends up in an answer,
which is text for the model and nothing more (see box_helper.py).

Only the standard library, and nothing from twinloop.
"""

import base64
import collections
import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time

# Fixed places, all in /usr, which is in every box: never a program from PATH.
PROGRAMS = ("/usr/bin/chromium-browser", "/usr/bin/chromium", "/usr/local/bin/chromium-browser", "/usr/local/bin/chromium")

WIDTH, HEIGHT = 1280, 800
MAX_HEIGHT = 5000       # of a picture of the whole page
MAX_IMAGE = 3_500_000   # bytes, as in box_helper.py
MAX_TEXT = 30_000       # characters of one answer
MAX_NAME = 500          # ... of one name or text on the page
MAX_NODES = 50_000      # of the accessibility tree
MAX_KEPT = 200          # console messages and failed requests, each
MAX_MESSAGE = 2000      # characters of one of those
MAX_ANSWER = 64 << 20   # bytes of one DevTools message
START = 20.0            # seconds to start
LOAD = 20.0             # ... for a page to load
STEP = 10.0             # ... for one DevTools command
SETTLE = 2.0            # ... at most, for a page to come to rest after an action
QUIET = 0.15            # ... without a request: at rest
WAIT, MAX_WAIT = 10.0, 30.0  # for a text

FLAGS = (
    "--headless=new", "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check", "--no-proxy-server",
    "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disable-default-apps",
    "--disable-breakpad", "--disable-crash-reporter", "--disable-domain-reliability", "--disable-gpu", "--mute-audio", "--hide-scrollbars",
    "--password-store=basic", "--disk-cache-size=50000000", "--ignore-certificate-errors",  # a dev server's own certificate
    # One process for frames of several local servers, so one session sees all of the page.
    "--disable-site-isolation-trials", "--disable-features=IsolateOrigins,site-per-process,Translate,MediaRouter,OptimizationHints",
    f"--window-size={WIDTH},{HEIGHT}",
)

KEYS = {"enter": ("Enter", 13), "tab": ("Tab", 9), "escape": ("Escape", 27), "esc": ("Escape", 27), "backspace": ("Backspace", 8),
        "delete": ("Delete", 46), "space": (" ", 32), "arrowup": ("ArrowUp", 38), "arrowdown": ("ArrowDown", 40),
        "arrowleft": ("ArrowLeft", 37), "arrowright": ("ArrowRight", 39), "up": ("ArrowUp", 38), "down": ("ArrowDown", 40),
        "left": ("ArrowLeft", 37), "right": ("ArrowRight", 39), "home": ("Home", 36), "end": ("End", 35), "pageup": ("PageUp", 33),
        "pagedown": ("PageDown", 34), **{f"f{n}": (f"F{n}", 111 + n) for n in range(1, 13)}}
MODIFIERS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "shift": 8}

# `this` can be a text node: then its element counts.
ELEMENT = "const el = this.nodeType === 1 ? this : this.parentElement; if (!el || !el.isConnected) return {gone: true};"
HITS = """function(hit) {
  %s
  const up = n => n.parentNode || n.host;
  const name = n => '<' + n.localName + (n.id ? ' id="' + n.id + '"' : '') + (typeof n.className === 'string' && n.className ? ' class="' + n.className + '"' : '') + '>';
  for (let n = hit; n; n = up(n)) {
    if (n === el || n.localName === 'label' && n.control === el) return {ok: true, off: !!el.closest(':disabled') || el.ariaDisabled === 'true'};
  }
  while (hit && hit.nodeType !== 1) hit = up(hit);
  return {ok: false, off: !!el.closest(':disabled'), by: hit ? name(hit) : 'nothing'};
}""" % ELEMENT
READY = """function() {
  %s
  const kind = el.localName === 'input' ? el.type : el.localName;
  if (['button', 'submit', 'reset', 'image', 'checkbox', 'radio'].includes(kind)) return {why: 'it is a ' + kind + ': use click'};
  if (kind === 'select') return {why: 'it is a list: use select'};
  if (kind === 'file') return {kind: 'file'};
  if (el.closest(':disabled')) return {why: 'it is disabled'};
  if (el.readOnly) return {why: 'it is read-only'};
  if (el.localName === 'input' || el.localName === 'textarea') {
    el.focus();
    if (['date', 'time', 'datetime-local', 'month', 'week', 'color', 'range'].includes(kind)) return {kind: 'set'};
    el.select();
    return {kind: 'text', had: el.value.length > 0};
  }
  if (!el.isContentEditable) return {why: 'nothing can be typed into it'};
  el.focus();
  getSelection().selectAllChildren(el);
  return {kind: 'rich', had: el.textContent.length > 0};
}""" % ELEMENT
SET_VALUE = """function(text) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(this, text);
  this.dispatchEvent(new Event('input', {bubbles: true}));
  this.dispatchEvent(new Event('change', {bubbles: true}));
}"""
VALUE = "function() { return {value: String(this.isContentEditable ? this.innerText : this.value ?? '').slice(0, 100000)}; }"
CHOOSE = """function(want) {
  %s
  if (el.localName !== 'select') return {why: 'it is not a <select> list. Open it with click, then click the entry'};
  if (el.closest(':disabled')) return {why: 'it is disabled'};
  const all = [...el.options], label = o => o.label.trim();
  const o = all.find(o => label(o) === want.trim()) || all.find(o => o.value === want);
  if (!o) return {why: 'it has no such entry', has: all.slice(0, 50).map(o => label(o).slice(0, 100))};
  if (o.disabled || o.parentElement.disabled) return {why: 'that entry is disabled'};
  el.focus();
  if (el.multiple) o.selected = true; else el.value = o.value, o.selected = true;
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return {chosen: label(o)};
}""" % ELEMENT
ONLINE = "Object.defineProperty(Navigator.prototype, 'onLine', {get: () => true, configurable: true});"
SCROLL = """function() { %s el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); return {}; }""" % ELEMENT
SEES = """(want => {
  const flat = s => s.replace(/\\s+/g, ' ');
  const text = doc => {
    let s = doc.body ? doc.body.innerText : '';
    for (const f of doc.querySelectorAll('iframe, frame')) { try { if (f.contentDocument) s += '\\n' + text(f.contentDocument); } catch {} }
    return s;
  };
  return flat(text(document)).includes(flat(want).trim());
})(%s)"""


class Problem(Exception):
    """Something the agent should be told."""


class Lost(Exception):
    """The page went away under a command, for example to the next one."""


def find():
    """The browser that is installed, or None."""
    return next((p for p in PROGRAMS if os.access(p, os.X_OK) and os.path.realpath(p).startswith("/usr/")), None)


def flat(text, limit=MAX_NAME):
    """On one line, so that nothing on a page can look like a line of ours."""
    text = " ".join(str(text)[:limit * 4].split())
    return text if len(text) <= limit else f"{text[:limit]} [cut]"


def cut(text, hint):
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]}\n[cut here: {len(text) - MAX_TEXT:,} more characters. {hint}]"


class Tab:
    def __init__(self, session, target):
        self.session, self.target = session, target
        self.loader = None     # which document is there
        self.loaded = False
        self.busy = {}         # requests that run: id -> (method, address)
        self.moved = time.monotonic()  # when a request last began or ended


class Chromium:
    """One browser with an empty profile. Commands wait for their answer;
    a thread reads those and the events."""

    def __init__(self, program):
        # In the helper's own folder if there is one: it's in memory and goes with the box.
        place = "/run/twinloop" if os.access("/run/twinloop", os.W_OK) else None
        self.profile = tempfile.mkdtemp(prefix="browser-", dir=place)
        self.lock = threading.Condition()
        self.sending = threading.Lock()
        self.count = 0
        self.answers = {}      # id -> its answer, or None while it's awaited
        self.tabs = []         # the one in use is the last
        self.console = collections.deque(maxlen=MAX_KEPT)
        self.failed = collections.deque(maxlen=MAX_KEPT)
        self.seen = [0, 0]     # how many of each there were, also those dropped since
        self.news = []         # what else happened: dialogs, tabs, downloads
        self.refs = {}         # "e5" -> (its tab, the document, node)
        self.numbers = {}      # the other way round
        self.dead = False
        self.log = open(os.path.join(self.profile, "log"), "w+b")
        # DevTools reads fd 3 and writes fd 4. Ours are above 10, so bash can put them there without a clash.
        ends = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for pair in (os.pipe(), os.pipe()) for fd in self._closing(pair)]
        theirs_in, self.out, self.inp, theirs_out = ends
        env = {**os.environ, "HOME": self.profile, "XDG_CONFIG_HOME": self.profile, "XDG_DATA_HOME": self.profile, "TMPDIR": self.profile}
        try:
            self.proc = subprocess.Popen(
                ["/bin/bash", "-c", f'exec "$0" "$@" 3<&{theirs_in} 4>&{theirs_out} {theirs_in}<&- {theirs_out}>&-', program, *FLAGS,
                 f"--user-data-dir={self.profile}/profile", "about:blank"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.log, env=env, pass_fds=(theirs_in, theirs_out),
                start_new_session=True)
        except BaseException:
            os.close(self.inp)
            os.close(self.out)
            self.log.close()
            shutil.rmtree(self.profile, ignore_errors=True)
            raise
        finally:
            os.close(theirs_in)
            os.close(theirs_out)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    @staticmethod
    def _closing(pair):
        """These two, closed once they're copied."""
        for fd in pair:
            yield fd
            os.close(fd)

    def begin(self):
        """Every page, also one a page opens, is ours from its first line of code."""
        self.call("Browser.setDownloadBehavior", {"behavior": "deny", "eventsEnabled": True}, seconds=START)
        self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True,
                                           "filter": [{"type": "page"}, {"exclude": True}]}, seconds=START)
        with self.lock:
            if not self.lock.wait_for(lambda: self.tabs or self.dead, START) or self.dead:
                raise Problem("the browser opened no page")

    def close(self):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait()
        with contextlib.suppress(ProcessLookupError, PermissionError):  # the first one is gone; so are its children a moment later
            until = time.monotonic() + 5
            while time.monotonic() < until:
                os.killpg(self.proc.pid, 0)
                time.sleep(0.01)
        self.reader.join(5)
        with self.sending:
            self.dead = True
            os.close(self.out)
        self.log.close()
        shutil.rmtree(self.profile, ignore_errors=True)

    def said(self):
        """Why it didn't start, in its own words."""
        self.log.seek(0, 2)
        self.log.seek(max(0, self.log.tell() - 20_000))
        lines = [x for x in self.log.read().decode("utf-8", "replace").splitlines() if x.strip() and "dbus" not in x]
        return "\n".join(lines[-10:])[-1500:]

    # -- commands -----------------------------------------------------------------

    def send(self, method, params=None, session=None, wanted=False):
        with self.lock:
            self.count += 1
            n = self.count
            if wanted:
                self.answers[n] = None
        msg = {"id": n, "method": method, "params": params or {}, **({"sessionId": session} if session else {})}
        data = json.dumps(msg).encode() + b"\0"
        with self.sending:
            if not self.dead:
                with contextlib.suppress(OSError):
                    while data:
                        data = data[os.write(self.out, data):]
        return n

    def call(self, method, params=None, session=None, seconds=STEP):
        n = self.send(method, params, session, wanted=True)
        try:
            with self.lock:
                done = self.lock.wait_for(lambda: self.answers[n] is not None or self.dead or stopped(), seconds)
                got = self.answers[n]
        finally:
            with self.lock:
                self.answers.pop(n, None)
        if got is None:
            if self.dead:
                raise Problem("the browser ended. Use open to start it again")
            if stopped():
                raise Problem("stopped")
            assert not done
            raise Problem(f"the page didn't answer for {seconds:g} seconds: a script may run without end. Use close, then open")
        if "error" in got:
            raise Lost(str(got["error"].get("message", "")))
        return got.get("result", {})

    # -- events -------------------------------------------------------------------

    def _read(self):
        buf = bytearray()
        try:
            while data := os.read(self.inp, 1 << 16):
                start = len(buf)
                buf += data
                while (end := buf.find(b"\0", start)) >= 0:
                    msg = json.loads(bytes(buf[:end]))
                    del buf[:end + 1]
                    start = 0
                    with self.lock:
                        if "id" in msg:
                            if msg["id"] in self.answers:
                                self.answers[msg["id"]] = msg
                        else:
                            self._event(msg.get("method"), msg.get("params", {}), msg.get("sessionId"))
                        self.lock.notify_all()
                if len(buf) > MAX_ANSWER:
                    break
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        finally:
            os.close(self.inp)
            with self.lock:
                self.dead = True
                self.lock.notify_all()

    def _keep(self, which, text, url=""):
        if url.partition("?")[0].endswith("/favicon.ico"):  # the browser asks for it by itself, and few apps have one
            return
        (self.console, self.failed)[which].append(flat(text, MAX_MESSAGE))
        self.seen[which] += 1

    def _event(self, method, p, session):
        """In the reader's thread, with the lock: it may send, but never wait."""
        if method == "Target.attachedToTarget":
            sid = p["sessionId"]
            if self.tabs:
                self.news.append("The page opened a new tab, which is the one in use now.")
            self.tabs.append(Tab(sid, p["targetInfo"]["targetId"]))
            for what in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
                self.send(what, session=sid)
            # A computer without a network makes navigator.onLine false, and apps stop asking even their local server.
            self.send("Page.addScriptToEvaluateOnNewDocument", {"source": ONLINE, "runImmediately": True}, sid)
            self.send("Emulation.setDeviceMetricsOverride", {"width": WIDTH, "height": HEIGHT, "deviceScaleFactor": 1, "mobile": False}, sid)
            self.send("Runtime.runIfWaitingForDebugger", session=sid)
            return
        if method == "Target.detachedFromTarget":
            if self.tabs and self.tabs[-1].session == p["sessionId"] and len(self.tabs) > 1:
                self.news.append("The tab closed. The one before it is in use again.")
            self.tabs = [t for t in self.tabs if t.session != p["sessionId"]]
            return
        if method == "Browser.downloadWillBegin":
            self.news.append(f"The page started a download, which twinloop stopped: {flat(p.get('suggestedFilename', ''))}")
            return
        tab = next((t for t in self.tabs if t.session == session), None)
        if tab is None:
            return
        if method == "Page.frameNavigated" and not p["frame"].get("parentId"):
            tab.loader, tab.loaded = p["frame"].get("loaderId"), False
            tab.busy = {k: v for k, v in tab.busy.items() if v[2] == tab.loader}
        elif method == "Page.loadEventFired":
            tab.loaded = True
        elif method == "Page.javascriptDialogOpening":
            kind = p.get("type", "dialog")
            self.send("Page.handleJavaScriptDialog", {"accept": True, "promptText": p.get("defaultPrompt", "")}, session)
            if kind != "beforeunload":
                self.news.append(f"The page showed a dialog ({kind}), which was answered with OK: {json.dumps(flat(p.get('message', '')), ensure_ascii=False)}")
        elif method == "Runtime.consoleAPICalled":
            if p.get("type") not in ("clear", "endGroup"):
                self._keep(0, f"{p.get('type')}: {' '.join(self._shown(a) for a in p.get('args', [])[:20])}{self._place(p.get('stackTrace'))}")
        elif method == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails", {})
            what = d.get("exception", {}).get("description") or d.get("exception", {}).get("value") or ""
            self._keep(0, f"error: {d.get('text', '')} {what}{'' if ' at ' in str(what) else self._at(d)}")
        elif method == "Log.entryAdded":
            e = p.get("entry", {})
            self._keep(0, f"{e.get('level')}: {e.get('text')}{' (' + e['url'] + ')' if e.get('url') else ''}", e.get("url") or "")
        elif method == "Network.requestWillBeSent":
            tab.moved = time.monotonic()
            r = p.get("request", {})
            if len(tab.busy) < 1000:
                tab.busy[p["requestId"]] = (r.get("method", ""), flat(r.get("url", "")), p.get("loaderId"))
        elif method == "Network.responseReceived":
            r = p.get("response", {})
            how, url, _ = tab.busy.get(p["requestId"], ("", flat(r.get("url", "")), None))
            if r.get("status", 0) >= 400:
                self._keep(1, f"{how} {url} → HTTP {r['status']} {r.get('statusText', '')}", url)
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            tab.moved = time.monotonic()
            how, url, _ = tab.busy.pop(p["requestId"], ("", "?", None))
            if method == "Network.loadingFailed" and not p.get("canceled"):
                why = p.get("errorText") or "failed"
                self._keep(1, f"{how} {url} → {why}{' · blocked: ' + p['blockedReason'] if p.get('blockedReason') else ''}"
                              f"{' · CORS: ' + p['corsErrorStatus'].get('corsError', '') if p.get('corsErrorStatus') else ''}", url)

    @staticmethod
    def _at(d):
        return f" ({d['url']}:{d.get('lineNumber', 0) + 1})" if d.get("url") else ""

    def _place(self, trace):
        return self._at(trace["callFrames"][0]) if trace and trace.get("callFrames") else ""

    @staticmethod
    def _shown(arg):
        if "value" in arg:
            return arg["value"] if isinstance(arg["value"], str) else json.dumps(arg["value"], ensure_ascii=False)
        if (view := arg.get("preview")) and view.get("properties") and arg.get("subtype") != "error":
            inside = ", ".join(f"{x.get('name')}: {x.get('value', '')}" for x in view["properties"])
            return f"{view.get('description', '')} {{{inside}{', …' if view.get('overflow') else ''}}}"
        return str(arg.get("unserializableValue") or arg.get("description") or arg.get("type", ""))

    # -- the page -----------------------------------------------------------------

    @property
    def tab(self):
        with self.lock:
            if not self.tabs:
                raise Problem("the page closed itself. Use open")
            return self.tabs[-1]

    def page(self, method, params=None, seconds=STEP):
        return self.call(method, params, self.tab.session, seconds)

    def evaluate(self, code):
        got = self.page("Runtime.evaluate", {"expression": code, "returnByValue": True})
        return got.get("result", {}).get("value")

    def on(self, obj, code, *args):
        """Call a function with an object of the page as `this`."""
        got = self.page("Runtime.callFunctionOn", {"objectId": obj, "functionDeclaration": code, "arguments": list(args),
                                                   "returnByValue": True, "userGesture": True})
        if "exceptionDetails" in got:
            raise Problem(f"the page's code failed: {flat(got['exceptionDetails'].get('exception', {}).get('description', ''))}")
        found = got.get("result", {}).get("value") or {}
        if isinstance(found, dict) and found.get("gone"):
            raise Problem("that element isn't on the page any more. Use read to see what is there now")
        return found

    def target(self, name):
        """(its object, its node, what to call it) for a ref from read, or a CSS selector."""
        tab = self.tab
        if name in self.refs:
            owner, loader, node = self.refs[name]
            if owner is tab and loader == tab.loader:
                try:
                    return self.page("DOM.resolveNode", {"backendNodeId": node})["object"]["objectId"], node, name
                except Lost:
                    pass
            raise Problem(f"{name} isn't on the page any more. Use read to see what is there now")
        got = self.page("Runtime.evaluate", {"expression": f"document.querySelectorAll({json.dumps(name)})"})
        if "exceptionDetails" in got:
            raise Problem(f"{name!r} is neither an element that read showed (such as e5) nor a CSS selector")
        every = got["result"]["objectId"]
        n = self.on(every, "function() { return this.length; }")
        if n != 1:
            raise Problem(f"{name!r} matches {n or 'no'} elements" + (": make it match one, or use an element that read showed" if n else ". Use read to see the page"))
        one = self.page("Runtime.callFunctionOn", {"objectId": every, "functionDeclaration": "function() { return this[0]; }"})["result"]["objectId"]
        return one, self.page("DOM.describeNode", {"objectId": one})["node"]["backendNodeId"], name

    def settle(self, seconds=SETTLE):
        """Wait until the page rests: loaded, and no request for a moment."""
        began = time.monotonic()  # what the action sets off takes a moment to show
        until = began + seconds
        with self.lock:
            while (now := time.monotonic()) < until and self.tabs and not self.dead and not stopped():
                tab = self.tabs[-1]
                if tab.loaded and not tab.busy and now - max(tab.moved, began) >= QUIET:
                    return
                self.lock.wait(0.05)

    def news_since(self, seen):
        """Where the page is, and what went wrong since."""
        out = []
        try:
            where = self.evaluate("[document.title, location.href]") or ["", "?"]
            out.append(f"page: {json.dumps(flat(where[0], 200), ensure_ascii=False)} · {flat(where[1])}")
        except (Lost, Problem) as exc:
            out.append(f"page: {exc if isinstance(exc, Problem) else 'on its way to the next one'}")
        with self.lock:
            out += self.news[:10]
            self.news = []
            for which, kept, action in ((1, self.failed, "requests"), (0, self.console, "console")):
                new = min(self.seen[which] - seen[which], len(kept))
                bad = [m for m in list(kept)[len(kept) - new:] if which or m.startswith("error") and "Failed to load resource" not in m]
                out += [f"{'failed request' if which else 'console'}: {flat(m, 300)}" for m in bad[:3]]
                if len(bad) > 3:
                    out.append(f"[{len(bad) - 3} more: use {action}]")
        return out


# -- the actions --------------------------------------------------------------------


def do_open(b, url):
    with b.lock:
        b.console.clear()
        b.failed.clear()
        b.news, b.seen[:] = [], [0, 0]
        blank = not b.tabs
    if blank:
        b.call("Target.createTarget", {"url": "about:blank"})
        with b.lock:
            b.lock.wait_for(lambda: b.tabs or b.dead, STEP)
    tab = b.tab
    before = tab.loader
    got = b.page("Page.navigate", {"url": url}, LOAD)
    if why := got.get("errorText"):
        hint = ""
        if "REFUSED" in why:
            hint = ". No server answers there. Start it in Bash with & (it ends when the box restarts), and give it a moment"
        elif "NAME_NOT_RESOLVED" in why or "DISCONNECTED" in why:
            hint = ". The box has no network: only servers in it can be reached"
        raise Problem(f"{url} couldn't be opened: {why}{hint}")
    new = got.get("loaderId")
    with b.lock:
        done = b.lock.wait_for(lambda: b.dead or stopped() or not new or tab.loaded and tab.loader not in (None, before), LOAD)
    b.settle()
    return f"Opened {url}" + ("" if done else f" (still loading after {LOAD:g} seconds)")


def middle(b, node):
    """Points inside the element, on the screen."""
    quads = b.page("DOM.getContentQuads", {"backendNodeId": node}).get("quads", [])
    size = b.page("Page.getLayoutMetrics")["cssVisualViewport"]
    for q in quads[:10]:
        x, y = sum(q[::2]) / 4, sum(q[1::2]) / 4
        area = abs(sum(q[i] * q[(i + 3) % 8] - q[(i + 2) % 8] * q[i + 1] for i in range(0, 8, 2))) / 2
        if area >= 1 and 0 <= x < size["clientWidth"] and 0 <= y < size["clientHeight"]:
            yield x, y


def do_click(b, target):
    obj, node, name = b.target(target)
    b.on(obj, SCROLL)
    covered = None
    try:
        points = list(middle(b, node))
    except Lost:  # it has no box on the page
        points = []
    view = b.page("Page.getLayoutMetrics")["cssVisualViewport"]
    left, top = view["pageX"], view["pageY"]
    for x, y in points:
        # This one counts from the top of the document, clicks from the top of the screen.
        hit = b.page("DOM.getNodeForLocation", {"x": int(x + left), "y": int(y + top), "includeUserAgentShadowDOM": False})
        there = b.page("DOM.resolveNode", {"backendNodeId": hit["backendNodeId"]})["object"]["objectId"]
        got = b.on(obj, HITS, {"objectId": there})
        if got.get("off"):
            raise Problem(f"not clicked: {name} is disabled")
        if got.get("ok"):
            break
        covered = covered or got.get("by")
    else:
        raise Problem(f"not clicked: {name} is covered, a click there lands on {flat(covered)}" if covered else f"not clicked: {name} isn't visible")
    at = {"x": x, "y": y}
    b.page("Input.dispatchMouseEvent", {"type": "mouseMoved", **at})
    b.page("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1, **at})
    with contextlib.suppress(Lost):  # the page can already be gone
        b.page("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, **at})
    b.settle()
    return f"Clicked {name}"


def do_type(b, target, text):
    obj, node, name = b.target(target)
    got = b.on(obj, READY)
    if why := got.get("why"):
        raise Problem(f"nothing typed into {name}: {why}")
    kind = got.get("kind")
    if kind == "file":
        if not os.path.isfile(text):
            raise Problem(f"{name} takes a file: give its full path in the box as text")
        b.page("DOM.setFileInputFiles", {"files": [os.path.abspath(text)], "backendNodeId": node})
        b.settle()
        return f"Chose the file for {name}"
    if kind == "set":
        b.on(obj, SET_VALUE, {"value": text})
    elif text:
        b.page("Input.insertText", {"text": text})
    elif got.get("had"):
        press(b, "Delete")
    b.settle()
    try:
        now = b.on(obj, VALUE).get("value", "")
    except (Lost, Problem):  # the page went on by itself
        return f"Typed into {name}"
    same = now.replace("\r", "").strip() == text.replace("\r", "").strip()
    return f"Typed into {name}" + ("" if same else f". It now holds something else: {json.dumps(flat(now), ensure_ascii=False)}")


def press(b, key):
    *mods, last = [key] if len(key) == 1 else key.split("+") if not key.endswith("++") else [*key[:-2].split("+"), "+"]
    bits = 0
    for m in mods:
        if m.strip().lower() not in MODIFIERS:
            raise Problem(f"unknown key {key!r}: use a name such as Enter, Tab, Escape, ArrowDown, one character, or Control+a")
        bits |= MODIFIERS[m.strip().lower()]
    if last.lower() in KEYS:
        name, code = KEYS[last.lower()]
        text = {"Enter": "\r", " ": " "}.get(name, "")
        where = "Space" if name == " " else name
    elif len(last) == 1:
        name = last.upper() if bits & 8 else last
        code = ord(last.upper()) if last.isascii() and last.isalnum() else 0
        text = name
        where = f"Key{last.upper()}" if last.isascii() and last.isalpha() else f"Digit{last}" if last.isascii() and last.isdigit() else ""
    else:
        raise Problem(f"unknown key {key!r}: use a name such as Enter, Tab, Escape, ArrowDown, one character, or Control+a")
    if bits & ~8:
        text = ""
    msg = {"key": name, "code": where, "windowsVirtualKeyCode": code, "modifiers": bits}
    edits = {"a": "selectAll", "z": "undo"}.get(last.lower()) if bits == 2 else None
    b.page("Input.dispatchKeyEvent", {"type": "keyDown" if text else "rawKeyDown", **msg, **({"text": text} if text else {}),
                                      **({"commands": [edits]} if edits else {})})
    with contextlib.suppress(Lost):
        b.page("Input.dispatchKeyEvent", {"type": "keyUp", **msg})


def do_press(b, key, target=None):
    if target:
        _, node, name = b.target(target)
        try:
            b.page("DOM.focus", {"backendNodeId": node})
        except Lost:
            raise Problem(f"{name} can't have the keyboard") from None
    press(b, key)
    b.settle()
    return f"Pressed {key}" + (f" in {target}" if target else "")


def do_select(b, target, text):
    obj, _, name = b.target(target)
    got = b.on(obj, CHOOSE, {"value": text})
    if why := got.get("why"):
        raise Problem(f"nothing chosen in {name}: {why}" + (f". It has: {json.dumps(got['has'], ensure_ascii=False)}" if got.get("has") else ""))
    b.settle()
    return f"Chose {json.dumps(flat(got.get('chosen', '')), ensure_ascii=False)} in {name}"


def do_scroll(b, target=None, by=None):
    if target:
        obj, _, name = b.target(target)
        b.on(obj, SCROLL)
        done = f"Scrolled to {name}"
    else:
        b.page("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": WIDTH // 2, "y": HEIGHT // 2, "deltaX": 0,
                                            "deltaY": HEIGHT * 3 // 4 if by is None else by})
        time.sleep(0.2)  # it moves with the next frames
        done = "Scrolled"
    b.settle()
    at = b.page("Page.getLayoutMetrics")
    view, size = at["cssVisualViewport"], at["cssContentSize"]
    return f"{done}. The screen shows {view['pageY']:.0f}-{view['pageY'] + view['clientHeight']:.0f} of {size['height']:.0f} pixels from the top"


def do_wait(b, text, seconds=WAIT, gone=False):
    seconds = min(max(float(seconds), 0.1), MAX_WAIT)
    until = time.monotonic() + seconds
    while True:
        with contextlib.suppress(Lost):
            if bool(b.evaluate(SEES % json.dumps(text))) is not gone:
                return f"The page {'no longer shows' if gone else 'shows'} the text"
        if stopped():
            raise Problem("stopped")
        if time.monotonic() >= until:
            raise Problem(f"after {seconds:g} seconds the page {'still shows' if gone else 'does not show'} that text")
        time.sleep(0.1)


# States worth a word: when it's so, and when it isn't.
STATES = {"checked": ("checked", "not checked"), "pressed": ("pressed", "not pressed"), "expanded": ("open", "closed"), "selected": ("selected", ""),
          "disabled": ("disabled", ""), "required": ("required", ""), "readonly": ("read-only", ""), "focused": ("focused", ""),
          "invalid": ("invalid", "")}


def state(name, value):
    """How the page says it differs: true, "true", "mixed", 2."""
    yes, no = STATES[name]
    value = str(value).lower()
    return yes if value == "true" else no if value == "false" else f"{yes}: {flat(value, 40)}"


def do_read(b, target=None):
    tab = b.tab
    root = b.target(target)[1] if target else None
    b.page("DOM.enable")
    b.page("Accessibility.enable")
    try:
        lines, count = [], [0]

        def number(node):
            key = (tab.session, tab.loader, node)
            if key not in b.numbers:
                b.numbers[key] = f"e{len(b.numbers) + 1}"
                b.refs[b.numbers[key]] = (tab, tab.loader, node)
            return b.numbers[key]

        def frame(info, start, indent):
            nodes = b.page("Accessibility.getFullAXTree", {"frameId": info["frame"]["id"]}, LOAD).get("nodes", [])
            by_id = {n["nodeId"]: n for n in nodes}
            inner = {}
            for kid in info.get("childFrames", []):
                with contextlib.suppress(Lost):
                    inner[b.page("DOM.getFrameOwner", {"frameId": kid["frame"]["id"]})["backendNodeId"]] = kid
            first = [n for n in nodes if n.get("backendDOMNodeId") == start] if start else [n for n in nodes if not n.get("parentId")]
            if start and not first:
                return any(frame(kid, start, indent) for kid in inner.values())
            todo = [(n, indent, "") for n in first[:1][::-1]]
            while todo:
                n, depth, above = todo.pop()
                count[0] += 1
                if count[0] > MAX_NODES:
                    lines.append("[the page has more elements than can be read]")
                    return True
                role = n.get("role", {}).get("value", "")
                name = flat(n.get("name", {}).get("value", ""))
                node = n.get("backendDOMNodeId")
                skip = (n.get("ignored") or role in ("InlineTextBox", "LineBreak", "ListMarker", "MenuListPopup", "none")
                        or role == "generic" and not name or role == "StaticText" and (not name or name == above))
                if not skip:
                    say = "text" if role == "StaticText" else "page" if role == "RootWebArea" else role
                    line = f"{'  ' * depth}{say}" + (f" {json.dumps(name, ensure_ascii=False)}" if name else "")
                    if (value := flat(n.get("value", {}).get("value", ""))) and value != name:
                        line += f" = {json.dumps(value, ensure_ascii=False)}"
                    props = {p["name"]: p.get("value", {}).get("value") for p in n.get("properties", [])}
                    if "level" in props:
                        line += f" (level {flat(props['level'], 10)})"
                    line += "".join(f" ({how})" for k in STATES if props.get(k) not in (None, "") and (how := state(k, props[k])))
                    if role == "RootWebArea":
                        line += f" · {flat(info['frame'].get('url', ''))}"
                    elif node:
                        line += f" [{number(node)}]"
                    lines.append(line)
                    depth += 1
                if role in ("Iframe", "IframePresentational") and node in inner:
                    frame(inner[node], None, depth)
                    continue
                todo += [(by_id[i], depth, name if not skip else above) for i in n.get("childIds", [])[::-1] if i in by_id]
            return True

        found = frame(b.page("Page.getFrameTree")["frameTree"], root, 0)
    finally:
        with contextlib.suppress(Lost, Problem):
            b.page("Accessibility.disable")
            b.page("DOM.disable")
    if not found or not lines:
        raise Problem(f"{target} has nothing to read" if target else "the page is empty")
    return cut("\n".join(lines), "Use read with a target for one part")


def do_screenshot(b, target=None, full=False):
    clip = None
    size = b.page("Page.getLayoutMetrics")
    note = f"{WIDTH}x{HEIGHT}"
    if target:
        obj, node, name = b.target(target)
        b.on(obj, SCROLL)
        view = b.page("Page.getLayoutMetrics")["cssVisualViewport"]
        try:
            q = b.page("DOM.getBoxModel", {"backendNodeId": node})["model"]["border"]
        except Lost:
            raise Problem(f"{name} isn't visible") from None
        x, y = min(q[::2]), min(q[1::2])
        clip = {"x": x + view["pageX"], "y": y + view["pageY"], "width": max(q[::2]) - x, "height": max(q[1::2]) - y}
    elif full:
        clip = {"x": 0, "y": 0, "width": size["cssContentSize"]["width"], "height": size["cssContentSize"]["height"]}
    if clip:
        if clip["width"] < 1 or clip["height"] < 1:
            raise Problem("there is nothing to see: it has no size")
        tall = clip["height"]
        clip.update(scale=1, width=min(clip["width"], 2 * WIDTH), height=min(tall, MAX_HEIGHT))
        note = f"{clip['width']:.0f}x{clip['height']:.0f}" + (f", cut: it is {tall:.0f} pixels high" if tall > MAX_HEIGHT else "")
    for how in ({"format": "png"}, {"format": "jpeg", "quality": 75}, {"format": "jpeg", "quality": 30}):
        data = b.page("Page.captureScreenshot", {**how, **({"clip": clip, "captureBeyondViewport": True} if clip else {})}, LOAD)["data"]
        if len(data) * 3 // 4 <= MAX_IMAGE:
            return {"text": f"Screenshot of {target or ('the whole page' if full else 'the screen')} ({note})", "image": data,
                    "type": f"image/{how['format']}"}
    raise Problem("the picture is too big. Take one of the screen, or of one element")


def listed(kept, seen, none):
    lines = list(kept)
    head = [f"[the first {seen - len(lines)} were dropped]"] if seen > len(lines) else []
    text = "\n".join([*head, *(f"{i}. {m}" for i, m in enumerate(lines, seen - len(lines) + 1))]) if lines else none
    if len(text) <= MAX_TEXT:
        return text
    return f"[cut: only the end]\n{text[-MAX_TEXT:]}"


def do_console(b):
    return listed(b.console, b.seen[0], "No console messages since open")


def do_requests(b):
    return listed(b.failed, b.seen[1], "No failed requests since open")


ACTIONS = {"open": do_open, "click": do_click, "type": do_type, "press": do_press, "select": do_select, "scroll": do_scroll,
           "wait": do_wait, "read": do_read, "screenshot": do_screenshot, "console": do_console, "requests": do_requests}
QUIET_ONES = ("read", "screenshot", "console", "requests")  # they change nothing, so there's no news to tell

_one = threading.Lock()  # one action at a time: it's one page
_browser = None
_now = threading.local()
_stop = set()  # calls that were given up


def stopped():
    return getattr(_now, "id", None) in _stop


def cancel(call):
    """The agent's call was given up: whatever it waits for ends soon."""
    _stop.add(call)
    if (b := _browser) is not None:
        with b.lock:
            b.lock.notify_all()


def _start():
    global _browser
    program = find()
    if program is None:
        raise Problem("there is no browser in the box")
    b = Chromium(program)
    try:
        b.begin()
    except (Problem, Lost) as exc:
        said = b.said()
        b.close()
        raise Problem(f"the browser couldn't start ({exc})\n{said}".strip()) from None
    except BaseException:
        b.close()
        raise
    _browser = b


def _end():
    global _browser
    b, _browser = _browser, None
    if b is not None:
        b.close()


def run(args, call=None):
    """One action: its text, or a dict with a picture. Raises Problem."""
    args = dict(args)
    action = args.pop("action", None)
    if action != "close" and action not in ACTIONS:
        raise Problem(f"unknown action {action!r}: use {', '.join([*ACTIONS, 'close'])}")
    with _one:
        _now.id = call
        try:
            if stopped():
                raise Problem("stopped")
            if _browser is not None and (_browser.dead or action == "close"):
                _end()
            if action == "close":
                return "The browser is closed. The next open starts one with an empty profile"
            if _browser is None:
                if action != "open":
                    raise Problem("no page is open. Use open first (the browser ends when the box restarts, and so do your servers)")
                _start()
            b = _browser
            seen = list(b.seen) if action != "open" else [0, 0]
            try:
                out = ACTIONS[action](b, **args)
            except Lost as exc:
                raise Problem(f"the page changed meanwhile, or the browser refused ({flat(exc)}). Use read, then try again") from None
            except Problem as exc:
                if action in (*QUIET_ONES, "open") or b.dead:
                    raise
                raise Problem("\n".join([str(exc), *b.news_since(seen)])) from None
            return out if action in QUIET_ONES else "\n".join([out, *b.news_since(seen)])
        finally:
            _now.id = None
            _stop.discard(call)
