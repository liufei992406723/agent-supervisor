# Original main-control session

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
