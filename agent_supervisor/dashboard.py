"""Local generic task board; controls use the same persistent process APIs as CLI."""
import html
import hmac
import secrets
import threading
import time
import json, os, sys, socket, subprocess, re
from urllib import request, error
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from . import process_control as pc
from .state import TERMINAL
from .workflow_interface import board_url, status_report

ROOT = Path(__file__).resolve().parents[1]
_LAUNCHED_DASHBOARDS={}

def e(value):
    return html.escape(str(value), quote=True)

def stamp(value):
    if not value:
        return '—'
    try:
        return datetime.fromtimestamp(value).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, OverflowError, OSError):
        return '需人工处理'  # permanent backoff

def duration(seconds):
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f'{hours}h {minutes:02d}m {secs:02d}s'

STATUS = {
    'queued':'待执行', 'running':'执行中', 'review':'待监督判断', 'judging':'判断中',
    'waiting':'等待', 'blocked':'卡住', 'judge_unavailable':'监督不可用',
    'uncertain':'执行结果待核实', 'paused':'已暂停', 'complete':'已完成',
    'cancelled':'已取消',
}
PROCESS = {
    'running':'运行中', 'draining':'等待在途轮次结束', 'stopped':'已停止',
    'unexpected_exit':'异常退出', 'heartbeat_stale':'心跳超时',
    'starting_or_unmanaged':'启动中或身份未确认',
}

def label(mapping, value):
    return f'{mapping.get(value,value)} ({value})'

def task_title(goal,workflow=None):
    custom=workflow.get('task_title') if isinstance(workflow,dict) else None
    if isinstance(custom,str) and custom.strip():
        text=' '.join(custom.split())
        return text if len(text)<=72 else text[:71].rstrip()+'…'
    text=' '.join(str(goal or '').split())
    match=re.search(r'【[^】]+】[^，。；]{2,100}?(?:-前端|-后端)',text)
    if match:
        text=match.group(0)
    else:
        text=re.split(r'[。；;]',text,maxsplit=1)[0].strip() or text
        text=re.sub(r'^完成\s+requirements\.md\s+中\s+','',text)
    return text if len(text)<=72 else text[:71].rstrip()+'…'


def pill(mapping, value):
    return f'<span class="status-pill status-{e(value)}">{e(mapping.get(value,value))}</span>'


def form(token, action, title, task='', disabled=False, confirm=None):
    attr = (' onsubmit="return confirm(\'' + e(confirm) + '\')"' if confirm else '')
    return (f'<form method="post" action="/control"{attr}>'
            f'<input type="hidden" name="token" value="{e(token)}">'
            f'<input type="hidden" name="action" value="{e(action)}">'
            f'<input type="hidden" name="task" value="{e(task)}">'
            f'<button class="control-{e(action)}" type="submit"{" disabled" if disabled else ""}>{e(title)}</button></form>')

def process_detail(p):
    age = duration(p['heartbeat_age_seconds']) if 'heartbeat_age_seconds' in p else '—'
    parts = [
        ('进程状态',label(PROCESS,p['state'])), ('PID',p.get('pid') or '—'),
        ('运行实例',p.get('instance') or '—'), ('最后心跳',stamp(p.get('heartbeat'))),
        ('心跳距今',age), ('启动时间',stamp(p.get('started'))),
        ('检查间隔 / 并发',f"{p.get('interval','—')}s / {p.get('parallel','—')}"),
        ('停止已请求','是' if p.get('stop_requested') else '否'),
        ('进程原因',p.get('reason') or '—'),
    ]
    return '<dl>'+''.join(f'<dt>{e(k)}</dt><dd>{e(v)}</dd>' for k,v in parts)+'</dl>'

def process_buttons(token, p):
    unknown = p['state']=='starting_or_unmanaged'
    return ('<div class="actions">'
            +form(token,'stop','停止共享进程',disabled=not p.get('lock_held') or unknown,
                  confirm='停止此监督进程会暂停其所有任务的后续派发，等待当前轮次安全结束。确认停止？')
            +form(token,'restart','重启共享进程',disabled=unknown,
                  confirm='重启此监督进程会影响其所有任务，但保留任务记录。确认重启？')
            +'</div>')

def detail_rows(values):
    return '<dl class="task-facts">'+''.join(f'<dt>{e(k)}</dt><dd>{e(v)}</dd>' for k,v in values)+'</dl>'

def reason_block(report, key, caption="状态原因"):
    reason=report['reason']
    if not reason:return ''
    short=reason if len(reason)<=150 else reason[:149].rstrip()+'…'
    full=(f'<details class="reason-full" id="{key}-reason"><summary>查看完整原因</summary><p>{e(reason)}</p></details>' if len(reason)>150 else '')
    return f'<div class="reason-block"><span class="fact-caption">{e(caption)}</span><p>{e(short)}</p>{full}</div>'


# Shared family summary and workflow-board projection use the same
# membership rules. A task waiting to run/judge or deliberately paused is not
# a blocker; unresolved execution or supervision errors still are.
FAMILY_BUCKETS={
    'complete':'done',
    'running':'doing','judging':'doing',
    'queued':'todo','review':'todo','waiting':'todo','paused':'todo',
    'blocked':'blocked','uncertain':'blocked','judge_unavailable':'blocked',
    'cancelled':'cancelled',
}
FAMILY_LABELS={'done':'已完成','doing':'进行中','todo':'等待','blocked':'卡住','cancelled':'已取消'}

def followup_bucket(status):
    return FAMILY_BUCKETS.get(status,'blocked')

def followup_counts(children):
    counts={key:0 for key in FAMILY_LABELS}
    for t in children:counts[followup_bucket(t['status'])]+=1
    return counts

def family_count_chips(children):
    return ''.join(
        f'<span class="family-count family-count-{e(kind)}"><span class="family-count-label">{e(FAMILY_LABELS[kind])}</span><b>{count}</b></span>'
        for kind,count in followup_counts(children).items() if kind!='cancelled' or count
    )


def work_progress_strip(report):
    if report is None:return ''
    counts=report['counts']
    chips=''.join(f'<span class="family-count family-count-{e(k)}"><span class="family-count-label">{e(FAMILY_LABELS[k])}</span><b>{counts[k]}</b></span>' for k in FAMILY_LABELS if k!='cancelled' or counts[k])
    return f'<div class="progress-count-row work-progress"><span class="supervision-caption">工作条目</span>{chips}<span class="supervision-last">更新 {e(stamp(report.get("at")))}</span></div>'

