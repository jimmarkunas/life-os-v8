# Daily Report, Calendar, money and orders

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 10. Daily Report, Calendar, money and orders

- V7 writes the Daily Command Center: its own region, its cards and a dated line under the title. No one writes a stamp implying a retired run. "Today", "overdue" and similar are worked out at write time from absolute CT dates.
- **Attention** is an exception queue, not a second task list.
- **Calendar:** Google Calendar is the only authority for fixed times. The report region is read-only. Never invent event state. V7 also copies Outlook invites into Jim's Google calendar, one way, changing only events it wrote.
- **Bills:** stale, mismatched or incomplete finance data is DEGRADED, never empty; an unset amount is never $0. Only the Pay tag acts: Paid moves Due Date and Last Paid, then Unpaid; Auto past its date moves Due Date; a second run that day is Review. Nothing else changes the Bill Tracker.
- **Amazon:** `AMAZON_ORDER_INGESTION_AUTHORIZED: true`. Read the real mail; require an exact order ID and a valid event; conflicts and duplicates are DEGRADED; an identical replay writes nothing.
  - Only after the order row is read back: add the existing `Amazon` label and remove from the inbox, then re-read that the label is on and the mail is out of Inbox and not in Trash. Never create a label; leave unsupported mail alone.
  - Order mail older than 30 days, from the three approved senders, under the label and recorded on its order row, goes to Trash, never a permanent delete. A confirmation whose order has no total yet is kept; mail of a Review order ages out at 90 days; unrecorded mail is kept.
  - Clearing order rows with no total is a manual step. Show active and newly delivered orders, or one accepted "nothing today" line. No authority to classify for finance or tax.
