"""The shop window: connects the web page to the helper. Run: uvicorn app.main:app --reload"""
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import db
from app.agent import Turn, approve, handle_message
from app.llm import from_env
from app.refunds import Gateway, RefundResult, flag_stuck_refunds
from app.tools import Session, rupees

load_dotenv()
DB_PATH = os.getenv("DB_PATH", "opsledger.db")
PAGE = Path(__file__).parent / "page.html"
MAX_CHATS = 500
BRAIN = from_env()


class Chat:
    """One browser tab: its memory, and a lock so two messages can't mix."""
    def __init__(self):
        self.session, self.lock = Session(), threading.Lock()


chats: dict[str, Chat] = {}


def get_chat(chat_id: str) -> Chat:
    if chat_id not in chats and len(chats) >= MAX_CHATS:
        chats.pop(next(iter(chats)), None)  # forget the oldest chat
    return chats.setdefault(chat_id, Chat())


@asynccontextmanager
async def lifespan(app):
    if not os.path.exists(DB_PATH):
        db.reset(DB_PATH)
    con = db.connect(DB_PATH)
    flag_stuck_refunds(con)
    con.close()
    yield


app = FastAPI(title="OpsLedger", lifespan=lifespan)


def get_db():
    con = db.connect(DB_PATH, any_thread=True)
    try:
        yield con
    finally:
        con.close()


ChatId = Field(min_length=8, max_length=64)


class MessageIn(BaseModel):
    chat_id: str = ChatId
    text: str = Field(min_length=1, max_length=1000)


class ClickIn(BaseModel):
    chat_id: str = ChatId
    proposal_id: str = Field(max_length=64)
    chaos: bool = False


@app.get("/")
def page():
    return FileResponse(PAGE)


@app.post("/api/chat")
def send_message(body: MessageIn, con=Depends(get_db)) -> Turn:
    chat = get_chat(body.chat_id)
    with chat.lock:
        return handle_message(con, chat.session, body.text, BRAIN)


@app.post("/api/approve")
def click_approve(body: ClickIn, con=Depends(get_db)) -> RefundResult:
    # No lock on purpose: the database is what stops a double click from paying twice.
    return approve(con, get_chat(body.chat_id).session, body.proposal_id, Gateway(con, body.chaos))


@app.post("/api/decline")
def click_decline(body: ClickIn) -> dict:
    session = get_chat(body.chat_id).session
    if session.proposal and session.proposal.id == body.proposal_id:
        session.proposal = None
        session.history.append({"role": "assistant", "content": "The human declined the refund."})
    return {"ok": True}


@app.get("/api/ledger")
def ledger(con=Depends(get_db)) -> dict:
    orders = con.execute(
        """SELECT o.id, a.name, a.tier, a.region, o.item, o.item_price, s.status AS shipment,
                  r.status AS refund, r.amount
           FROM orders o JOIN accounts a ON a.id = o.account_id JOIN shipments s ON s.order_id = o.id
                         LEFT JOIN refunds r ON r.order_id = o.id ORDER BY o.id""").fetchall()
    cases = con.execute("SELECT order_id, reason FROM escalations ORDER BY id DESC LIMIT 20").fetchall()
    return {"orders": [{**dict(o), "item_price": rupees(o["item_price"]),
                        "amount": rupees(o["amount"]) if o["refund"] else ""} for o in orders],
            "escalations": [dict(c) for c in cases]}


@app.post("/api/reset")
def reset_demo() -> dict:
    db.reset(DB_PATH)
    chats.clear()
    return {"ok": True}
