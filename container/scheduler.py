"""Persistent, PostgreSQL-backed weekday scheduler for one-shot trading bots.

DCA and Balance remain ordinary one-shot strategies. This process supervises
one strategy and invokes it once per weekday at the configured local time.
A short grace period permits recovery from brief container restarts. Runs are
claimed in PostgreSQL before the strategy is invoked, so concurrent scheduler
instances cannot submit the same day's orders twice.

A run left in ``running`` after a crash is deliberately NOT retried: the broker
may have accepted an order even if the process died before recording success.
That state requires manual reconciliation against Schwab before any retry.
"""
from __future__ import annotations

import importlib
import logging
import os
import smtplib
import time
from datetime import datetime, time as dt_time, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import psycopg2

from config import master as master_config

log = logging.getLogger("container.scheduler")
CHECK_INTERVAL_SECONDS = 5
PROCESS_STARTED_AT = datetime.now().astimezone()
DEFAULT_RUN_TIME = "09:31"
DEFAULT_GRACE_MINUTES = 10
MODULES = {"dca": "bots.dca.bot", "balance": "bots.balance.bot"}


def _parse_clock(value: str) -> dt_time:
    hour, minute = value.split(":", 1)
    return dt_time(int(hour), int(minute))


def connect_to_db():
    """Connect using the same DB_* environment variables as db-scribe."""
    required = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError("Missing PostgreSQL environment variable(s): " + ", ".join(missing))
    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=os.environ.get("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=int(os.environ.get("DB_CONNECT_TIMEOUT", "5")),
    )


def claim_run(conn, bot_name: str, run_date):
    """Atomically claim a bot/date pair; return True only for the winner."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bot_schedule_runs (bot_name, scheduled_date, status)
                VALUES (%s, %s, 'running')
                ON CONFLICT (bot_name, scheduled_date) DO NOTHING
                RETURNING id
                """,
                (bot_name, run_date),
            )
            return cur.fetchone() is not None


