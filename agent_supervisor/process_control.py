"""Safe lifecycle management using an OS lock and cooperative SQLite control, never PID killing."""
import contextlib,json,os,sys,time,uuid,subprocess
from pathlib import Path

class DaemonBusy(RuntimeError): pass
@contextlib.contextmanager
def daemon_lock(state):
    f=(state/'daemon.lock').open('a+b')
    try:
        if not f.seek(0,os.SEEK_END):f.write(b'0');f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        f.close();raise DaemonBusy('another supervisor already holds the state lock')
    try:yield
    finally:
        if os.name=='nt':
            f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:fcntl.flock(f,fcntl.LOCK_UN)
        f.close()

@contextlib.contextmanager
def startup_lock(state,wait=2):
    # A read-only status probe can momentarily own the OS lock just before
    # the newly spawned daemon acquires it. Retry only actual lock acquisition;
    # never run or register a daemon without holding the exclusive lock.
    deadline=time.monotonic()+max(0,wait)
    while True:
        stack=contextlib.ExitStack()
        try:stack.enter_context(daemon_lock(state))
        except DaemonBusy:
            stack.close()
            if time.monotonic()>=deadline:raise
            time.sleep(.05)
            continue
        with stack:yield
        return

def status(store):
    state=store.path.parent
    try:
        with daemon_lock(state):
            store.mark_daemon_lost()
            meta=store.daemon_info()
            phase='unexpected_exit' if meta and meta['phase'] in ('unexpected_exit','failed') else 'stopped'
            meta=meta or {}
            process=dict(meta,state=phase,lock_held=False)
    except DaemonBusy:
        meta=store.daemon_info() or {}
        phase=meta.get('phase')
        if phase in ('running','draining'):
            age=max(0,time.time()-meta['heartbeat'])
            limit=max(15,3*meta.get('interval',2)+5)
            phase='heartbeat_stale' if age>limit else phase
            process=dict(meta,state=phase,lock_held=True,heartbeat_age_seconds=round(age,2))
        else:
            process=dict(meta,state='starting_or_unmanaged',lock_held=True)
    tasks=[{k:t[k] for k in ('id','parent_id','family_id','task_kind','external_ref','project','goal','status','reason','attempts','judgments','updated','next_at')} for t in store.list()]
    counts={}
    for t in tasks:counts[t['status']]=counts.get(t['status'],0)+1
    return {'state_directory':str(state),'process':process,'counts':counts,'tasks':tasks}

def foreground(store,agents,interval,parallel,max_attempts,runtime_class):
    state=store.path.parent
    with startup_lock(state):
        store.mark_daemon_lost()
        instance=uuid.uuid4().hex
        store.register_daemon(instance,os.getpid(),interval,parallel,max_attempts)
        print('Supervisor running; stop via CLI. State:',state,flush=True)
        phase='stopped';reason='gracefully stopped'
        try:
            runtime_class(store,agents,max_attempts).serve(interval,parallel,heartbeat=lambda draining:store.daemon_heartbeat(instance,draining),should_stop=lambda:store.daemon_stop_requested(instance))
        except BaseException as e:
            phase='failed';reason=type(e).__name__;raise
        finally:store.finish_daemon(instance,phase,reason)

def start(store,root,interval=None,parallel=None,max_attempts=None,wait=10):
    current=status(store)
    if current['process'].get('lock_held'):return current
    old=current['process']
    interval=interval if interval is not None else old.get('interval',2)
    parallel=parallel if parallel is not None else old.get('parallel',4)
    max_attempts=max_attempts if max_attempts is not None else old.get('max_attempts',60)
    state=store.path.parent
    args=[sys.executable,'-B','-m','agent_supervisor','--state',str(state),'run','--interval',str(interval),'--parallel',str(parallel),'--max-attempts',str(max_attempts)]
    kw={'creationflags':subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
    with (state/'daemon.log').open('ab') as log:
        child=subprocess.Popen(args,cwd=str(root),stdin=subprocess.DEVNULL,stdout=log,stderr=log,**kw)
    deadline=time.monotonic()+max(1,wait)
    while time.monotonic()<deadline:
        # Wait on the persistent registration first. Continual lock probes
        # would compete with the new process itself on Windows.
        meta=store.daemon_info() or {}
        registered=meta.get('instance')!=old.get('instance') and meta.get('phase') in ('running','draining')
        exited=child.poll() is not None
        if registered or exited:
            s=status(store)
            if s['process']['state'] in ('running','draining'):return s
            if exited and not s['process'].get('lock_held'):raise RuntimeError('daemon failed to start; inspect daemon.log')
        time.sleep(.1)
    s=status(store);s['note']='startup not yet confirmed';return s

def stop(store,wait=20):
    cur=status(store);p=cur['process']
    if not p.get('lock_held'):return cur
    if not p.get('instance') or p['state']=='starting_or_unmanaged':
        cur['note']='旧版或尚未确认身份的进程，不会误杀；请等待启动完成或在原终端停止旧版。';return cur
    store.request_daemon_stop(p['instance'])
    deadline=time.monotonic()+max(0,wait)
    while time.monotonic()<deadline:
        cur=status(store)
        if not cur['process'].get('lock_held'):return cur
        if cur['process'].get('instance')!=p['instance']:
            cur['note']='已检测到另一个启动实例，未停止新实例';return cur
        time.sleep(.15)
    cur=status(store);cur['note']='已请求停止，等待在途工作安全结束；不强制杀进程。';return cur

def restart(store,root,wait=20):
    result=stop(store,wait)
    if result['process'].get('lock_held'):
        result['note']=(result.get('note','')+'；旧实例尚未退出，尚未重启，待停止后再启动。').lstrip('；')
        return result
    return start(store,root,wait=wait)
def watch(store,process_only=False,timeout=0,interval=1):
    from time import monotonic
    last=store.notifications(0)
    seq=last[-1]['seq'] if last else 0
    deadline=monotonic()+timeout if timeout>0 else None
    initial=status(store)['process'].get('instance')
    while True:
        s=status(store);phase=s['process']['state']
        notices=store.notifications(seq)
        if initial and s['process'].get('instance')!=initial:
            s['watch_reason']='process_instance_changed';s['notifications']=notices;return s
        if phase in ('stopped','unexpected_exit','heartbeat_stale','starting_or_unmanaged'):
            s['watch_reason']='process_'+phase;s['notifications']=notices;return s
        if not process_only and notices:
            s['watch_reason']='new_notification';s['notifications']=notices;return s
        if deadline is not None and monotonic()>=deadline:
            s['watch_reason']='timeout';s['notifications']=notices;return s
        time.sleep(max(.25,interval))
