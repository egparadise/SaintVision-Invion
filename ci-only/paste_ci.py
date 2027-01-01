"""Test branch only. The field blocks themselves, pasted into a real terminal, against a disposable server.
The terminal part follows tests/fixtures/shell_blocks.py of ci/claude/paste-check-11."""
import datetime as dt, fcntl, hashlib, json, os, pty, re, select, shutil, stat, struct, subprocess, sys, termios, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import pg_pitr_archive as lab
HERE, FAR = Path("/srv/pitr-field"), Path(os.environ["PITR_OFFSITE"]) / "far"
VENV = "/opt/saintvision/venv/bin/python"
bad = []


def blocks(name):
    text = (ROOT / "ci-only" / name).read_text(encoding="utf-8")
    return dict(re.findall(r"^### (NB-\w+).*?\n```bash\n(.*?)\n```", text, re.S | re.M))


B = {**blocks("00-terminal.md"), **blocks("13-pitr.md")}


B.update({'NB-90a': '( start || exit\nFAR_WAL=\'<복원 PC의 새 WAL 보관 폴더>\'\nfilled "$FAR_WAL"; [[ $FAR_WAL =~ ^/[A-Za-z0-9._/-]+$ && ! -e $FAR_WAL ]] || { echo \'중단: 절대 경로의 새 폴더가 아닙니다\' >&2; exit 2; }\n(umask 077; mkdir -- "$FAR_WAL" "$FAR_WAL/wal"); df -h -- "$FAR_WAL/wal"\necho "FAR_WAL_OK $(id -un) $FAR_WAL"\n)\n', 'NB-90b': '( start || exit\nCONFIG=\'<작성한 설정 파일>\' FAR_HOST=\'<계정@복원 PC>\' FAR_WAL=\'<NB-90a의 폴더>\' SEEN=\'<PC3의 WAL용 연결 폴더>\'\nfilled "$FAR_HOST" "$FAR_WAL"; files "$CONFIG"; ready REPO SEEN PYTHON_BIN; : "${REPO:?}" "${SEEN:?}" "${PYTHON_BIN:?}"\n[[ $FAR_WAL =~ ^/[A-Za-z0-9._/-]+$ && $FAR_HOST =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9.:-]+$ && $SEEN =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo \'중단: 복원 PC나 폴더의 형식이 다릅니다\' >&2; exit 2; }\n[ "$(id -u)" != 0 ] && docker version >/dev/null || { echo \'중단: Docker를 쓸 수 있는 일반 계정으로 하세요\' >&2; exit 2; }\n"$PYTHON_BIN" -I -c \'import json, sys; raise SystemExit(json.load(open(sys.argv[1]))["offsite"] != sys.argv[2])\' "$CONFIG" "$SEEN/wal" || { echo \'중단: 설정 파일의 offsite가 SEEN 아래의 wal 폴더가 아닙니다\' >&2; exit 2; }\n"$PYTHON_BIN" -I -c \'import json, os, sys; c = json.load(open(sys.argv[1])); raise SystemExit(any(os.path.realpath(c[k]).startswith(("/home/", "/root/", "/run/user/", "/tmp/", "/var/tmp/")) for k in ("archive", "backups", "offsite")))\' "$CONFIG" || { echo \'중단: 타이머가 읽지 못하는 자리입니다. 세 폴더를 /home, /root, /run/user, /tmp 밖에 두세요\' >&2; exit 2; }\n[ -z "$(ls -A -- "$SEEN")" ] && ! mountpoint -q -- "$SEEN" || { echo \'중단: 연결 폴더가 비어 있지 않거나 이미 연결됐습니다\' >&2; exit 2; }\nsudo -v </dev/tty\nwork="$(mktemp -d "${PRIVATE:?}/pitr.XXXXXX")"\nprintf \'FAR=%s:%s\\nSEEN=%s\\n\' "$FAR_HOST" "$FAR_WAL" "$SEEN" >"$work/offsite.env"; printf \'[Service]\\nUser=%s\\n\' "$(id -un)" >"$work/account.conf"\n[ -d /etc/saintvision ] || sudo install -d -m 0755 /etc/saintvision\nsudo install -m 0640 -g "$(id -gn)" "$CONFIG" /etc/saintvision/pitr.json; sudo install -m 0600 "$work/offsite.env" /etc/saintvision/pitr-offsite.env\n[ -r /etc/saintvision/pitr.json ] || { echo \'중단: 이 계정이 /etc/saintvision/pitr.json을 읽지 못합니다. 폴더 권한을 바꾸지 말고 보고하세요\' >&2; exit 2; }\nfor unit in sv-pitr-offsite sv-pitr-collect; do sudo install -D -m 0644 "$work/account.conf" "/etc/systemd/system/$unit.service.d/account.conf"; done\nsudo install -m 0644 "$REPO/deploy/release/sv-pitr-offsite.service" /etc/systemd/system/\nsudo systemctl daemon-reload; sudo systemctl enable --now sv-pitr-offsite.service\nfor i in $(seq 30); do mountpoint -q -- "$SEEN" && break; sleep 1; done\nmountpoint -q -- "$SEEN" || { echo \'중단: 복원 PC가 연결되지 않았습니다. journalctl -u sv-pitr-offsite.service를 확인하세요\' >&2; exit 2; }\n[ -d "$SEEN/wal" ] || { echo \'중단: 복원 PC의 폴더에 wal 폴더가 없습니다. NB-90a를 확인하세요\' >&2; exit 2; }\n"$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json offsite-init\nssh -o BatchMode=yes "$FAR_HOST" "test -f \'$FAR_WAL/wal/.sv-wal-offsite\'" || { echo \'중단: 표식이 복원 PC에 없습니다. PC3에 쓰였을 수 있으니 켜지 말고 보고하세요\' >&2; exit 2; }\necho OFFSITE_READY\n)\n', 'NB-92': '( start || exit\nCONTAINER=\'<운영 PostgreSQL 컨테이너 이름>\' RESTART=\'<01b-1 전이면 no, 지금 DB를 재시작하면 yes>\'\n[[ $RESTART = no || $RESTART = yes ]] || { echo \'중단: RESTART는 no 또는 yes입니다\' >&2; exit 2; }\nfilled "$CONTAINER"; ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }\n"$PYTHON_BIN" -I -c \'import json, sys; raise SystemExit(json.load(open("/etc/saintvision/pitr.json"))["container"] != sys.argv[1])\' "$CONTAINER" || { echo \'중단: 설정 파일의 컨테이너와 다릅니다\' >&2; exit 2; }\n"$PYTHON_BIN" -I -c \'import json, os; raise SystemExit(os.path.ismount(json.load(open("/etc/saintvision/pitr.json"))["offsite"] or ""))\' || { echo \'중단: offsite가 연결 지점 자체입니다. 켜지 말고 NB-90b부터 다시 하세요\' >&2; exit 2; }\ntool check\nif [ $RESTART = yes ]; then sure \'WAL 보관을 켜고 운영 DB를 지금 재시작합니다. 접속이 끊기고 이전 백업 영수증을 못 쓰게 됩니다.\' "$CONTAINER" \'시점 복구 준비\' tool enable --restart\nelse sure \'WAL 보관 설정을 저장합니다. 다음에 DB가 시작될 때 켜집니다.\' "$CONTAINER" \'시점 복구 준비\' tool enable; fi\necho "ENABLE_DONE RESTART=$RESTART"\n)\n', 'NB-93': '( start || exit\nready REPO PYTHON_BIN APPROVED_SHA; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }\ncmp -- "$REPO/tools/pitr_archive.py" /opt/saintvision/current/tools/pitr_archive.py || { echo \'중단: 설치된 릴리스의 도구가 승인된 것과 다릅니다\' >&2; exit 2; }\n"$PYTHON_BIN" -I -c \'import json, os; raise SystemExit(os.path.ismount(json.load(open("/etc/saintvision/pitr.json"))["offsite"] or ""))\' || { echo \'중단: offsite가 연결 지점 자체입니다. 켜지 말고 NB-90b부터 다시 하세요\' >&2; exit 2; }\ntool verify --switch\nsudo -v </dev/tty\nsudo install -m 0644 "$REPO/deploy/release/sv-pitr-collect.service" "$REPO/deploy/release/sv-pitr-collect.timer" /etc/systemd/system/\nsudo systemctl daemon-reload; sudo systemctl enable --now sv-pitr-collect.timer\nsince="$(date +%s)"; sleep 130\nsudo journalctl -u sv-pitr-collect.service --since "@$since" -o cat --no-pager | "$PYTHON_BIN" -I -c \'import json, sys\nrows = [json.loads(line) for line in sys.stdin if line.startswith("{")]\nseen = [r for r in rows if "alarms" in r]\nrefused = [r["refused"] for r in rows if "refused" in r]\nif len(seen) < 2: raise SystemExit("중단: 2분 동안 타이머의 상태 결과가 %d번입니다. %s" % (len(seen), refused[-1:]))\ncodes = {a["code"] for a in seen[-1]["alarms"]}\nif refused or codes - {"NO_BASE_BACKUP", "BASE_BACKUP_OLD"}: raise SystemExit("중단: 타이머 결과에 문제가 있습니다. 경보 %s, 거절 %s" % (sorted(codes), refused[-1:]))\nprint("ARCHIVING_OK 타이머 결과 %d번, 남은 경보 %s" % (len(seen), sorted(codes)))\'\n)\n', 'NB-97': '( start || exit\nTOOLS=\'<승인 SHA를 꺼낸 저장소 폴더>\' PYTHON_BIN=\'<Python 3.11 이상>\' KEY=\'<복구 식별 키 파일>\' FAR_WAL=\'<NB-90a의 폴더>\'\nBASE=\'<NB-82c의 새 폴더>/data\' WORK=\'<아직 없는 새 작업 폴더>\' IMAGE=\'<sha256:으로 시작하는 원본 PG16 이미지 ID>\'\nTARGET=\'<targetTime. 시간대 포함. 가장 최근까지는 latest>\' NAME=\'<새 컨테이너 이름>\'\nready TOOLS PYTHON_BIN BASE FAR_WAL; : "${TOOLS:?}" "${PYTHON_BIN:?}" "${BASE:?}" "${FAR_WAL:?}"; files "$KEY"; filled "$WORK" "$IMAGE" "$TARGET" "$NAME"\n[[ $WORK = /* && ! -e $WORK ]] || { echo \'중단: 절대 경로의 새 작업 폴더가 아닙니다\' >&2; exit 2; }\n(umask 077; mkdir -- "$WORK"); tool() { "$PYTHON_BIN" -B "$TOOLS/tools/pitr_archive.py" "$@"; }\necho "작업 폴더 $WORK 컨테이너 $NAME"\ntool unpack --source "$FAR_WAL/wal" --identity "$KEY" --out "$WORK/wal"\n(umask 077; tool recover --base "$BASE" --wal "$WORK/wal" --data "$WORK/data" --target-time "$TARGET" --image "$IMAGE" --name "$NAME" >"$WORK/recover.json") || { cat "$WORK/recover.json"; exit 2; }\ncat "$WORK/recover.json"; echo "RECOVERED_OK $NAME 127.0.0.1:55433 $WORK/recover.json"\n)\n', 'NB-98b': '( start || exit\nTOOLS=\'<승인 SHA를 꺼낸 저장소 폴더>\' PYTHON_BIN=\'<Python 3.11 이상>\' TOOL=\'<검토된 pitr_records.py>\' PIN=\'<검토자가 준 SHA-256>\'\nKEY=\'<복구 식별 키 파일>\' FAR_WAL=\'<NB-90a의 폴더>\' WORK=\'<아직 없는 새 작업 폴더>\' OUT=\'<아직 없는 copies.json 경로>\'\nready TOOLS PYTHON_BIN FAR_WAL; : "${TOOLS:?}" "${PYTHON_BIN:?}" "${FAR_WAL:?}"; files "$TOOL" "$KEY"; filled "$OUT"; echo "$PIN  $TOOL" | sha256sum -c\n[[ $WORK = /* && ! -e $WORK && $OUT = /* && ! -e $OUT ]] || { echo \'중단: 새 경로가 아닙니다\' >&2; exit 2; }\ncd -P -- "$TOOLS"; trap \'rc=$?; trap "" INT TERM HUP; rm -rf -- "$WORK" || { echo "확인: 운영 WAL의 평문이 남았습니다. 직접 지우세요: $WORK"; [ $rc != 0 ] || rc=3; }; echo "종료 코드 $rc"; exit $rc\' EXIT; trap \'exit 130\' INT TERM HUP\n(umask 077; mkdir -- "$WORK")\n"$PYTHON_BIN" -B tools/pitr_archive.py unpack --source "$FAR_WAL/wal" --identity "$KEY" --out "$WORK/wal"\n"$PYTHON_BIN" -B "$TOOL" copies --wal "$WORK/wal" --out "$OUT"\necho "COPIES_OK $OUT"\n)\n', 'NB-T0': 'filled() { local a; for a; do case "$a" in "") echo "중단: 빈 값이 있습니다" >&2; return 2;; *"<"*">"*) echo "중단: 채우지 않은 값: $a" >&2; return 2;; esac; done; }\nfiles() { local f; filled "$@" || return; for f; do [[ $f = /* && -f $f && ! -L $f ]] || { echo "중단: 절대 경로의 파일이 아닙니다: $f" >&2; return 2; }; done; }\nready() { local n v ok; for n; do v="${!n-}"; ok=0; case "$n" in\n    *SHA) [[ $v =~ ^[0-9a-f]{40}$ ]] && ok=1;; PY|*PYTHON*) [[ $v = /* && -x $v ]] && ok=1;; *NODE) filled "$v" && ok=1;;\n    *) [[ $v = /* && $v != /tmp && $v != /tmp/* && -d $v && ! -L $v ]] && ok=1;; esac\n  if [ $ok = 1 ]; then echo "$n=$v"; else echo "중단: $n 값을 고쳐 다시 붙이세요: $v" >&2; unset "$n"; fi; done; }\nstart() { set -euo pipefail; exec </dev/null; trap \'echo "종료 코드 $?"\' EXIT; }\nreadenv() { local f="$1"; shift; files "$f"; readonly REPO APPROVED_SHA "$@"; exec 3>&2; trap \'echo "중단: 환경 파일을 읽지 못했습니다. 종료 코드 $?" >&3\' EXIT; set -a; . "$f" >/dev/null 2>&1; set +a; exec 3>&-; trap \'echo "종료 코드 $?"\' EXIT; }\ntooldir() { filled "$@" "${APPROVED_SHA-}" || return; unset PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1\n  cd -P -- "$1" && [ -O . ] && [ -O tools/pc3_restore.py ] && [ "$(git rev-parse HEAD)" = "$APPROVED_SHA" ] && [ -z "$(git status --porcelain --untracked-files=all --ignored -- tools || echo x)" ] && [ -z "$(git ls-files -v -- tools | grep -v \'^H \')" ] || { echo \'중단: 복원 도구 폴더가 이 계정이 소유한 승인 커밋의 깨끗한 체크아웃이 아닙니다\' >&2; return 2; }\n  [ -z "${2-}" ] || [[ $PWD/ != "$(cd -P -- "$2" && pwd)"/* ]] || { echo \'중단: 복원 도구 폴더가 운영 폴더와 분리되지 않았습니다\' >&2; return 2; }; }\nrestored() { "$1" -I -c \'import json, sys\nr = json.load(open(sys.argv[1]))\nif r.get("pinConfirmed") is not True or r.get("contentMatched") is not True: raise SystemExit("중단: 복원 확인 값이 true가 아닙니다")\nprint("RESTORE_OK", r["revision"], "manifestSha256=" + r["manifestSha256"], "archiveSha256=" + r["archiveSha256"])\' "$2"; }\nrun() { filled "$@" || return; "$@"; }\nsave() { local name="$1" dir rc=0; filled "$@" || return; shift\n  case "$name" in */*|.*|-*) echo "중단: 파일 이름이 잘못됨: $name" >&2; return 2;; esac\n  dir="$(mktemp -d "${PRIVATE:?}/out.XXXXXX")" || return; (umask 077; "$@" >"$dir/$name") || rc=$?\n  [ $rc != 0 ] || [ -s "$dir/$name" ] || rc=1\n  if [ $rc = 0 ]; then echo "저장: $dir/$name"; else mv "$dir/$name" "$dir/$name.failed"; echo "실패: 저장하지 않았습니다" >&2; fi; return $rc; }\nsure() { local what="$1" target="$2" why="$3" again code; filled "$@" || return; shift 3\n  printf \'%s\\n  대상: %s\\n  사유: %s\\n\' "$what" "$target" "$why"\n  while read -r -s -t 0.2 -N 4096 again </dev/tty; do :; done\n  code="$(od -An -N4 -tu4 /dev/urandom)"; code=$(( code % 9000 + 1000 ))\n  read -r -p "대상 이름과 번호를 한 칸 띄어 적으세요. 번호 $code: " again </dev/tty\n  [ "$again" = "$target $code" ] || { echo "중단: 대상이나 번호가 다릅니다. 실행하지 않았습니다" >&2; return 2; }; "$@"; }\naskdsn() { read -r -s -p \'DSN(화면에 나오지 않음): \' INV_PROVISION_DSN </dev/tty; echo\n  [ -n "$INV_PROVISION_DSN" ] || { echo \'중단: DSN이 비었습니다\' >&2; return 2; }; }\n', 'NB-T1': "export REPO='<후보 저장소 폴더>'\nexport PYTHON_BIN='/opt/saintvision/venv/bin/python'\nexport APPROVED_SHA='<최종 승인 SHA 40자>'\nexport PRIVATE='<비공개 작업 폴더>'\nready REPO PYTHON_BIN APPROVED_SHA PRIVATE\n"})

