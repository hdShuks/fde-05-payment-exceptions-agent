# Control design: why the agent cannot move money on its own

| Risk | Control in code |
|---|---|
| Agent closes or writes off a break wrongly | `close_break`, `post_write_off`, `initiate_onchain_reversal` are `requires_approval=True`. The orchestrator never calls them inside the loop; it creates an `ApprovalRequest` and stops. |
| Approver exceeds their authority | `APPROVAL_LIMITS` mirrors the write-off policy (team lead USD 1,000, Head of Payment Ops USD 25,000, Finance Controller above). `decide()` refuses an approval above the approver's limit. |
| Same approval used twice | Approval status moves from `pending` once; a second decision raises. |
| Agent loops or burns cost | `max_steps` budget; case moves to `failed` and goes to an analyst. |
| Agent emails a client | `draft_client_message` only drafts. No send tool exists. |
| LLM proposes a tool that does not exist or bad arguments | Toolbox returns an error observation; nothing executes. |
| Reviewers cannot see why | Every step stores tool, arguments, rationale and result; approvals store approver, role and comment. |
| Lessons get lost | Approved and rejected decisions are written to long-term memory and recalled for similar breaks. |

Planner choice (playbook or LLM) does not change any of these controls, because the controls live in the orchestrator.
