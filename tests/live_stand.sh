#!/bin/bash
# Одноразовый стенд для живой проверки этапа 1: Mattermost 11.10.1 + PostgreSQL в Docker,
# поддельный шлюз MagnitGPT и бот — процессами из копии папки (их запускает tests/live_run.py).
#   LIVE_DIR=… tests/live_stand.sh up    — сервер, команда, сотрудник, бот, база бота, каталог
#   LIVE_DIR=… tests/live_stand.sh down  — удалить всё, что создал up
# Порты: Tag 8070, поддельный ИИ 18070, HTTP бота 18071, PostgreSQL бота 55471.
# Рабочие .env и база не используются. TEST_MODE=false — стенд без черновых записей.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DIR=${LIVE_DIR:-${TMPDIR:-/tmp}/ombudsman_live}
MM=ombudsman-live-mm PG=ombudsman-live-pg NET=ombudsman-live
IMAGE=${MM_IMAGE:-mattermost/mattermost-team-edition:11.10.1}
MM_PORT=8070 AI_PORT=18070 BOT_PORT=18071 DB_PORT=55471
PY=${PY:-python3}

down() {
  docker rm -f -v $MM $PG >/dev/null 2>&1 || true
  docker network rm $NET >/dev/null 2>&1 || true
  rm -rf "$DIR"
}

up() {
  down
  mkdir -p "$DIR/bot"
  PASSWORD="Aa1!$(openssl rand -hex 12)"
  docker network create $NET >/dev/null
  docker run -d --name $PG --network $NET -p 127.0.0.1:$DB_PORT:5432 -e POSTGRES_USER=mm -e POSTGRES_PASSWORD=mm \
    -e POSTGRES_DB=mm postgres:16-alpine >/dev/null
  for _ in $(seq 30); do docker exec $PG pg_isready -U mm >/dev/null 2>&1 && break; sleep 1; done
  sleep 2
  docker exec $PG psql -U mm -d mm -qc "CREATE DATABASE ombudsman" >/dev/null
  docker run -d --platform linux/amd64 --name $MM --network $NET -p 127.0.0.1:$MM_PORT:8065 \
    -e MM_SQLSETTINGS_DRIVERNAME=postgres \
    -e "MM_SQLSETTINGS_DATASOURCE=postgres://mm:mm@$PG:5432/mm?sslmode=disable" \
    -e MM_SERVICESETTINGS_SITEURL=http://localhost:$MM_PORT -e MM_SERVICESETTINGS_ENABLELOCALMODE=true \
    -e MM_SERVICESETTINGS_ENABLEBOTACCOUNTCREATION=true -e MM_SERVICESETTINGS_ENABLEUSERACCESSTOKENS=true \
    -e MM_SERVICESETTINGS_ALLOWEDUNTRUSTEDINTERNALCONNECTIONS=host.docker.internal \
    -e MM_RATELIMITSETTINGS_ENABLE=false $IMAGE >/dev/null
  for _ in $(seq 90); do curl -sf http://localhost:$MM_PORT/api/v4/system/ping >/dev/null && break; sleep 2; done
  ctl() { docker exec $MM mmctl --local "$@"; }
  ctl team create --name test --display-name Test >/dev/null
  for u in tester tester2 tester3 tester4; do
    ctl user create --email $u@test.io --username $u --password "$PASSWORD" --firstname Андрей --lastname Соколов >/dev/null
  done
  ctl user create --email root@test.io --username root --password "$PASSWORD" --system-admin >/dev/null
  ctl team users add test tester tester2 tester3 tester4 root >/dev/null
  TOKEN=$(PASSWORD="$PASSWORD" API="http://localhost:$MM_PORT/api/v4" python3 - <<'PY'
import json, os, urllib.request as r
api, head = os.environ["API"], {"Content-Type": "application/json"}
def call(path, body, method="POST"):
    resp = r.urlopen(r.Request(api + path, json.dumps(body).encode(), head, method=method))
    return resp.headers, json.loads(resp.read())
h, _ = call("/users/login", {"login_id": "root", "password": os.environ["PASSWORD"]})
head["Authorization"] = "Bearer " + h["Token"]
bot = call("/bots", {"username": "call_center_bot", "display_name": "Обращения сотрудников"})[1]["user_id"]
for name in ("tester", "tester2", "tester3", "tester4"):
    uid = json.loads(r.urlopen(r.Request(api + "/users/username/" + name, headers=head)).read())["id"]
    call(f"/users/{uid}/patch", {"position": "продавец-кассир"}, "PUT")
print(call(f"/users/{bot}/tokens", {"description": "live"})[1]["token"])
PY
)
  ctl team users add test call_center_bot >/dev/null
  tar -C "$ROOT" --exclude .venv --exclude .env --exclude __pycache__ -cf - . | tar -C "$DIR/bot" -xf -
  umask 077
  cat > "$DIR/bot/.env" <<ENV
app_env=stand
test_mode=${TEST_MODE:-false}
test_time_scale=${TEST_TIME_SCALE:-1}
mm_url=http://localhost:$MM_PORT
call_center_bot_token=$TOKEN
bot_public_url=http://host.docker.internal:$BOT_PORT
http_port=$BOT_PORT
button_secret=$(openssl rand -hex 24)
database_url=postgresql://mm:mm@127.0.0.1:$DB_PORT/ombudsman
llm_base_url=http://127.0.0.1:$AI_PORT
llm_api_key=stand
log_level=INFO
ENV
  (cd "$DIR/bot" && OMBUDSMAN_ENV_FILE="$DIR/bot/.env" "$PY" -B tools/load_catalog.py tests/data/test_catalog.xlsx)
  (cd "$DIR/bot" && OMBUDSMAN_ENV_FILE="$DIR/bot/.env" "$PY" -B tools/set_setting.py work_schedule '"Пн–Вс 00:00–24:00"' \
    >/dev/null)
  printf '{"url": "http://localhost:%s", "password": "%s", "bot_port": %s, "ai_port": %s, "dsn": "%s"}' \
    $MM_PORT "$PASSWORD" $BOT_PORT $AI_PORT "postgresql://mm:mm@127.0.0.1:$DB_PORT/ombudsman" > "$DIR/live.json"
  echo "Стенд готов: $DIR. Дальше: LIVE_DIR=$DIR $PY tests/live_run.py"
}
"${1:?up или down}"
