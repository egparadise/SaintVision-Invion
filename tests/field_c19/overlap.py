"""NB-179: requests in the product's format against a closed founding, straight or after a succession."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg

from common import PRIVATE, Site, note
from inv.ids import new_id

NODES = [new_id("nod") for _ in range(5)]


def found(dsn, tenant, epoch, *, kind="begin", phase="complete", version=1):
    """One founding row set in the installed tables. Only the rows are synthetic."""
    op, one = str(uuid4()), lambda: uuid4().hex * 2
    with psycopg.connect(dsn) as c:
        c.execute("SET session_replication_role=replica")
        c.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,%s,'synthetic',NULL,%s,%s)", (op, tenant + "/" + epoch, one(), one(), phase))
        c.execute("""INSERT INTO sv_transition.fleet_foundings(operation,scope,kind,origin_operation,approval_mode,approval_mode_version,approval,signatures,
            ca_digest,control_certificate,control_spki,signer_spki,backup_digest,restore_receipt_digest)
            VALUES(%s,%s,%s,%s,'single-operator',1,%s,'{}',%s,%s,%s,%s,%s,%s)""",
                  (op, tenant + "/" + epoch, kind, op if kind == "begin" else str(uuid4()), b'{"approvalMode":"single-operator","approvalModeVersion":1}', *(one() for _ in range(6))))
        for n, node in enumerate(NODES, 1):
            c.execute("INSERT INTO sv_transition.founding_members VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'{}')",
                      (op, tenant + "/" + epoch, f"node{n}", node, f"10.0.0.{n}:8443", *(one() for _ in range(4))))
        archive = json.dumps(dict(channelVersion=version)).encode() if phase == "complete" else None
        c.execute("INSERT INTO sv_transition.transition_closures VALUES(%s,%s,%s,%s)", (op, one(), archive, one() if archive else None))
    return op


def forget(dsn, *ops):
    with psycopg.connect(dsn) as c:
        c.execute("SET session_replication_role=replica")
        for op in ops:
            for name in ("transition_closures", "founding_members", "fleet_foundings", "operations"):
                c.execute(f"DELETE FROM sv_transition.{name} WHERE operation=%s", (op,))


def overlap(dsn, tenant, epoch, service, passwords, hide):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%SZ")
    request, bundle = PRIVATE / "request.json", PRIVATE / "overlap-bundle"
    bundle.mkdir(exist_ok=True)

    def give(channels, seconds, *, made=None, batch=None, nodes=None, scope=None, names=NODES, until=300):
        made = made or now - timedelta(minutes=30)
        body = dict(tenant=tenant, epoch=scope or epoch, overlapSeconds=seconds, created=stamp(made), expires=stamp(made + timedelta(hours=4)),
                    nodes={n: dict(channel=c) for n, c in zip(names, channels)})
        request.write_text(json.dumps(dict(request=body, source="x")))
        if batch:
            (bundle / "batch.json").write_text(json.dumps(dict(createdAt=stamp(now), overlapExpiresAt=stamp(now + timedelta(seconds=batch)),
                                                               nodes=[dict(nodeId=n) for n in (nodes or body["nodes"])])))
        return {"이번 갱신의 request.json 절대 경로": request, "none 또는 묶음 폴더의 절대 경로": bundle if batch else "none",
                "원본 DB의 PGSERVICE": "fixture", "서비스 파일": service, "암호 파일": passwords, "NB-152가 낸 NODE_GRANT_UNTIL의 시각": stamp(now + timedelta(days=until))}
    with Site(pc3=True, hide=hide) as t:
        t.no("no closed founding", "NB-179", give([1] * 5, 14400), "끝난 창설 기록이 하나가 아닙니다")
        open_one = found(dsn, tenant, epoch, phase="switched")
        t.no("a founding still open", "NB-179", give([1] * 5, 14400), "끝난 창설 기록이 하나가 아닙니다")
        forget(dsn, open_one)
        straight = found(dsn, tenant, epoch)
        out = t.ok("NB-179", give([1] * 5, 14400), "OVERLAP_OK 첫 갱신 14400초")
        assert "NODE_GRANT_OK" in out and "ENDS_SOON" not in out
        assert "NODE_GRANT_ENDS_SOON" in t.ok("NB-179", give([1] * 5, 14400, until=29), "OVERLAP_OK 첫 갱신 14400초")
        for label, ends, batch, said in (("the permission has ended", -1, None, "이미 끝났습니다"), ("it ends before the closing", 3 / 24, None, "노드 허가가 끝날 수 있습니다"), ("it ends before the closing of this batch", 3 / 24, 14400, "노드 허가가 끝날 수 있습니다")):
            assert "OVERLAP_OK" not in t.no(label, "NB-179", give([1] * 5, 14400, until=ends, batch=batch), said)
        assert "OVERLAP_OK" not in t.no("a day no calendar has", "NB-179", {**give([1] * 5, 14400), "NB-152가 낸 NODE_GRANT_UNTIL의 시각": "2027-02-30T00:00:00Z"}, "실제로 있는 UTC 시각")
        t.no("no end of the permission", "NB-179", {**give([1] * 5, 14400), "NB-152가 낸 NODE_GRANT_UNTIL의 시각": "later"}, "노드 허가의 만료 시각을 적어야")
        assert "자리를 비우지 않습니다" in out and "설치의 마지막 시각" in out
        t.ok("NB-179", give([2] * 5, 21600), "OVERLAP_OK 둘째 이후 갱신 21600초")
        out = t.ok("NB-179", give([2, 2, 2, 3], 21600, batch=21600), "마감의 마지막 시각")
        end = (now + timedelta(hours=6)).strftime("%m-%d %H:%M:%S UTC")
        assert end in out and (now + timedelta(hours=3, minutes=30)).strftime("%m-%d %H:%M:%S UTC") in out
        t.ok("NB-179", give([2, 2, 2, 2, 1], 21600, names=[*NODES[:4], new_id("nod")]), "OVERLAP_OK 둘째 이후 갱신 21600초")
        t.no("six hours for the first", "NB-179", give([1] * 5, 21600), "새 요청을 만듭니다")
        t.no("four hours for the second", "NB-179", give([2] * 5, 14400), "새 요청을 만듭니다")
        t.no("four nodes in the first", "NB-179", give([1] * 4, 14400), "창설 마감 번호 1와 맞지 않습니다")
        t.no("one node behind", "NB-179", give([1, 2, 2, 2, 2], 21600), "창설 마감 번호 1와 맞지 않습니다")
        t.no("another recovery epoch", "NB-179", give([1] * 5, 14400, scope=str(uuid4())), "끝난 창설 기록이 하나가 아닙니다")
        t.no("a batch with another overlap", "NB-179", give([2] * 5, 21600, batch=14400), "설치를 시작하지 않습니다")
        t.no("a batch of other nodes", "NB-179", give([2] * 5, 21600, batch=21600, nodes=["n0"]), "노드가 요청과 다릅니다")
        t.no("an old request", "NB-179", give([2] * 5, 21600, made=now - timedelta(hours=5)), "요청이 끝났습니다")
        forget(dsn, straight)
        # The founding closed after two successions, so its own number is already 3.
        taken = found(dsn, tenant, epoch, phase="superseded")
        tip = found(dsn, tenant, epoch, kind="succeed", version=3)
        t.ok("NB-179", give([3] * 5, 14400), "OVERLAP_OK 첫 갱신 14400초")
        t.no("the first after a succession taken for a later one", "NB-179", give([3] * 5, 21600), "새 요청을 만듭니다")
        t.ok("NB-179", give([4] * 5, 21600), "OVERLAP_OK 둘째 이후 갱신 21600초")
        t.no("numbers before the closing", "NB-179", give([2] * 5, 14400), "창설 마감 번호 3와 맞지 않습니다")
        forget(dsn, tip, taken)
    note("OK first and later renewals, straight and after successions")
