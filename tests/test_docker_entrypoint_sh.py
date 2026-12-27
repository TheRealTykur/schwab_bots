"""
Tests for container/docker-entrypoint.sh: the shell wrapper that optionally
sources a mounted env file before running the bot. Runs the real script
through a real `sh`, with the actual Python entrypoint swapped for a stand-in
that reports what it received -- these are not just read-throughs of the
shell logic.
"""

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "container" / "docker-entrypoint.sh"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell"
)


@pytest.fixture
def runner(tmp_path):
    """
    Returns run(env_file_text_or_None, extra_env, *args) -> CompletedProcess.
    Swaps the script's final `exec python -m container.entrypoint` for a
    stand-in that prints the args it got and its SCHWAB_/MY_-prefixed
    environment, so assertions can check both without a real schwab-py.
    """
    stub = tmp_path / "python"
    stub.write_text(
        "#!/bin/sh\n"
        'echo "ARGS:$*"\n'
        "env | grep -E '^(SCHWAB_|MY_|ALREADY_)' | sort\n"
    )
    stub.chmod(0o755)

    wrapped = tmp_path / "entrypoint_under_test.sh"
    wrapped.write_text(
        SCRIPT.read_text().replace(
            "exec python -m container.entrypoint", f"exec {stub}"
        )
    )
    wrapped.chmod(0o755)

    def run(env_file_text, extra_env, *args):
        env_file = tmp_path / "schwab.env"
        base_env = {"PATH": os.environ["PATH"]}
        if env_file_text is not None:
            env_file.write_text(textwrap.dedent(env_file_text))
            base_env["SCHWAB_ENV_FILE"] = str(env_file)
        else:
            base_env["SCHWAB_ENV_FILE"] = str(tmp_path / "does-not-exist.env")
        base_env.update(extra_env)
        return subprocess.run(
            ["sh", str(wrapped), *args], env=base_env, capture_output=True, text=True
        )

    return run


def test_loads_plain_key_value_pairs(runner):
    result = runner("SCHWAB_API_KEY=abc123\nSCHWAB_APP_SECRET=xyz789\n", {}, "dca")
    assert "SCHWAB_API_KEY=abc123" in result.stdout
    assert "SCHWAB_APP_SECRET=xyz789" in result.stdout
    assert "ARGS:dca" in result.stdout


def test_skips_comments_and_blank_lines(runner):
    result = runner("# a comment\n\nSCHWAB_API_KEY=abc123\n", {}, "dca")
    assert "SCHWAB_API_KEY=abc123" in result.stdout
    assert not any(line.startswith("#") for line in result.stdout.splitlines())


def test_strips_export_prefix(runner):
    result = runner("export SCHWAB_API_KEY=abc123\n", {}, "dca")
    assert "SCHWAB_API_KEY=abc123" in result.stdout


@pytest.mark.parametrize("quote", ['"', "'"])
def test_strips_matching_quotes(runner, quote):
    result = runner(f"SCHWAB_API_KEY={quote}quoted-value{quote}\n", {}, "dca")
    assert "SCHWAB_API_KEY=quoted-value" in result.stdout


def test_a_real_env_var_is_never_overridden_by_the_file(runner):
    result = runner(
        "SCHWAB_API_KEY=from-the-file\n", {"SCHWAB_API_KEY": "from-real-env"}, "dca"
    )
    assert "SCHWAB_API_KEY=from-real-env" in result.stdout
    assert "from-the-file" not in result.stdout


def test_malformed_lines_are_skipped_without_failing(runner):
    result = runner("no equals sign here\nSCHWAB_API_KEY=survives\n", {}, "dca")
    assert result.returncode == 0
    assert "SCHWAB_API_KEY=survives" in result.stdout


def test_missing_env_file_is_a_silent_noop(runner):
    result = runner(None, {}, "dca", "extra-arg")
    assert result.returncode == 0
    assert "ARGS:dca extra-arg" in result.stdout
    assert result.stderr == ""


def test_arguments_pass_through_untouched(runner):
    result = runner("SCHWAB_API_KEY=abc123\n", {}, "balance")
    assert "ARGS:balance" in result.stdout


def test_empty_value_is_accepted(runner):
    result = runner("SCHWAB_CALLBACK_URL=\n", {}, "dca")
    assert "SCHWAB_CALLBACK_URL=" in result.stdout


def test_the_default_env_file_path_is_under_the_mounted_data_folder():
    # SCHWAB_ENV_FILE is a test-only override; the shipped default must point
    # at the same /data folder the token and logs are mounted under.
    assert 'ENV_FILE="${SCHWAB_ENV_FILE:-/data/schwab.env}"' in SCRIPT.read_text()
