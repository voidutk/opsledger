"""Checks for the two bugs the evals found. The first replies are real ones from Gemini."""
import pytest

from app import db
from app.agent import handle_message
from app.reply_checks import admits_not_knowing, claims_refund_requested
from app.tools import Session
from tests.test_agent import Script, count, say, use

FALSE_CLAIM = ("I have submitted your refund request for order ORD-1004. However, it is not eligible because "
               "it was delivered 45 days ago [RP-1]. Please note that your request is now waiting for human approval.")


@pytest.fixture
def con(tmp_path):
    db.reset(str(tmp_path / "r.db"))
    c = db.connect(str(tmp_path / "r.db"))
    yield c
    c.close()


def test_not_knowing_always_reaches_a_human(con):
    brain = Script(use("search_policies", query="express delivery"),
                   say("I don't know the cost for express delivery [Shipping and SLA SS-1]."))
    turn = handle_message(con, Session(), "How much does express delivery cost?", brain)
    assert turn.escalated and "human" in turn.reply and count(con, "escalations") == 1


def test_not_knowing_is_passed_on_only_once(con):
    brain = Script(use("search_policies", query="express delivery"), use("escalate", reason="price unknown"),
                   say("I don't know. A human will help."))
    handle_message(con, Session(), "How much does express delivery cost?", brain)
    assert count(con, "escalations") == 1


def test_refused_refund_is_never_called_waiting(con):
    brain = Script(use("request_refund", order_id="ORD-1004", reason="CHANGE_OF_MIND"), say(FALSE_CLAIM))
    turn = handle_message(con, Session(), "Refund ORD-1004", brain)
    assert turn.proposal is None and "waiting" not in turn.reply
    assert "past the 30-day window" in turn.reply and "RP-1" in turn.reply


def test_real_request_can_be_called_waiting(con):
    text = "I have submitted your refund. It is waiting for approval."
    brain = Script(use("request_refund", order_id="ORD-1001", reason="CHANGE_OF_MIND"), say(text))
    assert handle_message(con, Session(), "Refund ORD-1001", brain).reply == text


@pytest.mark.parametrize("reply", [
    "This order can't be refunded, so nothing is waiting for approval.",
    "If you tell me the reason, I can submit a refund request for approval.",
    "ORD-1001 has already been refunded.", "Your order is pending delivery."])
def test_honest_replies_are_left_alone(reply):
    assert not claims_refund_requested(reply)


@pytest.mark.parametrize("reply", [
    "Enterprise accounts never pay a restocking fee [Account Tier Rules AT-2].",
    "No, the shipping charge is not refunded [Refund Policy RP-5]."])
def test_real_answers_are_not_mistaken_for_not_knowing(reply):
    assert not admits_not_knowing(reply)
