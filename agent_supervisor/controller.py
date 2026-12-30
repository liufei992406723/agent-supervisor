"""Transport for the original controller; the runtime never creates a controller."""
import json,time,uuid
from .acp import find_existing_session,require_native_controller
from .scheduled_wake import active as scheduled_active

class ControllerAwait(Exception):
    def __init__(self,message,retry_after=10):
        super().__init__(message);self.retry_after=retry_after
class ControllerUncertain(Exception):
    pass
class ControllerInterrupted(Exception):
    # Only after the exact native turn has a verified terminal failure/interruption.
    def __init__(self,store,t,req,result):
        super().__init__('原主控判断已真实停止；保留原回执，重新核对最新事实，不重派 Worker')
        self.facts={'request_id':req['request_id'],'session':req['session'],
                    'stop_reason':result.get('stopReason'),'terminal_text':result.get('text',''),
                    'uncommitted_report':store.controller_report(t['id'],req['request_id'])}

def history(store,t):
    rows=store.controller_history_events(t['id'])
    requests={};results={}
    for e in rows:
        if e['kind'] not in ('controller_dispatch','controller_result'):continue
        value=json.loads(e['body'])
        if e['kind']=='controller_dispatch':requests[value['key']]=value
        else:results[value['request_id']]=value['result']
    return requests,results

def pending_durable_controller(store,t):
    requests,results=history(store,t)
    seen={e['body'] for e in store.controller_history_events(t['id']) if e['kind']=='controller_receipt_unknown'}
    return any(req['request_id'] not in results and (req.get('durable') is True or req['request_id'] in seen) for req in requests.values())

def persist_result(store,t,req,result):
    value={'text':result.get('text',''),'stopReason':result.get('stopReason','unknown')}
    store.event(t['id'],'controller_result',json.dumps({'request_id':req['request_id'],'result':value},ensure_ascii=False))
    return value

