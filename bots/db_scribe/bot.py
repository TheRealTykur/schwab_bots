"""Long-running Schwab activity and market-data collector.

On weekdays from 09:00 through 15:59 America/New_York, poll every linked
Schwab account explicitly mapped through ``accounts.schwab_account_number``.
Valid opening BUY trades are staged in PostgreSQL using the account/activity
ID pair as an idempotency key. During regular market hours, current Schwab
quotes are also written to ``market_prices`` every 15 minutes. After 16:15 ET,
daily equity/ETF closes and dated mutual-fund NAVs are retried every five
minutes until every tracked symbol has a close for the current market date.
The daily-close check then stops for that date and never runs on weekends.

At/after 16:00 ET, staged rows are copied into ``transactions``. The same
PostgreSQL transaction records the activity ID in a permanent deduplication
ledger and deletes the staged rows. DB Scribe then synchronizes each mapped
account cash balance from Schwab into ``accounts.cash_balance``.
"""
import logging
import sys
import time
from decimal import Decimal, InvalidOperation
from datetime import datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo

from bots.db_scribe import config
from config import master as master_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("db_scribe_bot")

from support import accounts as AccountSupport
from bots.db_scribe import market_prices
try:
    import psycopg2
except ImportError:
    print("psycopg2 is not installed. Run: pip install psycopg2-binary")
    sys.exit(1)


def connect_to_db():
    return psycopg2.connect(host=config.DB_HOST, port=config.DB_PORT,
                            dbname=config.DB_NAME, user=config.DB_USER,
                            password=config.DB_PASSWORD)


def get_db_account_mappings(conn):
    """Return Schwab account number -> local accounts.id for mapped accounts."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT id, BTRIM(schwab_account_number)
            FROM accounts
            WHERE schwab_account_number IS NOT NULL
              AND BTRIM(schwab_account_number) <> ''
        """)
        rows = cur.fetchall()
    return {str(account_number): account_id for account_id, account_number in rows}


def get_linked_schwab_accounts(client):
    """Return Schwab account number -> API hash for all linked accounts."""
    response = client.get_account_numbers()
    response.raise_for_status()
    result = {}
    for account in response.json():
        account_number = account.get("accountNumber")
        account_hash = account.get("hashValue")
        if account_number and account_hash:
            result[str(account_number)] = account_hash
    return result


def get_todays_trade_transactions(client, account_hash, local_tz):
    now_local = datetime.now(local_tz)
    # Poll a rolling 24-hour window, not midnight-to-now. This catches valid
    # late-evening trades on the next day's poll while the processed-activity
    # ledger prevents previously imported trades from being staged twice.
    start_local = now_local - timedelta(hours=24)
    # schwab-py serializes transaction dates as UTC (with a trailing Z), so
    # pass explicitly converted UTC-aware datetimes to avoid shifting the
    # request window by the local UTC offset.
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = now_local.astimezone(timezone.utc)
    response = client.get_transactions(
        account_hash,
        start_date=start_utc,
        end_date=end_utc,
        transaction_types=client.Transactions.TransactionType.TRADE,
    )
    response.raise_for_status()
    return response.json()


def extract_trade_details(transaction):
    """Extract one security BUY/SELL leg; ignore currency and fee transfer items."""
    if transaction.get("type") not in (None, "TRADE"):
        return None
    if transaction.get("status") not in (None, "VALID"):
        return None

    for item in transaction.get("transferItems", []):
        instrument = item.get("instrument", {})
        if instrument.get("assetType") == "CURRENCY":
            continue
        if not instrument.get("symbol"):
            continue
        cost = item.get("cost")
        amount = item.get("amount")
        price = item.get("price")
        if cost is None or amount is None or price is None:
            continue
        position_effect = item.get("positionEffect")
        # Schwab reports buys as negative costs. OPENING is expected for a
        # purchase that adds shares; do not stage closing/short-cover legs.
        instruction = "BUY" if float(cost) < 0 else "SELL"
        return {
            "activity_id": transaction.get("activityId"),
            "account_number": str(transaction.get("accountNumber") or ""),
            "symbol": instrument["symbol"],
            "quantity": abs(float(amount)),
            "price": float(price),
            "instruction": instruction,
            "position_effect": position_effect,
            "trade_date": transaction.get("tradeDate") or transaction.get("time"),
        }
    return None


