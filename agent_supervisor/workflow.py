import json, hashlib
from pathlib import Path
from .workflow_interface import validate_manifest, validate_report
from .scheduled_wake import validate_wake

def load_workflow(path):
    root=Path(path).resolve()
    obj=json.loads((root/'workflow.json').read_text(encoding='utf-8-sig'))
    for k in ('id','name','version'):
        if not isinstance(obj.get(k),str) or not obj[k].strip():raise ValueError('workflow '+k+' required')
    stages=obj.get('stages')
    if not isinstance(stages,list) or not stages:raise ValueError('workflow needs stages')
    ids=[x['id'] for x in stages]
    if len(ids)!=len(set(ids)) or any(not isinstance(i,str) or not i for i in ids):raise ValueError('invalid stage ids')
    validate_manifest(obj)
    docs=[]
    for name in obj.get('documents',['WORKFLOW.md']):
        p=(root/name).resolve()
        if not p.is_relative_to(root) or not p.is_file():raise ValueError('invalid document '+name)
        docs.append('## '+name+'\n'+p.read_text(encoding='utf-8-sig'))
    for name in obj.get('shared_documents',[]):
        p=(root/name).resolve()
        if not p.is_relative_to(root.parent) or not p.is_file():raise ValueError('invalid shared workflow document '+name)
        docs.append('## shared: '+name+'\n'+p.read_text(encoding='utf-8-sig'))
    obj['rules']='\n\n'.join(docs)
    common=Path(__file__).resolve().parents[1]/'rules'
    obj['common_rules']='\n\n'.join('## '+name+'\n'+(common/name).read_text(encoding='utf-8-sig') for name in ('information.md','execution.md','task-routing.md'))

    ref=(root/obj.get('reference_source','references')).resolve()
    if 'reference_source' in obj and (not ref.is_relative_to(root.parent) or not ref.is_dir()):raise ValueError('invalid shared reference directory')
    if ref.is_dir():
        obj['reference_manifest']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(ref.glob('*.md')) if p.is_file()}
    obj['digest']=hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if ref.is_dir():obj['reference_dir']=str(ref)
    return obj

def check_decision(result, workflow):
    if not isinstance(result,dict):raise ValueError('decision must be an object')
    action=result.get('action')
    if action not in ('continue','wait','blocked','complete'):raise ValueError('invalid action')
    if not isinstance(result.get('reason'),str) or not result['reason'].strip():raise ValueError('reason required')
    evidence=result.get('evidence',{})
    known={x['id'] for x in workflow['stages']}
    if not isinstance(evidence,dict) or not set(evidence)<=known or any(not isinstance(x,str) or not x.strip() for x in evidence.values()):raise ValueError('invalid evidence')
    if action=='complete' and set(evidence)!=known:raise ValueError('completion requires evidence for every declared stage')
    if action=='continue' and (not isinstance(result.get('prompt'),str) or not result['prompt'].strip()):raise ValueError('continuation needs a concrete prompt')
    checked=dict(result,evidence=evidence)
    if 'wake' in checked:checked['wake']=validate_wake(checked)
    if workflow.get('interface_version')==1 or 'status_report' in checked:
        checked['status_report']=validate_report(checked.get('status_report'))
    return checked