def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name, "" if ok else str(detail)[-1200:], flush=True)
    if not ok:
        bad.append(name)


def fill(name, **values):
    def value(m):
        assert m[1] in values, (name, m[1])
        return f"{m[1]}='{values[m[1]]}'"
    return re.sub(r"\b(\w+)='<[^']*'", value, B[name])


class Shell:
    def __init__(self, *setup):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null")
            for key in list(os.environ):
                if key.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG", "PITR")):
                    del os.environ[key]
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'")
        for text in setup:
            self.paste(text)

    def paste(self, text, answer=None, number=True, limit=240, when=None):
        """``when=(file, bytes)`` types the bytes once the file exists. Returns the shown exit code and the output after the paste."""
        self.n += 1
        mark, data = f"END{self.n}", ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        got, until, asked, sent = b"", time.time() + limit, answer is None, False
        while time.time() < until:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], .2)
            if w:
                data = data[os.write(self.fd, data[:512]):]
            if r:
                try:
                    got += os.read(self.fd, 65536)
                except OSError:
                    return None, "SHELL CLOSED"
            if when and when[0].exists():
                os.write(self.fd, when[1]); when = None
            if not data and not r and not when:
                if not asked:
                    q = re.search("번호 (\\d{4}): $".encode(), got)
                    if q:
                        data, asked = (answer + (" " + q[1].decode() if number else "") + "\r").encode(), True
                    elif re.search("\n종료 코드 \\d+".encode(), got):
                        asked = True
                elif not sent:
                    data, sent = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                shown = re.findall(r"^종료 코드 (\d+)", out, re.M)
                return int(shown[-1]) if shown else int(m[1]), out.split("\n)\n")[-1]
        return None, "TIMEOUT " + got[-800:].decode("utf-8", "replace")


