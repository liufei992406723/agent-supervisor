import json,tempfile,unittest
from pathlib import Path
from agent_supervisor.workflow import load_workflow
from agent_supervisor.state import Store
from agent_supervisor.handoff import worker_prompt,controller_prompt
from agent_supervisor.supervisor import make_prompt,make_completion_prompt
ROOT=Path(__file__).resolve().parents[1]
class GlobalRules(unittest.TestCase):
    def test_arbitrary_workflow_inherits_runtime_only(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);project=root/'project';project.mkdir()
            (root/'workflow.json').write_text(json.dumps({'id':'research','name':'Research','version':'1','interface_version':1,'stages':[{'id':'research','description':'Verify sources'}],'dashboard':{'kind':'none'}}),encoding='utf-8')
            (root/'WORKFLOW.md').write_text('Custom research',encoding='utf-8')
            w=load_workflow(root)
            for name in ('information.md','execution.md','task-routing.md'):
                self.assertIn((ROOT/'rules'/name).read_text(encoding='utf-8').strip(),w['common_rules'])
            for text in ('workflow-authoring.md','专有业务接口','开发工时'):
                self.assertNotIn(text,w['common_rules'])
            self.assertNotIn('Custom research',w['common_rules'])
            store=Store(root/'state'/'state.sqlite3')
            i=store.add(project,'w','s','research',w,handoff_version=2,controller_session='main',controller_project=root)
            t=store.get(i)
            for prompt in (make_prompt(t,[]),make_completion_prompt(t,[],{'evidence':{}})):
                self.assertIn(w['common_rules'],prompt)
            for prompt in (worker_prompt(store,t,'','',[]),controller_prompt(store,t,'a'*32,'decision_raw','full',{},0),controller_prompt(store,t,'b'*32,'completion_review_raw','full',{},0)):
                self.assertIn('common_rules',prompt)
            data=json.loads((root/'state'/'task-context'/i/'task.json').read_text(encoding='utf-8'))
            self.assertEqual(w['common_rules'],data['common_rules'])
if __name__=='__main__':unittest.main()
