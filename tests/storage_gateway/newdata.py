"""NB-231 as S1 pastes it: the new storage and database this whole run then uses. The stopped old stack is synthetic."""
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from common import PRIVATE, Site, note, run
from pg_full_schema import upgrade

PROJECT, OUT = "svc", PRIVATE / "new-data"
MINIO = "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
NGINX = "nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"


def main():
    epoch, old = str(uuid4()), Path("/var/lib/sv-old-stack")
    image = lambda name: run("docker", "image", "inspect", "--format", "{{.Id}}", name)
    made = [run("docker", "create", "--name", f"old-{n}", "--network", "none", "--entrypoint", "sleep", NGINX, "900") for n in range(1, 8)]
    old.mkdir(mode=0o700)
    (old / "record").write_text("".join(i + "|synthetic\n" for i in made) + f"MARK|0074 {epoch}\n")
    (old / "record").chmod(0o600)
    values = {"새 Compose 프로젝트 이름": PROJECT, "새로 만들 자료 폴더의 절대 경로. 부모는 root 소유 0700": OUT, "승인된 postgres:16-alpine 이미지의 sha256: ID": image("postgres:16-alpine"),
              "승인된 저장소 이미지. 저장소@sha256:64자": MINIO, "승인된 nginx 이미지의 sha256: ID. 적재됐는지만 봄": image(NGINX), "새 DB 볼륨 이름": "first-pg", "새 저장소 볼륨 이름": "first-minio",
              "S4에서 만들 API 설정 볼륨 이름": "first-api", "S4에서 만들 worker 설정 볼륨 이름": "first-worker"}
    step = "check 또는 up"
    with Site(pc3=True) as t:
        run("docker", "start", "old-1")
        t.no("an old server still runs", "NB-231", {step: "up", **values}, "옛 서버가 아직 켜져 있습니다", 3)
        run("docker", "stop", "-t", "0", "old-1")
        t.ok("NB-231", {step: "check", **values}, "NEW_DATA_CAN_START")
        assert not OUT.exists()
        t.ok("NB-231", {step: "up", **values}, "NEW_DATA_READY", limit=240)
        was = run("docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}", "saintvision-postgres", "saintvision-minio")
        t.ok("NB-231", {step: "up", **values}, "NEW_DATA_READY", limit=240)
        assert was == run("docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}", "saintvision-postgres", "saintvision-minio")
    run("docker", "rm", *made)
    # The database as S1 leaves it, in short: the schema and the epoch of the old one. Moving its rows (NB-229) is not part of this check.
    base = dict(line.split("=", 1) for line in (OUT / "server.env").read_text().splitlines())
    fresh = make_conninfo(host="127.0.0.1", port=5432, dbname="saintvision", user="postgres", password=base["POSTGRES_PASSWORD"])
    upgrade(fresh)
    with psycopg.connect(fresh) as c:
        c.execute("INSERT INTO inv.control_epoch VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
    with Site(pc3=True) as t:
        t.ok("NB-233", {"NB-231이 만든 server.env의 절대 경로": OUT / "server.env"}, "NEW_LOGINS_READY")
    note("NB-231 made the storage and the database that the rest of this run uses")


if __name__ == "__main__":
    main()
