"""Operate the private SaintVision intranet PKI without exporting Node keys.

All private material must live below an ignored operator directory.  The root
key is used only to create the issuing intermediate; day-to-day server and Node
certificates are signed by the intermediate.  Commands print redacted metadata,
never a private key or passphrase.

HTTPS uses an offline root: init-root and sign-issuing run where the root media is
mounted, init-issuing and install-issuing on the online host.  Its certificates
carry CRL addresses, so an unrefreshed or unpublished CRL stops Windows clients.
refresh-crl and revoke sign only while both CRL hosts serve exactly this CA's last
lists; the -manual commands are the exception and need the independent record.
The Node mTLS profile (init-node-mtls) is a separate hierarchy without CRL
addresses, name constraints or an issuance ledger.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import ipaddress
import json
import os
import re
import secrets
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT_COMMON_NAME = "SaintVision Intranet HTTPS Root CA G2"
INTERMEDIATE_COMMON_NAME = "SaintVision Intranet HTTPS Issuing CA G2"
NODE_ROOT_COMMON_NAME = "SaintVision Intranet Node mTLS Root CA 2026"
NODE_INTERMEDIATE_COMMON_NAME = "SaintVision Intranet Node mTLS Issuing CA 2026"
ROOT_VALID_DAYS = 3650
INTERMEDIATE_VALID_DAYS = 1095
SERVER_VALID_DAYS = 90
HTTPS_CA_SCHEMA = "saintvision-intranet-https-ca:3"
DNS_CONSTRAINT = "sv.lan"
ADDRESS_CONSTRAINT = ipaddress.ip_network("192.168.45.0/24")
CRL_NETWORKS = (ADDRESS_CONSTRAINT,)
CRL_DAYS = {"root": 180, "issuing": 7}
# The number and hash are recorded daily, so an older record cannot show what is the last CRL.
RECORD_MAX_AGE = timedelta(days=2)
REFRESH_OVERDUE = timedelta(hours=26)  # the issuing CRL is signed daily
ROOT_CRL_FILE = "sv-https-root-g2.crl"
ISSUING_CRL_FILE = "sv-https-issuing-g2.crl"
CRL_BUNDLE_FILE = "sv-https-crls-g2.pem"
REFRESH_STATUS_FILE = "crl-refresh-status.json"
MAX_CRL_BYTES = 1024 * 1024
REPLACE_ATTEMPTS = 25  # five seconds
BACKDATE = timedelta(minutes=5)
# Prefixed to the signed ledger record, so the signature can never pass for a certificate or CRL.
CHECKPOINT_CONTEXT = b"saintvision-intranet-issuance-ledger:1\n"
_HOSTNAME = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z"
)
_REASONS = {
    "key-compromise": x509.ReasonFlags.key_compromise,
    "affiliation-changed": x509.ReasonFlags.affiliation_changed,
    "superseded": x509.ReasonFlags.superseded,
    "cessation-of-operation": x509.ReasonFlags.cessation_of_operation,
    "privilege-withdrawn": x509.ReasonFlags.privilege_withdrawn,
}


class LastRecord(NamedTuple):
    """The last CRL according to a record kept outside the CA directory and the CRL hosts."""

    crl_number: int
    crl_sha256: str
    recorded_at: datetime


def _run(args: list[object]) -> None:
    completed = subprocess.run(
        [str(value) for value in args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(f"{Path(str(args[0])).name} failed")


def private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("PKI directory must not be a symlink")
    if os.name == "nt":
        _run(
            [
                "icacls.exe",
                path,
                "/inheritance:r",
                "/grant:r",
                f"{getpass.getuser()}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
                "*S-1-5-32-544:(OI)(CI)F",
            ]
        )
    else:
        path.chmod(0o700)


def secure_write(path: Path, data: bytes) -> None:
    if path.exists() or path.is_symlink():
        raise ValueError(f"Refusing to replace {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
    path.chmod(0o600)


def private_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Private material must be a regular file")
    if os.name == "nt":
        _run(
            [
                "icacls.exe",
                path,
                "/inheritance:r",
                "/grant:r",
                f"{getpass.getuser()}:F",
                "*S-1-5-18:F",
                "*S-1-5-32-544:F",
            ]
        )
    else:
        path.chmod(0o600)


def _name(common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Inviz"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )


def _key_usage() -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=None,
        decipher_only=None,
    )


def _encrypted_key(key: Any, password: bytes) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password),
    )


def _public_key_bytes(key: Any) -> bytes:
    return key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _certificate_fingerprint(certificate: x509.Certificate) -> str:
    return certificate.fingerprint(hashes.SHA256()).hex()


def _paths(ca_dir: Path) -> dict[str, Path]:
    return {
        "root_key": ca_dir / "root" / "private" / "root-key.pem",
        "root_certificate": ca_dir / "root" / "certs" / "root-cert.pem",
        "intermediate_key": ca_dir / "intermediate" / "private" / "intermediate-key.pem",
        "intermediate_password": ca_dir / "intermediate" / "private" / "intermediate-key.pass",
        "intermediate_certificate": ca_dir / "intermediate" / "certs" / "intermediate-cert.pem",
        "chain": ca_dir / "intermediate" / "certs" / "ca-chain.pem",
        "crl": ca_dir / "intermediate" / "crl" / "intermediate.crl.pem",
        "revocations": ca_dir / "intermediate" / "crl" / "revocations.json",
        "metadata": ca_dir / "public-metadata.json",
    }


def _load_private_key(key_path: Path, password_path: Path) -> Any:
    if key_path.is_symlink() or password_path.is_symlink():
        raise ValueError("Private key inputs must not be symlinks")
    password = password_path.read_bytes().strip()
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=password)
    if not isinstance(key, (ec.EllipticCurvePrivateKey, Ed25519PrivateKey)):
        raise ValueError("Expected an ECDSA P-256 or Ed25519 private key")
    if isinstance(key, ec.EllipticCurvePrivateKey) and not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("Expected an ECDSA P-256 private key")
    return key


def _signature_algorithm(key: Any) -> hashes.HashAlgorithm | None:
    return hashes.SHA256() if isinstance(key, ec.EllipticCurvePrivateKey) else None


def _verify_certificate_signature(issuer: x509.Certificate, certificate: x509.Certificate) -> None:
    public_key = issuer.public_key()
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        public_key.verify(
            certificate.signature,
            certificate.tbs_certificate_bytes,
            ec.ECDSA(certificate.signature_hash_algorithm),
        )
    else:
        public_key.verify(certificate.signature, certificate.tbs_certificate_bytes)


def _build_crl(
    issuer_key: Any,
    issuer_certificate: x509.Certificate,
    revocations: list[dict[str, str]],
    *,
    now: datetime,
) -> x509.CertificateRevocationList:
    builder = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(issuer_certificate.subject)
        .last_update(now - timedelta(minutes=1))
        .next_update(now + timedelta(days=7))
    )
    for item in revocations:
        revoked_at = datetime.fromisoformat(item["revokedAt"])
        revoked = (
            x509.RevokedCertificateBuilder()
            .serial_number(int(item["serialNumber"], 16))
            .revocation_date(revoked_at)
            .add_extension(x509.CRLReason(_REASONS[item["reason"]]), critical=False)
            .build()
        )
        builder = builder.add_revoked_certificate(revoked)
    return builder.sign(issuer_key, algorithm=_signature_algorithm(issuer_key))


def _new_password_file(password_file: Path, ca_dir: Path) -> Path:
    password_file = password_file.resolve()
    if password_file.is_symlink() or password_file.exists():
        raise ValueError("CA passphrase destination must be a new regular path")
    try:
        password_file.relative_to(ca_dir.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("CA passphrase must be stored outside the CA directory")
    password_file.parent.mkdir(parents=True, exist_ok=True)
    if password_file.parent.is_symlink():
        raise ValueError("CA passphrase directory must not be a symlink")
    return password_file


def initialize(
    ca_dir: Path,
    *,
    root_password_file: Path,
    profile: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    if profile == "https":
        raise ValueError("HTTPS uses an offline root: init-root, then init-issuing")
    private_directory(ca_dir)
    paths = _paths(ca_dir)
    if any(path.exists() for path in paths.values()):
        raise ValueError("PKI already exists; rotation requires a separate reviewed directory")
    root_password_file = _new_password_file(root_password_file, ca_dir)

    if profile == "node-mtls":
        root_key = Ed25519PrivateKey.generate()
        intermediate_key = Ed25519PrivateKey.generate()
        root_common_name = NODE_ROOT_COMMON_NAME
        intermediate_common_name = NODE_INTERMEDIATE_COMMON_NAME
        purpose = "node-mtls-only"
        public_key_algorithm = "Ed25519"
    else:
        raise ValueError("Unsupported PKI profile")
    root_name = _name(root_common_name)
    root_certificate = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=ROOT_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(_key_usage(), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()),
            critical=False,
        )
        .sign(root_key, algorithm=_signature_algorithm(root_key))
    )

    intermediate_certificate = (
        x509.CertificateBuilder()
        .subject_name(_name(intermediate_common_name))
        .issuer_name(root_certificate.subject)
        .public_key(intermediate_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=INTERMEDIATE_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(intermediate_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()),
            critical=False,
        )
        .sign(root_key, algorithm=_signature_algorithm(root_key))
    )

    root_password = secrets.token_hex(32).encode("ascii")
    intermediate_password = secrets.token_hex(32).encode("ascii")
    root_pem = root_certificate.public_bytes(serialization.Encoding.PEM)
    intermediate_pem = intermediate_certificate.public_bytes(serialization.Encoding.PEM)
    secure_write(paths["root_key"], _encrypted_key(root_key, root_password))
    secure_write(root_password_file, root_password)
    private_file(root_password_file)
    secure_write(paths["root_certificate"], root_pem)
    secure_write(
        paths["intermediate_key"],
        _encrypted_key(intermediate_key, intermediate_password),
    )
    secure_write(paths["intermediate_password"], intermediate_password)
    secure_write(paths["intermediate_certificate"], intermediate_pem)
    secure_write(paths["chain"], intermediate_pem + root_pem)
    secure_write(paths["revocations"], b"[]\n")
    crl = _build_crl(intermediate_key, intermediate_certificate, [], now=now).public_bytes(
        serialization.Encoding.PEM
    )
    secure_write(paths["crl"], crl)

    metadata = {
        "schemaVersion": "saintvision-intranet-node-mtls-pki:1",
        "createdAt": now.isoformat(),
        "purpose": purpose,
        "publicKeyAlgorithm": public_key_algorithm,
        "root": {
            "commonName": root_common_name,
            "notAfter": root_certificate.not_valid_after_utc.isoformat(),
            "sha256": _certificate_fingerprint(root_certificate),
            "offline": False,
            "operatorIsolated": True,
            "passphraseSeparated": True,
        },
        "intermediate": {
            "commonName": intermediate_common_name,
            "notAfter": intermediate_certificate.not_valid_after_utc.isoformat(),
            "sha256": _certificate_fingerprint(intermediate_certificate),
        },
        "profiles": {
            "controlPlaneHttpsDays": SERVER_VALID_DAYS,
            "pilotNodeMtlsDays": 6,
        },
        "revocation": {
            "crlNextUpdateDays": 7,
            "distributionEnforced": False,
            "emergencyAction": "revoke-node-channel-and-replace-trust-bundle",
        },
    }
    secure_write(
        paths["metadata"],
        (json.dumps(metadata, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )
    return metadata


# ---------------------------------------------------------------------------
# HTTPS hierarchy: offline root, online issuing CA, published CRLs
#
# The two authorities live in separate directories and share one layout, so the
# root directory can sit on removable media that is only mounted for a ceremony.
# Nothing below is reachable from the Node mTLS profile.
# ---------------------------------------------------------------------------


class PkiRefused(ValueError):
    """An operator-facing refusal whose text never contains private material."""


def _authority(directory: Path) -> dict[str, Path]:
    return {
        "key": directory / "private" / "ca-key.pem",
        "certificate": directory / "certs" / "ca-cert.pem",
        "request": directory / "certs" / "ca-request.pem",
        "root_certificate": directory / "certs" / "root-cert.pem",
        "chain": directory / "certs" / "ca-chain.pem",
        "issued": directory / "ledger" / "issued.jsonl",
        "issued_certificates": directory / "ledger" / "issued",
        "checkpoint": directory / "ledger" / "issued.checkpoint.json",
        "revocations": directory / "ledger" / "revocations.json",
        "crl_number": directory / "ledger" / "crl-number",
        "publish": directory / "publish",
        "metadata": directory / "public-metadata.json",
        "lock": directory / ".lock",
    }


@contextmanager
def _exclusive(directory: Path) -> Iterator[None]:
    """Serialise ledger and CRL writers. The OS drops the lock if we crash."""
    with _authority(directory)["lock"].open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise PkiRefused("Another PKI command is using this CA directory") from error
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _replace(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.chmod(0o600)
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            # Windows refuses while a virus scanner or indexer briefly holds the file.
            if os.name != "nt" or attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.2)


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _https_metadata(directory: Path) -> dict[str, Any] | None:
    """Return the metadata of a CA made by this section, or None for any other CA."""
    path = _authority(directory)["metadata"]
    if not path.is_file():
        return None
    metadata = json.loads(path.read_text(encoding="utf-8"))
    return metadata if metadata.get("schemaVersion") == HTTPS_CA_SCHEMA else None


def _require_https_ca(directory: Path, *roles: str) -> dict[str, Any]:
    metadata = _https_metadata(directory)
    if metadata is None:
        raise PkiRefused(
            "This CA has no published CRL address or issuance ledger; "
            "create an offline-root HTTPS CA with init-root and init-issuing"
        )
    if metadata["role"] not in roles:
        raise PkiRefused(f"This command does not apply to the {metadata['role']} CA")
    return metadata


def crl_base_urls(values: Sequence[str]) -> list[str]:
    """Accept exactly two plain-HTTP locations on two different intranet hosts.

    Windows does not fetch a CRL over HTTPS, and one host would make every login
    depend on it. The addresses are frozen into certificates, so they are strict.
    """
    urls, hosts = [], set()
    for value in values:
        parts = urlsplit(value)
        host = parts.hostname or ""
        try:
            port = parts.port
        except ValueError:
            port = None  # The canonical form then differs from the input and is refused.
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        allowed = (
            any(address in network for network in CRL_NETWORKS)
            if address is not None
            else bool(_HOSTNAME.fullmatch(host)) and host.endswith(f".{DNS_CONSTRAINT}")
        )
        canonical = f"http://{host}{f':{port}' if port else ''}{parts.path.rstrip('/')}"
        if (
            not allowed
            or value.rstrip("/") != canonical
            or not re.fullmatch(r"(?:/[A-Za-z0-9._-]+)*", parts.path.rstrip("/"))
        ):
            raise PkiRefused(
                "A CRL address must be a plain http:// URL on an sv.lan or 192.168.45.0/24 host"
            )
        urls.append(canonical)
        hosts.add(host)
    if len(urls) != 2 or len(hosts) != 2:
        raise PkiRefused("Exactly two CRL addresses on two different hosts are required")
    return urls


def _crl_file(role: str) -> str:
    return {"root": ROOT_CRL_FILE, "issuing": ISSUING_CRL_FILE}[role]


def _distribution_point(base_urls: list[str], role: str) -> x509.CRLDistributionPoints:
    # One distribution point, two locations of the same CRL: clients try them in order.
    return x509.CRLDistributionPoints(
        [
            x509.DistributionPoint(
                full_name=[
                    x509.UniformResourceIdentifier(f"{base}/{_crl_file(role)}")
                    for base in base_urls
                ],
                relative_name=None,
                reasons=None,
                crl_issuer=None,
            )
        ]
    )


def _name_constraints() -> x509.NameConstraints:
    return x509.NameConstraints(
        permitted_subtrees=[
            x509.DNSName(DNS_CONSTRAINT),
            x509.IPAddress(ADDRESS_CONSTRAINT),
        ],
        excluded_subtrees=None,
    )


def _new_ca_key(directory: Path, password_file: Path) -> tuple[ec.EllipticCurvePrivateKey, bool]:
    """Create an encrypted CA key; its passphrase goes to a new file elsewhere."""
    password_file = _new_password_file(password_file, directory)
    key = ec.generate_private_key(ec.SECP256R1())
    password = secrets.token_hex(32).encode("ascii")
    secure_write(password_file, password)
    private_file(password_file)
    secure_write(_authority(directory)["key"], _encrypted_key(key, password))
    return key, password_file.stat().st_dev != directory.stat().st_dev


def _ca_key(directory: Path, password_file: Path | None) -> ec.EllipticCurvePrivateKey:
    if password_file is None:
        raise PkiRefused("--password-file is required for this CA")
    paths = _authority(directory)
    try:
        key = _load_private_key(paths["key"], password_file)
    except OSError as error:
        raise PkiRefused("The CA key or its passphrase file cannot be read") from error
    certificate = _certificate(paths["certificate"])
    if _public_key_bytes(key.public_key()) != _public_key_bytes(certificate.public_key()):
        raise PkiRefused("The CA key does not match the CA certificate")
    return key


def _certificate(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def _start_ledger(directory: Path, key: ec.EllipticCurvePrivateKey) -> None:
    paths = _authority(directory)
    paths["issued_certificates"].mkdir(parents=True, exist_ok=True)
    for name, data in (("issued", b""), ("revocations", b"[]\n")):
        if not paths[name].exists():
            secure_write(paths[name], data)
    if not paths["checkpoint"].exists():
        _write_checkpoint(directory, key, paths["issued"].read_bytes())
    if not paths["crl_number"].exists():
        secure_write(paths["crl_number"], b"0\n")


def _write_checkpoint(directory: Path, key: ec.EllipticCurvePrivateKey, ledger: bytes) -> None:
    """Sign the ledger's length and hash, so removed or edited lines are noticed."""
    digest = hashlib.sha256(ledger).hexdigest()
    message = CHECKPOINT_CONTEXT + f"{len(ledger)} {digest}".encode("ascii")
    _replace(
        _authority(directory)["checkpoint"],
        _json_bytes(
            {
                "bytes": len(ledger),
                "sha256": digest,
                "signature": key.sign(message, ec.ECDSA(hashes.SHA256())).hex(),
            }
        ),
    )


