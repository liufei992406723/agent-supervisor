# AS lifecycle interruption and recovery test matrix

Principle: the process records identity, admission, delivery evidence and
state transitions. The original controller makes business decisions. The
Worker verifies existing artifacts before continuing; no historical output
proves the current round was completed.

| Scenario | Required behavior | Automated coverage |
|---|---|---|
| Connection refused before dispatch | Retry with backoff up to four times; final failure returns exact unsent instruction/error to original controller | test_dispatch_recovery |
| Permanent authentication/configuration failure | Do not blindly retry; if original controller is available, report; otherwise pause/blocked with evidence | test_dispatch_recovery |
| Worker creation outcome unknown | Never create duplicate visible Worker; verify and bind the proven identity first | test_dispatch_recovery |
| Process crashes before business prompt admission | Never use last round's receipt as current; reuse known binding; unknown session identity needs verification | test_dispatch_recovery |
| Process crashes after admission/send, response lost | Use exact dispatch ID and original session, not blind replay | test_native_recovery, test_dispatch_recovery |
| Worker keeps running after ACP disconnect | Passive observation of same turn, no duplicate work; wait for actual terminal receipt | test_native_recovery, test_original_controller |
| Worker stopped after partial edit with lost final reply | Preserve artifacts; send fresh recovery evidence; label old result historical; original Worker verifies actual progress before continuing | test_dispatch_recovery |
| Master response lost after structured decision | Retain same request and wait for exact native terminal receipt; apply once | test_original_controller, test_compact_handoff |
| Master actually interrupted after partial decision | Preserve uncommitted report; bounded retry of judgment only, never new Worker from a partial decision | test_dispatch_recovery |
| Main unavailable/permission/unknown terminal | Preserve worker result and task binding; explicit recovery if permanent, no replacement controller | test_supervisor, test_original_controller |
| User requests pause while Worker active | Save pending request, no new prompt; pause at safe boundary; if revoked, original round continues | test_cli, test_dispatch_recovery |
| Shutdown while pause is pending (Worker / main) | Preserve pause; restart same daemon and task; reconcile original round before new work | test_dispatch_recovery |
| User explicitly cancels | Stop exactly matched active turn only if adapter supports it; otherwise wait for actual stop; no resume of terminal task | test_active_cancel, adapter native tests |
| New user input before dispatch | Invalidate stale queued decision; final admission checks latest user-update sequence | test_dispatch_recovery |
| New user input during Worker | Record only, no second prompt; original controller consumes after current terminal return | test_dispatch_recovery |
| New user input during main judgment | Reject stale decision, rejudge on current evidence | test_cli, test_original_controller |
| Multiple tasks share a main | Verify binding/project/task identity; serialize same main, select by unique title/description; pause/resume only matched task | test_dispatch_recovery, test_daemon, test_original_controller |
| External dependency scheduled wake, pause/cancel | Exact one-shot event, canceled/superseded checks cannot dispatch old instruction | test_scheduled_wake |
| Invalid/late duplicate structured decision | Request ID and exact task/session validation; no repeated dispatch | test_compact_handoff, test_original_controller |
| Same Worker or project bound to another active task | Reject conflicting binding; never bypass using new DB/task | test_worker_rebind, test_cli, test_interactive_agent_choice |

## Live/provider boundary

The automated suite uses real local state, daemon/CLI paths where relevant and
controlled Agent transport fixtures. It does not claim a real network or OS
shutdown test in the user's active project. Before treating a provider as fully
qualified, run an authorized disposable real task through disconnect, actual
app stop/restart, pause/resume and interrupted partial file write. Confirm
provider-specific cancel/steer behavior; unsupported or unknown transport
capabilities must fail closed. Never test with real payments, external messages,
production code or other irreversible operations.
