"""ACP adapter for a standalone Codex App Server (not a Desktop-visible bridge)."""
import argparse,json,os,sys,time
from pathlib import Path
from codex_protocol import AppServer,ProtocolError,argv_prefix
from codex_queue import output,notify,verified_uuid

class Background:
    def __init__(self,argv,role,timeout,write_roots):
        self.argv=argv;self.role=role;self.timeout=timeout;self.cwd=Path.cwd().resolve();self.rpc=None;self.sid=None;self.failed=False
        if role=='judge' and write_roots:raise ValueError('read-only judge cannot receive writable roots')
        self.roots=sorted({str(self.cwd),*(str(Path(x).resolve()) for x in write_roots)}) if role=='worker' else []
        self.policy={'type':'readOnly','networkAccess':False} if role=='judge' else {'type':'workspaceWrite','networkAccess':False,'writableRoots':self.roots,'excludeTmpdirEnvVar':True,'excludeSlashTmp':True}
    def initialize(self):
        if self.rpc:raise ProtocolError('already initialized')
        self.rpc=AppServer(self.argv,self.cwd)
        caps={'resume':{}} if self.role=='worker' else {}
        return {'protocolVersion':1,'agentCapabilities':{'sessionCapabilities':caps},'agentInfo':{'name':'codex-standalone-app-server','version':'0.1.0'}}
    def project(self,value):
        if not value or Path(value).resolve()!=self.cwd:raise ProtocolError('project mismatch')
    def request_options(self):
        opts={'cwd':str(self.cwd),'approvalPolicy':'never','sandbox':'read-only' if self.role=='judge' else 'workspace-write'}
        if self.role=='worker':opts['config']={'sandbox_workspace_write':{'writable_roots':self.roots,'network_access':False,'exclude_tmpdir_env_var':True,'exclude_slash_tmp':True}}
        return opts
    def verified(self,r,expected=None):
        t=r.get('thread',{});sid=t.get('id');self.project(t.get('cwd'));self.project(r.get('cwd'))
        if not verified_uuid(sid) or (expected and sid!=expected):raise ProtocolError('thread ID mismatch')
        if t.get('ephemeral')!=(self.role=='judge'):raise ProtocolError('unexpected session persistence mode')
        if t.get('status',{}).get('type')!='idle':raise ProtocolError('thread is not idle')
        policy=r.get('sandbox',{})
        if r.get('approvalPolicy')!='never' or policy.get('type')!=self.policy['type'] or policy.get('networkAccess') is not False:raise ProtocolError('effective Codex approval/sandbox/network policy does not match requested limits')
        if self.role=='worker':
            actual=policy.get('writableRoots')
            if not isinstance(actual,list) or not set(str(Path(x).resolve()) for x in actual).issubset(set(self.roots)):raise ProtocolError('unexpected effective writable roots')
        self.sid=sid;return sid
    def session(self,p,resume=False):
        self.project(p.get('cwd'))
        if self.sid:raise ProtocolError('only one session per bridge process')
        options=self.request_options();before=self.rpc.denied_requests
        if resume:
            if self.role!='worker':raise ProtocolError('judge sessions cannot resume')
            sid=p.get('sessionId')
            if not verified_uuid(sid):raise ProtocolError('stored Codex UUID required')
            t=self.rpc.call('thread/read',{'threadId':sid,'includeTurns':False}).get('thread',{})
            if t.get('id')!=sid or t.get('ephemeral') is not False:raise ProtocolError('stored session mismatch')
            self.project(t.get('cwd'))
            if t.get('status',{}).get('type') not in ('notLoaded','idle'):raise ProtocolError('stored session active or invalid')
            r=self.rpc.call('thread/resume',dict(options,threadId=sid,excludeTurns=True));self.verified(r,sid)
            if self.rpc.denied_requests!=before:raise ProtocolError('server request denied while resuming')
            return {}
        r=self.rpc.call('thread/start',dict(options,ephemeral=self.role=='judge'));sid=self.verified(r)
        if self.rpc.denied_requests!=before:raise ProtocolError('server request denied while opening')
        return {'sessionId':sid}
    def prompt(self,p):
        if self.failed:raise ProtocolError('previous turn unconfirmed; no repeat dispatch')
        sid=p.get('sessionId');blocks=p.get('prompt')
        if not self.sid or sid!=self.sid:raise ProtocolError('unbound session')
        if not isinstance(blocks,list) or not blocks or not all(isinstance(x,dict) and x.get('type')=='text' and isinstance(x.get('text'),str) for x in blocks):raise ProtocolError('text-only prompt required')
        self.failed=True;events=[];before=self.rpc.denied_requests
        r=self.rpc.call('turn/start',{'threadId':sid,'input':[{'type':'text','text':'\n'.join(x['text'] for x in blocks)}],'cwd':str(self.cwd),'approvalPolicy':'never','sandboxPolicy':self.policy},on_notification=events.append).get('turn',{})
        tid=r.get('id')
        if not isinstance(tid,str) or not tid:raise ProtocolError('turn start receipt missing ID; outcome uncertain')
        messages={};completion=None;deadline=time.monotonic()+self.timeout
        def event(m):
            nonlocal completion
            p=m.get('params',{})
            if p.get('threadId')!=sid:return
            if m.get('method')=='item/completed' and p.get('turnId')==tid:
                i=p.get('item',{});k=i.get('id')
                if k and i.get('type')=='agentMessage' and isinstance(i.get('text'),str):messages[k]=i['text']
            elif m.get('method')=='turn/completed' and p.get('turn',{}).get('id')==tid:completion=p['turn']
        for m in events:event(m)
        while completion is None:event(self.rpc.next(deadline))
        if self.rpc.denied_requests!=before:raise ProtocolError('app-server requested approval/interaction; denied and turn requires review')
        if completion.get('status')!='completed':raise ProtocolError('Codex turn did not complete; no automatic retry')
        for i in completion.get('items',[]):
            k=i.get('id')
            if k and i.get('type')=='agentMessage' and isinstance(i.get('text'),str):messages[k]=i['text']
        text='\n'.join(x for x in messages.values() if x)
        if not text:raise ProtocolError('no committed visible result; do not claim completed')
        notify(sid,text);self.failed=False;return {'stopReason':'end_turn'}
    def handle(self,m):
        method=m.get('method');p=m.get('params',{})
        if method=='initialize':return self.initialize()
        if not self.rpc:raise ProtocolError('initialize required')
        if method=='session/new':return self.session(p)
        if method=='session/resume':return self.session(p,resume=True)
        if method=='session/prompt':return self.prompt(p)
        raise ProtocolError('unsupported ACP method; standalone sessions have no native list capability')
    def close(self):
        if self.rpc:self.rpc.close()

def main():
    sys.stdin.reconfigure(encoding='utf-8');sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser(description='Standalone official Codex background adapter');p.add_argument('--codex-argv-json',required=True);p.add_argument('--role',choices=['worker','judge'],required=True);p.add_argument('--timeout',type=float,default=900);p.add_argument('--write-root',action='append',default=[]);a=p.parse_args()
    if a.timeout<=0:p.error('positive timeout required')
    b=Background(argv_prefix(a.codex_argv_json),a.role,a.timeout,a.write_root)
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
