"""
list_accounts.py -- show the Schwab accounts linked to your token, so you can
copy the right Account Hash into dca_config.py / balance_config.py.

Run this ON THE HOST. Standalone: needs only schwab-py (pip install -r
requirements-runtime.txt). It only ever loads the existing token -- it never
starts a login, so if the token is missing or expired it just tells you so
(run setup_schwab_auth_token.py first).

    python3 list_accounts.py

Credentials and token location are resolved the same way as in
setup_schwab_auth_token.py (environment, then ../schwab.env; SCHWAB_TOKEN_PATH
or ../data/tokens/schwab_token.json).
"""

import os
import sys
from pathlib import Path

try:
    from schwab.auth import client_from_token_file
except ImportError:
    print("schwab-py is not installed. Run: pip install -r requirements-runtime.txt")
    sys.exit(1)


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


def cash_balance_for(client, account_hash):
    resp = client.get_account(account_hash)
    if resp.status_code != 200:
        return "?"
    balances = resp.json().get("securitiesAccount", {}).get("currentBalances", {})
    return balances.get("cashBalance", "?")


def main():
    load_env_file(Path(__file__).resolve().parent.parent / "schwab.env")

    api_key = os.environ.get("SCHWAB_API_KEY")
    app_secret = os.environ.get("SCHWAB_APP_SECRET")
    if not api_key or not app_secret:
        print(
            "SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set (environment or ../schwab.env).",
            file=sys.stderr,
        )
        return 1

    token_path = resolve_token_path()
    try:
        client = client_from_token_file(
            token_path=str(token_path), api_key=api_key, app_secret=app_secret
        )
    except FileNotFoundError:
        print(
            f"No token at {token_path}. Run setup_schwab_auth_token.py first.",
            file=sys.stderr,
        )
        return 1

    resp = client.get_account_numbers()
    resp.raise_for_status()
    accounts = resp.json()

    if not accounts:
        print("No linked accounts found for this token.")
        return 0

    print(f"Found {len(accounts)} linked account(s):\n")
    for i, acct in enumerate(accounts, start=1):
        account_hash = acct.get("hashValue", "?")
        print(f"[{i}] Account Number: {acct.get('accountNumber', '?')}")
        print(f"    Account Hash:   {account_hash}")
        print(f"    Cash Balance:   {cash_balance_for(client, account_hash)}")
        print()

    print("Once you know which one you want, copy its Account Hash into")
    print('dca_config.py / balance_config.py:  ACCOUNT_HASH = "<hash here>"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
