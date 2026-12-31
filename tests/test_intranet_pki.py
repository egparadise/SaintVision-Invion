"""PG-free checks for the private root/intermediate certificate boundary."""

import hashlib
import ipaddress
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID
from cryptography.x509.verification import PolicyBuilder, Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import intranet_pki
from test_intranet_pki_crl import URLS, make_ca

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def example_network(monkeypatch):
    """Let the tool accept documentation addresses (RFC 5737) instead of the real LAN."""
    network = ipaddress.ip_network("192.0.2.0/24")
    monkeypatch.setattr(intranet_pki, "ADDRESS_CONSTRAINT", network)
    monkeypatch.setattr(intranet_pki, "CRL_NETWORKS", (network,))


def initialize(tmp_path: Path) -> tuple[Path, Path]:
    ca = make_ca(tmp_path)
    return ca.online, ca.online_pass


def test_initializes_browser_compatible_chain_with_separated_passphrases(tmp_path: Path):
    ca = make_ca(tmp_path)
    paths = intranet_pki._authority(ca.online)
    root = x509.load_pem_x509_certificate(paths["root_certificate"].read_bytes())
    intermediate = x509.load_pem_x509_certificate(paths["certificate"].read_bytes())
    root.public_key().verify(
        intermediate.signature,
        intermediate.tbs_certificate_bytes,
        ec.ECDSA(intermediate.signature_hash_algorithm),
    )
    chain = paths["chain"].read_bytes()
    assert chain.startswith(intermediate.public_bytes(serialization.Encoding.PEM))
    assert chain.endswith(root.public_bytes(serialization.Encoding.PEM))
    assert root.extensions.get_extension_for_class(x509.BasicConstraints).value.path_length == 1
    assert (
        intermediate.extensions.get_extension_for_class(x509.BasicConstraints).value.path_length
        == 0
    )
    assert isinstance(root.public_key(), ec.EllipticCurvePublicKey)
    assert isinstance(root.public_key().curve, ec.SECP256R1)
    assert isinstance(intermediate.public_key().curve, ec.SECP256R1)
    assert json.loads(paths["revocations"].read_text(encoding="utf-8")) == []

    with pytest.raises(ValueError, match="new or empty"):
        intranet_pki.initialize_issuing(ca.online, password_file=tmp_path / "another.pass")
    with pytest.raises(ValueError, match="new or empty"):
        intranet_pki.initialize_root(
            ca.root, password_file=tmp_path / "another.pass", crl_urls=URLS
        )

    source = (REPO_ROOT / "tools" / "intranet_pki.py").read_text(encoding="utf-8")
    assert "private_file(root_password_file)" in source
    assert "private_file(password_file)" in source
    assert "private_directory(root_password_file.parent)" not in source
    assert "private_directory(password_file.parent)" not in source


def test_https_cannot_be_created_with_an_online_root(tmp_path: Path):
    with pytest.raises(ValueError, match="offline root"):
        intranet_pki.initialize(
            tmp_path / "ca", root_password_file=tmp_path / "root.pass", profile="https"
        )
    assert not (tmp_path / "ca").exists()


def test_issues_exact_cp_dns_and_private_ip_without_printing_key(tmp_path: Path):
    ca_dir, password_file = initialize(tmp_path)
    output = tmp_path / "cp"

    result = intranet_pki.issue_server(
        ca_dir,
        output,
        hostname="cp.sv.lan",
        address="192.0.2.10",
        password_file=password_file,
    )

    certificate = x509.load_pem_x509_certificate((output / "server-cert.pem").read_bytes())
    san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["cp.sv.lan"]
    assert [str(value) for value in san.get_values_for_type(x509.IPAddress)] == ["192.0.2.10"]
    assert list(certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [
        ExtendedKeyUsageOID.SERVER_AUTH
    ]
    assert result["privateKeyExported"] is False
    assert result["publicKeyAlgorithm"] == "ECDSA-P256"
    assert "PRIVATE" not in json.dumps(result)
    intermediate = x509.load_pem_x509_certificate(
        intranet_pki._authority(ca_dir)["certificate"].read_bytes()
    )
    intermediate.public_key().verify(
        certificate.signature,
        certificate.tbs_certificate_bytes,
        ec.ECDSA(certificate.signature_hash_algorithm),
    )
    root = x509.load_pem_x509_certificate(
        intranet_pki._authority(ca_dir)["root_certificate"].read_bytes()
    )
    verifier = PolicyBuilder().store(Store([root])).build_server_verifier(x509.DNSName("cp.sv.lan"))
    verified = verifier.verify(certificate, [intermediate])
    assert verified[0] == certificate

    with pytest.raises(ValueError, match="canonical .sv.lan"):
        intranet_pki.issue_server(
            ca_dir,
            tmp_path / "wrong",
            hostname="cp.example.com",
            address="192.0.2.10",
        )


def test_revocation_registry_and_crl_bind_the_issued_certificate(tmp_path: Path, monkeypatch):
    ca_dir, password_file = initialize(tmp_path)
    # Both CRL hosts are up to date. The example addresses are never contacted.
    published = intranet_pki._authority(ca_dir)["publish"]
    monkeypatch.setattr(
        intranet_pki, "_fetch", lambda url: (published / url.rsplit("/", 1)[1]).read_bytes()
    )
    output = tmp_path / "cp"
    intranet_pki.issue_server(
        ca_dir,
        output,
        hostname="cp.sv.lan",
        address="192.0.2.10",
        password_file=password_file,
    )
    certificate_path = output / "server-cert.pem"
    certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())

    result = intranet_pki.revoke(
        ca_dir,
        certificate_path,
        reason="superseded",
        password_file=password_file,
        now=datetime.now(timezone.utc),
    )

    paths = intranet_pki._authority(ca_dir)
    crl = x509.load_der_x509_crl((paths["publish"] / intranet_pki.ISSUING_CRL_FILE).read_bytes())
    assert crl.get_revoked_certificate_by_serial_number(certificate.serial_number) is not None
    entries = json.loads(paths["revocations"].read_text(encoding="utf-8"))
    assert entries[0]["certificateSHA256"] == result["revokedCertificateSHA256"]
    assert entries[0]["reason"] == "superseded"

    refreshed = intranet_pki.refresh_crl(
        ca_dir,
        password_file=password_file,
        now=datetime.now(timezone.utc),
    )
    assert refreshed["revocationCount"] == 1
    assert refreshed["crlNumber"] == result["crlNumber"] + 1
    assert refreshed["nextUpdate"]


