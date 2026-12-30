"""Renderer for the portal's deploy-time IdP files (synthetic IdP values only)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tools import render_portal_idp_config as renderer

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_TEXT = (ROOT / "deploy/intranet/portal/security-headers.conf").read_bytes().decode("utf-8")
ISSUER = renderer.template_defaults()["issuer"]
OTHER_ISSUER = "https://login.example.test/realms/saintvision"


def jwk(kid: str, n: str = "synthetic-modulus", **extra) -> dict:
    return dict({"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256", "n": n, "e": "AQAB"}, **extra)


def discovery(issuer: str = ISSUER, **overrides) -> dict:
    base = issuer + "/protocol/openid-connect"
    doc = {"issuer": issuer, "authorization_endpoint": base + "/auth", "token_endpoint": base + "/token",
           "end_session_endpoint": base + "/logout", "jwks_uri": base + "/certs",
           "code_challenge_methods_supported": ["plain", "S256"],
           "id_token_signing_alg_values_supported": ["PS256", "RS256"]}
    doc.update(overrides)
    return doc


LIVE = {"keys": [jwk("sig-b", "modulus-b", x5c=["c3ludGhldGlj"], x5t="dA"),
                 jwk("enc-a", "modulus-enc", use="enc", alg="RSA-OAEP"),
                 jwk("sig-a", "modulus-a")]}


def render(profile="cutover", **kw):
    kw.setdefault("discovery", discovery(kw.get("issuer") or ISSUER))
    kw.setdefault("live_jwks", LIVE)
    return renderer.render(profile, **kw)


def config_of(files: dict) -> dict:
    return renderer.read_auth_config(files["auth-config.js"])


# -- issuer and discovery -------------------------------------------------------------------------

def test_default_issuer_and_redirect_come_from_the_repository_template():
    files = render()
    config = config_of(files)
    defaults = renderer.template_defaults()
    assert config["issuer"] == defaults["issuer"] == ISSUER
    assert config["redirectUri"] == defaults["redirectUri"]
    assert (config["clientId"], config["scope"]) == ("sv-portal", "openid inv.api")
    # The template already allows the template issuer's origin, so the CSP file is unchanged.
    assert files["security-headers.conf"] == TEMPLATE_TEXT


def test_profile_issuer_must_be_the_issuer_the_idp_signs():
    # The browser address and the signed iss are one value in the portal; a profile that sends the
    # browser to another address than the advertised issuer cannot log in and is not rendered.
    with pytest.raises(renderer.ConfigError, match="advertises issuer"):
        renderer.render("rollback", discovery=discovery(ISSUER), live_jwks=LIVE,
                        issuer="https://127.0.0.1:9443/realms/saintvision")
    with pytest.raises(renderer.ConfigError, match="advertises issuer"):
        renderer.render("rollback", discovery=discovery(ISSUER + "/"), live_jwks=LIVE)


@pytest.mark.parametrize("field", ["authorization_endpoint", "token_endpoint", "end_session_endpoint", "jwks_uri"])
def test_advertised_endpoints_must_be_the_ones_the_portal_derives(field):
    moved = discovery(**{field: "https://other.example.test/realms/saintvision/protocol/openid-connect/x"})
    with pytest.raises(renderer.ConfigError, match=field):
        render(discovery=moved)


def test_pkce_s256_and_a_supported_signature_algorithm_are_required():
    with pytest.raises(renderer.ConfigError, match="S256"):
        render(discovery=discovery(code_challenge_methods_supported=["plain"]))
    with pytest.raises(renderer.ConfigError, match="verifies only"):
        render(discovery=discovery(id_token_signing_alg_values_supported=["PS256", "HS256"]))


@pytest.mark.parametrize("issuer", ["http://login.example.test/realms/saintvision",
                                    "https://login.example.test",
                                    "https://login.example.test/realms/a/b",
                                    "https://*.example.test/realms/saintvision",
                                    "https://user@login.example.test/realms/saintvision",
                                    "https://login.example.test/realms/saintvision?x=1"])
def test_issuer_shape_is_refused(issuer):
    with pytest.raises(renderer.ConfigError):
        render(issuer=issuer, discovery=discovery(issuer))


# -- embedded keys versus the IdP's current keys --------------------------------------------------

def test_embedded_keys_are_exactly_the_live_signing_keys():
    keys = config_of(render())["jwks"]["keys"]
    assert [k["kid"] for k in keys] == ["sig-a", "sig-b"]
    assert all(set(k) == {"kty", "kid", "use", "alg", "n", "e"} for k in keys)
    assert {k["kid"]: k["n"] for k in keys} == {"sig-a": "modulus-a", "sig-b": "modulus-b"}


def test_matching_expected_keys_are_accepted_in_any_order_and_form():
    expected = {"keys": [jwk("sig-a", "modulus-a"), {k: v for k, v in jwk("sig-b", "modulus-b").items() if k != "use"}]}
    assert config_of(render(expected_jwks=expected))["jwks"]["keys"] == config_of(render())["jwks"]["keys"]


@pytest.mark.parametrize("expected, reason", [
    ({"keys": [jwk("old-kid", "modulus-old")]}, "missing \\['sig-a', 'sig-b'\\], not served \\['old-kid'\\]"),
    ({"keys": [jwk("sig-a", "modulus-a"), jwk("sig-b", "modulus-rotated")]}, "different key material \\['sig-b'\\]"),
    ({"keys": [jwk("sig-a", "modulus-a")]}, "missing \\['sig-b'\\]"),
    ({"keys": [jwk("sig-a", "modulus-a"), jwk("sig-b", "modulus-b"), jwk("sig-c", "modulus-c")]}, "not served \\['sig-c'\\]"),
])
def test_keys_that_differ_from_the_idp_are_refused_at_render_time(expected, reason):
    with pytest.raises(renderer.ConfigError, match=reason):
        render(expected_jwks=expected)


def test_live_jwks_needs_a_supported_signing_key_and_only_public_members():
    with pytest.raises(renderer.ConfigError, match="no RS256/ES256 signing key"):
        render(live_jwks={"keys": [jwk("enc", use="enc", alg="RSA-OAEP")]})
    with pytest.raises(renderer.ConfigError, match="private members"):
        render(live_jwks={"keys": [jwk("sig", d="secret")]})
    with pytest.raises(renderer.ConfigError, match="duplicate signing kid"):
        render(live_jwks={"keys": [jwk("sig", "m1"), jwk("sig", "m2")]})
    with pytest.raises(renderer.ConfigError, match="complete RSA or EC public key"):
        render(live_jwks={"keys": [{"kty": "RSA", "kid": "sig", "n": "m"}]})
    ec = {"kty": "EC", "kid": "ec", "crv": "P-256", "x": "x-coord", "y": "y-coord", "alg": "ES256"}
    keys = config_of(render(live_jwks={"keys": [ec]}))["jwks"]["keys"]
    assert keys == [{"kty": "EC", "kid": "ec", "use": "sig", "alg": "ES256", "crv": "P-256", "x": "x-coord", "y": "y-coord"}]


# -- CSP ------------------------------------------------------------------------------------------

def test_another_issuer_changes_only_the_connect_src_origin():
    files = render(issuer=OTHER_ISSUER, discovery=discovery(OTHER_ISSUER))
    assert renderer.csp_connect_src(files["security-headers.conf"]) == ["'self'", "https://login.example.test"]
    old_lines = TEMPLATE_TEXT.splitlines()
    new_lines = files["security-headers.conf"].splitlines()
    changed = [(a, b) for a, b in zip(old_lines, new_lines) if a != b]
    assert len(old_lines) == len(new_lines) and len(changed) == 1
    assert changed[0][1] == changed[0][0].replace("connect-src 'self' https://idp.sv.lan;",
                                                  "connect-src 'self' https://login.example.test;")


@pytest.mark.parametrize("csp, reason", [
    ("default-src 'self'; connect-src 'self' https://a.example.test; CONNECT-SRC 'self' https://b.example.test;", "repeats"),
    ("default-src 'self'; connect-src 'self' https://a.example.test https://b.example.test;", "'self' plus one origin"),
    ("default-src 'self'; connect-src 'self' https:;", "https with a host"),
    ("default-src 'self'; connect-src *;", "'self' plus one origin"),
    ("default-src 'self';", "exactly one connect-src"),
])
def test_template_csp_shapes_are_refused(csp, reason):
    template = TEMPLATE_TEXT.replace(renderer.CSP_LINE.search(TEMPLATE_TEXT).group(2), csp)
    with pytest.raises(renderer.ConfigError, match=reason):
        render(template_text=template)


def test_directive_names_are_compared_case_insensitively():
    template = TEMPLATE_TEXT.replace("connect-src 'self'", "Connect-Src 'self'")
    files = render(issuer=OTHER_ISSUER, discovery=discovery(OTHER_ISSUER), template_text=template)
    assert renderer.csp_connect_src(files["security-headers.conf"]) == ["'self'", "https://login.example.test"]


@pytest.mark.parametrize("redirect", ["http://portal.example.test/callback", "https://portal.example.test/other",
                                      "https://portal.example.test/callback#x", "https://portal.example.test/callback?x=1"])
def test_redirect_uri_shape_is_refused(redirect):
    with pytest.raises(renderer.ConfigError):
        render(redirect_uri=redirect)


# -- CLI and the deploy-folder check --------------------------------------------------------------

def _write(path: Path, value) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def cli_render(tmp_path: Path, name: str, issuer: str = ISSUER, live=LIVE, profile="cutover", extra=()) -> tuple[int, Path]:
    out = tmp_path / name
    rc = renderer.main(["render", "--profile", profile,
                        "--discovery-file", str(_write(tmp_path / f"{name}-discovery.json", discovery(issuer))),
                        "--live-jwks-file", str(_write(tmp_path / f"{name}-certs.json", live)),
                        "--issuer", issuer, "--redirect-uri", "https://portal.example.test/callback",
                        "--out-dir", str(out), *extra])
    return rc, out


def test_cli_render_writes_files_and_a_receipt_without_key_material(tmp_path, capsys):
    rc, out = cli_render(tmp_path, "a")
    assert rc == 0
    receipt = json.loads((out / renderer.RECEIPT_NAME).read_text(encoding="utf-8"))
    assert receipt["profile"] == "cutover" and receipt["issuer"] == ISSUER
    assert receipt["connectSrc"] == "'self' https://idp.sv.lan"
    assert receipt["jwksKids"] == ["sig-a", "sig-b"]
    assert "modulus" not in json.dumps(receipt)
    assert renderer.check_dir(out, discovery(), LIVE)["checkedAgainstLiveIdp"] is True
    capsys.readouterr()


def test_cli_refuses_a_non_empty_out_dir_and_unknown_site_keys(tmp_path, capsys):
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("x")
    assert cli_render(tmp_path, "busy")[0] == 2
    site = _write(tmp_path / "site.json", {"issuer": ISSUER, "jwks": {}})
    assert cli_render(tmp_path, "b", extra=("--site-file", str(site)))[0] == 2
    assert "REFUSED" in capsys.readouterr().err


def test_cli_refuses_expected_keys_that_differ_from_the_idp(tmp_path, capsys):
    stale = _write(tmp_path / "stale.json", {"keys": [jwk("sig-a", "modulus-a"), jwk("sig-b", "modulus-old")]})
    rc, out = cli_render(tmp_path, "c", extra=("--jwks-file", str(stale)))
    assert rc == 2 and not out.exists()
    assert "different key material ['sig-b']" in capsys.readouterr().err


def test_check_refuses_files_from_different_renders(tmp_path, capsys):
    _, a = cli_render(tmp_path, "a")
    _, b = cli_render(tmp_path, "b", issuer=OTHER_ISSUER)
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    (mixed / "auth-config.js").write_bytes((a / "auth-config.js").read_bytes())
    (mixed / "security-headers.conf").write_bytes((b / "security-headers.conf").read_bytes())
    (mixed / renderer.RECEIPT_NAME).write_bytes((a / renderer.RECEIPT_NAME).read_bytes())
    with pytest.raises(renderer.ConfigError, match="security-headers.conf does not match the receipt"):
        renderer.check_dir(mixed)
    # Even with a receipt rewritten to match both files, the CSP must belong to the issuer.
    receipt = json.loads((a / renderer.RECEIPT_NAME).read_text(encoding="utf-8"))
    receipt["files"]["security-headers.conf"] = json.loads((b / renderer.RECEIPT_NAME).read_text(encoding="utf-8"))["files"]["security-headers.conf"]
    _write(mixed / renderer.RECEIPT_NAME, receipt)
    with pytest.raises(renderer.ConfigError, match="does not match issuer origin"):
        renderer.check_dir(mixed)
    assert renderer.main(["check", "--dir", str(mixed)]) == 2
    capsys.readouterr()


def test_check_refuses_an_idp_that_rotated_keys_or_changed_issuer(tmp_path, capsys):
    _, out = cli_render(tmp_path, "a")
    rotated = copy.deepcopy(LIVE)
    rotated["keys"][0]["n"] = "modulus-after-rotation"
    with pytest.raises(renderer.ConfigError, match="different key material \\['sig-b'\\]"):
        renderer.check_dir(out, discovery(), rotated)
    with pytest.raises(renderer.ConfigError, match="advertises issuer"):
        renderer.check_dir(out, discovery(OTHER_ISSUER), LIVE)
    with pytest.raises(renderer.ConfigError, match="both"):
        renderer.check_dir(out, discovery(), None)
    assert renderer.main(["check", "--dir", str(out),
                          "--discovery-file", str(_write(tmp_path / "d.json", discovery())),
                          "--live-jwks-file", str(_write(tmp_path / "r.json", rotated))]) == 2
    capsys.readouterr()


def test_check_refuses_a_file_edited_after_render(tmp_path):
    _, out = cli_render(tmp_path, "a")
    text = (out / "auth-config.js").read_text(encoding="utf-8")
    (out / "auth-config.js").write_text(text.replace("sv-portal", "sv-portal2"), encoding="utf-8")
    with pytest.raises(renderer.ConfigError, match="auth-config.js does not match the receipt"):
        renderer.check_dir(out)


def test_rollback_and_cutover_differ_only_in_the_keys_of_their_idp(tmp_path):
    previous = {"keys": [jwk("previous-sig", "modulus-previous")]}
    cutover = render("cutover")
    rollback = render("rollback", live_jwks=previous)
    assert rollback["security-headers.conf"] == cutover["security-headers.conf"]
    a, b = config_of(cutover), config_of(rollback)
    assert {k: v for k, v in a.items() if k != "jwks"} == {k: v for k, v in b.items() if k != "jwks"}
    assert [k["kid"] for k in b["jwks"]["keys"]] == ["previous-sig"]
