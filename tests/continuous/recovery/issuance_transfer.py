"""Site-only public file transfer. Use installed, independently checked product modules."""
import argparse
import base64
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from uuid import UUID

PRODUCT = (Path.home()/"SaintVisionIssuance"/"product" if os.name == "nt"
           else Path("/opt/saintvision"))
sys.path[:0] = [str(PRODUCT/"tools"), str(PRODUCT/"deploy/lan"),str(Path(__file__).resolve().parent)]

import node_bootstrap_exchange as boot
import node_offline_renewal as regular
from node_issuance_authority import append, parse, verify
from node_overlap_recovery import canonical
from node_transition_approval import HEX, digest, require
from node_bootstrap_issuance import secure

TRUST = regular.TRUST
EX = TRUST/"issuance"/"exchange"
LIMIT = 65536
MODES = {"bootstrap":"node2", "request":"node3", "issue":"node2", "import":"node3", "sealed":"node2", "take":"node2", "release":"node3","todo":"node3","ledger":"node2","archive":"node3"}
NAMES = ("request.json", "approval.json", "response.json")


import owner_recovery as recovery
import owner_vault as vault


def public(data):
    require(0 < len(data) <= LIMIT and b"PRIVATE KEY" not in data.upper()
            and b"AGE-SECRET-KEY" not in data.upper(), "public frame required")
    return data


def read(path):
    st = secure(path).lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= LIMIT, "file refused")
    with path.open("rb") as f:
        current = os.fstat(f.fileno())
        require(os.path.samestat(st, current), "file replaced")
        raw = public(f.read(LIMIT+1))
        require(len(raw) == st.st_size and os.path.samestat(st, secure(path).lstat())
                and os.fstat(f.fileno()).st_mtime_ns == st.st_mtime_ns, "changed file")
        return raw


def save(path, data):
    public(data)
    if not os.path.lexists(path):
        append(path, data)
    require(read(path) == data, "existing file differs")


def send(stream, data):
    stream.write(base64.b64encode(public(data))+b"\n")
    stream.flush()


