"""Tests for the host-side login scripts in config/ (setup_schwab_auth_token, list_accounts)."""

import os
import stat
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from config import list_accounts
from config import setup_schwab_auth_token as setup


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


CALLBACK = "https://127.0.0.1:8182"


# ------------------------------------------------------- setup: token install

def test_create_token_installs_the_new_token_and_reports_accounts(tmp_path, monkeypatch):
    token = tmp_path / "tokens" / "schwab_token.json"
    token.parent.mkdir()
    token.write_text("OLD-TOKEN")
    monkeypatch.setattr(setup, "client_from_login_flow", fake_login())

    count = setup.create_token(False, token, "key", "secret", CALLBACK)

    assert count == 2
    assert token.read_text() == "NEW-TOKEN"
    assert not list(token.parent.glob("*.new")), "temp file must not be left behind"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_installed_token_is_private_to_the_user(tmp_path, monkeypatch):
    token = tmp_path / "tokens" / "schwab_token.json"
    monkeypatch.setattr(setup, "client_from_login_flow", fake_login())

    setup.create_token(False, token, "key", "secret", CALLBACK)

    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert stat.S_IMODE(token.parent.stat().st_mode) == 0o700


def test_failed_login_leaves_the_existing_token_untouched(tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")
    monkeypatch.setattr(setup, "client_from_login_flow", fake_login(fail=True))

    with pytest.raises(RuntimeError, match="abandoned"):
        setup.create_token(False, token, "key", "secret", CALLBACK)

    assert token.read_text() == "OLD-TOKEN"
    assert not list(tmp_path.glob("*.new"))


def _responding_with(status_code):
    """A client whose get_account_numbers() fails with a given HTTP status,
    using an exception shaped like httpx's (a .response.status_code)."""
    client = Mock()
    error = Exception(f"HTTP {status_code}")
    error.response = Mock(status_code=status_code)
    client.get_account_numbers.return_value.raise_for_status.side_effect = error
    return client


@pytest.mark.parametrize("status_code", [401, 403])
def test_a_rejected_token_is_never_installed_and_is_not_retried(tmp_path, monkeypatch, status_code):
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")
    client = _responding_with(status_code)

    def login(api_key, app_secret, callback_url, token_path):
        Path(token_path).write_text("BAD-TOKEN")
        return client

    monkeypatch.setattr(setup, "client_from_login_flow", login)
    monkeypatch.setattr(setup, "VERIFY_RETRY_DELAY_SECONDS", 0)

    with pytest.raises(Exception, match=str(status_code)):
        setup.create_token(False, token, "key", "secret", CALLBACK)

    assert token.read_text() == "OLD-TOKEN"
    assert client.get_account_numbers.call_count == 1, "401/403 must not be retried"


def test_a_persistent_5xx_installs_the_token_anyway_after_retrying(tmp_path, monkeypatch):
    # The login itself worked; only the verification call can't get through.
    # Throwing the new token away over a server hiccup is worse than keeping
    # an unverified-but-real token, so this must still install it.
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")
    client = _responding_with(503)

    def login(api_key, app_secret, callback_url, token_path):
        Path(token_path).write_text("NEW-TOKEN")
        return client

    monkeypatch.setattr(setup, "client_from_login_flow", login)
    monkeypatch.setattr(setup, "VERIFY_RETRY_DELAY_SECONDS", 0)

    count = setup.create_token(False, token, "key", "secret", CALLBACK)

    assert token.read_text() == "NEW-TOKEN"
    assert count == "?"
    assert client.get_account_numbers.call_count == setup.VERIFY_RETRIES


def test_verification_recovers_within_the_retry_budget(tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    token.write_text("OLD-TOKEN")
    attempts = {"n": 0}

    def get_account_numbers():
        attempts["n"] += 1
        result = Mock()
        if attempts["n"] < 2:
            result.raise_for_status.side_effect = _responding_with(503).get_account_numbers.return_value.raise_for_status.side_effect
        else:
            result.raise_for_status.side_effect = None
            result.json.return_value = [{}, {}, {}]
        return result

    def login(api_key, app_secret, callback_url, token_path):
        Path(token_path).write_text("NEW-TOKEN")
        client = Mock()
        client.get_account_numbers.side_effect = get_account_numbers
        return client

    monkeypatch.setattr(setup, "client_from_login_flow", login)
    monkeypatch.setattr(setup, "VERIFY_RETRY_DELAY_SECONDS", 0)

    count = setup.create_token(False, token, "key", "secret", CALLBACK)

    assert token.read_text() == "NEW-TOKEN"
    assert count == 3
    assert attempts["n"] == 2


def test_manual_flag_uses_the_copy_paste_flow(tmp_path, monkeypatch):
    browser, manual = fake_login(), fake_login()
    monkeypatch.setattr(setup, "client_from_login_flow", browser)
    monkeypatch.setattr(setup, "client_from_manual_flow", manual)

    setup.create_token(True, tmp_path / "t.json", "key", "secret", CALLBACK)

    assert manual.calls and not browser.calls


def test_login_is_given_a_temp_path_not_the_live_token(tmp_path, monkeypatch):
    token = tmp_path / "schwab_token.json"
    login = fake_login()
    monkeypatch.setattr(setup, "client_from_login_flow", login)

    setup.create_token(False, token, "key", "secret", CALLBACK)

    assert login.calls[0]["token_path"] == str(token) + ".new"


# ------------------------------------------------------------ setup: main()

def test_setup_main_requires_credentials(capsys):
    with patch.object(setup.master_config, "API_KEY", ""), \
            patch.object(setup.master_config, "APP_SECRET", ""), \
            patch.object(setup, "create_token") as create_token:
        assert setup.main([]) == 1

    create_token.assert_not_called()
    assert "SCHWAB_API_KEY" in capsys.readouterr().err


def test_setup_main_installs_to_the_configured_token_path_and_shows_expiry(capsys):
    with patch.object(setup.master_config, "API_KEY", "k"), \
            patch.object(setup.master_config, "APP_SECRET", "s"), \
            patch.object(setup, "create_token", return_value=1) as create_token:
        assert setup.main(["--manual"]) == 0

    manual, token_path, api_key, app_secret, callback = create_token.call_args.args
    assert manual is True
    assert token_path == Path(setup.master_config.TOKEN_PATH)
    assert (api_key, app_secret) == ("k", "s")
    out = capsys.readouterr().out
    assert "1 linked account" in out and "7 days" in out


def test_setup_main_defaults_to_the_browser_flow():
    with patch.object(setup.master_config, "API_KEY", "k"), \
            patch.object(setup.master_config, "APP_SECRET", "s"), \
            patch.object(setup, "create_token", return_value=1) as create_token:
        setup.main([])

    assert create_token.call_args.args[0] is False


# ------------------------------------------------------------ list_accounts

def test_list_accounts_requires_credentials(capsys):
    with patch.object(list_accounts.master_config, "API_KEY", ""), \
            patch.object(list_accounts.master_config, "APP_SECRET", ""):
        assert list_accounts.main() == 1

    assert "SCHWAB_API_KEY" in capsys.readouterr().err


def test_list_accounts_never_starts_a_login_when_the_token_is_missing(capsys):
    with patch.object(list_accounts.master_config, "API_KEY", "k"), \
            patch.object(list_accounts.master_config, "APP_SECRET", "s"), \
            patch.object(list_accounts, "client_from_token_file", side_effect=FileNotFoundError("nope")):
        assert list_accounts.main() == 1

    assert "config.setup_schwab_auth_token" in capsys.readouterr().err


def test_list_accounts_prints_number_hash_and_cash(capsys):
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = [
        {"accountNumber": "111", "hashValue": "HASH-111"},
        {"accountNumber": "222", "hashValue": "HASH-222"},
    ]
    client.get_account.return_value.status_code = 200
    client.get_account.return_value.json.return_value = {
        "securitiesAccount": {"currentBalances": {"cashBalance": 42.5}}
    }

    with patch.object(list_accounts.master_config, "API_KEY", "k"), \
            patch.object(list_accounts.master_config, "APP_SECRET", "s"), \
            patch.object(list_accounts, "client_from_token_file", return_value=client):
        assert list_accounts.main() == 0

    out = capsys.readouterr().out
    assert "Found 2 linked account(s)" in out
    assert "HASH-111" in out and "HASH-222" in out and "42.5" in out


def test_list_accounts_says_so_when_nothing_is_linked(capsys):
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = []

    with patch.object(list_accounts.master_config, "API_KEY", "k"), \
            patch.object(list_accounts.master_config, "APP_SECRET", "s"), \
            patch.object(list_accounts, "client_from_token_file", return_value=client):
        assert list_accounts.main() == 0

    assert "No linked accounts" in capsys.readouterr().out
