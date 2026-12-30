import json,tempfile,unittest,subprocess,sys,os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime,MAX_RETRIES
from agent_supervisor.workflow import load_workflow
from agent_supervisor.handoff import controller_prompt
ROOT=Path(__file__).resolve().parents[1]

class DispatchRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        p=Path(self.tmp.name)
        self.project=p/'worker';self.project.mkdir()
        self.controller=p/'controller';self.controller.mkdir()
        self.store=Store(p/'state'/'state.sqlite3')
        self.task=self.store.add(self.project,'w','j','test goal',load_workflow(ROOT/'workflows'/'example'),
            controller_session='main-exact',controller_project=self.controller,
            visibility='native-existing',worker_session='worker-exact',handoff_version=2)
        self.rt=Runtime(self.store,{'w':{},'j':{}})
        self.store.change(self.task,attempts=1,last_output='old verified reply',prompt='current instruction')
        self.store.event(self.task,'dispatch','previous instruction')
        self.store.event(self.task,'dispatch_receipt',json.dumps({'session':'worker-exact','attempt':1,'request_id':'a'*32,'durable':True}))
        self.store.event(self.task,'worker_result','end_turn\nold verified reply')
        self.store.event(self.task,'decision',json.dumps({'action':'continue','prompt':'current instruction'}))
    def tearDown(self):
        self.tmp.cleanup()

    def test_predispatch_retry_exhaustion_wakes_controller_with_durable_failure(self):
        with patch('agent_supervisor.runtime.client',side_effect=RuntimeError('connection refused')):
            for n in range(MAX_RETRIES):
                self.rt.step(self.store.get(self.task))
                t=self.store.get(self.task);self.assertEqual(t['status'],'queued');self.assertEqual(t['attempts'],1)
                self.store.change(self.task,next_at=0)
            self.rt.step(self.store.get(self.task))
        self.store.recover()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'review')
        self.assertEqual(t['attempts'],1)
        self.assertEqual(t['last_output'],'old verified reply')
        self.assertEqual(len([e for e in self.store.events(self.task) if e['kind']=='worker_dispatch_failure']),1)
        facts=self.store.worker_recovery_context(self.task)
        self.assertFalse(facts['current_instruction_admitted'])
        self.assertEqual(facts['instruction'],'current instruction')
        self.assertIn('connection refused',facts['failure']['error'])
        self.assertFalse(facts['last_worker_result_is_current'])
        controller_prompt(self.store,t,'b'*32,'decision_raw','fallback',{},0)
        ctx=json.loads((self.store.path.parent/'task-context'/self.task/('controller-'+'b'*32+'.json')).read_text('utf8'))
        self.assertEqual(ctx['worker_recovery'],facts)

    def test_terminal_dispatch_failure_reaches_same_controller_once(self):
        with patch('agent_supervisor.runtime.client',side_effect=RuntimeError('403 permission denied')):
            self.rt.step(self.store.get(self.task))
        self.store.recover()
        calls=[]
        outer=self
        class Controller:
            cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True,'asNativeReceipt':True}}
            def call(self,method,params,timeout=None):
                if method=='session/list':return {'sessions':[{'sessionId':'main-exact','cwd':str(outer.controller),'status':'idle'}]}
                assert method=='session/asState'
                return {'status':'idle'}
            def session(self,sid=None):
                assert sid=='main-exact',sid;return sid
            def prompt(self,sid,prompt,on_update=None,request_id=None):
                assert sid=='main-exact'
                calls.append(request_id)
                ctx=json.loads((outer.store.path.parent/'task-context'/outer.task/('controller-'+request_id+'.json')).read_text('utf8'))
                assert not ctx['worker_recovery']['current_instruction_admitted'],ctx['worker_recovery']
                assert '403 permission denied' in ctx['worker_recovery']['failure']['error'],ctx['worker_recovery']
                d={'action':'blocked','reason':'needs worker authorization','prompt':'','evidence':{},'status_report':{'summary':'blocked','handled':'verified error','next_step':'authorization'}}
                return {'text':json.dumps(d),'stopReason':'end_turn'}
        @contextmanager
        def bridge(config,cwd):
            assert Path(cwd).resolve()==outer.controller.resolve(),(cwd,str(outer.controller))
            yield Controller()
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            self.rt.tick()
            self.store.recover()
            for _ in range(3):self.rt.tick()
        self.assertEqual(self.store.get(self.task)['status'],'blocked',self.store.get(self.task)['reason'])
        self.assertEqual(len(calls),1)
        self.assertEqual(self.store.get(self.task)['attempts'],1)
        self.assertEqual(len([e for e in self.store.events(self.task) if e['kind']=='worker_dispatch_failure']),1)

    def test_confirmed_controller_interruption_restarts_judgment_not_worker(self):
        self.store.change(self.task,status='review')
        outer=self;calls=[]
        class Controller:
            cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeState':True,'asNativeReceipt':True,'asNativeDurableReceipt':True}}
            def call(self,method,params,timeout=None):
                if method=='session/list':return {'sessions':[{'sessionId':'main-exact','cwd':str(outer.controller.resolve()),'status':'idle'}]}
                assert method=='session/asState',method
                return {'status':'idle'}
            def session(self,sid=None):
                assert sid=='main-exact',sid
                return sid
            def prompt(self,sid,prompt,on_update=None,request_id=None):
                calls.append(request_id)
                if len(calls)==1:
                    old={'action':'continue','reason':'partial decision','prompt':'DO NOT REPLAY','evidence':{},'status_report':{'summary':'partial','handled':'','next_step':'old'}}
                    outer.store.submit_controller_report(outer.task,request_id,old)
                    return {'text':'controller stopped mid-round','stopReason':'interrupted'}
                facts=json.loads((outer.store.path.parent/'task-context'/outer.task/('controller-'+request_id+'.json')).read_text('utf8'))
                assert facts['controller_interruption']['request_id']==calls[0],facts
                assert facts['controller_interruption']['stop_reason']=='interrupted'
                d={'action':'blocked','reason':'needs verified evidence','prompt':'','evidence':{},'status_report':{'summary':'blocked','handled':'checked','next_step':'verify'}}
                return {'text':json.dumps(d),'stopReason':'end_turn'}
        @contextmanager
        def bridge(config,cwd):
            assert Path(cwd).resolve()==outer.controller.resolve()
            yield Controller()
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            self.rt.tick()
            t=self.store.get(self.task);self.assertEqual(t['status'],'review',t['reason'])
            self.assertEqual(t['attempts'],1)
            self.store.recover()
            self.store.change(self.task,next_at=0)
            self.rt.tick()
            t=self.store.get(self.task);self.assertEqual(t['status'],'blocked',t['reason'])
            self.rt.tick()
        self.assertEqual(len(calls),2)
        self.assertNotEqual(calls[0],calls[1])
        self.assertEqual(self.store.get(self.task)['attempts'],1)

    def test_missing_worker_profile_returns_to_available_original_controller(self):
        self.rt=Runtime(self.store,{'j':{}})
        self.rt.tick()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'review',t['reason'])
        self.assertEqual(t['attempts'],1)
        self.assertFalse(self.store.worker_recovery_context(self.task)['current_instruction_admitted'])

    def test_unknown_worker_creation_never_retries_creation(self):
        p=self.project.parent/'other';p.mkdir()
        ident=self.store.add(p,'w','j','creation',load_workflow(ROOT/'workflows'/'example'),
            controller_session='main-exact',controller_project=self.controller,
            visibility='native-create',handoff_version=2)
        calls=[]
        class Worker:
            cap={'_meta':{'asNativeVisible':True,'asNativeCreate':True,'asPromptEnabled':True},'sessionCapabilities':{'resume':{}}}
            def session(self,sid=None):
                calls.append(sid)
                raise RuntimeError('connection reset after possible session creation')
        @contextmanager
        def bridge(*a):
            yield Worker()
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            self.rt.step(self.store.get(ident))
            t=self.store.get(ident);self.assertEqual(t['status'],'review',t['reason'])
            self.assertEqual(t['attempts'],0)
            self.store.change(ident,status='queued',next_at=0)
            self.rt.step(self.store.get(ident))
        self.assertEqual(len(calls),1)
        self.assertEqual(self.store.get(ident)['status'],'blocked')

    def test_shared_controller_task_pause_does_not_affect_other_task(self):
        p=self.project.parent/'other';p.mkdir()
        other=self.store.add(p,'w','j','second task',load_workflow(ROOT/'workflows'/'example'),
            controller_session='main-exact',controller_project=self.controller,title='宠物掉落',handoff_version=2,
            visibility='native-existing',worker_session='worker-other')
        self.store.change(self.task,status='review')
        self.store.control(other,'pause')
        self.assertEqual(self.store.get(other)['status'],'paused')
        self.assertEqual(self.store.get(self.task)['status'],'review')
        self.store.control(other,'resume')
        self.assertEqual(self.store.get(other)['status'],'queued')
        self.assertEqual(self.store.get(self.task)['status'],'review')
        self.assertEqual(self.store.get(other)['workflow']['controller'],self.store.get(self.task)['workflow']['controller'])
        self.assertNotEqual(self.store.get(other)['session'],self.store.get(self.task)['session'])
        listed=subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(self.store.path.parent),'list'],cwd=ROOT,env=dict(os.environ,PYTHONUTF8='1'),capture_output=True,encoding='utf8',timeout=25)
        self.assertEqual(listed.returncode,0,listed.stderr)
        matches=[row for row in json.loads(listed.stdout) if row['controller_session']=='main-exact' and row['title']=='宠物掉落']
        self.assertEqual([row['id'] for row in matches],[other])


    def test_permanent_failure_reports_to_original_controller_without_retry(self):
        with patch('agent_supervisor.runtime.client',side_effect=RuntimeError('403 permission denied')):
            self.rt.step(self.store.get(self.task))
        t=self.store.get(self.task);self.assertEqual(t['status'],'review')
        self.assertEqual(t['attempts'],1)
        self.assertIn('403 permission denied',self.store.worker_recovery_context(self.task)['failure']['error'])

    def test_restart_before_dispatch_does_not_recover_previous_round(self):
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.store.recover()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'queued')
        self.assertEqual(t['attempts'],1)
        self.assertFalse(self.store.worker_recovery_context(self.task)['current_instruction_admitted'])

    def test_resume_while_pause_pending_does_not_create_new_worker_turn(self):
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.assertTrue(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True))
        self.store.control(self.task,'pause')
        self.assertEqual(self.store.get(self.task)['requested'],'pause')
        self.store.control(self.task,'resume')
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'running')
        self.assertEqual(t['requested'],'')
        self.assertEqual(t['attempts'],2)
        self.assertFalse(self.store.admit_worker_dispatch(self.task,'worker-exact','d'*32,True))
        self.store.finish(self.task,'running',status='review',last_output='returned')
        self.assertEqual(self.store.get(self.task)['status'],'review')

    def test_shutdown_during_pending_pause_retains_pause_and_original_dispatch(self):
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.assertTrue(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True))
        self.store.control(self.task,'pause')
        self.store.recover()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'paused')
        self.assertEqual(t['previous'],'uncertain')
        self.assertEqual(t['attempts'],2)
        self.rt.tick()
        self.store.control(self.task,'resume')
        self.assertEqual(self.store.get(self.task)['status'],'uncertain')
        self.assertEqual(self.store.latest_dispatch_receipt(self.task)['request_id'],'c'*32)

    def test_detected_daemon_loss_uses_same_recovery_as_startup(self):
        self.store.register_daemon('fixture',12345,2,1,60)
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.assertTrue(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True))
        self.store.control(self.task,'pause')
        self.store.mark_daemon_lost()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'paused')
        self.assertEqual(t['previous'],'uncertain')
        self.assertTrue(t['worker_unconfirmed'])
        self.store.notify(self.task,'new requirement while paused')
        self.store.control(self.task,'resume')
        self.assertEqual(self.store.get(self.task)['status'],'uncertain')

    def test_user_update_before_worker_admission_returns_to_controller(self):
        self.store.notify(self.task,'new requirement before queued dispatch')
        self.assertEqual(self.store.get(self.task)['status'],'review')
        self.store.change(self.task,status='queued')
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        seen=max(e['seq'] for e in self.store.user_updates(self.task))
        self.store.notify(self.task,'newer requirement during preparation')
        self.assertFalse(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True,expected_user_seq=seen))
        self.assertEqual(self.store.get(self.task)['attempts'],1)

    def test_user_update_after_admission_is_saved_without_new_worker_dispatch(self):
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.assertTrue(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True))
        self.store.notify(self.task,'user supplement during Worker turn')
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'running')
        self.assertEqual(t['attempts'],2)
        self.assertIn('user supplement during Worker turn',[e['body'] for e in self.store.user_updates(self.task)])
        self.store.finish(self.task,'running',status='review',last_output='worker returned')
        self.assertEqual(self.store.get(self.task)['status'],'review')

    def test_shutdown_during_controller_pause_retains_pause(self):
        self.store.change(self.task,status='judging')
        self.store.control(self.task,'pause')
        self.store.recover()
        t=self.store.get(self.task)
        self.assertEqual(t['status'],'paused')
        self.assertEqual(t['previous'],'review')
        self.store.control(self.task,'resume')
        self.assertEqual(self.store.get(self.task)['status'],'review')

    def test_idle_after_new_dispatch_preserves_old_result_as_old(self):
        self.assertTrue(self.store.claim(self.task,'queued','running'))
        self.assertTrue(self.store.admit_worker_dispatch(self.task,'worker-exact','c'*32,True))
        (self.project/'partial.txt').write_text('partial edit',encoding='utf8')
        self.store.recover()
        class Worker:
            cap={'_meta':{'asNativeReceipt':True,'asNativeState':True}}
            def call(self,method,params,timeout=None):
                if method=='session/asReceipt':
                    assert params['requestId']=='c'*32
                    return {'status':'unknown','reason':'final output unavailable'}
                assert method=='session/asState'
                return {'status':'idle'}
        @contextmanager
        def bridge(*a):
            yield Worker()
        with patch('agent_supervisor.runtime.client',side_effect=bridge):
            self.rt.step(self.store.get(self.task))
        t=self.store.get(self.task);self.assertEqual(t['status'],'review')
        self.assertEqual(t['attempts'],2)
        self.assertEqual((self.project/'partial.txt').read_text('utf8'),'partial edit')
        facts=self.store.worker_recovery_context(self.task)
        self.assertTrue(facts['current_instruction_admitted'])
        self.assertFalse(facts['last_worker_result_is_current'])
        self.assertEqual(facts['last_verified_worker_result'],'end_turn\nold verified reply')
        self.assertEqual(facts['last_observation']['status'],'idle')
        self.assertEqual(facts['dispatch_receipt']['request_id'],'c'*32)
        self.assertEqual(len([e for e in self.store.events(self.task) if e['kind']=='dispatch']),2)

if __name__=='__main__':unittest.main()

