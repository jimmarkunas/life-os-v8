# Real-data release record

Building and verifying a folder are always allowed. Each release folder has `.lifeos-release.json`, binding the full commit, a hash of the commit author's canonical id, the protected-change bit, and a hash of the folder contents plus those metadata fields. The folder hash excludes only the `folder_sha256` field itself. Changing payload or metadata invalidates the recorded hash. A change to `brain/`, `gateway/files/`, `gateway/packages.txt`, `gateway/base.txt`, `gateway/release.py`, or `tools/real_run/` marks the folder protected; a grants-only change does not.

Only root's Oracle switch checks `/var/lib/lifeos-buzz-mcp/real-data-records/<full-commit>.json`, immediately before atomically changing the current symlink. The record directory must already exist, be root-owned, and have mode 0700 or stricter; the real-run script refuses if it is not. The switch verifies the record's commit and folder hash against the folder manifest, all source read counts, sequential question numbers with only `PASS`, and start/end UTC times. It exempts only the current symlink's recorded previous folder for rollback. The gateway and refresh use the same checked switch with their respective current link/service.

The record has exactly this shape; the source objects hold successful read counts and returned row counts, never text. Question numbers contain no question wording or ids. `started_by_sha256` is the hash of the canonical account id that started the root run, and must differ from the commit author's canonical id hash.

```json
{
  "schema": 2,
  "commit": "<40 lowercase hex characters>",
  "folder_sha256": "<64 lowercase hex characters>",
  "started_by_sha256": "<64 lowercase hex characters>",
  "source_reads": {
    "index": {"reads": 1, "rows": 0},
    "graph": {"reads": 1, "rows": 0},
    "memories": {"reads": 1, "rows": 0}
  },
  "questions": [{"number": 1, "result": "PASS"}],
  "started_at": "<UTC timestamp ending in Z>",
  "finished_at": "<UTC timestamp ending in Z>"
}
```

`tools/real_run/run.sh` runs as root against the built, unswitched folder. It copies the live index into the private run area, where `ask.py` reads and counts its passage rows; `ask.py` also wraps the live Aura and Honcho read methods to count successful reads and rows. The optional graph-withheld mode is removed. After the run exits, `run.sh` writes one root-owned, mode-0600 record with `O_EXCL`; the private copy and full answers are then removed. Failed checks are recorded as `FAIL` and the switch refuses. A duplicate run for the same commit refuses rather than overwrite its record.

Root/admin can still create or alter records, switch a symlink without this command, or alter code/CI. The filesystem boundary keeps ordinary agent logins from writing the record folder; it is not a cryptographic attestation against root. The release and run scripts fail closed when the folder, manifest, run summary, or sources are missing or unreadable.
