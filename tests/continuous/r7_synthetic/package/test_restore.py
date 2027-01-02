"""Windows synthetic Keycloak integration. No host/production connections."""
import json, os, shutil, subprocess as sp, tarfile, tempfile, time, zipfile
from pathlib import Path
import restore
fixture=Path(os.environ["TEMP"])/"sv-rehearsal-b11b7af41d3b"
with tempfile.TemporaryDirectory(prefix="sv-r4-test-") as d:
    root=Path(d)
    for z in ("jdk.zip","kc.zip"):
        with zipfile.ZipFile(fixture/z) as f:f.extractall(root)
    os.environ["JAVA_HOME"]=str(next(root.glob("zulu*/bin/java.exe")).parent.parent)
    kc=root/"keycloak-26.4.7"
    cfg=root/"input.json";cfg.write_text(json.dumps({"realm":"saintvision","enabled":True,"users":[{"username":"fixture-1","enabled":True},{"username":"fixture-2","enabled":True}]}))
    env={k:v for k,v in os.environ.items() if not k.startswith(("KC_","QUARKUS_","JAVA_OPTS"))}
    env.update(KC_CACHE="local",JAVA_OPTS_KC_HEAP="-Xms96m -Xmx512m")
    sp.run([str(kc/"bin/kc.bat"),"import","--file",str(cfg),"--db=dev-file"],env=env,stdout=sp.DEVNULL,stderr=sp.DEVNULL,check=True,timeout=240)
    blob=root/"synthetic.tar"
    with tarfile.open(blob,"w") as a:a.add(kc/"data",arcname=".")
    (kc/"data").rename(root/"seed-data")
    jobs=root/"jobs";jobs.mkdir()
    cutoff=int(time.time()*1000)
    def execute(expected,inject=None):
        return restore.collect(jobs,kc,lambda p:shutil.copyfile(blob,p),expected,cutoff,inject)
    h=restore.digest(blob)
    try:execute("0"*64)
    except ValueError:pass
    else:raise AssertionError()
    assert not list(jobs.iterdir())
    print("bad hash and cleanup PASS",flush=True)
    result=execute(h)
    assert result["saintvision"]==(2,None,True) and result["master"][0]==0 and not list(jobs.iterdir())
    print("real admin API count, master subtraction, absent history, cleanup PASS",flush=True)
    def fail():raise ArithmeticError("synthetic after API")
    try:execute(h,fail)
    except ArithmeticError:pass
    else:raise AssertionError()
    assert not list(jobs.iterdir()) and restore.digest(blob)==h
    print("post-API injected failure and cleanup PASS",flush=True)

