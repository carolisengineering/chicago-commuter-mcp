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

# check_live HOST: ask the live service for its tools and expect exactly 5.
# Prints one line to stderr per kind of failure, and never prints the response body.
check_live() {
  local host="${1:?check_live needs a host}" body_file status count
  body_file="$(mktemp)" || return 1
  if ! status="$(curl -sS --max-time 30 -o "$body_file" -w '%{http_code}' \
    -X POST "https://${host}/mcp" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}')"; then
    rm -f "$body_file"
    echo "error: the request to https://${host}/mcp failed (no answer within 30 seconds, or a connection error)." >&2
    return 1
  fi
  if [[ "$status" != "200" ]]; then
    rm -f "$body_file"
    echo "error: https://${host}/mcp answered HTTP ${status}, expected 200." >&2
    return 1
  fi
  if ! count="$(uv run python scripts/deploy_steps.py count-tools <"$body_file" 2>/dev/null)"; then
    rm -f "$body_file"
    echo "error: could not read a tool list from the reply of https://${host}/mcp." >&2
    return 1
  fi
  rm -f "$body_file"
  if [[ "$count" != "5" ]]; then
    echo "error: https://${host}/mcp lists ${count} tools, expected 5." >&2
    return 1
  fi
  echo "Live check: https://${host}/mcp lists 5 tools."
}
