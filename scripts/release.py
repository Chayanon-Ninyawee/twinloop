#!/usr/bin/env python3
"""A release of twinloop, made by a CI job when a tag `v<version>` is pushed.
The tag is the version: nobody sets a number by hand. `pyproject.toml` in
the repository says 0.0.0 (built from source, no release), and the job
writes the tag's number into its own copy before it builds.

The same script runs on GitHub, on Forgejo (and Gitea) and on GitLab: the CI
files only call `scripts/ci-release.sh`, which calls this. Standard library
only, so that it runs before anything is installed.

    release.py version              the version in pyproject.toml
    release.py stamp [tag]          writes the tag's version into pyproject.toml
    release.py notes [tag]          the commits since the tag before, as a list
    release.py publish [tag]        makes the release on the forge the job runs on
                                    and attaches the files in dist/
                                    (--dist <folder>, --dry-run: says what it would send)

The token comes from the job's environment and goes only into a request's
header: it is never printed. Publishing twice does no harm: a release that
is there is kept, and a file it already has is left alone.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAG = re.compile(r"v\d+(\.\d+)*([a-z]+\d*|\.dev\d+|\.post\d+)*")
EARLY = re.compile(r"\d(a|b|rc|\.dev)\d*")  # 0.2.0rc1, 0.2.0.dev3: marked as a pre-release
GITHUB, FORGEJO, GITLAB = "github", "forgejo", "gitlab"


class Problem(Exception):
    pass


def version(root: Path = ROOT) -> str:
    return str(tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])


def tag_of(arg: str | None, env) -> str:
    tag = arg or env.get("CI_COMMIT_TAG") or env.get("FORGEJO_REF_NAME") or env.get("GITHUB_REF_NAME") or ""
    if not TAG.fullmatch(tag):
        raise Problem(f"not a release tag: {tag!r} (it must look like v0.2.0)")
    return tag


VERSION_LINE = re.compile(r'^version\s*=\s*"[^"\n]*"[^\n]*$', re.M)


def stamp(tag: str, root: Path = ROOT) -> str:
    """The tag's version goes into pyproject.toml, so that the files built
    carry it. Only in the job's own copy: it is never committed."""
    if not TAG.fullmatch(tag):
        raise Problem(f"not a release tag: {tag!r} (it must look like v0.2.0)")
    path = root / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    start = text.find("[project]")
    found = VERSION_LINE.search(text, start) if start >= 0 else None
    end = text.find("\n[", start + 1) if start >= 0 else -1
    if found is None or (end >= 0 and found.start() > end):
        raise Problem("pyproject.toml has no version line under [project]: nothing to set")
    path.write_text(text[:found.start()] + f'version = "{tag[1:]}"' + text[found.end():], encoding="utf-8")
    return check(tag, root)


def check(tag: str, root: Path = ROOT) -> str:
    """The files must have been built as the tag's version, or they would
    call themselves something else than the release."""
    if tag != f"v{version(root)}":
        raise Problem(f"the tag is {tag}, but pyproject.toml says version {version(root)}: run `release.py stamp {tag}` before the build")
    return version(root)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return done.stdout.strip() if done.returncode == 0 else ""


def notes(tag: str, root: Path = ROOT) -> str:
    """What changed since the release tag before this one: the first line of each commit."""
    before = _git(root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", f"{tag}^")
    if not before:
        return "The first release."
    lines = [line for line in _git(root, "log", "--no-merges", "--format=%s", f"{before}..{tag}").splitlines() if line.strip()]
    return f"Changes since {before}:\n\n" + "\n".join(f"- {line}" for line in lines) if lines else f"No changes since {before}."


def forge(env) -> str:
    if env.get("GITLAB_CI"):
        return GITLAB
    if env.get("FORGEJO_ACTIONS") or env.get("GITEA_ACTIONS"):  # before GitHub: Forgejo sets the GITHUB_* names too
        return FORGEJO
    if env.get("GITHUB_ACTIONS"):
        # An older Forgejo runner looks like GitHub but for its address.
        return GITHUB if "github.com" in env.get("GITHUB_SERVER_URL", "https://github.com") else FORGEJO
    raise Problem("this is no CI job of GitHub, Forgejo or GitLab: nothing says where to publish")


def _need(env, *names: str) -> str:
    for name in names:
        if env.get(name):
            return env[name]
    raise Problem(f"{' or '.join(names)} is not set in this job")


class Web:
    """Requests with the job's token. `dry`: only says what it would send."""

    def __init__(self, header: tuple[str, str], *, dry: bool = False, out=print):
        self.header, self.dry, self.out = header, dry, out

    def send(self, method: str, url: str, *, data: bytes | None = None, kind: str = "application/json", ok_missing: bool = False):
        if self.dry:  # nothing is sent, not even a question
            self.out(f"would send: {method} {url}" + (f" ({len(data)} bytes)" if data is not None else ""))
            return None if ok_missing else {}
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header(*self.header)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "twinloop-release")
        if data is not None:
            req.add_header("Content-Type", kind)
        try:
            with urllib.request.urlopen(req, timeout=120) as answer:
                body = answer.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and ok_missing:
                return None
            raise Problem(f"{method} {url}: {exc.code} {exc.reason}: {exc.read(400).decode('utf-8', 'replace')}") from None
        except OSError as exc:
            raise Problem(f"{method} {url}: {exc}") from None
        try:
            return json.loads(body) if body.strip() else {}
        except ValueError:
            return {}

    def json(self, method: str, url: str, body: dict):
        return self.send(method, url, data=json.dumps(body).encode())


