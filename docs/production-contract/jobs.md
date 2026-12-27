# Jobs

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 7. Jobs

**Code of record:** V7's job modules, [`config/job-engine.json`](https://github.com/jimmarkunas/life-os-v7/tree/main/config) (fixed safety values) and [`LANES.md`](https://github.com/jimmarkunas/life-os-v7/blob/main/docs/LANES.md) (the lane matrix). Acquisition only finds vacancies. One shared engine owns identity, qualification, storage, lifecycle and display. The Notion Job Lane Configuration panel changes only approved lane controls, through validation; an invalid, missing or duplicate setting is DEGRADED and allows no write. Check current settings, never history.

**Lanes**
- **US Remote**, fed by newsletters and the public web (source lists, employer boards and role searches). Both are routes into this one lane, not lanes of their own.
- **UK Scale-Up:** active. It has known gaps (boards with no reader, some non-vacancy pages reaching Review) and is not certified complete. Jim's keep list names roles that must reach Review whatever their score.
- **UK Skilled Worker:** active. V7 has no acquisition of its own for it; jobs reach it by routing. Its approved later design uses cloud jobs for compute and a sheet only as a non-canonical employer index.

**Identity and storage**
- One Stable Job Key per vacancy: the existing key; else company + provider job ID; else the cleaned application URL; else company, role and location. A production key is never rewritten.
- The Job Ledger is the only store; job pages are filtered linked views, one table each, never rebuilt by hand. Active pages are not moved, renamed, recreated or deleted; the old Job Boards page is retired, never written to, and not deleted or archived.
- Existing key: update. Proven absent: create one row. Duplicate or unsure: DEGRADED. Never auto-delete duplicates, and never delete rows to make numbers match.
- A job missing from a source is not closed. Closure needs definite evidence.

**Qualification** (every lane)
- Fit 72 or more admits, if every other check passes. 60 to 71 is Review. Below 60 is excluded. Below 68 with a second open question is excluded.
- **Exceptions to the Fit scores only; every other check still applies:** a keep-list role below 72 is Review. A job read only from its title or listing page is Review at best, also below 60. A short posting on an employer's Greenhouse, Lever or Ashby board, or a Scale-Up sponsor's own board, is admitted at Fit 60 or more if every other check passes, and is Review below 60.
- Provider scores count for nothing. Re-qualify when Fit changes. A target company never changes the floor.
- Explicit posted pay below the floor is excluded: US Remote $75,000; Scale-Up £40,000; Skilled Worker £65,000. Missing pay is allowed.
- A known market that is not the lane's is excluded. A closed vacancy is excluded.
- **US Remote:** remote is assumed (shown as `remote assumed`) unless the employer requires hybrid or office attendance. A job from an employer's own board also needs a US place or statement, else Review.
- **Both UK lanes:** London or UK-wide remote counts; no stated place is Review. Scale-Up excludes any other stated place. For Skilled Worker another place is Review unless V7's code names it as outside.
- **Admission age:** US Remote 14 days, Scale-Up 30, Skilled Worker 14; older is excluded. With no posting date, the date V7 first saw the job counts. (`LANES.md` differs on undated jobs; the code is followed.)
  - **Employer's own board:** the same limits in US Remote and Scale-Up; no age limit in Skilled Worker.
  - **Newsletter jobs:** at intake, the age on the job card plus the days since the email arrived; too old is dropped. After that, the job page's posting date counts, else the date V7 first saw the job.
- Scale-Up needs positive route evidence; membership of its curated sponsor list counts. Skilled Worker needs the actual employer on the sponsor register; vacancy silence does not override the list; a recruiter's own licence never qualifies an unknown client; an unresolved employer or unloaded register is Review.
- A vacancy valid for both UK routes is one job shown under Scale-Up, with both routes kept. Each new vacancy has exactly one visible lane, never duplicated across pages.
- Review and excluded jobs keep the exact reason. Safe identity lets a job be stored before final enrichment. A source or accounting failure is DEGRADED, never zero.

**Jobs without the employer's own page**
- A LinkedIn job whose employer link stays hidden is published with the LinkedIn posting, flagged as an aggregator link. A Scale-Up sponsor with no job board may be posted from its listing page, as Review, when the place qualifies.
- Otherwise the job is held, gets one more try on day 6 and is excluded after 7 days, which lets its message finish. Never fabricate a vacancy URL.

**Applied, retirement and removal**
- First Surfaced is set once. The Applied checkbox is the only sign of a real submission. Applied On is stamped once and later edits kept. Applied jobs feed Hiring Pipeline.
- A job that is **Applied, has a Saturn Decision, or is in an active pursuit is never retired or removed.** If the Hiring Pipeline page is configured but unreadable, retire nothing.
- Unapplied jobs are retired by posting date (else First Surfaced): US Remote when older than 14 days, Scale-Up older than 30, listed or not. Skilled Worker and other rows with no lane age are retired at 30 days, and there a role still on its employer's board is kept. Retiring moves the page to Notion trash, marks it purged and keeps a 90-day tombstone.
- A published job whose lane decision becomes Excluded also goes to Notion trash, at most 40 pages a run, under the same protections.
