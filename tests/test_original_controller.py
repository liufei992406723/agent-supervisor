import json,tempfile,time,unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.workflow import load_workflow
ROOT=Path(__file__).resolve().parents[1]

class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.base=Path(self.tmp.name)
        self.project=self.base/'worker';self.project.mkdir()
        self.control=self.base/'controller';self.control.mkdir()
        self.store=Store(self.base/'state'/'state.sqlite3')
        self.w=load_workflow(ROOT/'workflows/example')
        self.calls=[];self.state='idle';self.disconnect=False;self.receipt=None;self.durable=False;self.queries=[];self.action='complete'
    def tearDown(self):self.tmp.cleanup()
    def task(self,workflow=None):
        i=self.store.add(self.project,'worker','controller','test goal',workflow or self.w,
                         controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='review',attempts=1,last_output='worker ended')
        return i
    def bridge(self,config,cwd):
        fixture=self
        class Fake:
            cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True,'asNativeReceipt':True,'asNativeDurableReceipt':fixture.durable}}
            def call(self,method,params,timeout=None):
                if method=='session/list':return {'sessions':[{'sessionId':'original-controller','cwd':str(fixture.control),'status':fixture.state}]}
                if method=='session/asState':return {'status':fixture.state}
                if method=='session/asReceipt':
                    fixture.queries.append(params.copy());return fixture.receipt or {'status':'unknown'}
                raise AssertionError(method)
            def session(self,existing=None):
                if existing!='original-controller':raise AssertionError('new or other controller')
                fixture.calls.append(('session',existing,str(cwd)))
                return existing
            def prompt(self,sid,prompt,on_update=None,request_id=None):
                fixture.calls.append(('prompt',sid,prompt,request_id))
                if fixture.disconnect:raise RuntimeError('ACP transport closed')
                if prompt.startswith('SUPERVISOR_COMPLETION_REVIEW'):
                    d={'action':'pass','reason':'verified','checks':{x['id']:'evidence' for x in fixture.w['stages']},'counterexamples':['edge checked']}
                else:
                    d={'action':fixture.action,'reason':'verified','prompt':'next authorized work' if fixture.action=='continue' else '', 'evidence':{x['id']:'evidence' for x in fixture.w['stages']},'status_report':{'summary':'done','handled':'checked','next_step':''}}
                return {'text':json.dumps(d),'stopReason':'end_turn'}
        @contextmanager
        def c():yield Fake()
        return c()
    def run_control(self,i):
        with patch('agent_supervisor.runtime.client',side_effect=self.bridge):
            Runtime(self.store,{'worker':{},'controller':{}}).step(self.store.get(i))
    def test_original_visible_session_for_both_judgments(self):
        i=self.task(dict(self.w,completion_review=True))
        self.run_control(i)
        self.assertEqual(self.store.get(i)['status'],'complete')
        self.assertEqual([x[1] for x in self.calls if x[0]=='prompt'],['original-controller']*2)
        self.assertEqual([x[2] for x in self.calls if x[0]=='session'],[str(self.control.resolve())]*2)
    def test_busy_controller_does_not_dispatch(self):
        i=self.task();self.state='running'
        self.run_control(i)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.get(i)['status'],'review')
        self.assertEqual(self.store.get(i)['judgments'],0)
        self.state='idle';self.run_control(i)
        self.assertEqual(self.store.get(i)['status'],'complete')
    def test_disconnect_passively_recovers_same_receipt_no_replay(self):
        i=self.task();self.disconnect=True
        self.run_control(i)
        self.assertEqual(len([x for x in self.calls if x[0]=='prompt']),1)
        self.state='running';self.run_control(i)
        self.assertEqual(len([x for x in self.calls if x[0]=='prompt']),1)
        self.receipt={'status':'complete','stopReason':'end_turn','text':json.dumps({'action':'complete','reason':'verified','evidence':{x['id']:'evidence' for x in self.w['stages']},'status_report':{'summary':'done','handled':'checked','next_step':''}})}
        self.state='idle';self.disconnect=False
        self.run_control(i)
        self.assertEqual(len([x for x in self.calls if x[0]=='prompt']),1)
        self.assertEqual(self.store.get(i)['status'],'complete')

    def test_late_compact_report_after_multiple_unknown_observations_recovers_once(self):
        i=self.store.add(self.project,'worker','controller','late report fixture',self.w,controller_session='original-controller',controller_project=self.control,handoff_version=2)
        self.store.change(i,status='review',attempts=1,last_output='worker ended')
        self.durable=True;self.disconnect=True
        self.run_control(i)
        sent=[x for x in self.calls if x[0]=='prompt'];self.assertEqual(len(sent),1)
        request=sent[0][3]
        for _ in range(4):
            self.store.change(i,next_at=0);self.run_control(i);t=self.store.get(i)
            self.assertEqual(t['status'],'review');self.assertLess(t['next_at'],1e19)
        # A valid structured report arrives after timeout count, before final turn.
        report={'action':'complete','reason':'verified late result','evidence':{x['id']:'evidence' for x in self.w['stages']},'status_report':{'summary':'done','handled':'checked','next_step':''}}
        self.store.submit_controller_report(i,request,report)
        self.store.change(i,next_at=0);self.run_control(i)
        self.assertEqual(self.store.get(i)['status'],'review')
        # A long-lived observation stream must not evict the original dispatch.
        with self.store.db() as db:
            db.executemany('INSERT INTO events(task,kind,body,at) VALUES(?,?,?,?)',[(i,'controller_wait','waiting',time.time())]*5100)
        self.receipt={'status':'complete','stopReason':'end_turn','text':'原主控真实中文最终回执','turnId':'original-turn','completedAt':123}
        self.store.change(i,next_at=0);self.run_control(i)
        t=self.store.get(i);self.assertEqual(t['status'],'complete');self.assertEqual(t['judgments'],1)
        self.assertEqual(t['reason'],'verified late result')
        self.assertEqual(len([x for x in self.calls if x[0]=='prompt']),1)
        self.assertTrue(all(x['requestId']==request and x['sessionId']=='original-controller' for x in self.queries))
        self.assertEqual(len([e for e in self.store.events(i,10000) if e['kind']=='controller_result']),1)
        self.assertEqual(len([e for e in self.store.events(i,10000) if e['kind']=='decision']),1)

    def test_bounded_unknown_wakes_same_controller_but_never_redispatches_worker(self):
        i=self.store.add(self.project,'worker','controller','unknown recovery',self.w,visibility='native-existing',worker_session='worker-exact',controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='uncertain',attempts=1,failures=1,next_at=0)
        self.store.event(i,'dispatch_receipt',json.dumps({'session':'worker-exact','attempt':1,'request_id':'a'*32,'durable':True}))
        queries=[]
        observation={'status':'unknown','reason':'provisional interruption'}
        class WorkerRead:
            cap={'_meta':{'asNativeReceipt':True,'asNativeDurableReceipt':True}}
            def call(self,method,params,timeout=None):
                assert method=='session/asReceipt';assert params['sessionId']=='worker-exact';assert params['requestId']=='a'*32
                queries.append(method);return observation.copy()
        @contextmanager
        def worker():yield WorkerRead()
        def bridge(config,cwd):
            return worker() if config.get('role')=='worker' else self.bridge(config,cwd)
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            rt=Runtime(self.store,{'worker':{'role':'worker'},'controller':{'role':'controller'}})
            rt.step(self.store.get(i));self.assertEqual(self.store.get(i)['status'],'uncertain',(self.store.events(i),queries,self.store.get(i)['reason']))
            self.store.change(i,next_at=0);rt.step(self.store.get(i));t=self.store.get(i)
            self.assertEqual(t['status'],'review');self.assertEqual(t['worker_unconfirmed'],1)
            rt.step(t);t=self.store.get(i)
            self.assertEqual(t['status'],'uncertain');self.assertEqual(t['attempts'],1);self.assertEqual(t['worker_unconfirmed'],1)
            self.assertGreater(t['next_at'],1e19)
            self.assertEqual([x[1] for x in self.calls if x[0]=='prompt'],['original-controller'])
            self.assertIn('终态',next(x[2] for x in self.calls if x[0]=='prompt'))
            self.assertEqual(rt.eligible(),[])
            with self.assertRaises(ValueError):self.store.add(self.project,'worker','controller','new task',self.w)
            self.store.notify(i,'new verified evidence')
            observation.update(status='complete',stopReason='end_turn',text='original completed',turnId='worker-turn',completedAt=10)
            rt.step(self.store.get(i));t=self.store.get(i)
            self.assertEqual(t['status'],'review');self.assertEqual(t['worker_unconfirmed'],0);self.assertEqual(t['attempts'],1)
            self.assertEqual(len(queries),3)

    def test_controller_wait_keeps_exact_worker_observed_then_rejudges_terminal(self):
        i=self.store.add(self.project,'worker','controller','wait for original round',self.w,visibility='native-existing',worker_session='worker-exact',controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='uncertain',attempts=1,failures=2,next_at=0)
        self.store.event(i,'dispatch_receipt',json.dumps({'session':'worker-exact','attempt':1,'request_id':'b'*32,'durable':True}))
        self.action='wait';queries=[]
        observation={'status':'unknown','reason':'not yet visible'}
        class WorkerRead:
            cap={'_meta':{'asNativeReceipt':True,'asNativeDurableReceipt':True}}
            def call(self,method,params,timeout=None):
                assert method=='session/asReceipt' and params['sessionId']=='worker-exact' and params['requestId']=='b'*32
                queries.append(params.copy());return observation.copy()
        @contextmanager
        def worker():yield WorkerRead()
        def bridge(config,cwd):return worker() if config.get('role')=='worker' else self.bridge(config,cwd)
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            rt=Runtime(self.store,{'worker':{'role':'worker'},'controller':{}})
            rt.step(self.store.get(i));self.assertEqual(self.store.get(i)['status'],'review')
            rt.step(self.store.get(i));t=self.store.get(i)
            self.assertEqual(t['status'],'uncertain');self.assertEqual(t['worker_unconfirmed'],1);self.assertLess(t['next_at'],1e19)
            self.assertEqual(t['judgments'],1);self.assertEqual(t['attempts'],1)
            self.assertEqual(self.store.latest_worker_watch(i)['request_id'],'b'*32)
            for status in ('unknown','running','unknown','unknown','unknown','unknown'):
                observation['status']=status;self.store.change(i,next_at=0);rt.step(self.store.get(i))
                t=self.store.get(i);self.assertEqual(t['status'],'uncertain');self.assertLess(t['next_at'],1e19);self.assertEqual(t['judgments'],1)
                with self.assertRaises(ValueError):self.store.add(self.project,'worker','controller','new task',self.w)
                event=self.store.latest_worker_activity(i)
                self.assertEqual(event['status'],status);self.assertFalse(event['terminal_confirmed']);self.assertEqual(event['request_id'],'b'*32)
                self.assertGreater(event['checked_at'],0)
            with self.store.db() as db:
                db.executemany('INSERT INTO events(task,kind,body,at) VALUES(?,?,?,?)',[(i,'worker_observation','{}',time.time())]*5100)
            observation.update(status='complete',stopReason='end_turn',text='original finished',turnId='same-turn',completedAt=100)
            self.store.change(i,next_at=0);rt.step(self.store.get(i));t=self.store.get(i)
            self.assertEqual(t['status'],'review');self.assertEqual(t['worker_unconfirmed'],0)
            self.assertIsNone(self.store.latest_worker_watch(i))
            self.assertTrue(self.store.latest_worker_observation(i)['terminal_confirmed'])
            self.action='continue';rt.step(t);t=self.store.get(i)
            self.assertEqual(t['status'],'queued');self.assertEqual(t['judgments'],2);self.assertEqual(t['attempts'],1)
            self.assertEqual([x[1] for x in self.calls if x[0]=='prompt'],['original-controller']*2)
            self.assertEqual(len(queries),8)

    def test_blocked_decision_stops_watch_without_releasing_project(self):
        i=self.store.add(self.project,'worker','controller','manual blocker',self.w,visibility='native-existing',worker_session='worker-exact',controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='review',attempts=1,worker_unconfirmed=1)
        self.store.event(i,'dispatch_receipt',json.dumps({'session':'worker-exact','attempt':1,'request_id':'c'*32,'durable':True}))
        self.store.event(i,'worker_watch',json.dumps({'session':'worker-exact','attempt':1,'request_id':'c'*32,'user_seq':0,'mode':'wait'}))
        self.action='blocked';self.run_control(i);t=self.store.get(i)
        self.assertEqual(t['status'],'uncertain');self.assertEqual(t['worker_unconfirmed'],1);self.assertGreater(t['next_at'],1e19)
        self.assertIsNone(self.store.latest_worker_watch(i))
        with self.assertRaises(ValueError):self.store.add(self.project,'worker','controller','new task',self.w)
    def test_cancel_pending_watch_only_releases_on_verified_terminal(self):
        i=self.store.add(self.project,'worker','controller','cancel observation',self.w,visibility='native-existing',worker_session='worker-exact',controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='uncertain',attempts=1,worker_unconfirmed=1)
        self.store.event(i,'dispatch_receipt',json.dumps({'session':'worker-exact','attempt':1,'request_id':'d'*32,'durable':True}))
        self.store.event(i,'worker_watch',json.dumps({'session':'worker-exact','attempt':1,'request_id':'d'*32,'user_seq':0,'mode':'wait'}))
        self.store.control(i,'cancel')
        observation={'status':'unknown','reason':'not visible'}
        class WorkerRead:
            cap={'_meta':{'asNativeReceipt':True,'asNativeDurableReceipt':True}}
            def call(self,method,params,timeout=None):
                assert method=='session/asReceipt' and params['requestId']=='d'*32
                return observation.copy()
        @contextmanager
        def bridge(*args):yield WorkerRead()
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            rt=Runtime(self.store,{'worker':{},'controller':{}})
            for _ in range(4):
                self.store.change(i,next_at=0);rt.step(self.store.get(i));t=self.store.get(i)
                self.assertEqual(t['status'],'uncertain');self.assertEqual(t['requested'],'cancel');self.assertLess(t['next_at'],1e19)
            with self.assertRaises(ValueError):self.store.add(self.project,'worker','controller','new task',self.w)
            observation.update(status='complete',stopReason='end_turn',text='original completed',turnId='same-turn',completedAt=100)
            self.store.change(i,next_at=0);rt.step(self.store.get(i));t=self.store.get(i)
            self.assertEqual(t['status'],'cancelled');self.assertEqual(t['requested'],'');self.assertEqual(t['attempts'],1)
            self.assertEqual(t['worker_unconfirmed'],0);self.assertEqual(t['judgments'],0)

    def test_watch_decision_and_state_are_atomic(self):
        i=self.store.add(self.project,'worker','controller','atomic watch',self.w,visibility='native-existing',worker_session='worker-exact',controller_session='original-controller',controller_project=self.control)
        self.store.change(i,status='judging',attempts=1,worker_unconfirmed=1)
        decision={'action':'wait','reason':'wait for exact Worker'}
        watch={'session':'worker-exact','attempt':1,'request_id':None,'user_seq':0,'mode':'wait'}
        original=self.store._event
        def crash(db,task,kind,body):
            if kind=='worker_watch':raise RuntimeError('simulated crash before transaction commit')
            return original(db,task,kind,body)
        with patch.object(self.store,'_event',side_effect=crash):
            with self.assertRaises(RuntimeError):
                self.store.finish(i,'judging',status='uncertain',reason='wait',next_at=10,decision_event=decision,watch_event=watch)
        self.assertEqual(self.store.get(i)['status'],'judging')
        self.assertFalse(any(e['kind'] in ('decision','worker_watch') for e in self.store.events(i)))
        self.assertTrue(self.store.finish(i,'judging',status='uncertain',reason='wait',next_at=10,decision_event=decision,watch_event=watch))
        self.assertEqual(self.store.get(i)['status'],'uncertain');self.assertEqual(self.store.latest_worker_watch(i)['mode'],'wait')