def set_run_result(conn, bot_name: str, run_date, status: str, error_message=None):
    if status not in ("succeeded", "failed"):
        raise ValueError(f"Unsupported terminal scheduler status: {status}")
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE bot_schedule_runs
                SET status = %s,
                    finished_at = NOW(),
                    error_message = %s
                WHERE bot_name = %s AND scheduled_date = %s AND status = 'running'
                """,
                (status, error_message, bot_name, run_date),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"Could not mark {bot_name} on {run_date} as {status}")


def record_missed(conn, bot_name: str, run_date):
    """Record a missed window without ever running a stale trade strategy."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO bot_schedule_runs (bot_name, scheduled_date, status, started_at,
                                               finished_at, error_message)
                VALUES (%s, %s, 'missed', NULL, NOW(), %s)
                ON CONFLICT (bot_name, scheduled_date) DO NOTHING
                RETURNING id
                """,
                (bot_name, run_date, "Scheduler did not become available within the catch-up window."),
            )
            return cur.fetchone() is not None


def get_run_status(conn, bot_name: str, run_date):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, error_message, started_at FROM bot_schedule_runs "
            "WHERE bot_name = %s AND scheduled_date = %s",
            (bot_name, run_date),
        )
        return cur.fetchone()


def claim_stale_run_alert(conn, bot_name: str, run_date):
    """Return True once when this process finds a run started before it booted."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE bot_schedule_runs
                SET alert_sent_at = NOW()
                WHERE bot_name = %s AND scheduled_date = %s
                  AND status = 'running' AND alert_sent_at IS NULL
                  AND started_at < %s
                RETURNING id
                """,
                (bot_name, run_date, PROCESS_STARTED_AT),
            )
            return cur.fetchone() is not None


def scan_orphaned_runs(conn, bot_name: str, alert_fn):
    """On process startup, alert for any older run left in ``running`` state."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE bot_schedule_runs
                SET alert_sent_at = NOW()
                WHERE bot_name = %s AND status = 'running'
                  AND started_at < %s AND alert_sent_at IS NULL
                RETURNING scheduled_date
                """,
                (bot_name, PROCESS_STARTED_AT),
            )
            orphaned_dates = [row[0] for row in cur.fetchall()]
    for run_date in orphaned_dates:
        message = (f"{bot_name} has a PostgreSQL run record stuck in 'running' for "
                   f"{run_date}. The previous process may have submitted an order before "
                   "crashing. It was NOT retried. Reconcile Schwab orders/activity before retrying.")
        log.critical(message)
        try:
            alert_fn(f"Schwab {bot_name}: execution outcome uncertain", message)
        except Exception:
            log.exception("Could not send uncertain-execution alert for %s on %s.", bot_name, run_date)
    return len(orphaned_dates)


def alert_if_uncertain(conn, bot_name: str, run_date, alert_fn):
    """Alert once if a prior scheduler process left this date in ``running``."""
    existing = get_run_status(conn, bot_name, run_date)
    if not existing or existing[0] != "running":
        return False
    if not claim_stale_run_alert(conn, bot_name, run_date):
        return False
    message = (f"{bot_name} has a PostgreSQL run record stuck in 'running' for "
               f"{run_date}. The previous process may have submitted an order before "
               "crashing. It was NOT retried. Reconcile Schwab orders/activity before retrying.")
    log.critical(message)
    try:
        alert_fn(f"Schwab {bot_name}: execution outcome uncertain", message)
    except Exception:
        log.exception("Could not send uncertain-execution alert for %s.", bot_name)
    return True


def send_alert(subject: str, body: str):
    """Send an optional SMTP alert; log clearly when email is not configured."""
    host = os.environ.get("ALERT_SMTP_HOST")
    recipient = os.environ.get("ALERT_EMAIL_TO")
    sender = os.environ.get("ALERT_EMAIL_FROM") or os.environ.get("ALERT_SMTP_USER")
    if not (host and recipient and sender):
        log.warning("Email alert not sent (configure ALERT_SMTP_HOST, ALERT_EMAIL_TO, and ALERT_EMAIL_FROM). %s", subject)
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)
    port = int(os.environ.get("ALERT_SMTP_PORT", "587"))
    username = os.environ.get("ALERT_SMTP_USER", "")
    password = os.environ.get("ALERT_SMTP_PASSWORD", "")
    use_ssl = os.environ.get("ALERT_SMTP_SSL", "false").lower() in ("1", "true", "yes")
    if use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            smtp.starttls()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    return True


def scheduler_tick(bot_name: str, now: datetime, *, connect_fn=None, execute_fn=None,
                   alert_fn=None, run_time=None, grace_minutes=None):
    """Evaluate one scheduler tick. Split out so timing and failure paths are testable."""
    if bot_name not in MODULES:
        raise ValueError(f"Unsupported scheduled bot: {bot_name}")
    connect_fn = connect_fn or connect_to_db
    execute_fn = execute_fn or (lambda name: importlib.import_module(MODULES[name]).main())
    alert_fn = alert_fn or send_alert
    run_time = run_time or _parse_clock(os.environ.get("BOT_SCHEDULE_TIME", DEFAULT_RUN_TIME))
    grace_minutes = (int(os.environ.get("BOT_SCHEDULE_GRACE_MINUTES", DEFAULT_GRACE_MINUTES))
                     if grace_minutes is None else int(grace_minutes))
    if grace_minutes < 0:
        raise ValueError("BOT_SCHEDULE_GRACE_MINUTES cannot be negative")

    local_date = now.date()
    if now.weekday() >= 5:
        return "weekend"

    scheduled = datetime.combine(local_date, run_time, tzinfo=now.tzinfo)
    deadline = scheduled + timedelta(minutes=grace_minutes)
    if now < scheduled:
        return "waiting"
    if now > deadline:
        # Persist the missed status once. If the DB is unavailable, the next
        # tick tries again; no trade is run outside the grace window.
        conn = connect_fn()
        try:
            created = record_missed(conn, bot_name, local_date)
            if created:
                log.error("%s missed its %s schedule; catch-up window ended at %s.",
                          bot_name, local_date, deadline.isoformat())
                try:
                    alert_fn(f"Schwab {bot_name}: scheduled run missed",
                             f"{bot_name} did not start by {deadline.isoformat()}. No trades were submitted.")
                except Exception:
                    log.exception("Could not send missed-run alert for %s.", bot_name)
                return "missed"
            alert_if_uncertain(conn, bot_name, local_date, alert_fn)
            return "already_recorded"
        finally:
            conn.close()

    conn = connect_fn()
    try:
        claimed = claim_run(conn, bot_name, local_date)
        if not claimed:
            existing = get_run_status(conn, bot_name, local_date)
            status = existing[0] if existing else "unknown"
            if status == "running":
                alert_if_uncertain(conn, bot_name, local_date, alert_fn)
            return f"already_{status}"

        log.info("Starting scheduled %s run for %s (local time %s).", bot_name, local_date, now.isoformat())
        try:
            execute_fn(bot_name)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:4000]
            set_run_result(conn, bot_name, local_date, "failed", error)
            log.exception("Scheduled %s run failed; automatic retry is disabled.", bot_name)
            try:
                alert_fn(f"Schwab {bot_name}: scheduled run failed",
                         f"{bot_name} failed on {local_date}. Automatic retry is disabled.\n\n{error}\n\n"
                         "Check the bot logs and Schwab order/activity history before manually retrying.")
            except Exception:
                log.exception("Could not send failure alert for %s.", bot_name)
            return "failed"
        set_run_result(conn, bot_name, local_date, "succeeded")
        log.info("Scheduled %s run completed successfully for %s.", bot_name, local_date)
        return "succeeded"
    finally:
        conn.close()


def run_forever(bot_name: str):
    if bot_name not in MODULES:
        raise ValueError(f"Unsupported scheduled bot: {bot_name}")
    tz = ZoneInfo(master_config.LOCAL_TIMEZONE)
    run_time = _parse_clock(os.environ.get("BOT_SCHEDULE_TIME", DEFAULT_RUN_TIME))
    grace = int(os.environ.get("BOT_SCHEDULE_GRACE_MINUTES", DEFAULT_GRACE_MINUTES))
    log.info("%s scheduler active: weekdays at %s %s (catch-up grace: %d minutes)",
             bot_name, run_time.strftime("%H:%M"), master_config.LOCAL_TIMEZONE, grace)
    orphan_scan_complete = False
    while True:
        if not orphan_scan_complete:
            try:
                conn = connect_to_db()
                try:
                    scan_orphaned_runs(conn, bot_name, send_alert)
                finally:
                    conn.close()
                orphan_scan_complete = True
            except Exception:
                log.exception("Could not scan prior %s executions; will retry the scan.", bot_name)
        try:
            scheduler_tick(bot_name, datetime.now(tz), run_time=run_time, grace_minutes=grace)
        except Exception:
            log.exception("%s scheduler tick failed; it will check again in %d seconds.",
                          bot_name, CHECK_INTERVAL_SECONDS)
        time.sleep(CHECK_INTERVAL_SECONDS)
