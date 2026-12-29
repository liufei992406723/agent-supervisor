"""Generic one-shot scheduled original-controller checks. No business tools."""
MAX_DELAY_SECONDS=604800
MAX_INSTRUCTION_CHARS=2000

def validate_wake(decision):
    wake=decision.get('wake')
    if wake is None:return None
    if decision.get('action') not in ('wait','blocked'):
        raise ValueError('wake requires wait or blocked')
    if not isinstance(wake,dict) or set(wake)!= {'delay_seconds','instruction'}:
        raise ValueError('wake must contain only delay_seconds and instruction')
    delay=wake['delay_seconds'];instruction=wake['instruction']
    if type(delay) is not int or not 1<=delay<=MAX_DELAY_SECONDS:
        raise ValueError('wake.delay_seconds must be an integer from 1 to 604800')
    if not isinstance(instruction,str) or not instruction.strip() or len(instruction)>MAX_INSTRUCTION_CHARS or '\x00' in instruction:
        raise ValueError('wake.instruction requires nonempty text of at most 2000 characters')
    return {'delay_seconds':delay,'instruction':instruction}

def empty_wake():
    return {'wake_id':'','wake_at':None,'wake_instruction':'','wake_started_at':None}

def due(t,now):
    return (bool(t.get('wake_id')) and t.get('wake_at') is not None and t['wake_at']<=now
            and t.get('wake_started_at') is None and not t.get('requested')
            and bool(t.get('workflow',{}).get('controller'))
            and (t['status'] in ('waiting','blocked') or t['status']=='uncertain' and t.get('worker_unconfirmed')))

def active(t):
    return bool(t.get('wake_id')) and t.get('wake_started_at') is not None

def context(t):
    if not active(t):return ''
    return ('\n【到期的一次性原主控核查】核查编号 '+t['wake_id']+'，计划时间戳 '+str(t['wake_at'])+
            '，仅原主控依据当前事实和已授权范围判断。按原样核查以下指令，不把它直接转发给执行会话：\n'+
            t['wake_instruction']+'\n核查结束后返回正常判断；如还需以后核查，必须明确返回新的 wake。')

CONTRACT='可选一次性核查：wait/blocked 可返回 wake={"delay_seconds":整数1..604800,"instruction":"届时由原主控核查的完整指令"}；省略或 null 为人工等待。到期仅唤原主控，不直接派发执行会话；再次核查需新的 wake。'
