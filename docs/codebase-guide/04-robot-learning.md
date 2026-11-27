# 04. Workspace Pipeline의 로봇학습 흐름

Agent가 저장한 Scene은 로봇학습의 환경 입력이다. **Capture는 특정 자세에서 찍은 관측**, **Source Episode는 여러 Step의 상태·행동·결과를 모은 시연**이다. 사진으로 잘 맞춘 Scene이라도 접촉을 계산할 수 있는 Native Physics 프로필, 실행할 Task, 올바른 제어 Mapping을 갖춰야 Source와 학습 기반 평가에 사용할 수 있다. 이 장의 단계는 현재 코드 실행 경로이며 05장의 저장 결과는 특정 Agent 장면의 검증 범위다. [Native 등록 판정](../../real2sim_builder/src/real2sim_builder/registration.py#L8) · [현재 검증 범위](05-bug-fixes-explained.md)

## UI → 실행 계약 → Worker

`SourcePage`, `WorkflowPage`, `CurationPage`는 시연, 작업 실행과 검토의 진입점이다. 사용자가 선택한 Scene, 엔진, Task, 입력과 출력을 Recipe가 묶는다. `prepare_recipe()`는 등록된 함수, Scene identity, Dataset 경로 및 출처, 실행 설정을 검증해 `PreparedRun`을 만든다. R03의 `start()`가 Worker 요청을 저장하고 별도 프로세스를 실행한다. Worker가 입력 SHA를 다시 확인한 뒤 `_run_stage()`가 해당 엔진의 Python 함수에 전달한다. [Source UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_page.py#L13) · [Workflow UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py#L179) · [Curation UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py#L17) · [Recipe 준비](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L370) · [Worker 실행](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L448)

| 작업 | 받는 것과 돌려주는 것 |
|---|---|
| Source | 준비된 Native Scene, 엔진, 초기 자세 및 실행 조건을 받아 제어 입력·측정 상태·영상·Task 신호를 기록한다. Leader 시연과 저장 시연 재생의 출처를 구분한다. [MuJoCo Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L198) · [저장 시연 재생](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L284) |
| Annotation | Source Episode를 재생하고 Task에 지정한 단계 표식과 성공 조건을 평가한다. 예를 들어 잡기와 놓기 구간의 신호가 DataGen의 재사용 범위를 정하는 데 쓰인다. [MuJoCo Annotation](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/annotation.py#L100) |
| DataGen | 원 Episode의 구간과 물체 기준 궤적을 선택한다. 목표 물체의 배치에 맞춰 변환한 궤적을 Native 물리에서 실행하고 합격 기준을 적용한다. 경로 계산 성공과 실제 물리 성공은 별개다. [MuJoCo DataGen](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py#L127) |
| Curation | 기존 Episode에 대한 선택, 분리, 계보를 저장한다. 소비자는 원본과 동일한 identity 및 선택 범위를 검증한다. [Curation Reader](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L88) |
| Convert / Train | 관절·카메라·단위·action 의미를 LeRobot 형식에 맞춰 변환한다. Trainer의 config와 입력을 검증하고 공식 학습 프로세스를 호출하며 Checkpoint와 Dataset 계보를 남긴다. [LeRobot 변환](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L461) · [학습 요청](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L112) |
| 평가 | Sim Eval이 Native Physics에서 정책을 적용하고 Task 판정과 Step별 결과를 기록한다. Offline Validation은 학습과 평가 Episode의 기원을 검사한다. live Real Eval은 관측과 정책 출력·지연을 기록하며 Arm 명령은 전송하지 않는다. [Sim Eval](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/evaluation.py#L98) · [Offline Validation](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py#L10) · [Real 관측](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L55) |

**Task Object, Active Object, Static Environment**는 역할이 다르다. 예를 들어 이동할 물체가 파란 블록 하나여도 주변 다른 동적 물체가 Physics에 참여할 수 있다. Recipe의 작업 대상과 실제 물리 모델에 존재하는 Object를 함께 확인해야 Source 시연을 DataGen/Eval에서 재현할 수 있다. Task 조건은 실행 중 Python 코드로 판정하며 Agent Scene 수정은 별도 제작 작업이다. [Recipe 의미 검증](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L370) · [Task 실행](../../robot_learning_workbench/src/robot_learning_workbench/tasks/execution.py)

## Dataset과 Checkpoint를 읽는 순서

`NativeRun`이 Writer의 단계와 출력 계약을 소유하고 `NativeSegment`가 Episode를 모아 게시한다. `load_catalog()`를 통해 게시된 결과를 찾는다. 이미 닫힌 임시 Writer와 게시된 Segment를 구분해야 강제 종료 직후 정상적인 입력을 찾을 수 있다. 소스 데이터를 계속 만들 때에는 `resume_to()`에서 선행 Dataset의 Scene·실행 식별값을 검사한다. [Native Reader](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L157) · [Writer](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L223) · [Segment](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L311) · [Dataset 이어쓰기](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L475)

학습 재개는 Candidate 재개와 별개다. `training_command()`와 `freeze_inputs()`가 LeRobot 실행 인자와 학습 입력을 준비한다. 예를 들어 전이학습의 초기 가중치와 Optimizer/Step을 유지하는 학습 재개는 다른 조건을 가진다. 별도 이름으로 다시 내보낸 같은 Episode는 학습·검증을 독립적으로 나눈 증거가 되지 않는다. 실제 장치 관측 평가는 `episodes=1`, `max_frames`, `timeout_s`로 한 번의 관측 실행을 정의한다. [Train 계약](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L40) · [입력 고정](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L65) · [계보 검사](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py#L10) · [관측 상한](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L55)

## 성공은 어떤 파일에서 확인하는가

| 질문 | 비교할 근거 |
|---|---|
| Scene과 정책이 같은 계약을 사용하는가 | PreparedRun의 Scene Identity, 엔진, 관절 순서·단위·관측 Camera |
| Episode가 소비 가능하게 게시됐는가 | 닫힌 Writer, 게시된 Catalog와 원 Episode 계보 |
| 로봇 작업에 성공했는가 | Task 판정 함수, Step과 실패 원인 |
| Worker는 정상 종료했는가 | `run.json`의 작업 결과와 `process_exit.json`의 실제 종료 기록 |

예를 들어 정책이 100 Step을 실행했지만 물체를 놓지 못한 평가도 정상적으로 평가 결과를 저장할 수 있다. Dataset이 이미 게시된 뒤 Worker가 exit 7로 종료되면 게시된 Dataset과 별개로 비정상 종료가 기록된다. [R03 상태 읽기](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L130) · [프로세스 종료](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L154) · [종료 상태 감사](../reviews/final-r03-worker-exit-fix.md)
