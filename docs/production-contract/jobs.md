# Jobs

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 7. Jobs

**Code of record:** V7's job modules, [`config/job-engine.json`](https://github.com/jimmarkunas/life-os-v7/tree/main/config) (fixed safety values) and [`LANES.md`](https://github.com/jimmarkunas/life-os-v7/blob/main/docs/LANES.md) (the lane matrix). Acquisition only finds vacancies. One shared engine owns identity, qualification, storage, lifecycle and display. The Notion Job Lane Configuration panel changes only approved lane controls, through validation; an invalid, missing or duplicate setting is DEGRADED and allows no write. Check current settings, never history.

**Lanes**
- **US Remote**, fed by newsletters and the public web (both are routes into this one lane, not lanes of their own). Web sources: the configured registry plus gap discovery capped at 200 new candidates a day.
- **UK Scale-Up:** active. It has known gaps (boards with no reader, some non-vacancy pages reaching Review) and is not certified complete. Jim's keep list names roles that must reach Review whatever their score.
- **UK Skilled Worker:** **OPEN, see Jim's question 1.** The old contract says quarantined (no acquisition, no source-driven changes, no empty or closed lane inferred; existing rows and the reference page kept; re-entry only on Jim's explicit authorization). V7's lane notes and code say Jim made it active. Its approved later design uses cloud jobs for compute and a sheet only as a non-canonical employer index.

**Identity and storage**
- One Stable Job Key per vacancy: the existing key; else company + provider job ID; else the cleaned application URL; else company, role and location. A production key is never rewritten.
- The Job Ledger is the only store; job pages are filtered linked views, one table each, never rebuilt by hand. Active pages are not moved, renamed, recreated or deleted; the old Job Boards page is retired, never written to, and not deleted or archived.
- Existing key: update. Proven absent: create one row. Duplicate or unsure: DEGRADED. Never auto-delete duplicates, and never delete rows to make numbers match.
- A job missing from a source is not closed. Closure needs definite evidence.

**Qualification**
- Fit floor 72 for every lane; provider scores count for nothing. Re-qualify when Fit changes. A target company never changes the floor.
- Explicit posted pay floors: US Remote $75,000; Scale-Up £40,000; Skilled Worker £65,000. Missing pay is allowed.
- US Remote is remote only (unknown is Review). Both UK lanes need London or Greater London, any work mode.
- New admission age: US Remote 14 days (unknown is Review), Scale-Up 30 days (unknown is not suppressed), Skilled Worker 14 days. A first-party board role stays while its board lists it. An email's arrival date never stands in for the posting date.
- Scale-Up needs positive route evidence; membership of its curated sponsor list counts. Skilled Worker needs the actual employer on the sponsor register; vacancy silence does not override the list; a recruiter's own licence never qualifies an unknown client; unresolved employer is Review.
- A vacancy valid for both UK routes is one job shown under Scale-Up, with both routes kept. Each new vacancy has exactly one visible lane, never duplicated across pages. Any re-entry of a quarantined lane sets its precedence first.
- Newsletter jobs below the floor are Excluded, not sent to Review. Plausible Review or excluded jobs are shown with the exact reason.
- Safe identity lets a job be stored before final enrichment. A source or accounting failure is DEGRADED, never zero.
- Terminal evidence comes from the employer, its job system or a verified application page. Without it, a newsletter job and its message stay **pending recovery** and are never finalized; browser recovery is not delivered. Never fabricate a vacancy URL.

**Lifecycle**
- First Surfaced is set once. Ready date defaults to one CT calendar day later: Today until then, Yesterday on that date; a blank decision stays Yesterday; unresolved Review or Apply becomes Sticky; Skip stays visible that day, then Removed. Direct human outreach is exempt. Age shows as Today, Yesterday or >2 Days.
- The Applied checkbox is the only sign of a real submission. Applied On is stamped once and later edits kept. Applied jobs leave the cold views and feed Hiring Pipeline. The old `Submitted` decision is converted to Applied once and never created again.
- Definite closure becomes Expired or Removed.
- Unapplied jobs are retired 30 days after posting (else first seen) unless protected by an active pursuit: page to Notion trash, marked purged, 90-day tombstone. **Applied jobs are never destructively retired.** A first-party role still on its board is kept. If the Hiring Pipeline page is configured but unreadable, retire nothing.
- Views: active lanes show Admitted, not Applied, live or unknown, Today, Yesterday or Sticky. The newsletter history view keeps Admitted and Review rows at or above the floor regardless of age or Applied (retirement above still applies), newest first.
