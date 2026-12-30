"""Acceptance tool: fixed-name errors, debug refusal, exact origins, secret matching (synthetic values only)."""
from __future__ import annotations

import base64
import builtins
import json
import ssl
import sys
import threading
import urllib.error
from urllib.parse import quote

import pytest

from tools import verify_portal_login_acceptance as tool

ISSUER = "https://idp.example.test/realms/saintvision"


def b64(obj) -> str:
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def synthetic_jwt(**claims) -> str:
    header = b64({"alg": "RS256", "kid": "synthetic-kid", "typ": "JWT"})
    payload = b64(dict({"iss": ISSUER, "sub": "synthetic-subject", "iat": 1000, "exp": 1300,
                        "jti": "synthetic-jti-0123456789"}, **claims))
    return f"{header}.{payload}.{b64(b'synthetic-signature-bytes-0123456789abcdef')}"


TOKEN = synthetic_jwt()
CODE = "Zm9vYmFyLXN5bnRoZXRpYy1hdXRoLWNvZGU"  # synthetic authorization code
REFRESH = "rt-c3ludGhldGljLXJlZnJlc2gtdG9rZW4tdmFsdWU"


@pytest.fixture(autouse=True)
def restore_hooks(monkeypatch):
    for name in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "DEBUG_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)


# --- secret matching -------------------------------------------------------------------------

HEADER, PAYLOAD, SIGNATURE = TOKEN.split(".")
LEAK_FORMS = {
    "full": TOKEN,
    "truncated-before-second-dot": TOKEN[:60],
    "first-16": TOKEN[:16],
    "middle-fragment": TOKEN[70:100],
    "payload-only": PAYLOAD,
    "signature-only": SIGNATURE,
    "altered-signature": f"{HEADER}.{PAYLOAD}.AAAA",
    "altered-signature-truncated": f"{HEADER}.{PAYLOAD}.AAAA"[:50],
    "bearer-truncated": "Authorization: Bearer " + TOKEN[:30],
    "code-query": "https://portal.example.test/callback?state=s&code=" + CODE,
    "code-url-encoded": "%3Fcode%3D" + CODE,
    "code-percent-quoted": quote("?code=" + CODE, safe=""),
    "refresh-truncated": REFRESH[:20],
    "standard-base64-form": TOKEN.translate(str.maketrans("-_", "+/"))[:40],
}


@pytest.mark.parametrize("form", sorted(LEAK_FORMS))
def test_secret_index_finds_partial_and_encoded_copies(form):
    index = tool.SecretIndex([TOKEN, CODE, REFRESH])
    text = "error: " + LEAK_FORMS[form] + " (end)"
    assert index.found_in(text)
    assert index.found_in_bytes(text.encode("utf-16-le"))
    assert index.found_in_bytes(text.encode("utf-16-be"))
    assert index.found_in_bytes(b"\x00\x01" + text.encode("utf-8") + b"\xff")


def test_secret_index_ignores_short_fragments_and_unrelated_text():
    index = tool.SecretIndex([TOKEN, CODE])
    assert not index.found_in("x " + TOKEN[:15] + " y")
    assert not index.found_in("status 401 expiresInSeconds 299 " + b64({"unrelated": "plain-value"}))
    assert not tool.SecretIndex().found_in(TOKEN)
    assert not tool.SecretIndex(["short"]).found_in("short short short")


# --- debug refusal ---------------------------------------------------------------------------

@pytest.mark.parametrize("env", [{"DEBUG": "*"}, {"DEBUG": "PW:*"}, {"DEBUG": "pw:api"}, {"DEBUG": "express,*"},
                                 {"debug": "*"}, {"PWDEBUG": ""}, {"PWDEBUG": "0"}, {"NODE_DEBUG": "http"},
                                 {"DEBUG_FILE": "out.log"}])
def test_debug_variables_refuse(env):
    assert tool.debug_refusal(env) is not None


@pytest.mark.parametrize("env", [{}, {"DEBUG": ""}, {"DEBUG": "  "}, {"PATH": "x", "PYTHONUTF8": "1"}])
def test_no_debug_variables_run(env):
    assert tool.debug_refusal(env) is None


@pytest.mark.parametrize("value", ["*", "PW:*", "pw:protocol"])
def test_main_refuses_debug_before_reading_anything(monkeypatch, tmp_path, capsys, value):
    monkeypatch.setenv("DEBUG", value)
    out = tmp_path / "out.json"
    rc = tool.main(["--portal", "https://portal.example.test", "--receipt", str(tmp_path / "missing.json"),
                    "--output", str(out)])
    assert rc == 2 and not out.exists()
    assert "REFUSED" in capsys.readouterr().out


