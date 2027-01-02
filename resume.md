### 설치나 마감 도중에 노드가 멈췄을 때 이어 가기

**먼저 시각을 적는다.** `NB-174`의 `round`가 `ROUND READY`를 낸 때부터 10분이 기준이다. 설치하기 전에 그 노드의 `NB-224a`(PC5 노드면 `NB-224b`)의 칸을 채워 다른 창에 열어 둔다. 노드를 손으로 켜거나, 파일을 옛것으로 되돌리거나, 잠금 파일을 지우지 않는다. `pc5_manager.py start`도 쓰지 않는다. 되돌리기(`rollback`)는 창설한 노드에서 언제나 거절된다.

| 갱신 | 멈춘 곳 | 10분 안 | 10분 뒤 |
|---|---|---|---|
| 첫 갱신 | 설치 도중. PC3에 기록하기 전 | `NB-224a`/`b` → `NB-139`를 다시(새 60초 허가) → `NB-140` | **그 노드를 이 갱신에서 잃는다.** 노드는 켤 수 있어도 다시 검사받거나 설치 허가를 받지 못한다. `05-departure.md`의 `갱신 도중에 한 대가 멈췄을 때`로 간다 |
| 첫 갱신 | 설치 영수증이 나온 뒤, PC3에 기록하기 전 | `NB-139`를 다시 붙이면 같은 영수증이 나온다 → `NB-140` | 영수증이 이 PC나 PC5에 남아 있으면 `NB-140`부터 한다. 영수증 파일을 잃었으면 알린다 |
| 첫 갱신 | 마감 도중 | 기준은 10분이 아니라 마감 허가의 5분이다. `NB-142c`(PC5 노드면 `NB-173`의 `finalize`)를 다시 붙인다. 노드가 꺼져 있어 거절되면 `NB-224a`/`b`의 `finalize`를 하고 다시 붙인다 | 허가가 지났으면 `NB-142a`, `NB-142b`로 새 허가를 받는다. PC5 노드는 새 허가로 `NB-173`의 `finalize`를 한 번 붙여 파일을 넣는다(꺼진 노드라 실패한다). 그다음 `NB-224`와 마감을 다시 한다 |
| 둘째부터 | 노드를 멈추기 전에 끊김 | `NB-187`을 같은 값으로 다시 붙인다. 거절되면 더 하지 않고 알린다 | 그 자리가 아직 바뀌지 않았으면 `NB-174`의 `round`부터 다시 한다 |
| 둘째부터 | 노드를 멈춘 뒤 끊김(중계 기록이 `restarting`이고 영수증이 없음) | **10분 안에도 이어지지 않는다.** 정지 허가는 한 번만 쓸 수 있다. 이탈로 간다 | 같음 |
| 둘째부터 | 다시 켜진 뒤 확인만 끊김 | `NB-187`을 같은 값으로 다시 붙인다 | 같음 |

- 이어지지 않으면 시간을 쓰지 말고 바로 이탈로 간다. 이탈에는 승인 대기 10분이 꼭 든다.
- PC3에 이미 기록된 노드는 10분이 지나도 `round`에서 다시 검사받는다. 잃지 않는다.

### NB-224a (Linux 노드 PC `root`. 멈춘 첫 갱신을 이어 감. 터미널: `NB-T0`, `NB-T4`)

`STEP`은 설치 도중이면 `install`, 마감 도중이면 `finalize`다. 첫 갱신에만 쓴다.

