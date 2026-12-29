import tempfile, pathlib, sys, json, unittest
from agent_supervisor.acp import AcpClient, AgentError
ROOT=pathlib.Path(__file__).resolve().parents[1]
BRIDGE=ROOT/'agent_supervisor'/'adapters'/'codex_queue.py'
FIXTURE=ROOT/'tests'/'fixture_codex_queue.py'
SID='01a11111-1111-7111-8111-111111111111'
class CodexQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name);self.state=self.root/'fixture.json';self.project=self.root/'project';self.project.mkdir()
        self.data={'id':SID,'cwd':str(self.project),'methods':[],'queue_count':0,'turns':[{'id':'old-turn','status':'completed','startedAt':90,'completedAt':91,'durationMs':1000}],'items':[{'turnId':'old-turn','item':{'type':'agentMessage','id':'old-item','text':'old response'}}]};self.write()
    def tearDown(self):self.tmp.cleanup()
    def write(self):self.state.write_text(json.dumps(self.data),encoding='utf-8')
    def read(self):return json.loads(self.state.read_text(encoding='utf-8'))
    def client(self):
        return AcpClient([sys.executable,'-B',str(BRIDGE),'--codex-argv-json',json.dumps([sys.executable,'-B',str(FIXTURE),str(self.state)]),'--native-thread',SID,'--poll-interval','0.05','--timeout','1'],self.project,timeout=8,initialize_timeout=5,session_timeout=5)
    def test_existing_session_readback_and_prompt_correlated(self):
        with self.client() as c:
            rows=c.call('session/list',{'cwd':str(self.project)})['sessions'];self.assertEqual(rows[0]['sessionId'],SID)
            self.assertEqual(rows[0]['status'],'queue_ready');self.assertEqual(rows[0]['providerStatus'],'notLoaded');self.assertEqual(rows[0]['desktopState'],'unknown_desktop_state');self.assertIs(c.cap['_meta']['asNativeQueueSafe'],True)
            self.assertEqual(c.session(SID),SID)
            r=c.prompt(SID,'request fixture');self.assertEqual(r['stopReason'],'end_turn');self.assertEqual(r['text'],'fixture response')
        d=self.read();self.assertEqual(d['queue_count'],1);self.assertNotIn('thread/resume',d['methods']);self.assertNotIn('turn/start',d['methods']);self.assertNotIn('thread/start',d['methods']);self.assertNotIn('thread/list',d['methods'])
    def test_queue_readiness_is_not_idle_and_requires_exact_finished_history_boundary(self):
        self.data['title']='Exact visible title';self.write()
        with self.client() as c:
            row=c.call('session/list',{'cwd':str(self.project)})['sessions'][0]
            self.assertEqual(row['title'],'Exact visible title');self.assertEqual(row['status'],'queue_ready')
            self.assertEqual(row['desktopState'],'unknown_desktop_state')
        self.assertEqual(self.read()['queue_count'],0)
        for state,status,turn_status,anchor_id,anchor_turn in (
            ('idle','queue_ready','completed','old-item','old-turn'),
            ('active','running','completed','old-item','old-turn'),
            ('systemError','unknown_desktop_state','completed','old-item','old-turn'),
            ('notLoaded','running','inProgress','old-item','old-turn'),
            ('notLoaded','unknown_desktop_state','completed',None,'old-turn'),
            ('notLoaded','unknown_desktop_state','completed','old-item','mismatch'),
            ('notLoaded','unknown_desktop_state','unknown','old-item','old-turn'),
        ):
            with self.subTest(state=state,turn_status=turn_status,anchor_id=anchor_id,anchor_turn=anchor_turn):
                self.data['provider_status']=state;self.data['turns'][0]['status']=turn_status
                self.data['items'][0]['item']['id']=anchor_id;self.data['items'][0]['turnId']=anchor_turn;self.write()
                with self.client() as c:
                    row=c.call('session/list',{'cwd':str(self.project)})['sessions'][0]
                    self.assertEqual(row['status'],status);self.assertEqual(row['providerStatus'],state)
                    self.assertEqual(row['desktopState'],'unknown_desktop_state')
                self.assertEqual(self.read()['queue_count'],0)
    def test_empty_or_mismatched_history_not_dispatched(self):
        for turns,items in (([],self.data['items']),(self.data['turns'],[]),(self.data['turns'],[{'turnId':'wrong','item':{'id':'some'}}])):
            self.data['turns']=turns;self.data['items']=items;self.write()
            with self.client() as c:
                c.session(SID)
                self.assertEqual(c.call('session/list',{'cwd':str(self.project)})['sessions'][0]['status'],'unknown_desktop_state')
                with self.assertRaises(AgentError):c.prompt(SID,'must not dispatch')
            self.assertEqual(self.read()['queue_count'],0)
    def test_cannot_create_new_session(self):
        with self.client() as c:
            with self.assertRaises(AgentError):c.session()
        self.assertEqual(self.read()['queue_count'],0)
    def test_wrong_project_rejected(self):
        self.data['cwd']=str(self.root);self.write()
        with self.client() as c:
            with self.assertRaises(AgentError):c.session(SID)
        self.assertEqual(self.read()['queue_count'],0)
    def test_pending_and_ambiguous_never_retry(self):
        for mode in ('pending','ambiguous','ambiguous_before'):
            with self.subTest(mode=mode):
                self.data['mode']=mode;self.write()
                with self.client() as c:
                    c.session(SID)
                    with self.assertRaises(AgentError):c.prompt(SID,'request fixture')
                    with self.assertRaises(AgentError):c.prompt(SID,'duplicate prohibited')
                self.assertEqual(self.read()['queue_count'],1)
    def test_active_history_no_queue(self):
        self.data['turns'][0]['status']='inProgress';self.write()
        with self.client() as c:
            c.session(SID)
            with self.assertRaises(AgentError):c.prompt(SID,'request fixture')
        self.assertEqual(self.read()['queue_count'],0)
    def test_provisional_interruption_then_real_completion_single_dispatch(self):
        self.data['mode']='provisional_then_complete';self.write()
        req='a'*32
        with self.client() as c:
            self.assertTrue(c.cap['_meta']['asNativeReceipt'])
            c.session(SID);r=c.prompt(SID,'request fixture',request_id=req)
            self.assertEqual(r['stopReason'],'end_turn');self.assertEqual(r['text'],'fixture response')
        d=self.read();self.assertEqual(d['queue_count'],1);self.assertTrue(any(item['item'].get('content',[{}])[0].get('text','').startswith('[agent-supervisor dispatch='+req+']') for item in d['items']))
        with self.client() as c:
            r=c.call('session/asReceipt',{'cwd':str(self.project),'sessionId':SID,'requestId':req})
            self.assertEqual(r['status'],'complete');self.assertEqual(r['text'],'fixture response')
        self.assertEqual(self.read()['queue_count'],1)
    def test_unproven_interrupted_waits_and_later_readback_recovers_without_resend(self):
        self.data['mode']='provisional';self.write();req='b'*32
        with self.client() as c:
            c.session(SID)
            with self.assertRaises(AgentError):c.prompt(SID,'request fixture',request_id=req)
        with self.client() as c:
            r=c.call('session/asReceipt',{'cwd':str(self.project),'sessionId':SID,'requestId':req});self.assertEqual(r['status'],'unknown')
        self.data=self.read();self.data['turns'][0].update(status='interrupted',completedAt=105,durationMs=5000);self.write()
        with self.client() as c:
            r=c.call('session/asReceipt',{'cwd':str(self.project),'sessionId':SID,'requestId':req});self.assertEqual(r['status'],'complete');self.assertEqual(r['stopReason'],'interrupted')
        self.assertEqual(self.read()['queue_count'],1)
    def test_proven_failure_reports_exact_terminal_result(self):
        self.data['turn_status']='failed';self.write()
        with self.client() as c:
            c.session(SID);r=c.prompt(SID,'request fixture',request_id='c'*32);self.assertEqual(r['stopReason'],'failed')
        self.assertEqual(self.read()['queue_count'],1)
    def test_active_controller_identity_binding_is_not_dispatch_readiness(self):
        from agent_supervisor.acp import verify_controller
        self.data['turns'][0].update(status='interrupted',completedAt=None,durationMs=None);self.write()
        cfg={'type':'acp','command':[sys.executable,'-B',str(BRIDGE),'--codex-argv-json',json.dumps([sys.executable,'-B',str(FIXTURE),str(self.state)]),'--native-thread',SID],'timeout':8}
        row=verify_controller(cfg,self.project,SID)
        self.assertEqual(row['status'],'unknown_desktop_state');self.assertEqual(row['providerStatus'],'notLoaded')
        with self.client() as c:
            c.session(SID)
            with self.assertRaises(AgentError):c.prompt(SID,'must not dispatch while status unknown')
        self.assertEqual(self.read()['queue_count'],0)
if __name__=='__main__':unittest.main()
