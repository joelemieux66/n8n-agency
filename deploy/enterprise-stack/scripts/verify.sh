#!/bin/sh
# Post-deploy checks. Run on the host from deploy/enterprise-stack. Exit 1 on the first hard failure.
set -u
cd "$(dirname "$0")/.."
. ./.env
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1"; fail=1; }
fail=0
echo "== services"
docker compose ps --format '{{.Name}} {{.Status}}'
for s in postgres redis-n8n redis-infisical n8n-main n8n-webhook infisical agd $(docker compose ps --services --status running | grep "^n8n-worker"); do
  st=$(docker compose ps --format '{{.Name}} {{.Health}}' "$s" 2>/dev/null | awk '{print $2}')
  [ "$st" = "healthy" ] && ok "$s healthy" || bad "$s not healthy ($st)"
done
echo "== n8n"
docker compose exec -T n8n-main n8n license:info 2>/dev/null | grep -i -E "plan|enterprise|community" | head -3
curl -sk -o /dev/null -w '%{http_code}' "https://n8n.${STACK_DOMAIN}/healthz" | grep -q 200 && ok "n8n via proxy" || bad "n8n via proxy"
for r in $(docker compose ps --services --status running | grep "^runner"); do
  docker compose logs --tail 50 "$r" 2>/dev/null | grep -qi -E "connected|ready|registered" && ok "$r talks to its broker" || echo "warn $r: no connect line in the last 50 log lines"
done
echo "== AGD"
curl -sk -o /dev/null -w '%{http_code}' "https://agd.${STACK_DOMAIN}/api/status" | grep -q 200 && ok "AGD via proxy" || bad "AGD via proxy"
curl -s -H "Authorization: Bearer ${AGD_ADMIN_TOKEN}" http://127.0.0.1:3000/api/n8n/instances 2>/dev/null | head -c 0
docker compose exec -T agd python - <<'PY' || bad "AGD instance record"
import json, urllib.request, os
r = urllib.request.Request("http://127.0.0.1:3000/api/n8n/instances", headers={"Authorization": "Bearer " + os.environ["AGD_ADMIN_TOKEN"]})
d = json.load(urllib.request.urlopen(r, timeout=10))
for i in d["instances"]:
    c = i.get("capabilities") or {}
    print(f"instance {i['name']}: key {i['key_hint']} minted={i.get('agd_key_label') or '-'} events={i['event_source']} licensed={c.get('licensed')} plan={c.get('plan')} version={c.get('version')}")
PY
echo "== Infisical"
curl -sk -o /dev/null -w '%{http_code}' "https://vault.${STACK_DOMAIN}/api/status" | grep -q 200 && ok "Infisical via proxy" || bad "Infisical via proxy"
echo "== OTel"
docker compose logs --tail 30 otel-collector 2>/dev/null | grep -qi "error" && echo "warn otel-collector logged errors (export target reachable?)" || ok "otel-collector quiet"
[ "$fail" = 0 ] && echo "verify: PASS" || { echo "verify: FAIL"; exit 1; }
