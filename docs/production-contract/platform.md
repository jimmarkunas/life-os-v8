# Agents, memory and clean-up

Part of the [Production Contract](../production-contract.md). **DRAFT. Not in force.**

## 5. Agents

- **No agent runs where Jim cannot see it and stop it.** When work goes to an offline agent on an already released ticket, Oracle makes one ssh call over Tailscale to the Mac with one restricted key (forced command, no pty, no forwarding, from the Oracle address only). It opens an Orca tab, or a VS Code or Claude app session where Jim presses Enter or confirms the folder once; no program clicks for him. Cloud sessions are not started (they cannot be cancelled).
- Sessions can be listed, read and cancelled. Cancel reports success only when the Mac confirms it. What runs is asked of the real system, never recorded. At most one live session per agent; no timer or poller. The off switch is the Mac file `~/.lifeos/agent-start/DISABLED`.
- A started Orca session may use the V7 repository only (git, gh, Jira, Concord), with no sudo and no other home folders.
- Refused, unplaced, off or failed starts leave an Agent Inbox item asking Jim to start the agent.

## 6. Memory, graph and grooming

**Graph refresh** (Oracle). The build load takes architecture sources only (repository files and the Notion registries) and copies no Jira ticket, pull request, proof or requirement; those are read on demand behind the caller's grants. The personal load holds existing personal sources. The timer only adds; it never deletes (a record gone from its source is hidden). Each run writes a checkpoint; readers trust it for 24 hours. The third failure in a row leaves one Agent Inbox row, updated on the next success. Physical cleanup is separate, approved and unscheduled. It changes no grant.
- Its principal also reads Personal Gmail sender and recipient headers and Personal memory (grants `g-graph-refresh-personal-gmail_headers` and `g-graph-refresh-personal-memory_recall`, both expiring 2027-03-13), and outputs counts only. To revoke one or both, set `revoked` true on the grant in the gateway's access file and release the gateway; nothing else changes.

**Notion grooming scan** reads pages edited since its last run and writes at most one Agent Inbox item a day, nothing on a clean day, and changes no page. It reads its four scan tokens and the Inbox writer by name from Bitwarden and creates no credential. A failed run leaves one alert. Off: `install-notion-grooming.sh disable`.

**Grooming report** reads Honcho (as the gateway's user) and Aura (read-only driver) and writes at most one Agent Inbox item a week when something is actionable or unreadable. It runs no model, makes no paid call, creates no credential or grant and changes no store. Expiry and database constraints are unknown, so nothing is an expiry candidate. It retries once; a reading older than eight days is stale. **Any cleanup is a separate manual step needing Jim's approval naming the store, namespace or IDs, action and that week's digest;** Aura rechecks the digest under the writer lock with a verified backup; Honcho revokes and corrects, never physically deletes. Off: `install-grooming-report.sh disable`.

**Housekeeping (approved, being built).** One cleanup feature: one schedule, one switch per area, one safety routine (preview, backup or archive, daily cap, never-touch list) and one weekly report. Each area keeps its own rule for what is safe to remove, its login and its host. **The Notion fixer is off.** Turning it on needs Jim's yes for edit access. It never trashes a page and never touches canon or rule pages, the Job Ledger, creative writing, original records or views Jim arranged; a found password or key is told to Jim, never edited.

## 14. Reviews, files and clean-up

- **Weekly Review (delivered):** one row per Friday week ending, holding the content summary, decision queue and Drive hygiene note. Reviewed and Applied are Jim's. Changing any source from the queue needs Jim's approval. Switch `WEEKLY_REVIEW`; rollback is off plus archiving the row, keeping existing rows.
- **Run cleanup:** deletes only completed V7 workflow runs older than 30 days; never running, queued or [protected](https://github.com/jimmarkunas/life-os-v7/blob/main/.github/protected-runs) ones, and nothing else. Own workflow with only `actions: write`; manual runs are dry by default; bounded (600 calls, one a second, stop on limits, no retry); writes a receipt. Deleted runs cannot be restored.
- **Drive Index: not delivered.** Metadata only; file contents are never copied into Notion.
- **Daily Report archive, Notes freeze and reset: not delivered.** Old archives are history; nothing creates, edits or deletes them.
- **Run continuity: dormant**, nothing supplies it and it creates no obligation. Its state file is history. If its code is ever run, only the program writes it: validate, apply exactly one change, write atomically, read back, keep the last good state on failure, never invent a PASS, never a second file, never require a quarantined lane. No LLM writes it.
- **Coverage and system health reporting: not delivered.**