def test_rejects_a_certificate_from_another_issuer(tmp_path: Path):
    ca_dir, _ = initialize(tmp_path)
    foreign_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    # The parser reaches the issuer check before any use of this certificate.
    foreign = (
        x509.CertificateBuilder()
        .subject_name(intranet_pki._name("foreign"))
        .issuer_name(intranet_pki._name("foreign"))
        .public_key(foreign_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now.replace(year=now.year + 1))
        .sign(foreign_key, algorithm=hashes.SHA256())
    )
    certificate_path = tmp_path / "foreign.pem"
    certificate_path.write_bytes(foreign.public_bytes(serialization.Encoding.PEM))

    with pytest.raises(ValueError, match="not issued"):
        intranet_pki.revoke(ca_dir, certificate_path, reason="key-compromise", now=now)


PILOT_EVIDENCE = "docs/vault/30_Development/Evidence/card150-intranet-pki-lan-pilot.json"


def test_public_pilot_preserves_the_corrected_historical_observation():
    # This correction identifies the uncommitted observation tools first captured in d3d8d927.
    correction = "1125536392cd42ba45ba81ac13b7c9e4aeb167ef"
    original = json.loads(
        subprocess.check_output(["git", "show", f"{correction}:{PILOT_EVIDENCE}"], cwd=REPO_ROOT)
    )
    current = json.loads((REPO_ROOT / PILOT_EVIDENCE).read_text(encoding="utf-8"))
    # Freeze the complete last published file, including historical hash maps.
    published = subprocess.check_output(["git", "show", f"8d0e46c6fc3009048abd987dfd9451a68f2369bf:{PILOT_EVIDENCE}"], cwd=REPO_ROOT)
    assert (REPO_ROOT / PILOT_EVIDENCE).read_bytes().replace(b"\r\n", b"\n") == published
    # The original observation predates subsequent changes to the tool maps.
    for key in ("toolSHA256", "toolGitBlobSHA1"):
        assert current["source"].pop(key).keys() == original["source"].pop(key).keys()
    assert current == original


def test_public_pilot_evidence_is_redacted_and_bound_to_the_tooling():
    evidence = json.loads((REPO_ROOT / PILOT_EVIDENCE).read_text(encoding="utf-8"))
    serialized = json.dumps(evidence, sort_keys=True).lower()

    assert not re.search(
        r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b", serialized
    )
    assert ".sv.lan" not in serialized
    assert "nod_" not in serialized
    assert "fingerprint" not in serialized
    assert evidence["pki"]["https"]["rootOffline"] is False
    assert evidence["pki"]["https"]["publicKeyAlgorithm"] == "ECDSA-P256"
    assert evidence["databaseBoundary"]["pilotStateRebound"] is False
    assert evidence["databaseBoundary"]["activePilotStateBound"] is False
    assert evidence["pilot"]["observationStatus"] == "historical-state-database-stopped"
    assert evidence["pilot"]["observedAt"] == "2026-09-30T00:08:01+09:00"
    assert evidence["pilot"]["observationToolState"] == "uncommitted-working-tree"
    assert (
        evidence["pilot"]["observationToolFirstCommittedIn"]
        == evidence["workers"][0]["observationToolFirstCommittedIn"]
    )
    assert all("observedAt" in worker for worker in evidence["workers"])
    assert evidence["workers"][2]["observedAt"] is None
    assert evidence["workers"][2]["observationToolFirstCommittedIn"] is None
    assert evidence["workers"][2]["observationToolState"] == "not-run"
    assert evidence["pilot"]["agentImageBuildRecipe"]["presentInAgentImageSourceCommit"] is False

    for relative_path, expected in evidence["source"]["toolSHA256"].items():
        blob_oid = evidence["source"]["toolGitBlobSHA1"][relative_path]
        blob = subprocess.run(
            ["git", "cat-file", "blob", blob_oid],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        ).stdout
        assert hashlib.sha256(blob).hexdigest() == expected
        historical_oid = subprocess.run(
            ["git", "rev-parse", f"8d0e46c6fc3009048abd987dfd9451a68f2369bf:{relative_path}"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert historical_oid == blob_oid


def test_cli_accepts_root_password_after_init_subcommand(tmp_path: Path, monkeypatch, capsys):
    ca_dir = tmp_path / "ca"
    root_password = tmp_path / "offline-secret" / "root.pass"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "intranet_pki.py",
            "--ca-dir",
            str(ca_dir),
            "init-node-mtls",
            "--root-password-file",
            str(root_password),
        ],
    )

    assert intranet_pki.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["publicKeyAlgorithm"] == "Ed25519"
    assert root_password.is_file()
