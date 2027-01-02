"""Only run on a fresh hosted runner. No artifact or cache step."""
from sealed import *
import io
def test(root):
    age=Path("/usr/bin/age")
    kg=Path("/usr/bin/age-keygen")
    need(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ["GITHUB_REF"]=="refs/heads/ci/codex/seal-test")
    print("AGE_BUILD",sp.check_output([age,"--version"],stderr=sp.STDOUT,text=True).strip(),pin(age),pin(kg))
    def generate(name):
        path=root/name
        sp.run([kg,"-o",path],check=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        return path,sp.check_output([kg,"-y",path],stderr=sp.DEVNULL,text=True).strip()
    key,recipient=generate("first")
    other,wrong=generate("second")
    src=root/"src"
    src.mkdir()
    def put(name,x):
        path=src/name
        path.write_bytes(encode(x))
        return pin(path)
    identity=dict(kind="synthetic",attempt=1,run=os.environ["GITHUB_RUN_ID"],tree="b"*40,revision="c"*40,
                  recipient=digest(recipient.encode()),age=pin(age),workflow=os.environ["GITHUB_SHA"])
    archive=put("backend.tar",["test"])
    e=put("evidence.json",dict(identity,archive=archive,dockerImageId="config",imageId="config",manifest="manifest"))
    p=put("packages.json",dict(archive=archive))
    a=put("audit.json",dict(archive=archive,distributions=put("distributions.json",{}),
          allowlist=put("allow.json",{}),publicBlobs=put("public-blobs.json",{})))
    put("verified.json",dict(identity,archive=archive,packages=p,audit=a,evidence=e,image="config"))
    pub=root/"published"
    output=root/"received"
    def reject(call):
        try:call()
        except (ValueError,OSError,sp.CalledProcessError,tarfile.TarError):pass
        else:raise AssertionError("accepted unexpected input")
        need(not output.exists())
    reject(lambda:seal(src,pub,identity,wrong,age))
    reject(lambda:seal(src,pub,dict(identity,kind="official"),recipient,age))
    need(not pub.exists())
    authority=seal(src,pub,identity,recipient,age)
    cipher=pub/CIPHER
    def get(path=cipher,secret=key,expected=identity):
        receive(path,output,dict(authority,cipher=pin(path)),expected,secret,age,pin(age))
    reject(lambda:get(secret=other))
    reject(lambda:get(expected=dict(identity,run="different")))
    changed=root/"changed"
    data=cipher.read_bytes()
    for val in (data[:-16],data[:-1]+bytes([data[-1]^1])):
        changed.write_bytes(val)
        reject(lambda:get(changed))
    for names in (NAMES[:-1],NAMES+("extra",),NAMES+(NAMES[-1],),("../unsafe",)+NAMES[1:]):
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode="w") as t:
            for n in names:t.add(src/n if n in NAMES else src/NAMES[0],arcname=n)
        changed.write_bytes(sp.check_output([age,"-r",recipient],input=buf.getvalue(),stderr=sp.DEVNULL))
        reject(lambda:get(changed))
    get()
    need(inspect(output,identity)==authority["files"])
    print("SYNTHETIC_SEAL_ROUNDTRIP_AND_REFUSALS_OK")
if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:test(Path(tmp))