def _ledger_entry(certificate: x509.Certificate) -> dict[str, Any]:
    names: list[str] = []
    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(name.value) for name in san]
    except x509.ExtensionNotFound:
        pass
    return {
        "serialNumber": format(certificate.serial_number, "x"),
        "certificateSHA256": _certificate_fingerprint(certificate),
        "subject": certificate.subject.rfc4514_string(),
        "names": names,
        "notBefore": certificate.not_valid_before_utc.isoformat(),
        "notAfter": certificate.not_valid_after_utc.isoformat(),
        "issuedAt": (certificate.not_valid_before_utc + BACKDATE).isoformat(),
    }


def _checkpointed(directory: Path, issuer: x509.Certificate) -> bytes:
    """Return the part of the ledger that the CA has signed for."""
    paths = _authority(directory)
    try:
        ledger = paths["issued"].read_bytes()
        record = json.loads(paths["checkpoint"].read_text(encoding="utf-8"))
        signed = ledger[: record["bytes"]]
        message = CHECKPOINT_CONTEXT + f"{record['bytes']} {record['sha256']}".encode("ascii")
        issuer.public_key().verify(
            bytes.fromhex(record["signature"]), message, ec.ECDSA(hashes.SHA256())
        )
        if len(signed) != record["bytes"] or hashlib.sha256(signed).hexdigest() != record["sha256"]:
            raise ValueError("ledger differs")
    except (OSError, ValueError, KeyError, TypeError, InvalidSignature) as error:
        raise PkiRefused(
            "The issuance ledger is missing, shortened or edited; restore it from a backup"
        ) from error
    return signed


