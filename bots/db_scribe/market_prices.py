"""Schwab-backed market-price collection for the finance application.

Db-scribe owns this service so market data and Schwab activity collection share
one authenticated client and one PostgreSQL connection. Price collection is
independent of DB Scribe's DRY_RUN trading-safety setting.
"""

import logging
import math
from datetime import datetime, time as clock_time, timedelta
from zoneinfo import ZoneInfo

from config import master as master_config
from support import market_data

log = logging.getLogger("db_scribe_market_prices")
NEW_YORK = ZoneInfo(master_config.LOCAL_TIMEZONE)

POLL_INTERVAL_SECONDS = 15 * 60
DAILY_CLOSE_AVAILABLE_TIME = clock_time(16, 15)

INSERT_MISSING_SYMBOLS_SQL = """
    INSERT INTO market_prices (symbol, current_price)
    SELECT DISTINCT UPPER(BTRIM(symbol)), 0
    FROM transactions
    WHERE symbol IS NOT NULL AND BTRIM(symbol) <> ''
    ON CONFLICT (symbol) DO NOTHING;
"""

GET_SYMBOLS_SQL = """
    SELECT DISTINCT UPPER(BTRIM(symbol)) AS symbol
    FROM transactions
    WHERE symbol IS NOT NULL AND BTRIM(symbol) <> ''
    ORDER BY symbol;
"""

GET_LAST_CLOSE_DATES_SQL = """
    SELECT symbol, closing_price_date
    FROM market_prices
    WHERE symbol = ANY(%s);
"""

UPSERT_INTRADAY_PRICE_SQL = """
    INSERT INTO market_prices (symbol, current_price, currency_code, price_updated_at)
    VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
    ON CONFLICT (symbol) DO UPDATE SET
        current_price = EXCLUDED.current_price,
        currency_code = EXCLUDED.currency_code,
        price_updated_at = CURRENT_TIMESTAMP;
"""

UPSERT_DAILY_CLOSE_SQL = """
    INSERT INTO market_prices (
        symbol, current_price, currency_code, price_updated_at,
        closing_price, closing_price_date, closing_price_updated_at
    )
    VALUES (%s, %s, %s, CURRENT_TIMESTAMP, %s, %s, CURRENT_TIMESTAMP)
    ON CONFLICT (symbol) DO UPDATE SET
        current_price = EXCLUDED.current_price,
        price_updated_at = CURRENT_TIMESTAMP,
        closing_price = EXCLUDED.closing_price,
        closing_price_date = EXCLUDED.closing_price_date,
        closing_price_updated_at = CURRENT_TIMESTAMP;
"""


def _new_york_now(now=None):
    now = now or datetime.now(NEW_YORK)
    if now.tzinfo is None:
        return now.replace(tzinfo=NEW_YORK)
    return now.astimezone(NEW_YORK)


def is_regular_market_session(now=None):
    local_now = _new_york_now(now)
    return (
        local_now.weekday() < 5
        and clock_time(9, 30) <= local_now.time().replace(tzinfo=None) < clock_time(16, 0)
    )


def _valid_price(value):
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def ensure_market_price_rows(conn):
    with conn.cursor() as cur:
        cur.execute(INSERT_MISSING_SYMBOLS_SQL)
        cur.execute(GET_SYMBOLS_SQL)
        return [row[0] for row in cur.fetchall()]


def refresh_intraday_prices(client, conn, symbols):
    """Refresh current quote prices in one Schwab quotes request."""
    if not symbols:
        return 0

    response = client.get_quotes(symbols)
    response.raise_for_status()
    payload = response.json()
    updates = []

    for symbol in symbols:
        quote = (payload.get(symbol) or {}).get("quote") or {}
        # lastPrice is the most recent trade/NAV reported by Schwab.
        price = _valid_price(
            quote.get("lastPrice") or quote.get("nAV") or quote.get("nav")
        )
        if price is None:
            log.warning("Schwab returned no usable lastPrice for %s; retaining its previous value.", symbol)
            continue
        updates.append((symbol, price, "USD"))

    if not updates:
        log.warning("Schwab returned no usable current quotes.")
        return 0

    with conn.cursor() as cur:
        for update in updates:
            cur.execute(UPSERT_INTRADAY_PRICE_SQL, update)
    conn.commit()
    log.info("Updated current prices for %d of %d symbols from Schwab quotes.", len(updates), len(symbols))
    return len(updates)


