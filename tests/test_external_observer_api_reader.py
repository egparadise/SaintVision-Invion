"""Read-only API heartbeat reader (option B): synthetic IdP and API only, no network, no real secret.

Covers token reuse and refresh, refresh failure, revocation, an IdP restart, every fixed failure
code, the secret-file rules, and that neither the client secret nor any token reaches a sample, a
ten-minute record, stdout, stderr or a repr.
"""

from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path

import pytest

from tests.test_external_monotonic_observer import (  # noqa: F401  (autouse network guard)
    HEALTHY_SERVICE,
    NS,
    ORIGINAL_RUN,
    FakeClock,
    _block_outbound,
    _log_for,
    _payload,
)
from tools import external_monotonic_observer as observer

TOKEN_URL = "https://login.example/realms/sv/protocol/openid-connect/token"
API_BASE = "https://portal.example/api"
PROJECT = "prj_" + "0" * 25 + "9"
NODES_URL = f"{API_BASE}/v1/projects/{PROJECT}/nodes"
CLIENT = "sv-node-observer"
SECRET = "SYNTHETIC-observer-secret-6f1d2c9a"
ALIASES = ("PC1", "PC2", "PC3", "PC4", "PC5")
NODE_IDS = {alias: f"nod_{'0' * 25}{i}" for i, alias in enumerate(ALIASES, start=1)}
TOKEN_MARK = "SYNTHETICTOKEN"


def _iso(epoch: float) -> str:
    return observer._utc(epoch).replace("Z", "+00:00")  # the API answers with +00:00 offsets


class Services:
    """One synthetic IdP plus the control-plane node list, as one injected transport."""

    def __init__(self, wall=lambda: 1_798_000_000.0):
        self.wall = wall
        self.secret = SECRET
        self.idp_up = True
        self.idp_status: int | None = None
        self.token_body: bytes | None = None
        self.generation = 0  # an IdP restart with new signing keys invalidates older tokens
        self.issued: list[str] = []
        self.revoked: set[str] = set()
        self.api_up = True
        self.api_status: int | None = None
        self.api_body: bytes | None = None
        self.expires_in = 300
        self.authenticated = {alias: True for alias in ALIASES}
        self.absent: set[str] = set()
        self.calls: list[tuple[str, str, dict, bytes | None, float]] = []

    def restart_idp(self):
        self.generation += 1

    def _valid(self, token: str) -> bool:
        return (
            token in self.issued
            and token not in self.revoked
            and token.startswith(f"{TOKEN_MARK}-{self.generation}-")
        )

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body, timeout))
        assert timeout > 0
        if url == TOKEN_URL:
            assert method == "POST" and body == b"grant_type=client_credentials"
            if not self.idp_up:
                raise ConnectionRefusedError(f"login server down {SECRET}")
            if self.idp_status is not None:
                return self.idp_status, b'{"error":"unauthorized_client"}'
            expected = base64.b64encode(f"{CLIENT}:{self.secret}".encode()).decode()
            if headers.get("Authorization") != "Basic " + expected:
                return 401, b'{"error":"invalid_client"}'
            if self.token_body is not None:
                return 200, self.token_body
            token = f"{TOKEN_MARK}-{self.generation}-{len(self.issued)}-" + "x" * 24
            self.issued.append(token)
            answer = {"access_token": token, "token_type": "Bearer", "expires_in": self.expires_in}
            return 200, json.dumps(answer).encode()
        if url == NODES_URL:
            assert method == "GET" and body is None
            if not self.api_up:
                raise ConnectionResetError(f"api down {self.issued[-1:]}")
            auth = headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or not self._valid(auth[7:]):
                return 401, b""
            if self.api_status is not None:
                return self.api_status, b'{"code":"AUTH-0064"}'
            if self.api_body is not None:
                return 200, self.api_body
            now = self.wall()
            items = [
                {
                    "nodeId": NODE_IDS[alias],
                    "status": "online",
                    "lastHeartbeatAt": _iso(now - 2.0),
                    "heartbeatAuthenticated": self.authenticated[alias],
                }
                for alias in ALIASES
                if alias not in self.absent
            ]
            return 200, json.dumps({"items": items, "observedAt": _iso(now)}).encode()
        raise AssertionError("unexpected URL")

    def token_fetches(self) -> int:
        return sum(1 for call in self.calls if call[1] == TOKEN_URL)


