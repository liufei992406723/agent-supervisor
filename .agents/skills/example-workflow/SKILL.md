---
name: example-workflow
description: Start the generic example task only when explicitly requested.
---
SUPERVISOR_TASK_ENTRY: true
WORKFLOW_ID: example

明确要求开始任务且工程、目标、Agent、原主控均核实后，按 AS 根目录 AGENTS.md 与 workflows/example/workflow.json、WORKFLOW.md 运行。使用 --workflow example；普通查询不执行登记或派发。
