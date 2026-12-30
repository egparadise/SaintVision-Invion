"""Gather five-device stage evidence from the fixture database and installed public leaves."""
import hashlib
import http.client
import json
import secrets
import ssl
import stat
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from inv.node_channels import ChannelProof
from inv.node_transport import NodeTLSClient


def directory_identity(path):
    path = Path(path)
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("state directory must already exist")
    return [info.st_dev, info.st_ino]


def continuity(request, cp_state):
    """Persist only public fixture identities. A DSN or credential never enters this receipt."""
    from five_fleet_regular_cycle import publish_json
    marker = Path(request["workspace"], "operator", "continuity.json")
    with psycopg.connect(request["database"]["dsn"]) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        system_id, database_id = conn.execute(
            "SELECT system_identifier::text,oid::text FROM pg_control_system(),pg_database "
            "WHERE datname=current_database()").fetchone()
    value = {"run": request["runId"], "tenant": request["tenant"], "epoch": request["epoch"],
             "database": [system_id, database_id], "cpState": directory_identity(cp_state),
             "nodeStates": {slot: [dev["nodeId"], directory_identity(dev["state"])]
                            for slot, dev in request["nodes"].items()}}
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_bytes()) != value:
            raise ValueError("run, database or persistent device state changed")
    elif request["command"] == "three-transition":
        publish_json(marker, value)
    else:
        raise ValueError("original fleet continuity receipt missing")


def measure(request):
    cohort = request["nodes"]
    ids = {node["nodeId"]: slot for slot, node in cohort.items()}
    if len(ids) != 5:
        raise ValueError("fixture requires five distinct devices")
    with psycopg.connect(request["database"]["dsn"]) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
        rows = conn.execute(
            "SELECT n.node_id,n.recovery_epoch::text,c.recovery_epoch::text,c.enabled,c.version,"
            "c.certificate_sha256,c.endpoint FROM inv.nodes n LEFT JOIN inv.node_channels c "
            "USING(tenant_id,node_id) WHERE n.tenant_id=%s ORDER BY n.node_id",
            (request["tenant"],)).fetchall()
        from node_preserved_registration import check_inventory
        preserved = check_inventory(conn,request["tenant"],request["epoch"],lock=False)
        if preserved != [request["preservedNode"]]:
            raise ValueError("fixture requires exactly its signed preserved registration")
    channels = {}
    evidence = {}
    for identity, node_epoch, channel_epoch, enabled, version, pin, endpoint in rows:
        if identity in preserved:
            if (node_epoch,channel_epoch,enabled,version,pin,endpoint) != (request["epoch"],None,None,None,None,None):
                raise ValueError("preserved fixture unexpectedly has a channel")
            continue
        if (node_epoch, channel_epoch, enabled) != (request["epoch"], request["epoch"], True):
            raise ValueError("channel epoch or enabled status differs")
        slot = ids[identity]
        leaf = Path(cohort[slot]["config"], "node-cert.pem")
        cert = x509.load_pem_x509_certificate(leaf.read_bytes())
        der = cert.public_bytes(serialization.Encoding.DER)
        if hashlib.sha256(der).hexdigest() != pin:
            raise ValueError("installed public leaf differs from channel")
        channels[slot] = ChannelProof(request["tenant"], identity, channel_epoch, version, endpoint, pin)
        previous = request["previousNodes"][slot]
        generation = (previous["generation"] or 0) + int(previous["certificateSha256"] != pin)
        evidence[slot] = dict(active=True, certificateSha256=pin, channelVersion=version, generation=generation)
    for slot in cohort.keys() - evidence.keys():
        evidence[slot] = dict(active=False, certificateSha256=None, channelVersion=None, generation=None)
    return channels, evidence


def reject_retired(request, channels, archive):
    """Keep the trusted server CA current so that a client-side CA error cannot pass."""
    current = Path(request["workspace"], "control", "current")
    active = NodeTLSClient(ca_file=current / "ca.pem", certificate_file=current / "cert.pem",
                           key_file=current / "key.pem", timeout=5)
    context = ssl.create_default_context(cafile=str(current / "ca.pem"))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(archive / "cert.pem", current / "key.pem")
    rejected = {"SSLV3_ALERT_BAD_CERTIFICATE", "SSLV3_ALERT_CERTIFICATE_EXPIRED",
                "SSLV3_ALERT_CERTIFICATE_UNKNOWN", "TLSV1_ALERT_UNKNOWN_CA", "TLSV1_ALERT_ACCESS_DENIED"}
    for channel in channels.values():
        nonce = secrets.token_hex(32)
        probe = active.probe(channel, {"nonce": nonce})
        if (probe["nonce"], probe["nodeId"]) != (nonce, channel.node_id):
            raise ValueError("current authenticated peer unavailable")
        endpoint = urlsplit(channel.endpoint)
        client = http.client.HTTPSConnection(endpoint.hostname, endpoint.port, timeout=5, context=context)
        try:
            client.request("POST", "/v1/heartbeats", json.dumps({"nonce": nonce}),
                           headers={"Content-Type": "application/json"})
            client.getresponse()
        except ssl.SSLError as exc:
            if exc.reason not in rejected:
                raise
        else:
            raise ValueError("server accepted TLS with a retired client certificate")
        finally:
            client.close()