class ControllerCliTests(unittest.TestCase):
    def test_registration_and_original_session_entire_loop(self):
        import subprocess,sys,os
        with tempfile.TemporaryDirectory() as d:
            b=Path(d);w=b/'worker';w.mkdir();c=b/'control';c.mkdir();state=b/'state'
            fixture=b/'native.py'
            fixture.write_text("""import json,sys,os,re,subprocess
from pathlib import Path
sys.stdin.reconfigure(encoding='utf-8');sys.stdout.reconfigure(encoding='utf-8')
p=Path.cwd()
for line in sys.stdin:
 m=json.loads(line);method=m['method'];a=m.get('params',{})
 if method=='initialize':r={'protocolVersion':1,'agentCapabilities':{'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True}}}
 elif method=='session/list':r={'sessions':[{'sessionId':'visible-controller','cwd':str(p),'status':'running' if (p/'busy').exists() else 'idle'}]}
 elif method=='session/asState':r={'status':'running' if (p/'busy').exists() else 'idle'}
 elif method=='session/resume':
  assert a['sessionId']=='visible-controller' and not (p/'busy').exists();r={}
 elif method=='session/prompt':
  assert a['sessionId']=='visible-controller' and not (p/'busy').exists()
  with (p/'wakes.txt').open('a') as f:f.write(a['sessionId']+chr(10))
  prompt=''.join(v['text'] for v in a['prompt'])
  assert prompt.startswith('SUPERVISOR_DECISION')
  assert 'report-decision' in prompt
  final='worker final: all checks passed' in prompt
  answer={'action':'complete' if final else 'continue','reason':'checked','prompt':'' if final else 'verify result','evidence':{'work':'result.txt','review':'checked'} if final else {'work':'result.txt'},'status_report':{'summary':'checked','handled':'checked','next_step':'' if final else 'verify'}}
  cmd=re.search(r'--state "([^"]+)" report-decision ([A-Za-z0-9_-]+) --request ([0-9a-f]{32}) --file "([^"]+)"',prompt)
  assert cmd, 'assigned report command missing'
  state,task,req,file=cmd.groups()
  Path(file).write_text(json.dumps(answer,ensure_ascii=False),encoding='utf-8')
  called=subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',state,'report-decision',task,'--request',req,'--file',file],cwd=os.environ['AS_FIXTURE_ROOT'],capture_output=True,encoding='utf-8')
  assert called.returncode==0, called.stderr
  print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':a['sessionId'],'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'完成核实' if final else '需要继续核实'}}}}),flush=True)
  r={'stopReason':'end_turn'}
 else:raise AssertionError(method)
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':r}),flush=True)
""",encoding='utf-8')
            def run(*args,ok=True):
                q=subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(state),*args],cwd=ROOT,capture_output=True,encoding='utf-8',env=dict(os.environ,PYTHONUTF8='1'),timeout=35)
                self.assertEqual(q.returncode==0,ok,q.stdout+q.stderr)
                return q.stdout
            run('init')
            run('configure','w','--argv',json.dumps([sys.executable,'-B',str(ROOT/'tests/fixture_agent.py')]))
            run('configure','c','--argv',json.dumps([sys.executable,'-B',str(fixture)]),'--env-json',json.dumps({'AS_FIXTURE_ROOT':str(ROOT)}))
            args=('add','--register-task','--project',str(w),'--workflow','example','--worker','w','--supervisor','c','--goal','real loop')
            run(*args,ok=False)
            (c/'busy').touch()
            i=json.loads(run(*args,'--controller-session','visible-controller','--controller-project',str(c),'--confirm-mixed-agent','--background-worker'))['id']
            run('once');run('once')
            store=Store(state/'state.sqlite3')
            self.assertEqual(store.get(i)['status'],'review')
            self.assertEqual(store.get(i)['judgments'],0)
            self.assertFalse((c/'wakes.txt').exists())
            (c/'busy').unlink();store.change(i,next_at=0)
            run('once');run('once');run('once')
            self.assertEqual(store.get(i)['status'],'complete')
            self.assertEqual((c/'wakes.txt').read_text().splitlines(),['visible-controller']*2)
            self.assertEqual(store.get(i)['attempts'],2)
            self.assertEqual(len([e for e in store.events(i) if e['kind']=='controller_report']),2)
            self.assertTrue(all(not e['body'].lstrip().startswith('{') for e in store.events(i) if e['kind']=='decision_raw'))

if __name__=='__main__':unittest.main()
