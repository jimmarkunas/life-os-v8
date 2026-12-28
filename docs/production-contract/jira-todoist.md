# Jira, Todoist and follow-ups

Part of the [Production Contract](../production-contract.md).

## 11. Jira

One feature: reads, rules, one hourly job, and sprint tools kept apart. Ticket habits are in [AGENTS.md](../../AGENTS.md).

- **Never change Jira planning data unattended**, except the sprint work below. Production Jira reporting uses snapshots that are PASS, matched to their trigger, at most 30 minutes old and valid; otherwise DEGRADED, never zero capacity.
- **Archived, not moved** (code stays in V7, switched off, not deleted): auto-release with its promote, live-proof and packaging checks; readiness checks and scope gate; ticket closing tool; field fill; stall check; decision capture; ticket timing report. The daily list keeps the small functions it uses. The closing tool stays usable until the old project is closed out.
- Each step of the move that writes, changes a credential or turns off the V7 job needs Jim's yes.

**Sprint rollover and daily reconciliation** (active; boards JFM and MEJ only; one writer; no other board, field or surface):
- Rollover waits for the sprint to end and the first tick after Monday midnight CT, on the existing 7 or 14 day cadences. Notion supplies strategy context only. Reconciliation runs on the first tick at or after 8 AM CT, once a day. Neither does the other's job. Weeks are Monday to Sunday, named `PROJECT W{week} {year}`, by local time.
- Reconciliation keeps exactly eight future weekly sprints (`JIRA_FUTURE_SPRINTS`; extras are reported, never deleted), renames active and future sprints in place, and fixes recurring series. It never rolls over early, renames or changes finished work, or closes a sprint before its end and before carry-forward is read back.
- Fresh inventory every run; stale or ambiguous means no change. Bounded retries; idempotent; a missed or double run cannot roll over twice. One summary line and deduplicated failure alerts; private diagnostics hold counts and codes only.
- Rollback: switch rows off and revert the change. Closed sprints and renames are not undone.
- The weekly rollover's natural-boundary acceptance is not recorded.

**Quarterly metric promotion: approved, not delivered.** It decides whether the v2 goal metric replaces the legacy one for both boards at once. Legacy stays official until a promotion succeeds. It may run only after LIFE-1024, LIFE-1025 and LIFE-1026 are delivered and accepted, the write proof below has passed and the task list is approved.
- Quarters start on the first Wednesday of January, April, July and October. It runs only inside daily reconciliation, first on Wednesday January 6, 2027, and needs two passing days at least 24 hours apart; a failure, a missed day or a changed input resets the count.
- Both boards need a frozen task list Jim approved (by December 31, 2026, 11:59 PM CT for Q1 2027; nothing inherited from a parent or epic), every eligible item counted, no double counting, completion dates from history, cancellations excluded, the four completion kinds kept apart, history matching legacy, and at most one unexplained difference per board. Bad or missing input fails outright.
- The only write is `V2_OFFICIAL` on. First its write permission is proven by one separately approved, manual update that resends `off`. A separate read must then show `V2_OFFICIAL` still off, `Revision` the same and every other property unchanged; anything else stops it. No live on-and-off test. The proof is never run by a schedule and never sets the row on. `V2_PROMOTION` on only runs the check; off stops it. A retry never writes or alerts twice.

**Every quarter: goals and task list.** This must work, automated, every quarter; it is never put off to a later quarter.
- In the last week of December, March, June and September, the goals for the next quarter are set on both boards.
- A program drafts each board's task list from Jira. A draft gives no credit by itself: **Jim approves the list**, by 11:59 PM CT on the last day of that month. The approved list is frozen, loaded by a program and read back.
- Before the quarter starts, a check confirms that both boards have goals, tasks, an approved list and the previous quarter's baseline. Anything missing leaves an Agent Inbox item; a missing list never passes quietly.
- **Built in V7, which still runs it** (LIFE-1375: `lifeos/accountability/quarter.py` and `quarter_due.py`):
  - The daily Jira reconcile checks both boards in the last seven days before a quarter starts (the first Wednesday of January, April, July and October) and on its first day. It writes nothing to Jira and sends one phone alert per set of gaps; a check that cannot run alerts too.
  - Draft, load and figures are manual commands (`python -m lifeos.accountability.quarter`). `load` needs Jim's approval words, never made up by an agent.