def connection_history(events):
    """Project transport facts only, not guessed work stoppages or downtime."""
    labels={
        'worker_error':'执行会话连接异常',
        'worker_observation_error':'执行会话核对失败',
        'worker_recovered':'执行会话恢复核对',
        'controller_error':'主控连接异常',
        'controller_recovered':'主控连接恢复',
        'judge_error':'监督判断异常',
        'judge_recovered':'监督判断恢复',
    }
    records=[]
    controller_pending=False
    judge_pending=False
    for event in events:
        kind=event.get('kind')
        if kind=='controller_error':controller_pending=True
        if kind=='judge_error':judge_pending=True
        title=labels.get(kind)
        if kind=='controller_result' and (controller_pending or judge_pending):
            title='收到主控判断回执'
            controller_pending=False
            judge_pending=False
        elif kind=='decision' and judge_pending:
            title='收到监督判断回执'
            judge_pending=False
        if kind=='controller_recovered':controller_pending=False
        if kind=='judge_recovered':judge_pending=False
        if title:
            records.append({'kind':kind,'at':event['at'],'title':title,
                            'detail':str(event.get('body') or '')[:400] if kind in labels else ''})
    return records

def connection_history_html(events):
    rows=connection_history(events)
    if not rows:return ''
    lines=''.join(f'<li><strong>{e(stamp(row["at"]))} · {e(row["title"])}</strong>'
                  +(f'<p>{e(row["detail"])}</p>' if row['detail'] else '')+'</li>' for row in rows)
    return ('<details class="connection-records"><summary>连接异常与恢复记录</summary>'
            '<p>仅记录连接与回执，不代表执行已停止，不计为停工时长。</p><ul>'+lines+'</ul></details>')

def summary_hold(report,state):
    if state not in ('blocked','waiting','judge_unavailable','uncertain'):return ''
    step=('<span>下一步：'+e(report['next_step'])+'</span>') if report.get('next_step') else ''
    reason=('<span>原因：'+e(report['reason'])+'</span>') if report.get('reason') else ''
    return ('<span class="summary-hold"><strong>'+e(report['summary'])+'</strong>'+reason+step+'</span>')

def controller_observation(task,events):
    """Project last verified main-controller action, not current desktop activity."""
    if not task.get('workflow',{}).get('controller'):
        return '未绑定原主控（后台监督模式）','尚未核实'
    pending=None;label='主控状态尚未核实';checked=None
    for event in events or ():
        kind=event.get('kind');at=event.get('at');body=event.get('body','')
        if kind in ('controller_dispatch','controller_report','controller_result'):
            try:detail=json.loads(body) if isinstance(body,str) else body
            except (ValueError,TypeError):continue
            if not isinstance(detail,dict) or not detail.get('request_id'):continue
            if kind=='controller_dispatch':
                pending=detail['request_id'];label='主控已派发，等待实际回执';checked=None
            elif detail['request_id']==pending:
                if kind=='controller_report':label='主控已提交判断，终态待核实'
                else:
                    stop=(detail.get('result') or {}).get('stopReason')
                    if stop in ('end_turn','cancelled','failed','interrupted','max_tokens','max_turn_requests','refusal'):
                        label='主控本轮已结束，回执已记录' if stop=='end_turn' else '主控本轮已停止，回执已记录'
                        pending=None;checked=at
                    else:label='主控原回执终态待核实';checked=at
        elif kind=='controller_receipt_unknown' and pending is not None and body==pending:
            if label!='主控已提交判断，终态待核实':label='主控已派发，原回执状态未知'
            checked=at
        elif kind=='controller_surface_unknown' and pending is None:
            label='主控状态未知，尚未派发';checked=at
        elif kind=='controller_wait' and isinstance(body,str):
            if pending and '仍在处理已派发判断' in body:
                label='最近核实主控仍在处理该轮';checked=at
            elif pending and ('真实终态回执' in body or '当前终态未核实' in body):
                label='主控已提交判断，终态待核实' if '已收到' in body else '主控已派发，原回执状态未知';checked=at
            elif not pending and '正在处理其他消息或等待回答' in body:
                label='最近核实主控忙碌，尚未派发';checked=at
            elif not pending and '终态尚未持久化' in body:
                label='主控状态未知，原回执未持久化';checked=at
        elif kind=='controller_reset':
            pending=None
            if checked is None:label='主控状态尚未核实'
    return label,stamp(checked) if checked else '尚未核实'


def scheduled_wake_view(task,process,now):
    """One persisted main-controller check, independent of worker receipt polling."""
    status=task.get('status');wake_id=task.get('wake_id');at=task.get('wake_at')
    instruction=task.get('wake_instruction');started=task.get('wake_started_at')
    if status in TERMINAL or task.get('requested')=='cancel':return None
    if not isinstance(wake_id,str) or not wake_id or type(at) not in (int,float) or not 0<at<1e19:
        return None
    if not isinstance(instruction,str) or not instruction.strip() or stamp(at)=='需人工处理':return None
    if started is not None and (type(started) not in (int,float) or not 0<started<1e19 or stamp(started)=='需人工处理'):
        return None
    if status=='paused' or task.get('requested')=='pause':
        state,label='paused','已保留，暂停核查'
    elif started is not None:
        state,label='inflight','已进入核查流程，等待主控结果'
    elif at<=now:
        state,label='due','已到期，等待监督调度'
    else:
        state,label='scheduled','等待计划时间'
    if state!='paused' and (process.get('state')!='running' or process.get('stop_requested')):
        label+='（监督未在正常调度）'
    return {'state':state,'label':label,'time':stamp(at),'started':stamp(started) if started is not None else '',
            'instruction':instruction}


def scheduled_wake_strip(wake):
    if not wake:return ''
    instruction=' '.join(wake['instruction'].split())
    short=instruction if len(instruction)<=120 else instruction[:119].rstrip()+'…（展开看完整指令）'
    return (f'<span class="supervision-row"><strong>计划核查：</strong>{e(wake["label"])} · {e(wake["time"])}'
            f' · {e(short)}</span>')


def scheduled_wake_details(wake):
    if not wake:return ''
    return (f'<div><span class="fact-caption">计划核查</span><p>{e(wake["label"])} · 计划时间 {e(wake["time"])}</p>'
            +(f'<p>进入核查流程：{e(wake["started"])}</p>' if wake['started'] else '')
            +f'<p class="scheduled-wake-instruction">核查指令：{e(wake["instruction"])}</p></div>')


