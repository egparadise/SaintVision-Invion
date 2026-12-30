"""Published CRLs of the HTTPS CA, checked by real clients with throwaway CAs.

Every CA here is created under pytest's temporary directory. Nothing is added to a
trust store: Windows gets the test root per call, OpenSSL gets it as a file.
Windows keeps the small CRLs it downloads in the user's normal CRL cache.
"""

import hashlib
import importlib.util
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "tools"))
import intranet_pki as pki

URLS = ["http://192.0.2.10/crl", "http://192.0.2.20/crl"]
EXAMPLE_HOSTS = {}  # stands in for URLS: both hosts always serve the newest CA's publish folder
HOST = "idp.sv.lan"
ADDRESS = "192.0.2.10"
NETWORK = ipaddress.ip_network("192.0.2.0/24")  # documentation addresses, RFC 5737
TOOL_NETWORKS = pki.ADDRESS_CONSTRAINT, pki.CRL_NETWORKS  # before example_network replaces them
# The real command line in its own process, with the documentation addresses as its LAN.
TOOL = [
    sys.executable,
    "-c",
    f"""import ipaddress, sys
sys.path.insert(0, {str(REPO_ROOT / "tools")!r})
import intranet_pki as pki
pki.ADDRESS_CONSTRAINT = ipaddress.ip_network("{NETWORK}")
pki.CRL_NETWORKS = (pki.ADDRESS_CONSTRAINT,)
raise SystemExit(pki.main())""",
]
OPENSSL = shutil.which("openssl")
WINDOWS_CURL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "curl.exe"
needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="needs the openssl command")
needs_windows = pytest.mark.skipif(
    os.name != "nt" or not WINDOWS_CURL.is_file(), reason="needs Windows Schannel"
)


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def make_ca(base: Path, urls=URLS, now=None) -> SimpleNamespace:
    """Run the documented ceremony: offline root, online issuing CA."""
    now = now or utcnow()
    root, online = base / "media" / "root", base / "online" / "ca"
    root_pass, online_pass = base / "root-secret" / "root.pass", base / "secret" / "issuing.pass"
    created = pki.initialize_root(root, password_file=root_pass, crl_urls=urls, now=now)
    request = pki.initialize_issuing(online, password_file=online_pass)
    transfer = base / "transfer"
    pki.sign_issuing(
        root,
        Path(request["request"]),
        transfer,
        request_sha256=request["requestSHA256"],
        password_file=root_pass,
        record=pki.LastRecord(created["crlNumber"], created["crlSHA256"], now),
        now=now,
    )
    pki.install_issuing(
        online,
        transfer,
        root_sha256=created["certificateSHA256"],
        password_file=online_pass,
        now=now,
    )
    EXAMPLE_HOSTS["publish"] = online / "publish"
    return SimpleNamespace(
        base=base, root=root, online=online, root_pass=root_pass, online_pass=online_pass
    )


def issue(ca, name="leaf", **kwargs) -> Path:
    output = ca.base / name
    arguments = {"hostname": HOST, "address": ADDRESS, "password_file": ca.online_pass, **kwargs}
    pki.issue_server(ca.online, output, **arguments)
    return output


def record_of(directory, name=pki.ISSUING_CRL_FILE, now=None):
    """What an honest operator wrote down: number and hash of the last CRL."""
    raw = (directory / "publish" / name).read_bytes()
    number = pki._crl_number(x509.load_der_x509_crl(raw))
    return pki.LastRecord(number, hashlib.sha256(raw).hexdigest(), now or utcnow())


def signer(directory, ca, now=None):
    name, password_file = pki.ISSUING_CRL_FILE, ca.online_pass
    if directory != ca.online:
        name, password_file = pki.ROOT_CRL_FILE, ca.root_pass
    return {"password_file": password_file, "record": record_of(directory, name, now)}


def record_arguments(record):
    return (
        "--last-crl-number", str(record.crl_number), "--last-crl-sha256", record.crl_sha256,
        "--recorded-at", record.recorded_at.isoformat(),
    )  # fmt: skip


def refresh(ca, directory=None, **kwargs):
    directory = directory or ca.online
    honest = signer(directory, ca, kwargs.get("now"))
    return pki.refresh_crl(directory, **{**honest, **kwargs})


def revoke(ca, certificate, directory=None, reason="key-compromise", **kwargs):
    directory = directory or ca.online
    honest = signer(directory, ca, kwargs.get("now"))
    return pki.revoke(directory, certificate, reason=reason, **{**honest, **kwargs})


@pytest.fixture(autouse=True)
def example_network(monkeypatch):
    """Let the tool accept the documentation addresses instead of the real LAN."""
    monkeypatch.setattr(pki, "ADDRESS_CONSTRAINT", NETWORK)
    monkeypatch.setattr(pki, "CRL_NETWORKS", (NETWORK,))


def test_the_tool_itself_allows_exactly_the_approved_lan():
    approved = ipaddress.ip_network("192.168.45.0/24")
    assert TOOL_NETWORKS == (approved, (approved,))


@pytest.fixture(autouse=True)
def only_loopback_is_fetched(monkeypatch):
    """The example addresses belong to no machine; no test may contact them."""
    fetch = pki._fetch

    def guarded(url):
        if url.startswith(tuple(URLS)):
            return (EXAMPLE_HOSTS["publish"] / url.rsplit("/", 1)[1]).read_bytes()
        assert url.startswith("http://127."), f"test tried to contact {url}"
        return fetch(url)

    monkeypatch.setattr(pki, "_fetch", guarded)


