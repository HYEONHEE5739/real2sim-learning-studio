import json
from pathlib import Path
import pytest
from real2sim_builder import codex_cli as cli


def test_isolated_auth_environment_never_inherits_api_keys(monkeypatch,tmp_path):
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('CODEX_HOME',str(tmp_path/'editor'))
    monkeypatch.setenv('OPENAI_API_KEY','secret');monkeypatch.delenv('REAL2SIM_CODEX_HOME',raising=False)
    env=cli.environment()
    assert env['CODEX_HOME']!=str(tmp_path/'editor') and 'OPENAI_API_KEY'not in env
    monkeypatch.setenv('REAL2SIM_CODEX_HOME',str(tmp_path/'explicit'))
    assert cli.environment()['CODEX_HOME']==str(tmp_path/'explicit')


def test_workspace_capabilities_require_only_active_cli_options(monkeypatch,tmp_path):
    from types import SimpleNamespace

    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path))
    program = str(tmp_path / 'codex')
    responses = {
        ('--version',): 'codex-cli fixture',
        ('login','--help'): '--device-auth',
        ('login','status','--help'): '',
        ('logout','--help'): '',
        ('exec','--help'): '--ignore-user-config --model --json --image --output-last-message',
        ('app-server','--help'): '--listen',
    }
    def probe(args, **kwargs):
        assert args[0] == program
        return SimpleNamespace(returncode=0, stdout=responses[tuple(args[1:])], stderr='')

    monkeypatch.setattr(cli.subprocess,'run',probe)
    result = cli.capabilities(program)
    assert result['version'] == 'codex-cli fixture' and result['app_server']


def test_usage_keeps_buckets_and_real_windows_separate():
    data={'rateLimitsByLimitId':{'codex':{'primary':{'usedPercent':54,'windowDurationMins':300,'resetsAt':123},
         'secondary':{'usedPercent':71,'windowDurationMins':10080,'resetsAt':456}},
         'special':{'primary':{'usedPercent':99,'windowDurationMins':60,'resetsAt':789}}}}
    rows=cli.usage_windows(data)
    assert [(r['bucket'],r['remaining'],r['minutes'])for r in rows]==[('codex',46,300),('codex',29,10080),('special',1,60)]
    assert cli.usage_windows({})==[]


def test_structured_errors_not_generic_429_or_text_guess():
    assert cli.failure_code({'error':{'code':'usage_limit_reached'}})=='USAGE_LIMIT'
    assert cli.failure_code({'error':{'code':'unauthorized'}})=='AUTHENTICATION_FAILED'
    assert cli.failure_code({'error':{'code':'model_not_found'}})=='MODEL_UNAVAILABLE'
    assert cli.failure_code({'error':{'code':'network_error'}})=='NETWORK_FAILED'
    assert cli.failure_code({'error':{'message':'random quota 401 mention'}})=='MODELING_FAILED'


def test_workspace_exec_classifies_auth_failure_without_persisting_payload(tmp_path, monkeypatch):
    import sys

    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'auth'))
    event = {'type':'error', 'error':{'code':'unauthorized','message':'sensitive-account@example.invalid synthetic-secret'}}
    command = [sys.executable, '-c', 'import sys; print(sys.argv[1]); sys.exit(1)', json.dumps(event)]
    with pytest.raises(cli.CodexExecutionError) as failure:
        cli.execute(command,tmp_path,tmp_path,10,lambda:None,{},trace=True)
    assert failure.value.code=='AUTHENTICATION_FAILED'
    assert any(row.get('code')=='AUTHENTICATION_FAILED' for row in json.loads((tmp_path/'events.json').read_text())['events'])
    assert all('synthetic-secret' not in path.read_text() for path in tmp_path.glob('*.json'))


def test_selection_uses_official_model_efforts():
    models=[{'model':'supported','supportedReasoningEfforts':[{'reasoningEffort':'high'}]}]
    assert cli.selection_args('supported','high',models)==['--model','supported','-c','model_reasoning_effort="high"']
    with pytest.raises(ValueError):cli.selection_args('supported','ultra',models)
    with pytest.raises(ValueError):cli.selection_args('made-up','high',models)


