import time, json, hashlib, re, uuid, threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .acp import client, require_native_creation
from .supervisor import make_prompt, parse, make_completion_prompt, parse_completion
from .workflow_adapters import adapter_for
from .controller import ControllerAwait,ControllerUncertain,ControllerInterrupted,native_round,pending_durable_controller,history as controller_history
from .handoff import worker_prompt,controller_prompt,MARKER,missing_local_handoff,RECOVERY_GUIDANCE
from . import test_policy,scheduled_wake

DEFAULT_MAX_ATTEMPTS=60
MAX_RETRIES=4

def error_kind(exc):
    msg=str(exc).lower()
    if any(x in msg for x in ('401','402','403','unauthorized','authentication fails','authentication failed','invalid api key','invalid credentials','insufficient balance','余额不足','unsupportedparams','unsupported parameters','permission denied','access denied')):
        return 'permanent'
    if ('api key' in msg and 'invalid' in msg):return 'permanent'
    if any(x in msg for x in ('timeout','timed out','transport closed','connection reset','connection refused','temporarily','429','503','502','rate limit','try again','broken pipe')):
        return 'transient'
    return 'other'

def safe_error(exc):
    msg=str(exc)
    msg=re.sub(r'(?i)(api[_ ]?key|authorization|token|secret|password)\s*[:=]\s*[^\s,;]+',r'\1: [redacted]',msg)
    return msg[:2000]

def retry_at(failures,base=15):
    return time.time()+min(900,base*2**min(failures-1,6))

