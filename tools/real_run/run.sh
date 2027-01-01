#!/bin/bash
# One run of an unswitched gateway release on a private copy of the real index. Needs Jim's yes. Run as root:
#   run.sh <release folder> <questions.json> [no-graph]
# no-graph: the graph login is withheld; a made-up address that answers nobody stands in, so the brain still starts.
# Nothing of the live service is changed. The copy and the answers are deleted on every exit, and read back as gone.
set -euo pipefail
umask 077
code=$(realpath "$1"); questions=$(realpath "$2"); here=$(dirname "$(realpath "$0")")
run=/run/d01-run
live=/var/lib/lifeos-buzz-mcp   # read only: the text index and the Notion sections file are copied
allow='NEO4J_AURA_FREE_URI|NEO4J_AURA_FREE_USERNAME|NEO4J_AURA_FREE_PASSWORD|NOTION_READONLY_TOKEN|JIRA_BASE_URL|JIRA_EMAIL|JIRA_API_TOKEN|GOOGLE_READ_CLIENT_ID|GOOGLE_READ_CLIENT_SECRET|GOOGLE_READ_PERSONAL_DRIVE_REFRESH|GOOGLE_READ_BYTALOS_DRIVE_REFRESH|GOOGLE_RW_PERSONAL_REFRESH|GOOGLE_RW_BYTALOS_REFRESH|HONCHO_URL|HONCHO_MEMORY_TOKEN|BRAIN_SOURCES_PAGE|TZ'

graph=${3:-}
case $graph in
  "") ;;
  no-graph) allow=${allow//NEO4J_AURA_FREE_URI|NEO4J_AURA_FREE_USERNAME|NEO4J_AURA_FREE_PASSWORD|/} ;;
  *) echo "refused: unknown third argument"; exit 1 ;;
esac

[ ! -e "$run" ] || { echo "refused: $run exists"; exit 1; }
clean() {
  systemctl stop d01-run.service 2>/dev/null || true
  systemctl stop d01-run-sweep.timer 2>/dev/null || true
  rm -rf "$run"
  if [ -e "$run" ]; then echo "COPY NOT DELETED: $run"; else echo "copy and answers deleted: $run is gone"; fi
}
trap clean EXIT
trap 'exit 130' INT TERM HUP
# if this script is killed outright, no trap runs: the sweep deletes the folder after the unit's own time limit
systemd-run --unit=d01-run-sweep --on-active=900 --collect --quiet /bin/rm -rf "$run"

install -d -m 0711 "$run"
install -d -m 0700 -o buzz-mcp -g buzz-mcp "$run/state" "$run/state/brain" "$run/out"
install -m 0644 "$here/ask.py" "$run/ask.py"
grep -E "^($allow)=" /etc/lifeos-buzz-mcp/config.env > "$run/env" || true
for file in brain/text.sqlite notion-search.db; do
  if [ "$file" = notion-search.db ] && [ ! -e "$live/$file" ]; then echo "no live $file: Notion sections will be named unread"; continue; fi
  python3 -I - "$live/$file" "$run/state/$file" <<'EOF'
import sqlite3, sys
a = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
b = sqlite3.connect(sys.argv[2])
a.backup(b)
b.close()
EOF
  chown buzz-mcp:buzz-mcp "$run/state/$file"
done
if [ "$graph" = no-graph ]; then
  printf '%s\n' NEO4J_AURA_FREE_URI=neo4j+s://withheld0.databases.neo4j.io NEO4J_AURA_FREE_USERNAME=withheld NEO4J_AURA_FREE_PASSWORD=withheld >>"$run/env"
  echo "graph login withheld"
fi

credentials=()
while IFS= read -r line; do
  value=${line#*=}; name=${value%%:*}
  if [[ ${name^^} =~ ^($allow)$ ]]; then credentials+=(-p "$line"); echo "credential given: $name"; fi
done < <(cat /etc/systemd/system/lifeos-buzz-mcp.service /etc/systemd/system/lifeos-buzz-mcp.service.d/*.conf | grep -E '^LoadCredential(Encrypted)?=')
echo "settings given: $(cut -d= -f1 "$run/env" | tr '\n' ' ')"

systemd-run --unit=d01-run --pipe --wait --collect --quiet \
  -p User=buzz-mcp -p Group=buzz-mcp \
  -p EnvironmentFile="$run/env" -p EnvironmentFile=/etc/lifeos/timezone.env "${credentials[@]}" \
  -p LoadCredential=questions:"$questions" \
  -p BindReadOnlyPaths="$code":/run/d01-code -p WorkingDirectory=/run/d01-code \
  -E PYTHONPATH=/run/d01-code -E PYTHONDONTWRITEBYTECODE=1 -E STATE_DIRECTORY="$run/state" \
  -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p NoNewPrivileges=yes \
  -p CapabilityBoundingSet= -p InaccessiblePaths=/var/lib/lifeos-buzz-mcp -p ReadWritePaths="$run/state $run/out" \
  -p SocketBindDeny=any -p "RestrictAddressFamilies=AF_INET AF_INET6" -p UMask=0077 \
  -p MemoryMax=800M -p CPUQuota=100% -p RuntimeMaxSec=600 \
  /usr/bin/python3 -s -B "$run/ask.py" "$run/out/answers.json"
