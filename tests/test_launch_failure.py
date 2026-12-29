import json,os,sys,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.dashboard import render
from agent_supervisor.workflow import load_workflow
ROOT=Path(__file__).resolve().parents[1]
class LaunchFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.project=self.base/'project';self.project.mkdir()
        self.state=self.base/'state';self.store=Store(self.state/'state.sqlite3')
    def tearDown(self):self.tmp.cleanup()
    def cli(self,*args):
        return subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(self.state),*args],cwd=ROOT,env=dict(os.environ,PYTHONUTF8='1'),capture_output=True,encoding='utf8',timeout=25)
    def test_preflight_error_is_separate_and_rendered(self):
        result=self.cli('launch-failed','--confirm-start','--project',str(self.project),'--workflow','example','--goal','visible test','--reason','native session refused <script>')
        self.assertEqual(result.returncode,0,result.stderr)
        items=self.store.launch_failures()
        self.assertEqual(len(items),1);self.assertEqual(items[0]['reason'],'native session refused <script>')
        self.assertEqual(self.store.list(),[])
        p={'state':'running','lock_held':True,'heartbeat_age_seconds':0}
        with patch('agent_supervisor.dashboard.pc.status',return_value={'process':p,'counts':{}}):
            page=render(self.store,'token')
        self.assertIn('启动未成功',page);self.assertIn('native session refused &lt;script&gt;',page)
        self.assertIn('共 0 条',page);self.assertNotIn('data-family="',page)
    def test_launch_records_are_collapsible_and_interleaved_by_time(self):
        wf=load_workflow(ROOT/'workflows'/'example')
        a=self.base/'a';a.mkdir()
        b=self.base/'b';b.mkdir()
        with patch('agent_supervisor.state.time.time',return_value=100):
            old=self.store.add(a,'w','j','older active',wf)
        with patch('agent_supervisor.state.time.time',return_value=200):
            fail=self.store.record_launch_failure(a,'example','middle failure','not started')
        with patch('agent_supervisor.state.time.time',return_value=300):
            new=self.store.add(b,'w','j','newer completed',wf)
        self.store.change(new,status='complete')
        p={'state':'running','lock_held':True,'heartbeat_age_seconds':0}
        with patch('agent_supervisor.dashboard.pc.status',return_value={'process':p,'counts':{}}):
            page=render(self.store,'token')
        marker=f'id="launch-{fail["id"]}"'
        self.assertNotIn('id="launch-failure-history"',page)
        self.assertLess(page.index(f'id="task-{new}"'),page.index(marker))
        self.assertLess(page.index(marker),page.index(f'id="task-{old}"'))
        block=page[page.index(marker):page.index(f'id="task-{old}"')]
        self.assertIn('</summary>',block)
        self.assertGreater(block.index('not started'),block.index('</summary>'))
        self.assertNotIn('name="action"',block)
        self.assertNotIn('data-family=',block[:block.index('</article>')])
        self.assertIn('共 2 条',page)
    def test_unconfirmed_or_query_does_not_make_attempt(self):
        r=self.cli('launch-failed','--project',str(self.project),'--workflow','example','--goal','test','--reason','not authorized')
        self.assertNotEqual(r.returncode,0);self.assertEqual(self.store.launch_failures(),[])
        r=self.cli('list');self.assertEqual(r.returncode,0);self.assertEqual(self.store.launch_failures(),[])
    def test_add_failure_automatically_records_reason_but_success_not_failed(self):
        r=self.cli('add','--register-task','--background-supervisor','--project',str(self.project),'--workflow','example','--worker','w','--supervisor','s','--goal','missing agents')
        self.assertNotEqual(r.returncode,0);self.assertEqual(self.store.list(),[])
        entries=self.store.launch_failures()
        self.assertEqual(len(entries),1);self.assertIn('configure both agents',entries[0]['reason'])
        # Valid registration remains a normal task, not a launch failure.
        (self.state/'agents.json').write_text(json.dumps({'w':{'type':'command','command':['fake']},'s':{'type':'command','command':['fake']}}),encoding='utf8')
        r=self.cli('add','--register-task','--background-supervisor','--project',str(self.project),'--workflow','example','--worker','w','--supervisor','s','--goal','success')
        self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(len(self.store.list()),1);self.assertEqual(len(self.store.launch_failures()),1)

if __name__=='__main__':unittest.main()
