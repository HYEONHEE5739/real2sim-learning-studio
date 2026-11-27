# Agent Real2Sim 부분 Scene 제작·검토 구현

2026-11-22 · `feat/agent-real2sim` · 기준 HEAD `56cb96d`

**초기 제작에서 Agent가 첫 자산을 선택하고, 나머지 자산 없이도 관측 카메라에서 부분 Scene을 렌더한 뒤 수정할 수 있게 연결했다.** 합성 입력과 고정된 Codex 응답으로 실제 Blender 제작, 두 카메라의 MuJoCo 렌더, 확대 비교, Pose 수정, 중단·재개, 전체 Review Package 등록을 검증했다. 같은 합성 Scene의 두 시점을 Isaac에서도 실제 렌더했다. 온라인 Codex의 실제 관측 판단과 사용자 Camera·Robot·Task의 정확도는 이번 결과에서 미검증이다.

## 1. 전체 아키텍처와 책임

```mermaid
flowchart LR
    Input["Scene Prepare · RGB · Memo · Library · Rig"] --> Runner["reconstruct → run_scene_agent"]
    Source["Real/Sim · Source Revision · 봉인 Capture와 q"] --> Runner
    Runner --> Draft["열린 Candidate"]
    Draft --> Agent["Codex CLI · 이미지 · 맥락 · 응답 Schema"]
    Agent --> Check["Builder · 보호 조건 · 관측 및 파일 검증"]
    Check --> Blender["Blender Sandbox · Visual과 Collision"]
    Check --> Native["Native 렌더 · 시점과 FK · 비교 · Solver"]
    Blender --> Draft
    Native --> Agent
    Native --> Selection["전체 Scene의 비교 가능한 체크포인트"]
    Selection --> Export["불변 Review Package · Scene 등록"]
```

Agent는 만들 형상, 활용할 시점, 확대할 영역, 다음 수정 가설을 결정한다. Builder는 실측 축, Camera와 관측의 ID, 픽셀 Grid, Rig/FK의 출처, Library 버전, 저장과 복구를 검증한다. Agent가 보낸 `bpy` 소스는 기존 Blender Sandbox에서 실행된다. Scene 변경은 기존 Pose·Camera 편집 계약으로 적용하고, UI와 학습 쪽은 기존 Candidate·Native Package로 연결한다.

### 이전 구조와의 차이

| 범위 | 이전 호출 경로 | 이번 구현 |
|---|---|---|
| 첫 렌더 | 대기 모델이 모두 준비된 다음 배치·렌더 | 준비된 물체가 있으면 바로 배치에 쓴다. 여러 자산이 대기 중이고 예산이 충분하면 Agent가 먼저 만들 `asset_group`을 고른다. 네 번 미만의 모델링·구성 호출만 남으면 첫 자산만 따로 만드는 요청을 생략해 전체 제작에 예산을 쓴다. |
| 부분 Scene | 불완전한 전체 Scene은 Native 준비 단계에서 차단 | Candidate 전체를 보존하고 렌더 가능한 형상의 투영용 복사본만 Native에 전달한다. 상호 조건을 검사할 수 없는 미제작 대상과 일부 지지 관계는 복사본에서 빠진다. 원본 관계와 실측은 Candidate에 남아 전체 검증에 사용된다. |
| 실험과 후보 선택 | 검토에서 한 지표라도 악화되면 체크포인트를 유지 | 부분 초안의 유효한 변경은 다음 실험의 출발점이 된다. 전체 Scene은 같은 관측에서 하나 이상의 개선과 다른 지표의 비악화를 요구한다. 부동소수점 반올림 편차만 허용한다. 거절한 계획은 재개 설정에 넣지 않는다. |
| 시각 확인 | 전체 비교와 지정된 Blender 방향별 미리보기 위주 | `compare_views`에서 학습용 관측의 같은 좌표를 최대 네 영역까지 확대한다. 실제 RGB와 Native RGB를 모두 다음 Agent 요청에 첨부한다. 기존 Blender 형상 미리보기와 새 버전 채택도 부분 초안에서 호출할 수 있다. |
| 관측과 정합 | 자동 검출이 반환한 후보를 연결해야 함. Frame 특징점은 개별 물체 점수에 포함되지 않음 | 기존 자동 제안과 직접 지정한 Object-local 3D 점·관측 픽셀을 모두 받는다. FK Frame 잔차를 별도로 남긴다. 다른 배치는 로봇 특징점만 해당 Solver와 후보 선택에 사용한다. |
| Export | 유효한 전체 체크포인트에서 Review Package 발행 | 같은 발행 경계를 사용한다. 부분 Scene에는 실행 Revision을 발행하지 않는다. |

