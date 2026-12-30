"""Render and check the portal's deploy-time IdP settings against the live IdP.

The portal bundle reads its OIDC settings at runtime from ``/auth-config.js``
and nginx adds the CSP from ``security-headers.conf``. Both are deploy-time
files, so moving the login server changes them and never the built bundle.

The portal derives every IdP endpoint from ``issuer``
(``<issuer>/protocol/openid-connect/{auth,token,logout,certs}``), refuses
endpoint overrides on another origin or path, and compares the ID token ``iss``
with ``issuer`` exactly. The address the browser reaches and the issuer the
IdP signs are therefore one value. A profile that points the browser somewhere
else than the issuer the IdP advertises cannot log in, so this tool refuses it
instead of rendering it.

``render`` takes the IdP's own discovery document and JWKS, saved just before
rendering, and refuses unless:

* the discovery ``issuer`` equals the profile issuer byte for byte;
* the advertised authorization, token, end-session and JWKS endpoints are the
  ones the portal derives from that issuer;
* the keys embedded for in-browser ID token checks are exactly the IdP's
  current signing keys (same kid, type and public key material). Encryption
  keys are left out; private JWK members are refused.

``connect-src`` stays exactly ``'self' <issuer origin>``. Only that source in
the repository template changes; wildcards, scheme-only sources and extra
origins are refused.

``check`` re-reads a deploy folder before it is installed and refuses files
from different renders, a CSP that does not match the issuer, hashes that do
not match the receipt and, when given fresh discovery and JWKS files, an
issuer or key set that the IdP no longer serves.

Profiles only label the render. ``cutover`` is rendered from the new IdP's
discovery and JWKS; ``rollback`` from the previous IdP's. Both keep the same
issuer when the previous IdP advertises it; the rollback then also needs the
issuer host to resolve to the previous IdP, which is name resolution and not
a portal setting. Real site values (portal address, CA, hosts) are passed on
the command line or in a ``--site-file`` kept outside the repository.

Usage:
    python tools/render_portal_idp_config.py render --profile cutover \\
        --discovery-file discovery.json --live-jwks-file certs.json \\
        --out-dir <new empty dir> [--site-file site.json] \\
        [--issuer URL] [--redirect-uri URL] [--jwks-file expected.json]
    python tools/render_portal_idp_config.py check --dir <rendered dir> \\
        [--discovery-file discovery.json --live-jwks-file certs.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy/intranet/portal/security-headers.conf"
AUTH_TEMPLATE = ROOT / "deploy/intranet/portal/auth-config.js"

PROFILES = ("cutover", "rollback")
CLIENT_ID = "sv-portal"
SCOPE = "openid inv.api"
PORTAL_ENDPOINTS = {
    "authorization_endpoint": "/protocol/openid-connect/auth",
    "token_endpoint": "/protocol/openid-connect/token",
    "end_session_endpoint": "/protocol/openid-connect/logout",
    "jwks_uri": "/protocol/openid-connect/certs",
}
SUPPORTED_ID_TOKEN_ALGS = {"RS256": "RSA", "ES256": "EC"}
RECEIPT_NAME = "portal-idp-config.receipt.json"
RENDERED = ("auth-config.js", "security-headers.conf")

CSP_LINE = re.compile(r'^(add_header Content-Security-Policy ")([^"]*)(" always;)$', re.M)
AUTH_CONFIG = re.compile(r"^window\.__SAINTVISION_CONFIG__ = (\{.*\});\s*$", re.M | re.S)
TEMPLATE_VALUE = re.compile(r"^\s*(issuer|redirectUri):\s*'([^']*)',\s*$", re.M)
PRIVATE_JWK_MEMBERS = {"d", "p", "q", "dp", "dq", "qi", "oth", "k"}
KEY_MATERIAL = {"RSA": ("n", "e"), "EC": ("crv", "x", "y")}


class ConfigError(ValueError):
    pass


def template_defaults() -> dict[str, str]:
    """issuer and redirectUri of the repository's own auth-config.js."""
    values = dict(TEMPLATE_VALUE.findall(AUTH_TEMPLATE.read_bytes().decode("utf-8")))
    if set(values) != {"issuer", "redirectUri"}:
        raise ConfigError("repository auth-config.js must set issuer and redirectUri once each")
    return values


