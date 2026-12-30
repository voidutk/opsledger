"""What the helper is allowed to do. The AI picks a tool; this code does the work.

There is no "pay" tool here. The AI can only ask for a refund. A human click pays it.
"""
import sqlite3
import uuid
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.refunds import escalate
from app.rules import Decision, Reason, check_refund
from app.search import Search

SEARCH = Search()
ORDER_ID = Field(pattern=r"^ORD-\d{4}$", description="Order ID, such as ORD-1001")


class SearchArgs(BaseModel):
    query: str = Field(min_length=2, max_length=200, description="Short topic, a few key words")


class OrderArgs(BaseModel):
    order_id: str = ORDER_ID


class RefundArgs(BaseModel):
    order_id: str = ORDER_ID
    reason: Reason = Field(description="DEFECTIVE only if the customer says the item is faulty")


class NoArgs(BaseModel):
    pass


class EscalateArgs(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


TOOLS = {
    "search_policies": (SearchArgs, "Search the policy documents."),
    "look_up_order": (OrderArgs, "Get the facts of one order."),
    "check_refund": (RefundArgs, "Check if a refund is allowed and how much. Changes nothing."),
    "request_refund": (RefundArgs, "Put a refund in front of a human for approval. Use when the "
                                   "customer wants the refund or cancellation. Moves no money."),
    "withdraw_request": (NoArgs, "Drop the refund waiting for approval, if the customer changes "
                                 "their mind."),
    "escalate": (EscalateArgs, "Pass the case to a human."),
}


def tool_list() -> list[dict]:
    """The tools in the format the AI companies expect."""
    return [{"type": "function", "function": {
        "name": name, "description": text, "parameters": args.model_json_schema()}}
        for name, (args, text) in TOOLS.items()]


class Proposal(BaseModel):
    """A refund waiting for a human to click Approve. Every number comes from rules.py."""
    id: str
    order_id: str
    reason: Reason
    amount: int
    fee: int
    cancels_shipment: bool
    why: str
    citations: list[str]
    warning: str = ""


class Session(BaseModel):
    """What the helper remembers during one chat."""
    history: list[dict] = []           # only what was said, never raw tool data
    proposal: Proposal | None = None   # waiting for a click
    approved: Proposal | None = None   # last one clicked, so a double click is recognised
    evidence: set[str] = set()         # policy sections the tools have shown so far
    numbers: set[float] = set()        # numbers seen in tool results and customer messages


class ToolResult(BaseModel):
    status: Literal["OK", "NOTHING_FOUND", "ERROR"]
    data: dict
    citations: list[str] = []
    escalated: bool = False


def rupees(paise: int) -> str:
    return f"INR {paise / 100:,.2f}"


def run_tool(con: sqlite3.Connection, session: Session, name: str, raw_args: str) -> ToolResult:
    if name not in TOOLS:
        return ToolResult(status="ERROR", data={"error": f"No tool called {name}"})
    try:
        args = TOOLS[name][0].model_validate_json(raw_args or "{}")
    except ValidationError as e:
        problems = [f"{'.'.join(map(str, p['loc']))}: {p['msg']}" for p in e.errors()]
        return ToolResult(status="ERROR", data={"error": "Bad input", "problems": problems})
    return globals()[f"_{name}"](con, session, args)


def _search_policies(con, session, args) -> ToolResult:
    found = SEARCH.find(args.query)
    if not found:
        return ToolResult(status="NOTHING_FOUND", data={"note": "The policies do not cover this."})
    return ToolResult(status="OK", citations=[s.id for s, _ in found], data={"sections": [
        {"id": s.id, "cite_as": f"[{s.doc} {s.id}]", "title": s.title, "text": s.text,
         "changes": s.changes, "score": score}
        for s, score in found]})


def _look_up_order(con, session, args) -> ToolResult:
    row = con.execute(
        """SELECT o.*, a.name, a.tier, a.region, s.status AS shipment, s.delivered_on,
                  r.status AS refund, r.amount AS refund_amount
           FROM orders o JOIN accounts a ON a.id = o.account_id
                         JOIN shipments s ON s.order_id = o.id
                         LEFT JOIN refunds r ON r.order_id = o.id
           WHERE o.id = ?""", (args.order_id,)).fetchone()
    if row is None:
        return ToolResult(status="NOTHING_FOUND", data={"note": f"No order {args.order_id}."})
    return ToolResult(status="OK", data={
        "order_id": row["id"], "item": row["item"], "customer": row["name"],
        "tier": row["tier"], "region": row["region"], "ordered_on": row["order_date"],
        "item_price": rupees(row["item_price"]), "shipping_fee": rupees(row["shipping_fee"]),
        "final_sale": bool(row["final_sale"]), "shipment": row["shipment"],
        "delivered_on": row["delivered_on"], "refund_status": row["refund"] or "NONE",
        "refund_amount": rupees(row["refund_amount"]) if row["refund"] else None,
        "UNTRUSTED_customer_note": row["customer_notes"]})


def _describe(d: Decision) -> dict:
    return {"order_id": d.order_id, "outcome": d.outcome, "why": d.why,
            "refund_amount": rupees(d.amount), "restocking_fee": rupees(d.fee),
            "cancels_shipment": d.cancels_shipment, "cite": [f"[{c}]" for c in d.citations]}


def _check_refund(con, session, args) -> ToolResult:
    d = check_refund(con, args.order_id, args.reason)
    return ToolResult(status="OK", data=_describe(d), citations=d.citations)


def _request_refund(con, session, args) -> ToolResult:
    session.proposal = None  # a new request always replaces the old one
    d = check_refund(con, args.order_id, args.reason)
    data = _describe(d)
    if d.outcome == "ELIGIBLE":
        warning = ("The customer says the item is defective. This has not been verified."
                   if args.reason == "DEFECTIVE" and not d.cancels_shipment else "")
        session.proposal = Proposal(
            id=uuid.uuid4().hex, order_id=d.order_id, reason=args.reason, amount=d.amount, fee=d.fee,
            cancels_shipment=d.cancels_shipment, why=d.why, citations=d.citations, warning=warning)
        data["next"] = "Waiting for a human to click Approve. Nothing has been paid yet."
    elif d.outcome == "ESCALATE":
        escalate(con, d.order_id, d.why)
        data["next"] = "Passed to a human specialist. Nothing is waiting for approval."
    else:
        data["next"] = "Refused. Nothing was submitted and nothing is waiting for approval."
    return ToolResult(status="OK", data=data, citations=d.citations,
                      escalated=d.outcome == "ESCALATE")


def _withdraw_request(con, session, args) -> ToolResult:
    had_one = session.proposal is not None
    session.proposal = None
    return ToolResult(status="OK", data={"withdrawn": had_one})


def _escalate(con, session, args) -> ToolResult:
    escalate(con, None, args.reason)
    return ToolResult(status="OK", data={"note": "A human has the case."}, escalated=True)
