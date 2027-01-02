"""Offline receipt verification. This never starts a container or contacts the registry."""
from pathlib import Path
import hashlib,json,zipfile
from continuity import require

def sha(path):
    require(path.is_file() and not path.is_symlink(),"file type")
    with path.open("rb") as stream:return hashlib.file_digest(stream,"sha256").hexdigest()

def verify(folder,zip_path=None):
    fixed=Path(__file__).with_name("continuous-draft")/"backend-825de23c.json"
    require(sha(fixed)=="13ebfc68eca6d7a58976014cd9d1a15310e544e7076bd7880dff7483328b5a37","authority changed")
    a=json.loads(fixed.read_bytes())
    if zip_path is not None:
        require(sha(zip_path)==a["zipSha256"],"wrong ZIP")
        with zipfile.ZipFile(zip_path) as archive:
            require(sorted(archive.namelist())==sorted(a["files"]),"ZIP file list")
            for name,h in a["files"].items():
                with archive.open(name) as stream:
                    require(hashlib.file_digest(stream,"sha256").hexdigest()==h,"ZIP member")
    require(not folder.is_symlink() and {p.name for p in folder.iterdir()}==set(a["files"]),"file list")
    for name,h in a["files"].items():require(sha(folder/name)==h,"archive file changed")
    for name in ("evidence.json","verified.json"):
        d=json.loads((folder/name).read_bytes())
        require(d["kind"]=="official" and str(d["run"])==str(a["run"]) and d["attempt"]==1 and
                d["tree"]==a["tree"] and d["revision"]==a["revision"] and d["archive"]==a["files"]["backend.tar"],"producer")
        if name=="evidence.json":
            require(d["dockerImageId"]==a["engine"] and d["manifest"]==a["manifest"] and d["imageId"]==a["imageId"],"image")
        else:require(d["publishable"] is True and d["image"] in (a["manifest"],a["imageId"]),"not released")
    return d["executable"]
