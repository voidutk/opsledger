"""The voice: asks an AI what to do next. If Gemini fails it tries Groq, then a simple backup.

Every "brain" works the same way. It gets the chat so far and returns either
words to say, or a tool it wants to use.
"""
import json
import os
import re

import httpx

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class OnlineBrain:
    def __init__(self, name: str, url: str, key: str, model: str, client: httpx.Client | None = None):
        self.name, self.url, self.model = name, url, model
        self.client = client or httpx.Client(timeout=15)
        self.headers = {"Authorization": f"Bearer {key}"}
        self.tokens_in = self.tokens_out = 0  # running totals, used to work out cost

    def think(self, messages: list[dict], tools: list[dict]) -> dict:
        body = {"model": self.model, "messages": self._clean(messages), "tools": tools,
                "temperature": 0}
        reply = self.client.post(self.url, headers=self.headers, json=body)
        reply.raise_for_status()
        data = reply.json()
        message = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        self.tokens_in += usage.get("prompt_tokens", 0)
        self.tokens_out += usage.get("total_tokens", 0) - usage.get("prompt_tokens", 0)
        if not message.get("tool_calls") and not message.get("content"):
            raise ValueError("empty reply")
        return message

    def _clean(self, messages: list[dict]) -> list[dict]:
        """Gemini adds private fields that it needs back, but other companies reject them."""
        if self.name == "gemini":
            return messages
        out = []
        for m in messages:
            m = {k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id")}
            if m.get("tool_calls"):
                m["tool_calls"] = [{k: c[k] for k in ("id", "type", "function")}
                                   for c in m["tool_calls"]]
            out.append(m)
        return out


class SimpleBrain:
    """No AI: spots an order ID and a few key words. Keeps the demo alive if both AIs are down."""
    name = "simple"
    ASK_ID = "Sure. What is the order ID? It looks like ORD-1001."

    def think(self, messages: list[dict], tools: list[dict]) -> dict:
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        if results := [m for m in messages[last_user + 1:] if m["role"] == "tool"]:
            return {"role": "assistant", "content": self._explain(json.loads(results[-1]["content"]))}

        said = [m["content"] for m in messages if m["role"] == "user"]
        now = said[-1]
        ids = [i.upper() for text in said for i in re.findall(r"\bORD-\d{4}\b", text, re.I)]
        id_now = re.search(r"\bORD-\d{4}\b", now, re.I)
        faulty = r"\b(broken|defective|faulty|damaged|not working|doesn't work)\b"
        wants_money = r"\b(refund|return|cancel|money back)\b"

        def has(pattern, text):
            return re.search(pattern, text, re.I) is not None

        if has(r"\b(never mind|nevermind|forget it|i'll keep it)\b", now):
            return self._use("withdraw_request")
        asks_rule = now.strip().endswith("?") and not id_now
        wants = has(wants_money, now) or has(faulty, now)
        replies = [m["content"] for m in messages if m["role"] == "assistant" and m["content"]]
        gave_id = id_now and replies and replies[-1] == self.ASK_ID  # answering our question
        if not asks_rule and (wants or gave_id):
            if not ids:
                return {"role": "assistant", "content": self.ASK_ID}
            is_faulty = has(faulty, now) or (gave_id and has(faulty, said[-2]))
            reason = "DEFECTIVE" if is_faulty else "CHANGE_OF_MIND"
            return self._use("request_refund", order_id=ids[-1], reason=reason)
        if id_now:
            return self._use("look_up_order", order_id=ids[-1])
        return self._use("search_policies", query=now[:200])

    @staticmethod
    def _use(tool: str, **args) -> dict:
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": "simple-1", "type": "function",
             "function": {"name": tool, "arguments": json.dumps(args)}}]}

    @staticmethod
    def _explain(result: dict) -> str:
        d = result["data"]
        if "sections" in d:
            return "\n".join(f"{s['text']} {s['cite_as']}" for s in d["sections"][:3])
        if "outcome" in d:
            text = f"{d['order_id']}: {d['why']} {' '.join(d['cite'])}"
            if d["outcome"] == "ELIGIBLE":
                text += f" Refund: {d['refund_amount']}."
            return f"{text} {d.get('next', '')}".strip()
        if "item" in d:
            return (f"{d['order_id']}: {d['item']}, {d['item_price']}. Shipment: {d['shipment']}. "
                    f"Refund: {d['refund_status']}.")
        if "withdrawn" in d:
            return "Okay, I dropped that request. Nothing was paid."
        return d.get("note") or d.get("error", "Something went wrong.")


class Brains:
    """Tries each brain in order. One that fails sits out the rest of that customer message."""

    def __init__(self, brains: list):
        self.brains = list(brains)

    def fresh(self) -> "Brains":
        """A new copy for each customer message, so every brain gets another chance."""
        return Brains(self.brains)

    @property
    def name(self) -> str:
        return self.brains[0].name if self.brains else "none"

    def think(self, messages: list[dict], tools: list[dict]) -> dict:
        while self.brains:
            try:
                return self.brains[0].think(messages, tools)
            except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as e:
                print(f"[{self.brains[0].name} failed: {_why(e)}] trying the next one")
                self.brains.pop(0)
        raise RuntimeError("No brain could answer")


def _why(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"{e.response.status_code} {' '.join(e.response.text.split())[:200]}"
    return type(e).__name__


def from_env() -> Brains:
    brains = []
    if key := os.getenv("GEMINI_API_KEY"):
        brains.append(OnlineBrain("gemini", GEMINI_URL, key, os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")))
    if key := os.getenv("GROQ_API_KEY"):
        brains.append(OnlineBrain("groq", GROQ_URL, key, os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")))
    return Brains(brains + [SimpleBrain()])
