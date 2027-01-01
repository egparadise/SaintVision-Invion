"""Card 25: a model in a folder that a person contributed is registered and run from the screen.

It fails once on purpose and the repeated run, with two new approvals, gives the right answer. The start is
that of the release journey: a new official installation. Only the login server is synthetic.
"""
from dataclasses import asdict
import hashlib
import json
from operator import attrgetter
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from inv.ids import new_id
from inv.node_channels import NodeChannels
from inv.storage_sampling import canonical
from inv.workspace_files import decode_snapshot
from node_polling import poll_resources
from official_install import mount_prod_spa, served_prod_app
from saintvision.server import create_app
from test_card25_journeys import compare
from test_model_run_browser import fill
from test_next_core_resume_journey import _problem_code, official_journey, pytestmark as journey_marks

pytestmark = [*journey_marks]  # the same runner, tools and services as the release journey


def api_request(c, method, path, expected=200, data=None, *, actor="requester"):
    answer = httpx.request(method, c.origin + "/v1/" + path, json=data, timeout=45, headers={
        "Authorization": "Bearer " + c.jwt_fix.token(actor), "Idempotency-Key": uuid4().hex})
    assert answer.status_code == expected, (path, answer.status_code, _problem_code(answer))
    return answer.json()


def configure_model_folder(c, folder, weights):
    """The contributed folder, the Node's storage policy and the server's model settings, as the operator sets them."""
    (
        api_config_path, client_files, daemon_holder, db_kernel, node_dir, node_id, node_listen,
        node_principal, observer, port, report, stderr_log, tmp_path
    ) = attrgetter(*"""
        api_config_path client_files daemon_holder db_kernel node_dir node_id node_listen node_principal
        observer port report stderr_log tmp_path
    """.split())(c)
    report["phase"]="offer"
    assert not folder.exists()
    subprocess.run(["sudo","install","-d","-o",str(os.getuid()),"-m","0700",str(folder)],check=True)
    (folder / "data.bin").write_bytes(weights)
    with served_prod_app(c.app, port):
        cid = api_request(c, "POST", "storage/contributions", 201,
                      dict(nodeId=node_id, declaredPath=str(folder), mode="read_only"))["contribution"]["contributionId"]
        report["phase"]="activation"
        api_request(c, "POST", f"storage/contributions/{cid}/activation", 200, {})
    report["phase"]="storage policy"
    binding = NodeChannels(db_kernel).snapshot(node_principal, observation_only=True)
    policy_file = node_dir / "storage-policy.json"
    policy_file.write_bytes(canonical(dict(channel=asdict(binding), contribution_id=cid,
                                           root_version=1, root=str(folder))))
    policy_file.chmod(0o600)
    old = daemon_holder["proc"]
    old.terminate()
    old.communicate(timeout=15)
    arguments = [*old.args, "--storage-policy", str(policy_file)]
    with stderr_log.open("a", encoding="utf-8") as err:
        running = daemon_holder["proc"] = subprocess.Popen(arguments, stdout=subprocess.PIPE,stderr=err,text=True)
        assert select.select([running.stdout],[],[],15)[0]
        assert json.loads(running.stdout.readline())["listening"]==node_listen
    poll_resources(observer,node_principal,report)
    pc = tmp_path / "api-model"
    pc.mkdir(mode=0o700)
    (pc / "data.bin").write_bytes(weights)
    settings = json.loads(api_config_path.read_text())
    settings["modelVerifier"] = dict(roots=[dict(nodeId=node_id, contributionId=cid, contributionVersion=1,
                                                 path=str(pc))],maxReadBytes=1024)
    settings["storageSample"] = dict(caFile=str(client_files["ca_file"]), certificateFile=str(client_files["certificate_file"]),
                                     keyFile=str(client_files["key_file"]))
    api_config_path.write_text(json.dumps(settings))
    report["phase"]="configured server"
    app = create_app()
    mount_prod_spa(app)
    c.contribution = cid
    return app


