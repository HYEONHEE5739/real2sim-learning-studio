"""Defaults and file semantics for the existing pipeline Recipe contract."""
from pathlib import Path
import yaml
from ..recipe import STAGE_SPECS
from .paths import output_path as output_path
from .paths import recipe_output_path


INPUTS = {
    'source': ('scene',),
    'annotation': ('dataset', 'scene'),
    'datagen': ('dataset', 'scene'),
    'train': ('dataset', 'training_config'),
    'simulation_evaluation': ('scene', 'engine_config', 'policy'),
    'offline_validation': ('dataset', 'policy'),
    'hub_download': ('repo_id', 'revision'),
    'hub_upload': ('artifact', 'repo_id', 'revision'),
    'real_evaluation': ('policy', 'scene', 'device_profile', 'calibration_profile', 'camera_config'),
}

_DRAFT_EXECUTION = {
    'source': dict(single_task='', env_num=1, num_episodes=10, episode_time_s=60.0,
                   reset_time_s=0.0, resume=False, device_effective_enabled=True),
    'annotation': dict(mode='auto', env_num=1, headless=True),
    'datagen': dict(seed=1047, env_num=1, num_episodes=100, max_attempts=200, resume=False, headless=True),
    'train': dict(mode='scratch'),
    'simulation_evaluation': dict(seed=1047, env_num=1, episodes=10, timeout_s=20.0,
                                  headless=True, task_instruction=''),
    'offline_validation': dict(batch_size=1, max_batches=10),
    'hub_download': dict(repo_type='dataset'),
    'hub_upload': dict(repo_type='dataset', parent_commit='', private=True),
    'real_evaluation': dict(strategy='base', mode='observe_only', duration_s=20.0, enable_motion=False),
}

DEFAULT_DECISION_FUNCTIONS = {
    'annotation': 'pick_place.annotation',
    'datagen': 'pick_place.v8_datagen',
    'simulation_evaluation': 'pick_place.v8_evaluation',
}


