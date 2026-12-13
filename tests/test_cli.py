import csv
import io
import json
import os
import re
import subprocess
import sys
import unittest
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_budget_guard import Budget
from api_budget_guard.__main__ import main
from api_budget_guard.dashboard import render


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "ledger.sqlite3"
        self.html = self.db.with_suffix(".html")

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            main(["--db", str(self.db), *args])
        return output.getvalue().strip()

    def test_demo(self):
        text = self.cli("demo", "--html", str(self.html))
        self.assertIn("Blocked before dispatch", text)
        self.assertIn("$1.45 available [ALERT]", text)
        self.assertFalse(self.db.exists())
        self.assertIn("Demo data", self.html.read_text(encoding="utf-8"))

    def test_lifecycle(self):
        self.cli("init", "--monthly", "25", "--daily", "2")
        t = self.cli("reserve", "1.50", "--key", "demo", "--label", "Agent")
        self.assertIn(t, self.cli("pending"))
        self.assertIn("[ALERT]", self.cli("status", "--alert", "75"))
        self.cli("settle", t, "1")
        info = json.loads(self.cli("status", "--json"))
        self.assertEqual(info[0]["spent"], 1_000_000)
        self.assertEqual(info[1]["remaining"], 24_000_000)
        self.cli("cancel", self.cli("reserve", "0.25"))
        self.assertEqual(self.cli("pending"), "")
        self.cli("dashboard", str(self.html))
        html = self.html.read_text(encoding="utf-8")
        self.assertIn("Agent", html)
        self.assertIn("$24.00", html)
        with self.assertRaises(SystemExit):
            self.cli("dashboard", str(self.html))
        self.assertEqual(html, self.html.read_text(encoding="utf-8"))

    def test_pending_verbose_shows_date_and_label_only(self):
        self.cli("init", "--monthly", "25")
        with patch.object(Budget, "_today", return_value=date(2026, 11, 3)):
            old = Budget.open(self.db).reserve(50_000, label="old-job", key="secret-old")
        with patch.object(Budget, "_today", return_value=date(2026, 12, 12)):
            budget = Budget.open(self.db)
            first = budget.reserve(50_000, label="same-a")
            second = budget.reserve(50_000, label="same-b")
            settled = budget.reserve(70_000, label="settled")
            budget.settle(settled, 10_000)
        self.assertCountEqual(self.cli("pending").splitlines(),
                              [f"{ticket} $0.05" for ticket in (old, first, second)])
        verbose = self.cli("pending", "--verbose").splitlines()
        self.assertEqual(verbose, [
            f"2026-11-03 {old} old-job $0.05",
            f"2026-12-12 {first} same-a $0.05",
            f"2026-12-12 {second} same-b $0.05",
        ])
        self.assertNotIn("secret-old", "\n".join(verbose))

    def _export_ledger(self):
        self.cli("init", "--monthly", "25")
        with patch.object(Budget, "_today", return_value=date(2026, 11, 30)):
            budget = Budget.open(self.db)
            budget.settle(budget.reserve(90_000, label="a,b \"q\"", key="secret-key"), 12_345)
        with patch.object(Budget, "_today", return_value=date(2026, 12, 1)):
            budget = Budget.open(self.db)
            budget.settle(budget.reserve(90_000, label="=SUM(A1)"), 1_000_000)
            budget.cancel(budget.reserve(90_000, label="Résumé 摘要"))
            pending = budget.reserve(90_000, label="still-held")
        return pending

    def test_export_csv(self):
        pending = self._export_ledger()
        text = self.cli("export", "--format", "csv")
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows, [
            ["date", "label", "amount", "period"],
            ["2026-11-30", 'a,b "q"', "12345", "2026-11"],
            ["2026-12-01", "'=SUM(A1)", "1000000", "2026-12"],
            ["2026-12-01", "Résumé 摘要", "0", "2026-12"],
        ])
        self.assertIn('"a,b ""q"""', text)
        for hidden in (pending, "still-held", "secret-key"):
            self.assertNotIn(hidden, text)
        charges = Budget.open(self.db).charges()
        self.assertIsInstance(charges, Iterator)
        self.assertEqual(next(charges), ("2026-11-30", 'a,b "q"', 12_345))
        charges.close()

    def test_export_csv_utf8_when_stdout_uses_a_code_page(self):
        self._export_ledger()
        result = subprocess.run(
            [sys.executable, "-m", "api_budget_guard", "--db", str(self.db),
             "export", "--format", "csv"],
            env={**os.environ, "PYTHONIOENCODING": "cp1252:strict"},
            capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        rows = list(csv.reader(io.StringIO(result.stdout.decode("utf-8"))))
        self.assertEqual(rows, [
            ["date", "label", "amount", "period"],
            ["2026-11-30", 'a,b "q"', "12345", "2026-11"],
            ["2026-12-01", "'=SUM(A1)", "1000000", "2026-12"],
            ["2026-12-01", "Résumé 摘要", "0", "2026-12"],
        ])

    def test_export_jsonl(self):
        pending = self._export_ledger()
        text = self.cli("export", "--format", "jsonl")
        self.assertEqual([json.loads(line) for line in text.splitlines()], [
            {"date": "2026-11-30", "label": 'a,b "q"', "amount": 12_345, "period": "2026-11"},
            {"date": "2026-12-01", "label": "=SUM(A1)", "amount": 1_000_000,
             "period": "2026-12"},
            {"date": "2026-12-01", "label": "Résumé 摘要", "amount": 0, "period": "2026-12"},
        ])
        for hidden in (pending, "still-held", "secret-key"):
            self.assertNotIn(hidden, text)

    def test_export_empty_and_errors(self):
        self.cli("init", "--monthly", "25")
        self.assertEqual(self.cli("export", "--format", "csv"), "date,label,amount,period")
        self.assertEqual(self.cli("export", "--format", "jsonl"), "")
        for bad in (("export",), ("export", "--format", "xml")):
            with self.assertRaises(SystemExit) as err:
                self.cli(*bad)
            self.assertEqual(err.exception.code, 2)

    def test_errors(self):
        with self.assertRaises(SystemExit):
            self.cli("status")
        self.assertFalse(self.db.exists())
        self.cli("init", "--monthly", "0")
        for cmd in (("init", "--monthly", "20"), ("reserve", "1"), ("cancel", "bogus")):
            with self.assertRaises(SystemExit) as err:
                self.cli(*cmd)
            self.assertEqual(err.exception.code, 2)

    def test_dashboard_history_range_cli(self):
        self.cli("init", "--monthly", "25")
        self.cli("dashboard", str(self.html), "--days", "30")
        html = self.html.read_text(encoding="utf-8")
        self.assertEqual(html.count('class="day"'), 30)
        self.assertIn("Last 30 days", html)
        week = self.html.with_name("week.html")
        self.cli("dashboard", str(week), "--history-days", "7")
        self.assertEqual(week.read_text(encoding="utf-8").count('class="day"'), 7)
        month = self.html.with_name("month.html")
        with self.assertRaises(SystemExit) as err:
            self.cli("dashboard", str(month), "--days", "15")
        self.assertEqual(err.exception.code, 2)
        self.assertFalse(month.exists())
        demo = self.html.with_name("demo30.html")
        self.cli("demo", "--html", str(demo), "--days", "30")
        self.assertEqual(demo.read_text(encoding="utf-8").count('class="day"'), 30)
        with self.assertRaises(SystemExit):
            self.cli("demo", "--html", str(self.html.with_name("demo8.html")), "--days", "8")

    def test_render_history_ranges_align_bars_and_rows(self):
        b = Budget(self.db, monthly_limit=10_000_000)
        with patch.object(Budget, "_today", return_value=date(2024, 2, 29)):
            b.settle(b.reserve(500_000, label="leap"), 400_000)
        with patch.object(Budget, "_today", return_value=date(2024, 3, 1)):
            b.settle(b.reserve(250_000, label="march"), 200_000)
            for count in (7, 14, 30):
                html = render(b, count)
                self.assertEqual(html.count('class="day"'), count)
                self.assertIn(f"Last {count} days", html)
                self.assertIn(f"grid-template-columns:repeat({count},", html)
                rows = re.findall(r"<tr><td>(\d{4}-\d{2}-\d{2})</td><td>([^<]+)</td></tr>", html)
                self.assertEqual(len(rows), count)
                _, _, days = b.snapshot(count)
                self.assertEqual([day for day, _ in rows], [day for day, _ in days])
                values = dict(rows)
                self.assertEqual(values["2024-02-29"], "$0.40")
                self.assertEqual(values["2024-03-01"], "$0.20")
                self.assertIn("$0.00", values.values())
            self.assertEqual(render(b, days=7).count('class="day"'), 7)
            self.assertNotIn("https://", render(b, 30))
            self.assertNotIn("<script", render(b, 30).lower())
            for bad in (0, 15, 31, True, "14", 14.0, None):
                with self.assertRaises(ValueError):
                    render(b, bad)
            with self.assertRaises(ValueError):
                render(b, history_days=15)

    def test_render_empty_history(self):
        b = Budget(self.db, monthly_limit=100)
        with patch.object(Budget, "_today", return_value=date(2026, 12, 12)):
            html = render(b, 30)
        self.assertEqual(html.count('class="day"'), 30)
        self.assertIn("Last 30 days", html)
        self.assertIn("Peak $0.00", html)
        self.assertIn("No requests this month.", html)
        rows = re.findall(r"<tr><td>(\d{4}-\d{2}-\d{2})</td><td>([^<]+)</td></tr>", html)
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(value == "$0.00" for _, value in rows))
        self.assertEqual(rows[0][0], "2026-11-13")
        self.assertEqual(rows[-1][0], "2026-12-12")

    def test_dashboard_escapes_labels(self):
        b = Budget(self.db, monthly_limit=100)
        self.assertIn("No requests", render(b))
        b.reserve(100, label="<script>alert(1)</script>")
        html = render(b)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("Limit reached", html)
        self.assertNotIn("https://", html)
