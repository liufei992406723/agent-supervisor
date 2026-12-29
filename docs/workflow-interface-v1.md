# Agent Supervisor · Workflow Interface v1

## Ownership

The supervisor owns process health, scheduling, task identity, lifecycle, duration,
agent/session IDs, retries, and supervision decisions. The workflow owns business
steps, evidence requirements, acceptance standards and any dedicated business board.
The shared dashboard never reads the workflow's board JSON to render a task card.
Do not depend on a particular workflow, business system, project tool or agent.

## Workflow registration (workflow.json)

New workflows MUST declare interface_version=1; old registered snapshots without
this field are read as legacy, never rewritten. New task registration rejects
missing or unsupported versions explicitly.

```json
{
  "id": "research",
  "name": "Research workflow",
  "version": "1.0",
  "interface_version": 1,
  "documents": ["WORKFLOW.md"],
  "stages": [{"id": "research", "description": "Investigate and verify sources"}],
  "dashboard": {"kind": "none"}
}
```

- id/name/version/documents/stages: stable identity and workflow-owned requirements.
  Stage IDs are arbitrary, unique, and not interpreted as fixed business phases by
  the supervisor. completion_review is optional.
- dashboard is required for v1. {"kind":"none"} means no separate board;
  the task card still works. No placeholder link or blank content.
- {"kind":"local-url","url":"http://127.0.0.1:18880/tasks/{task_id}"} is a workflow-owned
  local dashboard. The workflow owns its content, server and lifecycle. The
  supervisor only resolves the verified task ID and renders a click-to-open link.
  Only loopback HTTP with an explicit port and exactly one {task_id} substitution
  is accepted. The shared supervisor does not start or fetch that URL.
- list/show expose board_url (null or validated local URL).
  Clients do not infer it from workflow names, file names, or stages.

## Supervisor decision (JSON)

The status is not a workflow-controlled DB write. The supervisor judges available
facts, returns an action, and the runtime validates and maps it to lifecycle state.

```json
{
  "action": "blocked",
  "reason": "The required resource is not available.",
  "prompt": "",
  "evidence": {"research": "Verified source A."},
  "status_report": {
    "summary": "Waiting for resource",
    "handled": "Checked the available sources; resource absent.",
    "next_step": "Resume when the resource is provided."
  }
}
```

| Field | Requirement |
|---|---|
| action | Required: continue / wait / blocked / complete; runtime maps to queued / waiting / blocked / complete. |
| reason | Required, nonblank factual reason; detail, not a pasted task or log. |
| status_report.summary | Required v1, positive length, max 120 characters; one concise status sentence. |
| status_report.handled | Required v1 string, max 240 characters; actual action taken, empty if none. |
| status_report.next_step | Required v1 string, max 240 characters; next action or unblock condition, empty if none. |
| evidence | Map of declared stage IDs to verified evidence; completion requires every declared stage plus any independent review/adapter gate. This is evidence, not a progress percentage. |
| prompt | Required nonblank when action=continue; actual next-round worker instruction. |

Missing/malformed v1 reports are rejected by check_decision and follow bounded
JSON repair/retry; a report cannot override completion gates or runtime status.
No invented handling, root cause, dates or follow-up. If status changes, do not
show a prior report as current: match the recorded decision action and reason
against runtime status. For legacy/initial/runtime-only states, show a generic
status plus the actual applicable reason; unknown handled/next_step are omitted.
When a gate replaces a decision, derive a new truthful report from that gate.

### Dedicated board lifecycle projection

AS owns `status`, `requested`, and `reason`. A workflow-owned board reads the task via `show` and uses the lifecycle with `status_report`; never writes AS task status from the workflow board.
`cancelled` is terminal; `requested=cancel` before terminal confirmation is
only pending stop/verification, never cancelled or completed. Preserve recorded
business items, evidence and timing; do not write AS control state back into
workflow history. A custom workflow-owned board must consume the current AS
lifecycle (available in `show <task_id>`); unknown or absent lifecycle data
must degrade to a truthful unknown/last-recorded state, not inferred completion
or active execution. Existing workflows without a dedicated board need no adapter.

## Shared dashboard information priority

1. On collapsed card: short task title, authoritative task state, workflow name
   and last update, plus optional board link and valid task actions.
2. Expanded: status summary, factual reason, handled, next step; long reasons
   fold; elapsed time and last update are grouped separately.
