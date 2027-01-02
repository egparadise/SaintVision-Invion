"""PC5. Show one node's admitted boot request, then sign it with the stop operator key.

Only saintvision/node-host-boot/v1 is accepted. Nothing is started, stopped or sent.
Key and password handling is the approved node_writer_evidence.py, imported from the release copy.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from uuid import UUID

PURPOSE = "saintvision/node-host-boot/v1"
HEX = re.compile(r"[0-9a-f]{64}\Z")
NODE = re.compile(r"nod_[0-9A-HJKMNP-TV-Z]{26}\Z")
TARGET = {"tenant", "epoch", "node", "container", "previous", "layout", "host", "policy", "certificate"}
SPARE = timedelta(seconds=60)  # left for carrying the signature and for enable


class Refused(Exception):
    pass


def need(condition, message):
    if not condition:
        raise Refused(message)


def unique(pairs):
    doc = dict(pairs)
    need(len(doc) == len(pairs), "같은 이름이 두 번 있습니다")
    return doc


def instant(text):
    need(isinstance(text, str), "시각이 아닙니다")
    value = datetime.fromisoformat(text)
    need(value.tzinfo == timezone.utc, "UTC 시각이 아닙니다")
    return value


def checked(raw, wanted, *, now=None, spare=SPARE):
    """The exact document that node_host_boot.py admit prints, for the expected node, and still in time."""
    now = now or datetime.now(timezone.utc)
    need(len(raw) <= 32768, "파일이 너무 큽니다")
    doc = json.loads(raw, object_pairs_hook=unique)
    need(isinstance(doc, dict) and set(doc) == {"purpose", "target", "observed", "expires"}, "admit 결과의 형식이 아닙니다")
    need(doc["purpose"] == PURPOSE, "감독 등록용이 아닙니다")
    need(json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n" == raw, "admit이 낸 원문과 표기가 다릅니다")
    target = doc["target"]
    need(isinstance(target, dict) and set(target) == TARGET, "대상의 항목이 다릅니다")
    need(all(isinstance(target[k], str) and HEX.fullmatch(target[k]) for k in ("container", "layout", "host", "policy", "certificate")), "대상의 해시 형식이 다릅니다")
    need(target["previous"] is None or isinstance(target["previous"], str) and HEX.fullmatch(target["previous"]), "이전 컨테이너의 형식이 다릅니다")
    need(isinstance(target["node"], str) and NODE.fullmatch(target["node"]), "노드 ID 형식이 다릅니다")
    need(all(isinstance(target[k], str) and str(UUID(target[k])) == target[k] for k in ("tenant", "epoch")), "조직이나 세대의 형식이 다릅니다")
    for key, value in wanted.items():
        need(target[key] == value, f"따로 적은 값과 다릅니다: {key}")
    observed, expires = instant(doc["observed"]), instant(doc["expires"])
    need(observed <= now + timedelta(seconds=5), "관측 시각이 이 PC의 시각보다 뒤입니다. 시계를 확인하세요")
    need(timedelta(0) < expires - observed <= timedelta(seconds=315), "관측부터 만료까지가 5분이 아닙니다")
    need(now + spare <= expires, "만료됐거나 남은 시간이 60초보다 적습니다. request부터 다시 합니다")
    return doc


def sign(args, evidence, protected, handover):
    folder = args.folder
    need(folder == handover / ("boot-" + args.pc3_sha256) and protected(folder).is_dir(), "handover 아래 boot-<PC3 해시> 폴더가 아닙니다")
    grant, output = folder / "grant.json", folder / "grant.sig"
    need(not output.exists(), "이미 서명이 있습니다. request부터 다시 합니다")
    raw = protected(grant).read_bytes()
    need(evidence.digest(raw) == args.pc3_sha256, "PC3 화면에서 적은 해시와 다릅니다")
    wanted = dict(tenant=str(args.tenant), epoch=str(args.epoch), node=args.node, container=args.container)
    doc = checked(raw, wanted)
    target = doc["target"]
    left = int((instant(doc["expires"]) - datetime.now(timezone.utc)).total_seconds())
    for label, value in (("대상 PC", args.slot), ("노드", target["node"]), ("조직", target["tenant"]), ("세대", target["epoch"]),
                         ("컨테이너", target["container"]), ("이전 컨테이너", target["previous"] or "없음(첫 창설)"),
                         ("인증서", target["certificate"]), ("배치", target["layout"]), ("호스트", target["host"]), ("정책", target["policy"]),
                         ("관측", doc["observed"]), ("만료", doc["expires"]), ("남은 초", left)):
        print(f"{label}: {value}")
    print("이 서명은 위 PC가 켜질 때마다 위 컨테이너를 자동으로 켜게 합니다.", flush=True)
    need(input(f"맞으면 SIGN {args.slot} 을 적으세요: ") == f"SIGN {args.slot}", "확인하지 않았습니다")
    key = evidence.operator_key()
    need(protected(grant).read_bytes() == raw, "확인하는 사이에 파일이 바뀌었습니다")
    checked(raw, wanted)  # the password may have taken longer than the remaining time
    signature = key.sign(PURPOSE.encode("ascii") + b"\0" + raw)
    evidence.exclusive(output, signature)
    protected(output)
    print("BOOT_SIGNATURE", signature.hex())
    print("BOOT_SIGNED", args.slot, args.pc3_sha256)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for name, kind in (("release", Path), ("folder", Path), ("pc3-sha256", str), ("slot", str), ("tenant", UUID), ("epoch", UUID), ("node", str), ("container", str)):
        parser.add_argument("--" + name, type=kind, required=True)
    args = parser.parse_args()
    need(HEX.fullmatch(args.pc3_sha256) and HEX.fullmatch(args.container) and NODE.fullmatch(args.node), "적은 값의 형식이 다릅니다")
    need(args.slot in ("node1", "node2", "node3", "node4"), "Linux 노드의 자리만 됩니다")
    need(args.release.is_absolute() and args.folder.is_absolute(), "절대 경로가 필요합니다")
    sys.path.insert(0, str(args.release / "tools"))
    import node_writer_evidence as evidence
    from node_bootstrap_windows import TRUST, secure
    sign(args, evidence, secure, TRUST / "handover")


if __name__ == "__main__":
    try:
        main()
    except Refused as error:
        raise SystemExit(f"중단: {error}. 서명하지 않았습니다") from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit("중단: 파일, 권한, 암호를 확인하세요. 서명하지 않았습니다") from None
