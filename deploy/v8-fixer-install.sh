#!/usr/bin/env bash
# The nightly Notion cleanup on the server. Run ON the host as root, after Jim's yes. It adds one drop-in to the existing
# scan unit: no new unit, timer or key.
#   install <40-hex-sha>          fetch fixer.py and the drop-in at that commit; runs as a preview
#   config IDS.json REPORT_ID     write the system pages (the LIFEOS_NOTION_IDS JSON, {name: id}) and the report page
#                                 into the scan's policy file
#   on | off                      changes on, or back to preview from the next run (off is the stop switch)
#   restore FILE_NAME             put one page back from a saved copy in ~ubuntu/.local/state/lifeos-notion-fixer/saved
#   uninstall                     remove the drop-in; saved copies and state stay
set -euo pipefail
OPT=/opt/lifeos-notion-fixer
ETC=/etc/lifeos-notion-grooming
DROP=/etc/systemd/system/lifeos-notion-grooming.service.d
RAW=https://raw.githubusercontent.com/jimmarkunas/life-os-v8
die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"
USER_HOME=$(getent passwd ubuntu | cut -d: -f6)
STATE="$USER_HOME/.local/state/lifeos-notion-fixer"

case "${1:-}" in
  install)
    sha="${2:-}"; [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "need a 40-hex commit"
    rel="$OPT/releases/$sha"
    install -d -m 755 "$rel"
    curl -fsSL "$RAW/$sha/notion/fixer.py" -o "$rel/fixer.py"
    curl -fsSL "$RAW/$sha/deploy/notion-fixer.conf" -o "$rel/notion-fixer.conf"
    chmod 644 "$rel/fixer.py" "$rel/notion-fixer.conf"
    runuser -u ubuntu -- mkdir -p -m 700 "$STATE/saved"
    ln -sfn "releases/$sha" "$OPT/current"
    install -d -m 755 "$DROP"
    install -m 644 "$rel/notion-fixer.conf" "$DROP/notion-fixer.conf"
    systemctl daemon-reload
    echo "installed $sha" ;;
  config)
    python3 -I - "$ETC/policy.json" "${2:?IDS.json}" "${3:?REPORT_ID}" <<'PY'
import json, re, sys
policy_file, ids_file, report = sys.argv[1:]
hex32 = lambda v: re.fullmatch("[0-9a-f]{32}", str(v).replace("-", "").lower())
listed = {v: k for k, v in json.load(open(ids_file)).items() if hex32(v)}
if not listed or not hex32(report):
    sys.exit("STOP: no page ids in the file, or the report id is not a page id; nothing written")
policy = json.load(open(policy_file))
policy["system"], policy["report_page"] = listed, report
text = json.dumps(policy, indent=1)
with open(policy_file, "w") as out:  # in place: owner and mode stay
    out.write(text)
print("system pages:", len(listed))
PY
    ;;
  on) echo "NOTION_FIXER_SWITCH=on" > "$ETC/fixer.env"; chmod 644 "$ETC/fixer.env"; echo "changes on from the next run" ;;
  off) rm -f "$ETC/fixer.env"; echo "preview only from the next run" ;;
  restore)
    name="${2:?FILE_NAME}"; case "$name" in */*) die "a file name, not a path" ;; esac
    runuser -u ubuntu -- env HOME="$USER_HOME" python3 -I "$OPT/current/fixer.py" --restore "$STATE/saved/$name" \
      --state "$STATE/state.json" --vault "$USER_HOME/.config/bws/openclaw.env" ;;
  uninstall) rm -f "$DROP/notion-fixer.conf" "$ETC/fixer.env"; systemctl daemon-reload; echo "removed" ;;
  *) die "usage: install SHA | config IDS.json REPORT_ID | on | off | restore FILE_NAME | uninstall" ;;
esac
