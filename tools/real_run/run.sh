#!/bin/bash
# Run an unswitched release folder against the live index copy, AuraDB and Honcho. Run as root:
#   run.sh <release folder> <questions.json>
# The proof record contains counts and numbered PASS/FAIL only. Full answers and the index copy are removed on exit.
set -euo pipefail
umask 077
code=$(realpath "$1"); questions=$(realpath "$2"); here=$(dirname "$(realpath "$0")")
run=/run/d01-run
live=/var/lib/lifeos-buzz-mcp
record_dir=/var/lib/lifeos-buzz-mcp/real-data-records
allow='NEO4J_AURA_FREE_URI|NEO4J_AURA_FREE_USERNAME|NEO4J_AURA_FREE_PASSWORD|NOTION_READONLY_TOKEN|JIRA_BASE_URL|JIRA_EMAIL|JIRA_API_TOKEN|GOOGLE_READ_CLIENT_ID|GOOGLE_READ_CLIENT_SECRET|GOOGLE_READ_PERSONAL_DRIVE_REFRESH|GOOGLE_READ_BYTALOS_DRIVE_REFRESH|GOOGLE_RW_PERSONAL_REFRESH|GOOGLE_RW_BYTALOS_REFRESH|HONCHO_URL|HONCHO_MEMORY_TOKEN|BRAIN_SOURCES_PAGE|TZ'

[ -d "$record_dir" ] || { echo "refused: real-data record directory is not provisioned"; exit 1; }
python3 -I - "$record_dir" <<'PY'
import os, stat, sys
p = os.stat(sys.argv[1], follow_symlinks=False)
if not stat.S_ISDIR(p.st_mode) or p.st_uid != 0 or p.st_mode & 0o077:
    raise SystemExit("refused: real-data record directory must be root-owned mode 0700 or stricter")
PY
python3 -I - "$questions" <<'PY'
import os, stat, sys
p = os.stat(sys.argv[1], follow_symlinks=False)
if not stat.S_ISREG(p.st_mode) or p.st_uid != 0 or p.st_mode & 0o022:
    raise SystemExit("refused: question file must be root-owned and not group/world writable")
PY

metadata="$code/.lifeos-release.json"
[ -f "$metadata" ] || { echo "refused: release manifest missing"; exit 1; }
commit=$(python3 -I - "$metadata" <<'PY'
import json, re, sys
d = json.load(open(sys.argv[1]))
if not re.fullmatch(r"[0-9a-f]{40}", str(d.get("commit", ""))):
    raise SystemExit("refused: release manifest invalid")
print(d["commit"])
PY
)
[ ! -e "$record_dir/$commit.json" ] || { echo "refused: a record already exists for this commit"; exit 1; }
[ ! -e "$run" ] || { echo "refused: $run exists"; exit 1; }
started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
started_by=${SUDO_USER:-$(id -un)}
started_by_sha256=$(python3 -I - "$started_by" <<'PY'
import hashlib, re, sys
canonical = re.sub(r"[^a-z0-9]", "", sys.argv[1].casefold())
if not canonical:
    raise SystemExit("refused: run identity unavailable")
print(hashlib.sha256(canonical.encode()).hexdigest())
PY
)

clean() {
  systemctl stop d01-run.service 2>/dev/null || true
  systemctl stop d01-run-sweep.timer 2>/dev/null || true
  rm -rf "$run"
  if [ -e "$run" ]; then echo "COPY NOT DELETED: $run"; else echo "copy and answers deleted: $run is gone"; fi
}
trap clean EXIT
trap 'exit 130' INT TERM HUP
systemd-run --unit=d01-run-sweep --on-active=900 --collect --quiet /bin/rm -rf "$run"

install -d -m 0711 "$run"
install -d -m 0700 -o buzz-mcp -g buzz-mcp "$run/state" "$run/state/brain" "$run/out"
install -m 0644 "$here/ask.py" "$run/ask.py"
grep -E "^($allow)=" /etc/lifeos-buzz-mcp/config.env > "$run/env" || true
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

credentials=()
while IFS= read -r line; do
  value=${line#*=}; name=${value%%:*}
  if [[ ${name^^} =~ ^($allow)$ ]]; then credentials+=(-p "$line"); echo "credential given: $name"; fi
done < <(cat /etc/systemd/system/lifeos-buzz-mcp.service /etc/systemd/system/lifeos-buzz-mcp.service.d/*.conf | grep -E '^LoadCredential(Encrypted)?=')
echo "settings given: $(cut -d= -f1 "$run/env" | tr '\n' ' ')"

run_status=0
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
  /usr/bin/python3 -s -B "$run/ask.py" "$run/out/answers.json" "$run/out/summary.json" || run_status=$?

if [ -f "$run/out/summary.json" ]; then
  finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  python3 -I - "$run/out/summary.json" "$metadata" "$record_dir" "$started_by_sha256" "$started_at" "$finished_at" "$run_status" <<'PY'
import json, os, re, stat, sys
summary_path, manifest_path, record_dir, starter, started, finished, status = sys.argv[1:]
status = int(status)
st = os.stat(record_dir, follow_symlinks=False)
if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o077:
    raise SystemExit("refused: real-data record directory changed")
summary, manifest = json.load(open(summary_path)), json.load(open(manifest_path))
if (set(summary) != {"commit", "folder_sha256", "source_reads", "questions"} or
        summary["commit"] != manifest.get("commit") or summary["folder_sha256"] != manifest.get("folder_sha256") or
        not re.fullmatch(r"[0-9a-f]{64}", starter)):
    raise SystemExit("refused: run summary does not match release folder")
questions = summary["questions"]
if status:
    questions = [{"number": q["number"], "result": "FAIL"} for q in questions]
record = {"schema": 2, "commit": summary["commit"], "folder_sha256": summary["folder_sha256"],
          "started_by_sha256": starter, "source_reads": summary["source_reads"], "questions": questions,
          "started_at": started, "finished_at": finished}
path = os.path.join(record_dir, record["commit"] + ".json")
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as out:
    json.dump(record, out, sort_keys=True, separators=(",", ":"))
    out.flush()
    os.fsync(out.fileno())
print(json.dumps({"record": "written", "questions": len(questions), "source_reads": record["source_reads"]}))
PY
else
  echo "real-data record not written: run summary missing"
  [ "$run_status" -eq 0 ] || exit "$run_status"
  exit 1
fi

exit "$run_status"
