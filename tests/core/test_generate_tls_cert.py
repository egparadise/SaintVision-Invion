"""The certificate that tools/deploy_intranet.ps1 generates, checked as clients receive it.

It is self-signed and is its own trust anchor. The extension test fails without the key
identifiers and key usage. The handshake alone does not: OpenSSL accepts such an anchor even
in strict mode, while it refuses the same omission in a chain with an issuer.
"""

from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading

from cryptography import x509
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    directory = tmp_path_factory.mktemp("tls")
    subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools/generate_tls_cert.py"),
                    "--output-dir", str(directory)], check=True, capture_output=True, timeout=60)
    return directory / "saintvision.crt", directory / "saintvision.key"


def test_certificate_carries_the_extensions_of_the_other_issuers(pair):
    certificate = x509.load_pem_x509_certificate(pair[0].read_bytes())
    extensions = certificate.extensions
    subject = extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    authority = extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    usage = extensions.get_extension_for_class(x509.KeyUsage)
    assert subject.value == x509.SubjectKeyIdentifier.from_public_key(certificate.public_key())
    assert authority.value.key_identifier == subject.value.digest
    assert not subject.critical and not authority.critical and usage.critical
    # One certificate is both the TLS server and its own issuer.
    assert usage.value.digital_signature and usage.value.key_cert_sign
    assert extensions.get_extension_for_class(x509.BasicConstraints).value.ca


def handshake(pair, hostname):
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(*map(str, pair))
    client = ssl.create_default_context(cafile=str(pair[0]))
    client.verify_flags |= ssl.VERIFY_X509_STRICT  # The default from Python 3.13.
    assert client.check_hostname and client.verify_mode == ssl.CERT_REQUIRED
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def serve():
            connection, _ = listener.accept()
            with connection:
                try:
                    server.wrap_socket(connection, server_side=True).close()
                except OSError:
                    pass  # The client reports the refusal.

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with socket.create_connection(listener.getsockname(), timeout=10) as raw:
                with client.wrap_socket(raw, server_hostname=hostname) as stream:
                    return stream.version()
        finally:
            thread.join(10)


@pytest.mark.parametrize("hostname", ["saintvision.internal", "pc.node.saintvision.internal", "127.0.0.1"])
def test_strict_client_accepts_the_generated_certificate(pair, hostname):
    assert handshake(pair, hostname) == "TLSv1.3"


def test_strict_client_still_refuses_another_host(pair):
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(pair, "other.invalid")
