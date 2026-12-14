"""Defaults and file semantics for the existing pipeline Recipe contract."""
from pathlib import Path
import uuid
import yaml
from ..recipe import STAGE_SPECS
from .paths import output_path as output_path
from .paths import recipe_output_path


INPUTS = {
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
    'hub_upload': dict(repo_type='dataset', parent_commit='', private=True, confirm_upload=False),
    'real_evaluation': dict(strategy='base', mode='observe_only', duration_s=20.0, enable_motion=False),
}

DEFAULT_DECISION_FUNCTIONS = {
    'annotation': 'pick_place.annotation',
    'datagen': 'pick_place.v8_datagen',
    'simulation_evaluation': 'pick_place.v8_evaluation',
}


RECIPE_GUIDES = {
    'annotation': """# Annotation 사용 안내
#
# 처음 시작하기
# Source Demo에 저장된 동작과 초기 물체 배치를 시뮬레이션에서 재생해 잡기·놓기 이벤트를 기록합니다.
# 지금 예제의 작업은 red_block을 집어 가까운 컵 cup_1 안에 놓는 동작입니다.
# schema_version은 파일 형식 버전(현재 1)이고 stage는 실행 단계(여기서는 annotation)입니다.
# inputs.dataset, inputs.scene, inputs.scene_revision, params의 두 ID와 output.directory를 확인하세요.
# 아래에서 점으로 이어 쓴 이름은 YAML의 계층을 뜻합니다. 예를 들어 inputs.dataset은
# inputs 아래 두 칸 들여쓴 dataset 항목입니다.
#
# 1. Source Dataset과 Scene 연결
# inputs.dataset에는 run.json이 있는 Source Demo 결과 폴더를 씁니다. 이 작업의 폴더명은 red_to_cup_1_10입니다.
# 입력 Dataset 버튼으로 폴더를 고르면 기록에 맞는 Scene Revision과 엔진을 불러옵니다.
# 직접 작성할 때 inputs.scene은 project.yaml이 있는 Scene 프로젝트 폴더를 지정하세요.
# inputs.scene_revision은 시연이 기록된 Scene 버전입니다. 이 데이터는 refit_001-cup-ids를 사용합니다.
# engine도 Source와 같은 mujoco로 시작하세요. 이름이 비슷한 다른 버전을 고르면 재생 검증에서 차단됩니다.
# 시연의 Episode ID와 개수는 입력 데이터셋에서 읽습니다. 이번 입력에는 10개가 들어 있습니다.
#
# 2. 집을 물체와 목적지 ID 확인
# ID는 선택한 Revision의 scene.json에서 최상위 objects 아래에 있는 이름입니다.
# 이 프로젝트에서는 exports/refit_001-cup-ids/scene.json을 열어 확인할 수 있습니다.
# 이 Scene의 ID
#   red_block   빨간 블록. 이번 Source 10개에서 사용한 조작 물체입니다.
#   green_block 초록 블록. blue_block 파란 블록. 이 Scene에는 있으며 다른 시연에서 선택할 수 있습니다.
#   cup_1       가까운 컵. 이번 Source 10개의 목적지입니다.
#   cup_2       먼 컵. 실제로 먼 컵에 놓은 Source를 Annotation할 때 목표로 사용합니다.
#   desk, paper 책상과 작업판. 이 Recipe의 컵 안에 놓기 목적지는 cup_1입니다.
# functions.acceptance.function에는 컵 안에 놓기용 pick_place.annotation을 사용합니다.
# functions.acceptance.params.object에는 Source에서 실제 집은 물체 ID인 red_block을 적습니다.
# functions.acceptance.params.target에는 놓은 컵 ID인 cup_1을 적습니다.
# object_paper는 좌표계 이름이고 printed_cup은 Library 모델 이름입니다. 물체 ID는 위 목록을 사용하세요.
# 초기 물체의 위치·각도와 로봇 자세는 Source에서 읽어 재생합니다.
#
# 3. 실행 모드와 성공 판정
# execution.mode는 auto, env_num은 1로 시작하세요. env_num은 동시에 재생하는 환경 수입니다.
# auto는 안정적으로 잡은 기록이 있고, 마지막에 블록이 지정 컵 안에서 정지한 시연의 이벤트를 저장합니다.
# manual은 물리 판정과 함께 수동 표시도 사용합니다. 재생 중 일시정지·한 스텝으로 확인한 뒤
# Event 표시에서 grasp 프레임 하나를 지정하세요. 건너뛸 시연은 Episode 건너뛰기를 누릅니다.
# headless: true는 별도 시뮬레이터 창을 띄우지 않는 설정입니다. Studio에서 재생 화면을 확인할 수 있습니다.
# 컵 넣기에서는 아래 선택 항목을 생략해 기본 판정을 사용하세요.
#   relation: contained_and_settled  컵 내부 형상으로 판정합니다.
#   max_speed_m_s: 0.03             최종 블록 속도가 이 값(m/s)보다 작아야 합니다.
#   bounds_m                        inside_region_and_settled에서 쓰는 대상 로컬 범위입니다.
# 범위를 직접 지정하는 경우 bounds_m의 형식은 [[x_min, y_min, z_min], [x_max, y_max, z_max]]이며 단위는 m입니다.
#
# 4. 결과 폴더와 실행 순서
# output.directory는 이번 Annotation 결과를 쓸 새 폴더입니다. 재실행할 때는 새 이름을 지정하세요.
# 저장 및 적용 후 실행 준비됨이 표시되면 Annotation 시작을 누르세요.
# 완료되면 이 결과 폴더를 03 Mimic / Datagen의 입력 Dataset으로 선택합니다.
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
# params.object / target에 Annotation과 같은 물체 ID를 입력합니다. 예시 red_block / cup_1.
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
# params.object / target에는 Scene ID를 씁니다. 예시 red_block / cup_1.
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
# 실제 장치에 맞는 Scene Revision, Follower 장치 Profile, Precision Profile, Camera 설정을 연결합니다.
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
    inputs = ('scene',) if stage == 'source' else INPUTS[stage]
    data = dict(schema_version=1, stage=stage)
    if spec.requires_engine:
        data['engine'] = engine
    data.update(inputs=dict.fromkeys(inputs, ''), execution=dict(_DRAFT_EXECUTION[stage]),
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


def rebase_paths(data,base):
    """Keep relative input/output meaning when saving the same script elsewhere."""
    for key,value in data.get('inputs',{}).items():
        if key in ('repo_id','revision','scene_revision')or not value:continue
        if isinstance(value,str)and not value.startswith('hf://')and not Path(value).is_absolute():data['inputs'][key]=str((base/value).resolve())
    output=data.get('output',{}).get('directory')
    if output and not Path(output).is_absolute():data['output']['directory']=str((base/output).resolve())
    return data


def calibration_note(ref, stage, inputs, execution, *, prepared=False):
    """Explain the coordinate boundary of the selected stage and mode."""
    if not isinstance(ref, dict) or not isinstance(ref.get('set_id'), str) or not ref.get('revision'):
        return '보정본 식별 정보 확인 필요'
    version = f"보정 {ref['set_id'][-8:]}/{ref['revision']}"
    if stage == 'paired_session':
        return version + ' · Sim 표시용 · Teleop 명령 미적용'
    if stage == 'source' and inputs.get('source_dataset'):
        return version + ' · 기록 재생 · 추가 변환 없음'
    if stage not in ('source', 'real_evaluation'):
        return version + ' · Sim 절대 rad · 추가 변환 없음'
    if not execution.get('device_effective_enabled', True):
        version += ' · Sim / Real 오차 보정 꺼짐'
    elif prepared and 'device_effective_calibration' not in inputs:
        version += ' · Sim / Real 오차 보정 미적용'
    elif stage == 'source':
        version += ' · Sim / Real 오차 보정 1회' if prepared else ' · Sim / Real 오차 보정 사용 시 1회'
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
