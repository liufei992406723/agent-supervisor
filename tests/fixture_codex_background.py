"""Offline App Server fixture for background ACP adapter."""
import json,sys,pathlib
state=pathlib.Path(sys.argv[1]);args=sys.argv[2:];assert args[:2]==['app-server','--listen']
def data():return json.loads(state.read_text(encoding='utf-8'))
def write(d):state.write_text(json.dumps(d),encoding='utf-8')
def send(v):print(json.dumps(v),flush=True)
def result(i,r):send({'id':i,'result':r})
sid='01a22222-2222-7222-8222-222222222222';tid='turn-001'
for line in sys.stdin:
    m=json.loads(line);method=m.get('method');i=m.get('id');p=m.get('params',{});d=data()
    if method=='initialized':continue
    if not method:
        if i==999:d['approval_reply']=m;write(d)
        continue
    d['methods'].append(method);write(d)
    if method=='initialize':result(i,{'userAgent':'fixture'})
    elif method in ('thread/start','thread/resume'):
        d['settings']=p;write(d);mode=d.get('policy_mode','safe')
        sandbox={'type':'readOnly','networkAccess':False} if p['sandbox']=='read-only' else {'type':'workspaceWrite','networkAccess':False,'writableRoots':[d['cwd']]}
        if mode=='unsafe':sandbox={'type':'dangerFullAccess'}
        result(i,{'thread':{'id':sid,'cwd':d['cwd'],'ephemeral':p.get('ephemeral',False),'status':{'type':'idle'}},'cwd':d['cwd'],'approvalPolicy':'never','sandbox':sandbox})
    elif method=='thread/read':result(i,{'thread':{'id':sid,'cwd':d['cwd'],'ephemeral':False,'status':{'type':'notLoaded'}}})
    elif method=='turn/start':
        d['turn_settings']=p;write(d);result(i,{'turn':{'id':tid,'status':'inProgress','items':[]}})
        if d.get('mode')=='approval':
            send({'id':999,'method':'item/commandExecution/requestApproval','params':{'threadId':sid,'turnId':tid,'itemId':'danger'}})
            response=json.loads(sys.stdin.readline());d=data();d['approval_reply']=response;write(d)
        send({'method':'item/completed','params':{'threadId':sid,'turnId':'wrong-turn','item':{'type':'agentMessage','id':'wrong','text':'wrong response'}}})
        send({'method':'item/completed','params':{'threadId':sid,'turnId':tid,'item':{'type':'reasoning','id':'thought','content':['private']}}})
        item={'type':'agentMessage','id':'answer','text':'fixture visible response'}
        send({'method':'item/completed','params':{'threadId':sid,'turnId':tid,'item':item}})
        send({'method':'turn/completed','params':{'threadId':sid,'turn':{'id':tid,'status':d.get('turn_status','completed'),'items':[item]}}})
    else:send({'id':i,'error':{'code':-32601,'message':'not supported'}})
