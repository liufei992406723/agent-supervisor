import argparse,json,os,sys
from pathlib import Path
from .state import Store
from .workflow import load_workflow
from .runtime import Runtime
from .acp import client
from . import process_control as pc
from . import setup,test_policy

ROOT=Path(__file__).resolve().parents[1]
def default_state():return setup.default_state(ROOT)
def dump(x):print(json.dumps(x,ensure_ascii=False,indent=2))
def config(path):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}
def main():
    p=argparse.ArgumentParser(description='通用 Agent 任务监督器');p.add_argument('--state',type=Path,default=default_state())
    s=p.add_subparsers(dest='cmd',required=True)
    a=s.add_parser('init');g=a.add_mutually_exclusive_group();g.add_argument('--check',action='store_true');g.add_argument('--migrate-legacy',action='store_true');g.add_argument('--archive-test-states',action='store_true');a.add_argument('--confirm',action='store_true')
    a=s.add_parser('reset-config');a.add_argument('--confirm',action='store_true')
    s.add_parser('workflows');s.add_parser('agents');s.add_parser('status')
    a=s.add_parser('import-history');a.add_argument('--source',type=Path,required=True)
    a=s.add_parser('start');a.add_argument('--interval',type=float);a.add_argument('--parallel',type=int);a.add_argument('--max-attempts',type=int);a.add_argument('--wait',type=float,default=10)
    for name in ('stop','restart'):
        a=s.add_parser(name);a.add_argument('--wait',type=float,default=20)
    a=s.add_parser('watch');a.add_argument('--process-only',action='store_true');a.add_argument('--timeout',type=float,default=0);a.add_argument('--interval',type=float,default=1)
    a=s.add_parser('notifications');a.add_argument('--after',type=int,default=0)
    a=s.add_parser('configure');a.add_argument('name');a.add_argument('--type',choices=['acp','command'],default='acp');a.add_argument('--argv',required=True,help='JSON argv array');a.add_argument('--test-isolated',action='store_true',help='operator verified no communication tools and restricted project writes');a.add_argument('--env-json',default='{}',help='non-secret environment overrides');a.add_argument('--timeout',type=int,default=1800);a.add_argument('--initialize-timeout',type=int,default=60);a.add_argument('--session-timeout',type=int,default=90)
    a=s.add_parser('probe');a.add_argument('name');a.add_argument('--project',type=Path,default=ROOT)
    a=s.add_parser('sessions');a.add_argument('name');a.add_argument('--project',required=True,type=Path);a.add_argument('--session-id',help='exact ID for providers supporting only exact listing')
    a=s.add_parser('add');a.add_argument('--register-task',action='store_true',required=True,help='explicit user intent to register a new task, never for a query');a.add_argument('--project',required=True,type=Path);a.add_argument('--workflow',required=True);a.add_argument('--worker',help='defaults to the verified original controller profile for interactive tasks');a.add_argument('--supervisor',required=True);a.add_argument('--goal',required=True);a.add_argument('--max-attempts',type=int,default=60);a.add_argument('--visible-worker',action='store_true',help='do not silently create a background worker');a.add_argument('--worker-session',help='user-selected existing native session id')
    a.add_argument('--confirm-mixed-agent',action='store_true',help='user explicitly selected a different Worker profile; never inferred from provider capability')
    a.add_argument('--background-worker',action='store_true',help='explicit user choice of hidden Worker for an interactive task')
    a.add_argument('--test-behavior-only',action='store_true',help='explicit user-authorized no-external-communication behavior restrictions, NOT tool/OS isolation; no permission changes')
    a.add_argument('--title',help='short business title, not the full goal')
    a.add_argument('--controller-session',help='exact existing visible main-control session ID')
    a.add_argument('--controller-project',type=Path,help='original main-control session project; usually AS checkout')
    a.add_argument('--background-supervisor',action='store_true',help='explicit legacy/background batch mode only, never default')
    a.add_argument('--reference',help='verified external task ID/link, optional')
    a.add_argument('--parent-task',help='explicitly user-selected finished parent task ID for a follow-up')
    a.add_argument('--confirm-parent',action='store_true',help='user explicitly requested association with the specified parent; matching title/reference is not confirmation')
    a.add_argument('--kind',choices=['primary','bug','change','followup'],default='primary')
    a.add_argument('--confirm-family-project-change',action='store_true',help='explicitly confirmed different checkout for the same task family')
    a.add_argument('--discovered-at',type=int,help='verified actual discovery Unix seconds');a.add_argument('--discovery-source',help='verifiable source of prior discovery')
    a=s.add_parser('launch-failed');a.add_argument('--confirm-start',action='store_true',required=True);a.add_argument('--project',required=True);a.add_argument('--workflow',required=True);a.add_argument('--goal',required=True);a.add_argument('--reason',required=True)
    a=s.add_parser('find');a.add_argument('query');a.add_argument('--project',type=Path);a.add_argument('--workflow',help='exact stored workflow ID');a.add_argument('--roots',action='store_true',help='only independent root tasks')
    a=s.add_parser('family');a.add_argument('id')
    a=s.add_parser('bind-worker');a.add_argument('id');a.add_argument('--worker-session',required=True);a.add_argument('--confirm',action='store_true',required=True,help='confirm selected native session is idle and no other work is in flight')
    a=s.add_parser('limit');a.add_argument('id');a.add_argument('rounds',type=int)
    s.add_parser('list')
    for name in ('show','events','pause','resume','cancel','reconcile'):
        a=s.add_parser(name);a.add_argument('id')
        if name=='reconcile':a.add_argument('--confirmed-no-inflight',action='store_true',required=True)
    a=s.add_parser('reconcile-controller');a.add_argument('id');a.add_argument('--confirmed-no-inflight',action='store_true',required=True)
    a=s.add_parser('notify');a.add_argument('id');a.add_argument('message')
    a=s.add_parser('report-decision');a.add_argument('id');a.add_argument('--request',required=True);g=a.add_mutually_exclusive_group(required=True);g.add_argument('--file',type=Path);g.add_argument('--json')
    a=s.add_parser('report-progress');a.add_argument('id');a.add_argument('--counts',required=True,help='workflow-owned JSON counts; no lifecycle change')
    for name in ('run','once'):
        a=s.add_parser(name);a.add_argument('--max-attempts',type=int,default=60)
        if name=='run':a.add_argument('--interval',type=float,default=2);a.add_argument('--parallel',type=int,default=4)
    for name in ('dashboard','dashboard-start','dashboard-stop','dashboard-status'):
        a=s.add_parser(name);a.add_argument('--port',type=int,default=18872)
    a=p.parse_args();state=setup.validate_state(ROOT,a.state)
    if a.cmd=='init':
        if a.confirm and not (a.migrate_legacy or a.archive_test_states):raise ValueError('--confirm only applies to explicit migration or archival')
        result=(setup.inspect_state(ROOT,state) if a.check else setup.migrate_legacy(ROOT,state,confirm=a.confirm) if a.migrate_legacy else setup.archive_test_states(ROOT,state,confirm=a.confirm) if a.archive_test_states else setup.initialize(ROOT,state))
        dump(result);return
    if a.cmd=='reset-config':
        dump(setup.reset_config(ROOT,state,confirm=a.confirm));return
    store=Store(state/'state.sqlite3');cf=state/'agents.json';agents=config(cf)
    if a.cmd=='status':dump(pc.status(store))
    elif a.cmd=='import-history':dump(store.import_history(a.source))
    elif a.cmd=='start':dump(pc.start(store,ROOT,a.interval,a.parallel,a.max_attempts,a.wait))
    elif a.cmd=='stop':dump(pc.stop(store,a.wait))
    elif a.cmd=='restart':dump(pc.restart(store,ROOT,a.wait))
    elif a.cmd=='watch':dump(pc.watch(store,a.process_only,a.timeout,a.interval))
    elif a.cmd=='notifications':dump(store.notifications(a.after))
    elif a.cmd=='workflows':
        dump([{k:w[k] for k in ('id','name','version','digest')} for w in (load_workflow(x) for x in sorted((ROOT/'workflows').glob('*')) if (x/'workflow.json').is_file())])
    elif a.cmd=='agents':dump(agents)
    elif a.cmd=='configure':
        argv=json.loads(a.argv)
        if not isinstance(argv,list) or not argv or not all(isinstance(x,str) and x for x in argv):raise ValueError('argv must be nonempty array of strings')
        env=json.loads(a.env_json)
        if not isinstance(env,dict) or any(not isinstance(k,str) or not k or not isinstance(v,str) or any(x in k.upper() for x in ('TOKEN','SECRET','PASSWORD','API_KEY','APIKEY','CREDENTIAL')) for k,v in env.items()):
            raise ValueError('only non-secret string environment overrides are supported; use the existing authorized agent login')
        if not (1<=a.timeout<=86400 and 1<=a.initialize_timeout<=600 and 1<=a.session_timeout<=600):raise ValueError('invalid timeouts')
        agents[a.name]={'type':a.type,'command':argv,'test_isolated':a.test_isolated,'env':env,'timeout':a.timeout,'initialize_timeout':a.initialize_timeout,'session_timeout':a.session_timeout}
        import uuid
        tmp=cf.with_name(cf.name+'.'+uuid.uuid4().hex+'.tmp')
        tmp.write_text(json.dumps(agents,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(tmp,cf);dump({'configured':a.name,'type':a.type})
    elif a.cmd=='probe':
        c=agents[a.name]
        if c['type']!='acp':raise ValueError('custom bridge smoke test requires a disposable task')
        with client(c,a.project) as cl:dump({'protocol':'ACP v1','capabilities':cl.cap,'note':'handshake only; no model call'})
    elif a.cmd=='sessions':
        from .acp import require_native_controller,find_existing_session
        with client(agents[a.name],a.project) as c:
            require_native_controller(c)
            if a.session_id:
                dump({'sessions':[find_existing_session(c,a.project,a.session_id,allow_busy=True)]})
            else:
                cap=c.cap.get('sessionCapabilities',{}).get('list')
                if cap is None:raise ValueError('native session discovery unavailable')
                if isinstance(cap,dict) and cap.get('exactSessionId'):raise ValueError('provider requires exact --session-id')
                rows=[];cursor=None;seen=set()
                for _ in range(100):
                    args={'cwd':str(a.project.resolve())}
                    if cursor:args['cursor']=cursor
                    page=c.call('session/list',args,timeout=30)
                    rows.extend(x for x in page.get('sessions',[]) if x.get('cwd') and Path(x['cwd']).resolve()==a.project.resolve())
                    cursor=page.get('nextCursor')
                    if not cursor or cursor in seen:break
                    seen.add(cursor)
                dump({'sessions':rows,'note':'read only; verify the current controller identity, do not guess'})
    elif a.cmd=='launch-failed':
        from .runtime import safe_error
        dump(store.record_launch_failure(a.project,a.workflow,a.goal,safe_error(a.reason)))
    elif a.cmd=='add':
        try:
            if a.parent_task and not a.confirm_parent:
                raise ValueError('parent association requires explicit user instruction and --confirm-parent; omit parent and kind for an independent task')
            if a.confirm_parent and not a.parent_task:
                raise ValueError('--confirm-parent requires --parent-task')
            if a.background_supervisor:
                if not a.worker:raise ValueError('explicit background batch mode requires --worker')
                if a.confirm_mixed_agent:raise ValueError('--confirm-mixed-agent applies only to interactive tasks')
            else:
                selected_worker=a.worker
                a.worker=a.worker or a.supervisor
                if a.worker!=a.supervisor and not a.confirm_mixed_agent:
                    raise ValueError('interactive Worker defaults to original controller profile; different Worker requires explicit user choice and --confirm-mixed-agent')
                if a.confirm_mixed_agent and (not selected_worker or a.worker==a.supervisor):
                    raise ValueError('--confirm-mixed-agent requires a different explicit --worker profile')
                if not a.background_worker:
                    a.visible_worker=True
            if a.background_worker and (a.visible_worker or a.worker_session):
                raise ValueError('choose visible Worker or explicit --background-worker, not both')
            if a.worker not in agents or a.supervisor not in agents:raise ValueError('configure both agents first')
            if a.background_supervisor:
                if a.controller_session or a.controller_project:raise ValueError('choose original controller or explicit background batch mode, not both')
            else:
                if not a.controller_session or not a.controller_project:
                    raise ValueError('bind the exact original main-control session using --controller-session and --controller-project; no hidden judge automatically created')
                from .acp import verify_controller
                verify_controller(agents[a.supervisor],a.controller_project,a.controller_session)
            wf=Path(a.workflow);wf=wf if wf.is_absolute() else ROOT/'workflows'/wf
            workflow=test_policy.select_mode(load_workflow(wf),a.test_behavior_only)
            if not test_policy.allowed(workflow,agents,(a.worker,a.supervisor)):
                raise ValueError('test Agent permissions not verified; default isolation requires both agents --test-isolated only after actual verification; --test-behavior-only is an explicit user choice, never automatic fallback')
            if not a.background_supervisor:
                workflow['agent_selection']='user-confirmed-mixed' if a.confirm_mixed_agent else 'same-original-controller'
            visibility='native-existing' if a.worker_session else None
            if a.visible_worker and not a.worker_session:
                from .acp import verify_native_creation
                verify_native_creation(agents[a.worker],a.project)
                visibility='native-create'
            if a.worker_session:
                from .acp import verify_existing_session
                verify_existing_session(agents[a.worker],a.project,a.worker_session)
            id=store.add(str(a.project),a.worker,a.supervisor,a.goal,workflow,max_attempts=a.max_attempts,worker_session=a.worker_session,visibility=visibility,parent_id=a.parent_task,task_kind=a.kind,external_ref=a.reference,allow_project_change=a.confirm_family_project_change,discovered_at=a.discovered_at,discovery_source=a.discovery_source,controller_session=a.controller_session,controller_project=a.controller_project,handoff_version=2 if a.controller_session else None,title=a.title)
        except Exception as exc:
            from .runtime import safe_error
            try:store.record_launch_failure(str(a.project.resolve()),a.workflow,a.goal,safe_error(exc))
            except Exception:print('Launch failure record could not be saved.',file=sys.stderr)
            raise
        t=store.get(id);dump({'id':id,'parent_id':t['parent_id'],'family_id':t['family_id'],'task_kind':t['task_kind'],'status':'queued','note':'registered only; start run to execute','worker':t['worker'],'supervisor':t['supervisor'],**test_policy.mode_fields(t['workflow'])})
    elif a.cmd=='bind-worker':
        t=store.get(a.id)
        if t['status']!='paused' or t['requested'] or t['previous'] not in ('queued','review','waiting','blocked','judge_unavailable'):
            raise ValueError('pause and wait for a safe saved task boundary before binding')
        if t['worker'] not in agents:raise ValueError('worker agent is not configured')
        if not test_policy.allowed(t['workflow'],agents,(t['worker'],t['supervisor'])):
            raise ValueError('test Agent permissions not verified')
        from .acp import verify_existing_session
        verify_existing_session(agents[t['worker']],t['project'],a.worker_session)
        dump(store.bind_worker(a.id,a.worker_session,expected_worker=t['worker'],expected_session=t['session']))
    elif a.cmd=='limit':store.set_limit(a.id,a.rounds);dump({'id':a.id,'max_attempts':a.rounds,'status':store.get(a.id)['status']})
    elif a.cmd in ('find','family'):
        from .workflow_interface import board_url
        tasks=store.find(a.query,a.project,workflow_id=a.workflow,roots_only=a.roots) if a.cmd=='find' else store.family(a.id)
        dump([{k:t[k] for k in ('id','parent_id','family_id','task_kind','external_ref','discovered_at','discovery_source','goal','project','status','created','updated')}|{'board_url':board_url(t['workflow'],t['id']),'workflow':t['workflow']['id']} for t in tasks])
    elif a.cmd=='list':
        from .workflow_interface import board_url, status_report
        dump([{'id':t['id'],'parent_id':t['parent_id'],'family_id':t['family_id'],'task_kind':t['task_kind'],'external_ref':t['external_ref'],'goal':t['goal'],'project':t['project'],'workflow':t['workflow']['name'],'title':t['workflow'].get('task_title') or t['goal'][:72],'controller_session':(t['workflow'].get('controller') or {}).get('session'),'controller_project':(t['workflow'].get('controller') or {}).get('project'),'status':t['status'],'reason':t['reason'],'attempts':t['attempts'],'judgments':t['judgments'],'board_url':board_url(t['workflow'],t['id']),'status_report':status_report(t,store.latest_decision(t['id'])),**test_policy.mode_fields(t['workflow'])} for t in store.list()])
    elif a.cmd=='show':
        from .workflow_interface import board_url, status_report
        t=store.get(a.id);t['board_url']=board_url(t['workflow'],t['id']);t['status_report']=status_report(t,store.latest_decision(t['id']));t['workflow']={k:v for k,v in t['workflow'].items() if k not in ('rules','common_rules')};t.update(test_policy.mode_fields(t['workflow']));dump(t)
    elif a.cmd=='events':dump(store.events(a.id,200))
    elif a.cmd=='reconcile-controller':
        t=store.get(a.id);binding=t['workflow'].get('controller')
        if not binding or t['status'] not in ('judge_unavailable','review') or t['requested']:
            raise ValueError('task must be waiting for controller recovery')
        from .acp import find_existing_session,require_native_controller
        with client(agents[t['supervisor']],binding['project']) as c:
            meta=require_native_controller(c)
            row=find_existing_session(c,binding['project'],binding['session'],allow_busy=True)
            status=row.get('status')
            if meta.get('asNativeState') is True:
                status=c.call('session/asState',dict(cwd=binding['project'],sessionId=binding['session']),timeout=30).get('status')
            if status!='idle' and not (status=='queue_ready' and meta.get('asNativeQueueSafe') is True):raise ValueError('original controller is not ready; confirm exact visible session and no in-flight request')
        store.reconcile_controller(a.id,t['updated'])
        dump({'id':a.id,'status':'review'})
    elif a.cmd=='notify':store.notify(a.id,a.message);print('recorded')
    elif a.cmd=='report-decision':
        from .handoff import report_file
        t=store.get(a.id)
        if a.file is not None:
            expected=report_file(store,t,a.request)
            if a.file.resolve()!=expected.resolve() or not a.file.is_file():raise ValueError('report file must be exact assigned path')
            value=json.loads(a.file.read_text(encoding='utf-8-sig'))
        else:value=json.loads(a.json)
        validated=store.submit_controller_report(a.id,a.request,value)
        dump({'recorded':True,'task':a.id,'request':a.request,'action':validated['action'],
              'status_report':validated.get('status_report') or {'summary':validated['reason'],'next_step':validated.get('prompt','')},
              'note':'判断已记录，待原主控回合正常结束后由监督进程校验并决定任务状态。'})
    elif a.cmd=='report-progress':
        from .workflow_interface import validate_progress
        store.get(a.id)
        counts=validate_progress(json.loads(a.counts))
        store.event(a.id,'workflow_progress',json.dumps(counts))
        dump({'id':a.id,'counts':counts,'note':'progress only; task lifecycle unchanged'})
    elif a.cmd in ('pause','resume','cancel','reconcile'):
        store.control(a.id,a.cmd);t=store.get(a.id)
        if t['requested']=='cancel':print(t['status']+'; cancel pending: '+t['reason'])
        else:print(t['status'])
    elif a.cmd.startswith('dashboard'):
        from . import dashboard
        if a.cmd=='dashboard':dashboard.serve(store,a.port)
        elif a.cmd=='dashboard-start':dump(dashboard.start_dashboard(store,ROOT,a.port))
        elif a.cmd=='dashboard-stop':dump(dashboard.stop_dashboard(store,a.port))
        else:dump(dashboard.dashboard_identity(a.port) or {'state':'not_verified','port':a.port})
    else:
        if a.cmd=='once':
            with pc.daemon_lock(state):store.recover();Runtime(store,agents,a.max_attempts).tick()
        else:pc.foreground(store,agents,max(.25,a.interval),max(1,a.parallel),a.max_attempts,Runtime)
if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('Stopped; persistent state preserved.')
    except Exception as e:print('Error:',str(e),file=sys.stderr);sys.exit(1)
