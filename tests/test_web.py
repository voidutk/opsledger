"""Checks for the web side, using the backup brain so no key is needed."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import main
from app.llm import Brains, SimpleBrain

CHAT = "test-chat-1"


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "w.db"))
    monkeypatch.setattr(main, "BRAIN", Brains([SimpleBrain()]))
    main.chats.clear()
    with TestClient(main.app) as client:
        yield client


def say(web, text):
    return web.post("/api/chat", json={"chat_id": CHAT, "text": text}).json()


def click(web, proposal_id, chaos=False):
    return web.post("/api/approve", json={"chat_id": CHAT, "proposal_id": proposal_id, "chaos": chaos}).json()


def refund_of(web, oid):
    return next(o["refund"] for o in web.get("/api/ledger").json()["orders"] if o["id"] == oid)


def test_page_opens(web):
    assert "OpsLedger" in web.get("/").text


def test_ten_fast_clicks_pay_once_and_the_table_updates(web):
    pid = say(web, "refund ORD-1002")["proposal"]["id"]
    assert refund_of(web, "ORD-1002") is None
    with ThreadPoolExecutor(10) as pool:
        out = list(pool.map(lambda _: click(web, pid)["status"], range(10)))
    assert out.count("DONE") == 1 and refund_of(web, "ORD-1002") == "DONE"


def test_declined_request_cannot_be_approved_later(web):
    pid = say(web, "refund ORD-1002")["proposal"]["id"]
    web.post("/api/decline", json={"chat_id": CHAT, "proposal_id": pid})
    assert click(web, pid)["status"] == "REFUSED"


def test_chaos_orders(web):
    assert click(web, say(web, "refund ORD-9503")["proposal"]["id"], True)["tries"] == 3
    assert click(web, say(web, "cancel ORD-9504")["proposal"]["id"], True)["status"] == "NEEDS_HUMAN"
    assert any(c["order_id"] == "ORD-9504" for c in web.get("/api/ledger").json()["escalations"])


def test_reset_restores_everything(web):
    click(web, say(web, "refund ORD-1002")["proposal"]["id"])
    web.post("/api/reset")
    assert refund_of(web, "ORD-1002") is None
