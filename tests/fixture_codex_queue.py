"""Offline Codex CLI/App Server fixture. Never calls an AI model."""
import json, sys, pathlib, uuid
state=pathlib.Path(sys.argv[1]); args=sys.argv[2:]
def load():return json.loads(state.read_text(encoding='utf-8'))
def save(d):state.write_text(json.dumps(d),encoding='utf-8')
def respond(i,result):print(json.dumps({'id':i,'result':result}),flush=True)
if args[:2]==['queue','--help']:
    print('Usage: codex queue --thread UUID --message TEXT');sys.exit(0)
if args[0]=='queue':
    d=load();sid=args[args.index('--thread')+1];text=args[args.index('--message')+1]
    assert sid==d['id'] and '--resume' not in args
    d['queue_count']+=1
    tid='turn-fixture-new';mode=d.get('mode','deliver')
    d['turns'].insert(0,{'id':tid,'status':d.get('turn_status','completed'),'startedAt':100,'completedAt':101,'durationMs':1000})
    if mode in ('provisional','provisional_then_complete'):
        d['turns'][0].update(status='interrupted',completedAt=None,durationMs=None)
    if mode!='pending':
        if mode=='ambiguous_before':d['items'].insert(0,{'turnId':tid,'item':{'type':'userMessage','id':'msg-other-before','content':[{'type':'text','text':'other input before receipt'}]}})
        d['items'].insert(0,{'turnId':tid,'item':{'type':'userMessage','id':'msg-request','content':[{'type':'text','text':text}]}})
        if mode=='ambiguous':d['items'].insert(0,{'turnId':tid,'item':{'type':'userMessage','id':'msg-other','content':[{'type':'text','text':'other input'}]}})
        d['items'].insert(0,{'turnId':tid,'item':{'type':'agentMessage','id':'msg-commentary','phase':'commentary','text':'still working'}})
        if mode not in ('provisional','provisional_then_complete'):
            d['items'].insert(0,{'turnId':tid,'item':{'type':'agentMessage','id':'msg-assistant','phase':'final_answer','text':'fixture response'}})
    save(d)
    print('Queued');sys.exit(0)
assert args[:2]==['app-server','--listen']
for line in sys.stdin:
    m=json.loads(line);method=m.get('method');i=m.get('id');params=m.get('params',{})
    if method=='initialized':continue
    d=load();d['methods'].append(method);save(d)
    thread={'id':d['id'],'cwd':d['cwd'],'status':{'type':d.get('provider_status','notLoaded')},'ephemeral':False,'name':d.get('title')}
    if method=='initialize':respond(i,{'userAgent':'fixture'})
    elif method=='thread/read':
        if params['threadId']!=d['id']:print(json.dumps({'id':i,'error':{'code':-32602,'message':'unknown thread'}}),flush=True)
        else:respond(i,{'thread':thread})
    elif method=='thread/list':respond(i,{'data':[thread],'nextCursor':None})
    elif method=='thread/turns/list':
        if d.get('mode')=='provisional_then_complete' and d['queue_count']:
            d['polls']=d.get('polls',0)+1
            if d['polls']>=3 and d['turns'][0]['status']!='completed':
                d['turns'][0].update(status='completed',completedAt=103,durationMs=3000)
                d['items'].insert(0,{'turnId':'turn-fixture-new','item':{'type':'agentMessage','id':'msg-final','phase':'final_answer','text':'fixture response'}})
            save(d)
        respond(i,{'data':d['turns'],'nextCursor':None})
    elif method=='thread/items/list':respond(i,{'data':d['items'][:params.get('limit',100)],'nextCursor':None})
    else:print(json.dumps({'id':i,'error':{'code':-32601,'message':'not allowed'}}),flush=True)
