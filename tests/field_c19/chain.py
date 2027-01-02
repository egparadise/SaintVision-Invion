"""NB-270b on a disposable Linux: the chain the regular renewals read, on PC2 and on PC3. Synthetic values only."""
import os
from pathlib import Path
import sys

from chain_case import TENANT, made, paper, sha
from common import PRIVATE, REPO, Site, note
from terminal import where

TRUST = Path("/etc/saintvision/node-transition-approval")
SLOT, CHAIN, CHAIN_SHA = "node2 또는 node3. 이 PC의 자리", "이 PC에 있는 chain.pem의 절대 경로. PC3은 /etc/saintvision/founding-public/chain.pem", "S3에서 PC2 화면을 보고 적은 chain.pem의 SHA-256 64자"
FOUNDING, PIN = "이 PC에 있는 창설 원문의 절대 경로. PC2는 NB-260이 낸 경로", "PC3 승인 화면에서 적은 창설 원문의 SHA-256 64자"


def put(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    (TRUST / "issuance").mkdir(parents=True)
    for p in (TRUST.parent, TRUST, TRUST / "issuance"):
        p.chmod(0o755 if p == TRUST.parent else 0o700)
    ca, other = made(), made()
    chain, founding = put(PRIVATE / "chain.pem", ca), put(PRIVATE / "founding.json", paper(ca))

    def v(slot="node2", at=chain, doc=founding, **kw):
        return {SLOT: slot, CHAIN: at, CHAIN_SHA: kw.get("chain_sha", sha(at.read_bytes())), FOUNDING: doc, PIN: kw.get("pin", sha(doc.read_bytes()))}

    def tree():
        return sorted((str(p), p.stat().st_mode, p.read_bytes() if p.is_file() else b"") for p in TRUST.rglob("*"))
    with Site(pc3=True) as t:
        empty = tree()
        foreign = put(PRIVATE / "foreign.json", paper(other))
        late, turned = made(days=-1), made(backwards=True)
        for label, values, said in (
                ("another PC", v("node5"), "자리와 두 해시"),
                ("not the hash of the PC2 screen", v(chain_sha="0" * 64), "PC2 화면에서 적은 해시와 다릅니다"),
                ("not the approved founding", v(pin="0" * 64), "승인 해시와 다릅니다"),
                ("the chain of another founding", v(doc=foreign), "이 창설의 CA가 아닙니다"),
                ("a chain that is over", v(at=put(PRIVATE / "late.pem", late), doc=put(PRIVATE / "late.json", paper(late))), "invalid chain"),
                ("a chain in the wrong order", v(at=put(PRIVATE / "turned.pem", turned), doc=put(PRIVATE / "turned.json", paper(turned))), "중단"),
                ("a tenant that is a path", v(doc=put(PRIVATE / "path.json", paper(ca, "../../x"))), "중단")):
            t.no(label, "NB-270b", values, said)
            assert tree() == empty, label
        chain.chmod(0o666)
        t.no("a file others can change", "NB-270b", v(), "중단")
        chain.chmod(0o600)
        assert tree() == empty
        t.cut("NB-270b", v(), at=1)
        home = TRUST / "issuance/regular" / TENANT
        left = [p.name for p in home.iterdir()]
        assert len(left) == 1 and left[0].startswith("ca.pem.part-"), left
        for _ in range(2):
            t.ok("NB-270b", v(), f"RENEWAL_CA_READY node2 {TENANT} {sha(ca)}")
        out = home / "ca.pem"
        assert out.read_bytes() == ca and out.stat().st_mode & 0o7777 == 0o600 and out.stat().st_nlink == 1 and home.stat().st_mode & 0o7777 == 0o700
        t.ok("NB-270b", v("node3"), f"RENEWAL_CA_READY node3 {TENANT} {sha(ca)}")
        assert (TRUST / "issuance/renewal-ca.pem").read_bytes() == ca
        # What the product itself does with the file when it signs and checks a renewal.
        sys.path.insert(0, str(REPO / "tools"))
        import node_offline_renewal as product
        assert product.read(product.TRUST / "issuance" / "regular" / TENANT / "ca.pem") == ca and product.chain(ca, product.now())
        note("OK the product reads the chain at the place where the block put it")
        out.write_bytes(other)
        t.no("another chain is there", "NB-270b", v(), "내용이 다른 파일이 이미 있습니다")
        assert out.read_bytes() == other
        out.unlink()
        os.symlink(chain, out)
        t.no("a link is there", "NB-270b", v(), "중단")
        assert out.is_symlink()
    note("chain PASS")


if __name__ == "__main__":
    with where():
        main()
