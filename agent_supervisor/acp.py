import json, queue, subprocess, threading, time, shutil, os
from collections import deque
from pathlib import Path

class AgentError(RuntimeError):pass
def launch(argv,cwd,env=None):
    if not isinstance(argv,list) or not argv or not all(isinstance(x,str) and x for x in argv):raise ValueError('command must be argv array')
    exe=shutil.which(argv[0]) or argv[0]
    args=[exe,*argv[1:]]
    # Executable/script selected by local owner, never by model output.
    if os.name=='nt' and Path(exe).suffix.lower() in ('.cmd','.bat'):
        if any(any(c in a for c in '&|<>^%\n\r') for a in args):raise ValueError('unsafe batch argv; use an executable or explicit trusted wrapper')
        args=[os.environ.get('COMSPEC','cmd.exe'),'/d','/s','/c','"'+subprocess.list2cmdline(args)+'"']
    if env is not None and (not isinstance(env,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in env.items())):raise ValueError('invalid adapter environment')
    flags={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
    return subprocess.Popen(args,cwd=str(cwd),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace',bufsize=1,env=dict(os.environ,**(env or {})),**flags)

class AcpClient:
    def __init__(self,argv,cwd,timeout=1800,env=None,initialize_timeout=60,session_timeout=90):
        self.argv=argv;self.cwd=str(Path(cwd).resolve());self.timeout=timeout;self.env=env
        self.initialize_timeout=initialize_timeout;self.session_timeout=session_timeout
        self.cancel_check=None;self.messages=queue.Queue();self.id=0;self.p=None;self.cap={};self.stderr_tail=deque(maxlen=8)
    def __enter__(self):
        self.p=launch(self.argv,self.cwd,self.env)
        threading.Thread(target=self._read,daemon=True).start()
        threading.Thread(target=self._drain_stderr,daemon=True).start()
        try:
            v=self.call('initialize',{'protocolVersion':1,'clientCapabilities':{},'clientInfo':{'name':'agent-supervisor','version':'0.2.0'}},timeout=self.initialize_timeout)
            if v.get('protocolVersion')!=1:raise AgentError('unsupported ACP protocol')
            self.cap=v.get('agentCapabilities',{})
            return self
        except BaseException:
            self.close();raise
    def _drain_stderr(self):
        for line in self.p.stderr:self.stderr_tail.append(line.strip()[:500])
    def _read(self):
        try:
            for line in self.p.stdout:
                try:
                    value=json.loads(line)
                    if isinstance(value,dict):self.messages.put(value)
                except ValueError:continue
        finally:self.messages.put(None)
    def send(self,msg):
        self.p.stdin.write(json.dumps(msg,ensure_ascii=False)+'\n');self.p.stdin.flush()
    def call(self,method,params,on_update=None,timeout=None):
        self.id+=1; rid=self.id
        self.send({'jsonrpc':'2.0','id':rid,'method':method,'params':params})
        deadline=time.monotonic()+(timeout or self.timeout)
        cancel_check=self.cancel_check if method=='session/prompt' else None
        cancel_checked=False
        while True:
            left=deadline-time.monotonic()
            if left<=0:raise AgentError('ACP timeout: '+method)
            try:
                r=self.messages.get(timeout=min(left,.25) if cancel_check and not cancel_checked else left)
            except queue.Empty:
                if not cancel_check or cancel_checked:raise AgentError('ACP timeout: '+method)
                # Same active prompt/connection; no second RPC reader and no replay.
                # Prioritize queued response before sending a cancellation notification.
                action=cancel_check()
                if action is not None:
                    cancel_checked=True
                    if action:
                        cancel_params={'sessionId':params['sessionId']}
                        if params.get('_meta',{}).get('asDispatchId'):
                            cancel_params['_meta']={'asDispatchId':params['_meta']['asDispatchId']}
                        self.send({'jsonrpc':'2.0','method':'session/cancel','params':cancel_params})
                continue
            if r is None:raise AgentError('ACP transport closed: '+method+' (exit '+str(self.p.poll())+')')
            if 'method' in r:
                if 'id' in r:
                    if r['method']=='session/request_permission':
                        reply={'jsonrpc':'2.0','id':r['id'],'result':{'outcome':{'outcome':'cancelled'}}}
                    else:reply={'jsonrpc':'2.0','id':r['id'],'error':{'code':-32601,'message':'Client method not supported'}}
                    self.send(reply)
                elif r['method']=='session/update' and on_update:
                    on_update(r.get('params',{}).get('update',{}))
            elif r.get('id')==rid:
                if 'error' in r:raise AgentError(str(r['error'].get('message','ACP error')))
                return r.get('result',{})
            if cancel_check and not cancel_checked:
                action=cancel_check()
                if action is not None:
                    cancel_checked=True
                    if action:
                        cancel_params={'sessionId':params['sessionId']}
                        if params.get('_meta',{}).get('asDispatchId'):
                            cancel_params['_meta']={'asDispatchId':params['_meta']['asDispatchId']}
                        self.send({'jsonrpc':'2.0','method':'session/cancel','params':cancel_params})
    def session(self,existing=None):
        p={'cwd':self.cwd,'mcpServers':[]}
        if existing:
            caps=self.cap.get('sessionCapabilities',{})
            if 'resume' in caps and caps['resume'] is not None:method='session/resume'
            elif self.cap.get('loadSession'):method='session/load'
            else:raise AgentError('adapter does not advertise persistent session resume/load')
            self.call(method,dict(p,sessionId=existing),timeout=self.session_timeout);return existing
        return self.call('session/new',p,timeout=self.session_timeout)['sessionId']
    def prompt(self,sid,text,on_update=None,request_id=None):
        chunks=[]
        def callback(u):
            if u.get('sessionUpdate')=='agent_message_chunk' and u.get('content',{}).get('type')=='text':
                chunks.append(u['content']['text'])
            if on_update:on_update(u)
        params={'sessionId':sid,'prompt':[{'type':'text','text':text}]}
        if request_id:params['_meta']={'asDispatchId':request_id}
        result=self.call('session/prompt',params,callback)
        return dict(result,text=''.join(chunks))
    def close(self):
        if self.p:
            try:self.p.stdin.close();self.p.wait(timeout=2)
            except (OSError,subprocess.TimeoutExpired):
                self.p.terminate()
                try:self.p.wait(timeout=3)
                except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
            for f in (self.p.stdout,self.p.stderr):
                if f:f.close()
    def __exit__(self,*exc):self.close()

class CommandClient:
    """One-shot local bridge. stdin JSON request, stdout one JSON response."""
    def __init__(self,argv,cwd,timeout=1800,env=None):
        self.argv=argv;self.cwd=str(cwd);self.timeout=timeout;self.env=env
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def session(self,existing=None):
        # Bridge must use this opaque identifier as stable mapping to its own session.
        import uuid
        return existing or str(uuid.uuid4())
    def prompt(self,sid,text,on_update=None):
        p=launch(self.argv,self.cwd,self.env)
        try:out,_=p.communicate(json.dumps({'sessionId':sid,'cwd':self.cwd,'prompt':text},ensure_ascii=False)+'\n',timeout=self.timeout)
        except subprocess.TimeoutExpired:
            p.kill();p.communicate();raise AgentError('command adapter timeout')
        if p.returncode:raise AgentError('command adapter failed: exit '+str(p.returncode))
        r=json.loads(out)
        if not isinstance(r,dict) or not isinstance(r.get('text'),str) or not isinstance(r.get('stopReason'),str):raise AgentError('bad command adapter response')
        return r

def client(config,cwd):
    if isinstance(config,list):config={'type':'acp','command':config}
    cls={'acp':AcpClient,'command':CommandClient}.get(config.get('type'))
    if cls is None:raise ValueError('unknown adapter')
    extra={'env':config.get('env')}
    if cls is AcpClient:extra.update(initialize_timeout=config.get('initialize_timeout',60),session_timeout=config.get('session_timeout',90))
    return cls(config['command'],cwd,config.get('timeout',1800),**extra)

def require_native_creation(connection):
    meta=getattr(connection,'cap',{}).get('_meta',{})
    if not isinstance(meta,dict) or not all(meta.get(k) is True for k in ('asNativeVisible','asNativeCreate','asPromptEnabled')):
        raise ValueError('native automatic creation is not supported or not enabled by this adapter; explicitly select a supported visible session or do not launch')

def verify_native_creation(config,cwd):
    if not isinstance(config,dict) or config.get('type')!='acp':
        raise ValueError('native automatic creation requires an adapter with explicit native capability')
    with client(config,cwd) as c:require_native_creation(c)

def find_existing_session(c,cwd,sid,allow_busy=False):
    """Read-only exact identity check against the provider; no new/load/prompt."""
    if not isinstance(sid,str) or not sid.strip() or len(sid)>200:
        raise ValueError('invalid existing session id')
    target=Path(cwd).resolve()
    if not target.is_dir():raise ValueError('project directory does not exist')
    caps=c.cap.get('sessionCapabilities',{})
    if caps.get('list') is None or (caps.get('resume') is None and not c.cap.get('loadSession')):
        raise ValueError('provider does not advertise list and resume; existing session cannot be verified')
    cursor=None;seen=set()
    for _ in range(100):
        params={'cwd':str(target)}
        list_cap=caps.get('list')
        if isinstance(list_cap,dict) and list_cap.get('exactSessionId') is True:params['sessionId']=sid
        if cursor:params['cursor']=cursor
        result=c.call('session/list',params,timeout=30)
        for row in result.get('sessions',[]):
            if row.get('sessionId')!=sid:continue
            if not row.get('cwd') or Path(row['cwd']).resolve()!=target:
                raise ValueError('native session belongs to a different project')
            if not allow_busy and str(row.get('status','')).lower() in ('running','busy','active','inprogress','input_required'):
                raise ValueError('native session is busy; wait for its turn to finish')
            return row
        cursor=result.get('nextCursor')
        if not cursor or cursor in seen:break
        seen.add(cursor)
    raise ValueError('native session not found for the selected project; no background replacement created')

def require_native_controller(c):
    meta=getattr(c,'cap',{}).get('_meta',{})
    if not (meta.get('asNativeVisible') is True or meta.get('asNativeExisting') is True) or meta.get('asPromptEnabled') is not True:
        raise ValueError('adapter cannot wake the original native controller; no background replacement')
    return meta

def verify_existing_session(config,cwd,sid):
    if not isinstance(config,dict) or config.get('type')!='acp':
        raise ValueError('adapter does not support native session discovery')
    with client(config,Path(cwd).resolve()) as c:
        row=find_existing_session(c,cwd,sid)
        if getattr(c,'cap',{}).get('_meta',{}).get('asNativeQueueSafe') is True and row.get('status')!='queue_ready':
            raise ValueError('执行会话尚未核实持久化终态，不派发；请等待原会话结束')
        return row

def verify_controller(config,cwd,sid):
    if not isinstance(config,dict) or config.get('type')!='acp':
        raise ValueError('controller requires an existing visible native adapter')
    with client(config,Path(cwd).resolve()) as c:
        meta=require_native_controller(c)
        row=find_existing_session(c,cwd,sid,allow_busy=True)
        status=str(row.get('status','unknown')).lower()
        if meta.get('asNativeState') is True:
            status=c.call('session/asState',{'cwd':str(Path(cwd).resolve()),'sessionId':sid},timeout=30).get('status','unknown')
        # A native controller can register a task while its own current turn
        # is active. Exact cold readback proves identity, not dispatch readiness.
        cold_identity=(status=='unknown_desktop_state' and row.get('providerStatus')=='notLoaded' and meta.get('asNativeQueueSafe') is True and meta.get('asNativeDurableReceipt') is True)
        if status not in ('idle','running','busy','active','inprogress','input_required','complete','completed') and not (status=='queue_ready' and meta.get('asNativeQueueSafe') is True) and not cold_identity:
            raise ValueError('cannot confirm original controller readiness; no background model or unverified task launch')
        return row
