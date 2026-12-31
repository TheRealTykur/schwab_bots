# Unified Docker Compose deployment

This deployment replaces cron and host systemd timers. One Compose project runs
three separate, persistent containers:

| Service | Schedule | Behavior |
|---|---|---|
| `db-scribe` | Persistent daemon | Polls Schwab activity every 15 minutes during market hours, refreshes current prices every 15 minutes, captures daily closes/NAVs after 16:15 ET, and promotes pending BUYs at/after 16:00 |
| `dca` | Weekdays at 09:31 ET | Runs the DCA strategy once per day |
| `balance` | Weekdays at 09:31 ET | Runs the allocation/rebalance strategy once per day |

All scheduling uses `America/New_York`, which follows EST/EDT automatically.
The containers remain running and use `restart: unless-stopped`. Application logs go to stdout/stderr and are collected by Docker, with each service limited to five 10 MB log files.

## 1. Configure credentials and bot settings

From the repository root:

```sh
cp deploy/schwab.env.example deploy/schwab.env
cp bots/db_scribe/config.py.example bots/db_scribe/config.py
cp bots/dca/config.py.example bots/dca/config.py
cp bots/balance/config.py.example bots/balance/config.py
chmod 700 config/tokens
chmod 600 deploy/schwab.env
```

Edit `deploy/schwab.env` with Schwab API credentials and PostgreSQL connection
settings. Set `DB_HOST` to the reachable PostgreSQL host (for example, your NAS
LAN address), not `localhost` unless PostgreSQL is in the same container.

Edit the three bot config files:

- `bots/db_scribe/config.py`: leave
  `DRY_RUN = True` during validation. Database connection values are read from
  `deploy/schwab.env`.
- `bots/dca/config.py`: set the account hash, symbol, quantity, and dry-run flag.
- `bots/balance/config.py`: set the account hash, targets, and dry-run flag.

Place the authenticated Schwab token at `config/tokens/schwab_token.json`.
The token directory is mounted read-write because schwab-py refreshes the token.

## 2. Apply the database migration

Run `database/001_daily_storage_transactions.sql`,
`database/002_schwab_account_mapping_and_processed_activities.sql`, and
`database/003_bot_schedule_runs.sql` against the same database configured for
db-scribe and the DCA/Balance schedulers, before starting the services. For example:

```sh
set -a
. deploy/schwab.env
set +a
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f database/001_daily_storage_transactions.sql
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f database/002_schwab_account_mapping_and_processed_activities.sql
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f database/003_bot_schedule_runs.sql
```

The migration assumes the existing `accounts(id)` and
`transactions(account_id, symbol, quantity, price, trade_date)` columns used by
the original db-scribe implementation. Confirm those names and compatible data
types against your live schema before applying it.

## 3. Start and inspect the services

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f db-scribe dca balance
```

To update after changing code:

```sh
docker compose up -d --build
```



## Schwab market-price collection

Db-scribe also owns market-price collection for the finance application. It uses
the same authenticated Schwab client and the same PostgreSQL connection as its
trade monitor. It discovers symbols from `transactions`, creates missing rows
in `market_prices`, refreshes current quote prices every 15 minutes during
regular market hours, and stores each new daily close after 16:15 ET.

Equity and ETF daily closes come from Schwab's daily price-history candles.
Mutual funds do not have historical candles in Schwab's price-history endpoint;
for those symbols db-scribe uses the dated NAV returned by Schwab quotes when
available. If Schwab does not return a dated NAV, the previous close is retained
and a warning is logged. Market-price collection is independent of
`bots/db_scribe/config.py`'s `DRY_RUN` setting because it is market-data
collection, not a trading or transaction write.

The finance app continues reading the same `market_prices` table. Its old
`market-updater` Compose service and `yfinance` dependency have been removed.
Do not run the old finance updater alongside db-scribe.

## Schwab account mapping

The migration adds nullable `accounts.schwab_account_number` with a unique
index for non-NULL values. Populate it for the two brokerage accounts using
the Schwab account numbers observed in activity JSON. Leave it NULL for
accounts not linked to Schwab (for example, the HSA):

```sql
UPDATE accounts
SET schwab_account_number = '47880358'
WHERE name = '<your first brokerage account name>';

UPDATE accounts
SET schwab_account_number = '74179538'
WHERE name = '<your second brokerage account name>';
```

Replace the account names with the exact values in your `accounts` table.
Do not assign a Schwab number to the HSA. db-scribe discovers all accounts
linked to the configured Schwab token, then imports only account numbers that
match a non-NULL `accounts.schwab_account_number`. Unknown or unmapped accounts
are logged and skipped; they are never guessed.

## Daily db-scribe workflow

During weekdays from 09:00 to 16:00 ET, db-scribe polls every 15 minutes. It
checks each mapped Schwab account, filters valid opening BUY trades, ignores
currency/fee legs, and stages each activity in `daily_storage_transactions`.
The `(account_id, broker_activity_id)` unique key makes polling idempotent.

At or after 16:00 ET, db-scribe atomically inserts the staging fields into
`transactions`, records the account/activity ID in
`processed_schwab_activities`, and deletes the staging row. If any operation
fails, the entire database transaction rolls back and the staging rows remain
for retry. The permanent processed-activity ledger prevents an activity from
being re-imported after its staging row has been deleted.

## DCA and balance scheduler behavior

Each scheduler runs Monday-Friday at `BOT_SCHEDULE_TIME` (default 09:31 ET).
`BOT_SCHEDULE_GRACE_MINUTES` (default 10) allows a brief restart or outage to
recover: a scheduler that becomes available by 09:41 ET can still run that
day's strategy. After the grace window, the run is recorded as `missed` and no
late trade is submitted.

Execution history is stored in PostgreSQL in `bot_schedule_runs`, uniquely keyed
by bot and scheduled date. The scheduler claims the date before invoking the
strategy, preventing duplicate execution if two containers overlap. Statuses
are `running`, `succeeded`, `failed`, and `missed`. If a process dies while a
row is `running`, the scheduler raises an execution-uncertain alert and does not
retry: Schwab may have accepted an order before the process crashed. Check
Schwab order/activity history before manually resolving that date.

Email alerts are optional. Configure `ALERT_SMTP_HOST`, `ALERT_EMAIL_TO`, and
`ALERT_EMAIL_FROM` plus credentials in `deploy/schwab.env`; otherwise failures
and missed runs are available in the container logs and PostgreSQL ledger.
Apply `database/003_bot_schedule_runs.sql` before starting the DCA or Balance
scheduler containers. The PostgreSQL database must be reachable using the
existing `DB_*` settings in `deploy/schwab.env`.

## Safety checks

Keep all three `DRY_RUN = True` settings until the containers, account mapping,
PostgreSQL migration, and logs have been checked. Then enable live execution
intentionally, one bot at a time. The scheduler does not make the strategies
risk-free: DCA and balance can submit live market orders when their dry-run
flags are disabled.

## Legacy deployment files

The older `cron.docker.example`, `systemd/schwab-dca.timer`,
`systemd/schwab-balance.timer`, `systemd/schwab-dca.service`,
`systemd/schwab-balance.service`, and `ugos/run-bot.sh` files are retained only
for users of the previous one-shot deployment. They are not used by the unified
Compose deployment above; do not enable those timers or cron entries alongside
Compose, or bots could execute twice.
