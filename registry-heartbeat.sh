#!/bin/bash
# /usr/local/bin/registry-heartbeat.sh

set -euo pipefail

REGISTRY_URL="${REGISTRY_URL:-http://192.168.10.50:8080}"
REGISTRY_SECRET="${REGISTRY_SECRET:-changeme}"
ANSIBLE_USER="${ANSIBLE_USER:-ansible}"
VM_GROUPS="${VM_GROUPS:-[\"ungrouped\"]}"

HOSTNAME=$(hostname -s)
IP=$(hostname -I | awk '{print $1}')

# Bail if we got a link-local address — DHCP not ready yet
if [[ "$IP" == 169.254.* ]]; then
    echo "$(date -Iseconds) [WARN] Link-local IP detected, skipping registration"
    exit 1
fi

PAYLOAD=$(cat <<EOF
{
  "hostname": "${HOSTNAME}",
  "ip": "${IP}",
  "groups": ${VM_GROUPS},
  "ansible_user": "${ANSIBLE_USER}"
}
EOF
)

HTTP_CODE=$(curl -sf -o /dev/null -w "%{http_code}" \
    -X POST "${REGISTRY_URL}/register" \
    -H "Content-Type: application/json" \
    -H "X-Registry-Secret: ${REGISTRY_SECRET}" \
    -d "${PAYLOAD}" \
    --connect-timeout 10 \
    --max-time 30)

if [[ "$HTTP_CODE" == "200" ]]; then
    echo "$(date -Iseconds) [OK] Registered ${HOSTNAME} (${IP})"
else
    echo "$(date -Iseconds) [ERROR] Registration failed (HTTP ${HTTP_CODE})"
    exit 1
fi