```bash
( start || exit
STEP='<install 또는 finalize>'; BATCH='<batch.json의 SHA-256 64자>'
[[ $STEP =~ ^(install|finalize)$ && $BATCH =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 빈칸을 확인하세요' >&2; exit 2; }
[ ! -e "${ROOT:?}/first-fixed-finalized.json" ] || { echo '중단: 첫 갱신이 이미 마감된 노드입니다' >&2; exit 2; }
H="/etc/saintvision/renewal-bundle/$BATCH"; F="/etc/saintvision/s14-files/$BATCH/finalize"
if [ ! -e "$H" ]; then # PC3에는 옮긴 사본이 없다. 제품이 준비한 원본을 쓴다
  HOLD=/etc/saintvision/node-transition-approval/layout-state; files "$HOLD"
  H="$("$PY" -I -B -c 'import json,pathlib,sys; print(json.loads((pathlib.Path(pathlib.Path(sys.argv[1]).read_text().strip())/"leaf-rotation-batch.json").read_text())["bundlePath"])' "$HOLD")" || { echo '중단: PC3의 원본 묶음을 찾지 못했습니다' >&2; exit 2; }
fi
B="$H/nodes/${THIS_NODE:?}"
files "$H/batch.json" "$B/rotation.json"; [ "$(sha256sum <"$H/batch.json")" = "$BATCH  -" ] || { echo '중단: 묶음이 다릅니다' >&2; exit 2; }
MORE=()
if [ "$STEP" = finalize ]; then
  files "$F/commit-receipt.json" "$F/permit.json" "$F/permit.sig"
  OP="$("$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["operation"])' "$F/permit.json")"
  MORE=(--commit-receipt "$F/commit-receipt.json" --first-operation "$OP" --first-batch-manifest "$H/batch.json" --first-release "$F/permit.json" --first-release-signature "$F/permit.sig")
fi
run "$PY" "${NORMAL:?}/deploy/lan/worker_leaf_rotation.py" resume-publication --worker-root "$ROOT" --bundle "$B" "${MORE[@]}"
echo "RESUMED $STEP"
)
```

**정답**: `RESUMED`. 노드가 새 설정으로 켜졌다는 뜻이며 영수증은 아니다. 바로 표의 다음 블록을 한다.

### NB-224b (PC5 PowerShell. PC5 노드의 멈춘 첫 갱신을 이어 감)

```powershell
& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
$step = '<install 또는 finalize>'
$batch = '<승인한 batch.json의 SHA-256 64자>'
if (($python + $repo) -match '[<>]' -or @('install', 'finalize') -cnotcontains $step -or $batch -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 빈칸을 확인하세요' }
$round = Join-Path $env:USERPROFILE "SaintVisionIssuance\renewal-node5\$batch"
if (Test-Path -LiteralPath (Join-Path $round "$step\scope.json")) { throw '중단: 둘째 갱신용 자료입니다. 이 블록으로 하지 않습니다' }
$base = '/var/lib/docker/volumes/sv-pc5-fixed/_data'
$more = @()
if ($step -ceq 'finalize') {
  $key, $operation = & $python -I -B -c "import sys,json,pathlib; sys.path[:0]=[sys.argv[1]+'/tools',sys.argv[1]+'/deploy/lan']; from pc5_renewal import fingerprint; d=pathlib.Path(sys.argv[2]); f={n:(d/n).read_bytes() for n in ('commit-receipt.json','first-release.json','first-release.sig')}; print(fingerprint(f)); print(json.loads(f['first-release.json'])['operation'])" $repo (Join-Path $round 'finalize')
  if ($LASTEXITCODE -or $key -cnotmatch '^[0-9a-f]{64}$' -or -not $operation) { throw '중단: 마감 허가 파일을 확인하지 못했습니다' }
  $in = "$base/rounds/$batch/finalize/$key"
  $more = @('--commit-receipt', "$in/commit-receipt.json", '--first-operation', $operation, '--first-batch-manifest', "$base/rounds/$batch/inspect-install/batch.json", '--first-release', "$in/first-release.json", '--first-release-signature', "$in/first-release.sig")
}
Push-Location $repo
try { & $python -B tools/pc5_manager.py worker resume-publication --worker-root "$base/worker" --bundle "$base/rounds/$batch/inspect-install" @more } finally { Pop-Location }
if ($LASTEXITCODE) { throw '중단: 이어 가지 못했습니다. 시각을 보고 표의 다음 줄로 갑니다' }
"RESUMED $step"
}
```

**정답**: `RESUMED`. 설치면 바로 `NB-139`(`node5`), 마감이면 `NB-173`의 `finalize`를 다시 붙인다.
