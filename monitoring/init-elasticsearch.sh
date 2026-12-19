#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/messages.sh"
: "${ELASTIC_PASSWORD:?$setup_required}"
: "${KIBANA_SYSTEM_PASSWORD:?$setup_required}"
: "${ELASTIC_WRITER_PASSWORD:?$setup_required}"

es() {
    curl -fsS -u "elastic:$ELASTIC_PASSWORD" -H 'Content-Type: application/json' "$@"
}

endpoint=http://elasticsearch:9200
es -X POST "$endpoint/_security/user/kibana_system/_password" -d "{\"password\":\"$KIBANA_SYSTEM_PASSWORD\"}"
es -X PUT "$endpoint/_security/role/payments_monitoring_writer" -d '{
  "cluster": ["monitor"],
  "indices": [{"names": ["logs-payments-lab", "metricbeat-*"], "privileges": ["auto_configure", "create_doc"]}]
}'
es -X PUT "$endpoint/_security/user/payments_monitoring_writer" \
    -d "{\"password\":\"$ELASTIC_WRITER_PASSWORD\",\"roles\":[\"payments_monitoring_writer\"]}"
es -X PUT "$endpoint/_ilm/policy/payments-lab-retention" -d '{
  "policy": {"phases": {
    "hot": {"actions": {"rollover": {"max_age": "1d", "max_primary_shard_size": "1gb"}}},
    "delete": {"min_age": "14d", "actions": {"delete": {}}}
  }}
}'
es -X PUT "$endpoint/_index_template/payments-lab-logs" --data-binary @/setup/logs-template.json
printf '\n%s\n' "$policies_configured"
