"""Per-device offline release for the first fixed-layout finalization."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4
import json
import os
import stat
import subprocess

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from node_fixed_backup import CONFIRM, check_cutover, signed_document
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique

PURPOSE = "saintvision/node-first-fixed-finalization-release/v4"
ISOLATED_PURPOSE = "saintvision/node-first-fixed-finalization-isolated/v1"
SCOPE = {"operation","batch","node","tenant","epoch","generation"}
FIELDS = SCOPE | {"purpose","verifiedAt","expires","nonce","inventory","checkpoint","controlCommit","restoreEvidence"}
MAX_AGE = timedelta(minutes=5)


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def validate_scope(scope):
    require(set(scope)==SCOPE and NODE.fullmatch(scope["node"]) and HEX.fullmatch(scope["batch"]),
            "invalid finalization release scope")
    for field in ("operation","tenant","epoch"):
        require(str(UUID(scope[field]))==scope[field],"invalid release identity")
    require(type(scope["generation"]) is int and scope["generation"]>0,"invalid release generation")


def age_authenticator(identity):
    """age authenticates all chunks on the backup host; plaintext goes directly to the null device."""
    key = secure(identity)
    info = key.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) in (0o400,0o600),
            "private recovery identity required")
    def authenticate(name, stream):
        result = subprocess.run(["/usr/bin/age","--decrypt","--identity",str(key)],stdin=stream,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1800,
                                env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
        require(result.returncode==0,"backup ciphertext authentication failed")
    return authenticate


def issue(scope, *, confirmation, backup, recovery_identity, checkpoint, expected_checkpoint,
          commit, restore_evidence, signer, trust=TRUST, before_sign=None, deadline=None, isolation=None):
    """Caller holds the database and CP journal locks for checkpoint measurement and publication."""
    validate_scope(scope)
    require(confirmation==CONFIRM and scope["node"] in backup["nodes"] and
            (scope["operation"],scope["tenant"],scope["epoch"]) ==
            (backup["operation"],backup["tenant"],backup["epoch"]), "backup and release scope differ")
    before=checkpoint()
    require(HEX.fullmatch(expected_checkpoint) and before==expected_checkpoint,"pre-verification checkpoint differs")
    inventory=check_cutover(confirmation=confirmation,trust=trust,authenticate=age_authenticator(recovery_identity),**backup)
    inventory_doc=json.loads(backup["raw"],object_pairs_hook=unique)
    restore=None
    if restore_evidence is not None:
        restore_raw, restore_sig = restore_evidence
        report=signed_document(restore_raw,restore_sig,"saintvision/isolated-backup-restore/v1",trust)
        require(report.get("inventory")==inventory and report.get("outcome")=="restored"
                and report.get("operation")==scope["operation"], "restore evidence differs from this backup")
        restore=digest(restore_raw)
    if before_sign is not None:
        before_sign()
    now=datetime.now(timezone.utc)
    end=min(now+MAX_AGE,datetime.fromisoformat(inventory_doc["expires"].replace("Z","+00:00")))
    if deadline is not None:
        end=min(end,deadline)
    require(now<end,"release evidence expired")
    grant=dict(scope,purpose=PURPOSE,verifiedAt=now.isoformat(),expires=end.isoformat(),
               nonce=str(uuid4()),inventory=digest(canonical(inventory_doc["backups"])),checkpoint=before,
               controlCommit=digest(commit),restoreEvidence=restore)
    if isolation is not None:
        validate_isolation(isolation,scope)
        grant.update(purpose=ISOLATED_PURPOSE,isolation=isolation)
    purpose=grant["purpose"]
    raw=canonical(grant)
    require(checkpoint()==before,"DB or certificate stage changed during backup validation")
    signature=signer.sign(purpose.encode()+b"\0"+raw)
    signed_document(raw,signature,purpose,trust)
    require(checkpoint()==before,"DB or certificate stage changed before release")
    return raw,signature


def validate_isolation(value,scope):
    require(type(value) is dict and set(value)=={"device","reasonCode","interval","receiptId","recordedAt",
            "approvalDigest","mode","certificate","revocationVersion","revokedAt","survivors"},
            "unexpected isolation evidence")
    require(NODE.fullmatch(value["device"]) and value["device"] != scope["node"]
            and value["interval"] in {"after-policy-replacement-without-floor","after-container-stop-without-floor"}
            and value["reasonCode"] in {"maintenance","incident","operator_request"}
            and str(UUID(value["receiptId"]))==value["receiptId"] and UUID(value["receiptId"]).version==4
            and HEX.fullmatch(value["approvalDigest"]) and HEX.fullmatch(value["certificate"])
            and type(value["revocationVersion"]) is int and value["revocationVersion"]>1,
            "invalid isolation evidence")
    survivors=value["survivors"]
    require(type(survivors) is list and len(survivors)==4 and survivors==sorted(set(survivors))
            and all(NODE.fullmatch(n) for n in survivors) and scope["node"] in survivors
            and value["device"] not in survivors, "invalid survivor set")
    isolated=datetime.fromisoformat(value["recordedAt"])
    revoked=datetime.fromisoformat(value["revokedAt"])
    require(isolated.utcoffset()==timedelta(0) and revoked.utcoffset()==timedelta(0) and (
        value["mode"]=="already-revoked" and revoked<isolated or
        value["mode"]=="quarantine-before-revoke" and isolated<revoked), "isolation and revocation order differs")


def check_terms(grant,scope):
    """The permit's own fields and times. Needs no key, certificate or trust folder."""
    fields=FIELDS
    if grant["purpose"]==ISOLATED_PURPOSE:
        validate_isolation(grant["isolation"],scope)
        fields=FIELDS | {"isolation"}
    require(grant["purpose"] in (PURPOSE,ISOLATED_PURPOSE),"unknown release purpose")
    require(set(grant)==fields and all(grant[k]==v for k,v in scope.items()),"finalization release binding differs")
    issued=datetime.fromisoformat(grant["verifiedAt"])
    end=datetime.fromisoformat(grant["expires"])
    now=datetime.now(timezone.utc)
    require(issued.tzinfo==timezone.utc and issued<=now<end and end-issued<=MAX_AGE,"invalid release time")
    require(str(UUID(grant["nonce"]))==grant["nonce"] and UUID(grant["nonce"]).version==4
            and all(HEX.fullmatch(grant[k]) for k in ("inventory","checkpoint","controlCommit"))
            and (grant["restoreEvidence"] is None or HEX.fullmatch(grant["restoreEvidence"])),
            "invalid finalization release evidence")
    return now


