import json,tempfile,unittest
from pathlib import Path
from agent_supervisor.supervisor import parse
from agent_supervisor.workflow import load_workflow,check_decision
ROOT=Path(__file__).resolve().parents[1]
class FormatTests(unittest.TestCase):
    def test_presentation_overflow_not_a_business_failure(self):
        w=load_workflow(ROOT/'workflows/example')
        d={'action':'complete','reason':'full actual reason','prompt':'','evidence':{i['id']:'independent evidence '+i['id'] for i in w['stages']},'status_report':{'summary':'s'*121,'handled':'h'*245,'next_step':''}}
        raw=json.dumps(d)
        with self.assertRaises(ValueError):check_decision(d,w)
        result=parse(raw,w)
        self.assertEqual(result['action'],'complete')
        self.assertEqual(result['reason'],d['reason'])
        self.assertEqual(result['evidence'],d['evidence'])
        self.assertEqual(len(result['status_report']['summary']),120)
        self.assertEqual(len(result['status_report']['handled']),240)
        self.assertTrue(result['status_report']['handled'].endswith('…'))
        self.assertEqual(json.loads(raw),d)
    def test_malformed_report_returns_specific_error_not_nested_invalid_action(self):
        w=load_workflow(ROOT/'workflows/example')
        d={'action':'blocked','reason':'fact','evidence':{},'status_report':{'summary':'ok','handled':42,'next_step':''}}
        with self.assertRaisesRegex(ValueError,'status_report.handled'):parse(json.dumps(d),w)
        with self.assertRaises(ValueError):parse(json.dumps(dict(d,action='nonsense')),w)
        with self.assertRaises(ValueError):parse(json.dumps(dict(d,action='complete',status_report={'summary':'s'*130,'handled':'h'*245,'next_step':''})),w)
if __name__=='__main__':unittest.main()
