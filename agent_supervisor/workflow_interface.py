"""Versioned, workflow-neutral status and board presentation contract."""
import re
from urllib.parse import urlsplit

VERSION=1
ACTIONS={"continue":"queued","wait":"waiting","blocked":"blocked","complete":"complete"}
REPORT_LIMITS={"summary":120,"handled":240,"next_step":240}
STATE_SUMMARY={
    "queued":"等待下一轮执行","running":"执行者正在处理任务","review":"等待监督判断",
    "judging":"监督者正在判断任务状态","waiting":"等待外部条件","blocked":"任务卡住，需要解除阻碍",
    "judge_unavailable":"监督者暂时不可用","uncertain":"需要核实执行结果",
    "paused":"任务已暂停","complete":"任务已完成","cancelled":"任务已取消",
}

def validate_manifest(w):
    if w.get("execution_policy", "normal") not in ("normal", "no-external-communication"):
        raise ValueError("unknown execution_policy")
    if "interface_version" not in w:
        if "dashboard" in w:raise ValueError("dashboard requires interface_version")
        return
    if type(w["interface_version"]) is not int or w["interface_version"]!=VERSION:
        raise ValueError("unsupported workflow interface version")
    spec=w.get("dashboard")
    if not isinstance(spec,dict):raise ValueError("dashboard declaration required (kind none is allowed)")
    kind=spec.get("kind")
    if kind=="none":
        if set(spec)!={"kind"}:raise ValueError("invalid dashboard fields")
    elif kind=="local-url":
        if set(spec)!={"kind","url"} or not isinstance(spec["url"],str):raise ValueError("dashboard URL required")
        url=spec["url"]
        if len(url)>500 or url.count("{task_id}")!=1 or re.search(r"[{}\s\\]",url.replace("{task_id}","")):
            raise ValueError("dashboard URL must contain exactly one {task_id} placeholder")
        try:
            u=urlsplit(url.replace("{task_id}","testid"))
            if u.scheme!="http" or u.hostname not in ("localhost","127.0.0.1","::1") or not u.port or u.username or u.password:
                raise ValueError()
        except ValueError:raise ValueError("dashboard URL must be a loopback HTTP URL with explicit port")
    else:raise ValueError("unknown dashboard kind")
    if w.get("board_file"):
        raise ValueError("board_file is not supported; declare a workflow-owned local URL")

def board_spec(w):
    # Snapshots predating v1 remain readable. Never infer an app from stages.
    if "interface_version" in w:
        validate_manifest(w)
        return dict(w["dashboard"])
    return {"kind":"none"}

def board_url(w,task_id):
    if not isinstance(task_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",task_id):
        raise ValueError("invalid task id")
    spec=board_spec(w)
    if spec["kind"]=="local-url":return spec["url"].replace("{task_id}",task_id)
    return None

def validate_report(report):
    if not isinstance(report,dict) or set(report)!=set(REPORT_LIMITS):
        raise ValueError("status_report requires summary, handled, next_step")
    result={}
    for key,limit in REPORT_LIMITS.items():
        v=report[key]
        if not isinstance(v,str) or len(v.strip())>limit or (key=="summary" and not v.strip()):
            raise ValueError("invalid status_report."+key)
        result[key]=v.strip()
    return result

def status_report(task,decision=None):
    # Runtime status is authoritative. A previous report never overrides it.
    state=task["status"]
    reason=task.get("reason") or ""
    matched=isinstance(decision,dict) and ACTIONS.get(decision.get("action"))==state and decision.get("reason")==reason
    if matched:
        try:return dict(validate_report(decision.get("status_report")),reason=reason,source="workflow")
        except ValueError:pass
    if state in ("running","judging","review","queued","paused","cancelled"):
        reason=""  # old blocker may remain in runtime storage after resume
    return {"summary":STATE_SUMMARY.get(state,state),"reason":reason,"handled":"","next_step":"","source":"runtime"}

# Optional workflow-owned progress counts; they never determine task lifecycle.
def validate_progress(counts):
    required={'done','doing','todo','blocked'}
    if not isinstance(counts,dict) or not required<=set(counts)<=required|{'cancelled'}:
        raise ValueError('progress requires done, doing, todo, blocked; cancelled optional')
    if any(type(v) is not int or not 0<=v<=1000000 for v in counts.values()):
        raise ValueError('progress counts must be non-negative integers')
    return dict(counts,cancelled=counts.get('cancelled',0))
