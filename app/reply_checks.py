"""Checks on what the helper says, for things that must be right every time."""
import re

# Splits a reply into sentences, so "nothing is waiting" is not mistaken for "it is waiting".
SENTENCE = re.compile(r"[^.!?\n]+")


def admits_not_knowing(reply: str) -> bool:
    """True for replies like "I don't know the cost" or "our policies don't mention that"."""
    return re.search(
        r"\b(don't|do not|couldn't|could not|can't|cannot) (know|find)\b"
        r"|\b(don't|do not|doesn't|does not) (cover|specify|mention|state|list)\b"
        r"|\b(don't|do not|doesn't|does not) (have|contain|include|provide) (any )?(\w+ )?(information|details)\b"
        r"|\bnot (covered|specified|mentioned|stated|listed)\b",
        reply.replace("’", "'"), re.I) is not None


def claims_refund_requested(reply: str) -> bool:
    """True for replies like "I have submitted your request" or "it is waiting for approval"."""
    for sentence in SENTENCE.findall(reply.replace("’", "'")):
        claim = re.search(r"\b(submitted|waiting|awaiting|pending)\b", sentence, re.I)
        about = re.search(r"\b(refund|request|approval|review)\b", sentence, re.I)
        denied = re.search(r"\b(no|not|nothing|never|isn't|hasn't|wasn't|if|once|cannot|can't)\b", sentence, re.I)
        if claim and about and not denied:
            return True
    return False
