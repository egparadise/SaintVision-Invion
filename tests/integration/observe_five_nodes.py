#!/usr/bin/env python3
"""5대 노드의 상태를 DB와 API에서 읽어 서로 대조하는 읽기 전용 현장 명령.

    python observe_five_nodes.py check  --candidate <후보 폴더> --site <비공개 폴더> --out <비공개 폴더>
    python observe_five_nodes.py sample --candidate <후보 폴더> --site <비공개 폴더> --out <비공개 폴더> --seconds 200

PC3에 화면이 없으면 나눠서 실행한다. 두 파일은 compare가 대조한다.

    PC3:  python observe_five_nodes.py db  --run <이름> --site … --out … --seconds 600
    PC5:  python observe_five_nodes.py api --run <이름> --candidate … --site … --out … [--seconds 200]
    한곳: python observe_five_nodes.py compare --site … --out … --db <파일> --db-sha256 <값> --api <파일> --api-sha256 <값>

DB는 읽기 전용 거래의 SELECT만, API는 정해 둔 경로의 GET만 쓴다. 접속 정보는
--site 폴더의 파일로만 받고 화면과 결과 파일에 적지 않는다.

로그인은 후보의 tools/verify_portal_login_acceptance.py와 같은 절차다. 관측 담당이
열린 포털 창에서 자기 계정으로 직접 로그인한다. 토큰은 이 프로세스의 메모리에만
두고, 받은 뒤 바로 로그아웃하고 창을 닫는다. 토큰을 갱신하지 않는다.

끝 값: 0 이 명령이 볼 수 있는 항목이 모두 맞음, 1 다르거나 비정상인 항목 있음,
2 시작하지 못함, 3 다른 것은 없지만 확인하지 못한 항목 있음.
0도 전체 통과가 아니다. 화면 끝의 "이 명령으로 볼 수 없는 항목"은 따로 확인한다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import queue
import re
import ssl
import stat
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

EXIT_OK, EXIT_BAD, EXIT_REFUSED, EXIT_UNKNOWN = 0, 1, 2, 3
OK, BAD, UNKNOWN = "맞음", "다름", "확인 못 함"

ROUNDS, ROUND_WAIT = 3, 12.0          # 신호가 두 번 늘어난 것을 보려면 세 번 읽는다.
MIN_EVERY, MAX_EVERY = 0.5, 0.8       # 읽는 시간이 더해져도 표본 간격이 1초를 넘지 않게 한다.
MIN_SECONDS, MAX_SECONDS = 10, 240     # 토큰 수명 300초 안에서 한 구간을 끝낸다.
DB_SECONDS = 600                      # DB만 읽는 쪽은 토큰이 없어 로그인할 시간까지 담는다.
CLOCK_EVERY, CLOCK_LIMIT = 5.0, 1.0   # 두 PC의 시계 차이를 재는 간격과 허용값
CLOCK_STEP = 0.2                      # 읽는 동안 벽시계가 센 시간보다 이만큼 넘게 어긋나면 뛴 것으로 본다.
NEAR = 2.0                            # API를 읽은 때의 앞뒤 이 시간 안에 DB 표본이 있어야 한다.
BACK_LIMIT = 2.0                      # DB와 API의 복귀 표시가 이보다 어긋나면 다름이다.
MAX_PART = 64 * 1024 * 1024
MAX_GAP = 1.0                         # 성공한 두 표본 사이가 이보다 길면 미측정 구간이다.
OFFLINE_LIMIT = 60.0                  # 마지막 신호부터 offline 표시까지의 기준.
OVERDUE = 60.0
TIMEOUT = 2
MAX_BODY = 4 * 1024 * 1024

NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
PROJECT_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
SHA256 = re.compile(r"[0-9a-f]{64}")
RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}")
LABEL = re.compile(r"[A-Za-z0-9가-힣_-]{1,20}")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{20,16384}")
LOGIN_WAIT, LOGOUT_WAIT = 600, 60
CHECK_SECONDS = 60                    # check가 쓰는 시간의 여유 있는 값
RECEIPT = "portal-idp-config.receipt.json"
#: 승인된 후보의 로그인 도구만 부른다. 후보에서 이 파일이 바뀌면 다시 검토하고 고친다.
LOGIN_FILES = {
    "tools/verify_portal_login_acceptance.py":
        "1080f89ef8e78e8f98edece16d55530bd547522b07e369df8b9a46df8c25cad6",
    "tools/render_portal_idp_config.py":
        "8f6881e37edf618fada8b984aa6f188a590315a5646dc4f0d59632902b10c627",
}
HEADLESS, CHROMIUM_ARGS = False, ()   # 시험에서만 바꾼다. 명령 인자로는 바꿀 수 없다.
#: 이 목록 밖의 경로는 보내지 않는다. 메서드는 항상 GET이다.
ALLOWED_PATHS = tuple(re.compile(p) for p in (
    r"/v1/nodes\?limit=\d{1,3}(?:&cursor=[A-Za-z0-9._~%-]{1,2000})?",
    r"/v1/nodes/[A-Za-z0-9_-]{1,80}",
    r"/v1/projects/[A-Za-z0-9_-]{1,80}/node-certificates",
    r"/v1/projects/[A-Za-z0-9_-]{1,80}/nodes/[A-Za-z0-9_-]{1,80}/resource-usage",
))

NOT_VISIBLE = (
    ("다른 PC에서 도는 옛 관찰 프로그램",
     "잠금을 쓰지 않는 옛 프로그램은 DB에 드러나지 않는다. 각 PC에서 직접 본다."),
    ("잠금을 잡은 쪽이 정식 관찰 서비스인지",
     "새 lan_pilot.py observe도 같은 잠금을 쓴다. PC3에서 saintvision-observer 상태를 직접 본다."),
    ("실행 중인 노드 이미지와 작업 이미지 ID", "각 노드 PC에서 docker inspect로 본다."),
    ("노드 PC의 디스크와 Docker 용량", "노드가 DB에 올리는 자원 값에 디스크가 없다."),
    ("노드가 실제로 내미는 인증서", "DB에 등록된 지문과 관찰 때 기록된 지문까지만 본다."),
    ("API가 보는 인증서 지문", "지문을 알려 주는 API가 없다. 지문은 DB와 비공개 목록만 대조한다."),
)


class Refused(Exception):
    """시작하지 못하는 이유. 글에는 비밀 값을 넣지 않는다."""


class ReadFailed(Exception):
    """한 번의 읽기 실패. 종류만 담는다."""


# ---------------------------------------------------------------- 비공개 파일

def only_mine(path, info):
    """Linux는 소유자와 0700/0600, Windows는 PC5 관찰 도구처럼 사용자 프로필 안인지 본다."""
    if os.name == "nt":
        home = Path.home().resolve()
        linked = getattr(info, "st_file_attributes", 0) & 0x400      # 바로가기 폴더와 연결 지점
        return not linked and home in Path(path).resolve().parents
    return info.st_uid == os.geteuid() and not stat.S_IMODE(info.st_mode) & 0o077


def private_dir(path, what):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError:
        raise Refused(f"{what} 폴더를 찾을 수 없음") from None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f"{what}가 폴더가 아니거나 바로가기임")
    if not only_mine(path, info):
        raise Refused(f"{what} 폴더는 실행하는 계정 소유, 권한 0700이어야 함(Windows는 사용자 프로필 안)")
    real = path.resolve()
    if any((parent / ".git").exists() for parent in (real, *real.parents)):
        raise Refused(f"{what} 폴더가 Git 저장소 안에 있음")
    return real


def private_file(folder, name, limit=1024 * 1024):
    try:
        fd = os.open(folder / name, os.O_RDONLY | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        raise Refused(f"{name} 파일을 열 수 없음") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or not only_mine(folder / name, info)
                or stat.S_ISLNK((folder / name).lstat().st_mode)):
            raise Refused(f"{name} 파일은 실행하는 계정 소유, 권한 0600이어야 함(Windows는 사용자 프로필 안)")
        data = handle.read(limit + 1)
    if not data or len(data) > limit:
        raise Refused(f"{name} 파일이 비었거나 너무 큼")
    return data


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def json_file(folder, name):
    try:
        value = json.loads(private_file(folder, name), object_pairs_hook=unique_object)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, UnicodeError):
        raise Refused(f"{name} 형식이 틀림") from None


def expected_nodes(value):
    """{"nodes":[{label,nodeId,certificateSha256?,...}×5], "retired":[nodeId]}"""
    bad = Refused("nodes.json 형식이 틀림")
    if set(value) - {"nodes", "retired"} or not isinstance(value.get("nodes"), list):
        raise bad
    nodes, retired = value["nodes"], value.get("retired", [])
    if len(nodes) != 5:
        raise Refused("nodes.json의 nodes는 5대여야 함")
    allowed = {"label", "nodeId", "certificateSha256", "certificateNotAfter",
               "cpuMillis", "memoryBytes", "gpuCount"}
    for node in nodes:
        if not isinstance(node, dict) or set(node) - allowed:
            raise bad
        if not isinstance(node.get("label"), str) or not LABEL.fullmatch(node["label"]):
            raise bad
        if not isinstance(node.get("nodeId"), str) or not NODE_ID.fullmatch(node["nodeId"]):
            raise bad
        if "certificateSha256" in node and not (
                isinstance(node["certificateSha256"], str) and SHA256.fullmatch(node["certificateSha256"])):
            raise bad
        if "certificateNotAfter" in node:
            try:
                moment(node["certificateNotAfter"])
            except (ValueError, TypeError, AttributeError):
                raise bad from None
        for key in ("cpuMillis", "memoryBytes", "gpuCount"):
            if key in node and (type(node[key]) is not int or node[key] < 0):
                raise bad
    if not isinstance(retired, list) or any(
            not isinstance(n, str) or not NODE_ID.fullmatch(n) for n in retired):
        raise bad
    ids = [n["nodeId"] for n in nodes] + retired
    if len(set(ids)) != len(ids) or len({n["label"] for n in nodes}) != 5:
        raise Refused("nodes.json에 같은 노드나 이름이 두 번 있음")
    return nodes, retired


class Site:
    def __init__(self, folder, parts=("db", "api")):
        """parts에 없는 쪽의 파일은 읽지 않는다. nodes.json과 api.json은 어느 쪽이나 같은 파일이어야 한다."""
        self.folder = private_dir(folder, "--site")
        self.nodes, self.retired = expected_nodes(json_file(self.folder, "nodes.json"))
        api = json_file(self.folder, "api.json")
        if set(api) - {"baseUrl", "tenantId", "projectId"}:
            raise Refused("api.json 형식이 틀림")
        try:
            self.tenant = str(UUID(api["tenantId"]))
            url = urlsplit(api["baseUrl"])
            port = url.port or 443
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or url.path not in ("", "/") or url.query or url.fragment):
                raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError):
            raise Refused("api.json의 tenantId나 baseUrl이 틀림(https 주소만 됨)") from None
        self.host, self.port, self.base = url.hostname, port, api["baseUrl"]
        self.project = api.get("projectId")
        if self.project is not None and not (
                isinstance(self.project, str) and PROJECT_ID.fullmatch(self.project)):
            raise Refused("api.json의 projectId가 틀림")
        self.digest = hashlib.sha256(b"\0".join(
            private_file(self.folder, name) for name in ("nodes.json", "api.json"))).hexdigest()
        self.secrets, self.password, self.dsn = {self.base}, None, None
        self.issued, self._token, self.login = None, None, None
        if "db" in parts:
            self.dsn = self._dsn()
            self.secrets |= {self.dsn} | ({self.password} if self.password else set())
        if "api" not in parts:
            return
        try:
            self.tls = ssl.create_default_context(
                cadata=private_file(self.folder, "ca.pem").decode("ascii"))
        except (ssl.SSLError, ValueError):
            raise Refused("ca.pem 형식이 틀림") from None

    def _dsn(self):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        try:
            raw = private_file(self.folder, "database.dsn").decode().strip()
            raw = re.sub(r"^postgresql\+psycopg://", "postgresql://", raw)
            info = conninfo_to_dict(raw)
            if not info.get("dbname") or "options" in info or "service" in info:
                raise ValueError
            self.password = info.get("password")
            return make_conninfo(
                raw, connect_timeout=TIMEOUT, tcp_user_timeout=TIMEOUT * 1000,
                application_name="field-observe",
                options="-c default_transaction_read_only=on -c statement_timeout=2000 "
                        "-c lock_timeout=500 -c idle_in_transaction_session_timeout=5000")
        except Refused:
            raise
        except Exception:  # noqa: BLE001 - 원문에는 접속 정보가 있을 수 있다.
            raise Refused("database.dsn 형식이 틀림(options, service는 넣지 않음)") from None

    def signed_in(self, token, issued, login):
        """토큰은 여기에만 둔다. issued는 로그인 중 나온 모든 코드와 토큰의 조각을 찾는다."""
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise Refused("로그인으로 받은 토큰 형식이 틀림")
        self._token, self.issued, self.login = token, issued, login

    def forget(self):
        self._token = None
        if self.issued is not None:
            self.issued.clear()

    def token(self):
        if self._token is None:
            raise ReadFailed("로그인하지 않음")
        return self._token

    def token_seconds_left(self):
        """서명은 서버가 본다. 여기서는 남은 시간을 안내하려고 만료만 읽는다."""
        try:
            part = self._token.split(".")[1]
            data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
            return float(data["exp"]) - time.time()
        except (IndexError, KeyError, ValueError, TypeError):
            raise Refused("로그인으로 받은 토큰의 만료 시각을 읽지 못함") from None


class Output:
    """새 0600 파일만 만든다. 비밀 값이 섞이면 쓰지 않는다."""

    def __init__(self, folder, site):
        self.folder, self.site = private_dir(folder, "--out"), site
        self._lock = os.open(self.folder / ".observe.lock",
                             os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._lock, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.close()
            raise Refused("같은 --out 폴더로 이미 실행 중임") from None

    def close(self):
        os.close(self._lock)

    def clean(self, text):
        for secret in self.site.secrets:
            if secret in text:
                raise Refused("결과에 접속 정보가 섞여 쓰지 않음")
        if self.site.issued is not None and self.site.issued.found_in(text):
            raise Refused("결과에 로그인 정보가 섞여 쓰지 않음")
        return text

    def open(self, name):
        fd = os.open(self.folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        return os.fdopen(fd, "w", encoding="utf-8", newline="\n")

    def json(self, name, value):
        text = self.clean(json.dumps(value, ensure_ascii=False, indent=1) + "\n")
        with self.open(name) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return name, hashlib.sha256(text.encode()).hexdigest()


# ------------------------------------------------------------------ 로그인

def load_login(candidate):
    """승인된 해시와 같을 때만 후보의 로그인 도구를 불러온다."""
    import importlib

    root = Path(candidate).resolve()
    for name, approved in LOGIN_FILES.items():
        try:
            found = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            raise Refused(f"--candidate 폴더에 {name}이 없음") from None
        if found != approved:
            raise Refused(f"{name}이 검토한 파일과 다름")
    sys.dont_write_bytecode = True           # 후보 폴더에 아무것도 남기지 않는다.
    sys.path.insert(0, str(root))
    try:
        module = importlib.import_module("tools.verify_portal_login_acceptance")
    except ImportError:
        raise Refused("후보의 로그인 도구를 불러오지 못함") from None
    if Path(module.__file__).resolve() != root / "tools/verify_portal_login_acceptance.py":
        raise Refused("다른 위치의 로그인 도구가 불려 옴")
    return module


def log_in(site, candidate, say):
    """후보 로그인 도구의 1단계(로그인)와 2단계(로그아웃)를 같은 버튼과 함수로 한다."""
    official = load_login(candidate)
    if official.debug_refusal(os.environ):
        raise Refused("디버그나 키 기록 환경 변수가 있어 로그인하지 않음")
    portal = site.base.rstrip("/")
    if os.name != "nt" and not HEADLESS and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise Refused("브라우저 창을 열 화면이 없음. 화면이 있는 세션에서 실행해야 함")
    for name in (RECEIPT, "auth-config.js"):
        private_file(site.folder, name)
    issued = official.SecretIndex()
    try:
        receipt = official.read_receipt(site.folder / RECEIPT)
        token, login = portal_session(official, site, portal, receipt, issued, say)
    except (Refused, KeyboardInterrupt):
        issued.clear()
        raise
    except Exception as exc:  # noqa: BLE001 - 원문에는 인가 코드나 토큰이 있을 수 있다.
        issued.clear()
        raise Refused(f"로그인하지 못함({official.error_name(exc)})") from None
    site.signed_in(token, issued, login)


def portal_session(official, site, portal, receipt, issued, say):
    issuer = receipt["issuer"]
    token_url = issuer + "/protocol/openid-connect/token"
    logout_url = issuer + "/protocol/openid-connect/logout"
    child_env, blocked = official.build_child_env(os.environ), []
    from playwright.sync_api import sync_playwright

    def only_reads(route):
        # 로그인 창도 제품 API에는 읽기 요청만 보낸다. 로그인 서버로 가는 요청은 그대로 둔다.
        if route.request.method in ("GET", "HEAD"):
            route.continue_()
        else:
            blocked.append(1)
            route.abort()

    def note_code(request):
        try:
            if request.is_navigation_request() and official.same_origin(request.url, portal):
                issued.add(*official.parse_qs(urlsplit(request.url).query).get("code", ()))
        except Exception:  # noqa: BLE001
            pass

    with official._isolated_driver_runtime(child_env), sync_playwright() as driver:
        browser = driver.chromium.launch(headless=HEADLESS, args=list(CHROMIUM_ARGS), env=child_env)
        try:
            context = browser.new_context(service_workers="block")   # 기록과 프로필을 남기지 않는다.
            context.route(lambda url: official.same_origin(url, portal), only_reads)
            page = context.new_page()
            page.on("request", note_code)
            login_button = page.get_by_role("button", name=official.LOGIN_BUTTON)
            logout_button = page.get_by_role("button", name=official.LOGOUT_BUTTON)
            page.goto(portal + "/login")
            with page.expect_response(
                    lambda r: r.request.method == "POST" and r.url.split("?")[0] == token_url,
                    timeout=LOGIN_WAIT * 1000) as info:
                login_button.click()
                say("열린 창에서 관측 담당 본인 계정으로 로그인하세요. 비밀번호는 그 창에만 넣습니다.")
            if info.value.status != 200:
                raise Refused("로그인 서버가 토큰을 주지 않음")
            body = info.value.json()
            issued.add(*(body.get(k) for k in ("access_token", "id_token", "refresh_token")))
            token = body.get("access_token")
            del body                                               # 갱신 토큰은 쓰지 않는다.
            facts = official.token_facts(token, issuer, receipt["kids"])
            if not (facts["issMatchesReceipt"] and facts["kidInReceipt"]):
                raise Refused("토큰을 준 로그인 서버나 서명 키가 승인된 설정과 다름")
            logout_button.wait_for(timeout=30000)
            logged_out = portal_logout(official, page, portal, logout_url, login_button, logout_button, say)
        finally:
            browser.close()
    return token, {"method": "tools/verify_portal_login_acceptance.py", "loggedOut": logged_out,
                   "tokenLifetimeSeconds": facts["lifetimeSeconds"], "blockedPortalWrites": len(blocked)}


def portal_logout(official, page, portal, logout_url, login_button, logout_button, say):
    """로그아웃하면 갱신 토큰과 로그인 유지가 끝난다. 새 포털 문서의 로그인 버튼으로 확인한다."""
    try:
        page.evaluate(f"() => {{ window.{official.MARKER} = true; }}")
        with page.expect_response(lambda r: r.request.is_navigation_request()
                                  and r.url.split("?")[0] == logout_url, timeout=30000) as info:
            logout_button.click()
        if info.value.status >= 400:
            return False
        say("로그인을 확인했습니다. 창에 로그아웃 확인이 나오면 바로 확인을 누르세요.")
        deadline = time.monotonic() + LOGOUT_WAIT
        while time.monotonic() < deadline:
            try:
                if (official.same_origin(page.url, portal) and page.evaluate(
                        f"() => window.{official.MARKER} === undefined && document.readyState === 'complete'")
                        and login_button.count() and not logout_button.count()):
                    return True
            except Exception:  # noqa: BLE001 - 화면이 넘어가는 중
                pass
            page.wait_for_timeout(250)
    except Exception:  # noqa: BLE001 - 로그아웃은 확인하지 못한 것으로 남긴다.
        pass
    return False


# ------------------------------------------------------------------- 읽기

NODES_SQL = """
SELECT clock_timestamp() AS now, n.node_id, n.status, n.heartbeat_at, n.recovery_epoch,
       n.observed_version, n.observed_certificate, n.clock_skew_seconds,
       c.version, c.recovery_epoch AS channel_epoch, c.certificate_sha256,
       c.certificate_not_after, c.enabled,
       s.recovery_epoch AS snapshot_epoch, s.channel_version AS snapshot_version,
       s.received_at, s.snapshot
  FROM inv.nodes n
  LEFT JOIN inv.node_channels c ON c.tenant_id=n.tenant_id AND c.node_id=n.node_id
  LEFT JOIN inv.node_resource_snapshots s ON s.tenant_id=n.tenant_id AND s.node_id=n.node_id
 WHERE n.tenant_id=%s ORDER BY n.node_id"""
RESOURCES_SQL = """
SELECT node_id, resource_id, kind, capacity, offered
  FROM inv.resources WHERE tenant_id=%s ORDER BY resource_id"""
SNAPSHOT_KEYS = ("cpuCapacityMillis", "cpuBusyMillis", "memoryCapacityBytes", "memoryAvailableBytes",
                 "osType", "agentVersion")
EPOCH_SQL = "SELECT epoch FROM inv.control_epoch WHERE singleton"
#: 관찰 서비스가 잡는 세션 잠금을 보기만 한다. 잠금을 잡아 보면 관찰 서비스를 막을 수 있다.
LOCK_SQL = """
SELECT l.pid FROM pg_catalog.pg_locks l
 WHERE l.locktype='advisory' AND l.granted AND l.objsubid=1
   AND l.database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
   AND (l.classid::bigint << 32) | l.objid::bigint = hashtextextended(%s,0)"""
SAMPLE_SQL = """
SELECT clock_timestamp() AS now, n.node_id, n.status, n.heartbeat_at
  FROM inv.tenants t LEFT JOIN inv.nodes n ON n.tenant_id=t.tenant_id
 WHERE t.tenant_id=%s ORDER BY n.node_id"""


class Reader:
    """읽기 전용 거래 한 번에 SELECT 몇 개만 하고 되돌린다."""

    def __init__(self, site):
        self.site, self.conn = site, None

    def close(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def transaction(self, work):
        import psycopg
        from psycopg.rows import dict_row

        try:
            if self.conn is None or self.conn.closed:
                self.conn = psycopg.connect(self.site.dsn, row_factory=dict_row)
                self.conn.read_only = True
                self.conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            row = self.conn.execute(
                "SELECT current_setting('transaction_read_only') AS ro,"
                " set_config('inv.tenant_id',%s,true) AS tenant", (self.site.tenant,)).fetchone()
            if row["ro"] != "on":
                raise ReadFailed("DB 거래가 읽기 전용이 아님")
            result = work(self.conn)
            self.conn.rollback()
            return result
        except ReadFailed:
            self.close()
            raise
        except psycopg.Error as exc:
            self.close()
            state = exc.sqlstate or type(exc).__name__
            raise ReadFailed("DB 읽기 권한 없음(42501)" if state == "42501" else f"DB 읽기 실패({state})") from None

    def full(self):
        tenant = self.site.tenant

        def work(conn):
            seen = conn.execute(
                "SELECT clock_timestamp() AS now FROM inv.tenants WHERE tenant_id=%s", (tenant,)).fetchone()
            if not seen:
                # 행 단위 보안 때문에 조직이 틀리면 오류 없이 0행이 된다.
                raise ReadFailed("DB에서 조직을 확인할 수 없음")
            epoch = conn.execute(EPOCH_SQL).fetchone()
            nodes = {row["node_id"]: row for row in conn.execute(NODES_SQL, (tenant,)).fetchall()}
            resources = conn.execute(RESOURCES_SQL, (tenant,)).fetchall()
            pids = [row["pid"] for row in conn.execute(LOCK_SQL, ("inv.observer:" + tenant,)).fetchall()]
            for row in nodes.values():
                if isinstance(row["snapshot"], dict):      # 장치 번호 같은 나머지 값은 들고 있지 않는다.
                    devices = row["snapshot"].get("gpuDevices")
                    row["snapshot"] = {**{k: row["snapshot"].get(k) for k in SNAPSHOT_KEYS},
                                       "gpuDevices": [None] * len(devices) if isinstance(devices, list) else None}
            return {"now": seen["now"], "epoch": epoch and epoch["epoch"], "nodes": nodes,
                    "resources": resources, "observers": pids}

        return self.transaction(work)

    def sample(self):
        rows = self.transaction(lambda c: c.execute(SAMPLE_SQL, (self.site.tenant,)).fetchall())
        if not rows:
            raise ReadFailed("DB에서 조직을 확인할 수 없음")
        return rows[0]["now"], {r["node_id"]: (r["status"], r["heartbeat_at"])
                                for r in rows if r["node_id"] is not None}


class Api:
    """허용한 경로에 GET만 보낸다. 다른 메서드를 보내는 코드가 없다."""

    def __init__(self, site):
        self.site, self.conn = site, None

    def close(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            conn.close()

    def get(self, path):
        if not any(allowed.fullmatch(path) for allowed in ALLOWED_PATHS):
            raise ReadFailed("허용하지 않은 API 경로")
        token = self.site.token()
        for attempt in (1, 2):
            reused = self.conn is not None
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPSConnection(
                        self.site.host, self.site.port, timeout=TIMEOUT, context=self.site.tls)
                self.conn.request("GET", path, headers={
                    "Authorization": "Bearer " + token, "Accept": "application/json"})
                response = self.conn.getresponse()
                body = response.read(MAX_BODY + 1)
                if response.status != 200:      # 다른 주소로 넘기는 응답도 따라가지 않는다.
                    self.close()
                    raise ReadFailed(f"API 응답 {response.status}")
                if len(body) > MAX_BODY:
                    self.close()
                    raise ReadFailed("API 응답이 너무 큼")
                value = json.loads(body)
                if not isinstance(value, dict):
                    raise ReadFailed("API 응답 형식이 틀림")
                return value
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError) as exc:
                self.close()
                # 쉬는 동안 서버가 닫은 연결이면 새 연결로 한 번만 다시 읽는다.
                if attempt == 2 or not reused:
                    raise ReadFailed(f"API 연결 실패({type(exc).__name__})") from None
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                raise ReadFailed(f"API 연결 실패({type(exc).__name__})") from None
            except ValueError:
                self.close()
                raise ReadFailed("API 응답 형식이 틀림") from None
        raise ReadFailed("API 연결 실패")

    def nodes(self):
        found, cursor = {}, None
        for _ in range(10):
            page = self.get("/v1/nodes?limit=100" + ("&cursor=" + quote(cursor, safe="") if cursor else ""))
            try:
                for item in page["items"]:
                    if item["nodeId"] in found:
                        raise ReadFailed("API 목록에 같은 노드가 두 번 있음")
                    labels = item.get("labels") or {}
                    found[item["nodeId"]] = {
                        "status": item["status"], "kernelStatus": labels.get("kernelStatus"),
                        "reason": labels.get("availabilityReason"),
                        "heartbeat": moment(item["lastHeartbeatAt"]) if item["lastHeartbeatAt"] else None}
                cursor = page["nextCursor"]
            except (KeyError, TypeError, AttributeError, ValueError):
                raise ReadFailed("API 응답 형식이 틀림") from None
            if not cursor:
                return found
        raise ReadFailed("API 노드 목록이 너무 김")


def moment(text):
    """시간대가 있는 시각만 받는다. 소수 자리는 여섯 자리로 맞춘다."""
    text = re.sub(r"[Zz]$", "+00:00", text)
    text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], text)
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError
    return value.astimezone(timezone.utc)


def utc(value):
    return None if value is None else value.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def now_utc():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ 대조(check)

def certificates(site, api):
    """프로젝트 인증서 목록. observedAt은 서버가 DB에 물은 DB 시계의 시각이다."""
    value = api.get(f"/v1/projects/{site.project}/node-certificates")
    try:
        if value["complete"] is not True:
            raise ReadFailed("API 인증서 목록이 잘림")
        return moment(value["observedAt"]), {
            i["nodeId"]: (moment(i["certificateNotAfter"]) if i["certificateNotAfter"] else None,
                          i["channelEnabled"]) for i in value["items"]}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ReadFailed("API 응답 형식이 틀림") from None


def timed(begun, work):
    """읽기 앞뒤의 시각을 함께 남긴다. started와 ended는 begun부터 센 초다."""
    started, wall = time.monotonic(), now_utc()
    value = work()
    return value, {"started": started - begun, "ended": time.monotonic() - begun, "wallStarted": wall, "at": now_utc()}


def read_api(site, api, begun):
    """API 한 회차. DB와 나눠 읽을 때도 같은 것을 읽는다."""
    result = {"errors": [], "api": None, "details": {}, "usage": {}, "certificates": None, "clock": None}

    def read(name, work):
        try:
            return work()
        except ReadFailed as exc:
            result["errors"].append(f"{name}: {exc}")
            return None

    def everything():
        result["api"] = read("API", api.nodes)
        for node in site.nodes if result["api"] is not None else ():
            node_id = node["nodeId"]
            if node_id not in result["api"]:
                continue
            for name, target, path in (
                    ("노드 상세", "details", f"/v1/nodes/{node_id}"),
                    ("등록 자원", "usage", site.project and f"/v1/projects/{site.project}/nodes/{node_id}/resource-usage")):
                value = read(f"{node['label']} {name}", lambda p=path: api.get(p)) if path else None
                if value is not None:
                    result[target][node_id] = value
        if site.project:
            found = read("인증서 목록", lambda: timed(begun, lambda: certificates(site, api)))
            if found:
                result["certificates"], result["clock"] = found[0][1], {**found[1], "observed": found[0][0]}

    result.update(timed(begun, everything)[1])
    return result


def read_round(site, reader, api, begun):
    """API를 읽기 바로 앞과 뒤에 DB를 읽어, 그 사이에 온 신호를 다름으로 잡지 않는다."""
    sides, errors = {}, []
    for side in ("before", "after"):
        if side == "after":
            result = read_api(site, api, begun)
        try:
            sides[side] = reader.full()
        except ReadFailed as exc:
            sides[side] = None
            errors.append(f"DB: {exc}")
    return {**result, **sides, "errors": errors + result["errors"]}


def judge_round(site, data, add):
    """한 번 읽은 값을 대조한다. add(대상, 항목, 판정, 설명)"""
    before, after, api = data["before"], data["after"], data["api"]
    for error in data["errors"]:
        add("공통", "읽기", UNKNOWN, error)
    expected = {n["nodeId"] for n in site.nodes}
    known = expected | set(site.retired)
    # API를 읽기 앞과 뒤의 DB를 모두 본다. 뒤에만 나타난 것도 놓치지 않는다.
    for name, seen in (("DB", before and before["nodes"]), ("DB", after and after["nodes"]), ("API", api)):
        if seen is None:
            continue
        extra = sorted(set(seen) - known)
        add("공통", f"{name} 노드 목록", BAD if extra else OK,
            f"목록에 없는 노드 {len(extra)}대: {', '.join(extra)}" if extra else "더 있는 노드 없음")
    for node_id in site.retired:
        for read in (before, after):
            row = read and read["nodes"].get(node_id)
            if row and (row["status"] == "online" or row["enabled"]):
                add("공통", "물러난 노드", BAD, f"{node_id}가 아직 online이거나 통로가 열려 있음")
        if api and (api.get(node_id) or {}).get("status") == "active":
            add("공통", "물러난 노드", BAD, f"{node_id}가 API에서 아직 active임")
    if before and after:
        judge_observer(before, after, add)
    for node in site.nodes:
        judge_node(site, node, data, lambda item, verdict, text, who=node["label"]: add(who, item, verdict, text))


def judge_observer(before, after, add):
    pids = {*before["observers"], *after["observers"]}
    if not before["observers"] or not after["observers"]:
        add("공통", "관찰 서비스 잠금", BAD, "관찰 프로그램이 잡는 DB 잠금이 없음(관찰이 멈췄거나 잠금 없이 돎)")
    elif len(pids) != 1:
        add("공통", "관찰 서비스 잠금", BAD, "읽는 사이에 잠금을 잡은 연결이 바뀜")
    else:
        add("공통", "관찰 서비스 잠금", OK, "DB 잠금을 잡은 관찰 프로그램 1개")
    for read in (before, after):
        late = sum(1 for row in read["nodes"].values() if row["status"] == "online" and (
            row["heartbeat_at"] is None or (row["now"] - row["heartbeat_at"]).total_seconds() > OVERDUE))
        add("공통", "overdueOnline", BAD if late else OK, f"{late}대")


def judge_node(site, node, data, add):
    node_id = node["nodeId"]
    before = data["before"] and data["before"]["nodes"].get(node_id)
    after = data["after"] and data["after"]["nodes"].get(node_id)
    api = data["api"] and data["api"].get(node_id)
    if data["before"] is None or data["after"] is None:
        add("DB 값", UNKNOWN, "DB를 읽지 못함")
    elif before is None or after is None:
        add("DB 값", BAD, "DB에 이 노드가 없음")
    if data["api"] is None:
        add("API 값", UNKNOWN, "API를 읽지 못함")
    elif api is None:
        add("API 값", BAD, "API 목록에 이 노드가 없음")
    if before and after:
        judge_database(data["before"]["epoch"], before, add)
        judge_database(data["after"]["epoch"], after, add)
    if api:
        good = api["status"] == "active" and api["reason"] == "ready"
        add("API 상태", OK if good else BAD, f"status={api['status']}, availabilityReason={api['reason']}")
    if before and after and api:
        add("상태 대조", OK if api["kernelStatus"] in (before["status"], after["status"]) else BAD,
            f"DB {after['status']} / API {api['kernelStatus']}")
        first, last, seen = before["heartbeat_at"], after["heartbeat_at"], api["heartbeat"]
        same = seen is not None and first is not None and last is not None and first <= seen <= last
        add("신호 시각 대조", OK if same else BAD, f"DB {utc(last)} / API {utc(seen)}")
    judge_certificate(site, node, data, before, after, add)
    judge_resources(site, node, data, before, after, add)


def judge_database(epoch, row, add):
    add("DB 상태", OK if row["status"] == "online" else BAD, f"status={row['status']}")
    beat = row["heartbeat_at"]
    if beat is None:
        add("신호 나이", BAD, "받은 신호가 없음")
    else:
        age = (row["now"] - beat).total_seconds()
        add("신호 나이", OK if 0 <= age <= OVERDUE else BAD, f"{age:.1f}초 전({utc(beat)})")
    same = epoch is not None and row["recovery_epoch"] == epoch and row["channel_epoch"] == epoch
    add("복구 번호", OK if same else BAD, "현재 번호와 같음" if same else "노드나 통로의 복구 번호가 현재와 다름")


def judge_certificate(site, node, data, before, after, add):
    if not (before and after):
        return
    sha, until = after["certificate_sha256"], after["certificate_not_after"]
    if not sha or until is None:
        add("인증서", BAD, "DB에 등록된 인증서가 없음")
        return
    opened = before["enabled"] is True and after["enabled"] is True
    add("노드 통로", OK if opened else BAD, "열림" if opened else "닫혀 있거나 읽는 사이에 바뀜")
    left = (until - after["now"]).total_seconds()
    add("인증서 만료", OK if left > 0 else BAD, f"{utc(until)}, 남은 {left / 3600:.1f}시간" if left > 0
        else f"{utc(until)}에 만료됨")
    same = after["observed_certificate"] == sha and after["observed_version"] == after["version"]
    add("관찰 때 인증서", OK if same else BAD,
        "등록된 지문으로 신호를 받음" if same else "마지막 신호의 지문이나 통로 판이 등록된 값과 다름")
    if "certificateSha256" in node:
        add("인증서 지문", OK if node["certificateSha256"] == sha else BAD,
            "비공개 목록과 DB가 " + ("같음" if node["certificateSha256"] == sha else "다름"))
    else:
        add("인증서 지문", UNKNOWN, "nodes.json에 certificateSha256이 없어 대조하지 못함")
    if "certificateNotAfter" in node:
        same = moment(node["certificateNotAfter"]) == until.replace(microsecond=0)
        add("인증서 만료 목록 대조", OK if same else BAD, "비공개 목록과 " + ("같음" if same else "다름"))
    if data["certificates"] is None:
        add("인증서 만료 API 대조", UNKNOWN,
            "api.json에 projectId가 없음" if not site.project else "API에서 읽지 못함")
    elif node["nodeId"] not in data["certificates"]:
        add("인증서 만료 API 대조", UNKNOWN, "노드가 이 프로젝트에 연결되어 있지 않음")
    else:
        seen, enabled = data["certificates"][node["nodeId"]]
        same = enabled is True and seen in (before["certificate_not_after"], until)
        add("인증서 만료 API 대조", OK if same else BAD, f"DB {utc(until)} / API {utc(seen)}")


def judge_resources(site, node, data, before, after, add):
    if not (before and after):
        return
    node_id, snapshot = node["nodeId"], after["snapshot"]
    if not isinstance(snapshot, dict):
        add("자원 값", BAD, "DB에 자원 값이 없음")
        return
    age = (after["now"] - after["received_at"]).total_seconds()
    current = (after["snapshot_epoch"] == after["recovery_epoch"]
               and after["snapshot_version"] == after["version"] and 0 <= age <= OVERDUE)
    add("자원 값 시각", OK if current else BAD, f"{age:.1f}초 전" + ("" if current else ", 지금 통로의 값이 아니거나 오래됨"))
    cpu, memory = snapshot.get("cpuCapacityMillis"), snapshot.get("memoryCapacityBytes")
    devices = snapshot.get("gpuDevices")
    gpu = len(devices) if isinstance(devices, list) else None
    detail = data["details"].get(node_id)
    try:
        shown = None if detail is None else {
            c["kind"]: c["totalQuantity"] for c in detail["capabilities"] if c["deviceIndex"] is None}
    except (KeyError, TypeError):
        shown = None
    for name, kind, value, unit in (("CPU", "cpu", cpu, "밀리코어"), ("메모리", "ram", memory, "바이트")):
        if type(value) is not int or value <= 0:
            add(name, BAD, "DB의 자원 값이 비었거나 0임")
        elif not shown or kind not in shown:
            add(name, UNKNOWN, f"DB {value} {unit} / API 값 없음")
        else:
            add(name, OK if shown[kind] == value else BAD, f"DB {value} / API {shown[kind]:.0f} {unit}")
        key = {"cpu": "cpuMillis", "ram": "memoryBytes"}[kind]
        if key in node:
            add(name + " 목록 대조", OK if node[key] == value else BAD, f"목록 {node[key]} / DB {value}")
    if gpu is None:
        add("GPU", UNKNOWN, "노드가 GPU 값을 올리지 않음")
    elif "gpuCount" in node:
        add("GPU", OK if node["gpuCount"] == gpu else BAD, f"목록 {node['gpuCount']}개 / DB {gpu}개")
    else:
        add("GPU", UNKNOWN, f"DB {gpu}개. nodes.json에 gpuCount가 없어 대조하지 못함")
    usage = data["usage"].get(node_id)
    if usage is None:
        add("등록 자원 API 대조", UNKNOWN,
            "api.json에 projectId가 없음" if not site.project else "API에서 읽지 못함")
        return
    try:
        seen = {r["resourceId"]: (r["kind"], r["capacity"], r["offered"]) for r in usage["resources"]}
        unmeasured = [r for r in usage["resources"] if r["measured"] is not True]
    except (KeyError, TypeError):
        add("등록 자원 API 대조", UNKNOWN, "API 응답 형식이 틀림")
        return

    def rows(read):
        return {r["resource_id"]: (r["kind"], int(r["capacity"]), int(r["offered"]))
                for r in read["resources"] if r["node_id"] == node_id}
    stored = rows(data["after"])
    if not stored:
        add("등록 자원 API 대조", BAD, "DB에 등록된 자원이 없음")
        return
    same = seen in (rows(data["before"]), stored)
    text = ", ".join(f"{k} {o}/{c}" for k, c, o in stored.values()) + " (제공/전체)"
    if same and unmeasured:
        add("등록 자원 API 대조", UNKNOWN, text + ". API가 지금 측정값이 없다고 답함")
    else:
        add("등록 자원 API 대조", OK if same else BAD, text)


def judge_increase(site, rounds, add):
    """13단계: 신호 시각이 두 번 이상 늘어야 한다."""
    for node in site.nodes:
        for name, pick in (
                ("DB", lambda r: r["after"] and r["after"]["nodes"].get(node["nodeId"], {}).get("heartbeat_at")),
                ("API", lambda r: r["api"] and r["api"].get(node["nodeId"], {}).get("heartbeat"))):
            beats = [pick(r) for r in rounds]
            item, text = f"{name} 신호 증가", " → ".join(utc(b) or "없음" for b in beats)
            if any(b is None for b in beats):
                add(node["label"], item, UNKNOWN, text)
            else:
                grew = all(a < b for a, b in zip(beats, beats[1:]))
                add(node["label"], item, OK if grew else BAD, text)


def evaluate(site, rounds):
    """항목마다 가장 나쁜 판정을 남긴다. 한 번이라도 다르면 다름이다."""
    rank, table = {OK: 0, UNKNOWN: 1, BAD: 2}, {}

    def add(who, item, verdict, text):
        # 같은 항목의 서로 다른 오류는 따로 남긴다.
        key = (who, item, text if item == "읽기" else None)
        if key not in table or rank[verdict] >= rank[table[key][0]]:
            table[key] = (verdict, text)

    for data in rounds:
        judge_round(site, data, add)
    pids = {p for r in rounds for side in ("before", "after") if r[side] for p in r[side]["observers"]}
    if len(pids) > 1:
        add("공통", "관찰 서비스 잠금", BAD, "확인하는 동안 잠금을 잡은 연결이 바뀜")
    judge_increase(site, rounds, add)
    return [{"target": k[0], "item": k[1], "verdict": v[0], "detail": v[1]} for k, v in table.items()]


def verdict_code(results):
    seen = {r["verdict"] for r in results}
    return EXIT_BAD if BAD in seen else EXIT_UNKNOWN if UNKNOWN in seen or not seen else EXIT_OK


def raw_round(data):
    """결과 파일에 남길 원래 값. 통로 주소는 읽지 않는다."""
    def side(read):
        return read and {
            "observerLocks": len(read["observers"]),
            "nodes": [{
                "nodeId": r["node_id"], "status": r["status"], "heartbeatAt": utc(r["heartbeat_at"]),
                "readAt": utc(r["now"]), "certificateSha256": r["certificate_sha256"],
                "observedCertificateSha256": r["observed_certificate"],
                "certificateNotAfter": utc(r["certificate_not_after"]), "channelEnabled": r["enabled"],
                "clockSkewSeconds": None if r["clock_skew_seconds"] is None else str(r["clock_skew_seconds"]),
                "resourceReceivedAt": utc(r["received_at"]),
                "resources": {k: (r["snapshot"] or {}).get(k) for k in SNAPSHOT_KEYS},
                "gpuCount": len((r["snapshot"] or {}).get("gpuDevices") or []) if r["snapshot"] else None,
            } for r in read["nodes"].values()]}
    return {"at": utc(data["at"]), "dbBefore": side(data["before"]), "dbAfter": side(data["after"]),
            "api": data["api"] and {k: {**v, "heartbeat": utc(v["heartbeat"])} for k, v in data["api"].items()},
            "errors": data["errors"]}


def run_check(site, output, say):
    reader, api, rounds, begun = Reader(site), Api(site), [], time.monotonic()
    try:
        for index in range(ROUNDS):
            if index:
                time.sleep(ROUND_WAIT)
            say(f"{index + 1}/{ROUNDS}번째 읽는 중")
            rounds.append(read_round(site, reader, api, begun))
    finally:
        reader.close()
        api.close()
    return finish(output, say, "check", evaluate(site, rounds), {"rounds": [raw_round(r) for r in rounds]})


# ---------------------------------------------------------------- 표본(sample)

def sample_loop(source, read, every, stop, begun, sink):
    """앞 읽기가 끝나야 다음을 읽는다. 늦으면 밀린 회차는 건너뛰고 쌓지 않는다."""
    tick = 0
    while not stop.is_set():
        started, wall = time.monotonic(), now_utc()
        try:
            record = {"source": source, "ok": True, **read()}
        except ReadFailed as exc:
            record = {"source": source, "ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 종류만 남기고 다음 회차를 이어 간다.
            record = {"source": source, "ok": False, "error": type(exc).__name__}
        ended = time.monotonic()
        record.update(wallStarted=wall, at=now_utc(), started=started - begun, ended=ended - begun)
        sink.put(record)
        tick = max(tick + 1, int((ended - begun) / every) + 1)
        stop.wait(max(0.0, begun + tick * every - time.monotonic()))


def gaps(records, source, total):
    """성공한 표본 사이가 MAX_GAP을 넘는 구간. 처음과 끝도 본다."""
    mine = [r for r in records if r["source"] == source]
    points = [0.0] + [r["ended"] for r in mine if r["ok"]] + [total]
    return [{"from": a, "to": b, "seconds": b - a,
             "errors": sorted({r["error"] for r in mine if not r["ok"] and a <= r["ended"] <= b})}
            for a, b in zip(points, points[1:]) if b - a > MAX_GAP]


def analyse(nodes, retired, records, total, error=0.0):
    """records의 시각은 시작부터 센 초다. error는 두 PC로 나눠 읽었을 때 API 시각에 더해 둔 시계 오차다. DB 시각과의 차이는 표본에서 구한다."""
    results = []

    def add(who, item, verdict, text):
        results.append({"target": who, "item": item, "verdict": verdict, "detail": text})

    lost = {s: gaps(records, s, total) for s in ("DB", "API")}
    for source, holes in lost.items():
        if holes:
            longest = max(h["seconds"] for h in holes)
            kinds = sorted({e for h in holes for e in h["errors"]})
            add("공통", f"{source} 미측정 구간", UNKNOWN,
                f"{len(holes)}곳, 가장 긴 곳 {longest:.1f}초" + (f" ({', '.join(kinds)})" if kinds else ""))
        else:
            add("공통", f"{source} 표본 간격", OK, f"성공한 표본 사이가 모두 {MAX_GAP:.0f}초 이하")
    db = [r for r in records if r["source"] == "DB" and r["ok"]]
    api = [r for r in records if r["source"] == "API" and r["ok"]]
    known = {n["nodeId"] for n in nodes} | set(retired)
    for name, mine in (("DB", db), ("API", api)):
        extra = sorted({i for r in mine for i in r["nodes"]} - known)
        if extra:
            add("공통", f"{name} 노드 목록", BAD, f"목록에 없는 노드 {len(extra)}대: {', '.join(extra)}")
    episodes = []
    for node in nodes:
        episodes += analyse_node(node, db, api, lost, total, error,
                                 lambda item, verdict, text, who=node["label"]: add(who, item, verdict, text))
    return results, episodes, lost


def offline_runs(rows, returned):
    """offline이 처음 보인 때부터 online으로 돌아온 때까지. 격리나 빈 상태는 복귀가 아니다.

    rows는 (끝난 초, 상태, 신호) 순서다. 첫 표본부터 offline이면 before가 None이다.
    """
    runs, current, previous = [], None, None
    for at, status, beat in rows:
        if current is None and status == "offline":
            current = {"at": at, "beat": beat, "before": previous, "back": None}
            runs.append(current)
        elif current is not None and status == "online" and returned(current["beat"], beat):
            current["back"], current = at, None
        previous = at if status != "offline" else previous
    return runs


def analyse_node(node, db, api, lost, total, error, add):
    node_id, label = node["nodeId"], node["label"]
    missing = [name for name, mine in (("DB", db), ("API", api)) if any(node_id not in r["nodes"] for r in mine)]
    for name in missing:
        add(f"{name} 값", BAD, f"{name} 표본에 이 노드가 빠진 때가 있음")
    seen = [r for r in db if node_id in r["nodes"]]
    shown = [r for r in api if node_id in r["nodes"]]
    if not seen or not shown:
        add("끊김과 복귀", UNKNOWN, "DB나 API 표본이 없음")
        return []

    def database_time(at):      # 같은 PC에서 센 시간을 DB 시계로 옮긴다.
        near = min(seen, key=lambda r: abs(r["ended"] - at))
        return near["now"] + timedelta(seconds=at - near["ended"])

    # (끝난 초, 상태, 신호, 신호 나이). API 나이는 요청을 보낸 때로 세어 실제보다 크게 잡지 않는다.
    stored = [(r["ended"], *r["nodes"][node_id], r["now"]) for r in seen]
    served = [(r["ended"], r["nodes"][node_id]["kernelStatus"], r["nodes"][node_id]["heartbeat"],
               database_time(r["started"])) for r in shown]
    clean = not missing
    for name, rows in (("DB", stored), ("API", served)):
        blank = sum(status in (None, "unknown") for _, status, _, _ in rows)
        if blank:
            clean = False
            add(f"{name} 상태 값", UNKNOWN, f"읽었지만 상태가 비어 있는 표본 {blank}개")
        odd = sorted({str(status) for _, status, _, _ in rows if status not in (None, "unknown", "online", "offline")})
        if odd:
            clean = False
            add(f"{name} 상태", BAD, f"online도 offline도 아닌 상태가 보임: {', '.join(odd)}")
        ages = [None if beat is None else (now - beat).total_seconds()
                for _, status, beat, now in rows if status == "online"]
        if any(age is None for age in ages):
            clean = False
            add(f"{name} 신호 나이", BAD, "online인데 신호 시각이 없는 표본이 있음")
        late = [age for age in ages if age is not None and age > OFFLINE_LIMIT]
        if late:
            clean = False
            add(f"{name} 신호 나이", BAD, f"마지막 신호가 60초를 넘었는데 online인 표본 {len(late)}개, 가장 긴 {max(late):.1f}초")

    stored_runs = offline_runs([r[:3] for r in stored], lambda old, new: new is not None and (old is None or new > old))
    served_runs = offline_runs([r[:3] for r in served], lambda old, new: True)
    episodes, used = [], set()
    if stored[0][1] == "offline" or served[0][1] == "offline":
        clean = False
        add("끊김과 복귀", UNKNOWN, "표본을 시작할 때 이미 offline이어서 시작 시각을 잴 수 없음")
    for run in stored_runs:
        # 같은 끊김의 API 표시는 그 마지막 신호 뒤, DB 복귀 앞에 처음 보인다. DB보다 먼저 보일 수도 있다.
        silent = None if run["beat"] is None else run["at"] - (
            next(r[3] for r in stored if r[0] == run["at"]) - run["beat"]).total_seconds()
        pair = next((i for i, other in enumerate(served_runs) if i not in used
                     and (silent is None or other["at"] > silent)
                     and other["at"] <= (run["back"] if run["back"] is not None else total) + MAX_GAP), None)
        other = None if pair is None else served_runs[pair]
        used.add(pair)
        clean = False
        if run["before"] is None or other is not None and other["before"] is None:
            continue                                # 시작을 못 본 끊김은 위에서 확인 못 함으로 적었다.
        episodes.append(judge_episode(label, run, other, silent, stored, served, total, error, database_time, lost, add))
    if any(i not in used and run["before"] is not None for i, run in enumerate(served_runs)):
        clean = False
        add("DB와 API의 끊김", BAD, "API에 보인 offline이 DB에는 보이지 않음")
    _, status, beat, now = stored[-1]
    if status == "online" and beat is not None and 20 < (now - beat).total_seconds() <= OFFLINE_LIMIT:
        clean = False
        add("끊김과 복귀", UNKNOWN, f"신호가 {(now - beat).total_seconds():.0f}초째 없는 상태에서 표본이 끝남")
    if clean:
        add("끊김과 복귀", OK, f"이 {total:.0f}초 동안 offline 표시 없음. 마지막 상태 {status}")
    return episodes


def judge_return(back, seen_back, stored, served, error):
    """두 시각의 차이가 시계 오차를 더해도 2초 이내면 맞음, 오차를 빼도 2초를 넘겨 반대편이 offline이면 다름이다.

    API 시각에는 끊김을 짧게 재지 않으려고 오차가 더해져 있다. 여기서는 그것을 빼고 비교한다.
    """
    if back is None and seen_back is None:
        return UNKNOWN, "표본이 끝날 때까지 복귀가 보이지 않음"
    seen_back = None if seen_back is None else seen_back - error
    served = [(at - error, *rest) for at, *rest in served]
    if back is not None and seen_back is not None and abs(back - seen_back) + error <= BACK_LIMIT:
        return OK, "DB와 API가 모두 online으로 돌아옴"
    database_first = seen_back is None or back is not None and back < seen_back
    first, later = (back, seen_back) if database_first else (seen_back, back)
    if any(at - first - error > BACK_LIMIT and (later is None or at < later) and status not in (None, "unknown", "online")
           for at, status, _, _ in (served if database_first else stored)):
        return BAD, "한쪽이 돌아온 뒤 2초 넘게 반대쪽은 online이 아니었음"
    return UNKNOWN, "한쪽의 복귀만 보였거나, 2초 안에 함께 돌아왔는지 표본과 시계 오차로 정할 수 없음"


def judge_episode(label, run, other, silent, stored, served, total, error, database_time, lost, add):
    """시작은 더 바뀌지 않는 마지막 신호, 끝은 DB와 API에서 offline이 처음 보인 표본 중 늦은 쪽."""
    beat = run["beat"]
    end_at = None if other is None else max(run["at"], other["at"])

    def stamp(at):
        return None if at is None else utc(database_time(at))

    episode = {"node": label, "lastHeartbeatAt": utc(beat), "dbOfflineFirstSeenAt": stamp(run["at"]),
               "apiOfflineFirstSeenAt": stamp(other and other["at"]), "endAt": stamp(end_at), "seconds": None,
               "dbBackAt": stamp(run["back"]), "apiBackAt": stamp(other and other["back"])}
    if silent is None or end_at is None:
        episode["verdict"], text = UNKNOWN, "마지막 신호나 API의 offline 표본이 없어 시간을 잴 수 없음"
    else:
        seconds = end_at - silent
        episode["seconds"] = round(seconds, 3)
        # 표본이 신호가 끊기기 전부터 있어야 하고, 시작부터 끝까지 빈 곳이 없어야 한다.
        hole = silent < 0 or any(h["from"] < end_at and h["to"] > silent for holes in lost.values() for h in holes)
        # 빈 곳이 있어도 마지막으로 offline이 아니었던 표본이 이미 60초 뒤면 넘은 것이 확실하다.
        # API 시각에는 오차가 더해져 있어, 가장 이른 때는 오차를 두 번 뺀 값이다.
        floor = max(run["before"], other["before"] - 2 * error) - silent
        text = f"마지막 신호부터 {seconds:.1f}초"
        if seconds > OFFLINE_LIMIT and (not hole or floor > OFFLINE_LIMIT):
            episode["verdict"], text = BAD, text + ", 60초를 넘음"
        elif hole:
            episode["verdict"], text = UNKNOWN, text + ". 사이에 읽지 못한 구간이 있어 합격으로 세지 않음"
        else:
            episode["verdict"], text = OK, text + ", 60초 이내"
    name = f"끊김 {utc(beat) or ''}".strip()
    add(name, episode["verdict"], text)
    episode["backVerdict"], text = judge_return(run["back"], other and other["back"], stored, served, error)
    add(name + " 복귀", episode["backVerdict"],
        f"{text}. DB {episode['dbBackAt'] or '안 보임'} / API {episode['apiBackAt'] or '안 보임'}")
    return episode


def plain_record(record):
    row = {"source": record["source"], "at": utc(record["at"]), "ok": record["ok"],
           "startedSeconds": round(record["started"], 3), "endedSeconds": round(record["ended"], 3)}
    if not record["ok"]:
        return {**row, "error": record["error"]}
    if record["source"] == "DB":
        return {**row, "dbNow": utc(record["now"]),
                "nodes": {k: [s, utc(b)] for k, (s, b) in record["nodes"].items()}}
    return {**row, "nodes": {k: [v["status"], v["reason"], v["kernelStatus"], utc(v["heartbeat"])]
                             for k, v in record["nodes"].items()}}


def collect(sources, seconds, take):
    """sources의 (이름, 읽기, 간격)을 정한 시간 동안 돌리고 take로 넘긴다. (걸린 시간, 끝까지 갔는지)"""
    sink, stop, begun, whole = queue.Queue(), threading.Event(), time.monotonic(), True
    threads = [threading.Thread(target=sample_loop, args=(name, read, every, stop, begun, sink), daemon=True)
               for name, read, every in sources]
    for thread in threads:
        thread.start()
    try:
        while time.monotonic() - begun < seconds:
            try:
                take(sink.get(timeout=0.2))
            except queue.Empty:
                pass
    except KeyboardInterrupt:
        whole = False
    finally:
        total = time.monotonic() - begun
        stop.set()
        for thread in threads:
            thread.join(timeout=TIMEOUT * 4)
    while not sink.empty():
        take(sink.get())
    return total, whole


STOPPED = {"target": "공통", "item": "표본 시간", "verdict": UNKNOWN, "detail": "정한 시간을 채우지 않고 멈춤"}


def run_sample(site, output, say, seconds, every):
    reader, api = Reader(site), Api(site)

    def database():
        now, nodes = reader.sample()
        return {"now": now, "nodes": nodes}

    stamp, records = file_stamp(), []
    name = f"samples-{stamp}.jsonl"
    say(f"{seconds}초 동안 {every}초마다 DB와 API를 읽습니다. 멈추려면 Ctrl+C를 누르세요.")
    with output.open(name) as handle:
        def take(record):
            records.append(record)
            handle.write(output.clean(json.dumps(plain_record(record), ensure_ascii=False) + "\n"))

        total, whole = collect((("DB", database, every), ("API", lambda: {"nodes": api.nodes()}, every)), seconds, take)
        handle.flush()
        os.fsync(handle.fileno())
    reader.close()
    api.close()
    results, episodes, lost = analyse(site.nodes, site.retired, [r for r in records if r["ended"] <= total], total)
    digest = hashlib.sha256((output.folder / name).read_bytes()).hexdigest()
    say(f"표본 파일 {name}  sha256 {digest}")
    return finish(output, say, "sample", results + ([] if whole else [STOPPED]), {
        "samples": {"file": name, "sha256": digest}, "everySeconds": every,
        "seconds": round(total, 3), "episodes": episodes, "unmeasured": lost}, stamp=stamp)


# ------------------------------------------------- 두 PC에서 나눠 읽기(db, api)

def tool_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def encode(value):
    """대조할 때 똑같이 되살릴 수 있게 시각은 마이크로초까지 남긴다."""
    if isinstance(value, datetime):
        return {"$time": value.astimezone(timezone.utc).isoformat(timespec="microseconds")}
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    raise TypeError


def decode(value):
    return moment(value["$time"]) if set(value) == {"$time"} else value


class Part:
    """한 줄에 기록 하나. 첫 줄은 무엇을 읽었는지, 끝 줄은 끝까지 썼는지를 남긴다."""

    def __init__(self, output, kind, run, mode):
        self.output, self.count = output, 0
        self.name = f"part-{kind}-{run}-{file_stamp()}.jsonl"
        self.handle = output.open(self.name)
        self.write({"format": 1, "part": kind, "run": run, "mode": mode, "begunAt": now_utc(),
                    "toolSha256": tool_digest(), "siteSha256": output.site.digest})

    def write(self, row):
        self.handle.write(self.output.clean(json.dumps(
            {"seq": self.count, **row}, ensure_ascii=False, default=encode, separators=(",", ":")) + "\n"))
        self.count += 1

    def close(self, say, seconds, whole, failed, login=None):
        self.write({"end": True, "seconds": seconds, "whole": whole, "login": login})
        self.handle.flush()
        os.fsync(self.handle.fileno())
        self.handle.close()
        digest = hashlib.sha256((self.output.folder / self.name).read_bytes()).hexdigest()
        say(f"기록 파일 {self.name}  sha256 {digest}")
        say("아직 대조하지 않았습니다. 이 결과만으로 정상인지 알 수 없습니다. compare에 두 파일과 위 sha256을 넣으세요.")
        left = login is not None and login.get("loggedOut") is not True
        if left:
            say(f"[{UNKNOWN}] {LOGOUT_UNKNOWN}")
        code = EXIT_OK if whole and not failed and not left else EXIT_UNKNOWN
        say(f"읽기 실패 {failed}번 · 끝 값 {code}")
        return code


def run_db_part(site, output, say, run, seconds, every):
    reader, part, failed = Reader(site), Part(output, "db", run, "db"), []

    def take(record):
        part.write(record)
        if not record["ok"]:
            failed.append(record["error"])

    say(f"{seconds}초 동안 {every}초마다 DB만 읽습니다. 이 시간 안에 PC5에서 api 명령을 끝내세요.")
    total, whole = collect((("DB", lambda: {"read": reader.full()}, every),), seconds, take)
    reader.close()
    return part.close(say, total, whole, len(failed))


def run_api_part(site, output, say, run, seconds, every):
    api, clock, failed = Api(site), Api(site), []
    part = Part(output, "api", run, "check" if seconds is None else "sample")
    if seconds is None:
        begun = time.monotonic()
        for index in range(ROUNDS):
            if index:
                time.sleep(ROUND_WAIT)
            say(f"{index + 1}/{ROUNDS}번째 읽는 중")
            record = read_api(site, api, begun)
            failed += record["errors"]
            part.write({"source": "ROUND", "ok": True, **record})
        total, whole = time.monotonic() - begun, True
    else:
        def take(record):
            part.write(record)
            if not record["ok"]:
                failed.append(record["error"])

        say(f"{seconds}초 동안 {every}초마다 API만 읽습니다.")
        sources = [("API", lambda: {"nodes": api.nodes()}, every)]
        if site.project:
            sources.append(("CLOCK", lambda: {"observed": certificates(site, clock)[0]}, CLOCK_EVERY))
        total, whole = collect(sources, seconds, take)
    api.close()
    clock.close()
    return part.close(say, total, whole, len(failed), site.login)


# --------------------------------------------------------------- 대조(compare)

def load_part(path, digest, kind, site):
    """바뀌었거나, 섞였거나, 끝까지 쓰지 않은 파일은 거절한다."""
    path = Path(path)
    what = {"db": "DB", "api": "API"}[kind]
    folder = private_dir(path.parent, f"{what} 파일이 있는")
    raw = private_file(folder, path.name, MAX_PART)
    if hashlib.sha256(raw).hexdigest() != digest.lower():
        raise Refused(f"{what} 파일의 sha256이 적어 온 값과 다름")
    try:
        if not raw.endswith(b"\n"):
            raise ValueError
        rows = [json.loads(line, object_hook=decode) for line in raw.decode().splitlines()]
        head, body, last = rows[0], rows[1:-1], rows[-1]
        if [r["seq"] for r in rows] != list(range(len(rows))) or last.get("end") is not True or head["format"] != 1:
            raise ValueError
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise Refused(f"{what} 파일이 끝까지 쓰이지 않았거나 형식이 틀림") from None
    if head["part"] != kind:
        raise Refused(f"{what} 자리에 다른 쪽 파일을 넣음")
    if head["toolSha256"] != tool_digest():
        raise Refused(f"{what} 파일을 만든 명령이 지금 명령과 다른 판임")
    if head["siteSha256"] != site.digest:
        raise Refused(f"{what} 파일을 만들 때의 nodes.json이나 api.json이 지금과 다름")
    return head, body, last


def clock_of(probes):
    """DB 시계의 시각이 담긴 응답들로 이 PC의 시계를 맞춘다. 못 믿으면 None이다.

    origin은 센 시간 0초의 DB 시각, error는 그 오차, skew는 이 PC의 벽시계에서 DB 시계를 뺀 초,
    worst는 오차까지 더한 가장 큰 차이다.
    """
    near = [p for p in probes if p["ended"] - p["started"] <= 0.5]
    if len(near) < 2:
        return None

    def skew(p):
        middle = p["wallStarted"] + (p["at"] - p["wallStarted"]) / 2
        return (middle - p["observed"]).total_seconds()

    best = min(near, key=lambda p: p["ended"] - p["started"])
    origin = best["observed"] - timedelta(seconds=(best["started"] + best["ended"]) / 2)
    for p in near:        # 도중에 시계가 뛰었으면 한 값으로 맞출 수 없다.
        if not p["started"] - CLOCK_STEP <= (p["observed"] - origin).total_seconds() <= p["ended"] + CLOCK_STEP:
            return None
    return {"origin": origin, "error": (best["ended"] - best["started"]) / 2, "skew": skew(best),
            "worst": max(abs(skew(p)) + (p["ended"] - p["started"]) / 2 for p in near)}


def wall_jumped(rows):
    """이 PC의 벽시계가 센 시간과 다르게 갔는지. 실패한 읽기까지 모든 기록의 앞뒤 시각을 본다."""
    if not rows:
        return False
    zero = rows[0]["wallStarted"]
    offsets = [(wall - zero).total_seconds() - count for r in rows
               for wall, count in ((r["wallStarted"], r["started"]), (r["at"], r["ended"]))]
    return max(offsets) - min(offsets) > CLOCK_STEP


def line_up(db_head, db_rows, api_head, api_rows):
    """API 쪽 시간을 DB 쪽 시간으로 옮기는 값과, 시각 비교를 믿을 수 있는지."""
    db_clock = clock_of([{**r, "observed": r["read"]["now"]} for r in db_rows if r["ok"]])
    probes = [r["clock"] for r in api_rows if r["source"] == "ROUND" and r["clock"]]
    api_clock = clock_of(probes + [r for r in api_rows if r["source"] == "CLOCK" and r["ok"]])
    info = {"api": api_clock and {k: round(api_clock[k], 3) for k in ("skew", "error", "worst")},
            "db": db_clock and {k: round(db_clock[k], 3) for k in ("skew", "error", "worst")}}
    jumped = [who for who, rows in (("DB를 읽은 PC", db_rows), ("API를 읽은 PC", api_rows + probes)) if wall_jumped(rows)]
    info["jumped"] = jumped
    if db_clock is None or api_clock is None:
        shift = (api_head["begunAt"] - db_head["begunAt"]).total_seconds()
        who = "DB를 읽은 PC" if db_clock is None else "API를 읽은 PC"
        return shift, 0.0, False, f"{who}와 DB의 시계 차이를 확인하지 못함", info
    shift = (api_clock["origin"] - db_clock["origin"]).total_seconds()
    text = f"API를 읽은 PC의 시계가 DB 시계보다 {api_clock['skew']:+.3f}초(오차 {api_clock['error']:.3f}초)"
    if jumped:
        return (shift, api_clock["error"] + db_clock["error"], False,
                f"{', '.join(jumped)}의 시계가 읽는 동안 {CLOCK_STEP}초 넘게 뛰어 시각을 비교하지 않음", info)
    trusted = api_clock["worst"] <= CLOCK_LIMIT
    return (shift, api_clock["error"] + db_clock["error"], trusted,
            text if trusted else text + ". 1초를 넘어 시각을 비교하지 않음", info)


#: 두 PC의 시각을 맞춰야만 판정할 수 있는 항목
TIMED_ITEMS = ("상태 대조", "신호 시각 대조", "API 신호 나이", "DB와 API의 끊김", "끊김")


def without_clock(results):
    for row in results:
        if row["item"].startswith(TIMED_ITEMS) and row["verdict"] != UNKNOWN:
            row.update(verdict=UNKNOWN, detail=row["detail"] + ". 두 PC의 시각을 맞출 수 없어 판정하지 않음")


def rounds_from_parts(db_rows, api_rows, shift, error):
    """API 회차마다 그 바로 앞과 뒤의 DB 표본을 붙여, 한 PC에서 읽은 것과 같은 모양으로 만든다."""
    good, rounds = [r for r in db_rows if r["ok"]], []
    for row in api_rows:
        first, last = row["started"] + shift - error, row["ended"] + shift + error
        before = next((r["read"] for r in reversed(good) if first - NEAR <= r["ended"] <= first), None)
        after = next((r["read"] for r in good if last <= r["started"] <= last + NEAR), None)
        errors = list(row["errors"])
        if before is None or after is None:
            errors.insert(0, f"DB: API를 읽은 때의 앞뒤 {NEAR:.0f}초 안에 DB 표본이 없음")
        rounds.append({**row, "before": before, "after": after, "errors": errors})
    return rounds


def records_from_parts(db_rows, api_rows, shift, error, total):
    """API를 읽기 시작한 때를 0초로 놓는다. API 시각은 시계 오차만큼 늦게 잡아 짧게 재지 않는다."""
    records = [{**r, "started": r["started"] - error, "ended": r["ended"] + error}
               for r in api_rows if r["source"] == "API" and r["ended"] <= total]
    for r in db_rows:
        row = {**r, "started": r["started"] - shift, "ended": r["ended"] - shift}
        if 0 <= row["ended"] <= total:
            if r["ok"]:
                row.update(now=r["read"]["now"], nodes={
                    k: (v["status"], v["heartbeat_at"]) for k, v in r["read"]["nodes"].items()})
            records.append(row)
    return records


def run_compare(site, output, say, args):
    parts = {kind: load_part(getattr(args, kind), getattr(args, kind + "_sha256"), kind, site) for kind in ("db", "api")}
    (db_head, db_rows, db_end), (api_head, api_rows, api_end) = parts["db"], parts["api"]
    if db_head["run"] != api_head["run"]:
        raise Refused("두 파일의 --run 이름이 다름")
    shift, error, trusted, text, clocks = line_up(db_head, db_rows, api_head, api_rows)
    if shift > db_end["seconds"] or shift + api_end["seconds"] < 0:
        raise Refused("두 파일을 읽은 시간이 겹치지 않음. 서로 다른 때의 결과임")
    clock = {"target": "공통", "item": "두 PC의 시계", "verdict": OK if trusted else UNKNOWN, "detail": text}
    extra = {"run": db_head["run"], "clocks": clocks, "apiMode": api_head["mode"],
             "inputs": {kind: {"sha256": getattr(args, kind + "_sha256").lower(), "begunAt": utc(parts[kind][0]["begunAt"]),
                               "seconds": round(parts[kind][2]["seconds"], 3)} for kind in parts}}
    if api_head["mode"] == "check":
        rounds = rounds_from_parts(db_rows, api_rows, shift, error)
        results = evaluate(site, rounds)
        extra["rounds"] = [raw_round(r) for r in rounds]
    else:
        total = api_end["seconds"]
        results, episodes, lost = analyse(
            site.nodes, site.retired, records_from_parts(db_rows, api_rows, shift, error, total), total, error)
        if not trusted:
            for episode in episodes:
                episode.update(verdict=UNKNOWN, backVerdict=UNKNOWN)
        extra.update(episodes=episodes, unmeasured=lost, seconds=round(total, 3))
        if not api_end["whole"]:
            results.append(STOPPED)
    if not trusted:
        without_clock(results)
    say(f"DB 기록 {extra['inputs']['db']['begunAt']}부터, API 기록 {extra['inputs']['api']['begunAt']}부터(각 PC의 시계)")
    return finish(output, say, "compare", [clock, *results], extra, login=api_end["login"])


# ------------------------------------------------------------------- 출력

def file_stamp():
    return now_utc().strftime("%Y%m%dT%H%M%S%fZ")


LOGOUT_UNKNOWN = "로그아웃: 창은 닫았지만 로그인 서버에서 로그아웃됐는지 확인하지 못함"


def finish(output, say, mode, results, extra, stamp=None, login=None):
    login = login or output.site.login or {}
    if login.get("loggedOut") is not True:
        item, why = LOGOUT_UNKNOWN.split(": ")
        results = [*results, {"target": "공통", "item": item, "verdict": UNKNOWN, "detail": why}]
    code = verdict_code(results)
    order = {BAD: 0, UNKNOWN: 1, OK: 2}
    for row in sorted(results, key=lambda r: (r["target"] != "공통", r["target"], order[r["verdict"]])):
        say(f"[{row['verdict']}] {row['target']} · {row['item']}: {row['detail']}")
    say("이 명령으로 볼 수 없는 항목")
    for item, why in NOT_VISIBLE:
        say(f"[{UNKNOWN}] {item}: {why}")
    counts = {v: sum(r["verdict"] == v for r in results) for v in (OK, BAD, UNKNOWN)}
    name, digest = output.json(f"{mode}-{stamp or file_stamp()}.json", {
        "tool": "observe_five_nodes", "toolSha256": tool_digest(),
        "mode": mode, "finishedAt": utc(now_utc()), "exitCode": code, "counts": counts, "login": login,
        "results": results, "notVisible": [{"item": i, "verdict": UNKNOWN, "why": w} for i, w in NOT_VISIBLE],
        **extra})
    say(f"결과 파일 {name}  sha256 {digest}")
    say(f"맞음 {counts[OK]}, 다름 {counts[BAD]}, 확인 못 함 {counts[UNKNOWN]} · 끝 값 {code}")
    if code == EXIT_OK:
        say("볼 수 있는 항목은 모두 맞았습니다. 위의 볼 수 없는 항목은 따로 확인해야 합니다.")
    return code


class Parser(argparse.ArgumentParser):
    def error(self, message):    # 잘못 넣은 값을 화면에 되풀이하지 않는다.
        self.exit(EXIT_REFUSED, "명령 형식이 틀렸습니다. --help로 확인하세요. 토큰과 접속 정보는 인자로 넣지 않습니다.\n")


def arguments(argv):
    parser = Parser(description="5대 노드 상태를 DB와 API에서 읽기만 하고 대조한다.", allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True, parser_class=Parser)
    for name, text in (
            ("check", "한 PC에서 세 번 읽고 대조"), ("sample", "한 PC에서 정한 시간 동안 1초 이하 간격으로 기록하고 판정"),
            ("db", "PC3에서 DB만 기록"), ("api", "화면이 있는 PC에서 로그인해 API만 기록. --seconds가 없으면 세 번 읽음"),
            ("compare", "db와 api가 만든 두 파일을 대조")):
        mode = modes.add_parser(name, help=text, allow_abbrev=False)
        mode.add_argument("--site", required=True, help="입력 파일이 있는 비공개 폴더")
        mode.add_argument("--out", required=True, help="결과를 쓸 비공개 폴더")
        if name in ("check", "sample", "api"):
            mode.add_argument("--candidate", required=True, help="승인된 후보 저장소 폴더")
        if name in ("db", "api"):
            mode.add_argument("--run", required=True, help="이번 관측의 이름. 두 PC에서 똑같이 넣음(영문, 숫자, -)")
        if name in ("sample", "db", "api"):
            top = DB_SECONDS if name == "db" else MAX_SECONDS
            mode.add_argument("--seconds", type=int, required=name != "api", help=f"{MIN_SECONDS}~{top}")
            mode.add_argument("--every", type=float, default=MIN_EVERY, help=f"{MIN_EVERY}~{MAX_EVERY}")
        if name == "compare":
            for kind in ("db", "api"):
                mode.add_argument(f"--{kind}", required=True, help=f"{kind} 명령이 만든 파일")
                mode.add_argument(f"--{kind}-sha256", required=True, help="그 PC의 화면에 나온 sha256")
    return parser.parse_args(argv)


def check_limits(args):
    seconds = getattr(args, "seconds", None)
    if seconds is not None:
        top = DB_SECONDS if args.mode == "db" else MAX_SECONDS
        if not MIN_SECONDS <= seconds <= top:
            raise Refused(f"--seconds는 {MIN_SECONDS}~{top}만 됨")
        if not MIN_EVERY <= args.every <= MAX_EVERY:
            raise Refused(f"--every는 {MIN_EVERY}~{MAX_EVERY}만 됨")
    if hasattr(args, "run") and not RUN.fullmatch(args.run):
        raise Refused("--run은 영문, 숫자, -로 40자까지만 됨")
    if args.mode == "compare" and not all(
            SHA256.fullmatch(v.lower()) for v in (args.db_sha256, args.api_sha256)):
        raise Refused("sha256은 64자리 값이어야 함")


def main(argv=None):
    guard = []

    def say(text):    # 화면도 결과 파일과 같은 검사를 거친다.
        print(guard[0].clean(text) if guard else text, flush=True)

    args = arguments(argv)
    try:
        check_limits(args)
        site = Site(args.site, {"db": ("db",), "api": ("api",), "compare": ()}.get(args.mode, ("db", "api")))
        output = Output(args.out, site)
        guard.append(output)
        try:
            if args.mode == "db":
                return run_db_part(site, output, say, args.run, args.seconds, args.every)
            if args.mode == "compare":
                return run_compare(site, output, say, args)
            log_in(site, args.candidate, say)
            seconds = getattr(args, "seconds", None)
            left, needed = site.token_seconds_left(), CHECK_SECONDS if seconds is None else seconds + 5
            if left < needed:
                raise Refused(f"로그인 뒤 토큰이 {max(0, left):.0f}초만 남아 끝까지 읽을 수 없음. 다시 실행해야 함")
            if args.mode == "api":
                return run_api_part(site, output, say, args.run, seconds, args.every)
            if args.mode == "check":
                return run_check(site, output, say)
            return run_sample(site, output, say, seconds, args.every)
        finally:
            site.forget()
            output.close()
    except Refused as exc:
        say(f"[실행 안 함] {exc}")
    except KeyboardInterrupt:
        say("[실행 안 함] 끝나기 전에 멈춤")
    except Exception as exc:  # noqa: BLE001 - 오류 글에 접속 정보가 있을 수 있어 종류만 적는다.
        say(f"[실행 안 함] 예상하지 못한 오류({type(exc).__name__})")
    return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