@pytest.mark.parametrize("node", ["default", "chosen"])
def test_local_model_runs_and_is_repeated(node, monkeypatch, tmp_path):
    """A model in a contributed folder is registered, fails once, and a repeated run with new approvals succeeds.

    default: the person leaves the Node to the server. chosen: the person picks the Node on the screen.
    """
    folder, weights, made = Path("/contribution"), b"[2,1]", []

    def before_serving(c):
        made.append(c)
        return configure_model_folder(c, folder, weights)

    with official_journey(monkeypatch, tmp_path, before_serving=before_serving, required={"model"}) as j:
        (
            api_config_path, app1_page, app2_page, client_files, jwt_fix, node_id, op_env, project_id,
            record_check, report, req_page, take_shot, tenant_id, workspace_id, ws_holder
        ) = attrgetter(*"""
            api_config_path app1_page app2_page client_files jwt_fix node_id op_env project_id record_check
            report req_page take_shot tenant_id workspace_id ws_holder
        """.split())(j)
        expect = j.expect
        cid = made[0].contribution

        def request(method, path, expected=200, data=None, *, actor="requester"):
            return api_request(j, method, path, expected, data, actor=actor)

        report["phase"]="location"
        base = f"projects/{project_id}/"
        def draft():
            return request("POST", base+"runs",201,{})["runId"]

        location = request("POST",base+"storage/locations",201,dict(contributionId=cid,kind="model",
                           relativePath="data.bin",byteSize=len(weights),name="linear",version="1"))["locationId"]
        args = [sys.executable,"tools/provision_storage_baseline.py","--tenant",tenant_id,"--project",project_id,
                "--run",draft(),"--node",node_id,"--contribution",cid,"--root",str(folder),"--location",location,
                "--path","data.bin","--sha256",hashlib.sha256(weights).hexdigest(),"--reason","first sample",
                "--size","5","--version","1","--root-version","1"]
        def cli(argv,token=None):
            proc = subprocess.run(argv,input=token,capture_output=True,text=True,timeout=70,
                                  env=dict(os.environ,**(op_env if token is None else {})))
            if proc.returncode:
                report["cliExit"]=proc.returncode
                try:
                    code=json.loads(proc.stdout).get("refused")
                    if code and re.fullmatch("[A-Z0-9_-]+",code):
                        report["refusal"]=code
                except ValueError:
                    pass
            assert proc.returncode==0
            return json.loads(proc.stdout)

        report["phase"]="baseline registration"
        baseline=cli(args+["--register"])
        assert not baseline["ready"]
        report["phase"]="baseline observation"
        assert cli(args+["--verify",baseline["registration"],"--ca",str(client_files["ca_file"]),
                         "--cert",str(client_files["certificate_file"]),"--key",str(client_files["key_file"])])["ready"]
        report["phase"]="storage sample"
        sample=request("POST",base+"runs/"+draft()+"/storage-samples",201,dict(contributionId=cid))
        assert sample["checkId"] and sample["evidenceId"]
        report["phase"]="model registration"
        model=new_id("mdl")
        command=[sys.executable,"tools/register_model_replicas.py","--config",str(api_config_path),"--project",project_id,
                 "--model",model,"--version","1.0.0","--key",uuid4().hex]
        registered=cli(command,jwt_fix.token()+"\n")
        checked=cli(command+["--check"],jwt_fix.token()+"\n")
        assert checked["verified"] and checked["nodeIds"]==[node_id]
        assert registered["sourceRunId"]==checked["sourceRunId"]
        manifest=request("GET",base+f"models/{model}/versions/1.0.0/execution-manifest")
        compare(manifest["manifestHash"],checked["manifestHash"],"0"*64)
        assert manifest["shards"][0]["sha256"]==hashlib.sha256(weights).hexdigest()
        report["registrationChecked"]=True
        report["phase"]="model form"
        req_page.get_by_role("button", name="Web Desktop").click()
        req_page.get_by_test_id("desktop-dock-tile-model-studio").click()
        req_page.get_by_test_id("workbench-tab-run-retry").click()
        tid = req_page.get_by_test_id
        tid("model-run-model-id").fill(model)
        tid("model-run-model-version").fill("1.0.0")
        def approve_model(viewer, aid):
            viewer.get_by_role("button",name="승인 센터",exact=True).click()
            refresh = viewer.get_by_role("button",name="🔄 새로고침")
            if refresh.count():
                refresh.first.click()
            viewer.get_by_test_id("approval-item-"+aid).first.click()
            actor = "approver1" if viewer is app1_page else "approver2"
            seen=request("GET",base+"approvals/"+aid+"/review",actor=actor)
            expect(viewer.get_by_text(seen["approval"]["actionDigest"],exact=True).first).to_be_visible(timeout=15000)
            assert seen["approval"]["approvalId"]==aid
            assert seen["workload"]["modelInput"]["manifestHash"]==checked["manifestHash"]
            with viewer.expect_response(lambda r:r.url.endswith("/"+aid+"/decision")) as decision:
                label="승인 확정" if viewer is app1_page else "2차 최종 승인 확정"
                viewer.get_by_role("button",name=label,exact=True).click()
            assert decision.value.status==200
            return seen["workload"]

        def launch(generation,parent=None):
            report["phase"]=f"prepare {generation}"
            fill(SimpleNamespace(page=req_page),fail=parent is None)
            if parent:
                expect(tid("model-run-workspace")).to_have_value(workspace_id,timeout=15000)
            if node == "chosen":
                tid("model-run-node").select_option(node_id)
                expect(tid("model-run-node")).to_have_value(node_id)
            with req_page.expect_response(lambda r:r.url.endswith("/model-runs/prepare"),timeout=45000) as prep:
                tid("model-run-prepare").click()
            report["prepareStatus"]=prep.value.status
            submitted=prep.value.request.post_data_json
            if node == "chosen":
                assert submitted["workload"]["targetNodeId"]==node_id
            else:  # The browser sends no preference, and the answer below must still name the Node once.
                assert "nodeIds" not in submitted and "targetNodeId" not in submitted["workload"]
            assert submitted.get("parentRunId")==parent
            if not parent:
                assert submitted["modelId"]==model
            data=prep.value.json()
            if prep.value.status!=201:
                report["problem"]=data.get("code")
                report["detail"]=re.sub(r"[A-Za-z0-9_-]{22,}", "[id]", str(data.get("detail")))[:140]
                report["fields"]=sorted(submitted)
                report["workloadFields"]=sorted(submitted["workload"])
                take_shot(req_page,"refusal.png",allow_alert_substrings=("VAL-0003",))
            assert prep.value.status==201
            run=data["run"]["runId"]
            compare(data["nodeId"],node_id,"wrong-node")
            compare(data["generation"],generation,3)
            assert run!=parent and data["approval"]["requiredApprovals"]==2
            aid=data["approval"]["approvalId"]
            report["phase"]=f"votes {generation}"
            for i,viewer in enumerate((app1_page,app2_page)):
                expect(tid("model-run-votes")).to_contain_text(f"두 사람 중 {i}명",timeout=15000)
                expect(tid("model-run-start")).to_be_disabled()
                assert request("GET",base+"runs/"+run+"/result")["commandId"] is None
                report["voteNumber"]=i+1
                work=approve_model(viewer,aid)
                tid("model-run-refresh").click()
            expect(tid("model-run-start")).to_be_enabled(timeout=15000)
            auth=request("GET",base+"approvals/"+aid)
            assert auth["status"]=="approved" and len(set(auth["approvedBy"]))==2
            take_shot(req_page, f"votes-{generation}.png")
            report["phase"]=f"start {generation}"
            with req_page.expect_response(lambda r:r.url.endswith("/"+run+"/model-enqueue")) as enq:
                tid("model-run-start").click()
            report["enqueueStatus"]=enq.value.status
            if enq.value.status!=202:
                report["problem"]=enq.value.json().get("code")
            assert enq.value.status==202 and enq.value.json()["runId"]==run
            until=time.monotonic()+100
            while time.monotonic()<until:
                result=request("GET",base+"runs/"+run+"/result")
                if result["state"] in ("failed","succeeded","cancelled"):
                    break
                time.sleep(0.5)
            report["final"+str(generation)]=result["state"]
            compare(result["state"],"succeeded" if parent else "failed","cancelled")
            assert result["nodeId"]==node_id and result["executionConfirmed"]
            assert result["commandId"]==enq.value.json()["commandId"]
            compare(result["stopReceipt"]["exitCode"],0 if parent else 7,1)
            return run,aid,work

        first,one,_=launch(1)
        progress=tid("model-run-progress")
        expect(progress).to_have_attribute("data-run-id",first)
        expect(progress).to_have_attribute("data-state","failed",timeout=30000)
        expect(tid("model-run-repeat")).to_be_visible()
        tid("model-run-repeat").click()
        expect(tid("model-run-mode-retry")).to_be_checked()
        expect(tid("model-run-parent")).to_have_value(first)
        expect(tid("model-run-sample")).to_be_visible(timeout=30000)
        expect(tid("model-run-panel")).to_contain_text("두 사람의 승인을 새로 받습니다")
        take_shot(req_page,"failed.png")
        child,two,work=launch(2,first)
        assert one!=two
        expect(progress).to_have_attribute("data-run-id",child)
        expect(progress).to_have_attribute("data-state","succeeded",timeout=30000)
        expect(tid("model-run-state")).to_have_text("상태: 성공으로 끝났습니다 (succeeded)")
        expect(tid("model-run-repeat")).to_have_count(0)
        report["phase"]="output"
        raw=ws_holder["api"].recovery.snapshots.restore(tenant_id,project_id,child,1,work["modelInput"]["inputId"])
        _,files=decode_snapshot(raw,workspace_id)
        compare(json.loads(files["outputs/prediction.json"]),{"prediction":7},{"prediction":8})
        compare(files["model/0000.bin"],weights,b"[3,1]")
        record_check("model","PASS",dict(node=node,first=first,child=child,twoRounds=True,prediction=7,weights=True,wrongRejected=True),
                     take_shot(req_page,"succeeded.png"))
