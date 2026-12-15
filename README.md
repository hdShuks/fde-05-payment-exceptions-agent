# Payment Exceptions Agent (Agentic Workflow with Human Approvals)

> FDE portfolio project 5 of 7. An AI workflow with tool calling, memory, orchestration and human approvals, applied to the reconciliation breaks found in discovery (Project 1) and produced by the integration hub (Project 3).

**Client (fictional):** Larkspur Bank, Payment Operations.

**The problem:** analysts spend most of each break on the same investigation steps: look up the payment, check the correspondent's events, compare fees, read the policy, then decide. The decision itself is quick. Leadership wants an agent to do the legwork, but Compliance's condition is firm: **nothing that closes a break or moves money happens without the right human approver.**

All data is fictional; bank systems are mocks in `agent/systems.py`.

## Demo

```bash
pip install -r requirements.txt
python -m agent.demo                # auto-approves with the required role
python -m agent.demo --interactive  # you play the approver
```

Excerpt:

```
=== BRK-0003 (duplicate_onchain)
  tool  lookup_payment(end_to_end_id=E2E-7003)
  tool  get_chain_tx(tx_hash=0xaa11)
  tool  get_chain_tx(tx_hash=0xbb22)
  tool  search_policy(query=mistaken stablecoin transfer reversing transfer)
  APPROVAL NEEDED [finance_controller] initiate_onchain_reversal {'tx_hash': '0xbb22', 'amount': 250000.0}
    why: Two identical transfers with the same memo; reverse the later one per OPS-DA-001.
=== BRK-0004 (amount_mismatch)
  memory recalled 1 similar case(s)
  APPROVAL NEEDED [team_lead] post_write_off {'amount': 745.0, 'reason_code': 'FX_OR_FEE_RESIDUAL'}
```

## Architecture

```mermaid
flowchart TD
    B[Break from recon] --> O[Orchestrator]
    M[(Long-term memory: past approved / rejected resolutions)] -->|recall similar| O
    O <--> P{Planner}
    P -->|default| PB[Playbook planner: deterministic per break type]
    P -->|opt-in| LLM[LLM planner: Messages API tool-use loop]
    O --> T[Toolbox: JSON-schema tools]
    T --> R[Read tools: ledger, rail events, chain tx, fees, policy search]
    T --> D[Draft-only: client / correspondent messages]
    T -.->|requires_approval| G[Approval gate]
    G --> H[Human approver via API or CLI, role limits from write-off policy]
    H -->|approved| X[Execute: close, write-off, on-chain reversal]
    H -->|rejected| N[Hand back to analyst]
    X --> M
    N --> M
```

| Capability | Implementation |
|---|---|
| Tool calling | `agent/tools.py`: 11 tools with JSON schemas usable by an LLM; risk flags per tool |
| Memory | Working memory per case (planner scratchpad, full step log) and long-term SQLite memory of decisions (`agent/memory.py`) |
| Orchestration | State machine with step budget, unknown-tool handling, pause and resume around approvals (`agent/orchestrator.py`) |
| Human approvals | Approval requests with required role from policy limits; maker cannot exceed authority; one decision per request |
| Swappable brains | Playbook planner (offline, testable) or LLM planner (set `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`) behind one interface |

Control reasoning: [docs/control-design.md](docs/control-design.md).

## API

```bash
uvicorn agent.app:app --reload
curl -s -X POST localhost:8000/cases -H 'Content-Type: application/json' -d '{"break_id":"BRK-0004"}'
curl -s localhost:8000/approvals
curl -s -X POST localhost:8000/approvals/<id> -H 'Content-Type: application/json' \
  -d '{"approver":"marcus","role":"team_lead","approve":true,"comment":"fee confirmed"}'
```

## Tests

```bash
pytest -q   # 12 tests: no gated action without approval, limits, rejection, memory recall, step budget, LLM loop, API
```

The LLM test scripts a model that tries to write off money in its second turn and proves the orchestrator pauses for approval and returns the tool result to the model only after a human decides.

## Part of a 7-project FDE portfolio
Uses the break taxonomy from Project 1, the break data shape from Project 3 and the policy content from Project 4. Project 6 shows how to evaluate agents like this one.
