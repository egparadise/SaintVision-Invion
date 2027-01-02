"""The list of the S0 to S4 trial: the common list and what only that trial sets up. `python make_s04.py` writes it, the unit test compares it."""
import copy, json
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
CHANNELS = "b7e0013ade09771de5a13d4fa263981d26e9afd3e24f310e239a0f51ad3a42b8"
KIT = ("ea728b889170fcfcc3df105c3de2a383ddd13d31f85ec1933b6b9e1a3397d19f", "현장 식별자가 든 묶음을 공개할 수 없어 목록 해시 한 줄만 시험용 값으로 둔 NB-313. 줄의 차례와 해시를 뺀 모든 칸, 내용이 다른 파일 서른 개의 이름은 시험이 승인된 목록과 대조한다")
# The PC5 of the trial is a Linux machine, so what a person runs in its Windows window cannot run there as it stands.
PC5 = (("225b.1", "fe7d8c7f3cf368cb8a91d3ce1e2a68028a250b038a0cfb63441dfdcd292470ad",
        "NB-225b의 원격 읽기 본문은 한 글자도 바꾸지 않고, Windows PowerShell인 앞뒤만 Linux 명령으로 옮긴 대역. Windows 쪽의 입력 검사, 결과 판정과 저장은 이 시험이 확인하지 않는다"),
       ("225a.1", "056622aeb0c47e49b4ef2c1341d66f1e7cfc814d4e05fd953801a4ae21a54461",
        "사람이 PC5 화면에서 보고 적는 공개키 지문을 읽기만 하는 대역. 키는 봉인 전에 만든 시험용이고, PC5에서 키를 만드는 일은 이 시험이 확인하지 않는다"))
LOGIN = "quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f"
START = ("set -a; . /run/secrets/keycloak.env; set +a; exec /opt/keycloak/bin/kc.sh start --hostname=https://login.test --hostname-strict=true --http-enabled=false "
         "--https-certificate-file=/run/certs/server-chain.pem --https-certificate-key-file=/run/certs/server-key.pem")


def entries():
    before = "현장에서 S0 전에 이미 있는 로그인 서버와 그 자료를 대신하는 합성본. 봉인 전에만 만든다"
    def e(id, kind, what, *change, machine="pc3", category="virtual-pc", reason=before, **more):
        return dict(id="s04-" + id, machine=machine, kind=kind, what=what, change=list(change), category=category, reason=reason) | more
    sealed = dict(stage="machines")
    for name in ("continuous-old-login", "sv-idp"):
        yield e("box-" + name, "container", name, "made", **sealed, runs=dict(image=LOGIN, command=["/bin/bash", "-ec", START], network="bridge"))
    yield e("login-image", "image", "quay.io/keycloak/keycloak:<none>@" + LOGIN.partition("@")[2], "made", **sealed)
    yield e("login-volume", "volume", "continuous-h2", "made", **sealed)
    yield e("old-db-image", "image", "postgres:<none>@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9", "made", **sealed)
    yield e("old-program-image", "image", "ubuntu:26.04@base", "made", **sealed)
    yield e("old-db-empty", "volume", "fixture-old-db-empty", "made", **sealed)
    for n, path in enumerate(("/var/lib/docker/volumes/fixture-old-db-keep", "/var/lib/docker/volumes/fixture-old-db-empty", "/var/lib/docker/volumes/continuous-h2", "/srv/trial-idp", "/root/continuous/former", "/root/s0-input", "/root/s04-input", "/root/trial-web")):
        yield e(f"before-{n}", "file", path, "made", **sealed)
        yield e(f"before-{n}-in", "file", path + "/*", "made", **sealed)
    paper = "사람이 종이나 승인 기록에서 보고 적는 값. 앞 블록의 화면에서 나오는 값이 아니다"
    for pc, name in (("pc1", "225a.1:HOST_FP"), ("pc1", "225a.1:FROM"), ("pc1", "242.1:PC3"), ("pc1", "242.1:PORTS"), ("pc3", "311.1:LIST_SHA"), ("pc4", "311.1:LIST_SHA"),
                     ("pc1", "134.1:SOURCE"), ("pc1", "134.1:C19_COMMIT"), ("pc1", "134.1:C19_TREE"), ("pc1", "134.1:C19_RELEASE_BRANCH")):
        yield e("paper-" + pc + "-" + name.replace(".1:", "-"), "value", name, "made", machine=pc, category="human-stand-in", reason=paper)
    screen = "일반 계정으로 들어갈 때 Ubuntu가 스스로 적는 안내문"
    yield e("motd", "file", "/run/motd.dynamic", "made", "size", "written", "inode", machine="pc1", reason=screen)
    yield e("motd-seen", "file", "/home/trialuser/.cache", "made", machine="pc1", reason=screen)
    yield e("motd-seen-in", "file", "/home/trialuser/.cache/motd.legal-displayed", "made", machine="pc1", reason=screen)
    yield e("kit", "file", "/srv/received-kit", "made", category="human-stand-in", reason="사람이 평소 계정으로 옮겨 놓은 도구 묶음을 대신하는 폴더")
    yield e("kit-in", "file", "/srv/received-kit/*", "made", category="human-stand-in", reason="사람이 평소 계정으로 옮겨 놓은 도구 묶음을 대신하는 폴더")
    for pc in ("pc1", "pc2", "pc4", "pc5"):
        yield e("kit-" + pc, "file", "/srv/received-kit", "made", machine=pc, category="human-stand-in", reason="사람이 평소 계정으로 옮겨 놓은 도구 묶음을 대신하는 폴더")
        yield e("kit-in-" + pc, "file", "/srv/received-kit/*", "made", machine=pc, category="human-stand-in", reason="사람이 평소 계정으로 옮겨 놓은 도구 묶음을 대신하는 폴더")


def build(common):
    doc = copy.deepcopy(common)
    doc["channels"] = CHANNELS
    doc["standins"] = doc["standins"] + [dict(block="313.1", template=KIT[0], category="human-stand-in", reason=KIT[1])] + [dict(block=block, template=pin, category="virtual-pc", reason=why) for block, pin, why in PC5]
    doc["services"] = doc["services"] + [dict(machine="pc3", kind="container-file", what="sv-idp:/tmp/hsperfdata_keycloak/*", running="container:sv-idp", reason="로그인 서버의 Java가 스스로 고쳐 쓰는 자기 상태 파일")]
    doc["allow"] = doc["allow"] + list(entries())
    return doc


if __name__ == "__main__":
    doc = build(json.loads((HERE / "rehearsal-allow.json").read_bytes()))
    (HERE / "rehearsal-allow-s04.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf8", newline="\n")
