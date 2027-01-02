import hashlib,sys,zipfile,shutil,json
from pathlib import Path
def pin(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,"sha256").hexdigest()
root=Path('/root/s04-input')
root.mkdir(mode=0o700)
a=json.loads(Path(__file__).with_name("approved.json").read_bytes())
for role,digest,files in [
 ("backend",a["authority"]["zipSha256"],a["authority"]["files"]),
 ("node","a12be66b7c2938fc02aaac5ad3321a974b3660a9f6152208d85bfbab96ec4f92",{"node-image.tar":a["cards"][0]["node"]["archive"]}),
 ("manager","dc1212218da31c267c91e91b73eb23b5705c227432bbc0471f85936d37821214",{"pc5-manager.tar":a["cards"][1]["manager"]["archive"]})]:
    z=Path(sys.argv[1])/(role+".zip")
    assert pin(z)==digest
    with zipfile.ZipFile(z) as archive:
        for member,h in files.items():
            assert Path(member).name==member and archive.namelist().count(member)==1
            with archive.open(member) as src,(root/member).open("xb") as out:shutil.copyfileobj(src,out)
            assert pin(root/member)==h
    print("S04_PIN_OK",role)
