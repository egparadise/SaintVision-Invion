"""The temporary acceptance address through the administrator's login inside the login server: NB-200t, 264, 71, 72, 81, 166.
A real Keycloak 26.8.4 with its own TLS. NB-70's comparison of the tool folder is a stand-in here."""
import base64
import hashlib
import json
import os
from pathlib import Path

import shutil
import subprocess
import time

from common import PRIVATE, Site, block, note, run
from terminal import where

IMAGE = "quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
HOST, REALM, ADMIN, WATCH = "login.example.test", "synthetic", "boss", "watcher"
OWN, PC5, TEMP = "https://portal.example.test/callback", "https://127.0.0.1:18443/callback", "http://127.0.0.1:3005/callback"
D, NB = Path("/root/sv-login-admin"), "NB-264"
F = D / "kcadm"
KC = "/opt/keycloak/bin/kcadm.sh"
SAVED = "/opt/keycloak/.keycloak/kcadm.config"


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
    secret, second = os.urandom(20).hex(), os.urandom(20).hex()
    work = Path("/srv/login-test")
    work.mkdir(mode=0o755)
    run("docker", "pull", "-q", IMAGE)
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=synthetic ca", "-keyout", f"{work}/ca.key", "-out", f"{work}/ca.crt")
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + HOST, "-keyout", f"{work}/tls.key", "-out", f"{work}/tls.csr")
    (work / "ext").write_text(f"subjectAltName=DNS:{HOST}\n")
    run("openssl", "x509", "-req", "-in", f"{work}/tls.csr", "-CA", f"{work}/ca.crt", "-CAkey", f"{work}/ca.key", "-CAcreateserial", "-days", "2", "-extfile", f"{work}/ext", "-out", f"{work}/tls.crt")
    keytool = shutil.which("keytool") or str(sorted(Path("/usr/lib/jvm").glob("*/bin/keytool"))[0])
    run(keytool, "-importcert", "-noprompt", "-storetype", "JKS", "-alias", "issuer", "-file", f"{work}/ca.crt", "-keystore", f"{work}/public.jks", "-storepass", "public-only")
    for name in ("tls.key", "tls.crt", "public.jks"):
        (work / name).chmod(0o644)
    cid = run("docker", "run", "-d", "--add-host", HOST + ":127.0.0.1", "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=" + ADMIN, "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=" + secret,
              "-v", f"{work}/tls.crt:/tls/tls.crt:ro", "-v", f"{work}/tls.key:/tls/tls.key:ro", "-v", f"{work}/public.jks:/run/public.jks:ro",
              IMAGE, "start-dev", "--https-port=8443", "--https-certificate-file=/tls/tls.crt", "--https-certificate-key-file=/tls/tls.key", f"--hostname=https://{HOST}:8443")

    def seen(user, word, *commands):
        """A separate login with its own file, gone again afterwards: what the test itself does or looks at."""
        config = "/tmp/" + user + ".config"
        out = []
        try:
            for args in (["config", "truststore", "--trustpass", "public-only", "/run/public.jks"],
                         ["config", "credentials", "--server", f"https://{HOST}:8443", "--realm", "master", "--user", user, "--password", word], *commands):
                out.append(run("docker", "exec", cid, KC, *args, "--config", config))
        finally:
            subprocess.run(["docker", "exec", cid, "rm", "-f", config], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return out[2:]

    for n in range(60):
        try:
            seen(ADMIN, secret)
            break
        except subprocess.CalledProcessError:
            assert n < 59, "the login server did not start"
            time.sleep(2)
    seen(ADMIN, secret, ["create", "realms", "-s", "realm=" + REALM, "-s", "enabled=true"],
         *(["create", "clients", "-r", REALM, "-s", "clientId=" + c, "-s", "publicClient=true", "-s", "standardFlowEnabled=true", "-s", f'redirectUris=["{OWN}","{PC5}"]'] for c in ("sv-portal", "other")),
         ["create", "users", "-r", "master", "-s", "username=" + WATCH, "-s", "enabled=true", "-s", "email=w@example.test", "-s", "emailVerified=true", "-s", "firstName=w", "-s", "lastName=w"],
         ["set-password", "-r", "master", "--username", WATCH, "--new-password", second],
         ["add-roles", "-r", "master", "--uusername", WATCH, "--rolename", "admin"])

    def clients():
        rows = json.loads(seen(WATCH, second, ["get", "clients", "-r", REALM])[0])
        return {r["clientId"]: r for r in rows if r["clientId"] in ("sv-portal", "other")}

    def saved():
        return subprocess.run(["docker", "exec", cid, "test", "-e", SAVED], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0

    first = clients()
    assert first["sv-portal"]["redirectUris"] in ([OWN, PC5], [PC5, OWN])
    uid, foreign = first["sv-portal"]["id"], first["other"]["id"]
    tools = Path("/opt/saintvision/acceptance")
    tools.mkdir(mode=0o700)
    source = base64.b64decode(Path(__file__).with_name("callback.b64").read_bytes())
    assert hashlib.sha256(source).hexdigest() == "45ff6f0175a63830cbdbf375bb838c7dbabc25b9f2ea81ee49264bfe7132b7a9"
    assert hashlib.sha256(source).hexdigest() == "45ff6f0175a63830cbdbf375bb838c7dbabc25b9f2ea81ee49264bfe7132b7a9"
    (tools / "callback.py").write_bytes(source)
    t = Site(pc3=True, hide=[secret, second, cid, REALM], login=True)
    assert PRIVATE.is_dir()
    t.paste(f"export AC={tools}; ac_guard() {{ [ -O \"$AC\" ]; }}; export S0_LOGIN_HOST={HOST} S0_LOGIN_PORT=8443; export S0_LOGIN_ID={cid}")
    values = {"승인한 영역 이름": REALM, "공식 kcadm.sh 절대 경로": str(F)}

    def who(box=cid, realm=REALM):
        return [("로그인 서버 컨테이너 번호: ", box + "\r"), ("영역 이름: ", realm + "\r")]

    def login():
        text = block("NB-200t")
        assert text.count("\ns2_checked login-read\n") == 1  # left out when only the login is needed, as its document says
        code, out, _ = t.paste(text.replace("\ns2_checked login-read\n", "\n"), say=[*who(), ("영역 번호: ", "synthetic-realm\r"), ("소유자 번호: ", "0" * 8 + "-0000-0000-0000-" + "0" * 12 + "\r"), ("관리자 로그인 이름: ", ADMIN + "\r"), ("Enter password:", secret + "\r")])
        assert code == 0 and saved(), (code, out[-600:])
        note("OK", "NB-200t", "login only")

    def place(**kw):
        return t.ok(NB, {"place 또는 remove": "place"}, "ADMIN_CLI_READY " + str(F), say=who(), **kw)

    def remove():
        t.ok(NB, {"place 또는 remove": "remove"}, "ADMIN_CLI_REMOVED")
        assert not os.path.lexists(D)

    def no(label, wanted, **kw):
        out = t.no(label, NB, {"place 또는 remove": "place"}, wanted, **{"say": who(), **kw})
        return out

    def logout():
        # A block of its own shows the container's number only as a blank: nothing of it reaches the screen but the echo of the paste.
        t.hide = [secret, second]
        t.ok("NB-166", {"로그인 서버 컨테이너 번호 64자": cid, "관리자 로그인 이름": ADMIN}, "ADMIN_SESSION_CLEARED")
        t.hide = [secret, second, cid, REALM]
        assert not saved()

    def acceptance(name, wanted, **kw):
        t.hide = [secret, second, cid]
        try:
            return t.ok(name, values, wanted, **kw)
        finally:
            t.hide = [secret, second, cid, REALM]

    def refused(label, *args, body=None, word="COMMAND"):
        r = subprocess.run([str(F), *args], input=body, capture_output=True, timeout=60, **({} if body is not None else {"stdin": subprocess.DEVNULL}))
        assert r.returncode and not r.stdout and r.stderr.decode().startswith("STOP ADMIN CLI " + word) and len(r.stderr.splitlines()) == 1, (label, r.returncode, r.stderr[-300:])
        note("REFUSED", "the placed file,", label, r.returncode)

    remove()  # nothing there: the same answer
    no("nobody logged in", "STOP ADMIN CLI READ")
    assert not os.path.lexists(D)
    login()
    no("the realm of the administrators", "번호나 영역 이름", say=who(realm="master"))
    no("another number than the checked one", "STOP LOGIN HOST OR ID", say=who(box="0" * 64))
    other = run("docker", "inspect", "--format", "{{.Id}}", "saintvision-postgres")
    t.paste(f"S0_LOGIN_ID={other}")
    no("a container of another image", "STOP ADMIN CLI CONTAINER OR IMAGE", say=who(box=other))
    t.paste(f"S0_LOGIN_ID={cid}")
    assert not os.path.lexists(D)
    assert "TEMP_CALLBACK 0" in place()
    s = F.lstat()
    assert (oct(D.stat().st_mode), oct(s.st_mode), s.st_uid, s.st_gid) == ("0o40700", "0o100700", 0, 0) and secret not in F.read_text()
    kept = F.read_bytes()
    no("already placed", "앞에서 놓은 것이 남아")
    assert F.read_bytes() == kept
    acceptance("NB-71", "callback absent verified")
    get = ["get", "clients", "-q", "clientId=sv-portal", "--fields", "id,clientId,publicClient,standardFlowEnabled,redirectUris", "-r", REALM]
    put = ["update", "clients/" + uid, "-f", "-", "-r", REALM]
    asked = subprocess.run([str(F), *get], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert asked.returncode == 0 and not asked.stderr and json.loads(asked.stdout)[0]["id"] == uid

    def lists(*uris):
        return json.dumps({"redirectUris": list(uris)}).encode()
    for label, args in {"no command": [], "users": ["get", "users", "-r", REALM], "another client": [x.replace("sv-portal", "other") for x in get], "another realm": [*get[:-1], "master"],
                        "all fields": get[:4] + get[6:], "another settings file": [*get, "--config", "/tmp/x"], "another server": [*get, "--server", "https://example.test"], "a password": [*get, "--password", "x"],
                        "login": ["config", "credentials"], "create": ["create", "clients", "-f", "-", "-r", REALM], "delete": ["delete", "clients/" + uid, "-r", REALM],
                        "a deeper path": ["update", "clients/" + uid + "/../../users", "-f", "-", "-r", REALM], "a setting beside it": [*put, "-s", "enabled=false"]}.items():
        refused(label, *args)
    for label, body in {"another setting": json.dumps({"redirectUris": [OWN, TEMP], "enabled": False}).encode(), "the same key twice": b'{"redirectUris":[],"redirectUris":["' + OWN.encode() + b'"]}', "no JSON": b"x", "empty": b"",
                        "a word instead of a list": b'{"redirectUris":"' + TEMP.encode() + b'"}', "an address twice": lists(OWN, PC5, TEMP, TEMP)}.items():
        refused(label, *put, body=body, word="BODY")
    for label, args, body in (("another address", put, lists(OWN, PC5, "https://elsewhere.example.test/")), ("another address with it", put, lists(OWN, PC5, TEMP, "https://elsewhere.example.test/")), ("its own address away", put, lists(PC5, TEMP)),
                              ("the PC5 address away", put, lists(OWN, TEMP)), ("nothing to change", put, lists(OWN, PC5)), ("the other client's number", ["update", "clients/" + foreign, *put[2:]], lists(OWN, PC5, TEMP))):
        refused(label, *args, body=body, word="CHANGE")
    assert clients() == first
    acceptance("NB-72", "callback present verified", target="sv-portal")
    now = clients()
    assert sorted(now["sv-portal"]["redirectUris"]) == sorted([OWN, PC5, TEMP]) and now["other"] == first["other"]
    assert {k: v for k, v in now["sv-portal"].items() if k != "redirectUris"} == {k: v for k, v in first["sv-portal"].items() if k != "redirectUris"}
    remove()
    logout()
    no("after the logout", "STOP ADMIN CLI READ")
    assert not os.path.lexists(D)

    login()
    assert "TEMP_CALLBACK 1" in place()
    acceptance("NB-81/2", "callback absent verified", target="sv-portal")
    assert clients() == first
    logout()  # the file is still there, as after a refused remove
    r = subprocess.run([str(F), *get], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert r.returncode and not r.stdout and r.stderr.startswith(b"STOP ADMIN CLI READ"), r.returncode
    note("REFUSED", "the placed file, after the logout", r.returncode)
    run("docker", "stop", cid)
    refused("a stopped login server", *get, word="CONTAINER OR IMAGE")
    remove()

    D.mkdir(mode=0o700)  # the power went while it was written
    (D / ".kcadm.new").write_bytes(kept[:9])
    no("half a file", "앞에서 놓은 것이 남아")
    remove()
    D.mkdir(mode=0o700)
    (D / "kcadm").write_text("#!/bin/sh\n")
    t.no("somebody else's file", NB, {"place 또는 remove": "remove"}, "이 블록의 것이 아닙니다")
    (D / "kcadm").write_bytes(kept)
    (D / "more").write_text("x")
    t.no("one file more", NB, {"place 또는 remove": "remove"}, "만들지 않은 것이 있습니다")
    assert F.read_bytes() == kept and (D / "more").exists()
    shutil.rmtree(D)
    D.symlink_to(work)
    t.no("a link", NB, {"place 또는 remove": "remove"}, "만든 모양이 아닙니다")
    assert (work / "ca.crt").exists()
    D.unlink()
    t.close()
    note("admin PASS")


with where():
    main()
