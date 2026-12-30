"""Compact native handoff, backed by exact immutable task facts and per-turn snapshots."""
import json,os,re,sys,uuid
from pathlib import Path
from .scheduled_wake import CONTRACT as WAKE_CONTRACT,context as wake_context

ROOT=Path(__file__).resolve().parents[1]
MARKER='AS_CONTEXT_UNAVAILABLE'
RECOVERY_GUIDANCE=('Worker recovery facts distinguish admission from a terminal response: a prior result is not evidence that the latest instruction ran. '
    'If a prompt was not dispatched, diagnose the recorded error and resolve it or ask for the specific required input; do not blindly issue the same instruction. '
    'If admitted but terminal state is unknown, do not redispatch. Once idle or interrupted is confirmed, examine available board, workspace and test evidence; '
    'if the controller cannot read it, explicitly say which evidence is unavailable and direct the original Worker to inspect its current artifacts and checkpoints before continuing. '
    'Do not infer partial work, repeat completed changes, or treat missing evidence as completion. The process does not have a full Worker transcript. '
    'A prior interrupted controller report is uncommitted evidence, not a valid decision; verify actual outcomes and avoid repeating any completed side effects.')

def missing_local_handoff(output,store,t,attempt):
    if not isinstance(output,str) or not output.strip().startswith(MARKER+' '):return False
    missing=output.strip()[len(MARKER):].strip().strip('"').replace('\\','/').lower()
    names={'task.json','worker-round-'+str(attempt)+'.json'}
    own=str(store.path.parent/'task-context'/t['id']).replace('\\','/').lower()
    return missing in names or any(missing==own+'/'+name for name in names)

def title_for(goal,title=None):
    if title is not None:
        if not isinstance(title,str) or not title.strip() or len(title.strip())>72 or any(c in title for c in '\r\n'):
            raise ValueError('task title must be one concise line, at most 72 characters')
        return title.strip()
    text=' '.join(str(goal).split())
    match=re.search(r'【[^】]+】[^，。；]{2,100}?(?:-前端|-后端)',text)
    if match:text=match.group(0)
    else:text=re.split(r'[。；;\n]',text,maxsplit=1)[0].strip() or text
    return text[:72] or '任务'

def directory(store,t):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',t['id']):raise ValueError('invalid task ID')
    base=store.path.parent/'task-context';base.mkdir(exist_ok=True)
    if base.resolve()!=base.absolute():raise ValueError('linked context directory')
    path=base/t['id'];path.mkdir(exist_ok=True)
    if path.resolve()!=path.absolute():raise ValueError('invalid context directory')
    return path

def atomic(path,data,immutable=False):
    if path.resolve()!=path.absolute():raise ValueError('linked context file')
    encoded=json.dumps(data,ensure_ascii=False,indent=2)
    if immutable and path.exists():
        if json.loads(path.read_text(encoding='utf-8-sig'))!=data:raise ValueError('immutable handoff content changed; check task identity')
        return path
    temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temp.write_text(encoded,encoding='utf-8');os.replace(temp,path)
    finally:
        if temp.exists():temp.unlink()
    return path

def static_context(store,t):
    w=t['workflow'];path=directory(store,t)
    data={'task_id':t['id'],'title':title_for(t['goal'],w.get('task_title')),
          'project':t['project'],'goal':t['goal'],'workflow_id':w['id'],'version':w.get('version'),
          'rules':w['rules'],'common_rules':w.get('common_rules',''),'stages':w['stages'],
          'reference_dir':w.get('reference_dir',''),'reference_manifest':w.get('reference_manifest',{}),
          'workflow_interface':w.get('interface_version'),'completion_review':w.get('completion_review',False)}
    return atomic(path/'task.json',data,immutable=True)

def no_communication(t):
    from .test_policy import boundary
    return boundary(t['workflow'])

def tail_text(text,limit=420):
    # Only a preview. Full exact instruction and result live in the snapshot.
    clean=' '.join(str(text or '').split())
    return clean if len(clean)<=limit else clean[:limit-1]+'…（完整见回执文件）'