def supervision_view(task,process,last,now=None,worker=None,judge=None,watch=None,events=None):
    """Generic runtime projection; never infer workflow progress or model activity."""
    now=time.time() if now is None else now
    status=task['status'];phase=process.get('state','stopped')
    next_at=task.get('next_at') or 0
    labels={
        'running':('执行轮次中','active','等待 Worker 返回实际结果，随后才调用监督 AI 判断。'),
        'judging':('AI 判断中','active','等待当前监督判断结果，之后才决定是否继续执行。'),
        'queued':('待派发','pending','等待可用并发位置，尚未调用 Worker。'),
        'review':('待监督判断','pending','等待可用并发位置，之后调用监督 AI 判断。'),
        'waiting':('等待外部条件','hold','条件满足后通知或恢复本任务；不会反复调用 AI。'),
        'blocked':('等待解除卡点','hold','解除状态原因中的阻碍后通知或恢复本任务；不会反复调用 AI。'),
        'uncertain':('待人工核实','warning','先核实原执行会话无在途指令及真实结果，再执行协调恢复；不会自动重发。'),
        'paused':('监督已暂停','stopped','用户明确恢复本任务后才继续，不自动派发。'),
        'complete':('监督已结束','stopped','已完成，不再派发或判断。'),
        'cancelled':('监督已结束','stopped','已取消，不再派发或判断。'),
    }
    label,tone,condition=labels.get(status,('状态待核实','warning','核对真实任务状态。'))
    if task.get('workflow',{}).get('controller'):
        if status=='review':
            reason=task.get('reason') or ''
            if any(x in reason for x in ('等待已派发原主控','已收到原主控的结构化判断','原主控回执暂时无法读取','原主控连接中断','仍在处理已派发判断','原主控会话仍有在途工作')):
                label,tone,condition='等待原主控回执','pending',reason
            else:label,tone,condition='待唤醒原主控','pending',reason or 'Worker 回合已结束，等待原主控会话空闲后唤醒。'
        elif status=='judging':
            label,tone,condition='原主控判断中','active','已进入判断流程，等待原主控的实际回执。'
    worker_label='尚未确认 Worker 状态'
    if worker:
        worker_label={
            'dispatch':'已派发，等待回复','worker_result':'本轮已结束，回执已收到',
            'worker_error':'连接中断，实际状态待核对','worker_dispatch_failure':'本轮指令未派发，交原主控处理',
            'worker_observation_error':'连接核对失败',
        }.get(worker.get('kind'),'状态待核实')
        if worker.get('kind')=='worker_observation':
            observed=worker.get('status');terminal=worker.get('terminal_confirmed')
            worker_label={'running':'最近核实正在执行','input_required':'最近核实等待审批或回答','idle':'最近核实已空闲，原回执待确认','complete':'核实原回合已结束，回执未确认','cancelled':'核实原回合已取消，回执未确认','unknown':'执行状态未知，原回执待核实','unrecoverable':'原回执无法核实'}.get(observed,'状态待核实')
            if terminal is True and observed in ('complete','cancelled'):
                worker_label='原回合已取消，回执已确认' if observed=='cancelled' else '原回合已结束，回执已确认'
            reason=str(worker.get('reason','')).lower()
            if observed=='unknown' and not reason:
                # Legacy observations omitted the reason; use the same later
                # observation-specific recorded evidence, never a heartbeat.
                for ev in reversed(events or []):
                    if ev.get('at',0)<worker.get('at',0):break
                    if ev.get('kind')=='worker_unknown_supervision':
                        reason=str(ev.get('body','')).lower();break
            if observed=='unknown' and ('not durably persisted' in reason or '未持久化' in reason):
                worker_label='执行状态未知，原回执未持久化'
    if status=='uncertain' and task.get('workflow',{}).get('worker_surface') in ('native-create','native-existing'):
        if worker and worker.get('kind')=='worker_observation' and worker.get('status')=='running':
            label,tone,condition='Worker 正在执行（恢复连接）','active','自动核对原回合，等待结束后交给监督 Agent，不重新派发。'
        elif worker and worker.get('kind')=='worker_observation' and worker.get('status')=='input_required':
            label,tone,condition='Worker 等待你的处理','hold','打开该 Worker 会话，处理当前审批或问题；完成后自动继续核对。'
        elif next_at<1e19:
            label,tone,condition='正在核对原 Worker','pending','自动读取原会话状态和回执，确认后交给监督 Agent 判断。'
        else:
            label,tone,condition='无法核实 Worker','warning','检查原 Agent 是否在线、目标工程和会话是否可访问。确认原会话没有在途任务后，在主控明确要求恢复核对或协调本任务。不会重发原指令。'
    if status=='judge_unavailable':
        if next_at>=1e19:
            label,tone,condition='监督需人工恢复','warning','监督 Agent 不可用，先解除错误并恢复任务，不自动调用模型。'
        elif next_at>now:
            label,tone,condition='监督重试等待','hold','到达 '+stamp(next_at)+' 后且有并发位置时，自动重试监督判断。'
        else:
            label,tone,condition='待监督重试','pending','等待可用并发位置，自动重试监督判断。'
    elif status=='queued' and next_at>now:
        label,tone,condition='派发重试等待','hold','到达 '+stamp(next_at)+' 后且有并发位置时，才重试派发。'
    if status not in ('paused','complete','cancelled'):
        if phase=='heartbeat_stale':
            label,tone,condition='监督心跳异常','warning','监督进程心跳超时，当前轮次是否仍在执行需核实，不把记录状态当实时状态。'
        elif phase not in ('running','draining'):
            label,tone,condition='监督进程未确认运行','warning','先核实共享进程状态，再检查任务是否可恢复；不会假称正在判断。'
        elif (phase=='draining' or process.get('stop_requested')) and status not in ('running','judging'):
            label,tone,condition='等待共享进程停止','hold','停止已请求，不再派发新轮次；需要继续时启动共享进程。'
        elif task.get('requested') in ('pause','cancel') and status in ('running','judging'):
            label,tone,condition=('轮次结束后暂停' if task['requested']=='pause' else '轮次结束后取消'),'hold','当前轮次仍需正常返回并保存结果，之后执行已请求的操作。'
    if task.get('worker_unconfirmed') and status not in ('cancelled','complete'):
        if status in ('review','judging'):
            label,tone,condition='原主控核实 Worker','pending','当前执行回合终态未核实；交原主控判断，保留工程与会话占用，不重新派发。'
        elif status=='paused':
            label,tone,condition='监督已暂停，原回合待核实','hold','已停止后续派发；原 Worker 是否结束尚未确认，恢复后先核实同一回合。'
        elif status=='uncertain' and next_at>=1e19:
            label,tone,condition='等待新证据或人工核实','warning','原主控已判断或无法继续核实；需新证据或确认原 Worker 无在途工作，不重复唤醒或派发。'
    watching=(status=='uncertain' and bool(task.get('worker_unconfirmed')) and isinstance(watch,dict)
              and watch.get('mode')=='wait' and 0<next_at<1e19 and phase=='running'
              and not process.get('stop_requested') and task.get('requested')!='cancel')
    if watching:
        observed=worker.get('status') if worker and worker.get('kind')=='worker_observation' else None
        if observed=='running':
            label,tone,condition='等待执行回合结束','pending','持续低频核实原回合终态；不重新派发，不反复唤醒主控。'
        elif observed=='input_required':
            label,tone,condition='等待执行会话处理','hold','持续核实原回合状态；处理原会话审批或回答后继续，不重新派发。'
        else:
            label,tone,condition='持续核实执行回执','pending','持续低频核实原回合状态及终态回执；尚未确认，不重新派发，不反复唤醒主控。'
    if task.get('requested')=='cancel':
        if status=='uncertain' or status=='judge_unavailable' or phase not in ('running','draining'):
            label,tone,condition='取消待核实','warning','尚未确认实际会话停止，保留工程和会话占用，不派发新轮次；核实无在途工作后再确认取消。'
        elif '不支持主动停止' in (task.get('reason') or '') or '未能主动停止' in (task.get('reason') or ''):
            label,tone,condition='等待本轮结束（不能主动停止）','hold',task['reason']
        else:
            label,tone,condition='取消已请求，等待停止','hold','只有收到当前轮次实际停止回执后才标记取消并解除占用。'
    result='尚无判断结果'
    if last:
        result=stamp(last.get('at'))
        if last.get('kind')=='judge_error':result+=' · 判断失败'
    judge_status=''
    if status=='judging':
        elapsed=duration(max(0,now-(task.get('updated') or now)))
        judge_status='本轮已等待 '+elapsed
        if judge and judge.get('at',0)>=(task.get('updated') or 0):
            kind=judge.get('kind')
            detail=judge.get('detail') or {}
            if kind=='decision_raw':activity='初步判断已返回，等待最终核实'
            elif kind=='completion_review_raw':activity='最终核实结果已返回，等待处理'
            elif kind=='decision_format_retry':activity='正在重新核对判断格式'
            elif kind=='controller_dispatch':activity='已唤醒原主控会话（等待回执）'
            elif kind=='judge_dispatch':activity='已调用最终复核 Agent' if detail.get('kind')=='completion_review_raw' else '已调用监督 Agent'
            elif kind=='judge_activity':activity='监督 Agent 报告实际活动'
            else:activity='本轮有记录'
            judge_status+=' · '+activity+'（'+stamp(judge['at'])+'）'
        else:judge_status+=' · 尚未收到模型活动回执'
    worker_checked='尚未核实'
    if worker and worker.get('kind') in ('worker_observation','worker_observation_error','worker_result','worker_error'):
        worker_checked=stamp(worker.get('checked_at') or worker.get('confirmed_at') or worker.get('at'))
    controller_label,controller_checked=controller_observation(task,events)
    next_check=''
    if status in ('uncertain','review','judge_unavailable') and 0<next_at<1e19:
        # next_at is persisted scheduling, never a derived heartbeat deadline.
        next_check=stamp(next_at)
        if next_at<=now:next_check+='（已到调度时间）'
        if phase!='running' or process.get('stop_requested'):next_check+='（监督未在正常调度）'
    return {'label':label,'tone':tone,'condition':condition,'last_judgment':result,
            'worker_label':worker_label,'worker_checked':worker_checked,'controller_label':controller_label,
            'controller_checked':controller_checked,'next_check':next_check,'judge_status':judge_status,
            'scheduled_wake':scheduled_wake_view(task,process,now)}

