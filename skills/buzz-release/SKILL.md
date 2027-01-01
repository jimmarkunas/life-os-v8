---
name: buzz-release
description: Puts a new version of the Edge Gateway live on Oracle, or puts the old one back. Use when a task says release, deploy or roll back the Edge Gateway, the gateway or Buzz.
---

# Release the Edge Gateway

A routine release, and the refresh switch and Hermes restart that go with it, need no yes from Jim (Jim, Dec 31 2026) when the release meets "Gateway release" in section 5 of life-os-v7 `docs/life-os-development-policy.md`. Switch the refresh only to a reviewed main commit, with the way back posted and the first run checked. New credentials, permissions or grants still need his yes. Any other release needs his yes for this exact version, quoted on the ticket; without it, stop. Needs a coding agent with Oracle login; any other assistant hands the task to one through the Edge Gateway.

The gateway is released from life-os-v8 only (Jim, Dec 29 2026). life-os-v7 is frozen: never change it, not even a version line. What is still V7 code comes from `gateway/base.txt`, by commit and sha256.

1. Release the commit of life-os-v8 the ticket names, never simply the newest `main`. If the ticket names none, stop.
2. Note the version that is live now. It is the way back. If it holds work that your commit lacks, stop and ask that ticket's owner.
3. Build and check with `python3 gateway/release.py build <commit> <out.tgz>` and `verify <commit> <dir>` of life-os-v8. Install as `Reproducible release from one commit (current procedure)` in the frozen life-os-v7 `docs/buzz-remote-mcp-deploy.md` says, with these two in place of `tools/buzz_release.py`; verify the folder before its first start, because Python then adds its own `__pycache__`; the release folder is named after the V8 commit. The four-hour refresh takes its brain with `python3 gateway/release.py brain <commit> <refresh release>`. Then run `chmod -R go-w <refresh release>`: the lock in step 4 refuses files that others than root can change. Go on only with 0 differences and a clean dry load.
   Unpack and check it in `/opt/lifeos-buzz-mcp/staging/<commit>`, then `mv` it to `releases/<commit>` in one step. That move makes the server run the real-data test by itself (`lifeos-real-run.service`); a folder that is already in `releases/` and verifies is not put there again.
   Everything in that V7 page from `CURRENT=` on (its timer, `ln`, restart and last ssh call) is replaced by step 4; a page index is not staged with a release.
4. Switch only with the real-data lock, on Oracle as root, never with `ln`: `lock.py switch gateway <release folder>`, and `lock.py switch refresh <release folder>` for the refresh. It arms the way back for ten minutes, switches, restarts, and puts the old version back when the new one is not active or does not answer 401. When the brain or a file it uses differs from the folder that runs, it refuses until the server's own run has passed on that folder in the last 24 hours. Nobody starts or names a run: `lock.py verdict <folder>` says PASS, FAIL or NONE, The server runs every folder staged since the live one that has no PASS of the last 24 hours, oldest first, at most twice in 24 hours each. It does so when a folder is moved in; `systemctl start lifeos-real-run.service` makes it look again, also for a PASS that has grown old. `lock.py check <folder that runs> <new folder> [refresh]` says beforehand what it will decide. To go back by hand: `lock.py back gateway|refresh <folder that runs>`. Run them from `/opt/lifeos-release-lock` on Oracle, the root-owned copy of `tools/real_run`: a copy that others can change refuses to work. Putting a new copy there needs Jim's yes. A refusal is never worked around: put its reason on the ticket.
5. Run `sh tools/hermes_relist.sh --check`. Only if the release changed the list of tools, run it without `--check`: that restarts Hermes. Then `lock.py confirm <release folder>`; without it the gateway goes back by itself.
6. The Edge Gateway drops for a few seconds, so finish everything before you answer.

Report: version, differences, service state, version to go back to. Do not print credentials.
