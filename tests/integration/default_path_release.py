"""Write a copy of the full journey that presses the workbench release form as it opens.

The journey has met every release condition at that point, and releases the same version
from the other screen right afterwards. So a refusal here is about the first values alone.
"""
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
report["defaultRelease"] = {"request": answer.request.post_data_json, "status": answer.status, "body": answer.text()[:400]}
print("DEFAULT workbenchRelease", report["defaultRelease"], flush=True)
take_shot(dp, "default-release.png")
dp.close()
if answer.status != 200:
    add_finding("default_release", "DEFAULT_REFUSED", "workbench release form as opened", str(report["defaultRelease"]))
'''

source = (HERE / "test_next_core_resume_journey.py").read_text(encoding="utf-8")
assert source.count(ANCHOR) == 1
press = "".join((" " * 28 + line if line else "") + "\n" for line in PRESS.strip("\n").split("\n"))
(HERE / "default_path_release_journey.py").write_text(source.replace(ANCHOR, ANCHOR + press), encoding="utf-8")