class Runtime:
    def __init__(self,store,agents,max_attempts=DEFAULT_MAX_ATTEMPTS):
        self.store=store;self.agents=agents;self.max_attempts=max_attempts
        self._config_file=store.path.parent/'agents.json'
        self._config_seen=self._config_file.is_file()
        self._controller_locks={};self._controller_lock_guard=threading.Lock()

    def agent_configs(self):
        # A running daemon must see the owner's configuration corrections in
        # the next round; never silently reuse a deleted/invalid file.
        if self._config_file.is_file():
            self._config_seen=True
            value=json.loads(self._config_file.read_text(encoding='utf-8-sig'))
            if not isinstance(value,dict):raise ValueError('invalid agents configuration')
            return value
        return {} if self._config_seen else self.agents

    def test_allowed(self,t,agents):
        return test_policy.allowed(t['workflow'],agents,(t['worker'],t['supervisor']))

    def task_board(self,t):
        adapter=adapter_for(t['workflow'])
        return adapter.open(self.store.path.parent,t) if adapter else None

    def family_context(self,t):
        if not t.get('parent_id'):return ''
        parent=self.store.get(t['parent_id'])
        root=self.store.get(t['family_id'])
        facts={k:root[k] for k in ('id','goal','status','reason','evidence','external_ref')}
        return '\n本任务是已结束任务的独立后续：'+t['task_kind']+'。原任务只读；不重开原任务或修改其完成、计时、验收记录。只处理本次目标。原任务事实：'+json.dumps(facts,ensure_ascii=False)+'；直接上级任务：'+parent['id']+'\n'

    def all_events(self,id):
        rows={e['seq']:e for e in self.store.events(id)}
        rows.update({e['seq']:e for e in self.store.user_updates(id)})
        return [rows[k] for k in sorted(rows)]

    def run_worker(self,t):
        id=t['id']
        previous_failure=self.store.worker_recovery_context(id)['failure']
        if not self.store.claim(id,t['status'],'running',expected_updated=t['updated']):return
        sent=False;dispatch_id=None;native_creation_pending=False
        try:
            limit=t.get('max_attempts') or self.max_attempts
            if t['attempts']>=limit:
                self.store.finish(id,'running',status='blocked',reason=f'continuation_limit: 已派发 {t["attempts"]}/{limit} 轮；用 limit {id} <新上限> 后继续');return
            agents=self.agent_configs()
            if not self.test_allowed(t,agents):
                self.store.finish(id,'running',status='blocked',reason='无通讯测试启动条件不满足（模式无效、Agent 未配置或默认隔离未核实），未调用模型');return
            if t['worker'] not in agents or t['supervisor'] not in agents:
                missing=[name for name in (t['worker'],t['supervisor']) if name not in agents]
                reason='执行或监督 Agent 未配置，未调用模型：'+', '.join(dict.fromkeys(missing))
                failure={'instruction':t['prompt'],'error':reason,'attempts':t['attempts'],'delivery':'not_dispatched','stage':'agent_configuration'}
                self.store.finish(id,'running',status='review' if t['workflow'].get('controller') and t['supervisor'] in agents else 'blocked',reason=reason,failures=0,next_at=0,worker_failure_event=failure);return
            w=t['workflow']
            if not t['session'] and previous_failure and previous_failure.get('stage') in ('session_creation_unknown','preparation_interrupted'):
                reason='原 Worker 会话创建或绑定结果未核实；核实并绑定真实会话后再继续，禁止重复创建'
                self.store.finish(id,'running',status='blocked',reason=reason,worker_failure_event=previous_failure);return
            for name,digest in w.get('reference_manifest',{}).items():
                ref=Path(w['reference_dir'])/name
                if not ref.is_file() or hashlib.sha256(ref.read_bytes()).hexdigest()!=digest:
                    raise ValueError('已登记工作流参考内容已变化，请核对版本后再继续: '+name)
            board=self.task_board(t)
            with client(agents[t['worker']],t['project']) as c:
                if w.get('worker_surface')=='native-create':require_native_creation(c)
                native_creation_pending=w.get('worker_surface')=='native-create' and not t['session']
                sid=c.session(t['session']);self.store.change(id,session=sid)
                native_creation_pending=False
                user_updates=self.store.user_updates(id)
                user_seq=max((e['seq'] for e in user_updates),default=0)
                prompt=('工作流参考目录：'+w.get('reference_dir','无')+'\n按本次已授权工作流执行；遵守目标工程 AGENTS.md 和实际存在的 Skill，缺失则报告。不得擅自扩大权限/改其他工程。\n工作流：'+w['rules']+'\n阶段：'+json.dumps(w['stages'],ensure_ascii=False)+'\n目标：'+t['goal']+'\n本轮任务：'+t['prompt']+'\n已知用户补充：'+json.dumps([e['body'] for e in user_updates],ensure_ascii=False)+'\n续做先核对实际工作成果和未完成证据，不原样重做已完成操作。结束时如实报告已做、未做、测试/文件证据、阻碍；不要只说完成。')
                if board:
                    prompt=adapter_for(w).worker_context(self.store.path.parent,t,board)+prompt
                prompt=self.family_context(t)+('\n通用规则：\n'+w['common_rules']+'\n' if w.get('common_rules') else '')+prompt
                prompt+=test_policy.boundary(w)+'\n面向人的进展、状态和最终回执使用中文，机器字段及标记原样。'
                if w.get('handoff_version')==2 and not any(e['kind']=='worker_handoff_inline' for e in self.store.events(id,5000)):
                    try:
                        adapter=adapter_for(w)
                        board_commands=adapter.worker_context(self.store.path.parent,t,board,include_state=False) if board else ''
                        board_facts=adapter.judge_context(board) if board else ''
                        prompt=worker_prompt(self.store,t,board_commands,board_facts,user_updates,self.family_context(t))
                    except OSError:
                        self.store.event(id,'worker_handoff_inline','Local context file unavailable before dispatch; original inline instructions preserved.')
                if self.store.get(id)['requested']=='cancel':
                    self.store.finish(id,'running',status='cancelled',reason='Cancelled before Worker dispatch');return
                # Durably admit the exact turn before crossing the transport boundary.
                meta=getattr(c,'cap',{}).get('_meta',{})
                if meta.get('asNativeReceipt') is True or meta.get('asNativeCancel') is True:
                    dispatch_id=uuid.uuid4().hex
                if not self.store.admit_worker_dispatch(id,sid,dispatch_id,meta.get('asNativeDurableReceipt') is True,expected_user_seq=user_seq if w.get('controller') else None):
                    self.store.finish(id,'running',status='review' if w.get('controller') else 'queued',reason='Worker 指令尚未派发；派发前新增消息或控制请求，重新判断');return
                sent=True
                self.store.warn_limit(id,limit,t['attempts']+1)
                def update(u):
                    if u.get('sessionUpdate')=='as_cancel_status' and self.store.get(id)['requested']=='cancel':
                        self.store.event(id,'worker_cancel_adapter',json.dumps({'accepted':u.get('accepted') is True,'reason':str(u.get('reason',''))[:200]}))
                        if u.get('accepted') is not True:self.store.change(id,reason='未能主动停止当前 Worker，等待本轮实际结束：'+str(u.get('reason',''))[:200])
                    if u.get('sessionUpdate') in ('tool_call','tool_call_update'):
                        self.store.event(id,'agent_update',json.dumps({x:u[x] for x in ('title','status','toolCallId') if x in u},ensure_ascii=False))
                # Native bridges must explicitly verify their ability to cancel their
                # exact in-flight prompt; ordinary ACP supports session/cancel.
                if hasattr(c,'cancel_check'):
                    native=w.get('worker_surface') in ('native-create','native-existing') or any(meta.get(k) is True for k in ('asNativeVisible','asNativeExisting','asNativeQueueSafe'))
                    active_cancel=not native or meta.get('asNativeCancel') is True
                    def check_cancel():
                        if self.store.get(id)['requested']!='cancel':return None
                        if active_cancel:
                            self.store.event(id,'worker_cancel_requested','Cancellation notification for same live prompt; awaiting terminal result')
                            self.store.change(id,reason='已请求停止当前执行，等待 Worker 实际结束')
                        else:
                            self.store.event(id,'worker_cancel_unsupported','Adapter cannot actively stop native Worker; waiting for current turn')
                            self.store.change(id,reason='该 Agent 当前不支持主动停止，等待 Worker 本轮结束')
                        return active_cancel
                    c.cancel_check=check_cancel
                result=c.prompt(sid,prompt,update,request_id=dispatch_id) if dispatch_id else c.prompt(sid,prompt,update)
            output=result.get('text','');stop=result.get('stopReason','unknown')
            self.store.event(id,'worker_result',stop+'\n'+output)
            if result.get('_meta',{}).get('turnId') and dispatch_id:
                self.store.event(id,'worker_terminal_receipt',json.dumps({'request_id':dispatch_id,'session':sid,'attempt':t['attempts']+1,**result['_meta']}))
            if self.store.get(id)['requested']=='cancel':
                if stop not in ('end_turn','cancelled','max_tokens','max_turn_requests','refusal','failed','interrupted'):
                    self.store.finish(id,'running',status='uncertain',reason='Cancellation requested; Worker stop not verified',next_at=time.time()+2);return
                self.store.event(id,'worker_cancel_confirmed','Worker turn terminated: '+stop)
                self.store.finish(id,'running',status='cancelled',reason='Worker turn stopped: '+stop,last_output=output+'\n[stopReason='+stop+']',failures=0,next_at=0);return
            if w.get('handoff_version')==2 and stop=='end_turn' and missing_local_handoff(output,self.store,t,t['attempts']+1) and not any(e['kind']=='worker_handoff_inline' for e in self.store.events(id,5000)):
                self.store.event(id,'worker_handoff_inline','Worker reported unreadable context before new work; next round receives original full inline instructions.')
                self.store.finish(id,'running',status='queued',last_output=output,reason='Worker 上下文无法读取，使用完整原文安全重试',failures=0,next_at=0)
                return
            self.store.finish(id,'running',status='review',last_output=output+'\n[stopReason='+stop+']',reason='等待监督判断',failures=0,next_at=0)
        except Exception as exc:
            msg=safe_error(exc);self.store.event(id,'worker_error',msg)
            failures=t['failures']+1
            if sent:
                self.store.finish(id,'running',status='uncertain',reason=msg,failures=failures,next_at=time.time()+2 if dispatch_id else 0)
            elif not native_creation_pending and error_kind(exc)=='transient' and failures<=MAX_RETRIES:
                self.store.finish(id,'running',status='queued',reason=f'连接尚未派发；第 {failures}/{MAX_RETRIES} 次退避：{msg}',failures=failures,next_at=retry_at(failures))
            else:
                # No prompt crossed the transport boundary. Preserve the prior
                # reply and notify the original controller exactly through review.
                reason='Worker 本轮指令尚未派发：'+msg
                failure={'instruction':t['prompt'],'error':msg,'attempts':t['attempts'],
                         'failure_count':failures,'delivery':'not_dispatched','stage':'session_creation_unknown' if native_creation_pending else 'dispatch_preparation'}
                self.store.finish(id,'running',status='review' if t['workflow'].get('controller') else 'blocked',
                    reason=reason,failures=0 if t['workflow'].get('controller') else failures,next_at=0,worker_failure_event=failure)

    def recovery_receipt(self,t):
        r=self.store.latest_dispatch_receipt(t['id'])
        if isinstance(r,dict) and r.get('attempt')==t['attempts'] and r.get('session')==t['session'] and isinstance(r.get('request_id'),str):return r
        return None

    def worker_watch(self,t):
        watch=self.store.latest_worker_watch(t['id'])
        receipt=self.recovery_receipt(t)
        if watch and watch.get('request_id')==(receipt or {}).get('request_id'):return watch
        return None

    def worker_observation(self,t,receipt,r):
        now=time.time();status=r.get('status','unknown')
        data={'status':status,'session':t.get('session'),'attempt':t['attempts'],'request_id':(receipt or {}).get('request_id'),'checked_at':now,'confirmed_at':now,
              'terminal_confirmed':status=='complete' and r.get('stopReason') in ('end_turn','failed','interrupted') or status=='cancelled' and r.get('stopReason')=='cancelled',
              'reason':str(r.get('reason') or '')[:700]}
        for key in ('turnId','stopReason','completedAt','providerStatus'):
            if key in r:data[key]=r[key]
        self.store.event(t['id'],'worker_observation',json.dumps(data,ensure_ascii=False))

    def worker_attention(self,t,status,detail):
        receipt=self.recovery_receipt(t)
        fact={'session':t.get('session'),'attempt':t['attempts'],'request_id':(receipt or {}).get('request_id'),'status':status,'reason':str(detail)[:700]}
        if self.store.latest_worker_attention(t['id'])==fact:return False
        self.store.event(t['id'],'worker_watch_attention',json.dumps(fact,ensure_ascii=False));return True

    def unknown_worker(self,t,detail,attention=None):
        id=t['id'];failures=t['failures']+1
        detail=str(detail)[:700]
        reason='尚未核实原 Worker 是否结束：'+detail+'；不重新派发。'
        watch=self.worker_watch(t);cancel_pending=self.store.get(id)['requested']=='cancel'
        actionable=bool(attention and watch and not cancel_pending and self.worker_attention(t,attention,detail))
        if (watch and not actionable) or (cancel_pending and self.recovery_receipt(t)):
            # The original controller already decided to wait for this exact round.
            # New passive observations are not new model decisions. Keep watching
            # even if readback temporarily loses the active/terminal marker.
            self.store.finish(id,'uncertain',reason='持续核实原执行回合；'+reason,failures=0,next_at=time.time()+30);return
        if (failures>=3 or actionable) and t['workflow'].get('controller') and not cancel_pending:
            facts='原 Worker 会话 '+str(t.get('session'))+'，第 '+str(t['attempts'])+' 轮。'+reason+' 原回合终态未确认；只允许读取核实、等待或说明需用户协助，不得重派或报告完成。'
            self.store.event(id,'worker_unknown_supervision',facts)
            self.store.finish(id,'uncertain',status='review',worker_unconfirmed=1,reason=reason,last_output=facts,failures=failures,next_at=0)
        else:
            self.store.finish(id,'uncertain',reason=reason,failures=failures,next_at=time.time()+10 if failures<3 else 1e20)

    def recover_worker(self,t):
        # Native capability only. Passive query, never resume/new/prompt.
        id=t['id']
        if not self.store.claim(id,'uncertain','uncertain',expected_updated=t['updated'],allow_cancel=True):return
        receipt=self.recovery_receipt(t)
        try:
            profile=self.agent_configs()[t['worker']]
            with client(profile,t['project']) as c:
                meta=getattr(c,'cap',{}).get('_meta',{})
                params={'cwd':t['project'],'sessionId':t['session']}
                if receipt and meta.get('asNativeReceipt') is True:
                    r=c.call('session/asReceipt',dict(params,requestId=receipt['request_id']),timeout=45)
                    if r.get('status')=='unknown' and meta.get('asNativeState') is True:
                        # Uncertain semantics belong to the judge if the native
                        # Host can establish that nothing is in flight.
                        live=c.call('session/asState',params,timeout=45)
                        if live.get('status') in ('idle','running','input_required'):r=live
                elif meta.get('asNativeState') is True:
                    r=c.call('session/asState',params,timeout=45)
                else:
                    detail='适配器无法读取该原始回合的身份或回执'
                    self.worker_observation(t,receipt,{'status':'unknown','reason':detail})
                    self.unknown_worker(t,detail,attention='receipt_unavailable');return
            status=r.get('status')
            if status not in ('complete','cancelled','running','input_required','idle','unknown','unrecoverable'):raise ValueError('invalid worker observation')
            self.worker_observation(t,receipt,r)
            if receipt and status=='cancelled' and r.get('stopReason')=='cancelled' and t.get('requested')=='cancel':
                self.store.event(id,'worker_cancel_confirmed','Verified cancelled original dispatch')
                self.store.finish(id,'uncertain',status='cancelled',worker_unconfirmed=0,reason='Confirmed original Worker turn cancelled',failures=0,next_at=0)
            elif receipt and status=='complete' and (r.get('stopReason')=='end_turn' and isinstance(r.get('text'),str) and r['text'].strip() or meta.get('asNativeDurableReceipt') is True and r.get('stopReason') in ('failed','interrupted') and isinstance(r.get('text'),str)):
                text=r['text'];stop=r['stopReason']
                self.store.event(id,'worker_recovered','已找回原始回合的持久化结果')
                self.store.event(id,'worker_result',stop+'\n'+text)
                if r.get('turnId'):self.store.event(id,'worker_terminal_receipt',json.dumps({'request_id':receipt['request_id'],'session':t['session'],'attempt':t['attempts'],'turnId':r['turnId'],'completedAt':r.get('completedAt'),'providerStatus':r.get('providerStatus')}))
                if t['workflow'].get('handoff_version')==2 and stop=='end_turn' and missing_local_handoff(text,self.store,t,t['attempts']) and not any(e['kind']=='worker_handoff_inline' for e in self.store.events(id,5000)):
                    self.store.event(id,'worker_handoff_inline','已确认 AS 自身快照读取失败；仅一次完整原文续做')
                    self.store.finish(id,'uncertain',status='queued',worker_unconfirmed=0,last_output=text,reason='AS 本轮文件无法读取，补全原文后续做',failures=0,next_at=0);return
                self.store.finish(id,'uncertain',status='review',worker_unconfirmed=0,last_output=text+'\n[stopReason='+stop+']',reason='已找回 Worker 原回合终态（'+stop+'），等待原主控判断',failures=0,next_at=0)
            elif status in ('running','input_required'):
                reason='Worker 仍在执行，正在等原回合结束；不会重复派发。' if status=='running' else 'Worker 正等待审批或回答；不会重复派发。'
                if status=='input_required' and self.worker_watch(t):
                    self.unknown_worker(t,reason,attention='input_required')
                else:self.store.finish(id,'uncertain',reason=reason,failures=0,next_at=time.time()+10)
            elif status=='idle' or (not receipt and status=='complete'):
                # The Host has verified no active work. The model, not a hard-coded
                # workflow, may examine the real local evidence before deciding.
                self.store.event(id,'worker_recovered','Native Worker idle; original completion receipt not verified. No replay.')
                self.store.finish(id,'uncertain',status='review',worker_unconfirmed=0,last_output='Worker 已空闲，无在途工作。上一轮因连接中断未收到完整回执。必须核对原有看板、实际修改和验收证据后判断；不要重复执行已完成条目。没有足够证据就明确说明缺口。',reason='Worker 已空闲，原回执缺失，交给监督 Agent 核实实际工作',next_at=0)
            else:self.unknown_worker(t,r.get('reason') or '未取得可信终态',attention='unrecoverable' if status=='unrecoverable' else None)
        except Exception as exc:
            self.store.event(id,'worker_observation_error',safe_error(exc))
            self.worker_observation(t,receipt,{'status':'unknown','reason':safe_error(exc)})
            self.unknown_worker(t,safe_error(exc),attention='permanent_error' if error_kind(exc)=='permanent' else None)

    def decision(self,config,cwd,prompt,parser,t,event_kind,context=None):
        # Repair malformed JSON once without redispatching the worker.
        prompt+=test_policy.boundary(t['workflow'])
        binding=t['workflow'].get('controller')
        with client(config,binding['project'] if binding else cwd) as c:
            sid=None if binding else c.session()
            retry_error=''
            for n in range(2):
                pid=getattr(getattr(c,'p',None),'pid',None)
                if not binding:self.store.event(t['id'],'judge_dispatch',json.dumps({'kind':event_kind,'round':n+1,'pid':pid}))
                last_activity=0.0
                def progress(u):
                    nonlocal last_activity
                    kind=u.get('sessionUpdate')
                    now=time.monotonic()
                    if kind in ('tool_call','tool_call_update','agent_message_chunk','plan') and now-last_activity>=10:
                        self.store.event(t['id'],'judge_activity',json.dumps({'kind':event_kind,'update':kind}))
                        last_activity=now
                if binding:
                    # Explicit task identity lets the same controller serve multiple
                    # user-authorized tasks safely; the decision remains model-owned.
                    boundary='\n原主控自动唤醒：任务 '+t['id']+'；目标工程 '+t['project']+'。本次只判断，不执行开发、不登记新任务、不调用 add/start/once 或派发命令。无通讯测试不免除验收条件；区分本地前端实现与真实跨部门联调，若缺失依赖让必需验收无法完成，列具体缺项并等待/卡住。'
                    if event_kind=='completion_review_raw':
                        prompt=prompt.replace('你在全新会话中只读复核','你在原主控会话中重新从事实出发只读复核')
                    if t['workflow'].get('handoff_version')==2:
                        def render(req_id):
                            if n and any(e['kind']=='controller_handoff_inline' for e in self.store.events(t['id'],5000)[-8:]):
                                return prompt+boundary
                            try:return controller_prompt(self.store,t,req_id,event_kind,prompt+boundary,context,n,retry_error)
                            except OSError:return prompt+boundary
                        result=native_round(self.store,t,c,event_kind+':'+str(n),render,progress)
                    else:result=native_round(self.store,t,c,event_kind+':'+str(n),prompt+boundary,progress)
                else:result=c.prompt(sid,prompt,progress)
                self.store.event(t['id'],event_kind,result.get('text',''))
                if result.get('stopReason')!='end_turn':
                    raise ValueError('supervisor did not end normally: '+str(result.get('stopReason')))
                try:
                    reported=self.store.controller_report(t['id'],result.get('_as_request_id')) if binding and t['workflow'].get('handoff_version')==2 else None
                    return parser(json.dumps(reported,ensure_ascii=False) if reported is not None else result.get('text',''),t['workflow'])
                except ValueError as exc:
                    if n:raise
                    self.store.event(t['id'],'decision_format_retry',safe_error(exc))
                    retry_error=safe_error(exc)
                    if t['workflow'].get('handoff_version')==2 and result.get('text','').strip().startswith(MARKER):
                        # A known ended turn requested inline context. No repeat
                        # on uncertainty; format retry contains the full original.
                        self.store.event(t['id'],'controller_handoff_inline','Original controller could not read context; retry full facts on same session.')
                    prompt='上条判断未通过校验。具体错误：'+safe_error(exc)+'。只重新输出同一事实判断的一个合法 JSON 对象，不调用工具、不执行开发；按原要求完整字段输出，显示字段保持简洁。\n'+prompt

    def judge(self,t):
        id=t['id']
        if not self.store.claim(id,t['status'],'judging',expected_updated=t['updated']):return
        if not t['workflow'].get('controller'):self.store.change(id,judgments=t['judgments']+1)
        before=self.all_events(id)
        last=before[-1]['seq'] if before else 0
        try:
            agents=self.agent_configs()
            if not self.test_allowed(t,agents):
                self.store.finish(id,'judging',status='blocked',reason='无通讯测试启动条件不满足（模式无效、Agent 未配置或默认隔离未核实），未调用模型');return
            board=self.task_board(t)
            cwd=t['project'] if board else Path(__file__).resolve().parents[1]
            worker_facts=self.store.worker_recovery_context(id)
            prompt=make_prompt(t,before)+self.family_context(t)+'\nWorker dispatch/recovery facts: '+json.dumps(worker_facts,ensure_ascii=False)+'\n'+RECOVERY_GUIDANCE+'\n面向人的信息与回执使用中文。'
            interruption=self.store.latest_controller_interruption(id)
            if interruption:prompt+='\nPrevious controller interruption (uncommitted, not a decision): '+json.dumps(interruption,ensure_ascii=False)
            if t['workflow'].get('controller'):prompt+='\n'+scheduled_wake.CONTRACT+scheduled_wake.context(t)
            if t.get('worker_unconfirmed'):prompt+='\nWorker 终态尚未核实。仅判断等待、核实步骤或需用户协助；wait 表示持续低频读取原执行回合直到真实终态，blocked 表示确有外部条件或需要用户处理；禁止继续派发和认定完成。'
            adapter=adapter_for(t['workflow'])
            if board:
                prompt+=adapter.judge_context(board)
            ctx={'board':adapter.judge_context(board) if board else None,'family':self.family_context(t)} if t['workflow'].get('handoff_version')==2 else None
            if self.store.get(id)['requested']=='cancel':
                self.store.finish(id,'judging',status='cancelled',reason='Cancelled before new judgment');return
            d=self.decision(agents[t['supervisor']],cwd,prompt,parse,t,'decision_raw',ctx)
            if d.get('wake') is not None and not t['workflow'].get('controller'):
                self.store.finish(id,'judging',status='blocked',reason='已拒绝计划核查：必须绑定原主控会话',next_at=1e20);return
            if self.store.get(id)['requested']=='cancel':
                self.store.finish(id,'judging',status='cancelled',reason='Original judgment ended; Worker already stopped');return
            if t.get('worker_unconfirmed'):
                if any(e['seq']>last for e in self.store.user_updates(id)):
                    self.store.finish(id,'judging',status='review',reason='有新用户指令，重新核实；原执行回合仍未结束',next_at=0);return
                receipt=self.recovery_receipt(t);user_seq=max((e['seq'] for e in self.store.user_updates(id)),default=0)
                watch={'session':t.get('session'),'attempt':t['attempts'],'request_id':(receipt or {}).get('request_id'),'user_seq':user_seq,'mode':'wait' if d['action']=='wait' else 'hold'}
                if d['action']=='wait':
                    self.store.finish(id,'judging',expected_user_seq=last,decision_event=d,watch_event=watch,status='uncertain',reason='主控决定等待原执行回合结束；'+d['reason'],next_at=time.time()+30,failures=0,evidence=t['evidence']);return
                self.store.finish(id,'judging',expected_user_seq=last,decision_event=d,watch_event=watch,status='uncertain',reason=d['reason'],next_at=1e20,evidence=t['evidence']);return
            if board:d=adapter.gate(t,board,d)
            if d['action']=='complete' and t['workflow'].get('completion_review'):
                # The workflow opts into an independent, fresh read-only pass.
                # The reviewer sees the original requirement and actual project
                # rather than trusting the first model's claim or a green board.
                if any(x['seq']>last for x in self.store.user_updates(id)):
                    self.store.finish(id,'judging',status='review',reason='有新消息，基于最新状态重新判断');return
                review_prompt=make_completion_prompt(t,before,d,board.read() if board else None)
                result=self.decision(agents[t['supervisor']],t['project'],review_prompt,parse_completion,t,'completion_review_raw',dict(ctx or {},proposed_decision=d))
                self.store.event(id,'completion_review',json.dumps(result,ensure_ascii=False))
                if result['action']!='pass':
                    evidence={k:v for k,v in d['evidence'].items() if k in result.get('checks',{})}
                    d={'action':'continue' if result['action']=='rework' else 'blocked','reason':result['reason'],'prompt':result.get('prompt',''),'evidence':evidence}
                    if result.get('wake') is not None:d['wake']=result['wake']
            if d.get('wake') is not None and not t['workflow'].get('controller'):
                self.store.finish(id,'judging',status='blocked',reason='已拒绝计划核查：必须绑定原主控会话',next_at=1e20);return
            after=self.store.user_updates(id)
            if any(e['seq']>last for e in after):
                self.store.finish(id,'judging',status='review',reason='有新消息，基于最新状态重新判断');return
            if t['workflow'].get('interface_version')==1 and 'status_report' not in d:
                d['status_report']={'summary':d['reason'][:120],'handled':'监督器已重新核对完成条件','next_step':d.get('prompt','')[:240]}
            state={'continue':'queued','wait':'waiting','blocked':'blocked','complete':'complete'}[d['action']]
            self.store.finish(id,'judging',expected_user_seq=last,decision_event=d,status=state,reason=d['reason'],prompt=d.get('prompt',''),evidence=d['evidence'],failures=0,next_at=0)
        except ControllerAwait as exc:
            self.store.event(id,'controller_wait',str(exc))
            if self.store.get(id)['requested']=='cancel':
                self.store.finish(id,'judging',status='judge_unavailable',reason='Cancellation pending; original controller outcome not verified',next_at=1e20)
            else:self.store.finish(id,'judging',status='review',reason=str(exc),next_at=time.time()+exc.retry_after)
        except ControllerInterrupted as exc:
            failures=t['failures']+1
            retry=failures<=MAX_RETRIES
            self.store.finish(id,'judging',controller_interruption_event=exc.facts,
                status='review' if retry else 'judge_unavailable',reason=str(exc) if retry else '原主控反复真实中断，达到自动重试上限；核实环境后明确继续原任务',
                failures=failures,next_at=retry_at(failures,30) if retry else 1e20)
        except ControllerUncertain as exc:
            self.store.event(id,'judge_error',str(exc))
            self.store.finish(id,'judging',status='judge_unavailable',reason=str(exc),next_at=1e20)
        except Exception as exc:
            msg=safe_error(exc)
            waiting_to_admit=scheduled_wake.active(t) and self.store.get(id).get('wake_id')==t.get('wake_id') and not controller_history(self.store,t)[0]
            if t['workflow'].get('controller') and (pending_durable_controller(self.store,t) or waiting_to_admit) and error_kind(exc)!='permanent':
                self.store.event(id,'controller_wait',msg)
                self.store.finish(id,'judging',status='review',reason=('计划核查尚未派发；仅低频核实原主控连接：' if waiting_to_admit else '原主控回执暂时无法读取；保持同一派发编号，仅低频核实：')+msg,next_at=time.time()+30)
                return
            self.store.event(id,'judge_error',msg)
            failures=t['failures']+1
            permanent=error_kind(exc)=='permanent' or failures>MAX_RETRIES
            next_at=1e20 if permanent else retry_at(failures,30)
            self.store.finish(id,'judging',status='judge_unavailable',reason=msg,next_at=next_at,failures=failures)

    def eligible(self):
        now=time.time()
        return [t for t in self.store.list() if scheduled_wake.due(t,now) or (t['next_at']<=now and ((not t.get('requested') and t['status'] in ('queued','review','judge_unavailable')) or (t['status']=='uncertain' and t.get('session') and (t['workflow'].get('controller') or t['workflow'].get('worker_surface') in ('native-create','native-existing')))))]
    def step(self,t):
        now=time.time()
        if scheduled_wake.due(t,now):
            if not self.store.activate_due_wake(t['id'],t['wake_id'],now):return
            t=self.store.get(t['id'])
        if t['status']=='queued':self.run_worker(t)
        elif t['status']=='uncertain':self.recover_worker(t)
        else:
            binding=t['workflow'].get('controller')
            if not binding:self.judge(t);return
            key=(t['supervisor'],binding['session'])
            with self._controller_lock_guard: lock=self._controller_locks.setdefault(key,threading.Lock())
            if not lock.acquire(blocking=False):return
            try:self.judge(t)
            finally:lock.release()
    def tick(self):
        for t in self.eligible():self.step(t)
    def serve(self,interval=2,parallel=4,heartbeat=lambda _:None,should_stop=lambda:False):
        self.store.recover()
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            active={};draining=False;next_dispatch=0.0
            while True:
                try:
                    draining=draining or should_stop()
                    heartbeat(draining)
                    for id,f in list(active.items()):
                        if f.done():f.result();active.pop(id)
                    if draining:
                        if not active:return
                    elif time.monotonic()>=next_dispatch:
                        next_dispatch=time.monotonic()+interval
                        for t in self.eligible():
                            if len(active)>=parallel or should_stop():break
                            if t['id'] not in active:active[t['id']]=pool.submit(self.step,t)
                    time.sleep(min(interval,2))
                except KeyboardInterrupt:
                    draining=True
