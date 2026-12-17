"""Atomic preflight checks, reservations and reconciliation in SQLite."""
import sqlite3
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

from .pricing import amount, money

T = TypeVar("T")

HISTORY_DAYS = (7, 14, 30)


def _history_days(value):
    if type(value) is not int or value not in HISTORY_DAYS:
        raise ValueError("History must be 7, 14 or 30 days")
    return value


class BudgetExceeded(Exception):
    """A budget would be exceeded before dispatch."""


class DuplicateRequest(Exception):
    """An idempotency key already belongs to a recorded request."""


@dataclass(frozen=True)
class Report:
    period: str
    start: str
    limit: int
    spent: int
    held: int
    requests: int
    pending: int
    alert_percent: int

    @property
    def remaining(self) -> int:
        return self.limit - self.spent - self.held

    @property
    def alert(self) -> bool:
        return (self.spent + self.held) * 100 >= self.limit * self.alert_percent


@dataclass(frozen=True)
class Reservation:
    """An unresolved hold with its original UTC date and non-sensitive label."""

    ticket: str
    day: str
    label: str
    estimate: int


def _starts(day: date):
    return {
        "daily": day.isoformat(),
        "weekly": (day - timedelta(days=day.weekday())).isoformat(),
        "monthly": day.replace(day=1).isoformat(),
    }


