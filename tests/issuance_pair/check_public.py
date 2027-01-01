"""Fail before publishing unreviewed files or sensitive literals. Never echo matching data."""
import ipaddress
from pathlib import Path
import re
import subprocess
import sys


def scan(data):
    blocked = [
        rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
        rb"(?i)gh[pousr]_[a-z0-9]{30,}|github_pat_[a-z0-9_]{30,}|AKIA[A-Z0-9]{16}",
        rb"(?i)postgres(?:ql)?(?:[+]psycopg)?://[^\s:/]+:[^\s/]+@",
        rb"(?i)[a-z]:[\\/](?:users|project)[\\/]|/h[o]me/[^/\s]+/",
        rb"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b",
        rb"(?i)(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])",
    ]
    if any(re.search(pattern, data) for pattern in blocked):
        raise ValueError("restricted literal")
    for addr in re.findall(rb"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])",data):
        ip=ipaddress.ip_address(addr.decode())
        if not ip.is_unspecified and not ip.is_loopback and ip not in ipaddress.ip_network("192.0.2.0/24"):
            raise ValueError("non-fixture address")


def git(*args):
    return subprocess.check_output(["git",*args])


if __name__=="__main__":
    base="8c139864"
    names=git("diff","--cached","--name-only","-z",base).split(b"\0")
    for raw in filter(None,names):
        name=raw.decode()
        if not name.startswith(("docs/vault/","tests/issuance_pair/")) and name not in (
            "tools/founding_prepare.py","tests/test_founding_prepare.py","docs/founding-prepare.md",
            ".github/workflows/founding-prepare.yml"):
            raise SystemExit("unexpected path")
        try:
            changes=git("diff","--cached","-U0",base,"--",name)
            if any(line.startswith(b"Binary files") for line in changes.splitlines()):
                raise ValueError("binary")
            scan(b"\n".join(x for x in changes.splitlines() if x.startswith(b"+") and not x.startswith(b"+++")))
        except ValueError as err:
            print("Blocked",name,str(err))
            sys.exit(1)
    print("Checked added lines in",len(names)-1,"files")
