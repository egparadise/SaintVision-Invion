# 모의 서버 화면 점검을 대신하는 시험

`tests/integration/test_browser_smoke_integration.py`는 `tools/run_browser_smoke.mjs`를 모의 서버에
돌리는 시험이었고, 어느 자동 작업에서도 돌지 않았습니다. 모의 서버의 고정된 값은 제품의 동작을
증명하지 못하므로 이 시험을 없앴습니다. 아래 표는 그 스크립트의 묶음마다 실제 제품 코드로 같은 것을
확인하는 시험입니다. 스크립트와 그 경계 시험(`tests/test_browser_smoke_boundary.py`)은 남아 있습니다.

대신하는 시험이 없던 세 항목은 먼저 실제 서버나 실제 화면 이미지의 시험으로 옮겼고, 표에 **옮김**으로
적었습니다.

| 묶음 | 확인하던 것 | 지금 확인하는 시험 |
|---|---|---|
| 1 화면 틀 | 첫 화면, 설치 정보, 서비스 워커 | `test_web_container.py::test_studio_callback_and_mounted_auth_config_have_security_headers`, **옮김** `test_web_container.py::test_install_manifest_and_service_worker_are_served_as_files`. 오프라인 내용은 `csp-static-validators-and-sw.test.ts` |
| 2 상태 | 준비 상태, 추적 헤더 | `test_configured_server.py::test_configured_http_authentication_and_database_grants`, `test_configured_server.py::test_configured_http_stale_epoch_is_live_but_not_ready`, `test_web_container.py::test_real_proxy_preserves_authorization_errors_and_readiness`, `test_api.py::test_traceparent_is_honoured_and_echoed`, `test_trace_parent_header.py::test_trace_id_is_still_echoed_with_a_new_parent_for_every_response` |
| 3 로그인 | 토큰이 없거나 가짜일 때 거부, 로그인과 신원 | `test_configured_server.py::test_configured_http_authentication_and_database_grants`, `test_server_container.py::test_candidate_nonroot_configuration_and_workspace`, `test_studio_browser.py::test_full_studio_login_project_approval_and_logout` |
| 4 노드 | 목록, 하트비트, 없는 노드의 404 | `test_node_list_heartbeat_authenticated.py::test_paired_heartbeat_after_provisioning_is_authenticated`, `test_node_auth.py::test_a_beat_for_an_unknown_node_is_not_found`, `test_node_control.py::test_real_mtls_probe_restores_offline_node_and_rejects_replay` |
| 5 자원 묶음 | 용량, 후보, 배치 미리보기 | `test_pools.py::test_capacity_reports_the_sum_and_the_single_node_ceiling`, `test_pools.py::test_ranking_puts_the_idlest_node_first`, `test_business_journeys.py::test_integrated_discovery_lifecycle`, **옮김** `test_business_journeys.py::test_integrated_plan_and_seal` |
| 6 실행 | 생성, 목록, 취소, 같은 요청의 재전송 | `test_control_api.py::test_public_create_cancel_and_replay_are_durable`, `test_node_control.py::test_authenticated_browser_cancel_then_mtls_stop_returns_resources` |
| 7 두 사람 승인 | 확인값, 재사용, 스스로 승인 | `test_control_api.py::test_authenticated_approval_votes_require_two_distinct_people`, `test_approvals.py::test_challenge_is_actor_bound_rotating_and_digest_bound`, `test_approvals.py::test_same_decision_race_is_exactly_once_and_survives_store_restart`, `test_approval_browser.py::test_actual_browser_quorum_snapshot_and_no_duplicate_vote` |
| 8 이벤트 흐름 | 형식, 저장 금지, 바로 전달 | **옮김** `test_control_api.py::test_event_stream_closes_on_token_expiry_and_can_reconnect`, `test_web_container.py::test_canonical_run_events_are_not_buffered` |
| 9 터미널 | 표의 만료와 한 번 사용, 가짜 표 거부 | `test_workspace_terminal.py::test_actual_terminal_websocket_uses_single_use_ticket`, `test_workspace_terminal.py::test_terminal_ticket_scope_expiry_and_current_grant`, `test_workspace_terminal.py::test_actual_terminal_input_replay_reconnect_and_cancel`, `test_terminal_ticket_contract.py::test_terminal_ticket_rejects_invalid_security_boundary_fields` |
| 10 나눈 실행 | 상위 실행, 물리 정지, 자원 회수, 증거 | `test_shard_parent.py::test_actual_shard_outputs_complete_parent_with_one_aggregate_evidence`, `test_shard_parent.py::test_parent_browser_cancel_is_atomic_and_reports_child_resources_pending`, `test_project_observation.py::test_shard_view_and_parent_cancel_use_actual_durable_admission` |
| 11 재개 | 준비, 승인, 시작, 세 번 상한, 나눈 실행의 단독 재개 거부 | `test_workspace_resume.py::test_fresh_approved_step_executes_real_git_and_commits_restorable_files`, `test_workspace_resume.py::test_workspace_resume_cannot_detach_a_child_from_its_shard_plan`, `test_workspace_resume.py::test_older_checkpoint_can_recover_failed_attempt_but_fourth_execution_is_denied`, `test_workspace_api.py::test_unapproved_enqueue_is_not_dispatched`, `test_workspace_api.py::test_public_resume_executes_and_replays_after_node_offline`, `test_shard_recovery.py::test_three_generation_bound_preserves_terminal_history` |
| 12 정지 영수증 | 종료 값 0과 검증 통과의 구분, 실패 때 자원 보류 | `test_results.py::test_unconfirmed_or_failed_application_never_succeeds`, `test_results.py::test_missing_output_or_receipt_never_succeeds`, `test_result_observation.py::test_physical_stop_is_distinct_from_result_recovery_and_logs_are_redacted`, `test_result_observation.py::test_failed_process_reports_actual_exit_without_success_evidence` |
| 13 작업 화면 | 프로젝트, 작업 공간, 실행, 결과, 내려받기, 승인 | `test_studio_browser.py::test_full_studio_login_project_approval_and_logout`, `test_account_production.py::test_account_project_and_kernel_use_same_identity_and_current_membership`, `test_workspace_response_contract.py::test_fastapi_workspace_routes_serialize_the_shared_fixture`, `test_result_observation.py::test_result_and_download_match_actual_node_output_and_current_grant`, `test_artifact_content_contract.py::test_artifact_content_route_returns_raw_bytes_bound_to_contract_headers`, `test_project_observation.py::test_approval_pages_detail_filter_and_no_private_payload` |
| 14 노드 비우기 | 새 배치 차단, 실행 중인 것 유지, 재개, 기록 | `test_containment.py::test_drain_blocks_reservations_and_cleans_unclaimed_without_fabricated_receipt`, `test_containment.py::test_drain_preserves_inflight_execution_and_resume_needs_fresh_probe`, `test_containment.py::test_concurrent_control_replay_has_one_version_and_immutable_audit`, `test_audit_events_isolation.py::test_append_only_holds_for_the_application_role` |
| 15 전체 자원 | 합계, 오래된 측정 제외, 그래픽 장치 구분 | `test_node_extensions.py::test_three_capacity_figures_ignore_future_and_revoked_measurements`, `test_node_extensions.py::test_actual_node_resource_snapshot_and_observer_loop`, `test_pools.py::test_a_gpu_shard_is_not_sent_to_the_node_with_the_most_free_ram`, `test_single_gpu_contract.py::test_single_gpu_requires_and_binds_one_fresh_measured_allocation` |

## 제품에 없어서 옮기지 않은 것

- 토큰을 내주는 제품 경로: 제품은 로그인 서버에 맡깁니다. PKCE(S256) 요구는 로그인 서버 설정 시험이,
  실제 왕복은 로그인 브라우저 시험이 확인합니다.
- 정지 영수증 목록과 관리자 감사 기록을 읽는 경로: 제품에 그런 경로가 없습니다. 감사 기록은 실행 계정이
  읽지 못해야 하며 `test_audit_events_isolation.py`가 그것을 확인합니다.
- 노드 5대, 코어 60개, 그래픽 장치 3개, 특정 식별자와 주소: 모의 서버에 적어 둔 값입니다.
- 스크립트가 스스로 `[UNVERIFIED]`로 적던 창 관리 네 항목: 처음부터 확인하지 않았고, 데스크톱 브라우저
  작업이 확인합니다.
