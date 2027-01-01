"""Follow the user guides 01, 05 and 06 on the real screen, one numbered step at a time.

Every step presses the button by the words the guide uses. A step that needs something the guide does
not say calls `missing()`. A failed step is recorded and the walk goes on, so one run shows every gap.
Nothing here decides acceptance: the environment is synthetic and disposable.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import traceback
from uuid import uuid4

import httpx

from inv.remote_git import GitHubRepository
from test_live_workspace_browser import OnlyTheHostIsReplaced
import guide_journey_base as J

COLLECT = """(() => {
  const seen = window.__seen = new Set();
  const read = () => {
    if (!document.body) return;
    for (const line of document.body.innerText.split('\\n')) { const t = line.trim(); if (t) seen.add(t); }
    for (const el of document.querySelectorAll('[placeholder],[aria-label],[title]'))
      for (const a of ['placeholder', 'aria-label', 'title']) { const t = el.getAttribute(a); if (t) seen.add(t.trim()); }
  };
  setInterval(read, 200); window.__read = read;
})();"""

MAIN = (
    "from pathlib import Path\n"
    'Path("outputs").mkdir(exist_ok=True)\n'
    'Path("outputs/result.txt").write_text("OK")\n'
    'print("OK")\n'
)
WAIT = (
    "import time\n"
    'print("Type a name", flush=True)\n'
    "name = input()\n"
    'print("Received:", name, flush=True)\n'
    "time.sleep(600)\n"
)
THREE_LINES = (
    'print("이름을 넣으세요", flush=True)\n'
    "name = input()\n"
    'print("받은 글자:", name)\n'
)
TWO_FILES = (
    "from pathlib import Path\n"
    'Path("outputs").mkdir(exist_ok=True)\n'
    'Path("outputs/result.txt").write_text("OK")\n'
    'Path("outputs/second.txt").write_text("TWO")\n'
    'print("OK")\n'
)
FAILS = 'raise SystemExit("on purpose")\n'
EXAMPLE = (
    J.CHECKPOINT_PROGRAM.replace("json, os, time\n", "json, os\n")
    .replace('Path("started_from.txt").write_text(str(done))\n', "")
    .replace("        if i == 200:\n            time.sleep(80)\n", "")
)
SLOW_EXAMPLE = EXAMPLE.replace("json, os\n", "json, os, time\n").replace(
    '        save("progress.txt")\n', '        save("progress.txt")\n        time.sleep(12)\n')
assert "sleep" not in EXAMPLE and "started_from" not in EXAMPLE and SLOW_EXAMPLE.count("time.sleep(12)") == 1

PREPARE = "⚡ 실행 준비 요청 (Create + Prepare)"
AGAIN = "승인 상태 다시 확인"
ENQUEUE = "승인된 작업 시작 접수"
SECOND = "2차 최종 승인 확정"


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "")


class Walk:
    def __init__(self, w):
        self.w = w
        self.rows: list[dict] = []
        self.missing_steps: list[dict] = []
        self.preparations: list[str] = []
        self.logins: dict[str, float] = {}
        self.current = "setup"
        self.runs: dict[str, str] = {}
        self.dir = w.OUT_DIR
        self.texts = self.dir / "texts"
        self.shots = self.dir / "screenshots"
        self.texts.mkdir(parents=True, exist_ok=True)
        self.shots.mkdir(parents=True, exist_ok=True)
        self.pressed: list[dict] = []

    # ---- recording -------------------------------------------------------
    def save(self):
        (self.dir / "walkthrough.json").write_text(json.dumps({
            "sourceSha": self.w.source_sha, "operationalAcceptance": False,
            "steps": self.rows, "missingSteps": self.missing_steps,
            "preparations": self.preparations, "pressed": self.pressed,
        }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def prepared(self, text):
        self.preparations.append(text)

    def missing(self, text):
        """The screen needed something the guide does not mention."""
        self.missing_steps.append({"step": self.current, "needed": text})

    def capture(self, page, name):
        try:
            page.evaluate("window.__read && window.__read()")
            seen = page.evaluate("[...(window.__seen || [])]")
            buttons = page.evaluate("""[...document.querySelectorAll('button,[role=tab],select,input,textarea')]
              .filter(e => e.offsetParent !== null)
              .map(e => [e.tagName, (e.innerText || e.getAttribute('aria-label') || e.placeholder || '').trim().slice(0, 120), !!e.disabled])""")
            body = page.locator("body").inner_text()
            (self.texts / f"{name}.json").write_text(json.dumps(
                {"now": body, "seen": seen, "controls": buttons}, ensure_ascii=False, indent=1), encoding="utf-8")
            page.evaluate("window.__seen && window.__seen.clear()")
            page.screenshot(path=str(self.shots / f"{name}.png"), full_page=True)
        except Exception as exc:
            return f"capture failed: {exc}"[:300]
        return None

    def step(self, ref, page, what, fn=None, expect=(), absent=(), wait=15.0):
        """Do one numbered step, then say which of the guide's words are on the screen."""
        self.current = ref
        row = {"ref": ref, "what": what, "result": "정상", "seen": {}, "absent": {}}
        started = time.monotonic()
        try:
            if fn:
                note = fn()
                if note is not None:
                    row["note"] = note
        except Exception as exc:
            row["result"] = "다름"
            row["error"] = (str(exc) or type(exc).__name__)[:1200]
            row["trace"] = traceback.format_exc()[-1500:]
        for text in expect:
            row["seen"][text] = self.sees(page, text, wait if row["result"] == "정상" else 1.0)
        for text in absent:
            row["absent"][text] = text not in squash(page.locator("body").inner_text())
        if not all(row["seen"].values()) or not all(row["absent"].values()):
            row["result"] = "다름"
        row["seconds"] = round(time.monotonic() - started, 1)
        name = f"{len(self.rows) + 1:03d}_{re.sub(r'[^0-9A-Za-z가-힣-]+', '-', ref)}"
        problem = self.capture(page, name)
        if problem:
            row["capture"] = problem
        row["screen"] = name
        self.rows.append(row)
        self.save()
        print(f"[{row['result']}] {ref} {what} {row.get('error', '')[:300]}", flush=True)
        return row["result"] == "정상"

    def skip(self, ref, what, why):
        self.rows.append({"ref": ref, "what": what, "result": "미확인", "why": why})
        self.save()

    # ---- the screen ------------------------------------------------------
    def sees(self, page, text, wait=15.0):
        """The words are on the screen now, or passed by since the last step ended."""
        end = time.monotonic() + wait
        want = squash(text)
        while True:
            try:
                now = page.evaluate("() => { window.__read && window.__read(); return [document.body.innerText, ...(window.__seen || [])]; }")
                if any(want in squash(part) for part in now):
                    return True
            except Exception:
                pass
            if time.monotonic() >= end:
                return False
            time.sleep(0.4)

    def button(self, page, label, wait=15.0):
        """The control the guide names: exact words first, then words inside a longer name."""
        end = time.monotonic() + wait
        while True:
            for how, options in (("그대로", {"exact": True}), ("일부", {})):
                for role in ("button", "tab", "checkbox", "link"):
                    found = page.get_by_role(role, name=label, **options)
                    for i in range(min(found.count(), 12)):
                        if found.nth(i).is_visible():
                            return how, found.nth(i)
            for i in range(min(page.get_by_text(label, exact=True).count(), 6)):
                item = page.get_by_text(label, exact=True).nth(i)
                if item.is_visible():
                    return "글자", item
            if time.monotonic() >= end:
                raise AssertionError(f"단추가 보이지 않음: {label}")
            time.sleep(0.3)

    def press(self, page, label, wait=15.0):
        how, item = self.button(page, label, wait)
        end = time.monotonic() + wait
        while item.is_disabled():
            if time.monotonic() >= end:
                raise AssertionError(f"단추가 꺼져 있음: {label}")
            time.sleep(0.3)
        self.pressed.append({"step": self.current, "label": label, "match": how,
                             "shown": squash(item.inner_text() or item.get_attribute("aria-label") or "")[:120]})
        item.click()
        time.sleep(0.5)

    def off(self, page, label):
        """True if the button is missing or cannot be pressed."""
        found = page.get_by_role("button", name=label)
        return all(not found.nth(i).is_visible() or found.nth(i).is_disabled() for i in range(found.count()))

    def field(self, page, label, value, testid=None):
        """Fill the field the guide names. A field its label does not reach is filled by test id and noted."""
        by_label = page.get_by_label(label)
        target = None
        for i in range(min(by_label.count(), 5)):
            if by_label.nth(i).is_visible() and by_label.nth(i).evaluate("e => ['INPUT','TEXTAREA'].includes(e.tagName)"):
                target = by_label.nth(i)
                break
        if target is None:
            assert testid, f"칸을 찾지 못함: {label}"
            target = page.get_by_test_id(testid).first
            self.pressed.append({"step": self.current, "label": label, "match": "이름표 연결 없음", "shown": testid})
        target.fill(value)

    def fresh(self, actor, need=170):
        """The login ends after 5 minutes. The guides say to log in again and go on; do that between numbered parts."""
        page = self.w.pages[actor]
        if time.monotonic() - self.logins.get(actor, -999) > 300 - need:
            self.w.login_actor(actor, page)
            self.logins[actor] = time.monotonic()
        return page


