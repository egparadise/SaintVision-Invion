"""Only compile and read, never import or execute the files being checked."""
import hashlib,importlib.util,json,os,py_compile,re,struct,sys,tempfile,types
from pathlib import Path
def digest(b):return hashlib.sha256(b).hexdigest()
def paths(code,path):
    return code.co_filename==path and all(paths(c,path) for c in code.co_consts if isinstance(c,types.CodeType))
def verify(path):
    m=re.fullmatch(r"(/usr/local/lib/python3\.12/site-packages/[\w./+-]*?)__pycache__/([\w.-]+)\.cpython-312(?:\.opt-([12]))?\.pyc",path)
    if not m:return ["name"]
    src=Path(importlib.util.source_from_cache(path))
    file=Path(path)
    if src.resolve()!=src or file.resolve()!=file or not src.is_file() or not file.is_file():return ["source"]
    cache=file.read_bytes()
    raw=src.read_bytes()
    mode=int(m[3] or "0")
    if cache[:8]!=importlib.util.MAGIC_NUMBER+b"\0"*4:return ["header"]
    if struct.unpack("<II",cache[8:16])!=(int(src.stat().st_mtime)&0xffffffff,len(raw)&0xffffffff):return ["timestamp-size"]
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)/"result"
        py_compile.compile(str(src),cfile=str(dest),dfile=str(src),doraise=True,optimize=mode,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        if dest.read_bytes()[16:]!=cache[16:]:return ["bytecode"]
    code=compile(raw,str(src),"exec",dont_inherit=True,optimize=mode)
    if not paths(code,str(src)):return ["embedded-path"]
    return ["ok",digest(cache),str(src)[1:],digest(raw),mode]
result={}
for path in json.load(sys.stdin):
    try:result[path]=verify("/"+path)
    except Exception:result[path]=["error"]
print(json.dumps(result))
