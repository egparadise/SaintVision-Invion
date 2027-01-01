"""Disposable Keycloak browser rehearsal. Only the workflow's boolean allowlist is published."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from playwright.sync_api import sync_playwright

from card25_real_login import RealLogin, OIDC
from official_install import free_port, served_prod_app
from inv.identity import AccessTokens

REALM = "saintvision"
APPROVAL = "sv-approval"
NONCE = "oidc-nonce-backwards-compatible-mapper"
FLOW = "trial-approval"
ACTOR = "requester"
checks = {}


def check(name, value):
    checks[name] = bool(value)
    if not value:
        raise AssertionError(name)


class Trial(RealLogin):
    def secret(self, value):
        # Never use the parent journey's on-disk search list.
        return value

    def step(self, name):
        self.facts["step"] = name
        if name in ("certificates", "start", "realm", "people", "discovery"):
            checks[name] = True

    def read(self, path, *args):
        return json.loads(self._kc("get", path, "-r", REALM, *args))

    def write(self, action, path, record):
        self._kc(action, path, "-r", REALM, "-f", "-", record=record)

    def install(self):
        client, = self.read("clients", "-q", "clientId=" + self.client_id)
        portal = "clients/" + client["id"] + "/protocol-mappers/models"
        original = self.read(portal)
        check("portal_no_mapper", not any(m["protocolMapper"] == NONCE for m in original))
        self.write("create", "authentication/flows", dict(alias=FLOW, providerId="basic-flow",
                                                         topLevel=True, builtIn=False))
        flow, = [f for f in self.read("authentication/flows") if f["alias"] == FLOW]
        executions = "authentication/flows/" + FLOW + "/executions"
        for priority, provider, ref in [(10, "auth-username-password-form", "pwd"), (20, "auth-otp-form", "otp")]:
            self.write("create", "authentication/executions",
                       dict(parentFlow=flow["id"], authenticator=provider, authenticatorFlow=False,
                            requirement="REQUIRED", priority=priority))
            step, = [s for s in self.read(executions) if s["providerId"] == provider]
            self.write("create", "authentication/executions/" + step["id"] + "/config",
                       dict(alias=FLOW + "-" + ref, config={"default.reference.value": ref,
                                                          "default.reference.maxAge": "300"}))
        steps = self.read(executions)
        check("required_pair", [(s["providerId"], s["requirement"]) for s in steps] ==
              [("auth-username-password-form", "REQUIRED"), ("auth-otp-form", "REQUIRED")])
        self.write("create", "clients", dict(
            clientId=APPROVAL, protocol="openid-connect", publicClient=True, enabled=False,
            standardFlowEnabled=True, directAccessGrantsEnabled=False, implicitFlowEnabled=False,
            serviceAccountsEnabled=False, fullScopeAllowed=False,
            redirectUris=[self.origin + "/approval-callback"], webOrigins=[self.origin],
            attributes={"pkce.code.challenge.method": "S256", "access.token.header.type.rfc9068": "true",
                        "use.refresh.tokens": "false", "access.token.lifespan": "300"},
            authenticationFlowBindingOverrides={"browser": flow["id"]}))
        dedicated, = self.read("clients", "-q", "clientId=" + APPROVAL)
        path = "clients/" + dedicated["id"]
        scopes = path + "/default-client-scopes"
        for scope in self.read(scopes):
            if scope["name"] not in ("basic", "inv.api"):
                self._kc("delete", scopes + "/" + scope["id"], "-r", REALM)
        for scope in self.read(path + "/optional-client-scopes"):
            self._kc("delete", path + "/optional-client-scopes/" + scope["id"], "-r", REALM)
        api, = [s for s in self.read("client-scopes") if s["name"] == "inv.api"]
        if not any(s["name"] == "inv.api" for s in self.read(scopes)):
            self._kc("update", scopes + "/" + api["id"], "-r", REALM)
        models = path + "/protocol-mappers/models"
        for name in ("sv-api-audience", "client-id", "fresh-auth-time", "fresh-auth-amr"):
            template, = [m for m in original if m["name"] == name]
            spec = {k: template[k] for k in ("name", "protocol", "protocolMapper", "config")}
            if name == "client-id":
                spec["config"] = {**spec["config"], "claim.value": APPROVAL}
            self.write("create", models, spec)
        self.write("create", models, dict(name="approval-nonce", protocol="openid-connect",
                                          protocolMapper=NONCE, config={}))
        self.write("update", path, {"enabled": True})
        check("bound", self.read(path)["authenticationFlowBindingOverrides"]["browser"] == flow["id"])
        check("portal_unchanged", sorted(self.read(portal), key=lambda m: m["id"]) == sorted(original, key=lambda m: m["id"]))
        return path

    def issue(self, page, prompt, actor=ACTOR, password_only=False, approval=False, unregistered=False):
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        client = dict(client_id=APPROVAL if approval else self.client_id,
                      redirect_uri=self.origin + ("/approval-callback" if approval else "/setup-return"))
        nonce = secrets.token_urlsafe(32)
        params = dict(client, response_type="code", scope="openid inv.api", state=state,
                      code_challenge=challenge, code_challenge_method="S256", nonce=nonce)
        if prompt:
            params["prompt"] = prompt
        if prompt == "login":
            params["max_age"] = "300"
        assert self.returned.empty()
        if approval and not unregistered:
            checks["started" + self.suffix] = True
        page.goto(OIDC + "auth?" + urlencode(params))
        if prompt != "none":
            user = page.locator("#username")
            if user.is_visible() and user.is_editable():
                user.fill("ci." + actor)
            page.locator("#password").fill(self.passwords[actor])
            page.locator("#kc-login").click()
            if unregistered:
                page.locator("#kc-error-message, #kc-info-message, #input-error, #kc-page-title").first.wait_for()
                check("no_enrollment", self.returned.empty() and not page.locator("#mode-manual, #otp, #totp").count()
                      and page.locator("#kc-error-message, #kc-info-message, #input-error").count() > 0)
                return
            if not password_only:
                otp = page.locator("#otp")
                otp.wait_for(state="visible")
                if approval:
                    checks["otp_form" + self.suffix] = True
                assert self.returned.empty()
                while int(time.time() // 30) == self.ticks.get(actor) or time.time() % 30 > 25:
                    page.wait_for_timeout(500)
                tick = self.ticks[actor] = int(time.time() // 30)
                digest = hmac.digest(self.seeds[actor], tick.to_bytes(8, "big"), "sha1")
                pos = digest[-1] & 15
                otp.fill(f"{(int.from_bytes(digest[pos:pos+4], 'big') & 0x7fffffff) % 1000000:06d}")
                page.locator("#kc-login").click()
        page.wait_for_url(client["redirect_uri"] + "*")
        answered, code = self.returned.get(timeout=5)
        assert hmac.compare_digest(state, answered)
        if approval:
            checks["authorized" + self.suffix] = True
        identity, refresh, claims = self.exchange(dict(client, grant_type="authorization_code", code=code, code_verifier=verifier))
        if approval:
            check("nonce_matches" + self.suffix, claims.get("nonce") == nonce and identity.client_id == APPROVAL)
            check("no_refresh" + self.suffix, refresh is None)
        else:
            check("portal_no_nonce", "nonce" not in claims)
        return identity, refresh, claims

    def exchange(self, fields):
        answer = httpx.post(OIDC + "token", data=fields, timeout=15).raise_for_status().json()
        token = answer["access_token"]
        claims = self.api._verified_claims(token)
        if claims["client_id"] == APPROVAL:
            check("signed_nonce" + self.suffix, type(claims.get("nonce")) is str)
        return self.api.verify(token), answer.get("refresh_token"), claims


def fresh(identity, issued):
    # Contract v0.3 predicate only. a971df89 has no single-approval decision endpoint.
    now = int(time.time())
    return (identity.client_id == APPROVAL and type(identity.auth_time) is int and issued < identity.auth_time <= now
            and now - identity.auth_time <= 300 and {"pwd", "otp"} <= set(identity.amr))


def after_instant():
    issued = int(time.time())
    while int(time.time()) == issued:
        time.sleep(.05)
    return issued


def rehearse(tmp, mp):
    port = free_port()
    login = Trial(tmp, port, mp)
    version = login._command("docker", "exec", "sv-idp", "/opt/keycloak/bin/kc.sh", "--version")
    check("version", b"Keycloak 26.4.7" in version)
    login.api = AccessTokens(tenant_id=str(uuid4()), issuer=login.issuer, audience=login.audience,
                             client_ids=[login.client_id, APPROVAL], jwks_file=login.path)
    realm = json.loads(login._kc("get", "realms/" + REALM, "--fields", "otpPolicyCodeReusable"))
    check("otp_reuse_disabled", realm.get("otpPolicyCodeReusable") is False)
    app = FastAPI()
    login.add_return_address(app)
    @app.get("/approval-callback")
    def receive(state: str, code: str):
        login.returned.put((state, code))
        return {"received": True}

    with served_prod_app(app, port, login.tls["portal.test"]), sync_playwright() as pw:
        browser = pw.chromium.launch(env={**os.environ, "HOME": str(login.home)})
        login.browser = browser
        login._ask_token(ACTOR)  # enrollment only, never used as approval
        page = browser.new_context().new_page()
        prior, refresh, original = login.issue(page, None)
        action = "authentication/required-actions/CONFIGURE_TOTP"
        config = login.read(action)
        login.write("update", action, {**config, "enabled": False, "defaultAction": False})
        check("registration_closed", not login.read(action)["enabled"])
        login.write("update", "users/" + login.subject("viewer"), {"requiredActions": []})
        login.install()
        issued = after_instant()
        login.suffix = "_first"
        current, _, first = login.issue(page, "login", approval=True)
        check("first_both", current.principal == prior.principal and fresh(current, issued)
              and current.auth_time > original["auth_time"] and not fresh(current, current.auth_time))
        later = after_instant()
        check("existing_rejected", not fresh(current, later))
        login.suffix = "_second"
        again, _, second = login.issue(page, "login", approval=True)
        check("second_both", again.principal == prior.principal and fresh(again, later)
              and again.auth_time > current.auth_time and second["nonce"] != first["nonce"])
        boundary = after_instant()
        sso, refresh, sso_claims = login.issue(page, "none")
        check("portal_sso", sso.principal == prior.principal and sso_claims["auth_time"] <= boundary
              and not fresh(sso, boundary))
        renewed, _, claims = login.exchange(dict(client_id=login.client_id, grant_type="refresh_token",
                                                 refresh_token=refresh))
        check("refresh_rejected", claims["auth_time"] == sso_claims["auth_time"] and not fresh(renewed, boundary))
        only, _, _ = login.issue(browser.new_context().new_page(), "login", "viewer", password_only=True)
        check("password_rejected", type(only.auth_time) is int and only.auth_time > boundary
              and "pwd" in only.amr and "otp" not in only.amr and not fresh(only, boundary))
        login.issue(browser.new_context().new_page(), "login", "viewer", approval=True, unregistered=True)
        browser.close()


if __name__ == "__main__":
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ["GITHUB_REF"] == "refs/heads/ci/codex/single-approval-oidc"
    assert not any(k.startswith("SV_IDP_") for k in os.environ)
    os.umask(0o077)
    output = Path(os.environ["RUNNER_TEMP"]) / "claims-check.json"
    try:
        with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as mp:
            rehearse(Path(folder), mp)
        checks["completed"] = True
    finally:
        checks.setdefault("completed", False)
        output.write_text(json.dumps(checks))
