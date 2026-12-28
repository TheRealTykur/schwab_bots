"""
Guards for the container deployment files: the host config templates, the
Dockerfile, .dockerignore, the systemd units and the pinned requirements.
These are static checks (no container engine is needed); they exist so a later
edit to a bot or a deploy file cannot silently break a mounted-config run.
"""

import ast
import configparser
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
BOTS = ["dca", "balance"]


# ---------------------------------------------------------------- token path

def _token_path_with_env(extra_env):
    env = {k: v for k, v in os.environ.items() if k != "SCHWAB_TOKEN_PATH"}
    env.update(extra_env)
    result = subprocess.run(
        [sys.executable, "-c", "from config import master; print(master.TOKEN_PATH)"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def test_token_path_defaults_to_the_repo_location():
    assert _token_path_with_env({}) == str(ROOT / "config" / "tokens" / "schwab_token.json")


def test_token_path_can_be_pointed_at_a_mounted_volume():
    override = "/data/tokens/schwab_token.json"
    assert _token_path_with_env({"SCHWAB_TOKEN_PATH": override}) == override


def test_empty_token_path_override_falls_back_to_the_default():
    assert _token_path_with_env({"SCHWAB_TOKEN_PATH": ""}) == str(
        ROOT / "config" / "tokens" / "schwab_token.json"
    )


# ------------------------------------------------- config.py.example templates

def _assigned_names(path):
    tree = ast.parse(path.read_text())
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    names.add(target.id)
    return names


def _settings_read_by(bot):
    """Every `config.X` the bot reads (not master_config.X: that lives elsewhere)."""
    tree = ast.parse((ROOT / "bots" / bot / "bot.py").read_text())
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "config"
    }


def _example(bot):
    return ROOT / "bots" / bot / "config.py.example"


def _load_example(bot):
    """Execute the template the way Python would import config.py from its folder."""
    namespace = {"__file__": str(ROOT / "bots" / bot / "config.py")}
    exec(compile(_example(bot).read_text(), f"{bot}_config.py.example", "exec"), namespace)
    return namespace


@pytest.mark.parametrize("bot", BOTS)
def test_every_bot_ships_a_config_template(bot):
    assert _example(bot).is_file()


@pytest.mark.parametrize("bot", BOTS)
def test_template_defines_everything_the_bot_actually_reads(bot):
    used = _settings_read_by(bot)
    template = _assigned_names(_example(bot))

    assert used, "expected to find config.X reads in the bot"
    assert used <= template, f"bot reads settings the template lacks: {sorted(used - template)}"


@pytest.mark.parametrize("bot", BOTS)
def test_template_holds_only_placeholders_and_is_in_dry_run(bot):
    namespace = _load_example(bot)

    assert namespace["DRY_RUN"] is True
    assert set(namespace["ACCOUNT_HASH"]) == {"X"}, "a real account hash must never live in the template"
    if bot == "dca":
        assert namespace["SYMBOL"] == "????"


@pytest.mark.parametrize("bot", ["dca", "balance", "db_scribe"])
def test_bot_logging_uses_stdout_and_templates_have_no_file_log_setting(bot):
    source = (ROOT / "bots" / bot / "bot.py").read_text()
    template = _assigned_names(ROOT / "bots" / bot / "config.py.example")

    assert "logging.StreamHandler(sys.stdout)" in source
    assert "filename=config.LOG_PATH" not in source
    assert "LOG_PATH" not in template


# ------------------------------------------------------------ ignore files

def _ignored_by(ignore_file, path):
    """Approximate gitignore/dockerignore matching, enough for these simple patterns."""
    for raw in (ROOT / ignore_file).read_text().splitlines():
        pattern = raw.strip()
        if not pattern or pattern.startswith("#"):
            continue
        candidate = path if "/" in pattern else path.rsplit("/", 1)[-1]
        if fnmatch.fnmatchcase(candidate, pattern):
            return True
    return False


@pytest.mark.parametrize("bot", BOTS)
def test_real_configs_are_ignored_by_git_and_docker_but_templates_are_not(bot):
    real, template = f"bots/{bot}/config.py", f"bots/{bot}/config.py.example"

    for ignore_file in (".gitignore", ".dockerignore"):
        assert _ignored_by(ignore_file, real), f"{real} is not ignored by {ignore_file}"
        assert not _ignored_by(ignore_file, template), f"{template} must stay tracked"


def test_credentials_and_tokens_stay_ignored():
    for path in (".schwab_env", "config/tokens/schwab_token.json", "deploy/schwab.env"):
        assert _ignored_by(".gitignore", path), path


# ------------------------------------------------------------------ Dockerfile

def _dockerfile():
    return (ROOT / "Dockerfile").read_text()


def test_every_dockerfile_copy_source_exists():
    for line in _dockerfile().splitlines():
        if not line.startswith("COPY ") or "--from" in line:
            continue
        sources = [part for part in line.split()[1:-1] if not part.startswith("--")]
        for source in sources:
            assert (ROOT / source).exists(), f"COPY source missing: {source}"


def test_runtime_stage_copies_an_explicit_list_not_the_whole_context():
    runtime = _dockerfile().split("AS runtime", 1)[1]

    assert "COPY . " not in runtime
    for excluded in ("tests", "debug_scripts", "deploy"):
        assert f"COPY {excluded}" not in runtime
    assert "config/master.py" in runtime
    assert "list_accounts" not in runtime and "setup_schwab" not in runtime


def test_compose_uses_docker_logs_with_rotation_and_no_host_log_mount():
    compose = (ROOT / "docker-compose.yaml").read_text()

    assert "./data/logs:/data/logs" not in compose
    assert compose.count("driver: json-file") == 3
    assert compose.count('max-size: "10m"') == 3
    assert compose.count('max-file: "5"') == 3


def test_image_is_one_shot_unprivileged_and_never_logs_in():
    runtime = _dockerfile().split("AS runtime", 1)[1]

    assert "SCHWAB_NO_LOGIN=1" in runtime
    assert "SCHWAB_TOKEN_PATH=/data/tokens/schwab_token.json" in runtime
    assert "SCHWAB_LOG_DIR" not in runtime
    assert re.search(r"^USER bot$", runtime, re.M)
    assert 'ENTRYPOINT ["/app/container/docker-entrypoint.sh"]' in runtime
    assert "CMD" not in runtime
    # the wrapper must still end up running the real bot dispatcher
    assert "exec python -m container.entrypoint" in (ROOT / "container" / "docker-entrypoint.sh").read_text()


def test_dockerignore_keeps_secrets_tokens_and_logs_out_of_the_image():
    entries = {
        line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }

    for required in (".schwab_env", "**/*.env", "**/schwab_token.json", "**/*.log", ".git"):
        assert required in entries


def test_runtime_requirements_pin_schwab_py_exactly():
    pinned = [
        line for line in (ROOT / "requirements-runtime.txt").read_text().splitlines()
        if line.startswith("schwab-py")
    ]
    assert len(pinned) == 1
    assert re.fullmatch(r"schwab-py==\d+\.\d+\.\d+", pinned[0])


def test_dev_requirements_stay_below_schwab_py_2():
    assert "schwab-py>=1.5.0,<2.0" in (ROOT / "requirements.txt").read_text().splitlines()


# ------------------------------------------------------------- systemd units

def _unit(name):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(DEPLOY / "systemd" / name)
    return parser


def _exec_start(unit):
    return " ".join(unit["Service"]["ExecStart"].replace("\\\n", " ").split())


@pytest.mark.parametrize("bot", BOTS)
def test_service_runs_a_throwaway_container_for_that_bot(bot):
    unit = _unit(f"schwab-{bot}.service")
    command = _exec_start(unit)

    assert unit["Service"]["Type"] == "oneshot"
    assert " --rm " in command
    assert "--userns=keep-id" in command and "--user %U:%G" in command
    assert command.endswith(f"schwab-bots:latest {bot}")


@pytest.mark.parametrize("bot", BOTS)
def test_service_mounts_that_bots_config_read_only_and_the_data_folders(bot):
    command = _exec_start(_unit(f"schwab-{bot}.service"))

    assert (
        f"-v %h/schwab-bots/repo/bots/{bot}/config.py:/app/bots/{bot}/config.py:ro" in command
    )
    assert "-v %h/schwab-bots/data/tokens:/data/tokens" in command
    assert "-v %h/schwab-bots/data/logs:/data/logs" in command
    assert "--env-file=%h/schwab-bots/schwab.env" in command


@pytest.mark.parametrize("bot", BOTS)
def test_timer_is_weekdays_in_new_york_time_and_does_not_catch_up(bot):
    timer = _unit(f"schwab-{bot}.timer")["Timer"]

    assert re.fullmatch(r"Mon\.\.Fri \d\d:\d\d America/New_York", timer["OnCalendar"])
    assert timer["Persistent"] == "false"
    assert timer["Unit"] == f"schwab-{bot}.service"


def test_the_two_bots_never_share_a_start_time():
    # They share one token file, so their containers must not overlap.
    times = {
        bot: _unit(f"schwab-{bot}.timer")["Timer"]["OnCalendar"].split()[1] for bot in BOTS
    }
    assert len(set(times.values())) == len(BOTS)


# ---------------------------------------------------------------------- docs

def test_deploy_readme_mentions_every_deploy_file():
    readme = (DEPLOY / "README.md").read_text()
    shipped = [
        p.name for p in DEPLOY.rglob("*")
        if p.is_file() and p.name != "README.md" and "__pycache__" not in p.parts
    ]

    assert shipped, "expected deploy files to exist"
    missing = [name for name in shipped if name not in readme and name != "cron.docker.example"]
    assert not missing, f"deploy/README.md never mentions: {missing}"
    assert "cron.docker.example" in readme
