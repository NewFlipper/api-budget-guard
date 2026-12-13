# UTC budget windows

A reservation uses the UTC date when you call `reserve()`. When you call
`settle()`, the ledger releases the hold and records the actual cost in
the original windows. Daily and weekly caps are optional. The examples
below assume all three caps are enabled.

| Reservation (UTC) | Settlement (UTC) | Daily window | Week starting (Monday) | Month starting |
| --- | --- | --- | --- | --- |
| June 16, 2026, 23:59 | June 17, 2026, 00:01 | June 16 | June 15 | June 1 |
| June 21, 2026 (Sunday), 23:59 | June 22, 2026 (Monday), 00:01 | June 21 | June 15 | June 1 |
| June 30, 2026, 23:59 | July 1, 2026, 00:01 | June 30 | June 29 | June 1 |

For example, if you reserve 40 microdollars on June 30 and settle for
45 microdollars on July 1, the June 30 daily window, the week starting
June 29, and the June monthly window each show 45 microdollars spent.
The July 1 daily window and the July monthly window receive none of that
charge. The week starting June 29 also contains July 1, so a weekly
report for either date shows the same charge.
