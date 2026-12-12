#!/usr/bin/env bash
# One-time OpenBao setup. Safe to re-run.
#  - init (static auto-unseal) and save root token + recovery key to 1Password "server" vault
#  - KV v2 at secret/, Kubernetes auth, read-only role for External Secrets
#  - snapshot-only role for the backup CronJob
# Needs: kubectl, jq, op (service-account token in ~/.config/op/sa-token)
set -euo pipefail
export OP_SERVICE_ACCOUNT_TOKEN=${OP_SERVICE_ACCOUNT_TOKEN:-$(tr -d '\n' < ~/.config/op/sa-token)}
ITEM="OpenBao root token"

# Run bao in the pod; the token goes over stdin (first line) so it never shows in `ps`.
bao() { { printf '%s\n' "${BAO_TOKEN:-}"; cat; } | kubectl -n openbao exec -i openbao-0 -- \
  sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"' sh "$@"; }

if [ "$(bao status -format=json </dev/null | jq .initialized || true)" != true ]; then
  init=$(bao operator init -format=json -recovery-shares=1 -recovery-threshold=1 </dev/null)
  jq -n --argjson i "$init" '{title:"OpenBao root token",category:"PASSWORD",tags:["openbao","homelab"],
    fields:[{id:"password",type:"CONCEALED",purpose:"PASSWORD",label:"password",value:$i.root_token},
            {id:"recovery",type:"CONCEALED",label:"recovery key",value:$i.recovery_keys_b64[0]},
            {id:"url",type:"STRING",label:"url",value:"https://openbao.home.zaramihnea.dev"}]}' \
    | op item create --vault server >/dev/null
  echo "initialized; root token + recovery key saved to 1Password item \"$ITEM\""
  sleep 5
fi
BAO_TOKEN=$(op read "op://server/$ITEM/password")

bao secrets list -format=json </dev/null | jq -e '."secret/"' >/dev/null \
  || bao secrets enable -path=secret kv-v2 </dev/null
bao auth list -format=json </dev/null | jq -e '."kubernetes/"' >/dev/null \
  || bao auth enable kubernetes </dev/null
bao write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc </dev/null

bao policy write external-secrets - <<'EOF'
path "secret/data/*"     { capabilities = ["read"] }
path "secret/metadata/*" { capabilities = ["read", "list"] }
EOF
bao write auth/kubernetes/role/external-secrets \
  bound_service_account_names=external-secrets \
  bound_service_account_namespaces=external-secrets \
  policies=external-secrets ttl=1h </dev/null

# Weekly snapshot CronJob (manifests/openbao/backup-cronjob.yaml): can only take snapshots
bao policy write openbao-backup - <<'EOF'
path "sys/storage/raft/snapshot" { capabilities = ["read"] }
EOF
bao write auth/kubernetes/role/openbao-backup \
  bound_service_account_names=openbao-backup \
  bound_service_account_namespaces=openbao \
  policies=openbao-backup ttl=10m </dev/null

# Keycloak login (realm homelab, client "openbao"): members of group "admins" get full access.
# Needs Keycloak running; the client secret comes from its synced Secret.
bao policy write admin - <<'EOF'
path "*" { capabilities = ["create", "read", "update", "delete", "list", "sudo", "patch"] }
EOF
bao auth list -format=json </dev/null | jq -e '."oidc/"' >/dev/null \
  || bao auth enable -description="Keycloak (homelab realm)" oidc </dev/null
bao write auth/oidc/config oidc_discovery_url=https://auth.home.zaramihnea.dev/realms/homelab \
  oidc_client_id=openbao default_role=admins \
  oidc_client_secret="$(kubectl -n keycloak get secret keycloak-oidc-clients -o jsonpath='{.data.openbao}' | base64 -d)" </dev/null
jq -n '{role_type:"oidc", user_claim:"preferred_username", groups_claim:"groups",
  oidc_scopes:["profile","email","groups"], bound_claims_type:"string", bound_claims:{groups:["admins"]},
  token_policies:["admin"], token_ttl:"8h", token_max_ttl:"24h",
  allowed_redirect_uris:["https://openbao.home.zaramihnea.dev/ui/vault/auth/oidc/oidc/callback",
                         "http://localhost:8250/oidc/callback"]}' | bao write auth/oidc/role/admins -
bao auth tune -listing-visibility=unauth oidc/ </dev/null
echo "OpenBao configured"
