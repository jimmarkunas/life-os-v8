# Daily Report, Calendar, money and orders

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 10. Daily Report, Calendar, money and orders

- V7 owns the Daily Command Center card and its regions. The run stamp and audit history are not delivered; no one writes a stamp implying a retired run. "Today", "overdue" and similar are worked out at write time from absolute CT dates.
- **Attention** is an exception queue, not a second task list.
- **Calendar:** Google Calendar is the only authority for fixed times. The region is read-only. Never invent event state.
- **Bills:** stale, mismatched or incomplete finance data is DEGRADED, never empty; an unset amount is never $0. Nothing marks bills paid, rolls them over or changes the Bill Tracker.
- **Amazon:** `AMAZON_ORDER_INGESTION_AUTHORIZED: true` allows the code; it schedules nothing and ingestion by the old runner is not delivered. Read the real mail; require an exact order ID and a valid event; conflicts and duplicates are DEGRADED; an identical replay writes nothing. Only after the row is read back: add the existing `Amazon` label and remove from the inbox; never create a label, trash or delete; leave unsupported mail alone. Show active and newly delivered orders, or one accepted "nothing today" line. It gives no authority to classify for finance or tax.
