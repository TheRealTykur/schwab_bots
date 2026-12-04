"""
setup_schwab_auth_token.py -- create (or replace) the Schwab login token.

Run this ON THE HOST, not inside the container, about once a week: Schwab
refresh tokens last 7 days and cannot be extended.

    python3 setup_schwab_auth_token.py            # opens a browser if it can
    python3 setup_schwab_auth_token.py --manual   # prints a URL instead: open it
                                                  # on any device, log in, then
                                                  # paste the final URL back
                                                  # (use this over SSH)

Standalone: needs only schwab-py (pip install -r requirements-runtime.txt, the
same pinned version the container uses).

Credentials: SCHWAB_API_KEY / SCHWAB_APP_SECRET / SCHWAB_CALLBACK_URL are read
from the environment, falling back to ../schwab.env (the same file the
container uses).

Token location: SCHWAB_TOKEN_PATH, defaulting to ../data/tokens/schwab_token.json
relative to this file (i.e. ~/schwab-bots/data/tokens/).

Your existing token is only replaced after the new login has succeeded, so a
failed or abandoned login never leaves you without a token.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

try:
    from schwab.auth import client_from_login_flow, client_from_manual_flow
except ImportError:
    print("schwab-py is not installed. Run: pip install -r requirements-runtime.txt")
    sys.exit(1)

TOKEN_LIFETIME = timedelta(days=7)
DEFAULT_CALLBACK_URL = "https://127.0.0.1:8182"


def load_env_file(path):
    """Read KEY=VALUE lines into os.environ without overriding variables that
    are already set. Ignores blank lines, comments, and an optional `export `."""
    path = Path(path)
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def default_token_path():
    return Path(__file__).resolve().parent.parent / "data" / "tokens" / "schwab_token.json"


def resolve_token_path():
    return Path(os.environ.get("SCHWAB_TOKEN_PATH") or default_token_path())


def create_token(manual, token_path, api_key, app_secret, callback_url):
    """
    Log in and install the token at token_path. Returns the number of linked
    accounts found when the new token was verified.
    """
    token_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    pending = token_path.with_name(token_path.name + ".new")
    pending.unlink(missing_ok=True)

    login = client_from_manual_flow if manual else client_from_login_flow
    try:
        client = login(
            api_key=api_key,
            app_secret=app_secret,
            callback_url=callback_url,
            token_path=str(pending),
        )

        # Prove the new token works before it replaces the old one.
        resp = client.get_account_numbers()
        resp.raise_for_status()
        account_count = len(resp.json())

        os.chmod(pending, 0o600)
        os.replace(pending, token_path)
    finally:
        pending.unlink(missing_ok=True)

    return account_count


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create or replace the Schwab login token.")
    parser.add_argument(
        "--manual",
        action="store_true",
        help="print a URL to open on any device and paste the final URL back "
        "(for SSH sessions / machines with no browser)",
    )
    args = parser.parse_args(argv)

    load_env_file(Path(__file__).resolve().parent.parent / "schwab.env")

    api_key = os.environ.get("SCHWAB_API_KEY")
    app_secret = os.environ.get("SCHWAB_APP_SECRET")
    callback_url = os.environ.get("SCHWAB_CALLBACK_URL") or DEFAULT_CALLBACK_URL
    if not api_key or not app_secret:
        print(
            "SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set (environment or ../schwab.env).",
            file=sys.stderr,
        )
        return 1

    token_path = resolve_token_path()
    print(f"Token will be saved to: {token_path}\n")

    account_count = create_token(args.manual, token_path, api_key, app_secret, callback_url)

    expires = datetime.now() + TOKEN_LIFETIME
    print(f"\nSuccess. The new token works ({account_count} linked account(s) found).")
    print(f"It expires in 7 days (around {expires:%A %b %d}). Run this again before then.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
