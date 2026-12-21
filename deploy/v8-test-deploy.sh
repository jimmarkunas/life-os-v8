#!/usr/bin/env bash
# Deploy one revision of the V8 smoke service. Run ON the test host as the unprivileged user.
# Usage: v8-test-deploy.sh <40-hex-sha>
set -euo pipefail

SHA="${1:-}"
if ! [[ "$SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: $0 <40-hex-sha>" >&2
  exit 2
fi

REPO_URL="https://github.com/jimmarkunas/life-os-v8.git"
ROOT="$HOME/v8-acceptance"
APP="$ROOT/app"
DATA="$ROOT/data"
UNIT=lifeos-v8-test
PORT=18910
UNIT_DIR="$HOME/.config/systemd/user"

fail() { echo "preflight/deploy failed: $*" >&2; exit 1; }

# Preflight (fail fast)
avail_bytes=$(df --output=avail -B1 / | tail -1 | tr -d ' ')
[ "$avail_bytes" -ge $((2 * 1024 * 1024 * 1024)) ] || fail "free disk on / below 2 GB ($avail_bytes bytes)"
mkdir -p "$DATA"
data_kb=$(du -sk "$DATA" | cut -f1)
[ "$data_kb" -lt $((1024 * 1024)) ] || fail "data dir is 1 GB or more (${data_kb} KB)"
if [ -n "$(ss -tlnH "sport = :$PORT")" ]; then
  systemctl --user is-active --quiet "$UNIT" || fail "port $PORT is in use by something other than $UNIT"
fi
backup_result=$(systemctl show lifeos-offsite-backup.service -p Result --value 2>/dev/null || true)
[ "$backup_result" = "success" ] || fail "last lifeos-offsite-backup.service Result is '$backup_result', not success"
echo "preflight ok: avail_bytes=$avail_bytes data_kb=$data_kb backup=$backup_result"

# Fetch the revision
mkdir -p "$APP/releases" "$APP/state"
if [ -d "$APP/repo/.git" ]; then
  git -C "$APP/repo" fetch --quiet origin
else
  git clone --quiet "$REPO_URL" "$APP/repo"
fi
git -C "$APP/repo" cat-file -e "$SHA^{commit}" || fail "revision $SHA not found in repo"

REL="$APP/releases/$SHA"
if [ ! -f "$REL/REVISION" ]; then
  rm -rf "$REL.tmp"
  mkdir -p "$REL.tmp"
  git -C "$APP/repo" archive --format=tar "$SHA" | tar -x -C "$REL.tmp"
  printf '%s\n' "$SHA" > "$REL.tmp/REVISION"
  rm -rf "$REL"
  mv "$REL.tmp" "$REL"
fi

# Switch current, remembering the old target
if [ -L "$APP/current" ]; then
  old_target=$(readlink "$APP/current")
  if [ "$old_target" != "releases/$SHA" ]; then
    printf '%s\n' "$old_target" > "$APP/state/previous"
  fi
fi
ln -sfn "releases/$SHA" "$APP/current"

# Install the unit if changed
mkdir -p "$UNIT_DIR"
if ! cmp -s "$REL/deploy/$UNIT.service" "$UNIT_DIR/$UNIT.service"; then
  cp "$REL/deploy/$UNIT.service" "$UNIT_DIR/$UNIT.service"
fi
systemctl --user daemon-reload
systemctl --user restart "$UNIT"

# Verify health
for _ in $(seq 1 15); do
  body=$(curl -s --max-time 2 "http://127.0.0.1:$PORT/health" || true)
  got=$(printf '%s' "$body" | python3 -c 'import sys,json
try:
    print(json.load(sys.stdin).get("sha",""))
except Exception:
    print("")' || true)
  if [ "$got" = "$SHA" ]; then
    echo "healthy: $body"
    exit 0
  fi
  sleep 1
done
echo "health check failed for $SHA (last body: ${body:-none})" >&2
exit 1
