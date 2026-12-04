"""Tests for the standalone host-side tools in deploy/tools."""

import importlib.util
import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "deploy" / "tools"


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"deploy_tool_{name}", TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def setup_tool():
    return load_tool("setup_schwab_auth_token")


@pytest.fixture
def list_tool():
    return load_tool("list_accounts")


def fake_login(token_text="NEW-TOKEN", accounts=2, fail=False):
    """A stand-in for client_from_login_flow / client_from_manual_flow that
    writes a token file where it is told to, like the real one."""
    calls = []

    def login(api_key, app_secret, callback_url, token_path):
        calls.append({"token_path": token_path, "callback_url": callback_url})
        if fail:
            Path(token_path).write_text("half-written")
            raise RuntimeError("login abandoned")
        Path(token_path).write_text(token_text)
        client = Mock()
        client.get_account_numbers.return_value.json.return_value = [{}] * accounts
        return client

    login.calls = calls
    return login


# ------------------------------------------------------------------ env files

@pytest.mark.parametrize("tool", ["setup_tool", "list_tool"])
def test_env_file_parser_handles_export_quotes_comments_and_no_override(
    tool, request, tmp_path, monkeypatch
):
    module = request.getfixturevalue(tool)
    env_file = tmp_path / "schwab.env"
    env_file.write_text(
        "# a comment\n"
        "\n"
        "export SCHWAB_API_KEY=\"abc\"\n"
        "SCHWAB_APP_SECRET='xyz'\n"
        "SCHWAB_CALLBACK_URL=https://127.0.0.1:8182\n"
        "ALREADY_SET=from-file\n"
        "not a valid line\n"
    )
    monkeypatch.setattr(os, "environ", {"ALREADY_SET": "from-shell"})

    module.load_env_file(env_file)

    assert os.environ["SCHWAB_API_KEY"] == "abc"
    assert os.environ["SCHWAB_APP_SECRET"] == "xyz"
    assert os.environ["SCHWAB_CALLBACK_URL"] == "https://127.0.0.1:8182"
    assert os.environ["ALREADY_SET"] == "from-shell"


@pytest.mark.parametrize("tool", ["setup_tool", "list_tool"])
def test_missing_env_file_is_not_an_error(tool, request, tmp_path):
    request.getfixturevalue(tool).load_env_file(tmp_path / "nope.env")


@pytest.mark.parametrize("tool", ["setup_tool", "list_tool"])
def test_token_path_defaults_next_to_the_host_layout(tool, request, monkeypatch):
    module = request.getfixturevalue(tool)
    monkeypatch.setattr(os, "environ", {})

    assert module.resolve_token_path() == TOOLS.parent / "data" / "tokens" / "schwab_token.json"

    monkeypatch.setattr(os, "environ", {"SCHWAB_TOKEN_PATH": "/elsewhere/token.json"})
    assert module.resolve_token_path() == Path("/elsewhere/token.json")


# ------------------------------------------------------- setup: token install

def test_create_token_installs_the_new_token_and_reports_accounts(setup_tool, tmp_path, monkeypatch):
    token = tmp_path / "tokens" / "schwab_token.json"
    token.parent.mkdir()
    token.write_text("OLD-TOKEN")
    login = fake_login()
    monkeypatch.setattr(setup_tool, "client_from_login_flow", login)

    count = setup_tool.create_token(False, token, "key", "secret", "https://127.0.0.1:8182")

    assert count == 2
    assert token.read_text() == "NEW-TOKEN"
    assert not list(token.parent.glob("*.new")), "temp file must not be left behind"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_installed_token_is_private_to_the_user(setup_tool, tmp_path, monkeypatch):
    token = tmp_path / "tokens" / "schwab_token.json"
    monkeypatch.setattr(setup_tool, "client_from_login_flow", fake_login())

    setup_tool.create_token(False, token, "key", "secret", "https://127.0.0.1:8182")

    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert stat.S_IMODE(token.parent.stat().st_mode) == 0o700


