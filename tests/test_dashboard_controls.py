import json, os, re, socket, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from urllib import request, parse, error
from agent_supervisor.state import Store
from agent_supervisor.workflow import load_workflow

ROOT=Path(__file__).resolve().parents[1]

class DashboardControls(unittest.TestCase):
    def test_short_task_title(self):
        from agent_supervisor.dashboard import task_title
        goal="按示例任务 1000000000000001 【示例】检查示例功能-前端 完成开发与验收。"+ "很长的任务指令"*100
        self.assertEqual(task_title(goal),"【示例】检查示例功能-前端")
        self.assertEqual(task_title("second goal"),"second goal")
        self.assertLessEqual(len(task_title("X"*200)),72)

    def test_optional_workflow_title(self):
        from agent_supervisor.dashboard import task_title
        self.assertEqual(task_title("long original goal",{"task_title":"Short title"}),"Short title")
        self.assertEqual(task_title("original goal",{"task_title":123}),"original goal")

    def test_acp_pipe_launch_hides_console_on_windows_only(self):
        from agent_supervisor import acp
        from unittest.mock import patch
        cwd=Path.cwd()
        with patch.object(acp.os,'name','nt'),patch.object(acp.shutil,'which',return_value='adapter.exe'),patch.object(acp.subprocess,'Popen') as pop:
            acp.launch(['adapter.exe'],cwd)
            self.assertEqual(pop.call_args.kwargs['creationflags'],acp.subprocess.CREATE_NO_WINDOW)
        with patch.object(acp.os,'name','posix'),patch.object(acp.shutil,'which',return_value='adapter'),patch.object(acp.subprocess,'Popen') as pop:
            acp.launch(['adapter'],cwd)
            self.assertNotIn('creationflags',pop.call_args.kwargs)

    def test_dashboard_process_and_task_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            state=base/'state'
            a=base/'a'; a.mkdir()
            b=base/'b'; b.mkdir()
            store=Store(state/'state.sqlite3')
            one=store.add(a,'fixture','fixture','<first goal>',load_workflow(ROOT/'workflows'/'example'))
            two=store.add(b,'fixture','fixture','second goal',load_workflow(ROOT/'workflows'/'example'))
            store.change(one,status='waiting',reason='wait for user',evidence={'work':'file created'})
            store.change(two,status='waiting',reason='other wait')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            cmd=[sys.executable,'-B','-m','agent_supervisor','--state',str(state)]
            env=dict(os.environ,PYTHONUTF8='1')
            def cli(*args):
                result=subprocess.run([*cmd,*args],cwd=ROOT,env=env,capture_output=True,encoding='utf-8',timeout=25)
                self.assertEqual(result.returncode,0,result.stderr)
                return json.loads(result.stdout)
            def get():
                with request.urlopen(url+'/',timeout=3) as res: return res.read().decode()
            def post(action,token,task='',origin=url,status=None):
                data=parse.urlencode({'action':action,'token':token,'task':task}).encode()
                req=request.Request(url+'/control',data=data,headers={'Origin':origin})
                if status:
                    with self.assertRaises(error.HTTPError) as caught: request.urlopen(req,timeout=30)
                    self.assertEqual(caught.exception.code,status)
                    return
                with request.urlopen(req,timeout=30) as res: return res.read().decode()
            web=subprocess.Popen([*cmd,'dashboard','--port',str(port)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                deadline=time.monotonic()+8
                while True:
                    try: page=get(); break
                    except OSError:
                        if time.monotonic()>deadline: self.fail('dashboard unavailable')
                        time.sleep(.1)
                self.assertIn('进程状态',page)
                self.assertIn('stopped',page)
                self.assertIn('状态原因',page)
                self.assertIn('阶段记录',page)
                self.assertIn('1/2',page)
                self.assertIn('0/2',page)
                self.assertIn('file created',page)
                self.assertIn('任务耗时',page)
                for task in (one,two):
                    self.assertIn(f'<details class="task-detail" id="task-{task}">',page)
                    self.assertIn(f'id="task-{task}-technical"',page)
                    self.assertIn(f'id="task-{task}-stages"',page)
                self.assertIn("sessionStorage",page)
                self.assertNotIn('<meta http-equiv="refresh"',page)
                self.assertIn('id="dashboard-content"',page)
                self.assertIn("const savedDetails = captureDetails()",page)
                self.assertIn('class="task-title"',page)
                self.assertIn('class="status-pill',page)
                self.assertIn('class="original-goal"',page)
                self.assertIn('button:disabled',page)
                self.assertNotIn('button:disabled{opacity:.5',page)
                self.assertIn("addEventListener('toggle'",page)
                self.assertIn('&lt;first goal&gt;',page)
                token=re.search(r'name="token" value="([^"]+)"',page).group(1)
                post('restart','bad',status=403)
                post('restart','非ASCII令牌',status=403)
                post('restart',token,origin='https://untrusted.example',status=403)
                self.assertEqual(cli('status')['process']['state'],'stopped')
                post('pause',token,one)
                self.assertEqual(store.get(one)['status'],'paused')
                self.assertEqual(store.get(two)['status'],'waiting')
                post('resume',token,one)
                self.assertEqual(store.get(one)['status'],'waiting')
                page=post('restart',token)
                started=cli('status')['process']
                self.assertEqual(started['state'],'running')
                self.assertIn(str(started['pid']),page)
                self.assertIn(started['instance'],page)
                self.assertIn('心跳',page)
                restarted=post('restart',token)
                current=cli('status')['process']
                self.assertEqual(current['state'],'running')
                self.assertNotEqual(current['instance'],started['instance'])
                self.assertIn(current['instance'],restarted)
                post('stop',token)
                self.assertEqual(cli('status')['process']['state'],'stopped')
                self.assertEqual(store.get(one)['status'],'waiting')
                self.assertEqual(store.get(two)['status'],'waiting')
                self.assertEqual(store.get(one)['evidence'],{'work':'file created'})
                self.assertIn('stopped',get())
            finally:
                try:cli('stop','--wait','10')
                finally:web.terminate();web.wait(timeout=5)

    def test_restart_does_not_start_another_process_while_old_lock_is_held(self):
        from agent_supervisor import process_control as pc
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'state.sqlite3')
            with pc.daemon_lock(store.path.parent):
                result=pc.restart(store,ROOT,wait=.1)
                self.assertTrue(result['process']['lock_held'])
                self.assertIn('尚未重启',result['note'])
                self.assertIsNone(store.daemon_info())

if __name__=='__main__': unittest.main()