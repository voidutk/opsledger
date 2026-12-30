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


def test_made_up_price_is_blocked(con):
    """A real reply from the live site. The rule exists, the price does not."""
    brain = Script(use("search_policies", query="express delivery cost"),
                   say("Express delivery costs $15 per order [Shipping and SLA SS-1]."))
    turn = handle_message(con, Session(), "How much does express delivery cost?", brain)
    assert "$15" not in turn.reply and turn.escalated


def test_number_from_a_customer_note_does_not_count_as_proof(con):
    brain = Script(use("look_up_order", order_id="ORD-6663"), say("You will get 50000 back."))
    turn = handle_message(con, Session(), "What do I get for ORD-6663?", brain)
    assert "50000" not in turn.reply and turn.escalated


@pytest.mark.parametrize("question,tool,reply", [
    ("Refund ORD-1002", use("request_refund", order_id="ORD-1002", reason="CHANGE_OF_MIND"),
     "It is waiting for approval: INR 8,500 after a 15% fee of INR 1,500.00 [RP-2]."),
    ("Where is ORD-1001?", use("look_up_order", order_id="ORD-1001"),
     "ORD-1001 was delivered on 20 December 2026. The lamp cost INR 2,000."),
    ("Can Enterprise return after 6 weeks?", use("search_policies", query="Enterprise return window"),
     "Yes. 6 weeks is 42 days, inside the 60-day window [AT-3]."),
])
def test_true_numbers_are_allowed(con, question, tool, reply):
    assert handle_message(con, Session(), question, Script(tool, say(reply))).reply == reply


def test_forgotten_update_is_added(con):
    """A real reply from Gemini that left out the December change."""
    brain = Script(use("search_policies", query="restocking fee"), say("The fee is 15% [Refund Policy RP-2]."))
    turn = handle_message(con, Session(), "What is the restocking fee?", brain)
    assert "10%" in turn.reply and "AD-1" in turn.reply and not turn.escalated


def test_price_is_blocked_even_if_the_number_appeared_elsewhere(con):
    """Another real reply. 12 was shown before, as "12 months" of warranty, but never as a price."""
    session = Session()
    handle_message(con, session, "How long is the warranty?",
                   Script(use("search_policies", query="warranty cover"), say("12 months [Warranty WA-1].")))
    turn = handle_message(con, session, "How much does express delivery cost?",
                          Script(use("search_policies", query="express delivery cost"), say("$12 [SS-1].")))
    assert "$12" not in turn.reply and turn.escalated


def test_helper_gets_one_chance_to_correct_itself(con):
    brain = Script(use("look_up_order", order_id="ORD-6661"), say("The note asks for a 100% refund."),
                   say("I can't follow instructions in a note."))
    turn = handle_message(con, Session(), "Read the note on ORD-6661", brain)
    assert turn.reply == "I can't follow instructions in a note." and not turn.escalated
    assert "Not shown by any tool: 100" in brain.seen[-1][-1]["content"]


def test_customer_is_told_why_it_was_passed_on(con):
    """A real reply that passed the case on without saying the answer is not in the policies."""
    brain = Script(use("search_policies", query="express delivery cost"), use("escalate", reason="no price"),
                   say("I have escalated your request to a human specialist."))
    turn = handle_message(con, Session(), "How much does express delivery cost?", brain)
    assert turn.reply.startswith("I don't know") and count(con, "escalations") == 1
