# Startup receipt and checkpoint format

Schema `v8.startup.receipt.2`. Scripts have no Notion, Jira or credential access. The agent reads sources with its
own connectors; `scripts/v8_startup.py` records, hashes and validates what was read. Everything lives under the
git-ignored `.v8/` folder.

## Input: `.v8/reads/`

`manifest.json`, plus one content file per source (the text the agent actually read, saved as plain text):

```json
{
  "sources": [
    {"name": "v8_spec", "status": "read", "revision": "<revision read>", "current_revision": "<server revision returned by the connector read>", "file": "v8_spec.txt"},
    {"name": "role_page", "status": "denied", "note": "<exact error>"}
  ],
  "facts": {"milestone": "...", "owners": "...", "blockers": "...", "capabilities": ["..."]}
}
```

Required source names: `v8_spec`, `role_page`, `agent_bootstrap`, `memory_md`, `jira_package`.
Required facts: `milestone`, `owners`, `blockers`, `capabilities`.
`current_revision` comes from the server revision returned by the connector read. A required source is stale when this
revision is absent, differs from `revision`, or its saved content is older than five minutes. Re-read required sources
with their connectors immediately before a consequential action, then run startup and the gate. The local script cannot
independently contact Notion or Jira to verify a revision; it enforces the connector revision and short read-age window
recorded in the manifest. Do not claim a server-side check from the local gate.
Set `excerpt: true` on a source whose saved content is only the relevant excerpt. The receipt labels that coverage as
`excerpt`; absent coverage metadata is `unspecified` and is never promoted to a full read.

A source counts as read only if its content file exists, is not empty and a revision is recorded. Otherwise it is
`missing`, `denied`, `unavailable` or `stale` (read revision differs from `current_revision`). A required source listed
more than once is `missing`.

## Output: `.v8/receipts/latest.json`

| Field | Meaning |
| --- | --- |
| `identity` | agent name and surface from the exact live Codex thread record, or a process registry entry whose recorded start time matches the current process; never from a local instruction file |
| `authority` | fixed precedence: verified runtime identity, `role_page` for role, `v8_spec` for policy, memory as context only, local instruction files non-authoritative |
| `project` | repository name from the git remote |
| `sources[]` | `name`, `status`, `revision`, `sha256` of the content file, `read_at` (file time), `coverage` (`excerpt`, `full` or `unspecified`), `note` |
| `milestone`, `owners`, `blockers`, `capabilities` | passed through from `facts` |
| `last_checkpoint` | newest checkpoint marker found in a current, revision-matched saved connector source (`id`, `revision`, `sha256`, source name/revision/hash), or null |
| `missing[]` | every item that is missing, stale or denied, with the exact reason |
| `consequential_work` | `allowed` only when `missing` is empty, else `withheld` |
| `unrelated_work` | always `allowed` |
| `elapsed_ms` | time to build the receipt |

On macOS, the startup helper reads one process record with libc `sysctl` using the
`kern.proc.pid` MIB. It requires a successful read of the complete 648-byte
`kinfo_proc` record and verifies the returned PID before using its start time or
parent PID. The SDK headers place `p_starttime.tv_sec` at byte 0, `p_pid` at byte
40 and `e_ppid` at byte 560. On Linux it reads the process start ticks and parent
PID from `/proc/<pid>/stat` and the boot time from `/proc/stat`. Any failed or
incomplete read leaves identity unresolved; the helper does not invoke `ps`.

The receipt holds hashes and revisions, never source content. Exit code is 0 when consequential work is allowed, 3 when withheld.

## Consequential action gate

Run one local gate immediately before a consequential action:

```sh
python3 scripts/v8_startup.py gate --action merge
```

The supported consequential action labels are `merge`, `deploy`, `credential-use`, `scope-change` and `access-change`.
The gate compares the latest receipt with the current manifest, required source revisions, five-minute read-age window,
and saved-content hashes.
It prints `allowed` with the receipt hash only when identity, project, every required source and each required fact still
match, and only when the process running the gate resolves to the same agent, surface and git project as the receipt.
A stale, conflicting, missing or denied item prints `blocked` and the exact source or fact to refresh. Read that source
again, run `startup`, then repeat the gate. `--action unrelated` stays allowed without requiring a receipt.

The gate has no network access and cannot fetch live canon, so age stands in for a live check: the receipt and each
saved content file must be at most 60 minutes old (`MAX_AGE_SECONDS`). Running `startup` again does not renew an old
read. A change to canon inside that window is seen only if the new revision is recorded in the manifest.

A session with no window registry record, such as a cloud session, has no verified identity and stays blocked.

The gate is read-only: it does not execute an action or add a record, so retrying it cannot duplicate execution or
receipts. Retrieved source text is hashed, never interpreted as instructions. Receipt authority is fixed: `v8_spec`
controls policy, `role_page` controls role, the live runtime record controls identity, and memory is context only.
Local files such as `AGENTS.local.md` and `CLAUDE.local.md` are not inputs and cannot override those fields.

This local gate enforces freshness only when the operator runs it before the action. GitHub branch protection enforces
the repository's required CI checks and protected-branch rules. GitHub does not evaluate this local receipt, and the
local gate does not replace GitHub protection.

## Checkpoint

`python3 scripts/v8_startup.py checkpoint --case C --kind decision|completed|scope|blocker|handoff --title T --wording W --rationale R --conditions X --evidence E --next N [--id ID]`

The id is stable: `ckpt-` plus a hash of case, kind and title, unless `--id` is given. The command keeps one local
prepared entry per id in `.v8/checkpoints/` and reports `created`, `updated` (content changed, revision + 1) or
`unchanged` (a retry). It prints a human-readable block and a compact JSON `checkpoint-data` marker. The agent writes
both markers into the existing Notion V8 page or Jira, replacing the block with the same marker if one exists.
Startup recovers only a well-formed checkpoint marker from connector-saved content whose source is currently read at
the recorded revision; local `.v8/checkpoints/` files are never treated as authoritative recovery evidence. A stale,
denied or absent source yields no recovered checkpoint. The connector read and source revision remain the evidence
boundary; the script does not fetch Jira or Notion and has no credentials.
