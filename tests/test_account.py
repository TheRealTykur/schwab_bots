from unittest.mock import Mock, patch

import pytest

from support import accounts as account


def test_get_hash_uses_configured_hash_without_api_call():
    client = Mock()

    assert account.get_hash(client, "configured-hash") == "configured-hash"
    client.get_account_numbers.assert_not_called()


def test_get_hash_uses_first_account_when_not_configured():
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = [
        {"accountNumber": "123", "hashValue": "hash-123"},
        {"accountNumber": "456", "hashValue": "hash-456"},
    ]
    log = Mock()

    assert account.get_hash(client, "", log) == "hash-123"
    log.warning.assert_called_once()


def test_get_hash_does_not_warn_for_single_account():
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = [
        {"accountNumber": "123", "hashValue": "hash-123"},
    ]
    log = Mock()

    assert account.get_hash(client, "", log) == "hash-123"
    log.warning.assert_not_called()


def test_get_hash_raises_when_no_accounts():
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = []

    with pytest.raises(RuntimeError, match="No linked Schwab accounts"):
        account.get_hash(client)


def test_get_client_uses_master_config():
    with patch.object(account.master_config, "API_KEY", "api-key"),          patch.object(account.master_config, "APP_SECRET", "app-secret"),          patch.object(account, "easy_client", return_value="client") as easy_client:
        assert account.get_client() == "client"

    easy_client.assert_called_once_with(
        api_key="api-key",
        app_secret="app-secret",
        callback_url=account.master_config.CALLBACK_URL,
        token_path=account.master_config.TOKEN_PATH,
    )


def _client_config():
    return patch.object(account.master_config, "API_KEY", "api-key"), \
        patch.object(account.master_config, "APP_SECRET", "app-secret")


def test_get_client_in_no_login_mode_only_loads_the_token(monkeypatch):
    monkeypatch.setenv("SCHWAB_NO_LOGIN", "1")
    key, secret = _client_config()

    with key, secret, \
            patch.object(account, "easy_client") as easy_client, \
            patch.object(account, "client_from_token_file", return_value="client") as from_file:
        assert account.get_client() == "client"

    easy_client.assert_not_called()
    from_file.assert_called_once_with(
        token_path=account.master_config.TOKEN_PATH,
        api_key="api-key",
        app_secret="app-secret",
    )


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", " 1 "])
def test_no_login_flag_accepts_common_truthy_values(monkeypatch, value):
    monkeypatch.setenv("SCHWAB_NO_LOGIN", value)
    key, secret = _client_config()

    with key, secret, \
            patch.object(account, "easy_client") as easy_client, \
            patch.object(account, "client_from_token_file", return_value="client"):
        account.get_client()

    easy_client.assert_not_called()


@pytest.mark.parametrize("value", ["", "0", "false", "no"])
def test_get_client_keeps_default_login_behaviour_unless_flag_is_on(monkeypatch, value):
    monkeypatch.setenv("SCHWAB_NO_LOGIN", value)
    key, secret = _client_config()

    with key, secret, \
            patch.object(account, "easy_client", return_value="client") as easy_client, \
            patch.object(account, "client_from_token_file") as from_file:
        assert account.get_client() == "client"

    easy_client.assert_called_once()
    from_file.assert_not_called()


def test_no_login_mode_missing_token_gives_an_actionable_error(monkeypatch):
    monkeypatch.setenv("SCHWAB_NO_LOGIN", "1")
    key, secret = _client_config()

    with key, secret, \
            patch.object(account, "client_from_token_file", side_effect=FileNotFoundError("nope")):
        with pytest.raises(RuntimeError, match="config.setup_schwab_auth_token"):
            account.get_client()


def test_no_login_mode_still_requires_credentials(monkeypatch):
    monkeypatch.setenv("SCHWAB_NO_LOGIN", "1")

    with patch.object(account.master_config, "API_KEY", ""), \
            patch.object(account.master_config, "APP_SECRET", ""), \
            patch.object(account, "client_from_token_file") as from_file:
        with pytest.raises(RuntimeError, match="SCHWAB_API_KEY"):
            account.get_client()

    from_file.assert_not_called()