3. Folded: original instruction, technical identity (project/agents/session/
   attempts/retry), supervision-stage evidence, recent records. Global process
   details and shared process controls belong to the shared process panel only.
4. No duplicate business work-item lists. A workflow-specific board is the place
   for requirements, items, review, bugs and other business information.
5. State and controls are visually distinct; disabled buttons retain readable
   text and a dashed border. Refresh retains per-tab expansion state.

## Verification when adding a workflow

- Load manifest; reject unsupported interface or malformed dashboard URL.
- Test a workflow with different stage IDs and no dedicated board.
- Test a local-url board link with the actual generated task ID.
- Test missing report fields, stale reports, completion gate, and state transitions.
- Confirm shared dashboard remains readable without any workflow-specific fields.
- Keep workflow business data and its rendering in the workflow, not this core.

Display-only report normalization: the supervisor retains the complete raw decision event. A report with exactly the required string fields may be compacted with an ellipsis to fit the declared display limits before strict validation. Missing fields, invalid types, empty summary, unsupported action, missing stage evidence and incorrect completion are never repaired or accepted by this normalization. Actual reason/evidence remain unmodified. If validation still fails, the one format retry reports the actual rejected field.

## Optional work-item progress summary

A workflow may publish counts through AS `report-progress <task_id> --counts <JSON>`. Required keys: done, doing, todo, blocked; cancelled optional. Values must be non-negative integers. The supervisor displays the counts and report time separately from task lifecycle and from follow-up task counts. No report means omit the work-item summary. The shared dashboard reads only the published counts, never workflow-specific schemas. Progress counts are not a substitute for evidence or final judgment.


## 通用一次性计划核查

合法的原主控判断可以附加可选字段：{"action":"wait|blocked",...,"wake":{"delay_seconds":300,"instruction":"届时由原主控核查的完整指令"}}。delay_seconds 必须为 1..604800 的整数；instruction 为非空文本、最多 2000 字符；省略或 null 是人工等待。continue/complete 不得含有非空 wake。只有已绑定原主控的任务允许计划核查。

    if validated_decision.wake:
        persist_once(task_id, wake_id, wake_at, instruction)  # 与本轮判断同事务
    if due and task_not_paused_or_cancelled:
        admit_same_original_controller_once(wake_id)
        deliver_verbatim_instruction_and_current_context()
    # 主控重新判断；业务核查及后续动作由主控决定。
    # 不自动重复。需要下一次检查，必须重新提交 wake。

调度层只核实时间、任务及原会话、派发身份和真实回执。它不执行计划文本、不调用外部业务工具、不直接启动 Worker。保存 wake_at、wake_id、wake_instruction、wake_started_at；时间已到但未派发与回执已确认是不同状态。原主控繁忙或已有在途指令则等待，连接中断只核实原派发，不重发。暂停保留但暂停触发；取消、正式结束、明确新用户指令/手动恢复等待任务取消旧计划。已启动核查的回执恢复沿用同一编号。未核实旧执行回合继续保留工程占用，不因计划检查获准重新派发或完成。普通查询不触发检查。

## Common runtime rules

Every new workflow automatically receives the same pinned `common_rules` at registration: `rules/information.md`, `rules/execution.md`, `rules/task-routing.md`. Worker, original controller, and completion reviewer must follow them. Do not copy them into the manifest or workflow body. The authoring guide is for maintenance only, not task execution. Workflows add business stages, evidence, optional board and stricter applicable requirements; no development stages, QA sealing, project-specific tools or check interval are required by the generic runtime. Existing registered snapshots remain unchanged.

## Optional execution policy

`execution_policy` is optional (`normal` by default), or `no-external-communication`. `--test-behavior-only` is valid only for the latter and only when expressly chosen by the user; otherwise both configured agents must have operator-verified `test_isolated`. Neither flag is an OS sandbox. Both modes require the declared restrictions; unknown values are rejected.

## Isolation and integration

All workflow code, files, optional UI, assets and tests stay under `workflows/<id>/` (or a separately installed service). The workflow may publish `report-progress` and read `show`; the original controller alone submits `report-decision`. A board owns its loopback server; core never imports its code. Remove the whole workflow directory and the core remains usable. A registered task retains its snapshot; deleting referenced source files may prevent its continuation, so finish or archive those tasks first.