RoboSimStudio에서는 렌더를 확인하는 시점을 앞당기고 필요한 영역을 확대해 다음 실험을 고르는 방법을 적용했다. 별도 상주 시뮬레이터를 도입하는 대신 기존 Native 실행 경계 안에서 비교를 만들고 SHA가 확인된 이미지를 CLI에 전달한다. 매 검토 응답이 한 실험을 선택하는 구조는 이번 구현에도 있다. 대화 한 번 안에서 여러 실행 도구를 연달아 호출하는 방식보다 프로세스 격리, 기존 UI 중단, 결과 재개를 먼저 검증할 수 있는 범위다. [RoboSimStudio 제작 지침](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/examples/live/AGENTS.md) · [비교 구현](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/robosimstudio_real2sim_agent/compare.py)

GPT-6 Blender Reconstruction의 방식에서 적용한 것은 Agent가 실제 렌더를 보고 일반 `bpy` 모델을 수정하는 흐름이다. 모델 언어나 부품 목록을 추가하지 않고 기존 Visual·Collision·측정 검사를 사용한다. GPT6-real2sim에서 참고한 공유 카메라·FK·영상 특징점의 재투영은 기존 Solver를 확장했다. 물체 이름이나 특정 작업판은 코드에 포함하지 않았다. 형상·재질 수정과 물리 동작 비교는 출력 증거를 따로 확인할 수 있다. [Blender 작업 프롬프트](https://github.com/anhao-zhang/gpt6-blender-reconstruction/blob/6fc99fd3ef08be976909713ef181e34192bb3436/prompts/reconstruction_base.md) · [GPT6-real2sim 카메라 정합](https://github.com/lingxiao-guo/GPT6-real2sim/blob/736da5c2c6da040a653e581b8f8052ae5559ad51/real2sim_microphones/calibrate.py)

## 2. 실제 호출 흐름과 데이터

1. **Scene Prepare**에서 `reconstruct`가 입력 사진·Memo·Rig·Library 선택을 검증하고 열린 Candidate에서 `_run_experiments()`를 실행한다. `modeling_tasks()`와 기존 자산 등록 규칙으로 제작 대상을 넘긴다.
2. **초기 형상과 배치**에서 Agent가 선택한 대상의 `blender_source`를 Blender가 USDA로 만든다. Builder가 형상을 등록한다. `apply_scene_plan()`은 준비된 물체와 카메라를 배치한다. Camera K/Pose/왜곡은 공통 센서 Grid에 있고, 렌더할 때 관측 해상도·EXIF 및 픽셀 Affine을 적용한다.
3. **부분 렌더와 검토**에서 `partial_render_scene()`이 렌더용 복사본을 만들고 `alignment_metrics()`가 훈련 관측을 렌더한다. 실제 결과는 `fitting/draft` 및 `evidence/03_partial_scene`에 기록한다. `pending_assets`는 아직 만들 자산 그룹, `omitted_objects`는 Candidate에는 있지만 해당 렌더 복사본에 넣지 못한 인스턴스다. 초안에서의 `complete`는 나머지 제작을 계속한다는 뜻이다.
4. **실험과 중단 복구**에서 Agent는 확대 비교, 수치 수정, 관측 연결, 공동 정합, 형상 미리보기 또는 물리 Probe를 요청할 수 있다. 변경 전 Candidate Scene의 SHA와 복구 위치를 저장한다. 수정이 끝난 초안은 다음 요청에서 계속 사용한다. 수정 중 종료된 경우 재개 시 변경 전 Scene의 위치·SHA를 확인해 복구한다. 최선본이 없는 부분 Scene에서도 앞서 제작한 자산을 재사용한다.
5. **전체 Scene과 Real/Sim**에서는 나머지 자산을 붙여 전체 배치를 재검사한다. 동일 관측을 다시 렌더하고, 비교 집합이 맞을 때 체크포인트를 선택한 뒤 기존 `export_revision()`과 등록 경로를 사용한다. `refit-pairs`는 이미 존재하는 Source Revision과 봉인된 Capture에서 시작한다. Capture의 측정 q로 FK를 계산하며, 같은 배치 지정과 다른 배치의 로봇 전용 관측을 구분한다.
6. **검증 관측**은 Agent의 수정용 첨부에서 제외한다. 부분 렌더는 훈련 관측만 사용한다. 전체 Scene 선택에 포함된 비교 관측은 후보 악화 검사에 쓸 수 있다. 독립 품질 판정에는 후보 선택에도 사용하지 않은 Capture가 필요하다.

### 검증 계약

- 카메라마다 공통 광학 변환과 센서 Grid를 보존한다. 사진에 회전·리사이즈·크롭이 있으면 기존 픽셀 변환으로 해석한다. 초기 추정은 Calibration 승인으로 바뀌지 않는다.
- 직접 지정한 대응점은 실제 관측 ID·이미지 SHA·로컬 형상 식별값·픽셀 불확실성을 가진 Candidate 파생 자료다. 형상 식별값이 달라지면 해당 점은 평가·Solver 입력에서 빠진다. 정합의 강건 잔차 계산에 불확실성을 사용하고 보고 오차는 픽셀 단위를 보존한다. 감지한 실루엣의 ID가 있으면 같은 RGB 경로를 쓰는 다른 관측에 옮기지 않는다.
- RGB 오차는 정합의 보조 근거다. 실제 마스크가 있을 때만 IoU를 계산한다. 다른 배치에서는 로봇 관측의 재투영 점수를 사용할 수 있고 전체 RGB 차이로 물체를 이동시키지 않는다.
- 전체 체크포인트에는 같은 관측 및 비교 근거를 요구한다. 측정값, Asset 선택, 물리 Mount, 보정과 q의 보호 규칙도 동일하다. 후보 선택, Project의 자산 버전 등록, 공용 Library 게시, Native 실행 준비, 최종 물리 승인은 각각 별도의 증거가 필요하다.

## 3. 파일별 변경

| 파일 | 이번 변경 |
|---|---|
| [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py) | 기존 실험 루프 안에서 첫 제작·부분 검토·전체 제작을 연결. 확대 요청 결과 반환, 부분 복구, 전체 채택 제한, 자료 부족 사유 전달. |
| [authoring.py](../../real2sim_builder/src/real2sim_builder/authoring.py) | 초기 자산 선택 Schema, 부분 배치·비교 맥락과 실제 이미지 첨부, 확대와 직접 관측 요청, 동일 Scene의 카메라·레이아웃 검사. |
| [rendering.py](../../real2sim_builder/src/real2sim_builder/rendering.py), [isaac_render.py](../../real2sim_builder/src/real2sim_builder/isaac_render.py) | 미완성 형상을 걸러낸 임시 Native 렌더 설명. Isaac Worker가 생성한 실제 관측별 이미지를 기존 비교 위치에 연결. |
| [validation.py](../../real2sim_builder/src/real2sim_builder/validation.py), [visual_evidence.py](../../real2sim_builder/src/real2sim_builder/visual_evidence.py) | 관측 ID별 마스크, Frame 재투영 오차, 부분·전체 결과 경로, 적용·거절 기록. |
| [observations.py](../../real2sim_builder/src/real2sim_builder/observations.py), [calibration/geometry.py](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py) | 직접 대응점의 SHA와 범위 확인, 배치별 근거 범위, 불확실성을 반영한 공동 Solver 입력. |
| [capture.py](../../real2sim_builder/src/real2sim_builder/capture.py), [editing.py](../../real2sim_builder/src/real2sim_builder/editing.py) | 공유 Camera의 센서 기준방향과 관측 EXIF 연결. 공동 Solver는 현재 시험 중인 Camera Pose를 해당 관측에 투영한다. |
| [project.py](../../real2sim_builder/src/real2sim_builder/project.py), [ui_reconstruction.py](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py) | 부분 Scene 상태와 남은 제작을 기존 작업 창과 결과에 표시. |
| [test_codex_scene_plan.py](../../real2sim_builder/tests/test_codex_scene_plan.py), [test_agent_joint_fit.py](../../real2sim_builder/tests/test_agent_joint_fit.py), [test_fitting_checkpoint.py](../../real2sim_builder/tests/test_fitting_checkpoint.py) | 실제 Blender·Native 통합, 회전 센서 Grid, 직접 지정 관측·마스크·Frame Scope, 중단 복구 재현. |
| [AGENTS.md](../../AGENTS.md), [README](../../README.md), [Builder README](../../real2sim_builder/README.md), [Agent 지침](../../real2sim_builder/agent/AGENTS.md), [기술 가이드](../../real2sim_builder/CODEX_SCENE_GUIDE.md), [통합 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md), [코드 학습 가이드](../codebase-guide/02-scene-reconstruction.md) | 사용자 진입점, 부분 비교·재개, Agent가 실제로 받을 수 있는 도구와 책임을 갱신. |
| [verify-real2sim](../../.agents/skills/verify-real2sim/SKILL.md), [check.py](../../.agents/skills/verify-real2sim/scripts/check.py) | 초안 제작·재개는 RUNTIME에 연결하고 회전·직접 관측 계약은 QUICK에 포함. |

## 4. 실제 실행과 증거

| 검사 | 결과 |
|---|---|
| 수정 전 재현 | 두 자산을 첫 Blender 작업에 함께 넣었고, 준비된 첫 자산의 부분 비교 및 자세 수정이 실행되지 않았다. 신규 통합 테스트가 실패했다. |
| 관련 집중 | **87 passed**, 37.70초. Agent Schema·공동 정합·픽셀 Grid·체크포인트·기존 Qt UI 계약과 지정한 실제 MuJoCo 물리 검사를 포함한다. [JUnit](../../workbench_runs/diagnostics/agent-progressive-gZurQF/focused.xml) |
| 최종 제작·재개 확인 | **35 passed**, 27.42초. 명시된 전체 배치 계획의 경로를 유지한 뒤 전체 Scene 계획·부분 제작·재개 묶음을 다시 검증했다. [JUnit](../../workbench_runs/diagnostics/agent-progressive-gZurQF/final-reconstruction.xml) |
| 추가 중단 복구 | **1 passed**. 끊긴 시험이 저장한 Pose 상태를 별도 임시 Project에서 만들고 재개 직전 이전 Scene 복원을 확인했다. [JUnit](../../workbench_runs/diagnostics/agent-progressive-gZurQF/interrupted-draft.xml) |
| Skill QUICK | **7 passed**. [JUnit](../../workbench_runs/diagnostics/agent-progressive-gZurQF/quick.xml) |
| Skill RUNTIME | **3 passed**. 실제 Blender·MuJoCo를 사용한 부분 제작의 정상/중단 재개, 실제 Export 파싱과 Candidate 재열기 시험이다. 집중 묶음과 겹치는 항목은 별도 통과로 합산하지 않는다. [JUnit](../../workbench_runs/diagnostics/agent-progressive-gZurQF/runtime.xml) |
| Isaac Builder 실제 비교 | 설치된 Runtime의 소유 Worker에서 합성 Scene 160×120 두 카메라를 렌더하고 종료 코드 0과 두 결과 파일을 확인했다. 첫 사전 시도는 도중에 종료했다. 표의 성공은 기존 환경을 그대로 사용해 별도로 끝까지 실행한 결과다. [렌더 기록](../../workbench_runs/diagnostics/agent-progressive-gZurQF/isaac-render-report.json) · [overview](../../workbench_runs/diagnostics/agent-progressive-gZurQF/isaac-overview.png) · [diagonal](../../workbench_runs/diagnostics/agent-progressive-gZurQF/isaac-diagonal.png) |
| MuJoCo Physics | 기존 Fixture에서 중력·접촉·관절 오차가 실제 Physics Step으로 계산되는 검사와 열린 Collision 용기에서 블록이 바닥 아래로 통과하지 않는 검사를 실행했다. 위 집중 묶음에 포함된다. |

### 제작 통합 사례

작업판과 로봇이 없는 독립 Project에서 두 외부 카메라와 지름이 위아래로 다른 두 합성 메시를 사용했다. 첫 Native 비교 시 `anchor`만 제작됐고 `vase`는 아직 대기 중이었다. 이후 동일 위치의 70×70 Real/Sim Crop을 만들고 다음 검토에 전달했다. 첫 물체를 World X **+0.050 m → −0.100 m**로 바꿔 두 시점을 실제로 다시 렌더했다. 마지막에 `vase`를 제작해 기존 초안과 함께 묶었다. 중단 재개 사례에서도 확정된 초안 수정이 유지됐다. 가짜 CLI 프로세스는 응답만 제공했고, Scene 저장·Blender·Native·Exporter는 실제 경로를 사용했다.

| 시점 | 첫 부분 Native의 anchor X 중심 | 수정 후 X 중심 | 비교 이미지 |
|---|---:|---:|---|
| overview | 92 px | 56 px | [전](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-initial-side_by_side.png) · [후](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-revised-side_by_side.png) |
| diagonal | 63 px | 25.5 px | [전](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-initial-2_side_by_side.png) · [후](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-revised-2_side_by_side.png) |

두 이미지에서 왼쪽은 합성 입력 RGB, 오른쪽은 실제 Native Render다. 중심은 Sim 실루엣의 Box에서 계산했다. 이 수치는 공통 Pose 변경이 두 투영에 반영됐다는 근거다. 독립 Real 마스크와 실제 대상이 없으므로 물체 정합 정확도나 MAE 개선을 주장할 근거는 없다. 최종 상태는 `VISUAL_DRAFT_REVIEWED`이고 두 엔진 파일을 포함한 Package를 등록했다. Fixture에는 Articulated URDF가 없어 **Pose/Physics 실행 프로필은 양쪽 모두 `BLOCKED`**다. [부분 비교 수치 전](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-initial-metrics.json) · [후](../../workbench_runs/diagnostics/agent-progressive-gZurQF/mujoco-revised-metrics.json) · [최종 상태](../../workbench_runs/diagnostics/agent-progressive-gZurQF/result.json)

## 5. 남은 과제와 판정 기준

1. **온라인 제작 품질 · NOT_RUN.** 실제 사진·Memo를 사용하는 격리 복사본에서 같은 호출 예산으로 첫 비교 시간과 미사용 시점 오차를 비교해야 한다. 이번엔 실제 Codex 서비스 응답을 사용하지 않아 첫 물체 선택과 가설 선택의 품질은 알 수 없다.
2. **실제 다중 센서 Calibration · NEEDS_DATA.** 동일 배치, 여러 q, 렌즈 정보 또는 독립적인 기준 길이를 확보한 뒤 Object별 실루엣·재투영 잔차·가림을 평가한다. 학습이나 후보 선택에 쓰지 않은 독립 Capture를 따로 둔다. 비교·Solver는 관측 ID와 센서 프레임을 사용한다. 현재 Workbench 실행 프로필의 Side/Wrist 640×480 실행 계약은 코드상 유지되어 있다.
3. **활용 범위 확장.** 직접 지정하는 관측은 현재 점 대응이다. 부분 윤곽으로 후보를 점수화하는 항목이나 윤곽을 목적함수로 쓰는 공동 최적화는 미구현이다. 후보 채택 시 실측 반복성으로 정한 센서별 허용 오차도 아직 없다. 다음 확장에서는 점·윤곽 오차를 같은 기준으로 기록하고 다른 시점의 의미 있는 악화를 차단한다.
4. **수정 루프의 비용.** 현재 첫 부분 검토 이후 나머지 자산은 기존 배치 제작으로 이어진다. 모든 물체를 하나씩 추가하면서 목표 시점을 최적화하는 방식과 한 CLI 세션에서 여러 도구를 호출하는 방식은 후속 작업이다. 지금 구조에서 비용을 줄였다는 실측 근거는 없다.
5. **제품 실행과 물리 검증.** 실제 Qt UI에서 온라인 제작·임의 센서 추가·실물 Teleop, 실제 로봇의 Isaac Articulation 및 PhysX Task는 NOT_RUN이다. 기존 Passive Probe와 Native 동작 Trace의 대조 도구는 재사용할 수 있다. 실제 검증에는 접촉·관통·가림·측정 q를 동일한 조건에서 대조하고 원래 피지컬 동작이 재현되는지 따로 확인해야 한다.

사용자 원본을 입력이나 쓰기 대상으로 열지 않았다. 모든 쓰기 검증은 임시 Project에 두고, 그곳의 산출물만 새 Git 제외 진단 폴더로 복사했다. 합성 Fixture의 원본 Evidence SHA 불변은 테스트에서 확인했다. 기존 Git Index와 HEAD는 유지했고, 전체 회귀·Commit·Push·Worktree 생성·실물 로봇 구동은 수행하지 않았다.
