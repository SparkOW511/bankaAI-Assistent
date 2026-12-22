# Azure deployment

The same code as the local setup, as a public demo on Azure Container Apps. Everything is
code: Bicep for the infrastructure, shell scripts for the steps around it.

```mermaid
flowchart LR
    user([Browser]) -- HTTPS + websocket --> ui
    subgraph be [belgiumcentral: VNet 10.40.0.0/22]
        subgraph cae [Container Apps environment]
            ui["banka-ui<br/>agent + Streamlit<br/>public ingress"]
            mcp["banka-mcp<br/>MCP server<br/>internal ingress"]
            job["banka-seed<br/>job, nightly 03:00 UTC"]
        end
    end
    subgraph dk [denmarkeast: VNet 10.41.0.0/24]
        pg[("Postgres Flexible Server<br/>B1ms, private access only")]
    end
    be <-. "global VNet peering" .-> dk
    ui -- "streamable HTTP + bearer token" --> mcp
    ui -- "bank_approver, bank_agent" --> pg
    mcp -- "bank_mcp_reader, bank_mcp_writer" --> pg
    job -- "admin: roles, schema, demo data" --> pg
    kv[[Key Vault]] -. "managed identity, per-secret RBAC" .-> ui & mcp & job
    acr[[Container Registry]] -. "AcrPull, managed identity" .-> cae
    ui -- HTTPS --> openai[(OpenAI API)] & langfuse[(Langfuse Cloud)]
```

**Status:** deployed with `./deploy.sh` on 2026-12-22 (apps in `belgiumcentral`, Postgres in
`denmarkeast`). Checked after the deploy: the first seed job succeeded; the MCP server
started and opened its database pools across the VNet peering (it exits at startup if it
cannot); the UI answers over HTTPS only (HTTP is redirected) and shows the password gate,
which rejects a wrong password; the MCP app's internal name and the public domain both
return 404 from the internet.

