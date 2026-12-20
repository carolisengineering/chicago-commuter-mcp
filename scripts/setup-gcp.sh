#!/usr/bin/env bash
# One-time Google Cloud setup for the commuter MCP server.
#
# Creates (or confirms) the project, billing link, APIs, Artifact Registry
# repository, its cleanup policy (keep the 4 newest images), the server service
# account, the secret, that account's access to the secret only, the secret's
# value, and a monthly budget.
#
# It also sets up GitHub Actions deploys with no stored key: a Workload Identity
# pool "github" and OIDC provider "github-main" that accept only this repo's
# main branch, and a deploy service account "commuter-mcp-deploy" with four
# resource-level roles (registry writer, Cloud Run developer on the service,
# service account user on the server account, and the sign-in binding). No
# project-wide role, and no access to the secret. At the end it prints the
# repository variables to set in GitHub (none is a credential).
#
# Safe to rerun: every step checks whether its resource exists first and
# reports "created" or "already present".
#
# Usage (from any directory; the script changes to the repo root itself):
#   scripts/setup-gcp.sh [--rotate-key]
#   PROJECT_ID=<another-id> scripts/setup-gcp.sh
#
# The feed key is read from .env and piped straight into Secret Manager. It is
# never stored in a variable, printed, or placed on a command line.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-chicago-commuter-mcp}"
REGION="us-central1"
REPO="commuter-mcp"
SECRET="feed-api-key"
SA_NAME="commuter-mcp-server"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
BILLING_NAME="carol"
BUDGET_NAME="commuter-mcp ${PROJECT_ID}"
BUDGET_AMOUNT="1USD"
APIS=(
  run.googleapis.com
  iam.googleapis.com
  artifactregistry.googleapis.com
  secretmanager.googleapis.com
  billingbudgets.googleapis.com
  iamcredentials.googleapis.com
  sts.googleapis.com
)
GITHUB_REPO="carolisengineering/chicago-commuter-mcp"
WIF_POOL="github"
WIF_PROVIDER_ID="github-main"
DEPLOY_SA_NAME="commuter-mcp-deploy"
DEPLOY_SA_EMAIL="${DEPLOY_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
SERVICE="commuter-mcp"

usage() {
  echo "usage: scripts/setup-gcp.sh [--rotate-key]" >&2
  exit 2
}

ROTATE_KEY=0
for arg in "$@"; do
  case "$arg" in
    --rotate-key) ROTATE_KEY=1 ;;
    *) usage ;;
  esac
done

# retry <description> <command...>: up to 6 tries, 10 s apart, for commands that
# can fail briefly while a new resource propagates. Never used on key commands.
retry() {
  local what="$1" attempt=1
  shift
  until "$@"; do
    if [[ "$attempt" -ge 6 ]]; then
      die "${what} failed after ${attempt} tries."
    fi
    echo "${what} failed (try ${attempt} of 6); retrying in 10 s..." >&2
    attempt=$((attempt + 1))
    sleep 10
  done
}

die() {
  echo "error: $*" >&2
  exit 1
}

step() { echo; echo "== $*"; }

cd "$(dirname "$0")/.."
[[ -f .env ]] || die ".env not found in $(pwd). Is this script inside the repo's scripts/ directory?"

# Keep gcloud's own configuration untouched; target the project by environment.
export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"
# Never prompt (a hidden "enable API?" prompt would look like a hang), and never
# log HTTP bodies (the key upload would appear in them).
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
export CLOUDSDK_CORE_LOG_HTTP=false

# --- Billing account ---------------------------------------------------------
step "Billing account"
matches="$(gcloud billing accounts list \
  --filter="displayName=${BILLING_NAME} AND open=true" \
  --format='value(name)')"
match_count="$(printf '%s' "$matches" | grep -c . || true)"
if [[ "$match_count" -ne 1 ]]; then
  die "expected exactly one open billing account named \"${BILLING_NAME}\", found ${match_count}."
fi
BILLING_ACCOUNT="${matches#billingAccounts/}"
echo "using billing account \"${BILLING_NAME}\" (${BILLING_ACCOUNT})"

# --- Project -----------------------------------------------------------------
step "Project ${PROJECT_ID}"
project_state="$(gcloud projects describe "$PROJECT_ID" \
  --format='value(lifecycleState)' 2>/dev/null || true)"
if [[ "$project_state" == "ACTIVE" ]]; then
  echo "already present"
elif [[ -n "$project_state" ]]; then
  die "project ${PROJECT_ID} exists but its state is ${project_state}, not ACTIVE."
