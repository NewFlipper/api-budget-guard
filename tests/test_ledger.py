import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from api_budget_guard import Budget, BudgetExceeded, DuplicateRequest


class BudgetTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "local.db"
        self.b = Budget(self.path, monthly_limit=1000, weekly_limit=500, daily_limit=100)
        clock = patch.object(Budget, "_today", return_value=date(2026, 12, 12))
        self.day = clock.start()
        self.addCleanup(clock.stop)

    def test_open_and_independent_lifetimes(self):
        ticket = self.b.reserve(80)
        second = Budget.open(self.path)
        self.assertEqual(second.pending(), {ticket: 80})
        self.assertEqual([r.alert for r in second.reports()], [True, False, False])
        second.settle(ticket, 20)
        for r in self.b.reports():
            self.assertEqual((r.spent, r.held, r.requests, r.pending), (20, 0, 1, 0))

    def test_alert_config(self):
        self.b.reserve(60)
        self.assertFalse(self.b.reports()[0].alert)
        self.assertTrue(Budget.open(self.path, alert_percent=60).reports()[0].alert)

    def test_invalid_and_mismatched_config(self):
        for path in ("", ":memory:"):
            with self.assertRaises(ValueError):
                Budget(path, monthly_limit=2)
        for percent in (0, 101, -1, True):
            with self.assertRaises(ValueError):
                Budget.open(self.path, alert_percent=percent)
        with self.assertRaises(ValueError):
            Budget(self.path, monthly_limit=1000)
        with self.assertRaises(sqlite3.OperationalError):
            Budget.open(self.path.parent / "missing")
        self.assertFalse((self.path.parent / "missing").exists())

    def test_unrelated_database_and_unsupported_version(self):
        other = self.path.parent / "other.db"
        db = sqlite3.connect(other)
        try:
            db.execute("CREATE TABLE other(col)")
            with self.assertRaises(ValueError):
                Budget(other, monthly_limit=5)
            db.execute("PRAGMA user_version=2")
            with self.assertRaises(ValueError):
                Budget(other, monthly_limit=5)
        finally:
            db.close()

    def test_cancel_exact_limit_and_replay(self):
        ticket = self.b.reserve(100, key="first")
        with self.assertRaises(BudgetExceeded):
            self.b.reserve(1)
        self.b.cancel(ticket)
        self.b.cancel(ticket)
        self.assertEqual(self.b.reports()[0].remaining, 100)
        with self.assertRaises(DuplicateRequest):
            self.b.reserve(10, key="first")

    def test_replayed_charge_is_idempotent(self):
        t = self.b.reserve(45)
        self.b.settle(t, 20)
        self.b.settle(t, 20)
        with self.assertRaises(ValueError):
            self.b.settle(t, 19)
        with self.assertRaises(KeyError):
            self.b.settle("unknown", 12)
        self.assertEqual(self.b.reports()[0].spent, 20)

    def test_settle_by_key(self):
        self.day.return_value = date(2026, 12, 31)
        ticket = self.b.reserve(50, key="task-42", label="worker")
        self.day.return_value = date(2027, 1, 1)
        self.b.settle_by_key("task-42", 35)
        self.assertEqual(self.b.pending(), {})
        self.assertEqual(self.b.reports(date(2026, 12, 31))[2].spent, 35)
        self.assertEqual(self.b.reports(date(2026, 12, 31))[2].held, 0)
        with self.assertRaises(ValueError):
            self.b.settle_by_key("task-42", 35)
        with self.assertRaises(ValueError):
            self.b.settle_by_key("task-42", 20)
        with self.assertRaises(KeyError):
            self.b.settle_by_key("missing-key", 10)
        for bad_key in ("", "a" * 129, "bad\n", 123):
            with self.assertRaises(ValueError):
                self.b.settle_by_key(bad_key, 10)
        # Ticket-based settle remains idempotent for the settled reservation.
        self.b.settle(ticket, 35)

    def test_settle_by_key_concurrent_single_winner(self):
        self.b.reserve(40, key="race-key")

        def attempt(_):
            try:
                Budget.open(self.path).settle_by_key("race-key", 25)
            except ValueError:
                return "already-settled"
            return "settled"

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt, range(10)))
        self.assertEqual(results.count("settled"), 1)
        self.assertEqual(results.count("already-settled"), 9)
        self.assertEqual(self.b.reports()[0].spent, 25)
        self.assertEqual(self.b.reports()[0].held, 0)

    def test_record_actual_overrun(self):
        self.b.settle(self.b.reserve(50), 120)
        self.assertEqual(self.b.reports()[0].remaining, -20)
        with self.assertRaises(BudgetExceeded):
            self.b.reserve(1)

    def test_cross_month_and_week(self):
        self.day.return_value = date(2026, 12, 31)
        t = self.b.reserve(50)
        self.day.return_value = date(2027, 1, 1)
        self.assertEqual([r.held for r in self.b.reports()], [0, 50, 0])
        self.b.settle(t, 35)
        self.assertEqual([r.spent for r in self.b.reports()], [0, 35, 0])
        self.day.return_value = date(2027, 1, 4)
        self.assertEqual([r.spent for r in self.b.reports()], [0, 0, 0])
        self.assertEqual(self.b.reports(date(2026, 12, 31))[2].spent, 35)

    def test_later_limit_failure_rolls_back_earlier_updates(self):
        for name, limits in (("w", {"weekly_limit": 20, "monthly_limit": 60}),
                             ("m", {"weekly_limit": 60, "monthly_limit": 20})):
            b = Budget(self.path.parent / name, daily_limit=100, **limits)
            with self.assertRaises(BudgetExceeded):
                b.reserve(30, key="ok-to-retry")
            self.assertEqual(sum(r.held for r in b.reports()), 0)
            b.reserve(10, key="ok-to-retry")
            self.assertEqual([r.requests for r in b.reports()], [1, 1, 1])

    def test_month_only_and_zero_limit(self):
        other = Budget(self.path.parent / "new.db", monthly_limit=0)
        self.assertEqual(len(other.reports()), 1)
        with self.assertRaises(BudgetExceeded):
            other.reserve(1)

    def test_invalid_values_and_labels(self):
        for n in (-1, 0, True, 2**63, "10", 0.5):
            with self.assertRaises(ValueError):
                self.b.reserve(n)
        for label in ("", "a" * 129, "bad\n", 2):
            with self.assertRaises(ValueError):
                self.b.reserve(1, label=label)
        with self.assertRaises(ValueError):
            self.b.reserve(1, key="")
        t = self.b.reserve(5)
        with self.assertRaises(ValueError):
            self.b.settle(t, -1)
        self.assertEqual(self.b.pending(), {t: 5})

    def test_concurrent_calls_cannot_overspend(self):
        def attempt(_):
            try:
                Budget.open(self.path).reserve(10)
            except BudgetExceeded:
                return False
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(32))), 10)
        self.assertEqual(len(self.b.pending()), 10)

    def test_concurrent_deduplication(self):
        send = Mock(return_value="ok")

        def attempt(_):
            try:
                return self.b.run(1, send, lambda response: 1, key="same")
            except DuplicateRequest:
                return "skipped"

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(attempt, range(15))).count("ok"), 1)
        send.assert_called_once()

    def test_failed_dispatch_and_unknown_charge_keep_holds(self):
        with self.assertRaises(TimeoutError):
            self.b.run(10, Mock(side_effect=TimeoutError), lambda response: 0)
        with self.assertRaises(KeyError):
            self.b.run(20, dict, lambda response: response["charge"])
        self.assertEqual(sorted(self.b.pending().values()), [10, 20])
        send = Mock()
        with self.assertRaises(BudgetExceeded):
            self.b.run(90, send, lambda response: 1)
        send.assert_not_called()

    def test_pending_details_keep_original_date_and_label(self):
        self.day.return_value = date(2026, 11, 3)
        old = self.b.reserve(7, label="old", key="secret")
        self.day.return_value = date(2026, 12, 12)
        first = self.b.reserve(9, label="same")
        second = self.b.reserve(9, label="same")
        settled = self.b.reserve(5, label="done")
        self.b.settle(settled, 4)
        details = self.b.pending_details()
        self.assertEqual([(r.ticket, r.day, r.label, r.estimate) for r in details],
                         [(old, "2026-11-03", "old", 7),
                          (first, "2026-12-12", "same", 9),
                          (second, "2026-12-12", "same", 9)])
        self.assertEqual(self.b.pending(), {old: 7, first: 9, second: 9})
        self.assertNotIn("secret", repr(details))

    def test_aggregates_include_pending(self):
        self.b.settle(self.b.reserve(35, label="a"), 12)
        self.b.reserve(16, label="a")
        reports, groups, days = self.b.snapshot()
        self.assertEqual(groups, [("a", 2, 12, 16)])
        self.assertEqual(days[-1], ("2026-12-12", 12))
        self.assertEqual(len(days), 14)
        self.assertEqual(reports[-1].remaining, 972)

    def test_snapshot_history_ranges(self):
        self.b.settle(self.b.reserve(35, label="a"), 12)
        self.assertEqual(self.b.snapshot(), self.b.snapshot(14))
        self.assertEqual(self.b.snapshot(days=7), self.b.snapshot(7))
        baseline = None
        for count in (7, 14, 30):
            reports, groups, days = self.b.snapshot(count)
            self.assertEqual(len(days), count)
            self.assertEqual(days[-1], ("2026-12-12", 12))
            self.assertEqual(groups, [("a", 1, 12, 0)])
            summary = [(r.period, r.start, r.spent, r.held, r.remaining) for r in reports]
            if baseline is None:
                baseline = summary
            self.assertEqual(summary, baseline)
        for bad in (0, 1, 6, 8, 15, 29, 31, -7, True, False, "30", 30.0, None):
            with self.assertRaises(ValueError):
                self.b.snapshot(bad)
        with self.assertRaises(ValueError):
            self.b.snapshot(history_days=15)
        with self.assertRaises(ValueError):
            self.b.snapshot(days=15)

    def test_snapshot_empty_history(self):
        reports, groups, days = self.b.snapshot(30)
        self.assertEqual(groups, [])
        self.assertEqual(len(days), 30)
        self.assertEqual(days[0], ("2026-11-13", 0))
        self.assertEqual(days[-1], ("2026-12-12", 0))
        self.assertTrue(all(value == 0 for _, value in days))
        self.assertEqual([r.spent for r in reports], [0, 0, 0])

    def test_snapshot_month_boundary(self):
        self.day.return_value = date(2026, 2, 27)
        february = self.b.reserve(30, label="february")
        self.b.settle(february, 20)
        self.day.return_value = date(2026, 3, 2)
        march = self.b.reserve(10, label="march")
        self.b.settle(march, 5)
        reports, groups, days = self.b.snapshot(7)
        self.assertEqual(days, [
            ("2026-02-24", 0), ("2026-02-25", 0), ("2026-02-26", 0),
            ("2026-02-27", 20), ("2026-02-28", 0), ("2026-03-01", 0),
            ("2026-03-02", 5),
        ])
        self.assertEqual((reports[-1].start, reports[-1].spent), ("2026-03-01", 5))
        self.assertEqual(groups, [("march", 1, 5, 0)])
        _, groups30, days30 = self.b.snapshot(30)
        self.assertEqual((len(days30), days30[0]), (30, ("2026-02-01", 0)))
        self.assertEqual(groups30, groups)

    def test_snapshot_leap_day(self):
        self.day.return_value = date(2024, 2, 1)
        early = self.b.reserve(5, label="early")
        self.b.settle(early, 5)
        self.day.return_value = date(2024, 2, 29)
        leap = self.b.reserve(50, label="leap")
        self.b.settle(leap, 40)
        self.day.return_value = date(2024, 3, 1)
        reports, groups, days = self.b.snapshot(7)
        self.assertEqual(days, [
            ("2024-02-24", 0), ("2024-02-25", 0), ("2024-02-26", 0),
            ("2024-02-27", 0), ("2024-02-28", 0), ("2024-02-29", 40),
            ("2024-03-01", 0),
        ])
        self.assertEqual((reports[-1].start, reports[-1].spent), ("2024-03-01", 0))
        self.assertEqual(groups, [])
        _, _, month = self.b.snapshot(30)
        self.assertEqual((len(month), month[0]), (30, ("2024-02-01", 5)))
        self.assertIn(("2024-02-29", 40), month)
