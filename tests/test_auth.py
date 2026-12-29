import pytest

from pathlib import Path

from twinloop.auth import ADDRESS, OVERRIDE_VARS, PROVIDER, SIGN_IN, STOP, AuthError, kind, notice, parse_sign_ins, pick, preflight, why_not_settable
from twinloop.config import ConfigError, load_config

CLI = lambda _: "/usr/bin/claude"  # noqa: E731


@pytest.mark.parametrize("var", OVERRIDE_VARS)
def test_a_key_or_token_is_used_and_named_without_its_value(var):
    info = preflight({var: "sk-ant-SECRET-VALUE"}, which=CLI)
    assert info.found == (var,) and str(info.cli_path) == "/usr/bin/claude"
    (line,) = notice(info.found)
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
    assert str(info.cli_path) == "/x/claude" and info.found == () and notice(info.found) == ()
    assert preflight({"HOME": "/h"}, which=CLI, on_env=STOP).found == ()  # the setting stops nothing without one


def test_the_setting_is_read_from_your_config(tmp_path):
    f = tmp_path / "config.toml"
    assert load_config(f).on_env == "use"
    f.write_text("engine = \"fake\"\n")
    assert load_config(f).on_env == "use"
    f.write_text("[auth]\nenv = \"stop\"\n")
    assert load_config(f).on_env == "stop"
    for text, word in (("[auth]\nenv = \"no\"\n", "[auth] env = no: it must be"), ("[auth]\nenv = true\n", "it must be"),
                       ("[auth]\nkey = \"stop\"\n", "unknown auth setting(s): key (there is: env"), ("auth = 3\n", "[auth] must be a table")):
        f.write_text(text)
        with pytest.raises(ConfigError) as ei:
            load_config(f)
        assert word in str(ei.value)


# -- another address or provider in the environment ------------------------------

def test_what_a_variable_changes_goes_by_the_form_of_its_name():
    for name in (*OVERRIDE_VARS, "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_AWS_API_KEY", "ANTHROPIC_FOUNDRY_AUTH_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
                 "ANTHROPIC_PROFILE", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_SOMETHING_NEW_API_KEY"):
        assert kind(name) == SIGN_IN, name
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_NEXT_YEAR_BASE_URL"):
        assert kind(name) == ADDRESS, name
    for name in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_A_NEW_ONE",
                 "CLAUDE_CODE_SKIP_BEDROCK_AUTH"):
        assert kind(name) == PROVIDER, name
    for name in ("HOME", "PATH", "ANTHROPIC_MODEL", "CLAUDE_CODE_USE_POWERSHELL_TOOL", "AWS_REGION", "HTTPS_PROXY", "MY_API_KEY"):
        assert kind(name) == "", name


def test_another_address_and_provider_are_named_one_line_for_each_kind_and_never_a_value():
    env = {"HOME": "/h", "ANTHROPIC_BASE_URL": "https://user:PASSWORD@gate.example", "CLAUDE_CODE_USE_BEDROCK": "1",
           "ANTHROPIC_API_KEY": "sk-SECRET", "AWS_REGION": "us-east-1"}
    info = preflight(env, which=CLI)
    assert info.found == ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK")
    key, address, provider = notice(info.found)
    assert key.startswith("ANTHROPIC_API_KEY is set: the claude CLI signs in with it") and "billed for each use" in key
    assert address.startswith("ANTHROPIC_BASE_URL is set: the claude CLI sends its requests to another address than Anthropic's.")
    assert provider.startswith("CLAUDE_CODE_USE_BEDROCK is set: the claude CLI uses another provider, billed there.")
    assert '[auth] env = "stop"' in provider and "stop" not in key + address  # said once
    text = " ".join((key, address, provider)) + repr(info)
    assert "PASSWORD" not in text and "gate.example" not in text and "SECRET" not in text


@pytest.mark.parametrize("var", ["ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_VERTEX", "ANTHROPIC_FOUNDRY_API_KEY"])
def test_your_setting_stops_for_these_too(var):
    with pytest.raises(AuthError, match=var):
        preflight({var: "x"}, which=CLI, on_env=STOP)


# -- named sign-ins in your config ------------------------------------------------

