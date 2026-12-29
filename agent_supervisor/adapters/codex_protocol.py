"""Minimal official Codex App Server JSONL client, with no permission grants."""
import json, os, queue, subprocess, threading, time

class ProtocolError(RuntimeError):pass

def argv_prefix(value):
    result=json.loads(value)
    if not isinstance(result,list) or not result or not all(isinstance(x,str) and x for x in result):raise ValueError('Codex command must be a nonempty JSON argv array')
    return result

def spawn(argv,cwd):
    return subprocess.Popen(argv,cwd=str(cwd),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)

class AppServer:
    def __init__(self,argv,cwd):
        self.p=spawn([*argv,'app-server','--listen','stdio://'],cwd);self.q=queue.Queue();self.seq=0;self.denied_requests=0
        threading.Thread(target=self.read,daemon=True).start()
        threading.Thread(target=self.drain,daemon=True).start()
        try:
            self.call('initialize',{'clientInfo':{'name':'agent-supervisor','version':'0.1.0'}})
            self.send({'method':'initialized','params':{}})
        except BaseException:self.close();raise
    def read(self):
        try:
            for line in self.p.stdout:
                try:m=json.loads(line)
                except ValueError:self.q.put(ProtocolError('invalid app-server JSONL'));continue
                if isinstance(m,dict):self.q.put(m)
        finally:self.q.put(None)
    def drain(self):
        for _ in self.p.stderr:pass # do not persist raw provider logs or credentials
    def send(self,m):
        try:self.p.stdin.write(json.dumps(m,ensure_ascii=False)+'\n');self.p.stdin.flush()
        except (BrokenPipeError,OSError) as e:raise ProtocolError('app-server transport closed') from e
    def next(self,deadline):
        while True:
            left=deadline-time.monotonic()
            if left<=0:raise ProtocolError('app-server response timeout')
            try:m=self.q.get(timeout=left)
            except queue.Empty:raise ProtocolError('app-server response timeout')
            if m is None:raise ProtocolError('app-server transport closed')
            if isinstance(m,Exception):raise m
            if 'method' in m and 'id' in m:
                self.denied_requests+=1
                # For background protocol clients: no shell/files/approval/elicitation delegation.
                self.send({'id':m['id'],'error':{'code':-32601,'message':'Client does not grant server requests'}})
                continue
            return m
    def call(self,method,params,timeout=20,on_notification=None):
        self.seq+=1;rid=self.seq;self.send({'id':rid,'method':method,'params':params});end=time.monotonic()+timeout
        while True:
            m=self.next(end)
            if m.get('id')==rid and 'method' not in m:
                if 'error' in m:raise ProtocolError(method+' rejected by app-server (code '+str(m['error'].get('code'))+')')
                r=m.get('result');return r if isinstance(r,dict) else {}
            if 'method' in m and on_notification:on_notification(m)
    def close(self):
        if self.p is None:return
        try:self.p.stdin.close();self.p.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):
            self.p.terminate()
            try:self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
        for f in (self.p.stdout,self.p.stderr):f.close()
        self.p=None
