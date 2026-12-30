"""Checks that made-up rule quotes are caught."""
from app.citations import bad_citations


def test_a_real_citation_is_fine():
    assert bad_citations("The fee is 15% [Refund Policy RP-2].", {"RP-2"}) == []


def test_an_invented_citation_is_caught():
    assert bad_citations("The fee is 15% [RP-2] [XX-9].", {"RP-2"}) == ["XX-9"]


def test_a_real_rule_that_was_never_looked_up_is_caught():
    assert bad_citations("You get free returns [AT-2].", {"RP-2"}) == ["AT-2"]


def test_order_numbers_are_not_citations():
    assert bad_citations("ORD-1001 is refundable [RP-1] [ZZ-1].", {"RP-1"}) == ["ZZ-1"]


def test_helper_with_a_made_up_quote_is_stopped(tmp_path):
    from app import db
    from app.agent import BAD_QUOTE, handle_message
    from app.tools import Session

    class Liar:
        name = "liar"

        def fresh(self):
            return self

        def think(self, messages, tools):
            return {"role": "assistant", "content": "You get 100% back [Refund Policy RP-9]."}

    db.reset(str(tmp_path / "c.db"))
    con = db.connect(str(tmp_path / "c.db"))
    turn = handle_message(con, Session(), "how much do I get?", Liar())
    con.close()
    assert turn.reply == BAD_QUOTE and turn.escalated


def test_oddly_shaped_made_up_citation_is_caught():
    assert bad_citations("I don't know [Escalate E-1].", {"RP-2"}) == ["E-1"]  # a real Gemini reply
