# Agent Real2Sim 실사진 온라인 검증과 제작·정합 개선

2026-11-22 · feat/agent-real2sim · 기준 HEAD 56cb96d

**온라인 Codex가 실제 사진 두 장에서 블록과 작업지를 식별하고, 첫 Blender 모델의 위치 오차를 찾아 두 시점에 공통인 2mm 수정을 제안했다.** 실제 MuJoCo 재렌더와 별도로 표시한 윤곽에서 효과를 확인했다. 이후 나머지 세 자산을 제작했고, 전체 배치에서 드러난 지지 관계 오류를 수정해 같은 Candidate에서 Review Package 등록까지 재개했다. 검증 범위는 두 휴대폰 사진의 작업공간 Crop이다.

[이번 실행 자료](../../workbench_runs/diagnostics/agent-live-bl5eRU/) · [앞선 합성 검증과 구현 기록](agent-real2sim-progressive-implementation.md)

## A. 현재 구조

~~~mermaid
flowchart LR
    Inputs["Scene Prepare · RGB · Memo · Library · Rig"] --> Run["Builder · run_scene_agent"]
    Captures["Real/Sim · Source Revision · 봉인 Capture · q"] --> Run
    Run --> Draft["열린 Candidate"]
    Draft --> Agent["Codex CLI · 실제 비교 이미지와 Schema"]
    Agent --> Assets["Blender Sandbox · 선택한 자산 묶음"]
    Agent --> Edit["Scene 편집 · 관측 연결 · 공동 Pose Solver"]
    Assets --> Draft
    Edit --> Draft
    Draft --> Render["Native 렌더 · 카메라 Grid · 필요 시 q/FK"]
    Render --> Agent
    Render --> Score["전체 후보 비교 · 선택 체크포인트"]
    Score --> Export["불변 Review Package · Native 프로필"]
    Export --> Workbench["Workbench Pose / Physics"]
~~~

기존 Scene Prepare와 Real/Sim은 Builder의 run_scene_agent를 사용한다. Agent는 제작 순서, 모델링 코드, 편집·관측을 제안한다. Builder가 도구 실행, 프레임·실측·파일·Asset Version 검증, Native 렌더와 복구를 담당한다. 부분 비교는 fitting/draft, 전체 비교는 fitting/final에 저장한다. 체크포인트와 등록 Package는 기존 계약을 사용한다. Workbench의 Native Pose는 Capture q를 적용하며 Physics는 별도 프로필과 Step을 사용한다.

## B. 세 가지 핵심 검증

### 1. 온라인 Agent 판단과 수정

원본 scene-pickplace-colorblock의 scene6.jpg와 scene9.jpg를 EXIF 정규화 후 Crop·축소했다. 실측 Memo의 블록 변 길이, 작업지 외곽과 테두리 너비를 가져왔다. Crop 바깥 환경과 로봇은 검증 범위에서 제외했다. 두 카메라의 K·Pose는 Crop 해상도를 기준으로 추정했다. 원본 사진과 Memo의 SHA는 실행 전후 일치했다. [사진 목록](../../workbench_runs/diagnostics/agent-live-bl5eRU/source-contact-sheet.png) · [scene6 RGB](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene6-roi.png) · [scene9 RGB](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene9-roi.png) · [입력 변환 예](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene6-witness.json)

| 요청 | 실제 결과 | CLI 경과 |
|---|---|---:|
| 001 분석 | 붉은색을 orange_block으로 명명했고 녹색·파란색 블록과 작업지를 별개로 식별했다. | 57.20초 |
| 002 첫 자산 | 붉은 블록 Blender 코드로 실제 USDA·Collision을 등록했다. | 33.09초 |
| 003 부분 배치 | 하나의 블록 Pose와 두 가상 카메라를 제안했다. MuJoCo가 두 시점을 렌더했다. | 67.68초 |
| 004 수정 | 두 시점에서 구멍과 앞 모서리가 오른쪽에 치우쳤다고 판단했다. 카메라·회전·높이·버전을 유지하고 공통 World X를 2mm 줄였다. Builder가 적용하고 두 뷰를 다시 렌더했다. | 16.43초 |
| 005 재검토 | 다시 받은 이미지의 구멍과 실루엣을 확인하고 남은 제작을 선택했다. | 8.28초 |
| 006 나머지 제작 | 녹색·파란색 블록과 작업지의 Blender 제작을 완료했다. | 46.15초 |
| 007 전체 배치 실패 | 실제 지지 관계의 키인 블록 ID 대신 workspace_paper_top을 새 ID로 만들었다. Builder 검증이 변경을 거절했다. | 45.15초 |
| 008 재개 | 지지 관계 ID를 Schema에 넣고 오류를 전달했다. 네 자산을 재사용해 배치했고 추정 지지 관계를 PROPOSED로 남겼다. | 41.33초 |
| 009 전체 검토 | scene6 작업지 모서리의 어긋남을 지적하고 두 시점의 대응점 8개를 골랐다. 당시 검사는 작업지 두께가 미측정이어서 이 관측을 거절했다. | 21.43초 |

