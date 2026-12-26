#!/bin/sh
set -eu
cd "$(dirname "$0")"
docker compose up -d --wait --no-recreate web worker relay audit redis
exec docker compose run --rm --no-deps web python manage.py generate_payments "$@"
