#!/usr/bin/env bash
# Pause the demo to save credits: stop Postgres (the main cost) and the nightly job.
# The apps already scale to zero when idle. Azure restarts a stopped Postgres server
# automatically after 7 days; for longer breaks use destroy.sh and deploy.sh again.
set -euo pipefail
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-banka-agents}"
PG="$(az deployment group show -g "$RESOURCE_GROUP" -n foundation \
  --query properties.outputs.postgresServerName.value -o tsv)"
# 31 February never comes: the schedule stays, the job never fires.
az containerapp job update -g "$RESOURCE_GROUP" -n banka-seed --cron-expression "0 3 31 2 *" -o none
az postgres flexible-server stop -g "$RESOURCE_GROUP" -n "$PG" -o none
echo "Stopped: nightly reset off, Postgres $PG stopped. The UI answers with an error until start.sh."
