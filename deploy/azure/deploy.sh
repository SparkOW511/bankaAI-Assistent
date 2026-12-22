#!/usr/bin/env bash
# Deploy banka-agents to Azure Container Apps. Idempotent: re-run it to ship a new image.
#
#   az login
#   ./deploy.sh
#
# Environment (all optional):
#   RESOURCE_GROUP   default rg-banka-dk
#   LOCATION         apps region (Container Apps, its VNet, logs), default belgiumcentral
#   DATA_LOCATION    Postgres region (+ resource group, Key Vault, registry), default
#                    denmarkeast. The two VNets are peered; Postgres stays private.
#   OPENAI_API_KEY, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY
#                    used only when the secret is not in Key Vault yet; otherwise you
#                    are prompted (input hidden). They go straight to Key Vault.
#   ROTATE_SECRETS=1 regenerate the generated secrets (DB passwords, MCP token, UI password)
#
# Secret handling: generated and provided secrets are written to Key Vault from a 0600
# temp file (never on the command line, never printed, `-o none` on every write). Bicep
# never receives a secret as a parameter.
set -euo pipefail

cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-banka-dk}"
LOCATION="${LOCATION:-belgiumcentral}"
DATA_LOCATION="${DATA_LOCATION:-denmarkeast}"
DB_NAME=banka
PG_ADMIN=bankaadmin

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

command -v az >/dev/null || die "Azure CLI not found (brew install azure-cli)"
command -v docker >/dev/null || die "docker not found"
docker info >/dev/null 2>&1 || die "Docker is not running (start Docker Desktop)"
command -v python3 >/dev/null || die "python3 not found"
az account show -o none 2>/dev/null || die "not logged in: run 'az login' first"

TMPDIR_SECRETS="$(mktemp -d)"
chmod 700 "$TMPDIR_SECRETS"
trap 'rm -rf "$TMPDIR_SECRETS"' EXIT

# ------------------------------------------------------------------ prerequisites
log "Subscription: $(az account show --query name -o tsv)"
az extension add --name containerapp --upgrade --only-show-errors -o none
for ns in Microsoft.App Microsoft.ContainerRegistry Microsoft.DBforPostgreSQL Microsoft.KeyVault \
          Microsoft.ManagedIdentity Microsoft.Network Microsoft.OperationalInsights; do
  az provider register --namespace "$ns" --wait -o none
done

log "Resource group $RESOURCE_GROUP in $DATA_LOCATION (apps in $LOCATION)"
az group create --name "$RESOURCE_GROUP" --location "$DATA_LOCATION" --tags project=banka-agents -o none

# ------------------------------------------------------------------ stage 1
log "Stage 1: identities, Key Vault, Container Registry"
OPERATOR_ID="$(az ad signed-in-user show --query id -o tsv)"
az deployment group create -g "$RESOURCE_GROUP" -n foundation -f foundation.bicep \
  -p location="$DATA_LOCATION" operatorObjectId="$OPERATOR_ID" -o none

out() { az deployment group show -g "$RESOURCE_GROUP" -n foundation --query "properties.outputs.$1.value" -o tsv; }
KV="$(out keyVaultName)"
ACR_NAME="$(out registryName)"
ACR="$(out registryLoginServer)"
PG_SERVER="$(out postgresServerName)"
SUFFIX="$(out suffix)"
PG_HOST="$PG_SERVER.postgres.database.azure.com"

# ------------------------------------------------------------------ secrets
secret_exists() { az keyvault secret show --vault-name "$KV" --name "$1" -o none 2>/dev/null; }
secret_get() { az keyvault secret show --vault-name "$KV" --name "$1" --query value -o tsv; }
secret_put() {
  local file="$TMPDIR_SECRETS/$1"
  printf '%s' "$2" > "$file"
  chmod 600 "$file"
  az keyvault secret set --vault-name "$KV" --name "$1" --file "$file" --encoding utf-8 -o none
  rm -f "$file"
}
gen_password() {
  # URL-safe (no escaping in connection URLs); upper, lower and digits (Azure policy).
  python3 -c 'import secrets, string
while True:
    p = secrets.token_urlsafe(30)
    if any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p):
        print(p, end=""); break'
}
# Generated secret: reuse what is in Key Vault unless ROTATE_SECRETS=1.
generated() {
  if [[ "${ROTATE_SECRETS:-0}" != 1 ]] && secret_exists "$1"; then secret_get "$1"; return; fi
  local value; value="$(gen_password)"
  secret_put "$1" "$value"
  printf '%s' "$value"
}
provided() {
  local name="$1" var="$2"
  if secret_exists "$name"; then return; fi
  local value="${!var:-}"
  if [[ -z "$value" ]]; then
    read -r -s -p "$var (input hidden): " value; echo
  fi
  [[ -n "$value" ]] || die "$var is required"
  secret_put "$name" "$value"
}

