"""
Container entrypoint: maps one command word to one bot and runs it.

    python -m container.entrypoint dca
    python -m container.entrypoint balance

The container is one-shot: it starts, runs the bot, and exits. Scheduling is
done by the host (systemd timer or cron), not by anything in here.

Exit codes:
    0  the bot ran to completion
    1  the bot raised an error (logged, with a hint when the cause is likely
       an expired Schwab token)
    2  bad usage (missing or unknown command)
"""

import logging
import runpy
import sys

# command word -> module run as __main__
COMMANDS = {
    "dca": "bots.dca.bot",
    "balance": "bots.balance.bot",
}

EXPIRED_TOKEN_HINT = (
    "Schwab rejected the stored token. It has most likely expired (tokens "
    "last 7 days). Run setup_schwab_auth_token.py on the host, then try again."
)

log = logging.getLogger("container.entrypoint")


def usage():
    return "usage: python -m container.entrypoint {" + "|".join(COMMANDS) + "}"


def hint_for(exc):
    """A plain-English next step for failures that have a known likely cause."""
    text = str(exc).lower()
    if "invalid_client" in text or "refresh token" in text or "refresh_token" in text:
        return EXPIRED_TOKEN_HINT
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)

    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(usage(), file=sys.stderr)
        return 2

    command = argv[0]
    try:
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
