"""Task-scoped start policy for a workflow declaring no external communication. Never claims behavior is sandboxing."""
ISOLATED='isolated'
BEHAVIOR_ONLY='behavior-only'

def test_mode(workflow):
    if workflow.get('execution_policy','normal')!='no-external-communication':return None
    value=workflow.get('test_execution_mode',ISOLATED)
    return value if isinstance(value,str) and value else 'invalid'

def select_mode(workflow,behavior_only=False):
    if workflow.get('execution_policy','normal')!='no-external-communication':
        if behavior_only:raise ValueError('--test-behavior-only requires execution_policy=no-external-communication')
        return workflow
    # The invocation, not manifest contents or available permissions, chooses the mode.
    return dict(workflow,test_execution_mode=BEHAVIOR_ONLY if behavior_only else ISOLATED)

def allowed(workflow,agents,names):
    mode=test_mode(workflow)
    if mode is None:return True
    if not all(isinstance(agents.get(name),dict) for name in names):return False
    if mode==BEHAVIOR_ONLY:return True
    if mode==ISOLATED:return all(agents[name].get('test_isolated') is True for name in names)
    return False

def mode_note(workflow):
    mode=test_mode(workflow)
    if mode==BEHAVIOR_ONLY:return '无通讯行为约束（非工具/OS 隔离）；现有工具权限不变，禁止使用外部写入及通讯工具。'
    if mode==ISOLATED:return '无通讯测试：要求操作者核实通信工具关闭及项目/看板写入限制；该标记不是 OS 沙箱。'
    return '' if mode is None else '无效的无通讯测试执行模式；禁止启动。'

def mode_fields(workflow):
    mode=test_mode(workflow)
    return {} if mode is None else {'test_execution_mode':mode,'test_execution_note':mode_note(workflow)}

def boundary(workflow):
    if test_mode(workflow) is None:return ''
    return (' 本任务为无通讯测试：'+mode_note(workflow)+' 禁止对外发消息（任何外部消息，包括群/私聊/邮件等）、外部记录写入、评论、支付、提交推送、未授权服务器写入；不得扩大权限。'
            '只读访问已授权需求与必要依赖。真实任务写入仅限用户指定工程与本任务的本地任务看板；主控仅做核验判断及本任务明确指定的 AS 回执/控制动作。所有问题本地记录未发送，不伪造回复；缺证据不得报完成。')