004의 실제 응답과 수정 Pose, 005가 받은 새 이미지, Native 마스크를 비교했다. 사진의 바깥 윤곽은 수동으로 표시했고 Agent에는 전달하지 않았다. 두 RGB 자체는 작업용 사진이다.

| 시점 | 붉은 블록 실루엣 IoU | 중심 오차 |
|---|---:|---:|
| scene6 | 0.8674 → **0.9049** | 5.15 → **4.05px** |
| scene9 | 0.8750 → **0.9449** | 4.66 → **1.42px** |

[요청·응답·첨부·이벤트](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/modeling/codex/) · [윤곽 및 수치](../../workbench_runs/diagnostics/agent-live-bl5eRU/manual-mask-check/result.json) · [부분 비교 전](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/evidence/03_partial_scene/attempt_001/artifacts/side_by_side.png) · [부분 비교 후](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/evidence/03_partial_scene/attempt_002/artifacts/side_by_side.png)

최종 상태는 **REVIEW_BUDGET_EXHAUSTED**다. 네 자산의 두 시점 렌더와 두 엔진 파일을 포함한 Review Package를 등록했다. 이 범위에는 로봇 URDF가 없어 Pose·Physics 실행 프로필은 두 엔진 모두 BLOCKED다. [결과·Package identity](../../workbench_runs/diagnostics/agent-live-bl5eRU/online-result.json) · [전체 scene6](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/fitting/final/previews/scene6_1625ca6517761ab6bc40/side_by_side.png) · [전체 scene9](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/fitting/final/previews/scene9_55f19b8c8d82f6e685ca/side_by_side.png)

### 2. 부분 Scene에서 전체 Scene으로

직전 구현은 첫 자산만 개별 제작했고 부분 검토 뒤에는 남은 전부를 제작했다. 새 응답의 asset_groups는 첫 제작 대상으로 하나·관련 묶음·전체를 허용한다. 부분 검토의 build_assets는 다음 묶음을 제작·배치해 다시 비교한다. 부분 상태의 complete는 남은 전부를 제작해 전체 검토로 넘어간다. 이전 비교 이미지와 수정한 카메라·Pose를 다음 제작·배치 요청에 연결했다.

첫 묶음 선택은 모델링과 배치가 두 차례 필요할 수 있어 남은 제작·구성 호출이 네 번 이상일 때 제공한다. 비교 호출과 렌더 자체는 추가 비용이다. 같은 입력으로 기존 방식과 새 방식의 토큰·지연을 대조하지 않았으므로 절감 효과는 미확인이다.

합성 입력과 고정 응답으로 **첫 자산 → Native 비교와 수정 → 다음 묶음 → 첫 자산이 가려진 두 번째 부분 렌더 → 남은 자산 → Export**를 검증했다. Blender·MuJoCo는 실제 실행했다. 중단 후 이미 렌더까지 완료된 수정도 재사용했다. 실사진 온라인 실행은 기존 첫 자산 선택과 나머지 배치 제작 및 오류 재개를 검증했다. 새 묶음 선택 자체의 온라인 판단은 NOT_RUN이다.

### 3. 평가·채택·복구

기존 실사진 Side/Wrist 시험의 같은 수치를 재판정했다. capture_004 Side에서 MAE 0.20330 → 0.19807, RMSE 0.27433 → 0.26748이었지만 Edge IoU는 0.04679 → 0.04270으로 낮아졌다. capture_006 Side에서는 Edge IoU가 올랐으나 MAE·RMSE가 악화됐다. 전체 4개 지표 개선과 5개 악화가 엇갈렸고 이전 Candidate가 유지됐다. [실사진 점수 재판정](../../workbench_runs/diagnostics/agent-live-bl5eRU/archived-trial-selection.json)

compare_fitting_scores는 같은 관측·측정 근거에서 카메라·물체별 변화와 선택 이유를 남긴다. 명시 기하 오차가 악화되면 REGRESSED, 기하 근거 없이 RGB 대용 지표가 악화되면 INCONCLUSIVE_IMAGE_PROXY로 판단해 기존 체크포인트를 유지한다. 센서 반복성 자료가 없어 허용치를 확대하거나 가중치를 새로 정하지 않았다. 별도 비교 Capture는 Agent 입력에서 제외한다. 최종 독립 평가는 후보 선택에도 쓰지 않은 Capture가 필요하다.

009에서 선택한 점은 가로·세로가 실측된 등록 형상에 대응했다. 전체 크기 레코드가 estimated여서 해당 점을 모두 배제하는 문제를 확인했다. 수정 후 최소 두 축이 실측된 등록 형상은 partially_measured_model로 기록한다. 동일 형상에 묶인 시각 비교와 Camera/Object 강체 Pose 시험에만 사용할 수 있다. K·왜곡·Robot Base·보정 검증에서는 제외한다.

저장된 009 답변을 새 검증 Candidate에 연결해 8점 모두 적용했다. 진단자가 선택한 scene6 Camera Pose 시험에서 rank 6/6, 양수 깊이를 확인했고 모서리 RMSE가 **9.35 → 2.40px**로 줄었다. scene9는 **1.49 → 1.49px**였다. K 정합은 NEEDS_MORE_DATA였다. 네 점에 대한 적합이며 별도 카메라 검증은 이루어지지 않았다. 온라인 추가 호출 0회, 기존 온라인 Candidate와 발행 Package의 SHA 일치다. [저장된 응답 재사용 및 Native 수치](../../workbench_runs/diagnostics/agent-live-bl5eRU/landmark-replay.json)

