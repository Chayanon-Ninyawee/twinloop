"""Earlier auto-compaction: thresholds, pins, the Repl flow, the SDK command."""

import io
from pathlib import Path

import pytest

from tests.test_ui import scripted
from twinloop import memory as M
from twinloop.compaction import PINS_MAX, ContextConfig, pins
from twinloop.engines.fake import FakeEngine, Say
from twinloop.events import Usage
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.ui import Repl


def test_threshold_is_200k_or_a_share_of_small_windows():
    c = ContextConfig()
    assert c.threshold(1_000_000) == 200_000 and c.threshold(200_000) == 160_000 and c.threshold(None) == 200_000
    assert c.due(200_000, 1_000_000) and not c.due(199_999, 1_000_000) and not c.due(None, None)
    assert not ContextConfig(auto=False).due(10**6, 10**6)


@pytest.mark.parametrize("bad", [{"compact_at_tokens": 100}, {"compact_at": 1.5}, {"auto": "y"}, {"x": 1},
                                 {"compact_at_tokens": True}])
def test_config_validation(bad):
    with pytest.raises(ValueError):
        ContextConfig.parse(bad, "c")
    assert ContextConfig.parse({"compact_at_tokens": 300_000}, "c").compact_at_tokens == 300_000


def test_pins_keep_first_and_latest_verbatim():
    text = pins(["never push to main", "b" * 100, "use uv, not pip"])
    assert "never push to main" in text and "use uv, not pip" in text and "verbatim" in text
    many = pins(["FIRST RULE"] + ["x" * 3000] * 10 + ["LATEST"])
    assert "FIRST RULE" in many and "LATEST" in many and "left out" in many and len(many) < PINS_MAX + 1500
    assert pins([]) == ""


class BigContext(FakeEngine):
    """Reports a context of `tokens` after each run."""

    def __init__(self, gate, tokens):
        super().__init__(gate, [Say("ok")])
        self.tokens = tokens
        self.sent: list[str] = []

    def run(self, task):
        self.sent.append(task)
        inner = super().run(task)

        async def gen():
            async for ev in inner:
                if isinstance(ev, Usage):
                    ev = Usage(input_tokens=1, output_tokens=1, context_tokens=self.tokens, context_window=1_000_000)
                yield ev
        return gen()


async def _repl(project, log, eng, lines, memory=None):
    out = io.StringIO()
    await Repl(eng, log, PlainInput(scripted(lines)), out, gate=eng.gate, memory=memory).loop()
    return out.getvalue()


async def test_compacts_after_a_task_past_200k_with_memory_checkpoint(project, log, tmp_path):
    store = M.Store.for_project(project, state=tmp_path / "st")
    eng = BigContext(PermissionGate(project, log), 210_000)
    text = await _repl(project, log, eng, ["never touch prod", "next task"], memory=store)
    assert eng.compactions and "verbatim" in eng.compactions[0]
    assert eng.sent[1].startswith("twinloop: the conversation is about to be compacted")
    assert "never touch prod" in eng.sent[2] and eng.sent[2].endswith("next task")  # pins go along once
    assert "context compacted" in text and "saving to memory" in text
    if len(eng.sent) > 4:
        assert "never touch prod" not in eng.sent[4]


async def test_no_compaction_below_threshold(project, log):
    eng = BigContext(PermissionGate(project, log), 150_000)
    await _repl(project, log, eng, ["a", "b"])
    assert eng.compactions == [] and eng.sent == ["a", "b"]


async def test_manual_compact_without_memory_skips_checkpoint(project, log):
    eng = BigContext(PermissionGate(project, log), 1000)
    text = await _repl(project, log, eng, ["rule one", ":compact", "go"])
    assert len(eng.compactions) == 1 and len(eng.sent) == 2 and "rule one" in eng.sent[1]
    assert "nothing to compact" not in text


async def test_compaction_is_not_in_transcripts(project, log, tmp_path):
    from twinloop.transcript import load_turns

    eng = BigContext(PermissionGate(project, log), 210_000)
    store = M.Store.for_project(project, state=tmp_path / "st")
    await _repl(project, log, eng, ["first", "second"], memory=store)
    log.close()
    turns = load_turns(log.path.parent, eng.conversation_id)
    assert [t.task for t in turns] == ["first", "second"]


async def test_sdk_compact_sends_the_builtin_command(project, log):
    from tests.test_claude_sdk_engine import FakeClient
    from twinloop.engines.claude_sdk import ClaudeSDKEngine
    from twinloop.session import run_task

    FakeClient.prompts = []
    eng = ClaudeSDKEngine(PermissionGate(project, log, approval_timeout=5), project, cli_path=Path("/usr/bin/claude"),
                          client_factory=FakeClient)
    eng.order_wait = 0
    eng.compact_window = 300_000
    async for ev in run_task(eng, "keep  the\nrules", log, kind="compact"):
        if hasattr(ev, "deny") and hasattr(ev, "approve"):
            ev.deny()
    await eng.close()
    assert FakeClient.prompts == ["/compact keep the rules"]
    assert eng.build_options().env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "300000"
