"""Catches the helper when it quotes a rule it never looked up."""
import re


def bad_citations(reply: str, allowed: set[str]) -> list[str]:
    """Return every policy section the reply mentions that is not in `allowed`."""
    # Finds RP-2 and made-up ones like E-1, but skips order numbers like ORD-1001.
    mentioned = re.findall(r"\b(?!ORD-)[A-Z]{1,3}-\d+\b", reply)
    return [section for section in mentioned if section not in allowed]
