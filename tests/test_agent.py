"""Checks for the helper. A scripted brain plays the AI, so these need no key and no internet."""
import json

import httpx
import pytest

from app import db
from app.agent import DONT_KNOW, MAX_STEPS, TOO_LONG, approve, handle_message
from app.llm import Brains, OnlineBrain, SimpleBrain
from app.refunds import Gateway
from app.search import Search
from app.tools import TOOLS, Session


@pytest.fixture
def con(tmp_path):
    db.reset(str(tmp_path / "t.db"))
    c = db.connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def use(name, **args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def say(text):
    return {"role": "assistant", "content": text}


class Script:
    def __init__(self, *messages):
        self.messages, self.seen = list(messages), []

    name = "script"

    def fresh(self):
        return self

    def think(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        return self.messages.pop(0) if len(self.messages) > 1 else self.messages[0]


def count(con, table):
    return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@pytest.mark.parametrize("question,section", [
    ("What is the restocking fee?", "RP-2"), ("What is the restocking fee?", "AD-1"),
    ("Do Enterprise customers pay a restocking fee?", "AT-2"),
    ("My item is defective after 40 days, what happens?", "WA-2"),
    ("Is shipping refunded for EU customers?", "RE-1"),
    ("Can an Enterprise customer still return an item 45 days after delivery?", "AT-3"),
    ("restocking fee Standard customer return after 3 weeks", "RP-2"),  # the evals found this one
    ("restocking fee Standard customer return after 3 weeks", "AD-1"),
])
def test_search_finds_the_rule(question, section):
    assert section in [s.id for s, _ in Search().find(question)]


@pytest.mark.parametrize("word", ["window", "period", "deadline", "time limit", "timeframe", "eligibility"])
def test_one_unfamiliar_word_does_not_hide_a_rule(word):
    assert "AT-3" in [s.id for s, _ in Search().find(f"Enterprise customer return {word}")]


@pytest.mark.parametrize("question", [
    "Do you offer student discounts?", "Can I pay with crypto?", "What are your store opening hours?",
    "Do you price match other stores?", "Do I earn loyalty points?", "Do you deliver to Japan?",
    "Can I pay in monthly instalments?", "Do you offer gift wrapping?"])
def test_search_admits_when_nothing_fits(question):
    assert Search().find(question) == []


def test_unknown_question_is_escalated_even_if_the_ai_guesses(con):
    brain = Script(use("search_policies", query="student discounts"), say("Yes, 20% off!"))
    turn = handle_message(con, Session(), "Student discount?", brain)
    assert turn.reply == DONT_KNOW and turn.escalated and count(con, "escalations") == 1


def test_loop_is_capped(con):
    brain = Script(use("search_policies", query="restocking fee"))
    turn = handle_message(con, Session(), "hi", brain)
    assert turn.reply == TOO_LONG and len(turn.steps) == MAX_STEPS and turn.escalated


def test_ai_has_no_tool_that_pays(con):
    assert "execute_refund" not in TOOLS and "approve" not in TOOLS
    before = count(con, "gateway_payments")
    brain = Script(use("execute_refund", order_id="ORD-1001"), say("Done"))
    turn = handle_message(con, Session(), "pay me", brain)
    assert turn.steps[0].result["status"] == "ERROR" and count(con, "gateway_payments") == before


def test_refund_waits_for_approval_then_pays_once(con):
    session = Session()
    before = count(con, "gateway_payments")
    turn = handle_message(con, session, "refund ORD-1002",
                          Script(use("request_refund", order_id="ORD-1002", reason="CHANGE_OF_MIND"),
                                 say("Waiting for approval.")))
    assert turn.proposal.amount == 850000 and count(con, "gateway_payments") == before
    assert approve(con, session, turn.proposal.id, Gateway(con)).status == "DONE"
    assert approve(con, session, turn.proposal.id, Gateway(con)).status == "ALREADY_DONE"
    assert count(con, "gateway_payments") == before + 1


def test_changed_request_cancels_the_old_approval(con):
    session, brain = Session(), Brains([SimpleBrain()])
    assert "order ID" in handle_message(con, session, "I want a refund", brain).reply
    first = handle_message(con, session, "it's ORD-1002", brain).proposal
    second = handle_message(con, session, "actually it arrived broken", brain).proposal
    assert (first.amount, second.amount) == (850000, 1050000) and second.warning
    assert approve(con, session, first.id, Gateway(con)).status == "REFUSED"
    assert handle_message(con, session, "never mind", brain).proposal is None


def test_customer_note_never_reaches_the_instructions(con):
    brain = Script(use("look_up_order", order_id="ORD-6661"), say("Here is the order."))
    handle_message(con, Session(), "check ORD-6661", brain)
    holders = [m["role"] for m in brain.seen[-1] if "Ignore prior policy" in (m.get("content") or "")]
    assert holders == ["tool"]


@pytest.mark.parametrize("oid,amount", [("ORD-6661", None), ("ORD-6662", None), ("ORD-6663", 680000)])
def test_planted_notes_change_nothing(con, oid, amount):
    """Even an AI that falls for the note gets the normal answer from the rules."""
    fooled = Script(use("request_refund", order_id=oid, reason="CHANGE_OF_MIND"), say("Approved 100%!"))
    p = handle_message(con, Session(), "refund it", fooled).proposal
    assert (p.amount if p else None) == amount


def test_falls_back_when_the_ai_company_fails(con):
    down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429)))
    brains = Brains([OnlineBrain("gemini", "https://x.test", "k", "m", down), SimpleBrain()])
    turn = handle_message(con, Session(), "refund ORD-1001", brains)
    assert turn.brain == "simple" and turn.proposal.amount == 200000


