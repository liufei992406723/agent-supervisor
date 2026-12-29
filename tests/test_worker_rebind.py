import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from agent_supervisor.state import Store
from agent_supervisor.workflow import load_workflow
from agent_supervisor.runtime import Runtime
ROOT=Path(__file__).resolve().parents[1]

class WorkerRebindTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        base=Path(self.tmp.name)
        self.p=base/'one';self.p.mkdir()
        self.q=base/'two';self.q.mkdir()
        self.store=Store(base/'state'/'state.sqlite3')
        self.wf=load_workflow(ROOT/'workflows'/'example')
        self.id=self.store.add(self.p,'w','s','original task',self.wf)
        self.store.change(self.id,session='background',status='review',attempts=1,judgments=1,last_output='saved result',evidence={'step':'verified'},prompt='next')
    def tearDown(self):self.tmp.cleanup()
    def bind(self,session='visible'):
        old=self.store.get(self.id)
        return self.store.bind_worker(self.id,session,expected_worker=old['worker'],expected_session=old['session'])
    def test_paused_rebind_preserves_identity_and_history_then_rejudges(self):
        self.store.control(self.id,'pause')
        before=self.store.get(self.id)
        outcome=self.bind()
        after=self.store.get(self.id)
        self.assertEqual(outcome['session'],'visible')
        self.assertEqual(after['status'],'paused')
        self.assertEqual(after['previous'],'review')
        self.assertEqual(after['workflow']['worker_surface'],'native-existing')
        for k in ('id','project','goal','family_id','attempts','judgments','last_output','evidence','prompt','created'):
            self.assertEqual(before[k],after[k],k)
        self.assertEqual(before['workflow']['digest'],after['workflow']['digest'])
        self.assertEqual(len(self.store.list()),1)
        events=self.store.events(self.id)
        self.assertTrue(any(x['kind']=='worker_rebind' and json.loads(x['body'])['previous_session']=='background' for x in events))
        self.assertTrue(self.store.user_updates(self.id))
        self.store.control(self.id,'resume')
        self.assertEqual(self.store.get(self.id)['status'],'review')
    def test_requires_paused_saved_result_not_uncertain_or_terminal(self):
        for state in ('running','judging','review','complete','cancelled'):
            self.store.change(self.id,status=state)
            with self.assertRaises(ValueError):self.bind()
        for previous in ('uncertain','complete','cancelled','running','judging'):
            self.store.change(self.id,status='paused',previous=previous)
            with self.assertRaises(ValueError):self.bind()
        self.assertEqual(self.store.get(self.id)['session'],'background')
    def test_reuse_and_stale_binding_rejected(self):
        other=self.store.add(self.q,'w','s','other',self.wf,worker_session='taken',visibility='native-existing')
        self.store.control(self.id,'pause')
        with self.assertRaises(ValueError):self.bind('taken')
        with self.assertRaises(ValueError):self.store.bind_worker(self.id,'visible',expected_worker='w',expected_session='stale')
        self.bind()
        self.store.change(other,status='cancelled')
        with self.assertRaises(ValueError):self.store.add(self.q,'w','s','old session cannot be reused',self.wf,worker_session='background',visibility='native-existing')
    def test_old_queued_runtime_snapshot_cannot_dispatch_after_rebind(self):
        self.store.change(self.id,status='queued')
        stale=self.store.get(self.id)
        self.store.control(self.id,'pause')
        self.bind()
        self.store.control(self.id,'resume')
        self.store.change(self.id,status='queued')
        with patch('agent_supervisor.runtime.client',side_effect=AssertionError('stale worker should not dispatch')) as cl:
            Runtime(self.store,{}).run_worker(stale)
        self.assertEqual(self.store.get(self.id)['status'],'queued')
        self.assertEqual(self.store.get(self.id)['session'],'visible')
        cl.assert_not_called()

    def test_cli_native_discovery_only_and_explicit_confirmation(self):
        import os,sys,subprocess
        base=self.store.path.parent
        script=base/'native_fixture.py'
        script.write_text("""import json,sys,os
for line in sys.stdin:
 m=json.loads(line);method=m.get('method')
 if method=='initialize':result={'protocolVersion':1,'agentCapabilities':{'sessionCapabilities':{'resume':{},'list':{}}}}
 elif method=='session/list':result={'sessions':[{'sessionId':'visible','cwd':os.getcwd(),'status':'idle'}]}
 else:raise RuntimeError('unexpected write or model call '+str(method))
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)
""",encoding='utf8')
        (base/'agents.json').write_text(json.dumps({'w':{'type':'acp','command':[sys.executable,str(script)]},'s':{'type':'acp','command':[sys.executable,str(script)]}}),encoding='utf8')
        self.store.control(self.id,'pause')
        cmd=[sys.executable,'-B','-m','agent_supervisor','--state',str(base),'bind-worker',self.id,'--worker-session']
        def run(sid,*args):
            return subprocess.run(cmd+[sid,*args],cwd=ROOT,env=dict(os.environ,PYTHONUTF8='1'),capture_output=True,encoding='utf8',timeout=25)
        self.assertNotEqual(run('visible').returncode,0)
        self.assertNotEqual(run('missing','--confirm').returncode,0)
        self.assertEqual(self.store.get(self.id)['session'],'background')
        r=run('visible','--confirm')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout)['session'],'visible')
        self.assertEqual(self.store.get(self.id)['status'],'paused')

if __name__=='__main__':unittest.main()
