import base64, gzip, hashlib, json, re, subprocess, time
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

blocks = json.loads(Path("k1-input.json").read_bytes())
assert blocks["378"] == Path("stop-recheck.md").read_text().split('```bash\n')[1].split('\n```')[0]
mapping = {"후보 저장소 폴더":"/opt/saintvision-repo","최종 승인 SHA 40자":"825de23c349467ee959921bf426ded0194bdb7a8",
           "비공개 작업 폴더":"/root","조직 UUID":"11111111-1111-4111-8111-111111111111","복구 세대 UUID":"22222222-2222-4222-8222-222222222222",
           "admin.dsn이 있는 보호된 상태 폴더의 절대 경로":"/root/state","새로 만든 빈 보호 폴더의 절대 경로":"/root/out",
           "NB-136b의 STATE":"/root/state","NB-136b의 OUT":"/root/out"}
ssh = ["ssh","-F","/dev/null","-i","trial","-o","IdentitiesOnly=yes","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
       "-o","UserKnownHostsFile=hosts","-p","32456","127.0.0.1","sudo -n bash -s"]
def run(names, failure=False):
    script = "set -e\n" + "\n".join(blocks[n] for n in ["T0","T1",*names]) + "\n"
    for k,v in mapping.items():
        script = script.replace("<"+k+">", v)
    subprocess.run(["bash","-n"],input=script,text=True,check=True)
    start=time.monotonic()
    p=subprocess.run(ssh,input=script,text=True,capture_output=True,timeout=60)
    print(names, p.returncode, round(time.monotonic()-start,3),flush=True)
    if failure:
        assert p.returncode != 0 and "STOP_RECHECK_OK" not in p.stdout and "STOP_SIGNATURE_PLACED" not in p.stdout and "원래 정지 상태" in p.stderr
    elif p.returncode:
        raise RuntimeError(p.stderr[-800:])
    return p.stdout
# Capture and print in one session, then disconnect before the simulated signer.
# A person reads the PIN on the first terminal. Feed the same digest back to NB-258a.
blocks["258a"]=blocks["258a"].replace("'<NB-136b가 낸 해시>'",'$(sha256sum /root/out/stopped.json | cut -d" " -f1)')
out=run(["136b","258a"])
pin=re.search(r"capture OK ([0-9a-f]{64})",out)[1]
mapping["NB-136b가 낸 해시"]=pin
length,sha,lines=re.search(r"SVSTOP1 (\d+) ([0-9a-f]{64})\n([A-Za-z0-9+/=\n]+)-----",out).groups()
body="".join(lines.split())
assert len(body)==int(length) and hashlib.sha256(body.encode()).hexdigest()==sha
raw=gzip.decompress(base64.b64decode(body))
assert hashlib.sha256(raw).hexdigest()==pin
doc=json.loads(raw)
key=Ed25519PrivateKey.generate()
message=doc["purpose"].encode()+b"\0"+raw
sig=key.sign(message)
s=base64.b64encode(sig).decode()
mapping["NB-258b가 낸 세 줄"]=f"SVSIG1 88 {hashlib.sha256(s.encode()).hexdigest()}\n{s[:64]}\n{s[64:]}"
out=run(["378","258c"])
assert f"STOP_RECHECK_OK {pin} {doc['expires']}" in out and "STOP_SIGNATURE_PLACED" in out
read=lambda path:subprocess.check_output(["sudo","cat","/root/out/stopped."+path])
installed = read("json")
assert installed == raw
key.public_key().verify(read("sig"), doc["purpose"].encode()+bytes([0])+installed)


def negative(label, content, expected):
    # Separate unsigned input for each rejected sequence. Never change the original file.
    folder="/root/negative-"+label
    subprocess.run(["sudo","install","-d","-m700",folder],check=True)
    subprocess.run(["sudo","tee",folder+"/stopped.json"],input=content,stdout=subprocess.DEVNULL,check=True)
    subprocess.run(["sudo","chmod","600",folder+"/stopped.json"],check=True)
    mapping["NB-136b의 OUT"]=folder
    mapping["NB-136b가 낸 해시"]=expected
    run(["378","258c"],True)
    subprocess.run(["sudo","test","!","-e",folder+"/stopped.sig"],check=True)
    print("REFUSED BEFORE INSTALL",label,flush=True)


negative("pin",raw,"0"*64)
expired=json.dumps({**doc,"expires":"2020-01-01T00:00:00+00:00"},sort_keys=True,separators=(",",":")).encode()
negative("expired",expired,hashlib.sha256(expired).hexdigest())
for field in ("tenant","epoch"):
    label="조직 UUID" if field=="tenant" else "복구 세대 UUID"
    original=mapping[label]
    mapping[label]="33333333-3333-4333-8333-333333333333"
    negative(field,raw,pin)
    mapping[label]=original
import psycopg
with psycopg.connect("host=127.0.0.1 port=35432 dbname=postgres user=postgres password=fixture"):
    negative("live",raw,pin)
subprocess.run(["docker","start","-a","saintvision-worker"],check=True)
negative("restarted",raw,pin)
assert read("json")==raw and read("sig")==sig
print("STOP RECHECK PASS reconnect, original expiry, signature, wrong PIN, expiry, restarted then stopped")
