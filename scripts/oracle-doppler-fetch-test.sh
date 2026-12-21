#!/usr/bin/env bash
set -euo pipefail
umask 077

readonly secrets_dir="$HOME/v8-acceptance/.secrets"
readonly token_file="$secrets_dir/doppler-test"
readonly output_file="$secrets_dir/doppler-test-secrets.json"

if [[ ! -r "$token_file" ]]; then
  printf '%s\n' 'token file is not readable' >&2
  exit 1
fi

token_mode=$(stat -c '%a' "$token_file")
if [[ "$token_mode" != 600 ]]; then
  printf '%s\n' 'token file mode is not 600' >&2
  exit 1
fi

token=$(<"$token_file")
if [[ -z "$token" ]]; then
  printf '%s\n' 'token file is empty' >&2
  exit 1
fi

temp_file=$(mktemp "$secrets_dir/.doppler-test-secrets.XXXXXX")
trap 'rm -f -- "$temp_file"; unset token' EXIT
chmod 600 "$temp_file"

http_status=000
if http_status=$(curl --silent \
  --config <(printf 'user = "%s:"\n' "$token") \
  --get 'https://api.doppler.com/v3/configs/config/secrets/download' \
  --data-urlencode 'project=life-os-v8' \
  --data-urlencode 'config=test' \
  --data-urlencode 'format=json' \
  --data-urlencode 'include_dynamic_secrets=false' \
  --output "$temp_file" \
  --write-out '%{http_code}' 2>/dev/null); then
  :
fi
unset token
printf 'http_status=%s\n' "$http_status"
if [[ "$http_status" != 200 ]]; then
  exit 1
fi

metadata=$(python3 - "$temp_file" <<'PY'
import json
import os
import sys

path = sys.argv[1]
with open(path, "rb") as response_file:
    document = json.load(response_file)
if isinstance(document, dict) and isinstance(document.get("secrets"), dict):
    secrets = document["secrets"]
elif isinstance(document, dict):
    secrets = document
else:
    raise SystemExit("response JSON shape is invalid")

if not all(isinstance(name, str) for name in secrets):
    raise SystemExit("secret names are invalid")
canary = secrets.get("V8_SYNTHETIC_CANARY")
matches = canary == "synthetic-" + "test"
canary_bytes = len(canary.encode("utf-8")) if isinstance(canary, str) else 0
value_bytes = ",".join(
    f"{name}:{len(value.encode('utf-8')) if isinstance(value, str) else 0}"
    for name, value in sorted(secrets.items())
)
print("keys=" + ",".join(sorted(secrets)))
print("value_bytes=" + value_bytes)
print("file_bytes=" + str(os.path.getsize(path)))
print("canary_bytes=" + str(canary_bytes))
print("canary_matches_expected=" + str(matches).lower())
PY
)

chmod 600 "$temp_file"
mv -f -- "$temp_file" "$output_file"
temp_file=''
trap - EXIT
printf '%s\n' "$metadata"
printf 'token_file_mode=%s\n' "$token_mode"
printf 'fetched_file_mode=%s\n' "$(stat -c '%a' "$output_file")"

[[ "$metadata" == *'canary_matches_expected=true'* ]]
