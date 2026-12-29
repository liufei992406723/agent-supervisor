import json,os,subprocess,sys,tempfile,time,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class ProcessTests(unittest.TestCase):
    def test_management_start_status_watch_stop_restart(self):
        with tempfile.TemporaryDirectory() as d:
            state=Path(d)/'state'; env=dict(os.environ,PYTHONUTF8='1')
            cmd=[sys.executable,'-B','-m','agent_supervisor','--state',str(state)]
            def cli(*args):
                p=subprocess.run([*cmd,*args],cwd=ROOT,env=env,capture_output=True,encoding='utf-8',timeout=25)
                self.assertEqual(p.returncode,0,p.stderr)
                return json.loads(p.stdout)
            self.assertEqual(cli('status')['process']['state'],'stopped')
            try:
                started=cli('start','--interval','0.25');self.assertEqual(started['process']['state'],'running')
                instance=started['process']['instance']
                self.assertEqual(cli('start')['process']['instance'],instance)
                self.assertEqual(cli('status')['process']['instance'],instance)
                watcher=subprocess.Popen([*cmd,'watch','--process-only','--timeout','15'],cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8')
                try:
                    stopped=cli('stop','--wait','10')
                    self.assertEqual(stopped['process']['state'],'stopped')
                    watchout,err=watcher.communicate(timeout=15)
                    self.assertEqual(watcher.returncode,0,err)
                    self.assertEqual(json.loads(watchout)['process']['state'],'stopped')
                finally:
                    if watcher.poll() is None:watcher.terminate();watcher.wait()
                events=cli('notifications');self.assertTrue(any(e['kind']=='daemon_stopped' for e in events))
                new=cli('restart','--wait','10');self.assertNotEqual(new['process']['instance'],instance)
                self.assertEqual(new['process']['state'],'running')
            finally:
                cli('stop','--wait','10')
    def test_watch_detects_unexpected_exit_without_killing_any_other_pid(self):
        with tempfile.TemporaryDirectory() as d:
            state=Path(d)/'state';env=dict(os.environ,PYTHONUTF8='1')
            cmd=[sys.executable,'-B','-m','agent_supervisor','--state',str(state)]
            def cli(*args):
                p=subprocess.run([*cmd,*args],cwd=ROOT,env=env,capture_output=True,encoding='utf-8',timeout=20)
                self.assertEqual(p.returncode,0,p.stderr);return json.loads(p.stdout)
            daemon=subprocess.Popen([*cmd,'run','--interval','0.25'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    s=cli('status')
                    if s['process']['state']=='running':break
                    time.sleep(.1)
                else:self.fail('daemon not running')
                watcher=subprocess.Popen([*cmd,'watch','--process-only','--timeout','10'],cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8')
                daemon.terminate();daemon.wait(timeout=5)
                out,err=watcher.communicate(timeout=15)
                self.assertEqual(watcher.returncode,0,err)
                self.assertEqual(json.loads(out)['process']['state'],'unexpected_exit')
                self.assertTrue(any(e['kind']=='daemon_unexpected_exit' for e in cli('notifications')))
            finally:
                if daemon.poll() is None:daemon.terminate();daemon.wait()
if __name__=='__main__':unittest.main()