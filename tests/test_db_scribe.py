from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, Mock, patch

import pytest
from bots.db_scribe import bot, config

NY = __import__('zoneinfo').ZoneInfo('America/New_York')


def test_get_todays_trade_transactions_uses_rolling_24_hour_utc_window(monkeypatch):
    from datetime import datetime, timedelta, timezone

    fixed_now = datetime(2026, 12, 31, 9, 27, 0, tzinfo=NY)

    class FrozenDateTime:
        @classmethod
        def now(cls, tz=None):
            return fixed_now.astimezone(tz) if tz else fixed_now

    monkeypatch.setattr(bot, 'datetime', FrozenDateTime)
    client = Mock()
    client.get_transactions.return_value.json.return_value = []
    client.Transactions.TransactionType.TRADE = 'TRADE'

    bot.get_todays_trade_transactions(client, 'hash-a', NY)

    kwargs = client.get_transactions.call_args.kwargs
    start = kwargs['start_date']
    end = kwargs['end_date']
    assert start.tzinfo is timezone.utc
    assert end.tzinfo is timezone.utc
    assert end == fixed_now.astimezone(timezone.utc)
    assert start == end - timedelta(hours=24)
    # Previous-evening activity at 20:31 ET is inside the next-morning window.
    previous_evening_trade = datetime(2026, 12, 31, 1, 31, 23, tzinfo=timezone.utc)
    assert start <= previous_evening_trade <= end
    assert kwargs['transaction_types'] == 'TRADE'


def buy(activity_id=123, cost=-50, account_number='47880358'):
    return {
        "activityId": activity_id,
        "accountNumber": account_number,
        "type": "TRADE",
        "status": "VALID",
        "tradeDate": "2026-08-04T14:30:00+0000",
        "transferItems": [{
            "instrument": {"assetType": "EQUITY", "symbol": "SCHD"},
            "amount": 1.5,
            "price": 33.33,
            "cost": cost,
            "positionEffect": "OPENING",
        }],
    }


def test_extract_trade_details_identifies_buy_and_sell():
    assert bot.extract_trade_details(buy())['instruction'] == 'BUY'
    assert bot.extract_trade_details(buy(cost=50))['instruction'] == 'SELL'


def test_extract_trade_details_ignores_currency_fee_legs():
    transaction = buy()
    transaction['transferItems'].insert(0, {
        "instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
        "amount": 0, "price": 0, "cost": 0, "feeType": "COMMISSION",
    })
    details = bot.extract_trade_details(transaction)
    assert details['symbol'] == 'SCHD'
    assert details['account_number'] == '47880358'


def test_extract_trade_details_ignores_invalid_activity():
    transaction = buy()
    transaction['status'] = 'PENDING'
    assert bot.extract_trade_details(transaction) is None


def test_db_account_mapping_uses_optional_schwab_account_number():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [(4, '47880358'), (9, '74179538')]
    assert bot.get_db_account_mappings(conn) == {'47880358': 4, '74179538': 9}
    assert 'schwab_account_number' in cursor.execute.call_args.args[0]


def test_get_linked_schwab_accounts_maps_account_numbers_to_hashes():
    client = Mock()
    client.get_account_numbers.return_value.json.return_value = [
        {'accountNumber': '47880358', 'hashValue': 'hash-a'},
        {'accountNumber': '74179538', 'hashValue': 'hash-b'},
    ]
    assert bot.get_linked_schwab_accounts(client) == {
        '47880358': 'hash-a', '74179538': 'hash-b'
    }


def test_stage_buy_uses_account_activity_pair_and_processed_ledger():
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchone.return_value = (7,)
    details = bot.extract_trade_details(buy())
    assert bot.stage_buy(conn, 9, details) is True
    sql, params = conn.cursor.return_value.__enter__.return_value.execute.call_args.args
    assert 'ON CONFLICT (account_id, broker_activity_id) DO NOTHING' in sql
    assert 'processed_schwab_activities' in sql
    assert params[:2] == (9, '123')
    assert params[-2:] == (9, '123')


def test_stage_buy_rejects_missing_activity_id_or_account_number():
    conn = MagicMock()
    with pytest.raises(ValueError):
        bot.stage_buy(conn, 9, {"symbol": "SCHD", "trade_date": "2026-08-04T14:30:00+0000"})
    details = bot.extract_trade_details(buy())
    details['account_number'] = ''
    with pytest.raises(ValueError):
        bot.stage_buy(conn, 9, details)


