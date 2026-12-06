#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

umask 077
touch .env
chmod 600 .env
for key in ELASTIC_PASSWORD KIBANA_SYSTEM_PASSWORD ELASTIC_WRITER_PASSWORD KIBANA_ENCRYPTION_KEY; do
    if ! awk -v key="$key" 'index($0, key "=") == 1 { value = substr($0, length(key) + 2) }
        END { exit !(value != "" && value != "\"\"" && value != "\047\047") }' .env; then
        value=$(openssl rand -hex 32)
        printf '\n%s=%s\n' "$key" "$value" >> .env
    fi
done
