import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_budget_guard import Budget
from api_budget_guard.dashboard import render

HOSTILE = [
    "<script>alert(1)</script>",
    '"><img src=x onerror=alert(1)>',
    "</td></tr><tr><td>injected",
]


class DashboardEscapingTests(unittest.TestCase):
    """Labels are user-controlled (`reserve --label ...`) and must never reach the HTML raw (#37)."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.b = Budget(Path(folder.name) / "local.db", monthly_limit=1000)
        clock = patch.object(Budget, "_today", return_value=date(2026, 12, 12))
        clock.start()
        self.addCleanup(clock.stop)

    def test_hostile_labels_are_escaped_in_the_dashboard(self):
        for label in HOSTILE:
            self.b.settle(self.b.reserve(10, label=label), 5)
        html = render(self.b)
        for label in HOSTILE:
            self.assertNotIn(label, html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)


class RollupSectionTests(unittest.TestCase):
    """Weekly and monthly bar views reuse the ledger's UTC windows (#45)."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.b = Budget(Path(folder.name) / "local.db", monthly_limit=1000)

    def test_weekly_and_monthly_sections_render_and_respect_days(self):
        clock = patch.object(Budget, "_today", return_value=date(2026, 12, 12))
        clock.start()
        self.addCleanup(clock.stop)
        self.b.settle(self.b.reserve(500, label="a"), 400)
        for count, expected_weeks in ((7, 2), (14, 3), (30, 5)):
            html = render(self.b, count)
            self.assertIn("<h2>Weekly spend</h2>", html)
            self.assertIn("<h2>Monthly spend</h2>", html)
            self.assertIn(f"{expected_weeks} weeks", html)
            self.assertIn("weeks start Monday UTC", html)
            self.assertIn("months start the 1st UTC", html)
            self.assertNotIn("<script", html.lower())
            self.assertNotIn("https://", html)
        # 2026-12-12 is a Saturday: the short window still spans two Monday weeks.
        weekly = render(self.b, 7)
        self.assertIn('title="2026-11-30 · $0.00"', weekly)
        self.assertIn('title="2026-12-07 · $0.0004"', weekly)
        # A 30-day window ending 2026-12-12 reaches into November.
        monthly = render(self.b, 30)
        self.assertIn("2 months", monthly)
        self.assertIn('title="2026-11-01 · $0.00"', monthly)
        self.assertIn('title="2026-12-01 · $0.0004"', monthly)
        short = render(self.b, 7)
        self.assertIn("1 month", short)
        self.assertNotIn('title="2026-11-01', short)

    def test_rollup_buckets_align_with_utc_week_and_month_windows(self):
        clock = patch.object(Budget, "_today", return_value=date(2024, 3, 1))
        clock.start()
        self.addCleanup(clock.stop)
        with patch.object(Budget, "_today", return_value=date(2024, 2, 29)):
            self.b.settle(self.b.reserve(500, label="leap"), 400)
        self.b.settle(self.b.reserve(250, label="march"), 200)
        _, _, _, weeks, months = self.b.snapshot(30)
        # 2024-02-29 is a Thursday; its Monday week started 2024-02-26.
        totals = dict(weeks)
        # March 1st is the Friday of the Monday week starting 2024-02-26,
        # so the leap-day and March charges share one weekly bucket.
        self.assertEqual(totals["2024-02-26"], 600)
        self.assertEqual(dict(months), {"2024-02-01": 400, "2024-03-01": 200})


if __name__ == "__main__":
    unittest.main()
