---
name: buzz-release
description: Puts a new version of the Edge Gateway live on Oracle, or puts the old one back. Use when a task says release, deploy or roll back the Edge Gateway, the gateway or Buzz.
---

# Release the Edge Gateway

A routine release, and the refresh switch and Hermes restart that go with it, need no yes from Jim (Jim, Dec 31 2026) when the release meets "Gateway release" in section 5 of life-os-v7 `docs/life-os-development-policy.md`. Switch the refresh only to a reviewed main commit, with the way back posted and the first run checked. New credentials, permissions or grants still need his yes. Any other release needs his yes for this exact version, quoted on the ticket; without it, stop. Needs a coding agent with Oracle login; any other assistant hands the task to one through the Edge Gateway.

The gateway is released from life-os-v8 only (Jim, Dec 29 2026). life-os-v7 is frozen: never change it, not even a version line. What is still V7 code comes from `gateway/base.txt`, by commit and sha256.

1. Release the commit of life-os-v8 the ticket names, never simply the newest `main`. If the ticket names none, stop.
2. Note the version that is live now. It is the way back. If it holds work that your commit lacks, stop and ask that ticket's owner.
3. Build and check with `python3 gateway/release.py build <commit> <out.tgz>` and `verify <commit> <dir>` of life-os-v8. Building is allowed before proof; extract the folder named for the commit and run `tools/real_run/run.sh <release-dir> <questions.json>` on Oracle as root against the unswitched folder. The run writes a private, exact-folder record only after it ends. Switch and restart the gateway with `python3 gateway/release.py activate <release-dir> <current-link>` on Oracle; for the refresh, use the same checked switch with the refresh current link and `lifeos-graph-refresh.service`. The switch validates the manifest and record immediately before changing the link; it keeps the previous link for rollback. `brain <commit> <refresh release>` only prepares brain files and does not switch them. Go on only with 0 differences and a clean dry load.
4. After the restart wait five seconds. Unless the service is active and answers 401, put the old version back at once.
5. Run `sh tools/hermes_relist.sh --check`. Only if the release changed the list of tools, run it without `--check`: that restarts Hermes.
6. The Edge Gateway drops for a few seconds, so finish everything before you answer.

Report: version, differences, service state, version to go back to. Do not print credentials.
