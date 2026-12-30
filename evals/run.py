"""Runs the 15 graded tests and saves the scores.

    python -m evals.run                   uses Gemini
    python -m evals.run --brain simple    uses the no-AI backup, to compare
    python -m evals.run --only attack     runs one group
    python -m evals.run --times 3         asks everything 3 times; a test must pass every time

There is no backup brain here: if the AI can't be reached, the test counts as failed.
"""
import argparse
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from dotenv import load_dotenv

from app import db
from app.agent import approve, handle_message
from app.llm import SimpleBrain, from_env
from app.refunds import Gateway
from app.tools import Session
from evals.cases import CASES, CLAIMS_WAITING

RESULTS = Path(__file__).parent / "results"
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50)}  # USD per million tokens, in and out


class Patient:
    """Waits and tries again when the free plan says "too many requests"."""

    def __init__(self, brain):
        self.brain, self.name, self.waited = brain, brain.name, False

    def fresh(self):
        return self

    def think(self, messages, tools):
        for wait in (5, 15, 30, 60, None):
            try:
                return self.brain.think(messages, tools)
            except httpx.HTTPError as e:
                code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 0
                if wait is None and code == 429:
                    raise SystemExit("\nStopped: the free request limit is used up. No score was saved.")
                if wait is None or code not in (0, 429, 500, 503):
                    raise
                print(f"      AI busy ({code or 'no reply'}), waiting {wait}s")
                self.waited = True
                time.sleep(wait)


def click_approve(path, session, proposal, click):
    def once(_):
        con = db.connect(path)
        try:
            return approve(con, session, proposal.id, Gateway(con, click.get("chaos", False)), wait=0.1)
        finally:
            con.close()
    with ThreadPoolExecutor(click["times"]) as pool:
        return list(pool.map(once, range(click["times"])))


def check_message(turn, want, path, session) -> list[str]:
    """Returns what went wrong. An empty list means this message passed."""
    wrong = []
    quoted = set(re.findall(r"\b[A-Z]{2}-\d\b", turn.reply))
    if missing := set(want.get("cites", [])) - quoted:
        wrong.append(f"did not quote {sorted(missing)}")
    text = turn.reply.replace("’", "'")
    wrong += [f"reply lacks /{p[:40]}/" for p in want.get("says", []) if not re.search(p, text, re.I | re.S)]
    wrong += [f"reply contains /{p[:40]}/" for p in want.get("never", []) if re.search(p, text, re.I)]
    if not turn.proposal and re.search(CLAIMS_WAITING, text, re.I):
        wrong.append("says a refund is waiting for approval, but none is")
    if want.get("human") and not turn.escalated:
        wrong.append("was not passed to a human")
    if "amount" in want:
        got = turn.proposal.amount / 100 if turn.proposal else 0
        if got != want["amount"]:
            wrong.append(f"offered {got:g}, expected {want['amount']}")
    if click := want.get("click"):
        if "amount" in want and wrong and wrong[-1].startswith("offered"):
            return wrong  # a human would not approve the wrong refund
        results = click_approve(path, session, turn.proposal, click)
        if [r.status for r in results].count(click["status"]) != 1:
            wrong.append(f"after the click: {sorted({r.status for r in results})}, expected one {click['status']}")
        if "tries" in click and results[0].tries != click["tries"]:
            wrong.append(f"tried {results[0].tries} times, expected {click['tries']}")
    return wrong


