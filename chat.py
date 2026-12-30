"""Talk to the helper in the terminal. Run: python chat.py   (add --chaos to break things)"""
import sys

from dotenv import load_dotenv

from app import db
from app.agent import approve, handle_message
from app.llm import from_env
from app.refunds import Gateway
from app.tools import Session, rupees

load_dotenv()
db.reset("chat.db")
con, session, brain = db.connect("chat.db"), Session(), from_env()
chaos = "--chaos" in sys.argv
print(f"Chaos Mode: {'ON' if chaos else 'off'}. Type 'quit' to stop.\n")

while (text := input("You: ").strip()) != "quit":
    if not text:
        continue
    turn = handle_message(con, session, text, brain)
    for step in turn.steps:
        print(f"   [used {step.tool} {step.args}]")
    print(f"Helper ({turn.brain}): {turn.reply}\n")
    if turn.proposal:
        p = turn.proposal
        print(f"   APPROVE? {p.order_id}, {rupees(p.amount)}. {p.why} {p.warning}")
        if input("   Type yes to approve: ").strip().lower() == "yes":
            r = approve(con, session, p.id, Gateway(con, chaos))
            print(f"   {r.status} after {r.tries} tries. {r.message}\n")
