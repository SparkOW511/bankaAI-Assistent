#!/usr/bin/env bash
# Undo stop.sh.
set -euo pipefail
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-banka-agents}"
PG="$(az deployment group show -g "$RESOURCE_GROUP" -n foundation \
  --query properties.outputs.postgresServerName.value -o tsv)"
az postgres flexible-server start -g "$RESOURCE_GROUP" -n "$PG" -o none
az containerapp job update -g "$RESOURCE_GROUP" -n banka-seed --cron-expression "0 3 * * *" -o none
echo "Started: https://$(az containerapp show -g "$RESOURCE_GROUP" -n banka-ui \
  --query properties.configuration.ingress.fqdn -o tsv)"