def native_round(store,t,c,key,prompt,progress):
    binding=t['workflow']['controller'];sid=binding['session'];cwd=binding['project']
    meta=require_native_controller(c)
    row=find_existing_session(c,cwd,sid,allow_busy=True)
    state=str(row.get('status','unknown')).lower()
    if meta.get('asNativeState') is True:
        state=c.call('session/asState',{'cwd':cwd,'sessionId':sid},timeout=30).get('status','unknown')
    requests,results=history(store,t)
    # Resolve an earlier in-flight wake before any new prompt, including a
    # final-review wake after an interrupted first-decision cycle.
    for req in requests.values():
        if req['request_id'] in results:continue
        if meta.get('asNativeReceipt') is True:
            r=c.call('session/asReceipt',{'cwd':cwd,'sessionId':sid,'requestId':req['request_id']},timeout=45)
            if r.get('status')=='complete' and r.get('stopReason')=='end_turn' and isinstance(r.get('text'),str) and r['text'].strip():
                results[req['request_id']]=persist_result(store,t,req,r)
                continue
            if r.get('status')=='complete' and r.get('stopReason') in ('failed','interrupted') and meta.get('asNativeDurableReceipt') is True:
                persisted=persist_result(store,t,req,r)
                raise ControllerInterrupted(store,t,req,persisted)
            if meta.get('asNativeDurableReceipt') is True and r.get('status')=='unrecoverable':
                raise ControllerUncertain('原主控原回执无法安全关联：'+str(r.get('reason',''))[:300]+'；需要核实，不会自动重发。')
            if r.get('status') in ('running','input_required') or state in ('running','busy','active','inprogress','input_required'):
                raise ControllerAwait('原主控会话仍在处理已派发判断，等原回执；不会重复唤醒。')
            if meta.get('asNativeDurableReceipt') is True:
                if not any(e['kind']=='controller_receipt_unknown' and e['body']==req['request_id'] for e in store.controller_history_events(t['id'])):
                    store.event(t['id'],'controller_receipt_unknown',req['request_id'])
                reported=store.controller_report(t['id'],req['request_id']) is not None
                reason='已收到原主控的结构化判断，等待同一回合的真实终态回执。' if reported else '等待已派发原主控的原始回执；当前终态未核实。'
                raise ControllerAwait(reason+'仅低频读取同一派发编号，不再次唤醒。',retry_after=15)
        elif state in ('running','busy','active','inprogress','input_required'):
            raise ControllerAwait('原主控会话仍有在途工作，等待回执；不会重复唤醒。')
        raise ControllerUncertain('原主控回执无法核实。确认原会话已空闲后使用 reconcile-controller <任务ID> --confirmed-no-inflight；不会自动重发。')
    user_seq=max((e['seq'] for e in store.user_updates(t['id'])),default=0)
    if requests and any(req.get('user_seq',0)!=user_seq for req in requests.values()):
        store.event(t['id'],'controller_reset','New user instruction; prior controller results superseded after confirmed receipt.')
        raise ControllerAwait('有新用户指令，使用原主控会话重新判断最新状态。')
    prior=requests.get(key)
    if prior:
        result=results[prior['request_id']]
        if prior.get('durable') is True and result.get('stopReason') in ('failed','interrupted'):
            raise ControllerInterrupted(store,t,prior,result)
        return dict(result,_as_request_id=prior['request_id'])
    if state in ('running','busy','active','inprogress','input_required'):
        raise ControllerAwait('原主控会话正在处理其他消息或等待回答，空闲后自动唤醒。')
    if scheduled_active(t) and state in ('unknown','unknown_desktop_state') and row.get('providerStatus')!='systemError':
        raise ControllerAwait('计划核查已到期，原主控是否可用尚未核实；仅低频读取同一原会话状态，不派发。',retry_after=30)
    if state=='unknown_desktop_state' and row.get('providerStatus')=='notLoaded' and meta.get('asNativeDurableReceipt') is True:
        rows=store.events(t['id'],5000);boundary=max((e['seq'] for e in rows if e['kind'] in ('decision','controller_reset','controller_dispatch')),default=0)
        n=sum(e['kind']=='controller_surface_unknown' and e['seq']>boundary for e in rows)+1
        store.event(t['id'],'controller_surface_unknown',sid)
        if n<4:raise ControllerAwait('原主控当前轮终态尚未持久化，短时核实原会话；不抢占或另开会话。')
    if state not in ('idle','complete','completed') and not (state=='queue_ready' and meta.get('asNativeQueueSafe') is True):
        raise ControllerUncertain('无法确认原主控会话空闲；请核对该会话与连接，之后恢复任务。不会创建后台替代会话。')
    actual=c.session(sid)
    if actual!=sid:raise ControllerUncertain('原主控会话 ID 不匹配，已停止唤醒。')
    req={'key':key,'request_id':uuid.uuid4().hex,'user_seq':user_seq,'session':sid,'durable':meta.get('asNativeDurableReceipt') is True}
    # Render the request-specific prompt before recording/dispatching it.
    rendered=prompt(req['request_id']) if callable(prompt) else prompt
    if scheduled_active(t):
        req['wake_id']=t['wake_id']
        if not store.admit_scheduled_controller(t['id'],req,t['wake_id']):
            raise ControllerAwait('计划核查已被新指令、暂停或取消替代，不发送旧核查。')
    else:
        store.event(t['id'],'controller_dispatch',json.dumps(req))
        if key=='decision_raw:0':store.change(t['id'],judgments=store.get(t['id'])['judgments']+1)
    try:
        result=c.prompt(sid,rendered,progress,request_id=req['request_id']) if meta.get('asNativeReceipt') is True else c.prompt(sid,rendered,progress)
    except Exception as exc:
        # Never repeat a possibly delivered model turn.
        raise ControllerAwait('原主控连接中断，查询同一回合回执；不会重复唤醒。') from exc
    persisted=persist_result(store,t,req,result)
    if meta.get('asNativeDurableReceipt') is True and persisted.get('stopReason') in ('failed','interrupted'):
        raise ControllerInterrupted(store,t,req,persisted)
    return dict(persisted,_as_request_id=req['request_id'])
