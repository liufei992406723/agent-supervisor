# Agent Supervisor 入口

**首要监督入口：新交互任务必须绑定本次原生主控会话 ID 和工程。** 使用 sessions <原生Agent> --project <本主控工程> 只读确认：已知自身 ID 则精确核验；从当前正在执行的主控内调用时，只有唯一确认运行的该工程原生会话才可作为候选，多个或无可靠候选就询问用户，绝不猜测。--supervisor 用原主控原生配置，--controller-session 和 --controller-project 必填。禁止以 dsh-judge/Codex 后台会话代替主控；只为明确批处理/旧测试保留 --background-supervisor。

本工程是独立、通用任务监督壳。进入此工程的任意会话默认是普通主控/查询会话，不等于任务；本工程自身开发按用户直接授权进行，不用监督器递归监督自身。

## 主动触发（强制）
- 新登记任务默认独立 (`--kind primary` 或省略 kind)，即使同一单号、标题、工程、工作流或以前取消过也不自动归属。只有用户明确要求将本次工作归入指定旧任务并核实唯一 ID 时，才允许 `--parent-task <ID> --kind bug|change|followup --confirm-parent`。单号相同不是确认。继续已有未结束任务使用原 ID，不新登记。重测默认独立；若已有活跃任务，不绕过工程独占。此登记限制优先于旧工作流快照中的关联说明。
- 核心规则：**只有用户明确要求启动或登记新任务，才允许执行 `add --register-task`**。打开/关闭/切换会话、提问、查看任务进度、看板、读取状态、调用任意其他 Skill 均不创建任务或派发工作。
- 工作流启动 Skill 必须在正文显式声明 `SUPERVISOR_TASK_ENTRY: true` 和唯一 `WORKFLOW_ID: <id>`。这表示该 Skill **具备**登记能力，不表示调用即开始任务。无标识的功能 Skill 不登记。
- 用户明确请求新任务时，先确定目标工程、任务目标、工作流与已配置 worker/supervisor。已有活动任务必须续做/查询，不重复登记同工程。只有确认是启动请求才执行 `add --register-task`，成功后按授权调用 `start`；读状态只用 `status/list/show/events/notifications`，不启动进程，不调用模型。用户明确修改已有任务要求才 `notify <id>`，普通询问不是更新。
- 启动回执必须读回实际任务及执行状态：显示工程、任务 ID 和对应工作流看板链接；区分已登记待执行、已派发运行、被拒绝或卡住未启动 Worker。明确报告 Worker 是已绑定的可见会话还是独立后台会话，不能用后台 ID 冒充原生窗口。已登记且后台监督进程已运行时，主控本轮回复结束不意味着任务停止。登记前未满足前置条件，明确回复“尚未登记、未启动 Worker”、具体原因和重新启动所需操作；未真正建立可核验的监控时，不承诺主控回复结束后自动侦测权限或其他条件变化，要求用户再次发出继续指令。不另造失败任务卡。用户明确要求启动后，若检查前置条件发现不能登记且尚未调用 add，则使用 launch-failed --confirm-start --project <实际工程或待确认> --workflow <工作流> --goal <任务简名> --reason <真实未启动原因> 记录一次独立启动失败；add 自身失败会自动记录，不再重复记录。普通查询和未授权启动不登记启动失败。启动记录不创建任务、不执行模型、不算活跃状态。普通轮询不逐轮打扰用户。
- 所有主控会话默认共用源码同级的 `<源码名>-state` 及看板 http://127.0.0.1:18872/。独立发行版使用 AGENT_SUPERVISOR_OPEN_STATE 或同一绝对 --state；不默认读取其他发行版的库。普通查询不启动模型。

## 运行与工作流
- 阅读 README.md；目标工程的实际工作由独立 Worker 完成。工作流通过 `workflows/<id>/workflow.json` 与 `WORKFLOW.md` 声明，启动必须明确指定 `--workflow`。不把业务规则塞入通用内核。
- Agent 适配由本地配置明确选择。先 workflows、agents、probe 核对；不假定厂商命令存在，不自动安装、更改权限或读取密钥。
- start 启动共享后台，status 查询，watch --process-only 监听退出/异常/实例变化；list、show、events、notifications 只读详情，notify 补充用户明确指令，pause/resume/cancel 控制任务，limit 可延长单任务续做轮数。stop/restart 控制同一已确认状态目录的监督进程，等待在途工作保存。电脑重启后 start 复用记录。
- uncertain 不盲重发；先核实实际会话无在途指令再 reconcile。禁止另开进程或 state 绕过目标工程独占。
- 目标工程 AGENTS.md 与 Skill 由 worker 使用，缺失如实报告；监督器不能默认修改目标工程规则和团队 Skill。
- 只有工作流声明的阶段证据和独立复查满足才完成，不能因一轮结束或看板绿而宣称全部完成。
- 工作流可声明 `execution_policy: no-external-communication`。默认需操作者核实两端工具限制后配置 `--test-isolated`；仅在用户明确授权行为约束模式时使用 `--test-behavior-only`，不改变工具权限、不声称 OS 隔离。两种模式均禁止未经授权的外部通讯、记录写入、付费和提交推送。工作流自有看板、接口和数据不得写入核心。
- README 解释任务管理和 GUI 控制，单任务暂停/恢复不改变其他任务；停止/重启共享进程影响同一状态下所有任务。看板停止不等于监督器停止。

