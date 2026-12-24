"""
Container entrypoint: maps one command word to one bot and runs it.

    python -m container.entrypoint dca
    python -m container.entrypoint balance

db_scribe is a long-running daemon with its own weekday market-hours polling
schedule. dca and balance run through persistent in-container schedulers that
invoke each strategy once per weekday at 09:31 America/New_York. The Compose
services are intended to remain running with `restart: unless-stopped`.

Exit codes:
    0  the bot ran to completion
    1  the bot raised an error (logged, with a hint when the cause is likely
       an expired Schwab token), or no config.py was mounted for it
    2  bad usage (missing or unknown command)
"""

import importlib
import importlib.util
import logging
import os
import runpy
import sys

# command word -> module run as __main__
COMMANDS = {
    "dca": "bots.dca.bot",
    "balance": "bots.balance.bot",
    "db_scribe": "bots.db_scribe.bot",
}

EXPIRED_TOKEN_HINT = (
    "Schwab rejected the stored token. It has most likely expired (tokens "
    "last 7 days). On the host, run: python3 -m config.setup_schwab_auth_token"
)

CONFIG_MISSING_HINT = (
    "No config found for the {command} bot. Copy bots/{command}/config.py.example "
    "to bots/{command}/config.py, edit it, and mount that file into the container "
    "at /app/bots/{command}/config.py."
)

LOG_DIR_HINT = (
    "Cannot write the {command} bot's log file {path}. In the container the log "
    "belongs in the mounted /data/logs folder (the image sets SCHWAB_LOG_DIR for "
    "this). If your bots/{command}/config.py is older than config.py.example it "
    "lacks that support: update its LOG_PATH line to match the template. Also check "
    "that data/logs exists and is writable by the user the container runs as."
)

log = logging.getLogger("container.entrypoint")


def usage():
    return "usage: python -m container.entrypoint {" + "|".join(
        (*COMMANDS, "dca_scheduler", "balance_scheduler")
    ) + "}"


def hint_for(exc):
    """A plain-English next step for failures that have a known likely cause."""
    text = str(exc).lower()
    if "invalid_client" in text or "refresh token" in text or "refresh_token" in text:
        return EXPIRED_TOKEN_HINT
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)

    scheduler_commands = {"dca_scheduler": "dca", "balance_scheduler": "balance"}
    if len(argv) != 1 or (argv[0] not in COMMANDS and argv[0] not in scheduler_commands):
        print(usage(), file=sys.stderr)
        return 2

    command = argv[0]

    if command in scheduler_commands:
        try:
            from container.scheduler import run_forever
            run_forever(scheduler_commands[command])
        except Exception as exc:
            log.exception("%s scheduler failed: %s", command, exc)
            return 1
        return 0

    # The real config is never baked into the image; it must be mounted. A
    # missing bind-mount source would otherwise surface as a confusing
    # ImportError (or an empty namespace package), so say what to do instead.
    spec = importlib.util.find_spec(f"bots.{command}.config")
    if spec is None or not spec.origin:
        log.error(CONFIG_MISSING_HINT.format(command=command))
        return 1

    try:
        # The bot opens its log file the moment it is imported, so an unwritable
        # LOG_PATH (typically a config.py from before SCHWAB_LOG_DIR existed) would
        # surface as a raw PermissionError inside the read-only image. Check first.
        config = importlib.import_module(f"bots.{command}.config")
        log_path = getattr(config, "LOG_PATH", None)
        if log_path and not os.access(os.path.dirname(os.path.abspath(log_path)), os.W_OK):
            log.error(LOG_DIR_HINT.format(command=command, path=log_path))
            return 1

        runpy.run_module(COMMANDS[command], run_name="__main__")
    except Exception as exc:  # SystemExit is deliberately not caught: the bots'
        # own sys.exit(...) codes pass straight through.
        log.exception("%s run failed: %s", command, exc)
        hint = hint_for(exc)
        if hint:
            log.error(hint)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