## C. 기타 실행 수준

| 기능 | 판정과 한계 |
|---|---|
| 실사진 초기 제작 | **PASS · 제한된 온라인 E2E.** 두 Crop, 범위를 제한한 실측 Memo, 네 자산, MuJoCo 비교 및 Package 등록. 전체 실물 Scene은 NOT_RUN. |
| Side/Wrist와 여러 q | **PASS · 저장된 실제 Capture의 Workbench MuJoCo Pose.** 과거 초기·정밀 Package에 별도 capture_005의 같은 측정 q를 적용했다. Side MAE 0.21166, Wrist 0.19387로 초기와 정밀 저장본이 같았다. 두 관측에는 capture_quality_not_static, unbound_capture_calibration 플래그가 있어 독립 정확도는 **NEEDS_DATA**다. [측정 q와 결과](../../workbench_runs/diagnostics/agent-live-bl5eRU/reserved-capture/result.json) |
| 공동 정합·관측 | **PASS · 합성 다중 시점 Camera/Object Solver 및 실사진 단일 Camera Pose 재생.** 실제 Robot Base·Wrist·Object 공동 정합과 부분 윤곽 목적함수는 이번 범위에서 미검증 또는 미구현. |
| UI·저장·Version | **PASS · 집중 Qt Fixture, Candidate 재열기·Stop/Resume, Version 보호 및 Package 파싱.** 실제 온라인은 UI와 같은 Builder 진입점에서 직접 실행했다. Qt에서의 온라인 전체 흐름과 장치 연결은 NOT_RUN. |
| MuJoCo | **PASS · 실사진 Builder 렌더, 실제 Capture의 Workbench Pose, 합성 Physics.** 합성 접촉·중력·관절 및 열린 용기의 Collision을 실제 계산했다. 사용자 Rig의 동적 Task는 NOT_RUN. |
| Isaac | **PASS · 이번 Package USD 파싱.** 앞선 합성 Builder 실제 렌더는 별도 기록이다. 이번 사용자 Rig의 Articulation 및 PhysX Task는 NOT_RUN. |
| Action Replay·학습 | **NOT_RUN.** 실제 명령 이력과 접촉 자료가 필요하다. Teleop·Mimic·DataGen·Training은 기존 Native Physics 및 Workbench 코드 경로를 사용한다. |

Native 검증 최초 Fixture에서 외형과 Collision이 없는 고정 프레임을 물리 액세서리처럼 취급해 Physics 차단을 기대했다. 기존 제품 구현은 좌표계 역할만 하는 고정 프레임은 허용하고, 실제 메시가 있는 고정 액세서리에는 관성을 요구한다. 두 경우를 Fixture에서 분리해 확인했다. [최초 실패](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-before.xml) · [수정 후](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-final.xml)

## D. 변경 코드

| 파일 | 주요 변경 |
|---|---|
| [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py) | 다음 묶음 제작과 재개, 전체 후보의 비교 보고서. 같은 관측과 같은 평가 근거를 유지한다. |
| [authoring.py](../../real2sim_builder/src/real2sim_builder/authoring.py) | 첫 묶음·다음 묶음 Schema, 이전 비교 이미지 첨부, 실제 지지 관계 ID와 실패 응답 연결. 적용 시 기존 Collision과 보호 조건도 검사한다. |
| [observations.py](../../real2sim_builder/src/real2sim_builder/observations.py), [calibration/camera.py](../../real2sim_builder/src/real2sim_builder/calibration/camera.py), [calibration/geometry.py](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py), [validation.py](../../real2sim_builder/src/real2sim_builder/validation.py) | 관측별 모델 근거, 부분 실측점의 시각 비교와 강체 Pose 사용, 보정용 근거의 별도 보호. |
| [Scene 계획 테스트](../../real2sim_builder/tests/test_codex_scene_plan.py), [선택·복구 테스트](../../real2sim_builder/tests/test_fitting_checkpoint.py), [공동 정합 테스트](../../real2sim_builder/tests/test_agent_joint_fit.py), [Native Fixture](../../robot_learning_workbench/tests/test_native_only_execution.py) | 묶음·가림·재개, 지지 관계 ID, 후보 판정, 부분 실측점의 사용 범위 및 Native 관성 계약. |
| [검증 러너](../../.agents/skills/verify-real2sim/scripts/check.py) | 새 Schema와 관측 계약을 QUICK에 추가. 기존 제작 RUNTIME에서 새 묶음 통합 변형을 실행한다. |

기존 Candidate, Library와 Export 포맷을 계속 사용한다. 사용자 데이터 마이그레이션과 제품 파일 삭제는 이번 변경에 없다. Guide 해시가 실행 Identity에 포함되므로 문서 갱신 이후의 이어서 실행은 관련 결과를 재평가할 수 있다.

## E. 실제 명령·환경·비용

