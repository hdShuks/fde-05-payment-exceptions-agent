"""HTTP API for the agent: start cases, list pending approvals, decide them."""
from __future__ import annotations

import os
from dataclasses import asdict

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .factory import build
from .orchestrator import ApprovalError

app = FastAPI(title="Larkspur Payment Exceptions Agent (demo)", version="0.1.0")
orch = build(os.getenv("AGENT_MEMORY_DB", ":memory:"))


def _case(c):
    d = asdict(c)
    d.pop("state", None)
    return d


class StartCase(BaseModel):
    break_id: str


class DecisionIn(BaseModel):
    approver: str = Field(min_length=2)
    role: str
    approve: bool
    comment: str = Field("", max_length=500)


@app.post("/cases")
def start_case(body: StartCase):
    return _case(orch.start(body.break_id))


@app.get("/cases/{case_id}")
def get_case(case_id: str):
    c = orch.cases.get(case_id)
    if not c:
        raise HTTPException(404, "case not found")
    return _case(c)


@app.get("/approvals")
def approvals():
    return [{k: v for k, v in asdict(a).items()} for a in orch.approvals.values() if a.status == "pending"]


@app.post("/approvals/{approval_id}")
def decide(approval_id: str, body: DecisionIn):
    try:
        return _case(orch.decide(approval_id, body.approver, body.role, body.approve, body.comment))
    except ApprovalError as exc:
        raise HTTPException(403, str(exc))


@app.get("/health")
def health():
    return {"status": "ok", "planner": orch.planner.name}
