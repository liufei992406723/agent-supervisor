"""ACP bridge for an explicitly selected existing Codex Desktop session.

Uses the official queue CLI and read-only history RPCs. No Desktop owner takeover,
no new or resumed app-server thread, no claim that queue acceptance = execution.
"""
import argparse,json,os,pathlib,re,subprocess,sys,time,uuid
from codex_protocol import AppServer,ProtocolError,argv_prefix

TERMINAL={'completed','failed','interrupted'}
IN_FLIGHT={'inProgress','running','pending'}
def normalized(path):return pathlib.Path(path).resolve()
def output(m):print(json.dumps(m,ensure_ascii=False),flush=True)
def notify(sid,text):output({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':sid,'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':text}}}})
def verified_uuid(sid):
    try:return isinstance(sid,str) and str(uuid.UUID(sid))==sid.lower()
    except (ValueError,AttributeError):return False

def dispatch_id(value):
    return isinstance(value,str) and bool(re.fullmatch(r'[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',value))
def marker(value):return '[agent-supervisor dispatch='+value+']\n'
def durable_terminal(turn):
    # A cold readback server reconstructs an in-flight tail as interrupted
    # before Desktop persists turn/end. Only a durable end timestamp plus
    # duration is terminal evidence, never status alone.
    if not isinstance(turn,dict) or turn.get('status') not in TERMINAL:return False
    start,end,duration=(turn.get(k) for k in ('startedAt','completedAt','durationMs'))
    return type(start) is int and type(end) is int and type(duration) is int and start>0 and end>=start and duration>=0

def text_of(item):
    if item.get('type')!='userMessage':return None
    parts=item.get('content',[])
    if not isinstance(parts,list) or not parts or not all(isinstance(x,dict) and x.get('type')=='text' and isinstance(x.get('text'),str) for x in parts):return None
    return ''.join(x['text'] for x in parts)

class NativeQueue:
    def __init__(self,argv,timeout,poll_interval,native_thread=None):
        self.argv=argv;self.cwd=normalized(os.getcwd());self.timeout=timeout;self.interval=poll_interval;self.rpc=None;self.sid=None;self.failed=False;self.native_thread=native_thread
    def initialize(self):
        if self.rpc is not None:raise ProtocolError('already initialized')
        # Capability probe is read-only help, never a send or resume. No supported exact-thread queue => no native adapter.
        try:
            help_result=subprocess.run([*self.argv,'queue','--help'],cwd=str(self.cwd),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace',timeout=10,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
        except (OSError,subprocess.TimeoutExpired) as e:raise ProtocolError('official Codex queue capability unavailable') from e
        if help_result.returncode or not all(flag in help_result.stdout for flag in ('--thread','--message')):raise ProtocolError('official Codex exact-thread queue capability unavailable')
        self.rpc=AppServer(self.argv,self.cwd)
        # Listing is provider storage metadata, not a guarantee of visible UI; caller must verify it separately.
        return {'protocolVersion':1,'agentCapabilities':{'sessionCapabilities':{'list':{'exactSessionId':True},'resume':{}},'_meta':{'asNativeExisting':True,'asPromptEnabled':True,'asNativeQueueSafe':True,'asNativeReceipt':True,'asNativeDurableReceipt':True}},'agentInfo':{'name':'codex-existing-queue','version':'0.1.0'}}
    def exact_project(self,value):
        if not isinstance(value,str) or not value or normalized(value)!=self.cwd:raise ProtocolError('project mismatch')
    def check(self,sid,allow_busy=False):
        if not verified_uuid(sid):raise ProtocolError('existing native UUID required')
        if self.native_thread and sid!=self.native_thread:raise ProtocolError('session must match explicitly selected native UUID')
        t=self.rpc.call('thread/read',{'threadId':sid,'includeTurns':False}).get('thread',{})
        if t.get('id')!=sid or t.get('ephemeral') is not False:raise ProtocolError('persistent exact native thread required')
        self.exact_project(t.get('cwd'))
        if not allow_busy and t.get('status',{}).get('type') in ('active','systemError'):raise ProtocolError('provider reports thread active/error; wait before dispatch')
        return t
    def list(self,p):
        # Exact query avoids a potentially costly/global history search. It is supported by
        # AS extension `exactSessionId` or static --native-thread for older AS clients.
        self.exact_project(p.get('cwd'));sid=p.get('sessionId') or self.native_thread
        if not sid:raise ProtocolError('exact native UUID required; pass sessionId or configure --native-thread')
        if p.get('cursor'):return {'sessions':[],'nextCursor':None}
        t=self.check(sid,allow_busy=True)
        observed,baseline=self.readiness(sid,t)
        # Provider status is only the separate read connection's view, not the Desktop owner.
        row={'sessionId':sid,'cwd':str(self.cwd),'status':observed,
             'providerStatus':t.get('status',{}).get('type','unknown'),'desktopState':'unknown_desktop_state'}
        if isinstance(t.get('name'),str) and t['name']:row['title']=t['name']
        return {'sessions':[row],'nextCursor':None}
    def readiness(self,sid,t):
        """A durable boundary authorizes at most one exact-thread queue attempt, never asserts idle."""
        provider=t.get('status',{}).get('type')
        if provider=='active':return 'running',None
        if provider not in ('idle','notLoaded'):return 'unknown_desktop_state',None
        turns=self.turns(sid,1)
        if not isinstance(turns,list) or not turns or not isinstance(turns[0],dict):return 'unknown_desktop_state',None
        latest=turns[0];status=latest.get('status');tid=latest.get('id')
        if status in IN_FLIGHT:return 'running',None
        if not durable_terminal(latest) or not isinstance(tid,str) or not tid:return 'unknown_desktop_state',None
        items=self.page(sid,limit=1).get('data')
        if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict):return 'unknown_desktop_state',None
        item=items[0].get('item',{});baseline=item.get('id') if isinstance(item,dict) else None
        if not isinstance(baseline,str) or not baseline or items[0].get('turnId')!=tid:return 'unknown_desktop_state',None
        return 'queue_ready',baseline
    def resume(self,p):
        self.exact_project(p.get('cwd'));sid=p.get('sessionId');self.check(sid)
        if self.sid and sid!=self.sid:raise ProtocolError('one bound native session per adapter process')
        self.sid=sid;return {}
    def page(self,sid,limit=100,cursor=None):
        p={'threadId':sid,'sortDirection':'desc','limit':limit}
        if cursor:p['cursor']=cursor
        return self.rpc.call('thread/items/list',p)
    def turns(self,sid,limit=50):return self.rpc.call('thread/turns/list',{'threadId':sid,'sortDirection':'desc','limit':limit,'itemsView':'notLoaded'}).get('data',[])
    def new_items(self,sid,baseline):
        out=[];cursor=None;seen=set()
        for _ in range(10):
            page=self.page(sid,cursor=cursor)
            rows=page.get('data');
            if not isinstance(rows,list):raise ProtocolError('invalid persisted item page; outcome uncertain')
            for row in rows:
                item=row.get('item',{});rid=item.get('id')
                if rid==baseline:return out
                out.append(row)
            cursor=page.get('nextCursor')
            if not cursor:break
            if cursor in seen:raise ProtocolError('pagination cursor repeated; outcome uncertain')
            seen.add(cursor)
        raise ProtocolError('prior history boundary not found; outcome uncertain')
    def history_items(self,sid):
        rows=[];cursor=None;seen=set()
        for _ in range(10):
            page=self.page(sid,cursor=cursor);items=page.get('data')
            if not isinstance(items,list):raise ProtocolError('invalid persisted item page; outcome uncertain')
            rows.extend(items);cursor=page.get('nextCursor')
            if not cursor:return rows
            if cursor in seen:raise ProtocolError('pagination cursor repeated; outcome uncertain')
            seen.add(cursor)
        return rows

    def correlate(self,sid,rows,request,payload=None,strict_baseline=False):
        prefix=marker(request)
        hits=[i for i,row in enumerate(rows) if (text_of(row.get('item',{})) or '').startswith(prefix)]
        if len(hits)>1:return {'status':'unrecoverable','reason':'同一派发编号出现多个回执，无法安全关联'}
        if not hits:return {'status':'unknown','reason':'original dispatch marker not yet visible'}
        index=hits[0];row=rows[index];tid=row.get('turnId')
        if not tid or (payload is not None and text_of(row.get('item',{}))!=payload):return {'status':'unknown','reason':'original prompt or turn identity mismatch'}
        if any(r.get('item',{}).get('type')=='userMessage' for r in rows[:index]) or (strict_baseline and any(r.get('item',{}).get('type')=='userMessage' for r in rows[index+1:])):
            return {'status':'unrecoverable','reason':'已发现其他用户输入，不能把该回合当作原派发回执'}
        # No later foreign turn may be mistaken as the original dispatch.
        turns=self.turns(sid);latest=turns[0] if turns else {}
        if latest.get('id')!=tid:return {'status':'unknown','reason':'latest turn does not match original dispatch'}
        if latest.get('status') in IN_FLIGHT:return {'status':'running','turnId':tid}
        if not durable_terminal(latest):return {'status':'unknown','reason':'terminal receipt not durably persisted; separate readback can show provisional interruption','turnId':tid}
        status=latest['status']
        final=[r['item']['text'] for r in reversed(rows[:index]) if r.get('turnId')==tid and r.get('item',{}).get('type')=='agentMessage' and r['item'].get('phase')=='final_answer' and isinstance(r['item'].get('text'),str) and r['item']['text'].strip()]
        if status=='completed' and not final:return {'status':'unknown','reason':'durable completion without correlated final answer','turnId':tid}
        if status!='completed' and not final:
            final=[r['item']['text'] for r in reversed(rows[:index]) if r.get('turnId')==tid and r.get('item',{}).get('type')=='agentMessage' and isinstance(r['item'].get('text'),str) and r['item']['text'].strip()]
        # Confirm the persisted head has not changed during the correlated read.
        head=self.page(sid,limit=1).get('data')
        if not isinstance(head,list) or len(head)!=1 or not rows or head[0].get('turnId')!=rows[0].get('turnId') or head[0].get('item',{}).get('id')!=rows[0].get('item',{}).get('id'):
            return {'status':'unknown','reason':'persisted history changed during read'}
        return {'status':'complete','stopReason':'end_turn' if status=='completed' else status,'text':'\n'.join(final),'turnId':tid,'completedAt':latest['completedAt'],'providerStatus':status}

    def receipt(self,p):
        self.exact_project(p.get('cwd'));sid=p.get('sessionId');req=p.get('requestId')
        if not dispatch_id(req):raise ProtocolError('exact dispatch identity required')
        self.check(sid,allow_busy=True)
        return self.correlate(sid,self.history_items(sid),req)
    def queue(self,sid,payload):
        argv=[*self.argv,'queue','--thread',sid,'--message',payload]
        # Windows CreateProcess command-line upper bound; do not truncate or silently split prompts.
        if os.name=='nt' and len(subprocess.list2cmdline(argv).encode('utf-16-le'))//2>30000:raise ProtocolError('prompt too long for Codex queue command line; not dispatched')
        try:r=subprocess.run(argv,cwd=str(self.cwd),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
        except (OSError,subprocess.TimeoutExpired) as e:raise ProtocolError('queue result unknown; verify native session before retry') from e
        if r.returncode!=0:raise ProtocolError('queue command failed; verify native session before retry')
    def prompt(self,p):
        if self.failed:raise ProtocolError('previous dispatch uncertain; no retry from this connection')
        sid=p.get('sessionId')
        if self.sid is None or self.sid!=sid:raise ProtocolError('session not explicitly bound')
        thread=self.check(sid);blocks=p.get('prompt')
        if not isinstance(blocks,list) or not blocks or not all(isinstance(x,dict) and x.get('type')=='text' and isinstance(x.get('text'),str) for x in blocks):raise ProtocolError('text-only prompt required')
        text='\n'.join(x['text'] for x in blocks)
        # Re-check identical durable boundary immediately before dispatch. No assertion of actual Desktop idle.
        observed,baseline=self.readiness(sid,thread)
        if observed!='queue_ready' or not baseline:raise ProtocolError('native exact-thread queue not ready; verify current Desktop and persisted history boundary before dispatch')
        request=p.get('_meta',{}).get('asDispatchId') or uuid.uuid4().hex
        if not dispatch_id(request):raise ProtocolError('invalid exact dispatch identity')
        # Durable caller identity is recorded by AS before this call. The bridge
        # never invents a different id or resends a previously observed one.
        if any((text_of(r.get('item',{})) or '').startswith(marker(request)) for r in self.history_items(sid)):
            raise ProtocolError('dispatch marker already present; never resend')
        payload=marker(request)+text
        self.failed=True # any queue failure, timeout or ambiguity must require reconciliation, never resend
        self.queue(sid,payload)
        deadline=time.monotonic()+self.timeout;unknown_count=0
        while time.monotonic()<deadline:
            rows=self.new_items(sid,baseline)
            r=self.correlate(sid,rows,request,payload,strict_baseline=True)
            if r.get('status')=='complete':
                if r['text']:notify(sid,r['text'])
                self.failed=False
                return {'stopReason':r['stopReason'],'_meta':{'turnId':r['turnId'],'completedAt':r['completedAt'],'providerStatus':r['providerStatus']}}
            if r.get('status')=='unrecoverable':raise ProtocolError(r['reason'])
            if r.get('status')=='running':unknown_count=0
            else:
                unknown_count+=1
                if unknown_count>=4:raise ProtocolError('原始回合终态未核实；保留同一派发编号，交监督器有界核实：'+str(r.get('reason','')))
            time.sleep(min(self.interval,max(0,deadline-time.monotonic())))
        raise ProtocolError('queued message not confirmed complete; native session may still execute, verify before retry')
    def handle(self,m):
        method=m.get('method');p=m.get('params',{})
        if method=='initialize':return self.initialize()
        if not self.rpc:raise ProtocolError('initialize required')
        if method=='session/new':raise ProtocolError('native queue adapter requires explicitly existing visible thread; automatic creation unsupported')
        if method=='session/list':return self.list(p)
        if method=='session/asReceipt':return self.receipt(p)
        if method=='session/resume':return self.resume(p)
        if method=='session/prompt':return self.prompt(p)
        raise ProtocolError('unsupported ACP method')
    def close(self):
        if self.rpc:self.rpc.close()

def main():
    sys.stdin.reconfigure(encoding='utf-8');sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser(description='Official Codex queue/readback bridge for existing native sessions only');p.add_argument('--codex-argv-json',required=True);p.add_argument('--native-thread');p.add_argument('--timeout',type=float,default=900);p.add_argument('--poll-interval',type=float,default=2);a=p.parse_args()
    if a.native_thread and not verified_uuid(a.native_thread):p.error('valid native thread UUID required')
    if a.timeout<=0 or a.poll_interval<=0:p.error('positive timeout and poll interval required')
    b=NativeQueue(argv_prefix(a.codex_argv_json),a.timeout,a.poll_interval,a.native_thread)
    try:
        for line in sys.stdin:
            try:m=json.loads(line)
            except ValueError:continue
            if not isinstance(m,dict) or 'id' not in m:continue
            try:output({'jsonrpc':'2.0','id':m['id'],'result':b.handle(m)})
            except ProtocolError as e:output({'jsonrpc':'2.0','id':m['id'],'error':{'code':-32000,'message':str(e)}})
            except Exception:output({'jsonrpc':'2.0','id':m['id'],'error':{'code':-32000,'message':'Codex bridge failed; no automatic retry'}})
    finally:b.close()
if __name__=='__main__':main()
