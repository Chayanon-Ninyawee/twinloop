import pytest

from twinloop.auth import OVERRIDE_VARS, AuthError, preflight


@pytest.mark.parametrize("var", OVERRIDE_VARS)
def test_stops_when_key_present_without_leaking_value(var):
    with pytest.raises(AuthError) as ei:
        preflight({var: "sk-ant-SECRET-VALUE"}, which=lambda _: "/usr/bin/claude")
    assert var in str(ei.value)
    assert "SECRET" not in str(ei.value)


def test_empty_value_still_counts_as_set():
    with pytest.raises(AuthError):
        preflight({"ANTHROPIC_API_KEY": ""}, which=lambda _: "/usr/bin/claude")


def test_missing_cli():
    with pytest.raises(AuthError, match="not found"):
        preflight({}, which=lambda _: None)


def test_ok():
    assert str(preflight({"HOME": "/h"}, which=lambda _: "/x/claude").cli_path) == "/x/claude"
