#!/bin/bash
# Тесты бота обращений: PostgreSQL в Docker (контейнер ombudsman-test-pg, порт 55470) и unittest.
#   tests/run_all.sh                          — все тесты, наборы идут параллельно (JOBS=6)
#   tests/run_all.sh test_flow                — один модуль
#   tests/run_all.sh test_scenarios.Cards     — один набор
#   KEEP_PG=1 tests/run_all.sh  — не останавливать контейнер после прогона
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=${PY:-python3}
PG=ombudsman-test-pg
if ! docker ps --format '{{.Names}}' | grep -qx $PG; then
  docker run -d --rm --name $PG -e POSTGRES_PASSWORD=test -p 127.0.0.1:55470:5432 \
    --tmpfs /var/lib/postgresql/data:size=1g postgres:16-alpine -c fsync=off -c full_page_writes=off -c max_connections=200 >/dev/null
  for _ in $(seq 30); do docker exec $PG pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1; done
  sleep 1
fi
cleanup() { [ "${KEEP_PG:-}" = 1 ] || docker rm -f $PG >/dev/null 2>&1 || true; }
trap cleanup EXIT
cd "$ROOT"
"$PY" -B tests/parallel.py "$@"