def supervision_strip(view):
    return (f'<div class="supervision-strip"><span class="supervision-caption">监督状态</span>'
            f'<span class="supervision-badge supervision-{e(view["tone"])}">{e(view["label"])}</span>'
            f'<span class="supervision-last">最近监督判断：{e(view["last_judgment"])}</span>'
            f'<span class="supervision-row">执行会话：{e(view["worker_label"])} · 最近核查 {e(view["worker_checked"])}</span>'
            f'<span class="supervision-row">主控会话：{e(view["controller_label"])} · 最近核查 {e(view["controller_checked"])}</span>'
            f'<span class="supervision-row">监督下一步：{e(view["condition"])}</span>'
            +(f'<span class="supervision-row">下次核查：{e(view["next_check"])}</span>' if view.get("next_check") else '')
            +scheduled_wake_strip(view.get('scheduled_wake'))
            +(f'<span class="supervision-last">判断进展：{e(view["judge_status"])}</span>' if view.get("judge_status") else '')+'</div>')

def supervision_details(view):
    return (f'<div class="supervision-overview"><span class="fact-caption">监督状态（与任务进度独立）</span>'
            f'<p class="supervision-badge supervision-{e(view["tone"])}">{e(view["label"])}</p>'
            f'<div><span class="fact-caption">最近监督判断</span><strong>{e(view["last_judgment"])}</strong></div>'
            f'<div><span class="fact-caption">执行会话最近核实</span><p>{e(view["worker_label"])} · {e(view["worker_checked"])}</p></div>'
            f'<div><span class="fact-caption">主控会话最近核实</span><p>{e(view["controller_label"])} · {e(view["controller_checked"])}</p></div>'
            f'<div><span class="fact-caption">继续条件 / 监督下一步</span><p>{e(view["condition"])}</p></div>'
            +(f'<div><span class="fact-caption">下次核查</span><p>{e(view["next_check"])}</p></div>' if view.get("next_check") else '')+scheduled_wake_details(view.get('scheduled_wake'))+'</div>')

def launch_failure_card(row):
    """An attempt record shares task-list layout, but is not a registered task."""
    title=task_title(row['goal'])
    return (f'<article class="task-card launch-attempt"><details class="task-detail" id="launch-{e(row["id"])}">'
            f'<summary><span class="task-heading"><span class="task-title">{e(title)}</span>'
            f'<span class="status-pill status-blocked">未启动</span></span>'
            f'<span class="task-meta">{e(row["workflow"])} · 尝试启动 {e(stamp(row["at"]))} · 未登记任务</span>'
            '<span class="detail-hint">详情</span></summary>'
            f'<div class="detail-body"><div class="status-overview"><h3>启动未成功</h3>'
            f'<span class="fact-caption">未启动原因</span><p>{e(row["reason"])}</p></div>'
            f'<p class="technical">工程：{e(row["project"])}；该记录不占任务数量及执行名额。</p>'
            '</div></details></article>')

