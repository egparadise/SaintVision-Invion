"""Rehearse the PC3 restoration sequence on disposable synthetic inputs.

Sequence (PC3 recovery decision packet, 2026-12-04): trusted bundle reissue -> C1 fresh
serving copy -> C0/C2 serving container -> C3 readiness -> C4 read-only receipt, with the
abort rollback. The C1 and C2-C4 programs are the exact ones sent to PC3 on 2026-11-19
(``operations/pc3-restore-rehearsal-20261204/original``, SHA-256 equal to the evidence
SHA256SUMS) and the r2 fix. They run under bash with docker, ss, curl, pgrep, timeout,
free, df, sleep and ``date +%s`` replaced by ``fakeops.py`` over a JSON state file, and
with a PATH that cannot reach a real Docker engine. ``/readyz`` is evaluated by the
deployed verifier ``inv.identity.AccessTokens`` against a synthetic bundle.

Nothing here touches PC3, a key, a credential or a network beyond 127.0.0.1.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
REHEARSAL = ROOT / "operations" / "pc3-restore-rehearsal-20261204"
CP_SRC = ROOT / "services" / "control-plane" / "src"
ORIGINAL_SHA256 = {
    "c1-serving-copy.sh": "dd85781cd3d8be8790b1a95a12a1c60d6d597b367333b9a361de48eb000481fe",
    "c2-c4-serve.sh": "33e0b98fc27ac446da38fe55003e506ed7c785a6e34a72117afaef761fa086aa",
}
IMG = "postgres@sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6"
IMG_ID = "sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6"
BASE, DRY = "sv-restore-check-1fe48b84293e46", "sv-recovery-dryrun-20886a244d45"
RETAINED = "sv-cp-db-bcd581be-serving-20261119T000424Z-49a87d74"
SERVING = "saintvision-cp-db-bcd581be-r1"
MANIFEST = "3296b1354b5e3de08eb6ee599d3771994ad671f07cacbdf968261a85c2872365"
SYSID = "7704596562240868394"
PROD = (
    "saintvision-api96-bcd581be-r1",
    "saintvision-observer-97968b42-bcd581be-r1",
    "saintvision-nod_01M6TAWG25JTA3F7J7S1EE4N2W",
)
ISSUER = "https://127.0.0.1:8443/realms/saintvision"
TENANT = "97968b42-68aa-40ce-af5e-3a33e2fc2205"
EPOCH = "bcd581be-31b4-4aca-86e6-3ca31b69ed09"
RETAINED_MANIFEST = "5f" * 32  # the retained copy diverged from the baseline (lock/xid WAL only)
SCHEMA = "0042"


def _bash() -> str | None:
    if os.name == "nt":
        candidate = Path(r"C:\Program Files\Git\usr\bin\bash.exe")
        return str(candidate) if candidate.exists() else None
    return shutil.which("bash")


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs a POSIX bash (Git Bash on Windows)")


def _posix_tools_dir() -> str:
    return str(Path(BASH).parent) if os.name == "nt" else "/usr/bin:/bin"


def _real_date() -> str:
    if os.name == "nt":
        return (Path(BASH).parent / "date.exe").as_posix()
    return shutil.which("date", path="/usr/bin:/bin") or "/bin/date"


def _b64(number: int) -> str:
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def realm_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key, kid="synthetic-sig-1"):
    numbers = key.public_key().public_numbers()
    return {
        "kty": "RSA",
        "alg": "RS256",
        "use": "sig",
        "kid": kid,
        "n": _b64(numbers.n),
        "e": _b64(numbers.e),
    }


def _bundle(key, *, expires_in: int, issuer: str = ISSUER) -> dict:
    return {"issuer": issuer, "expiresAt": int(time.time()) + expires_in, "keys": [_jwk(key)]}


class Ops:
    """One disposable PC3 stand-in: state file, shims, bundle path."""

    def __init__(self, root: Path, bundle: dict | None):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir(parents=True)
        self.state_path = root / "state.json"
        self.bundle_path = root / "public-jwks.json"
        if bundle is not None:
            self.bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
        py, fake = Path(sys.executable).as_posix(), (REHEARSAL / "fakeops.py").as_posix()
        for tool in ("docker", "ss", "curl", "pgrep", "timeout", "free", "df", "sleep"):
            self._shim(tool, f'exec "{py}" "{fake}" {tool} "$@"\n')
        self._shim("python3", f'exec "{py}" "$@"\n')
        self._shim(
            "date",
            f'if [ "$1" = "+%s" ]; then exec "{py}" "{fake}" clock; fi\n'
            f'exec "{_real_date()}" "$@"\n',
        )
        volume = {
            "files": 2176,
            "manifest": MANIFEST,
            "sysid": SYSID,
            "state": "shut down",
            "checkpoint": "0/257428B8",
            "labels": {"saintvision.purpose": "isolated-restore"},
        }
        self.state = {
            "clock": 1_796_000_000,
            "controlPlaneSrc": str(CP_SRC),
            "bundlePath": str(self.bundle_path),
            "identity": {
                "tenant": TENANT,
                "issuer": ISSUER,
                "audience": "sv-api",
                "clients": ["sv-portal"],
            },
            "servingName": SERVING,
            "images": {IMG: IMG_ID},
            "pgReadyAfterPolls": 0,
            "psqlExit": 0,
            "db": "inv_test_0500e83b685548bd8bb8d5f153671796",
            "epoch": EPOCH,
            "listeners": [
                "0.0.0.0:22",
                "127.0.0.1:8080",
                "127.0.0.1:13103",
                "192.0.2.22:19443",
            ],
            "volumes": {
                BASE: volume,
                DRY: {
                    **volume,
                    "manifest": "dc9cc979b768099107828b3ce5477a4bc5cafde57aeda316226849aa7355f4eb",
                    "labels": {"saintvision.source": BASE},
                },
                RETAINED: {  # made by the 11-19 C1, so it carries the same labels as a fresh copy
                    **volume,
                    "manifest": RETAINED_MANIFEST,
                    "checkpoint": "0/25747C20",
                    "labels": {
                        "saintvision.purpose": "cp-db-serving",
                        "saintvision.source": BASE,
                        "saintvision.epoch": EPOCH,
                        "saintvision.c1": "task_5127facc92b6",
                    },
                },
            },
            "containers": {
                **{
                    name: {
                        "id": hashlib.sha256(name.encode()).hexdigest(),
                        "status": "exited",
                        "image": IMG_ID,
                        "mounts": [name],
                        "started": "2026-11-18T14:33:15Z",
                        "restarts": 0,
                    }
                    for name in (BASE, DRY)
                },
                **{
                    name: {
                        "id": hashlib.sha256(name.encode()).hexdigest(),
                        "status": "running",
                        "image": "sha256:1426",
                        "mounts": [],
                        "started": "2026-11-07T15:51:25.112561291Z",
                        "restarts": 0,
                    }
                    for name in PROD
                },
            },
        }
        self.save()

    def _shim(self, tool: str, body: str) -> None:
        path = self.bin / tool
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def save(self) -> None:
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")

    def load(self) -> dict:
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        return self.state

    def run(self, script: Path, **env: str) -> subprocess.CompletedProcess:
        self.save()
        environment = {
            "PATH": (
                os.pathsep.join([str(self.bin), _posix_tools_dir()])
                if os.name == "nt"
                else f"{self.bin}:{_posix_tools_dir()}"
            ),
            "FAKEOPS_STATE": str(self.state_path),
            "HOME": str(self.root),
            "PYTHONUTF8": "1",
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "TEMP": str(self.root),
            "TMP": str(self.root),
            # Git Bash would rewrite "name=^/<container>$" into a Windows path; PC3 bash does not.
            "MSYS2_ARG_CONV_EXCL": "name=",
            **env,
        }
        done = subprocess.run(
            [BASH, str(script)],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
        )
        self.load()
        return done

    def sh(self, command: str) -> subprocess.CompletedProcess:
        script = self.root / "probe.sh"
        script.write_text(command + "\n", encoding="utf-8", newline="\n")
        return self.run(script)

    def calls(self) -> list[list[str]]:
        log = self.root / "calls.log"
        return (
            [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            if log.exists()
            else []
        )


def _c1(ops: Ops):
    return ops.run(REHEARSAL / "original" / "c1-serving-copy.sh")


def _new_volume(ops: Ops) -> str:
    names = [
        n
        for n in ops.state["volumes"]
        if n.startswith("sv-cp-db-bcd581be-serving-") and n != RETAINED
    ]
    assert len(names) == 1
    return names[0]


def designation_for(ops: Ops, volume: str, **changes: str) -> dict:
    """What Root would write from the approved receipt of ``volume`` (as it is now)."""
    state = ops.state["volumes"][volume]
    designation = {
        "servingVolume": volume,
        "source": state["labels"].get("saintvision.source", BASE),
        "epoch": EPOCH,
        "tenant": TENANT,
        "database": ops.state["db"],
        "sysid": state["sysid"],
        "checkpoint": state["checkpoint"],
        "manifest": f"{state['manifest']} {state['files']}",
        "schema": SCHEMA,
    }
    designation.update(changes)
    return designation


def write_designation(ops: Ops, designation: dict) -> dict[str, str]:
    path = ops.root / "designation.json"
    path.write_text(json.dumps(designation, sort_keys=True), encoding="utf-8", newline="\n")
    return {
        "SV_DESIGNATION": path.as_posix(),
        "SV_DESIGNATION_SHA256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _serve(ops: Ops, variant: str, volume: str | None = None, designation: dict | None = None):
    if variant in ("r3", "r4"):
        env = (
            write_designation(ops, designation or designation_for(ops, volume))
            if (volume or designation)
            else {}
        )
    else:
        env = {"SV_SERVING_VOLUME": volume} if volume else {}
    return ops.run(REHEARSAL / variant / "c2-c4-serve.sh", **env)


def _assert_rolled_back(ops: Ops, done, reason: str):
    assert done.returncode == 9, done.stdout + done.stderr
    assert f"ABORT {reason}" in done.stdout
    assert "ROLLBACK_CONTAINER_REMOVED" in done.stdout and "ROLLBACK_15461_FREED" in done.stdout
    assert (
        SERVING not in ops.state["containers"] and "127.0.0.1:15461" not in ops.state["listeners"]
    )
    assert "C2_C4_DONE" not in done.stdout
    for name in PROD:
        assert ops.state["containers"][name]["started"] == "2026-11-07T15:51:25.112561291Z"


@pytest.fixture
def ops(tmp_path, realm_key):
    return Ops(tmp_path / "pc3", _bundle(realm_key, expires_in=86_400))


# --- provenance of the rehearsed programs -------------------------------------------------------


def test_rehearsed_originals_are_the_programs_sent_to_pc3():
    for name, digest in ORIGINAL_SHA256.items():
        assert hashlib.sha256((REHEARSAL / "original" / name).read_bytes()).hexdigest() == digest


def test_no_real_docker_is_reachable_from_the_rehearsal_path(ops):
    done = subprocess.run(
        [BASH, "-c", "command -v docker"],
        capture_output=True,
        text=True,
        env={
            "PATH": (
                os.pathsep.join([str(ops.bin), _posix_tools_dir()])
                if os.name == "nt"
                else f"{ops.bin}:{_posix_tools_dir()}"
            )
        },
    )
    assert Path(done.stdout.strip()).name == "docker" and str(ops.bin.name) in done.stdout


# --- C1 ------------------------------------------------------------------------------------------


def test_c1_makes_a_verified_fresh_copy_without_listener_or_attach(ops):
    done = _c1(ops)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "C1_VERIFIED" in done.stdout and "COPY_EQUALS_EXPECTED" in done.stdout
    assert "BASELINE_UNCHANGED" in done.stdout and "DRYRUN_UNCHANGED" in done.stdout
    volume = ops.state["volumes"][_new_volume(ops)]
    assert (volume["manifest"], volume["sysid"], volume["state"]) == (MANIFEST, SYSID, "shut down")
    assert volume["labels"]["saintvision.purpose"] == "cp-db-serving"
    assert ops.state["volumes"][BASE]["manifest"] == MANIFEST
    assert (
        "127.0.0.1:15461" not in ops.state["listeners"] and SERVING not in ops.state["containers"]
    )
    helpers = [c for c in ops.calls() if c[:2] == ["docker", "run"]]
    assert helpers and all(
        "--network" in c and c[c.index("--network") + 1] == "none" for c in helpers
    )
    assert all(
        f"{BASE}:/b:ro" in c or f"{BASE}:/v:ro" in c for c in helpers if any(BASE in a for a in c)
    )


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda s: s["volumes"][BASE].update(manifest="0" * 64), "BASELINE_MANIFEST_MISMATCH"),
        (
            lambda s: s["containers"].update(
                {
                    SERVING: {
                        "id": "x",
                        "status": "exited",
                        "image": IMG_ID,
                        "mounts": [RETAINED],
                        "started": "-",
                        "restarts": 0,
                    }
                }
            ),
            "SERVING_CONTAINER_EXISTS",
        ),
        (lambda s: s["listeners"].append("127.0.0.1:15461"), "LISTENER_15461_PRESENT"),
        (lambda s: s["images"].clear(), "IMAGE_MISSING"),
        (lambda s: s["containers"][BASE].update(status="running"), "BASELINE_CONTAINER_NOT_EXITED"),
        (lambda s: s["volumes"][BASE].update(sysid="1"), "SYSID_MISMATCH"),
        (lambda s: s["volumes"][BASE].update(state="in production"), "NOT_CLEAN_SHUTDOWN"),
    ],
)
def test_c1_refuses_unsafe_starting_states(ops, mutate, reason):
    mutate(ops.state)
    done = _c1(ops)
    assert done.returncode == 9 and f"C1_ABORT {reason}" in done.stdout, done.stdout
    assert ops.state["volumes"][BASE]["manifest"] in (MANIFEST, "0" * 64)
    assert "127.0.0.1:15461" not in ops.state["listeners"] or reason == "LISTENER_15461_PRESENT"


# --- C2-C4 readiness and rollback --------------------------------------------------------------


def test_valid_bundle_then_fresh_copy_reaches_ready_and_a_read_only_receipt(ops):
    assert _c1(ops).returncode == 0
    volume = _new_volume(ops)
    done = _serve(ops, "r4", volume)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (
        "readyz=200" in done.stdout and "C2_C4_DONE" in done.stdout and "c4-exit=0" in done.stdout
    )
    assert ops.state["containers"][SERVING]["mounts"] == [volume]
    assert "127.0.0.1:15461" in ops.state["listeners"]
    assert ops.state["volumes"][RETAINED]["manifest"] == RETAINED_MANIFEST  # never attached
    assert "C4_BOUND" in done.stdout and f"epoch={EPOCH}" in done.stdout


@pytest.mark.parametrize("variant", ["original", "r4"])
def test_an_expired_bundle_reproduces_the_november_abort_and_rolls_back(
    tmp_path, realm_key, variant
):
    ops = Ops(tmp_path / "pc3", _bundle(realm_key, expires_in=-60))
    done = _serve(ops, variant, RETAINED if variant == "r4" else None)
    _assert_rolled_back(ops, done, "READYZ_NOT_200 503")
    assert "readyz-before" in done.stdout and RETAINED in ops.state["volumes"]
    assert ops.state["volumes"][RETAINED]["state"] == "shut down"
    if variant == "r4":
        assert "pglog " in done.stdout and "ROLLBACK_PROD_UNCHANGED" in done.stdout


def test_readiness_is_judged_trust_first_then_database(tmp_path, realm_key):
    """A valid bundle without the serving DB is 503; a serving DB with an expired bundle is 503."""
    probe = "curl -s -w ' %{http_code}' http://127.0.0.1:8080/readyz"
    ops = Ops(tmp_path / "pc3", _bundle(realm_key, expires_in=86_400))
    assert ops.sh(probe).stdout.endswith('OperationalError"} 503')
    expired = Ops(tmp_path / "pc3-expired", _bundle(realm_key, expires_in=-1))
    expired.state["containers"][SERVING] = {
        "id": "x",
        "status": "running",
        "image": IMG_ID,
        "mounts": [RETAINED],
        "started": "-",
        "restarts": 0,
    }
    expired.state["listeners"].append("127.0.0.1:15461")
    assert expired.sh(probe).stdout.endswith('ValueError"} 503')
    sys.path.insert(0, str(CP_SRC))
    from inv.identity import AccessTokens

    for expires_in, accepted in (
        (86_400, True),
        (7 * 86_400 - 5, True),
        (-1, False),
        (7 * 86_400 + 60, False),
    ):
        (tmp_path / "b.json").write_text(
            json.dumps(_bundle(realm_key, expires_in=expires_in)), encoding="utf-8"
        )
        try:
            AccessTokens(
                tenant_id=TENANT,
                issuer=ISSUER,
                audience="sv-api",
                client_ids=["sv-portal"],
                jwks_file=tmp_path / "b.json",
            )
            assert accepted, expires_in
        except ValueError:
            assert not accepted, expires_in


def test_defect_original_leaves_a_created_container_when_run_fails(ops):
    """DEFECT (original): a ``docker run -d`` that fails after creating the container (for
    example a port bind error) aborts with STARTED=0, so the created container is never
    removed and the next C0 refuses with SERVING_NAME_EXISTS."""
    ops.state["bindFails"] = True
    original = _serve(ops, "original")
    assert original.returncode == 9 and "ABORT RUN_FAILED" in original.stdout
    assert ops.state["containers"][SERVING]["status"] == "exited"
    ops.state["bindFails"] = False
    assert "ABORT SERVING_NAME_EXISTS" in _serve(ops, "original").stdout
    ops.state["containers"].pop(SERVING)
    ops.state["bindFails"] = True
    fixed = _serve(ops, "r4", RETAINED)
    assert fixed.returncode == 9 and "ABORT RUN_FAILED" in fixed.stdout
    assert "ROLLBACK_CONTAINER_REMOVED" in fixed.stdout and SERVING not in ops.state["containers"]


def test_postgres_not_ready_in_60s_rolls_back(ops):
    ops.state["pgReadyAfterPolls"] = 1_000
    done = _serve(ops, "r4", RETAINED)
    _assert_rolled_back(ops, done, "PG_NOT_READY_60S")


@pytest.mark.parametrize(
    "fault, reason",
    [
        ({"psqlExit": 2}, "C4_RECEIPT_FAILED 2"),
        ({"psqlSysid": "7704600553920417826"}, "C4_IDENTITY_MISMATCH"),
    ],
)
def test_defect_original_c4_failure_still_ends_done_r2_rolls_back(ops, fault, reason):
    """DEFECT (original): the C4 receipt is printed but never gated, so a failed or foreign
    receipt still ends in C2_C4_DONE with exit 0 and the container left serving."""
    ops.state.update(fault)
    original = _serve(ops, "original")
    assert original.returncode == 0 and "C2_C4_DONE" in original.stdout
    assert ops.state["containers"][SERVING]["status"] == "running"
    ops.sh(f"docker stop --time 60 {SERVING}; docker rm {SERVING}")  # operator teardown
    assert (
        SERVING not in ops.state["containers"] and "127.0.0.1:15461" not in ops.state["listeners"]
    )
    fixed = _serve(ops, "r4", RETAINED)
    _assert_rolled_back(ops, fixed, reason)


def test_defect_original_serves_the_retained_divergent_volume_after_a_fresh_c1(ops):
    """DEFECT (original): C2-C4 hard-codes the 11-19 serving volume, so after a fresh C1
    copy (decision option a) it serves the retained divergent volume instead."""
    assert _c1(ops).returncode == 0
    fresh = _new_volume(ops)
    done = _serve(ops, "original")
    assert done.returncode == 0
    assert ops.state["containers"][SERVING]["mounts"] == [RETAINED] != [fresh]


def test_r3_requires_a_pinned_designation(ops):
    missing = _serve(ops, "r4")
    assert missing.returncode != 0 and "SV_DESIGNATION" in missing.stderr
    assert not [c for c in ops.calls() if c[:2] == ["docker", "run"]]
    attached = _serve(ops, "r4", BASE)  # the baseline clone is refused before its label is read
    assert attached.returncode == 9 and f"ABORT VOLUME_ATTACHED {BASE}" in attached.stdout
    ops.state["volumes"]["sv-scratch-copy"] = {
        **ops.state["volumes"][BASE],
        "labels": {"saintvision.purpose": "isolated-restore"},
    }
    wrong = _serve(ops, "r4", "sv-scratch-copy")
    assert wrong.returncode == 9 and "VOLUME_NOT_SERVING_PURPOSE isolated-restore" in wrong.stdout
    assert SERVING not in ops.state["containers"]
    assert not [c for c in ops.calls() if c[:2] == ["docker", "run"] and "-d" in c]


# --- trust bundle reissue (deploy/intranet/reissue-oidc-trust-bundle.sh) ------------------------


@pytest.fixture
def idp(tmp_path, realm_key):
    """A disposable HTTPS JWKS endpoint on 127.0.0.1 with its own synthetic anchor."""
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-idp.invalid")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(tls_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(tls_key, hashes.SHA256())
    )
    anchor, keyfile = tmp_path / "anchor.pem", tmp_path / "tls-key.pem"
    anchor.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        tls_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    jwks = json.dumps(
        {
            "keys": [
                _jwk(realm_key),
                {
                    "kty": "RSA",
                    "use": "enc",
                    "alg": "RSA-OAEP",
                    "kid": "enc",
                    "n": _jwk(realm_key)["n"],
                    "e": "AQAB",
                },
            ]
        }
    ).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200 if self.path.endswith("/certs") else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(jwks)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(anchor, keyfile)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    issuer = f"https://127.0.0.1:{server.server_address[1]}/realms/saintvision"
    yield issuer, anchor
    server.shutdown()


def _reissue(
    script: Path, issuer: str, anchor: Path, dest: Path, *args: str, **extra: str
) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["PATH"] = os.pathsep.join(
        [*extra.pop("prepend", "").split(os.pathsep), _posix_tools_dir(), env.get("PATH", "")]
    ).lstrip(os.pathsep)
    reader = extra.pop("reader", dest)  # the actual pinned reader; defaults to the host file
    extra.setdefault("SV_OIDC_READER_SHA256_CMD", f"sha256sum '{Path(reader).as_posix()}'")
    env.update(extra)
    env.update(
        SV_REPO=str(ROOT),
        SV_PYTHON=Path(sys.executable).as_posix(),
        SV_OIDC_ISSUER=issuer,
        SV_OIDC_BUNDLE=dest.as_posix(),
        SSL_CERT_FILE=str(anchor),
        NO_PROXY="127.0.0.1",
        PYTHONUTF8="1",
    )
    return subprocess.run(
        [BASH, str(script), *args], env=env, capture_output=True, text=True, timeout=300
    )


def _verifier_accepts(path: Path, issuer: str) -> bool:
    sys.path.insert(0, str(CP_SRC))
    from inv.identity import AccessTokens

    try:
        AccessTokens(
            tenant_id=TENANT,
            issuer=issuer,
            audience="sv-api",
            client_ids=["sv-portal"],
            jwks_file=path,
        )
    except ValueError:
        return False
    return True


def _original_reissue(tmp_path: Path) -> Path:
    blob = subprocess.run(
        ["git", "-C", str(ROOT), "show", "96afd799:deploy/intranet/reissue-oidc-trust-bundle.sh"],
        capture_output=True,
        check=True,
    ).stdout
    copy = ROOT / "deploy" / "intranet" / f".reissue-original-{os.getpid()}.sh"
    copy.write_bytes(blob)
    return copy


@pytest.mark.parametrize("variant", ["original", "fixed"])
def test_reissue_through_a_single_file_bind(tmp_path, realm_key, idp, variant):
    """A single-file bind pins the inode; a hard link models that pinned view.

    DEFECT (original, 96afd799): ``mv -f`` replaces the inode, so the pinned view keeps the
    expired bundle and readiness stays 503 until the container is recreated. The fix
    rewrites in place: same inode, same mode, previous bytes kept for rollback.
    """
    issuer, anchor = idp
    config = tmp_path / "config"
    config.mkdir()
    dest = config / "public-jwks.json"
    expired = json.dumps(_bundle(realm_key, expires_in=-3_600, issuer=issuer)).encode()
    dest.write_bytes(expired)
    if os.name != "nt":
        dest.chmod(0o600)
    view = tmp_path / "container-view.json"
    os.link(dest, view)
    inode = os.stat(dest).st_ino
    script = (
        _original_reissue(tmp_path)
        if variant == "original"
        else ROOT / "deploy/intranet/reissue-oidc-trust-bundle.sh"
    )
    try:
        done = _reissue(script, issuer, anchor, dest, reader=view)
    finally:
        if variant == "original":
            script.unlink()
    assert done.returncode == 0, done.stdout + done.stderr
    assert _verifier_accepts(dest, issuer)
    if variant == "original":
        assert os.stat(dest).st_ino != inode
        assert view.read_bytes() == expired and not _verifier_accepts(view, issuer)
        return
    assert os.stat(dest).st_ino == inode and view.read_bytes() == dest.read_bytes()
    assert _verifier_accepts(view, issuer)
    if os.name != "nt":
        assert oct(dest.stat().st_mode & 0o777) == "0o600"
    bundle = json.loads(dest.read_text(encoding="utf-8"))
    assert [k["kid"] for k in bundle["keys"]] == ["synthetic-sig-1"]  # enc key dropped
    prev = config / "public-jwks.json.prev"
    assert prev.read_bytes() == expired
    dest.write_bytes(prev.read_bytes())  # documented rollback: cat prev > live
    assert os.stat(dest).st_ino == inode and not _verifier_accepts(view, issuer)
    assert not list(config.glob("public-jwks.json.new.*"))


def test_reissue_refusal_leaves_the_live_bundle_untouched(tmp_path, realm_key, idp):
    issuer, anchor = idp
    dest = tmp_path / "public-jwks.json"
    live = json.dumps(_bundle(realm_key, expires_in=3_600, issuer=issuer)).encode()
    dest.write_bytes(live)
    inode = os.stat(dest).st_ino
    wrong_anchor = tmp_path / "other.pem"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "other.invalid")])
    now = dt.datetime.now(dt.timezone.utc)
    wrong_anchor.write_bytes(
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(other.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(hours=1))
        .sign(other, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    done = _reissue(
        ROOT / "deploy/intranet/reissue-oidc-trust-bundle.sh", issuer, wrong_anchor, dest
    )
    assert done.returncode != 0 and "refused" in done.stderr
    assert dest.read_bytes() == live and os.stat(dest).st_ino == inode
    assert (
        not list(tmp_path.glob("public-jwks.json.new.*"))
        and not (tmp_path / "public-jwks.json.prev").exists()
    )


def test_full_sequence_reissue_then_c1_then_c2_c4(tmp_path, realm_key, idp):
    """Bundle reissued in place through the pinned view, then fresh C1, then C2-C4 r2 -> ready."""
    issuer, anchor = idp
    ops = Ops(tmp_path / "pc3", _bundle(realm_key, expires_in=-60, issuer=issuer))
    ops.state["identity"]["issuer"] = issuer
    view = tmp_path / "pc3" / "container-view.json"
    os.link(ops.bundle_path, view)
    ops.state["bundlePath"] = str(view)  # the API reads the pinned inode, as on PC3
    assert _serve(ops, "r4", RETAINED).returncode == 9  # before the reissue: November state
    done = _reissue(
        ROOT / "deploy/intranet/reissue-oidc-trust-bundle.sh",
        issuer,
        anchor,
        ops.bundle_path,
        reader=view,
    )
    assert done.returncode == 0, done.stderr
    assert _c1(ops).returncode == 0
    served = _serve(ops, "r4", _new_volume(ops))
    assert (
        served.returncode == 0 and "readyz=200" in served.stdout and "C2_C4_DONE" in served.stdout
    )
