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
    "test_business_resume_browser::test_a_stopped_business_run_continues_from_its_last_savepoint[empty_resources]",
    "test_business_resume_browser::test_only_the_holder_releases_a_lock_and_only_after_the_resume_has_ended[empty_resources]",
    "test_business_resume_browser::test_another_member_ends_a_run_whose_holder_left_an_edit_lock[empty_resources]",
    "test_business_resume_browser::test_a_failed_business_run_claims_no_unmeasured_reason",
    "test_next_core_resume_journey::test_final_ui_full_journey_official_cli",
    "test_next_core_resume_journey::test_unlabeled_image_refuses_checkpoint_run_on_screen",
    "test_start_browser::test_the_button_two_approvals_a_real_node_and_the_result",
    "test_start_browser::test_the_screen_offers_only_sizes_the_server_allows",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[runs-same_page]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[runs-after_a_reload]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[start/prepare-same_page]",
    "test_start_browser::test_a_lost_response_does_not_make_a_second_run[start/prepare-after_a_reload]",
    "test_start_browser::test_terminal_connects_to_the_approved_command[renewable]",
)


def require_browser_skips(root, suite):
    names = {"backend": COMMON, "core": COMMON + CORE_ONLY}[suite]
    expected = Counter("tests.integration." + name for name in names)
    actual = Counter(
        f"{case.get('classname')}::{case.get('name')}"
        for case in root.iter("testcase")
        if any((skip.get("message") or "").strip() == REASON for skip in case.findall("skipped"))
    )
    if actual != expected:
        raise SystemExit(f"{suite} browser skip drift: missing={expected-actual}, unexpected={actual-expected}")