class Mono:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def secret_file(tmp_path):
    path = tmp_path / "private" / "observer-client.secret"
    path.parent.mkdir()
    path.write_text(SECRET + "\n", encoding="ascii")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _reader_payload(secret_file, **changes):
    payload = {
        "tokenUrl": TOKEN_URL,
        "apiBaseUrl": API_BASE,
        "projectId": PROJECT,
        "clientId": CLIENT,
        "clientSecretFile": str(secret_file),
        "caFile": None,
        "nodes": dict(NODE_IDS),
    }
    payload.update(changes)
    return payload


def _reader(secret_file, services=None, mono=None, **changes):
    config = observer.load_reader_config(_reader_payload(secret_file, **changes), ALIASES)
    services = services or Services()
    mono = mono or Mono()
    return observer.ApiHeartbeatReader(config, transport=services, monotonic=mono), services, mono


def _errors(readings):
    return {alias: reading.error for alias, reading in readings.items()}


# --- configuration and the secret file ----------------------------------------------------------


def test_reader_config_accepts_the_private_file_and_never_echoes_it(secret_file):
    config = observer.load_reader_config(_reader_payload(secret_file), ALIASES)
    assert config.project_id == PROJECT and dict(config.nodes) == NODE_IDS
    assert config.api_base_url == API_BASE
    reader = observer.ApiHeartbeatReader(config, transport=Services())
    for text in (repr(config), repr(reader), str(reader)):
        assert "example" not in text and str(secret_file) not in text and SECRET not in text
    assert reader.kind == "api-service-account"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"tokenUrl": "http://login.example/token"}, "tokenUrl must be an https URL"),
        ({"tokenUrl": "https://user:pw@login.example/t"}, "tokenUrl must be an https URL"),
        ({"apiBaseUrl": "https://portal.example/api?x=1"}, "apiBaseUrl must be an https URL"),
        ({"apiBaseUrl": "https://portal.example/api#f"}, "apiBaseUrl must be an https URL"),
        ({"projectId": "prj_short"}, "projectId is malformed"),
        ({"clientId": "bad client"}, "clientId is malformed"),
        ({"caFile": ""}, "caFile must be a path or null"),
        ({"nodes": {"PC1": NODE_IDS["PC1"]}}, "exactly the registered target aliases"),
        ({"nodes": {**NODE_IDS, "PC9": "nod_" + "0" * 25 + "9"}}, "exactly the registered"),
        ({"nodes": {**NODE_IDS, "PC2": NODE_IDS["PC1"]}}, "distinct nodeId"),
        ({"nodes": {**NODE_IDS, "PC2": "node-2"}}, "distinct nodeId"),
        ({"extra": 1}, "reader file needs exactly"),
        ({"clientSecretFile": "relative.secret"}, "absolute path"),
    ],
)
def test_reader_config_refuses_unsafe_values(secret_file, change, message):
    with pytest.raises(observer.ObserverInputError, match=message) as refused:
        observer.load_reader_config(_reader_payload(secret_file, **change), ALIASES)
    assert "login.example" not in str(refused.value) and "user:pw" not in str(refused.value)


def test_reader_config_requires_exactly_the_documented_keys(secret_file):
    payload = _reader_payload(secret_file)
    del payload["caFile"]
    with pytest.raises(observer.ObserverInputError, match="reader file needs exactly"):
        observer.load_reader_config(payload, ALIASES)


def test_secret_file_inside_the_repository_is_refused(tmp_path):
    repo = tmp_path / "repo"
    inside = repo / "config" / "observer.secret"
    inside.parent.mkdir(parents=True)
    inside.write_text(SECRET, encoding="ascii")
    if os.name != "nt":
        inside.chmod(0o600)
    with pytest.raises(observer.ObserverInputError, match="outside the repository") as refused:
        observer.check_secret_file(inside, repo_root=repo)
    assert str(inside) not in str(refused.value)


