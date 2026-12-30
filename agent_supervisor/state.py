import contextlib, sqlite3, time, uuid, json
from pathlib import Path
from .scheduled_wake import validate_wake,empty_wake,due
TERMINAL={'complete','cancelled'}
ACTIVE={'running','judging'}
class Store:
    def __init__(self,path):
        requested=Path(path).absolute();requested.parent.mkdir(parents=True,exist_ok=True);self.path=requested.resolve()
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, project TEXT, worker TEXT, supervisor TEXT, goal TEXT, workflow TEXT, status TEXT, reason TEXT DEFAULT '', session TEXT, prompt TEXT, last_output TEXT DEFAULT '', evidence TEXT DEFAULT '{}', attempts INTEGER DEFAULT 0, judgments INTEGER DEFAULT 0, next_at REAL DEFAULT 0, failures INTEGER DEFAULT 0, requested TEXT DEFAULT '', previous TEXT DEFAULT '', created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS daemon_state(slot INTEGER PRIMARY KEY CHECK(slot=1),instance TEXT,pid INTEGER,phase TEXT,heartbeat REAL,started REAL,stop_requested INTEGER,interval REAL,parallel INTEGER,max_attempts INTEGER,reason TEXT);
            CREATE TABLE IF NOT EXISTS notifications(seq INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,body TEXT NOT NULL,task TEXT,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS launch_failures(id TEXT PRIMARY KEY,project TEXT NOT NULL,workflow TEXT NOT NULL,goal TEXT NOT NULL,reason TEXT NOT NULL,at REAL NOT NULL);
            """)
            db.execute('BEGIN IMMEDIATE')
            columns={x['name'] for x in db.execute('PRAGMA table_info(tasks)')}
            for name,kind in (('max_attempts','INTEGER'),('parent_id','TEXT'),('family_id','TEXT'),
                              ('task_kind',"TEXT DEFAULT 'primary'"),('external_ref',"TEXT DEFAULT ''"),('discovered_at','INTEGER'),('discovery_source',"TEXT DEFAULT ''"),('worker_unconfirmed','INTEGER DEFAULT 0'),('wake_id',"TEXT DEFAULT ''"),('wake_at','REAL'),('wake_instruction',"TEXT DEFAULT ''"),('wake_started_at','REAL')):
                if name not in columns:db.execute('ALTER TABLE tasks ADD COLUMN '+name+' '+kind)
            db.execute('CREATE INDEX IF NOT EXISTS tasks_family ON tasks(family_id)')
            db.execute('CREATE INDEX IF NOT EXISTS tasks_reference ON tasks(external_ref)')
    @contextlib.contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=20);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()
    def _notification(self,db,kind,body,task=None):
        last=db.execute('SELECT kind,body FROM notifications WHERE task IS ? ORDER BY seq DESC LIMIT 1',(task,)).fetchone()
        if last and last['kind']==kind and last['body']==str(body):return
        db.execute('INSERT INTO notifications(kind,body,task,at) VALUES(?,?,?,?)',(kind,str(body),task,time.time()))
    def record_launch_failure(self,project,workflow,goal,reason):
        def bounded(value,limit):
            if not isinstance(value,str) or not value.strip():raise ValueError('launch failure needs project, workflow, goal and reason')
            value=' '.join(value.split())
            return value if len(value)<=limit else value[:limit-1].rstrip()+'…'
        row={'id':uuid.uuid4().hex[:12],'project':bounded(str(project),320),'workflow':bounded(workflow,120),'goal':bounded(goal,500),'reason':bounded(reason,1000),'at':time.time()}
        with self.db() as db:
            db.execute('INSERT INTO launch_failures(id,project,workflow,goal,reason,at) VALUES(?,?,?,?,?,?)',tuple(row[k] for k in ('id','project','workflow','goal','reason','at')))
        return row
    def launch_failures(self,limit=20):
        with self.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM launch_failures ORDER BY at DESC LIMIT ?',(min(max(1,int(limit)),100),))]
    def notifications(self,after=0):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT * FROM notifications WHERE seq>? ORDER BY seq',(after,))]
    def _task_notice(self,db,id,status,reason):
        if status in ('complete','waiting','blocked','uncertain','judge_unavailable','paused','cancelled'):
            self._notification(db,'task_'+status,reason or status,id)
    def daemon_info(self):
        with self.db() as db:
            row=db.execute('SELECT * FROM daemon_state WHERE slot=1').fetchone()
            return dict(row) if row else None
    def register_daemon(self,instance,pid,interval,parallel,max_attempts):
        now=time.time()
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO daemon_state(slot,instance,pid,phase,heartbeat,started,stop_requested,interval,parallel,max_attempts,reason) VALUES(1,?,?,?,?,?,0,?,?,?,?)',(instance,pid,'running',now,now,interval,parallel,max_attempts,''))
            self._notification(db,'daemon_started',instance)
    def daemon_heartbeat(self,instance,draining=False):
        with self.db() as db:
            db.execute("UPDATE daemon_state SET heartbeat=?,phase=? WHERE slot=1 AND instance=?",(time.time(),'draining' if draining else 'running',instance))
    def daemon_stop_requested(self,instance):
        with self.db() as db:
            r=db.execute('SELECT stop_requested FROM daemon_state WHERE slot=1 AND instance=?',(instance,)).fetchone()
            return not r or bool(r['stop_requested'])
    def request_daemon_stop(self,instance):
        with self.db() as db:
            db.execute("UPDATE daemon_state SET stop_requested=1 WHERE slot=1 AND instance=? AND phase IN ('running','draining')",(instance,))
    def finish_daemon(self,instance,phase='stopped',reason=''):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            cur=db.execute('UPDATE daemon_state SET phase=?,heartbeat=?,reason=? WHERE slot=1 AND instance=?',(phase,time.time(),reason,instance))
            if cur.rowcount:self._notification(db,'daemon_stopped' if phase=='stopped' else 'daemon_failed',instance+' '+reason)
    def mark_daemon_lost(self):
        # Only call while holding OS lock: no process owns the state.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT instance,phase FROM daemon_state WHERE slot=1").fetchone()
            if row and row['phase'] in ('running','draining'):
                db.execute("UPDATE daemon_state SET phase='unexpected_exit',reason='process lock released without clean stop' WHERE slot=1")
                self._recover_tasks(db)
                self._notification(db,'daemon_unexpected_exit',row['instance']+' process lock released without clean stop')
    def _row(self,r):
        if r is None:raise KeyError('task not found')
        d=dict(r);d['workflow']=json.loads(d['workflow']);d['evidence']=json.loads(d['evidence'])
        d['parent_id']=d.get('parent_id');d['family_id']=d.get('family_id') or d['id']
        d['task_kind']=d.get('task_kind') or 'primary';d['external_ref']=d.get('external_ref') or ''
        d['discovered_at']=d.get('discovered_at');d['discovery_source']=d.get('discovery_source') or ''
        return d
    def get(self,id):
        with self.db() as db:return self._row(db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone())
    def list(self):
        with self.db() as db:return [self._row(x) for x in db.execute('SELECT * FROM tasks ORDER BY created')]
    def find(self,query,project=None,workflow_id=None,roots_only=False):
        key=str(query).strip().casefold()
        if not key:raise ValueError('task query required')
        tasks=self.list()
        if project:
            canonical=str(Path(project).resolve()).casefold()
            tasks=[t for t in tasks if t['project'].casefold()==canonical]
        if workflow_id is not None:
            tasks=[t for t in tasks if t['workflow']['id']==workflow_id]
        if roots_only:
            tasks=[t for t in tasks if t['id']==t['family_id']]
        exact=[t for t in tasks if t['id'].casefold()==key]
        if exact:return exact
        return [t for t in tasks if key in t['external_ref'].casefold() or key in t['goal'].casefold()]

    def family(self,id):
        root=self.get(id)['family_id']
        members=[t for t in self.list() if t['family_id']==root]
        return sorted(members,key=lambda t:(t['id']!=root,t['created']))

    def _event(self,db,id,kind,body):
        db.execute('INSERT INTO events(task,kind,body,at) VALUES(?,?,?,?)',(id,kind,str(body),time.time()))
    def event(self,id,kind,body):
        with self.db() as db:self._event(db,id,kind,body)
    def events(self,id,limit=100):
        with self.db() as db:return [dict(x) for x in reversed(db.execute('SELECT * FROM events WHERE task=? ORDER BY seq DESC LIMIT ?',(id,limit)).fetchall())]
    def controller_history_events(self,id):
        # Passive receipt polling can produce thousands of events. Never lose
        # the original dispatch identity because an arbitrary log tail is full.
        with self.db() as db:
            boundary=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE task=? AND kind IN ('decision','controller_reset')",(id,)).fetchone()[0]
            return [dict(r) for r in db.execute("SELECT * FROM events WHERE task=? AND seq>? AND kind IN ('controller_dispatch','controller_result','controller_receipt_unknown') ORDER BY seq",(id,boundary))]
    def worker_recovery_context(self,id):
        # Independent of the recent log tail and of whether the last output was consumed.
        with self.db() as db:
            t=db.execute('SELECT session,attempts,prompt,reason,worker_unconfirmed FROM tasks WHERE id=?',(id,)).fetchone()
            if not t:raise KeyError(id)
            def latest(kinds):
                return db.execute('SELECT seq,kind,body FROM events WHERE task=? AND kind IN ('+','.join('?' for _ in kinds)+') ORDER BY seq DESC LIMIT 1',(id,*kinds)).fetchone()
            marker=latest(('worker_preparing','dispatch','worker_dispatch_failure'))
            result=latest(('worker_result',))
            observation=latest(('worker_observation',))
            receipt=latest(('dispatch_receipt',))
            terminal=latest(('worker_terminal_receipt',))
            dispatched=marker['kind']=='dispatch' if marker else None
            failure=json.loads(marker['body']) if marker and marker['kind']=='worker_dispatch_failure' else None
            current=bool(dispatched and result and result['seq']>marker['seq'])
            instruction=marker['body'] if dispatched else failure['instruction'] if failure else t['prompt']
            observed=json.loads(observation['body']) if dispatched and observation and observation['seq']>marker['seq'] else None
            # Receipt is from the exact admitted attempt, never the previous turn.
            r=json.loads(receipt['body']) if dispatched and receipt and receipt['seq']>marker['seq'] else None
            if r and (r.get('session')!=t['session'] or r.get('attempt')!=t['attempts']):r=None
            terminal_receipt=json.loads(terminal['body']) if r and terminal and terminal['seq']>marker['seq'] else None
            if terminal_receipt and any(terminal_receipt.get(k)!=r.get(k) for k in ('session','attempt','request_id')):terminal_receipt=None
            return {'worker_session':t['session'],'worker_attempts':t['attempts'],
                    'instruction':instruction,'current_instruction_admitted':dispatched,
                    'delivery':'not_dispatched' if dispatched is False else 'terminal_result_received' if current else 'unknown_after_admission' if dispatched else 'unrecorded',
                    'failure':failure,'dispatch_receipt':r,'terminal_receipt':terminal_receipt,'last_observation':observed,
                    'worker_unconfirmed':bool(t['worker_unconfirmed']),
                    'last_worker_result_is_current':current,
                    'last_verified_worker_result':result['body'] if result and not current else None,
                    'recorded_reason':t['reason']}
    def latest_controller_interruption(self,id):
        with self.db() as db:
            row=db.execute("SELECT body FROM events WHERE task=? AND kind='controller_interrupted' AND seq>(SELECT COALESCE(MAX(seq),0) FROM events WHERE task=? AND kind='decision') ORDER BY seq DESC LIMIT 1",(id,id)).fetchone()
            return json.loads(row['body']) if row else None
    def latest_dispatch_receipt(self,id):
        with self.db() as db:
            row=db.execute("SELECT body FROM events WHERE task=? AND kind='dispatch_receipt' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not row:return None
            try:return json.loads(row['body'])
            except (TypeError,ValueError):return None
    def latest_worker_terminal_receipt(self,id):
        with self.db() as db:
            row=db.execute("SELECT body FROM events WHERE task=? AND kind='worker_terminal_receipt' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not row:return None
            try:return json.loads(row['body'])
            except (TypeError,ValueError):return None
    def latest_worker_watch(self,id):
        with self.db() as db:
            task=db.execute("SELECT session,attempts,worker_unconfirmed FROM tasks WHERE id=?",(id,)).fetchone()
            row=db.execute("SELECT seq,at,body FROM events WHERE task=? AND kind='worker_watch' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not task or not row or not task['worker_unconfirmed']:return None
            try:watch=json.loads(row['body'])
            except (TypeError,ValueError):return None
            if watch.get('session')!=task['session'] or watch.get('attempt')!=task['attempts'] or watch.get('mode')!='wait':return None
            receipt=db.execute("SELECT body FROM events WHERE task=? AND kind='dispatch_receipt' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if receipt:
                try:record=json.loads(receipt['body'])
                except (TypeError,ValueError):return None
                expected=record.get('request_id') if record.get('attempt')==task['attempts'] and record.get('session')==task['session'] else None
            else:expected=None
            if watch.get('request_id')!=expected:return None
            user_seq=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE task=? AND kind='user_update'",(id,)).fetchone()[0]
            if user_seq>watch.get('user_seq',0):return None
            return {**watch,'seq':row['seq'],'at':row['at']}
    def latest_worker_attention(self,id):
        with self.db() as db:
            row=db.execute("SELECT body FROM events WHERE task=? AND kind='worker_watch_attention' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not row:return None
            try:return json.loads(row['body'])
            except (TypeError,ValueError):return None
    def latest_worker_observation(self,id):
        with self.db() as db:
            row=db.execute("SELECT at,body FROM events WHERE task=? AND kind='worker_observation' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not row:return None
            try:return {'at':row['at'],**json.loads(row['body'])}
            except (TypeError,ValueError):return None
    def latest_worker_activity(self,id):
        with self.db() as db:
            row=db.execute("SELECT kind,at,CASE WHEN kind='worker_observation' THEN body ELSE '' END AS body FROM events WHERE task=? AND kind IN ('dispatch','worker_result','worker_error','worker_observation','worker_observation_error','worker_dispatch_failure') ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
        if not row:return None
        r=dict(row)
        if r['kind']=='worker_observation':
            try:r.update(json.loads(r['body']))
            except (ValueError,TypeError):pass
        r.pop('body',None)
        return r

    def latest_judge_activity(self,id):
        with self.db() as db:
            row=db.execute("SELECT kind,at,CASE WHEN kind IN ('judge_dispatch','judge_activity','controller_dispatch') THEN body ELSE '' END AS body FROM events WHERE task=? AND kind IN ('controller_dispatch','controller_wait','judge_dispatch','judge_activity','decision_raw','decision_format_retry','completion_review_raw','completion_review','judge_error','decision') ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
        if not row:return None
        r=dict(row)
        try:r['detail']=json.loads(r.pop('body')) if r['body'] else {}
        except (TypeError,ValueError):r.pop('body',None)
        return r

    def latest_supervision_result(self,id):
        with self.db() as db:
            row=db.execute("SELECT kind,at FROM events WHERE task=? AND kind IN ('decision','judge_error') ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
        return dict(row) if row else None
    def latest_decision(self,id):
        with self.db() as db:
            row=db.execute("SELECT body FROM events WHERE task=? AND kind='decision' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
        if not row:return None
        try:return json.loads(row["body"])
        except (ValueError,TypeError):return None
    @staticmethod
    def _session_owned_by_other(db,worker,session,task=None):
        rows=db.execute('SELECT id FROM tasks WHERE worker=? AND session=?',(worker,session))
        if any(row['id']!=task for row in rows):return True
        for row in db.execute("SELECT e.task,e.body FROM events e JOIN tasks t ON t.id=e.task WHERE e.kind='worker_rebind' AND t.worker=?",(worker,)):
            if row['task']==task:continue
            try:
                body=json.loads(row['body'])
                if session in (body.get('previous_session'),body.get('session')):return True
            except (ValueError,TypeError,AttributeError):continue
        return False
    def bind_worker(self,id,session,*,expected_worker,expected_session):
        """Bind a verified native session only at a stopped, saved task boundary."""
        if not isinstance(session,str) or not session.strip() or len(session)>200 or any(c in session for c in '\r\n'):
            raise ValueError('invalid native session id')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone()
            if not row:raise KeyError(id)
            t=self._row(row)
            if t['status']!='paused' or t['requested'] or t['previous'] not in ('queued','review','waiting','blocked','judge_unavailable'):
                raise ValueError('pause the task and wait for its saved safe boundary before rebinding; uncertain or terminal tasks cannot be rebound')
            if t['worker']!=expected_worker or t['session']!=expected_session:
                raise ValueError('worker or session changed during verification; read and confirm again')
            if t['workflow'].get('archived_from'):
                raise ValueError('archived history cannot be rebound')
            if any(r['supervisor']==t['worker'] and (json.loads(r['workflow']).get('controller') or {}).get('session')==session
                   for r in db.execute("SELECT supervisor,workflow FROM tasks WHERE status NOT IN ('complete','cancelled')")):
                raise ValueError('cannot bind main controller as Worker')
            if self._session_owned_by_other(db,t['worker'],session,id):
                raise ValueError('native session has already been bound to another task')
            w=dict(t['workflow'],worker_surface='native-existing')
            if session==t['session'] and t['workflow'].get('worker_surface')=='native-existing':
                return {'id':id,'session':session,'status':'paused','previous_session':session}
            # Rejudge saved work rather than blindly using a continuation written
            # for a different conversation. A first round uses the original goal.
            previous='review' if t['attempts'] else 'queued'
            db.execute('UPDATE tasks SET session=?,workflow=?,previous=?,updated=? WHERE id=?',(session,json.dumps(w,ensure_ascii=False),previous,time.time(),id))
            self._event(db,id,'worker_rebind',json.dumps({'worker':t['worker'],'previous_session':t['session'],'session':session,'surface':'native-existing'},ensure_ascii=False))
            self._event(db,id,'user_update','用户已确认将同一任务换绑到同工程原生可见执行会话。延续该任务的原始目标、已保存看板、实际代码状态和上一轮证据；先核实已完成内容，只推进剩余工作，不重复修改，不改变通讯权限。')
            return {'id':id,'session':session,'previous_session':t['session'],'status':'paused','resume_stage':previous}

    def add(self,project,worker,supervisor,goal,workflow,max_attempts=None,worker_session=None,visibility=None,parent_id=None,task_kind='primary',external_ref=None,allow_project_change=False,discovered_at=None,discovery_source=None,controller_session=None,controller_project=None,handoff_version=None,title=None):
        p=Path(project).resolve()
        if not p.is_dir():raise ValueError('project directory does not exist')
        project=str(p)
        from .workflow_adapters import adapter_for, registration_layout
        workflow=dict(workflow)
        if title is not None or handoff_version==2:
            from .handoff import title_for
            workflow['task_title']=title_for(goal,title)
        if handoff_version is not None:
            if handoff_version!=2 or not controller_session:raise ValueError('compact handoff requires original controller')
            workflow['handoff_version']=2
        if controller_session or controller_project:
            if not isinstance(controller_session,str) or not controller_session.strip() or len(controller_session)>200 or any(c in controller_session for c in '\r\n'):
                raise ValueError('explicit original controller session ID required')
            if not controller_project or not Path(controller_project).resolve().is_dir():
                raise ValueError('original controller project is required')
            if controller_session==worker_session:
                raise ValueError('controller and Worker must be different sessions')
            workflow['controller']={'session':controller_session,'project':str(Path(controller_project).resolve())}
        if workflow.get('interface_version')!=1:raise ValueError('new tasks require workflow interface_version=1; see docs/workflow-interface-v1.md')
        if visibility=='native-existing' and not worker_session:raise ValueError('visible worker requires an explicit native session id')
        if visibility=='native-create':
            if worker_session:raise ValueError('native automatic creation must not name an existing session')
            workflow['worker_surface']='native-create'
        if worker_session:
            if visibility!='native-existing' or not isinstance(worker_session,str) or not worker_session.strip() or len(worker_session)>200:raise ValueError('invalid existing session binding')
            workflow['worker_surface']='native-existing'
        if max_attempts is not None and (type(max_attempts) is not int or not 1<=max_attempts<=10000):
            raise ValueError('max_attempts must be between 1 and 10000')
        if task_kind not in ('primary','bug','change','followup'):
            raise ValueError('invalid task kind')
        if bool(parent_id)!=(task_kind!='primary'):
            raise ValueError('follow-up requires a parent task and explicit bug/change/followup kind')
        if external_ref is not None and (not isinstance(external_ref,str) or not external_ref.strip() or len(external_ref)>500 or any(c in external_ref for c in '\r\n')):
            raise ValueError('invalid external task reference')
        external_ref=external_ref.strip() if external_ref else ''
        if discovered_at is not None or discovery_source is not None:
            if not parent_id or task_kind not in ('bug','change','followup'):
                raise ValueError('discovery evidence belongs to a linked follow-up')
            if type(discovered_at) is not int or not 0<discovered_at<=int(time.time()) or not isinstance(discovery_source,str) or not discovery_source.strip() or len(discovery_source)>500:
                raise ValueError('verified discovery timestamp and source are required together')
        discovery_source=discovery_source.strip() if discovery_source else ''

        layout=registration_layout(self.path.parent,p,workflow)
        if layout:workflow['board_layout']=layout
        id=uuid.uuid4().hex[:12];now=time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            family=id
            if parent_id:
                parent=db.execute('SELECT * FROM tasks WHERE id=?',(parent_id,)).fetchone()
                if not parent:raise ValueError('parent task not found')
                parent=self._row(parent)
                if parent['status'] not in TERMINAL:raise ValueError('parent task is not finished; update it instead of creating a follow-up')
                if parent['project'].casefold()!=project.casefold() and not allow_project_change:
                    raise ValueError('different checkout requires explicit confirmed project change')
                family=parent['family_id']
                root=db.execute('SELECT * FROM tasks WHERE id=?',(family,)).fetchone()
                root_workflow=json.loads(root['workflow']) if root else parent['workflow']
                if (root_workflow.get('execution_policy')=='no-external-communication' or parent['workflow'].get('execution_policy')=='no-external-communication') and workflow.get('execution_policy')!='no-external-communication':
                    raise ValueError('no-communication test task family cannot be promoted to another workflow; select the independently verified formal task or register a separate task')
                external_ref=external_ref or parent['external_ref'] or (root['external_ref'] if root else '') or ''
                root_task=self._row(root) if root else parent
                registered_adapter=adapter_for(root_workflow)
                gate=getattr(registered_adapter,'validate_followup',None)
                if gate:gate(self.path.parent,root_task,task_kind,discovered_at,discovery_source)

                if db.execute("SELECT 1 FROM tasks WHERE (id=? OR family_id=?) AND status NOT IN ('complete','cancelled')",(family,family)).fetchone():
                    raise ValueError('task family already has an active follow-up; update it instead')
            if db.execute("SELECT 1 FROM tasks WHERE lower(project)=lower(?) AND status NOT IN ('complete','cancelled')",(project,)).fetchone():raise ValueError('project already has active task; avoid concurrent modification')
            if worker_session and self._session_owned_by_other(db,worker,worker_session):raise ValueError('native session has already been bound to a task')
            for row in db.execute("SELECT worker,supervisor,session,workflow FROM tasks WHERE status NOT IN ('complete','cancelled')"):
                bound=json.loads(row['workflow']).get('controller') or {}
                if worker_session and row['supervisor']==worker and bound.get('session')==worker_session:
                    raise ValueError('a main controller cannot also be a Worker')
                if controller_session and row['worker']==supervisor and row['session']==controller_session:
                    raise ValueError('a Worker cannot also be a main controller')
            if workflow.get('board_layout')=='task':
                adapter_for(workflow).create(self.path.parent,p,id,workflow)
            db.execute('INSERT INTO tasks(id,project,worker,supervisor,goal,workflow,status,prompt,created,updated,max_attempts,session,parent_id,family_id,task_kind,external_ref,discovered_at,discovery_source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(id,project,worker,supervisor,goal,json.dumps(workflow,ensure_ascii=False),'queued',goal,now,now,max_attempts,worker_session,parent_id,family,task_kind,external_ref,discovered_at,discovery_source))
            self._event(db,id,'registered',goal)
            if parent_id:self._event(db,id,'followup_registered',json.dumps({'parent_id':parent_id,'family_id':family,'kind':task_kind,'discovered_at':discovered_at,'discovery_source':discovery_source},ensure_ascii=False))
        return id
    def import_history(self,source):
        """Copy terminal history only, never process state, credentials or queued work."""
        from .workflow_adapters import adapter_for
        source=Path(source).resolve()
        source_db=source/'state.sqlite3'
        if source_db==self.path or not source_db.is_file():raise ValueError('invalid history source')
        old=sqlite3.connect(source_db.as_uri()+'?mode=ro',uri=True,timeout=10)
        old.row_factory=sqlite3.Row
        imported=[];skipped=[]
        try:
            old.execute('BEGIN')
            rows=old.execute('SELECT * FROM tasks ORDER BY created').fetchall()
            if any(row['status'] not in TERMINAL for row in rows):
                raise ValueError('source has active/nonterminal tasks; finish or preserve them in original state, never duplicate dispatch')
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                columns={x['name'] for x in db.execute('PRAGMA table_info(tasks)')}
                for row in rows:
                    t=self._row(row);id=t['id']
                    prior=db.execute('SELECT id,project,goal,created,status FROM tasks WHERE id=?',(id,)).fetchone()
                    if prior:
                        if any(prior[k]!=t[k] for k in ('project','goal','created','status')):
                            raise ValueError('task id conflict; no overwrite: '+id)
                        skipped.append(id);continue
                    w=dict(t['workflow'],archived_from=str(source))
                    adapter=adapter_for(w)
                    if adapter:
                        if adapter.archive(source,self.path.parent,t,w):w['board_layout']='task'
                        else:
                            w.pop('board_file',None)
                            if w.get('interface_version')==1:w['dashboard']={'kind':'none'}
                    values={k:row[k] for k in row.keys() if k in columns}
                    values.update(workflow=json.dumps(w,ensure_ascii=False),requested='',next_at=0)
                    values.update(empty_wake())  # import terminal history, never a live check
                    keys=list(values)
                    db.execute('INSERT INTO tasks('+','.join(keys)+') VALUES('+','.join('?' for _ in keys)+')',[values[k] for k in keys])
                    for event in old.execute('SELECT kind,body,at FROM events WHERE task=? ORDER BY seq',(id,)):
                        db.execute('INSERT INTO events(task,kind,body,at) VALUES(?,?,?,?)',(id,event['kind'],event['body'],event['at']))
                    imported.append(id)
        finally:old.close()
        return {'source':str(source),'imported':imported,'skipped':skipped,'note':'terminal archive only; original state and credentials unchanged'}
    def user_updates(self,id):
        with self.db() as db:
            return [dict(x) for x in db.execute("SELECT * FROM events WHERE task=? AND kind='user_update' ORDER BY seq",(id,))]
    def submit_controller_report(self,id,request_id,value):
        # An exact correlated report is only accepted for a still-in-flight
        # original controller wake. It cannot transition the task lifecycle.
        from .supervisor import parse,parse_completion
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            t=self._row(db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone())
            if t['status'] not in ('judging','review','judge_unavailable') or t['requested'] or t['workflow'].get('handoff_version')!=2:
                raise ValueError('no active compact controller request')
            row=db.execute("SELECT seq,body FROM events WHERE task=? AND kind IN ('controller_dispatch','controller_reset') ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            dispatch=db.execute("SELECT seq,body FROM events WHERE task=? AND kind='controller_dispatch' ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not row or not dispatch or row['seq']!=dispatch['seq']:raise ValueError('no current controller dispatch')
            req=json.loads(dispatch['body'])
            if req.get('request_id')!=request_id or req.get('session')!=t['workflow']['controller']['session']:
                raise ValueError('stale or wrong controller request')
            if db.execute("SELECT 1 FROM events WHERE task=? AND kind='user_update' AND seq>? LIMIT 1",(id,req.get('user_seq',0))).fetchone():
                raise ValueError('user instruction changed; prior judgment cannot be recorded')
            rows=db.execute("SELECT kind,body FROM events WHERE task=? AND seq>? AND kind IN ('controller_result','controller_report') ORDER BY seq",(id,dispatch['seq'])).fetchall()
            parsed=(parse_completion if req['key'].startswith('completion_review_raw:') else parse)(json.dumps(value,ensure_ascii=False),t['workflow'])
            for event in rows:
                report=json.loads(event['body'])
                if report.get('request_id')!=request_id:continue
                if event['kind']=='controller_result':raise ValueError('controller turn already returned')
                if report.get('report')==parsed:return parsed
                raise ValueError('conflicting report for same controller request')
            self._event(db,id,'controller_report',json.dumps({'request_id':request_id,'report':parsed},ensure_ascii=False))
            return parsed
    def controller_report(self,id,request_id):
        if not request_id:return None
        with self.db() as db:
            for row in db.execute("SELECT body FROM events WHERE task=? AND kind='controller_report' ORDER BY seq DESC",(id,)):
                value=json.loads(row['body'])
                if value.get('request_id')==request_id:return value.get('report')
        return None
    def reconcile_controller(self,id,expected_updated):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            t=self._row(db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone())
            if t['updated']!=expected_updated or t['status'] not in ('review','judge_unavailable') or t['requested'] or not t['workflow'].get('controller'):
                raise ValueError('task changed; verify original controller again')
            self._clear_wake(db,id)
            self._event(db,id,'controller_reset','User confirmed original idle session; recover latest task evidence without replay.')
            db.execute("UPDATE tasks SET status='review',next_at=0,reason=?,updated=? WHERE id=?",('原主控已空闲，按最新证据重新判断',time.time(),id))
    def set_limit(self,id,limit):
        if type(limit) is not int or not 1<=limit<=10000:raise ValueError('limit must be between 1 and 10000')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT status,attempts,reason FROM tasks WHERE id=?',(id,)).fetchone()
            if not row or row['status'] in TERMINAL:raise ValueError('task unavailable')
            if limit<=row['attempts']:raise ValueError('new limit must exceed dispatched rounds')
            db.execute('UPDATE tasks SET max_attempts=?,updated=? WHERE id=?',(limit,time.time(),id))
            if row['status']=='blocked' and row['reason'].startswith('continuation_limit:'):
                self._clear_wake(db,id)
                db.execute("UPDATE tasks SET status='review',next_at=0,reason='limit extended; judge latest state' WHERE id=?",(id,))
            self._event(db,id,'limit',limit)
    def warn_limit(self,id,limit,attempts):
        if limit-attempts>3:return
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            key=str(limit)
            if not db.execute("SELECT 1 FROM events WHERE task=? AND kind='limit_warning' AND body=?",(id,key)).fetchone():
                self._event(db,id,'limit_warning',key)
                self._notification(db,'task_limit_warning',f'{attempts}/{limit} dispatched rounds; extend via limit if needed',id)
    def _clear_wake(self,db,id,event_kind='wake_superseded'):
        row=db.execute("SELECT wake_id FROM tasks WHERE id=?",(id,)).fetchone()
        if row and row['wake_id']:
            db.execute("UPDATE tasks SET wake_id='',wake_at=NULL,wake_instruction='',wake_started_at=NULL WHERE id=?",(id,))
            self._event(db,id,event_kind,row['wake_id'])

    def activate_due_wake(self,id,wake_id,now):
        # One durable one-shot activation. The actual model dispatch still uses
        # the original-controller receipt protocol, not a new session.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone()
            if not row:return False
            t=self._row(row)
            if t.get('wake_id')!=wake_id or not due(t,now):return False
            db.execute("UPDATE tasks SET status='review',reason=?,next_at=0,wake_started_at=?,updated=? WHERE id=?",('计划核查已到期，等待原主控判断',now,now,id))
            self._event(db,id,'wake_activated',json.dumps({'wake_id':wake_id,'wake_at':t['wake_at'],'wake_started_at':now},ensure_ascii=False))
            return True

    def admit_scheduled_controller(self,id,req,expected_wake_id):
        # Reject a stale user update/pause/cancel before admitting the one
        # dispatch. Once recorded, the exact request must be re-read, never sent twice.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT status,requested,wake_id,wake_started_at,workflow FROM tasks WHERE id=?',(id,)).fetchone()
            if not row or row['status']!='judging' or row['requested'] or row['wake_id']!=expected_wake_id or row['wake_started_at'] is None:return False
            binding=json.loads(row['workflow']).get('controller') or {}
            if binding.get('session')!=req.get('session'):return False
            user_seq=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE task=? AND kind='user_update'",(id,)).fetchone()[0]
            if user_seq!=req.get('user_seq'):return False
            self._event(db,id,'controller_dispatch',json.dumps(req,ensure_ascii=False))
            if req['key']=='decision_raw:0':
                db.execute('UPDATE tasks SET judgments=judgments+1,updated=? WHERE id=?',(time.time(),id))
            return True
    def change(self,id,**kw):
        valid={'status','reason','session','prompt','last_output','evidence','attempts','judgments','next_at','failures','requested','previous','worker_unconfirmed'}
        if not set(kw)<=valid:raise ValueError('invalid state fields')
        if 'evidence' in kw:kw['evidence']=json.dumps(kw['evidence'],ensure_ascii=False)
        kw['updated']=time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT status FROM tasks WHERE id=?',(id,)).fetchone()
            if kw.get('status') in ('complete','cancelled','queued'):self._clear_wake(db,id)
            db.execute('UPDATE tasks SET '+','.join(k+'=?' for k in kw)+' WHERE id=?',(*kw.values(),id))
            if prior and 'status' in kw and kw['status']!=prior['status']:self._task_notice(db,id,kw['status'],kw.get('reason',''))
    def claim(self,id,source,target,expected_updated=None,allow_cancel=False):
        with self.db() as db:
            query="UPDATE tasks SET status=?,updated=? WHERE id=? AND status=? AND requested IN ('','cancel')" if allow_cancel else 'UPDATE tasks SET status=?,updated=? WHERE id=? AND status=? AND requested=?'
            args=(target,time.time(),id,source) if allow_cancel else (target,time.time(),id,source,'')
            if target=='running':query+=' AND worker_unconfirmed=0'
            if expected_updated is not None:query+=' AND updated=?';args+= (expected_updated,)
            cur=db.execute(query,args)
            if cur.rowcount==1 and target=='running':
                self._event(db,id,'worker_preparing','Worker prompt not admitted')
            return cur.rowcount==1
    def admit_worker_dispatch(self,id,session,request_id=None,durable=False,expected_user_seq=None):
        # Admission and its identity must survive a process crash as one transaction.
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT status,requested,session,attempts,prompt FROM tasks WHERE id=?',(id,)).fetchone()
            if not row or row['status']!='running' or row['requested'] or row['session']!=session:return False
            if expected_user_seq is not None and db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE task=? AND kind='user_update'",(id,)).fetchone()[0]!=expected_user_seq:return False
            marker=db.execute("SELECT kind FROM events WHERE task=? AND kind IN ('worker_preparing','dispatch') ORDER BY seq DESC LIMIT 1",(id,)).fetchone()
            if not marker or marker['kind']!='worker_preparing':return False
            attempt=row['attempts']+1
            db.execute('UPDATE tasks SET attempts=?,updated=? WHERE id=?',(attempt,time.time(),id))
            self._event(db,id,'dispatch',row['prompt'])
            if request_id:
                self._event(db,id,'dispatch_receipt',json.dumps({'session':session,'attempt':attempt,'request_id':request_id,'durable':durable}))
            return True
    def finish(self,id,source,expected_user_seq=None,decision_event=None,watch_event=None,worker_failure_event=None,controller_interruption_event=None,**kw):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT status,requested,worker_unconfirmed,workflow,wake_id,wake_started_at FROM tasks WHERE id=?',(id,)).fetchone()
            if row is None or row['status']!=source:return False
            if expected_user_seq is not None and db.execute("SELECT 1 FROM events WHERE task=? AND kind='user_update' AND seq>? LIMIT 1",(id,expected_user_seq)).fetchone():
                kw={'status':'review','reason':'有新消息，重新判断最新状态','next_at':0}
                decision_event=None;watch_event=None
                self._clear_wake(db,id)
            held=kw.get('worker_unconfirmed',row['worker_unconfirmed'])
            # A controller may judge an unknown Worker, but cannot release or
            # redispatch the project until actual Worker terminal evidence.
            if held and source=='judging' and kw.get('status') in ('queued','complete','cancelled','waiting','blocked','paused'):
                kw['status']='uncertain';kw['next_at']=1e20
                kw['reason']='原 Worker 是否结束尚未核实；已记录主控判断：'+str(kw.get('reason',''))[:1200]
            if held and kw.get('status') in ('queued','complete','cancelled','waiting','blocked','paused'):
                kw['status']='uncertain';kw['next_at']=1e20
            if row['requested']:
                # Unknown outcome keeps the project/session reserved until a
                # verified idle/terminal observation or explicit reconciliation.
                unresolved=bool(held) or kw.get('status',source)=='uncertain' or (source=='judging' and kw.get('status')=='judge_unavailable')
                if row['requested']=='cancel' and held:
                    kw['status']='uncertain'
                    # Keep a finite passive verification schedule when the
                    # original round is being observed; never claim cancellation.
                    if source=='judging' or kw.get('next_at',0)<1e19:
                        kw['next_at']=max(time.time()+1,kw.get('next_at',time.time()+30)) if kw.get('next_at',0)<1e19 else time.time()+30
                if not (row['requested']=='cancel' and unresolved):
                    kw['previous']=kw.get('status','review')
                    kw['status']='cancelled' if row['requested']=='cancel' else 'paused'
                    if kw['status']=='paused' and kw['previous']=='uncertain':kw['worker_unconfirmed']=1
                    kw['requested']=''
                    if row['requested']=='cancel' and not str(kw.get('reason','')).startswith(('Worker turn stopped','Confirmed original Worker','Cancelled before')):
                        kw['reason']='Cancellation confirmed at a safe task boundary'
            if decision_event is not None:
                wake=validate_wake(decision_event)
                if wake and not json.loads(row['workflow']).get('controller'):
                    raise ValueError('scheduled check requires the original native controller')
                self._clear_wake(db,id,'wake_consumed' if row['wake_started_at'] is not None else 'wake_superseded')
                if wake and row['requested']!='cancel' and kw.get('status') in ('waiting','blocked','uncertain','paused'):
                    now=time.time()
                    kw.update(wake_id=uuid.uuid4().hex,wake_at=now+wake['delay_seconds'],wake_instruction=wake['instruction'],wake_started_at=None)
                    self._event(db,id,'wake_scheduled',json.dumps({'wake_id':kw['wake_id'],'wake_at':kw['wake_at'],'instruction':kw['wake_instruction']},ensure_ascii=False))
            elif kw.get('status') in ('complete','cancelled','queued') or (source=='uncertain' and kw.get('status')=='review' and kw.get('worker_unconfirmed')==0):
                self._clear_wake(db,id)
            if 'evidence' in kw:kw['evidence']=json.dumps(kw['evidence'],ensure_ascii=False)
            kw['updated']=time.time()
            db.execute('UPDATE tasks SET '+','.join(k+'=?' for k in kw)+' WHERE id=?',(*kw.values(),id))
            if decision_event is not None:self._event(db,id,'decision',json.dumps(decision_event,ensure_ascii=False))
            if watch_event is not None:self._event(db,id,'worker_watch',json.dumps(watch_event,ensure_ascii=False))
            if worker_failure_event is not None:self._event(db,id,'worker_dispatch_failure',json.dumps(worker_failure_event,ensure_ascii=False))
            if controller_interruption_event is not None:
                self._event(db,id,'controller_interrupted',json.dumps(controller_interruption_event,ensure_ascii=False))
                self._event(db,id,'controller_reset','Verified original main-control terminal failure; discard incomplete judgment, retain evidence.')
            if 'status' in kw and kw['status']!=source:self._task_notice(db,id,kw['status'],kw.get('reason',''))
            return True
    def notify(self,id,message):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            r=db.execute('SELECT status,previous,requested,worker_unconfirmed,workflow FROM tasks WHERE id=?',(id,)).fetchone()
            if not r or r['status'] in TERMINAL or r['requested']=='cancel':raise ValueError('task unavailable')
            self._event(db,id,'user_update',message)
            self._clear_wake(db,id)
            db.execute('UPDATE tasks SET updated=? WHERE id=?',(time.time(),id))
            if r['status']=='uncertain' and r['worker_unconfirmed']:
                db.execute("UPDATE tasks SET failures=0,next_at=0,updated=? WHERE id=?",(time.time(),id))
            elif r['status'] in ('waiting','blocked','judge_unavailable') or (r['status']=='queued' and json.loads(r['workflow']).get('controller')):
                db.execute("UPDATE tasks SET status='review',next_at=0,updated=? WHERE id=?",(time.time(),id))
            elif r['status']=='paused' and not r['worker_unconfirmed']:
                db.execute("UPDATE tasks SET previous='review' WHERE id=?",(id,))
    def control(self,id,action):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('SELECT status,previous,requested,worker_unconfirmed,wake_started_at FROM tasks WHERE id=?',(id,)).fetchone()
            if not r:raise KeyError(id)
            s=r['status']
            if action in ('pause','cancel'):
                if s in TERMINAL:return
                if r['requested']=='cancel':return
                if action=='cancel':self._clear_wake(db,id)
                if action=='cancel' and (s in ACTIVE or s=='uncertain' or r['worker_unconfirmed'] or (s=='paused' and r['previous']=='uncertain')):
                    new_status='uncertain' if s=='paused' or (r['worker_unconfirmed'] and s not in ACTIVE) else s
                    db.execute("UPDATE tasks SET requested='cancel',status=?,reason=?,next_at=0 WHERE id=?",(new_status,'Cancellation requested; waiting for Worker to end or verification of no in-flight work',id))
                elif s in ACTIVE:db.execute('UPDATE tasks SET requested=? WHERE id=?',(action,id))
                else:
                    db.execute('UPDATE tasks SET status=?,previous=?,worker_unconfirmed=? WHERE id=?',
                               ('paused' if action=='pause' else 'cancelled',s,1 if action=='pause' and s=='uncertain' else r['worker_unconfirmed'],id))
            elif action=='resume':
                if r['requested']=='cancel':raise ValueError('cancellation pending; verify actual in-flight work first')
                if r['requested']=='pause' and s in ACTIVE:
                    # Resume during the same live round revokes the pending pause;
                    # it cannot send another prompt or change the active session.
                    db.execute("UPDATE tasks SET requested='',updated=? WHERE id=?",(time.time(),id))
                    self._event(db,id,action,s);return
                if r['worker_unconfirmed']:
                    if s=='paused':
                        target='review' if r['wake_started_at'] is not None and r['previous'] in ('review','judge_unavailable') else 'uncertain'
                        db.execute("UPDATE tasks SET status=?,requested='',next_at=0 WHERE id=?",(target,id))
                        self._event(db,id,action,s);return
                    raise ValueError('Worker terminal state unconfirmed; use notify for new evidence or reconcile after verifying no in-flight work')
                if s=='paused':db.execute("UPDATE tasks SET status=?,requested='',next_at=0 WHERE id=?",(r['previous'] or 'review',id))
                elif s in ('waiting','blocked','judge_unavailable'):
                    if s in ('waiting','blocked'):self._clear_wake(db,id)
                    db.execute("UPDATE tasks SET status='review',next_at=0,failures=0 WHERE id=?",(id,))
                else:raise ValueError('cannot resume '+s+'; uncertain requires reconciliation')
            elif action=='reconcile':
                if s!='uncertain' and not (s=='judge_unavailable' and r['requested']=='cancel'):raise ValueError('only uncertain tasks can be reconciled')
                self._clear_wake(db,id)
                if r['requested']=='cancel':
                    db.execute("UPDATE tasks SET status='cancelled',requested='',worker_unconfirmed=0,next_at=0,reason='已人工核实无在途工作' WHERE id=?",(id,))
                else:db.execute("UPDATE tasks SET status='review',requested='',worker_unconfirmed=0,next_at=0 WHERE id=?",(id,))
            else:raise ValueError(action)
            self._event(db,id,action,s)
            after=db.execute('SELECT status FROM tasks WHERE id=?',(id,)).fetchone()['status']
            if after!=s:self._task_notice(db,id,after,action)
    def recover(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._recover_tasks(db)
    def _recover_tasks(self,db):
        # A preparation marker without a later admission proves no business
        # prompt was sent. Reusing a bound session is safe; a missing session
        # may hide interrupted native creation, so hand that back to the controller.
        for row in db.execute("SELECT id,session,attempts,prompt,requested,workflow FROM tasks WHERE status='running'").fetchall():
            marker=db.execute("SELECT kind FROM events WHERE task=? AND kind IN ('worker_preparing','dispatch') ORDER BY seq DESC LIMIT 1",(row['id'],)).fetchone()
            if not marker or marker['kind']!='worker_preparing':continue
            requested=row['requested']
            reason='进程中断前 Worker 指令尚未派发；恢复同一已绑定会话'
            status='queued'
            if not row['session']:
                status='review' if json.loads(row['workflow']).get('controller') else 'blocked'
                reason='Worker 指令尚未派发；原会话创建或绑定结果需要核实'
                self._event(db,row['id'],'worker_dispatch_failure',json.dumps({'instruction':row['prompt'],'error':reason,'attempts':row['attempts'],'delivery':'not_dispatched','stage':'preparation_interrupted'},ensure_ascii=False))
            previous=status
            if requested=='cancel':status='cancelled'
            elif requested=='pause':status='paused'
            db.execute("UPDATE tasks SET status=?,reason=?,requested='',previous=?,next_at=0,updated=? WHERE id=?",(status,reason,previous if status=='paused' else '',time.time(),row['id']))
            self._task_notice(db,row['id'],status,reason)
        # Pause is durable user intent, not a request to terminate an Agent.
        # Keep supervision paused and reconcile the exact turn on resume.
        db.execute("UPDATE tasks SET status='paused',previous='uncertain',worker_unconfirmed=1,reason='已保留暂停请求；原 Worker 终态未核实，恢复后先核实',requested='',next_at=0 WHERE status='running' AND requested='pause'")
        db.execute("UPDATE tasks SET status='uncertain',reason='worker dispatch interrupted; verify session before reconciliation',requested=CASE WHEN requested='cancel' THEN 'cancel' ELSE '' END WHERE status='running'")
        db.execute("UPDATE tasks SET status=CASE WHEN requested='cancel' THEN 'judge_unavailable' WHEN requested='pause' THEN 'paused' ELSE 'review' END,previous=CASE WHEN requested='pause' THEN 'review' ELSE previous END,next_at=CASE WHEN requested='cancel' THEN 1e20 ELSE next_at END,reason='judgment interrupted',requested=CASE WHEN requested='cancel' THEN 'cancel' ELSE '' END WHERE status='judging'")
