"""The cash drawer: moves money once per order, even when the payment company breaks."""
import sqlite3
import time
from typing import Literal

from pydantic import BaseModel

from app.db import TODAY
from app.rules import Reason, check_refund

MAX_TRIES = 3


class Rejected(Exception):
    """The payment company said 503: it did nothing."""


class NoReply(Exception):
    """The payment company went silent: the money may or may not have moved."""


class Gateway:
    """A pretend payment company. With chaos on, two fixed orders misbehave."""

    def __init__(self, con: sqlite3.Connection, chaos: bool = False):
        self.con, self.chaos, self.calls = con, chaos, 0

    def pay(self, key: str, amount: int) -> None:
        self.calls += 1
        if self.chaos and key == "refund:ORD-9503" and self.calls <= 2:
            raise Rejected("503")
        # Same key = same payment, so asking twice never pays twice.
        self.con.execute("INSERT OR IGNORE INTO gateway_payments VALUES (?,?)", (key, amount))
        if self.chaos and key == "refund:ORD-9504":
            raise NoReply("paid, but the reply got lost")

    def was_paid(self, key: str) -> bool:
        if self.chaos and key == "refund:ORD-9504":
            raise NoReply("status check is down too")
        return self.con.execute("SELECT 1 FROM gateway_payments WHERE idempotency_key=?",
                                (key,)).fetchone() is not None


class RefundResult(BaseModel):
    order_id: str
    status: Literal["DONE", "ALREADY_DONE", "IN_PROGRESS", "FAILED", "NEEDS_HUMAN", "REFUSED"]
    amount: int = 0
    tries: int = 0
    message: str


def execute_refund(con: sqlite3.Connection, order_id: str, reason: Reason, approved_amount: int,
                   gateway: Gateway, wait: float = 0.5) -> RefundResult:
    """Call this only after a human clicks Approve."""
    key = f"refund:{order_id}"  # one key per order, so every retry uses the same one

    def result(status, message, amount=0):
        return RefundResult(order_id=order_id, status=status, amount=amount,
                            tries=gateway.calls, message=message)

    old = con.execute("SELECT * FROM refunds WHERE order_id=?", (order_id,)).fetchone()
    if old and old["status"] == "DONE":
        return result("ALREADY_DONE", "Already refunded. No money was moved.", old["amount"])
    if old and old["status"] == "PENDING":
        return result("IN_PROGRESS", "This refund is already being processed.")

    # An earlier try ended without a clear answer: ask what happened before doing anything else.
    if old and old["status"] == "NEEDS_HUMAN":
        try:
            paid = gateway.was_paid(key)
        except NoReply:
            return result("NEEDS_HUMAN", "Still can't confirm the payment. A human has the case.")
        if paid:
            _set(con, order_id, "DONE")
            return result("DONE", "Confirmed: the first try did pay. Nothing was paid again.",
                          old["amount"])

    # The rules run again here. What the AI or the browser says is never trusted.
    decision = check_refund(con, order_id, reason)
    if decision.outcome != "ELIGIBLE":
        return result("REFUSED", decision.why)
    if decision.amount != approved_amount:
        return result("REFUSED", "The approved amount does not match the rules.")

    # Claim the order. If two clicks arrive together, the database lets only one through.
    if old:
        claimed = con.execute("UPDATE refunds SET status='PENDING', amount=? WHERE order_id=? "
                              "AND status IN ('FAILED','NEEDS_HUMAN')", (decision.amount, order_id))
    else:
        claimed = con.execute("INSERT OR IGNORE INTO refunds VALUES (?,?,?,'PENDING',?)",
                              (order_id, key, decision.amount, TODAY.isoformat()))
    if claimed.rowcount != 1:
        return result("IN_PROGRESS", "This refund is already being processed.")

    shipment = con.execute("SELECT status FROM shipments WHERE order_id=?", (order_id,)).fetchone()
    if decision.cancels_shipment:
        con.execute("UPDATE shipments SET status='CANCELLED' WHERE order_id=?", (order_id,))

    outcome = _pay_with_retries(gateway, key, decision.amount, wait)
    if outcome == "PAID":
        _set(con, order_id, "DONE")
        return result("DONE", "Refund paid.", decision.amount)
    if outcome == "NOT_PAID":
        # We know no money moved, so undo the cancelled shipment.
        con.execute("UPDATE shipments SET status=? WHERE order_id=?", (shipment["status"], order_id))
        _set(con, order_id, "FAILED")
        _escalate(con, order_id, "Payment service is down. No money moved. Shipment restored.")
        return result("FAILED", "The payment service is down. No money moved, and a human was told.")
    # UNKNOWN: money may have moved, so undoing the shipment could give away the goods.
    _set(con, order_id, "NEEDS_HUMAN")
    _escalate(con, order_id, "Payment timed out and could not be confirmed. Check before retrying.")
    return result("NEEDS_HUMAN", "The payment timed out and I can't confirm it. "
                  "I have not tried again blindly, and a human was told.")


def _pay_with_retries(gateway: Gateway, key: str, amount: int, wait: float) -> str:
    for attempt in range(MAX_TRIES):
        if attempt:
            time.sleep(wait * 2 ** (attempt - 1))  # wait longer each time
        try:
            gateway.pay(key, amount)
            return "PAID"
        except Rejected:
            continue                      # nothing happened, safe to try again
        except NoReply:
            try:
                if gateway.was_paid(key):  # look before trying again
                    return "PAID"
            except NoReply:
                return "UNKNOWN"
    return "NOT_PAID"


def flag_stuck_refunds(con: sqlite3.Connection) -> int:
    """Run when the app starts: a refund left PENDING means the app died halfway. Tell a human."""
    stuck = con.execute("SELECT order_id FROM refunds WHERE status='PENDING'").fetchall()
    for row in stuck:
        _set(con, row["order_id"], "NEEDS_HUMAN")
        _escalate(con, row["order_id"], "The app stopped during this refund. Check before retrying.")
    return len(stuck)


def _set(con, order_id, status):
    con.execute("UPDATE refunds SET status=? WHERE order_id=?", (status, order_id))


def _escalate(con, order_id, reason):
    con.execute("INSERT INTO escalations (order_id, reason) VALUES (?,?)", (order_id, reason))