기존 lerobot-arena Python, 설치된 Blender·MuJoCo·Isaac 배포의 USD 바인딩을 사용했다. MuJoCo 비교는 MUJOCO_GL=egl, Qt 계약 시험은 QT_QPA_PLATFORM=offscreen이었다. RTX 4060 Laptop의 시작 가용량은 약 7,128 MiB였고 실행 Peak는 미계측이다.

Codex CLI 0.166.0, gpt-6.2-sol / low, 기존 로그인으로 진행했다. 실제 작업 진입점은 automation.reconstruct(project, candidate='live', scene_state='roi', max_modeling_calls=5, max_review_calls=3, modeling_timeout_s=155)였다. 오류 재개는 같은 Candidate에서 max_modeling_calls=6으로 실행했다. 최초 약 295.9초, 재개 약 69.7초였다. 요청 **9회**에서 입력 209,550 토큰(캐시 입력 18,688 포함), 출력 15,067 토큰을 기록했다. 계정 5시간 잔여 100% → 77%, 주간 68% → 65%는 해당 시간대의 계정 관측값이다. [실행 기록](../../workbench_runs/diagnostics/agent-live-bl5eRU/live-provenance.json) · [재개](../../workbench_runs/diagnostics/agent-live-bl5eRU/live-resume-provenance.json) · [사용량 전](../../workbench_runs/diagnostics/agent-live-bl5eRU/account-before.json) · [후](../../workbench_runs/diagnostics/agent-live-bl5eRU/account-after.json)

~~~bash
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime native-simulation
"$R2S_PYTHON" -B -m pytest -q -p no:cacheprovider real2sim_builder/tests/test_codex_scene_plan.py real2sim_builder/tests/test_fitting_checkpoint.py real2sim_builder/tests/test_agent_joint_fit.py real2sim_builder/tests/test_reconstruction_ui.py real2sim_builder/tests/test_support_constraints.py
"$R2S_PYTHON" -B -m pytest -q -p no:cacheprovider real2sim_builder/tests/test_agent_joint_fit.py real2sim_builder/tests/test_fitting_checkpoint.py real2sim_builder/tests/test_lens_observations.py
git diff --check
~~~

| 검사 | 결과 |
|---|---|
| Agent·UI·지지 관계 집중 | **PASS 74**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/final-focused.xml) |
| 마지막 관측·체크포인트·렌즈 집중 | **PASS 42**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/final-alignment.xml) |
| verify-real2sim QUICK | **PASS 9**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/quick-final.xml) |
| verify-real2sim Agent RUNTIME | **PASS 4**. 고정 CLI 응답과 실제 Blender·MuJoCo로 후속 묶음·가림·재개를 검증했다. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/agent-runtime-final.xml) |
| verify-real2sim Native RUNTIME | **PASS 7**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-final.xml) |

각 묶음은 겹치는 항목이 있으며 수치를 합산하지 않는다.

## F. 문서 동기화

[루트 지침](../../AGENTS.md)과 [Studio Agent 지침](../../real2sim_builder/agent/AGENTS.md)은 선택형 제작 묶음을 반영한다. [기술 가이드](../../real2sim_builder/CODEX_SCENE_GUIDE.md)와 [통합 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md)는 지지 관계, 부분 실측점과 비교 판정을 설명한다. [Builder README](../../real2sim_builder/README.md)와 [학습 가이드](../codebase-guide/02-scene-reconstruction.md)는 새 실행 구조를 연결한다. [검증 Skill](../../.agents/skills/verify-real2sim/SKILL.md)의 검사를 실제 러너와 맞췄다.

## G. 남은 과제와 우선순위

1. **독립 기하 검증.** 동일한 정적 배치에서 q가 다른 Side/Wrist와 독립 기준 길이를 확보한다. 고정 그리퍼와 외부 Object의 재투영·가림을 확인하고, 최종 평가는 Agent와 후보 채택 양쪽에서 제외한 Capture에 수행한다.
2. **후보 선택의 센서 반복성.** 같은 물리 상태를 반복 관측해 RGB·윤곽·특징점의 변동 범위를 정한다. 물체별 기하 근거를 우선 확보하면 작은 영상 점수 변동 때문에 실제 개선을 놓치는지 판단할 수 있다.
3. **Native Physics와 Action Replay.** 사용자 Rig의 유효한 Mapping·관성·Collision, 실제 명령과 동기 영상·접촉 자료가 필요하다. MuJoCo와 Isaac의 Pose, 중력·접촉, 제어 및 Task를 구분해 확인한다.
4. **새 묶음의 온라인 비용과 판단 품질.** 새 Schema로 Agent가 어떤 묶음을 선택하는지, 확장된 장면에서 잘못된 가정을 다시 수정하는지는 동일 범위·예산의 별도 온라인 비교가 필요하다.

검증은 사용자 원본 사진·Memo·Capture를 읽고 신규 산출물은 진단 Project에 썼다. 기존 Git Index와 HEAD를 유지했다. 전체 회귀, Commit/Push/Merge, 별도 Worktree와 실제 로봇 구동은 수행 범위 밖이다.
# Agent Real2Sim 실사진 온라인 검증과 제작·정합 개선

2026-11-22 · feat/agent-real2sim · 기준 HEAD 56cb96d