def walk(w):
    k = Walk(w)
    try:
        _walk(k, w)
    finally:
        k.save()
    return k


def _walk(k: Walk, w):
    req, app1, app2 = w.pages["requester"], w.pages["approver1"], w.pages["approver2"]
    api = lambda actor: {"Authorization": "Bearer " + w.jwt_fix.token(actor), "Idempotency-Key": uuid4().hex}
    k.prepared("일회용 DB, 서버, 노드 1대, 파일 저장소와 합성 로그인 서버")
    k.prepared("계정 5개(요청자, 승인자 2명, 보기 전용, 시험 계정)와 파일 올리기 한도: 운영 도구로 만듦")

    # ---------------------------------------------------------------- shared
    def login(actor):
        page = w.pages[actor]
        page.goto(w.origin + "/", wait_until="domcontentloaded")
        k.press(page, "조직 계정으로 로그인")
        k.button(page, "로그아웃", 20)
        k.logins[actor] = time.monotonic()

    def set_file(page, path, text):
        k.field(page, "새 파일 경로", path, "studio-new-file-path")
        k.press(page, "파일 만들기")
        page.locator("textarea").first.fill(text)

    def remove_files(page):
        while page.get_by_test_id("studio-remove-file").count():
            label = page.get_by_test_id("studio-remove-file").first.inner_text()
            k.press(page, label)

    def studio_to_three(page):
        k.press(page, "🚀 개발 Studio (통합)")
        if not page.get_by_role("button", name="워크스페이스 guide-space 선택").count():
            k.press(page, "1단계", 2) if page.get_by_role("button", name="1단계").count() else page.get_by_test_id("studio-stepper-step-1").first.click()
        k.press(page, "워크스페이스 guide-space 선택")
        k.press(page, "다음: 자원 배치 & 노드 검토 →", 25)
        k.press(page, "다음: 코드 편집 & 실행 설정 →", 25)

    def prepare(page):
        with page.expect_response(lambda r: r.url.endswith("/start/prepare"), timeout=25_000) as got:
            k.press(page, PREPARE, 25)
        assert got.value.status == 201, got.value.text()[:500]
        body = got.value.json()
        return J.extract_run_id(got.value, body), body["approval"]["approvalId"]

    def pick(page, approval):
        k.press(page, "승인 센터")
        k.press(page, "🔄 새로고침")
        page.get_by_test_id(f"approval-item-{approval}").first.click(timeout=15_000)

    def vote(page, approval, label):
        pick(page, approval)
        with page.expect_response(lambda r: r.url.endswith("/decision"), timeout=25_000) as got:
            k.press(page, label, 20)
        assert got.value.status == 200, got.value.text()[:500]

    def both(approval):
        vote(k.fresh("approver1"), approval, "승인 확정")
        vote(k.fresh("approver2"), approval, SECOND)

    def start(page):
        k.press(page, AGAIN, 20)
        k.press(page, ENQUEUE, 20)

    def studio_until(page, state, wait=90):
        end = time.monotonic() + wait
        text = ""
        while time.monotonic() < end:
            k.press(page, "🔄 상태 새로고침")
            text = page.get_by_test_id("studio-execution-status-badge").inner_text()
            if state in text.upper():
                return text
            time.sleep(1.5)
        raise AssertionError(f"{wait}초 안에 {state}가 되지 않음: {text}")

    def open_run(page, run):
        k.press(page, "Runs 실행")
        page.get_by_text(run).first.click(timeout=15_000)
        page.get_by_test_id("run-detail-status-badge").wait_for(timeout=15_000)

    def run_until(page, run, states, wait=90):
        end = time.monotonic() + wait
        text = ""
        open_run(page, run)
        while time.monotonic() < end:
            text = page.get_by_test_id("run-detail-status-badge").inner_text().upper()
            if any(s in text for s in states):
                return text
            time.sleep(1.5)
        raise AssertionError(f"{wait}초 안에 {states}가 되지 않음: {text}")

    def download(page, action):
        with page.expect_download(timeout=25_000) as got:
            action()
        return got.value.path().read_bytes() if hasattr(got.value.path(), "read_bytes") else open(got.value.path(), "rb").read()

    def ready_file(path, text):
        target = w.tmp_path / path
        target.write_bytes(text if isinstance(text, bytes) else text.encode())
        return str(target)

    # ------------------------------------------------------------- 05 §1-3
    k.step("05-1-1~2", req, "로그인", lambda: login("requester"),
           ["클러스터 개요", "🚀 개발 Studio (통합)", "Workspaces (S03)", "파일", "개발 에디터 (S06)", "모델 계보 (S10)",
            "Runs 실행", "승인 센터", "웹 터미널", "+ 새 프로젝트", "로그아웃"],
           ["분산 복구", "자연어 요청", "배포 후보"])

    def logout_back():
        k.press(req, "로그아웃")
        k.button(req, "조직 계정으로 로그인")
        req.go_back()
        time.sleep(1)
        assert req.get_by_role("button", name="로그아웃").count() == 0, "뒤로 가기 뒤 로그인된 화면이 보임"
    k.step("05-1-4", req, "로그아웃하고 뒤로 가기", logout_back)
    login("requester")

    def project():
        k.press(req, "+ 새 프로젝트")
        k.field(req, "프로젝트 코드", "guide-project", "project-code-input")
        k.field(req, "표시 이름", "안내서 확인", "project-display-name-input")
        with req.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as got:
            k.press(req, "프로젝트 생성")
        assert got.value.status == 201, got.value.text()
        w.project_id = got.value.json()["projectId"]
        assert req.get_by_test_id("project-create-modal").count() == 0 or not req.get_by_test_id("project-create-modal").is_visible()
    k.step("05-2-1~3", req, "프로젝트 만들기", project, ["안내서 확인"])

    # What an operator does after a project exists. None of it has a screen; 05 says so in §1 only for accounts.
    ws_holder = w.ws_holder
    ws_holder["api"].git_repositories["sample"] = GitHubRepository(
        alias="sample", projectId=w.project_id, repository="owner/repo", branch="test/synthetic", tokenFile=str(w.git_token_file))
    k.prepared("원격 저장소 별칭 sample을 이 프로젝트에 연결. GitHub 자리는 대역이 받음")
    for actor, role in (("approver1", "approver"), ("approver2", "approver"), ("viewer", "viewer"), ("tester", "operator")):
        answer = httpx.put(f"{w.origin}/v1/projects/{w.project_id}/members/{w.user_ids[actor]}",
                           json={"roleCode": role}, headers=api("requester"), timeout=15)
        assert answer.status_code == 200, answer.text
    for actor, grant in (("requester", "request"), ("approver1", "approve"), ("approver2", "approve"), ("tester", "request")):
        done = json.loads(J.run_cli(
            ["tools/provision_account.py", "--tenant", w.tenant_id, "--project", w.project_id, "--user", w.user_ids[actor],
             "--issuer", w.jwt_fix.issuer, "--sub", actor, "--grant", grant, "--apply", "--reason", "guide walkthrough"],
            env_extra=w.op_env).stdout)
        assert done["linked"] is True, done
    base = ["tools/provision_project_execution.py", "--tenant", w.tenant_id, "--project", w.project_id,
            "--assign-node", w.node_id, "--quota-bytes", str(128 * 1024 ** 2), "--cpu-millis", "1000",
            "--memory-bytes", str(512 * 1024 ** 2)]
    check = json.loads(J.run_cli([*base, "--check"], env_extra=w.op_env, allowed_codes=(0, 1)).stdout)
    J.run_cli([*base, "--apply", "--confirm", check["confirm"], "--reason", "guide walkthrough"], env_extra=w.op_env)
    k.prepared("프로젝트를 만든 뒤 구성원 4명과 요청·승인 권한, 노드 배정, 저장 공간을 운영 도구와 구성원 API로 넣음")

    def workspace():
        k.press(req, "Workspaces (S03)")
        k.press(req, "+ 새 Workspace 생성")
        req.get_by_test_id("workspace-name-input").fill("guide-space")
        with req.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as got:
            req.get_by_test_id("workspace-submit-btn").click()
        assert got.value.status == 201, got.value.text()
        w.workspace_id = got.value.json()["workspaceId"]
        if got.value.json().get("status") != "ready":
            k.press(req, "준비 완료 재시도 (ready 전환)")
        return {"처음 상태": got.value.json().get("status")}
    k.step("05-3-1~4", req, "작업공간 만들기", workspace,
           ["상태: 준비 완료(ready) — 저장소 준비가 끝났습니다. 실행 권한과 입력은 실행을 요청할 때 서버가 따로 확인합니다."])
    k.step("05-부록-2", req, "작업공간 카드에서 번호 보기", expect=[getattr(w, "workspace_id", "-")])
    if not hasattr(w, "workspace_id"):
        return

    # ---------------------------------------------------------------- 01 §1-3
    def choose_project():
        login("requester")
        combo = req.get_by_label("프로젝트").first if req.get_by_label("프로젝트").count() else req.locator("header select").first
        combo.select_option(w.project_id)
    k.step("01-1-1~4", req, "로그인하고 프로젝트 고르기", choose_project,
           ["클러스터 개요", "파일", "Runs 실행", "승인 센터", "로그아웃", "사용자 ("], ["모의"])

    def desktop():
        k.press(req, "Web Desktop")
        if not k.sees(req, "🖥️ 패브릭 및 토폴로지", 3):
            k.press(req, "내 컴퓨터")
        k.press(req, "🖥️ 패브릭 및 토폴로지")
    k.step("01-2-1~3", req, "Web Desktop에서 기기 보기 (이 환경은 1대)", desktop,
           ["기기 1대 중 1대 연결됨", "ONLINE", "마지막 하트비트:", "인증서 만료 (KST):"])
    k.step("01-2-4", req, "상세 진단", lambda: k.press(req, "⚙️ 상세 진단"), ["연결:", "연결됨", "작업 배정:", "가능"])

    def classic():
        if req.get_by_role("button", name="닫기").count() and not req.get_by_role("button", name="📑 클래식 포털 뷰로 전환").count():
            k.missing("상세 진단 창 닫기")
        k.press(req, "📑 클래식 포털 뷰로 전환")
    k.step("01-2-5", req, "클래식 포털로 돌아오기", classic, ["클러스터 개요", "Runs 실행"])
    k.skip("01-2 기기 5대", "기기 5대 중 5대 연결됨", "일회용 환경의 노드는 1대")

    sample = "확인".encode()

    def upload():
        k.press(req, "파일")
        req.get_by_label("올릴 파일").set_input_files(ready_file("check.txt", sample))
    k.step("01-3-1~3", req, "작은 파일 올리기", upload,
           ["올리기가 끝났습니다. 서버가 저장된 내용을 다시 읽어 확인했습니다."], wait=60)
    k.step("01-3-4", req, "새로고침해서 목록 보기", lambda: k.press(req, "새로고침"), ["서버에 올린 파일", "check.txt"])

    def get_file():
        assert download(req, lambda: k.press(req, "내려받기")) == sample, "받은 내용이 다름"
    k.step("01-3-5", req, "내려받기", get_file, ["내려받은 내용의 크기와 SHA-256이 등록된 값과 같습니다."])

    # ---------------------------------------------------------------- 01 §4
    k.fresh("requester", 250)
    k.step("01-4-1", req, "개발 Studio 열기", lambda: k.press(req, "🚀 개발 Studio (통합)"), ["Step 1"])

    def to_two():
        k.press(req, "워크스페이스 guide-space 선택")
        k.press(req, "다음: 자원 배치 & 노드 검토 →", 25)
    k.step("01-4-2", req, "작업공간을 고르고 다음", to_two)
    k.step("01-4-3", req, "CPU와 메모리는 처음 값 그대로 두고 다음",
           lambda: k.press(req, "다음: 코드 편집 & 실행 설정 →", 25), ["새 파일 경로"])
    k.step("05-5-빈 화면", req, "파일을 넣기 전 안내",
           lambda: (None if k.off(req, PREPARE) else (_ for _ in ()).throw(AssertionError("파일이 없는데 준비 단추가 켜짐"))),
           ["실행할 파일이 없습니다. 새 파일을 만들거나 내 PC의 파일을 여세요. 여기 있는 파일이 모두 서버로 보내집니다."])
    k.step("01-4-4~5", req, "scripts/main.py 만들고 네 줄 붙여 넣기", lambda: set_file(req, "scripts/main.py", MAIN))

    def goal_and_prepare():
        k.field(req, "실행 작업 목표 (Run Objective)", "소유자 확인", "studio-run-objective-input")
        w.run1, w.approval1 = prepare(req)
        k.runs["01-4"] = w.run1
    ok = k.step("01-4-6", req, "목표를 적고 실행 준비 요청", goal_and_prepare,
                ["이 값은 실행 승인이 아닙니다. 요청 뒤 두 사람의 승인과 서버의 최종 검사가 남아 있습니다.",
                 "두 사람의 승인 전까지 실행되지 않습니다"])
    if ok or hasattr(w, "approval1"):
        k.step("01-4-7", req, "요청자가 스스로 승인할 수 없는지", lambda: pick(req, w.approval1), ["요청자 승인 차단"])

        def self_vote_off(page):
            assert k.off(page, "승인 확정") and k.off(page, SECOND), "승인 단추를 누를 수 있음"
        k.step("01-4-7 단추", req, "요청자의 승인 단추가 꺼짐", lambda: self_vote_off(req))
        k.fresh("approver1")
        k.step("01-4-8", app1, "첫 번째 승인자 승인", lambda: vote(app1, w.approval1, "승인 확정"), ["현재 1/2 승인"])

        def one_vote():
            k.press(req, "🚀 개발 Studio (통합)")
            if not req.get_by_role("button", name=AGAIN).count():
                k.missing("개발 Studio로 돌아온 뒤 4단계 단추를 누르기")
                req.get_by_test_id("studio-stepper-step-4").first.click()
            k.press(req, AGAIN)
            time.sleep(1)
            assert req.get_by_role("button", name=ENQUEUE).count() == 0, "한 사람 승인으로 시작 단추가 보임"
        k.step("01-4-9", req, "한 사람만 승인했을 때 시작 단추가 없음", one_vote, absent=[ENQUEUE])
        k.fresh("approver2")
        k.step("01-4-10", app2, "두 번째 승인자 승인", lambda: vote(app2, w.approval1, SECOND), ["APPROVED"])
        k.step("01-4-11", req, "승인 상태를 확인하고 시작 접수", lambda: start(req),
               ["서버 승인 상태: approved", "서버가 시작 요청을 접수했습니다 (commandId:"])
        k.step("01-4-12", req, "상태 새로고침으로 끝까지 보기", lambda: studio_until(req, "SUCCEEDED"),
               ["SUCCEEDED", "✓ 산출물 검증 완료 (Output Verified)"])

    # ---------------------------------------------------------------- 01 §5
    k.fresh("requester", 200)
    k.step("01-5-1", req, "Runs 실행에서 방금 끝난 작업 고르기", lambda: open_run(req, w.run1), ["SUCCEEDED"])
    k.step("01-5-2", req, "실시간 SSE 로그", lambda: k.press(req, "2. 실시간 SSE 로그"), ["OK"])

    def get_result():
        k.press(req, "3. 산출물 (Artifacts)")
        assert download(req, lambda: k.press(req, "📥 다운로드")) == b"OK", "받은 내용이 OK가 아님"
    k.step("01-5-3", req, "산출물 내려받기", get_result, ["outputs/result.txt"])
    for label, texts in (("1. 상태 전이 타임라인", []), ("6. 시도 이력", []),
                         ("5. 분산 샤드 & 자원 회수", ["샤드로 나누지 않은 실행입니다."]),
                         ("7. 봉인 기록 (Seal Record)", ["봉인 기록 없음 (Run Not Sealed)"])):
        k.step("05-8-2 " + label[:1], req, label, lambda label=label: k.press(req, label), texts)
    k.step("01-5-4", req, "불변 증거 열람", lambda: k.press(req, "🔍 불변 증거 열람"),
           ["evd_", "출력 무결성 검증 통과 (PASS)", "불변 봉인"], ["정지 확인 중", "정지 확인됨", "정지 확인 못 함"])

    # ---------------------------------------------------------------- 01 §6-7
    k.fresh("requester", 280)

    def wait_file():
        k.press(req, "🚀 개발 Studio (통합)")
        if not k.sees(req, "새 파일 경로", 3):
            studio_to_three(req)
        set_file(req, "scripts/wait.py", WAIT)
        others = [b for b in req.get_by_test_id("studio-remove-file").all()]
        listed = req.get_by_text("scripts/main.py", exact=True)
        if listed.count():
            listed.first.click()
            k.press(req, "scripts/main.py 빼기")
            req.get_by_text("scripts/wait.py", exact=True).first.click()
        return {"빼기 단추 수": len(others), "4번 파일이 남아 있었나": bool(listed.count())}
    k.step("01-6-1~2", req, "wait.py 만들고 다섯 줄 붙여 넣기", wait_file)

    def options():
        box = req.get_by_label("터미널로 실행").first
        box.check(timeout=15_000)
        k.field(req, "최대 실행 시간 (초)", "300", "long-run-timeout-input")
        req.get_by_test_id("studio-run-objective-input").fill("터미널과 취소")
    k.step("01-6-3~4", req, "터미널로 실행 표시, 최대 실행 시간 300", options, ["이 서버의 최대 실행 시간은"])

    def ask2():
        w.run2, w.approval2 = prepare(req)
        k.runs["01-6"] = w.run2
    if k.step("01-6-5", req, "실행 준비 요청", ask2):
        k.fresh("approver1", 200)
        k.step("01-6-6", app1, "첫 번째 승인자 승인", lambda: vote(app1, w.approval2, "승인 확정"))

        def twice():
            pick(app1, w.approval2)
            assert k.sees(app1, "현재 1/2 승인")
            assert k.off(app1, "승인 확정") and k.off(app1, SECOND), "한 사람이 두 번 승인할 수 있음"
        k.step("01-6-7 · 01-7", app1, "첫 번째 승인자가 다시 승인해 보기", twice, ["자가 승인 차단", "현재 1/2 승인"])
        k.fresh("approver2", 200)
        k.step("01-6-8", app2, "두 번째 승인자 승인", lambda: vote(app2, w.approval2, SECOND))
        k.step("01-6-9", req, "시작 접수", lambda: start(req))

        def type_name():
            assert k.sees(req, "Type a name", 70), "Type a name이 나오지 않음"
            entry = req.get_by_test_id("terminal-command-input")
            entry.fill("Alice")
            entry.press("Enter")
        k.step("01-6-10", req, "터미널에 이름 넣기", type_name, ["Received: Alice"], wait=25)

        def cancel():
            open_run(req, w.run2)
            k.step_inner = k.sees(req, "전체 남은 시간", 5)
            k.press(req, "⛔ Run 취소 (S04)")
            k.press(req, "즉시 취소 실행")
            return {"취소 전에 전체 남은 시간이 보였나": k.step_inner}
        k.step("01-6-11", req, "실행 취소", cancel,
               ["취소 요청이 전달되었습니다. 장비 정지는 결과 상태로 확인합니다.", "CANCELLED", "정지 확인됨",
                "사용자가 작업을 취소했습니다."], wait=60)
        k.step("05-8-2 취소한 실행의 증거", req, "취소한 실행의 증거 보기", lambda: k.press(req, "🔍 불변 증거 열람"), ["정지 확인됨"])
        k.step("05-8 목록", req, "실행 목록의 취소 표시", lambda: k.press(req, "Runs 실행"), ["기기의 정지는 상세에서 확인"])
        k.step("05-6 취소 뒤 터미널", req, "개발 Studio의 터미널 화면", lambda: k.press(req, "🚀 개발 Studio (통합)"))

    # ---------------------------------------------------------------- 01 가
    k.fresh("requester", 200)
    k.step("01-가", req, "재배포 전 긴 작업 상태 조회",
           lambda: (k.press(req, "보안·감사 (S08)"), k.press(req, "재배포 전 긴 작업 상태 조회"))[0],
           ["실행 중인 긴 작업:", "새 긴 작업 시작:"])

    # ---------------------------------------------------------------- 05 §4 Git
    k.fresh("requester", 250)

    def open_files():
        k.press(req, "개발 에디터 (S06)")
        open_run(req, w.run1)
        k.press(req, "편집기에서 열기")
        k.press(req, "현재 차수의 파일 열기")
    k.step("05-4-1~2", req, "성공한 실행의 파일 열기", open_files, ["EXPLORER", "main.py"])

    def edit():
        req.get_by_text("main.py", exact=True).first.click()
        text = req.get_by_test_id("workspace-buffer")
        text.fill(MAIN + "# edited\n")
        k.press(req, "Git 게시 제안")
        req.get_by_test_id("git-remote-alias-input").fill("sample")
        req.get_by_test_id("commit-base-input").fill(OnlyTheHostIsReplaced.base)
        assert k.sees(req, "저장하지 않은 변경이 있으면 먼저 저장하세요.", 5), "저장하라는 안내가 없음"
        assert k.off(req, "서버 Git 제안 등록"), "저장하지 않았는데 등록 단추가 켜짐"
        k.press(req, "취소")
    k.step("05-4-3", req, "파일을 고치고 저장 전 상태 보기", edit)
    k.step("05-4-4", req, "저장", lambda: k.press(req, "파일 저장"), ["✔ 커널 체크아웃 파일 저장 완료 (Revision:"])

    def propose():
        k.press(req, "Git 게시 제안")
        assert k.sees(req, "서버에 등록된 원격 저장소 alias", 5)
        req.get_by_test_id("git-remote-alias-input").fill("sample")
        req.get_by_test_id("commit-base-input").fill(OnlyTheHostIsReplaced.base)
        with req.expect_response(lambda r: r.url.endswith("/git") and r.request.method == "POST", timeout=30_000) as got:
            k.press(req, "서버 Git 제안 등록")
        assert got.value.status == 201, got.value.text()
        w.git = got.value.json()["operationId"]
        assert k.off(req, "Git 제안 적용"), "승인 전에 적용 단추가 켜짐"
    if k.step("05-4-5", req, "Git 게시 제안", propose):
        for page, actor in ((app1, "approver1"), (app2, "approver2")):
            k.fresh(actor)

            def git_vote(page=page):
                k.press(page, "개발 에디터 (S06)")
                k.field(page, "Git 제안 번호", w.git)
                k.press(page, "Git 제안 열기")
                k.press(page, "Git 제안 승인")
            k.step(f"05-4-6 {actor}", page, "Git 제안 승인", git_vote, ["승인 1/2" if actor == "approver1" else "승인 2/2"])

        def not_allowed():
            k.press(app2, "Git 제안 적용", 20)
        k.step("05-4 적용 권한 없음", app2, "승인자가 적용을 눌러 봄", not_allowed,
               ["제안한 사람만 원격에 적용할 수 있습니다."])

        def apply():
            k.press(req, "Git 제안 열기")
            k.press(req, "Git 제안 적용", 20)
            if not k.sees(req, "원격 커밋", 10):
                k.press(req, "원격 Git 결과 확인")
        k.step("05-4-6 적용", req, "Git 제안 적용과 결과 확인", apply, ["원격 커밋", "c" * 40])

    # ---------------------------------------------------------------- 05 §5, §7, §8 with files from the PC
    k.fresh("requester", 280)

    def from_pc():
        studio_to_three(req)
        remove_files(req)
        req.get_by_test_id("studio-open-file").set_input_files(ready_file("pc_task.py", TWO_FILES))
    k.step("05-5-4", req, "내 PC에서 열기로 파일 넣기", from_pc, ["내 PC에서 열기", "pc_task.py"])

    def binary():
        req.get_by_test_id("studio-open-file").set_input_files(ready_file("picture.bin", b"\xff\xfe\x00\x81"))
    k.step("05-5 실패 1", req, "글자가 아닌 파일을 열어 보기", binary, ["이 화면에서는 텍스트 파일만 보낼 수 있습니다"])

    def ask3():
        req.get_by_test_id("studio-run-objective-input").fill("결과 두 개")
        k.press(req, "준비 상태 다시 확인", 20)
        w.run3, w.approval3 = prepare(req)
        k.runs["05-5"] = w.run3
    if k.step("05-5-5", req, "준비 상태 다시 확인 뒤 실행 준비 요청", ask3):
        def go_to_approval():
            k.press(req, "작업 내용 확인 및 승인", 20)
        k.step("05-5-6", req, "작업 내용 확인 및 승인 단추", go_to_approval, ["거버넌스 승인 센터 (S04-FE)", "남은 시간:"])
        k.fresh("approver1")
        k.step("05-7-1~3", app1, "승인자 1", lambda: vote(app1, w.approval3, "승인 확정"), ["PENDING", "남은 시간:", "현재 1/2 승인"])
        k.fresh("approver2")
        k.step("05-7-5", app2, "승인자 2", lambda: vote(app2, w.approval3, SECOND), ["APPROVED"])

        def start3():
            k.press(req, "🚀 개발 Studio (통합)")
            if not req.get_by_role("button", name=AGAIN).count():
                req.get_by_test_id("studio-stepper-step-4").first.click()
            start(req)
            studio_until(req, "SUCCEEDED")
        k.step("05-5-7", req, "시작 접수와 완료", start3, ["✓ 산출물 검증 완료 (Output Verified)"])

        def two_buttons():
            k.press(req, "📥 결과 파일 다운로드 (Bytes)")
            assert download(req, lambda: k.press(req, "outputs/second.txt")) == b"TWO"
        k.step("05-8-1", req, "결과 두 개에서 골라 내려받기", two_buttons, ["outputs/result.txt", "outputs/second.txt"])

    # ---------------------------------------------------------------- 05 §6 terminal
    k.fresh("requester", 280)

    def ask4():
        studio_to_three(req)
        remove_files(req)
        set_file(req, "scripts/talk.py", THREE_LINES)
        req.get_by_label("터미널로 실행").first.check(timeout=15_000)
        req.get_by_test_id("studio-run-objective-input").fill("세 줄 예제")
        w.run4, w.approval4 = prepare(req)
        k.runs["05-6"] = w.run4
    if k.step("05-6-1~2", req, "세 줄 예제를 터미널로 요청", ask4):
        both(w.approval4)

        def talk():
            start(req)
            assert k.sees(req, "이름을 넣으세요", 70), "안내가 나오지 않음"
            k.press(req, "♿ 스크린리더 텍스트 뷰")
            assert k.sees(req, "💻 터미널 보기", 5)
            k.press(req, "💻 터미널 보기")
            entry = req.get_by_test_id("terminal-command-input")
            entry.fill("Alice")
            entry.press("Enter")
        k.step("05-6-3~4", req, "터미널에 글자 넣기", talk, ["받은 글자: Alice", "프로그램이 끝났습니다"], wait=40)

    def terminal_tab():
        k.press(req, "웹 터미널")
    k.step("05-6-3 탭", req, "웹 터미널 탭", terminal_tab, ["승인 실행(Run)"])

    # ---------------------------------------------------------------- 05 §9-11
    k.fresh("requester", 280)
    model = b"guide walkthrough model file\n" * 4096
    digest = hashlib.sha256(model).hexdigest()

    def upload2():
        k.press(req, "파일")
        req.get_by_label("올릴 파일").set_input_files(ready_file("guide-model.bin", model))
        assert k.sees(req, "올리기가 끝났습니다. 서버가 저장된 내용을 다시 읽어 확인했습니다.", 60)
        k.press(req, "새로고침")
        assert k.sees(req, "guide-model.bin", 10)
        for item in req.get_by_test_id("user-files-list").locator("li").all():
            if "guide-model.bin" in item.inner_text():
                w.uri = re.search(r"inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}", item.inner_text()).group(0)
    k.step("05-9-1~4", req, "모델 파일 올리고 주소 보기", upload2, ["guide-model.bin", "inv://files/"])

    def dataset():
        k.press(req, "모델 계보 (S10)")
        k.press(req, "🗂️ 데이터셋 · 저장 모델 확정")
        k.field(req, "데이터셋 이름", "guide-data", "input-dataset-name")
        req.get_by_test_id("select-dataset-sensitivity").select_option("synthetic")
        k.press(req, "데이터셋 생성")
        assert k.sees(req, "데이터셋이 등록되었습니다.")
        assert req.get_by_test_id("input-dataset-version-dataset-id").input_value().startswith("dst_"), "데이터셋 ID가 자동으로 채워지지 않음"
    k.step("05-10-2~5", req, "데이터셋 등록", dataset, ["1. 데이터셋 등록 (POST /datasets)", "데이터셋이 등록되었습니다.", "dst_"])

    def dataset_version():
        for label, value, testid in (("버전", "1.0.0", "input-dataset-version-tag"), ("바이트 크기", str(len(model)), "input-dataset-version-bytes"),
                                     ("레코드 수", "4096", "input-dataset-version-records"), ("내용 SHA-256", digest, "input-dataset-version-sha256"),
                                     ("저장 위치 URI (uri)", w.uri, "input-dataset-version-uri")):
            assert k.sees(req, label, 2), f"칸 이름이 없음: {label}"
            req.get_by_test_id(testid).fill(value)
        k.press(req, "데이터셋 버전 등록")
    k.step("05-10-6", req, "데이터셋 버전 등록", dataset_version,
           ["데이터셋 버전이 등록되었습니다.", "출처 구분: 등록한 사람이 신고한 값입니다 (metadataSource=declared)",
            "저장소 메타데이터 대조(storageMetadataMatched)", "true"])

    k.fresh("approver1", 280)

    def suite():
        k.press(app1, "모델 계보 (S10)")
        k.press(app1, "🧪 W5 평가 실행 (Eval)")
        app1.get_by_test_id("input-suite-name").fill("guide-suite")
        app1.get_by_test_id("input-suite-version").fill("1.0")
        app1.get_by_test_id("input-suite-case-key-0").fill("greeting")
        app1.get_by_test_id("input-suite-case-input-0").fill("인사해 주세요")
        app1.get_by_test_id("input-suite-case-must-contain-0").fill("안녕")
        k.press(app1, "평가 묶음 만들기")
        app1.get_by_test_id("created-suite-id").wait_for(timeout=15_000)
    k.step("05-11-1", app1, "평가 묶음 만들기", suite,
           ["1. 평가 묶음 만들기", "답에 꼭 있어야 하는 말 (한 줄에 하나)", "답에 있으면 안 되는 말 (한 줄에 하나)"])

    def evaluation():
        app1.get_by_test_id("input-eval-adapter").select_option("claude-code")
        time.sleep(2)
        assert app1.get_by_test_id("btn-start-eval-run").is_disabled(), "평가 도구가 없는데 시작 단추가 켜짐"
    k.step("05-11-2", app1, "평가 시작 단추가 이유와 함께 꺼짐", evaluation,
           ["2. 평가 실행", "평가를 시작할 수 없습니다.", "3. 이 프로젝트의 평가 결과"])

    def register():
        k.press(app1, "📦 버전 등록 (W2 Register)")
        app1.get_by_test_id("model-create-name").fill("guide-model")
        with app1.expect_response(lambda r: r.url.endswith("/models") and r.request.method == "POST") as got:
            k.press(app1, "모델 만들기")
        assert got.value.status == 201, got.value.text()
        w.model_id = got.value.json()["modelId"]
        now = app1.get_by_test_id("input-model-id").input_value()
        if now != w.model_id:
            k.missing("만든 모델의 번호를 모델 ID 칸에 넣기")
            app1.get_by_test_id("input-model-id").fill(w.model_id)
        app1.get_by_test_id("input-register-version").fill("1.0.0")
        app1.get_by_test_id("input-register-sha256").fill(digest)
        assert k.sees(app1, "모델 파일 속성에서 실제 크기(바이트)를 확인해 양의 정수로 입력하세요.", 10), "크기 안내가 없음"
        for empty in ("", "0"):
            app1.get_by_test_id("input-register-bytesize").fill(empty)
            assert app1.get_by_role("button", name="모델 버전 등록 (POST /versions)").is_disabled(), f"크기 {empty!r}로 등록 단추가 켜짐"
        app1.get_by_test_id("input-register-bytesize").fill(str(len(model)))
        time.sleep(6)
        app1.get_by_test_id("select-register-run").select_option(w.run1)
        for testid in ("select-register-dataset-version", "select-register-git-operation"):
            values = app1.get_by_test_id(testid).locator("option").evaluate_all("l => l.map(o => o.value).filter(Boolean)")
            assert values, f"목록이 비어 있음: {testid}"
            app1.get_by_test_id(testid).select_option(values[0])
    def known_size():
        k.press(req, "모델 계보 (S10)")
        k.press(req, "📦 버전 등록 (W2 Register)")
        req.get_by_test_id("input-register-sha256").fill(digest)
        assert k.sees(req, "SHA-256이 일치하는 서버 파일의 바이트 크기입니다.", 15)
        box = req.get_by_test_id("input-register-bytesize")
        assert box.input_value() == str(len(model)) and not box.is_editable(), box.input_value()
    k.fresh("requester", 200)
    k.step("05-11-3 크기 자동", req, "파일을 올린 사람의 화면이 크기를 채움", known_size, ["SHA-256이 일치하는 서버 파일의 바이트 크기입니다."])
    k.step("05-11-3 고르기", app1, "모델 만들고 근거 고르기", register,
           ["이 버전을 만든 실행 (이 프로젝트에서 성공한 실행만)", "학습에 쓴 데이터 버전 (이 프로젝트)",
            "모델을 만든 코드의 Git 게시 (이 프로젝트에서 원격 적용까지 끝난 것만)", "평가 (이 프로젝트에서 통과한 평가만)",
            "이대로 등록하면 릴리스할 수 없습니다."])

    def register_go():
        with app1.expect_response(lambda r: r.url.endswith("/versions") and r.request.method == "POST") as got:
            k.press(app1, "모델 버전 등록 (POST /versions)", 20)
        assert got.value.status == 201, got.value.text()
    k.step("05-11-3 등록", app1, "평가 없이 시험용 버전 등록", register_go)

    k.fresh("approver1", 200)

    def commit():
        k.press(app1, "모델 계보 (S10)")
        k.press(app1, "🗂️ 데이터셋 · 저장 모델 확정")
        for label, value, testid in (("모델 ID", w.model_id, "input-commitment-model-id"), ("모델 버전", "1.0.0", "input-commitment-version"),
                                     ("모델 파일 URI", w.uri, "input-measurement-uri")):
            assert k.sees(app1, label, 2), f"칸 이름이 없음: {label}"
            app1.get_by_test_id(testid).fill(value)
        k.press(app1, "저장 파일 측정")
        assert k.sees(app1, "측정 완료", 20)
        app1.get_by_test_id("input-commitment-license").fill("Apache-2.0")
        w.classification = app1.get_by_test_id("select-commitment-classification").input_value() if app1.get_by_test_id("select-commitment-classification").count() else "internal"
        k.press(app1, "저장 모델 확정 기록")
    k.step("05-11-4", app1, "저장 파일 측정과 확정", commit,
           ["3. 저장 모델 확정", "측정 완료", "저장 모델 확정이 기록되었습니다", "라이선스 정책", "분류 등급"])

    def pin():
        for field, value in (("input-model-id", w.model_id), ("input-version", "1.0.0")):
            if app1.get_by_test_id(field).input_value() != value:
                app1.get_by_test_id(field).fill(value)
        k.press(app1, "📌 보존 고정 (W4 Pin)")
        app1.get_by_test_id("input-pin-until").fill("2027-12-31T23:59:59Z")
        with app1.expect_response(lambda r: r.url.endswith("/retention-pin")) as got:
            k.press(app1, "보존 고정 연장 (POST /retention-pin)")
        assert got.value.status in (200, 201), got.value.text()
    k.step("05-11-5", app1, "보존 고정", pin)

    def release():
        k.press(app1, "🚀 모델 릴리스 (Release)")
        empty = [app1.get_by_test_id("input-release-license").input_value(), app1.get_by_test_id("select-release-classification").input_value()]
        assert empty == ["", ""], empty
        app1.get_by_test_id("input-release-license").fill("Apache-2.0")
        app1.get_by_test_id("select-release-classification").select_option(w.classification)
        app1.get_by_test_id("release-missing-conditions").wait_for(timeout=15_000)
        assert app1.get_by_test_id("btn-release-model").is_disabled(), "평가가 없는데 릴리스 단추가 켜짐"
    k.step("05-11-6", app1, "릴리스의 빠진 조건", release, ["빠진 조건:", "버전을 등록할 때만 연결할 수 있습니다", "모델 릴리스 (POST /release)"])
    k.step("05-11-7", app1, "배포 기록의 빠진 조건", lambda: k.press(app1, "📤 배포 기록 (Deploy)"),
           ["빠진 조건:", "배포 승인 요청 (POST /deployment-approvals)"])
    def desktop_release():
        k.press(app1, "Web Desktop")
        app1.get_by_label("앱 도크").get_by_role("button", name="Model Studio").click()
        app1.get_by_test_id("workbench-tab-registry").click()
        app1.get_by_test_id("vf-cl-03-model-id-input").fill(w.model_id)
        app1.get_by_test_id("vf-cl-03-version-input").fill("1.0.0")
        assert k.sees(app1, "저장 확정 기록을 읽지 못했습니다.", 15) or k.sees(app1, "저장 확정 기록의 라이선스 정책과 분류를 사용합니다.", 1)
        box = app1.get_by_test_id("release-license-input")
        shown = {"고칠 수 있음": box.is_editable(), "값": box.input_value(), "단추 꺼짐": app1.get_by_test_id("release-model-btn").is_disabled()}
        k.press(app1, "📑 클래식 포털 뷰로 전환")
        return shown
    k.fresh("approver1", 200)
    k.step("05-11-6 바탕화면", app1, "가상 바탕화면의 Model Studio에서 릴리스 칸 보기", desktop_release, ["저장 확정 기록을 읽지 못했습니다."])
    k.skip("05-11-6~7 완료", "릴리스와 배포 기록을 끝까지", "평가 도구가 없는 서버라 안내서대로 여기서 멈춤")

    # ---------------------------------------------------------------- 06 the seal
    def sealed():
        answer = httpx.post(f"{w.origin}/v1/projects/{w.project_id}/runs/{w.run1}/record", json={"roles": {}},
                            headers=api("approver1"), timeout=20)
        assert answer.status_code in (200, 201), answer.text[:500]
        return {"응답": answer.status_code}
    k.fresh("requester", 250)
    k.step("06 봉인 만들기", req, "승인자가 공식 API로 봉인 (안내서의 방법)", sealed)

    def seal_check():
        open_run(req, w.run1)
        k.press(req, "7. 봉인 기록 (Seal Record)")
        k.press(req, "🔍 무결성 검증", 20)
    k.step("06 봉인 대조", req, "봉인한 파일 대조", seal_check, ["✔ 일치 (Verified)"])
    viewer = w.pages["viewer"]

    def viewer_check():
        login("viewer")
        k.press(viewer, "Runs 실행")
    k.step("06 보기 전용", viewer, "보기 전용 구성원은 실행 목록을 열 수 없음", viewer_check,
           ["Run 작업 목록을 볼 권한 없음", "[AUTH-0030] Project permission is unavailable"], ["통신할 수 없"])
    k.step("05-7 보기 전용", viewer, "보기 전용 구성원의 승인 센터", lambda: k.press(viewer, "승인 센터"),
           ["승인 목록 동기화 실패", "승인 안건을 볼 권한 없음"], ["통신할 수 없"])

    # ---------------------------------------------------------------- 06 the desktop windows
    made = httpx.post(f"{w.origin}/v1/pools", json={"projectId": w.project_id, "name": "guide-pool"}, headers=api("requester"), timeout=15)
    pool = made.json().get("poolId", "") if made.status_code == 201 else ""
    joined = httpx.put(f"{w.origin}/v1/pools/{pool}/members/{w.node_id}", json={}, headers=api("requester"), timeout=15).status_code if pool else None
    k.prepared(f"자원 풀 1개: 만드는 화면이 없어 API로 만듦 (HTTP {made.status_code}, 구성원 {joined})")
    k.fresh("requester", 200)

    def pools():
        k.press(req, "Web Desktop")
        if not k.sees(req, "🏊 자원 풀 & 배치 계획", 3):
            k.press(req, "내 컴퓨터")
        k.press(req, "🏊 자원 풀 & 배치 계획")
        assert k.sees(req, "볼 자원 풀의 ID를 입력하면 용량과 구성원을 조회합니다.", 5)
        req.get_by_test_id("pool-id-input").fill(pool)
        for name in ("조회", "용량 조회", "보기"):
            if req.get_by_role("button", name=name).count():
                k.press(req, name)
                break
        else:
            req.get_by_test_id("pool-id-input").press("Enter")
    k.step("06 자원 풀", req, "풀 ID를 넣어 보기", pools,
           ["CPU·RAM만 실측 (CPU and RAM measured)", "GPU 사용량은 측정하지 않음", "0 GPU"])
    def placement():
        box = req.get_by_test_id("resource-explorer-root")
        values = box.locator("input[type=number]").evaluate_all("l => l.map(e => [e.previousElementSibling?.innerText || e.parentElement.innerText.trim().slice(0, 30), e.value, e.disabled])")
        strategy = box.locator("select").evaluate_all("l => l.map(e => e.value)")
        by = {name.split("\n")[0].strip(): [value, off] for name, value, off in values}
        assert [by[n][0] for n in ("CPU (mC)", "RAM (GB)", "GPU 장수")] == ["0", "0", "0"], values
        assert by["샤드 수 (Shards)"] == ["1", True] and "single_node" in strategy, (values, strategy)
        return {"칸": values, "전략": strategy}
    k.step("06 배치 계획", req, "배치 계획의 처음 값", placement,
           ["🏊 자원 풀 & 배치 계획", "단일 노드 (single_node)", "실행마다 계획을 한 번만 만들 수 있습니다."], wait=5)

    def folder():
        k.press(req, "💾 스토리지 기여 원장")
        path, button = req.get_by_test_id("storage-path-input"), req.get_by_test_id("register-contribution-btn")
        time.sleep(2)
        assert path.input_value() == "" and button.is_disabled(), "빈 경로로 등록 단추가 켜짐"
        hint = path.get_attribute("placeholder")
        path.fill("/contribution")
        assert button.is_enabled(), "경로를 적었는데 등록 단추가 꺼짐"
        path.fill("")
        return {"예시": hint, "용량 칸": req.get_by_test_id("storage-capacity-input").input_value()}
    k.step("06 제공 폴더", req, "빈 경로와 꺼진 등록 단추", folder, wait=5)
    k.step("06 저장 표본", req, "스토리지 기여 원장", lambda: k.press(req, "💾 스토리지 기여 원장"), ["표본 점검 요청", "제공 폴더는 7일마다 점검해야 합니다."], wait=8)

    def repair():
        req.get_by_role("button", name="Model Studio").last.click()
        k.press(req, "복제본 복구 계획")
    k.step("06 복제본 복구 계획", req, "복제본 복구 계획 탭", repair)

    def no_models():
        k.press(req, "모델 실행과 재시도")
        assert k.sees(req, "이 서버에는 모델 실행이 설정되어 있지 않습니다.", 20)
        button = req.get_by_role("button", name="실행 준비", exact=True)
        assert button.count() == 1 and button.is_disabled(), "모델 폴더가 없는데 준비 단추가 켜짐"
    k.step("05-13 설정 없는 서버", req, "모델 폴더가 없는 서버의 꺼진 단추와 이유", no_models)
    k.step("06 배포 화면", req, "앱 내 릴리스 수락 미지원",
           lambda: (k.press(req, "📑 클래식 포털 뷰로 전환"), k.press(req, "내부망 배포"))[0],
           ["이번 판에서는 앱에서 배포 인수를 진행하지 않습니다."])
    def stop_reason():
        k.press(req, "보안·감사 (S08)")
        req.get_by_test_id("input-kill-switch-approval-id").fill(str(uuid4()))
        time.sleep(2)
        req.get_by_test_id("emergency-kill-switch-toggle-btn").click()
        req.get_by_test_id("kill-switch-modal").wait_for()
        assert k.sees(req, "운영자 요청으로 긴급 발동 확정", 5), "사유를 고르지 않았을 때의 단추 이름이 다름"
        options = req.locator("select:visible option").all_inner_texts()
        req.get_by_test_id("kill-switch-cancel-btn").click()
        return {"고를 수 있는 것": options}
    k.step("06 비상 정지 사유", req, "승인 내용을 화면이 모를 때의 사유 칸 (누르지 않고 닫음)", stop_reason, ["운영자 요청으로 긴급 발동 확정"])
    k.step("05-5 노드 자리", req, "Nodes 인벤토리의 자리 수", lambda: k.press(req, "Nodes 인벤토리"),
           ["동시 실행 한도 1 · 이 프로젝트가 쓰는 자리 0", "서버 판정: 새 작업을 받을 수 있음"])

    # ---------------------------------------------------------------- 06 a failed run
    k.fresh("requester", 280)

    def ask5():
        studio_to_three(req)
        remove_files(req)
        set_file(req, "scripts/fail.py", FAILS)
        req.get_by_test_id("studio-run-objective-input").fill("일부러 실패")
        w.run5, w.approval5 = prepare(req)
    if k.step("06 실패한 실행 요청", req, "일부러 실패하는 작업", ask5):
        both(w.approval5)

        def failed():
            start(req)
            run_until(req, w.run5, ("FAILED",))
            time.sleep(3)
            assert k.off(req, "재시도 실행 준비"), "꺼져 있어야 할 단추가 켜짐"
            box = req.get_by_test_id("model-run-panel")
            return {"예전 단추 '입력 사양 미관측'": req.get_by_role("button", name="입력 사양 미관측").count(),
                    "모델 실행 재시도 상자": squash(box.first.inner_text())[:900] if box.count() else "없음"}
        k.step("06 실패한 실행", req, "실패한 실행에서 누를 수 있는 재시도가 없음", failed, ["FAILED", "정지 확인됨"])

    # ---------------------------------------------------------------- 05 appendix, then §12
    def example(code, goal, seconds=None):
        studio_to_three(req)
        remove_files(req)
        set_file(req, "inv-checkpoint-v1.enabled", "1")
        set_file(req, "main.py", code.replace("여기에-작업공간-번호", w.workspace_id))
        k.press(req, "📄 inv-checkpoint-v1.enabled")
        w.marker_warning = k.sees(req, "실행할 수 있는 파일을 선택하세요", 5)
        k.press(req, "📄 main.py")
        if seconds:
            k.field(req, "최대 실행 시간 (초)", seconds, "long-run-timeout-input")
        req.get_by_test_id("studio-run-objective-input").fill(goal)
        return prepare(req)

    def ask6():
        w.run6, w.approval6 = example(EXAMPLE, "부록 예제")
        assert w.marker_warning, "표시 파일을 고른 채로 나온다는 경고가 없음"
    k.fresh("requester", 280)
    if k.step("05-부록", req, "부록 예제를 그대로 요청", ask6):
        both(w.approval6)
        k.step("05-부록 실행", req, "부록 예제를 실제 노드에서 돌리기", lambda: (start(req), studio_until(req, "SUCCEEDED"))[1],
               ["SUCCEEDED", "✓ 산출물 검증 완료 (Output Verified)"])

        def answer():
            open_run(req, w.run6)
            k.press(req, "3. 산출물 (Artifacts)")
            return {"산출물 화면": squash(req.get_by_test_id("run-detail-artifacts-panel").inner_text())[:600]}
        k.step("05-부록 결과", req, "부록 예제의 산출물", answer)

    k.fresh("requester", 290)

    def ask7():
        w.run7, w.approval7 = example(SLOW_EXAMPLE, "멈춤과 재개", "300")
    if not k.step("05-12 준비", req, "저장점 뒤 12초씩 쉬는 예제로 요청 (안내서: 멈춤 시험에는 오래 걸리는 작업)", ask7):
        return
    both(w.approval7)

    tester = w.pages["tester"]

    def waiting_to_prepare():
        login("tester")
        studio_to_three(tester)
        remove_files(tester)
        set_file(tester, "scripts/main.py", MAIN)
        tester.get_by_test_id("studio-run-objective-input").fill("연결 끊긴 노드")
        k.button(tester, PREPARE, 20)

    def prepare_without_node():
        k.press(tester, PREPARE, 25)
        found = [text for text in ("현재 노드의 실행 한도를 확인할 수 없습니다.", "Node delivery unconfirmed; observe the same command") if k.sees(tester, text, 20)]
        assert found, "안내서의 두 글이 모두 보이지 않음"
        assert tester.locator("textarea").first.input_value() == MAIN, "편집한 내용이 남지 않음"
        return {"보인 글": found, "안내": [squash(t)[:400] for t in tester.locator("[role=alert]").all_inner_texts()]}

    def cut():
        start(req)
        run_until(req, w.run7, ("RUNNING",), 40)
        waiting_to_prepare()
        time.sleep(max(0, 45 - (time.monotonic() - k.logins["tester"])))
        w.kill_node()
    k.step("05-12 끊김", req, "돌고 있는 작업의 노드를 끊음 (준비)", cut)
    k.prepared("재개를 보려고 일회용 노드 프로그램을 강제로 끄고 70초 뒤 다시 켬")

    k.step("05-5 노드 연결 없음", tester, "노드가 끊긴 직후 실행 준비", prepare_without_node, wait=2)

    def watch_loss():
        k.press(req, "Nodes 인벤토리")
        at = time.monotonic()
        first = k.sees(req, "최근 15초 안에 받은 상태 보고가 없음", 30)
        t1 = time.monotonic() - at
        second = k.sees(req, "서버가 오프라인으로 판정함", 45)
        t2 = time.monotonic() - at
        assert first and second, (first, second)
        return {"끊은 뒤 첫 이유(초)": round(t1, 1), "서버 판정 이유(초)": round(t2, 1)}
    k.step("05-5 OFFLINE", req, "OFFLINE이 두 단계로 바뀌는지", watch_loss, ["OFFLINE"])
    k.fresh("requester", 200)
    k.step("05-12 기다림", req, "기다리는 동안의 안내", lambda: open_run(req, w.run7),
           ["기기와 연결이 끊겨 기기가 돌아오기를 기다리는 중입니다. 작업이 계속되고 있는지 멈췄는지는 다시 연결된 뒤에 확인됩니다."])
    time.sleep(max(0, 72 - (time.monotonic() - w.killed_at)))
    w.start_node()

    def recovering():
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            k.press(req, "Runs 실행")
            if k.sees(req, "복구 중", 5):
                break
        run_until(req, w.run7, ("RECOVERING",), 60)
    k.step("05-12-1~2", req, "복구 중인 실행 열기", recovering, ["RECOVERING", "번 저장점부터 이어서 실행합니다."], wait=20)

    def repair_file():
        k.press(req, "편집기에서 열기")
        k.press(req, "현재 차수의 파일 열기")
        req.get_by_text("main.py", exact=True).first.click()
        text = req.get_by_test_id("workspace-buffer")
        text.fill(text.input_value() + 'Path("corrected.txt").write_text("yes")\n')
        k.press(req, "파일 저장")
    k.step("05-12-3", req, "파일을 고쳐 저장", repair_file, ["✔ 커널 체크아웃 파일 저장 완료 (Revision:"])
    checkout_used = req.get_by_label("체크아웃 번호").input_value()
    k.fresh("requester", 280)

    early = req.context.new_page()  # a tab that has the file open from before the resume is prepared
    early.add_init_script(COLLECT)
    early.set_default_timeout(25_000)

    def open_before():
        w.login_actor("requester", early)
        k.press(early, "개발 에디터 (S06)")
        early.get_by_label("실행 번호").fill(w.run7)
        early.get_by_label("체크아웃 번호").fill(checkout_used)
        k.press(early, "체크아웃 열기")
        early.get_by_text("main.py", exact=True).first.click()
        text = early.get_by_test_id("workspace-buffer")
        text.fill(text.input_value() + "# late\n")
    k.step("05-4 먼저 연 편집기", early, "재개를 준비하기 전에 같은 파일을 열어 둠", open_before)

    def ready_again():
        open_run(req, w.run7)
        with req.expect_response(lambda r: r.url.endswith("/bindings") and r.request.method == "POST", timeout=30_000) as got:
            k.press(req, "다음 Step 승인 준비 (prepare)", 20)
        assert got.value.status == 201, got.value.text()
        w.approval7b = got.value.json()["approval"]["approvalId"]
    if not k.step("05-12-4", req, "다음 Step 승인 준비", ready_again,
                  ["Workspace 복원·checkout·재개 준비 완료", "두 사람의 승인 후 재개 상태에서 실행하세요.", "재개 상태",
                   "이 재개의 입력으로 고정되어 작업공간 편집이 잠겨 있습니다."]):
        return

    def save_what_was_open():
        k.press(early, "파일 저장")
        early.get_by_test_id("editor-save-error-banner").wait_for(timeout=15_000)
        return {"거절한 글": squash(early.get_by_test_id("editor-save-error-banner").inner_text()),
                "편집이 남음": early.get_by_test_id("workspace-buffer").input_value().endswith("# late\n")}
    k.step("05-4 잠긴 뒤 저장", early, "먼저 연 편집기에서 재개를 준비한 뒤 저장", save_what_was_open,
           ["작업공간의 편집이 잠겨 있어 저장하지 않았습니다.", "의 입력으로 고정되어 있습니다. 그 실행이 멈추고 자원이 반납될 때까지 기다리세요."])
    early.close()

    other = req.context.new_page()  # the requester's second tab, so that the first stays on the Run
    other.add_init_script(COLLECT)
    other.set_default_timeout(25_000)

    def save_while_locked():
        w.login_actor("requester", other)
        k.press(other, "개발 에디터 (S06)")
        other.get_by_label("실행 번호").fill(w.run7)
        checkout = other.get_by_label("체크아웃 번호")
        k.press(other, "현재 차수의 파일 열기")
        time.sleep(2)
        opened = other.get_by_test_id("workspace-buffer").count()
        shown = {"파일이 열림": bool(opened), "체크아웃 칸": checkout.input_value()}
        if opened:
            other.get_by_text("main.py", exact=True).first.click()
            text = other.get_by_test_id("workspace-buffer")
            text.fill(text.input_value() + "# late\n")
            k.press(other, "파일 저장")
            other.get_by_test_id("editor-save-error-banner").wait_for(timeout=15_000)
            shown["거절한 글"] = squash(other.get_by_test_id("editor-save-error-banner").inner_text())
            shown["편집이 남음"] = text.input_value().endswith("# late\n")
        else:
            shown["열지 못한 이유"] = squash(other.get_by_test_id("workspace-open-error").inner_text())
        return shown
    k.step("05-4 잠긴 작업공간", other, "재개를 준비한 뒤 같은 파일을 고쳐 보기", save_while_locked)
    other.close()
    for page, actor, label in ((app1, "approver1", "승인 확정"), (app2, "approver2", SECOND)):
        k.fresh(actor, 250)
        k.step(f"05-12-5 {actor} 보기", page, "바뀐 파일 보기", lambda page=page: pick(page, w.approval7b),
               ["승인할 작업 스냅샷", "저장점과 달라진 파일 1개", "수정", '+Path("corrected.txt").write_text("yes")'])
        k.step(f"05-12-5 {actor}", page, "승인", lambda page=page, label=label: vote(page, w.approval7b, label))

    def resume():
        k.press(req, "재개 상태 다시 확인", 20)
        k.press(req, "승인된 재개 실행", 20)
        run_until(req, w.run7, ("SUCCEEDED",), 200)
    k.step("05-12-6~7", req, "승인된 재개 실행", resume, ["SUCCEEDED", "실행 2차"])

    # ---------------------------------------------------------------- 05 §8 a person taken out while reading
    def taken_out():
        login("approver2")
        open_run(app2, w.run1)
        k.press(app2, "2. 실시간 SSE 로그")
        assert k.sees(app2, "OK", 10)
        for _ in range(6):
            answer = httpx.delete(f"{w.origin}/v1/projects/{w.project_id}/members/{w.user_ids['approver2']}", headers=api("requester"), timeout=15)
            if answer.status_code != 503:
                break
            time.sleep(1)
        assert answer.status_code == 200, answer.text
        k.press(app2, "3. 산출물 (Artifacts)")
        assert k.sees(app2, "볼 권한이 없습니다. 이전에 읽은 내용은 표시하지 않습니다.", 20)
        time.sleep(1)
        assert app2.get_by_test_id("run-log-stdout").count() == 0 and app2.locator('[data-testid^="artifact-row-"]').count() == 0, "앞서 읽은 내용이 남음"
    k.step("05-8 권한 빠짐", app2, "실행을 보는 동안 권한이 빠짐", taken_out, ["볼 권한이 없습니다. 이전에 읽은 내용은 표시하지 않습니다."])

    # ---------------------------------------------------------------- 01 나

    def suspend():
        login("tester")
        k.button(tester, "Runs 실행")
        answer = httpx.put(f"{w.origin}/v1/users/{w.user_ids['tester']}/status", json={"status": "suspended"}, headers=api("requester"), timeout=15)
        assert answer.status_code == 200, answer.text
        k.press(tester, "Runs 실행")
        time.sleep(6)
        return {"정지한 계정의 화면": squash(tester.locator("body").inner_text())[:700]}
    k.step("01-나 정지", tester, "시험 계정을 정지 (안내서대로 관리 도구)", suspend)

    def restore():
        answer = httpx.put(f"{w.origin}/v1/users/{w.user_ids['tester']}/status", json={"status": "active"}, headers=api("requester"), timeout=15)
        assert answer.status_code == 200, answer.text
        login("tester")
        k.press(tester, "🚀 개발 Studio (통합)")
        time.sleep(3)
        if tester.get_by_role("button", name="워크스페이스 guide-space 선택").count():
            k.press(tester, "워크스페이스 guide-space 선택")
            time.sleep(4)
        return {"되살린 계정의 화면": squash(tester.locator("body").inner_text())[:1500]}
    k.step("01-나 되살림", tester, "되살린 뒤 요청할 수 없는지", restore)

    # ---------------------------------------------------------------- 01 §8-9
    def expiry():
        login("requester")
        at = time.monotonic()
        assert k.sees(req, "로그인이 1분 안에 끝납니다.", 265), "4분 25초 안에 1분 전 안내가 나오지 않음"
        warned = round(time.monotonic() - at, 1)
        assert k.sees(req, "인증 세션이 만료되었습니다. 다시 로그인하세요.", 90), "5분 30초 안에 안내가 나오지 않음"
        took = round(time.monotonic() - at, 1)
        k.button(req, "조직 계정으로 로그인")
        return {"로그인 뒤 안내까지(초)": warned, "로그인 뒤 끝날 때까지(초)": took}
    k.step("01-8-1", req, "5분 동안 그대로 두기", expiry, ["로그인이 1분 안에 끝납니다.", "인증 세션이 만료되었습니다. 다시 로그인하세요."])

    def reload():
        login("requester")
        req.reload(wait_until="domcontentloaded")
        k.button(req, "조직 계정으로 로그인")
    k.step("01-8-2", req, "다시 로그인하고 새로고침", reload)
    k.step("01-9", req, "로그인, 로그아웃, 뒤로 가기", lambda: (login("requester"), logout_back())[0], absent=["Runs 실행", "클러스터 개요"])

    for ref, what in (("01-1 인증서", "인증서 경고가 뜨지 않음"), ("05-1-3 추가 인증", "회사 계정과 추가 인증 로그인"),
                      ("06 2-1", "실제 장비와 사람이 확인하는 22건")):
        k.skip(ref, what, "실제 주소, 회사 계정, 실제 장비가 있어야 함")
