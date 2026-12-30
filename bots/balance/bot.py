"""
Schwab rebalance bot.

Run on whatever schedule you like (via Task Scheduler / cron). Each run:

    1. Pulls current cash + position values for the account.
    2. Pulls a live quote for each ticker in config.TARGETS.
    3. Computes each ticker's % of TOTAL account value (cash + all three
       positions) and compares it to its target % from config.py.
    4. Greedily plans whole-share buys for supported equity tickers. SWPPX
       remains in allocation calculations but is excluded from orders because
       it requires a dollar-based mutual-fund order not implemented by this
       bot's current Schwab order integration.
    5. Places one market order per equity ticker in the resulting plan.

This bot never sells. If no ticker is underweight, or there isn't enough
cash to buy even one share of the cheapest underweight ticker, it logs
that and exits without placing an order.

Logs are written to stdout and collected by Docker.

IMPORTANT: This places real trades against your live Schwab account unless
DRY_RUN = True in config.py. Test thoroughly in dry-run mode first.
"""

import logging
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
from support import accounts as AccountSupport
from support import market_data as MarketData

from bots.balance import config
from config import master as master_config

try:
    from schwab.orders.equities import equity_buy_market
except ImportError:
    print("schwab-py is not installed. Run: pip install schwab-py")
    sys.exit(1)


# --- logging -----------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("rebalance_bot")

# SWPPX is a mutual fund and requires a dollar-based order. The current
# schwab-py order path used here only builds equity share orders, so do not
# submit SWPPX as if it were an ETF. Keep it in TARGETS/account valuation,
# but exclude it from automated order planning until a supported Schwab API
# mutual-fund order workflow is verified.
UNSUPPORTED_MUTUAL_FUND_TICKERS = {"SWPPX"}


class OrderRejectedError(Exception):
    """Schwab returned a client-error response for an order submission."""


class OrderSubmissionUncertainError(Exception):
    """The order may have reached Schwab, but no reliable result was received."""


class BalanceRunError(Exception):
    """One or more orders failed during an otherwise partially completed run."""



#### rebalance decision #########################################################
#
# Greedily allocates available cash across underweight tickers, one whole
# share at a time: at each step, buy 1 share of whichever ticker
# currently has the largest gap below its target %, then recompute gaps
# and repeat. Stops when no ticker is underweight anymore, or when
# remaining cash can't cover even the cheapest still-underweight ticker.
#
# Buying doesn't change total account value (cash converts directly into
# position value), so total_value is computed once and held constant
# throughout the loop.
#
# Returns a dict of {ticker: shares_to_buy}, only including supported equity
# tickers with shares_to_buy > 0. SWPPX remains in portfolio valuation and
# target-gap calculations but is not submitted as a share-based equity order.
#################################################################################
def plan_buys(cash, position_values, prices):
    values = dict(position_values)
    remaining_cash = cash
    total_value = cash + sum(values.values())
    shares_to_buy = {ticker: 0 for ticker in config.TARGETS}

    if total_value <= 0:
        log.warning("Total account value is $0 or negative; nothing to do.")
        return {}

    log.info("Total account value: $%.2f (cash: $%.2f)", total_value, cash)

    while True:
        gaps = {}
        for ticker, target_pct in config.TARGETS.items():
            current_pct = values[ticker] / total_value
            gaps[ticker] = target_pct - current_pct  # positive == underweight

        # Only consider tickers that are underweight AND affordable right now.
        candidates = {
            ticker: gap for ticker, gap in gaps.items()
            if ticker not in UNSUPPORTED_MUTUAL_FUND_TICKERS
            and gap > 0
            and prices[ticker] <= remaining_cash
        }
        if not candidates:
            break

        best_ticker = max(candidates, key=candidates.get)
        price = prices[best_ticker]

        shares_to_buy[best_ticker] += 1
        remaining_cash -= price
        values[best_ticker] += price

    for ticker in UNSUPPORTED_MUTUAL_FUND_TICKERS.intersection(config.TARGETS):
        log.warning(
            "%s is a dollar-based mutual fund and is excluded from automated "
            "orders; the current Schwab API order path in this bot only builds "
            "equity share orders. Its position remains included in allocation calculations.",
            ticker,
        )

    log.info("Remaining cash after planned buys: $%.2f", remaining_cash)
    for ticker, target_pct in config.TARGETS.items():
        final_pct = values[ticker] / total_value
        log.info(
            "  %s: target=%.2f%% final=%.2f%% shares_to_buy=%s",
            ticker, target_pct * 100, final_pct * 100, shares_to_buy[ticker],
        )

    return {ticker: n for ticker, n in shares_to_buy.items() if n > 0}

# --- order placement -----------------------------------------------------------

def _response_body(response):
    """Return a bounded response body suitable for operational logs."""
    body = getattr(response, "text", "")
    if not body:
        try:
            body = response.json()
        except Exception:
            body = ""
    return str(body)[:2000] if body else "<empty response body>"