log "Secrets in Key Vault $KV (waiting for RBAC to propagate)"
for _ in $(seq 1 30); do
  az keyvault secret list --vault-name "$KV" -o none 2>/dev/null && break
  sleep 10
done

provided openai-api-key OPENAI_API_KEY
provided langfuse-public-key LANGFUSE_PUBLIC_KEY
provided langfuse-secret-key LANGFUSE_SECRET_KEY
generated mcp-auth-token >/dev/null
generated ui-password >/dev/null

url() { printf 'postgresql://%s:%s@%s:5432/%s?sslmode=require' "$1" "$2" "$PG_HOST" "$DB_NAME"; }
secret_put database-url "$(url "$PG_ADMIN" "$(generated pg-admin-password)")"
secret_put mcp-reader-database-url "$(url bank_mcp_reader "$(generated pg-mcp-reader-password)")"
secret_put mcp-writer-database-url "$(url bank_mcp_writer "$(generated pg-mcp-writer-password)")"
secret_put approver-database-url "$(url bank_approver "$(generated pg-approver-password)")"
secret_put agent-state-database-url "$(url bank_agent "$(generated pg-agent-password)")"

# ------------------------------------------------------------------ image
TAG="$(git -C "$ROOT" rev-parse --short HEAD)"
if [[ -n "$(git -C "$ROOT" status --porcelain)" ]]; then TAG="$TAG-dirty-$(date +%Y%m%d%H%M%S)"; fi
log "Image $ACR/banka-agents:$TAG"
# A registry recreated under the same name (after destroy.sh) can take a few minutes until
# its DNS name points to the new region.
for attempt in $(seq 1 20); do
  az acr login --name "$ACR_NAME" -o none 2>/dev/null && break
  [[ "$attempt" == 20 ]] && die "cannot log in to registry $ACR_NAME"
  echo "   registry not reachable yet, retrying in 30 s"
  sleep 30
done
docker buildx build --platform linux/amd64 -t "$ACR/banka-agents:$TAG" --push "$ROOT"

# ------------------------------------------------------------------ stage 2
main() {
  az deployment group create -g "$RESOURCE_GROUP" -n "main-$1" -f main.bicep -o none -p \
    location="$LOCATION" dataLocation="$DATA_LOCATION" keyVaultName="$KV" registryLoginServer="$ACR" \
    postgresServerName="$PG_SERVER" suffix="$SUFFIX" imageTag="$TAG" deployApps="$2"
}

log "Stage 2a: network, Postgres, environment, seed job (Postgres takes ~10 min)"
main data false

log "Seeding the database (roles, schema, demo data)"
EXECUTION="$(az containerapp job start -g "$RESOURCE_GROUP" -n banka-seed --query name -o tsv)"
for _ in $(seq 1 60); do
  STATUS="$(az containerapp job execution show -g "$RESOURCE_GROUP" -n banka-seed \
    --job-execution-name "$EXECUTION" --query properties.status -o tsv)"
  case "$STATUS" in
    Succeeded) break ;;
    Failed|Stopped|Degraded) die "seed job $EXECUTION ended with $STATUS (see README: logs)" ;;
  esac
  sleep 10
done
[[ "$STATUS" == Succeeded ]] || die "seed job did not finish in 10 minutes"

log "Stage 2b: MCP server (internal) and UI (public)"
main apps true
UI_URL="$(az deployment group show -g "$RESOURCE_GROUP" -n main-apps --query properties.outputs.uiUrl.value -o tsv)"

cat <<EOF

Done.
  UI:        $UI_URL
  Password:  az keyvault secret show --vault-name $KV --name ui-password --query value -o tsv
  The first request after an idle period takes ~20-30 s (scale from zero).
EOF