def test_the_real_repository_root_is_the_guarded_root():
    assert observer._REPO_ROOT == Path(observer.__file__).resolve().parents[1]
    with pytest.raises(observer.ObserverInputError, match="outside the repository|regular file"):
        observer.check_secret_file(observer._REPO_ROOT / "pyproject.toml")


def test_secret_file_must_be_a_plausible_regular_file(tmp_path, secret_file):
    with pytest.raises(observer.ObserverInputError, match="not readable"):
        observer.check_secret_file(tmp_path / "missing.secret")
    with pytest.raises(observer.ObserverInputError, match="regular file"):
        observer.check_secret_file(tmp_path)
    short = tmp_path / "short.secret"
    short.write_text("abc", encoding="ascii")
    with pytest.raises(observer.ObserverInputError, match="implausible size"):
        observer.check_secret_file(short)
    link = tmp_path / "link.secret"
    try:
        link.symlink_to(secret_file)
    except OSError:
        return  # symlinks need a privilege on Windows; the lstat rule is still exercised on POSIX
    with pytest.raises(observer.ObserverInputError, match="regular file, not a link"):
        observer.check_secret_file(link)


def test_windows_secret_file_must_sit_under_this_users_profile(tmp_path):
    """Windows has no POSIX mode bits; the profile directory's default ACL is the boundary."""
    home = tmp_path / "profile"
    observer._windows_profile_only(home / "private" / "observer.secret", home)
    with pytest.raises(observer.ObserverInputError, match="this user's profile"):
        observer._windows_profile_only(tmp_path / "shared" / "observer.secret", home)


@pytest.mark.parametrize(
    ("mode", "owner", "message"),
    [
        (0o100600, 1000, None),
        (0o100400, 1000, None),
        (0o100640, 1000, "owner only"),
        (0o100604, 1000, "owner only"),
        (0o100660, 1000, "owner only"),
        (0o100600, 0, "owned by this user"),
    ],
)
def test_posix_secret_file_must_be_owner_only(mode, owner, message):
    if message is None:
        observer._posix_owner_only(mode, owner, 1000)
        return
    with pytest.raises(observer.ObserverInputError, match=message):
        observer._posix_owner_only(mode, owner, 1000)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_posix_group_readable_secret_file_is_refused(secret_file):
    secret_file.chmod(0o640)
    with pytest.raises(observer.ObserverInputError, match="owner only"):
        observer.check_secret_file(secret_file)


# --- reading ------------------------------------------------------------------------------------


def test_reader_returns_authenticated_heartbeats_on_the_database_clock(secret_file):
    reader, services, _ = _reader(secret_file)
    readings = reader.read(ALIASES)
    now = services.wall()
    for alias in ALIASES:
        assert readings[alias] == observer.HeartbeatReading(
            observer._utc(now - 2.0), observer._utc(now), True
        )
    token_call, list_call = services.calls
    assert token_call[0] == "POST" and token_call[2]["Authorization"].startswith("Basic ")
    assert list_call[2]["Authorization"] == "Bearer " + services.issued[0]
    assert SECRET not in json.dumps([c[2] for c in services.calls[1:]])
    # The observer persists exactly the authenticated rows the API proved.
    rows = observer._normalize_readings(ALIASES, readings, None)
    assert all(row["authenticated"] is True and row["error"] is None for row in rows.values())


