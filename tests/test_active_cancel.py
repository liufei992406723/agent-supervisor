import json,sys,tempfile,threading,time,unittest
from pathlib import Path
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.workflow import load_workflow
ROOT=Path(__file__).resolve().parents[1]
FIXTURE=r"""
import json,sys
from pathlib import Path
root=Path.cwd(); mode=(root/'mode').read_text()
def out(i,r):print(json.dumps({'jsonrpc':'2.0','id':i,'result':r}),flush=True)
for line in sys.stdin:
 m=json.loads(line);i=m.get('id');p=m.get('params',{});method=m['method']
 if method=='initialize':out(i,{'protocolVersion':1,'agentCapabilities':{'_meta':{'asNativeCreate':True,'asNativeVisible':True,'asPromptEnabled':True}} if mode=='native' else {}})
 elif method=='session/new':out(i,{'sessionId':'worker-1'})
 elif method=='session/prompt':
  active=i;(root/'inflight').touch()
  if mode=='native': 
   import time
   while not (root/'release').exists():time.sleep(.02)
   out(i,{'stopReason':'end_turn'})
 elif method=='session/cancel':
  assert i is None and p=={'sessionId':'worker-1'}
  (root/'cancelled').touch()
  if mode=='lost':sys.exit(0)
  out(active,{'stopReason':'cancelled'})
 else:raise AssertionError(method)
"""
class CancelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name);self.project=self.p/'project';self.project.mkdir()
        self.script=self.p/'fixture.py';self.script.write_text(FIXTURE,encoding='utf8')
        self.store=Store(self.p/'db.sqlite3');self.workflow=load_workflow(ROOT/'workflows/example')
    def tearDown(self):self.tmp.cleanup()
    def run_task(self,mode,visibility=None):
        (self.project/'mode').write_text(mode)
        i=self.store.add(self.project,'w','w','cancel probe',self.workflow,visibility=visibility)
        cfg={'w':{'type':'acp','command':[sys.executable,'-B',str(self.script)],'timeout':3}}
        t=threading.Thread(target=Runtime(self.store,cfg).run_worker,args=(self.store.get(i),));t.start()
        until=time.monotonic()+5
        while not (self.project/'inflight').exists() and time.monotonic()<until:time.sleep(.02)
        try:
            self.assertTrue((self.project/'inflight').exists())
            self.store.control(i,'cancel')
            if mode=='native':
                time.sleep(.7);self.assertEqual(self.store.get(i)['requested'],'cancel');self.assertFalse((self.project/'cancelled').exists())
                (self.project/'release').touch()
            t.join(7);self.assertFalse(t.is_alive())
        finally:
            (self.project/'release').touch();t.join(5)
        return i
    def test_acp_cancel_confirmed(self):
        i=self.run_task('normal');self.assertEqual(self.store.get(i)['status'],'cancelled');self.assertTrue((self.project/'cancelled').exists())
    def test_lost_cancel_keeps_project_locked(self):
        i=self.run_task('lost');t=self.store.get(i);self.assertEqual(t['status'],'uncertain');self.assertEqual(t['requested'],'cancel')
        with self.assertRaises(ValueError):self.store.add(self.project,'w','w','new task',self.workflow)
        self.store.control(i,'cancel');self.assertEqual(self.store.get(i)['status'],'uncertain')
        self.store.control(i,'reconcile');self.assertEqual(self.store.get(i)['status'],'cancelled')
    def test_unsupported_native_waits_until_normal_return(self):
        i=self.run_task('native','native-create');self.assertEqual(self.store.get(i)['status'],'cancelled');self.assertFalse((self.project/'cancelled').exists())
    def test_restart_preserves_requested_cancel(self):
        i=self.store.add(self.project,'w','w','cancel probe',self.workflow);self.store.change(i,status='running')
        self.store.control(i,'cancel');self.store.recover();self.assertEqual(self.store.get(i)['requested'],'cancel');self.assertEqual(self.store.get(i)['status'],'uncertain')
    def test_shim_concurrent_cancel_while_http_prompt_waits(self):
        from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
        from agent_supervisor.acp import AcpClient
        ready=threading.Event();cancelled=threading.Event();seen=[]
        class Host(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                op=req['op'];args=req['args'];seen.append((op,args))
                if op=='health':r={'protocol':1,'nativeVisible':True,'promptEnabled':True,'receipt':True,'nativeState':True,'cancel':True}
                elif op=='resume':r={'sessionId':'native-1'}
                elif op=='prompt':
                    ready.set();assert cancelled.wait(4);r={'text':'','stopReason':'cancelled'}
                elif op=='cancel':
                    assert args['sessionId']=='native-1' and args['requestId']=='dispatch-1'
                    cancelled.set();r={'accepted':True}
                else:raise AssertionError(op)
                b=json.dumps({'result':r}).encode();self.send_response(200);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
        server=ThreadingHTTPServer(('127.0.0.1',0),Host)
        server.daemon_threads=True
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        config=self.p/'bridge.json';config.write_text(json.dumps({'port':server.server_port,'token':'x'*48,'timeoutMs':5000}),encoding='utf8')
        try:
            with AcpClient([sys.executable,'-B',str(ROOT/'adapters/dsh-native/acp_bridge.py'),'--config',str(config)],self.project,timeout=6) as client:
                self.assertTrue(client.cap['_meta']['asNativeCancel']);sid=client.session('native-1')
                client.cancel_check=lambda:True if ready.is_set() else None
                result=client.prompt(sid,'test',request_id='dispatch-1')
                self.assertEqual(result['stopReason'],'cancelled')
            self.assertEqual([op for op,args in seen].count('cancel'),1)
        finally:server.shutdown();server.server_close();thread.join(2)
    def test_pending_cancel_blocks_resume_and_notify(self):
        i=self.store.add(self.project,'w','w','cancel probe',self.workflow);self.store.change(i,status='running')
        self.store.control(i,'cancel');self.store.control(i,'pause')
        self.assertEqual(self.store.get(i)['requested'],'cancel')
        with self.assertRaises(ValueError):self.store.notify(i,'do more')
        self.store.recover()
        with self.assertRaises(ValueError):self.store.control(i,'resume')
    def test_dashboard_shows_wait_and_uncertain(self):
        from agent_supervisor.dashboard import supervision_view
        t={'status':'running','requested':'cancel','reason':'该 Agent 当前不支持主动停止，等待 Worker 本轮结束'}
        self.assertIn('不能主动停止',supervision_view(t,{'state':'running'},None)['label'])
        t['status']='uncertain';self.assertEqual(supervision_view(t,{'state':'running'},None)['label'],'取消待核实')
    def test_late_result_of_cancelled_a_never_releases_or_reawakens_b(self):
        a=self.store.add(self.project,'w','w','same task',self.workflow)
        self.store.change(a,status='running',session='same-visible-session')
        self.store.control(a,'cancel')
        self.assertTrue(self.store.finish(a,'running',status='review',reason='natural return'))
        self.assertEqual(self.store.get(a)['status'],'cancelled')
        b=self.store.add(self.project,'w','w','same task',self.workflow)
        self.store.change(b,status='running',session='same-visible-session')
        self.assertFalse(self.store.finish(a,'running',status='review',reason='late result'))
        self.store.control(a,'cancel')
        self.assertEqual(self.store.get(a)['status'],'cancelled')
        self.assertEqual(self.store.get(b)['status'],'running')
        self.assertEqual(self.store.get(b)['requested'],'')
        with self.assertRaises(ValueError):self.store.add(self.project,'w','w','third',self.workflow)
if __name__=='__main__':unittest.main()
