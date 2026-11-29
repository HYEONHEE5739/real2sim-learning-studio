import os
import subprocess
from pathlib import Path

def test_scene_prepare_literal_prompt_to_fake_codex_and_fresh_ui_restore(tmp_path):
    """Real Qt save/reopen and Backend handoff; only the CLI answer is Fake."""
    from real2sim_builder.project import Project,Candidate
    from real2sim_builder.files import read,write,sha
    from real2sim_builder.evidence import save_scene_memo
    from real2sim_builder.authoring import modeling_tasks,run_codex_modeling
    from real2sim_builder.object_assets import register_object_asset
    from test_object_assets import asset_fixture
    from test_scene_memo_contract import reply_for,fake_cli
    from PIL import Image
    p=Project.create(tmp_path/'scenes','UI memo');other=Project.create(tmp_path/'scenes','other')
    save_scene_memo(other,'Other Scene: blue block only.')
    image=tmp_path/'photo.png';Image.new('RGB',(40,30),'white').save(image)
    asset=register_object_asset(p,asset_fixture(tmp_path/'asset'),asset_id='cups')
    config={'candidate':'memo_ui','scene_state_id':'selected_capture_batch','objects':{
        n:{'prompt':'cup','role':'receptacle','asset_group':'cups','asset_manifest':asset['manifest'],
           'asset_group_relation':{'provenance':'estimated','status':'PROPOSED','source':'visual_inference','evidence':['prior photo guess']}}for n in('cup_left','cup_right')}}
    write(p.root/'input/reconstruction.yaml',config)
    text='先の説明を修正。\r\n오른쪽 컵 두 개는 똑같아. 💜\n'
    ui_code='''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.scene_inputs import SceneInputs
from robot_learning_workbench.scene_preparation import scene_details,save_inputs
from real2sim_builder.ui_reconstruction import ReconstructionDialog
ReconstructionDialog.refresh_account=lambda self:None
app=QApplication([]);root=Path(sys.argv[1]);panel=SceneInputs(root.parent.parent)
if sys.argv[2]=='save':
 panel.load(scene_details(root));panel.pending=[sys.argv[3]]
 panel.notes.setPlainText('先の説明を修正。\\n오른쪽 컵 두 개는 똑같아. 💜\\n')
 saved=[]
 panel.saveRequested.connect(lambda files,text:saved.append(save_inputs(root,files,text)))
 panel.request_save();assert len(saved)==1 and len(saved[0]['inputs'])==1
else:
 data=scene_details(root);panel.load(data)
 assert panel.note_text()=='先の説明を修正。\\r\\n오른쪽 컵 두 개는 똑같아. 💜\\n'
 panel.saveRequested.connect(lambda files,text:save_inputs(root,files,text));panel.request_save()
 d=ReconstructionDialog(root,sys.executable);config=d.configuration()
 assert config['scene_state_id']=='selected_capture_batch'
 assert set(config['objects'])=={'cup_left','cup_right'}
 assert all(s['asset_manifest']for s in config['objects'].values())
 assert config['objects']['cup_left']['asset_group_relation']['source']=='user_memo'
 d.close()
assert not any(n.split('.')[0]in('mujoco','torch','pxr','isaaclab')for n in sys.modules)
panel.close()
'''
    env=dict(os.environ,QT_QPA_PLATFORM='offscreen',XDG_CONFIG_HOME=str(tmp_path/'qt-settings'));env.pop('PYTHONHOME',None)
    qt=Path('workbench_runs/runtime/qt/bin/python3.11').absolute()
    result=subprocess.run([str(qt),'-B','-c',ui_code,str(p.root),'save',str(image)],env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr
    # Preserve mixed line endings when loading an existing text file in Qt.
    save_scene_memo(p,text);c=Candidate.create(p,'memo_ui')
    # Current memo differs from the old interpretation: execution must request Codex.
    config['scene_analysis']={'memo_sha256':'old'}
    modeling_tasks(c,config,{})
    fake=tmp_path/'fake_codex';fake_cli(fake,text,__import__('json').dumps(reply_for(text)))
    run_codex_modeling(c,executable=fake,timeout_s=10)
    before={f.relative_to(c.root).as_posix():sha(f)for f in (c.root/'modeling/codex').rglob('*')if f.is_file()}
    result=subprocess.run([str(qt),'-B','-c',ui_code,str(p.root),'restore'],env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr
    assert (p.root/'input/scene_memo.txt').read_bytes()==text.encode()
    assert before=={f.relative_to(c.root).as_posix():sha(f)for f in (c.root/'modeling/codex').rglob('*')if f.is_file()}
    assert (other.root/'input/scene_memo.txt').read_text()=='Other Scene: blue block only.'



def qt_check(tmp_path,code):
    setup='''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QTabWidget,QTableWidget
from real2sim_builder.project import Project
from real2sim_builder.files import read,write
from real2sim_builder import ui_reconstruction as ui
app=QApplication([])
p=Project.create(Path(sys.argv[1]),'simple UI')
# No external account/network access in UI regression fixtures.
ui.ReconstructionDialog.refresh_account=lambda self:None
'''
    env=dict(os.environ,QT_QPA_PLATFORM='offscreen',XDG_CONFIG_HOME=str(tmp_path/'qt-settings'));env.pop('PYTHONHOME',None)
    python=Path('workbench_runs/runtime/qt/bin/python3.11').absolute()
    result=subprocess.run([str(python),'-B','-c',setup+code,str(tmp_path)],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr


def test_real_sim_can_select_a_published_agent_scene_for_precision(tmp_path):
    qt_check(tmp_path,'''
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QComboBox,QInputDialog
from real2sim_builder.candidate import Candidate

owner=Candidate.create(p,'published_agent')
initial=owner.scene
initial['reconstruction_state']={'input_image_ids':['seen_side','seen_wrist']}
owner.save(initial)
identity={'scene_id':p.info['id'],'revision':'agent-review','manifest_sha256':'a'*64}
write(owner.root/'reconstruction.json',{'pipeline':'codex-first/2','review_package':{'identity':identity}})
write(p.root/'sealed.json',{})
for camera in ('side','wrist'):(p.root/(camera+'.png')).touch()
images=[{'id':camera,'snapshot_id':'fresh_capture','camera':camera,'scene_state_id':'layout',
         'capture_manifest':'sealed.json','path':camera+'.png','split':'train'} for camera in ('side','wrist')]
images += [{**image, 'id':'seen_'+image['id'], 'snapshot_id':'prior_capture'} for image in images]
evidence=p.read_evidence(resolve=False)
evidence['images']=images
p.write_evidence(evidence)
QInputDialog.getItem=staticmethod(lambda *args:(args[3][0], True))
requests=[]
class SelectedDialog:
    def __init__(self,*args,**kw): requests.append(kw)
    def exec(self): return None
ui.ReconstructionDialog=SelectedDialog
def select():
    dialog=app.activeModalWidget()
    if dialog:
        roles=dialog.findChildren(QComboBox)
        assert len(roles)==2
        for combo in roles:
            if combo.findData('train') >= 0:
                combo.setCurrentIndex(combo.findData('train'))
            else:
                assert combo.findData('validation') >= 0 and combo.findData('independent') < 0
        dialog.accept()
QTimer.singleShot(0,select)
ui.choose_alignment([p.root],sys.executable,None,engine='mujoco')
assert requests==[{'refit':True,'engine':'mujoco','capture_ids':['fresh_capture'],
                   'validation_capture_ids':[],'independent_capture_ids':[], 'initial_candidate':'published_agent'}]
''')


def test_single_screen_retains_config_and_no_heavy_imports(tmp_path):
    qt_check(tmp_path,'''
config={'candidate':'existing','scene_state_id':'layout','objects':{'cup':{'prompt':'cup','asset_manifest':'input/asset.json'}},
 'measurements':[{'id':'cup','dimensions_m':[.1,.1,.1]}],'fitting':{'supports':{'cup':{'support':'table','status':'PROPOSED','source':'estimated','evidence':['photo']}}},'sam':{'python':'saved','model':'saved'}}
write(p.root/'input/reconstruction.yaml',config)
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.configuration()==config
assert not d.findChildren(QTabWidget)and not d.findChildren(QTableWidget)
assert d.candidate_name=='existing' and not hasattr(d,'export_button')
assert not any(n.split('.')[0]in('mujoco','torch','pxr','isaaclab')for n in sys.modules)
d.close()
''')


def test_scene_make_isolates_deleted_and_corrupt_candidates(tmp_path):
    qt_check(tmp_path,'''
from shutil import rmtree
from real2sim_builder.candidate import Candidate
deleted=Candidate.create(p,'auto_001')
p.update(candidate=deleted.name)
write(p.root/'input/reconstruction.yaml',{'candidate':deleted.name})
rmtree(deleted.root)
good=Candidate.create(p,'auto_002')
write(good.root/'reconstruction.json',{'pipeline':'codex-workspace/1','status':'STOPPED'})
bad=Candidate.create(p,'auto_003')
(bad.root/'candidate.json').write_text('[')
(p.root/'working/state.json').write_text('null')
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.candidate.count()==1 and d.candidate_name==good.name and d.resume.isEnabled()
rmtree(good.root)
try:
    d.launch()
except ValueError as error:
    assert good.name in str(error)
else:
    raise AssertionError('Deleted Candidate could be resumed')
d.update_progress()
assert d.candidate.findData(good.name)<0
assert not d.resume.isEnabled() and d.start.isEnabled()
d.close()
''')


def test_model_and_effort_popups_are_readable_inside_workbench(tmp_path):
    qt_check(tmp_path,'''
from robot_learning_workbench.ui.theme import STYLE
from PyQt6.QtGui import QPalette
app.setStyleSheet(STYLE)
d=ui.ReconstructionDialog(p.root,sys.executable)
d.model.addItems(['model-a','model-b','model-c'])
d.effort.clear();d.effort.addItems(['low','medium','high'])
d.show();app.processEvents()
for combo in (d.model,d.effort):
 combo.showPopup();app.processEvents()
 view=combo.view();palette=view.palette()
 base=palette.color(QPalette.ColorRole.Base)
 text=palette.color(QPalette.ColorRole.Text)
 assert base.lightness()<70 and text.lightness()>170,(base.name(),text.name())
 # Check the actual unselected row background, not only the declared stylesheet.
 image=view.viewport().grab().toImage()
 rect=view.visualRect(combo.model().index(1,0))
 assert image.pixelColor(min(rect.right(),image.width()-1)-12,min(rect.center().y(),image.height()-1)).lightness()<70
 combo.hidePopup()
d.close()
''')


def test_usage_refresh_clears_old_account_and_displays_real_periods(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
models=[{'model':'test','isDefault':True,'defaultReasoningEffort':'high','supportedReasoningEfforts':[{'reasoningEffort':'high'}]}]
snapshot={'version':'test cli','logged_in':True,'account':{'planType':'pro'},'models':models,
 'usage':[{'name':'codex','bucket':'codex','model':None,'minutes':300,'remaining':46,'resets_at':2000000000}]}
d.account_result({'snapshot':snapshot},0)
assert d.model.currentText()=='test' and d.effort.currentData()=='high'
assert any('46%'in label.text()for label in d.findChildren(ui.QLabel))
d.account_result({'error':'조회 실패'},0)
assert d.account is None and d.usage_rows.count()==1
assert d.usage_rows.itemAt(0).widget().text()=='사용량 · 조회 불가'
d.generation=2;d.account_result({'snapshot':snapshot},1);assert d.account is None
d.close()
''')


def test_launch_always_continuous_and_passes_same_auth_and_model(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
models=[{'model':'test','defaultReasoningEffort':'high','supportedReasoningEfforts':[{'reasoningEffort':'high'}]}]
d.account_result({'snapshot':{'version':'test','logged_in':True,'account':{},'models':models,'usage':[]}},0)
commands=[];d.start_cli=lambda args:commands.append(args)
d.fresh_run=True
d.launch();assert '--run-modeling' not in commands[0] and '--candidate'in commands[0]
assert read(Path(commands[0][commands[0].index('--config')+1]))['candidate']==d.candidate_name
identity={'scene_id':'source','revision':'rev','manifest_sha256':'a'*64}
evidence=p.evidence;evidence['images']=[{'id':'pair_side','snapshot_id':'chosen','scene_state_id':'layout',
 'runtime_baseline':{'scene_identity':identity,'workspace_context':{'content_sha256':'a'*64}}}]
write(p.root/'input/evidence.yaml',evidence)
from PyQt6.QtWidgets import QSpinBox
d.refit=True;d.rounds=QSpinBox();d.rounds.setValue(2);d.capture_ids=['chosen'];d.source_identity=identity
d.launch();assert commands[1][0]=='refit-pairs' and '--run-modeling' not in commands[1]
assert read(Path(commands[1][commands[1].index('--config')+1]))['refit_capture_ids']==['chosen']
assert read(p.root/'working/control.json')if (p.root/'working/control.json').exists()else True
d.close()
''')


def test_scene_launch_uses_configured_usd_paths_without_shell_override(tmp_path):
    import sys
    from pxr import Usd
    from real2sim_builder.files import write
    from test_agent_workspace import scene_prepare_fixture

    project, _, _ = scene_prepare_fixture(tmp_path, 'USD bootstrap')
    usd = Path(Usd.__file__).resolve().parents[2]
    write(tmp_path/'runtime/reconstruction.yaml', {'runtimes': {'physics': {'source': str(usd)}}})
    write(tmp_path/'startup.json', {'project': str(project.root), 'python': sys.executable, 'usd': str(usd)})
    codex = tmp_path/'codex'
    marker = tmp_path/'codex-started'
    codex.write_text(f'#!{sys.executable}\nfrom pathlib import Path\n'
                     f'Path({str(marker)!r}).touch()\nraise SystemExit(28)\n')
    codex.chmod(0o700)

    qt_check(tmp_path, '''
import os

folder = Path(sys.argv[1])
config = read(folder / 'startup.json')
os.environ['PATH'] = str(folder) + os.pathsep + os.environ['PATH']
os.environ['REAL2SIM_CODEX_HOME'] = str(folder / 'codex-home')
os.environ.pop('REAL2SIM_USD_PYTHONPATH', None)
dialog = ui.ReconstructionDialog(config['project'], config['python'])
start = dialog.process.start

def start_without_usd(python, args):
    # The old, already-open UI supplied neither OpenUSD path.
    env = dialog.process.processEnvironment()
    paths = env.value('PYTHONPATH').split(os.pathsep)
    env.insert('PYTHONPATH', os.pathsep.join(path for path in paths if path != config['usd']))
    env.remove('LD_LIBRARY_PATH')
    dialog.process.setProcessEnvironment(env)
    start(python, args)

dialog.process.start = start_without_usd
dialog.start.click()
model = {'model':'test', 'defaultReasoningEffort':'high',
         'supportedReasoningEfforts':[{'reasoningEffort':'high'}]}
dialog.account_result({'snapshot':{'version':'test', 'logged_in':True, 'account':{},
                                  'models':[model], 'usage':[]}}, 0)
assert dialog.process.waitForFinished(15000), dialog.summary.toPlainText()
report = read(Path(config['project']) / 'scratch/agent/auto_001/reconstruction.json')
assert (folder / 'codex-started').is_file(), report['error']
assert 'Codex CLI 인터페이스 미지원: --version' in report['error'], report
dialog.close()
''')


def test_agent_failure_reports_actionable_account_status(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
d.show_report({'status':'FAILED','error_code':'USAGE_LIMIT'})
assert '계정 전환'in d.summary.toPlainText()
d.show_report({'status':'STOPPED'});assert '이어서 실행'in d.summary.toPlainText()
d.close()
''')


def test_file_recovery_button_preserves_selected_candidate_and_threads_cli_flag(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
c=Candidate.create(p,'existing')
p.update(candidate=c.name)
write(c.root/'reconstruction.json',{'status':'FAILED','pipeline':'codex-workspace/1','codex_session':{'session_mode':'RESUMED_THREAD'}})
write(c.root/'workspace/codex-session.json',{'thread_id':'synthetic'})
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.file_recovery.isEnabled() and not d.file_recovery.isHidden()
d.refresh_account=lambda:None
d.start_cli=lambda args:calls.append(args)
calls=[]
d.file_recovery.click()
d.launch()
assert calls[0][calls[0].index('--candidate')+1]=='existing'
assert '--recover-from-files' in calls[0]
assert not d.recover_from_files
d.close()
''')


def test_account_switch_uses_official_processes_and_same_private_home(tmp_path):
    qt_check(tmp_path,'''
import os,time
home=Path(sys.argv[1])/'private-auth';os.environ['REAL2SIM_CODEX_HOME']=str(home)
program=Path(sys.argv[1])/'codex'
program.write_text('#!'+sys.executable+'\\nimport os,sys\\nfrom pathlib import Path\\nh=Path(os.environ["CODEX_HOME"]);h.mkdir(exist_ok=True)\\nwith (h/"calls").open("a") as f:f.write(sys.argv[1]+"\\\\n")\\n')
program.chmod(0o700)
ui.codex_cli.executable=lambda:str(program);ui.codex_cli.capabilities=lambda p:{}
d=ui.ReconstructionDialog(p.root,sys.executable);d.account={'logged_in':True}
refreshed=[];d.refresh_account=lambda:refreshed.append(True)
d.authenticate();assert d.account is None
until=time.monotonic()+5
while d.auth_guard is not None and time.monotonic()<until:app.processEvents();time.sleep(.01)
assert d.auth_guard is None and refreshed
assert (home/'calls').read_text().splitlines()==['logout','login']
assert not list(p.root.rglob('auth.json'))
d.close()
''')


def test_failed_launch_never_reuses_previous_success_report(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
path=p.root/'scratch/agent'/d.candidate_name/'reconstruction.json';write(path,{'status':'VISUAL_DRAFT_REVIEWED'})
d.report_mtime=path.stat().st_mtime_ns;d.finished(1)
assert '실행 실패'in d.summary.toPlainText()and '완료'not in d.summary.toPlainText()
d.close()
''')


def test_pair_screen_uses_latest_saved_layout_and_resumes_its_candidate(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
c=Candidate.create(p,'earlier');p.update(candidate='earlier')
write(p.root/'input/reconstruction.yaml',{'candidate':'earlier','scene_state_id':'old'})
# The latest layout is still usable when its Capture is explicitly selected.
identity={'scene_id':'source','revision':'rev','manifest_sha256':'a'*64}
evidence=p.evidence;evidence['images']=[{'id':'pair_side','snapshot_id':'latest','scene_state_id':'new',
 'runtime_baseline':{'scene_identity':identity,'workspace_context':{'content_sha256':'a'*64}}}];write(p.root/'input/evidence.yaml',evidence)
d=ui.ReconstructionDialog(p.root,sys.executable,refit=True,capture_ids=['latest'])
name=d.candidate_name;assert name!='earlier'and d.configuration()['scene_state_id']=='new'
c=Candidate.create(p,name);info=c.info;info['source_revision']={'identity':identity};write(c.root/'candidate.json',info)
write(c.root/'reconstruction-config.yaml',d.configuration())
scene=c.scene;scene['reconstruction_state']={'id':'new'};write(c.root/'candidate_scene.yaml',scene);p.update(candidate=name)
d.close();again=ui.ReconstructionDialog(p.root,sys.executable,refit=True,capture_ids=['latest'])
assert again.candidate_name==name
again.close()
''')


def test_agent_ui_opens_existing_visual_record(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
assert hasattr(d,'evidence_button')
assert len(d.stage_labels)==5 and d.summary.isHidden()
assert not hasattr(d,'usage_timer') and 'Native' in d.stage_labels['fitting'][1]
from real2sim_builder.candidate import Candidate
from real2sim_builder.visual_evidence import record
c=Candidate.create(p,d.candidate_name);record(c,'01_scene_analysis','STOPPED',summary='retained')
opened=[]
ui.QDesktopServices.openUrl=lambda url:opened.append(url.toLocalFile())
d.open_evidence()
assert opened==[str(c.root/'evidence/index.html')]
d.close()
''')


def test_agent_progress_tracks_elapsed_time_and_requires_account(tmp_path):
    qt_check(tmp_path,'''
d=ui.ReconstructionDialog(p.root,sys.executable)
assert len(d.stage_labels)==5 and d.summary.isHidden()
assert not hasattr(d,'usage_timer')
commands=[];d.start_cli=lambda args:commands.append(args)
d.pending_start=True
d.account_result({'snapshot':{'version':'test','logged_in':False,'account':{},'models':[],'usage':[]}},0)
assert not commands and '로그인' in d.summary.toPlainText()
d.busy=lambda:True
d.started_at=100.0;clock=[130.0];ui.time.monotonic=lambda:clock[0]
for stage,key in [('CODEX ANALYSIS','analysis'),('CODEX_MODELING','modeling'),
                  ('SCENE_COMPOSITION','camera'),('FITTING','fitting'),('CHECKPOINT','checkpoint')]:
 p.update(status='RUNNING',stage=stage)
 d.update_progress()
 assert d.stage_labels[key][0].text().startswith('●')
 assert '현재 단계 00:00' in d.elapsed.text()
 clock[0]+=2;d.update_progress();assert '현재 단계 00:02' in d.elapsed.text()
assert '이번 실행 00:40' in d.elapsed.text()
d.busy=lambda:False;d.close()
''')


def test_fresh_agent_candidate_preserves_existing_checkpoint_and_stop(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
prior=Candidate.create(p,'auto_001')
cache=prior.root/'reconstruction/simfoundry/cache.json'
write(cache,{'5':{'pending':'retained'}})
write(prior.root/'reconstruction.json',{'pipeline':'simfoundry/1','status':'STOPPED'})
before=cache.read_bytes()
p.update(candidate='auto_001')
write(p.root/'input/reconstruction.yaml',{'candidate':'auto_001'})
p.control('stop')
d=ui.ReconstructionDialog(p.root,sys.executable)
commands=[]
d.start_cli=commands.append
def click(button):
 button.click()
 model={'model':'test','defaultReasoningEffort':'medium','supportedReasoningEfforts':[{'reasoningEffort':'medium'}]}
 d.account_result({'snapshot':{'version':'test','logged_in':True,'account':{},'models':[model],'usage':[]}},0)
assert not d.resume.isEnabled()
click(d.start)
assert commands[-1][3]=='auto_002'
assert read(Path(commands[-1][5]))['candidate']=='auto_002'
fresh=p.root/'scratch/agent/auto_002'
assert (fresh/'candidate.json').is_file() and not (fresh/'reconstruction/simfoundry/cache.json').exists()
assert read(p.root/'working/control.json')['command']=='resume'
assert cache.read_bytes()==before and not d.resume.isEnabled()
write(fresh/'reconstruction.json',{'pipeline':'codex-first/2','status':'STOPPED'})
p.update(candidate='auto_002')
d.close()
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.candidate_name=='auto_002' and d.resume.isEnabled()
assert [b.text() for b in (d.start,d.resume,d.stop)]==['새로 생성','이어서 실행','중단']
d.busy=lambda:True
d.controls()
assert not d.start.isEnabled() and not d.resume.isEnabled() and d.stop.isEnabled()
d.stop.click()
assert read(p.root/'working/control.json')['command']=='stop' and cache.read_bytes()==before
d.busy=lambda:False
d.close()
''')


def test_fresh_agent_warns_about_zero_eligible_captures_before_codex(tmp_path):
    from test_agent_workspace import scene_prepare_fixture
    from real2sim_builder.files import write

    project, _, _ = scene_prepare_fixture(tmp_path, 'Capture quality warning')
    write(tmp_path/'capture-warning-fixture.json', str(project.root))
    qt_check(tmp_path, '''
from copy import deepcopy
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox
from real2sim_builder.agent_workspace import initial_capture_availability

assert initial_capture_availability(p,{})==(False,False)
p=Project(read(Path(sys.argv[1])/'capture-warning-fixture.json'))
evidence=p.evidence
assert initial_capture_availability(p,{})==(True,True)
unusable=deepcopy(evidence)
for row in unusable['images']:
    if row.get('capture_manifest'):
        row['capture_quality_reasons']=['capture_quality_not_static']
p.write_evidence(unusable)
assert initial_capture_availability(p,{})==(True,False)
d=ui.ReconstructionDialog(p.root,sys.executable)
d.show()
app.processEvents()
launches=[]
queries=[]
def fake_account():
    queries.append(True)
    model={'model':'test','defaultReasoningEffort':'medium','supportedReasoningEfforts':[{'reasoningEffort':'medium'}]}
    d.account_result({'snapshot':{'version':'test','logged_in':True,'account':{},'models':[model],'usage':[]}},0)
d.refresh_account=fake_account
d.start_cli=launches.append
warnings=[]
def answer(button):
    dialog=app.activeModalWidget()
    if isinstance(dialog,QMessageBox):
        warnings.append(dialog.text())
        assert dialog.defaultButton()==dialog.button(QMessageBox.StandardButton.No)
        dialog.button(button).click()

QTimer.singleShot(0,lambda:answer(QMessageBox.StandardButton.No))
d.start.click()
assert warnings and '정합 적격 항목이 0건' in warnings[0] and 'PARTIAL_DRAFT' in warnings[0]
assert not queries and not launches and not d.pending_start
assert not list((p.root/'scratch/agent').glob('auto_*'))

QTimer.singleShot(0,lambda:answer(QMessageBox.StandardButton.Yes))
d.start.click()
assert len(warnings)==2 and len(queries)==1 and len(launches)==1, d.summary.toPlainText()
assert launches[0][0]=='reconstruct'

p.write_evidence(evidence)
d.start.click()
assert len(warnings)==2 and len(queries)==2 and len(launches)==2
d.close()
''')


def test_historical_reconstruction_selection_displays_evidence(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
for name, stage in [('auto_001',5),('auto_002',3)]:
 c=Candidate.create(p,name)
 write(c.root/'reconstruction/simfoundry/cache.json',{})
 write(c.root/'reconstruction.json',{'pipeline':'simfoundry/1','status':'STOPPED','failed_stage':stage})
 (c.root/'evidence').mkdir(exist_ok=True)
 (c.root/'evidence/index.html').write_text(name)
Candidate.create(p,'unrelated')
p.update(candidate='auto_002')
d=ui.ReconstructionDialog(p.root,sys.executable)
commands=[];d.start_cli=commands.append
assert d.candidate.count()==2 and d.candidate.currentData()=='auto_002'
d.candidate.setCurrentIndex(d.candidate.findData('auto_001'))
assert '중단' in d.candidate.currentText() and 'Stage 5' in d.candidate.currentText()
assert '이전 Reconstruction' in d.current.text() and not commands and p.state['candidate']=='auto_002'
opened=[];ui.QDesktopServices.openUrl=lambda u:opened.append(u.toLocalFile())
d.open_evidence()
assert opened==[str(p.root/'scratch/agent/auto_001/evidence/index.html')]
assert not d.resume.isEnabled()
d.busy=lambda:True;d.controls()
assert not d.candidate.isEnabled()
d.busy=lambda:False;d.close()
''')


def test_preselected_library_draft_is_available_for_first_agent_run(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
c=Candidate.create(p,'selected')
scene=c.scene
scene['objects']=[{'id':'mug','object_asset':{'user_selected':True}}]
write(c.root/'candidate_scene.yaml',scene)
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.candidate.currentData()=='selected'
assert d.resume.isEnabled()
commands=[];d.start_cli=commands.append
d.launch()
assert commands and commands[0][:4]==['reconstruct',str(p.root),'--candidate','selected']
d.close()
''')


def test_agent_history_resumes_agent_and_keeps_historical_candidate_read_only(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.candidate import Candidate
old=Candidate.create(p,'auto_001')
write(old.root/'reconstruction/simfoundry/cache.json',{})
write(old.root/'reconstruction.json',{'pipeline':'simfoundry/1','status':'STOPPED','failed_stage':5})
agent=Candidate.create(p,'auto_002')
write(agent.root/'reconstruction.json',{'pipeline':'codex-first/2','status':'STOPPED'})
p.update(candidate=agent.name)
d=ui.ReconstructionDialog(p.root,sys.executable)
assert 'Agent Real2Sim' in d.windowTitle() and d.candidate.currentData()==agent.name
assert d.resume.isEnabled()
d.candidate.setCurrentIndex(d.candidate.findData(old.name))
assert not d.resume.isEnabled() and '이전 Reconstruction' in d.current.text()
d.candidate.setCurrentIndex(d.candidate.findData(agent.name))
assert d.resume.isEnabled()
d.close()
''')