@pytest.mark.parametrize("portal", ["http://portal.example.test", "https://portal.example.test/login",
                                    "https://portal.example.test/?x=1", "http://127.0.0.1:9"])
def test_main_refuses_non_origin_portal(tmp_path, portal):
    assert tool.main(["--portal", portal, "--receipt", str(tmp_path / "r.json"),
                      "--output", str(tmp_path / "o.json")]) == 2


# --- exact origins ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://portal.sv.lan/login", True),
    ("https://portal.sv.lan:443/", True),
    ("https://PORTAL.sv.lan/x", True),
    ("https://portal.sv.lan.evil/", False),
    ("https://portal.sv.lan.evil.example/login", False),
    ("https://portal.sv.lan@evil.example/", False),
    ("https://evil.example/?next=https://portal.sv.lan", False),
    ("http://portal.sv.lan/", False),
    ("https://portal.sv.lan:8443/", False),
    ("https://portal.sv.lan:99999/", False),
    ("about:blank", False),
])
def test_same_origin_is_exact(url, expected):
    assert tool.same_origin(url, "https://portal.sv.lan") is expected


# --- fixed error names -----------------------------------------------------------------------

class TimeoutError(Exception):  # noqa: A001 - same name as Playwright's, different module
    pass


class FakePlaywrightError(Exception):
    pass


FakePlaywrightError.__module__ = "playwright._impl._errors"


@pytest.mark.parametrize("exc,name", [
    (KeyboardInterrupt(), "interrupted"),
    (TimeoutError("Timeout 8000ms exceeded " + TOKEN), "timeout"),
    (builtins.TimeoutError(), "timeout"),
    (ssl.SSLError("bad " + TOKEN), "tls-error"),
    (urllib.error.URLError("https://portal/?code=" + CODE), "network-error"),
    (FileNotFoundError("missing"), "io-error"),
    (ValueError(TOKEN), "invalid-data"),
    (KeyError(TOKEN), "invalid-data"),
    (FakePlaywrightError("navigated to https://portal/callback?code=" + CODE), "browser-error"),
    (RuntimeError(TOKEN), "internal-error"),
])
def test_error_names_are_fixed(exc, name):
    assert tool.error_name(exc) == name


def write_receipt(tmp_path, issuer=ISSUER, config_issuer=None):
    path = tmp_path / "portal-idp-config.receipt.json"
    path.write_text(json.dumps({"issuer": issuer, "jwksKids": ["synthetic-kid"]}), encoding="utf-8")
    config = {"issuer": config_issuer or issuer, "clientId": "sv-portal"}
    (tmp_path / "auth-config.js").write_text("window.__SAINTVISION_CONFIG__ = " + json.dumps(config) + ";\n",
                                             encoding="utf-8")
    return path


def run_main(tmp_path, monkeypatch, behaviour):
    """main() with run() replaced; returns rc, everything printed and the written result."""
    def fake_run(args, receipt, secrets, state, say):
        secrets.add(TOKEN, CODE, REFRESH)
        state["stage"] = "login"
        return behaviour()
    monkeypatch.setattr(tool, "run", fake_run)
    out = tmp_path / "result.json"
    rc = tool.main(["--portal", "https://portal.example.test", "--receipt", str(write_receipt(tmp_path)),
                    "--output", str(out)])
    return rc, out.read_text(encoding="utf-8") if out.exists() else ""


def leaky_exception():
    raise RuntimeError("upstream refused Authorization: Bearer " + TOKEN + " | head " + TOKEN[:40]
                       + " | payload " + PAYLOAD + " | url " + quote("?code=" + CODE) + " | refresh " + REFRESH[:24])


@pytest.mark.parametrize("raiser,name", [
    (leaky_exception, "internal-error"),
    (lambda: (_ for _ in ()).throw(TimeoutError("waiting for https://portal/callback?code=" + CODE)), "timeout"),
    (lambda: (_ for _ in ()).throw(KeyboardInterrupt()), "interrupted"),
    (lambda: (_ for _ in ()).throw(FakePlaywrightError("token " + TOKEN[:50])), "browser-error"),
])
def test_exception_with_secret_comes_out_as_fixed_name_only(tmp_path, monkeypatch, capsys, raiser, name):
    rc, written = run_main(tmp_path, monkeypatch, raiser)
    printed = capsys.readouterr()
    assert rc == 1
    result = json.loads(written)
    assert result["error"] == {"name": name, "stage": "login"} and result["status"] == "FAIL"
    index = tool.SecretIndex([TOKEN, CODE, REFRESH])
    for text in (written, printed.out, printed.err):
        assert not index.found_in(text)
        assert "upstream" not in text and "eyJ" not in text and "code=" not in text


