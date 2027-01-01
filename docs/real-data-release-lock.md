# Real-data release record

`gateway/release.py build`, `brain`, and `activate` refuse a commit that changes `brain/`, `gateway/files/`, `gateway/packages.txt`, or `gateway/base.txt` unless `/var/lib/lifeos-buzz-mcp/real-data-records/<full-commit>.json` is present and valid. A commit that changes only `gateway/*.grants.json` is outside that set. `activate` permits a target that is an ancestor of the active release as rollback.

The version 1 JSON object has exactly these fields and no others:

```json
{
  "schema": 1,
  "commit": "<40 lowercase hex characters>",
  "runner_sha256": "<SHA-256 of the runner's canonical account id>",
  "source_reads": {"index": "READ", "graph": "READ", "memories": "READ"},
  "questions": [{"number": 1, "result": "PASS"}],
  "finished_at": "<UTC timestamp ending in Z>"
}
```

Question numbers are positive, contiguous, and in order. Every result must be `PASS`; a failed, omitted or unreadable question is not recorded as a pass. The record contains no question text, source text, names or private data. `runner_sha256` is the SHA-256 of the runner's canonical account id and must differ from the SHA-256 of the commit author's email. The runner must write it from its own completed run, only after it has read the real index, graph and memories. The record directory and file must be root-owned, regular, and not group or world writable. Missing, malformed, wrong-commit, failed or unreadable records refuse the release. There is no skip switch.

No trusted real-data runner or record writer exists yet. Therefore the defined contract is currently fail-closed: no record can honestly be produced by the system today, and code-changing builds and activations remain blocked. A future runner must write this exact record after its real reads; manually creating JSON does not establish that the run happened. The present directory ownership check is a filesystem boundary, not cryptographic attestation. Root on Oracle can edit the record or switch the symlink by hand, and an administrator can alter this code or CI. Those remain explicit ways around the normal tool path.

The same release module contains the guard calls for every normal build, refresh and activation entry point. CI runs focused tests for the record contract, rollback direction, grant-only exception and guard presence in each entry point.
