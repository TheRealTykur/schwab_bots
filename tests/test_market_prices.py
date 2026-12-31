from datetime import date, datetime
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

from bots.db_scribe import market_prices


NY = ZoneInfo("America/New_York")


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_market_session_boundaries():
    assert not market_prices.is_regular_market_session(datetime(2026, 12, 21, 9, 29, tzinfo=NY))
    assert market_prices.is_regular_market_session(datetime(2026, 12, 21, 9, 30, tzinfo=NY))
    assert market_prices.is_regular_market_session(datetime(2026, 12, 21, 15, 59, tzinfo=NY))
    assert not market_prices.is_regular_market_session(datetime(2026, 12, 21, 16, 0, tzinfo=NY))
    assert not market_prices.is_regular_market_session(datetime(2026, 12, 20, 12, 0, tzinfo=NY))


def test_intraday_quotes_update_equity_and_mutual_fund_nav():
    client = Mock()
    client.get_quotes.return_value = Response({
        "VTI": {"quote": {"lastPrice": 250.25}},
        "SWPPX": {"quote": {"nAV": 91.75}},
    })
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value

    updated = market_prices.refresh_intraday_prices(client, conn, ["VTI", "SWPPX"])

    assert updated == 2
    client.get_quotes.assert_called_once_with(["VTI", "SWPPX"])
    assert cursor.execute.call_args_list[0].args[1] == ("VTI", 250.25, "USD")
    assert cursor.execute.call_args_list[1].args[1] == ("SWPPX", 91.75, "USD")
    conn.commit.assert_called_once()


def test_daily_close_stores_daily_candle_and_mutual_fund_nav():
    client = Mock()
    client.get_price_history_every_day.side_effect = [
        Response({"candles": [{
            "close": 251.5,
            "datetime": int(datetime(2026, 12, 30, 17, 0, tzinfo=ZoneInfo("UTC")).timestamp() * 1000),
        }]}),
        Response({"candles": []}),
    ]
    client.get_quotes.return_value = Response({
        "SWPPX": {"quote": {
            "nAV": 92.25,
            "tradeTime": int(datetime(2026, 12, 30, 21, 0, tzinfo=ZoneInfo("UTC")).timestamp() * 1000),
        }}
    })
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("VTI", date(2026, 12, 29)), ("SWPPX", date(2026, 12, 29))]

    updated = market_prices.refresh_daily_closes(
        client, conn, ["VTI", "SWPPX"],
        datetime(2026, 12, 30, 16, 20, tzinfo=NY),
    )

    assert updated == 2
    client.get_price_history_every_day.assert_any_call(
        "VTI", start_date=date(2026, 12, 20), end_date=date(2026, 12, 30),
        need_extended_hours_data=False,
    )
    client.get_quotes.assert_called_once_with(["SWPPX"])
    update_calls = [call for call in cursor.execute.call_args_list if "INSERT INTO market_prices" in call.args[0]]
    assert update_calls[0].args[1] == ("VTI", 251.5, "USD", 251.5, date(2026, 12, 30))
    assert update_calls[1].args[1] == ("SWPPX", 92.25, "USD", 92.25, date(2026, 12, 30))
    conn.commit.assert_called_once()


def test_daily_close_waits_until_after_close_availability_time():
    client = Mock()
    conn = MagicMock()
    updated = market_prices.refresh_daily_closes(
        client, conn, ["VTI"], datetime(2026, 12, 30, 16, 14, tzinfo=NY)
    )
    assert updated == 0
    client.get_price_history_every_day.assert_not_called()
    conn.cursor.assert_not_called()


def test_refresh_market_prices_creates_rows_and_updates_when_market_open():
    client = Mock()
    client.get_quotes.return_value = Response({"VTI": {"quote": {"lastPrice": 250.0}}})
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("VTI",)]

    result = market_prices.refresh_market_prices(
        client, conn, datetime(2026, 12, 30, 10, 0, tzinfo=NY)
    )

    assert result == {"intraday": 1, "daily": 0}
    assert conn.commit.call_count >= 1


def test_daily_closes_complete_requires_every_symbol_to_have_today_close():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [
        [("SCHD",), ("SWPPX",)],
        [("SCHD", date(2026, 12, 31)), ("SWPPX", date(2026, 12, 30))],
    ]

    assert not market_prices.daily_closes_complete(conn, date(2026, 12, 31))
    assert cursor.execute.call_args_list[0].args[0] == market_prices.GET_SYMBOLS_SQL
    assert cursor.execute.call_args_list[1].args == (
        market_prices.GET_LAST_CLOSE_DATES_SQL, (["SCHD", "SWPPX"],)
    )


def test_daily_closes_complete_returns_true_when_all_symbols_are_current():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [
        [("SCHD",), ("SWPPX",)],
        [("SCHD", date(2026, 12, 31)), ("SWPPX", date(2026, 12, 31))],
    ]

    assert market_prices.daily_closes_complete(conn, date(2026, 12, 31))


def test_daily_closes_complete_handles_no_tracked_symbols():
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = []

    assert market_prices.daily_closes_complete(conn, date(2026, 12, 31))
    conn.cursor.return_value.__enter__.return_value.execute.assert_called_once_with(
        market_prices.GET_SYMBOLS_SQL
    )
