# test.sh가 불러 쓴다. 제품의 capture는 진짜이고, 그 안의 등록 확인(node_host_boot.pinned)만 대역이다.
echo '== 관측 앞뒤의 상태 한 줄'
BT=/opt/saintvision/repo/tools; B='r agent-read sv-read boundary'; SB='sudo -u sv-read sudo -n /usr/local/sbin/sv-read-boundary'
is '파일 권한' "$(sudo stat -c '%U:%G %a' /usr/local/sbin/sv-read-boundary)" 'root:root 755'
is '등록하지 않은 노드는 거절(제품 그대로)' "$($B):$?" 'boundary unavailable: capture:1'
sudo cp $BT/node_host_boot.py /tmp/nhb.keep; snap(){ sudo find /opt/saintvision/repo /etc/saintvision /srv /usr/local -xdev -printf '%p %s %T@ %m\n' 2>/dev/null | sort | sha256sum; }
fake(){ sudo tee $BT/node_host_boot.py >/dev/null <<P
import json,os,subprocess,sys
def pinned(root):
    assert str(root) == "/srv/saintvision-node/$SLOT/worker" and os.geteuid() == 0
    assert not [k for k in os.environ if k not in ("PATH","LC_ALL","LC_CTYPE","PWD","SHLVL","_")], "environment"
    i = json.loads(subprocess.check_output(["/usr/bin/docker","--host","unix:///var/run/docker.sock","inspect","saintvision-postgres"]))[0]
    facts = dict(node="nod_01ARZ3NDEKTSV4RRFFQ69G5FAV", tenant="11111111-1111-4111-8111-111111111111", epoch="22222222-2222-4222-8222-222222222222", container=i["Id"], certificate="a"*64, policy="b"*64, layout="TOPSECRET")
    entry = dict(running=i["State"]["Running"], restarting=i["State"]["Restarting"], started=i["State"]["StartedAt"], Env="TOPSECRET")
    $1
    return facts, entry
P
}
fake pass; s0=$(snap); o=$($B); is 'boundary 종료 코드' "$?" 0; is '한 줄' "$(wc -l <<<"$o")" 1; is '아무 파일도 바뀌지 않음' "$(snap)" "$s0"
is '항목 아홉 개' "$(python3 -I -c 'import json,sys; print(*sorted(json.loads(sys.stdin.read())))' <<<"$o")" 'at boot certificate container epoch node policy started tenant'
is '제품의 검사를 통과' "$(cd /tmp; sudo /opt/saintvision/venv/bin/python -B -c 'import json,sys; sys.path.insert(0,"/opt/saintvision/repo/tools"); import founding_observation_report as r; r.validate_boundary(json.loads(sys.stdin.read())); print("VALID")' <<<"$o" 2>&1)" VALID
has '실제 컨테이너 번호' "$o" "$(docker inspect -f '{{.Id}}' saintvision-postgres)"; has '실제 부팅 번호' "$o" "$(cat /proc/sys/kernel/random/boot_id)"; hasnt '비밀 값 없음' "$o" TOPSECRET
is '환경을 끼워도 같음' "$(s agent-read sv-read '-oSetEnv=LC_EVIL=1 PYTHONPATH=/tmp/evil BASH_ENV=/tmp/evil' sv-read@$A boundary | grep -v setlocale | cut -c1-7)" '{"at": '
for c in 'boundary ' ' boundary' 'boundary x' 'boundary;id' 'boundary node1' 'BOUNDARY' $'boundary\nid' 'sudo -n /usr/local/sbin/sv-read-boundary' 'boundary --worker-root /tmp'; do is "boundary 모양 거절: ${c//$'\n'/\\n}" "$(r agent-read sv-read "$c"):$?" 'refused:64'; done
hasnt '중계 계정은 못 씀' "$(r relay sv-relay boundary)" '"node"'
sudo -u sv-relay sudo -n /usr/local/sbin/sv-read-boundary >/dev/null 2>&1; [ $? != 0 ] && pass '중계 계정의 sudo 거절' || fail '중계 계정의 sudo'
is 'sudo로 바로 불러도 됨' "$($SB 2>/dev/null | cut -c1-7)" '{"at": '
for a in x --worker-root '/tmp'; do $SB $a >/dev/null 2>&1; [ $? != 0 ] && pass "sudo 인자 거절: $a" || fail "sudo 인자 허용: $a"; done
is '직접 불러도 인자 거절' "$(sudo /usr/local/sbin/sv-read-boundary x 2>&1):$?" 'refused:64'
# 제품이 다른 것을 내면 내용을 보이지 않는다
while IFS='|' read -r name line want; do fake "$line"; is "거절: $name" "$($B):$?" "boundary unavailable: $want:1"; done <<'L'
멈춘 노드|entry["running"] = False|capture
다시 켜지는 중|entry["restarting"] = True|capture
증명 지문이 다른 모양|facts["certificate"] = "TOPSECRET"|fields
조직 번호가 다른 모양|facts["tenant"] = "x\\n{}"|fields
노드 번호가 다른 모양|facts["node"] = "node1"|fields
앞에 다른 줄|print("TOPSECRET")|fields
항목이 하나 더|import __main__ as q, types; q.json = types.SimpleNamespace(dumps=lambda r, **k: json.dumps(dict(r, extra="TOPSECRET"), sort_keys=True))|fields
항목이 하나 모자람|import __main__ as q, types; q.json = types.SimpleNamespace(dumps=lambda r, **k: json.dumps({x: v for x, v in r.items() if x != "policy"}, sort_keys=True))|fields
L
fake pass; sudo cp /etc/saintvision/sv-approval/slot /tmp/slot.keep
for x in node5 '../x' ''; do printf '%s' "$x" | sudo tee /etc/saintvision/sv-approval/slot >/dev/null; is "자리가 틀리면 거절: [$x]" "$($B):$?" 'boundary unavailable: slot:1'; done
sudo rm /etc/saintvision/sv-approval/slot; is '자리가 없으면 거절' "$($B):$?" 'boundary unavailable: slot:1'
sudo install -m 0444 /tmp/slot.keep /etc/saintvision/sv-approval/slot; has '되돌린 뒤 다시 됨' "$($B)" '"node"'
sudo install -m 0644 /tmp/nhb.keep $BT/node_host_boot.py; is '제품 파일을 되돌림' "$(sudo sha256sum < $BT/node_host_boot.py)" "$(sha256sum < product/tools/node_host_boot.py)"