def test_token_is_reused_until_its_refresh_point_then_refreshed(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    mono.now += 269.0  # 300 s token, refreshed 30 s early
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert services.token_fetches() == 1
    mono.now += 1.0
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert services.token_fetches() == 2
    assert services.calls[-1][2]["Authorization"] == "Bearer " + services.issued[1]


def test_short_lived_token_refreshes_at_half_its_life(secret_file):
    services = Services()
    services.expires_in = 20
    reader, services, mono = _reader(secret_file, services)
    reader.read(ALIASES)
    mono.now += 9.9
    reader.read(ALIASES)
    assert services.token_fetches() == 1
    mono.now += 0.2
    reader.read(ALIASES)
    assert services.token_fetches() == 2


def test_secret_is_read_fresh_from_the_file_for_every_token(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    rotated = "SYNTHETIC-rotated-secret-0b7e41aa"
    services.secret = rotated
    secret_file.write_text(rotated, encoding="ascii")
    mono.now += 400.0
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert "secret" not in vars(reader) and not any(
        isinstance(value, str) and rotated in value for value in vars(reader).values()
    )


def test_refresh_failure_is_unverified_and_recovers(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    mono.now += 300.0
    services.idp_status = 503
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_endpoint_error")
    # The expired token is never used while the IdP refuses: nothing reaches the API.
    assert services.calls[-1][1] == TOKEN_URL
    services.idp_status = None
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"not json", 200),
        (b'{"access_token":"' + b"t" * 20 + b'","token_type":"mac","expires_in":300}', 200),
        (b'{"access_token":"' + b"t" * 20 + b'","token_type":"Bearer","expires_in":0}', 200),
        (b'{"access_token":"' + b"t" * 20 + b'","token_type":"Bearer","expires_in":7200}', 200),
        (b'{"access_token":"' + b"t" * 20 + b'","token_type":"Bearer","expires_in":true}', 200),
        (b'{"access_token":"short","token_type":"Bearer","expires_in":300}', 200),
        (b'{"token_type":"Bearer","expires_in":300}', 200),
        (b"[]", 200),
    ],
)
def test_malformed_token_response_is_unverified(secret_file, body, status):
    services = Services()
    services.token_body = body
    reader, services, _ = _reader(secret_file, services)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_response_malformed")
    assert all(call[1] == TOKEN_URL for call in services.calls)


@pytest.mark.parametrize("status", [400, 401, 403])
def test_rejected_client_is_unverified(secret_file, status):
    services = Services()
    services.idp_status = status
    reader, _, _ = _reader(secret_file, services)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_rejected")


def test_wrong_secret_is_rejected_by_the_login_server(secret_file):
    services = Services()
    services.secret = "SYNTHETIC-other-secret-000000000"
    reader, _, _ = _reader(secret_file, services)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_rejected")


def test_revoked_token_is_dropped_and_replaced_once(secret_file):
    reader, services, _ = _reader(secret_file)
    reader.read(ALIASES)
    services.revoked.add(services.issued[0])
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert services.token_fetches() == 2
    assert services.calls[-1][2]["Authorization"] == "Bearer " + services.issued[1]


def test_revoked_client_is_unverified_and_never_reuses_the_old_token(secret_file):
    reader, services, _ = _reader(secret_file)
    reader.read(ALIASES)
    services.revoked.add(services.issued[0])
    services.idp_status = 401  # client disabled or its secret rotated at the IdP
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_rejected")
    calls = len(services.calls)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_rejected")
    assert [call[1] for call in services.calls[calls:]] == [TOKEN_URL]


def test_api_refusing_a_fresh_token_is_unauthorized_and_retried_only_once(secret_file):
    reader, services, _ = _reader(secret_file)
    reader.read(ALIASES)
    services.revoked.update(f"{TOKEN_MARK}-0-{i}-" + "x" * 24 for i in range(10))
    calls = len(services.calls)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "api_unauthorized")
    assert [call[1] for call in services.calls[calls:]] == [NODES_URL, TOKEN_URL, NODES_URL]
    calls = len(services.calls)
    reader.read(ALIASES)  # the refused token was dropped, so the next read fetches again
    assert services.calls[calls][1] == TOKEN_URL


def test_login_server_restart_is_unverified_while_down_then_recovers(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    services.idp_up = False
    services.restart_idp()  # new signing keys: the cached token no longer verifies
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_endpoint_unreachable")
    mono.now += 10.0
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "token_endpoint_unreachable")
    services.idp_up = True
    mono.now += 10.0
    readings = reader.read(ALIASES)
    assert all(reading.authenticated for reading in readings.values())
    assert services.calls[-1][2]["Authorization"] == "Bearer " + services.issued[-1]
    assert services.issued[-1].startswith(f"{TOKEN_MARK}-1-")


