"""Acceptance tool: fixed-name errors, debug refusal, exact origins, secret matching (synthetic values only)."""
from __future__ import annotations

import base64
import builtins
import contextlib
import ctypes
import json
import logging
import os
from pathlib import Path
import ssl
import stat
import subprocess
import sys
import threading
import types
import urllib.error
from urllib.parse import quote
import warnings

import pytest

from tools import verify_portal_login_acceptance as tool

ROOT = Path(__file__).resolve().parents[1]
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
    for name in ("DEBUG", "DEBUGP", "PWDEBUG", "PWDEBUGIMPL", "NODE_DEBUG", "NODE_DEBUG_NATIVE",
                 "DEBUG_FILE", "SSLKEYLOGFILE", "NODE_OPTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(warnings, "showwarning", warnings.showwarning)
    monkeypatch.setattr(logging, "raiseExceptions", logging.raiseExceptions)
    monkeypatch.setattr(logging.root.manager, "disable", logging.root.manager.disable)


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


# --- hardening regressions (fail on 1d02b390, pass after hardening) --------------------------

@pytest.mark.parametrize("env", [
    {"DEBUGP": ""},
    {"DEBUGP": "1"},
    {"PWDEBUGIMPL": ""},
    {"NODE_DEBUG_NATIVE": "http"},
    {"DEBUG_FILE": "   "},
    {"SSLKEYLOGFILE": "keys.log"},
    {"NODE_OPTIONS": "--inspect"},
    {"PLAYWRIGHT_DEBUG_CUSTOM": "1"},
])
def test_additional_debug_and_keylog_variables_refuse(env):
    assert tool.debug_refusal(env) is not None


def test_child_env_uses_strict_allowlist():
    raw = {
        "PATH": "/usr/bin",
        "TEMP": "/tmp/tool",
        "SYSTEMROOT": "C:\\Windows",
        "DISPLAY": ":0",
        "DEBUGP": "1",
        "DEBUG": "*",
        "SSLKEYLOGFILE": "/tmp/keys",
        "NODE_OPTIONS": "--inspect",
        "CHROME_LOG_FILE": "/tmp/chrome.log",
        "UNKNOWN_DEBUG_FLAG": "1",
        "MY_SECRET_TOKEN": TOKEN,
    }
    child = tool.build_child_env(raw)
    assert set(child) == {"PATH", "TEMP", "SYSTEMROOT", "DISPLAY"}


@contextlib.contextmanager
def _stub_playwright_driver_modules(monkeypatch):
    """Install minimal Playwright driver/transport module stubs when Playwright is absent."""
    r_fd, w_fd = os.pipe()
    w_closed = False

    def close_write():
        nonlocal w_closed
        if not w_closed:
            os.close(w_fd)
            w_closed = True

    pw_root = types.ModuleType("playwright")
    pw_root.__path__ = []
    pw_impl = types.ModuleType("playwright._impl")
    pw_impl.__path__ = []
    pw_driver = types.ModuleType("playwright._impl._driver")
    pw_transport = types.ModuleType("playwright._impl._transport")
    pw_repo_version = types.ModuleType("playwright._repo_version")

    def leaking_driver_env() -> dict[str, str]:
        return dict(os.environ)

    def raw_stderr_fileno() -> int:
        return w_fd

    pw_driver.get_driver_env = leaking_driver_env
    pw_transport.get_driver_env = leaking_driver_env
    pw_transport._get_stderr_fileno = raw_stderr_fileno
    pw_repo_version.version = "0.0.0-stub"

    pw_root._impl = pw_impl
    pw_root._repo_version = pw_repo_version
    pw_impl._driver = pw_driver
    pw_impl._transport = pw_transport

    for name, mod in (
        ("playwright", pw_root),
        ("playwright._impl", pw_impl),
        ("playwright._impl._driver", pw_driver),
        ("playwright._impl._transport", pw_transport),
        ("playwright._repo_version", pw_repo_version),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    try:
        yield pw_driver, pw_transport, pw_repo_version.version, r_fd, w_fd, close_write
    finally:
        close_write()
        os.close(r_fd)


def _assert_is_null_device(fd: int) -> None:
    if os.name == "nt":
        import msvcrt  # noqa: PLC0415

        handle = msvcrt.get_osfhandle(fd)
        assert ctypes.windll.kernel32.GetFileType(handle) == 2  # FILE_TYPE_CHAR
        buf = ctypes.create_string_buffer(1024)
        ret_len = ctypes.c_ulong(0)
        status = ctypes.windll.ntdll.NtQueryObject(
            ctypes.c_void_p(handle), 1, buf, len(buf), ctypes.byref(ret_len)
        )
        assert status == 0
        length = ctypes.c_ushort.from_buffer(buf, 0).value
        ptr_offset = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
        buf_ptr = ctypes.c_void_p.from_buffer(buf, ptr_offset).value
        assert buf_ptr and length
        assert ctypes.wstring_at(buf_ptr, length // 2).lower() == r"\device\null"
    else:
        devnull_stat = os.stat(os.devnull)
        fd_stat = os.fstat(fd)
        assert stat.S_ISCHR(fd_stat.st_mode)
        assert fd_stat.st_rdev == devnull_stat.st_rdev
        assert (fd_stat.st_dev, fd_stat.st_ino) == (devnull_stat.st_dev, devnull_stat.st_ino)


def _import_playwright_driver_modules():
    """Return real Playwright driver modules, or None only when top-level ``playwright`` is absent."""
    try:
        import playwright  # noqa: F401, PLC0415
    except ModuleNotFoundError as exc:
        if exc.name == "playwright":
            return None
        raise
    from playwright._impl import _driver as pw_driver  # noqa: PLC0415
    from playwright._impl import _transport as pw_transport  # noqa: PLC0415
    from playwright._repo_version import version as pw_version  # noqa: PLC0415
    return pw_driver, pw_transport, pw_version


def _assert_isolated_driver_runtime(monkeypatch, pw_driver, pw_transport, expected_version: str,
                                    *, pipe_fds=None) -> None:
    monkeypatch.setenv("DEBUGP", "1")
    monkeypatch.setenv("UNRELATED_SECRET", TOKEN)
    orig_driver_fn = pw_driver.get_driver_env
    orig_transport_fn = pw_transport.get_driver_env
    orig_stderr_fn = pw_transport._get_stderr_fileno
    child = {"PATH": "/usr/bin", "TEMP": "/tmp/x"}

    with tool._isolated_driver_runtime(child):
        drv_env = pw_driver.get_driver_env()
        tr_env = pw_transport.get_driver_env()
        assert drv_env == tr_env
        assert "DEBUGP" not in drv_env and "UNRELATED_SECRET" not in drv_env
        assert drv_env["PATH"] == "/usr/bin" and drv_env["TEMP"] == "/tmp/x"
        assert drv_env["PW_LANG_NAME"] == "python"
        assert drv_env["PW_LANG_NAME_VERSION"] == f"{sys.version_info.major}.{sys.version_info.minor}"
        assert drv_env["PW_CLI_DISPLAY_VERSION"] == expected_version
        fd = pw_transport._get_stderr_fileno()
        assert isinstance(fd, int) and fd >= 0
        _assert_is_null_device(fd)
        assert os.write(fd, b"secret-probe") == len(b"secret-probe")
        if pipe_fds is not None:
            _r_fd, w_fd, _close_write = pipe_fds
            assert fd != w_fd
        if hasattr(sys.stderr, "fileno"):
            try:
                assert fd != sys.stderr.fileno()
            except OSError:
                pass

    assert pw_driver.get_driver_env is orig_driver_fn
    assert pw_transport.get_driver_env is orig_transport_fn
    assert pw_transport._get_stderr_fileno is orig_stderr_fn
    with pytest.raises(OSError):
        os.fstat(fd)
    if pipe_fds is not None:
        r_fd, w_fd, close_write = pipe_fds
        assert pw_transport._get_stderr_fileno() == w_fd
        os.write(w_fd, b"after-exit")
        close_write()
        assert os.read(r_fd, 64) == b"after-exit"


def test_isolated_driver_runtime_restricts_env_and_silences_stderr(monkeypatch):
    loaded = _import_playwright_driver_modules()
    if loaded is None:
        with _stub_playwright_driver_modules(monkeypatch) as (pw_driver, pw_transport, pw_version, r_fd, w_fd, close_w):
            _assert_isolated_driver_runtime(monkeypatch, pw_driver, pw_transport, pw_version,
                                            pipe_fds=(r_fd, w_fd, close_w))
        return

    pw_driver, pw_transport, pw_version = loaded
    _assert_isolated_driver_runtime(monkeypatch, pw_driver, pw_transport, pw_version)


def test_isolated_driver_runtime_restricts_env_and_silences_stderr_without_playwright(monkeypatch):
    with _stub_playwright_driver_modules(monkeypatch) as (pw_driver, pw_transport, pw_version, r_fd, w_fd, close_w):
        _assert_isolated_driver_runtime(monkeypatch, pw_driver, pw_transport, pw_version,
                                        pipe_fds=(r_fd, w_fd, close_w))


def test_isolated_driver_runtime_fails_when_playwright_exists_but_repo_version_missing(monkeypatch):
    if _import_playwright_driver_modules() is None:
        with _stub_playwright_driver_modules(monkeypatch):
            monkeypatch.setitem(sys.modules, "playwright._repo_version", None)
            with pytest.raises(ModuleNotFoundError, match="_repo_version"):
                test_isolated_driver_runtime_restricts_env_and_silences_stderr(monkeypatch)
        return

    monkeypatch.setitem(sys.modules, "playwright._repo_version", None)
    with pytest.raises(ModuleNotFoundError, match="_repo_version"):
        test_isolated_driver_runtime_restricts_env_and_silences_stderr(monkeypatch)


def test_isolated_driver_runtime_requires_playwright_when_absent(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    for name in ("playwright._impl", "playwright._impl._driver", "playwright._impl._transport",
                 "playwright._repo_version"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    with pytest.raises(ModuleNotFoundError, match="playwright"):
        with tool._isolated_driver_runtime({"PATH": "/usr/bin"}):
            pass


def test_argparse_error_does_not_echo_raw_arguments(tmp_path, capsys):
    rc = tool.main(["--portal", "https://portal.example.test", "--receipt", str(tmp_path / "r.json"),
                    "--output", str(tmp_path / "o.json"), "--unknown=" + TOKEN])
    printed = capsys.readouterr()
    assert rc == 2
    assert printed.err == ""
    assert json.loads(printed.out) == {"status": "FAIL", "error": {"name": "invalid-arguments", "stage": "start"}}
    assert not tool.SecretIndex([TOKEN]).found_in(printed.out + printed.err)


def test_import_error_during_receipt_load_prints_fixed_name_only(tmp_path, monkeypatch, capsys):
    def broken_import():
        raise ImportError("cannot import module with " + TOKEN)

    monkeypatch.setattr(tool, "_load_renderer", broken_import)
    out = tmp_path / "result.json"
    rc = tool.main(["--portal", "https://portal.example.test", "--receipt", str(write_receipt(tmp_path)),
                    "--output", str(out)])
    printed = capsys.readouterr()
    assert rc == 1
    written = out.read_text(encoding="utf-8")
    assert json.loads(written)["error"] == {"name": "import-error", "stage": "receipt"}
    assert "Traceback" not in printed.err
    assert not tool.SecretIndex([TOKEN]).found_in(written + printed.out + printed.err)


def test_quiet_hooks_suppresses_warnings(capsys):
    seen: list[str] = []
    warnings.showwarning = lambda msg, *_a, **_kw: seen.append(str(msg))
    tool._quiet_hooks()
    warnings.warn("secret warning " + TOKEN, UserWarning, stacklevel=1)
    assert seen == [] and capsys.readouterr().err == ""


def test_result_key_allowlist_and_nested_free_text_rejected(tmp_path, monkeypatch, capsys):
    assert not tool.only_own_values({"steps": {"login": {"portal": "Bearer " + TOKEN}}})
    assert not tool.only_allowlisted_result({"steps": {"login": {TOKEN: 200}}})
    assert not tool.only_allowlisted_result({"steps": {"login": {"unexpectedKey": 200}}})
    assert tool.only_allowlisted_result({"status": "PASS", "steps": {"login": {"tokenStatus": 200}},
                                         "error": None, "checks": {"login": True},
                                         "boundary": {"credentialExported": False, "childEnvAllowlisted": True},
                                         "portal": "https://portal.example.test"})

    rc, written = run_main(tmp_path, monkeypatch, lambda: {"steps": {"login": {TOKEN: 200}}})
    printed = capsys.readouterr()
    assert rc == 1
    assert json.loads(written)["error"] == {"name": "output-not-allowlisted", "stage": "output"}
    assert not tool.SecretIndex([TOKEN]).found_in(written + printed.out + printed.err)


@pytest.mark.parametrize("portal", [
    "https://user:FakePass1234567890@portal.example.test",
    "https://portal.example.test:0/",
])
def test_main_refuses_portal_with_userinfo_or_port_zero(tmp_path, portal):
    out = tmp_path / "out.json"
    rc = tool.main(["--portal", portal, "--receipt", str(tmp_path / "r.json"), "--output", str(out)])
    assert rc == 2 and not out.exists()


@pytest.mark.parametrize("url,origin", [
    ("https://portal.sv.lan:0/", "https://portal.sv.lan"),
    ("https://user:pass@portal.sv.lan/", "https://portal.sv.lan"),
    ("ftp://portal.sv.lan/", "ftp://portal.sv.lan"),
])
def test_same_origin_rejects_port_zero_userinfo_and_non_http(url, origin):
    assert tool.same_origin(url, origin) is False


def test_secret_index_finds_lowercase_percent_encoded():
    dense = "a-b_c-d_e-f_g-h_i-j_k-l_m-n_o-p"
    index = tool.SecretIndex([dense])
    std = dense.translate(str.maketrans("-_", "+/"))
    lower_pct = tool._lower_pct(quote(std, safe=""))
    assert "%2b" in lower_pct and "%2f" in lower_pct
    assert index.found_in("query=" + lower_pct)


class _FakeLocator:
    def __init__(self, count_fn):
        self._count_fn = count_fn

    def count(self) -> int:
        return self._count_fn()


PORTAL, ISSUER = "https://portal.sv.lan", "https://idp.sv.lan/realms/saintvision"
OLD, CONFIRM, NEW = PORTAL + "/studio", ISSUER + "/protocol/openid-connect/logout", PORTAL + "/"


class _FakeTab:
    """A tab's history; also its own CDP session. ``on_back`` may change what a step back does."""

    def __init__(self, *entries: str, on_back=None):
        self.entries, self.index, self._on_back = list(entries), len(entries) - 1, on_back

    @property
    def url(self) -> str:
        return self.entries[self.index]

    def send(self, method: str) -> dict:
        assert method == "Page.getNavigationHistory"
        return {"currentIndex": self.index}

    def go_back(self, wait_until="load", timeout=30000):
        if self._on_back:
            return self._on_back(self)
        self.index -= 1
        return object()

    def wait_for_timeout(self, _ms: int):
        pass


def _back(tab: _FakeTab, *, logout: int = 0, login: int = 1, before: int = 0) -> bool:
    return tool.check_back_button(tab, tab, PORTAL, ISSUER, before, _FakeLocator(lambda: logout),
                                  _FakeLocator(lambda: login))


@pytest.mark.parametrize("entries", [(OLD, NEW), (OLD, CONFIRM, NEW), (OLD, CONFIRM, CONFIRM, NEW)])
def test_back_button_passes_when_the_old_portal_page_shows_the_login_screen(entries):
    assert _back(_FakeTab(*entries)) is True


@pytest.mark.parametrize("entries", [(OLD, NEW), (OLD, CONFIRM, NEW)])
def test_back_button_fails_when_the_session_comes_back(entries):
    assert _back(_FakeTab(*entries), logout=1, login=0) is False
    assert _back(_FakeTab(*entries), logout=1, login=1) is False
    assert _back(_FakeTab(*entries), logout=0, login=0) is False


def test_back_button_fails_on_exceptions_and_when_the_old_page_is_not_reached():
    def aborted(_tab):
        raise RuntimeError("navigation aborted")

    def aborted_at_confirm(tab):
        if tab.index == 1:
            raise RuntimeError("navigation aborted")
        tab.index -= 1

    def bounced(tab):  # the IdP page sends the browser forward again
        tab.entries[tab.index - 1:] = [CONFIRM, NEW]

    assert _back(_FakeTab(OLD, NEW, on_back=aborted)) is False
    assert _back(_FakeTab(OLD, CONFIRM, NEW, on_back=aborted_at_confirm)) is False
    assert _back(_FakeTab(OLD, NEW, on_back=lambda _tab: None)) is False
    assert _back(_FakeTab(OLD, CONFIRM, NEW, on_back=bounced)) is False
    assert _back(_FakeTab(CONFIRM, NEW)) is False  # the old portal address now shows the IdP page
    assert _back(_FakeTab(OLD, "https://other.example.test/", NEW)) is False
    assert _back(_FakeTab(OLD, *[CONFIRM] * tool.MAX_BACK_STEPS, NEW)) is False
    assert _back(_FakeTab(NEW)) is False  # nothing to go back to


# --- log records -----------------------------------------------------------------------------

UNRETRIEVED = """
import asyncio, gc, sys
sys.path.insert(0, sys.argv[1])
from tools import verify_portal_login_acceptance as tool
token = sys.stdin.read()
def run(*_args):
    async def lose():
        future = asyncio.get_running_loop().create_future()
        future.set_exception(RuntimeError("navigated to https://portal.example.test/callback?code=" + token))
        del future
        gc.collect()
    asyncio.run(lose())
    import logging
    logging.getLogger("playwright").critical("RECV> %s", token)
    logging.getLogger("broken").error("%d", token)
    raise RuntimeError("Bearer " + token)
if sys.argv[2] == "quiet":
    tool.run = run
    raise SystemExit(tool.main(sys.argv[3:]))
run()
"""


@pytest.mark.parametrize("mode", ["control", "quiet"])
def test_log_records_never_print_an_exception_holding_a_token(tmp_path, mode):
    out = tmp_path / "result.json"
    proc = subprocess.run([sys.executable, "-c", UNRETRIEVED, str(ROOT), mode,
                           "--portal", "https://portal.example.test", "--receipt", str(write_receipt(tmp_path)),
                           "--output", str(out)], input=TOKEN, capture_output=True, text=True, encoding="utf-8",
                          env=tool.build_child_env(os.environ), timeout=60)
    leaked = tool.SecretIndex([TOKEN]).found_in(proc.stdout + proc.stderr)
    if mode == "control":  # without the tool's hooks the same exceptions do print the token
        assert leaked and "Future exception was never retrieved" in proc.stderr
        return
    assert proc.returncode == 1 and proc.stderr == "" and not leaked
    written = out.read_text(encoding="utf-8")
    assert json.loads(written)["error"] == {"name": "internal-error", "stage": "receipt"}
    assert not tool.SecretIndex([TOKEN]).found_in(written)