**온라인 Codex가 실제 사진 두 장에서 블록과 작업지를 식별하고, 첫 Blender 모델의 위치 오차를 찾아 두 시점에 공통인 2mm 수정을 제안했다.** 실제 MuJoCo 재렌더와 별도로 표시한 윤곽에서 효과를 확인했다. 이후 나머지 세 자산을 제작했고, 전체 배치에서 드러난 지지 관계 오류를 수정해 같은 Candidate에서 Review Package 등록까지 재개했다. 검증 범위는 두 휴대폰 사진의 작업공간 Crop이다.

[이번 실행 자료](../../workbench_runs/diagnostics/agent-live-bl5eRU/) · [앞선 합성 검증과 구현 기록](agent-real2sim-progressive-implementation.md)

## A. 현재 구조

~~~mermaid
flowchart LR
    Inputs["Scene Prepare · RGB · Memo · Library · Rig"] --> Run["Builder · run_scene_agent"]
    Captures["Real/Sim · Source Revision · 봉인 Capture · q"] --> Run
    Run --> Draft["열린 Candidate"]
    Draft --> Agent["Codex CLI · 실제 비교 이미지와 Schema"]
    Agent --> Assets["Blender Sandbox · 선택한 자산 묶음"]
    Agent --> Edit["Scene 편집 · 관측 연결 · 공동 Pose Solver"]
    Assets --> Draft
    Edit --> Draft
    Draft --> Render["Native 렌더 · 카메라 Grid · 필요 시 q/FK"]
    Render --> Agent
    Render --> Score["전체 후보 비교 · 선택 체크포인트"]
    Score --> Export["불변 Review Package · Native 프로필"]
    Export --> Workbench["Workbench Pose / Physics"]
~~~

기존 Scene Prepare와 Real/Sim은 Builder의 run_scene_agent를 사용한다. Agent는 제작 순서, 모델링 코드, 편집·관측을 제안한다. Builder가 도구 실행, 프레임·실측·파일·Asset Version 검증, Native 렌더와 복구를 담당한다. 부분 비교는 fitting/draft, 전체 비교는 fitting/final에 저장한다. 체크포인트와 등록 Package는 기존 계약을 사용한다. Workbench의 Native Pose는 Capture q를 적용하며 Physics는 별도 프로필과 Step을 사용한다.

## B. 세 가지 핵심 검증

### 1. 온라인 Agent 판단과 수정

원본 scene-pickplace-colorblock의 scene6.jpg와 scene9.jpg를 EXIF 정규화 후 Crop·축소했다. 실측 Memo의 블록 변 길이, 작업지 외곽과 테두리 너비를 가져왔다. Crop 바깥 환경과 로봇은 검증 범위에서 제외했다. 두 카메라의 K·Pose는 Crop 해상도를 기준으로 추정했다. 원본 사진과 Memo의 SHA는 실행 전후 일치했다. [사진 목록](../../workbench_runs/diagnostics/agent-live-bl5eRU/source-contact-sheet.png) · [scene6 RGB](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene6-roi.png) · [scene9 RGB](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene9-roi.png) · [입력 변환 예](../../workbench_runs/diagnostics/agent-live-bl5eRU/scene6-witness.json)

| 요청 | 실제 결과 | CLI 경과 |
|---|---|---:|
| 001 분석 | 붉은색을 orange_block으로 명명했고 녹색·파란색 블록과 작업지를 별개로 식별했다. | 57.20초 |
| 002 첫 자산 | 붉은 블록 Blender 코드로 실제 USDA·Collision을 등록했다. | 33.09초 |
| 003 부분 배치 | 하나의 블록 Pose와 두 가상 카메라를 제안했다. MuJoCo가 두 시점을 렌더했다. | 67.68초 |
| 004 수정 | 두 시점에서 구멍과 앞 모서리가 오른쪽에 치우쳤다고 판단했다. 카메라·회전·높이·버전을 유지하고 공통 World X를 2mm 줄였다. Builder가 적용하고 두 뷰를 다시 렌더했다. | 16.43초 |
| 005 재검토 | 다시 받은 이미지의 구멍과 실루엣을 확인하고 남은 제작을 선택했다. | 8.28초 |
| 006 나머지 제작 | 녹색·파란색 블록과 작업지의 Blender 제작을 완료했다. | 46.15초 |
| 007 전체 배치 실패 | 실제 지지 관계의 키인 블록 ID 대신 workspace_paper_top을 새 ID로 만들었다. Builder 검증이 변경을 거절했다. | 45.15초 |
| 008 재개 | 지지 관계 ID를 Schema에 넣고 오류를 전달했다. 네 자산을 재사용해 배치했고 추정 지지 관계를 PROPOSED로 남겼다. | 41.33초 |
| 009 전체 검토 | scene6 작업지 모서리의 어긋남을 지적하고 두 시점의 대응점 8개를 골랐다. 당시 검사는 작업지 두께가 미측정이어서 이 관측을 거절했다. | 21.43초 |

004의 실제 응답과 수정 Pose, 005가 받은 새 이미지, Native 마스크를 비교했다. 사진의 바깥 윤곽은 수동으로 표시했고 Agent에는 전달하지 않았다. 두 RGB 자체는 작업용 사진이다.