def test_poll_account_once_stages_only_valid_buys_for_expected_account():
    client = Mock()
    client.get_transactions.return_value.json.return_value = [
        buy(), buy(124, 10), buy(125, -25, account_number='74179538')
    ]
    client.Transactions.TransactionType.TRADE = 'TRADE'
    conn = MagicMock()
    with patch.object(config, 'DRY_RUN', False), patch.object(bot, 'stage_buy', return_value=True) as stage:
        bot.poll_account_once(client, '47880358', 'hash-a', 4, conn, NY)
    stage.assert_called_once()
    conn.commit.assert_called_once()
    assert stage.call_args.args[1] == 4


def test_poll_account_once_dry_run_does_not_write():
    client = Mock()
    client.get_transactions.return_value.json.return_value = [buy()]
    client.Transactions.TransactionType.TRADE = 'TRADE'
    with patch.object(config, 'DRY_RUN', True), patch.object(bot, 'stage_buy') as stage:
        bot.poll_account_once(client, '47880358', 'hash-a', 4, MagicMock(), NY)
    stage.assert_not_called()


def test_promote_pending_inserts_ledger_then_deletes_staging_rows_atomically():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [
        (1, 4, '123', 'SCHD', 2, 30, date(2026, 8, 4))
    ]
    # First fetchone checks processed_schwab_activities and reports not processed.
    cursor.fetchone.return_value = None
    assert bot.promote_pending(conn, date(2026, 8, 4)) == 1
    assert conn.__enter__.called
    sql_calls = [call.args[0] for call in cursor.execute.call_args_list]
    assert any('INSERT INTO transactions' in sql for sql in sql_calls)
    assert any('INSERT INTO processed_schwab_activities' in sql for sql in sql_calls)
    assert any('DELETE FROM daily_storage_transactions' in sql for sql in sql_calls)
    assert not any('promoted_at' in sql for sql in sql_calls)


def test_cleanup_processed_activities_migrates_timestamp_and_protects_staged_rows():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 3

    assert bot.cleanup_processed_activities(conn, retention_days=7) == 3

    calls = cursor.execute.call_args_list
    assert "ADD COLUMN IF NOT EXISTS processed_at TIMESTAMPTZ" in calls[0].args[0]
    delete_sql = calls[1].args[0]
    assert "DELETE FROM processed_schwab_activities" in delete_sql
    assert "CURRENT_TIMESTAMP - (%s * INTERVAL '1 day')" in delete_sql
    assert "NOT EXISTS" in delete_sql
    assert "daily_storage_transactions" in delete_sql
    assert calls[1].args[1] == (7,)
    assert conn.__enter__.called


def test_cleanup_processed_activities_rejects_invalid_retention():
    with pytest.raises(ValueError, match="at least 1"):
        bot.cleanup_processed_activities(MagicMock(), retention_days=0)


def test_weekly_cleanup_runs_once_on_saturday():
    conn = MagicMock()
    saturday = date(2026, 12, 26)
    with patch.object(bot, "cleanup_processed_activities", return_value=2) as cleanup:
        completed = bot.weekly_cleanup_once(conn, saturday, None, retention_days=7)
        completed_again = bot.weekly_cleanup_once(conn, saturday, completed, retention_days=7)
        not_saturday = bot.weekly_cleanup_once(conn, date(2026, 12, 27), completed)

    assert completed == saturday
    assert completed_again == saturday
    assert not_saturday == saturday
    cleanup.assert_called_once_with(conn, retention_days=7)


def test_failed_weekly_cleanup_remains_eligible_for_retry():
    saturday = date(2026, 12, 26)
    with patch.object(bot, "cleanup_processed_activities", side_effect=RuntimeError("db unavailable")) as cleanup:
        with pytest.raises(RuntimeError, match="db unavailable"):
            bot.weekly_cleanup_once(MagicMock(), saturday, None)
    cleanup.assert_called_once()


def test_clock_parser_supports_minutes():
    assert bot._parse_clock('09:00').hour == 9
    assert bot._parse_clock('09:00').minute == 0
    assert bot._parse_clock('16:00').hour == 16



