#!/usr/bin/env bash
# Enterprise stack on Kubernetes: platform chart + official n8n chart + bootstrap Job.
# Usage: STACK_DOMAIN=ent.example.lan ./install.sh [namespace]
# Idempotent: secrets are created once, releases are upgraded in place, the bootstrap skips done steps.
set -euo pipefail
cd "$(dirname "$0")"

NS="${1:-entstack}"
DOMAIN="${STACK_DOMAIN:?set STACK_DOMAIN (e.g. ent.example.lan)}"
TZ_NAME="${STACK_TZ:-America/New_York}"
N8N_CHART="${N8N_CHART:-oci://ghcr.io/n8n-io/n8n-helm-chart/n8n}"
N8N_CHART_VERSION="${N8N_CHART_VERSION:-1.11.0}"
N8N_RELEASE="entstack-n8n"
PLATFORM_RELEASE="entstack-platform"
OWNER_EMAIL="${STACK_OWNER_EMAIL:-admin@${DOMAIN}}"
KUBECONFIG_SRC="${STACK_KUBECONFIG:-$HOME/.kube/config}"

gen() { openssl rand -hex 16; }
gen_b64() { openssl rand -base64 32; }
# Login passwords: n8n and Infisical want upper, lower, digit and length; hex alone fails their policy.
gen_pw() { printf "%sAa1" "$(openssl rand -base64 18 | tr -d "/+=")"; }
have_secret() { kubectl -n "$NS" get secret "$1" >/dev/null 2>&1; }

kubectl get ns "$NS" >/dev/null 2>&1 || kubectl create ns "$NS"

# 1. Platform secret: every credential, keys named as the env vars that consume them.
if ! have_secret entstack-platform; then
  OWNER_PW="$(gen_pw)"
  OTEL_TOKEN="$(gen)"
  kubectl -n "$NS" create secret generic entstack-platform \
    --from-literal=POSTGRES_PASSWORD="$(gen)" \
    --from-literal=N8N_DB_PASSWORD="$(gen)" \
    --from-literal=AGD_DB_PASSWORD="$(gen)" \
    --from-literal=INFISICAL_DB_PASSWORD="$(gen)" \
    --from-literal=INFISICAL_ENCRYPTION_KEY="$(gen)" \
    --from-literal=INFISICAL_AUTH_SECRET="$(gen_b64)" \
    --from-literal=INFISICAL_ADMIN_EMAIL="$OWNER_EMAIL" \
    --from-literal=INFISICAL_ADMIN_PASSWORD="$OWNER_PW" \
    --from-literal=INFISICAL_ORG_NAME="${STACK_ORG_NAME:-Platform}" \
    --from-literal=INFISICAL_AGD_CLIENT_ID="" \
    --from-literal=INFISICAL_AGD_CLIENT_SECRET="" \
    --from-literal=INFISICAL_PROJECT_ID="" \
    --from-literal=N8N_OWNER_EMAIL="$OWNER_EMAIL" \
    --from-literal=N8N_OWNER_PASSWORD="$OWNER_PW" \
    --from-literal=N8N_OWNER_FIRST_NAME="${STACK_OWNER_FIRST_NAME:-Platform}" \
    --from-literal=N8N_OWNER_LAST_NAME="${STACK_OWNER_LAST_NAME:-Owner}" \
    --from-literal=AGD_ADMIN_TOKEN="$(gen_b64)" \
    --from-literal=AGD_SECRET_KEY="$(gen_b64)" \
    --from-literal=AGD_OTEL_TOKEN="$OTEL_TOKEN"     --from-literal=OTEL_EXPORTER_AUTH="${OTEL_EXPORTER_AUTH:-Bearer $OTEL_TOKEN}"
  echo "secret entstack-platform created (owner ${OWNER_EMAIL}; password in the secret, never printed)"
fi

# 2. n8n secrets, named the way AgeniusDesk's k8s module names them for release ${N8N_RELEASE}.
N8N_DB_PW="$(kubectl -n "$NS" get secret entstack-platform -o jsonpath='{.data.N8N_DB_PASSWORD}' | base64 -d)"
have_secret ${N8N_RELEASE}-core || kubectl -n "$NS" create secret generic ${N8N_RELEASE}-core \
  --from-literal=N8N_ENCRYPTION_KEY="$(gen_b64)" \
  --from-literal=N8N_HOST="n8n.${DOMAIN}" --from-literal=N8N_PORT=5678 --from-literal=N8N_PROTOCOL=https
have_secret ${N8N_RELEASE}-db || kubectl -n "$NS" create secret generic ${N8N_RELEASE}-db --from-literal=password="$N8N_DB_PW"
have_secret ${N8N_RELEASE}-runners || kubectl -n "$NS" create secret generic ${N8N_RELEASE}-runners --from-literal=auth-token="$(gen_b64)"
have_secret ${N8N_RELEASE}-license || kubectl -n "$NS" create secret generic ${N8N_RELEASE}-license --from-literal=license-key="${N8N_LICENSE_ACTIVATION_KEY:-}"
unset N8N_DB_PW

# 3. Kubeconfig for AGD to adopt the n8n release (in-cluster API address so the pod can reach it).
if ! have_secret entstack-kubeconfig && [ -f "$KUBECONFIG_SRC" ]; then
  kubectl -n "$NS" create secret generic entstack-kubeconfig --from-file=config="$KUBECONFIG_SRC"
fi

# 4. Bootstrap script is the Compose one, verbatim.
kubectl -n "$NS" create configmap entstack-bootstrap-script \
  --from-file=bootstrap.py=../enterprise-stack/scripts/bootstrap.py --dry-run=client -o yaml | kubectl apply -f -

# 5. Platform release (data layer, Infisical, collector, AGD, ingress). Bootstrap off until n8n is up.
helm upgrade --install "$PLATFORM_RELEASE" charts/entstack-platform -n "$NS" \
  --set domain="$DOMAIN" --set timezone="$TZ_NAME" --set bootstrap.enabled=false \
  ${OTEL_EXPORTER_TO:+--set otel.exporterTo="$OTEL_EXPORTER_TO"} \
  ${PLATFORM_VALUES:+-f "$PLATFORM_VALUES"} --wait --timeout 10m

# 6. n8n release from the official chart.
sed -e "s/__DOMAIN__/${DOMAIN}/g" -e "s#__TZ__#${TZ_NAME}#g" n8n-values.yaml > /tmp/entstack-n8n-values.yaml
helm upgrade --install "$N8N_RELEASE" "$N8N_CHART" --version "$N8N_CHART_VERSION" -n "$NS" \
  -f /tmp/entstack-n8n-values.yaml ${N8N_VALUES:+-f "$N8N_VALUES"} --wait --timeout 10m
rm -f /tmp/entstack-n8n-values.yaml

# 7. Bootstrap Job (new Job per revision; done steps skip).
helm upgrade "$PLATFORM_RELEASE" charts/entstack-platform -n "$NS" --reuse-values --set bootstrap.enabled=true --wait --timeout 5m
JOB="$(kubectl -n "$NS" get jobs -l app.kubernetes.io/part-of=entstack -o name | grep entstack-bootstrap | sort | tail -1)"
kubectl -n "$NS" wait --for=condition=complete --timeout=15m "$JOB" || { kubectl -n "$NS" logs "$JOB" | tail -40; exit 1; }
kubectl -n "$NS" logs "$JOB" | grep -v -i "secret\|password\|rawApiKey\|INFISICAL_"

echo
echo "n8n    https://n8n.${DOMAIN}"
echo "AGD    https://agd.${DOMAIN}"
echo "vault  https://vault.${DOMAIN}"