def sudo(*args):
    return subprocess.run(["sudo", *map(str, args)], check=True, capture_output=True, text=True).stdout


sudo("install", "-d", "-o", os.getuid(), "-g", os.getgid(), HERE)
for name in ("private", "seen"):
    (HERE / name).mkdir(mode=0o700)
sudo("install", "-d", "-o", os.getuid(), "/opt/saintvision", "/opt/saintvision/venv/bin")
Path(VENV).symlink_to(sys.executable)
for target in (HERE / "repo", Path("/opt/saintvision/current")):
    lab.run("git", "clone", "-q", "--no-local", ROOT, target)
sha = lab.run("git", "rev-parse", "HEAD", cwd=HERE / "repo").stdout.strip()
place = lab.Place(HERE / "lab")
records = HERE / "pitr_records.py"
shutil.copy(ROOT / "ci-only/pitr_records.py", records)
pin = hashlib.sha256(records.read_bytes()).hexdigest()
config = HERE / "private/pitr.json"


def configure(**changes):
    config.write_text(json.dumps({"container": lab.CONTAINER, "archive": str(place.base / "wal"), "backups": str(place.bases), "offsite": str(HERE / "seen" / "wal"),
                                  "recipient": place.recipient, "minFreeGiB": 1.5, "keepDays": 7, **changes}))


