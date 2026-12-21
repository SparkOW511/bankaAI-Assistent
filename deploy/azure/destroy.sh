#!/usr/bin/env bash
# Delete everything (resource group) and purge the soft-deleted Key Vault so that a later
# deploy.sh into the same resource group can reuse its name. Irreversible.
set -euo pipefail
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-banka-agents}"
KV="$(az deployment group show -g "$RESOURCE_GROUP" -n foundation \
  --query properties.outputs.keyVaultName.value -o tsv 2>/dev/null || true)"
read -r -p "Delete resource group $RESOURCE_GROUP and all its data? Type its name to confirm: " answer
[[ "$answer" == "$RESOURCE_GROUP" ]] || { echo "Aborted."; exit 1; }
az group delete --name "$RESOURCE_GROUP" --yes
if [[ -n "$KV" ]]; then az keyvault purge --name "$KV" -o none; fi
echo "Deleted $RESOURCE_GROUP${KV:+ and purged Key Vault $KV}."
