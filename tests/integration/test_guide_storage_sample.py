"""Guide 06, the stored sample check: the folder and run pickers, each answer and the earlier result by its ID.

The server, Node and folder are those of test_storage_sample_browser.py. Trial only; not part of any release check.
"""

import os
from types import SimpleNamespace

import pytest

from guide_walkthrough_steps import COLLECT, Walk, squash
from business_start_support import call
from test_storage_sample_browser import (  # noqa: F401
    MIB, ORIGINAL, ROOT, approval, catalogue, checks, node_runtime, pytestmark, remote, screen, storage,
)

ASK = "표본 점검 요청"


def begin(a, name):
    a.page.add_init_script(COLLECT)
    return Walk(SimpleNamespace(OUT_DIR=ROOT / ".work" / "guide-walkthrough" / name, pages={"requester": a.page},
                                source_sha=os.getenv("GITHUB_SHA", "local")))


def finish(k):
    k.save()
    wrong = [(r["ref"], r.get("error"), r["seen"], r["absent"]) for r in k.rows if r["result"] == "다름"]
    assert k.rows and not wrong, wrong


def open_tab(a, k, person="requester"):
    page = a.page
    a.who.name = person
    page.goto(a.origin + "/studio")
    k.press(page, "조직 계정으로 로그인")
    k.button(page, "로그아웃", 20)
    k.press(page, "Web Desktop")
    if not k.sees(page, "💾 스토리지 기여 원장", 3):
        k.press(page, "내 컴퓨터")
    k.press(page, "💾 스토리지 기여 원장")


def ask(a, k, label=ASK):
    a.node.runtime.observe()  # the operator's loop: the server only trusts a Node seen within a minute
    with a.page.expect_response(lambda r: r.url.endswith("/storage-samples")) as got:
        k.press(a.page, label, 20)
    return got.value


def test_guide_06_sample_check(screen):  # noqa: F811
    a, page = screen, screen.page
    k = begin(a, "sample")
    try:
        def pick():
            open_tab(a, k)
            folder, run = page.get_by_label("점검할 폴더"), page.get_by_label("기록을 남길 실행")
            folder.select_option(a.contribution)
            run.select_option(a.run)
            # The pickers stay inside their box, whatever the names are.
            box = page.get_by_test_id("storage-sample-request").bounding_box()
            sizes = [item.bounding_box() for item in (folder, run)]
            assert all(s["x"] >= box["x"] - 1 and s["x"] + s["width"] <= box["x"] + box["width"] + 1 for s in sizes), (box, sizes)
            return {"상자": box, "칸": sizes}
        k.step("06 표본 고르기", page, "폴더와 끝나지 않은 실행 고르기", pick, [ASK, "제공 폴더는 7일마다 점검해야 합니다."])

        def narrow():
            size = page.viewport_size
            try:
                page.set_viewport_size({"width": 420, "height": 900})
                page.wait_for_timeout(500)
                box = page.get_by_test_id("storage-sample-request").bounding_box()
                sizes = [page.get_by_label(t).bounding_box() for t in ("점검할 폴더", "기록을 남길 실행")]
                page.screenshot(path=str(k.shots / "narrow.png"), full_page=True)
                assert all(s["x"] + s["width"] <= box["x"] + box["width"] + 1 for s in sizes), (box, sizes)
                return {"상자": box, "칸": sizes}
            finally:
                page.set_viewport_size(size)
        k.step("06 표본 좁은 화면", page, "좁은 화면에서 선택 칸이 넘치지 않음", narrow)

        def match():
            answer = ask(a, k)
            assert answer.status == 201, answer.text()[:300]
            a.request = answer.json()["requestId"]
        k.step("06 표본 정상", page, "표본 점검 요청", match, ["정상: 비교한 파일이 모두 기준과 같음"])

        def by_id():
            page.get_by_placeholder("샘플 요청 ID").fill(a.request)
            k.press(page, "샘플 관측 조회")
        k.step("06 예전 결과", page, "요청 ID로 예전 결과 조회", by_id, ["표본 상태:", "증거 기록:", "확인됨 (Evidence verified)"])

        def changed():
            (a.folder / "data.bin").write_bytes(ORIGINAL[::-1])
            answer = ask(a, k)
            assert answer.status == 201
            assert k.sees(page, "불일치: 기준과 다르거나 없는 파일이 있음")
            page.get_by_placeholder("샘플 요청 ID").fill(answer.json()["requestId"])
            k.press(page, "샘플 관측 조회")
            page.wait_for_timeout(1500)
            outcome = squash(page.get_by_test_id("storage-observation-outcome").inner_text())
            assert "불일치" in outcome and "확인됨 (Evidence verified)" in outcome, outcome
            return outcome
        k.step("06 표본 불일치", page, "바뀐 파일의 결과. 증거 확인과 표본 상태를 따로 읽음", changed)

        def lost():
            (a.folder / "data.bin").write_bytes(ORIGINAL)
            before = len(checks(a))
            page.route("**/storage-samples", lambda route: (route.fetch(), route.abort()))
            a.node.runtime.observe()
            k.press(page, ASK, 20)
            assert k.sees(page, "결과를 모름", 20)
            page.unroute("**/storage-samples")
            assert ask(a, k, "같은 요청으로 다시 확인").status in (200, 201)
            assert k.sees(page, "정상: 비교한 파일이 모두 기준과 같음", 20)
            assert len(checks(a)) == before + 1
        k.step("06 결과를 모름", page, "응답을 못 받은 뒤 같은 요청으로 확인", lost)

        def large():
            catalogue(a, "large.bin", b"x" * (MIB + 1))
            assert ask(a, k).status == 422
        k.step("06 1 MiB 초과", page, "1 MiB를 넘는 파일이 있으면 전체가 거절됨", large,
               ["1 MiB를 넘는 파일이 있어 점검 전체가 거절됐습니다: large.bin."])

        def no_run():
            version = call(a, "GET", f"{a.base}/runs/{a.run}", status=200).json()["version"]
            answer = call(a, "POST", f"{a.base}/runs/{a.run}/cancel", {"expectedVersion": version})
            assert answer.status_code in (200, 202), answer.text
            k.press(page, "실행 목록 다시 읽기")
            assert k.sees(page, "끝나지 않은 실행이 없어 요청할 수 없습니다.", 15)
            assert k.off(page, ASK)
        k.step("06 진행 중인 실행 없음", page, "끝나지 않은 실행이 없으면 요청할 수 없음", no_run)

        def other():
            open_tab(a, k, "alice")
            assert k.sees(page, "점검은 폴더를 등록한 사용자만 요청할 수 있고", 15)
            assert k.off(page, ASK)
        k.step("06 다른 사람", page, "폴더를 등록하지 않은 사람", other)
    finally:
        finish(k)


@pytest.mark.parametrize("screen", ["server_not_set"], indirect=True)  # noqa: F811
def test_guide_06_sample_check_not_set(screen):  # noqa: F811
    a = screen
    k = begin(a, "sample-not-set")
    try:
        k.step("06 표본 설정 없음", a.page, "표본 점검이 설정되지 않은 서버",
               lambda: (open_tab(a, k), ask(a, k))[0], ["이 서버에 표본 점검이 설정되지 않았습니다"])
    finally:
        finish(k)
