# Agent Supervisor (AS)

跨 Agent、跨工作流的可恢复任务监督器。监督进程只执行会话观察、唤起、保存与调度；主控 AI 判断任务下一步，Worker 使用实际项目的规则和工具执行。工作流定义业务步骤、验收、等待条件和可选独立看板。

当前是通用发行候选版，仅含无业务数据的 `example` 工作流。Python 3.11+，标准库运行；可使用已授权的 Agent CLI、ACP 或原生桥接。

## 工作模式

### 1. AS 监督器：持续监督，主控决策

![AS 运行机制总览](docs/assets/supervisor-overview.png)

需要了解完整的登记、调度与等待流程，可参见 [主控与详细流程图](docs/main-controller.md)。

进程只观察会话、记录事实并唤起原主控；原主控读取工作流与 Worker 回执、判断下一步。Worker 负责执行。主控可按工作流宣布等待、设置下一次核查，或在证据齐备时完成任务。

### 2. 可替换工作流示例：功能开发

![通用功能开发工作流示例](docs/assets/development-workflow-example.svg)

以上是独立的工作流设计示例，可用任何项目适用的任务拆分、功能实现、验收等 Skill 和工具实现。业务流程并非 AS 内核的一部分。当前开源目录仅提供最小可运行的 \`example\` 工作流；图中完整流程及协作能力由接入的规则和获得授权的工具实现，不含任何具体项目规则、数据或依赖。

## 快速开始

从源码根目录打开 Agent 主控会话，先阅读 `AGENTS.md`。普通查询不登记任务、不启动模型。

```powershell
python -B -m agent_supervisor init --check
python -B -m agent_supervisor init
python -B -m agent_supervisor workflows
python -B -m agent_supervisor agents
python -B -m agent_supervisor status
python -B -m agent_supervisor dashboard-start
```

默认状态目录为源码同级 `<源码名>-state`；本发行版默认看板 http://127.0.0.1:18872/ 。可指定绝对外部路径 `AGENT_SUPERVISOR_OPEN_STATE` 或全局 `--state`，不要与其他发行版共用个人库。重复初始化只补缺项；`reset-config --confirm` 归档配置保留历史，迁移/归档需先预览和确认。初始化不启动模型、不安装插件、不设置权限，不复制其他环境配置。

## 选择 Agent 与启动任务

- 使用 `configure <name> --type acp --argv <JSON array>` 登记自身已授权的 Agent 命令；不在配置中保存密钥。`agents.example.json` 是结构示例，不是个人配置。
- `probe <name> --project <实际工程>` 核对能力；`sessions <name> --project <实际工程>` 精确定位原生会话。交互任务必须绑定实际原生主控，默认同 Agent Worker；可见 Worker 仅使用已核实的会话或经过验证的原生创建能力。
- 由主控获得用户明确启动授权后执行：

```text
python -B -m agent_supervisor add --register-task --project <project> --workflow example --supervisor <profile> --controller-session <exact-id> --controller-project <controller-project> --visible-worker --goal <task>
python -B -m agent_supervisor start
```

不支持直接创建可见 Worker 时，先按 [原生接入说明](docs/native-agent-adapters.md) 创建并核验原生会话，再加 `--worker-session <ID>`；不得隐式退回后台。明确批处理才使用 `--background-supervisor`。Codex 和 DSH 适配器已在原工程验证过原生能力，其他 Agent 如 Cursor、Antigravity、Claude 的可见会话自动创建等能力未验证。此发行版的自动回归使用隔离的模拟 Agent，不等于真实环境联调。

## 如何开发工作流

1. 在 `workflows/<id>/` 下添加 `workflow.json`、`WORKFLOW.md`，参照 `workflows/example/`。
2. 按 [工作流接入接口 v1](docs/workflow-interface-v1.md) 定义状态、原因、处理说明、下一步、阶段证据和可选计划唤起，以及可选进度计数。
3. 可选独立看板使用 `dashboard.kind=local-url`；该服务、代码、数据、样式、验收规则全归工作流，不属于 AS。无看板时 `kind=none`，共享任务卡仍完整显示。
4. 按 [工作流开发规范](rules/workflow-authoring.md) 写业务规则、测试与版本；全局通用规则自动继承。可选薄入口 Skill 必须声明明确触发标记。

任务指令、原主控和 Worker 的回执使用已登记快照；删除工作流不影响其他工作流或共享监督进程，但关联的在途任务必须先完成或归档。

## 任务控制

`list` / `show <ID>` / `events <ID>` / `find <query>` / `family <ID>` / `notifications` 只读；`notify <ID> <message>` 代表用户明确补充指令；`pause <ID>`、`resume <ID>`、`cancel <ID>`、`limit <ID> <rounds>` 控制单任务；`start/stop/restart/status` 控制共享监督进程，`watch --process-only` 监听进程状态。取消必须核实实际停止；不确定不能重发。只有主控经原会话提交 `report-decision` 才能决定业务状态，工作流独立看板可提交 `report-progress`（不改变总任务状态）。

其他文档：[原主控](docs/main-controller.md)、[原生 Agent](docs/native-agent-adapters.md)、[数据生命周期](docs/state-lifecycle.md)。

## 测试

```powershell
python -B -m unittest discover -s tests -v
```

在独立临时工程和状态中验证，不运行真实业务。DSH 适配器可按其说明单独执行 `node --test adapters/dsh-native/native.test.mjs`。

## 发布状态

作者：刘飞。此目录是待公开的安全候选，不包含运行状态、个人授权、公司专有工作流或密钥。作者需确认代码归属、第三方授权和开源许可证后再实际发布；尚未上传任何平台。