def test_login_server_restart_with_cached_token_still_valid_needs_no_new_token(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    services.idp_up = False  # restarting, same keys: the API verifies offline
    mono.now += 10.0
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert services.token_fetches() == 1


@pytest.mark.parametrize(
    ("status", "error"),
    [(403, "api_forbidden"), (404, "api_http_error"), (500, "api_http_error")],
)
def test_api_errors_are_unverified(secret_file, status, error):
    services = Services()
    services.api_status = status
    reader, _, _ = _reader(secret_file, services)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, error)


def test_api_unreachable_is_unverified_and_keeps_the_token(secret_file):
    reader, services, _ = _reader(secret_file)
    reader.read(ALIASES)
    services.api_up = False
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "api_unreachable")
    services.api_up = True
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    assert services.token_fetches() == 1


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"items": {}, "observedAt": "2026-12-30T00:00:00+00:00"}',
        b'{"items": [], "observedAt": "yesterday"}',
        b'{"items": [], "observedAt": "2026-12-30T00:00:00"}',
        b'{"items": [{"status": "online"}], "observedAt": "2026-12-30T00:00:00+00:00"}',
        b'{"items": []}',
    ],
)
def test_malformed_node_list_is_unverified(secret_file, body):
    services = Services()
    services.api_body = body
    reader, _, _ = _reader(secret_file, services)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "api_response_malformed")


def test_unauthenticated_absent_and_malformed_heartbeats_stay_unverified(secret_file):
    services = Services()
    services.authenticated["PC2"] = False  # registration default or a pre-rotation heartbeat
    services.absent.add("PC3")
    reader, services, _ = _reader(secret_file, services)
    readings = reader.read(ALIASES)
    assert _errors(readings) == {
        "PC1": None,
        "PC2": "heartbeat_unauthenticated",
        "PC3": "node_absent",
        "PC4": None,
        "PC5": None,
    }
    assert readings["PC2"].heartbeat_at is None and readings["PC2"].authenticated is False
    services.api_body = json.dumps(
        {
            "items": [
                {
                    "nodeId": NODE_IDS["PC1"],
                    "status": "online",
                    "lastHeartbeatAt": "not a time",
                    "heartbeatAuthenticated": True,
                }
            ],
            "observedAt": _iso(services.wall()),
        }
    ).encode()
    assert reader.read(("PC1",))["PC1"].error == "malformed"
    rows = observer._normalize_readings(ALIASES, readings, None)
    assert rows["PC2"] == observer._unverified("heartbeat_unauthenticated")
    assert rows["PC3"] == observer._unverified("node_absent")


def test_secret_file_problems_after_start_are_fixed_codes(secret_file):
    reader, services, mono = _reader(secret_file)
    secret_file.write_text("short secret with spaces", encoding="ascii")
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "client_secret_malformed")
    secret_file.unlink()
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "client_secret_unreadable")
    assert services.calls == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o644])
def test_posix_secret_file_loosened_during_the_window_is_refused_at_refresh(secret_file, mode):
    reader, services, mono = _reader(secret_file)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    secret_file.chmod(mode)
    mono.now += 300.0  # the next read needs a new token
    calls = len(services.calls)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "client_secret_insecure")
    assert services.calls[calls:] == []  # the loosened secret is never sent
    secret_file.chmod(0o600)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)


def test_secret_file_rules_are_rechecked_at_every_refresh(secret_file, monkeypatch):
    """Platform-independent: whatever rule applies here (POSIX mode or Windows profile) is
    evaluated again before each token request, and a failure sends nothing."""
    reader, services, mono = _reader(secret_file)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)
    checked = []
    real = observer.check_secret_file

    def loosened(path, **kwargs):
        checked.append(path)
        raise observer.ObserverInputError("clientSecretFile must be readable by its owner only")

    monkeypatch.setattr(observer, "check_secret_file", loosened)
    mono.now += 300.0
    calls = len(services.calls)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "client_secret_insecure")
    assert checked == [secret_file] and services.calls[calls:] == []
    monkeypatch.setattr(observer, "check_secret_file", real)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES)


