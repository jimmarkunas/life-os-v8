# Mail, hiring and recruiters

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 8. Mail

**Job newsletters (V7 runs this inside the hourly pipeline).**
- Sender names never define what is searched. No message silently disappears between being seen, classified and processed. Every list is read to its last page; missing or truncated results are not zero. Missing metadata is never guessed.
- A card list counts only when complete, with company and role on every card; never a first-N sample. Every DEGRADED result names a safe error code; an error outranks pending recovery, which outranks PASS. No production message ID or provider is hard-coded into lasting behavior.
- A message is marked done only after its jobs are saved in the Job Ledger. It may leave the inbox for the newsletter folder before it is read.
- Direct recruiter, hiring-manager, staffing, referral, interview and application-status mail is never touched by newsletter cleanup. Later mail waits for a later run. Cleanup failure does not undo saved jobs.
- Retention rule (nothing runs it): accepted newsletter mail 60 days old by Gmail's own date may be moved to Trash, one verified exact ID at a time, never permanently deleted, never searched more widely, never untrashed automatically; this is upkeep, not a condition of a run passing.

**Full mail census and routing: not delivered** (nothing schedules it). No one may read its absence as "no mail". If built or run by hand:
- One Gmail and Outlook census over a fixed window with at least 48 hours of overlap, including archived and deleted mail in the window; every immutable ID classified exactly once as job source, human hiring or unrelated, and reconciled; a prior accepted message still in the window must still appear.
- Each human hiring message gets exactly one handoff to Hiring Pipeline (create, update, no change or review), independent of newsletter success or failure; neither rolls back the other, and hiring uncertainty never weakens newsletter checks. Human hiring mail is never changed by cleanup.
- A Dice relay message (`@user.dice.com` with "is shared with you") may count as human; infer no recruiter, company or stage from that alone.
- Source files and their trigger are published together; raw mail never leaves process memory; a failed recovery writes nothing and blocks that message.
- Provider logins stay in the secret store; tokens stay in memory.

**Mail Alerts (physical mail).** V7 is the sole writer of this Daily Report region. Missing or unaccepted evidence is DEGRADED, with no fallback scan for unread mail. Physical mail never appears in Attention.

**Routing targets:** human outreach to Recruiters; hiring-stage evidence to Hiring Pipeline; actionable or risk notices to Attention; job alerts to Jobs; physical mail to Mail Alerts.

## 9. Hiring and interviews

- **V7 is the sole writer of the interview pages** (one parent per company and role; a child page per real round, named `Interview <N>: <Interviewer> (M/D/YY)` when known). Until the V7 setting `INTERVIEW_OS_WRITER=v7` is set, the step is a dry run. Only an edit to this section reverses ownership.
- The old interview writer has no authority: `INTERVIEW_CANON_WRITE_AUTHORIZED: false`. No one runs it in apply mode, builds its input, or creates, updates, reorders or normalizes interview pages with it.
- Jim's notes are never rewritten. Existing hand-made pages are not adopted or rewritten unless Jim adds the adoption line. Replaying unchanged evidence writes nothing.
- The interview writer never sends or changes email, Calendar, Jira or a job's hiring status, and never enriches from the web unattended.
- Hiring Pipeline is the only interview surface on the Daily Report. A uniquely resolved opportunity gets one `Opportunity Notes` link; otherwise `Needs Notes`, never a guessed URL. No separate prep or cockpit panel.
- It is a current view, not a second status store: cold leads take status from the Job Ledger, people-led ones from accepted mail and Calendar; Notion pages give context only. A staffing partner is context, not a second opportunity. A past date is never shown as upcoming.
- The Interview Archive has one row per company, only links, never moves or copies notes, and has no unattended maintenance.
- **Recruiters:** direct person-to-person hiring outreach only; `Done` is Jim's.
