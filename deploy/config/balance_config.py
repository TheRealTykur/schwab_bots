"""
Configuration for the Schwab rebalance bot -- CONTAINER VERSION.

On the host this lives at ~/schwab-bots/config/balance_config.py and is mounted
read-only over /app/bots/balance/config.py inside the container. Edit it here;
no image rebuild is needed. Nothing here talks to the network.

It must define everything bots/balance/config.py defines (a test enforces this).
"""

# --- Strategy settings -------------------------------------------------------
# Target allocation as a fraction of TOTAL account value (cash + all three
# positions). These should sum to 1.0.
TARGETS = {
    "SCHD": 0.15,
    "SCHG": 0.55,
    "SWPPX": 0.30,
}

# Run list_accounts.py (in ~/schwab-bots/tools) to see each account's hash,
# then paste the correct one here. Leave blank to fall back to whichever
# account get_account_numbers() returns first -- NOT safe to rely on if you
# have multiple accounts.
ACCOUNT_HASH = "XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"

# --- Safety rails -------------------------------------------------------------
DRY_RUN = True                 # True = log what would happen, place NO real orders

# --- Bookkeeping --------------------------------------------------------------
# Inside the container; this is the host's ~/schwab-bots/data/logs/.
LOG_PATH = "/data/logs/rebalance_bot.log"
