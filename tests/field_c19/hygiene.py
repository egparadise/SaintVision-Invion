"""NB-166 on a real login server with a throwaway administrator, and NB-167 on the runner itself."""
import os
import re
import secrets
import subprocess
import sys
import time

from common import Site, note, run
from terminal import where

ID, ADMIN = "로그인 서버 컨테이너 번호 64자", "관리자 로그인 이름"
KC = "/opt/keycloak/bin/kcadm.sh"


def login(cid, password, config):
    for _ in range(60):
        got = subprocess.run(["docker", "exec", "-e", "KC_CLI_PASSWORD=" + password, cid, KC, "config", "credentials", "--config", config, "--server",
                              "http://localhost:8080", "--realm", "master", "--user", "synthetic-admin"], capture_output=True, stdin=subprocess.DEVNULL)
        if not got.returncode:
            return
        time.sleep(3)
    raise AssertionError("no administrator login")


def works(cid, config):
    return not subprocess.run(["docker", "exec", cid, KC, "get", "serverinfo", "--fields", "systemInfo", "--config", config],
                              capture_output=True, stdin=subprocess.DEVNULL).returncode


def session():
    password = secrets.token_hex(16)
    cid = subprocess.run(["docker", "run", "-d", "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=synthetic-admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD",
                          "quay.io/keycloak/keycloak:26.4.7", "start-dev"], env=dict(os.environ, KC_BOOTSTRAP_ADMIN_PASSWORD=password),
                         check=True, capture_output=True, stdin=subprocess.DEVNULL).stdout.decode().strip()
    saved, other = "/opt/keycloak/.keycloak/kcadm.config", "/tmp/other.config"
    login(cid, password, saved)
    login(cid, password, other)
    assert works(cid, saved) and works(cid, other)
    values = {ID: cid, ADMIN: "synthetic-admin"}
    with Site(hide=[password]) as t:
        t.no("another name", "NB-166", {**values, ADMIN: "nobody"}, "아무것도 지우지 않았습니다", 2)
        assert works(cid, saved)
        t.ok("NB-166", values, "ADMIN_SESSION_CLEARED")
        assert not works(cid, other)
        note("OK the other saved login of the same administrator ended too")
        t.no("nothing saved", "NB-166", values, "접속 정보가 없습니다", 3)
        login(cid, password, saved)
        t.ok("NB-166", values, "ADMIN_SESSION_CLEARED")
    assert run("docker", "inspect", "--format", "{{.State.Running}} {{.RestartCount}}", cid) == "true 0"
    note("session PASS")


def overlap():
    """NB-179 on requests and batches in the product's format."""
    import json
    from datetime import datetime, timedelta, timezone
    from common import PRIVATE
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%SZ")
    with Site(pc3=True) as t:
        request, bundle = PRIVATE / "request.json", PRIVATE / "bundle"
        bundle.mkdir(exist_ok=True)

        def give(channels, seconds, *, made=None, batch=None, nodes=None):
            made = made or now - timedelta(minutes=30)
            body = dict(overlapSeconds=seconds, created=stamp(made), expires=stamp(made + timedelta(hours=4)),
                        nodes={f"n{i}": dict(channel=c) for i, c in enumerate(channels)})
            request.write_text(json.dumps(dict(request=body, source="x")))
            if batch:
                (bundle / "batch.json").write_text(json.dumps(dict(createdAt=stamp(now), overlapExpiresAt=stamp(now + timedelta(seconds=batch)),
                                                                   nodes=[dict(nodeId=n) for n in (nodes or body["nodes"])])))
            return {"이번 갱신의 request.json 절대 경로": request, "none 또는 묶음 폴더의 절대 경로": bundle if batch else "none"}
        out = t.ok("NB-179", give([1] * 5, 14400), "OVERLAP_OK 첫 갱신 14400초")
        assert "자리를 비우지 않습니다" in out and "설치의 마지막 시각" in out
        t.ok("NB-179", give([2] * 5, 21600), "OVERLAP_OK 둘째 이후 갱신 21600초")
        out = t.ok("NB-179", give([2, 2, 2, 3], 21600, batch=21600), "마감의 마지막 시각")
        end = (now + timedelta(hours=6)).strftime("%m-%d %H:%M:%S UTC")
        assert end in out and (now + timedelta(hours=3, minutes=30)).strftime("%m-%d %H:%M:%S UTC") in out
        t.no("six hours for the first", "NB-179", give([1] * 5, 21600), "새 요청을 만듭니다")
        t.no("four hours for the second", "NB-179", give([2] * 5, 14400), "새 요청을 만듭니다")
        t.no("a batch with another overlap", "NB-179", give([2] * 5, 21600, batch=14400), "설치를 시작하지 않습니다")
        t.no("a batch of other nodes", "NB-179", give([2] * 5, 21600, batch=21600, nodes=["n0"]), "노드가 요청과 다릅니다")
        t.no("an old request", "NB-179", give([2] * 5, 21600, made=now - timedelta(hours=5)), "요청이 끝났습니다")


def quiet():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    overlap()
    with Site() as t:
        out = t.no("a normal server", "NB-167", (), "키를 쓰지 마세요", 3)
        for _ in range(4):
            units = sorted(set(re.findall(r": (\S+\.(?:service|timer))", out)))
            note("FOUND", *units, *re.findall(r"(?:프로그램|포트|로그인): .*", out))
            for unit in units:  # the operator does this by hand; here the runner is thrown away
                subprocess.run(["systemctl", "stop", unit, unit.replace(".service", ".socket")], capture_output=True, stdin=subprocess.DEVNULL)
            code, out, _ = t.paste(__import__("terminal").block("NB-167"))
            if not code:
                break
        assert code == 0 and "KEY_USE_CLEAR" in out, out[-900:]
        note("OK NB-167")
        run("systemctl", "start", "cron.service")
        t.no("cron started again", "NB-167", (), "cron", 3)
    note("quiet PASS")


if __name__ == "__main__":
    with where():
        {"session": session, "quiet": quiet}[sys.argv[1]]()
