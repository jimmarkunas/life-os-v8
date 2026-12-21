#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${DOPPLER_TOKEN:-}" || $# -ne 1 ]]; then
  printf '%s\n' 'usage: DOPPLER_TOKEN must be set; provide expected config dev, test, or prod' >&2
  exit 2
fi

expected_config=$1
case "$expected_config" in
  dev|test|prod) ;;
  *) printf '%s\n' 'expected config must be dev, test, or prod' >&2; exit 2 ;;
esac

request_status_and_match() {
  local requested_config=$1
  local check_value=$2
  curl --silent --show-error --config <(printf 'user = "%s:"\n' "$DOPPLER_TOKEN") \
    --get 'https://api.doppler.com/v3/configs/config/secret' \
    --data-urlencode 'project=life-os-v8' \
    --data-urlencode "config=$requested_config" \
    --data-urlencode 'name=V8_SYNTHETIC_CANARY' \
    --output - --write-out '\n%{http_code}' 2>/dev/null |
    python3 -c '
import json
import sys

raw = sys.stdin.buffer.read()
body, separator, status_bytes = raw.rpartition(b"\n")
status = status_bytes.decode("ascii", "replace") if separator else "000"
if len(status) != 3 or not status.isdigit():
    status = "000"
if sys.argv[1] == "yes":
    matches = False
    if status == "200":
        try:
            payload = json.loads(body)
            value = payload.get("value")
            if isinstance(value, dict):
                value = value.get("computed", value.get("raw"))
            matches = value == "synthetic-" + sys.argv[2]
        except (ValueError, TypeError, AttributeError):
            matches = False
    print(status, "true" if matches else "false")
else:
    success = "unknown"
    messages = []
    if status in ("400", "403"):
        try:
            payload = json.loads(body)
            if isinstance(payload, dict):
                success = str(payload.get("success", "unknown")).lower()
                candidate = payload.get("messages", [])
                if isinstance(candidate, list):
                    messages = candidate
        except (ValueError, TypeError, AttributeError):
            pass
    print(status, success, json.dumps(messages, ensure_ascii=True, separators=(",", ":")))
    ' "$check_value" "$expected_config" || true
}

own_result=$(request_status_and_match "$expected_config" yes)
read -r own_status own_matches <<< "$own_result"
printf 'expected_config=%s\n' "$expected_config"
printf 'own_status=%s\n' "$own_status"
printf 'own_value_matches=%s\n' "$own_matches"

failed=0
[[ "$own_status" == 200 && "$own_matches" == true ]] || failed=1
# Pass only when every cross-config request is a 400/403 with JSON success=false.
for config in dev test prod; do
  [[ "$config" == "$expected_config" ]] && continue
  other_result=$(request_status_and_match "$config" no)
  read -r other_status other_success other_messages <<< "$other_result"
  printf 'other_config=%s status=%s success=%s\n' "$config" "$other_status" "$other_success"
  printf 'other_config=%s messages=%s\n' "$config" "$other_messages"
  [[ ( "$other_status" == 400 || "$other_status" == 403 ) && "$other_success" == false ]] || failed=1
done

exit "$failed"
