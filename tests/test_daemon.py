import json,os,subprocess,sys,tempfile,time,unittest, socket, urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class DaemonTest(unittest.TestCase):
    def test_continuous_daemon_two_projects_and_dashboard(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);state=base/'state';a=base/'a';b=base/'b';a.mkdir();b.mkdir()
            cmd=[sys.executable,'-B','-m','agent_supervisor','--state',str(state)]
            env=dict(os.environ,PYTHONUTF8='1')
            def cli(*args):
                p=subprocess.run([*cmd,*args],cwd=ROOT,env=env,capture_output=True,encoding='utf-8')
                self.assertEqual(p.returncode,0,p.stderr);return p.stdout
            cli('init');cli('configure','test','--argv',json.dumps([sys.executable,str(ROOT/'tests/fixture_agent.py')]))
            for project in (a,b):cli('add','--register-task','--background-supervisor','--project',str(project),'--workflow','example','--worker','test','--supervisor','test','--goal','Create and review')
            daemon=subprocess.Popen([*cmd,'run','--interval','0.25','--parallel','2'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    ts=json.loads(cli('list'))
                    if all(x['status']=='complete' for x in ts):break
                    time.sleep(.25)
                self.assertTrue(all(x['status']=='complete' and x['attempts']==2 for x in ts),ts)
                rejected=subprocess.run([*cmd,'once'],cwd=ROOT,env=env,capture_output=True,encoding='utf-8')
                self.assertNotEqual(rejected.returncode,0)
                self.assertIn('already holds',rejected.stderr)
                self.assertEqual((a/'result.txt').read_text(),'done');self.assertEqual((b/'result.txt').read_text(),'done')
                with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
                web=subprocess.Popen([*cmd,'dashboard','--port',str(port)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                try:
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline:
                        try:
                            with urllib.request.urlopen(f'http://127.0.0.1:{port}/',timeout=1) as response:page=response.read().decode()
                            break
                        except OSError:time.sleep(.1)
                    else:self.fail('dashboard unavailable')
                    self.assertIn('任务监督器',page);self.assertIn('complete',page);self.assertIn(ts[0]['id'],page);self.assertIn(ts[1]['id'],page)
                finally:web.terminate();web.wait(timeout=5)
            finally:daemon.terminate();daemon.wait(timeout=5)
if __name__=='__main__':unittest.main()