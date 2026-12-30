"""Hosted fixture. Kill the serving subprocess at a specific durable boundary."""
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
from uuid import uuid4

import psycopg
import pytest


def run_matrix_case(adapter, pilot, run, doc, tmp, state_dir, trust, bundle, receipts,
                    enrollments, commands, approval, signature, operator, dsn, monkeypatch):
    from node_transition_approval import DOMAIN, read_approval
    from node_transition_succession import checkpoint

    target = os.environ["TRANSITION_BREAK_STAGE"]
    boundary = os.environ["TRANSITION_BREAK_BOUNDARY"]
    steps = [("begin","begin",{}), ("prepare","prepare",{})]
    steps += [("stage"+role[-1],"stage",dict(node_receipt=receipt)) for role,receipt in receipts.items()]
    steps += [("commit","commit",dict(output=tmp/"output"))]
    steps += [("enroll"+role[-1],"enroll",options) for role,options in enrollments.items()]
    steps += [("complete","complete",{})]
    index = next(i for i,step in enumerate(steps) if step[0]==target)
    role = "node"+target[-1]
    # One partly installed fleet: one peer still has the old files when the
    # other two already have their new TLS config. Its replacement claim must
    # follow the pre-install branch, not the installed-node receipt branch.
    new_batch = target=="stage3" and boundary=="database"
    old_slot = "node4" if new_batch or (target=="prepare" and boundary=="before") else None
    if old_slot:
        identity=doc["nodes"][old_slot]["id"]
        baseline=adapter.inventory(state_dir,pilot.load(state_dir))
        for name,key in (("client-ca.pem","ca"),("node-cert.pem",identity+"-leaf"),("peer-policy.json",identity+"-policy")):
            (tmp/("active-"+old_slot)/name).write_bytes(baseline[key].read_bytes())
    predecessor_bundle = bundle
    original = approval.read_bytes()
    original_signature = signature.read_bytes()
    for _,action,options in steps[:index]:
        run(action,**options)
    _,action,options = steps[index]
    # These commands have no application file write. Exercise the durable DB endpoint.
    no_files = action in ("begin","complete")
    pid = os.fork()
    if pid == 0:
        try:
            if boundary=="before":
                os._exit(73)
            if action=="stage" and boundary=="database":
                pilot._write_batch_journal = lambda *a,**kw: os._exit(73)
            elif action=="enroll" and boundary=="database":
                adapter.publish_reserved = lambda *a,**kw: os._exit(73)
            elif boundary=="file" and not no_files:
                original_write = pilot.atomic_write
                def interrupt(path,data):
                    original_write(path,data)
                    # Stage has an earlier receipt write; stop after its journal is durable.
                    if action!="stage" or path==pilot._batch_journal_path(state_dir):
                        os._exit(73)
                pilot.atomic_write = interrupt
            run(action,**options)
            if boundary=="database" or (boundary=="file" and no_files):
                os._exit(73)
        except BaseException:
            import traceback
            traceback.print_exc()
        os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]) == 73
    # Move only the synthetic verifier's clock. Signed bytes and the earlier DB
    # claim stay intact, and the old signature is checked at its true deadline.
    clock = datetime.fromisoformat(doc["expires"].replace("Z","+00:00")) + timedelta(seconds=1)
    monkeypatch.setattr(adapter,"read_approval",lambda *a,**kw: read_approval(*a,now=clock,**kw))
    with pytest.raises(ValueError,match="expired"):
        run(action,**options)
    def sign(proposal):
        data=pilot._canonical_json(proposal)
        approval.write_bytes(data)
        signature.write_bytes(operator.sign(DOMAIN+data))
    successor = dict(doc,operation=str(uuid4()),expires=pilot._utc_z(clock+timedelta(hours=1)))
    with psycopg.connect(dsn) as conn:
        prev = conn.execute("SELECT phase FROM sv_transition.operations WHERE operation=%s",(doc["operation"],)).fetchone()
    if prev == ("complete",):
        sign(dict(successor,succession=dict(operation=doc["operation"],approval=adapter.digest(original),checkpoint={})))
        with pytest.raises(ValueError,match="predecessor"): run("supersede")
        return
    mounts = []
    try:
        for slot in doc["nodes"] | doc["enrollments"]:
            source = tmp/("active-"+slot)
            source.mkdir(exist_ok=True)
            mount=trust/"device-views"/slot
            mount.mkdir(parents=True)
            subprocess.run(["sudo","mount","--bind",source,mount],check=True)
            mounts.append(mount)
            subprocess.run(["sudo","mount","-o","remount,bind,ro",mount],check=True)
        if prev:
            state = pilot.load(state_dir)
            with psycopg.connect(dsn) as conn:
                successor["succession"] = checkpoint(conn,doc,doc["operation"],state,
                                                      adapter.inventory(state_dir,state),trust/"device-views")
            if new_batch:
                from node_transition_pack import pack
                import time
                deadline=datetime.fromisoformat(json.loads((bundle/"batch.json").read_bytes())["overlapExpiresAt"])
                time.sleep(max(0,(deadline-datetime.now(timezone.utc)).total_seconds()+0.1))
                sign(successor)
                with pytest.raises(ValueError,match="policy lifetime"):
                    run("supersede")
                draft=tmp/"replacement-draft"
                draft.write_bytes(pilot._canonical_json(successor))
                replacement=tmp/"replacement-batch"
                pack(state_dir,tmp/"approved-public-material",draft,replacement)
                successor=json.loads((replacement/"unsigned-approval.json").read_bytes())
                for slot,row in doc["nodes"].items():
                    old_mount=str(bundle/"nodes"/row["id"])+":/proposal:ro"
                    commands[slot][commands[slot].index(old_mount)]=str(replacement/"nodes"/row["id"])+":/proposal:ro"
                bundle=replacement
                old_run=run
                def run(action,**kwargs):
                    return old_run(action,bundle_override=replacement,**kwargs)
            sign(successor)
            drift = tmp/"active-node2"/"peer-policy.json"
            saved = drift.read_bytes()
            drift.write_bytes(saved+b" ")
            with pytest.raises(ValueError,match="checkpoint differs"): run("supersede")
            drift.write_bytes(saved)
            run("supersede")
            assert approval.read_bytes()!=original
            with psycopg.connect(dsn) as conn:
                assert conn.execute("SELECT phase FROM sv_transition.operations WHERE operation=%s",
                                    (doc["operation"],)).fetchone()==("superseded",)
            # Even replacement before expiry makes the old authorization unusable.
            approval.write_bytes(original)
            signature.write_bytes(original_signature)
            with monkeypatch.context() as patch:
                patch.setattr(adapter,"read_approval",read_approval)
                # Submit the authentic predecessor bundle as well as its original
                # signed approval. Only ledger consumption should reject it.
                predecessor_run = old_run if new_batch else run
                with pytest.raises(ValueError,match="matching"):
                    predecessor_run("prepare",bundle_override=predecessor_bundle)
            sign(successor)
            if new_batch:
                run("adopt-batch")
                run("adopt-batch")
        else:
            assert target=="begin" and boundary=="before"
            # Backup admission already committed. The original immutable row cannot authorize
            # a different operation. Restore the fixture's genuine pre-install device views,
            # wait for the signed predecessor to expire, and obtain the measured successor.
            import time
            for slot, item in doc["nodes"].items():
                paths=adapter.inventory(state_dir,pilot.load(state_dir))
                for dest,source in (("client-ca.pem","ca"),("node-cert.pem",item["id"]+"-leaf"),
                                    ("peer-policy.json",item["id"]+"-policy")):
                    (tmp/("active-"+slot)/dest).write_bytes(paths[source].read_bytes())
            until = datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
            time.sleep(max(0,(until-datetime.now(timezone.utc)).total_seconds())+0.05)
            current=pilot.load(state_dir)
            with psycopg.connect(dsn) as conn:
                successor["succession"]=checkpoint(conn,successor,doc["operation"],current,
                                                    adapter.inventory(state_dir,current),trust/"device-views")
            sign(successor)
            run("supersede")
            run("begin")
        for slot,row in doc["nodes"].items():
            deployment=bundle/"nodes"/row["id"]
            (deployment/"approval.json").write_bytes(approval.read_bytes())
            (deployment/"approval.sig").write_bytes(signature.read_bytes())
            if not prev or slot==old_slot:
                # Nodes in this fixture already installed the first plan. Start the
                # new plan with their genuine preimages to exercise verify and receipt.
                active=tmp/("active-"+slot)
                paths=adapter.inventory(state_dir,pilot.load(state_dir))
                for name,source in (("client-ca.pem","ca"),("node-cert.pem",row["id"]+"-leaf"),("peer-policy.json",row["id"]+"-policy")):
                    (active/name).write_bytes(paths[source].read_bytes())
                subprocess.run(commands[slot]+["--verify-transition","/proposal"],check=True)
                for name,source in (("client-ca.pem","ca.pem"),("node-cert.pem","node-cert.pem"),("peer-policy.json","peer-policy-final.json")):
                    (active/name).write_bytes((deployment/source).read_bytes())
            receipts[slot].write_bytes(subprocess.check_output(commands[slot]+["--transition-receipt","/proposal"]))
        restart=index+1 if new_batch else index
        if action=="begin":
            restart+=1
        for _,next_action,next_options in steps[restart:]:
            run(next_action,**next_options)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT phase FROM sv_transition.operations WHERE operation=%s",
                                (successor["operation"],)).fetchone()==("complete",)
            assert conn.execute("SELECT count(*) FROM inv.node_channel_audit").fetchone()==(5,)
    finally:
        for mount in reversed(mounts):
            subprocess.run(["sudo","umount",mount],check=True)
