import json,tempfile,unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.workflow import load_workflow
from agent_supervisor.handoff import worker_prompt
ROOT=Path(__file__).resolve().parents[1]
class CompactHandoff(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.project=self.root/'worker';self.project.mkdir();self.control=self.root/'controller';self.control.mkdir()
  self.store=Store(self.root/'state'/'state.sqlite3')
  self.w=load_workflow(ROOT/'workflows/example')
  self.w=dict(self.w,rules=self.w['rules']+'\n独特完整工作规则'+('长工作规则'*1800),common_rules='全部原约束'+('限制'*1000))
  self.goal='特别长需求'+('必须保留正确条件'*1000)
  self.id=self.store.add(self.project,'w','c',self.goal,self.w,controller_session='original',controller_project=self.control,handoff_version=2,title='业务短标题')
 def tearDown(self):self.tmp.cleanup()
 def test_worker_prompt_short_but_full_context_readable(self):
  t=self.store.get(self.id)
  p=worker_prompt(self.store,t,'','',[])
  self.assertTrue(p.startswith('【执行会话】业务短标题'))
  self.assertLess(len(p),1600)
  ctx=self.store.path.parent/'task-context'/self.id
  data=json.loads((ctx/'task.json').read_text(encoding='utf-8'))
  self.assertEqual(data['goal'],self.goal)
  self.assertEqual(data['rules'],self.w['rules'])
  self.assertEqual(data['common_rules'],self.w['common_rules'])
  follow='新一轮必须检查这一项'
  self.store.change(self.id,attempts=1,prompt=follow)
  t=self.store.get(self.id);p=worker_prompt(self.store,t,'','',[])
  self.assertIn(follow,p)
  self.assertNotIn('独特完整工作规则',p)
  self.assertIn('完整',p)
 def test_report_only_committed_after_return_and_stale_rejected(self):
  t=self.store.get(self.id);self.store.change(self.id,status='review',attempts=1,last_output='worker result')
  calls=[]
  test=self
  class Fake:
   cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True,'asNativeReceipt':True}}
   def call(self,method,params,timeout=None):
    return {'sessions':[{'sessionId':'original','cwd':str(test.control),'status':'idle'}]} if method=='session/list' else {'status':'idle'}
   def session(self,sid=None):test.assertEqual(sid,'original');return sid
   def prompt(self,sid,prompt,on_update=None,request_id=None):
    calls.append(prompt);test.assertIn('report-decision',prompt);test.assertLess(len(prompt),2200)
    d={'action':'complete','reason':'已核实','evidence':{a['id']:'verified' for a in test.w['stages']},'status_report':{'summary':'已完成','handled':'已核实','next_step':''}}
    with test.assertRaises(ValueError):test.store.submit_controller_report(test.id,'stale',d)
    test.store.submit_controller_report(test.id,request_id,d)
    test.assertEqual(test.store.get(test.id)['status'],'judging')
    return {'text':'前端已完成，验收通过。','stopReason':'end_turn'}
  @contextmanager
  def bridge(*_):yield Fake()
  with patch('agent_supervisor.runtime.client',side_effect=bridge):
   Runtime(self.store,{'w':{},'c':{}}).step(self.store.get(self.id))
  self.assertEqual(self.store.get(self.id)['status'],'complete')
  self.assertEqual(len(calls),1)
  self.assertTrue(any(x['kind']=='controller_report' for x in self.store.events(self.id)))
 def test_report_then_disconnect_recovers_human_return_only_once(self):
  self.store.change(self.id,status='review',attempts=1,last_output='worker done')
  report={'action':'complete','reason':'verified','evidence':{a['id']:'verified' for a in self.w['stages']},'status_report':{'summary':'已完成','handled':'核实','next_step':''}}
  test=self;calls=[];receipt={}
  class Fake:
   cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True,'asNativeReceipt':True}}
   def call(self,method,params,timeout=None):
    if method=='session/list':return {'sessions':[{'sessionId':'original','cwd':str(test.control),'status':'idle'}]}
    if method=='session/asState':return {'status':'idle'}
    if method=='session/asReceipt':return receipt[params['requestId']]
   def session(self,sid=None):return sid
   def prompt(self,sid,prompt,on_update=None,request_id=None):
    calls.append(request_id);test.store.submit_controller_report(test.id,request_id,report)
    receipt[request_id]={'status':'complete','stopReason':'end_turn','text':'已完成，验收通过。'}
    raise RuntimeError('transport closed')
  @contextmanager
  def bridge(*_):yield Fake()
  with patch('agent_supervisor.runtime.client',side_effect=bridge):
   rt=Runtime(self.store,{'w':{},'c':{}})
   rt.step(self.store.get(self.id))
   self.assertEqual(self.store.get(self.id)['status'],'review')
   rt.step(self.store.get(self.id))
  self.assertEqual(self.store.get(self.id)['status'],'complete')
  self.assertEqual(len(calls),1)
 def test_unreadable_worker_context_falls_back_to_full_only_after_normal_end(self):
  test=self;calls=[]
  class Fake:
   cap={}
   def session(self,sid=None):return sid or 'worker-orig'
   def prompt(self,sid,prompt,on_update=None):
    calls.append(prompt)
    if len(calls)==1:return {'text':'AS_CONTEXT_UNAVAILABLE task.json','stopReason':'end_turn'}
    test.assertIn(test.goal,prompt);test.assertIn(test.w['rules'],prompt)
    return {'text':'实际执行完成','stopReason':'end_turn'}
  @contextmanager
  def bridge(*_):yield Fake()
  with patch('agent_supervisor.runtime.client',side_effect=bridge):
   rt=Runtime(self.store,{'w':{},'c':{}})
   rt.step(self.store.get(self.id))
   self.assertEqual(self.store.get(self.id)['status'],'queued')
   rt.step(self.store.get(self.id))
  self.assertEqual(self.store.get(self.id)['status'],'review')
  self.assertEqual(len(calls),2)