def place_buy(client, account_hash, symbol, quantity, price):
    actual_cost = quantity * price
    log.info(
        "REBALANCE BUY TRIGGER: %s shares of %s @ ~$%.2f (~$%.2f total)",
        quantity, symbol, price, actual_cost,
    )

    if symbol in UNSUPPORTED_MUTUAL_FUND_TICKERS:
        raise OrderRejectedError(
            f"{symbol} is a dollar-based mutual fund and is not supported by this bot's current order path"
        )

    if config.DRY_RUN:
        log.info("[DRY RUN] Would place market order for %s shares of %s", quantity, symbol)
        return True

    order = equity_buy_market(symbol, quantity).build()
    try:
        response = client.place_order(account_hash, order)
    except Exception as exc:
        # A transport error or unexpected client exception does not prove that
        # Schwab rejected the order. Stop rather than risk a duplicate order.
        log.exception(
            "ORDER SUBMISSION UNCERTAIN: %s %s shares; Schwab may have received it. "
            "Do not retry until order history is checked.",
            symbol, quantity,
        )
        raise OrderSubmissionUncertainError(
            f"{symbol} submission outcome is unknown: {type(exc).__name__}: {exc}"
        ) from exc

    status = response.status_code
    body = _response_body(response)
    headers = getattr(response, "headers", {}) or {}
    order_location = headers.get("Location") or headers.get("location")

    if 200 <= status < 300:
        log.info(
            "Order placed successfully: ticker=%s quantity=%s estimated_value=$%.2f "
            "http_status=%s order_location=%s response_body=%s",
            symbol, quantity, actual_cost, status, order_location or "<not provided>", body,
        )
        return True

    if 400 <= status < 500:
        log.error(
            "ORDER REJECTED: ticker=%s quantity=%s estimated_value=$%.2f "
            "http_status=%s response_body=%s",
            symbol, quantity, actual_cost, status, body,
        )
        raise OrderRejectedError(
            f"{symbol} order rejected by Schwab (HTTP {status}): {body}"
        )

    log.error(
        "ORDER SUBMISSION UNCERTAIN: ticker=%s quantity=%s estimated_value=$%.2f "
        "http_status=%s response_body=%s. Schwab may have received the order; "
        "do not retry until order history is checked.",
        symbol, quantity, actual_cost, status, body,
    )
    raise OrderSubmissionUncertainError(
        f"{symbol} submission outcome is unknown (HTTP {status}): {body}"
    )


# --- main -----------------------------------------------------------

def main():
    today_str = datetime.now(ZoneInfo(master_config.LOCAL_TIMEZONE)).strftime("%m/%d/%Y")

    log.info("=== Run start %s (DRY_RUN=%s) ===", today_str, config.DRY_RUN)

    client = AccountSupport.get_client()
    account_hash = AccountSupport.get_hash(client, config.ACCOUNT_HASH, log)

    cash, position_values = AccountSupport.get_account_snapshot(client, account_hash, config.TARGETS)
    prices = MarketData.get_current_prices(client, list(config.TARGETS.keys()))

    buy_plan = plan_buys(cash, position_values, prices)

    if not buy_plan:
        log.info("No underweight ticker is affordable right now. No orders placed this run.")
        log.info("=== Run complete ===\n")
        return

    successful = []
    rejected = []
    uncertain = None

    for ticker, shares in buy_plan.items():
        try:
            place_buy(client, account_hash, ticker, shares, prices[ticker])
            successful.append(ticker)
        except OrderRejectedError as exc:
            # A 4xx response is a confirmed rejection. Continue with the next
            # independent ticker, but mark the overall run as failed below.
            rejected.append((ticker, str(exc)))
            log.warning("Continuing rebalance after confirmed rejection of %s.", ticker)
        except OrderSubmissionUncertainError as exc:
            # A 5xx or transport failure may follow successful acceptance.
            # Stop immediately to avoid submitting further orders against an
            # unknown cash balance or duplicating an accepted order.
            uncertain = (ticker, str(exc))
            log.error("Stopping rebalance after uncertain submission for %s.", ticker)
            break

    log.info(
        "Rebalance order summary: successful=%s rejected=%s uncertain=%s",
        successful or "none",
        [ticker for ticker, _ in rejected] or "none",
        uncertain[0] if uncertain else "none",
    )

    if rejected or uncertain:
        details = [f"{ticker}: {reason}" for ticker, reason in rejected]
        if uncertain:
            details.append(f"{uncertain[0]}: {uncertain[1]}")
        raise BalanceRunError(
            "Rebalance partially completed; successful orders: "
            f"{', '.join(successful) if successful else 'none'}. "
            + " | ".join(details)
        )

    log.info("=== Run complete ===\n")


if __name__ == "__main__":
    main()
