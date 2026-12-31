# Schwab Bots

A small Python project containing automated Schwab trading bots.

The repository currently contains:

- **DCA bot**: buys a configured number of shares of one ticker.
- **Rebalance bot**: buys underweight securities based on configured target allocations.
- **Shared configuration**: Schwab API credentials, callback URL, token location, and timezone.
- **Support code**: shared account, market-data, and statistical-metrics utilities.
- **Tests**: a unit test suite that runs against a stub of `schwab-py`, so it needs no real credentials or network access.
- **Debug scripts**: tools for checking holdings, order history, and the most recent trade for a given bot's account.

> **Warning:** These bots can place real trades. Keep `DRY_RUN = True` while you set up and test.

> **Container deployment:** to run the bots in Podman/Docker as scheduled one-shot containers, see [`deploy/README.md`](deploy/README.md).

---

## 1. Get Schwab API Credentials

Create a Schwab Developer account:

https://developer.schwab.com/

Create/register an application with:

- **Accounts and Trading**
- **Market Data**

Use this callback URL:

```text
https://127.0.0.1:8182
```

The callback URL must use `https`, even though it points to localhost.

Once the application is approved, Schwab provides:

- **App Key / API Key**
- **App Secret**

Use these as environment variables rather than hardcoding them in the Python code.

---

## 2. Set Up the Environment on Unix / Linux

From the repository root, export the Schwab credentials:

```bash
export SCHWAB_API_KEY="your-api-key"
export SCHWAB_APP_SECRET="your-app-secret"
export SCHWAB_CALLBACK_URL="https://127.0.0.1:8182"
```

These variables only apply to the current shell session.

For persistent environment variables, add them to your shell configuration file, such as:

```bash
~/.bashrc
```

or:

```bash
~/.zshrc
```

Then reload the configuration:

```bash
source ~/.bashrc
```

Do not commit your credentials to Git.

---

## 3. Install Dependencies

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the project dependencies:

```bash
python3 -m pip install -r requirements.txt
```

If the virtual environment is already active, this is sufficient:

```bash
pip install -r requirements.txt
```

---

## 4. Get the Schwab Token

The project uses `schwab-py` to handle Schwab authentication.

Run:

```bash
python3 -m config.setup_schwab_auth_token
```

This creates `config/tokens/` itself (with restrictive `0700` permissions) if
it doesn't already exist, so there's no setup step before running it.

The authentication process will open the Schwab authorization flow.

After authorization, the OAuth token is stored at:

```text
config/tokens/schwab_token.json
```

The bots use this token for subsequent Schwab API requests.

The token file should **not** be committed to Git.

Authentication needs to be repeated once a week (Sunday evening works well): run the setup script again. It keeps your current token until the new login has worked, so a failed login never leaves you without one. Add `--manual` if you are on a machine with no browser (for example over SSH): it prints a URL to open on any device, then you paste the final address back.

---

## 5. Configure the Bots

Each bot ships a template, `config.py.example`. Copy it to `config.py` and edit
the copy:

```bash
cp bots/dca/config.py.example bots/dca/config.py
cp bots/balance/config.py.example bots/balance/config.py
```

`bots/*/config.py` is gitignored, so your real account hashes and settings are
never committed. (If your repo already tracks the old `config.py` files, untrack
them once and keep your local copies:
`git rm --cached bots/dca/config.py bots/balance/config.py`.) The unit tests
create any missing `config.py` from its template, so they run on a fresh clone.

### DCA Bot

Configuration:

```text
bots/dca/config.py
```

The main settings are:

```python
SYMBOL = "VOO"
DAILY_SHARE_QUANTITY = 1
CASH_BUFFER_MULTIPLIER = 1.05
ACCOUNT_HASH = ""
DRY_RUN = True
```

Change these for your account and strategy.

### `SYMBOL`

The ticker the DCA bot will purchase.

Example:

```python
SYMBOL = "VOO"
```

### `DAILY_SHARE_QUANTITY`

The number of whole shares to purchase each time the bot runs.

Example:

```python
DAILY_SHARE_QUANTITY = 1
```

### `CASH_BUFFER_MULTIPLIER`

Adds a cash buffer above the estimated order cost.

The default is:

```python
CASH_BUFFER_MULTIPLIER = 1.05
```

### `ACCOUNT_HASH`

The Schwab account hash to trade in.

If you have multiple Schwab accounts, set this explicitly.

You can use:

```bash
python3 -m config.list_accounts
```

to see the accounts and account hashes available to the authenticated user.

### `DRY_RUN`

Keep this set to:

```python
DRY_RUN = True
```

while testing.

Change it to:

```python
DRY_RUN = False
```

Only when you are ready for the bot to submit real orders.

---

## 6. Rebalance Bot Configuration

Configuration:

```text
bots/balance/config.py
```

The target allocations are configured in:

```python
TARGETS = {
    "SCHD": 0.15,
    "SCHG": 0.55,
    "SWPPX": 0.30,
}
```

Change the securities and percentages to match the portfolio you want the bot to target.

The allocations should total:

```text
1.00
```

The rebalance bot is currently **buy-only**. It does not sell positions to bring them back to target.

The current automated order path submits whole-share equity orders for SCHD
and SCHG. SWPPX is a mutual fund and requires a dollar-based mutual-fund order;
it remains included in account valuation and target-allocation calculations,
but is deliberately excluded from automated orders until a supported Schwab
API mutual-fund order workflow is verified. The bot will not send SWPPX as a
share-quantity equity order.

For order failures, confirmed HTTP 4xx rejections are logged with Schwab's
response body and the bot continues to the next ticker. HTTP 5xx responses and
transport errors are treated as uncertain submissions: the bot stops further
orders, logs the response details, and marks the overall scheduled run failed.
It does not automatically retry any order.

Keep:

```python
DRY_RUN = True
```

until the strategy has been tested.

---

## 7. Running the Bots and Unit Tests

For automated deployment, use the unified Docker Compose configuration at the
repository root. It runs db-scribe as a persistent market-hours collector and
runs DCA and balance once each weekday at 09:31 ET, using PostgreSQL-backed
execution records and a configurable short catch-up window. No cron jobs or host
systemd timers are required. See [`deploy/README.md`](deploy/README.md) for
configuration, the PostgreSQL migration, and operating instructions.

At the end of each weekday trading session, DB Scribe promotes staged BUY
activities into `transactions` and then synchronizes `accounts.cash_balance`
for every Schwab account mapped through `accounts.schwab_account_number`.
Cash values are read from Schwab's `securitiesAccount.currentBalances.cashBalance`.
If any Schwab response is unsuccessful or lacks a valid cash value, the cash
updates are not written and the end-of-day routine retries on its next check.
The existing `DRY_RUN = True` setting prevents trade staging, transaction
promotion, and end-of-day cash synchronization. Independent Schwab market-price
collection remains enabled because it is market-data maintenance, not a trade.

Running Unit Tests:
```bash
python3 -m pytest
```
---

# Work in Progress
The following items were identified during the code review and still need to be addressed.

- [ ] **[TEMPLATE HOLD]**
  - <TEXT DESCRIPTION>