def _parse_schwab_date(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").date()


def stage_buy(conn, account_id, details):
    """Stage a BUY unless its Schwab activity ID has already been promoted."""
    if not details.get("activity_id"):
        raise ValueError("Schwab BUY has no activityId; refusing unsafe non-deduplicated insert")
    if not details.get("account_number"):
        raise ValueError("Schwab transaction has no accountNumber; refusing unsafe account mapping")
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO daily_storage_transactions
                (account_id, broker_activity_id, symbol, quantity, price, trade_date)
            SELECT %s, %s, %s, %s, %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM processed_schwab_activities
                WHERE account_id = %s AND broker_activity_id = %s
            )
            ON CONFLICT (account_id, broker_activity_id) DO NOTHING
            RETURNING id
        """, (
            account_id, str(details["activity_id"]), details["symbol"],
            details["quantity"], details["price"], _parse_schwab_date(details["trade_date"]),
            account_id, str(details["activity_id"]),
        ))
        return cur.fetchone() is not None


def cleanup_processed_activities(conn, retention_days=7):
    """Remove old deduplication IDs while preserving anything still staged.

    The timestamp column is added lazily for existing installations. Existing
    ledger rows receive the migration timestamp, so they get a full retention
    window before becoming eligible for deletion.
    """
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")

    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    ALTER TABLE processed_schwab_activities
                    ADD COLUMN IF NOT EXISTS processed_at TIMESTAMPTZ
                    NOT NULL DEFAULT CURRENT_TIMESTAMP
                """)
                cur.execute("""
                    DELETE FROM processed_schwab_activities AS processed
                    WHERE processed.processed_at <
                          CURRENT_TIMESTAMP - (%s * INTERVAL '1 day')
                      AND NOT EXISTS (
                          SELECT 1
                          FROM daily_storage_transactions AS staged
                          WHERE staged.account_id = processed.account_id
                            AND staged.broker_activity_id = processed.broker_activity_id
                      )
                """, (retention_days,))
                deleted = cur.rowcount
        if deleted:
            log.info(
                "Processed Schwab activity cleanup: removed %d record(s) older than %d days.",
                deleted, retention_days,
            )
        return deleted
    except Exception:
        conn.rollback()
        raise


def weekly_cleanup_once(conn, today, last_cleanup_date, retention_days=7):
    """Run ledger cleanup once on Saturday; failures remain eligible to retry."""
    if today.weekday() != 5 or last_cleanup_date == today:
        return last_cleanup_date
    cleanup_processed_activities(conn, retention_days=retention_days)
    return today


