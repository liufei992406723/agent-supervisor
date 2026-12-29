import tempfile,pathlib,sys,json,unittest
from agent_supervisor.acp import AcpClient,AgentError
ROOT=pathlib.Path(__file__).resolve().parents[1];BRIDGE=ROOT/'agent_supervisor'/'adapters'/'codex_background.py';FIXTURE=ROOT/'tests'/'fixture_codex_background.py'
SID='01a22222-2222-7222-8222-222222222222'
class CodexBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name);self.state=self.root/'fixture.json';self.project=self.root/'project';self.project.mkdir();self.data={'cwd':str(self.project),'methods':[]};self.write()
    def tearDown(self):self.tmp.cleanup()
    def write(self):self.state.write_text(json.dumps(self.data),encoding='utf-8')
    def read(self):return json.loads(self.state.read_text(encoding='utf-8'))
    def client(self,role='worker'):
        return AcpClient([sys.executable,'-B',str(BRIDGE),'--codex-argv-json',json.dumps([sys.executable,'-B',str(FIXTURE),str(self.state)]),'--role',role,'--timeout','2'],self.project,timeout=8,initialize_timeout=5,session_timeout=5)
    def test_new_and_resume_same_id_and_committed_text(self):
        with self.client() as c:
            self.assertNotIn('list',c.cap['sessionCapabilities']);self.assertEqual(c.session(),SID)
            r=c.prompt(SID,'fixture');self.assertEqual(r['text'],'fixture visible response');self.assertEqual(r['stopReason'],'end_turn')
        d=self.read();self.assertEqual(d['turn_settings']['sandboxPolicy']['type'],'workspaceWrite');self.assertFalse(d['turn_settings']['sandboxPolicy']['networkAccess']);self.assertEqual(d['turn_settings']['approvalPolicy'],'never')
        with self.client() as c:self.assertEqual(c.session(SID),SID)
        self.assertIn('thread/resume',self.read()['methods'])
    def test_judge_is_readonly(self):
        with self.client('judge') as c:
            sid=c.session();c.prompt(sid,'fixture')
        d=self.read();self.assertEqual(d['settings']['sandbox'],'read-only');self.assertEqual(d['turn_settings']['sandboxPolicy'],{'type':'readOnly','networkAccess':False})
    def test_reject_unsafe_effective_policy_before_prompt(self):
        self.data['policy_mode']='unsafe';self.write()
        with self.client() as c:
            with self.assertRaises(AgentError):c.session()
        self.assertNotIn('turn/start',self.read()['methods'])
    def test_never_grant_approval_or_return_success(self):
        self.data['mode']='approval';self.write()
        with self.client() as c:
            sid=c.session()
            with self.assertRaises(AgentError):c.prompt(sid,'fixture')
        self.assertIn('error',self.read()['approval_reply'])
    def test_failed_turn_not_success(self):
        self.data['turn_status']='failed';self.write()
        with self.client() as c:
            sid=c.session()
            with self.assertRaises(AgentError):c.prompt(sid,'fixture')
if __name__=='__main__':unittest.main()
