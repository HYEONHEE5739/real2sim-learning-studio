# 아키텍처와 코드 읽기

하나의 시연에서 관절값이 어떻게 바뀌는지 따라가면 구조가 보인다. 처음에는 **Leader의 팔꿈치 한 축**을 고른다. 값을 읽는 곳, 단위가 바뀌는 곳, 실제로 적용된 값을 저장하는 곳을 순서대로 확인한다.

## 패키지 세 개의 역할

| 패키지 | 입력과 출력 | 처음 읽을 파일 |
| --- | --- | --- |
| `scene_contract` | 센서·모터 기준과 Scene의 파일 구조를 정의한다. | [관절 변환](../scene_contract/src/scene_contract/so101.py), [보정본](../scene_contract/src/scene_contract/calibration_set.py), [패키지 판독](../scene_contract/src/scene_contract/package.py) |
| `real2sim_builder` | 사진, 실측 자세, 자산을 받아 검토할 Scene을 만든다. | [프로젝트](../real2sim_builder/src/real2sim_builder/project.py), [제작 흐름](../real2sim_builder/src/real2sim_builder/automation.py), [내보내기](../real2sim_builder/src/real2sim_builder/export.py) |
| `robot_learning_workbench` | UI에서 실행 설정을 만들고 로봇, 시뮬레이터, 데이터, 정책을 연결한다. | [앱 진입점](../robot_learning_workbench/src/robot_learning_workbench/ui/app.py), [단계 정의](../robot_learning_workbench/src/robot_learning_workbench/recipe.py), [실행기](../robot_learning_workbench/src/robot_learning_workbench/run.py) |

`src/`에 패키지 코드가 있고 각 패키지의 `tests/`에는 호출 예시와 실패 조건이 있다. 로봇과 엔진 양쪽에서 공통으로 쓰는 수식은 `scene_contract`에서 먼저 찾는다.

## 버튼을 누르면 어떤 코드가 실행될까?

1. [시작 스크립트](../run_workbench_ui.sh)가 Qt와 백엔드 Python, 작업공간을 결정한다. `ui/`에서 선택한 값을 Recipe에 반영한다.
2. `recipe.py`의 `STAGE_SPECS`에서 단계 이름으로 필수 입력과 실행 함수를 찾는다. `prepare_recipe`는 [recipe_inputs.py](../robot_learning_workbench/src/robot_learning_workbench/recipe_inputs.py)를 통해 이번 실행에 필요한 파일을 결정한다.
3. `run.py`가 실행 준비와 Worker 수명주기를 관리한다. [ipc.py](../robot_learning_workbench/src/robot_learning_workbench/ipc.py)는 UI와 Worker 사이의 명령과 상태를 정의한다.
4. `engines/mujoco` 또는 `engines/isaac`가 물리 스텝과 렌더링을 맡는다. 실물 작업은 `robot/`을 거친다. [data/native.py](../robot_learning_workbench/src/robot_learning_workbench/data/native.py)가 실행과 시도 기록을 관리한다.
5. Studio가 시작한 작업이 끝나면 마지막 이벤트와 종료 코드를 확인한다. [실행 요약](../robot_learning_workbench/src/robot_learning_workbench/run_archive.py)이 해당 작업의 임시 기록을 정리한다. [결과 목록](../robot_learning_workbench/src/robot_learning_workbench/results.py)은 저장 폴더의 요약으로 실행을 찾는다. 경로를 다시 사용하더라도 이전 화면은 실행 ID가 달라진 결과를 열 수 없다.

## 초기 Scene에서 학습용 Scene으로

[초기 Scene 제작](../real2sim_builder/src/real2sim_builder/automation.py)에서 내보낸 버전을 [Real / Sim](../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py)에서 연다. [Teleop 녹화와 원본 검사](../robot_learning_workbench/src/robot_learning_workbench/robot/p2_video.py)와 [승인 이미지 판독 및 로컬 정합](../robot_learning_workbench/src/robot_learning_workbench/robot/recording_refit.py)은 별도의 단계다. [수치 계산](../real2sim_builder/src/real2sim_builder/calibration/markerless.py)은 정합용 자세와 검증용 자세를 분리한다. 발행할 때는 새 카메라 자세를 Scene에 저장하고 팔 5축 보정은 해당 버전의 `real_sim_calibration.json`에 저장한다. 하드웨어의 영점과 그리퍼 측정값은 유지한다.

## 직접 따라갈 세 가지 경로

### 관절값 한 개

[devices.py](../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py)에서 `Present_Position`을 찾는다. `so101.py`의 `PrecisionMapper.raw_to_observation`이 홈 오프셋이 반영된 정수를 rad로 읽는다. [supervised.py](../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)에서 Leader 요청, Follower 실측, 보낼 수 있는 목표를 비교한다. `urdf_to_raw`가 정수 명령을 만든다.

측정값이 보정 범위를 1 RAW 넘을 때 실제 측정값, 허용할 관측, 전송할 목표가 각각 얼마인지 적어 본다. [보정 문서](calibration-and-feedback.md)의 예제와 비교한다.

### 시연 프레임 한 장

[MuJoCo Source](../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py)와 [Isaac Source](../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py)에서 같은 프레임의 요청각, 적용 목표, 관측각을 찾는다. [recording.py](../robot_learning_workbench/src/robot_learning_workbench/data/recording.py)의 `record_frame`과 [LeRobot 내보내기](../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py)를 읽고 어떤 필드가 학습의 `action`이 되는지 확인한다.

### 실패한 에피소드 한 개

[큐레이션](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py)에서 판정을 확인한다. [placement_coverage.py](../robot_learning_workbench/src/robot_learning_workbench/data/placement_coverage.py)가 시작 좌표를 구역별로 집계한다. 추가 데이터를 학습에 반영한 뒤 [experiment.py](../robot_learning_workbench/src/robot_learning_workbench/learning/experiment.py)에서 두 평가가 비교 가능한 이유를 확인한다.

## 처음 읽을 때 알아둘 용어

- **Recipe**는 한 작업의 설정 파일이다. YAML 경로는 설정 파일 기준으로 해석한다.
- **Candidate**는 수정하고 비교하는 제작 초안이다. **Revision**은 내보낸 하나의 버전이다.
- **Run**은 한 번의 실행이고 **Episode**는 시연이나 평가 한 회다. 실패한 시도 중에는 에피소드가 저장되지 않은 것도 있다.
- **Mapper**는 엔코더와 관절각을 변환한다. **Policy**는 관측으로부터 다음 행동을 계산한다.
- **검증용 자세**는 보정 계산에 쓰지 않은 자세다. 정책의 독립 성능 평가는 별도의 작업 조건과 시연을 사용한다.
