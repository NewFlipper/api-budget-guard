"""Render private, self-contained HTML snapshots. No network or JavaScript."""
from html import escape

from .ledger import _history_days
from .pricing import money

STYLE = """
*{box-sizing:border-box}
:root{color:#192d31;background:#f3f5f4;font-family:system-ui,sans-serif;font-size:15px}
body{margin:0}main{max-width:1040px;margin:0 auto;padding:34px 26px}
header,.line,.key{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{padding-bottom:18px;border-bottom:1px solid #d5dfde;font-size:16px;font-weight:650}
.logo{display:flex;align-items:center;gap:10px}
small,footer,.meta{color:#54676c;font-size:13px;font-weight:450}
h1{font-size:clamp(28px,5vw,40px);letter-spacing:-.04em;margin:28px 0 18px}
h2{font-size:17px;margin:0;letter-spacing:-.02em}
section,.cap{background:white;border:1px solid #dee6e4;padding:21px;border-radius:16px;min-width:0}
section{margin:18px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:14px}
.amount{font-size:clamp(24px,3vw,31px);font-weight:620;letter-spacing:-.035em;margin:14px 0 2px;overflow-wrap:anywhere}
.amount span{font-size:.48em;font-weight:500;color:#54676c;letter-spacing:0}
.alert{color:#904405;background:#fff0cc;border-radius:6px;padding:3px 8px;font-size:12px;font-weight:650}
.track{display:flex;height:9px;overflow:hidden;background:#e7eeed;border-radius:5px;margin:18px 0 10px}
.spend{background:#087466}.hold{background:#eda945}
.key{justify-content:flex-start;margin:14px 0;font-size:13px}
.dot{display:inline-block;border-radius:50%;width:9px;height:9px;margin-right:4px}
.chart{display:grid;gap:1.2%;margin-top:22px;text-align:center}
.chart.dense{gap:.4%}
.slot{background:linear-gradient(#e7eeed 1px,transparent 1px) 0 0/100% 25%;height:126px;display:flex;align-items:end;border-bottom:1px solid #ccd9d7}
.bar{width:100%;border-radius:5px 5px 0 0;background:#278b7e}
.day:last-child .bar{background:#094c47}
.day small{display:block;margin-top:7px;font-size:12px}
table{width:100%;border-collapse:collapse;text-align:right;font-variant-numeric:tabular-nums;margin-top:12px}
th,td{padding:12px 5px;border-bottom:1px solid #e7eeed}
th{color:#54676c;font-size:13px;font-weight:550}
td:first-child,th:first-child{text-align:left;overflow-wrap:anywhere;max-width:230px}
.scroll{overflow:auto}footer{line-height:1.7}summary{cursor:pointer;color:#087466;margin-top:16px}
@media(max-width:550px){main{padding:16px 12px}section,.cap{padding:15px}.day small{font-size:10px}
.chart.dense .day small{visibility:hidden;font-size:9px}
.chart.dense .day:nth-child(3n+1) small,.chart.dense .day:last-child small{visibility:visible}
table{font-size:12px}td:first-child{min-width:65px}td,th{padding:9px 3px}}
"""


def _card(r):
    spent = min(100, 100 * r.spent / max(1, r.limit))
    held = min(100 - spent, 100 * r.held / max(1, r.limit))
    warning = ""
    if r.alert:
        status = "Limit reached" if r.remaining <= 0 else f"At least {r.alert_percent}% used"
        warning = f'<span class="alert">{status}</span>'
    return f"""<div class="cap">
    <div class="line"><h2>{r.period.capitalize()}</h2>{warning}</div>
    <div class="amount">{money(r.remaining)} <span>available</span></div>
    <small>Limit {money(r.limit)} · since {r.start}</small>
    <div class="track"><div class="spend" style="width:{spent:.3f}%"></div>
    <div class="hold" style="width:{held:.3f}%"></div></div>
    <div class="line"><small>{money(r.spent)} spent</small><small>{money(r.held)} held</small></div>
    </div>"""


def _bars(entries, dense: bool = False):
    peak = max([1, *(v for _, v, _ in entries)])
    bars = []
    for name, value, caption in entries:
        height = 0 if not value else max(1, 100 * value / peak)
        bars.append(f"""<div class="day" title="{name} · {money(value)}"><div class="slot">
            <div class="bar" style="height:{height:.2f}%"></div></div><small>{caption}</small></div>""")
    chart_class = "chart dense" if dense or len(entries) > 14 else "chart"
    return f"""<div class="{chart_class}" style="grid-template-columns:repeat({len(entries)},minmax(0,1fr))"
    aria-hidden="true">{''.join(bars)}</div>""", peak


def render(budget, history_days: int = 14, *, demo: bool = False, days: int | None = None):
    """Render an offline snapshot with 7, 14 or 30 days of history (default 14)."""
    if days is not None:
        history_days = days
    history_days = _history_days(history_days)
    reports, groups, days, weeks, months = budget.snapshot(history_days)
    rows = [f"<tr><td>{day}</td><td>{money(value)}</td></tr>" for day, value in days]
    daily, peak = _bars([(day, value, day[-2:]) for day, value in days])
    weekly, _ = _bars([(start, value, start[5:]) for start, value in weeks])
    monthly, _ = _bars([(start, value, start[5:7]) for start, value in months])
    labels = "".join(f"<tr><td>{escape(label)}</td><td>{count:,}</td>"
                     f"<td>{money(spent)}</td><td>{money(held)}</td></tr>"
                     for label, count, spent, held in groups)
    if not labels:
        labels = '<tr><td colspan="4">No requests this month.</td></tr>'
    title = "Demo data" if demo else "Local snapshot"
    month = reports[-1]
    last_day = days[-1][0] if days else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>API Budget Guard · {title}</title><style>{STYLE}</style></head>
<body><main><header><div class="logo"><svg width="30" height="32" viewBox="0 0 30 32" aria-hidden="true">
<path fill="#087466" d="M15 1 28 6V15Q28 25 15 31Q2 25 2 15V6Z"/>
<path stroke="white" stroke-width="3" d="M9 19V14M15 19V9M21 19V12"/></svg>
API Budget Guard</div><small>{title} · {last_day} UTC</small></header>
<h1>Budget overview</h1>
<div class="grid">{''.join(_card(r) for r in reports)}</div>
<div class="key"><span><i class="dot spend"></i>Confirmed spend</span>
<span><i class="dot hold"></i>Open reservations</span></div>
<section><div class="line"><h2>Daily spend</h2><small>Last {len(days)} days · Peak {money(peak if any(v for _, v in days) else 0)}</small></div>
{daily}
<details><summary>View daily values</summary><table><thead><tr><th>Date (UTC)</th><th>Spent</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></details></section>
<section><div class="line"><h2>Weekly spend</h2><small>{len(weeks)} week{'s' if len(weeks) != 1 else ''} · weeks start Monday UTC</small></div>
{weekly}</section>
<section><div class="line"><h2>Monthly spend</h2><small>{len(months)} month{'s' if len(months) != 1 else ''} · months start the 1st UTC</small></div>
{monthly}</section>
<section><div class="line"><h2>Month by label</h2>
<small>{month.requests:,} requests · {month.pending:,} pending</small></div>
<div class="scroll"><table><thead><tr><th>Label</th><th>Requests</th><th>Spent</th><th>Held</th></tr></thead>
<tbody>{labels}</tbody></table></div></section>
<footer>Amounts in USD. Dates reflect the original reservation. This offline snapshot includes only this ledger.
Regenerate it to see new activity.</footer></main></body></html>"""