configure()
state = lambda: lab.tool.state(place.site.server())
T1 = fill("NB-T1", REPO=HERE / "repo", APPROVED_SHA=sha, PRIVATE=HERE / "private") if "PYTHON_BIN='<" not in B["NB-T1"] else ""
far_pc, pc3 = Shell(B["NB-T0"]), Shell(B["NB-T0"], T1)

for name in ("NB-90a", "NB-90b", "NB-91", "NB-92", "NB-95", "NB-96", "NB-97", "NB-98a", "NB-98b"):
    rc, out = Shell(B["NB-T0"], T1).paste(B[name])
    check(name + " with nothing filled in stops", rc not in (0, None) and "중단" in out, (rc, out))

rc, out = far_pc.paste(fill("NB-90a", FAR_WAL=FAR))
check("90a makes a private folder", rc == 0 and "FAR_WAL_OK" in out and stat.S_IMODE(FAR.stat().st_mode) == 0o700, (rc, out))
rc, out = far_pc.paste(fill("NB-90a", FAR_WAL=FAR))
check("90a leaves an existing folder alone", rc == 2, (rc, out))
b90 = fill("NB-90b", CONFIG=config, FAR_HOST=os.environ["USER"] + "@127.0.0.1", FAR_WAL=FAR, SEEN=HERE / "seen")
configure(archive="/home/runner")
rc, out = pc3.paste(b90)
check("90b refuses a folder the timer cannot read", rc == 2 and "/home" in out and not Path("/etc/saintvision/pitr.json").exists(), (rc, out))
configure()
rc, out = pc3.paste(b90)
check("90b connects the recovery PC", rc == 0 and "OFFSITE_READY" in out and (FAR / lab.tool.OFFSITE_MARK).is_file(), (rc, out))