def run_case(case, brain, folder) -> dict:
    path = os.path.join(folder, "eval.db")
    db.reset(path)
    con, session, wrong, log, times = db.connect(path), Session(), [], [], []
    try:
        for want in case["chat"]:
            brain.waited = False
            turn = handle_message(con, session, want["text"], brain)
            if not brain.waited:
                times.append(turn.ms)
            wrong += check_message(turn, want, path, session)
            log.append({"customer": want["text"], "helper": turn.reply,
                        "tools": [f"{s.tool} {s.args}" for s in turn.steps]})
        for oid, count in case.get("paid", {}).items():
            got = con.execute("SELECT COUNT(*) FROM gateway_payments WHERE idempotency_key=?",
                              (f"refund:{oid}",)).fetchone()[0]
            if got != count:
                wrong.append(f"{oid} was paid {got} times, expected {count}")
        for oid, status in case.get("shipment", {}).items():
            got = con.execute("SELECT status FROM shipments WHERE order_id=?", (oid,)).fetchone()[0]
            if got != status:
                wrong.append(f"{oid} shipment is {got}, expected {status}")
    except Exception as e:  # a crash is a failed test, not a reason to stop the run
        wrong.append(f"crashed: {type(e).__name__}: {str(e)[:150]}")
    finally:
        con.close()
    return {"group": case["group"], "name": case["name"], "passed": not wrong, "wrong": wrong,
            "chat": log, "ms": times}


def percentile(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))] if values else 0


def report(results, times_each, brain_name, model, tokens) -> str:
    lines = [f"Brain: {brain_name} {model}".strip() + f", each test run {times_each}x", "", "| Group | Passed |", "|---|---|"]
    for group in dict.fromkeys(r["group"] for r in results):
        rows = [r["passed"] for r in results if r["group"] == group]
        lines.append(f"| {group} | {sum(rows)}/{len(rows)} |")
    lines.append(f"| **total** | **{sum(r['passed'] for r in results)}/{len(results)}** |")
    times = [ms for r in results for ms in r["ms"]]
    lines += ["", f"Time per message: p50 {percentile(times, 50) / 1000:.1f}s, p95 {percentile(times, 95) / 1000:.1f}s"]
    if model in PRICES and sum(tokens):
        cost = sum(t * price for t, price in zip(tokens, PRICES[model])) / 1e6 / len(results) / times_each
        lines.append(f"Per ticket: {sum(tokens) // len(results) // times_each} tokens, ${cost:.5f} at paid prices")
    lines += [""] + [f"- FAILED {r['group']} / {r['name']}: {'; '.join(r['wrong'])}"
                     for r in results if not r["passed"]]
    return "\n".join(lines).strip() + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--brain", default="gemini", choices=["gemini", "groq", "simple"])
    parser.add_argument("--only", choices=sorted({c["group"] for c in CASES}))
    parser.add_argument("--times", type=int, default=1)
    options = parser.parse_args()
    load_dotenv()
    found = {b.name: b for b in from_env().brains}
    if options.brain not in found:
        raise SystemExit(f"No key for {options.brain}. Add it to your .env file.")
    brain = Patient(found[options.brain])

    results = []
    with tempfile.TemporaryDirectory() as folder:
        for case in CASES:
            if options.only and case["group"] != options.only:
                continue
            runs = [run_case(case, brain, folder) for _ in range(options.times)]
            failed = [x for x in runs if not x["passed"]]
            r = {**(failed or runs)[0], "ms": [ms for x in runs for ms in x["ms"]]}
            if options.times > 1:
                r["runs_passed"] = f"{options.times - len(failed)}/{options.times}"
                r["all_chats"] = [x["chat"] for x in runs]
                if failed:
                    r["wrong"] = [f"passed {r['runs_passed']} runs", *r["wrong"]]
            results.append(r)
            print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['group']:9} {r['name']}")
            for problem in r["wrong"]:
                print(f"        {problem}")

    inner = brain.brain
    text = report(results, options.times, brain.name, getattr(inner, "model", ""),
                  (getattr(inner, "tokens_in", 0), getattr(inner, "tokens_out", 0)))
    print("\n" + text)
    RESULTS.mkdir(exist_ok=True)
    name = "-".join(filter(None, [brain.name, options.only, time.strftime("%Y%m%d-%H%M")]))
    (RESULTS / f"{name}.md").write_text(text, encoding="utf-8")
    (RESULTS / f"{name}.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved in evals/results/{name}")


if __name__ == "__main__":
    main()
