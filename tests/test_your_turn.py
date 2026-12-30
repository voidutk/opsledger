"""These fail until you finish app/citations.py. Run: python -m pytest tests/test_your_turn.py"""
from app.citations import bad_citations


def test_a_real_citation_is_fine():
    assert bad_citations("The fee is 15% [Refund Policy RP-2].", {"RP-2"}) == []


def test_an_invented_citation_is_caught():
    assert bad_citations("The fee is 15% [RP-2] [XX-9].", {"RP-2"}) == ["XX-9"]


def test_a_real_rule_that_was_never_looked_up_is_caught():
    assert bad_citations("You get free returns [AT-2].", {"RP-2"}) == ["AT-2"]


def test_order_numbers_are_not_citations():
    assert bad_citations("ORD-1001 is refundable [RP-1] [ZZ-1].", {"RP-1"}) == ["ZZ-1"]