def distinct_authorities(control_certificate, trust=TRUST):
    cert=x509.load_pem_x509_certificate(control_certificate)
    public=cert.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    pin=secure(trust/"operator.spki-sha256").read_text("ascii").strip()
    require(HEX.fullmatch(pin) and digest(public)!=pin,"control and offline approval keys must be distinct")
    return cert


def verify_node(raw,signature,*,scope,commit,expected_commit,control_certificate,trust=TRUST,batch_nodes=None):
    """The caller supplies the exact control certificate and commit body from the validated bundle."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    validate_scope(scope)
    require(len(raw)<=32768,"oversized release")
    purpose=json.loads(raw,object_pairs_hook=unique)["purpose"]
    require(purpose in (PURPOSE,ISOLATED_PURPOSE),"unknown release purpose")
    grant=signed_document(raw,signature,purpose,trust)
    now=check_terms(grant,scope)
    if purpose==ISOLATED_PURPOSE:
        witness = grant["isolation"]
        require(batch_nodes is not None and sorted(batch_nodes) == sorted([*witness["survivors"], witness["device"]]),
                "isolated release and signed batch members differ")
    require(grant["controlCommit"]==digest(commit),"control commit digest differs")
    receipt=json.loads(commit,object_pairs_hook=unique)
    cp_signature=bytes.fromhex(receipt.pop("controlSignature"))
    require(receipt==expected_commit,"control commit differs from verified proposal")
    cert=distinct_authorities(control_certificate,trust)
    require(cert.not_valid_before_utc<=now<cert.not_valid_after_utc and isinstance(cert.public_key(),Ed25519PublicKey),
            "control signing certificate expired or invalid")
    cert.public_key().verify(cp_signature,canonical(expected_commit) + b"\n")
    return grant


def _finish_locked(root, *, raw, signature, scope, commit, expected_commit, control_certificate,
                apply, trust=TRUST, batch_nodes=None):
    """Call under the node's rotation lock. apply must replay the exact durable product finalization."""
    from node_transition_approval import secure
    validate_scope(scope)
    home=secure(root)/"release-history"
    home.mkdir(mode=0o700,exist_ok=True)
    secure(home)
    require(stat.S_IMODE(home.stat().st_mode)==0o700,"unsafe finalization receipt directory")
    slot=digest(canonical(scope))
    done=home/(slot+".done")
    def read(file):
        return json.loads(secure(file).read_bytes(),object_pairs_hook=unique)
    def publish(file,record):
        import tempfile
        with tempfile.NamedTemporaryFile(dir=home,delete=False) as stream:
            temp=Path(stream.name)
            try:
                stream.write(canonical(record))
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                temp.unlink()
                raise
        try:
            os.link(temp,file)
            dfd=os.open(home,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            temp.unlink(missing_ok=True)
    authority=digest(raw+signature)
    request={"scope":slot,"permit":authority,"commit":digest(commit)}
    if done.exists():
        receipt=read(done)
        require(all(receipt.get(k)==v for k,v in request.items()) and HEX.fullmatch(receipt["result"]),"different authority for completed finalization")
        return receipt["result"]
    permit=verify_node(raw,signature,scope=scope,commit=commit,expected_commit=expected_commit,
                       control_certificate=control_certificate,trust=trust,batch_nodes=batch_nodes)
    nonce=home/(permit["nonce"]+".use")
    if nonce.exists():
        require(read(nonce)==request,"release nonce already used by another request")
    else:
        publish(nonce,request)
    result=apply()
    require(isinstance(result,str) and HEX.fullmatch(result),"finalization receipt hash missing")
    publish(done,dict(request,result=result))
    return result

def finish_once(root, **kwargs):
    import fcntl
    secure(root)
    fd=os.open(root/"first-finalization.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        info=os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and info.st_nlink==1
                and stat.S_IMODE(info.st_mode)==0o600,"unsafe finalization lock")
        fcntl.flock(fd,fcntl.LOCK_EX)
        return _finish_locked(root,**kwargs)
    finally:
        os.close(fd)
