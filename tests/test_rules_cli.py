import json
import subprocess
import sys

from twinloop.projectfile import Want
from twinloop.rules import PROJECT_FILE


def run(tmp_path, project_toml=None, yes=(), user_toml=None, stdin="go\n"):
    proj = tmp_path / "p"
    proj.mkdir(exist_ok=True)
    state = tmp_path / "state"
    if project_toml is not None:
        (proj / PROJECT_FILE).write_text(project_toml)
        if yes:
            store = state / "twinloop" / "project_answers.json"
            store.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(json.dumps({str(proj.resolve()): {w.key: {"yes": True, "opened": ""} for w in yes}}))
    cfg = tmp_path / "cfg"
    if user_toml is not None:
        (cfg / "twinloop").mkdir(parents=True, exist_ok=True)
        (cfg / "twinloop" / "config.toml").write_text(user_toml)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_STATE_HOME": str(state),
           "XDG_CONFIG_HOME": str(cfg), "TWINLOOP_LOG_DIR": str(tmp_path / "logs")}
    return subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(proj), "--no-box", "--engine", "fake"],
                          input=stdin, env=env, capture_output=True, text=True, timeout=30)


# The fake engine runs `git commit -qm hello`, which asks without a box.
DENY_COMMIT = '[permissions]\ndeny = ["Bash(git commit*)"]\n'


def test_a_stricter_rule_counts_without_a_yes(tmp_path):
    r = run(tmp_path, DENY_COMMIT)
    assert r.returncode == 0, r.stderr
    assert "stricter in this project: deny: Bash(git commit*)" in r.stdout
    assert "needs approval" not in r.stdout and "denied by rule" in r.stdout


def test_a_looser_rule_needs_a_yes_and_without_a_terminal_nobody_gives_it(tmp_path):
    loose = '[permissions]\nweb = "allow"\n'
    r = run(tmp_path, loose, stdin=":perms\n")
    assert "1 thing .twinloop.toml asks for is not allowed: start twinloop in a terminal" in r.stderr
    assert "'web = docs'" in (tmp_path / "logs").glob("*.jsonl").__next__().read_text().replace('"', "'")
    r = run(tmp_path, loose, yes=[Want("setting", "web", "allow")], stdin=":perms\n")
    assert "not allowed" not in r.stderr


def test_user_config_rules_apply_without_trust(tmp_path):
    r = run(tmp_path, user_toml=DENY_COMMIT)
    assert r.returncode == 0, r.stderr
    assert "needs approval" not in r.stdout


def test_broken_project_file_is_reported_and_ignored(tmp_path):
    r = run(tmp_path, '[permissions]\nallow = ["Bash("]\n', stdin="go\nn\n")
    assert "ignoring" in r.stderr and "bad rule" in r.stderr
    assert "needs approval" in r.stdout


def test_broken_user_config_stops(tmp_path):
    r = run(tmp_path, user_toml='[permissions]\nweb = "sure"\n')
    assert r.returncode == 2 and "web must be" in r.stderr


def test_rules_are_logged(tmp_path):
    run(tmp_path, DENY_COMMIT)
    start = json.loads(next((tmp_path / "logs").glob("*.jsonl")).read_text().splitlines()[0])
    assert "deny: Bash(git commit*)" in start["rules"]


def test_startup_line_and_perms_command(tmp_path):
    r = run(tmp_path, DENY_COMMIT, stdin=":perms\n")
    assert "NO BOX: the agent works on your real files" in r.stdout
    assert "Without your approval, the agent can" in r.stdout and "Only with your approval" in r.stdout
    assert "rule: deny" in r.stdout and "Bash(git commit*)" in r.stdout
    assert ".twinloop.toml" in r.stdout  # rules from
