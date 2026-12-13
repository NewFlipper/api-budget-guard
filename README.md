# API Budget Guard

[![Checks](https://github.com/NewFlipper/api-budget-guard/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/NewFlipper/api-budget-guard/actions/workflows/ci.yml)

Give several Python workers one shared API budget. Each worker reserves the maximum expected cost **before** it sends a request. When the provider reports usage, the worker records the final charge and releases the difference.

If two requests each need $2 and only $3 remains, one gets through. The other raises `BudgetExceeded` before its callback runs.

**Python 3.10+** · **SQLite** · **Zero runtime dependencies** · **MIT**

## Try it without an API key

From a checkout of this repository, run:

```sh
python -m api_budget_guard demo --html demo.html
```

Open `demo.html` in a browser. The example uses fictional data in a temporary database and makes no network requests. Pick a new filename on subsequent runs.

```text
Blocked before dispatch: daily budget has $1.45 available, request needs $2.00
Saved demo.html
daily    $7.30 spent · $1.25 held · $1.45 available [ALERT]
weekly   $11.27 spent · $1.25 held · $7.48 available
monthly  $31.54 spent · $1.25 held · $17.21 available
```

## Install from GitHub

```sh
git clone https://github.com/NewFlipper/api-budget-guard.git
cd api-budget-guard
python -m pip install .
api-budget-guard demo
```

For a reproducible installation, check out a reviewed commit before installing. On Windows, use `py` if your Python launcher requires it.

## Wrap a request

```python
from api_budget_guard import Budget, BudgetExceeded, Rates, Usage, read_usage, usd

budget = Budget("budget.sqlite3", daily_limit=usd("2.50"),
                weekly_limit=usd(10), monthly_limit=usd(25))
rates = Rates(input="1.50", output="4.00", cached="0.15")  # Example USD per million

def send():
    # Replace this function with your SDK call, returning the response as a dict.
    return {"usage": {"input_tokens": 800, "output_tokens": 120,
                      "input_tokens_details": {"cached_tokens": 200}}}

try:
    result = budget.run(
        estimate=rates.cost(Usage(input=1000, output=500)),
        send=send,
        charge=lambda r: rates.cost(read_usage("openai", r["usage"])),
        label="summaries",
    )
except BudgetExceeded as error:
    print(error)

for report in budget.reports():
    if report.alert:
        print(report.period, "has reached the warning threshold")
```

That fictional request reserves $0.0035 and settles for $0.00141. To suppress duplicate work, pass a stable, non-sensitive `key=` for each logical request. A repeated key raises `DuplicateRequest` even after settlement or cancellation.

### What this protects

- **Shared limits.** One SQLite file per budget, on a single machine with reliable filesystem locking. All workers must use that file and the same limits. Use an absolute path across different working directories.
- **UTC calendar windows.** Days start at midnight, weeks on Monday, months on the first. A late settlement applies to the reservation date. Only the monthly cap is mandatory.
- **Uncertain outcomes.** A timeout or a failure to parse usage leaves a hold. Compare pending tickets to provider records before releasing anything. For exact recovery, store the ticket from `reserve` with your job ID.
- **Actual overruns.** The library records the full reported cost even if it exceeds the reservation. A negative balance blocks more reservations in that window.

This is an application-level check. It only covers calls you route through it. Supply a conservative upper bound that includes retries, reasoning, tool fees, cache writes and other charges. Set provider-side limits where available. There is no automatic connection to your account or live rate feed.

## Command line

Amounts on the command line are in USD. The Python API and JSON output use integer microdollars (one dollar = 1,000,000). Use `usd("0.001")` to convert exactly.

```sh
api-budget-guard --db local.sqlite3 init --daily 2.50 --weekly 10 --monthly 25
api-budget-guard --db local.sqlite3 reserve 0.12 --label summaries --key task-42
api-budget-guard --db local.sqlite3 pending
api-budget-guard --db local.sqlite3 pending --verbose
```

`pending --verbose` lists holds oldest first with their original UTC date and label. Neither form shows request keys.

Replace `TICKET` with the ID printed by `reserve`. After confirming the charge:

```sh
api-budget-guard --db local.sqlite3 settle TICKET 0.08
api-budget-guard --db local.sqlite3 status --alert 75
api-budget-guard --db local.sqlite3 status --json
api-budget-guard --db local.sqlite3 dashboard report.html --days 30
api-budget-guard --db local.sqlite3 export --format csv > charges.csv
api-budget-guard --db local.sqlite3 export --format jsonl > charges.jsonl
```

`export` writes every settled charge to stdout, oldest first, with its UTC `date`, `label`, `amount` in integer microdollars and `period` (the UTC month, `YYYY-MM`). Cancellations appear as zero charges; open holds, tickets and request keys are left out. CSV output has a header row; labels starting with `=`, `+`, `-` or `@` get a leading `'` so spreadsheets do not run them as formulas. JSONL output keeps labels unchanged. Rows are streamed from one consistent read, which holds a read lock until the export finishes, so redirect to a file rather than a slow pipe on a busy ledger.

Use `cancel TICKET` only for a confirmed zero charge. Warnings appear in status output, reports and dashboard snapshots at 80% by default. No notifications leave your machine. Dashboard files are static and contain spending data. Keep them private.

The dashboard chart and its expandable daily table default to the last 14 days. Pass `--days 7`, `--days 14` or `--days 30` (or `--history-days`) to `dashboard` to choose another range. Only the chart range changes; the daily, weekly and monthly caps still use UTC calendar windows, and days with no spend show as zero.

## More

- [Provider adapters and integration limits](docs/integration.md)
- [Runnable offline example](examples/offline.py)
- [Contributing and local checks](CONTRIBUTING.md)
- [Release and project metrics guide](docs/maintainers.md)
- [Security and privacy](SECURITY.md) · [Changes](CHANGELOG.md) · [MIT license](LICENSE)
