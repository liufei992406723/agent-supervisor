import json,subprocess,sys,tempfile,unittest,threading,urllib.request,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
FIXTURE=[sys.executable,str(ROOT/'tests'/'fixture_agent.py')]
class CliTests(unittest.TestCase):
    def test_cli_persisted_acp_two_rounds(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d); project=base/'project';project.mkdir();state=base/'state'
            def cli(*args):
                p=subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(state),*args],cwd=ROOT,capture_output=True,encoding='utf-8',env=dict(__import__('os').environ,PYTHONUTF8='1'))
                self.assertEqual(p.returncode,0,p.stderr);return p.stdout
            cli('init');cli('configure','fake','--type','acp','--argv',json.dumps(FIXTURE))
            self.assertEqual(json.loads(cli('probe','fake'))['protocol'],'ACP v1')
            self.assertEqual(json.loads(cli('list')),[])
            self.assertEqual(json.loads(cli('status'))['tasks'],[])
            rejected=subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(state),'add','--project',str(project),'--workflow','example','--worker','fake','--supervisor','fake','--goal','question only'],cwd=ROOT,capture_output=True,encoding='utf-8',env=dict(__import__('os').environ,PYTHONUTF8='1'))
            self.assertNotEqual(rejected.returncode,0)
            self.assertEqual(json.loads(cli('list')),[])
            i=json.loads(cli('add','--register-task','--background-supervisor','--project',str(project),'--workflow','example','--worker','fake','--supervisor','fake','--goal','isolated example'))['id']
            for _ in range(4):cli('once')
            t=json.loads(cli('show',i));self.assertEqual(t['status'],'complete');self.assertEqual(t['attempts'],2)
            self.assertEqual(json.loads(cli('list'))[0]['id'],i)
            self.assertTrue(any(x['kind']=='decision' for x in json.loads(cli('events',i))))
    def test_custom_command_adapter(self):
        from agent_supervisor.acp import client
        with tempfile.TemporaryDirectory() as d:
            bridge=Path(d)/'bridge.py'
            bridge.write_text("import sys,json\nsys.stdin.reconfigure(encoding='utf-8')\nsys.stdout.reconfigure(encoding='utf-8')\nr=json.loads(sys.stdin.readline());print(json.dumps({'stopReason':'end_turn','text':r['sessionId']+':'+r['prompt']}))",encoding='utf-8')
            with client({'type':'command','command':[sys.executable,str(bridge)]},Path(d)) as c:
                sid=c.session();self.assertEqual(c.session(sid),sid)
                self.assertEqual(c.prompt(sid,'test')['text'],sid+':test')
    def test_control_and_same_project_guard(self):
        from agent_supervisor.state import Store
        from agent_supervisor.workflow import load_workflow
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);w=load_workflow(ROOT/'workflows/example');s=Store(p/'state.sqlite3')
            i=s.add(str(p),'a','b','test',w)
            with self.assertRaises(ValueError):s.add(str(p),'a','b','other',w)
            s.control(i,'pause');self.assertEqual(s.get(i)['status'],'paused')
            s.control(i,'resume');self.assertEqual(s.get(i)['status'],'queued')
            s.claim(i,'queued','running');s.control(i,'pause');s.finish(i,'running',status='review')
            self.assertEqual(s.get(i)['status'],'paused')
            s.control(i,'resume');self.assertEqual(s.get(i)['status'],'review')
            s.control(i,'cancel');self.assertEqual(s.get(i)['status'],'cancelled')
    def test_new_user_event_invalidates_inflight_judgment(self):
        from agent_supervisor.state import Store
        from agent_supervisor.workflow import load_workflow
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);w=load_workflow(ROOT/'workflows/example');s=Store(p/'state.sqlite3')
            i=s.add(str(p),'a','b','test',w);s.change(i,status='judging')
            last=s.events(i)[-1]['seq'];s.notify(i,'new requirement')
            s.finish(i,'judging',expected_user_seq=last,status='complete',evidence={'work':'old','review':'old'})
            self.assertEqual(s.get(i)['status'],'review')
            self.assertEqual(s.get(i)['evidence'],{})
if __name__=='__main__':unittest.main()
