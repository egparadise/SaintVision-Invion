# 작업 이미지

Workspace 작업이 실행되는 컨테이너 이미지입니다. 보통 작업, 웹 터미널, 저장점과 재개가 모두 이 이미지 하나를 씁니다.
`deploy/testing/Dockerfile.python-node`는 시험 전용이며 운영에 쓰지 않습니다.

## 들어 있는 것

- Python 3.12(`/usr/local/bin/python3`)와 표준 라이브러리. `python3`와 `python`으로도 부를 수 있습니다.
- Python이 쓰는 Debian 라이브러리(OpenSSL, SQLite, zlib, readline 등), 시간대 자료, 터미널 정의.
- 작업을 감독하는 `/inv-supervisor`.

실행 파일은 `/inv-supervisor`와 Python 둘뿐입니다. 정확한 버전과 모듈 목록은 이미지의
`/usr/share/saintvision/contents.json`과 빌드가 남기는 `evidence.json`의 `contents`에 있습니다.

## 없는 것

- GPU 지원: CUDA, NVIDIA 라이브러리.
- 학습·분석 라이브러리: PyTorch, TensorFlow, scikit-learn, NumPy, pandas 등.
- `pip`. 작업에는 네트워크도 없어서 실행 중에 패키지를 설치할 수 없습니다. 순수 Python 코드는 Workspace 파일로 넣어 쓸 수 있습니다.
- 셸(`sh`, `bash`), Git, 컴파일러, 패키지 관리자. `os.system`과 `subprocess(..., shell=True)`는 실패합니다.
  웹 터미널은 승인된 Python 프로그램에 연결되며 셸을 열지 않습니다.
- `tkinter`, `idlelib`, `turtle`, `ensurepip`.

작업은 관리자 권한 없는 사용자 `65532`로, 읽기 전용 바탕에서 실행됩니다. 쓸 수 있는 곳은 `/workspace`와 `/tmp`입니다.

## 빌드와 해시 기록

`Reviewed workload image` 워크플로(`reviewed-workload-image.yml`)가 최종 SHA에서 만듭니다. 바탕은 해시로 고정한
`python:3.12-slim-trixie`이고, 빌드 단계는 네트워크 없이 돌아 추가로 받는 패키지가 없습니다. 두 번 따로 빌드한 묶음이
바이트까지 같아야 통과합니다. 바탕의 해시는 Python 쪽 재료만 고정합니다. 같은 묶음이 나오려면 감독 프로그램의 소스와
Go 버전, `collect_runtime.py`, Dockerfile과 묶는 도구도 같아야 하며, 이들은 최종 SHA와 워크플로가 고정합니다.
묶는 도구는 승인한 바탕, 설정, 기록된 실행 파일과 라이브러리(경로, 권한, 해시)가 아니면 거절합니다. 워크플로는 그 묶음을 그대로 읽어 들여 실제 노드에서 보통 실행, 웹 터미널, 저장점과 재개를 확인합니다.

묶음 `reviewed-workload-linux-amd64`는 14일 동안 보관되므로 그 안에 내려받습니다. 노드 이미지와 같은 도구로 만들어
`evidence.json`의 항목도 같습니다. `revision`은 최종 SHA, `executable`은 `/inv-supervisor`의 해시이며, `base`(바탕의 해시),
`python`(Python 실행 파일의 해시), `contents`가 더 있습니다. 노드 이미지에만 있는 `approvalPathSHA256`은 없습니다.

바탕을 새 판으로 바꿀 때는 `deploy/workload/Dockerfile`의 해시 두 곳과 `tools/package_workload_candidate.py`의
승인값을 함께 바꾸고 다시 검토받습니다.

## 승인과 노드 반영

새 승인 방식은 없습니다. 이미지가 바뀌면 이미 있는 두 승인을 다시 받습니다. 노드 전환이 진행되는 동안에는 바꾸지 않습니다.

1. 내려받은 묶음을 기록과 대조합니다. 앞 검사가 실패하면 바로 멈추도록 별도 `bash -euo pipefail -c`로 실행합니다.

   ```bash
   bash -euo pipefail -c '
     expected_sha="${1:?최종 SHA 미지정}"
     test -f evidence.json
     test ! -L evidence.json
     test -f workload-image.tar
     test ! -L workload-image.tar
     test "$(jq -er .revision evidence.json)" = "$expected_sha"
     printf "%s  %s\n" "$(jq -er .archive evidence.json)" "workload-image.tar" | sha256sum -c -
   ' _ '<최종 SHA>'
   ```

2. 대상 노드마다 대조를 다시 통과한 뒤 읽어 들이고 ID와 레이블·규격을 확인합니다. `docker load` 뒤 적재한 ID가 `evidence.json`의 `imageId` 또는 `manifest`와 모두 다르면 비0으로 멈춥니다.

   ```bash
   bash -euo pipefail -c '
     expected_sha="${1:?최종 SHA 미지정}"
     test -f evidence.json
     test ! -L evidence.json
     test -f workload-image.tar
     test ! -L workload-image.tar
     test "$(jq -er .revision evidence.json)" = "$expected_sha"
     printf "%s  %s\n" "$(jq -er .archive evidence.json)" "workload-image.tar" | sha256sum -c -
     tag="$(jq -er .tag evidence.json)"
     image_id="$(jq -er .imageId evidence.json)"
     manifest="$(jq -er .manifest evidence.json)"
     docker load -i workload-image.tar
     loaded="$(docker image inspect "$tag" --format "{{.Id}}")"
     if test "$loaded" != "$image_id" && test "$loaded" != "$manifest"; then
       echo "적재한 이미지 ID가 evidence.json의 imageId·manifest와 다릅니다. 진행하지 않습니다." >&2
       exit 1
     fi
     docker image inspect "$tag" --format "{{.Id}} {{json .Config.Labels}} {{json .Config.Entrypoint}} {{json .Config.User}} {{json .Config.Volumes}}"
   ' _ '<최종 SHA>'
   ```

   ID는 `evidence.json`의 `imageId` 또는 `manifest`와 같아야 합니다. 어느 쪽인지는 Docker의 저장 방식에 따라
   정해집니다. 모든 노드가 같은 값을 보여야 하며, 다르면 진행하지 않습니다.

3. 확인한 ID를 노드의 서명된 배치 `cpuArgs.image`에 넣고 배치 승인을 받습니다. `executable`은 `/usr/local/bin/python3`입니다.
   `profile`은 다음 단계에서 쓸 프로필의 `version`과 같아야 합니다.
4. 같은 ID를 `deploy/release/training-profile.example.json` 형식의 프로필 `images`에 넣습니다. 승인할 해시는 이 프로필
   하나가 아니라 서버 설정의 기본 프로필과 목적지별 프로필 전체로 계산합니다. 목적지의 순서도 해시에 들어가므로
   바꾸지 않습니다. `API_JSON`은 새 서버 설정 파일의 경로입니다.

   ```sh
   jq -ce '{default: .workspace.profile, destinations: ((.workspace | if has("destinations") then .destinations else [] end) | map(.profile))}' "$API_JSON" \
     | python3 -B tools/node_workspace_profile_digest.py
   ```

   나온 값을 `baseline.sha256`으로 승인합니다. worker 설정의 `renewal.profileVersions`에도 같은 `version`이 있어야 합니다.
5. 진행 중인 작업이 없을 때 노드와 서버에 반영하고, 보통 작업 하나를 끝까지 실행해 확인합니다.

저장점과 재개의 조건은 `docs/live-workspace-checkpoints.md`에 있습니다.
