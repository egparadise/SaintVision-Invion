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


def quiet():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    with Site() as t:
        # The approved script stays outside this public branch; only the block's own refusals are proved.
        folder = Path("/root/sv-access")
        folder.mkdir(mode=0o700)
        at = {key: value for key, value in zip(re.findall(r"^[A-Z]+='<([^>]*)>'", __import__("terminal").BLOCKS["NB-167"]["text"], re.M), ("check", folder))}
        t.no("no script", "NB-167", at)
        (folder / "sv-keytime.sh").write_text("touch /root/ran\n")
        t.no("another script", "NB-167", at)
        assert not Path("/root/ran").exists()
    note("quiet PASS")


if __name__ == "__main__":
    with where():
        {"session": session, "quiet": quiet}[sys.argv[1]]()