| 시점 | 붉은 블록 실루엣 IoU | 중심 오차 |
|---|---:|---:|
| scene6 | 0.8674 → **0.9049** | 5.15 → **4.05px** |
| scene9 | 0.8750 → **0.9449** | 4.66 → **1.42px** |

[요청·응답·첨부·이벤트](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/modeling/codex/) · [윤곽 및 수치](../../workbench_runs/diagnostics/agent-live-bl5eRU/manual-mask-check/result.json) · [부분 비교 전](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/evidence/03_partial_scene/attempt_001/artifacts/side_by_side.png) · [부분 비교 후](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/evidence/03_partial_scene/attempt_002/artifacts/side_by_side.png)

최종 상태는 **REVIEW_BUDGET_EXHAUSTED**다. 네 자산의 두 시점 렌더와 두 엔진 파일을 포함한 Review Package를 등록했다. 이 범위에는 로봇 URDF가 없어 Pose·Physics 실행 프로필은 두 엔진 모두 BLOCKED다. [결과·Package identity](../../workbench_runs/diagnostics/agent-live-bl5eRU/online-result.json) · [전체 scene6](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/fitting/final/previews/scene6_1625ca6517761ab6bc40/side_by_side.png) · [전체 scene9](../../workbench_runs/diagnostics/agent-live-bl5eRU/scenes/real-blocks-roi/scratch/agent/live/fitting/final/previews/scene9_55f19b8c8d82f6e685ca/side_by_side.png)

### 2. 부분 Scene에서 전체 Scene으로

직전 구현은 첫 자산만 개별 제작했고 부분 검토 뒤에는 남은 전부를 제작했다. 새 응답의 asset_groups는 첫 제작 대상으로 하나·관련 묶음·전체를 허용한다. 부분 검토의 build_assets는 다음 묶음을 제작·배치해 다시 비교한다. 부분 상태의 complete는 남은 전부를 제작해 전체 검토로 넘어간다. 이전 비교 이미지와 수정한 카메라·Pose를 다음 제작·배치 요청에 연결했다.

첫 묶음 선택은 모델링과 배치가 두 차례 필요할 수 있어 남은 제작·구성 호출이 네 번 이상일 때 제공한다. 비교 호출과 렌더 자체는 추가 비용이다. 같은 입력으로 기존 방식과 새 방식의 토큰·지연을 대조하지 않았으므로 절감 효과는 미확인이다.

합성 입력과 고정 응답으로 **첫 자산 → Native 비교와 수정 → 다음 묶음 → 첫 자산이 가려진 두 번째 부분 렌더 → 남은 자산 → Export**를 검증했다. Blender·MuJoCo는 실제 실행했다. 중단 후 이미 렌더까지 완료된 수정도 재사용했다. 실사진 온라인 실행은 기존 첫 자산 선택과 나머지 배치 제작 및 오류 재개를 검증했다. 새 묶음 선택 자체의 온라인 판단은 NOT_RUN이다.

### 3. 평가·채택·복구

기존 실사진 Side/Wrist 시험의 같은 수치를 재판정했다. capture_004 Side에서 MAE 0.20330 → 0.19807, RMSE 0.27433 → 0.26748이었지만 Edge IoU는 0.04679 → 0.04270으로 낮아졌다. capture_006 Side에서는 Edge IoU가 올랐으나 MAE·RMSE가 악화됐다. 전체 4개 지표 개선과 5개 악화가 엇갈렸고 이전 Candidate가 유지됐다. [실사진 점수 재판정](../../workbench_runs/diagnostics/agent-live-bl5eRU/archived-trial-selection.json)

compare_fitting_scores는 같은 관측·측정 근거에서 카메라·물체별 변화와 선택 이유를 남긴다. 명시 기하 오차가 악화되면 REGRESSED, 기하 근거 없이 RGB 대용 지표가 악화되면 INCONCLUSIVE_IMAGE_PROXY로 판단해 기존 체크포인트를 유지한다. 센서 반복성 자료가 없어 허용치를 확대하거나 가중치를 새로 정하지 않았다. 별도 비교 Capture는 Agent 입력에서 제외한다. 최종 독립 평가는 후보 선택에도 쓰지 않은 Capture가 필요하다.

009에서 선택한 점은 가로·세로가 실측된 등록 형상에 대응했다. 전체 크기 레코드가 estimated여서 해당 점을 모두 배제하는 문제를 확인했다. 수정 후 최소 두 축이 실측된 등록 형상은 partially_measured_model로 기록한다. 동일 형상에 묶인 시각 비교와 Camera/Object 강체 Pose 시험에만 사용할 수 있다. K·왜곡·Robot Base·보정 검증에서는 제외한다.

저장된 009 답변을 새 검증 Candidate에 연결해 8점 모두 적용했다. 진단자가 선택한 scene6 Camera Pose 시험에서 rank 6/6, 양수 깊이를 확인했고 모서리 RMSE가 **9.35 → 2.40px**로 줄었다. scene9는 **1.49 → 1.49px**였다. K 정합은 NEEDS_MORE_DATA였다. 네 점에 대한 적합이며 별도 카메라 검증은 이루어지지 않았다. 온라인 추가 호출 0회, 기존 온라인 Candidate와 발행 Package의 SHA 일치다. [저장된 응답 재사용 및 Native 수치](../../workbench_runs/diagnostics/agent-live-bl5eRU/landmark-replay.json)

