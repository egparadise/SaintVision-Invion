"""The release journey's first run with nothing synthetic in the login: a real Keycloak realm behind verified TLS,
passwords, one-time codes, two approvals, a real Node, an expired session and a real logout.

A failure prints one cleaned line and no traceback, because a traceback would print what was typed.
"""
from pathlib import Path
import re
import traceback

import httpx
import pytest

from test_card25_journeys import compare
from test_next_core_resume_journey import (
    DEMO_PROGRAM,
    OUT_DIR,
    first_run_ends,
    official_journey,
    pytestmark as journey_marks,
)

pytestmark = [*journey_marks]  # the same runner, tools and services as the release journey


def leaks(folder: Path, values) -> list[str]:
    """Files below the folder that hold one of the values or anything that looks like a token."""
    found = []
    for file in sorted(path for path in folder.rglob("*") if path.is_file()):
        content = file.read_bytes()
        if re.search(rb"eyJ[\w-]{8,}\.", content) or any(value.encode() in content for value in values):
            found.append(file.name)
    return found


def test_real_login_journey(monkeypatch, tmp_path):
    from card25_real_login import LoginStepFailed, RealLogin

    made = []

    def login(*args):
        made.append(RealLogin(*args))
        return made[0]

    problem = None
    try:
        with official_journey(monkeypatch, tmp_path, eval_stub=False, required={"login"}, login=login) as j:
            _journey(j, made[0])
    except Exception as exc:
        here = [f"{Path(at.filename).name}:{at.lineno}" for at in traceback.extract_tb(exc.__traceback__)
                if "/tests/" in at.filename.replace("\\", "/")]
        text = str(exc) if made or isinstance(exc, LoginStepFailed) else "before the login server was ready"
        problem = f"{type(exc).__name__} at {here}: {made[0].clean(text) if made else text}"[:1500]
    if problem:
        pytest.fail(problem, pytrace=False)

    # What the workflow uploads holds no password, seed or token; the same search does find one that is there.
    values = made[0].secrets
    assert len(values) > 20
    assert leaks(OUT_DIR, values) == []
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "password.txt").write_text("x" + made[0].passwords["requester"] + "x")
    (planted / "token.txt").write_text(made[0].tokens["requester"][1])
    (planted / "clean.txt").write_text(made[0].clean("x" + made[0].passwords["requester"] + "x"))
    assert leaks(planted, values) == ["password.txt", "token.txt"]


def _journey(j, idp):
    from card25_real_login import OIDC

    expect, page, facts = j.expect, j.req_page, idp.facts
    run, approval, _, _ = j.studio_prepare_run("scripts/run_demo.py", DEMO_PROGRAM, "실제 로그인 여정")
    j.approve_two_people_strict(approval, "04_run1", strict_bug4_audit=True)
    status, content = first_run_ends(j, run)
    compare(status, 200, 403)
    compare(content, b"final-journey-run1-ok\n", b"wrong")
    facts.update(run=run, approval=approval, twoApprovals=True, downloadCompared=True)

    # One person may only look, and one is in no project.
    for actor in ("viewer", "unassigned"):
        context = j.contexts[actor] = j.browser.new_context(viewport={"width": 1520, "height": 980})
        other = context.new_page()
        other.set_default_timeout(25_000)
        other.on("pageerror", lambda err, a=actor: j.report["pageErrors"].append({"actor": a, "error": str(err)}))
        j.login_actor(actor, other)
        headers = {"Authorization": "Bearer " + idp.token(actor)}
        projects = j.origin + "/v1/projects"
        listed = httpx.get(projects, headers=headers)
        assert listed.status_code == 200
        compare(j.project_id in listed.text, actor == "viewer", actor != "viewer")
        runs = httpx.get(f"{projects}/{j.project_id}/runs", headers=headers)
        facts[actor + "Runs"] = runs.status_code
        assert runs.status_code in (403, 404)
        if actor == "viewer":
            assert "AUTH-0030" in runs.text
            with other.expect_response(lambda r: "/runs" in r.url and r.status == 403) as denied:
                other.get_by_role("button", name="Runs 실행", exact=True).click()
            compare(denied.value.status, 403, 200)
            assert "AUTH-0030" in denied.value.text()

    # The token of the realm ends after five minutes. The screen says so, and a new login works.
    idp.step("expiry")
    enter = page.get_by_role("button", name="조직 계정으로 로그인")
    leave = page.get_by_role("button", name="로그아웃")
    expect(enter).to_be_visible(timeout=350_000)
    expect(page.get_by_text(re.compile("인증 세션이 만료되었습니다")).first).to_be_visible()
    with page.expect_response(lambda r: r.url == OIDC + "token" and r.request.method == "POST") as renewed:
        enter.click()
        page.locator("#username").or_(leave).first.wait_for(state="visible")
        if page.locator("#username").is_visible():
            idp.sign_in(page, "requester")
    compare(renewed.value.status, 200, 400)
    expect(leave).to_be_visible()
    facts["newLoginAfterExpiry"] = True

    # Logging out ends the realm's session too: the next login asks for the password again.
    idp.step("logout")
    with page.expect_request(lambda r: r.url.startswith(OIDC + "logout")):
        leave.click()
    confirm = page.locator("#kc-logout")
    confirm.or_(enter).first.wait_for(state="visible")
    if confirm.is_visible():
        confirm.click()
    expect(enter).to_be_visible()
    enter.click()
    expect(page.locator("#username")).to_be_visible()
    facts["logoutRequiresLogin"] = True
    assert facts["wrongPasswordRefused"] and facts["oneTimeCodeAccepted"] and facts["realRealmAndVerifiedTls"]
    j.record_check("login", "PASS", {"people": len(idp.actors), "wrongPasswordRefused": True})
