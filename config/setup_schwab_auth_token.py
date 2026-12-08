"""
Setup script: runs the Schwab OAuth login and saves the token file. It does not
fetch quotes or place orders; it exists so the weekly login can be done on its own.

Run it about once a week (Sunday evening works well) from the repo root, on a
machine that has the requirements installed:

    python3 -m config.setup_schwab_auth_token             # opens your browser
    python3 -m config.setup_schwab_auth_token --manual    # prints a URL instead: open it
                                                          # on ANY device, log in, then
                                                          # paste the final URL back here
                                                          # (use over SSH / with no browser)

Needs SCHWAB_API_KEY, SCHWAB_APP_SECRET and SCHWAB_CALLBACK_URL in the
environment (see config/master.py). The token is written to
master_config.TOKEN_PATH; set SCHWAB_TOKEN_PATH to put it straight into the
folder the container mounts (e.g. ~/schwab-bots/data/tokens/schwab_token.json).

Your previous token is replaced only AFTER the new login has worked and been
checked against Schwab, so a failed or abandoned login never leaves you without
one.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from config import master as master_config

try:
    from schwab.auth import client_from_login_flow, client_from_manual_flow
except ImportError:
    print("schwab-py is not installed. Run: pip install -r requirements-runtime.txt")
    sys.exit(1)

TOKEN_LIFETIME = timedelta(days=7)


def create_token(manual, token_path, api_key, app_secret, callback_url):
    """
    Log in and install the token at token_path. Returns the number of linked
    accounts found when the new token was verified.
    """
    token_path = Path(token_path)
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

    if not master_config.API_KEY or not master_config.APP_SECRET:
        print(
            "SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set as environment variables.",
            file=sys.stderr,
        )
        return 1

    token_path = Path(master_config.TOKEN_PATH)
    print("Setting up Schwab authentication...")
    print(f"Token will be saved to: {token_path}\n")

    account_count = create_token(
        args.manual,
        token_path,
        master_config.API_KEY,
        master_config.APP_SECRET,
        master_config.CALLBACK_URL,
    )

    expires = datetime.now() + TOKEN_LIFETIME
    print(f"\nSuccess. The new token works ({account_count} linked account(s) found).")
    print(f"It expires in 7 days (around {expires:%A %b %d}). Run this again before then.")
    print("\nIf this ran on a different machine from the bots, copy the token file")
    print("into the folder the container mounts (the data/tokens folder).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