RECIPE_GUIDES = {
    'source': """# Source Demo 사용 안내
#
# 엔진과 Scene 버전을 선택하고 execution.single_task에 작업 문장을 씁니다.
# 저장 및 적용 → 데모 기록 시작 → Leader로 Sim 로봇 조작 → 저장 / 다음.
# 다시 찍으려면 폐기 / 다시를 누릅니다. 실제 Follower에는 명령을 보내지 않습니다.
# num_episodes는 추가할 시연 수입니다. env_num은 1로 둡니다.
# episode_time_s는 시연 제한 시간, reset_time_s는 다음 시연까지 대기 시간입니다. 단위는 초입니다.
# device_effective_enabled가 true이면 선택한 Scene의 관절 보정을 Sim 입력에 적용합니다.
# 같은 Scene과 엔진에서 기존 데모에 추가할 때만 그 폴더를 지정하고 resume을 true로 바꿉니다.
# scene.json에서 role이 task_object인 ID를 objects에 넣습니다. spawn이 recipe인 물체는 이때 생성됩니다.
# 기본 수집에는 functions를 비워 둡니다.
""",
    'annotation': """# Annotation 사용 안내
#
# 입력 Dataset에서 run.json이 있는 Source Demo 결과 폴더를 고릅니다.
# inputs.scene과 inputs.scene_revision, engine은 시연을 기록한 Scene 버전과 엔진에 맞춥니다.
# 선택한 버전의 scene.json에서 objects 아래에 있는 물체 ID를 확인합니다.
# functions.acceptance.params.object에는 실제 집은 물체 ID, target에는 놓을 곳의 ID를 적습니다.
# pick_place.annotation은 안정적인 잡기와 목표 안에 물체가 정지했는지 확인합니다.
# execution.mode가 auto이면 재생 중에 이벤트를 판정합니다.
# manual이면 일시정지와 한 스텝으로 확인하고 Event 표시에서 grasp 프레임을 지정합니다.
# 완료한 결과 폴더를 Mimic / Datagen의 입력 Dataset으로 선택합니다.
""",
    'datagen': """# Mimic / Datagen 사용 안내
#
# inputs.dataset에는 Annotation 결과 폴더를 지정합니다.
# Dataset 선택 시 기록에 맞는 Scene과 엔진을 찾습니다. 등록된 Revision을 그대로 사용하세요.
# engine은 Annotation과 같아야 합니다. 엔진을 바꾸려면 02 Annotation에서 먼저 해당 엔진으로 재생하세요.
# DataGen은 Annotation에 기록된 Physics 설정과 활성 물체 목록을 사용합니다.
# execution.num_episodes는 추가할 성공 에피소드 수입니다. max_attempts는 전체 시도 상한입니다.
# seed는 재현용 난수값입니다. 처음에는 env_num: 1과 작은 목표값으로 확인하세요.
# 기존 출력에 이어 생성할 때만 같은 output.directory와 resume: true를 사용합니다.
#
# functions.acceptance의 pick_place.v8_datagen은 잡기와 최종 배치를 판정합니다.
# params.object / target에 Annotation과 같은 물체 ID를 입력합니다.
""",
    'train': """# 모델 학습 사용 안내
#
# inputs.dataset은 Data Curation에서 LeRobot Export한 학습 Dataset 폴더입니다.
# inputs.training_config는 공식 LeRobot Training JSON입니다. 모델 종류와 steps 등은 그 JSON에서 설정합니다.
# Training JSON의 dataset.root와 output_dir을 Recipe의 Dataset과 출력 경로에 맞춥니다.
# 처음 학습은 execution.mode: scratch를 사용합니다.
# finetune은 inputs.policy와 Training JSON의 policy.pretrained_path에 같은 초기 모델을 지정합니다.
# resume는 inputs.checkpoint에 이전 Checkpoint를 지정하고 Training JSON의 resume도 true로 맞춥니다.
# resume에서는 이전 Checkpoint와 동일한 Dataset과 더 큰 누적 steps를 사용합니다.
""",
    'simulation_evaluation': """# Sim 평가 사용 안내
#
# inputs.scene과 Scene 버전에서 평가할 환경을 고릅니다. 등록 Scene이면 Physics 설정이 연결됩니다.
# inputs.policy에 학습 결과의 Checkpoint 또는 pretrained_model 폴더를 지정합니다.
# execution.episodes는 평가 횟수, timeout_s는 에피소드 시간 제한(초), seed는 재현용 난수값입니다.
# task_instruction에는 정책에 전달할 작업 문장을 씁니다. 학습할 때 사용한 작업 문장을 권장합니다.
#
# functions.success의 pick_place.v8_evaluation은 물체가 목표 안에 들어가 정지했는지 판정합니다.
# params.object / target에는 선택한 Scene에서 조작할 물체와 목적지의 ID를 씁니다.
# 잡기와 배치 수치를 추가 기록할 때 pick_place.stable_grasp (signals.grasp),
# pick_place.v8_metrics (metrics)를 선언할 수 있습니다.
""",
    'offline_validation': """# Offline Validation 사용 안내
#
# inputs.dataset에 LeRobot으로 Export한 검증 Dataset 폴더를,
# inputs.policy에 평가할 Checkpoint 또는 pretrained_model 폴더를 지정합니다.
# 정책이 순서대로 한 프레임씩 처리하므로 batch_size는 1로 고정됩니다. max_batches로 검증할 프레임 수를 정합니다.
# 저장된 샘플에 정책을 실행해 예측 Action과 기록 Action을 비교합니다.
""",
    'hub_download': """# Hub 다운로드 사용 안내
#
# inputs.repo_id는 owner/repository 형식입니다.
# execution.repo_type에 dataset 또는 model을 지정합니다.
# UI에서 Revision을 조회한 뒤 inputs.revision을 확인한 커밋 SHA로 저장하세요.
# output.directory는 다운로드 결과 기록이 들어갈 새 폴더입니다. 받은 자료 경로는 결과에 표시됩니다.
""",
    'hub_upload': """# Hub 업로드 사용 안내
#
# inputs.artifact는 완성된 LeRobot Dataset 폴더 또는 공식 Policy 폴더입니다.
# inputs.repo_id에는 기존 Hub 저장소를, inputs.revision에는 업로드할 브랜치를 지정합니다.
# execution.repo_type에 dataset 또는 model을 지정합니다.
# Revision 조회로 얻은 parent_commit과 private 설정을 확인한 뒤 명시적으로 업로드를 승인합니다.
# output.directory에는 업로드한 커밋과 URL이 기록됩니다.
""",
    'real_evaluation': """# Real Evaluation 사용 안내
#
# inputs.policy에 검증할 학습 Checkpoint 또는 pretrained_model 폴더를 지정합니다.
# 실제 장치에 맞는 Scene Revision, Follower 장치 Profile, 하드웨어 캘리브레이션, Camera 설정을 연결합니다.
# execution.task_instruction에는 정책에 전달할 실제 작업 문장을 씁니다.
# 처음에는 observe_only와 enable_motion: false에서 관측과 추론을 확인합니다.
# execute는 명령 매핑 검증과 시작 확인이 필요하며 enable_motion: true와 함께 설정됩니다.
# 승인 후에는 현재 자세에서 출발해 처음 0.25초 동안 허용 변화량을 높입니다.
# 활성 관절 보정 프로필을 사용합니다. 앱의 중단 버튼은 새 목표 송신을 끊습니다.
# base는 duration_s 동안 실행하고 요약만 남깁니다. 회차 저장·폐기는 episodic에서 가능합니다.
# episodic은 episodes, max_frames, 선택적인 회차별 timeout_s를 사용합니다. 기존 파일은 회차 평가입니다.
# 필요할 때 max_joint_delta_rad(기본 0.05), max_joint_speed_rad_s(기본 0.5),
# inference_timeout_s(기본 0.1)로 실행 한계를 지정합니다.
""",
}