def worker_prompt(store,t,board_commands,board_state,user_updates,family=''):
    static=static_context(store,t);path=static.parent
    step=atomic(path/('worker-round-'+str(t['attempts']+1)+'.json'),
        {'task_id':t['id'],'round':t['attempts']+1,'instruction':t['prompt'],
         'current_status':t['status'],'prior_worker_result':t.get('last_output',''),
         'evidence':t.get('evidence',{}),'user_updates':user_updates,
         'board_state':board_state,'family_context':family})
    title=t['workflow'].get('task_title') or title_for(t['goal'])
    read='必遵守快照 common_rules；首次或上下文丢失必读完整任务和规则，续做先读本轮记录并回读所需规则。'
    return ('【执行会话】'+title+'\n任务 '+t['id']+' · 第 '+str(t['attempts']+1)+' 轮 · 工程 '+t['project']
            +'\n完整任务/工作流快照：'+str(static)+'\n本轮完整指令、新增用户消息、已有证据和看板：'+str(step)
            +'\n本轮：'+tail_text(t['prompt'])+'\n'+read+' 按原规则、项目 AGENTS.md 及适用 Skill 执行；证据和授权不变，独立可做先做。严禁越权、修改其他工程或推送。'
            +no_communication(t)+'\n如本任务 AS 快照或本轮指令文件不可读，先停止，不猜测、不执行任何新操作，仅回复 '+MARKER+' 加准确缺失文件路径。若业务资料、授权、工具或外部文档不可用，记录真实卡点和具体原因，交主控判断，不使用此标记。面向人的消息、进展及最终回执使用中文，机器标记不翻译。'
            +' 续做先核对实际成果及未完成证据，不重做已完成操作。按实际工作流回写进度；区分实际验收和离线验证，缺必要证据不能报完成。结束给出已做、未做、实际证据与卡点。\n'
            +board_commands)

def report_file(store,t,request):
    if not re.fullmatch(r'[0-9a-f]{32}',request):raise ValueError('invalid controller request ID')
    path=directory(store,t)/('decision-'+request+'.json')
    if path.resolve()!=path.absolute():raise ValueError('linked report file')
    return path

def optional_worker_read_ack(store,t,event_kind,attempt):
    # A visibility-only acknowledgement is not a lifecycle decision. The
    # originating controller independently checks the exact current Desktop
    # turn with official tools after visibly relaying it.
    if event_kind!='decision_raw' or attempt!=0 or t.get('worker_unconfirmed') or t.get('requested') or t['workflow'].get('worker_surface') not in ('native-create','native-existing'):return ''
    if store.worker_recovery_context(t['id'])['current_instruction_admitted'] is False:return ''
    binding=t['workflow'].get('controller') or {};sid=t.get('session')
    def native_uuid(value):
        try:return isinstance(value,str) and str(uuid.UUID(value))==value.lower()
        except (TypeError,ValueError,AttributeError):return False
    if not native_uuid(sid) or sid.lower()==str(binding.get('session','')).lower():return ''
    receipt=store.latest_worker_terminal_receipt(t['id']);dispatch=store.latest_dispatch_receipt(t['id'])
    if not isinstance(receipt,dict) or not isinstance(dispatch,dict):return ''
    if any(x.get('session')!=sid or x.get('attempt')!=t['attempts'] for x in (receipt,dispatch)):return ''
    marker=dispatch.get('request_id');turn=receipt.get('turnId')
    if not isinstance(marker,str) or not (re.fullmatch(r'[0-9a-f]{32}',marker) or native_uuid(marker)) or receipt.get('request_id')!=marker or not native_uuid(turn):return ''
    if receipt.get('providerStatus') not in ('completed','failed','interrupted') or type(receipt.get('completedAt')) is not int or receipt['completedAt']<=0:return ''
    return ('\n可选的 Codex 执行会话已读回执（仅使用者明确授权时）。原执行会话 '+sid+'，原回合 '+turn+'，派发编号 '+marker+'。'
        ' report-decision 成功后，先在本主控向用户可见的中文进展消息中实际转述已核实的执行结果、未完成项及卡点；只写回执文件、工具日志或计划最终回复不算已转述。'
        ' 若当前官方工具可用，紧接着用 read_thread 精确核对该本地 Codex 执行会话（hostId=local），确认工程与本任务一致、当前 idle、最新回合正是上述 ID 且包含同一派发编号的原消息、真实终态及结果均与所转述相同，无后续用户输入、新回合、新未读或待审批。'
        ' 仅全部确认仍成立才调用 set_thread_read_state({"threadId":"'+sid+'","hostId":"local","source":"codex","read":true})；绝不标记原主控本身或其他会话。无授权、工具缺失、活动、新回合或结果不确定即跳过，不操作界面、不修改私有记录，不影响业务判断；最终简短回复即可，不重复已转述内容。')

