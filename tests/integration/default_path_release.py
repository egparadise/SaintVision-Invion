import os
from pathlib import Path

HERE = Path(__file__).parent
ANCHOR = "                            assert pin_http == 200, pin_r.value.text()\n"
PRESS = '''
actor = "RELEASE_ACTOR"
dp = contexts[actor].new_page()
dp.set_default_timeout(25_000)
login_actor(actor, dp)
dp.get_by_role("button", name="Web Desktop").click()
dp.get_by_test_id("desktop-dock-tile-model-studio").click()
dp.get_by_test_id("workbench-tab-registry").click()
dp.get_by_test_id("vf-cl-03-model-id-input").fill(model_id)
with dp.expect_response(lambda r: r.url.endswith(f"/models/{model_id}/versions/1.0.0/commitment")) as observed:
    dp.get_by_test_id("vf-cl-03-version-input").fill("1.0.0")
print("COMMITMENT", observed.value.status, flush=True)
license_input = dp.get_by_test_id("release-license-input")
classification = dp.get_by_test_id("release-classification-select")
release = dp.get_by_test_id("release-model-btn")
if actor == "approver2":
    assert observed.value.status == 200
    expect(license_input).to_have_value("Apache-2.0")
    expect(license_input).not_to_be_editable()
    expect(classification).to_have_value("internal")
    expect(classification).to_be_disabled()
else:
    assert observed.value.status == 403
    expect(license_input).to_be_editable()
    expect(license_input).to_have_value("")
    expect(classification).to_be_enabled()
    expect(classification).to_have_value("")
    expect(release).to_be_disabled()
    license_input.fill("Apache-2.0")
    expect(release).to_be_disabled()
    classification.select_option("internal")
expect(release).to_be_enabled()
with dp.expect_response(lambda r: r.url.endswith("/release") and r.request.method == "POST") as default_release:
    dp.get_by_test_id("release-model-btn").click()
answer = default_release.value
rel_success_http = answer.status
rel_general_alert_cnt = dp.get_by_test_id("registry-workflow-error").count()
declaration = httpx.get(f"{origin}/v1/projects/{project_id}/models/{model_id}/versions/1.0.0/commitment",
    headers={"Authorization": "Bearer " + jwt_fix.token("requester")}, timeout=15)
assert declaration.status_code == 200
stored = declaration.json()
rel_stored_ev_text = ""
rel_success_ok = False
print("WORKBENCH", answer.status, answer.request.post_data_json == {
    "licensePolicy": stored["licensePolicy"], "classification": stored["classification"]}, flush=True)
assert answer.status == 200
assert answer.request.post_data_json == {"licensePolicy": stored["licensePolicy"],
                                         "classification": stored["classification"]}
expect(dp.get_by_test_id("workbench-tab-registry")).to_be_visible()
expect(dp.get_by_test_id("released-version-receipt")).to_be_visible()
rel_stored_ev_text = dp.get_by_test_id("released-version-receipt").inner_text()
rel_success_ok = "stage=released" in rel_stored_ev_text and rel_general_alert_cnt == 0
shot_rel = take_shot(dp, "default-release.png")
dp.close()
'''

source = (HERE / "test_next_core_resume_journey.py").read_text(encoding="utf-8")
# Existing creator grants are immutable. Enrol a second owner before first CLI provisioning.
actor = os.environ["RELEASE_ACTOR"]
assert actor in {"approver1", "approver2"}
PRESS = PRESS.replace("RELEASE_ACTOR", actor)
if actor == "approver2":
    for previous, intended in [("approver", "owner"), ("approve", "request-and-approve")]:
        member = f'                            ("approver2", "{previous}"),'
        assert source.count(member) == 1
        source = source.replace(member, f'                            ("approver2", "{intended}"),')
def indent(text):
    return "".join((" " * 28 + line if line else "") + "\n" for line in text.strip("\n").split("\n"))

start = source.index(ANCHOR) + len(ANCHOR)
end = source.index("                            # 7) 0083", start)
source = source[:start] + indent(PRESS) + source[end:]
(HERE / "default_path_release_journey.py").write_text(source, encoding="utf-8")
