"""Tests for deploy/ugos/run-bot.sh, using a stand-in `docker` that records its arguments."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "ugos" / "run-bot.sh"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell"
)

IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.fixture
def layout(tmp_path):
    """A schwab-bots folder: repo/bots/<bot>/config.py, schwab.env, data/, plus a fake docker."""
    base = tmp_path / "schwab-bots"
    for bot in ("dca", "balance"):
        (base / "repo" / "bots" / bot).mkdir(parents=True)
        (base / "repo" / "bots" / bot / "config.py").write_text("DRY_RUN = True\n")
    (base / "data" / "tokens").mkdir(parents=True)
    (base / "data" / "logs").mkdir()
    (base / "schwab.env").write_text("SCHWAB_API_KEY=k\n")

    calls = tmp_path / "docker_calls.txt"
    fake = tmp_path / "docker"
    fake.write_text('#!/bin/sh\necho "$@" >> "%s"\n' % calls)
    fake.chmod(0o755)
    return base, fake, calls


def run(base, fake, *args):
    env = dict(os.environ, SCHWAB_BASE=str(base), DOCKER_BIN=str(fake))
    return subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("args", [[], ["evil"], ["dca; rm -rf /"], ["DCA"]])
def test_rejects_anything_but_the_two_bot_names_without_calling_docker(layout, args):
    base, fake, calls = layout

    result = run(base, fake, *args)

    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert not calls.exists()


def test_refuses_when_the_bots_config_is_missing_instead_of_letting_docker_make_a_directory(layout):
    base, fake, calls = layout
    (base / "repo" / "bots" / "dca" / "config.py").unlink()

    result = run(base, fake, "dca")

    assert result.returncode == 1
    assert "config.py.example" in result.stderr
    assert not calls.exists()


def test_a_config_that_is_a_directory_is_also_refused(layout):
    base, fake, calls = layout
    cfg = base / "repo" / "bots" / "dca" / "config.py"
    cfg.unlink()
    cfg.mkdir()

    assert run(base, fake, "dca").returncode == 1
    assert not calls.exists()


@pytest.mark.skipif(not IS_ROOT, reason="needs the token folder to be owned by root")
def test_refuses_to_run_the_container_as_root(layout):
    base, fake, calls = layout   # created by root here, so root owns data/tokens

    result = run(base, fake, "dca")

    assert result.returncode == 1
    assert "owned by root" in result.stderr
    assert not calls.exists()


@pytest.mark.skipif(IS_ROOT, reason="the token folder would be root-owned, which the script refuses")
@pytest.mark.parametrize("bot", ["dca", "balance"])
def test_runs_the_right_bot_with_its_own_config_and_the_token_folder_owner(layout, bot):
    base, fake, calls = layout

    result = run(base, fake, bot)

    assert result.returncode == 0, result.stderr
    command = calls.read_text()
    owner = f"{os.getuid()}:{os.getgid()}"
    assert f"--user {owner}" in command
    assert f"-v {base}/repo/bots/{bot}/config.py:/app/bots/{bot}/config.py:ro" in command
    assert f"-v {base}/data/tokens:/data/tokens" in command
    assert command.split()[-2:] == ["schwab-bots:latest", bot]
    assert "--rm" in command and "--cap-drop=all" in command
