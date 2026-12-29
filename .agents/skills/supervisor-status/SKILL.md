---
name: supervisor-status
description: Read the shared supervisor task and process status without registering, starting or changing any task.
---

# Read-only supervisor query

Read the project AGENTS.md. This is a functional Skill, not a task-launch entry. From the supervisor root query the same default state using status, list, show ID, events ID or notifications. The dashboard address is http://127.0.0.1:18872/. Do not execute add, start, notify, resume, or other state-changing operations in response to a question, pasted link, Skill invocation, or newly opened conversation. Match task ID or project/goal; ask only if multiple ambiguous results. Report actual status and evidence. If the user explicitly asks to launch a new task, use the appropriate marked task-entry workflow Skill instead.

## Natural language board requests
- "给我进程看板" / "打开进程看板": use dashboard-status to verify the shared default state and return http://127.0.0.1:18872/ directly. If the board service is absent and the user explicitly asked to open it, dashboard-start starts only the board; never start the supervisor or register a task to answer this request.
- "给我 XXX 任务的任务看板": resolve the unique task with list/show, then use its returned board_url. A supervisor-relative URL is resolved against http://127.0.0.1:18872; a local URL is used as declared by the workflow. If absent, return the shared board link and verified task name/ID. Check reachability before claiming a board is running; never invent a URL or launch an unrelated service. If ambiguous, ask which task. No task state changes.


- Use find <actual ticket/name> then family <ID> to locate the original task and all linked follow-ups from any conversation. Show the specific ID and status; don't create a task on a search.