def test_secret_file_moved_into_the_repository_is_refused_at_refresh(secret_file):
    reader, services, mono = _reader(secret_file)
    reader.read(ALIASES)
    # The same path now resolves inside the guarded repository root.
    reader._config = observer.ReaderConfig(
        TOKEN_URL, API_BASE, PROJECT, CLIENT,
        observer._REPO_ROOT / "pyproject.toml", None, reader._config.nodes,
    )
    mono.now += 300.0
    calls = len(services.calls)
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "client_secret_insecure")
    assert services.calls[calls:] == []


def test_every_call_gets_only_the_rest_of_one_read_budget(secret_file):
    mono = Mono()
    services = Services()
    original = services.__call__

    def slow(method, url, headers, body, timeout):
        mono.now += 1.3
        return original(method, url, headers, body, timeout)

    config = observer.load_reader_config(_reader_payload(secret_file), ALIASES)
    reader = observer.ApiHeartbeatReader(config, transport=slow, monotonic=mono)
    reader.read(ALIASES)
    timeouts = [call[4] for call in services.calls]
    assert timeouts == pytest.approx([2.5, 1.2])
    services.revoked.add(services.issued[0])
    mono.now += 1.0
    # list (401) -> token -> list: the retry would start after the 2.5 s budget, so it is not sent.
    assert _errors(reader.read(ALIASES)) == dict.fromkeys(ALIASES, "api_unreachable")
    assert [call[1] for call in services.calls[2:]] == [NODES_URL, TOKEN_URL]


def test_no_redirect_is_followed_and_no_proxy_is_used(monkeypatch):
    assert observer._NoRedirect().redirect_request(None, None, 302, "Found", {}, "x") is None
    built = {}

    class Opener:
        def open(self, request, timeout):
            built["request"], built["timeout"] = request, timeout
            raise observer.urlerror.HTTPError(
                request.full_url, 401, "Unauthorized", {}, io.BytesIO(SECRET.encode())
            )

    def build_opener(*handlers):
        built["handlers"] = handlers
        return Opener()

    monkeypatch.setattr(observer.urlrequest, "build_opener", build_opener)
    send = observer.https_transport(None)
    status, body = send("GET", NODES_URL, {"Authorization": "Bearer x"}, None, 1.5)
    assert (status, body) == (401, b"")  # the error body is dropped, never parsed
    proxy, https, redirect = built["handlers"]
    assert isinstance(proxy, observer.urlrequest.ProxyHandler) and proxy.proxies == {}
    assert isinstance(https, observer.urlrequest.HTTPSHandler)
    assert isinstance(redirect, observer._NoRedirect)
    assert built["request"].get_method() == "GET" and built["timeout"] == 1.5


# --- end to end: nothing secret reaches an artefact or the console --------------------------------


def _assert_no_secret(*texts):
    for text in texts:
        assert SECRET not in text
        assert TOKEN_MARK not in text
        assert "login.example" not in text and "portal.example/api" not in text


def test_observer_window_with_api_reader_persists_no_secret_or_token(tmp_path, secret_file):
    fake = FakeClock()
    services = Services(fake.wall)
    plan = observer.load_plan(_payload(), duration_seconds=1_800, cadence_seconds=10)
    config = observer.load_reader_config(_reader_payload(secret_file), ALIASES)
    reader = observer.ApiHeartbeatReader(
        config, transport=services, monotonic=lambda: fake.monotonic_ns() / NS
    )
    calls = {"n": 0}
    original = services.__call__

    def flaky(method, url, headers, body, timeout):
        calls["n"] += 1
        if 40 <= calls["n"] < 44:  # a short login/API disturbance, recorded not hidden
            services.revoked.update(services.issued)
            services.idp_up = calls["n"] != 43
        else:
            services.idp_up = True
        return original(method, url, headers, body, timeout)

    reader._send = flaky
    samples = tmp_path / "api.samples.jsonl"
    log = _log_for(samples)
    clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
    with log.open("x", encoding="utf-8", newline="\n") as handle:

        def emit(record):
            handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")

        observer.Observer(
            plan, clock, lambda host, port, timeout: (True, None), reader, HEALTHY_SERVICE
        ).run(samples, progress=emit)
    lines = samples.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])["header"]
    assert header["heartbeatReader"] == "api-service-account"
    summary = observer.summarize(samples)
    assert "heartbeat-reader-unconfigured" not in summary["limitations"]
    rows = [json.loads(line) for line in lines[1:]]
    readings = [row["sample"]["heartbeats"]["PC1"] for row in rows if "sample" in row]
    assert len(readings) == 180
    assert sum(1 for r in readings if r["authenticated"]) >= len(readings) - 4
    assert {r["error"] for r in readings} - {None}, "the disturbance must be recorded"
    assert {r["error"] for r in readings} - {None} <= {
        "api_unauthorized",
        "token_endpoint_unreachable",
        "token_rejected",
    }
    verification = observer.verify_progress(samples, log)
    _assert_no_secret(
        samples.read_text(encoding="utf-8"),
        log.read_text(encoding="utf-8"),
        json.dumps(summary),
        json.dumps(verification),
        repr(reader),
    )


