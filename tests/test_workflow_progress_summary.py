import json,tempfile,time,unittest
from pathlib import Path
from agent_supervisor.state import Store
from agent_supervisor.workflow import load_workflow
from agent_supervisor import workflow_interface,workflow_adapters
ROOT=Path(__file__).resolve().parents[1]
class ProgressSummary(unittest.TestCase):
 def test_generic_progress_is_optional_and_validated(self):
  counts={'done':2,'doing':1,'todo':3,'blocked':0}
  self.assertEqual(workflow_interface.validate_progress(counts),dict(counts,cancelled=0))
  with self.assertRaises(ValueError):workflow_interface.validate_progress(dict(counts,done=True))
  with self.assertRaises(ValueError):workflow_interface.validate_progress(dict(counts,unknown=3))
  with tempfile.TemporaryDirectory() as d:
   p=Path(d);project=p/'project';project.mkdir();s=Store(p/'state'/'state.sqlite3')
   id=s.add(project,'w','j','general task',load_workflow(ROOT/'workflows'/'example'))
   self.assertIsNone(workflow_adapters.progress_report(s,s.get(id)))
   s.event(id,'workflow_progress',json.dumps(counts))
   report=workflow_adapters.progress_report(s,s.get(id))
   self.assertEqual(report['counts']['done'],2)
   self.assertEqual(s.get(id)['status'],'queued')
if __name__=='__main__':unittest.main()