def test_foreign_text_in_result_is_refused(tmp_path, monkeypatch, capsys):
    rc, written = run_main(tmp_path, monkeypatch, lambda: {"steps": {"login": {"tokenStatus": 200,
                                                                               "note": "Bearer " + TOKEN[:30]}}})
    printed = capsys.readouterr()
    assert rc == 1
    assert json.loads(written)["error"] == {"name": "output-not-allowlisted", "stage": "output"}
    assert not tool.SecretIndex([TOKEN]).found_in(written + printed.out + printed.err)


@pytest.mark.parametrize("content,name", [(None, "io-error"), ("{not json " + TOKEN, "invalid-data"),
                                          (json.dumps({"issuer": "http://idp", "jwksKids": []}), "invalid-data"),
                                          (json.dumps({"issuer": ISSUER}), "invalid-data"),
                                          ("other-issuer", "invalid-data"), ("no-config", "io-error"),
                                          ("bad-config", "invalid-data")])
def test_receipt_errors_are_reported_by_name(tmp_path, capsys, content, name):
    receipt = tmp_path / "receipt.json"
    if content == "other-issuer":
        receipt = write_receipt(tmp_path, config_issuer="https://other.example.test/realms/x")
    elif content in ("no-config", "bad-config"):
        receipt = write_receipt(tmp_path)
        if content == "no-config":
            (tmp_path / "auth-config.js").unlink()
        else:
            (tmp_path / "auth-config.js").write_text("alert(" + TOKEN + ")", encoding="utf-8")
    elif content is not None:
        receipt.write_text(content, encoding="utf-8")
    out = tmp_path / "result.json"
    rc = tool.main(["--portal", "https://portal.example.test", "--receipt", str(receipt), "--output", str(out)])
    printed = capsys.readouterr()
    assert rc == 1
    assert json.loads(out.read_text(encoding="utf-8"))["error"] == {"name": name, "stage": "receipt"}
    assert "Traceback" not in printed.err and TOKEN[:20] not in printed.out + printed.err


def test_escaping_errors_print_fixed_name_only(capsys):
    tool._quiet_hooks()
    sys.excepthook(RuntimeError, RuntimeError("Bearer " + TOKEN), None)
    err = capsys.readouterr().err
    assert err == "ERROR: internal-error\n"


def test_only_own_values():
    assert tool.only_own_values({"status": "PASS", "steps": {"login": {"tokenStatus": 200, "x": None, "y": 1.5}},
                                 "error": {"name": "timeout", "stage": "login"}, "portal": "https://p.example"})
    assert not tool.only_own_values({"steps": {"login": {"note": "anything"}}})
    assert not tool.only_own_values({"error": {"name": "Timeout 8000ms exceeded", "stage": "login"}})


# --- verdict ---------------------------------------------------------------------------------

def logged_in():
    return {"tokenStatus": 200, "loggedInUi": True, "issMatchesReceipt": True, "kidInReceipt": True,
            "api": {"status": 200}}


def full_result(**logout):
    base_logout = {"idpLogoutStatus": 302, "clientIdSent": True, "postLogoutRedirectIsPortal": True,
                   "backAtPortalLogin": True, "backButtonShowsNoSession": True}
    base_logout.update(logout)
    return {"steps": {"login": dict(logged_in(), alteredSignatureStatus=401), "logout": base_logout,
                      "relogin": logged_in(), "expiry": {"expiredScreen": True, "loggedOutUi": True,
                                                         "expiredTokenStatus": 401},
                      "relogin-after-expiry": dict(logged_in(), expiresAtAdvanced=True)}}


def test_verdict_all_pass():
    assert all(tool.verdict(full_result()).values())


@pytest.mark.parametrize("logout", [{"idpLogoutStatus": 400}, {"idpLogoutStatus": None},
                                    {"backAtPortalLogin": False}, {"clientIdSent": False},
                                    {"postLogoutRedirectIsPortal": False}])
def test_verdict_logout_fails(logout):
    assert tool.verdict(full_result(**logout))["logout"] is False


def test_verdict_back_button():
    assert tool.verdict(full_result(backButtonShowsNoSession=False))["backButtonShowsNoSession"] is False


def test_verdict_missing_steps_fail():
    checks = tool.verdict({"steps": {"login": dict(logged_in(), alteredSignatureStatus=401)}})
    assert checks["login"] and not checks["logout"] and not checks["reLogin"] and not checks["reLoginAfterExpiry"]