- 若用户要求原生可见 worker，或明确说“用某工程的某个窗口/会话开始任务”，视为指定已有可见会话；必须先核实并绑定该会话 ID。仅在用户明确要求自动新建可见会话、且所选适配器握手明确返回 asNativeVisible、asNativeCreate、asPromptEnabled 时，才允许 add --register-task --visible-worker 而不指定会话 ID；运行前再次核验能力。 若适配器只能绑定已有可见会话、但当前主控本身提供经验证的原生 Desktop 会话创建工具，可在用户授权新建 Worker 时由主控先按 [原生 Agent 接入说明](docs/native-agent-adapters.md#caller-mediated-native-creation) 创建一个无业务 ACK 会话，核实真实 ID/工程/回执后用 --visible-worker --worker-session <ID> 登记。AS 不冒充创建者；正式业务只由监督进程派发；创建结果不确定不得重试。否则找不到唯一受支持的空闲原生会话 ID 就说明无法绑定并暂停登记，不能静默使用新建后台 ACP 会话。只有用户明确改为后台会话才允许新建。当前 ACP 不保证原生窗口登记；用户可明确指定已有原生可见的空闲会话 ID，用 add --register-task --visible-worker --worker-session <id>。先按 ACP session/list 核对同一工程，不重复接管已登记会话，不支持则明确停止。自动为每个 Agent 创建原生可见会话需要该厂商正式可见会话 API，未实现的不能假称支持；不修改桌面内部 workspace.json，不使用未经授权的桌面网关凭证。


## 新建、修改或移植工作流（强制）

当用户要求 AS 开发工作流（不是执行某个现有业务任务）时，先读取
[工作流开发规范](rules/workflow-authoring.md) 和 [工作流接入接口](docs/workflow-interface-v1.md)。
按规范设计、实现、隔离验收、管理版本；原有业务工作流不因新增工作流被修改。
日常使用某个既有工作流不必加载作者规范，不用监督器递归开发自身。

## Workflow interface — mandatory for new workflows

Read [docs/workflow-interface-v1.md](docs/workflow-interface-v1.md) before creating
or updating a workflow. New workflow manifests declare interface_version=1 and
an explicit dashboard.kind (none or local-url). The workflow owns its board;
the supervisor owns lifecycle and checks the required structured
status_report fields. Workflow owns business logic, its board and acceptance.
Never add project-/workflow-specific display fields to the shared task card.
Use list/show board_url rather than guessing its URL. Update the version on
changes; keep registered snapshots intact. If a workflow does not have a
dedicated board, display only the shared task card.


## 通用规则（所有业务与会话）

- [信息表达](rules/information.md)：所有人读信息和看板。
- [执行与核验](rules/execution.md)：验证、权限、安全、等待及任务记录。
- [任务归属](rules/task-routing.md)：原任务、后续 Bug/变更与新会话匹配。先匹配再注册，查询永不启动。
- 主控进入任何工作流前先遵守上述规则；查询仍只读。
- **自动继承**：所有工作流（包括自定义）由 loader 自动将 information.md、execution.md、task-routing.md 固定为 common_rules；主控、Worker、最终复核都遵守，不需在 WORKFLOW.md/Skill 中复制。具体业务标准与更严格约束由对应工作流补充。AGENTS 与接口规定监督启动/生命周期，workflow-authoring.md 仅用于新增/维护工作流，不是业务执行规则。具体业务验收、截止条件、工时、团队协作与检查节奏均属于工作流，不是其他工作流的必需条件。旧快照不改写。

## 用户要求初始化、重初始化或清除配置

查看 [初始化和数据目录](docs/state-lifecycle.md)。自然语言只是入口：先执行
init --check 核对真实状态目录，普通/重复初始化使用 init，缺项才补；
迁移和清配置先查实影响，征得明确确认后才使用相应 --confirm。
不要手动清空 SQLite、复制别人的配置、自动变更授权或启动模型。

- 已有任务换绑原生可见 Worker：用户明确要求且选定同工程空闲会话后，先执行 pause <ID>，等待当前轮正常保存并确认 paused（previous 不为 uncertain/complete/cancelled）。使用 bind-worker <ID> --worker-session <原生会话ID> --confirm；读回新绑定后，用户明确继续才 resume。旧任务 ID、看板、轮次、原工作流快照及历史证据不重置；不能用后台会话冒充原生窗口，不能自动覆盖或引入第二个 Worker。此能力需当前运行进程加载新版代码。


## Agent selection for new interactive tasks (mandatory)

- Resolve the exact original controller session and its configured native profile first. Default Worker = that same profile (omit --worker; --supervisor is the original controller). Choose the Agent before checking capabilities. Never prefer another installed provider because its native-create/permission/transport support appears easier.
- A different Worker profile/provider requires the user's explicit choice for this task, then --worker <chosen-profile> --confirm-mixed-agent. Different aliases are different profiles; do not assume that they represent the same permission boundary.
- The default Worker is visible. If the selected same-agent native adapter cannot create, use its verified official Desktop creator or verify/bind a user-selected existing visible session; if neither works, report that it cannot start. Do not switch providers, silently select a hidden Worker, or substitute a judge. A hidden Worker requires the user's explicit choice and --background-worker, not merely omission of --visible-worker.
- These registration checks do not change existing tasks, rebind profiles, or explicitly selected background batch fixtures. No global provider priority.

## Native worker default

If the user explicitly starts a task without naming an execution session, default to a native visible worker. Use `--visible-worker` without a session ID only for verified adapter-native creation; alternatively, when a verified official Desktop creator is available inside the current controller, follow [caller-mediated native creation](docs/native-agent-adapters.md#caller-mediated-native-creation), then register `--visible-worker --worker-session <verified-created-ID>`. Never create native chats during ordinary questions or status queries. If user names an existing native session, verify exact project and idle session, then bind it with `--worker-session`. Never substitute a hidden worker unless the user explicitly chooses background execution. Each task defaults to the verified original controller profile; cross-profile selection requires explicit user choice and --confirm-mixed-agent. No global preferred provider. DSH Desktop users: follow docs/native-agent-adapters.md; initialize the bridge only for the user's explicitly authorized target project, then probe the dsh-native profile. Do not mark it test-isolated until actual tool and write boundaries are verified.

## Original main-control session (mandatory)
New interactive tasks bind the current native main-control conversation with
--controller-session <verified-id> --controller-project <exact-cwd> and choose
its native adapter as --supervisor. Use read-only exact provider discovery;
the current controller may be busy during registration, but wake only when idle.
Never start a separate hidden judge or automatically substitute a profile.
Do not guess session IDs, never use the Worker session as controller. The
daemon checks, wakes and records; the same main controller makes decisions and
final rechecks, then the process routes its validated instruction to Worker.
See docs/main-controller.md. Explicit background batch mode exists only for
legacy automation/test fixtures, never a normal interactive workflow.


Read-only native session discovery: python -B -m agent_supervisor sessions <native-profile> --project <current-controller-project> [--session-id <exact-ID>]. If the active session cannot be uniquely identified, ask instead of guessing. No task is created by this command.

## Compact native handoff
New interactive task registration includes a short business --title, separate
from the complete --goal. The runtime stores exact task and pinned workflow
rules outside the repository in task-context/<task-id>/task.json and exact
round evidence in per-round files. Read the assigned task and latest applicable
round, retain required constraints, re-read missing rules; do not treat a
preview as the full task. For original controller judgment, use the assigned
request-specific report-decision command/file, then report a concise human
summary in the visible session. The process only accepts a validated report
matching the exact original controller request and normal turn return. If the
tool cannot be used, the previous valid JSON reply is a compatibility fallback.
Do not hide missing evidence or invent completion. No native title change
without verified provider capability; first Worker prompt starts with the
short title.



## Task cancellation (generic lifecycle)

- Explicit `cancel <ID>` (or Cancel task on the supervisor dashboard) is different from pause. Pause still waits for the current round; cancel requests active stop only when supported for the exact currently running Worker. Do not start a second session or send another model prompt as a stop command; no automatic GUI control.
- Ordinary ACP: send the standard one-way session/cancel on the same live pending prompt connection once, with the exact session ID. Native adapters require explicit verified `asNativeCancel` capability and matching in-flight dispatch identity. A notification, transport closure, or provider acceptance is NOT proof of stopped work. Wait for the original prompt's terminal response; native bridges must confirm same turn ended and no in-flight work.
- If the adapter cannot stop actively (including current Codex Desktop queue), the dashboard shows waiting for the current round. If a request/connection outcome is uncertain, retain the task/project/worker binding and do not dispatch more work. Use passive exact-session recovery or, only after verifying original Worker and any original-controller work are no longer in flight, `reconcile <ID> --confirmed-no-inflight` to confirm pending cancellation. Do not use resume, a new task or a new state directory to bypass uncertainty.
- DSH native RC3: the Host's official exact-session cancel API keeps inbox. Call only while the bridge owns the matching admitted live turn, no foreign input/other turn or pending queue, and the same generation remains active. Otherwise refuse and wait; do not drop/clear queued inputs. After confirmed aborted turn and idle, return cancelled; no retry of the same stop request. A manual stop can still be used by the user in the original visible window.
- Cancelled means confirmed no task work remains in flight; it does NOT roll back edits already written, delete history, or declare business acceptance. No further dispatch follows cancellation.

面向人的初始化说明、主控/执行会话状态、进展和最终回执均使用中文；原始工具错误、机器字段和固定机器标记保持原样。

原执行会话连接异常时，只读取精确会话/原派发编号。已确认活跃则等待；暂态未知短时核实，超过有限次数交原主控判断。原回合终态未核实时保留工程及执行会话占用，主控可以只读核实、判断等待或请求用户协助，但不得再派发或认定业务完成；收到新证据后重新核实，或者明确确认无在途工作后按 reconcile 恢复。已核实真实失败/中断也交原主控决策，不自动重试。

已派发的原主控判断和未确认状态的执行会话不同：先保留精确派发编号与原主控会话，结构化判断已落地仍必须等待实际原回合终态。持久化回执暂缺时只低频读取同一回合，不能按查询次数宣告监督失败或重发；原主控原回合已确认失败/中断时，保留未提交回执并有限次数重新判断原任务，不重派 Worker；终态未知或身份无法安全关联绝不重发，权限阻碍或重试上限需要人工处理。原主控回执迟到时自动接收并处理一次。人工恢复已有可核实回执应使用 resume，不使用会使原回合失效的 reconcile-controller。

原执行回合终态未核实且主控判断 wait 时，持续低频只读观察同一会话及派发编号，保留工程占用；暂时未知或仍在执行不反复唤醒模型，取得真正终态或新的待处理事实才交原主控重新判断。blocked 表示明确外部阻碍/需要用户处理，停止重复判断并保留未确认占用；绝不因等待而误报完成或重新派发。


## 可选：已转述的 Codex 执行会话标为已读

- 仅在使用者明确授权此行为、且当前原主控确实能使用官方 Codex 原生工具时执行。没有授权、工具不可用或不能核实就是跳过；这是会话显示回执，不改变任何任务、验收、取消或监督状态，不因普通查询新登记或派发工作。
- 只针对本任务唯一绑定的本地 Codex 执行会话（绝不处理原主控或其他会话）。通过本任务当前执行会话 ID、工程、派发编号、同一真实回合 ID 核实，不按标题、最新聊天或估计。即使 AS 暂时未知，原主控也可直接通过官方 read_thread 独立核实真正结束的同一原回合；不能凭任务状态、进程心跳、工具返回旧记录或模型自行推断。
- 本原主控已经读取该回合实际结果，并且**已经在用户可见的中文消息中向用户转述**真实终态、结果和未完成/待处理项，才允许继续。仅准备最终回复、写本地回执或工具日志都不算已转述。自动判断场景先完成 report-decision，再发可见进展摘要。
- 转述后立即以官方 read_thread 核对 exact Worker threadId、hostId=local、Codex 类型、工程、最新同原回合/派发编号、当前 idle、无新输入/新回合/新未读或待审批；全部匹配才用官方 set_thread_read_state，参数 threadId=<已核实的执行会话ID>,hostId=local,source=codex,read=true。没有原子条件写入，紧邻核实再调用；有变化或疑问即停。工具失败不重试、不借用界面自动化、不编辑应用记录、不扩大权限；任务判断与最终回复正常进行。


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

## 主控自然语言控制与异常恢复

- 用户在同一主控说“暂停/继续本次任务”或“暂停/继续某任务名称”，用已核实本会话的原生 profile、session ID 和工程匹配 list/show 中的 controller_session/controller_project。按名称/描述核对唯一原任务；仅歧义时询问。任务 ID 由主控内部解析，不要求用户记 ID。
- 临时停止用 pause，明确继续用 resume（需要时）；cancel 是终止。用户手动停 Agent 思考不等于暂停 AS。电脑/进程关停后明确继续原任务，先查 status，若共享进程确认未运行则启动原状态目录的同一进程；保留任务、原会话、历史和未确认回合，禁止重新登记或盲重发。
- 主控在 Worker 工作时收到补充要求，立即 notify 持久化；未派发的旧指令交原主控重新判断，已派发的回合不自动插入新 prompt，等终态后继续判断。不同 Agent 的实时引导能力非通用，未经明确核实不宣称支持。
- 原工作回执缺失时，根据 worker_recovery 的确切派发、最近状态、失败和历史结果判断；完整会话/证据不可读则明确缺项，已确认无在途工作才能委托原 Worker 核对实际文件与看板后续做。
