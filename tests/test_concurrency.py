"""Concurrent reservations from many threads against one budget file.

Every thread opens its own ``Budget`` (as a separate worker would) and waits on a
barrier, so all reservations are attempted at the same moment. The assertions do
not depend on which thread wins: SQLite serializes the write transactions, so the
totals must add up for every possible ordering. Each scenario runs several rounds
on fresh ledgers. To hammer it further, loop the module, for example::

    for i in $(seq 50); do python -m unittest tests.test_concurrency || break; done
"""
import threading
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_budget_guard import Budget, BudgetExceeded

ROUNDS = 3
LIMIT = 100


class ConcurrentReservationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        clock = patch.object(Budget, "_today", return_value=date(2026, 12, 12))
        clock.start()
        self.addCleanup(clock.stop)

    def race(self, path, estimates):
        """Reserve each estimate from its own thread at once; return (won, lost)."""
        barrier = threading.Barrier(len(estimates), timeout=30)
        outcomes = [None] * len(estimates)

        def worker(index, estimate):
            try:
                budget = Budget.open(path)
                barrier.wait()
                outcomes[index] = ("won", estimate, budget.reserve(estimate, label="race"))
            except BudgetExceeded:
                outcomes[index] = ("lost", estimate, None)
            except Exception as error:
                outcomes[index] = ("error", estimate, error)
                barrier.abort()
                raise

        threads = [threading.Thread(target=worker, args=item) for item in enumerate(estimates)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertFalse([t for t in threads if t.is_alive()], "worker threads hung")
        self.assertEqual([o for o in outcomes if o[0] == "error"], [])
        won = {ticket: estimate for kind, estimate, ticket in outcomes if kind == "won"}
        lost = [estimate for kind, estimate, _ in outcomes if kind == "lost"]
        self.assertEqual(len(won) + len(lost), len(estimates))
        return won, lost

    def check_ledger(self, budget, won):
        held = sum(won.values())
        self.assertLessEqual(held, LIMIT)
        self.assertEqual(budget.pending(), won)
        for report in budget.reports():
            self.assertEqual((report.spent, report.held, report.requests, report.pending),
                             (0, held, len(won), len(won)))
            self.assertGreaterEqual(report.remaining, 0)

    def test_equal_reservations_fill_the_limit_exactly(self):
        for round_ in range(ROUNDS):
            with self.subTest(round=round_):
                path = self.folder / f"equal-{round_}.db"
                budget = Budget(path, monthly_limit=1000, weekly_limit=500, daily_limit=LIMIT)
                won, lost = self.race(path, [10] * 24)
                self.assertEqual(len(won), 10)
                self.assertEqual(lost, [10] * 14)
                self.check_ledger(budget, won)
                with self.assertRaises(BudgetExceeded):
                    budget.reserve(1)

    def test_mixed_reservations_never_exceed_the_limit(self):
        estimates = [7, 13, 25, 40, 1, 60, 33, 18, 99, 5, 50, 22, 9, 71, 3, 44]
        for round_ in range(ROUNDS):
            with self.subTest(round=round_):
                path = self.folder / f"mixed-{round_}.db"
                budget = Budget(path, monthly_limit=LIMIT)
                won, lost = self.race(path, estimates)
                self.assertTrue(won)
                self.assertTrue(lost)
                self.assertCountEqual([*won.values(), *lost], estimates)
                self.check_ledger(budget, won)
                # Remaining only shrinks, so every loser was refused for lack of room.
                remaining = LIMIT - sum(won.values())
                for estimate in lost:
                    self.assertGreater(estimate, remaining)


if __name__ == "__main__":
    unittest.main()