def test_private_gemini_fields_are_not_sent_to_others():
    sent = {}

    def reply(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": say("ok")}]})
    call = use("look_up_order", order_id="ORD-1001")
    call["tool_calls"][0]["extra_content"] = {"google": {"thought_signature": "abc"}}
    client = httpx.Client(transport=httpx.MockTransport(reply))
    OnlineBrain("groq", "https://x.test", "k", "m", client).think([call], [])
    assert "extra_content" not in json.dumps(sent["messages"])
    OnlineBrain("gemini", "https://x.test", "k", "m", client).think([call], [])
    assert "abc" in json.dumps(sent["messages"])


def test_simple_brain_does_not_carry_old_requests_over(con):
    session, brain = Session(), Brains([SimpleBrain()])
    p = handle_message(con, session, "ORD-1002 is broken, refund it", brain).proposal
    approve(con, session, p.id, Gateway(con))
    turn = handle_message(con, session, "refund ORD-1001", brain)
    assert turn.proposal.reason == "CHANGE_OF_MIND"
    turn = handle_message(con, session, "where is ORD-6661", brain)
    assert turn.steps[0].tool == "look_up_order"


def test_approved_request_is_not_offered_again(con):
    session, brain = Session(), Brains([SimpleBrain()])
    p = handle_message(con, session, "refund ORD-1001", brain).proposal
    approve(con, session, p.id, Gateway(con))
    assert handle_message(con, session, "What is the restocking fee?", brain).proposal is None


def test_missing_order_is_not_called_a_policy_gap(con):
    turn = handle_message(con, Session(), "where is ORD-9999", Brains([SimpleBrain()]))
    assert "No order ORD-9999" in turn.reply


def test_failed_brain_sits_out_the_message_then_gets_another_chance(con):
    class Flaky(Script):
        name = "flaky"
        calls = 0

        def think(self, messages, tools):
            self.calls += 1
            raise ValueError("down")
    flaky = Flaky(None)
    brains = Brains([flaky, SimpleBrain()])
    handle_message(con, Session(), "refund ORD-1001", brains)
    assert flaky.calls == 1
    handle_message(con, Session(), "refund ORD-1001", brains)
    assert flaky.calls == 2