def receive(stream):
    line = stream.readline(4*((LIMIT+2)//3)+2)
    data = public(base64.b64decode(line.rstrip(b"\n"), validate=True))
    require(line == base64.b64encode(data)+b"\n", "bad transfer frame")
    return data


def paths(mode, token):
    if mode == "bootstrap":
        require(HEX.fullmatch(token), "64 lowercase filename digits required")
        return EX/(token+".json"), EX/(token+".ack")
    require(mode in MODES and str(UUID(token)) == token and UUID(token).version == 4, "job UUID required")
    folder = secure(EX/token)
    require(folder.is_dir(), "prepare private exchange directory first")
    return tuple(folder/name for name in NAMES)


def reservation(data, token, answer=None):
    doc = parse(data)
    require(set(doc) == {"history","request"} and doc["request"]["nonce"] == token, "wrong reservation")
    req, history = doc["request"], doc["history"]
    boot.uuid_text(req["tenant"])
    _, plan, _ = boot.installation(TRUST, req["tenant"])
    certs, _ = boot.replay(TRUST, plan, history)
    boot.validate(plan, history, req, certs)
    require(boot.clock() < boot.utc(req["expires"]), "expired reservation")
    if answer is not None:
        require(len(answer) == 88, "only a detached acknowledgement is allowed")
        verify(TRUST, "bootstrap", answer.decode("ascii"), boot.ACK+canonical(req))


def renewal(raw, approval=None, response=None, *, pc3=False):
    if pc3:
        ca = read(TRUST/"issuance"/"renewal-ca.pem")
        body, issuer, current = regular.validate(raw, ca, regular.now())
    else:
        _, ca, body, issuer, current = regular.read_local(TRUST, raw)
    require(body["approvalMode"] == "single-operator" and 2 <= len(body["nodes"]) <= 5, "wrong cohort")
    if approval is not None:
        regular.verify_approval(TRUST, body, raw, approval, current, issuer)
    if response is not None:
        regular.check_result(raw, response, ca, regular.now())
    return issuer


def serve(role, source, sink):
    frame = parse(receive(source))
    mode, token = frame["mode"], frame["token"]
    require(set(frame) == {"mode","token"} and MODES[mode] == role, "not permitted on this host")
    if mode in ("take","release"):
        import owner_restore as restore
        if mode=="take":
            restore.take(sys.modules[__name__],token,source,sink)
        else:
            restore.release(sys.modules[__name__],token,sink)
        return
    if mode=="sealed":
        send(sink,vault.load_box(sys.modules[__name__],"pc2",token))
        return
    p = paths(mode,token)
    t=sys.modules[__name__]
    if mode=="todo":
        send(sink,canonical(dict(jobs=recovery.missing(t,token,read(p[0])))))
        return
    if mode=="ledger":
        raw,proof=read(p[0]),read(p[1])
        result=read(p[2]) if os.path.lexists(p[2]) else b"spent"
        send(sink,recovery.live(t,raw,proof,result,"node2"))
        return
    if mode=="archive":
        raw=read(p[0])
        proof,record=receive(source),receive(source)
        result=read(p[2]) if os.path.lexists(p[2]) else b"spent"
        recovery.archive(t,token,raw,proof,result,record)
        send(sink,digest(record).encode())
        return
    if mode == "bootstrap":
        raw = read(p[0])
        reservation(raw,token)
        send(sink,raw)
        answer = receive(source)
        require(read(p[0]) == raw, "request changed")
        reservation(raw,token,answer)
        save(p[1],answer)
        send(sink,digest(answer).encode())
    elif mode == "request":
        raw = read(p[0])
        renewal(raw,pc3=True)
        try:
            status=recovery.note(t,token,raw)
        except Exception:
            status=b"HOLD"
        send(sink,raw)
        send(sink,status)
    elif mode == "issue":
        raw, approval = receive(source), receive(source)
        renewal(raw,approval)
        save(p[0],raw)
        save(p[1],approval)
        send(sink,digest(raw+approval).encode())
        require(receive(source) == b"GET", "wrong response command")
        require(read(p[0]) == raw and read(p[1]) == approval, "changed source")
        result = read(p[2])
        issuer=renewal(raw,approval,result)
        send(sink,result)
    else:
        raw, approval, result = read(p[0]), receive(source), receive(source)
        issuer=renewal(raw,approval,result,pc3=True)
        save(p[1],approval)
        save(p[2],result)
        send(sink,digest(approval+result).encode())


@contextmanager
def connection(role,deadline=None):
    from renewal_relay import ssh, ENTRY, decode
    cfg = decode(read(TRUST/"issuance-transfer.json"))
    require(set(cfg) == {"node2","node3"} and cfg["node2"]["host"] != cfg["node3"]["host"]
            and cfg["node2"]["alias"] != cfg["node3"]["alias"]
            and cfg["node2"]["user"] == cfg["node3"]["user"] == "sv-issue"
            and cfg["node2"]["identity"] == cfg["node3"]["identity"], "fixed transfer endpoints required")
    cmd = ssh(cfg[role])
    require(cmd[-3:] == ["sudo","-n",ENTRY], "relay mismatch")
    cmd[-1] = "/opt/saintvision/issuance-transfer-"+role
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        timer=None
        if deadline is not None:
            import threading,time
            timer=threading.Timer(max(0,deadline-time.monotonic()),proc.kill)
            timer.daemon=True
            timer.start()
        try:
            yield proc.stdout, proc.stdin
            proc.stdin.close()
            require(proc.wait(timeout=15) == 0 and not proc.stdout.read(1), "remote failure")
        finally:
            if timer is not None:timer.cancel()
            if proc.poll() is None:
                proc.kill()


def confirmed(path, data):
    value = digest(data)
    print(path.name, "SHA256", value, flush=True)
    require(input("Retype SHA256 from source screen: ") == value, "hash mismatch")


def client(mode, token):
    p = paths(mode, token)
    with connection(MODES[mode]) as (source,sink):
        send(sink,canonical(dict(mode=mode,token=token)))
        if mode == "bootstrap":
            raw = receive(source)
            reservation(raw,token)
            confirmed(p[0],raw)
            save(p[0],raw)
            print("Use the separate PC5 acknowledgement terminal now.",flush=True)
            require(input("After acknowledgement, type SEND: ") == "SEND", "stopped")
            require(read(p[0]) == raw, "request changed")
            answer = read(p[1])
            reservation(raw,token,answer)
            send(sink,answer)
            require(receive(source) == digest(answer).encode(), "receipt mismatch")
        elif mode == "request":
            raw = receive(source)
            renewal(raw)
            if receive(source)!=b"NOTED":warn()
            confirmed(p[0],raw)
            save(p[0],raw)
        else:
            raw, approval = read(p[0]), read(p[1])
            renewal(raw,approval)
            if mode == "issue":
                send(sink,raw)
                send(sink,approval)
                require(receive(source) == digest(raw+approval).encode(), "transfer mismatch")
                print("PC2 ready. Check both digests and sign on PC2.", flush=True)
                require(input("After signing on PC2, type GET: ") == "GET", "stopped")
                send(sink,b"GET")
                result = receive(source)
                issuer=renewal(raw,approval,result)
                confirmed(p[2],result)
                save(p[2],result)
            else:
                result = read(p[2])
                issuer=renewal(raw,approval,result)
                send(sink,approval)
                send(sink,result)
                require(receive(source) == digest(approval+result).encode(), "import files differ")
    print("Transfer complete",mode,flush=True)
    if mode=="import":
        try:
            backup(token)
        except Exception:
            warn()

def backup(token):
    import time
    deadline=time.monotonic()+45
    with connection("node3",deadline) as (src,out):
        send(out,canonical(dict(mode="todo",token=token)))
        jobs=parse(receive(src))["jobs"]
        require(type(jobs) is list and len(jobs)<=64,"invalid list")
    for job in jobs:
        p=paths("import",job)
        raw,proof=read(p[0]),read(p[1])
        result=read(p[2]) if os.path.lexists(p[2]) else b"spent"
        expected=recovery.live(sys.modules[__name__],raw,proof,result,"node5")
        with connection("node2",deadline) as (src,out):
            send(out,canonical(dict(mode="ledger",token=job)))
            require(receive(src)==expected,"original ledger differs")
        with connection("node3",deadline) as (src,out):
            send(out,canonical(dict(mode="archive",token=job)))
            send(out,proof)
            send(out,expected)
            require(receive(src)==digest(expected).encode(),"missing backup receipt")
    print("Ledger copies checked. Recovery requires PC3 closure.",flush=True)


def warn():
    print("WARNING: RECOVERY ON HOLD. Keep original keys, ledgers and exchange folders. Renewal can continue.",file=sys.stderr,flush=True)




def main():
    if os.name == "nt":
        parser = argparse.ArgumentParser(allow_abbrev=False)
        parser.add_argument("mode",choices=("bootstrap","request","issue","import","backup"))
        parser.add_argument("token")
        args = parser.parse_args()
        require(sys.stdin.isatty(), "interactive PC5 required")
        if args.mode=="backup":backup(args.token)
        else:client(args.mode,args.token)
    else:
        import fcntl
        require(sys.platform=="linux" and os.geteuid()==0 and sys.argv[1:] in (["node2"],["node3"]),
                "fixed Linux side required")
        fd = os.open(secure(EX),os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            serve(sys.argv[1],sys.stdin.buffer,sys.stdout.buffer)
        finally:
            os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit("STOP: transfer not confirmed ("+type(error).__name__+")")
