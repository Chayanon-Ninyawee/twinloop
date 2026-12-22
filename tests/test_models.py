import re
import io
import subprocess
import sys
from pathlib import Path

import pytest

from twinloop.config import ConfigError, load_config
from twinloop.engines.base import ModelInfo, describe_model
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.ui import Repl

SERVER_INFO = {
    "account": {"email": "someone@example.com"},  # must never be surfaced
    "models": [
        {"value": "default", "resolvedModel": "claude-opus-5-6", "displayName": "Default", "description": "Opus 5.6"},
        {"value": "sonnet", "resolvedModel": "claude-sonnet-5-6", "displayName": "Sonnet 5.6", "description": "fast"},
        {"bogus": True},
    ],
}


class InfoClient:
    opened = 0

    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        InfoClient.opened += 1
        return self

    async def __aexit__(self, *a):
        return False

    async def get_server_info(self):
        return SERVER_INFO

    async def query(self, prompt):  # pragma: no cover - must not be called
        raise AssertionError("list_models must not send a prompt")


def sdk(project, model=None):
    return ClaudeSDKEngine(PermissionGate(project), project, cli_path=Path("/x"), model=model, client_factory=InfoClient)


async def test_sdk_list_models_parses_and_caches_without_prompt(project):
    InfoClient.opened = 0
    eng = sdk(project)
    models = await eng.list_models()
    assert [m.id for m in models] == ["default", "sonnet"]
    assert models[0].resolved == "claude-opus-5-6"
    await eng.list_models()
    assert InfoClient.opened == 1
    assert "example.com" not in repr(models)


async def test_sdk_model_reaches_options(project):
    eng = sdk(project, model="sonnet")
    async def noemit(ev): pass
    assert eng.build_options(noemit).model == "sonnet"
    eng.set_model("default")
    assert eng.model is None and eng.build_options(noemit).model is None
    eng.set_model("  claude-haiku-5-5 ")
    assert eng.build_options(noemit).model == "claude-haiku-5-5"


def test_describe_model():
    ms = [ModelInfo("default", resolved="claude-opus-5-6"), ModelInfo("sonnet", resolved="claude-sonnet-5-6")]
    assert describe_model(None, ms) == "default → claude-opus-5-6"
    assert describe_model("sonnet", ms) == "sonnet → claude-sonnet-5-6"
    assert describe_model("claude-sonnet-5-6", ms) == "claude-sonnet-5-6"
    assert describe_model("mystery", ms) == "mystery"


def scripted(lines):
    it = iter(lines)

    async def readline():
        try:
            return next(it) + "\n"
        except StopIteration:
            return None

    return readline


async def test_repl_model_commands(project, log):
    eng = FakeEngine(PermissionGate(project, log), [Say("hi")])
    out = io.StringIO()
    await Repl(eng, log, PlainInput(scripted([":model", ":model large", "do it", ":model nope", ":model default", ":help", ":wat"])), out).loop()
    text = out.getvalue()
    assert "model: default → fake-small" in text  # startup + :model
    assert re.search(r"●\s+default", text)
    assert "model: large → fake-large" in text
    assert "✓ completed  fake-large" in text  # Done line of the task after switching
    assert "not in this engine's list" in text
    assert eng.model is None
    assert "unknown command :wat" in text


async def test_repl_survives_list_models_failure(project, log):
    eng = FakeEngine(PermissionGate(project, log), [])

    async def boom():
        raise RuntimeError("cli down")

    eng.list_models = boom
    out = io.StringIO()
    await Repl(eng, log, PlainInput(scripted([":model"])), out).loop()
    assert "could not list models" in out.getvalue()


def test_config_per_engine(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('engine = "fake"\n[engines.claude]\nmodel = "sonnet"\n[engines.local]\nmodel = "qwen"\n')
    c = load_config(p)
    assert c.engine == "fake" and c.model_for("claude") == "sonnet" and c.model_for("local") == "qwen"
    assert c.model_for("fake") is None
    assert load_config(tmp_path / "missing.toml").engine is None


@pytest.mark.parametrize("body", ["engine = [", "engines = 3", "[engines]\nclaude = 1\n"])
def test_bad_config_errors(tmp_path, body):
    p = tmp_path / "c.toml"
    p.write_text(body)
    with pytest.raises(ConfigError):
        load_config(p)


def _run_cli(tmp_path, args, cfg=None):
    proj = tmp_path / "p"
    proj.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TWINLOOP_LOG_DIR": str(tmp_path / "logs"),
           "TWINLOOP_CONFIG": str(tmp_path / "cfg.toml")}
    if cfg:
        (tmp_path / "cfg.toml").write_text(cfg)
    return subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(proj), *args],
                          input=":model\n", env=env, capture_output=True, text=True, timeout=30)


def test_cli_model_from_config_and_flag_overrides(tmp_path):
    r = _run_cli(tmp_path, [], cfg='engine = "fake"\n[engines.fake]\nmodel = "large"\n')
    assert r.returncode == 0, r.stderr
    assert "engine: fake · model: large → fake-large" in r.stdout
    r = _run_cli(tmp_path, ["--model", "small"])
    assert "model: small → fake-small" in r.stdout


async def test_log_has_requested_and_actual_model(project, log):
    import json
    from twinloop.session import run_task

    eng = FakeEngine(PermissionGate(project, log), [Say("hi")])
    eng.set_model("large")
    evs = [e async for e in run_task(eng, "t", log)]
    assert evs[-1].model == "fake-large"
    recs = [json.loads(l) for l in log.path.read_text().splitlines()]
    task = next(r for r in recs if r["type"] == "task")
    done = next(r for r in recs if r.get("kind") == "done")
    assert task["requested_model"] == "large"
    assert done["model"] == "fake-large"
