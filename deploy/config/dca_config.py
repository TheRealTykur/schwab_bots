"""
Configuration for the Schwab daily DCA bot -- CONTAINER VERSION.

On the host this lives at ~/schwab-bots/config/dca_config.py and is mounted
read-only over /app/bots/dca/config.py inside the container. Edit it here; no
image rebuild is needed. Nothing here talks to the network.

It must define everything bots/dca/config.py defines (a test enforces this).
"""

# --- Strategy settings -------------------------------------------------------
SYMBOL = "????"                # the single ticker you're dollar-cost-averaging into
DAILY_SHARE_QUANTITY = 1       # fixed number of whole shares to buy each trading day
CASH_BUFFER_MULTIPLIER = 1.05  # Used to prevent account Cash from getting to low

# Run list_accounts.py (in ~/schwab-bots/tools) to see each account's hash,
# then paste the correct one here. Leave blank to fall back to whichever
# account get_account_numbers() returns first -- NOT safe to rely on if you
# have multiple accounts.
ACCOUNT_HASH = "XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"

# --- Safety rails -------------------------------------------------------------
DRY_RUN = True                 # True = log what would happen, place NO real orders

# --- Bookkeeping --------------------------------------------------------------
# Inside the container; this is the host's ~/schwab-bots/data/logs/.
LOG_PATH = "/data/logs/dca_bot.log"
