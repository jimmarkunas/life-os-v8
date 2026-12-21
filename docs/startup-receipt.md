# Startup receipt and checkpoint format

Schema `v8.startup.receipt.1`. Scripts have no Notion, Jira or credential access. The agent reads sources with its
own connectors; `scripts/v8_startup.py` records, hashes and validates what was read. Everything lives under the
git-ignored `.v8/` folder.

## Input: `.v8/reads/`

`manifest.json`, plus one content file per source (the text the agent actually read, saved as plain text):

```json
{
  "sources": [
    {"name": "v8_spec", "status": "read", "revision": "<revision read>", "current_revision": "<latest known, optional>", "file": "v8_spec.txt"},
    {"name": "role_page", "status": "denied", "note": "<exact error>"}
  ],
  "facts": {"milestone": "...", "owners": "...", "blockers": "...", "capabilities": ["..."]}
}
```

Required source names: `v8_spec`, `role_page`, `agent_bootstrap`, `memory_md`, `jira_package`.
Required facts: `milestone`, `owners`, `blockers`, `capabilities`.
`current_revision` comes from a server-side revision where one exists (the Buzz capabilities startup sources).
Set `excerpt: true` on a source whose saved content is only the relevant excerpt. The receipt labels that coverage as
`excerpt`; absent coverage metadata is `unspecified` and is never promoted to a full read.

A source counts as read only if its content file exists, is not empty and a revision is recorded. Otherwise it is
`missing`, `denied`, `unavailable` or `stale` (read revision differs from `current_revision`).

## Output: `.v8/receipts/latest.json`

| Field | Meaning |
| --- | --- |
| `identity` | agent name and surface from the exact live Codex thread record, or a process registry entry whose recorded start time matches the current process; never from a local instruction file |
| `project` | repository name from the git remote |
| `sources[]` | `name`, `status`, `revision`, `sha256` of the content file, `read_at` (file time), `coverage` (`excerpt`, `full` or `unspecified`), `note` |
| `milestone`, `owners`, `blockers`, `capabilities` | passed through from `facts` |
| `last_checkpoint` | newest prepared checkpoint (`id`, `revision`, `sha256`), or null |
| `missing[]` | every item that is missing, stale or denied, with the exact reason |
| `consequential_work` | `allowed` only when `missing` is empty, else `withheld` |
| `unrelated_work` | always `allowed` |
| `elapsed_ms` | time to build the receipt |

The receipt holds hashes and revisions, never source content. Exit code is 0 when consequential work is allowed, 3 when withheld.

## Checkpoint

`python3 scripts/v8_startup.py checkpoint --case C --kind decision|completed|scope|blocker|handoff --title T --wording W --rationale R --conditions X --evidence E --next N [--id ID]`

The id is stable: `ckpt-` plus a hash of case, kind and title, unless `--id` is given. The command keeps one local
prepared entry per id in `.v8/checkpoints/` and reports `created`, `updated` (content changed, revision + 1) or
`unchanged` (a retry). It prints a block that starts with `<!-- checkpoint:ID -->`. The agent writes that block into
the existing Notion V8 page or Jira, replacing the block with the same marker if one exists. The authoritative record
stays there; the local entry is only a prepared copy.