def _issued(
    directory: Path, issuer: x509.Certificate
) -> tuple[bytes, list[x509.Certificate], list[x509.Certificate]]:
    """Return the signed ledger, its certificates, and certificates not in it yet.

    The certificates themselves are the evidence: every value is derived from them and
    every one must carry this CA's signature. The last group is what an interrupted
    issue leaves behind.
    """
    paths = _authority(directory)
    signed = _checkpointed(directory, issuer)
    stored: dict[str, x509.Certificate] = {}
    try:
        for path in sorted(paths["issued_certificates"].glob("*.pem")):
            certificate = _certificate(path)
            _verify_certificate_signature(issuer, certificate)
            if path.stem != format(certificate.serial_number, "x"):
                raise ValueError("file name differs")
            stored[path.stem] = certificate
        listed = []
        for line in signed.decode("utf-8").splitlines():
            entry = json.loads(line)
            certificate = stored.pop(entry["serialNumber"])
            if entry != _ledger_entry(certificate):
                raise ValueError("entry differs")
            listed.append(certificate)
    except (OSError, ValueError, KeyError, TypeError, InvalidSignature) as error:
        raise PkiRefused(
            "The issuance ledger and the stored certificates disagree; restore them from a backup"
        ) from error
    return signed, listed, list(stored.values())


def _record_issue(
    directory: Path,
    certificate: x509.Certificate,
    issuer: x509.Certificate,
    key: ec.EllipticCurvePrivateKey,
) -> None:
    """Record a certificate durably before anything hands it out.

    Order: certificate, ledger, signed checkpoint. Lines after the checkpoint are rebuilt
    from the stored certificates, which also completes an interrupted earlier issue.
    """
    paths = _authority(directory)
    signed, _, pending = _issued(directory, issuer)
    if certificate not in pending:
        secure_write(
            paths["issued_certificates"] / f"{certificate.serial_number:x}.pem",
            certificate.public_bytes(serialization.Encoding.PEM),
        )
        pending.append(certificate)
    ledger = signed + b"".join(
        (json.dumps(_ledger_entry(item), ensure_ascii=False) + "\n").encode("utf-8")
        for item in pending
    )
    _replace(paths["issued"], ledger)
    _write_checkpoint(directory, key, ledger)


def _crl_number(crl: x509.CertificateRevocationList) -> int:
    return crl.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number


def _revocations(directory: Path) -> dict[int, tuple[datetime, x509.ReasonFlags]]:
    """Read the revocation registry in the form a CRL carries it."""
    result: dict[int, tuple[datetime, x509.ReasonFlags]] = {}
    try:
        for item in json.loads(_authority(directory)["revocations"].read_text(encoding="utf-8")):
            serial = int(item["serialNumber"], 16)
            when = datetime.fromisoformat(item["revokedAt"])
            if serial in result or when.tzinfo is None:
                raise ValueError("invalid entry")
            result[serial] = (
                when.astimezone(timezone.utc).replace(microsecond=0),
                _REASONS[item["reason"]],
            )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise PkiRefused(
            "The revocation registry is missing or damaged; use recover-revocations"
        ) from error
    return result


def _crl_entries(
    crl: x509.CertificateRevocationList,
) -> dict[int, tuple[datetime, x509.ReasonFlags]]:
    return {
        item.serial_number: (
            item.revocation_date_utc,
            item.extensions.get_extension_for_class(x509.CRLReason).value.reason,
        )
        for item in crl
    }


def _require_superset(
    entries: dict[int, tuple[datetime, x509.ReasonFlags]], crl: x509.CertificateRevocationList
) -> None:
    if any(entries.get(serial) != value for serial, value in _crl_entries(crl).items()):
        raise PkiRefused(
            "A signed CRL lists a revocation that the registry lacks or changed; "
            "use recover-revocations"
        )


def _local_history(directory: Path, role: str) -> x509.CertificateRevocationList | None:
    """Check registry and counter against the last CRL this CA signed. None: no CRL yet."""
    paths = _authority(directory)
    entries = _revocations(directory)
    try:
        counter = int(paths["crl_number"].read_text(encoding="ascii"))
    except (OSError, ValueError) as error:
        raise PkiRefused("The CRL number is missing or damaged; use recover-revocations") from error
    target = paths["publish"] / _crl_file(role)
    if not target.exists():
        # Only a CA whose creation has not finished may have no CRL.
        if counter or entries or paths["metadata"].exists():
            raise PkiRefused("The last signed CRL is missing; use recover-revocations")
        return None
    crl = _verified_crl(target.read_bytes(), _certificate(paths["certificate"]))
    # The CRL is replaced before the counter, so a crash can leave the counter one behind.
    if _crl_number(crl) - counter not in (0, 1):
        raise PkiRefused("The CRL number and the last signed CRL disagree; use recover-revocations")
    _require_superset(entries, crl)
    return crl