def test_stdio_protocol_and_notification_and_close(tmp_path):
    fake=tmp_path/'codex';fake.write_text('''#!/usr/bin/env python3
import sys,json
for line in sys.stdin:
 r=json.loads(line)
 if 'id'not in r:continue
 method=r['method']
 if method=='initialize':result={}
 elif method=='account/read':result={'account':{'type':'chatgpt','planType':'pro'}}
 elif method=='account/rateLimits/read':
  print(json.dumps({'method':'account/rateLimits/updated','params':{'rateLimits':{'primary':{'usedPercent':20,'windowDurationMins':300}}}}),flush=True)
  result={'rateLimits':{'primary':{'usedPercent':30,'windowDurationMins':300}}}
 elif method=='model/list':result={'data':[{'model':'test','supportedReasoningEfforts':[{'reasoningEffort':'high'}]}],'nextCursor':None}
 else:result={}
 print(json.dumps({'id':r['id'],'result':result}),flush=True)
''');fake.chmod(0o755)
    with cli.AppServer(str(fake),{'PATH':'/usr/bin:/bin','HOME':str(tmp_path),'CODEX_HOME':str(tmp_path/'auth')})as server:
        assert server.call('account/read',{'refreshToken':False})['account']['type']=='chatgpt'
        assert server.call('account/rateLimits/read')['rateLimits']['primary']['usedPercent']==30
        assert server.notifications[-1]['method']=='account/rateLimits/updated'
        child=server.child
    assert child.poll()is not None


@pytest.mark.parametrize('closed_after', ['initialize', 'account/read'])
def test_snapshot_reports_closed_app_server_without_losing_login_status(tmp_path, monkeypatch, closed_after):
    import sys

    fake = tmp_path / 'codex-fixture'
    fake.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
if sys.argv[1:] == ['login', 'status']:
    raise SystemExit(0)
for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    if method == 'initialized':
        continue
    if method == ''' + repr(closed_after) + ''':
        os.close(0)
    result = {'account': {'type': 'chatgpt', 'planType': 'pro'}} if method == 'account/read' else {}
    print(json.dumps({'id': request['id'], 'result': result}), flush=True)
    if method == ''' + repr(closed_after) + ''':
        break
''')
    fake.chmod(0o755)
    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'private'))
    monkeypatch.setattr(cli, 'capabilities', lambda _: {'version': 'fixture', 'app_server': True})

    result = cli.snapshot(str(fake))

    assert result['logged_in'] is True
    assert result['models'] == [] and result['usage'] == []
    assert result['models_error'] and result['usage_error']
    if closed_after == 'account/read':
        assert result['account']['type'] == 'chatgpt'


def test_account_switch_cannot_race_active_exec(tmp_path,monkeypatch):
    monkeypatch.setenv('REAL2SIM_CODEX_HOME',str(tmp_path/'auth'))
    with cli.auth_lock():
        with pytest.raises(RuntimeError,match='실행 중'):
            with cli.auth_lock(exclusive=True):pass
    with cli.auth_lock(exclusive=True):
        with pytest.raises(RuntimeError):
            with cli.auth_lock():pass
    with cli.auth_lock(exclusive=True):pass


def test_nonfinite_usage_is_not_a_real_remaining_limit():
    assert cli.usage_windows({'rateLimits':{'primary':{'usedPercent':float('nan')}}})==[]


def test_official_exec_error_without_code_reports_explicit_usage_limit_only():
    message='You’ve hit your usage limit. Upgrade to Pro or try again at 11:28 PM.'
    assert cli.failure_code({'type':'error','message':message})=='USAGE_LIMIT'
    assert cli.failure_code({'type':'turn.failed','error':{'message':message}})=='USAGE_LIMIT'
    assert cli.failure_code({'type':'item.completed','message':message})=='MODELING_FAILED'
    assert cli.failure_code({'type':'error','message':'A document says you hit a usage limit.'})=='MODELING_FAILED'
    assert cli.failure_code({'error':{'message':'random quota 401 mention'}})=='MODELING_FAILED'


def test_stop_reaps_owned_tools_without_stopping_another_process(tmp_path):
    import subprocess,sys,time
    other=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],start_new_session=True)
    child=subprocess.Popen([sys.executable,'-c',
        'import subprocess,sys,time;p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);print(p.pid,flush=True);time.sleep(30)'],
        stdout=subprocess.PIPE,text=True,start_new_session=True)
    try:
        descendant=int(child.stdout.readline());cli.stop_child(child)
        assert child.poll()is not None and other.poll()is None
        for _ in range(30):
            stat=Path('/proc')/str(descendant)/'stat'
            if not stat.exists()or stat.read_text().split()[2]=='Z':break
            time.sleep(.01)
        else:pytest.fail('owned tool survived Stop')
    finally:
        cli.stop_child(child);cli.stop_child(other);child.stdout.close()


def test_official_login_without_catalog_still_allows_explicit_model(tmp_path,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv('REAL2SIM_CODEX_HOME',str(tmp_path/'private'))
    monkeypatch.setattr(cli,'capabilities',lambda p:{'version':'test-cli','app_server':False})
    monkeypatch.setattr(cli.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0))
    result=cli.snapshot('/test/codex')
    assert result['logged_in'] and result['account']is None and result['usage']==[] and result['models']==[]
    assert result['usage_error']
    assert cli.selection_args('explicit-id',None,result['models'])==['--model','explicit-id']


def test_large_agent_prompt_uses_stdin_in_owned_exec(tmp_path):
    import sys
    from real2sim_builder import codex_cli
    prompt=tmp_path/'prompt.txt'
    prompt.write_bytes(b'large prompt\n'*12000)
    result=tmp_path/'bytes.txt'
    command=[sys.executable,'-c','import sys,pathlib; pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())',str(result)]
    codex_cli.execute(command,tmp_path,tmp_path,10,lambda:None,None,prompt_file=prompt)
    assert result.read_bytes()==prompt.read_bytes()


def test_unlimited_workspace_exec_detects_quota_even_when_cli_exits_zero(tmp_path):
    import json
    import sys
    from real2sim_builder.files import read

    event = {'type': 'turn.failed', 'error': {'code': 'usage_limit_reached'}}
    command = [sys.executable, '-c', 'import sys; print(sys.argv[1])', json.dumps(event)]
    with pytest.raises(cli.CodexExecutionError) as error:
        cli.execute(command, tmp_path, tmp_path, None, lambda: None, {}, trace=True)
    assert error.value.code == 'USAGE_LIMIT'
    events = read(tmp_path / 'events.json')
    assert events['events'][0]['timeout_s'] is None
    assert events['events'][-1]['returncode'] == 0


@pytest.mark.parametrize(('padding_kib', 'recoverable_error'), [(600, True), (1200, False)])
def test_workspace_exec_consumes_finished_output_before_deciding_turn_result(tmp_path, padding_kib, recoverable_error):
    import subprocess
    import sys

    def already_finished(command, **kwargs):
        child = subprocess.Popen(command, **kwargs)
        child.wait(timeout=10)
        return child

    fixture = '''import json, sys
