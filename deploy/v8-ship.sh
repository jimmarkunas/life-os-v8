#!/usr/bin/env bash
# One-step deploy or rollback of the V8 test target. Run from the Mac checkout.
#   deploy/v8-ship.sh [<40-hex-sha>]   deploy origin/main, or a commit that is on origin/main
#   deploy/v8-ship.sh --rollback       return to the previous release
# Rollback targets only the release the host recorded as previous, which must be on origin/main.
# It runs the existing v8-test-deploy.sh / v8-test-rollback.sh on the test host over ssh, so nothing is copied or pasted.
# Host alias: V8_TEST_HOST in the environment, or a V8_TEST_HOST=<alias> line in the untracked .v8/ship.env.
# Sandboxed agents (no direct ssh): when HTTPS_PROXY is set, ssh goes through it with
#   -o "ProxyCommand=nc -X connect -x <host:port> %h %p"
# where <host:port> is HTTPS_PROXY without scheme, user part and path; anything else is refused (exit 2).
# With HTTPS_PROXY empty, plain ssh is used, as from a normal terminal. Strict host key checking and BatchMode stay on.
# Last line: live_sha=<sha read back from /health> PASS|FAIL. Exit 0 on PASS, 1 on FAIL, 2 when refused before touching the host.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
PORT=18910

refuse() { echo "refused: $*" >&2; exit 2; }

# Host alias from local untracked config only
HOST="${V8_TEST_HOST:-}"
if [ -z "$HOST" ] && [ -f "$ROOT/.v8/ship.env" ]; then
  HOST=$(grep -E '^V8_TEST_HOST=' "$ROOT/.v8/ship.env" | tail -1 | cut -d= -f2- || true)
fi
[[ "$HOST" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || refuse "set V8_TEST_HOST (an ssh host alias) in the environment or in .v8/ship.env"

SSH_OPTS=(-o BatchMode=yes -o StrictHostKeyChecking=yes)
if [ -n "${HTTPS_PROXY:-}" ]; then
  p=${HTTPS_PROXY#*://}; p=${p#*@}; p=${p%%/*}
  [[ "$p" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*:[0-9]{1,5}$ ]] || refuse "HTTPS_PROXY is not host:port after removing scheme, user part and path"
  SSH_OPTS+=(-o "ProxyCommand=nc -X connect -x $p %h %p")
fi
remote() { ssh "${SSH_OPTS[@]}" -- "$HOST" "$@"; }
live_sha() {  # sha from /health, only when the answer is HTTP 200 with a JSON body
  remote "curl -s --max-time 5 -w '\n%{http_code}' http://127.0.0.1:$PORT/health" | python3 -c 'import sys,json
raw = sys.stdin.read()
body, _, code = raw.rpartition("\n")
try:
    print(json.loads(body).get("sha", "") if code.strip() == "200" else "")
except Exception:
    print("")' || true
}
finish() {  # finish <expected-sha>
  local live; live=$(live_sha)
  if [ -n "$live" ] && [ "$live" = "$1" ]; then echo "live_sha=$live PASS"; exit 0; fi
  echo "live_sha=${live:-unknown} FAIL"; exit 1
}

git fetch --quiet origin main || refuse "cannot fetch origin/main"

if [ "${1:-}" = "--rollback" ]; then
  [ $# -eq 1 ] || refuse "usage: $0 [<sha>] | --rollback"
  prev=$(remote 'cat "$HOME/v8-acceptance/app/state/previous"' || true)
  expected=${prev#releases/}
  [[ "$expected" =~ ^[0-9a-f]{40}$ ]] || refuse "no previous release is recorded on the test host"
  # a rollback only returns to a release that was itself deployed from origin/main
  git cat-file -e "$expected^{commit}" 2>/dev/null && git merge-base --is-ancestor "$expected" origin/main \
    || refuse "previous release $expected is not a commit on origin/main"
  if git show origin/main:deploy/v8-test-rollback.sh | remote "bash -s"; then :; else
    echo "rollback script failed" >&2; echo "live_sha=$(live_sha) FAIL"; exit 1
  fi
  finish "$expected"
fi

[ $# -le 1 ] || refuse "usage: $0 [<sha>] | --rollback"
if [ $# -eq 1 ]; then SHA="$1"; else SHA=$(git rev-parse origin/main); fi
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || refuse "need a full 40-hex commit sha"
git cat-file -e "$SHA^{commit}" 2>/dev/null || refuse "commit $SHA is not known locally"
git merge-base --is-ancestor "$SHA" origin/main || refuse "commit $SHA is not on origin/main"

runs=$(gh run list --branch main --commit "$SHA" --json status,conclusion --limit 20 2>/dev/null || true)
printf '%s' "$runs" | python3 -c 'import sys,json
try:
    runs = json.load(sys.stdin)
except Exception:
    sys.exit(1)
ok = bool(runs) and all(r.get("status") == "completed" and r.get("conclusion") == "success" for r in runs)
sys.exit(0 if ok else 1)' || refuse "main CI is not green for $SHA"

if git show "$SHA:deploy/v8-test-deploy.sh" | remote "bash -s -- $SHA"; then :; else
  echo "deploy script failed" >&2; echo "live_sha=$(live_sha) FAIL"; exit 1
fi
finish "$SHA"