def _signed_copy(raw: bytes, issuer: x509.Certificate, source: str) -> Any:
    try:
        copy = _verified_crl(raw, issuer)
        _crl_number(copy)
    except (ValueError, x509.ExtensionNotFound) as error:
        raise PkiRefused(f"{source} is not a CRL signed by this CA; investigate first") from error
    return copy


def _confirm_record(
    local: x509.CertificateRevocationList, record: LastRecord, now: datetime
) -> None:
    number = _crl_number(local)
    if record.recorded_at.tzinfo is None:
        raise PkiRefused("The time of the record needs a time zone, such as +09:00")
    if not now - RECORD_MAX_AGE <= record.recorded_at <= now + BACKDATE:
        raise PkiRefused(
            "The record is older than two days or from the future; "
            "restore a CRL host and record its newest list first"
        )
    if number < record.crl_number:
        raise PkiRefused(
            "This CA directory is older than the recorded CRL number; use recover-revocations"
        )
    if number > record.crl_number:
        raise PkiRefused(
            f"The recorded CRL number is lower than the last signed CRL ({number}); "
            "find out why before signing"
        )
    if record.crl_sha256.lower() != _crl_result(local)["crlSHA256"]:
        raise PkiRefused(
            "The recorded SHA-256 differs from the last signed CRL; find out why before signing"
        )


def _confirm_history(
    directory: Path, metadata: dict[str, Any], record: LastRecord | None, now: datetime
) -> None:
    """Refuse to sign from a CA directory that is older than what was already published.

    Files inside the directory cannot show that all of it was restored from an old backup.
    Without a record every CRL host must answer with exactly the files held here. With one,
    a host may be down or behind, but one that has something newer or foreign still stops it.
    """
    role = metadata["role"]
    local = _local_history(directory, role)
    assert local is not None  # metadata exists
    paths = _authority(directory)
    number, entries = _crl_number(local), _revocations(directory)
    issuer = _certificate(paths["certificate"])
    if record is not None:
        _confirm_record(local, record, now)
    elif role == "root":
        raise PkiRefused("The offline root cannot read the CRL hosts; use the -manual command")
    differences, answering = [], []
    for base in metadata["crlBaseUrls"] if role == "issuing" else ():
        url = f"{base}/{_crl_file(role)}"
        try:
            raw = _fetch(url)
        except (OSError, HTTPException):
            differences.append(f"{url} does not answer")
            continue
        except ValueError:
            raw = b""  # Too large to be a CRL.
        answering.append(base)
        copy = _signed_copy(raw, issuer, url)
        if _crl_number(copy) > number or (_crl_number(copy) == number and copy != local):
            raise PkiRefused(
                "A published CRL is newer than this CA directory or differs from it; "
                "use recover-revocations with the newest one"
            )
        _require_superset(entries, copy)
        if copy != local:
            differences.append(f"{url} is older than the last signed CRL")
    if record is not None:
        return
    for base in answering:
        for name in (ROOT_CRL_FILE, CRL_BUNDLE_FILE):
            try:
                same = _fetch(f"{base}/{name}") == (paths["publish"] / name).read_bytes()
            except (OSError, HTTPException, ValueError):
                same = False
            if not same:
                differences.append(f"{base}/{name} is missing or differs")
    if differences:
        raise PkiRefused(
            "Both CRL hosts must serve the files last made here; publish them again or restore "
            f"the host: {'; '.join(differences)}"
        )


def _sign_crl(
    directory: Path, role: str, key: ec.EllipticCurvePrivateKey, now: datetime
) -> x509.CertificateRevocationList:
    """Sign the next CRL from a registry that still holds every earlier revocation."""
    paths = _authority(directory)
    issuer = _certificate(paths["certificate"])
    previous = _local_history(directory, role)
    number = (_crl_number(previous) if previous is not None else 0) + 1
    builder = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(issuer.subject)
        .last_update(now - BACKDATE)
        .next_update(now + timedelta(days=CRL_DAYS[role]))
        .add_extension(x509.CRLNumber(number), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False
        )
    )
    for serial, (revoked_at, reason) in _revocations(directory).items():
        builder = builder.add_revoked_certificate(
            x509.RevokedCertificateBuilder()
            .serial_number(serial)
            .revocation_date(revoked_at)
            .add_extension(x509.CRLReason(reason), critical=False)
            .build()
        )
    crl = builder.sign(key, algorithm=hashes.SHA256())
    paths["publish"].mkdir(exist_ok=True)
    _replace(paths["publish"] / _crl_file(role), crl.public_bytes(serialization.Encoding.DER))
    _replace(paths["crl_number"], f"{number}\n".encode("ascii"))
    _write_crl_bundle(directory)
    return crl


def _crl_bundle(directory: Path) -> bytes:
    """PEM copy of every CRL held here, for clients that take a CRL file (curl --crlfile)."""
    publish = _authority(directory)["publish"]
    return b"".join(
        x509.load_der_x509_crl(path.read_bytes()).public_bytes(serialization.Encoding.PEM)
        for path in (publish / name for name in (ISSUING_CRL_FILE, ROOT_CRL_FILE))
        if path.exists()
    )


def _write_crl_bundle(directory: Path) -> None:
    _replace(_authority(directory)["publish"] / CRL_BUNDLE_FILE, _crl_bundle(directory))


def _crl_result(crl: x509.CertificateRevocationList) -> dict[str, Any]:
    return {
        "crlNumber": _crl_number(crl),
        "crlSHA256": hashlib.sha256(crl.public_bytes(serialization.Encoding.DER)).hexdigest(),
        "nextUpdate": crl.next_update_utc.isoformat(),
    }


def _ca_certificate(
    *,
    subject: x509.Name,
    issuer: x509.Name,
    public_key: ec.EllipticCurvePublicKey,
    issuer_key: ec.EllipticCurvePrivateKey,
    path_length: int,
    not_after: datetime,
    base_urls: list[str] | None,
    now: datetime,
) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - BACKDATE)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=True, path_length=path_length), critical=True)
        .add_extension(_key_usage(), critical=True)
        .add_extension(_name_constraints(), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    )
    if base_urls:
        builder = builder.add_extension(_distribution_point(base_urls, "root"), critical=False)
    return builder.sign(issuer_key, algorithm=hashes.SHA256())


def _require_ca(
    role: str, certificate: x509.Certificate, issuer: x509.Certificate, now: datetime
) -> None:
    """Refuse a CA certificate that is not current or not exactly what this tool issues."""
    path_length, days = {"root": (1, ROOT_VALID_DAYS), "issuing": (0, INTERMEDIATE_VALID_DAYS)}[
        role
    ]
    if not certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc:
        raise PkiRefused(f"The {role} CA certificate is expired or not valid yet")
    public_key = certificate.public_key()
    try:
        _verify_certificate_signature(issuer, certificate)
        extensions = certificate.extensions
        valid = (
            certificate.issuer == issuer.subject
            and isinstance(public_key, ec.EllipticCurvePublicKey)
            and isinstance(public_key.curve, ec.SECP256R1)
            and all(
                extensions.get_extension_for_class(kind).critical
                for kind in (x509.BasicConstraints, x509.KeyUsage, x509.NameConstraints)
            )
            and extensions.get_extension_for_class(x509.BasicConstraints).value
            == x509.BasicConstraints(ca=True, path_length=path_length)
            and extensions.get_extension_for_class(x509.KeyUsage).value.public_bytes()
            == _key_usage().public_bytes()
            and extensions.get_extension_for_class(x509.NameConstraints).value
            == _name_constraints()
        )
    except (InvalidSignature, x509.ExtensionNotFound):
        valid = False
    if not valid:
        raise PkiRefused(f"The {role} CA certificate does not have the required profile")
    lifetime = certificate.not_valid_after_utc - certificate.not_valid_before_utc
    if (
        lifetime > timedelta(days=days) + BACKDATE
        or certificate.not_valid_after_utc > issuer.not_valid_after_utc
    ):
        raise PkiRefused(f"The {role} CA certificate is valid for too long")


