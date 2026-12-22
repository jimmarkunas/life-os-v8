# Agent identity and checkpoint

`scripts/v8_startup.py` has two commands. It uses only the standard library and has no network or credential access.

## Identity

```sh
python3 scripts/v8_startup.py identity
```

Prints `agent=<name> surface=<surface>`, or `agent=UNKNOWN` and exit code 3. Identity comes from the live window
registry, never from a tracked or local instruction file, so sign shared posts with the printed name.

The registry lookup is either the exact Codex thread record, or a process registry entry whose recorded start time
matches the live process. On macOS the helper reads one process record with libc `sysctl` using the `kern.proc.pid`
MIB. It requires a successful read of the complete 648-byte `kinfo_proc` record and verifies the returned PID before
using its start time or parent PID. The SDK headers place `p_starttime.tv_sec` at byte 0, `p_pid` at byte 40 and
`e_ppid` at byte 560. On Linux it reads the process start ticks and parent PID from `/proc/<pid>/stat` and the boot time
from `/proc/stat`. Any failed or incomplete read leaves identity unresolved; the helper does not invoke `ps`.

## Checkpoint

```sh
python3 scripts/v8_startup.py checkpoint --case C --kind decision|completed|scope|blocker|handoff --title T \
  --wording W --rationale R --conditions X --evidence E --next N [--id ID]
```

The id is stable: `ckpt-` plus a hash of case, kind and title, unless `--id` is given. The command keeps one local
prepared entry per id in the git-ignored `.v8/checkpoints/` and reports `created`, `updated` (content changed,
revision + 1) or `unchanged` (a retry). It prints a human-readable block and a compact JSON `checkpoint-data` marker.
The agent writes both into the existing Notion V8 page or Jira, replacing the block with the same marker if one exists,
so a retry never adds a second record. The local file is a working copy, not evidence.

## Recovering the last checkpoint

```sh
python3 scripts/v8_startup.py checkpoint-last FILE...
```

Reads the text you saved from the Notion page or Jira (the files you pass) and prints the newest valid checkpoint. A
marker counts only when its schema, fields, id, ISO time with zone and `sha256` digest all check out; the highest
revision per id wins; two different copies at one revision exit with code 3 instead of guessing. The digest is a
checksum, not authentication. Local `.v8/checkpoints/` files are never read here.