rc, out = pc3.paste(fill("NB-91", EVERY=7))
check("91 reads only and says what is not measured", rc == 0 and "CHECK_OK" in out and "CAPACITY_NOT_CONFIRMED" in out and '"keepDays": 35' in out and state() == "off", (rc, out))
on = fill("NB-92", CONTAINER=lab.CONTAINER, RESTART="no")
rc, out = pc3.paste(on, answer=lab.CONTAINER, number=False)
check("92 without the number changes nothing", rc == 2 and state() == "off", (rc, out))
rc, out = pc3.paste(fill("NB-92", CONTAINER="another", RESTART="no"))
check("92 for another container stops", rc == 2 and state() == "off", (rc, out))
rc, out = pc3.paste(on, answer=lab.CONTAINER)
check("92 stores the settings", rc == 0 and "ENABLE_DONE" in out and state() == "on-after-restart", (rc, out))
rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="no"), answer=lab.CONTAINER)
check("96 takes them back without a restart", rc == 0 and state() == "off", (rc, out))
pc3.paste(on, answer=lab.CONTAINER)
place.compose("up", "-d", "--pull=never", "--no-deps", "--force-recreate", "postgres")
lab.answering()
check("the release step turns it on", state() == "on")

rc, out = pc3.paste(B["NB-93"], limit=400)
check("93 passes with only the missing base backup", rc == 0 and "ARCHIVING_OK" in out and "NO_BASE_BACKUP" in out.split("ARCHIVING_OK")[-1], (rc, out))
# Only the timer cannot reach the off-site folder; by hand everything works.
drop = Path("/etc/systemd/system/sv-pitr-collect.service.d/broken.conf")
(HERE / "broken").write_text(f"[Service]\nInaccessiblePaths={HERE / 'seen'}\n")
sudo("install", "-m", "0644", HERE / "broken", drop)
rc, out = pc3.paste(B["NB-93"], limit=400)
check("93 stops when only the timer fails", rc not in (0, None) and "ARCHIVING_OK" not in out.split("print(")[-1].split("\n", 1)[-1], (rc, out))
sudo("rm", drop); sudo("systemctl", "daemon-reload")

