import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from agent_supervisor.state import Store
from test_native_adapter_capability import FIXTURE, ROOT

class AgentChoiceTests(unittest.TestCase):
    def test_native_same_profile_default_and_cross_profile_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d); project=base/'project'; project.mkdir(); control=base/'control'; control.mkdir()
            state=base/'state'; store=Store(state/'state.sqlite3')
            fixture=base/'native.py'; fixture.write_text(FIXTURE,encoding='utf8')
            native={'type':'acp','command':[sys.executable,'-B',str(fixture)]}
            (state/'agents.json').write_text(json.dumps({'alpha':native,'beta':native}),encoding='utf8')
            args=['add','--register-task','--project',str(project),'--workflow','example','--supervisor','alpha','--goal','test profile selection','--controller-session','visible-exact','--controller-project',str(control) ]
            def run(*extra):
                return subprocess.run([sys.executable,'-B','-m','agent_supervisor','--state',str(state),*args,*extra],cwd=ROOT,env=dict(os.environ,PYTHONUTF8='1'),capture_output=True,encoding='utf8',timeout=20)
            r=run('--worker','beta'); self.assertNotEqual(r.returncode,0); self.assertIn('--confirm-mixed-agent',r.stderr); self.assertEqual(store.list(),[])
            r=run('--confirm-mixed-agent'); self.assertNotEqual(r.returncode,0); self.assertEqual(store.list(),[])
            r=run();self.assertEqual(r.returncode,0,r.stderr);t=store.get(json.loads(r.stdout)['id']);self.assertEqual(t['worker'],'alpha');self.assertEqual(t['supervisor'],'alpha');self.assertEqual(t['workflow']['worker_surface'],'native-create')
            store.change(t['id'],status='cancelled')
            unavailable=dict(native,env={'NATIVE_MODE':'background'})
            (state/'agents.json').write_text(json.dumps({'alpha':unavailable,'beta':native}),encoding='utf8')
            r=run();self.assertNotEqual(r.returncode,0);self.assertEqual(len(store.list()),1)
            (state/'agents.json').write_text(json.dumps({'alpha':native,'beta':native}),encoding='utf8')
            r=run('--worker','beta','--confirm-mixed-agent');self.assertEqual(r.returncode,0,r.stderr);t=store.get(json.loads(r.stdout)['id']);self.assertEqual(t['worker'],'beta');self.assertEqual(t['supervisor'],'alpha')

if __name__=='__main__':unittest.main()
