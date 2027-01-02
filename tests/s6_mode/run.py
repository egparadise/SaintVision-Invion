"""Hosted synthetic fixture only. Never print a command, input, DSN or terminal transcript."""
import hashlib, json, os, re, shlex, shutil, subprocess, sys, time, traceback
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import pexpect, psycopg, pytest
from sqlalchemy.engine import URL
from cryptography.hazmat.primitives import serialization as ser

rev = "825de23c349467ee959921bf426ded0194bdb7a8"
repo = Path.cwd()
private = Path("/root/s6-trial")
home = Path("/etc/saintvision/handover")
channel = Path("/run/sv-install-db")
blocks = json.loads(Path(__file__).with_name("blocks.json").read_bytes())
def pin(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def paste(n, steps=(), reject=False, **values):
    values.update(REPO=repo, PRIVATE=private, APPROVED_SHA=rev)
    source = blocks["T0"] + "\n" + blocks["T1"] + "\n" + blocks[n]
    code = re.sub(r"\b([A-Z][A-Z0-9_]*)='<[^'\n]+>'", lambda m: m[1]+"="+shlex.quote(str(values[m[1]])),source)
    child = pexpect.spawn("/bin/bash",["--noprofile","--norc","-c",code],encoding="utf-8",echo=False,timeout=45)
    out = ""
    for prompt, answer in steps:
        which = child.expect_exact([prompt,pexpect.EOF])
        out += child.before
        if which:
            break
        child.sendline(answer)
    else:
        child.expect(pexpect.EOF)
        out += child.before
    child.close()
    if child.exitstatus is None or (child.exitstatus != 0) != reject or "Traceback" in out:
        print("BLOCK_ERROR",n,child.exitstatus,[s for s in ("중단:", "DB 접속 확인", "Traceback", "Permission denied", "ModuleNotFoundError", "No such file") if s in out],flush=True)
        raise AssertionError("terminal")
    assert ("종료 코드 "+str(child.exitstatus)) in out.splitlines()
    return out

@contextmanager
def access():
    fields = dict(OUT=private,PIN=pin(private/"data-services.json"),LEDGER="none",WHO="none")
    try:
        assert "INSTALL_DB_OPEN " in paste("256",STEP="open",**fields)
        assert {p.name for p in channel.iterdir()}=={"pass","service.conf","login"}
        yield
    finally:
        assert "INSTALL_DB_CLOSED" in paste("256",STEP="close",**fields) and not channel.exists()
        print("S6_ACCESS_CLOSED",flush=True)

def seed():
    word=os.urandom(32).hex()
    box="saintvision-postgres"
    subprocess.run(["docker","run","-d","--name",box,"-p","127.0.0.1:5432:5432","-v","s6-data:/var/lib/postgresql/data","-e","POSTGRES_DB=saintvision","-e","POSTGRES_PASSWORD","postgres:16"],env=dict(os.environ,POSTGRES_PASSWORD=word),capture_output=True,check=True)
    meta=json.loads(subprocess.check_output(["docker","inspect",box]))[0]
    (private/"data-services.json").write_text(json.dumps(dict(project="trial",postgres=dict(volume="s6-data",image=meta["Image"],container=meta["Id"]))))
    (private/"server.env").write_text(f"INV_RELEASE_COMPOSE_PROJECT=trial\nINV_POSTGRES_VOLUME=s6-data\nPOSTGRES_PASSWORD={word}\n")
    owner=psycopg.conninfo.make_conninfo(user="postgres",password=word,host="127.0.0.1",dbname="saintvision",port=5432)
    for _ in range(60):
        try:
            psycopg.connect(owner,connect_timeout=2).close()
            break
        except psycopg.Error:
            time.sleep(1)
    else:
        raise TimeoutError()
    url=URL.create("postgresql+psycopg",username="postgres",password=word,host="127.0.0.1",port=5432,database="saintvision").render_as_string(hide_password=False)
    subprocess.run([sys.executable,"-B","-m","alembic","upgrade","0091_single_operator_approval"],env=dict(os.environ,INV_DATABASE_URL=url,INV_MIGRATION_DSN=url),capture_output=True,check=True)
    sys.path[:0]=[str(repo/p) for p in ("tests/integration","tests","tools","src","services/control-plane/src","deploy/lan")]
    import conftest as suite, test_approval_mode_command as fixture
    env=suite.env.__wrapped__(SimpleNamespace(owner=owner,runtime=owner),SimpleNamespace())
    with pytest.MonkeyPatch.context() as mp:
        gen=fixture.m.__wrapped__(env,private/"inputs",mp)
        d=next(gen)
    shutil.copytree(d.path/"trust",home.parent/"node-transition-approval")
    result=d.owner.execute("SELECT result_sha256 FROM inv.login_measurements WHERE tenant_id=%s AND measurement_id=%s",(d.t,d.measurement)).fetchone()[0]
    gen.close()
    print("S6_DB_0091_FIXTURE_OK",flush=True)
    return d,result

def main():
    assert os.geteuid()==0 and os.environ["GITHUB_ACTIONS"]=="true" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    assert os.environ["GITHUB_REF"]=="refs/heads/ci/codex/s6-mode-isolated"
    assert subprocess.check_output(["git","rev-parse","HEAD"]).decode().strip()==rev and not channel.exists()
    os.umask(0o077)
    private.mkdir()
    home.mkdir(parents=True)
    pc5=private/"pc5"
    pc5.mkdir()
    for n,b in blocks.items():
        print("SOURCE",n,hashlib.sha256(b.encode()).hexdigest(),flush=True)
    auth=private/"out/public/auth-config.js"
    auth.parent.mkdir(parents=True)
    auth.write_bytes(b"// Synthetic config only\n")
    for _ in range(2):
        assert "AUTH_SEND_READY "+pin(auth) in paste("291",OUT=auth.parent.parent,AUTH=pin(auth)).splitlines()
    paste("291",OUT=auth.parent.parent,AUTH="0"*64,reject=True)
    shutil.copyfile(home/"screen/auth-config.js",pc5/auth.name)
    assert pin(pc5/auth.name)==pin(auth)
    print("S6_AUTH_COPY_OK",flush=True)
    d,result=seed()
    fields=dict(TENANT=d.t,MEASUREMENT=d.measurement,RESULT=result,PRODUCT_DIR=d.path/"trust/issuance")
    doc=home/"mode-enable/enable.json"
    decision=private/"s6-owner/decision.txt"
    sentence="Disposable synthetic operator decision"
    reason="Isolated test only"
    steps=[("소유자의 결정문 한 줄을 적으세요",sentence),("그 결정의 사유 한 줄을 적으세요",reason),("한 사람 방식을 켜기로 결정했을 때만 위 USER_ID를 적으세요",d.user)]
    with access():
        assert "적지 않아 멈췄습니다. 아무것도 만들지 않았습니다" in paste("292",[(steps[0][0],"")],reject=True,**fields)
        assert not decision.exists() and not doc.exists()
    print("S6_EMPTY_DECISION_STOP_OK",flush=True)
    with access():
        for _ in range(2):
            out=paste("292",steps,**fields)
            assert "ENABLE_READY "+pin(doc) in out.splitlines() and "DECISION_SHA "+pin(decision) in out.splitlines()
        frozen=pin(doc),pin(decision)
        paste("292",[(steps[0][0],"Different input"),*steps[1:]],reject=True,**fields)
        assert frozen==(pin(doc),pin(decision)) and decision.read_text()==sentence+"\n"
        data=json.loads(doc.read_bytes())
        assert data["operatorPersonId"]==d.person and data["measurementResultSha256"]==result and data["decisionSha256"]==pin(decision)
    remote=pc5/doc.name
    shutil.copyfile(doc,remote)
    assert pin(remote)==pin(doc)
    key=pc5/"operator.pk8"
    phrase=os.urandom(20).hex()
    key.write_bytes(d.key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(phrase.encode())))
    signed=remote.with_suffix(".sig")
    child=pexpect.spawn(sys.executable,["-IB","tools/approval_mode.py","sign-enable","--document",str(remote),"--key",str(key),"--out",str(signed)],encoding="utf-8",echo=False,timeout=30)
    child.expect_exact("Key passphrase: ")
    child.sendline(phrase)
    child.expect(pexpect.EOF)
    child.close()
    assert child.exitstatus==0 and phrase not in child.before
    sig=doc.with_suffix(".sig")
    shutil.copyfile(signed,sig)
    assert pin(sig)==pin(signed)
    assert "APPROVALS_OPEN 0" in paste("157",TENANT=d.t).splitlines()
    args=dict(TENANT=d.t,ENABLE_HASH=pin(doc),SIGNATURE_HASH=pin(sig))
    expected="SINGLE_ENABLED "+str(data["previousVersion"]+1)+" "+pin(doc)
    with access():
        assert "전송 지문" in paste("294",reject=True,**dict(args,SIGNATURE_HASH="0"*64))
        assert paste("294",[("적용하려면 위 조직 UUID를 적으세요",d.t)],**args).splitlines().count(expected)==1
    with access():
        assert paste("294",**args).splitlines().count(expected)==1
    print("S6_ENABLE_AND_RECHECK_OK",flush=True)

try:
    main()
except Exception as exc:
    print(type(exc).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
    sys.exit(1)