place.base_backup("base-1")
hand = [VENV, "-B", HERE / "repo/tools/pitr_archive.py", "--config", "/etc/saintvision/pitr.json"]
lab.run(*hand, "verify", "--switch")
rc, out = pc3.paste(B["NB-94"])
check("94 shows no alarm", rc == 0 and "NO_ALARM" in out, (rc, out))
rc, out = pc3.paste(fill("NB-95", CONTAINER=lab.CONTAINER), answer=lab.CONTAINER)
check("95 removes nothing while no backup is old enough", rc == 0 and "PRUNE_DONE" in out and '"deleteWal": 0' in out, (rc, out))

work = HERE / "work"
work.mkdir()
values = dict(TOOLS=HERE / "repo", PYTHON_BIN=VENV, KEY=place.base / "restore-pc/key", FAR_WAL=FAR)
rc, out = far_pc.paste(fill("NB-97", **values, BASE=place.open_backup("base-1"), WORK=work / "one", IMAGE=place.image, TARGET="latest", NAME="pitrcheck-pasted"))
check("97 recovers a separate server", rc == 0 and "RECOVERED_OK" in out and '"missingBetween": 0' in out and lab.query("SELECT count(*) FROM public.tenants", dsn=lab.DSN.replace(":5432", ":55433"))[0][0] >= 1, (rc, out))
lab.docker("rm", "-f", "pitrcheck-pasted")