def test_failed_login_leaves_the_existing_token_untouched(setup_tool, tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")
    monkeypatch.setattr(setup_tool, "client_from_login_flow", fake_login(fail=True))

    with pytest.raises(RuntimeError, match="abandoned"):
        setup_tool.create_token(False, token, "key", "secret", "https://127.0.0.1:8182")

    assert token.read_text() == "OLD-TOKEN"
    assert not list(tmp_path.glob("*.new"))


def test_a_token_that_fails_verification_is_never_installed(setup_tool, tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")

    def login(api_key, app_secret, callback_url, token_path):
        Path(token_path).write_text("BAD-TOKEN")
        client = Mock()
        client.get_account_numbers.return_value.raise_for_status.side_effect = RuntimeError("HTTP 401")
        return client

    monkeypatch.setattr(setup_tool, "client_from_login_flow", login)

    with pytest.raises(RuntimeError, match="401"):
        setup_tool.create_token(False, token, "key", "secret", "https://127.0.0.1:8182")

    assert token.read_text() == "OLD-TOKEN"


def test_manual_flag_uses_the_copy_paste_flow(setup_tool, tmp_path, monkeypatch):
    browser, manual = fake_login(), fake_login()
    monkeypatch.setattr(setup_tool, "client_from_login_flow", browser)
    monkeypatch.setattr(setup_tool, "client_from_manual_flow", manual)

    setup_tool.create_token(True, tmp_path / "t.json", "key", "secret", "https://127.0.0.1:8182")

    assert manual.calls and not browser.calls


def test_login_is_given_a_temp_path_not_the_live_token(setup_tool, tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    login = fake_login()
    monkeypatch.setattr(setup_tool, "client_from_login_flow", login)

    setup_tool.create_token(False, token, "key", "secret", "https://127.0.0.1:8182")

    assert login.calls[0]["token_path"] == str(token) + ".new"


# ------------------------------------------------------------ setup: main()

def test_setup_main_requires_credentials(setup_tool, monkeypatch, capsys):
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(setup_tool, "load_env_file", lambda path: None)

    assert setup_tool.main([]) == 1
    assert "SCHWAB_API_KEY" in capsys.readouterr().err


def test_setup_main_reports_success_and_the_expiry_reminder(setup_tool, monkeypatch, capsys):
    monkeypatch.setattr(os, "environ", {"SCHWAB_API_KEY": "k", "SCHWAB_APP_SECRET": "s"})
    monkeypatch.setattr(setup_tool, "load_env_file", lambda path: None)
    created = Mock(return_value=1)
    monkeypatch.setattr(setup_tool, "create_token", created)

    assert setup_tool.main(["--manual"]) == 0

    assert created.call_args.args[0] is True  # manual flag forwarded
    out = capsys.readouterr().out
    assert "1 linked account" in out and "7 days" in out


# ------------------------------------------------------------ list_accounts

def test_list_accounts_never_starts_a_login_when_the_token_is_missing(
    list_tool, monkeypatch, capsys
):
    monkeypatch.setattr(os, "environ", {"SCHWAB_API_KEY": "k", "SCHWAB_APP_SECRET": "s"})
    monkeypatch.setattr(list_tool, "load_env_file", lambda path: None)
    monkeypatch.setattr(
        list_tool, "client_from_token_file", Mock(side_effect=FileNotFoundError("nope"))
    )

    assert list_tool.main() == 1
    assert "setup_schwab_auth_token.py" in capsys.readouterr().err


def test_list_accounts_prints_number_hash_and_cash(list_tool, monkeypatch, capsys):
    monkeypatch.setattr(os, "environ", {"SCHWAB_API_KEY": "k", "SCHWAB_APP_SECRET": "s"})
    monkeypatch.setattr(list_tool, "load_env_file", lambda path: None)
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = [
        {"accountNumber": "111", "hashValue": "HASH-111"},
        {"accountNumber": "222", "hashValue": "HASH-222"},
    ]
    client.get_account.return_value.status_code = 200
    client.get_account.return_value.json.return_value = {
        "securitiesAccount": {"currentBalances": {"cashBalance": 42.5}}
    }
    monkeypatch.setattr(list_tool, "client_from_token_file", Mock(return_value=client))

    assert list_tool.main() == 0

    out = capsys.readouterr().out
    assert "Found 2 linked account(s)" in out
    assert "HASH-111" in out and "HASH-222" in out and "42.5" in out