def render(store, token, notice=''):
    snapshot=pc.status(store)
    p=snapshot['process']
    now=time.time()
    cards={}
    tasks=store.list()
    families={}
    for t in tasks:families.setdefault(t['family_id'],[]).append(t)
    for t in tasks:
        stages=t['workflow']['stages']
        evidence=t['evidence']
        rows=[]
        for stage in stages:
            value=evidence.get(stage['id'])
            rows.append(f'<li><b>{e("已记录证据" if value else "待核实")}</b> · '
                        f'{e(stage.get("name") or stage["id"])}：{e(stage.get("description",""))}'
                        +(f'<p class="evidence">{e(value[:1500])}</p>' if value else '')+'</li>')
        recent=store.events(t['id'],8)
        updated=max(t['updated'],recent[-1]['at'] if recent else 0)
        elapsed=duration((updated if t['status'] in TERMINAL else now)-t['created'])
        event_rows=''.join(f'<li>{e(stamp(x["at"]))} · {e(x["kind"])}：{e(x["body"][:400])}</li>' for x in recent)
        pause_disabled=t['status'] in TERMINAL or t['status']=='paused' or bool(t['requested'])
        resume_disabled=t['status'] not in ('paused','waiting','blocked','judge_unavailable') or t['requested']=='cancel'
        counts=f'{len([s for s in stages if evidence.get(s["id"])])}/{len(stages)}'
        controls=(form(token,'pause','暂停本任务',t['id'],pause_disabled)
                  +form(token,'resume','恢复本任务',t['id'],resume_disabled)
                  +form(token,'cancel','取消本任务',t['id'],t['status'] in TERMINAL or t['requested']=='cancel'))
        warning='（当前轮次结束后暂停）' if t['requested']=='pause' else ''
        url=board_url(t['workflow'],t['id'])
        workflow_board=(f'<a class="board-link" href="{e(url)}">任务看板 <span aria-hidden="true">↗</span></a>' if url else '<span class="no-board">无独立任务看板</span>')
        history_note='<p class="archive-note">历史归档：保留原状态，未按新版验收复核。</p>' if t['workflow'].get('archived_from') else ''
        task_key=f'task-{e(t["id"])}'
        archive_tag=' · 历史归档' if t['workflow'].get('archived_from') else ''
        task_name=task_title(t['goal'],t.get('workflow'))
        status=pill(STATUS,t['status'])
        kind={'bug':'Bug','change':'需求变更','followup':'后续任务'}.get(t['task_kind'],'')
        kind_badge=f'<span class="kind-badge">{e(kind)}</span>' if kind else ''
        report=status_report(t,store.latest_decision(t['id']))
        events=store.events(t['id'],5000)
        if len(events)>=5000 and t['workflow'].get('controller'):
            extra=store.controller_history_events(t['id'])
            keyed={x['seq']:x for x in [*extra,*events]}
            events=[keyed[k] for k in sorted(keyed)]
        watch=getattr(store,'latest_worker_watch',lambda _id:None)(t['id'])
        view=supervision_view(t,p,store.latest_supervision_result(t['id']),now=now,worker=store.latest_worker_activity(t['id']),judge=store.latest_judge_activity(t['id']),watch=watch,events=events)
        from .workflow_adapters import progress_report
        work_progress=work_progress_strip(progress_report(store,t))
        previous_worker_decision=t['status']=='uncertain' and bool(t.get('worker_unconfirmed'))
        # A previous controller decision about an unresolved Worker is not a
        # live observation. Show current verification at the top; preserve its
        # original reason in the expanded historical context.
        current_summary=view['label'] if previous_worker_decision else report['summary']
        hold=summary_hold(dict(report,summary=current_summary,reason='',next_step='') if previous_worker_decision else report,t['status'])
        reason_caption='上次监督记录' if previous_worker_decision else '状态原因'
        connections=connection_history_html(events)
        actions_info=''.join(f'<div class="status-part"><span class="fact-caption">{title}</span><p>{e(report[field])}</p></div>' for field,title in (('handled','已处理'),('next_step','下一步')) if report[field])
        technical=detail_rows([
            ('任务 ID',t['id']),('所属原任务',t['family_id']),('上级任务',t['parent_id'] or '—'),('关联单据',t['external_ref'] or '—'),('工作流',f'{t["workflow"]["name"]} · {t["workflow"]["version"]}'),
            ('工程目录',t['project']),('执行 Agent',t['worker']),('主控 Agent',t['supervisor']),('原主控会话 ID',t['workflow'].get('controller',{}).get('session') or '历史后台判断模式'),
            ('执行会话 ID',t['session'] or '尚未建立'),('执行轮次',f'{t["attempts"]} / {t.get("max_attempts") or p.get("max_attempts") or 60}'),
            ('监督判断次数',t['judgments']),('下次重试',stamp(t['next_at'])),
        ])
        cards[t['id']]=(f'<article class="task-card" data-family="{e(t["family_id"])}" data-parent="{e(t["parent_id"] or "")}"><details class="task-detail" id="{task_key}"><summary><span class="task-heading"><span class="task-title">{e(task_name)}</span>{kind_badge}{status}</span>{hold}{work_progress}'
                     f'<span class="task-meta">{e(t["workflow"]["name"])} · 更新 {e(stamp(updated))} · ID {e(t["id"])}{archive_tag} {e(warning)}</span>{supervision_strip(view)}<span class="detail-hint">详情</span></summary>'
                     f'<div class="detail-body">{history_note}<div class="status-overview"><h3>当前状态</h3><p class="status-summary">{e(current_summary)}</p>{reason_block(report,task_key,reason_caption)}{actions_info}</div>{supervision_details(view)}{connections}'
                     f'<div class="task-time"><div><span>任务耗时（含等待）</span><strong>{e(elapsed)}</strong></div><div><span>最后更新</span><strong>{e(stamp(updated))}</strong></div></div>'
                     f'<details class="original-goal" id="{task_key}-instruction"><summary>完整任务指令</summary><p>{e(t["goal"])}</p></details>'
                     f'<details id="{task_key}-technical"><summary>技术信息（工程、Agent、会话）</summary>{technical}</details>'
                     f'<details id="{task_key}-stages"><summary>监督依据 · 阶段记录 {counts}（不代表验收通过）</summary><ul>{"".join(rows)}</ul></details>'
                     f'<details id="{task_key}-events"><summary>最近记录</summary><ul>{event_rows}</ul></details></div></details>'
                     +f'<div class="task-footer">{workflow_board}<div class="actions">{controls}</div></div></article>')
    failures=store.launch_failures()
    groups=[(row['at'],row['id'],launch_failure_card(row)) for row in failures]
    for family,members in families.items():
        group_time=max(t['created'] for t in members)
        members=sorted(members,key=lambda t:(t['id']!=family,t['created']))
        if len(members)==1:
            groups.append((group_time,family,cards[members[0]['id']]));continue
        root=next((t for t in members if t['id']==family),None)
        children=[t for t in members if t['id']!=family]
        child_counts=family_count_chips(children)
        head=cards[root['id']] if root else f'<div class="family-label">原任务 {e(family)}（历史记录未导入）</div>'
        children_html=''.join(cards[t['id']] for t in sorted(children,key=lambda t:(-t['created'],t['id'])))
        groups.append((group_time,family,f'<div class="task-family" data-family="{e(family)}">{head}<details class="family-followups" id="family-{e(family)}" open><summary><span class="family-heading">后续任务 {len(children)} 条</span><span class="progress-count-row followup-progress"><span class="supervision-caption">任务汇总</span><span class="family-counts">{child_counts}</span></span></summary><div class="family-children">{children_html}</div></details></div>'))
    summary=''.join(f'<div class="stat"><span>{e(STATUS.get(k,k))}</span><strong>{v}</strong></div>' for k,v in snapshot['counts'].items())
    state=pill(PROCESS,p['state'])
    age=duration(p['heartbeat_age_seconds']) if 'heartbeat_age_seconds' in p else '—'
    metrics=f'<div class="metrics"><div><span>进程 PID</span><strong>{e(p.get("pid") or "—")}</strong></div><div><span>最近心跳距今</span><strong>{e(age)}</strong></div><div><span>检查间隔</span><strong>{e(p.get("interval","—"))} 秒</strong></div><div><span>并发上限</span><strong>{e(p.get("parallel","—"))}</strong></div></div>'
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Agent Supervisor</title>'
            +"""<style>
:root{color-scheme:dark;--bg:#101522;--panel:#1a2233;--edge:#354157;--text:#edf2fa;--muted:#a9b8cc;--accent:#9dc9ff}
*{box-sizing:border-box}body{font:14px/1.6 "Segoe UI","Microsoft YaHei",system-ui,sans-serif;margin:0 auto;max-width:1100px;background:var(--bg);color:var(--text);padding:26px 24px 40px}
h1,h2,p{margin:0}h1{font-size:27px;font-weight:700;letter-spacing:.02em}h2{font-size:17px;font-weight:650}.header{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin-bottom:22px}.subtitle{color:var(--muted);font-size:13px;margin-top:3px}.live{font-size:12px;color:#b4c5d8;white-space:nowrap}.live::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:#64d8a3;margin-right:6px}
section,article{border:1px solid var(--edge);border-radius:14px;background:var(--panel);box-shadow:0 4px 16px #0002}#process{padding:18px 20px;margin-bottom:22px}.panel-heading,.section-heading{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}.section-heading{margin:23px 0 10px}.section-heading small{color:var(--muted)}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:14px 0}.metrics>div,.stat{background:#131b2a;padding:10px 12px;border:1px solid #303b4e;border-radius:9px;min-width:0}.metrics span,.stat span{display:block;color:var(--muted);font-size:12px}.metrics strong{font-size:16px;display:block;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:10px}.stat strong{font-size:23px;font-weight:650;line-height:1.3;display:block;margin-top:4px}
.status-pill{display:inline-flex;align-items:center;gap:6px;border:1px solid #50647c;background:#2d384c;color:#d5e3f1;border-radius:99px;padding:2px 9px;font-size:12px;font-weight:650;white-space:nowrap;vertical-align:middle}.status-pill::before{content:"";height:6px;width:6px;border-radius:50%;background:currentColor}.status-running,.status-complete{background:#173b36;color:#a4f4ce;border-color:#3c7867}.status-blocked,.status-unexpected_exit,.status-heartbeat_stale,.status-uncertain,.status-judge_unavailable{background:#49302e;color:#ffb6a1;border-color:#926251}.status-waiting,.status-paused,.status-draining{background:#473c20;color:#f5d483;border-color:#8b7746}.status-queued,.status-review,.status-judging{background:#223c60;color:#b5d6ff;border-color:#4b709d}
.task-card{padding:0;margin:10px 0;overflow:hidden}.task-detail{padding:0;border:0}.task-detail>summary{position:relative;display:block;padding:15px 90px 12px 18px;list-style:none;cursor:pointer}.task-detail>summary::-webkit-details-marker{display:none}.task-detail>summary:hover{background:#263347}.task-heading{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.task-title{font-size:16px;font-weight:650;overflow-wrap:anywhere;min-width:0}.task-meta{display:block;color:var(--muted);font-size:12px;margin-top:5px;overflow-wrap:anywhere}.detail-hint{position:absolute;right:16px;top:16px;color:var(--accent);font-size:12px;white-space:nowrap}.detail-hint::after{content:" ▾"}.task-detail[open]>summary .detail-hint::after{content:" ▴"}.detail-body{padding:9px 18px 14px;border-top:1px solid var(--edge)}.detail-body p{margin:8px 0;overflow-wrap:anywhere}.original-goal{background:#131b2a;border:1px solid #354157;border-radius:8px;padding:10px 12px;margin:10px 0;color:#d8e3f3}.original-goal p{white-space:pre-wrap}
.task-footer{border-top:1px solid var(--edge);padding:10px 18px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;background:#172030}.task-footer>.actions{margin-left:auto}.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.actions form{margin:0}button,.board-link{font:inherit;font-size:13px;font-weight:600;line-height:1.4;padding:7px 11px;border-radius:7px;border:1px solid #506581;background:#293c56;color:#e9f1fc;cursor:pointer;text-decoration:none;white-space:nowrap}button:hover:not(:disabled),.board-link:hover{background:#3b5474;border-color:#83a2c4}.board-link{color:#c3e1ff;border-color:#527eac;background:#223954}.board-link span{margin-left:3px}button:disabled{opacity:1;cursor:not-allowed;background:#202a3b;color:#9cabc0;border-color:#3e4a5e}button:focus-visible,a:focus-visible,summary:focus-visible{outline:2px solid #a8ceff;outline-offset:3px}
details:not(.task-detail){border-top:1px solid var(--edge);padding:9px 0;margin-top:8px}details:not(.task-detail)>summary{cursor:pointer;color:#c7d7ec;font-weight:600}.technical{font-size:12px;color:var(--muted)}dl{display:grid;grid-template-columns:minmax(100px,170px) 1fr;gap:.3rem 1rem;margin:10px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}li{overflow-wrap:anywhere}b{color:#b4d6ff}.evidence{white-space:pre-wrap;margin:.3rem 0}.notice{margin-bottom:12px;border:1px solid #437f73;background:#21453e;padding:10px 12px;border-radius:8px}.empty{padding:18px;color:var(--muted)}
@media(max-width:600px){body{padding:16px 12px}.header{align-items:flex-start}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}#process{padding:14px}.task-detail>summary{padding:12px 64px 10px 12px}.task-title{font-size:15px}.detail-hint{right:9px;top:12px}.task-footer{padding:9px 12px}.detail-body{padding:9px 12px}dl{grid-template-columns:105px minmax(0,1fr)}}

/* Hierarchy: business status first, runtime metadata below and folded. */
.summary-hold{display:grid;gap:3px;border:1px solid #926251;background:#2e2228;border-radius:8px;padding:8px 10px;margin:8px 0;color:#ffddd3;font-size:13px;white-space:normal;overflow-wrap:anywhere}.summary-hold strong{font-weight:650}.connection-records li{margin:7px 0}.status-overview{background:#111b2b;border:1px solid #3f526d;border-radius:10px;padding:13px 15px;margin:5px 0 12px}
.status-overview h3{color:#9fbbdc;font-size:12px;letter-spacing:.06em;margin:0 0 6px;font-weight:650}.status-summary{font-size:17px;font-weight:650;color:#f1f6ff;margin:0 0 8px!important}
.fact-caption,.task-time span{color:#a9bad0;font-size:12px;font-weight:600;display:block}.reason-block,.status-part{border-top:1px solid #354359;padding-top:9px;margin-top:9px}.reason-block p,.status-part p{margin:3px 0!important;color:#dbe6f4;white-space:pre-wrap;overflow-wrap:anywhere}.reason-full{border:0!important;padding:2px 0!important;margin:3px 0!important}.reason-full summary{font-size:12px;color:#9dc9ff!important}
.task-time{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:0 0 8px}.task-time>div{background:#151e2e;border:1px solid #354157;border-radius:8px;padding:9px 12px}.task-time strong{font-size:14px;display:block;margin-top:3px;font-variant-numeric:tabular-nums}.task-facts{grid-template-columns:minmax(110px,155px) minmax(0,1fr)}.task-facts dd{font-variant-numeric:tabular-nums}.archive-note,.no-board{color:#a9b8cc;font-size:12px}.original-goal{padding:9px 12px!important}.original-goal>summary{color:#c7d7ec!important}.original-goal p{margin:10px 0 0!important}
button:not(:disabled){background:#375c88;color:#f5f9ff;border-color:#6b96c7;box-shadow:0 1px 3px #0003}button.control-resume:not(:disabled){background:#b9dcff;color:#10243d;border-color:#d2eaff}button.control-stop:not(:disabled){background:#563b3e;color:#ffd5d2;border-color:#986b6f}button:disabled{opacity:1;background:#202a3b;color:#a5b3c6;border:1px dashed #536277;box-shadow:none;cursor:not-allowed}.board-link{background:#244c72;border-color:#6595c4;color:#e7f4ff}
@media(max-width:600px){.task-time{grid-template-columns:1fr}.task-facts{grid-template-columns:100px minmax(0,1fr)}}
.task-family{border:1px solid #465b77;border-radius:14px;padding:8px 12px;margin:12px 0;background:#151d2c}.task-family>.task-card{margin:0 0 8px}.family-followups{padding:8px 4px 0!important}.family-followups>summary{font-size:13px;color:#a8d1ff!important}.family-children{padding-left:12px;border-left:2px solid #405575}.family-children .task-card{margin:9px 0}.kind-badge{background:#3a3047;border:1px solid #775e8b;color:#e4cdf4;border-radius:5px;padding:1px 6px;font-size:12px;font-weight:600}.family-label{color:#a5b4cb;font-size:13px;padding:6px 8px}
.family-followups>summary{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.family-followups>summary::before{content:"▸";color:#a8d1ff}.family-followups[open]>summary::before{content:"▾"}.family-counts{display:inline-flex;gap:5px;flex-wrap:wrap}.progress-count-row{display:flex;align-items:center;gap:5px 6px;flex-wrap:wrap;margin-top:6px;color:var(--muted);font-size:12px}.family-followups>summary>.followup-progress{flex-basis:100%;margin:0 0 2px 14px}.work-progress{margin-bottom:5px}.family-count{display:inline-flex;gap:5px;align-items:center;padding:2px 6px;border:1px solid #445c73;border-radius:5px;color:#b9cdea;background:#1c293a}.family-count-done{color:#a4e2ae;border-color:#497c53}.family-count-doing{color:#bbe0ff;border-color:#4c769e}.family-count-todo{color:#ffdd94;border-color:#786432}.family-count-blocked{color:#ffc3c3;border-color:#8c494e}.family-count-cancelled{color:#acb8c9;border-color:#526071}

.supervision-strip{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;margin-top:8px;color:var(--muted);font-size:12px}.supervision-caption{font-weight:650}.supervision-last{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.supervision-row{flex-basis:100%;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.supervision-badge{display:inline-flex;align-items:center;gap:5px;max-width:100%;border-radius:5px;padding:1px 7px;border:1px solid #54677e;font-weight:600;font-size:12px;background:#253449;color:#cddcf0}.supervision-badge::before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;background:currentColor}.supervision-active{background:#183c36;color:#a4f4ce;border-color:#3c7867}.supervision-pending{background:#223c60;color:#b5d6ff;border-color:#4b709d}.supervision-hold{background:#473c20;color:#f5d483;border-color:#8b7746}.supervision-warning{background:#49302e;color:#ffb6a1;border-color:#926251}.supervision-stopped{background:#283244;color:#aebbd0;border-color:#526077}.supervision-overview{display:grid;gap:8px;padding:11px 14px;margin:0 0 12px;background:#141f30;border:1px solid #40516a;border-radius:9px}.supervision-overview .supervision-badge{justify-self:start;margin:0!important}.supervision-overview p{margin:3px 0!important}.supervision-overview strong{font-size:13px;font-variant-numeric:tabular-nums}.scheduled-wake-instruction{white-space:pre-wrap;overflow-wrap:anywhere}

.launch-attempt .status-overview{border-color:#76564b;background:#241f26}.launch-attempt .status-overview p{color:#f0dbd2}
</style>"""
            '<main id="dashboard-content"><header class="header"><div><h1>任务监督器</h1><p class="subtitle">共享进程 · 独立任务管理</p></div><span class="live">每 5 秒刷新</span></header>'
            +(f'<p class="notice" role="status">{e(notice)}</p>' if notice else '')
            +f'<section id="process"><div class="panel-heading"><h2>共享进程</h2>{state}</div>{metrics}{process_buttons(token,p)}<details id="shared-process"><summary>进程详细信息</summary>{process_detail(p)}<p class="technical">状态数据库：{e(store.path)} · 当前看板 PID：{os.getpid()}<br>停止/重启作用于共享监督进程；单任务使用暂停/恢复。</p></details></section>'
            +f'<div class="section-heading"><h2>任务列表</h2><small>共 {len(cards)} 条 · 按时间排序{" · "+str(len(failures))+" 次未启动" if failures else ""}</small></div>'
            +(f'<div class="stats">{summary}</div>' if summary else '')
            +(''.join(markup for _,__,markup in sorted(groups,key=lambda item:(-item[0],item[1]))) or '<p class="empty">尚未登记任务</p>')
            +'''</main><script>
function initDetails(root, previous) {
root.querySelectorAll("details[id]").forEach(detail=>{
  const key="agent-supervisor:details:"+detail.id;
  try {
    const saved=sessionStorage.getItem(key);
    if(saved!==null) detail.open=saved==="1";
  } catch (_) {}
  if(previous && previous.has(detail.id)) detail.open=previous.get(detail.id);
  detail.addEventListener('toggle',()=>{
    try {sessionStorage.setItem(key,detail.open?"1":"0");} catch (_) {}
  });
});
}
function captureDetails() {
  return new Map(Array.from(document.querySelectorAll('#dashboard-content details[id]'), d=>[d.id,d.open]));
}
initDetails(document);
async function refreshDashboard() {
  try {
    if (document.visibilityState === 'hidden' || String(window.getSelection()).length) return;
    const response = await fetch(location.pathname, {cache:'no-store', credentials:'same-origin'});
    if (!response.ok) return;
    const next = new DOMParser().parseFromString(await response.text(),'text/html').getElementById('dashboard-content');
    const current = document.getElementById('dashboard-content');
    if (!next || !current || String(window.getSelection()).length) return;
    const savedDetails = captureDetails();
    const focused = document.activeElement;
    if (focused && focused.matches('button,a,input,textarea,select,[contenteditable=true]')) return;
    const summaryId = focused && focused.matches('summary') ? focused.parentElement.id : null;
    const scroll = window.scrollY;
    initDetails(next, savedDetails);
    current.replaceWith(next);
    if (summaryId) document.getElementById(summaryId)?.querySelector(':scope > summary')?.focus({preventScroll:true});
    window.scrollTo(0,scroll);
  } catch (_) {} finally {
    setTimeout(refreshDashboard,5000);
  }
}
setTimeout(refreshDashboard,5000);
</script></html>''')

class ExclusiveHTTPServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR permits two live servers to share a port.
    allow_reuse_address=False
    def server_bind(self):
        if os.name=='nt' and hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

def dashboard_identity(port):
    url=f'http://127.0.0.1:{port}/identity'
    try:
        with request.urlopen(url,timeout=1) as response:
            value=json.loads(response.read(8192))
    except (error.URLError,TimeoutError,ValueError,OSError):
        return None
    return value if isinstance(value,dict) and value.get('service')=='agent-supervisor-dashboard' and isinstance(value.get('pid'),int) else None

def _same_board(value,store):
    return value and Path(value['state']).resolve()==store.path.parent

def start_dashboard(store,root=ROOT,port=18872,wait=10):
    if port==0:
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    if not 1<=port<=65535:raise ValueError('invalid dashboard port')
    observed=dashboard_identity(port)
    if observed:
        if not _same_board(observed,store):raise RuntimeError('dashboard port belongs to another state: '+str(observed['state']))
        return observed
    args=[sys.executable,'-B','-m','agent_supervisor','--state',str(store.path.parent),'dashboard','--port',str(port)]
    flags={'creationflags':subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
    with (store.path.parent/'dashboard.log').open('ab') as log:
        proc=subprocess.Popen(args,cwd=str(root),stdin=subprocess.DEVNULL,stdout=log,stderr=log,**flags)
        _LAUNCHED_DASHBOARDS[proc.pid]=proc
    deadline=time.monotonic()+max(1,wait)
    while time.monotonic()<deadline:
        value=dashboard_identity(port)
        if value:
            if not _same_board(value,store):raise RuntimeError('dashboard port belongs to another state: '+str(value['state']))
            return value
        if proc.poll() is not None:
            _LAUNCHED_DASHBOARDS.pop(proc.pid,None)
            raise RuntimeError('dashboard could not bind port; inspect dashboard.log; do not open another state on this port')
        time.sleep(.15)
    raise RuntimeError('dashboard startup not confirmed')

def stop_dashboard(store,port=18872):
    identity=dashboard_identity(port)
    if not identity:return {'state':'not_verified','port':port}
    if not _same_board(identity,store):raise RuntimeError('another state owns dashboard port')
    url=f'http://127.0.0.1:{port}'
    with request.urlopen(url+'/',timeout=3) as res:body=res.read().decode('utf-8')
    token=re.search(r'name="token" value="([^"]+)"',body)
    if not token:raise RuntimeError('dashboard token unavailable')
    data=urlencode({'action':'dashboard_stop','token':token[1],'task':''}).encode()
    req=request.Request(url+'/control',data=data,headers={'Origin':url})
    with request.urlopen(req,timeout=5) as res:res.read()
    for _ in range(30):
        if dashboard_identity(port) is None:
            proc=_LAUNCHED_DASHBOARDS.pop(identity['pid'],None)
            if proc:proc.wait(timeout=5)
            return {'state':'stopped','port':port}
        time.sleep(.1)
    raise RuntimeError('dashboard shutdown not confirmed')

def serve(store, port):
    token=secrets.token_urlsafe(32)
    control_lock=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def trusted_host(self):
            return self.headers.get('Host') in (
                f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')
        def do_GET(self):
            if not self.trusted_host(): self.send_error(403); return
            parsed=urlsplit(self.path)
            if parsed.path=='/identity':
                data=json.dumps({'service':'agent-supervisor-dashboard','version':2,'state':str(store.path.parent),'pid':os.getpid(),'port':self.server.server_port,'url':f'http://127.0.0.1:{self.server.server_port}/'},ensure_ascii=False).encode('utf-8')
                self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8')
                self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store')
                self.end_headers();self.wfile.write(data);return
            if parsed.path!='/': self.send_error(404);return
            notice=parse_qs(parsed.query).get('notice',[''])[0][:500]
            data=render(store,token,notice).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Referrer-Policy','same-origin')
            self.end_headers()
            self.wfile.write(data)
        def do_POST(self):
            if not self.trusted_host(): self.send_error(403);return
            parsed=urlsplit(self.path)
            if self.path!='/control':self.send_error(404);return
            origin=self.headers.get('Origin')
            if origin and origin != 'http://'+self.headers['Host']:
                self.send_error(403);return
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=4096 or self.headers.get_content_type()!='application/x-www-form-urlencoded':
                    raise ValueError('invalid request')
                values=parse_qs(self.rfile.read(size).decode('utf-8'),keep_blank_values=True)
                if set(values)!={'action','token','task'} or any(len(x)!=1 for x in values.values()):
                    raise ValueError('invalid parameters')
                action,provided,task=(values[k][0] for k in ('action','token','task'))
            except (ValueError,UnicodeError):
                self.send_error(400);return
            if not hmac.compare_digest(provided.encode("utf-8"),token.encode("ascii")):
                self.send_error(403);return
            if not control_lock.acquire(blocking=False):
                self.send_error(409,'another control is in progress');return
            try:
                if action=='dashboard_stop' and not task:
                    self.send_response(200);self.send_header('Content-Length','0');self.end_headers()
                    threading.Thread(target=self.server.shutdown,daemon=True).start();return
                if action in ('stop','restart') and not task:
                    result=pc.stop(store,wait=20) if action=='stop' else pc.restart(store,ROOT,wait=20)
                    process=result['process']
                    notice=label(PROCESS,process['state'])
                    if result.get('note'):notice+='；'+result['note']
                elif action in ('pause','resume','cancel') and task:
                    store.control(task,action)
                    notice='任务 '+task+'：'+label(STATUS,store.get(task)['status'])
                    if store.get(task)['requested']=='pause':notice+='；当前轮次结束后暂停。'
                    elif store.get(task)['requested']=='cancel':notice+='；已请求取消，待实际会话停止确认。'
                else:
                    self.send_error(400);return
            except (ValueError,KeyError,RuntimeError,OSError) as exc:
                notice='操作未完成：'+str(exc)
            finally:
                control_lock.release()
            self.send_response(303)
            self.send_header('Location','/?'+urlencode({'notice':notice[:500]}))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
    if port:
        current=dashboard_identity(port)
        if current:
            if not _same_board(current,store):raise RuntimeError('dashboard already belongs to another state')
            print(json.dumps(current,ensure_ascii=False),flush=True);return
    with ExclusiveHTTPServer(('127.0.0.1',port),Handler) as server:
        print(f'http://127.0.0.1:{server.server_port}/',flush=True)
        server.serve_forever()