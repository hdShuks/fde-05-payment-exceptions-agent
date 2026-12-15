import pytest

from agent.memory import CaseMemory
from agent.orchestrator import ApprovalError, Orchestrator, required_role
from agent.planner import PlaybookPlanner, ToolCall
from agent.tools import Toolbox


@pytest.fixture
def orch():
    return Orchestrator(PlaybookPlanner(), Toolbox(), CaseMemory())


def test_nothing_gated_runs_without_approval(orch):
    for b in ["BRK-0001", "BRK-0003", "BRK-0004"]:
        assert orch.start(b).status == "awaiting_approval"
    assert orch.toolbox.ledger.postings == []


def test_fee_explained_break_closes_after_approval(orch):
    case = orch.start("BRK-0001")
    assert case.pending.tool == "close_break" and case.pending.required_role == "team_lead"
    case = orch.decide(case.pending.approval_id, "marcus", "team_lead", True, "ok")
    assert case.status == "resolved"
    assert orch.toolbox.ledger.postings == [{"type": "close", "break_id": "BRK-0001", "reason_code": "FEE_SHA_DEDUCTION"}]


def test_write_off_residual_and_client_draft(orch):
    case = orch.start("BRK-0004")
    assert case.pending.tool == "post_write_off" and case.pending.amount == 745.0
    case = orch.decide(case.pending.approval_id, "marcus", "team_lead", True)
    assert case.status == "resolved"
    assert orch.toolbox.ledger.messages[0]["status"] == "draft"


def test_approval_limits_enforced(orch):
    case = orch.start("BRK-0003")
    req = case.pending
    assert req.required_role == "finance_controller"
    with pytest.raises(ApprovalError):
        orch.decide(req.approval_id, "marcus", "team_lead", True)
    with pytest.raises(ApprovalError):
        orch.decide(req.approval_id, "priya", "ops_analyst", True)
    assert orch.toolbox.ledger.postings == []
    case = orch.decide(req.approval_id, "dana", "finance_controller", True)
    assert case.status == "resolved" and orch.toolbox.ledger.postings[0]["type"] == "reversal"


def test_rejection_hands_back_and_is_remembered(orch):
    case = orch.start("BRK-0004")
    case = orch.decide(case.pending.approval_id, "marcus", "team_lead", False, "check FX rate first")
    assert case.status == "needs_analyst" and orch.toolbox.ledger.postings == []
    hits = orch.memory.recall("amount_mismatch", "Sunrise Agro Exports Pvt Ltd", "USD-INR")
    assert hits[0]["approved"] is False and hits[0]["note"] == "check FX rate first"


def test_memory_recall_on_similar_case(orch):
    c1 = orch.start("BRK-0001")
    orch.decide(c1.pending.approval_id, "marcus", "team_lead", True, "SHA fee")
    c2 = orch.start("BRK-0005")
    assert c2.memory_hits and c2.memory_hits[0]["reason_code"] == "FEE_SHA_DEDUCTION"


def test_timing_break_waits(orch):
    assert orch.start("BRK-0002").status == "waiting"


def test_cannot_decide_twice(orch):
    case = orch.start("BRK-0001")
    aid = case.pending.approval_id
    orch.decide(aid, "marcus", "team_lead", True)
    with pytest.raises(ApprovalError):
        orch.decide(aid, "marcus", "team_lead", True)


def test_step_budget(orch):
    class Looper:
        name = "loop"

        def next_action(self, case):
            return ToolCall("get_fee_schedule", {"corridor": "USD-EUR"})

    o = Orchestrator(Looper(), max_steps=3)
    assert o.start("BRK-0001").status == "failed"


def test_required_role():
    assert required_role("close_break", None) == "team_lead"
    assert required_role("post_write_off", 999) == "team_lead"
    assert required_role("post_write_off", 5000) == "head_of_payment_ops"
    assert required_role("post_write_off", 30000) == "finance_controller"
