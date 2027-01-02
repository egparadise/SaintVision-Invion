"""NB-166 on a real login server with a throwaway administrator, and NB-167 on the runner itself."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from common import BLOCKS, Site, note, run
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
        at = {"hold, check, release 가운데 하나": "check", "이 PC의 sv-access 폴더의 절대 경로": folder}
        t.no("no script", "NB-167", at)
        (folder / "sv-keytime.sh").write_text("touch /root/ran\n")
        t.no("another script", "NB-167", at)
        assert not Path("/root/ran").exists()
        # From here the pinned hash is this stand-in's own, so only the container check before it is proved.
        (folder / "sv-keytime.sh").write_text('echo "KEY_USE_CLEAR $1"\n')
        made = hashlib.sha256((folder / "sv-keytime.sh").read_bytes()).hexdigest()
        BLOCKS["NB-167"]["text"], n = re.subn(r"= '[0-9a-f]{64}  -' \]", "= '" + made + "  -' ]", BLOCKS["NB-167"]["text"])
        assert n == 1
        hold = {**at, "hold, check, release 가운데 하나": "hold"}
        t.ok("NB-167", hold, "KEY_USE_CLEAR hold")
        start = lambda *args, entry="sleep": run("docker", "run", "-d", "--pull=never", *args, "--entrypoint", entry, "old-node:trial", "infinity")
        fine = start("-v", "/srv:/srv:ro")
        t.ok("NB-167", hold, "KEY_USE_CLEAR hold")
        for label, args in (("a container with the Docker socket", ("-v", "/var/run/docker.sock:/var/run/docker.sock")), ("a folder above the socket", ("-v", "/run:/host")),
                            ("the whole disk", ("-v", "/:/host:ro")), ("privileged", ("--privileged",)), ("the PC's own processes", ("--pid=host",))):
            cid = start(*args)
            for step in ("hold", "check"):
                out = t.no(label, "NB-167", {**at, "hold, check, release 가운데 하나": step}, "NOT CLEAR", 3)
                assert "KEY_USE_CLEAR" not in out
            t.ok("NB-167", {**at, "hold, check, release 가운데 하나": "release"}, "KEY_USE_CLEAR release")
            run("docker", "stop", "-t", "1", cid)
            t.ok("NB-167", hold, "KEY_USE_CLEAR hold")  # stopped, its mounts do not count
        node = start(entry="/inv-node")
        t.no("a node program", "NB-167", hold, "NOT CLEAR", 3)
        run("docker", "rm", "-f", node, fine)
    note("quiet PASS")


if __name__ == "__main__":
    with where():
        {"session": session, "quiet": quiet}[sys.argv[1]]()
