"""Episode-boundary IPC routing/acknowledgements; no physics or device ownership."""


def valid_expert_step(command):
    from sys import float_info
    payload = command.get('payload', {})
    q = payload.get('target_rad')
    return (command.get('episode_id') and command.get('env_index') == 0 and
            payload.get('count') == 1 and type(payload.get('tick')) is int and payload['tick'] >= 0 and
            isinstance(q, list) and len(q) == 6 and
            all(type(x) in (int, float) and -float_info.max <= x <= float_info.max for x in q))


def control_commands(rows,state,events,*,tick,episode_id,env_index=0):
    """Execute already claimed IPC commands once at the current control boundary."""
    paused_at_poll = state.get('paused', False)
    for row in rows:
        if row.get('episode_id',episode_id)!=episode_id or row.get('env_index',env_index)!=env_index:
            events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Command targets a previous Episode/environment'}});continue
        kind=row['kind'];payload=row.get('payload',{})
        if state.get('inactive') and kind!='cancel':
            events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Episode already closed; only cancel is supported during reset cooldown'}})
            continue
        if kind=='cancel':state['cancelled']=True
        elif kind=='pause':state['paused']=True
        elif kind=='resume':
            if state.get('expert_round') and state['steps']:
                events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'교정 적용 중입니다.'}})
                continue
            state['paused']=False
        elif kind=='step':
            if state['steps']:
                # Replayed IDs must keep waiting for the original completion ACK.
                if state.get('step_command')!=row['command_id']:
                    events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'A step command is already in progress'}})
                continue
            if state.get('cancelled'):
                events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Run is cancelled'}})
                continue
            if state.get('expert_round') or 'target_rad' in payload:
                if not (state.get('expert_round') and paused_at_poll and state['paused']
                        and valid_expert_step(row) and payload['tick'] == tick):
                    events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected',
                            'reason':'교정 대상이 현재 일시정지 프레임과 일치하지 않습니다.'}})
                    continue
                state['expert_target'] = payload['target_rad']
            state['steps']=payload['count'];state['paused']=True;state['step_command']=row['command_id']
            continue
        elif kind=='skip':state['skipped']=True
        elif kind=='save':state['save']=True
        elif kind=='discard':state['discard']=True
        elif kind=='mark':
            if not payload['event'].isidentifier()or not 0<payload['frame']<=tick:
                events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Select a named event and an already recorded frame inside this Episode'}});continue
            state.setdefault('event_marks',{})[payload['event']]=payload['frame']
            if payload['event']=='grasp':state['marks'].append(payload['frame'])
        else:raise ValueError('Unsupported workflow command')
        events({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'completed','applied_tick':tick}})



def step_completed(state,events,tick):
    if state['steps']:
        state['steps']-=1
        if not state['steps']:
            events({'kind':'command_ack','payload':{'command_id':state.pop('step_command'),'status':'completed','applied_tick':tick}})


def reject_unapplied_step(state, events, reason):
    """Close a pending step only when its target is known not to have been applied."""
    command_id = state.pop('step_command', None)
    if command_id is not None:
        state['steps'] = 0
        state.pop('expert_target', None)
        events(dict(kind='command_ack', payload=dict(command_id=command_id, status='rejected', reason=reason)))


def command_channels(commands,events,count,*,vector=False):
    """Route explicit env commands; vector pause/resume applies to the whole scene."""
    import threading
    lock=threading.RLock();pending=[[] for _ in range(count)];cancel=None;acked=set();stopping=threading.Event();paused=False
    def send(event):
        with lock:
            if event['kind']=='command_ack':
                cid=event['payload']['command_id']
                if cid in acked:return
                acked.add(cid)
            events(event)
    def refresh():
        nonlocal cancel,paused
        with lock:
            for row in commands():
                if row['kind']=='cancel':cancel={k:v for k,v in row.items() if k not in ('env_index','episode_id')}
                elif vector and row['kind'] in ('pause','resume'):
                    paused=row['kind']=='pause';global_row={k:v for k,v in row.items() if k not in ('env_index','episode_id')}
                    for queue in pending:queue.append(global_row)
                elif vector and row['kind']=='step':send({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Official vector physics steps the whole scene; per-env single-step is unsupported'}})
                elif type(row.get('env_index')) is int and 0<=row['env_index']<count:pending[row['env_index']].append(row)
                else:send({'kind':'command_ack','payload':{'command_id':row['command_id'],'status':'rejected','reason':'Explicit active env_index required'}})
    def poll(index):
        with lock:
            if stopping.is_set():raise RuntimeError('Sibling environment failed; cooperative interruption')
            refresh();rows=pending[index];pending[index]=[]
            if cancel is not None:rows=[cancel,*rows]
            return rows
    send.stop=stopping.set;send.refresh=refresh;send.paused=lambda:paused
    send.cancelled=lambda:cancel is not None
    send.ack_cancel=lambda:send({'kind':'command_ack','payload':{'command_id':cancel['command_id'],'status':'completed'}})
    return [lambda i=i:poll(i) for i in range(count)],send

