from sealed import *
import io
def test(root):
    from transport import args,import_public,encrypt
    gpg=Path("/usr/bin/gpg")
    need(os.environ["GITHUB_REF"]=="refs/heads/ci/codex/seal-test" and os.environ["GITHUB_RUN_ATTEMPT"]=="1")
    def generate(name):
        d=root/name
        d.mkdir(mode=0o700)
        sp.run(args(gpg,d)+["--pinentry-mode","loopback","--passphrase","","--quick-gen-key",name,"rsa3072","encr","1d"],check=True,capture_output=True)
        fpr=sp.check_output(args(gpg,d)+["--with-colons","--list-keys"],stderr=sp.DEVNULL).decode().split("fpr:::::::::")[1].split(":")[0]
        return d,fpr
    key,recipient=generate("first")
    other,wrong=generate("second")
    src=root/"src"
    src.mkdir()
    def put(name,x):
        path=src/name
        path.write_bytes(encode(x))
        return pin(path)
    identity=dict(kind="synthetic",attempt=1,run=os.environ["GITHUB_RUN_ID"],tree="b"*40,revision="c"*40,
                  recipient=recipient,gpg=pin(gpg),tool=pin(Path(__file__).with_name("sealed.py")),transport=pin(Path(__file__).with_name("transport.py")),workflow=os.environ["GITHUB_SHA"])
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
    reject(lambda:seal(src,pub,identity,wrong,gpg,key))
    reject(lambda:seal(src,pub,dict(identity,kind="official"),recipient,gpg,key))
    need(not pub.exists())
    authority=seal(src,pub,identity,recipient,gpg,key)
    cipher=pub/CIPHER
    def get(path=cipher,secret=key,expected=identity):
        receive(path,output,dict(authority,cipher=pin(path)),expected,secret,gpg,pin(gpg))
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
        changed.write_bytes(sp.check_output(encrypt(gpg,key,recipient),input=buf.getvalue(),stderr=sp.DEVNULL))
        reject(lambda:get(changed))
    need(data[0]==0x85)
    split=3+int.from_bytes(data[1:3],"big")
    need(data[split]==0xd4)
    for val in (data[:split]+data,data[:4]+bytes(8)+data[12:],data[:split]+b"\xc9"+data[split+1:],data+b"extra",b"\xc3"+data):
        changed.write_bytes(val)
        reject(lambda:get(changed))
    get()
    try:get()
    except ValueError:pass
    else:raise AssertionError("existing destination")
    need(inspect(output,identity)==authority["files"])
    print("SYNTHETIC_SEAL_ROUNDTRIP_AND_REFUSALS_OK")
    windows="F3413FCE923217A71BFD5FC4FF1531E74461F3A6"
    public=Path(__file__).with_name("synthetic.asc").read_bytes()
    need(digest(public)=="3658db0352070108528314cc7f6f2f66576bd4c382e8bdde7f5a200c4c5bb2cd")
    sender=root/"sender"
    sender.mkdir(mode=0o700)
    import_public(gpg,sender,public,windows)
    authority=seal(src,Path.cwd()/"dummy",dict(identity,recipient=windows),windows,gpg,sender)
    print("DUMMY_RECORD",encode(authority).decode())
if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:test(Path(tmp))
