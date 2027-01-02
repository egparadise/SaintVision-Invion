"""NB-273a and NB-274 pasted into a real Windows PowerShell 5.1 window, with the approved transfer tool and Windows' own ssh.exe.
PC2 and PC3 are two more profiles on this machine: an SSH server on 127.0.0.1 and 127.0.0.2 hands each connection to that tool's own serving side. PC2 signs with the product."""
import base64
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading

import paramiko

from boot_windows import paste
from first_read_windows import key
from keys_windows import REPO, TRUST, own_files
from papers_case import TENANT, Fleet, locked, phrase, r

TEMP = Path(os.environ["RUNNER_TEMP"]) / "first read"
PY, JOB, CURRENT, STEP = "승인된 Python의 절대 경로", "PC3 화면에서 적은 작업 번호", "PC3 화면에서 적은 currentSHA256 64자", "request, confirm, issue, import 가운데 하나"
HOMES = {s: Path(os.environ["USERPROFILE"]) / ("other-" + s) for s in ("node2", "node3")}
HASH = "Retype SHA256 from source screen: "


class End(paramiko.ServerInterface):
    def __init__(self, side):
        self.side, self.ran = side, threading.Event()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, given):
        return paramiko.AUTH_SUCCESSFUL if username == "sv-issue" and given.asbytes() == self.side.client else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        if command.decode() != "sudo -n /opt/saintvision/issuance-transfer-" + self.side.slot:
            return False
        self.ran.set()
        return True


