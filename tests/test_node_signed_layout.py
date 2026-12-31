"""Signature and isolation requirements for the single non-root deployment."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_signed_layout as layout


@pytest.fixture
def sample(tmp_path, monkeypatch):
    # Host ownership is exercised by the Linux integration test.
    monkeypatch.setattr(layout, "secure", lambda path: path)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    (tmp_path / "operator.pub").write_bytes(public.public_bytes(serialization.Encoding.PEM, fmt))
    (tmp_path / "operator.spki-sha256").write_text(layout.digest(public.public_bytes(serialization.Encoding.DER, fmt)))
    device = "nod_" + "A" * 26
    tenant, epoch = str(uuid4()), str(uuid4())
    host = dict(Privileged=False, CapAdd=[], CapDrop=["ALL"], GroupAdd=[], Devices=[], DeviceRequests=[],
                DeviceCgroupRules=[], VolumesFrom=[], Tmpfs={}, Sysctls={}, NetworkMode="bridge", PidMode="",
                UTSMode="", IpcMode="private", UsernsMode="", CgroupnsMode="private", ReadonlyRootfs=True,
                SecurityOpt=["no-new-privileges=true"], Memory=134217728, NanoCpus=250000000,
                PidsLimit=32, CgroupParent="", ExtraHosts=[], PublishAllPorts=False,
                PortBindings={"8443/tcp": [{"HostIp":"127.0.0.2","HostPort":"8443"}]},
                MaskedPaths=["/proc/kcore","/proc/keys","/proc/timer_list","/sys/firmware"],
                ReadonlyPaths=["/proc/bus","/proc/fs","/proc/irq","/proc/sys","/proc/sysrq-trigger"])
    mounts = [dict(Type="bind", Source="/srv/synthetic/config" + ("/state" if target == "/state" else ""), Destination=target,
                   RW=writable, Propagation="rprivate") for target, writable in (("/config", False), ("/state", True))]
    container = dict(Image="sha256:" + "b" * 64, Config={"User": "1000:1000", "Cmd": ["--profile", "fixture", "--image", "fixture-image", "--executable", "/job"]}, HostConfig=host, Mounts=mounts)
    container.update(envNames=["PATH"], networks=["bridge"])
    container["Config"]["Cmd"].extend(["--listen","0.0.0.0:8443"])
    grant = dict(purpose=layout.PURPOSE, node=device, tenant=tenant, epoch=epoch, generation=1,
                 expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                 cpuArgs={"profile": "fixture", "image": "fixture-image", "executable": "/job"}, socket=None,
                 image=container["Image"], configSource=mounts[0]["Source"], stateSource=mounts[1]["Source"])
    def sign(domain=layout.DOMAIN):
        measured = dict(image=container["Image"], config=container["Config"], host=host,
                        mounts=sorted(mounts, key=lambda item: item["Destination"]))
        raw = layout.canonical(dict(grant, containerSpec=layout.digest(layout.canonical(measured))))
        return raw, signer.sign(domain + raw)
    def verify(proof, socket_gid=None):
        return layout.validate(*proof, tmp_path, node=device, tenant=tenant, epoch=epoch,
                               generation=1, container=container, socket_gid=socket_gid)
    return grant, container, sign, verify


def test_exact_signed_layout(sample):
    grant, _, sign, verify = sample
    assert verify(sign())["node"] == grant["node"]


@pytest.mark.parametrize("field,bad", [("Privileged", True), ("NetworkMode", "host"), ("PidMode", "host"),
    ("CapAdd", ["SYS_ADMIN"]), ("SecurityOpt", ["seccomp=unconfined"])])
def test_signed_forbidden_privilege(sample, field, bad):
    _, container, sign, verify = sample
    container["HostConfig"][field] = bad
    with pytest.raises(ValueError, match="unsafe node isolation"):
        verify(sign())


def test_signed_extra_socket_mount(sample):
    _, container, sign, verify = sample
    container["Mounts"].append(dict(Type="bind", Source="/var/run/docker.sock", Destination="/var/run/docker.sock",
                                    RW=False, Propagation="rprivate"))
    with pytest.raises(ValueError, match="exact signed mount set"):
        verify(sign())


def test_signed_writable_config(sample):
    _, container, sign, verify = sample
    container["Mounts"][0]["RW"] = True
    with pytest.raises(ValueError, match="signed bind mount differs"):
        verify(sign())


def test_membership_signature_cannot_authorize_layout(sample):
    from node_membership_approval import DOMAIN
    _, _, sign, verify = sample
    with pytest.raises(InvalidSignature):
        verify(sign(DOMAIN))


@pytest.mark.parametrize("field,value,error", [("image", "sha256:" + "a"*64, "image digest"),
    ("generation", 2, "generation"), ("node", "nod_" + "B"*26, "identity"),
    ("configSource", "/srv/other/config", "state bind"), ("expires", "2001-01-01T00:00:00Z", "expired")])
def test_signed_layout_scope_mismatch(sample, field, value, error):
    grant, _, sign, verify = sample
    grant[field] = value
    with pytest.raises(ValueError, match=error):
        verify(sign())


def test_exact_host_spec_after_signing(sample):
    _, container, sign, verify = sample
    proof = sign()
    container["HostConfig"]["Memory"] = 123456
    with pytest.raises(ValueError, match="configuration differs"):
        verify(proof)

@pytest.mark.parametrize("change", ["none", "wrong-group", "extra-group", "profile", "readonly", "target",
                                     "limits", "alias", "equals", "elsewhere", "repeated", "reordered"])
def test_existing_cpu_daemon_binding(sample, change):
    grant, container, sign, verify = sample
    daemon = "/var/run/docker.sock"
    grant["socket"] = dict(source=daemon, target=daemon, writable=True, group=18765)
    container["Mounts"].append(dict(Type="bind", Source=daemon, Destination=daemon, RW=True, Propagation="rprivate"))
    container["HostConfig"]["GroupAdd"] = ["18765"]
    pair = ["--limits", "/config/limits.json"]
    cmd = container["Config"]["Cmd"]
    if change == "limits":
        previous = sign()
        cmd.extend(pair)
        with pytest.raises(ValueError, match="container configuration differs"):
            verify(previous, 18765)
        assert verify(sign(), 18765)["socket"] == grant["socket"]
        return
    if change == "reordered":
        cmd[:0] = pair
    cmd.extend({"alias": ["-limits", pair[1]], "equals": ["=".join(pair)],
                "elsewhere": ["--limits", "/state/limits.json"], "repeated": pair * 2}.get(change, []))
    if change == "none":
        assert verify(sign(), 18765)["socket"] == grant["socket"]
        return
    if change == "extra-group":
        container["HostConfig"]["GroupAdd"].append("22")
    elif change == "profile":
        container["Config"]["Cmd"][1] = "unapproved"
    elif change == "readonly":
        container["Mounts"][-1]["RW"] = False
    elif change == "target":
        grant["socket"]["target"] = "/srv/other/socket"
    with pytest.raises(ValueError):
        verify(sign(), 18766 if change == "wrong-group" else 18765)

@pytest.mark.parametrize("flag", ["profile", "image", "executable"])
@pytest.mark.parametrize("edit", ["value", "duplicate", "alias"])
def test_signed_cpu_arguments_are_exactly_one_literal_pair(sample, flag, edit):
    grant, container, sign, verify = sample
    argv = container["Config"]["Cmd"]
    pos = argv.index("--" + flag)
    if edit == "value":
        argv[pos+1] += "-different"
    elif edit == "duplicate":
        argv += ["--"+flag, grant["cpuArgs"][flag]]
    else:
        argv[pos:pos+2] = ["-"+flag+"="+grant["cpuArgs"][flag]]
    with pytest.raises(ValueError, match="CPU execution arguments differ"):
        verify(sign())

@pytest.mark.parametrize("field,value,error", [
    ("MaskedPaths", [], "kernel path protection"), ("ReadonlyPaths", [], "kernel path protection"),
    ("Memory", 0, "finite resource limits"), ("NanoCpus", 0, "finite resource limits"),
    ("PidsLimit", -1, "finite resource limits"), ("CgroupParent", "elsewhere", "unexpected host access"),
    ("ExtraHosts", ["unapproved:127.0.0.2"], "unexpected host access"),
    ("PublishAllPorts", True, "unexpected host access"),
    ("PortBindings", {"8443/tcp": [{"HostIp": "0.0.0.0", "HostPort":"8443"}]}, "specific host address"),
    ("PortBindings", {"8443/tcp": [], "9090/tcp": []}, "single node port"),
])
def test_signed_host_limits_cannot_be_disabled(sample, field, value, error):
    _, container, sign, verify = sample
    container["HostConfig"][field] = value
    with pytest.raises(ValueError, match=error):
        verify(sign())


@pytest.mark.parametrize("field,value,error", [
    ("networks", ["bridge","extra"], "unexpected network"),
    ("envNames", ["PATH","UNEXPECTED"], "unexpected node environment"),
])
def test_signed_layout_inspects_external_configuration(sample, field, value, error):
    _, container, sign, verify = sample
    container[field] = value
    with pytest.raises(ValueError, match=error):
        verify(sign())

def test_missing_null_and_empty_tmpfs_are_equivalent(sample):
    _, container, sign, verify = sample
    proof = sign()
    del container["HostConfig"]["Tmpfs"]
    verify(proof)
    container["HostConfig"]["Tmpfs"] = None
    verify(proof)
    for unexpected in ({"/tmp":"rw"}, [], "", False):
        container["HostConfig"]["Tmpfs"] = unexpected
        with pytest.raises(ValueError,match="unexpected fixed-layout tmpfs"):
            verify(sign())


def test_inspection_mount_order_is_stable_without_losing_fields(monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace
    from node_signed_layout import inspect_projection

    container = "a" * 64
    mounts = [{"Destination": "/state", "Source": "/fixture/state"},
              {"Destination": "/config", "Source": "/fixture/config"}]
    def inspect(*args, **kwargs):
        raw = {"Id": container, "Path": "/inv-node", "Args": [], "Config": {"Cmd": []},
               "networks": ["bridge", None], "Mounts": mounts}
        return SimpleNamespace(returncode=0, stdout=json.dumps(raw).encode())
    monkeypatch.setattr(subprocess, "run", inspect)
    first, _ = inspect_projection(container)
    mounts.reverse()
    second, _ = inspect_projection(container)
    assert first == second
    mounts[0]["Source"] = "/fixture/other"
    third, _ = inspect_projection(container)
    assert third != second


def signed_storage(sample):
    grant, container, sign, verify = sample
    cid = "stc_" + "A" * 26
    grant["storage"] = dict(contributionId=cid, rootVersion=1, device=4, inode=31,
                            source="/srv/saintvision-contributions/" + cid, endpoint="https://127.0.0.2:8443")
    container["Mounts"].append(dict(Type="bind", Source=grant["storage"]["source"],
                                    Destination="/contribution", RW=False, Propagation="rprivate"))
    container["Config"]["Cmd"].extend(["--storage-policy", "/config/storage-by-cert"])
    return grant, container, sign, verify


def test_signed_storage_requires_one_read_only_bind_and_exact_argv(sample, monkeypatch):
    grant, container, sign, verify = signed_storage(sample)
    monkeypatch.setattr(layout, "inspect_storage_directory", lambda *_: None)
    assert verify(sign())["storage"] == grant["storage"]
    container["Mounts"][-1]["RW"] = True
    with pytest.raises(ValueError, match="signed bind mount"):
        verify(sign())
    container["Mounts"][-1]["RW"] = False
    container["Config"]["Cmd"].append("--storage-policy=/other")
    with pytest.raises(ValueError, match="storage argument"):
        verify(sign())
    del grant["storage"]
    with pytest.raises(ValueError, match="unsigned storage"):
        verify(sign())


@pytest.mark.parametrize("key,value", [
    ("source", "/"), ("source", "/srv/saintvision-contributions"), ("source", "/srv/synthetic/config/state"),
    ("source", "/srv/saintvision-contributions/../other"), ("source", "/srv/saintvision-contributions/stc_"+"B"*26),
    ("contributionId", "../state"), ("rootVersion", True), ("device", 0), ("inode", -1),
    ("endpoint", "https://127.0.0.3:8443"), ("extra", "unapproved"),
])
def test_signed_storage_rejects_other_targets(sample, monkeypatch, key, value):
    grant, _, sign, verify = signed_storage(sample)
    monkeypatch.setattr(layout, "inspect_storage_directory", lambda *_: None)
    grant["storage"][key] = value
    with pytest.raises(ValueError, match="storage"):
        verify(sign())


def test_signed_storage_never_exposes_credential_tree(sample):
    grant, _, _, _ = signed_storage(sample)
    for path in (grant["storage"]["source"], grant["storage"]["source"]+"/state", "/srv/saintvision-contributions"):
        with pytest.raises(ValueError, match="overlaps"):
            layout.check_storage_source(grant["storage"], path)