if sys.argv[2] == 'True':
    print(json.dumps({'type': 'error', 'error': {'code': 'network_error'}}))
for _ in range(int(sys.argv[1])):
    print('x' * 1023)
print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 7, 'output_tokens': 3}}))
'''
    command = [sys.executable, '-c', fixture, str(padding_kib), str(recoverable_error)]
    cli.execute(command, tmp_path, tmp_path, 10, lambda: None, {}, launcher=already_finished, trace=True)

    trace = json.loads((tmp_path / 'events.json').read_text())
    assert trace['turn_completed'] is True
    assert trace['usage'] == {'input_tokens': 7, 'output_tokens': 3}
    assert trace['events'][-2]['event'] == 'turn.completed'


def test_unlimited_workspace_exec_still_reaps_its_child_on_stop(tmp_path):
    import os
    import sys
    from real2sim_builder.files import read

    def checkpoint():
        if (tmp_path / 'in_progress').is_file():
            raise InterruptedError('Stop requested')

    command = [sys.executable, '-c',
               'from pathlib import Path; import time; Path("in_progress").touch(); time.sleep(30)']
    with pytest.raises(InterruptedError):
        cli.execute(command, tmp_path, tmp_path, None, checkpoint, {}, trace=True)
    events = read(tmp_path / 'events.json')['events']
    assert any(row['event'] == 'parent.interrupted' for row in events)
    with pytest.raises(ProcessLookupError):
        os.kill(events[0]['pid'], 0)


@pytest.mark.parametrize('kind', ['missing', 'different_thread', 'usage'])
def test_resume_event_distinguishes_missing_local_thread_from_other_errors(tmp_path, kind):
    import json
    import sys

    thread = 'cbd393c5-0ef1-41b7-9f8b-43f5ff6bb028'
    other = 'f161294a-ddeb-4a34-bc55-b946cc0f9ba5'
    if kind == 'missing':
        line = f'Error: thread/resume: thread/resume failed: no rollout found for thread id {thread} (code -32600)'
        expected = 'SESSION_NOT_FOUND'
    elif kind == 'different_thread':
        line = json.dumps({'type': 'thread.started', 'thread_id': other})
        expected = 'SESSION_ID_MISMATCH'
    else:
        line = json.dumps({'type': 'turn.failed', 'error': {'code': 'usage_limit_reached'}})
        expected = 'USAGE_LIMIT'
    started = []
    command = [sys.executable, '-c', 'import sys; print(sys.argv[1]); sys.exit(1)', line]
    with pytest.raises(cli.CodexExecutionError) as error:
        cli.execute(command, tmp_path, tmp_path, None, lambda: None, {}, trace=True,
                    on_thread_started=started.append, resume_thread_id=thread)
    assert error.value.code == expected and not started
