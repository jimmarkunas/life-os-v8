# Mail, hiring and recruiters

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 8. Mail

**Job newsletters (V7 runs this inside the hourly pipeline).**
- Sender names never define what is searched. No message silently disappears between being seen, classified and processed. Every list is read to its last page; missing or truncated results are not zero. Missing metadata is never guessed.
- A card list counts only when complete, with company and role on every card; never a first-N sample. Every DEGRADED result names a safe error code; an error outranks pending recovery, which outranks PASS. No production message ID or provider is hard-coded into lasting behavior.
- A message is marked Done only when every job from it has a final outcome (published and read back, closed, duplicate, purged or excluded). It leaves the inbox for the newsletter folder before it is read.
- **Cleanup limits:** change only the exact message IDs the approved sender rules selected. Gmail adds `J Newsletters` and removes Inbox, later adds `Processed` or `Done`; Outlook files into its newsletter folder. A retired sender's mail is labelled `Retired`, never `Processed`. Never delete, never untrash, and verify the change.
- Direct recruiter, hiring-manager, staffing, referral, interview and application-status mail is never touched by newsletter cleanup. Later mail waits for a later run. Cleanup failure does not undo saved jobs.
- Retention rule (nothing runs it): accepted newsletter mail 60 days old by Gmail's own date may be moved to Trash, one verified exact ID at a time, never permanently deleted, never searched more widely, never untrashed automatically; this is upkeep, not a condition of a run passing.

**Full mail census and routing: not delivered** (nothing schedules it), so its absence never means "no mail". If built or run by hand: one Gmail and Outlook census with at least 48 hours of overlap, including archived and deleted mail; each message ID classified once as job source, human hiring or unrelated, and reconciled. Each human hiring message gets one handoff to Hiring Pipeline, independent of the newsletter run; neither rolls back the other, and cleanup never changes it. A Dice relay message (`@user.dice.com`, "is shared with you") may count as human; infer no recruiter, company or stage from that alone. Raw mail never leaves process memory; logins stay in the secret store.

**Mail Alerts (physical mail).** V7 is the sole writer of this Daily Report region. Missing or unaccepted evidence is DEGRADED, with no fallback scan for unread mail. Physical mail never appears in Attention.

**Routing targets:** human outreach to Recruiters; hiring-stage evidence to Hiring Pipeline; actionable or risk notices to Attention; job alerts to Jobs; physical mail to Mail Alerts.

## 9. Hiring and interviews

- **V7 is the sole writer of the interview pages** (one parent per company and role; a child page per real round, named `Interview <N>: <Interviewer> (M/D/YY)` when known). Until the V7 setting `INTERVIEW_OS_WRITER=v7` is set, the step is a dry run. Only an edit to this section reverses ownership.
- The old interview writer has no authority: `INTERVIEW_CANON_WRITE_AUTHORIZED: false`. No one runs it in apply mode, builds its input, or creates, updates, reorders or normalizes interview pages with it.
- Jim's notes are never rewritten. A hand-made page is not adopted or rewritten unless Jim adds the line `LIFE OS: adopt`. Replaying unchanged evidence writes nothing.
- The interview writer never sends or changes email, Calendar, Jira or a job's hiring status, and never enriches from the web unattended.
- Hiring Pipeline is the only interview surface on the Daily Report. A uniquely resolved opportunity gets one `Opportunity Notes` link; otherwise `Needs Notes`, never a guessed URL. No separate prep or cockpit panel.
- It is a current view, not a second status store. **The Job Ledger row alone decides whether a pursuit is open or closed;** mail and Calendar add rounds and next steps, and Notion pages give context only. Where a page sits never decides. Jim's Confirm Rejected and Reopen are one Job Ledger write each. (V7's daily build still treats a page under Retired Opportunities as closed when no active page matches. That is a fault to fix, not a rule.) A staffing partner is context, not a second opportunity. A past date is never shown as upcoming.
- The Interview Archive has one row per company, only links, never moves or copies notes, and has no unattended maintenance.
- **Recruiters:** direct person-to-person hiring outreach only. A new contact or reply is Needs Action; Waiting gets a follow-up two business days later; Mark as Sent creates one Waiting row. `Done`, `Completed` and `Dismissed` are Jim's and are never changed by a later message.
