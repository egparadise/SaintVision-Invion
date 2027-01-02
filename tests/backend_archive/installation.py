"""Record each post-base installation member, including overwritten and removed paths."""
from receive_images import sha,need
from collections import Counter
from pathlib import Path
import os,socket,re
def installation_stage(command):
    if "apt-get update" in command and "apt-get install" in command:return "apt-dpkg"
    if "pip install" in command:return "pip"
    if command.startswith(("COPY ","WORKDIR ","RUN ")) or " COPY " in command:return "application"
    raise ValueError("unknown image stage")
def category(name):
    if Path(name).name.startswith(".wh."):return "removal"
    if name.startswith("var/log/"):return "install-log"
    if name.startswith(("var/lib/dpkg/","var/lib/apt/","var/lib/debconf/")):return "package-database"
    if name.endswith(".pyc"):return "python-cache"
    if ".dist-info/" in name:return "python-metadata"
    if name.startswith("var/cache/") or name.endswith(".cache"):return "cache"
    if name.startswith("etc/") or name.endswith((".cfg",".conf",".ini")):return "configuration"
    if "/bin/" in name or name.startswith("bin/"):return "executable"
    if name.endswith(".py"):return "python-source"
    if name.startswith("usr/share/"):return "shared-data"
    if name.startswith(("usr/lib/","usr/local/lib/")):return "library"
    return "other"
def environment(data):
    values=[os.environ.get(k,"") for k in ("GITHUB_WORKSPACE","RUNNER_TEMP","RUNNER_TOOL_CACHE","RUNNER_WORKSPACE")]
    host=socket.gethostname()
    need(host,"missing host")
    if host.encode() in data or any(v and v.encode() in data for v in values):return "host"
    if re.search(rb"/home[/]runner(?:/|\b)|/github/workspace/",data):return "runner"
    if re.search(rb"/Users/[^/\s]+/",data):return "user-path"
    return False
def member(stage,i,m,head,data,labels,compression):
    return dict(layer=i,stage=stage,path=m.name,category=category(m.name) if m.isfile() else
        "directory" if m.isdir() else "link" if m.issym() or m.islnk() else "special",
        header=sha(head),file=sha(data) if m.isfile() else None,bytes=len(data),
        headerEnvironment=environment(head),contentEnvironment=environment(data),
        buildEnvironment=environment(head) or environment(data),matches=sorted(labels),compression=compression)
PUBLIC_WHEELS={
    "22486a15ea1ca42c1c4f7c3091bbe367887b8220a04ca3c44b29d806a81e95f6":"4f40c790f0cb384a793663331904117a914a50ef220b112c399d77f1463e3dd5",
    "b9bc97a8a887431738f1d974176329a08921f7f2543e17a62c9df4d72740f76b":"c18b4fe9ed584ef5bfa9e1296fd946ae282c2bc719b5961d7b69fc598174d348"}
def complete(rows,proofs,counts):
    totals=Counter()
    for row in rows:
        totals[row["stage"]+"/"+row["category"]]+=1
        proof=proofs.get(row["path"],{})
        matching=bool(row["file"] and proof.get("file")==row["file"])
        if (not row["headerEnvironment"] and row["contentEnvironment"]=="runner" and matching
            and "wheel" in proof and row["stage"]=="pip" and row["category"]=="python-metadata"
            and PUBLIC_WHEELS.get(sha(row["path"].encode()))==row["file"]):
            row["buildEnvironment"]=False
            row["verifiedExample"]="public-distribution"
            print("PUBLIC_EXAMPLE",row["category"],row["verifiedExample"],sha(row["path"].encode()),row["file"],flush=True)
        if row["buildEnvironment"]:
            counts["builder-value"]+=1
            print("ENVIRONMENT_HOLD",row["stage"],row["category"],row["headerEnvironment"],row["contentEnvironment"],matching,sha(row["path"].encode()),row["file"],
                  sorted(set(proofs.get(row["path"],{}))&{"base","wheel","deb","source"}),flush=True)
        if row["matches"]:
            proof=proofs.get(row["path"],{})
            if proof.get("file")!=row["file"]:counts["missing-layer-proof"]+=1
            elif row["compression"]=="package" and not ("wheel" in proof or "deb" in proof or "base" in proof):counts["compression-origin"]+=1
    need({"apt-dpkg","pip"}=={r["stage"] for r in rows},"installation coverage")
    print("INSTALL_CHECKED",len(rows),dict(sorted(totals.items())),flush=True)
    return dict(totals=totals,entries=rows)

def detector():
    import ctypes as c
    lib=c.CDLL("libmagic.so.1")
    lib.magic_open.argtypes=[c.c_int]
    lib.magic_open.restype=c.c_void_p
    lib.magic_load.argtypes=[c.c_void_p,c.c_char_p]
    lib.magic_buffer.argtypes=[c.c_void_p,c.c_char_p,c.c_size_t]
    lib.magic_buffer.restype=c.c_char_p
    cookie=lib.magic_open(0x10)
    need(cookie and lib.magic_load(cookie,None)==0,"type database")
    def archive(name,data):
        mime=lib.magic_buffer(cookie,data,min(len(data),262144))
        need(mime,"unclassified data")
        ext=Path(name.lower()).suffix
        return (ext in {".gz",".tgz",".zip",".whl",".jar",".xz",".bz2",".zst",".tar",".lz4",".7z",".rar",".lzma",".z",".cab",".deb",".br",".lzo",".lz",".cpio",".rpm",".war",".ear",".tbz2",".txz"}
            or data.startswith((b"\x1f\x8b",b"PK\x03\x04",b"PK\x05\x06",b"BZh",b"\xfd7zXZ",b"\x28\xb5\x2f\xfd",b"7z\xbc\xaf",b"\x04\x22\x4d\x18",b"Rar!",b"\x1f\x9d",b"!<arch>\n"))
            or data[257:262]==b"ustar" or bool(re.search(rb"zip|compressed|archive|gzip|lzma|rar-compressed|x-tar|x-xz|zstd|x-cpio|x-lz4|x-rpm|x-debian-package|x-iso9660",mime)))
    return archive

def binding(d,e,h):
    need(d["archive"]==e["archive"]==h and d["imageId"]==e["imageId"] and d["engineId"]==e["dockerImageId"],"inventory mismatch")
    report=d["installation"]
    need(Counter(r["stage"] for r in report["entries"])==report["expectedByStage"],"stage mismatch")