def _files(dist: Path) -> list[Path]:
    files = sorted(p for p in dist.iterdir() if p.is_file() and p.name.endswith((".whl", ".tar.gz"))) if dist.is_dir() else []
    if not files:
        raise Problem(f"nothing to attach: no .whl or .tar.gz in {dist} (run `uv build` first)")
    return files


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def publish_github(tag: str, text: str, files: list[Path], env, *, dry: bool, out) -> str:
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    repo = _need(env, "GITHUB_REPOSITORY")
    web = Web(("Authorization", f"Bearer {_need(env, 'GITHUB_TOKEN')}"), dry=dry, out=out)
    release = web.send("GET", f"{api}/repos/{repo}/releases/tags/{_q(tag)}", ok_missing=True)
    if release is None:
        release = web.json("POST", f"{api}/repos/{repo}/releases",
                           {"tag_name": tag, "name": tag, "body": text, "prerelease": bool(EARLY.search(tag))})
    else:
        out(f"the release {tag} is there already: kept as it is")
    there = {a.get("name") for a in release.get("assets") or []}
    upload = str(release.get("upload_url") or f"https://uploads.github.com/repos/{repo}/releases/ID/assets").split("{")[0]
    for f in files:
        if f.name in there:
            out(f"{f.name} is attached already")
            continue
        web.send("POST", f"{upload}?name={_q(f.name)}", data=f.read_bytes(), kind="application/octet-stream")
    return str(release.get("html_url") or "")


def _form(name: str, f: Path) -> tuple[bytes, str]:
    edge = uuid.uuid4().hex
    head = f'--{edge}\r\nContent-Disposition: form-data; name="{name}"; filename="{f.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    return head.encode() + f.read_bytes() + f"\r\n--{edge}--\r\n".encode(), f"multipart/form-data; boundary={edge}"


def publish_forgejo(tag: str, text: str, files: list[Path], env, *, dry: bool, out) -> str:
    server = _need(env, "FORGEJO_SERVER_URL", "GITHUB_SERVER_URL").rstrip("/")
    api = (env.get("FORGEJO_API_URL") or env.get("GITHUB_API_URL") or f"{server}/api/v1").rstrip("/")
    repo = _need(env, "FORGEJO_REPOSITORY", "GITHUB_REPOSITORY")
    web = Web(("Authorization", f"token {_need(env, 'FORGEJO_TOKEN', 'GITHUB_TOKEN')}"), dry=dry, out=out)
    release = web.send("GET", f"{api}/repos/{repo}/releases/tags/{_q(tag)}", ok_missing=True)
    if release is None:
        release = web.json("POST", f"{api}/repos/{repo}/releases",
                           {"tag_name": tag, "name": tag, "body": text, "prerelease": bool(EARLY.search(tag))})
    else:
        out(f"the release {tag} is there already: kept as it is")
    there = {a.get("name") for a in release.get("assets") or []}
    for f in files:
        if f.name in there:
            out(f"{f.name} is attached already")
            continue
        data, kind = _form("attachment", f)
        web.send("POST", f"{api}/repos/{repo}/releases/{release.get('id', 'ID')}/assets?name={_q(f.name)}", data=data, kind=kind)
    return str(release.get("html_url") or "")


def publish_gitlab(tag: str, text: str, files: list[Path], env, *, dry: bool, out) -> str:
    """GitLab attaches no files to a release: they go into the project's
    package registry, and the release links to them."""
    api = _need(env, "CI_API_V4_URL").rstrip("/")
    project = f"{api}/projects/{_q(_need(env, 'CI_PROJECT_ID'))}"
    web = Web(("JOB-TOKEN", _need(env, "CI_JOB_TOKEN")), dry=dry, out=out)
    release = web.send("GET", f"{project}/releases/{_q(tag)}", ok_missing=True)
    if release is not None:
        out(f"the release {tag} is there already: kept as it is")
        return str((release.get("_links") or {}).get("self") or "")
    links = []
    for f in files:
        url = f"{project}/packages/generic/twinloop/{_q(tag.removeprefix('v'))}/{_q(f.name)}"
        web.send("PUT", url, data=f.read_bytes(), kind="application/octet-stream")
        links.append({"name": f.name, "url": url, "link_type": "package"})
    release = web.json("POST", f"{project}/releases", {"tag_name": tag, "name": tag, "description": text, "assets": {"links": links}})
    return str((release.get("_links") or {}).get("self") or "")


PUBLISH = {GITHUB: publish_github, FORGEJO: publish_forgejo, GITLAB: publish_gitlab}


def publish(tag: str, env, *, dist: Path, root: Path = ROOT, dry: bool = False, out=print) -> str:
    check(tag, root)
    where = forge(env)
    files = _files(dist)
    out(f"{'would publish' if dry else 'publishing'} {tag} on {where} with {', '.join(f.name for f in files)}")
    page = PUBLISH[where](tag, notes(tag, root), files, env, dry=dry, out=out)
    if page and not dry:
        out(f"released: {page}")
    return where


def main(argv: list[str] | None = None, env=None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="A release of twinloop from a CI job.")
    parser.add_argument("what", choices=("version", "stamp", "notes", "publish"))
    parser.add_argument("tag", nargs="?", help="default: the tag the job runs for")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.what == "version":
            print(version())
        elif args.what == "stamp":
            print(f"pyproject.toml now says version {stamp(tag_of(args.tag, env))}, from the tag")
        elif args.what == "notes":
            print(notes(tag_of(args.tag, env)))
        else:
            publish(tag_of(args.tag, env), env, dist=args.dist, dry=args.dry_run)
    except Problem as exc:
        print(f"release: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