def test_end_of_day_promotion_runs_only_once_per_date():
    conn = MagicMock()
    today = date(2026, 12, 24)
    with patch.object(bot, "promote_pending", return_value=2) as promote, \
         patch.object(bot.log, "info") as log_info:
        completed = bot.promote_end_of_day_once(conn, today, None)
        completed_again = bot.promote_end_of_day_once(conn, today, completed)

    assert completed == today
    assert completed_again == today
    promote.assert_called_once_with(conn, today)
    log_info.assert_called_once()


def test_empty_end_of_day_promotion_is_quiet_but_marks_date_complete():
    conn = MagicMock()
    today = date(2026, 12, 24)
    with patch.object(bot, "promote_pending", return_value=0) as promote, \
         patch.object(bot.log, "info") as log_info:
        completed = bot.promote_end_of_day_once(conn, today, None)
        completed_again = bot.promote_end_of_day_once(conn, today, completed)

    assert completed == today
    assert completed_again == today
    promote.assert_called_once_with(conn, today)
    log_info.assert_not_called()


def test_failed_end_of_day_promotion_does_not_mark_date_complete():
    conn = MagicMock()
    today = date(2026, 12, 24)
    with patch.object(bot, "promote_pending", side_effect=RuntimeError("db unavailable")) as promote:
        with pytest.raises(RuntimeError, match="db unavailable"):
            bot.promote_end_of_day_once(conn, today, None)

    promote.assert_called_once_with(conn, today)


def test_sync_cash_balances_updates_each_mapped_database_account():
    client = Mock()
    client.get_account.side_effect = [
        Mock(**{"json.return_value": {"securitiesAccount": {"currentBalances": {"cashBalance": 125.50}}}}),
        Mock(**{"json.return_value": {"securitiesAccount": {"currentBalances": {"cashBalance": "987.65"}}}}),
    ]
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1

    updated = bot.sync_cash_balances(
        client,
        {"47880358": ("hash-a", 4), "74179538": ("hash-b", 9)},
        conn,
    )

    assert updated == 2
    assert client.get_account.call_args_list[0].args == ("hash-a",)
    assert client.get_account.call_args_list[1].args == ("hash-b",)
    assert cursor.execute.call_args_list[0].args == (
        "UPDATE accounts SET cash_balance = %s WHERE id = %s",
        (Decimal("125.5"), 4),
    )
    assert cursor.execute.call_args_list[1].args[1] == (Decimal("987.65"), 9)
    conn.__enter__.assert_called_once()


def test_sync_cash_balances_does_not_write_when_schwab_response_lacks_cash():
    client = Mock()
    client.get_account.return_value.json.return_value = {
        "securitiesAccount": {"currentBalances": {}}
    }
    conn = MagicMock()

    with pytest.raises(ValueError, match="missing currentBalances.cashBalance"):
        bot.sync_cash_balances(client, {"47880358": ("hash-a", 4)}, conn)

    conn.cursor.assert_not_called()
    conn.commit.assert_not_called()


def test_sync_cash_balances_rejects_non_finite_values():
    client = Mock()
    client.get_account.return_value.json.return_value = {
        "securitiesAccount": {"currentBalances": {"cashBalance": "NaN"}}
    }
    conn = MagicMock()

    with pytest.raises(ValueError, match="non-finite cash balance"):
        bot.sync_cash_balances(client, {"47880358": ("hash-a", 4)}, conn)

    conn.cursor.assert_not_called()


def test_sync_cash_balances_rolls_back_if_database_account_is_not_updated():
    client = Mock()
    client.get_account.return_value.json.return_value = {
        "securitiesAccount": {"currentBalances": {"cashBalance": 25.0}}
    }
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 0

    with pytest.raises(RuntimeError, match="updated 0"):
        bot.sync_cash_balances(client, {"47880358": ("hash-a", 4)}, conn)

    conn.rollback.assert_called_once()


def test_end_of_day_routine_promotes_then_synchronizes_cash():
    conn = MagicMock()
    client = Mock()
    mapped = {"47880358": ("hash-a", 4)}
    today = date(2026, 12, 24)
    with patch.object(bot, "promote_pending", return_value=1) as promote, \
         patch.object(bot, "sync_cash_balances", return_value=1) as sync:
        completed = bot.promote_end_of_day_once(conn, today, None, client, mapped)

    assert completed == today
    promote.assert_called_once_with(conn, today)
    sync.assert_called_once_with(client, mapped, conn)
