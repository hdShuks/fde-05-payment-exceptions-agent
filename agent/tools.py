"""Tool registry. Each tool has a JSON schema (so an LLM can call it) and a risk level.

Tools marked requires_approval never run inside the agent loop: the orchestrator turns
the call into an approval request and executes it only after a human approves.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass

from . import systems


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable[..., dict]
    requires_approval: bool = False
    moves_money: bool = False

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.parameters}


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


class Toolbox:
    def __init__(self, ledger: systems.Ledger | None = None):
        self.ledger = ledger or systems.Ledger()
        s = {"type": "string"}
        n = {"type": "number"}
        self.tools: dict[str, Tool] = {t.name: t for t in [
            Tool("get_break", "Fetch a reconciliation break by id.", _obj({"break_id": s}, ["break_id"]), self.get_break),
            Tool("lookup_payment", "Look up a payment in the core ledger by end-to-end id.", _obj({"end_to_end_id": s}, ["end_to_end_id"]), self.lookup_payment),
            Tool("get_rail_events", "Get correspondent/SWIFT events for a payment.", _obj({"end_to_end_id": s}, ["end_to_end_id"]), self.get_rail_events),
            Tool("get_chain_tx", "Get an on-chain stablecoin transaction by hash.", _obj({"tx_hash": s}, ["tx_hash"]), self.get_chain_tx),
            Tool("get_fee_schedule", "Get the standard correspondent fee for a corridor.", _obj({"corridor": s}, ["corridor"]), self.get_fee_schedule),
            Tool("search_policy", "Search bank policy for rules and limits.", _obj({"query": s}, ["query"]), self.search_policy),
            Tool("draft_client_message", "Draft (not send) a message to the client or correspondent.", _obj({"to": s, "body": s}, ["to", "body"]), self.draft_client_message),
            Tool("close_break", "Close a break as explained, with a reason code. Does not move money.", _obj({"break_id": s, "reason_code": s, "note": s}, ["break_id", "reason_code", "note"]), self.close_break, requires_approval=True),
            Tool("post_write_off", "Write off a residual amount on a break. Moves money.", _obj({"break_id": s, "amount": n, "reason_code": s}, ["break_id", "amount", "reason_code"]), self.post_write_off, requires_approval=True, moves_money=True),
            Tool("initiate_onchain_reversal", "Create a reversing stablecoin transfer for a duplicate. Moves money.", _obj({"break_id": s, "tx_hash": s, "amount": n}, ["break_id", "tx_hash", "amount"]), self.initiate_onchain_reversal, requires_approval=True, moves_money=True),
            Tool("escalate", "Escalate a case to a named team with a summary.", _obj({"team": s, "summary": s}, ["team", "summary"]), self.escalate),
        ]}

    # read-only tools
    def get_break(self, break_id: str) -> dict:
        b = systems.BREAKS.get(break_id)
        return asdict(b) if b else {"error": "not found"}

    def lookup_payment(self, end_to_end_id: str) -> dict:
        return systems.PAYMENTS.get(end_to_end_id, {"error": "not found"})

    def get_rail_events(self, end_to_end_id: str) -> dict:
        return {"events": systems.RAIL_EVENTS.get(end_to_end_id, [])}

    def get_chain_tx(self, tx_hash: str) -> dict:
        return systems.CHAIN_TXS.get(tx_hash, {"error": "not found"})

    def get_fee_schedule(self, corridor: str) -> dict:
        return {"corridor": corridor, "standard_fee": systems.FEE_SCHEDULE.get(corridor)}

    def search_policy(self, query: str) -> dict:
        q = set(re.findall(r"[a-z0-9]+", query.lower()))
        scored = sorted(((len(q & set(re.findall(r"[a-z0-9]+", t.lower()))), d, t) for d, t in systems.POLICY_SNIPPETS), reverse=True)
        return {"results": [{"doc_id": d, "text": t} for sc, d, t in scored[:2] if sc]}

    def draft_client_message(self, to: str, body: str) -> dict:
        self.ledger.messages.append({"to": to, "body": body, "status": "draft"})
        return {"status": "drafted", "note": "Drafts are never sent by the agent."}

    def escalate(self, team: str, summary: str) -> dict:
        return {"status": "escalated", "team": team}

    # approval-gated tools (only called by the orchestrator after approval)
    def close_break(self, break_id: str, reason_code: str, note: str) -> dict:
        self.ledger.postings.append({"type": "close", "break_id": break_id, "reason_code": reason_code})
        return {"status": "closed"}

    def post_write_off(self, break_id: str, amount: float, reason_code: str) -> dict:
        self.ledger.postings.append({"type": "write_off", "break_id": break_id, "amount": amount, "reason_code": reason_code})
        return {"status": "posted", "amount": amount}

    def initiate_onchain_reversal(self, break_id: str, tx_hash: str, amount: float) -> dict:
        self.ledger.postings.append({"type": "reversal", "break_id": break_id, "reverses": tx_hash, "amount": amount})
        return {"status": "reversal_submitted", "reverses": tx_hash}

    def call(self, name: str, args: dict) -> dict:
        tool = self.tools.get(name)
        if tool is None:
            return {"error": f"unknown tool {name}"}
        try:
            return tool.fn(**args)
        except TypeError as exc:
            return {"error": f"bad arguments: {exc}"}
