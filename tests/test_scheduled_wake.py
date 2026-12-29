import json,tempfile,time,unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.runtime import Runtime
from agent_supervisor.workflow import load_workflow,check_decision
ROOT=Path(__file__).resolve().parents[1]

class ScheduledChecks(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.project=self.root/'worker';self.project.mkdir()
        self.main=self.root/'main';self.main.mkdir()
        self.store=Store(self.root/'state'/'state.sqlite3');self.workflow=load_workflow(ROOT/'workflows/example')
        self.id=self.store.add(self.project,'w','c','scheduled check',self.workflow,controller_session='original-main',controller_project=self.main)
        self.store.change(self.id,status='review',attempts=1,last_output='old worker complete')
        self.instruction='Read exact current facts only.\n第二行保持原样。'
        self.decisions=[self.decision('wait',{'delay_seconds':37,'instruction':self.instruction}),self.decision('wait')]
        self.calls=[];self.receipts={};self.state='idle';self.disconnect=False;self.update_before_admission=False
        self.runtime=Runtime(self.store,{'w':{'role':'worker'},'c':{'role':'controller'}})
    def tearDown(self):self.temp.cleanup()
    def decision(self,action,wake=None):
        return {'action':action,'reason':'verified','evidence':{},'prompt':'next authorized work' if action=='continue' else '',
                'status_report':{'summary':'waiting','handled':'checked','next_step':'check'},**({'wake':wake} if wake is not None else {})}
    @contextmanager
    def bridge(self,cfg,cwd):
        self.assertEqual(cfg.get('role'),'controller','scheduler must not call Worker')
        f=self
        class Agent:
            cap={'sessionCapabilities':{'list':{},'resume':{}},'_meta':{'asNativeVisible':True,'asPromptEnabled':True,'asNativeReceipt':True,'asNativeDurableReceipt':True,'asNativeState':True}}
            def call(self,method,p,timeout=None):
                if method=='session/list':return {'sessions':[{'sessionId':'original-main','cwd':str(f.main.resolve()),'status':f.state,'providerStatus':'notLoaded' if f.state=='unknown_desktop_state' else f.state}]}
                if method=='session/asState':return {'status':f.state}
                if method=='session/asReceipt':return f.receipts.get(p['requestId'],{'status':'unknown'})
                raise AssertionError(method)
            def session(self,sid=None):
                f.assertEqual(sid,'original-main')
                if f.update_before_admission:
                    f.update_before_admission=False;f.store.notify(f.id,'new explicit authorized update')
                return sid
            def prompt(self,sid,text,on_update=None,request_id=None):
                f.assertEqual(sid,'original-main')
                f.calls.append((sid,text,request_id))
                result={'text':json.dumps(f.decisions.pop(0),ensure_ascii=False),'stopReason':'end_turn'}
                f.receipts[request_id]={'status':'complete',**result}
                if f.disconnect:raise RuntimeError('transport closed after dispatch')
                return result
        yield Agent()
    def tick_at(self,now=None):
        with patch('agent_supervisor.runtime.client',side_effect=self.bridge),patch('time.time',return_value=now or time.time()):
            self.runtime.tick()
    def test_validation(self):
        valid={'delay_seconds':37,'instruction':self.instruction}
        self.assertEqual(check_decision(self.decision('wait',valid),self.workflow)['wake'],valid)
        for bad in ({'delay_seconds':0,'instruction':'x'},{'delay_seconds':True,'instruction':'x'},{'delay_seconds':604801,'instruction':'x'},{'delay_seconds':1.5,'instruction':'x'},{'delay_seconds':1,'instruction':' '},{'delay_seconds':1,'instruction':'x'*2001},{'delay_seconds':1,'instruction':'x','interval':7},'bad'):
            with self.subTest(bad=bad),self.assertRaises(ValueError):check_decision(self.decision('wait',bad),self.workflow)
        with self.assertRaises(ValueError):check_decision(self.decision('continue',valid),self.workflow)
    def test_one_shot_same_main_only_and_reboot(self):
        self.tick_at();t=self.store.get(self.id)
        self.assertEqual(t['status'],'waiting');self.assertTrue(t['wake_id']);self.assertEqual(t['wake_instruction'],self.instruction)
        self.assertIsNone(t['wake_started_at']);due=t['wake_at'];first=t['wake_id']
        self.tick_at(due-1);self.assertEqual(len(self.calls),1)
        self.store.recover();self.tick_at(due+1);t=self.store.get(self.id)
        self.assertEqual(t['status'],'waiting');self.assertFalse(t['wake_id']);self.assertIsNone(t['wake_at'])
        self.assertEqual(len(self.calls),2);self.assertIn(self.instruction,self.calls[-1][1]);self.assertIn(first,self.calls[-1][1])
        self.tick_at(due+1000);self.assertEqual(len(self.calls),2);self.assertEqual(t['attempts'],1)
    def test_busy_and_late_receipt_does_not_repeat(self):
        self.tick_at();t=self.store.get(self.id);due=t['wake_at'];wid=t['wake_id']
        self.state='running';self.tick_at(due+1);self.assertEqual(len(self.calls),1)
        t=self.store.get(self.id);self.assertEqual(t['wake_id'],wid);self.assertIsNotNone(t['wake_started_at'])
        self.state='idle';self.disconnect=True;self.tick_at(due+60);self.assertEqual(len(self.calls),2)
        self.store.recover();self.disconnect=False;self.tick_at(due+100);t=self.store.get(self.id)
        self.assertEqual(t['status'],'waiting');self.assertFalse(t['wake_id']);self.assertEqual(len(self.calls),2)
    def test_pause_and_notify_cancel_future_check(self):
        self.tick_at();t=self.store.get(self.id);due=t['wake_at'];wid=t['wake_id']
        self.store.control(self.id,'pause');self.tick_at(due+100);self.assertEqual(len(self.calls),1)
        self.assertEqual(self.store.get(self.id)['wake_id'],wid)
        self.store.control(self.id,'resume');self.store.notify(self.id,'new authorized instruction');t=self.store.get(self.id)
        self.assertFalse(t['wake_id']);self.tick_at(due+101);self.assertEqual(len(self.calls),2);self.assertNotIn(self.instruction,self.calls[-1][1])
    def test_cancel_clears_before_due(self):
        self.tick_at();due=self.store.get(self.id)['wake_at'];self.store.control(self.id,'cancel')
        self.tick_at(due+100);t=self.store.get(self.id)
        self.assertEqual(t['status'],'cancelled');self.assertFalse(t['wake_id']);self.assertEqual(len(self.calls),1)

    def test_due_activation_survives_restart_and_new_schedule_is_distinct(self):
        self.decisions[1]=self.decision('blocked',{'delay_seconds':99,'instruction':'new check only'})
        self.decisions.append(self.decision('wait'))
        self.tick_at();t=self.store.get(self.id);due=t['wake_at'];first=t['wake_id']
        self.assertTrue(self.store.activate_due_wake(self.id,first,due+1))
        self.assertFalse(self.store.activate_due_wake(self.id,first,due+1))
        self.store.recover();self.tick_at(due+3);t=self.store.get(self.id)
        self.assertEqual(t['status'],'blocked');self.assertNotEqual(t['wake_id'],first);self.assertEqual(t['wake_instruction'],'new check only')
        self.assertIsNone(t['wake_started_at']);self.assertEqual(len(self.calls),2)
        self.tick_at(t['wake_at']+1);self.assertEqual(len(self.calls),3);self.assertFalse(self.store.get(self.id)['wake_id'])
    def test_notification_before_scheduled_admission_cancels_old_prompt(self):
        self.tick_at();due=self.store.get(self.id)['wake_at']
        self.update_before_admission=True;self.tick_at(due+1)
        t=self.store.get(self.id);self.assertEqual(len(self.calls),1);self.assertFalse(t['wake_id']);self.assertEqual(t['status'],'review')
        self.tick_at(due+100);self.assertEqual(len(self.calls),2);self.assertNotIn('【到期的一次性原主控核查】',self.calls[-1][1])
    def test_atomic_decision_schedule_rollback(self):
        self.store.change(self.id,status='judging')
        d=self.decision('wait',{'delay_seconds':10,'instruction':'check'});original=self.store._event
        def break_commit(db,i,kind,body):
            if kind=='decision':raise RuntimeError('simulated crash during commit')
            return original(db,i,kind,body)
        with patch.object(self.store,'_event',side_effect=break_commit):
            with self.assertRaises(RuntimeError):self.store.finish(self.id,'judging',status='waiting',decision_event=d)
        t=self.store.get(self.id);self.assertEqual(t['status'],'judging');self.assertFalse(t['wake_id'])
        self.assertFalse(any(e['kind']=='wake_scheduled' for e in self.store.events(self.id)))
    def test_held_worker_schedule_can_check_but_never_redispatch(self):
        self.store.change(self.id,status='review',worker_unconfirmed=1,session='worker-held')
        self.decisions[1]=self.decision('continue')
        self.tick_at();t=self.store.get(self.id);due=t['wake_at']
        self.assertEqual(t['status'],'uncertain');self.assertEqual(t['worker_unconfirmed'],1)
        self.tick_at(due+1);t=self.store.get(self.id)
        self.assertEqual(len(self.calls),2);self.assertEqual(t['status'],'uncertain');self.assertEqual(t['worker_unconfirmed'],1);self.assertFalse(t['wake_id'])
        with self.assertRaises(ValueError):self.store.add(self.project,'w','c','other task',self.workflow)
    def test_no_native_controller_cannot_register_schedule(self):
        project=self.root/'batch';project.mkdir()
        i=self.store.add(project,'w','background','batch',self.workflow)
        self.store.change(i,status='judging')
        d=self.decision('wait',{'delay_seconds':15,'instruction':'check'})
        with self.assertRaises(ValueError):self.store.finish(i,'judging',status='waiting',decision_event=d)
        self.assertFalse(self.store.get(i)['wake_id'])
    def test_due_waits_for_exact_controller_readiness_without_model_retry(self):
        self.tick_at();due=self.store.get(self.id)['wake_at'];self.state='unknown_desktop_state'
        for n in range(6):
            self.tick_at(due+1+n*40);t=self.store.get(self.id)
            self.assertEqual(t['status'],'review');self.assertIsNotNone(t['wake_started_at']);self.assertEqual(len(self.calls),1);self.assertLess(t['next_at'],1e19)
        self.state='idle';self.tick_at(due+300);self.assertEqual(len(self.calls),2);self.assertFalse(self.store.get(self.id)['wake_id'])
    def test_pause_requested_during_admitted_check_survives_process_recovery(self):
        self.tick_at();due=self.store.get(self.id)['wake_at'];self.disconnect=True
        self.tick_at(due+1);self.assertEqual(len(self.calls),2)
        t=self.store.get(self.id);wid=t['wake_id'];self.assertIsNotNone(t['wake_started_at'])
        self.store.change(self.id,status='judging');self.store.control(self.id,'pause')
        self.store.recover();t=self.store.get(self.id)
        self.assertEqual(t['status'],'paused');self.assertEqual(t['wake_id'],wid)
        self.tick_at(due+100);self.assertEqual(len(self.calls),2)
        self.disconnect=False;self.store.control(self.id,'resume');self.tick_at(due+101)
        self.assertEqual(len(self.calls),2);self.assertFalse(self.store.get(self.id)['wake_id'])
if __name__=='__main__':unittest.main()
