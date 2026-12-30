from unittest.mock import Mock, patch

from bots.balance import bot
from bots.balance import config


def test_plan_buys_returns_empty_for_zero_account_value():
    assert bot.plan_buys(
        0,
        {"SCHD": 0, "SCHG": 0, "SWPPX": 0},
        {"SCHD": 100, "SCHG": 100, "SWPPX": 100},
    ) == {}


def test_plan_buys_returns_empty_when_positions_are_at_target():
    position_values = {
        "SCHD": 1500,
        "SCHG": 5500,
        "SWPPX": 3000,
    }
    prices = {"SCHD": 100, "SCHG": 100, "SWPPX": 100}

    assert bot.plan_buys(0, position_values, prices) == {}


def test_plan_buys_never_spends_more_than_available_cash():
    cash = 250
    position_values = {"SCHD": 1000, "SCHG": 1000, "SWPPX": 1000}
    prices = {"SCHD": 100, "SCHG": 100, "SWPPX": 100}

    result = bot.plan_buys(cash, position_values, prices)
    total_cost = sum(result[ticker] * prices[ticker] for ticker in result)

    assert total_cost <= cash


def test_plan_buys_only_buys_underweight_securities():
    position_values = {
        "SCHD": 1500,
        "SCHG": 7000,
        "SWPPX": 1500,
    }
    prices = {"SCHD": 100, "SCHG": 100, "SWPPX": 100}

    result = bot.plan_buys(0, position_values, prices)

    assert result == {}


def test_plan_buys_prefers_largest_allocation_gap():
    position_values = {
        "SCHD": 500,
        "SCHG": 5000,
        "SWPPX": 2500,
    }
    prices = {"SCHD": 100, "SCHG": 100, "SWPPX": 100}

    result = bot.plan_buys(100, position_values, prices)

    assert result == {"SCHD": 1}


def test_plan_buys_skips_unaffordable_underweight_security():
    position_values = {
        "SCHD": 500,
        "SCHG": 5000,
        "SWPPX": 2500,
    }
    prices = {"SCHD": 1000, "SCHG": 100, "SWPPX": 100}

    result = bot.plan_buys(100, position_values, prices)

    assert "SCHD" not in result


def test_rebalance_place_buy_dry_run_does_not_submit_order():
    client = Mock()

    with patch.object(config, "DRY_RUN", True):
        assert bot.place_buy(client, "hash", "SCHG", 2, 100.0) is True

    client.place_order.assert_not_called()


def test_rebalance_place_buy_live_mode_submits_order():
    client = Mock()
    response = Mock(status_code=201)
    client.place_order.return_value = response
    order = object()

    with patch.object(config, "DRY_RUN", False), patch.object(
        bot, "equity_buy_market", return_value=Mock(build=Mock(return_value=order))
    ) as buy_market:
        assert bot.place_buy(client, "hash", "SCHG", 2, 100.0) is True

    buy_market.assert_called_once_with("SCHG", 2)
    client.place_order.assert_called_once_with("hash", order)
    assert response.status_code == 201


def test_rebalance_get_account_hash_uses_configured_hash():
    client = Mock()

    with patch.object(config, "ACCOUNT_HASH", "configured-hash"):
        assert bot.AccountSupport.get_hash(client, config.ACCOUNT_HASH) == "configured-hash"

    client.get_account_numbers.assert_not_called()


def test_plan_buys_excludes_dollar_based_swppx_from_share_orders():
    position_values = {"SCHD": 500, "SCHG": 5000, "SWPPX": 1000}
    prices = {"SCHD": 100, "SCHG": 100, "SWPPX": 18.93}

    result = bot.plan_buys(500, position_values, prices)

    assert "SWPPX" not in result
    assert set(result).issubset({"SCHD", "SCHG"})


def test_place_buy_logs_and_classifies_confirmed_client_rejection():
    client = Mock()
    client.place_order.return_value = Mock(
        status_code=400, text='{"message":"invalid order"}', headers={}
    )
    order = object()

    with patch.object(config, "DRY_RUN", False), patch.object(
        bot, "equity_buy_market", return_value=Mock(build=Mock(return_value=order))
    ):
        try:
            bot.place_buy(client, "hash", "SCHG", 2, 100.0)
        except bot.OrderRejectedError as exc:
            assert "HTTP 400" in str(exc)
            assert "invalid order" in str(exc)
        else:
            raise AssertionError("Expected OrderRejectedError")


def test_place_buy_classifies_server_error_as_uncertain_and_does_not_retry():
    client = Mock()
    client.place_order.return_value = Mock(
        status_code=500, text='{"message":"internal error"}', headers={}
    )
    order = object()

    with patch.object(config, "DRY_RUN", False), patch.object(
        bot, "equity_buy_market", return_value=Mock(build=Mock(return_value=order))
    ):
        try:
            bot.place_buy(client, "hash", "SCHG", 2, 100.0)
        except bot.OrderSubmissionUncertainError as exc:
            assert "HTTP 500" in str(exc)
            assert "internal error" in str(exc)
        else:
            raise AssertionError("Expected OrderSubmissionUncertainError")

    client.place_order.assert_called_once_with("hash", order)


def test_main_continues_after_confirmed_rejection_then_marks_run_failed():
    client = Mock()
    with patch.object(bot.AccountSupport, "get_client", return_value=client), \
         patch.object(bot.AccountSupport, "get_hash", return_value="hash"), \
         patch.object(bot.AccountSupport, "get_account_snapshot", return_value=(100, {})), \
         patch.object(bot.MarketData, "get_current_prices", return_value={"SCHG": 100, "SCHD": 100, "SWPPX": 18.93}), \
         patch.object(bot, "plan_buys", return_value={"SCHG": 1, "SCHD": 1}), \
         patch.object(bot, "place_buy", side_effect=[bot.OrderRejectedError("rejected"), True]) as place_buy:
        try:
            bot.main()
        except bot.BalanceRunError as exc:
            assert "SCHG" in str(exc)
        else:
            raise AssertionError("Expected BalanceRunError")

    assert place_buy.call_count == 2
    assert [call.args[2] for call in place_buy.call_args_list] == ["SCHG", "SCHD"]


def test_main_stops_after_uncertain_submission():
    client = Mock()
    with patch.object(bot.AccountSupport, "get_client", return_value=client), \
         patch.object(bot.AccountSupport, "get_hash", return_value="hash"), \
         patch.object(bot.AccountSupport, "get_account_snapshot", return_value=(100, {})), \
         patch.object(bot.MarketData, "get_current_prices", return_value={"SCHG": 100, "SCHD": 100, "SWPPX": 18.93}), \
         patch.object(bot, "plan_buys", return_value={"SCHG": 1, "SCHD": 1}), \
         patch.object(bot, "place_buy", side_effect=bot.OrderSubmissionUncertainError("unknown")) as place_buy:
        try:
            bot.main()
        except bot.BalanceRunError as exc:
            assert "SCHG" in str(exc)
        else:
            raise AssertionError("Expected BalanceRunError")

    place_buy.assert_called_once()
    assert place_buy.call_args.args[2] == "SCHG"
