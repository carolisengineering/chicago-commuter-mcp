#!/usr/bin/env bash
# Deploy from GitHub Actions. Environment: GITHUB_EVENT_NAME, GITHUB_SHA, ACCEPT_SMALLER,
# GCP_PROJECT_ID, GCP_PROJECT_NUMBER, SCHEDULE_ZIP_URL, SCHEDULE_PUBLISHED_URL.
# Updates only the image and labels; Cloud Run keeps the settings from the last scripts/deploy.sh.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# shellcheck source=scripts/deploy-lib.sh
source scripts/deploy-lib.sh

for name in GITHUB_EVENT_NAME GITHUB_SHA GCP_PROJECT_ID GCP_PROJECT_NUMBER SCHEDULE_ZIP_URL SCHEDULE_PUBLISHED_URL; do
  if [[ -z "${!name:-}" ]]; then
    echo "error: ${name} is not set." >&2
    exit 1
  fi
done

export CLOUDSDK_CORE_PROJECT="$GCP_PROJECT_ID"
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
export CLOUDSDK_CORE_LOG_HTTP=false

# Temporary files stay out of the checkout: a stray file would make the image tag "-dirty".
WORK_DIR="$(mktemp -d)"
CONTAINER=""
cleanup() {
  if [[ -n "$CONTAINER" ]]; then
    docker rm "$CONTAINER" >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

# 1. Read the service (the first deploy is done by hand with scripts/deploy.sh).
# describe, not list: the deploy account's role is on the service only.
# service.json holds the live settings, so it is never printed.
if ! gcloud run services describe "$SERVICE" --region "$REGION" --format=json \
    >"${WORK_DIR}/service.json" 2>"${WORK_DIR}/describe.err"; then
  cat "${WORK_DIR}/describe.err" >&2
  echo "Could not read the ${SERVICE} service. If it does not exist yet, run scripts/deploy.sh first, then rerun scripts/setup-gcp.sh." >&2
  exit 1
fi

# 2. A timer run deploys only when the schedule or the commit changed.
if [[ "$GITHUB_EVENT_NAME" == "schedule" ]]; then
  curl -fsSL --max-time 60 "$SCHEDULE_PUBLISHED_URL" >"${WORK_DIR}/published.txt"
  decision="$(uv run python scripts/deploy_steps.py decide \
    --published-file "${WORK_DIR}/published.txt" \
    --service-json "${WORK_DIR}/service.json" \
    --commit "$GITHUB_SHA")"
  if [[ "$decision" == "skip" ]]; then
    echo "Schedule and commit unchanged; nothing to deploy."
    check_live "$(service_host "$GCP_PROJECT_NUMBER")"
    exit 0
  fi
fi

# 3. The previous schedule's counts, for the sharp-drop check. They come from the service's labels:
# pulling the live image to a GitHub runner is internet transfer from the registry, which is billed.
# Only when the labels are missing does the run read the schedule from the live image instead.
mkdir -p data
BUILD_ARGS=(--out data/schedule.db)
COUNTS="$(uv run python scripts/deploy_steps.py previous-counts --service-json "${WORK_DIR}/service.json")"
if [[ -n "$COUNTS" ]]; then
  read -r PREVIOUS_STATIONS PREVIOUS_DEPARTURES <<<"$COUNTS"
  BUILD_ARGS+=(--previous-stations "$PREVIOUS_STATIONS" --previous-departures "$PREVIOUS_DEPARTURES")
else
  echo "The service has no schedule-count labels; reading the previous schedule from the live image."
  LIVE_IMAGE="$(uv run python -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["spec"]["template"]["spec"]["containers"][0]["image"])' "${WORK_DIR}/service.json")"
  if ! docker pull "$LIVE_IMAGE" >&2; then
    echo "could not pull the live image (deleted from the registry?); see the error above. If it is gone, run scripts/deploy.sh" >&2
    exit 1
  fi
  CONTAINER="$(docker create "$LIVE_IMAGE")"
  docker cp "${CONTAINER}:/app/data/schedule.db" data/schedule.db
  docker rm "$CONTAINER" >/dev/null
  CONTAINER=""
fi

# 4. Build the new schedule.
if [[ "$GITHUB_EVENT_NAME" == "workflow_dispatch" && "${ACCEPT_SMALLER:-}" == "true" ]]; then
  BUILD_ARGS+=(--accept-smaller)
fi
uv run python -m commuter_mcp.schedule.build "${BUILD_ARGS[@]}"

# 5. Push and deploy. Labels come first so a labels failure pushes no image.
LABELS="$(uv run python scripts/deploy_steps.py labels --schedule data/schedule.db --commit "$GITHUB_SHA")"
TAG="$(image_tag)"
IMAGE="$(push_image "$GCP_PROJECT_ID" "$TAG")"
gcloud run deploy "$SERVICE" --image "$IMAGE" --region "$REGION" --update-labels "$LABELS"
serve_all_traffic
check_live "$(service_host "$GCP_PROJECT_NUMBER")"
