"""Manage a local API budget. Pass money in USD, e.g. 0.0015."""
import argparse
import csv
import json
import sqlite3
import sys
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import Budget, BudgetExceeded, DuplicateRequest, money, usd
from .dashboard import render


def _export(guard, path, *, demo=False, history_days=14):
    html = render(guard, history_days, demo=demo)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(html)
    print(f"Saved {path}")


class _DemoBudget(Budget):
    # A fixed synthetic calendar makes the offline example reproducible.
    day = date(2026, 5, 20)

    def _today(self):
        return self.day


def _demo(output, history_days=14):
    with TemporaryDirectory() as tmp:
        guard = _DemoBudget(Path(tmp) / "demo.sqlite3", monthly_limit=usd(50),
                       weekly_limit=usd(20), daily_limit=usd(10))
        start = guard.day - timedelta(days=13)
        for i, cents in enumerate((128, 192, 77, 256, 210, 86, 270, 165, 295, 102, 246, 173, 224)):
            guard.day = start + timedelta(days=i)
            label = ("Search", "Translations", "Summaries")[i % 3]
            cost = cents * 10_000
            guard.settle(guard.reserve(cost, label=label), cost)
        guard.day = start + timedelta(days=13)
        for group, count, cost in (("Summaries", 40, "0.11"), ("Search", 25, "0.08"),
                                   ("Translations", 10, "0.09")):
            for _ in range(count):
                guard.settle(guard.reserve(usd("0.20"), label=group), usd(cost))
        guard.reserve(usd("1.25"), label="Summaries")
        try:
            guard.reserve(usd(2))
        except BudgetExceeded as exc:
            print(f"Blocked before dispatch: {exc}")
        if output:
            _export(guard, output, demo=True, history_days=history_days)
        _status(guard, False)


def _status(guard, as_json):
    rows = guard.reports()
    if as_json:
        print(json.dumps([dict(asdict(r), remaining=r.remaining, alert=r.alert) for r in rows]))
    else:
        for r in rows:
            print(f"{r.period:8} {money(r.spent)} spent · {money(r.held)} held · "
                  f"{money(r.remaining)} available" + (" [ALERT]" if r.alert else ""))


def _cell(text):
    # Spreadsheets run cells that start with these characters as formulas.
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def _ledger_export(guard, fmt):
    fields = ("date", "label", "amount", "period")
    if fmt == "csv":
        # Redirected stdout may use a locale code page; write the real one as UTF-8.
        if sys.stdout is sys.__stdout__ and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(fields)
    for day, label, actual in guard.charges():
        if fmt == "csv":
            writer.writerow((day, _cell(label), actual, day[:7]))
        else:
            print(json.dumps(dict(zip(fields, (day, label, actual, day[:7])))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("budget.sqlite3"), help="Ledger path")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Run offline with temporary data")
    demo.add_argument("--html", type=Path, help="New HTML snapshot path")
    demo.add_argument("--days", "--history-days", dest="history_days", type=int,
                      choices=(7, 14, 30), default=14,
                      help="Days of history in the HTML snapshot (default 14)")
    init = commands.add_parser("init", help="Create a ledger with fixed UTC limits")
    init.add_argument("--monthly", type=usd, required=True)
    init.add_argument("--weekly", type=usd)
    init.add_argument("--daily", type=usd)
    status = commands.add_parser("status", help="Show current balances")
    status.add_argument("--json", action="store_true", help="Output JSON in microdollars")
    status.add_argument("--alert", type=int, default=80, help="Alert threshold in percent")
    reserve = commands.add_parser("reserve", help="Hold funds and print the ticket")
    reserve.add_argument("estimate", type=usd)
    reserve.add_argument("--key")
    reserve.add_argument("--label", default="other")
    settle = commands.add_parser("settle", help="Record a final charge")
    settle.add_argument("ticket")
    settle.add_argument("actual", type=usd)
    commands.add_parser("cancel", help="Confirm zero charge").add_argument("ticket")
    pending = commands.add_parser("pending", help="Show unresolved tickets across all months")
    pending.add_argument("--verbose", action="store_true",
                         help="Include the reservation date and label")
    dashboard = commands.add_parser("dashboard", help="Save a new offline HTML snapshot")
    dashboard.add_argument("output", type=Path)
    dashboard.add_argument("--alert", type=int, default=80)
    dashboard.add_argument("--days", "--history-days", dest="history_days", type=int,
                           choices=(7, 14, 30), default=14,
                           help="Days of history in the chart (default 14)")
    export = commands.add_parser("export", help="Write settled charges to stdout")
    export.add_argument("--format", choices=("csv", "jsonl"), required=True,
                        help="CSV with a header row, or one JSON object per line")
    args = parser.parse_args(argv)
    try:
        cmd = args.command
        if cmd == "demo":
            _demo(args.html, args.history_days)
            return
        if cmd == "init":
            if args.db.exists():
                raise ValueError("Choose a new path for the ledger")
            guard = Budget(args.db, monthly_limit=args.monthly, weekly_limit=args.weekly,
                           daily_limit=args.daily)
            _status(guard, False)
            return
        guard = Budget.open(args.db, alert_percent=getattr(args, "alert", 80))
        if cmd == "status":
            _status(guard, args.json)
        elif cmd == "reserve":
            print(guard.reserve(args.estimate, key=args.key, label=args.label))
        elif cmd == "settle":
            guard.settle(args.ticket, args.actual)
        elif cmd == "cancel":
            guard.cancel(args.ticket)
        elif cmd == "pending":
            if args.verbose:
                for reservation in guard.pending_details():
                    print(reservation.day, reservation.ticket, reservation.label,
                          money(reservation.estimate))
            else:
                for ticket, value in guard.pending().items():
                    print(ticket, money(value))
        elif cmd == "dashboard":
            _export(guard, args.output, history_days=args.history_days)
        elif cmd == "export":
            _ledger_export(guard, args.format)
    except (OSError, sqlite3.Error, KeyError, ValueError, BudgetExceeded, DuplicateRequest) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
