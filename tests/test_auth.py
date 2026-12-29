import pytest

from twinloop.auth import OVERRIDE_VARS, STOP, AuthError, notice, preflight
from twinloop.config import ConfigError, load_config

CLI = lambda _: "/usr/bin/claude"  # noqa: E731


@pytest.mark.parametrize("var", OVERRIDE_VARS)
def test_a_key_or_token_is_used_and_named_without_its_value(var):
    info = preflight({var: "sk-ant-SECRET-VALUE"}, which=CLI)
    assert info.found == (var,) and str(info.cli_path) == "/usr/bin/claude"
    line = notice(info.found)
    assert var in line and "not with the login it saved" in line and '[auth] env = "stop"' in line
    assert "SECRET" not in line and "SECRET" not in repr(info)
    assert ("billed for each use" in line) == (var == "ANTHROPIC_API_KEY")


@pytest.mark.parametrize("var", OVERRIDE_VARS)
def test_your_setting_stops_when_one_is_set_without_leaking_the_value(var):
    with pytest.raises(AuthError) as ei:
        preflight({var: "sk-ant-SECRET-VALUE"}, which=CLI, on_env=STOP)
    assert var in str(ei.value) and '[auth] env = "stop"' in str(ei.value)
    assert "SECRET" not in str(ei.value)


def test_empty_value_still_counts_as_set():
    assert preflight({"ANTHROPIC_API_KEY": ""}, which=CLI).found == ("ANTHROPIC_API_KEY",)
    with pytest.raises(AuthError):
        preflight({"ANTHROPIC_API_KEY": ""}, which=CLI, on_env=STOP)


def test_anything_but_a_clear_use_stops():
    with pytest.raises(AuthError):
        preflight({"ANTHROPIC_API_KEY": "x"}, which=CLI, on_env="")


def test_missing_cli():
    with pytest.raises(AuthError, match="not found"):
        preflight({}, which=lambda _: None)


def test_ok_and_no_line_without_a_key():
    info = preflight({"HOME": "/h"}, which=lambda _: "/x/claude")
    assert str(info.cli_path) == "/x/claude" and info.found == () and notice(info.found) == ""
    assert preflight({"HOME": "/h"}, which=CLI, on_env=STOP).found == ()  # the setting stops nothing without one


def test_the_setting_is_read_from_your_config(tmp_path):
    f = tmp_path / "config.toml"
    assert load_config(f).on_env == "use"
    f.write_text("engine = \"fake\"\n")
    assert load_config(f).on_env == "use"
    f.write_text("[auth]\nenv = \"stop\"\n")
    assert load_config(f).on_env == "stop"
    for text, word in (("[auth]\nenv = \"no\"\n", "[auth] env = no: it must be"), ("[auth]\nenv = true\n", "it must be"),
                       ("[auth]\nkey = \"stop\"\n", "unknown auth setting(s): key (there is: env)"), ("auth = 3\n", "[auth] must be a table")):
        f.write_text(text)
        with pytest.raises(ConfigError) as ei:
            load_config(f)
        assert word in str(ei.value)
