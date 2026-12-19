#!/bin/sh
set -eu
id=$(docker run -d --network none --mount type=volume,destination=/data \
    -e BACKLOG_URL=https://backlog.test -e BACKLOG_DATA_COUNTRY=Test \
    -e BACKLOG_STEAM_IDS=76561198000000001 -e STEAM_API_KEY=offline -e PORT=8081 "$1")
trap 'docker rm -fv "$id" >/dev/null' EXIT
docker exec -i "$id" python - <<'PY' || { docker logs "$id"; exit 1; }
from http.client import HTTPConnection
from pathlib import Path
from time import sleep

def get(path, host="backlog.test"):
    conn = HTTPConnection("127.0.0.1", 8081, timeout=3)
    conn.request("GET", path, headers={"Host": host})
    response = conn.getresponse()
    return response.status, response.read()

for _ in range(60):
    try:
        assert get("/healthz", "healthcheck.railway.app") == (200, b"ok")
        break
    except ConnectionRefusedError:
        sleep(.5)
else:
    raise SystemExit("Server did not start")
assert get("/backlog")[0] == 303
assert get("/login", "other.test")[0] == 400
assert "Войти через Steam" in get("/login")[1].decode()
assert get("/static/app.css")[0] == 200
assert Path("/data/backlog.db").stat().st_uid == 10001
assert not Path("/app/.env").exists()
PY
