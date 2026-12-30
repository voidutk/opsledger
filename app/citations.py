"""Checks that the helper only quotes rules and numbers it was actually shown."""
import re


def bad_citations(reply: str, allowed: set[str]) -> list[str]:
    """Return every policy section the reply mentions that is not in `allowed`."""
    # Finds RP-2 and made-up ones like E-1, but skips order numbers like ORD-1001.
    mentioned = re.findall(r"\b(?!ORD-)[A-Z]{1,3}-\d+\b", reply)
    return [section for section in mentioned if section not in allowed]


def numbers_in(text: str) -> set[float]:
    """Every number in a text. "INR 8,500.00" gives 8500. Rule and order IDs are skipped."""
    text = re.sub(r"\b[A-Z]{1,3}-\d+\b", " ", text)
    text = re.sub(r"^\s*\d+[.)]\s", " ", text, flags=re.M)  # list numbering such as "1. "
    found = {float(n.replace(",", "")) for n in re.findall(r"\d+(?:,\d{2,3})*(?:\.\d+)?", text)}
    weeks = {float(n) * 7 for n in re.findall(r"(\d+)\s*weeks?\b", text, re.I)}  # 3 weeks is 21 days
    return found | weeks


def bad_numbers(reply: str, known: set[float]) -> list[float]:
    """Return every number in the reply that no tool or customer message contained."""
    return sorted(numbers_in(reply) - known)
