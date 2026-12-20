# Deploy steps shared by scripts/deploy.sh (a Mac) and scripts/ci-deploy.sh (GitHub).
# Source this file; never run it. The caller sets its own shell options
# (`set -euo pipefail`) and changes to the repo root first.

REGION="us-central1"
SERVICE="commuter-mcp"
REGISTRY_HOST="${REGION}-docker.pkg.dev"
REPO="commuter-mcp"
IMAGE_NAME="server"

# Print the image tag: short commit, "-dirty" if the tree has changes, then the UTC time.
image_tag() {
  local commit status dirty=""
  commit="$(git rev-parse --short HEAD)" || return 1
  status="$(git status --porcelain)" || return 1  # its own line, so a git failure is caught
  if [[ -n "$status" ]]; then
    dirty="-dirty"
  fi
  echo "${commit}${dirty}-$(date -u +%Y%m%d-%H%M)"
}

# push_image PROJECT_ID TAG: build for linux/amd64, push, and print the image reference.
# Everything else goes to stderr, so callers can capture the reference with $(...).
push_image() {
  local project_id="${1:?push_image needs a project id}" tag="${2:?push_image needs a tag}"
  local image="${REGISTRY_HOST}/${project_id}/${REPO}/${IMAGE_NAME}:${tag}"
  gcloud auth configure-docker "$REGISTRY_HOST" --quiet >&2 || return 1
  docker buildx build --platform linux/amd64 --provenance=false --push -t "$image" . >&2 || return 1
  echo "$image"
}

# Send all traffic to the newest revision.
serve_all_traffic() {
  gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-latest
}

# service_host PROJECT_NUMBER: the service's predicted host name.
service_host() {
  echo "${SERVICE}-${1:?service_host needs a project number}.${REGION}.run.app"
}

# post_mcp HOST JSON BODY_FILE: POST a JSON-RPC request to the service and leave the reply in BODY_FILE.
# Prints one line to stderr and returns 1 when curl fails or the status is not 200. Never prints the body.
post_mcp() {
  local host="$1" request="$2" body_file="$3" status code=0
  # curl's own error text is dropped so a failure stays one line; its exit code goes in the message.
  status="$(curl -sS --max-time 30 -o "$body_file" -w '%{http_code}' \
    -X POST "https://${host}/mcp" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d "$request" 2>/dev/null)" || code=$?
  if [[ "$code" -ne 0 ]]; then
    echo "error: the request to https://${host}/mcp failed (curl exit ${code}: no answer within 30 seconds, or a connection error)." >&2
    return 1
  fi
  if [[ "$status" != "200" ]]; then
    echo "error: https://${host}/mcp answered HTTP ${status}, expected 200." >&2
    return 1
  fi
}

# check_live HOST: ask the live service for its tools (expect exactly 5), then ask line_status about
# the first line and expect alerts. If the feed is unavailable, try once more after
# LIVE_FEED_RETRY_SECONDS seconds (60 when unset; must be a whole number).
# Prints one line to stderr per kind of failure, and never prints the response body.
check_live() {
  local host="${1:?check_live needs a host}" wait="${LIVE_FEED_RETRY_SECONDS-60}" body_file code=0
  if [[ ! "$wait" =~ ^[0-9]+$ ]]; then
    echo "error: LIVE_FEED_RETRY_SECONDS must be a whole number of seconds." >&2
    return 1
  fi
  body_file="$(mktemp)" || return 1
  _check_live_steps "$host" "$wait" "$body_file" || code=$?
  rm -f "$body_file"
  return "$code"
}

# _check_live_steps HOST WAIT BODY_FILE: the requests and checks of check_live. Returns 1 after
# printing one stderr line on failure. check_live owns BODY_FILE and removes it.
_check_live_steps() {
  local host="$1" wait="$2" body_file="$3" count line state try
  post_mcp "$host" '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' "$body_file" || return 1
  if ! count="$(uv run python scripts/deploy_steps.py count-tools <"$body_file" 2>/dev/null)"; then
    echo "error: could not read a tool list from the reply of https://${host}/mcp." >&2
    return 1
  fi
  if [[ "$count" != "5" ]]; then
    echo "error: https://${host}/mcp lists ${count} tools, expected 5." >&2
    return 1
  fi

  # An empty line name is not found, and the reply lists every line, so the first one is a real ID.
  post_mcp "$host" '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"line_status","arguments":{"line":""}}}' "$body_file" || return 1
  if ! line="$(uv run python scripts/deploy_steps.py first-line <"$body_file" 2>/dev/null)" ||
    [[ ! "$line" =~ ^[A-Za-z0-9._\ -]+$ ]]; then
    echo "error: could not read the line_status reply of https://${host}/mcp." >&2
    return 1
  fi

  for try in 1 2; do
    post_mcp "$host" "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"line_status\",\"arguments\":{\"line\":\"${line}\"}}}" "$body_file" || return 1
    if ! state="$(uv run python scripts/deploy_steps.py feed-state <"$body_file" 2>/dev/null)"; then
      echo "error: could not read the line_status reply of https://${host}/mcp." >&2
      return 1
    fi
    if [[ "$state" == "unavailable" && "$try" == 1 ]]; then
      echo "Live check: the alerts feed is unavailable; trying again in ${wait} seconds."
      sleep "$wait"
      continue
    fi
    break
  done
  case "$state" in
    ok) ;;
    unavailable)
      echo "error: the live service answered, but its alerts feed is unavailable (checked twice, ${wait} seconds apart)." >&2
      return 1
      ;;
    *)
      echo "error: https://${host}/mcp answered line_status with an error other than unavailable." >&2
      return 1
      ;;
  esac
  echo "Live check: https://${host}/mcp lists 5 tools, and the alerts feed answered."
}
