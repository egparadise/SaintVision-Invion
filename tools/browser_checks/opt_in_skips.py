"""The dedicated browser jobs, and only those jobs, own these opt-in cases."""
from collections import Counter


REASON = "Explicit browser test opt-in required"
COMMON = (
    "test_approval_expiry_browser::test_approval_expiry_warning_starts_at_60_seconds",
    "test_fabric_screen_proof::test_fabric_and_run_record_screen",
    "test_model_evaluation_browser::test_suite_creation_and_missing_conditions_before_the_buttons",
    "test_screen_actions::test_cancel_overlap_and_capacity",
    "test_supplement_screen::test_supplement_screen",
    "test_ui_gaps_browser::test_prod_bundle_hides_simulation_tabs_and_routes",
    "test_ui_gaps_browser::test_idempotent_project_create_after_lost_response",
    "test_ui_gaps_browser::test_workspace_create_and_503_without_storage",
    "test_ui_gaps_browser::test_workspace_ready_recovery_with_configured_storage",
    "test_ui_gaps_browser::test_unauthorized_user_sees_auth_project_scope_korean_and_disabled_model_deploy",
    "test_ui_gaps_browser::test_three_account_model_deployment_approval_and_idempotent_record_in_postgres",
    "test_ui_gaps_browser::test_expired_and_denied_model_deployment_approvals_show_korean_reasons",
)
CORE_ONLY = (
    "test_model_run_browser::test_two_people_approve_a_model_run_and_again_its_repeat_after_a_failure",
    "test_model_run_browser::test_each_refusal_of_the_real_server_is_told_apart",
    "test_model_run_browser::test_a_server_without_a_model_folder_offers_no_button[not_configured]",
    "test_model_run_browser::test_a_person_who_may_only_view_is_told_about_permission_and_not_the_connection",
    "test_storage_sample_browser::test_the_button_shows_a_match_and_then_a_changed_file",
    "test_storage_sample_browser::test_a_file_over_1_mib_refuses_the_whole_check",
    "test_storage_sample_browser::test_a_lost_answer_is_continued_with_the_same_request",
    "test_storage_sample_browser::test_only_the_person_who_registered_the_folder_can_ask",
    "test_storage_sample_browser::test_a_missing_setting_is_explained_and_records_nothing[server_not_set]",
    "test_storage_sample_browser::test_a_missing_setting_is_explained_and_records_nothing[node_not_set]",
    "test_run_detail_browser::test_the_log_tab_tells_printed_silent_absent_and_failed_apart",
    "test_run_detail_browser::test_the_attempt_tab_matches_the_records_of_a_resumed_run[empty_resources]",
    "test_run_detail_browser::test_every_sealed_run_with_result_files_offers_the_check",
    "test_run_detail_browser::test_a_sealed_run_without_a_result_file_says_so",
    "test_run_detail_browser::test_a_stored_file_changed_after_sealing_is_not_shown_as_a_match",
    "test_run_detail_browser::test_a_stored_file_gone_after_sealing_is_not_shown_as_a_match",
    "test_run_detail_browser::test_a_checksum_changed_in_the_records_is_shown_as_a_mismatch",
    "test_business_resume_browser::test_a_stopped_business_run_continues_from_its_last_savepoint[empty_resources]",
    "test_business_resume_browser::test_only_the_holder_releases_a_lock_and_only_after_the_resume_has_ended[empty_resources]",
    "test_business_resume_browser::test_another_member_ends_a_run_whose_holder_left_an_edit_lock[empty_resources]",
    "test_business_resume_browser::test_a_failed_business_run_claims_no_unmeasured_reason",
    "test_studio_self_resume::test_studio_self_resume[False]",
    "test_studio_self_resume::test_studio_self_resume[True]",
    "test_next_core_resume_journey::test_final_ui_full_journey_official_cli",
    "test_next_core_resume_journey::test_fresh_install_full_journey",
    "test_next_core_resume_journey::test_unlabeled_image_refuses_checkpoint_run_on_screen",
    "test_card25_journeys::test_node_cut_during_long_run[short]",
    "test_card25_journeys::test_node_cut_during_long_run[expired]",
    "test_card25_journeys::test_node_cut_during_long_run[no-checkpoint]",
    "test_card25_journeys::test_model_conditions_are_missing",
    "test_card25_journeys::test_evaluation_gate",
    "test_card25_journeys::test_approvals_are_rejected_outdated_and_expire",
    "test_card25_local_model::test_local_model_runs_and_is_repeated[default]",
    "test_card25_local_model::test_local_model_runs_and_is_repeated[chosen]",
    "test_card25_records::test_row29_logs",
    "test_card25_records::test_row32_sealed_files",
    "test_card25_records::test_row52_folder_samples",
    "test_card25_real_login::test_real_login_journey",
    "test_zoom_reflow::test_zoom_400",
    "test_zoom_reflow::test_width_390",
    "test_zoom_reflow::test_every_portal_page",
    "test_editor_file_keys::test_second_file_by_keyboard",
    "test_expiry_warning::test_expiry_in_studio",
    "test_expiry_warning::test_expiry_in_editor",
    "test_expiry_warning::test_warning_covers_nothing",
    "test_expiry_warning::test_save_conflict",
    "test_reopened_checkout::test_reopened_checkout",
    "test_start_browser::test_the_button_two_approvals_a_real_node_and_the_result",
    "test_start_browser::test_the_screen_offers_only_sizes_the_server_allows",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[runs-same_page]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[runs-after_a_reload]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[start/prepare-same_page]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[start/prepare-after_a_reload]",
    "test_start_browser::test_terminal_connects_to_the_approved_command[renewable]",
)


def require_browser_skips(root, suite):
    _require(root, suite, REASON, {"backend": COMMON, "core": COMMON + CORE_ONLY}[suite])
    _require(root, suite, "Explicit browser acceptance lane required",
             {"backend": (), "core": ACCEPTANCE + ADMIN}[suite])


def _require(root, suite, reason, names):
    expected = Counter("tests.integration." + name for name in names)
    actual = Counter(
        f"{case.get('classname')}::{case.get('name')}"
        for case in root.iter("testcase")
        if any((skip.get("message") or "").strip() == reason for skip in case.findall("skipped"))
    )
    if actual != expected:
        raise SystemExit(f"{suite} browser skip drift: missing={expected-actual}, unexpected={actual-expected}")


ACCEPTANCE = (
    "test_long_run_browser::test_actual_browser_long_run_status_gate_timeout_and_reconnect",
    "test_long_run_browser::test_actual_browser_distinguishes_kill_switch_from_user_cancellation",
    "test_long_run_browser::test_actual_browser_tells_a_cancelled_record_from_the_confirmed_stop",
    "test_long_run_browser::test_actual_browser_keeps_started_work_running_through_a_drain",
    "test_long_run_browser::test_actual_browser_shows_the_unknown_outcome_of_a_revoked_node[cancelled]",
    "test_long_run_browser::test_actual_browser_shows_the_unknown_outcome_of_a_revoked_node[failed]",
    "test_long_run_browser::test_actual_browser_shows_the_unknown_outcome_of_a_revoked_node[unrenewed]",
)
ADMIN = (
    "test_admin_containment_browser::test_people_request_approve_and_execute_every_control",
    "test_admin_containment_browser::test_rejected_or_outdated_approval_cannot_be_used",
    "test_admin_containment_browser::test_people_quarantine_a_node_and_release_it",
    "test_admin_containment_browser::test_installer_authority_in_portal",
)
