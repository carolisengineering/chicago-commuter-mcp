#!/usr/bin/env bash
# Build the schedule and the container image on this Mac, then deploy it to
# Cloud Run. Run scripts/setup-gcp.sh once first.
#
# Usage (from any directory; the script changes to the repo root itself):
#   scripts/deploy.sh [--dry-run] [--allow-branch] [--accept-smaller]
#   PROJECT_ID=<another-id> scripts/deploy.sh
#
# Deploys come from a clean main that matches origin/main, so the Mac and the
# automated deploy agree on what is live. --allow-branch overrides that guard
# (the next automated deploy will replace this one) and labels the service
# "unreleased". --accept-smaller lets the schedule build accept a smaller schedule
# than the one in use.
#
# --dry-run prints whether the guard would pass, the commit label, the project,
# the predicted host, the image tag and the image reference, checks that .env
# yields a complete settings file, then stops before anything is built or pushed.
#
# After the deploy, all traffic goes to the new revision and the live service is
# asked for its tools (it must list 5).
#
# The feed key is never read here: Cloud Run takes it from Secret Manager. The
# settings file passed to gcloud holds feed URLs and the disclaimer, so it lives
# in a private temporary folder that is removed when the script exits, and
# nothing in this script prints it.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-chicago-commuter-mcp}"
SECRET="feed-api-key"
SA_EMAIL="commuter-mcp-server@${PROJECT_ID}.iam.gserviceaccount.com"

# Source the shared steps by a path that works however this script is called.
# shellcheck source=scripts/deploy-lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/deploy-lib.sh"

usage() {
  echo "usage: scripts/deploy.sh [--dry-run] [--allow-branch] [--accept-smaller]" >&2
  exit 2
}

die() {
  echo "error: $*" >&2
  exit 1
}

step() { echo; echo "== $*"; }

DRY_RUN=0
ALLOW_BRANCH=0
ACCEPT_SMALLER=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --allow-branch) ALLOW_BRANCH=1 ;;
    --accept-smaller) ACCEPT_SMALLER=1 ;;
    *) usage ;;
  esac
done

cd "$(dirname "$0")/.."

# --- Guard: deploy from a clean main that matches origin/main -------------------
step "Checking the branch"
git fetch origin main
GIT_STATUS="$(git status --porcelain)"  # its own line, so a git failure stops the script
GUARD_PASSES=1
if [[ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]]; then
  GUARD_PASSES=0
elif [[ -n "$GIT_STATUS" ]]; then
  GUARD_PASSES=0
elif [[ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]]; then
  GUARD_PASSES=0
fi

GUARD_MESSAGE="Deploy from a clean main that matches origin/main, or pass --allow-branch."
if [[ "$ALLOW_BRANCH" -eq 1 ]]; then
  COMMIT="unreleased"
  echo "Warning: the next automated deploy will replace this one."
  if [[ "$GUARD_PASSES" -eq 1 ]]; then echo "guard:    would pass"; else echo "guard:    would stop (overridden by --allow-branch)"; fi
elif [[ "$GUARD_PASSES" -eq 1 ]]; then
  COMMIT="$(git rev-parse HEAD)"
  echo "guard:    would pass"
elif [[ "$DRY_RUN" -eq 1 ]]; then
  COMMIT="$(git rev-parse HEAD)"
  echo "guard:    would stop: ${GUARD_MESSAGE}"
else
  die "$GUARD_MESSAGE"
fi
# Its own line, so a failure here stops the script instead of printing an empty label.
COMMIT_LABEL="$(uv run python scripts/deploy_steps.py commit-label --commit "$COMMIT")"
echo "commit label: ${COMMIT_LABEL}"

# Keep gcloud's own configuration untouched; target the project by environment.
export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
export CLOUDSDK_CORE_LOG_HTTP=false

# --- Project and predicted host -------------------------------------------------
step "Project ${PROJECT_ID}"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
[[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] || die "could not read the project number for ${PROJECT_ID}."
HOST="$(service_host "$PROJECT_NUMBER")"

# --- Tag ------------------------------------------------------------------------
TAG="$(image_tag)"
IMAGE="${REGISTRY_HOST}/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:${TAG}"

echo "project:  ${PROJECT_ID} (${PROJECT_NUMBER})"
echo "host:     ${HOST}"
echo "tag:      ${TAG}"
echo "image:    ${IMAGE}"

# --- Settings file, before anything is pushed -----------------------------------
# A bad .env must fail here: every push past the registry's 4-image limit
# evicts a rollback image.
step "Writing the settings file"
[[ -f .env ]] || die ".env not found in $(pwd). Is this script inside the repo's scripts/ directory?"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT
ENV_FILE="${WORK_DIR}/env.yaml"
uv run python scripts/cloud_run_env.py --env-file .env --allowed-hosts "$HOST" --out "$ENV_FILE"

if [[ "$DRY_RUN" -eq 1 ]]; then
  SETTING_COUNT="$(uv run python -c 'import json, sys; print(len(json.load(open(sys.argv[1], encoding="utf-8"))))' "$ENV_FILE")"
  echo "Settings file: ok (${SETTING_COUNT} settings)"
  echo
  echo "dry run: stopping before the schedule build."
  exit 0
fi

# --- Schedule database (must exist before the image build) ----------------------
step "Building the schedule database"
BUILD_ARGS=(--out data/schedule.db)
if [[ "$ACCEPT_SMALLER" -eq 1 ]]; then
  BUILD_ARGS+=(--accept-smaller)
fi
uv run python -m commuter_mcp.schedule.build "${BUILD_ARGS[@]}"
[[ -s data/schedule.db ]] || die "data/schedule.db is missing or empty after the build."

# --- Image ----------------------------------------------------------------------
step "Building and pushing the image (linux/amd64)"
LABELS="$(uv run python scripts/deploy_steps.py labels --schedule data/schedule.db --commit "$COMMIT")"
IMAGE="$(push_image "$PROJECT_ID" "$TAG")"

# --- Deploy ---------------------------------------------------------------------
step "Deploying ${SERVICE} to Cloud Run"
gcloud run deploy "$SERVICE" \
  --image "$IMAGE" \
  --region "$REGION" \
  --allow-unauthenticated \
  --min-instances 0 \
  --max-instances 2 \
  --memory 512Mi \
  --cpu 1 \
  --timeout 60 \
  --service-account "$SA_EMAIL" \
  --env-vars-file "$ENV_FILE" \
  --set-secrets "FEED_API_KEY=${SECRET}:latest" \
  --update-labels "$LABELS"

step "Sending all traffic to the new revision"
serve_all_traffic

# A request to the predicted host fails unless that host is served and listed in
# ALLOWED_HOSTS, so this also confirms the host is right.
step "Checking the live service"
check_live "$HOST"

echo
echo "Connector URL (use this one in claude.ai): https://${HOST}/mcp"
