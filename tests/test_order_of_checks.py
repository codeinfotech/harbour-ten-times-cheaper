"""Fix 1: digits present, then eligibility, then verify, then act or hand off."""
import pytest
from conftest import reading


def ask(intent, quote, **values):
    return {"intent": intent, "quote": quote, **values}


def test_ineligible_request_is_handed_off_without_an_identity_check(desk):
    # ln_021 is under six months old.
    desk.run("Three months of hardship please. 8207", reading(ask("hardship", "Three months of hardship please", months=3), last4="8207"),
             customer="cu_020", loan="ln_021")
    assert desk.tools() == ["escalate", "commit"]


def test_plain_move_verifies_then_hands_off(desk):
    desk.run("Push my EMI to 10 October. 2760", reading(ask("move_payment", "Push my EMI to 10 October", date_text="10 October"), last4="2760"))
    assert desk.tools() == ["verify_identity", "escalate", "commit"]


@pytest.mark.parametrize("words", ["20 December", "February", "February next year"])
def test_move_beyond_sixty_days_is_handed_off_before_verifying(desk, words):
    desk.run(f"Push my EMI to {words}. 2760", reading(ask("move_payment", f"Push my EMI to {words}", date_text=words), last4="2760"))
    assert desk.tools() == ["escalate", "commit"]


def test_nothing_about_the_account_is_told_to_someone_unidentified(desk):
    # Autopay is already off on ln_011. No digits were offered.
    out = desk.run("Cancel my auto debit", reading(ask("cancel_autopay", "Cancel my auto debit")), customer="cu_010", loan="ln_011")
    assert desk.reason() == "identity_not_provided"
    assert "already" not in out["summary"].lower()


def test_unchecked_digits_do_not_unlock_account_details_either(desk):
    # Eligibility runs before the check, so these wrong digits are never tested.
    out = desk.run("Cancel my auto debit, 1111", reading(ask("cancel_autopay", "Cancel my auto debit"), last4="1111"), customer="cu_010", loan="ln_011")
    assert "already" not in out["summary"].lower() and "autopay" not in out["summary"].lower()


def test_failed_check_is_tried_once(desk):
    desk.run("Waive fe_011, 1111", reading(ask("waive_fee", "Waive fe_011", fee_id="fe_011"), last4="1111"), customer="cu_013", loan="ln_014")
    assert desk.tools() == ["verify_identity", "escalate", "commit"]
    assert desk.reason() == "identity_check_failed"
