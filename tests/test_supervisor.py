import json, sys, tempfile, unittest
from pathlib import Path
from agent_supervisor.workflow import load_workflow, check_decision
from agent_supervisor.state import Store
from agent_supervisor.acp import AcpClient
from agent_supervisor.runtime import Runtime

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=[sys.executable, str(ROOT/'tests'/'fixture_agent.py')]
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.p=Path(self.tmp.name); self.one=self.p/'one'; self.one.mkdir()
        self.two=self.p/'two'; self.two.mkdir()
        self.store=Store(self.p/'state.sqlite3')
        self.w=load_workflow(ROOT/'workflows'/'example')
        self.agents={'fixture':FIXTURE}
    def tearDown(self): self.tmp.cleanup()
    def add(self,p=None,workflow=None):
        return self.store.add(str(p or self.one),'fixture','fixture','Build test file',workflow or self.w)
    def test_workflow_completion_requires_all_evidence(self):
        for evidence in ({}, {'work':'file created'}):
            with self.assertRaises(ValueError):
                check_decision({'action':'complete','status_report':{'summary':'Completed','handled':'Checked result','next_step':''},'reason':'done','evidence':evidence},self.w)
        self.assertEqual(check_decision({'action':'complete','status_report':{'summary':'Completed','handled':'Checked result','next_step':''},'reason':'done','evidence':{'work':'created','review':'tested'}},self.w)['action'],'complete')
    def test_same_result_different_workflows(self):
        short=dict(self.w);short['stages']=[{'id':'work','description':'work'}]
        decision={'action':'complete','status_report':{'summary':'Completed','handled':'Checked result','next_step':''},'reason':'done','evidence':{'work':'created'}}
        self.assertEqual(check_decision(decision,short)['action'],'complete')
        with self.assertRaises(ValueError): check_decision(decision,self.w)
    def test_end_to_end_two_projects(self):
        a=self.add(); b=self.add(self.two)
        rt=Runtime(self.store,self.agents)
        for _ in range(6): rt.tick()
        for i,p in [(a,self.one),(b,self.two)]:
            t=self.store.get(i)
            self.assertEqual(t['status'],'complete')
            self.assertEqual((p/'result.txt').read_text(),'done')
            self.assertEqual(t['attempts'],2)
            self.assertEqual(t['judgments'],2)
            self.assertTrue(t['evidence']['review'])
    def test_wait_does_not_repeat_without_event(self):
        i=self.add(); self.store.change(i,status='waiting',reason='planner')
        Runtime(self.store,self.agents).tick()
        self.assertEqual(self.store.get(i)['judgments'],0)
        self.store.notify(i,'Planner responded')
        self.assertEqual(self.store.get(i)['status'],'review')
    def test_restart_unconfirmed_dispatch_never_retries(self):
        i=self.add();self.store.change(i,status='running',attempts=1)
        self.store.recover();t=self.store.get(i)
        self.assertEqual(t['status'],'uncertain')
        Runtime(self.store,self.agents).tick()
        self.assertEqual(self.store.get(i)['attempts'],1)
    def test_supervisor_unavailable_preserves_worker_result(self):
        i=self.add();rt=Runtime(self.store,{'fixture':FIXTURE})
        rt.run_worker(self.store.get(i))
        t=self.store.get(i);self.assertEqual(t['status'],'review')
        broken=Runtime(self.store,{'fixture':['nonexistent-fixture-command']})
        broken.judge(t)
        t=self.store.get(i);self.assertEqual(t['status'],'judge_unavailable')
        self.assertTrue(t['last_output'])
        self.store.change(i,next_at=0)
        rt.tick()
        self.assertEqual(self.store.get(i)['status'],'queued')
    def test_acp_new_resume_and_prompt(self):
        with AcpClient(FIXTURE,self.one) as acp:
            sid=acp.session()
            result=acp.prompt(sid,'initialize test')
            self.assertEqual(result['stopReason'],'end_turn')
            self.assertTrue(result['text'])
        with AcpClient(FIXTURE,self.one) as acp:
            self.assertEqual(acp.session(sid),sid)
if __name__=='__main__':unittest.main()
