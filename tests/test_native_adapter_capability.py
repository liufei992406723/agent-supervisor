import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.acp import verify_existing_session

ROOT=Path(__file__).resolve().parents[1]
FIXTURE="""import json,sys,os
from pathlib import Path
sys.stdin.reconfigure(encoding="utf-8");sys.stdout.reconfigure(encoding="utf-8")
for line in sys.stdin:
 m=json.loads(line);method=m['method'];p=m.get('params',{});mode=os.environ.get('NATIVE_MODE','native')
 if method=='initialize':
  caps={'sessionCapabilities':{'list':{'exactSessionId':True},'resume':{}}}
  if mode!='background':caps['_meta']={'asNativeVisible':True,'asNativeCreate':True,'asPromptEnabled':mode=='native'}
  result={'protocolVersion':1,'agentCapabilities':caps}
 elif method=='session/list':
  assert p['sessionId']=='visible-exact';result={'sessions':[{'sessionId':'visible-exact','cwd':os.getcwd(),'status':'idle'}]}
 elif method=='session/new':
  Path('created.marker').write_text('new');result={'sessionId':'verified-native-id'}
 elif method=='session/resume':result={}
 elif method=='session/prompt':
  Path('prompt.marker').write_text('sent');print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'verified'}}}}),flush=True);result={'stopReason':'end_turn'}
 else:raise RuntimeError(method)
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)
"""

class NativeCapabilities(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();base=Path(self.tmp.name);self.project=base/'project';self.project.mkdir();self.state=base/'state';self.store=Store(self.state/'state.sqlite3');self.fixture=base/'fixture.py';self.fixture.write_text(FIXTURE,encoding='utf8')
    def tearDown(self):self.tmp.cleanup()
    def config(self,mode):
        a={'type':'acp','command':[sys.executable,'-B',str(self.fixture)],'env':{'NATIVE_MODE':mode}}
        cfg={'w':a,'s':a};(self.state/'agents.json').write_text(json.dumps(cfg),encoding='utf8');return cfg
    def add(self):
        return subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(self.state),'add','--register-task','--background-supervisor','--project',str(self.project),'--workflow','example','--worker','w','--supervisor','s','--goal','test native','--visible-worker'],cwd=ROOT,env=dict(os.environ,PYTHONUTF8='1'),capture_output=True,encoding='utf8',timeout=20)
    def test_visible_creation_requires_advertised_and_enabled_host_support(self):
        for mode in ('background','disabled'):
            self.config(mode);self.assertNotEqual(self.add().returncode,0);self.assertEqual(self.store.list(),[])
        cfg=self.config('native');r=self.add();self.assertEqual(r.returncode,0,r.stderr);id=json.loads(r.stdout)['id'];t=self.store.get(id)
        self.assertEqual(t['workflow']['worker_surface'],'native-create');self.assertIsNone(t['session']);self.assertFalse((self.project/'created.marker').exists())
        Runtime(self.store,cfg).run_worker(t);t=self.store.get(id);self.assertEqual(t['session'],'verified-native-id');self.assertEqual(t['status'],'review',t['reason']);self.assertTrue((self.project/'prompt.marker').exists())
    def test_disappearing_native_capability_never_falls_back(self):
        self.config('native');r=self.add();self.assertEqual(r.returncode,0,r.stderr);id=json.loads(r.stdout)['id'];t=self.store.get(id)
        cfg=self.config('background');Runtime(self.store,cfg).run_worker(t);self.assertEqual(self.store.get(id)['status'],'blocked');self.assertFalse((self.project/'created.marker').exists());self.assertEqual(self.store.get(id)['attempts'],0)
    def test_exact_session_lookup_only_when_advertised(self):
        a=self.config('native')['w'];self.assertEqual(verify_existing_session(a,self.project,'visible-exact')['sessionId'],'visible-exact')

if __name__=='__main__':unittest.main()
