#!/usr/bin/env bash
# Build the schedule and the container image on this Mac, then deploy it to
# Cloud Run. Run scripts/setup-gcp.sh once first.
#
# Usage (from any directory; the script changes to the repo root itself):
#   scripts/deploy.sh [--dry-run]
#   PROJECT_ID=<another-id> scripts/deploy.sh
#
# --dry-run prints the project, the predicted host, the image tag and the image
# reference, checks that .env yields a complete settings file, then stops before
# anything is built or pushed.
#
# The feed key is never read here: Cloud Run takes it from Secret Manager. The
# settings file passed to gcloud holds feed URLs and the disclaimer, so it lives
# in a private temporary folder that is removed when the script exits, and
# nothing in this script prints it.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-chicago-commuter-mcp}"
REGION="us-central1"
SERVICE="commuter-mcp"
REPO="commuter-mcp"
IMAGE_NAME="server"
SECRET="feed-api-key"
SA_EMAIL="commuter-mcp-server@${PROJECT_ID}.iam.gserviceaccount.com"
REGISTRY_HOST="${REGION}-docker.pkg.dev"

usage() {
  echo "usage: scripts/deploy.sh [--dry-run]" >&2
  exit 2
}

die() {
  echo "error: $*" >&2
  exit 1
}

step() { echo; echo "== $*"; }

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *) usage ;;
  esac
done

cd "$(dirname "$0")/.."
[[ -f .env ]] || die ".env not found in $(pwd). Is this script inside the repo's scripts/ directory?"

# Keep gcloud's own configuration untouched; target the project by environment.
export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
export CLOUDSDK_CORE_LOG_HTTP=false

# --- 1. Project and predicted host --------------------------------------------
step "Project ${PROJECT_ID}"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
[[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] || die "could not read the project number for ${PROJECT_ID}."
HOST="${SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app"

# --- Tag: short commit, -dirty if the tree has changes, then the time ----------
COMMIT="$(git rev-parse --short HEAD)"
DIRTY=""
GIT_STATUS="$(git status --porcelain)"  # its own line, so a git failure stops the script
if [[ -n "$GIT_STATUS" ]]; then
  DIRTY="-dirty"
fi
TAG="${COMMIT}${DIRTY}-$(date -u +%Y%m%d-%H%M)"
IMAGE="${REGISTRY_HOST}/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:${TAG}"

echo "project:  ${PROJECT_ID} (${PROJECT_NUMBER})"
echo "host:     ${HOST}"
echo "tag:      ${TAG}"
echo "image:    ${IMAGE}"

# --- Settings file, before anything is pushed -----------------------------------
# A bad .env must fail here: every push past the registry's 2-image limit
# evicts a rollback image.
step "Writing the settings file"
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

# --- 2. Schedule database (must exist before the image build) ------------------
step "Building the schedule database"
uv run python -m commuter_mcp.schedule.build --out data/schedule.db
[[ -s data/schedule.db ]] || die "data/schedule.db is missing or empty after the build."

# --- 3. Image ------------------------------------------------------------------
step "Building the image (linux/amd64)"
docker build --platform linux/amd64 -t "$IMAGE" .

step "Pushing the image"
gcloud auth configure-docker "$REGISTRY_HOST" --quiet
docker push "$IMAGE"

# --- 4. Deploy -----------------------------------------------------------------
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
  --set-secrets "FEED_API_KEY=${SECRET}:latest"

# --- 5. Confirm the predicted host is one of the service's URLs ----------------
step "Checking the service URL"
# Only the URL fields are fetched, so the settings (feed URLs) stay out of the output.
SERVICE_JSON="$(gcloud run services describe "$SERVICE" --region "$REGION" \
  --format='json(status.url,metadata.annotations)')"
check_status=0
printf '%s' "$SERVICE_JSON" | uv run python -c '
import json, sys
host = sys.argv[1]
try:
    meta = json.load(sys.stdin)
    urls = set()
    if meta.get("status", {}).get("url"):
        urls.add(meta["status"]["url"])
    listed = (meta.get("metadata", {}).get("annotations") or {}).get("run.googleapis.com/urls")
    if listed:
        urls.update(json.loads(listed))
except (ValueError, AttributeError, TypeError):
    print("error: could not read the service\x27s URLs", file=sys.stderr)
    sys.exit(2)
sys.exit(0 if "https://" + host in urls else 1)
' "$HOST" || check_status=$?
if [[ "$check_status" -eq 2 ]]; then
  exit 1
elif [[ "$check_status" -ne 0 ]]; then
  die "the service does not answer at https://${HOST}, so ALLOWED_HOSTS is wrong and every request will be refused. Check the URLs with: gcloud run services describe ${SERVICE} --region ${REGION}"
fi

echo
echo "Connector URL (use this one in claude.ai): https://${HOST}/mcp"