def load(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def cdp(certificate) -> list[str]:
    points = certificate.extensions.get_extension_for_class(x509.CRLDistributionPoints).value
    assert len(points) == 1
    return [name.value for name in points[0].full_name]


# --- What the certificates and records contain ------------------------------


def test_certificates_carry_both_crl_addresses_and_name_constraints(tmp_path):
    ca = make_ca(tmp_path)
    leaf = load(issue(ca) / "server-cert.pem")
    root = load(ca.online / "certs" / "root-cert.pem")
    issuing = load(ca.online / "certs" / "ca-cert.pem")

    assert cdp(leaf) == [f"{url}/{pki.ISSUING_CRL_FILE}" for url in URLS]
    assert cdp(issuing) == [f"{url}/{pki.ROOT_CRL_FILE}" for url in URLS]
    with pytest.raises(x509.ExtensionNotFound):
        cdp(root)
    for certificate in (root, issuing):
        extension = certificate.extensions.get_extension_for_class(x509.NameConstraints)
        assert extension.critical
        assert extension.value.excluded_subtrees is None
        assert [name.value for name in extension.value.permitted_subtrees] == [
            "sv.lan",
            NETWORK,
        ]


def test_the_online_directory_never_receives_the_root_key(tmp_path):
    ca = make_ca(tmp_path)
    root_key = (ca.root / "private" / "ca-key.pem").read_bytes()
    public_transfer = {path.name for path in (tmp_path / "transfer").iterdir()}
    assert public_transfer == {"issuing-cert.pem", "root-cert.pem", pki.ROOT_CRL_FILE}
    online = [path for path in ca.online.rglob("*") if path.is_file()]
    assert all(path.read_bytes() != root_key for path in online)
    assert [path.name for path in online if b"PRIVATE KEY" in path.read_bytes()] == ["ca-key.pem"]
    for directory in (ca.root, ca.online):
        with pytest.raises(TypeError):  # encrypted
            serialization.load_pem_private_key(
                (directory / "private" / "ca-key.pem").read_bytes(), password=None
            )


def test_every_issue_is_listed_and_revocation_flags_an_unlisted_one(tmp_path):
    ca = make_ca(tmp_path)
    ledger = ca.online / "ledger" / "issued.jsonl"
    first, second = issue(ca, "one"), issue(ca, "two", hostname="portal.sv.lan")
    entries = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    assert [entry["names"] for entry in entries] == [[HOST, ADDRESS], ["portal.sv.lan", ADDRESS]]
    for entry, output in zip(entries, (first, second)):
        certificate = load(output / "server-cert.pem")
        assert int(entry["serialNumber"], 16) == certificate.serial_number
        kept = ca.online / "ledger" / "issued" / f"{entry['serialNumber']}.pem"
        assert load(kept) == certificate
    assert len((ca.root / "ledger" / "issued.jsonl").read_text("utf-8").splitlines()) == 1

    assert revoke(ca, first / "server-cert.pem", reason="superseded")["inIssuanceLedger"]
    ledger.write_bytes(b"")
    result = revoke(ca, second / "server-cert.pem", reason="superseded")
    assert result["inIssuanceLedger"] is False
    assert result["revocationCount"] == 2


def test_nothing_is_handed_out_when_the_ledger_cannot_be_written(tmp_path, monkeypatch):
    ca = make_ca(tmp_path)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(pki, "_record_issue", fail)
    with pytest.raises(OSError):
        issue(ca)
    assert not (tmp_path / "leaf").exists()


def test_crl_number_only_moves_forward_and_der_matches_pem(tmp_path):
    ca = make_ca(tmp_path)
    publish, counter = ca.online / "publish", ca.online / "ledger" / "crl-number"
    numbers = [
        pki._crl_number(x509.load_der_x509_crl((publish / pki.ISSUING_CRL_FILE).read_bytes()))
    ]
    numbers += [refresh(ca)["crlNumber"] for _ in range(2)]
    assert numbers == [1, 2, 3]

    marker = b"-----BEGIN X509 CRL"
    blocks = (publish / pki.CRL_BUNDLE_FILE).read_bytes().split(marker)[1:]
    assert [
        x509.load_pem_x509_crl(marker + block).public_bytes(serialization.Encoding.DER)
        for block in blocks
    ] == [(publish / name).read_bytes() for name in (pki.ISSUING_CRL_FILE, pki.ROOT_CRL_FILE)]

    # A counter from an old backup, or none, stops the command instead of reusing a number.
    for damage in (lambda: counter.write_text("1\n", encoding="ascii"), counter.unlink):
        damage()
        with pytest.raises(pki.PkiRefused, match="CRL number"):
            refresh(ca)


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing rules")
def test_a_briefly_held_crl_file_does_not_fail_the_refresh(tmp_path):
    ca = make_ca(tmp_path)
    held = (ca.online / "publish" / pki.ISSUING_CRL_FILE).open("rb")  # as a scanner would
    threading.Timer(0.6, held.close).start()
    assert refresh(ca)["crlNumber"] == 2


def test_root_crl_refresh_is_installed_only_forwards(tmp_path):
    ca = make_ca(tmp_path)
    old = (ca.online / "publish" / pki.ROOT_CRL_FILE).read_bytes()
    refresh(ca, ca.root)
    refreshed = ca.root / "publish" / pki.ROOT_CRL_FILE
    assert pki.install_root_crl(ca.online, refreshed)["crlNumber"] == 3
    stale = tmp_path / "stale.crl"
    stale.write_bytes(old)
    with pytest.raises(pki.PkiRefused, match="not newer"):
        pki.install_root_crl(ca.online, stale)
    with pytest.raises(pki.PkiRefused, match="not signed"):
        pki.install_root_crl(ca.online, ca.online / "publish" / pki.ISSUING_CRL_FILE)


# --- Refusals ----------------------------------------------------------------


@pytest.mark.parametrize(
    "urls",
    [
        URLS[:1],
        [URLS[0], URLS[0]],
        [URLS[0], "http://192.0.2.10:8080/crl"],  # same host is not a second copy
        [URLS[0], "https://192.0.2.20/crl"],
        [URLS[0], "http://198.51.100.20/crl"],
        [URLS[0], "http://pki.example.com/crl"],
        [URLS[0], "http://user@192.0.2.20/crl"],
        [URLS[0], "http://192.0.2.20/crl?x=1"],
        [URLS[0], "http://192.0.2.20:bad/crl"],
        [*URLS, "http://192.0.2.30/crl"],
    ],
)
def test_crl_addresses_must_be_two_plain_http_intranet_hosts(urls):
    with pytest.raises(pki.PkiRefused):
        pki.crl_base_urls(urls)


def test_crl_addresses_keep_the_port_and_accept_names():
    urls = ["http://pki.sv.lan:8088/crl/", "http://192.0.2.20"]
    assert pki.crl_base_urls(urls) == ["http://pki.sv.lan:8088/crl", "http://192.0.2.20"]


def test_ceremony_rejects_swapped_requests_and_roots(tmp_path):
    ca = make_ca(tmp_path / "a")
    other = make_ca(tmp_path / "b")
    new, new_pass, transfer = tmp_path / "new", tmp_path / "s" / "new.pass", tmp_path / "t"
    request = pki.initialize_issuing(new, password_file=new_pass)
    sign = partial(
        pki.sign_issuing, ca.root, Path(request["request"]), transfer, **signer(ca.root, ca)
    )
    with pytest.raises(pki.PkiRefused, match="expected SHA-256"):
        sign(request_sha256="0" * 64)
    sign(request_sha256=request["requestSHA256"])

    def fingerprint(directory):
        return pki._certificate_fingerprint(load(directory / "root-cert.pem"))

    install = partial(pki.install_issuing, new, password_file=new_pass)
    with pytest.raises(pki.PkiRefused, match="expected SHA-256"):
        install(transfer, root_sha256="0" * 64)
    foreign = other.base / "transfer"
    with pytest.raises(pki.PkiRefused, match="does not match this issuing CA"):
        install(foreign, root_sha256=fingerprint(foreign))
    install(transfer, root_sha256=fingerprint(transfer))


def test_passphrases_stay_out_of_the_ca_directory(tmp_path):
    with pytest.raises(ValueError, match="outside the CA directory"):
        pki.initialize_root(
            tmp_path / "root", password_file=tmp_path / "root" / "x.pass", crl_urls=URLS
        )
    with pytest.raises(ValueError, match="outside the CA directory"):
        pki.initialize_issuing(tmp_path / "ca", password_file=tmp_path / "ca" / "x.pass")


def test_issue_refuses_other_networks_other_cas_and_a_root(tmp_path):
    ca = make_ca(tmp_path)
    refused = tmp_path / "refused"
    for address in ("198.51.100.10", "10.0.0.1", "127.0.0.1", "fd00::1"):
        with pytest.raises(ValueError, match="must be inside"):
            issue(ca, "refused", address=address)
    with pytest.raises(pki.PkiRefused, match="does not apply to the root CA"):
        pki.issue_server(
            ca.root, refused, hostname=HOST, address=ADDRESS, password_file=ca.root_pass
        )
    node = tmp_path / "node"
    pki.initialize(node, root_password_file=tmp_path / "n" / "root.pass", profile="node-mtls")
    with pytest.raises(pki.PkiRefused, match="no published CRL address"):
        pki.issue_server(node, refused, hostname=HOST, address=ADDRESS)
    assert not refused.exists()


def test_a_second_writer_is_refused(tmp_path):
    ca = make_ca(tmp_path)
    command = [
        *TOOL, "--ca-dir", ca.online,
        "refresh-crl", "--password-file", ca.online_pass,
    ]  # fmt: skip
    with pki._exclusive(ca.online):
        blocked = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert blocked.returncode == 1
    assert "Another PKI command" in blocked.stderr
    assert refresh(ca)["crlNumber"] == 2


# --- The Node mTLS CA is untouched -------------------------------------------

# tools/intranet_pki.py as it was before published CRLs were added.
PREVIOUS_TOOL_BLOB = "ef10834d2ffa7d36456ce0cbaaddf0135df4886d"


def test_node_mtls_ca_is_identical_to_the_previous_tool(tmp_path):
    source = subprocess.run(
        ["git", "cat-file", "blob", PREVIOUS_TOOL_BLOB],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    (tmp_path / "previous_pki.py").write_bytes(source)
    spec = importlib.util.spec_from_file_location("previous_pki", tmp_path / "previous_pki.py")
    previous = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(previous)
    now = utcnow()
    key_ids = (x509.SubjectKeyIdentifier, x509.AuthorityKeyIdentifier)

    def shape(certificate):
        """Everything but the random key, its identifiers and the serial number."""
        return (
            certificate.subject,
            certificate.issuer,
            certificate.signature_algorithm_oid,
            certificate.not_valid_before_utc,
            certificate.not_valid_after_utc,
            [
                (e.oid, e.critical, None if isinstance(e.value, key_ids) else e.value)
                for e in certificate.extensions
            ],
        )

    def describe(module, name):
        ca = tmp_path / name
        metadata = module.initialize(
            ca, root_password_file=tmp_path / f"{name}-s" / "p", profile="node-mtls", now=now
        )
        paths = module._paths(ca)
        key = module._load_private_key(paths["intermediate_key"], paths["intermediate_password"])
        issuer = load(paths["intermediate_certificate"])
        leaf = (
            x509.CertificateBuilder()
            .subject_name(module._name("node"))
            .issuer_name(issuer.subject)
            .public_key(key.public_key())
            .serial_number(4660)
            .not_valid_before(now)
            .not_valid_after(now + timedelta(days=6))
            .sign(key, None)
        )
        leaf_path = tmp_path / f"{name}.pem"
        leaf_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        revoked = module.revoke(ca, leaf_path, reason="superseded", now=now)
        refreshed = module.refresh_crl(ca, now=now)
        for item in (metadata["root"], metadata["intermediate"]):
            assert len(item.pop("sha256")) == 64
        for item in (revoked, refreshed):
            item.pop("crlSHA256")
        revoked.pop("revokedCertificateSHA256")
        crl = x509.load_pem_x509_crl(paths["crl"].read_bytes())
        return {
            "files": sorted(p.relative_to(ca).as_posix() for p in ca.rglob("*") if p.is_file()),
            "metadata": metadata,
            "revoked": revoked,
            "refreshed": refreshed,
            "root": shape(load(paths["root_certificate"])),
            "intermediate": shape(issuer),
            "crl": (list(crl.extensions), [r.serial_number for r in crl], crl.next_update_utc),
        }

    assert describe(pki, "new") == describe(previous, "old")


def test_node_and_https_cas_do_not_recognise_each_other(tmp_path):
    ca = make_ca(tmp_path)
    node = tmp_path / "node"
    pki.initialize(node, root_password_file=tmp_path / "n" / "root.pass", profile="node-mtls")
    with pytest.raises(ValueError, match="not issued"):
        pki.revoke(node, issue(ca) / "server-cert.pem", reason="superseded")
    node_names = {load(path).subject for path in node.rglob("*-cert.pem")}
    https_names = {load(path).subject for path in (ca.online / "certs").glob("*-cert.pem")}
    assert len(node_names) == len(https_names) == 2
    assert not node_names & https_names


# --- Early warning -----------------------------------------------------------


def states(result):
    return {item["item"]: item["state"] for item in result["items"]}


def test_check_expiry_warns_before_each_deadline(tmp_path):
    now = utcnow()
    ca = make_ca(tmp_path, now=now)
    issue(ca, now=now)

    def check(days, **kwargs):
        return pki.check_expiry(ca.online, now=now + timedelta(days=days), **kwargs)

    assert check(0)["attention"] is False
    assert len(check(0)["items"]) == 9
    assert check(1)["attention"] is False
    # A daily run that stopped shows the next day, long before the list expires.
    late = [item for item in check(1.1)["items"] if item["state"] != "ok"]
    assert [(item["item"], item["state"]) for item in late] == [("daily CRL refresh", "overdue")]
    assert states(check(3.99))["issuing CRL"] == "ok"
    assert states(check(4))["issuing CRL"] == "warning"
    assert states(check(7))["issuing CRL"] == "expired"
    assert [state for item, state in states(check(60)).items() if HOST in item] == ["warning"]
    assert states(check(150))["root CRL"] == "warning"
    assert not pki.check_expiry(ca.root, now=now)["attention"]

    # A renewed certificate silences the one it replaces.
    later = now + timedelta(days=61)
    refresh(ca, now=later)
    assert check(61)["attention"] is True
    issue(ca, "renewed", now=later)
    assert check(61)["attention"] is False


def test_check_expiry_command_exit_codes_and_no_key_access(tmp_path):
    ca = make_ca(tmp_path)
    shutil.rmtree(ca.online / "private")

    def run(directory, *arguments):
        return subprocess.run(
            [*TOOL, "--ca-dir", directory, "check-expiry", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
        )

    assert run(ca.online).returncode == 0
    warned = run(ca.online, "--crl-warn-days", "8")
    assert warned.returncode == 3
    assert json.loads(warned.stdout)["attention"] is True
    refused = run(tmp_path / "missing")
    assert refused.returncode == 1
    assert "refused" in refused.stderr


# --- Lost, edited and rolled-back records ------------------------------------
# Each case below was a working attack or accident against the first version.


def crl_at(path):
    return x509.load_der_x509_crl(path.read_bytes())


def published_state(ca):
    return {path.name: path.read_bytes() for path in (ca.online / "publish").iterdir()}


@pytest.mark.parametrize("damage", ["emptied", "deleted", "truncated", "reason", "date"])
def test_a_revocation_cannot_be_dropped_from_the_next_crl(tmp_path, damage):
    ca = make_ca(tmp_path)
    keep, dropped = issue(ca, "one"), issue(ca, "two", hostname="portal.sv.lan")
    for leaf in (keep, dropped):
        revoke(ca, leaf / "server-cert.pem")
    registry = ca.online / "ledger" / "revocations.json"
    entries = json.loads(registry.read_text("utf-8"))
    if damage == "emptied":
        registry.write_text("[]\n", encoding="utf-8")
    elif damage == "deleted":
        registry.unlink()
    elif damage == "truncated":
        registry.write_bytes(registry.read_bytes()[:40])
    else:
        entries[1]["reason" if damage == "reason" else "revokedAt"] = (
            "superseded" if damage == "reason" else "2020-01-01T00:00:00+00:00"
        )
        registry.write_text(json.dumps(entries), encoding="utf-8")
    before = published_state(ca)

    with pytest.raises(pki.PkiRefused, match="recover-revocations"):
        refresh(ca)
    with pytest.raises(pki.PkiRefused, match="recover-revocations"):
        revoke(ca, issue(ca, "three", hostname="x.sv.lan") / "server-cert.pem")
    assert published_state(ca) == before  # no new list was signed
    assert states(pki.check_expiry(ca.online))["revocation registry"] == "invalid"

    # Way out: the signed CRL still holds every revocation.
    result = pki.recover_revocations(ca.online, ca.online / "publish" / pki.ISSUING_CRL_FILE)
    assert result["revocationCount"] == 2
    assert refresh(ca)["revocationCount"] == 2
    assert pki.check_expiry(ca.online)["attention"] is False


@needs_openssl
def test_openssl_still_rejects_a_revoked_leaf_after_the_registry_is_lost(tmp_path):
    ca = make_ca(tmp_path)
    ca.leaf = issue(ca)
    revoke(ca, ca.leaf / "server-cert.pem")
    (ca.online / "ledger" / "revocations.json").write_text("[]\n", encoding="utf-8")
    with pytest.raises(pki.PkiRefused):
        refresh(ca)
    bundle = ca.online / "publish" / pki.CRL_BUNDLE_FILE
    code, output = openssl_verify(ca, *SERVER, "-crl_check_all", "-CRLfile", bundle)
    assert code != 0 and "certificate revoked" in output


def test_a_whole_directory_from_an_old_backup_is_refused(lab):
    """Every file inside is consistent; only the published copy shows it is old."""
    backup = lab.base / "backup"
    shutil.copytree(lab.online, backup)
    revoke(lab, lab.leaf / "server-cert.pem", record=None)
    recorded = record_of(lab.online)
    newest = lab.webs[0] / pki.ISSUING_CRL_FILE
    shutil.copy(lab.online / "publish" / pki.ISSUING_CRL_FILE, newest)
    shutil.rmtree(lab.online)
    shutil.copytree(backup, lab.online)

    with pytest.raises(pki.PkiRefused, match="newer than this CA directory"):
        refresh(lab, record=None)
    with pytest.raises(pki.PkiRefused, match="newer than this CA directory"):
        refresh(lab)
    with pytest.raises(pki.PkiRefused, match="older than the recorded"):
        refresh(lab, record=recorded)
    result = states(pki.check_expiry(lab.online, published=True))
    assert result[f"{lab.urls[0]}/{pki.ISSUING_CRL_FILE}"] == "rolled-back"

    with pytest.raises(pki.PkiRefused, match="not signed"):
        pki.recover_revocations(lab.online, lab.webs[0] / pki.ROOT_CRL_FILE)
    assert pki.recover_revocations(lab.online, newest)["recovered"] == 1
    publish(lab)
    renewed = refresh(lab, record=None)
    assert (renewed["crlNumber"], renewed["revocationCount"]) == (3, 1)


def test_a_rolled_back_directory_that_overtook_the_published_number_is_refused(lab, monkeypatch):
    backup = lab.base / "backup"
    shutil.copytree(lab.online, backup)
    revoke(lab, lab.leaf / "server-cert.pem", record=None)
    shutil.copy(lab.online / "publish" / pki.ISSUING_CRL_FILE, lab.webs[0])  # number 2
    shutil.rmtree(lab.online)
    shutil.copytree(backup, lab.online)
    with monkeypatch.context() as patch:  # as an earlier version of the tool allowed
        patch.setattr(pki, "_confirm_history", lambda *args: None)
        for _ in range(2):
            refresh(lab)  # now at number 3
    with pytest.raises(pki.PkiRefused, match="lacks or changed"):
        refresh(lab, record=None)
    with pytest.raises(pki.PkiRefused, match="lacks or changed"):
        refresh(lab)


def publish(lab, *directories):
    for directory in directories or lab.webs:
        for path in (lab.online / "publish").iterdir():
            shutil.copy(path, directory)


def run_tool(directory, *arguments):
    return subprocess.run(
        [
            *TOOL,
            "--ca-dir",
            directory,
            *arguments,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


def list_signed_by(ca, number, entries=(), key=None):
    """A CRL with chosen content, signed by this issuing CA unless another key is given."""
    builder = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(load(ca.online / "certs" / "ca-cert.pem").subject)
        .last_update(utcnow() - timedelta(minutes=5))
        .next_update(utcnow() + timedelta(days=7))
        .add_extension(x509.CRLNumber(number), critical=False)
    )
    for entry in entries:
        builder = builder.add_revoked_certificate(entry)
    key = key or pki._ca_key(ca.online, ca.online_pass)
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)


PUBLISHED_CASES = {
    "restored-backup-and-old-number": "newer than this CA directory",
    "same-number-other-content": "differs from it",
    "newer-with-fewer-entries": "newer than this CA directory",
    "signed-by-another-key": "not a CRL signed by this CA",
    "not-a-crl": "not a CRL signed by this CA",
}


@pytest.mark.parametrize(
    "command", ["refresh-crl", "revoke", "refresh-crl-manual", "revoke-manual"]
)
@pytest.mark.parametrize("case", PUBLISHED_CASES)
def test_no_command_overrides_what_a_host_publishes(lab, case, command):
    """The published list has number 2 with one revocation; the command must not lose it."""
    backup = lab.base / "backup"
    shutil.copytree(lab.online, backup)
    revoke(lab, lab.leaf / "server-cert.pem")
    publish(lab)
    published = lab.webs[1] / pki.ISSUING_CRL_FILE
    if case == "restored-backup-and-old-number":
        shutil.rmtree(lab.online)
        shutil.copytree(backup, lab.online)
    elif case == "same-number-other-content":
        published.write_bytes(list_signed_by(lab, 2))
    elif case == "newer-with-fewer-entries":
        published.write_bytes(list_signed_by(lab, 3))
    elif case == "signed-by-another-key":
        other = ec.generate_private_key(ec.SECP256R1())
        published.write_bytes(list_signed_by(lab, 2, crl_at(published), other))
    else:
        published.write_bytes(b"<html>not a CRL</html>")
    before = published_state(lab)
    registry = (lab.online / "ledger" / "revocations.json").read_bytes()
    extra = ()
    if command.startswith("revoke"):
        extra = ("--certificate", lab.leaf / "server-cert.pem", "--reason", "key-compromise")

    signing = ["--password-file", lab.online_pass]
    if command.endswith("-manual"):  # The record is as old as the directory.
        signing += record_arguments(record_of(lab.online))
    result = run_tool(lab.online, command, *extra, *signing)
    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert PUBLISHED_CASES[case] in result.stderr
    assert published_state(lab) == before
    assert (lab.online / "ledger" / "revocations.json").read_bytes() == registry
    if case == "newer-with-fewer-entries":
        # The way out must not drop the entry either.
        recovery = run_tool(lab.online, "recover-revocations", "--crl", published)
        assert recovery.returncode == 1 and "recover-revocations refused" in recovery.stderr
        assert published_state(lab) == before


def test_the_command_signs_a_larger_list_when_everything_agrees(lab):
    revoke(lab, lab.leaf / "server-cert.pem")
    publish(lab)
    previous = crl_at(lab.webs[0] / pki.ISSUING_CRL_FILE)
    result = run_tool(lab.online, "refresh-crl", "--password-file", lab.online_pass)
    assert result.returncode == 0, result.stderr
    renewed = crl_at(lab.online / "publish" / pki.ISSUING_CRL_FILE)
    assert pki._crl_number(renewed) == 3
    assert pki._crl_entries(renewed) == pki._crl_entries(previous) != {}


def status(ca):
    return json.loads((ca.online / pki.REFRESH_STATUS_FILE).read_text("utf-8"))


def daily(ca):
    return run_tool(ca.online, "refresh-crl", "--password-file", ca.online_pass)


def rolled_back(lab):
    """Revoke and publish as number 2, then restore the CA directory from before that."""
    backup = lab.base / "backup"
    shutil.copytree(lab.online, backup)
    old = record_of(lab.online)
    revoke(lab, lab.leaf / "server-cert.pem")
    publish(lab)
    recorded = record_of(lab.online)
    shutil.rmtree(lab.online)
    shutil.copytree(backup, lab.online)
    return old, recorded


GATE_CASES = {
    "one-host-down": "does not answer",
    "both-hosts-down": "does not answer",
    "one-host-older": "older than the last signed CRL",
    "both-hosts-older": "older than the last signed CRL",
    "one-host-empty": "does not answer",
    "root-list-differs": "sv-https-root-g2.crl is missing or differs",
    "bundle-missing": "sv-https-crls-g2.pem is missing or differs",
}


@pytest.mark.parametrize("command", ["refresh-crl", "revoke"])
@pytest.mark.parametrize("case", GATE_CASES)
def test_the_unattended_gate_needs_both_hosts_with_the_same_files(lab, case, command):
    revoke(lab, lab.leaf / "server-cert.pem")
    if case == "one-host-older":
        publish(lab, lab.webs[0])
    elif case != "both-hosts-older":
        publish(lab)
    if case in ("one-host-down", "both-hosts-down"):
        for _ in range(1 if case == "one-host-down" else 2):
            stop(lab.servers.pop())
    elif case == "one-host-empty":
        (lab.webs[1] / pki.ISSUING_CRL_FILE).unlink()
    elif case == "root-list-differs":
        refresh(lab, lab.root)
        shutil.copy(lab.root / "publish" / pki.ROOT_CRL_FILE, lab.webs[1])
    elif case == "bundle-missing":
        (lab.webs[1] / pki.CRL_BUNDLE_FILE).unlink()
    before = published_state(lab)
    extra = ()
    if command == "revoke":
        extra = ("--certificate", lab.leaf / "server-cert.pem", "--reason", "key-compromise")
    result = run_tool(lab.online, command, *extra, "--password-file", lab.online_pass)
    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert GATE_CASES[case] in result.stderr
    assert published_state(lab) == before
    if command == "refresh-crl":
        assert status(lab)["ok"] is False and GATE_CASES[case] in status(lab)["reason"]
        assert states(pki.check_expiry(lab.online))["daily CRL refresh"] == "failed"
    # The owner may still sign with the record.
    assert refresh(lab)["revocationCount"] == 1


def test_the_daily_alert_stays_until_a_daily_run_succeeds(lab):
    assert daily(lab).returncode == 0  # number 2
    assert status(lab)["ok"] is True
    assert daily(lab).returncode == 1  # number 2 was not published
    refresh(lab)
    assert states(pki.check_expiry(lab.online))["daily CRL refresh"] == "failed"
    publish(lab)
    assert daily(lab).returncode == 0
    assert states(pki.check_expiry(lab.online))["daily CRL refresh"] == "ok"
    # Any other failure leaves the alert as well, without details that could be private.
    publish(lab)
    lab.online_pass.write_bytes(b"wrong")
    assert daily(lab).returncode == 1
    assert status(lab)["ok"] is False and str(lab.online_pass) not in status(lab)["reason"]
    (lab.online / pki.REFRESH_STATUS_FILE).write_text("null", encoding="utf-8")
    assert states(pki.check_expiry(lab.online))["daily CRL refresh"] == "invalid"


@pytest.mark.parametrize("command", ["refresh-crl", "revoke"])
@pytest.mark.parametrize("option", ["--last-crl-number=1", "--last-crl-sha256=00", "--force"])
def test_the_unattended_commands_have_no_way_around_the_gate(lab, command, option):
    extra = ()
    if command == "revoke":
        extra = ("--certificate", lab.leaf / "server-cert.pem", "--reason", "key-compromise")
    before = published_state(lab)
    signing = ("--password-file", lab.online_pass)
    result = run_tool(lab.online, command, *extra, *signing, option)
    assert result.returncode == 2 and "unrecognized arguments" in result.stderr
    assert published_state(lab) == before


@pytest.mark.parametrize("case", ["all-hosts-down", "one-host-serves-the-old-list"])
def test_a_restored_directory_cannot_drop_a_revocation(lab, case):
    """Both cases of the independent review of 2c98086a, in which the revocation was lost."""
    old, recorded = rolled_back(lab)
    if case == "all-hosts-down":
        while lab.servers:
            stop(lab.servers.pop())
    else:
        publish(lab, lab.webs[0])  # the same old list as the restored directory
        stop(lab.servers.pop())
    before = published_state(lab)

    result = daily(lab)
    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert "does not answer" in result.stderr
    assert status(lab)["ok"] is False
    # The record on the S01 card knows better than everything that was restored.
    manual = ("refresh-crl-manual", "--password-file", lab.online_pass)
    result = run_tool(lab.online, *manual, *record_arguments(recorded))
    assert result.returncode == 1 and "older than the recorded" in result.stderr
    stale = old._replace(recorded_at=utcnow() - timedelta(days=3))
    result = run_tool(lab.online, *manual, *record_arguments(stale))
    assert result.returncode == 1 and "older than two days" in result.stderr
    assert published_state(lab) == before


RECORD_CASES = {
    "right": ({}, None),
    "lower-number": ({"crl_number": 1}, "lower than the last signed CRL (2)"),
    "higher-number": ({"crl_number": 3}, "older than the recorded"),
    "other-hash": ({"crl_sha256": "0" * 64}, "recorded SHA-256 differs"),
    "short-hash": ({"crl_sha256": ""}, "recorded SHA-256 differs"),
    "too-old": ({"recorded_at": timedelta(days=-2, minutes=-1)}, "older than two days"),
    "future": ({"recorded_at": timedelta(hours=1)}, "from the future"),
    "no-time-zone": ({"recorded_at": None}, "needs a time zone"),
}


@pytest.mark.parametrize("command", ["refresh-crl-manual", "revoke-manual"])
@pytest.mark.parametrize("case", RECORD_CASES)
@pytest.mark.parametrize("lab", ["unreachable"], indirect=True)
def test_the_manual_commands_refuse_a_wrong_record(lab, case, command):
    revoke(lab, lab.leaf / "server-cert.pem")
    changes, message = RECORD_CASES[case]
    if "recorded_at" in changes:
        shift = changes["recorded_at"]
        naive = datetime.now().replace(microsecond=0)
        changes = {"recorded_at": naive if shift is None else utcnow() + shift}
    record = record_of(lab.online)._replace(**changes)
    extra = ()
    if command == "revoke-manual":
        extra = ("--certificate", lab.leaf / "server-cert.pem", "--reason", "key-compromise")
    before = published_state(lab)
    signing = ("--password-file", lab.online_pass, *record_arguments(record))
    result = run_tool(lab.online, command, *extra, *signing)
    if message is None:
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)
        assert (output["crlNumber"], output["revocationCount"]) == (3, 1)
        return
    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert message in result.stderr
    assert published_state(lab) == before


def test_the_manual_commands_need_the_whole_record(lab):
    record = record_arguments(record_of(lab.online))
    for index in (0, 2, 4):
        partly = record[:index] + record[index + 2 :]
        signing = ("--password-file", lab.online_pass, *partly)
        result = run_tool(lab.online, "refresh-crl-manual", *signing)
        assert result.returncode == 2 and "required" in result.stderr


def test_a_host_that_is_down_for_days_does_not_let_the_list_expire(lab):
    """Day by day: the daily run stops, the owner signs with the record, the host returns."""
    start_day = utcnow()
    stop(lab.servers.pop())
    for day in (1, 2, 3):
        with pytest.raises(pki.PkiRefused, match="does not answer"):
            refresh(lab, record=None, now=start_day + timedelta(days=day))
    now = start_day + timedelta(days=3)
    seen = pki.check_expiry(lab.online, published=True, now=now)["lastPublished"]["issuing"]
    record = pki.LastRecord(
        seen["crlNumber"], seen["crlSHA256"], datetime.fromisoformat(seen["recordedAt"])
    )
    renewed = refresh(lab, record=record, now=now)
    assert datetime.fromisoformat(renewed["nextUpdate"]) == start_day + timedelta(days=10)


def test_recovery_refuses_an_older_list(tmp_path):
    ca = make_ca(tmp_path)
    old = tmp_path / "old.crl"
    shutil.copy(ca.online / "publish" / pki.ISSUING_CRL_FILE, old)
    revoke(ca, issue(ca) / "server-cert.pem")
    with pytest.raises(pki.PkiRefused, match="newest CRL"):
        pki.recover_revocations(ca.online, old)


def test_an_old_root_medium_is_refused_and_cannot_unrevoke(tmp_path):
    ca = make_ca(tmp_path)
    spare = tmp_path / "spare-medium"
    shutil.copytree(ca.root, spare)
    revoke(ca, ca.online / "certs" / "ca-cert.pem", ca.root)  # CRL 3
    installed = ca.root / "publish" / pki.ROOT_CRL_FILE
    pki.install_root_crl(ca.online, installed)
    old = record_of(spare, pki.ROOT_CRL_FILE)  # CRL 2
    new = record_of(ca.root, pki.ROOT_CRL_FILE)
    signing = ("--password-file", ca.root_pass)
    before = (spare / "publish" / pki.ROOT_CRL_FILE).read_bytes()
    for command, record, message in (
        ("refresh-crl", None, "use the -manual command"),
        ("refresh-crl-manual", new, "older than the recorded"),
        ("refresh-crl-manual", new._replace(crl_number=2), "recorded SHA-256 differs"),
        (
            "refresh-crl-manual",
            old._replace(recorded_at=utcnow() - timedelta(days=3)),
            "older than two days",
        ),
    ):
        arguments = record_arguments(record) if record else ()
        result = run_tool(spare, command, *signing, *arguments)
        assert result.returncode == 1 and message in result.stderr, result.stderr
        assert (spare / "publish" / pki.ROOT_CRL_FILE).read_bytes() == before
    # Even if the record is as old as the medium, the online side keeps the revocation.
    result = run_tool(spare, "refresh-crl-manual", *signing, *record_arguments(old))
    assert result.returncode == 0, result.stderr
    refresh(ca, spare, password_file=ca.root_pass)
    with pytest.raises(pki.PkiRefused, match="lacks or changed"):
        pki.install_root_crl(ca.online, spare / "publish" / pki.ROOT_CRL_FILE)


def test_a_crash_between_registry_crl_and_counter_is_completed(tmp_path, monkeypatch):
    ca = make_ca(tmp_path)
    leaf = issue(ca) / "server-cert.pem"
    replace = pki._replace

    for step, name in enumerate((pki.ISSUING_CRL_FILE, "crl-number", pki.CRL_BUNDLE_FILE)):

        def interrupted(path, data, name=name):
            if path.name == name:
                raise OSError("power loss")
            replace(path, data)

        monkeypatch.setattr(pki, "_replace", interrupted)
        with pytest.raises(OSError, match="power loss"):
            revoke(ca, leaf)
        monkeypatch.setattr(pki, "_replace", replace)
        if step != 1:  # a counter one behind heals by itself
            assert pki.check_expiry(ca.online)["attention"] is True
        assert refresh(ca)["revocationCount"] == 1
        assert pki.check_expiry(ca.online)["attention"] is False


def rewrite(ledger, change):
    entries = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    change(entries)
    ledger.write_bytes("".join(json.dumps(e) + "\n" for e in entries).encode("utf-8"))


def forget_first_issue(ca, ledger):
    """Remove one certificate everywhere and correct the hash, but without the CA key."""
    entry = json.loads(ledger.read_text("utf-8").splitlines()[0])
    (ledger.parent / "issued" / f"{entry['serialNumber']}.pem").unlink()
    rewrite(ledger, lambda entries: entries.pop(0))
    checkpoint = ledger.parent / "issued.checkpoint.json"
    record, data = json.loads(checkpoint.read_text("utf-8")), ledger.read_bytes()
    record.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    checkpoint.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize(
    "tamper",
    [
        lambda ca, ledger: rewrite(ledger, lambda e: e[0].update(notAfter="2099-01-01T00:00:00Z")),
        lambda ca, ledger: rewrite(ledger, lambda e: e[0].update(names=["other.sv.lan"])),
        lambda ca, ledger: rewrite(ledger, lambda e: e.pop(0)),
        lambda ca, ledger: rewrite(ledger, lambda e: e.reverse()),
        lambda ca, ledger: rewrite(ledger, lambda e: e.append(e[0])),
        lambda ca, ledger: ledger.write_bytes(b""),
        lambda ca, ledger: ledger.unlink(),
        lambda ca, ledger: (ledger.parent / "issued.checkpoint.json").unlink(),
        lambda ca, ledger: next((ledger.parent / "issued").glob("*.pem")).unlink(),
        lambda ca, ledger: [
            path.write_bytes((ca.online / "certs" / "root-cert.pem").read_bytes())
            for path in (ledger.parent / "issued").glob("*.pem")
        ],
        forget_first_issue,
    ],
    ids=[
        "expiry", "names", "row-removed", "reordered", "duplicated",
        "emptied", "deleted", "no-checkpoint", "certificate-removed", "certificate-swapped", "hash-corrected",
    ],
)  # fmt: skip
def test_an_edited_issuance_ledger_raises_the_alarm_and_stops_issuing(tmp_path, tamper, request):
    now = utcnow()
    ca = make_ca(tmp_path, now=now)
    issue(ca, "one", now=now)
    issue(ca, "two", now=now, hostname="portal.sv.lan")
    later = now + timedelta(days=60)
    refresh(ca, now=later)
    assert pki.check_expiry(ca.online, now=now)["attention"] is False
    assert [v for k, v in states(pki.check_expiry(ca.online, now=later)).items() if HOST in k] == [
        "warning"
    ]
    tamper(ca, ca.online / "ledger" / "issued.jsonl")
    result = pki.check_expiry(ca.online, now=later)
    assert result["attention"] is True
    # Duplicated or trailing lines are outside the signed part and change nothing.
    state = states(result)["issuance ledger"]
    if request.node.callspec.id == "duplicated":
        assert state == "unfinished"
        assert [v for k, v in states(result).items() if HOST in k] == ["warning"]
        return
    assert state == "invalid"
    with pytest.raises(pki.PkiRefused, match="issuance ledger"):
        issue(ca, "three", hostname="x.sv.lan")
    assert not (tmp_path / "three").exists()


def test_an_interrupted_issue_is_reported_and_completed(tmp_path, monkeypatch):
    ca = make_ca(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(pki, "_write_checkpoint", lambda *args: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            issue(ca, "lost")
    assert states(pki.check_expiry(ca.online))["issuance ledger"] == "unfinished"
    issue(ca, "next", hostname="portal.sv.lan")
    assert states(pki.check_expiry(ca.online))["issuance ledger"] == "ok"
    assert len((ca.online / "ledger" / "issued.jsonl").read_text("utf-8").splitlines()) == 2


def pending_request(base):
    password_file = base / "new-secret" / "issuing.pass"
    request = pki.initialize_issuing(base / "new", password_file=password_file)
    return SimpleNamespace(
        base=base,
        online=base / "new",
        online_pass=password_file,
        path=Path(request["request"]),
        sha256=request["requestSHA256"],
    )


def sign(ca, request, output, **kwargs):
    return pki.sign_issuing(
        ca.root,
        request.path,
        output,
        request_sha256=request.sha256,
        **{**signer(ca.root, ca, kwargs.get("now")), **kwargs},
    )


def test_an_expired_root_signs_nothing_and_never_outlives_itself(tmp_path):
    now = utcnow()
    ca = make_ca(tmp_path / "a", now=now)
    request = pending_request(tmp_path)
    root = load(ca.root / "certs" / "ca-cert.pem")
    end = root.not_valid_after_utc
    for moment in (end, end + timedelta(days=1), now - timedelta(days=1)):
        with pytest.raises(pki.PkiRefused, match="root CA certificate is expired"):
            sign(ca, request, tmp_path / "refused", now=moment)
    assert not (tmp_path / "refused").exists()

    # In its last year the root may still sign, but only up to its own end.
    late, transfer = end - timedelta(days=10), tmp_path / "late"
    sign(ca, request, transfer, now=late)
    assert load(transfer / "issuing-cert.pem").not_valid_after_utc == end
    install = partial(
        pki.install_issuing,
        request.online,
        transfer,
        root_sha256=pki._certificate_fingerprint(root),
        password_file=request.online_pass,
    )
    with pytest.raises(pki.PkiRefused, match="expired"):
        install(now=end + timedelta(seconds=1))
    install(now=late)
    with pytest.raises(pki.PkiRefused, match="expired"):
        issue(request, now=end)


USAGE = pki._key_usage()
BASIC = x509.BasicConstraints


@pytest.mark.parametrize(
    "change,message",
    [
        ({}, None),
        ({"days": 1096}, "valid for too long"),
        ({"basic": BASIC(ca=True, path_length=1)}, "required profile"),
        ({"basic": BASIC(ca=False, path_length=None)}, "required profile"),
        ({"usage": None}, "required profile"),
        ({"names": None}, "required profile"),
        ({"noncritical": "basic"}, "required profile"),
        ({"noncritical": "usage"}, "required profile"),
        ({"noncritical": "names"}, "required profile"),
        ({"start": 1}, "not valid yet"),
        ({"root_age": 3640}, "valid for too long"),
    ],
    ids=[
        "good",
        "too-long",
        "path-length",
        "not-a-ca",
        "no-key-usage",
        "no-names",
        "basic-not-critical",
        "usage-not-critical",
        "names-not-critical",
        "future",
        "outlives-root",
    ],
)
def test_install_checks_the_whole_profile_of_the_signed_certificate(tmp_path, change, message):
    """A certificate the real root signed, but not with this tool's profile."""
    now = utcnow()
    ca = make_ca(tmp_path / "a", now=now)
    now += timedelta(days=change.get("root_age", 0))
    request = pending_request(tmp_path)
    transfer = tmp_path / "t"
    sign(ca, request, transfer, now=now)
    root, good = load(transfer / "root-cert.pem"), load(transfer / "issuing-cert.pem")
    start = now + timedelta(days=change.get("start", 0)) - timedelta(minutes=5)
    builder = (
        x509.CertificateBuilder()
        .subject_name(good.subject)
        .issuer_name(root.subject)
        .public_key(good.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + timedelta(days=change.get("days", 1095)))
        .add_extension(pki._distribution_point(URLS, "root"), critical=False)
    )
    for name, default in (("basic", BASIC(True, 0)), ("usage", USAGE), ("names", None)):
        value = change.get(name, pki._name_constraints() if name == "names" else default)
        if value is not None:
            builder = builder.add_extension(value, critical=change.get("noncritical") != name)
    forged = builder.sign(pki._ca_key(ca.root, ca.root_pass), hashes.SHA256())
    (transfer / "issuing-cert.pem").write_bytes(forged.public_bytes(serialization.Encoding.PEM))
    install = partial(
        pki.install_issuing,
        request.online,
        transfer,
        root_sha256=pki._certificate_fingerprint(root),
        password_file=request.online_pass,
        now=now,
    )
    if message is None:
        assert install()["role"] == "issuing"
        return
    with pytest.raises(pki.PkiRefused, match=message):
        install()
    assert not (request.online / "public-metadata.json").exists()


@pytest.mark.parametrize("noncritical", [None, "basic", "usage", "names"])
def test_a_root_with_a_noncritical_constraint_is_refused_everywhere(tmp_path, noncritical):
    ca = make_ca(tmp_path / "a")
    request, transfer = pending_request(tmp_path), tmp_path / "t"
    sign(ca, request, transfer)
    path, key = ca.root / "certs" / "ca-cert.pem", pki._ca_key(ca.root, ca.root_pass)
    good = load(path)
    builder = (
        x509.CertificateBuilder()
        .subject_name(good.subject)
        .issuer_name(good.issuer)
        .public_key(good.public_key())
        .serial_number(good.serial_number)
        .not_valid_before(good.not_valid_before_utc)
        .not_valid_after(good.not_valid_after_utc)
    )
    values = {"basic": BASIC(True, 1), "usage": USAGE, "names": pki._name_constraints()}
    for name, value in values.items():
        builder = builder.add_extension(value, critical=name != noncritical)
    root = builder.sign(key, hashes.SHA256())
    pem = root.public_bytes(serialization.Encoding.PEM)
    path.write_bytes(pem)
    (transfer / "root-cert.pem").write_bytes(pem)
    fingerprint = pki._certificate_fingerprint(root)
    metadata = ca.root / "public-metadata.json"
    record = json.loads(metadata.read_text("utf-8")) | {"certificateSHA256": fingerprint}
    metadata.write_text(json.dumps(record), encoding="utf-8")

    install = ("install-issuing", "--transfer", transfer, "--root-sha256", fingerprint)
    installed = run_tool(request.online, *install, "--password-file", request.online_pass)
    if noncritical is None:
        assert installed.returncode == 0, installed.stderr
        assert sign(ca, request, tmp_path / "again")["alreadyIssued"] is True
        return
    assert installed.returncode == 1
    assert "root CA certificate does not have the required profile" in installed.stderr
    with pytest.raises(pki.PkiRefused, match="required profile"):
        sign(ca, request, tmp_path / "again")


def test_install_refuses_an_issuing_ca_that_its_root_already_revoked(tmp_path):
    ca = make_ca(tmp_path / "a")
    request, transfer = pending_request(tmp_path), tmp_path / "t"
    signed = sign(ca, request, transfer)
    revoke(ca, transfer / "issuing-cert.pem", ca.root)
    shutil.copy(ca.root / "publish" / pki.ROOT_CRL_FILE, transfer)
    with pytest.raises(pki.PkiRefused, match="lists this issuing CA as revoked"):
        pki.install_issuing(
            request.online,
            transfer,
            root_sha256=signed["rootSHA256"],
            password_file=request.online_pass,
        )


@pytest.mark.parametrize("failure", [None, "_write_checkpoint", "_sign_crl"])
def test_repeating_a_request_returns_the_same_issuing_certificate(tmp_path, monkeypatch, failure):
    ca = make_ca(tmp_path / "a")
    request = pending_request(tmp_path)
    if failure:
        with monkeypatch.context() as patch:
            patch.setattr(pki, failure, lambda *args: (_ for _ in ()).throw(OSError("lost")))
            with pytest.raises(OSError, match="lost"):
                sign(ca, request, tmp_path / "first")
    else:
        assert sign(ca, request, tmp_path / "first")["alreadyIssued"] is False
    second = sign(ca, request, tmp_path / "second")
    third = sign(ca, request, tmp_path / "third")
    assert second["alreadyIssued"] is third["alreadyIssued"] is True
    outputs = [path for path in ("first", "second", "third") if (tmp_path / path).exists()]
    contents = {
        tuple(sorted((p.name, p.read_bytes()) for p in (tmp_path / name).iterdir()))
        for name in outputs
    }
    assert len(contents) == 1 and len(outputs) == (2 if failure else 3)
    assert len((ca.root / "ledger" / "issued.jsonl").read_text("utf-8").splitlines()) == 2
    assert len(list((ca.root / "ledger" / "issued").iterdir())) == 2
    assert pki.check_expiry(ca.root)["attention"] is False

    revoke(ca, tmp_path / "second" / "issuing-cert.pem", ca.root)
    with pytest.raises(pki.PkiRefused, match="was revoked"):
        sign(ca, request, tmp_path / "fourth")


def test_a_stale_pem_bundle_is_reported_until_it_is_rebuilt(tmp_path, monkeypatch):
    ca = make_ca(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(pki, "_write_crl_bundle", lambda *args: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            refresh(ca)
    assert states(pki.check_expiry(ca.online))["CRL bundle"] == "outdated"
    refresh(ca)
    assert pki.check_expiry(ca.online)["attention"] is False

    refresh(ca, ca.root)
    root_crl = ca.root / "publish" / pki.ROOT_CRL_FILE
    with monkeypatch.context() as patch:
        patch.setattr(pki, "_write_crl_bundle", lambda *args: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            pki.install_root_crl(ca.online, root_crl)
    assert states(pki.check_expiry(ca.online))["CRL bundle"] == "outdated"
    pki.install_root_crl(ca.online, root_crl)  # the same file again
    assert pki.check_expiry(ca.online)["attention"] is False
    (ca.online / "publish" / pki.CRL_BUNDLE_FILE).unlink()
    assert states(pki.check_expiry(ca.online))["CRL bundle"] == "invalid"


def test_revoking_an_unlisted_certificate_exits_3(lab):
    ca, leaf = lab, lab.leaf
    (ca.online / "ledger" / "issued.jsonl").write_bytes(b"")
    result = subprocess.run(
        [
            *TOOL, "--ca-dir", ca.online,
            "revoke", "--certificate", leaf / "server-cert.pem", "--reason", "key-compromise",
            "--password-file", ca.online_pass,
        ],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert result.returncode == 3, result.stderr
    assert json.loads(result.stdout)["inIssuanceLedger"] is False


# --- Real clients ------------------------------------------------------------


class CrlFiles(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Hello(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer looks up the host name here, which takes seconds for 127.0.0.2.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def stop(server):
    server.shutdown()
    server.server_close()


def closed_port(host):
    with socket.socket() as probe:
        probe.bind((host, 0))
        return probe.getsockname()[1]


@pytest.fixture
def lab(tmp_path, monkeypatch, request):
    """A throwaway CA whose two CRL addresses are loopback servers.

    Scenarios: good, revoked, issuing-revoked, crl-expired, root-crl-expired,
    unreachable (both hosts down), first-down (only the second answers),
    not-published (both hosts answer 404).
    """
    scenario = getattr(request, "param", "good")
    loopback = ipaddress.ip_network("127.0.0.0/8")
    monkeypatch.setattr(pki, "CRL_NETWORKS", (*pki.CRL_NETWORKS, loopback))
    hosts = ["127.0.0.1", "127.0.0.2"]
    down = {"unreachable": hosts, "first-down": hosts[:1]}.get(scenario, [])
    webs = [tmp_path / "web1", tmp_path / "web2"]
    servers, urls = [], []
    for host, web in zip(hosts, webs):
        web.mkdir()
        if host in down:
            urls.append(f"http://{host}:{closed_port(host)}")
            continue
        server = start(LocalServer((host, 0), partial(CrlFiles, directory=str(web))))
        servers.append(server)
        urls.append(f"http://{host}:{server.server_port}")
    now = utcnow()
    created = now - timedelta(days=200) if scenario == "root-crl-expired" else now
    ca = make_ca(tmp_path, urls, now=created)
    leaf = issue(ca, now=now)

    def publish_all():
        for web in webs if scenario != "not-published" else ():
            for path in (ca.online / "publish").iterdir():
                shutil.copy(path, web)

    publish_all()
    if scenario == "revoked":
        revoke(ca, leaf / "server-cert.pem")
    elif scenario == "issuing-revoked":
        revoke(ca, ca.online / "certs" / "ca-cert.pem", ca.root)
        pki.install_root_crl(ca.online, ca.root / "publish" / pki.ROOT_CRL_FILE)
    elif scenario == "crl-expired":
        past = now - timedelta(days=8)
        refresh(ca, now=past)
    elif scenario == "root-crl-expired":
        refresh(ca, now=now)
    publish_all()
    ca.leaf, ca.webs, ca.servers, ca.urls = leaf, webs, servers, urls
    yield ca
    for server in ca.servers:
        stop(server)


def openssl_verify(ca, *arguments, leaf=None):
    certs = ca.online / "certs"
    result = subprocess.run(
        [
            OPENSSL, "verify", "-CAfile", certs / "root-cert.pem",
            "-untrusted", certs / "ca-cert.pem", *arguments,
            leaf or ca.leaf / "server-cert.pem",
        ],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    return result.returncode, result.stdout + result.stderr


OPENSSL_CASES = [
    ("good", None),
    ("revoked", "certificate revoked"),
    ("issuing-revoked", "certificate revoked"),
    ("crl-expired", "CRL has expired"),
    ("root-crl-expired", "CRL has expired"),
]
SERVER = ("-purpose", "sslserver", "-verify_hostname", HOST)


@needs_openssl
@pytest.mark.parametrize(
    "lab,error",
    [*OPENSSL_CASES, ("not-published", "unable to get certificate CRL")],
    indirect=["lab"],
)
def test_openssl_with_the_published_crl_file(lab, error):
    bundle = lab.webs[0] / pki.CRL_BUNDLE_FILE
    source = ("-CRLfile", bundle) if bundle.exists() else ()
    code, output = openssl_verify(lab, *SERVER, "-crl_check_all", *source)
    assert (code == 0) is (error is None), output
    assert error is None or error in output


@needs_openssl
@pytest.mark.parametrize(
    "lab,error",
    [
        ("good", None),
        ("revoked", "certificate revoked"),
        ("crl-expired", "CRL has expired"),
        # Not "unreachable": openssl retries a refused connection without a time limit.
        ("not-published", "unable to get certificate CRL"),
    ],
    indirect=["lab"],
)
def test_openssl_downloading_from_the_certificate_address(lab, error):
    # Server certificate only: -crl_check_all also wants a CRL for the root itself,
    # which has no address by design. The published file covers the whole chain.
    code, output = openssl_verify(lab, *SERVER, "-crl_check", "-crl_download")
    assert (code == 0) is (error is None), output
    assert error is None or error in output


@needs_openssl
@pytest.mark.parametrize("lab", ["revoked"], indirect=True)
def test_openssl_default_does_not_check_revocation(lab):
    """Recorded so nobody reads a plain Linux TLS success as a revocation check."""
    assert openssl_verify(lab, *SERVER)[0] == 0


def windows_curl(ca, host=HOST, leaf=None):
    """A real Schannel handshake with curl's default revocation behaviour.

    --cacert makes the throwaway root the only trusted one for this call. Windows
    does not settle revocation below an untrusted root, so a check that merely
    ignored the missing trust would not be evidence.
    """
    leaf = leaf or ca.leaf
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(leaf / "server-chain.pem", leaf / "server-key.pem")
    server = LocalServer(("127.0.0.1", 0), Hello)
    server.handle_error = lambda *args: None  # A client that refuses us just hangs up.
    server.socket = context.wrap_socket(server.socket, server_side=True)
    start(server)
    port = server.server_port
    try:
        return subprocess.run(
            [
                WINDOWS_CURL, "-q", "--noproxy", "*", "-sS", "-m", "60", "-o", "NUL",
                "-w", "%{http_code}", "--cacert", ca.online / "certs" / "root-cert.pem",
                "--connect-to", f"{host}:{port}:127.0.0.1:{port}", f"https://{host}:{port}/",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )  # fmt: skip
    finally:
        stop(server)


REVOKED = "has been revoked"
UNKNOWN = "revocation status is unknown"


@needs_windows
@pytest.mark.parametrize(
    "lab,error",
    [
        ("good", None),
        ("first-down", None),
        ("revoked", REVOKED),
        ("issuing-revoked", REVOKED),
        ("crl-expired", UNKNOWN),
        ("root-crl-expired", UNKNOWN),
        ("unreachable", UNKNOWN),
        ("not-published", UNKNOWN),
    ],
    indirect=["lab"],
)
def test_windows_default_check(lab, error):
    result = windows_curl(lab)
    assert (result.returncode, result.stdout) == ((0, "200") if error is None else (60, "000"))
    assert error is None or error in result.stderr


def outside_certificate(ca, name) -> Path:
    """Sign a name the CA must not vouch for, as a stolen issuing key could."""
    issuer = load(ca.online / "certs" / "ca-cert.pem")
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "outside")]))
        .issuer_name(issuer.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(utcnow() - timedelta(minutes=5))
        .not_valid_after(utcnow() + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([name]), critical=False)
        .add_extension(pki._distribution_point(ca.urls, "issuing"), critical=False)
        .sign(pki._ca_key(ca.online, ca.online_pass), hashes.SHA256())
    )
    output = ca.base / "outside"
    output.mkdir()
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    (output / "server-cert.pem").write_bytes(pem)
    (output / "server-chain.pem").write_bytes(pem + issuer.public_bytes(serialization.Encoding.PEM))
    (output / "server-key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return output


OUTSIDE = pytest.mark.parametrize(
    "name",
    [
        x509.DNSName("login.example.com"),
        x509.DNSName("notsv.lan"),
        x509.IPAddress(ipaddress.ip_address("198.51.100.10")),
    ],
    ids=["foreign-name", "suffix-lookalike", "foreign-address"],
)


@needs_openssl
@OUTSIDE
def test_openssl_enforces_the_name_constraints(lab, name):
    code, output = openssl_verify(lab, leaf=outside_certificate(lab, name) / "server-cert.pem")
    assert code != 0
    assert "permitted subtree violation" in output


@needs_windows
@OUTSIDE
def test_windows_enforces_the_name_constraints(lab, name):
    # The requested host matches the certificate, so only the constraint can refuse it.
    result = windows_curl(lab, str(name.value), outside_certificate(lab, name))
    assert (result.returncode, result.stdout) == (60, "000")
    assert "0x00004000" in result.stderr  # CERT_TRUST_HAS_NOT_PERMITTED_NAME_CONSTRAINT


def test_check_expiry_compares_both_published_copies(lab):
    result = pki.check_expiry(lab.online, published=True)
    assert result["attention"] is False
    assert sum(item["item"].startswith("http://") for item in result["items"]) == 6

    # What the S01 card records is exactly what the manual command later asks for.
    for role, directory in (("issuing", lab.online), ("root", lab.root)):
        name = pki._crl_file(role)
        seen, record = result["lastPublished"][role], record_of(directory, name)
        assert (seen["crlNumber"], seen["crlSHA256"]) == record[:2]

    urls = [f"{base}/{pki.ISSUING_CRL_FILE}" for base in lab.urls]
    # The published copies themselves are the proof that this directory is current.
    assert refresh(lab, record=None)["crlNumber"] == 2
    unpublished = pki.check_expiry(lab.online, published=True)["lastPublished"]
    assert unpublished["issuing"] is None and unpublished["root"] is not None
    outdated = states(pki.check_expiry(lab.online, published=True))
    assert [outdated[url] for url in urls] == ["outdated", "outdated"]
    bundles = [f"{base}/{pki.CRL_BUNDLE_FILE}" for base in lab.urls]
    assert [outdated[url] for url in bundles] == ["outdated", "outdated"]

    (lab.webs[0] / pki.ISSUING_CRL_FILE).write_bytes(b"<html>not a CRL</html>")
    stop(lab.servers.pop())
    broken = states(pki.check_expiry(lab.online, published=True))
    assert [broken[url] for url in urls] == ["invalid", "unreachable"]
