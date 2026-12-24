import importlib.util
import logging
from types import SimpleNamespace
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from container import entrypoint

ROOT = Path(__file__).resolve().parent.parent


def test_commands_cover_every_bot_and_point_at_real_modules():
    assert set(entrypoint.COMMANDS) == {"dca", "balance", "db_scribe"}
    for module in entrypoint.COMMANDS.values():
        assert importlib.util.find_spec(module) is not None


@pytest.mark.parametrize("argv", [[], ["nope"], ["dca", "extra"], ["DCA"], [""]])
def test_bad_usage_exits_2_prints_usage_and_runs_nothing(argv, capsys):
    with patch.object(entrypoint.runpy, "run_module") as run_module:
        assert entrypoint.main(argv) == 2

    run_module.assert_not_called()
    err = capsys.readouterr().err
    assert "usage:" in err
    assert "dca" in err and "balance" in err


@pytest.mark.parametrize(
    "command, module",
    [("dca", "bots.dca.bot"), ("balance", "bots.balance.bot"), ("db_scribe", "bots.db_scribe.bot")],
)
def test_command_runs_the_matching_bot_as_main(command, module):
    with patch.object(entrypoint.runpy, "run_module") as run_module:
        assert entrypoint.main([command]) == 0

    run_module.assert_called_once_with(module, run_name="__main__")


def test_bot_exception_returns_1_and_is_logged(caplog):
    with patch.object(entrypoint.runpy, "run_module", side_effect=RuntimeError("boom")), \
            caplog.at_level(logging.ERROR, logger="container.entrypoint"):
        assert entrypoint.main(["dca"]) == 1

    assert "boom" in caplog.text
    assert entrypoint.EXPIRED_TOKEN_HINT not in caplog.text


@pytest.mark.parametrize(
    "message",
    [
        "invalid_client: refresh token invalid",
        "Refresh token authentication failed",
        "refresh_token_authentication_error",
    ],
)
def test_token_rejection_gets_a_plain_english_hint(message, caplog):
    with patch.object(entrypoint.runpy, "run_module", side_effect=RuntimeError(message)), \
            caplog.at_level(logging.ERROR, logger="container.entrypoint"):
        assert entrypoint.main(["balance"]) == 1

    assert entrypoint.EXPIRED_TOKEN_HINT in caplog.text


def test_bots_own_sys_exit_code_passes_straight_through():
    with patch.object(entrypoint.runpy, "run_module", side_effect=SystemExit(3)):
        with pytest.raises(SystemExit) as info:
            entrypoint.main(["dca"])

    assert info.value.code == 3


def test_running_the_module_with_no_command_exits_2():
    # Exercises the real `python -m container.entrypoint` wiring and exit code.
    result = subprocess.run(
        [sys.executable, "-m", "container.entrypoint"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "usage:" in result.stderr


def test_missing_config_is_reported_with_what_to_do_and_nothing_runs(caplog):
    with patch.object(entrypoint.importlib.util, "find_spec", return_value=None), \
            patch.object(entrypoint.runpy, "run_module") as run_module, \
            caplog.at_level(logging.ERROR, logger="container.entrypoint"):
        assert entrypoint.main(["dca"]) == 1

    run_module.assert_not_called()
    assert "config.py.example" in caplog.text
    assert "/app/bots/dca/config.py" in caplog.text


def test_a_config_that_is_a_directory_counts_as_missing(caplog):
    # A bind mount whose host file did not exist becomes an empty directory, which
    # Python sees as a namespace package with no file behind it (origin is None).
    namespace_package = type("Spec", (), {"origin": None})()

    with patch.object(entrypoint.importlib.util, "find_spec", return_value=namespace_package), \
            patch.object(entrypoint.runpy, "run_module") as run_module, \
            caplog.at_level(logging.ERROR, logger="container.entrypoint"):
        assert entrypoint.main(["balance"]) == 1

    run_module.assert_not_called()
    assert "balance" in caplog.text


def test_an_unwritable_log_location_is_explained_instead_of_crashing_on_import(caplog):
    # What an older config.py does inside the read-only image: LOG_PATH next to the code.
    old_style = SimpleNamespace(LOG_PATH="/nonexistent-readonly-folder/dca_bot.log")

    with patch.object(entrypoint.importlib, "import_module", return_value=old_style), \
            patch.object(entrypoint.runpy, "run_module") as run_module, \
            caplog.at_level(logging.ERROR, logger="container.entrypoint"):
        assert entrypoint.main(["dca"]) == 1

    run_module.assert_not_called()
    assert "SCHWAB_LOG_DIR" in caplog.text
    assert "/nonexistent-readonly-folder/dca_bot.log" in caplog.text


def test_a_writable_log_location_lets_the_bot_run(tmp_path):
    config = SimpleNamespace(LOG_PATH=str(tmp_path / "dca_bot.log"))

    with patch.object(entrypoint.importlib, "import_module", return_value=config), \
            patch.object(entrypoint.runpy, "run_module") as run_module:
        assert entrypoint.main(["dca"]) == 0

    run_module.assert_called_once()


def test_a_config_without_log_path_is_not_blocked():
    with patch.object(entrypoint.importlib, "import_module", return_value=SimpleNamespace()), \
            patch.object(entrypoint.runpy, "run_module") as run_module:
        assert entrypoint.main(["balance"]) == 0

    run_module.assert_called_once()


def test_the_expired_token_hint_gives_the_current_command():
    assert "python3 -m config.setup_schwab_auth_token" in entrypoint.EXPIRED_TOKEN_HINT