def _https_origin(value: str, what: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname:
        raise ConfigError(f"{what} must be https with a host: {value!r}")
    if "*" in value or parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError(f"{what} must not carry wildcards, credentials, query or fragment: {value!r}")
    return f"https://{parts.netloc}"


def clean_issuer(value: str) -> str:
    origin = _https_origin(value, "issuer")
    path = urlsplit(value).path.rstrip("/")
    if not re.fullmatch(r"/realms/[A-Za-z0-9._-]+", path):
        raise ConfigError(f"issuer must be <https origin>/realms/<realm>: {value!r}")
    return origin + path


def _redirect_uri(value: str) -> str:
    parts = urlsplit(value)
    loopback = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if parts.scheme not in ("https", "http") or (parts.scheme == "http" and not loopback):
        raise ConfigError(f"redirect URI must be https, or http on loopback: {value!r}")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or "*" in value:
        raise ConfigError(f"redirect URI must be an exact absolute URL: {value!r}")
    if parts.path != "/callback":
        raise ConfigError(f"the portal only accepts /callback as redirect path: {value!r}")
    return value


def check_discovery(discovery: object, issuer: str) -> None:
    if not isinstance(discovery, dict):
        raise ConfigError("discovery document must be a JSON object")
    advertised = discovery.get("issuer")
    if advertised != issuer:
        raise ConfigError(f"the IdP advertises issuer {advertised!r}, the profile says {issuer!r}; "
                          "tokens from this IdP would fail the portal's exact iss check")
    for field, suffix in PORTAL_ENDPOINTS.items():
        if field == "end_session_endpoint" and field not in discovery:
            continue
        if discovery.get(field) != issuer + suffix:
            raise ConfigError(f"discovery {field} is {discovery.get(field)!r}; the portal calls {issuer + suffix!r}")
    methods = discovery.get("code_challenge_methods_supported")
    if methods is not None and "S256" not in methods:
        raise ConfigError("the IdP does not advertise PKCE S256, which the portal requires")
    algs = discovery.get("id_token_signing_alg_values_supported")
    if algs is not None and not set(algs) & set(SUPPORTED_ID_TOKEN_ALGS):
        raise ConfigError(f"the IdP signs ID tokens with {algs}; the portal verifies only {sorted(SUPPORTED_ID_TOKEN_ALGS)}")


def _public_key(key: object, where: str) -> dict:
    if not isinstance(key, dict) or not isinstance(key.get("kid"), str) or not key["kid"]:
        raise ConfigError(f"{where}: every JWK needs a kid")
    private = PRIVATE_JWK_MEMBERS & set(key)
    if private:
        raise ConfigError(f"{where}: JWK {key['kid']!r} carries private members {sorted(private)}")
    material = KEY_MATERIAL.get(key.get("kty"))
    if material is None or any(not isinstance(key.get(m), str) or not key[m] for m in material):
        raise ConfigError(f"{where}: JWK {key['kid']!r} is not a complete RSA or EC public key")
    return key


def signing_keys(jwks: object, where: str) -> list[dict]:
    """Public signing keys in the minimal form the portal uses, sorted by kid."""
    if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
        raise ConfigError(f"{where}: JWKS must be an object with a keys list")
    out = []
    for raw in jwks["keys"]:
        key = _public_key(raw, where)
        if key.get("use", "sig") != "sig":
            continue
        alg = key.get("alg")
        if alg is None:
            alg = {"RSA": "RS256", "EC": "ES256"}[key["kty"]]
        if SUPPORTED_ID_TOKEN_ALGS.get(alg) != key["kty"]:
            continue
        if key["kty"] == "EC" and key["crv"] != "P-256":
            continue
        minimal = {"kty": key["kty"], "kid": key["kid"], "use": "sig", "alg": alg}
        minimal.update({m: key[m] for m in KEY_MATERIAL[key["kty"]]})
        out.append(minimal)
    kids = [k["kid"] for k in out]
    if len(set(kids)) != len(kids):
        raise ConfigError(f"{where}: duplicate signing kid")
    if not out:
        raise ConfigError(f"{where}: no RS256/ES256 signing key")
    return sorted(out, key=lambda k: k["kid"])


def match_keys(embedded: list[dict], live: list[dict]) -> None:
    if embedded == live:
        return
    live_by_kid = {k["kid"]: k for k in live}
    emb_by_kid = {k["kid"]: k for k in embedded}
    missing = sorted(set(live_by_kid) - set(emb_by_kid))
    extra = sorted(set(emb_by_kid) - set(live_by_kid))
    changed = sorted(k for k in set(live_by_kid) & set(emb_by_kid) if live_by_kid[k] != emb_by_kid[k])
    raise ConfigError("embedded keys are not the IdP's current signing keys "
                      f"(missing {missing}, not served {extra}, different key material {changed})")


def _directives(csp: str) -> list[tuple[str, str]]:
    out = []
    for part in csp.split(";"):
        part = part.strip()
        if part:
            name, _, value = part.partition(" ")
            out.append((name.lower(), value.strip()))
    names = [name for name, _ in out]
    if len(set(names)) != len(names):
        raise ConfigError(f"CSP repeats a directive: {sorted({n for n in names if names.count(n) > 1})}")
    return out


def csp_connect_src(security_headers: str) -> list[str]:
    matches = CSP_LINE.findall(security_headers)
    if len(matches) != 1:
        raise ConfigError("expected exactly one Content-Security-Policy add_header line")
    connect = [value for name, value in _directives(matches[0][1]) if name == "connect-src"]
    if len(connect) != 1:
        raise ConfigError("CSP must contain exactly one connect-src directive")
    return connect[0].split()


def render_security_headers(template_text: str, idp_origin: str) -> str:
    idp_origin = _https_origin(idp_origin, "IdP origin")
    matches = CSP_LINE.findall(template_text)
    if len(matches) != 1:
        raise ConfigError("template must contain exactly one Content-Security-Policy add_header line")
    prefix, csp, suffix = matches[0]
    directives = _directives(csp)
    sources = csp_connect_src(template_text)
    if len(sources) != 2 or sources[0] != "'self'":
        raise ConfigError(f"template connect-src must be 'self' plus one origin, got {' '.join(sources)!r}")
    _https_origin(sources[1], "template connect-src origin")
    rebuilt = [(n, f"'self' {idp_origin}" if n == "connect-src" else v) for n, v in directives]
    new_csp = "; ".join(f"{n} {v}".rstrip() for n, v in rebuilt) + ";"
    if _directives(new_csp) != rebuilt:
        raise ConfigError("CSP rebuild changed more than connect-src")
    return CSP_LINE.sub(lambda _m: f"{prefix}{new_csp}{suffix}", template_text, count=1)


def render_auth_config(profile: str, issuer: str, redirect_uri: str, keys: list[dict]) -> str:
    config = {
        "issuer": issuer,
        "clientId": CLIENT_ID,
        "scope": SCOPE,
        "redirectUri": redirect_uri,
        "jwks": {"keys": keys},
    }
    comment = (f"// Operator-owned public OIDC configuration ({profile} profile, rendered by "
               "tools/render_portal_idp_config.py). No private material.")
    return f"{comment}\nwindow.__SAINTVISION_CONFIG__ = {json.dumps(config, indent=2)};\n"


def render(profile: str, *, discovery: object, live_jwks: object, issuer: str | None = None,
           redirect_uri: str | None = None, expected_jwks: object | None = None,
           template_text: str | None = None) -> dict[str, str]:
    if profile not in PROFILES:
        raise ConfigError(f"unknown profile {profile!r}; choose one of {list(PROFILES)}")
    defaults = template_defaults()
    issuer = clean_issuer(issuer or defaults["issuer"])
    redirect_uri = _redirect_uri(redirect_uri or defaults["redirectUri"])
    check_discovery(discovery, issuer)
    live = signing_keys(live_jwks, "live JWKS")
    if expected_jwks is not None:
        match_keys(signing_keys(expected_jwks, "expected JWKS"), live)
    if template_text is None:
        template_text = TEMPLATE.read_bytes().decode("utf-8")
    return {
        "auth-config.js": render_auth_config(profile, issuer, redirect_uri, live),
        "security-headers.conf": render_security_headers(template_text, _https_origin(issuer, "issuer")),
    }


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_auth_config(text: str) -> dict:
    match = AUTH_CONFIG.search(text)
    if not match:
        raise ConfigError("auth-config.js is not in the rendered form")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"auth-config.js object is not JSON: {exc}") from exc


