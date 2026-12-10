#!/bin/bash
set -euo pipefail

image=${1:?pass the built worker image}
db=${LAB_TEST_POSTGRES:?use an isolated PostgreSQL database}
name="ethlab-ci-${GITHUB_RUN_ID:-$$}"
port=18080
base="http://127.0.0.1:$port"
read_token=$(openssl rand -hex 24)
admin_token=$(openssl rand -hex 24)

trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run --detach --name "$name" --network host --cpus=1 --memory=640m \
  -e PORT="$port" -e DATABASE_URL="$db" \
  -e LAB_READ_TOKEN="$read_token" -e LAB_ADMIN_TOKEN="$admin_token" "$image" >/dev/null

fetch_state() {
  curl --silent --show-error --fail --max-time 3 \
    --retry 12 --retry-all-errors --retry-delay 2 \
    --header "Authorization: Bearer $read_token" "$base/v1/state"
}

first_boot=$(fetch_state | jq -er 'select(.mode == "paper") | .heartbeat.boot')
code=$(curl --silent --output /dev/null --write-out '%{http_code}' "$base/v1/state")
test "$code" = 401
curl --fail --silent --show-error --request POST \
  --header "Authorization: Bearer $admin_token" --header 'Content-Type: application/json' \
  --data '{"kill":true}' "$base/v1/control" | jq -e '.saved == true' >/dev/null
docker restart --time 20 "$name" >/dev/null

# The first HTTP response may still see the previous snapshot in PostgreSQL.
for attempt in {1..25}; do
  if fetch_state | jq -e --argjson old "$first_boot" \
      '.mode == "paper" and .kill == true and .heartbeat.boot > $old' >/dev/null; then
    echo "Fresh paper heartbeat and persisted emergency stop verified after container restart."
    exit 0
  fi
  sleep 2
done
echo "Worker restart verification failed" >&2
exit 1
