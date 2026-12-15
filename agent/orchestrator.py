"""Orchestrator: runs the planner loop, executes safe tools, and gates risky ones behind human approval.

Case lifecycle:
  investigating -> awaiting_approval -> (approved -> investigating -> resolved) | needs_analyst
  investigating -> resolved | escalated | waiting | needs_analyst | failed (step budget exhausted)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .memory import CaseMemory
from .planner import Finish, PlannerState, ToolCall
from .tools import Toolbox

# Write-off authority from POL-OPS-011 (fictional). Non-money actions need any approver role.
APPROVAL_LIMITS = {"team_lead": 1_000, "head_of_payment_ops": 25_000, "finance_controller": float("inf")}


class ApprovalError(Exception):
    pass


@dataclass
class ApprovalRequest:
    approval_id: str
    case_id: str
    tool: str
    args: dict
    rationale: str
    amount: float | None
    required_role: str
    status: str = "pending"
    decided_by: str | None = None
    comment: str | None = None


@dataclass
class Case:
    case_id: str
    break_id: str
    status: str = "investigating"
    steps: list[dict] = field(default_factory=list)
    state: PlannerState = field(default_factory=PlannerState)
    pending: ApprovalRequest | None = None
    summary: str = ""
    memory_hits: list[dict] = field(default_factory=list)
    executed: bool = False
    executed_summary: str = ""
    rejected: bool = False

    def log(self, kind: str, **detail) -> None:
        self.steps.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **detail})


def required_role(tool_name: str, amount: float | None) -> str:
    if amount is None:
        return "team_lead"
    for role, limit in APPROVAL_LIMITS.items():
        if amount <= limit:
            return role
    return "finance_controller"


class Orchestrator:
    def __init__(self, planner, toolbox: Toolbox | None = None, memory: CaseMemory | None = None, max_steps: int = 15):
        self.planner, self.toolbox = planner, toolbox or Toolbox()
        self.memory = memory or CaseMemory()
        self.max_steps = max_steps
        self.cases: dict[str, Case] = {}
        self.approvals: dict[str, ApprovalRequest] = {}

    def start(self, break_id: str) -> Case:
        case = Case(case_id=f"CASE-{uuid.uuid4().hex[:6]}", break_id=break_id)
        b = self.toolbox.get_break(break_id)
        if "error" not in b:
            case.memory_hits = self.memory.recall(b["break_type"], b["counterparty"], b["corridor"])
            if case.memory_hits:
                case.log("memory", recalled=case.memory_hits)
        self.cases[case.case_id] = case
        return self.run(case)

    def run(self, case: Case) -> Case:
        while case.status == "investigating":
            if len([s for s in case.steps if s["kind"] == "tool"]) >= self.max_steps:
                case.status, case.summary = "failed", "Step budget exhausted; handing to an analyst."
                break
            action = self.planner.next_action(case)
            if isinstance(action, Finish):
                case.status, case.summary = action.outcome, action.summary
                case.log("finish", outcome=action.outcome, summary=action.summary)
                break
            tool = self.toolbox.tools.get(action.name)
            if tool is None:
                self._observe(case, action, {"error": f"unknown tool {action.name}"})
                continue
            if tool.requires_approval:
                self._request_approval(case, action, tool.moves_money)
                break
            self._observe(case, action, self.toolbox.call(action.name, action.args))
        return case

    def _observe(self, case: Case, call: ToolCall, result: dict) -> None:
        key = f"tx:{call.args['tx_hash']}" if call.name == "get_chain_tx" else call.name
        case.state.obs[key] = result
        case.log("tool", tool=call.name, args=call.args, rationale=call.rationale, result=result)
        if hasattr(self.planner, "record_result") and hasattr(call, "tool_use_id"):
            self.planner.record_result(case, call.tool_use_id, result)

    def _request_approval(self, case: Case, call: ToolCall, moves_money: bool) -> None:
        amount = float(call.args.get("amount")) if moves_money and call.args.get("amount") is not None else None
        req = ApprovalRequest(approval_id=f"APR-{uuid.uuid4().hex[:6]}", case_id=case.case_id, tool=call.name, args=call.args,
                              rationale=call.rationale, amount=amount, required_role=required_role(call.name, amount))
        req._call = call  # type: ignore[attr-defined]
        self.approvals[req.approval_id] = req
        case.pending, case.status = req, "awaiting_approval"
        case.log("approval_requested", approval_id=req.approval_id, tool=call.name, args=call.args, required_role=req.required_role)

    def decide(self, approval_id: str, approver: str, role: str, approve: bool, comment: str = "") -> Case:
        req = self.approvals.get(approval_id)
        if req is None or req.status != "pending":
            raise ApprovalError("no pending approval with that id")
        if role not in APPROVAL_LIMITS:
            raise ApprovalError(f"role '{role}' cannot approve")
        if approve and req.amount is not None and req.amount > APPROVAL_LIMITS[role]:
            raise ApprovalError(f"{role} limit is {APPROVAL_LIMITS[role]:,.0f}; {req.required_role} must approve {req.amount:,.2f}")
        case = self.cases[req.case_id]
        b = case.state.obs.get("get_break", {})
        req.status, req.decided_by, req.comment = ("approved" if approve else "rejected"), approver, comment
        case.log("approval_decided", approval_id=approval_id, approver=approver, role=role, approved=approve, comment=comment)
        self.memory.remember(b.get("break_type", ""), b.get("counterparty", ""), b.get("corridor", ""), req.tool,
                             req.args.get("reason_code", req.tool), approve, comment)
        case.pending = None
        call = req._call  # type: ignore[attr-defined]
        if approve:
            result = self.toolbox.call(req.tool, req.args)
            self._observe(case, call, result)
            case.executed = True
            case.executed_summary = f"{req.tool} executed after approval by {approver} ({role}): {call.rationale}"
        else:
            case.rejected = True
            self._observe(case, call, {"status": "rejected_by_approver", "comment": comment})
        case.status = "investigating"
        return self.run(case)