PLACEMENT_GUIDE = """#
# 시작 위치를 정할 때 objects에 Scene의 작업 물체 ID를 적습니다.
# placement.fixed_xy는 고정 위치, placement.random_xy는 지지면 위 무작위 위치입니다.
# placement.random_workspace는 작업판 안에서 무작위 위치를 고릅니다. workspace에 작업판 ID를 씁니다.
# params.support는 scene.json의 supports ID, frame은 그 지지면의 placement_frame_id입니다.
# fixed_xy의 params.xy_m은 해당 frame의 X/Y 위치이며 단위는 m입니다.
# yaw_rad는 frame의 로컬 Z축 기준 각도이며 단위는 rad입니다. 0이면 frame 축과 나란히 놓습니다.
# 3D 물체 배치에서 rules: collision_contact로 저장하면 실제 충돌면에 놓습니다.
# surface_object는 support 위 작업판 ID, Random Area의 bounds_m은 [[x_min, y_min], [x_max, y_max]]입니다.
"""


def with_recipe_guide(stage, text):
    guide = RECIPE_GUIDES[stage]
    if guide.splitlines()[0] in text.splitlines():
        return text
    if STAGE_SPECS[stage].allows_objects:
        guide += PLACEMENT_GUIDE
    return guide + """#
# 한 단계마다 공백 두 칸을 들여쓰고, 경로나 문장은 필요하면 따옴표로 감쌉니다.
# 상대 경로는 저장된 YAML 파일이 있는 폴더 기준입니다.
# 새 실행의 output.directory를 지정하고 저장 및 적용을 누릅니다. 준비 완료 후 단계에서 시작합니다.

""" + text


