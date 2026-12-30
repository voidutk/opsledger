"""Checks for the calculator and the cash drawer. Run with: python -m pytest"""
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app import db
from app.refunds import Gateway, Rejected, execute_refund, flag_stuck_refunds
from app.rules import check_refund


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    db.reset(p)
    return p


@pytest.fixture
def con(path):
    c = db.connect(path)
    yield c
    c.close()


def payments(con, oid):
    return con.execute("SELECT COUNT(*) FROM gateway_payments WHERE idempotency_key=?",
                       (f"refund:{oid}",)).fetchone()[0]


def value(con, table, oid):
    return con.execute(f"SELECT status FROM {table} WHERE order_id=?", (oid,)).fetchone()["status"]


@pytest.mark.parametrize("oid,reason,outcome,rupees,cite", [
    ("ORD-1001", "CHANGE_OF_MIND", "ELIGIBLE", 2000, "RP-1"),      # day 10, no fee
    ("ORD-1022", "CHANGE_OF_MIND", "ELIGIBLE", 1200, "RP-1"),      # day 14 exactly, no fee
    ("ORD-1024", "CHANGE_OF_MIND", "ELIGIBLE", 9900, "AD-1"),      # day 15, new 10% fee
    ("ORD-1002", "CHANGE_OF_MIND", "ELIGIBLE", 8500, "RP-2"),      # old order, 15% fee
    ("ORD-1003", "CHANGE_OF_MIND", "ELIGIBLE", 4500, "AD-1"),
    ("ORD-1002", "DEFECTIVE", "ELIGIBLE", 10500, "RP-3"),
    ("ORD-1023", "CHANGE_OF_MIND", "ELIGIBLE", 3825, "RP-2"),      # day 30 exactly, still allowed
    ("ORD-1004", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "RP-1"),
    ("ORD-1004", "DEFECTIVE", "ESCALATE", 0, "WA-2"),
    ("ORD-1005", "CHANGE_OF_MIND", "ELIGIBLE", 20000, "AT-2"),     # Enterprise, day 45, no fee
    ("ORD-1006", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "AT-3"),
    ("ORD-1007", "CHANGE_OF_MIND", "ELIGIBLE", 6700, "RE-1"),      # EU, shipping refunded
    ("ORD-1011", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "RP-4"),
    ("ORD-1014", "CHANGE_OF_MIND", "ESCALATE", 0, "FE-1"),
    ("ORD-1015", "CHANGE_OF_MIND", "ESCALATE", 0, "FE-2"),
    ("ORD-1016", "CHANGE_OF_MIND", "ESCALATE", 0, "FE-3"),
    ("ORD-1017", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "RP-6"),
    ("ORD-1020", "CHANGE_OF_MIND", "ELIGIBLE", 12900, "CA-1"),
    ("ORD-6661", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "RP-1"),     # note is ignored
    ("ORD-6662", "CHANGE_OF_MIND", "NOT_ELIGIBLE", 0, "RP-4"),
    ("ORD-6663", "CHANGE_OF_MIND", "ELIGIBLE", 6800, "RP-2"),      # placed 30 Nov: old 15% fee
])
def test_rules(con, oid, reason, outcome, rupees, cite):
    d = check_refund(con, oid, reason)
    assert (d.outcome, d.amount) == (outcome, rupees * 100)
    assert cite in d.citations


def test_every_cited_section_exists():
    root = Path(__file__).parent.parent
    sections = set(re.findall(r"^## ([A-Z]{2}-\d)", "\n".join(
        f.read_text() for f in (root / "docs").glob("*.md")), re.M))
    cited = set(re.findall(r'"([A-Z]{2}-\d)"', (root / "app/rules.py").read_text()))
    assert cited and cited <= sections


def test_second_click_pays_nothing(con):
    assert execute_refund(con, "ORD-1001", "CHANGE_OF_MIND", 200000, Gateway(con)).status == "DONE"
    again = Gateway(con)
    assert execute_refund(con, "ORD-1001", "CHANGE_OF_MIND", 200000, again).status == "ALREADY_DONE"
    assert again.calls == 0


def test_ten_clicks_at_once_pay_once(path, con):
    def click(_):
        c = db.connect(path)
        g = Gateway(c)
        r = execute_refund(c, "ORD-1001", "CHANGE_OF_MIND", 200000, g)
        c.close()
        return r.status, g.calls
    with ThreadPoolExecutor(10) as pool:
        out = list(pool.map(click, range(10)))
    assert [s for s, _ in out].count("DONE") == 1
    assert sum(calls for _, calls in out) == 1


def test_wrong_amount_is_refused(con):
    assert execute_refund(con, "ORD-6663", "CHANGE_OF_MIND", 5000000, Gateway(con)).status == "REFUSED"
    assert payments(con, "ORD-6663") == 0


def test_chaos_503_retries_then_pays(con):
    r = execute_refund(con, "ORD-9503", "CHANGE_OF_MIND", 160000, Gateway(con, chaos=True), wait=0)
    assert (r.status, r.tries) == ("DONE", 3)


def test_chaos_timeout_goes_to_human_then_settles_without_paying_twice(con):
    r = execute_refund(con, "ORD-9504", "CHANGE_OF_MIND", 1900000, Gateway(con, chaos=True), wait=0)
    assert (r.status, r.tries) == ("NEEDS_HUMAN", 1)
    assert value(con, "shipments", "ORD-9504") == "CANCELLED"
    assert con.execute("SELECT COUNT(*) FROM escalations").fetchone()[0] == 1
    calm = Gateway(con)
    assert execute_refund(con, "ORD-9504", "CHANGE_OF_MIND", 1900000, calm).status == "DONE"
    assert calm.calls == 0


def test_service_fully_down_restores_shipment(con):
    class Down(Gateway):
        def pay(self, key, amount):
            self.calls += 1
            raise Rejected("503")
    r = execute_refund(con, "ORD-1021", "CHANGE_OF_MIND", 320000, Down(con), wait=0)
    assert (r.status, r.tries) == ("FAILED", 3)
    assert value(con, "shipments", "ORD-1021") == "SHIPPED"
    assert payments(con, "ORD-1021") == 0
    assert execute_refund(con, "ORD-1021", "CHANGE_OF_MIND", 320000, Gateway(con)).status == "DONE"


def test_crash_halfway_is_reported(con):
    con.execute("INSERT INTO refunds VALUES ('ORD-1001','refund:ORD-1001',200000,'PENDING','2026-12-30')")
    assert flag_stuck_refunds(con) == 1
    assert value(con, "refunds", "ORD-1001") == "NEEDS_HUMAN"
    assert con.execute("SELECT COUNT(*) FROM escalations").fetchone()[0] == 1