rc, out = pc3.paste(fill("NB-98a", TOOL=records, PIN="0" * 64))
check("98a stops at another tool", rc not in (0, None) and "CAPTURE_OK" not in out.split("print(")[-1].split("\n", 1)[-1], (rc, out))
rc, out = pc3.paste(fill("NB-98a", TOOL=records, PIN=pin))
check("98a writes the archive records", rc == 0 and len(list((HERE / "private").glob("ac11-pitr.*/capture.json"))) == 1, (rc, out))
values.update(TOOL=records, PIN=pin)
rc, out = far_pc.paste(fill("NB-98b", **values, WORK=work / "two", OUT=work / "copies.json"))
check("98b hashes the copies and removes the plaintext", rc == 0 and "COPIES_OK" in out and (work / "copies.json").is_file() and not (work / "two").exists(), (rc, out))
slow = work / "python"
slow.write_text(f'#!/bin/bash\n{VENV} "$@" || exit\n[[ " $* " != *" unpack "* ]] || {{ touch {work}/reached; sleep 30; }}\n')
slow.chmod(0o755)
rc, out = far_pc.paste(fill("NB-98b", **{**values, "PYTHON_BIN": slow}, WORK=work / "three", OUT=work / "copies-3.json"), when=(work / "reached", b"\x03\x03\x03"))
check("98b stopped by Ctrl-C leaves no plaintext", rc == 130 and not (work / "three").exists(), (rc, out))
slow.write_text(f'#!/bin/bash\n{VENV} "$@" || exit\n[[ " $* " != *" copies "* ]] || sudo chattr +i {work}/four/wal\n')
rc, out = far_pc.paste(fill("NB-98b", **{**values, "PYTHON_BIN": slow}, WORK=work / "four", OUT=work / "copies-4.json"))
check("98b says which plaintext it could not remove", rc == 3 and str(work / "four") in out and "평문이 남았습니다" in out, (rc, out))
sudo("chattr", "-i", work / "four/wal")

rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="yes"), answer=lab.CONTAINER)
lab.answering()
active = subprocess.run(["systemctl", "is-active", "sv-pitr-collect.timer", "sv-pitr-offsite.service"], capture_output=True, text=True).stdout.split()
check("96 turns everything off", rc == 0 and state() == "off" and "active" not in active, (rc, out, active))
again = fill("NB-92", CONTAINER=lab.CONTAINER, RESTART="yes")
rc, out = pc3.paste(again)
check("92 stops while the recovery PC is not connected", rc == 1 and state() == "off" and "ENABLE_DONE RESTART=yes" not in out, (rc, out))
rc, out = pc3.paste(b90)
check("90b connects it again", rc == 0 and "OFFSITE_READY" in out, (rc, out))
began = lab.query("SELECT pg_postmaster_start_time()")
rc, out = pc3.paste(again, answer=lab.CONTAINER)
lab.answering()
check("92 with a restart turns it on now", rc == 0 and "ENABLE_DONE RESTART=yes" in out and state() == "on" and lab.query("SELECT pg_postmaster_start_time()") > began, (rc, out))
rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="no"), answer=lab.CONTAINER)
check("96 without a restart waits for the next one", rc == 0 and state() == "off-after-restart", (rc, out))
lab.note(step="pasted-blocks", failed=len(bad))
print("FAILED" if bad else "ALL OK", bad)
raise SystemExit(bool(bad))