def promote_pending(conn, through_date):
    """Atomically insert, ledger, and delete every pending staged transaction."""
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, account_id, broker_activity_id, symbol, quantity, price, trade_date
                    FROM daily_storage_transactions
                    WHERE trade_date <= %s
                    ORDER BY id
                    FOR UPDATE
                """, (through_date,))
                rows = cur.fetchall()
                for (row_id, account_id, activity_id, symbol, quantity,
                     price, trade_date) in rows:
                    # The ledger protects against re-import if Schwab returns an
                    # activity again after its staging row has been deleted.
                    cur.execute("""
                        SELECT 1 FROM processed_schwab_activities
                        WHERE account_id = %s AND broker_activity_id = %s
                    """, (account_id, activity_id))
                    already_processed = cur.fetchone() is not None
                    if not already_processed:
                        cur.execute("""
                            INSERT INTO transactions
                                (account_id, symbol, quantity, price, trade_date)
                            VALUES (%s, %s, %s, %s, %s)
                        """, (account_id, symbol, quantity, price, trade_date))
                        cur.execute("""
                            INSERT INTO processed_schwab_activities
                                (account_id, broker_activity_id)
                            VALUES (%s, %s)
                            ON CONFLICT (account_id, broker_activity_id) DO NOTHING
                        """, (account_id, activity_id))
                    # Delete only after the transaction insert and ledger write
                    # have succeeded (all are in this same DB transaction).
                    cur.execute("DELETE FROM daily_storage_transactions WHERE id = %s", (row_id,))
        return len(rows)
    except Exception:
        conn.rollback()
        raise


def sync_cash_balances(client, mapped_accounts, conn):
    """Synchronize cash balances for every mapped Schwab account.

    Fetch and validate every Schwab response before writing anything. Missing,
    malformed, or non-finite cash values are errors, never implicit zeroes.
    Database updates are committed together so a failed account cannot leave a
    partially refreshed set of brokerage balances.

    ``mapped_accounts`` maps Schwab account number to ``(account_hash, db_id)``.
    """
    updates = []
    for account_number, (account_hash, db_account_id) in mapped_accounts.items():
        response = client.get_account(account_hash)
        response.raise_for_status()
        payload = response.json()
        try:
            balances = payload["securitiesAccount"]["currentBalances"]
            raw_cash = balances["cashBalance"]
        except (KeyError, TypeError) as exc:
            raise ValueError(
                f"Schwab response for account {account_number} is missing currentBalances.cashBalance"
            ) from exc

        try:
            cash_balance = Decimal(str(raw_cash))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(
                f"Schwab returned an invalid cash balance for account {account_number}: {raw_cash!r}"
            ) from exc
        if not cash_balance.is_finite():
            raise ValueError(
                f"Schwab returned a non-finite cash balance for account {account_number}: {raw_cash!r}"
            )
        updates.append((cash_balance, db_account_id, str(account_number)))

    if not updates:
        log.info("Cash synchronization skipped: no mapped Schwab accounts.")
        return 0

    try:
        with conn:
            with conn.cursor() as cur:
                for cash_balance, db_account_id, account_number in updates:
                    cur.execute(
                        "UPDATE accounts SET cash_balance = %s WHERE id = %s",
                        (cash_balance, db_account_id),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError(
                            f"Expected one PostgreSQL account row for Schwab account {account_number} "
                            f"(accounts.id={db_account_id}); updated {cur.rowcount}."
                        )
                    log.info(
                        "Synchronized cash balance for Schwab account %s: $%s.",
                        account_number,
                        format(cash_balance, ",.2f"),
                    )
    except Exception:
        conn.rollback()
        raise

    log.info("Cash synchronization complete: %d mapped account(s) updated.", len(updates))
    return len(updates)


def poll_account_once(client, account_number, account_hash, db_account_id, conn, local_tz):
    transactions = get_todays_trade_transactions(client, account_hash, local_tz)
    log.info("Poll account %s: found %d trade transaction(s) today so far.",
             account_number, len(transactions))
    staged = 0
    for transaction in transactions:
        details = extract_trade_details(transaction)
        if not details or details["instruction"] != "BUY":
            continue
        if details["account_number"] != str(account_number):
            log.error("Skipping activity %s: response accountNumber %r does not match requested account %s.",
                      details.get("activity_id"), details["account_number"], account_number)
            continue
        if details.get("position_effect") not in (None, "OPENING"):
            continue
        if details["quantity"] <= 0 or details["price"] < 0:
            log.warning("Skipping invalid BUY activity %s for %s.", details["activity_id"], account_number)
            continue
        if config.DRY_RUN:
            log.info("[DRY RUN] Would stage %s shares of %s for account %s (activityId=%s)",
                     details["quantity"], details["symbol"], account_number, details["activity_id"])
            continue
        if stage_buy(conn, db_account_id, details):
            staged += 1
            log.info("Staged BUY: %s shares %s for account %s (activityId=%s)",
                     details["quantity"], details["symbol"], account_number, details["activity_id"])
    if staged:
        conn.commit()
    log.info("Poll complete for account %s: %d new BUY(s) staged.", account_number, staged)


def _parse_clock(value):
    hour, minute = value.split(":", 1)
    return dt_time(int(hour), int(minute))


def promote_end_of_day_once(conn, today, last_promotion_date, client=None, mapped_accounts=None):
    """Promote staged trades and synchronize cash once per local trading date.

    Any failure leaves the date unmarked so the main loop retries. Trade
    promotion is idempotent, so a cash-sync retry cannot duplicate trades.
    """
    if last_promotion_date == today:
        return last_promotion_date

    promoted = promote_pending(conn, today)
    if promoted:
        log.info(
            "End-of-day promotion: %d staged transaction(s) inserted and removed.",
            promoted,
        )
    if client is not None and mapped_accounts is not None:
        sync_cash_balances(client, mapped_accounts, conn)
    return today


def main():
    log.info("=== db_scribe starting (DRY_RUN=%s) ===", config.DRY_RUN)
    conn = connect_to_db()
    try:
        local_tz = ZoneInfo(master_config.LOCAL_TIMEZONE)
        account_mappings = get_db_account_mappings(conn)
        conn.commit()
        if not account_mappings:
            raise RuntimeError(
                "No Schwab account mappings found. Populate accounts.schwab_account_number "
                "for each brokerage account db-scribe should monitor."
            )

        client = AccountSupport.get_client()
        linked_accounts = get_linked_schwab_accounts(client)
        mapped_accounts = {
            number: (linked_accounts[number], db_id)
            for number, db_id in account_mappings.items()
            if number in linked_accounts
        }
        for number in account_mappings.keys() - linked_accounts.keys():
            log.warning("Local account number %s is not linked to the configured Schwab token.", number)
        for number in linked_accounts.keys() - account_mappings.keys():
            log.warning("Schwab account %s has no matching accounts.schwab_account_number; it will be skipped.", number)
        if not mapped_accounts:
            raise RuntimeError("No Schwab accounts could be mapped to PostgreSQL accounts rows.")

        start = _parse_clock(config.POLL_START_TIME)
        close = _parse_clock(config.MARKET_CLOSE_TIME)
        log.info("Monitoring %d mapped Schwab account(s): %s", len(mapped_accounts),
                 ", ".join(sorted(mapped_accounts)))
        # In-memory daily guard: after a successful promotion (including an
        # empty one), do not repeat the operation on every idle polling tick.
        # If promotion raises, the date remains unmarked and the next tick retries.
        last_promotion_date = None
        last_cleanup_date = None
        last_intraday_price_attempt = None
        last_daily_close_attempt = None
        daily_close_completed_date = None
        while True:
            now = datetime.now(local_tz)
            today = now.date()

            # Market-data collection is independent of trade staging and DRY_RUN.
            # A price-provider failure must never interrupt Schwab activity polling.
            current_time = now.time().replace(tzinfo=None)
            if market_prices.is_regular_market_session(now):
                due = (
                    last_intraday_price_attempt is None
                    or (now - last_intraday_price_attempt).total_seconds()
                       >= market_prices.POLL_INTERVAL_SECONDS
                )
                if due:
                    last_intraday_price_attempt = now
                    try:
                        market_prices.refresh_market_prices(client, conn, now)
                    except Exception:
                        conn.rollback()
                        log.exception("Schwab market-price refresh failed; transaction monitoring will continue.")
            elif (
                now.weekday() < 5
                and current_time >= market_prices.DAILY_CLOSE_AVAILABLE_TIME
                and daily_close_completed_date != today
            ):
                due = (
                    last_daily_close_attempt is None
                    or (now - last_daily_close_attempt).total_seconds() >= 5 * 60
                )
                if due:
                    last_daily_close_attempt = now
                    try:
                        market_prices.refresh_market_prices(client, conn, now)
                        if market_prices.daily_closes_complete(conn, today):
                            daily_close_completed_date = today
                            log.info(
                                "Daily market-price collection complete for %s; no further close checks today.",
                                today,
                            )
                    except Exception:
                        conn.rollback()
                        log.exception("Schwab daily-close refresh failed; transaction monitoring will continue.")

            # DRY_RUN suppresses transaction-related writes and weekly database
            # maintenance. Independent market-price collection remains enabled.
            if not config.DRY_RUN and today.weekday() == 5 and last_cleanup_date != today:
                try:
                    last_cleanup_date = weekly_cleanup_once(
                        conn, today, last_cleanup_date,
                        retention_days=getattr(config, "PROCESSED_ACTIVITY_RETENTION_DAYS", 7),
                    )
                except Exception:
                    log.exception("Weekly processed-activity cleanup failed; it will retry.")
            if now.weekday() < 5 and start <= current_time < close:
                for account_number, (account_hash, db_account_id) in mapped_accounts.items():
                    try:
                        poll_account_once(client, account_number, account_hash,
                                          db_account_id, conn, local_tz)
                    except Exception:
                        conn.rollback()
                        log.exception("Poll failed for Schwab account %s; will retry next cycle.",
                                      account_number)
                time.sleep(config.POLL_INTERVAL_SECONDS)
            elif now.weekday() < 5 and current_time >= close:
                if not config.DRY_RUN and last_promotion_date != today:
                    try:
                        last_promotion_date = promote_end_of_day_once(
                            conn, today, last_promotion_date, client, mapped_accounts
                        )
                    except Exception:
                        log.exception(
                            "End-of-day DB Scribe routine failed; staged rows and cash balances "
                            "will be retried on the next idle check."
                        )
                time.sleep(config.IDLE_CHECK_SECONDS)
            else:
                time.sleep(config.IDLE_CHECK_SECONDS)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
