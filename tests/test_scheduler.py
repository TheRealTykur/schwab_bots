from datetime import date, datetime, time as dt_time, timezone
from unittest.mock import Mock

import pytest

from container import scheduler


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 0
        self._one = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        normalized = " ".join(sql.split()).lower()
        params = params or ()
        if normalized.startswith("insert into bot_schedule_runs"):
            bot, run_date = params[:2]
            key = (bot, run_date)
            if key not in self.conn.rows:
                status = "missed" if "'missed'" in normalized else "running"
                self.conn.rows[key] = {"status": status, "error": None}
                self._one = (1,)
            else:
                self._one = None
            self.rowcount = 1 if self._one else 0
        elif normalized.startswith("select status, error_message, started_at"):
            bot, run_date = params
            row = self.conn.rows.get((bot, run_date))
            self._one = (row["status"], row.get("error"), row.get("started_at")) if row else None
            self.rowcount = 1 if row else 0
        elif normalized.startswith("update bot_schedule_runs"):
            if "set alert_sent_at" in normalized:
                bot, run_date, _process_started_at = params
                row = self.conn.rows.get((bot, run_date))
                if row and row["status"] == "running" and row.get("stale") and not row.get("alerted"):
                    row["alerted"] = True
                    self._one = (1,)
                else:
                    self._one = None
            else:
                status, error, bot, run_date = params
                row = self.conn.rows.get((bot, run_date))
                if row and row["status"] == "running":
                    row.update(status=status, error=error)
                    self.rowcount = 1
                else:
                    self.rowcount = 0
                self._one = None
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")

    def fetchone(self):
        return self._one

    def fetchall(self):
        return getattr(self, "_all", [])


class FakeConnection:
    def __init__(self):
        self.rows = {}
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


def make_tick(now, *, connection=None, execute=None, alert=None, grace=10):
    connection = connection or FakeConnection()
    execute = execute or Mock()
    alert = alert or Mock()
    result = scheduler.scheduler_tick(
        "dca", now, connect_fn=lambda: connection, execute_fn=execute,
        alert_fn=alert, run_time=dt_time(9, 31), grace_minutes=grace,
    )
    return result, connection, execute, alert


def test_waits_until_scheduled_time():
    result, _, execute, _ = make_tick(datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc))
    assert result == "waiting"
    execute.assert_not_called()


def test_runs_once_inside_grace_window_and_records_success():
    connection = FakeConnection()
    execute = Mock()
    now = datetime(2026, 12, 24, 9, 36, tzinfo=timezone.utc)
    result, connection, execute, _ = make_tick(now, connection=connection, execute=execute)
    assert result == "succeeded"
    execute.assert_called_once_with("dca")
    assert connection.rows[("dca", date(2026, 12, 24))]["status"] == "succeeded"
    assert connection.closed


def test_does_not_execute_twice_for_same_bot_and_date():
    connection = FakeConnection()
    key = ("dca", date(2026, 12, 24))
    connection.rows[key] = {"status": "succeeded", "error": None}
    execute = Mock()
    result, _, execute, _ = make_tick(
        datetime(2026, 12, 24, 9, 36, tzinfo=timezone.utc), connection=connection, execute=execute
    )
    assert result == "already_succeeded"
    execute.assert_not_called()


def test_records_missed_and_never_executes_after_grace_window():
    connection = FakeConnection()
    execute = Mock()
    result, connection, execute, alert = make_tick(
        datetime(2026, 12, 24, 9, 42, tzinfo=timezone.utc), connection=connection, execute=execute
    )
    assert result == "missed"
    assert connection.rows[("dca", date(2026, 12, 24))]["status"] == "missed"
    execute.assert_not_called()
    alert.assert_called_once()


def test_failure_is_recorded_and_alerted_without_retry():
    connection = FakeConnection()
    execute = Mock(side_effect=RuntimeError("broker unavailable"))
    alert = Mock()
    result, connection, execute, alert = make_tick(
        datetime(2026, 12, 24, 9, 32, tzinfo=timezone.utc),
        connection=connection, execute=execute, alert=alert,
    )
    assert result == "failed"
    assert connection.rows[("dca", date(2026, 12, 24))] == {
        "status": "failed", "error": "RuntimeError: broker unavailable"
    }
    execute.assert_called_once()
    alert.assert_called_once()


def test_weekends_never_connect_or_execute():
    connect = Mock(side_effect=AssertionError("should not connect on weekends"))
    execute = Mock()
    result = scheduler.scheduler_tick(
        "dca", datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc), connect_fn=connect,
        execute_fn=execute,
    )
    assert result == "weekend"
    connect.assert_not_called()
    execute.assert_not_called()


def test_invalid_bot_name_is_rejected():
    with pytest.raises(ValueError, match="Unsupported scheduled bot"):
        scheduler.scheduler_tick("other", datetime.now(timezone.utc))


def test_negative_grace_is_rejected():
    with pytest.raises(ValueError, match="cannot be negative"):
        scheduler.scheduler_tick(
            "dca", datetime.now(timezone.utc), connect_fn=Mock(), grace_minutes=-1
        )


def test_prior_process_left_run_running_alerts_once_and_never_retries():
    connection = FakeConnection()
    key = ("dca", date(2026, 12, 24))
    connection.rows[key] = {"status": "running", "error": None, "stale": True}
    execute = Mock()
    alert = Mock()
    now = datetime(2026, 12, 24, 9, 42, tzinfo=timezone.utc)

    first = scheduler.scheduler_tick(
        "dca", now, connect_fn=lambda: connection, execute_fn=execute,
        alert_fn=alert, run_time=dt_time(9, 31), grace_minutes=10,
    )
    second = scheduler.scheduler_tick(
        "dca", now, connect_fn=lambda: connection, execute_fn=execute,
        alert_fn=alert, run_time=dt_time(9, 31), grace_minutes=10,
    )

    assert first == "already_recorded"
    assert second == "already_recorded"
    execute.assert_not_called()
    alert.assert_called_once()


def test_startup_scan_alerts_for_prior_day_orphaned_execution_once():
    class OrphanCursor(FakeCursor):
        def execute(self, sql, params=None):
            normalized = " ".join(sql.split()).lower()
            if normalized.startswith("update bot_schedule_runs") and "returning scheduled_date" in normalized:
                self._all = [(date(2026, 12, 23),)]
            else:
                super().execute(sql, params)

    class OrphanConnection(FakeConnection):
        def cursor(self):
            return OrphanCursor(self)

    connection = OrphanConnection()
    alert = Mock()
    count = scheduler.scan_orphaned_runs(connection, "dca", alert)
    assert count == 1
    alert.assert_called_once()