| Piece | Choice | Why |
|---|---|---|
| Regions | Apps in `belgiumcentral`, Postgres in `denmarkeast` | The Azure for Students subscription allows five regions. On 2026-12-21 none of them had both: Container Apps exists in `spaincentral`, `belgiumcentral` and `austriaeast`, but there Postgres B1ms had no capacity (`RegionalAllocationFailed`, all three Belgian zones tested); `denmarkeast` had capacity but no Container Apps. See [Regions](#regions-why-two). |
| Compute | Container Apps, Consumption profile, VNet-integrated | Scale to zero; websockets for Streamlit without extra config. |
| MCP server | Own app, **internal ingress only** | Not reachable from the internet. Every request also needs a bearer token from Key Vault, so being inside the network is not enough. |
| UI + agent | The only public app, HTTPS only, sticky sessions, max 1 replica | Streamlit sessions and the agent runtime live in process memory. |
| Database | Postgres 17 Flexible Server, Burstable B1ms, **no public access** | Reachable only through the private network: delegated subnet, private DNS zone linked to both VNets, global VNet peering to the apps VNet. TLS required (`sslmode=require`). |
| Secrets | Key Vault (RBAC), read by **one managed identity per workload** | Each identity can read only its own secrets (role assignments on individual secrets, see `main.bicep`). No secret in Bicep parameters, deployment history or the repo. |
| Images | Azure Container Registry Basic, no admin user | Pulled with the same managed identities (AcrPull). |
| Demo reset | Container Apps job, `seed-db` every night at 03:00 UTC | Same command as locally. |
| LLM / traces | OpenAI (`LLM_PROVIDER=openai`), Langfuse Cloud | Azure OpenAI has no quota on the student subscription. Traces are tagged `environment=azure`. |

## The same separation of rights as locally

The process boundaries from the [main README](../../README.md#security-decisions) hold in
the cloud, and Key Vault enforces them too: a workload cannot even read another workload's
connection string.

| Workload | Database roles | Other secrets |
|---|---|---|
| `banka-mcp` | `bank_mcp_reader`, `bank_mcp_writer` | MCP token |
| `banka-ui` (agent) | `bank_approver`, `bank_agent` | MCP token, OpenAI key, Langfuse keys, UI password |
| `banka-seed` | admin + the four role URLs (it sets their passwords) | none |

The agent cannot book a transaction, and the MCP server cannot approve one. The server
still refuses to execute any draft that is not approved.

Azure does not give a superuser. `seed-db` therefore also runs as a member of
`azure_pg_admin` with CREATEROLE. That path is covered by
`tests/integration/test_managed_postgres.py`, which seeds as a non-superuser admin and
checks the role split.

## Public demo protection

- **Password gate** in front of the UI (`UI_PASSWORD`, generated into Key Vault).
  Constant-time comparison, 1 s delay per wrong attempt, 5-minute lockout after 5 wrong
  attempts in a browser session. Easy Auth would need Entra ID. A real bank would put the
  app behind its identity provider instead. This gate only keeps strangers off the
  demo's LLM budget.
- **Rate limits**: 20 messages per browser session (*Nov pogovor* does not reset it), and
  200 messages per hour across all sessions as a cap on the OpenAI bill. Both are
  parameters in `main.bicep`. Opening a new browser session gets a new 20, so also set a
  monthly budget limit in the OpenAI dashboard.
- Optional IP allow-list for the UI: `allowedIpRanges` in `main.bicep`.

## Deploy

Prerequisites: Azure CLI (`brew install azure-cli`), Docker (builds `linux/amd64`), an
Azure subscription where you are Owner (the student subscription is fine), and the
OpenAI and Langfuse keys at hand.

```bash
az login
cd deploy/azure
./deploy.sh
```

What it does (about 20 minutes the first time, most of it Postgres):

1. Registers the resource providers and creates `rg-banka-dk` in `denmarkeast`.
   `LOCATION` (apps, default `belgiumcentral`) and `DATA_LOCATION` (Postgres, Key
   Vault, registry, default `denmarkeast`) can be overridden. Setting both to the same
   region gives a single-region deployment with the same peered layout.
2. **Stage 1** (`foundation.bicep`): managed identities, Key Vault, Container Registry.
   You get "Key Vault Secrets Officer" on the vault.
3. **Secrets**: asks for `OPENAI_API_KEY`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`
   (hidden input, or taken from environment variables of the same name). Generates the
   Postgres admin password, one password per role, the MCP token and the UI password.
   Everything is written straight to Key Vault and never printed.
4. Builds the image and pushes it to the registry, tagged with the git commit.
5. **Stage 2a** (`main.bicep`, `deployApps=false`): VNet, Postgres, Container Apps
   environment, seed job, per-secret access.
6. **First seed**: starts the job once and waits for it (roles, schema, demo data).
7. **Stage 2b** (`deployApps=true`): the MCP server and the UI. Prints the URL.

The UI password:

```bash
az keyvault secret show --vault-name <kv-name> --name ui-password --query value -o tsv
```

Re-run `./deploy.sh` to ship a new commit. Existing secrets are reused.
`ROTATE_SECRETS=1 ./deploy.sh` generates new DB passwords, a new MCP token and a new UI
password. The seed job then sets the new role passwords. To replace the OpenAI or Langfuse
key, update it in Key Vault (`az keyvault secret set ...`), then restart the UI revision.

Different names or region: `RESOURCE_GROUP=... LOCATION=... ./deploy.sh`. If Postgres fails
with `RegionalAllocationFailed`, the region is out of B1ms capacity. Run `./destroy.sh`
(Postgres must be in the same region as the VNet), then deploy to another allowed
region.

## Operating it

```bash
# Logs
az containerapp logs show -g rg-banka-dk -n banka-ui --follow
az containerapp logs show -g rg-banka-dk -n banka-mcp --follow
az containerapp job execution list -g rg-banka-dk -n banka-seed -o table

# Reset the demo database now
az containerapp job start -g rg-banka-dk -n banka-seed
```

## Stop it to save credits

| | Command | Effect | Cost while stopped |
|---|---|---|---|
| Pause | `./stop.sh` | Stops Postgres and the nightly job. The UI shows an error until started. | ~$10/month (storage, registry) |
| Resume | `./start.sh` | Starts Postgres and the job | |
| Remove | `./destroy.sh` | Deletes the resource group and purges the Key Vault | $0 |

Azure starts a stopped Postgres server again automatically after 7 days. For a longer
break use `./destroy.sh`, then `./deploy.sh` again (about 20 minutes, new passwords and a
new UI password).

## Estimated monthly cost

Retail prices for `belgiumcentral` and `denmarkeast` (identical for these meters), USD, from the
[Azure Retail Prices API](https://prices.azure.com/api/retail/prices) on 2026-12-21.
These are estimates. Check the [pricing calculator](https://azure.microsoft.com/pricing/calculator/)
before you rely on them.

| Resource | Price | Running all month |
|---|---|---|
| Postgres Flexible Server B1ms compute | $0.0199/hour | $14.53 |
| Postgres storage, 32 GB | $0.137/GB-month | $4.38 |
| Postgres backup (7 days, within the free backup allowance) | | ~$0 |
| Container Registry Basic | $0.1666/day | ~$5.07 |
| Private DNS zone | | ~$0.50 |
| Global VNet peering (Belgium ↔ Denmark) | ~$0.035/GB each direction | ~$0 (a demo moves megabytes) |
| Container Apps, Consumption, scale to zero | free grant: 180,000 vCPU-s and 360,000 GiB-s per month | ~$0 at demo traffic |
| Log Analytics (1 GB/day cap) | first 5 GB/month free | ~$0 |
| Key Vault, VNet | | ~$0 |
| **Total** | | **~$25/month**, plus OpenAI usage |

A Consumption-only environment has no hourly management fee. That fee applies only to
Dedicated profiles, private endpoints and planned maintenance, and none of them are used
here.

What would raise it: keeping the UI warm (`minReplicas: 1`: 0.5 vCPU around the clock
is about 1.3M vCPU-seconds, well past the free grant) or a larger Postgres tier.

## Regions: why two

Container Apps needs its VNet in its own region, and Postgres with private access needs a
delegated subnet in *its* region. With no allowed region offering both on the deployment
day, the two halves got their own VNets, connected by global VNet peering. The private DNS
zone of the server is linked to both VNets, so the apps resolve the server's private
address. Nothing about the access model changes: no public endpoint, TLS, the same roles.

How the regions were chosen, without long trial deployments:

- `az postgres flexible-server list-skus` and the subscription's capabilities endpoint
  list B1ms as available everywhere, and the B-series quota is 0/8 vCores used. So
  this is no policy or quota limit, it is live capacity, which no API shows.
- A create fails or succeeds within about a minute, so a parallel probe (bare server,
  no network, deleted right away) tested each region and zone: only `denmarkeast` had
  capacity.
- `Microsoft.App/managedEnvironments` is not offered in `denmarkeast` or
  `indiasouthcentral` (`az provider show -n Microsoft.App`).
- The student subscription allows **one Container Apps environment per region**
  (`MaxNumberOfRegionalEnvironmentsInSubExceeded`). After `./destroy.sh`, wait until
  the resource group is fully gone (`az group exists -n rg-banka-dk` prints `false`)
  before deploying again.

Cost of the split: about 20 ms extra per database round trip between Belgium and
Denmark. A turn makes a handful of queries, so it is not noticeable next to the LLM
calls. Peering traffic is billed per GB and is negligible here. When B1ms capacity
returns, `DATA_LOCATION=belgiumcentral` after `./destroy.sh` puts everything in one region.

## Known trade-offs

- **Key Vault has a public endpoint** (RBAC only, no access policies), so the operator can
  upload secrets from a laptop. In production: private endpoint plus a deployment agent
  inside the network.
- **Cold start**: the apps scale to zero, so the first request after a break takes
  ~20–30 s.
- **One UI replica**: Streamlit's in-memory sessions. Conversations survive a restart
  (LangGraph checkpoints are in Postgres); the open browser tab does not.
- **Plain HTTP between the UI and the MCP app inside the environment**, encrypted by the
  environment's peer-traffic encryption, plus the bearer token.
