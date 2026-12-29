"""Releases from CI (scripts/release.py, scripts/ci-release.sh and the three
CI files). The forges are a small server on this computer that keeps what it
was sent: nothing here reaches the network."""

import importlib.util
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("twinloop_release", ROOT / "scripts" / "release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

TOKEN = "tok-DONOTPRINT"


class Forge:
    """Answers like a forge: `have` maps "METHOD /path" to (status, json)."""

    def __init__(self):
        self.seen: list[tuple[str, str, dict, bytes]] = []
        self.have: dict[str, tuple[int, dict]] = {}
        forge = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                forge.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                status, answer = forge.have.get(f"{self.command} {self.path.split('?')[0]}", (201 if self.command != "GET" else 404, {}))
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = _do

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def sent(self) -> list[str]:
        return [f"{m} {p}" for m, p, _, _ in self.seen]


@pytest.fixture
def forge():
    f = Forge()
    yield f
    f.server.shutdown()
    f.server.server_close()


@pytest.fixture
def repo(tmp_path):
    """A project at version 0.2.0 with the tags v0.1.0 and v0.2.0, and built files."""
    root = tmp_path / "repo"
    (root / "dist").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "twinloop"\nversion = "0.2.0"\n')
    (root / "dist" / "twinloop-0.2.0-py3-none-any.whl").write_bytes(b"WHEEL-BYTES")
    (root / "dist" / "twinloop-0.2.0.tar.gz").write_bytes(b"SDIST-BYTES")
    (root / "dist" / "notes.txt").write_text("not a built file")

    def git(*args):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        "-c", "tag.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (root / ".gitignore").write_text("dist/\n")
    git("add", "-A")
    git("commit", "-q", "-m", "The start")
    git("tag", "v0.1.0")
    for n, text in enumerate(("A box for the agent", "Goals wait in a list")):
        (root / f"f{n}").write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", f"{text}\n\nwith a longer text below")
    git("tag", "v0.2.0")
    return root


def run(repo, env, *, dry=False):
    said: list[str] = []
    where = release.publish("v0.2.0", env, dist=repo / "dist", root=repo, dry=dry, out=said.append)
    return where, "\n".join(said)


# -- the version and the tag -------------------------------------------------------

def test_the_tag_must_name_the_version_in_pyproject(repo):
    assert release.version(repo) == "0.2.0" and release.check("v0.2.0", repo) == "0.2.0"
    with pytest.raises(release.Problem, match="the tag is v0.3.0, but pyproject.toml says version 0.2.0: the tag must be v0.2.0"):
        release.check("v0.3.0", repo)
    with pytest.raises(release.Problem):  # before anything is sent anywhere
        release.publish("v0.3.0", {"GITLAB_CI": "true"}, dist=repo / "dist", root=repo, out=lambda _: None)


def test_the_tag_comes_from_the_job_and_must_look_like_a_release():
    assert release.tag_of(None, {"GITHUB_REF_NAME": "v1.2.3"}) == "v1.2.3"
    assert release.tag_of(None, {"CI_COMMIT_TAG": "v0.2.0rc1"}) == "v0.2.0rc1"
    assert release.tag_of("v2.0", {"GITHUB_REF_NAME": "v1.2.3"}) == "v2.0"
    for bad in ("main", "", "0.2.0", "v", "v1.2.3; rm -rf /", "vnext"):
        with pytest.raises(release.Problem, match="not a release tag"):
            release.tag_of(None, {"GITHUB_REF_NAME": bad})


def test_the_notes_list_the_commits_since_the_release_before(repo):
    assert release.notes("v0.2.0", repo) == "Changes since v0.1.0:\n\n- Goals wait in a list\n- A box for the agent"
    assert release.notes("v0.1.0", repo) == "The first release."


def test_this_projects_own_version_can_be_read():
    assert release.TAG.fullmatch(f"v{release.version()}")


# -- which forge -------------------------------------------------------------------

def test_the_forge_is_told_from_the_jobs_environment():
    assert release.forge({"GITHUB_ACTIONS": "true", "GITHUB_SERVER_URL": "https://github.com"}) == "github"
    assert release.forge({"GITHUB_ACTIONS": "true"}) == "github"
    assert release.forge({"GITHUB_ACTIONS": "true", "FORGEJO_ACTIONS": "true"}) == "forgejo"  # Forgejo sets both
    assert release.forge({"GITHUB_ACTIONS": "true", "GITEA_ACTIONS": "true"}) == "forgejo"
    assert release.forge({"GITHUB_ACTIONS": "true", "GITHUB_SERVER_URL": "https://codeberg.org"}) == "forgejo"  # an older runner
    assert release.forge({"GITLAB_CI": "true"}) == "gitlab"
    with pytest.raises(release.Problem, match="no CI job"):
        release.forge({"HOME": "/h"})


# -- the three forges --------------------------------------------------------------

def test_github_gets_a_release_and_both_files(repo, forge):
    forge.have["POST /repos/me/twinloop/releases"] = (201, {"id": 7, "html_url": "https://github.com/me/twinloop/releases/v0.2.0",
                                                           "upload_url": f"{forge.url}/up/repos/me/twinloop/releases/7/assets{{?name,label}}"})
    env = {"GITHUB_ACTIONS": "true", "GITHUB_API_URL": forge.url, "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN}
    where, said = run(repo, env)
    assert where == "github"
    assert forge.sent() == ["GET /repos/me/twinloop/releases/tags/v0.2.0", "POST /repos/me/twinloop/releases",
                            "POST /up/repos/me/twinloop/releases/7/assets?name=twinloop-0.2.0-py3-none-any.whl",
                            "POST /up/repos/me/twinloop/releases/7/assets?name=twinloop-0.2.0.tar.gz"]
    made = json.loads(forge.seen[1][3])
    assert made == {"tag_name": "v0.2.0", "name": "v0.2.0", "prerelease": False,
                    "body": "Changes since v0.1.0:\n\n- Goals wait in a list\n- A box for the agent"}
    assert all(h["authorization"] == f"Bearer {TOKEN}" for _, _, h, _ in forge.seen)
    assert forge.seen[2][3] == b"WHEEL-BYTES" and forge.seen[2][2]["content-type"] == "application/octet-stream"
    assert "released: https://github.com/me/twinloop/releases/v0.2.0" in said and TOKEN not in said


def test_forgejo_gets_a_release_and_both_files_as_forms(repo, forge):
    forge.have["POST /api/v1/repos/me/twinloop/releases"] = (201, {"id": 3, "html_url": "https://codeberg.org/me/twinloop/releases/tag/v0.2.0"})
    env = {"GITHUB_ACTIONS": "true", "FORGEJO_ACTIONS": "true", "FORGEJO_SERVER_URL": forge.url, "FORGEJO_REPOSITORY": "me/twinloop",
           "FORGEJO_TOKEN": TOKEN}
    where, said = run(repo, env)
    assert where == "forgejo"
    assert forge.sent() == ["GET /api/v1/repos/me/twinloop/releases/tags/v0.2.0", "POST /api/v1/repos/me/twinloop/releases",
                            "POST /api/v1/repos/me/twinloop/releases/3/assets?name=twinloop-0.2.0-py3-none-any.whl",
                            "POST /api/v1/repos/me/twinloop/releases/3/assets?name=twinloop-0.2.0.tar.gz"]
    assert all(h["authorization"] == f"token {TOKEN}" for _, _, h, _ in forge.seen)
    _, _, head, body = forge.seen[3]
    assert head["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="attachment"; filename="twinloop-0.2.0.tar.gz"' in body and b"SDIST-BYTES" in body
    assert TOKEN not in said


def test_an_older_forgejo_runner_with_only_the_github_names_works_too(repo, forge):
    forge.have["POST /api/v1/repos/me/twinloop/releases"] = (201, {"id": 3})
    env = {"GITHUB_ACTIONS": "true", "GITEA_ACTIONS": "true", "GITHUB_SERVER_URL": forge.url, "GITHUB_API_URL": f"{forge.url}/api/v1",
           "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN}
    assert run(repo, env)[0] == "forgejo" and len(forge.seen) == 4


def test_gitlab_gets_the_files_as_packages_and_a_release_that_links_to_them(repo, forge):
    api = f"{forge.url}/api/v4"
    env = {"GITLAB_CI": "true", "CI_API_V4_URL": api, "CI_PROJECT_ID": "42", "CI_JOB_TOKEN": TOKEN}
    where, said = run(repo, env)
    assert where == "gitlab"
    assert forge.sent() == ["GET /api/v4/projects/42/releases/v0.2.0",
                            "PUT /api/v4/projects/42/packages/generic/twinloop/0.2.0/twinloop-0.2.0-py3-none-any.whl",
                            "PUT /api/v4/projects/42/packages/generic/twinloop/0.2.0/twinloop-0.2.0.tar.gz",
                            "POST /api/v4/projects/42/releases"]
    assert all(h["job-token"] == TOKEN and "authorization" not in h for _, _, h, _ in forge.seen)
    assert forge.seen[1][3] == b"WHEEL-BYTES"
    made = json.loads(forge.seen[3][3])
    assert made["tag_name"] == "v0.2.0" and made["description"].startswith("Changes since v0.1.0:")
    assert made["assets"]["links"] == [
        {"name": n, "url": f"{api}/projects/42/packages/generic/twinloop/0.2.0/{n}", "link_type": "package"}
        for n in ("twinloop-0.2.0-py3-none-any.whl", "twinloop-0.2.0.tar.gz")]
    assert TOKEN not in said


# -- twice, dry, and what goes wrong -------------------------------------------------

def test_a_second_run_keeps_the_release_and_attaches_only_what_is_missing(repo, forge):
    forge.have["GET /repos/me/twinloop/releases/tags/v0.2.0"] = (200, {
        "id": 7, "upload_url": f"{forge.url}/up/7/assets{{?name,label}}", "assets": [{"name": "twinloop-0.2.0.tar.gz"}]})
    env = {"GITHUB_ACTIONS": "true", "GITHUB_API_URL": forge.url, "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN}
    _, said = run(repo, env)
    assert forge.sent() == ["GET /repos/me/twinloop/releases/tags/v0.2.0", "POST /up/7/assets?name=twinloop-0.2.0-py3-none-any.whl"]
    assert "the release v0.2.0 is there already: kept as it is" in said and "twinloop-0.2.0.tar.gz is attached already" in said

    forge.seen.clear()
    forge.have["GET /api/v4/projects/42/releases/v0.2.0"] = (200, {"tag_name": "v0.2.0"})
    run(repo, {"GITLAB_CI": "true", "CI_API_V4_URL": f"{forge.url}/api/v4", "CI_PROJECT_ID": "42", "CI_JOB_TOKEN": TOKEN})
    assert forge.sent() == ["GET /api/v4/projects/42/releases/v0.2.0"]


@pytest.mark.parametrize("env", [
    {"GITHUB_ACTIONS": "true", "GITHUB_API_URL": "URL", "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN},
    {"FORGEJO_ACTIONS": "true", "FORGEJO_SERVER_URL": "URL", "FORGEJO_REPOSITORY": "me/twinloop", "FORGEJO_TOKEN": TOKEN},
    {"GITLAB_CI": "true", "CI_API_V4_URL": "URL", "CI_PROJECT_ID": "42", "CI_JOB_TOKEN": TOKEN}])
def test_a_dry_run_sends_nothing_and_says_what_it_would(repo, forge, env):
    env = {k: forge.url if v == "URL" else v for k, v in env.items()}
    _, said = run(repo, env, dry=True)
    assert forge.seen == []
    assert "would publish v0.2.0 on" in said and said.count("would send: ") == 4 and "twinloop-0.2.0.tar.gz" in said
    assert TOKEN not in said


def test_a_forges_no_ends_the_job_with_its_answer_and_without_the_token(repo, forge):
    forge.have["POST /repos/me/twinloop/releases"] = (403, {"message": "Resource not accessible by integration"})
    env = {"GITHUB_ACTIONS": "true", "GITHUB_API_URL": forge.url, "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN}
    with pytest.raises(release.Problem) as ei:
        run(repo, env)
    assert "403" in str(ei.value) and "Resource not accessible" in str(ei.value) and TOKEN not in str(ei.value)


def test_missing_things_are_named(repo, tmp_path):
    with pytest.raises(release.Problem, match="GITHUB_TOKEN is not set"):
        run(repo, {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "me/twinloop"})
    with pytest.raises(release.Problem, match="CI_JOB_TOKEN is not set"):
        run(repo, {"GITLAB_CI": "true", "CI_API_V4_URL": "http://127.0.0.1:9", "CI_PROJECT_ID": "42"})
    (repo / "dist" / "twinloop-0.2.0.tar.gz").unlink()
    (repo / "dist" / "twinloop-0.2.0-py3-none-any.whl").unlink()
    with pytest.raises(release.Problem, match="nothing to attach"):
        run(repo, {"GITLAB_CI": "true"})


def test_an_early_version_is_marked_as_a_pre_release(repo, forge):
    (repo / "pyproject.toml").write_text('[project]\nname = "twinloop"\nversion = "0.3.0rc1"\n')
    forge.have["POST /repos/me/twinloop/releases"] = (201, {"id": 7, "upload_url": f"{forge.url}/up/7/assets{{?name,label}}"})
    env = {"GITHUB_ACTIONS": "true", "GITHUB_API_URL": forge.url, "GITHUB_REPOSITORY": "me/twinloop", "GITHUB_TOKEN": TOKEN}
    release.publish("v0.3.0rc1", env, dist=repo / "dist", root=repo, out=lambda _: None)
    assert json.loads(forge.seen[1][3])["prerelease"] is True


def test_the_command_line_ends_with_1_and_the_reason(capsys):
    assert release.main(["check", "v99.0.0"], {}) == 1
    assert "release: the tag is v99.0.0" in capsys.readouterr().err
    assert release.main(["version"], {}) == 0 and capsys.readouterr().out.strip() == release.version()


# -- the CI files --------------------------------------------------------------------

@pytest.mark.parametrize("name", [".forgejo/workflows/release.yml", ".gitlab-ci.yml"])
def test_each_other_ci_file_runs_the_one_script_for_a_version_tag_with_the_whole_history(name):
    text = (ROOT / name).read_text()
    assert "sh scripts/ci-release.sh" in text
    assert ('tags: ["v*"]' in text) or ("$CI_COMMIT_TAG =~ /^v\\d/" in text)
    assert ("fetch-depth: 0" in text) or ('GIT_DEPTH: "0"' in text)
    assert "release.py" not in text and "uv build" not in text  # one place for the steps
    for word in ("pull_request", "secrets.", "curl -"):  # never for a stranger's request, no secret of yours, nothing fetched here
        assert word not in text, word


# -- GitHub: release-please works out the version -------------------------------------

def test_on_github_a_push_to_main_prepares_the_release_and_only_a_made_release_builds_files():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "branches: [main]" in text and "tags:" not in text  # one way: a tag pushed by hand starts nothing here
    assert "uses: googleapis/release-please-action@v4" in text
    assert "if: ${{ needs.prepare.outputs.release == 'true' }}" in text
    assert "ref: ${{ needs.prepare.outputs.tag }}" in text and "RELEASE_TAG: ${{ needs.prepare.outputs.tag }}" in text
    assert "sh scripts/ci-release.sh" in text and "fetch-depth: 0" in text
    assert "release.py" not in text and "uv build" not in text
    for word in ("pull_request", "secrets.", "curl -"):
        assert word not in text, word


def test_the_version_is_the_same_in_every_file_release_please_writes():
    """It raises pyproject.toml, uv.lock and its own manifest together. One
    that lags behind would make `uv run` rewrite the lock file, or the next
    version start from the wrong number."""
    import tomllib
    config = json.loads((ROOT / "release-please-config.json").read_text())
    manifest = json.loads((ROOT / ".release-please-manifest.json").read_text())
    assert list(manifest) == ["."] == list(config["packages"])
    locked = [p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"] if p["name"] == "twinloop"]
    assert [manifest["."]] == locked == [release.version()]
    assert config["release-type"] == "python" and config["include-component-in-tag"] is False  # tags are v0.2.0, as release.TAG wants
    assert config["packages"]["."]["extra-files"] == [
        {"type": "toml", "path": "uv.lock", "jsonpath": "$.package[?(@.name.value=='twinloop')].version"}]
    hidden = {s["type"] for s in config["changelog-sections"] if s.get("hidden")}
    shown = {s["type"] for s in config["changelog-sections"]} - hidden
    assert shown == {"feat", "fix", "docs", "perf", "refactor"}  # what a user of twinloop notices: these make a release
    assert hidden == {"test", "chore", "ci", "style"}            # memory notes, CI files, tests: no release, no changelog line


def test_the_script_checks_first_builds_tries_the_wheel_and_publishes_last():
    text = (ROOT / "scripts" / "ci-release.sh").read_text()
    order = [text.index(part) for part in ("release.py check", "uv build", "twinloop --help", "release.py publish")]
    assert order == sorted(order) and "set -eu" in text
