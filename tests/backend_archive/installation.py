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
    values.append(socket.gethostname())
    return any(len(v)>=8 and v.encode() in data for v in values) or bool(re.search(rb"/home[/]runner(?:/|\b)|/github/workspace/|/Users/[^/\s]+/",data))
def member(stage,i,m,head,data,labels,compression):
    return dict(layer=i,stage=stage,path=m.name,category=category(m.name) if m.isfile() else
        "directory" if m.isdir() else "link" if m.issym() or m.islnk() else "special",
        header=sha(head),file=sha(data) if m.isfile() else None,bytes=len(data),
        buildEnvironment=environment(head) or environment(data),matches=sorted(labels),compression=compression)
def complete(rows,proofs,counts):
    totals=Counter()
    for row in rows:
        totals[row["stage"]+"/"+row["category"]]+=1
        if row["buildEnvironment"]:counts["builder-value"]+=1
        if row["matches"]:
            proof=proofs.get(row["path"],{})
            if proof.get("file")!=row["file"]:counts["missing-layer-proof"]+=1
            elif row["compression"]=="package" and not ("wheel" in proof or "deb" in proof or "base" in proof):counts["compression-origin"]+=1
    need({"apt-dpkg","pip"}=={r["stage"] for r in rows},"installation coverage")
    print("INSTALL_CHECKED",len(rows),dict(sorted(totals.items())),flush=True)
    return dict(totals=totals,entries=rows)