def test_a_sign_in_sets_the_clis_variables_for_the_projects_it_names(tmp_path):
    work, own = tmp_path / "work", tmp_path / "own"
    (work / "a" / "deep").mkdir(parents=True)
    own.mkdir()
    signs = parse_sign_ins({"env": "use",
                            "work": {"set": {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1"}, "projects": [str(work)]},
                            "gate": {"set": {"ANTHROPIC_BASE_URL": "https://gate.example"}, "projects": [str(work / "a")]},
                            "plain": {"default": True}}, "config.toml")
    assert [s.name for s in signs] == ["work", "gate", "plain"]
    assert pick(signs, work).env == {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1"}
    assert pick(signs, work / "a" / "deep").name == "gate"  # the nearest folder around it
    assert pick(signs, own).name == "plain" and pick(signs, own).env == {}
    assert pick(signs[:2], own) is None and pick((), work) is None  # none: the CLI as it is
    assert pick(signs, work).line() == 'sign-in "work" from your config sets for the claude CLI: CLAUDE_CODE_USE_BEDROCK, AWS_REGION'
    assert "gate.example" not in pick(signs, work / "a").line()


def test_a_sign_in_holds_no_key_and_nothing_but_the_clis_variables():
    for name, value, word in (
            ("ANTHROPIC_API_KEY", "sk-x", "stay in your environment"), ("ANTHROPIC_AUTH_TOKEN", "x", "stay in your environment"),
            ("CLAUDE_CODE_OAUTH_TOKEN", "x", "stay in your environment"), ("AWS_SECRET_ACCESS_KEY", "x", "stay in your environment"),
            ("AWS_BEARER_TOKEN_BEDROCK", "x", "stay in your environment"), ("ANTHROPIC_CUSTOM_HEADERS", "Authorization: x", "stay in your environment"),
            ("CLAUDE_CODE_CLIENT_CERT", "/x", "stay in your environment"),
            ("ANTHROPIC_BASE_URL", "https://me:pw@gate.example/v1", "a user or password in it is a secret"),
            ("PATH", "/evil", "sets only the claude CLI's variables"), ("LD_PRELOAD", "/evil.so", "sets only the claude CLI's variables"),
            ("CLAUDE_CODE_DISABLE_FILE_MENTIONS", "0", "sets only the claude CLI's variables"), ("GIT_DIR", "/x", "sets only"),
            ("ANTHROPIC_MODEL", "opus", "the model is [engines.claude] model"), ("anthropic_base_url", "x", "not a variable name"),
            ("ANTHROPIC_BASE_URL", 3, "must be text"), ("ANTHROPIC_BASE_URL", "a\nb", "must be text"), ("ANTHROPIC_BASE_URL", "", "must be text")):
        assert word in why_not_settable(name, value), name
        with pytest.raises(ValueError) as ei:
            parse_sign_ins({"w": {"set": {name: value}, "default": True}}, "config.toml")
        assert "config.toml: [auth.w]: set can't hold" in str(ei.value) and word in str(ei.value)
    for name, value in (("ANTHROPIC_BASE_URL", "https://gate.example/v1"), ("CLAUDE_CODE_USE_VERTEX", "1"), ("CLOUD_ML_REGION", "europe-west1"),
                        ("ANTHROPIC_VERTEX_PROJECT_ID", "p"), ("AWS_PROFILE", "work"), ("CLAUDE_CODE_SKIP_BEDROCK_AUTH", "1")):
        assert why_not_settable(name, value) == "", name


def test_wrong_sign_ins_are_refused_with_the_reason(tmp_path):
    ok = {"default": True}
    for auth, word in (({"env": ok}, "a sign-in's name is"), ({"a b": ok}, "a sign-in's name is"), ({"w": {"sets": {}, "default": True}}, "unknown setting(s): sets"),
                       ({"w": {"set": [1], "default": True}}, "set must be a table"), ({"w": {"projects": "~/x"}}, "projects must be a list"),
                       ({"w": {"default": "yes"}}, "default must be true or false"), ({"w": {"set": {}}}, "it never counts"),
                       ({"a": ok, "b": ok}, "only one sign-in can have default = true, not a, b")):
        with pytest.raises(ValueError) as ei:
            parse_sign_ins(auth, "config.toml")
        assert word in str(ei.value), auth
    both = parse_sign_ins({"a": {"projects": [str(tmp_path)]}, "b": {"projects": [str(tmp_path)]}}, "c")
    with pytest.raises(ValueError, match="the sign-ins a, b in your config name the same folder"):
        pick(both, tmp_path)
    assert parse_sign_ins(None, "c") == () and parse_sign_ins({"env": "stop"}, "c") == ()


def test_sign_ins_are_read_from_your_config(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text('[auth]\nenv = "stop"\n\n[auth.work]\nset = { CLAUDE_CODE_USE_BEDROCK = "1" }\nprojects = ["~/git/work"]\n')
    cfg = load_config(f)
    assert cfg.on_env == "stop" and [s.name for s in cfg.sign_ins] == ["work"]
    assert cfg.sign_ins[0].projects == (Path.home() / "git" / "work",)
    f.write_text('[auth.work]\nset = { ANTHROPIC_API_KEY = "sk-SECRET" }\ndefault = true\n')
    with pytest.raises(ConfigError) as ei:
        load_config(f)
    assert "stay in your environment" in str(ei.value) and "SECRET" not in str(ei.value)


def test_what_a_sign_in_sets_wins_over_the_environment_and_is_not_named_twice():
    info = preflight({"ANTHROPIC_BASE_URL": "https://old.example", "CLAUDE_CODE_USE_BEDROCK": "1"}, which=CLI)
    (line,) = notice(info.found, {"ANTHROPIC_BASE_URL": "https://gate.example"})
    assert line.startswith("CLAUDE_CODE_USE_BEDROCK is set") and "ANTHROPIC_BASE_URL" not in line


def test_a_project_file_cant_name_a_sign_in(tmp_path):
    """Where your code is sent is never a repository's to say: only config.py reads [auth]."""
    import twinloop

    src = Path(twinloop.__file__).parent
    for name in ("projectfile.py", "localfile.py", "projectdoors.py", "rules.py"):
        text = (src / name).read_text()
        assert "sign_in" not in text and "parse_sign_ins" not in text and "twinloop.auth" not in text and "import auth" not in text, name