class Side:
    def __init__(self, slot, address, host, client):
        self.slot, self.host, self.client, self.calls = slot, host, client, 0
        self.listener = socket.create_server((address, 22))
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            link, _ = self.listener.accept()
            self.calls += 1
            threading.Thread(target=self.serve, args=(link,), daemon=True).start()

    def serve(self, link):
        way = paramiko.Transport(link)
        try:
            way.add_server_key(self.host)
            end = End(self)
            way.start_server(server=end)
            channel = way.accept(20)
            if not channel or not end.ran.wait(20):
                return
            home = HOMES[self.slot]
            tool = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("papers_serve.py")), str(home / "SaintVisionIssuance"), self.slot],
                                    env=dict(os.environ, USERPROFILE=str(home)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            def feed():
                while data := channel.recv(65536):
                    tool.stdin.write(data)
                    tool.stdin.flush()
                tool.stdin.close()
            threading.Thread(target=feed, daemon=True).start()
            while data := tool.stdout.read1(65536):
                channel.sendall(data)
            code = tool.wait(30)
            if code:
                print("SERVER", self.slot, tool.stderr.read().decode(errors="replace")[-300:], flush=True)
            channel.send_exit_status(code)
            channel.close()
            way.join(5)
        except (paramiko.SSHException, EOFError, OSError):
            pass
        finally:
            way.close()


def private(path):
    path.mkdir()
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", "$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; icacls '" + str(path) + "' /inheritance:r /grant:r \"*${me}:(OI)(CI)F\" | Out-Null"], check=True)


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    TEMP.mkdir()
    fleet, secret = Fleet(), phrase()
    homes = {"node5": TRUST, **{s: h / "SaintVisionIssuance" for s, h in HOMES.items()}}
    for slot, top in homes.items():
        if slot != "node5":
            private(top.parent)
        private(top)
        for part in ("tools", "deploy/lan"):
            shutil.copytree(REPO / part, top / "product" / part)
        for file in Path(os.environ["GITHUB_WORKSPACE"], "custody").glob("*.py"):
            if file.name.startswith("owner_") or file.name == "issuance_transfer.py":
                shutil.copyfile(file, top / file.name)
        (top / "issuance/exchange").mkdir(parents=True)
        fleet.public(top / "issuance")
        if slot == "node3":
            (top / "issuance/renewal-ca.pem").write_bytes(fleet.ca)
        else:
            (top / "issuance/regular").mkdir()
    (TRUST / "bootstrap").mkdir()
    (TRUST / "bootstrap/encrypted.key").write_bytes(locked(fleet.owner, secret))
    sides, table, raw = {}, {}, lambda path: Path(str(path) + ".pub").read_text().split()
    mine = key("mine")
    for slot, address in (("node2", "127.0.0.1"), ("node3", "127.0.0.2")):
        host = key("host-" + slot)
        known = TRUST / ("known-" + slot)
        known.write_bytes(("sv-" + slot + " " + " ".join(raw(host)[:2]) + " trial\n").encode())
        table[slot] = dict(host=address, port=22, user="sv-issue", alias="sv-" + slot, knownHosts=str(known), identity=str(mine))
        sides[slot] = Side(slot, address, paramiko.Ed25519Key.from_private_key_file(str(host)), base64.b64decode(raw(mine)[1]))
    (TRUST / "issuance-transfer.json").write_bytes(r.canonical(table))
    regular = TRUST / "issuance/regular"
    home, ex = regular / TENANT, TRUST / "issuance/exchange"
    op, request, now = fleet.request(age=0)

    def tree():
        return sorted((p.relative_to(TRUST).as_posix(), p.read_bytes() if p.is_file() else b"") for p in (TRUST / "issuance").rglob("*"))

    def pin(a=op, b=now):
        return {PY: sys.executable, JOB: a, CURRENT: b}

    def step(name, a=op):
        return {PY: sys.executable, STEP: name, JOB: a}

    def no(block, label, values, said, answers=(), calls=None):
        before, called = tree(), sum(s.calls for s in sides.values())
        code, out = paste(block, values, answers)
        flat = out.replace("\r\n", "")
        assert code and said in flat and "CURRENT_READY" not in flat and "RENEWAL_STEP_OK " not in flat and tree() == before, (label, code, out[-1500:])
        assert calls is None or sum(s.calls for s in sides.values()) - called == calls, label
        print("REFUSED", block, label, flush=True)

    def ok(block, values, said, answers=()):
        code, out = paste(block, values, answers)
        flat = out.replace("\r\n", "")
        assert code == 0 and said in flat, (block, code, out[-1800:])
        print("OK", block, values.get(STEP, ""), flush=True)
        return flat
    no("NB-273a", "a hash in capitals", pin(b=now.upper()), "작업 번호와 해시를 확인하세요")
    no("NB-273a", "no tenant yet", pin(), "not exactly one tenant")
    home.mkdir()
    no("NB-273a", "no chain placed yet", pin(), "STOP")
    for top in (homes["node5"], homes["node2"]):
        (top / "issuance/regular" / TENANT).mkdir(exist_ok=True)
        (top / "issuance/regular" / TENANT / "ca.pem").write_bytes(fleet.ca)
    (regular / (TENANT[:-1] + "3")).mkdir()
    no("NB-273a", "two tenants", pin(), "not exactly one tenant")
    (regular / (TENANT[:-1] + "3")).rmdir()
    no("NB-274", "before the exchange folder", step("request"), "교환 폴더가 없습니다", calls=0)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(ex / op), str(home)], check=True, capture_output=True)
    no("NB-273a", "a junction as the exchange folder", pin(), "STOP")
    (ex / op).rmdir()
    for _ in range(2):
        ok("NB-273a", pin(), f"CURRENT_READY node5 {op} {now}")
    assert (home / "current.sha256").read_text() == now and not list(home.glob("*.part-*"))

    three, two = homes["node3"] / "issuance/exchange" / op, homes["node2"] / "issuance/exchange" / op
    three.mkdir()
    (three / "request.json").write_bytes(request)
    no("NB-274", "a step that is not one", step("sealed"), "빈칸을 확인하세요", calls=0)
    no("NB-274", "another hash typed", step("request"), "이 단계를 마치지 못했습니다", [(HASH, "0" * 64)])
    ok("NB-273a", pin(b="0" * 64), "CURRENT_READY")
    no("NB-274", "a request of another configuration", step("request"), "이 단계를 마치지 못했습니다")
    ok("NB-273a", pin(), "CURRENT_READY")
    tool = TRUST / "issuance_transfer.py"
    kept = tool.read_bytes()
    tool.write_bytes(kept + b"\n")
    no("NB-274", "a changed tool", step("request"), "승인된 파일과 다릅니다", calls=0)
    tool.write_bytes(kept)
    for _ in range(2):
        ok("NB-274", step("request"), "RENEWAL_STEP_OK request " + op, [(HASH, r.digest(request))])
    assert (ex / op / "request.json").read_bytes() == request
    asked = "Retype request SHA256: "
    no("NB-274", "another hash typed at the confirmation", step("confirm"), "이 단계를 마치지 못했습니다", [(asked, "0" * 64)])
    no("NB-274", "a wrong passphrase", step("confirm"), "이 단계를 마치지 못했습니다", [(asked, r.digest(request)), ("Key passphrase: ", "not this one")])
    out = ok("NB-274", step("confirm"), "RENEWAL_STEP_OK confirm " + op, [(asked, r.digest(request)), ("Key passphrase: ", secret)])
    proof = (ex / op / "approval.json").read_bytes()
    assert secret not in out and r.digest(proof) in out and "Leaf seconds 518400 Overlap seconds 14400" in out
    no("NB-274", "a second confirmation", step("confirm"), "이미 확인을 시작했습니다")
    shutil.move(ex / op / "approval.json", TEMP / "kept")  # the two may be on different drives
    no("NB-274", "a confirmation that is spent and lost", step("confirm"), "이미 확인을 시작했습니다")
    shutil.move(TEMP / "kept", ex / op / "approval.json")
    no("NB-273a", "another value after the confirmation", pin(b="0" * 64), "already confirmed with another value")

    def sign(good=True):
        assert (two / "request.json").read_bytes() == request and (two / "approval.json").read_bytes() == proof
        if not (two / "response.json").exists():
            code = "import sys; from pathlib import Path; sys.path[:0]=sys.argv[1:3]; import node_offline_renewal as r; from cryptography.hazmat.primitives import serialization as s; " \
                   "r.unlock=lambda p: s.load_pem_private_key(sys.stdin.buffer.read(),None); d=Path(sys.argv[3]); " \
                   "r.append(d/'response.json', r.authorize(r.TRUST,(d/'request.json').read_bytes(),(d/'approval.json').read_bytes(),None))"
            from cryptography.hazmat.primitives import serialization as s
            plain = fleet.issuer[0].private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption())
            subprocess.run([sys.executable, "-B", "-c", code, str(homes["node2"] / "product/tools"), str(homes["node2"] / "product/deploy/lan"), str(two)],
                           input=plain, env=dict(os.environ, USERPROFILE=str(HOMES["node2"])), check=True)
        return "GET" if good else "STOP"
    no("NB-274", "PC2 without its folder", step("issue"), "이 단계를 마치지 못했습니다")
    two.mkdir()
    (homes["node2"] / "issuance/regular" / TENANT / "current.sha256").write_text(now)
    no("NB-274", "the window stopped before GET", step("issue"), "이 단계를 마치지 못했습니다", [("After signing on PC2, type GET: ", lambda: sign(False))])
    answer = (two / "response.json").read_bytes()
    no("NB-274", "another hash typed for the result", step("issue"), "이 단계를 마치지 못했습니다", [("After signing on PC2, type GET: ", sign), (HASH, "0" * 64)])
    for _ in range(2):
        ok("NB-274", step("issue"), "RENEWAL_STEP_OK issue " + op, [("After signing on PC2, type GET: ", sign), (HASH, r.digest(answer))])
    assert (ex / op / "response.json").read_bytes() == answer == (two / "response.json").read_bytes()
    for _ in range(2):
        out = ok("NB-274", step("import"), "RENEWAL_STEP_OK import " + op)
    print("NOTE the recovery ledger is", "on hold" if "RECOVERY ON HOLD" in out else "checked", "here: its PC3 side runs on Linux only", flush=True)
    assert [(three / (n + ".json")).read_bytes() for n in ("request", "approval", "response")] == [request, proof, answer]
    later, _, value = fleet.request(channel=2)
    ok("NB-273a", pin(later, value), "CURRENT_READY node5 " + later)
    assert (home / "current.sha256").read_text() == value
    print("papers windows PASS", flush=True)


if __name__ == "__main__":
    main()
