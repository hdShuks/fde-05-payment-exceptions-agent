"""Planners decide the next step. Two interchangeable implementations:

- PlaybookPlanner: deterministic playbooks per break type. Runs offline and is fully testable.
- LLMPlanner: an LLM chooses tools through the Messages API tool-use loop.

Both only *propose* actions. The orchestrator enforces approvals and limits.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)


@dataclass
class ToolCall:
    name: str
    args: dict
    rationale: str = ""


@dataclass
class Finish:
    outcome: str          # resolved | escalated | waiting | needs_analyst
    summary: str


@dataclass
class PlannerState:
    """Scratchpad the planner owns on each case (working memory)."""

    obs: dict = field(default_factory=dict)
    llm_messages: list = field(default_factory=list)


class PlaybookPlanner:
    name = "playbook"

    def next_action(self, case) -> ToolCall | Finish:
        o = case.state.obs
        b = o.get("get_break")
        if b is None:
            return ToolCall("get_break", {"break_id": case.break_id}, "Start by reading the break.")
        if "error" in b:
            return Finish("needs_analyst", f"Break {case.break_id} not found.")
        if "lookup_payment" not in o:
            return ToolCall("lookup_payment", {"end_to_end_id": b["end_to_end_id"]}, "Check the core ledger record.")
        if case.rejected:
            return Finish("needs_analyst", "The proposed action was rejected by the approver; handing back to an analyst with the investigation notes.")
        playbook = getattr(self, f"_{b['break_type']}", None)
        if playbook is None:
            return ToolCall("escalate", {"team": "Payment Ops Investigations", "summary": f"No playbook for {b['break_type']}"}) \
                if "escalate" not in o else Finish("escalated", "Escalated: no playbook for this break type.")
        return playbook(case, b, o)

    def _amount_mismatch(self, case, b, o):
        if "get_rail_events" not in o:
            return ToolCall("get_rail_events", {"end_to_end_id": b["end_to_end_id"]}, "See what the correspondent reported.")
        if "get_fee_schedule" not in o:
            return ToolCall("get_fee_schedule", {"corridor": b["corridor"]}, "Compare with the standard fee.")
        if "search_policy" not in o:
            return ToolCall("search_policy", {"query": "SHA fees deducted amount mismatch write-off limit"}, "Check what policy allows.")
        fees = sum(e.get("fees_deducted", 0) for e in o["get_rail_events"]["events"])
        residual = round(b["core_amount"] - (b["other_amount"] or 0) - fees, 2)
        o["residual"] = residual
        if case.executed:
            if "draft_client_message" not in o and residual > 0:
                return ToolCall("draft_client_message", {"to": b["counterparty"], "body":
                                f"We received {b['other_amount']:,.2f} against {b['core_amount']:,.2f} for payment {b['end_to_end_id']}. "
                                f"After a {fees:,.2f} correspondent fee a residual of {residual:,.2f} remains, which we have written off."}, "Tell the client what happened.")
            return Finish("resolved", case.executed_summary)
        if abs(residual) <= 0.01 and o["lookup_payment"].get("charge_option") == "SHA":
            return ToolCall("close_break", {"break_id": b["break_id"], "reason_code": "FEE_SHA_DEDUCTION",
                                            "note": f"Difference equals correspondent fee {fees:,.2f} under SHA (OPS-PAY-007)."},
                            "Fully explained by the SHA fee.")
        if 0 < residual <= 25_000:
            return ToolCall("post_write_off", {"break_id": b["break_id"], "amount": residual, "reason_code": "FX_OR_FEE_RESIDUAL"},
                            f"Residual {residual:,.2f} after fees; within write-off policy POL-OPS-011 for the right approver.")
        if "escalate" not in o:
            return ToolCall("escalate", {"team": "Payment Ops Investigations", "summary": f"Unexplained residual {residual:,.2f}"})
        return Finish("escalated", f"Residual {residual:,.2f} is outside write-off limits; escalated.")

    def _missing_on_rail(self, case, b, o):
        if "get_rail_events" not in o:
            return ToolCall("get_rail_events", {"end_to_end_id": b["end_to_end_id"]}, "Has the correspondent acknowledged it?")
        if not o["get_rail_events"]["events"] and b["age_days"] <= 2:
            return Finish("waiting", "Submitted before a weekend with no correspondent events yet. Classed as a timing break; recheck next business day.")
        if "draft_client_message" not in o:
            return ToolCall("draft_client_message", {"to": "Correspondent bank (MT199 inquiry)", "body":
                            f"Please confirm status of payment {b['end_to_end_id']} for {b['core_amount']:,.2f} {b['currency']}."}, "Ask the correspondent.")
        if "escalate" not in o:
            return ToolCall("escalate", {"team": "Payment Ops Investigations", "summary": "No rail confirmation after 2 business days"})
        return Finish("escalated", "Inquiry drafted and case escalated.")

    def _duplicate_onchain(self, case, b, o):
        hashes = o["lookup_payment"].get("tx_hashes", [])
        for h in hashes:
            if f"tx:{h}" not in o:
                return ToolCall("get_chain_tx", {"tx_hash": h}, "Inspect each on-chain transfer.")
        if "search_policy" not in o:
            return ToolCall("search_policy", {"query": "mistaken stablecoin transfer reversing transfer"}, "Check the reversal procedure.")
        if case.executed:
            if "draft_client_message" not in o:
                return ToolCall("draft_client_message", {"to": b["counterparty"], "body":
                                f"A duplicate transfer was sent for payment {b['end_to_end_id']}. A reversing transfer has been submitted."}, "Inform the client.")
            return Finish("resolved", case.executed_summary)
        txs = [o[f"tx:{h}"] for h in hashes]
        if len(txs) >= 2 and len({(t["memo"], t["amount"]) for t in txs}) == 1:
            return ToolCall("initiate_onchain_reversal", {"break_id": b["break_id"], "tx_hash": hashes[-1], "amount": txs[-1]["amount"]},
                            "Two identical transfers with the same memo; reverse the later one per OPS-DA-001.")
        return ToolCall("escalate", {"team": "Digital Assets Ops", "summary": "Transfers differ; manual review"}) if "escalate" not in o \
            else Finish("escalated", "Escalated to Digital Assets Ops.")


SYSTEM_PROMPT = """You are a payment-operations agent at Larkspur Bank (fictional). Investigate the reconciliation break using the tools.
Rules: investigate before acting; cite policy for any proposed action; actions that close breaks or move money
will be sent to a human approver automatically; never invent data; when done, reply with a short summary
starting with one of RESOLVED, ESCALATED, WAITING or NEEDS_ANALYST."""


class LLMPlanner:
    """Tool-use loop against the Anthropic Messages API (opt-in via ANTHROPIC_API_KEY and ANTHROPIC_MODEL)."""

    name = "llm"

    def __init__(self, tools: list[dict], client: httpx.Client | None = None):
        self.tools = tools
        self.client = client or httpx.Client(timeout=60)
        self.model = os.environ["ANTHROPIC_MODEL"]
        self.key = os.environ["ANTHROPIC_API_KEY"]

    def _messages(self, case) -> list:
        msgs = case.state.llm_messages
        if not msgs:
            memo = json.dumps(case.memory_hits) if case.memory_hits else "none"
            msgs.append({"role": "user", "content": f"Work break {case.break_id}. Similar approved past cases: {memo}"})
        return msgs

    def record_result(self, case, tool_use_id: str, result: dict) -> None:
        case.state.llm_messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": json.dumps(result)}]})

    def next_action(self, case) -> ToolCall | Finish:
        msgs = self._messages(case)
        r = self.client.post("https://api.anthropic.com/v1/messages",
                             headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                             json={"model": self.model, "max_tokens": 1024, "system": SYSTEM_PROMPT, "tools": self.tools, "messages": msgs})
        r.raise_for_status()
        data = r.json()
        msgs.append({"role": "assistant", "content": data["content"]})
        for block in data["content"]:
            if block.get("type") == "tool_use":
                call = ToolCall(block["name"], block.get("input", {}), "llm")
                call.tool_use_id = block["id"]  # type: ignore[attr-defined]
                return call
        text = " ".join(b.get("text", "") for b in data["content"]).strip()
        outcome = next((w.lower() for w in ("RESOLVED", "ESCALATED", "WAITING", "NEEDS_ANALYST") if text.upper().startswith(w)), "needs_analyst")
        return Finish(outcome, text)
