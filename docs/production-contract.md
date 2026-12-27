# LIFE OS Production Contract (V8)

**DRAFT. Not in force.** Until Jim approves this text, the contract in force is [life-os-v7 `docs/life-os-production-contract.md`](https://github.com/jimmarkunas/life-os-v7/blob/main/docs/life-os-production-contract.md) with its seven parts. Once approved, this file is the only copy.

Timezone: America/Chicago (CT). Owner: Jim, the single scheduling authority through this contract. Agent rules (identity, Jira, merges, deploys, approvals, privacy) are in [AGENTS.md](../AGENTS.md) and are not repeated here.

## 1. V8 and V7

- **V8 (this repository) is the source of truth.** A rule changes here, and only on Jim's explicit current instruction.
- **V7 ([life-os-v7](https://github.com/jimmarkunas/life-os-v7)) still runs everything below that has not moved:** the scheduled GitHub jobs, the Oracle gateway and timers, the Mac helpers and every life app. Its code and [decision log](https://github.com/jimmarkunas/life-os-v7/blob/main/docs/DECISIONS.md) govern how a feature behaves until that feature moves.
- A feature moves one at a time. The old job goes off before the new one goes on, so only one ever writes. Moving a feature changes no schedule, writer or grant by itself.
- V7 becomes read only at the end, after every job has a V8 owner and one verified run. **It is never deleted.** life-os-v2 and life-os-automation are read only history; nothing in them runs.
- No V7 feature is dropped, and automatic job finding is kept. The one exception is seven Jira pieces, archived (see Jira).
- V7's supporting specifications may be read for their feature. **If one conflicts with this contract, this contract wins.** One that cannot be read degrades only its feature. Older contract versions are never needed to run anything.

## 2. Words used

- **Delivered:** built, verified, and recorded here by Jim. Anything else formerly done by the retired ChatGPT runner is **not delivered**: report it as such, never infer it from silence, never fall back to the retired runner, never show an empty result as trustworthy. Retirement moved nothing to V7 by itself.
- **DEGRADED:** a failed, missing, stale, partial, truncated, denied or uncorrelated read, write or read-back. It is never zero, "none" or "no change".
- **LIFE OS Daily Runs** (the retired runner) stays disabled. It is never enabled, scheduled, repaired, replaced or run, and reads and writes nothing. Disabled is the expected state. If found enabled, do not run it; report `RETIRED EXECUTOR ENABLED` to Jim. No ChatGPT automation may run LIFE OS production work.

## 3. Rules for every feature

**Data and trust**
- Never overwrite good stored data with stale, partial, ambiguous, failed or uncorrelated data. Old accepted data may stay visible only when marked as last accepted, with its time.
- Never pass off an older PASS as the current run. A healthy page timestamp never upgrades a stale part.
- A failed part is DEGRADED on its own; unrelated parts keep working.
- Retries and replays are idempotent. Retry the smallest failed unit, and read the real state again before repeating a write.
- Before writing to Notion, resolve the exact target or natural key. If absence or identity cannot be proven, create nothing.
- Never weaken a source, write or fail-closed guard to make a test or recovery pass.
- Changes need the smallest mechanical check before production; where CI covers the path, the exact commit must pass. A natural scheduled run is live acceptance, not the first test.
- Unattended work never uses metered Notion rows or SQL in place of public API snapshots. Read by known ID first, then saved view, then snapshot; metered queries only as an exception. A quota failure is DEGRADED.
- No provider errors, tokens, workflow IDs or internals on pages Jim reads. A self-check never appears in a report for people.
- Ordinary transient retry: at once, then about 20, 60 and 180 seconds; then DEGRADED.

**Natural keys**

| Record | Key |
| --- | --- |
| Drive Index | exact Drive file ID |
| Weekly Reviews | week ending |
| Target Companies | normalized company name |
| Job Ledger | exact Stable Job Key |
| Bills | the existing bill row |
| Recruiters | week ending + person + recruiter company + role (normalized) |
| Attention | week ending + category + item (normalized) |

**Jim's own words and marks are never changed:** Raw Notes, Live Notes, Jim's Notes, freeform sections, `Done`, `Applied`, `Reviewed`, and the weekly book-icon Notes block on the Daily Report. No program writes, resets, archives or restructures that block. A program writing to that page reads the whole page first, identifies the block, keeps it word for word, and stops if it cannot.

**One writer.** Each Daily Report region and each workload that writes has exactly one writer. A reader may not refresh or repair another writer's output, and no one reacquires its source.

**Never sent, stored or printed:** secret values; raw email bodies or raw MIME; full delivery addresses; payment details; tracking tokens. Personal and business data, grants and caches stay separate; client material stays out until Jim confirms its access rules.

**Alerts.** Phone alerts are off until LIFE OS is stable. This overrides every phone push named in older text. While they are off, each failure that would have reached the phone leaves one Agent Inbox item instead.

## 4. Schedules and approvals

Schedules stay exactly as they are. The full machine list, with late and missing limits, is [`scheduled_jobs.json`](https://github.com/jimmarkunas/life-os-v7/blob/main/lifeos/platform/scheduled_jobs.json).

| Where | What runs | When (CT unless said) |
| --- | --- | --- |
| GitHub | Hourly pipeline | Oracle tick at :17; GitHub backups at :07, :27, :47 |
| GitHub | Domain jobs; then V3 pages | after each tick; V3 also :40 |
| GitHub | Watchdog | :17, :47 |
| GitHub | Secret parity check | daily 13:23 UTC |
| GitHub | Run cleanup | daily 07:17 UTC |
| GitHub | Weekly safety check, then branch hygiene | Sunday 13:17 UTC |
| GitHub | Weekly Review | first run at or after Friday 10 PM |
| Oracle | Ticker watch; close release | every 15 minutes |
| Oracle | Gateway watch; relay health | every 5 minutes |
| Oracle | People jobs | hourly :05 |
| Oracle | Graph refresh | every 4 hours at :42 (1, 5, 9) |
| Oracle | Off-site backup; Honcho backup; Honcho token renewal | 2:30, 3:30, 3:45 AM |
| Oracle | Notion grooming scan | daily 9:23 PM |
| Oracle | Grooming report | Sunday 10 PM |
| Mac | Backup | Sunday 11 PM |
| Mac | Contacts push; worktree cleanup | 6:20 AM; 3:17 AM |
| Mac | iMessage helpers | on demand, no clock |

**Rules**
- A new or changed schedule needs Jim's approval here, one at a time. Schedules already configured stay authorized. Cadences floated as ideas are not approved. Each workload runs on its own trigger and need not wait for unrelated ones. While the stability freeze (LIFE-686) is active, a new or changed schedule also needs its named exception.
- The approval records: owner; workflow and trigger; CT and daylight-saving meaning; producers, consumers and freshness targets; resource and provider budgets, shared quotas and contention; exactly one writer (a read-only job needs no write permission); retry bounds; checkpoints covering missed, duplicate and late starts; receipts for complete, degraded and incomplete runs with run ID, commit and read-back; natural-run evidence; rollback; owner test; and a measured safe pilot.
- No second scheduler service, helper schedule, shadow monitor, extra watchdog, retry task, dispatcher, duplicate workflow family or new datastore.
- A script with no LLM that only reads may run on a V7 workflow or an Oracle timer once Jim approves that schedule here: what, where, when and what it writes. Its one write is Agent Inbox items. It never deletes, renames, moves or edits anything, never changes a permission, never sends anything outside LIFE OS, and never starts or wakes an agent. A script that would change content needs its own approval.
- Production, credentials, permissions and security settings need Jim's yes each time ([AGENTS.md](../AGENTS.md)). Gateway releases follow [the release rule](https://github.com/jimmarkunas/life-os-v7/blob/main/docs/life-os-development-policy.md).

## Feature parts

The parts are this contract, with the same force. Section numbers run across them.

- [Jobs](production-contract/jobs.md): section 7
- [Mail, hiring and recruiters](production-contract/mail-hiring.md): sections 8, 9
- [Jira, Todoist and follow-ups](production-contract/jira-todoist.md): sections 11, 12, 13
- [Agents, memory and clean-up](production-contract/platform.md): sections 5, 6, 14
- [Daily Report, Calendar, money and orders](production-contract/daily-life.md): section 10
