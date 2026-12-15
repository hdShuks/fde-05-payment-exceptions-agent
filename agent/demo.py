"""Run every sample break end to end, simulating the human approver at the console.

python -m agent.demo            # auto-approves with the right role
python -m agent.demo --interactive
"""
from __future__ import annotations

import argparse

from . import systems
from .factory import build
from .orchestrator import ApprovalError


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interactive", action="store_true")
    args = ap.parse_args()
    orch = build()
    for break_id in systems.BREAKS:
        case = orch.start(break_id)
        print(f"\n=== {break_id} ({systems.BREAKS[break_id].break_type}) -> {case.case_id}")
        for s in case.steps:
            if s["kind"] == "tool":
                print(f"  tool  {s['tool']}({', '.join(f'{k}={v}' for k, v in s['args'].items())})")
            elif s["kind"] == "memory":
                print(f"  memory recalled {len(s['recalled'])} similar case(s)")
        while case.status == "awaiting_approval":
            req = case.pending
            print(f"  APPROVAL NEEDED [{req.required_role}] {req.tool} {req.args}\n    why: {req.rationale}")
            if args.interactive:
                ok = input("    approve? [y/N] ").strip().lower() == "y"
                role = input(f"    your role [{req.required_role}]: ").strip() or req.required_role
            else:
                ok, role = True, req.required_role
            try:
                case = orch.decide(req.approval_id, "demo-approver", role, ok, "demo decision")
            except ApprovalError as exc:
                print(f"    blocked: {exc}")
                break
            print(f"  decided: {'approved' if ok else 'rejected'} by {role}")
        print(f"  outcome: {case.status.upper()} - {case.summary}")
    print(f"\nApproval-gated actions executed (each one approved): {orch.toolbox.ledger.postings}")
    print(f"Drafted (unsent) messages: {len(orch.toolbox.ledger.messages)}")


if __name__ == "__main__":
    main()
