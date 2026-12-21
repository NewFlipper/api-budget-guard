# Changelog

## Unreleased

- Dashboard history is selectable: 7, 14 (default) or 30 days via `Budget.snapshot`, `dashboard.render` and the `--days` CLI option.
- `read_usage("anthropic", ...)` treats a `null` cache read or creation count as zero, as the Messages API documents these fields as nullable.

## 0.1.0

Initial development release.

- Added atomic SQLite reservations, settlement, duplicate detection and UTC spending caps.
- Added exact USD conversion, configurable token pricing and four usage readers.
- Added CLI reports, configurable warning thresholds and an offline HTML dashboard.
- Added offline tests, a concurrency benchmark and maintainer tooling.