## C. 기타 실행 수준

| 기능 | 판정과 한계 |
|---|---|
| 실사진 초기 제작 | **PASS · 제한된 온라인 E2E.** 두 Crop, 범위를 제한한 실측 Memo, 네 자산, MuJoCo 비교 및 Package 등록. 전체 실물 Scene은 NOT_RUN. |
| Side/Wrist와 여러 q | **PASS · 저장된 실제 Capture의 Workbench MuJoCo Pose.** 과거 초기·정밀 Package에 별도 capture_005의 같은 측정 q를 적용했다. Side MAE 0.21166, Wrist 0.19387로 초기와 정밀 저장본이 같았다. 두 관측에는 capture_quality_not_static, unbound_capture_calibration 플래그가 있어 독립 정확도는 **NEEDS_DATA**다. [측정 q와 결과](../../workbench_runs/diagnostics/agent-live-bl5eRU/reserved-capture/result.json) |
| 공동 정합·관측 | **PASS · 합성 다중 시점 Camera/Object Solver 및 실사진 단일 Camera Pose 재생.** 실제 Robot Base·Wrist·Object 공동 정합과 부분 윤곽 목적함수는 이번 범위에서 미검증 또는 미구현. |
| UI·저장·Version | **PASS · 집중 Qt Fixture, Candidate 재열기·Stop/Resume, Version 보호 및 Package 파싱.** 실제 온라인은 UI와 같은 Builder 진입점에서 직접 실행했다. Qt에서의 온라인 전체 흐름과 장치 연결은 NOT_RUN. |
| MuJoCo | **PASS · 실사진 Builder 렌더, 실제 Capture의 Workbench Pose, 합성 Physics.** 합성 접촉·중력·관절 및 열린 용기의 Collision을 실제 계산했다. 사용자 Rig의 동적 Task는 NOT_RUN. |
| Isaac | **PASS · 이번 Package USD 파싱.** 앞선 합성 Builder 실제 렌더는 별도 기록이다. 이번 사용자 Rig의 Articulation 및 PhysX Task는 NOT_RUN. |
| Action Replay·학습 | **NOT_RUN.** 실제 명령 이력과 접촉 자료가 필요하다. Teleop·Mimic·DataGen·Training은 기존 Native Physics 및 Workbench 코드 경로를 사용한다. |

Native 검증 최초 Fixture에서 외형과 Collision이 없는 고정 프레임을 물리 액세서리처럼 취급해 Physics 차단을 기대했다. 기존 제품 구현은 좌표계 역할만 하는 고정 프레임은 허용하고, 실제 메시가 있는 고정 액세서리에는 관성을 요구한다. 두 경우를 Fixture에서 분리해 확인했다. [최초 실패](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-before.xml) · [수정 후](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-final.xml)

## D. 변경 코드

| 파일 | 주요 변경 |
|---|---|
| [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py) | 다음 묶음 제작과 재개, 전체 후보의 비교 보고서. 같은 관측과 같은 평가 근거를 유지한다. |
| [authoring.py](../../real2sim_builder/src/real2sim_builder/authoring.py) | 첫 묶음·다음 묶음 Schema, 이전 비교 이미지 첨부, 실제 지지 관계 ID와 실패 응답 연결. 적용 시 기존 Collision과 보호 조건도 검사한다. |
| [observations.py](../../real2sim_builder/src/real2sim_builder/observations.py), [calibration/camera.py](../../real2sim_builder/src/real2sim_builder/calibration/camera.py), [calibration/geometry.py](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py), [validation.py](../../real2sim_builder/src/real2sim_builder/validation.py) | 관측별 모델 근거, 부분 실측점의 시각 비교와 강체 Pose 사용, 보정용 근거의 별도 보호. |
| [Scene 계획 테스트](../../real2sim_builder/tests/test_codex_scene_plan.py), [선택·복구 테스트](../../real2sim_builder/tests/test_fitting_checkpoint.py), [공동 정합 테스트](../../real2sim_builder/tests/test_agent_joint_fit.py), [Native Fixture](../../robot_learning_workbench/tests/test_native_only_execution.py) | 묶음·가림·재개, 지지 관계 ID, 후보 판정, 부분 실측점의 사용 범위 및 Native 관성 계약. |
| [검증 러너](../../.agents/skills/verify-real2sim/scripts/check.py) | 새 Schema와 관측 계약을 QUICK에 추가. 기존 제작 RUNTIME에서 새 묶음 통합 변형을 실행한다. |

기존 Candidate, Library와 Export 포맷을 계속 사용한다. 사용자 데이터 마이그레이션과 제품 파일 삭제는 이번 변경에 없다. Guide 해시가 실행 Identity에 포함되므로 문서 갱신 이후의 이어서 실행은 관련 결과를 재평가할 수 있다.

## E. 실제 명령·환경·비용

