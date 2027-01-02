"""NB-430, NB-431 and NB-432 in a real terminal: the papers of one stage are still the same at a later one, the old nodes are offline, the public keys are the written ones."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).parent))
from terminal import BLOCKS, Terminal, block, note  # noqa: E402

E = Path("/etc/saintvision")
T, BACK, REST, OLD, LIST = E / "node-transition-approval", Path("/root/backup"), Path("/root/restore"), Path("/root/legacy"), Path("/root/s3-material.sha256")
TENANT = "11111111-1111-4111-8111-111111111111"
run = lambda *a, **k: subprocess.run(list(map(str, a)), check=True, capture_output=True, text=True, **k).stdout


def put(path, raw=b"x"):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(raw)
    path.chmod(0o600)


def main():
    assert os.geteuid() == 0 and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    E.mkdir(mode=0o755, exist_ok=True)
    for n in range(1, 6):
        put(E / f"founding-public/node{n}.json", str(n).encode())
    put(BACK / "database.dump", os.urandom(3 << 20))
    put(REST / "result.json")
    put(REST / "witness.json")
    put(OLD / "ca with space.pem")
    put(E / "founding-evidence/sources.json", json.dumps(dict(restore=str(REST), legacy=str(OLD))).encode())
    with Terminal() as t:
        t.helper("NB-T0")
        t.helper("NB-T1", {"후보 저장소 폴더": Path.cwd(), "최종 승인 SHA 40자": run("git", "rev-parse", "HEAD").strip(), "비공개 작업 폴더": "/root"})

        def paste(nb, label, values, code, *wanted):
            got, out, _ = t.paste(block(nb, values), limit=90)
            if got != code or any(w not in out for w in wanted):
                note("FAIL", nb, label, got, out[-600:])
                raise AssertionError(label)
            note("REFUSED" if code else "OK", nb, label, got)
            return out
        m = lambda step, want="none", back=BACK: {"save 또는 check": step, "NB-162a가 만든 증거용 백업 폴더의 절대 경로": back, "check이면 save 때 종이에 적은 64자. save이면 none": want}
        link = OLD / "link"
        link.symlink_to("/etc/hostname")
        paste("NB-430", "a link among them", m("save"), 2, "링크나 특수 파일")
        assert not LIST.exists() and not list(Path("/root").glob(".s3-material.*"))
        link.unlink()
        BACK.chmod(0o770)
        paste("NB-430", "a folder others can change", m("save"), 2, "root만 바꿀 수 있는")
        BACK.chmod(0o700)
        out = paste("NB-430", "save", m("save"), 0, "S3_MATERIAL_SAVED 10 ")
        pin = hashlib.sha256(LIST.read_bytes()).hexdigest()
        assert pin in out and LIST.stat().st_mode & 0o777 == 0o600 and LIST.stat().st_nlink == 1
        paste("NB-430", "save once more", m("save"), 2, "이미 있습니다")
        assert hashlib.sha256(LIST.read_bytes()).hexdigest() == pin
        paste("NB-430", "check", m("check", pin), 0, "S3_MATERIAL_SAME 10 " + pin)
        paste("NB-430", "another number on the paper", m("check", "0" * 64), 3, "종이에 적은 값과")
        for label, path in (("a changed backup", BACK / "database.dump"), ("a changed public file", E / "founding-public/node3.json"), ("a changed old file", OLD / "ca with space.pem"), ("a changed result", REST / "result.json")):
            raw = path.read_bytes()
            path.write_bytes(raw + b"y")
            out = paste("NB-430", label, m("check", pin), 3, "S3 때와 다릅니다", str(path))
            assert hashlib.sha256(raw + b"y").hexdigest() not in out
            path.unlink()
            left = any(path.parent.iterdir())
            paste("NB-430", label + ", now gone", m("check", pin), 3 if left else 2, "S3 때와 다릅니다" if left else "빈 폴더")
            put(path, raw)
        put(E / "founding-public/extra")
        paste("NB-430", "one file more", m("check", pin), 3, "S3 때와 다릅니다", "extra")
        (E / "founding-public/extra").unlink()
        paste("NB-430", "check again", m("check", pin), 0, "S3_MATERIAL_SAME")

        run("docker", "run", "-d", "--name", "saintvision-postgres", "-e", "POSTGRES_PASSWORD=x", "postgres:16-alpine")
        sql = lambda s: run("docker", "exec", "saintvision-postgres", "psql", "-h", "127.0.0.1", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-Atc", s)
        for _ in range(60):
            try:
                sql("SELECT 1")
                break
            except subprocess.CalledProcessError:
                time.sleep(1)
        sql("CREATE SCHEMA inv; CREATE TABLE inv.nodes(tenant_id uuid, node_id text, status text, heartbeat_at timestamptz)")
        ids = ["nod_" + str(n) * 26 for n in range(1, 6)]
        for i in ids:
            sql(f"INSERT INTO inv.nodes VALUES('{TENANT}','{i}','offline',now()-interval '1 day')")
        sql(f"UPDATE inv.nodes SET heartbeat_at=NULL WHERE node_id='{ids[4]}'")
        sql(f"INSERT INTO inv.nodes VALUES('{TENANT[:-1]}2','{ids[0]}','online',now())")
        o = lambda n: {"DB 컨테이너의 전체 번호 또는 이름": "saintvision-postgres", "DB 이름": "postgres", "DB 관리자 이름": "postgres", "조직 UUID": TENANT, "퇴역할 옛 노드의 수. S0에서 적은 값": n}
        paste("NB-431", "all offline", o(5), 0, "OLD_NODES_OFFLINE 5 ", "555555 offline none")
        paste("NB-431", "one more than written", o(4), 3, "5대인데")
        for state in ("online", "draining", "quarantined"):
            sql(f"UPDATE inv.nodes SET status='{state}' WHERE tenant_id='{TENANT}' AND node_id='{ids[1]}'")
            paste("NB-431", "one is " + state, o(5), 3, "offline이 아닌", "222222 " + state)
        sql(f"UPDATE inv.nodes SET status='offline' WHERE tenant_id='{TENANT}'")
        run("docker", "stop", "-t", "3", "saintvision-postgres")
        paste("NB-431", "the database is off", o(5), 2, "노드 기록을 읽지 못했습니다")

        pins = {}
        for role, folder in dict(product="issuance", bootstrap="issuance", transfer="issuance", owner="approval-mode", operator=".").items():
            key = Path("/root/key.pem")
            run("openssl", "genpkey", "-algorithm", "ed25519", "-out", key)
            pub = run("openssl", "pkey", "-in", key, "-pubout").encode()
            pins[role] = hashlib.sha256(subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout).hexdigest()
            put(T / folder / (role + ".pub"), pub)
            put(T / folder / (role + ".spki-sha256"), (pins[role] + "\n").encode())
        k = lambda pc, *roles, **other: {"이 PC의 자리. PC1, PC2, PC3, PC4 가운데 하나": pc, "이 PC에 있어야 할 키와 종이에 적은 지문. 예: operator=64자 product=64자": " ".join(f"{r}={other.get(r) or pins[r]}" for r in roles)}
        four, five = ("operator", "product", "bootstrap", "transfer"), tuple(pins)
        gone = lambda role: [p.unlink() for p in T.rglob(role + ".*")]
        paste("NB-432", "PC3 five keys", k("PC3", *five), 0, "PUBLIC_KEYS_SAME 5 PC3 ")
        paste("NB-432", "PC3 operator alone", k("PC3", "operator"), 2, "PC3에 적을 키는")
        for role in five:
            paste("NB-432", "PC3 without " + role, k("PC3", *(r for r in five if r != role)), 2, "PC3에 적을 키는")
        paste("NB-432", "PC2 with owner written", k("PC2", *five), 2, "PC2에 적을 키는")
        paste("NB-432", "PC3 taken for PC2", k("PC2", *four), 3, "PC2에 없어야 할 공개키가 있습니다: owner")
        paste("NB-432", "PC3 taken for PC1", k("PC1", "operator"), 3, "PC1에 없어야 할 공개키가 있습니다")
        paste("NB-432", "another fingerprint on the paper", k("PC3", *five, operator="0" * 64), 3, "종이와 다릅니다: operator")
        paste("NB-432", "two keys changed over", k("PC3", *five, operator=pins["owner"], owner=pins["operator"]), 3, "종이와 다릅니다")
        paste("NB-432", "one fingerprint twice", k("PC3", *five, owner=pins["operator"]), 2, "두 번 적었습니다")
        paste("NB-432", "an unknown name", k("PC3", *five, "other", other="0" * 64), 2, "키 이름과 지문을 고치세요")
        paste("NB-432", "an unknown seat", k("PC5", "operator"), 2, "PC를 고치세요")
        gone("owner")
        paste("NB-432", "PC3 owner not installed", k("PC3", *five), 3, "공개키가 없거나", "owner")
        paste("NB-432", "PC2 four keys", k("PC2", *four), 0, "PUBLIC_KEYS_SAME 4 PC2 ")
        for role in four:
            paste("NB-432", "PC2 without " + role, k("PC2", *(r for r in four if r != role)), 2, "PC2에 적을 키는")
        for role in four[1:]:
            gone(role)
        for pc in ("PC1", "PC4"):
            paste("NB-432", pc + " operator", k(pc, "operator"), 0, f"PUBLIC_KEYS_SAME 1 {pc} ")
            paste("NB-432", pc + " with product written", k(pc, "operator", "product"), 2, pc + "에 적을 키는")
            paste("NB-432", pc + " with another key only", k(pc, "product"), 2, pc + "에 적을 키는")
        other = Path("/root/key.pem")
        run("openssl", "genpkey", "-algorithm", "ed25519", "-out", other)
        (T / "operator.pub").write_text(run("openssl", "pkey", "-in", other, "-pubout"))
        paste("NB-432", "the key changed and its written fingerprint not", k("PC1", "operator"), 3, "종이와 다릅니다")
        (T / "operator.pub").unlink()
        paste("NB-432", "no key here", k("PC1", "operator"), 3, "공개키가 없거나")
    for nb in ("NB-430", "NB-431", "NB-432"):
        print(nb, BLOCKS[nb]["sha256"])
    print("material PASS")


main()
