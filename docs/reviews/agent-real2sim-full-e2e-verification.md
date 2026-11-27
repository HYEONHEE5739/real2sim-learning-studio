# Agent Real2Sim 전체 사용자 Scene 실사용 검증

2026-11-22 · `feat/agent-real2sim` · HEAD `56cb96d`와 기존 미커밋 구현 위에서 검증했다. 사용자 `scene-pickplace-colorblock`의 전체 사진, 원본 Memo, 선택 Rig, 저장 Capture로 격리 Project를 구성했다.

**Scene Prepare에서 생성하는 전체 장면과 Real/Sim에서 여는 MuJoCo Native Pose 경로를 검증했다.** 온라인 Agent가 전체 물체를 다시 식별하고 기존 모델 아홉 개로 장면을 구성했다. Workbench의 블록 누락을 수정한 뒤, 같은 초기·정밀 Package에서 저장 q로 Side/Wrist 영상 20장을 렌더했다. 정밀 정합으로 공유 Side Pose를 바꿨고 작업지 모서리 재투영 RMSE가 **14.23 → 2.85px**로 감소했다. 비교용 Capture에서도 Side가 개선됐다. Wrist·Object·Robot Base는 이번 정밀 정합에서 그대로였으며, 전체 보정·독립 정확도·물리 실행은 미검증이다.

[휴대폰 사진과 Initial Scene](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/initial-full-phone-comparison.png) · [실제 RGB와 정합 전후](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/real-sim-before-after.png) · [Qt에서 저장 영상 재생](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/precision_online-real-sim-qt-replay.png)

## A. 전체 실행 구조

```mermaid
flowchart LR
    I["Scene Prepare · 사진·Memo·Rig"] --> R["Builder CLI reconstruct"]
    R --> A["run_scene_agent · Codex CLI"]
    A --> L["Library 버전 연결 · 신규 제작 시 Blender"]
    L --> C["Candidate · Pose·카메라·지지 관계"]
    C --> M["Builder MuJoCo Native 비교"]
    M --> A
    C --> E["검증·Package Export·Project 등록"]
    E --> W["Workbench Real/Sim · Native Pose"]
    Q["봉인 Capture · Side/Wrist · 측정 q"] --> W
    E --> F["refit-pairs · 초기 Package identity"]
    Q --> F
    F --> S["Agent 특징점 선택 · Solver · 동일 q로 재렌더"]
    S --> G["비교용 Capture로 채택 검사"]
    G --> E
```

