"""NB-273b and NB-275 on PC2: the written-down hash, the exchange folder and the signing with an encrypted key that asks its passphrase."""
import os
from pathlib import Path
import shutil

from common import Site, note
from papers_case import TENANT, Fleet, locked, phrase, r
from terminal import where

TRUST = Path("/etc/saintvision/node-transition-approval")
ISSUANCE, KEY = TRUST / "issuance", Path("/var/lib/saintvision-issuance/issuer/encrypted.key")
EX, REGULAR = ISSUANCE / "exchange", ISSUANCE / "regular"
JOB, CURRENT = "PC3 화면에서 적은 작업 번호", "PC3 화면에서 적은 currentSHA256 64자"


def main():
    fleet, secret = Fleet(), phrase()
    home = REGULAR / TENANT
    for path in (TRUST.parent, TRUST, ISSUANCE, EX, REGULAR, home, KEY.parent.parent, KEY.parent):
        path.mkdir(mode=0o700, exist_ok=True)
    fleet.public(ISSUANCE)
    KEY.write_bytes(locked(fleet.issuer[0], secret))
    KEY.chmod(0o600)

    def tree():
        return sorted((str(p), p.lstat().st_mode, p.read_bytes() if p.is_file() else b"") for p in ISSUANCE.rglob("*"))
    with Site(pc3=True, hide=(secret,)) as t:
        def no(name, label, values, said, code=None, same=True, **kw):
            before = tree()
            t.no(label, name, values, said, code, **kw)
            assert not same or tree() == before, label
        op, raw, now = fleet.request()
        v = lambda a=op, b=now: {JOB: a, CURRENT: b}
        no("NB-273b", "a hash in capitals", v(b=now.upper()), "작업 번호와 해시", 2)
        no("NB-273b", "a number that is not one of a renewal", v("0" * 64), "작업 번호와 해시", 2)
        no("NB-273b", "no chain placed yet", v(), "중단: ")
        (home / "ca.pem").write_bytes(fleet.ca)
        second = REGULAR / (TENANT[:-1] + "3")
        second.mkdir(mode=0o700)
        no("NB-273b", "two tenants", v(), "조직 폴더가 하나가 아닙니다")
        second.rmdir()
        (EX / op).mkdir(mode=0o750)
        no("NB-273b", "an exchange folder open to a group", v(), "교환 폴더의 권한이 다릅니다")
        (EX / op).rmdir()
        (EX / op).symlink_to(home)
        no("NB-273b", "a link as the exchange folder", v(), "중단: ")
        (EX / op).unlink()
        for _ in range(2):
            t.ok("NB-273b", v(), f"CURRENT_READY node2 {op} {now}")
        assert (home / "current.sha256").read_text() == now and (EX / op).stat().st_mode & 0o7777 == 0o700 and not list(home.glob("*.part-*"))
        no("NB-275", "nothing came yet", {JOB: op}, "절대 경로의 파일이 아닙니다")

        def arrive(name, paper, proof):
            for n, data in (("request", paper), ("approval", proof)):
                (EX / name / (n + ".json")).write_bytes(data)
        arrive(op, raw, fleet.approve(raw))
        no("NB-273b", "another value after the confirmation", v(b="0" * 64), "이미 다른 값으로 확인했습니다")
        t.ok("NB-273b", v(), f"CURRENT_READY node2 {op} {now}")
        ask = [("Key passphrase: ", secret + "\r")]
        # A hash that is not the one of this request: the product refuses before the key and before its own record.
        other, paper, its = fleet.request()
        t.ok("NB-273b", v(other, now), "CURRENT_READY node2 " + other)
        arrive(other, paper, fleet.approve(paper))
        no("NB-275", "a request of another configuration", {JOB: other}, "Renewal stopped (ValueError)")
        assert not (home / ("issue-" + other)).exists()
        (EX / other / "approval.json").unlink()
        t.ok("NB-273b", v(other, its), "CURRENT_READY node2 " + other)
        arrive(other, paper, fleet.approve(raw))
        no("NB-275", "the approval of another request", {JOB: other}, "Renewal stopped (ValueError)")
        arrive(other, paper, fleet.approve(paper))
        no("NB-275", "a wrong passphrase", {JOB: other}, "Renewal stopped", same=False, say=[("Key passphrase: ", "not this one\r")])
        assert (home / ("issue-" + other)).exists() and not (EX / other / "response.json").exists()
        no("NB-275", "again after the passphrase failed", {JOB: other}, "Renewal stopped (ValueError)", say=ask)
        # The next request of the same fleet goes through, and the earlier value is replaced.
        last, paper, its = fleet.request(channel=2)
        t.ok("NB-273b", v(last, its), "CURRENT_READY node2 " + last)
        proof = fleet.approve(paper)
        arrive(last, paper, proof)
        out = t.ok("NB-275", {JOB: last}, "RENEWAL_SIGNED " + last, say=ask)
        answer = (EX / last / "response.json").read_bytes()
        assert all(r.digest(x) in out for x in (paper, proof, answer))
        _, leaves = r.check_result(paper, answer, fleet.ca, r.now())
        assert len(leaves) == 6 and {round((c.not_valid_after_utc - c.not_valid_before_utc).total_seconds()) for c in leaves.values()} == {518400}
        out = t.ok("NB-275", {JOB: last}, "이미 결과 파일이 있습니다")
        assert r.digest(answer) in out and (EX / last / "response.json").read_bytes() == answer
        for label, data in (("an empty result", b""), ("half a result", answer[:len(answer) // 2]), ("another result", answer.replace(b'"requestHash":"', b'"requestHash":"0', 1)), ("a result with one byte more", answer + b"\n")):
            (EX / last / "response.json").write_bytes(data)
            no("NB-275", label, {JOB: last}, "서명 기록과 맞지 않습니다")
        (EX / last / "response.json").write_bytes(answer)
        for end in ("", ".result", ".done"):
            one = home / ("issue-" + last + end)
            one.rename(home / "aside")
            no("NB-275", "a right result without the record" + end, {JOB: last}, "서명 기록과 맞지 않습니다")
            (home / "aside").rename(one)
        one = home / ("issue-" + last + ".result")
        one.write_bytes(answer + b"\n")
        no("NB-275", "a record that was changed", {JOB: last}, "서명 기록과 맞지 않습니다")
        one.write_bytes(answer)
        (EX / other / "response.json").write_bytes(answer)
        no("NB-275", "the result of another request", {JOB: other}, "서명 기록과 맞지 않습니다")
        (EX / last / "response.json").unlink()  # the window closed before the result was placed: the product gives the same one again
        t.ok("NB-275", {JOB: last}, "RENEWAL_SIGNED " + last)
        assert (EX / last / "response.json").read_bytes() == answer
        (EX / last / "response.json").unlink()
        (EX / last / "response.json").symlink_to(home / "ca.pem")
        no("NB-275", "a link as the result", {JOB: last}, "절대 경로의 파일이 아닙니다")
        shutil.rmtree(EX / last)
        os.sync()
    note("papers PASS")


if __name__ == "__main__":
    with where():
        main()
