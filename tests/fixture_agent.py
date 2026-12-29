import json, sys, uuid
from pathlib import Path
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
sessions={}
for line in sys.stdin:
    m=json.loads(line); method=m.get('method'); p=m.get('params',{}); id=m.get('id')
    if id is None: continue
    if method=='initialize':
        result={'protocolVersion':1,'agentCapabilities':{'sessionCapabilities':{'resume':{}}}}
    elif method=='session/new':
        sid=str(uuid.uuid4()); sessions[sid]=Path(p['cwd']);result={'sessionId':sid}
    elif method in ('session/resume','session/load'):
        sessions[p['sessionId']]=Path(p['cwd']);result={}
    elif method=='session/prompt':
        sid=p['sessionId']; text=''.join(x.get('text','') for x in p['prompt'])
        if text.startswith('SUPERVISOR_DECISION'):
            if 'worker final: all checks passed' in text:
                answer=json.dumps({'action':'complete','status_report':{'summary':'Completed','handled':'Checked result','next_step':''},'reason':'all verified','evidence':{'work':'result.txt','review':'worker checked file'}})
            else:
                answer=json.dumps({'action':'continue','status_report':{'summary':'Continue','handled':'Checked progress','next_step':'Continue checks'},'reason':'review missing','prompt':'check result.txt and report evidence','evidence':{'work':'result.txt'}})
        else:
            cwd=sessions[sid];f=cwd/'result.txt'
            if f.exists():answer='worker final: all checks passed'
            else:f.write_text('done');answer='worker final: file created, review not done'
        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':sid,'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':answer}}}}),flush=True)
        result={'stopReason':'end_turn'}
    else: result={}
    print(json.dumps({'jsonrpc':'2.0','id':id,'result':result}),flush=True)
