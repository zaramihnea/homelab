# Homelab

Kubernetes homelab running on a single-node k3s cluster. Deployed with GitOps: [Argo CD](https://argo-cd.readthedocs.io/) syncs this repo, [Renovate](https://docs.renovatebot.com/) opens update PRs, and secrets live in [OpenBao](https://openbao.org/).

## Architecture

### Network entry

All traffic originates from the internet and resolves through **Cloudflare**, which acts as the authoritative DNS provider for the domain. Cloudflare is also used for the DNS-01 ACME challenge: **cert-manager** issues wildcard TLS certificates from Let's Encrypt by writing temporary DNS records via the Cloudflare API, so no port 80 exposure is needed.

Every inbound HTTPS request lands on **Traefik**, running as the cluster's Gateway API implementation. Traefik terminates TLS using the wildcard certificate and routes requests to the appropriate backend based on Gateway API `HTTPRoute` resources.

### Scale-to-zero apps

Four apps — **Jellyfin**, **n8n**, **Homarr**, and **Stirling PDF** — are configured to scale down to zero replicas when idle, using the **KEDA HTTP Add-on**. Each has an `InterceptorRoute` that sits between Traefik and the app: when a request arrives for a scaled-down pod, the interceptor holds the connection, signals KEDA to scale the deployment to one replica, and forwards traffic once the pod passes its readiness probe. After 10 minutes of no traffic the pod scales back to zero. A `ReferenceGrant` allows the KEDA namespace to be referenced by the app HTTPRoutes.

### Always-on apps

**Scrypted** uses the Intel device plugin for i915 acceleration. It needs one GPU share, the node render group (993), host networking and the Avahi and D-Bus sockets. It runs continuously as the home automation and camera hub. **AdGuard Home** provides network-wide DNS ad blocking.

### Monitoring

**Prometheus** scrapes metrics from all instrumented workloads, and **Alloy** runs as a cluster-wide collector that ships container logs to **Loki**, both running in the `monitoring` namespace with persistent storage. Prometheus keeps 7 days of metrics; Loki keeps 150 days of logs (about 1 GB at the current rate). **Grafana** is the single UI for both data sources and is exposed through Traefik like any other app. A homelab-specific Grafana dashboard is pre-loaded via a `ConfigMap`.

### Storage

All stateful workloads — Jellyfin, n8n, Homarr, AdGuard Home, Scrypted, Grafana, Prometheus, and Loki — use **OpenEBS hostpath** `PersistentVolumeClaims`. Jellyfin's media library is mounted directly from the host at `/data/media`. Since this is a single-node cluster there is no need for distributed storage; hostpath provisioning gives direct access to the node filesystem with minimal overhead.

### GitOps

Argo CD watches `main` of this repo. `argocd/apps/root.yaml` is an app-of-apps: every file in `argocd/apps/` is an `Application` (one per Helm chart, values from `environments/local/values/<app>/values.yaml`), and the `manifests` `ApplicationSet` turns every `manifests/<dir>` into its own Application. Changes merged to `main` are applied within ~3 minutes, and drift is reverted (self-heal).

Argo CD uses explicit resource permissions in `environments/local/values/argocd/values.yaml`. Check the controller rules and the repository and cluster resource lists in `manifests/argocd/project.yaml` when adding apps. A Kubernetes administrator must review and apply RBAC grants beyond the controller's own permissions. The UI uses Application sync for changes. Direct resource editing and deletion are restricted.

Renovate (Mend GitHub App, config in `renovate.json`) opens PRs for chart versions in `argocd/apps/*.yaml` and image tags in the values files. Merge the PR and Argo CD rolls it out. Nothing auto-merges.

### CI

Every PR and every push to `main` runs `.github/workflows/ci.yaml` (scripts in `scripts/ci/`). On `main` there is nothing to diff, so `render` only renders and validates; the run also refreshes the caches PRs start from.

| Job | What it does | Blocks merge |
|---|---|---|
| `lint` | yamllint on all YAML, actionlint on the workflows | yes |
| `secrets` | gitleaks over the full git history (the repo is public) | yes |
| `render` | Renders every Argo CD app with `helm template` for `main` and for the PR, and posts a per-resource diff as a PR comment. The comment also lists HIGH/CRITICAL Trivy misconfigurations the PR adds and CVEs in images the PR introduces. Then kubeconform validates the PR's render and `manifests/`, CRDs included | yes if a chart fails to render or kubeconform fails. The diff comment and Trivy only add ⚠ warnings |

The full untruncated diff is attached to each run as the `rendered-diff` artifact. Charts are rendered with the cluster's Kubernetes version and API list (`scripts/ci/api-versions.txt`, from `kubectl api-versions`), so refresh that file after adding a CRD-providing chart.

`.github/workflows/image-scan.yaml` runs every Monday and Trivy-scans every image deployed from `main`, because new CVEs appear in images that haven't changed. It rewrites one open issue labelled `image-scan` with the results.

### Single sign-on

**Keycloak** (`auth.home.zaramihnea.dev`, realm `homelab`, Postgres in the same namespace) is the login for every app. Logging in always takes a password **and** a TOTP code: the realm's browser flow makes the OTP step required, so a user without an authenticator has to enrol one right after their password. Members of the `admins` group get admin rights in every app.

The realm, groups and OIDC clients are code: `manifests/keycloak/realm-homelab.yaml`, applied by the `keycloak-config` PostSync job (keycloak-config-cli) after every sync. Client secrets live in OpenBao at `secret/keycloak/oidc-clients` (one key per client), and each app reads its own key from there. Users exist only in Keycloak's database.

| App | How it logs in |
|---|---|
| Argo CD, Grafana, Homarr | Native OIDC ("Log in with Keycloak" button). Argo CD local admin is disabled. Grafana and Homarr retain local recovery access |
| OpenBao | OIDC auth method (`admins` → `admin` policy), configured in OpenBao itself, not in git |
| AdGuard, Scrypted, n8n, FreeLLMAPI, Stirling PDF | Traefik `ForwardAuth` middleware (`manifests/<app>/sso-middleware.yaml`) → **oauth2-proxy** (`oauth.home.zaramihnea.dev`), `admins` only. The app's own login still applies after it (Stirling PDF's is turned off). n8n webhooks/forms/MCP and FreeLLMAPI `/v1` bypass it |
| Jellyfin | Not yet (TV/mobile clients can't do a browser login) |

The permanent Keycloak console admin (master realm, `auth.home.zaramihnea.dev/admin/`) uses the same lockout and password + code login as `homelab`, so the first login enrols a code. `auth.home.zaramihnea.dev/` redirects to your own account page.

### Node

The node itself is managed from git too:

- **k3s version**: `manifests/system-upgrade/k3s-plan.yaml`. **system-upgrade-controller** replaces the k3s binary and restarts it when `version` changes. Renovate opens a PR for each new k3s patch and minor release. Go one minor version at a time.
- **Host sysctls**: `manifests/node-tuning/daemonset.yaml` sets them on every boot (inotify limits, which Jellyfin needs).
- **AppArmor on Ubuntu 26.04**. Before deploying PostgreSQL or Scrypted on a new node, run `sudo install -m 0644 scripts/apparmor/homelab /etc/apparmor.d/homelab` and `sudo apparmor_parser -r /etc/apparmor.d/homelab`. The two profiles allow signals between processes sharing each workload's stacked label. Retest the runtime default after upgrading containerd.


### Keycloak maintenance

Both realms disable password grants on `admin-cli` and retain login and admin events for 14 days. The PostSync job reconciles only `homelab`. Grant the `keycloak-config` service account the `manage-realm`, `manage-clients`, `manage-users` and `manage-events` client roles on `homelab-realm` only. Keep `master.yaml` as a manual reference. Master realm changes require a human administrator. Keep a verified permanent MFA administrator before retiring the temporary account. For an empty database only, use Keycloak's bootstrap procedure to provision an administrator and the configuration client before syncing the realm job. The running deployment does not inject bootstrap credentials.

On the dedicated Postgres instance, run `kubectl -n keycloak exec -i deployment/keycloak-postgres -- psql -X -U keycloak -d keycloak < scripts/keycloak-db-role.sql` once before starting Keycloak. For recovery, restore the dump with `pg_restore --no-owner --role=keycloak_app` into an empty database after creating the role. After confirming application and backup access, run `ALTER ROLE keycloak PASSWORD NULL` locally as the database administrator. Local socket administration remains available inside the database pod. Keep the application secret in sync with the database role on rotation.

Traefik preserves client addresses with Local traffic policy. The admin console and master realm are restricted to the home LAN and Tailscale address ranges. Keep upstream proxies from masking unrelated traffic as a trusted LAN client.

The ingress policies select Traefik, the realm job, the backup namespace and External Secrets. Update proxy CIDRs when adding nodes or changing pod networking.

### Backups and alerts

Provision `/data/backups` with mode 0700 on the mounted backup disk before the first run. A missing directory stops the job so it cannot silently create a backup directory on the OS disk.

- **App data**: the `apps-backup` CronJob (`manifests/backup/`) runs daily at 03:41. It writes one `.tar.gz` per volume plus a `pg_dump` of Keycloak to `/data/backups/<date>/` on the second disk and keeps 14 days. SQLite databases are copied with SQLite's backup API. Prometheus metrics are skipped. To restore: scale the app to 0, untar into the volume's folder (`kubectl get pv` → `spec.local.path`), and scale back up. For Keycloak, use `pg_restore`.
- **OpenBao**: weekly raft snapshot to 1Password (see above).
- **Alerts**: Grafana alert rules are in git (`manifests/monitoring/grafana-alert-rules.yaml`, loaded by the Grafana sidecar) and are emailed. They cover CPU, RAM, crash loops, OOM kills, CPU throttling, disk over 85%, a failed Job, no backup in 30 h, and a certificate expiring within 14 days. Edit them in git; provisioned rules are read-only in the UI.
- **LAN access**: AdGuard's web port (:8080, host network) only accepts the host and pods (`manifests/node-tuning/lan-guard.yaml`), so its UI goes through Keycloak. Scrypted's ports stay open for its app and HomeKit.

### Secrets

**OpenBao** (KV v2 at `secret/`, raft storage on a PVC) holds app secrets at `secret/<namespace>/<secret-name>`. **External Secrets Operator** syncs them into ordinary Kubernetes `Secret`s via the `openbao` ClusterSecretStore (Kubernetes auth, read-only policy).

OpenBao auto-unseals with a static key, so pod and node restarts need no manual step. The key's source of truth is 1Password (vault `server`, item "OpenBao unseal key"). ESO copies it into `openbao/openbao-unseal` through the `onepassword` ClusterSecretStore. The only secret created by hand is the 1Password service-account token, stored twice: `external-secrets/onepassword-sa-token` for that store and `openbao/onepassword-sa-token` for the backup job.

## Stack

| Layer | Tool |
|---|---|
| Orchestration | k3s |
| Deployment | Argo CD (app-of-apps) |
| Ingress | Traefik (Gateway API) |
| TLS | cert-manager + Let's Encrypt (Cloudflare DNS-01) |
| Storage | OpenEBS hostpath |
| Monitoring | Prometheus + Grafana + Loki + Alloy |
| DNS | AdGuard Home |
| Node upgrades | system-upgrade-controller (k3s version in git) |
| Autoscaling | KEDA + KEDA HTTP Add-on |
| GitOps | Argo CD + Renovate |
| SSO | Keycloak + oauth2-proxy (forward auth) |
| Secrets | OpenBao + External Secrets Operator (1Password for the unseal key) |

## Apps

| App | Description |
|---|---|
| [Jellyfin](https://jellyfin.org/) | Media server (scales to 0 when idle, wakes on HTTP request via KEDA) |
| [n8n](https://n8n.io/) | Workflow automation (scales to 0 when idle, wakes on HTTP request via KEDA) |
| [Homarr](https://homarr.dev/) | Dashboard (scales to 0 when idle, wakes on HTTP request via KEDA) |
| [Stirling PDF](https://www.stirling.com/) | PDF tools: OCR, convert, edit, sign, at pdf.home.zaramihnea.dev (scales to 0 when idle, wakes on HTTP request via KEDA) |
| [Scrypted](https://www.scrypted.app/) | Home automation / camera hub |
| [AdGuard Home](https://adguard.com/adguard-home.html) | Network-wide DNS ad blocking |
| [Argo CD](https://argo-cd.readthedocs.io/) | GitOps controller, UI at argocd.home.zaramihnea.dev |
| [Keycloak](https://www.keycloak.org/) | SSO for every app, at auth.home.zaramihnea.dev |
| [OpenBao](https://openbao.org/) | Secrets engine, UI at openbao.home.zaramihnea.dev (root token in 1Password "OpenBao root token") |
| [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) | OpenAI-compatible router over free LLM provider tiers; backend for Hermes Agent. |

## Structure

```
argocd/apps/
  root.yaml                       # App-of-apps (applied once by hand)
  manifests.yaml                  # ApplicationSet: one Application per manifests/<dir>
  <release>.yaml                  # One Application per Helm chart (Renovate bumps targetRevision)
environments/local/values/
  <release>/values.yaml           # Helm values per release
manifests/<namespace>/            # Plain manifests: routes, PVCs, certs, KEDA objects, ExternalSecrets
scripts/openbao-bootstrap.sh      # One-time OpenBao init + config (idempotent)
renovate.json
```

PVCs carry `argocd.argoproj.io/sync-options: Prune=false,Delete=false`, so Argo CD never deletes data volumes. Removing an Application or a `manifests/` dir orphans its resources rather than deleting them.

## Secrets

No secret values live in this repository. Each Secret below comes from an `ExternalSecret` in `manifests/<namespace>/` that reads OpenBao `secret/<namespace>/<name>`:

| Secret | Used by |
|---|---|
| `cert-manager/cloudflare-api-token` | cert-manager (DNS-01 challenge) |
| `monitoring/grafana-admin` | Grafana admin credentials |
| `monitoring/grafana-smtp` | Grafana SMTP password |
| `homarr/homarr-secret` | Homarr encryption key |
| `n8n/openclaw-gateway` | n8n access to the OpenClaw Gateway |
| `freellmapi/freellmapi` | FreeLLMAPI encryption key |

Add a secret:

```bash
# 1. write it to OpenBao (or use the UI)
kubectl -n openbao exec -it openbao-0 -- sh -c 'BAO_TOKEN=<root token> bao kv put secret/<ns>/<name> key=value'
# 2. add manifests/<ns>/external-secret-<name>.yaml (copy an existing one), commit, merge
```

### OpenBao backup and restore

The `openbao-backup` CronJob (`manifests/openbao/backup-cronjob.yaml`) takes a raft snapshot weekly, Sundays at 03:17 (Europe/Bucharest), and replaces the file in the 1Password document "OpenBao snapshot" (vault `server`). Earlier weeks are in the item's history in 1Password. The snapshot is encrypted by OpenBao and only restores with the unseal key. The job logs into OpenBao with a snapshot-only role.

Run a backup now: `kubectl -n openbao create job --from=cronjob/openbao-backup openbao-backup-manual`

Restore (after a fresh OpenBao install, before `openbao-bootstrap.sh`):

```bash
# init the empty instance to get a temporary token, then restore over it
TMP=$(kubectl -n openbao exec openbao-0 -- bao operator init -format=json -recovery-shares=1 -recovery-threshold=1 | jq -r .root_token)
op document get "OpenBao snapshot" --vault server | kubectl -n openbao exec -i openbao-0 -- sh -c 'cat > /tmp/snap'
kubectl -n openbao exec openbao-0 -- env BAO_TOKEN="$TMP" bao operator raft snapshot restore -force /tmp/snap
# everything is back, including the root token in 1Password "OpenBao root token"
```

## Usage

Day to day: edit values or manifests, open a PR, merge, and Argo CD applies it. Renovate PRs work the same way.

Fresh cluster bootstrap:

```bash
helm repo add argo https://argoproj.github.io/argo-helm
helm repo add external-secrets https://charts.external-secrets.io
helm repo add openbao https://openbao.github.io/openbao-helm

# 1. External Secrets + the one hand-made secret (1Password service-account token)
helm install external-secrets external-secrets/external-secrets -n external-secrets --create-namespace --wait
kubectl -n external-secrets create secret generic onepassword-sa-token --from-literal=token="$(tr -d '\n' < ~/.config/op/sa-token)"
kubectl apply -f manifests/external-secrets/ -f manifests/openbao/unseal-key.yaml   # needs the openbao namespace

# 2. OpenBao, then init + configure (or restore a snapshot, see "OpenBao backup and restore")
kubectl -n openbao create secret generic onepassword-sa-token --from-literal=token="$(tr -d '\n' < ~/.config/op/sa-token)"
helm install openbao openbao/openbao -n openbao -f environments/local/values/openbao/values.yaml
./scripts/openbao-bootstrap.sh

# 3. Argo CD, then hand everything else to it
helm install argocd argo/argo-cd -n argocd --create-namespace -f environments/local/values/argocd/values.yaml --wait
kubectl apply -f argocd/apps/root.yaml
```

Argo CD adopts the bootstrap releases above, since release names match.
