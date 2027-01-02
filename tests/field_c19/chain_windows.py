"""NB-270a pasted into a real Windows PowerShell 5.1 window. The chain, the founding paper and the bundle are synthetic."""
import os
from pathlib import Path
import subprocess
import sys

from boot_windows import paste
from chain_case import TENANT, made, paper, sha
from keys_windows import REPO, TRUST, own_files
from recovery_windows import bundle

TEMP = Path(os.environ["RUNNER_TEMP"]) / "a b"
PY, AT, TAR, TARSHA = "승인된 Python의 절대 경로", "후보 저장소 폴더의 절대 경로", "옮겨 온 node5.tar의 절대 경로", "PC3 화면에서 적은 이 묶음의 해시"
FOUNDING, PIN, CHAIN = "NB-151b가 낸 FOUNDING_COPY의 경로", "따로 적어 둔 창설 원문의 SHA-256 64자", "S3에서 PC2 화면을 보고 적은 chain.pem의 SHA-256 64자"


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    TEMP.mkdir()
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      New-Item -ItemType Directory $r | Out-Null; icacls $r /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null"""], check=True)
    (TRUST / "issuance").mkdir()
    (TRUST / "papers").mkdir()
    ca, other = made(), made()

    def v(raw=ca, doc=None, name="a", inside=None, **kw):
        kept = TRUST / "papers" / (name + ".json")
        kept.write_bytes(doc or paper(raw))
        tar = bundle(TEMP / (name + ".tar"), {"founding.json": kept.read_bytes(), **(inside if inside is not None else {"ca.pem": raw})})
        return {PY: sys.executable, AT: REPO, TAR: tar, TARSHA: kw.get("tar_sha", sha(tar.read_bytes())), FOUNDING: kept, PIN: kw.get("pin", sha(kept.read_bytes())), CHAIN: kw.get("chain_sha", sha(raw))}

    def tree():
        return sorted((p.relative_to(TRUST).as_posix(), p.read_bytes() if p.is_file() else b"") for p in (TRUST / "issuance").rglob("*"))

    def no(label, values, said):
        before = tree()
        code, out = paste("NB-270a", values)
        assert code and said in out.replace("\r\n", "") and "RENEWAL_CA_READY" not in out and tree() == before, (label, code, out[-1200:])
        print("REFUSED NB-270a", label, flush=True)
    late = made(days=-1)
    no("a hash in capitals", v(chain_sha=sha(ca).upper()), "해시는 소문자")
    no("another bundle", v(tar_sha="0" * 64), "bundle hash differs")
    no("not the approved founding", v(pin="0" * 64), "founding hash differs")
    no("not the hash of the PC2 screen", v(chain_sha="0" * 64), "not the chain.pem seen")
    no("the chain of another founding", v(doc=paper(other), name="b"), "not the one of this founding")
    no("no chain in the bundle", v(inside={}, name="c"), "no ca.pem in the bundle")
    no("a chain that is over", v(late, name="d"), "invalid chain")
    no("a tenant that is a path", v(doc=paper(ca, "../../x"), name="e"), "STOP")
    values = v()
    # The limit itself is taken, one byte more is not. Zeros after the end of a tar change nothing in it.
    full = TEMP / "full.tar"
    full.write_bytes(Path(values[TAR]).read_bytes().ljust(1 << 20, b"\0"))
    over = TEMP / "over.tar"
    over.write_bytes(full.read_bytes() + b"\0")
    no("one byte over the limit", {**values, TAR: over, TARSHA: sha(over.read_bytes())}, "bundle is larger than 1 MiB")
    no("one byte over, with the hash of what fits", {**values, TAR: over, TARSHA: sha(full.read_bytes())}, "bundle is larger than 1 MiB")
    home = TRUST / "issuance/regular" / TENANT
    home.mkdir(parents=True)
    (home / "ca.pem.part-0123456789ab").write_bytes(ca[:100])  # what a stop in the middle leaves
    for given in (values, {**values, TAR: full, TARSHA: sha(full.read_bytes())}):
        code, out = paste("NB-270a", given)
        assert code == 0 and f"RENEWAL_CA_READY node5 {TENANT} {sha(ca)}" in out.replace("\r\n", ""), (code, out[-1200:])
        print("OK NB-270a", given[TAR].stat().st_size, flush=True)
    assert (home / "ca.pem").read_bytes() == ca and sorted(p.name for p in home.iterdir()) == ["ca.pem", "ca.pem.part-0123456789ab"]
    sys.path.insert(0, str(REPO / "tools"))
    import node_offline_renewal as product
    from node_bootstrap_issuance import read
    assert read(product.TRUST / "issuance" / "regular" / TENANT / "ca.pem") == ca and product.chain(ca, product.now())
    print("OK the product reads the chain at the place where the block put it", flush=True)
    (home / "ca.pem").write_bytes(other)
    no("another chain is there", values, "another ca.pem is there")
    print("chain windows PASS", flush=True)


if __name__ == "__main__":
    main()
