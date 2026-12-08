"""
Lists every Schwab account linked to your token, showing the account number and
its hash, so you can copy the right hash into ACCOUNT_HASH in
bots/<bot>/config.py.

Run from the repo root:
    python3 -m config.list_accounts

It only ever LOADS the existing token and never starts a login: if the token is
missing or expired it says so (run config.setup_schwab_auth_token first).
"""

import sys

from config import master as master_config

try:
    from schwab.auth import client_from_token_file
except ImportError:
    print("schwab-py is not installed. Run: pip install -r requirements-runtime.txt")
    sys.exit(1)


def cash_balance_for(client, account_hash):
    resp = client.get_account(account_hash)
    if resp.status_code != 200:
        return "?"
    balances = resp.json().get("securitiesAccount", {}).get("currentBalances", {})
    return balances.get("cashBalance", "?")


def main():
    if not master_config.API_KEY or not master_config.APP_SECRET:
        print(
            "SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set as environment variables.",
            file=sys.stderr,
        )
        return 1

    try:
        client = client_from_token_file(
            token_path=master_config.TOKEN_PATH,
            api_key=master_config.API_KEY,
            app_secret=master_config.APP_SECRET,
        )
    except FileNotFoundError:
        print(
            f"No token at {master_config.TOKEN_PATH}. "
            "Run: python3 -m config.setup_schwab_auth_token",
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
    print('bots/<bot>/config.py:  ACCOUNT_HASH = "<hash here>"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
