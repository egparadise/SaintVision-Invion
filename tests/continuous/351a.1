( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
WANT='<PC3이면 none. 나머지는 PC3 ORIGIN_DONE의 해시 64자. PC2와 PC4는 pc2, PC1은 pc5. PC3이 ORIGIN_NOT_YET이면 봉인할 때 종이에 적은 값 앞에 paper:를 붙이고, 적은 값이 없으면 none>'
OWNER='<PC1과 PC4면 평소 쓰는 계정. PC2와 PC3이면 none>'
[[ $WANT =~ ^(none|(paper:)?[0-9a-f]{64})$ && $OWNER =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo '중단: WANT나 OWNER를 고치세요' >&2; exit 2; }
/usr/bin/python3 -I -B - "$WANT" "$OWNER" <<'PY'
import base64, hashlib, json, os, pwd, re, stat, sys, uuid
from pathlib import Path
want, owner = sys.argv[1:]; paper = want.startswith("paper:"); want = want.removeprefix("paper:")
TRUST, TOOLS, HEX = Path("/etc/saintvision/node-transition-approval"), Path("/opt/saintvision"), re.compile("[0-9a-f]{64}")
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def own(path, uid=0, folder=False):
    s = path.lstat()
    need((stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode) and s.st_uid == uid and not s.st_mode & 0o022, "소유자나 권한, 종류가 다릅니다. 고치지 말고 알립니다: " + str(path))
    return path
def boxes(folder, role, prefix="", uid=0):
    """Only the outside of a sealed copy is read: its name, its hash and whose it is. Nothing is opened."""
    if not os.path.lexists(folder): return []
    found = []
    for path in sorted(own(folder, uid, True).iterdir()):
        if not path.name.startswith(prefix) or not path.name.endswith(".box"): continue
        name, raw = path.name[len(prefix):-4], own(path, uid).read_bytes()
        need(HEX.fullmatch(name) and hashlib.sha256(raw).hexdigest() == name, "이름과 내용의 해시가 다른 보관본입니다. 지우지 말고 알립니다: " + str(path))
        doc = json.loads(raw); need((doc["format"], doc["role"]) == ("sv-recovery-1", role), "다른 키의 보관본입니다. 지우지 말고 알립니다: " + str(path))
        need(set(doc) == {"format", "role", "tenant", "blob"} and str(uuid.UUID(doc["tenant"])) == doc["tenant"] and len(base64.b64decode(doc["blob"], validate=True)) == 16428, "봉인 도구가 만든 모양이 아닙니다. 지우지 말고 알립니다: " + str(path))
        found.append(name)
    return found
def say(word, role, found):
    need(want == "none" or want in found, "적은 해시의 보관본이 이 PC에 없습니다. 다시 만들지 말고 알립니다")
    if not found: print(word + "_NOT_YET", role)
    sure = want != "none" and not (paper and len(found) > 1)
    for name in found: print(word + ("_UNKNOWN" if not sure else "_DONE" if name == want else "_EXTRA"), role, name)
    if found and not sure: print("  어느 것이 맞는지 정하지 못했습니다. 봉인, store, origin을 하지 않습니다")
def main():
    slot = own(Path("/etc/saintvision/sv-approval/slot")).read_text().strip()
    need(slot in ("node1", "node2", "node3", "node4"), "이 PC의 자리를 읽지 못했습니다")
    need((owner != "none") == (slot in ("node1", "node4")) and (slot != "node3" or want == "none"), "이 PC의 자리(" + slot + ")와 적은 값이 맞지 않습니다")
    if slot == "node3":
        home = TRUST / "issuance/recovery"; inside = sorted(own(home, 0, True).iterdir()) if os.path.lexists(home) else None
        if inside is None: print("ORIGIN_NOT_YET. NB-271a부터 합니다")
        else:
            need(len(inside) == 1, "recovery 폴더에 조직 폴더가 하나가 아닙니다. 그대로 두고 알립니다")
            names = sorted(p.name for p in own(inside[0], 0, True).iterdir())
            if not names: print("ORIGIN_NOT_YET")
            else:
                need(names == ["origin.json"], "origin.json 말고 다른 것이 있습니다. 갱신을 시작했거나 복구를 멈춘 것입니다. 그대로 두고 알립니다")
                raw = own(inside[0] / "origin.json").read_bytes(); doc = json.loads(raw)
                need(set(doc) == {"tenant", "epoch", "pc2", "pc5"} and doc["tenant"] == inside[0].name and HEX.fullmatch(doc["pc2"]) and HEX.fullmatch(doc["pc5"]), "origin.json의 내용이 다릅니다. 고치지 말고 알립니다")
                print("ORIGIN_DONE", hashlib.sha256(raw).hexdigest()); print("  pc2", doc["pc2"]); print("  pc5", doc["pc5"])
    elif slot == "node2": say("SEALED", "pc2", boxes(TRUST / "issuance/sealed", "pc2"))
    else:
        who = pwd.getpwnam(owner); need(who.pw_uid, "OWNER는 일반 계정입니다"); role = "pc2" if slot == "node4" else "pc5"
        say("STORED", role, boxes(Path(who.pw_dir) / "sv-recovery", role, role + "-", who.pw_uid))
    put = dict(endpoint="layout-endpoint", observe="s12-observe", backup="founding-backup-endpoint")
    if slot == "node3": put.update(gate="layout-gate", close="s12-close")
    for role, name in put.items():
        path = TOOLS / name; there = os.path.lexists(path)
        if there: own(path)
        print("COMMAND_" + ("THERE" if there else "NOT_YET"), role)
    if slot == "node3":
        path = TRUST / "layout-state"
        if os.path.lexists(path): need(own(path).read_text().strip() == "/etc/saintvision/founding-server", "고정된 창설 상태 폴더가 /etc/saintvision/founding-server가 아닙니다. 고치지 말고 알립니다"); print("STATE_FOLDER_FIXED")
    print("S8_ONCE_READ", slot)
try: main()
except (OSError, ValueError, KeyError, TypeError) as error: raise SystemExit("중단: 파일을 읽지 못했습니다 (" + type(error).__name__ + "). 아무것도 바꾸지 않았습니다") from None
PY
)
