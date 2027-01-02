"""Report only module names and result categories on the hosted Windows worker."""
from pathlib import Path
import os, subprocess, sys, re, tempfile, xml.etree.ElementTree as ET
base=Path.cwd()
assert os.name=="nt" and sys.version_info[:3]==(3,14,7)
assert os.getenv("RUNNER_ENVIRONMENT")=="github-hosted"
failed=[]
def check(label,argv,env,report=None):
    try:
        r=subprocess.run([sys.executable,"-B",*argv],capture_output=True,stdin=subprocess.DEVNULL,env=env,timeout=330)
    except subprocess.TimeoutExpired:
        print(label,"timeout",flush=True)
        failed.append(label)
        return
    if r.returncode:
        failed.append(label)
        print("source",re.findall(rb'File "[^"]*?([a-zA-Z0-9_]+\.py)", line (\d+)',r.stderr)[-4:])
        errors=re.findall(rb"\b[A-Za-z]+(?:Error|Exception)\b",r.stdout+r.stderr)
        print(label,"stopped",r.returncode,sorted(set(x.decode() for x in errors))[:5],flush=True)
    else:
        print(label,"ok",flush=True)
    if report and report.exists():
        tests=ET.parse(report).findall(".//testcase")
        nbad=sum(any(c.tag in ("error","failure") for c in t) for t in tests)
        skip=sum(t.find("skipped") is not None for t in tests)
        print(label,"total",len(tests),"failed",nbad,"skipped",skip,flush=True)
        for t in tests:
            if t.find("failure") is not None or t.find("error") is not None or t.find("skipped") is not None:
                trace=t[0].text or ""
                print("programs",sorted(set(re.findall(r"(?:tools|deploy/lan)/([a-zA-Z0-9_]+\.py)",trace)))[:14])
                print("locations",re.findall(r"(\w+\.py):(\d+)",trace)[-5:],"classes",re.findall(r"\b[A-Za-z]+Error\b",trace)[-2:])
                print(label,re.sub("[^a-zA-Z0-9_]","",t.get("name").split("[")[0])[:72],t[0].tag,flush=True)
with tempfile.TemporaryDirectory() as tmp:
    env=dict(os.environ,PYTHONPATH=os.pathsep.join(str(base/x) for x in (".","tools","deploy/lan","src","tests","services/control-plane/src","fieldtrial")))
    modules=[Path("tools")/(n+".py") for n in ("founding_prepare","node_writer_evidence","node_layout_fleet","pc5_manager","node_founding_backup_relay","node_offline_renewal","pc5_load_memory","approval_mode","founding_observation_report")]
    modules.extend(Path("contracts/proposed/fleet5-node-ca-founding")/n for n in ("bootstrap_exchange.py","sign_issuance.py"))
    modules.extend(p for p in Path("fieldtrial").rglob("*.py") if not p.name.startswith("test_"))
    for p in modules:
        e=dict(env,PYTHONPATH=str(p.resolve().parent)+os.pathsep+env["PYTHONPATH"])
        check(str(p),["tests/windows_field_module.py",str(p)],e)
    for name in ("sv_round","boot_sign","observer_start","node_record_trial","pc5_trial"):
        if not (Path("fieldtrial")/(name+".py")).exists(): continue
        check(name+" help",[str(Path("fieldtrial")/(name+".py")),"--help"],env)
    import tarfile
    target=Path(tmp)/"normal"
    archive=Path(tmp)/"normal.tar"
    check("package",["tools/package_normal_renewal.py","--repository",".","--output",str(archive)],env)
    if archive.exists():
        with tarfile.open(archive) as stream:stream.extractall(target,filter="data")
        for path in ["tools/node_offline_renewal","tools/lan_pilot","tools/node_fleet_preflight","deploy/lan/worker_leaf_rotation","tools/node_authority","deploy/lan/node_authority","deploy/lan/node_contribution_enrollment","deploy/lan/node_overlap_command","tools/node_withdrawal_command","deploy/lan/node_first_release_signing","deploy/lan/node_first_release_cli"]:
            check("normal "+path,[str(target/(path+".py")),"--help"],{k:v for k,v in env.items() if k!="PYTHONPATH"})
    for p in sorted(Path("fieldtrial").rglob("test_*.py"))+sorted(Path("tests").glob("test_pc5_*.py"))+[
        Path("tests")/(n+".py") for n in ("normal_renewal_package","test_renewal_relay","test_offline_renewal","test_founding_prepare","test_founding_issuance","test_founding_observation_report","test_single_founding_issuance","test_offline_issuance_commands","test_transition_approval","test_node_founding_enroll","test_node_founding_approval","test_node_first_release_signing","test_node_writer_evidence","test_node_layout_fleet")]:
        report=Path(tmp)/(p.stem+".xml")
        check(p.stem,["-m","pytest","--noconftest","-vv","--tb=short","--junitxml="+str(report),str(p)],env,report)
print("failures",len(failed))
sys.exit(bool(failed))