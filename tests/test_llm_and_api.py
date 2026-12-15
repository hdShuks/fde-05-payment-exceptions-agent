import json

import httpx
from fastapi.testclient import TestClient

from agent.orchestrator import Orchestrator
from agent.planner import LLMPlanner
from agent.tools import Toolbox


def test_llm_planner_loop_respects_approval_gate(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    script = [
        {"type": "tool_use", "id": "t1", "name": "get_break", "input": {"break_id": "BRK-0004"}},
        {"type": "tool_use", "id": "t2", "name": "post_write_off", "input": {"break_id": "BRK-0004", "amount": 745.0, "reason_code": "FX"}},
        {"type": "text", "text": "RESOLVED: residual written off after approval."},
    ]
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        return httpx.Response(200, json={"content": [script[len(calls) - 1]]})

    tb = Toolbox()
    planner = LLMPlanner([t.schema() for t in tb.tools.values()], client=httpx.Client(transport=httpx.MockTransport(handler)))
    o = Orchestrator(planner, tb)
    case = o.start("BRK-0004")
    assert case.status == "awaiting_approval" and tb.ledger.postings == []
    case = o.decide(case.pending.approval_id, "marcus", "team_lead", True)
    assert case.status == "resolved" and tb.ledger.postings[0]["amount"] == 745.0
    # the model saw the tool result for the gated call
    last_user = calls[-1]["messages"][-1]["content"][0]
    assert last_user["type"] == "tool_result" and last_user["tool_use_id"] == "t2"


def test_api_flow():
    from agent.app import app

    c = TestClient(app)
    case = c.post("/cases", json={"break_id": "BRK-0001"}).json()
    assert case["status"] == "awaiting_approval"
    pending = c.get("/approvals").json()
    aid = next(a["approval_id"] for a in pending if a["case_id"] == case["case_id"])
    assert c.post(f"/approvals/{aid}", json={"approver": "priya", "role": "ops_analyst", "approve": True}).status_code == 403
    done = c.post(f"/approvals/{aid}", json={"approver": "marcus", "role": "team_lead", "approve": True}).json()
    assert done["status"] == "resolved"
    assert c.get("/health").json()["planner"] == "playbook"