else
  if ! gcloud projects create "$PROJECT_ID" --name="$PROJECT_ID"; then
    die "could not create project ${PROJECT_ID}. Project IDs are global, so it may be taken. Rerun with PROJECT_ID=<another id>."
  fi
  echo "created"
fi

# --- Billing link ------------------------------------------------------------
step "Billing link"
billing_enabled="$(gcloud billing projects describe "$PROJECT_ID" \
  --format='value(billingEnabled)')"
if [[ "$billing_enabled" == "True" ]]; then
  echo "already present"
else
  gcloud billing projects link "$PROJECT_ID" --billing-account="$BILLING_ACCOUNT"
  echo "created"
fi

# --- APIs --------------------------------------------------------------------
step "APIs"
for api in "${APIS[@]}"; do
  if [[ -n "$(gcloud services list --enabled --project="$PROJECT_ID" \
        --filter="config.name=${api}" --format='value(config.name)')" ]]; then
    echo "${api}: already present"
  else
    retry "enabling ${api}" gcloud services enable "$api" --project="$PROJECT_ID"
    echo "${api}: created"
  fi
done

# --- Artifact Registry -------------------------------------------------------
step "Artifact Registry ${REPO} (${REGION})"
if gcloud artifacts repositories describe "$REPO" \
    --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "already present"
else
  gcloud artifacts repositories create "$REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Commuter MCP server images" \
    --project="$PROJECT_ID"
  echo "created"
fi

# --- Cleanup policy ----------------------------------------------------------
# Keep the 4 newest image versions (the last 3 revisions stay available for
# rollback) and delete the rest. Keep rules win over Delete rules. Setting the
# same policy again is harmless, so it is applied on every run.
step "Cleanup policy (keep 4 newest images)"
policy_file="$(mktemp)"
prev_exit_trap="$(trap -p EXIT | sed -e "s/^trap -- '//" -e "s/' EXIT\$//")"
# shellcheck disable=SC2064
trap "rm -f '${policy_file}'; ${prev_exit_trap}" EXIT
cat > "$policy_file" <<'JSON'
[
  {
    "name": "delete-all",
    "action": {"type": "Delete"},
    "condition": {"tagState": "ANY"}
  },
  {
    "name": "keep-newest-4",
    "action": {"type": "Keep"},
    "mostRecentVersions": {"keepCount": 4}
  }
]
JSON
gcloud artifacts repositories set-cleanup-policies "$REPO" \
  --location="$REGION" \
  --project="$PROJECT_ID" \
  --policy="$policy_file" \
  --no-dry-run
echo "applied"

# --- Service account ---------------------------------------------------------
step "Service account ${SA_EMAIL}"
if gcloud iam service-accounts describe "$SA_EMAIL" \
    --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "already present"
else
  gcloud iam service-accounts create "$SA_NAME" \
    --display-name="Commuter MCP server" \
    --project="$PROJECT_ID"
  echo "created"
fi

# --- Secret ------------------------------------------------------------------
step "Secret ${SECRET}"
if gcloud secrets describe "$SECRET" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "already present"
else
  gcloud secrets create "$SECRET" \
    --replication-policy=automatic \
    --project="$PROJECT_ID"
  echo "created"
fi

# --- Secret access (this secret only, not project-wide) ----------------------
step "Secret access for ${SA_NAME}"
if [[ -n "$(gcloud secrets get-iam-policy "$SECRET" --project="$PROJECT_ID" \
      --flatten='bindings[].members' \
      --filter="bindings.role=roles/secretmanager.secretAccessor AND bindings.members=serviceAccount:${SA_EMAIL}" \
      --format='value(bindings.members)')" ]]; then
  echo "already present"
else
  retry "granting secret access" gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

# --- Secret value ------------------------------------------------------------
step "Secret value"
has_version="$(gcloud secrets versions list "$SECRET" --project="$PROJECT_ID" \
  --filter='state=ENABLED' --limit=1 --format='value(name)')"
if [[ -n "$has_version" && "$ROTATE_KEY" -eq 0 ]]; then
  echo "already present (pass --rotate-key to upload a new version)"