def test_cli_runs_the_api_reader_without_printing_secrets(
    tmp_path, secret_file, monkeypatch, capsys
):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(_payload()), encoding="utf-8")
    reader_file = tmp_path / "private" / "reader.json"
    reader_file.write_text(json.dumps(_reader_payload(secret_file)), encoding="utf-8")
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset())
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})
    built = {}

    def transport(ca_file):
        built["ca"] = ca_file
        built["services"] = Services()
        return built["services"]

    monkeypatch.setattr(observer, "https_transport", transport)
    seen = {}

    def fake_run(self, path, progress=None):
        fake = FakeClock()
        built["services"].wall = fake.wall
        seen["reader"] = self.heartbeat_reader
        self.clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
        self.probe = lambda host, port, timeout: (True, None)
        self.service_check = HEALTHY_SERVICE
        ORIGINAL_RUN(self, path, progress=progress)

    monkeypatch.setattr(observer.Observer, "run", fake_run)
    log = tmp_path / "s01-progress.jsonl"
    code = observer.main(
        [
            "run",
            "--targets", str(targets),
            "--out-dir", str(tmp_path / "out"),
            "--label", "api",
            "--duration-seconds", "1200",
            "--progress-log", str(log),
            "--heartbeat-reader", str(reader_file),
        ]
    )
    assert code == 4  # a short dry run is never publishable
    out, err = capsys.readouterr()
    assert isinstance(seen["reader"], observer.ApiHeartbeatReader) and built["ca"] is None
    assert built["services"].token_fetches() == 1
    samples = tmp_path / "out" / "api.samples.jsonl"
    header = json.loads(samples.read_text(encoding="utf-8").splitlines()[0])["header"]
    assert header["heartbeatReader"] == "api-service-account"
    _assert_no_secret(
        out,
        err,
        samples.read_text(encoding="utf-8"),
        log.read_text(encoding="utf-8"),
        (tmp_path / "out" / "api.diagnostic.json").read_text(encoding="utf-8"),
    )
    assert str(secret_file) not in out + err


def test_cli_refuses_a_bad_reader_file_before_observing(
    tmp_path, secret_file, monkeypatch, capsys
):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(_payload()), encoding="utf-8")
    reader_file = tmp_path / "reader.json"
    reader_file.write_text(
        json.dumps(_reader_payload(secret_file, tokenUrl="http://login.example/t")),
        encoding="utf-8",
    )
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset())
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})
    monkeypatch.setattr(
        observer.Observer, "run", lambda *a, **k: pytest.fail("observed with a bad reader")
    )
    out_dir = tmp_path / "out"
    code = observer.main(
        [
            "run",
            "--targets", str(targets),
            "--out-dir", str(out_dir),
            "--label", "api",
            "--progress-log", str(tmp_path / "p.jsonl"),
            "--heartbeat-reader", str(reader_file),
        ]
    )
    assert code == 2
    out, err = capsys.readouterr()
    assert "tokenUrl must be an https URL" in err
    _assert_no_secret(out, err)
    assert not out_dir.exists() and not (tmp_path / "p.jsonl").exists()