Scene Prepare의 버튼은 `SceneInputs.open_reconstruction → ReconstructionDialog → cli reconstruct → automation.reconstruct → run_scene_agent`로 이어진다. Agent는 입력 해석·Asset 선택·배치·수정안을 결정한다. Builder가 Schema와 원본을 확인해 Candidate를 쓰고, 실제 Native 비교를 수행하며, Review Package를 등록한다. 신규 Asset의 경우 Blender 실행과 등록도 Builder가 소유한다. [SceneInputs](../../robot_learning_workbench/src/robot_learning_workbench/ui/scene_inputs.py#L56) · [Builder 진입점](../../real2sim_builder/src/real2sim_builder/automation.py#L171)

Real/Sim의 **초기 정합 결과로 정밀 정합**은 저장된 초기 Package, 정합용 Capture, 채택 비교용 Capture를 선택해 `refit_pairs`에 넘긴다. 초기 Source, Rig, 카메라 및 q를 검증한 뒤 새 Candidate를 만든다. 현재 Revision에 연결된 세션 Pair가 있을 때는 별도의 **촬영 자료로 Scene 재정합** 경로를 사용한다. 이번 자료에는 현재 Package에 연결된 Pair가 없어 초기 결과를 Source로 사용하는 경로를 실행했다. [Real/Sim UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py#L65) · [초기 Source](../../real2sim_builder/src/real2sim_builder/automation.py#L1078) · [refit_pairs](../../real2sim_builder/src/real2sim_builder/automation.py#L1209)

## B. 실제 전체 Scene 제작

### 입력과 자산

- 실제 원본 Scene은 `workbench_runs/scenes/scene-pickplace-colorblock`이다. 전체 사진 다섯 장을 조사했고, 이전 전체 장면에 사용된 `scene1.jpg` 2160×3840, `scene6.jpg`와 `scene9.jpg` 3840×2160, 세 장의 전체 구도와 `capture_002` Side/Wrist, 원본 Memo를 이번 온라인 제작에 전달했다. 사진 원본 Grid와 해당 가상 카메라 등록을 보존했다. Model Reference 신규 업로드·개별 참조 기반 재모델링은 수행하지 않았다. [입력 인벤토리](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/inventory.json) · [사진과 카메라 정보](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/results-summary.json)
- 사용자 사진으로 앞서 등록된 Asset과 초기 `auto_001`을 격리 Project에 복사했다. `full_online`에서 새 분석·배치·렌더 검토를 실행하며 Asset ID와 버전을 검증했다. 공용 Library 게시, 사용자 Current Scene 채택, Asset 버전 신규 등록은 발생하지 않았다.

| 구성 | 이번에 연결한 버전과 치수 근거 |
|---|---|
| 빨강·초록·파랑 블록 | 각각 `v001`, 실측 24×24×24mm |
| 두 컵 | 각각 `v002`, 실측 70×70×63mm 기록 보존. 인쇄 방향과 상세 형상은 사진 기반 추정 |
| 작업지 | `workspace_paper/v002`, 실측 147×151mm 두 축 보존. 약 0.15mm 두께는 Asset 추정 |
| 책상·폼롤러·왼쪽 배경 | 각각 `desk/v001`, `foam_roller/v001`, `left_wall/v001`. 외형과 치수는 추정 |
| 로봇 | 선택된 `so101_with_camera`, 고정 장착 형상과 FK 재사용 |

### 실제 제작과 결과

1. 온라인 분석 한 번이 대상 아홉 개를 식별했다. 기존 Scene의 지지 앵커를 설정에 다시 적용하는 과정에서 충돌 오류가 났다. 수정 후 같은 Candidate를 재개해 저장된 분석 응답을 재사용했다.
2. 온라인 배치가 공유 Scene에 물체를 배치하고 사진용 가상 Camera 세 대와 Side/Wrist를 연결했다. Builder가 총 다섯 시점을 실제 MuJoCo로 비교했다. 자산 전부가 재사용 가능해 이번 Blender 신규 실행은 0회였다.
3. Agent가 비교 영상을 검토하고 작업지 특징점을 제안했다. 해당 휴대폰 중심 Candidate와 Capture는 서로 다른 등록 레이아웃 ID를 사용한다. 영상 비교에는 함께 사용됐지만 초기 Candidate의 직접 특징점 등록은 같은 레이아웃의 학습 관측만 받으므로 제안을 거절했다. 별도 Capture 레이아웃에서 실행한 정밀 Candidate에서는 특징점이 등록됐다.
4. 초기 결과 `full_online-review-checkpoint_001`의 Manifest SHA는 `870ecfdb3c772a117463c82342b0daf391af3375f694a386163853fe9510c070`이다. 전체 장면과 468개 Package 기록의 무결성을 확인했다. 상태는 `REVIEW_BUDGET_EXHAUSTED`이며 측정된 범위의 Review 결과다. [초기 결과와 검토 기록](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/initial-result.json)

## C. Real/Sim과 Rig

- 선택 Rig Manifest SHA는 `86e97e144ff0c8a13c1cea72a3f90513143a852d839c7caceef02d409d6623f3`다. 실제 Capture 일곱 세트의 봉인·RGB SHA·관절 이름과 rad 단위·Mapping을 확인했다. 사용한 저장 q를 이름으로 묶어 Package의 순서로 읽었고, Workbench에 적용된 값을 각 렌더에서 대조했다. 이는 기록값과 모델 FK의 계약 검증이다. 실제 로봇의 물리 Pose 보정을 인증할 자료는 부족하다. [Capture 감사](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/capture-audit.json)
- Side는 640×480의 공유 World 고정 Camera다. Wrist는 640×480이며 `robot_link_camera_optical_frame`에서 하나의 광학 Pose를 공유한다. Wrist의 각 World Pose는 `T_world_base × FK(q) × T_link_optical`로 계산됐다. Rig의 광학 보정 상태는 uncalibrated이고 허용 `optical_pose_bounds`가 없다. Camera K와 0 왜곡 모델, Robot Base의 World Pose는 추정이다. 정밀 실험의 Side K는 `fx=565, fy=465, cx=327, cy=245`였다. [카메라와 Rig 기록](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/results-summary.json)
- 초기·정밀 Package 모두 **MuJoCo Pose READY**였고 제품 `PoseRenderer`가 실제로 각 10장을 렌더했다. 세 블록 모두 Side에서 표시됐고 Wrist는 q에 따라 가려지거나 화면 밖으로 나갔다. 세 블록의 World Pose가 Package와 일치하고 관측 간 고정되며 물리 Step은 0임을 확인했다.
- Qt에서 Scene Prepare의 Candidate, Real/Sim의 초기·정밀 Package 각각을 실제로 열었다. 초기 Package로 정합용 004·007과 채택 비교용 006을 지정해 기존 다이얼로그가 동일한 Source identity와 ID를 전달하는지 확인했다. 온라인 작업은 그 인수를 사용해 같은 제품 Backend를 호출했다. Native로 만든 화면은 Qt 네 영상 칸에서 저장 데이터로 재생했다. 장치 연결 버튼과 새 Capture, Teleop은 실행하지 않았다. [초기 Qt 증거](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/full_online-qt-result.json) · [정밀 Qt 증거](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/precision_online-qt-result.json)
- 블록 누락 수정 전 Builder와 Workbench 최종 영상 차이는 선택한 6개 관측에서 정규화 RGB MAE **0.00492–0.05873**이었다. 같은 Package로 다시 렌더한 뒤 **0.000046–0.000403**으로 줄었다. 여섯 Camera 기록에서 K·왜곡은 같았고, 추정 World Optical 행렬은 최대 원소 차이 **2.50×10⁻¹²** 내에서 일치했다. 픽셀 단위 차이는 남았다. [누락 당시 영상](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/real-sim-missing-blocks.png) · [투영 대조](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/projection-parity.json)

## D. 정합과 정량 평가

| 관측 | 이번 역할 |
|---|---|
| 002 Side/Wrist | 초기 온라인 Agent에 전달했다. 재생 비교만 가능하다. |
| 004·007 Side/Wrist | 정밀 정합의 학습 관측이다. Agent는 두 시점의 RGB를 봤고 실제 Side Solver에는 007의 고정 카메라 모서리 네 점을 사용했다. |
| 006 Side/Wrist | 이번 Agent 입력에서 제외했다. 채택 검사에 사용했으며 이전 검증에서도 사용한 자료다. |
| 005 Side/Wrist | 이번 Agent·채택에서 사용하지 않았다. 정지 품질 플래그와 보정 미연결로 별도 진단 재생만 했다. |
| 독립 최종 평가 | **NEEDS_DATA**. 새롭고 보정에 연결되며 정지 품질이 확인된 다중 q Capture가 필요하다. |

온라인 정밀 검토 두 번으로 Agent가 실제 영상에서 작업지 특징점 6개를 등록하고 `fit camera:side`를 선택했다. `fit_groups`가 한 개의 공유 Side Pose 6자유도를 풀었다. Jacobian rank 6, condition number 25.89였고, 이 국소 해에서 카메라 이동은 **9.96mm**, 회전은 **5.98°**다. 실측 축과 일부 추정 형상을 가진 작업지의 국소 해이므로 카메라 전체 캘리브레이션으로 해석할 수 없다. 객체·Collision·Asset 버전, Base·URDF와 Wrist Mount는 고정했다. K·왜곡의 수치는 동일했다. [공동 Solver 연결](../../real2sim_builder/src/real2sim_builder/automation.py#L689) · [실제 보고서](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/precision-result.json)

아래 값은 블록 누락 수정 뒤 **Workbench에서 같은 관측과 같은 q로 다시 렌더한** RGB MAE와 전체 영상의 Canny 에지 IoU다. RGB MAE는 내려갈수록, 에지 IoU는 올라갈수록 해당 영상에서 일치도가 높다. 조명·재질·가림 차이도 반영한다.

| Capture / 카메라 | RGB MAE 전 → 후 | 에지 IoU 전 → 후 |
|---|---:|---:|
| 002 Side | 0.17159 → 0.15904 | 0.03839 → 0.05307 |
| 002 Wrist | 0.19238 → 0.19238 | 0.03718 → 0.03718 |
| 004 Side | 0.19924 → 0.19355 | 0.03084 → 0.04442 |
| 004 Wrist | 0.25493 → 0.25493 | 0.00123 → 0.00123 |
| 007 Side | 0.17548 → 0.16325 | 0.03845 → 0.05319 |
| 007 Wrist | 0.18853 → 0.18853 | 0.00438 → 0.00438 |
| **006 Side · 채택 비교** | **0.17877 → 0.16746** | **0.03470 → 0.05102** |
| 006 Wrist · 채택 비교 | 0.21425 → 0.21425 | 0.00264 → 0.00264 |
| 005 Side · 품질 플래그 | 0.20411 → 0.19161 | 0.03471 → 0.04557 |
| 005 Wrist · 품질 플래그 | 0.20787 → 0.20787 | 0.00289 → 0.00289 |

Side 영상의 블록 외곽선을 진단에서 수동 표기하고 실제 Builder MuJoCo의 가림 처리된 Object-ID 영상과 비교했다. 004·006·007에서 고정 블록을 같은 Side 픽셀 다각형으로 한 번만 표시했다. 아래 값은 의존성이 있는 근사 표기 결과다. Agent 학습이나 채택 점수에는 이 다각형을 넣지 않았다.

| 물체 | Side 중심 거리 전 → 후 | Side 실루엣 IoU 전 → 후 |
|---|---:|---:|
| 빨강 블록 | 14.25 → 5.78px | 0.522 → 0.707 |
| 초록 블록 | 1.01 → 3.98px | 0.775 → 0.764 |
| 파랑 블록 | 7.48 → 1.30px | 0.703 → 0.807 |

초록 블록의 중심은 **2.97px 악화**됐다. 전체 에지와 작업지 오차가 줄어도 모든 객체가 개선되지는 않았다. 초기 002에서 수동 표시한 두 컵 중심 거리는 24.70px, 18.94px였다. 정밀 전후의 컵별 실루엣은 가림이 다른 관측에 독립 마스크가 없어 집계하지 않았다. Wrist에는 검증된 물체 마스크가 없으며, 등록한 작업지 특징점 진단 값도 004에서 81.41px, 007에서 49.33px로 남았다. 그리퍼·컵의 차이는 영상에서 보이지만 각각에 대한 계량화된 Wrist 오차는 **NEEDS_DATA**다. [수동 표기와 가림 렌더](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/silhouettes/precision_online/result.json) · [정합 전 물체별 값](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/silhouettes/precision_online-checkpoint_001/result.json) · [초기 컵 진단](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/silhouettes/full_online/result.json)

Builder의 채택 검사에서 관측 가능한 잔차가 개선돼 `checkpoint_003`을 보존했다. 초기 특징점 거절과 정밀 실험 전후 중간 결과를 저장했다. `precision_online-review-checkpoint_003` Manifest SHA는 `1fdab97046d50d72ac35973a343e97b63a152195c6e6be3491804dd7d92f072c`다. 기존 검사에는 블록 실측 픽셀 마스크가 없었으므로 초록의 악화를 검출할 근거가 없었다. 최종 작업 상태는 검토 예산 종료이며 `trial-selection.json`에 실제 실험의 `IMPROVED` 결정이 있고, 최종 요약의 `NO_CHANGE`는 이미 선정된 체크포인트와 다시 비교한 결과다. [채택 판단](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/scenes/scene-pickplace-focused/scratch/agent/precision_online/fitting/reviews/review_002/trial-selection.json)

## E. 원인과 수정

| 파일 | 실제 증상과 수정 | 보존한 계약 |
|---|---|---|
| [scene.py](../../real2sim_builder/src/real2sim_builder/scene.py#L504) | 재개 시 저장된 지지 앵커와 앵커를 생략한 동일 지지 선언의 전체 사전이 달라 충돌했다. 지지 관계·옵션이 같으면 기존 접촉점과 근거를 보존한다. | 명시적으로 다른 확정 지지 선언·앵커, 순환, 실측 Pose 충돌은 거부한다. |
| [authoring.py](../../real2sim_builder/src/real2sim_builder/authoring.py#L2086) | Pose만 적합했지만 전체 Camera Schema를 다시 적용하면서 값이 같던 K·왜곡의 근거가 Pose 근거로 바뀌었다. 값이 같은 항목의 레코드를 유지한다. | 새 값과 Frame 변경은 기존 규칙으로 검증한다. 보정 Camera의 보호 규칙을 유지했다. |
| [MuJoCo model.py](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py#L294) | Pose Profile의 빈 활성 대상 목록을 Physics의 Recipe 필터로 해석해 등록된 블록 세 개를 제거했다. Builder MJCF 변환과 직접 선언된 MJCF의 Pose 모드가 저장 장면의 전체 물체를 로드하도록 했다. | Pose는 물리 Step 0, Physics에는 Recipe 선택과 동적 물체 검증이 그대로 적용된다. 기존 Package를 다시 쓸 필요 없이 읽는 모델에서 수정된다. |
| [Builder 지지 시험](../../real2sim_builder/tests/test_support_constraints.py#L138) · [Camera 시험](../../real2sim_builder/tests/test_agent_joint_fit.py#L146) · [Workbench Pose 시험](../../robot_learning_workbench/tests/test_native_only_execution.py#L188) · [직접 MJCF 시험](../../robot_learning_workbench/tests/test_task_objects.py#L61) | 실제 실패 조건에 대한 회귀 검사를 추가했다. | 사용자 Scene 바깥의 임시 Fixture를 사용했다. |

Camera 근거 수정 전 게시한 정밀 Package는 비교 증거로 그대로 유지했다. 수정된 코드로 동일한 실제 특징점과 저장된 Agent 결정을 격리 Candidate에 재생했다. 같은 추정 Pose·오차 결과를 얻었고, 초기 Seed의 K·왜곡 전체 레코드가 유지됨을 확인했다. 새 온라인 요청이나 재게시 없이 검증했다. [정합 재생 근거](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/provenance-replay.json)

## F. 실행·비용·검증 증거

환경은 기존 Builder Python 3.11 `lerobot-arena`, MuJoCo EGL, Workbench PyQt6 offscreen, 설치된 Codex CLI 0.166.0이다. 기존 USD 라이브러리는 Package closure 검사에 사용했다. 설치·다운로드를 수행하지 않았다.

| 경계 | 판정 | 증거 |
|---|---|---|
| 실제 온라인 분석·배치·검토 | PASS | 전체 제작 3회, 정밀 검토 2회. 이전 Asset을 무결성 확인 후 재사용했다. |
| 이번 전체 장면에서 신규 Blender·새 Library 게시 | NOT_RUN | 새 형상 제작이 필요하지 않았다. |
| 실제 장면 MuJoCo Native Pose, Qt 카탈로그·선택 | PASS | 초기·정밀 각 10장, 저장 관절값 일치, 블록 Pose 유지, 물리 0 Step. |
| 저장 증거 연결 `verify-real2sim --level full agent-workflow` | PASS | Source identity, 온라인 응답, Package 무결성·등록, 저장 q를 확인했다. |
| Builder 집중 시험 | PASS | 31개. 지지·Agent 공동 정합·초기 정합·Rig 검증. |
| Workbench 집중 시험 | PASS | 20개. 실제 RenderProcess, Native Export·실행 설정, 직접 선언된 MJCF와 Physics의 Recipe 제한 포함. |
| 실제 Scene MuJoCo Physics | BLOCKED | `wrist_camera_mount_link`에 명시적 질량과 관성 텐서가 없다. Pose Profile은 실행됐다. |
| 실제 Isaac Pose/Physics | BLOCKED · 실행 NOT_RUN | Package는 Isaac Export를 포함하지만 `robot.bindings.isaac.asset_path`에 실제 Articulation USD가 없다. |
| 실물 구동·새 Capture·Source/DataGen/학습 | NOT_RUN | 저장 자료와 Native Pose만 사용했다. 합성 Fixture의 Physics 결과를 이 실제 Scene에 적용하지 않았다. |

실행 명령은 설치 환경과 격리 Project를 대상으로 한다. 다음은 실제 사용한 집중 시험과 저장 증거 조회 명령이다. 온라인 작업은 당시 예산을 설정한 `live-initial.py`, `resume-initial.py`, `live-precision.py`로 실행했다. 완료 증거를 재확인할 때에는 온라인 명령을 다시 실행할 필요가 없다.

```bash
python -B -m pytest -q real2sim_builder/tests/test_support_constraints.py \
  real2sim_builder/tests/test_agent_joint_fit.py real2sim_builder/tests/test_initial_alignment.py \
  real2sim_builder/tests/test_alignment_rig.py
python -B -m pytest -q robot_learning_workbench/tests/test_native_only_execution.py \
  robot_learning_workbench/tests/test_task_objects.py::test_native_mujoco_removes_optional_bodies_instead_of_only_hiding_them
python -B .agents/skills/verify-real2sim/scripts/check.py --level full agent-workflow \
  --project workbench_runs/diagnostics/agent-full-e2e-9rDrsu/scenes/scene-pickplace-focused \
  --initial full_online --precision precision_online
```

Codex `gpt-6.2-sol / low` 5회에서 CLI 집계 입력 **399,049** 토큰, 캐시 입력 **0**, 출력 **12,570**, CLI 관측 **281.74초**였다. 작업 전체는 초기 실패까지 약 150초, 재개 약 193초, 정밀 관측 등록 약 101초, 정밀 적합 재개 약 80초였다. 사용량 화면은 전후 5시간 **61% → 12%**, 주간 **62% → 54%**로 관측했다. 계정 측 집계이며 청구액과 이번 호출만의 차감량은 확인할 수 없다. 초기 재개에서 같은 분석을 다시 요청하지 않았다. 집중 시험과 K 근거 검증의 온라인 호출은 0회였다. [호출별 토큰과 시간](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/results-summary.json) · [초기 실패 로그](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/live-initial.log) · [Builder 로그](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/focused-final.log) · [Workbench 로그](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/native-focused.log) · [저장 증거 검증](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/full-helper-final.log)

원본 Scene과 선택 Rig의 **1,091개 파일**에서 SHA 변경·누락·추가가 모두 0이었다. 새 Candidate, 패키지, 비교 그림은 Git 제외 격리 경로에 있다. 다른 작업의 미커밋 변경과 Index를 보존했다. Commit·Push·Worktree 생성과 전체 회귀는 수행하지 않았다. [원본 데이터 대조](../../workbench_runs/diagnostics/agent-full-e2e-9rDrsu/protection-after.json)

## G. 문서 동기화

Native Pose와 Physics의 물체 선택, 재개 시 지지 앵커와 Camera 근거 보존을 통합 안내에 추가했다. 이번 수정은 Agent가 제출하는 Schema와 제작 지시를 그대로 사용한다. 분석과 체크포인트 재사용에는 기술 가이드 SHA가 포함되므로 런타임에 연결된 기술 가이드의 바이트를 유지했다. 초기 온라인 요청에 저장된 가이드와 현재 파일의 SHA는 모두 `14896f6d99c09c656bdd0520284d8f7c11c2ba8c76ddf6de194d14a3a6a415ed`다. 루트·Agent 지침, README, 검증 Skill의 실행 계약도 이번 수정으로 달라진 내용이 없다. [통합 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md) · [기술 가이드](../../real2sim_builder/CODEX_SCENE_GUIDE.md) · [재사용 식별값](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L19)

## H. 남은 문제와 필요한 관측

1. **정밀 정합을 전체 3D 정확도로 확대할 근거가 부족하다.** 지금 데이터로 확인한 것은 공유 Side Pose 한 대의 개선이다. 두 컵·블록·로봇을 따로 평가할 식별 가능한 2D–3D 대응점과 가림 마스크가 있으면 일부 물체 악화를 채택 때 감지할 수 있다. 원본 학습과 채택 양쪽에서 제외한 새 관측으로 최종 오차를 측정해야 한다.
2. **Wrist와 Robot Base는 보정되지 않았다.** 다중 q에서 선명한 고정 그리퍼 특징점·측정 jaw 상태·실측 기준물과 별도의 K·왜곡 또는 마운트 허용 범위가 필요하다. 그 관측으로 광학 Pose, Base, 움직이는 그리퍼와 물체 Pose의 오차를 분리할 수 있다.
3. **같은 레이아웃의 의미와 관측 출처를 함께 유지해야 한다.** 초기 사진 중심 Scene과 Capture 레이아웃 간 동일 배치를 증명할 기록이 부족하다. 직접 특징점 등록을 허용하려면 검증된 레이아웃 관계와 원래 관측 ID·해시를 함께 연결해야 한다. 이번 실험은 동일 Capture 레이아웃의 정밀 단계로 진행했다.
4. **Physics는 Rig 입력을 먼저 확보해야 한다.** 실제 Mount의 질량과 관성, Isaac용 같은 Rig의 Articulation USD를 확보한 뒤 Native Physics를 각각 실행해야 한다. 컵 내부 Collision과 블록 삽입·접촉, 두 엔진의 일관성, Source와 DataGen의 재생은 그 뒤에 검증할 수 있다.
