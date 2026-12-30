"""Catches the helper when it quotes a rule it never looked up."""
import re


def bad_citations(reply: str, allowed: set[str]) -> list[str]:
    """Return every policy section the reply mentions that is not in `allowed`."""
    mentioned = re.findall(r"\b[A-Z]{2}-\d\b", reply)  # finds RP-2, but not ORD-1001
    return [section for section in mentioned if section not in allowed]
