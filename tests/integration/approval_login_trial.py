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
                if approval and self.suffix == "_second":
                    previous_tick, previous = self.previous
                    assert int(time.time() // 30) == previous_tick
                    otp.fill(previous)
                    page.locator("#kc-login").click()
                    page.locator("#input-error-otp, #input-error, #kc-error-message, .pf-v5-c-alert, [aria-invalid=true]").first.wait_for()
                    check("same_interval_refused", self.returned.empty() and otp.is_visible()
                          and int(time.time() // 30) == previous_tick)
                    del self.previous
                while int(time.time() // 30) == self.ticks.get(actor) or time.time() % 30 > (10 if approval else 25):
                    page.wait_for_timeout(500)
                tick = self.ticks[actor] = int(time.time() // 30)
                digest = hmac.digest(self.seeds[actor], tick.to_bytes(8, "big"), "sha1")
                pos = digest[-1] & 15
                otp.fill(f"{(int.from_bytes(digest[pos:pos+4], 'big') & 0x7fffffff) % 1000000:06d}")
                if approval and self.suffix == "_first":
                    self.previous = (tick, otp.input_value())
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


def invoke(stage, expected=True):
    import subprocess
    src = Path(__file__).with_name("approval_steps.json")
    snippets = json.loads(src.read_bytes())
    result = subprocess.run(["bash", "--noprofile", "--norc", "-s"],
                            input=(snippets["helper"] + "\n" + snippets[stage] + "\n").encode(),
                            capture_output=True, timeout=240)
    if expected != (result.returncode == 0):
        import re
        for match in re.findall(rb'(?:File "<stdin>", line |STOP )(\d+)', result.stderr):
            checks['line_' + str(int(match))] = False
        checks["failed_" + stage.replace("-", "_")] = True
        raise AssertionError(stage)
    if not expected:
        reason = {"undo-global": "require(cur==history()[1])",
                  "assign": "require(os.environ.get('IMPACT_ACCEPTED')=='yes')",
                  "open": "require(not pending())"}[stage]
        code = snippets["helper"].split("<<'PY'\n",1)[1].splitlines()
        line, = [i for i,x in enumerate(code,1) if x.strip()==reason]
        assert result.stderr.strip() == ("STOP " + str(line)).encode()
    if expected:
        assert ("OK " + stage).encode() in result.stdout


def state(login):
    realm = json.loads(login._kc("get", "realms/" + REALM, "--fields", "browserFlow"))
    client, = login.read("clients", "-q", "clientId=" + login.client_id)
    return (realm, login.read("authentication/flows/" + realm["browserFlow"] + "/executions"),
            client.get("authenticationFlowBindingOverrides"), sorted(
                login.read("clients/" + client["id"] + "/protocol-mappers/models"), key=lambda m: m["id"]))


def rehearse(tmp, mp):
    port = free_port()
    login = Trial(tmp, port, mp)
    version = login._command("docker", "exec", "sv-idp", "/opt/keycloak/bin/kc.sh", "--version")
    check("version", b"Keycloak 26.4.7" in version)
    login.api = AccessTokens(tenant_id=str(uuid4()), issuer=login.issuer, audience=login.audience,
                             client_ids=[login.client_id, APPROVAL], jwks_file=login.path)
    app = FastAPI()
    login.add_return_address(app)
    @app.get("/approval-callback")
    def receive(state: str, code: str):
        login.returned.put((state, code))
        return {"received": True}
    user = "users/" + login.subject(ACTOR)
    action = "authentication/required-actions/CONFIGURE_TOTP"
    for name in login.actors:
        login.write("update", "users/" + login.subject(name), {"requiredActions": []})
    mp.setenv("IDP_ID",login._command("docker","inspect","--format","{{.Id}}","sv-idp").decode().strip())
    mp.setenv("REALM_ID",json.loads(login._kc("get","realms/"+REALM,"--fields","id"))["id"])
    prior_state = state(login)
    initial = login.read(action)
    def begin(label):
        location = tmp / label
        location.mkdir(mode=0o700)
        mp.setenv("PRIVATE", str(location))
        mp.setenv("REALM", REALM)
        mp.setenv("OWNER_ID", login.subject(ACTOR))
        mp.setenv("ORIGIN", login.origin)
        mp.delenv("IMPACT_ACCEPTED", raising=False)
        invoke("inspect")
        invoke("assign", False)
        mp.setenv("IMPACT_ACCEPTED", "yes")

    def recover(label):
        for step in ("remove-client", "remove-flow", "undo-owner", "undo-global", "verify"):
            invoke(step)
        check("restored_" + label, state(login) == prior_state)

    case = os.environ["TRIAL_CASE"]
    if case == "owner":
        begin("owner")
        invoke("open")
        invoke("assign")
        invoke("assign")
        assert login.read(action) == initial
        assert login.read(user)["requiredActions"] == ["CONFIGURE_TOTP"]
        login.write("update", user, {"requiredActions": ["UPDATE_PASSWORD", "CONFIGURE_TOTP"]})
        invoke("undo-owner")
        invoke("undo-owner")
        check("unrelated_kept", login.read(user)["requiredActions"] == ["UPDATE_PASSWORD"])
        invoke("undo-global")
        invoke("verify")
        login.write("update", user, {"requiredActions": []})
        login.write("update", action, {**initial, "enabled": False})
        disabled = login.read(action)
        other = "users/" + login.subject("viewer")
        login.write("update", other, {"requiredActions": ["CONFIGURE_TOTP"]})
        begin("disabled")
        invoke("open", False)
        check("peer_blocked", disabled == login.read(action))
        login.write("update", other, {"requiredActions": []})
        invoke("open")
        assert login.read(action)["enabled"]
        invoke("undo-global")
        invoke("undo-global")
        check("global_only", disabled == login.read(action))
        invoke("open")
        login.write("update", action, disabled)
        invoke("undo-global", False)
        check("drift_stopped", disabled == login.read(action))
        login.write("update", action, initial)
        invoke("assign")
        recover("assigned")
        check("owner_reset", disabled == login.read(action) and not login.read(user)["requiredActions"])
        return
    with served_prod_app(app, port, login.tls["portal.test"]), sync_playwright() as pw:
        browser = pw.chromium.launch(env={**os.environ, "HOME": str(login.home)})
        login.browser = browser
        begin("enroll")
        invoke("open")
        invoke("assign")
        check("owner_only", login.read(action) == initial)
        login._ask_token(ACTOR)
        check("enrolled", not login.read(user)["requiredActions"])
        invoke("close")
        check("closed", not login.read(action)["enabled"])
        if case == "partial":
            recover("closed")
            for label in ("flow", "password", "otp", "client"):
                begin(label)
                invoke("close")
                for step in ("flow", "password", "otp", "client"):
                    invoke(step)
                    if step == label:
                        break
                recover(label)
            browser.close()
            return
        for step in ("flow", "password", "otp", "client", "enable"):
            invoke(step)
            check("installed_" + step, True)
        def installed():
            c, = login.read("clients", "-q", "clientId=" + APPROVAL)
            return (c["id"], c["enabled"], c["authenticationFlowBindingOverrides"],
                    sorted(login.read("clients/" + c["id"] + "/protocol-mappers/models"), key=lambda m: m["name"]),
                    login.read("authentication/flows/sv-approval-browser/executions"),login.read(action))
        first_config = installed()
        for step in ("inspect", "open", "assign", "close", "flow", "password", "otp", "client", "enable"):
            invoke(step)
        check("repeat_identical", first_config == installed() and prior_state == state(login))
        page = browser.new_context().new_page()
        prior, _, original = login.issue(page, None)
        issued = after_instant()
        login.suffix = "_first"
        current, _, first = login.issue(page, "login", approval=True)
        check("first_both", current.principal == prior.principal and fresh(current, issued)
              and current.auth_time > original["auth_time"])
        later = after_instant()
        login.suffix = "_second"
        again, _, second = login.issue(page, "login", approval=True)
        check("second_both", again.principal == prior.principal and fresh(again, later)
              and again.auth_time > current.auth_time and second["nonce"] != first["nonce"])
        login.issue(browser.new_context().new_page(), "login", "viewer", approval=True, unregistered=True)
        recover("enabled")
        recover("again")
        check("restored_action", initial == login.read(action))
        after, _, _ = login.issue(browser.new_context().new_page(), "login")
        check("portal_after", after.principal == prior.principal)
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
    except Exception as error:
        import traceback
        for frame in traceback.extract_tb(error.__traceback__):
            if frame.filename.endswith("approval_login_trial.py"):
                checks["line_" + str(frame.lineno)] = False
        raise
    finally:
        checks.setdefault("completed", False)
        output.write_text(json.dumps(checks))
