import json,time,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.dashboard import supervision_view,supervision_strip,supervision_details,render,stamp
from agent_supervisor.state import Store
from agent_supervisor.workflow import load_workflow
ROOT=Path(__file__).resolve().parents[1]
class SupervisionStatusView(unittest.TestCase):
    def setUp(self):
        self.process={'state':'running','lock_held':True}
    def t(self,status,**kw):return dict(status=status,next_at=0,requested='',**kw)
    def test_distinguishes_worker_judge_and_hold(self):
        expected={'running':('执行轮次中','Worker'),'judging':('AI 判断中','判断'),'queued':('待派发','并发'),'review':('待监督判断','并发'),'waiting':('等待外部条件','不会反复'),'blocked':('等待解除卡点','不会反复'),'paused':('监督已暂停','恢复'),'complete':('监督已结束','不再'),'cancelled':('监督已结束','不再'),'uncertain':('待人工核实','核实')}
        for status,(label,word) in expected.items():
            with self.subTest(status=status):
                r=supervision_view(self.t(status),self.process,None,now=100)
                self.assertEqual(r['label'],label)
                self.assertIn(word,r['condition'])
    def test_process_offline_drain_and_backoff_are_not_claimed_active(self):
        r=supervision_view(self.t('running'),{'state':'heartbeat_stale','lock_held':True},None,now=100)
        self.assertNotEqual(r['label'],'执行轮次中')
        self.assertIn('核实',r['condition'])
        self.assertEqual(supervision_view(self.t('queued'),{'state':'draining','lock_held':True},None,now=100)['label'],'等待共享进程停止')
        self.assertEqual(supervision_view(dict(self.t('judge_unavailable'),next_at=120),self.process,None,now=100)['label'],'监督重试等待')
        self.assertEqual(supervision_view(dict(self.t('judge_unavailable'),next_at=1e20),self.process,None,now=100)['label'],'监督需人工恢复')
        self.assertEqual(supervision_view(dict(self.t('running'),requested='pause'),self.process,None,now=100)['label'],'轮次结束后暂停')
    def test_wait_watch_shows_verified_worker_controller_and_schedule(self):
        task=dict(self.t('uncertain'),next_at=130,worker_unconfirmed=1,workflow={'worker_surface':'native-existing','controller':{'session':'controller'}})
        watch={'mode':'wait','session':'worker','attempt':1,'request_id':'w1'}
        events=[{'kind':'controller_dispatch','at':70,'body':json.dumps({'request_id':'c1'})},
                {'kind':'controller_result','at':80,'body':json.dumps({'request_id':'c1','result':{'stopReason':'end_turn'}})}]
        worker={'kind':'worker_observation','at':91,'checked_at':90,'status':'unknown','terminal_confirmed':False,'reason':'terminal receipt not durably persisted'}
        view=supervision_view(task,self.process,None,now=100,worker=worker,watch=watch,events=events)
        self.assertEqual(view['label'],'持续核实执行回执')
        self.assertIn('未持久化',view['worker_label'])
        self.assertNotIn('正在执行',view['worker_label'])
        self.assertEqual(view['controller_label'],'主控本轮已结束，回执已记录')
        self.assertEqual(view['worker_checked'],stamp(90))
        self.assertEqual(view['controller_checked'],stamp(80))
        self.assertEqual(view['next_check'],stamp(130))
        self.assertIn('不重新派发',view['condition'])
        view=supervision_view(task,self.process,None,now=100,worker=dict(worker,status='running',reason=''),watch=watch,events=events)
        self.assertEqual(view['label'],'等待执行回合结束')
        self.assertIn('最近核实正在执行',view['worker_label'])
        view=supervision_view(dict(task,next_at=1e20),self.process,None,now=100,worker=worker,watch=watch,events=events)
        self.assertEqual(view['next_check'],'')
        self.assertNotEqual(view['label'],'持续核实执行回执')

    def test_controller_dispatch_and_receipt_wait_do_not_assume_execution(self):
        task=dict(self.t('review'),workflow={'controller':{'session':'controller'}})
        events=[{'kind':'controller_dispatch','at':50,'body':json.dumps({'request_id':'old'})},
                {'kind':'controller_result','at':60,'body':json.dumps({'request_id':'old','result':{'stopReason':'end_turn'}})},
                {'kind':'controller_dispatch','at':70,'body':json.dumps({'request_id':'new'})},
                {'kind':'controller_report','at':80,'body':json.dumps({'request_id':'new','report':{}})},
                {'kind':'controller_receipt_unknown','at':90,'body':'new'}]
        view=supervision_view(task,self.process,None,now=100,worker={'kind':'dispatch','at':91},events=events)
        self.assertEqual(view['controller_label'],'主控已提交判断，终态待核实')
        self.assertEqual(view['controller_checked'],stamp(90))
        self.assertEqual(view['worker_checked'],'尚未核实')
        self.assertEqual(view['next_check'],'')
        self.assertNotIn('正在执行',view['worker_label'])
        view=supervision_view(task,self.process,None,now=100,worker={'kind':'worker_observation','status':'complete','terminal_confirmed':False,'at':92},events=events)
        self.assertIn('回执未确认',view['worker_label'])

    def test_render_real_watch_fields_keeps_old_decision_only_in_details(self):
        with tempfile.TemporaryDirectory() as temp:
            d=Path(temp);project=d/'project';project.mkdir()
            store=Store(d/'state'/'state.sqlite3')
            workflow=load_workflow(ROOT/'workflows'/'example')
            task=store.add(project,'w','j','fixture',workflow)
            store.change(task,status='uncertain',session='worker',attempts=1,worker_unconfirmed=1,next_at=time.time()+30,reason='obsolete inProgress previous decision')
            receipt={'session':'worker','attempt':1,'request_id':'w1'}
            store.event(task,'dispatch_receipt',json.dumps(receipt))
            store.event(task,'worker_watch',json.dumps(dict(receipt,user_seq=0,mode='wait')))
            store.event(task,'worker_observation',json.dumps(dict(receipt,status='unknown',checked_at=time.time(),terminal_confirmed=False,reason='terminal receipt not durably persisted')))
            self.assertIsNotNone(store.latest_worker_watch(task))
            with patch('agent_supervisor.dashboard.pc.status',return_value={'process':self.process,'counts':{'uncertain':1}}):
                page=render(store,'token')
            summary=page.split('id="task-'+task+'"',1)[1].split('</summary>',1)[0]
            self.assertIn('持续核实执行回执',summary)
            self.assertIn('执行状态未知，原回执未持久化',summary)
            self.assertIn('监督下一步',summary)
            self.assertIn('下次核查',summary)
            self.assertNotIn('obsolete inProgress previous decision',summary)
            self.assertIn('上次监督记录',page)
            self.assertIn('obsolete inProgress previous decision',page)

    def test_scheduled_controller_check_is_separate_from_task_lifecycle(self):
        instruction='<script>alert(1)</script> '+('a'*160)+' end'
        base=dict(self.t('waiting'),wake_id='check1',wake_at=130,wake_instruction=instruction,wake_started_at=None)
        future=supervision_view(base,self.process,None,now=100)
        self.assertEqual(future['label'],'等待外部条件')
        self.assertEqual(future['scheduled_wake']['state'],'scheduled')
        self.assertEqual(future['scheduled_wake']['time'],stamp(130))
        short=supervision_strip(future);full=supervision_details(future)
        self.assertIn('计划核查',short);self.assertIn(stamp(130),short)
        self.assertNotIn('<script>',short+full);self.assertIn('&lt;script&gt;',full)
        self.assertNotIn('a'*160,short);self.assertIn('a'*160+' end',full)
        due=supervision_view(base,self.process,None,now=131)
        self.assertEqual(due['scheduled_wake']['state'],'due')
        entered=supervision_view(dict(base,status='review',wake_started_at=132),self.process,None,now=133)
        self.assertEqual(entered['scheduled_wake']['state'],'inflight')
        self.assertIn('等待主控结果',entered['scheduled_wake']['label'])
        self.assertEqual(entered['scheduled_wake']['started'],stamp(132))
        paused=supervision_view(dict(base,status='paused'),self.process,None,now=140)
        self.assertEqual(paused['scheduled_wake']['state'],'paused')
        for task in [self.t('waiting'),dict(base,status='complete'),dict(base,status='cancelled'),dict(base,requested='cancel'),dict(base,wake_id=''),dict(base,wake_at=1e20)]:
            with self.subTest(task=task['status']):
                view=supervision_view(task,self.process,None,now=100)
                self.assertIsNone(view['scheduled_wake']);self.assertNotIn('计划核查',supervision_strip(view))
        offline=supervision_view(base,{'state':'stopped'},None,now=100)
        self.assertIn('监督未在正常调度',offline['scheduled_wake']['label'])

    def test_startup_lock_retries_a_brief_status_probe_but_never_bypasses_lock(self):
        from agent_supervisor import process_control as pc
        from contextlib import contextmanager
        calls=[]
        @contextmanager
        def transient(path):
            calls.append(path)
            if len(calls)==1:raise pc.DaemonBusy('brief probe')
            yield
        with patch('agent_supervisor.process_control.daemon_lock',side_effect=transient):
            with pc.startup_lock(Path('fixture'),wait=0.5):
                self.assertEqual(len(calls),2)
        @contextmanager
        def busy(path):
            raise pc.DaemonBusy('other supervisor owns lock')
            yield
        with patch('agent_supervisor.process_control.daemon_lock',side_effect=busy):
            with self.assertRaises(pc.DaemonBusy):
                with pc.startup_lock(Path('fixture'),wait=0.05):self.fail('lock bypassed')
    def test_last_judgment_not_last_heartbeat_or_recent_worker_event(self):
        with tempfile.TemporaryDirectory() as temp:
            d=Path(temp); project=d/'project';project.mkdir()
            s=Store(d/'state'/'state.sqlite3')
            task=s.add(project,'w','j','sample',load_workflow(ROOT/'workflows'/'example'))
            s.event(task,'decision',json.dumps({'action':'blocked','reason':'waiting on evidence'}))
            result=s.events(task,1)[0]
            for _ in range(14):s.event(task,'agent_update','not a judgment')
            s.change(task,status='blocked',reason='waiting on evidence')
            found=s.latest_supervision_result(task)
            self.assertEqual(found['at'],result['at'])
            p={'state':'running','lock_held':True,'heartbeat':time.time(),'heartbeat_age_seconds':0.1,'interval':2,'parallel':4}
            with patch('agent_supervisor.dashboard.pc.status',return_value={'process':p,'counts':{'blocked':1}}):
                page=render(s,'token')
            self.assertIn('等待解除卡点',page)
            self.assertIn('最近监督判断',page)
            self.assertIn('继续条件',page)
            self.assertIn('不会反复',page)

if __name__=='__main__':unittest.main()