def check_dir(folder: Path, discovery: object | None = None, live_jwks: object | None = None) -> dict:
    """Refuse a deploy folder whose files do not belong together."""
    files = {name: (folder / name).read_bytes() for name in RENDERED}
    receipt = json.loads((folder / RECEIPT_NAME).read_text(encoding="utf-8"))
    for name, data in files.items():
        if receipt.get("files", {}).get(name) != _sha256(data):
            raise ConfigError(f"{name} does not match the receipt in this folder")
    config = read_auth_config(files["auth-config.js"].decode("utf-8"))
    issuer = clean_issuer(config.get("issuer", ""))
    if issuer != config["issuer"] or issuer != receipt.get("issuer"):
        raise ConfigError("auth-config.js issuer differs from the receipt")
    sources = csp_connect_src(files["security-headers.conf"].decode("utf-8"))
    if sources != ["'self'", _https_origin(issuer, "issuer")]:
        raise ConfigError(f"connect-src {' '.join(sources)!r} does not match issuer origin {_https_origin(issuer, 'issuer')!r}")
    embedded = signing_keys(config.get("jwks"), "auth-config.js jwks")
    if [k["kid"] for k in embedded] != receipt.get("jwksKids"):
        raise ConfigError("auth-config.js keys differ from the receipt")
    if (discovery is None) != (live_jwks is None):
        raise ConfigError("pass both discovery and live JWKS, or neither")
    if discovery is not None:
        check_discovery(discovery, issuer)
        match_keys(embedded, signing_keys(live_jwks, "live JWKS"))
    return {"profile": receipt.get("profile"), "issuer": issuer, "connectSrc": " ".join(sources),
            "jwksKids": receipt.get("jwksKids"), "checkedAgainstLiveIdp": discovery is not None}