def recipe_draft(stage, workspace, engine):
    spec = STAGE_SPECS[stage]
    data = dict(schema_version=1, stage=stage)
    if spec.requires_engine:
        data['engine'] = engine
    data.update(inputs=dict.fromkeys(INPUTS[stage], ''), execution=dict(_DRAFT_EXECUTION[stage]),
                output={'directory': str(recipe_output_path(workspace, stage))})
    if 'inference_device' in spec.optional_execution:
        data['execution']['inference_device'] = 'cuda:0'
    functions = {}
    if spec.decision_role:
        functions[spec.decision_role] = {
            'function': DEFAULT_DECISION_FUNCTIONS[stage], 'params': {'object': '', 'target': ''},
        }
    # Keep the section order of existing YAML templates.
    if 'acceptance' in functions:
        data['functions'] = functions
    if spec.allows_objects:
        data['objects'] = {}
    if spec.function_roles:
        data.setdefault('functions', functions)
    return data


def default_script(stage, workspace, engine):
    data = recipe_draft(stage, workspace, engine)
    return with_recipe_guide(stage, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def rebase_paths(data, base):
    """Keep the selected paths when saving a draft in a different directory."""
    def local(value):
        if not isinstance(value, str) or not value or value.startswith('hf://') or Path(value).is_absolute():
            return value
        return str((base / value).resolve())

    inputs = data.get('inputs', {})
    for key, value in inputs.items():
        if key not in ('repo_id', 'revision', 'scene_revision'):
            inputs[key] = [local(item) for item in value] if isinstance(value, list) else local(value)
    output = data.get('output', {}).get('directory')
    if output and not Path(output).is_absolute():
        destination = base / output
        # Even a dangling link occupies the requested output name.
        data['output']['directory'] = str(destination.parent.resolve() / destination.name)
    return data


def calibration_note(ref, stage, inputs, execution, *, prepared=False):
    """Explain the coordinate boundary of the selected stage and mode."""
    if not isinstance(ref,dict):
        return '하드웨어 캘리브레이션 선택 필요'
    if ref.get('device_id'):
        version = 'Follower '+ref['device_id']
    elif ref.get('set_id') and ref.get('revision'):
        version = f"보정 {ref['set_id'][-8:]}/{ref['revision']}"
    else:
        return '하드웨어 캘리브레이션 선택 필요'
    if stage == 'paired_session':
        return version + ' · Sim 표시용 · Teleop 명령 미적용'
    if stage == 'source' and inputs.get('source_dataset'):
        return version + ' · 기록 재생 · 추가 변환 없음'
    if stage not in ('source', 'real_evaluation'):
        return version + ' · Sim 절대 rad · 추가 변환 없음'
    if ref.get('correction'):
        version += ' · ' + ref['correction']
    elif not execution.get('device_effective_enabled', True):
        version += ' · Real/Sim 보정 캘리브레이션 꺼짐'
    elif prepared and 'device_effective_calibration' not in inputs:
        version += ' · Real/Sim 보정 캘리브레이션 미적용'
    elif stage == 'source':
        version += ' · Real/Sim 보정 캘리브레이션 1회' if prepared else ' · Real/Sim 보정 캘리브레이션 사용 시 1회'
    if stage == 'source':
        return version + ' · Leader → Sim 목표'
    usage = {
        'execute': '측정 → Sim · 구동 승인 후 역변환',
        'observe_only': '측정 → Sim · 관측 전용 · 전송 없음',
        'offline': '오프라인 좌표 검사 · 전송 없음',
        'gripper_once': '측정 → Sim · 승인 후 그리퍼만 1회',
        'fake_all': '가상 장치 · 실물 전송 없음',
    }.get(execution.get('mode','observe_only'), '실행 방식 확인 필요')
    return version + ' · ' + usage


def prepared_scene_log(plan):
    inputs = plan.get('resolved_inputs', {})
    scene = inputs.get('scene')
    if not scene:
        return None
    project = inputs.get('source_project_binding') or inputs.get('scene_project_binding') or {}
    title = ' / '.join(part for part in (project.get('name'), scene.get('identity', {}).get('revision')) if part)
    message = '실행 Scene · ' + (title + ' · ' if title else '') + scene['path']
    if ref := inputs.get('calibration_set'):
        execution = plan.get('effective_settings', {}).get('execution', {})
        message += ' · ' + calibration_note(ref, plan['stage'], inputs, execution, prepared=True)
    return message
