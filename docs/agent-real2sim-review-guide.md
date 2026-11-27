# Agent Real2Sim Learning Studio · 코드 검수 안내

이 프로젝트는 실제 로봇 작업 공간의 사진과 관측을 바탕으로 시뮬레이션 장면을 만들고, 같은 환경에서 로봇학습용 데이터를 생성·정리해 정책을 학습하고 평가하는 Qt 애플리케이션이다. Scene Prepare에서는 휴대폰 사진과 Memo로 초안을 만들고 저장된 Side/Wrist 관측이 있으면 배치를 검토한다. Real/Sim에서는 Scene을 열고, 실제 로봇에서 읽은 관절값으로 Sim을 재생해 사진과 나란히 비교한다.

## 레이어와 코드 진입점

| 레이어 | 소유하는 책임 | 먼저 볼 파일 |
|---|---|---|
| Studio UI와 작업 실행 | Qt의 Scene Prepare·Real/Sim·Workspace Pipeline·Precision Calibration. Backend 작업 요청, 진행 상태, 결과 열기 | [UI 실행기](../run_workbench_ui.sh), [Qt 진입점](../robot_learning_workbench/src/robot_learning_workbench/ui/app.py), [Real/Sim](../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py), [제작 대화창](../real2sim_builder/src/real2sim_builder/ui_reconstruction.py) |
| Agent 하네스 | Candidate별 입력 동결, Codex CLI 호출, 제출 수집, 복구, 검토 피드백과 재제출 | [Builder CLI](../real2sim_builder/src/real2sim_builder/cli.py), [automation.py](../real2sim_builder/src/real2sim_builder/automation.py), [agent_workspace.py](../real2sim_builder/src/real2sim_builder/agent_workspace.py), [codex_cli.py](../real2sim_builder/src/real2sim_builder/codex_cli.py) |
| Scene 제작 및 저장 | Asset/Version과 Scene Instance 연결, Draft와 검토 Candidate, 원본 보호, 기하와 Native 관측 비교, Export 등록 | [candidate.py](../real2sim_builder/src/real2sim_builder/candidate.py), [object_assets.py](../real2sim_builder/src/real2sim_builder/object_assets.py), [validation.py](../real2sim_builder/src/real2sim_builder/validation.py), [registration.py](../real2sim_builder/src/real2sim_builder/registration.py) |
| Capture와 기구학 | 측정 q와 카메라 프레임, 원본 Capture 및 파생 Pair, 장비 보정과 관측 검증, Rig/FK와 카메라의 연결 | [Workbench robot](../robot_learning_workbench/src/robot_learning_workbench/robot/), [Builder capture.py](../real2sim_builder/src/real2sim_builder/capture.py), [observations.py](../real2sim_builder/src/real2sim_builder/observations.py) |
| 공유 계약과 Native 엔진 | Package 무결성, 좌표·Calibration 계약, USD/MJCF, Native Pose/Physics | [scene_contract](../scene_contract/src/scene_contract/), [export.py](../real2sim_builder/src/real2sim_builder/export.py), [rendering.py](../real2sim_builder/src/real2sim_builder/rendering.py), [Workbench engines](../robot_learning_workbench/src/robot_learning_workbench/engines/) |
| 로봇학습 | Recipe/Worker, Source→Annotation→DataGen, Curation, LeRobot 학습과 정책 평가 | [recipe.py](../robot_learning_workbench/src/robot_learning_workbench/recipe.py), [run.py](../robot_learning_workbench/src/robot_learning_workbench/run.py), [Data](../robot_learning_workbench/src/robot_learning_workbench/data/), [Learning](../robot_learning_workbench/src/robot_learning_workbench/learning/) |

## 실행과 데이터 경계

1. **Scene 만들기.** Scene Prepare의 제작 대화창이 Builder CLI의 `reconstruct`를 실행한다. `automation.reconstruct()`에서 `run_scene_agent()`로 들어가며 현재 UI 기본 경로는 `agent_workspace.run_workspace()`다. `freeze_inputs()`가 사진·Memo·Library 선택과 같은 배치의 적격 관측을 동결한다.
2. **Agent 실험과 Builder 검증.** Agent는 격리된 작업 폴더에서 Python·Blender 스크립트를 작성하고 렌더를 실행해 모델과 배치를 제안한다. Builder는 `compile_scene()`에서 제출 및 계측 근거를 검사하고 초안을 저장한다. 검토용 Native 렌더와 Package 관문은 Builder가 소유한다. Agent가 받는 지침은 [WORKSPACE.md](../real2sim_builder/agent/WORKSPACE.md)와 [기술 가이드](../real2sim_builder/CODEX_SCENE_GUIDE.md)에서 읽을 수 있다.
3. **저장과 재개.** Project는 원본 자료를, Candidate는 편집 가능한 초안·실험·검토 기록을, Asset Version은 재사용할 형상을, Export Package는 고정된 실행 Revision을 보관한다. Candidate에 Codex 세션 ID와 입력 바인딩을 저장하며 대화 재개가 어려울 때는 명시적인 파일 기반 복구도 지원한다.
4. **Real/Sim 정밀 정합.** Workbench의 Native Pose가 측정 q를 재생한다. 동일 배치 Capture를 골라 `refit-pairs → automation.refit_pairs() → run_scene_agent()`로 보낸다. 한 Scene의 물체·카메라 상태를 여러 관측으로 비교하며, 별도로 보관한 독립 평가 관측은 정합 입력이나 후보 선택에 사용하지 않는다. 장비 Calibration 적용과 Scene 배치 수정은 다른 작업이다.
5. **Native 실행과 학습.** Builder가 검토용 Package를 Export·등록하고 엔진별 Pose/Physics 준비 상태를 확인한다. Real/Sim 비교는 Pose, Source·DataGen·물리 평가는 Physics 프로필을 사용한다. Workbench가 Recipe, 데이터 기록·큐레이션, LeRobot 학습 및 정책 평가를 담당한다.

## 검수할 때 구분할 사항

- UI의 기본 Agent Workspace와 코드에 남아 있는 다른 제작·정합 진입점의 실제 호출자를 확인한다. 역사 문서의 SimFoundry Stage 절차를 현재 UI의 실행 흐름과 혼동하지 않는다.
- 사진 기반 제안, 측정 q/FK, 관측 카메라, 장비 보정의 출처가 각 저장 경계에서 유지되는지 검토한다. 실측과 원본 Capture의 무결성, 세션 재개 시 입력 바인딩, Asset Version 고정이 주요 확인 대상이다.
- 저장 Draft, 시각 정합 점수, 엔진별 Pose/Physics 실행 가능성, 최종 사용자 승인에는 각각 다른 근거가 필요하다. MuJoCo 렌더, USD 파싱, Isaac/PhysX 실제 실행, 실물 로봇 평가도 별도로 확인한다.
- 소스 검수에는 실제 Scene, 가중치, 결과 영상, 장비 보정 및 런타임 디렉터리가 필요 없다. 실제 워크플로를 재현하려면 별도로 제공된 Scene Package와 SDK가 필요하다. [설치 전제](../README.md#requirements-and-installation-status) · [집중 검증 방법](../.agents/skills/verify-real2sim/SKILL.md)

더 자세한 코드를 따라가려면 [개발자 학습 가이드](codebase-guide/README.md)와 [제작·정합 안내](../real2sim_builder/AUTO_SCENE_FITTING.md)를 사용한다.
