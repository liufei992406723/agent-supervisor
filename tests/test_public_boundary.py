import json, tempfile, unittest, subprocess, sys
from pathlib import Path
from agent_supervisor.workflow_interface import validate_manifest, board_url
from agent_supervisor.workflow import load_workflow
from agent_supervisor import test_policy, setup
ROOT=Path(__file__).resolve().parents[1]
class PublicBoundary(unittest.TestCase):
 def test_only_neutral_board_kinds(self):
  w={"id":"development","interface_version":1,"dashboard":{"kind":"dot-development"}}
  with self.assertRaises(ValueError): validate_manifest(w)
  self.assertIsNone(board_url({"board_file":"board.html"},"abc"))
 def test_policy_is_manifest_owned(self):
  w={"id":"custom","execution_policy":"no-external-communication","interface_version":1,"dashboard":{"kind":"none"}}
  validate_manifest(w)
  selected=test_policy.select_mode(w,False)
  self.assertFalse(test_policy.allowed(selected,{"w":{},"s":{}},("w","s")))
  self.assertTrue(test_policy.allowed(selected,{"w":{"test_isolated":True},"s":{"test_isolated":True}},("w","s")))
  self.assertTrue(test_policy.allowed(test_policy.select_mode(w,True),{"w":{},"s":{}},("w","s")))
 def test_policy_unknown_rejected(self):
  with self.assertRaises(ValueError):validate_manifest({"id":"custom","interface_version":1,"dashboard":{"kind":"none"},"execution_policy":"unknown"})
 def test_no_business_files(self):
  self.assertFalse((ROOT/"vendor").exists())
  self.assertFalse((ROOT/"agent_supervisor/workflow_board.py").exists())
  self.assertEqual([x.name for x in (ROOT/"workflows").iterdir() if (x/"workflow.json").exists()],["example"])

 def test_core_runs_when_workflows_directory_is_absent(self):
  import shutil, os
  with tempfile.TemporaryDirectory() as d:
   base=Path(d); checkout=base/"checkout"; checkout.mkdir(); state=base/"external-state"
   shutil.copytree(ROOT/"agent_supervisor",checkout/"agent_supervisor",ignore=shutil.ignore_patterns("__pycache__"))
   shutil.copytree(ROOT/"rules",checkout/"rules")
   env=dict(os.environ,PYTHONUTF8="1");env.pop("AGENT_SUPERVISOR_OPEN_STATE",None)
   def cli(*args):
    result=subprocess.run([sys.executable,"-B","-m","agent_supervisor","--state",str(state),*args],cwd=checkout,env=env,capture_output=True,text=True,encoding="utf-8",timeout=15)
    self.assertEqual(result.returncode,0,result.stderr)
    return json.loads(result.stdout)
   cli("init");self.assertEqual(cli("workflows"),[]);self.assertEqual(cli("list"),[])
   self.assertTrue((state/"state.sqlite3").is_file())
   self.assertFalse((checkout/"workflows").exists())

 def test_family_link_and_no_communication_boundary(self):
  from agent_supervisor.state import Store
  with tempfile.TemporaryDirectory() as d:
   base=Path(d); project=base/"project"; project.mkdir(); store=Store(base/"state"/"state.sqlite3")
   w=load_workflow(ROOT/"workflows"/"example"); restricted=test_policy.select_mode(dict(w,execution_policy="no-external-communication"),False)
   original=store.add(project,"w","s","first",restricted,external_ref="EXAMPLE-1"); store.change(original,status="complete")
   with self.assertRaises(ValueError):store.add(project,"w","s","follow",w,parent_id=original,task_kind="followup")
   child=store.add(project,"w","s","follow",restricted,parent_id=original,task_kind="followup")
   self.assertEqual(store.get(child)["family_id"],original);self.assertEqual(store.get(original)["status"],"complete")
   store.change(child,status="complete")
   new=store.add(project,"w","s","new independent run",w,external_ref="EXAMPLE-1")
   self.assertEqual(store.get(new)["family_id"],new);self.assertIsNone(store.get(new)["parent_id"])
