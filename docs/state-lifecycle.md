# 数据目录与初始化生命周期

源码目录只包含程序、通用规则、工作流、测试和示例配置，不应包含个人配置、数据库、日志或业务看板。
默认数据目录为源码同级的 <源码名>-state，例如 agent-supervisor-open-state。
可以用环境变量 AGENT_SUPERVISOR_OPEN_STATE 指定绝对外部目录，或在本次命令加全局 --state。
选定一个目录，所有主控会话使用同一目录；不得每任务或每次查询另建数据库。单次 --state 不会持久化目录选择。自定义长期目录必须保存同一环境变量并在新进程核对实际路径及历史任务，不能先在无此环境变量的普通入口初始化空库。
环境变量只在用户认可路径后进行设置；不要猜测账号或导出凭据。

## 1. 初始化和重复初始化

    python -B -m agent_supervisor init --check
    python -B -m agent_supervisor init

check 只检查，不创建目录或配置。init 仅补缺数据库、已知 schema、空 Agent 配置。
原配置、任务、已有记录和授权不覆盖，也不自动选 LLM、启动监督进程或测试。
已有本机 Agent 配置则复用；缺少 Agent 的具体命令或授权才核对。配置错误或冲突不得覆盖。
可以在已初始化后任意重复执行；运行数据完整时 changed 为空。
对外权限和项目适配另行核对，不等于初始化自动授权。

## 2. 旧目录迁移

    python -B -m agent_supervisor init --migrate-legacy
    python -B -m agent_supervisor init --migrate-legacy --confirm

第一条仅预检。已知源码内部旧 .state 数据存在时，不得创建空库冒充新状态；
先检查源数据库完整性、归属、监督/看板使用情况、目的目录是否冲突。
无并发写入、正确归属且空目标才可在明确确认后迁移，先验证副本与原数据，再保留外部备份。
不自动合并多个数据库，不覆盖已有目标；不同历史测试库作为独立归档保存，不当作当前库。

    python -B -m agent_supervisor init --archive-test-states
    python -B -m agent_supervisor init --archive-test-states --confirm

仅对已停止、全部终结的 test-state-* 归档。验证备份后移动到外部 state/legacy-test-archives；保留原任务工程身份及历史快照，不将归档当作可运行工程。
如果旧项目或看板引用源码内部路径导致无法安全搬迁，保留原状并报告具体冲突。

## 3. 清除个人配置后重新初始化

    python -B -m agent_supervisor reset-config --confirm
    python -B -m agent_supervisor init

这只备份并清空 agents.json，保留任务数据库、任务族、事件、看板、日志和历史。
需要监督和看板停止、所有任务已结束或明确取消；不自动停止或取消任何用户任务。
之后按自己的 Agent 重新配置。平台授权、登录态、账号密码不通过此操作改变。
无明确确认不执行重置；不提供一键删除所有任务记录。

## 4. 自然语言入口

用户说「初始化 / 重新初始化」→ 先 check，再只补缺。说「清除配置重新初始化」→
先报告影响和是否可安全重置，获明确确认再 reset-config → init；历史保存原样。
用户指定个人状态目录 → 核对绝对路径、是否已有状态、归属，不能另建空库绕过原数据。
迁移给别人时复制源码目录及示例配置，不带任何 -state 个人目录、旧测试状态、备份或日志。
