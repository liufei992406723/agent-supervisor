# Original main-control session

## Detailed control flow

![AS detailed control flow](assets/supervisor-flow.svg)

For a quick overview of the resident process and its two sessions, see the [runtime overview](../README.md).

A user starts a task in an existing visible controller. Register its exact
provider profile, session ID and project (normally this AS checkout). The
runtime observes Worker completion and the controller's actual readiness,
then sends the decision and any required completion recheck to that same
controller. Never create a separate controller session or replace it with
a hidden judge. A busy controller waits; a disconnected prompt must not
be sent again until its exact result is known or the owner reconciles.
Keep existing terminal history and explicit legacy batch test support.
The controller reads project/workflow evidence, decides and reports; it
does not execute development, create tasks, change permissions or bypass
required dependencies. The runtime only transports/verifies decisions and
enforces workflow acceptance gates. Distinct tasks sharing a controller
serialize its prompts; Worker sessions remain separate.

Implementation: test exact binding, busy controller, same-session completion
recheck and transport uncertainty; implement registration, native controller
transport and runtime routing; update status/entry docs and isolated tests;
run whole suite and reload AS only when safe. DSH Native is verified for
visible Worker transport; real controller round needs user retest. Codex
native queue remains separately testable, not a claimed live proof.

## Interruptions and human control

The controller may receive “pause this task”, “resume this task”, or a task
name in the same conversation. Match the verified controller profile/session
and project against the controller binding in list/show. Match a description
within that controller’s tasks; ask only if non-unique. IDs are for internal
commands, not a prerequisite for the human. Pause stops future dispatches and
normally saves the active round when it ends; cancel is terminal. Clicking the
Agent's stop button stops a model round, not the AS task. If the computer or
shared daemon is down, explicitly continuing the original task checks status,
starts the same daemon/state if stopped, and resumes only if required. Do not
register a new task, start a competing daemon, or replay an uncertain turn.

Preparation and admission are durable events. Before admission, transient
failures may retry; exhausted or permanent predispatch failures return the
reason and exact unsent instruction to the original controller. After admission,
do not equate a send attempt with delivery; verify the matching session and
request receipt. A known idle/interrupted round with missing reply still returns
a new recovery event to the controller, labeling any prior reply as historical.
If paused during a crash, retain the pause and reconcile the original in-flight
turn on resume; never claim the Worker actually stopped from pause alone.

User updates before admission invalidate a queued/stale decision and let the
controller judge again. After admission, save the update for the next controller
round instead of injecting a new Worker prompt. Real-time steering requires an
explicitly supported provider capability; the generic runtime does not claim it.

Controller snapshots carry exact admitted instruction, session/attempt/dispatch
identity, available receipt/state, error, earlier result label, workflow and
available board/evidence. They are not a complete Worker transcript. If only
partial artifacts may have been written, check actual records or ask the original
Worker to inspect them after confirmed quiescence; do not invent the completed
work or replay it blindly.

A verified terminal main-controller failure/interruption discards only the
incomplete decision, retains its original reply/report and request ID, and
retries the original controller judgment with bounded backoff (at most four
retries). No new Worker turn is admitted on that basis. Unknown controller
delivery remains passive exact-request reconciliation. When the retry limit
is reached or permissions are missing, stop and surface the obstacle; explicit
resume after resolution retains the same task. If a pending pause is revoked
before the active round ends, continue that exact round, not a new prompt.

See [recovery test matrix](recovery-test-matrix.md) for the lifecycle regression
cases and the boundary between deterministic tests and live provider checks.
