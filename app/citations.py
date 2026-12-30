"""Checks that the helper only quotes rules and numbers it was actually shown."""
import re

from pydantic import BaseModel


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


def money_in(text: str) -> set[float]:
    """Only the numbers that are amounts of money, such as INR 8,500.00 or $15."""
    amount = r"\d+(?:,\d{2,3})*(?:\.\d+)?"
    before = re.findall(rf"(?:INR|USD|EUR|Rs\.?|₹|\$|€|£)\s*({amount})", text, re.I)
    after = re.findall(rf"({amount})\s*(?:INR|USD|EUR|rupees|dollars|euros)\b", text, re.I)
    return {float(n.replace(",", "")) for n in before + after}


class Proof(BaseModel):
    """Everything the helper has been shown in this chat, so its replies can be checked."""
    sections: set[str] = set()
    numbers: set[float] = set()
    money: set[float] = set()

    def add(self, text: str) -> None:
        self.numbers |= numbers_in(text)
        self.money |= money_in(text)

    def missing_for(self, reply: str) -> list[str]:
        """Rules, numbers and prices in the reply that the helper was never shown."""
        prices = money_in(reply) - self.money  # a price must have been shown as a price
        numbers = numbers_in(reply) - self.numbers - prices
        return bad_citations(reply, self.sections) + [f"price {n:g}" for n in sorted(prices)] + \
            [f"{n:g}" for n in sorted(numbers)]
