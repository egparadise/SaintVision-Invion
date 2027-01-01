"""Local owner commands. Never install this as an SSH forced command."""
from pathlib import Path
import os
import sys

import issuance_transfer as t
from node_overlap_authorization import uuid_text
from node_transition_approval import HEX, require, digest
from node_issuance_authority import append, parse
from node_overlap_recovery import canonical
import owner_recovery as r
import owner_vault as vault


def pc3(command,args):
    import fcntl
    require(os.geteuid()==0,"PC3 root terminal only")
    fd=os.open(t.secure(t.EX),os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if command=="origin":
            tenant,epoch,pc2,pc5=args
            uuid_text(tenant)
            uuid_text(epoch)
            folder=t.secure(t.TRUST/"issuance/recovery"/tenant)
            require(not any(folder.iterdir()) and folder.stat().st_mode & 0o777==0o700
                    and HEX.fullmatch(pc2) and HEX.fullmatch(pc5) and pc2!=pc5,"not an empty, new origin")
            raw=canonical(dict(tenant=tenant,epoch=epoch,pc2=pc2,pc5=pc5))
            append(folder/"origin.json",raw)
            print("New origin",digest(raw))
            return
        state=t.secure(Path(t.read(t.TRUST/"layout-state").decode("utf8").strip()))
        if command=="close":
            token,=args
            number,pin=r.retired(t,token,state)
            print("Recovery ledger closed",number,pin)
        else:
            require(command=="audit","unknown custody action")
            token,seq,expected=args
            raw=t.read(t.paths("import",token)[0])
            folder=r.latest(t,raw,int(seq),expected)
            require(raw==t.read(folder/(seq+".request")),"wrong last request")
            require(r.retired(t,token,state)==(int(seq),expected),"active journal differs")
            print("Matched local PC3 head",seq,expected)
    finally:
        os.close(fd)


def main():
    command,*args=sys.argv[1:]
    win=os.name=="nt"
    if command=="seal":
        tenant,=args
        require(win or os.geteuid()==0,"owner terminal only")
        vault.seal(t,"pc5" if win else "pc2",tenant)
    elif command=="store":
        role,name=args
        require(win and role in ("pc2","pc5") and sys.stdin.isatty(),"PC5 owner only")
        vault.store(t,role,name)
    else:
        require(not win and command in ("close","audit","origin"),"unknown command")
        pc3(command,args)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("STOP: owner recovery not confirmed ("+type(exc).__name__+")")
