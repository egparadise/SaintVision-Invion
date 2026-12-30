"""Prepare the CP state from the actual three-device bootstrap of a disposable CI run."""
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "contracts/proposed/fleet5-node-ca-r3"))
from rehearse import authority
from node_transition_pack import pack, pilot
from node_transition_approval import DOMAIN, PURPOSE, digest, read_approval
from node_transition_material import spki

PEM = serialization.Encoding.PEM


def private_write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def fixture_addresses(devices):
    if set(devices) != {f"node{i}" for i in range(1, 6)}:
        raise ValueError("five named fixture slots are required")
    hosts = {}
    for slot, device in devices.items():
        address = ipaddress.ip_address(device["address"])
        endpoint = urlsplit(device["endpoint"])
        if (address.version != 4 or not address.is_loopback
                or endpoint.geturl() != f"https://{address}:{device['hostPort']}"
                or endpoint.port is None or endpoint.port == 0):
            raise ValueError("slot address differs from its loopback HTTPS endpoint")
        hosts[slot] = str(address)
    if len(set(hosts.values())) != len(devices):
        raise ValueError("fixture slots share an address")
    return hosts


def prepare(request, executables, *, operator=None):
    workspace = Path(request["workspace"]).resolve(strict=True)
    if (os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0
            or not re.fullmatch(r"[a-f0-9]{12}", request["runId"]) or workspace == Path("/")
            or not ipaddress.ip_address(urlsplit(request["database"]["dsn"]).hostname).is_loopback):
        raise ValueError("a disposable hosted loopback fixture is required")
    devices = request["nodes"]
    tenant, epoch = request["tenant"], request["epoch"]
    current = workspace / "control" / "current"
    for dev in devices.values():
        if not Path(dev["config"]).resolve(strict=True).is_relative_to(workspace):
            raise ValueError("device config outside disposable fixture")
    old_chain = (current / "ca.pem").read_bytes()
    now = datetime.now(timezone.utc)
    if all(c.not_valid_after_utc > now for c in x509.load_pem_x509_certificates(old_chain)):
        raise ValueError("fixture old authority is still valid")
    hosts = fixture_addresses(devices)
    home = workspace / "operator"
    state = home / "state"
    state.mkdir(mode=0o700,parents=True,exist_ok=False)
    authority_dir = home / "authority"
    initial = home / "approvals" / "initial"
    material = home / "public-material"
    old_cp = x509.load_pem_x509_certificate((current / "cert.pem").read_bytes())
    cp = serialization.load_pem_private_key((current / "key.pem").read_bytes(),None)
    if cp.public_key().public_bytes_raw() != old_cp.public_key().public_bytes_raw():
        raise ValueError("disposable CP key differs from installed public leaf")
    root = authority("fleet-root",320)
    issuer = authority("fleet-issuer",300,signer=root)
    chain = pilot.pem(issuer[1]) + pilot.pem(root[1])
    password = secrets.token_hex(32).encode()
    encrypted = serialization.BestAvailableEncryption(password)
    private_write(authority_dir / "issuer.password",password)
    private_write(authority_dir / "issuer.key",issuer[0].private_bytes(PEM,serialization.PrivateFormat.PKCS8,encrypted))
    private_write(authority_dir / "ca.pem",chain)
    private_write(authority_dir / "revocations.json", b"[]")
    private_write(material / "ca.pem",chain)
    prefix = f"spiffe://saintvision.ai/tenant/{tenant}/"
    cp_leaf = pilot.issue(*issuer,cp.public_key(),prefix+"control-plane/epoch/"+epoch,valid_for=timedelta(days=2))
    private_write(material / "control-cert.pem",pilot.pem(cp_leaf)+pilot.pem(issuer[1]))
    private_write(state / "control-key.pem", pilot.private_pem(cp))
    private_write(state / "control-cert.pem",(current / "cert.pem").read_bytes())
    private_write(state / "ca.pem",old_chain)
    keys = {(Path(dev["config"]) / "launch-signer.pub").read_bytes() for dev in devices.values()}
    if len(keys) != 1:
        raise ValueError("fixture launch signer differs across devices")
    signer_raw = keys.pop()
    private_write(state / "signer.pub",signer_raw)
    signer = Ed25519PublicKey.from_public_bytes(signer_raw)
    config = dict(tenantId=tenant, epoch=epoch, adminDSN=request["database"]["dsn"], nodes=[],
                  caMode="external-intermediate",caBundleSHA256=digest(old_chain))
    initial_slots = ("node2","node3","node4")
    for slot in initial_slots:
        dev = devices[slot]
        config["nodes"].append(dict(nodeId=dev["nodeId"],nodeIP=hosts[slot],nodePort=urlsplit(dev["endpoint"]).port))
    pilot.save(state,config)
    doc = dict(tenant=tenant,epoch=epoch,purpose=PURPOSE,operation=str(uuid4()),
               expires=(now+timedelta(hours=1)).isoformat(),oldChain=digest(old_chain),newChain=digest(chain),
               oldControl=pilot.fingerprint(old_cp),newControl=pilot.fingerprint(cp_leaf),policySigner=spki(signer),
               nodes={},enrollments={},executables={role:digest(Path(path).read_bytes()) for role,path in executables.items()},
               deviceFiles={slot:dict(directory="/config",ca="client-ca.pem",leaf="node-cert.pem",
                                      policyDirectory="/state",policy="peer-policy.json") for slot in devices})
    for slot,dev in devices.items():
        identity = dev["nodeId"]
        config_dir = Path(dev["config"])
        old = x509.load_pem_x509_certificate((config_dir/"node-cert.pem").read_bytes())
        # This reads a newly generated synthetic key on the fixture host to model local CSR creation.
        key = serialization.load_pem_private_key((config_dir/"node-key.pem").read_bytes(),None)
        if key.public_key().public_bytes_raw() != old.public_key().public_bytes_raw():
            raise ValueError("synthetic CSR key differs from bootstrap certificate")
        csr = (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME,identity)])).sign(key,None).public_bytes(PEM))
        base = home / "initial-delivery" / slot
        private_write(base/"request.pem",csr)
        new = pilot.issue(*issuer,pilot.csr_public_key(csr,identity),prefix+"node/"+identity+"/epoch/"+epoch,
                          address=hosts[slot],valid_for=timedelta(days=2))
        leaf = pilot.pem(new) + pilot.pem(issuer[1])
        private_write(base/"leaf.pem",leaf)
        if slot not in initial_slots:
            doc["enrollments"][slot]=dict(id=identity,csr=digest(csr),leaf=pilot.fingerprint(new),
                                          before=None,version=0,nextVersion=1,endpoint=dev["endpoint"])
            continue
        if old.not_valid_after_utc >= now:
            raise ValueError("initial node leaf is still valid")
        prior = request["previousNodes"][slot]
        if prior["certificateSha256"] != pilot.fingerprint(old):
            raise ValueError("initial node channel fingerprint differs")
        policy = (Path(dev["state"])/"peer-policy.json").read_bytes()
        floor = json.loads(policy)["version"]
        node = pilot.node_by_id(config,identity)
        private_write(pilot.node_certificate_path(state,config,node),(config_dir/"node-cert.pem").read_bytes())
        private_write(pilot.node_policy_path(state,config,node),policy)
        private_write(material/(identity+".pem"),leaf)
        doc["nodes"][slot]=dict(id=identity,before=pilot.fingerprint(old),after=pilot.fingerprint(new),
                                version=prior["channelVersion"],nextVersion=prior["channelVersion"]+1,
                                floor=floor,nextPolicy=floor+1)
    private_write(home/"draft.json",json.dumps(doc).encode())
    pack(state,material,home/"draft.json",home/"transition-bundle")
    raw = (home/"transition-bundle"/"unsigned-approval.json").read_bytes()
    if operator is None:
        operator = Ed25519PrivateKey.generate()
    trust = home/"bootstrap-trust"
    private_write(trust/"operator.pub",operator.public_key().public_bytes(PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    private_write(trust/"operator.spki-sha256",spki(operator.public_key()).encode())
    private_write(trust/"login-ca.pem",pilot.pem(authority("fixture-login",90)[1]))
    key_password = secrets.token_hex(32).encode()
    private_write(home/"offline"/"approval.password",key_password)
    private_write(home/"offline"/"approval.key",operator.private_bytes(PEM,serialization.PrivateFormat.PKCS8,
                  serialization.BestAvailableEncryption(key_password)))
    signature = operator.sign(DOMAIN+raw)
    read_approval(raw, signature, trust=trust)
    private_write(initial/"approval.json",raw)
    private_write(initial/"approval.sig",signature)
    return initial


def prepare_hosted(request, executables):
    """Prove the current harness image matches the deployable package before any replacement."""
    import subprocess
    from five_fleet_regular_cycle import publish_json
    from node_image_approval_layout import compare
    from package_node_candidate import image

    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise ValueError("disposable hosted Linux runner required")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    data, meta = image(Path(request["binaries"]["current"]).read_bytes(), revision)
    subprocess.run(["docker", "load"], input=data, check=True, stdout=subprocess.DEVNULL)
    evidence = compare(request["images"]["current"], meta["tag"])
    if any(entry["approvalPathSHA256"] != meta["approvalPathSHA256"] for entry in evidence):
        raise ValueError("installed image path differs from the deployment package")

    workspace = Path(request["workspace"])
    key_path = workspace / "policy-signing" / "transition-operator-key.pem"
    if Path(request["transitionApproval"]["signingKeyPath"]) != key_path or key_path.is_symlink():
        raise ValueError("unexpected synthetic approval key location")
    operator = serialization.load_pem_private_key(key_path.read_bytes(), None)
    approval = prepare(request, executables, operator=operator)
    home = Path(request["workspace"]) / "operator"
    trust = home / "bootstrap-trust"
    public = (trust / "operator.pub").read_bytes()
    with (trust / "operator.spki-sha256").open(encoding="ascii") as f:
        confirmed = f.read().strip()
    for node in request["nodes"].values():
        fmt = "[{{json .State.Status}},{{json .State.Pid}},{{json .State.Running}},{{json .State.Restarting}}]"
        state = json.loads(subprocess.check_output(["docker", "inspect", "--format", fmt, node["container"]]))
        if state not in (["created", 0, False, False], ["exited", 0, False, False]):
            raise ValueError("independent trust must be installed before the new node starts")
        # The harness already provisioned the independent public material. Verify
        # its contents and restrict its metadata before the replacement ever starts.
        from install_node_approval_public import protected_directory
        import stat
        path = Path(node["config"]) / "transition-approval"
        if path != Path(node["transitionApproval"]):
            raise ValueError("unexpected independently installed trust location")
        fd = protected_directory(path)
        try:
            for name, value in (("operator.pub", public), ("operator.spki-sha256", (confirmed+"\n").encode())):
                kid = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    info = os.fstat(kid)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                            or info.st_mode & 0o022 or os.read(kid,4097) != value):
                        raise ValueError("independent synthetic approval material differs")
                    os.fchown(kid, 0, 1000)
                    os.fchmod(kid, 0o440)
                finally:
                    os.close(kid)
            os.fchown(fd, 0, 1000)
            os.fchmod(fd, 0o750)
        finally:
            os.close(fd)
    publish_json(home / "image-path-evidence.json", {"revision": revision, "images": evidence})
    return approval