- **Still by hand:** setting the goals, and Jim's approval, on the dates above. For Q1 2027 the daily check first runs December 30, one day before the approval deadline.
- **Gap:** the daily check leaves no Agent Inbox item, because the Jira job holds no inbox token. While phone alerts are off (section 3) it tells nobody, so `check --live`, which leaves the item, is run by hand in that window.
- **For whoever ports the Jira job:** the check moves with the reconcile, for both boards and the same days, and a failing metric promotion must not silence it. Its gaps must leave an Agent Inbox item while phone alerts are off; giving the job that access needs Jim's yes. Move the manual commands and the approved lists (`lifeos/accountability/mej_quarter_membership.json`) too.

**Shared accountability page:** V7's weekly and quarterly views are its one writer; legacy figures are official, v2 a preview. The old dashboard sync stays retired. The page's Must-Wins, archive, Jim's toggles, links and content are preserved.

## 12. Todoist

Todoist holds light personal actions; Jira substantial work; Calendar fixed commitments; Notion reference. No mirror or second store.

- **Delivered:** an hourly count of open top-level tasks (not subtasks or `* ` items; `99+` above 99) on two labels, read back; a failed read shows the last value marked stale, or unavailable, never zero. And governed read and write for named agents through the gateway, Personal only, projects To Do List, Inbox and Home, grants expiring 2027-02-22 (Codex 2027-02-25).
- Agents never hold a Todoist token. A denied client, grant or project is refused with nothing shown or changed. The scheduled credential is read-only. Every write is read back and fails closed. There is no delete or structure operation. Each token has one refresher.
- Without being asked an agent may read, create clear personal tasks, sort clear Inbox items, spot duplicates and suggest promotion. It never infers an edit, reschedule, priority, recurrence, completion, reopen or delete. Deletion, project changes, moving work between systems and more than five existing tasks at once need Jim's approval. No automatic Jira status sync.
- With the write guard active, each client is limited to three times its highest hourly rate in the approved baseline (a client with none gets zero); failures count; a refusal sends one alert. `TODOIST_HOURLY_CAP=off` lifts only this limit.
- Stop writes: remove `TODOIST_WRITES` and `TODOIST_ALLOWED_PROJECTS` from the gateway's settings and restart it, or revoke the client's grants.
- **Dropped, needs a new approval to return:** daily triage, weekly metrics, retention purge, Jira handoffs, evidence store. Not authorized: Apple Reminders, Calendar or Notion promotion automation, habit analytics, or any schedule, credential, consent, permission, purge or write not stated here. Native Todoist connectors need Jim's approval each.

## 13. Follow-ups

V7 is the sole writer of follow-up state (waiting, owed, value-add and outcome threads), as one step of the hourly pipeline, running a full reconciliation of every approved source on every tick (skipping or throttling needs its own decision): mail, Calendar, Jira, Todoist, Notion, interview context; never Asana or client material.
- **Not delivered** until one natural run shows the whole read, write and read-back and a second adds no duplicate; until then dry run only. Creating its tables and each source grant need Jim's yes separately; the step gets no new permission.
- One write path, whole batch, read back; a Jim checkpoint override never edits the source's due date. A failed source keeps the last threads and does not advance its checkpoint. Strong proof closes a thread for good; an intermediate task, chase email or ended calendar block never does.
- It grants no Daily Report region. Acting on a follow-up (confirm, update, draft, send, propose, promote) is not delivered.