def initialize_root(
    root_dir: Path,
    *,
    password_file: Path,
    crl_urls: Sequence[str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Offline ceremony, step 1: create the root on media that will be disconnected."""
    now = now or datetime.now(timezone.utc)
    base_urls = crl_base_urls(crl_urls)
    if root_dir.exists() and any(root_dir.iterdir()):
        raise PkiRefused("The root CA directory must be new or empty")
    private_directory(root_dir)
    paths = _authority(root_dir)
    key, separate_volume = _new_ca_key(root_dir, password_file)
    name = _name(ROOT_COMMON_NAME)
    certificate = _ca_certificate(
        subject=name,
        issuer=name,
        public_key=key.public_key(),
        issuer_key=key,
        path_length=1,
        not_after=now + timedelta(days=ROOT_VALID_DAYS),
        base_urls=None,  # A trust anchor is not revoked through its own CRL.
        now=now,
    )
    secure_write(paths["certificate"], certificate.public_bytes(serialization.Encoding.PEM))
    _start_ledger(root_dir, key)
    crl = _sign_crl(root_dir, "root", key, now)
    metadata = {
        "schemaVersion": HTTPS_CA_SCHEMA,
        "role": "root",
        "createdAt": now.isoformat(),
        "commonName": ROOT_COMMON_NAME,
        "certificateSHA256": _certificate_fingerprint(certificate),
        "notAfter": certificate.not_valid_after_utc.isoformat(),
        "crlBaseUrls": base_urls,
        # Measured, not declared. Disconnecting the media is an operator action.
        "passphraseOnSeparateVolume": separate_volume,
    }
    secure_write(paths["metadata"], _json_bytes(metadata))
    return {**metadata, **_crl_result(crl)}


def initialize_issuing(ca_dir: Path, *, password_file: Path) -> dict[str, Any]:
    """Step 2, on the online host: create the issuing key and a public request."""
    if ca_dir.exists() and any(ca_dir.iterdir()):
        raise PkiRefused("The issuing CA directory must be new or empty")
    private_directory(ca_dir)
    key, separate_volume = _new_ca_key(ca_dir, password_file)
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(_name(INTERMEDIATE_COMMON_NAME))
        .sign(key, hashes.SHA256())
    )
    path = _authority(ca_dir)["request"]
    secure_write(path, request.public_bytes(serialization.Encoding.PEM))
    return {
        "schemaVersion": "saintvision-intranet-https-issuing-request:1",
        "request": str(path),
        "requestSHA256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "passphraseOnSeparateVolume": separate_volume,
    }


def sign_issuing(
    root_dir: Path,
    request_path: Path,
    output: Path,
    *,
    request_sha256: str,
    password_file: Path,
    record: LastRecord,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Step 3, offline: sign the request whose hash was carried separately.

    One key gets one certificate: repeating the command returns the recorded one.
    """
    now = now or datetime.now(timezone.utc)
    metadata = _require_https_ca(root_dir, "root")
    raw = request_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != request_sha256.lower():
        raise PkiRefused("The request does not match the expected SHA-256")
    request = x509.load_pem_x509_csr(raw)
    public_key = request.public_key()
    if (
        not request.is_signature_valid
        or request.subject != _name(INTERMEDIATE_COMMON_NAME)
        or len(request.extensions)
        or not isinstance(public_key, ec.EllipticCurvePublicKey)
        or not isinstance(public_key.curve, ec.SECP256R1)
    ):
        raise PkiRefused("Expected a signed P-256 request for the issuing CA without extensions")
    if output.exists():
        raise PkiRefused("The transfer directory must be new")
    paths = _authority(root_dir)
    with _exclusive(root_dir):
        key = _ca_key(root_dir, password_file)
        root = _certificate(paths["certificate"])
        _require_ca("root", root, root, now)
        _confirm_history(root_dir, metadata, record, now)
        _, listed, pending = _issued(root_dir, root)
        wanted = _public_key_bytes(public_key)
        recorded = [
            item for item in (*listed, *pending) if _public_key_bytes(item.public_key()) == wanted
        ]
        if recorded:
            certificate = recorded[0]
            if certificate.serial_number in _revocations(root_dir):
                raise PkiRefused("This issuing key was revoked; create a new one")
        else:
            certificate = _ca_certificate(
                subject=request.subject,
                issuer=root.subject,
                public_key=public_key,
                issuer_key=key,
                path_length=0,
                not_after=min(
                    now + timedelta(days=INTERMEDIATE_VALID_DAYS), root.not_valid_after_utc
                ),
                base_urls=metadata["crlBaseUrls"],
                now=now,
            )
        _require_ca("issuing", certificate, root, now)
        if certificate not in listed:
            _record_issue(root_dir, certificate, root, key)
        if recorded:
            crl = _verified_crl((paths["publish"] / ROOT_CRL_FILE).read_bytes(), root)
        else:
            crl = _sign_crl(root_dir, "root", key, now)
    # Public files only: this directory crosses from the offline to the online host.
    output.mkdir(parents=True)
    (output / "issuing-cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (output / "root-cert.pem").write_bytes(root.public_bytes(serialization.Encoding.PEM))
    (output / ROOT_CRL_FILE).write_bytes(crl.public_bytes(serialization.Encoding.DER))
    return {
        "schemaVersion": "saintvision-intranet-https-issuing-certificate:1",
        "certificateSHA256": _certificate_fingerprint(certificate),
        "rootSHA256": _certificate_fingerprint(root),
        "notAfter": certificate.not_valid_after_utc.isoformat(),
        "alreadyIssued": bool(recorded),
        **_crl_result(crl),
    }


def _verified_crl(raw: bytes, issuer: x509.Certificate) -> x509.CertificateRevocationList:
    crl = x509.load_der_x509_crl(raw)
    if crl.issuer != issuer.subject or not crl.is_signature_valid(issuer.public_key()):
        raise PkiRefused("The CRL was not signed by the expected CA")
    return crl


def install_issuing(
    ca_dir: Path,
    transfer: Path,
    *,
    root_sha256: str,
    password_file: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Step 4, online: accept the signed certificate and publish the first CRLs."""
    now = now or datetime.now(timezone.utc)
    paths = _authority(ca_dir)
    if paths["metadata"].exists() or not paths["request"].is_file():
        raise PkiRefused("Expected an issuing CA directory that is waiting for its certificate")
    root = _certificate(transfer / "root-cert.pem")
    certificate = _certificate(transfer / "issuing-cert.pem")
    if _certificate_fingerprint(root) != root_sha256.lower():
        raise PkiRefused("The root certificate does not match the expected SHA-256")
    _require_ca("root", root, root, now)
    _require_ca("issuing", certificate, root, now)
    request = x509.load_pem_x509_csr(paths["request"].read_bytes())
    extensions = certificate.extensions
    points = extensions.get_extension_for_class(x509.CRLDistributionPoints).value
    suffix = f"/{ROOT_CRL_FILE}"
    base_urls = crl_base_urls([name.value.removesuffix(suffix) for name in points[0].full_name])
    if (
        certificate.subject != request.subject
        or _public_key_bytes(certificate.public_key()) != _public_key_bytes(request.public_key())
        or points != _distribution_point(base_urls, "root")
    ):
        raise PkiRefused("The signed certificate does not match this issuing CA")
    raw_crl = (transfer / ROOT_CRL_FILE).read_bytes()
    root_crl = _verified_crl(raw_crl, root)
    if root_crl.next_update_utc <= now:
        raise PkiRefused("The root CRL has expired")
    if certificate.serial_number in _crl_entries(root_crl):
        raise PkiRefused("The root CRL lists this issuing CA as revoked")
    with _exclusive(ca_dir):
        root_pem = root.public_bytes(serialization.Encoding.PEM)
        certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
        # Replaceable until metadata exists, so an interrupted install can be repeated.
        _replace(paths["certificate"], certificate_pem)
        key = _ca_key(ca_dir, password_file)
        _replace(paths["root_certificate"], root_pem)
        _replace(paths["chain"], certificate_pem + root_pem)
        _start_ledger(ca_dir, key)
        paths["publish"].mkdir(exist_ok=True)
        _replace(paths["publish"] / ROOT_CRL_FILE, raw_crl)
        crl = _sign_crl(ca_dir, "issuing", key, now)
        metadata = {
            "schemaVersion": HTTPS_CA_SCHEMA,
            "role": "issuing",
            "createdAt": now.isoformat(),
            "commonName": INTERMEDIATE_COMMON_NAME,
            "certificateSHA256": _certificate_fingerprint(certificate),
            "notAfter": certificate.not_valid_after_utc.isoformat(),
            "rootSHA256": _certificate_fingerprint(root),
            "crlBaseUrls": base_urls,
        }
        secure_write(paths["metadata"], _json_bytes(metadata))
    return {**metadata, **_crl_result(crl)}


def install_root_crl(
    ca_dir: Path, crl_path: Path, *, now: datetime | None = None
) -> dict[str, Any]:
    """Publish a root CRL that was refreshed offline. Never moves backwards or drops an entry."""
    now = now or datetime.now(timezone.utc)
    _require_https_ca(ca_dir, "issuing")
    paths = _authority(ca_dir)
    raw = crl_path.read_bytes()
    root = _certificate(paths["root_certificate"])
    crl = _verified_crl(raw, root)
    target = paths["publish"] / ROOT_CRL_FILE
    with _exclusive(ca_dir):
        current = _verified_crl(target.read_bytes(), root)
        if crl.next_update_utc <= now or (
            crl != current and _crl_number(crl) <= _crl_number(current)
        ):
            raise PkiRefused("The root CRL is expired or not newer than the installed one")
        _require_superset(_crl_entries(crl), current)
        _replace(target, raw)
        _write_crl_bundle(ca_dir)
    return {"schemaVersion": "saintvision-intranet-root-crl-install:1", **_crl_result(crl)}


def recover_revocations(ca_dir: Path, crl_path: Path) -> dict[str, Any]:
    """Merge the newest signed CRL into a lost or rolled-back registry. Only ever adds."""
    metadata = _require_https_ca(ca_dir, "root", "issuing")
    paths = _authority(ca_dir)
    issuer = _certificate(paths["certificate"])
    crl = _verified_crl(crl_path.read_bytes(), issuer)
    target = paths["publish"] / _crl_file(metadata["role"])
    with _exclusive(ca_dir):
        try:
            local = _verified_crl(target.read_bytes(), issuer)
        except (OSError, ValueError):
            local = None  # Missing or damaged: this is the repair.
        if local is not None:
            if _crl_number(crl) < _crl_number(local) or (
                _crl_number(crl) == _crl_number(local) and crl != local
            ):
                raise PkiRefused("Use the newest CRL signed by this CA")
            _require_superset(_crl_entries(crl), local)
        try:
            entries = _revocations(ca_dir)
        except PkiRefused:
            entries = {}  # Unreadable: the signed CRL is the record.
            if paths["revocations"].exists():
                kept = paths["revocations"].with_name(f"revocations.damaged-{secrets.token_hex(4)}")
                os.replace(paths["revocations"], kept)
        before = len(entries)
        entries.update(_crl_entries(crl))
        names = {flag: name for name, flag in _REASONS.items()}
        registry = [
            {
                "serialNumber": format(serial, "x"),
                "reason": names[reason],
                "revokedAt": revoked_at.isoformat(),
            }
            for serial, (revoked_at, reason) in entries.items()
        ]
        _replace(paths["revocations"], _json_bytes(registry))
        paths["publish"].mkdir(exist_ok=True)
        _replace(target, crl.public_bytes(serialization.Encoding.DER))
        _replace(paths["crl_number"], f"{_crl_number(crl)}\n".encode("ascii"))
        _write_crl_bundle(ca_dir)
    return {
        "schemaVersion": "saintvision-intranet-revocation-recovery:1",
        "revocationCount": len(entries),
        "recovered": len(entries) - before,
        **_crl_result(crl),
    }


def _refresh_https_crl(
    ca_dir: Path,
    *,
    password_file: Path | None,
    record: LastRecord | None,
    now: datetime,
) -> dict[str, Any]:
    metadata = _require_https_ca(ca_dir, "root", "issuing")
    with _exclusive(ca_dir):
        key = _ca_key(ca_dir, password_file)
        _confirm_history(ca_dir, metadata, record, now)
        crl = _sign_crl(ca_dir, metadata["role"], key, now)
    return {
        "schemaVersion": "saintvision-intranet-crl-refresh:2",
        "role": metadata["role"],
        "revocationCount": len(crl),
        **_crl_result(crl),
    }


def _revoke_https(
    ca_dir: Path,
    certificate_path: Path,
    *,
    reason: str,
    password_file: Path | None,
    record: LastRecord | None,
    now: datetime,
) -> dict[str, Any]:
    metadata = _require_https_ca(ca_dir, "root", "issuing")
    if reason not in _REASONS:
        raise PkiRefused("Unsupported revocation reason")
    paths = _authority(ca_dir)
    certificate = _certificate(certificate_path)
    issuer = _certificate(paths["certificate"])
    if certificate.issuer != issuer.subject or certificate == issuer:
        raise PkiRefused("Certificate was not issued by this CA")
    try:
        _verify_certificate_signature(issuer, certificate)
    except InvalidSignature as error:
        raise PkiRefused("Certificate was not issued by this CA") from error
    serial = format(certificate.serial_number, "x")
    with _exclusive(ca_dir):
        key = _ca_key(ca_dir, password_file)
        _confirm_history(ca_dir, metadata, record, now)
        entries = json.loads(paths["revocations"].read_text(encoding="utf-8"))
        existing = [item for item in entries if item["serialNumber"] == serial]
        if existing and existing[0]["reason"] != reason:
            raise PkiRefused("Certificate is already revoked for another reason")
        if not existing:
            entries.append(
                {
                    "serialNumber": serial,
                    "certificateSHA256": _certificate_fingerprint(certificate),
                    "reason": reason,
                    "revokedAt": now.isoformat(),
                }
            )
            _replace(paths["revocations"], _json_bytes(entries))
        crl = _sign_crl(ca_dir, metadata["role"], key, now)
        try:
            listed = certificate in _issued(ca_dir, issuer)[1]
        except PkiRefused:
            listed = False  # A damaged ledger must not hold up a revocation.
    return {
        "schemaVersion": "saintvision-intranet-revocation:2",
        "revokedCertificateSHA256": _certificate_fingerprint(certificate),
        "reason": reason,
        "revocationCount": len(entries),
        # False: the ledger is damaged or the CA signed something it does not know. Investigate.
        "inIssuanceLedger": listed,
        **_crl_result(crl),
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _fetch(url: str) -> bytes:
    # The CRL hosts are on the LAN; a configured web proxy must not answer for them.
    with build_opener(ProxyHandler({}), _NoRedirect()).open(url, timeout=5) as response:
        body = response.read(MAX_CRL_BYTES + 1)
    if len(body) > MAX_CRL_BYTES:
        raise ValueError("CRL is too large")
    return body


def check_expiry(
    ca_dir: Path,
    *,
    crl_warn_days: float = 3,
    root_crl_warn_days: float = 30,
    certificate_warn_days: float = 30,
    ca_warn_days: float = 180,
    published: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Report what expires soon. Reads public files only, never a CA key."""
    now = now or datetime.now(timezone.utc)
    metadata = _require_https_ca(ca_dir, "root", "issuing")
    paths = _authority(ca_dir)
    items: list[dict[str, Any]] = []

    def add(name: str, expires: datetime, warn_days: float) -> None:
        state = (
            "expired"
            if expires <= now
            else "warning" if expires - now <= timedelta(days=warn_days) else "ok"
        )
        items.append({"item": name, "state": state, "expiresAt": expires.isoformat()})

    authority = _certificate(paths["certificate"])
    add(f"{metadata['role']} CA certificate", authority.not_valid_after_utc, ca_warn_days)
    issuers = {metadata["role"]: authority}
    if metadata["role"] == "issuing":
        issuers["root"] = _certificate(paths["root_certificate"])
        add("root CA certificate", issuers["root"].not_valid_after_utc, ca_warn_days)
    warn = {"issuing": crl_warn_days, "root": root_crl_warn_days}
    # Per CRL: number and hash to write on the S01 card, only as seen on a CRL host.
    seen: dict[str, dict[str, Any] | None] = {}
    for role, issuer in issuers.items():
        local = _verified_crl((paths["publish"] / _crl_file(role)).read_bytes(), issuer)
        add(f"{role} CRL", local.next_update_utc, warn[role])
        first = len(items)
        for base in metadata["crlBaseUrls"] if published else ():
            url = f"{base}/{_crl_file(role)}"
            try:
                remote = _verified_crl(_fetch(url), issuer)
                number = _crl_number(remote)
            except (OSError, HTTPException):
                items.append({"item": url, "state": "unreachable"})
            except (ValueError, x509.ExtensionNotFound):
                items.append({"item": url, "state": "invalid"})
            else:
                add(url, remote.next_update_utc, warn[role])
                if number > _crl_number(local):
                    items[-1]["state"] = "rolled-back"  # This directory, not the published copy.
                elif remote != local and items[-1]["state"] != "expired":
                    items[-1]["state"] = "outdated"
                else:
                    seen[role] = {"recordedAt": now.isoformat(), **_crl_result(local)}
        if any(item["state"] in ("rolled-back", "invalid") for item in items[first:]):
            seen.pop(role, None)

    if metadata["role"] == "issuing":
        signed_at = _verified_crl(
            (paths["publish"] / ISSUING_CRL_FILE).read_bytes(), authority
        ).last_update_utc
        item = {
            "item": "daily CRL refresh",
            "state": "ok" if now - signed_at <= REFRESH_OVERDUE else "overdue",
        }
        try:
            status = json.loads((ca_dir / REFRESH_STATUS_FILE).read_text(encoding="utf-8"))
            if status["ok"] is not True:
                item.update(state="failed", detail=str(status["reason"]))
        except FileNotFoundError:
            pass  # No daily run yet; the age above covers a schedule that never starts.
        except (OSError, ValueError, KeyError, TypeError):
            item["state"] = "invalid"
        items.append(item)

    try:
        expected = _crl_bundle(ca_dir)
        state = (
            "ok" if (paths["publish"] / CRL_BUNDLE_FILE).read_bytes() == expected else "outdated"
        )
    except OSError:
        expected, state = None, "invalid"
    items.append({"item": "CRL bundle", "state": state})
    for base in metadata["crlBaseUrls"] if published else ():
        url = f"{base}/{CRL_BUNDLE_FILE}"
        try:
            state = "ok" if _fetch(url) == expected else "outdated"
        except (OSError, HTTPException):
            state = "unreachable"
        except ValueError:
            state = "invalid"
        items.append({"item": url, "state": state})

    revoked: dict[int, Any] = {}
    try:
        revoked = _revocations(ca_dir)
        history = _local_history(ca_dir, metadata["role"])
        assert history is not None
        # More entries than the CRL: a revocation was recorded but never signed.
        state = "ok" if len(revoked) == len(history) else "outdated"
        items.append({"item": "revocation registry", "state": state})
    except PkiRefused as error:
        items.append({"item": "revocation registry", "state": "invalid", "detail": str(error)})
    listed: list[x509.Certificate] = []
    try:
        signed, listed, pending = _issued(ca_dir, authority)
        # "unfinished": signed, but the command stopped before handing the certificate out.
        whole = not pending and paths["issued"].stat().st_size == len(signed)
        state = "ok" if whole else "unfinished"
        items.append({"item": "issuance ledger", "state": state})
    except PkiRefused as error:
        items.append({"item": "issuance ledger", "state": "invalid", "detail": str(error)})
    # A renewed certificate replaces its predecessor, so only the newest one matters.
    newest: dict[tuple[str, ...], tuple[str, datetime]] = {}
    for certificate in listed:
        if certificate.serial_number not in revoked:
            entry = _ledger_entry(certificate)
            newest[(entry["subject"], *entry["names"])] = (
                f"{entry['subject']} {entry['serialNumber'][:12]}",
                certificate.not_valid_after_utc,
            )
    issued_warn = ca_warn_days if metadata["role"] == "root" else certificate_warn_days
    for label, expires in newest.values():
        add(label, expires, issued_warn)
    return {
        "schemaVersion": "saintvision-intranet-expiry-check:1",
        "checkedAt": now.isoformat(),
        "publishedChecked": published,
        "attention": any(item["state"] != "ok" for item in items),
        "lastPublished": {role: seen.get(role) for role in issuers} if published else None,
        "items": items,
    }


def issue_server(
    ca_dir: Path,
    output: Path,
    *,
    hostname: str,
    address: str,
    password_file: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    hostname = hostname.strip().lower()
    if not _HOSTNAME.fullmatch(hostname) or not hostname.endswith(".sv.lan"):
        raise ValueError("Server hostname must be a canonical .sv.lan DNS name")
    ip = ipaddress.ip_address(address)
    if ip not in ADDRESS_CONSTRAINT:
        raise ValueError(f"Server address must be inside {ADDRESS_CONSTRAINT}")
    metadata = _require_https_ca(ca_dir, "issuing")
    if output.exists() and any(output.iterdir()):
        raise PkiRefused("The certificate output directory must be new or empty")
    intermediate_key = _ca_key(ca_dir, password_file)
    paths = _authority(ca_dir)
    intermediate = _certificate(paths["certificate"])
    root = _certificate(paths["root_certificate"])
    _require_ca("root", root, root, now)
    _require_ca("issuing", intermediate, root, now)
    root_pem = paths["root_certificate"].read_bytes()
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(_name(hostname))
        .issuer_name(intermediate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(
            min(
                now + timedelta(days=SERVER_VALID_DAYS),
                intermediate.not_valid_after_utc,
            )
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=None,
                decipher_only=None,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname), x509.IPAddress(ip)]),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(intermediate_key.public_key()),
            critical=False,
        )
        .add_extension(
            _distribution_point(metadata["crlBaseUrls"], "issuing"),
            critical=False,
        )
        .sign(intermediate_key, algorithm=hashes.SHA256())
    )
    with _exclusive(ca_dir):
        _record_issue(ca_dir, certificate, intermediate, intermediate_key)
    private_directory(output)
    certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
    intermediate_pem = intermediate.public_bytes(serialization.Encoding.PEM)
    secure_write(
        output / "server-key.pem",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    secure_write(output / "server-cert.pem", certificate_pem)
    secure_write(output / "server-chain.pem", certificate_pem + intermediate_pem)
    secure_write(output / "trust-chain.pem", intermediate_pem + root_pem)
    return {
        "schemaVersion": "saintvision-intranet-https-server-certificate:3",
        "hostname": hostname,
        "address": str(ip),
        "notAfter": certificate.not_valid_after_utc.isoformat(),
        "certificateSHA256": _certificate_fingerprint(certificate),
        "serialNumber": format(certificate.serial_number, "x"),
        "privateKeyExported": False,
        "publicKeyAlgorithm": "ECDSA-P256",
    }


def _refresh_crl(ca_dir: Path, *, now: datetime) -> tuple[x509.CertificateRevocationList, int]:
    paths = _paths(ca_dir)
    entries = json.loads(paths["revocations"].read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("Revocation registry is invalid")
    issuer = x509.load_pem_x509_certificate(paths["intermediate_certificate"].read_bytes())
    issuer_key = _load_private_key(paths["intermediate_key"], paths["intermediate_password"])
    crl = _build_crl(issuer_key, issuer, entries, now=now)
    crl_temp = paths["crl"].with_suffix(".tmp")
    crl_temp.write_bytes(crl.public_bytes(serialization.Encoding.PEM))
    crl_temp.chmod(0o600)
    os.replace(crl_temp, paths["crl"])
    return crl, len(entries)


def _write_refresh_status(directory: Path, now: datetime, *, ok: bool, reason: str | None) -> None:
    """Leave the alert that check-expiry and the S01 card show until a daily run succeeds."""
    try:
        _replace(
            directory / REFRESH_STATUS_FILE,
            _json_bytes(
                {
                    "schemaVersion": "saintvision-intranet-crl-refresh-status:1",
                    "ok": ok,
                    "checkedAt": now.isoformat(),
                    "reason": reason,
                }
            ),
        )
    except OSError:
        print("The CRL refresh status could not be written", file=os.sys.stderr)


def refresh_crl(
    ca_dir: Path,
    *,
    password_file: Path | None = None,
    record: LastRecord | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sign the next CRL. Without a record this is the unattended run, which leaves its result."""
    now = now or datetime.now(timezone.utc)
    if _https_metadata(ca_dir) is not None:
        try:
            result = _refresh_https_crl(ca_dir, password_file=password_file, record=record, now=now)
        except Exception as error:
            if record is None:
                reason = str(error) if isinstance(error, PkiRefused) else type(error).__name__
                _write_refresh_status(ca_dir, now, ok=False, reason=reason)
            raise
        if record is None:
            _write_refresh_status(ca_dir, now, ok=True, reason=None)
        return result
    if record is not None:
        raise PkiRefused("The -manual commands apply only to an offline-root HTTPS CA")
    crl, count = _refresh_crl(ca_dir, now=now)
    return {
        "schemaVersion": "saintvision-intranet-crl-refresh:1",
        "revocationCount": count,
        "crlSHA256": hashlib.sha256(crl.public_bytes(serialization.Encoding.DER)).hexdigest(),
        "nextUpdate": crl.next_update_utc.isoformat(),
        "distributionEnforced": False,
    }


def revoke(
    ca_dir: Path,
    certificate_path: Path,
    *,
    reason: str,
    password_file: Path | None = None,
    record: LastRecord | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    if _https_metadata(ca_dir) is not None:
        return _revoke_https(
            ca_dir,
            certificate_path,
            reason=reason,
            password_file=password_file,
            record=record,
            now=now,
        )
    if record is not None:
        raise PkiRefused("The -manual commands apply only to an offline-root HTTPS CA")
    if reason not in _REASONS:
        raise ValueError("Unsupported revocation reason")
    paths = _paths(ca_dir)
    certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
    issuer = x509.load_pem_x509_certificate(paths["intermediate_certificate"].read_bytes())
    if certificate.issuer != issuer.subject:
        raise ValueError("Certificate was not issued by this intermediate")
    _verify_certificate_signature(issuer, certificate)
    serial = format(certificate.serial_number, "x")
    entries = json.loads(paths["revocations"].read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("Revocation registry is invalid")
    existing = [item for item in entries if item.get("serialNumber") == serial]
    if existing:
        if existing[0].get("reason") != reason:
            raise ValueError("Certificate is already revoked for another reason")
    else:
        entries.append(
            {
                "serialNumber": serial,
                "certificateSHA256": _certificate_fingerprint(certificate),
                "reason": reason,
                "revokedAt": now.isoformat(),
            }
        )
    entries.sort(key=lambda item: item["serialNumber"])
    registry_temp = paths["revocations"].with_suffix(".tmp")
    registry_temp.write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    registry_temp.chmod(0o600)
    os.replace(registry_temp, paths["revocations"])
    crl, _ = _refresh_crl(ca_dir, now=now)
    return {
        "schemaVersion": "saintvision-intranet-revocation:1",
        "revokedCertificateSHA256": _certificate_fingerprint(certificate),
        "reason": reason,
        "revocationCount": len(entries),
        "crlSHA256": hashlib.sha256(crl.public_bytes(serialization.Encoding.DER)).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ca-dir", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    node_initialization = commands.add_parser("init-node-mtls")
    node_initialization.add_argument("--root-password-file", type=Path, required=True)
    root = commands.add_parser("init-root", help="offline: create the HTTPS root")
    root.add_argument("--password-file", type=Path, required=True)
    root.add_argument("--crl-url", action="append", required=True, help="give twice")
    issuing = commands.add_parser("init-issuing", help="online: create the issuing key")
    issuing.add_argument("--password-file", type=Path, required=True)
    signing = commands.add_parser("sign-issuing", help="offline: sign the issuing request")
    signing.add_argument("--request", type=Path, required=True)
    signing.add_argument("--request-sha256", required=True)
    signing.add_argument("--output", type=Path, required=True)
    signing.add_argument("--password-file", type=Path, required=True)
    installation = commands.add_parser("install-issuing", help="online: accept the certificate")
    installation.add_argument("--transfer", type=Path, required=True)
    installation.add_argument("--root-sha256", required=True)
    installation.add_argument("--password-file", type=Path, required=True)
    root_crl = commands.add_parser("install-root-crl", help="online: publish a new root CRL")
    root_crl.add_argument("--crl", type=Path, required=True)
    recovery = commands.add_parser(
        "recover-revocations", help="rebuild a lost or old revocation registry from a signed CRL"
    )
    recovery.add_argument("--crl", type=Path, required=True)
    issue = commands.add_parser("issue-server")
    issue.add_argument("--hostname", required=True)
    issue.add_argument("--address", required=True)
    issue.add_argument("--output", type=Path, required=True)
    issue.add_argument("--password-file", type=Path, required=True)
    revocations = (
        commands.add_parser("revoke", help="only while both CRL hosts serve the last lists"),
        commands.add_parser("revoke-manual", help="with the owner's approval and the record"),
    )
    for command in revocations:
        command.add_argument("--certificate", type=Path, required=True)
        command.add_argument("--reason", choices=sorted(_REASONS), required=True)
    refreshes = (
        commands.add_parser("refresh-crl", help="daily and unattended; refuses any difference"),
        commands.add_parser("refresh-crl-manual", help="with the owner's approval and the record"),
    )
    for command in (*revocations, *refreshes):
        command.add_argument("--password-file", type=Path, help="HTTPS CA only")
    for command in (signing, revocations[1], refreshes[1]):
        # From the S01 card or the paper record, never read from the CA directory itself.
        command.add_argument("--last-crl-number", type=int, required=True)
        command.add_argument("--last-crl-sha256", required=True)
        command.add_argument(
            "--recorded-at",
            type=datetime.fromisoformat,
            required=True,
            help="when that number was recorded, with time zone; at most two days ago",
        )
    expiry = commands.add_parser("check-expiry", help="exit 3 when something needs attention")
    expiry.add_argument("--crl-warn-days", type=float, default=3)
    expiry.add_argument("--root-crl-warn-days", type=float, default=30)
    expiry.add_argument("--certificate-warn-days", type=float, default=30)
    expiry.add_argument("--published", action="store_true", help="also fetch both CRL addresses")
    args = parser.parse_args()
    ca_dir = args.ca_dir.resolve()
    password_file = getattr(args, "password_file", None)
    if password_file is not None:
        password_file = password_file.resolve()
    record = None
    if hasattr(args, "last_crl_number"):
        record = LastRecord(args.last_crl_number, args.last_crl_sha256, args.recorded_at)
    try:
        if args.command == "init-node-mtls":
            result = initialize(
                ca_dir,
                root_password_file=args.root_password_file.resolve(),
                profile="node-mtls",
            )
        elif args.command == "init-root":
            result = initialize_root(ca_dir, password_file=password_file, crl_urls=args.crl_url)
        elif args.command == "init-issuing":
            result = initialize_issuing(ca_dir, password_file=password_file)
        elif args.command == "sign-issuing":
            result = sign_issuing(
                ca_dir,
                args.request.resolve(),
                args.output.resolve(),
                request_sha256=args.request_sha256,
                password_file=password_file,
                record=record,
            )
        elif args.command == "install-issuing":
            result = install_issuing(
                ca_dir,
                args.transfer.resolve(),
                root_sha256=args.root_sha256,
                password_file=password_file,
            )
        elif args.command == "install-root-crl":
            result = install_root_crl(ca_dir, args.crl.resolve())
        elif args.command == "recover-revocations":
            result = recover_revocations(ca_dir, args.crl.resolve())
        elif args.command == "issue-server":
            result = issue_server(
                ca_dir,
                args.output.resolve(),
                hostname=args.hostname,
                address=args.address,
                password_file=password_file,
            )
        elif args.command in ("revoke", "revoke-manual"):
            result = revoke(
                ca_dir,
                args.certificate.resolve(),
                reason=args.reason,
                password_file=password_file,
                record=record,
            )
            if result.get("inIssuanceLedger") is False:
                print(json.dumps(result, ensure_ascii=False))
                return 3  # Revoked, but someone must look into it.
        elif args.command == "check-expiry":
            result = check_expiry(
                ca_dir,
                crl_warn_days=args.crl_warn_days,
                root_crl_warn_days=args.root_crl_warn_days,
                certificate_warn_days=args.certificate_warn_days,
                published=args.published,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 3 if result["attention"] else 0
        else:
            result = refresh_crl(ca_dir, password_file=password_file, record=record)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except PkiRefused as error:
        print(f"Intranet PKI {args.command} refused: {error}", file=os.sys.stderr)
        return 1
    except Exception as error:
        print(
            f"Intranet PKI {args.command} failed ({type(error).__name__}); "
            "no private material printed.",
            file=os.sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