class OptionalReadAcknowledgementTests(unittest.TestCase):
 def test_only_correlated_terminal_worker_can_offer_native_mark_read(self):
  from agent_supervisor.handoff import controller_prompt
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);project=root/'worker';project.mkdir();control=root/'controller';control.mkdir()
   st=Store(root/'state'/'state.sqlite3');w=load_workflow(ROOT/'workflows'/'example')
   worker='01a11111-1111-7111-8111-111111111111';main='01a22222-2222-7222-8222-222222222222'
   turn='01a33333-3333-7333-8333-333333333333';dispatch='a'*32
   i=st.add(project,'w','c','review business',w,controller_session=main,controller_project=control,handoff_version=2,visibility='native-existing',worker_session=worker)
   st.change(i,status='review',attempts=1,last_output='真实已结束')
   def prompt(phase='decision_raw',attempt=0):
    return controller_prompt(st,st.get(i),'b'*32,phase,'full prompt',{},attempt)
   self.assertNotIn('set_thread_read_state',prompt())
   st.event(i,'dispatch_receipt',json.dumps({'session':worker,'attempt':1,'request_id':dispatch}))
   st.event(i,'worker_terminal_receipt',json.dumps({'session':worker,'attempt':1,'request_id':dispatch,'turnId':turn,'providerStatus':'completed','completedAt':100}))
   result=prompt();self.assertIn('set_thread_read_state',result);self.assertIn(worker,result);self.assertIn(turn,result);self.assertIn(dispatch,result)
   self.assertLess(result.index('用户可见'),result.index('set_thread_read_state'))
   self.assertIn('read_thread',result);self.assertIn('idle',result);self.assertIn('跳过',result);self.assertIn('report-decision',result)
   self.assertNotIn('set_thread_read_state',prompt('completion_review_raw'))
   self.assertNotIn('set_thread_read_state',prompt(attempt=1))
   st.change(i,worker_unconfirmed=1);self.assertNotIn('set_thread_read_state',prompt())
   st.change(i,worker_unconfirmed=0,attempts=2);self.assertNotIn('set_thread_read_state',prompt())
class LocalHandoffMarkerTests(unittest.TestCase):
 def test_external_document_is_not_local_handoff_failure(self):
  from agent_supervisor.handoff import missing_local_handoff
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);st=Store(root/'state.sqlite3');task={'id':'t1'}
   self.assertTrue(missing_local_handoff('AS_CONTEXT_UNAVAILABLE task.json',st,task,1))
   self.assertTrue(missing_local_handoff('AS_CONTEXT_UNAVAILABLE '+str(st.path.parent/'task-context'/'t1'/'worker-round-1.json'),st,task,1))
   self.assertFalse(missing_local_handoff('AS_CONTEXT_UNAVAILABLE https://example.com/requirement',st,task,1))
   self.assertFalse(missing_local_handoff('AS_CONTEXT_UNAVAILABLE '+str(root/'task-context'/'other'/'task.json'),st,task,1))

if __name__=='__main__':unittest.main()
