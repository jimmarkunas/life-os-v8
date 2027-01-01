#!/bin/bash
# Ask an unswitched gateway folder the agreed private questions, against a copy of the live index, AuraDB and Honcho. Run as root:
#   run.sh staged   # what lifeos-real-run.service does: the newest folder put into releases/, then the live one to compare; no caller names anyone
#   run.sh <release folder>   # one folder, as `staged` calls it; lock.py refuses it outside that unit
#   run.sh compare   # the folder that is live now, as `staged` calls it after that one: recorded, but no verdict
#   run.sh feature <ticket> <who wrote the set> <builder> [<builder> ...]   # the folder that is live now, by feature.py
# reader.py alone holds the logins, lets only reads through and counts them; the release has no network. lock.py judges and keeps PASS or FAIL and counts.
# The answers and the index copy are deleted on exit.
set -euo pipefail
umask 077
judge=lock.py; begin=prepare; code=$1; shift; here=$(dirname "$(realpath "$0")")
if [ "$code" = staged ]; then
  while true; do  # again after each run: a folder may have come meanwhile
    code=$(python3 -I "$here/lock.py" staged)
    [ -n "$code" ] || exit 0
    failed=
    /bin/bash "$here/run.sh" "$code" || failed=1
    # the live folder, with the same set and limits: lock.py records it for comparison only
    /bin/bash "$here/run.sh" compare || echo "the comparison run of the live folder did not end"
    [ -z "$failed" ] || exit 1
  done
fi
if [ "$code" = feature ]; then judge=feature.py; code=/opt/lifeos-buzz-mcp/current; fi
if [ "$code" = compare ]; then begin=compare; code=/opt/lifeos-buzz-mcp/current; fi
code=$(realpath "$code")
run=/run/d01-run
live=/var/lib/lifeos-buzz-mcp
allow='NEO4J_AURA_FREE_URI|NEO4J_AURA_FREE_USERNAME|NEO4J_AURA_FREE_PASSWORD|NOTION_READONLY_TOKEN|JIRA_BASE_URL|JIRA_EMAIL|JIRA_API_TOKEN|GOOGLE_READ_CLIENT_ID|GOOGLE_READ_CLIENT_SECRET|GOOGLE_READ_PERSONAL_DRIVE_REFRESH|GOOGLE_READ_BYTALOS_DRIVE_REFRESH|HONCHO_URL|HONCHO_MEMORY_TOKEN'

[ ! -e "$run" ] || { echo "refused: $run exists"; exit 1; }

clean() {
  systemctl stop d01-run.service d01-read.service 2>/dev/null || true
  systemctl stop d01-run-sweep.timer 2>/dev/null || true
  rm -rf "$run"
  if [ -e "$run" ]; then echo "COPY NOT DELETED: $run"; else echo "copy and answers deleted: $run is gone"; fi
}
trap clean EXIT
trap 'exit 130' INT TERM HUP
systemd-run --unit=d01-run-sweep --on-active=900 --collect --quiet /bin/rm -rf "$run"

install -d -m 0711 "$run"
install -d -m 0700 -o buzz-mcp -g buzz-mcp "$run/state" "$run/state/brain" "$run/out"
install -d -m 0700 "$run/seen"
install -d -m 0750 -g buzz-mcp "$run/line"
install -m 0644 "$here/ask.py" "$here/reader.py" "$run/"
grep -E "^($allow)=" /etc/lifeos-buzz-mcp/config.env > "$run/logins" || true
{ python3 -I "$here/reader.py" given; grep -E '^(BRAIN_SOURCES_PAGE|TZ)=' /etc/lifeos-buzz-mcp/config.env || true; } > "$run/env"
for file in brain/text.sqlite notion-search.db; do
  if [ "$file" = notion-search.db ] && [ ! -e "$live/$file" ]; then echo "no live $file: Notion sections will be named unread"; continue; fi
  python3 -I - "$live/$file" "$run/state/$file" <<'PY'
import sqlite3, sys
a = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
b = sqlite3.connect(sys.argv[2])
a.backup(b)
b.close()
PY
  chown buzz-mcp:buzz-mcp "$run/state/$file"
done

python3 -I "$here/$judge" "$begin" "$run" "$code" "$@"

credentials=()
while IFS= read -r line; do
  value=${line#*=}; name=${value%%:*}
  if [[ ${name^^} =~ ^($allow)$ ]]; then credentials+=(-p "$line"); echo "credential given: $name"; fi
done < <(cat /etc/systemd/system/lifeos-buzz-mcp.service /etc/systemd/system/lifeos-buzz-mcp.service.d/*.conf | grep -E '^LoadCredential(Encrypted)?=')
echo "settings given: $(cut -d= -f1 "$run/logins" | tr '\n' ' ')"

systemd-run --unit=d01-read --collect --quiet \
  -p EnvironmentFile="$run/logins" "${credentials[@]}" \
  -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p NoNewPrivileges=yes -p CapabilityBoundingSet= \
  -p InaccessiblePaths=/var/lib/lifeos-buzz-mcp -p ReadWritePaths="$run/line $run/seen" -p "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX" \
  -p MemoryMax=400M -p RuntimeMaxSec=660 \
  /usr/bin/python3 -I -B "$run/reader.py" "$run/line/read" "$run/seen/rows.json"
for _ in $(seq 50); do [ -S "$run/line/read" ] && break; sleep 0.2; done

systemd-run --unit=d01-run --pipe --wait --collect --quiet \
  -p User=buzz-mcp -p Group=buzz-mcp \
  -p EnvironmentFile="$run/env" -p EnvironmentFile=/etc/lifeos/timezone.env \
  -p LoadCredential=questions:"$run/asked.json" \
  -p BindReadOnlyPaths="$code":/run/d01-code -p WorkingDirectory=/run/d01-code \
  -E PYTHONPATH=/run/d01-code -E PYTHONDONTWRITEBYTECODE=1 -E STATE_DIRECTORY="$run/state" \
  -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p NoNewPrivileges=yes \
  -p CapabilityBoundingSet= -p InaccessiblePaths=/var/lib/lifeos-buzz-mcp -p ReadWritePaths="$run/state $run/out" \
  -p PrivateNetwork=yes -p RestrictAddressFamilies=AF_UNIX -p UMask=0077 \
  -p MemoryMax=800M -p CPUQuota=200% -p RuntimeMaxSec=600 \
  /bin/sh -c 'exec /usr/bin/python3 -s -B "$0" "$1" "$CREDENTIALS_DIRECTORY/questions" "$2"' "$run/ask.py" "$run/line/read" "$run/out/answers.json"
python3 -I "$here/$judge" record "$run" "$code"