기존 lerobot-arena Python, 설치된 Blender·MuJoCo·Isaac 배포의 USD 바인딩을 사용했다. MuJoCo 비교는 MUJOCO_GL=egl, Qt 계약 시험은 QT_QPA_PLATFORM=offscreen이었다. RTX 4060 Laptop의 시작 가용량은 약 7,128 MiB였고 실행 Peak는 미계측이다.

Codex CLI 0.166.0, gpt-6.2-sol / low, 기존 로그인으로 진행했다. 실제 작업 진입점은 automation.reconstruct(project, candidate='live', scene_state='roi', max_modeling_calls=5, max_review_calls=3, modeling_timeout_s=155)였다. 오류 재개는 같은 Candidate에서 max_modeling_calls=6으로 실행했다. 최초 약 295.9초, 재개 약 69.7초였다. 요청 **9회**에서 입력 209,550 토큰(캐시 입력 18,688 포함), 출력 15,067 토큰을 기록했다. 계정 5시간 잔여 100% → 77%, 주간 68% → 65%는 해당 시간대의 계정 관측값이다. [실행 기록](../../workbench_runs/diagnostics/agent-live-bl5eRU/live-provenance.json) · [재개](../../workbench_runs/diagnostics/agent-live-bl5eRU/live-resume-provenance.json) · [사용량 전](../../workbench_runs/diagnostics/agent-live-bl5eRU/account-before.json) · [후](../../workbench_runs/diagnostics/agent-live-bl5eRU/account-after.json)

~~~bash
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime native-simulation
"$R2S_PYTHON" -B -m pytest -q -p no:cacheprovider real2sim_builder/tests/test_codex_scene_plan.py real2sim_builder/tests/test_fitting_checkpoint.py real2sim_builder/tests/test_agent_joint_fit.py real2sim_builder/tests/test_reconstruction_ui.py real2sim_builder/tests/test_support_constraints.py
"$R2S_PYTHON" -B -m pytest -q -p no:cacheprovider real2sim_builder/tests/test_agent_joint_fit.py real2sim_builder/tests/test_fitting_checkpoint.py real2sim_builder/tests/test_lens_observations.py
git diff --check
~~~

| 검사 | 결과 |
|---|---|
| Agent·UI·지지 관계 집중 | **PASS 74**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/final-focused.xml) |
| 마지막 관측·체크포인트·렌즈 집중 | **PASS 42**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/final-alignment.xml) |
| verify-real2sim QUICK | **PASS 9**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/quick-final.xml) |
| verify-real2sim Agent RUNTIME | **PASS 4**. 고정 CLI 응답과 실제 Blender·MuJoCo로 후속 묶음·가림·재개를 검증했다. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/agent-runtime-final.xml) |
| verify-real2sim Native RUNTIME | **PASS 7**. [JUnit](../../workbench_runs/diagnostics/agent-live-bl5eRU/native-check-final.xml) |

각 묶음은 겹치는 항목이 있으며 수치를 합산하지 않는다.

## F. 문서 동기화

[루트 지침](../../AGENTS.md)과 [Studio Agent 지침](../../real2sim_builder/agent/AGENTS.md)은 선택형 제작 묶음을 반영한다. [기술 가이드](../../real2sim_builder/CODEX_SCENE_GUIDE.md)와 [통합 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md)는 지지 관계, 부분 실측점과 비교 판정을 설명한다. [Builder README](../../real2sim_builder/README.md)와 [학습 가이드](../codebase-guide/02-scene-reconstruction.md)는 새 실행 구조를 연결한다. [검증 Skill](../../.agents/skills/verify-real2sim/SKILL.md)의 검사를 실제 러너와 맞췄다.

## G. 남은 과제와 우선순위

1. **독립 기하 검증.** 동일한 정적 배치에서 q가 다른 Side/Wrist와 독립 기준 길이를 확보한다. 고정 그리퍼와 외부 Object의 재투영·가림을 확인하고, 최종 평가는 Agent와 후보 채택 양쪽에서 제외한 Capture에 수행한다.
2. **후보 선택의 센서 반복성.** 같은 물리 상태를 반복 관측해 RGB·윤곽·특징점의 변동 범위를 정한다. 물체별 기하 근거를 우선 확보하면 작은 영상 점수 변동 때문에 실제 개선을 놓치는지 판단할 수 있다.
3. **Native Physics와 Action Replay.** 사용자 Rig의 유효한 Mapping·관성·Collision, 실제 명령과 동기 영상·접촉 자료가 필요하다. MuJoCo와 Isaac의 Pose, 중력·접촉, 제어 및 Task를 구분해 확인한다.
4. **새 묶음의 온라인 비용과 판단 품질.** 새 Schema로 Agent가 어떤 묶음을 선택하는지, 확장된 장면에서 잘못된 가정을 다시 수정하는지는 동일 범위·예산의 별도 온라인 비교가 필요하다.

검증은 사용자 원본 사진·Memo·Capture를 읽고 신규 산출물은 진단 Project에 썼다. 기존 Git Index와 HEAD를 유지했다. 전체 회귀, Commit/Push/Merge, 별도 Worktree와 실제 로봇 구동은 수행 범위 밖이다.
