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

[시작 스크립트](../run_workbench_ui.sh)가 Qt와 백엔드 Python, 작업공간을 정한다. 화면에서 편집하는 동안에는 현재 설정을 미리 보여 준다. **상세 검사**를 직접 누르면 해당 시점의 파일과 의존성을 따로 검사한다. Hub 업로드에서는 전송할 파일과 대상 저장소를 확인하고 동의한다.

```text
Studio   ui/workflow.py ─────┐
         ui/session_client.py ┴─ ui/operations.py → start ─┐
CLI      robot-learning-workbench run ─────────────────────┴─ run.start_request
                                                              ↓
         저장한 YAML 1회 해석 → run.start → 출력 위치 예약 → Worker
                                                              ↓
         입력 준비 1회 ← recipe_inputs.resolve_recipe_inputs ← recipe.prepare_recipe
                  ↓
         단계 실행 → ipc 상태·이벤트·명령 → 종료 확인 → Studio 결과 요약
```

1. [시작 요청](../robot_learning_workbench/src/robot_learning_workbench/run.py)은 저장한 Recipe의 경로와 기준 폴더, 단계, 정규화된 옵션, 출력 경로, 선택한 작업 모듈과 요청 ID를 고정한다. 시작 전에 바꾼 설정은 새 실행에 반영한다. 화면에서 확인한 출력 위치, 실물 연결 대상이나 전송 대상이 바뀌면 다시 확인한다. 실행 중에 YAML을 수정해도 이미 시작한 작업은 계속 같은 설정을 쓴다.
2. Worker는 요청 JSON의 구조와 전달 상태를 검사한다. [입력 준비](../robot_learning_workbench/src/robot_learning_workbench/recipe_inputs.py)에서 고른 Scene과 데이터, 사용 장치의 보정값을 읽는다. 이후에는 같은 실행의 준비 결과를 공유한다. 카메라를 연결하면 연결된 장치를, 실물 명령 전에는 적용할 보정과 승인 상태를 확인한다.
3. [STAGE_SPECS](../robot_learning_workbench/src/robot_learning_workbench/recipe.py)의 `interface`와 `guide`가 화면과 안내를 정한다. 일반 실행에는 학습과 평가가 있다. `convert`와 `merge`는 데이터 선별·혼합 화면에서 발행한다. `real_sim`은 저장 입력의 오프라인 검사이고, `paired_session`이 Real / Sim의 관측·Teleop 녹화를 맡는다. 정지 사진은 Scene Prepare에서 저장한다.
4. [작업 모듈](../robot_learning_workbench/src/robot_learning_workbench/tasks/registry.py) 목록에는 설치한 `robot_learning_workbench.tasks.placement`와 `robot_learning_workbench.tasks.pick_place`를 지정할 수 있다. 실행에 필요한 함수가 있는 모듈만 가져온다. 별도로 신뢰한 외부 모듈은 Python에서 직접 `load_registry`에 넘긴다. Recipe나 Worker 요청에 Python 코드를 넣을 수 없다.
5. 각 엔진은 자신이 여는 모델과 센서를 확인하고 물리 스텝과 렌더링을 수행한다. [Native 저장기](../robot_learning_workbench/src/robot_learning_workbench/data/native.py)가 회차와 시도를 기록한다. Studio는 마지막 이벤트를 소비하고 프로세스 종료와 출력 소유권을 확인한 뒤 [실행 요약](../robot_learning_workbench/src/robot_learning_workbench/run_archive.py)을 쓴다. [저장 위치와 수명](WORKBENCH_RUNS_LAYOUT.md)을 참고한다.

### CLI와 실행 중 제어

[CLI](../robot_learning_workbench/src/robot_learning_workbench/cli.py)에서 `validate <recipe>`는 설정 형식을, `prepare <recipe>`는 실행 입력까지 검사한다. `run <recipe> --request-id <id>`가 돌려주는 `run_id`, `request_id`, `run_dir`을 함께 보관한다. 상대 입력·출력은 Recipe가 실제로 저장된 폴더 기준이다. 작업 함수를 쓰면 `--task-modules <yaml>`에 사용할 내장 모듈 목록을 지정한다.

Hub 업로드는 매번 터미널에서 대상 저장소, 공개 범위, 브랜치, 부모 커밋 또는 첫 업로드 여부와 전송 파일을 확인하고 `UPLOAD`를 입력한다. 비대화식 호출은 차단한다. Studio는 같은 파일과 대상을 화면에서 확인한다. 승인 뒤 내용이 바뀌면 다시 확인해야 하며 동의 여부는 Script에 저장하지 않는다.

| CLI | [Python 제어 API](../robot_learning_workbench/src/robot_learning_workbench/ipc.py) | 확인할 값 |
| --- | --- | --- |
| `status <run_dir>` | `read_status(run_dir)` | 상태, 단계, 진행률, 마지막 이벤트 번호, 오류와 종료 코드 |
| `events <run_dir> --after-seq <n>` | `read_events(run_dir, after_seq=n)` | 이벤트 목록과 다음 조회에 쓸 `next_seq` |
| `command <run_dir> --id <id> --kind <kind>` | `send_command(handle, command)` | 접수 상태, 적용된 시점과 거부 사유. 저장·폐기 등 회차별 명령에는 대상 회차를 지정한다. |

명령 본문은 `command_id`, `kind`, `payload`, 필요한 경우 `episode_id`와 `env_index`를 포함한다. 재전송할 때는 같은 명령 ID와 내용을 쓴다. 요청 접수와 실제 적용은 별개다. 작업 종료만으로 학습 목표 달성이나 평가 성공을 판정할 수 없다. 출력 이름을 재사용하더라도 이전 실행의 명령은 새 실행으로 넘어가지 않는다.

## 초기 Scene에서 학습용 Scene으로

[초기 Scene 제작](../real2sim_builder/src/real2sim_builder/automation.py)에서 내보낸 버전을 [Real / Sim](../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py)에서 연다. [Teleop 녹화와 원본 검사](../robot_learning_workbench/src/robot_learning_workbench/robot/p2_video.py)와 [승인 이미지 판독 및 로컬 정합](../robot_learning_workbench/src/robot_learning_workbench/robot/recording_refit.py)은 별도의 단계다. [수치 계산](../real2sim_builder/src/real2sim_builder/calibration/markerless.py)은 정합용 자세와 검증용 자세를 분리한다. 발행할 때는 새 카메라 자세를 Scene에 저장하고 팔 5축 보정은 해당 버전의 `real_sim_calibration.json`에 저장한다. 하드웨어의 영점과 그리퍼 측정값은 유지한다.

Scene 발행으로 사용할 수 있는 정방향 보정은 관측·시뮬레이션에 적용한다. 실물 정책 구동에는 [Real Evaluation 화면](../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py)에서 관측 전용 결과의 **역변환 검증·승인**을 연다. 독립 자세와 현장 근거, 목표 대비 잔차와 제한된 축을 검토한다. [승인과 취소](../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py)는 현재 장치의 `capture.yaml` 안에 `inverse_approval`을 저장하거나 제거한다. 승인 저장에는 모터 명령이 없다. 실제 `execute`와 `gripper_once`에서는 검토한 변환의 유효성과 이번 동작에 대한 현장 동의를 각각 확인한다.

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
