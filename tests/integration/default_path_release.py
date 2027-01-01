from pathlib import Path

HERE = Path(__file__).parent
ANCHOR = "                            assert pin_http == 200, pin_r.value.text()\n"
PRESS = '''
dp = contexts["approver1"].new_page()
dp.set_default_timeout(25_000)
login_actor("approver1", dp)
dp.get_by_role("button", name="Web Desktop").click()
dp.get_by_test_id("desktop-dock-tile-model-studio").click()
dp.get_by_test_id("workbench-tab-registry").click()
dp.get_by_test_id("vf-cl-03-model-id-input").fill(model_id)
dp.get_by_test_id("vf-cl-03-version-input").fill("1.0.0")
with dp.expect_response(lambda r: r.url.endswith("/release") and r.request.method == "POST") as default_release:
    dp.get_by_test_id("release-model-btn").click()
answer = default_release.value
rel_success_http = answer.status
rel_general_alert_cnt = 0
rel_stored_ev_text = ""
rel_success_ok = False
print("WORKBENCH", answer.status, answer.request.post_data_json == {
    "licensePolicy": commit_json["licensePolicy"], "classification": commit_json["classification"]}, flush=True)
assert answer.status == 200
assert answer.request.post_data_json == {"licensePolicy": commit_json["licensePolicy"],
                                         "classification": commit_json["classification"]}
expect(dp.get_by_test_id("workbench-tab-registry")).to_be_visible()
expect(dp.get_by_text("stage=released", exact=False)).to_be_visible()
rel_stored_ev_text = dp.get_by_text("stage=released", exact=False).inner_text()
rel_success_ok = bool(rel_stored_ev_text)
shot_rel = take_shot(dp, "default-release.png")
dp.close()
'''

SIZE = '''
# A separate version without a Run, measured with the uploaded project file.
a = app1_page
a.get_by_test_id("model-create-name").fill("size-probe")
with a.expect_response(lambda r: r.url.endswith("/models") and r.request.method == "POST") as created:
    a.get_by_test_id("model-create-submit").click()
assert created.value.status == 201
probe = created.value.json()["modelId"]
expect(a.get_by_test_id("input-model-id")).to_have_value(probe)
a.get_by_test_id("input-register-version").fill("1.0.0")
a.get_by_test_id("input-register-sha256").fill(uploaded_sha)
a.get_by_test_id("register-without-run").check()
with a.expect_response(lambda r: r.url.endswith("/versions") and r.request.method == "POST") as saved:
    a.get_by_test_id("btn-register-version").click()
assert saved.value.status == 201
size = saved.value.request.post_data_json["byteSize"]
a.get_by_test_id("tab-dataset-commitment").click()
a.get_by_test_id("input-commitment-model-id").fill(probe)
a.get_by_test_id("input-commitment-version").fill("1.0.0")
a.get_by_test_id("input-measurement-uri").fill(uploaded_uri)
with a.expect_response(lambda r: r.url.endswith("/storage-measurement")) as measured:
    a.get_by_test_id("btn-measure-stored-model").click()
print("SIZE", size, uploaded_size, measured.value.status, flush=True)
if size == 0:
    assert measured.value.status >= 400
    duplicate = httpx.post(f"{origin}/v1/projects/{project_id}/models/{probe}/versions",
        json={"version": "1.0.1", "contentSha256": uploaded_sha, "byteSize": uploaded_size},
        headers={"Authorization": "Bearer " + jwt_fix.token("approver1"), "Idempotency-Key": uuid4().hex}, timeout=15)
    print("SAME MODEL NEW VERSION", duplicate.status_code, flush=True)
    assert duplicate.status_code == 409
else:
    assert size == uploaded_size and measured.value.status == 201
a.get_by_test_id("tab-register").click()
'''

source = (HERE / "test_next_core_resume_journey.py").read_text(encoding="utf-8")
def indent(text):
    return "".join((" " * 28 + line if line else "") + "\n" for line in text.strip("\n").split("\n"))

start = source.index(ANCHOR) + len(ANCHOR)
end = source.index("                            # 7) 0083", start)
source = source[:start] + indent(PRESS) + source[end:]
pos = source.index("                            # Create primary model in UI")
source = source[:pos] + indent(SIZE) + source[pos:]
source = source.replace('app1_page.get_by_test_id("input-register-bytesize").fill(str(uploaded_size))',
                        'if size == 0: app1_page.get_by_test_id("input-register-bytesize").fill(str(uploaded_size))')
source = source.replace('assert meas_r.value.status == 201, meas_r.value.text()',
                        'assert meas_r.value.status == 201, meas_r.value.text()\n                            print("SECOND MODEL", meas_r.value.status, flush=True)')
source = source.replace('assert answer.status == 200', 'assert answer.status == 200 and size == uploaded_size')
(HERE / "default_path_release_journey.py").write_text(source, encoding="utf-8")
