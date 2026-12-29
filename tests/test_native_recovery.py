import json,sys,tempfile,unittest
from pathlib import Path
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.workflow import load_workflow
ROOT=Path(__file__).resolve().parents[1]
FIXTURE=r"""import json,sys,os
sys.stdin.reconfigure(encoding="utf-8");sys.stdout.reconfigure(encoding="utf-8")
from pathlib import Path
for line in sys.stdin:
 m=json.loads(line);p=m.get('params',{});method=m['method']
 if method=='initialize':
  result={'protocolVersion':1,'agentCapabilities':{'_meta':{'asNativeVisible':True,'asNativeCreate':True,'asPromptEnabled':True,'asNativeReceipt':True,'asNativeState':True},'sessionCapabilities':{'resume':{}}}}
  if Path('durable').exists():
   result['agentCapabilities']['_meta']['asNativeDurableReceipt']=True
   result['agentCapabilities']['_meta']['asNativeState']=False
 elif method=='session/new':result={'sessionId':'exact-visible'}
 elif method=='session/prompt':
  with open('dispatches','a') as f:f.write(p['_meta']['asDispatchId']+'\n')
  sys.exit(7)
 elif method=='session/asReceipt':
  assert p['sessionId']=='exact-visible'
  assert p['requestId']==Path('dispatches').read_text().strip()
  result={'status':'complete','stopReason':'end_turn','text':'persisted reply'} if Path('complete').exists() else {'status':'running'}
  if Path('durable').exists():
   if Path('terminal').exists():result={'status':'complete','stopReason':'interrupted','text':'partial evidence','turnId':'original-turn','completedAt':100}
   else:result={'status':'unknown','reason':'terminal evidence not persisted'}
 elif method=='session/asState':result={'status':'idle'}
 else:raise RuntimeError(method)
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)
"""
class Recovery(unittest.TestCase):
 def test_lost_transport_rechecks_same_round_without_replay(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);project=p/'project';project.mkdir();store=Store(p/'state'/'state.sqlite3');fixture=p/'fixture.py';fixture.write_text(FIXTURE,encoding='utf8')
   a={'type':'acp','command':[sys.executable,'-B',str(fixture)],'timeout':5}
   task=store.add(str(project),'w','j','test recovery',load_workflow(ROOT/'workflows'/'example'),visibility='native-create')
   r=Runtime(store,{'w':a,'j':a})
   r.run_worker(store.get(task))
   self.assertEqual(store.get(task)['status'],'uncertain')
   self.assertEqual(store.get(task)['attempts'],1)
   store.change(task,next_at=0)
   r.tick()
   self.assertEqual(store.get(task)['status'],'uncertain')
   self.assertIn('Worker',store.get(task)['reason'])
   (project/'complete').touch();store.change(task,next_at=0)
   r.tick()
   t=store.get(task);self.assertEqual(t['status'],'review',str(store.events(task)))
   self.assertEqual(t['attempts'],1)
   self.assertIn('persisted reply',t['last_output'])
   self.assertEqual(len((project/'dispatches').read_text().splitlines()),1)
 def test_old_dispatch_without_receipt_hands_idle_state_to_judge(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);project=p/'project';project.mkdir();store=Store(p/'state'/'state.sqlite3');fixture=p/'fixture.py';fixture.write_text(FIXTURE,encoding='utf8')
   a={'type':'acp','command':[sys.executable,'-B',str(fixture)],'timeout':5}
   task=store.add(str(project),'w','j','old version recovery',load_workflow(ROOT/'workflows'/'example'),visibility='native-create')
   store.change(task,status='uncertain',session='exact-visible',attempts=1,next_at=0,reason='lost old receipt')
   r=Runtime(store,{'w':a,'j':a});r.tick()
   t=store.get(task);self.assertEqual(t['status'],'review',t['reason'])
   self.assertEqual(t['attempts'],1);self.assertFalse((project/'dispatches').exists())
   self.assertIn('Worker',t['last_output'])
 def test_durable_unknown_then_terminal_interrupt_goes_to_judge(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);project=p/'project';project.mkdir();(project/'durable').touch()
   store=Store(p/'state'/'state.sqlite3');fixture=p/'fixture.py';fixture.write_text(FIXTURE,encoding='utf8')
   cfg={'type':'acp','command':[sys.executable,'-B',str(fixture)],'timeout':5}
   task=store.add(project,'w','j','exact durable recovery',load_workflow(ROOT/'workflows'/'example'),visibility='native-create')
   r=Runtime(store,{'w':cfg,'j':cfg});r.run_worker(store.get(task))
   for _ in range(1):
    store.change(task,next_at=0);r.tick()
    t=store.get(task);self.assertEqual(t['status'],'uncertain');self.assertLess(t['next_at'],1e19)
   (project/'terminal').touch();store.change(task,next_at=0);r.tick();t=store.get(task)
   self.assertEqual(t['status'],'review');self.assertIn('interrupted',t['last_output']);self.assertIn('partial evidence',t['last_output'])
   self.assertEqual(t['attempts'],1);self.assertEqual(t['judgments'],0)
   self.assertEqual(len((project/'dispatches').read_text().splitlines()),1)
if __name__=='__main__':unittest.main()