def _candle_market_date(timestamp_ms):
    """Convert Schwab's epoch-millisecond candle timestamp to an ET date."""
    try:
        return datetime.fromtimestamp(float(timestamp_ms) / 1000, tz=ZoneInfo("UTC")).astimezone(NEW_YORK).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _latest_daily_candle(response_data):
    candles = response_data.get("candles") or []
    valid = []
    for candle in candles:
        price = _valid_price(candle.get("close"))
        market_date = _candle_market_date(candle.get("datetime"))
        if price is not None and market_date is not None:
            valid.append((market_date, price))
    return max(valid, key=lambda item: item[0]) if valid else None


def daily_closes_complete(conn, market_date, symbols=None):
    """Return True when every tracked transaction symbol has a close for date."""
    if symbols is None:
        with conn.cursor() as cur:
            cur.execute(GET_SYMBOLS_SQL)
            symbols = [row[0] for row in cur.fetchall()]
    if not symbols:
        return True

    with conn.cursor() as cur:
        cur.execute(GET_LAST_CLOSE_DATES_SQL, (symbols,))
        close_dates = dict(cur.fetchall())

    return all(close_dates.get(symbol) is not None and close_dates[symbol] >= market_date
               for symbol in symbols)


def refresh_daily_closes(client, conn, symbols, now=None):
    """Capture the latest completed daily close/NAV once per market date.

    Schwab price history supports equities and ETFs. Mutual funds do not have
    historical candles through this endpoint, so their Schwab quote NAV and
    trade timestamp are used as the daily close when available.
    """
    if not symbols:
        return 0

    local_now = _new_york_now(now)
    if local_now.weekday() < 5 and local_now.time().replace(tzinfo=None) < DAILY_CLOSE_AVAILABLE_TIME:
        return 0

    with conn.cursor() as cur:
        cur.execute(GET_LAST_CLOSE_DATES_SQL, (symbols,))
        last_close_dates = dict(cur.fetchall())

    updates = []
    nav_fallback_symbols = []
    for symbol in symbols:
        try:
            response = client.get_price_history_every_day(
                symbol,
                start_date=local_now.date() - timedelta(days=10),
                end_date=local_now.date(),
                need_extended_hours_data=False,
            )
            response.raise_for_status()
            candle = _latest_daily_candle(response.json())
        except Exception:
            candle = None
            log.info(
                "Schwab daily candles unavailable for %s; checking whether Schwab provides a mutual-fund NAV.",
                symbol,
            )

        if candle is None:
            nav_fallback_symbols.append(symbol)
            continue

        closing_date, closing_price = candle
        previous_date = last_close_dates.get(symbol)
        if previous_date is None or closing_date > previous_date:
            updates.append((symbol, closing_price, "USD", closing_price, closing_date))

    if nav_fallback_symbols:
        try:
            response = client.get_quotes(nav_fallback_symbols)
            response.raise_for_status()
            quote_payload = response.json()
        except Exception:
            log.exception("Schwab NAV quote fallback failed; will retry.")
            quote_payload = {}

        for symbol in nav_fallback_symbols:
            quote = (quote_payload.get(symbol) or {}).get("quote") or {}
            nav = _valid_price(quote.get("nAV", quote.get("nav")))
            nav_date = _candle_market_date(quote.get("tradeTime"))
            if nav is None or nav_date is None:
                log.warning(
                    "No daily candle or dated mutual-fund NAV available for %s; retaining its previous close.",
                    symbol,
                )
                continue
            previous_date = last_close_dates.get(symbol)
            if previous_date is None or nav_date > previous_date:
                updates.append((symbol, nav, "USD", nav, nav_date))

    if not updates:
        log.info("No new Schwab daily closing prices to store.")
        return 0

    with conn.cursor() as cur:
        for update in updates:
            cur.execute(UPSERT_DAILY_CLOSE_SQL, update)
    conn.commit()
    log.info("Stored Schwab daily closes/NAVs for %d of %d symbols.", len(updates), len(symbols))
    return len(updates)


def refresh_market_prices(client, conn, now=None):
    """Refresh current prices during market hours and daily closes after 4:15 ET."""
    symbols = ensure_market_price_rows(conn)
    conn.commit()
    if not symbols:
        log.info("No transaction tickers found; no market prices to update.")
        return {"intraday": 0, "daily": 0}

    local_now = _new_york_now(now)
    intraday = 0
    if is_regular_market_session(local_now):
        intraday = refresh_intraday_prices(client, conn, symbols)
    else:
        log.info("Equity market is closed; current quote refresh was skipped.")

    daily = refresh_daily_closes(client, conn, symbols, local_now)
    return {"intraday": intraday, "daily": daily}