else
  key_lines="$(grep -c '^FEED_API_KEY=' .env || true)"
  [[ "$key_lines" -eq 1 ]] \
    || die ".env must have exactly one FEED_API_KEY= line; found ${key_lines}."
  # Count bytes only; the value itself is never held or shown.
  key_bytes="$( { grep '^FEED_API_KEY=' .env || true; } | cut -d= -f2- | tr -d '\n' | wc -c | tr -d ' ')"
  [[ "$key_bytes" -gt 0 ]] || die "FEED_API_KEY in .env is empty."
  # Counts only; the value is never held or shown. A quote would be kept literally upstream.
  key_quoted="$( { grep '^FEED_API_KEY=' .env || true; } | grep -c "^FEED_API_KEY=[\"']" || true)"
  [[ "$key_quoted" -eq 0 ]] || die "FEED_API_KEY in .env must be unquoted."
  key_cr="$( { grep '^FEED_API_KEY=' .env || true; } | tr -cd '\r' | wc -c | tr -d ' ')"
  [[ "$key_cr" -eq 0 ]] || die "FEED_API_KEY line in .env has a carriage return (Windows line ending)."
  grep '^FEED_API_KEY=' .env | cut -d= -f2- | tr -d '\n' \
    | gcloud secrets versions add "$SECRET" --data-file=- --project="$PROJECT_ID" >/dev/null
  echo "created (new version uploaded)"
fi

# --- Budget ------------------------------------------------------------------
# Budget calls need a quota project with the Billing Budgets API enabled; the
# new project has it, so charge quota there.
step "Budget \"${BUDGET_NAME}\""
existing_budget="$(gcloud billing budgets list \
  --billing-account="$BILLING_ACCOUNT" \
  --billing-project="$PROJECT_ID" \
  --filter="displayName='${BUDGET_NAME}'" \
  --format='value(name)')"
if [[ -n "$existing_budget" ]]; then
  echo "already present"
else
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  gcloud billing budgets create \
    --billing-account="$BILLING_ACCOUNT" \
    --billing-project="$PROJECT_ID" \
    --display-name="$BUDGET_NAME" \
    --budget-amount="$BUDGET_AMOUNT" \
    --calendar-period=month \
    --filter-projects="projects/${PROJECT_NUMBER}" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --threshold-rule=percent=1.0 >/dev/null
  echo "created"
fi

# --- GitHub sign-in (Workload Identity Federation) ---------------------------
step "Project number"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --project="$PROJECT_ID" \
  --format='value(projectNumber)')"
[[ -n "$PROJECT_NUMBER" ]] || die "could not read the project number for ${PROJECT_ID}."
echo "$PROJECT_NUMBER"

step "Workload Identity pool ${WIF_POOL}"
pool_state="$(gcloud iam workload-identity-pools describe "$WIF_POOL" \
  --location=global --project="$PROJECT_ID" --format='value(state)' 2>/dev/null || true)"
if [[ "$pool_state" == "ACTIVE" ]]; then
  echo "already present"
elif [[ -n "$pool_state" ]]; then
  die "pool ${WIF_POOL} exists but its state is ${pool_state}, not ACTIVE. A deleted pool is kept for 30 days and blocks the name. Undelete it with: gcloud iam workload-identity-pools undelete ${WIF_POOL} --location=global --project=${PROJECT_ID}"
else
  gcloud iam workload-identity-pools create "$WIF_POOL" \
    --location=global \
    --display-name="GitHub Actions" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

step "Workload Identity provider ${WIF_PROVIDER_ID}"
provider_state="$(gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER_ID" \
  --workload-identity-pool="$WIF_POOL" --location=global --project="$PROJECT_ID" \
  --format='value(state)' 2>/dev/null || true)"
WIF_CONDITION="assertion.repository == '${GITHUB_REPO}' && assertion.ref == 'refs/heads/main'"
if [[ "$provider_state" == "ACTIVE" ]]; then
  existing_condition="$(gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER_ID" \
    --workload-identity-pool="$WIF_POOL" --location=global --project="$PROJECT_ID" \
    --format='value(attributeCondition)')"
  if [[ "$existing_condition" != "$WIF_CONDITION" ]]; then
    die "provider ${WIF_PROVIDER_ID} has a different condition than expected (${existing_condition}). It is the security boundary, so it is not changed automatically. To update it: gcloud iam workload-identity-pools providers update-oidc ${WIF_PROVIDER_ID} --workload-identity-pool=${WIF_POOL} --location=global --project=${PROJECT_ID} --attribute-condition=\"${WIF_CONDITION}\""
  fi
  echo "already present"
elif [[ -n "$provider_state" ]]; then
  die "provider ${WIF_PROVIDER_ID} exists but its state is ${provider_state}, not ACTIVE. Undelete it with: gcloud iam workload-identity-pools providers undelete ${WIF_PROVIDER_ID} --workload-identity-pool=${WIF_POOL} --location=global --project=${PROJECT_ID}"
else
  gcloud iam workload-identity-pools providers create-oidc "$WIF_PROVIDER_ID" \
    --workload-identity-pool="$WIF_POOL" \
    --location=global \
    --display-name="GitHub Actions (main)" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition="$WIF_CONDITION" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi
# A just-created provider can briefly be NOT_FOUND, so retry (progress goes to stderr).
WIF_PROVIDER="$(retry "reading provider name" gcloud iam workload-identity-pools providers describe "$WIF_PROVIDER_ID" \
  --workload-identity-pool="$WIF_POOL" --location=global --project="$PROJECT_ID" \
  --format='value(name)')"
[[ "$WIF_PROVIDER" == "projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER_ID}" ]] \
  || die "unexpected provider name: ${WIF_PROVIDER}"

step "Deploy service account ${DEPLOY_SA_EMAIL}"
if gcloud iam service-accounts describe "$DEPLOY_SA_EMAIL" \
    --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "already present"
else
  gcloud iam service-accounts create "$DEPLOY_SA_NAME" \
    --display-name="Commuter MCP deploy (GitHub Actions)" \
    --project="$PROJECT_ID"
  echo "created"
fi

DEPLOY_MEMBER="serviceAccount:${DEPLOY_SA_EMAIL}"
GITHUB_MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/attribute.repository/${GITHUB_REPO}"

step "Deploy access: push images to ${REPO}"
if [[ -n "$(gcloud artifacts repositories get-iam-policy "$REPO" \
      --location="$REGION" --project="$PROJECT_ID" \
      --flatten='bindings[].members' \
      --filter="bindings.role=roles/artifactregistry.writer AND bindings.members='${DEPLOY_MEMBER}'" \
      --format='value(bindings.members)')" ]]; then
  echo "already present"
else
  retry "granting registry write" gcloud artifacts repositories add-iam-policy-binding "$REPO" \
    --location="$REGION" \
    --member="$DEPLOY_MEMBER" \
    --role="roles/artifactregistry.writer" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

step "Deploy access: update Cloud Run service ${SERVICE}"
# A plain assignment, so a real error (permissions, network) stops the script;
# only an empty result means the service does not exist yet.
svc_found="$(gcloud run services list --region="$REGION" --project="$PROJECT_ID" \
  --filter="metadata.name=${SERVICE}" --format='value(metadata.name)')"
if [[ -z "$svc_found" ]]; then
  echo "skipped: deploy with scripts/deploy.sh first, then rerun this script"
elif [[ -n "$(gcloud run services get-iam-policy "$SERVICE" \
      --region="$REGION" --project="$PROJECT_ID" \
      --flatten='bindings[].members' \
      --filter="bindings.role=roles/run.developer AND bindings.members='${DEPLOY_MEMBER}'" \
      --format='value(bindings.members)')" ]]; then
  echo "already present"
else
  retry "granting Cloud Run developer" gcloud run services add-iam-policy-binding "$SERVICE" \
    --region="$REGION" \
    --member="$DEPLOY_MEMBER" \
    --role="roles/run.developer" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

step "Deploy access: run as ${SA_NAME}"
if [[ -n "$(gcloud iam service-accounts get-iam-policy "$SA_EMAIL" \
      --project="$PROJECT_ID" \
      --flatten='bindings[].members' \
      --filter="bindings.role=roles/iam.serviceAccountUser AND bindings.members='${DEPLOY_MEMBER}'" \
      --format='value(bindings.members)')" ]]; then
  echo "already present"
else
  retry "granting service account user" gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
    --member="$DEPLOY_MEMBER" \
    --role="roles/iam.serviceAccountUser" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

step "Deploy access: let ${GITHUB_REPO} act as ${DEPLOY_SA_NAME}"
if [[ -n "$(gcloud iam service-accounts get-iam-policy "$DEPLOY_SA_EMAIL" \
      --project="$PROJECT_ID" \
      --flatten='bindings[].members' \
      --filter="bindings.role=roles/iam.workloadIdentityUser AND bindings.members='${GITHUB_MEMBER}'" \
      --format='value(bindings.members)')" ]]; then
  echo "already present"
else
  retry "granting GitHub sign-in" gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA_EMAIL" \
    --member="$GITHUB_MEMBER" \
    --role="roles/iam.workloadIdentityUser" \
    --project="$PROJECT_ID" >/dev/null
  echo "created"
fi

echo
echo "Setup complete for project ${PROJECT_ID}."
echo
echo "Repository variables for GitHub Actions (none is a credential):"
echo "  GCP_PROJECT_ID=${PROJECT_ID}"
echo "  GCP_PROJECT_NUMBER=${PROJECT_NUMBER}"
echo "  WIF_PROVIDER=${WIF_PROVIDER}"
echo "  DEPLOY_SERVICE_ACCOUNT=${DEPLOY_SA_EMAIL}"
echo "  SCHEDULE_ZIP_URL (from .env)"
echo "  SCHEDULE_PUBLISHED_URL (from .env)"
