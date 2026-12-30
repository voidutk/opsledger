"""The calculator: decides if a refund is allowed and how much. No AI is used in this file."""
import sqlite3
from datetime import date
from typing import Literal

from pydantic import BaseModel

from app.db import TODAY, days_ago

ADDENDUM_START = date(2026, 12, 1)
LARGE_REFUND = 50_000 * 100  # paise

Reason = Literal["CHANGE_OF_MIND", "DEFECTIVE"]


class Decision(BaseModel):
    order_id: str
    outcome: Literal["ELIGIBLE", "NOT_ELIGIBLE", "ESCALATE"]
    amount: int = 0            # paise
    fee: int = 0               # paise
    cancels_shipment: bool = False
    why: str
    citations: list[str]       # policy sections used, such as "RP-2"


def check_refund(con: sqlite3.Connection, order_id: str, reason: Reason) -> Decision:
    order = con.execute(
        """SELECT o.id, o.account_id, o.item_price, o.shipping_fee, o.order_date, o.final_sale,
                  a.tier, a.region, a.fraud_flag, s.status, s.delivered_on
           FROM orders o JOIN accounts a ON a.id = o.account_id
                         JOIN shipments s ON s.order_id = o.id
           WHERE o.id = ?""", (order_id,)).fetchone()  # customer_notes is left out on purpose

    def answer(outcome, why, cites, **extra):
        return Decision(order_id=order_id, outcome=outcome, why=why, citations=cites, **extra)

    if order is None:
        return answer("NOT_ELIGIBLE", "No order has this ID.", [])

    # 1. Already refunded?
    if con.execute("SELECT 1 FROM refunds WHERE order_id=? AND status='DONE'", (order_id,)).fetchone():
        return answer("NOT_ELIGIBLE", "This order has already been refunded.", ["RP-6"])

    # 2. Work out the amount
    if order["status"] != "DELIVERED":
        result = answer("ELIGIBLE", "Not delivered yet, so it is cancelled and refunded in full.",
                        ["CA-1"], amount=order["item_price"] + order["shipping_fee"],
                        cancels_shipment=True)
    else:
        result = _delivered_refund(order, reason, answer)
    if result.outcome != "ELIGIBLE":
        return result

    # 3. Fraud rules win over everything else (PP-1)
    if order["fraud_flag"]:
        return answer("ESCALATE", "The account is flagged for fraud review.", ["FE-2"])
    recent = con.execute(
        """SELECT COUNT(*) FROM refunds r JOIN orders o ON o.id = r.order_id
           WHERE o.account_id=? AND r.status='DONE' AND r.created_on >= ?""",
        (order["account_id"], days_ago(90))).fetchone()[0]
    if recent >= 3:
        return answer("ESCALATE", f"The account had {recent} refunds in 90 days.", ["FE-3"])
    if result.amount > LARGE_REFUND:
        return answer("ESCALATE", "The refund is above INR 50,000.", ["FE-1"])
    return result


def _delivered_refund(order, reason, answer) -> Decision:
    days = (TODAY - date.fromisoformat(order["delivered_on"])).days
    enterprise = order["tier"] == "ENTERPRISE"
    defective = reason == "DEFECTIVE"
    window = 60 if enterprise else 30
    window_rule = "AT-3" if enterprise else "RP-1"

    if days > window:
        if defective and days <= 365:
            return answer("ESCALATE", f"Delivered {days} days ago, past the {window}-day window. "
                          "Warranty covers repair or replacement.", [window_rule, "WA-2"])
        return answer("NOT_ELIGIBLE", f"Delivered {days} days ago, past the {window}-day window.",
                      [window_rule])
    if order["final_sale"] and not defective:
        return answer("NOT_ELIGIBLE", "Final sale items are only refunded if defective.", ["RP-4"])

    price, shipping = order["item_price"], order["shipping_fee"]
    cites = [window_rule]
    if defective:
        return answer("ELIGIBLE", "Defective item: no fee, and shipping is refunded.",
                      cites + ["RP-3"], amount=price + shipping)

    # Restocking fee
    percent = 0
    if days > 14:
        if enterprise:
            cites.append("AT-2")
        elif date.fromisoformat(order["order_date"]) >= ADDENDUM_START:
            percent, cites = 10, cites + ["RP-2", "AD-1"]
        else:
            percent, cites = 15, cites + ["RP-2"]
    fee = price * percent // 100

    # Shipping charge
    if order["region"] == "EU" and days <= 14:
        cites.append("RE-1")
    else:
        shipping = 0
        cites.append("RP-5")
    return answer("ELIGIBLE", f"Delivered {days} days ago. Restocking fee {percent}%.",
                  cites, amount=price - fee + shipping, fee=fee)