def controller_prompt(store,t,request,event_kind,full_prompt,context,attempt,error=''):
    static=static_context(store,t);path=static.parent
    stage='completion' if event_kind=='completion_review_raw' else 'decision'
    worker_recovery=store.worker_recovery_context(t['id'])
    facts=atomic(path/('controller-'+request+'.json'),
        {'task_id':t['id'],'phase':stage,'worker_result':t.get('last_output',''),
         'state':t['status'],'reason':t['reason'],'existing_evidence':t['evidence'],'worker_recovery':worker_recovery,'recovery_guidance':RECOVERY_GUIDANCE,
         'controller_interruption':store.latest_controller_interruption(t['id']),
         'worker_attempts':t['attempts'],'user_updates':store.user_updates(t['id']),
         'context':context or {},'format_retry_error':error,
         'scheduled_check':{k:t.get(k) for k in ('wake_id','wake_at','wake_instruction','wake_started_at')} if t.get('wake_started_at') is not None else None})
    # Full former prompt remains recoverable, but reading all old material is not
    # the ordinary path. A missing essential fact warrants the full fallback.
    fallback=atomic(path/('controller-full-'+request+'.json'),{'prompt':full_prompt})
    report=report_file(store,t,request)
    command='python -B -m agent_supervisor --state "'+str(store.path.parent)+'" report-decision '+t['id']+' --request '+request+' --file "'+str(report)+'"'
    title=t['workflow'].get('task_title') or title_for(t['goal'])
    if stage=='completion':
        lead='SUPERVISOR_COMPLETION_REVIEW｜'+title
        shape='{"action":"pass|rework|blocked","reason":"事实","prompt":"rework具体指令","checks":{"阶段ID":"证据"},"counterexamples":["具体检查"]}；pass须全部阶段和至少一项反例。'
    else:
        lead='SUPERVISOR_DECISION｜'+title
        shape='{"action":"continue|wait|blocked|complete","reason":"事实","prompt":"continue具体指令","evidence":{"阶段ID":"证据"},"status_report":{"summary":"一句话","handled":"已做","next_step":"下一步/解除条件"}}；complete须全部阶段证据。'
    return (lead+'\n原主控：任务 '+t['id']+'，目标工程 '+t['project']+'。'+('执行会话终态未核实；禁止派发新工作或认定完成，只作读取核实、等待、明确待用户协助的判断。wait 表示持续低频读取原执行回合等待真实终态；blocked 表示确有外部条件或需要用户处理。' if t.get('worker_unconfirmed') else 'Worker 指令未派发；' if worker_recovery['current_instruction_admitted'] is False else 'Worker 原回合已停止但缺少本轮结果；' if worker_recovery['current_instruction_admitted'] and not worker_recovery['last_worker_result_is_current'] else '执行会话本轮已返回；')+'预览：'+tail_text(t.get('last_output',''),260)
            +'\n完整任务/规则：'+str(static)+'\n本次最新证据、工作流看板和用户补充：'+str(facts)
            +'\n必遵守快照 common_rules；首次/上下文丢失必读，按需回读工作流、原需求及证据；补充旧完整说明：'+str(fallback)+'\n按本轮 recovery_guidance 核对回执状态及缺失证据，不盲目重发。'
            +'\n你只判断/核实；除指定回执文件与 report-decision 外，不写任务/工程、不启动新任务、不外发或扩大权限。'+no_communication(t)
            +' 缺实际工作流必需证据时明确缺项及补验动作；不以模拟冒充真实结果。'
            + '\n把机器判断按以下结构写入本次专属 UTF-8 JSON 文件：'+str(report)+'\n'+shape
            +('\n'+WAKE_CONTRACT+wake_context(t) if stage=='decision' else '\n仅 blocked 可选一次性 wake：delay_seconds整数1..604800、instruction完整核查指令。')
            +'\n在监督器工程 '+str(ROOT)+' 中执行：'+command+'\n程序确认已记录后，最终可见回复只根据已验证提交的 summary/handled/next_step 或复核结论写简明中文：当前结果、卡点（如有）、下一步；不要再输出 JSON、专业黑话或重复全部证据。'
            +' 如果写入/命令确实不可用，保留原有合法 JSON 输出作为兼容兜底；不能编造成功。必要资料无法读取先说明 '+MARKER+' 和缺失路径，不得无证完成。'
            +optional_worker_read_ack(store,t,event_kind,attempt)
            +(' 若独立核实真实原回合终态并向用户转述，可按本工程 AGENTS.md 的可选已读回执规则处理；状态未知时不得标已读。' if t.get('worker_unconfirmed') and event_kind=='decision_raw' and attempt==0 else '')
            +(('\n上条格式错误：'+tail_text(error,160)+'；只补正判断数据。') if error else ''))
