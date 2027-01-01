#!/usr/bin/env bash
# The real-data lock and the two units that start its runs. Run ON the host as root, after the review and Jim's yes. No login, key or grant.
#   install <40-hex-sha>   fetch tools/real_run and the units at that commit; the lock before it is kept
#   back                   stop the units, remove them and put the lock before it back
set -euo pipefail
LOCK=/opt/lifeos-release-lock
UNITS=/etc/systemd/system
RAW=https://raw.githubusercontent.com/jimmarkunas/life-os-v8
die() { echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"

case "${1:-}" in
  install)
    sha="${2:-}"; [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "need a 40-hex commit"
    [ ! -e /run/d01-run ] || die "a run is going on"
    rm -rf "$LOCK.new"
    install -d -m 755 "$LOCK.new" /opt/lifeos-buzz-mcp/staging
    for f in lock.py run.sh ask.py reader.py feature.py; do curl -fsSL "$RAW/$sha/tools/real_run/$f" -o "$LOCK.new/$f"; chmod 644 "$LOCK.new/$f"; done
    for f in lifeos-real-run.path lifeos-real-run.service; do curl -fsSL "$RAW/$sha/deploy/$f" -o "$LOCK.new/$f"; chmod 644 "$LOCK.new/$f"; done
    rm -rf "$LOCK.before"
    [ ! -e "$LOCK" ] || mv "$LOCK" "$LOCK.before"
    mv "$LOCK.new" "$LOCK"
    install -m 644 "$LOCK/lifeos-real-run.path" "$LOCK/lifeos-real-run.service" "$UNITS/"
    systemctl daemon-reload
    systemctl enable --now lifeos-real-run.path
    echo "installed $sha" ;;
  back)
    [ -d "$LOCK.before" ] || die "no lock from before"
    systemctl disable --now lifeos-real-run.path
    systemctl stop lifeos-real-run.service
    rm -f "$UNITS/lifeos-real-run.path" "$UNITS/lifeos-real-run.service"
    systemctl daemon-reload
    rm -rf "$LOCK"
    mv "$LOCK.before" "$LOCK"
    echo "the lock before it is back" ;;
  *) die "usage: install SHA | back" ;;
esac
