# Core에서 건너뛴 시험 97건

실행 52833885783(커밋 `710fb5c0`, 통과 11283건, 실패 0건)의 네 묶음이 건너뛴 시험을 이유별로 나눈
것에, 그 뒤 추가된 운영자 화면 시험 1건과 작업공간 화면 시험 1건을 더했습니다. 건너뛴 시험은 통과가 아닙니다. 같은 이름의 시험이 다른 필수 작업에서 통과해야만 확인한 것으로
봅니다. `tools/collect_release_verdict.py`가 최종 SHA마다 이름으로 대조하고, 어디서도 통과하지 않은
시험이 하나라도 있으면 첫 줄을 실패로 판정합니다.

앞서 76건으로 적었던 목록에서 24건이 늘고 3건이 줄었습니다. 늘어난 것은 모두 화면 시험이며
`product-browser.yml`의 필수 작업에서 돕니다. 줄어든 3건은 아래 "없앤 것"에 적었습니다.

## 다른 필수 작업에서 도는 것 93건

| 건수 | 시험 파일 | 건너뛴 이유 | 도는 작업 | 통과를 확인한 실행 |
|---:|---|---|---|---|
| 24 | `test_launcher_failure_boundaries.py` | Windows의 PowerShell과 csc.exe 필요 | `windows-launcher.yml` | 이름으로, 6647dac7 |
| 10 | `test_storage_windows_launcher.py` | 실제 Windows 실행기 필요 | `windows-launcher.yml` | 이름으로, 6647dac7 |
| 12 | `test_intranet_pki_crl.py` | Windows Schannel과 파일 공유 규칙 필요 | `windows-crl.yml` | 이름으로, 6647dac7 |
| 13 | `test_live_renewal.py` 9, `test_live_renewal_load.py` 4 | 버려도 되는 Linux 전용 | `long-run-node.yml` | 이름으로, 6647dac7 |
| 1 | `test_placement_benchmark.py` | 부하 도구로만 실행 | `s05-legacy-staircase.yml` | 이름으로, 6647dac7 |
| 1 | `test_portal_login_journey_harness.py` | Linux 인증서 도구와 브라우저 필요 | `portal-login-harness.yml` | 이름으로, 889a4187 (52830879394) |
| 4 | `test_admin_containment_browser.py` | 브라우저 전용 | `product-browser.yml`의 operator-console-browser | 3건은 이름으로, 889a4187 (52830879427). 네 번째(운영자 권한 부여)는 그 뒤에 추가돼 아직 없음 |
| 3 | `test_long_run_browser.py` | 브라우저 전용 | `product-browser.yml`의 long-run-browser | 이름으로, 889a4187 |
| 7 | `test_ui_gaps_browser.py` | 브라우저 전용 | `product-browser.yml`의 production-bundle-browser | 이름으로, 889a4187 |
| 7 | `test_start_browser.py` | 브라우저 전용 | `product-browser.yml`의 start-button-browser | 이름으로, 889a4187 |
| 2 | `test_live_workspace_browser.py` | 브라우저 전용 | `product-browser.yml`의 workspace-resume-browser | 1건은 이름으로, 889a4187. 두 번째(성공한 실행의 편집과 배포)는 그 뒤에 추가돼 아직 없음 |
| 4 | `test_user_files_browser.py` | 브라우저와 버려도 되는 저장소 필요 | `product-browser.yml`의 user-files-browser | 3건은 이름으로, 889a4187. 네 번째는 그 뒤에 추가돼 아직 없음 |
| 3 | `test_mlflow_live_conformance.py` | MLflow 서버 필요 | `backend.yml`의 mlflow-live | 아직 없음 |
| 1 | `test_placement_lock_wait_diagnostic.py` | 진단 도구로만 실행 | `s05-legacy-staircase.yml`의 lock-wait-diagnostic | 아직 없음 |
| 1 | `test_s11_storage_failure_hosted.py` | 저장소 장애 전용 | `s11-storage-failure-hosted.yml` | 아직 없음 |

"아직 없음"은 작업이 정해져 있지만 시험의 이름이 통과로 적힌 기록이 아직 없다는 뜻입니다. MLflow와 S11
작업은 성공했으나 이름을 남기지 않아 남기도록 고쳤습니다. 어느 것이든 최종 SHA에서 이름이 나오지 않으면
실패입니다.

## 어디서도 돌지 않는 것 4건

| 건수 | 시험 | 이유 | 판정에서의 처리 |
|---:|---|---|---|
| 4 | `test_cli_adapters.py::test_the_tool_definitions_match_what_the_tools_actually_offer` | claude, codex, gemini, antigravity 명령이 GitHub 실행기에 없음 | 제한으로 적은 예외. 통과로 세지 않음 |

## 없앤 것 3건

| 시험 | 이유 | 대신하는 확인 |
|---|---|---|
| `test_admin_containment_browser.py::test_server_without_quarantine_refuses_and_nothing_changes` | 격리 기능이 없는 서버에서만 돌았고 최종본 서버에는 그 기능이 있음 | 거절 뒤 바뀐 것이 없는지는 같은 파일의 `test_people_quarantine_a_node_and_release_it` |
| `test_configured_git_publication.py::test_approved_publication` | 외부 저장소에 실제로 쓰는 시험이라 전용 브랜치의 작업에서만 돌았음 | 없음. 이 판정은 외부 Git 게시를 확인하지 않음 |
| `test_browser_smoke_integration.py` | 모의 서버 전용 | `docs/browser-smoke-replacement.md` |
