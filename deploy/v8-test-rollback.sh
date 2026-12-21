#!/usr/bin/env bash
# Roll the V8 smoke service back to the release saved in state/previous. Run ON the test host.
set -euo pipefail

APP="$HOME/v8-acceptance/app"
UNIT=lifeos-v8-test
PORT=18910

[ -s "$APP/state/previous" ] || { echo "no previous release recorded" >&2; exit 1; }
prev_target=$(cat "$APP/state/previous")
case "$prev_target" in
  releases/[0-9a-f]*) ;;
  *) echo "unexpected previous target: $prev_target" >&2; exit 1 ;;
esac
prev_sha=${prev_target#releases/}
[ -f "$APP/$prev_target/REVISION" ] || { echo "previous release missing: $prev_target" >&2; exit 1; }

cur_target=$(readlink "$APP/current" || true)
ln -sfn "$prev_target" "$APP/current"
[ -n "$cur_target" ] && printf '%s\n' "$cur_target" > "$APP/state/previous"
systemctl --user restart "$UNIT"

for _ in $(seq 1 15); do
  body=$(curl -s --max-time 2 "http://127.0.0.1:$PORT/health" || true)
  got=$(printf '%s' "$body" | python3 -c 'import sys,json
try:
    print(json.load(sys.stdin).get("sha",""))
except Exception:
    print("")' || true)
  if [ "$got" = "$prev_sha" ]; then
    echo "rolled back, healthy: $body"
    exit 0
  fi
  sleep 1
done
echo "rollback health check failed (expected $prev_sha, last body: ${body:-none})" >&2
exit 1
