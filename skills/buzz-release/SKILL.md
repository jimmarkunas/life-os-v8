---
name: buzz-release
description: Puts a new version of the Edge Gateway live on Oracle, or puts the old one back. Use when a task says release, deploy or roll back the Edge Gateway, the gateway or Buzz.
---

# Release the Edge Gateway

A routine release needs no yes from Jim when it meets "Gateway release" in section 5 of life-os-v7 `docs/life-os-development-policy.md`. Any other release needs his yes for this exact version, quoted on the ticket; without it, stop. Needs a coding agent with Oracle login; any other assistant hands the task to one through the Edge Gateway.

1. Release the commit the ticket names, never simply the newest `main` of life-os-v7. If the ticket names none, stop.
2. Note the version that is live now. It is the way back. If it holds work that your commit lacks, stop and ask that ticket's owner.
3. Follow `Reproducible release from one commit (current procedure)` in `docs/buzz-remote-mcp-deploy.md` of that commit. Go on only with 0 differences and a clean dry load.
4. After the restart wait five seconds. Unless the service is active and answers 401, put the old version back at once.
5. Run `sh tools/hermes_relist.sh --check`. Only if the release changed the list of tools, run it without `--check`: that restarts Hermes, so Jim's yes must cover it.
6. The Edge Gateway drops for a few seconds, so finish everything before you answer.

Report: version, differences, service state, version to go back to. Do not print credentials.
