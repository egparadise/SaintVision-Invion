"""Prepare an exact candidate outside the live hosts file; preserve unrelated entries."""
import hashlib
import ipaddress
from pathlib import Path
import re
import sys

def prepare(source,destination,name,target,prior,approved):
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=approved or destination.exists():raise ValueError()
    if not re.fullmatch(r"[A-Za-z0-9.-]+",name) or "." not in name:raise ValueError()
    name=name.lower().rstrip(".")
    addr=str(ipaddress.ip_address(target))
    lines=raw.splitlines(keepends=True);found=False
    for i,b in enumerate(lines):
        clean=b.split(b"#",1)[0].split()
        if not clean:continue
        if name.encode() not in [x.lower().rstrip(b".") for x in clean[1:]]:continue
        if found or prior=="absent" or len(clean)!=2 or str(ipaddress.ip_address(clean[0].decode()))!=str(ipaddress.ip_address(prior)):raise ValueError()
        lines[i]=b.replace(clean[0],addr.encode(),1);found=True
    if not found:
        if prior!="absent":raise ValueError()
        nl=b"\r\n" if b"\r\n" in raw else b"\n"
        if raw and not raw.endswith(b"\n"):lines.append(nl)
        lines.append(addr.encode()+b" "+name.encode()+nl)
    output=b"".join(lines)
    with destination.open("xb") as f:f.write(output)
    print(hashlib.sha256(output).hexdigest())
if __name__=="__main__":
    try:prepare(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])
    except Exception:sys.exit("HOSTS_CANDIDATE_REFUSED")

