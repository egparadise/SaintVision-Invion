# 릴리스 워크플로를 시작하는 방법

실물 노드, 복원, 갱신, 전환처럼 오래 걸리는 시험은 `agent/claude/final-release`에 올리거나 직접 시작할 때만 돕니다. `main`에 합친 뒤에는 자동으로 돌지 않으므로, 필요할 때 `gh workflow run <파일> --ref main`으로 직접 시작합니다.

최종 SHA에서 무엇을 어떻게 시작하는지는 `python tools/collect_release_verdict.py starts`가 보여 줍니다.

## 두 줄 판정과 PC3의 S12 묶음

`judge`의 첫 줄은 GitHub에서 잰 것이고, 둘째 줄은 실제 장비나 사람이 확인할 것입니다. S12는 두 줄에
모두 있습니다. 첫 줄의 S12는 일회용 환경에서 PITR 설정, 목표 시점 복구, 백업 확인, 입력값, 배정 문을
다루는 도구와 절차가 작동한다는 뜻이며 PC3의 상태를 말하지 않습니다.

둘째 줄은 PC3에서 같은 도구 `tools/collect_s12_acceptance_evidence.py`를 최종 SHA의 깨끗한 작업
폴더에서 실행해 만든 묶음으로만 확인합니다.

```sh
python tools/collect_release_verdict.py judge --sha <SHA> --out <fetch 폴더> --on-site <PC3 묶음 폴더>
```

묶음이 없거나, 여러 개이거나, 다른 SHA이거나, GitHub에서 만들었거나, 형식 검사를 통과하지 못하면
둘째 줄의 S12 항목은 모두 미확인입니다.

운영 환경에서만 잴 수 있는 네 항목(로그인한 사람의 실제 화면 사용, 다섯 노드 여정, 운영 RPO/RTO,
목표 시점 복구)은 `--on-site-evidence`로 원자료를 줘야 판정합니다. 형식과 거절 조건은
`docs/on-site-evidence.md`에 있습니다.

묶음에 적힌 이 네 항목의 PASS는 그대로 믿지 않습니다. 최종 판정에도 같은 원자료를 주면 원자료와 운영 DB로
다시 판정하고, 결과가 묶음과 똑같을 때만 확인된 것으로 셉니다. 원자료를 주지 않거나 결과가 다르면 미확인입니다.

```sh
python tools/collect_release_verdict.py judge --sha <SHA> --out <fetch 폴더> --on-site <PC3 묶음 폴더> \
  --on-site-evidence <원자료 폴더> --release-manifest <승인한 이미지 목록> --tenant <테넌트>
```

`INV_READINESS_DSN`에 운영 DB의 읽기 연결을 넣고 최종 SHA의 작업 폴더에서 실행합니다. 측정한 지 14일이 지나면
다시 확인할 수 없으므로 그 안에 판정합니다. 묶음의 나머지 항목은 운영 DB를 읽은 수집기의 결과를 그대로 씁니다.