def _tag(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or not value.isprintable():
        raise ValueError("Use a label or key of 1 to 128 printable characters")
    return value


class Budget:
    """Share one budget file across local workers. Amounts are microdollars."""

    def __init__(self, path: str | Path, *, monthly_limit: int,
                 daily_limit: int | None = None, weekly_limit: int | None = None,
                 alert_percent: int = 80):
        if str(path) in ("", ":memory:"):
            raise ValueError("A persistent ledger path is required")
        self.path = Path(path).expanduser().resolve()
        if not 1 <= amount(alert_percent) <= 100:
            raise ValueError("Alert percent must be 1 to 100")
        self.alert_percent = alert_percent
        self._limits = {"monthly": amount(monthly_limit)}
        for key, limit in (("daily", daily_limit), ("weekly", weekly_limit)):
            if limit is not None:
                self._limits[key] = amount(limit)
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise ValueError("Refusing to initialize a non-empty database")
                db.execute("PRAGMA user_version=1")
            elif version != 1:
                raise ValueError("Unknown ledger version")
            db.execute("CREATE TABLE IF NOT EXISTS limits "
                       "(period TEXT PRIMARY KEY, cap INTEGER NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                ticket TEXT PRIMARY KEY, day TEXT NOT NULL, label TEXT NOT NULL,
                request_key TEXT UNIQUE, estimate INTEGER NOT NULL, actual INTEGER
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS calls_day ON calls(day)")
            db.execute("""CREATE TABLE IF NOT EXISTS totals (
                period TEXT, start TEXT, spent INTEGER DEFAULT 0, held INTEGER DEFAULT 0,
                requests INTEGER DEFAULT 0, pending INTEGER DEFAULT 0,
                PRIMARY KEY (period, start),
                CHECK (typeof(spent)='integer' AND held >= 0 AND pending >= 0)
            )""")
            if not db.execute("SELECT 1 FROM limits").fetchone():
                db.executemany("INSERT INTO limits VALUES (?, ?)", self._limits.items())
            self._check_limits(db)

    @staticmethod
    def _today():
        return datetime.now(timezone.utc).date()

    @classmethod
    def open(cls, path: str | Path, *, alert_percent: int = 80) -> "Budget":
        """Reopen an existing ledger with its original caps."""
        path = Path(path).expanduser().resolve()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            limits = dict(db.execute("SELECT period, cap FROM limits"))
        return cls(path, monthly_limit=limits["monthly"], daily_limit=limits.get("daily"),
                   weekly_limit=limits.get("weekly"), alert_percent=alert_percent)

    @contextmanager
    def _transaction(self, *, write=True):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _check_limits(self, db):
        if dict(db.execute("SELECT period, cap FROM limits")) != self._limits:
            raise ValueError("Configured limits differ from this ledger")

    def _reports(self, db, day):
        self._check_limits(db)
        for period, start in _starts(day).items():
            if period in self._limits:
                totals = db.execute(
                    "SELECT spent, held, requests, pending FROM totals "
                    "WHERE period=? AND start=?", (period, start)
                ).fetchone() or (0, 0, 0, 0)
                yield Report(period, start, self._limits[period], *totals, self.alert_percent)

    def reports(self, day: date | None = None) -> list[Report]:
        """Summarize each enabled calendar window containing day (default UTC today)."""
        with self._transaction(write=False) as db:
            return list(self._reports(db, day or self._today()))

    def reserve(self, estimate: int, *, key: str | None = None, label: str = "other") -> str:
        """Reserve a positive upper bound before dispatch. Return a recovery ticket."""
        if not amount(estimate):
            raise ValueError("A reservation must be positive")
        if key is not None:
            _tag(key)
        _tag(label)
        with self._transaction() as db:
            day = self._today()
            if key is not None and db.execute(
                "SELECT 1 FROM calls WHERE request_key=?", (key,)
            ).fetchone():
                raise DuplicateRequest("Request key already recorded")
            for report in self._reports(db, day):
                if estimate > report.remaining:
                    raise BudgetExceeded(
                        f"{report.period} budget has {money(report.remaining)} available, "
                        f"request needs {money(estimate)}"
                    )
                db.execute("""INSERT INTO totals(period, start, held, requests, pending)
                    VALUES (?, ?, ?, 1, 1) ON CONFLICT(period, start) DO UPDATE SET
                    held=held+excluded.held, requests=requests+1, pending=pending+1""",
                           (report.period, report.start, estimate))
            ticket = uuid4().hex
            db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, NULL)",
                       (ticket, day.isoformat(), label, key, estimate))
            return ticket

    def pending(self) -> dict[str, int]:
        """Return unresolved ticket IDs and estimates across all months."""
        with self._transaction(write=False) as db:
            return dict(db.execute("SELECT ticket, estimate FROM calls WHERE actual IS NULL"))

    def pending_details(self) -> list[Reservation]:
        """Return unresolved reservations oldest first, without request keys."""
        with self._transaction(write=False) as db:
            return [Reservation(*row) for row in db.execute(
                "SELECT ticket, day, label, estimate FROM calls "
                "WHERE actual IS NULL ORDER BY day, rowid")]

    def _apply_settlement(self, db, ticket: str, day: str, estimate: int, actual: int) -> None:
        db.execute("UPDATE calls SET actual=? WHERE ticket=?", (actual, ticket))
        for period, start in _starts(date.fromisoformat(day)).items():
            if period in self._limits:
                db.execute("""UPDATE totals SET spent=spent+?, held=held-?, pending=pending-1
                    WHERE period=? AND start=?""", (actual, estimate, period, start))

    def settle(self, ticket: str, actual: int) -> None:
        """Record a charge against the original windows, including overruns."""
        amount(actual)
        with self._transaction() as db:
            self._check_limits(db)
            row = db.execute("SELECT day, estimate, actual FROM calls WHERE ticket=?",
                             (ticket,)).fetchone()
            if row is None:
                raise KeyError("Unknown ticket")
            day, estimate, previous = row
            if previous is not None:
                if previous != actual:
                    raise ValueError("Ticket already settled with a different amount")
                return
            self._apply_settlement(db, ticket, day, estimate, actual)

    def settle_by_key(self, key: str, actual: int) -> None:
        """Resolve the open reservation for an idempotency key and record its final charge."""
        _tag(key)
        amount(actual)
        with self._transaction() as db:
            self._check_limits(db)
            rows = db.execute(
                "SELECT ticket, day, estimate, actual FROM calls WHERE request_key=?",
                (key,),
            ).fetchall()
            if not rows:
                raise KeyError("Unknown request key")
            open_rows = [row for row in rows if row[3] is None]
            if not open_rows:
                raise ValueError("Request key already settled")
            if len(open_rows) > 1:
                raise ValueError("Request key matches multiple open reservations")
            ticket, day, estimate, _ = open_rows[0]
            self._apply_settlement(db, ticket, day, estimate, actual)

    def cancel(self, ticket: str) -> None:
        """Release a reservation only after confirming zero cost."""
        self.settle(ticket, 0)

    def run(self, estimate: int, send: Callable[[], T], charge: Callable[[T], int],
            *, key: str | None = None, label: str = "other") -> T:
        """Invoke once. A failed call or unknown charge leaves a hold for reconciliation."""
        ticket = self.reserve(estimate, key=key, label=label)
        response = send()
        self.settle(ticket, charge(response))
        return response

    def snapshot(self, history_days: int = 14, *, days: int | None = None):
        """Read current limits, daily history and month-to-date groups consistently.

        ``history_days`` (alias ``days``) selects 7, 14 or 30 days of daily
        history ending today (UTC), defaulting to 14. The UTC calendar
        reports and month-to-date groups are independent of this range.
        Days with no settled calls are included with a spend of zero.
        """
        if days is not None:
            history_days = days
        history_days = _history_days(history_days)
        with self._transaction(write=False) as db:
            today = self._today()
            reports = list(self._reports(db, today))
            groups = db.execute("""
                SELECT label, COUNT(*), COALESCE(SUM(actual), 0),
                       SUM(CASE WHEN actual IS NULL THEN estimate ELSE 0 END)
                FROM calls WHERE day BETWEEN ? AND ?
                GROUP BY label ORDER BY 3 DESC, 4 DESC, label
            """, (today.replace(day=1).isoformat(), today.isoformat())).fetchall()
            first = today - timedelta(days=history_days - 1)
            history = dict(db.execute("""
                SELECT day, COALESCE(SUM(actual), 0) FROM calls
                WHERE day BETWEEN ? AND ? GROUP BY day
            """, (first.isoformat(), today.isoformat())))
            day_names = [(first + timedelta(days=i)).isoformat() for i in range(history_days)]
            return reports, groups, [(day, history.get(day, 0)) for day in day_names]