def _load_json(path: Path | None) -> object | None:
    return json.loads(path.read_text(encoding="utf-8")) if path else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("render", help="render auth-config.js and security-headers.conf into an empty folder")
    r.add_argument("--profile", required=True, choices=PROFILES)
    r.add_argument("--discovery-file", required=True, type=Path,
                   help="the IdP's /.well-known/openid-configuration, saved just before rendering")
    r.add_argument("--live-jwks-file", required=True, type=Path,
                   help="the IdP's jwks_uri response, saved just before rendering")
    r.add_argument("--jwks-file", type=Path, help="expected public keys; refused unless equal to the live signing keys")
    r.add_argument("--site-file", type=Path, help="JSON with issuer and redirectUri, kept outside the repository")
    r.add_argument("--issuer")
    r.add_argument("--redirect-uri")
    r.add_argument("--out-dir", required=True, type=Path)
    c = sub.add_parser("check", help="refuse a rendered folder whose files do not belong together")
    c.add_argument("--dir", required=True, type=Path)
    c.add_argument("--discovery-file", type=Path)
    c.add_argument("--live-jwks-file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            result = check_dir(args.dir, _load_json(args.discovery_file), _load_json(args.live_jwks_file))
            print(json.dumps({"status": "OK", **result}, indent=2))
            return 0
        site = _load_json(args.site_file) or {}
        if not isinstance(site, dict) or set(site) - {"issuer", "redirectUri"}:
            raise ConfigError("site file may only set issuer and redirectUri")
        discovery_bytes = args.discovery_file.read_bytes()
        live_bytes = args.live_jwks_file.read_bytes()
        files = render(args.profile, discovery=json.loads(discovery_bytes), live_jwks=json.loads(live_bytes),
                       issuer=args.issuer or site.get("issuer"),
                       redirect_uri=args.redirect_uri or site.get("redirectUri"),
                       expected_jwks=_load_json(args.jwks_file))
        if args.out_dir.exists() and any(args.out_dir.iterdir()):
            raise ConfigError(f"{args.out_dir} is not empty")
    except (ConfigError, OSError, json.JSONDecodeError, KeyError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (args.out_dir / name).write_bytes(text.encode("utf-8"))
    config = read_auth_config(files["auth-config.js"])
    receipt = {
        "profile": args.profile,
        "issuer": config["issuer"],
        "connectSrc": " ".join(csp_connect_src(files["security-headers.conf"])),
        "redirectUri": config["redirectUri"],
        "jwksKids": [k["kid"] for k in config["jwks"]["keys"]],
        "inputs": {"discoverySha256": _sha256(discovery_bytes), "liveJwksSha256": _sha256(live_bytes)},
        "templateSha256": _sha256(TEMPLATE.read_bytes()),
        "files": {name: _sha256(text.encode("utf-8")) for name, text in files.items()},
    }
    (args.out_dir / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
