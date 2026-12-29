"""Workflow-neutral extension points. External workflow boards use local URLs and progress reports; no business adapter is built into the core."""
import json
from .workflow_interface import board_spec

_ADAPTERS={}

def adapter_for(workflow):
    return _ADAPTERS.get(board_spec(workflow)["kind"])

def registration_layout(state,project,workflow):
    return "task" if adapter_for(workflow) else None

def progress_report(store,task):
    """The outer dashboard only consumes a workflow-neutral optional count report."""
    from .workflow_interface import validate_progress
    adapter=adapter_for(task['workflow'])
    method=getattr(adapter,'progress',None)
    if method:
        try:
            r=method(store.path.parent,task)
            if r:return dict(r,counts=validate_progress(r['counts']))
        except (OSError,ValueError,TypeError,KeyError):return None
    try:
        with store.db() as db:
            row=db.execute("SELECT body,at FROM events WHERE task=? AND kind='workflow_progress' ORDER BY seq DESC LIMIT 1",(task['id'],)).fetchone()
        return {'counts':validate_progress(json.loads(row['body'])),'at':row['at']} if row else None
    except (OSError,ValueError,TypeError,KeyError):return None