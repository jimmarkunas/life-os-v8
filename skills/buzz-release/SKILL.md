---
name: buzz-release
description: Puts a new version of the Buzz gateway live on Oracle, or puts the old one back. Use when a task says release, deploy or roll back Buzz.
---

# Release Buzz

Needs Jim's yes for this exact version, quoted on the ticket. Without it, stop. Needs a coding agent with Oracle login; any other assistant hands the task to one through Buzz.

1. Release only a commit on the branch `release/gateway-any-repo` of life-os-v7, never `main`: main holds code that refuses LOS8 tasks.
2. Note the version that is live now. It is the way back.
3. Follow `Reproducible release from one commit (current procedure)` in `docs/buzz-remote-mcp-deploy.md` of that commit. Go on only with 0 differences and a clean dry load.
4. After the restart wait five seconds. Unless the service is active and answers 401, put the old version back at once.
5. Run `sh tools/hermes_relist.sh --check`.
6. Buzz drops for a few seconds, so finish everything before you answer.

Report: version, differences, service state, version to go back to. Do not print credentials.
