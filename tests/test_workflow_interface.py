import json, tempfile, unittest
from pathlib import Path
from agent_supervisor.workflow import load_workflow, check_decision
from agent_supervisor.state import Store
from agent_supervisor.dashboard import render
from agent_supervisor.workflow_interface import board_url, status_report, validate_manifest

ROOT=Path(__file__).resolve().parents[1]
REPORT={"summary":"Needs input","handled":"Checked the source","next_step":"Wait for user"}
def workflow(board=None):
    return {"id":"research","name":"Research","version":"1","interface_version":1,
            "dashboard":board or {"kind":"none"},"stages":[{"id":"research","description":"Investigate"}],"rules":"Research only"}

class WorkflowInterface(unittest.TestCase):
    def test_board_contract_and_legacy(self):
        self.assertIsNone(board_url(workflow(),"abcd"))
        self.assertEqual(board_url(workflow({"kind":"local-url","url":"http://127.0.0.1:18880/tasks/{task_id}"}),"abcd"),"http://127.0.0.1:18880/tasks/abcd")
        self.assertIsNone(board_url({"board_file":"board.html"},"abcd"))
        self.assertIsNone(board_url({},"abcd"))
        for bad in ({"kind":"local-url","url":"https://example.com/{task_id}"},{"kind":"local-url","url":"javascript:alert(1)"},{"kind":"local-url","url":"http://127.0.0.1:18880/{other}"},{"kind":"unknown"}):
            with self.assertRaises(ValueError):validate_manifest(workflow(bad))
        with self.assertRaises(ValueError):validate_manifest(dict(workflow(),interface_version=2))

    def test_report_validation_and_stale_result(self):
        w=workflow()
        d={"action":"blocked","reason":"Waiting for user","evidence":{},"status_report":REPORT}
        self.assertEqual(check_decision(d,w)["status_report"],REPORT)
        for invalid in (None,{},dict(REPORT,summary="x"*121),dict(REPORT,handled=123)):
            with self.assertRaises(ValueError):check_decision(dict(d,status_report=invalid),w)
        t={"status":"blocked","reason":d["reason"]}
        self.assertEqual(status_report(t,d)["handled"],REPORT["handled"])
        self.assertNotEqual(status_report(dict(t,status="running"),d)["summary"],REPORT["summary"])
        self.assertEqual(status_report(t,None)["reason"],d["reason"])

    def test_generic_board_hierarchy_and_no_workflow_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);project=base/"project";project.mkdir()
            store=Store(base/"state.sqlite3")
            old=dict(workflow());old.pop("interface_version");old.pop("dashboard")
            with self.assertRaises(ValueError):store.add(project,"w","s","Unversioned new task",old)
            id=store.add(project,"w","s","Research customer feedback",workflow())
            d={"action":"blocked","reason":"Waiting for user","evidence":{},"status_report":REPORT}
            store.event(id,"decision",json.dumps(d))
            store.change(id,status="blocked",reason=d["reason"])
            page=render(store,"fixture")
            self.assertIn("Needs input",page)
            self.assertIn("Checked the source",page)
            self.assertIn("Wait for user",page)
            self.assertIn(f'id="task-{id}-instruction"',page)
            self.assertIn(f'id="task-{id}-technical"',page)
            self.assertNotIn(f'href="/workflow-board/{id}"',page)
            self.assertNotIn('class="original-goal" open',page)
            self.assertNotIn("进程状态详情（与其他任务共用）",page)
            other=base/"other";other.mkdir()
            other_id=store.add(other,"w","s","Research two",workflow({"kind":"local-url","url":"http://localhost:18880/task/{task_id}"}))
            self.assertIn(f'href="http://localhost:18880/task/{other_id}"',render(store,"fixture"))

    def test_new_review_workflow_from_contract_waits_then_completes_same_task(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from agent_supervisor.runtime import Runtime
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); project=base/"disposable_project";project.mkdir()
            wf=base/"review_profile";wf.mkdir()
            (wf/"WORKFLOW.md").write_text("Read synthetic_input.txt; wait if missing. Verify the text equals REVIEWED; never modify project files.",encoding="utf-8")
            (wf/"workflow.json").write_text(json.dumps({
                "id":"read-only-review","name":"Read-only review","version":"1.0","interface_version":1,
                "dashboard":{"kind":"none"},"documents":["WORKFLOW.md"],
                "stages":[{"id":"verify_source","description":"Read and verify input"}]
            }),encoding="utf-8")
            w=load_workflow(wf);store=Store(base/"isolated"/"state.sqlite3")
            id=store.add(project,"worker","judge","Verify synthetic review input",w)
            calls=[]
            class Fixture:
                def session(self,previous=None):return previous or "fixture-session"
                def prompt(self,sid,prompt,update=None):
                    if prompt.startswith("SUPERVISOR_DECISION"):
                        calls.append("judge")
                        if "fixture source verified" in store.get(id)["last_output"]:
                            answer={"action":"complete","reason":"Input verified","evidence":{"verify_source":"Read source; exact REVIEWED text"},"status_report":{"summary":"Review complete","handled":"Verified source","next_step":""}}
                        elif (project/"synthetic_input.txt").exists():
                            answer={"action":"continue","reason":"Input supplied","prompt":"Read and verify input","evidence":{},"status_report":{"summary":"Ready to review","handled":"Input received","next_step":"Verify source"}}
                        else:
                            answer={"action":"wait","reason":"Input absent","evidence":{},"status_report":{"summary":"Waiting for input","handled":"Checked for source","next_step":"Supply synthetic input"}}
                        return {"stopReason":"end_turn","text":json.dumps(answer)}
                    calls.append("worker")
                    self.assert_project=not (project/"synthetic_input.txt").exists() or (project/"synthetic_input.txt").read_text()=="REVIEWED"
                    return {"stopReason":"end_turn","text":"fixture source verified" if (project/"synthetic_input.txt").exists() and self.assert_project else "fixture source missing"}
            @contextmanager
            def fake(*args):yield Fixture()
            with patch("agent_supervisor.runtime.client",side_effect=fake):
                rt=Runtime(store,{"worker":{},"judge":{}})
                rt.tick();rt.tick()
                self.assertEqual(store.get(id)["status"],"waiting")
                page=render(store,"token")
                self.assertIn("Waiting for input",page)
                self.assertIn("Supply synthetic input",page)
                self.assertNotIn(f'href="/workflow-board/{id}"',page)
                before=list(calls);rt.tick();rt.tick()
                self.assertEqual(calls,before)
                (project/"synthetic_input.txt").write_text("REVIEWED",encoding="utf-8")
                store.notify(id,"Input supplied")
                rt.tick();rt.tick();rt.tick()
                task=store.get(id)
                self.assertEqual(task["id"],id);self.assertEqual(task["status"],"complete")
                self.assertEqual(task["attempts"],2)
                self.assertIn("Review complete",render(store,"token"))
                self.assertEqual([p.name for p in project.iterdir()],["synthetic_input.txt"])
                self.assertFalse((store.path.parent/"workflow-boards").exists())

if __name__=="__main__":unittest.main()
